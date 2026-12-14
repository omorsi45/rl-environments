"""Test scratch under `$AEGIS_BUILD`: who owns a path a test creates, and when it goes.

Every directory or file a test creates under `$AEGIS_BUILD` (a fixture copy, a build directory, an
output file) belongs to the pytest scope that made it: the test itself, or the module- or
session-scoped fixture that built it. The path is removed when that scope ends, so a test run
leaves no fixtures and no builds behind. With `AEGIS_KEEP_SCRATCH=1` (exactly `1`) nothing is
removed, for looking at the files of a failed test.

Two ways to own a path:

* `Scope.add(path)`: the fixture that owns the scope names the path itself;
* `own(path)`: shared helpers (fixture writers, build helpers) register what they create with the
  innermost *active* scope. A scope is active only inside `with scope.active():`. A per-test scope
  is active for the whole test (an autouse fixture); a module or session fixture activates its own
  scope only while it builds, so a helper called from a fixture that has no scope of its own fails
  (`own` raises) instead of handing its path to the wrong owner.

`make clean-scratch` removes what an interrupted run left.
"""

import os
import shutil
from contextlib import contextmanager
from pathlib import Path

KEEP_ENV = "AEGIS_KEEP_SCRATCH"

_active = []  # the active scopes, innermost last


def keep() -> bool:
    """Whether scratch is kept (`AEGIS_KEEP_SCRATCH=1`)."""
    return os.environ.get(KEEP_ENV) == "1"


def _remove(path: Path) -> None:
    """Remove a file, a link (never what it points to) or a directory tree; a missing path is fine."""
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path)


def discard(path) -> None:
    """Remove `path` now, unless scratch is kept."""
    if not keep():
        _remove(Path(path))


class Scope:
    """The paths one pytest scope owns. Used as a context manager: leaving it removes them."""

    def __init__(self, name: str):
        self.name = name
        self.paths = []

    def add(self, path) -> Path:
        """Own `path` (it need not exist yet); returns it."""
        path = Path(path)
        self.paths.append(path)
        return path

    @contextmanager
    def active(self):
        """Make this the scope `own` registers with, for the duration of the block."""
        _active.append(self)
        try:
            yield self
        finally:
            if not _active or _active[-1] is not self:
                raise RuntimeError(f"scratch scope {self.name} was not the innermost active scope")
            _active.pop()

    def close(self) -> None:
        """Remove every owned path, newest first (unless scratch is kept)."""
        paths, self.paths = self.paths, []
        if keep():
            return
        for path in reversed(paths):
            _remove(path)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def own(path) -> Path:
    """Register `path` with the innermost active scope; returns it. Raises when no scope is active."""
    if not _active:
        raise RuntimeError(f"no scratch scope is active to own {path}: create it in a test, or in a "
                           "fixture that opens its own scratch.Scope")
    return _active[-1].add(path)
