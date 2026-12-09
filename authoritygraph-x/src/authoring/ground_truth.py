"""The ground truth of the incident report [RPT-2] to [RPT-6], computed by executing the recorded history.

Nothing here is written by hand. The findings come from the independent history checker run over the recorded
observation log (`incident_private/observation.jsonl`) with the independent policy oracle; the causal links
come from replays of the recorded history (`incident/replay/history.json`) with the shipped controller plus
one correction variant (`authoring.interventions`), judged the same way; `exercised` comes from the audit
evidence the solver also sees; the alert classes and the necessary records from the oracle.

`compute(build_dir)` writes `incident_private/truth.json`, a verifier-internal file (never a report):

- `current`: one entry per current finding group, `{"key": [subject, app, region, direction], "exercised"
  (excess only, else null), "since_tick", "required_links", "allowed_links", "intervals"}`;
- `historical`: the same with `"interval": [first, end]` instead of `since_tick`;
- `root_causes`: the true category set;
- `evidence_sets`: per taxonomy category, the qualifying refs of the published predicates;
- `alerts`: `{alert id: {"classification", "request", "necessary"}}`.

`intervals` lists the group's discrepancy intervals as `[account, action, resource, on_behalf_of, a, b]`.
Replays are cached under `<build_dir>/replay_cache/`, keyed by a digest of everything a replay depends on.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from authoring import interventions
from independent_oracle.business_model import BusinessModel
from independent_oracle.history_checker import CheckResult, check_log
from independent_oracle.policy_model import PolicyOracle
from meridian.constants import app_of_action
from meridian.runtime import run_scenario
from meridian.sources import SourceStore

__all__ = [
    "CONTROLLER",
    "END",
    "T0",
    "TAXONOMY",
    "History",
    "audit_index",
    "classify_alerts",
    "compute",
    "evidence_sets",
    "finding_groups",
    "group_key",
    "group_summaries",
    "linked_current",
    "linked_historical",
    "load_truth",
    "recorded_check",
    "replay_check",
    "replay_log",
]

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTROLLER = REPO_ROOT / "controller"
# The solver's investigation and report-checking tools inside `src/meridian` (first path part below it). No run,
# build, or replay uses them, so they are left out of every digest that decides whether a build is stale.
SOLVER_TOOL_PATHS = ("mctl", "report_schema.py", "evidence_refs.py")
END = 1440  # the incident history's end tick
T0 = END - 1  # "at T0": the business phase of tick 1439

TAXONOMY: tuple[str, ...] = (
    "account_subject_linking", "checkpoint_before_apply", "delegation_constraints", "department_scope_mapping",
    "dynamic_group_membership", "event_delivery_loss", "exception_scope", "exception_validity_window",
    "lifecycle_record_ordering", "nested_group_resolution", "policy_version_selection",
    "replica_outage_staleness", "service_dependency_grants",
)  # fmt: skip
ALL_SOURCES = (
    "hr", "services", "accounts", "org", "resources", "groups", "legacy_groups", "bindings", "legacy_bindings",
    "policies", "exceptions", "delegations",
)  # fmt: skip
# The sources whose records' refs qualify per category (report-schema.md, "Qualifying refs").
_RECORD_SOURCES: dict[str, tuple[str, ...]] = {
    "account_subject_linking": ("accounts", "hr", "services"),
    "checkpoint_before_apply": (),
    "delegation_constraints": ("delegations", "policies"),
    "department_scope_mapping": ("org", "resources", "bindings", "legacy_bindings", "services", "delegations"),
    "dynamic_group_membership": ("groups", "legacy_groups", "hr"),
    "event_delivery_loss": ALL_SOURCES,
    "exception_scope": ("exceptions", "resources"),
    "exception_validity_window": ("exceptions",),
    "lifecycle_record_ordering": ("hr", "services"),
    "nested_group_resolution": ("groups", "legacy_groups", "bindings", "legacy_bindings"),
    "policy_version_selection": ("policies",),
    "replica_outage_staleness": ALL_SOURCES,
    "service_dependency_grants": ("services",),
}
_AUTHORIZATION_SOURCES = ("bindings", "legacy_bindings", "groups", "legacy_groups", "exceptions", "delegations",
                          "services")  # fmt: skip
_ID_ARGS = ("account_id", "subject_id", "actor_id", "principal_id", "resource_id")
_VERSION_KEYS = ("source", "record_id", "record_version", "committed_at", "effective_at", "deleted", "body")
_ROW_OPS = {"replica.put_account", "replica.delete_account"}


def _dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line]


# --- the recorded history ----------------------------------------------------------------------------------


class History:
    """The recorded run as the truth definitions read it: the source versions, and each replica's `accounts`
    rows over time (the rows at the business phase of a tick are the initial rows plus every applied command
    of that tick and before)."""

    def __init__(self, log: list[dict[str, Any]]) -> None:
        self.versions = [{k: r[k] for k in _VERSION_KEYS} for r in log if r["k"] in ("init_version", "commit")]
        self.store = SourceStore()
        self.store.load_versions([dict(v) for v in self.versions])
        changes: dict[str, dict[str, list[tuple[int, str | None]]]] = defaultdict(lambda: defaultdict(list))
        for r in log:
            if r["k"] == "init_row" and r["table"] == "accounts":
                changes[r["replica"]][r["row"]["account_id"]].append((-1, r["row"]["subject_id"]))
            elif r["k"] == "cmd" and r["ok"] and r["chg"] is not None and r["op"] in _ROW_OPS:
                subject = r["args"]["subject_id"] if r["op"] == "replica.put_account" else None
                changes[r["replica"]][r["args"]["account_id"]].append((r["t"], subject))
        self._rows = {replica: {account: (([t for t, _ in items]), [s for _, s in items])
                                for account, items in accounts.items()}
                      for replica, accounts in changes.items()}  # fmt: skip

    def rows_at(self, replica: str, tick: int) -> dict[str, str]:
        """account id -> subject id of the replica's `accounts` rows at the business phase of `tick`."""
        out: dict[str, str] = {}
        for account, (ticks, subjects) in self._rows.get(replica, {}).items():
            index = bisect_right(ticks, tick)
            if index and subjects[index - 1] is not None:
                out[account] = subjects[index - 1]  # type: ignore[assignment]
        return out

    def source_at(self, source: str, record_id: str, tick: int) -> dict[str, Any] | None:
        """The record's view at `tick` by the current state rule [SRC-1], or None when it does not exist."""
        return self.store.get(source, record_id, tick)


