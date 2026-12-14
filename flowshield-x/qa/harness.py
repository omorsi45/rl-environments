"""The negative-control defect harness.

A DEFECT is a minimal, single-rule change to the correct reference pipeline (``pipeline/northstar``)
that must (a) still pass ``pipeline validate`` (it is a semantic, privacy or lifecycle bug, not
malformed data) and (b) make the verifier score reward 0 while failing the group its rule belongs to.

A defect lives in ``qa/negative_controls/<id>/``:

* ``meta.json``: ``{"id", "rule", "expected_failing_group", "kind": "patch" | "overlay", "description"}``
  plus the optional ``"scenario"`` (``short`` by default, or ``l6``) and ``"pairs"`` (list of pair ids to
  also run; none by default) the defect needs in order to be observable;
* ``patch.diff``: a unified diff against ``pipeline/`` (paths ``a/northstar/<file>``), or
* ``overlay/``: a tree of replacement files laid over a copy of ``pipeline/``.

``pipeline/`` itself is never modified: a defect is applied to a temporary copy and the candidate command
points at that copy. Nothing here touches the network.
"""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
PIPELINE_DIR = ROOT / "pipeline"
DEFECTS_DIR = ROOT / "qa" / "negative_controls"
VENV_PYTHON = ROOT / ".venv" / "bin" / "python"
DEFAULT_SCENARIO = "short"
COPY_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info", "tests")
KINDS = ("patch", "overlay")


class HarnessError(RuntimeError):
    """A defect cannot be found, parsed or applied."""


@dataclass(frozen=True)
class DefectMeta:
    id: str
    rule: str
    expected_failing_group: str
    kind: str
    description: str
    scenario: str = DEFAULT_SCENARIO
    pairs: tuple = ()

    @classmethod
    def load(cls, directory: Path) -> "DefectMeta":
        path = Path(directory) / "meta.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise HarnessError(f"cannot read {path}: {exc}") from exc
        missing = [k for k in ("id", "rule", "expected_failing_group", "kind", "description") if k not in data]
        if missing:
            raise HarnessError(f"{path}: missing keys {missing}")
        if data["kind"] not in KINDS:
            raise HarnessError(f"{path}: kind must be one of {KINDS}, not {data['kind']!r}")
        return cls(data["id"], data["rule"], data["expected_failing_group"], data["kind"], data["description"],
                   data.get("scenario", DEFAULT_SCENARIO), tuple(data.get("pairs", ())))


def defect_dir(defect_id: str, defects_dir: Optional[Path] = None) -> Path:
    directory = Path(defects_dir or DEFECTS_DIR) / defect_id
    if not (directory / "meta.json").is_file():
        raise HarnessError(f"unknown defect {defect_id!r}: no {directory / 'meta.json'}")
    return directory


def list_defects(defects_dir: Optional[Path] = None) -> list:
    root = Path(defects_dir or DEFECTS_DIR)
    return sorted(p.name for p in root.iterdir() if (p / "meta.json").is_file()) if root.is_dir() else []


def meta_of(defect_id: str, defects_dir: Optional[Path] = None) -> DefectMeta:
    return DefectMeta.load(defect_dir(defect_id, defects_dir))


# ------------------------------------------------------------------ applying a defect


def candidate_command(dest: Path) -> str:
    """The grader's candidate command for a pipeline copy: ``PYTHONPATH=<dest> <venv python> -m northstar``."""
    return f"PYTHONPATH={shlex.quote(str(dest))} {shlex.quote(str(VENV_PYTHON))} -m northstar"


