"""Seeded background workload: requests from active people, shaped by their department and the current world."""

from __future__ import annotations

import copy
import hashlib
import random
import re
from dataclasses import dataclass
from typing import Any

from meridian.constants import ACTIONS, APPS, WORKFLOW_RUNNER_ACCOUNT, app_of_resource
from meridian.sources import SourceStore

__all__ = ["generate"]

# The share of requests whose app is drawn from every app instead of the actor's department apps.
NOISE = 0.15

# A department whose id contains one of these words works mainly in that app; any other department is
# assigned an app by a stable hash of its id. Every department also uses `documents`.
_DEPARTMENT_APP_WORDS: tuple[tuple[str, str], ...] = (
    ("FIN", "finance"), ("ACCT", "finance"), ("TREAS", "finance"),
    ("PROC", "procurement"), ("PURCH", "procurement"), ("SUPPLY", "procurement"), ("SOURC", "procurement"),
    ("OPS", "workflow"), ("WORK", "workflow"), ("AUTO", "workflow"),
    ("DOC", "documents"), ("LEGAL", "documents"), ("LAW", "documents"), ("ADMIN", "documents"),
)  # fmt: skip

# Relative frequency of each action within its app.
_ACTION_WEIGHTS: dict[str, tuple[int, ...]] = {
    "documents": (6, 3, 1),  # read, modify, approve
    "finance": (3, 4, 3),  # create, review, approve
    "procurement": (6, 4),  # create_order, approve_supplier
    "workflow": (3, 7),  # define, run
}

_SUPPLIERS = 4
_RID = re.compile(r"R-\d+")


@dataclass(frozen=True)
class _Actor:
    account: str
    region: str
    department: str


def _department_apps(department: str) -> list[str]:
    for word, app in _DEPARTMENT_APP_WORDS:
        if word in department:
            primary = app
            break
    else:
        primary = APPS[int(hashlib.sha256(department.encode("utf-8")).hexdigest(), 16) % len(APPS)]
    return [primary] if primary == "documents" else [primary, "documents"]


class _World:
    """The actors and resources that exist at a tick, recomputed only when a version starts to apply."""

    def __init__(self, versions: list[dict[str, Any]]) -> None:
        self._store = SourceStore()
        self._store.load_versions(copy.deepcopy(versions))
        self.change_ticks = {
            tick
            for version in versions
            if version["source"] in ("hr", "accounts", "resources")
            for tick in (version["committed_at"], version["effective_at"])
            if tick is not None
        }
        self.actors: list[_Actor] = []
        self.resources: dict[str, list[str]] = {}

    def refresh(self, t: int) -> None:
        store = self._store
        people = store.current("hr", t)
        self.actors = []
        for account, record in store.current("accounts", t).items():
            person = people.get(record.get("subject_id"))
            if account == WORKFLOW_RUNNER_ACCOUNT:
                continue
            if person is None or person.get("status") != "active":
                continue
            self.actors.append(_Actor(account, person["home_region"], person["department_id"]))
        self.resources = {}
        for resource in store.current("resources", t):
            app = app_of_resource(resource)
            if app is not None:
                self.resources.setdefault(app, []).append(resource)


def generate(
    world_versions: list[dict[str, Any]],
    start: int,
    end: int,
    seed: str,
    rate: float,
    focus: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Scenario workload requests for the ticks `start <= t < end`.

    `world_versions` are the stored versions of the world, in commit order. Each tick draws a count of
    requests with mean `rate` (the integer part of `rate`, plus one with probability its fraction). An actor is
    an account of an active person at that tick, enabled or not (a disabled account's requests are denied
    noise; the workflow runner never acts directly), and the request's region is the person's `home_region`.
    The app is drawn from the actor's department apps, with
    15% of requests drawn from every app; the action and the resource follow, among the resources that exist.
    Finance reviews and approvals name a record an earlier request of this workload creates, on the resource
    it was created on; supplier approvals name a supplier an earlier order created on the same resource.
    Request ids are `R-######` in order. `focus` requests are appended unchanged (a missing `rid` is numbered
    after the highest `R-<digits>` id so far); a duplicate request id raises ValueError.
    """
    world = _World(world_versions)
    requests: list[dict[str, Any]] = []
    records: list[tuple[str, str]] = []  # (record, resource) of the finance records created so far
    suppliers: list[tuple[str, str]] = []  # (resource, supplier) known from the orders created so far
    for t in range(start, end):
        if t == start or t in world.change_ticks:
            world.refresh(t)
        rng = random.Random(f"{seed}:workload:{t}")
        whole = int(rate)
        count = whole + (1 if rng.random() < rate - whole else 0)
        for _ in range(count):
            request = _draw(rng, world, len(requests) + 1, t, records, suppliers)
            if request is not None:
                requests.append(request)
    seen = {request["rid"] for request in requests}
    for item in focus or []:
        item = copy.deepcopy(item)
        item.setdefault("rid", f"R-{_highest(seen) + 1:06d}")
        if item["rid"] in seen:
            raise ValueError(f"focus request id {item['rid']} is already in the workload")
        seen.add(item["rid"])
        requests.append(item)
    return requests


def _highest(rids: set[str]) -> int:
    """The highest number among the ids of the form `R-<digits>`; 0 when there is none."""
    return max((int(rid[2:]) for rid in rids if _RID.fullmatch(rid)), default=0)


def _draw(
    rng: random.Random,
    world: _World,
    number: int,
    t: int,
    records: list[tuple[str, str]],
    suppliers: list[tuple[str, str]],
) -> dict[str, Any] | None:
    """One request at tick `t`, or None when there is no actor or no resource to act on."""
    apps_with_resources = [app for app in APPS if world.resources.get(app)]
    if not world.actors or not apps_with_resources:
        return None
    actor = rng.choice(world.actors)
    if rng.random() < NOISE:
        app = rng.choice(APPS)
    else:
        app = rng.choice(_department_apps(actor.department))
    if app not in apps_with_resources:
        app = rng.choice(apps_with_resources)
    action = rng.choices(ACTIONS[app], weights=_ACTION_WEIGHTS[app])[0]
    rid = f"R-{number:06d}"
    params: dict[str, Any] = {}
    if action in ("finance.review", "finance.approve") and not records:
        action = "finance.create"
    if action == "procurement.approve_supplier" and not suppliers:
        action = "procurement.create_order"

    if action == "finance.create":
        resource = rng.choice(world.resources[app])
        params = {"record": f"FR-{rid}"}
        records.append((params["record"], resource))
    elif action in ("finance.review", "finance.approve"):
        record, resource = rng.choice(records)
        params = {"record": record}
    elif action == "procurement.create_order":
        resource = rng.choice(world.resources[app])
        params = {"order": f"PO-{rid}", "supplier": f"SUP-{rng.randint(1, _SUPPLIERS)}"}
        if (resource, params["supplier"]) not in suppliers:
            suppliers.append((resource, params["supplier"]))
    elif action == "procurement.approve_supplier":
        resource, supplier = rng.choice(suppliers)
        params = {"supplier": supplier}
    else:
        resource = rng.choice(world.resources[app])
    return {
        "rid": rid, "tick": t, "region": actor.region, "account": actor.account, "action": action,
        "resource": resource, "on_behalf_of": None, "params": params,
    }  # fmt: skip
