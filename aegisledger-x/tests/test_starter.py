"""The starter of the task (`authoring/starter/`, design 06-P6 part P6a items 1, 2 and 5): engine A's
executable code with exactly six bugs, and a `Aegis/Proofs.lean` of 17 `sorry` theorems.

Fast tests only: the statement list against `specification/obligations.json`, the policy scan, and
that the starter's code is engine A's code with exactly the six single-bug mutations of
`qa/incorrect_controls/starter_*` applied (comments aside). The builds, the grade and the behavioral
runs are in `verifier/formal/tests/test_grade_starter.py` and
`verifier/behavioral/tests/test_starter_variants.py` (slow).
"""

import json
import re
from pathlib import Path

import pytest

from authoring.testsupport import mutants
from verifier.formal import policy_scan

REPO = Path(__file__).resolve().parents[1]
STARTER = REPO / "authoring" / "starter"
ENGINE_A = REPO / "reference_solutions" / "journal_oriented"
CONTROLS = REPO / "qa" / "incorrect_controls"
OBLIGATIONS = json.loads((REPO / "specification" / "obligations.json").read_text())

# The six starter bugs, one single-bug variant of engine A each, in the order of design 06-P6 P6a item 1.
STARTER_BUGS = (
    "starter_no_torn_tail",       # recovery returns none on any bad slot (no torn-tail tolerance)
    "starter_journal_first",      # compaction rewrites the journal before writing the new base
    "starter_drops_receipts",     # compaction drops the receipts of compacted transactions
    "starter_drops_pin_images",   # compaction drops images of pinned snapshots below the new horizon
    "starter_memory_pins",        # snapshot pins are kept only in memory
    "starter_keeps_stale",        # recovery leaves stale journal entries after an interrupted compaction
)
# engine A's helper that only the torn-tail tolerance uses; the starter does not have it
STRIP_BAD = ("def stripBad (d : List Slot) : List Slot :=\n"
             "  if d.getLast? = some .bad then d.dropLast else d\n")
IMPL_FILES = ("Aegis/Impl.lean", "Aegis/Impl/Journal/Base.lean", "Aegis/Impl/Journal/Engine.lean")


