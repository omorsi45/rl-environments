"""The controller protocol [PROTO-2 to PROTO-5]: strict line parsing, queries, and commands.

Pure functions over a `PlatformState`; the runtime owns the process, the budgets, and the log.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

from meridian.constants import ACTIONS, APPS, REGIONS, REPLICAS, SOURCES
from meridian.replicas import REPLICA_COMMANDS, TABLES
from meridian.state import PlatformState

LINE_LIMIT = 4_194_304  # 4 MiB, not counting the newline [PROTO-2]

LOG_LEVELS = ("debug", "info", "warning", "error")


class ProtocolViolation(Exception):
    """A line the controller wrote breaks a protocol crash rule of [PROTO-2]."""


# --- parsing ----------------------------------------------------------------------------------------------


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _parse_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):  # an exponent that overflows is not a number the platform can record
        raise ValueError(f"{text} is out of range")
    return value


def is_int(value: Any) -> bool:
    """A JSON integer: not a bool, and written without fraction or exponent (floats parse to `float`)."""
    return isinstance(value, int) and not isinstance(value, bool)


def parse_message(line: bytes, invocation: int | None) -> dict[str, Any]:
    """Parse one controller line (without its newline); raise ProtocolViolation under crash rules 1 to 5.

    `invocation` is the number of the open invocation, which a `done` must carry.
    """
    try:
        text = line.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ProtocolViolation("line is not valid UTF-8") from error
    try:
        message = json.loads(text, parse_constant=_reject_constant, parse_float=_parse_float)
    except (ValueError, RecursionError) as error:
        raise ProtocolViolation(f"line is not strict JSON: {error}") from error
    if not isinstance(message, dict):
        raise ProtocolViolation("line is not a JSON object")
    op = message.get("op")
    if not isinstance(op, str) or op not in ("query", "command", "done"):
        raise ProtocolViolation(f"unknown op {op!r}")
    if op == "done":
        if not is_int(message.get("invocation")) or message["invocation"] != invocation:
            raise ProtocolViolation(
                f"done for {message.get('invocation')!r}, open invocation is {invocation}"
            )
    elif not is_int(message.get("id")):
        raise ProtocolViolation(f"{op} id {message.get('id')!r} is not an integer")
    return message


def result_ok(request_id: int, data: Any) -> dict[str, Any]:
    return {"op": "result", "id": request_id, "ok": True, "data": data}


def result_error(request_id: int, error: str) -> dict[str, Any]:
    return {"op": "result", "id": request_id, "ok": False, "error": error}


# --- argument checks --------------------------------------------------------------------------------------


def _is_str(value: Any) -> bool:
    return isinstance(value, str)


def _one_of(*allowed: str):
    return lambda value: isinstance(value, str) and value in allowed


def _args_error(args: Any, spec: dict[str, Any]) -> bool:
    """True when `args` is not an object with exactly the keys of `spec`, each passing its check."""
    if not isinstance(args, dict) or set(args) != set(spec):
        return True
    return not all(check(args[name]) for name, check in spec.items())


_REPLICA_ARGS = {"app": _one_of(*APPS), "region": _one_of(*REGIONS)}

# query op -> argument checks
_QUERIES: dict[str, dict[str, Any]] = {
    "sources.list": {"source": _one_of(*SOURCES)},
    "sources.get": {"source": _one_of(*SOURCES), "record_id": _is_str},
    "sources.history": {"source": _one_of(*SOURCES), "record_id": _is_str},
    "replica.read": {**_REPLICA_ARGS, "table": _one_of(*TABLES)},
    "replica.status": {},
    "checkpoint.get": {"key": _is_str},
    "checkpoint.list": {"prefix": _is_str},
    "catalog.actions": {},
}

# non-replica command op -> argument checks (the seven replica commands are checked by the replica set)
_OTHER_COMMANDS: dict[str, dict[str, Any]] = {
    "checkpoint.put": {"key": _is_str, "value": lambda _value: True},
    "checkpoint.delete": {"key": _is_str},
    "log": {"level": _one_of(*LOG_LEVELS), "message": _is_str},
}


# --- queries ----------------------------------------------------------------------------------------------


def run_query(state: PlatformState, now: int, q: Any) -> tuple[bool, Any]:
    """Answer one query from the state at tick `now`: `(True, data)` or `(False, error)` [PROTO-2, PROTO-4]."""
    if not isinstance(q, dict) or not isinstance(q.get("op"), str):
        return False, "invalid"
    op = q["op"]
    spec = _QUERIES.get(op)
    if spec is None:
        return False, "unknown_query"
    args = q.get("args", {})
    if _args_error(args, spec):
        return False, "invalid"

    if op == "sources.list":
        return True, {"records": list(state.sources.current(args["source"], now).values())}
    if op == "sources.get":
        return True, {"record": state.sources.get(args["source"], args["record_id"], now)}
    if op == "sources.history":
        return True, {"versions": state.sources.history(args["source"], args["record_id"], now)}
    if op == "replica.read":
        replica = state.replicas.get(f"{args['app']}/{args['region']}")
        if not replica.available:
            return False, "unavailable"
        return True, {"rows": replica.read(args["table"])}
    if op == "replica.status":
        return True, {
            "replicas": [
                {"replica": r.replica_id, "app": r.app, "region": r.region, "available": r.available}
                for r in state.replicas
            ]
        }
    if op == "checkpoint.get":
        key = args["key"]
        if key in state.checkpoint:
            return True, {"exists": True, "value": state.checkpoint.get(key)}
        return True, {"exists": False, "value": None}
    if op == "checkpoint.list":
        return True, {"items": state.checkpoint.list(args["prefix"])}
    return True, {  # catalog.actions
        "actions": {app: list(actions) for app, actions in ACTIONS.items()},
        "regions": list(REGIONS),
        "replicas": list(REPLICAS),
    }


# --- commands ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CommandOutcome:
    """The result of one command message, with what the observation log records about it.

    `op` is the command's op when it is a string, else None; `args` is the message's `args` as written
    (`{}` when absent, None when `c` is not an object); `replica` is the replica a replica command names
    when `app` and `region` are catalog values; `chg` is the global change number of an applied replica
    command; `applied_seq` is the value written by an applied `replica.put_meta` with key `applied_seq`.
    """

    ok: bool
    error: str | None
    op: str | None
    args: Any
    replica: str | None = None
    chg: int | None = None
    applied_seq: str | None = None


def _named_replica(args: Any) -> str | None:
    if isinstance(args, dict):
        app, region = args.get("app"), args.get("region")
        if isinstance(app, str) and isinstance(region, str) and app in APPS and region in REGIONS:
            return f"{app}/{region}"
    return None


def names_replica(c: Any, replica_id: str) -> bool:
    """True when `c` is a replica command naming `replica_id` ([PROTO-7]'s definition, valid or not)."""
    if not isinstance(c, dict) or not isinstance(c.get("op"), str) or c["op"] not in REPLICA_COMMANDS:
        return False
    args = c.get("args")
    return isinstance(args, dict) and f"{args.get('app')}/{args.get('region')}" == replica_id


def execute_command(state: PlatformState, c: Any) -> CommandOutcome:
    """Validate and apply one command [PROTO-2 error order, PROTO-5]; a refused command has no effect."""
    if not isinstance(c, dict):
        return CommandOutcome(False, "invalid", None, None)
    op = c.get("op")
    args = c.get("args", {})
    if not isinstance(op, str):
        return CommandOutcome(False, "invalid", None, args)

    if op in REPLICA_COMMANDS:
        replica = _named_replica(args)
        ok, error = state.replicas.apply(op, args)
        if not ok:
            return CommandOutcome(False, error, op, args, replica)
        chg = state.next_chg
        state.next_chg += 1
        applied = args["value"] if op == "replica.put_meta" and args["key"] == "applied_seq" else None
        return CommandOutcome(True, None, op, args, replica, chg, applied)

    spec = _OTHER_COMMANDS.get(op)
    if spec is None:
        return CommandOutcome(False, "unknown_command", op, args)
    if _args_error(args, spec):
        return CommandOutcome(False, "invalid", op, args)
    if op == "checkpoint.put":
        ok, error = state.checkpoint.put(args["key"], args["value"])
        return CommandOutcome(ok, error, op, args)
    if op == "checkpoint.delete":
        state.checkpoint.delete(args["key"])
    return CommandOutcome(True, None, op, args)  # checkpoint.delete and log
