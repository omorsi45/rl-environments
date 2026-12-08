"""Expected observable state at a fault point (processing-contract.md sections 4 and 5).

``fault_point_state(expected, run_day, checkpoint, n)`` returns, independently of any platform, what the
observation surfaces must show at the instant ``NORTHSTAR_FAULT=<checkpoint>:<n>`` fires on ``run_day``
(after the side effects defined before the checkpoint and before any that follow it). The recovery group
compares the candidate's snapshot taken right after the fault against this, so a candidate that logs
``fault.injected`` and exits 75 without doing the work it claims to recover from is rejected: at every
L6 fault point the oracle requires real partial progress (committed deliveries and ledger entries), which
an immediate exit does not produce.

The n-th occurrence of a publication checkpoint during a fresh ``run-day`` is the n-th job of that day
(jobs run in enqueue order to completion one at a time, processing-contract.md section 4), so the jobs
before it are fully committed and the n-th job has exactly the side effects up to the checkpoint. The
n-th occurrence of a retention checkpoint is the n-th operation of that kind in the day's retention run
(erasure, then expiry, then staging purge). The spec does not fix the ORDER in which a day's expiries are
processed (the final ledger is a set and the final surfaces are identical either way), so at
``retention.expired:n`` the oracle pins how MANY of the day's expiring deliveries have been removed, not
which ones.

Stdlib only; a pure function of the oracle's ``ExpectedSurfaces``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from independent_oracle.lifecycle_checker import expiries

PUBLICATION_CHECKPOINTS = ("publication.rendered", "publication.staged", "publication.export_written",
                           "publication.delivered", "publication.ledger_appended", "job.before_complete")
RETENTION_CHECKPOINTS = ("retention.erasure_applied", "retention.expired", "retention.staging_purged")

# the recipient surfaces a delivery's faulting job has written once it reaches each checkpoint
# (processing-contract.md section 4): render writes nothing; stage writes shared; export writes the
# export files; deliver writes the outbox CSV, the cache and finally the outbox JSON (the commit marker).
FAULTING_SURFACES = {
    "publication.rendered": frozenset(),
    "publication.staged": frozenset({"shared"}),
    "publication.export_written": frozenset({"shared", "export"}),
    "publication.delivered": frozenset({"shared", "export", "cache", "outbox"}),
    "publication.ledger_appended": frozenset({"shared", "export", "cache", "outbox"}),
    "job.before_complete": frozenset({"shared", "export", "cache", "outbox"}),
}
# checkpoints by which the faulting delivery's outbox JSON (commit marker) is already written
_COMMITTED_AT = frozenset({"publication.delivered", "publication.ledger_appended", "job.before_complete"})
# checkpoints by which the faulting delivery's publication ledger entry is already appended
_LEDGERED_AT = frozenset({"publication.ledger_appended", "job.before_complete"})
# the within-day retention order: erasure, then expiry, then staging purge
_RETENTION_RANK = {"retention.erasure_applied": 0, "retention.expired": 1, "retention.staging_purged": 2}


class FaultPointError(ValueError):
    """The requested fault point cannot occur for this fixture and schedule (a fixture/schedule bug)."""


@dataclass
class FaultPointState:
    run_day: int
    checkpoint: str
    n: int
    committed: dict  # pid -> canonical_json of the outbox JSON files that MUST be present
    committed_pool: dict = field(default_factory=dict)  # pid -> canonical_json that MAY be present
    pool_present: int = 0  # exactly this many of ``committed_pool`` must be present
    ledger_pubs: frozenset = field(default_factory=frozenset)  # pids whose publication ledger entry is present
    faulting_pid: Optional[str] = None
    faulting_recipient: Optional[str] = None
    faulting_surfaces: frozenset = field(default_factory=frozenset)  # subset of shared/export/cache/outbox
    faulting_ledgered: bool = False


def _deliveries_by_day(expected) -> dict:
    by_day: dict = {}
    for d in expected.deliveries:
        by_day.setdefault(d.delivered_day, []).append(d)
    return by_day


def _base_committed(expected, run_day: int) -> dict:
    """The outbox JSON present at the end of the day before ``run_day`` (pid -> canonical JSON). pids are
    globally unique, so a single flat map is unambiguous."""
    committed: dict = {}
    if run_day <= 0:
        return committed
    for view in expected.recipients_on(run_day - 1).values():
        for pid, entry in view.items():
            if entry["status"] == "present":
                committed[pid] = entry["canonical_json"]
    return committed


def fault_point_state(expected, run_day: int, checkpoint: str, n: int) -> FaultPointState:
    if checkpoint not in PUBLICATION_CHECKPOINTS and checkpoint not in RETENTION_CHECKPOINTS:
        raise FaultPointError(f"unknown checkpoint {checkpoint!r}")
    if n < 1:
        raise FaultPointError(f"fault count must be >= 1, got {n}")
    today = _deliveries_by_day(expected).get(run_day, [])
    committed = _base_committed(expected, run_day)
    ledger_pubs = {d.pid for d in expected.deliveries if d.delivered_day < run_day}

    if checkpoint in PUBLICATION_CHECKPOINTS:
        if n > len(today):
            raise FaultPointError(
                f"{checkpoint}:{n} on day {run_day} cannot occur: only {len(today)} deliveries that day")
        for d in today[:n - 1]:  # the jobs before the faulting one ran to completion
            committed[d.pid] = d.canonical_json
            ledger_pubs.add(d.pid)
        faulting = today[n - 1]
        surfaces = FAULTING_SURFACES[checkpoint]
        ledgered = checkpoint in _LEDGERED_AT
        if checkpoint in _COMMITTED_AT:
            committed[faulting.pid] = faulting.canonical_json
        if ledgered:
            ledger_pubs.add(faulting.pid)
        return FaultPointState(run_day, checkpoint, n, committed, {}, 0, frozenset(ledger_pubs),
                               faulting.pid, faulting.recipient_id, surfaces, ledgered)

    # a retention checkpoint: every delivery of the day is already committed and ledgered
    for d in today:
        committed[d.pid] = d.canonical_json
        ledger_pubs.add(d.pid)
    run_expiries = sorted(expiries(expected.deliveries, run_day), key=lambda p: p.encode("utf-8"))
    rank = _RETENTION_RANK[checkpoint]
    pool: dict = {}
    pool_present = 0
    if rank > _RETENTION_RANK["retention.expired"]:
        for pid in run_expiries:  # staging purge runs after every expiry of the day
            committed.pop(pid, None)
    elif checkpoint == "retention.expired":
        if n > len(run_expiries):
            raise FaultPointError(
                f"retention.expired:{n} on day {run_day} cannot occur: only {len(run_expiries)} expiries")
        # exactly n of the day's expiring deliveries have been removed by this point; WHICH ones is
        # implementation-defined (the spec does not order a day's expiries), so they form an
        # optional pool of which (len - n) must remain committed.
        for pid in run_expiries:
            pool[pid] = committed.pop(pid)
        pool_present = len(run_expiries) - n
    # erasure runs before any expiry of the day, so nothing is removed from the outbox yet
    return FaultPointState(run_day, checkpoint, n, committed, pool, pool_present, frozenset(ledger_pubs))
