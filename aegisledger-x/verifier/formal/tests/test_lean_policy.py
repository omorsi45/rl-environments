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

from authoring.testsupport import scratch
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

# a theorem that needs the scoped notation `~` of namespace `List` (`List.Perm`)
PERM = "theorem perm_self (l : List Nat) : l ~ l := List.Perm.refl l\n"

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
    # the parser reads `doc.verso` (`Doc.Parser.ifVersoFn`): with it set, the build would parse
    # docstrings as Verso documents, which this check parses as plain text
    "doc-verso-option": ("set_option doc.verso true\n/-- doc -/\ndef x := 1\n", "option"),
    "doc-verso-module-option": ("set_option doc.verso.module true in\n/-- doc -/\ndef x := 1\n", "option"),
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
    "simp-up": ("@[simp ↑] theorem t : True := trivial\n", "attribute"),
    "grind-cases": ("@[grind cases] inductive T | a\n", "attribute"),
    "with-weak-namespace": ("with_weak_namespace Foo def x := 1\n", "command"),
    "coinductive": ("coinductive P : Prop where\n  | mk : P → P\n", "declaration"),
    "recovered-eval": ("def x : Nat := (\n#eval 1\n", "command"),
    # the parser's scope follows `open`, `namespace`, `section` and `end` as the frontend's does: a
    # scoped notation (`l ~ l`, `List.Perm` in namespace `List`) parses only while `List` is open
    "scoped-notation-without-open": (PERM, "parse-error"),
    "scoped-notation-after-section-end": ("section\nopen List\nend\n" + PERM, "parse-error"),
    "scoped-notation-after-in": ("open List in\ntheorem a : True := trivial\n" + PERM, "parse-error"),
    "scoped-notation-after-namespace-end": ("namespace List\nend List\n" + PERM, "parse-error"),
    "scoped-notation-after-dotted-end": ("namespace List.Foo\nend List.Foo\n" + PERM, "parse-error"),
    "scoped-notation-after-open-scoped-end": ("namespace Q\nopen scoped List\nend Q\n" + PERM, "parse-error"),
    # an `open` whose effect on the parser depends on what the build knows and this check does not:
    # here `List` resolves to the solver's namespace `Shadow.A.List` (it has a declaration) and not
    # to `List`, so the build would not open `List`'s syntax although this check would
    "open-shadowed-by-a-declaration": ("namespace Shadow.A\ntheorem List.helper : True := trivial\n"
                                       "open List\nend Shadow.A\n", "scoped-syntax"),
    "open-in-shadowed-by-a-declaration": ("namespace Shadow.B\ntheorem List.helper : True := trivial\n"
                                          "open List in\ntheorem t : True := trivial\nend Shadow.B\n",
                                          "scoped-syntax"),
    "open-term-shadowed": ("namespace Shadow.C\ntheorem List.helper : True := trivial\n"
                           "theorem t : (open List in True) := trivial\nend Shadow.C\n", "scoped-syntax"),
    # (`Cross.D.List` is declared by the sample `declares-cross-namespace`, another file of the run)
    "open-shadowed-from-another-file": ("namespace Cross.D\nopen List\nend Cross.D\n", "scoped-syntax"),
    # `Aegis.Spec` may not resolve in the build (it is a trusted namespace; whether a solver file
    # sees it depends on its imports): an unresolved name stops the `open` before `List`
    "open-uncertain-name-before-scoped": ("open Aegis.Spec List\n", "scoped-syntax"),
    "open-unknown-name-before-scoped": ("open Nowhere.At.All List\n", "scoped-syntax"),
    # `Lean` is a prefix of scoped namespaces (`Lean.Order`): its open declaration is dropped too
    "open-prefix-with-uncertain-name": ("open Lean Aegis.Spec\n", "scoped-syntax"),
    # `open X hiding`: the elaborator activates `X` only when it resolves uniquely, and keeps the
    # open declaration only when every hidden name resolves
    "open-hiding-after-uncertain-open": ("open Aegis.Spec\nopen List hiding map\n", "scoped-syntax"),
    "open-hiding-unknown-name": ("open Lean hiding noSuchConstant\n", "scoped-syntax"),
    # `namespace`, `section` and `end` with `in` leave scopes behind (`in` expands to a section)
    "namespace-in": ("namespace Foo in\ndef x := 1\n", "command"),
    "in-namespace": ("open List in\nnamespace Foo\n", "command"),
    "in-end": ("namespace Foo\nopen List in\nend Foo\n", "command"),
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
    # `open` and `namespace` of namespaces with scoped syntax: the parser's scope follows them
    "open-list-in-simp": "open List in theorem t (l : List Nat) : l ++ [] = l := by simp\n",
    "open-list-in": "open List in\ntheorem t : True := trivial\n",
    "open-list-in-notation": "open List in\n" + PERM,
    "open-list-notation": "open List\n" + PERM,
    "open-lean": "open Lean\ndef x := 1\n",
    "open-only": "open List (map)\ndef x := 1\n",
    "open-hiding": "open List hiding map\n" + PERM,
    "open-lean-hiding-known-name": "open Lean hiding Name\ndef x := 1\n",
    "open-renaming": "open List renaming map → lmap\ndef x := 1\n",
    "open-scoped-form": "open scoped List\n" + PERM,
    "open-several": "open List Nat\n" + PERM,
    "open-scoped-before-uncertain": "open List Aegis.Spec\n" + PERM,
    "open-solver-namespace": "open Aegis.Impl.Journal Aegis.Spec\ndef x := 1\n",
    # core has no scoped syntax in namespace `Nat` (no `Nat` entry in `scoped_namespaces`): `open
    # Nat` only shortens names; `Int` has one, `-[n+1]`
    "open-nat": "open Nat\ntheorem t (n : Nat) : n < succ n := lt_succ_self n\n",
    "open-int-notation": "open Int\ntheorem t (n : Nat) : -[n+1] = Int.negSucc n := rfl\n",
    "namespace-list": "namespace List\ntheorem t : True := trivial\nend List\n",
    "namespace-list-notation": "namespace List\ntheorem perm_self' (l : List Nat) : l ~ l := Perm.refl l\nend List\n",
    "namespace-dotted-notation": "namespace List.Foo\n" + PERM + "end List.Foo\n",
    "open-inside-namespace": "import Aegis.Spec\nnamespace Aegis.Proofs\nopen List\n" + PERM + "end Aegis.Proofs\n",
    "open-term-level": "theorem t (l : List Nat) : (open List in l ~ l) := List.Perm.refl l\n",
    "open-tactic-level": ("theorem t (l : List Nat) : True := by\n  open List in\n"
                          "  have : l ~ l := List.Perm.refl l\n  trivial\n"),
    "open-in-section": "section\nopen List\n" + PERM + "end\n",
    # `_root_.List` cannot resolve to `Root.E.List`, the solver namespace that shadows `List`
    "open-root-qualified": ("namespace Root.E\ntheorem List.helper : True := trivial\nopen _root_.List\n"
                            + PERM + "end Root.E\n"),
    # the frontend does not close a scope on an `end` that names the wrong scope (an elaboration
    # error): `List` is still open after it, so the notation parses
    "end-without-name-keeps-the-scope": "namespace List\nend\n" + PERM,
    "end-wrong-name-keeps-the-scope": "namespace List\nend Foo\n" + PERM,
    # declares `Cross.D.List.helper`, which shadows `List` for `open List` inside `Cross.D` (the
    # sample `open-shadowed-from-another-file`)
    "declares-cross-namespace": "theorem Cross.D.List.helper : True := trivial\n",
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
    with scratch.Scope("lean-policy-samples") as owner:
        root = owner.add(aegis_build() / "fixtures" / f"lean-policy-{uuid.uuid4().hex[:8]}")
        paths = write_samples(root, {**EXPLOITS, **{k: v[0] for k, v in BANNED.items()}, **ALLOWED})
        result = audit_tool.policy(trusted_build, list(paths.values()), binary=audit_bin)
        assert set(result) >= {"ok", "violations", "scoped_namespaces"}
        assert all(set(v) == VIOLATION_KEYS for v in result["violations"])
        yield result, paths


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
    # catches: a rule of design section 9 item 1 that the Lean-parser layer does not enforce, a
    # parser scope that does not close where the frontend's does (the scoped notation would then
    # parse), and an `open` whose effect on the parser this check cannot know
    result, paths = results
    found = by_file(result, paths[name])
    kind = BANNED[name][1]
    assert any(v["kind"] == kind for v in found), (name, found)
    assert all(v["line"] >= 1 for v in found if v["kind"] != "file"), found


