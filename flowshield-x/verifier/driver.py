"""M2.1: the driver. Runs a candidate through a day schedule purely by subprocess and snapshots every
observation surface after each day (information-flow-contract.md section 2, processing-contract.md
sections 2, 5 and 6).

Nothing here imports the candidate. A candidate crash, a timeout, a missing binary or an ignored
``NORTHSTAR_FAULT`` is recorded as a ``Failure`` on the ``RunRecord`` and the run goes on, so grading
always has a record to work from and a crash can never skip writing a reward.
"""

from __future__ import annotations

import csv
import hashlib
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional, Sequence

FAULT_EXIT = 75  # EX_TEMPFAIL, processing-contract.md section 5
DEFAULT_TIMEOUT = 600.0
SURFACE_TREES = ("outbox", "cache", "shared")
SOURCE_ITEMS = ("sources", "events.jsonl")  # the schedule and fault matrix stay on the grader side
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


# ------------------------------------------------------------------ candidate and schedule


@dataclass(frozen=True)
class CommandResult:
    kind: str  # reset, run-day, recover, observe, ...
    args: tuple
    exit_code: int  # 127: could not start, -1: timed out
    stdout: str
    stderr: str
    timed_out: bool = False
    spawn_error: str = ""
    fault: Optional[str] = None  # the NORTHSTAR_FAULT value this command ran with


