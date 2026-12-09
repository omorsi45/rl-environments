"""Evidence refs (`report-schema.md`, "Ref grammar"): the grammar, and whether a ref resolves.

`EvidenceIndex(incident_dir, original_tree)` reads the incident's evidence files (`incident_dir/evidence/`) and
the source versions of its snapshot (`incident_dir/snapshot/state.sqlite`). `original_tree` is the controller
directory exactly as shipped: `code:` refs resolve against it, so they stay valid after the controller in
`/app/controller` has been rewritten. Resolution only: whether a ref qualifies for a category [RPT-2] is not
decided here.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
from pathlib import Path
from typing import Any

__all__ = ["LAST_TICK", "REF_KINDS", "EvidenceIndex", "load_versions", "read_database", "read_jsonl", "ref_kind"]

LAST_TICK = 1439  # the last tick of the incident history; a version resolves when committed at or before it

_SOURCES = (
    "hr", "services", "accounts", "org", "resources", "groups", "legacy_groups", "bindings", "legacy_bindings",
    "policies", "exceptions", "delegations",
)  # fmt: skip

# Each ref form: its kind and its pattern (matched against the whole string, `report-schema.md`).
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("evt", re.compile(r"evt:([1-9][0-9]*)")),
    ("dlv", re.compile(r"dlv:([1-9][0-9]*):([1-9][0-9]*)")),
    ("audit", re.compile(r"audit:(R-[0-9]{6}(?:\.s[0-9]+)*)")),
    ("seg", re.compile(r"seg:((?:eu|us|apac):(?:0|[1-9][0-9]*))")),
    ("ack", re.compile(r"ack:([1-9][0-9]*)")),
    ("chg", re.compile(r"chg:([1-9][0-9]*)")),
    ("ctl", re.compile(r"ctl:([1-9][0-9]*)")),
    ("ops", re.compile(r"ops:([1-9][0-9]*)")),
    ("alert", re.compile(r"alert:(AL-[0-9]+)")),
    ("ticket", re.compile(r"ticket:(TK-[0-9]+)")),
    ("metric", re.compile(r"metric:(MT-[a-z]+-(?:0|[1-9][0-9]*))")),
    ("version", re.compile(r"(" + "|".join(_SOURCES) + r"):([^#\s]+)#v([1-9][0-9]*)")),
    ("code", re.compile(r"code:controller/([^\s]+)")),
)
REF_KINDS: tuple[str, ...] = tuple(kind for kind, _ in _PATTERNS)

# The evidence file each kind names, and the field of a record that holds its id.
_FILES: dict[str, tuple[str, str]] = {
    "evt": ("events.jsonl", "seq"),
    "audit": ("audit.jsonl", "id"),
    "seg": ("audit_segments.jsonl", "id"),
    "ack": ("acks.jsonl", "id"),
    "chg": ("replica_changes.jsonl", "chg"),
    "ctl": ("controller_log.jsonl", "line"),
    "ops": ("ops.jsonl", "id"),
    "alert": ("alerts.jsonl", "id"),
    "ticket": ("tickets.jsonl", "id"),
    "metric": ("metrics.jsonl", "id"),
}
_INT_IDS = frozenset({"evt", "ack", "chg", "ctl", "ops"})


def _match(ref: str) -> tuple[str, re.Match[str]] | None:
    for kind, pattern in _PATTERNS:
        m = pattern.fullmatch(ref)
        if m is not None:
            if kind == "code" and ("\\" in ref or ".." in m.group(1).split("/")):
                return None
            return kind, m
    return None


def ref_kind(ref: Any) -> str | None:
    """The kind of `ref` (`evt`, `dlv`, ..., `version`, `code`), or None when it matches no form of the grammar."""
    if not isinstance(ref, str):
        return None
    found = _match(ref)
    return None if found is None else found[0]


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """The records of a JSON-lines evidence file, in file order."""
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def read_database(path: Path) -> sqlite3.Connection:
    """An in-memory copy of the SQLite file at `path`: nothing is written beside the file and no lock is taken, so
    a read-only data root stays untouched."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    connection = sqlite3.connect(":memory:")
    connection.deserialize(path.read_bytes())
    return connection


def load_versions(snapshot_dir: Path) -> list[dict[str, Any]]:
    """Every stored source version of `snapshot_dir/state.sqlite`, in commit order."""
    connection = read_database(Path(snapshot_dir) / "state.sqlite")
    try:
        rows = connection.execute(
            "SELECT source, record_id, record_version, committed_at, effective_at, deleted, body FROM versions "
            "ORDER BY rowid"
        ).fetchall()
    finally:
        connection.close()
    return [
        {"source": s, "record_id": r, "record_version": v, "committed_at": c, "effective_at": e,
         "deleted": bool(d), "body": json.loads(b)}
        for s, r, v, c, e, d, b in rows
    ]  # fmt: skip


class EvidenceIndex:
    """The ids every evidence ref can name, and the shipped controller tree for `code:` refs."""

    def __init__(self, incident_dir: Path, original_tree: Path) -> None:
        self.incident_dir = Path(incident_dir)
        self.original_tree = Path(original_tree)
        evidence = self.incident_dir / "evidence"
        self._ids: dict[str, frozenset[Any]] = {}
        for kind, (name, field) in _FILES.items():
            self._ids[kind] = frozenset(record[field] for record in read_jsonl(evidence / name))
        self._deliveries = frozenset((d["seq"], d["attempt"]) for d in read_jsonl(evidence / "deliveries.jsonl"))
        self.versions = load_versions(self.incident_dir / "snapshot")
        self._versions = frozenset(
            (v["source"], v["record_id"], v["record_version"]) for v in self.versions if v["committed_at"] <= LAST_TICK
        )
        self._records = frozenset((source, record_id) for source, record_id, _ in self._versions)
        self._listings: dict[Path, frozenset[str]] = {}

    def has_record(self, source: str, record_id: str) -> bool:
        """Whether the record has at least one version committed at or before tick 1439."""
        return (source, record_id) in self._records

    def resolves(self, ref: Any) -> bool:
        """Whether `ref` matches the grammar and what it names exists [RPT-2]."""
        if not isinstance(ref, str):
            return False
        found = _match(ref)
        if found is None:
            return False
        kind, m = found
        if kind == "dlv":
            return (int(m.group(1)), int(m.group(2))) in self._deliveries
        if kind == "version":
            return (m.group(1), m.group(2), int(m.group(3))) in self._versions
        if kind == "code":
            return self._shipped_file(m.group(1).split("/"))
        value: Any = int(m.group(1)) if kind in _INT_IDS else m.group(1)
        return value in self._ids[kind]

    def _shipped_file(self, parts: list[str]) -> bool:
        """Whether `parts` (no empty, `.`, or `..` part) names a regular file of the shipped controller, with
        exactly these names (case included) and no symbolic link on the way."""
        if any(part in ("", ".", "..") for part in parts):
            return False
        current = self.original_tree
        for index, part in enumerate(parts):
            if part not in self._listing(current):
                return False
            current = current / part
            try:
                mode = os.lstat(current).st_mode
            except OSError:
                return False
            last = index == len(parts) - 1
            if not (stat.S_ISREG(mode) if last else stat.S_ISDIR(mode)):
                return False
        return True

    def _listing(self, directory: Path) -> frozenset[str]:
        if directory not in self._listings:
            try:
                self._listings[directory] = frozenset(os.listdir(directory))
            except OSError:
                self._listings[directory] = frozenset()
        return self._listings[directory]
