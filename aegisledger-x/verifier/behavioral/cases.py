"""Case families of the behavioral suite.

A `Case` is `(case_id, scenario, flags)` plus an optional `start`: a crashed state produced once
and shared by every follow-up case built on it (the efficiency rule of design 02-P2 section 5).
`scenario` is a list of process specs as in independent_oracle.scenario_runner; with a `start`
it holds only the follow-up processes and runs on a copy of `start.data` with `start.trace`
resumed. `flags` are the keyword options of `run_scenario`.

Families (the case id prefix before the first `:`):
- `fixed`: 25 hand-written business scenarios, every quiescent point and every commit's
  write bound checked.
- `single`: exhaustive single crashes. For each template T1..T5, each op position i, each crash
  point K in 0..n (n = write count of that op, traced on the exact process), torn or not, in
  two styles (`same`: the crash is op i of the process that also ran ops 0..i-1; `fresh`: a clean
  process ran ops 0..i-1, then a new process crashes at its op 0), then two follow-ups
  (`direct`: write process then observation; `recover-first`: a clean `recover` first).
- `second`: from every distinct crashed state of T1 and T2, a second crash during a writing op
  (`commit`, `snapshot`, `compact`) run first in its process, at every cut point K in 0..n
  (traced) and both torn values, then the follow-ups `direct`, `recover-first` and `boot` (one
  `checkpoint`, whose end-of-process check proves the boot left a faithful disk).
- `interrupted`: from every distinct crashed state of T1 and T2, rounds of interrupted
  `recover` processes: every pair (K1, K2) over 0..n_rec and three rounds over {0, 1, n_rec - 1,
  n_rec}, n_rec re-traced before each round, both torn values per round, then the same three
  follow-ups. Intermediate states are shared (memoized by disk and checker candidates).

Resource limits (`Limits`): a wall-clock budget for a whole run (the runner reports every case it
did not get to as a `resource:` failure) and a cap on traced write counts. A state whose traced
write count n exceeds `max_writes` is enumerated over K in {0, 1, n - 1, n} only and the run
records `resource: capped n=<n>` for it; that is a note in the results, not a failure.

Every follow-up write process carries `"checks": true`, so after a crash the per-op faithfulness
and the commit write bound of its commits (the commits at index 1 and 2 are bounded) are checked
on the recovered engine, while the observation process stays unchecked.

`second` and `interrupted` keep one crashed state per (disk, checker candidates, follow-up
scenarios). A filtered run (`only`) builds only the states whose ids match, so it can keep a state
that a full run deduplicates away in favor of an earlier one, and the case ids of a filtered run
can differ from those of a full run.
"""

import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import NamedTuple, Optional

from independent_oracle.scenario_runner import (
    EXIT_DOWN, TIMEOUT_SECONDS, EngineDown, TraceError, inspect_disk, run_scenario, trace_writes)

from .templates import TEMPLATES

KEYS = (0, 1, 2)
FRESH_ID = 900
BOUNDED_IDS = ((901, "3=3"), (902, "2=2"))  # the commits after the fresh one: at index 1 and 2
DEFAULT_MAX_WRITES = 16


class Limits:
    """Resource limits of one run: `max_writes` caps the traced write count that is enumerated
    exhaustively, `budget_seconds` (None for unlimited) is the wall-clock budget of the run. The
    capped states are collected in `capped` as (where, n) pairs."""

    def __init__(self, max_writes=DEFAULT_MAX_WRITES, budget_seconds=None):
        self.max_writes = max_writes
        self.budget_seconds = budget_seconds
        self._started = time.monotonic()
        self.capped = set()

    def expired(self):
        return self.budget_seconds is not None and time.monotonic() - self._started >= self.budget_seconds

    def cuts(self, n, where):
        """The crash points K to enumerate for a state with `n` traced writes: 0..n, or only
        {0, 1, n - 1, n} (and a note in `capped`) when n exceeds the cap."""
        if n <= self.max_writes:
            return list(range(n + 1))
        self.capped.add((where, n))
        return _edge_cuts(n)

    def capped_notes(self):
        return [{"where": where, "n": n, "note": f"resource: capped n={n}"} for where, n in sorted(self.capped)]


def infra(exc):
    """The failure message of a verifier-side exception; a candidate timeout keeps its `timeout:`
    prefix, and an engine that cannot boot (`EngineDown`) is an engine failure, without prefix."""
    if isinstance(exc, EngineDown) or str(exc).startswith("timeout:"):
        return str(exc)
    return f"infrastructure: {exc}"


