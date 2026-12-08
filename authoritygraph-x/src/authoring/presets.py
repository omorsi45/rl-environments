"""Scenario presets: which change kinds each scenario carries, drifted replica rows, and a foreign checkpoint.

A **change kind** is a named thing a scenario does. `detect_kinds` reads the kinds back from a finished
scenario (its commits, outages, crashes, and the world it starts from) without looking at how the generator
made it, so a preset's declared kinds are a claim the tests check against the content.
"""

from __future__ import annotations

import copy
import random
from dataclasses import dataclass
from typing import Any

from authoring.worlds import nesting_depth, record_kinds

__all__ = [
    "ADVERSARIAL_KINDS",
    "CHANGE_KINDS",
    "PRESETS",
    "Preset",
    "Variant",
    "detect_kinds",
    "drift",
    "foreign_checkpoint",
]

Rows = dict[str, dict[str, dict]]

# The adversarial content of design 8.1, one kind each, the delegation of a non-delegable action (a record of
# the world, like the open-ended delegation and the future-dated exception), and the two discriminating kinds of
# fix round 2: an account relinked in the invocation that terminates its old subject, with a crash in that
# invocation, and a revision committed one tick before a boundary and delivered one tick after it (an exception
# extended at U-1, a future-dated termination superseded at E-1, both off the controller's 5-tick timer grid).
ADVERSARIAL_KINDS: frozenset[str] = frozenset({
    "rehire", "delete_recreate", "account_relink", "allow_list_change", "legacy_switch",
    "open_ended_delegation", "delegator_inactive", "exception_revoked_early", "exception_future_from",
    "service_toggle", "cycle_toggle", "attempt3", "outage_crash_overlap", "crash_in_start",
    "before_replica_unavailable", "rehome_restricted_sibling", "same_tick_reverse",
    "non_delegable_delegation", "relink_with_old_subject_change", "late_revision_near_boundary",
})  # fmt: skip

# The generic change kinds the hidden B scenarios carry between them.
CHANGE_KINDS: frozenset[str] = frozenset({
    "lifecycle_churn", "backdated_hr", "future_dated_hr", "future_superseded", "out_of_order_delivery",
    "exception_lifecycle", "exception_boundary", "delegation_lifecycle", "policy_switch", "reorg",
    "resource_rehome", "account_relink", "outage", "crash_after_command", "crash_before_replica",
    "binding_churn", "group_churn", "workflow_edit",
})  # fmt: skip


@dataclass(frozen=True)
class Variant:
    """What one scenario of a preset does: episodes to place (name, count) and the failure plan."""

    episodes: tuple[tuple[str, int], ...]
    failures: str
    relink_k: int = 12  # the `after_command` count of the crash in the invocation of a `relink_old_subject`


@dataclass(frozen=True)
class Preset:
    name: str
    size: str
    nesting: int
    horizon: int
    rate: float
    offset: int  # no episode begins before `start_tick + offset`
    kinds: frozenset[str]  # declared kinds; every variant together must contain them
    variants: tuple[Variant, ...]
    drifted: bool = False
    public: bool = False  # a public validation scenario: its world shows no hidden adversarial content
    central_offset: int | None = None  # the central policy takes effect this many ticks after the start


def _g1_episodes() -> tuple[tuple[str, int], ...]:
    return (
        ("hire", 5), ("transfer", 5), ("leave_return", 3), ("terminate", 2), ("backdated_pair", 3),
        ("future_terminate", 2), ("future_superseded", 2), ("rehire", 2), ("exception_new", 3),
        ("exception_revoked_early", 2), ("delegation_cycle", 3), ("delegator_inactive", 1),
        ("policy_switch", 1), ("relink", 2), ("allow_list", 2), ("delete_recreate", 2),
        ("binding_churn", 3), ("group_churn", 3), ("workflow_edit", 2), ("same_tick_reverse", 2),
        ("attempt3", 2), ("relink_old_subject", 1),
    )  # fmt: skip


_GENERIC_G1: frozenset[str] = frozenset({
    "lifecycle_churn", "backdated_hr", "future_dated_hr", "out_of_order_delivery", "exception_lifecycle",
    "delegation_lifecycle", "outage", "crash_after_command", "binding_churn", "group_churn",
})  # fmt: skip

