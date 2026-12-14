"""The controller subprocess: launch environment, framing, non-blocking I/O, kill and cleanup."""

import json
import os
import platform
import textwrap
import time

import pytest

from meridian import isolation
from meridian.process import (
    ControllerDirectoryError,
    ControllerExit,
    ControllerProcess,
    check_controller_dir,
)
from meridian.protocol import LINE_LIMIT, ProtocolViolation

IS_LINUX = platform.system() == "Linux"


def make_controller(tmp_path, source: str):
    directory = tmp_path / "controller"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "main.py").write_text(textwrap.dedent(source))
    return directory


@pytest.fixture
def started(tmp_path):
    processes = []

    def start(source: str) -> ControllerProcess:
        process = ControllerProcess(make_controller(tmp_path, source))
        process.start()
        processes.append(process)
        return process

    yield start
    for process in processes:
        process.kill_and_cleanup()


ECHO = """
import sys
for line in sys.stdin:
    sys.stdout.write(line)
    sys.stdout.flush()
"""


def test_a_line_sent_comes_back_and_a_quiet_controller_times_out(started):
    process = started(ECHO)
    process.send({"op": "ping", "n": 1})
    process.send({"op": "query", "id": 1})
    assert process.recv_line(5) == b'{"n":1,"op":"ping"}'
    assert process.recv_line(5) == b'{"id":1,"op":"query"}'
    begin = time.monotonic()
    assert process.recv_line(0.2) is None
    assert 0.15 <= time.monotonic() - begin < 1.0


def test_lines_written_while_nobody_listens_are_returned_in_order_later(started):
    # PROTO-2: a line written while no invocation is open is processed in the next invocation.
    process = started('import sys, time\nprint(\'{"a":1}\\n{"a":2}\', flush=True)\ntime.sleep(60)\n')
    time.sleep(0.5)
    assert process.recv_line(5) == b'{"a":1}'
    assert process.recv_line(5) == b'{"a":2}'


def test_end_of_file_is_reported_after_every_complete_line(started):
    # Catches a controller's last lines being lost when it exits right after writing them.
    process = started('import sys\nsys.stdout.write(\'{"a":1}\\n{"a":2}\\n{"partial"\')\nsys.exit(3)\n')
    assert process.recv_line(5) == b'{"a":1}'
    assert process.recv_line(5) == b'{"a":2}'
    with pytest.raises(ControllerExit):
        process.recv_line(5)  # the unterminated fragment is not a line
    assert process.returncode == 3


def test_a_controller_that_exits_silently_is_an_exit(started):
    process = started("import sys\nsys.exit(0)\n")
    with pytest.raises(ControllerExit):
        process.recv_line(5)


def test_an_oversized_line_is_a_violation_as_soon_as_the_limit_is_passed(started):
    # No newline ever arrives: the platform must not wait for one (PROTO-2 crash rule 1).
    process = started(
        f"import sys, time\nsys.stdout.buffer.write(b'x' * {LINE_LIMIT + 1})\nsys.stdout.flush()\ntime.sleep(60)\n"
    )
    begin = time.monotonic()
    with pytest.raises(ProtocolViolation):
        process.recv_line(30)
    assert time.monotonic() - begin < 10


def test_a_line_of_exactly_the_limit_is_accepted(started):
    process = started(
        f"import sys\nsys.stdout.buffer.write(b'x' * {LINE_LIMIT} + b'\\n')\nsys.stdout.flush()\nimport time\ntime.sleep(60)\n"
    )
    assert len(process.recv_line(30)) == LINE_LIMIT


def test_a_line_over_the_limit_that_has_its_newline_is_a_violation(started):
    process = started(
        f"import sys, time\nsys.stdout.buffer.write(b'x' * {LINE_LIMIT + 1} + b'\\n')\nsys.stdout.flush()\ntime.sleep(60)\n"
    )
    with pytest.raises(ProtocolViolation):
        process.recv_line(30)


