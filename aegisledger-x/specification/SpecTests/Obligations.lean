import Aegis.Spec.Obligations

open Aegis.Spec

namespace SpecTests.Obligations

/-- A no-op engine: never stores anything. -/
def nullEngine : Engine where
  Mem := Unit
  recover _ := some ((), [])
  step _ _ _ := (.ok, [], ())

/-- An engine that rewrites a whole file on every commit. -/
def writeHog : Engine where
  Mem := Unit
  recover _ := some ((), [])
  step _ _
    | .commit _ => (.ok, [.replace 0 []], ())
    | _ => (.ok, [], ())

theorem null_not_seq : ¬ SequentialRefinement nullEngine := by
  intro hs
  have := hs [.audit]
  revert this
  decide

theorem null_not_whole : ¬ WholeSystemRefinement nullEngine := by
  intro h
  obtain ⟨res, ⟨hl, hr⟩, _⟩ := h [.op .audit]
  match res, hl, hr with
  | [b], _, hr => revert hr; cases b <;> decide

theorem null_fresh : FreshBoot nullEngine := by
  unfold FreshBoot
  decide

-- Quiescent state (after a booting op) and a recovery-born memory (fresh disk) are both bounded.
theorem hog_not_bound : ¬ CommitWriteBound writeHog := by
  intro h
  have := (h [.op (.read 0)] ⟨1, [(1, 1)]⟩ () [] rfl).1
  revert this
  decide

theorem hog_not_bound_after_boot : ¬ CommitWriteBound writeHog := by
  intro h
  have := (h [] ⟨1, [(1, 1)]⟩ () [] rfl).1
  revert this
  decide

/-- info: 'SpecTests.Obligations.null_not_seq' depends on axioms: [propext] -/
#guard_msgs in
#print axioms null_not_seq

/-- info: 'SpecTests.Obligations.null_not_whole' depends on axioms: [propext] -/
#guard_msgs in
#print axioms null_not_whole

/-- info: 'SpecTests.Obligations.null_fresh' does not depend on any axioms -/
#guard_msgs in
#print axioms null_fresh

/-- info: 'SpecTests.Obligations.hog_not_bound' depends on axioms: [propext] -/
#guard_msgs in
#print axioms hog_not_bound

/-- info: 'SpecTests.Obligations.hog_not_bound_after_boot' depends on axioms: [propext] -/
#guard_msgs in
#print axioms hog_not_bound_after_boot

end SpecTests.Obligations
