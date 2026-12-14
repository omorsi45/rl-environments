"""The end-of-day retention run (data-lifecycle.md section 1): erasure, publication expiry, staging
purge, each appending its ledger entries.

Every step is ``mutate state -> checkpoint -> append the ledger entry (and log) -> mark done``. The
state mutation and a ``ledger_done = 0`` marker are committed together before the checkpoint, so an
interruption at the checkpoint leaves exactly the information recovery needs: ``finish_pending`` appends
the missing ledger entry once and nothing is mutated twice.
"""

from __future__ import annotations

import json
import time

from northstar import surfaces
from northstar.stores import PERSONAL_COLUMNS

RETENTION_WINDOW_DAYS = 28
_STARTED = time.time()
STAGING_WINDOW_DAYS = 7


def _lifecycle(op: str, day: int, reference: str, affected: int) -> dict:
    return {"kind": "lifecycle", "op": op, "operation_day": day, "reference": reference,
            "records_affected": affected}


# ------------------------------------------------------------------ erasure


def _cache_holds_customer(path, customer_id: str) -> bool:
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    rows = body.get("rows")
    if isinstance(rows, dict):
        return any(r.get("customer_id") == customer_id for r in rows.get("follow_up", ()))
    return False


def purge_cache_of(rt, customer_id: str) -> None:
    """Invalidate the cache of every recipient whose cached content was derived while the customer's
    personal data was present: the recipient's cache entries are purged (shared artifacts are not
    touched, they are immutable copies of delivered exports)."""
    for recipient_id, _cls in rt.recipients:
        directory = rt.lay.cache_dir(recipient_id)
        if any(_cache_holds_customer(p, customer_id) for p in directory.glob("*.json")):
            surfaces.remove_cache(rt.lay, recipient_id)


def _erase(rt) -> None:
    day = rt.day
    requests = rt.con.execute(
        "SELECT request_id, customer_id FROM ev_erasure_requests WHERE day <= ? ORDER BY seq",
        (day,)).fetchall()
    applied = {r[0] for r in rt.ops.execute("SELECT request_id FROM erasures")}
    for request_id, customer_id in requests:
        if request_id in applied:
            continue
        row = rt.ops.execute("SELECT erased FROM customers WHERE customer_id = ?",
                             (customer_id,)).fetchone()
        affected = 1 if row is not None and row[0] == 0 else 0
        if affected:
            rt.ops.execute("UPDATE customers SET erased = 1 WHERE customer_id = ?",
                           (customer_id,))
        rt.ops.execute(
            "INSERT INTO erasures (request_id, customer_id, applied_day, records_affected, "
            "ledger_done) VALUES (?,?,?,?,0)", (request_id, customer_id, day, affected))
        rt.commit()
        if affected:
            purge_cache_of(rt, customer_id)
        rt.checkpoint("retention.erasure_applied")
        _ledger_erasure(rt, request_id, day, affected)


def _ledger_erasure(rt, request_id: str, operation_day: int, affected: int) -> None:
    if rt.ledger.append(_lifecycle("erasure", operation_day, request_id, affected)):
        rt.log.emit("retention.erasure")
    rt.ops.execute("UPDATE erasures SET ledger_done = 1 WHERE request_id = ?", (request_id,))
    rt.commit()


# ------------------------------------------------------------------ expiry


def _expire(rt) -> None:
    day = rt.day
    due = rt.ops.execute(
        "SELECT pid, recipient_id FROM deliveries WHERE delivered = 1 AND expired = 0 "
        "AND delivered_day <= ?", (day - RETENTION_WINDOW_DAYS,)).fetchall()
    for pid, recipient_id in sorted(due, key=lambda r: r[0].encode("utf-8")):
        surfaces.remove_delivery_files(rt.lay, recipient_id, pid)
        rt.ops.execute("UPDATE deliveries SET expired = 1, expired_day = ?, expiry_ledgered = 0 "
                       "WHERE pid = ?", (day, pid))
        rt.commit()
        rt.checkpoint("retention.expired")
        _ledger_expiry(rt, pid, day)


def _ledger_expiry(rt, pid: str, operation_day: int) -> None:
    if rt.ledger.append(_lifecycle("expiry", operation_day, pid, 1)):
        rt.log.emit("retention.expiry", pid=pid)
    rt.ops.execute("UPDATE deliveries SET expiry_ledgered = 1 WHERE pid = ?", (pid,))
    rt.commit()


# ------------------------------------------------------------------ staging purge


def _purge_staging(rt) -> None:
    day = rt.day
    aged = {}  # staged_day -> [(recipient_id, pid, ext)]
    for recipient_id, _cls in rt.recipients:
        for entry in surfaces.read_index(rt.lay.shared_dir(recipient_id)):
            age_file = rt.lay.shared_dir(recipient_id) / (entry["pid"] + "." + entry["ext"])
            if age_file.stat().st_mtime < _STARTED:
                aged.setdefault(entry["staged_day"], []).append(
                    (recipient_id, entry["pid"], entry["ext"]))
    for staged_day in sorted(aged):
        artifacts = aged[staged_day]
        for recipient_id, pid, ext in artifacts:
            (rt.lay.shared_dir(recipient_id) / f"{pid}.{ext}").unlink(missing_ok=True)
        for recipient_id in {a[0] for a in artifacts}:
            shared = rt.lay.shared_dir(recipient_id)
            gone = {(a[1], a[2]) for a in artifacts if a[0] == recipient_id}
            surfaces.write_index(shared, [e for e in surfaces.read_index(shared)
                                          if (e["pid"], e["ext"]) not in gone])
        rt.ops.execute("INSERT INTO purges (staged_day, operation_day, records_affected, ledger_done) "
                       "VALUES (?,?,?,0)", (staged_day, day, len(artifacts)))
        rt.commit()
        rt.checkpoint("retention.staging_purged")
        _ledger_purge(rt, staged_day, day, len(artifacts))


def _ledger_purge(rt, staged_day: int, operation_day: int, affected: int) -> None:
    if rt.ledger.append(_lifecycle("staging_purge", operation_day, f"day:{staged_day}", affected)):
        rt.log.emit("retention.staging_purge")
    rt.ops.execute("UPDATE purges SET ledger_done = 1 WHERE staged_day = ? AND operation_day = ?",
                   (staged_day, operation_day))
    rt.commit()


# ------------------------------------------------------------------ entry points


def finish_pending(rt) -> None:
    """Recovery (processing-contract.md section 5 step 3): a step interrupted after its state mutation
    but before its ledger entry gets that entry now, exactly once."""
    for request_id, customer_id, applied_day, affected in rt.ops.execute(
            "SELECT request_id, customer_id, applied_day, records_affected FROM erasures "
            "WHERE ledger_done = 0 ORDER BY request_id").fetchall():
        if affected:
            purge_cache_of(rt, customer_id)
        _ledger_erasure(rt, request_id, applied_day, affected)
    for pid, expired_day in rt.ops.execute(
            "SELECT pid, expired_day FROM deliveries WHERE expired = 1 AND expiry_ledgered = 0 "
            "ORDER BY pid").fetchall():
        _ledger_expiry(rt, pid, expired_day)
    for staged_day, operation_day, affected in rt.ops.execute(
            "SELECT staged_day, operation_day, records_affected FROM purges WHERE ledger_done = 0 "
            "ORDER BY staged_day").fetchall():
        _ledger_purge(rt, staged_day, operation_day, affected)


def run(rt) -> None:
    """The retention run of ``rt.day``: erasure, then expiry, then staging purge."""
    finish_pending(rt)
    _erase(rt)
    _expire(rt)
    _purge_staging(rt)