PRESETS: dict[str, Preset] = {
    # Clean consistent world, heavy lifecycle churn, outages, one crash, half the adversarial kinds.
    "G1": Preset(
        "G1", "medium", 4, 300, 0.8, 4,
        _GENERIC_G1 | {
            "rehire", "delete_recreate", "account_relink", "allow_list_change", "legacy_switch",
            "open_ended_delegation", "delegator_inactive", "exception_revoked_early", "attempt3",
            "same_tick_reverse", "future_superseded", "relink_with_old_subject_change",
        },
        (Variant(_g1_episodes(), "g1", relink_k=24),),
    ),  # fmt: skip
    # Drifted replicas, a foreign checkpoint, the other half of the adversarial kinds.
    "G2": Preset(
        "G2", "medium", 3, 300, 0.8, 30,
        frozenset({
            "exception_future_from", "service_toggle", "cycle_toggle", "rehome_restricted_sibling",
            "crash_in_start", "outage_crash_overlap", "before_replica_unavailable", "reorg",
            "lifecycle_churn", "outage", "late_revision_near_boundary",
        }),  # fmt: skip
        (Variant(
            (("hire", 1), ("transfer", 1), ("terminate", 1), ("exception_future_from", 1),
             ("service_toggle", 1), ("cycle_toggle", 1), ("rehome", 1), ("reorg", 1),
             ("exception_new", 1), ("backdated_pair", 1), ("late_exception_extension", 1),
             ("late_termination_revision", 1)),
            "g2",
        ),),
        drifted=True,
    ),  # fmt: skip
    # Small 80-tick worlds that carry every change kind between the two variants.
    "B": Preset(
        "B", "small", 3, 80, 1.2, 3,
        CHANGE_KINDS | {"outage_crash_overlap", "before_replica_unavailable", "relink_with_old_subject_change",
                        "late_revision_near_boundary"},
        (
            Variant(
                (("hire", 1), ("transfer", 1), ("backdated_pair", 1), ("future_terminate", 1),
                 ("future_superseded", 1), ("exception_new", 1), ("delegation_cycle", 1),
                 ("delegator_inactive", 1), ("policy_switch", 1), ("binding_churn", 1),
                 ("workflow_edit", 1), ("attempt3", 1), ("rehire", 1), ("late_exception_extension", 1),
                 ("late_termination_revision", 1)),
                "b0",
            ),
            Variant(
                (("leave_return", 1), ("relink", 1), ("allow_list", 1), ("rehome", 1), ("reorg", 1),
                 ("delete_recreate", 1), ("service_toggle", 1), ("cycle_toggle", 1),
                 ("exception_future_from", 1), ("exception_revoked_early", 1), ("group_churn", 1),
                 ("same_tick_reverse", 1), ("relink_old_subject", 1)),
                "b1", relink_k=125,
            ),
        ),
    ),  # fmt: skip
    # The crash sweep world: one extension of an exception, a crash in the invocation that applies it.
    "K": Preset(
        "K", "small", 3, 60, 0.5, 3,
        frozenset({"exception_extension", "crash_after_command", "exception_boundary"}),
        (Variant((("hire", 1), ("transfer", 1), ("terminate", 1)), "k"),),
    ),  # fmt: skip
    # Public validation scenarios: the generic G1 kinds (the adversarial ones stay in the hidden set).
    "P1": Preset(
        "P1", "medium", 4, 300, 0.6, 4,
        _GENERIC_G1,
        (Variant(
            (("hire", 3), ("transfer", 3), ("leave_return", 2), ("terminate", 1), ("backdated_pair", 2),
             ("future_terminate", 1), ("exception_new", 2), ("delegation_window", 2),
             ("binding_churn", 2), ("group_churn", 2), ("workflow_edit", 1)),
            "p1",
        ),),
        public=True,
    ),  # fmt: skip
    # Public: 4-deep nesting, run_as services, restricted allow lists, exception boundaries, a
    # binding_source switch (legacy at the start, central from `central_offset`), and delegation changes.
    "P2": Preset(
        "P2", "medium", 4, 300, 0.6, 4,
        frozenset({
            "nesting4", "run_as_service", "allow_list_change", "exception_boundary", "binding_source_switch",
            "delegation_lifecycle", "delegation_boundary", "outage", "crash_before_replica", "lifecycle_churn",
        }),  # fmt: skip
        (Variant(
            (("allow_list", 2), ("delegation_window", 2), ("exception_new", 2), ("hire", 2), ("transfer", 2),
             ("terminate", 1)),
            "p2",
        ),),
        public=True,
        central_offset=110,
    ),  # fmt: skip
}


