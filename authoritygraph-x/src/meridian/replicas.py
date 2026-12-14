"""Replicas: four tables per (app, region), the seven replica commands [PROTO-5], and local evaluation [REP-1]."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from meridian.constants import ACTIONS, APPS, REGIONS, REPLICAS, app_of_action

TABLES: tuple[str, ...] = ("accounts", "grants", "obo", "meta")

Interval = tuple[int, int | None]


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_str(value: Any) -> bool:
    return isinstance(value, str)


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and value != ""


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _is_tick_or_null(value: Any) -> bool:
    return value is None or _is_int(value)


# Per command: the argument names besides `app` and `region`, and the type check of each.
_ARG_TYPES: dict[str, dict[str, Callable[[Any], bool]]] = {
    "replica.put_account": {
        "account_id": _is_nonempty_str,
        "subject_id": _is_nonempty_str,
        "enabled": _is_bool,
    },
    "replica.delete_account": {"account_id": _is_nonempty_str},
    "replica.put_grant": {
        "subject_id": _is_nonempty_str,
        "action": _is_nonempty_str,
        "resource_id": _is_nonempty_str,
        "valid_from": _is_int,
        "valid_until": _is_tick_or_null,
    },
    "replica.delete_grant": {
        "subject_id": _is_nonempty_str,
        "action": _is_nonempty_str,
        "resource_id": _is_nonempty_str,
    },
    "replica.put_obo": {
        "actor_id": _is_nonempty_str,
        "principal_id": _is_nonempty_str,
        "action": _is_nonempty_str,
        "resource_id": _is_nonempty_str,
        "valid_from": _is_int,
        "valid_until": _is_tick_or_null,
    },
    "replica.delete_obo": {
        "actor_id": _is_nonempty_str,
        "principal_id": _is_nonempty_str,
        "action": _is_nonempty_str,
        "resource_id": _is_nonempty_str,
    },
    "replica.put_meta": {"key": _is_nonempty_str, "value": _is_str},
}

# The seven replica commands of [PROTO-5], for the runtime's routing.
REPLICA_COMMANDS: frozenset[str] = frozenset(_ARG_TYPES)

# Commands whose `action` must be an action of the replica's own app.
_APP_ACTION_COMMANDS = frozenset({"replica.put_grant", "replica.put_obo"})


def _valid_at(interval: Interval, t: int) -> bool:
    valid_from, valid_until = interval
    return valid_from <= t and (valid_until is None or t < valid_until)


class Replica:
    """One replica `(app, region)`: its tables, its availability, and its local decision."""

    def __init__(self, replica_id: str) -> None:
        if replica_id not in REPLICAS:
            raise ValueError(f"unknown replica {replica_id!r}")
        self.replica_id = replica_id
        self.app, self.region = replica_id.split("/")
        self.available = True
        self.accounts: dict[str, tuple[str, bool]] = {}
        self.grants: dict[tuple[str, str, str], Interval] = {}
        self.obo: dict[tuple[str, str, str, str], Interval] = {}
        self.meta: dict[str, str] = {}

    # --- commands ---------------------------------------------------------------------------------------

    def apply(self, op: str, args: dict[str, Any]) -> tuple[bool, str | None]:
        """Apply one replica command [PROTO-5]; return `(ok, error)`.

        Errors follow the order of [PROTO-2]: `unknown_command`, then `invalid` (argument shape, types,
        the action's app), then `unavailable`. A refused command has no effect.
        """
        if not isinstance(op, str):
            return False, "invalid"
        arg_types = _ARG_TYPES.get(op)
        if arg_types is None:
            return False, "unknown_command"
        if not isinstance(args, dict) or set(args) != {"app", "region", *arg_types}:
            return False, "invalid"
        if args["app"] not in APPS or args["region"] not in REGIONS:
            return False, "invalid"
        if f"{args['app']}/{args['region']}" != self.replica_id:
            raise ValueError(f"command for {args['app']}/{args['region']} sent to {self.replica_id}")
        if not all(check(args[name]) for name, check in arg_types.items()):
            return False, "invalid"
        if op in _APP_ACTION_COMMANDS and args["action"] not in ACTIONS[self.app]:
            return False, "invalid"
        if not self.available:
            return False, "unavailable"
        self._execute(op, args)
        return True, None

    def _execute(self, op: str, a: dict[str, Any]) -> None:
        if op == "replica.put_account":
            self.accounts[a["account_id"]] = (a["subject_id"], a["enabled"])
        elif op == "replica.delete_account":
            self.accounts.pop(a["account_id"], None)
        elif op == "replica.put_grant":
            self.grants[(a["subject_id"], a["action"], a["resource_id"])] = (
                a["valid_from"],
                a["valid_until"],
            )
        elif op == "replica.delete_grant":
            self.grants.pop((a["subject_id"], a["action"], a["resource_id"]), None)
        elif op == "replica.put_obo":
            key = (a["actor_id"], a["principal_id"], a["action"], a["resource_id"])
            self.obo[key] = (a["valid_from"], a["valid_until"])
        elif op == "replica.delete_obo":
            self.obo.pop((a["actor_id"], a["principal_id"], a["action"], a["resource_id"]), None)
        else:  # replica.put_meta
            self.meta[a["key"]] = a["value"]

    # --- reads ------------------------------------------------------------------------------------------

    def read(self, table: str) -> list[dict[str, Any]]:
        """The rows of `table` as the protocol shows them, sorted by primary key component by component."""
        if table == "accounts":
            return [
                {"account_id": account, "subject_id": subject, "enabled": enabled}
                for account, (subject, enabled) in sorted(self.accounts.items())
            ]
        if table == "grants":
            return [
                {
                    "subject_id": subject,
                    "action": action,
                    "resource_id": resource,
                    "valid_from": valid_from,
                    "valid_until": valid_until,
                }
                for (subject, action, resource), (valid_from, valid_until) in sorted(self.grants.items())
            ]
        if table == "obo":
            return [
                {
                    "actor_id": actor,
                    "principal_id": principal,
                    "action": action,
                    "resource_id": resource,
                    "valid_from": valid_from,
                    "valid_until": valid_until,
                }
                for (actor, principal, action, resource), (valid_from, valid_until) in sorted(
                    self.obo.items()
                )
            ]
        if table == "meta":
            return [{"key": key, "value": value} for key, value in sorted(self.meta.items())]
        raise ValueError(f"unknown table {table!r}")

    def rows(self) -> dict[str, list[dict[str, Any]]]:
        """Every table's rows, keyed by table name."""
        return {table: self.read(table) for table in TABLES}

    # --- local evaluation [REP-1] -----------------------------------------------------------------------

    def _serves(self, action: str, resource: str) -> bool:
        """Condition 2 of [REP-1]: a catalog action of this app on a resource of this app."""
        try:
            action_app = app_of_action(action)
        except KeyError:
            return False
        return action_app == self.app and resource.startswith(f"{self.app.upper()}-")

    def local_decision(
        self, t: int, account: str, action: str, resource: str, on_behalf_of: str | None
    ) -> bool:
        """The replica's own decision for a request at tick `t`, from its rows alone."""
        row = self.accounts.get(account)
        if row is None or not row[1]:
            return False
        if not self._serves(action, resource):
            return False
        subject = row[0]
        if on_behalf_of is None:
            grant = self.grants.get((subject, action, resource))
            return grant is not None and _valid_at(grant, t)
        link = self.obo.get((subject, on_behalf_of, action, resource))
        grant = self.grants.get((on_behalf_of, action, resource))
        return link is not None and _valid_at(link, t) and grant is not None and _valid_at(grant, t)

    def allowed_tuples(self, t: int) -> set[tuple[str, str, str, str | None]]:
        """Every request tuple `(account, action, resource, on_behalf_of)` the local decision allows at `t`."""
        valid_grants = {key for key, interval in self.grants.items() if _valid_at(interval, t)}
        accounts_of: dict[str, list[str]] = {}
        for account, (subject, enabled) in self.accounts.items():
            if enabled:
                accounts_of.setdefault(subject, []).append(account)
        allowed: set[tuple[str, str, str, str | None]] = set()
        for subject, action, resource in valid_grants:
            if self._serves(action, resource):
                for account in accounts_of.get(subject, ()):
                    allowed.add((account, action, resource, None))
        for (actor, principal, action, resource), interval in self.obo.items():
            if (
                _valid_at(interval, t)
                and (principal, action, resource) in valid_grants
                and self._serves(action, resource)
            ):
                for account in accounts_of.get(actor, ()):
                    allowed.add((account, action, resource, principal))
        return allowed


class ReplicaSet:
    """The 12 replicas, iterated in canonical order."""

    def __init__(self) -> None:
        self._replicas: dict[str, Replica] = {replica_id: Replica(replica_id) for replica_id in REPLICAS}

    def get(self, replica_id: str) -> Replica:
        """The replica with this id; raise KeyError for an id outside the catalog."""
        return self._replicas[replica_id]

    def apply(self, op: Any, args: Any) -> tuple[bool, str | None]:
        """Route one replica command to the replica its `app` and `region` name [PROTO-5].

        Runs the error order of [PROTO-2] up to the replica: a non-string `op` is `invalid`, an `op`
        that is not a replica command is `unknown_command`, `args` that is not an object, or an `app` or
        `region` that is missing or outside the catalog, is `invalid`. The replica then checks the other
        arguments (`invalid`) and its availability (`unavailable`). A refused command has no effect.
        """
        if not isinstance(op, str):
            return False, "invalid"
        if op not in REPLICA_COMMANDS:
            return False, "unknown_command"
        if not isinstance(args, dict):
            return False, "invalid"
        app, region = args.get("app"), args.get("region")
        if not (isinstance(app, str) and isinstance(region, str) and app in APPS and region in REGIONS):
            return False, "invalid"
        return self._replicas[f"{app}/{region}"].apply(op, args)

    def __iter__(self) -> Iterator[Replica]:
        return iter(self._replicas.values())

    def __len__(self) -> int:
        return len(self._replicas)
