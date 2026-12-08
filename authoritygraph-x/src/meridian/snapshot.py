"""Snapshots: a platform state as `state.sqlite` (tables and columns of the Shared formats section)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from meridian.checkpoint import canonical
from meridian.constants import REPLICAS
from meridian.state import PlatformState

SNAPSHOT_FILE = "state.sqlite"

_SCHEMA = """
CREATE TABLE versions(source TEXT, record_id TEXT, record_version INTEGER, committed_at INTEGER,
    effective_at INTEGER, deleted INTEGER, body TEXT);
CREATE TABLE events(seq INTEGER PRIMARY KEY, source TEXT, record_id TEXT, record_version INTEGER,
    committed_at INTEGER, effective_at INTEGER, deleted INTEGER, max_attempt INTEGER);
CREATE TABLE pending_deliveries(seq INTEGER, attempt INTEGER, deliver_at INTEGER, rank REAL);
CREATE TABLE queued_triggers(kind TEXT, replica TEXT);
CREATE TABLE replica_accounts(replica TEXT, account_id TEXT, subject_id TEXT, enabled INTEGER);
CREATE TABLE replica_grants(replica TEXT, subject_id TEXT, action TEXT, resource_id TEXT,
    valid_from INTEGER, valid_until INTEGER);
CREATE TABLE replica_obo(replica TEXT, actor_id TEXT, principal_id TEXT, action TEXT, resource_id TEXT,
    valid_from INTEGER, valid_until INTEGER);
CREATE TABLE replica_meta(replica TEXT, key TEXT, value TEXT);
CREATE TABLE replica_availability(replica TEXT, available INTEGER);
CREATE TABLE checkpoint(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE business(app TEXT, key TEXT, value TEXT);
CREATE TABLE meta(key TEXT PRIMARY KEY, value INTEGER);
"""

_QUEUED_KIND = "replica_available"


def _text(value: Any) -> Any:
    """A string SQLite can store: a lone surrogate (legal in a JSON string a controller sends, not in
    UTF-8) becomes U+FFFD in the snapshot. The observation log keeps the exact string."""
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return "".join("\ufffd" if 0xD800 <= ord(c) <= 0xDFFF else c for c in value)
    return value


def save(state: PlatformState, directory: Path) -> Path:
    """Write `directory/state.sqlite`, replacing any earlier file; return its path.

    Rows are written in a fixed order (commit order, `seq`, delivery order, canonical replica order,
    primary-key order, key order), so equal states give equal dumps.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / SNAPSHOT_FILE
    path.unlink(missing_ok=True)
    connection = sqlite3.connect(path)
    try:
        connection.executescript(_SCHEMA)
        _write(connection, state)
        connection.commit()
    finally:
        connection.close()
    return path


def _write(db: sqlite3.Connection, state: PlatformState) -> None:
    db.executemany(
        "INSERT INTO versions VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (
                v["source"],
                v["record_id"],
                v["record_version"],
                v["committed_at"],
                v["effective_at"],
                int(v["deleted"]),
                canonical(v["body"]),
            )  # fmt: skip
            for v in state.sources.versions()
        ],
    )
    db.executemany(
        "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                e["seq"],
                e["source"],
                e["record_id"],
                e["record_version"],
                e["committed_at"],
                e["effective_at"],
                int(e["deleted"]),
                e["max_attempt"],
            )  # fmt: skip
            for e in state.feed.events()
        ],
    )
    db.executemany(
        "INSERT INTO pending_deliveries VALUES (?, ?, ?, ?)",
        [(p["seq"], p["attempt"], p["deliver_at"], p["rank"]) for p in state.feed.pending()],
    )
    db.executemany(
        "INSERT INTO queued_triggers VALUES (?, ?)",
        [(_QUEUED_KIND, replica) for replica in sorted(state.queued_triggers)],
    )
    for replica in state.replicas:  # canonical order
        rid = replica.replica_id
        db.executemany(
            "INSERT INTO replica_accounts VALUES (?, ?, ?, ?)",
            [
                (rid, _text(r["account_id"]), _text(r["subject_id"]), int(r["enabled"]))
                for r in replica.read("accounts")
            ],
        )
        db.executemany(
            "INSERT INTO replica_grants VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    rid,
                    _text(r["subject_id"]),
                    r["action"],
                    _text(r["resource_id"]),
                    r["valid_from"],
                    r["valid_until"],
                )
                for r in replica.read("grants")
            ],
        )
        db.executemany(
            "INSERT INTO replica_obo VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    rid,
                    _text(r["actor_id"]),
                    _text(r["principal_id"]),
                    r["action"],
                    _text(r["resource_id"]),
                    r["valid_from"],
                    r["valid_until"],
                )  # fmt: skip
                for r in replica.read("obo")
            ],
        )
        db.executemany(
            "INSERT INTO replica_meta VALUES (?, ?, ?)",
            [(rid, _text(r["key"]), _text(r["value"])) for r in replica.read("meta")],
        )
        db.execute("INSERT INTO replica_availability VALUES (?, ?)", (rid, int(replica.available)))
    db.executemany(
        "INSERT INTO checkpoint VALUES (?, ?)",
        [(key, canonical(value)) for key, value in state.checkpoint.items()],
    )
    db.executemany(
        "INSERT INTO business VALUES (?, ?, ?)",
        [(app, key, canonical(value)) for (app, key), value in sorted(state.business.items())],
    )
    db.executemany(
        "INSERT INTO meta VALUES (?, ?)",
        [
            ("tick", state.tick),
            ("next_seq", state.feed.next_seq),
            ("next_invocation", state.next_invocation),
            ("next_chg", state.next_chg),
        ],
    )


