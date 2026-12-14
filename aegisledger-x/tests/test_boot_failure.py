"""Boot failure looks the same on every CLI path: `{"down":true}` on stdout, exit 4,
and the data files stay unchanged. The down engine cannot boot when file 3 holds a slot."""

import subprocess

import pytest


@pytest.fixture
def down(down_bin, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "file3.slots").write_text("ok pin 0\n")

    def snapshot():
        return {p.name: p.read_bytes() for p in sorted(data.iterdir())}

    def run(args, stdin=""):
        proc = subprocess.run(
            [str(down_bin), args[0], "--data", str(data), *args[1:]],
            input=stdin,
            capture_output=True,
            text=True,
        )
        return proc.returncode, proc.stdout, proc.stderr

    return run, snapshot


def test_run_prints_down_and_exits_4(down):
    run, snapshot = down
    before = snapshot()
    code, out, _ = run(["run"], stdin="read 0\n")
    assert (code, out) == (4, '{"down":true}\n')
    assert snapshot() == before


def test_run_crash_op_on_failed_boot_prints_down_and_exits_4(down):
    run, snapshot = down
    before = snapshot()
    code, out, _ = run(["run", "--crash-op", "0", "--crash-k", "0"], stdin="read 0\n")
    assert (code, out) == (4, '{"down":true}\n')
    assert snapshot() == before


def test_recover_on_failed_boot_prints_down_and_exits_4(down):
    run, snapshot = down
    before = snapshot()
    code, out, _ = run(["recover"])
    assert (code, out) == (4, '{"down":true}\n')
    assert snapshot() == before
