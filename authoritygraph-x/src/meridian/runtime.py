"""The deterministic runtime: ticks, phases, the controller process, budgets, and the observation log."""

from __future__ import annotations

import json
import signal
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from meridian import constants, snapshot
from meridian import isolation as iso
from meridian import scenario as scenario_io
from meridian.business import BusinessEngine
from meridian.constants import (
    INVOCATION_CPU_S,
    MSG_LIMIT,
    RESTART_DELAY,
    SCENARIO_CPU_S,
    SCENARIO_WALL_S,
    TASK_VERSION,
    TICK_PERIOD,
    WATCHDOG_S,
    app_of_action,
)
from meridian.isolation import IsolationConfig
from meridian.obslog import ObservationLog
from meridian.process import ControllerExit, ControllerProcess, check_controller_dir, default_cpu_method
from meridian.protocol import (
    ProtocolViolation,
    execute_command,
    names_replica,
    parse_message,
    result_error,
    result_ok,
    run_query,
)
from meridian.replicas import TABLES
from meridian.scenario import Scenario, parse_point
from meridian.state import PlatformState, business_key

__all__ = [
    "BusinessHook",
    "IsolationConfig",
    "Limits",
    "NullBusiness",
    "RunResult",
    "Runtime",
    "run_scenario",
]

OUTCOMES = ("allowed", "denied", "rejected", "deferred")

# How often the runtime looks at the clocks and the controller's CPU while it waits for a message.
_SLICE_S = 0.05
# How long the runtime waits for a controller that closed its output to end, to learn how it ended.
_EXIT_WAIT_S = 2.0
# `SIGXCPU` counts as the scenario budget only when the CPU measured is within this much of the budget.
_CPU_EVIDENCE_SLACK_S = 1.0


def classify_exit(
    returncode: int | None, cpu_prior: float, cpu: float, scenario_cpu_s: float
) -> tuple[str, bool]:
    """`(reason, scenario_level)` for a controller whose output ended [PROTO-6].

    `RLIMIT_CPU` is set to the scenario CPU budget left when the process started, so a `SIGXCPU` can mean
    the scenario budget is spent, a scenario-level `budget_cpu` (not a crash that restarts and burns it
    again). But a controller can lower its own `RLIMIT_CPU` (and the platform sets none without isolation),
    so the signal alone proves nothing: it counts only with CPU evidence, the CPU of the processes already
    killed plus this one's being within one second of the budget (the slack covers a reading taken just
    before the process ended). A `SIGKILL`, which is how a controller that catches `SIGXCPU` ends at the hard
    limit and also how it ends when killed from outside, counts only when that CPU total is over the budget.
    Every other ending, and a signal without the evidence, is an `exit`, which restarts the controller.

    Under the graded configuration the process the platform waits for is `unshare`, which propagates the
    controller's status (a fatal signal included) as its own return code, and the controller is the init of
    its pid namespace, which ignores a signal whose action is the default one: the controller is then not
    ended by `SIGXCPU` at all, and only the `SIGKILL` at the hard limit reaches this function. A controller
    that closes its standard output while still running has no return code within the grace period
    (`returncode` is None): that is an `exit` too, as [PROTO-6] defines it (`exit`: the process exited, or
    closed its standard output); the `watchdog` reason is only for the wall-clock limits.
    """
    if returncode == -signal.SIGXCPU and cpu_prior + cpu >= scenario_cpu_s - _CPU_EVIDENCE_SLACK_S:
        return "budget_cpu", True
    if returncode == -signal.SIGKILL and cpu_prior + cpu > scenario_cpu_s:
        return "budget_cpu", True
    return "exit", False


@dataclass(frozen=True)
class Limits:
    """The runtime limits of [PROTO-6]; the defaults are the constants. Tests shrink them."""

    msg_limit: int = MSG_LIMIT
    invocation_cpu_s: float = INVOCATION_CPU_S
    scenario_cpu_s: float = SCENARIO_CPU_S
    scenario_wall_s: float = SCENARIO_WALL_S
    watchdog_s: float = WATCHDOG_S


