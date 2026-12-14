"""The behavioral suite rejects each of the six single-bug variants of engine A that make up the task's
starter (design 06-P6 part P6a item 1; `qa/incorrect_controls/starter_*`, recorded in
`qa/incorrect_controls/STARTER_BUGS.md`).

Each test builds engine A with one variant applied (as `test_suite_mutants.py` does) and runs the
suite filtered to the family that catches the bug (`--only`), which is a subset of the full suite:
a variant that fails it fails the full suite. The full-suite counts per variant are in
STARTER_BUGS.md. Every test that builds is marked `slow`.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from authoring.testsupport import builds, mutants, scratch

_REPO_ROOT = Path(__file__).resolve().parents[3]
_ENGINE_A = _REPO_ROOT / "reference_solutions" / "journal_oriented"

# variant: (suite prefix, a case that must fail, a text its message must contain, cases that must pass)
SIGNATURES = {
    "starter_no_torn_tail": ("single:T1:", "single:T1:op0:k1:torn:same:direct", "engine down", ()),
    "starter_journal_first": ("single:T3:", "single:T3:op2:k1:plain:same:direct", "'seq': 1,", ()),
    "starter_drops_receipts": ("fixed:", "fixed:duplicate-of-a-compacted-id-returns-the-original-receipt",
                               "'committed'", ("fixed:template-T5",)),
    "starter_drops_pin_images": ("fixed:", "fixed:pinned-snapshot-below-the-horizon", "'unavailable': True",
                                 ("fixed:audit-across-compaction",)),
    "starter_memory_pins": ("fixed:", "fixed:restart-between-every-op-T2", "'unavailable': True",
                            ("fixed:pinned-snapshot-below-the-horizon",)),
    "starter_keeps_stale": ("single:T3:", "single:T3:op2:k1:plain:same:direct", "'seq': 5,", ()),
}


@pytest.mark.slow
@pytest.mark.parametrize("name", sorted(SIGNATURES))
def test_the_suite_rejects_the_single_bug_variant(name, tmp_path):
    # catches: a starter bug the hidden suite cannot see, and a variant that is caught only for a
    # reason other than its own bug (the signature names the bug's own symptom)
    prefix, case, text, passing = SIGNATURES[name]
    root = Path(os.environ["AEGIS_BUILD"])
    with scratch.Scope(name) as owner:
        owner.add(root / "mutants" / name)
        owner.add(root / f"variant-{name}")
        binary = builds.build(_ENGINE_A, mutants.materialize(name), name=f"variant-{name}")
        out = tmp_path / "results.json"
        proc = subprocess.run([sys.executable, "-m", "verifier.behavioral.run_suite", "--bin", str(binary),
                               "--out", str(out), "--only", prefix, "--work", str(tmp_path)],
                              capture_output=True, text=True, cwd=_REPO_ROOT, timeout=1200)
    assert proc.returncode == 1, (proc.returncode, proc.stdout[-2000:], proc.stderr[-2000:])
    failures = {f["case"]: f["message"] for f in json.loads(out.read_text())["failures"]}
    assert case in failures, sorted(failures)[:10]
    assert text in failures[case], failures[case]
    for other in passing:
        assert other not in failures, (other, failures.get(other))
    assert not any(m.startswith("infrastructure:") for m in failures.values()), \
        [m for m in failures.values() if m.startswith("infrastructure:")][:3]