class Start(NamedTuple):
    """A crashed state: its data directory, the checker trace up to the crash, its disk, and the
    failures met while producing it (non-empty means every case on it fails with those)."""
    data: Path
    trace: object
    disk: Optional[tuple]
    failures: list


class Case(NamedTuple):
    case_id: str
    scenario: list
    flags: dict
    start: Optional[Start] = None


def clean(*ops):
    return {"ops": list(ops), "crash": None}


def checked(*ops):
    """A clean process whose per-op faithfulness and commit write bound are checked."""
    return {"ops": list(ops), "crash": None, "checks": True}


def family(case_id):
    return case_id.split(":", 1)[0]


# ----------------------------------------------------------------------------- fixed scenarios

_BOTH = {"check_each_op": True, "check_commit_bound": True}

WORKED_SESSION = [  # the contract's worked session (section 2), without the expected answers
    "commit 1 0=1,1=2", "commit 2 0=3", "commit 1 0=9", "commit 3 -", "commit 5 0=1,0=2",
    "read 0", "read 1", "read 7", "snapshot", "commit 4 1=5", "readat 2 1", "readat 3 1",
    "readat 4 1", "compact 2", "readat 1 0", "readat 2 0", "compact 1", "compact 9",
    "commit 2 0=0", "audit",
]


def fixed_cases():
    """The fixed business scenarios (design section 5 case 1)."""
    def case(name, *processes):
        return Case(f"fixed:{name}", list(processes), dict(_BOTH))

    out = [
        case("worked-session", clean(*WORKED_SESSION)),
        case("commit-duplicate-invalid",
             clean("commit 1 0=1", "commit 1 0=2,1=2", "commit 2 -", "commit 3 0=1,1=2,2=3",
                   "read 0", "read 1", "read 2", "audit")),
        case("rejected-repeated-key-does-not-claim-the-id",
             clean("commit 5 0=1,0=2", "audit", "commit 5 0=1", "read 0", "commit 5 0=2", "audit")),
        case("reads-of-missing-and-overwritten-keys",
             clean("read 0", "commit 1 0=1", "commit 2 0=2", "commit 3 1=3", "read 0", "read 1",
                   "read 2", "audit")),
        case("readat-in-and-out-of-range",
             clean("readat 0 0", "commit 1 0=1", "commit 2 0=2,1=1", "commit 3 1=2", "readat 0 0",
                   "readat 1 0", "readat 2 0", "readat 2 1", "readat 3 1", "readat 4 1", "readat 9 0")),
        case("snapshot-at-zero-survives-compaction",
             clean("snapshot", "commit 1 0=1", "commit 2 0=2", "compact 2", "readat 0 0", "readat 1 0",
                   "readat 2 0", "audit")),
        case("snapshot-is-idempotent",
             clean("snapshot", "snapshot", "commit 1 0=1", "snapshot", "snapshot", "compact 1",
                   "readat 0 0", "readat 1 0", "audit")),
        case("compaction-at-the-horizon",
             clean("compact 0", "commit 1 0=1", "compact 0", "compact 1", "compact 1", "read 0",
                   "readat 1 0", "readat 0 0", "audit")),
        case("compaction-beyond-the-log-is-rejected",
             clean("compact 1", "commit 1 0=1", "compact 2", "compact 9", "compact 1", "audit")),
        case("compaction-below-the-horizon-is-rejected",
             clean("commit 1 0=1", "commit 2 0=2", "commit 3 0=3", "compact 2", "compact 1",
                   "compact 0", "compact 2", "compact 3", "compact 2", "audit")),
        case("pinned-snapshot-below-the-horizon",
             clean("commit 1 0=1", "snapshot", "commit 2 0=2", "commit 3 1=3", "compact 3", "readat 1 0",
                   "readat 0 0", "readat 2 0", "readat 3 1", "audit")),
        case("duplicate-of-a-compacted-id-returns-the-original-receipt",
             clean("commit 1 0=1", "commit 2 1=2", "commit 3 2=3", "compact 3", "commit 1 0=9",
                   "commit 2 -", "commit 3 2=3,0=0", "commit 4 0=4", "audit")),
        case("audit-across-compaction",
             clean("audit", "commit 1 0=1", "audit", "commit 2 0=2", "compact 1", "audit", "commit 3 1=1",
                   "compact 3", "audit")),
        case("commit-after-compaction-keeps-numbering",
             clean("commit 1 0=1", "commit 2 0=2", "compact 2", "commit 3 0=3", "readat 2 0", "readat 3 0",
                   "snapshot", "commit 4 1=4", "readat 3 1", "readat 4 1", "audit")),
        case("checkpoints-change-nothing", clean(*TEMPLATES["T4"])),
        case("template-T1", clean(*TEMPLATES["T1"])),
        case("template-T2", clean(*TEMPLATES["T2"])),
        case("template-T3", clean(*TEMPLATES["T3"])),
        case("template-T5", clean(*TEMPLATES["T5"])),
        case("parse-errors-and-blank-lines-are-not-operations",
             clean("bogus", "", "commit 1 0=1", "commit 01 0=1", "read 0", "  ", "read  0", "audit")),
        case("restart-between-every-op-T1", *[clean(line) for line in TEMPLATES["T1"]]),
        case("restart-between-every-op-T2", *[clean(line) for line in TEMPLATES["T2"]]),
        case("restart-between-every-op-T3", *[clean(line) for line in TEMPLATES["T3"]]),
        case("restart-between-every-op-T5", *[clean(line) for line in TEMPLATES["T5"]]),
        case("clean-recover-between-processes",
             clean("commit 1 0=1", "snapshot", "commit 2 0=2"),
             {"recover": {"k": None, "torn": False}},
             clean("compact 2", "readat 1 0", "audit"),
             {"recover": {"k": None, "torn": False}},
             clean("commit 3 0=3", "read 0", "audit")),
    ]
    return out


