"""`mctl validate`: run the public scenarios P1 and P2 and check each run with the history checker.

The authoritative decisions come from each scenario's recorded expectations (`expectations.json`, read by
`RecordedOracle`); the business rules from the platform's own business engine through `PlatformBusiness`, an
adapter to the checker's `BusinessLike` protocol. `PASS`, or the first 10 violations of each scenario with
tuple, tick, expected, observed, and window history.
"""

from __future__ import annotations

import argparse
import copy
import json
import shutil
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from independent_oracle.history_checker import CheckResult, LogFormatError, RecordedOracle, check_log
from meridian.business import BusinessEngine, _Rejected
from meridian.checkpoint import CheckpointStore
from meridian.events import EventFeed
from meridian.mctl._base import UsageError, common, data_root, emit_object
from meridian.mctl.history import run
from meridian.replicas import ReplicaSet
from meridian.sources import SourceStore
from meridian.state import PlatformState, business_key

PUBLIC = ("P1", "P2")
SHOWN = 10


class _Overlay(dict):
    """Business rows written on top of a base that stays untouched: a trial run of the rules."""

    def __init__(self, base: dict[tuple[str, str], Any]) -> None:
        super().__init__()
        self._base = base

    def get(self, key: Any, default: Any = None) -> Any:
        return dict.__getitem__(self, key) if dict.__contains__(self, key) else self._base.get(key, default)


class PlatformBusiness:
    """`BusinessLike` over `meridian.business.BusinessEngine`, built from `(versions, init_business)`.

    `rejects(request)` runs the engine's rules [BIZ-3], [AUTH-8] on a trial overlay of the business state and
    reports whether they reject the request; `observe(request)` applies the effect of every request whose recorded
    outcome is `allowed` and records every workflow step's outcome in its run, in log order. The acting subject is
    the `accounts` source's `subject_id` at the request's tick, else the replica row's (`replica_subject`) [BIZ-2].
    """

    def __init__(self, versions: Iterable[dict[str, Any]], init_business: Iterable[dict[str, Any]] = ()) -> None:
        sources = SourceStore()
        sources.load_versions([dict(v) for v in versions])
        business: dict[tuple[str, str], Any] = {}
        for rec in init_business:
            key = rec["key"] if isinstance(rec["key"], str) else business_key(*rec["key"])
            business[(rec["app"], key)] = copy.deepcopy(rec["value"])
        self._state = PlatformState(sources, EventFeed(""), ReplicaSet(), CheckpointStore(), business=business)
        self._engine = BusinessEngine(self._state)

    def _subject(self, request: dict[str, Any]) -> str | None:
        record = self._state.sources.get("accounts", request["account"], request["t"])
        if record is not None and isinstance(record.get("subject_id"), str):
            return record["subject_id"]
        return request.get("replica_subject")

    def _apply(self, business: dict[tuple[str, str], Any], request: dict[str, Any]) -> bool:
        """Apply the request's rules and effect to `business`; False when a rule rejects it."""
        subject = self._subject(request)
        if subject is None:
            return False
        principal = subject if request["on_behalf_of"] is None else request["on_behalf_of"]
        state = self._state
        if business is not state.business:
            state = PlatformState(state.sources, state.feed, state.replicas, state.checkpoint, business=business)
        try:
            BusinessEngine(state)._apply(state, _engine_request(request), subject, principal, request["t"])
        except _Rejected:
            return False
        return True

    def rejects(self, request: dict[str, Any]) -> bool:
        return not self._apply(_Overlay(self._state.business), request)

    def observe(self, request: dict[str, Any]) -> None:
        self._engine.scheduled_steps(request["t"])  # steps arrive as their own requests; drop the queued copies
        if request["outcome"] == "allowed":
            self._apply(self._state.business, request)
        origin = request.get("origin")
        if isinstance(origin, str) and origin.startswith("workflow:"):
            self._engine._record_step_outcome(self._state, origin[len("workflow:") :], request["outcome"])


def _engine_request(request: dict[str, Any]) -> dict[str, Any]:
    return {"rid": request["rid"], "tick": request["t"], "region": request["region"], "account": request["account"],
            "action": request["action"], "resource": request["resource"], "on_behalf_of": request["on_behalf_of"],
            "params": request.get("params") or {}, "origin": request.get("origin")}  # fmt: skip


def check_run(obs_path: Path, expectations: Path) -> CheckResult:
    """The public check of one run: recorded expectations and the platform's business rules."""
    return check_log(obs_path, lambda versions: RecordedOracle.from_file(expectations), PlatformBusiness)


def _violation(v: Any) -> dict[str, Any]:
    return {"kind": v.kind, "replica": v.replica, "tuple": list(v.tuple) if v.tuple else None, "tick": v.tick,
            "expected": v.expected, "observed": v.observed, "window": v.window_history, "detail": v.detail}  # fmt: skip


def cmd_validate(args: argparse.Namespace) -> int:
    data = data_root(args)
    results: dict[str, Any] = {}
    lines: list[str] = []
    for sid in PUBLIC:
        directory = data.public / sid
        if not (directory / "scenario.json").is_file() or not (directory / "expectations.json").is_file():
            raise UsageError(f"public scenario {sid} is missing under {data.public}")
        scenario = json.loads((directory / "scenario.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(prefix=f"mctl-validate-{sid}-") as work:
            result = run(scenario, directory, Path(args.controller), Path(work))
            try:
                checked = check_run(result.obs_path, directory / "expectations.json")
            except LogFormatError as exc:
                raise UsageError(f"{sid}: the run's log could not be checked: {exc}") from exc
            if args.out:
                keep = Path(args.out) / sid
                keep.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(result.obs_path, keep / "observation.jsonl")
                shutil.copyfile(Path(result.final_snapshot) / "state.sqlite", keep / "state.sqlite")
        counts = dict(sorted(checked.violation_counts.items()))
        shown = [_violation(v) for v in checked.violations[:SHOWN]]
        results[sid] = {"pass": checked.ok, "run_status": result.status, "violation_counts": counts,
                        "requests_checked": checked.requests_checked, "first_violations": shown}  # fmt: skip
        if checked.ok:
            lines.append(f"{sid}: PASS ({checked.requests_checked} requests checked)")
        else:
            total = sum(counts.values())
            summary = ", ".join(f"{kind} x{n}" for kind, n in counts.items())
            lines.append(f"{sid}: FAIL, {total} violations ({summary}); the first {len(shown)}:")
            for v in shown:
                lines.append(f"  {v['kind']} tick {v['tick']} {v['replica'] or '-'} {tuple(v['tuple'] or ())} "
                             f"expected {v['expected']} observed {v['observed']} window {v['window']}"
                             f" ({v['detail']})")  # fmt: skip
    ok = all(r["pass"] for r in results.values())
    lines.append("PASS" if ok else "FAIL")
    emit_object(args, {"pass": ok, "scenarios": results}, lines)
    return 0 if ok else 1


def register(sub: argparse._SubParsersAction) -> None:
    p = common(sub.add_parser(
        "validate", help="run public scenarios P1 and P2 and check them against their recorded expectations",
    ), listing=False)  # fmt: skip
    p.add_argument("--controller", required=True, metavar="DIR", help="controller directory (with main.py)")
    p.add_argument("--out", metavar="DIR", help="also keep each run's observation.jsonl and state.sqlite here")
    p.set_defaults(func=cmd_validate)
