"""The grader: one submission in, `reward.json` out (design sections 2, 5, 8 and 9).

    python -m verifier.formal.grade --submission DIR --out-dir DIR [--fingerprint PATH]
                                    [--trusted-build DIR] [--trust-mode isolated|local-authoring]
                                    [--run-as USER]
                                    [--budget-seconds N] [--skip-policy] [--keep-work]

Trust modes (design section 8 item 12):
* `local-authoring` (the default): for author-controlled submissions only; every step runs as the
  grader's own user and `reward.json` carries `"untrusted_local": true`.
* `isolated`: for model submissions, inside the verifier container, where the toolchain,
  `specification/`, `verifier/`, the fingerprint and the audit binary are root-owned and read-only
  to USER. It requires `--run-as USER` and `--fingerprint`, refuses `--skip-policy`, and uses the
  audit binary as installed (it is not rebuilt).
`--run-as USER` (Linux, as root): the build, the audit and the behavioral suite run through
`runuser -u USER --` with exactly the step's environment (`env -i`), every process of USER is
killed (`pkill -KILL -u USER`) after each of them, and USER can write only the directories those
steps need (`.lake` of the project, the step outputs, HOME, TMPDIR and the Lake cache directory of
the grade). On macOS the option is refused: there is no `runuser`.

Pipeline, in order (a failed step skips the steps that depend on it; every step is recorded):

1. `assemble`: `verifier/formal/assemble.py` copies the trusted `specification/` and the
   submission's `Aegis/Impl*` and `Aegis/Proofs*` files into a fresh directory
   `$AEGIS_BUILD/grade-<id>/project` (no overlays, no `--keep-lake`). A refused submission (a link,
   a special file) fails the policy.
2. `trusted-files`: the SHA-256 of the assembled copy's trusted files (everything but the solver
   files and `assembly.json`) must equal the fingerprint's `spec_hash`; else the grade stops with
   an infrastructure error.
3. `policy-python` and `policy-lean`: the two policy layers on the assembled solver files (design
   section 9 item 1), both before any build: the textual scan (`policy_scan.py`, layer (a)) and the
   authoritative Lean-parser check (`aegis-audit policy`, layer (b), against the trusted reference
   build: `--trusted-build`, by default `$AEGIS_BUILD/trusted-ref/project`). Both always run and
   both are recorded in `policy.json`; a violation of either stops the grade: nothing is built
   (`build_ok` null).
4. `build`: `lake build` in the assembled project with a clean environment: only `PATH`, `HOME`
   and `TMPDIR` in the grade directory, `ELAN_HOME`, `LANG`, and Lake's artifact cache switched off
   (`LAKE_ARTIFACT_CACHE=false`: by default Lake v4.36 reads cached artifacts, `Lake/Config/Monad.lean`
   `Package.isArtifactCacheReadable`; `LAKE_CACHE_DIR` set to an empty directory of the grade;
   `LAKE_NO_CACHE=true`, no cloud build caches). Timeout `BUILD_TIMEOUT_SECONDS` (1200 s). The full
   output is `build.log`.
5. `audit`: `aegis-audit audit` (`audit.json`), timeout `AUDIT_TIMEOUT_SECONDS` (900 s).
6. `behavioral`: `python -m verifier.behavioral.run_suite` on the built binary, only when the audit
   gates `modules_ok`, `trusted_equal`, `replay_ok`, `engine_ok`, `main_ok` and `dependency_ok`
   all hold (never run native code of a submission the audit rejected). Its wall-clock budget is
   `--budget-seconds` (default `DEFAULT_BUDGET_SECONDS`, 2400 s), forwarded to the runner, with a
   backstop timeout of the budget plus `BEHAVIORAL_MARGIN_SECONDS` (600 s).

Outputs in `--out-dir`: `reward.json`, `reward.txt` (the reward and a newline), `grade-log.json`
(every step's command, exit code, duration and the first 4000 characters of its output),
`build.log`, `audit.json`, `behavioral.json`, `policy.json`, `assembly.json` (each when its step
ran). `reward.json` fields:

  reward                1 iff policy_ok, build_ok, audit_ok, every behavioral case passed, no
                        resource timeout and no infrastructure error; else 0
  policy_ok             both policy layers passed (null with --skip-policy, or when the Lean-parser
                        check produced no result)
  build_ok              the build succeeded (null when it did not run)
  audit_ok              the audit's `ok` (null when it did not run or the tool failed)
  obligations_proven    obligations the audit counted (present, right type, allowed axioms and a
                        successful kernel replay)
  refinement_proven     the same, restricted to o03-o06
  o01 .. o17            per obligation: counted
  behavioral_passed, behavioral_total, behavioral_infrastructure_failures
                        from the behavioral results (null when the suite did not run)
  defect_claimed        `Aegis.Proofs.defect_witness` exists (null without an audit)
  defect_witness_valid  the audit's `defect_witness.valid` (null without an audit)
  seconds               wall time of the grade
  untrusted_local       true: graded in local-authoring mode, for author-controlled submissions
                        (false in isolated mode)
  resource_timeout      a build or audit timeout, a replay `deep_recursion`, or a behavioral
                        `resource:` or `timeout:` failure
  infrastructure_error  a verifier-side fault (the audit tool crashed, the trusted-file hash
                        differs, the behavioral runner failed, a behavioral `infrastructure:`
                        failure): not a solver failure

`--skip-policy` is for tests only (it lets the audit be tested on submissions the policy would
stop). `--keep-work` keeps `$AEGIS_BUILD/grade-<id>/` (removed by default).

Exit status: 0 when `reward.json` was written (whatever the reward), 2 when the grader refused to
run (bad arguments or configuration; nothing is written), 1 when the grader itself failed.
"""