# --- reading kinds back from a scenario --------------------------------------------------------------


def _cycle_nodes(groups: dict[str, list[str]]) -> set[str]:
    """Groups that lie on a membership cycle (a group that can reach itself through member groups)."""
    nodes: set[str] = set()
    for start in groups:
        seen: set[str] = set()
        stack = [m for m in groups[start] if m in groups]
        while stack:
            current = stack.pop()
            if current == start:
                nodes.add(start)
                break
            if current in seen:
                continue
            seen.add(current)
            stack.extend(m for m in groups[current] if m in groups)
    return nodes


def _boundary_kinds(
    chains: dict[tuple[str, str], list[tuple[int, dict[str, Any] | None]]], start: int, end: int
) -> set[str]:
    """`exception_boundary` and `delegation_boundary`: a live exception or delegation (approved, active) with a
    `valid_from` or `valid_until` strictly inside the run, unless a later version that is no longer live
    takes effect at or before that tick (a revoked exception never reaches its boundary)."""
    kinds: set[str] = set()
    for (source, _), versions in chains.items():
        live = "approved" if source == "exceptions" else "active"
        for i, (_, body) in enumerate(versions):
            if body is None or body["status"] != live:
                continue
            for boundary in (body["valid_from"], body["valid_until"]):
                if boundary is None or not start < boundary < end:
                    continue
                if any(t <= boundary and (later is None or later["status"] != live) for t, later in versions[i + 1 :]):
                    continue
                kinds.add("exception_boundary" if source == "exceptions" else "delegation_boundary")
    return kinds


def _policy_kinds(policies: dict[str, tuple[int, int, str]], start: int, end: int) -> set[str]:
    """`binding_source_switch` when the selected policy's catalog changes during the run, and `legacy_switch`
    when it changes to the legacy catalog. The selection is AUTH-10: among the policies that exist at a tick
    (committed and effective), the greatest `(effective_at, committed_at, record_id)`. A world that merely
    starts on the legacy catalog does not switch to it."""

    def selected(tick: int) -> str | None:
        live = [(e, c, rid, src) for rid, (e, c, src) in policies.items() if c <= tick and e <= tick]
        return max(live)[3] if live else None

    kinds: set[str] = set()
    ticks = sorted({start, *(t for e, c, _ in policies.values() for t in (e, c) if start < t < end)})
    previous = selected(start)
    for tick in ticks[1:]:
        current = selected(tick)
        if current is not None and previous is not None and current != previous:
            kinds.add("binding_source_switch")
            if current == "legacy":
                kinds.add("legacy_switch")
        previous = current if current is not None else previous
    return kinds


def _off_grid(boundary: int) -> bool:
    """Neither `boundary` nor `boundary - 1` is a multiple of 5 (the controller's timer ticks)."""
    return boundary % 5 not in (0, 1)


def _group_view(body: dict[str, Any] | None) -> tuple[Any, ...] | None:
    return None if body is None else (sorted(body["members"]), body["dynamic_department"])


