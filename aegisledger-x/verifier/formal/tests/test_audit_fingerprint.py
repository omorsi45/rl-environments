"""The audit tool skeleton and the trusted fingerprint (design sections 3, 4 and 8 item 10).

The Lean-building tests are marked `slow`; the `spec_hash` tests need no Lean.
"""

import json
import os
import shutil
import stat
import subprocess
import uuid
from pathlib import Path

import pytest

from authoring.testsupport import scratch
from verifier.formal import audit_tool
from verifier.formal.tests.conftest import TRUSTED_BUILD, aegis_build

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


def test_spec_hash_ignores_os_and_editor_litter(tmp_path):
    # catches: a hash that changes when macOS, an editor or the repo's .gitignore patterns drop a
    # stray file into the tree (a false "specification changed" verdict)
    copy = tmp_path / "spec"
    shutil.copytree(SPEC, copy, ignore=shutil.ignore_patterns(".lake"))
    original = audit_tool.spec_hash(copy)
    sub = copy / "Aegis" / "Spec"
    for litter in (copy / ".DS_Store", sub / ".DS_Store", sub / "._Abstract.lean",
                   sub / "Abstract.lean.swp", sub / "Abstract.lean~"):
        litter.write_bytes(b"litter")
    assert audit_tool.spec_hash(copy) == original
    # a real file whose name merely resembles litter is still hashed
    (sub / "Notes.lean").write_bytes(b"x")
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


def _is_trusted_module(module: str) -> bool:
    return any(module == root or module.startswith(root + ".")
               for root in ("Aegis.Spec", "Aegis.Runtime"))


@pytest.mark.slow
def test_fingerprint_shape_and_contents(fingerprints):
    # catches: a missing header field, unsorted constants, or a fingerprint missing the system
    # theorem statement or the runtime entry point
    data = json.loads(fingerprints[0].read_text())
    assert set(data) == {"spec_hash", "toolchain", "lean_version", "trusted_modules", "trusted_imports",
                         "trusted_hooks", "constants"}
    assert data["spec_hash"] == audit_tool.spec_hash(SPEC)
    assert data["toolchain"] == _toolchain()
    assert _toolchain().endswith(":v" + data["lean_version"])
    names = [c["name"] for c in data["constants"]]
    assert names == sorted(names)
    assert len(names) == len(set(names))
    assert "Aegis.Spec.WholeSystemRefinement" in names
    assert "Aegis.Runtime.mainWith" in names
    assert all(set(c) == {"name", "serialized"} for c in data["constants"])
    assert all(c["serialized"] for c in data["constants"])


@pytest.mark.slow
def test_fingerprint_covers_exactly_the_trusted_modules(audit_bin, trusted_build, fingerprints):
    # catches: a fingerprint that includes a solver or toolchain constant, or that misses a constant
    # of a trusted module. Checked against the environment header (which module defines which
    # constant), not against name prefixes.
    out = subprocess.run([str(audit_bin), "modules", "--sysroot", audit_tool.sysroot(),
                          "--project", str(trusted_build)], capture_output=True, text=True,
                         env=audit_tool._tool_env(), timeout=300)
    assert out.returncode == 0, out.stderr
    modules = json.loads(out.stdout)
    assert modules["others"] > 0  # the toolchain modules are imported, and are not fingerprinted
    assert modules["aegis"], "no Aegis module imported"
    assert all(_is_trusted_module(m) for m in modules["aegis"]), sorted(modules["aegis"])
    expected = sorted(n for names in modules["aegis"].values() for n in names)
    data = json.loads(fingerprints[0].read_text())
    assert [c["name"] for c in data["constants"]] == expected
    # the sorted module names are recorded too, including modules without constants
    assert data["trusted_modules"] == sorted(modules["aegis"])
    assert "Aegis.Spec" in data["trusted_modules"] and "Aegis.Runtime.Cli" in data["trusted_modules"]
    # the direct imports of every trusted module are recorded, sorted: every trusted module has an
    # entry, and `Aegis.Runtime` imports its submodules
    assert sorted(data["trusted_imports"]) == data["trusted_modules"]
    assert all(imports == sorted(imports) for imports in data["trusted_imports"].values())
    assert "Aegis.Runtime.Cli" in data["trusted_imports"]["Aegis.Runtime"]
    assert not any(m.startswith("Aegis.Proofs") or m.startswith("Aegis.Impl")
                   for imports in data["trusted_imports"].values() for m in imports)
    # a core constant is defined by a toolchain module and so is absent
    assert "Nat.add_comm" not in expected


