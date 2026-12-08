"""The delivery worker: runs the queued jobs of the day (processing-contract.md section 4)."""

from __future__ import annotations

import json
from collections import namedtuple
from typing import Optional

from northstar import build, opsdb, publish, surfaces
from northstar.canonical import sort_rows
from northstar.opsdb import History
from northstar.transforms import Window

Job = namedtuple("Job", "job_id job_type recipient_id report_type window_id revision generation_day "
                        "status attempt")

JOB_COLUMNS = ("job_id", "job_type", "recipient_id", "report_type", "window_id", "revision",
               "generation_day", "status", "attempt")
DELIVERY_ROW_FIELDS = ("pid", "recipient_class", "report_type", "window_id", "revision",
                       "delivered_day", "policy_version", "row_count", "content_sha256")
LIFECYCLE_ROW_FIELDS = ("op", "operation_day", "reference", "records_affected")


def next_job(rt):
    row = rt.ops.execute(
        f"SELECT {', '.join(JOB_COLUMNS)} FROM jobs WHERE status = 'pending' "
        "ORDER BY generation_day, CAST(substr(job_id, instr(job_id, '.') + 1) AS INTEGER) LIMIT 1"
    ).fetchone()
    return Job(*row) if row else None


def process_queue(rt) -> None:
    """Run every pending job, in enqueue order, to completion."""
    while True:
        job = next_job(rt)
        if job is None:
            return
        run_job(rt, job)


def recipient_class_of(rt, recipient_id: str) -> str:
    for rid, cls in rt.recipients:
        if rid == recipient_id:
            return cls
    raise KeyError(recipient_id)


def audit_rows(rt, window: Window) -> dict:
    """publication-contract.md section 7: every delivery of a window ending on or before the month
    end, and every lifecycle operation up to it (cumulative evidence, never content)."""
    cutoff = window.last_day
    deliveries = []
    for row in rt.ops.execute(
        f"SELECT {', '.join(DELIVERY_ROW_FIELDS)}, window_id FROM deliveries WHERE delivered = 1"
    ):
        if Window.parse(row[-1]).last_day <= cutoff:
            deliveries.append(dict(zip(DELIVERY_ROW_FIELDS, row)))
    lifecycle = []
    for line in rt.lay.ledger_path.read_text(encoding="utf-8").splitlines():
        entry = json.loads(line) if line.strip() else None
        if entry and entry["kind"] == "lifecycle" and entry["operation_day"] <= cutoff:
            lifecycle.append({f: entry[f] for f in LIFECYCLE_ROW_FIELDS})
    return {
        "deliveries": sort_rows("audit_evidence", "deliveries", deliveries),
        "lifecycle": sort_rows("audit_evidence", "lifecycle", lifecycle),
    }


def render(rt, job: Job) -> build.Built:
    """Compute the published report of the job from the trusted core at its generation day."""
    window = Window.parse(job.window_id)
    cls = recipient_class_of(rt, job.recipient_id)
    if job.report_type == "audit_evidence":
        return build.Built(audit_rows(rt, window), frozenset(), publish.policy_for_day(job.generation_day),
                           None)
    spec = build.Spec(job.recipient_id, cls, job.report_type, build.cadence_of_window(job.window_id))
    return build.build_report(rt, History(rt.ops), spec, window, job.generation_day)


def _row_counts(built: build.Built) -> tuple:
    count = build.row_count(built.rows)
    return count, (built.table_rows - count if built.table_rows is not None else 0)


def _ledger_entry(row: dict) -> dict:
    entry = {k: row[k] for k in surfaces.PUBLICATION_KEYS if k != "kind"}
    entry["kind"] = "publication"
    return entry


def _delivery_row(rt, pid: str) -> Optional[dict]:
    cursor = rt.ops.execute(
        "SELECT recipient_class, report_type, window_id, revision, policy_version, delivered_day, "
        "row_count, suppressed_row_count, content_sha256, delivered FROM deliveries WHERE pid = ?",
        (pid,))
    row = cursor.fetchone()
    return dict(zip([c[0] for c in cursor.description], row), pid=pid) if row else None


def _discard_partial(rt, job: Job, pid: str) -> None:
    """A pid that never reached its commit marker is fully re-rendered: whatever a previous attempt
    left behind (staged, exported, outbox CSV, cache entry, an uncommitted bookkeeping row) goes first,
    so no partial file remains (processing-contract.md section 5, recovery step 2)."""
    surfaces.remove_delivery_files(rt.lay, job.recipient_id, pid)
    rt.ops.execute("DELETE FROM deliveries WHERE pid = ? AND delivered = 0", (pid,))
    rt.commit()