def test_the_platform_never_blocks_on_a_controller_that_does_not_read(started):
    # Catches a deadlock: the controller writes 3000 queries before reading anything while the platform
    # answers each with a 2 KB reply; pipe buffers alone could not hold the replies.
    process = started(
        """
        import json, sys
        for i in range(3000):
            sys.stdout.write(json.dumps({"op": "query", "id": i}) + "\\n")
        sys.stdout.flush()
        got = 0
        for line in sys.stdin:
            got += 1
            if got == 3000:
                break
        sys.stdout.write(json.dumps({"op": "done", "invocation": 1}) + "\\n")
        sys.stdout.flush()
        """
    )
    deadline = time.monotonic() + 30
    seen = 0
    while True:
        assert time.monotonic() < deadline, "platform and controller deadlocked"
        line = process.recv_line(1)
        if line is None:
            continue
        message = json.loads(line)
        if message["op"] == "done":
            break
        seen += 1
        process.send({"op": "result", "id": message["id"], "ok": True, "data": "y" * 2000})
    assert seen == 3000


def test_send_to_a_dead_controller_does_not_raise(started):
    process = started("import sys\nsys.exit(0)\n")
    with pytest.raises(ControllerExit):
        process.recv_line(5)
    process.send({"op": "invoke"})  # EPIPE is swallowed; the end was already reported


def test_the_controller_runs_as_python_dash_u_main_in_its_directory_with_exactly_the_protocol_env(
    started, tmp_path
):
    process = started(
        """
        import json, os, sys
        info = {"env": dict(os.environ), "cwd": os.getcwd(), "argv": sys.argv, "path0": sys.path[0],
                "home_listing": os.listdir(os.environ["HOME"]), "write_through": sys.stdout.write_through,
                "hashseed": sys.flags.hash_randomization, "site": "site" in sys.modules}
        sys.stdout.write(json.dumps(info) + "\\n")
        sys.stdout.flush()
        """
    )
    info = json.loads(process.recv_line(10))
    env = info["env"]
    for added in ("LC_CTYPE", "__CF_USER_TEXT_ENCODING"):  # added by the interpreter or macOS, not by us
        env.pop(added, None)
    assert set(env) == {"PATH", "PYTHONHASHSEED", "PYTHONDONTWRITEBYTECODE", "HOME", "TMPDIR"}
    assert (env["PYTHONHASHSEED"], env["PYTHONDONTWRITEBYTECODE"]) == ("0", "1")
    assert env["HOME"] == env["TMPDIR"] and info["home_listing"] == []
    assert os.path.realpath(info["cwd"]) == os.path.realpath(tmp_path / "controller")
    assert info["argv"] == ["main.py"] and info["write_through"] is True and info["site"] is True
    assert os.path.realpath(info["path0"]) == os.path.realpath(tmp_path / "controller")


def test_kill_deletes_home_and_the_next_start_gets_a_fresh_one(tmp_path):
    # PROTO-1: nothing but the checkpoint store survives a restart, including files in HOME.
    directory = make_controller(
        tmp_path,
        """
        import os, sys
        with open(os.path.join(os.environ["HOME"], "leftover.txt"), "w") as handle:
            handle.write("x")
        os.mkdir(os.path.join(os.environ["HOME"], "sub"))
        sys.stdout.write(os.environ["HOME"] + "\\n")
        sys.stdout.flush()
        sys.stdin.readline()
        """,
    )
    process = ControllerProcess(directory)
    process.start()
    first = process.recv_line(10).decode()
    assert os.path.exists(os.path.join(first, "leftover.txt"))
    process.kill_and_cleanup()
    assert not os.path.exists(first)
    process.start()
    second = process.recv_line(10).decode()
    assert second != first and process.home == second
    process.kill_and_cleanup()
    process.kill_and_cleanup()  # idempotent
    assert not os.path.exists(second)


def test_kill_takes_descendants_with_it(started):
    process = started(
        """
        import subprocess, sys, time
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        sys.stdout.write(str(child.pid) + "\\n")
        sys.stdout.flush()
        time.sleep(60)
        """
    )
    child = int(process.recv_line(10))
    process.kill_and_cleanup()
    for _ in range(100):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return
        # a killed child is a zombie until its parent (init) reaps it
        if IS_LINUX and os.path.exists(f"/proc/{child}/stat"):
            with open(f"/proc/{child}/stat") as handle:
                if handle.read().rpartition(")")[2].split()[0] == "Z":
                    return
        time.sleep(0.05)
    pytest.fail("the controller's child survived the kill")


