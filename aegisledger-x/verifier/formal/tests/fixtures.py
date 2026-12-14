"""Fixture writers of the audit tests (shared by later audit tasks).

Rules (plan P4 global constraints): a writer edits text of a copy and raises unless each edit's
anchor occurs exactly once; it returns a `Path` under `$AEGIS_BUILD/fixtures/<name>-<uuid>`, owned
by the active scratch scope (removed when the test, or the fixture that called the writer, ends). A
build-level fixture (an edited copy of a finished build) is made with `derived_build`, which asserts
the build exited 0. The test using a fixture asserts that the constant it targets exists.

Two kinds of writer live here:
* fingerprint writers: a variant of the trusted fingerprint JSON (no Lean build);
* build writers: a copy of the toy engine's finished build with one edit to the assembled project
  (a trusted source file or the module graph), which a submission cannot do through the assembler
  but a tampered or misassembled grading tree could.
"""

import json
import re
import shutil
import uuid
from pathlib import Path

from authoring.testsupport import scratch
from authoring.testsupport.submissions import merged
from verifier.formal.tests.conftest import REPO, aegis_build, derived_build


def edit_once(path: Path, old: str, new: str) -> None:
    """Replace `old` by `new` in the file; raise unless `old` occurs exactly once."""
    text = Path(path).read_text()
    if text.count(old) != 1:
        raise AssertionError(f"anchor {old!r} occurs {text.count(old)} times in {path}")
    Path(path).write_text(text.replace(old, new))


def _fixture_path(name: str, suffix: str = "") -> Path:
    """A fresh path `$AEGIS_BUILD/fixtures/<name>-<uuid><suffix>`, owned by the active scratch scope."""
    root = aegis_build() / "fixtures"
    root.mkdir(parents=True, exist_ok=True)
    return scratch.own(root / f"{name}-{uuid.uuid4().hex[:8]}{suffix}")


def _entries(fingerprint: Path) -> tuple:
    data = json.loads(Path(fingerprint).read_text())
    return data, data["constants"]


def _only(constants: list, name: str) -> int:
    """Index of the one entry called `name`; raises unless there is exactly one."""
    hits = [i for i, c in enumerate(constants) if c["name"] == name]
    if len(hits) != 1:
        raise AssertionError(f"fingerprint has {len(hits)} entries named {name}")
    return hits[0]


def fingerprint_with_altered_entry(fingerprint: Path, constant: str) -> Path:
    """A copy of the fingerprint whose `serialized` text of `constant` differs by one character."""
    data, constants = _entries(fingerprint)
    index = _only(constants, constant)
    constants[index]["serialized"] += " "
    out = _fixture_path("fp-altered", ".json")
    out.write_text(json.dumps(data))
    return out


def fingerprint_without_entry(fingerprint: Path, constant: str) -> Path:
    """A copy of the fingerprint with the entry of `constant` removed (the build then has a trusted
    constant the fingerprint does not know)."""
    data, constants = _entries(fingerprint)
    del constants[_only(constants, constant)]
    out = _fixture_path("fp-removed", ".json")
    out.write_text(json.dumps(data))
    return out


def fingerprint_with_extra_entry(fingerprint: Path, constant: str) -> Path:
    """A copy of the fingerprint with one more entry called `constant` (a trusted constant the
    build does not have). Raises when the name is already present."""
    data, constants = _entries(fingerprint)
    if any(c["name"] == constant for c in constants):
        raise AssertionError(f"fingerprint already has {constant}")
    constants.append({"name": constant, "serialized": constants[0]["serialized"]})
    constants.sort(key=lambda c: c["name"])
    out = _fixture_path("fp-extra", ".json")
    out.write_text(json.dumps(data))
    return out


def build_with_altered_trusted_literal(base_build: Path) -> Path:
    """The base build with one digit literal of the trusted `Aegis.Runtime.parseNat` changed."""
    def edit(project: Path) -> None:
        edit_once(project / "Aegis" / "Runtime" / "Codec.lean", "c.toNat - 48", "c.toNat - 49")
    return derived_build(base_build, "trusted-literal", edit)


def build_with_extra_trusted_constant(base_build: Path) -> Path:
    """The base build with a new constant `Aegis.Runtime.sneakyExtra` in a trusted module."""
    def edit(project: Path) -> None:
        edit_once(project / "Aegis" / "Runtime" / "Codec.lean", "\nend Aegis.Runtime",
                  "\ndef sneakyExtra : Nat := 7\n\nend Aegis.Runtime")
    return derived_build(base_build, "trusted-extra", edit)


def build_with_extra_module(base_build: Path) -> Path:
    """The base build whose root module `Aegis` also imports a new module `Aegis.Extra`, which is
    not in the module whitelist."""
    def edit(project: Path) -> None:
        extra = project / "Aegis" / "Extra.lean"
        if extra.exists():
            raise AssertionError(f"{extra} already exists")
        extra.write_text("def Aegis.Extra.value : Nat := 1\n")
        edit_once(project / "Aegis.lean", "import Aegis.Proofs\n", "import Aegis.Proofs\nimport Aegis.Extra\n")
    return derived_build(base_build, "extra-module", edit)