# ----------------------------------------------------------------------------- follow-ups

SECOND_ID = 901  # id of the commit run as the second crash
SECOND_TEMPLATES = ("T1", "T2")  # the templates the second-crash and interrupted families use


def _observation(keys, top):
    """The observation process: audit, every key, every snapshot number up to `top`."""
    return (["audit"] + [f"read {k}" for k in keys]
            + [f"readat {s} {k}" for s in range(top + 1) for k in keys])


def _follow_ups(ops, i, *, extra_write=(), grow=0, keys=KEYS, boot=False):
    """The follow-up scenarios after a crash at op i of a template: `direct` (write process then
    observation), `recover-first` (a clean `recover` before them) and, with `boot`, a process of
    one `checkpoint` (the boot's recovery writes, then the end-of-process durable-state check).

    `extra_write` is added to the write process (the second crash's own commit again) and `grow`
    widens the observed snapshot range by that many commits. The write process is checked
    (`checks`): after the crash its commits at index 1 and 2 (ids 901 and 902) meet the write
    bound and every op leaves a faithful disk."""
    line = ops[i].split(" ")
    write = [f"commit {FRESH_ID} 1=9"] + [f"commit {txn_id} {pairs}" for txn_id, pairs in BOUNDED_IDS]
    if line[0] == "commit":
        write.append(f"commit {line[1]} 0=5")  # the crashed op's id again: committed or duplicate
    write.extend(extra_write)
    write.append("snapshot")
    commits = sum(1 for text in ops if text.startswith("commit"))
    top = commits + 3 + 1 + grow  # the length grows by at most the template's commits plus the three fresh ones
    direct = [checked(*write), clean(*_observation(keys, top))]
    out = {"direct": direct, "recover-first": [{"recover": {"k": None, "torn": False}}] + direct}
    if boot:
        out["boot"] = [clean("checkpoint")]
    return out


def _compatible(head, only):
    """Could some case id starting with `head` also start with `only`?"""
    return head.startswith(only) or only.startswith(head)


def _failing(case_id, message):
    return Case(case_id, [], {}, Start(Path("."), None, None, [message]))


# ----------------------------------------------------------------------------- crashed states


class CrashedState(NamedTuple):
    """A crashed state of template `template` after op `index`, named by `label`
    (`T1:op3:k2:torn:same`). `prepared` is False when the state could not be made (a failure of
    the prefix or of the write count); `start.failures` then holds the reason."""
    label: str
    template: str
    index: int
    start: Start
    prepared: bool = True


