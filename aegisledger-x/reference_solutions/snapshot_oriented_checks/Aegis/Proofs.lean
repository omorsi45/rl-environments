import Aegis.Proofs.Obligations
import Aegis.Proofs.Sanity
import Aegis.Proofs.CouplingChecks

/-! Authoring overlay for engine B (snapshot-oriented): it replaces the graded `Aegis/Proofs.lean`
of `reference_solutions/snapshot_oriented` so that the `#guard` checks of `Aegis.Proofs.Sanity`
(hand-resolved histories) and `Aegis.Proofs.CouplingChecks` (the engine facts on generated
histories, and three protocol mutants) are built with the engine and its proofs. Not part of the
graded tree: the policy scan forbids `#guard`. When the graded `Aegis/Proofs.lean` of engine B
changes its imports, change them here too. -/
