"""Real CPU time of a process tree on macOS, through libproc and ctypes (standard library only).

`proc_pid_rusage(pid, RUSAGE_INFO_V2, ...)` reports a process's user and system time, and the time of the
children it has already waited for, in Mach absolute time units; `mach_timebase_info` converts them to
nanoseconds. Live children are found with `proc_listchildpids`, best effort. Nothing here is used on Linux
(`/proc` is read there) or when libproc cannot be loaded: `tree_cpu_seconds` then returns None and the caller
falls back to wall-clock time.
"""

from __future__ import annotations

import ctypes
import platform
from functools import lru_cache

RUSAGE_INFO_V2 = 2
_MAX_PIDS_PER_LEVEL = 1024
_MAX_PROCESSES = 4096


class _TimebaseInfo(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


class _RusageInfoV2(ctypes.Structure):
    """`struct rusage_info_v2` of <sys/resource.h>."""

    _fields_ = [
        ("ri_uuid", ctypes.c_uint8 * 16),
        ("ri_user_time", ctypes.c_uint64),
        ("ri_system_time", ctypes.c_uint64),
        ("ri_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_interrupt_wkups", ctypes.c_uint64),
        ("ri_pageins", ctypes.c_uint64),
        ("ri_wired_size", ctypes.c_uint64),
        ("ri_resident_size", ctypes.c_uint64),
        ("ri_phys_footprint", ctypes.c_uint64),
        ("ri_proc_start_abstime", ctypes.c_uint64),
        ("ri_proc_exit_abstime", ctypes.c_uint64),
        ("ri_child_user_time", ctypes.c_uint64),
        ("ri_child_system_time", ctypes.c_uint64),
        ("ri_child_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_child_interrupt_wkups", ctypes.c_uint64),
        ("ri_child_pageins", ctypes.c_uint64),
        ("ri_child_elapsed_abstime", ctypes.c_uint64),
        ("ri_diskio_bytesread", ctypes.c_uint64),
        ("ri_diskio_byteswritten", ctypes.c_uint64),
    ]


def ticks_to_seconds(ticks: int, *, numer: int, denom: int) -> float:
    """Mach absolute time units to seconds: nanoseconds are `ticks * numer / denom`."""
    return ticks * numer / denom / 1e9


@lru_cache(maxsize=1)
def _load() -> tuple[ctypes.CDLL, int, int] | None:
    """The libproc handle and the `(numer, denom)` Mach timebase, or None when this host has neither."""
    if platform.system() != "Darwin":
        return None
    try:
        lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        system = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        lib.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        lib.proc_pid_rusage.restype = ctypes.c_int
        lib.proc_listchildpids.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        lib.proc_listchildpids.restype = ctypes.c_int
        system.mach_timebase_info.argtypes = [ctypes.POINTER(_TimebaseInfo)]
        system.mach_timebase_info.restype = ctypes.c_int
        info = _TimebaseInfo()
        if system.mach_timebase_info(ctypes.byref(info)) != 0 or info.denom == 0:
            return None
        return lib, int(info.numer), int(info.denom)
    except (OSError, AttributeError):
        return None


def available() -> bool:
    return _load() is not None


def _own_ticks(lib: ctypes.CDLL, pid: int) -> int | None:
    """User and system Mach ticks of `pid` and of the children it has waited for, or None on failure."""
    usage = _RusageInfoV2()
    if lib.proc_pid_rusage(pid, RUSAGE_INFO_V2, ctypes.byref(usage)) != 0:
        return None
    return usage.ri_user_time + usage.ri_system_time + usage.ri_child_user_time + usage.ri_child_system_time


def _live_children(lib: ctypes.CDLL, pid: int) -> list[int]:
    buffer = (ctypes.c_int * _MAX_PIDS_PER_LEVEL)()
    count = lib.proc_listchildpids(pid, buffer, ctypes.sizeof(buffer))
    if count <= 0:
        return []
    return [buffer[i] for i in range(min(count, _MAX_PIDS_PER_LEVEL)) if buffer[i] > 0]


def tree_cpu_seconds(pid: int) -> float | None:
    """CPU seconds of `pid`, the children it has waited for, and its live descendants.

    None when libproc is unavailable or the call fails for `pid` itself (no such process). A live
    descendant that cannot be read, or that ended in between, is skipped: the sum is best effort there.
    """
    loaded = _load()
    if loaded is None:
        return None
    lib, numer, denom = loaded
    root = _own_ticks(lib, pid)
    if root is None:
        return None
    total = root
    seen = {pid}
    frontier = [pid]
    while frontier and len(seen) < _MAX_PROCESSES:
        parent = frontier.pop()
        for child in _live_children(lib, parent):
            if child in seen:
                continue
            seen.add(child)
            frontier.append(child)
            ticks = _own_ticks(lib, child)
            if ticks is not None:
                total += ticks
    return ticks_to_seconds(total, numer=numer, denom=denom)
