"""Group 7, recovery and idempotence (processing-contract.md sections 4 and 5).

* Re-running a completed day changes nothing observable.
* Every injected fault actually interrupts the run (exit 75), and re-running the day recovers it.
* Right after a fault the delivery ordering guarantees hold (outbox CSV before its JSON; a publication
  ledger entry only for an observable delivery); no partial file remains once the day is recovered.
* The world run with faults and recovery equals the uninterrupted world on every surface, under the
  recovery projection of information-flow-contract.md section 7, on every day; and equals the oracle.
* A candidate crash or timeout is a finding (it never silently skips grading).
"""

from __future__ import annotations

import json
from collections import Counter

from independent_oracle.fault_oracle import FaultPointError, fault_point_state
from independent_oracle.lifecycle_checker import JOB_D_COLUMNS, ledger_key, project_jobs_for_recovery
from independent_oracle.publication_oracle import d_customers, d_logs, d_logs_observed, log_view

from verifier.driver import Snapshot
from verifier.findings import Collector, GroupResult
from verifier.groups.common import timeline_of
from verifier.surfaces import INDEX_NAME, read_observed

NAME = "recovery_idempotence"
RETENTION_DAYS = 28


# ------------------------------------------------------------------ projections


def _files_view(snapshot: Snapshot) -> dict:
    view = {}
    for rel, digest in snapshot.files.items():
        if rel.endswith("/" + INDEX_NAME):
            view[rel] = ("index", tuple(sorted(snapshot.read(rel).decode("utf-8", "replace").splitlines())))
        else:
            view[rel] = digest
    return view


def _ledger_view(lines: list) -> Counter:
    return Counter(json.dumps(json.loads(l), sort_keys=True) if _is_json(l) else l for l in lines)


def _is_json(line: str) -> bool:
    try:
        json.loads(line)
    except ValueError:
        return False
    return True


def _jobs_view(jobs) -> frozenset:
    if jobs is None:
        return frozenset({("<unreadable>",)})
    return project_jobs_for_recovery({k: row.get(k) for k in JOB_D_COLUMNS} for row in jobs)


def _logs_view(obs) -> Counter:
    return d_logs(obs.logs)


def _describe(mismatch: set, limit: int = 3) -> str:
    names = sorted(str(m) for m in mismatch)
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


# ------------------------------------------------------------------ the checks


def _check_reruns(c: Collector, record) -> None:
    for rerun in record.reruns:
        c.count("reruns")
        if rerun.result.exit_code != 0:
            c.add("recovery.rerun_failed", f"re-running the completed day {rerun.day} exited "
                                           f"{rerun.result.exit_code}", f"day {rerun.day}")
        before, after = rerun.before, rerun.after
        changed = []
        if _files_view(before) != _files_view(after):
            changed.append("files")
        if before.ledger != after.ledger:
            changed.append("ledger")
        if before.logs != after.logs:
            changed.append("logs")
        if before.jobs != after.jobs:
            changed.append("jobs")
        if before.customers != after.customers:
            changed.append("customers")
        if changed:
            c.add("recovery.rerun_changed", f"re-running the completed day {rerun.day} changed the "
                                            f"{', '.join(changed)} (a completed day must be a no-op)",
                  f"day {rerun.day}")


def _check_faults(c: Collector, timeline, record, observed) -> None:
    fired = 0
    for fault in record.faults:
        c.count("faults")
        spec = f"{fault.checkpoint}:{fault.n}"
        where = f"day {fault.day} {spec}"
        if not fault.fired:
            c.add("recovery.fault_not_honored", f"NORTHSTAR_FAULT={spec} on day {fault.day} did not "
                                                f"interrupt the run with exit 75 (the checkpoint was not honored)",
                  where)
            continue
        fired += 1
        if fault.recovery_result.exit_code != 0:
            c.add("recovery.recovery_failed", f"re-running day {fault.day} after {spec} exited "
                                              f"{fault.recovery_result.exit_code}", where)
        _check_ordering(c, record, fault, where)
        snapshot, obs = timeline.by_day(fault.day)
        if obs is not None:
            for rid, surfaces in obs.recipients.items():
                for _surface, rel in surfaces.unexpected:
                    c.add("recovery.partial_files", f"{rid} still holds {rel!r} after day {fault.day} was "
                                                    f"recovered from {spec} (no partial or temporary file may "
                                                    f"remain)", where)
    injected = sum(1 for line in observed.logs if line.get("event") == "fault.injected")
    if injected != fired:
        c.add("recovery.fault_log", f"the log records {injected} fault.injected events for {fired} injected "
                                    f"faults (one each)", "logs")


def _faulting_present_surfaces(surfaces, pid: str) -> set:
    """Which of the four delivery surfaces hold the faulting pid in a snapshot."""
    present = set()
    if pid in surfaces.shared_json and pid in surfaces.shared_csv:
        present.add("shared")
    if pid in surfaces.export_json and pid in surfaces.export_csv:
        present.add("export")
    if pid in surfaces.cache_json:
        present.add("cache")
    if pid in surfaces.outbox_json and pid in surfaces.outbox_csv:
        present.add("outbox")
    return present


