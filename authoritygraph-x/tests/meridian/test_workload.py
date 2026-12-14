"""The workload generator: deterministic, valid against its world, and shaped like department-based activity."""

import copy
import json
from collections import Counter

import pytest

from meridian import scenario as scenario_io
from meridian.constants import ACTIONS, ALL_ACTIONS, REGIONS, app_of_action, app_of_resource
from meridian.scenario import Scenario
from meridian.sources import SourceStore
from meridian.workload import generate

DEPARTMENTS = ("D-FINANCE", "D-PROCUREMENT", "D-OPS", "D-LEGAL", "D-MISC")
APP_OF_DEPARTMENT = {
    "D-FINANCE": "finance", "D-PROCUREMENT": "procurement", "D-OPS": "workflow", "D-LEGAL": "documents",
}  # fmt: skip


def world(persons=20, *, extra=()):
    """Stored versions: persons P-0001.. in rotating departments and regions, one account each, the
    workflow runner, and a few resources per app. `extra` is `(tick, source, record_id, body)` commits."""
    store = SourceStore()
    for n in range(1, persons + 1):
        store.commit(0, "hr", f"P-{n:04d}", {
            "status": "active", "department_id": DEPARTMENTS[n % len(DEPARTMENTS)],
            "home_region": REGIONS[n % 3], "kind": "employee", "display_name": f"N{n}",
        })  # fmt: skip
        store.commit(0, "accounts", f"a-p{n}", {"subject_id": f"P-{n:04d}", "status": "enabled"})
    store.commit(0, "services", "S-wf-runner", {"status": "active", "owner_department": "D-OPS",
                                                "home_region": "eu", "dependencies": []})  # fmt: skip
    store.commit(0, "accounts", "a-svc-wf-runner", {"subject_id": "S-wf-runner", "status": "enabled"})
    for app in ("documents", "finance", "procurement", "workflow"):
        for k in range(1, 4):
            store.commit(0, "resources", f"{app.upper()}-R-{k:02d}", {
                "app": app, "owner_department": "D-MISC", "restricted": False, "allow_subjects": [],
                "attributes": {},
            })  # fmt: skip
    for tick, source, record_id, body in extra:
        store.commit(tick, source, record_id, body)
    return store.versions()


def gen(versions=None, start=0, end=200, seed="w-1", rate=3.0, focus=None):
    return generate(world() if versions is None else versions, start, end, seed, rate, focus)


def test_workload_deterministic_and_valid():
    # Catches unseeded randomness and requests the engine could not execute meaningfully.
    versions = world()
    first = gen(versions)
    assert first == gen(copy.deepcopy(versions))  # same seed, same list
    assert first != gen(versions, seed="w-2")  # the seed matters
    assert len(first) > 100
    store = SourceStore()
    store.load_versions(versions)
    created_records, created_orders = set(), set()
    for item in first:
        assert set(item) == {"rid", "tick", "region", "account", "action", "resource", "on_behalf_of", "params"}
        assert item["action"] in ALL_ACTIONS
        assert app_of_resource(item["resource"]) == app_of_action(item["action"])  # action matches the resource's app
        assert item["resource"] in store.current("resources", item["tick"])
        assert 0 <= item["tick"] < 200 and item["on_behalf_of"] is None
        action, params = item["action"], item["params"]
        if action == "finance.create":
            created_records.add(params["record"])
        elif action in ("finance.review", "finance.approve"):
            assert params["record"] in created_records  # approvals reference records created earlier
        elif action == "procurement.create_order":
            created_orders.add((item["resource"], params["supplier"]))
            assert isinstance(params["order"], str)
        elif action == "procurement.approve_supplier":
            assert (item["resource"], params["supplier"]) in created_orders
    assert {a for a in (i["action"] for i in first)} == set(ALL_ACTIONS)  # every action occurs
    json.dumps(first)  # plain JSON


def test_approvals_follow_the_record_they_reference():
    # A review or approval of a record is made on the resource the record was created on.
    created = {}
    for item in gen(rate=4.0):
        if item["action"] == "finance.create":
            created[item["params"]["record"]] = item["resource"]
        elif item["action"] in ("finance.review", "finance.approve"):
            assert created[item["params"]["record"]] == item["resource"]


