"""CPU time of a process tree through libproc (macOS)."""

import os
import platform
import subprocess
import sys
import time

import pytest

from meridian import libproc

IS_DARWIN = platform.system() == "Darwin"


def test_mach_ticks_convert_with_the_timebase_ratio():
    # Catches reading the Mach ticks as nanoseconds: Apple silicon's 125/3 ratio makes that 41x wrong.
    assert libproc.ticks_to_seconds(3_000_000_000, numer=125, denom=3) == pytest.approx(125.0)
    assert libproc.ticks_to_seconds(1_000_000_000, numer=1, denom=1) == pytest.approx(1.0)
    assert libproc.ticks_to_seconds(0, numer=125, denom=3) == 0.0


@pytest.mark.skipif(not IS_DARWIN, reason="libproc is macOS only")
def test_the_cpu_of_this_process_counts_what_it_burns_and_not_what_it_sleeps():
    before = libproc.tree_cpu_seconds(os.getpid())
    assert before is not None
    deadline = time.process_time() + 0.3
    while time.process_time() < deadline:
        pass
    burnt = libproc.tree_cpu_seconds(os.getpid())
    assert burnt - before >= 0.25
    time.sleep(0.5)
    assert libproc.tree_cpu_seconds(os.getpid()) - burnt < 0.15


@pytest.mark.skipif(not IS_DARWIN, reason="libproc is macOS only")
def test_a_missing_process_has_no_reading():
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    assert libproc.tree_cpu_seconds(child.pid) is None


@pytest.mark.skipif(not IS_DARWIN, reason="libproc is macOS only")
def test_a_live_child_and_a_waited_child_both_count():
    # Catches summing only the root process: the controller's helpers burn CPU too [PROTO-6].
    burn = "import time\nend = time.process_time() + 0.3\nwhile time.process_time() < end: pass\n"
    parent_source = (
        "import subprocess, sys, time\n"
        f"child = subprocess.Popen([sys.executable, '-c', {burn!r} + 'time.sleep(60)'])\n"
        f"subprocess.run([sys.executable, '-c', {burn!r}])\n"
        "time.sleep(60)\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", parent_source])
    try:
        deadline = time.monotonic() + 20
        reading = 0.0
        while time.monotonic() < deadline and reading < 0.55:
            time.sleep(0.1)
            reading = libproc.tree_cpu_seconds(parent.pid) or 0.0
        assert reading >= 0.55  # 0.3 live child + 0.3 waited child, less scheduling slack
    finally:
        parent.kill()
        parent.wait()
