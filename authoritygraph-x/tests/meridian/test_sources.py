"""Versioned sources: record versions and the SRC-1 current state rule."""

import pytest

from meridian.sources import SourceStore


def person(status: str = "active", department_id: str = "D-SALES") -> dict:
    return {
        "status": status,
        "department_id": department_id,
        "home_region": "eu",
        "kind": "employee",
        "display_name": "Example Person",
    }


def current_version(store: SourceStore, tick: int, record_id: str = "P-0042") -> int | None:
    view = store.current("hr", tick).get(record_id)
    return None if view is None else view["record_version"]


def test_record_version_increments_per_record():
    # Catches a global counter or a counter shared across sources: versions count per (source, record_id).
    store = SourceStore()
    a1 = store.commit(1, "hr", "P-0001", person())
    a2 = store.commit(2, "hr", "P-0001", person("leave"))
    b1 = store.commit(2, "hr", "P-0002", person())
    s1 = store.commit(3, "services", "P-0001", {"status": "active"})
    a3 = store.commit(4, "hr", "P-0001", person("terminated"))
    assert [a1["record_version"], a2["record_version"], a3["record_version"]] == [1, 2, 3]
    assert b1["record_version"] == 1
    assert s1["record_version"] == 1


def test_commit_returns_stored_version_shape():
    store = SourceStore()
    version = store.commit(10, "hr", "P-0001", person(), effective_at=7)
    assert version == {
        "source": "hr",
        "record_id": "P-0001",
        "record_version": 1,
        "committed_at": 10,
        "effective_at": 7,
        "deleted": False,
        "body": person(),
    }
    assert store.commit(11, "hr", "P-0002", person())["effective_at"] == 11


def test_src1_worked_example():
    # The worked SRC-1 table of the event contract, row by row.
    store = SourceStore()
    store.commit(100, "hr", "P-0042", person("active", "D-SALES"))
    store.commit(250, "hr", "P-0042", person("active", "D-WORKS"), effective_at=200)
    store.commit(310, "hr", "P-0042", person("terminated", "D-WORKS"), effective_at=400)
    store.commit(350, "hr", "P-0042", person("leave", "D-WORKS"))
    expected = {99: None, 200: 1, 249: 1, 250: 2, 310: 2, 349: 2, 350: 4, 400: 4, 2000: 4}
    assert {t: current_version(store, t) for t in expected} == expected
    assert store.current("hr", 350)["P-0042"]["status"] == "leave"
    assert store.current("hr", 249)["P-0042"]["department_id"] == "D-SALES"
    assert store.current("hr", 250)["P-0042"]["department_id"] == "D-WORKS"


def test_current_state_back_dated():
    # Catches applying a back-dated version before its commit tick (retroactive change).
    store = SourceStore()
    store.commit(100, "hr", "P-0042", person("active", "D-SALES"))
    store.commit(898, "hr", "P-0042", person("active", "D-WORKS"), effective_at=880)
    assert current_version(store, 897) == 1
    assert current_version(store, 898) == 2


def test_current_state_future_dated():
    # Catches applying a future-dated version at its commit tick instead of its effective tick.
    store = SourceStore()
    store.commit(100, "hr", "P-0042", person())
    store.commit(500, "hr", "P-0042", person("terminated"), effective_at=1000)
    assert current_version(store, 999) == 1
    assert current_version(store, 1000) == 2


def test_current_state_supersede_future():
    # Catches resolving by effective_at instead of by record_version: v4 outranks the later-effective v3.
    store = SourceStore()
    store.commit(100, "hr", "P-0042", person())
    store.commit(200, "hr", "P-0042", person("active", "D-WORKS"))
    store.commit(500, "hr", "P-0042", person("terminated"), effective_at=1000)
    store.commit(600, "hr", "P-0042", person("leave"), effective_at=600)
    assert current_version(store, 700) == 4
    assert current_version(store, 1000) == 4
    assert current_version(store, 5000) == 4


def test_future_version_alone_does_not_exist_before_effective():
    # A record whose only version is future-dated does not exist before its effective tick.
    store = SourceStore()
    store.commit(5, "hr", "P-0007", person(), effective_at=50)
    assert store.get("hr", "P-0007", 49) is None
    assert store.get("hr", "P-0007", 50)["record_version"] == 1


def test_deleted_version_removes_record():
    store = SourceStore()
    store.commit(10, "hr", "P-0042", person())
    store.commit(20, "hr", "P-0042", {}, deleted=True)
    assert "P-0042" in store.current("hr", 19)
    assert "P-0042" not in store.current("hr", 20)
    assert store.get("hr", "P-0042", 20) is None


def test_deleted_then_recreated_record_exists_again():
    store = SourceStore()
    store.commit(10, "hr", "P-0042", person())
    store.commit(20, "hr", "P-0042", {}, deleted=True)
    store.commit(30, "hr", "P-0042", person("leave"))
    assert store.get("hr", "P-0042", 25) is None
    assert store.get("hr", "P-0042", 30)["record_version"] == 3


