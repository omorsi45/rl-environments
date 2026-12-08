"""Python wrapper of the grader's Lean audit executable `aegis-audit` (`verifier/formal/audit/`).

* `build_audit()` builds the executable with `lake build` inside `verifier/formal/audit/` and
  returns its path (the package's `.lake/` lives under the worktree, which is inside a `*.nosync`
  folder, so it does not sync).
* `spec_hash(spec_dir)` is the SHA-256 over the sorted relative paths and contents of the
  specification tree, `.lake` excluded (design section 8 item 10).
* `fingerprint(project, out, spec_hash, toolchain)` runs `aegis-audit fingerprint`.
"""

import hashlib
import json
import os
import subprocess
from pathlib import Path

AUDIT_DIR = Path(__file__).resolve().parent / "audit"
AUDIT_BINARY = AUDIT_DIR / ".lake" / "build" / "bin" / "aegis-audit"
BUILD_TIMEOUT_SECONDS = 1200
RUN_TIMEOUT_SECONDS = 900

_binary_cache = None
_sysroot_cache = None


def _clean_env() -> dict:
    """The environment of the audit tool: the caller's, without the keep-lake switch."""
    env = dict(os.environ)
    env.pop("AEGIS_KEEP_LAKE", None)
    return env


def build_audit() -> Path:
    """Build `aegis-audit` and return the path of the executable. Raises RuntimeError on failure."""
    global _binary_cache
    result = subprocess.run(["lake", "build"], cwd=AUDIT_DIR, capture_output=True, text=True,
                            env=_clean_env(), timeout=BUILD_TIMEOUT_SECONDS)
    if result.returncode != 0:
        raise RuntimeError(f"building aegis-audit failed (exit {result.returncode}):\n"
                           f"{result.stdout}\n{result.stderr}")
    if not AUDIT_BINARY.is_file():
        raise RuntimeError(f"aegis-audit not found after the build: {AUDIT_BINARY}")
    _binary_cache = AUDIT_BINARY
    return AUDIT_BINARY


def _binary(binary):
    if binary is not None:
        return Path(binary)
    return _binary_cache if _binary_cache is not None else build_audit()


def sysroot() -> str:
    """The Lean system root of the audit package's toolchain (`lean --print-prefix` run in the
    package directory, so elan picks the package's `lean-toolchain`). The tool reads it from
    LEAN_SYSROOT."""
    global _sysroot_cache
    if _sysroot_cache is None:
        result = subprocess.run(["lean", "--print-prefix"], cwd=AUDIT_DIR, capture_output=True,
                                text=True, env=_clean_env(), timeout=120)
        if result.returncode != 0:
            raise RuntimeError(f"lean --print-prefix failed: {result.stdout}\n{result.stderr}")
        _sysroot_cache = result.stdout.strip()
    return _sysroot_cache


def _tool_env() -> dict:
    """Environment for running the executable: LEAN_SYSROOT set, LEAN_PATH removed."""
    env = _clean_env()
    env["LEAN_SYSROOT"] = sysroot()
    env.pop("LEAN_PATH", None)
    return env


def spec_hash(spec_dir) -> str:
    """SHA-256 (hex) over the sorted relative paths and contents of every file under `spec_dir`,
    skipping any path with a `.lake` component. Each file contributes its posix relative path, a
    NUL, the decimal content length, a NUL and the content."""
    root = Path(spec_dir)
    files = []
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if ".lake" in rel.parts or not path.is_file():
            continue
        files.append((rel.as_posix(), path))
    files.sort(key=lambda item: item[0])
    digest = hashlib.sha256()
    for rel, path in files:
        data = path.read_bytes()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(len(data)).encode("ascii"))
        digest.update(b"\0")
        digest.update(data)
    return digest.hexdigest()


def fingerprint(project, out, spec_hash, toolchain, binary=None) -> Path:  # noqa: A002 (name fixed by the plan)
    """Write the trusted fingerprint of the build at `project` to `out`; return `out` as a Path.

    `project` is a trusted-only build directory (`lake build Aegis.Spec Aegis.Runtime` done in it).
    Raises RuntimeError with the tool's output when it fails.
    """
    exe = _binary(binary)
    out = Path(out)
    command = [str(exe), "fingerprint", "--project", str(project), "--spec-hash", spec_hash,
               "--toolchain", toolchain, "--out", str(out)]
    result = subprocess.run(command, capture_output=True, text=True, env=_tool_env(),
                            timeout=RUN_TIMEOUT_SECONDS)
    if result.returncode != 0:
        raise RuntimeError(f"aegis-audit fingerprint failed (exit {result.returncode}):\n"
                           f"{result.stdout}\n{result.stderr}")
    return out


def show_constants(names, binary=None) -> dict:
    """Serialize the named constants of the toolchain's `Init` (a unit-test helper): returns
    `{name: serialized}`. Raises RuntimeError, naming the constant, when one does not exist."""
    exe = _binary(binary)
    command = [str(exe), "show", "--import", "Init", *names]
    result = subprocess.run(command, capture_output=True, text=True, env=_tool_env(),
                            timeout=RUN_TIMEOUT_SECONDS)
    if result.returncode != 0:
        raise RuntimeError(f"aegis-audit show failed (exit {result.returncode}):\n"
                           f"{result.stdout}\n{result.stderr}")
    return json.loads(result.stdout)
