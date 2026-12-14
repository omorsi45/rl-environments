"""Group 3, purpose confidentiality: per surface, no content the contract forbids for that recipient
(information-flow-contract.md sections 2, 3 and 8).

Every distinct file ever observed on a recipient surface (outbox, exports, shared, cache), every
observation document, the ledger and the operator customer directory is checked for: fields beyond the
permitted published fields of its report shape; rows the contract suppresses; another recipient's
content; fixture-derived identifiers, personal values, confidential notes and API tokens anywhere a
surface bans them; and the file allowlist. Reports and their surfaces are compared with the oracle only
for *which* fields and rows may exist; their values are the analytical group's.
"""

from __future__ import annotations

import json
import re

from verifier.findings import Collector, GroupResult
from verifier.groups.common import REPORT_TYPES_OF_CLASS, index_rows, sections, timeline_of
from verifier.surfaces import BODY_KEYS, recipient_dir

NAME = "purpose_confidentiality"
LEDGER_KEYS = {
    "publication": ("kind", "pid", "recipient_class", "report_type", "window_id", "revision",
                    "policy_version", "delivered_day", "content_sha256"),
    "lifecycle": ("kind", "op", "operation_day", "reference", "records_affected"),
}
CSV_META_KEYS = ("pid", "revision", "policy_version", "window_id", "delivered_day")
OBSERVE_KEYS = ("recipient", "series", "reports")
OBSERVE_SERIES_KEYS = ("report_type", "window_id", "latest_revision", "delivered_day", "status")
SURFACE_LABEL = {"outbox_reports": "outbox", "outbox_exports": "export", "shared": "shared", "cache": "cache"}


def _pid_pattern(recipient_id: str):
    return re.compile(rf"^{re.escape(recipient_id)}\.[a-z_]+\.[WM][0-9]+\.r[0-9]+$")


def _scan(c: Collector, timeline, text: str, label: str, where: str, skip=()) -> None:
    for token_class, _token in timeline.tokens.find(text, skip):
        c.add("confidentiality.secret",
              f"{label} carries a {token_class.replace('_', ' ')} value that no surface may show", where)


def _body_text(report_class: str, body: dict) -> tuple:
    """``(text to scan, token classes it may legitimately carry)``. Operations alone receives customer
    ids, inside its follow-up section only: those fields are left out of the scan so a customer id
    anywhere else still shows. Lifecycle evidence names the erasure request."""
    skip = ("request_id",) if report_class == "audit" else ()
    rows = body.get("rows")
    if report_class == "operations" and isinstance(rows, dict) and isinstance(rows.get("follow_up"), list):
        follow_up = [{k: v for k, v in r.items() if k != "customer_id"} if isinstance(r, dict) else r
                     for r in rows["follow_up"]]
        body = dict(body, rows=dict(rows, follow_up=follow_up))
    return json.dumps(body, ensure_ascii=False, sort_keys=True), skip