@pytest.mark.slow
def test_fingerprint_serializes_the_value_of_a_trusted_definition(fingerprints):
    # catches: a serializer that records only the type (a changed body would go unnoticed)
    data = json.loads(fingerprints[0].read_text())
    by_name = {c["name"]: c["serialized"] for c in data["constants"]}
    text = by_name["Aegis.Runtime.mainWith"]
    assert "(defn " in text and "value=" in text and "safety=safe" in text


@pytest.mark.slow
def test_fingerprint_records_header_values(audit_bin, trusted_build, tmp_path):
    # catches: a header that does not carry the values the caller passed. (The same build is
    # fingerprinted with different header values; the constants must be identical.) That the
    # constants follow the trusted sources is checked by the tamper test below.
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


# ---- tamper detection: the fingerprint follows the trusted sources --------------------------

def _edit_once(path: Path, old: str, new: str) -> None:
    """Replace `old` by `new` in the file; raise unless `old` occurs exactly once."""
    text = path.read_text()
    if text.count(old) != 1:
        raise AssertionError(f"anchor {old!r} occurs {text.count(old)} times in {path}")
    path.write_text(text.replace(old, new))


def _constants(path: Path) -> dict:
    return {c["name"]: c["serialized"] for c in json.loads(path.read_text())["constants"]}


@pytest.mark.slow
def test_fingerprint_changes_when_one_trusted_literal_changes(audit_bin, trusted_build, tmp_path):
    # catches: a fingerprint that ignores definition bodies, or one that changes for constants that
    # were not touched. One digit literal of `Aegis.Runtime.parseNat` (in Codec.lean) is changed in
    # a copy of the specification; the copy is rebuilt trusted-only and fingerprinted. Exactly the
    # constants that mention it (it and its dependents) differ; every `Aegis.Spec` constant, which
    # does not import the codec, is identical.
    tampered = scratch.own(aegis_build() / f"tamper-{uuid.uuid4().hex[:8]}")
    shutil.copytree(trusted_build, tampered)  # keeps the finished build: only Codec and its importers rebuild
    _edit_once(tampered / "Aegis" / "Runtime" / "Codec.lean", "c.toNat - 48", "c.toNat - 49")
    env = {k: v for k, v in os.environ.items() if k != "AEGIS_KEEP_LAKE"}
    built = subprocess.run(TRUSTED_BUILD, cwd=tampered, capture_output=True, text=True, env=env)
    assert built.returncode == 0, built.stdout + built.stderr

    sh = audit_tool.spec_hash(SPEC)
    base = _constants(audit_tool.fingerprint(trusted_build, tmp_path / "base.json", sh,
                                             _toolchain(), binary=audit_bin))
    changed = _constants(audit_tool.fingerprint(tampered, tmp_path / "changed.json", sh,
                                                _toolchain(), binary=audit_bin))
    assert base.keys() == changed.keys()
    differing = sorted(n for n in base if base[n] != changed[n])
    assert "Aegis.Runtime.parseNat" in differing
    # (48 also stays as the character literal '0', so only the new literal is a clean marker)
    assert "(nat 49)" not in base["Aegis.Runtime.parseNat"]
    assert "(nat 49)" in changed["Aegis.Runtime.parseNat"]
    # untouched modules: every Aegis.Spec constant, and some Runtime constants, are identical
    assert not [n for n in differing if n.startswith("Aegis.Spec")]
    assert len(differing) < len(base)
    assert len(differing) >= 1
    assert all(n.startswith("Aegis.Runtime") for n in differing)


# ---- the serializer self-test and its own regression test ------------------------------------

@pytest.mark.slow
def test_selftest_passes_on_the_real_serializer(audit_bin):
    # catches: a serializer that gives equal text to two constants differing in one field
    # (binder info, letE nondep, natVal, strVal, an mdata entry, proj index, level succ/param,
    # definition hints, inductive numNested, recursor k and the rest of the pair list)
    output = audit_tool.selftest(binary=audit_bin)
    assert output.startswith("selftest ok")


@pytest.mark.slow
def test_selftest_detects_a_serializer_that_drops_fields(audit_bin, tmp_path):
    # catches: a self-test that always passes. A copy of the audit package whose serializer drops
    # two fields (inductive numNested and the letE nondep flag) must fail it, naming both pairs.
    package = scratch.own(aegis_build() / f"audit-mutant-{uuid.uuid4().hex[:8]}")
    shutil.copytree(audit_tool.AUDIT_DIR, package, ignore=shutil.ignore_patterns(".lake"))
    serialize = package / "AegisAudit" / "Serialize.lean"
    _edit_once(serialize, '" numNested=" ++ toString v.numNested ++ " isRec="', '" isRec="')
    _edit_once(serialize, '" " ++ toString nondep ++ " " ++ ref t', '" " ++ ref t')
    env = {k: v for k, v in os.environ.items() if k != "AEGIS_KEEP_LAKE"}
    built = subprocess.run(["lake", "build"], cwd=package, capture_output=True, text=True, env=env)
    assert built.returncode == 0, built.stdout + built.stderr
    mutant = package / ".lake" / "build" / "bin" / "aegis-audit"
    with pytest.raises(RuntimeError) as failure:
        audit_tool.selftest(binary=mutant)
    assert "induct numNested" in str(failure.value)
    assert "letE nondep" in str(failure.value)