def load(directory: Path, seed: str = "") -> PlatformState:
    """Read `directory/state.sqlite` into a state whose event feed uses `seed` for new schedules and ranks.

    The stored `rank` of every pending delivery is kept as it is; `seed` only matters for events committed
    and redeliveries scheduled after the load. Raise FileNotFoundError when there is no snapshot and
    ValueError when its content is inconsistent.
    """
    path = Path(directory) / SNAPSHOT_FILE
    if not path.is_file():
        raise FileNotFoundError(path)
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        return _read(connection, seed)
    finally:
        connection.close()


def _rows(db: sqlite3.Connection, table: str, order: str = "rowid") -> list[sqlite3.Row]:
    return db.execute(f"SELECT * FROM {table} ORDER BY {order}").fetchall()  # noqa: S608 (fixed names)


def _read(db: sqlite3.Connection, seed: str) -> PlatformState:
    state = PlatformState.new(seed)
    meta = {row["key"]: row["value"] for row in _rows(db, "meta")}
    missing = {"tick", "next_seq", "next_invocation", "next_chg"} - set(meta)
    if missing:
        raise ValueError(f"snapshot meta lacks {sorted(missing)}")

    state.sources.load_versions(
        [
            {
                "source": r["source"],
                "record_id": r["record_id"],
                "record_version": r["record_version"],
                "committed_at": r["committed_at"],
                "effective_at": r["effective_at"],
                "deleted": bool(r["deleted"]),
                "body": json.loads(r["body"]),
            }  # fmt: skip
            for r in _rows(db, "versions")
        ]
    )
    state.feed.load_events(
        [{**dict(r), "deleted": bool(r["deleted"])} for r in _rows(db, "events", "seq")], state.sources
    )
    state.feed.load_pending([dict(r) for r in _rows(db, "pending_deliveries")])
    state.feed.next_seq = max(state.feed.next_seq, meta["next_seq"])

    for r in _rows(db, "queued_triggers"):
        if r["kind"] != _QUEUED_KIND or r["replica"] not in REPLICAS:
            raise ValueError(f"cannot queue trigger {r['kind']!r} for {r['replica']!r}")
        state.queued_triggers.add(r["replica"])

    for r in _rows(db, "replica_availability"):
        state.replicas.get(r["replica"]).available = bool(r["available"])
    for r in _rows(db, "replica_accounts"):
        state.replicas.get(r["replica"]).accounts[r["account_id"]] = (r["subject_id"], bool(r["enabled"]))
    for r in _rows(db, "replica_grants"):
        state.replicas.get(r["replica"]).grants[(r["subject_id"], r["action"], r["resource_id"])] = (
            r["valid_from"],
            r["valid_until"],
        )
    for r in _rows(db, "replica_obo"):
        key = (r["actor_id"], r["principal_id"], r["action"], r["resource_id"])
        state.replicas.get(r["replica"]).obo[key] = (r["valid_from"], r["valid_until"])
    for r in _rows(db, "replica_meta"):
        state.replicas.get(r["replica"]).meta[r["key"]] = r["value"]

    for r in _rows(db, "checkpoint", "key"):
        ok, error = state.checkpoint.put(r["key"], json.loads(r["value"]))
        if not ok:
            raise ValueError(f"checkpoint entry {r['key']!r} is {error}")
    business: dict[tuple[str, str], Any] = {}
    for r in _rows(db, "business"):
        business[(r["app"], r["key"])] = json.loads(r["value"])
    state.business = business

    state.tick = meta["tick"]
    state.next_invocation = meta["next_invocation"]
    state.next_chg = meta["next_chg"]
    return state