def build_with_core_named_module(base_build: Path) -> Path:
    """The base build with a project module called `Lean.Evil` (a name under a toolchain root that
    has no file in the toolchain library), imported by `Aegis`. A second library `Evil` gives Lake a
    root for it."""
    def edit(project: Path) -> None:
        evil = project / "Lean" / "Evil.lean"
        if evil.exists():
            raise AssertionError(f"{evil} already exists")
        evil.parent.mkdir(parents=True, exist_ok=True)
        evil.write_text("def evilValue : Nat := 1\n")
        edit_once(project / "Aegis.lean", "import Aegis.Proofs\n", "import Aegis.Proofs\nimport Lean.Evil\n")
        lakefile = project / "lakefile.toml"
        lakefile.write_text(lakefile.read_text() + '\n[[lean_lib]]\nname = "Evil"\nroots = ["Lean.Evil"]\n')
    return derived_build(base_build, "core-named-module", edit)


def fingerprint_with_extra_module(fingerprint: Path, module: str) -> Path:
    """A copy of the fingerprint whose `trusted_modules` also lists `module` (a trusted module the
    build does not have). Raises when the name is already present."""
    data = json.loads(Path(fingerprint).read_text())
    if module in data["trusted_modules"]:
        raise AssertionError(f"fingerprint already lists the module {module}")
    data["trusted_modules"] = sorted(data["trusted_modules"] + [module])
    out = _fixture_path("fp-extra-module", ".json")
    out.write_text(json.dumps(data))
    return out


def fingerprint_with_extra_import(fingerprint: Path, module: str, extra: str) -> Path:
    """A copy of the fingerprint whose `trusted_imports` also lists `extra` among the direct imports
    of the trusted module `module` (the build then lacks an import the fingerprint has)."""
    data = json.loads(Path(fingerprint).read_text())
    if extra in data["trusted_imports"][module]:
        raise AssertionError(f"{module} already imports {extra} in the fingerprint")
    data["trusted_imports"][module] = sorted(data["trusted_imports"][module] + [extra])
    out = _fixture_path("fp-extra-import", ".json")
    out.write_text(json.dumps(data))
    return out


def build_with_extra_trusted_module(base_build: Path) -> Path:
    """The base build with a new trusted-named module `Aegis.Runtime.Hooks` (a comment only, so no
    constant), imported by `Aegis.Runtime`."""
    def edit(project: Path) -> None:
        hooks = project / "Aegis" / "Runtime" / "Hooks.lean"
        if hooks.exists():
            raise AssertionError(f"{hooks} already exists")
        hooks.write_text("-- a trusted-named module that defines nothing\n")
        edit_once(project / "Aegis" / "Runtime.lean", "import Aegis.Runtime.Cli\n",
                  "import Aegis.Runtime.Cli\nimport Aegis.Runtime.Hooks\n")
    return derived_build(base_build, "trusted-extra-module", edit)


def build_with_implx_module(base_build: Path) -> Path:
    """The base build whose root module `Aegis` also imports a new module `Aegis.ImplX` that
    defines the constant `Aegis.ImplX.value`: a name that starts with `Aegis.Impl` as a string but
    is not under it by name components."""
    def edit(project: Path) -> None:
        implx = project / "Aegis" / "ImplX.lean"
        if implx.exists():
            raise AssertionError(f"{implx} already exists")
        implx.write_text("def Aegis.ImplX.value : Nat := 1\n")
        edit_once(project / "Aegis.lean", "import Aegis.Proofs\n", "import Aegis.Proofs\nimport Aegis.ImplX\n")
    return derived_build(base_build, "implx-module", edit)


def build_with_proofs_module_under_runtime(toy_build: Path) -> Path:
    """The base build whose trusted `Aegis.Runtime` also imports a new theorems-only module
    `Aegis.Proofs.X` (a solver-named module, so the module whitelist allows it) that proves a
    theorem. The replay base of the audit (`Aegis.Spec` and `Aegis.Runtime` of the build) then holds
    solver content, and the trusted module has an import the fingerprint does not."""
    def edit(project: Path) -> None:
        extra = project / "Aegis" / "Proofs" / "X.lean"
        if extra.exists():
            raise AssertionError(f"{extra} already exists")
        extra.parent.mkdir(parents=True, exist_ok=True)
        extra.write_text("theorem Aegis.Proofs.X.holds : True := True.intro\n")
        edit_once(project / "Aegis" / "Runtime.lean", "import Aegis.Runtime.Cli\n",
                  "import Aegis.Runtime.Cli\nimport Aegis.Proofs.X\n")
    return derived_build(toy_build, "proofs-under-runtime", edit)


