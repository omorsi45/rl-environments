"""Trust modes, the clean build environment, the fingerprint checks and the timeouts of the grader
(design section 2 and section 8 items 9, 10 and 12).

Most tests run the grader in-process (`grade.main`) on the toy engine with `--skip-policy` and a
stand-in fingerprint (right spec hash and toolchain, no constants), and replace the build or the
audit command, so no Lean runs; they are fast. The cache test grades engine A twice for real and is
slow.
"""

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from authoring.testsupport import scratch
from verifier.formal import audit_tool, grade
from verifier.formal.tests import fixtures
from verifier.formal.tests.conftest import REPO, aegis_build, clean_env

SPEC = REPO / "specification"
BUILD_ENV_KEYS = {"PATH", "HOME", "TMPDIR", "ELAN_HOME", "LANG", "LAKE_ARTIFACT_CACHE", "LAKE_CACHE_DIR",
                  "LAKE_NO_CACHE"}


def out_dir(name):
    return scratch.own(aegis_build() / "fixtures" / f"grade-{name}-{uuid.uuid4().hex[:8]}")


def stand_in_fingerprint(**changes):
    """A fingerprint file the grader accepts (or, with `changes`, one it must refuse): the real
    spec hash and toolchain and no constants (the tests that use it never reach the audit)."""
    data = {"spec_hash": audit_tool.spec_hash(SPEC), "toolchain": (SPEC / "lean-toolchain").read_text().strip(),
            "lean_version": "stand-in", "trusted_modules": [], "trusted_imports": {}, "trusted_hooks": {},
            "constants": []}
    data.update(changes)
    path = scratch.own(aegis_build() / "fixtures" / f"fp-stand-in-{uuid.uuid4().hex[:8]}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return path


@pytest.fixture
def offline(monkeypatch):
    """No Lean for the in-process tests: the audit binary is not built (the tests replace or never
    reach the audit)."""
    monkeypatch.setattr(grade.audit_tool, "build_audit", lambda: Path("/nonexistent/aegis-audit"))


def run_grade(*args):
    """`grade.main` with the given arguments; returns (exit status, out dir)."""
    out = out_dir("modes")
    status = grade.main(["--out-dir", str(out), *map(str, args)])
    return status, out


def reward_of(out):
    return json.loads((out / "reward.json").read_text())


def steps_of(out):
    return {s["step"]: s for s in json.loads((out / "grade-log.json").read_text())["steps"]}


# ---- refusals --------------------------------------------------------------------------------

@pytest.mark.parametrize("change, reason", [
    ({"spec_hash": "0" * 64}, "another specification"),
    ({"toolchain": "leanprover/lean4:v4.0.0"}, "toolchain"),
])
def test_a_fingerprint_for_another_spec_or_toolchain_is_refused(change, reason, offline, capsys):
    # catches: grading against a trusted reference that is not the specification being graded (a
    # stale fingerprint after a spec change, or one made with another toolchain)
    status, out = run_grade("--submission", fixtures.TOY_ENGINE, "--fingerprint", stand_in_fingerprint(**change),
                            "--skip-policy")
    assert status == 2
    err = capsys.readouterr().err
    assert "refused" in err and reason in err
    assert not (out / "reward.json").exists()


def test_a_fingerprint_without_its_fields_is_refused(offline, capsys):
    path = stand_in_fingerprint()
    data = json.loads(path.read_text())
    del data["spec_hash"]
    path.write_text(json.dumps(data))
    status, _ = run_grade("--submission", fixtures.TOY_ENGINE, "--fingerprint", path)
    assert status == 2 and "spec_hash" in capsys.readouterr().err


@pytest.mark.parametrize("args, reason", [
    (["--fingerprint", "FP"], "--run-as"),
    (["--run-as", "nobody"], "--fingerprint"),
    (["--run-as", "nobody", "--fingerprint", "FP", "--skip-policy"], "--skip-policy"),
])
def test_isolated_mode_refuses_what_it_cannot_trust(args, reason, offline, capsys):
    # catches: an isolated grade (model submissions) without a separate user, without an explicit
    # trusted fingerprint, or with the test-only policy skip
    args = [str(stand_in_fingerprint()) if a == "FP" else a for a in args]
    status, out = run_grade("--submission", fixtures.TOY_ENGINE, "--trust-mode", "isolated", *args)
    assert status == 2
    err = capsys.readouterr().err
    assert "refused" in err and reason in err
    assert not (out / "reward.json").exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="the macOS refusal of --run-as")
