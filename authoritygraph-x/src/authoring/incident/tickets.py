"""Helpdesk tickets: user reports about denied requests, derived from the requests of the incident history.

A user files one ticket per (subject, app, hour) in which at least two of their own requests (origin
`workload`) were denied. Every such group whose denials include at least two the authorization policy allows
becomes a ticket; so does a seeded sample, of the same size, of the groups whose denials the policy upholds.
Both kinds use the same template and fields, so nothing in a ticket says which kind it is.
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Callable
from typing import Any

from meridian.constants import ALL_ACTIONS, audit_app

__all__ = ["TEMPLATE", "make_tickets"]

TEMPLATE = "{subject} reports being unable to use {app}: {action} was refused {count} times in hour {hour}."


def make_tickets(
    requests: list[dict[str, Any]],
    oracle: Any,
    seed: str,
    *,
    subject_of: Callable[[str, int], str | None],
) -> list[dict[str, Any]]:
    """The tickets for `requests` (observation `request` records), ids `TK-001`, ... in tick order.

    `oracle.allowed(t, account, action, resource, on_behalf_of)` is the authorization policy; `subject_of(account,
    t)` is the account's subject in the `accounts` source at `t` (None when it has none). Only persons file tickets.
    """
    groups: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
    for request in requests:
        if request["origin"] != "workload" or request["outcome"] != "denied":
            continue
        subject = subject_of(request["account"], request["t"])
        if subject is None or not subject.startswith("P-"):
            continue
        groups.setdefault((subject, audit_app(request["action"]), request["t"] // 60), []).append(request)
    wrong, upheld = [], []
    for key in sorted(groups):
        denied = groups[key]
        if len(denied) < 2:
            continue
        allowed = sum(
            oracle.allowed(r["t"], r["account"], r["action"], r["resource"], r["on_behalf_of"]) for r in denied
        )
        if allowed >= 2:
            wrong.append(key)
        elif allowed == 0:
            upheld.append(key)
    rng = random.Random(f"{seed}:tickets")
    chosen = sorted(wrong + rng.sample(upheld, min(len(upheld), len(wrong))))
    order = {action: i for i, action in enumerate(ALL_ACTIONS)}
    tickets = []
    for subject, app, hour in chosen:
        denied = groups[(subject, app, hour)]
        counts = Counter(r["action"] for r in denied)
        action = min(counts, key=lambda a: (-counts[a], order.get(a, len(order)), a))
        last = denied[-1]
        tickets.append({
            "tick": last["t"], "hour": hour, "subject": subject, "account": last["account"], "app": app,
            "action": action, "requests": [r["rid"] for r in denied],
            "text": TEMPLATE.format(subject=subject, app=app, action=action, count=counts[action], hour=hour),
        })  # fmt: skip
    tickets.sort(key=lambda ticket: (ticket["tick"], ticket["subject"], ticket["app"]))
    for number, ticket in enumerate(tickets, start=1):
        ticket["id"] = f"TK-{number:03d}"
    return tickets