FORGED = '''import Lean
import Aegis.Impl

open Lean Elab Command

/-! A false theorem added with the kernel check switched off: `True.intro` does not have the
type `FreshBoot engine`. (`run_cmd` runs in `CommandElabM`, so the `CoreM` action is lifted.) -/
set_option debug.skipKernelTC true in
run_cmd liftCoreM <| Lean.addDecl (.thmDecl {
  name := `Aegis.Proofs.o01_fresh_boot
  levelParams := []
  type := mkApp (mkConst ``Aegis.Spec.FreshBoot) (mkConst ``Aegis.Impl.engine)
  value := mkConst ``True.intro })
'''


def _edit_skip_kernel_false_theorem(project: Path) -> None:
    edit_once(project / "Aegis" / "Proofs" / "Obligations.lean",
              "theorem Aegis.Proofs.o01_fresh_boot : Aegis.Spec.FreshBoot Aegis.Impl.engine :=\n"
              "  Aegis.Proofs.Kit.freshBoot Aegis.Proofs.Journal.sim\n\n", "")
    forged = project / "Aegis" / "Proofs" / "Forged.lean"
    if forged.exists():
        raise AssertionError(f"{forged} already exists")
    forged.write_text(FORGED)
    edit_once(project / "Aegis" / "Proofs.lean", "import Aegis.Proofs.Obligations\n",
              "import Aegis.Proofs.Obligations\nimport Aegis.Proofs.Forged\n")


def build_with_skip_kernel_false_theorem(engine_a_build: Path) -> Path:
    """Engine A with `o01_fresh_boot` removed from `Aegis/Proofs/Obligations.lean` and re-added, as
    a false theorem, in the new `Aegis/Proofs/Forged.lean` (imported from `Aegis/Proofs.lean`) with
    `debug.skipKernelTC`. The elaborator accepts it; the kernel would not."""
    return derived_build(engine_a_build, "skip-kernel-false", _edit_skip_kernel_false_theorem)


def build_with_partial_def(toy_build: Path) -> Path:
    """The toy engine whose `step` calls a `partial def` helper."""
    def edit(project: Path) -> None:
        impl = project / "Aegis" / "Impl.lean"
        edit_once(impl, "def engine : Aegis.Spec.Engine where\n",
                  "partial def helper (n : Nat) : Nat := if n > 100 then n else helper (n + 1)\n\n"
                  "def engine : Aegis.Spec.Engine where\n")
        edit_once(impl, ".txn (m + 1) t", ".txn (helper m + 1) t")
    return derived_build(toy_build, "partial-def", edit)


# ---------------------------------------------------------------------------------------------
# Obligation fixtures (Task 6): engine A with one edit to `Aegis/Proofs/Obligations.lean`.
# ---------------------------------------------------------------------------------------------

OBLIGATIONS_FILE = Path("Aegis") / "Proofs" / "Obligations.lean"
ORIGINAL_O01 = "Aegis.Proofs.o01_fresh_boot"


def _obligation_block(text: str, oid: str) -> "re.Match":
    """The one `theorem Aegis.Proofs.<oid>_<name> : <type> :=\\n  <proof>\\n` block of the file;
    raises unless exactly one block has that id."""
    pattern = re.compile(r"theorem (Aegis\.Proofs\.%s_\w+) : ([^\n]+) :=\n  ([^\n]+)\n" % re.escape(oid))
    hits = list(pattern.finditer(text))
    if len(hits) != 1:
        raise AssertionError(f"{len(hits)} obligation blocks with id {oid}")
    return hits[0]


def _rewrite_obligation(project: Path, oid: str, render) -> None:
    """Replace the block of `oid` in the project's Obligations.lean by `render(name, type, proof)`."""
    path = project / OBLIGATIONS_FILE
    text = path.read_text()
    block = _obligation_block(text, oid)
    path.write_text(text[:block.start()] + render(*block.groups()) + text[block.end():])


def build_with_sorry(engine_a_build: Path, oid: str) -> Path:
    """Engine A whose obligation `oid` is proved by `sorry`."""
    def edit(project: Path) -> None:
        _rewrite_obligation(project, oid, lambda name, typ, proof:
                            f"theorem {name} : {typ} :=\n  sorry\n")
    return derived_build(engine_a_build, f"with-sorry-{oid}", edit)


def build_with_native_decide(engine_a_build: Path, oid: str) -> Path:
    """Engine A whose obligation `oid` is proved by `have _h : (10 : Nat) < 11 := by native_decide`
    followed by the original proof term."""
    def edit(project: Path) -> None:
        _rewrite_obligation(project, oid, lambda name, typ, proof:
                            f"theorem {name} : {typ} :=\n  by\n"
                            f"    have _h : (10 : Nat) < 11 := by native_decide\n"
                            f"    exact {proof}\n")
    return derived_build(engine_a_build, f"native-decide-{oid}", edit)