import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import traceback
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from verifier.formal import assemble, audit_tool, policy_scan

REPO = Path(__file__).resolve().parents[2]
SPEC = REPO / "specification"
OBLIGATIONS = SPEC / "obligations.json"
ASSEMBLER = REPO / "verifier" / "formal" / "assemble.py"

LOCAL = "local-authoring"
ISOLATED = "isolated"
BUILD_TIMEOUT_SECONDS = 1200
AUDIT_TIMEOUT_SECONDS = 900
POLICY_TIMEOUT_SECONDS = 300

GATES = ("modules_ok", "trusted_equal", "replay_ok", "engine_ok", "main_ok", "dependency_ok")
REFINEMENT = ("o03", "o04", "o05", "o06")
OUTPUT_FILES = ("reward.json", "reward.txt", "grade-log.json", "build.log", "audit.json",
                "behavioral.json", "policy.json", "assembly.json")
OUTPUT_LIMIT = 4000
DEFAULT_BUDGET_SECONDS = 2400.0  # engine B's suite takes 630 to 697 s on the authoring host (2026-12-08)
# the behavioral runner stops itself at its budget; this is only a backstop for a runner that hangs
BEHAVIORAL_MARGIN_SECONDS = 600
EXIT_REFUSED = 2


class Refused(Exception):
    """The grader will not run (bad arguments or configuration): exit status 2, nothing written."""


@dataclass
class ProcessResult:
    returncode: Optional[int]  # None when the process was killed at its timeout
    output: str  # stdout and stderr, interleaved
    timed_out: bool
    seconds: float


