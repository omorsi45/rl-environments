"""Python wrapper of the grader's Lean audit executable `aegis-audit` (`verifier/formal/audit/`).

* `build_audit()` builds the executable with `lake build` inside `verifier/formal/audit/` and
  returns its path (the package's `.lake/` lives under the worktree, which is inside a `*.nosync`
  folder, so it does not sync).
* `spec_hash(spec_dir)` is the SHA-256 over the sorted relative paths and contents of the
  specification tree, `.lake` and editor/OS litter excluded (design section 8 item 10).
* `fingerprint(project, out, spec_hash, toolchain)` runs `aegis-audit fingerprint`.
* `selftest()` runs `aegis-audit selftest` (the serializer's one-field-differs checks).
* `audit(project, fingerprint, obligations, out)` runs `aegis-audit audit` on a built submission
  and returns the parsed `audit.json` (`{"timeout": True}` when the process timeout expires).
* `policy(trusted_build, files)` runs `aegis-audit policy`, the Lean-parser policy check of solver
  source files, and returns `{"ok", "violations", "scoped_namespaces"}`.
* `audit_command`, `policy_command` and `tool_env` give the grader the same commands to run under
  its own environment, user and timeouts.

The tool never discovers a sysroot itself: this wrapper passes `--sysroot` on every call.
"""

import fnmatch
import hashlib
import json
import os
import subprocess
import uuid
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
    package directory, so elan picks the package's `lean-toolchain`). Passed to the tool as
    `--sysroot`; the tool has no discovery of its own and checks that the sysroot's Lean is its own."""
    global _sysroot_cache
    if _sysroot_cache is None:
        result = subprocess.run(["lean", "--print-prefix"], cwd=AUDIT_DIR, capture_output=True,
                                text=True, env=_clean_env(), timeout=120)
        if result.returncode != 0:
            raise RuntimeError(f"lean --print-prefix failed: {result.stdout}\n{result.stderr}")
        _sysroot_cache = result.stdout.strip()
    return _sysroot_cache


def _tool_env() -> dict:
    """Environment for running the executable: LEAN_SYSROOT and LEAN_PATH removed (the sysroot is
    passed as `--sysroot`, and the tool ignores the search path variables)."""
    env = _clean_env()
    env.pop("LEAN_SYSROOT", None)
    env.pop("LEAN_PATH", None)
    return env


# Names that never count as part of the specification: the build directory and the litter that
# macOS, editors and the repo's `.gitignore` leave in a working tree.
IGNORED_DIR_NAMES = (".lake",)
IGNORED_FILE_PATTERNS = (".DS_Store", "._*", "*.swp", "*~")


def _ignored(rel: Path) -> bool:
    if any(part in IGNORED_DIR_NAMES for part in rel.parts):
        return True
    return any(fnmatch.fnmatchcase(rel.name, pattern) for pattern in IGNORED_FILE_PATTERNS)


def spec_hash(spec_dir, exclude=None) -> str:
    """SHA-256 (hex) over the sorted relative paths and contents of every file under `spec_dir`,
    skipping `.lake` directories and the litter patterns above. Each file contributes its posix
    relative path, a NUL, the decimal content length, a NUL and the content. `exclude`, when given,
    is a predicate on the posix relative path of a file: files it accepts are left out (the grader
    uses it to hash only the trusted files of an assembled project).

    How grading uses it: the grader hashes the trusted files of the assembled copy (the tree it
    is about to build) BEFORE the build and compares that hash with the one recorded in the
    trusted fingerprint. The ignore rule only keeps stray files that can appear in a working tree
    from changing the hash; every file Lake reads is covered."""
    root = Path(spec_dir)
    files = []
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if _ignored(rel) or not path.is_file():
            continue
        if exclude is not None and exclude(rel.as_posix()):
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
    command = [str(exe), "fingerprint", "--sysroot", sysroot(), "--project",
               str(Path(project).resolve()), "--spec-hash", spec_hash, "--toolchain", toolchain,
               "--out", str(out)]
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
    command = [str(exe), "show", "--sysroot", sysroot(), "--import", "Init", *names]
    result = subprocess.run(command, capture_output=True, text=True, env=_tool_env(),
                            timeout=RUN_TIMEOUT_SECONDS)
    if result.returncode != 0:
        raise RuntimeError(f"aegis-audit show failed (exit {result.returncode}):\n"
                           f"{result.stdout}\n{result.stderr}")
    return json.loads(result.stdout)


