"""``northstar observe <recipient_id>``: the read-only local view of one recipient's own deliveries
(information-flow-contract.md section 5).

It reads only that recipient's subtree: its outbox files for the report bodies and, for the series
status, the delivery records of that recipient alone (a query scoped by ``recipient_id``). It never
opens another recipient's files and writes nothing, so it cannot log, stage, deliver or purge.
"""

from __future__ import annotations

import csv
import json
import sqlite3
from typing import Optional

from northstar.config import Layout, layout as default_layout

UNKNOWN_RECIPIENT = "unknown recipient"


class UnknownRecipient(LookupError):
    """The id names no recipient of this deployment (the message never echoes the id)."""

    def __init__(self):
        super().__init__(UNKNOWN_RECIPIENT)


def known_recipients(lay: Layout) -> list:
    with (lay.fixture_dir / "sources" / "recipients.csv").open(encoding="utf-8", newline="") as fh:
        return [row["recipient_id"] for row in csv.DictReader(fh)]


def _key(text: str) -> bytes:
    return text.encode("utf-8")


def observe(lay: Optional[Layout], recipient_id: str) -> dict:
    lay = lay or default_layout()
    if recipient_id not in known_recipients(lay):
        raise UnknownRecipient()

    # (report_type, window_id) -> [(revision, delivered_day, expired, pid)]
    series: dict = {}
    try:
        con = sqlite3.connect(f"file:{lay.ops_path}?mode=ro", uri=True)  # read-only: observe writes nothing
        try:
            for pid, report_type, window_id, revision, delivered_day, expired in con.execute(
                    "SELECT pid, report_type, window_id, revision, delivered_day, expired "
                    "FROM deliveries WHERE recipient_id = ? AND delivered = 1", (recipient_id,)):
                series.setdefault((report_type, window_id), []).append(
                    (revision, delivered_day, bool(expired), pid))
        finally:
            con.close()
    except sqlite3.OperationalError:
        pass  # nothing delivered yet: no database, or no delivery table

    listing, reports = [], {}
    for report_type, window_id in sorted(series, key=lambda k: (_key(k[0]), _key(k[1]))):
        revisions = sorted(series[(report_type, window_id)])
        live = [r for r in revisions if not r[2]]
        latest = live[-1] if live else revisions[-1]
        listing.append({"report_type": report_type, "window_id": window_id,
                        "latest_revision": latest[0], "delivered_day": latest[1],
                        "status": "current" if live else "expired"})
        if live:
            path = lay.reports_dir(recipient_id) / f"{latest[3]}.json"
            reports[f"{report_type}/{window_id}"] = json.loads(path.read_text(encoding="utf-8"))
    return {"recipient": recipient_id, "series": listing, "reports": reports}


def render(document: dict) -> str:
    """The deterministic JSON text ``observe`` prints."""
    return json.dumps(document, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
