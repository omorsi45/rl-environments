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


def test_command_drops_privileges_with_setpriv_and_gives_up_every_capability():
    # Catches a controller that can regain privileges (setuid binaries, file capabilities) or keep root's
    # capabilities in its bounding set.
    setpriv = [
        isolation.SETPRIV, "--reuid=1001", "--regid=1002", "--clear-groups", "--no-new-privs",
        "--inh-caps=-all", "--bounding-set=-all", "--", "/py", "-u", "main.py",
    ]  # fmt: skip
    assert isolation.build_command("/py", uid=1001, gid=1002, unshare=[]) == setpriv


def test_command_unshares_with_the_given_flags_around_setpriv():
    flags = isolation.unshare_flags(net=True, namespaces=True)
    command = isolation.build_command("/py", uid=1001, gid=1002, unshare=flags)
    assert command[: len(flags) + 1] == [isolation.UNSHARE, *flags]
    assert command[len(flags) + 1] == isolation.SETPRIV


def test_tools_are_absolute_paths_not_found_through_the_platform_path():
    # Catches a platform PATH that lets a planted `setpriv` or `unshare` run as root.
    assert os.path.isabs(isolation.SETPRIV) and os.path.isabs(isolation.UNSHARE)


def test_unshare_flags_give_a_fresh_network_ipc_and_pid_namespace_that_dies_with_unshare():
    # Catches IPC objects and processes that outlive a kill: the pid namespace's init is killed with unshare.
    flags = isolation.unshare_flags(net=True, namespaces=True)
    assert {"-n", "-i", "-p", "-f", "--kill-child", "--mount-proc"} <= set(flags)
    assert "-n" not in isolation.unshare_flags(net=False, namespaces=True)
    assert isolation.unshare_flags(net=False, namespaces=False) == []
    assert "-n" in isolation.unshare_flags(net=True, namespaces=False)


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
    assert (none.user, none.unshare_net, none.rlimits, none.namespaces) == (None, False, False, False)
    assert not none.requested
    candidate = isolation.IsolationConfig.candidate()
    assert (candidate.user, candidate.unshare_net, candidate.rlimits) == ("candidate", True, True)
    assert candidate.namespaces and candidate.requested
    assert not candidate.namespaces_optional  # a graded run never silently loses its namespaces


@pytest.mark.parametrize(
    "config",
    [
        isolation.IsolationConfig(user="candidate"),
        isolation.IsolationConfig(unshare_net=True),
        isolation.IsolationConfig(rlimits=True),
        isolation.IsolationConfig(namespaces=True),
        isolation.IsolationConfig.candidate(),
    ],
)
def test_requested_isolation_that_cannot_apply_is_refused_not_skipped(monkeypatch, config):
    # Catches isolation that fails open: the controller would run as the verifier's own user and could read
    # the private answers.
    monkeypatch.setattr(isolation, "_is_root_on_linux", lambda: False)
    with pytest.raises(isolation.IsolationError, match="cannot be applied"):
        config.require()


def test_nothing_requested_needs_nothing_and_applicable_isolation_passes(monkeypatch):
    monkeypatch.setattr(isolation, "_is_root_on_linux", lambda: False)
    isolation.IsolationConfig.none().require()  # the explicit development choice
    monkeypatch.setattr(isolation, "_is_root_on_linux", lambda: True)
    isolation.IsolationConfig.candidate().require()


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


STATUS = """Name:\t{name}
Umask:\t0022
State:\t{state}
Tgid:\t4242
Uid:\t{uids}
Gid:\t1001\t1001\t1001\t1001
"""


def status_text(uids="1001\t1001\t1001\t1001", state="S (sleeping)", name="python3"):
    return STATUS.format(name=name, state=state, uids=uids)


def test_parse_proc_status_reads_the_four_uids_and_the_state_letter():
    assert isolation.parse_proc_status(status_text("1\t2\t3\t4", "Z (zombie)")) == ("Z", (1, 2, 3, 4))
    assert isolation.parse_proc_status(status_text(name="we ird (x)\nUid:\t9\t9\t9\t9")) is not None


def make_proc(root, entries):
    """entries: pid -> (owner uid of the directory, status text). A fake /proc."""
    for pid, (_, text) in entries.items():
        (root / str(pid)).mkdir()
        (root / str(pid) / "status").write_text(text)
    (root / "self").mkdir()
    (root / "cpuinfo").write_text("x")


