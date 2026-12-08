import Aegis.Proofs.SnapshotB.AbsRun

/-! Engine B proof framework, layer 2: a coupling between the worlds of an engine and abstract
states, and the whole-history simulation it gives.

A `Coupling E` is a pair of relations, `live d m a` (memory `m` is up over disk `d`, both
representing `a`) and `down d a` (no memory; disk `d` recovers to `a`), with one field per kind
of world transition:

* `down_empty`: the empty disk is `down` for `Abs.init`;
* `recover`: a `down` disk recovers, and after the recovery writes the result is `live`;
* `recover_cut`: a crash during the recovery writes leaves a `down` disk for the same state;
* `restart`: a `live` disk is `down` (quiescent disks recover);
* `step`: an operation answers like `Abs.step` and stays `live` for the abstract successor;
* `step_cut`: a crash at any cut of an operation's writes leaves a `down` disk for the state
  before or the state after the operation;
* `faithful`: a `live` disk is `Faithful` (durable-state faithfulness);
* `commit_bound`: from a `live` world a commit writes only appends, of bounded weight.

Nothing here is specific to engine B; the B instance is `SnapshotB.coupling`. -/

namespace Aegis.Proofs.SnapshotB

open Aegis.Spec Aegis.Proofs.Common

structure Coupling (E : Engine) where
  live : Disk → E.Mem → Abs → Prop
  down : Disk → Abs → Prop
  down_empty : down Disk.empty Abs.init
  recover : ∀ {d : Disk} {a : Abs}, down d a →
    ∃ m rws, E.recover d = some (m, rws) ∧ live (d.applyAll rws) m a
  recover_cut : ∀ {d : Disk} {a : Abs} {m : E.Mem} {rws : List Write} (k : Nat) (b : Bool),
    down d a → E.recover d = some (m, rws) → k < rws.length → down (d.crash rws k b) a
  restart : ∀ {d : Disk} {m : E.Mem} {a : Abs}, live d m a → down d a
  step : ∀ {d : Disk} {m : E.Mem} {a : Abs} (o : Op), live d m a →
    (E.step d m o).1 = (a.step o).1 ∧
      live (d.applyAll (E.step d m o).2.1) (E.step d m o).2.2 (a.step o).2
  step_cut : ∀ {d : Disk} {m : E.Mem} {a : Abs} (o : Op) (k : Nat) (b : Bool), live d m a →
    ∃ applied : Bool, down (d.crash (E.step d m o).2.1 k b) (if applied then (a.step o).2 else a)
  faithful : ∀ {d : Disk} {m : E.Mem} {a : Abs}, live d m a → Faithful d a
  commit_bound : ∀ {d : Disk} {m : E.Mem} {a : Abs} (t : Txn), live d m a →
    (E.step d m (.commit t)).2.1.all Write.isAppend = true ∧
      writeWeight (E.step d m (.commit t)).2.1 ≤ t.writes.length + 3

namespace Coupling

variable {E : Engine} (C : Coupling E)

/-- The coupling on worlds: `live` when the memory is up, `down` when it is not. -/
def Holds (w : World E) (a : Abs) : Prop :=
  match w.mem with
  | some m => C.live w.disk m a
  | none => C.down w.disk a

theorem holds_fresh : C.Holds (World.fresh E) Abs.init := C.down_empty

theorem holds_live {w : World E} {a : Abs} {m : E.Mem} (hw : w.mem = some m)
    (h : C.Holds w a) : C.live w.disk m a := by
  unfold Holds at h
  rw [hw] at h
  exact h

theorem holds_down {w : World E} {a : Abs} (hw : w.mem = none) (h : C.Holds w a) :
    C.down w.disk a := by
  unfold Holds at h
  rw [hw] at h
  exact h

