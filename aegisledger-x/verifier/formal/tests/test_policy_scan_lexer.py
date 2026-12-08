"""Lexer-desync hardening of the policy scanner (design section 9 items 1(a), 2 and 5).

Lean's parser recovers from errors and keeps elaborating later commands, so any span the scanner
reads differently from Lean can hide code. Rule under test: wherever the scanner is unsure how
Lean lexes something, it reports a violation (fail closed).
"""

import pytest

from verifier.formal.policy_scan import scan_text


def rules(text: str) -> set:
    return {v["rule"] for v in scan_text(text)}


def violations(text: str) -> list:
    return scan_text(text)


DESYNC_PAYLOADS = [
    "@[init f] def g : IO Unit := pure ()",
    "set_option debug.skipKernelTC true",
]

# Each of these makes Lean read an interpolated string whose braces hold the nested `"--"`,
# while a scanner that reads a plain string sees a comment start right after `"{"`.
INTERP_DESYNCS = [
    'def a := s! "{"--"}" ',
    'def a := s!/- c -/"{"--"}" ',
    'def a := f! "{"--"}" ',
    'def a := m!\n"{"--"}" ',
    'def a := foo! -- c\n"{"--"}" ',
    'def a := s!"{"--"}" ',
]


# ---------------------------------------------------------------------------------------------
# Critical 1: interpolated strings


@pytest.mark.parametrize("prefix", INTERP_DESYNCS)
def test_interpolated_string_with_prefix_gap_does_not_hide_code(prefix):
    # catches: `s! "{"--"}" #eval 1` read as a plain string then a comment, hiding the `#eval`
    assert "hash-command" in rules(prefix + "#eval IO.println 1")


@pytest.mark.parametrize("prefix", INTERP_DESYNCS)
@pytest.mark.parametrize("payload", DESYNC_PAYLOADS)
def test_interpolation_desync_cannot_hide_a_payload(prefix, payload):
    # catches: the same desync hiding an attribute or a debug option instead of a hash command
    assert rules(prefix + "\n" + payload + "\n") & {"attribute", "debug-option"}


def test_string_read_both_ways_must_agree():
    # catches: a string whose plain and interpolated readings end at different positions
    assert "lexer-ambiguity" in rules('def a := "{"--"}" #eval 1')
    assert "lexer-ambiguity" in rules('def a := s! "{"--"}" #eval 1')


def test_strings_whose_readings_agree_are_accepted():
    assert not violations('def a := "plain text"\ndef b := s! "x {1 + 1} y"\ndef c := f! "{a}"\n')
    assert not violations('def a := "x"\ndef b := s!/- c -/ "x {a} {b ++ c} y"\n')


def test_nested_quotes_inside_interpolation_are_reported_as_ambiguous():
    # the plain reading ends at the nested quote, so the two readings disagree (fail closed)
    assert "lexer-ambiguity" in rules('def b := s! "x {b ++ "q"} y"\n')


def test_banned_word_inside_interpolation_braces_is_code():
    # catches: code inside `{...}` skipped by the code-only rules
    assert "banned-token" in rules('def a := s! "{unsafeCast 1}"')
    assert "hash-command" in rules('def a := s! "{ #eval 1 }"')
    assert "attribute" in rules('def a := s! "{ @[init f] def g := 1 }"')
    assert "debug-option" in rules('def a := s! "{ set_option debug.x true }"')


def test_deep_nesting_neither_explodes_nor_crashes():
    # catches: exponential time (two readings per nested string) or a recursion crash
    deep = "def a := " + 's!"{' * 300 + "1" + '}"' * 300 + "\n#eval 1"
    assert violations(deep)
    unbalanced = 'def a := "' + '{"' * 400 + "\n#eval 1"
    assert violations(unbalanced)


# ---------------------------------------------------------------------------------------------
# Critical 2: lexical errors


@pytest.mark.parametrize(
    "text",
    [
        'def x := "\\q" -- " #eval IO.println 1',
        'def x := "\\{" #eval 1',
        'def x := "\\x1" #eval 1',
        'def x := "\\u12" #eval 1',
        'def x := "\\xZZ"',
        'def x := "a\\ b"',
        'def x := "a\\\n\n b"',
        'def x := s! "\\z {1}"',
    ],
)
def test_invalid_string_escapes_are_lexer_errors(text):
    # catches: an escape Lean rejects, after which Lean's error recovery desyncs from ours
    assert "lexer-error" in rules(text)


@pytest.mark.parametrize(
    "text",
    [
        'def x := "a\\\\b\\"c\\\'d\\ne\\tf\\rg\\x41\\u00e9"',
        'def x := "a\\\n    b"',
        'def x := s! "a \\{ b {1} \\\\ \\n"',
    ],
)
def test_valid_string_escapes_are_accepted(text):
    assert not violations(text)


@pytest.mark.parametrize(
    "text",
    [
        "def x := '\"x\ndef y := \"-- \" #eval IO.println 1",
        "def x := '",
        "def x := ''",
        "def x := '''",
        "def x := 'ab'",
        "def x := '\\q'",
        "def x := '\\u12'",
    ],
)
def test_malformed_char_literals_are_lexer_errors(text):
    # catches: `'"x` read by Lean as an error that then resumes mid-line, opening a string
    assert "lexer-error" in rules(text)


