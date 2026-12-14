"""Property-based family of the behavioral suite (design 02-P2 section 5 case 4).

Hypothesis draws 1 to 4 processes, each either 1 to 8 random operations (keys 0..3, ids 1..6,
values 0..9) or, with small probability, an interrupted `recover`; the process count bounds the
crashes at 4. Commits are valid by default (about one in nine is `-` or repeats a key). The
generator tracks the effective log length (valid commits with an id not drawn before), the
compaction horizon (the target of the last accepted `compact`) and the pins (the length at each
`snapshot`). `compact` targets are mostly drawn from horizon..length, which the engine accepts;
a low-weight out-of-range draw is length + 1 or, past a first compaction, a target below the
horizon. `readat` snapshot numbers are 0..length + 1, a third of them a pin. A crashing process
crashes in a writing op (`commit`, `snapshot`, `compact`) when it has one, and in three draws of
four in an accepted `compact` that moves the horizon when it has one. A crash draws a
fraction `frac` in [0, 1); once the history runs, the cut is `K = floor(frac * (n + 1))` with `n`
the write count traced on the exact process and disk (so a cut point always lands inside the
write list or at its end). Every history ends with a clean observation process (`audit`, every
key, every key at every snapshot number up to length + 1). Clean processes also check every
quiescent disk and every commit's write bound. The family reports one case: `property` (the search
found nothing) or `property:shrunk` (a failure, whose message ends with the shrunk scenario as JSON).
"""

import json
import math
import shutil
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from independent_oracle.scenario_runner import EngineDown, TraceError, run_scenario, trace_writes

from .cases import Case, Limits, Start, _recovery_writes

MARKER = "shrunk scenario: "
_CLEAN_FLAGS = {"check_each_op": True, "check_commit_bound": True}
_WRITING = ("commit", "snapshot", "compact")
_KINDS = ["commit", "commit", "commit", "read", "readat", "snapshot", "snapshot", "compact", "compact",
          "checkpoint", "audit"]
_KEYS = st.integers(0, 3)
_VALUES = st.integers(0, 9)


@st.composite
def _commit_line(draw, ids):
    """A commit line and whether it is valid. About one draw in nine is invalid: `-` or a repeated key."""
    txn_id = draw(st.integers(1, 6))
    if draw(st.integers(0, 8)) == 0:
        if draw(st.booleans()):
            return f"commit {txn_id} -", False
        key = draw(_KEYS)
        return f"commit {txn_id} {key}={draw(_VALUES)},{key}={draw(_VALUES)}", False
    pairs = draw(st.lists(st.tuples(_KEYS, _VALUES), min_size=1, max_size=3, unique_by=lambda p: p[0]))
    return f"commit {txn_id} " + ",".join(f"{k}={v}" for k, v in pairs), True


@st.composite
def _op_line(draw, state):
    """One operation line. `state` is {"length": effective log length, "ids": ids of valid commits
    drawn so far, "horizon": compaction horizon, "pins": snapshot numbers pinned so far}; a valid
    commit of a new id grows the length, an accepted `compact` moves the horizon and a `snapshot`
    pins the length."""
    kind = draw(st.sampled_from(_KINDS))
    length = state["length"]
    if kind == "commit":
        line, valid = draw(_commit_line(state["ids"]))
        txn_id = int(line.split(" ")[1])
        if valid and txn_id not in state["ids"]:
            state["ids"].add(txn_id)
            state["length"] += 1
        return line
    if kind == "read":
        return f"read {draw(_KEYS)}"
    if kind == "readat":
        if state["pins"] and draw(st.integers(0, 2)) == 0:
            number = draw(st.sampled_from(sorted(state["pins"])))
        else:
            number = draw(st.integers(0, length + 1))
        return f"readat {number} {draw(_KEYS)}"
    if kind == "compact":
        horizon = state["horizon"]
        if draw(st.integers(0, 7)) == 0:  # a rejected target: past the log, or below the horizon
            below = horizon > 0 and draw(st.booleans())
            target = draw(st.integers(0, horizon - 1)) if below else length + 1
        else:
            target = draw(st.integers(horizon, length))
            state["horizon"] = target
        return f"compact {target}"
    if kind == "snapshot":
        state["pins"].add(length)
    return kind


def _observation(length):
    return (["audit"] + [f"read {k}" for k in range(4)]
            + [f"readat {s} {k}" for s in range(length + 2) for k in range(4)])


