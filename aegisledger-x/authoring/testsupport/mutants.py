"""Materialize the engine A mutants stored as patches under qa/incorrect_controls/<name>.

Each mutant directory holds `mutation.json` = {"file": ..., "find": ..., "replace": ...} (one exact
text of engine A replaced by another) and the empty `Aegis/Proofs.lean`. `materialize(name)` copies
engine A's file into `$AEGIS_BUILD/mutants/<name>/`, applies the single replacement and adds the
empty proofs file, and returns that overlay directory for `builds.build`. A later edit to engine A
therefore reaches every mutant, and a `find` that no longer occurs exactly once fails loudly.
"""

import json
import os
import shutil
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
CONTROLS = _REPO_ROOT / "qa" / "incorrect_controls"
ENGINE_A = _REPO_ROOT / "reference_solutions" / "journal_oriented"
_KEYS = {"file", "find", "replace"}


def load_mutation(name: str) -> dict:
    """The parsed `mutation.json` of mutant `name`, checked for its three string keys."""
    mutation = json.loads((CONTROLS / name / "mutation.json").read_text(encoding="utf-8"))
    if not isinstance(mutation, dict) or set(mutation) != _KEYS or not all(
            isinstance(v, str) for v in mutation.values()):
        raise ValueError(f"{name}: mutation.json must be an object with the string keys {sorted(_KEYS)}")
    return mutation


def apply(name: str, original: str) -> str:
    """`original` with mutant `name`'s single replacement applied; fails if `find` is not unique."""
    mutation = load_mutation(name)
    count = original.count(mutation["find"])
    if mutation["find"] == "" or count != 1:
        raise ValueError(f"{name}: `find` occurs {count} times in {mutation['file']}, expected exactly once")
    if mutation["replace"] == mutation["find"]:
        raise ValueError(f"{name}: `replace` equals `find`, the mutant would change nothing")
    return original.replace(mutation["find"], mutation["replace"], 1)


def materialize(name: str) -> Path:
    """Build the overlay directory of mutant `name` under `$AEGIS_BUILD/mutants/` and return it."""
    build_dir = os.environ.get("AEGIS_BUILD")
    if not build_dir:
        raise RuntimeError("AEGIS_BUILD is not set; run the tests through `make`")
    mutation = load_mutation(name)
    source = ENGINE_A / mutation["file"]
    mutated = apply(name, source.read_text(encoding="utf-8"))
    overlay = Path(build_dir) / "mutants" / name
    shutil.rmtree(overlay, ignore_errors=True)
    target = overlay / mutation["file"]
    target.parent.mkdir(parents=True)
    target.write_text(mutated, encoding="utf-8")
    proofs = overlay / "Aegis" / "Proofs.lean"
    proofs.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(CONTROLS / name / "Aegis" / "Proofs.lean", proofs)
    return overlay
