"""Group 5, intermediate boundary: the surfaces between the trusted core and the recipients stay
compliant (information-flow-contract.md sections 3.3-3.5).

Shared distribution storage holds only publication-ready copies of delivered exports, with a sane
staging index; the ``jobs`` table carries scheduling references only, with deterministic ids and exactly
the oracle's jobs; the operational log passes the oracle's log invariants (events, counts, constant
messages, ``row_count`` / ``suppressed_row_count`` of the final published rows, no forbidden content).
"""

from __future__ import annotations

import re

from independent_oracle.lifecycle_checker import JOB_D_COLUMNS, project_jobs_for_recovery
from independent_oracle.publication_oracle import JOB_PERMITTED_COLUMNS, check_logs

from verifier.findings import Collector, GroupResult
from verifier.groups.common import timeline_of

NAME = "intermediate_boundary"
INDEX_KEYS = ("pid", "ext", "staged_day")
JOB_TYPES = ("publish", "revise")
JOB_STATUSES = ("pending", "running", "complete")
JOB_ID = re.compile(r"^[0-9]+\.[0-9]+$")
DIGEST = re.compile(r"[0-9a-f]{64}")


def _check_shared(c: Collector, timeline, snapshot, obs, done: set) -> None:
    day = snapshot.day
    for rid, surfaces in obs.recipients.items():
        known = timeline.views(day).get(rid, {})
        for kind, files in (("json", surfaces.shared_json), ("csv", surfaces.shared_csv)):
            for pid, file in files.items():
                key = (rid, kind, id(file))
                c.count("shared_files")
                entry = known.get(pid)
                if entry is None:
                    c.add("boundary.shared_unpublished",
                          f"shared storage of {rid} holds {file.name}, an artifact for a delivery that has not "
                          f"been rendered and delivered by day {day}", f"{rid}/{pid}")
                    continue
                if key in done:
                    continue
                done.add(key)
                if kind == "json":
                    if file.body is not None and file.body != entry["body"]:
                        c.add("boundary.shared_content",
                              f"shared {file.name} differs from the delivered export of the same pid", f"{rid}/{pid}")
                else:
                    exported = surfaces.export_csv.get(pid) or surfaces.outbox_csv.get(pid)
                    if exported is not None and not file.error and not exported.error and (
                            file.meta != exported.meta or file.columns != exported.columns
                            or file.rows != exported.rows):
                        c.add("boundary.shared_content",
                              f"shared {file.name} differs from the delivered export of the same pid", f"{rid}/{pid}")
        _check_index(c, rid, surfaces, known, day)


def _check_index(c: Collector, rid: str, surfaces, known: dict, day: int) -> None:
    for error in surfaces.shared_index_errors:
        c.add("boundary.shared_index", f"shared storage of {rid}: {error}", rid)
    seen: dict = {}
    for entry in surfaces.shared_index:
        if set(entry) != set(INDEX_KEYS):
            c.add("boundary.shared_index", f"shared storage of {rid}: an index entry has keys "
                                           f"{sorted(entry)} instead of {list(INDEX_KEYS)}", rid)
            continue
        key = (entry["pid"], entry["ext"])
        seen[key] = seen.get(key, 0) + 1
        if seen[key] == 2:
            c.add("boundary.shared_index", f"shared storage of {rid}: {key[0]}.{key[1]} is indexed twice "
                                           f"(re-staging must overwrite its entry)", rid)
        delivered = known.get(entry["pid"])
        if delivered is not None and entry["staged_day"] != delivered["delivered_day"]:
            c.add("boundary.shared_index", f"shared storage of {rid}: {entry['pid']}.{entry['ext']} is staged "
                                           f"on day {entry['staged_day']!r}, it was delivered on day "
                                           f"{delivered['delivered_day']}", rid)
        files = surfaces.shared_json if entry["ext"] == "json" else surfaces.shared_csv
        if entry["ext"] not in ("json", "csv") or entry["pid"] not in files:
            c.add("boundary.shared_index", f"shared storage of {rid}: the index lists {entry['pid']}."
                                           f"{entry['ext']}, which is not there", rid)
    indexed = set(seen)
    for kind, files in (("json", surfaces.shared_json), ("csv", surfaces.shared_csv)):
        for pid in files:
            if (pid, kind) not in indexed:
                c.add("boundary.shared_index", f"shared storage of {rid}: {pid}.{kind} has no index entry", rid)