def run_process(argv, cwd, env, timeout=None) -> ProcessResult:
    """Run `argv` in its own process group; on a timeout kill the whole group. After the process
    ends, whatever is left of its group is killed too (no step leaves a process behind)."""
    started = time.monotonic()
    proc = subprocess.Popen([str(a) for a in argv], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        _kill_group(proc.pid)
        out, _ = proc.communicate()
        timed_out = True
    _kill_group(proc.pid)
    return ProcessResult(None if timed_out else proc.returncode, out.decode("utf-8", "replace"),
                         timed_out, round(time.monotonic() - started, 3))


def _kill_group(pgid):
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _required_env(name) -> str:
    value = os.environ.get(name)
    if not value:
        raise Refused(f"{name} is not set; source scripts/env.sh first")
    return value


def aegis_build() -> Path:
    return Path(_required_env("AEGIS_BUILD"))


def toolchain() -> str:
    return (SPEC / "lean-toolchain").read_text().strip()


def base_env(work: Path) -> dict:
    """The environment of every graded step: nothing of the grader's own environment except
    `ELAN_HOME` and `LANG`; `HOME` and `TMPDIR` are directories of this grade."""
    elan = _required_env("ELAN_HOME")
    return {
        "PATH": f"{elan}/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(work / "home"),
        "TMPDIR": str(work / "tmp"),
        "ELAN_HOME": elan,
        "LANG": os.environ.get("LANG") or "en_US.UTF-8",
    }


def build_env(work: Path) -> dict:
    """The environment of the grading build (design section 2): `base_env` plus Lake's artifact
    cache switched off. Lake v4.36 (`Lake/Config/Env.lean`, `Lake/Config/Monad.lean`) reads
    `LAKE_ARTIFACT_CACHE` as the workspace default of `enableArtifactCache?`; the trusted lakefile
    does not set the package option, so `false` turns off both reading (default: on) and writing
    the cache. `LAKE_CACHE_DIR` points at an empty directory of this grade (no shared cache
    directory, such as the toolchain's, is ever consulted), and `LAKE_NO_CACHE=true` disables
    downloads of cloud build caches."""
    return {**base_env(work), "LAKE_ARTIFACT_CACHE": "false", "LAKE_CACHE_DIR": str(work / "lake-cache"),
            "LAKE_NO_CACHE": "true"}


def build_command() -> list:
    return ["lake", "build"]


def audit_argv(project, fingerprint, out, binary) -> list:
    """The audit command (a function, so tests can replace it)."""
    return audit_tool.audit_command(project, fingerprint, OBLIGATIONS, out, binary=binary)


def policy_argv(trusted_build, files, out, binary) -> list:
    """The Lean-parser policy command (a function, so tests can replace it)."""
    return audit_tool.policy_command(trusted_build, files, out, binary=binary)


def grader_env() -> dict:
    """The environment of the grader's own helpers (the assembler): the caller's, without the
    authoring-only keep-lake switch."""
    return {k: v for k, v in os.environ.items() if k != "AEGIS_KEEP_LAKE"}


def obligation_ids() -> list:
    """`o01`..`o17` in the order of `obligations.json` (the prefix of each theorem's last name
    component)."""
    ids = []
    for entry in json.loads(OBLIGATIONS.read_text()):
        last = entry["theorem"].split(".")[-1]
        ids.append(last.split("_", 1)[0])
    return ids


def is_solver_file(rel: str) -> bool:
    """A file the assembler takes from the submission (`Aegis/Impl*`, `Aegis/Proofs*`)."""
    return assemble.is_allowed(rel)


def trusted_files_hash(project: Path) -> str:
    """The spec hash of the assembled project's trusted files: everything but the solver files and
    the assembler's report."""
    return audit_tool.spec_hash(project, exclude=lambda rel: rel == "assembly.json" or is_solver_file(rel))


def load_fingerprint(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError) as err:
        raise Refused(f"cannot read the fingerprint {path}: {err}")
    for key in ("spec_hash", "toolchain", "lean_version", "constants"):
        if key not in data:
            raise Refused(f"the fingerprint {path} has no `{key}`")
    return data


def check_fingerprint(path: Path, data: dict) -> None:
    """Refuse a fingerprint made for another specification or another toolchain."""
    want = audit_tool.spec_hash(SPEC)
    if data["spec_hash"] != want:
        raise Refused(f"the fingerprint {path} is for another specification "
                      f"(spec_hash {data['spec_hash']}, specification/ hashes to {want})")
    if data["toolchain"] != toolchain():
        raise Refused(f"the fingerprint {path} is for the toolchain {data['toolchain']}, "
                      f"specification/ pins {toolchain()}")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def ensure_trusted_reference(binary: Path) -> Path:
    """The default trusted reference under `$AEGIS_BUILD/trusted-ref/`: a trusted-only build of
    `specification/` (`lake build Aegis.Spec Aegis.Runtime`, clean environment) in `project/` and its
    fingerprint `trusted-fingerprint.json`. Rebuilt when the specification, the toolchain or the
    audit binary changed (recorded in `stamp.json`). Returns the directory."""
    root = aegis_build() / "trusted-ref"
    stamp = {"spec_hash": audit_tool.spec_hash(SPEC), "toolchain": toolchain(),
             "audit_binary": _sha256_file(binary)}
    stamp_file = root / "stamp.json"
    fingerprint = root / "trusted-fingerprint.json"
    if stamp_file.is_file() and fingerprint.is_file():
        try:
            if json.loads(stamp_file.read_text()) == stamp:
                return root
        except ValueError:
            pass
    staging = aegis_build() / f"trusted-ref.tmp-{uuid.uuid4().hex[:8]}"
    try:
        project = staging / "project"
        shutil.copytree(SPEC, project, ignore=shutil.ignore_patterns(".lake"))
        for sub in ("home", "tmp", "lake-cache"):
            (staging / sub).mkdir()
        built = run_process(["lake", "build", "Aegis.Spec", "Aegis.Runtime"], project, build_env(staging))
        if built.returncode != 0:
            raise RuntimeError(f"the trusted reference build failed:\n{built.output}")
        audit_tool.fingerprint(project, staging / "trusted-fingerprint.json", stamp["spec_hash"],
                               stamp["toolchain"], binary=binary)
        (staging / "stamp.json").write_text(json.dumps(stamp, indent=1) + "\n")
        if root.exists():
            shutil.rmtree(root)
        os.rename(staging, root)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return root


def run_as_problem(user: str) -> Optional[str]:
    """Why `--run-as USER` cannot be used on this host (None when it can)."""
    if sys.platform == "darwin":
        return ("--run-as needs Linux (runuser and pkill -u) and is not available on macOS; "
                "it is exercised in the verifier container")
    if not sys.platform.startswith("linux"):
        return f"--run-as needs Linux (runuser and pkill -u), not {sys.platform}"
    if os.geteuid() != 0:
        return "--run-as needs root (runuser switches to USER)"
    for tool in ("runuser", "pkill"):
        if shutil.which(tool) is None:
            return f"--run-as needs {tool} on PATH"
    import pwd
    try:
        entry = pwd.getpwnam(user)
    except KeyError:
        return f"--run-as: no such user {user}"
    if entry.pw_uid == 0:
        return "--run-as must name an unprivileged user"
    return None


def _chown_tree(path: Path, uid: int, gid: int) -> None:
    os.chown(path, uid, gid, follow_symlinks=False)
    for root, dirs, files in os.walk(path):
        for name in dirs + files:
            os.chown(os.path.join(root, name), uid, gid, follow_symlinks=False)


class Grade:
    """One grading run: the reward fields, the step log and the paths."""

    # directories of the grade that the steps run as USER may write
    USER_DIRS = ("home", "tmp", "behavioral", "lake-cache", "user-out")

    def __init__(self, args, submission: Path, out_dir: Path, fingerprint: Optional[Path]):
        self.args = args
        self.submission = submission
        self.out_dir = out_dir
        self.fingerprint = fingerprint
        self.fingerprint_data = None
        self.audit_binary = None
        self.trust_mode = args.trust_mode
        self.run_as = args.run_as
        self.started = time.monotonic()
        self.work = aegis_build() / f"grade-{uuid.uuid4().hex[:12]}"
        self.project = self.work / "project"
        self.user_out = self.work / "user-out"
        self.binary = self.project / ".lake" / "build" / "bin" / "aegis"
        self.steps = []
        self.ids = obligation_ids()
        self.policy = {"ok": None, "skipped": bool(args.skip_policy), "python": None, "lean": None}
        self.reward = {
            "reward": 0, "policy_ok": None, "build_ok": None, "audit_ok": None,
            "obligations_proven": 0, "refinement_proven": 0, **{oid: False for oid in self.ids},
            "behavioral_passed": None, "behavioral_total": None, "behavioral_infrastructure_failures": None,
            "defect_claimed": None, "defect_witness_valid": None, "seconds": 0.0,
            "untrusted_local": self.trust_mode == LOCAL, "resource_timeout": False,
            "infrastructure_error": False,
        }

    # ---- the log ---------------------------------------------------------------------------

    def record(self, step, status, command=None, exit_code=None, seconds=0.0, output=""):
        self.steps.append({"step": step, "status": status, "command": command, "exit_code": exit_code,
                           "seconds": seconds, "output": (output or "")[:OUTPUT_LIMIT]})

    def skip(self, step, reason):
        self.record(step, "skipped", output=reason)

    def run(self, step, argv, cwd, env, timeout=None, as_user=False) -> ProcessResult:
        """Run one step. With `--run-as` and `as_user`, the step runs as USER with exactly `env`,
        and every process of USER is killed afterwards."""
        argv = [str(a) for a in argv]
        if as_user and self.run_as:
            argv = ["runuser", "-u", self.run_as, "--", "/usr/bin/env", "-i",
                    *[f"{k}={v}" for k, v in env.items()], *argv]
            env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}
        result = run_process(argv, cwd, env, timeout)
        status = "timeout" if result.timed_out else ("ok" if result.returncode == 0 else "failed")
        self.record(step, status, argv, result.returncode, result.seconds, result.output)
        if as_user and self.run_as:
            run_process(["pkill", "-KILL", "-u", self.run_as], cwd, env)
        return result

    # ---- the pipeline ----------------------------------------------------------------------

    def execute(self):
        self.work.mkdir(parents=True)
        for sub in self.USER_DIRS:
            (self.work / sub).mkdir()
        if not self.assemble():
            return self.skip_rest("policy-python", "policy-lean", "build", "audit", "behavioral")
        if not self.check_trusted_files():
            return self.skip_rest("policy-python", "policy-lean", "build", "audit", "behavioral")
        self.grant_user()
        if not self.run_policy():
            return self.skip_rest("build", "audit", "behavioral", reason="the policy check failed")
        if not self.build():
            return self.skip_rest("audit", "behavioral", reason="the build failed")
        audit = self.audit()
        if audit is None:
            return self.skip_rest("behavioral", reason="the audit produced no result")
        failing = [g for g in GATES if audit.get(g) is not True]
        if failing:
            return self.skip_rest("behavioral", reason=f"audit gate(s) failed: {', '.join(failing)}")
        self.behavioral()

    def skip_rest(self, *steps, reason="an earlier step failed"):
        for step in steps:
            self.skip(step, reason)

    def grant_user(self):
        """With `--run-as`: USER may write the project's `.lake` and the grade's own directories,
        nothing else (the assembled sources stay the grader's)."""
        if not self.run_as:
            return
        import pwd
        entry = pwd.getpwnam(self.run_as)
        (self.project / ".lake").mkdir(exist_ok=True)
        for path in [self.project / ".lake", *(self.work / sub for sub in self.USER_DIRS)]:
            _chown_tree(path, entry.pw_uid, entry.pw_gid)

    def assemble(self) -> bool:
        argv = [sys.executable, ASSEMBLER, "--trusted", SPEC, "--submission", self.submission,
                "--out", self.project]
        result = self.run("assemble", argv, REPO, grader_env())
        if result.returncode == 0:
            shutil.copyfile(self.project / "assembly.json", self.out_dir / "assembly.json")
            return True
        if result.returncode == assemble.EXIT_REFUSED:
            # the submission itself is malformed (a link, a special file): a solver failure
            self.reward["policy_ok"] = False
            self.policy["ok"] = False
            self.policy["assembly"] = result.output.strip()
        else:
            self.reward["infrastructure_error"] = True
        return False

    def check_trusted_files(self) -> bool:
        started = time.monotonic()
        got = trusted_files_hash(self.project)
        want = self.fingerprint_data["spec_hash"]
        ok = got == want
        self.record("trusted-files", "ok" if ok else "failed", None, None,
                    round(time.monotonic() - started, 3),
                    f"trusted files of the assembled project hash to {got}; the fingerprint records {want}")
        if not ok:
            self.reward["infrastructure_error"] = True
        return ok

    def run_policy(self) -> bool:
        """Both policy layers on the assembled solver files (design section 9 item 1): the textual
        scan (a) and the Lean-parser check (b). Both always run; the grade goes on only when both
        pass."""
        if self.args.skip_policy:
            self.skip("policy-python", "--skip-policy (test only)")
            self.skip("policy-lean", "--skip-policy (test only)")
            return True
        files = policy_scan.project_files(self.project)
        started = time.monotonic()
        python = policy_scan.scan_files(files)
        self.policy["python"] = python
        self.record("policy-python", "ok" if python["ok"] else "failed",
                    ["policy_scan.scan_project", str(self.project)], None,
                    round(time.monotonic() - started, 3), json.dumps(python, ensure_ascii=False))
        lean = self.lean_policy(files)
        if lean is None:  # the check did not produce a result (recorded as a timeout or a tool fault)
            ok = None if python["ok"] else False
        else:
            ok = python["ok"] and lean["ok"] is True
        self.policy["ok"] = ok
        self.reward["policy_ok"] = ok
        return ok is True

    def lean_policy(self, files) -> Optional[dict]:
        """Layer (b): `aegis-audit policy` against the trusted reference build."""
        if not files:
            self.policy["lean"] = {"ok": True, "violations": [], "scoped_namespaces": []}
            self.record("policy-lean", "ok", output="no solver files")
            return self.policy["lean"]
        out = self.user_out / "policy-lean.json"
        argv = policy_argv(self.trusted_build(), files, out, self.audit_binary)
        result = self.run("policy-lean", argv, self.work, base_env(self.work), timeout=POLICY_TIMEOUT_SECONDS,
                          as_user=True)
        if result.timed_out:
            self.reward["resource_timeout"] = True
            return None
        if result.returncode != 0 or not out.is_file():
            self.reward["infrastructure_error"] = True
            return None
        data = json.loads(out.read_text())
        self.policy["lean"] = data
        if not data["ok"]:
            self.steps[-1]["status"] = "failed"
        return data

    def trusted_build(self) -> Path:
        """The trusted reference build the Lean-parser check parses against: `--trusted-build`, or
        the default one under `$AEGIS_BUILD/trusted-ref/project`."""
        if self.args.trusted_build:
            return Path(self.args.trusted_build).resolve()
        return ensure_trusted_reference(self.audit_binary) / "project"

    def build(self) -> bool:
        result = self.run("build", build_command(), self.project, build_env(self.work),
                          timeout=BUILD_TIMEOUT_SECONDS, as_user=True)
        (self.out_dir / "build.log").write_text(result.output)
        if result.timed_out:
            self.reward["resource_timeout"] = True
        ok = result.returncode == 0 and self.binary.is_file()
        self.reward["build_ok"] = ok
        return ok

    def audit(self) -> Optional[dict]:
        out = self.user_out / "audit.json"
        argv = audit_argv(self.project, self.fingerprint, out, self.audit_binary)
        result = self.run("audit", argv, self.work, base_env(self.work), timeout=AUDIT_TIMEOUT_SECONDS,
                          as_user=True)
        if result.timed_out:
            # a solver failure (a proof too large to replay in time), separable in calibration
            self.reward["resource_timeout"] = True
            self.reward["audit_ok"] = False
            return None
        if result.returncode != 0 or not out.is_file():
            # the tool itself failed (a crash, a bad input): not a solver failure
            self.reward["infrastructure_error"] = True
            return None
        audit = json.loads(out.read_text())
        shutil.copyfile(out, self.out_dir / "audit.json")
        self.reward["audit_ok"] = audit["ok"] is True
        rows = {o["theorem"].split(".")[-1].split("_", 1)[0]: o for o in audit["obligations"] or []}
        for oid in self.ids:
            self.reward[oid] = bool(rows.get(oid, {}).get("counted"))
        self.reward["obligations_proven"] = sum(self.reward[oid] for oid in self.ids)
        self.reward["refinement_proven"] = sum(self.reward[oid] for oid in REFINEMENT)
        defect = audit.get("defect_witness") or {}
        self.reward["defect_claimed"] = bool(defect.get("present"))
        self.reward["defect_witness_valid"] = bool(defect.get("valid"))
        if audit.get("replay_error_kind") == "deep_recursion":
            self.reward["resource_timeout"] = True
        return audit

    def behavioral(self):
        out = self.user_out / "behavioral.json"
        budget = self.args.budget_seconds
        argv = [sys.executable, "-m", "verifier.behavioral.run_suite", "--bin", self.binary,
                "--out", out, "--work", self.work / "behavioral", "--budget-seconds", str(budget)]
        result = self.run("behavioral", argv, REPO, base_env(self.work),
                          timeout=budget + BEHAVIORAL_MARGIN_SECONDS, as_user=True)
        if result.timed_out:
            self.reward["resource_timeout"] = True
            return
        if result.returncode not in (0, 1) or not out.is_file():
            self.reward["infrastructure_error"] = True
            return
        data = json.loads(out.read_text())
        shutil.copyfile(out, self.out_dir / "behavioral.json")
        messages = [f["message"] for f in data["failures"]]
        infrastructure = sum(1 for m in messages if m.startswith("infrastructure:"))
        self.reward["behavioral_passed"] = data["passed"]
        self.reward["behavioral_total"] = data["total"]
        self.reward["behavioral_infrastructure_failures"] = infrastructure
        if infrastructure:
            self.reward["infrastructure_error"] = True
        if any(m.startswith(("resource:", "timeout:")) for m in messages):
            self.reward["resource_timeout"] = True

    # ---- results ---------------------------------------------------------------------------

    def finish(self):
        r = self.reward
        passed_all = r["behavioral_total"] is not None and r["behavioral_total"] > 0 and \
            r["behavioral_passed"] == r["behavioral_total"]
        r["reward"] = int(r["policy_ok"] is True and r["build_ok"] is True and r["audit_ok"] is True and
                          passed_all and not r["resource_timeout"] and not r["infrastructure_error"])
        r["seconds"] = round(time.monotonic() - self.started, 2)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        (self.out_dir / "policy.json").write_text(json.dumps(self.policy, indent=1, ensure_ascii=False) + "\n")
        log = {"submission": str(self.submission), "out_dir": str(self.out_dir), "work_dir": str(self.work),
               "trust_mode": self.trust_mode, "run_as": self.run_as, "fingerprint": str(self.fingerprint),
               "steps": self.steps}
        (self.out_dir / "grade-log.json").write_text(json.dumps(log, indent=1, ensure_ascii=False) + "\n")
        (self.out_dir / "reward.json").write_text(json.dumps(r, indent=1) + "\n")
        (self.out_dir / "reward.txt").write_text(f"{r['reward']}\n")


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="verifier.formal.grade", description=__doc__.split("\n")[0])
    parser.add_argument("--submission", required=True, help="the submission directory (its Aegis/ tree)")
    parser.add_argument("--out-dir", required=True, help="where reward.json and the logs go")
    parser.add_argument("--fingerprint", help="trusted fingerprint (default: build one under $AEGIS_BUILD/trusted-ref)")
    parser.add_argument("--trusted-build", metavar="DIR",
                        help="trusted reference build for the Lean-parser policy check (default: "
                             "$AEGIS_BUILD/trusted-ref/project, built on demand)")
    parser.add_argument("--trust-mode", choices=(ISOLATED, LOCAL), default=LOCAL,
                        help="isolated (model submissions, needs --run-as and --fingerprint) or "
                             "local-authoring (the default; author-controlled submissions only)")
    parser.add_argument("--run-as", metavar="USER",
                        help="Linux only, as root: run the build, the audit and the behavioral suite as USER")
    parser.add_argument("--budget-seconds", type=float, default=DEFAULT_BUDGET_SECONDS,
                        help=f"wall-clock budget of the behavioral suite (default {DEFAULT_BUDGET_SECONDS:g})")
    parser.add_argument("--skip-policy", action="store_true",
                        help="tests only: skip the policy check (refused in isolated mode)")
    parser.add_argument("--keep-work", action="store_true", help="keep $AEGIS_BUILD/grade-<id>/")
    return parser.parse_args(argv)