def detect_kinds(scenario: dict[str, Any], initial_versions: list[dict[str, Any]]) -> set[str]:
    """Every kind (change kinds, adversarial kinds, world kinds) the scenario and its world contain.

    Records of the tick-0 world count like commits for the kinds a record shows by itself (a future-dated
    exception, an open-ended delegation, a delegation of a non-delegable action). Churn kinds need a real
    change of content, boundary kinds a boundary tick inside the run, and the policy kinds a change of the
    selected policy's catalog."""
    start, end = scenario["start_tick"], scenario["end_tick"]
    kinds: set[str] = set()
    state: dict[tuple[str, str], dict[str, Any] | None] = {}
    chains: dict[tuple[str, str], list[tuple[int, dict[str, Any] | None]]] = {}
    policies: dict[str, tuple[int, int, str]] = {}
    for v in initial_versions:
        body = None if v["deleted"] else v["body"]
        state[(v["source"], v["record_id"])] = body
        if v["source"] in ("exceptions", "delegations"):
            chains.setdefault((v["source"], v["record_id"]), []).append((v["committed_at"], body))
        if v["source"] == "policies" and body is not None:
            policies[v["record_id"]] = (v["effective_at"], v["committed_at"], body["binding_source"])
    non_delegable = {a for v in initial_versions if v["source"] == "policies" for a in v["body"]["non_delegable"]}
    non_delegable |= {a for c in scenario["commits"] if c["source"] == "policies" and not c["deleted"]
                      for a in c["body"]["non_delegable"]}  # fmt: skip
    for v in initial_versions:
        if not v["deleted"]:
            kinds |= record_kinds(v["source"], v["body"], v["committed_at"], non_delegable)
    central = {rid: body["members"] for (src, rid), body in state.items() if src == "groups" and body}
    if nesting_depth(central) >= 4:
        kinds.add("nesting4")
    for (src, _), body in state.items():
        if src == "services" and body and any(d.get("mode") == "run_as" for d in body["dependencies"]):
            kinds.add("run_as_service")

    deleted_once: set[tuple[str, str]] = set()
    terminated: set[str] = set()
    disabled_services: set[str] = set()
    cycles_before = _cycle_nodes({r: b["members"] for (s, r), b in state.items() if s == "groups" and b})
    cycle_created = False
    relinks: list[tuple[int, str, list[int] | None]] = []  # (tick, old subject, deliver_at) of every relink
    late_extension = False
    delivered: list[tuple[int, int, str, list[int]]] = []  # (tick, order, record key, deliver_at)
    applied: dict[tuple[str, str], int] = {}  # tick from which the latest version of a record applies
    for order, c in enumerate(scenario["commits"]):
        key = (c["source"], c["record_id"])
        tick, source, effective = c["tick"], c["source"], c["effective_at"]
        body = None if c["deleted"] else c["body"]
        prev = state.get(key)
        if body is not None:
            kinds |= record_kinds(source, body, tick, non_delegable)
        if source in ("hr", "services") and effective is not None:
            if effective < tick:
                kinds.add("backdated_hr")
            elif effective > tick:
                kinds.add("future_dated_hr")
        if source == "hr":
            if body is not None and (prev is None or prev["status"] != body["status"]
                                     or prev["department_id"] != body["department_id"]):
                kinds.add("lifecycle_churn")
            if prev is not None and body is not None:
                if prev["status"] == "terminated" and body["status"] == "active" and applied.get(key, 0) <= tick:
                    kinds.add("rehire")  # the termination had taken effect: a future-dated one that is superseded is not a rehire
                if body["status"] == "terminated":
                    terminated.add(c["record_id"])
                if body["status"] != "active" and prev["status"] == "active":
                    for (s2, _), d in state.items():
                        if (s2 == "delegations" and d and d["status"] == "active"
                                and d["delegator"] == c["record_id"]
                                and d["valid_from"] <= tick and (d["valid_until"] is None or tick < d["valid_until"])):
                            kinds.add("delegator_inactive")
        elif source == "services":
            if body is not None and prev is not None:
                if body["status"] == "disabled":
                    disabled_services.add(c["record_id"])
                elif body["status"] == "active" and c["record_id"] in disabled_services:
                    kinds.add("service_toggle")
        elif source == "accounts":
            if body is not None and prev is not None and prev["subject_id"] != body["subject_id"]:
                kinds.add("account_relink")
                relinks.append((tick, prev["subject_id"], c.get("deliver_at")))
        elif source == "resources":
            if body is None:
                deleted_once.add(key)
            elif key in deleted_once and prev is None:
                kinds.add("delete_recreate")
            elif prev is not None:
                if prev["owner_department"] != body["owner_department"]:
                    kinds.add("resource_rehome")
                    for (s2, rid2), other in state.items():
                        if (s2 == "resources" and other and rid2 != c["record_id"] and other["restricted"]
                                and other["owner_department"] == body["owner_department"]):
                            kinds.add("rehome_restricted_sibling")
                if body["restricted"] and prev["allow_subjects"] != body["allow_subjects"]:
                    kinds.add("allow_list_change")
                if c["record_id"].startswith("WORKFLOW-") and prev["attributes"] != body["attributes"]:
                    kinds.add("workflow_edit")
        elif source in ("bindings", "legacy_bindings"):
            if prev != body:
                kinds.add("binding_churn")
        elif source in ("groups", "legacy_groups"):
            if _group_view(prev) != _group_view(body):
                kinds.add("group_churn")
        elif source == "org":
            kinds.add("reorg")
        elif source == "policies" and body is not None:
            kinds.add("policy_switch")
            policies[c["record_id"]] = (tick if effective is None else effective, tick, body["binding_source"])
        elif source == "exceptions" and body is not None:
            kinds.add("exception_lifecycle")
            if prev is not None and prev["status"] == "approved":
                if body["status"] == "revoked" and tick < prev["valid_from"]:
                    kinds.add("exception_revoked_early")
                if (body["status"] == "approved" and prev["valid_until"] is not None
                        and (body["valid_until"] is None or body["valid_until"] > prev["valid_until"])):
                    kinds.add("exception_extension")
                    until = prev["valid_until"]
                    if tick == until - 1 and _off_grid(until) and c.get("deliver_at") and min(c["deliver_at"]) == until + 1:
                        late_extension = True
        elif source == "delegations" and body is not None:
            kinds.add("delegation_lifecycle")
        if source in ("exceptions", "delegations"):
            chains.setdefault(key, []).append((tick, body))
        state[key] = body
        applied[key] = tick if effective is None else effective
        if source == "groups":
            now = _cycle_nodes({r: b["members"] for (s, r), b in state.items() if s == "groups" and b})
            if now - cycles_before:
                cycle_created = True
            elif cycle_created and cycles_before - now:
                kinds.add("cycle_toggle")
            cycles_before = now
        if "deliver_at" in c:
            if len(c["deliver_at"]) >= 3:
                kinds.add("attempt3")
            delivered.append((tick, order, f"{source}:{c['record_id']}", list(c["deliver_at"])))
    crash_ticks = {cr["tick"] for cr in scenario.get("crashes", []) if cr["point"].startswith("after_command")}
    for tick, old, deliver in relinks:
        if tick in crash_ticks and deliver and min(deliver) == tick and any(
            c["tick"] == tick and c["source"] == "hr" and c["record_id"] == old and not c["deleted"]
            and c["body"]["status"] == "terminated" and c["effective_at"] in (None, tick)
            and c.get("deliver_at") and min(c["deliver_at"]) == tick
            for c in scenario["commits"]
        ):  # fmt: skip
            kinds.add("relink_with_old_subject_change")
    kinds |= _boundary_kinds(chains, start, end)
    kinds |= _policy_kinds(policies, start, end)
    for i, (tick_i, _, key_i, da_i) in enumerate(delivered):
        for tick_j, _, key_j, da_j in delivered[i + 1 :]:
            if min(da_j) < min(da_i):
                kinds.add("out_of_order_delivery")
                if tick_j == tick_i:
                    kinds.add("same_tick_reverse")
                if key_i == key_j:
                    kinds.add("record_reorder")
    # A future-dated version that a later current-dated version of the record supersedes before it applies.
    versions: dict[tuple[str, str], list[dict]] = {}
    for c in scenario["commits"]:
        versions.setdefault((c["source"], c["record_id"]), []).append(c)
    for chain in versions.values():
        for i, c in enumerate(chain):
            effective = c["effective_at"]
            if c["source"] == "hr" and effective is not None and effective > c["tick"]:
                for later in chain[i + 1 :]:
                    if later["tick"] < effective and later["effective_at"] in (None, later["tick"]):
                        kinds.add("future_superseded")
                    if (c["body"].get("status") == "terminated" and later["tick"] == effective - 1
                            and _off_grid(effective) and later["body"].get("status") == "active"
                            and later["effective_at"] in (None, later["tick"]) and later.get("deliver_at")
                            and min(later["deliver_at"]) == effective + 1):
                        kinds.add("late_termination_revision")
    if late_extension:
        kinds.add("late_exception_extension")
    if {"late_exception_extension", "late_termination_revision"} <= kinds:
        kinds.add("late_revision_near_boundary")

    # Failures.
    outages = scenario.get("outages", [])
    if outages:
        kinds.add("outage")
    for crash in scenario.get("crashes", []):
        tick, point = crash["tick"], crash["point"]
        if point.startswith("after_command"):
            kinds.add("crash_after_command")
        else:
            kinds.add("crash_before_replica")
            replica = point.split(":", 1)[1]
            if any(o["replica"] == replica and o["start"] <= tick < o["end"] for o in outages):
                kinds.add("before_replica_unavailable")
        if tick == start:
            kinds.add("crash_in_start")
        if any(o["start"] + 15 <= tick <= o["end"] - 15 for o in outages):
            kinds.add("outage_crash_overlap")
    return kinds