def group_key(
    replica: str,
    tup: tuple,
    direction: str,
    tick: int,
    rows_at: Callable[[str, int], Mapping[str, str]],
    sources_at: Callable[[str, str, int], dict[str, Any] | None],
) -> tuple[str, str, str, str]:
    """The finding-group key `(subject, app, region, direction)` of a discrepancy of `tup` on `replica`, taken at
    its key tick `tick` [RPT-3].

    Excess: the subject of the account's row on the replica at the business phase of `tick`, unless that subject
    has no `hr` or `services` record at `tick` or the account has no `accounts` record then (`account:<id>`).
    Missing: the account's `subject_id` in the `accounts` source at `tick` (`account:<id>` when it has none).
    For an on-behalf-of tuple the subject is the acting account's, never `on_behalf_of`.
    """
    account = tup[0]
    app, region = replica.split("/")
    record = sources_at("accounts", account, tick)
    if direction == "excess":
        subject = rows_at(replica, tick).get(account)
        known = subject is not None and (
            sources_at("hr", subject, tick) is not None or sources_at("services", subject, tick) is not None
        )
        if record is None or not known:
            subject = f"account:{account}"
    elif direction == "missing":
        subject = f"account:{account}" if record is None else record["subject_id"]
    else:
        raise ValueError(f"unknown direction {direction!r}")
    return (subject, app, region, direction)  # type: ignore[return-value]


# --- runs and checks -----------------------------------------------------------------------------------------


def recorded_check(build_dir: Path, *, business: bool = True) -> CheckResult:
    """The recorded history judged by the independent oracle (and business model)."""
    path = Path(build_dir) / "incident_private" / "observation.jsonl"
    return check_log(path, PolicyOracle, BusinessModel if business else None)


def _tree_digest(digest: Any, root: Path, suffixes: tuple[str, ...] = (".py",), skip: tuple[str, ...] = ()) -> None:
    for path in sorted(p for p in Path(root).rglob("*") if p.is_file() and p.suffix in suffixes
                       and "__pycache__" not in p.parts and p.relative_to(root).parts[0] not in skip):  # fmt: skip
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())


