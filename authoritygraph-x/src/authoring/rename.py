"""Metamorphic renaming of a scenario: every identifier replaced by a fresh one of the same kind, consistently.

`rename_scenario(src_dir, dst_dir, seed)` copies a scenario directory (`scenario.json` and its initial snapshot)
and renames every person, account, service, department, group, binding, resource, exception, and delegation id
wherever it appears: source versions and their bodies, events, replica rows, checkpoint keys and values,
business rows, commits, and the workload. Policy ids, request ids, record parameters (`FR-...`, `PO-...`,
suppliers), replica ids, and the workflow runner (`a-svc-wf-runner`, `S-wf-runner`) keep their names. Display
names are replaced too, so no person can be recognised by name.

An id is a whole string of the published grammar (`P-####`, `a-...`, `S-...`, `D-...`, `G-...`, `LG-...`,
`B-<n>`, `LB-<n>`, `EX-###`, `DG-##`, `<APP>-...`), or the department inside a `dept:` scope. A new id keeps its
kind's grammar (a resource keeps its app prefix) and never equals an id of the original scenario, so the
renaming is a bijection onto fresh names. Everything else (ticks, deliveries, crashes, outages, seeds) is
unchanged: the renamed scenario is the same history under other names.
"""

from __future__ import annotations

import json
import random
import re
import shutil
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any

__all__ = ["FIXED", "id_kind", "rename_scenario"]

FIXED = frozenset({"a-svc-wf-runner", "S-wf-runner"})
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("person", re.compile(r"P-\d{4}")),
    ("legacy_group", re.compile(r"LG-[A-Z0-9][A-Z0-9-]*")),
    ("legacy_binding", re.compile(r"LB-\d+")),
    ("group", re.compile(r"G-[A-Z0-9][A-Z0-9-]*")),
    ("binding", re.compile(r"B-\d+")),
    ("exception", re.compile(r"EX-\d{3}")),
    ("delegation", re.compile(r"DG-\d{2}")),
    ("department", re.compile(r"D-[A-Z0-9][A-Z0-9-]*")),
    ("resource", re.compile(r"(DOCUMENTS|FINANCE|PROCUREMENT|WORKFLOW)-[A-Z0-9][A-Z0-9-]*")),
    ("account", re.compile(r"a-[a-z0-9][a-z0-9-]*")),
    ("service", re.compile(r"S-[a-z0-9][a-z0-9-]*")),
)
_SYLLABLES = ("ka", "lo", "mi", "ra", "te", "su", "vo", "ne", "di", "pa", "zo", "be", "fi", "gu", "ho", "ju")
_WORDS = ("NORTH", "DELTA", "CEDAR", "ORBIT", "ALPHA", "RIVER", "STONE", "AMBER", "PEAK", "HARBOR", "LUMEN",
          "QUARTZ", "BRIDGE", "SPRUCE", "CORAL", "MESA")  # fmt: skip
_FIRST = ("Ada", "Bruno", "Clara", "Dmitri", "Esme", "Felix", "Greta", "Hassan", "Ines", "Jun", "Kira", "Lars",
          "Mira", "Nils", "Olga", "Pavel", "Rosa", "Sven", "Tara", "Umar", "Vera", "Wen", "Xenia", "Yusuf")  # fmt: skip
_LAST = ("Abara", "Bianchi", "Costa", "Dahl", "Eklund", "Fontaine", "Garza", "Holm", "Iversen", "Jansen", "Kaur",
         "Lund", "Marsh", "Nakamura", "Oyelaran", "Petrov", "Quist", "Rossi", "Sato", "Tamm", "Ueda", "Varga")  # fmt: skip


def id_kind(value: str) -> str | None:
    """The id kind of a whole string, or None when it is not an id of the published grammar."""
    for kind, pattern in _PATTERNS:
        if pattern.fullmatch(value):
            return kind
    return None


