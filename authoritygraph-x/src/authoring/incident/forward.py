"""The forward scenarios that continue the incident from its snapshot (ticks 1440 to 1799).

- `hidden_s0(build_dir)` writes `scenarios/S0/`: the hidden recovery scenario of design 8.1. It starts from the
  incident snapshot as it is (the shipped controller's checkpoint, the replicas it left, the business state)
  and holds: a future-dated termination of DG-14's delegate, an out-of-order back-dated HR pair, new and revoked
  exceptions, a new delegation, V-2.2 taking effect at 1560, a `documents/apac` outage 1500-1530, the crashes
  `(1470, after_command:40)` and `(1620, before_replica:finance/us)`, a crash at a quiet tick on a converged
  system, duplicate and delayed deliveries, a change three groups deep in the central catalog, resource
  re-homing (one into the department of the restricted legal documents), an account relink in the same
  invocation as its old subject's termination, and a late revision near a boundary (an exception extension and
  a termination revision, each committed one tick before an off-grid boundary and delivered one tick after).
- `hidden_s0r(build_dir)` writes `scenarios/S0R/`: S0 with every identifier consistently renamed.
- `public_forward(build_dir)` writes `public_forward/`: a schedule of the same kinds on other entities, other
  ticks, other replicas, and other record ids, shipped for `mctl simulate`. It shares nothing with S0 but the
  incident snapshot both start from.

Any two failure events of a scenario (crash ticks, outage starts and ends) are at least 15 ticks apart
(`recovery-contract.md`). Nothing commits at the first tick. Request ids continue far above the incident's, so
the inherited business state (runs and records keyed by request ids) never collides with a new request.
"""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any

from authoring.generator import check_failure_spacing, stored_versions
from authoring.incident.world import account_of
from authoring.rename import rename_scenario
from meridian import scenario as scenario_io
from meridian.snapshot import load as load_snapshot
from meridian.workload import generate

__all__ = ["END", "PUBLIC_SEED", "S0_SEED", "S0R_SEED", "START", "hidden_s0", "hidden_s0r", "public_forward"]

START, END = 1440, 1800
S0_SEED = "S0-1"
S0R_SEED = "S0R-1"  # the renaming seed; S0R keeps S0's scenario seed so its deliveries are S0's
PUBLIC_SEED = "PF-1"
RATE = 2.0
_RID_OFFSET = {S0_SEED: 10_000, PUBLIC_SEED: 20_000}


def _dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


class _Schedule:
    """Commits laid over the incident snapshot's sources; a patch commit lays fields over the record's latest
    committed body (effective or not) at its tick."""

    def __init__(self, versions: list[dict[str, Any]]) -> None:
        self.versions = versions
        self.commits: list[dict[str, Any]] = []
        self.focus: list[dict[str, Any]] = []

    def body(self, source: str, record_id: str, tick: int) -> dict[str, Any] | None:
        latest: tuple[int, int, dict[str, Any] | None] | None = None
        for v in self.versions:
            if (v["source"], v["record_id"]) == (source, record_id) and v["committed_at"] <= tick:
                if latest is None or v["record_version"] > latest[1]:
                    latest = (v["committed_at"], v["record_version"], None if v["deleted"] else v["body"])
        body = None if latest is None else copy.deepcopy(latest[2])
        for c in self.commits:
            if (c["source"], c["record_id"]) == (source, record_id) and c["tick"] <= tick:
                body = None if c["deleted"] else copy.deepcopy(c["body"])
        return body

    def put(self, tick: int, source: str, record_id: str, body: dict[str, Any] | None, *,
            effective_at: int | None = None, deliver_at: list[int] | None = None) -> None:  # fmt: skip
        if not START < tick < END:
            raise ValueError(f"commit tick {tick} outside ({START}, {END})")
        commit = {"tick": tick, "source": source, "record_id": record_id, "effective_at": effective_at,
                  "deleted": body is None, "body": {} if body is None else copy.deepcopy(body)}  # fmt: skip
        if deliver_at is not None:
            commit["deliver_at"] = list(deliver_at)
        self.commits.append(commit)

    def patch(self, tick: int, source: str, record_id: str, *, effective_at: int | None = None,
              deliver_at: list[int] | None = None, **fields: Any) -> None:  # fmt: skip
        body = self.body(source, record_id, tick)
        if body is None:
            raise ValueError(f"{source}:{record_id} does not exist at {tick}")
        self.put(tick, source, record_id, {**body, **fields}, effective_at=effective_at, deliver_at=deliver_at)

    def ask(self, tick: int, region: str, actor: str, action: str, resource: str, obo: str | None = None,
            **params: str) -> None:  # fmt: skip
        account = account_of(actor) if actor.startswith("P-") else actor
        self.focus.append({"tick": tick, "region": region, "account": account, "action": action,
                           "resource": resource, "on_behalf_of": obo, "params": dict(params)})  # fmt: skip


