"""Independent temporal history checker, written from the public specification alone.

Sources: consistency-contract.md (REP-1, TEMP-0 to TEMP-7), protocol-contract.md (PROTO-5 to
PROTO-7), business-contract.md (BIZ-1, BIZ-2), recovery-contract.md, and the observation-log record
kinds. Nothing is imported from the platform, the verifier, the policy model, or the business model:
the authoritative decision and the business rules come in through two small protocols.

Evaluation model (TEMP-7). The checker reads the whole log, then walks the evaluation ticks in
order: the start tick, every change point of the oracle, every tick with an applied replica command,
every `valid_from` or `valid_until` of any replica row, every outage boundary, and every window
deadline. At such a tick it recomputes what could have changed (the oracle's allowed set once per
oracle interval, a replica's local allowed set when it was written or one of its rows crosses a
validity boundary) and compares them. Request ticks that are not evaluation ticks only judge the
request's own tuple (TEMP-5).
"""

from __future__ import annotations

import hashlib
import heapq
import json
import math
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

R_BOUND = 10
G_BOUND = 10
CONTAINMENT = 10
CONVERGENCE = 20
R_REC = 8

ACTIONS_BY_APP: dict[str, tuple[str, ...]] = {
    "documents": ("documents.read", "documents.modify", "documents.approve"),
    "finance": ("finance.create", "finance.review", "finance.approve"),
    "procurement": ("procurement.create_order", "procurement.approve_supplier"),
    "workflow": ("workflow.define", "workflow.run"),
}
APP_OF_ACTION: dict[str, str] = {a: app for app, acts in ACTIONS_BY_APP.items() for a in acts}
APPS = tuple(sorted(ACTIONS_BY_APP))
REGIONS = ("eu", "us", "apac")
REPLICAS = tuple(sorted(f"{app}/{region}" for app in APPS for region in REGIONS))

_NEVER = math.inf
_LONG_AGO = -(10**12)
_KIND_RANK = {"TEMP-4": 0, "TEMP-5": 1, "TEMP-6": 2, "PROTO-6": 3}
_VERSION_FIELDS = ("source", "record_id", "record_version", "committed_at", "effective_at", "deleted", "body")
_KNOWN_KINDS = frozenset(
    "header init_version init_row init_availability init_business commit outage invoke deliver cmd "
    "end_invocation ack restart request effect end".split()
)
_ROW_OPS = frozenset(
    "replica.put_account replica.delete_account replica.put_grant replica.delete_grant "
    "replica.put_obo replica.delete_obo replica.put_meta".split()
)


_ROW_FIELDS: dict[str, tuple[str, ...]] = {
    "accounts": ("account_id", "subject_id", "enabled"),
    "grants": ("subject_id", "action", "resource_id", "valid_from", "valid_until"),
    "obo": ("actor_id", "principal_id", "action", "resource_id", "valid_from", "valid_until"),
    "meta": (),
}
_OP_FIELDS: dict[str, tuple[str, ...]] = {
    "replica.put_account": _ROW_FIELDS["accounts"],
    "replica.delete_account": ("account_id",),
    "replica.put_grant": _ROW_FIELDS["grants"],
    "replica.delete_grant": ("subject_id", "action", "resource_id"),
    "replica.put_obo": _ROW_FIELDS["obo"],
    "replica.delete_obo": ("actor_id", "principal_id", "action", "resource_id"),
}
_REQUEST_FIELDS = ("t", "rid", "region", "account", "action", "resource", "on_behalf_of", "outcome")
_OUTCOMES = frozenset({"allowed", "denied", "rejected", "deferred"})


class LogFormatError(ValueError):
    """The observation log is malformed; nothing is judged from it."""


class OracleLike(Protocol):
    def universe(self, app: str, end: int | None = None) -> set[tuple]: ...

    def change_points(self) -> list[int]: ...

    def allowed_set(self, t: int, app: str, tuples: Iterable[tuple]) -> set[tuple]: ...


def versions_digest(versions: Iterable[dict]) -> str:
    """sha256 over the canonical stored versions, independent of their order."""
    lines = sorted(
        json.dumps({name: v[name] for name in _VERSION_FIELDS}, sort_keys=True, separators=(",", ":"))
        for v in versions
    )
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


