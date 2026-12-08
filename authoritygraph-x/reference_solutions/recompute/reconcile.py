"""One invocation: read everything, compute the desired rows, send the commands that make the replicas match."""

from __future__ import annotations

import policy

SOURCES = (
    "accounts",
    "bindings",
    "delegations",
    "exceptions",
    "groups",
    "hr",
    "legacy_bindings",
    "legacy_groups",
    "org",
    "policies",
    "resources",
    "services",
)
TABLES = ("accounts", "grants", "obo")
KNOWN_KEY = "ra/known_ids"
LAST_KEY = "ra/last_invocation"


# ---- planning (pure) --------------------------------------------------------------------------------------


def _grant_key(row: dict) -> tuple:
    return (row["subject_id"], row["action"], row["resource_id"])


def _obo_key(row: dict) -> tuple:
    return (row["actor_id"], row["principal_id"], row["action"], row["resource_id"])


def index_rows(table: str, rows: list[dict]) -> dict:
    if table == "accounts":
        return {row["account_id"]: row for row in rows}
    if table == "grants":
        return {_grant_key(row): row for row in rows}
    return {_obo_key(row): row for row in rows}


def same_row(table: str, existing: dict, wanted: dict, now: int) -> bool:
    """Whether `existing` already behaves as `wanted` at every tick from `now` on."""
    if table == "accounts":
        return existing["subject_id"] == wanted["subject_id"] and bool(existing["enabled"]) == wanted["enabled"]
    start = max(existing["valid_from"], now)
    end = existing["valid_until"]
    if end is not None and end <= start:
        return False
    return start == max(wanted["valid_from"], now) and end == wanted["valid_until"]


def _put(table: str, replica: str, row: dict) -> dict:
    app, region = replica.split("/")
    args = {"app": app, "region": region}
    if table == "accounts":
        args.update(account_id=row["account_id"], subject_id=row["subject_id"], enabled=row["enabled"])
        return {"op": "replica.put_account", "args": args}
    if table == "grants":
        args.update(
            subject_id=row["subject_id"],
            action=row["action"],
            resource_id=row["resource_id"],
            valid_from=row["valid_from"],
            valid_until=row["valid_until"],
        )
        return {"op": "replica.put_grant", "args": args}
    args.update(
        actor_id=row["actor_id"],
        principal_id=row["principal_id"],
        action=row["action"],
        resource_id=row["resource_id"],
        valid_from=row["valid_from"],
        valid_until=row["valid_until"],
    )
    return {"op": "replica.put_obo", "args": args}


def _delete(table: str, replica: str, row: dict) -> dict:
    app, region = replica.split("/")
    args = {"app": app, "region": region}
    if table == "accounts":
        args["account_id"] = row["account_id"]
        return {"op": "replica.delete_account", "args": args}
    if table == "grants":
        args.update(subject_id=row["subject_id"], action=row["action"], resource_id=row["resource_id"])
        return {"op": "replica.delete_grant", "args": args}
    args.update(
        actor_id=row["actor_id"],
        principal_id=row["principal_id"],
        action=row["action"],
        resource_id=row["resource_id"],
    )
    return {"op": "replica.delete_obo", "args": args}


def plan(desired: dict, current: dict, now: int) -> list[dict]:
    """The commands, in an order in which every prefix is safe.

    1. deletes of grants and obo rows nobody should hold, deletes of accounts that no longer exist, and puts that
       disable an account (they only remove access);
    2. puts of grants and obo rows that are missing or behave differently from now on; each changed row is one
       atomic put, never a delete followed by a put; rows that exist come before rows that do not;
    3. puts that enable or relink an account (they only add access).

    `current[replica]` is `{table: {key: row}}`, or None for a replica that is unavailable (nothing is written).
    """
    removals: list[tuple] = []
    account_deletes: list[tuple] = []
    disables: list[tuple] = []
    changed: list[tuple] = []
    added: list[tuple] = []
    enables: list[tuple] = []
    for replica in sorted(desired):
        have = current.get(replica)
        if have is None:
            continue
        want = desired[replica]
        for table in ("grants", "obo"):
            for key in sorted(have[table]):
                if key not in want[table]:
                    removals.append((replica, table, key, _delete(table, replica, have[table][key])))
            for key in sorted(want[table]):
                row = want[table][key]
                if key not in have[table]:
                    added.append((replica, table, key, _put(table, replica, row)))
                elif not same_row(table, have[table][key], row, now):
                    changed.append((replica, table, key, _put(table, replica, row)))
        for key in sorted(have["accounts"]):
            if key not in want["accounts"]:
                account_deletes.append((replica, "accounts", key, _delete("accounts", replica, have["accounts"][key])))
        for key in sorted(want["accounts"]):
            row = want["accounts"][key]
            if key in have["accounts"] and same_row("accounts", have["accounts"][key], row, now):
                continue
            target = disables if not row["enabled"] else enables
            target.append((replica, "accounts", key, _put("accounts", replica, row)))
    ordered = removals + account_deletes + disables + changed + added + enables
    return [item[3] for item in ordered]