def test_run_as_on_macos_is_a_clear_error(offline, capsys):
    # catches: a `--run-as` that silently runs the solver's code as the grader's own user
    status, out = run_grade("--submission", fixtures.TOY_ENGINE, "--fingerprint", stand_in_fingerprint(),
                            "--run-as", "nobody")
    assert status == 2
    err = capsys.readouterr().err
    assert "refused" in err and "--run-as" in err and "macOS" in err
    assert not (out / "reward.json").exists()


def test_the_trust_mode_is_recorded(offline, monkeypatch):
    # catches: a local-authoring result that does not say it is one (model submissions must be
    # graded in isolated mode; a local result must never be mistaken for one)
    monkeypatch.setattr(grade, "build_command", lambda: [sys.executable, "-c", "raise SystemExit(1)"])
    status, out = run_grade("--submission", fixtures.TOY_ENGINE, "--fingerprint", stand_in_fingerprint(),
                            "--skip-policy", "--trust-mode", "local-authoring")
    assert status == 0
    assert reward_of(out)["untrusted_local"] is True
    assert json.loads((out / "grade-log.json").read_text())["trust_mode"] == "local-authoring"


# ---- the clean build environment -------------------------------------------------------------

def test_the_build_runs_in_a_clean_environment(offline, monkeypatch):
    # catches: a grading build that inherits the grader's environment (the authoring keep-lake
    # switch, a search path, Lake cache settings) or that can read Lake's artifact cache
    monkeypatch.setenv("AEGIS_KEEP_LAKE", "1")
    monkeypatch.setenv("LEAN_PATH", "/elsewhere")
    monkeypatch.setenv("LAKE_ARTIFACT_CACHE", "true")
    monkeypatch.setenv("LAKE_CACHE_DIR", str(aegis_build() / "some-cache"))
    calls = []

    def recorder(argv, cwd, env, timeout=None):
        calls.append((list(map(str, argv)), Path(cwd), dict(env), timeout))
        if list(map(str, argv)) == grade.build_command():
            scratch.own(Path(cwd).parent)  # the kept work directory (--keep-work) of this grade
            return grade.ProcessResult(1, "stand-in build", False, 0.0)
        return real(argv, cwd, env, timeout)

    real = grade.run_process
    monkeypatch.setattr(grade, "run_process", recorder)
    status, out = run_grade("--submission", fixtures.TOY_ENGINE, "--fingerprint", stand_in_fingerprint(),
                            "--skip-policy", "--keep-work")
    assert status == 0
    builds = [c for c in calls if c[0] == ["lake", "build"]]
    assert len(builds) == 1
    _, cwd, env, timeout = builds[0]
    work = cwd.parent
    assert cwd.name == "project" and work.name.startswith("grade-")
    assert set(env) == BUILD_ENV_KEYS
    assert env["LAKE_ARTIFACT_CACHE"] == "false" and env["LAKE_NO_CACHE"] == "true"
    cache = Path(env["LAKE_CACHE_DIR"])
    assert cache.parent == work and cache.is_dir() and not any(cache.iterdir())
    assert Path(env["HOME"]).parent == work and Path(env["TMPDIR"]).parent == work
    assert env["PATH"].split(":")[0] == f"{os.environ['ELAN_HOME']}/bin"
    assert timeout == grade.BUILD_TIMEOUT_SECONDS == 1200
    assert reward_of(out)["build_ok"] is False
    # no assembler run gets the keep-lake switch either, and none passes --overlay or --keep-lake
    for argv, _, step_env, _ in calls:
        assert "AEGIS_KEEP_LAKE" not in step_env
        assert "--overlay" not in argv and "--keep-lake" not in argv


