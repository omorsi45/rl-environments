"""The audit tool skeleton and the trusted fingerprint (design sections 3, 4 and 8 item 10).

The Lean-building tests are marked `slow`; the `spec_hash` tests need no Lean.
"""

import json
import shutil
from pathlib import Path

import pytest

from verifier.formal import audit_tool

REPO = Path(__file__).resolve().parents[3]
SPEC = REPO / "specification"


def _toolchain() -> str:
    return (SPEC / "lean-toolchain").read_text().strip()


# ---- spec_hash (no Lean needed) -------------------------------------------------------

def test_spec_hash_is_stable_and_hex():
    # catches: a hash that depends on the run (timestamps, directory order)
    first = audit_tool.spec_hash(SPEC)
    assert first == audit_tool.spec_hash(SPEC)
    assert len(first) == 64 and int(first, 16) >= 0


def test_spec_hash_changes_with_one_byte(tmp_path):
    # catches: a hash that ignores file contents
    copy = tmp_path / "spec"
    shutil.copytree(SPEC, copy, ignore=shutil.ignore_patterns(".lake"))
    original = audit_tool.spec_hash(copy)
    assert original == audit_tool.spec_hash(SPEC)
    target = copy / "Aegis" / "Spec" / "Abstract.lean"
    data = target.read_bytes()
    target.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    assert audit_tool.spec_hash(copy) != original


def test_spec_hash_changes_with_a_file_name_and_ignores_lake(tmp_path):
    # catches: a hash over contents only (a renamed file must change it); a hash that reads `.lake`
    copy = tmp_path / "spec"
    shutil.copytree(SPEC, copy, ignore=shutil.ignore_patterns(".lake"))
    original = audit_tool.spec_hash(copy)
    (copy / ".lake" / "build").mkdir(parents=True)
    (copy / ".lake" / "build" / "junk.olean").write_bytes(b"junk")
    assert audit_tool.spec_hash(copy) == original
    (copy / "Aegis" / "Spec" / "Storage.lean").rename(copy / "Aegis" / "Spec" / "Storage2.lean")
    assert audit_tool.spec_hash(copy) != original


# ---- the fingerprint ---------------------------------------------------------------------

@pytest.fixture(scope="module")
def fingerprints(audit_bin, trusted_build, tmp_path_factory):
    out = tmp_path_factory.mktemp("fingerprints")
    sh = audit_tool.spec_hash(SPEC)
    paths = []
    for index in (1, 2):
        path = out / f"fp{index}.json"
        audit_tool.fingerprint(trusted_build, path, sh, _toolchain(), binary=audit_bin)
        paths.append(path)
    return paths


@pytest.mark.slow
def test_two_fingerprints_of_one_build_are_byte_identical(fingerprints):
    # catches: a serializer or ordering that depends on hash-map iteration order or addresses
    first, second = fingerprints
    assert first.read_bytes() == second.read_bytes()


@pytest.mark.slow
def test_fingerprint_shape_and_contents(fingerprints):
    # catches: a missing header field, unsorted constants, or a fingerprint missing the system
    # theorem statement or the runtime entry point
    data = json.loads(fingerprints[0].read_text())
    assert set(data) == {"spec_hash", "toolchain", "constants"}
    assert data["spec_hash"] == audit_tool.spec_hash(SPEC)
    assert data["toolchain"] == _toolchain()
    names = [c["name"] for c in data["constants"]]
    assert names == sorted(names)
    assert len(names) == len(set(names))
    assert "Aegis.Spec.WholeSystemRefinement" in names
    assert "Aegis.Runtime.mainWith" in names
    assert all(set(c) == {"name", "serialized"} for c in data["constants"])
    assert all(c["serialized"] for c in data["constants"])
    # only trusted modules: no solver constant, no core constant
    assert not any(n.startswith(("Aegis.Impl", "Aegis.Proofs", "Nat.", "List.")) for n in names)


@pytest.mark.slow
def test_fingerprint_serializes_the_value_of_a_trusted_definition(fingerprints):
    # catches: a serializer that records only the type (a changed body would go unnoticed)
    data = json.loads(fingerprints[0].read_text())
    by_name = {c["name"]: c["serialized"] for c in data["constants"]}
    text = by_name["Aegis.Runtime.mainWith"]
    assert "(defn " in text and "value=" in text and "safety=safe" in text


@pytest.mark.slow
def test_fingerprint_of_a_changed_spec_differs(audit_bin, trusted_build, tmp_path):
    # catches: a fingerprint that does not depend on the build it is taken from. The same build is
    # fingerprinted with different header values; the constants must be identical and the header
    # must carry the values it was given.
    a = audit_tool.fingerprint(trusted_build, tmp_path / "a.json", "00" * 32, "tool-a", binary=audit_bin)
    b = audit_tool.fingerprint(trusted_build, tmp_path / "b.json", "11" * 32, "tool-b", binary=audit_bin)
    da, db = json.loads(a.read_text()), json.loads(b.read_text())
    assert da["spec_hash"] != db["spec_hash"] and da["toolchain"] != db["toolchain"]
    assert da["constants"] == db["constants"]


# ---- the serializer on hand-picked core constants -----------------------------------------

def _show(audit_bin, *names):
    return audit_tool.show_constants(names, binary=audit_bin)


@pytest.mark.slow
def test_serializer_distinguishes_a_definitions_safety(audit_bin):
    # catches: a serializer that drops `DefinitionSafety` (a safe and an unsafe definition with the
    # same type and value would then look equal)
    shown = _show(audit_bin, "id", "unsafeCast")
    assert "(defn " in shown["id"] and "safety=safe" in shown["id"]
    assert "(defn " in shown["unsafeCast"] and "safety=unsafe" in shown["unsafeCast"]
    assert "safety=unsafe" not in shown["id"]


@pytest.mark.slow
def test_serializer_records_a_theorems_all_field(audit_bin):
    # catches: a serializer that drops the `all` field of a theorem, and one that records it in a
    # form that cannot tell a different mutual block apart
    shown = _show(audit_bin, "Nat.add_comm", "Nat.add_zero")
    assert "(thm " in shown["Nat.add_comm"]
    assert "all=(Nat.add_comm)" in shown["Nat.add_comm"]
    assert "all=(Nat.add_zero)" in shown["Nat.add_zero"]
    assert shown["Nat.add_comm"] != shown["Nat.add_zero"]


@pytest.mark.slow
def test_serializer_is_structural_for_inductives_and_recursors(audit_bin):
    # catches: a serializer that handles only definitions and theorems
    shown = _show(audit_bin, "Nat", "Nat.succ", "Nat.rec", "Quot.lift", "propext")
    assert "(induct " in shown["Nat"] and "isRec=true" in shown["Nat"]
    assert "(ctor " in shown["Nat.succ"] and "cidx=1" in shown["Nat.succ"]
    assert "(rec " in shown["Nat.rec"] and "rules=" in shown["Nat.rec"]
    assert "(quot " in shown["Quot.lift"]
    assert "(axiom " in shown["propext"]


@pytest.mark.slow
def test_show_reports_an_unknown_constant_as_an_error(audit_bin):
    # catches: a silent empty answer for a name that does not exist
    with pytest.raises(RuntimeError, match="no.such.constant"):
        _show(audit_bin, "no.such.constant")
