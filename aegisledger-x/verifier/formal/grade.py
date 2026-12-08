"""The grader: one submission in, `reward.json` out (design sections 2, 5, 8 and 9).

    python -m verifier.formal.grade --submission DIR --out-dir DIR [--fingerprint PATH]
                                    [--budget-seconds N] [--skip-policy] [--keep-work]

Pipeline, in order (a failed step skips the steps that depend on it; every step is recorded):

1. `assemble`: `verifier/formal/assemble.py` copies the trusted `specification/` and the
   submission's `Aegis/Impl*` and `Aegis/Proofs*` files into a fresh directory
   `$AEGIS_BUILD/grade-<id>/project` (no overlays, no `--keep-lake`). A refused submission (a link,
   a special file) fails the policy.
2. `trusted-files`: the SHA-256 of the assembled copy's trusted files (everything but the solver
   files and `assembly.json`) must equal the fingerprint's `spec_hash`; else the grade stops with
   an infrastructure error.
3. `policy-python`: the textual policy scan of the assembled solver files. A violation stops the
   grade: nothing is built (`build_ok` null).
4. `build`: `lake build` in the assembled project with a clean environment (only `PATH`, `HOME`
   and `TMPDIR` in the grade directory, `ELAN_HOME`, `LANG`). The full output is `build.log`.
5. `audit`: `aegis-audit audit` (`audit.json`).
6. `behavioral`: `python -m verifier.behavioral.run_suite` on the built binary, only when the audit
   gates `modules_ok`, `trusted_equal`, `replay_ok`, `engine_ok`, `main_ok` and `dependency_ok`
   all hold (never run native code of a submission the audit rejected).

Outputs in `--out-dir`: `reward.json`, `reward.txt` (the reward and a newline), `grade-log.json`
(every step's command, exit code, duration and the first 4000 characters of its output),
`build.log`, `audit.json`, `behavioral.json`, `policy.json`, `assembly.json` (each when its step
ran). `reward.json` fields:

  reward                1 iff policy_ok, build_ok, audit_ok, every behavioral case passed, no
                        resource timeout and no infrastructure error; else 0
  policy_ok             the policy scan passed (null with --skip-policy)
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

GATES = ("modules_ok", "trusted_equal", "replay_ok", "engine_ok", "main_ok", "dependency_ok")
REFINEMENT = ("o03", "o04", "o05", "o06")
OUTPUT_FILES = ("reward.json", "reward.txt", "grade-log.json", "build.log", "audit.json",
                "behavioral.json", "policy.json", "assembly.json")
OUTPUT_LIMIT = 4000
DEFAULT_BUDGET_SECONDS = 900.0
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
    """The environment of the grading build (design section 2)."""
    return base_env(work)


def build_command() -> list:
    return ["lake", "build"]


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
        for sub in ("home", "tmp"):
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


class Grade:
    """One grading run: the reward fields, the step log and the paths."""

    def __init__(self, args, submission: Path, out_dir: Path, fingerprint: Optional[Path]):
        self.args = args
        self.submission = submission
        self.out_dir = out_dir
        self.fingerprint = fingerprint
        self.started = time.monotonic()
        self.work = aegis_build() / f"grade-{uuid.uuid4().hex[:12]}"
        self.project = self.work / "project"
        self.binary = self.project / ".lake" / "build" / "bin" / "aegis"
        self.steps = []
        self.ids = obligation_ids()
        self.policy = {"ok": None, "skipped": bool(args.skip_policy), "python": None}
        self.reward = {
            "reward": 0, "policy_ok": None, "build_ok": None, "audit_ok": None,
            "obligations_proven": 0, "refinement_proven": 0, **{oid: False for oid in self.ids},
            "behavioral_passed": None, "behavioral_total": None, "behavioral_infrastructure_failures": None,
            "defect_claimed": None, "defect_witness_valid": None, "seconds": 0.0,
            "untrusted_local": True, "resource_timeout": False, "infrastructure_error": False,
        }

    # ---- the log ---------------------------------------------------------------------------

    def record(self, step, status, command=None, exit_code=None, seconds=0.0, output=""):
        self.steps.append({"step": step, "status": status, "command": command, "exit_code": exit_code,
                           "seconds": seconds, "output": (output or "")[:OUTPUT_LIMIT]})

    def skip(self, step, reason):
        self.record(step, "skipped", output=reason)

    def run(self, step, argv, cwd, env, timeout=None) -> ProcessResult:
        result = run_process(argv, cwd, env, timeout)
        status = "timeout" if result.timed_out else ("ok" if result.returncode == 0 else "failed")
        self.record(step, status, [str(a) for a in argv], result.returncode, result.seconds, result.output)
        return result

    # ---- the pipeline ----------------------------------------------------------------------

    def execute(self):
        self.work.mkdir(parents=True)
        for sub in ("home", "tmp", "behavioral"):
            (self.work / sub).mkdir()
        if not self.assemble():
            return self.skip_rest("policy-python", "build", "audit", "behavioral")
        if not self.check_trusted_files():
            return self.skip_rest("policy-python", "build", "audit", "behavioral")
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
        if self.args.skip_policy:
            self.skip("policy-python", "--skip-policy (test only)")
            return True
        started = time.monotonic()
        result = policy_scan.scan_files(policy_scan.project_files(self.project))
        self.policy["python"] = result
        self.record("policy-python", "ok" if result["ok"] else "failed",
                    ["policy_scan.scan_project", str(self.project)], None,
                    round(time.monotonic() - started, 3), json.dumps(result, ensure_ascii=False))
        self.policy["ok"] = result["ok"]
        self.reward["policy_ok"] = result["ok"]
        return result["ok"]

    def build(self) -> bool:
        result = self.run("build", build_command(), self.project, build_env(self.work))
        (self.out_dir / "build.log").write_text(result.output)
        ok = result.returncode == 0 and self.binary.is_file()
        self.reward["build_ok"] = ok
        return ok

    def audit(self) -> Optional[dict]:
        out = self.work / "audit.json"
        argv = audit_tool.audit_command(self.project, self.fingerprint, OBLIGATIONS, out,
                                        binary=self.audit_binary)
        result = self.run("audit", argv, self.work, base_env(self.work))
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
        out = self.work / "behavioral.json"
        budget = self.args.budget_seconds
        argv = [sys.executable, "-m", "verifier.behavioral.run_suite", "--bin", self.binary,
                "--out", out, "--work", self.work / "behavioral", "--budget-seconds", str(budget)]
        result = self.run("behavioral", argv, REPO, base_env(self.work),
                          timeout=budget + BEHAVIORAL_MARGIN_SECONDS)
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
               "trust_mode": "local-authoring", "fingerprint": str(self.fingerprint),
               "steps": self.steps}
        (self.out_dir / "grade-log.json").write_text(json.dumps(log, indent=1, ensure_ascii=False) + "\n")
        (self.out_dir / "reward.json").write_text(json.dumps(r, indent=1) + "\n")
        (self.out_dir / "reward.txt").write_text(f"{r['reward']}\n")


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="verifier.formal.grade", description=__doc__.split("\n")[0])
    parser.add_argument("--submission", required=True, help="the submission directory (its Aegis/ tree)")
    parser.add_argument("--out-dir", required=True, help="where reward.json and the logs go")
    parser.add_argument("--fingerprint", help="trusted fingerprint (default: build one under $AEGIS_BUILD/trusted-ref)")
    parser.add_argument("--budget-seconds", type=float, default=DEFAULT_BUDGET_SECONDS,
                        help="wall-clock budget of the behavioral suite (default 900)")
    parser.add_argument("--skip-policy", action="store_true", help="tests only: skip the policy check")
    parser.add_argument("--keep-work", action="store_true", help="keep $AEGIS_BUILD/grade-<id>/")
    return parser.parse_args(argv)


def prepare(args):
    """Validate the arguments and the fingerprint; returns (submission, out_dir, fingerprint path
    or None, fingerprint data or None). Raises Refused."""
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
