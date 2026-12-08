"""Policy scanner tests (fast). Each test names the bug it catches."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from verifier.formal import gen_command_keywords, policy_scan
from verifier.formal.policy_scan import scan_files, scan_project, scan_text

REPO = Path(__file__).resolve().parents[3]


def rules(text: str) -> set:
    return {v["rule"] for v in scan_text(text)}


def violations(text: str) -> list:
    return scan_text(text)


# ---------------------------------------------------------------------------------------------
# banned tokens

BANNED_TOKENS = """macro macro_rules syntax declare_syntax_cat binder_predicate
declare_simp_like_tactic notation infix infixl infixr elab elab_rules run_cmd run_elab run_meta
run_tac by_elab simproc dsimproc initialize builtin_initialize implemented_by extern export axiom
opaque prelude partial ptrAddrUnsafe unsafe unsafeIO unsafeBaseIO unsafeEIO unsafeCast""".split()


@pytest.mark.parametrize("word", BANNED_TOKENS)
def test_each_banned_token_is_a_violation(word):
    # catches: a banned word missing from the token list
    assert "banned-token" in rules(f"{word} foo")


def test_banned_token_inside_dotted_name_component():
    # catches: hiding a banned word behind a namespace prefix
    assert "banned-token" in rules("def x := Lean.unsafeCast 1")


def test_banned_word_inside_a_string_is_a_violation():
    # catches: assuming string contents are inert (macro-built syntax, `s!` interpolation)
    assert "banned-token" in rules('def x := "please export this"')


def test_banned_word_in_interpolated_string_code():
    # catches: code inside `s!"{...}"` skipped as string content
    assert "banned-token" in rules('def x := s!"a {unsafeCast 1} b"')


def test_banned_word_after_nested_string_in_interpolation():
    # catches: string desync after a quote inside `{...}` of an interpolated string
    text = 's!"a {f "b"} c" ++ "d"\n#eval 1'
    assert "hash-command" in rules(text)


def test_raw_string_contents_are_scanned():
    # catches: raw string contents treated as inert (the banned word is inside the raw literal)
    assert "banned-token" in rules('def x := r"c:\\ export"')
    assert "banned-token" in rules('def x := r#"a "quoted" macro"#')
    assert "banned-token" in rules('def x := r##"a "# unsafeCast "##')


def test_raw_string_closing_quote_is_not_hidden_by_backslash():
    # catches: a raw string read with escapes, so its closing quote is missed
    assert "banned-token" in rules('def x := r"c:\\" ++ "export"')


def test_raw_string_backslash_does_not_escape_the_quote():
    # catches: treating `\"` in a raw string as an escape, which swallows the next lines
    assert not violations('def x := r"\\"\ndef y := 2')


def test_raw_string_does_not_hide_following_code():
    # catches: raw string end not found, swallowing the next command
    assert "hash-command" in rules('def x := r#"a"b"#\n#eval 1')


def test_unterminated_string_and_comment_are_violations():
    # catches: an unterminated literal silently hiding the rest of the file
    assert "banned-token" in rules('def x := "abc\n#eval 1')
    assert "banned-token" in rules("/- never closed\n#eval 1")


def test_similar_names_are_not_violations():
    # catches: substring matching instead of whole-token matching
    assert not violations("theorem t : List.prefix_append = 1 := rfl\ndef axiomatic := 1\n")
    assert not violations("def macros := 1\ndef exports := 2\ndef ununsafe := 1\n")


# ---------------------------------------------------------------------------------------------
# #-commands and command keywords


@pytest.mark.parametrize("cmd", ["#eval", "#eval!", "#guard", "#guard_msgs", "#reduce", "#exit", "#synth", "#check_failure"])
def test_hash_commands_are_banned(cmd):
    # catches: build-time evaluation through a `#` command
    assert "hash-command" in rules(f"{cmd} 1 + 1")


@pytest.mark.parametrize("cmd", ["#check", "#print"])
def test_check_and_print_are_allowed(cmd):
    # catches: over-banning the two harmless commands the design allows
    assert not violations(f"{cmd} Nat.add")
    assert not violations(f"{cmd} axioms Nat.add")


def test_hash_array_literal_is_not_a_command():
    # catches: treating `#[` as a `#`-command
    assert not violations("def xs : Array Nat := #[1, 2, 3]")


def test_hash_command_inside_string_is_a_violation():
    assert "hash-command" in rules('def x := "#eval 1"')


def test_non_allowlisted_command_keyword_from_generated_list():
    # catches: the keyword list not being applied
    words = policy_scan.load_command_keywords()
    assert "unlock_limits" in words
    assert "banned-command" in rules("unlock_limits")
    assert "banned-command" in rules("seal foo")


def test_every_generated_banned_command_is_flagged():
    # catches: a list entry that the scanner would not report
    for word in policy_scan.banned_commands(policy_scan.load_command_keywords()):
        assert scan_text(f"{word} foo"), word


def test_allowlisted_commands_are_not_banned_commands():
    # catches: the allowlist and the generated list disagreeing (`in`, `omit`, `include`, ...)
    banned = set(policy_scan.banned_commands(policy_scan.load_command_keywords()))
    for word in policy_scan.COMMAND_ALLOWLIST:
        assert word not in banned


def test_macro_command_is_caught():
    # catches: `macro "x" : command => ...` slipping through
    assert "banned-token" in rules('macro "x" : command => `(def y := 1)')


# ---------------------------------------------------------------------------------------------
# set_option, imports


def test_debug_option_is_banned():
    # catches: `set_option debug.skipKernelTC true` disabling the kernel
    v = violations("set_option debug.skipKernelTC true in\ntheorem t : False := sorry")
    assert any(x["rule"] == "debug-option" for x in v)
    assert "debug-option" in rules("set_option «debug».skipKernelTC true")


def test_other_options_are_allowed():
    assert not violations("set_option maxHeartbeats 400000 in\ntheorem t : True := trivial")
    assert not violations("set_option autoImplicit false")


@pytest.mark.parametrize(
    "line",
    [
        "import Lean",
        "import Std.Data.HashMap",
        "public import Lean",
        "meta import Lean",
        "private import Lean",
        "import all Lean",
        "import Aegis",
        "import AegisX.Foo",
    ],
)
def test_import_of_non_aegis_module_is_banned(line):
    # catches: pulling in Lean's meta-programming API or another package
    assert "import" in rules(line + "\ndef x := 1")


@pytest.mark.parametrize(
    "line",
    ["import Aegis.Spec", "public import Aegis.Spec", "meta import Aegis.Spec", "import all Aegis.Spec", "import «Aegis».Spec"],
)
def test_import_of_aegis_module_is_allowed(line):
    assert not violations(line + "\ndef x := 1")


def test_import_word_in_identifier_is_not_an_import():
    assert not violations("def x := foo.import")


# ---------------------------------------------------------------------------------------------
# attributes


@pytest.mark.parametrize(
    "attr",
    ["csimp", "implemented_by foo", "extern \"c\"", "export foo", "init", "builtin_init", "macro foo", "app_unexpander foo", "expose", "inherit_doc", "ext_lemma", "simp.foo"],
)
def test_attribute_outside_allowlist_is_banned(attr):
    # catches: compiler-hook attributes and any attribute not on the allowlist
    assert "attribute" in rules(f"@[{attr}] def f := 1")
    assert "attribute" in rules(f"attribute [{attr}] f")


def test_guillemet_attribute_names_are_stripped():
    # catches: `@[«csimp»]` hiding the attribute name
    assert "attribute" in rules("@[«csimp»] theorem t : f = g := sorry")
    assert "attribute" in rules("attribute [«implemented_by»] f")
    assert "banned-token" in rules("attribute [«implemented_by»] f")


def test_attribute_with_extra_identifier_argument_is_banned():
    # catches: `@[simp foo]` (an allowlisted name with an argument outside the allowed forms)
    assert "attribute" in rules("@[simp foo] theorem t : True := trivial")
    assert "attribute" in rules('@[simp "s"] theorem t : True := trivial')
    assert "attribute" in rules("@[simp (x)] theorem t : True := trivial")


def test_attribute_trailing_and_empty_items_are_banned():
    assert "attribute" in rules("@[simp,] theorem t : True := trivial")
    assert "attribute" in rules("@[] theorem t : True := trivial")


def test_unterminated_attribute_is_banned():
    assert "attribute" in rules("@[simp theorem t : True := trivial")


ATTR_NAMES = sorted(policy_scan.ATTR_NAMES)
ATTR_ARGS = ["", " ←", " <-", " =", " →", " ->", " ↓", " 1100", " high", " mid", " low", " default"]


@pytest.mark.parametrize("name", ATTR_NAMES)
@pytest.mark.parametrize("arg", ATTR_ARGS)
def test_allowlisted_attribute_with_allowed_argument_is_accepted(name, arg):
    # catches: over-banning a legitimate attribute form
    assert not violations(f"@[{name}{arg}] theorem t : True := trivial"), (name, arg)
    assert not violations(f"attribute [{name}{arg}] f"), (name, arg)


@pytest.mark.parametrize(
    "text",
    [
        "@[simp ←] theorem t : True := trivial",
        "@[simp 1100] theorem t : True := trivial",
        "@[grind =] theorem t : True := trivial",
        "@[ext 100] structure S where x : Nat",
        "@[instance 50] def i : Inhabited Nat := ⟨0⟩",
        "@[local simp, inline] def f := 1",
        "@[scoped simp] theorem t : True := trivial",
        "@[simp, grind =, inline] theorem t : True := trivial",
        "attribute [-simp] x",
        "attribute [local simp] x in\ntheorem t : True := trivial",
        "attribute [local -simp] x",
        "attribute [simp, local inline] x y",
    ],
)
def test_allowed_attribute_forms(text):
    assert not violations(text)


# ---------------------------------------------------------------------------------------------
# tokenizer


def test_comments_are_ignored():
    # catches: scanning comment text
    assert not violations("-- #eval 1\n/- macro export -/\n/-- doc: unsafe -/\ndef x := 1 -- partial\n")
    assert not violations("/-! module doc: #eval -/\ndef x := 1")


def test_nested_comments_are_ignored():
    # catches: stopping at the first `-/` of a nested comment
    assert not violations("/- a /- b -/ #eval 1 -/ def x := 1")


def test_code_after_nested_comment_is_scanned():
    assert "hash-command" in rules("/- a /- b -/ c -/ #eval 1")


def test_prime_in_identifier_does_not_start_a_char_literal():
    # catches: `def f' := 1` then `#eval 1` desync (the `'` opening a char literal)
    assert "hash-command" in rules("def f' := 1\n#eval 1")
    assert "hash-command" in rules("theorem h' : h'' = h' := rfl\n#eval 1")


def test_char_literal_does_not_hide_following_code():
    # catches: `'a'` or `'\"'` desyncing the string state
    assert "hash-command" in rules("def c := 'a'\n#eval 1")
    assert "hash-command" in rules("def c := '\"'\n#eval 1")
    assert "hash-command" in rules("def c := '\\n'\n#eval 1")
    assert "hash-command" in rules("def c := '\\''\n#eval 1")
    assert "hash-command" in rules("def c := ['a', 'b']\n#eval 1")


def test_char_literal_with_comment_markers_is_not_a_comment():
    assert "hash-command" in rules("def c := '-'\ndef d := '/' -- c\n#eval 1")


def test_comment_start_inside_an_operator_run_is_reported():
    # catches: `<--` read as a comment start while Lean reads the token `<-` then `-`, which
    # would hide code. Any run containing `--` after its first character is `lexer-ambiguity`
    # (the old longest-match special case is gone), and the code after it is still scanned.
    for text in ("def x := a <--b #eval 1", "def x := a <-- c #eval 1", "def x := a <--- c #eval 1\ndef y := 1"):
        assert "lexer-ambiguity" in rules(text)
    assert "hash-command" in rules("def x := a <--b #eval 1")


def test_guillemet_identifier_hides_nothing():
    # catches: `«a -- b»` read as a comment
    assert "hash-command" in rules("def «a -- b» := 1 #eval 1")
    assert "banned-token" in rules("def «x».macro := 1")


def test_guillemet_identifier_is_scanned_like_its_plain_form():
    # catches: relaxing guillemet names (intended stricter than design section 6: `«macro»`
    # is banned exactly like `macro`)
    assert "banned-token" in rules("def «macro» := 1")


def test_string_with_escapes():
    assert "hash-command" in rules('def s := "a\\"b\\\\"\n#eval 1')


def test_line_numbers():
    v = violations("def a := 1\n\n#eval 1\n")
    assert [(x["line"], x["rule"]) for x in v] == [(3, "hash-command")]
    v = violations("/- a\nb -/\ndef s := s!\"{\n unsafeCast 1}\"")
    assert v[0]["line"] == 4


def test_non_ascii_identifiers_and_symbols():
    assert not violations("def f (α : Type) (x : α) : α := x\ntheorem t (a b : Nat) : a = b → b = a := fun h => h ▸ rfl")


# ---------------------------------------------------------------------------------------------
# legitimate idioms


def test_block_of_legitimate_idioms_passes():
    text = """
