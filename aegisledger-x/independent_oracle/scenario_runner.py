"""Scenario runner: drives a compiled `aegis` binary through multi-process scenarios and checks
every answer and the durable state against the independent oracle.

Written from sections 6 to 9 of docs/CONTRACT.md. Standard library plus the oracle modules.

A scenario is a list of process specs:

    {"ops": [op line, ...], "crash": None | {"op": I, "k": K, "torn": bool},
     "checks": bool (optional)}                                                one `run` process
    {"recover": {"k": K | None, "torn": bool}}                                 one `recover` process

`"checks": true` turns `check_each_op` and `check_commit_bound` on for that process only (the
keyword flags of `run_scenario` apply to every process).

A candidate process that runs longer than TIMEOUT_SECONDS is an engine failure whose message
starts with `timeout:`; a verifier-side problem starts with `infrastructure:`.

Event mapping (section 7.4): a clean `run` feeds `op` events then a restart; a `run` that crashes
at parsed op I feeds `op` events for the ops before I, then a `crash` event for op I; a `recover`
is the event `crash (read 0)`.

`run_scenario(..., resume=trace)` continues a scenario from the state a previous call left
behind: the caller puts a copy of that call's `data` directory under `work`, and passes the
earlier `Trace`; the earlier trace is not changed (its checker candidates and records are
forked), and process numbers continue after the earlier ones.
"""

import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .abstract_model import _decode_slot, parse_op
from .history_checker import CapExceeded, Checker, Violation

TIMEOUT_SECONDS = 120
_BLANK = " \t\r\n"
_WRITES_LINE = re.compile(r"writes (0|[1-9][0-9]*)")


class TraceError(Exception):
    """`trace_writes` could not obtain the write count."""


class EngineDown(TraceError):
    """A traced process could not boot the engine (exit 4, `{"down":true}`): a failure of the
    engine (docs/CONTRACT.md section 6), never of the verifier. Messages start with `engine down`."""


EXIT_DOWN = 4


class _Fail(Exception):
    """A failure of the scenario (engine or infrastructure), reported as a failure string."""


@dataclass
class Trace:
    responses: list = field(default_factory=list)  # per process: parsed stdout JSON lines
    exit_codes: list = field(default_factory=list)  # per process
    checker: Checker = field(default_factory=Checker)
    failures: list = field(default_factory=list)  # empty means the scenario passed

    def fork(self):
        """An independent copy: the checker candidates are immutable, so they are shared."""
        checker = Checker()
        checker.candidates = self.checker.candidates
        return Trace([list(r) for r in self.responses], list(self.exit_codes), checker,
                     list(self.failures))


def entry_weight(slot_line):
    """Weight of the entry in a slot line (section 6); a bad or undecodable slot weighs 0."""
    entry = _decode_slot(slot_line)
    if entry is None:
        return 0
    if entry[0] == "txn":
        return len(entry[3]) + 1
    if entry[0] == "image":
        return len(entry[2]) + 1
    return 1


# ----------------------------------------------------------------------------- subprocess helpers


