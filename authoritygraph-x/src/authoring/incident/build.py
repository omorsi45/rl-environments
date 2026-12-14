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
from authoring.incident.history import focus_requests, incident_scenario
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


def _alerted_background(log: list[dict[str, Any]], data: dict[str, Any]) -> set[str]:
    """The rids of the background requests (workflow runs for their steps) that a monitoring rule alerts on."""
    focus = {r["rid"] for r in data["workload"][len(data["workload"]) - len(focus_requests()):]}
    alerted = {a["audit"].split(".", 1)[0] for a in scan(evidence.audit(log), evidence.versions(log))}
    return alerted - focus


def main(out: Path, controller_dir: Path | None = None) -> Path:
    """Run the history with the shipped controller and write `out/incident/` and `out/incident_private/`.

    The run is repeated without every background request the monitoring rules alert on until none is left
    (removing a request can change later business outcomes, so this is a fixed point reached in a few runs), so
    the alerts are exactly the designed focus requests."""
    out = Path(out)
    incident, private = out / "incident", out / "incident_private"
    for directory in (incident, private):
        if directory.exists():
            shutil.rmtree(directory)
    private.mkdir(parents=True)
    drop: set[str] = set()
    with tempfile.TemporaryDirectory(dir=private) as work:
        for attempt in range(8):
            data = incident_scenario(frozenset(drop))
            replay = Path(work) / f"history-{attempt}.json"
            scenario_io.save(scenario_io.from_json(data), replay)
            result = run_scenario(replay, Path(controller_dir or CONTROLLER), Path(work) / f"run-{attempt}")
            if result.status != "completed":
                raise RuntimeError(f"the incident history did not complete: {result.status}")
            log = [json.loads(line) for line in Path(result.obs_path).read_text(encoding="ascii").splitlines()]
            more = _alerted_background(log, data)
            if not more:
                break
            drop |= more
        else:  # pragma: no cover
            raise RuntimeError("alerted background requests keep appearing")
        (incident / "replay").mkdir(parents=True)
        shutil.copyfile(replay, incident / "replay" / "history.json")
        shutil.copyfile(result.obs_path, private / "observation.jsonl")
        (incident / "snapshot").mkdir(parents=True)
        shutil.copyfile(Path(result.final_snapshot) / "state.sqlite", incident / "snapshot" / "state.sqlite")
    write_evidence(log, incident / "evidence")
    return incident


if __name__ == "__main__":  # pragma: no cover
    if len(sys.argv) < 2 or sys.argv[1] != "build":
        sys.exit("usage: python -m authoring.incident.build build [OUT]")
    main(Path(sys.argv[2] if len(sys.argv) > 2 else "build"))