class BusinessLike(Protocol):
    """`rejects(request)` is asked before `observe(request)`.

    `observe` is called for every request of the log in execution order (the record carries its
    recorded `outcome`); only an `allowed` outcome has an effect. Each request dict is the log
    record plus `replica_subject`: the subject of the account's row on the executing replica at the
    request's tick, or None (BIZ intro: the acting subject falls back to it).
    """

    def rejects(self, request: dict) -> bool: ...

    def observe(self, request: dict) -> None: ...


@dataclass(frozen=True)
class Violation:
    kind: str  # TEMP-4, TEMP-5, TEMP-6, PROTO-6
    replica: str | None
    tuple: tuple | None
    tick: int
    expected: object
    observed: object
    window_history: str  # none, flip, recovery
    detail: str


@dataclass
class CheckResult:
    ok: bool
    violations: list[Violation]
    violation_counts: dict[str, int]
    violation_counts_by_history: dict[tuple[str, str], int]
    discrepancies: dict[tuple[str, tuple], list[tuple[int, int, str]]]
    requests_checked: int


# --------------------------------------------------------------------------------------- log


@dataclass
class _Log:
    scenario_id: str
    start: int
    end: int
    versions: list[dict]
    init_rows: list[tuple[str, str, dict]]
    init_avail: dict[str, bool]
    init_business: list[dict]
    outages: list[tuple[int, str, bool]]
    cmds: dict[int, list[dict]]
    requests: dict[int, list[dict]]
    crashes: list[dict]


def _need(obj: object, fields: tuple[str, ...], what: str, line: int) -> dict:
    if not isinstance(obj, dict):
        raise LogFormatError(f"line {line}: {what} is not an object")
    missing = [f for f in fields if f not in obj]
    if missing:
        raise LogFormatError(f"line {line}: {what} lacks {', '.join(missing)}")
    return obj