def test_cpu_seconds_grow_with_work_and_never_decrease(started):
    process = started(
        """
        import sys, time
        end = time.process_time() + 0.4
        while time.process_time() < end:
            pass
        sys.stdout.write("{}\\n")
        sys.stdout.flush()
        time.sleep(60)
        """
    )
    assert process.recv_line(10) == b"{}"
    reading = process.cpu_seconds()
    assert reading >= 0.3
    assert process.cpu_seconds() >= reading
    process.kill_and_cleanup()
    assert process.cpu_seconds() >= reading  # the last reading survives the kill


IS_DARWIN = platform.system() == "Darwin"
BUSY_THEN_REPORT = """
import sys, time
end = time.process_time() + 0.3
while time.process_time() < end:
    pass
sys.stdout.write("{}\\n")
sys.stdout.flush()
time.sleep(60)
"""
SLEEP_THEN_REPORT = """
import sys, time
time.sleep(1.0)
sys.stdout.write("{}\\n")
sys.stdout.flush()
time.sleep(60)
"""


@pytest.mark.skipif(not (IS_DARWIN or IS_LINUX), reason="no accurate CPU method here")
def test_cpu_method_names_how_the_figure_is_measured(started):
    process = started("import time\ntime.sleep(60)\n")
    assert process.cpu_method == ("proc" if IS_LINUX else "libproc")


@pytest.mark.skipif(not IS_DARWIN, reason="libproc is macOS only")
def test_a_busy_controller_is_charged_its_cpu_on_macos(started):
    # Catches the wall-clock fallback: it would charge the wait for the first line, not the CPU.
    process = started(BUSY_THEN_REPORT)
    assert process.recv_line(10) == b"{}"
    assert 0.25 <= process.cpu_seconds() <= 0.9


@pytest.mark.skipif(not IS_DARWIN, reason="libproc is macOS only")
def test_a_sleeping_controller_is_charged_almost_nothing_on_macos(started):
    # Catches the wall-clock fallback: a controller that sleeps 1 s would be charged about 1 s.
    process = started(SLEEP_THEN_REPORT)
    assert process.recv_line(10) == b"{}"
    assert process.cpu_seconds() < 0.3


@pytest.mark.skipif(not IS_DARWIN, reason="the wall fallback is the non-Linux path")
def test_without_libproc_the_wall_clock_fallback_is_used_and_named(tmp_path, monkeypatch):
    monkeypatch.setattr("meridian.libproc.tree_cpu_seconds", lambda pid: None)
    process = ControllerProcess(make_controller(tmp_path, SLEEP_THEN_REPORT))
    process.start()
    try:
        assert process.cpu_method == "wall"
        assert process.recv_line(10) == b"{}"
        assert process.cpu_seconds() >= 0.9
    finally:
        process.kill_and_cleanup()


@pytest.mark.skipif(not IS_LINUX, reason="/proc")
def test_cpu_seconds_of_an_idle_controller_stay_small(started):
    process = started("import time\ntime.sleep(60)\n")
    time.sleep(0.3)
    assert process.cpu_seconds() < 0.25


# --- the controller directory [PROTO-1] -----------------------------------------------------------------------


def test_a_plain_directory_is_accepted(tmp_path):
    directory = make_controller(tmp_path, "pass\n")
    (directory / "pkg").mkdir()
    (directory / "pkg" / "helper.py").write_text("x = 1\n")
    check_controller_dir(directory)


def test_missing_main_is_refused(tmp_path):
    (tmp_path / "c").mkdir()
    with pytest.raises(ControllerDirectoryError):
        check_controller_dir(tmp_path / "c")
    with pytest.raises(ControllerDirectoryError):
        check_controller_dir(tmp_path / "does-not-exist")


