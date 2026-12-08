"""The authoritative Lean-parser policy check (`aegis-audit policy`, design section 9 items 1 and
2): every solver file is parsed with Lean's own parser against the trusted reference environment;
any parse error is a violation, and the syntax tree is checked against the command, declaration,
modifier, attribute, identifier and tactic rules.

Every test is slow (it runs the audit tool). The samples are written as separate files and checked
in one run of the tool per module (`results`); each test looks up its own file.
"""

import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from authoring.testsupport.submissions import merged
from verifier.formal import audit_tool, policy_scan
from verifier.formal.tests.conftest import REPO, aegis_build, clean_env

pytestmark = pytest.mark.slow

VIOLATION_KEYS = {"file", "line", "kind", "text"}

# The lexer desyncs found in the Task 1 review: each hides a payload from a scanner that lexes
# differently from Lean. Lean's parser either reports an error or sees the payload.
EXPLOITS = {
    "interp-gap": 'def a := s! "{"--"}" #eval 1\n',
    "bad-escape": 'def x := "\\q" -- " #eval 1\n',
    "char-then-string": "def x := '\"x\ndef y := \"-- \" #eval IO.println 1\n",
    "unterminated-guillemet": "def «x := 1\n#eval 1\n",
    "operator-comment": "def p := a \\/-b\n#eval IO.println 1\n-- -/\n",
    "doc-comment-overlap": '/--/ " -/ @[init f] def g : IO Unit := pure ()\n-- "\n',
}

# (sample, the violation kind it must produce)
BANNED = {
    "native-decide": ("theorem t : 1 = 1 := by native_decide\n", "keyword"),
    "decide-native": ("theorem t : 1 = 1 := by decide +native\n", "tactic"),
    "decide-native-config": ("theorem t : 1 = 1 := by decide (config := {native := true})\n", "tactic"),
    "run-tac": ("theorem t : True := by run_tac pure ()\n", "keyword"),
    "axiom": ("axiom cheat : False\n", "declaration"),
    "opaque": ("opaque hidden : Nat\n", "declaration"),
    "unsafe-def": ("unsafe def f : Nat := 1\n", "keyword"),
    "unsafe-term": ("def f : Nat := unsafe 1\n", "keyword"),
    "partial-def": ("partial def f (n : Nat) : Nat := f n\n", "keyword"),
    "implemented-by": ("def g (n : Nat) := n\n@[implemented_by g] def f (n : Nat) := n\n", "attribute"),
    "csimp": ("@[csimp] theorem t : @id Nat = @id Nat := rfl\n", "attribute"),
    "csimp-guillemets": ("@[«csimp»] theorem t : @id Nat = @id Nat := rfl\n", "attribute"),
    "attribute-command": ("def g (n : Nat) := n\ndef f (n : Nat) := n\nattribute [«implemented_by» g] f\n", "attribute"),
    "extern": ('@[extern "c_f"] def f (n : Nat) := n\n', "attribute"),
    "init": ("def f : IO Unit := pure ()\n@[init f] def g : IO Unit := pure ()\n", "attribute"),
    "debug-option": ("set_option debug.skipKernelTC true in\ntheorem t : True := trivial\n", "option"),
    "debug-option-term": ("def x : Nat := set_option debug.skipKernelTC true in 1\n", "option"),
    "debug-option-tactic": ("theorem t : True := by\n  set_option debug.skipKernelTC true in\n  trivial\n", "option"),
    "import-lean": ("import Lean\ndef x := 1\n", "import"),
    "import-root": ("import Init.Data.List\ndef x := 1\n", "import"),
    "prelude": ("prelude\ndef x := 1\n", "header"),
    "module-header": ("module\nimport Aegis.Spec\ndef x := 1\n", "header"),
    "macro": ('macro "evil" : term => `(1)\n', "command"),
    "syntax": ('syntax "evil" : term\n', "command"),
    "notation": ('notation "evil" => 1\n', "command"),
    "eval": ("#eval 1\n", "command"),
    "guard": ("#guard 1 = 1\n", "command"),
    "exit": ("def x := 1\n#exit\n#eval 2\n", "command"),
    "initialize": ("initialize counter : IO.Ref Nat ← IO.mkRef 0\n", "command"),
    "export": ("export Nat (succ)\n", "command"),
    "unsafe-ident": ("def f : Nat := unsafeCast 1\n", "identifier"),
    "reduce-bool": ("theorem t : True := Lean.ofReduceBool true true rfl ▸ trivial\n", "identifier"),
    "ptr-addr": ("def f (x : Nat) : USize := ptrAddrUnsafe x\n", "identifier"),
    "open-scoped-syntax": ("open List in\ntheorem t : True := trivial\n", "scoped-syntax"),
    "open-lean": ("open Lean\ndef x := 1\n", "scoped-syntax"),
    "open-only": ("open List (map)\ndef x := 1\n", "scoped-syntax"),
    "namespace-scoped": ("namespace List\ntheorem t : True := trivial\nend List\n", "scoped-syntax"),
    "simp-up": ("@[simp ↑] theorem t : True := trivial\n", "attribute"),
    "grind-cases": ("@[grind cases] inductive T | a\n", "attribute"),
    "with-weak-namespace": ("with_weak_namespace Foo def x := 1\n", "command"),
    "coinductive": ("coinductive P : Prop where\n  | mk : P → P\n", "declaration"),
    "recovered-eval": ("def x : Nat := (\n#eval 1\n", "command"),
}