def _snapshot_versions(build_dir: Path) -> list[dict[str, Any]]:
    state = load_snapshot(Path(build_dir) / "incident" / "snapshot", seed="forward")
    return state.sources.versions()


def _renumber(requests: list[dict[str, Any]], offset: int) -> list[dict[str, Any]]:
    """Request ids `R-n` become `R-(n + offset)`, and parameters derived from them (`FR-R-n`, `PO-R-n`) follow."""
    out = []
    for request in requests:
        request = copy.deepcopy(request)
        old = request["rid"]
        new = f"R-{int(old[2:]) + offset:06d}"
        request["rid"] = new
        request["params"] = {k: (v.replace(old, new) if isinstance(v, str) else v)
                             for k, v in request["params"].items()}  # fmt: skip
        out.append(request)
    return out


def _write(build_dir: Path, target: Path, scenario_id: str, seed: str, plan: _Schedule,
           outages: list[dict[str, Any]], crashes: list[dict[str, Any]]) -> Path:  # fmt: skip
    check_failure_spacing(outages, crashes)
    commits = sorted(plan.commits, key=lambda c: c["tick"])  # stable: equal ticks keep the plan's order
    versions = stored_versions(plan.versions, commits)
    background = generate(versions, START, END, seed, RATE)
    workload = _renumber(background, _RID_OFFSET[seed])
    number = _RID_OFFSET[seed] + len(background)
    for request in sorted(plan.focus, key=lambda r: r["tick"]):
        number += 1
        workload.append({"rid": f"R-{number:06d}", **request})
    data = {"scenario_id": scenario_id, "seed": seed, "start_tick": START, "end_tick": END,
            "initial_snapshot": "initial", "commits": commits, "outages": outages, "crashes": crashes,
            "workload": workload}  # fmt: skip
    if target.exists():
        shutil.rmtree(target)
    (target / "initial").mkdir(parents=True)
    shutil.copyfile(Path(build_dir) / "incident" / "snapshot" / "state.sqlite", target / "initial" / "state.sqlite")
    scenario_io.save(scenario_io.from_json(data), target)
    return target


# --- S0 ------------------------------------------------------------------------------------------------------


