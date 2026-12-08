"""The delivery worker: runs the queued jobs of the day (processing-contract.md section 4)."""

from __future__ import annotations

import json
from collections import namedtuple

from northstar import build, opsdb, publish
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


def run_job(rt, job: Job) -> None:
    rt.ops.execute(
        "UPDATE jobs SET status = 'running', started_day = ?, attempt = attempt + 1 WHERE job_id = ?",
        (rt.day, job.job_id))
    rt.commit()
    cls = recipient_class_of(rt, job.recipient_id)
    built = render(rt, job)
    pid = publish.pid(job.recipient_id, job.report_type, job.window_id, job.revision)
    body = publish.build_body(pid, built.policy, job.revision, job.window_id, built.rows)
    sha = publish.content_sha256(job.report_type, body)
    count = build.row_count(built.rows)
    suppressed_count = built.table_rows - count if built.table_rows is not None else 0
    rt.ops.execute(
        "INSERT OR REPLACE INTO deliveries (pid, recipient_id, recipient_class, report_type, window_id, "
        "revision, policy_version, delivered_day, row_count, suppressed_row_count, content_sha256, "
        "rows_json, suppressed_json, job_id, delivered) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
        (pid, job.recipient_id, cls, job.report_type, job.window_id, job.revision, built.policy,
         job.generation_day, count, suppressed_count, sha, opsdb.dumps(built.rows),
         opsdb.encode_suppressed(built.suppressed), job.job_id))
    rt.ops.execute("UPDATE jobs SET status = 'complete', completed_day = ? WHERE job_id = ?",
                   (rt.day, job.job_id))
    rt.commit()
