"""The acceptance gate: reference B scores reward 1 under the trusted verifier on the full L6 scenario
and every paired world, driven only through its command line (about two minutes).

Failure mode caught: a "second valid implementation" that only passes because the verifier recognizes
reference A's structure instead of grading observable behavior.
"""

import json
import os
import subprocess

import pytest

from conftest import REFERENCE_B

ROOT = REFERENCE_B.parent


@pytest.mark.slow
def test_reference_b_scores_reward_one_on_l6_and_every_pair(tmp_path):
    python = ROOT / ".venv" / "bin" / "python"
    command = f"PYTHONPATH=reference_b '{python}' -m northstar_b"
    reward_dir = tmp_path / "reward"
    done = subprocess.run(
        ["bash", str(ROOT / "run_local.sh"), "--candidate-cmd", command, "--reward-dir", str(reward_dir)],
        capture_output=True, text=True, cwd="/tmp", timeout=1700,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": os.environ.get("HOME", "/")})
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().splitlines()[-1] == "reward=1", done.stdout
    result = json.loads((reward_dir / "reward.json").read_text(encoding="utf-8"))
    assert result["failed_groups"] == [] and result["fixture_errors"] == 0 and result["grader_errors"] == 0
    assert result["run"]["scenario"] == "l6" and len(result["run"]["pairs"]) >= 6
    assert all(p["status"] == "passed" for p in result["pairs"]), [p["pair_id"] for p in result["pairs"]]
