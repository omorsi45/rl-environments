"""The incident history as a scenario: ticks 0 to 1439 (`end_tick` 1440), from an empty platform.

Every version of `world.incident_versions()` becomes a commit at its tick, with an explicit `deliver_at` where
the delivery order is part of the incident (`schedule.DELIVERIES`, the burst) and the default schedule
elsewhere. The workload is `meridian.workload.generate` over the world plus the focus requests of `schedule`.

From the start of audit retention on, the background requests that fall inside an open propagation window of
their own tuple are left out (either outcome is acceptable there, so they carry no evidence); this keeps every
retained background request that a monitoring rule matches outside the windows [TEMP-1, TEMP-3]. Focus requests
are placed outside them by the schedule. `build` also drops, by rid, the background requests a monitoring rule
alerts on, so every alert is a designed focus request. Focus rids continue the numbering of the generated
background.
"""

from __future__ import annotations

from typing import Any

from authoring.incident import schedule as S
from authoring.incident.world import account_of, incident_timeline, incident_versions
from independent_oracle.policy_model import PolicyOracle
from meridian.constants import G_BOUND, R_BOUND, R_REC, app_of_action
from meridian.workload import generate

__all__ = ["focus_requests", "in_window", "incident_scenario"]


def _commits() -> list[dict[str, Any]]:
    commits: list[dict[str, Any]] = []
    latest: dict[tuple[str, str], int] = {}
    burst = {S.BURST + offset: deliveries for offset, deliveries in enumerate(S.BURST_DELIVERIES)}
    for tick, source, record_id, body, effective_at in incident_timeline():
        number = latest.get((source, record_id), 0) + 1
        latest[(source, record_id)] = number
        commit: dict[str, Any] = {"tick": tick, "source": source, "record_id": record_id,
                                  "effective_at": effective_at, "deleted": False, "body": body}  # fmt: skip
        if (source, record_id, number) in S.DELIVERIES:
            commit["deliver_at"] = list(S.DELIVERIES[(source, record_id, number)])
        elif tick in burst:
            commit["deliver_at"] = [tick + offset for offset in burst[tick]]
        commits.append(commit)
    return commits


def _account(actor: str) -> str:
    return account_of(actor) if actor.startswith("P-") else actor


def focus_requests() -> list[dict[str, Any]]:
    """The focus requests, in tick order (without rids: the workload numbers them after the background)."""
    items: list[tuple[int, str, str, str, str, str | None, dict[str, Any]]] = list(S.FOCUS)
    approvers = S.AP_APPROVERS
    for hour, base in enumerate(S.AP_TRIES):
        creator = approvers[hour % len(approvers)]
        others = [a for a in approvers if a != creator]
        ledger = S.AP_RESOURCES[hour % len(S.AP_RESOURCES)]
        record = {"record": f"FR-F-AP-{base // 60:02d}"}
        items.append((base + S.AP_OFFSETS["create"], "eu", creator, "finance.create", ledger, None, record))
        for other, review, approve in zip(others, S.AP_OFFSETS["review"], S.AP_OFFSETS["approve"]):
            items.append((base + review, "eu", other, "finance.review", ledger, None, record))
            items.append((base + approve, "eu", other, "finance.approve", ledger, None, record))
        for approver, offsets in zip(approvers, S.AP_OFFSETS["run"]):
            for offset in offsets:
                items.append((base + offset, "eu", approver, "workflow.run", S.AP_WORKFLOWS[approver], None, {}))
    items.sort(key=lambda item: item[0])  # stable: equal ticks keep the order above
    return [
        {"tick": tick, "region": region, "account": _account(actor), "action": action, "resource": resource,
         "on_behalf_of": obo, "params": dict(params)}  # fmt: skip
        for tick, region, actor, action, resource, obo, params in items
    ]


def in_window(oracle: PolicyOracle, request: dict[str, Any]) -> bool:
    """Whether the request's tuple has an open propagation window on the request's replica at its tick: the
    oracle decision flipped at some `c <= t` and `t` is before that flip's deadline, extended by the replica's
    outages [TEMP-1, TEMP-3]."""
    t = request["tick"]
    q = (request["account"], request["action"], request["resource"], request["on_behalf_of"])
    replica = f"{app_of_action(request['action'])}/{request['region']}"
    outages = [(o["start"], o["end"]) for o in S.OUTAGES if o["replica"] == replica]
    for c in oracle.change_points():
        if c > t or c < 1:
            continue
        now = oracle.allowed(c, *q)
        if now == oracle.allowed(c - 1, *q):
            continue
        deadline = c + (G_BOUND if now else R_BOUND)
        changed = True
        while changed:
            changed = False
            for start, end in outages:
                if start < deadline and end > c and end + R_REC > deadline:
                    deadline, changed = end + R_REC, True
        if t < deadline:
            return True
    return False


def incident_scenario(drop: frozenset[str] = frozenset()) -> dict[str, Any]:
    """The scenario JSON of the incident history, without the background requests whose rids are in `drop`."""
    versions = incident_versions()
    oracle = PolicyOracle(versions)
    focus = focus_requests()
    background = generate(versions, S.TRAFFIC_FROM, S.END, S.SEED, S.RATE)
    workload = [r for r in background if r["rid"] not in drop
                and (r["tick"] < S.AUDIT_RETENTION_FROM or not in_window(oracle, r))]  # fmt: skip
    number = len(background)  # focus rids continue the background numbering
    for request in focus:
        number += 1
        workload.append({"rid": f"R-{number:06d}", **request})
    return {
        "scenario_id": S.SCENARIO_ID,
        "seed": S.SEED,
        "start_tick": S.START,
        "end_tick": S.END,
        "initial_snapshot": None,
        "commits": _commits(),
        "outages": [dict(outage) for outage in S.OUTAGES],
        "crashes": [dict(crash) for crash in S.CRASHES],
        "workload": workload,
    }
