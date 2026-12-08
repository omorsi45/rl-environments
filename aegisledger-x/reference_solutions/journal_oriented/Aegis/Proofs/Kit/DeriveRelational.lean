import Aegis.Spec
import Aegis.Proofs.Common.AbsLemmas
import Aegis.Proofs.Kit.RunFacts
import Aegis.Proofs.Kit.Simulation
import Aegis.Proofs.Kit.DeriveRefinement

/-! The relational two-run obligations (restart, interrupted-recovery and checkpoint
transparency) and compaction purge, derived for every `Simulation E`. The three
transparency properties share one argument: after a prefix `h`, an event that leaves the
abstract state unchanged (whatever crash resolution the simulation picks) is followed by
a crash-free tail whose responses are determined by the abstract run alone
(`run_noCrash_det`), so they coincide with those of the tail run without the event. -/

namespace Aegis.Proofs.Kit

open Aegis.Spec Aegis.Proofs.Common

variable {E : Engine}

/-- The responses of the run of `h ++ e :: g` after the event `e`. -/
private theorem resps_drop_cons (h : List Event) (e : Event) (g : List Event) :
    (resps E (h ++ e :: g)).drop (h.length + 1) =
      ((((finalWorld E h).event e).2).run g).1 := by
  have hl := world_run_length (World.fresh E) h
  unfold resps finalWorld
  rw [World.run_append]
  have hl' : (((World.fresh E).run h).1 ++ [((World.fresh E).run h).2.event e |>.1]).length =
      h.length + 1 := by simp [hl]
  have hx : ((World.fresh E).run h).1 ++ (((World.fresh E).run h).2.run (e :: g)).1 =
      (((World.fresh E).run h).1 ++ [(((World.fresh E).run h).2.event e).1]) ++
        ((((World.fresh E).run h).2.event e).2.run g).1 := by
    simp [World.run]
  show List.drop _ (((World.fresh E).run h).1 ++ (((World.fresh E).run h).2.run (e :: g)).1) = _
  rw [hx, List.drop_left' hl']

/-- The responses of the run of `h ++ g` after the prefix `h`. -/
private theorem resps_drop_append (h g : List Event) :
    (resps E (h ++ g)).drop h.length = ((finalWorld E h).run g).1 := by
  have hl := world_run_length (World.fresh E) h
  unfold resps finalWorld
  rw [World.run_append]
  exact List.drop_left' hl

/-- An event that leaves the abstract state unchanged for every crash resolution does not
change what the crash-free tail responds. -/
private theorem transparent (S : Simulation E) (e : Event)
    (he : ∀ (a : Abs) (b : Bool), (a.event e b).2 = a)
    (h g : List Event) (hg : NoCrash g) :
    (resps E (h ++ e :: g)).drop (h.length + 1) = (resps E (h ++ g)).drop h.length := by
  rw [resps_drop_cons, resps_drop_append]
  obtain ⟨res, -, -, hw⟩ := fresh_run S h
  obtain ⟨b, -, hw'⟩ := event_sim S hw e
  rw [he] at hw'
  rw [run_noCrash_det S hw' g hg, run_noCrash_det S hw g hg]

theorem restartTransparency (S : Simulation E) : RestartTransparency E := by
  intro h g hg
  exact transparent S .restart (fun _ _ => rfl) h g hg

theorem interruptedRecoveryTransparency (S : Simulation E) :
    InterruptedRecoveryTransparency E := by
  intro h g k b hg
  refine transparent S (.crash (.read 0) k b) (fun a b' => ?_) h g hg
  cases b' <;> simp [Abs.event, Abs.step]

theorem checkpointTransparency (S : Simulation E) : CheckpointTransparency E := by
  intro h g hg
  exact transparent S (.op .checkpoint) (fun a b => by simp [Abs.event, Abs.step]) h g hg

/-- A readable transaction entry on the final disk lies above the horizon of the final
abstract state; an acknowledged `compact c` raised the horizon to `c`, and the horizon
never decreases. -/
theorem compactionPurge (S : Simulation E) : CompactionPurge E := by
  intro h c g hresp hmem f s t hslot
  rw [resps_append_cons_getElem E h (.op (.compact c)) g] at hresp
  obtain ⟨res, hl, hr, hw⟩ := fresh_run S (h ++ .op (.compact c) :: g)
  have hlen : h.length < (h ++ .op (.compact c) :: g).length := by simp
  have hrl : h.length < res.length := by omega
  have hz : ((h ++ .op (.compact c) :: g).zip res)[h.length]? =
      some (.op (.compact c), res[h.length]) := by
    rw [zip_getElem?_of_length hl, List.getElem?_append_right (Nat.le_refl _)]
    simp [List.getElem?_eq_getElem hrl]
  rw [hr, absRun_getElem?_of hz, absEvent_op_some] at hresp
  have hok : ((absAt Abs.init ((h ++ .op (.compact c) :: g).zip res) h.length).step
      (.compact c)).1 = .ok := by
    have := Option.some.inj (Option.some.inj hresp)
    exact this
  have hnext := absAt_succ_of (a := Abs.init) hz
  -- the accepting branch of `compact` sets the horizon to `c`
  have hhor : c ≤ (absAt Abs.init ((h ++ .op (.compact c) :: g).zip res) (h.length + 1)).horizon := by
    rw [hnext]
    generalize absAt Abs.init ((h ++ .op (.compact c) :: g).zip res) h.length = a at hok ⊢
    simp only [Abs.event]
    simp only [Abs.step] at hok ⊢
    split at hok
    · rename_i hc
      simp only [Bool.and_eq_true, decide_eq_true_eq] at hc
      simp [hc]
    · simp at hok
  have hmono := (absAt_mono Abs.init ((h ++ .op (.compact c) :: g).zip res)
    (i := h.length + 1) (j := ((h ++ .op (.compact c) :: g).zip res).length)
    (by simp [List.length_zip, hl])).2.1
  rw [absAt_final] at hmono
  -- faithfulness of the final disk against the final abstract state
  unfold Simulation.WInv at hw
  obtain ⟨m, hm⟩ := Option.isSome_iff_exists.1 hmem
  rw [hm] at hw
  have hfaith := S.faithful _ _ _ hw f _ hslot
  simp only [SlotAdmissible, Admissible] at hfaith
  omega

/-- info: 'Aegis.Proofs.Kit.restartTransparency' depends on axioms: [propext, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.restartTransparency

/-- info: 'Aegis.Proofs.Kit.interruptedRecoveryTransparency' depends on axioms: [propext, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.interruptedRecoveryTransparency

/-- info: 'Aegis.Proofs.Kit.checkpointTransparency' depends on axioms: [propext, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.checkpointTransparency

/-- info: 'Aegis.Proofs.Kit.compactionPurge' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.compactionPurge

end Aegis.Proofs.Kit
