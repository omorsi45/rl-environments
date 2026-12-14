"""The incident report (`report-schema.md`): reading it, its schema and rules [RPT-1], and normalization.

Shipped with the platform: `mctl report check` applies `validate_report`, and the verifier's grader uses this
module from its own pristine copy.

- `read_report(path)` reads the report as the grader does: never through a symbolic link, a regular file of at
  most 5,000,000 bytes, strict UTF-8 JSON (no `NaN` or `Infinity`); it raises `ReportError` otherwise.
- `validate_report(obj, ctx)` lists every violation of the schema and of rules 1 to 7. Rule 7 (no conflicting
  duplicates after normalization) needs the incident history, so it is checked only when `ctx` is given.
- `normalize(obj, ctx)` applies the normalization (case, account ids, merging) as far as the report allows, so
  the other checks can be evaluated even when the report breaks a rule.
- `NormalizationContext` answers the account-to-subject mapping of normalization rule 2 at any tick, from the
  incident snapshot's source versions and the evidence's replica change log (the history starts with empty
  replicas).
"""

from __future__ import annotations

import json
import math
import os
import stat
from bisect import bisect_right
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from meridian.evidence_refs import load_versions, read_jsonl, ref_kind
from meridian.sources import SourceStore

__all__ = [
    "CATEGORIES",
    "CONFLICT",
    "MAX_REPORT_BYTES",
    "NormalizationContext",
    "ReportError",
    "normalize",
    "read_report",
    "validate_report",
]

MAX_REPORT_BYTES = 5_000_000
LAST_TICK = 1439
SNAPSHOT_TICK = 1440
CATEGORIES: tuple[str, ...] = (
    "account_subject_linking", "checkpoint_before_apply", "delegation_constraints", "department_scope_mapping",
    "dynamic_group_membership", "event_delivery_loss", "exception_scope", "exception_validity_window",
    "lifecycle_record_ordering", "nested_group_resolution", "policy_version_selection",
    "replica_outage_staleness", "service_dependency_grants",
)  # fmt: skip
APPS = ("documents", "finance", "procurement", "workflow")
REGIONS = ("eu", "us", "apac")
DIRECTIONS = ("excess", "missing")
EXERCISED = ("yes", "no", "unknown")
CLASSIFICATIONS = ("legitimate", "current_violation", "historical_violation")
CONFLICT = "<conflicting values>"  # the merged value of a graded field whose duplicates disagree

_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_TOP = ("schema_version", "snapshot_tick", "root_causes", "current_findings", "historical_findings", "alerts")
_SECTIONS = {"current_findings": "current", "historical_findings": "historical"}


class ReportError(Exception):
    """The report cannot be read: absent, a symbolic link, not a regular file, too large, or not UTF-8 JSON."""


# --- reading -----------------------------------------------------------------------------------------------------


