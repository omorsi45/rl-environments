"""Case families of the behavioral suite.

A `Case` is `(case_id, scenario, flags)` plus an optional `start`: a crashed state produced once
and shared by every follow-up case built on it (the efficiency rule of design 02-P2 section 5).
`scenario` is a list of process specs as in independent_oracle.scenario_runner; with a `start`
it holds only the follow-up processes and runs on a copy of `start.data` with `start.trace`
resumed. `flags` are the keyword options of `run_scenario`.

Families (the case id prefix before the first `:`):
- `fixed`: about 20 hand-written business scenarios, every quiescent point and every commit's
  write bound checked.
- `single`: exhaustive single crashes. For each template T1..T5, each op position i, each crash
  point K in 0..n (n = write count of that op, traced on the exact process), torn or not, in
  two styles (`same`: the crash is op i of the process that also ran ops 0..i-1; `fresh`: a clean
  process ran ops 0..i-1, then a new process crashes at its op 0), then two follow-ups
  (`direct`: write process then observation; `recover-first`: a clean `recover` first).
"""

import json
import shutil
from pathlib import Path
from typing import NamedTuple, Optional

from independent_oracle.scenario_runner import TraceError, inspect_disk, run_scenario, trace_writes

from .templates import TEMPLATES

KEYS = (0, 1, 2)
FRESH_ID = 900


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


# ----------------------------------------------------------------------------- single crashes


def _follow_ups(ops, i):
    """The two follow-up scenarios after a crash at op i of a template."""
    line = ops[i].split(" ")
    crashed_commit = line[0] == "commit"
    write = [f"commit {FRESH_ID} 1=9"]
    if crashed_commit:
        write.append(f"commit {line[1]} 0=5")  # the crashed op's id again: committed or duplicate
    write.append("snapshot")
    commits = sum(1 for text in ops if text.startswith("commit"))
    top = commits + 2 + 1  # the length can grow by at most the template's commits plus two
    observe = (["audit"] + [f"read {k}" for k in KEYS]
               + [f"readat {s} {k}" for s in range(top + 1) for k in KEYS])
    direct = [clean(*write), clean(*observe)]
    recover_first = [{"recover": {"k": None, "torn": False}}] + direct
    return {"direct": direct, "recover-first": recover_first}


def _compatible(head, only):
    """Could some case id starting with `head` also start with `only`?"""
    return head.startswith(only) or only.startswith(head)


def _failing(case_id, message):
    return Case(case_id, [], {}, Start(Path("."), None, None, [message]))


def single_crash_cases(binary, work, only=""):
    """Yield the single-crash cases (design section 5 case 2), crashed states built lazily.

    The crashed states live under `work` until the caller removes it. `only` keeps the cases whose
    id starts with it.
    """
    binary = Path(binary)
    work = Path(work)
    counter = 0
    for name, ops in TEMPLATES.items():
        for i, op_line in enumerate(ops):
            head = f"single:{name}:op{i}:"
            if not _compatible(head, only):
                continue
            follow_ups = _follow_ups(ops, i)
            for style in ("same", "fresh"):
                prefix_dir = work / f"prefix-{name}-{i}-{style}"
                try:
                    if style == "same":
                        prefix_trace = None
                        scenario_ops, base_ops = ops[:i + 1], ops[:0]
                        trace_dir = prefix_dir
                        prefix_dir.mkdir(parents=True, exist_ok=True)
                        (prefix_dir / "data").mkdir(exist_ok=True)
                        crash_at, trace_ops = i, ops[:i + 1]
                    else:
                        prefix = [clean(*ops[:i])] if i > 0 else []
                        prefix_trace = run_scenario(binary, prefix, prefix_dir)
                        if prefix_trace.failures:
                            yield _failing(f"{head}{style}:prefix", prefix_trace.failures[0])
                            continue
                        scenario_ops = [op_line]
                        crash_at, trace_ops = 0, [op_line]
                    n = trace_writes(binary, prefix_dir / "data", trace_ops, crash_at)
                except (OSError, TraceError) as exc:
                    yield _failing(f"{head}{style}:trace", f"infrastructure: {exc}")
                    continue
                try:
                    for k in range(n + 1):
                        for torn in (False, True):
                            ids = {v: f"{head}k{k}:{'torn' if torn else 'plain'}:{style}:{v}"
                                   for v in follow_ups}
                            if not any(cid.startswith(only) for cid in ids.values()):
                                continue
                            counter += 1
                            crash = {"op": crash_at, "k": k, "torn": torn}
                            start = _crashed_state(binary, work / "crashed" / str(counter), prefix_dir,
                                                   prefix_trace, {"ops": scenario_ops, "crash": crash})
                            for variant, scenario in follow_ups.items():
                                if ids[variant].startswith(only):
                                    yield Case(ids[variant], scenario, {}, start)
                finally:
                    shutil.rmtree(prefix_dir, ignore_errors=True)


def _crashed_state(binary, root, prefix_dir, prefix_trace, process):
    """Produce one crashed state in `root`: the prefix state (if any) plus the crashing process."""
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
        return Start(root / "data", trace, None, [f"infrastructure: {exc}"])
    return Start(root / "data", trace, disk, [])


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
    return (start.disk, start.trace.checker.candidates, json.dumps(case.scenario, sort_keys=True))
