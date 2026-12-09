"""`mctl history replay`: re-execute the recorded incident history with another controller directory.

The replay runs `incident/replay/history.json` (ticks 0 to 1439, empty start, the recorded commits, delivery
schedules, outages, crash, and requests) under the same protocol, budgets, and crash rules as evaluation, and
writes to `--out DIR`: `state.sqlite` (the state after the last tick), `observation.jsonl` (the run's log),
`stats.json`, and the replay's own `replica_changes.jsonl`, `controller_log.jsonl`, `acks.jsonl`, and
`deliveries.jsonl` in the evidence formats of `operations.md`. `replica show|diff` and `explain-local` read the
directory through `--snapshot DIR`. A replay is deterministic.
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from meridian.mctl._base import UsageError, common, data_root, dumps, emit_object, positive
from meridian.runtime import RunResult, run_scenario

MARKER = "replay.json"


def records(obs_path: Path) -> Iterator[dict[str, Any]]:
    with open(obs_path, encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def write_evidence(obs_path: Path, out: Path) -> None:
    """The replay's change log, controller log, acks, and deliveries, in the evidence formats."""
    files = {name: open(out / f"{name}.jsonl", "w", encoding="utf-8", newline="\n")  # noqa: SIM115
             for name in ("replica_changes", "controller_log", "acks", "deliveries")}  # fmt: skip
    try:
        line = 0
        for r in records(obs_path):
            if r["k"] == "cmd" and r["ok"] and r["chg"] is not None:
                files["replica_changes"].write(dumps({"chg": r["chg"], "tick": r["t"], "invocation": r["invocation"],
                                                      "replica": r["replica"], "op": r["op"], "args": r["args"]}) + "\n")
            elif r["k"] == "cmd" and r["ok"] and r["op"] == "log":
                line += 1
                files["controller_log"].write(dumps({"line": line, "tick": r["t"], "invocation": r["invocation"],
                                                     "level": r["args"]["level"], "message": r["args"]["message"]}) + "\n")
            elif r["k"] == "ack":
                files["acks"].write(dumps({"id": r["ack_id"], "tick": r["t"], "replica": r["replica"],
                                           "applied_seq": r["applied_seq"]}) + "\n")  # fmt: skip
            elif r["k"] == "deliver":
                files["deliveries"].write(dumps({"seq": r["seq"], "attempt": r["attempt"], "tick": r["t"],
                                                 "invocation": r["invocation"]}) + "\n")  # fmt: skip
    finally:
        for handle in files.values():
            handle.close()


def truncated(scenario: dict[str, Any], until: int | None) -> dict[str, Any]:
    """The scenario ending at `until` (its new `end_tick`): ticks `start_tick .. until - 1` only."""
    if until is None:
        return scenario
    if not scenario["start_tick"] < until <= scenario["end_tick"]:
        raise UsageError(f"--until must be in {scenario['start_tick'] + 1}..{scenario['end_tick']}")
    out = dict(scenario, end_tick=until)
    out["commits"] = [c for c in scenario.get("commits", []) if c["tick"] < until]
    out["workload"] = [w for w in scenario.get("workload", []) if w["tick"] < until]
    out["crashes"] = [c for c in scenario.get("crashes", []) if c["tick"] < until]
    out["outages"] = [o for o in scenario.get("outages", []) if o["start"] < until]
    return out


def prepare_out(out: Path) -> Path:
    """`out`, created when absent; a non-empty directory is reused only when an earlier replay wrote it."""
    out = Path(out)
    if out.exists() and not out.is_dir():
        raise UsageError(f"{out} is not a directory")
    if out.is_dir() and any(out.iterdir()) and not (out / MARKER).is_file():
        raise UsageError(f"{out} is not empty and holds no earlier replay; give a new or empty directory")
    out.mkdir(parents=True, exist_ok=True)
    return out


def run(scenario: dict[str, Any], scenario_root: Path | None, controller: Path, work: Path) -> RunResult:
    """Run `scenario` (whose `initial_snapshot`, if any, is under `scenario_root`) with `controller`."""
    directory = work / "scenario"
    directory.mkdir(parents=True)
    if scenario.get("initial_snapshot"):
        if scenario_root is None:
            raise UsageError("the scenario names an initial snapshot but has no directory")
        shutil.copytree(scenario_root / scenario["initial_snapshot"], directory / scenario["initial_snapshot"])
    (directory / "scenario.json").write_text(dumps(scenario), encoding="utf-8")
    controller = Path(controller)
    if not (controller / "main.py").is_file():
        raise UsageError(f"{controller} has no main.py")
    try:
        return run_scenario(directory, controller.resolve(), work / "run")
    except (OSError, ValueError) as exc:
        raise UsageError(f"the run could not start: {exc}") from exc


def summary_lines(stats: dict[str, Any]) -> list[str]:
    crashes = ", ".join(f"{reason} x{n}" for reason, n in sorted(stats.get("crashes", {}).items())) or "none"
    return [
        f"status: {stats.get('status')}",
        f"ticks executed: {stats.get('ticks')}",
        f"invocations: {stats.get('invocations')}",
        f"crashes: {crashes}",
        f"messages: {stats.get('messages')} (largest invocation {stats.get('max_invocation_messages')})",
        f"controller cpu seconds: {stats.get('cpu_seconds')}",
    ]


def cmd_replay(args: argparse.Namespace) -> int:
    data = data_root(args)
    scenario = truncated(data.history(), args.until)
    out = prepare_out(Path(args.out))
    with tempfile.TemporaryDirectory(prefix="mctl-replay-") as work:
        result = run(scenario, data.history_file.parent, Path(args.controller), Path(work))
        for name in ("state.sqlite", "observation.jsonl", "stats.json", MARKER):
            (out / name).unlink(missing_ok=True)
        shutil.copyfile(Path(result.final_snapshot) / "state.sqlite", out / "state.sqlite")
        shutil.copyfile(result.obs_path, out / "observation.jsonl")
        (out / "stats.json").write_text(dumps(result.stats) + "\n", encoding="utf-8")
        write_evidence(out / "observation.jsonl", out)
    meta = {"controller": str(Path(args.controller).resolve()), "start_tick": scenario["start_tick"],
            "end_tick": scenario["end_tick"], "status": result.status}  # fmt: skip
    (out / MARKER).write_text(dumps(meta) + "\n", encoding="utf-8")
    lines = [f"replayed ticks {scenario['start_tick']}..{scenario['end_tick'] - 1} into {out}",
             *summary_lines(result.stats),
             f"read it with: mctl replica show <app>/<region> --snapshot {out} [--at T]"]  # fmt: skip
    emit_object(args, {"out": str(out), **meta, "stats": result.stats}, lines)
    return 0 if result.status == "completed" else 1


def register(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("history", help="re-execute the recorded incident history")
    inner = parser.add_subparsers(dest="action", metavar="replay", required=True)
    p = common(inner.add_parser(
        "replay", help="replay the incident history with another controller and write a replay snapshot",
        description="Runs ticks 0..T-1 of the incident history (T = --until, default 1440) with --controller "
        "and writes the result to --out (see `mctl replica show --snapshot`).",
    ), listing=False)  # fmt: skip
    p.add_argument("--controller", required=True, metavar="DIR", help="controller directory (with main.py)")
    p.add_argument("--out", required=True, metavar="DIR", help="output directory (new, empty, or an earlier replay)")
    p.add_argument("--until", type=positive, metavar="T", help="end tick (exclusive; default 1440)")
    p.set_defaults(func=cmd_replay)