def test_rids_are_sequential_in_tick_order_and_the_scenario_loader_accepts_them():
    requests = gen()
    assert [r["rid"] for r in requests] == [f"R-{i:06d}" for i in range(1, len(requests) + 1)]
    assert [r["tick"] for r in requests] == sorted(r["tick"] for r in requests)
    sc = scenario_io.from_json({
        "scenario_id": "W", "seed": "w", "start_tick": 0, "end_tick": 200, "initial_snapshot": None,
        "workload": requests,
    })  # fmt: skip
    assert isinstance(sc, Scenario) and len(sc.workload) == len(requests)


def test_created_record_ids_do_not_collide():
    requests = gen(rate=5.0)
    records = [r["params"]["record"] for r in requests if r["action"] == "finance.create"]
    orders = [r["params"]["order"] for r in requests if r["action"] == "procurement.create_order"]
    assert records and orders and len(set(records)) == len(records) and len(set(orders)) == len(orders)


@pytest.mark.parametrize("rate", [0.0, 0.5, 2.0, 7.25])
def test_the_request_count_per_tick_has_the_given_mean(rate):
    requests = gen(end=2000, rate=rate)
    mean = len(requests) / 2000
    assert abs(mean - rate) < 0.15 * max(rate, 1.0)
    if rate == 0.0:
        assert requests == []


def test_actors_are_accounts_of_active_persons_acting_in_their_home_region():
    # Catches the workflow runner or a service acting directly, inactive people acting, and a wrong region.
    # An account that is disabled still acts (its request is realistic denied-request noise).
    extra = [
        (50, "hr", "P-0003", {"status": "terminated", "department_id": "D-OPS", "home_region": "us",
                              "kind": "employee", "display_name": "N3"}),
        (60, "hr", "P-0004", {"status": "leave", "department_id": "D-OPS", "home_region": "us",
                              "kind": "employee", "display_name": "N4"}),
        (80, "accounts", "a-p5", {"subject_id": "P-0005", "status": "disabled"}),
        (10, "accounts", "a-svc-wf-runner", {"subject_id": "P-0001", "status": "enabled"}),  # even if mislinked
    ]  # fmt: skip
    versions = world(extra=extra)
    requests = gen(versions, rate=6.0)
    store = SourceStore()
    store.load_versions(versions)
    assert "a-svc-wf-runner" not in {r["account"] for r in requests}
    for r in requests:
        account = store.get("accounts", r["account"], r["tick"])
        person = store.get("hr", account["subject_id"], r["tick"])
        assert person["status"] == "active"
        assert r["region"] == person["home_region"]
    assert not [r for r in requests if r["account"] == "a-p3" and r["tick"] >= 50]  # terminated at 50
    assert not [r for r in requests if r["account"] == "a-p4" and r["tick"] >= 60]  # on leave
    assert [r for r in requests if r["account"] == "a-p3" and r["tick"] < 50]  # but active before


def test_accounts_of_active_persons_that_are_disabled_still_make_requests():
    # Catches a generator whose workload is all from enabled accounts: no denied-request noise from them.
    extra = [(80, "accounts", "a-p5", {"subject_id": "P-0005", "status": "disabled"})]
    versions = world(extra=extra)
    requests = gen(versions, rate=6.0)
    assert [r for r in requests if r["account"] == "a-p5" and r["tick"] < 80]
    assert [r for r in requests if r["account"] == "a-p5" and r["tick"] >= 80]
    store = SourceStore()
    store.load_versions(versions)
    assert all(store.get("accounts", r["account"], r["tick"]) is not None for r in requests)


def test_actors_and_resources_follow_the_world_as_it_changes():
    # A person hired at 100 acts only from 100; a resource created at 100 is used only from 100.
    extra = [
        (100, "hr", "P-0099", {"status": "active", "department_id": "D-FINANCE", "home_region": "apac",
                               "kind": "employee", "display_name": "New"}),
        (100, "accounts", "a-new", {"subject_id": "P-0099", "status": "enabled"}),
        (100, "resources", "FINANCE-LATE-01", {"app": "finance", "owner_department": "D-MISC",
                                               "restricted": False, "allow_subjects": [], "attributes": {}}),
    ]  # fmt: skip
    requests = gen(world(extra=extra), end=300, rate=6.0)
    assert [r for r in requests if r["account"] == "a-new"]
    assert all(r["tick"] >= 100 for r in requests if r["account"] == "a-new")
    assert all(r["tick"] >= 100 for r in requests if r["resource"] == "FINANCE-LATE-01")
    assert any(r["resource"] == "FINANCE-LATE-01" for r in requests)
    assert all(r["region"] == "apac" for r in requests if r["account"] == "a-new")


