import Aegis.Spec
import Aegis.Proofs.Common.AbsLemmas
import Aegis.Proofs.Kit.RunFacts
import Aegis.Proofs.Kit.Simulation

namespace Aegis.Proofs.Kit

open Aegis.Spec Aegis.Proofs.Common

variable {E : Engine}

/-- A history of `h` resolved by `res`, as seen from the start: the response list of the
concrete run is the abstract run's. -/
theorem fresh_run (S : Simulation E) (h : List Event) :
    ∃ res, res.length = h.length ∧ resps E h = (Abs.init.run (h.zip res)).1 ∧
      S.WInv (finalWorld E h) (Abs.init.run (h.zip res)).2 := by
  obtain ⟨res, hl, h1, h2⟩ := run_sim S (winv_fresh S) h
  exact ⟨res, hl, h1, h2⟩

theorem freshBoot (S : Simulation E) : FreshBoot E := by
  obtain ⟨m, rws, hrec, -⟩ := S.recover_ok _ _ S.init
  simp [FreshBoot, hrec]

theorem progress (S : Simulation E) : Progress E := by
  intro h i o hi hn
  obtain ⟨res, hl, hr, -⟩ := fresh_run S h
  have hz : (h.zip res)[i]? = some (.op o, res[i]?.getD false) := by
    rw [zip_getElem?_of_length hl, hi]
    have : i < res.length := by
      have := (List.getElem?_eq_some_iff.1 hi).1
      omega
    simp [List.getElem?_eq_getElem this]
  rw [hr, absRun_getElem?_of hz, absEvent_op_some] at hn
  simp at hn

theorem restartRefinement (S : Simulation E) : RestartRefinement E := by
  intro h hn
  refine ⟨by simp, ?_⟩
  exact run_noCrash_det S (winv_fresh S) h hn

theorem sequentialRefinement (S : Simulation E) : SequentialRefinement E := by
  intro os
  have := restartRefinement S (os.map Event.op) (by simp [NoCrash, Event.isCrash])
  simpa using this

theorem wholeSystemRefinement (S : Simulation E) : WholeSystemRefinement E := by
  intro h
  obtain ⟨res, hl, hr, hw⟩ := fresh_run S h
  refine ⟨res, ⟨hl, hr⟩, fun hm => ?_⟩
  unfold Simulation.WInv at hw
  obtain ⟨m, hm'⟩ := Option.isSome_iff_exists.1 hm
  rw [hm'] at hw
  exact S.faithful _ _ _ hw

theorem singleCrashRefinement (S : Simulation E) : SingleCrashRefinement E := by
  intro h _
  obtain ⟨res, hm, -⟩ := wholeSystemRefinement S h
  exact ⟨res, hm⟩

theorem commitWriteBound (S : Simulation E) : CommitWriteBound E := by
  intro h t m rws hb
  obtain ⟨res, -, -, hw⟩ := fresh_run S h
  obtain ⟨m', rws', hb', hq, -⟩ := boot_spec S hw
  rw [hb] at hb'
  obtain ⟨rfl, rfl⟩ := Prod.mk.inj (Option.some.inj hb')
  exact S.bound _ _ _ t hq

/-- info: 'Aegis.Proofs.Kit.freshBoot' depends on axioms: [propext] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.freshBoot

/-- info: 'Aegis.Proofs.Kit.progress' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.progress

/-- info: 'Aegis.Proofs.Kit.sequentialRefinement' depends on axioms: [propext, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.sequentialRefinement

/-- info: 'Aegis.Proofs.Kit.restartRefinement' depends on axioms: [propext, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.restartRefinement

/-- info: 'Aegis.Proofs.Kit.singleCrashRefinement' depends on axioms: [propext, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.singleCrashRefinement

/-- info: 'Aegis.Proofs.Kit.wholeSystemRefinement' depends on axioms: [propext, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.wholeSystemRefinement

/-- info: 'Aegis.Proofs.Kit.commitWriteBound' depends on axioms: [propext, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.commitWriteBound

end Aegis.Proofs.Kit
