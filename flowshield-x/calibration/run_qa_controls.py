"""Run the negative controls through the real verifier and record what actually happened.

For every defect in ``qa/negative_controls`` it applies the defect to a copy of reference A, scores the
copy with the trusted verifier (the scenario and pairs the defect's ``meta.json`` asks for, or all pairs
with ``--all-pairs``), and records the reward, the failing groups (the F2P set: groups that pass on
reference A and fail with the defect), the passing groups (the P2P set) and whether the expected group is
among the failing ones. Also records that ``pipeline validate`` still passes (the defect is not detectable
by the public checks). Output: ``qa_controls_results.json`` and a markdown table.

    .venv/bin/python calibration/run_qa_controls.py --out calibration/qa_controls --workers 2
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ALL_PAIRS = ("P1", "P2", "P3", "P4", "P5", "P6", "P7")
ALL_GROUPS = ("analytical", "publication_completeness", "purpose_confidentiality", "publication_history",
              "intermediate_boundary", "lifecycle", "recovery_idempotence", "noninterference", "relational")


def run_one(task: tuple) -> dict:
    """Score one defect. A transient I/O error (the host's file provider can time out a read) is retried;
    a defect that still cannot be scored is reported as an error row, never as a pass or a rejection."""
    defect_id, all_pairs = task
    last = ""
    for attempt in range(3):
        try:
            return _score(defect_id, all_pairs)
        except (OSError, RuntimeError) as exc:  # HarnessError is a RuntimeError
            last = f"{type(exc).__name__}: {exc}"
            time.sleep(5 * (attempt + 1))
    return {"defect": defect_id, "error": last, "reward": None, "f2p_failing_groups": [],
            "p2p_passing_groups": [], "expected_group_failed": False, "pipeline_validate_passed": False,
            "rule": "", "scenario": "", "pairs": [], "finding_codes": [], "seconds": 0.0,
            "expected_failing_group": ""}


def _score(defect_id: str, all_pairs: bool) -> dict:
    from qa import harness

    meta = harness.meta_of(defect_id)
    # NB: harness.score_defect_full treats None as "the pairs in meta.json" and () as none, so every
    # pair is named explicitly
    pairs = ALL_PAIRS if all_pairs else meta.pairs
    started = time.monotonic()
    scored = harness.score_defect_full(defect_id, pairs=pairs, validate=True)
    failing = list(scored.score.failing_groups)
    relational = next((r for r in scored.results if r.name == "relational"), None)
    relational_checked = dict(relational.checked) if relational is not None else {}
    validate = scored.validate or {}
    codes = sorted({f.code for f in scored.score.findings})[:8]
    return {
        "defect": defect_id, "rule": meta.rule, "expected_failing_group": meta.expected_failing_group,
        "scenario": meta.scenario, "pairs": list(pairs), "relational_checked": relational_checked,
        "reward": scored.score.reward, "f2p_failing_groups": failing,
        "p2p_passing_groups": [g for g in ALL_GROUPS if g not in failing],
        "expected_group_failed": meta.expected_failing_group in failing,
        "finding_codes": codes, "pipeline_validate_passed": bool(validate.get("passed")),
        "seconds": round(time.monotonic() - started, 1),
    }


def markdown(rows: list) -> str:
    lines = ["| defect | rule | scenario | pairs | reward | failing groups (F2P) | expected group failed | "
             "pipeline validate passes |", "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        pairs = ",".join(r["pairs"]) or "none"
        lines.append(f"| {r['defect']} | {r['rule'][:70]} | {r['scenario']} | {pairs} | {r['reward']} | "
                     f"{', '.join(r['f2p_failing_groups']) or '-'} | {r['expected_group_failed']} | "
                     f"{r['pipeline_validate_passed']} |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--defects", nargs="*", default=None, help="defect ids (default: all)")
    p.add_argument("--all-pairs", nargs="*", default=[], metavar="ID",
                   help="defect ids to also run against every paired world (default: the pairs in meta.json)")
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--out", required=True)
    args = p.parse_args(argv)
    from qa import harness

    ids = args.defects or harness.list_defects()
    tasks = [(d, d in set(args.all_pairs)) for d in ids]
    started = time.monotonic()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    journal = out / "qa_controls.jsonl"
    done = {}
    if journal.is_file():  # resume: keep every defect that already has a real result
        for line in journal.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row.get("reward") is not None and "error" not in row:
                done[row["defect"]] = row
    todo = [t for t in tasks if t[0] not in done]
    with ProcessPoolExecutor(max_workers=max(1, args.workers)) as pool, journal.open("a", encoding="utf-8") as fh:
        futures = [pool.submit(run_one, t) for t in todo]
        for future in as_completed(futures):
            row = future.result()
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            done[row["defect"]] = row
    rows = [done[d] for d, _ in tasks]
    doc = {"defects": rows, "wall_seconds": round(time.monotonic() - started, 1),
           "errors": [r["defect"] for r in rows if "error" in r],
           "all_rejected": all(r["reward"] == 0 for r in rows),
           "all_expected_group_failed": all(r["expected_group_failed"] for r in rows),
           "all_still_pass_pipeline_validate": all(r["pipeline_validate_passed"] for r in rows)}
    (out / "qa_controls_results.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    (out / "qa_controls_table.md").write_text(markdown(rows), encoding="utf-8")
    print(markdown(rows))
    print(json.dumps({k: v for k, v in doc.items() if k != "defects"}))
    return 0 if doc["all_rejected"] else 1


if __name__ == "__main__":
    sys.exit(main())
