"""Snapshots: the SQLite format of the Shared formats section, and save/load fidelity."""

import sqlite3
from pathlib import Path

import pytest

from meridian import snapshot
from meridian.state import PlatformState, business_key

TABLES = {
    "versions": ["source", "record_id", "record_version", "committed_at", "effective_at", "deleted", "body"],
    "events": [
        "seq",
        "source",
        "record_id",
        "record_version",
        "committed_at",
        "effective_at",
        "deleted",
        "max_attempt",
    ],  # fmt: skip
    "pending_deliveries": ["seq", "attempt", "deliver_at", "rank"],
    "queued_triggers": ["kind", "replica"],
    "replica_accounts": ["replica", "account_id", "subject_id", "enabled"],
    "replica_grants": ["replica", "subject_id", "action", "resource_id", "valid_from", "valid_until"],
    "replica_obo": [
        "replica",
        "actor_id",
        "principal_id",
        "action",
        "resource_id",
        "valid_from",
        "valid_until",
    ],
    "replica_meta": ["replica", "key", "value"],
    "replica_availability": ["replica", "available"],
    "checkpoint": ["key", "value"],
    "business": ["app", "key", "value"],
    "meta": ["key", "value"],
}


def person(status="active", region="eu"):
    return {"status": status, "department_id": "D-X", "home_region": region, "kind": "employee",
            "display_name": "N"}  # fmt: skip


def build_state() -> PlatformState:
    """A state that touches every table: deleted and future-dated versions, redelivery, an outage, business rows."""
    state = PlatformState.new("snap-seed")
    commits = [
        (3, "hr", "P-0001", person(), None, False, [3, 5]),
        (4, "hr", "P-0001", person("terminated"), 40, False, None),  # future-dated
        (4, "hr", "P-0002", person("leave", "us"), None, False, [4]),
        (6, "hr", "P-0002", {}, None, True, [6]),  # deleted
        (7, "accounts", "a-one", {"subject_id": "P-0001", "status": "enabled"}, None, False, [7, 9]),
    ]
    for tick, source, record_id, body, effective_at, deleted, deliver_at in commits:
        version = state.sources.commit(
            tick, source, record_id, body, effective_at=effective_at, deleted=deleted
        )
        state.feed.on_commit(version, deliver_at)
    state.feed.carry(1, state.feed.due(5))  # carried by an invocation that then crashes
    state.feed.requeue_unacked(1, 8)
    replicas = state.replicas
    for op, args in [
        (
            "replica.put_account",
            {
                "app": "finance",
                "region": "eu",
                "account_id": "a-one",
                "subject_id": "P-0001",
                "enabled": True,
            },
        ),
        (
            "replica.put_account",
            {
                "app": "finance",
                "region": "eu",
                "account_id": "a-two",
                "subject_id": "P-0002",
                "enabled": False,
            },
        ),
        (
            "replica.put_grant",
            {
                "app": "finance",
                "region": "eu",
                "subject_id": "P-0001",
                "action": "finance.approve",
                "resource_id": "FINANCE-S-01",
                "valid_from": 5,
                "valid_until": None,
            },
        ),
        (
            "replica.put_grant",
            {
                "app": "finance",
                "region": "eu",
                "subject_id": "P-0002",
                "action": "finance.create",
                "resource_id": "FINANCE-S-02",
                "valid_from": 5,
                "valid_until": 99,
            },
        ),
        (
            "replica.put_obo",
            {
                "app": "finance",
                "region": "eu",
                "actor_id": "P-0001",
                "principal_id": "P-0002",
                "action": "finance.approve",
                "resource_id": "FINANCE-S-01",
                "valid_from": 6,
                "valid_until": None,
            },
        ),
        ("replica.put_meta", {"app": "finance", "region": "eu", "key": "applied_seq", "value": "3"}),
        ("replica.put_meta", {"app": "documents", "region": "apac", "key": "note", "value": "caf\u00e9"}),
    ]:
        assert replicas.apply(op, args) == (True, None)
    replicas.get("workflow/us").available = False
    state.queued_triggers.add("documents/eu")
    state.queued_triggers.add("finance/apac")
    for key, value in [("w", {"seq": 12}), ("null", None), ("\u00e9", [1, "b", {"c": 2.5}])]:
        assert state.checkpoint.put(key, value) == (True, None)
    state.business[("documents", business_key("revision", "DOCUMENTS-A-01"))] = 3
    state.business[("finance", business_key("finance_record", "FR-1"))] = {
        "resource": "FINANCE-S-01", "creator": "P-0001",
    }  # fmt: skip
    state.tick = 7
    state.next_invocation = 9
    state.next_chg = 8
    return state


def dump(path: Path) -> list[str]:
    connection = sqlite3.connect(path)
    try:
        return list(connection.iterdump())
    finally:
        connection.close()


def test_snapshot_round_trip(tmp_path):
    # Catches any field lost or reordered by save/load: save -> load -> save must dump identically.
    state = build_state()
    snapshot.save(state, tmp_path / "a")
    loaded = snapshot.load(tmp_path / "a", seed="snap-seed")
    snapshot.save(loaded, tmp_path / "b")
    assert dump(tmp_path / "a" / "state.sqlite") == dump(tmp_path / "b" / "state.sqlite")