def test_trusted_files_changed_after_assembly_stop_the_grade(offline, monkeypatch):
    # catches: building an assembled tree whose trusted files are not the fingerprinted ones (an
    # assembler bug or a tampered copy): the grader hashes the copy before the build
    real = grade.run_process

    def tamper(argv, cwd, env, timeout=None):
        result = real(argv, cwd, env, timeout)
        if str(argv[1]).endswith("assemble.py"):
            codec = Path(argv[argv.index("--out") + 1]) / "Aegis" / "Runtime" / "Codec.lean"
            codec.write_text(codec.read_text() + "\n-- changed\n")
        return result

    monkeypatch.setattr(grade, "run_process", tamper)
    status, out = run_grade("--submission", fixtures.TOY_ENGINE, "--fingerprint", stand_in_fingerprint(),
                            "--skip-policy")
    assert status == 0
    reward = reward_of(out)
    assert reward["reward"] == 0 and reward["infrastructure_error"] is True and reward["build_ok"] is None
    steps = steps_of(out)
    assert steps["trusted-files"]["status"] == "failed" and steps["build"]["status"] == "skipped"


def test_a_submission_the_assembler_refuses_fails_the_policy(offline):
    # catches: a submission with a link (which the assembler refuses to follow) counted as an
    # infrastructure fault, or graded anyway; it is the solver's defect and nothing is built
    def add_link(project):
        (project / "Aegis" / "Impl").mkdir()
        (project / "Aegis" / "Impl" / "Link.lean").symlink_to(project / "Aegis" / "Impl.lean")

    submission = fixtures.submission_with(fixtures.TOY_ENGINE, "sub-symlink", add_link)
    status, out = run_grade("--submission", submission, "--fingerprint", stand_in_fingerprint())
    assert status == 0
    reward = reward_of(out)
    assert reward["reward"] == 0 and reward["policy_ok"] is False and reward["build_ok"] is None
    assert reward["infrastructure_error"] is False
    assert "symlink" in json.loads((out / "policy.json").read_text())["assembly"]
    steps = steps_of(out)
    assert steps["assemble"]["status"] == "failed"
    assert all(steps[s]["status"] == "skipped" for s in ("policy-python", "policy-lean", "build", "audit"))


# ---- timeouts --------------------------------------------------------------------------------

SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


def test_a_build_past_its_timeout_is_a_resource_timeout(offline, monkeypatch):
    # catches: a build that hangs the grader, and a timeout counted as an ordinary build failure
    # or an infrastructure error instead of a resource timeout
    monkeypatch.setattr(grade, "build_command", lambda: SLEEP)
    monkeypatch.setattr(grade, "BUILD_TIMEOUT_SECONDS", 1)
    started = time.monotonic()
    status, out = run_grade("--submission", fixtures.TOY_ENGINE, "--fingerprint", stand_in_fingerprint(),
                            "--skip-policy")
    assert status == 0 and time.monotonic() - started < 30
    reward = reward_of(out)
    assert reward["reward"] == 0 and reward["resource_timeout"] is True
    assert reward["build_ok"] is False and reward["infrastructure_error"] is False
    steps = steps_of(out)
    assert steps["build"]["status"] == "timeout" and steps["audit"]["status"] == "skipped"


def test_an_audit_past_its_timeout_is_a_resource_timeout(offline, monkeypatch):
    # catches: an audit (a replay of a huge proof) that hangs the grader, and its timeout counted as
    # a crash of the tool (infrastructure) instead of a resource timeout
    make_binary = [sys.executable, "-c",
                   "import pathlib; p = pathlib.Path('.lake/build/bin/aegis'); "
                   "p.parent.mkdir(parents=True, exist_ok=True); p.write_text('stand-in')"]
    monkeypatch.setattr(grade, "build_command", lambda: make_binary)
    monkeypatch.setattr(grade, "audit_argv", lambda *a, **k: SLEEP)
    monkeypatch.setattr(grade, "AUDIT_TIMEOUT_SECONDS", 1)
    started = time.monotonic()
    status, out = run_grade("--submission", fixtures.TOY_ENGINE, "--fingerprint", stand_in_fingerprint(),
                            "--skip-policy")
    assert status == 0 and time.monotonic() - started < 30
    reward = reward_of(out)
    assert reward["reward"] == 0 and reward["resource_timeout"] is True
    assert reward["build_ok"] is True and reward["audit_ok"] is False
    assert reward["infrastructure_error"] is False
    steps = steps_of(out)
    assert steps["audit"]["status"] == "timeout" and steps["behavioral"]["status"] == "skipped"
    assert grade.AUDIT_TIMEOUT_SECONDS == 1