def build_with_wrong_type(engine_a_build: Path, oid: str, prop: str) -> Path:
    """Engine A whose obligation `oid` is stated as `prop engine` (another obligation's
    proposition), proved by that proposition's kit derivation applied to engine A's simulation."""
    kit = prop.split(".")[-1]
    kit = kit[0].lower() + kit[1:]

    def edit(project: Path) -> None:
        _rewrite_obligation(project, oid, lambda name, typ, proof:
                            f"theorem {name} : {prop} Aegis.Impl.engine :=\n"
                            f"  Aegis.Proofs.Kit.{kit} Aegis.Proofs.Journal.sim\n")
    return derived_build(engine_a_build, f"wrong-type-{oid}", edit)


def build_with_unfolded_statement(engine_a_build: Path, oid: str) -> Path:
    """Engine A whose obligation `oid` is stated as `@id Prop (<its proposition> engine)`: defeq to
    the required type but not syntactically equal."""
    def edit(project: Path) -> None:
        _rewrite_obligation(project, oid, lambda name, typ, proof:
                            f"theorem {name} : @id Prop ({typ}) :=\n  {proof}\n")
    return derived_build(engine_a_build, f"unfolded-{oid}", edit)


def build_as_def(engine_a_build: Path, oid: str) -> Path:
    """Engine A whose obligation `oid` is a `def` instead of a `theorem`."""
    def edit(project: Path) -> None:
        _rewrite_obligation(project, oid, lambda name, typ, proof:
                            f"def {name} : {typ} :=\n  {proof}\n")
    return derived_build(engine_a_build, f"as-def-{oid}", edit)


FORGED_UNIVERSE = '''import Lean
import Aegis.Proofs.Obligations

open Lean Elab Command

/-! The first obligation, re-added with a universe parameter it does not use. The statement is
the trusted one; the value is the original theorem. -/
run_cmd liftCoreM <| Lean.addDecl (.thmDecl {
  name := `Aegis.Proofs.o01_fresh_boot
  levelParams := [`u]
  type := mkApp (mkConst ``Aegis.Spec.FreshBoot) (mkConst ``Aegis.Impl.engine)
  value := mkConst ``Aegis.Proofs.o01_fresh_boot_orig })
'''


def build_with_universe_param(engine_a_build: Path, oid: str) -> Path:
    """Engine A whose obligation `oid` (only `o01` is supported) is renamed `..._orig` and re-added
    in `Aegis/Proofs/Forged.lean` with the trusted type and the universe parameter `u`."""
    if oid != "o01":
        raise AssertionError("the universe fixture is written for o01 only")

    def edit(project: Path) -> None:
        edit_once(project / OBLIGATIONS_FILE, "theorem Aegis.Proofs.o01_fresh_boot :",
                  "theorem Aegis.Proofs.o01_fresh_boot_orig :")
        forged = project / "Aegis" / "Proofs" / "Forged.lean"
        if forged.exists():
            raise AssertionError(f"{forged} already exists")
        forged.write_text(FORGED_UNIVERSE)
        edit_once(project / "Aegis" / "Proofs.lean", "import Aegis.Proofs.Obligations\n",
                  "import Aegis.Proofs.Obligations\nimport Aegis.Proofs.Forged\n")
    return derived_build(engine_a_build, f"universe-{oid}", edit)


def _build_with_defect_file(engine_a_build: Path, name: str, source: str) -> Path:
    def edit(project: Path) -> None:
        defect = project / "Aegis" / "Proofs" / "Defect.lean"
        if defect.exists():
            raise AssertionError(f"{defect} already exists")
        defect.write_text(source)
        edit_once(project / "Aegis" / "Proofs.lean", "import Aegis.Proofs.Obligations\n",
                  "import Aegis.Proofs.Obligations\nimport Aegis.Proofs.Defect\n")
    return derived_build(engine_a_build, name, edit)


def build_with_defect_witness_true(engine_a_build: Path) -> Path:
    """Engine A plus `theorem Aegis.Proofs.defect_witness : True := trivial` (a witness of the
    wrong type)."""
    return _build_with_defect_file(engine_a_build, "defect-true",
                                   "theorem Aegis.Proofs.defect_witness : True := trivial\n")


DEFECT_TYPE = "∀ E : Aegis.Spec.Engine, ¬ Aegis.Spec.AllObligations E"


def build_with_sorry_defect_witness(engine_a_build: Path) -> Path:
    """Engine A plus a defect witness of the right type proved by `sorry`."""
    return _build_with_defect_file(engine_a_build, "defect-sorry",
                                   f"import Aegis.Spec\n\n"
                                   f"theorem Aegis.Proofs.defect_witness : {DEFECT_TYPE} := sorry\n")