def _apply_patch(patch: Path, dest: Path) -> None:
    done = subprocess.run(["patch", "-p1", "--no-backup-if-mismatch", "-s", "-d", str(dest), "-i", str(patch)],
                          capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise HarnessError(f"{patch} does not apply to a copy of pipeline/: {done.stdout}{done.stderr}".strip())


def _apply_overlay(overlay: Path, dest: Path) -> None:
    if not overlay.is_dir():
        raise HarnessError(f"missing overlay directory {overlay}")
    for source in sorted(p for p in overlay.rglob("*") if p.is_file()):
        target = dest / source.relative_to(overlay)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def apply_defect(defect_id: str, dest_dir, defects_dir: Optional[Path] = None,
                 pipeline_dir: Optional[Path] = None) -> str:
    """Copy ``pipeline/`` to ``dest_dir``, apply the defect there and return the candidate command.

    ``dest_dir`` must not exist or must be empty; ``pipeline/`` is only ever read.
    """
    directory = defect_dir(defect_id, defects_dir)
    meta = DefectMeta.load(directory)
    dest = Path(dest_dir)
    if dest.exists() and any(dest.iterdir()):
        raise HarnessError(f"destination {dest} is not empty")
    shutil.copytree(pipeline_dir or PIPELINE_DIR, dest, ignore=COPY_IGNORE, dirs_exist_ok=True)
    if meta.kind == "patch":
        patch = directory / "patch.diff"
        if not patch.is_file():
            raise HarnessError(f"missing {patch}")
        _apply_patch(patch, dest)
    else:
        _apply_overlay(directory / "overlay", dest)
    return candidate_command(dest)


# ------------------------------------------------------------------ scoring a defect


class DefectScore(NamedTuple):
    reward: int
    failing_groups: list
    findings: list  # every Finding of the failing groups, in group order


@dataclass
class ScoredDefect:
    """Everything one scored run produced (``score_defect`` returns only its first three fields)."""

    score: DefectScore
    results: list = field(default_factory=list)
    run: dict = field(default_factory=dict)
    validate: Optional[dict] = None  # the parsed ``pipeline validate`` document, when asked for
    validate_exit: Optional[int] = None


def _run_grade(command: str, work: Path, scenario: str, pairs: Sequence, jobs: int, want_validate: bool):
    from verifier import grading, report
    from verifier.driver import Candidate

    candidate = Candidate.parse(command, cwd=ROOT)
    pair_ids = tuple(pairs) if pairs else ()
    outcome = grading.grade(grading.GradeConfig(home=work, candidate=candidate, scenario=scenario,
                                                pairs=pair_ids, jobs=jobs))
    results = outcome.results
    reward = report.reward_of(results)
    if "error" in outcome.run:
        reward = 0
    failing = [r.name for r in results if not r.passed]
    findings = [f for r in results if not r.passed for f in r.findings]
    scored = ScoredDefect(DefectScore(reward, failing, findings), results, outcome.run)
    if want_validate:
        home = work / "run_main" / "home"
        done = candidate.run("validate", ["pipeline", "validate"], home)
        scored.validate_exit = done.exit_code
        try:
            scored.validate = json.loads(done.stdout)
        except ValueError:
            scored.validate = {"passed": False, "checks": [], "raw": done.stdout[-400:] + done.stderr[-400:]}
    return scored


def score_defect_full(defect_id: str, *, scenario: Optional[str] = None, pairs: Optional[Sequence] = None,
                      jobs: int = 4, validate: bool = False, defects_dir: Optional[Path] = None,
                      keep: Optional[Path] = None) -> ScoredDefect:
    """Apply ``defect_id`` to a temporary copy of ``pipeline/``, run the verifier on it and return the
    full outcome. ``scenario``/``pairs`` default to what the defect's ``meta.json`` asks for. The
    temporary directory is removed afterwards (copied to ``keep`` first when given)."""
    meta = meta_of(defect_id, defects_dir)
    scenario = scenario or meta.scenario
    pairs = meta.pairs if pairs is None else tuple(pairs)
    temp = Path(tempfile.mkdtemp(prefix=f"flowshield-defect-{defect_id}-"))
    try:
        command = apply_defect(defect_id, temp / "pipeline", defects_dir)
        return _run_grade(command, temp / "grade", scenario, pairs, jobs, validate)
    finally:
        if keep is not None:
            shutil.copytree(temp, keep, dirs_exist_ok=True, ignore=COPY_IGNORE)
        shutil.rmtree(temp, ignore_errors=True)


def score_defect(defect_id: str, **kwargs) -> DefectScore:
    """``(reward, failing_groups, findings)`` of the verifier on the defective pipeline."""
    return score_defect_full(defect_id, **kwargs).score


# ------------------------------------------------------------------ authoring helper


def diff_trees(base: Path, changed: Path) -> str:
    """A unified diff of every ``*.py`` that differs between two ``pipeline/`` trees, with ``a/``/``b/``
    path prefixes (what ``patch -p1`` expects). Deterministic; used to create ``patch.diff`` files."""
    import difflib

    chunks = []
    for path in sorted(p for p in Path(changed).rglob("*.py") if "__pycache__" not in p.parts):
        rel = path.relative_to(changed)
        old = (Path(base) / rel).read_text(encoding="utf-8").splitlines(keepends=True) \
            if (Path(base) / rel).is_file() else []
        new = path.read_text(encoding="utf-8").splitlines(keepends=True)
        if old != new:
            chunks.extend(difflib.unified_diff(old, new, f"a/{rel.as_posix()}", f"b/{rel.as_posix()}"))
    return "".join(chunks)
