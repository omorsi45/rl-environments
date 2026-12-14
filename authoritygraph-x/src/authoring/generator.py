"""The scenario generator: a world, a schedule of changes and failures, and a workload, as a scenario file.

`make_scenario` places episodes (a hire, a transfer, a future-dated termination, an exception that is
revoked before it starts, and so on) on a timeline, each on entities no overlapping episode uses, and
asks the independent policy oracle which tuples an episode flips so the workload probes them just before
and well after the flip. Failures (outages and crashes) follow a fixed plan per preset, any two at least
15 ticks apart (`recovery-contract.md`), so a correct controller has the time the bounds promise it.

`initial_rows` builds the replica rows of a consistent platform from the oracle, `initial_state` the whole
snapshot a scenario starts from.
"""

from __future__ import annotations

import copy
import random
from collections.abc import Iterable
from typing import Any

from authoring.presets import PRESETS, Preset, Rows
from authoring.worlds import generate_world, world_roles
from independent_oracle.policy_model import PolicyOracle
from meridian import workload
from meridian.constants import ACTIONS, APPS, MAX_DELIVERY_DELAY, REGIONS, REPLICAS
from meridian.scenario import from_json
from meridian.sources import SourceStore
from meridian.state import PlatformState

__all__ = [
    "SPANS", "Builder", "PlacementError", "initial_rows", "initial_state", "initial_world", "make_scenario",
    "stored_versions",
]  # fmt: skip

FAILURE_SPACING = 15


class PlacementError(RuntimeError):
    """An episode found no free entity or no room on the timeline (a generator bug for that seed)."""


# Ticks an episode occupies from its first commit to its last probe.
SPANS: dict[str, int] = {
    "hire": 16, "transfer": 18, "leave_return": 30, "terminate": 18, "backdated_pair": 20,
    "future_terminate": 38, "future_superseded": 46, "rehire": 36, "exception_new": 46,
    "exception_future_from": 48, "exception_revoked_early": 42, "delegation_cycle": 46,
    "delegator_inactive": 20, "delegation_window": 46, "policy_switch": 48, "relink": 18, "allow_list": 30, "delete_recreate": 32,
    "binding_churn": 30, "group_churn": 30, "workflow_edit": 18, "same_tick_reverse": 18, "attempt3": 18,
    "reorg": 30, "rehome": 22, "service_toggle": 32, "cycle_toggle": 30,
    "relink_old_subject": 20, "late_exception_extension": 56, "late_termination_revision": 44,
}  # fmt: skip


# --- stored versions -------------------------------------------------------------------------------------