def test_the_default_timeouts():
    assert grade.BUILD_TIMEOUT_SECONDS == 1200 and grade.AUDIT_TIMEOUT_SECONDS == 900


def test_the_default_behavioral_budget_is_2400_s_and_reaches_the_suite(offline, monkeypatch):
    # catches: a default behavioral budget too short for engine B's suite on a slower host (630 to
    # 697 s on the authoring host; ruling 2026-12-08: 2400 s), and a default that is changed in the
    # constant but not passed to `run_suite` (or whose backstop timeout is not budget + margin)
    make_binary = [sys.executable, "-c",
                   "import pathlib; p = pathlib.Path('.lake/build/bin/aegis'); "
                   "p.parent.mkdir(parents=True, exist_ok=True); p.write_text('stand-in')"]
    gates = {gate: True for gate in grade.GATES}
    audit_json = json.dumps({"ok": False, "obligations": [], "defect_witness": None, **gates})
    write_audit = "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text(sys.argv[2])"
    monkeypatch.setattr(grade, "build_command", lambda: make_binary)
    monkeypatch.setattr(grade, "audit_argv",
                        lambda project, fingerprint, out, binary: [sys.executable, "-c", write_audit, out, audit_json])
    suites = []
    real = grade.run_process

    def recorder(argv, cwd, env, timeout=None):
        argv = [str(a) for a in argv]
        if "verifier.behavioral.run_suite" in argv:
            suites.append((argv, timeout))
            return grade.ProcessResult(2, "stand-in suite", False, 0.0)
        return real(argv, cwd, env, timeout)

    monkeypatch.setattr(grade, "run_process", recorder)
    status, out = run_grade("--submission", fixtures.TOY_ENGINE, "--fingerprint", stand_in_fingerprint(),
                            "--skip-policy")
    assert status == 0
    assert steps_of(out)["audit"]["status"] == "ok"
    assert len(suites) == 1, steps_of(out)
    argv, timeout = suites[0]
    assert float(argv[argv.index("--budget-seconds") + 1]) == 2400
    assert timeout == 2400 + grade.BEHAVIORAL_MARGIN_SECONDS
    assert grade.DEFAULT_BUDGET_SECONDS == 2400


# ---- the cache test (real builds) ------------------------------------------------------------

@pytest.mark.slow
def test_a_second_grade_compiles_the_solver_modules_again(trusted_fingerprint):
    # catches: a grading build that restores solver modules from a cache (Lake's artifact cache)
    # instead of compiling them: the second grade of the same submission must build them again.
    # The behavioral budget is 0 (the suite stops at once); only the build matters here.
    submission = fixtures.engine_a_submission()
    logs = []
    for round_ in (1, 2):
        out = out_dir(f"cache-{round_}")
        command = [sys.executable, "-m", "verifier.formal.grade", "--submission", str(submission),
                   "--out-dir", str(out), "--fingerprint", str(trusted_fingerprint), "--budget-seconds", "0"]
        run = subprocess.run(command, cwd=REPO, capture_output=True, text=True, env=clean_env(), timeout=3600)
        assert run.returncode == 0, run.stdout + run.stderr
        reward = reward_of(out)
        assert reward["build_ok"] is True and reward["obligations_proven"] == 17
        assert reward["resource_timeout"] is True and reward["reward"] == 0  # the 0 s budget
        logs.append((out / "build.log").read_text())
    for log in logs:
        for module in ("Aegis.Impl", "Aegis.Impl.Journal.Engine", "Aegis.Proofs.Obligations", "Main"):
            assert f"Built {module} " in log, module
        assert "Replayed" not in log and "Fetched" not in log and "Restored" not in log