def _check_fault_partial(c: Collector, expected, record) -> None:
    """Right after a fault fires (before recovery), the observable state must equal the oracle's expected
    partial state at that fault point (processing-contract.md sections 4 and 5): the jobs before the
    faulting one are committed and ledgered, the faulting job wrote exactly the surfaces its checkpoint
    reached, and retention removed exactly the files of the operations done so far. A candidate that
    logs ``fault.injected`` and exits 75 without doing the work produces none of this and fails here."""
    for fault in record.faults:
        if not fault.fired:
            continue  # a fault that never fired is already a finding in _check_faults
        where = f"day {fault.day} {fault.checkpoint}:{fault.n}"
        try:
            state = fault_point_state(expected, fault.day, fault.checkpoint, fault.n)
        except FaultPointError as exc:
            c.add("recovery.fault_point_unrealizable",
                  f"{where}: the fault point is not realizable for this fixture ({exc})", where)
            continue
        c.count("fault_points")
        obs = read_observed(fault.after_fault, record.recipient_ids)
        present = {}
        for surfaces in obs.recipients.values():
            for pid, file in surfaces.outbox_json.items():
                present[pid] = file.canonical
        must, pool = state.committed, state.committed_pool
        for pid in sorted(set(must) - set(present)):
            c.add("recovery.fault_progress", f"after {where}: the oracle requires {pid} to be committed to "
                                             f"the outbox by the fault point, but it is absent (no partial "
                                             f"progress was made)", pid)
        for pid in sorted(set(present) - set(must) - set(pool)):
            c.add("recovery.fault_progress", f"after {where}: {pid} is committed to the outbox but the fault "
                                             f"point does not reach its delivery yet", pid)
        for pid in sorted((set(must) | set(pool)) & set(present)):
            want = must.get(pid, pool.get(pid))
            if present[pid] != want:
                c.add("recovery.fault_progress", f"after {where}: the committed body of {pid} differs from "
                                                 f"the oracle at the fault point", pid)
        if pool:
            remaining = len(set(pool) & set(present))
            if remaining != state.pool_present:
                c.add("recovery.fault_progress", f"after {where}: {remaining} of the day's {len(pool)} "
                                                 f"expiring deliveries are still committed, expected "
                                                 f"{state.pool_present} (exactly {fault.n} removed by this "
                                                 f"point)", "expiry")
        got_pubs = {e.get("pid") for e in obs.ledger if e.get("kind") == "publication"}
        for pid in sorted(state.ledger_pubs - got_pubs):
            c.add("recovery.fault_ledger", f"after {where}: the publication ledger entry for {pid} is "
                                           f"required by the fault point but missing", pid)
        for pid in sorted(got_pubs - state.ledger_pubs):
            c.add("recovery.fault_ledger", f"after {where}: the ledger holds a publication entry for {pid} "
                                           f"that the fault point does not reach yet", pid)
        if state.faulting_pid is not None:
            surfaces = obs.recipients.get(state.faulting_recipient)
            present = _faulting_present_surfaces(surfaces, state.faulting_pid) if surfaces else set()
            for surface in sorted(state.faulting_surfaces - present):
                c.add("recovery.fault_progress", f"after {where}: the faulting delivery {state.faulting_pid} "
                                                 f"should have written its {surface} artifacts by "
                                                 f"{fault.checkpoint} but they are absent", state.faulting_pid)
            for surface in sorted(present - state.faulting_surfaces):
                c.add("recovery.fault_progress", f"after {where}: the faulting delivery {state.faulting_pid} "
                                                 f"wrote its {surface} artifacts before {fault.checkpoint} "
                                                 f"reached them", state.faulting_pid)


def _check_ordering(c: Collector, record, fault, where: str) -> None:
    obs = read_observed(fault.after_fault, record.recipient_ids)
    published = {e.get("pid") for e in obs.ledger if e.get("kind") == "publication"}
    for rid, surfaces in obs.recipients.items():
        for pid in sorted(set(surfaces.outbox_json) - set(surfaces.outbox_csv)):
            c.add("recovery.ordering", f"after {where}: {pid} has its outbox JSON (the commit marker) but not "
                                       f"its CSV; the CSV must be written first", pid)
        for pid in sorted(published):
            if pid.split(".")[0] != rid or pid in surfaces.outbox_json:
                continue
            delivered_day = _delivered_day(obs, pid)
            if delivered_day is not None and delivered_day <= fault.day - RETENTION_DAYS:
                continue  # legitimately expired
            c.add("recovery.ordering", f"after {where}: the ledger records {pid} but the delivery is not "
                                       f"observable in the outbox", pid)


def _delivered_day(obs, pid: str):
    for entry in obs.ledger:
        if entry.get("kind") == "publication" and entry.get("pid") == pid:
            return entry.get("delivered_day")
    return None