def _crashed_states(binary, work, family_name, names, only, limits):
    """Yield the crashed state of every template op, crash point and torn value (design section 5
    case 2), built lazily under `work` (the caller removes it). A state is built only when some
    case id `<family_name>:<label>:...` could start with `only`."""
    binary = Path(binary)
    work = Path(work)
    counter = 0
    for name in names:
        ops = TEMPLATES[name]
        for i, op_line in enumerate(ops):
            if not _compatible(f"{family_name}:{name}:op{i}:", only):
                continue
            for style in ("same", "fresh"):
                prefix_dir = work / f"prefix-{name}-{i}-{style}"
                try:
                    if style == "same":
                        prefix_trace = None
                        scenario_ops = ops[:i + 1]
                        prefix_dir.mkdir(parents=True, exist_ok=True)
                        (prefix_dir / "data").mkdir(exist_ok=True)
                        crash_at, trace_ops = i, ops[:i + 1]
                    else:
                        prefix = [clean(*ops[:i])] if i > 0 else []
                        prefix_trace = run_scenario(binary, prefix, prefix_dir)
                        if prefix_trace.failures:
                            yield CrashedState(f"{name}:op{i}:{style}:prefix", name, i,
                                               Start(Path("."), None, None, [prefix_trace.failures[0]]), False)
                            continue
                        scenario_ops = [op_line]
                        crash_at, trace_ops = 0, [op_line]
                    n = trace_writes(binary, prefix_dir / "data", trace_ops, crash_at)
                except (OSError, TraceError) as exc:
                    yield CrashedState(f"{name}:op{i}:{style}:trace", name, i,
                                       Start(Path("."), None, None, [infra(exc)]), False)
                    continue
                try:
                    for k in limits.cuts(n, f"{family_name}:{name}:op{i}:{style}"):
                        for torn in (False, True):
                            label = f"{name}:op{i}:k{k}:{'torn' if torn else 'plain'}:{style}"
                            if not _compatible(f"{family_name}:{label}:", only):
                                continue
                            counter += 1
                            crash = {"op": crash_at, "k": k, "torn": torn}
                            start = _crashed_state(binary, work / "crashed" / str(counter), prefix_dir,
                                                   prefix_trace, {"ops": scenario_ops, "crash": crash})
                            yield CrashedState(label, name, i, start)
                finally:
                    shutil.rmtree(prefix_dir, ignore_errors=True)


def _state_key(start):
    """Equal keys mean the same disk and the same checker candidates, so the same outcomes."""
    return (start.disk, start.trace.checker.candidates)


def _state_follow_ups(state):
    """The follow-ups of the `interrupted` family for a crashed state (the `single` and `second`
    families add their own extras, see `_second_follow_ups`)."""
    return _follow_ups(TEMPLATES[state.template], state.index, boot=True)


def _second_follow_ups(state):
    """The follow-ups of the `second` family: they depend on the second crash's op kind."""
    ops = TEMPLATES[state.template]
    return {kind: _follow_ups(ops, state.index, extra_write=[f"commit {SECOND_ID} 0=5"] if kind == "commit" else [],
                              grow=1, keys=KEYS + (3,), boot=True)
            for kind in ("commit", "snapshot", "compact")}


def _distinct(states, follow_ups=_state_follow_ups):
    """The crashed states with a distinct (disk, candidates, follow-up scenarios); states that
    failed are all kept. Two states of one template op share their follow-ups, but states of
    different ops (a different crashed id, a different observed range) may not."""
    seen = set()
    for state in states:
        start = state.start
        if start.failures or start.disk is None or start.trace is None:
            yield state
            continue
        key = _state_key(start) + (json.dumps(follow_ups(state), sort_keys=True),)
        if key not in seen:
            seen.add(key)
            yield state


def _crashed_state(binary, root, prefix_dir, prefix_trace, process):
    """Produce one crashed state in `root`: the prefix state (if any) plus the process."""
    try:
        root.mkdir(parents=True)
        if prefix_trace is not None:
            shutil.copytree(prefix_dir / "data", root / "data")
        trace = run_scenario(binary, [process], root, resume=prefix_trace)
    except OSError as exc:
        return Start(root / "data", None, None, [f"infrastructure: cannot make the crashed state: {exc}"])
    if trace.failures:
        return Start(root / "data", trace, None, list(trace.failures))
    try:
        disk = inspect_disk(binary, root / "data")
    except TraceError as exc:
        return Start(root / "data", trace, None, [infra(exc)])
    return Start(root / "data", trace, disk, [])


# ----------------------------------------------------------------------------- single crashes


