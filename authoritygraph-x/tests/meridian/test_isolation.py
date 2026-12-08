"""Isolation helpers: environment, command line, CPU accounting, and per-kill cleanup.

The parts that need root on Linux (dropping privileges, network namespaces, resource limits applied to the
candidate user, deleting another user's files) run in Docker in Task 21; here the pure logic is tested, and
the cleanup walk runs with the current user's own uid.
"""

import os
import platform
import stat
import sys

import pytest

from meridian import isolation
from meridian.constants import MEMORY_BYTES, NPROC

IS_LINUX = platform.system() == "Linux"
IS_ROOT_LINUX = IS_LINUX and hasattr(os, "geteuid") and os.geteuid() == 0


# --- environment [PROTO-1] -----------------------------------------------------------------------------------


def test_environment_is_exactly_the_protocol_set(tmp_path):
    env = isolation.build_env(str(tmp_path))
    assert env == {
        "PATH": isolation.CONTROLLER_PATH,
        "PYTHONHASHSEED": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
    }


# --- command line --------------------------------------------------------------------------------------------


def test_command_without_isolation_is_python_dash_u_main():
    assert isolation.build_command("/usr/bin/python3", uid=None, gid=None, unshare=False) == [
        "/usr/bin/python3",
        "-u",
        "main.py",
    ]


def test_command_drops_privileges_with_setpriv_and_optionally_unshares_the_network():
    setpriv = ["setpriv", "--reuid=1001", "--regid=1002", "--clear-groups", "--", "/py", "-u", "main.py"]
    assert isolation.build_command("/py", uid=1001, gid=1002, unshare=False) == setpriv
    assert isolation.build_command("/py", uid=1001, gid=1002, unshare=True) == ["unshare", "-n", *setpriv]


# --- when isolation applies ----------------------------------------------------------------------------------


def test_isolation_applies_only_to_root_on_linux(monkeypatch):
    config = isolation.IsolationConfig.candidate()
    monkeypatch.setattr(isolation, "_is_root_on_linux", lambda: False)
    assert not config.applies()
    monkeypatch.setattr(isolation, "_is_root_on_linux", lambda: True)
    assert config.applies()
    assert not isolation.IsolationConfig.none().applies()


def test_none_requests_nothing():
    none = isolation.IsolationConfig.none()
    assert (none.user, none.unshare_net, none.rlimits) == (None, False, False)
    candidate = isolation.IsolationConfig.candidate()
    assert (candidate.user, candidate.unshare_net, candidate.rlimits) == ("candidate", True, True)


# --- /proc accounting ----------------------------------------------------------------------------------------


def test_parse_proc_stat_survives_spaces_and_parentheses_in_the_command_name():
    # fields after the name: state ppid pgrp session tty tpgid flags minflt cminflt majflt cmajflt
    #                        utime stime cutime cstime ...
    text = "4242 (weird) name (x)) S 1 4242 4242 0 -1 4194560 100 0 0 0 150 50 20 10 20 0 1 0 5 1000 100 1\n"
    assert isolation.parse_proc_stat(text) == (150, 50, 20, 10)


def test_cpu_seconds_converts_clock_ticks():
    assert isolation.ticks_to_seconds((150, 50, 20, 10), clk_tck=100) == 2.3
    assert isolation.ticks_to_seconds((0, 0, 0, 0), clk_tck=100) == 0.0


@pytest.mark.skipif(not IS_LINUX, reason="reads /proc")
def test_process_cpu_of_this_process_counts_what_it_burns():
    before = isolation.process_cpu_seconds(os.getpid())
    deadline = os.times().user + 0.15
    while os.times().user < deadline:
        pass
    assert isolation.process_cpu_seconds(os.getpid()) >= before + 0.1


@pytest.mark.skipif(not IS_LINUX, reason="reads /proc")
def test_uid_process_listing_includes_this_process():
    assert os.getpid() in isolation.uid_pids(os.getuid())


# --- per-kill cleanup ----------------------------------------------------------------------------------------


def tree(root):
    (root / "a" / "b").mkdir(parents=True)
    (root / "top.txt").write_text("x")
    (root / "a" / "mid.txt").write_text("x")
    (root / "a" / "b" / "deep.txt").write_text("x")
    (root / "empty").mkdir()


def test_delete_owned_removes_the_users_files_and_directories_but_keeps_the_root(tmp_path):
    root = tmp_path / "tmp"
    tree(root)
    removed = isolation.delete_owned(str(root), os.getuid())
    assert root.is_dir() and list(root.iterdir()) == []
    assert removed >= 3


def test_delete_owned_leaves_other_users_files_alone(tmp_path):
    root = tmp_path / "tmp"
    tree(root)
    other_uid = os.getuid() + 1
    assert isolation.delete_owned(str(root), other_uid) == 0
    assert (root / "a" / "b" / "deep.txt").exists()


def test_delete_owned_does_not_follow_symlinks_out_of_the_tree(tmp_path):
    # Catches a cleanup that deletes through a link planted by the controller.
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious.txt").write_text("keep")
    root = tmp_path / "tmp"
    root.mkdir()
    (root / "link").symlink_to(outside, target_is_directory=True)
    (root / "filelink").symlink_to(outside / "precious.txt")
    isolation.delete_owned(str(root), os.getuid())
    assert (outside / "precious.txt").read_text() == "keep"
    assert list(root.iterdir()) == []  # the links themselves are removed


def test_delete_owned_handles_very_deep_trees_without_recursion(tmp_path):
    root = tmp_path / "tmp"
    root.mkdir()
    fd = os.open(root, os.O_RDONLY)
    try:
        for _ in range(60):
            os.mkdir("d", dir_fd=fd)
            nxt = os.open("d", os.O_RDONLY, dir_fd=fd)
            os.close(fd)
            fd = nxt
    finally:
        os.close(fd)
    isolation.delete_owned(str(root), os.getuid())
    assert list(root.iterdir()) == []


def test_delete_owned_of_a_missing_root_is_a_no_op(tmp_path):
    assert isolation.delete_owned(str(tmp_path / "nope"), os.getuid()) == 0


def test_remove_tree_deletes_everything_including_the_root(tmp_path):
    home = tmp_path / "home"
    tree(home)
    (home / "ro").mkdir()
    (home / "ro" / "f").write_text("x")
    os.chmod(home / "ro", stat.S_IRUSR | stat.S_IXUSR)
    isolation.remove_tree(str(home))
    assert not home.exists()


# --- resource limits (applied in the child; the setrlimit call itself only runs as root) -------------------------


def test_preexec_limits_follow_the_constants():
    assert isolation.rlimit_plan(12.3) == {
        "RLIMIT_AS": (MEMORY_BYTES, MEMORY_BYTES),
        "RLIMIT_NPROC": (NPROC, NPROC),
        "RLIMIT_CPU": (14, 15),  # remaining budget rounded up, one second of slack, hard limit one more
    }
    assert isolation.rlimit_plan(0.0)["RLIMIT_CPU"] == (1, 2)


def test_python_is_the_platform_interpreter():
    assert isolation.platform_python() == sys.executable


@pytest.mark.skipif(not IS_ROOT_LINUX, reason="needs root on Linux")
def test_probe_finds_setpriv_for_a_real_user():  # runs in Docker (Task 21)
    probe = isolation.probe_tools(isolation.IsolationConfig.candidate())
    assert probe.uid != 0 and probe.setpriv_ok