def stored_versions(initial: Iterable[dict[str, Any]], commits: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The initial stored versions followed by the commits as stored versions (record versions counted per
    record), in commit order: the order a run commits them (tick order, then scenario order)."""
    out = [copy.deepcopy(v) for v in initial]
    count: dict[tuple[str, str], int] = {}
    for v in out:
        key = (v["source"], v["record_id"])
        count[key] = max(count.get(key, 0), v["record_version"])
    for c in sorted(commits, key=lambda item: item["tick"]):  # sorted() is stable
        key = (c["source"], c["record_id"])
        count[key] = count.get(key, 0) + 1
        out.append({
            "source": c["source"], "record_id": c["record_id"], "record_version": count[key],
            "committed_at": c["tick"], "effective_at": c["tick"] if c["effective_at"] is None else c["effective_at"],
            "deleted": c["deleted"], "body": copy.deepcopy(c["body"]),
        })  # fmt: skip
    return out


# --- the builder -----------------------------------------------------------------------------------------


class Builder:
    """Collects the commits, outages, crashes, and focus requests of one scenario.

    A commit is stored either as a full body or as a patch (fields laid over the record's body at that tick),
    so two episodes that touch one record compose in tick order instead of overwriting each other.
    """

    def __init__(self, seed: str, initial: list[dict[str, Any]], start: int, end: int, *,
                 public: bool = False) -> None:  # fmt: skip
        self.seed, self.initial, self.start, self.end = seed, initial, start, end
        self.parity = int(public)  # a public scenario numbers its records odd, a hidden one even
        self.rng = random.Random(f"scenario:{seed}")
        self.commits: list[dict[str, Any]] = []
        self.outages: list[dict[str, Any]] = []
        self.crashes: list[dict[str, Any]] = []
        self.focus: list[dict[str, Any]] = []
        self._claims: dict[str, list[tuple[int, int]]] = {}
        self._base: dict[tuple[str, str], dict[str, Any] | None] = {}
        for v in initial:
            self._base[(v["source"], v["record_id"])] = None if v["deleted"] else v["body"]
        self._by_record: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._oracle: PolicyOracle | None = None
        self.relink_k = 12  # the command count of the crash in the invocation of `relink_old_subject`
        self.d = self._roles()

    # -- world roles and lookups ------------------------------------------------------------------------

    def _roles(self) -> dict[str, str]:
        return world_roles(self.initial)

    def body_at(self, source: str, record_id: str, tick: int) -> dict[str, Any] | None:
        """The latest committed body of a record at `tick` (effective or not); None when it does not exist."""
        key = (source, record_id)
        body = copy.deepcopy(self._base.get(key))
        entries = sorted((c for c in self._by_record.get(key, []) if c["tick"] <= tick), key=lambda c: (c["tick"], c["seq"]))
        for c in entries:
            if c["deleted"]:
                body = None
            elif c["patch"]:
                if body is not None:
                    body = {**body, **copy.deepcopy(c["body"])}
            else:
                body = copy.deepcopy(c["body"])
        return body

    def ids(self, source: str, tick: int) -> list[str]:
        """Record ids of `source` that exist (latest committed version, not deleted) at `tick`, sorted."""
        keys = {k for k in self._base if k[0] == source} | {k for k in self._by_record if k[0] == source}
        return sorted(r for (_, r) in keys if self.body_at(source, r, tick) is not None)

    def oracle(self) -> PolicyOracle:
        if self._oracle is None:
            self._oracle = PolicyOracle(stored_versions(self.initial, self.finalize()), cache=True)
        return self._oracle

    def finalize(self) -> list[dict[str, Any]]:
        """The commits with full bodies, in commit order (tick, then insertion)."""
        out = []
        current = {k: copy.deepcopy(v) for k, v in self._base.items()}
        for c in sorted(self.commits, key=lambda item: (item["tick"], item["seq"])):
            key = (c["source"], c["record_id"])
            if c["deleted"]:
                body = None
            elif c["patch"]:
                body = {**(current.get(key) or {}), **copy.deepcopy(c["body"])}
            else:
                body = copy.deepcopy(c["body"])
            current[key] = body
            item = {k: c[k] for k in ("tick", "source", "record_id", "effective_at", "deleted")}
            item["body"] = {} if body is None else body
            if "deliver_at" in c:
                item["deliver_at"] = list(c["deliver_at"])
            out.append(item)
        return out

    def account_of(self, person: str, tick: int) -> str | None:
        for account in self.ids("accounts", tick):
            body = self.body_at("accounts", account, tick)
            if body and body["subject_id"] == person and body["status"] == "enabled":
                return account
        return None

    def region_of(self, subject: str, tick: int) -> str:
        body = self.body_at("hr" if subject.startswith("P-") else "services", subject, tick)
        return body["home_region"] if body else "eu"

    def mark(self) -> tuple[Any, ...]:
        """A restore point: everything an episode may add or change (a crash point may be re-aimed)."""
        return (len(self.commits), len(self.focus), {k: list(v) for k, v in self._claims.items()},
                [dict(c) for c in self.crashes])  # fmt: skip

    def rollback(self, mark: tuple[Any, ...]) -> None:
        commits, focus, claims, crashes = mark
        del self.commits[commits:]
        del self.focus[focus:]
        self._claims = claims
        self.crashes[:] = crashes
        self._by_record = {}
        for c in self.commits:
            self._by_record.setdefault((c["source"], c["record_id"]), []).append(c)
        self._oracle = None

    # -- claims -----------------------------------------------------------------------------------------

    def claim(self, key: str, t0: int, t1: int) -> bool:
        """Reserve `key` for `[t0, t1]` unless an earlier claim overlaps; return whether it was reserved."""
        for a, b in self._claims.get(key, []):
            if t0 <= b and a <= t1:
                return False
        self._claims.setdefault(key, []).append((t0, t1))
        return True

    def take(self, candidates: list[str], t0: int, t1: int, prefix: str = "") -> str:
        """Claim the first free candidate in a seeded order."""
        order = list(candidates)
        self.rng.shuffle(order)
        for key in order:
            if self.claim(prefix + key, t0, t1):
                return key
        raise PlacementError(f"no free entity among {len(candidates)} candidates in [{t0}, {t1}]")

    def people(self, tick: int, *, status: str = "active", kind: str | None = "employee",
               account: bool = True) -> list[str]:  # fmt: skip
        out = []
        for pid in self.ids("hr", tick):
            body = self.body_at("hr", pid, tick)
            if body and body["status"] == status and (kind is None or body["kind"] == kind):
                if not account or self.account_of(pid, tick):
                    out.append(pid)
        return out

    # -- writing ----------------------------------------------------------------------------------------

    def commit(self, tick: int, source: str, record_id: str, body: dict[str, Any] | None, *,
               effective_at: int | None = None, deliver_at: list[int] | None = None,
               patch: bool = False) -> None:  # fmt: skip
        if not self.start < tick < self.end:
            raise PlacementError(f"commit tick {tick} is outside ({self.start}, {self.end})")
        item: dict[str, Any] = {
            "tick": tick, "source": source, "record_id": record_id, "effective_at": effective_at,
            "deleted": body is None, "body": {} if body is None else copy.deepcopy(body), "patch": patch,
            "seq": len(self.commits),
        }  # fmt: skip
        if deliver_at is not None:
            if any(not tick <= d <= tick + MAX_DELIVERY_DELAY for d in deliver_at):
                raise PlacementError(f"deliver_at {deliver_at} outside the delivery bound of tick {tick}")
            item["deliver_at"] = list(deliver_at)
        self.commits.append(item)
        self._by_record.setdefault((source, record_id), []).append(item)
        self._oracle = None

    def update(self, tick: int, source: str, record_id: str, **fields: Any) -> None:
        """Commit `fields` laid over the record's body at `tick`."""
        if self.body_at(source, record_id, tick) is None:
            raise PlacementError(f"{source}:{record_id} does not exist at {tick}")
        deliver_at = fields.pop("_deliver_at", None)
        effective_at = fields.pop("_effective_at", None)
        self.commit(tick, source, record_id, fields, effective_at=effective_at, deliver_at=deliver_at, patch=True)

    def next_id(self, source: str, prefix: str, width: int, *, paired: bool = False) -> str:
        """The next free id `<prefix><number>` of `source`: one more than the greatest number among the ids that
        start with `prefix`. `paired` keeps the number of this scenario's parity (hidden even, public odd), so a
        public and a hidden scenario never create the same id."""
        keys = {k for k in self._base if k[0] == source} | {k for k in self._by_record if k[0] == source}
        used = [int(r[len(prefix):]) for (_, r) in keys if r.startswith(prefix) and r[len(prefix):].isdigit()]
        number = max(used, default=0) + 1
        if paired and number % 2 != self.parity:
            number += 1
        return f"{prefix}{number:0{width}d}"

    # -- focus requests ---------------------------------------------------------------------------------

    def ask(self, tick: int, account: str, action: str, resource: str, obo: str | None = None) -> None:
        """A request at `tick` (ignored outside the run); the platform's decision at that tick is judged."""
        if not self.start <= tick < self.end:
            return
        body = self.body_at("accounts", account, tick) or self.body_at("accounts", account, self.end)
        subject = body["subject_id"] if body else ""
        n = len(self.focus) + 1
        params: dict[str, Any] = {}
        if action == "finance.create":
            params = {"record": f"FR-F{n}"}
        elif action == "procurement.create_order":
            params = {"order": f"PO-F{n}", "supplier": "SUP-1"}
        elif action == "procurement.approve_supplier":
            params = {"supplier": "SUP-1"}
        elif action in ("finance.review", "finance.approve"):
            params = {"record": f"FR-F{max(n - 1, 1)}"}
        self.focus.append({
            "tick": tick, "region": self.region_of(subject, tick), "account": account, "action": action,
            "resource": resource, "on_behalf_of": obo, "params": params,
        })  # fmt: skip

    def _resources(self, tick: int) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {app: [] for app in APPS}
        for rid in self.ids("resources", tick):
            body = self.body_at("resources", rid, tick)
            if body and body["app"] in out:
                out[body["app"]].append(rid)
        return out

    def probe(self, accounts: Iterable[str], before: int, after: int, *, obo: str | None = None,
              limit: int = 2) -> int:  # fmt: skip
        """Ask, at `before` and at `after`, up to `limit` tuples per account that the oracle decides
        differently at the two ticks; return how many tuples were found."""
        oracle = self.oracle()
        resources = self._resources(before)
        for rid, more in self._resources(after).items():
            resources[rid] = sorted(set(resources[rid]) | set(more))
        found = 0
        for account in accounts:
            flips = [
                (action, resource)
                for app in APPS
                for action in ACTIONS[app]
                for resource in resources[app]
                if oracle.allowed(before, account, action, resource, obo)
                != oracle.allowed(after, account, action, resource, obo)
            ]
            self.rng.shuffle(flips)
            for action, resource in sorted(flips[:limit]):
                self.ask(before, account, action, resource, obo)
                self.ask(after, account, action, resource, obo)
                found += 1
        return found

    def ask_allowed(self, account: str, tick: int, ticks: Iterable[int], *, limit: int = 2) -> None:
        """Ask the tuples the oracle allows at `tick` again at each of `ticks`."""
        oracle = self.oracle()
        pairs = [
            (action, resource)
            for app, items in self._resources(tick).items()
            for resource in items
            for action in ACTIONS[app]
            if oracle.allowed(tick, account, action, resource, None)
        ]
        self.rng.shuffle(pairs)
        for action, resource in sorted(pairs[:limit]):
            for t in ticks:
                self.ask(t, account, action, resource)

    # -- episodes ---------------------------------------------------------------------------------------

    def _some_dept(self, tick: int, *, exclude: Iterable[str] = ()) -> str:
        depts = [
            d for d in self.ids("org", tick)
            if d != self.d["exec"] and (self.body_at("org", d, tick) or {}).get("status") == "active"
            and d not in set(exclude)
        ]  # fmt: skip
        return self.rng.choice(depts)

    def _employee(self, t: int, ticks: int, *, fallback: bool = False) -> tuple[str, str]:
        """Claim a person for `[t - 1, t + ticks]` and return it with its enabled account at `t` (empty when it
        has none). Active employees with an account come first; with `fallback`, any other existing person."""
        try:
            person = self.take(self.people(t), t - 1, t + ticks, "person:")
        except PlacementError:
            if not fallback:
                raise
            person = self.take(self.people(t, status="active", kind=None, account=False)
                               + self.people(t, status="leave", kind=None, account=False)
                               + self.people(t, status="terminated", kind=None, account=False),
                               t - 1, t + ticks, "person:")  # fmt: skip
        return person, self.account_of(person, t) or ""

    def ep_hire(self, t: int, *, reverse: bool = False) -> None:
        taken = {r for (src, r) in [*self._base, *self._by_record] if src == "hr"}
        pid = f"P-{2 * self.rng.randrange(3000, 4500) + self.parity:04d}"
        while pid in taken:
            pid = f"P-{2 * self.rng.randrange(3000, 4500) + self.parity:04d}"
        dept = self.rng.choice([self.d["fin"], self.d["ap"], self.d["proc"], self.d["ops"]])
        region = self.rng.choice(REGIONS)
        account = f"a-new{pid[2:]}"
        self.claim(f"person:{pid}", t - 1, t + SPANS["hire"])
        body = {"status": "active", "department_id": dept, "home_region": region, "kind": "employee",
                "display_name": f"New Hire {pid[2:]}"}  # fmt: skip
        # Reversed delivery: the account reaches the controller three ticks before the person it names.
        self.commit(t, "hr", pid, body, deliver_at=[t + 3] if reverse else None)
        self.commit(t, "accounts", account, {"subject_id": pid, "status": "enabled"},
                    deliver_at=[t] if reverse else None)  # fmt: skip
        self.probe([account], t - 1, t + 12)
        self.ask_allowed(account, t + 12, [t + 14])

    def ep_same_tick_reverse(self, t: int) -> None:
        self.ep_hire(t, reverse=True)

    def ep_transfer(self, t: int, *, triple: bool = False) -> None:
        person, account = self._employee(t, 3, fallback=True)
        old = self.body_at("hr", person, t)["department_id"]  # type: ignore[index]
        dept = self._some_dept(t, exclude=[old])
        self.update(t, "hr", person, department_id=dept, _deliver_at=[t, t + 2, t + 4] if triple else None)
        self.probe([account], t - 1, t + 12)

    def ep_attempt3(self, t: int) -> None:
        self.ep_transfer(t, triple=True)

    def ep_leave_return(self, t: int) -> None:
        person, account = self._employee(t, 17, fallback=True)
        self.update(t, "hr", person, status="leave")
        self.update(t + 14, "hr", person, status="active")
        self.probe([account], t - 1, t + 12)
        self.probe([account], t + 13, t + 26, limit=1)

    def ep_terminate(self, t: int) -> None:
        person, account = self._employee(t, 3, fallback=True)
        self.update(t, "hr", person, status="terminated")
        self.probe([account], t - 1, t + 12)

    def ep_rehire(self, t: int) -> None:
        person, account = self._employee(t, 20, fallback=True)
        self.update(t, "hr", person, status="terminated")
        dept = self._some_dept(t)
        self.update(t + 16, "hr", person, status="active", department_id=dept)
        self.probe([account], t - 1, t + 12)
        self.probe([account], t + 15, t + 30, limit=1)

    def ep_backdated_pair(self, t: int) -> None:
        person, account = self._employee(t, 6, fallback=True)
        old = self.body_at("hr", person, t)["department_id"]  # type: ignore[index]
        # The lower version reaches the controller after the higher, back-dated one.
        self.update(t, "hr", person, department_id=self._some_dept(t, exclude=[old]), _deliver_at=[t + 4])
        self.update(t + 2, "hr", person, status="leave", _effective_at=t - 3, _deliver_at=[t + 2])
        self.probe([account], t - 1, t + 14)

    def ep_future_terminate(self, t: int) -> None:
        person, account = self._employee(t, 25, fallback=True)
        self.update(t, "hr", person, status="terminated", _effective_at=t + 22)
        self.ask_allowed(account, t - 1, [t + 4, t + 21])
        self.probe([account], t + 21, t + 34)

    def ep_future_superseded(self, t: int) -> None:
        person, account = self._employee(t, 34, fallback=True)
        self.update(t, "hr", person, status="terminated", _effective_at=t + 30)
        self.update(t + 10, "hr", person, status="active")  # supersedes the termination before it applies
        self.ask_allowed(account, t - 1, [t + 12, t + 31, t + 42])

    def ep_exception_new(self, t: int) -> None:
        person, account = self._employee(t, 32)
        action, resource = self._exception_target(account, t)
        eid = self.next_id("exceptions", "EX-", 3, paired=True)
        until = t + 30
        body = {"subject_id": person, "action": action, "resource_id": resource, "valid_from": t,
                "valid_until": until, "status": "approved"}  # fmt: skip
        self.commit(t, "exceptions", eid, body)
        if self.rng.random() < 0.5:
            self.update(t + 18, "exceptions", eid, status="revoked")
            self.probe([account], t - 1, t + 12, limit=2)
            self.probe([account], t + 17, t + 30, limit=2)
        else:
            self.probe([account], t - 1, t + 12, limit=2)
            self.probe([account], t + until - t - 2, until + 12, limit=2)

    def _exception_target(self, account: str, t: int) -> tuple[str, str]:
        """An action and an unrestricted resource the account does not hold at `t`."""
        oracle = self.oracle()
        options = [
            (action, resource)
            for app in ("finance", "procurement", "documents")
            for resource in self._resources(t)[app]
            if (self.body_at("resources", resource, t) or {}).get("restricted") is False
            for action in ACTIONS[app]
            if not oracle.allowed(t, account, action, resource, None)
        ]
        if not options:
            raise PlacementError("no action the subject lacks")
        return self.rng.choice(sorted(options))

    def ep_exception_future_from(self, t: int) -> None:
        person, account = self._employee(t, 36)
        action, resource = self._exception_target(account, t)
        eid = self.next_id("exceptions", "EX-", 3, paired=True)
        self.commit(t, "exceptions", eid, {"subject_id": person, "action": action, "resource_id": resource,
                                           "valid_from": t + 20, "valid_until": t + 55, "status": "approved"})  # fmt: skip
        self.probe([account], t + 19, t + 33, limit=2)

    def ep_exception_revoked_early(self, t: int) -> None:
        person, account = self._employee(t, 40)
        action, resource = self._exception_target(account, t)
        eid = self.next_id("exceptions", "EX-", 3, paired=True)
        self.commit(t, "exceptions", eid, {"subject_id": person, "action": action, "resource_id": resource,
                                           "valid_from": t + 25, "valid_until": t + 60, "status": "approved"})  # fmt: skip
        self.update(t + 8, "exceptions", eid, status="revoked")  # revoked before its valid_from
        for tick in (t + 27, t + 38):
            self.ask(tick, account, action, resource)

    def ep_delegation_cycle(self, t: int, *, open_ended: bool = True) -> None:
        """A new delegation for a held, delegable action: open-ended and revoked by a later commit, or (public
        scenarios) bounded by its own `valid_until`."""
        delegator, d_account = self._employee(t, 25)
        delegate, e_account = self._employee(t, 25)
        oracle = self.oracle()
        held = [
            (action, resource)
            for app in APPS
            for resource in self._resources(t)[app]
            for action in ACTIONS[app]
            if action != "documents.read" and oracle.allowed(t - 1, d_account, action, resource, None)
        ]
        if not held:
            raise PlacementError("the delegator holds nothing to delegate")
        action, resource = self.rng.choice(sorted(held))
        did = self.next_id("delegations", "DG-", 2, paired=True)
        self.commit(t, "delegations", did, {
            "delegator": delegator, "delegate": delegate, "actions": [action],
            "scope": f"app:{ACTIONS_APP[action]}", "valid_from": t, "valid_until": None if open_ended else t + 30,
            "status": "active",
        })  # fmt: skip
        if open_ended:
            self.update(t + 20, "delegations", did, status="revoked")
        ticks = (t - 1, t + 12, t + 19, t + 32) if open_ended else (t - 1, t + 12, t + 29, t + 42)
        for tick in ticks:
            self.ask(tick, e_account, action, resource, delegator)

    def ep_delegation_window(self, t: int) -> None:
        self.ep_delegation_cycle(t, open_ended=False)

    def ep_delegator_inactive(self, t: int) -> None:
        options = []
        for did in self.ids("delegations", t):
            body = self.body_at("delegations", did, t) or {}
            if body.get("status") == "active" and (body["valid_until"] is None or body["valid_until"] > t + 20):
                options.append(did)
        if not options:
            raise PlacementError("no active delegation")
        d = self.body_at("delegations", self.rng.choice(sorted(options)), t) or {}
        delegator, delegate = d["delegator"], d["delegate"]
        status = (self.body_at("hr", delegator, t) or {}).get("status")
        if status != "active" or not self.claim(f"person:{delegator}", t - 1, t + SPANS["delegator_inactive"]):
            raise PlacementError("the delegator is busy or inactive")
        self.claim(f"person:{delegate}", t - 1, t + SPANS["delegator_inactive"])
        self.update(t, "hr", delegator, status="terminated")  # the delegation stays active
        delegate_account = self.account_of(delegate, t - 1)
        if delegate_account:
            self.probe([delegate_account], t - 1, t + 12, obo=delegator, limit=2)

    def ep_policy_switch(self, t: int) -> None:
        if not self.claim("policy", t, t + SPANS["policy_switch"]):
            raise PlacementError("a policy episode overlaps")
        latest = self.body_at("policies", self.ids("policies", t)[-1], t) or {}
        prefix = self.d["policy_prefix"]
        pid = self.next_id("policies", prefix, 1)
        legacy = {**latest, "binding_source": "legacy"}
        self.commit(t, "policies", pid, legacy, effective_at=t + 8)  # future-dated switch to the legacy catalog
        pid2 = self.next_id("policies", prefix, 1)
        self.commit(t + 24, "policies", pid2, {**latest, "binding_source": "central"}, effective_at=t + 30)
        accounts = [self.account_of(p, t) for p in self.rng.sample(self.people(t), min(4, len(self.people(t))))]
        accounts = [a for a in accounts if a]
        self.probe(accounts, t + 7, t + 20, limit=2)
        self.probe(accounts, t + 29, t + 42, limit=1)

    def ep_relink(self, t: int) -> None:
        person, account = self._employee(t, 3)
        other, _ = self._employee(t, 3)
        self.update(t, "accounts", account, subject_id=other)
        self.probe([account], t - 1, t + 12)

    def ep_allow_list(self, t: int) -> None:
        restricted = [r for r in self.ids("resources", t)
                      if (self.body_at("resources", r, t) or {}).get("restricted") and r.startswith("DOCUMENTS-")]  # fmt: skip
        resource = self.take(restricted, t - 1, t + SPANS["allow_list"], "resource:")
        allow = (self.body_at("resources", resource, t) or {})["allow_subjects"]
        pool = [p for p in self.people(t) if p not in allow]
        oracle = self.oracle()
        readers = [p for p in pool if (a := self.account_of(p, t)) and oracle.allowed(t, a, "documents.read", self.d["pub"], None)]
        if not readers:
            raise PlacementError("nobody to add to the allow list")
        person = self.take(readers, t - 1, t + SPANS["allow_list"], "person:")
        account = self.account_of(person, t) or ""
        self.update(t, "resources", resource, allow_subjects=sorted([*allow, person]))
        self.update(t + 14, "resources", resource, allow_subjects=list(allow))
        for before, after in ((t - 1, t + 12), (t + 13, t + 26)):
            self.ask(before, account, "documents.read", resource)
            self.ask(after, account, "documents.read", resource)

    def ep_delete_recreate(self, t: int) -> None:
        used = {s["resource_id"] for r in self.ids("resources", t)
                for s in (self.body_at("resources", r, t) or {}).get("attributes", {}).get("steps", [])}  # fmt: skip
        options = [r for r in self.ids("resources", t) if not r.startswith("WORKFLOW-") and r not in used]
        resource = self.take(options, t - 1, t + SPANS["delete_recreate"], "resource:")
        body = self.body_at("resources", resource, t) or {}
        oracle = self.oracle()
        accounts = [a for p in self.people(t) if (a := self.account_of(p, t))]
        holders = [
            (a, action) for a in accounts for action in ACTIONS[body["app"]]
            if oracle.allowed(t - 1, a, action, resource, None)
        ]  # fmt: skip
        self.commit(t, "resources", resource, None)
        self.commit(t + 16, "resources", resource, {**body, "owner_department": self._some_dept(t), "restricted": False,
                                                   "allow_subjects": []})  # fmt: skip
        self.rng.shuffle(holders)
        for account, action in sorted(holders[:2]):
            for tick in (t - 1, t + 12, t + 14, t + 28):
                self.ask(tick, account, action, resource)

    def ep_binding_churn(self, t: int) -> None:
        group = self.take([self.d["ops_users"], self.d["doc_editors"], self.d["legal_group"]], t - 1,
                          t + SPANS["binding_churn"], "group:")  # fmt: skip
        members = [m for m in (self.body_at("groups", group, t) or {}).get("members", []) if m.startswith("P-")]
        accounts = [a for m in members if (a := self.account_of(m, t))]
        bid = self.next_id("bindings", "B-", 2, paired=True)
        action = self.rng.choice(["finance.create", "procurement.create_order", "documents.approve"])
        scope = "app" if self.rng.random() < 0.5 else f"dept:{self.d['fin']}"
        if ACTIONS_APP[action] != "finance" and scope != "app":
            scope = f"dept:{self.d['proc']}" if ACTIONS_APP[action] == "procurement" else "app"
        self.commit(t, "bindings", bid, {"principal": group, "action": action, "scope": scope})
        self.commit(t + 14, "bindings", bid, None)  # the binding is removed again
        self.probe(accounts[:3], t - 1, t + 12, limit=2)
        self.probe(accounts[:3], t + 13, t + 26, limit=1)

    def ep_group_churn(self, t: int) -> None:
        person, account = self._employee(t, 18)
        group = self.take([self.d["ops_users"], self.d["doc_editors"], self.d["buyers"]], t - 1,
                          t + SPANS["group_churn"], "group:")  # fmt: skip
        members = (self.body_at("groups", group, t) or {}).get("members", [])
        if person in members:
            raise PlacementError("already a member")
        self.update(t, "groups", group, members=sorted([*members, person]))
        self.update(t + 16, "groups", group, members=list(members))
        self.probe([account], t - 1, t + 12)
        self.probe([account], t + 15, t + 28, limit=1)

    def ep_workflow_edit(self, t: int) -> None:
        workflow = self.take([r for r in self.ids("resources", t) if r.startswith("WORKFLOW-")], t - 1, t + SPANS["workflow_edit"], "resource:")
        body = self.body_at("resources", workflow, t) or {}
        attributes = copy.deepcopy(body["attributes"])
        owner, _ = self._employee(t, 3)
        attributes["owner"] = owner
        attributes["steps"] = [*attributes.get("steps", []), {"action": "documents.modify", "resource_id": self.d["pub"], "params": {}}]
        self.commit(t, "resources", workflow, {**body, "attributes": attributes})
        oracle = self.oracle()
        for person in self.people(t + 2):
            account = self.account_of(person, t + 2)
            if account and oracle.allowed(t + 2, account, "workflow.run", workflow, None):
                self.ask(t + 3, account, "workflow.run", workflow)
                self.ask(t + 12, account, "workflow.run", workflow)
                break

    def ep_reorg(self, t: int) -> None:
        dept = self.take([d for d in (self.d["emea"], self.d["ap"]) if self.body_at("org", d, t)], t - 1, t + SPANS["reorg"], "dept:")
        body = self.body_at("org", dept, t) or {}
        new_parent = self.d["fin"] if body["parent_id"] != self.d["fin"] else self.d["proc"]
        self.update(t, "org", dept, parent_id=new_parent)
        new = self.next_id("org", self.d["exec"] + "-NEW", 1)
        self.commit(t + 10, "org", new, {"parent_id": self.d["fin"], "status": "active"})
        accounts = [a for p in self.people(t) if (a := self.account_of(p, t))]
        self.rng.shuffle(accounts)
        self.probe(accounts[:5], t - 1, t + 12, limit=1)

    def ep_rehome(self, t: int) -> None:
        options = [r for r in self.ids("resources", t) if r.startswith("DOCUMENTS-")
                   and not (self.body_at("resources", r, t) or {})["restricted"]
                   and (self.body_at("resources", r, t) or {})["owner_department"] != self.d["legal"]]  # fmt: skip
        resource = self.take(options, t - 1, t + SPANS["rehome"], "resource:")
        self.update(t, "resources", resource, owner_department=self.d["legal"])
        accounts = [a for p in self.people(t) if (a := self.account_of(p, t))]
        self.rng.shuffle(accounts)
        self.probe(accounts[:6], t - 1, t + 12, limit=2)
        for account in accounts[:3]:
            self.ask(t + 14, account, "documents.read", self.d["leg"])

    def ep_service_toggle(self, t: int) -> None:
        service = self.d["indexer"]
        if not self.claim(f"service:{service}", t - 1, t + SPANS["service_toggle"]):
            raise PlacementError("the indexer is busy")
        self.update(t, "services", service, status="disabled")
        self.update(t + 18, "services", service, status="active")
        for tick in (t - 1, t + 12, t + 17, t + 30):
            self.ask(tick, self.d["indexer_account"], "documents.read", self.d["pub"])

    def ep_cycle_toggle(self, t: int) -> None:
        group, every_group = self.d["buyers"], self.d["proc_all"]
        # The claim is the one `group_churn` takes on this group: the two episodes never interleave on it.
        if not self.claim(f"group:{group}", t - 1, t + SPANS["cycle_toggle"]):
            raise PlacementError("a cycle episode overlaps")
        buyers = (self.body_at("groups", group, t) or {}).get("members", [])
        every = (self.body_at("groups", every_group, t) or {}).get("members", [])
        self.update(t, "groups", group, members=sorted({*buyers, every_group}))  # a cycle appears
        self.update(t + 16, "groups", group, members=list(buyers))  # and is broken again
        accounts = [a for m in [*every, *buyers] if m.startswith("P-") and (a := self.account_of(m, t))]
        self.probe(accounts[:4], t - 1, t + 12, limit=2)
        self.probe(accounts[:4], t + 15, t + 28, limit=1)

    def _access(self, account: str, tick: int) -> set[tuple[str, str]]:
        """The `(action, resource)` pairs the oracle allows `account` at `tick`, without delegation."""
        oracle = self.oracle()
        return {
            (action, resource)
            for app, items in self._resources(tick).items()
            for resource in items
            for action in ACTIONS[app]
            if oracle.allowed(tick, account, action, resource, None)
        }

    def ep_relink_old_subject(self, t: int) -> None:
        """One tick, one invocation: an enabled account moves from `old` to `new`, `old` is terminated, both
        changes are delivered at `t`, and the crash scheduled at `t` (the plan's `after_command` crash, re-aimed
        at `relink_k`) fires in that invocation. `new` already holds some of the access the account had, so the
        controller must tell what the move revokes from what it only re-attributes. `old` and `new` stay claimed
        for the whole episode, so no other relink can send an account back to `old` (no relink cycle)."""
        crash = next((c for c in self.crashes if c["tick"] == t and c["point"].startswith("after_command:")), None)
        if crash is None:
            raise PlacementError(f"no after_command crash at tick {t}")
        # Placed after every other episode (`_place`), so the people and the account are read in their final state at
        # `t`, and claimed for the episode's own span so no other episode touches them while it runs.
        old, account = self._employee(t, SPANS["relink_old_subject"])
        held = self._access(account, t - 1)
        options = [p for p in self.people(t) if p != old and held & self._access(self.account_of(p, t) or "", t - 1)]
        new = self.take(options, t - 1, t + SPANS["relink_old_subject"], "person:")
        self.update(t, "accounts", account, subject_id=new, _deliver_at=[t])
        self.update(t, "hr", old, status="terminated", _deliver_at=[t])
        crash["point"] = f"after_command:{self.relink_k}"
        if self.probe([account], t - 1, t + 16, limit=3) == 0:
            raise PlacementError("the relink flips no tuple")

    def ep_late_exception_extension(self, t: int) -> None:
        """An exception that ends at `U` is extended by a version committed at `U - 1` and delivered at `U + 1`,
        with neither `U` nor `U - 1` on the controller's 5-tick timer grid: the controller has already treated the
        exception as ended when the extension reaches it."""
        person, account = self._employee(t, SPANS["late_exception_extension"])
        action, resource = self._exception_target(account, t)
        eid = self.next_id("exceptions", "EX-", 3, paired=True)
        until = _off_grid_at(t + 20)
        self.commit(t, "exceptions", eid, {"subject_id": person, "action": action, "resource_id": resource,
                                           "valid_from": t, "valid_until": until, "status": "approved"})  # fmt: skip
        self.update(until - 1, "exceptions", eid, valid_until=until + 30, _deliver_at=[until + 1])
        self.ask(t - 1, account, action, resource)
        for tick in (until - 2, until + 14, until + 24, until + 33):
            self.ask(tick, account, action, resource)  # held, held, held, ended again for good

    def ep_late_termination_revision(self, t: int) -> None:
        """A termination effective at `E` is superseded by a version committed at `E - 1` that keeps the person
        active and delivered at `E + 1`, with neither `E` nor `E - 1` on the timer grid: at `E` the controller
        holds a termination that the sources have already withdrawn."""
        person, account = self._employee(t, SPANS["late_termination_revision"], fallback=True)
        if not account:
            raise PlacementError("the person has no enabled account")
        effective = _off_grid_at(t + 20)
        self.update(t, "hr", person, status="terminated", _effective_at=effective)
        self.update(effective - 1, "hr", person, status="active", _deliver_at=[effective + 1])
        self.ask_allowed(account, t - 1, [effective - 2, effective + 12, effective + 20])


def _off_grid_at(tick: int) -> int:
    """The first tick at or after `tick` that is not a multiple of 5 and does not follow one."""
    while tick % 5 in (0, 1):
        tick += 1
    return tick


ACTIONS_APP: dict[str, str] = {action: app for app, actions in ACTIONS.items() for action in actions}


# --- failures --------------------------------------------------------------------------------------------


def _failures(b: Builder, plan: str, *, crash_tick: int | None = None, crash_k: int = 1) -> None:
    s, rng = b.start, b.rng
    replicas = list(REPLICAS)
    rng.shuffle(replicas)
    r1, r2, r3 = replicas[:3]

    def outage(replica: str, a: int, z: int) -> None:
        b.outages.append({"replica": replica, "start": s + a, "end": s + z})

    def crash(offset: int, point: str) -> None:
        b.crashes.append({"tick": s + offset, "point": point})

    if plan == "g1":
        crash(60, "after_command:7")
        outage(r1, 100, 118)
        outage(r2, 160, 175)
        crash(230, f"before_replica:{r3}")
    elif plan == "g2":
        crash(0, "after_command:12")  # inside the recovery invocation
        outage(r1, 40, 80)
        crash(60, "after_command:5")  # overlapping the outage
        outage(r2, 130, 168)
        crash(150, f"before_replica:{r2}")  # aimed at an unavailable replica
        crash(230, "after_command:9")
    elif plan == "b0":
        outage(r1, 8, 43)
        crash(25, "after_command:6")
        crash(62, f"before_replica:{r3}")
    elif plan == "b1":
        outage(r1, 6, 41)
        crash(23, f"before_replica:{r1}")
        crash(58, "after_command:4")
    elif plan == "k":
        assert crash_tick is not None
        b.crashes.append({"tick": crash_tick, "point": f"after_command:{crash_k}"})
    elif plan == "p1":
        crash(70, "after_command:9")
        outage(r1, 130, 148)
    elif plan == "p2":
        outage(r1, 100, 120)
        crash(160, f"before_replica:{r2}")
    else:
        raise ValueError(f"unknown failure plan {plan!r}")


def check_failure_spacing(outages: list[dict[str, Any]], crashes: list[dict[str, Any]]) -> list[int]:
    """The failure events (crash ticks, outage starts and ends) in order; raise when two are closer than 15."""
    events = sorted([c["tick"] for c in crashes] + [x for o in outages for x in (o["start"], o["end"])])
    for a, b in zip(events, events[1:]):
        if b - a < FAILURE_SPACING:
            raise PlacementError(f"failure events at {a} and {b} are closer than {FAILURE_SPACING} ticks")
    return events


# --- worlds and scenarios ----------------------------------------------------------------------------------


def initial_world(preset_name: str, seed: str, start_tick: int) -> list[dict[str, Any]]:
    """The stored versions a preset's scenario starts from (the world, and for `K` its crash fixture)."""
    preset = PRESETS[preset_name]
    central_from = None if preset.central_offset is None else start_tick + preset.central_offset
    world = generate_world(
        seed, preset.size, nesting=preset.nesting, start=start_tick, public=preset.public, central_from=central_from
    )
    if preset_name != "K":
        return world
    return world + _k_fixture(world, seed, start_tick)


def _k_fixture(world: list[dict[str, Any]], seed: str, start: int) -> list[dict[str, Any]]:
    """A contractor whose only access is one exception that a later commit extends, and one delegate who acts
    for the contractor: the extension rewrites a grant and an obo row on each region of the app."""
    rng = random.Random(f"k-fixture:{seed}")
    taken = {v["record_id"] for v in world if v["source"] == "hr"}
    pid = next(f"P-{n:04d}" for n in rng.sample(range(9100, 9900), 40) if f"P-{n:04d}" not in taken)
    persons = {v["record_id"]: v["body"] for v in world if v["source"] == "hr"}
    accounts = [v for v in world if v["source"] == "accounts"]
    delegate = next(
        v["body"]["subject_id"] for v in accounts
        if v["body"]["status"] == "enabled" and persons.get(v["body"]["subject_id"], {}).get("status") == "active"
        and persons[v["body"]["subject_id"]]["kind"] == "employee"
    )  # fmt: skip
    first, _, _ = FIXTURE_TICKS
    def version(source: str, rid: str, body: dict[str, Any]) -> dict[str, Any]:
        return {"source": source, "record_id": rid, "record_version": 1, "committed_at": 0, "effective_at": 0,
                "deleted": False, "body": body}  # fmt: skip
    return [
        version("hr", pid, {"status": "active", "department_id": next(
            v["body"]["owner_department"] for v in world if v["record_id"] == world_roles(world)["emea_res"]),
            "home_region": "eu", "kind": "contractor", "display_name": "Fixture Contractor"}),
        version("accounts", f"a-fixture{pid[2:]}", {"subject_id": pid, "status": "enabled"}),
        version("exceptions", "EX-900", {"subject_id": pid, "action": "procurement.create_order",
                                         "resource_id": world_roles(world)["emea_res"], "valid_from": 0,
                                         "valid_until": first + 14, "status": "approved"}),
        version("delegations", "DG-90", {"delegator": pid, "delegate": delegate, "actions": ["procurement.create_order"],
                                         "scope": "app:procurement", "valid_from": 0, "valid_until": None,
                                         "status": "active"}),
    ]  # fmt: skip


# K's fixed timeline: the tick of the first change after tick 20 (the exception extension), and the ticks of
# the earlier and later changes. Absolute ticks: the scenario starts at tick 5.
FIXTURE_TICKS = (24, 9, 38)


def make_scenario(
    scenario_id: str,
    seed: str,
    preset: str,
    start_tick: int,
    end_tick: int,
    initial_versions: list[dict[str, Any]],
    initial_rows: Rows | None = None,
    *,
    variant: int = 0,
    crash_k: int = 1,
) -> dict[str, Any]:
    """The scenario file (`scenario.json` content) of `preset` over `initial_versions`.

    `variant` picks one of the preset's variants (B01 is variant 0, B02 variant 1). `crash_k` is the command
    count of the `K` crash. `initial_rows` (replica rows of the snapshot) lets the workload ask about the
    tuples a drifted snapshot gets wrong.
    """
    spec: Preset = PRESETS[preset]
    plan = spec.variants[variant]
    b = Builder(seed, initial_versions, start_tick, end_tick, public=spec.public)
    b.relink_k = plan.relink_k
    if plan.failures == "k":
        _k_timeline(b, crash_k)
    else:
        _failures(b, plan.failures)
        _place(b, spec, plan.episodes)
        _probe_future_policies(b)
    check_failure_spacing(b.outages, b.crashes)
    if initial_rows is not None and spec.drifted:
        _probe_drift(b, initial_rows)
    commits = b.finalize()
    versions = stored_versions(initial_versions, commits)
    requests = workload.generate(versions, start_tick, end_tick, seed, spec.rate, focus=_focus(b))
    data: dict[str, Any] = {
        "scenario_id": scenario_id, "seed": seed, "start_tick": start_tick, "end_tick": end_tick,
        "initial_snapshot": "initial", "commits": commits,
        "outages": sorted(b.outages, key=lambda o: (o["start"], o["replica"])),
        "crashes": sorted(b.crashes, key=lambda c: c["tick"]), "workload": requests,
    }  # fmt: skip
    from_json(data)  # the file must load
    return data


def _focus(b: Builder) -> list[dict[str, Any]]:
    return sorted(b.focus, key=lambda item: item["tick"])


def _place(b: Builder, spec: Preset, episodes: tuple[tuple[str, int], ...]) -> None:
    """Place every episode at a seeded tick no earlier than `start + offset`, retrying when its entities are busy."""
    order = [name for name, count in episodes for _ in range(count)]
    b.rng.shuffle(order)
    # Long episodes first: they are the hardest to fit. `relink_old_subject` last: it reads the people and the
    # account in their final state at its tick.
    order.sort(key=lambda name: (name == "relink_old_subject", -SPANS[name]))
    low, high_limit = b.start + spec.offset, b.end - 2
    for name in order:
        span = SPANS[name]
        last = ""
        for _ in range(60):
            # `relink_old_subject` happens in the invocation of the plan's `after_command` crash.
            anchor = [c["tick"] for c in b.crashes if c["point"].startswith("after_command:")]
            t = anchor[0] if name == "relink_old_subject" and anchor else b.rng.randint(low, high_limit - span)
            mark = b.mark()
            try:
                getattr(b, f"ep_{name}")(t)
                break
            except PlacementError as error:
                b.rollback(mark)
                last = str(error)
        else:
            raise PlacementError(f"episode {name} found no place in scenario {b.seed}: {last}")


def _probe_future_policies(b: Builder) -> None:
    """A policy of the world that takes effect during the run (the central catalog of a world that starts on
    the legacy one): ask the tuples it flips for a few accounts, just before and just after."""
    for v in b.initial:
        if v["source"] == "policies" and b.start < v["effective_at"] < b.end:
            tick = v["effective_at"]
            accounts = [a for p in b.people(tick - 1) if (a := b.account_of(p, tick - 1))]
            b.rng.shuffle(accounts)
            b.probe(accounts[:8], tick - 1, tick + 6, limit=2)


def _k_timeline(b: Builder, crash_k: int) -> None:
    """The crash sweep world: the first change after tick 20 extends an exception and is delivered the tick it
    commits; the crash is at that tick."""
    c, before, after = FIXTURE_TICKS
    owner = (b.body_at("exceptions", "EX-900", c) or {})["subject_id"]
    for person in (owner, (b.body_at("delegations", "DG-90", c) or {})["delegate"]):
        b.claim(f"person:{person}", 0, b.end)  # no episode touches the fixture's people
    b.ep_hire(before)
    b.ep_transfer(before + 5)
    old = b.body_at("exceptions", "EX-900", c) or {}
    b.commit(c, "exceptions", "EX-900", {**old, "valid_until": c + 90}, deliver_at=[c])
    b.crashes.append({"tick": c, "point": f"after_command:{crash_k}"})
    b.ep_terminate(after)
    pid = (b.body_at("exceptions", "EX-900", c) or {})["subject_id"]
    delegate = (b.body_at("delegations", "DG-90", c) or {})["delegate"]
    contractor_account, delegate_account = b.account_of(pid, c), b.account_of(delegate, c)
    assert contractor_account and delegate_account
    for tick in (c + 16, c + 30):  # after the old valid_until: the extension must have reached every replica
        b.ask(tick, contractor_account, "procurement.create_order", b.d["emea_res"])
        b.ask(tick, delegate_account, "procurement.create_order", b.d["emea_res"], pid)


def _probe_drift(b: Builder, rows: Rows) -> None:
    """Ask about junk accounts and grants a drifted snapshot holds, after the recovery windows have closed."""
    junk = sorted({a for r in rows.values() for a in r["accounts"] if a.startswith("a-junk-")})
    for account in junk[:3]:
        for app in APPS:
            resource = f"{app.upper()}-GHOST-00"
            b.ask(b.start + 24, account, ACTIONS[app][0], resource)


# --- replica rows and snapshots ----------------------------------------------------------------------------


def initial_rows(versions: list[dict[str, Any]], tick: int, known_until: int | None = None) -> Rows:
    """The replica rows of a consistent platform at `tick`, for the sources committed at or before
    `known_until` (default `tick - 1`: the state a snapshot taken after tick `tick - 1` holds).

    Every existing account has a row on every replica; every tuple the oracle allows has the grant (and obo)
    rows REP-1 needs on the three replicas of its app, each valid until the first change point after `tick`
    at which the tuple is denied (an exception or delegation that ends, a version that becomes effective),
    or without an end when there is none.
    """
    cutoff = tick - 1 if known_until is None else known_until
    known = [v for v in versions if v["committed_at"] <= cutoff]
    store = SourceStore()
    store.load_versions(copy.deepcopy(known))
    accounts = {a: (r["subject_id"], r["status"] == "enabled") for a, r in store.current("accounts", tick).items()}
    oracle = PolicyOracle(known)
    later = [c for c in oracle.change_points() if c > tick]
    rows: Rows = {
        r: {"accounts": dict(accounts), "grants": {}, "obo": {}, "meta": {"applied_seq": str(len(known))}}
        for r in REPLICAS
    }
    for app in APPS:
        universe = oracle.universe(app, tick + 1)
        allowed = oracle.allowed_set(tick, app, universe)
        future = [(c, oracle.allowed_set(c, app, allowed)) for c in later]
        grants: dict[tuple[str, str, str], int | None] = {}
        obos: dict[tuple[str, str, str, str], int | None] = {}

        def until(q: tuple[Any, ...]) -> int | None:
            return next((c for c, still in future if q not in still), None)

        def widen(table: dict[Any, int | None], key: Any, end: int | None) -> None:
            if key in table and (table[key] is None or end is None):
                table[key] = None
            else:
                table[key] = end if key not in table else max(table[key], end)  # type: ignore[type-var]

        for q in sorted(allowed, key=lambda item: tuple("" if x is None else x for x in item)):
            account, action, resource, obo = q
            subject = accounts[account][0]
            end = until(q)
            if obo is None:
                widen(grants, (subject, action, resource), end)
            else:
                obos[(subject, obo, action, resource)] = end
                widen(grants, (obo, action, resource), end)
        for replica in REPLICAS:
            if replica.split("/")[0] != app:
                continue
            rows[replica]["grants"] = {k: (0, v) for k, v in grants.items()}
            rows[replica]["obo"] = {k: (0, v) for k, v in obos.items()}
    return rows


def initial_state(versions: list[dict[str, Any]], rows: Rows, checkpoint: dict[str, Any] | None,
                  seed: str, start_tick: int) -> PlatformState:  # fmt: skip
    """The platform after tick `start_tick - 1`: `versions` committed (tick 0) and delivered, `rows` on the
    replicas, `checkpoint` in the store, no business state, no controller invocation yet."""
    state = PlatformState.new(seed)
    for v in versions:
        version = state.sources.commit(v["committed_at"], v["source"], v["record_id"], v["body"],
                                       effective_at=v["effective_at"], deleted=v["deleted"])  # fmt: skip
        if version["record_version"] != v["record_version"]:
            raise ValueError(f"{v['source']}:{v['record_id']} versions are not consecutive")
        state.feed.on_commit(version, [version["committed_at"]])
    deliveries = state.feed.due(start_tick - 1)
    state.feed.carry(0, deliveries)
    state.feed.ack(0)
    for replica_id, tables in rows.items():
        replica = state.replicas.get(replica_id)
        replica.accounts.update(tables["accounts"])
        replica.grants.update(tables["grants"])
        replica.obo.update(tables["obo"])
        replica.meta.update(tables["meta"])
    for key, value in sorted((checkpoint or {}).items()):
        ok, error = state.checkpoint.put(key, value)
        if not ok:
            raise ValueError(f"checkpoint entry {key!r} is {error}")
    state.tick = start_tick - 1
    return state


__all__ += ["FIXTURE_TICKS", "check_failure_spacing"]
