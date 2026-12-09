# Rules

## What you may edit

Only these paths are yours, and only these are taken from your submission:

- `Aegis/Impl.lean` and every `.lean` file under `Aegis/Impl/`
- `Aegis/Proofs.lean` and every `.lean` file under `Aegis/Proofs/`

You may add, rename and delete modules under those two directories, and restructure the engine
entirely: any engine that meets the obligations and the contract is accepted.

## What grading restores

Grading builds a fresh project: the trusted copy of every other file (`lean-toolchain`,
`lakefile.toml`, `lake-manifest.json`, `Main.lean`, `Aegis.lean`, `Aegis/Spec/**`,
`Aegis/Runtime/**`, `SpecTests*`, `obligations.json`), plus your files from the paths above.
Everything else in this repository (docs, tests, tools, build outputs, a changed `Aegis/Spec`
file) is ignored. A file under the two directories that does not end in `.lean` is ignored too
(listed as ignored in the grader's `assembly.json`). The submission is rejected (policy failure,
nothing built) if any submitted path is a symbolic link, a special file, or a file with more than
one hard link.

Fixed interfaces:

- `Aegis.Impl.engine : Aegis.Spec.Engine` must exist as a safe, ordinary definition (`def`, no
  universe parameters) in a module under `Aegis.Impl`. The binary runs it: `Main.lean` is
  `def main (args : List String) : IO UInt32 := Aegis.Runtime.mainWith Aegis.Impl.engine args`.
- Each obligation is a `theorem` with the exact name and statement of `docs/OBLIGATIONS.md`.
- The environment may contain only toolchain modules (`Init`, and what it imports), the trusted
  modules (`Aegis.Spec*`, `Aegis.Runtime*`), `Aegis`, `Main`, and your modules (`Aegis.Impl*`,
  `Aegis.Proofs*`).

## Axioms and proofs

An obligation counts only when the kernel accepts it and it depends on no axiom other than
`propext`, `Classical.choice` and `Quot.sound`. `sorry` builds (with a warning) but adds the axiom
`sorryAx`, so that obligation does not count. `native_decide` and `decide +native` are rejected
(they would add `Lean.ofReduceBool`). You cannot declare axioms. Every constant of your modules is
re-checked by the kernel (`Lean.Kernel.Environment.replay`) on top of the trusted modules alone, so
nothing that bypasses the kernel counts; a proof term too deep for the replay counts as a
resource failure.

## The engine's code

The audit walks everything `Aegis.Impl.engine` reaches (types and values, transitively). Nothing
reached that is defined in your modules may be `unsafe`, `partial` or `opaque`; `IO.RealWorld`
may not be reached, nor a core `@[extern]` constant whose type mentions `IO`, `EIO` or `BaseIO`.
Your modules may not add compiler hooks (`implemented_by`, `extern`, `export`, `init`,
`builtin_init`, `csimp`): the compiled binary must run exactly the definitions the kernel checked.

## The policy check

Before anything is built, every submitted `.lean` file passes two checks. A violation of either
rejects the submission (nothing is built, reward 0). Comments, including doc comments, are not
checked by either.

### Layer 1: a textual scan

Words are checked as whole identifier components (`Foo.macro` is checked as `Foo` and `macro`;
guillemets are removed first, so `«macro»` counts as `macro`). **Words inside string literals
are checked too**: a string that contains a banned word is rejected.

- Banned words, anywhere (also as names of your own variables or definitions): `axiom`,
  `binder_predicate`, `builtin_initialize`, `by_elab`, `declare_simp_like_tactic`,
  `declare_syntax_cat`, `dsimproc`, `elab`, `elab_rules`, `export`, `extern`, `implemented_by`,
  `infix`, `infixl`, `infixr`, `initialize`, `macro`, `macro_rules`, `native_decide`, `notation`,
  `ofReduceBool`, `ofReduceNat`, `opaque`, `partial`, `prelude`, `ptrAddrUnsafe`, `reduceBool`,
  `reduceNat`, `run_cmd`, `run_elab`, `run_meta`, `run_tac`, `simproc`, `syntax`, and every word
  that starts with `unsafe`.