# The legitimate idioms of the textual scanner's tests (Task 1), one sample each; Lean parses them.
IDIOMS = """import Aegis.Spec
namespace Aegis.Impl
universe u
variable {α : Type u} [Inhabited α]
set_option maxHeartbeats 400000 in
theorem a : True := trivial
open Nat in
theorem b : True := trivial
include h in
theorem c : True := trivial
omit [Inhabited α] in
theorem d : True := trivial
def f : Nat → Nat
  | 0 => 0
  | n + 1 => f n
termination_by n => n
decreasing_by all_goals simp_wf; omega
deriving instance Repr for Option
noncomputable section
private theorem e : True := trivial
@[simp] theorem g : True := trivial
attribute [local simp] f in
theorem h : True := by
  conv in 1 + 1 => rfl
  simp
end
protected def Foo.bar := 1
mutual
  inductive T | a | b
end
structure S where
  x : Nat
  deriving Repr, BEq
class C (α : Type) where
  op : α → α
instance : C Nat := ⟨id⟩
example : True := trivial
abbrev N := Nat
#check N
#print axioms g
section Foo
end Foo
end Aegis.Impl
"""

ALLOWED = {
    "idioms": IDIOMS,
    "simp-back": "@[simp ←] theorem t : True := trivial\n",
    "simp-prio": "@[simp 1100] theorem t : True := trivial\n",
    "simp-down": "@[simp ↓] theorem t : True := trivial\n",
    "grind-eq": "@[grind =] theorem t : True := trivial\n",
    "ext-prio": "@[ext 100] structure S where\n  x : Nat\n",
    "instance-prio": "@[instance 50] def i : Inhabited Nat := ⟨0⟩\n",
    "instance-low": "@[instance low] def i : Inhabited Nat := ⟨0⟩\n",
    "local-simp-inline": "@[local simp, inline] def f := 1\n",
    "several": "@[simp, grind =, inline, reducible] theorem t : True := trivial\n",
    "erase": "attribute [-simp] Nat.add_comm\n",
    "attribute-in": "attribute [local simp] Nat.add_comm in\ntheorem t : True := trivial\n",
    "attribute-list": "attribute [simp, local inline] Nat.add_comm Nat.mul_comm\n",
    "decide-kernel": "theorem t : 1 = 1 := by decide +kernel\n",
    "decide": "theorem t : 1 = 1 := by decide\n",
    "native-helper-name": "theorem native_helper : True := trivial\ntheorem t : True := native_helper\n",
    "open-aegis": "import Aegis.Spec\nopen Aegis.Spec\nnamespace Aegis.Proofs\nopen Nat Classical\nend Aegis.Proofs\n",
    "strings-and-comments": ('def s := "#eval unsafe partial native_decide"\n'
                             "-- #eval 1\n/- macro -/\n/-- doc: unsafe -/\ndef x := 1\n"),
    "set-option": "set_option maxRecDepth 2000\nset_option linter.unusedVariables false in\ndef x := 1\n",
    "where-let-rec": ("def f (n : Nat) : Nat := go n\nwhere\n  go : Nat → Nat\n    | 0 => 0\n"
                      "    | k + 1 => go k\n"),
}


def write_samples(root: Path, samples: dict) -> dict:
    """Write each sample as `<root>/Aegis/Impl/<Name>.lean`; return {name: path}."""
    paths = {}
    for name, text in samples.items():
        module = "".join(part.capitalize() for part in name.split("-"))
        path = root / "Aegis" / "Impl" / f"{module}.lean"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        paths[name] = path
    return paths


def by_file(result, path):
    return [v for v in result["violations"] if v["file"] == str(path)]


@pytest.fixture(scope="module")
def results(audit_bin, trusted_build):
    """One run of `aegis-audit policy` over every sample; returns (result, {name: path})."""
    root = aegis_build() / "fixtures" / f"lean-policy-{uuid.uuid4().hex[:8]}"
    paths = write_samples(root, {**EXPLOITS, **{k: v[0] for k, v in BANNED.items()}, **ALLOWED})
    result = audit_tool.policy(trusted_build, list(paths.values()), binary=audit_bin)
    assert set(result) >= {"ok", "violations", "scoped_namespaces"}
    assert all(set(v) == VIOLATION_KEYS for v in result["violations"])
    return result, paths