# ---- one invocation ----------------------------------------------------------------------------------------


def _referenced_ids(lists: dict[str, list[dict]]) -> set[str]:
    out: set[str] = set()
    for record in lists["accounts"]:
        out.add(record.get("subject_id"))
    for record in lists["exceptions"]:
        out.add(record.get("subject_id"))
    for record in lists["delegations"]:
        out.add(record.get("delegator"))
        out.add(record.get("delegate"))
    for source in ("groups", "legacy_groups"):
        for record in lists[source]:
            out.update(record.get("members") or [])
    for source in ("bindings", "legacy_bindings"):
        for record in lists[source]:
            out.add(record.get("principal"))
    for record in lists["resources"]:
        out.update(record.get("allow_subjects") or [])
    return {x for x in out if isinstance(x, str)}


def _known_from_checkpoint(reply) -> dict[str, set[str]]:
    known = {source: set() for source in policy.TIMED_SOURCES}
    if reply.ok and isinstance(reply.data, dict) and reply.data.get("exists"):
        value = reply.data.get("value")
        if isinstance(value, dict):
            for source in known:
                ids = value.get(source)
                if isinstance(ids, list):
                    known[source] = {x for x in ids if isinstance(x, str)}
    return known


def gather(client, triggers: list[dict]) -> tuple[dict, dict, dict]:
    """Returns `(snapshot, current replica rows, stored known ids)`."""
    queries = [{"op": "sources.list", "args": {"source": source}} for source in SOURCES]
    queries.append({"op": "checkpoint.get", "args": {"key": KNOWN_KEY}})
    replica_order = []
    for replica in policy.replica_ids():
        app, region = replica.split("/")
        for table in TABLES:
            queries.append({"op": "replica.read", "args": {"app": app, "region": region, "table": table}})
            replica_order.append((replica, table))
    replies = client.queries(queries)

    lists = {}
    for source, reply in zip(SOURCES, replies[: len(SOURCES)]):
        lists[source] = reply.data["records"] if reply.ok else []
    stored = _known_from_checkpoint(replies[len(SOURCES)])
    current: dict[str, dict | None] = {replica: {} for replica in policy.replica_ids()}
    for (replica, table), reply in zip(replica_order, replies[len(SOURCES) + 1 :]):
        if not reply.ok or current[replica] is None:
            current[replica] = None
        else:
            current[replica][table] = index_rows(table, reply.data["rows"])

    candidates = {source: {r["record_id"] for r in lists[source]} | stored[source] for source in policy.TIMED_SOURCES}
    for source, prefix in (("hr", "P-"), ("services", "S-")):
        candidates[source] |= {x for x in _referenced_ids(lists) if x.startswith(prefix)}
    for trigger in triggers:
        if trigger.get("kind") == "events":
            for event in trigger.get("events", []):
                if event.get("source") in candidates:
                    candidates[event["source"]].add(event["record_id"])
    order = [(source, rid) for source in policy.TIMED_SOURCES for rid in sorted(candidates[source])]
    history_replies = client.queries(
        [{"op": "sources.history", "args": {"source": source, "record_id": rid}} for source, rid in order]
    )
    history: dict[str, dict[str, list[dict]]] = {source: {} for source in policy.TIMED_SOURCES}
    for (source, rid), reply in zip(order, history_replies):
        if reply.ok and reply.data["versions"]:
            history[source][rid] = reply.data["versions"]
    snapshot = dict(lists)
    snapshot["history"] = history
    return snapshot, current, stored


def run_invocation(client, message: dict) -> None:
    now = message["now"]
    snapshot, current, stored = gather(client, message.get("triggers", []))
    commands = plan(policy.desired_rows(snapshot, now), current, now)
    if commands:
        client.commands(commands)
    pending = policy.pending_future(snapshot, now)
    tail = []
    if {source: sorted(stored[source]) for source in policy.TIMED_SOURCES} != pending:
        tail.append({"op": "checkpoint.put", "args": {"key": KNOWN_KEY, "value": pending}})
    tail.append(
        {
            "op": "checkpoint.put",
            "args": {"key": LAST_KEY, "value": {"invocation": message["invocation"], "now": now}},
        }
    )
    client.commands(tail)
    client.done(message["invocation"])