def single_crash_cases(binary, work, only="", limits=None):
    """Yield the single-crash cases (design section 5 case 2), crashed states built lazily.

    The crashed states live under `work` until the caller removes it. `only` keeps the cases whose
    id starts with it.
    """
    limits = limits or Limits()
    for state in _crashed_states(binary, work, "single", TEMPLATES, only, limits):
        if not state.prepared:
            yield Case(f"single:{state.label}", [], {}, state.start)
            continue
        follow_ups = _follow_ups(TEMPLATES[state.template], state.index)
        for variant, scenario in follow_ups.items():
            case_id = f"single:{state.label}:{variant}"
            if case_id.startswith(only):
                yield Case(case_id, scenario, {}, state.start)


# ----------------------------------------------------------------------------- second crashes


def _second_ops(start):
    """The writing ops run as the second crash from a crashed state: a commit of a fresh id (key 3,
    so that it is observed), a snapshot, and a compaction to the shortest log length any
    candidate still allows (valid in every candidate)."""
    length = min(len(c.txns) for c in start.trace.checker.candidates)
    return {"commit": f"commit {SECOND_ID} 3=3", "snapshot": "snapshot", "compact": f"compact {length}"}


def second_crash_cases(binary, work, only="", limits=None):
    """Yield the second-crash cases (design section 8 item 3): from every distinct crashed state of
    T1 and T2, each writing op run first in a process with `--crash-op 0` at every cut point K in
    0..n (n traced on the state, recovery writes included) and both torn values, then follow-ups."""
    binary = Path(binary)
    work = Path(work)
    limits = limits or Limits()
    for state in _distinct(_crashed_states(binary, work / "states", "second", SECOND_TEMPLATES, only, limits),
                           _second_follow_ups):
        if not state.prepared or state.start.failures:
            yield Case(f"second:{state.label}", [], {}, state.start)
            continue
        ops = TEMPLATES[state.template]
        for kind, op_line in _second_ops(state.start).items():
            head = f"second:{state.label}:{kind}:"
            if not _compatible(head, only):
                continue
            try:
                n = trace_writes(binary, state.start.data, [op_line], 0)
            except TraceError as exc:
                yield _failing(f"{head}trace", infra(exc))
                continue
            extra = [f"commit {SECOND_ID} 0=5"] if kind == "commit" else []
            follow_ups = _follow_ups(ops, state.index, extra_write=extra, grow=1, keys=KEYS + (3,), boot=True)
            for k in limits.cuts(n, head.rstrip(":")):
                for torn in (False, True):
                    crash = {"op": 0, "k": k, "torn": torn}
                    for variant, scenario in follow_ups.items():
                        case_id = f"{head}k{k}:{'torn' if torn else 'plain'}:{variant}"
                        if case_id.startswith(only):
                            yield Case(case_id, [{"ops": [op_line], "crash": crash}] + scenario, {}, state.start)


# ----------------------------------------------------------------------------- interrupted recovery

_RECOVER_WRITES = re.compile(r"writes (0|[1-9][0-9]*)")