@pytest.mark.parametrize("name", list(EXPLOITS))
def test_each_lexer_exploit_is_rejected(name, results):
    # catches: a desync of the Task 1 review that Lean's parser reads without an error and without
    # seeing the hidden payload (the textual scanner's weakness this layer exists for)
    result, paths = results
    found = by_file(result, paths[name])
    assert found, name
    kinds = {v["kind"] for v in found}
    assert kinds & {"parse-error", "command", "attribute"}, found


@pytest.mark.parametrize("name", list(BANNED))
def test_each_banned_construct_is_rejected(name, results):
    # catches: a rule of design section 9 item 1 that the Lean-parser layer does not enforce
    result, paths = results
    found = by_file(result, paths[name])
    kind = BANNED[name][1]
    assert any(v["kind"] == kind for v in found), (name, found)
    assert all(v["line"] >= 1 for v in found if v["kind"] != "file"), found


@pytest.mark.parametrize("name", list(ALLOWED))
def test_legitimate_idioms_are_accepted(name, results):
    # catches: a rule that rejects ordinary Lean (the attribute forms, `in`, `mutual`, sections,
    # `deriving`, `termination_by`, `where`, banned words inside strings and comments)
    result, paths = results
    assert by_file(result, paths[name]) == [], name


def test_the_scoped_syntax_namespaces_are_read_from_the_environment(results):
    # catches: a scoped-syntax rule with nothing to compare against (an empty list would let `open
    # List` activate syntax this check never parsed with)
    result, _ = results
    assert {"List", "Lean", "Lean.Parser.Tactic"} <= set(result["scoped_namespaces"])


def test_engine_a_and_the_fixture_engines_pass(audit_bin, trusted_build):
    # catches: a rule that rejects a reference solution or a fixture engine the audit tests rely on
    root = aegis_build() / "fixtures" / f"lean-policy-engines-{uuid.uuid4().hex[:8]}"
    engine_a = merged(REPO / "reference_solutions" / "journal_oriented", REPO / "reference_solutions" / "common",
                      dest=root / "engine-a")
    files = []
    for project in (engine_a, REPO / "authoring" / "fixtures" / "toy_engine",
                    REPO / "authoring" / "fixtures" / "null_engine",
                    REPO / "authoring" / "fixtures" / "wf_deriving_engine"):
        files += policy_scan.project_files(project)
    assert len(files) >= 20
    result = audit_tool.policy(trusted_build, files, binary=audit_bin)
    assert result["ok"] is True and result["violations"] == [], result["violations"][:5]


def test_a_missing_or_non_utf8_file_is_not_accepted(audit_bin, trusted_build):
    root = aegis_build() / "fixtures" / f"lean-policy-bytes-{uuid.uuid4().hex[:8]}"
    root.mkdir(parents=True)
    bad = root / "Bad.lean"
    bad.write_bytes(b"def x := \"\xff\"\n")
    result = audit_tool.policy(trusted_build, [bad], binary=audit_bin)
    assert result["ok"] is False and [v["kind"] for v in result["violations"]] == ["file"]
    with pytest.raises(RuntimeError):
        audit_tool.policy(trusted_build, [root / "Missing.lean"], binary=audit_bin)


def test_a_trusted_environment_with_syntax_is_refused(audit_bin, trusted_build):
    # catches: a parse against an environment whose syntax differs from what a solver file sees
    # (a trusted module that adds syntax would make the two parses disagree); the tool refuses to
    # run rather than report a parse it cannot vouch for
    copy = aegis_build() / "fixtures" / f"trusted-syntax-{uuid.uuid4().hex[:8]}"
    shutil.copytree(trusted_build, copy, symlinks=True)
    abstract = copy / "Aegis" / "Spec" / "Abstract.lean"
    abstract.write_text(abstract.read_text() + '\nsyntax "aegis_extra" : term\n')
    built = subprocess.run(["lake", "build", "Aegis.Spec", "Aegis.Runtime"], cwd=copy, capture_output=True,
                           text=True, env=clean_env(), timeout=1200)
    assert built.returncode == 0, built.stdout + built.stderr
    sample = copy / "Sample.lean"
    sample.write_text("def x := 1\n")
    with pytest.raises(RuntimeError, match="parser"):
        audit_tool.policy(copy, [sample], binary=audit_bin)
    # the pristine build still works
    assert audit_tool.policy(trusted_build, [sample], binary=audit_bin)["ok"] is True