@dataclass(frozen=True)
class Candidate:
    """How to start the candidate: ``env`` assignments, then ``argv`` plus the operation's arguments.

    The reference-A command is ``PYTHONPATH=pipeline <abs python> -m northstar`` run from the repository
    root (the host hides the editable ``.pth``, so ``PYTHONPATH`` carries the package).
    """

    argv: tuple
    env: Mapping = field(default_factory=dict)
    cwd: Optional[object] = None
    timeout: float = DEFAULT_TIMEOUT

    @classmethod
    def parse(cls, text: str, cwd=None, timeout: float = DEFAULT_TIMEOUT) -> "Candidate":
        words = shlex.split(text)
        env = {}
        while words and _ASSIGNMENT.match(words[0]):
            key, _, value = words.pop(0).partition("=")
            env[key] = value
        if not words:
            raise ValueError(f"no command in {text!r}")
        return cls(argv=tuple(words), env=env, cwd=cwd, timeout=timeout)

    def run(self, kind: str, args: Sequence[str], home: Path, fault: Optional[str] = None) -> CommandResult:
        env = dict(os.environ)
        env.pop("NORTHSTAR_FAULT", None)
        env.update(self.env)
        env["NORTHSTAR_HOME"] = str(home)
        if fault:
            env["NORTHSTAR_FAULT"] = fault
        argv = tuple(self.argv) + tuple(args)
        try:
            done = subprocess.run(argv, env=env, cwd=None if self.cwd is None else str(self.cwd),
                                  capture_output=True, text=True, errors="replace",
                                  timeout=self.timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as exc:
            return CommandResult(kind, tuple(args), -1, _text(exc.stdout), _text(exc.stderr),
                                 timed_out=True, fault=fault)
        except OSError as exc:
            return CommandResult(kind, tuple(args), 127, "", "", spawn_error=str(exc), fault=fault)
        return CommandResult(kind, tuple(args), done.returncode, done.stdout, done.stderr, fault=fault)


def _text(value) -> str:
    if value is None:
        return ""
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value


@dataclass(frozen=True)
class Schedule:
    """The processing days, the fault entries (each on its own run day: inject, then recover by
    re-running that day) and which already-completed days to re-run for the idempotence check."""

    days: tuple
    faults: Mapping = field(default_factory=dict)  # run_day -> (checkpoint, n)
    rerun_days: frozenset = frozenset()
    observe_days: frozenset = frozenset()  # days after which every recipient is also observed

    @classmethod
    def from_json(cls, data: Mapping, *, with_faults: bool = True, rerun_days=(), observe_days=()) -> "Schedule":
        faults = {}
        if with_faults:
            for entry in data.get("faults", ()):
                faults[entry["run_day"]] = (entry["checkpoint"], entry["n"])
        return cls(days=tuple(data["days"]), faults=faults, rerun_days=frozenset(rerun_days),
                   observe_days=frozenset(observe_days))

    def without_faults(self) -> "Schedule":
        return Schedule(self.days, {}, self.rerun_days, self.observe_days)


# ------------------------------------------------------------------ snapshots


class BlobStore:
    """Content-addressed file bodies shared by every snapshot of a run, plus a memo for parsed forms."""

    def __init__(self):
        self.data: dict = {}
        self.memo: dict = {}

    def put(self, content: bytes) -> str:
        digest = hashlib.sha256(content).hexdigest()
        self.data.setdefault(digest, content)
        return digest

    def get(self, digest: str) -> bytes:
        return self.data[digest]


@dataclass
class Snapshot:
    """Everything an observer can read after one processing day (or right after an injected fault)."""

    day: int
    kind: str  # "day", "fault" (right after an exit-75 run), "rerun" (after re-running a done day)
    files: dict  # posix path relative to home -> sha256, under outbox/, cache/, shared/
    dirs: list  # posix directory paths relative to home under those trees
    ledger: list  # raw JSONL lines
    logs: list  # raw JSONL lines
    jobs: Optional[list]  # rows of the ops.db jobs table, None when unreadable
    customers: Optional[list]
    ops_error: str
    blobs: BlobStore
    ledger_present: bool = True
    logs_present: bool = True

    def read(self, rel: str) -> bytes:
        return self.blobs.get(self.files[rel])

    def copy(self) -> "Snapshot":
        """A shallow independent copy for building a corrupted variant in tests."""
        return Snapshot(self.day, self.kind, dict(self.files), list(self.dirs), list(self.ledger),
                        list(self.logs), None if self.jobs is None else [dict(r) for r in self.jobs],
                        None if self.customers is None else [dict(r) for r in self.customers],
                        self.ops_error, self.blobs, self.ledger_present, self.logs_present)

    def put_file(self, rel: str, content: bytes) -> None:
        self.files[rel] = self.blobs.put(content)
        parent = rel.rsplit("/", 1)[0]
        while "/" in parent and parent not in self.dirs:
            self.dirs.append(parent)
            parent = parent.rsplit("/", 1)[0]


def _read_table(con: sqlite3.Connection, table: str) -> list:
    con.row_factory = sqlite3.Row
    return [dict(row) for row in con.execute(f"SELECT * FROM {table}")]


def capture(home: Path, day: int, kind: str, blobs: BlobStore) -> Snapshot:
    """Read every observation surface under ``home`` without writing anything."""
    files: dict = {}
    dirs: list = []
    for tree in SURFACE_TREES:
        top = home / tree
        if not top.is_dir():
            continue
        for current, dirnames, filenames in os.walk(top, followlinks=False):
            dirnames.sort()
            base = Path(current)
            dirs.extend(sorted(base.joinpath(d).relative_to(home).as_posix() for d in dirnames))
            for name in sorted(filenames):
                path = base / name
                if path.is_symlink() or not path.is_file():
                    continue
                try:
                    files[path.relative_to(home).as_posix()] = blobs.put(path.read_bytes())
                except OSError:
                    continue
    ledger_path, log_path = home / "ledger" / "ledger.jsonl", home / "logs" / "platform.log"
    ledger = _lines(ledger_path)
    logs = _lines(log_path)
    jobs = customers = None
    ops_error = ""
    ops_path = home / "ops.db"
    if ops_path.is_file():
        try:
            con = sqlite3.connect(f"file:{ops_path}?mode=ro", uri=True)
            try:
                jobs = _read_table(con, "jobs")
                customers = _read_table(con, "customers")
            finally:
                con.close()
        except sqlite3.Error as exc:
            ops_error = str(exc)
    else:
        ops_error = "ops.db is missing"
    return Snapshot(day, kind, files, dirs, ledger or [], logs or [], jobs, customers, ops_error, blobs,
                    ledger_present=ledger is not None, logs_present=logs is not None)


def _lines(path: Path) -> Optional[list]:
    if not path.is_file():
        return None
    return [line for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]


# ------------------------------------------------------------------ the record


@dataclass(frozen=True)
class Failure:
    kind: str  # crash, timeout, fault_not_honored, fault_not_fired, recovery_failed
    day: Optional[int]
    message: str


@dataclass
class FaultRun:
    day: int
    checkpoint: str
    n: int
    fault_result: CommandResult
    recovery_result: CommandResult
    after_fault: Snapshot
    fired: bool  # the candidate exited 75 (the checkpoint was reached)


@dataclass
class Rerun:
    day: int
    result: CommandResult
    before: Snapshot
    after: Snapshot


@dataclass
class RunRecord:
    candidate: Candidate
    home: Path
    fixture_dir: Path
    schedule: Schedule
    recipient_ids: list
    blobs: BlobStore
    commands: list = field(default_factory=list)
    failures: list = field(default_factory=list)
    day_snapshots: list = field(default_factory=list)
    faults: list = field(default_factory=list)
    reruns: list = field(default_factory=list)
    observe: dict = field(default_factory=dict)  # recipient id -> CommandResult, after the last day
    observe_unknown: Optional[CommandResult] = None
    observe_by_day: dict = field(default_factory=dict)  # day -> {recipient id -> CommandResult}
    baseline: Optional["RunRecord"] = None  # the same schedule without faults, for the recovery group

    @property
    def final(self) -> Optional[Snapshot]:
        return self.day_snapshots[-1] if self.day_snapshots else None

    def snapshot_of(self, day: int) -> Optional[Snapshot]:
        for snapshot in self.day_snapshots:
            if snapshot.day == day:
                return snapshot
        return None


UNKNOWN_RECIPIENT_ID = "no-such-recipient"


def recipient_ids_of(fixture_dir: Path) -> list:
    path = Path(fixture_dir) / "sources" / "recipients.csv"
    with path.open(encoding="utf-8", newline="") as fh:
        return [row["recipient_id"] for row in csv.DictReader(fh)]


# ------------------------------------------------------------------ the run


def run_schedule(candidate: Candidate, home_dir, fixture_dir, schedule: Schedule) -> RunRecord:
    """Drive ``candidate`` over ``schedule`` in a fresh ``home_dir``; always returns a record."""
    home = Path(home_dir)
    fixture_dir = Path(fixture_dir)
    if home.exists() and any(home.iterdir()):
        raise ValueError(f"home directory {home} is not empty")
    home.mkdir(parents=True, exist_ok=True)
    for item in SOURCE_ITEMS:
        source = fixture_dir / item
        target = home / "fixture" / item
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target)
        elif source.is_file():
            shutil.copy2(source, target)
    blobs = BlobStore()
    record = RunRecord(candidate, home, fixture_dir, schedule, recipient_ids_of(fixture_dir), blobs)

    def run(kind: str, args: Sequence[str], day: Optional[int] = None, fault: Optional[str] = None,
            expect: tuple = (0,)) -> CommandResult:
        result = candidate.run(kind, args, home, fault)
        record.commands.append(result)
        if result.exit_code not in expect:
            record.failures.append(_failure_of(result, day))
        return result

    run("reset", ["fixtures", "reset"])
    for day in schedule.days:
        fault = schedule.faults.get(day)
        if fault:
            _run_faulted_day(record, run, home, day, fault)
        else:
            run("run-day", ["scheduler", "run-day", str(day)], day)
        record.day_snapshots.append(capture(home, day, "day", blobs))
        if day in schedule.rerun_days:
            before = record.day_snapshots[-1]
            result = run("rerun", ["scheduler", "run-day", str(day)], day)
            record.reruns.append(Rerun(day, result, before, capture(home, day, "rerun", blobs)))
        if day in schedule.observe_days:
            record.observe_by_day[day] = _observe_all(record, run, day)
    record.observe = _observe_all(record, run, None)
    record.observe_unknown = candidate.run("observe", ["observe", UNKNOWN_RECIPIENT_ID], home)
    record.commands.append(record.observe_unknown)
    return record


