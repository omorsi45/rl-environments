"""The controller subprocess: launch [PROTO-1], line framing [PROTO-2], CPU accounting, kill and cleanup."""

from __future__ import annotations

import json
import os
import platform
import select
import signal
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from meridian import isolation as iso
from meridian import libproc
from meridian.constants import SCENARIO_CPU_S
from meridian.isolation import IsolationConfig, IsolationError
from meridian.protocol import LINE_LIMIT, ProtocolViolation, parse_message

# Replies queued for a controller that is not reading stay in memory; past this many bytes the platform
# stops taking new lines from it until it drains (the watchdog ends a controller that never does).
OUTPUT_HIGH_WATER = 64 * 1024 * 1024

_CHUNK = 1 << 16


class ControllerExit(Exception):
    """The controller closed its standard output or its process ended."""


class ControllerDirectoryError(ValueError):
    """The controller directory breaks [PROTO-1]: the scenario cannot run."""


def check_controller_dir(path: Path) -> None:
    """[PROTO-1]: `main.py` exists and the tree holds only regular files and directories, with no hard
    links. Raise ControllerDirectoryError otherwise."""
    root = Path(path)
    if not root.is_dir() or root.is_symlink():
        raise ControllerDirectoryError(f"{root} is not a directory")
    if not (root / "main.py").is_file():
        raise ControllerDirectoryError(f"{root} has no main.py")
    for directory, subdirs, files in os.walk(root, followlinks=False):
        for name in [*subdirs, *files]:
            entry = os.path.join(directory, name)
            info = os.lstat(entry)
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ControllerDirectoryError(f"{entry} is not a regular file or directory")
            if info.st_nlink > 1:
                raise ControllerDirectoryError(f"{entry} is a hard link")


def default_cpu_method() -> str:
    """The CPU measurement this host can offer: `proc` (Linux), `libproc` (macOS) or `wall`."""
    system = platform.system()
    if system == "Linux":
        return "proc"
    if system == "Darwin" and libproc.available():
        return "libproc"
    return "wall"


