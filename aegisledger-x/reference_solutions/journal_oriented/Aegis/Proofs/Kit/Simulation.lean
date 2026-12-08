import Aegis.Spec
import Aegis.Proofs.Common.AbsLemmas
import Aegis.Proofs.Kit.RunFacts

/-! The generic crash-refinement simulation kit. A `Simulation E` packages a quiescent
invariant `QInv` (the engine is booted in memory) and a crash invariant `CInv` (only the
disk is known) relating an engine `E` to the abstract model `Abs`. From it, every single
event and every whole event history of the concrete system (`World.run`) is matched by the
abstract model (`Abs.run`) under some crash resolution. Engine-agnostic. -/

namespace Aegis.Proofs.Kit

open Aegis.Spec Aegis.Proofs.Common

variable {E : Engine}

structure Simulation (E : Engine) where
  /-- Disk and memory of a running engine against the abstract state. -/
  QInv : Disk → E.Mem → Abs → Prop
  /-- Disk alone, as found after a crash or a restart. -/
  CInv : Disk → Abs → Prop
  init : CInv Disk.empty Abs.init
  quiesce : ∀ d m a, QInv d m a → CInv d a
  recover_ok : ∀ d a, CInv d a → ∃ m rws, E.recover d = some (m, rws) ∧
    QInv (d.applyAll rws) m a ∧ ∀ k b, CInv (d.crash rws k b) a
  step_ok : ∀ d m a o, QInv d m a →
    (E.step d m o).1 = (a.step o).1 ∧
    QInv (d.applyAll (E.step d m o).2.1) (E.step d m o).2.2 (a.step o).2 ∧
    ∀ k b, CInv (d.crash (E.step d m o).2.1 k b) a ∨
      CInv (d.crash (E.step d m o).2.1 k b) (a.step o).2
  faithful : ∀ d m a, QInv d m a → Faithful d a
  bound : ∀ d m a t, QInv d m a →
    (E.step d m (.commit t)).2.1.all Write.isAppend = true ∧
    writeWeight (E.step d m (.commit t)).2.1 ≤ t.writes.length + 3

/-- The world invariant: the quiescent invariant when the engine is in memory, else the
crash invariant. -/
def Simulation.WInv (S : Simulation E) (w : World E) (a : Abs) : Prop :=
  match w.mem with
  | some m => S.QInv w.disk m a
  | none => S.CInv w.disk a

theorem winv_fresh (S : Simulation E) : S.WInv (World.fresh E) Abs.init :=
  S.init

theorem winv_cinv (S : Simulation E) {w : World E} {a : Abs} (hw : S.WInv w a) :
    S.CInv w.disk a := by
  unfold Simulation.WInv at hw
  cases hm : w.mem with
  | none => rw [hm] at hw; exact hw
  | some m => rw [hm] at hw; exact S.quiesce _ _ _ hw

/-- Whatever the memory state, booting the world succeeds in a state matching `a`, and a
crash during the boot's own recovery writes leaves a disk satisfying the crash invariant. -/
theorem boot_spec (S : Simulation E) {w : World E} {a : Abs} (hw : S.WInv w a) :
    ∃ m rws, w.boot = some (m, rws) ∧ S.QInv (w.disk.applyAll rws) m a ∧
      ∀ k b, S.CInv (w.disk.crash rws k b) a := by
  unfold Simulation.WInv at hw
  cases hm : w.mem with
  | some m =>
    rw [hm] at hw
    refine ⟨m, [], by simp [World.boot, hm], hw, fun k b => ?_⟩
    rw [disk_crash_nil]
    exact S.quiesce _ _ _ hw
  | none =>
    rw [hm] at hw
    obtain ⟨m, rws, hrec, hq, hc⟩ := S.recover_ok _ _ hw
    exact ⟨m, rws, by simp [World.boot, hm, hrec], hq, hc⟩

