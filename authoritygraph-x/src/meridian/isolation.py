"""Process isolation, CPU accounting and per-kill cleanup for the controller [PROTO-1, PROTO-6].

Everything that needs root on Linux (dropping privileges, network namespaces, resource limits, deleting
another user's files) is applied only when `IsolationConfig.applies()` holds; elsewhere the controller runs
as the current user and only the fresh `HOME` is removed after a kill. The privileged paths are exercised in
Docker (Task 21).
"""

from __future__ import annotations

import math
import os
import platform
import pwd
import shutil
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass

from meridian.constants import MEMORY_BYTES, NPROC

CANDIDATE_USER = "candidate"
CONTROLLER_PATH = "/usr/local/bin:/usr/bin:/bin"
TEMP_ROOTS: tuple[str, ...] = ("/tmp", "/var/tmp", "/dev/shm")


class IsolationError(RuntimeError):
    """The requested isolation cannot be set up; the controller is not run without it."""


def _is_root_on_linux() -> bool:
    return platform.system() == "Linux" and hasattr(os, "geteuid") and os.geteuid() == 0


@dataclass(frozen=True)
class IsolationConfig:
    """What isolation a run asks for. It takes effect only as root on Linux (`applies`).

    `user` is the unprivileged account the controller runs as, `unshare_net` asks for an empty network
    namespace, and `rlimits` asks for the address-space, process-count and CPU limits of [PROTO-6].
    """

    user: str | None = None
    unshare_net: bool = False
    rlimits: bool = False

    @classmethod
    def none(cls) -> IsolationConfig:
        return cls(None, False, False)

    @classmethod
    def candidate(cls) -> IsolationConfig:
        """The configuration of a graded run: user `candidate`, no network, resource limits."""
        return cls(CANDIDATE_USER, True, True)

    def applies(self) -> bool:
        return _is_root_on_linux() and (self.user is not None or self.unshare_net or self.rlimits)


def platform_python() -> str:
    """The interpreter the controller runs under: the platform's own."""
    return sys.executable


def build_env(home: str) -> dict[str, str]:
    """Exactly the environment of [PROTO-1]; `home` is the fresh directory used as HOME and TMPDIR."""
    return {
        "PATH": CONTROLLER_PATH,
        "PYTHONHASHSEED": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "HOME": home,
        "TMPDIR": home,
    }


def _setpriv(uid: int, gid: int | None) -> list[str]:
    return ["setpriv", f"--reuid={uid}", f"--regid={gid}", "--clear-groups", "--"]


def build_command(python: str, *, uid: int | None, gid: int | None, unshare: bool) -> list[str]:
    """`[unshare -n] [setpriv --reuid ... --] python -u main.py`: the controller's command line."""
    command = [python, "-u", "main.py"]
    if uid is not None:
        command = [*_setpriv(uid, gid), *command]
    if unshare:
        command = ["unshare", "-n", *command]
    return command


def rlimit_plan(cpu_remaining_s: float) -> dict[str, tuple[int, int]]:
    """The resource limits to apply: address space, processes, and the remaining scenario CPU budget.

    The CPU limit is a backstop: one second of slack over the budget so the runtime's own accounting fires
    first, and a hard limit one second above that.
    """
    soft = max(0, math.ceil(cpu_remaining_s)) + 1
    return {
        "RLIMIT_AS": (MEMORY_BYTES, MEMORY_BYTES),
        "RLIMIT_NPROC": (NPROC, NPROC),
        "RLIMIT_CPU": (soft, soft + 1),
    }


def make_preexec(cpu_remaining_s: float) -> Callable[[], None]:
    """A `preexec_fn` that applies `rlimit_plan` in the child, before it execs."""
    plan = rlimit_plan(cpu_remaining_s)

    def apply() -> None:
        import resource

        for name, limits in plan.items():
            resource.setrlimit(getattr(resource, name), limits)

    return apply


# --- tool probe -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolProbe:
    """What works on this host: the controller's uid and gid, `setpriv`, and `unshare -n`."""

    uid: int | None
    gid: int | None
    setpriv_ok: bool
    unshare_ok: bool