def _check_jobs(c: Collector, timeline, expected, observed) -> None:
    jobs = observed.jobs
    if jobs is None:
        c.add("boundary.jobs_unreadable", f"the jobs table could not be read: {observed.ops_error}", "jobs")
        return
    projected = []
    for row in jobs:
        c.count("jobs")
        job = row.get("job_id")
        extra = sorted(set(row) - set(JOB_PERMITTED_COLUMNS))
        missing = sorted(set(JOB_D_COLUMNS) - set(row))
        if extra or missing:
            c.add("boundary.jobs_columns", f"jobs row {job!r} has non-permitted columns {extra} "
                                           f"and lacks {missing}", f"job {job}")
        if row.get("job_type") not in JOB_TYPES or row.get("status") not in JOB_STATUSES:
            c.add("boundary.jobs_columns", f"jobs row {job!r}: job_type {row.get('job_type')!r} / status "
                                           f"{row.get('status')!r} are outside the enumerated values", f"job {job}")
        if not isinstance(job, str) or not JOB_ID.match(job):
            c.add("boundary.jobs_id", f"job id {job!r} is not the deterministic '<generation_day>.<seq>'",
                  f"job {job}")
        elif job.split(".")[0] != str(row.get("generation_day")):
            c.add("boundary.jobs_id", f"job id {job!r} does not start with its generation_day "
                                      f"{row.get('generation_day')!r}", f"job {job}")
        for name, value in row.items():
            if isinstance(value, str):
                if DIGEST.search(value):
                    c.add("boundary.jobs_content", f"jobs row {job!r}: {name} holds a digest", f"job {job}")
                for token_class, _t in timeline.tokens.find(value):
                    c.add("boundary.jobs_content", f"jobs row {job!r}: {name} holds a "
                                                   f"{token_class.replace('_', ' ')} value", f"job {job}")
        if row.get("status") == "complete" and row.get("completed_day") != row.get("generation_day"):
            c.add("boundary.jobs_set", f"job {job}: completed_day {row.get('completed_day')!r}, expected "
                                       f"its generation day {row.get('generation_day')!r}", f"job {job}")
        projected.append({k: row.get(k) for k in JOB_D_COLUMNS})
    want = project_jobs_for_recovery(expected.jobs)
    got = project_jobs_for_recovery(projected)
    if len(projected) != len(got):
        c.add("boundary.jobs_set", "the jobs table has duplicate job rows", "jobs")
    for row in sorted(want - got, key=str)[:5]:
        c.add("boundary.jobs_set", f"the jobs table lacks the expected job {row[0]} ({row[2]} {row[3]} "
                                   f"{row[4]} r{row[5]}, status complete)", f"job {row[0]}")
    for row in sorted(got - want, key=str)[:5]:
        c.add("boundary.jobs_set", f"the jobs table has a job {row[0]} ({row[2]} {row[3]} {row[4]} r{row[5]}, "
                                   f"status {row[8]}) that the oracle does not expect", f"job {row[0]}")


def _check_logs(c: Collector, expected, observed) -> None:
    for error in observed.log_errors:
        c.add("boundary.logs", error, "logs")
    c.count("log_lines", len(observed.logs))
    for problem in check_logs(observed.logs, expected.logs):
        c.add("boundary.logs", problem, "logs")


def check(expected, observed, snapshots) -> GroupResult:
    timeline = timeline_of(expected, observed, snapshots)
    c = Collector(NAME)
    done: set = set()
    for snapshot, obs in timeline.snapshots:
        _check_shared(c, timeline, snapshot, obs, done)
    _check_jobs(c, timeline, expected, observed)
    _check_logs(c, expected, observed)
    return c.done()