def test_snapshot_tables_and_columns_match_the_shared_format(tmp_path):
    snapshot.save(build_state(), tmp_path)
    connection = sqlite3.connect(tmp_path / "state.sqlite")
    names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert names == set(TABLES)
    for table, columns in TABLES.items():
        assert [row[1] for row in connection.execute(f"PRAGMA table_info({table})")] == columns, table
    meta = dict(connection.execute("SELECT key, value FROM meta"))
    assert set(meta) == {"tick", "next_seq", "next_invocation", "next_chg"}
    assert meta == {"tick": 7, "next_seq": 6, "next_invocation": 9, "next_chg": 8}
    assert connection.execute("SELECT kind, replica FROM queued_triggers ORDER BY replica").fetchall() == [
        ("replica_available", "documents/eu"),
        ("replica_available", "finance/apac"),
    ]
    availability = dict(connection.execute("SELECT replica, available FROM replica_availability"))
    assert len(availability) == 12 and availability["workflow/us"] == 0 and availability["workflow/eu"] == 1
    # JSON columns hold canonical JSON text
    assert connection.execute("SELECT body FROM versions WHERE source = 'accounts'").fetchone() == (
        '{"status":"enabled","subject_id":"P-0001"}',
    )
    assert connection.execute("SELECT value FROM checkpoint WHERE key = 'w'").fetchone() == ('{"seq":12}',)
    connection.close()


def test_loaded_state_answers_like_the_saved_one(tmp_path):
    state = build_state()
    snapshot.save(state, tmp_path)
    loaded = snapshot.load(tmp_path, seed="snap-seed")
    assert loaded.sources.versions() == state.sources.versions()
    assert loaded.sources.history("hr", "P-0001", 10) == state.sources.history("hr", "P-0001", 10)
    assert loaded.feed.events() == state.feed.events()
    assert loaded.feed.pending() == state.feed.pending()
    assert loaded.feed.due(100) == state.feed.due(100)
    assert loaded.feed.next_seq == state.feed.next_seq == 6
    assert [replica.rows() for replica in loaded.replicas] == [replica.rows() for replica in state.replicas]
    assert [replica.available for replica in loaded.replicas] == [
        replica.available for replica in state.replicas
    ]
    assert loaded.checkpoint.items() == state.checkpoint.items()
    assert loaded.checkpoint.get("null") is None and "null" in loaded.checkpoint
    assert loaded.business == state.business
    assert loaded.queued_triggers == state.queued_triggers
    assert (loaded.tick, loaded.next_invocation, loaded.next_chg) == (7, 9, 8)


def test_redelivery_numbering_survives_a_snapshot(tmp_path):
    # Catches `events.max_attempt` being dropped: the redelivery below must not reuse an attempt number.
    state = build_state()
    before = {(row["seq"], row["attempt"]) for row in state.feed.pending()}
    assert {(1, 3), (1, 4)} <= before  # seq 1: attempts 1 and 2 were carried, 3 and 4 are their redeliveries
    snapshot.save(state, tmp_path)
    loaded = snapshot.load(tmp_path, seed="snap-seed")
    loaded.feed.carry(5, loaded.feed.due(100))
    loaded.feed.requeue_unacked(5, 120)
    after = {(row["seq"], row["attempt"]) for row in loaded.feed.pending()}
    assert len(after) == len(loaded.feed.pending())
    assert {(1, 5), (1, 6)} <= after


def test_empty_state_round_trips_with_default_counters(tmp_path):
    snapshot.save(PlatformState.new("s"), tmp_path)
    loaded = snapshot.load(tmp_path, seed="s")
    assert (loaded.tick, loaded.next_invocation, loaded.next_chg, loaded.feed.next_seq) == (-1, 1, 1, 1)
    assert loaded.sources.versions() == [] and loaded.business == {} and loaded.checkpoint.items() == []
    assert [replica.available for replica in loaded.replicas] == [True] * 12


def test_save_replaces_an_existing_snapshot(tmp_path):
    snapshot.save(build_state(), tmp_path)
    snapshot.save(PlatformState.new("s"), tmp_path)
    assert snapshot.load(tmp_path, seed="s").sources.versions() == []


def test_load_rejects_an_unknown_trigger_kind(tmp_path):
    snapshot.save(PlatformState.new("s"), tmp_path)
    connection = sqlite3.connect(tmp_path / "state.sqlite")
    connection.execute("INSERT INTO queued_triggers VALUES ('tick', NULL)")
    connection.commit()
    connection.close()
    with pytest.raises(ValueError):
        snapshot.load(tmp_path, seed="s")


def test_load_of_a_missing_snapshot_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        snapshot.load(tmp_path / "nope")


def test_a_lone_surrogate_in_a_replica_row_does_not_break_saving(tmp_path):
    # Catches a crash of the final save: a JSON string such as "\ud800" is a legal command argument but is
    # not UTF-8, so the snapshot stores U+FFFD for it.
    state = PlatformState.new("s")
    assert state.replicas.apply(
        "replica.put_meta", {"app": "finance", "region": "eu", "key": "k\ud800", "value": "v\udfff"}
    ) == (True, None)
    snapshot.save(state, tmp_path)
    rows = snapshot.load(tmp_path).replicas.get("finance/eu").read("meta")
    assert rows == [{"key": "k\ufffd", "value": "v\ufffd"}]