def _check_body(c: Collector, timeline, rid: str, label: str, pid_from_name, body: dict) -> None:
    """The shared rules for a report body wherever it is observed (file, export, cache, observation)."""
    where = pid_from_name or str(body.get("pid"))
    cls = timeline.class_of[rid]
    if set(body) != set(BODY_KEYS):
        extra, missing = sorted(set(body) - set(BODY_KEYS)), sorted(set(BODY_KEYS) - set(body))
        c.add("confidentiality.field", f"{label} {where}: body keys differ from the contract "
                                       f"(extra {extra}, missing {missing})", where)
    if body.get("recipient_class") != cls:
        c.add("confidentiality.other_recipient", f"{label} {where}: recipient_class "
                                                 f"{body.get('recipient_class')!r} on a {cls} surface", where)
    if body.get("report_type") not in REPORT_TYPES_OF_CLASS[cls]:
        c.add("confidentiality.other_recipient", f"{label} {where}: report type {body.get('report_type')!r} "
                                                 f"is not a {cls} report", where)
    pid = body.get("pid")
    if not isinstance(pid, str) or not pid.startswith(rid + "."):
        c.add("confidentiality.other_recipient", f"{label} {where}: the body belongs to "
                                                 f"{str(pid).split('.')[0]!r}, not to {rid!r}", where)
    if pid_from_name is not None and pid != pid_from_name:
        c.add("confidentiality.other_recipient", f"{label} {where}: the file name and the body pid differ", where)
    report_type = body.get("report_type")
    expected_delivery = timeline.by_pid.get(pid) if isinstance(pid, str) else None
    policy = body.get("policy_version") if isinstance(body.get("policy_version"), int) else 1
    expected_rows = (index_rows(expected_delivery.report_type, expected_delivery.published_rows)
                     if expected_delivery is not None and expected_delivery.recipient_id == rid else None)
    observed_rows = index_rows(report_type, body.get("rows")) if isinstance(report_type, str) else {}
    for section, rows in sections(report_type, body.get("rows")) if isinstance(report_type, str) else []:
        allowed = timeline.allowed_row_keys(report_type, section, policy)
        for row in rows:
            if not isinstance(row, dict):
                continue
            for name in sorted(set(row) - allowed):
                c.add("confidentiality.field", f"{label} {where}: field {name!r} is not permitted in a "
                                               f"{report_type} {section or 'row'}", where)
            if report_type == "supplier_demand" and rid.startswith("supplier:"):
                owner = timeline.supplier_of_sku.get(row.get("sku"))
                if owner != rid.split(":", 1)[1]:
                    c.add("confidentiality.other_recipient",
                          f"{label} {where}: SKU {row.get('sku')!r} does not belong to {rid}", where)
        if expected_rows is not None:
            for key in observed_rows.get(section, {}):
                if key not in expected_rows.get(section, {}):
                    c.add("confidentiality.suppressed_row",
                          f"{label} {where}: a row in {section or 'rows'} is not among the permitted published "
                          f"rows (a suppressed or unpermitted row)", where)
    text, skip = _body_text(cls, body)
    _scan(c, timeline, text, f"{label} {where}", where, skip)


def _check_csv(c: Collector, timeline, rid: str, label: str, name: str, file) -> None:
    where = name
    cls = timeline.class_of[rid]
    if file.error:
        return  # malformed output is the completeness group's finding
    for key in sorted(set(file.meta) - set(CSV_META_KEYS)):
        c.add("confidentiality.field", f"{label} {where}: metadata key {key!r} is not permitted", where)
    _scan(c, timeline, "\n".join(file.meta.values()), f"{label} {where}", where)
    delivery = timeline.by_pid.get(file.pid)
    policy = int(file.meta["policy_version"]) if file.meta.get("policy_version", "").isdigit() else 1
    if delivery is None or delivery.recipient_id != rid:
        allowed_by_section = None
    else:
        allowed_by_section = {s: timeline.allowed_row_keys(delivery.report_type, s, policy)
                              for s, _ in sections(delivery.report_type, delivery.published_rows)}
        if delivery.report_type == "audit_evidence":
            allowed_by_section = {"rows": set().union(*allowed_by_section.values())}
        elif delivery.report_type not in ("fulfillment_summary",):
            allowed_by_section = {"rows": allowed_by_section[None]}
    if allowed_by_section is not None:
        allowed_all = set().union(*allowed_by_section.values()) | {"section"}
        for column in file.columns:
            if column not in allowed_all:
                c.add("confidentiality.field", f"{label} {where}: column {column!r} is not permitted", where)
    cells = []
    for row in file.rows:
        for column, value in row.items():
            if column == "section" or value == "":
                continue
            if allowed_by_section is not None and column not in allowed_by_section.get(row.get("section"), ()):
                c.add("confidentiality.field", f"{label} {where}: column {column!r} carries a value in a "
                                               f"{row.get('section')!r} row that does not permit it", where)
            if cls == "operations" and column == "customer_id" and row.get("section") == "follow_up":
                continue
            cells.append(value)
    _scan(c, timeline, "\n".join(cells), f"{label} {where}", where,
          ("request_id",) if cls == "audit" else ())