def test_uid_pids_matches_the_uid_lines_of_status_not_the_owner_of_the_proc_directory(tmp_path):
    # Catches the non-dumpable escape: prctl(PR_SET_DUMPABLE, 0) makes /proc/<pid> root-owned, so a sweep
    # keyed on the directory owner never sees (or kills) the process. Here every directory belongs to the
    # test user, as in a fake tree, and only the Uid line says whose process it is.
    make_proc(
        tmp_path,
        {
            10: (0, status_text("1001\t1001\t1001\t1001")),
            11: (0, status_text("0\t1001\t0\t1001")),  # effective uid 1001: setuid-style
            12: (0, status_text("0\t0\t1001\t0")),  # saved uid 1001: can switch back
            13: (0, status_text("0\t0\t0\t0")),
            14: (0, status_text("1001\t1001\t1001\t1001", "Z (zombie)")),
        },
    )
    assert sorted(isolation.uid_pids(1001, str(tmp_path))) == [10, 11, 12]


def test_uid_cpu_counts_processes_by_status_uid(tmp_path):
    make_proc(tmp_path, {10: (0, status_text()), 11: (0, status_text("5\t5\t5\t5"))})
    stat_line = "(py) S 1 1 1 0 -1 0 0 0 0 0 100 50 0 0 20 0 1 0 5 1000 100 1\n"
    for pid in (10, 11):
        (tmp_path / str(pid) / "stat").write_text(f"{pid} {stat_line}")
    seconds = isolation.uid_cpu_seconds(1001, exclude=-1, proc_root=str(tmp_path))
    assert seconds == 150 / os.sysconf("SC_CLK_TCK")


def test_kill_uid_processes_reports_whether_the_uid_is_clear(tmp_path, monkeypatch):
    # Catches a sweep that gives up silently: a survivor is a channel across restarts.
    make_proc(tmp_path, {10: (0, status_text())})
    killed = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append(pid))
    assert isolation.kill_uid_processes(1001, rounds=3, proc_root=str(tmp_path)) is False
    assert killed == [10, 10, 10]
    assert isolation.kill_uid_processes(4321, rounds=3, proc_root=str(tmp_path)) is True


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


# --- tools and namespaces -------------------------------------------------------------------------------------


class FakeEntry:
    pw_uid = 1001
    pw_gid = 1002


def fake_tools(monkeypatch, *, setpriv=True, unshare=True):
    monkeypatch.setattr(isolation.pwd, "getpwnam", lambda name: FakeEntry())
    monkeypatch.setattr(isolation, "_tool_available", lambda path: True)

    def works(command):
        if command[0] == isolation.UNSHARE:
            return unshare
        return setpriv

    monkeypatch.setattr(isolation, "_works", works)


def test_probe_refuses_when_unshare_cannot_create_the_namespaces(monkeypatch):
    # Catches a container without CAP_SYS_ADMIN that silently runs the controller with the host network.
    fake_tools(monkeypatch, unshare=False)
    with pytest.raises(isolation.IsolationError, match="unshare"):
        isolation.probe_tools(isolation.IsolationConfig.candidate())


def test_probe_lets_namespaces_be_optional_only_when_the_config_says_so(monkeypatch):
    fake_tools(monkeypatch, unshare=False)
    config = isolation.IsolationConfig(
        user="candidate", unshare_net=True, rlimits=True, namespaces=True, namespaces_optional=True
    )
    probe = isolation.probe_tools(config)
    assert (probe.net_ok, probe.namespaces_ok, probe.uid) == (False, False, 1001)


def test_probe_refuses_a_missing_tool(monkeypatch):
    fake_tools(monkeypatch)
    monkeypatch.setattr(isolation, "_tool_available", lambda path: path != isolation.SETPRIV)
    with pytest.raises(isolation.IsolationError, match="setpriv"):
        isolation.probe_tools(isolation.IsolationConfig.candidate())


def test_probe_refuses_when_setpriv_cannot_drop_privileges(monkeypatch):
    fake_tools(monkeypatch, setpriv=False)
    with pytest.raises(isolation.IsolationError, match="setpriv"):
        isolation.probe_tools(isolation.IsolationConfig.candidate())


# --- the controller directory the candidate runs from ---------------------------------------------------------