def _works(command: list[str]) -> bool:
    try:
        return subprocess.run(command, capture_output=True, timeout=15, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def probe_tools(config: IsolationConfig) -> ToolProbe:
    """Resolve the user and test the tools once per run; raise IsolationError when the user is missing or
    `setpriv` cannot drop privileges (the controller must never run as root)."""
    uid = gid = None
    if config.user is not None:
        try:
            entry = pwd.getpwnam(config.user)
        except KeyError as error:
            raise IsolationError(f"user {config.user!r} does not exist") from error
        if entry.pw_uid == 0:
            raise IsolationError(f"user {config.user!r} is root")
        uid, gid = entry.pw_uid, entry.pw_gid
    prefix = _setpriv(uid, gid) if uid is not None else []
    setpriv_ok = True
    if uid is not None:
        setpriv_ok = _works([*prefix, "true"])
        if not setpriv_ok:
            raise IsolationError("setpriv cannot drop privileges")
    unshare_ok = config.unshare_net and _works(["unshare", "-n", *prefix, "true"])
    return ToolProbe(uid, gid, setpriv_ok, unshare_ok)


# --- CPU accounting (Linux) -------------------------------------------------------------------------------


def parse_proc_stat(text: str) -> tuple[int, int, int, int]:
    """`(utime, stime, cutime, cstime)` in clock ticks from the text of `/proc/<pid>/stat`.

    The command name is in parentheses and may itself contain spaces and parentheses, so the fields are
    counted from the last closing parenthesis.
    """
    fields = text.rpartition(")")[2].split()
    return int(fields[11]), int(fields[12]), int(fields[13]), int(fields[14])


def ticks_to_seconds(ticks: tuple[int, ...], clk_tck: int | None = None) -> float:
    clk = clk_tck or os.sysconf("SC_CLK_TCK")
    return sum(ticks) / clk


def process_cpu_seconds(pid: int) -> float | None:
    """CPU seconds of `pid` and its waited-for children, or None when `/proc` has no such process."""
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as handle:
            return ticks_to_seconds(parse_proc_stat(handle.read()))
    except (OSError, ValueError, IndexError):
        return None


def uid_pids(uid: int) -> list[int]:
    """Live (non-zombie) processes owned by `uid`, from `/proc`."""
    pids = []
    try:
        names = os.listdir("/proc")
    except OSError:
        return pids
    for name in names:
        if not name.isdigit():
            continue
        try:
            if os.stat(f"/proc/{name}").st_uid != uid:
                continue
            with open(f"/proc/{name}/stat", encoding="ascii", errors="replace") as handle:
                state = handle.read().rpartition(")")[2].split()[0]
        except (OSError, IndexError):
            continue
        if state not in ("Z", "X"):
            pids.append(int(name))
    return pids


def uid_cpu_seconds(uid: int, exclude: int) -> float:
    """`utime + stime` of every live process of `uid` other than `exclude`."""
    total = 0.0
    for pid in uid_pids(uid):
        if pid == exclude:
            continue
        try:
            with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as handle:
                utime, stime, _, _ = parse_proc_stat(handle.read())
        except (OSError, ValueError, IndexError):
            continue
        total += (utime + stime) / os.sysconf("SC_CLK_TCK")
    return total


# --- cleanup ----------------------------------------------------------------------------------------------


def kill_uid_processes(uid: int, rounds: int = 200) -> None:
    """SIGKILL every process of `uid`, repeating until none is left (a fork racing the kill is caught by
    the next round); stop after `rounds` rounds."""
    for _ in range(rounds):
        pids = uid_pids(uid)
        if not pids:
            return
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        time.sleep(0.005)


def delete_owned(root: str, uid: int | None) -> int:
    """Delete, under `root`, every file and symlink owned by `uid` (every one when `uid` is None) and every
    directory it owns that ends up empty; `root` itself stays. Return the number of files deleted.

    The walk uses directory file descriptors and never follows a symlink, so a link planted by the
    controller cannot lead the deletion outside the tree, and it is iterative, so a very deep tree cannot
    exhaust the stack.
    """
    try:
        top = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return 0
    removed = 0
    # frame: (fd, parent fd, name in parent, entries still to visit)
    frames: list[tuple[int, int | None, str | None, list[str]]] = [(top, None, None, os.listdir(top))]
    while frames:
        fd, parent_fd, name, pending = frames[-1]
        if pending:
            entry = pending.pop()
            try:
                info = os.stat(entry, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    child = os.open(entry, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    frames.append((child, fd, entry, os.listdir(child)))
                elif uid is None or info.st_uid == uid:
                    os.unlink(entry, dir_fd=fd)
                    removed += 1
            except OSError:
                continue
            continue
        frames.pop()
        os.close(fd)
        if parent_fd is not None and name is not None:
            try:
                if uid is None or os.stat(name, dir_fd=parent_fd, follow_symlinks=False).st_uid == uid:
                    os.rmdir(name, dir_fd=parent_fd)
            except OSError:
                pass  # not empty (other users' files) or already gone
    return removed


def remove_tree(path: str) -> None:
    """Delete a directory the platform created (the fresh HOME) with everything in it."""
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    for _ in range(2):
        for dirpath, dirnames, _ in os.walk(path):  # a read-only directory cannot be emptied
            for dirname in dirnames:
                try:
                    os.chmod(os.path.join(dirpath, dirname), 0o700, follow_symlinks=False)
                except (OSError, NotImplementedError):
                    pass
        delete_owned(path, None)
        try:
            os.rmdir(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            continue
    shutil.rmtree(path, ignore_errors=True)
