"""Process isolation, CPU accounting and per-kill cleanup for the controller [PROTO-1, PROTO-6].

Everything that needs root on Linux (dropping privileges, network, IPC and pid namespaces, resource limits,
deleting another user's files) is applied only when `IsolationConfig.applies()` holds. A configuration that
asks for any of it and cannot get it is refused (`IsolationConfig.require`): isolation never fails open.
`IsolationConfig.none()` is the explicit development choice: the controller then runs as the current user and
only the fresh `HOME` is removed after a kill. The privileged paths are exercised in Docker (Task 21).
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
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass

from meridian.constants import MEMORY_BYTES, NPROC

CANDIDATE_USER = "candidate"
CONTROLLER_PATH = "/usr/local/bin:/usr/bin:/bin"
# Every world-writable place where the candidate's user can leave state; swept after each kill [PROTO-1].
TEMP_ROOTS: tuple[str, ...] = ("/tmp", "/var/tmp", "/dev/shm", "/run/lock", "/var/lock", "/dev/mqueue")
# Absolute paths: the platform's PATH is never searched for a tool that runs as root.
SETPRIV = "/usr/bin/setpriv"
UNSHARE = "/usr/bin/unshare"


class IsolationError(RuntimeError):
    """The requested isolation cannot be set up; the controller is not run without it."""


def _is_root_on_linux() -> bool:
    return platform.system() == "Linux" and hasattr(os, "geteuid") and os.geteuid() == 0


@dataclass(frozen=True)
class IsolationConfig:
    """What isolation a run asks for. It takes effect only as root on Linux (`applies`); a request that
    cannot be applied is refused by `require`, never skipped.

    `user` is the unprivileged account the controller runs as, `unshare_net` asks for an empty network
    namespace, `namespaces` for fresh IPC and pid namespaces whose init dies with the controller (so every
    process and every SysV or POSIX IPC object of one run ends with it), and `rlimits` for the address-space,
    process-count and CPU limits of [PROTO-6]. `namespaces_optional` lets a host that cannot create a
    requested namespace (no CAP_SYS_ADMIN in the container) run without it; each namespace is probed on its
    own, so a working `-n` is kept when only the IPC and pid namespaces fail, and the run's `stats.json`
    then says `unavailable` for the one that is missing, for the verifier to judge.
    """

    user: str | None = None
    unshare_net: bool = False
    rlimits: bool = False
    namespaces: bool = False
    namespaces_optional: bool = False

    @classmethod
    def none(cls) -> IsolationConfig:
        return cls(None, False, False)

    @classmethod
    def candidate(cls) -> IsolationConfig:
        """The configuration of a graded run: user `candidate`, no network, fresh IPC and pid namespaces,
        resource limits."""
        return cls(CANDIDATE_USER, True, True, True)

    @property
    def requested(self) -> bool:
        return self.user is not None or self.unshare_net or self.rlimits or self.namespaces

    def applies(self) -> bool:
        return _is_root_on_linux() and self.requested

    def require(self) -> None:
        """Raise IsolationError when isolation is requested but this host cannot apply it."""
        if self.requested and not _is_root_on_linux():
            raise IsolationError(
                f"isolation was requested ({self}) but cannot be applied: it needs root on Linux. "
                "Use IsolationConfig.none() for a development run."
            )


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
    """Drop to `uid`/`gid` with no supplementary groups, no way to gain privileges (setuid binaries, file
    capabilities), and an empty inheritable and bounding capability set."""
    return [
        SETPRIV, f"--reuid={uid}", f"--regid={gid}", "--clear-groups", "--no-new-privs",
        "--inh-caps=-all", "--bounding-set=-all", "--",
    ]  # fmt: skip


def unshare_flags(*, net: bool, namespaces: bool) -> list[str]:
    """The `unshare` flags for the requested namespaces, `[]` when none is requested.

    `-i -p -f --kill-child --mount-proc`: a fresh IPC and pid namespace for the process tree, with a `/proc`
    that shows only it; its init is killed when `unshare` is killed, and the kernel then kills every process
    left in the namespace, whatever its uid, dumpability, or session.
    """
    flags: list[str] = []
    if net:
        flags.append("-n")
    if namespaces:
        flags += ["-i", "-p", "-f", "--kill-child", "--mount-proc"]
    return flags


def build_command(python: str, *, uid: int | None, gid: int | None, unshare: list[str]) -> list[str]:
    """`[unshare <flags>] [setpriv ... --] python -u main.py`: the controller's command line."""
    command = [python, "-u", "main.py"]
    if uid is not None:
        command = [*_setpriv(uid, gid), *command]
    if unshare:
        command = [UNSHARE, *unshare, *command]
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
    """What works on this host: the controller's uid and gid, `setpriv`, and, each on its own, the network
    namespace (`net_ok`, `unshare -n`) and the IPC and pid namespaces (`namespaces_ok`)."""

    uid: int | None
    gid: int | None
    setpriv_ok: bool
    net_ok: bool = False
    namespaces_ok: bool = False