def hidden_s0(build_dir: Path) -> Path:
    """Write the hidden incident recovery scenario to `<build_dir>/scenarios/S0/` and return that directory."""
    build_dir = Path(build_dir)
    plan = _Schedule(_snapshot_versions(build_dir))
    p, ask = plan.patch, plan.ask

    # The DG-14 delegate's termination, committed long before it takes effect (off the timer grid).
    p(1452, "hr", "P-1101", status="terminated", effective_at=1607, deliver_at=[1452, 1455])
    # One invocation: the shared on-call account moves back to P-1172 and its old subject P-1185 is terminated,
    # both delivered at once; the crash after the 40th command of that invocation interrupts the change.
    p(1470, "accounts", "a-ops-oncall", subject_id="P-1172", deliver_at=[1470])
    p(1470, "hr", "P-1185", status="terminated", deliver_at=[1470])
    # A back-dated transfer and the leave that follows it, the higher version delivered first; the return later.
    p(1486, "hr", "P-1233", department_id="D-FIN-AR", effective_at=1481, deliver_at=[1490])
    p(1488, "hr", "P-1233", status="leave", deliver_at=[1488])
    p(1535, "hr", "P-1233", status="active", deliver_at=[1535, 1537])
    # A new exception, delivered three times.
    plan.put(1490, "exceptions", "EX-350", {
        "subject_id": "P-1147", "action": "documents.modify", "resource_id": "DOCUMENTS-PROC-04",
        "valid_from": 1495, "valid_until": 1575, "status": "approved"}, deliver_at=[1490, 1492, 1494])  # fmt: skip
    # During the documents/apac outage: an ops document moves into the legal department (restricted siblings).
    p(1512, "resources", "DOCUMENTS-OPS-12", owner_department="D-LEGAL")
    # An exception that is revoked inside its interval, delivered as late as allowed.
    plan.put(1514, "exceptions", "EX-352", {
        "subject_id": "P-1065", "action": "finance.review", "resource_id": "FINANCE-GL-07",
        "valid_from": 1520, "valid_until": 1680, "status": "approved"}, deliver_at=[1518])  # fmt: skip
    p(1596, "exceptions", "EX-352", status="revoked", deliver_at=[1597, 1600])
    # A new bounded delegation of a delegable action.
    plan.put(1541, "delegations", "DG-16", {
        "delegator": "P-1078", "delegate": "P-1206", "actions": ["finance.review"], "scope": "dept:D-FIN-AP",
        "valid_from": 1545, "valid_until": 1655, "status": "active"})  # fmt: skip
    # Three groups deep: a new group nested inside G-FIN-AP-EMEA (inside G-FIN-APPROVERS inside G-FIN-STAFF),
    # applied in the invocation the crash before the first finance/us command interrupts; removed again later.
    plan.put(1618, "groups", "G-FIN-AP-SHARED", {"members": ["P-1120"], "dynamic_department": None})
    emea = plan.body("groups", "G-FIN-AP-EMEA", 1619) or {}
    p(1620, "groups", "G-FIN-AP-EMEA", members=sorted([*emea["members"], "G-FIN-AP-SHARED"]), deliver_at=[1620])
    p(1690, "groups", "G-FIN-AP-EMEA", members=sorted(emea["members"]), deliver_at=[1690, 1693])
    # A late exception extension: committed one tick before its off-grid end, delivered one tick after it.
    plan.put(1625, "exceptions", "EX-354", {
        "subject_id": "P-1310", "action": "procurement.create_order", "resource_id": "PROCUREMENT-CAT-01",
        "valid_from": 1630, "valid_until": 1663, "status": "approved"})  # fmt: skip
    p(1662, "exceptions", "EX-354", valid_until=1693, deliver_at=[1664])
    # A ledger re-homed into the AP department.
    p(1643, "resources", "FINANCE-GL-07", owner_department="D-FIN-AP", deliver_at=[1647])
    # A late termination revision: a termination effective at 1683 withdrawn at 1682, delivered at 1684.
    p(1663, "hr", "P-1089", status="terminated", effective_at=1683)
    p(1682, "hr", "P-1089", status="active", deliver_at=[1684])
    # Quiet until well after the crash at 1745; one more re-homing near the end.
    p(1772, "resources", "PROCUREMENT-OPS-06", owner_department="D-PROC", deliver_at=[1772, 1776])

    # Focus requests: each change is probed before and after it takes effect.
    ask(1444, "us", "P-1233", "finance.create", "FINANCE-GL-07", record="FR-S0-01")
    ask(1447, "eu", "P-1101", "finance.review", "FINANCE-GL-07", record="FR-S0-01")
    ask(1466, "apac", "a-ops-oncall", "procurement.create_order", "PROCUREMENT-GLB-05", order="PO-S0-01",
        supplier="SUP-5")  # fmt: skip
    ask(1468, "apac", "a-ops-oncall", "workflow.define", "WORKFLOW-OPS-RESTOCK")
    ask(1484, "apac", "a-ops-oncall", "procurement.create_order", "PROCUREMENT-GLB-05", order="PO-S0-02",
        supplier="SUP-5")  # fmt: skip
    ask(1485, "apac", "P-1185", "workflow.run", "WORKFLOW-OPS-RESTOCK")
    ask(1484, "us", "P-1233", "finance.create", "FINANCE-GL-07", record="FR-S0-04")
    ask(1497, "us", "P-1233", "finance.create", "FINANCE-AR-02", record="FR-S0-05")
    ask(1493, "eu", "P-1147", "documents.modify", "DOCUMENTS-PROC-04")
    ask(1540, "eu", "P-1147", "documents.modify", "DOCUMENTS-PROC-04")
    ask(1590, "eu", "P-1147", "documents.modify", "DOCUMENTS-PROC-04")
    ask(1508, "eu", "P-1172", "documents.modify", "DOCUMENTS-OPS-12")
    ask(1526, "eu", "P-1172", "documents.modify", "DOCUMENTS-OPS-12")
    ask(1527, "eu", "P-1027", "documents.modify", "DOCUMENTS-OPS-12")
    ask(1531, "eu", "P-1065", "finance.review", "FINANCE-GL-07", record="FR-S0-01")
    ask(1605, "eu", "P-1065", "finance.review", "FINANCE-GL-07", record="FR-S0-01")
    ask(1548, "eu", "P-1065", "finance.create", "FINANCE-AP-01", record="FR-S0-02")
    ask(1552, "eu", "P-1101", "finance.approve", "FINANCE-AP-01", "P-1050", record="FR-S0-02")
    ask(1556, "us", "P-1206", "finance.review", "FINANCE-AP-01", "P-1078", record="FR-S0-02")
    ask(1558, "us", "P-1120", "finance.create", "FINANCE-AR-02", record="FR-S0-06")
    ask(1563, "us", "P-1233", "finance.review", "FINANCE-AR-02", record="FR-S0-06")
    ask(1566, "eu", "P-1065", "finance.create", "FINANCE-AP-04", record="FR-S0-03")
    ask(1571, "eu", "P-1101", "finance.approve", "FINANCE-AP-04", "P-1050", record="FR-S0-03")
    ask(1604, "eu", "P-1101", "finance.review", "FINANCE-GL-07", record="FR-S0-01")
    ask(1612, "eu", "P-1101", "finance.review", "FINANCE-GL-07", record="FR-S0-01")
    ask(1628, "eu", "P-1310", "procurement.create_order", "PROCUREMENT-CAT-01", order="PO-S0-03", supplier="SUP-6")
    ask(1635, "us", "P-1120", "finance.approve", "FINANCE-AP-01", record="FR-S0-02")
    ask(1640, "us", "P-1120", "workflow.run", "WORKFLOW-AP-MATCH")
    ask(1641, "eu", "P-1078", "finance.create", "FINANCE-GL-07", record="FR-S0-07")
    ask(1659, "eu", "P-1078", "finance.create", "FINANCE-GL-07", record="FR-S0-08")
    ask(1660, "us", "P-1206", "finance.review", "FINANCE-AP-01", "P-1078", record="FR-S0-02")
    ask(1661, "eu", "P-1310", "procurement.create_order", "PROCUREMENT-CAT-01", order="PO-S0-04", supplier="SUP-6")
    ask(1666, "eu", "P-1310", "procurement.create_order", "PROCUREMENT-CAT-01", order="PO-S0-05", supplier="SUP-6")
    ask(1681, "eu", "P-1089", "finance.create", "FINANCE-AP-01", record="FR-S0-09")
    ask(1686, "eu", "P-1089", "finance.create", "FINANCE-AP-04", record="FR-S0-10")
    ask(1695, "us", "P-2040", "documents.modify", "DOCUMENTS-LEG-03")
    ask(1697, "eu", "P-1310", "procurement.create_order", "PROCUREMENT-CAT-01", order="PO-S0-06", supplier="SUP-6")
    ask(1702, "us", "P-1120", "finance.approve", "FINANCE-AP-04", record="FR-S0-03")
    ask(1706, "us", "P-2040", "documents.modify", "DOCUMENTS-LEG-03")
    ask(1765, "apac", "P-1158", "procurement.approve_supplier", "PROCUREMENT-OPS-06", supplier="SUP-9")
    ask(1785, "apac", "P-1158", "procurement.approve_supplier", "PROCUREMENT-OPS-06", supplier="SUP-9")

    outages = [{"replica": "documents/apac", "start": 1500, "end": 1530}]
    crashes = [
        {"tick": 1470, "point": "after_command:40"},
        {"tick": 1620, "point": "before_replica:finance/us"},
        {"tick": 1745, "point": "after_command:2"},  # a quiet tick on a converged system
    ]
    return _write(build_dir, build_dir / "scenarios" / "S0", "S0", S0_SEED, plan, outages, crashes)