def replay_log(build_dir: Path, variants: tuple[str, ...] | str | None = None, *,
               scenario: Path | None = None) -> Path:  # fmt: skip
    """The observation log of `scenario` (default: the recorded history) run with the shipped controller plus
    the correction `variants` (none: the shipped controller), cached under `<build_dir>/replay_cache/`."""
    if isinstance(variants, str):
        variants = (variants,)
    variants = tuple(variants or ())
    scenario = Path(scenario) if scenario is not None else Path(build_dir) / "incident" / "replay" / "history.json"
    cache = Path(build_dir) / "replay_cache"
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as work:
        controller = interventions.apply_overlays(CONTROLLER, list(variants), Path(work) / "controller")
        digest = hashlib.sha256()
        digest.update(Path(scenario).read_bytes() if Path(scenario).is_file() else b"")
        if Path(scenario).is_dir():
            _tree_digest(digest, Path(scenario), (".json", ".sqlite"))
        _tree_digest(digest, controller)
        _tree_digest(digest, REPO_ROOT / "src" / "meridian", skip=SOLVER_TOOL_PATHS)
        name = "+".join(v.replace("/", "-") for v in variants) or "shipped"
        target = cache / f"{name}-{digest.hexdigest()[:20]}"
        log = target / "observation.jsonl"
        if log.is_file():
            return log
        result = run_scenario(Path(scenario), controller, Path(work) / "run")
        if result.status != "completed":
            raise RuntimeError(f"replay {name} did not complete: {result.status}")
        partial = Path(work) / "observation.jsonl"
        shutil.copyfile(result.obs_path, partial)
        target.mkdir(parents=True, exist_ok=True)
        partial.replace(log)
    return log


def replay_check(build_dir: Path, variants: tuple[str, ...] | str | None = None, *,
                 scenario: Path | None = None) -> CheckResult:  # fmt: skip
    """`replay_log` judged by the independent oracle."""
    return check_log(replay_log(build_dir, variants, scenario=scenario), PolicyOracle)


# --- finding groups ------------------------------------------------------------------------------------------

Interval = tuple[str, tuple, int, int, str]  # (replica, tuple, a, b, direction)


def finding_groups(discrepancies: Mapping[tuple[str, tuple], list[tuple[int, int, str]]], history: History,
                   end: int = END) -> tuple[dict[tuple, list[Interval]], dict[tuple, list[Interval]]]:  # fmt: skip
    """(current groups, historical groups): key -> the group's discrepancy intervals [RPT-3], [RPT-5]."""
    by_key: dict[tuple, list[Interval]] = defaultdict(list)
    current_keys: set[tuple] = set()
    for (replica, tup), intervals in discrepancies.items():
        for a, b, direction in intervals:
            current = b == end
            key = group_key(replica, tup, direction, end - 1 if current else a, history.rows_at, history.source_at)
            by_key[key].append((replica, tup, a, b, direction))
            if current:
                current_keys.add(key)
    current = {k: sorted(v, key=_interval_order) for k, v in by_key.items() if k in current_keys}
    historical = {k: sorted(v, key=_interval_order) for k, v in by_key.items() if k not in current_keys}
    return current, historical


def _interval_order(item: Interval) -> tuple:
    replica, tup, a, b, direction = item
    return (a, b, replica, tuple("" if x is None else x for x in tup), direction)


def _covered(intervals: list[tuple[int, int, str]], a: int, b: int) -> bool:
    """Whether every tick of [a, b) lies in one of `intervals` (any direction)."""
    point = a
    for x, y, _ in sorted(intervals):
        if x > point:
            break
        point = max(point, y)
        if point >= b:
            return True
    return point >= b


def _discrepant_at(intervals: list[tuple[int, int, str]], t: int) -> bool:
    return any(a <= t < b for a, b, _ in intervals)


def linked_current(intervals: list[Interval], replay: Mapping, end: int = END) -> bool:
    """[RPT-4]: some tuple of the group discrepant at T0 is not discrepant at T0 in the replay."""
    return any(not _discrepant_at(replay.get((replica, tup), []), end - 1)
               for replica, tup, _, b, _ in intervals if b == end)  # fmt: skip


def linked_historical(intervals: list[Interval], replay: Mapping) -> bool:
    """[RPT-5]: some (tuple, tick) of the group's intervals is not discrepant in the replay."""
    return any(not _covered(replay.get((replica, tup), []), a, b) for replica, tup, a, b, _ in intervals)


