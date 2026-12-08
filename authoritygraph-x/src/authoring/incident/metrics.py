"""Hourly request metrics per app, from every request of the history (audit retention does not apply).

`runs_started` counts the workflow runs that started (an allowed `workflow.run`, which leaves a run effect);
`runs_failed` the started runs with a step whose outcome is not `allowed`. A run counts in the hour of its
`workflow.run` request.
"""

from __future__ import annotations

from typing import Any

from meridian.constants import APPS, audit_app

__all__ = ["make_metrics"]

OUTCOMES = ("allowed", "denied", "rejected", "deferred")


def make_metrics(
    requests: list[dict[str, Any]], effects: list[dict[str, Any]], hours: int | None = None
) -> list[dict[str, Any]]:
    """One record per app and hour `0 .. hours - 1` (default: up to the hour of the last request), in hour
    order then app order; ids `MT-<app>-<hour>`."""
    if hours is None:
        hours = 1 + max((r["t"] // 60 for r in requests), default=-1)
    table = {(app, hour): dict.fromkeys(("requests", *OUTCOMES), 0) for app in APPS for hour in range(hours)}
    for request in requests:
        row = table.get((audit_app(request["action"]), request["t"] // 60))
        if row is not None:
            row["requests"] += 1
            row[request["outcome"]] += 1
    started = {e["rid"]: e["t"] // 60 for e in effects if e["app"] == "workflow" and "run" in e["effect"]}
    failed = {
        request["origin"][len("workflow:"):]
        for request in requests
        if request["origin"].startswith("workflow:") and request["outcome"] != "allowed"
    }
    out = []
    for hour in range(hours):
        for app in APPS:
            row = table[(app, hour)]
            record = {"id": f"MT-{app}-{hour}", "app": app, "hour": hour, **row}
            if app == "workflow":
                record["runs_started"] = sum(1 for h in started.values() if h == hour)
                record["runs_failed"] = sum(1 for rid, h in started.items() if h == hour and rid in failed)
            out.append(record)
    return out