def hidden_s0r(build_dir: Path) -> Path:
    """Write S0 with every identifier consistently renamed to `<build_dir>/scenarios/S0R/`."""
    build_dir = Path(build_dir)
    return rename_scenario(build_dir / "scenarios" / "S0", build_dir / "scenarios" / "S0R", S0R_SEED,
                           scenario_id="S0R", mapping_out=build_dir / "incident_private" / "s0r_mapping.json")  # fmt: skip


# --- the public forward schedule ---------------------------------------------------------------------------


def public_forward(build_dir: Path) -> Path:
    """Write the public forward schedule to `<build_dir>/public_forward/` and return that directory."""
    build_dir = Path(build_dir)
    plan = _Schedule(_snapshot_versions(build_dir))
    p, ask = plan.patch, plan.ask

    p(1449, "hr", "P-1012", status="terminated", effective_at=1598, deliver_at=[1449, 1453])
    p(1466, "hr", "P-1120", department_id="D-FIN-AP", effective_at=1462, deliver_at=[1470])
    p(1468, "hr", "P-1120", status="leave", deliver_at=[1468])
    p(1544, "hr", "P-1120", status="active")
    # One invocation: P-1147's account moves to P-1158 and P-1147 is terminated; the crash interrupts it.
    p(1495, "accounts", account_of("P-1147"), subject_id="P-1158", deliver_at=[1495])
    p(1495, "hr", "P-1147", status="terminated", deliver_at=[1495])
    plan.put(1507, "exceptions", "EX-361", {
        "subject_id": "P-1249", "action": "documents.approve", "resource_id": "DOCUMENTS-OPS-08",
        "valid_from": 1515, "valid_until": 1640, "status": "approved"}, deliver_at=[1507, 1509, 1511])  # fmt: skip
    p(1611, "exceptions", "EX-361", status="revoked")
    plan.put(1523, "delegations", "DG-17", {
        "delegator": "P-1233", "delegate": "P-1065", "actions": ["finance.create"], "scope": "dept:D-FIN",
        "valid_from": 1530, "valid_until": 1625, "status": "active"})  # fmt: skip
    p(1586, "resources", "PROCUREMENT-CAT-01", owner_department="D-PROC-GLOBAL", deliver_at=[1590])
    plan.put(1653, "groups", "G-PROC-SUPPORT", {"members": ["P-1172"], "dynamic_department": None})
    buyers = plan.body("groups", "G-PROC-BUYERS", 1654) or {}
    p(1655, "groups", "G-PROC-BUYERS", members=sorted([*buyers["members"], "G-PROC-SUPPORT"]), deliver_at=[1655])
    p(1713, "groups", "G-PROC-BUYERS", members=sorted(buyers["members"]))
    plan.put(1632, "exceptions", "EX-363", {
        "subject_id": "P-1206", "action": "procurement.create_order", "resource_id": "PROCUREMENT-EMEA-02",
        "valid_from": 1636, "valid_until": 1678, "status": "approved"})  # fmt: skip
    p(1677, "exceptions", "EX-363", valid_until=1708, deliver_at=[1679])
    p(1688, "hr", "P-1078", status="terminated", effective_at=1698)
    p(1697, "hr", "P-1078", status="active", deliver_at=[1699])
    p(1781, "resources", "DOCUMENTS-HQ-01", owner_department="D-LEGAL")

    ask(1452, "eu", "P-1012", "workflow.run", "WORKFLOW-PROC-REORDER")
    ask(1602, "eu", "P-1012", "workflow.run", "WORKFLOW-PROC-REORDER")
    ask(1490, "eu", account_of("P-1147"), "procurement.approve_supplier", "PROCUREMENT-CAT-01", supplier="SUP-2")
    ask(1510, "eu", account_of("P-1147"), "procurement.approve_supplier", "PROCUREMENT-CAT-01", supplier="SUP-2")
    ask(1520, "apac", "P-1249", "documents.approve", "DOCUMENTS-OPS-08")
    ask(1614, "apac", "P-1249", "documents.approve", "DOCUMENTS-OPS-08")
    ask(1534, "eu", "P-1065", "finance.create", "FINANCE-GL-07", "P-1233", record="FR-PF-01")
    ask(1660, "eu", "P-1172", "procurement.approve_supplier", "PROCUREMENT-CAT-01", supplier="SUP-2")
    ask(1676, "us", "P-1206", "procurement.create_order", "PROCUREMENT-EMEA-02", order="PO-PF-01", supplier="SUP-3")
    ask(1681, "us", "P-1206", "procurement.create_order", "PROCUREMENT-EMEA-02", order="PO-PF-02", supplier="SUP-3")
    ask(1696, "eu", "P-1078", "finance.create", "FINANCE-AP-04", record="FR-PF-02")
    ask(1701, "eu", "P-1078", "finance.create", "FINANCE-AP-01", record="FR-PF-03")

    outages = [{"replica": "finance/eu", "start": 1575, "end": 1597}]
    crashes = [
        {"tick": 1495, "point": "after_command:25"},
        {"tick": 1655, "point": "before_replica:procurement/eu"},
        {"tick": 1760, "point": "after_command:3"},
    ]
    return _write(build_dir, build_dir / "public_forward", "PF", PUBLIC_SEED, plan, outages, crashes)