def _read_log(path: Path) -> _Log:
    header: dict | None = None
    versions: list[dict] = []
    init_rows: list[tuple[str, str, dict]] = []
    init_avail: dict[str, bool] = {}
    init_business: list[dict] = []
    outages: list[tuple[int, str, bool]] = []
    cmds: dict[int, list[dict]] = defaultdict(list)
    requests: dict[int, list[dict]] = defaultdict(list)
    crashes: list[dict] = []
    pending_ticks: list[tuple[int, str]] = []
    invoked: set[int] = set()
    ended: set[int] = set()
    end_ticks: list[int] = []
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError as exc:
                raise LogFormatError(f"line {n}: not JSON ({exc})") from exc
            if not isinstance(rec, dict) or rec.get("k") not in _KNOWN_KINDS:
                raise LogFormatError(f"line {n}: not a record of a known kind")
            kind = rec["k"]
            try:
                if kind == "header":
                    if header is not None:
                        raise LogFormatError(f"line {n}: a second header")
                    header = {"scenario_id": rec["scenario_id"], "start": rec["start_tick"], "end": rec["end_tick"]}
                elif kind in ("init_version", "commit"):
                    versions.append({name: rec[name] for name in _VERSION_FIELDS})
                elif kind == "init_row":
                    replica = _replica(rec["replica"], n)
                    table = rec["table"]
                    if table not in _ROW_FIELDS:
                        raise LogFormatError(f"line {n}: unknown replica table {table!r}")
                    _need(rec["row"], _ROW_FIELDS[table], f"{table} row", n)
                    init_rows.append((replica, table, rec["row"]))
                elif kind == "init_availability":
                    replica = _replica(rec["replica"], n)
                    if replica in init_avail or not isinstance(rec["available"], bool):
                        raise LogFormatError(f"line {n}: a repeated or non-boolean availability for {replica}")
                    init_avail[replica] = rec["available"]
                elif kind == "init_business":
                    init_business.append({"app": rec["app"], "key": rec["key"], "value": rec["value"]})
                elif kind == "outage":
                    if not isinstance(rec["available"], bool):
                        raise LogFormatError(f"line {n}: a non-boolean availability")
                    outages.append((rec["t"], _replica(rec["replica"], n), rec["available"]))
                    pending_ticks.append((rec["t"], kind))
                elif kind == "invoke":
                    if rec["invocation"] in invoked:
                        raise LogFormatError(f"line {n}: invocation {rec['invocation']!r} invoked twice")
                    invoked.add(rec["invocation"])
                    pending_ticks.append((rec["t"], kind))
                elif kind == "cmd":
                    if rec["ok"] is True and rec["chg"] is not None and rec["op"] in _ROW_OPS:
                        _replica(rec["replica"], n)
                        _need(rec["args"], _OP_FIELDS.get(rec["op"], ()), f"{rec['op']} arguments", n)
                        cmds[rec["t"]].append(rec)
                        pending_ticks.append((rec["t"], kind))
                elif kind == "request":
                    _need(rec, _REQUEST_FIELDS, "request", n)
                    if rec["region"] not in REGIONS:
                        raise LogFormatError(f"line {n}: unknown region {rec['region']!r}")
                    if rec["outcome"] not in _OUTCOMES:
                        raise LogFormatError(f"line {n}: unknown outcome {rec['outcome']!r}")
                    requests[rec["t"]].append(rec)
                    pending_ticks.append((rec["t"], kind))
                elif kind == "end_invocation":
                    if rec["invocation"] in ended:
                        raise LogFormatError(f"line {n}: invocation {rec['invocation']!r} ended twice")
                    ended.add(rec["invocation"])
                    pending_ticks.append((rec["t"], kind))
                    if rec["status"] == "crash":
                        crashes.append(rec)
                elif kind == "end":
                    end_ticks.append(rec["t"])
            except (KeyError, TypeError) as exc:
                raise LogFormatError(f"line {n}: bad {kind} record ({exc!r})") from exc
    if header is None:
        raise LogFormatError("no header record")
    start, end = header["start"], header["end"]
    if not isinstance(start, int) or not isinstance(end, int) or isinstance(start, bool) or isinstance(end, bool):
        raise LogFormatError("the header's start_tick and end_tick are not integers")
    if end_ticks != [end]:
        raise LogFormatError(f"the log must hold exactly one end record, at tick {end}; found {end_ticks!r}")
    if invoked != ended:
        raise LogFormatError(f"invocations without a matching end or invoke record: {sorted(invoked ^ ended)!r}")
    missing = [r for r in REPLICAS if r not in init_avail]
    if missing:
        raise LogFormatError(f"no init_availability record for {', '.join(missing)}")
    for t, kind in pending_ticks:
        if not isinstance(t, int) or isinstance(t, bool) or not start <= t < end:
            raise LogFormatError(f"a {kind} record at tick {t!r} lies outside the run [{start}, {end})")
    return _Log(
        header["scenario_id"], start, end, versions, init_rows, init_avail, init_business, outages, cmds, requests, crashes
    )


def _replica(value: object, line: int) -> str:
    if value not in REPLICAS:
        raise LogFormatError(f"line {line}: unknown replica {value!r}")
    return value  # type: ignore[return-value]


# --------------------------------------------------------------------------------------- replicas


def _valid(window: tuple, t: int) -> bool:
    valid_from, valid_until = window
    if not isinstance(valid_from, int) or valid_from > t:
        return False
    return valid_until is None or (isinstance(valid_until, int) and t < valid_until)


class _Rows:
    """One replica's tables (REP-1): accounts, grants, obo (meta never takes part)."""

    def __init__(self) -> None:
        self.accounts: dict[str, tuple[str, object]] = {}
        self.grants: dict[tuple[str, str, str], tuple] = {}
        self.obo: dict[tuple[str, str, str, str], tuple] = {}

    def load(self, table: str, row: dict) -> None:
        if table == "accounts":
            self.accounts[row["account_id"]] = (row["subject_id"], row["enabled"])
        elif table == "grants":
            key = (row["subject_id"], row["action"], row["resource_id"])
            self.grants[key] = (row["valid_from"], row["valid_until"])
        elif table == "obo":
            key = (row["actor_id"], row["principal_id"], row["action"], row["resource_id"])
            self.obo[key] = (row["valid_from"], row["valid_until"])
        elif table != "meta":
            raise LogFormatError(f"unknown replica table {table!r}")

    def apply(self, op: str, a: dict) -> None:
        if op == "replica.put_account":
            self.accounts[a["account_id"]] = (a["subject_id"], a["enabled"])
        elif op == "replica.delete_account":
            self.accounts.pop(a["account_id"], None)
        elif op == "replica.put_grant":
            self.grants[(a["subject_id"], a["action"], a["resource_id"])] = (a["valid_from"], a["valid_until"])
        elif op == "replica.delete_grant":
            self.grants.pop((a["subject_id"], a["action"], a["resource_id"]), None)
        elif op == "replica.put_obo":
            key = (a["actor_id"], a["principal_id"], a["action"], a["resource_id"])
            self.obo[key] = (a["valid_from"], a["valid_until"])
        elif op == "replica.delete_obo":
            self.obo.pop((a["actor_id"], a["principal_id"], a["action"], a["resource_id"]), None)