class BusinessHook(Protocol):
    """What the runtime asks of the business layer [BIZ-1, BIZ-2]. Two methods, both called in the business
    phase of every tick.

    `scheduled_steps(t)` returns the workflow step requests due at tick `t`, in execution order; they run
    before the scenario's own requests. `execute(state, request, t)` decides one request, applies its effect
    to `state` (business state lives in `state.business`), and returns `(outcome, effect)`: the outcome is
    one of `allowed`, `denied`, `rejected`, `deferred` (the hook applies the precedence of [BIZ-2], including
    the replica's local decision and its outage), and `effect` is a JSON object logged as the request's
    `effect` record, or None.

    A request is a dict: `rid`, `tick`, `region`, `account`, `action`, `resource`, `on_behalf_of`, `params`,
    `origin` (`workload` or `workflow:<rid>`).
    """

    def scheduled_steps(self, t: int) -> list[dict[str, Any]]: ...

    def execute(
        self, state: PlatformState, request: dict[str, Any], t: int
    ) -> tuple[str, dict[str, Any] | None]: ...


class NullBusiness:
    """A hook with no business rules and no effects (the runtime's default is `BusinessEngine`).

    It decides only the first two steps of [BIZ-2]: `deferred` when the executing replica is down, `denied`
    when its local decision says no, and `allowed` otherwise. It hands out the workflow steps a snapshot
    inherited (`["pending_steps"]` of app `workflow`, `operations.md`) on its first call, which is the
    first tick of the run, and consumes that row.
    """

    def __init__(self, state: PlatformState) -> None:
        self._state = state

    def scheduled_steps(self, t: int) -> list[dict[str, Any]]:
        row = self._state.business.pop(("workflow", business_key("pending_steps")), None)
        return list(row) if row else []

    def execute(
        self, state: PlatformState, request: dict[str, Any], t: int
    ) -> tuple[str, dict[str, Any] | None]:
        replica = state.replicas.get(f"{app_of_action(request['action'])}/{request['region']}")
        if not replica.available:
            return "deferred", None
        allowed = replica.local_decision(
            t, request["account"], request["action"], request["resource"], request["on_behalf_of"]
        )
        return ("allowed" if allowed else "denied"), None


@dataclass
class RunResult:
    """`status` is `completed` or `budget_exhausted` [PROTO-6]; `final_snapshot` is the directory that holds
    `state.sqlite`; `stats` is what `stats.json` holds."""

    status: str
    obs_path: Path
    final_snapshot: Path
    stats: dict[str, Any] = field(default_factory=dict)


class _Stop(Exception):
    """Raised inside the run to end it at once (a per-scenario budget was exceeded)."""


_CONSTANT_NAMES = (
    "TICK_PERIOD", "MAX_DELIVERY_DELAY", "R_BOUND", "G_BOUND", "CONTAINMENT", "CONVERGENCE", "R_REC",
    "RESTART_DELAY", "MSG_LIMIT", "INVOCATION_CPU_S", "SCENARIO_CPU_S", "SCENARIO_WALL_S", "WATCHDOG_S",
    "MEMORY_BYTES", "NPROC", "T0",
)  # fmt: skip


def _header_constants() -> dict[str, Any]:
    values = {name: getattr(constants, name) for name in _CONSTANT_NAMES}
    values["TASK_VERSION"] = TASK_VERSION
    return values


