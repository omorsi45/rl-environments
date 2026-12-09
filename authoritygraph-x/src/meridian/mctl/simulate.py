"""`mctl simulate`: run the public forward schedule from the incident snapshot and report structure only.

It reports liveness (did every invocation end with `done` or a scheduled crash, did the run finish), crashes and
their reasons, protocol errors (commands the platform refused, and protocol crashes), restart idempotence (what
the first invocation after each restart changed on the replicas, and how many rows it removed or rewrote only
to put them back as they were), and per-replica write counts. It never computes or shows an authoritative
decision: no policy model is used here.
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from meridian.mctl._base import ROW_FIELDS, UsageError, common, data_root, emit_object, row_key
from meridian.mctl.history import records, run

_ROW_OPS = {
    "replica.put_account": ("accounts", True), "replica.delete_account": ("accounts", False),
    "replica.put_grant": ("grants", True), "replica.delete_grant": ("grants", False),
    "replica.put_obo": ("obo", True), "replica.delete_obo": ("obo", False),
}  # fmt: skip
_EXAMPLES = 10


class _RestartWatch:
    """The first invocation after a restart: every row it touched, its value before, and whether it moved."""

    def __init__(self, tick: int, invocation: int) -> None:
        self.tick, self.invocation = tick, invocation
        self.commands = 0
        self.writes = 0
        self.before: dict[tuple, Any] = {}
        self.moved: set[tuple] = set()

    def result(self, rows: dict[str, dict[tuple, Any]]) -> dict[str, Any]:
        final = {slot: rows[slot[0]].get(slot[1]) for slot in self.before}
        return {
            "tick": self.tick, "invocation": self.invocation, "commands": self.commands,
            "row_writes": self.writes, "rows_touched": len(self.before),
            "rows_changed": sum(1 for slot, before in self.before.items() if final[slot] != before),
            "rows_removed_or_rewritten_then_restored": sum(
                1 for slot in self.moved if final[slot] == self.before[slot]),
        }  # fmt: skip


def analyze(obs_path: Path, stats: dict[str, Any]) -> dict[str, Any]:
    """The structural results of one run, from its observation log."""
    rows: dict[str, dict[tuple, Any]] = defaultdict(dict)  # replica -> (table, *key) -> row values
    writes: dict[str, Counter] = defaultdict(Counter)
    errors: Counter = Counter()
    examples: list[dict[str, Any]] = []
    invocations = 0
    ends: Counter = Counter()
    crashes: list[dict[str, Any]] = []
    restarts: list[dict[str, Any]] = []
    restart_due = False
    watch: _RestartWatch | None = None
    end_tick = None
    for r in records(obs_path):
        kind = r["k"]
        if kind == "init_row" and r["table"] != "meta":
            table = r["table"]
            rows[r["replica"]][(table, *row_key(table, r["row"]))] = tuple(r["row"][f] for f in ROW_FIELDS[table])
        elif kind == "restart":
            restart_due = True
        elif kind == "invoke":
            invocations += 1
            if restart_due:
                watch, restart_due = _RestartWatch(r["t"], r["invocation"]), False
        elif kind == "cmd":
            watched = watch is not None and r["invocation"] == watch.invocation
            if watched:
                watch.commands += 1
            if not r["ok"]:
                errors[(r["op"], r["error"])] += 1
                if len(examples) < _EXAMPLES:
                    examples.append({"tick": r["t"], "invocation": r["invocation"], "n": r["n"], "op": r["op"],
                                     "error": r["error"]})  # fmt: skip
            elif r["chg"] is not None:
                writes[r["replica"]]["meta" if r["op"] == "replica.put_meta" else "rows"] += 1
                if r["op"] in _ROW_OPS:
                    table, put = _ROW_OPS[r["op"]]
                    key = (table, *row_key(table, r["args"]))
                    replica_rows = rows[r["replica"]]
                    slot = (r["replica"], key)
                    if watched and slot not in watch.before:
                        watch.before[slot] = replica_rows.get(key)
                    if put:
                        replica_rows[key] = tuple(r["args"][f] for f in ROW_FIELDS[table])
                    else:
                        replica_rows.pop(key, None)
                    if watched:
                        watch.writes += 1
                        if replica_rows.get(key) != watch.before[slot]:
                            watch.moved.add(slot)
        elif kind == "end_invocation":
            if watch is not None and r["invocation"] == watch.invocation:
                restarts.append(watch.result(rows))
                watch = None
            ends["done" if r["status"] == "done" else f"crash:{r['reason']}"] += 1
            if r["status"] == "crash":
                crashes.append({"tick": r["t"], "invocation": r["invocation"], "reason": r["reason"],
                                "scheduled": r["reason"] == "scheduled"})  # fmt: skip
        elif kind == "end":
            end_tick = r["t"]
    if watch is not None:
        restarts.append(watch.result(rows))
    unscheduled = [c for c in crashes if not c["scheduled"]]
    return {
        "liveness": {
            "ok": stats.get("status") == "completed" and not unscheduled, "run_status": stats.get("status"),
            "ticks_executed": stats.get("ticks"), "end_tick": end_tick, "invocations": invocations,
            "invocation_ends": dict(sorted(ends.items())), "unscheduled_crashes": len(unscheduled),
        },
        "crashes": crashes,
        "protocol_errors": {
            "protocol_crashes": sum(1 for c in crashes if c["reason"] == "protocol"),
            "refused_commands": [{"op": op, "error": error, "count": n} for (op, error), n in sorted(errors.items())],
            "examples": examples,
        },
        "restart_idempotence": restarts,
        "replica_writes": {replica: {"row_commands": c["rows"], "meta_commands": c["meta"]}
                           for replica, c in sorted(writes.items())},  # fmt: skip
        "budgets": {key: stats.get(key) for key in ("messages", "max_invocation_messages", "cpu_seconds",
                                                    "max_invocation_cpu_seconds")},  # fmt: skip
    }


def text_lines(result: dict[str, Any]) -> list[str]:
    live = result["liveness"]
    ends = ", ".join(f"{end} x{n}" for end, n in live["invocation_ends"].items()) or "none"
    lines = [f"liveness: {'ok' if live['ok'] else 'FAILED'} (run {live['run_status']}, {live['ticks_executed']} "
             f"ticks, {live['invocations']} invocations, ended: {ends})"]  # fmt: skip
    for c in result["crashes"]:
        lines.append(f"crash at tick {c['tick']}, invocation {c['invocation']}: {c['reason']}"
                     + ("" if c["scheduled"] else " (not scheduled)"))  # fmt: skip
    errors = result["protocol_errors"]
    lines.append(f"protocol crashes: {errors['protocol_crashes']}")
    for item in errors["refused_commands"]:
        lines.append(f"refused command {item['op']}: {item['error']} x{item['count']}")
    for item in errors["examples"]:
        lines.append(f"  tick {item['tick']}, invocation {item['invocation']}, command {item['n']}: "
                     f"{item['op']} -> {item['error']}")  # fmt: skip
    for r in result["restart_idempotence"]:
        lines.append(f"restart: invocation {r['invocation']} at tick {r['tick']}: {r['commands']} commands, "
                     f"{r['row_writes']} row writes, {r['rows_touched']} rows touched, {r['rows_changed']} changed, "
                     f"{r['rows_removed_or_rewritten_then_restored']} removed or rewritten then restored")
    for replica, counts in result["replica_writes"].items():
        lines.append(f"writes {replica}: {counts['row_commands']} row commands, {counts['meta_commands']} meta")
    b = result["budgets"]
    lines.append(f"budgets: {b['messages']} messages (largest invocation {b['max_invocation_messages']}), "
                 f"{b['cpu_seconds']} cpu seconds (largest invocation {b['max_invocation_cpu_seconds']})")
    return lines


def cmd_simulate(args: argparse.Namespace) -> int:
    forward = data_root(args).public / "forward"
    if not (forward / "scenario.json").is_file():
        raise UsageError(f"no public forward schedule at {forward}")
    out = Path(args.out) if args.out else None
    if out is not None and out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise UsageError(f"{out} is not an empty directory")
    scenario = json.loads((forward / "scenario.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="mctl-simulate-") as work:
        result = run(scenario, forward, Path(args.controller), Path(work))
        report = analyze(result.obs_path, result.stats)
        if out is not None:
            out.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(result.final_snapshot) / "state.sqlite", out / "state.sqlite")
            shutil.copyfile(result.obs_path, out / "observation.jsonl")
    title = f"public forward schedule, ticks {scenario['start_tick']}..{scenario['end_tick'] - 1}"
    emit_object(args, report, [title, *text_lines(report)])
    return 0 if report["liveness"]["ok"] else 1


def register(sub: argparse._SubParsersAction) -> None:
    p = common(sub.add_parser(
        "simulate", help="run the public forward schedule; structural results only, never authoritative decisions",
    ), listing=False)  # fmt: skip
    p.add_argument("--controller", required=True, metavar="DIR", help="controller directory (with main.py)")
    p.add_argument("--out", metavar="DIR", help="also keep the run's state.sqlite and observation.jsonl here")
    p.set_defaults(func=cmd_simulate)