theorem event_sim (S : Simulation E) {w : World E} {a : Abs} (hw : S.WInv w a) (e : Event) :
    ∃ b, (w.event e).1 = (a.event e b).1 ∧ S.WInv (w.event e).2 (a.event e b).2 := by
  cases e with
  | op o =>
    obtain ⟨m, rws, hb, hq, -⟩ := boot_spec S hw
    obtain ⟨hr, hq', -⟩ := S.step_ok _ m a o hq
    refine ⟨false, ?_, ?_⟩
    · simp only [World.event, hb, Abs.event, hr]
    · simp only [World.event, hb, Abs.event]
      exact hq'
  | crash o k tb =>
    obtain ⟨m, rws, hb, hq, hc⟩ := boot_spec S hw
    obtain ⟨-, -, hcr⟩ := S.step_ok _ m a o hq
    by_cases hk : k < rws.length
    · refine ⟨false, ?_, ?_⟩
      · simp only [World.event, hb, Abs.event]
      · simp only [World.event, hb, Abs.event, Simulation.WInv]
        simp only [Bool.false_eq_true, ↓reduceIte]
        rw [disk_crash_append]
        simp only [hk, ↓reduceIte]
        exact hc k tb
    · rcases hcr (k - rws.length) tb with h | h
      · refine ⟨false, ?_, ?_⟩
        · simp only [World.event, hb, Abs.event]
        · simp only [World.event, hb, Abs.event, Simulation.WInv]
          simp only [Bool.false_eq_true, ↓reduceIte]
          rw [disk_crash_append]
          simp only [hk, ↓reduceIte]
          exact h
      · refine ⟨true, ?_, ?_⟩
        · simp only [World.event, hb, Abs.event]
        · simp only [World.event, hb, Abs.event, Simulation.WInv]
          simp only [↓reduceIte]
          rw [disk_crash_append]
          simp only [hk, ↓reduceIte]
          exact h
  | restart =>
    refine ⟨false, rfl, ?_⟩
    simp only [World.event, Abs.event, Simulation.WInv]
    exact winv_cinv S hw

theorem run_sim (S : Simulation E) {w : World E} {a : Abs} (hw : S.WInv w a)
    (h : List Event) :
    ∃ res, res.length = h.length ∧ (w.run h).1 = (a.run (h.zip res)).1 ∧
      S.WInv (w.run h).2 (a.run (h.zip res)).2 := by
  induction h generalizing w a with
  | nil => exact ⟨[], rfl, by simp [World.run, Abs.run], by simpa [World.run, Abs.run] using hw⟩
  | cons e es ih =>
    obtain ⟨b, h1, h2⟩ := event_sim S hw e
    obtain ⟨res, hl, h3, h4⟩ := ih h2
    refine ⟨b :: res, by simp [hl], ?_, ?_⟩
    · simp only [World.run, List.zip_cons_cons, Abs.run, h1, h3]
    · simp only [World.run, List.zip_cons_cons, Abs.run]
      exact h4

theorem run_noCrash_det (S : Simulation E) {w : World E} {a : Abs} (hw : S.WInv w a)
    (g : List Event) (hg : NoCrash g) :
    (w.run g).1 = (a.run (g.zip (List.replicate g.length false))).1 := by
  obtain ⟨res, hl, h1, -⟩ := run_sim S hw g
  rw [h1, absRun_noCrash a g hg res (by omega)]

theorem world_run_length (w : World E) (h : List Event) : (w.run h).1.length = h.length := by
  induction h generalizing w with
  | nil => simp [World.run]
  | cons e es ih => simp [World.run, ih]

theorem resps_append_cons_getElem (E : Engine) (h : List Event) (e : Event)
    (g : List Event) :
    (resps E (h ++ [e]))[h.length]? = (resps E (h ++ e :: g))[h.length]? := by
  have hl := world_run_length (World.fresh E) h
  unfold resps
  rw [World.run_append, World.run_append]
  rw [List.getElem?_append_right (by omega), List.getElem?_append_right (by omega)]
  rw [hl, Nat.sub_self]
  simp [World.run]


/-- info: 'Aegis.Proofs.Kit.event_sim' depends on axioms: [propext, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.event_sim

/-- info: 'Aegis.Proofs.Kit.run_sim' depends on axioms: [propext, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.run_sim

/-- info: 'Aegis.Proofs.Kit.run_noCrash_det' depends on axioms: [propext, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.run_noCrash_det

end Aegis.Proofs.Kit
