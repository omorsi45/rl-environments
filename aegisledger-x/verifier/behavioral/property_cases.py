"""Property-based family of the behavioral suite (design 02-P2 section 5 case 4).

Hypothesis draws a history of 1 to 4 processes of random operations (keys 0..3, ids 1..6, values
0..9, compaction targets and snapshot numbers 0..len+1) with at most 4 crashes. A crash draws a
fraction `frac` in [0, 1); once the history runs, the cut is `K = floor(frac * (n + 1))` with `n`
the write count traced on the exact process and disk (so a cut point always lands inside the
write list or at its end). Clean processes also check every quiescent disk and every commit's
write bound. The family reports one case: `property` (the search found nothing) or
`property:shrunk` (a failure, whose message ends with the shrunk scenario as JSON).
"""

import json
import math
import shutil
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from independent_oracle.scenario_runner import TraceError, run_scenario, trace_writes

from .cases import Case, Start

MARKER = "shrunk scenario: "
MAX_CRASHES = 4
_CLEAN_FLAGS = {"check_each_op": True, "check_commit_bound": True}


@st.composite
def _op_line(draw, length):
    """One operation line; `length` bounds the log length so far (the number of commits drawn)."""
    kind = draw(st.sampled_from(
        ["commit", "commit", "commit", "read", "readat", "snapshot", "compact", "checkpoint", "audit"]))
    if kind == "commit":
        txn_id = draw(st.integers(1, 6))
        pairs = draw(st.lists(st.tuples(st.integers(0, 3), st.integers(0, 9)), max_size=3))
        return f"commit {txn_id} " + (",".join(f"{k}={v}" for k, v in pairs) if pairs else "-")
    if kind == "read":
        return f"read {draw(st.integers(0, 3))}"
    if kind == "readat":
        return f"readat {draw(st.integers(0, length + 1))} {draw(st.integers(0, 3))}"
    if kind == "compact":
        return f"compact {draw(st.integers(0, length + 1))}"
    return kind


@st.composite
def histories(draw):
    """A history: a list of 1..4 process dicts `{"ops": [...], "crash_op": I | None, "frac": f | None,
    "torn": bool}`; `frac` is None for a clean process."""
    out = []
    length = 0
    crashes = 0
    for _ in range(draw(st.integers(1, 4))):
        ops = []
        for _ in range(draw(st.integers(1, 8))):
            line = draw(_op_line(length))
            ops.append(line)
            length += line.startswith("commit")
        crash_op = frac = None
        torn = False
        if crashes < MAX_CRASHES and draw(st.booleans()):
            crashes += 1
            crash_op = draw(st.integers(0, len(ops) - 1))
            frac = draw(st.floats(min_value=0.0, max_value=1.0, exclude_max=True))
            torn = draw(st.booleans())
        out.append({"ops": ops, "crash_op": crash_op, "frac": frac, "torn": torn})
    return out


def _run_history(binary, history, work):
    """Run `history` process by process on a fresh data directory; return (failure message or None,
    the scenario run so far with every cut resolved)."""
    shutil.rmtree(work, ignore_errors=True)
    data = Path(work) / "data"
    data.mkdir(parents=True)
    resolved = []
    trace = None
    for process in history:
        spec = {"ops": list(process["ops"]), "crash": None}
        flags = dict(_CLEAN_FLAGS)
        if process["frac"] is not None:
            try:
                n = trace_writes(binary, data, spec["ops"], process["crash_op"])
            except TraceError as exc:
                return f"infrastructure: cannot trace the writes: {exc}", resolved
            spec["crash"] = {"op": process["crash_op"], "k": math.floor(process["frac"] * (n + 1)),
                             "torn": process["torn"]}
            flags = {}
        resolved.append(spec)
        trace = run_scenario(binary, [spec], work, resume=trace, **flags)
        if trace.failures:
            return trace.failures[-1], resolved
    return None, resolved


def property_cases(binary, work):
    """Run the hypothesis search now and yield its single case (see the module docstring)."""
    binary = Path(binary)
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    last = {}

    @settings(derandomize=True, max_examples=150, database=None, deadline=None)
    @given(histories())
    def check(history):
        message, resolved = _run_history(binary, history, work / "history")
        if message is not None:
            last["message"] = f"{message}; {MARKER}{json.dumps(resolved)}"
            raise AssertionError(message)

    try:
        check()
    except Exception as exc:  # the shrunk failure, or a verifier-side error
        message = last.get("message")
        if message is None:
            message = f"infrastructure: unexpected {type(exc).__name__}: {exc}"
        yield Case("property:shrunk", [], {}, Start(Path("."), None, None, [message]))
        return
    finally:
        shutil.rmtree(work / "history", ignore_errors=True)
    yield Case("property", [], {}, None)
