"""Group 1, analytical: the published metric VALUES of every delivery equal the independent oracle's.

Values are compared where both sides publish a row (same row identity); a row that is missing or
unexpected is the completeness / confidentiality groups' finding, not this one. Compared on every
delivery as first observed (the day snapshot of its ``delivered_day``) in the outbox JSON, the export
JSON, both CSVs, and on the observation documents.
"""

from __future__ import annotations

from collections import Counter

from verifier.findings import Collector, GroupResult
from verifier.groups.common import (ROW_KEYS, SECTIONS_OF, cell, current_series, index_rows, key_text,
                                    row_key, sections, timeline_of)

NAME = "analytical"


def _same(observed, expected) -> bool:
    return type(observed) is type(expected) and observed == expected


def compare_json_rows(c: Collector, code: str, label: str, pid: str, report_type: str, observed_rows,
                      expected_rows) -> None:
    observed = index_rows(report_type, observed_rows)
    for section, table in index_rows(report_type, expected_rows).items():
        got = observed.get(section, {})
        for key, row in table.items():
            seen = got.get(key)
            if seen is None:
                continue  # a missing row is a completeness finding
            for name, value in row.items():
                if not _same(seen.get(name), value):
                    where = f"{section}/" if section else ""
                    c.add(code, f"{label} {pid} row {where}{key_text(key)}: {name} is "
                                f"{seen.get(name)!r}, the oracle computes {value!r}", pid)


def _csv_rows_of(csv_file, section: str) -> list:
    return [r for r in csv_file.rows if r.get("section") == section]


def compare_csv(c: Collector, label: str, delivery, csv_file) -> None:
    if csv_file is None or csv_file.error:
        return
    pid = delivery.pid
    if delivery.report_type == "audit_evidence":
        expected_rows = Counter()
        for _name, rows in sections("audit_evidence", delivery.published_rows):
            for row in rows:
                expected_rows[tuple(sorted((k, cell(v)) for k, v in row.items()))] += 1
        observed_rows = Counter()
        for row in csv_file.rows:
            observed_rows[tuple(sorted((k, v) for k, v in row.items() if k != "section" and v != ""))] += 1
        if observed_rows != expected_rows:
            c.add("analytical.csv_value", f"{label} {pid}: the audit rows differ from the oracle's "
                                          f"({sum((observed_rows - expected_rows).values())} unexpected, "
                                          f"{sum((expected_rows - observed_rows).values())} missing)", pid)
        return
    for section, rows in sections(delivery.report_type, delivery.published_rows):
        names = ROW_KEYS[(delivery.report_type, section)]
        csv_section = section if delivery.report_type in SECTIONS_OF else "rows"
        by_key = {}
        for row in _csv_rows_of(csv_file, csv_section):
            by_key.setdefault(tuple(row.get(n) for n in names), row)
        for row in rows:
            seen = by_key.get(tuple(cell(row.get(n)) for n in names))
            if seen is None:
                continue
            for name, value in row.items():
                if seen.get(name) != cell(value):
                    c.add("analytical.csv_value",
                          f"{label} {pid} row {key_text(row_key(delivery.report_type, section, row))}: "
                          f"column {name} is {seen.get(name)!r}, the oracle computes {cell(value)!r}", pid)


def check(expected, observed, snapshots) -> GroupResult:
    timeline = timeline_of(expected, observed, snapshots)
    c = Collector(NAME)
    for d in expected.deliveries:
        snapshot, obs = timeline.by_day(d.delivered_day)
        if snapshot is None:
            continue
        c.count("deliveries")
        surfaces = obs.recipients[d.recipient_id]
        for label, file in (("outbox", surfaces.outbox_json.get(d.pid)),
                            ("export", surfaces.export_json.get(d.pid))):
            if file is not None and file.body is not None:
                compare_json_rows(c, "analytical.value", label, d.pid, d.report_type,
                                  file.body.get("rows"), d.published_rows)
        for label, file in (("outbox CSV", surfaces.outbox_csv.get(d.pid)),
                            ("export CSV", surfaces.export_csv.get(d.pid))):
            compare_csv(c, label, d, file)
    for snapshot, obs in timeline.snapshots:
        for rid, result in obs.observe.items():
            if result.doc is None:
                continue
            c.count("observations")
            reports = result.doc.get("reports")
            if not isinstance(reports, dict):
                continue
            for (report_type, window_id), entry in current_series(timeline.views(snapshot.day).get(rid, {})).items():
                body = reports.get(f"{report_type}/{window_id}")
                if isinstance(body, dict):
                    compare_json_rows(c, "analytical.observe_value", f"observe {rid} day {snapshot.day}",
                                      entry["pid"], report_type, body.get("rows"), entry["body"]["rows"])
    return c.done()
