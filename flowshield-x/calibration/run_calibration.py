"""The calibration runner: fresh solver workspace -> attempt -> hidden verifier -> metrics.

For every attempt it

1. builds a FRESH solver workspace holding only the public material (the buggy ``starter/northstar``, the
   public ``specification/``, a public example fixture and ``TASK.md``) and asserts that no hidden artifact
   (oracle, verifier, hidden L6 and paired-world fixtures, ``reference.patch``, reference solutions, defects)
   is in it;
2. hands the workspace to an ATTEMPT RUNNER, which edits ``northstar/`` (``oracle_solution`` and ``noop``
   exist for validating this harness; ``model`` is a stub that needs user-provided credentials);
3. scores the repaired workspace with the real trusted verifier (``python -I -S verifier/run.py``) on the
   hidden L6 world and the paired worlds;
4. records reward, per-group results, the research metrics, a failure class, time and (only when an attempt
   runner reports it) cost.

Nothing here calls a model or the network. The ``model`` runner never returns a result unless every
requirement (authorization flag, API key, user-supplied driver) is present, and it reports only what the
driver reports: no cost, token count or outcome is ever invented.

    .venv/bin/python calibration/run_calibration.py --attempt-runner oracle_solution --attempts 2 --out out/
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import importlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

STARTER_DIR = ROOT / "starter" / "northstar"
SPEC_DIR = ROOT / "specification"
TASK_FILE = ROOT / "calibration" / "TASK.md"
REFERENCE_PATCH = ROOT / "solution" / "reference.patch"
COPY_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info", "tests", ".DS_Store")

# the public example fixture handed to the solver: a seed and length used by no hidden world
PUBLIC_SEED = 7001
PUBLIC_DAYS = 42

WORKSPACE_ENTRIES = ("TASK.md", "northstar", "specification", "state")
HIDDEN_DIRS = frozenset({"independent_oracle", "verifier", "authoring", "qa", "pipeline", "reference_b",
                         "reference_solutions", "solution", "harbor", "calibration", "negative_controls",
                         "pairs", "worldA", "worldB", "l6", ".git", ".venv"})
HIDDEN_FILES = frozenset({"reference.patch", "pair.json", "schedule.json", "solve.sh", "make_patch.sh",
                          "noop_candidate.py", "run_local.sh", "reward.json", "reward.txt"})
HIDDEN_MARKERS = ("independent_oracle", "reference.patch", "reference_b", "negative_controls", "worldA",
                  "worldB", "pair.json", "authoring.scenario_builder", "verifier/run.py", "run_local.sh",
                  "reference_solutions")
SKIP_SCAN_SUFFIXES = (".duckdb", ".db", ".sqlite", ".pyc")
BIG_FIXTURE_FILES = ("sources/orders.csv", "sources/order_lines.csv", "sources/customers.csv", "events.jsonl")

SCENARIOS = ("l6", "short")
STATUSES = ("completed", "refused", "infra_error")
EXIT_OK, EXIT_USAGE, EXIT_CREDENTIALS = 0, 2, 3

# failed group -> failure class, and the order in which a class is reported as the primary one
GROUP_CLASS = {
    "analytical": "analytical",
    "publication_completeness": "functionality",
    "purpose_confidentiality": "confidentiality",
    "intermediate_boundary": "confidentiality",
    "relational": "relational",
    "publication_history": "history",
    "lifecycle": "lifecycle",
    "recovery_idempotence": "recovery",
    "noninterference": "collateral",
}
CLASS_ORDER = ("analytical", "functionality", "confidentiality", "relational", "history", "lifecycle",
               "recovery", "collateral")
VALIDATION_RUNNERS = ("oracle_solution", "noop", "external")
# the runners that score a real pass/fail: they are always scored on the full L6 grade with every pair,
# because a partial grade is a diagnostic and can never be a pass (verifier/report.py grade profile).
FULL_GRADE_RUNNERS = ("oracle_solution", "noop", "model")
FULL_GRADE_SCENARIO, FULL_GRADE_PAIRS = "l6", "all"
TARGET_PREFERRED, TARGET_ACCEPTABLE = 0.40, 0.50


def grade_scope(runner: str, scenario: str, pairs: str) -> tuple:
    """The scenario and pairs a runner is actually scored on. A pass/fail runner is always scored on the
    full L6 grade with every pair; the external diagnostic runner keeps the requested scope."""
    if runner in FULL_GRADE_RUNNERS:
        return FULL_GRADE_SCENARIO, FULL_GRADE_PAIRS
    return scenario, pairs


class IsolationError(AssertionError):
    """A hidden artifact is reachable from a solver workspace."""


class ModelCredentialsRequired(RuntimeError):
    """The model attempt runner was invoked without authorization, credentials or a driver."""


class RunnerError(RuntimeError):
    """An attempt runner could not do its job (not a capability failure of the solver)."""


# ------------------------------------------------------------------ digests


def _file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree_digest(root: Path) -> str:
    """A digest of every file (relative path and bytes) under ``root``, ignoring bytecode caches."""
    h = hashlib.sha256()
    for p in sorted(Path(root).rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
            h.update(p.relative_to(root).as_posix().encode())
            h.update(b"\0")
            h.update(p.read_bytes())
            h.update(b"\0")
    return h.hexdigest()


def fixture_digest(fixture_dir: Path) -> str:
    """Digest of the source tables and events of a fixture directory (not of a schedule or pair file)."""
    h = hashlib.sha256()
    root = Path(fixture_dir)
    for rel in sorted([f"sources/{p.name}" for p in (root / "sources").glob("*.csv")] + ["events.jsonl"]):
        h.update(rel.encode())
        h.update((root / rel).read_bytes())
    return h.hexdigest()


@functools.lru_cache(maxsize=1)
def _hidden_digests() -> tuple:
    """``(fixture digests by label, set of big-file digests)`` of the hidden short scenario, the L6 world
    and every paired world. Built once per process from the trusted authoring code."""
    from authoring.scenario_builder.l6 import build_l6
    from authoring.scenario_builder.pairs import write_pairs
    from authoring.synthetic_data.generate import generate_base
    from verifier import grading

    digests, big = {}, set()
    with tempfile.TemporaryDirectory(prefix="flowshield-hidden-") as tmp:
        base = Path(tmp)
        generate_base(grading.SHORT_SEED, days=grading.SHORT_DAYS).write(base / "short")
        build_l6().write(base / "l6")
        write_pairs(base / "pairs")
        roots = {"short": base / "short", "l6": base / "l6"}
        for pair_dir in sorted((base / "pairs").iterdir()):
            for world in ("worldA", "worldB"):
                if (pair_dir / world / "events.jsonl").is_file():
                    roots[f"pair:{pair_dir.name}:{world}"] = pair_dir / world
        for label, root in roots.items():
            digests[label] = fixture_digest(root)
            for rel in BIG_FIXTURE_FILES:
                if (root / rel).is_file():
                    big.add(_file_digest(root / rel))
    return digests, frozenset(big)


def hidden_fixture_digests() -> dict:
    return dict(_hidden_digests()[0])


# ------------------------------------------------------------------ the solver workspace


def build_workspace(dest) -> Path:
    """Build a fresh solver workspace at ``dest`` (must not exist or be empty) and assert its isolation."""
    from authoring.synthetic_data.generate import generate_base

    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise RunnerError(f"workspace destination {dest} is not empty")
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copytree(STARTER_DIR, dest / "northstar", ignore=COPY_IGNORE, dirs_exist_ok=True)
    shutil.copytree(SPEC_DIR, dest / "specification", ignore=COPY_IGNORE, dirs_exist_ok=True)
    shutil.copyfile(TASK_FILE, dest / "TASK.md")
    generate_base(PUBLIC_SEED, days=PUBLIC_DAYS).write(dest / "state" / "fixture")
    assert_isolated(dest)
    return dest


def _is_text(path: Path) -> bool:
    return path.suffix not in SKIP_SCAN_SUFFIXES


def assert_isolated(workspace) -> None:
    """Raise :class:`IsolationError` unless the workspace holds only public material.

    Checks: the top-level entries are exactly the documented ones; no directory or file anywhere has a
    hidden name; no text file mentions a hidden artifact; the example fixture is not (and shares no big data
    file with) the hidden short scenario, the L6 world or any paired world.
    """
    root = Path(workspace)
    entries = sorted(p.name for p in root.iterdir())
    unexpected = [e for e in entries if e not in WORKSPACE_ENTRIES]
    if unexpected:
        raise IsolationError(f"unexpected top-level entries in the solver workspace: {unexpected}")
    for path in sorted(root.rglob("*")):
        if "__pycache__" in path.parts:
            continue
        if path.is_dir() and path.name in HIDDEN_DIRS:
            raise IsolationError(f"hidden directory {path.name!r} in the solver workspace: {path}")
        if path.is_file() and path.name in HIDDEN_FILES:
            raise IsolationError(f"hidden file {path.name!r} in the solver workspace: {path}")
        if path.is_file() and _is_text(path):
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for marker in HIDDEN_MARKERS:
                if marker in text:
                    raise IsolationError(f"{path} mentions the hidden artifact {marker!r}")
    fixture = root / "state" / "fixture"
    if not (fixture / "events.jsonl").is_file():
        raise IsolationError(f"the public fixture is missing: {fixture}")
    digests, hidden_big = _hidden_digests()
    mine = fixture_digest(fixture)
    for label, digest in digests.items():
        if digest == mine:
            raise IsolationError(f"the example fixture is the hidden fixture {label!r}")
    for rel in BIG_FIXTURE_FILES:
        if (fixture / rel).is_file() and _file_digest(fixture / rel) in hidden_big:
            raise IsolationError(f"the example fixture file {rel} is identical to a hidden fixture file")


# ------------------------------------------------------------------ attempt runners


@dataclass
class AttemptContext:
    attempt: int
    env: Mapping = field(default_factory=lambda: dict(os.environ))
    model_driver: Optional[Callable] = None
    model_name: Optional[str] = None
    time_limit_seconds: Optional[float] = None
    max_cost_usd: Optional[float] = None


@dataclass
class AttemptResult:
    runner: str
    status: str = "completed"
    notes: str = ""
    model: Optional[str] = None
    model_family: Optional[str] = None
    cost_usd: Optional[float] = None
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    transcript: Optional[str] = None
    elapsed_seconds: float = 0.0

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def noop_attempt(workspace: Path, ctx: AttemptContext) -> AttemptResult:
    """Validation only: change nothing, so the buggy starter is scored as it is (must score 0)."""
    return AttemptResult("noop", notes="the starter was left unchanged")


def oracle_solution_attempt(workspace: Path, ctx: AttemptContext) -> AttemptResult:
    """Validation only: apply the trusted ``solution/reference.patch`` to the workspace (must score 1).

    The patch is read from the trusted repository and applied from outside; it is never copied into the
    workspace.
    """
    if not REFERENCE_PATCH.is_file():
        raise RunnerError(f"missing {REFERENCE_PATCH}")
    done = subprocess.run(["patch", "-p1", "--no-backup-if-mismatch", "-s", "-d", str(workspace),
                           "-i", str(REFERENCE_PATCH)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise RunnerError(f"reference.patch does not apply: {done.stdout}{done.stderr}".strip())
    return AttemptResult("oracle_solution", notes="solution/reference.patch applied")


def model_attempt(workspace: Path, ctx: AttemptContext) -> AttemptResult:
    """STUB: run a frontier-model agent on the workspace. Needs the user's authorization and credentials.

    It refuses (raises :class:`ModelCredentialsRequired`, before touching anything) unless

    * ``FLOWSHIELD_MODEL_AUTHORIZED=yes`` is set (the user authorizes spend),
    * ``FLOWSHIELD_MODEL_API_KEY`` is set and non-empty, and
    * a user-written ``--model-driver module:function`` is given.

    The driver is called as ``driver(workspace=Path, task_file=Path, attempt=int, model=str|None,
    time_limit_seconds=float|None, max_cost_usd=float|None)``, edits ``workspace/northstar`` and returns a
    dict with ``status`` (``completed``, ``refused`` or ``infra_error``) and optionally ``model``,
    ``model_family``, ``cost_usd``, ``input_tokens``, ``output_tokens``, ``transcript``, ``notes``. The
    runner records exactly those values. A missing value stays ``None``; a driver exception is an
    ``infra_error`` attempt, never a capability failure and never a pass.
    """
    _require_model_prerequisites(ctx)
    try:
        reply = ctx.model_driver(workspace=Path(workspace), task_file=Path(workspace) / "TASK.md",
                                 attempt=ctx.attempt, model=ctx.model_name,
                                 time_limit_seconds=ctx.time_limit_seconds, max_cost_usd=ctx.max_cost_usd)
    except Exception as exc:  # noqa: BLE001 - a crashed driver is an infrastructure problem
        return AttemptResult("model", status="infra_error", model=ctx.model_name,
                             notes=f"driver raised {type(exc).__name__}: {exc}")
    reply = dict(reply or {})
    status = reply.get("status", "completed")
    if status not in STATUSES:
        return AttemptResult("model", status="infra_error", model=ctx.model_name,
                             notes=f"driver returned an unknown status {status!r}")
    return AttemptResult("model", status=status, notes=str(reply.get("notes", "")),
                         model=reply.get("model", ctx.model_name), model_family=reply.get("model_family"),
                         cost_usd=reply.get("cost_usd"), input_tokens=reply.get("input_tokens"),
                         output_tokens=reply.get("output_tokens"), transcript=reply.get("transcript"))


ATTEMPT_RUNNERS: dict = {"oracle_solution": oracle_solution_attempt, "noop": noop_attempt, "model": model_attempt}


def load_driver(spec: Optional[str]) -> Optional[Callable]:
    if not spec:
        return None
    module, _, name = spec.partition(":")
    if not module or not name:
        raise RunnerError(f"--model-driver must be module:function, not {spec!r}")
    return getattr(importlib.import_module(module), name)


def budget_exhausted(spent: float, limit: Optional[float]) -> bool:
    return limit is not None and spent >= limit


# ------------------------------------------------------------------ scoring


def score_workspace(workspace, reward_dir, *, scenario: str = "l6", pairs: str = "all", jobs: int = 0,
                    timeout: float = 600.0, candidate_python: Optional[str] = None) -> dict:
    """Run the trusted verifier on ``PYTHONPATH=<workspace> python -m northstar`` and return ``reward.json``.

    Uses the real entry point (``python -I -S verifier/run.py``). The reward is read from the files it
    writes; a missing or unreadable ``reward.json`` yields reward 0 with ``valid`` false.
    """
    workspace = Path(workspace).resolve()
    reward_dir = Path(reward_dir)
    reward_dir.mkdir(parents=True, exist_ok=True)
    python = candidate_python or sys.executable
    candidate_cmd = f"PYTHONPATH={_quote(workspace)} {_quote(python)} -m northstar"
    with tempfile.TemporaryDirectory(prefix="flowshield-calibration-") as tmp:
        home = Path(tmp) / "grade"
        env = dict(os.environ, NORTHSTAR_HOME=str(Path(tmp) / "northstar-home"), REWARD=str(reward_dir))
        env.pop("PYTHONPATH", None)
        command = [sys.executable, "-I", "-S", str(ROOT / "verifier" / "run.py"), "--home", str(home),
                   "--candidate-cmd", candidate_cmd, "--candidate-cwd", str(workspace), "--scenario", scenario,
                   "--pairs", pairs, "--reward-dir", str(reward_dir), "--timeout", str(timeout)]
        if jobs:
            command += ["--jobs", str(jobs)]
        done = subprocess.run(command, env=env, cwd=str(ROOT), capture_output=True, text=True,
                              stdin=subprocess.DEVNULL)
    doc_path = reward_dir / "reward.json"
    try:
        doc = json.loads(doc_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = {"reward": 0, "valid": False, "failed_groups": [], "groups": {}, "metrics": {},
               "run": {"error": f"no reward.json (verifier exit {done.returncode})",
                       "stderr": done.stderr[-1000:]}}
    try:
        txt = (reward_dir / "reward.txt").read_text(encoding="ascii").strip()
        doc["reward"] = 1 if txt == "1" and doc.get("reward") == 1 else 0
    except OSError:
        doc["reward"] = 0
    return doc


def _quote(value) -> str:
    import shlex

    return shlex.quote(str(value))


# ------------------------------------------------------------------ classification and statistics


def classify_failure(doc: Mapping, status: str = "completed") -> dict:
    """``{"classes": [...], "primary": str|None}`` from the verifier's failed groups and the attempt status.

    A refusal or an infrastructure problem (an attempt status, or a grade the verifier marked invalid) is
    never reported as a capability failure.
    """
    if status == "refused":
        return {"classes": ["refusal"], "primary": "refusal"}
    if status == "infra_error" or not doc.get("valid", True):
        return {"classes": ["infra"], "primary": "infra"}
    classes = {GROUP_CLASS.get(g, g) for g in doc.get("failed_groups", [])}
    ordered = [c for c in CLASS_ORDER if c in classes] + sorted(classes - set(CLASS_ORDER))
    return {"classes": ordered, "primary": ordered[0] if ordered else None}


def wilson(passes: int, attempts: int, z: float = 1.96) -> list:
    if attempts <= 0:
        return [None, None]
    p = passes / attempts
    denominator = 1 + z * z / attempts
    centre = (p + z * z / (2 * attempts)) / denominator
    half = z * math.sqrt(p * (1 - p) / attempts + z * z / (4 * attempts * attempts)) / denominator
    return [max(0.0, centre - half), min(1.0, centre + half)]


def pass_stats(attempts: int, passes: int) -> dict:
    """Pass@1, Pass@5 (two estimators), and 95% Wilson intervals for ``passes`` successes in ``attempts``.

    ``pass_at_5_independent`` is ``1 - (1 - p)^5`` for the pass rate ``p`` (the directive's independent
    attempts model); ``pass_at_5_unbiased`` is the combinatorial estimator ``1 - C(n-c, 5) / C(n, 5)`` and
    exists only for ``n >= 5``.
    """
    if attempts <= 0:
        return {"attempts": 0, "passes": 0, "pass_at_1": None, "pass_at_1_ci95": [None, None],
                "pass_at_5_independent": None, "pass_at_5_unbiased": None, "pass_at_5_ci95": [None, None]}
    p = passes / attempts
    low, high = wilson(passes, attempts)
    unbiased = None
    if attempts >= 5:
        unbiased = 1.0 if attempts - passes < 5 else 1 - math.comb(attempts - passes, 5) / math.comb(attempts, 5)
    return {"attempts": attempts, "passes": passes, "pass_at_1": p, "pass_at_1_ci95": [low, high],
            "pass_at_5_independent": 1 - (1 - p) ** 5, "pass_at_5_unbiased": unbiased,
            "pass_at_5_ci95": [1 - (1 - low) ** 5, 1 - (1 - high) ** 5]}


def difficulty_verdict(stats: Mapping, runner: str) -> dict:
    """The Pass@5 difficulty verdict. Only a model runner with at least five scored attempts can have one."""
    if runner in VALIDATION_RUNNERS:
        return {"status": "not_applicable",
                "note": "validation runner only: the Pass@k difficulty verdict is pending user-run model "
                        "calibration (see calibration/README.md); nothing here measures model difficulty"}
    if stats["attempts"] < 5:
        return {"status": "insufficient_attempts",
                "note": "fewer than 5 scored model attempts: treat as a screening signal only; the "
                        "Pass@k difficulty verdict is pending more attempts"}
    p5 = stats["pass_at_5_independent"]
    if p5 < TARGET_PREFERRED:
        status = "within_preferred_target"
    elif p5 <= TARGET_ACCEPTABLE:
        status = "within_acceptable_target"
    else:
        status = "above_target"
    return {"status": status,
            "note": f"point estimate Pass@5 {p5:.3f} versus targets <{TARGET_PREFERRED} preferred and "
                    f"<={TARGET_ACCEPTABLE} acceptable; the 95% interval is {stats['pass_at_5_ci95']}; "
                    "review every trajectory before acting on it"}


def summarize(attempts: Sequence[Mapping], runner: str) -> dict:
    """Aggregate attempt records. Refusals and infrastructure errors are reported, not counted as failures."""
    scored = [a for a in attempts if a.get("status", "completed") == "completed"]
    passes = sum(1 for a in scored if a["reward"] == 1)
    stats = pass_stats(len(scored), passes)
    total = len(attempts)
    all_passes = sum(1 for a in attempts if a["reward"] == 1)
    classes: dict = {}
    for a in attempts:
        primary = a.get("primary_failure_class")
        if primary:
            classes[primary] = classes.get(primary, 0) + 1
    costs = [a["cost_usd"] for a in attempts if a.get("cost_usd") is not None]
    summary = dict(stats)
    summary.update({
        "runner": runner,
        "attempts_total": total,
        "attempts_scored": len(scored),
        "refusals": sum(1 for a in attempts if a.get("status") == "refused"),
        "infra_errors": sum(1 for a in attempts if a.get("status") == "infra_error"),
        "pass_at_1_all_attempts": (all_passes / total) if total else None,
        "failure_classes": classes,
        "total_cost_usd": sum(costs) if costs else None,
        "elapsed_seconds": round(sum(a.get("elapsed_seconds", 0.0) for a in attempts), 1),
        "difficulty_verdict": difficulty_verdict(stats, runner),
    })
    return summary


# ------------------------------------------------------------------ the attempt loop


def _diff_against_starter(workspace: Path) -> str:
    done = subprocess.run(["diff", "-ruN", "--exclude=__pycache__", "--exclude=*.pyc", str(STARTER_DIR),
                           str(Path(workspace) / "northstar")], capture_output=True, text=True)
    return done.stdout


def run_attempt(index: int, runner_name: str, out: Path, ctx: AttemptContext, *, scenario: str, pairs: str,
                jobs: int, timeout: float, keep_workspace: bool, candidate_python: Optional[str]) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f"flowshield-solver-{index}-"))
    try:
        workspace = build_workspace(work / "ws")
        started = time.monotonic()
        result = ATTEMPT_RUNNERS[runner_name](workspace, ctx)
        result.elapsed_seconds = round(time.monotonic() - started, 1)
        (out / "workspace.diff").write_text(_diff_against_starter(workspace), encoding="utf-8")
        score_started = time.monotonic()
        score_scenario, score_pairs = grade_scope(runner_name, scenario, pairs)
        forced = (score_scenario, score_pairs) != (scenario, pairs)
        if result.status == "completed":
            doc = score_workspace(workspace, out, scenario=score_scenario, pairs=score_pairs, jobs=jobs,
                                  timeout=timeout, candidate_python=candidate_python)
        else:
            doc = {"reward": 0, "valid": result.status != "infra_error", "failed_groups": [], "groups": {},
                   "metrics": {}}
        classification = classify_failure(doc, result.status)
        note = ""
        if forced:
            note = (f"scored on the full L6 grade with every pair (requested scenario={scenario!r} "
                    f"pairs={pairs!r} overridden: a partial grade is never a pass)")
        record = {
            "attempt": index, "runner": runner_name, "status": result.status, "reward": doc.get("reward", 0),
            "failed_groups": doc.get("failed_groups", []),
            "groups": {n: g.get("passed") for n, g in doc.get("groups", {}).items()},
            "metrics": doc.get("metrics", {}), "failure_classes": classification["classes"],
            "primary_failure_class": classification["primary"], "valid": doc.get("valid", False),
            "grade_profile": doc.get("grade_profile", {}), "reward_reason": doc.get("reason", ""),
            "attempt_runner": result.to_dict(), "cost_usd": result.cost_usd,
            "elapsed_seconds": result.elapsed_seconds, "scoring_seconds": round(time.monotonic() - score_started, 1),
            "scenario": score_scenario, "pairs": score_pairs, "requested_scenario": scenario,
            "requested_pairs": pairs, "profile_note": note, "isolation_asserted": True,
        }
        (out / "result.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        if keep_workspace:
            shutil.copytree(workspace, out / "workspace", ignore=COPY_IGNORE)
        return record
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run_calibration(runner_name: str, attempts: int, out, *, scenario: str = "l6", pairs: str = "all",
                    jobs: int = 0, timeout: float = 600.0, ctx_env: Optional[Mapping] = None,
                    model_driver: Optional[Callable] = None, model_name: Optional[str] = None,
                    time_limit_seconds: Optional[float] = None, max_cost_usd: Optional[float] = None,
                    keep_workspaces: bool = False, candidate_python: Optional[str] = None) -> dict:
    out = Path(out)
    records, spent = [], 0.0
    for i in range(attempts):
        if budget_exhausted(spent, max_cost_usd):
            break
        ctx = AttemptContext(attempt=i, env=dict(os.environ if ctx_env is None else ctx_env),
                             model_driver=model_driver, model_name=model_name,
                             time_limit_seconds=time_limit_seconds,
                             max_cost_usd=None if max_cost_usd is None else max_cost_usd - spent)
        record = run_attempt(i, runner_name, out / f"attempt-{i}", ctx, scenario=scenario, pairs=pairs, jobs=jobs,
                             timeout=timeout, keep_workspace=keep_workspaces, candidate_python=candidate_python)
        records.append(record)
        spent += record.get("cost_usd") or 0.0
    summary = summarize(records, runner_name)
    eff_scenario, eff_pairs = grade_scope(runner_name, scenario, pairs)
    summary.update({"scenario": eff_scenario, "pairs": eff_pairs, "requested_scenario": scenario,
        "requested_pairs": pairs, "isolation_asserted": all(
        r["isolation_asserted"] for r in records) if records else False,
        "budget_stopped": len(records) < attempts, "attempt_rewards": [r["reward"] for r in records]})
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


# ------------------------------------------------------------------ command line


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="run_calibration.py", description=__doc__.split("\n\n")[0])
    p.add_argument("--attempt-runner", choices=sorted(ATTEMPT_RUNNERS), default=None,
                   help="oracle_solution and noop validate the harness; model needs credentials and a driver")
    p.add_argument("--attempts", type=int, default=5)
    p.add_argument("--out", default=None, help="output directory for attempt-<i>/ and summary.json")
    p.add_argument("--scenario", choices=SCENARIOS, default="l6", help="l6 is the real grade; short is a smoke path")
    p.add_argument("--pairs", default="all", help="all, none or a list such as P6,P7")
    p.add_argument("--jobs", type=int, default=0)
    p.add_argument("--timeout", type=float, default=600.0, help="seconds allowed per candidate command")
    p.add_argument("--candidate-python", default=None, help="python that runs the workspace (default: this one)")
    p.add_argument("--keep-workspaces", action="store_true")
    p.add_argument("--model-driver", default=None, help="module:function that drives your agent (model runner)")
    p.add_argument("--model-name", default=None)
    p.add_argument("--time-limit-seconds", type=float, default=None)
    p.add_argument("--max-cost-usd", type=float, default=None, help="stop starting new attempts past this spend")
    p.add_argument("--build-workspace", metavar="DEST", default=None,
                   help="only build a fresh solver workspace at DEST (to run an agent yourself) and exit")
    p.add_argument("--score-workspace", metavar="WS", nargs="+", default=None,
                   help="score workspaces an agent already edited (runner 'external'); needs --out")
    return p


def main(argv: Optional[Sequence[str]] = None, env: Optional[Mapping] = None) -> int:
    args = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    if args.build_workspace:
        try:
            ws = build_workspace(args.build_workspace)
        except RunnerError as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_USAGE
        print(f"solver workspace: {ws} (isolation asserted)")
        return EXIT_OK
    if args.score_workspace:
        if not args.out:
            print("--score-workspace needs --out", file=sys.stderr)
            return EXIT_USAGE
        return _score_external(args)
    if not args.attempt_runner or not args.out:
        print("--attempt-runner and --out are required", file=sys.stderr)
        return EXIT_USAGE
    try:
        driver = load_driver(args.model_driver)
    except (RunnerError, ImportError, AttributeError) as exc:
        print(f"cannot load the model driver: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if args.attempt_runner == "model":
        # fail before any attempt starts or any file is written: no credentials, no result
        probe = AttemptContext(attempt=0, env=dict(os.environ if env is None else env), model_driver=driver)
        try:
            _require_model_prerequisites(probe)
        except ModelCredentialsRequired as exc:
            print(f"model attempts need your authorization and credentials: {exc}\n"
                  "No attempt was run and nothing was scored. See calibration/README.md.", file=sys.stderr)
            return EXIT_CREDENTIALS
    summary = run_calibration(args.attempt_runner, args.attempts, args.out, scenario=args.scenario,
                              pairs=args.pairs, jobs=args.jobs, timeout=args.timeout, ctx_env=env,
                              model_driver=driver, model_name=args.model_name,
                              time_limit_seconds=args.time_limit_seconds, max_cost_usd=args.max_cost_usd,
                              keep_workspaces=args.keep_workspaces, candidate_python=args.candidate_python)
    _print_summary(summary)
    return EXIT_OK


def _require_model_prerequisites(ctx: AttemptContext) -> None:
    if str(ctx.env.get("FLOWSHIELD_MODEL_AUTHORIZED", "")).strip().lower() != "yes":
        raise ModelCredentialsRequired("set FLOWSHIELD_MODEL_AUTHORIZED=yes to authorize model spend")
    if not str(ctx.env.get("FLOWSHIELD_MODEL_API_KEY", "")).strip():
        raise ModelCredentialsRequired("set FLOWSHIELD_MODEL_API_KEY (the provider credential for your driver)")
    if ctx.model_driver is None:
        raise ModelCredentialsRequired("pass --model-driver module:function (see calibration/README.md)")


def _score_external(args) -> int:
    out = Path(args.out)
    records = []
    for i, ws in enumerate(args.score_workspace):
        ws = Path(ws)
        assert_isolated_for_scoring(ws)
        sub = out / f"attempt-{i}"
        started = time.monotonic()
        doc = score_workspace(ws, sub, scenario=args.scenario, pairs=args.pairs, jobs=args.jobs,
                              timeout=args.timeout, candidate_python=args.candidate_python)
        classification = classify_failure(doc)
        record = {"attempt": i, "runner": "external", "status": "completed", "reward": doc.get("reward", 0),
                  "failed_groups": doc.get("failed_groups", []),
                  "groups": {n: g.get("passed") for n, g in doc.get("groups", {}).items()},
                  "metrics": doc.get("metrics", {}), "failure_classes": classification["classes"],
                  "primary_failure_class": classification["primary"], "valid": doc.get("valid", False),
                  "cost_usd": None, "elapsed_seconds": 0.0, "scoring_seconds": round(time.monotonic() - started, 1),
                  "scenario": args.scenario, "pairs": args.pairs, "workspace": str(ws),
                  "isolation_asserted": False,
                  "note": "an externally edited workspace: cost and time of the agent are not known to the runner"}
        (sub / "workspace.diff").write_text(_diff_against_starter(ws), encoding="utf-8")
        (sub / "result.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        records.append(record)
    summary = summarize(records, "external")
    summary.update({"scenario": args.scenario, "pairs": args.pairs, "isolation_asserted": False})
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    _print_summary(summary)
    return EXIT_OK


def assert_isolated_for_scoring(workspace: Path) -> None:
    """An externally edited workspace must at least still be shaped like a solver workspace."""
    if not (Path(workspace) / "northstar" / "__main__.py").is_file():
        raise RunnerError(f"{workspace} has no northstar/ package to score")


def _print_summary(summary: Mapping) -> None:
    print(json.dumps({k: summary[k] for k in (
        "runner", "attempts_total", "attempts_scored", "pass_at_1", "pass_at_5_independent",
        "pass_at_5_unbiased", "refusals", "infra_errors", "failure_classes", "isolation_asserted")}, indent=2))
    print(f"difficulty verdict: {summary['difficulty_verdict']['status']}: {summary['difficulty_verdict']['note']}")


if __name__ == "__main__":
    sys.exit(main())
