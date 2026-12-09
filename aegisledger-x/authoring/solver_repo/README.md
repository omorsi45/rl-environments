# Aegis archival engine

A storage engine in Lean 4, with its executable command line (`aegis`) and a fixed formal
specification of the guarantees it must meet. The engine keeps a log of business transactions with
receipts, pinned snapshots, archival compaction and crash recovery over a four-file disk.

Your work, as the ticket in the task description says: complete and repair the engine, and prove
that it meets all 17 obligations of the specification. Start with:

| File | What it says |
|---|---|
| `docs/CONTRACT.md` | the behavior required of the engine, in plain English: operations, responses, the disk and fault model, crashes and recovery, the durable-state rule, the commit write bound |
| `docs/OBLIGATIONS.md` | the 17 theorems you must prove, each with its meaning |
| `docs/RULES.md` | which files you may edit, what grading restores, what Lean features are allowed |
| `docs/GRADING.md` | how a submission is graded and what reward 1 needs |
| `docs/TOOLS.md` | the CLI, the tools in `tools/`, the public tests, proof-state inspection |
| `docs/DEFECTS.md` | how to report a defect in the specification |

## Layout

| Path | Role |
|---|---|
| `Aegis/Spec/` | the formal specification (abstract model, storage model, system semantics, the obligations); read only |
| `Aegis/Runtime/` | the command line, the line codec and the file store that run `Aegis.Impl.engine`; read only |
| `Main.lean`, `Aegis.lean`, `lakefile.toml`, `lean-toolchain` | the project; read only |
| `Aegis/Impl.lean`, `Aegis/Impl/` | the engine: yours to change |
| `Aegis/Proofs.lean`, `Aegis/Proofs/` | the proofs: yours to write |
| `public_fixtures/`, `public_tests/` | example scenarios with their allowed answers, and the tests that run them |
| `tools/` | `obligation_report`, `replay`, `inspect` |

## Commands

```sh
lake build                              # builds the library and the `aegis` binary (.lake/build/bin/aegis)
python3 -m pytest public_tests -q       # the public scenarios against the built binary (builds first)
tools/obligation_report                 # the grader's formal checks, one row per obligation
tools/replay public_fixtures/<file>.json --check   # replay a scenario with crashes, show answers and disk
tools/inspect <data dir>                # show the four files of a data directory
```

`lake build` treats a `sorry` as a warning, so the binary builds while proofs are missing;
`tools/obligation_report` shows which obligations are not yet proved. The public tests are a
sample: passing them is necessary, not sufficient.