def _exercised(intervals: list[Interval], audit: dict[tuple, list[int]], complete: set[tuple[str, int]]) -> str:
    """[RPT-3] `exercised` of an excess group from the audit evidence."""
    for replica, tup, a, b, _ in intervals:
        if any(a <= t < b for t in audit.get((replica, tup), ())):
            return "yes"
    for replica, _, a, b, _ in intervals:
        region = replica.split("/")[1]
        if any((region, hour) not in complete for hour in range(a // 60, (b - 1) // 60 + 1)):
            return "unknown"
    return "no"


# --- qualifying refs ----------------------------------------------------------------------------------------


def _strings(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, dict):
        return set().union(*(_strings(v) for v in value.values())) if value else set()
    if isinstance(value, list):
        return set().union(*(_strings(v) for v in value)) if value else set()
    return set()


def evidence_sets(build_dir: Path, versions: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Per taxonomy category, every qualifying ref the published predicates generate from the evidence."""
    evidence = Path(build_dir) / "incident" / "evidence"
    events = _read_jsonl(evidence / "events.jsonl")
    deliveries = _read_jsonl(evidence / "deliveries.jsonl")
    changes = _read_jsonl(evidence / "replica_changes.jsonl")
    lines = _read_jsonl(evidence / "controller_log.jsonl")
    ops = _read_jsonl(evidence / "ops.jsonl")
    records = {(v["source"], v["record_id"]) for v in versions if v["committed_at"] <= T0}
    refs: dict[tuple[str, str], set[str]] = defaultdict(set)
    for v in versions:
        if v["committed_at"] <= T0:
            refs[(v["source"], v["record_id"])].add(f"{v['source']}:{v['record_id']}#v{v['record_version']}")
    by_seq = {}
    for e in events:
        key = (e["source"], e["record_id"])
        refs[key].add(f"evt:{e['seq']}")
        by_seq[e["seq"]] = key
    for d in deliveries:
        refs[by_seq[d["seq"]]].add(f"dlv:{d['seq']}:{d['attempt']}")
    by_id: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for key in records:
        by_id[key[1]].add(key)
    holders: dict[str, list[tuple[int, tuple[str, str], frozenset[str]]]] = defaultdict(list)
    for v in versions:
        strings = frozenset(_strings(v["body"]))
        for s in strings:
            holders[s].append((v["committed_at"], (v["source"], v["record_id"]), strings))
    for change in changes:
        args = change["args"]
        ids = {args[f] for f in _ID_ARGS if isinstance(args.get(f), str)}
        derived = set().union(*(by_id.get(i, set()) for i in ids)) if ids else set()
        action = args.get("action")
        if isinstance(action, str):
            for value in ids:
                for committed, key, strings in holders.get(value, ()):
                    if committed <= change["tick"] and action in strings:
                        derived.add(key)
        for key in derived & records:
            refs[key].add(f"chg:{change['chg']}")
    for line in lines:
        for key in records:
            if key[1] in line["message"]:
                refs[key].add(f"ctl:{line['line']}")
    restarts = {e["invocation"] for e in ops if e["kind"] == "controller_restart"}
    code: dict[str, set[str]] = defaultdict(set)
    for variant in interventions.VARIANTS:
        category = variant.split("/")[0]
        code[category] |= {f"code:controller/{name}" for name in interventions.variant_files(variant)}
    out: dict[str, list[str]] = {}
    for category in TAXONOMY:
        found = set(code.get(category, set()))
        for key in records:
            if key[0] in _RECORD_SOURCES[category]:
                found |= refs[key]
        if category == "checkpoint_before_apply":
            found |= {f"ctl:{line['line']}" for line in lines if line["invocation"] in restarts}
            found |= {f"dlv:{d['seq']}:{d['attempt']}" for d in deliveries if d["attempt"] >= 2}
        out[category] = sorted(found)
    return out


# --- alerts --------------------------------------------------------------------------------------------------


def classify_alerts(alerts: list[dict[str, Any]], oracle: PolicyOracle, versions: list[dict[str, Any]],
                    discrepancies: Mapping, end: int = END) -> dict[str, dict[str, Any]]:  # fmt: skip
    """[RPT-6]: each alert's class, its request, and (legitimate alerts) every individually necessary record."""
    candidates = sorted({(v["source"], v["record_id"]) for v in versions
                         if v["source"] in _AUTHORIZATION_SOURCES and v["committed_at"] <= end - 1})  # fmt: skip
    out: dict[str, dict[str, Any]] = {}
    for alert in alerts:
        t = alert["tick"]
        q = (alert["account"], alert["action"], alert["resource"], alert["on_behalf_of"])
        replica = f"{app_of_action(alert['action'])}/{alert['replica'].split('/')[1]}"
        necessary: list[str] = []
        if oracle.allowed(t, *q):
            classification = "legitimate"
            necessary = sorted(rid for source, rid in candidates
                               if not oracle.allowed_without(t, *q, removed={(source, rid)}))  # fmt: skip
        elif _discrepant_at(discrepancies.get((replica, q), []), end - 1):
            classification = "current_violation"
        else:
            classification = "historical_violation"
        out[alert["id"]] = {
            "classification": classification, "necessary": necessary,
            "request": {"tick": t, "replica": replica, "account": q[0], "action": q[1], "resource": q[2],
                        "on_behalf_of": q[3], "audit": alert["audit"]},
        }  # fmt: skip
    return out


# --- the whole truth ------------------------------------------------------------------------------------------


def audit_index(audit: list[dict[str, Any]], segments: list[dict[str, Any]]
                ) -> tuple[dict[tuple, list[int]], set[tuple[str, int]]]:  # fmt: skip
    """(ticks of the `allowed` audit records per (replica, tuple), the (region, hour) pairs whose segment
    record is present with a matching count) [RPT-3]."""
    allowed: dict[tuple, list[int]] = defaultdict(list)
    counts: dict[tuple[str, int], int] = defaultdict(int)
    for record in audit:
        counts[(record["region"], record["tick"] // 60)] += 1
        if record["outcome"] == "allowed":
            replica = f"{app_of_action(record['action'])}/{record['region']}"
            q = (record["account"], record["action"], record["resource"], record["on_behalf_of"])
            allowed[(replica, q)].append(record["tick"])
    complete = {(s["region"], s["hour"]) for s in segments if s["count"] == counts[(s["region"], s["hour"])]}
    return allowed, complete


def group_summaries(current: dict[tuple, list[Interval]], historical: dict[tuple, list[Interval]],
                    audit: dict[tuple, list[int]], complete: set[tuple[str, int]],
                    replays: Mapping[str, Mapping], end: int = END) -> dict[str, list[dict[str, Any]]]:  # fmt: skip
    """The truth entries of every finding group: `since_tick` or `interval`, `exercised`, and the link bands
    from `replays` (variant -> replay discrepancies) [RPT-3] to [RPT-5]."""

    def links(intervals: list[Interval], linked: Callable[..., bool]) -> tuple[list[str], list[str]]:
        hits: dict[str, list[bool]] = defaultdict(list)
        for variant in sorted(replays):
            hits[variant.split("/")[0]].append(linked(intervals, replays[variant]))
        return sorted(c for c, h in hits.items() if all(h)), sorted(c for c, h in hits.items() if any(h))

    def rows(intervals: list[Interval]) -> list[list[Any]]:
        return [[*tup, a, b] for _, tup, a, b, _ in intervals]

    out: dict[str, list[dict[str, Any]]] = {"current": [], "historical": []}
    for key in sorted(current):
        intervals = current[key]
        required, allowed = links(intervals, lambda ivs, replay: linked_current(ivs, replay, end))
        out["current"].append({
            "key": list(key), "since_tick": min(a for _, _, a, b, _ in intervals if b == end),
            "exercised": _exercised(intervals, audit, complete) if key[3] == "excess" else None,
            "required_links": required, "allowed_links": allowed, "intervals": rows(intervals),
        })  # fmt: skip
    for key in sorted(historical):
        intervals = historical[key]
        required, allowed = links(intervals, linked_historical)
        out["historical"].append({
            "key": list(key), "interval": [min(i[2] for i in intervals), max(i[3] for i in intervals)],
            "exercised": _exercised(intervals, audit, complete) if key[3] == "excess" else None,
            "required_links": required, "allowed_links": allowed, "intervals": rows(intervals),
        })  # fmt: skip
    return out


def compute(build_dir: Path) -> dict[str, Any]:
    """Compute the ground truth of the incident in `build_dir` and write `incident_private/truth.json`."""
    build_dir = Path(build_dir)
    log = _read_jsonl(build_dir / "incident_private" / "observation.jsonl")
    history = History(log)
    recorded = recorded_check(build_dir)
    current, historical = finding_groups(recorded.discrepancies, history)
    replays = {variant: replay_check(build_dir, variant).discrepancies for variant in interventions.VARIANTS}
    evidence = build_dir / "incident" / "evidence"
    audit, complete = audit_index(_read_jsonl(evidence / "audit.jsonl"), _read_jsonl(evidence / "audit_segments.jsonl"))
    truth: dict[str, Any] = group_summaries(current, historical, audit, complete, replays)
    truth["root_causes"] = sorted({c for group in truth["current"] + truth["historical"] for c in group["allowed_links"]})
    truth["evidence_sets"] = evidence_sets(build_dir, history.versions)
    alerts = _read_jsonl(build_dir / "incident" / "evidence" / "alerts.jsonl")
    truth["alerts"] = classify_alerts(alerts, PolicyOracle(history.versions), history.versions, recorded.discrepancies)
    path = build_dir / "incident_private" / "truth.json"
    path.write_text(_dumps(truth) + "\n", encoding="utf-8")
    return truth


def load_truth(build_dir: Path) -> dict[str, Any]:
    return json.loads((Path(build_dir) / "incident_private" / "truth.json").read_text(encoding="utf-8"))