def _exec(command, text=""):
    """Run a command; any failure to run it is a `_Fail`, never another exception."""
    try:
        return subprocess.run([str(c) for c in command], input=text, capture_output=True,
                              text=True, timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        raise _Fail(f"timeout: {command[0]} {command[1]} ran longer than {TIMEOUT_SECONDS} s") from exc
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise _Fail(f"infrastructure: cannot run {command[0]} {command[1]}: {exc}") from exc


def _stdin(ops):
    return "".join(line + "\n" for line in ops)


def _copy(src, dst):
    try:
        shutil.copytree(src, dst)
    except (OSError, shutil.Error) as exc:
        raise _Fail(f"infrastructure: cannot copy {src}: {exc}") from exc


def _inspect(binary, data):
    """Run `inspect` and return the four lists of slot lines."""
    result = _exec([binary, "inspect", "--data", data])
    if result.returncode != 0:
        raise _Fail(f"inspect exited {result.returncode}")
    try:
        files = json.loads(result.stdout)["files"]
    except (ValueError, KeyError, TypeError) as exc:
        raise _Fail(f"inspect printed an unreadable disk: {result.stdout!r}") from exc
    if (not isinstance(files, list) or len(files) != 4
            or any(not isinstance(f, list) or any(not isinstance(x, str) for x in f) for f in files)):
        raise _Fail(f"inspect printed an unexpected disk shape: {result.stdout!r}")
    return files


def inspect_disk(binary, data):
    """The disk of `data` as a tuple of four tuples of slot lines; raises TraceError on failure."""
    try:
        return tuple(tuple(f) for f in _inspect(Path(binary), Path(data)))
    except _Fail as exc:
        raise TraceError(str(exc)) from exc


def _parse_lines(text):
    out = []
    for raw in text.splitlines():
        try:
            out.append(json.loads(raw))
        except ValueError as exc:
            raise _Fail(f"output line is not JSON: {raw!r}") from exc
    return out


def trace_writes(binary, data, ops, i):
    """Write count of parsed op `i` of the process running `ops` on a copy of `data`.

    Runs the same process with `--trace-writes` and returns the `writes n` line of op `i`.
    Raises TraceError on any failure.
    """
    data = Path(data)
    try:
        scratch = Path(tempfile.mkdtemp(prefix=".trace-", dir=data.parent))
    except OSError as exc:
        raise TraceError(f"cannot create a scratch directory next to {data}: {exc}") from exc
    try:
        copy = scratch / "data"
        try:
            shutil.copytree(data, copy)
            result = _exec([binary, "run", "--data", copy, "--trace-writes"], _stdin(ops))
        except (OSError, shutil.Error, _Fail) as exc:
            raise TraceError(str(exc)) from exc
        if result.returncode == EXIT_DOWN:
            raise EngineDown(f"engine down: the traced run of op {i} exited {EXIT_DOWN} "
                             f"(stdout {result.stdout.strip()!r})")
        if result.returncode != 0:
            raise TraceError(f"traced run exited {result.returncode}")
        counts = [int(m.group(1)) for m in map(_WRITES_LINE.fullmatch, result.stderr.splitlines()) if m]
        if not 0 <= i < len(counts):
            raise TraceError(f"no write count for op {i}: stderr was {result.stderr!r}")
        return counts[i]
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _bound_problem(before, after, n_pairs):
    """Commit write bound (section 9) as seen on the disk: None if respected, else a message."""
    total = 0
    for f in range(4):
        old, new = before[f], after[f]
        if new[:len(old)] != old:
            return f"file {f} was not changed by appending only"
        total += sum(entry_weight(line) for line in new[len(old):])
    if total > n_pairs + 3:
        return f"appended weight {total} exceeds {n_pairs} + 3"
    return None


# ----------------------------------------------------------------------------- scenario execution


def _is_count(value):
    """A non-negative integer that is not a bool."""
    return type(value) is int and value >= 0


def _validate(scenario):
    """The first problem with the shape of `scenario`, or None."""
    if not isinstance(scenario, (list, tuple)):
        return "the scenario is not a list of process specs"
    for p, spec in enumerate(scenario):
        where = f"process {p}"
        if not isinstance(spec, dict):
            return f"{where} is not a dict"
        if "recover" in spec:
            if set(spec) != {"recover"}:
                return f"{where} mixes `recover` with other keys {sorted(set(spec) - {'recover'})}"
            rec = spec["recover"]
            if not isinstance(rec, dict) or set(rec) != {"k", "torn"}:
                return f"{where}: `recover` needs exactly the keys k and torn"
            if rec["k"] is not None and not _is_count(rec["k"]):
                return f"{where}: recover k must be a non-negative integer or None"
            if type(rec["torn"]) is not bool:
                return f"{where}: recover torn must be a bool"
            if rec["torn"] and rec["k"] is None:
                return f"{where}: torn recover needs k"
            continue
        unknown = set(spec) - {"ops", "crash", "checks"}
        if unknown:
            return f"{where} has unknown keys {sorted(map(str, unknown))}"
        ops = spec.get("ops")
        if not isinstance(ops, (list, tuple)) or any(not isinstance(line, str) for line in ops):
            return f"{where}: `ops` must be a list of strings"
        if "checks" in spec and type(spec["checks"]) is not bool:
            return f"{where}: `checks` must be a bool"
        crash = spec.get("crash")
        if crash is None:
            continue
        if not isinstance(crash, dict) or set(crash) != {"op", "k", "torn"}:
            return f"{where}: `crash` needs exactly the keys op, k and torn"
        if not _is_count(crash["op"]) or not _is_count(crash["k"]):
            return f"{where}: crash op and k must be non-negative integers"
        if type(crash["torn"]) is not bool:
            return f"{where}: crash torn must be a bool"
    return None


def run_scenario(binary, scenario, work, *, check_each_op=False, check_commit_bound=False,
                 resume=None):
    """Run `scenario` with `binary` in `work`; never raises. See the module docstring."""
    problem = _validate(scenario)
    if problem is not None:
        trace = resume.fork() if resume is not None else Trace()
        trace.failures.append(f"invalid scenario spec: {problem}")
        return trace
    try:
        return _run_scenario(Path(binary), scenario, Path(work), check_each_op, check_commit_bound,
                             resume)
    except Exception as exc:  # last resort: a verifier-side bug is reported, never raised
        trace = resume.fork() if resume is not None else Trace()
        trace.failures.append(f"infrastructure: unexpected {type(exc).__name__}: {exc}")
        return trace


def _run_scenario(binary, scenario, work, check_each_op, check_commit_bound, resume):
    trace = resume.fork() if resume is not None else Trace()
    first = len(trace.exit_codes)
    data = work / "data"
    try:
        if resume is None:
            if data.exists():
                shutil.rmtree(data)
            data.mkdir(parents=True)
        elif not data.is_dir():
            raise OSError(f"{data} does not exist")
    except OSError as exc:
        trace.failures.append(f"infrastructure: cannot prepare {work}: {exc}")
        return trace

    for offset, spec in enumerate(scenario):
        p = first + offset
        try:
            if "recover" in spec:
                _recover(binary, data, spec["recover"], p, trace)
            else:
                checks = spec.get("checks", False)
                _run_process(binary, data, work, spec, p, trace, check_each_op or checks,
                             check_commit_bound or checks)
        except _Fail as exc:
            prefix = ""
            message = str(exc)
            for tag in ("infrastructure:", "timeout:"):
                if message.startswith(tag):
                    prefix, message = tag + " ", message[len(tag):].strip()
            if not message.startswith("process"):
                message = f"process {p}: {message}"
            trace.failures.append(prefix + message)
            return trace
    return trace


def _recover(binary, data, spec, p, trace):
    k, torn = spec["k"], spec["torn"]
    command = [binary, "recover", "--data", data]
    if k is not None:
        command += ["--crash-k", str(k)] + (["--torn"] if torn else [])
    result = _exec(command)
    trace.exit_codes.append(result.returncode)
    expected = 0 if k is None else 3
    stdout = _parse_lines(result.stdout)
    trace.responses.append(stdout)
    if result.returncode == 4 or any(r == {"down": True} for r in stdout):
        raise _Fail(f"process {p}: engine down on recover (exit {result.returncode})")
    if result.returncode != expected:
        raise _Fail(f"process {p}: recover exit code {result.returncode}, expected {expected}")
    if stdout:
        raise _Fail(f"process {p}: recover printed {stdout!r}")
    _crash(trace.checker, "read 0", p, 0)


def _crash(checker, line, p, i):
    """One `crash` event; hitting the candidate cap is an infrastructure failure."""
    try:
        checker.crash(line)
    except CapExceeded as exc:
        raise _Fail(f"infrastructure: process {p} op {i}: {exc}") from exc


def _feed(checker, line, observed, p, i):
    """One `op` event; Violation becomes a failure naming the process and op."""
    try:
        checker.op(line, observed)
    except CapExceeded as exc:
        raise _Fail(f"infrastructure: process {p} op {i}: {exc}") from exc
    except Violation as exc:
        raise _Fail(f"process {p} op {i}: {exc}") from exc


def _run_process(binary, data, work, spec, p, trace, check_each_op, check_commit_bound):
    ops = list(spec["ops"])
    crash = spec.get("crash")
    parsed_ops = [parse_op(line) for line in ops if line.strip(_BLANK) != ""]
    n = sum(op is not None for op in parsed_ops)
    crashing = crash is not None and crash["op"] < n
    expected_exit = 3 if crashing else 0

    command = [binary, "run", "--data", data]
    if crash is not None:
        command += ["--crash-op", str(crash["op"]), "--crash-k", str(crash["k"])]
        if crash["torn"]:
            command.append("--torn")
    need_pre = (check_each_op or check_commit_bound) and n > 0
    try:
        scratch = Path(tempfile.mkdtemp(prefix=".scratch-", dir=work))
    except OSError as exc:
        raise _Fail(f"infrastructure: process {p}: cannot create a scratch directory in {work}: {exc}") from exc
    try:
        pre = scratch / "pre"
        if need_pre:
            _copy(data, pre)
        result = _exec(command, _stdin(ops))
        trace.exit_codes.append(result.returncode)
        responses = _parse_lines(result.stdout)
        trace.responses.append(responses)
        if result.returncode == 4 or any(r == {"down": True} for r in responses):
            raise _Fail(f"process {p}: engine down (exit {result.returncode})")
        if result.returncode != expected_exit:
            raise _Fail(f"process {p}: exit code {result.returncode}, expected {expected_exit}")

        snaps = {}

        def snap(m):
            """Disk after the first m parsed ops of this process (m >= 1), from a copy of the
            pre-process disk cut by `--crash-op m --crash-k 0`: with memory live that leaves
            exactly the disk after op m-1."""
            if m in snaps:
                return snaps[m]
            if m == n and not crashing:
                snaps[m] = _inspect(binary, data)
                return snaps[m]
            copy = scratch / f"snap-{m}"
            _copy(pre, copy)
            cut = _exec([binary, "run", "--data", copy, "--crash-op", str(m), "--crash-k", "0"], _stdin(ops))
            if cut.returncode != 3:
                raise _Fail(f"process {p} op {m - 1}: cut copy exited {cut.returncode}, expected 3")
            snaps[m] = _inspect(binary, copy)
            return snaps[m]

        position = 0  # next response to consume
        i = 0  # parsed op index
        for line in ops:
            if line.strip(_BLANK) == "":
                continue
            op = parse_op(line)
            if op is not None and crashing and i == crash["op"]:
                _crash(trace.checker, line, p, i)
                break
            if position >= len(responses):
                label = f"op {i}" if op is not None else f"line {line!r}"
                raise _Fail(f"process {p} {label}: no response")
            observed = responses[position]
            position += 1
            if op is None:
                if observed != {"error": "parse"}:
                    raise _Fail(f"process {p} line {line!r}: expected the parse error, got {observed!r}")
                continue
            _feed(trace.checker, line, observed, p, i)
            if check_each_op and (crashing or i + 1 < n):
                files = snap(i + 1)
                if not trace.checker.faithful(files):
                    raise _Fail(f"process {p} op {i}: disk not faithful after the op: {files!r}")
            if check_commit_bound and i >= 1 and op[0] == "commit":
                _check_commit_bound(binary, pre, ops, p, i, op, snap)
            i += 1
        if position != len(responses):
            raise _Fail(f"process {p}: {len(responses) - position} unexpected output line(s)")

        if not crashing:
            trace.checker.restart()
            if n > 0:
                files = snap(n)
                if not trace.checker.faithful(files):
                    raise _Fail(f"process {p}: disk not faithful at the end of the process: {files!r}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _check_commit_bound(binary, pre, ops, p, i, op, snap):
    """Section 9 for a commit (whatever its answer) that is not the first op of its process: its
    own writes are appends only and weigh at most `|writes| + 3`."""
    n_pairs = len(op[2])
    problem = _bound_problem(snap(i), snap(i + 1), n_pairs)
    if problem is not None:
        raise _Fail(f"process {p} op {i}: commit write bound: {problem}")
    try:
        writes = trace_writes(binary, pre, ops, i)
    except EngineDown as exc:
        raise _Fail(f"process {p} op {i}: commit write bound: {exc}") from exc
    except TraceError as exc:
        tag = "timeout" if str(exc).startswith("timeout:") else "infrastructure"
        raise _Fail(f"{tag}: process {p} op {i}: trace_writes: {exc}") from exc
    if writes > n_pairs + 3:
        raise _Fail(f"process {p} op {i}: commit write bound: {writes} writes exceed {n_pairs} + 3")
