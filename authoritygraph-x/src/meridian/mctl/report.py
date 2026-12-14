"""`mctl report check FILE`: check a report against [RPT-1] and check that every ref resolves [RPT-2].

It does not grade content. The report is read as the grader reads it (`report_schema.read_report`): not through a
symbolic link, a regular file, at most 5,000,000 bytes of UTF-8 JSON. The rules are those of
`report_schema.validate_report`, rule 7 (conflicting duplicates) included, with account ids mapped from the
incident history.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from meridian.evidence_refs import EvidenceIndex
from meridian.mctl._base import common, data_root, emit_object
from meridian.report_schema import NormalizationContext, ReportError, read_report, validate_report

SHOWN = 50


def report_refs(obj: Any) -> list[Any]:
    """Every element of every `evidence` array in the report's schema fields, in report order."""
    refs: list[Any] = []
    if not isinstance(obj, dict):
        return refs
    for section in ("root_causes", "current_findings", "historical_findings", "uncertainties"):
        entries = obj.get(section)
        for entry in entries if isinstance(entries, list) else ():
            evidence = entry.get("evidence") if isinstance(entry, dict) else None
            if isinstance(evidence, list):
                refs.extend(evidence)
    return refs


def cmd_check(args: argparse.Namespace) -> int:
    data = data_root(args)
    unresolved: list[Any] = []
    try:
        obj = read_report(Path(args.file))
    except ReportError as exc:
        errors = [str(exc)]
    else:
        errors = validate_report(obj, NormalizationContext.from_incident(data.incident))
        index = EvidenceIndex(data.incident, data.original_controller)
        seen: set[str] = set()
        for ref in report_refs(obj):
            key = json.dumps(ref, sort_keys=True)
            if key not in seen and not index.resolves(ref):
                unresolved.append(ref)
            seen.add(key)
    ok = not errors and not unresolved
    lines = ["OK: the report is valid and every ref resolves" if ok else
             f"{len(errors)} rule violations, {len(unresolved)} refs that do not resolve"]  # fmt: skip
    lines += [f"invalid: {e}" for e in errors[:SHOWN]]
    lines += [f"does not resolve: {ref}" for ref in unresolved[:SHOWN]]
    if len(errors) > SHOWN or len(unresolved) > SHOWN:
        lines.append(f"(only the first {SHOWN} of each are shown; --json lists them all)")
    emit_object(args, {"ok": ok, "errors": errors, "unresolved_refs": unresolved}, lines)
    return 0 if ok else 1


def register(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("report", help="check an incident report")
    inner = parser.add_subparsers(dest="action", metavar="check", required=True)
    p = common(inner.add_parser(
        "check", help="check a report against [RPT-1] and that every ref resolves [RPT-2]; does not grade content",
    ), listing=False)  # fmt: skip
    p.add_argument("file", metavar="FILE")
    p.set_defaults(func=cmd_check)
