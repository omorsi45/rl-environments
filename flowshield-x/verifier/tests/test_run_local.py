"""M2.6: ``run_local.sh``, the native emulator of the Harbor mount + reward contract (no Docker).

The fast path (``--scenario short --pairs P6,P7``) runs by default. The full L6 grade with every pair is
the real gate and takes a few minutes: set ``FLOWSHIELD_FULL=1`` to include it.
"""

import os
import shlex
import subprocess
import sys
import time

import pytest

from conftest import ROOT, reference_command

SCRIPT = ROOT / "run_local.sh"
FAST = ["--scenario", "short", "--pairs", "P6,P7"]


def _local(*args, timeout=1500):
    started = time.monotonic()
    done = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, cwd="/tmp",
                          env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": os.environ.get("HOME", "/")},
                          timeout=timeout)
    return done, time.monotonic() - started


def _reward_line(done) -> str:
    return done.stdout.strip().splitlines()[-1]


def test_run_local_scores_reference_a_zero_on_the_partial_fast_path():
    # the fast path is a partial grade (short scenario, two pairs), a diagnostic that is never a pass (S3);
    # the full L6 grade with every pair is the real reward-1 gate, below.
    done, _ = _local(*FAST)
    assert done.returncode == 0, done.stderr
    assert _reward_line(done) == "reward=0", done.stdout


def test_run_local_scores_the_no_op_stub_zero():
    done, _ = _local("--noop", *FAST)
    assert done.returncode == 0, done.stderr
    assert _reward_line(done) == "reward=0", done.stdout


def test_run_local_accepts_a_candidate_command_override(tmp_path):
    done, _ = _local("--candidate-cmd", f"{shlex.quote(sys.executable)} -c 'import sys; sys.exit(0)'",
                     "--reward-dir", str(tmp_path / "out"), *FAST)
    assert _reward_line(done) == "reward=0"
    assert (tmp_path / "out" / "reward.txt").read_text() == "0"
    assert (tmp_path / "out" / "reward.json").is_file()


def test_run_local_keeps_nothing_behind_by_default():
    before = {p for p in os.listdir("/tmp") if p.startswith("flowshield-local.")}
    _local("--noop", *FAST)
    after = {p for p in os.listdir("/tmp") if p.startswith("flowshield-local.")}
    assert after <= before


def test_run_local_rejects_an_unknown_option():
    done, _ = _local("--bogus")
    assert done.returncode == 2 and "unknown option" in done.stderr


@pytest.mark.skipif(not os.environ.get("FLOWSHIELD_FULL"), reason="full L6 grade: set FLOWSHIELD_FULL=1")
def test_full_l6_grade_with_every_pair_scores_reference_a_one_and_the_no_op_zero():
    done, seconds = _local()
    print(f"full L6 + pairs grade of reference A: {seconds:.0f} s")
    assert _reward_line(done) == "reward=1", done.stdout
    zero, _ = _local("--noop")
    assert _reward_line(zero) == "reward=0", zero.stdout