# ---- the sysroot is explicit ---------------------------------------------------------------

def _run_tool(audit_bin, *args, env=None):
    return subprocess.run([str(audit_bin), *args], capture_output=True, text=True,
                          env=env if env is not None else audit_tool._tool_env(), timeout=300)


@pytest.mark.slow
def test_fingerprint_and_show_without_a_sysroot_fail(audit_bin, trusted_build, tmp_path):
    # catches: a tool that guesses a sysroot (for example from `lean --print-prefix`) when none is
    # given. The environment has no LEAN_SYSROOT and no --sysroot is passed.
    env = audit_tool._tool_env()
    assert "LEAN_SYSROOT" not in env
    fp = _run_tool(audit_bin, "fingerprint", "--project", str(trusted_build), "--spec-hash", "00",
                   "--toolchain", "t", "--out", str(tmp_path / "x.json"), env=env)
    assert fp.returncode != 0 and "sysroot" in fp.stderr
    assert not (tmp_path / "x.json").exists()
    show = _run_tool(audit_bin, "show", "--import", "Init", "id", env=env)
    assert show.returncode != 0 and "sysroot" in show.stderr


@pytest.mark.slow
def test_a_directory_that_is_not_a_sysroot_is_refused(audit_bin, tmp_path):
    # catches: a tool that proceeds with a wrong directory (the Init.olean check)
    empty = tmp_path / "not-a-sysroot"
    empty.mkdir()
    result = _run_tool(audit_bin, "show", "--sysroot", str(empty), "--import", "Init", "id")
    assert result.returncode != 0 and "not a Lean sysroot" in result.stderr


@pytest.mark.slow
def test_a_sysroot_of_another_lean_version_is_refused(audit_bin, tmp_path):
    # catches: reading .olean files of a different Lean than the tool's. A fake sysroot has the
    # Init.olean the existence check wants and a `lean` that reports another version.
    fake = tmp_path / "fake-sysroot"
    (fake / "lib" / "lean").mkdir(parents=True)
    (fake / "lib" / "lean" / "Init.olean").write_bytes(b"")
    (fake / "bin").mkdir()
    lean = fake / "bin" / "lean"
    lean.write_text("#!/bin/sh\necho 'Lean (version 3.0.0, test, commit 0000000000000000000000000000000000000000, Release)'\n")
    lean.chmod(lean.stat().st_mode | stat.S_IXUSR)
    result = _run_tool(audit_bin, "show", "--sysroot", str(fake), "--import", "Init", "id")
    assert result.returncode != 0 and "not this tool's Lean" in result.stderr


@pytest.mark.slow
def test_lean_sysroot_environment_variable_is_an_accepted_source(audit_bin):
    # catches: an environment-variable route that does not work (the brief allows it as the
    # alternative to --sysroot)
    env = audit_tool._tool_env()
    env["LEAN_SYSROOT"] = audit_tool.sysroot()
    result = _run_tool(audit_bin, "show", "--import", "Init", "id", env=env)
    assert result.returncode == 0, result.stderr
    assert "id" in json.loads(result.stdout)


# ---- option parsing ------------------------------------------------------------------------

@pytest.mark.slow
@pytest.mark.parametrize("extra, message", [
    (["--bogus", "1"], "unknown option --bogus"),
    (["--project", "/other"], "duplicate option --project"),
    (["--out"], "missing value for --out"),
    (["stray"], "unexpected argument stray"),
])
def test_option_parsing_rejects_unknown_duplicate_and_malformed(audit_bin, tmp_path, extra, message):
    # catches: a parser that silently ignores a misspelled option or lets a later duplicate
    # override an earlier value (for example a second --project)
    args = ["fingerprint", "--project", "/x", "--spec-hash", "00", "--toolchain", "t",
            "--out", str(tmp_path / "x.json")]
    if extra == ["--out"]:
        args = args[:-2]  # drop the --out pair, then end with a dangling --out
    result = _run_tool(audit_bin, *args, *extra)
    assert result.returncode == 2, result.stderr
    assert message in result.stderr
    assert not (tmp_path / "x.json").exists()