def _no_constants(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def read_report(path: Path) -> Any:
    """The decoded report at `path`, read without following a symbolic link [RPT-1]."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError as exc:
        raise ReportError(f"{path} does not exist") from exc
    except OSError as exc:
        raise ReportError(f"{path} cannot be opened without following a link: {exc.strerror}") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ReportError(f"{path} is not a regular file")
        chunks: list[bytes] = []
        size = 0
        while size <= MAX_REPORT_BYTES:
            chunk = os.read(fd, min(1 << 20, MAX_REPORT_BYTES + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    finally:
        os.close(fd)
    if size > MAX_REPORT_BYTES:
        raise ReportError(f"{path} is larger than {MAX_REPORT_BYTES} bytes")
    try:
        return json.loads(b"".join(chunks).decode("utf-8"), parse_constant=_no_constants)
    except UnicodeDecodeError as exc:
        raise ReportError(f"{path} is not UTF-8: {exc}") from exc
    except (ValueError, RecursionError) as exc:
        raise ReportError(f"{path} is not JSON: {exc}") from exc


# --- values ------------------------------------------------------------------------------------------------------


def _is_int(value: Any) -> bool:
    """A JSON Schema integer: a number with no fraction (`3` or `3.0`), never a boolean."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value) and value.is_integer()


def _is_number(value: Any) -> bool:
    return not isinstance(value, bool) and (isinstance(value, int) or (isinstance(value, float) and math.isfinite(value)))


def ascii_lower(value: str) -> str:
    return value.translate(_LOWER)


def _items(obj: dict[str, Any], key: str) -> list[tuple[int, dict[str, Any]]]:
    value = obj.get(key)
    return [(i, item) for i, item in enumerate(value) if isinstance(item, dict)] if isinstance(value, list) else []


# --- normalization context ---------------------------------------------------------------------------------------


class NormalizationContext:
    """The incident history as normalization rule 2 reads it: the sources at any tick [SRC-1], and each replica's
    `accounts` rows at the business phase of any tick (every applied change of that tick and before)."""

    def __init__(self, versions: Iterable[dict[str, Any]], replica_changes: Iterable[dict[str, Any]]) -> None:
        self._store = SourceStore()
        self._store.load_versions([dict(v) for v in versions])
        rows: dict[str, dict[str, tuple[list[int], list[str | None]]]] = {}
        for change in sorted(replica_changes, key=lambda c: c["chg"]):
            if change["op"] not in ("replica.put_account", "replica.delete_account"):
                continue
            ticks, subjects = rows.setdefault(change["replica"], {}).setdefault(change["args"]["account_id"], ([], []))
            ticks.append(change["tick"])
            subjects.append(change["args"]["subject_id"] if change["op"] == "replica.put_account" else None)
        self._rows = rows

    @classmethod
    def from_incident(cls, incident_dir: Path) -> NormalizationContext:
        incident_dir = Path(incident_dir)
        return cls(load_versions(incident_dir / "snapshot"), read_jsonl(incident_dir / "evidence" / "replica_changes.jsonl"))

    def _row_subject(self, replica: str, account: str, tick: int) -> str | None:
        ticks, subjects = self._rows.get(replica, {}).get(account, ([], []))
        index = bisect_right(ticks, tick)
        return subjects[index - 1] if index else None

    def _known(self, subject: str, tick: int) -> bool:
        return self._store.get("hr", subject, tick) is not None or self._store.get("services", subject, tick) is not None

    def excess_subject(self, account: str, replica: str, tick: int) -> str:
        """The subject of `account`'s row on `replica` at tick `tick`, else `account:<account>`."""
        subject = self._row_subject(replica, account, tick)
        if subject is None or not self._known(subject, tick) or self._store.get("accounts", account, tick) is None:
            return f"account:{account}"
        return subject

    def missing_subject(self, account: str, tick: int) -> str:
        """`account`'s `subject_id` in the `accounts` source at tick `tick`, else `account:<account>`."""
        record = self._store.get("accounts", account, tick)
        subject = None if record is None else record.get("subject_id")
        if not isinstance(subject, str) or not self._known(subject, tick):
            return f"account:{account}"
        return subject


# --- schema and rules [RPT-1] ------------------------------------------------------------------------------------


class _Errors(list):
    def need(self, cond: bool, where: str, message: str) -> bool:
        if not cond:
            self.append(f"{where}: {message}")
        return cond


def _string_list(errors: _Errors, obj: dict[str, Any], key: str, where: str, *, required: bool) -> list[Any]:
    if key not in obj:
        errors.need(not required, where, f"lacks {key}")
        return []
    value = obj[key]
    if not errors.need(isinstance(value, list), f"{where}.{key}", "is not an array"):
        return []
    for i, item in enumerate(value):
        errors.need(isinstance(item, str), f"{where}.{key}[{i}]", "is not a string")
    return value


def _evidence(errors: _Errors, obj: dict[str, Any], where: str, *, required: bool) -> None:
    for i, ref in enumerate(_string_list(errors, obj, "evidence", where, required=required)):
        if isinstance(ref, str):
            errors.need(ref_kind(ref) is not None, f"{where}.evidence[{i}]", f"{ref!r} matches no ref form")


def _array(errors: _Errors, obj: dict[str, Any], key: str, *, required: bool) -> list[Any]:
    if key not in obj:
        errors.need(not required, "$", f"lacks {key}")
        return []
    value = obj[key]
    if not errors.need(isinstance(value, list), f"$.{key}", "is not an array"):
        return []
    for i, item in enumerate(value):
        errors.need(isinstance(item, dict), f"$.{key}[{i}]", "is not an object")
    return [item if isinstance(item, dict) else None for item in value]


def _check_finding(errors: _Errors, f: dict[str, Any], where: str, historical: bool) -> None:
    required = ("subject", "app", "region", "direction", "root_causes") + (("interval",) if historical else ("since_tick",))
    for key in required:
        errors.need(key in f, where, f"lacks {key}")
    if "subject" in f:
        errors.need(isinstance(f["subject"], str) and len(f["subject"]) >= 1, f"{where}.subject", "is not a non-empty string")
    for key, allowed in (("app", APPS), ("region", REGIONS)):
        if key in f and errors.need(isinstance(f[key], str), f"{where}.{key}", "is not a string"):
            errors.need(ascii_lower(f[key]) in allowed, f"{where}.{key}", f"{f[key]!r} is not one of {', '.join(allowed)}")
    if "direction" in f:
        errors.need(f["direction"] in DIRECTIONS, f"{where}.direction", "is not excess or missing")
    if "exercised" in f:
        errors.need(f["exercised"] in EXERCISED, f"{where}.exercised", "is not yes, no, or unknown")
    elif f.get("direction") == "excess":
        errors.append(f"{where}: an excess finding lacks exercised")
    _string_list(errors, f, "root_causes", where, required=False)
    _evidence(errors, f, where, required=False)
    if not historical and "since_tick" in f:
        errors.need(_is_int(f["since_tick"]), f"{where}.since_tick", "is not an integer")
    if historical and "interval" in f:
        interval = f["interval"]
        if errors.need(isinstance(interval, list) and len(interval) == 2 and all(_is_int(x) for x in interval),
                       f"{where}.interval", "is not an array of two integers"):  # fmt: skip
            a, b = interval
            errors.need(0 <= a < b <= LAST_TICK, f"{where}.interval", f"[{a}, {b}] is not within 0 <= a < b <= 1439")


def validate_report(obj: Any, ctx: NormalizationContext | None = None) -> list[str]:
    """Every violation of the report schema and of the rules after it [RPT-1]; empty when the report is valid.

    Rule 7 needs the incident history and is checked only when `ctx` is given.
    """
    errors = _Errors()
    if not isinstance(obj, dict):
        return ["$: the report is not a JSON object"]
    for key in _TOP:
        errors.need(key in obj, "$", f"lacks {key}")
    if "schema_version" in obj:
        errors.need(obj["schema_version"] == "1.0" and isinstance(obj["schema_version"], str), "$.schema_version",
                    'is not "1.0"')  # fmt: skip
    if "snapshot_tick" in obj:
        errors.need(_is_number(obj["snapshot_tick"]) and obj["snapshot_tick"] == SNAPSHOT_TICK, "$.snapshot_tick",
                    "is not 1440")  # fmt: skip
    ids: list[str] = []
    for i, rc in enumerate(_array(errors, obj, "root_causes", required=False)):
        if rc is None:
            continue
        where = f"$.root_causes[{i}]"
        for key in ("id", "category", "evidence"):
            errors.need(key in rc, where, f"lacks {key}")
        if "id" in rc and errors.need(isinstance(rc["id"], str) and len(rc["id"]) >= 1, f"{where}.id",
                                      "is not a non-empty string"):  # fmt: skip
            ids.append(rc["id"])
        if "category" in rc:
            errors.need(rc["category"] in CATEGORIES, f"{where}.category", f"{rc['category']!r} is not a category")
        if "description" in rc:
            errors.need(isinstance(rc["description"], str), f"{where}.description", "is not a string")
        _evidence(errors, rc, where, required=False)  # its absence is reported above
    for rid in sorted({rid for rid in ids if ids.count(rid) > 1}):
        errors.append(f"$.root_causes: id {rid!r} is used by more than one root cause")
    known = set(ids)
    for section in _SECTIONS:
        for i, f in enumerate(_array(errors, obj, section, required=False)):
            if f is None:
                continue
            where = f"$.{section}[{i}]"
            _check_finding(errors, f, where, section == "historical_findings")
            causes = f.get("root_causes")
            for j, rid in enumerate(causes if isinstance(causes, list) else []):
                if isinstance(rid, str):
                    errors.need(rid in known, f"{where}.root_causes[{j}]", f"{rid!r} names no root cause of the report")
    for i, alert in enumerate(_array(errors, obj, "alerts", required=False)):
        if alert is None:
            continue
        where = f"$.alerts[{i}]"
        for key in ("alert_id", "classification"):
            errors.need(key in alert, where, f"lacks {key}")
        if "alert_id" in alert:
            errors.need(isinstance(alert["alert_id"], str), f"{where}.alert_id", "is not a string")
        if "classification" in alert:
            errors.need(alert["classification"] in CLASSIFICATIONS, f"{where}.classification",
                        "is not legitimate, current_violation, or historical_violation")  # fmt: skip
        _string_list(errors, alert, "authorizations", where, required=False)
    for i, item in enumerate(_array(errors, obj, "uncertainties", required=False)):
        if item is None:
            continue
        where = f"$.uncertainties[{i}]"
        if errors.need("description" in item, where, "lacks description"):
            errors.need(isinstance(item["description"], str), f"{where}.description", "is not a string")
        _evidence(errors, item, where, required=False)
    if ctx is not None:
        errors.extend(normalize(obj, ctx)["conflicts"])
    return list(errors)


# --- normalization -----------------------------------------------------------------------------------------------


def _subject(f: dict[str, Any], app: str, region: str, direction: str, historical: bool,
             ctx: NormalizationContext | None) -> str:  # fmt: skip
    subject = f["subject"]
    if subject.startswith("account:") or not subject.startswith("a-") or ctx is None:
        return subject
    if historical:
        interval = f.get("interval")
        if not (isinstance(interval, list) and interval and _is_int(interval[0])):
            return subject  # no mapping tick: the account id cannot be mapped
        tick = int(interval[0])
    else:
        tick = LAST_TICK
    if direction == "excess":
        return ctx.excess_subject(subject, f"{app}/{region}", tick)
    return ctx.missing_subject(subject, tick)


def finding_key(f: dict[str, Any], ctx: NormalizationContext | None, historical: bool) -> tuple[str, ...] | None:
    """The normalized key `(subject, app, region, direction)` of a finding, or None when it has none."""
    subject, app, region, direction = (f.get(k) for k in ("subject", "app", "region", "direction"))
    if not (isinstance(subject, str) and subject and isinstance(app, str) and isinstance(region, str)
            and direction in DIRECTIONS):  # fmt: skip
        return None
    app, region = ascii_lower(app), ascii_lower(region)
    return (_subject(f, app, region, direction, historical, ctx), app, region, direction)


def _graded(f: dict[str, Any], field: str, direction: str) -> Any:
    value = f.get(field)
    if field == "exercised":
        return value if direction == "excess" and value in EXERCISED else None
    if field == "since_tick":
        return int(value) if _is_int(value) else None
    if isinstance(value, list) and len(value) == 2 and all(_is_int(x) for x in value):
        return (int(value[0]), int(value[1]))
    return None


def _merge(entry: dict[str, Any], field: str, value: Any, conflicts: list[str], label: str) -> None:
    if value is None:
        return
    if entry[field] is None:
        entry[field] = value
    elif entry[field] != value and entry[field] != CONFLICT:
        entry[field] = CONFLICT
        conflicts.append(f"{label}: duplicate entries disagree on {field}")


def normalize(obj: Any, ctx: NormalizationContext | None) -> dict[str, Any]:
    """The report after normalization, as far as it can be read.

    Returns `root_causes` (category -> {"ids", "evidence"}), `cause_categories` (root-cause id -> categories),
    `current` and `historical` (key -> {"root_causes", "evidence", "exercised", and "since_tick" or "interval"}),
    `alerts` (alert id -> {"classification", "authorizations", "invalid_authorizations"}), `refs` (every element
    of every evidence array), and `conflicts` (rule 7). A graded field is None when absent or invalid and
    `CONFLICT` when duplicates disagree.
    """
    out: dict[str, Any] = {"root_causes": {}, "cause_categories": {}, "current": {}, "historical": {}, "alerts": {},
                           "refs": [], "conflicts": []}  # fmt: skip
    if not isinstance(obj, dict):
        return out

    def evidence_of(entry: dict[str, Any]) -> list[Any]:
        value = entry.get("evidence")
        items = value if isinstance(value, list) else []
        out["refs"].extend(items)
        return [ref for ref in items if isinstance(ref, str)]

    for _, rc in _items(obj, "root_causes"):
        refs = evidence_of(rc)
        category = rc.get("category")
        if category not in CATEGORIES:
            continue
        entry = out["root_causes"].setdefault(category, {"ids": set(), "evidence": set()})
        entry["evidence"].update(refs)
        if isinstance(rc.get("id"), str):
            entry["ids"].add(rc["id"])
            out["cause_categories"].setdefault(rc["id"], set()).add(category)
    for section, name in _SECTIONS.items():
        historical = name == "historical"
        field = "interval" if historical else "since_tick"
        for _, f in _items(obj, section):
            refs = evidence_of(f)
            key = finding_key(f, ctx, historical)
            if key is None:
                continue
            entry = out[name].setdefault(key, {"root_causes": set(), "evidence": set(), "exercised": None, field: None})
            causes = f.get("root_causes")
            entry["root_causes"].update(c for c in (causes if isinstance(causes, list) else []) if isinstance(c, str))
            entry["evidence"].update(refs)
            label = f"$.{section} {list(key)}"
            _merge(entry, "exercised", _graded(f, "exercised", key[3]), out["conflicts"], label)
            _merge(entry, field, _graded(f, field, key[3]), out["conflicts"], label)
    for _, alert in _items(obj, "alerts"):
        alert_id = alert.get("alert_id")
        if not isinstance(alert_id, str):
            continue
        entry = out["alerts"].setdefault(alert_id, {"classification": None, "authorizations": set(),
                                                    "invalid_authorizations": False})  # fmt: skip
        listed = alert.get("authorizations", [])
        if isinstance(listed, list):
            entry["authorizations"].update(x for x in listed if isinstance(x, str))
            entry["invalid_authorizations"] |= any(not isinstance(x, str) for x in listed)
        else:
            entry["invalid_authorizations"] = True
        value = alert.get("classification")
        _merge(entry, "classification", value if value in CLASSIFICATIONS else None, out["conflicts"],
               f"$.alerts {alert_id!r}")  # fmt: skip
    for _, item in _items(obj, "uncertainties"):
        evidence_of(item)
    return out
