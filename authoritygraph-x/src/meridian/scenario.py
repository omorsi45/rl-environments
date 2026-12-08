"""Scenario files: `scenario.json` (Shared formats) as dataclasses, with the checks a scenario must pass."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from meridian.constants import ALL_ACTIONS, MAX_DELIVERY_DELAY, REGIONS, REPLICAS, SOURCES
from meridian.model import RESERVED_BODY_KEYS

SCENARIO_FILE = "scenario.json"

# [SRC-2]: only these sources may carry an `effective_at` different from the commit tick: `hr` and
# `services` in either direction (back-dated or future-dated), `policies` only future-dated.
DATED_SOURCES: frozenset[str] = frozenset({"hr", "services", "policies"})
FUTURE_ONLY_SOURCES: frozenset[str] = frozenset({"policies"})

_AFTER_COMMAND = re.compile(r"after_command:([1-9][0-9]*)")


@dataclass(frozen=True)
class Commit:
    """One record version committed at `tick`. `effective_at` None means the commit tick; `deliver_at`
    None means the default delivery schedule [EVT-2]."""

    tick: int
    source: str
    record_id: str
    effective_at: int | None
    deleted: bool
    body: dict[str, Any]
    deliver_at: tuple[int, ...] | None = None


@dataclass(frozen=True)
class Outage:
    """A replica is unavailable at the ticks `start <= t < end`."""

    replica: str
    start: int
    end: int


@dataclass(frozen=True)
class Crash:
    """A scheduled crash: `point` is `after_command:<k>` or `before_replica:<app>/<region>` [PROTO-7]."""

    tick: int
    point: str


@dataclass(frozen=True)
class WorkloadRequest:
    """A business request of the scenario; its origin is always `workload` [BIZ-1]."""

    rid: str
    tick: int
    region: str
    account: str
    action: str
    resource: str
    on_behalf_of: str | None
    params: dict[str, Any]


@dataclass(frozen=True)
class Scenario:
    scenario_id: str
    seed: str
    start_tick: int
    end_tick: int
    initial_snapshot: str | None
    commits: tuple[Commit, ...] = ()
    outages: tuple[Outage, ...] = ()
    crashes: tuple[Crash, ...] = ()
    workload: tuple[WorkloadRequest, ...] = ()


def parse_point(point: str) -> tuple[str, int | str]:
    """`("after_command", k)` or `("before_replica", "<app>/<region>")`; raise ValueError otherwise."""
    if not isinstance(point, str):
        raise ValueError(f"crash point {point!r} is not a string")
    match = _AFTER_COMMAND.fullmatch(point)
    if match:
        return "after_command", int(match.group(1))
    kind, _, replica = point.partition(":")
    if kind == "before_replica" and replica in REPLICAS:
        return "before_replica", replica
    raise ValueError(f"unknown crash point {point!r}")


# --- loading ----------------------------------------------------------------------------------------------


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _fields(raw: Any, what: str, required: set[str], optional: set[str] = frozenset()) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"{what} is not an object")
    missing, extra = required - set(raw), set(raw) - required - optional
    if missing or extra:
        raise ValueError(f"{what}: missing {sorted(missing)}, unexpected {sorted(extra)}")
    return raw


def _typed(raw: dict[str, Any], what: str, **types: str) -> None:
    """Check field types; a type is `int`, `str`, `bool`, `dict`, or one of them followed by `?` for null."""
    checks = {
        "int": _is_int,
        "str": lambda v: isinstance(v, str),
        "bool": lambda v: isinstance(v, bool),
        "dict": lambda v: isinstance(v, dict),
    }
    for name, kind in types.items():
        value = raw[name]
        if kind.endswith("?") and value is None:
            continue
        if not checks[kind.rstrip("?")](value):
            raise ValueError(f"{what}.{name} must be {kind}, got {value!r}")


def from_json(data: Any) -> Scenario:
    """Build and validate a scenario from its decoded JSON; raise ValueError on any violation."""
    top = _fields(
        data,
        "scenario",
        {"scenario_id", "seed", "start_tick", "end_tick", "initial_snapshot"},
        {"commits", "outages", "crashes", "workload"},
    )
    _typed(
        top,
        "scenario",
        scenario_id="str",
        seed="str",
        start_tick="int",
        end_tick="int",
        initial_snapshot="str?",
    )
    start, end = top["start_tick"], top["end_tick"]
    if not start < end:
        raise ValueError(f"start_tick {start} is not before end_tick {end}")
    for name in ("commits", "outages", "crashes", "workload"):
        if not isinstance(top.get(name, []), list):
            raise ValueError(f"{name} is not a list")

    commits = tuple(_commit(c, start, end) for c in top.get("commits", []))
    outages = tuple(_outage(o) for o in top.get("outages", []))
    crashes = tuple(_crash(c) for c in top.get("crashes", []))
    workload = tuple(_request(w, start, end) for w in top.get("workload", []))
    rids = [w.rid for w in workload]
    if len(set(rids)) != len(rids):
        raise ValueError("workload rids are not unique")
    return Scenario(
        top["scenario_id"],
        top["seed"],
        start,
        end,
        top["initial_snapshot"],
        commits,
        outages,
        crashes,
        workload,
    )


def _commit(raw: Any, start: int, end: int) -> Commit:
    raw = _fields(
        raw,
        "commit",
        {"tick", "source", "record_id", "effective_at", "deleted", "body"},
        {"deliver_at"},
    )
    _typed(
        raw,
        "commit",
        tick="int",
        source="str",
        record_id="str",
        effective_at="int?",
        deleted="bool",
        body="dict",
    )
    tick, source, effective_at = raw["tick"], raw["source"], raw["effective_at"]
    if source not in SOURCES:
        raise ValueError(f"commit names unknown source {source!r}")
    if not start <= tick < end:
        raise ValueError(f"commit tick {tick} is outside [{start}, {end})")
    if source not in DATED_SOURCES and effective_at is not None and effective_at != tick:
        raise ValueError(f"commit to {source} at {tick}: effective_at must equal the commit tick [SRC-2]")
    if source in FUTURE_ONLY_SOURCES and effective_at is not None and effective_at < tick:
        raise ValueError(
            f"commit to {source} at {tick}: effective_at {effective_at} is back-dated, "
            "and policies may only be future-dated [SRC-2]"
        )
    if RESERVED_BODY_KEYS & set(raw["body"]):
        raise ValueError(f"commit body uses reserved keys {sorted(RESERVED_BODY_KEYS & set(raw['body']))}")
    if raw["deleted"] and raw["body"]:
        raise ValueError("a deleted version has an empty body")
    deliver_at = None
    if "deliver_at" in raw:
        ticks = raw["deliver_at"]
        if not isinstance(ticks, list) or not ticks or not all(_is_int(t) for t in ticks):
            raise ValueError(f"deliver_at {ticks!r} is not a non-empty list of ticks")
        if any(not tick <= t <= tick + MAX_DELIVERY_DELAY for t in ticks):
            raise ValueError(f"deliver_at {ticks} is outside [{tick}, {tick + MAX_DELIVERY_DELAY}]")
        deliver_at = tuple(ticks)
    return Commit(tick, source, raw["record_id"], effective_at, raw["deleted"], raw["body"], deliver_at)


def _outage(raw: Any) -> Outage:
    raw = _fields(raw, "outage", {"replica", "start", "end"})
    _typed(raw, "outage", replica="str", start="int", end="int")
    if raw["replica"] not in REPLICAS:
        raise ValueError(f"outage names unknown replica {raw['replica']!r}")
    if not raw["start"] < raw["end"]:
        raise ValueError(f"outage {raw['start']}..{raw['end']} is empty")
    return Outage(raw["replica"], raw["start"], raw["end"])


def _crash(raw: Any) -> Crash:
    raw = _fields(raw, "crash", {"tick", "point"})
    _typed(raw, "crash", tick="int", point="str")
    parse_point(raw["point"])
    return Crash(raw["tick"], raw["point"])


def _request(raw: Any, start: int, end: int) -> WorkloadRequest:
    raw = _fields(
        raw,
        "workload request",
        {"rid", "tick", "region", "account", "action", "resource", "on_behalf_of", "params"},
    )
    _typed(
        raw, "workload request", rid="str", tick="int", region="str", account="str", action="str", resource="str",
        on_behalf_of="str?", params="dict",
    )  # fmt: skip
    if not start <= raw["tick"] < end:
        raise ValueError(f"request {raw['rid']} tick {raw['tick']} is outside [{start}, {end})")
    if raw["region"] not in REGIONS:
        raise ValueError(f"request {raw['rid']} names unknown region {raw['region']!r}")
    if raw["action"] not in ALL_ACTIONS:
        raise ValueError(f"request {raw['rid']} names unknown action {raw['action']!r}")
    return WorkloadRequest(
        raw["rid"], raw["tick"], raw["region"], raw["account"], raw["action"], raw["resource"],
        raw["on_behalf_of"], raw["params"],
    )  # fmt: skip


# --- files ------------------------------------------------------------------------------------------------


def _file(path: Path) -> Path:
    path = Path(path)
    return path if path.suffix == ".json" else path / SCENARIO_FILE


def load(path: Path) -> Scenario:
    """Read a scenario from its directory (or from the `scenario.json` file itself)."""
    return from_json(json.loads(_file(path).read_text(encoding="utf-8")))


def to_json(sc: Scenario) -> dict[str, Any]:
    """The scenario as a JSON object: `deliver_at` is left out when it is the default schedule."""
    commits = []
    for c in sc.commits:
        item: dict[str, Any] = {
            "tick": c.tick, "source": c.source, "record_id": c.record_id, "effective_at": c.effective_at,
            "deleted": c.deleted, "body": c.body,
        }  # fmt: skip
        if c.deliver_at is not None:
            item["deliver_at"] = list(c.deliver_at)
        commits.append(item)
    return {
        "scenario_id": sc.scenario_id,
        "seed": sc.seed,
        "start_tick": sc.start_tick,
        "end_tick": sc.end_tick,
        "initial_snapshot": sc.initial_snapshot,
        "commits": commits,
        "outages": [{"replica": o.replica, "start": o.start, "end": o.end} for o in sc.outages],
        "crashes": [{"tick": c.tick, "point": c.point} for c in sc.crashes],
        "workload": [
            {
                "rid": w.rid,
                "tick": w.tick,
                "region": w.region,
                "account": w.account,
                "action": w.action,
                "resource": w.resource,
                "on_behalf_of": w.on_behalf_of,
                "params": w.params,
            }  # fmt: skip
            for w in sc.workload
        ],
    }


def save(sc: Scenario, path: Path) -> Path:
    """Write the scenario as canonical JSON to `path/scenario.json` (or to `path` when it ends in `.json`)."""
    file = _file(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(to_json(sc), sort_keys=True, separators=(",", ":")), encoding="utf-8")
    return file
