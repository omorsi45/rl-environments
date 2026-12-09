"""`mctl report check FILE`: check a report against [RPT-1] and check that every ref resolves [RPT-2].

It does not grade content. The report is read as the grader reads it: not through a symbolic link, a regular
file, at most 5,000,000 bytes of UTF-8 JSON.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
from pathlib import Path
from typing import Any

from meridian.evidence_refs import EvidenceIndex
from meridian.mctl._base import common, data_root, emit_object

MAX_BYTES = 5_000_000
SHOWN = 50


def _read(path: Path) -> tuple[Any, str | None]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        return None, f"cannot open {path} without following links: {exc.strerror}"
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None, f"{path} is not a regular file"
        chunks, size = [], 0
        while size <= MAX_BYTES:
            chunk = os.read(fd, min(1 << 20, MAX_BYTES + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    finally:
        os.close(fd)
    if size > MAX_BYTES:
        return None, f"{path} is larger than {MAX_BYTES} bytes"
    try:
        return json.loads(b"".join(chunks).decode("utf-8")), None
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        return None, f"{path} is not UTF-8 JSON: {exc}"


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
    obj, error = _read(Path(args.file))
    errors: list[str] = [] if error is None else [error]
    unresolved: list[Any] = []
    if error is None:
        try:
            from meridian import report_schema
        except ImportError:  # pragma: no cover - the schema validator ships with the platform
            report_schema = None
        if report_schema is not None:
            errors.extend(report_schema.validate_report(obj))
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