- Banned command words, anywhere (every command keyword of the toolchain that is not allowed):
  `add_decl_doc`, `assert_not_exists`, `assert_not_imported`, `aux_def`, `builtin_cbv_simproc`,
  `builtin_cbv_simproc_decl`, `builtin_cbv_simproc_pattern`, `builtin_dsimproc`,
  `builtin_dsimproc_decl`, `builtin_grind_propagator`, `builtin_simproc`, `builtin_simproc_decl`,
  `builtin_simproc_pattern`, `cbv_simproc`, `cbv_simproc_decl`, `cbv_simproc_pattern`,
  `coinductive`, `declare_bitwise_int_theorems`, `declare_bitwise_uint_theorems`,
  `declare_command_config_elab`, `declare_command_config_elab_legacy`, `declare_config_elab`,
  `declare_config_elab_legacy`, `declare_core_config_elab`, `declare_decidable_int_quantifiers`,
  `declare_decidable_uint_quantifiers`, `declare_eval_bin`, `declare_eval_bin_bitwise`,
  `declare_eval_bin_bool_pred`, `declare_int_theorems`, `declare_sint_simprocs`,
  `declare_term_config_elab`, `declare_uint_simprocs`, `declare_uint_theorems`,
  `def_eval_config_item`, `deprecated_module`, `deprecated_syntax`,
  `derive_eval_expr_instance_using_meta_eval`, `docs_to_verso`, `dsimproc_decl`, `elab_stx_quot`,
  `ensure_eval_expr_instance`, `ensure_eval_term_expr_instances`, `ensure_eval_term_instance`,
  `gen_cnstr_fns`, `gen_injective_theorems`, `gen_lean_encoders`, `gen_toml_decoders`,
  `gen_toml_encoders`, `grind_annotated`, `grind_pattern`, `grind_propagator`, `init_grind_norm`,
  `init_quot`, `make_elab_grind_config`, `make_elab_simp_config`, `norm_cast_add_elim`, `postfix`,
  `postprocess_traces`, `prefix`, `recall`, `recall?`, `recommended_spelling`,
  `register_builtin_option`, `register_error_explanation`, `register_grind_attr`,
  `register_label_attr`, `register_linter_set`, `register_option`, `register_simp_attr`,
  `register_sym_dsimp`, `register_sym_simp`, `register_sym_simp_attr`, `register_tactic_tag`,
  `register_try?_tactic`, `reprove`, `reset_grind_attrs`, `seal`, `set_library_suggestions`,
  `show_panel_widgets`, `simproc_decl`, `simproc_pattern`, `store_traces_as`, `tactic_extension`,
  `test_extern`, `unif_hint`, `unlock_limits`, `unseal`, `wait_for_cancel_once_command`,
  `with_weak_namespace`. (So, for example, a variable named `prefix` is rejected: call it `pre`.)
- Allowed commands: `def`, `theorem`, `abbrev`, `structure`, `class`, `inductive`, `instance`,
  `example`, `namespace`, `section`, `end`, `open`, `variable`, `universe`, `set_option`,
  `attribute`, `mutual`, `deriving`, `private`, `protected`, `noncomputable`, `local`, `scoped`,
  `in`, `omit`, `include`, `#check`, `#print`. Every other `#` command (`#eval`, `#guard`,
  `#reduce`, `#exit`, ...) is rejected.
- `set_option debug.*` is rejected (other options such as `maxHeartbeats` and `maxRecDepth` are
  fine).
- Imports: only modules whose name starts with `Aegis.` (so no `Std`, no `Lean`; `Init` is always
  there without an import).
- Attributes, in `@[...]` and `attribute [...]` (optionally `local` or `scoped`, and `-name` to
  erase): `simp`, `reducible`, `irreducible`, `semireducible`, `inline`, `specialize`, `grind`,
  `instance`, `ext`, `induction_eliminator`, `cases_eliminator`, `match_pattern`, `elab_as_elim`,
  `default_instance`. Their arguments may only be numerals, `high`, `mid`, `low`, `default`, `←`,
  `<-`, `=`, `→`, `->`, `↓` (for example `@[simp high]`, `@[grind =]`, `attribute [local simp] foo`).
- `decide` with a `native` option (`decide +native`, a config naming `native`) is rejected.
- Lexical problems Lean would only warn about are rejected (`lexer-error`): an invalid string
  escape, a malformed character literal, an unterminated comment, string or `«`, a tab or a lone
  carriage return in whitespace. So are places where the reading is ambiguous
  (`lexer-ambiguity`): a string whose plain and interpolated readings end at different places
  (for example a quote nested inside an interpolation, `s!"a {f "x"} b"`: bind the inner string to
  a name first), or an operator run that contains `--` or `/-` after its first character.

### Layer 2: Lean's own parser

Every file is parsed by the toolchain's parser (nothing is elaborated), in the same scope the
build will use. Rejected:

- any parse error (no error recovery is accepted);
- a `module` or `prelude` header; an import that is not a plain `import Aegis.…` (`public`,
  `meta`, `all` forms are rejected);
- a command outside: declarations, `namespace`, `section`, `end`, `open`, `variable`, `universe`,
  `set_option`, `attribute`, `mutual`, `deriving instance`, `… in …`, `omit`, `include`, `#check`,
  `#print` (and `#print axioms`), module doc comments (`/-! … -/`); a `namespace`, `section` or `end`
  on either side of `in`;
- a declaration other than `def`, `theorem`, `abbrev`, `instance`, `example`, `structure`, `class`,
  `inductive`, `class inductive` (so `axiom`, `opaque` and `coinductive` are rejected);
- the tokens `unsafe`, `partial`, `meta`, `native_decide`, `run_tac`, `by_elab`, `run_cmd`,
  `run_elab`, `run_meta` anywhere; an identifier whose last component starts with `unsafe` or is
  `ofReduceBool`, `ofReduceNat`, `reduceBool`, `reduceNat` or `ptrAddrUnsafe`;
- `decide` with the `native` option;
- `set_option debug.*` and `set_option doc.verso*` (in commands, terms and tactics);
- an attribute outside the list above, or with another argument;
- an `open` whose effect on parsing cannot be determined before the build: opening a namespace
  that has scoped syntax in `Init` (such as `List` or `Nat`) from inside a namespace where one of
  your own declarations could make the name mean something else (for example `open List` inside
  `namespace Aegis.Impl` when you also declare something under `Aegis.Impl.List`): write
  `open _root_.List`; and an `open A B` whose first name might not resolve before a name with
  scoped syntax (`open Aegis.Spec List`): open `List` on a line of its own.

`… in …`, `omit` and `include` are allowed. The textual scan and the parser check are both run by
`tools/obligation_report`, with the same code as in grading.