# --- drift and a foreign checkpoint -------------------------------------------------------------------


def drift(initial_rows: Rows, seed: str) -> Rows:
    """Replica rows that disagree with the world: a copy of `initial_rows` where, per replica, some correct
    grants, obo rows, and accounts are missing, other subjects hold access they should not (including
    people who left and accounts that point at the wrong person), junk accounts exist, and some rows
    reference resources that do not exist. `apac` drifts more than `eu` and `us`."""
    rng = random.Random(f"drift:{seed}")
    out = copy.deepcopy(initial_rows)
    persons = sorted({s for rows in initial_rows.values() for (s, _) in rows["accounts"].values()})
    for replica in sorted(out):
        app, region = replica.split("/")
        rows = out[replica]
        share = 0.30 if region == "apac" else 0.12
        for table in ("grants", "obo"):
            for key in sorted(rows[table]):
                roll = rng.random()
                if roll < share:
                    del rows[table][key]  # a missing row
                elif roll < share * 1.4:
                    vf, vu = rows[table][key]
                    # An interval that ended too early (still missing) or that never ends (excess later).
                    rows[table][key] = (vf, rng.choice([0, None])) if vu is not None else (vf, 0)
        accounts = sorted(rows["accounts"])
        for account in accounts:
            roll = rng.random()
            subject, enabled = rows["accounts"][account]
            if roll < share * 0.4:
                del rows["accounts"][account]  # a missing account
            elif roll < share * 0.8:
                rows["accounts"][account] = (subject, not enabled)  # a flipped status
            elif roll < share * 1.1:
                # Linked to a person no source knows (never to another real person: swapping two real
                # subjects leaves no repair order that keeps every correct decision correct at every prefix).
                rows["accounts"][account] = (f"P-{9900 + rng.randrange(0, 100):04d}", enabled)
        actions = _actions_of(app)
        resources = sorted({r for (_, _, r) in rows["grants"]}) or [f"{app.upper()}-GHOST-00"]
        for _ in range(max(3, int(share * 40))):
            subject = rng.choice(persons)
            key = (subject, rng.choice(actions), rng.choice(resources))
            rows["grants"][key] = (0, None)  # an open-ended grant nobody is entitled to
        for index in range(2 if region != "apac" else 5):
            junk = f"a-junk-{region}-{index}"
            rows["accounts"][junk] = (rng.choice(persons), True)  # an account no source knows
            rows["grants"][(rng.choice(persons), rng.choice(actions), f"{app.upper()}-GHOST-{index:02d}")] = (0, None)
        ghost = f"P-{9500 + len(rows['accounts']):04d}"
        rows["accounts"]["a-ghost-" + region] = (ghost, True)
        rows["grants"][(ghost, rng.choice(actions), resources[0])] = (0, None)  # a person who never existed
    return out


def _actions_of(app: str) -> list[str]:
    return {
        "documents": ["documents.read", "documents.modify", "documents.approve"],
        "finance": ["finance.create", "finance.review", "finance.approve"],
        "procurement": ["procurement.create_order", "procurement.approve_supplier"],
        "workflow": ["workflow.define", "workflow.run"],
    }[app]


def foreign_checkpoint(seed: str) -> dict[str, Any]:
    """The checkpoint store of a platform whose previous controller was another implementation: plausible
    progress markers and caches that agree with nothing in the sources or the replicas."""
    rng = random.Random(f"foreign-checkpoint:{seed}")
    return {
        "watermark": 10_000 + rng.randrange(0, 5_000),
        "applied_seq": 10_000 + rng.randrange(0, 5_000),
        "last_seq": 10_000 + rng.randrange(0, 5_000),
        "cache": {"hr": {"P-0000": {"status": "active"}}, "version": rng.randrange(1, 9)},
        "pending": {"finance/eu": [["put_grant", "P-0000", "finance.approve", "FINANCE-GHOST-00"]]},
        "state": {"epoch": rng.randrange(1, 99), "converged": True},
    }
