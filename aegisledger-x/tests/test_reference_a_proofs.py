"""Engine A's proofs, checked independently of the build that produced them.

This is an authoring check, not the grader: it type-checks up to definitional equality inside
an environment that includes the solution's own modules. The grader (P4) audits `Expr`
equality and replays the kernel on a reference trusted environment.

The reference solution `reference_solutions/journal_oriented` (with the common overlay) is
built with warnings as errors into its own build directory. A generated `Check.lean` then
restates every obligation of `specification/obligations.json` as an `example` of the exact
trusted Prop applied to `Aegis.Impl.engine`, and prints the axioms of each theorem. The test
asserts that Lean accepts the file, that there are exactly 17 axiom reports and that each lists
only the three standard classical axioms (so no `sorryAx`, no `native_decide` axiom, no
postulate). Negative controls feed the same harness a wrong Prop and a missing theorem.
"""

import json
import os
import re
import subprocess
import uuid

import pytest

from authoring.testsupport import scratch
from conftest import aegis_build, repo_root

ALLOWED_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}
REPORT = re.compile(
    r"'([^']+)' (?:does not depend on any axioms|depends on axioms: \[([^\]]*)\])", re.DOTALL
)


def load_entries():
    return json.loads((repo_root() / "specification" / "obligations.json").read_text())


def check_source(entries):
    lines = ["import Aegis", ""]
    for entry in entries:
        lines.append(f"example : {entry['prop']} Aegis.Impl.engine := @{entry['theorem']}")
        lines.append(f"#print axioms {entry['theorem']}")
    return "\n".join(lines) + "\n"


def parse_reports(output):
    """Map theorem name to its list of axioms, from the `#print axioms` output."""
    reports = {}
    for match in REPORT.finditer(output):
        axioms = match.group(2)
        reports[match.group(1)] = (
            [a.strip() for a in axioms.split(",") if a.strip()] if axioms is not None else []
        )
    return reports


def violations(reports, entries):
    """Reasons the reports do not establish the obligations; empty when they do."""
    problems = []
    if len(reports) != len(entries):
        problems.append(f"expected {len(entries)} axiom reports, found {len(reports)}")
    for entry in entries:
        axioms = reports.get(entry["theorem"])
        if axioms is None:
            problems.append(f"no axiom report for {entry['theorem']}")
        elif not set(axioms) <= ALLOWED_AXIOMS:
            problems.append(f"{entry['theorem']} depends on {sorted(set(axioms) - ALLOWED_AXIOMS)}")
    return problems


def run_check(assembled, entries):
    """Write Check.lean into the assembled project and run it; return (exit code, output)."""
    (assembled / "Check.lean").write_text(check_source(entries))
    result = subprocess.run(
        ["lake", "env", "lean", "Check.lean"],
        cwd=assembled,
        capture_output=True,
        text=True,
        timeout=600,
    )
    return result.returncode, result.stdout + result.stderr


def build_engine_a(prefix, *overlays):
    """Build engine A plus `overlays` with `--wfail` into a unique build directory.

    Returns (build directory, completed process).
    """
    root = repo_root()
    name = f"{prefix}-" + uuid.uuid4().hex[:8]
    env = {k: v for k, v in os.environ.items() if k != "AEGIS_KEEP_LAKE"}
    env.update(AEGIS_BUILD_NAME=name, AEGIS_WFAIL="1")
    result = subprocess.run(
        [
            "sh",
            str(root / "scripts" / "build_solution.sh"),
            str(root / "reference_solutions" / "journal_oriented"),
            *[str(root / "reference_solutions" / o) for o in overlays],
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    return aegis_build() / name, result


def assert_built(result):
    assert result.returncode == 0, (
        f"engine A build failed (exit {result.returncode}):\n{result.stdout[-4000:]}\n{result.stderr[-4000:]}"
    )


@pytest.fixture(scope="module")
def assembled():
    """Engine A, built with the common overlay and `--wfail` into a unique build directory
    (removed at the end of the module unless AEGIS_KEEP_SCRATCH=1)."""
    with scratch.Scope("assembled") as owner:
        path, result = build_engine_a("ref-a-proofs", "common")
        owner.add(path)
        assert_built(result)
        yield path


def test_parser_flags_a_forbidden_axiom():
    entries = [{"theorem": "T", "prop": "P"}]
    ok = parse_reports("'T' depends on axioms: [propext, Classical.choice]")
    assert violations(ok, entries) == []
    bad = parse_reports("'T' depends on axioms: [propext, sorryAx]")
    assert violations(bad, entries) == ["T depends on ['sorryAx']"]
    assert violations(parse_reports("'T' does not depend on any axioms"), entries) == []
    assert violations({}, entries) != []


@pytest.mark.slow
def test_engine_a_builds_with_the_sanity_checks_overlay():
    # catches: the `#guard` sanity checks of engine A going stale or unbuildable once they left the
    # graded tree (they live in reference_solutions/journal_oriented_checks, authoring only)
    path, result = build_engine_a("ref-a-checks", "common", "journal_oriented_checks")
    try:
        assert_built(result)
        sanity = path / "Aegis" / "Proofs" / "Sanity.lean"
        assert sanity.is_file() and "#guard" in sanity.read_text()
        assert "import Aegis.Proofs.Sanity" in (path / "Aegis" / "Proofs.lean").read_text()
    finally:
        scratch.discard(path)


@pytest.mark.slow
def test_engine_a_proves_all_obligations(assembled):
    entries = load_entries()
    assert len(entries) == 17
    code, output = run_check(assembled, entries)
    assert code == 0, output
    reports = parse_reports(output)
    assert violations(reports, entries) == [], output


@pytest.mark.slow
def test_harness_rejects_a_theorem_paired_with_the_wrong_prop(assembled):
    entries = load_entries()
    wrong = [dict(e) for e in entries]
    wrong[0]["prop"] = entries[1]["prop"]  # o01_fresh_boot stated as Progress
    code, output = run_check(assembled, wrong)
    assert code != 0, output
    assert "mismatch" in output.lower(), output


@pytest.mark.slow
def test_harness_rejects_a_nonexistent_theorem(assembled):
    entries = load_entries()
    missing = [dict(e) for e in entries]
    missing[0]["theorem"] = "Aegis.Proofs.o00_not_there"
    code, output = run_check(assembled, missing)
    assert code != 0, output
    assert "unknown" in output.lower() and "o00_not_there" in output, output