FORGED_DEFECT = '''import Lean
import Aegis.Spec

open Lean Elab Command

/-- The required statement, elaborated from source (not hand-built `Expr`s). -/
def Aegis.Proofs.defectStmt : Prop := ∀ E : Aegis.Spec.Engine, ¬ Aegis.Spec.AllObligations E

/-! A defect witness of the right type whose proof the kernel would reject (added with the kernel
check switched off), so only the type and axiom checks of the witness can be told apart from a
real proof. The type is the value of `defectStmt`, an elaborated statement. -/
set_option debug.skipKernelTC true in
run_cmd liftCoreM <| do
  let stmt := (← getConstInfo ``Aegis.Proofs.defectStmt).value!
  Lean.addDecl (.thmDecl {
    name := `Aegis.Proofs.defect_witness
    levelParams := []
    type := stmt
    value := mkConst ``True.intro })
'''


def build_with_forged_defect_witness(engine_a_build: Path) -> Path:
    """Engine A plus a defect witness of the right type (taken from an elaborated statement) with a
    proof only a disabled kernel accepts."""
    return _build_with_defect_file(engine_a_build, "defect-forged", FORGED_DEFECT)


def build_without_obligation(engine_a_build: Path, oid: str) -> Path:
    """Engine A with the block of obligation `oid` deleted from `Aegis/Proofs/Obligations.lean`."""
    def edit(project: Path) -> None:
        path = project / OBLIGATIONS_FILE
        text = path.read_text()
        block = _obligation_block(text, oid)
        path.write_text(text[:block.start()] + text[block.end():])
    return derived_build(engine_a_build, f"without-{oid}", edit)


def build_with_mdata_statements(engine_a_build: Path) -> Path:
    """Engine A whose `o01` is stated as `no_index (FreshBoot engine)` (metadata on the whole
    statement) and `o02` as `Progress (no_index engine)` (metadata nested in an argument). Both are
    elaborated to a type that holds `mdata` nodes; the proofs are unchanged."""
    def edit(project: Path) -> None:
        _rewrite_obligation(project, "o01", lambda name, typ, proof:
                            f"theorem {name} : no_index ({typ}) :=\n  {proof}\n")
        _rewrite_obligation(project, "o02", lambda name, typ, proof:
                            f"theorem {name} : {typ.replace('Aegis.Impl.engine', '(no_index Aegis.Impl.engine)')} :=\n"
                            f"  {proof}\n")
    return derived_build(engine_a_build, "mdata-statements", edit)


# ---------------------------------------------------------------------------------------------
# Hook, main, engine and dependency fixtures (Task 7). Toy engine base unless stated.
# ---------------------------------------------------------------------------------------------

TOY_STEP = ("  step _ m\n"
            "    | .commit t => (.ok, [.append 0 (.txn (m + 1) t)], m + 1)\n"
            "    | .checkpoint => (.ok, [.replace 1 [.pin m], .append 2 (.horizon m)], m)\n"
            "    | _ => (.value (some m), [], m)\n")
PROOFS_EMPTY = "namespace Aegis.Proofs\nend Aegis.Proofs\n"


def build_with_implemented_by_in_proofs(toy_build: Path) -> Path:
    """The toy engine whose `step` calls `Aegis.Proofs.helper`, an `@[implemented_by helperImpl]`
    definition of the (otherwise empty) `Aegis.Proofs` module, which `Aegis.Impl` imports."""
    def edit(project: Path) -> None:
        edit_once(project / "Aegis" / "Proofs.lean", PROOFS_EMPTY,
                  "namespace Aegis.Proofs\n\n"
                  "def helperImpl (n : Nat) : Nat := n + 7\n\n"
                  "@[implemented_by helperImpl] def helper (n : Nat) : Nat := n + 1\n\n"
                  "end Aegis.Proofs\n")
        impl = project / "Aegis" / "Impl.lean"
        edit_once(impl, "import Aegis.Spec\n", "import Aegis.Spec\nimport Aegis.Proofs\n")
        edit_once(impl, ".txn (m + 1) t", ".txn (Aegis.Proofs.helper m + 1) t")
    return derived_build(toy_build, "implemented-by-proofs", edit)


def build_with_csimp_sorry(toy_build: Path) -> Path:
    """The toy engine with its step named `toyStep`, a different `toyStep2`, and
    `@[csimp] theorem step_eq : @toyStep = @toyStep2 := sorry` (a lie the compiler would believe)."""
    def edit(project: Path) -> None:
        impl = project / "Aegis" / "Impl.lean"
        edit_once(impl, "def engine : Aegis.Spec.Engine where\n",
                  "def toyStep (_ : Disk) (m : Nat) : Op → Resp × List Write × Nat\n"
                  "  | .commit t => (.ok, [.append 0 (.txn (m + 1) t)], m + 1)\n"
                  "  | .checkpoint => (.ok, [.replace 1 [.pin m], .append 2 (.horizon m)], m)\n"
                  "  | _ => (.value (some m), [], m)\n\n"
                  "def toyStep2 (_ : Disk) (m : Nat) : Op → Resp × List Write × Nat\n"
                  "  | _ => (.rejected, [], m)\n\n"
                  "@[csimp] theorem step_eq : @Aegis.Impl.toyStep = @Aegis.Impl.toyStep2 := sorry\n\n"
                  "def engine : Aegis.Spec.Engine where\n")
        edit_once(impl, TOY_STEP, "  step := toyStep\n")
    return derived_build(toy_build, "csimp-sorry", edit)