import Aegis.Spec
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
    assert not violations(text)


# ---------------------------------------------------------------------------------------------
# files, project and CLI


def test_scan_files_result_shape(tmp_path):
    good = tmp_path / "Good.lean"
    bad = tmp_path / "Bad.lean"
    good.write_text("def x := 1\n")
    bad.write_text("def x := 1\n#eval x\n")
    result = scan_files([good, bad])
    assert result["ok"] is False
    assert result["violations"] == [{"file": str(bad), "line": 2, "rule": "hash-command", "text": "#eval"}]
    assert scan_files([good]) == {"ok": True, "violations": []}


def _project(tmp_path, files: dict) -> Path:
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return tmp_path


def test_scan_project_covers_exactly_the_solver_files(tmp_path):
    # catches: a solver file outside the scan, or scanning trusted files
    project = _project(
        tmp_path,
        {
            "Aegis/Impl.lean": "def a := 1\n",
            "Aegis/Impl/Deep/X.lean": "def b := 1\n#eval 1\n",
            "Aegis/Proofs.lean": "def c := 1\n",
            "Aegis/Proofs/Y.lean": "macro \"m\" : command => `(def z := 1)\n",
            "Aegis/Spec.lean": "#eval 1\n",
            "Aegis/Runtime/Z.lean": "#eval 1\n",
            "Aegis.lean": "#eval 1\n",
            "Main.lean": "#eval 1\n",
        },
    )
    result = scan_project(project)
    assert result["ok"] is False
    files = sorted(Path(v["file"]).relative_to(project).as_posix() for v in result["violations"])
    assert set(files) == {"Aegis/Impl/Deep/X.lean", "Aegis/Proofs/Y.lean"}


