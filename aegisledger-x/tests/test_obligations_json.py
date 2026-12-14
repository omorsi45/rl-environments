"""Guard: specification/obligations.json matches the fixed obligations in Obligations.lean.

P4 (the audit) reads obligations.json to know which theorem must prove which Prop.
If the list drifts from the Lean file, the audit would check the wrong thing.
"""

import json
import re
from pathlib import Path

from conftest import repo_root

SUFFIXES = [
    "fresh_boot",
    "progress",
    "sequential_refinement",
    "restart_refinement",
    "single_crash_refinement",
    "whole_system_refinement",
    "acknowledged_durability",
    "audit_stability",
    "duplicate_safety",
    "read_integrity",
    "snapshot_stability",
    "restart_transparency",
    "interrupted_recovery_transparency",
    "checkpoint_transparency",
    "compaction_purge",
    "key_persistence",
    "commit_write_bound",
]

_PROP_DEF = re.compile(r"^def (\w+) : Prop", re.MULTILINE)


def lean_prop_names(lean_text: str) -> list:
    """Prop names declared as `def <Name> : Prop`, in file order, without AllObligations."""
    return [n for n in _PROP_DEF.findall(lean_text) if n != "AllObligations"]


def expected_entries(props: list) -> list:
    """The obligations.json content that `props` (in order) requires."""
    return [
        {"theorem": f"Aegis.Proofs.o{i:02d}_{suffix}", "prop": f"Aegis.Spec.{prop}"}
        for i, (suffix, prop) in enumerate(zip(SUFFIXES, props), start=1)
    ]


def _spec_dir() -> Path:
    return repo_root() / "specification"


def test_prop_names_equal_lean_defs_in_order():
    lean = (_spec_dir() / "Aegis" / "Spec" / "Obligations.lean").read_text(encoding="utf-8")
    entries = json.loads((_spec_dir() / "obligations.json").read_text(encoding="utf-8"))
    props = lean_prop_names(lean)
    assert len(props) == 17, props
    assert [e["prop"] for e in entries] == [f"Aegis.Spec.{p}" for p in props]
    assert entries == expected_entries(props)


def test_theorem_names_follow_the_numbered_scheme():
    entries = json.loads((_spec_dir() / "obligations.json").read_text(encoding="utf-8"))
    assert len(entries) == 17
    assert [e["theorem"] for e in entries] == [
        f"Aegis.Proofs.o{i:02d}_{s}" for i, s in enumerate(SUFFIXES, start=1)
    ]


def test_entries_have_exactly_theorem_and_prop():
    entries = json.loads((_spec_dir() / "obligations.json").read_text(encoding="utf-8"))
    assert all(set(e) == {"theorem", "prop"} for e in entries)


def test_all_obligations_conjunction_lists_every_prop():
    """AllObligations must mention each of the 17 Props, so none is dropped from the whole."""
    lean = (_spec_dir() / "Aegis" / "Spec" / "Obligations.lean").read_text(encoding="utf-8")
    body = lean.split("def AllObligations : Prop :=", 1)[1].split("end Obligations", 1)[0]
    mentioned = re.findall(r"\b([A-Z]\w+) E\b", body)
    assert mentioned == lean_prop_names(lean)


def test_conjunction_check_detects_a_dropped_prop():
    """Scratch text: remove one Prop from the AllObligations conjunction and the check must differ."""
    lean = (_spec_dir() / "Aegis" / "Spec" / "Obligations.lean").read_text(encoding="utf-8")
    head, rest = lean.split("def AllObligations : Prop :=", 1)
    body, tail = rest.split("end Obligations", 1)
    dropped = re.sub(r"\bProgress E\b", "True", body, count=1)
    assert dropped != body
    mentioned = re.findall(r"\b([A-Z]\w+) E\b", dropped)
    assert mentioned != lean_prop_names(lean)