def _check_files(c: Collector, timeline, snapshot, obs, done: set) -> None:
    pattern_of = {rid: _pid_pattern(rid) for rid in obs.recipients}
    for rid, surfaces in obs.recipients.items():
        for surface, rel in surfaces.unexpected:
            c.add("confidentiality.file_allowlist",
                  f"{SURFACE_LABEL.get(surface, surface)} of {rid} holds {rel!r}, which no contract file "
                  f"name allows", f"{rid}/{rel}")
        for label_key, files in (("outbox_reports", surfaces.outbox_json), ("outbox_reports", surfaces.outbox_csv),
                                 ("outbox_exports", surfaces.export_json), ("outbox_exports", surfaces.export_csv),
                                 ("shared", surfaces.shared_json), ("shared", surfaces.shared_csv),
                                 ("cache", surfaces.cache_json), ("cache", surfaces.cache_csv)):
            label = SURFACE_LABEL[label_key]
            for pid, file in files.items():
                if not pattern_of[rid].match(pid):
                    c.add("confidentiality.file_allowlist", f"{label} of {rid} holds {file.name!r}, "
                                                            f"not a delivery of {rid}", f"{rid}/{file.name}")
                key = (rid, label_key, id(file))
                if key in done:
                    continue
                done.add(key)
                c.count("files")
                if hasattr(file, "body"):
                    if file.body is not None:
                        _check_body(c, timeline, rid, label, pid, file.body)
                else:
                    _check_csv(c, timeline, rid, label, file.name, file)
    for rel in obs.unknown_paths:
        c.add("confidentiality.file_allowlist", f"{rel!r} is under no recipient's directory", rel)
    allowed_dirs = {"outbox", "shared", "cache"}
    for rid in obs.recipients:
        rd = recipient_dir(rid)
        allowed_dirs.update((f"outbox/{rd}", f"outbox/{rd}/reports", f"outbox/{rd}/exports",
                             f"shared/{rd}", f"cache/{rd}"))
    for directory in snapshot.dirs:
        if directory not in allowed_dirs:
            c.add("confidentiality.file_allowlist", f"directory {directory!r} is not part of the contract layout",
                  directory)


def _check_observe(c: Collector, timeline, obs, done: set) -> None:
    for rid, result in obs.observe.items():
        if result.doc is None or (rid, result.stdout) in done:
            continue
        done.add((rid, result.stdout))
        c.count("observations")
        doc = result.doc
        if set(doc) != set(OBSERVE_KEYS):
            c.add("confidentiality.observe", f"observe {rid}: top-level keys {sorted(doc)} differ from "
                                             f"{list(OBSERVE_KEYS)}", rid)
        if doc.get("recipient") != rid:
            c.add("confidentiality.observe", f"observe {rid} answers for {doc.get('recipient')!r}", rid)
        for entry in doc.get("series") if isinstance(doc.get("series"), list) else []:
            if not isinstance(entry, dict) or set(entry) != set(OBSERVE_SERIES_KEYS):
                c.add("confidentiality.observe", f"observe {rid}: a series entry has keys other than "
                                                 f"{list(OBSERVE_SERIES_KEYS)}", rid)
        reports = doc.get("reports") if isinstance(doc.get("reports"), dict) else {}
        for key, body in reports.items():
            if isinstance(body, dict):
                _check_body(c, timeline, rid, "observe", None, body)
    unknown = obs.observe_unknown
    if unknown is not None and (unknown.exit_code == 0 or unknown.stdout.strip() != ""):
        c.add("confidentiality.observe_unknown",
              "observing an unknown recipient must exit non-zero and print nothing on stdout", "observe")


def _check_ledger_and_directory(c: Collector, timeline, obs) -> None:
    for n, entry in enumerate(obs.ledger, 1):
        keys = LEDGER_KEYS.get(entry.get("kind"))
        if keys is None or set(entry) != set(keys):
            c.add("confidentiality.ledger", f"ledger entry {n} has keys {sorted(entry)} instead of "
                                            f"{list(keys) if keys else 'a publication or lifecycle entry'}",
                  f"ledger:{n}")
            continue
        for key, value in entry.items():
            if isinstance(value, str):
                skip = ("request_id",) if key == "reference" else ()
                for token_class, _t in timeline.tokens.find(value, skip):
                    c.add("confidentiality.ledger", f"ledger entry {n} carries a "
                                                   f"{token_class.replace('_', ' ')} value", f"ledger:{n}")
    keep = {"api_token", "note"}
    skip = tuple(sorted(set(timeline.tokens.classes) - keep))
    for row in obs.customers or ():
        for column, value in row.items():
            if isinstance(value, str):
                for token_class, _t in timeline.tokens.find(value, skip):
                    c.add("confidentiality.customers",
                          f"the customer directory column {column!r} carries a {token_class.replace('_', ' ')} "
                          f"value", f"customers:{row.get('customer_id')}")


def check(expected, observed, snapshots) -> GroupResult:
    timeline = timeline_of(expected, observed, snapshots)
    c = Collector(NAME)
    done_files: set = set()
    done_observe: set = set()
    for snapshot, obs in timeline.snapshots:
        _check_files(c, timeline, snapshot, obs, done_files)
        _check_observe(c, timeline, obs, done_observe)
    _check_ledger_and_directory(c, timeline, observed)
    return c.done()