def test_future_dated_delete_applies_only_when_effective():
    store = SourceStore()
    store.commit(10, "hr", "P-0042", person())
    store.commit(20, "hr", "P-0042", {}, effective_at=40, deleted=True)
    assert store.get("hr", "P-0042", 39) is not None
    assert store.get("hr", "P-0042", 40) is None


def test_history_includes_future_versions_after_commit():
    # Catches filtering history by effective_at: a future-dated version is visible from its commit tick.
    store = SourceStore()
    store.commit(100, "hr", "P-0042", person())
    store.commit(310, "hr", "P-0042", person("terminated"), effective_at=400)
    assert [h["record_version"] for h in store.history("hr", "P-0042", 309)] == [1]
    assert [h["record_version"] for h in store.history("hr", "P-0042", 310)] == [1, 2]
    assert [h["record_version"] for h in store.history("hr", "P-0042", 399)] == [1, 2]
    assert current_version(store, 399) == 1


def test_history_entries_are_record_views_with_deleted():
    store = SourceStore()
    store.commit(10, "hr", "P-0042", person())
    store.commit(20, "hr", "P-0042", {}, deleted=True)
    first, second = store.history("hr", "P-0042", 20)
    assert first == {
        "record_id": "P-0042",
        "record_version": 1,
        "committed_at": 10,
        "effective_at": 10,
        "deleted": False,
        **person(),
    }
    assert second == {
        "record_id": "P-0042",
        "record_version": 2,
        "committed_at": 20,
        "effective_at": 20,
        "deleted": True,
    }
    assert store.history("hr", "P-9999", 20) == []


def test_current_returns_record_views_sorted_by_record_id():
    store = SourceStore()
    store.commit(5, "hr", "P-0002", person())
    store.commit(5, "hr", "P-0001", person("leave"))
    view = store.current("hr", 5)
    assert list(view) == ["P-0001", "P-0002"]
    assert view["P-0001"] == {
        "record_id": "P-0001",
        "record_version": 1,
        "committed_at": 5,
        "effective_at": 5,
        **person("leave"),
    }
    assert store.current("services", 5) == {}


def test_queries_do_not_expose_internal_state():
    # Catches returning live references: a caller mutating a result must not change the store.
    store = SourceStore()
    committed = store.commit(1, "services", "S-x", {"status": "active", "dependencies": [{"action": "a"}]})
    committed["body"]["status"] = "disabled"
    store.current("services", 1)["S-x"]["dependencies"].append("junk")
    store.history("services", "S-x", 1)[0]["status"] = "disabled"
    store.versions()[0]["body"]["status"] = "disabled"
    view = store.get("services", "S-x", 1)
    assert view is not None
    assert view["status"] == "active"
    assert view["dependencies"] == [{"action": "a"}]


def test_versions_in_commit_order_and_load_round_trip():
    store = SourceStore()
    store.commit(1, "hr", "P-0002", person())
    store.commit(2, "org", "D-A", {"parent_id": None, "status": "active"})
    store.commit(3, "hr", "P-0002", person("leave"), effective_at=9)
    versions = store.versions()
    assert [(v["source"], v["record_id"], v["record_version"]) for v in versions] == [
        ("hr", "P-0002", 1),
        ("org", "D-A", 1),
        ("hr", "P-0002", 2),
    ]
    loaded = SourceStore()
    loaded.load_versions(versions)
    assert loaded.versions() == versions
    for tick in (1, 3, 8, 9):
        assert loaded.current("hr", tick) == store.current("hr", tick)
    # A commit after loading continues the record's version numbers.
    assert loaded.commit(10, "hr", "P-0002", person("active"))["record_version"] == 3


def test_load_versions_rejects_a_gap_in_record_versions():
    # Catches silently accepting a snapshot with a missing version, which would break the +1 rule.
    store = SourceStore()
    bad = {
        "source": "hr",
        "record_id": "P-0001",
        "record_version": 2,
        "committed_at": 1,
        "effective_at": 1,
        "deleted": False,
        "body": person(),
    }
    with pytest.raises(ValueError):
        store.load_versions([bad])


def test_effective_ticks_lists_every_effective_at():
    store = SourceStore()
    store.commit(1, "hr", "P-0001", person())
    store.commit(2, "hr", "P-0001", person("leave"), effective_at=50)
    store.commit(3, "hr", "P-0002", person(), effective_at=0)
    assert store.effective_ticks() == {1, 50, 0}


@pytest.mark.parametrize("key", ["record_id", "record_version", "committed_at", "effective_at", "deleted"])
def test_body_keys_never_use_reserved_names(key):
    # Catches a body key shadowing a record view field (the view would silently lose the real value).
    with pytest.raises(ValueError):
        SourceStore().commit(1, "hr", "P-0001", {**person(), key: 1})


def test_deleted_version_must_have_empty_body():
    with pytest.raises(ValueError):
        SourceStore().commit(1, "hr", "P-0001", person(), deleted=True)


def test_unknown_source_is_rejected():
    with pytest.raises(ValueError):
        SourceStore().commit(1, "payroll", "P-0001", person())