def _works(command: list[str]) -> bool:
    try:
        return subprocess.run(command, capture_output=True, timeout=15, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _tool_available(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def probe_tools(config: IsolationConfig) -> ToolProbe:
    """Resolve the user and test the tools once per run, before the first invocation.

    Raise IsolationError when the user is missing or is root, when `setpriv` is absent or cannot drop
    privileges (the controller must never run as root), and, unless `config.namespaces_optional`, when
    `unshare` cannot create a requested namespace (the network namespace and the IPC and pid namespaces
    are tried separately).
    """
    uid = gid = None
    if config.user is not None:
        try:
            entry = pwd.getpwnam(config.user)
        except KeyError as error:
            raise IsolationError(f"user {config.user!r} does not exist") from error
        if entry.pw_uid == 0:
            raise IsolationError(f"user {config.user!r} is root")
        uid, gid = entry.pw_uid, entry.pw_gid
        if not _tool_available(SETPRIV):
            raise IsolationError(f"setpriv is not installed at {SETPRIV}")
        if not _works([*_setpriv(uid, gid), "true"]):
            raise IsolationError("setpriv cannot drop privileges with the requested options")
    prefix = _setpriv(uid, gid) if uid is not None else []

    def namespace_works(flags: list[str]) -> bool:
        return _tool_available(UNSHARE) and _works([UNSHARE, *flags, *prefix, "true"])

    net_ok = namespaces_ok = False
    for requested, name, flags in (
        (config.unshare_net, "net", unshare_flags(net=True, namespaces=False)),
        (config.namespaces, "namespaces", unshare_flags(net=False, namespaces=True)),
    ):
        if not requested:
            continue
        works = namespace_works(flags)
        if not works and not config.namespaces_optional:
            raise IsolationError(
                f"unshare cannot create the requested namespaces ({' '.join(flags)}): the host or container "
                "lacks CAP_SYS_ADMIN or util-linux support. Refusing to run the controller without them."
            )
        if name == "net":
            net_ok = works
        else:
            namespaces_ok = works
    return ToolProbe(uid, gid, True, net_ok, namespaces_ok)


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


def parse_proc_status(text: str) -> tuple[str, tuple[int, ...]] | None:
    """`(state letter, (real, effective, saved, fs uid))` from the text of `/proc/<pid>/status`, or None.

    Ownership is read from the `Uid:` line, never from the owner of the `/proc/<pid>` directory: a process
    that clears its dumpable flag (`prctl(PR_SET_DUMPABLE, 0)`) makes that directory root's, which would hide
    it from every sweep and every CPU reading.
    """
    state = ""
    uids: tuple[int, ...] | None = None
    for line in text.splitlines():
        if line.startswith("State:"):
            parts = line.split()
            state = parts[1] if len(parts) > 1 else ""
        elif line.startswith("Uid:"):
            try:
                uids = tuple(int(field) for field in line.split()[1:5])
            except ValueError:
                return None
    if uids is None or len(uids) != 4:
        return None
    return state, uids


def uid_pids(uid: int, proc_root: str = "/proc") -> list[int]:
    """Live (non-zombie) processes with `uid` as real, effective, saved or filesystem uid."""
    pids = []
    try:
        names = os.listdir(proc_root)
    except OSError:
        return pids
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"{proc_root}/{name}/status", encoding="utf-8", errors="replace") as handle:
                parsed = parse_proc_status(handle.read())
        except OSError:
            continue
        if parsed is None:
            continue
        state, uids = parsed
        if uid in uids and state not in ("Z", "X"):
            pids.append(int(name))
    return pids


def uid_cpu_seconds(uid: int, exclude: int, proc_root: str = "/proc") -> float:
    """`utime + stime` of every live process of `uid` other than `exclude`."""
    total = 0.0
    for pid in uid_pids(uid, proc_root):
        if pid == exclude:
            continue
        try:
            with open(f"{proc_root}/{pid}/stat", encoding="ascii", errors="replace") as handle:
                utime, stime, _, _ = parse_proc_stat(handle.read())
        except (OSError, ValueError, IndexError):
            continue
        total += (utime + stime) / os.sysconf("SC_CLK_TCK")
    return total


# --- cleanup ----------------------------------------------------------------------------------------------


def kill_uid_processes(uid: int, rounds: int = 200, proc_root: str = "/proc") -> bool:
    """SIGKILL every process of `uid`, repeating until none is left (a fork racing the kill is caught by
    the next round); stop after `rounds` rounds. Return True when no process of `uid` is left, False when
    some survive: a survivor is a channel across restarts, so the caller must stop the run."""
    for _ in range(rounds):
        pids = uid_pids(uid, proc_root)
        if not pids:
            return True
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        time.sleep(0.005)
    return not uid_pids(uid, proc_root)


def delete_owned(root: str, uid: int | None, *, make_writable: bool = False) -> int:
    """Delete, under `root`, every file and symlink owned by `uid` (every one when `uid` is None) and every
    directory it owns that ends up empty; `root` itself stays. Return the number of files deleted.

    The walk uses directory file descriptors only and never follows a symlink, so a link planted by the
    controller cannot lead the deletion (or a mode change) outside the tree, and it is iterative, so a very
    deep tree cannot exhaust the stack. With `make_writable`, a directory gets owner read, write and search
    permission through its open descriptor before it is emptied (a read-only directory cannot be emptied);
    this is for trees the platform itself owns, not for the shared temporary directories.
    """
    try:
        top = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return 0
    if make_writable:
        _fchmod_writable(top)
    removed = 0
    # frame: (fd, parent fd, name in parent, entries still to visit, directory is ours to remove)
    frames: list[tuple[int, int | None, str | None, list[str], bool]] = [
        (top, None, None, _listdir(top), False)
    ]
    while frames:
        fd, parent_fd, name, pending, owned = frames[-1]
        if pending:
            entry = pending.pop()
            try:
                info = os.stat(entry, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    child = _open_directory(entry, fd, make_writable)
                    child_owned = uid is None or os.fstat(child).st_uid == uid
                    if make_writable and child_owned:
                        _fchmod_writable(child)
                    frames.append((child, fd, entry, _listdir(child), child_owned))
                elif uid is None or info.st_uid == uid:
                    os.unlink(entry, dir_fd=fd)
                    removed += 1
            except OSError:
                continue
            continue
        frames.pop()
        os.close(fd)
        if parent_fd is not None and name is not None and owned:
            try:
                os.rmdir(name, dir_fd=parent_fd)
            except OSError:
                pass  # not empty (other users' files) or already gone
    return removed


def _open_directory(name: str, dir_fd: int, make_writable: bool) -> int:
    """Open the directory `name` of `dir_fd` without following a link. Root opens any directory; for a
    non-root development run on a platform with `lchmod` (macOS) a directory without owner permissions is
    first given them. Linux has no race-free way to do that, so a non-root run there leaves such a
    directory behind: the privileged run, which is the one that matters, never reaches this."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        return os.open(name, flags, dir_fd=dir_fd)
    except PermissionError:
        if not make_writable or os.geteuid() == 0 or os.chmod not in os.supports_follow_symlinks:
            raise
        os.chmod(name, 0o700, dir_fd=dir_fd, follow_symlinks=False)
        return os.open(name, flags, dir_fd=dir_fd)


def _listdir(fd: int) -> list[str]:
    try:
        return os.listdir(fd)
    except OSError:
        return []


def _fchmod_writable(fd: int) -> None:
    try:
        os.fchmod(fd, stat.S_IMODE(os.fstat(fd).st_mode) | 0o700)
    except OSError:
        pass


def remove_tree(path: str) -> None:
    """Delete a directory the platform created (the fresh HOME, the controller copy) with everything in it,
    through directory descriptors only (no path-based `chmod` or `walk` for a controller to race)."""
    for _ in range(3):
        delete_owned(path, None, make_writable=True)
        try:
            os.rmdir(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            continue
    shutil.rmtree(path, ignore_errors=True)  # fd-based on Linux; a last resort


def copy_controller_tree(source: str, target: str) -> None:
    """Copy the controller directory to `target`, which must not exist, owned by the caller (root under
    isolation) and read-only: directories 0555, files 0444, so the candidate's user can read and run it and
    can change nothing in it [PROTO-1: the controller directory is read-only]. Anything but a regular file
    or a directory is refused, as a link planted after `check_controller_dir` would otherwise be followed.
    """
    os.mkdir(target)
    directories = [target]
    for directory, subdirs, files in os.walk(source, followlinks=False):
        relative = os.path.relpath(directory, source)
        out = target if relative == "." else os.path.join(target, relative)
        for name in subdirs:
            info = os.lstat(os.path.join(directory, name))
            if not stat.S_ISDIR(info.st_mode):
                raise IsolationError(f"{os.path.join(directory, name)} is not a regular file or directory")
            os.mkdir(os.path.join(out, name))
            directories.append(os.path.join(out, name))
        for name in files:
            origin = os.path.join(directory, name)
            if not stat.S_ISREG(os.lstat(origin).st_mode):
                raise IsolationError(f"{origin} is not a regular file or directory")
            descriptor = os.open(origin, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(descriptor, "rb") as src, open(os.path.join(out, name), "wb") as dst:
                shutil.copyfileobj(src, dst)
            os.chmod(os.path.join(out, name), 0o444)
    for directory in reversed(directories):  # children first, so each is made read-only last
        os.chmod(directory, 0o555)


def make_controller_copy(source: str) -> tuple[str, str]:
    """`(parent, copy)`: a fresh root-owned directory `parent` (0755, searchable by the candidate) holding
    the read-only copy `copy` of the controller directory `source`. The caller makes it once per run, before
    any controller process exists, and removes `parent` with `remove_tree` when the run ends."""
    parent = tempfile.mkdtemp(prefix="meridian-ctrl-")
    try:
        os.chmod(parent, 0o755)
        copy = os.path.join(parent, "controller")
        copy_controller_tree(source, copy)
    except BaseException:
        remove_tree(parent)
        raise
    return parent, copy


def require_unwritable_by(source: str, uid: int, gid: int | None) -> None:
    """Raise IsolationError when any entry of the tree `source` (the root included) is owned by `uid` or can
    be written by it: owned by `uid`, writable by everyone, or group-writable with `gid` as its group
    (supplementary groups are cleared when the privileges are dropped, so no other group counts).

    A controller that can write the directory it was loaded from could leave state there for the next
    start to copy [PROTO-1]; the run is refused instead.
    """
    entries = [source]
    for directory, subdirs, files in os.walk(source, followlinks=False):
        entries += [os.path.join(directory, name) for name in (*subdirs, *files)]
    for entry in entries:
        info = os.lstat(entry)
        if info.st_uid == uid:
            raise IsolationError(f"{entry} is owned by the candidate user (uid {uid})")
        mode = info.st_mode
        if mode & stat.S_IWOTH or (mode & stat.S_IWGRP and gid is not None and info.st_gid == gid):
            raise IsolationError(f"{entry} is writable by the candidate user (mode {stat.S_IMODE(mode):04o})")