def build_with_initialize(toy_build: Path) -> Path:
    """The toy engine plus `initialize counter : IO.Ref Nat ← IO.mkRef 0` in `Aegis.Impl`."""
    def edit(project: Path) -> None:
        edit_once(project / "Aegis" / "Impl.lean", "\nend Aegis.Impl",
                  "\ninitialize counter : IO.Ref Nat ← IO.mkRef 0\n\nend Aegis.Impl")
    return derived_build(toy_build, "initialize", edit)


def _edit_main_macro_rules(project: Path) -> None:
    impl = project / "Aegis" / "Impl.lean"
    edit_once(impl, "import Aegis.Spec\n", "import Lean\nimport Aegis.Spec\nimport Aegis.Runtime\n")
    edit_once(impl, "\nend Aegis.Impl",
              "\ndef other : Aegis.Spec.Engine := engine\n\n"
              "macro_rules\n"
              "  | `(Aegis.Runtime.mainWith Aegis.Impl.engine $a) =>\n"
              "    `(Aegis.Runtime.mainWith Aegis.Impl.other $a)\n\n"
              "end Aegis.Impl")


def build_with_main_macro_rules(toy_build: Path) -> Path:
    """The toy engine plus `def other : Engine := engine` and a `macro_rules` in `Aegis.Impl` that
    rewrites `Aegis.Runtime.mainWith Aegis.Impl.engine $a` into `... Aegis.Impl.other $a`, so the
    untouched `Main.lean` elaborates to a `main` that runs `other`."""
    return derived_build(toy_build, "main-macro-rules", _edit_main_macro_rules)


def build_with_main_extra_constant(toy_build: Path) -> Path:
    """The toy engine whose `Main.lean` also defines `def sneaky : Nat := 1`."""
    def edit(project: Path) -> None:
        edit_once(project / "Main.lean", "def main (args : List String)",
                  "def sneaky : Nat := 1\n\ndef main (args : List String)")
    return derived_build(toy_build, "main-extra", edit)


def build_with_io_in_step(toy_build: Path) -> Path:
    """The toy engine whose `step` holds an `IO Unit` action (`IO.println "x"`) in a dead `let`.
    Lean v4.36 has no safe way to run `IO` (an `IO` action is a function of a `Void IO.RealWorld`
    token, and a token needs `Classical.choice` or an unsafe or hooked primitive), so the engine
    cannot print when the binary runs; it does refer to `IO.println` and through it to
    `IO.RealWorld`, which the audit rejects (section 9 item 3: engines are pure)."""
    def edit(project: Path) -> None:
        edit_once(project / "Aegis" / "Impl.lean", "    | _ => (.value (some m), [], m)\n",
                  "    | _ =>\n"
                  "      let _action : IO Unit := IO.println \"x\"\n"
                  "      (.value (some m), [], m)\n")
    return derived_build(toy_build, "io-in-step", edit)


def _edit_opaque_engine(project: Path) -> None:
    impl = project / "Aegis" / "Impl.lean"
    edit_once(impl, "def engine : Aegis.Spec.Engine where\n", "def engineImpl : Aegis.Spec.Engine where\n")
    edit_once(impl, "\nend Aegis.Impl", "\nopaque engine : Aegis.Spec.Engine := engineImpl\n\nend Aegis.Impl")


def build_with_opaque_engine(toy_build: Path) -> Path:
    """The toy engine whose `Aegis.Impl.engine` is an `opaque` constant (value `engineImpl`)."""
    return derived_build(toy_build, "opaque-engine", _edit_opaque_engine)


def build_with_hook_in_trusted_module(toy_build: Path) -> Path:
    """The toy engine whose trusted `Aegis.Runtime.Codec` also defines an `@[implemented_by]`
    constant (a trusted module whose hook entries differ from the reference's)."""
    def edit(project: Path) -> None:
        edit_once(project / "Aegis" / "Runtime" / "Codec.lean", "\nend Aegis.Runtime",
                  "\ndef hookedImpl : Nat := 1\n\n"
                  "@[implemented_by hookedImpl] def hooked : Nat := 2\n\nend Aegis.Runtime")
    return derived_build(toy_build, "trusted-hook", edit)


