"""The daily cycle (processing-contract.md sections 2-3): events, scheduled generation, the job queue,
retention. ``run_day`` also recovers an interrupted run (section 5).

The decision whether a series needs a revision is taken here, inside the scheduler, by comparing the
rows a revision would publish with the rows of the series' latest delivery (publication-contract.md
section 5.1): a series that does not change leaves no job, no log line and no ledger entry.
"""

from __future__ import annotations

from typing import Optional

from northstar import build, retention, worker
from northstar.config import Layout
from northstar.opsdb import History, Record
from northstar.runtime import Runtime
from northstar.transforms import Window


class SchedulerError(RuntimeError):
    """The requested day cannot be run."""


# ------------------------------------------------------------------ day bookkeeping


def _day_row(rt: Runtime, day: int) -> Optional[tuple]:
    return rt.ops.execute("SELECT gen_done, completed FROM days WHERE day = ?", (day,)).fetchone()


def last_completed_day(rt: Runtime) -> Optional[int]:
    row = rt.ops.execute("SELECT max(day) FROM days WHERE completed = 1").fetchone()
    return row[0]


def incomplete_day(rt: Runtime) -> Optional[int]:
    row = rt.ops.execute("SELECT min(day) FROM days WHERE completed = 0").fetchone()
    return row[0]


# ------------------------------------------------------------------ generation


def generate(rt: Runtime) -> None:
    """Step 2 of the cycle: enqueue the jobs of the series due today, in the contract's order."""
    day = rt.day
    history = History(rt.ops)
    all_specs = build.specs(rt.recipients)
    delivered = history.keys()
    candidates = []
    for spec in all_specs:
        rank = build.CADENCE_RANK[spec.cadence]
        rid = spec.recipient_id.encode("utf-8")
        first = build.first_generation_index(spec.cadence, day)
        if first is not None:
            candidates.append((rank, first, rid, spec, "publish"))
        if spec.cadence == "audit":  # audit_evidence is never revised
            continue
        for key in delivered:
            if key[:2] == (spec.recipient_id, spec.report_type) and \
                    build.cadence_of_window(key[2]) == spec.cadence:
                candidates.append((rank, Window.parse(key[2]).index, rid, spec, "revise"))
    candidates.sort(key=lambda c: c[:3])

    seq = 0
    for rank, index, _rid, spec, job_type in candidates:
        window = build.window_of(spec.cadence, index)
        key = build.series_key(spec, window.id)
        revision = len(history.series(key)) + 1
        if spec.report_type == "audit_evidence":
            built = None
        else:
            built = build.build_report(rt, history, spec, window, day)
            if job_type == "revise" and built.rows == history.latest(key).rows:
                continue  # nothing observable: no job, no log line, no ledger entry
        job_id = f"{day}.{seq}"
        seq += 1
        rt.ops.execute(
            "INSERT INTO jobs (job_id, job_type, recipient_id, report_type, window_id, revision, "
            "generation_day, status, enqueued_day, attempt) VALUES (?,?,?,?,?,?,?,'pending',?,0)",
            (job_id, job_type, spec.recipient_id, spec.report_type, window.id, revision, day, day))
        rt.log.emit("job.enqueued", job_id=job_id)
        if built is not None:
            history.add(key, Record(revision, built.rows, frozenset(built.suppressed)))
        else:
            history.add(key, Record(revision, None, frozenset()))
    rt.ops.execute("UPDATE days SET gen_done = 1 WHERE day = ?", (day,))
    rt.commit()


# ------------------------------------------------------------------ the cycle


def _execute_day(rt: Runtime, resumed: bool) -> None:
    rt.materialize()
    rt.sync_customers()
    if resumed:
        rt.ops.execute("UPDATE jobs SET status = 'pending' WHERE status = 'running'")
        rt.commit()
    if not _day_row(rt, rt.day)[0]:
        generate(rt)
    worker.process_queue(rt)
    retention.run(rt)
    rt.log.emit("day.completed")
    rt.ops.execute("UPDATE days SET completed = 1 WHERE day = ?", (rt.day,))
    rt.commit()


def _resume(rt: Runtime, day: int) -> None:
    rt.set_day(day)
    rt.log.emit("recovery.reconciled", level="warn")
    _execute_day(rt, resumed=True)


def _run_day(rt: Runtime, day: int) -> None:
    pending = incomplete_day(rt)
    if pending is not None and pending != day:
        _resume(rt, pending)
    row = _day_row(rt, day)
    if row is not None and row[1]:
        return  # a day already complete is a no-op
    last = last_completed_day(rt)
    if row is None and last is not None and day <= last:
        raise SchedulerError(f"day {day} is not after the last completed day {last}")
    if row is None:
        rt.ops.execute("INSERT INTO days (day) VALUES (?)", (day,))
        rt.commit()
        rt.set_day(day)
        rt.log.emit("day.started")
        _execute_day(rt, resumed=False)
    else:
        _resume(rt, day)


def run_day(day: int, lay: Optional[Layout] = None) -> None:
    """``northstar scheduler run-day <D>``."""
    if not isinstance(day, int) or isinstance(day, bool) or day < 0:
        raise SchedulerError(f"bad day {day!r}")
    rt = Runtime(lay)
    try:
        _run_day(rt, day)
    finally:
        rt.close()


def replay(to_day: int, lay: Optional[Layout] = None) -> None:
    """``northstar events replay --to <D>``: run each day's cycle in order up to ``D``, starting after
    the last completed day (day 0 on a fresh state)."""
    rt = Runtime(lay)
    try:
        pending = incomplete_day(rt)
        last = last_completed_day(rt)
    finally:
        rt.close()
    start = 0 if last is None else last + 1
    if pending is not None:
        start = min(start, pending)
    for day in range(start, to_day + 1):
        run_day(day, lay)


def recover(lay: Optional[Layout] = None) -> bool:
    """``northstar scheduler recover``: finish an interrupted day without starting a new one. Returns
    True when there was an interruption to recover."""
    rt = Runtime(lay)
    try:
        pending = incomplete_day(rt)
        if pending is None:
            return False
        _resume(rt, pending)
        return True
    finally:
        rt.close()