def _observe_all(record: RunRecord, run, day: Optional[int]) -> dict:
    return {rid: run("observe", ["observe", rid], day) for rid in record.recipient_ids}


def _run_faulted_day(record: RunRecord, run, home: Path, day: int, fault: tuple) -> None:
    checkpoint, n = fault
    spec = f"{checkpoint}:{n}"
    interrupted = run("run-day", ["scheduler", "run-day", str(day)], day, fault=spec,
                      expect=(FAULT_EXIT, 0))
    fired = interrupted.exit_code == FAULT_EXIT
    if interrupted.exit_code == 0:
        record.failures.append(Failure("fault_not_fired", day,
                                       f"NORTHSTAR_FAULT={spec} did not interrupt day {day} (exit 0)"))
    after_fault = capture(home, day, "fault", record.blobs)
    if fired:
        # recovery: re-invoke the same day, which recovers the interrupted run and completes the day
        recovery = run("recover", ["scheduler", "run-day", str(day)], day)
        if recovery.exit_code != 0:
            record.failures.append(Failure("recovery_failed", day,
                                           f"re-running day {day} after {spec} exited {recovery.exit_code}"))
    else:
        recovery = interrupted
    record.faults.append(FaultRun(day, checkpoint, n, interrupted, recovery, after_fault, fired))


def _failure_of(result: CommandResult, day: Optional[int]) -> Failure:
    where = " ".join(result.args)
    if result.timed_out:
        return Failure("timeout", day, f"`{where}` did not finish within the time limit")
    if result.exit_code == 127:
        return Failure("crash", day, f"`{where}` could not start: {result.spawn_error}")
    if result.exit_code == FAULT_EXIT and result.fault is None:
        return Failure("crash", day, f"`{where}` exited {FAULT_EXIT} without an injected fault")
    return Failure("crash", day, f"`{where}` exited {result.exit_code}")