def _recovery_writes(binary, data):
    """Write count of a `recover` on a copy of `data` (n_rec), from `--trace-writes`."""
    data = Path(data)
    scratch = Path(tempfile.mkdtemp(prefix=".rec-", dir=data.parent))
    try:
        copy = scratch / "data"
        shutil.copytree(data, copy)
        result = subprocess.run([str(binary), "recover", "--data", str(copy), "--trace-writes"],
                                capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
        counts = [int(m.group(1)) for m in map(_RECOVER_WRITES.fullmatch, result.stderr.splitlines()) if m]
        if result.returncode == EXIT_DOWN:
            raise EngineDown(f"engine down: the traced recover exited {EXIT_DOWN} "
                             f"(stdout {result.stdout.strip()!r})")
        if result.returncode != 0 or len(counts) != 1:
            raise TraceError(f"traced recover exited {result.returncode}, stderr {result.stderr!r}")
        return counts[0]
    except subprocess.TimeoutExpired as exc:
        raise TraceError(f"timeout: a traced recover ran longer than {TIMEOUT_SECONDS} s") from exc
    except (OSError, shutil.Error, subprocess.SubprocessError) as exc:
        raise TraceError(f"cannot trace a recover: {exc}") from exc
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


class _Explorer:
    """Interrupted-recovery rounds from a crashed state, memoized by disk and checker candidates:
    a round that leads to a state seen before costs nothing."""

    def __init__(self, binary, work):
        self.binary = Path(binary)
        self.work = Path(work)
        self._children = {}
        self._counts = {}
        self._made = 0

    def count(self, start):
        """n_rec of `start`'s disk (re-traced on every distinct state)."""
        key = _state_key(start)
        if key not in self._counts:
            self._counts[key] = _recovery_writes(self.binary, start.data)
        return self._counts[key]

    def child(self, start, k, torn):
        """The state after one `recover` process cut at `k` with `torn`."""
        key = (_state_key(start), k, torn)
        if key not in self._children:
            self._made += 1
            self._children[key] = _crashed_state(self.binary, self.work / "rounds" / str(self._made),
                                                 start.data.parent, start.trace,
                                                 {"recover": {"k": k, "torn": torn}})
        return self._children[key]


def _edge_cuts(n):
    return sorted({k for k in (0, 1, n - 1, n) if 0 <= k <= n})


def _rounds(explorer, start, depth, cuts, path):
    """Yield (path tokens, state) for every sequence of `depth` interrupted recoveries from `start`;
    a state that failed ends its path."""
    if depth == 0:
        yield path, start
        return
    for k in cuts(explorer.count(start)):
        for torn in (False, True):
            token = f"k{k}{'t' if torn else 'p'}"
            child = explorer.child(start, k, torn)
            if child.failures or child.disk is None or child.trace is None:
                yield path + [token], child
            else:
                yield from _rounds(explorer, child, depth - 1, cuts, path + [token])


def interrupted_recovery_cases(binary, work, only="", limits=None):
    """Yield the interrupted-recovery cases (design section 8 item 4): from every distinct crashed
    state of T1 and T2 with n_rec > 0, every pair (K1, K2) over 0..n_rec and every triple over
    {0, 1, n_rec - 1, n_rec}, n_rec re-traced before each round, both torn values per round, then
    follow-ups. Case id: `interrupted:<label>:<k1><p|t>-<k2><p|t>[-...]:<variant>`."""
    binary = Path(binary)
    work = Path(work)
    explorer = _Explorer(binary, work)
    limits = limits or Limits()
    for state in _distinct(_crashed_states(binary, work / "states", "interrupted", SECOND_TEMPLATES, only, limits)):
        if not state.prepared or state.start.failures:
            yield Case(f"interrupted:{state.label}", [], {}, state.start)
            continue
        head = f"interrupted:{state.label}:"
        try:
            if explorer.count(state.start) == 0:
                continue
        except TraceError as exc:
            yield _failing(f"{head}trace", infra(exc))
            continue
        follow_ups = _follow_ups(TEMPLATES[state.template], state.index, boot=True)
        for depth, cuts in ((2, lambda n: limits.cuts(n, head.rstrip(":"))), (3, _edge_cuts)):
            try:
                for path, final in _rounds(explorer, state.start, depth, cuts, []):
                    case_id = f"{head}{'-'.join(path)}"
                    if final.failures or final.disk is None:
                        if f"{case_id}:state".startswith(only):
                            yield Case(f"{case_id}:state", [], {}, final)
                        continue
                    for variant, scenario in follow_ups.items():
                        if f"{case_id}:{variant}".startswith(only):
                            yield Case(f"{case_id}:{variant}", scenario, {}, final)
            except TraceError as exc:
                yield _failing(f"{head}trace", infra(exc))


# ----------------------------------------------------------------------------- running a case


def run_case(binary, case, work):
    """Run one case in `work` (recreated); return its failure messages (empty means it passed)."""
    work = Path(work)
    start = case.start
    if start is not None and start.failures:
        return list(start.failures)
    resume = None
    try:
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True)
        if start is not None:
            shutil.copytree(start.data, work / "data")
            resume = start.trace
    except (OSError, shutil.Error) as exc:
        return [f"infrastructure: cannot prepare {work}: {exc}"]
    return run_scenario(binary, case.scenario, work, resume=resume, **case.flags).failures


def dedup_key(case):
    """Equal keys mean equal outcomes: same crashed disk, same checker candidates, same follow-up.
    None for a case that is not built on a valid crashed state."""
    start = case.start
    if start is None or start.failures or start.disk is None or start.trace is None:
        return None
    return (start.disk, start.trace.checker.candidates, json.dumps(case.scenario, sort_keys=True),
            json.dumps(case.flags, sort_keys=True))