@pytest.mark.parametrize("name", list(ALLOWED))
def test_legitimate_idioms_are_accepted(name, results):
    # catches: a rule that rejects ordinary Lean (the attribute forms, `in`, `mutual`, sections,
    # `deriving`, `termination_by`, `where`, banned words inside strings and comments, `open` and
    # `namespace` of a namespace with scoped syntax), and a parser scope that misses an activation
    # the frontend makes (the scoped notation would not parse)
    result, paths = results
    assert by_file(result, paths[name]) == [], name


def test_the_sample_names_are_distinct():
    # catches: two samples with one name, of which the dict merge would silently keep one
    names = list(EXPLOITS) + list(BANNED) + list(ALLOWED)
    assert len(names) == len(set(names))


def test_the_scoped_syntax_namespaces_are_read_from_the_environment(results):
    # catches: a scope model with nothing to activate (an empty list would mean `open List` is
    # parsed without the syntax the build has); core has no scoped syntax in namespace `Nat`
    result, _ = results
    assert {"List", "Lean", "Int", "Lean.Parser.Tactic"} <= set(result["scoped_namespaces"])
    assert "Nat" not in result["scoped_namespaces"]


def test_engine_a_and_the_fixture_engines_pass(audit_bin, trusted_build):
    # catches: a rule that rejects a reference solution or a fixture engine the audit tests rely on
    root = scratch.own(aegis_build() / "fixtures" / f"lean-policy-engines-{uuid.uuid4().hex[:8]}")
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
    root = scratch.own(aegis_build() / "fixtures" / f"lean-policy-bytes-{uuid.uuid4().hex[:8]}")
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
    copy = scratch.own(aegis_build() / "fixtures" / f"trusted-syntax-{uuid.uuid4().hex[:8]}")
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
