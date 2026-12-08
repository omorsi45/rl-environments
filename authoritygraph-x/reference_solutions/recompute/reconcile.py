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


def _min_end(first: int | None, second: int | None) -> int | None:
    """The earlier of two `valid_until` values, where None never ends."""
    if first is None:
        return second
    if second is None:
        return first
    return min(first, second)


def _shared_rows(have: dict, want: dict, old: str, new: str, shadow: str, now: int) -> list[tuple[str, dict]]:
    """The rows, under the subject `shadow`, of every tuple that is allowed both on the old path of a relinked account
    (`old`'s rows in `have`) and on its new path (`new`'s rows in `want`), each valid exactly where both are."""
    out: list[tuple[str, dict]] = []
    for key in sorted(have["grants"]):
        if key[0] != old or (new, key[1], key[2]) not in want["grants"]:
            continue
        first, second = have["grants"][key], want["grants"][(new, key[1], key[2])]
        start = max(first["valid_from"], second["valid_from"])
        end = _min_end(first["valid_until"], second["valid_until"])
        if end is None or end > max(start, now):
            out.append(("grants", {**first, "subject_id": shadow, "valid_from": start, "valid_until": end}))
    for key in sorted(have["obo"]):
        if key[0] != old or (new, *key[1:]) not in want["obo"]:
            continue
        first, second = have["obo"][key], want["obo"][(new, *key[1:])]
        start = max(first["valid_from"], second["valid_from"])
        end = _min_end(first["valid_until"], second["valid_until"])
        if end is None or end > max(start, now):
            out.append(("obo", {**first, "actor_id": shadow, "valid_from": start, "valid_until": end}))
    return out


def shadow_subject(account_id: str, invocation: int) -> str:
    """The temporary subject an account is parked on while it moves between two subjects. It starts with `~`, so
    it is neither a person nor a service, and it names the account and the invocation, so no two collide."""
    return f"~shadow:{account_id}:{invocation}"


def _unused_shadow(account_id: str, invocation: int, have: dict, taken: set[str]) -> str:
    """The shadow subject of this account and invocation, with a counter appended until no row or account of the
    replica uses it: a leftover shadow of a repeated invocation number must not be mistaken for this one."""
    used = {key[0] for key in have["grants"]} | {key[0] for key in have["obo"]} | taken
    used |= {row["subject_id"] for row in have["accounts"].values()}
    base = shadow_subject(account_id, invocation)
    name, counter = base, 0
    while name in used:
        counter += 1
        name = f"{base}~{counter}"
    return name


