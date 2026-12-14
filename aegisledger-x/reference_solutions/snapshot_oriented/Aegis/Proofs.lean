import Aegis.Proofs.Obligations

/-! Proofs of the 17 obligations for engine B (snapshot-oriented): the theorems
`Aegis.Proofs.o01_fresh_boot` to `Aegis.Proofs.o17_commit_write_bound` in `Aegis.Proofs.Obligations`.

Route (`Aegis/Proofs/SnapshotB/`): `AbsRun` (the abstract run alone), `Coupling` (a coupling of
engine worlds and abstract states, and the simulation over every history), `Derive` (the 17
obligations from any coupling), `Rel` (engine B's relations), `Lemmas`, `OpsLemmas` and
`CompactLemmas` (structural lemmas), `EngineFacts` (the engine-level facts about the relations),
`Instance` (engine B's coupling). -/