def strip_comments(text: str) -> str:
    """Lean source without `--` line comments and (nested) block comments, doc comments included.
    The engine files hold no string or char literals (checked), so no lexing beyond that is needed."""
    assert '"' not in text and "'" not in re.sub(r"[\w.]'", "", text), "unexpected literal"
    out, i, n = [], 0, len(text)
    while i < n:
        if text.startswith("--", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/-", i):
            depth, i = 1, i + 2
            while i < n and depth:
                if text.startswith("/-", i):
                    depth, i = depth + 1, i + 2
                elif text.startswith("-/", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
            assert depth == 0, "unterminated comment"
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def code_tokens(text: str) -> list:
    return strip_comments(text).split()


def parse_theorems(text: str) -> list:
    """The commands of a Lean file after comments are removed, as (keyword, rest) pairs; a command
    starts at a line that begins at column 0."""
    commands = []
    for line in strip_comments(text).splitlines():
        if not line.strip():
            continue
        if line[0].isspace():
            assert commands, f"continuation line before any command: {line!r}"
            commands[-1] = (commands[-1][0], commands[-1][1] + " " + line.strip())
        else:
            keyword, _, rest = line.partition(" ")
            commands.append((keyword, rest.strip()))
    return commands


def test_proofs_file_states_exactly_the_17_obligations_in_order():
    # catches: a missing, renamed, reordered or retyped obligation, a statement that is not in the
    # exact form the audit compares, an extra declaration, and a missing import
    commands = parse_theorems((STARTER / "Aegis" / "Proofs.lean").read_text())
    imports = [rest for keyword, rest in commands if keyword == "import"]
    assert imports == ["Aegis.Spec", "Aegis.Impl", "Aegis.Proofs.Basic"]
    theorems = [rest for keyword, rest in commands if keyword != "import"]
    assert all(keyword in ("import", "theorem") for keyword, _ in commands), commands
    assert len(theorems) == len(OBLIGATIONS) == 17
    form = re.compile(r"(\S+) : (\S+) Aegis\.Impl\.engine := by sorry")
    for statement, obligation in zip(theorems, OBLIGATIONS):
        match = form.fullmatch(statement)
        assert match, statement
        assert match.group(1) == obligation["theorem"] and match.group(2) == obligation["prop"]


def test_proofs_directory_has_one_trivial_module_imported_by_proofs_lean():
    # catches: a starter without `Aegis/Proofs/` (one of the four artifact paths would not exist)
    files = sorted(p.relative_to(STARTER).as_posix() for p in (STARTER / "Aegis" / "Proofs").rglob("*"))
    assert files == ["Aegis/Proofs/Basic.lean"]
    commands = parse_theorems((STARTER / "Aegis" / "Proofs" / "Basic.lean").read_text())
    assert commands == [("namespace", "Aegis.Proofs"), ("end", "Aegis.Proofs")]


def test_starter_holds_only_the_solver_files():
    files = sorted(p.relative_to(STARTER).as_posix() for p in STARTER.rglob("*") if p.is_file())
    assert files == sorted([*IMPL_FILES, "Aegis/Proofs.lean", "Aegis/Proofs/Basic.lean"])


def test_starter_passes_the_policy_scan():
    # catches: a starter that the grader's textual policy layer would reject before any build
    result = policy_scan.scan_project(STARTER)
    assert result == {"ok": True, "violations": []}
    assert len(policy_scan.project_files(STARTER)) == 5


@pytest.mark.parametrize("name", STARTER_BUGS)
def test_single_bug_variant_is_one_replacement_in_engine_a_with_empty_proofs(name):
    # catches: a variant whose text no longer occurs exactly once in engine A (engine A changed), a
    # no-op variant, and a variant directory that is not in the mutant format P7 reuses
    mutation = mutants.load_mutation(name)
    assert mutation["file"] == "Aegis/Impl/Journal/Engine.lean"
    original = (ENGINE_A / mutation["file"]).read_text(encoding="utf-8")
    assert original.count(mutation["find"]) == 1 and mutation["replace"] != mutation["find"]
    files = sorted(p.relative_to(CONTROLS / name).as_posix() for p in (CONTROLS / name).rglob("*") if p.is_file())
    assert files == ["Aegis/Proofs.lean", "mutation.json"]
    assert (CONTROLS / name / "Aegis/Proofs.lean").read_text().split() == ["namespace", "Aegis.Proofs", "end", "Aegis.Proofs"]


def test_starter_code_is_engine_a_with_exactly_the_six_bugs():
    # catches: a seventh difference between the starter and engine A (an accidental extra bug or a
    # fix), a missing bug, and a single-bug variant that does not match the bug in the starter
    engine = (ENGINE_A / "Aegis/Impl/Journal/Engine.lean").read_text(encoding="utf-8")
    for name in STARTER_BUGS:
        engine = mutants.apply(name, engine)  # each `find` must still occur exactly once
    assert engine.count(STRIP_BAD) == 1
    engine = engine.replace(STRIP_BAD, "")
    starter = (STARTER / "Aegis/Impl/Journal/Engine.lean").read_text(encoding="utf-8")
    assert code_tokens(starter) == code_tokens(engine)
    for rel in ("Aegis/Impl.lean", "Aegis/Impl/Journal/Base.lean"):
        assert code_tokens((STARTER / rel).read_text()) == code_tokens((ENGINE_A / rel).read_text()), rel


def test_each_bug_alone_changes_the_code():
    # catches: two variants that are the same bug (each must change engine A by itself)
    engine = (ENGINE_A / "Aegis/Impl/Journal/Engine.lean").read_text(encoding="utf-8")
    variants = {name: code_tokens(mutants.apply(name, engine)) for name in STARTER_BUGS}
    assert len({tuple(v) for v in variants.values()}) == len(STARTER_BUGS)
    assert all(v != code_tokens(engine) for v in variants.values())


def test_starter_comments_do_not_point_at_the_bugs():
    # catches: a comment or name that tells the solver where a bug is, or that this is a reference
    # engine with bugs put in
    words = re.compile(r"\b(bug|bugs|buggy|broken|fixme|todo|xxx|hack|mutant|mutation|reference|starter|"
                       r"engine a|torn|stale|hidden|deliberate|intentional|wrong|incorrect)\b",
                       re.IGNORECASE)
    for path in STARTER.rglob("*.lean"):
        hits = words.findall(path.read_text())
        assert not hits, (path.relative_to(STARTER).as_posix(), hits)