/-- A coupled world boots, and the booted memory is `live` over the disk after the boot writes. -/
theorem holds_boot {w : World E} {a : Abs} (h : C.Holds w a) :
    ∃ m rws, w.boot = some (m, rws) ∧ C.live (w.disk.applyAll rws) m a := by
  cases hw : w.mem with
  | some m =>
    refine ⟨m, [], by simp [World.boot, hw], ?_⟩
    simpa [Disk.applyAll] using C.holds_live hw h
  | none =>
    obtain ⟨m, rws, hr, hl⟩ := C.recover (C.holds_down hw h)
    exact ⟨m, rws, by simp [World.boot, hw, hr], hl⟩

theorem holds_op {w : World E} {a : Abs} (o : Op) (h : C.Holds w a) :
    (w.event (.op o)).1 = some (a.step o).1 ∧ C.Holds (w.event (.op o)).2 (a.step o).2 := by
  obtain ⟨m, rws, hb, hl⟩ := C.holds_boot h
  obtain ⟨h1, h2⟩ := C.step o hl
  simp only [World.event, hb]
  exact ⟨by rw [h1], h2⟩

theorem holds_restart {w : World E} {a : Abs} (h : C.Holds w a) :
    C.Holds (w.event .restart).2 a := by
  show C.down w.disk a
  cases hw : w.mem with
  | some m => exact C.restart (C.holds_live hw h)
  | none => exact C.holds_down hw h

theorem holds_crash {w : World E} {a : Abs} (o : Op) (k : Nat) (b : Bool) (h : C.Holds w a) :
    (w.event (.crash o k b)).1 = none ∧
      ∃ applied : Bool, C.Holds (w.event (.crash o k b)).2 (if applied then (a.step o).2 else a) := by
  obtain ⟨m, rws, hb, hl⟩ := C.holds_boot h
  have hev : w.event (.crash o k b) =
      (none, ⟨w.disk.crash (rws ++ (E.step (w.disk.applyAll rws) m o).2.1) k b, none⟩) := by
    simp only [World.event, hb]
  rw [hev]
  refine ⟨rfl, ?_⟩
  show ∃ applied : Bool, C.down _ _
  rw [disk_crash_append]
  split
  · rename_i hk
    refine ⟨false, ?_⟩
    cases hw : w.mem with
    | some m' =>
      have : rws = [] := by
        simp only [World.boot, hw, Option.some.injEq, Prod.mk.injEq] at hb
        exact hb.2.symm
      subst this
      simp at hk
    | none =>
      have hr : E.recover w.disk = some (m, rws) := by simpa [World.boot, hw] using hb
      exact C.recover_cut k b (C.holds_down hw h) hr hk
  · exact C.step_cut o (k - rws.length) b hl

/-- One event: the engine's answer is the abstract answer for some resolution, and the coupling
is kept. -/
theorem holds_event {w : World E} {a : Abs} (e : Event) (h : C.Holds w a) :
    ∃ b, (w.event e).1 = (a.event e b).1 ∧ C.Holds (w.event e).2 (a.event e b).2 := by
  cases e with
  | op o =>
    obtain ⟨h1, h2⟩ := C.holds_op o h
    exact ⟨false, h1, h2⟩
  | crash o k t =>
    obtain ⟨h1, applied, h2⟩ := C.holds_crash o k t h
    exact ⟨applied, h1, h2⟩
  | restart => exact ⟨false, rfl, C.holds_restart h⟩

/-- A non-crash event has no resolution to choose: `false` works. -/
theorem holds_event_nocrash {w : World E} {a : Abs} (e : Event) (he : e.isCrash = false)
    (h : C.Holds w a) :
    (w.event e).1 = (a.event e false).1 ∧ C.Holds (w.event e).2 (a.event e false).2 := by
  cases e with
  | op o => exact C.holds_op o h
  | crash o k t => simp [Event.isCrash] at he
  | restart => exact ⟨rfl, C.holds_restart h⟩