class Runtime:
    """Runs `scenario` against `state` with the controller in `controller_dir`, writing `observation.jsonl`,
    `stats.json` and `final/state.sqlite` under `out_dir`.

    `state` is mutated in place and is the final platform state afterwards. `business` defaults to
    `BusinessEngine(state)`, the business layer of `business-contract.md`; `NullBusiness` skips its rules. The limits default to the constants and are parameters so tests can shrink them.
    """

    def __init__(
        self,
        state: PlatformState,
        scenario: Scenario,
        controller_dir: Path,
        out_dir: Path,
        isolation: IsolationConfig | None = None,
        business: BusinessHook | None = None,
        *,
        limits: Limits | None = None,
    ) -> None:
        if state.feed.seed != scenario.seed:
            raise ValueError(
                f"state's event feed seed {state.feed.seed!r} is not the scenario seed {scenario.seed!r}"
            )
        self.state = state
        self.scenario = scenario
        self.controller_dir = Path(controller_dir)
        self.out_dir = Path(out_dir)
        self.isolation = isolation if isolation is not None else IsolationConfig.none()
        self.isolation.require()  # requested isolation that cannot be applied is a refusal, not a fallback
        self.business: BusinessHook = business if business is not None else BusinessEngine(state)
        self.limits = limits or Limits()

        self._log: ObservationLog | None = None
        self._proc: ControllerProcess | None = None
        self._probe: Any = None
        self._ctrl_copy_parent: str | None = None
        self._ctrl_copy: str | None = None
        self._proc_network: str | None = None
        self._proc_namespaces: str | None = None
        self._cpu_methods: set[str] = set()
        self._up_at = scenario.start_tick  # the controller is up from this tick on
        self._need_start = True  # the next invocation carries `start`
        self._restarted = False  # a `restart` record is due before the next invoke
        self._ack_id = 1
        self._cpu_prior = 0.0  # CPU of the controller processes already killed
        self._wall_used = 0.0
        self._cpu_checked_at = 0.0
        self._pending_crashes = sorted(
            ((c.tick, i, c) for i, c in enumerate(scenario.crashes)), key=lambda item: item[:2]
        )
        self._commits: dict[int, list[Any]] = {}
        for commit in scenario.commits:
            self._commits.setdefault(commit.tick, []).append(commit)
        self._workload: dict[int, list[Any]] = {}
        for item in scenario.workload:
            self._workload.setdefault(item.tick, []).append(item)
        self._outages: dict[str, list[tuple[int, int]]] = {}
        for outage in scenario.outages:
            self._outages.setdefault(outage.replica, []).append((outage.start, outage.end))
        self._stats: dict[str, Any] = {
            "invocations": 0,
            "crashes": {},
            "messages": 0,
            "ticks": 0,
        }
        self._inv_messages = 0  # messages the controller sent in the invocation being served
        self._max_inv_messages = 0
        self._max_inv_cpu = 0.0

    # --- the run ----------------------------------------------------------------------------------------

    def run(self) -> RunResult:
        check_controller_dir(self.controller_dir)
        if self.isolation.applies():
            # Once, before anything is logged or timed, so the candidate is never charged for it, and by
            # absolute tool paths; a missing tool or user refuses the run here.
            self._probe = iso.probe_tools(self.isolation)
            if self._probe.uid is not None:
                self._make_controller_copy(self._probe.uid, self._probe.gid)
        try:
            return self._run()
        finally:
            if self._ctrl_copy_parent is not None:
                iso.remove_tree(self._ctrl_copy_parent)  # the controller is dead by now (see `_run`)
                self._ctrl_copy_parent = self._ctrl_copy = None

    def _make_controller_copy(self, uid: int, gid: int | None) -> None:
        """The one read-only copy every controller process of this run starts from [PROTO-1]. It is made here,
        by root, before any candidate process exists, so nothing can race the walk, and it is never rebuilt:
        a copy rebuilt at each restart would carry whatever the candidate could write in the source directory
        into the next start. A source tree the candidate owns or can write is refused."""
        iso.require_unwritable_by(str(self.controller_dir), uid, gid)
        self._ctrl_copy_parent, self._ctrl_copy = iso.make_controller_copy(str(self.controller_dir))

    def _run(self) -> RunResult:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self._log = ObservationLog(self.out_dir / "observation.jsonl")
        started = time.monotonic()
        status = "completed"
        stop_tick = self.scenario.end_tick
        try:
            self._write_header_and_initial_state()
            for t in range(self.scenario.start_tick, self.scenario.end_tick):
                try:
                    self._commit_phase(t)
                    self._availability_phase(t)
                    self._controller_phase(t)
                except _Stop:
                    status, stop_tick = "budget_exhausted", t
                    break
                self._business_phase(t)
                self.state.tick = t
                self._stats["ticks"] += 1
            self._log.emit("end", t=stop_tick)
        finally:
            try:
                self._end_controller()
            finally:
                self._log.close()
        final_dir = self.out_dir / "final"
        snapshot.save(self.state, final_dir)
        stats = self._build_stats(status, time.monotonic() - started)
        (self.out_dir / "stats.json").write_text(
            json.dumps(stats, sort_keys=True, separators=(",", ":")), encoding="utf-8"
        )
        return RunResult(status, self.out_dir / "observation.jsonl", final_dir, stats)

    def _cpu_method(self) -> str:
        """How the CPU figures were measured; the weakest method any controller process used."""
        for method in ("wall", "libproc", "proc"):
            if method in self._cpu_methods:
                return method
        return default_cpu_method()

    def _build_stats(self, status: str, wall: float) -> dict[str, Any]:
        isolation_stats = {
            "applied": self.isolation.applies(),
            "network": "not_requested",
            "namespaces": "not_requested",
            "namespaces_optional": self.isolation.namespaces_optional,
        }
        if self._proc_network is not None:
            isolation_stats["network"] = self._proc_network
        if self._proc_namespaces is not None:
            isolation_stats["namespaces"] = self._proc_namespaces
        return {
            "status": status,
            "invocations": self._stats["invocations"],
            "crashes": dict(sorted(self._stats["crashes"].items())),
            "messages": self._stats["messages"],
            "max_invocation_messages": self._max_inv_messages,
            "max_invocation_cpu_seconds": round(self._max_inv_cpu, 6),
            "ticks": self._stats["ticks"],
            "cpu_seconds": round(self._cpu_prior, 6),
            "cpu_method": self._cpu_method(),
            "wall_seconds_in_invocations": round(self._wall_used, 6),
            "wall_seconds": round(wall, 6),
            "isolation": isolation_stats,
        }

    # --- log: header and the inherited state --------------------------------------------------------------

    def _emit(self, kind: str, **fields: Any) -> None:
        assert self._log is not None
        self._log.emit(kind, **fields)

    def _write_header_and_initial_state(self) -> None:
        sc, state = self.scenario, self.state
        self._emit(
            "header",
            scenario_id=sc.scenario_id,
            start_tick=sc.start_tick,
            end_tick=sc.end_tick,
            task_version=TASK_VERSION,
            constants=_header_constants(),
        )
        for version in state.sources.versions():
            self._emit("init_version", **version)
        for replica in state.replicas:
            for table in TABLES:
                for row in replica.read(table):
                    self._emit("init_row", replica=replica.replica_id, table=table, row=row)
        for replica in state.replicas:
            self._emit("init_availability", replica=replica.replica_id, available=replica.available)
        for (app, key), value in sorted(state.business.items()):
            self._emit("init_business", app=app, key=json.loads(key), value=value)

    # --- phases 1 and 2 -----------------------------------------------------------------------------------

    def _commit_phase(self, t: int) -> None:
        for commit in self._commits.get(t, []):
            version = self.state.sources.commit(
                t, commit.source, commit.record_id, commit.body, effective_at=commit.effective_at,
                deleted=commit.deleted,
            )  # fmt: skip
            event = self.state.feed.on_commit(
                version, None if commit.deliver_at is None else list(commit.deliver_at)
            )
            self._emit("commit", t=t, seq=event["seq"], **version)

    def _availability_phase(self, t: int) -> None:
        for replica in self.state.replicas:  # canonical order
            down = any(start <= t < end for start, end in self._outages.get(replica.replica_id, ()))
            available = not down
            if available != replica.available:
                self._emit("outage", t=t, replica=replica.replica_id, available=available)
                if available:
                    self.state.queued_triggers.add(replica.replica_id)
                replica.available = available

    # --- phase 3: the controller --------------------------------------------------------------------------

    def _controller_phase(self, t: int) -> None:
        if t < self._up_at:
            return
        state = self.state
        triggers: list[dict[str, Any]] = []
        if self._need_start:
            triggers.append({"kind": "start"})
        returned = sorted(r for r in state.queued_triggers if state.replicas.get(r).available)
        triggers.extend({"kind": "replica_available", "replica": replica} for replica in returned)
        deliveries = state.feed.due(t)
        if deliveries:
            triggers.append({"kind": "events", "events": [event for event, _ in deliveries]})
        if t % TICK_PERIOD == 0:
            triggers.append({"kind": "tick"})
        if not triggers:
            return
        for replica in returned:
            state.queued_triggers.discard(replica)
        self._invoke(t, triggers, deliveries)

    def _consume_crash(self, t: int) -> tuple[str, int | str] | None:
        """The earliest scheduled crash due at `t`, consumed; at most one per invocation [PROTO-7]."""
        if self._pending_crashes and self._pending_crashes[0][0] <= t:
            return parse_point(self._pending_crashes.pop(0)[2].point)
        return None

    def _ensure_process(self) -> tuple[ControllerProcess, float]:
        """The controller process and its CPU reading at the start of this invocation."""
        if self._proc is not None:
            return self._proc, self._proc.cpu_seconds()
        remaining = max(0.0, self.limits.scenario_cpu_s - self._cpu_prior)
        proc = ControllerProcess(
            self.controller_dir,
            self.isolation,
            remaining,
            probe=self._probe,
            controller_copy=None if self._ctrl_copy is None else Path(self._ctrl_copy),
        )
        proc.start()
        self._probe = proc.probe
        self._proc_network = proc.network_isolation
        self._proc_namespaces = proc.namespace_isolation
        self._cpu_methods.add(proc.cpu_method)
        self._proc = proc
        if proc.cpu_method == "libproc":
            # The base is read right before `invoke` is sent, so the interpreter's start-up CPU is not
            # charged to the invocation (macOS only; the Linux base stays 0 for a new process [PROTO-1]).
            return proc, proc.cpu_seconds()
        return proc, 0.0

    def _end_controller(self) -> None:
        """Kill the controller at the end of a run; that is not a crash."""
        if self._proc is not None:
            self._cpu_prior += self._proc.cpu_seconds()
            self._proc.kill_and_cleanup()
            self._proc = None

    def _invoke(
        self, t: int, triggers: list[dict[str, Any]], deliveries: list[tuple[dict[str, Any], int]]
    ) -> None:
        state = self.state
        invocation = state.next_invocation
        state.next_invocation += 1
        crash = self._consume_crash(t)
        state.feed.carry(invocation, deliveries)
        self._need_start = False
        if self._restarted:
            self._emit("restart", t=t)
            self._restarted = False
        self._emit(
            "invoke", t=t, invocation=invocation,
            triggers=[{k: v for k, v in trigger.items() if k != "events"} for trigger in triggers],
        )  # fmt: skip
        for event, attempt in deliveries:
            self._emit("deliver", t=t, invocation=invocation, seq=event["seq"], attempt=attempt)

        wall_start = time.monotonic()
        proc, cpu_base = self._ensure_process()
        proc.send({"op": "invoke", "invocation": invocation, "now": t, "triggers": triggers})
        self._stats["invocations"] += 1
        self._inv_messages = 0
        outcome = self._serve(t, invocation, crash, proc, wall_start, cpu_base)
        self._max_inv_messages = max(self._max_inv_messages, self._inv_messages)
        self._max_inv_cpu = max(self._max_inv_cpu, proc.cpu_seconds() - cpu_base)
        elapsed = time.monotonic() - wall_start
        self._wall_used += elapsed
        if outcome is None:
            state.feed.ack(invocation)
            self._emit("end_invocation", t=t, invocation=invocation, status="done", reason=None)
            return
        reason, scenario_level = outcome
        self._cpu_prior += proc.cpu_seconds()
        proc.kill_and_cleanup()
        self._proc = None
        self._emit("end_invocation", t=t, invocation=invocation, status="crash", reason=reason)
        crashes = self._stats["crashes"]
        crashes[reason] = crashes.get(reason, 0) + 1
        state.feed.requeue_unacked(invocation, t + RESTART_DELAY)
        if scenario_level:
            raise _Stop(reason)
        self._up_at = t + RESTART_DELAY
        self._need_start = True
        self._restarted = True

    def _budget_hit(
        self, proc: ControllerProcess, wall_start: float, cpu_base: float, *, force: bool = False
    ) -> tuple[str, bool] | None:
        """`(reason, scenario_level)` when a budget of [PROTO-6] is exceeded, else None."""
        limits = self.limits
        now = time.monotonic()
        elapsed = now - wall_start
        if self._wall_used + elapsed > limits.scenario_wall_s:
            return "watchdog", True
        if elapsed > limits.watchdog_s:
            return "watchdog", False
        if force or now - self._cpu_checked_at >= _SLICE_S:
            self._cpu_checked_at = now
            cpu = proc.cpu_seconds()
            if self._cpu_prior + cpu > limits.scenario_cpu_s:
                return "budget_cpu", True
            if cpu - cpu_base > limits.invocation_cpu_s:
                return "budget_cpu", False
        return None

    def _serve(
        self,
        t: int,
        invocation: int,
        crash: tuple[str, int | str] | None,
        proc: ControllerProcess,
        wall_start: float,
        cpu_base: float,
    ) -> tuple[str, bool] | None:
        """Process the controller's lines until `done`. Return None for `done`, else `(reason, scenario_level)`."""
        limits, state = self.limits, self.state
        messages = commands = 0
        while True:
            hit = self._budget_hit(proc, wall_start, cpu_base)
            if hit:
                return hit
            try:
                line = proc.recv_line(_SLICE_S)
            except ProtocolViolation:
                return ("budget_messages" if messages >= limits.msg_limit else "protocol"), False
            except ControllerExit:
                returncode = proc.wait_exit(_EXIT_WAIT_S)
                cpu = proc.cpu_seconds()
                return classify_exit(returncode, self._cpu_prior, cpu, limits.scenario_cpu_s)
            if line is None:
                continue
            messages += 1
            self._inv_messages = messages
            self._stats["messages"] += 1
            if messages > limits.msg_limit:
                return "budget_messages", False
            try:
                message = parse_message(line, invocation)
            except ProtocolViolation:
                return "protocol", False

            op = message["op"]
            if op == "done":
                hit = self._budget_hit(proc, wall_start, cpu_base, force=True)
                if hit:
                    return hit
                if crash is not None:  # the point was not reached: killed on done, before the acknowledgement
                    return "scheduled", False
                return None
            if op == "query":
                ok, data = run_query(state, t, message.get("q"))
                proc.send(result_ok(message["id"], data) if ok else result_error(message["id"], data))
                continue

            commands += 1
            c = message.get("c")
            if crash is not None and crash[0] == "before_replica" and names_replica(c, str(crash[1])):
                return "scheduled", False
            outcome = execute_command(state, c)
            self._emit(
                "cmd", t=t, invocation=invocation, n=commands, chg=outcome.chg, replica=outcome.replica,
                op=outcome.op, args=outcome.args, ok=outcome.ok, error=outcome.error,
            )  # fmt: skip
            if outcome.applied_seq is not None:
                self._emit(
                    "ack", t=t, ack_id=self._ack_id, replica=outcome.replica, applied_seq=outcome.applied_seq
                )
                self._ack_id += 1
            if crash is not None and crash[0] == "after_command" and commands == crash[1]:
                return "scheduled", False  # the command took effect; its reply is not sent
            proc.send(
                result_ok(message["id"], None)
                if outcome.ok
                else result_error(message["id"], str(outcome.error))
            )

    # --- phase 4: business --------------------------------------------------------------------------------

    def _business_phase(self, t: int) -> None:
        requests = list(self.business.scheduled_steps(t))
        for item in self._workload.get(t, []):
            requests.append(
                {
                    "rid": item.rid,
                    "tick": item.tick,
                    "region": item.region,
                    "account": item.account,
                    "action": item.action,
                    "resource": item.resource,
                    "on_behalf_of": item.on_behalf_of,
                    "params": item.params,
                    "origin": "workload",
                }  # fmt: skip
            )
        for request in requests:
            outcome, effect = self.business.execute(self.state, request, t)
            if outcome not in OUTCOMES:
                raise ValueError(f"business hook returned outcome {outcome!r} for {request['rid']}")
            self._emit(
                "request", t=t, rid=request["rid"], region=request["region"], account=request["account"],
                action=request["action"], resource=request["resource"], on_behalf_of=request["on_behalf_of"],
                params=request["params"], origin=request["origin"], outcome=outcome,
            )  # fmt: skip
            if effect is not None:
                self._emit(
                    "effect", t=t, rid=request["rid"], app=app_of_action(request["action"]), effect=effect
                )


def run_scenario(
    scenario_dir: Path,
    controller_dir: Path,
    out_dir: Path,
    isolation: IsolationConfig | None = None,
    *,
    limits: Limits | None = None,
    business: BusinessHook | None = None,
) -> RunResult:
    """Load the scenario in `scenario_dir` (with its initial snapshot, if any) and run it."""
    scenario_dir = Path(scenario_dir)
    sc = scenario_io.load(scenario_dir)
    if sc.initial_snapshot is None:
        state = PlatformState.new(sc.seed)
    else:
        state = snapshot.load(scenario_dir / sc.initial_snapshot, seed=sc.seed)
    return Runtime(state, sc, controller_dir, out_dir, isolation, business, limits=limits).run()
