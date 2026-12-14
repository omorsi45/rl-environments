"""CLI tests that drive the compiled toy-engine binary.

The toy engine is a runtime fixture, not a correct engine: its recovery counts every
slot of file 0, bad ones included. These tests check the runtime around the engine:
parsing, event numbering, crash simulation, persistence and exit codes.
"""

import json
import subprocess

import pytest


@pytest.fixture
def cli(toy_bin, tmp_path):
    data = tmp_path / "data"
    data.mkdir()

    class Cli:
        dir = data

        @staticmethod
        def run(args, stdin=""):
            """Run the binary with `args`; return (exit code, stdout lines, stderr)."""
            proc = subprocess.run(
                [str(toy_bin), *[str(a) for a in args]],
                input=stdin,
                capture_output=True,
                text=True,
            )
            return proc.returncode, proc.stdout.splitlines(), proc.stderr

        @classmethod
        def on_data(cls, *args, stdin=""):
            return cls.run([args[0], "--data", str(data), *args[1:]], stdin)

        @classmethod
        def files(cls):
            code, out, _ = cls.on_data("inspect")
            assert code == 0
            assert len(out) == 1
            return json.loads(out[0])["files"]

        @classmethod
        def write_file(cls, index, name_suffix, lines):
            path = data / f"file{index}.slots{name_suffix}"
            path.write_text("".join(line + "\n" for line in lines))

    return Cli


TWO_COMMITS = "commit 5 1=2\ncommit 5 1=2\n"


def test_clean_run_persists_every_commit(cli):
    code, out, _ = cli.on_data("run", stdin=TWO_COMMITS)
    assert code == 0
    assert out == ['{"ok":true}', '{"ok":true}']
    assert cli.files()[0] == ["ok txn 1 5 1:2", "ok txn 2 5 1:2"]


def test_torn_crash_leaves_bad_slot_and_recovery_counts_it(cli):
    code, out, _ = cli.on_data("run", "--crash-op", "1", "--crash-k", "0", "--torn", stdin=TWO_COMMITS)
    assert code == 3
    assert out == ['{"ok":true}']
    assert cli.files()[0] == ["ok txn 1 5 1:2", "bad"]
    code, out, _ = cli.on_data("run", stdin="read 0\n")
    assert code == 0
    assert out == ['{"value":2}']


def test_crash_without_torn_applies_only_the_prefix(cli):
    code, out, _ = cli.on_data("run", "--crash-op", "1", "--crash-k", "0", stdin=TWO_COMMITS)
    assert code == 3
    assert cli.files()[0] == ["ok txn 1 5 1:2"]


def test_torn_crash_inside_checkpoint(cli):
    code, out, _ = cli.on_data("run", "--crash-op", "0", "--crash-k", "1", "--torn", stdin="checkpoint\n")
    assert code == 3
    assert out == []
    files = cli.files()
    assert files[1] == ["ok pin 0"]
    assert files[2] == ["bad"]


def test_cut_past_the_end_does_not_tear(cli):
    code, _, _ = cli.on_data("run", "--crash-op", "0", "--crash-k", "5", "--torn", stdin="checkpoint\n")
    assert code == 3
    files = cli.files()
    assert files[1] == ["ok pin 0"]
    assert files[2] == ["ok horizon 0"]


def test_crash_op_beyond_the_input_is_a_clean_run(cli):
    code, out, _ = cli.on_data("run", "--crash-op", "9", "--crash-k", "0", stdin=TWO_COMMITS)
    assert code == 0
    assert out == ['{"ok":true}', '{"ok":true}']


def test_blank_and_unparseable_lines_do_not_count_as_ops(cli):
    stdin = "\n   \nnonsense\ncommit 5 1=2\ncommit 5 1=2\n"
    code, out, _ = cli.on_data("run", "--crash-op", "1", "--crash-k", "0", stdin=stdin)
    assert code == 3
    assert out == ['{"error":"parse"}', '{"ok":true}']
    assert len(cli.files()[0]) == 1


def test_remaining_lines_after_the_crash_are_not_run(cli):
    stdin = "commit 5 1=2\ncommit 5 1=2\ncommit 5 1=2\n"
    code, _, _ = cli.on_data("run", "--crash-op", "1", "--crash-k", "1", stdin=stdin)
    assert code == 3
    assert cli.files()[0] == ["ok txn 1 5 1:2", "ok txn 2 5 1:2"]


def test_last_line_without_newline_is_an_op(cli):
    code, out, _ = cli.on_data("run", stdin="commit 5 1=2")
    assert code == 0
    assert out == ['{"ok":true}']


def test_trace_writes_counts_every_write_of_the_event(cli):
    code, _, err = cli.on_data("run", "--trace-writes", stdin="checkpoint\n")
    assert code == 0
    assert "writes 2" in err