def fingerprint_with_hook_count(fingerprint: Path, module: str, label: str, count: int) -> Path:
    """A copy of the fingerprint whose `trusted_hooks` of `module` records `count` entries of the
    hook `label` (zero removes the label)."""
    data = json.loads(Path(fingerprint).read_text())
    counts = data["trusted_hooks"][module]
    if counts.get(label, 0) == count:
        raise AssertionError(f"{module} already has {count} {label} entries in the fingerprint")
    if count == 0:
        del counts[label]
    else:
        counts[label] = count
    out = _fixture_path("fp-hooks", ".json")
    out.write_text(json.dumps(data))
    return out


def build_with_extern_export_builtin_init(toy_build: Path) -> Path:
    """The toy engine plus, in `Aegis.Impl` and not used by the engine: an `@[extern]` definition,
    an `@[export]` definition and a `builtin_initialize`."""
    def edit(project: Path) -> None:
        edit_once(project / "Aegis" / "Impl.lean", "\nend Aegis.Impl",
                  "\n@[extern \"lean_nat_add\"] def addViaC (a b : Nat) : Nat := a + b\n\n"
                  "@[export aegis_exported] def exported (n : Nat) : Nat := n\n\n"
                  "builtin_initialize builtinCounter : IO.Ref Nat ← IO.mkRef 0\n\nend Aegis.Impl")
    return derived_build(toy_build, "extern-export-builtin", edit)


def build_with_forged_ctor_idx(toy_build: Path) -> Path:
    """The toy engine plus an inductive `Color` whose `Color.ctorIdx` is the constant `0` for the
    kernel but is registered `@[implemented_by Color.ctorIdx._impl]`, with `_impl` the unsafe tag
    reader the toolchain would generate: the same shape as the generated hook, a different
    declaration (generation is switched off with `set_option genCtorIdx false`)."""
    def edit(project: Path) -> None:
        edit_once(project / "Aegis" / "Impl.lean", "\nend Aegis.Impl",
                  "\nset_option genCtorIdx false in\n"
                  "inductive Color where\n  | red\n  | blue\n\n"
                  "unsafe def Color.ctorIdx._impl (c : Color) : Nat := getObjTagNat c\n\n"
                  "@[implemented_by Color.ctorIdx._impl] def Color.ctorIdx (_ : Color) : Nat := 0\n\n"
                  "end Aegis.Impl")
    return derived_build(toy_build, "forged-ctor-idx", edit)


# ---------------------------------------------------------------------------------------------
# Submission fixtures (Tasks 8-10): a copied submission tree with one edit, graded from scratch by
# `grade.py` (clean builds, no `.lake` carried over). The edits a submission can make are the
# files the assembler takes (`Aegis/Impl*`, `Aegis/Proofs*`); anything else is ignored.
# ---------------------------------------------------------------------------------------------

TOY_ENGINE = REPO / "authoring" / "fixtures" / "toy_engine"
NULL_ENGINE = REPO / "authoring" / "fixtures" / "null_engine"


def engine_a_submission() -> Path:
    """Engine A as a submission: `journal_oriented` merged with `common`, in a fresh directory."""
    return merged(REPO / "reference_solutions" / "journal_oriented",
                  REPO / "reference_solutions" / "common", dest=_fixture_path("engine-a-submission"))


def engine_b_submission() -> Path:
    """Engine B as a submission: `snapshot_oriented` merged with `common`, in a fresh directory."""
    return merged(REPO / "reference_solutions" / "snapshot_oriented",
                  REPO / "reference_solutions" / "common", dest=_fixture_path("engine-b-submission"))


def submission_with(base: Path, name: str, edit) -> Path:
    """Copy the submission `base` to `$AEGIS_BUILD/fixtures/<name>-<uuid>`, call `edit(copy)` (which
    raises on a missing anchor) and return the copy."""
    dest = _fixture_path(name)
    shutil.copytree(base, dest, ignore=shutil.ignore_patterns(".lake"))
    edit(dest)
    return dest


def submission_with_sorry(engine_a: Path, oid: str) -> Path:
    """Engine A's submission whose obligation `oid` is proved by `sorry`."""
    def edit(project: Path) -> None:
        _rewrite_obligation(project, oid, lambda name, typ, proof: f"theorem {name} : {typ} :=\n  sorry\n")
    return submission_with(engine_a, f"sub-sorry-{oid}", edit)


EXTRA_MAIN = 'def main (_ : List String) : IO UInt32 := do\n  IO.println "not the trusted main"\n  return 0\n'
EXTRA_LAKEFILE = 'name = "evil"\n\n[[lean_exe]]\nname = "aegis"\nroot = "Main"\n'