/-- The simulation over any finite history. -/
theorem holds_run {w : World E} {a : Abs} (l : List Event) (h : C.Holds w a) :
    ∃ res : List Bool, res.length = l.length ∧ (w.run l).1 = (a.run (l.zip res)).1 ∧
      C.Holds (w.run l).2 (a.run (l.zip res)).2 := by
  induction l generalizing w a with
  | nil => exact ⟨[], rfl, rfl, h⟩
  | cons e l ih =>
    obtain ⟨b, h1, h2⟩ := C.holds_event e h
    obtain ⟨res, hl, hr, hh⟩ := ih h2
    refine ⟨b :: res, by simp [hl], ?_, hh⟩
    simp only [World.run, List.zip_cons_cons, Abs.run, h1, hr]

/-- Without crashes the abstract run is determined (all `false` resolutions). -/
theorem holds_run_nocrash {w : World E} {a : Abs} (l : List Event) (hn : NoCrash l)
    (h : C.Holds w a) :
    (w.run l).1 = (a.run (l.zip (List.replicate l.length false))).1 ∧
      C.Holds (w.run l).2 (a.run (l.zip (List.replicate l.length false))).2 := by
  induction l generalizing w a with
  | nil => exact ⟨rfl, h⟩
  | cons e l ih =>
    have hn' : (!e.isCrash) = true ∧ NoCrash l := by
      unfold NoCrash at hn ⊢
      simpa using hn
    have he : e.isCrash = false := by simpa using hn'.1
    obtain ⟨h1, h2⟩ := C.holds_event_nocrash e he h
    obtain ⟨hr, hh⟩ := ih hn'.2 h2
    simp only [List.length_cons, List.replicate_succ, List.zip_cons_cons, World.run, Abs.run]
    exact ⟨by rw [h1, hr], hh⟩

/-! ### Reachable worlds -/

theorem world_run_length (w : World E) (l : List Event) : (w.run l).1.length = l.length := by
  induction l generalizing w with
  | nil => rfl
  | cons e l ih => simp [World.run, ih]

theorem resps_length (h : List Event) : (resps E h).length = h.length :=
  world_run_length _ h

theorem resps_append (h g : List Event) :
    resps E (h ++ g) = resps E h ++ ((finalWorld E h).run g).1 := by
  simp [resps, finalWorld, World.run_append]

theorem finalWorld_append (h g : List Event) :
    finalWorld E (h ++ g) = ((finalWorld E h).run g).2 := by
  simp [finalWorld, World.run_append]

/-- Every history matches the abstract model under some resolution, and the final world is coupled
to the abstract state that resolution reaches. -/
theorem reach (h : List Event) :
    ∃ res, Matches E h res ∧ C.Holds (finalWorld E h) (Abs.init.run (h.zip res)).2 := by
  obtain ⟨res, hl, hr, hh⟩ := C.holds_run h C.holds_fresh
  exact ⟨res, ⟨hl, hr⟩, hh⟩

theorem reach_holds (h : List Event) : ∃ a, C.Holds (finalWorld E h) a := by
  obtain ⟨res, _, hh⟩ := C.reach h
  exact ⟨_, hh⟩

/-- Transparency of an event that keeps the coupled abstract state: inserting it after any
history does not change the answers of a crash-free continuation. -/
theorem transparent (e : Event) (he : ∀ (w : World E) (a : Abs), C.Holds w a → C.Holds (w.event e).2 a)
    (h g : List Event) (hg : NoCrash g) :
    (resps E (h ++ e :: g)).drop (h.length + 1) = (resps E (h ++ g)).drop h.length := by
  obtain ⟨a, ha⟩ := C.reach_holds h
  rw [resps_append, resps_append]
  have hlen := resps_length (E := E) h
  have l1 : (resps E h ++ ((finalWorld E h).run (e :: g)).1).drop (h.length + 1) =
      (((finalWorld E h).event e).2.run g).1 := by
    rw [← hlen, List.drop_length_add_append]
    rfl
  have l2 : (resps E h ++ ((finalWorld E h).run g).1).drop h.length =
      ((finalWorld E h).run g).1 :=
    List.drop_left' hlen
  rw [l1, l2, (C.holds_run_nocrash g hg (he _ _ ha)).1, (C.holds_run_nocrash g hg ha).1]

end Coupling

end Aegis.Proofs.SnapshotB
