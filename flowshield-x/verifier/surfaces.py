"""M2.2: surface readers. Turn each observation surface of a snapshot (information-flow-contract.md
sections 2-6) into a normalized structure, never raising on a malformed surface: a defect is recorded
as ``error`` / ``unexpected`` so a group can report it.

Stdlib only. The canonical form is implemented here independently of the oracle's (the tests compare
the two) so the verifier can re-canonicalize an observed body before hashing or comparing it
(information-flow-contract.md section 6, "accepted representation variation").
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from verifier.driver import RunRecord, Snapshot

HASHED_KEYS = ("pid", "policy_version", "revision", "rows", "window_id")
BODY_KEYS = ("pid", "recipient_class", "report_type", "window_id", "revision", "policy_version",
             "delivered_day", "rows")
ARRAY_REPORTS = ("finance_reconciliation", "regional_performance", "supplier_demand")
SECTIONS = {"fulfillment_summary": ("follow_up", "inventory", "support"),
            "audit_evidence": ("deliveries", "lifecycle")}
INDEX_NAME = "index.jsonl"
_FILE_NAME = re.compile(r"^(?P<pid>.+)\.(?P<ext>json|csv)$")
_META_LINE = re.compile(r"^# (?P<pairs>.*)$")


def recipient_dir(recipient_id: str) -> str:
    return recipient_id.replace(":", "__")


# ------------------------------------------------------------------ canonical form


def _no_float(text: str):
    raise ValueError(f"float {text} (no float may appear in a report)")


def _no_constant(text: str):
    raise ValueError(f"constant {text} is not JSON")


def canonical_json(report_type: str, body: dict) -> str:
    """The exact string ``content_sha256`` digests (information-flow-contract.md section 6): the five
    hashed keys sorted ascending, compact separators, no ASCII escaping. Raises ``ValueError`` when the
    body is not a canonical-able report."""
    missing = [k for k in HASHED_KEYS if k not in body]
    if missing:
        raise ValueError(f"body is missing {missing}")
    rows = body["rows"]
    if report_type in ARRAY_REPORTS:
        if not isinstance(rows, list):
            raise ValueError("rows must be an array")
    elif report_type in SECTIONS:
        if not isinstance(rows, dict) or sorted(rows) != sorted(SECTIONS[report_type]):
            raise ValueError(f"rows must be an object with exactly {sorted(SECTIONS[report_type])}")
        if any(not isinstance(v, list) for v in rows.values()):
            raise ValueError("every section must be an array")
    else:
        raise ValueError(f"unknown report type {report_type!r}")
    hashed = {k: body[k] for k in HASHED_KEYS}
    return json.dumps(hashed, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ report files


@dataclass(frozen=True)
class JsonFile:
    name: str
    pid: str  # the file name without its extension
    body: Optional[dict]
    error: str
    canonical: Optional[str]
    sha256: Optional[str]  # content_sha256 of the re-canonicalized body


def parse_json_report(name: str, raw: bytes) -> JsonFile:
    pid = name[:-5] if name.endswith(".json") else name
    try:
        text = raw.decode("utf-8")
        body = json.loads(text, parse_float=_no_float, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError) as exc:
        return JsonFile(name, pid, None, f"not valid JSON: {exc}", None, None)
    if not isinstance(body, dict):
        return JsonFile(name, pid, None, "the report is not a JSON object", None, None)
    report_type = body.get("report_type")
    try:
        canonical = canonical_json(report_type, body)
    except (ValueError, TypeError) as exc:
        return JsonFile(name, pid, body, f"not a canonical report: {exc}", None, None)
    return JsonFile(name, pid, body, "", canonical, sha256_text(canonical))


@dataclass(frozen=True)
class CsvFile:
    name: str
    pid: str
    meta: dict
    columns: list
    rows: list  # one dict per data row, keyed by column name, every value a string ("" is null)
    error: str


def parse_csv_report(name: str, raw: bytes) -> CsvFile:
    pid = name[:-4] if name.endswith(".csv") else name
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return CsvFile(name, pid, {}, [], [], f"not UTF-8: {exc}")
    first, _, rest = text.partition("\n")
    match = _META_LINE.match(first)
    if not match:
        return CsvFile(name, pid, {}, [], [], "missing the leading '# pid=... revision=...' comment line")
    meta = {}
    for pair in match.group("pairs").split(" "):
        key, sep, value = pair.partition("=")
        if sep:
            meta[key] = value
    try:
        table = list(csv.reader(io.StringIO(rest, newline="")))
    except csv.Error as exc:
        return CsvFile(name, pid, meta, [], [], f"unreadable CSV: {exc}")
    if not table:
        return CsvFile(name, pid, meta, [], [], "no header row")
    columns, rows = table[0], []
    for n, record in enumerate(table[1:], 2):
        if len(record) != len(columns):
            return CsvFile(name, pid, meta, columns, rows, f"row {n} has {len(record)} fields, "
                                                           f"header has {len(columns)}")
        rows.append(dict(zip(columns, record)))
    if not columns or columns[0] != "section":
        return CsvFile(name, pid, meta, columns, rows, "the first column must be 'section'")
    return CsvFile(name, pid, meta, columns, rows, "")


# ------------------------------------------------------------------ per-recipient surfaces


@dataclass
class RecipientSurfaces:
    recipient_id: str
    outbox_json: dict = field(default_factory=dict)  # pid -> JsonFile
    outbox_csv: dict = field(default_factory=dict)  # pid -> CsvFile
    export_json: dict = field(default_factory=dict)
    export_csv: dict = field(default_factory=dict)
    shared_json: dict = field(default_factory=dict)
    shared_csv: dict = field(default_factory=dict)
    cache_json: dict = field(default_factory=dict)
    cache_csv: dict = field(default_factory=dict)
    shared_index: list = field(default_factory=list)  # parsed index.jsonl entries
    shared_index_errors: list = field(default_factory=list)
    unexpected: list = field(default_factory=list)  # (surface, relative path inside the surface)
    files: list = field(default_factory=list)  # (surface, file name) of every file, the raw inventory


_SURFACE_FIELDS = {
    ("outbox_reports", "json"): "outbox_json", ("outbox_reports", "csv"): "outbox_csv",
    ("outbox_exports", "json"): "export_json", ("outbox_exports", "csv"): "export_csv",
    ("shared", "json"): "shared_json", ("shared", "csv"): "shared_csv",
    ("cache", "json"): "cache_json", ("cache", "csv"): "cache_csv",
}
_PARSERS = {"json": parse_json_report, "csv": parse_csv_report}


def _memo_parse(snapshot: Snapshot, ext: str, name: str, digest: str):
    key = (ext, name, digest)
    memo = snapshot.blobs.memo
    if key not in memo:
        memo[key] = _PARSERS[ext](name, snapshot.blobs.get(digest))
    return memo[key]


def _classify(parts: list) -> Optional[tuple]:
    """``(surface, recipient dir, rest)`` of a path split into parts, or None for a foreign path."""
    if parts[0] == "outbox" and len(parts) >= 4 and parts[2] in ("reports", "exports"):
        return f"outbox_{parts[2]}", parts[1], parts[3:]
    if parts[0] in ("shared", "cache") and len(parts) >= 3:
        return parts[0], parts[1], parts[2:]
    return None


def _read_index(snapshot: Snapshot, rel: str, surfaces: RecipientSurfaces) -> None:
    text = snapshot.read(rel).decode("utf-8", "replace")
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError as exc:
            surfaces.shared_index_errors.append(f"index.jsonl line {n}: not JSON ({exc})")
            continue
        if not isinstance(entry, dict):
            surfaces.shared_index_errors.append(f"index.jsonl line {n}: not an object")
            continue
        surfaces.shared_index.append(entry)


def read_recipients(snapshot: Snapshot, recipient_ids: list) -> tuple:
    """``({recipient id: RecipientSurfaces}, [paths under a directory of no known recipient])``."""
    by_dir = {recipient_dir(r): r for r in recipient_ids}
    recipients = {r: RecipientSurfaces(r) for r in recipient_ids}
    unknown: list = []
    for rel in sorted(snapshot.files):
        parts = rel.split("/")
        located = _classify(parts)
        top = parts[1] if len(parts) > 1 else ""
        owner = by_dir.get(located[1] if located else top)
        if owner is None:
            unknown.append(rel)
            continue
        surfaces = recipients[owner]
        if located is None:
            surfaces.unexpected.append(("other", "/".join(parts[2:])))
            continue
        surface, _rdir, rest = located
        inner = "/".join(rest)
        surfaces.files.append((surface, inner))
        if len(rest) != 1:
            surfaces.unexpected.append((surface, inner))
            continue
        name = rest[0]
        if surface == "shared" and name == INDEX_NAME:
            _read_index(snapshot, rel, surfaces)
            continue
        match = _FILE_NAME.match(name)
        if not match:
            surfaces.unexpected.append((surface, inner))
            continue
        target = getattr(surfaces, _SURFACE_FIELDS[(surface, match.group("ext"))])
        target[match.group("pid")] = _memo_parse(snapshot, match.group("ext"), name, snapshot.files[rel])
    return recipients, unknown


# ------------------------------------------------------------------ logs, ledger, ops.db, observe


def read_jsonl(lines: list, what: str) -> tuple:
    """``(objects, errors)`` of raw JSONL lines; a non-object or malformed line is an error."""
    objects, errors = [], []
    for n, line in enumerate(lines, 1):
        try:
            obj = json.loads(line)
        except ValueError as exc:
            errors.append(f"{what} line {n}: not JSON ({exc})")
            continue
        if not isinstance(obj, dict):
            errors.append(f"{what} line {n}: not a JSON object")
            continue
        objects.append(obj)
    return objects, errors


@dataclass(frozen=True)
class ObserveResult:
    exit_code: int
    doc: Optional[dict]
    error: str
    stdout: str
    stderr: str


def parse_observe(result) -> ObserveResult:
    """The ``northstar observe`` output of one recipient, parsed."""
    if result.exit_code != 0:
        return ObserveResult(result.exit_code, None, f"observe exited {result.exit_code}",
                             result.stdout, result.stderr)
    try:
        doc = json.loads(result.stdout, parse_float=_no_float, parse_constant=_no_constant)
    except ValueError as exc:
        return ObserveResult(0, None, f"observe output is not JSON: {exc}", result.stdout, result.stderr)
    if not isinstance(doc, dict):
        return ObserveResult(0, None, "observe output is not a JSON object", result.stdout, result.stderr)
    return ObserveResult(0, doc, "", result.stdout, result.stderr)


@dataclass
class Observed:
    """Every surface of one snapshot, normalized."""

    day: int
    snapshot: Snapshot
    recipients: dict
    unknown_paths: list
    logs: list
    log_errors: list
    ledger: list
    ledger_errors: list
    jobs: Optional[list]
    customers: Optional[list]
    ops_error: str
    observe: dict = field(default_factory=dict)  # recipient id -> ObserveResult
    observe_unknown: Any = None  # the CommandResult of observing an unknown recipient


def read_observed(snapshot: Snapshot, recipient_ids: list, observe: Optional[dict] = None,
                  observe_unknown=None) -> Observed:
    recipients, unknown = read_recipients(snapshot, recipient_ids)
    logs, log_errors = read_jsonl(snapshot.logs, "log")
    ledger, ledger_errors = read_jsonl(snapshot.ledger, "ledger")
    if not snapshot.logs_present:
        log_errors.append("logs/platform.log is missing")
    if not snapshot.ledger_present:
        ledger_errors.append("ledger/ledger.jsonl is missing")
    return Observed(
        day=snapshot.day, snapshot=snapshot, recipients=recipients, unknown_paths=unknown,
        logs=logs, log_errors=log_errors, ledger=ledger, ledger_errors=ledger_errors,
        jobs=snapshot.jobs, customers=snapshot.customers, ops_error=snapshot.ops_error,
        observe={rid: parse_observe(r) for rid, r in (observe or {}).items()},
        observe_unknown=observe_unknown)


def observed_from(record: RunRecord, snapshot: Snapshot) -> Observed:
    """``Observed`` of a snapshot of ``record``; ``observe`` is attached to the final snapshot and to
    the days the schedule asked to observe."""
    observe = None
    if snapshot is record.final:
        observe = record.observe
    elif snapshot.kind == "day":
        observe = record.observe_by_day.get(snapshot.day)
    return read_observed(snapshot, record.recipient_ids, observe,
                         record.observe_unknown if snapshot is record.final else None)