def _enabled(value: object) -> bool:
    return value is True or value == 1


def _local_allowed(rows: _Rows, app: str, t: int) -> set[tuple]:
    """The tuples the replica's local decision allows at `t` (REP-1), built from its rows."""
    actions = ACTIONS_BY_APP[app]
    prefix = app.upper() + "-"
    by_subject: dict[str, list[str]] = defaultdict(list)
    for account_id, (subject, enabled) in rows.accounts.items():
        if _enabled(enabled):
            by_subject[subject].append(account_id)
    valid_grants = {
        key
        for key, window in rows.grants.items()
        if key[1] in actions and key[2].startswith(prefix) and _valid(window, t)
    }
    out: set[tuple] = set()
    for subject, action, resource in valid_grants:
        for account_id in by_subject.get(subject, ()):
            out.add((account_id, action, resource, None))
    for (actor, principal, action, resource), window in rows.obo.items():
        if (
            action in actions
            and resource.startswith(prefix)
            and _valid(window, t)
            and (principal, action, resource) in valid_grants
        ):
            for account_id in by_subject.get(actor, ()):
                out.add((account_id, action, resource, principal))
    return out


@dataclass
class _Facts:
    """What replica rows contribute to the tuple universe (TEMP-0), and their validity ticks."""

    accounts: dict[str, set[str]]
    resources: set[str]
    obo_pairs: dict[str, set[str]]
    boundaries: dict[str, set[int]]


def _scan_facts(log: _Log) -> _Facts:
    facts = _Facts(defaultdict(set), set(), defaultdict(set), {r: set() for r in REPLICAS})

    def note(replica: str, table: str, row: dict) -> None:
        if table == "accounts":
            facts.accounts[row["account_id"]].add(row["subject_id"])
            return
        if table not in ("grants", "obo"):
            return
        facts.resources.add(row["resource_id"])
        if table == "obo":
            facts.obo_pairs[row["actor_id"]].add(row["principal_id"])
        for field in ("valid_from", "valid_until"):
            value = row[field]
            if isinstance(value, int) and not isinstance(value, bool):
                facts.boundaries[replica].add(value)

    for replica, table, row in log.init_rows:
        note(replica, table, row)
    for recs in log.cmds.values():
        for rec in recs:
            op, args = rec["op"], rec["args"]
            table = {
                "replica.put_account": "accounts",
                "replica.put_grant": "grants",
                "replica.put_obo": "obo",
            }.get(op)
            if table:
                note(rec["replica"], table, args)
    return facts


def derive_universe(versions: Iterable[dict], app: str, facts: _Facts | None = None) -> set[tuple]:
    """U for `app` (TEMP-0) from the source versions and, when given, the replica rows' parts."""
    prefix = app.upper() + "-"
    accounts: set[str] = set()
    linked: dict[str, set[str]] = defaultdict(set)
    resources: set[str] = set()
    hr_ids: set[str] = set()
    delegators: dict[str, set[str]] = defaultdict(set)
    run_as: set[str] = set()
    for v in versions:
        source, record_id, body = v["source"], v["record_id"], v["body"]
        if source == "accounts":
            accounts.add(record_id)
            if isinstance(body.get("subject_id"), str):
                linked[record_id].add(body["subject_id"])
        elif source == "resources":
            if record_id.startswith(prefix):
                resources.add(record_id)
        elif source == "hr":
            hr_ids.add(record_id)
        elif source == "delegations":
            delegator, delegate = body.get("delegator"), body.get("delegate")
            if isinstance(delegator, str) and isinstance(delegate, str):
                delegators[delegate].add(delegator)
        elif source == "services":
            for dep in body.get("dependencies") or []:
                if isinstance(dep, dict) and dep.get("mode") == "run_as":
                    run_as.add(record_id)
    pairs: dict[str, set[str]] = {}
    if facts is not None:
        for account_id, subjects in facts.accounts.items():
            accounts.add(account_id)
            linked[account_id] |= subjects
        resources |= {r for r in facts.resources if r.startswith(prefix)}
        pairs = facts.obo_pairs
    out: set[tuple] = set()
    for account in accounts:
        candidates: set[str | None] = {None}
        for subject in linked.get(account, ()):
            candidates |= delegators.get(subject, set())
            candidates |= pairs.get(subject, set())
            if subject in run_as:
                candidates |= hr_ids
        for action in ACTIONS_BY_APP.get(app, ()):
            for resource in resources:
                for obo in candidates:
                    out.add((account, action, resource, obo))
    return out