@st.composite
def histories(draw):
    """A history: a list of process dicts `{"ops": [...], "recover": bool, "crash_op": I | None,
    "frac": f | None, "torn": bool}`. `frac` is None for a clean process; a `recover` process has
    no ops and always a `frac`. The last process is the clean final observation."""
    out = []
    state = {"length": 0, "ids": set(), "horizon": 0, "pins": set()}
    for _ in range(draw(st.integers(1, 4))):
        if draw(st.integers(0, 7)) == 0:
            out.append({"ops": [], "recover": True, "crash_op": None,
                        "frac": draw(st.floats(min_value=0.0, max_value=1.0, exclude_max=True)),
                        "torn": draw(st.booleans())})
            continue
        ops, advancing = [], []  # advancing: indices of accepted compactions that moved the horizon
        for _ in range(draw(st.integers(1, 8))):
            horizon = state["horizon"]
            line = draw(_op_line(state))
            if state["horizon"] > horizon:
                advancing.append(len(ops))
            ops.append(line)
        crash_op = frac = None
        torn = False
        if draw(st.booleans()):
            writing = [i for i, line in enumerate(ops) if line.split(" ")[0] in _WRITING]
            if advancing and draw(st.integers(0, 3)) > 0:
                writing = advancing
            crash_op = draw(st.sampled_from(writing) if writing else st.integers(0, len(ops) - 1))
            frac = draw(st.floats(min_value=0.0, max_value=1.0, exclude_max=True))
            torn = draw(st.booleans())
        out.append({"ops": ops, "recover": False, "crash_op": crash_op, "frac": frac, "torn": torn})
    out.append({"ops": _observation(state["length"]), "recover": False, "crash_op": None, "frac": None,
                "torn": False})
    return out


def _trace_failure(what, exc):
    """A candidate timeout keeps its `timeout:` prefix and an engine that cannot boot is an engine
    failure (`EngineDown`, no prefix); any other trace problem is verifier-side."""
    if isinstance(exc, EngineDown) or str(exc).startswith("timeout:"):
        return str(exc)
    return f"infrastructure: cannot trace {what}: {exc}"


class _OutOfBudget(Exception):
    """The run's wall-clock budget ran out during the search."""


def _run_history(binary, history, work):
    """Run `history` process by process on a fresh data directory; return (failure message or None,
    the scenario run so far with every cut resolved)."""
    shutil.rmtree(work, ignore_errors=True)
    data = Path(work) / "data"
    data.mkdir(parents=True)
    resolved = []
    trace = None
    for process in history:
        if process["recover"]:
            try:
                n = _recovery_writes(binary, data)
            except TraceError as exc:
                return _trace_failure("the recovery writes", exc), resolved
            spec = {"recover": {"k": math.floor(process["frac"] * (n + 1)), "torn": process["torn"]}}
            resolved.append(spec)
            trace = run_scenario(binary, [spec], work, resume=trace)
            if trace.failures:
                return trace.failures[-1], resolved
            continue
        spec = {"ops": list(process["ops"]), "crash": None}
        flags = dict(_CLEAN_FLAGS)
        if process["frac"] is not None:
            try:
                n = trace_writes(binary, data, spec["ops"], process["crash_op"])
            except TraceError as exc:
                return _trace_failure("the writes", exc), resolved
            spec["crash"] = {"op": process["crash_op"], "k": math.floor(process["frac"] * (n + 1)),
                             "torn": process["torn"]}
            flags = {}
        resolved.append(spec)
        trace = run_scenario(binary, [spec], work, resume=trace, **flags)
        if trace.failures:
            return trace.failures[-1], resolved
    return None, resolved


def property_cases(binary, work, limits=None):
    """Run the hypothesis search now and yield its single case (see the module docstring). When
    `limits` says the wall-clock budget ran out, the search stops and the case is a `resource:`
    failure (`property:resource`)."""
    binary = Path(binary)
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    last = {}

    @settings(derandomize=True, max_examples=150, database=None, deadline=None)
    @given(histories())
    def check(history):
        if limits is not None and limits.expired():
            last["budget"] = True
            raise _OutOfBudget()
        message, resolved = _run_history(binary, history, work / "history")
        if message is not None:
            last["message"] = f"{message}; {MARKER}{json.dumps(resolved)}"
            raise AssertionError(message)

    try:
        check()
    except Exception as exc:  # the budget ran out, the shrunk failure, or a verifier-side error
        if last.get("budget") and "message" not in last:
            message = (f"resource: the wall-clock budget of {limits.budget_seconds} s ran out during the "
                       f"property search")
            yield Case("property:resource", [], {}, Start(Path("."), None, None, [message]))
            return
        message = last.get("message")
        if message is None:
            message = f"infrastructure: unexpected {type(exc).__name__}: {exc}"
        yield Case("property:shrunk", [], {}, Start(Path("."), None, None, [message]))
        return
    finally:
        shutil.rmtree(work / "history", ignore_errors=True)
    yield Case("property", [], {}, None)