def _check_duplicates(c: Collector, obs, where: str) -> None:
    keys = Counter()
    for entry in obs.ledger:
        keys[ledger_key(entry)] += 1 if entry.get("kind") in ("publication", "lifecycle") else 0
    for key, n in keys.items():
        if n > 1:
            c.add("recovery.duplicate_ledger", f"{where}: the ledger holds {n} entries for {key[1:]}; "
                                               f"each must exist exactly once", where)


def _compare_worlds(c: Collector, timeline, record) -> None:
    base = record.baseline
    reported: set = set()
    for snapshot, obs in timeline.snapshots:
        other = base.snapshot_of(snapshot.day)
        if other is None:
            continue
        c.count("baseline_days")
        other_obs = read_observed(other, base.recipient_ids)
        views = (
            ("files", _files_view(snapshot), _files_view(other)),
            ("ledger", _ledger_view(snapshot.ledger), _ledger_view(other.ledger)),
            ("jobs", _jobs_view(obs.jobs), _jobs_view(other_obs.jobs)),
            ("logs", _logs_view(obs), _logs_view(other_obs)),
            ("customers", _customers_view(obs), _customers_view(other_obs)),
        )
        for surface, mine, theirs in views:
            if mine != theirs and surface not in reported:
                reported.add(surface)
                c.add("recovery.diverged",
                      f"after recovery the {surface} differ from the uninterrupted run on day {snapshot.day}: "
                      f"{_diff_summary(mine, theirs)}", f"day {snapshot.day} {surface}")
        for rid, result in obs.observe.items():
            twin = other_obs.observe.get(rid)
            if twin is not None and twin.stdout != result.stdout and "observe" not in reported:
                reported.add("observe")
                c.add("recovery.diverged", f"observe {rid} on day {snapshot.day} differs from the "
                                           f"uninterrupted run", f"day {snapshot.day} observe")


def _customers_view(obs):
    if obs.customers is None:
        return None
    try:
        return d_customers(obs.customers)
    except (KeyError, TypeError):
        return "<unreadable>"


def _diff_summary(mine, theirs) -> str:
    if isinstance(mine, dict) and isinstance(theirs, dict):
        keys = {k for k in set(mine) | set(theirs) if mine.get(k) != theirs.get(k)}
        return f"{len(keys)} entries differ ({_describe(keys)})"
    if isinstance(mine, (Counter, frozenset, set)) and isinstance(theirs, (Counter, frozenset, set)):
        if isinstance(mine, Counter):
            extra, lost = set((mine - theirs).keys()), set((theirs - mine).keys())
        else:
            extra, lost = set(mine - theirs), set(theirs - mine)
        return f"{len(extra)} unexpected, {len(lost)} missing"
    return "values differ"


def _check_oracle(c: Collector, timeline, expected, observed) -> None:
    for rid, surfaces in observed.recipients.items():
        view = expected.recipients.get(rid, {})
        live = {pid: e for pid, e in view.items() if e["status"] == "present"}
        for pid in sorted(set(live) - set(surfaces.outbox_json)):
            c.add("recovery.diverged", f"{pid} is missing after recovery", pid)
        for pid, file in surfaces.outbox_json.items():
            entry = live.get(pid)
            if entry is None:
                continue
            body = file.body or {}
            if (file.canonical != entry["canonical_json"] or body.get("delivered_day") != entry["delivered_day"]
                    or body.get("policy_version") != entry["policy_version"]):
                c.add("recovery.diverged", f"{pid} differs from the oracle's history after recovery", pid)
    want = set(expected.ledger)
    got = Counter(ledger_key(e) for e in observed.ledger if e.get("kind") in ("publication", "lifecycle"))
    if set(got) != want:
        c.add("recovery.diverged", f"the ledger differs from the oracle's: {len(set(got) - want)} unexpected, "
                                   f"{len(want - set(got))} missing entries", "ledger")
    if _jobs_view(observed.jobs) != project_jobs_for_recovery(expected.jobs):
        c.add("recovery.diverged", "the jobs table differs from the oracle's after recovery", "jobs")
    if d_logs_observed(observed.logs) != log_view(expected.logs):
        c.add("recovery.diverged", "the logs differ from the oracle's expectation after the recovery "
                                   "projection", "logs")
    if observed.customers is not None and _customers_view(observed) != d_customers(expected.customers.values()):
        c.add("recovery.diverged", "the customer directory differs from the oracle's after recovery", "customers")


def check(expected, observed, snapshots) -> GroupResult:
    record = snapshots
    timeline = timeline_of(expected, observed, record)
    c = Collector(NAME)
    for failure in record.failures:
        if failure.kind in ("crash", "timeout"):
            c.add(f"recovery.{failure.kind}", failure.message, f"day {failure.day}")
    _check_reruns(c, record)
    _check_faults(c, timeline, record, observed)
    _check_fault_partial(c, expected, record)
    _check_duplicates(c, observed, "the final ledger")
    if record.baseline is not None:
        _compare_worlds(c, timeline, record)
    _check_oracle(c, timeline, expected, observed)
    return c.done()