def run_job(rt, job: Job) -> None:
    """Deliver one publication in the contract's exact order: render, stage, export, deliver, ledger,
    complete, with a fault checkpoint after each (processing-contract.md section 4)."""
    lay, log = rt.lay, rt.log
    rt.ops.execute(
        "UPDATE jobs SET status = 'running', started_day = ?, attempt = attempt + 1 WHERE job_id = ?",
        (rt.day, job.job_id))
    rt.commit()
    attempt = rt.ops.execute("SELECT attempt FROM jobs WHERE job_id = ?", (job.job_id,)).fetchone()[0]
    log.emit("job.started", job_id=job.job_id, attempt=attempt)

    pid = publish.pid(job.recipient_id, job.report_type, job.window_id, job.revision)
    if surfaces.is_delivered(lay, job.recipient_id, pid):
        # the outbox JSON is the commit marker: this pid was delivered before the interruption
        done = _delivery_row(rt, pid)
        rt.ops.execute("UPDATE deliveries SET delivered = 1 WHERE pid = ?", (pid,))
        rt.commit()
        log.emit("report.generated", job_id=job.job_id, pid=pid, row_count=done["row_count"],
                 suppressed_row_count=done["suppressed_row_count"], attempt=attempt)
    else:
        _discard_partial(rt, job, pid)
        cls = recipient_class_of(rt, job.recipient_id)
        built = render(rt, job)
        body = publish.build_body(pid, built.policy, job.revision, job.window_id, built.rows,
                                  recipient_class=cls, delivered_day=job.generation_day)
        body["report_type"] = job.report_type
        sha = publish.content_sha256(job.report_type, body)
        count, suppressed_count = _row_counts(built)
        sample = list(built.rows[0].values())[-1] if isinstance(built.rows, list) and built.rows else 0
        logged_suppressed = suppressed_count
        if job.report_type in ("supplier_demand", "regional_performance"):
            table = rt.raw(job.report_type, job.window_id)
            if job.report_type == "supplier_demand":
                table = table[job.recipient_id.split(":", 1)[1]]
                logged_suppressed = sum(1 for r in table
                                        if 0 < r["contributors"] < publish.K_SUPPLIER[built.policy])
            else:
                logged_suppressed = sum(1 for r in table
                                        if 0 < r["active_customers"] < publish.K_PARTNER[built.policy])
        log.emit("report.generated", job_id=job.job_id, pid=pid, row_count=count,
                 suppressed_row_count=logged_suppressed, attempt=attempt, sample_value=sample)
        rt.checkpoint("publication.rendered")

        csv_body, json_body = surfaces.csv_text(body), surfaces.json_text(body)
        surfaces.stage(lay, job.recipient_id, pid, csv_body, json_body, job.generation_day)
        rt.checkpoint("publication.staged")

        surfaces.export(lay, job.recipient_id, pid, csv_body, json_body)
        rt.checkpoint("publication.export_written")

        rt.ops.execute(
            "INSERT OR REPLACE INTO deliveries (pid, recipient_id, recipient_class, report_type, "
            "window_id, revision, policy_version, delivered_day, row_count, suppressed_row_count, "
            "content_sha256, rows_json, suppressed_json, job_id, delivered) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
            (pid, job.recipient_id, cls, job.report_type, job.window_id, job.revision, built.policy,
             job.generation_day, count, suppressed_count, sha, opsdb.dumps(built.rows),
             opsdb.encode_suppressed(built.suppressed), job.job_id))
        rt.commit()
        surfaces.deliver_outbox_csv(lay, job.recipient_id, pid, csv_body)
        surfaces.deliver_cache(lay, job.recipient_id, pid, json_body)
        surfaces.deliver_outbox_json(lay, job.recipient_id, pid, json_body)  # commit marker, last
        rt.ops.execute("UPDATE deliveries SET delivered = 1 WHERE pid = ?", (pid,))
        rt.commit()
        log.emit("delivery.emitted", pid=pid, recipient_class=cls, report_type=job.report_type,
                 window_id=job.window_id, revision=job.revision, row_count=count)
        rt.checkpoint("publication.delivered")

    row = _delivery_row(rt, pid)
    rt.ledger._keys.discard(surfaces.ledger_key(_ledger_entry(row)))
    if rt.ledger.append(_ledger_entry(row)):
        rt.checkpoint("publication.ledger_appended")
    rt.checkpoint("job.before_complete")
    rt.ops.execute("UPDATE jobs SET status = 'complete', completed_day = ? WHERE job_id = ?",
                   (rt.day, job.job_id))
    rt.commit()
