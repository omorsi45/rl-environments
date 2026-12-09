# Aegis archival engine: complete the implementation and its certification

The Aegis archival engine in `/app/aegis` keeps versioned business records: committed
transactions with receipts, pinned snapshots that can be read later, archival compaction that
reclaims storage, and recovery after interrupted execution. It is written in Lean 4 and runs as
the `aegis` command line.

The engine is being modernized. It handles ordinary sequential operations, but it does not yet
meet the full documented operating model: existing records and acknowledged transactions must be
preserved across snapshots, compaction, interrupted execution and interrupted recovery, and the
engine must keep operating correctly afterwards. The required behavior is specified in plain
English in `docs/CONTRACT.md` and formally, as 17 obligations about the engine, in `Aegis/Spec/`
(listed with their meaning in `docs/OBLIGATIONS.md`).

Complete and repair the engine, and prove in Lean that it satisfies all 17 obligations. You may
change the engine's algorithms, data layout and internal representations, and add any helper
definitions and lemmas, as long as the specification and the public interfaces stay unchanged.

Edit only `Aegis/Impl.lean`, `Aegis/Impl/`, `Aegis/Proofs.lean` and `Aegis/Proofs/` (`.lean`
files); every other file is restored from a trusted copy when your work is graded. The theorems in
`Aegis/Proofs.lean` must keep their names and statements, and `Aegis.Impl.engine` stays the
engine that the binary runs.

The result is accepted (reward 1) only if the project builds, passes the source policy, every
obligation is proved (no `sorry`, no axioms beyond `propext`, `Classical.choice` and
`Quot.sound`), and the compiled engine passes the hidden behavioral tests of the contract; there
is no partial credit.

Read `README.md` and the files in `docs/`: `RULES.md` (allowed files and Lean features),
`GRADING.md` (how grading works), `TOOLS.md` (`tools/obligation_report`, `tools/replay`,
`tools/inspect`, the public tests) and `DEFECTS.md` (reporting a defect in the specification).
Everything you need is installed; there is no network access.