class ControllerProcess:
    """One controller process with line-oriented, non-blocking I/O.

    `cpu_budget_s` is the scenario CPU budget left when the process starts; under isolation it becomes the
    process's CPU rlimit. `cpu_seconds()` is the CPU of the process and all its descendants since `start()`
    on Linux (`/proc/<pid>/stat`: own and waited-for children, plus every other live process of the
    controller's user under isolation). On macOS it is the real CPU time from libproc (`libproc.py`) of the
    process, the children it has waited for and its live descendants. Only where neither is available (or
    libproc cannot read the process at start-up) it falls back to the wall-clock time spent inside `send` and
    `recv_line` (the time the platform spent waiting on the controller), a development fallback only.
    `cpu_method` names the method this process uses: `proc`, `libproc` or `wall`.

    Under the graded configuration the process the platform starts is `unshare` (which forks and propagates
    the controller's status, a fatal signal included, as its own return code), and the controller is the
    init of a fresh pid namespace. A namespace init ignores a signal whose action is the default one, so the
    `SIGXCPU` of `RLIMIT_CPU` does not end it; only the `SIGKILL` at the hard limit does, and
    `runtime.classify_exit` reads that. A controller that closes its standard output while still running is
    reported as the end of the process (`exit`, [PROTO-6]) once it has not ended within a short grace period;
    it is then killed like any other ended controller.

    `controller_copy` is the read-only copy of the controller directory the run made once before any
    controller process existed (`isolation.make_controller_copy`); under a user drop every start runs from
    it, so the controller code, its working directory and everything it could have written next to it are the
    same for every restart. The caller owns the copy and removes it at the end of the run.
    """

    def __init__(
        self,
        controller_dir: Path,
        isolation: IsolationConfig | None = None,
        cpu_budget_s: float = SCENARIO_CPU_S,
        *,
        probe: iso.ToolProbe | None = None,
        controller_copy: Path | None = None,
    ) -> None:
        self.controller_dir = Path(controller_dir)
        self._controller_copy = None if controller_copy is None else Path(controller_copy)
        self.isolation = isolation if isolation is not None else IsolationConfig.none()
        self.cpu_budget_s = cpu_budget_s
        self._probe = probe
        self._popen: subprocess.Popen[bytes] | None = None
        self._home: str | None = None
        self._uid: int | None = None
        self._inbuf = bytearray()
        self._outbuf = bytearray()
        self._eof = False
        self._stdin_open = False
        self._last_cpu = 0.0
        self._waited = 0.0
        self.network_isolation = "not_requested"
        self.namespace_isolation = "not_requested"
        self.cpu_method = "proc" if platform.system() == "Linux" else "wall"

    # --- lifecycle ---------------------------------------------------------------------------------------

    @property
    def pid(self) -> int | None:
        return None if self._popen is None else self._popen.pid

    @property
    def returncode(self) -> int | None:
        return None if self._popen is None else self._popen.poll()

    @property
    def running(self) -> bool:
        return self._popen is not None and self._popen.poll() is None

    @property
    def probe(self) -> iso.ToolProbe | None:
        """The tool probe used under isolation (None until a privileged start), to share across restarts."""
        return self._probe

    @property
    def home(self) -> str | None:
        return self._home

    def start(self) -> None:
        """Start the controller in a fresh HOME. The caller measures wall-clock time from before this call,
        so start-up counts toward the first invocation [PROTO-1].

        Requested isolation that this host cannot apply raises IsolationError here (`IsolationConfig.require`),
        as does a missing or failing tool; nothing runs unprivileged by accident. Under a user drop the
        controller runs from the run's read-only copy of its directory (`controller_copy`, required then), so
        it cannot change its own code and nothing it writes is read back at the next start.
        """
        if self._popen is not None:
            raise RuntimeError("controller already started")
        self.isolation.require()
        applies = self.isolation.applies()
        uid = gid = None
        flags: list[str] = []
        if applies:
            probe = self._probe or iso.probe_tools(self.isolation)
            self._probe = probe
            uid, gid = probe.uid, probe.gid
            flags = iso.unshare_flags(
                net=self.isolation.unshare_net and probe.net_ok,
                namespaces=self.isolation.namespaces and probe.namespaces_ok,
            )
            self.network_isolation = _status(self.isolation.unshare_net, "-n" in flags)
            self.namespace_isolation = _status(self.isolation.namespaces, "-p" in flags)
        if uid is not None and self._controller_copy is None:
            raise IsolationError(
                "a controller started under a user drop needs the run's read-only copy of its directory"
            )
        self._uid = uid

        home = tempfile.mkdtemp(prefix="meridian-home-")
        os.chmod(home, 0o700)
        if uid is not None:
            os.chown(home, uid, gid if gid is not None else -1)
        self._home = home
        cwd = self.controller_dir
        try:
            if uid is not None:
                assert self._controller_copy is not None
                cwd = self._controller_copy
            command = iso.build_command(iso.platform_python(), uid=uid, gid=gid, unshare=flags)
            preexec = iso.make_preexec(self.cpu_budget_s) if applies and self.isolation.rlimits else None
            self._popen = subprocess.Popen(
                command,
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=iso.build_env(home),
                bufsize=0,
                close_fds=True,
                start_new_session=True,
                preexec_fn=preexec,
            )
        except (OSError, subprocess.SubprocessError, IsolationError) as error:
            iso.remove_tree(home)
            self._home = None
            if isinstance(error, IsolationError):
                raise
            raise IsolationError(f"cannot start the controller: {error}") from error
        assert self._popen.stdin is not None
        os.set_blocking(self._popen.stdin.fileno(), False)
        self._stdin_open = True
        self._inbuf.clear()
        self._outbuf.clear()
        self._eof = False
        self._last_cpu = 0.0
        self._waited = 0.0
        self.cpu_method = self._choose_cpu_method()

    def _choose_cpu_method(self) -> str:
        """Fixed for the life of the process, so one figure never mixes two methods."""
        assert self._popen is not None
        system = platform.system()
        if system == "Linux":
            return "proc"
        if system == "Darwin" and libproc.tree_cpu_seconds(self._popen.pid) is not None:
            return "libproc"
        return "wall"

    def wait_exit(self, timeout_s: float) -> int | None:
        """The process's return code once it has ended (waiting up to `timeout_s`), or None if it is still
        running. A negative code is the signal that ended it."""
        if self._popen is None:
            return None
        try:
            return self._popen.wait(timeout=max(0.0, timeout_s))
        except subprocess.TimeoutExpired:
            return None

    def kill_and_cleanup(self) -> None:
        """Kill the process, its process group and, under isolation, every process of its user (and, with
        the pid namespace, everything in it); then delete every file the user owns under the temporary
        roots and the fresh HOME [PROTO-1]. Safe to call twice. The run's controller copy is not touched.

        Raises IsolationError when a process of the user survives the kill: no path is walked while such a
        process may still be racing the deletion, nothing is deleted, and the run must stop.
        """
        popen = self._popen
        if popen is not None:
            for fd_holder in (popen.stdin, popen.stdout):
                try:
                    if fd_holder is not None:
                        fd_holder.close()
                except OSError:
                    pass
            try:
                os.killpg(popen.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            popen.kill()
            try:
                popen.wait(timeout=10)
            except subprocess.TimeoutExpired:  # pragma: no cover - a SIGKILLed process always ends
                pass
        self._popen = None
        self._stdin_open = False
        self._inbuf.clear()
        self._outbuf.clear()
        if self._uid is not None:
            if not iso.kill_uid_processes(self._uid):
                raise IsolationError(
                    f"processes of uid {self._uid} survive the kill; the run cannot continue"
                )
            for root in iso.TEMP_ROOTS:
                iso.delete_owned(root, self._uid)
        if self._home is not None:
            iso.remove_tree(self._home)
            self._home = None

    # --- accounting --------------------------------------------------------------------------------------

    def cpu_seconds(self) -> float:
        """CPU time used by the controller and its descendants since `start()`; never decreases."""
        if self._popen is None:
            return self._last_cpu
        if self.cpu_method == "libproc":
            own = libproc.tree_cpu_seconds(self._popen.pid)
            if own is not None:  # None: the process ended in between; keep the last reading
                self._last_cpu = max(self._last_cpu, own)
            return self._last_cpu
        if self.cpu_method == "wall":
            self._last_cpu = max(self._last_cpu, self._waited)
            return self._last_cpu
        own = iso.process_cpu_seconds(self._popen.pid)
        if own is None:  # reaped: keep the last reading
            return self._last_cpu
        total = own
        if self._uid is not None:
            total += iso.uid_cpu_seconds(self._uid, exclude=self._popen.pid)
        self._last_cpu = max(self._last_cpu, total)
        return self._last_cpu

    # --- output ------------------------------------------------------------------------------------------

    def send(self, obj: dict[str, Any]) -> None:
        """Queue one JSON line for the controller and write what the pipe takes; never blocks."""
        start = time.monotonic()
        self._outbuf += json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"
        self._flush()
        self._waited += time.monotonic() - start

    def _flush(self) -> None:
        if not self._stdin_open or self._popen is None or self._popen.stdin is None:
            self._outbuf.clear()
            return
        fd = self._popen.stdin.fileno()
        while self._outbuf:
            try:
                written = os.write(fd, self._outbuf)
            except BlockingIOError:
                return
            except OSError:  # EPIPE: the controller is gone; its end is seen on the read side
                self._stdin_open = False
                self._outbuf.clear()
                return
            del self._outbuf[:written]

    # --- input -------------------------------------------------------------------------------------------

    def _take_line(self) -> bytes | None:
        """The next complete line of the input buffer (without its newline), or None."""
        index = self._inbuf.find(b"\n")
        if index == -1:
            if len(self._inbuf) > LINE_LIMIT:
                raise ProtocolViolation(f"a line is longer than {LINE_LIMIT} bytes")
            return None
        if index > LINE_LIMIT:
            raise ProtocolViolation(f"a line is longer than {LINE_LIMIT} bytes")
        line = bytes(self._inbuf[:index])
        del self._inbuf[: index + 1]
        return line

    def recv_line(self, timeout_s: float) -> bytes | None:
        """The next line the controller wrote, or None after `timeout_s` seconds without one.

        Lines the controller wrote earlier (even while no invocation was open) are returned first, in order,
        before an end of file is reported. Raise ProtocolViolation for a line longer than 4 MiB and
        ControllerExit when the controller has ended and every complete line has been returned.
        """
        start = time.monotonic()
        deadline = start + max(0.0, timeout_s)
        try:
            while True:
                if len(self._outbuf) <= OUTPUT_HIGH_WATER:
                    line = self._take_line()
                    if line is not None:
                        return line
                    if self._eof:
                        raise ControllerExit
                if self._popen is None:
                    raise ControllerExit
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._flush()
                readable = not self._eof and len(self._outbuf) <= OUTPUT_HIGH_WATER
                write_wait = [self._popen.stdin] if self._outbuf and self._stdin_open else []
                ready_read, ready_write, _ = select.select(
                    [self._popen.stdout] if readable else [], write_wait, [], min(remaining, 0.05)
                )
                if ready_write:
                    self._flush()
                if ready_read:
                    chunk = os.read(self._popen.stdout.fileno(), _CHUNK)  # type: ignore[union-attr]
                    if chunk:
                        self._inbuf += chunk
                    else:
                        self._eof = True
                elif not ready_write and self._popen.poll() is not None and not self._eof:
                    # the process ended; whatever it left in the pipe is read before the end is reported
                    if not select.select([self._popen.stdout], [], [], 0)[0]:
                        self._eof = True
        finally:
            self._waited += time.monotonic() - start

    def recv(self, timeout_s: float) -> dict[str, Any] | None:
        """`recv_line` followed by a strict parse. A `done` is checked against no open invocation, so use
        `recv_line` and `protocol.parse_message` when the invocation number matters."""
        line = self.recv_line(timeout_s)
        if line is None:
            return None
        return parse_message(line, None)


def _status(requested: bool, applied: bool) -> str:
    if not requested:
        return "not_requested"
    return "isolated" if applied else "unavailable"