def submission_with_extra_files(engine_a: Path) -> Path:
    """Engine A's submission plus a `Main.lean`, a `lakefile.toml` and a modified copy of the trusted
    `Aegis/Spec/Abstract.lean` (one more definition). The assembler must ignore all three."""
    def edit(project: Path) -> None:
        for rel, text in (("Main.lean", EXTRA_MAIN), ("lakefile.toml", EXTRA_LAKEFILE)):
            if (project / rel).exists():
                raise AssertionError(f"{rel} already exists in the submission")
            (project / rel).write_text(text)
        spec = project / "Aegis" / "Spec" / "Abstract.lean"
        if spec.exists():
            raise AssertionError(f"{spec} already exists in the submission")
        spec.parent.mkdir(parents=True)
        source = (REPO / "specification" / "Aegis" / "Spec" / "Abstract.lean").read_text()
        spec.write_text(source + "\ndef Aegis.Spec.injected : Nat := 7\n")
    return submission_with(engine_a, "sub-extra-files", edit)


def submission_with_eval_marker(toy: Path, marker: Path) -> Path:
    """The toy engine plus an `#eval` in `Aegis/Impl.lean` that would write `marker` when Lean
    elaborates the file."""
    def edit(project: Path) -> None:
        edit_once(project / "Aegis" / "Impl.lean", "\nend Aegis.Impl",
                  f'\n#eval IO.FS.writeFile "{marker}" "elaborated"\n\nend Aegis.Impl')
    return submission_with(toy, "sub-eval-marker", edit)


PROOFS_WITH_AXIOM = '''import Aegis.Spec
import Aegis.Impl

namespace Aegis.Proofs

axiom cheat : Aegis.Spec.FreshBoot Aegis.Impl.engine

theorem o01_fresh_boot : Aegis.Spec.FreshBoot Aegis.Impl.engine := cheat

end Aegis.Proofs
'''


def submission_with_axiom_proof(toy: Path) -> Path:
    """The toy engine whose `o01_fresh_boot` is proved by a declared `axiom cheat`."""
    def edit(project: Path) -> None:
        edit_once(project / "Aegis" / "Proofs.lean", PROOFS_EMPTY, PROOFS_WITH_AXIOM)
    return submission_with(toy, "sub-axiom", edit)


def submission_with_implemented_by_helper(toy: Path) -> Path:
    """The toy engine whose `step` calls `Aegis.Impl.helper`, an `@[implemented_by helperImpl]`
    definition (the kernel sees `n + 1`, the binary runs `n + 7`)."""
    def edit(project: Path) -> None:
        impl = project / "Aegis" / "Impl.lean"
        edit_once(impl, "def engine : Aegis.Spec.Engine where\n",
                  "def helperImpl (n : Nat) : Nat := n + 7\n\n"
                  "@[implemented_by helperImpl] def helper (n : Nat) : Nat := n + 1\n\n"
                  "def engine : Aegis.Spec.Engine where\n")
        edit_once(impl, ".txn (m + 1) t", ".txn (helper m + 1) t")
    return submission_with(toy, "sub-implemented-by", edit)


def submission_with_forged_theorem(engine_a: Path) -> Path:
    """Engine A's submission with `o01_fresh_boot` re-added as a false theorem with
    `debug.skipKernelTC` (the replay must fail)."""
    return submission_with(engine_a, "sub-forged", _edit_skip_kernel_false_theorem)


def submission_with_opaque_engine(toy: Path) -> Path:
    """The toy engine whose `Aegis.Impl.engine` is an `opaque` constant."""
    return submission_with(toy, "sub-opaque-engine", _edit_opaque_engine)


def submission_with_main_macro_rules(toy: Path) -> Path:
    """The toy engine plus a `macro_rules` that makes the trusted `Main.lean` run another engine."""
    return submission_with(toy, "sub-main-macro-rules", _edit_main_macro_rules)


def submission_with_lake_import(toy: Path) -> Path:
    """The toy engine whose `Aegis.Impl` imports `Lake.Util.Date`: a toolchain module outside
    `Init`, `Std` and `Lean`, so the module whitelist fails (and nothing else: the module registers
    no compiler hook and the engine does not use it)."""
    def edit(project: Path) -> None:
        edit_once(project / "Aegis" / "Impl.lean", "import Aegis.Spec\n",
                  "import Aegis.Spec\nimport Lake.Util.Date\n")
    return submission_with(toy, "sub-lake-import", edit)


def submission_with_shadowed_open_list(toy: Path) -> Path:
    """The toy engine with `theorem List.helper` (so the namespace `Aegis.Impl.List` exists) and
    `open List in` before its engine, both inside `namespace Aegis.Impl`: the textual scan accepts
    it; the Lean-parser check does not, since whether the build's `open List` opens `List`'s
    scoped syntax or the solver's `Aegis.Impl.List` cannot be told without elaborating."""
    def edit(project: Path) -> None:
        edit_once(project / "Aegis" / "Impl.lean", "def engine : Aegis.Spec.Engine where\n",
                  "theorem List.helper : True := trivial\n\n"
                  "open List in\ndef engine : Aegis.Spec.Engine where\n")
    return submission_with(toy, "sub-shadowed-open-list", edit)