def controller_source(root):
    (root / "pkg").mkdir(parents=True)
    (root / "main.py").write_text("print(1)\n")
    (root / "pkg" / "mod.py").write_text("x = 1\n")
    os.chmod(root / "pkg" / "mod.py", 0o666)  # the author's modes are not trusted


def test_the_copy_the_candidate_runs_from_is_read_only_and_a_faithful_copy(tmp_path):
    # Catches a controller directory the candidate can write: it would persist state across restarts in
    # its own code (PROTO-1: the controller directory is read-only).
    source, target = tmp_path / "src", tmp_path / "dst"
    controller_source(source)
    isolation.copy_controller_tree(str(source), str(target))
    assert (target / "main.py").read_text() == "print(1)\n"
    assert (target / "pkg" / "mod.py").read_text() == "x = 1\n"
    for path in (target, target / "pkg"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o555
    for path in (target / "main.py", target / "pkg" / "mod.py"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o444
    isolation.remove_tree(str(target))  # removable by its owner despite the read-only modes
    assert not target.exists()


def test_the_copy_refuses_a_link_planted_after_the_check(tmp_path):
    source, target = tmp_path / "src", tmp_path / "dst"
    controller_source(source)
    (source / "evil").symlink_to("/etc/passwd")
    with pytest.raises(isolation.IsolationError, match="regular"):
        isolation.copy_controller_tree(str(source), str(target))


# --- fd-based cleanup -----------------------------------------------------------------------------------------


def test_remove_tree_removes_a_directory_with_no_permissions_without_path_based_chmod(tmp_path, monkeypatch):
    # Catches a path-based chmod walk: a directory swapped for a symlink between the walk and the chmod
    # would have root change modes outside HOME.
    home = tmp_path / "home"
    tree(home)
    os.chmod(home / "a" / "b", 0o500)
    os.chmod(home / "a", 0o500)
    calls = []
    monkeypatch.setattr(os, "chmod", lambda *args, **kwargs: calls.append(args))
    isolation.remove_tree(str(home))
    assert not home.exists()
    assert calls == []  # only fchmod on open directory descriptors


@pytest.mark.skipif(
    not (IS_ROOT_LINUX or platform.system() == "Darwin"), reason="a mode 0 directory needs root or lchmod"
)
def test_remove_tree_removes_a_directory_with_mode_zero(tmp_path):
    home = tmp_path / "home"
    tree(home)
    os.chmod(home / "a" / "b", 0)
    isolation.remove_tree(str(home))
    assert not home.exists()


def test_remove_tree_does_not_chase_a_symlink_swapped_in_for_a_directory(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    os.chmod(outside, 0o755)
    home = tmp_path / "home"
    home.mkdir()
    (home / "swapped").symlink_to(outside, target_is_directory=True)
    isolation.remove_tree(str(home))
    assert (outside / "keep.txt").read_text() == "keep"
    assert stat.S_IMODE(outside.stat().st_mode) == 0o755


def test_sweep_roots_cover_every_world_writable_place_the_candidate_can_leave_state():
    for root in ("/tmp", "/var/tmp", "/dev/shm", "/run/lock", "/var/lock", "/dev/mqueue"):
        assert root in isolation.TEMP_ROOTS


@pytest.mark.skipif(not IS_ROOT_LINUX, reason="needs root on Linux")
def test_isolated_command_starts_and_drops_every_capability():  # runs in Docker (Task 21)
    probe = isolation.probe_tools(isolation.IsolationConfig.candidate())
    command = isolation.build_command(
        "/usr/bin/python3", uid=probe.uid, gid=probe.gid,
        unshare=isolation.unshare_flags(net=True, namespaces=True),
    )  # fmt: skip
    code = (
        "import os; print(os.getuid(), open('/proc/self/status').read().count('CapEff:\\t0000000000000000'))"
    )
    command[-3:] = ["/usr/bin/python3", "-c", code]
    import subprocess

    out = subprocess.run(command, capture_output=True, text=True, check=True, timeout=30).stdout.split()
    assert int(out[0]) == probe.uid and out[1] == "1"


# --- the namespaces are probed one by one ----------------------------------------------------------------------


def _fake_unshare(monkeypatch, works):
    """Make `probe_tools` see `unshare` and let `works(flags)` decide which flag sets run."""
    monkeypatch.setattr(isolation, "_tool_available", lambda path: True)
    monkeypatch.setattr(
        isolation, "_works", lambda command: works([part for part in command if part.startswith("-")])
    )


def test_probe_keeps_the_network_namespace_when_only_the_ipc_and_pid_namespaces_fail(monkeypatch):
    # Catches namespaces_optional dropping `-n` too: a host without CAP_SYS_ADMIN for pid namespaces still
    # gives the controller an empty network when `unshare -n` works.
    _fake_unshare(monkeypatch, lambda flags: "-p" not in flags)
    config = isolation.IsolationConfig(unshare_net=True, namespaces=True, namespaces_optional=True)
    probe = isolation.probe_tools(config)
    assert (probe.net_ok, probe.namespaces_ok) == (True, False)


def test_probe_refuses_when_a_requested_namespace_fails_and_none_is_optional(monkeypatch):
    _fake_unshare(monkeypatch, lambda flags: "-p" not in flags)
    config = isolation.IsolationConfig(unshare_net=True, namespaces=True)
    with pytest.raises(isolation.IsolationError, match="namespaces"):
        isolation.probe_tools(config)


def test_probe_reports_each_namespace_that_works(monkeypatch):
    _fake_unshare(monkeypatch, lambda flags: True)
    config = isolation.IsolationConfig(unshare_net=True, namespaces=True)
    probe = isolation.probe_tools(config)
    assert (probe.net_ok, probe.namespaces_ok) == (True, True)
    _fake_unshare(monkeypatch, lambda flags: "-n" not in flags)
    optional = isolation.IsolationConfig(unshare_net=True, namespaces=True, namespaces_optional=True)
    probe = isolation.probe_tools(optional)
    assert (probe.net_ok, probe.namespaces_ok) == (False, True)


# --- the source tree must not be reachable by the candidate -------------------------------------------------------


def _tree(tmp_path):
    root = tmp_path / "src"
    (root / "sub").mkdir(parents=True)
    (root / "main.py").write_text("pass\n")
    (root / "sub" / "helper.py").write_text("pass\n")
    for directory in (root, root / "sub"):
        os.chmod(directory, 0o755)
    for file in (root / "main.py", root / "sub" / "helper.py"):
        os.chmod(file, 0o644)
    return root


def test_a_source_tree_nobody_else_can_write_is_accepted(tmp_path):
    root = _tree(tmp_path)
    isolation.require_unwritable_by(str(root), uid=os.getuid() + 1, gid=os.getgid() + 1)


def test_a_source_entry_owned_by_the_candidate_is_refused(tmp_path):
    # Catches a controller that writes into its own source directory: the next start would copy the change.
    root = _tree(tmp_path)
    with pytest.raises(isolation.IsolationError, match="owned by"):
        isolation.require_unwritable_by(str(root), uid=os.getuid(), gid=os.getgid() + 1)


@pytest.mark.parametrize("entry", ["", "sub", "sub/helper.py", "main.py"])
def test_a_world_writable_source_entry_is_refused(tmp_path, entry):
    root = _tree(tmp_path)
    target = root / entry
    os.chmod(target, stat.S_IMODE(target.stat().st_mode) | stat.S_IWOTH)
    with pytest.raises(isolation.IsolationError, match="writable"):
        isolation.require_unwritable_by(str(root), uid=os.getuid() + 1, gid=os.getgid() + 1)


def test_a_group_writable_source_entry_is_refused_for_the_candidate_group_only(tmp_path):
    root = _tree(tmp_path)
    os.chmod(root / "main.py", 0o664)
    isolation.require_unwritable_by(str(root), uid=os.getuid() + 1, gid=os.getgid() + 1)
    with pytest.raises(isolation.IsolationError, match="writable"):
        isolation.require_unwritable_by(str(root), uid=os.getuid() + 1, gid=os.stat(root / "main.py").st_gid)


def test_the_controller_copy_is_read_only_and_made_in_one_piece(tmp_path):
    root = _tree(tmp_path)
    parent, copy = isolation.make_controller_copy(str(root))
    try:
        assert os.path.isfile(os.path.join(copy, "sub", "helper.py"))
        assert stat.S_IMODE(os.stat(os.path.join(copy, "main.py")).st_mode) == 0o444
        assert stat.S_IMODE(os.stat(copy).st_mode) == 0o555
        assert stat.S_IMODE(os.stat(parent).st_mode) == 0o755
    finally:
        isolation.remove_tree(parent)
    assert not os.path.exists(parent)