@pytest.mark.parametrize(
    "text",
    [
        "def c := 'a'",
        "def c := '\\n'",
        "def c := '\\''",
        "def c := '\\x41'",
        "def c := '\\u0041'",
        "def c := 'é'",
        "def c := '\"'",
        "def c := '\\\\'",
        "def c := '{'",
        "def f' := 1",
        "def c := '-'",
    ],
)
def test_well_formed_char_literals_are_accepted(text):
    assert not violations(text)


def test_unterminated_guillemet_is_a_lexer_error():
    # catches: `«x` swallowing the rest of the file in Lean while we read a plain name
    assert "lexer-error" in rules("def «x := 1\n#eval 1")
    assert "lexer-error" in rules("def x.«y := 1")
    assert not violations("def «a b» := 1")


def test_tab_and_lone_carriage_return_in_code_are_lexer_errors():
    # catches: whitespace Lean rejects ("tabs are not allowed", "isolated carriage returns")
    assert "lexer-error" in rules("def x :=\t1")
    assert "lexer-error" in rules("def x := 1\r#eval 1")
    assert not violations("def x := 1\r\ndef y := 2\r\n")
    assert not violations("-- a\tb\n/- \t -/ def x := 1")


# ---------------------------------------------------------------------------------------------
# Critical 3: operator runs


@pytest.mark.parametrize(
    "text",
    [
        "def p := a \\/-b\n#eval IO.println 1\n-- -/",
        'def p := a </- " -/ b',
        "def p := a +-- b\n#eval 1",
        "def p := a <-- b\n#eval 1",
        "def p := a <--b #eval 1",
        "def p := a =/-b\n#eval 1\n-/",
        "def p := a ||-- b\n#eval 1",
    ],
)
def test_operator_runs_containing_comment_starts_are_ambiguous(text):
    # catches: a symbol run in which Lean's longest-match token and a comment start overlap
    assert "lexer-ambiguity" in rules(text)


@pytest.mark.parametrize(
    "text",
    [
        "theorem t (a b : Nat) : a ≤ -b := sorry",
        "def x := a - -1",
        "theorem t (h : a = b) : b = a := h ▸ -b",
        "def x := a - 1 -- trailing",
        "def x := a /- c -/ + 1",
        "def x := f <$> g <*> h",
        "def x := a ∧ ¬ b",
        "def x := a->b",
    ],
)
def test_ordinary_operators_are_not_ambiguous(text):
    assert "lexer-ambiguity" not in rules(text)


# ---------------------------------------------------------------------------------------------
# Critical 4: doc comments


def test_doc_comment_nesting_starts_after_the_token():
    # catches: `/--/ " -/` closed by the `-/` that overlaps the opening `/--`
    assert "attribute" in rules('/--/ " -/\n@[init f] def g : IO Unit := pure ()\n-- "\n')
    assert "attribute" in rules('/-!/ " -/\n@[init f] def g : IO Unit := pure ()\n-- "\n')
    assert not violations("/-- doc -/ def x := 1\n/-! mod /- n -/ -/\n")


def test_regular_comment_still_closes_at_the_first_close():
    assert "hash-command" in rules("/-/ -/ #eval 1")
    assert not violations("/- a -/ def x := 1")


# ---------------------------------------------------------------------------------------------
# Critical 5: every desync with every payload


@pytest.mark.parametrize(
    "desync",
    [
        'def x := "\\q" -- " ',
        "def x := '\"x\ndef y := \"-- \" ",
        "def x := a \\/-b\n",
        '/--/ " -/\n',
        'def a := s! "{"--"}" ',
        "def «x := 1\n",
        "def p := a <--b ",
    ],
)
@pytest.mark.parametrize("payload", DESYNC_PAYLOADS)
def test_each_desync_with_each_payload_is_rejected(desync, payload):
    # catches: any desync that lets an attribute or a debug option through
    assert scan_text(desync + "\n" + payload + "\n")


def test_string_then_hash_command_is_still_code():
    # catches: `"--"` taken as a comment start, hiding the command after it
    assert "hash-command" in rules('def s := "--" #eval 1')
    assert "hash-command" in rules('def s := "/-" #eval 1')


# ---------------------------------------------------------------------------------------------
# Design 9.2: build-time evaluation


@pytest.mark.parametrize("word", ["native_decide", "ofReduceBool", "ofReduceNat", "reduceBool", "reduceNat"])
def test_evaluation_words_are_banned(word):
    assert "banned-token" in rules(f"theorem t : 1 = 1 := by {word}")
    assert "banned-token" in rules(f"theorem t : 1 = 1 := Lean.{word} 1")


@pytest.mark.parametrize(
    "tactic",
    [
        "decide +native",
        "decide +kernel +native",
        "decide (config := {native := true})",
        "decide (config := { kernel := true, native := true })",
        "decide +revert +native",
        "decide\n  +native",
        "decide +«native»",
    ],
)
def test_decide_with_native_config_is_banned(tactic):
    assert "banned-token" in rules(f"theorem t : 1 = 1 := by {tactic}")


@pytest.mark.parametrize(
    "tactic",
    [
        "decide",
        "decide +kernel",
        "decide (config := {kernel := true})",
        "decide -revert",
        "exact decide_eq_true rfl",
        "exact native_helper_lemma",
    ],
)
def test_decide_without_native_is_not_banned(tactic):
    assert not [v for v in violations(f"theorem t : 1 = 1 := by {tactic}") if v["rule"] == "banned-token"]