def plan(desired: dict, current: dict, now: int, invocation: int = 0) -> list[dict]:
    """The commands that make each available replica match `desired`, in an order in which every prefix is safe: after
    any prefix (a crash can follow any command), every tuple's decision at `now` and the ticks after it is its
    decision before the commands or the one after them [PROTO-7], [TIME-1], [TEMP-2].

    Puts never remove access (a wanted row is valid from `now` on and never ends) and deletes only remove it, so
    the order is: removals first, additions next, and each changed row is one atomic put. The one operation that
    both removes and adds access is relinking an enabled account to another subject: whatever rows are in place
    while the account is linked to one subject or the other can give it access that neither state gives, and
    subjects shared by several accounts can make every direct order unsafe. So a relinked account is parked on a
    shadow subject that holds only the rows both paths agree on:

    1. delete the accounts that are gone and disable the accounts that must be disabled;
    2. for each relinked account: put the shadow rows, then link the account to the shadow subject (or, when the
       paths share nothing, disable it);
    3. delete the grants and obo rows nobody should hold;
    4. put the rows that behave differently from now on, then the rows that are missing;
    5. put every other account row: new accounts, enabling, and the relink from the shadow subject to the final one;
    6. delete the shadow rows.

    A shadow link left by a crash is an ordinary relink for the next call and its rows are ordinary stale rows. A
    shadow id that the replica already uses (a leftover of a repeated invocation number) gets a counter appended, so
    a new shadow never shares rows with a leftover one, and no delete touches a row of a shadow put in this plan.
    `current[replica]` is `{table: {key: row}}`, or None for a replica that is unavailable (nothing is written).
    """
    account_deletes: list[dict] = []
    disables: list[dict] = []
    shadow_puts: list[dict] = []
    shadow_links: list[dict] = []
    deletes: list[dict] = []
    changed: list[dict] = []
    added: list[dict] = []
    finals: list[dict] = []
    shadow_deletes: list[dict] = []
    for replica in sorted(desired):
        have = current.get(replica)
        if have is None:
            continue
        want = desired[replica]
        shadows: set[str] = set()  # chosen first: a delete must never touch a row of a shadow put in this plan
        for key in sorted(have["accounts"]):
            if key not in want["accounts"]:
                account_deletes.append(_delete("accounts", replica, have["accounts"][key]))
        for key in sorted(want["accounts"]):
            row, old = want["accounts"][key], have["accounts"].get(key)
            if old is not None and same_row("accounts", old, row, now):
                continue
            if not row["enabled"]:
                disables.append(_put("accounts", replica, row))
            elif old is None or not old["enabled"] or old["subject_id"] == row["subject_id"]:
                finals.append(_put("accounts", replica, row))
            else:
                shadow = _unused_shadow(key, invocation, have, shadows)
                shadows.add(shadow)
                shared = _shared_rows(have, want, old["subject_id"], row["subject_id"], shadow, now)
                if shared:
                    for table, shadow_row in shared:
                        shadow_puts.append(_put(table, replica, shadow_row))
                        shadow_deletes.append(_delete(table, replica, shadow_row))
                    shadow_links.append(_put("accounts", replica, {**row, "subject_id": shadow}))
                else:
                    disables.append(_put("accounts", replica, {**row, "enabled": False}))
                finals.append(_put("accounts", replica, row))
        for table in ("grants", "obo"):
            for key in sorted(have[table]):
                if key not in want[table] and key[0] not in shadows:
                    deletes.append(_delete(table, replica, have[table][key]))
            for key in sorted(want[table]):
                row = want[table][key]
                if key not in have[table]:
                    added.append(_put(table, replica, row))
                elif not same_row(table, have[table][key], row, now):
                    changed.append(_put(table, replica, row))
    return (
        account_deletes + disables + shadow_puts + shadow_links + deletes + changed + added + finals + shadow_deletes
    )


# ---- one invocation ----------------------------------------------------------------------------------------


def gather(client) -> tuple[dict, dict]:
    """Returns `(snapshot, current replica rows)`: every source as `sources.list` shows it now, and the three tables
    of every available replica (None for a replica in an outage)."""
    queries = [{"op": "sources.list", "args": {"source": source}} for source in SOURCES]
    replica_order = []
    for replica in policy.replica_ids():
        app, region = replica.split("/")
        for table in TABLES:
            queries.append({"op": "replica.read", "args": {"app": app, "region": region, "table": table}})
            replica_order.append((replica, table))
    replies = client.queries(queries)

    snapshot = {}
    for source, reply in zip(SOURCES, replies[: len(SOURCES)]):
        snapshot[source] = reply.data["records"] if reply.ok else []
    current: dict[str, dict | None] = {replica: {} for replica in policy.replica_ids()}
    for (replica, table), reply in zip(replica_order, replies[len(SOURCES) :]):
        if not reply.ok or current[replica] is None:
            current[replica] = None
        else:
            current[replica][table] = index_rows(table, reply.data["rows"])
    return snapshot, current


def run_invocation(client, message: dict) -> None:
    now = message["now"]
    snapshot, current = gather(client)
    commands = plan(policy.desired_rows(snapshot, now), current, now, invocation=message["invocation"])
    failed = 0
    if commands:
        failed = sum(1 for reply in client.commands(commands) if not reply.ok)
    tail = [
        {
            "op": "checkpoint.put",
            "args": {"key": LAST_KEY, "value": {"invocation": message["invocation"], "now": now}},
        }
    ]
    if failed:
        tail.append(
            {
                "op": "log",
                "args": {"level": "warning", "message": f"{failed} of {len(commands)} replica commands failed"},
            }
        )
    client.commands(tail)
    client.done(message["invocation"])
