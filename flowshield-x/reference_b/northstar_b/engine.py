"""The daily cycle, the delivery worker, retention and recovery (processing-contract.md, data-lifecycle.md).

One ``Platform`` serves one ``northstar_b`` command. Every state change is written (state file, delivery
journal, ``ops.db``, ledger, log, delivery files) before the fault checkpoint that follows it, so a run
that exits 75 at a checkpoint is resumed by running its day again.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from northstar_b import faults, loader, outputs, planner, publish
from northstar_b.core import Core
from northstar_b.layout import Home
from northstar_b.opsdb import OpsDb
from northstar_b.reports import Builder, LifecycleLog, make_record, specs_for
from northstar_b.state import State
from northstar_b.windows import Window


class SchedulerError(Exception):
    """A bad day or a scheduler precondition that does not hold."""


def _bytes(text: str) -> bytes:
    return text.encode("utf-8")


# ------------------------------------------------------------------ fixtures reset


def reset(home: Home | None = None) -> None:
    """``fixtures reset``: rebuild ``$NORTHSTAR_HOME`` from ``fixture/`` (which is only read)."""
    home = home or Home()
    loader.check_present(home.fixture_dir)  # nothing is destroyed when there is no fixture
    fixture = loader.load_fixture(home.fixture_dir)
    home.root.mkdir(parents=True, exist_ok=True)
    for tree in (home.outbox, home.cache, home.shared, home.log_path.parent, home.ledger_path.parent,
                 home.state_dir, home.workspace):
        shutil.rmtree(tree, ignore_errors=True)
    OpsDb.remove(home.ops_path)
    for recipient in fixture["recipients"]:
        for directory in home.recipient_dirs(recipient["recipient_id"]):
            directory.mkdir(parents=True, exist_ok=True)
    home.log_path.parent.mkdir(parents=True, exist_ok=True)
    home.ledger_path.parent.mkdir(parents=True, exist_ok=True)
    home.log_path.write_bytes(b"")
    home.ledger_path.write_bytes(b"")
    ops = OpsDb(home.ops_path)
    try:
        ops.create()
        ops.seed_customers(fixture["customers"])
    finally:
        ops.close()


# ------------------------------------------------------------------ the platform


class Platform:
    def __init__(self, home: Home | None = None, fault_spec=None):
        self.home = home or Home()
        if not self.home.ops_path.is_file():
            raise SchedulerError("no state: run `fixtures reset` first")
        self.fixture = loader.load_fixture(self.home.fixture_dir)
        self.recipients = sorted(self.fixture["recipients"], key=lambda r: _bytes(r["recipient_id"]))
        self.specs = specs_for(self.recipients)
        self.state = State(self.home.state_dir)
        self.ops = OpsDb(self.home.ops_path)
        self.ledger = outputs.Ledger(self.home.ledger_path)
        self.log = outputs.Logger(self.home.log_path)
        self.faults = faults.Faults(fault_spec) if fault_spec is not None else faults.Faults.from_env()
        self.core = None
        self.day = None

    def close(self) -> None:
        self.ops.close()

    # ------------------------------------------------------------------ entry points

    def run_day(self, day: int) -> None:
        """``scheduler run-day D``: recover an interrupted day, then run day ``D`` (a no-op when ``D`` is
        already complete)."""
        if not isinstance(day, int) or isinstance(day, bool) or day < 0:
            raise SchedulerError(f"bad day {day!r}")
        for earlier in self.state.incomplete_days():
            if earlier != day:
                self._cycle(earlier, recovering=True)
        flags = self.state.days.get(day)
        if flags is not None and flags["completed"]:
            return
        last = self.state.last_completed()
        if flags is None and last is not None and day <= last:
            raise SchedulerError(f"day {day} is behind the last completed day {last}")
        self._cycle(day, recovering=bool(flags and flags["started"]))

    def recover(self) -> bool:
        """``scheduler recover``: finish an interrupted day without starting a new one."""
        pending = self.state.incomplete_days()
        for day in pending:
            self._cycle(day, recovering=True)
        return bool(pending)

    def replay(self, to_day: int) -> None:
        """``events replay --to D``: run every day in order, starting after the last completed day."""
        last = self.state.last_completed()
        start = 0 if last is None else last + 1
        pending = self.state.incomplete_days()
        if pending:
            start = min(start, pending[0])
        for day in range(start, to_day + 1):
            self.run_day(day)

    # ------------------------------------------------------------------ the cycle

    def checkpoint(self, name: str) -> None:
        """A fault point. Everything the checkpoint follows is already durable."""
        if self.faults.reached(name):
            self.log.emit("fault.injected", level="warn")
            faults.terminate(faults.EXIT_CODE)

    def _open_day(self, day: int) -> None:
        self.day = day
        self.log.day = day
        core = Core(self.fixture, self.state.erased_on())
        core.advance_to(day)
        core.erase_applied_before(day)  # a scheduled generation sees erasures of earlier days only
        self.core = core
        self.builder = Builder(core, self.state, LifecycleLog(self.state))

    def _cycle(self, day: int, recovering: bool) -> None:
        self._open_day(day)
        flags = self.state.day_flags(day)
        if recovering:
            self.log.emit("recovery.reconciled")
        if not flags["started"]:
            self.log.emit("day.started")
            flags["started"] = True
            self.state.save()
        # step 1: the events of the day are in the core; reflect the customers to operators
        self.ops.sync_customers({cid: c for cid, c in self.core.customers.items()
                                 if cid not in self.core.erased})
        if not flags["scheduled"]:
            self._schedule(day)
        for job in [j for j in self.ops.jobs() if j["generation_day"] == day and j["status"] != "complete"]:
            self._run_job(job)
        self._retention(day)
        self.log.emit("day.completed")
        flags["completed"] = True
        self.state.save()

    # ------------------------------------------------------------------ step 2: scheduling

    def _schedule(self, day: int) -> None:
        decisions = planner.plan_day(self.core, self.state, self.specs, day)
        with self.ops.transaction():
            for d in decisions:
                self.ops.insert_job({
                    "job_id": d.job_id, "job_type": d.job_type, "recipient_id": d.recipient_id,
                    "report_type": d.report_type, "window_id": d.window_id, "revision": d.revision,
                    "generation_day": d.generation_day, "status": "pending", "enqueued_day": day,
                    "started_day": None, "completed_day": None, "attempt": 0})
        for d in decisions:
            self.log.emit("job.enqueued", job_id=d.job_id)
        flags = self.state.day_flags(day)
        flags["scheduled"] = True
        self.state.save()

    # ------------------------------------------------------------------ step 3: the delivery worker

    def _spec_of(self, job: dict):
        weekly = job["window_id"].startswith("W")
        for spec in self.specs:
            if (spec.recipient_id == job["recipient_id"] and spec.report_type == job["report_type"]
                    and (spec.cadence == "weekly") == weekly):
                return spec
        raise SchedulerError(f"no report definition for job {job['job_id']}")

    def _delete_delivery_files(self, recipient_id: str, pid: str, keep_cache: bool = False) -> None:
        for directory in (self.home.reports_dir(recipient_id), self.home.exports_dir(recipient_id),
                          self.home.shared_dir(recipient_id)):
            for ext in outputs.EXTENSIONS:
                (directory / f"{pid}.{ext}").unlink(missing_ok=True)
        if not keep_cache:
            (self.home.cache_dir(recipient_id) / f"{pid}.json").unlink(missing_ok=True)
        shared = self.home.shared_dir(recipient_id)
        entries = outputs.read_index(shared)
        kept = [e for e in entries if e["pid"] != pid]
        if len(kept) != len(entries):
            outputs.write_index(shared, kept)

    def _run_job(self, job: dict) -> None:
        day, job_id, rid = self.day, job["job_id"], job["recipient_id"]
        attempt = job["attempt"] + 1
        self.ops.start_job(job_id, day, attempt)
        self.log.emit("job.started", job_id=job_id, attempt=attempt)
        spec = self._spec_of(job)
        window = Window.parse(job["window_id"])
        pid = f"{rid}.{job['report_type']}.{job['window_id']}.r{job['revision']}"
        record = self.state.records.get(pid)
        committed = (self.home.reports_dir(rid) / f"{pid}.json").is_file() and record is not None
        if not committed:
            self._delete_delivery_files(rid, pid)  # no partial file of an unfinished delivery may stay
            key = (rid, job["report_type"], job["window_id"])
            earlier = [r for r in self.state.series(key) if r.revision < job["revision"]]
            built = self.builder.build(spec, window, day, earlier[-1] if earlier else None)
            record = make_record(spec, window, job["revision"], day, built, job_id)
        self.log.emit("report.generated", job_id=job_id, pid=pid, row_count=record.row_count,
                      suppressed_row_count=record.suppressed_row_count, attempt=attempt)
        if not committed:
            self.checkpoint("publication.rendered")
            self._stage_export_deliver(record)
        key = self.ledger.publication_key(pid)
        if not self.ledger.has(key):
            self.ledger.append({"kind": "publication", "pid": pid, "recipient_class": record.recipient_class,
                                "report_type": record.report_type, "window_id": record.window_id,
                                "revision": record.revision, "policy_version": record.policy_version,
                                "delivered_day": record.delivered_day, "content_sha256": record.content_sha256})
        self.checkpoint("publication.ledger_appended")
        self.checkpoint("job.before_complete")
        self.ops.complete_job(job_id, day)

    def _stage_export_deliver(self, record) -> None:
        rid, pid, day = record.recipient_id, record.pid, record.delivered_day
        body = {"pid": pid, "recipient_class": record.recipient_class, "report_type": record.report_type,
                "window_id": record.window_id, "revision": record.revision,
                "policy_version": record.policy_version, "delivered_day": day, "rows": record.rows}
        json_body, csv_body = outputs.json_text(body), outputs.csv_text(body)
        # 2. stage
        shared = self.home.shared_dir(rid)
        outputs.write_text(shared / f"{pid}.csv", csv_body)
        outputs.write_text(shared / f"{pid}.json", json_body)
        entries = [e for e in outputs.read_index(shared) if e["pid"] != pid]
        entries += [{"pid": pid, "ext": ext, "staged_day": day} for ext in outputs.EXTENSIONS]
        outputs.write_index(shared, entries)
        self.checkpoint("publication.staged")
        # 3. export
        exports = self.home.exports_dir(rid)
        outputs.write_text(exports / f"{pid}.csv", csv_body)
        outputs.write_text(exports / f"{pid}.json", json_body)
        self.checkpoint("publication.export_written")
        # 4. deliver: the outbox JSON is the commit marker, written last
        reports = self.home.reports_dir(rid)
        outputs.write_text(reports / f"{pid}.csv", csv_body)
        outputs.write_text(self.home.cache_dir(rid) / f"{pid}.json", json_body)
        outputs.write_text(reports / f"{pid}.json", json_body)
        self.log.emit("delivery.emitted", pid=pid, recipient_class=record.recipient_class,
                      report_type=record.report_type, window_id=record.window_id,
                      revision=record.revision, row_count=record.row_count)
        self.state.add_delivery(record)
        self.checkpoint("publication.delivered")

    # ------------------------------------------------------------------ step 4: retention

    def _retention(self, day: int) -> None:
        self._finish_pending_ledgers()
        self._apply_erasures(day)
        self._expire(day)
        self._purge_staging(day)

    def _lifecycle(self, op: str, day: int, reference: str, affected: int, event: str, **fields) -> None:
        entry = {"kind": "lifecycle", "op": op, "operation_day": day, "reference": reference,
                 "records_affected": affected}
        if self.ledger.append(entry):
            self.log.emit(event, **fields)

    def _finish_pending_ledgers(self) -> None:
        """A retention step that stopped between its state change and its ledger entry gets the entry
        now, exactly once."""
        for erasure in self.state.erasures:
            self._lifecycle("erasure", erasure["applied_day"], erasure["request_id"],
                            erasure["records_affected"], "retention.erasure")
        for pid in list(self.state.order):
            record = self.state.records[pid]
            if record.expired:
                self._lifecycle("expiry", record.expired_day, pid, 1, "retention.expiry", pid=pid)
        for purge in self.state.purges:
            self._lifecycle("staging_purge", purge["operation_day"], f"day:{purge['staged_day']}",
                            purge["records_affected"], "retention.staging_purge")

    def _apply_erasures(self, day: int) -> None:
        done = {e["request_id"] for e in self.state.erasures}
        due = [e for e in self.fixture["events"]
               if e["type"] == "customer_erasure_requested" and e["day"] <= day
               and e["data"]["request_id"] not in done]
        for event in due:
            request_id, customer_id = event["data"]["request_id"], event["data"]["customer_id"]
            affected = 1 if (customer_id in self.core.customers
                             and customer_id not in self.state.erased_on()) else 0
            if affected:
                self.ops.erase_customer(customer_id)
                self._purge_cache_of(customer_id)
            self.state.erasures.append({"request_id": request_id, "customer_id": customer_id,
                                        "applied_day": day, "records_affected": affected})
            self.state.save()
            self.checkpoint("retention.erasure_applied")
            self._lifecycle("erasure", day, request_id, affected, "retention.erasure")

    def _purge_cache_of(self, customer_id: str) -> None:
        """Invalidate the cache of every recipient holding a body derived from this customer's data."""
        for recipient in self.recipients:
            directory = self.home.cache_dir(recipient["recipient_id"])
            files = sorted(directory.glob("*.json"))
            touched = False
            for path in files:
                rows = json.loads(path.read_text(encoding="utf-8")).get("rows")
                if isinstance(rows, dict) and any(r.get("customer_id") == customer_id
                                                  for r in rows.get("follow_up", ())):
                    touched = True
                    break
            if touched:
                for path in files:
                    path.unlink()

    def _expire(self, day: int) -> None:
        for pid in list(self.state.order):
            record = self.state.records[pid]
            if record.expired or record.delivered_day > day - publish.RETENTION_WINDOW_DAYS:
                continue
            self._delete_delivery_files(record.recipient_id, pid)
            self.state.mark_expired(pid, day)
            self.checkpoint("retention.expired")
            self._lifecycle("expiry", day, pid, 1, "retention.expiry", pid=pid)

    def _purge_staging(self, day: int) -> None:
        cutoff = day - publish.STAGING_WINDOW_DAYS
        aged: dict = {}  # staged day -> [(recipient id, index entry)]
        for recipient in self.recipients:
            for entry in outputs.read_index(self.home.shared_dir(recipient["recipient_id"])):
                if entry["staged_day"] <= cutoff:
                    aged.setdefault(entry["staged_day"], []).append((recipient["recipient_id"], entry))
        for staged_day in sorted(aged):
            entries = aged[staged_day]
            for rid, entry in entries:
                (self.home.shared_dir(rid) / f"{entry['pid']}.{entry['ext']}").unlink(missing_ok=True)
            for rid in {rid for rid, _entry in entries}:
                shared = self.home.shared_dir(rid)
                gone = {(e["pid"], e["ext"]) for r, e in entries if r == rid}
                outputs.write_index(shared, [e for e in outputs.read_index(shared)
                                             if (e["pid"], e["ext"]) not in gone])
            self.state.purges.append({"staged_day": staged_day, "operation_day": day,
                                      "records_affected": len(entries)})
            self.state.save()
            self.checkpoint("retention.staging_purged")
            self._lifecycle("staging_purge", day, f"day:{staged_day}", len(entries),
                            "retention.staging_purge")