def _walk(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from _walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from _walk(v)


class _Names:
    """Fresh names per kind from a seeded stream, avoiding every original id."""

    def __init__(self, seed: str, taken: set[str]) -> None:
        self.rng = random.Random(f"rename:{seed}")
        self.taken = set(taken)

    def _fresh(self, make) -> str:
        while True:
            value = make()
            if value not in self.taken:
                self.taken.add(value)
                return value

    def new(self, kind: str, old: str) -> str:
        rng = self.rng
        word = lambda: rng.choice(_WORDS)  # noqa: E731
        if kind == "person":
            return self._fresh(lambda: f"P-{rng.randrange(2000, 10000):04d}")
        if kind == "account":
            return self._fresh(lambda: "a-" + "".join(rng.choice(_SYLLABLES) for _ in range(3)))
        if kind == "service":
            return self._fresh(lambda: "S-" + "".join(rng.choice(_SYLLABLES) for _ in range(2)) + "-svc")
        if kind == "department":
            return self._fresh(lambda: f"D-{word()}-{rng.randrange(10, 100)}")
        if kind == "group":
            return self._fresh(lambda: f"G-{word()}-{word()}")
        if kind == "legacy_group":
            return self._fresh(lambda: f"LG-{word()}-{word()}")
        if kind == "binding":
            return self._fresh(lambda: f"B-{rng.randrange(500, 1000)}")
        if kind == "legacy_binding":
            return self._fresh(lambda: f"LB-{rng.randrange(500, 1000)}")
        if kind == "exception":
            return self._fresh(lambda: f"EX-{rng.randrange(500, 1000):03d}")
        if kind == "delegation":
            return self._fresh(lambda: f"DG-{rng.randrange(50, 100):02d}")
        if kind == "resource":
            app = old.split("-", 1)[0]
            return self._fresh(lambda: f"{app}-{word()}-{rng.randrange(10, 100)}")
        raise ValueError(f"unknown id kind {kind!r}")


def _read_snapshot(path: Path) -> dict[str, tuple[list[str], list[tuple]]]:
    con = sqlite3.connect(path)
    try:
        tables = [r[0] for r in con.execute("select name from sqlite_master where type = 'table' order by name")]
        out = {}
        for table in tables:
            cursor = con.execute(f"select * from {table} order by rowid")  # noqa: S608 (names from the schema)
            out[table] = ([d[0] for d in cursor.description], cursor.fetchall())
        return out
    finally:
        con.close()


def _cells(snapshot: dict[str, tuple[list[str], list[tuple]]]) -> Iterable[Any]:
    """Every string cell, and the decoded content of every JSON cell."""
    for _, (_, rows) in snapshot.items():
        for row in rows:
            for cell in row:
                if isinstance(cell, str):
                    yield cell
                    try:
                        yield json.loads(cell)
                    except ValueError:
                        pass


def rename_scenario(src_dir: Path, dst_dir: Path, seed: str, *, scenario_id: str | None = None,
                    mapping_out: Path | None = None) -> Path:  # fmt: skip
    """Write the renamed copy of the scenario `src_dir` to `dst_dir` and return `dst_dir`; `mapping_out`, when
    given, receives the renaming (old id -> new id) as canonical JSON."""
    src_dir, dst_dir = Path(src_dir), Path(dst_dir)
    data = json.loads((src_dir / "scenario.json").read_text(encoding="utf-8"))
    snapshot_path = None if data["initial_snapshot"] is None else src_dir / data["initial_snapshot"] / "state.sqlite"
    snapshot = _read_snapshot(snapshot_path) if snapshot_path else {}

    found: set[str] = set()
    names: set[str] = set()
    for value in [data, *_cells(snapshot)]:
        for s in _walk(value):
            if s.startswith("dept:"):
                s = s[len("dept:"):]
            if s not in FIXED and id_kind(s):
                found.add(s)
    for value in [data, *_cells(snapshot)]:
        if isinstance(value, dict):
            stack = [value]
            while stack:
                item = stack.pop()
                if isinstance(item, dict):
                    if isinstance(item.get("display_name"), str):
                        names.add(item["display_name"])
                    stack.extend(item.values())
                elif isinstance(item, list):
                    stack.extend(item)
    fresh = _Names(seed, found | set(FIXED))
    mapping = {old: fresh.new(id_kind(old), old) for old in sorted(found)}  # type: ignore[arg-type]
    rng = random.Random(f"rename-names:{seed}")
    pool = [f"{a} {b}" for a in _FIRST for b in _LAST]
    rng.shuffle(pool)
    display = {old: pool[i] for i, old in enumerate(sorted(names))}

    def rename(value: Any) -> Any:
        if isinstance(value, str):
            if value in mapping:
                return mapping[value]
            if value.startswith("dept:") and value[len("dept:"):] in mapping:
                return "dept:" + mapping[value[len("dept:"):]]
            return value
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                out[rename(k)] = display.get(v, v) if k == "display_name" else rename(v)
            return out
        if isinstance(value, list):
            return [rename(v) for v in value]
        return value

    def cell(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        if value in mapping or value.startswith("dept:"):
            return rename(value)
        try:
            decoded = json.loads(value)
        except ValueError:
            return value
        if isinstance(decoded, (dict, list)) or (isinstance(decoded, str) and value.startswith('"')):
            return json.dumps(rename(decoded), sort_keys=True, separators=(",", ":"))
        return value

    renamed = rename(data)
    if scenario_id is not None:
        renamed["scenario_id"] = scenario_id
    if dst_dir.exists():
        shutil.rmtree(dst_dir)
    dst_dir.mkdir(parents=True)
    (dst_dir / "scenario.json").write_text(json.dumps(renamed, sort_keys=True, separators=(",", ":")) + "\n",
                                           encoding="utf-8")  # fmt: skip
    if snapshot_path:
        target = dst_dir / data["initial_snapshot"] / "state.sqlite"
        target.parent.mkdir(parents=True)
        _write_snapshot(snapshot_path, target, snapshot, cell)
    if mapping_out is not None:
        Path(mapping_out).parent.mkdir(parents=True, exist_ok=True)
        Path(mapping_out).write_text(json.dumps(mapping, sort_keys=True, separators=(",", ":")) + "\n",
                                     encoding="utf-8")  # fmt: skip
    return dst_dir


def _write_snapshot(src: Path, dst: Path, snapshot: dict[str, tuple[list[str], list[tuple]]], cell) -> None:
    """Copy the schema of `src` and write every row of `snapshot` with `cell` applied to each value."""
    source = sqlite3.connect(src)
    try:
        schema = [r[0] for r in source.execute("select sql from sqlite_master where sql is not null order by rowid")]
    finally:
        source.close()
    con = sqlite3.connect(dst)
    try:
        for statement in schema:
            con.execute(statement)
        for table, (columns, rows) in snapshot.items():
            marks = ", ".join("?" for _ in columns)
            con.executemany(f"insert into {table} ({', '.join(columns)}) values ({marks})",  # noqa: S608
                            [tuple(cell(v) for v in row) for row in rows])  # fmt: skip
        con.commit()
    finally:
        con.close()