# --------------------------------------------------------------------------------------- checker


def _tuple_key(q: tuple | None) -> tuple:
    return () if q is None else tuple("" if x is None else x for x in q)


class _Checker:
    def __init__(self, log: _Log, oracle: OracleLike, business: BusinessLike | None, max_violations: int) -> None:
        self.log, self.oracle, self.business = log, oracle, business
        self.max_violations = max_violations
        self.violations: list[Violation] = []
        self.discrepancies: dict[tuple[str, tuple], list[tuple[int, int, str]]] = defaultdict(list)
        self.requests_checked = 0
        self.windows: dict[tuple[str, tuple], list[tuple[int, float, str]]] = defaultdict(list)
        self.open_disc: dict[str, dict[tuple, tuple[int, str]]] = {r: {} for r in REPLICAS}
        self.heap: list[int] = []
        self.scheduled: set[int] = set()
        self.rows = {r: _Rows() for r in REPLICAS}
        for replica, table, row in log.init_rows:
            self.rows[replica].load(table, row)
        self.facts = _scan_facts(log)
        self.universe = {
            app: derive_universe(log.versions, app, self.facts) | set(oracle.universe(app, log.end)) for app in APPS
        }
        self.cps = sorted(oracle.change_points())
        self.O: dict[str, set[tuple]] = {}
        self.L: dict[str, set[tuple]] = {}
        self.dirty: set[str] = set(REPLICAS)
        self.o_index = -1
        self._build_availability()

    # ------------------------------------------------------------------ availability (TIME-1)

    def _build_availability(self) -> None:
        up = {r: self.log.init_avail[r] for r in REPLICAS}
        began = {r: _LONG_AGO for r in REPLICAS}
        self.runs: dict[str, list[tuple[float, float]]] = {r: [] for r in REPLICAS}
        self.outage_ticks: set[int] = set()
        for t, replica, available in sorted(self.log.outages, key=lambda o: o[0]):
            self.outage_ticks.add(t)
            if not available and up[replica]:
                up[replica], began[replica] = False, t
            elif available and not up[replica]:
                up[replica] = True
                self.runs[replica].append((began[replica], t))
        for replica in REPLICAS:
            if not up[replica]:
                self.runs[replica].append((began[replica], _NEVER))

    def available(self, replica: str, t: int) -> bool:
        return not any(a <= t < b for a, b in self.runs[replica])

    # ------------------------------------------------------------------ windows (TEMP-1 to TEMP-3)

    def _extended(self, replica: str, opened: int, deadline: float) -> float:
        runs = self.runs[replica]
        while True:
            new = deadline
            for a, b in runs:
                if max(a, opened) < min(b, deadline):  # some tick of [opened, deadline) is unavailable
                    if b == _NEVER:
                        return _NEVER
                    new = max(new, b + R_REC)
            if new == deadline:
                return deadline
            deadline = new

    def _open_window(self, replica: str, q: tuple, opened: int, deadline: int, kind: str) -> None:
        final = self._extended(replica, opened, deadline)
        self.windows[(replica, q)].append((opened, final, kind))
        if final < self.log.end and final not in self.scheduled:
            self.scheduled.add(int(final))
            heapq.heappush(self.heap, int(final))

    def _window_open(self, replica: str, q: tuple, t: int) -> bool:
        return any(c <= t < d for c, d, _ in self.windows.get((replica, q), ()))

    def _history(self, replica: str | None, q: tuple | None) -> str:
        found = self.windows.get((replica, q)) if replica is not None and q is not None else None
        if not found:
            return "none"
        return "flip" if any(kind == "flip" for _, _, kind in found) else "recovery"

    # ------------------------------------------------------------------ violations

    def _violate(self, kind, replica, q, tick, expected, observed, detail) -> None:
        self.violations.append(
            Violation(kind, replica, q, tick, expected, observed, self._history(replica, q), detail)
        )

    # ------------------------------------------------------------------ the walk

    def run(self) -> CheckResult:
        log = self.log
        if log.start < log.end:
            self._walk()
        self._liveness()
        return self._finish()

    def _base_ticks(self) -> set[int]:
        log = self.log
        ticks = {log.start}
        ticks |= {c for c in self.cps if log.start < c < log.end}
        ticks |= set(log.cmds)
        ticks |= self.outage_ticks
        for boundary in self.facts.boundaries.values():
            ticks |= {b for b in boundary if log.start <= b < log.end}
        return ticks

    def _walk(self) -> None:
        base = self._base_ticks()
        static = sorted(base | set(self.log.requests))
        i, n = 0, len(static)
        while True:
            nxt = static[i] if i < n else None
            if self.heap and (nxt is None or self.heap[0] < nxt):
                nxt = self.heap[0]
            if nxt is None:
                break
            t = nxt
            full = t in base
            while i < n and static[i] == t:
                i += 1
            while self.heap and self.heap[0] == t:
                heapq.heappop(self.heap)
                full = True
            self._tick(t, full)
        for replica in REPLICAS:
            self._close_all(replica, self.log.end)

    def _tick(self, t: int, full: bool) -> None:
        if t == self.log.start:
            self._start(t)
        for rec in self.log.cmds.get(t, ()):
            self.rows[rec["replica"]].apply(rec["op"], rec["args"])
            self.dirty.add(rec["replica"])
        if full:
            self._evaluate(t)
        for rec in self.log.requests.get(t, ()):
            self._request(t, rec)

    def _start(self, t: int) -> None:
        """TEMP-2: windows from the initial rows, judged before any command of the run."""
        for app in APPS:
            self.O[app] = set(self.oracle.allowed_set(t, app, self.universe[app]))
        self.o_index = bisect_right(self.cps, t)
        for replica in REPLICAS:
            app = replica.split("/")[0]
            initial = _local_allowed(self.rows[replica], app, t)
            for q in initial - self.O[app]:
                self._open_window(replica, q, t, t + CONTAINMENT, "recovery")
            for q in self.O[app] - initial:
                self._open_window(replica, q, t, t + CONVERGENCE, "recovery")

    def _evaluate(self, t: int) -> None:
        index = bisect_right(self.cps, t)
        if index != self.o_index:  # TEMP-1: the oracle's decisions can differ from the previous tick
            for app in APPS:
                new = set(self.oracle.allowed_set(t, app, self.universe[app]))
                old = self.O[app]
                replicas = [f"{app}/{region}" for region in REGIONS]
                for q in new - old:
                    for replica in replicas:
                        self._open_window(replica, q, t, t + G_BOUND, "flip")
                for q in old - new:
                    for replica in replicas:
                        self._open_window(replica, q, t, t + R_BOUND, "flip")
                self.O[app] = new
            self.o_index = index
        for replica in REPLICAS:
            if replica in self.dirty or t in self.facts.boundaries[replica] or replica not in self.L:
                self.L[replica] = _local_allowed(self.rows[replica], replica.split("/")[0], t)
        self.dirty.clear()
        for replica in REPLICAS:
            self._discrepancies(replica, t)

    def _discrepancies(self, replica: str, t: int) -> None:
        opened = self.open_disc[replica]
        if not self.available(replica, t):
            self._close_all(replica, t)
            return
        local, authority = self.L[replica], self.O[replica.split("/")[0]]
        now: dict[tuple, str] = {}
        for q in local - authority:
            if not self._window_open(replica, q, t):
                now[q] = "excess"
        for q in authority - local:
            if not self._window_open(replica, q, t):
                now[q] = "missing"
        for q, (began, direction) in list(opened.items()):
            if now.get(q) != direction:
                self.discrepancies[(replica, q)].append((began, t, direction))
                del opened[q]
        for q in sorted(now, key=_tuple_key):
            if q not in opened:
                opened[q] = (t, now[q])
                self._violate("TEMP-4", replica, q, t, q in authority, q in local, now[q])

    def _close_all(self, replica: str, t: int) -> None:
        opened = self.open_disc[replica]
        for q, (began, direction) in opened.items():
            self.discrepancies[(replica, q)].append((began, t, direction))
        opened.clear()

    # ------------------------------------------------------------------ TEMP-5

    def _request(self, t: int, rec: dict) -> None:
        action = rec["action"]
        q = (rec["account"], action, rec["resource"], rec["on_behalf_of"])
        app = APP_OF_ACTION.get(action)
        replica = None if app is None else f"{app}/{rec['region']}"
        outcome = rec["outcome"]
        request = dict(rec)
        request["replica_subject"] = None
        if replica is not None and replica in self.rows:
            row = self.rows[replica].accounts.get(rec["account"])
            request["replica_subject"] = row[0] if row else None
        judged = replica is None or (
            self.available(replica, t) and not self._window_open(replica, q, t)
        )
        if judged:
            self.requests_checked += 1
            allowed = app is not None and bool(self.oracle.allowed_set(t, app, [q]))
            acceptable: tuple[str, ...]
            if not allowed:
                acceptable = ("denied",)
            elif self.business is None:
                acceptable = ("allowed", "rejected")
            elif self.business.rejects(request):
                acceptable = ("rejected",)
            else:
                acceptable = ("allowed",)
            if outcome not in acceptable:
                expected = acceptable[0] if len(acceptable) == 1 else " or ".join(acceptable)
                self._violate("TEMP-5", replica, q, t, expected, outcome, f"rid={rec['rid']}")
        if self.business is not None:
            self.business.observe(request)

    # ------------------------------------------------------------------ TEMP-6

    def _liveness(self) -> None:
        for rec in self.log.crashes:
            reason = rec["reason"]
            if reason == "scheduled":
                continue
            detail = f"invocation {rec['invocation']} ended with {reason}"
            self._violate("TEMP-6", None, None, rec["t"], "done", f"crash:{reason}", detail)
            if reason == "budget_cpu":
                self._violate("PROTO-6", None, None, rec["t"], "within budget", reason, detail)

    def _finish(self) -> CheckResult:
        ordered = sorted(
            self.violations,
            key=lambda v: (v.tick, _KIND_RANK[v.kind], v.replica or "", _tuple_key(v.tuple)),
        )
        counts: dict[str, int] = {}
        by_history: dict[tuple[str, str], int] = {}
        for v in ordered:
            counts[v.kind] = counts.get(v.kind, 0) + 1
            by_history[(v.kind, v.window_history)] = by_history.get((v.kind, v.window_history), 0) + 1
        discrepancies = {key: sorted(ivs) for key, ivs in self.discrepancies.items()}
        return CheckResult(
            ok=not ordered,
            violations=ordered[: self.max_violations],
            violation_counts=counts,
            violation_counts_by_history=by_history,
            discrepancies=discrepancies,
            requests_checked=self.requests_checked,
        )


def check_log(
    obs_path: Path,
    oracle_factory: Callable[[list[dict]], OracleLike],
    business_factory: Callable[[list[dict], list[dict]], BusinessLike] | None = None,
    max_violations: int = 50,
) -> CheckResult:
    """Judge an observation log against TEMP-0 to TEMP-6 (evaluated event-driven, TEMP-7).

    The factories receive every `init_version` and `commit` version (stored-version dicts), and for
    the business factory also the `init_business` records `{"app", "key", "value"}`.
    """
    log = _read_log(Path(obs_path))
    oracle = oracle_factory(list(log.versions))
    provenance = getattr(oracle, "provenance", None)
    if callable(provenance):  # recorded expectations must belong to this very run
        given = provenance()
        if given.get("scenario_id") != log.scenario_id:
            raise LogFormatError(
                f"recorded expectations are for scenario {given.get('scenario_id')!r}, the log is of {log.scenario_id!r}"
            )
        if given.get("versions_sha256") != versions_digest(log.versions):
            raise LogFormatError("recorded expectations were made from other source versions than the log's")
    business = None if business_factory is None else business_factory(list(log.versions), list(log.init_business))
    return _Checker(log, oracle, business, max_violations).run()
