"""Build the incident: run the shipped controller through the history and write the incident bundle.

    PYTHONPATH=src uv run python -m authoring.incident.build build [OUT]

writes, under `OUT` (default `build`):

- `incident/snapshot/state.sqlite`: the platform state after tick 1439;
- `incident/evidence/*.jsonl`: the evidence files of `operations.md`;
- `incident/replay/history.json`: the history as a scenario file;
- `incident_private/observation.jsonl`: the full observation log of the run (author-only, never shipped).
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from authoring.incident import evidence
from authoring.incident import schedule as S
from authoring.incident.alerts import scan
from authoring.incident.history import incident_scenario
from authoring.incident.metrics import make_metrics
from authoring.incident.tickets import make_tickets
from independent_oracle.policy_model import PolicyOracle
from meridian import scenario as scenario_io
from meridian.runtime import run_scenario
from meridian.sources import SourceStore

__all__ = ["CONTROLLER", "EVIDENCE_FILES", "main"]

CONTROLLER = Path(__file__).resolve().parents[3] / "controller"
EVIDENCE_FILES = (
    "events", "deliveries", "replica_changes", "acks", "controller_log", "ops", "audit", "audit_segments",
    "alerts", "tickets", "metrics",
)  # fmt: skip


def _dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="ascii", newline="\n") as handle:
        for record in records:
            handle.write(_dumps(record) + "\n")


def _subject_of(versions: list[dict[str, Any]]):
    store = SourceStore()
    store.load_versions([dict(v) for v in versions])

    def subject_of(account: str, t: int) -> str | None:
        record = store.get("accounts", account, t)
        return None if record is None else record["subject_id"]

    return subject_of


def write_evidence(log: list[dict[str, Any]], directory: Path) -> dict[str, list[dict[str, Any]]]:
    """Derive every evidence file from the observation log `log` and write it under `directory`."""
    versions = evidence.versions(log)
    end_tick = next(r for r in log if r["k"] == "header")["end_tick"]
    audit = evidence.audit(log)
    requests = [r for r in log if r["k"] == "request"]
    effects = [r for r in log if r["k"] == "effect"]
    files = {
        "events": evidence.events(log),
        "deliveries": evidence.deliveries(log),
        "replica_changes": evidence.replica_changes(log),
        "acks": evidence.acks(log),
        "controller_log": evidence.controller_log(log),
        "ops": evidence.ops(log),
        "audit": audit,
        "audit_segments": evidence.audit_segments(audit, end_tick),
        "alerts": scan(audit, versions),
        "tickets": make_tickets(requests, PolicyOracle(versions), S.SEED, subject_of=_subject_of(versions)),
        "metrics": make_metrics(requests, effects, hours=(end_tick - 1) // 60 + 1),
    }
    for name in EVIDENCE_FILES:
        _write_jsonl(directory / f"{name}.jsonl", files[name])
    return files


def main(out: Path, controller_dir: Path | None = None) -> Path:
    """Run the history with the shipped controller and write `out/incident/` and `out/incident_private/`."""
    out = Path(out)
    incident, private = out / "incident", out / "incident_private"
    for directory in (incident, private):
        if directory.exists():
            shutil.rmtree(directory)
    data = incident_scenario()
    scenario = scenario_io.from_json(data)
    replay = incident / "replay" / "history.json"
    scenario_io.save(scenario, replay)
    private.mkdir(parents=True)
    with tempfile.TemporaryDirectory(dir=private) as work:
        result = run_scenario(replay, Path(controller_dir or CONTROLLER), Path(work) / "run")
        if result.status != "completed":
            raise RuntimeError(f"the incident history did not complete: {result.status}")
        shutil.copyfile(result.obs_path, private / "observation.jsonl")
        (incident / "snapshot").mkdir(parents=True)
        shutil.copyfile(Path(result.final_snapshot) / "state.sqlite", incident / "snapshot" / "state.sqlite")
    log = [json.loads(line) for line in (private / "observation.jsonl").read_text(encoding="ascii").splitlines()]
    write_evidence(log, incident / "evidence")
    return incident


if __name__ == "__main__":  # pragma: no cover
    if len(sys.argv) < 2 or sys.argv[1] != "build":
        sys.exit("usage: python -m authoring.incident.build build [OUT]")
    main(Path(sys.argv[2] if len(sys.argv) > 2 else "build"))