def test_symlinks_hard_links_and_fifos_are_refused(tmp_path):
    for name in ("symlink", "dirlink", "hardlink", "fifo", "nested"):
        directory = make_controller(tmp_path / name, "pass\n")
        if name == "symlink":
            (directory / "evil.py").symlink_to(directory / "main.py")
        elif name == "dirlink":
            (directory / "evil").symlink_to(tmp_path, target_is_directory=True)
        elif name == "hardlink":
            os.link(directory / "main.py", directory / "alias.py")
        elif name == "fifo":
            os.mkfifo(directory / "pipe")
        else:
            (directory / "a" / "b").mkdir(parents=True)
            os.mkfifo(directory / "a" / "b" / "pipe")
        with pytest.raises(ControllerDirectoryError):
            check_controller_dir(directory)


def test_main_py_that_is_a_symlink_is_refused(tmp_path):
    directory = tmp_path / "c"
    directory.mkdir()
    real = tmp_path / "real.py"
    real.write_text("pass\n")
    (directory / "main.py").symlink_to(real)
    with pytest.raises(ControllerDirectoryError):
        check_controller_dir(directory)


# --- fail closed ----------------------------------------------------------------------------------------------


def test_start_refuses_isolation_that_cannot_apply(tmp_path, monkeypatch):
    # Catches ControllerProcess falling back to the current user when it is asked for isolation.
    monkeypatch.setattr(isolation, "_is_root_on_linux", lambda: False)
    process = ControllerProcess(make_controller(tmp_path, "pass\n"), isolation.IsolationConfig.candidate())
    with pytest.raises(isolation.IsolationError, match="cannot be applied"):
        process.start()
    assert process.pid is None and process.home is None


def test_a_surviving_process_of_the_user_fails_the_cleanup_loudly(tmp_path, monkeypatch):
    # Catches a kill that leaves a process of the candidate's user behind and carries on: that process is a
    # channel to the restarted controller, so the run must stop instead.
    process = ControllerProcess(make_controller(tmp_path, ECHO.strip() + "\n"))
    process.start()
    process._uid = 4242  # as if started under isolation as that user
    monkeypatch.setattr(isolation, "kill_uid_processes", lambda uid, *args, **kwargs: False)
    swept = []
    monkeypatch.setattr(isolation, "delete_owned", lambda root, uid, **kwargs: swept.append(root) or 0)
    with pytest.raises(isolation.IsolationError, match="survive"):
        process.kill_and_cleanup()
    assert swept == []  # no path is walked while a process of the user may still be racing it
    assert process.running is False
    process._uid = None
    process.kill_and_cleanup()


def test_start_under_a_user_drop_needs_the_read_only_copy_and_never_runs_from_the_source(
    tmp_path, monkeypatch
):
    # Catches a start that falls back to the source directory (a path the candidate could have written)
    # when the run did not hand it the single read-only copy.
    monkeypatch.setattr(isolation, "_is_root_on_linux", lambda: True)
    probe = isolation.ToolProbe(4242, 4242, True)
    process = ControllerProcess(
        make_controller(tmp_path, "pass\n"), isolation.IsolationConfig(user="candidate"), probe=probe
    )
    with pytest.raises(isolation.IsolationError, match="read-only copy"):
        process.start()
    assert process.pid is None and process.home is None


def test_start_keeps_the_network_namespace_when_only_the_other_namespaces_are_unavailable(
    tmp_path, monkeypatch
):
    # Catches `-n` being dropped together with the IPC and pid namespaces when the latter are optional.
    monkeypatch.setattr(isolation, "_is_root_on_linux", lambda: True)
    asked = []

    def command(python, *, uid, gid, unshare):
        asked.append(unshare)
        return [python, "-u", "main.py"]

    monkeypatch.setattr(isolation, "build_command", command)
    config = isolation.IsolationConfig(unshare_net=True, namespaces=True, namespaces_optional=True)
    process = ControllerProcess(
        make_controller(tmp_path, ECHO), config, probe=isolation.ToolProbe(None, None, True, True, False)
    )
    process.start()
    try:
        assert asked == [["-n"]]
        assert (process.network_isolation, process.namespace_isolation) == ("isolated", "unavailable")
    finally:
        process.kill_and_cleanup()