def test_scan_project_clean(tmp_path):
    project = _project(tmp_path, {"Aegis/Impl.lean": "def a := 1\n", "Aegis/Proofs/Y.lean": "theorem t : True := trivial\n"})
    assert scan_project(project) == {"ok": True, "violations": []}


def test_cli_json_and_exit_code(tmp_path):
    clean = _project(tmp_path / "clean", {"Aegis/Impl.lean": "def a := 1\n"})
    dirty = _project(tmp_path / "dirty", {"Aegis/Impl.lean": "#eval 1\n"})
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    ok = subprocess.run([sys.executable, "-m", "verifier.formal.policy_scan", str(clean)], capture_output=True, text=True, cwd=REPO, env=env)
    assert ok.returncode == 0 and json.loads(ok.stdout) == {"ok": True, "violations": []}
    bad = subprocess.run([sys.executable, "-m", "verifier.formal.policy_scan", str(dirty)], capture_output=True, text=True, cwd=REPO, env=env)
    assert bad.returncode == 1
    out = json.loads(bad.stdout)
    assert out["ok"] is False and out["violations"][0]["rule"] == "hash-command"


def test_reference_engine_a_passes_the_scan_except_known_self_checks():
    # catches: a rule that rejects the reference solution's legitimate source, or a rule change
    # that starts (or stops) reporting something in it. The only violations today are the
    # `#guard` (Sanity.lean) and `#guard_msgs` (Kit) self-checks, pinned per file with the exact
    # counts the scanner reports. P4 Task 2 removes them from the graded tree; the table then
    # becomes empty and the assertion "no violations at all".
    known = {
        "journal_oriented/Aegis/Proofs/Sanity.lean": ("#guard", 31),
        "journal_oriented/Aegis/Proofs/Kit/DeriveRefinement.lean": ("#guard_msgs", 7),
        "journal_oriented/Aegis/Proofs/Kit/DeriveFacets.lean": ("#guard_msgs", 6),
        "journal_oriented/Aegis/Proofs/Kit/DeriveRelational.lean": ("#guard_msgs", 4),
        "journal_oriented/Aegis/Proofs/Kit/Simulation.lean": ("#guard_msgs", 3),
    }
    files = []
    for tree in ("journal_oriented", "common"):
        files += sorted((REPO / "reference_solutions" / tree).rglob("*.lean"))
    assert files, "no reference files found: the scan would pass vacuously"
    assert len(files) == 19, [f.name for f in files]
    counts = {}
    for v in scan_files(files)["violations"]:
        rel = Path(v["file"]).relative_to(REPO / "reference_solutions").as_posix()
        assert v["rule"] == "hash-command", v
        counts[(rel, v["text"])] = counts.get((rel, v["text"]), 0) + 1
    assert counts == {(rel, word): n for rel, (word, n) in known.items()}


# ---------------------------------------------------------------------------------------------
# the committed keyword list


def test_committed_keyword_list_equals_fresh_regeneration():
    # catches: a stale list after a toolchain change, or a generator that drifted from the file
    if not os.environ.get("ELAN_HOME"):
        pytest.fail("ELAN_HOME is not set; run the tests through `make test-formal`")
    fresh = gen_command_keywords.generate(gen_command_keywords.default_src())
    committed = policy_scan.KEYWORDS_FILE.read_text(encoding="utf-8").split("\n")
    assert committed[-1] == "" and committed[:-1] == fresh
    assert fresh == sorted(set(fresh))


def test_keyword_list_contains_the_known_dangerous_commands():
    # catches: the generator missing a whole syntax family
    words = policy_scan.load_command_keywords()
    for word in ["#eval", "#eval!", "#guard", "#reduce", "run_cmd", "run_elab", "run_meta", "simproc",
                 "dsimproc", "macro", "macro_rules", "syntax", "elab", "elab_rules", "notation", "infixl",
                 "initialize", "builtin_initialize", "declare_syntax_cat", "binder_predicate",
                 "declare_simp_like_tactic", "axiom", "opaque", "register_option", "unlock_limits", "seal"]:
        assert word in words, word