def test_trace_writes_includes_recovery_writes(cli):
    cli.write_file(1, "", ["ok pin 3"])
    code, _, err = cli.on_data("run", "--trace-writes", stdin="checkpoint\n")
    assert code == 0
    assert "writes 3" in err


def test_trace_writes_on_the_crash_event(cli):
    code, _, err = cli.on_data(
        "run", "--trace-writes", "--crash-op", "0", "--crash-k", "0", stdin="checkpoint\n"
    )
    assert code == 3
    assert "writes 2" in err


def test_recover_with_a_cut_is_a_crash(cli):
    cli.write_file(1, "", ["ok pin 3"])
    code, out, _ = cli.on_data("recover", "--crash-k", "0", "--torn")
    assert code == 3
    assert out == []
    assert cli.files()[1] == ["ok pin 3"]


def test_recover_runs_the_recovery_writes_to_completion(cli):
    cli.write_file(1, "", ["ok pin 3"])
    code, out, _ = cli.on_data("recover")
    assert code == 0
    assert out == []
    assert cli.files()[1] == []


def test_recover_trace_writes(cli):
    cli.write_file(1, "", ["ok pin 3"])
    code, _, err = cli.on_data("recover", "--trace-writes")
    assert code == 0
    assert "writes 1" in err


def test_stale_tmp_file_is_ignored(cli):
    cli.write_file(0, ".tmp", ["ok pin 9"])
    assert cli.files()[0] == []
    code, out, _ = cli.on_data("run", stdin="read 0\n")
    assert code == 0
    assert out == ['{"value":0}']


def test_non_canonical_slot_text_loads_as_bad(cli):
    cli.write_file(0, "", ["ok pin 01"])
    assert cli.files()[0] == ["bad"]


def test_inspect_on_an_empty_dir(cli):
    assert cli.files() == [[], [], [], []]


def test_state_survives_between_processes(cli):
    cli.on_data("run", stdin="commit 5 1=2\n")
    code, out, _ = cli.on_data("run", stdin="commit 5 1=2\nread 0\n")
    assert code == 0
    assert out == ['{"ok":true}', '{"value":2}']
    assert len(cli.files()[0]) == 2


def test_no_tmp_file_is_left_after_a_run(cli):
    cli.on_data("run", stdin=TWO_COMMITS)
    assert sorted(p.name for p in cli.dir.iterdir()) == ["file0.slots"]


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["frobnicate", "--data", "D"],
        ["run", "--data", "D", "--bogus"],
        ["run"],
        ["run", "--data", "D", "--crash-op", "1"],
        ["run", "--data", "D", "--crash-k", "0"],
        ["run", "--data", "D", "--torn"],
        ["run", "--data", "D", "--crash-op", "x", "--crash-k", "0"],
        ["run", "--data", "D", "--crash-op", "01", "--crash-k", "0"],
        ["run", "--data", "D", "--crash-op", "1", "--crash-k", "-1"],
        ["recover", "--data", "D", "--torn"],
        ["recover"],
        ["recover", "--data", "D", "--crash-op", "0"],
        ["inspect"],
        ["inspect", "--data", "D", "--torn"],
        ["run", "--data"],
    ],
)
def test_usage_errors_exit_2(cli, args):
    code, out, err = cli.run(args)
    assert code == 2
    assert out == []
    assert err.strip() != ""


def test_run_crash_cut_counts_recovery_writes_first(cli):
    # Recovery writes come before the op's writes in the crash cut: k=1 keeps only
    # recovery's `replace 1 []`; the checkpoint's own writes never land.
    cli.write_file(1, "", ["ok pin 3"])
    code, out, _ = cli.on_data("run", "--crash-op", "0", "--crash-k", "1", stdin="checkpoint\n")
    assert code == 3 and out == []
    files = cli.files()
    assert files[1] == [] and files[2] == []


def test_run_crash_cut_two_includes_first_op_write(cli):
    cli.write_file(1, "", ["ok pin 3"])
    code, _, _ = cli.on_data("run", "--crash-op", "0", "--crash-k", "2", stdin="checkpoint\n")
    assert code == 3
    files = cli.files()
    assert files[1] == ["ok pin 0"] and files[2] == []


def test_memory_carries_across_ops_in_one_process(cli):
    # Only the first op of a process boots through recovery.
    cli.write_file(1, "", ["ok pin 3"])
    code, out, err = cli.on_data("run", "--trace-writes", stdin="checkpoint\ncheckpoint\n")
    assert code == 0 and out == ['{"ok":true}', '{"ok":true}']
    assert [l for l in err.splitlines() if l.startswith("writes")] == ["writes 3", "writes 2"]


def test_data_flag_value_cannot_be_another_flag(cli):
    code, _, err = cli.run(["run", "--data", "--torn"])
    assert code == 2 and "usage" in err