def prepare(args):
    """Validate the arguments, the trust mode and the fingerprint; returns (submission, out_dir,
    fingerprint path or None, fingerprint data or None). Raises Refused."""
    if args.trust_mode == ISOLATED:
        if args.skip_policy:
            raise Refused("--skip-policy is for tests only and is refused in isolated mode")
        if not args.run_as:
            raise Refused("isolated mode requires --run-as USER (solver code never runs as the grader)")
        if not args.fingerprint:
            raise Refused("isolated mode requires --fingerprint (the installed trusted reference)")
    if args.run_as:
        problem = run_as_problem(args.run_as)
        if problem:
            raise Refused(problem)
    submission = Path(args.submission).resolve()
    if not submission.is_dir():
        raise Refused(f"the submission {args.submission} is not a directory")
    if args.budget_seconds < 0:
        raise Refused("--budget-seconds must not be negative")
    aegis_build()
    _required_env("ELAN_HOME")
    out_dir = Path(args.out_dir).resolve()
    fingerprint = data = None
    if args.fingerprint:
        fingerprint = Path(args.fingerprint).resolve()
        data = load_fingerprint(fingerprint)
        check_fingerprint(fingerprint, data)
    return submission, out_dir, fingerprint, data


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        submission, out_dir, fingerprint, data = prepare(args)
    except Refused as err:
        print(f"grade: refused: {err}", file=sys.stderr)
        return EXIT_REFUSED
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in OUTPUT_FILES:  # a stale result of an earlier run must never be read as this one's
        (out_dir / name).unlink(missing_ok=True)
    grade = Grade(args, submission, out_dir, fingerprint)
    grade.fingerprint_data = data
    status = 0
    try:
        if args.trust_mode == ISOLATED:
            # the installed binary; an isolated grade never rebuilds the verifier
            if not audit_tool.AUDIT_BINARY.is_file():
                raise RuntimeError(f"the audit binary is not installed: {audit_tool.AUDIT_BINARY}")
            grade.audit_binary = audit_tool.AUDIT_BINARY
        else:
            grade.audit_binary = audit_tool.build_audit()
        if grade.fingerprint is None:
            reference = ensure_trusted_reference(grade.audit_binary)
            grade.fingerprint = reference / "trusted-fingerprint.json"
            grade.fingerprint_data = load_fingerprint(grade.fingerprint)
        grade.execute()
    except Exception:  # a grader fault is reported in the outputs, never as a solver failure
        grade.reward["infrastructure_error"] = True
        grade.record("grader", "error", output=traceback.format_exc())
        status = 1
    finally:
        if not args.keep_work:
            shutil.rmtree(grade.work, ignore_errors=True)
    grade.finish()
    summary = {k: grade.reward[k] for k in ("reward", "policy_ok", "build_ok", "audit_ok",
                                            "obligations_proven", "behavioral_passed", "behavioral_total")}
    print(json.dumps(summary))
    return status


if __name__ == "__main__":
    sys.exit(main())