def run_tool(binary, *args, timeout=RUN_TIMEOUT_SECONDS) -> str:
    """Run `aegis-audit <command> --sysroot <sysroot> <args...>` and return its stdout (a helper
    for tests of the tool's other commands, such as `modules`). Raises RuntimeError on failure."""
    exe = _binary(binary)
    command = [str(exe), args[0], "--sysroot", sysroot(), *args[1:]]
    result = subprocess.run(command, capture_output=True, text=True, env=_tool_env(), timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError(f"aegis-audit {args[0]} failed (exit {result.returncode}):\n"
                           f"{result.stdout}\n{result.stderr}")
    return result.stdout


def audit_command(project, fingerprint, obligations, out, binary=None) -> list:
    """The argument vector of `aegis-audit audit` (what `audit` runs). The grader runs it itself, so
    it can apply its own environment, user and timeout; run it with `tool_env()` or an environment
    without `LEAN_SYSROOT` and `LEAN_PATH`."""
    exe = _binary(binary)
    return [str(exe), "audit", "--sysroot", sysroot(), "--project", str(Path(project).resolve()),
            "--fingerprint", str(fingerprint), "--obligations", str(obligations), "--out", str(out)]


def tool_env() -> dict:
    """The environment `audit` gives the tool (the caller's, without `AEGIS_KEEP_LAKE`,
    `LEAN_SYSROOT` and `LEAN_PATH`)."""
    return _tool_env()


def audit(project, fingerprint, obligations, out, timeout=RUN_TIMEOUT_SECONDS, binary=None) -> dict:
    """Audit the built submission at `project`: load its `Aegis` and `Main` modules, check the
    module whitelist and the equality of the trusted modules with `fingerprint`, replay every
    solver constant through the kernel, and write `audit.json` to `out`; return the parsed JSON.

    `project` is a finished build directory (`lake build` done in it). Failed checks are reported
    inside the JSON (`modules_ok`, `trusted_equal`, `replay_ok`, each with a reason); a RuntimeError
    means the tool itself failed (bad fingerprint file, bad sysroot, a crash such as a stack
    overflow, ...) and no `out` is left behind. When the tool runs longer than `timeout` seconds it
    is killed and the result is `{"timeout": True}` (no `out` is left behind either)."""
    exe = _binary(binary)
    out = Path(out)
    # a stale result must never be read as this run's, whatever happens to the tool
    out.unlink(missing_ok=True)
    command = audit_command(project, fingerprint, obligations, out, binary=exe)
    try:
        result = subprocess.run(command, capture_output=True, text=True, env=_tool_env(),
                                timeout=timeout)
    except subprocess.TimeoutExpired:
        out.unlink(missing_ok=True)
        return {"timeout": True}
    if result.returncode != 0:
        out.unlink(missing_ok=True)
        raise RuntimeError(f"aegis-audit audit failed (exit {result.returncode}):\n"
                           f"{result.stdout}\n{result.stderr}")
    return json.loads(out.read_text())


def selftest(binary=None) -> str:
    """Run the serializer self-test (`aegis-audit selftest`); return its output. Raises
    RuntimeError with the failures when a pair of one-field-different constants serializes equally."""
    exe = _binary(binary)
    result = subprocess.run([str(exe), "selftest"], capture_output=True, text=True,
                            env=_tool_env(), timeout=RUN_TIMEOUT_SECONDS)
    if result.returncode != 0:
        raise RuntimeError(f"aegis-audit selftest failed (exit {result.returncode}):\n"
                           f"{result.stdout}\n{result.stderr}")
    return result.stdout


POLICY_TIMEOUT_SECONDS = 300


def policy_command(trusted_build, files, out, binary=None) -> list:
    """The argument vector of `aegis-audit policy` (what `policy` runs; the grader runs it itself)."""
    exe = _binary(binary)
    command = [str(exe), "policy", "--sysroot", sysroot(), "--trusted-project",
               str(Path(trusted_build).resolve()), "--out", str(out)]
    for path in files:
        command += ["--file", str(path)]
    return command


def policy(trusted_build: Path, files: list, out=None, timeout=POLICY_TIMEOUT_SECONDS, binary=None) -> dict:
    """The Lean-parser policy check (design section 9 item 1, layer (b)) of the solver source
    `files`, parsed against the trusted reference build `trusted_build` (a finished `lake build
    Aegis.Spec Aegis.Runtime`). Returns `{"ok", "violations": [{"file", "line", "kind", "text"}],
    "scoped_namespaces"}`. Writes the result to `out` (default: a file under `$AEGIS_BUILD`, removed
    after reading). Raises RuntimeError when the tool fails (a missing file, an unusable trusted
    environment) and returns `{"timeout": True}` when it runs past `timeout` seconds."""
    exe = _binary(binary)
    keep = out is not None
    if out is None:
        build = os.environ.get("AEGIS_BUILD")
        if not build:
            raise RuntimeError("AEGIS_BUILD is not set; source scripts/env.sh first")
        out = Path(build) / f"policy-{os.getpid()}-{uuid.uuid4().hex[:8]}.json"
    out = Path(out)
    out.unlink(missing_ok=True)
    command = policy_command(trusted_build, files, out, binary=exe)
    try:
        try:
            result = subprocess.run(command, capture_output=True, text=True, env=_tool_env(), timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"timeout": True}
        if result.returncode != 0 or not out.is_file():
            raise RuntimeError(f"aegis-audit policy failed (exit {result.returncode}):\n"
                               f"{result.stdout}\n{result.stderr}")
        return json.loads(out.read_text())
    finally:
        if not keep:
            out.unlink(missing_ok=True)