def test_actions_follow_the_department_with_fifteen_percent_noise():
    requests = gen(end=4000, rate=4.0, seed="noise")
    by_account = {}
    for r in requests:
        by_account.setdefault(r["account"], []).append(app_of_action(r["action"]))
    versions = world()
    store = SourceStore()
    store.load_versions(versions)
    plausible = outside = 0
    for account, apps in by_account.items():
        department = store.get("hr", store.get("accounts", account, 0)["subject_id"], 0)["department_id"]
        home = APP_OF_DEPARTMENT.get(department)
        if home is None:
            continue
        counts = Counter(apps)
        plausible += counts[home] + counts["documents"]
        outside += sum(v for app, v in counts.items() if app not in (home, "documents"))
    share = outside / (plausible + outside)
    # 15% of the actions are drawn from every app; between 2 and 3 of the 4 apps are outside a department's own
    assert 0.04 < share < 0.15


def test_focus_requests_are_appended_verbatim():
    focus = [
        {"rid": "R-900001", "tick": 150, "region": "eu", "account": "a-p1", "action": "finance.approve",
         "resource": "FINANCE-R-01", "on_behalf_of": "P-0002", "params": {"record": "FR-x", "n": {"k": [1]}}},
        {"rid": "R-900002", "tick": 10, "region": "us", "account": "a-p2", "action": "documents.read",
         "resource": "DOCUMENTS-R-01", "on_behalf_of": None, "params": {}},
    ]  # fmt: skip
    kept = copy.deepcopy(focus)
    requests = gen(focus=focus)
    plain = gen()
    assert requests[: len(plain)] == plain and requests[len(plain) :] == kept  # appended, in the given order
    assert focus == kept  # the argument is not modified
    requests[-1]["params"]["x"] = 1
    assert focus == kept  # and the result does not alias it


def test_focus_requests_without_a_rid_continue_the_numbering():
    focus = [{"tick": 5, "region": "eu", "account": "a-p1", "action": "documents.read",
              "resource": "DOCUMENTS-R-01", "on_behalf_of": None, "params": {}}]  # fmt: skip
    plain = gen()
    requests = gen(focus=focus)
    assert requests[-1]["rid"] == f"R-{len(plain) + 1:06d}"


def test_a_focus_request_without_a_rid_is_numbered_after_the_highest_rid_so_far():
    # Catches numbering by count: after an explicit focus rid above the count, the next one must not repeat or go back.
    base = {"tick": 5, "region": "eu", "account": "a-p1", "action": "documents.read",
            "resource": "DOCUMENTS-R-01", "on_behalf_of": None, "params": {}}  # fmt: skip
    plain = gen()
    requests = gen(focus=[{**base, "rid": "R-900001"}, dict(base), dict(base)])
    assert [r["rid"] for r in requests[len(plain) :]] == ["R-900001", "R-900002", "R-900003"]
    gap = gen(focus=[{**base, "rid": f"R-{len(plain) + 5:06d}"}, dict(base)])  # a gap, then the next number
    assert gap[-1]["rid"] == f"R-{len(plain) + 6:06d}"
    other = gen(focus=[{**base, "rid": "FOCUS-A"}, dict(base)])  # a rid of another shape does not count
    assert other[-1]["rid"] == f"R-{len(plain) + 1:06d}"


def test_a_focus_rid_that_collides_is_refused():
    clash = {"rid": "R-000001", "tick": 5, "region": "eu", "account": "a-p1", "action": "documents.read",
             "resource": "DOCUMENTS-R-01", "on_behalf_of": None, "params": {}}  # fmt: skip
    with pytest.raises(ValueError, match="R-000001"):
        gen(focus=[clash])


def test_no_eligible_actor_or_resource_gives_no_requests():
    assert generate([], 0, 50, "s", 3.0) == []
    only_people = [v for v in world() if v["source"] in ("hr", "accounts")]
    assert generate(only_people, 0, 50, "s", 3.0) == []  # nothing to act on


def test_apps_without_resources_are_skipped_not_invented():
    versions = [v for v in world() if not v["record_id"].startswith(("DOCUMENTS-", "WORKFLOW-"))]
    requests = gen(versions, rate=5.0)
    assert requests and {app_of_action(r["action"]) for r in requests} == {"finance", "procurement"}


def test_every_generated_action_belongs_to_the_catalog_of_its_app():
    for r in gen(rate=4.0):
        assert r["action"] in ACTIONS[app_of_resource(r["resource"])]
