import Aegis.Proofs.SnapshotB.Lemmas

/-! ENGINE FACTS OF ENGINE B: THE ONLY FILE WITH `sorry` (task B2). Task B3 proves these: part
B3a proved the recovery side (`recover_live`, `recover_cut`, `live_down`, `live_faithful`) from the
structural lemmas in `Lemmas`; the operation facts follow in B3b and B3c.

Everything else in `Aegis/Proofs/` is proved: `Instance` builds engine B's `Coupling` from these
facts (and proves the read, audit, no-write crash and commit-bound fields itself), and `Derive`
gets all 17 obligations from any `Coupling`. The relations `Live`, `Down`, `StepOK` and `CutOK`
are defined in `Rel`. If a proof in B3 needs a stronger relation, strengthen the definitions in
`Rel`: the derivation in `Derive` is generic over the coupling and does not change.

Statements, in words:
1. `recover_live`: a `Down` disk recovers, and with the recovery writes applied the recovered
   memory is `Live` for the same abstract state.
2. `recover_cut`: a crash before the last recovery write (at any of B's three replaces) leaves a
   `Down` disk for the same abstract state.
3. `live_down`: a live disk is `Down` for the same state (a restart, and the cut before any
   write).
4. `live_faithful`: a live disk is `Faithful` to the abstract state.
5. `*_step`: from a live state, `commit`, `readAt`, `snapshot`, `checkpoint` and `compact` answer
   like `Abs.step` and leave a live state for the abstract successor (`StepOK`).
6. `*_cut`: a crash at any cut `k`, torn or not, of the writes of `commit`, `snapshot`,
   `checkpoint` and `compact` leaves a disk that is `Down` for the state before or the state after
   the operation (`CutOK`). The resolution is whether the commit point landed: the delta for a
   commit, the pin for a snapshot, the manifest for a compaction. -/

namespace Aegis.Proofs.SnapshotB.Facts

open Aegis.Spec Aegis.Impl.Snapshot Aegis.Proofs.SnapshotB

variable {d : Disk} {m : Mem} {a : Abs}

/-! ### Recovery -/

theorem recover_live (h : Down d a) :
    ∃ m' rws, recover d = some (m', rws) ∧ Live (d.applyAll rws) m' a := by
  obtain ⟨hz, e1, e2, e3, h0, h1, h2, h3, hm, hl⟩ := down_iff.mp h
  refine ⟨{ rebuild hz e1 e2 e3 with
      cur := (rebuild hz e1 e2 e3).stateAt (rebuild hz e1 e2 e3).len },
    recoveryWrites hz e1 e2 e3, ?_, ?_⟩
  · unfold recover
    rw [h0, h1, h2, h3]
  · exact ⟨hm, KVRep.curRep hm.stateAt_len, mirror_recovered _ h0 hl⟩

theorem recover_cut {m' : Mem} {rws : List Write} (k : Nat) (b : Bool) (h : Down d a)
    (hr : recover d = some (m', rws)) (hk : k < rws.length) : Down (d.crash rws k b) a := by
  obtain ⟨hz, e1, e2, e3, h0, h1, h2, h3, hm, hl⟩ := down_iff.mp h
  have hrws : rws = recoveryWrites hz e1 e2 e3 := by
    unfold recover at hr
    rw [h0, h1, h2, h3] at hr
    exact (Prod.mk.inj (Option.some.inj hr)).2.symm
  subst hrws
  rw [recoveryWrites_length] at hk
  rw [crash_recoveryWrites]
  have n01 : (0 : FileId) ≠ 1 := by decide
  have n02 : (0 : FileId) ≠ 2 := by decide
  have n21 : (2 : FileId) ≠ 1 := by decide
  have n31 : (3 : FileId) ≠ 1 := by decide
  have n32 : (3 : FileId) ≠ 2 := by decide
  match k, hk with
  | 0, _ => exact h
  | 1, _ =>
    show Down (Disk.apply d (.replace 1 ((rebuild hz e1 e2 e3).imgs.map imageEntry))) a
    refine down_iff.mpr ⟨hz, (rebuild hz e1 e2 e3).imgs.map imageEntry, e2, e3,
      ?_, ?_, ?_, ?_, ?_, hl⟩
    · rw [disk_apply_replace_ne _ _ n01]; exact h0
    · rw [disk_apply_replace_self, okEntries_map_ok]
    · rw [disk_apply_replace_ne _ _ n21]; exact h2
    · rw [disk_apply_replace_ne _ _ n31]; exact h3
    · rw [rebuild_replace_imgs]; exact hm
  | 2, _ =>
    show Down (Disk.apply (Disk.apply d (.replace 1 ((rebuild hz e1 e2 e3).imgs.map imageEntry)))
      (.replace 2 ((rebuild hz e1 e2 e3).deltas.map deltaEntry))) a
    refine down_iff.mpr ⟨hz, (rebuild hz e1 e2 e3).imgs.map imageEntry,
      (rebuild hz e1 e2 e3).deltas.map deltaEntry, e3, ?_, ?_, ?_, ?_, ?_, hl⟩
    · rw [disk_apply_replace_ne _ _ n02, disk_apply_replace_ne _ _ n01]; exact h0
    · rw [disk_apply_replace_ne _ _ (Ne.symm n21), disk_apply_replace_self, okEntries_map_ok]
    · rw [disk_apply_replace_self, okEntries_map_ok]
    · rw [disk_apply_replace_ne _ _ n32, disk_apply_replace_ne _ _ n31]; exact h3
    · rw [rebuild_replace_imgs_deltas]; exact hm

/-! ### Quiescent states -/

theorem live_down (h : Live d m a) : Down d a := by
  obtain ⟨hm, _, h0, h1, h2, h3b, h3l, h3r, h3p⟩ := h
  refine down_iff.mpr ⟨m.hor, m.imgs.map imageEntry, m.deltas.map deltaEntry,
    (d 3).filterMap slotEntry, h0, ?_, ?_, okEntries_of_bad_not_mem h3b, ?_, h3l⟩
  · rw [h1, okEntries_map_ok]
  · rw [h2, okEntries_map_ok]
  · rw [rebuild_mirror hm h3r h3p]
    exact hm

theorem live_faithful (h : Live d m a) : Faithful d a := by
  obtain ⟨hm, _, h0, h1, h2, h3b, h3l, h3r, h3p⟩ := h
  obtain ⟨hh, _, hrc, hpi, hd, hi, _, _⟩ := hm
  intro f s hs
  rcases f with ⟨_ | _ | _ | _ | n, hn⟩
  · change s ∈ d 0 at hs
    rcases manifestHorizon_eq_some h0 with ⟨e, _⟩ | e
    · rw [e] at hs
      cases hs
    · rw [e, List.mem_singleton] at hs
      subst hs
      exact hh
  · change s ∈ d 1 at hs
    rw [h1, List.map_map, List.mem_map] at hs
    obtain ⟨p, hp, rfl⟩ := hs
    exact hi p hp
  · change s ∈ d 2 at hs
    rw [h2, List.map_map, List.mem_map] at hs
    obtain ⟨p, hp, rfl⟩ := hs
    rw [hd] at hp
    exact mem_canonDeltas hp
  · change s ∈ d 3 at hs
    cases s with
    | bad => exact absurd hs h3b
    | ok e =>
      have he : e ∈ (d 3).filterMap slotEntry := List.mem_filterMap.mpr ⟨_, hs, rfl⟩
      have hl := List.all_eq_true.mp h3l e he
      cases e with
      | receipt r =>
        show r ∈ receipts a.log
        rw [← hrc, ← h3r]
        exact List.mem_filterMap.mpr ⟨_, he, rfl⟩
      | pin s =>
        show s ∈ a.pins
        rw [← hpi, ← h3p]
        exact List.mem_filterMap.mpr ⟨_, he, rfl⟩
      | txn _ _ => simp [ledgerEntry] at hl
      | image _ _ => simp [ledgerEntry] at hl
      | horizon _ => simp [ledgerEntry] at hl
  · omega

/-! ### Operations -/

theorem commit_step (t : Txn) (h : Live d m a) : StepOK d m a (.commit t) := by
  sorry

theorem readAt_step (s : Nat) (k : Key) (h : Live d m a) : StepOK d m a (.readAt s k) := by
  sorry

theorem snapshot_step (h : Live d m a) : StepOK d m a .snapshot := by
  sorry

theorem checkpoint_step (h : Live d m a) : StepOK d m a .checkpoint := by
  sorry

theorem compact_step (c : Nat) (h : Live d m a) : StepOK d m a (.compact c) := by
  sorry

/-! ### Crash cuts of the operations that write -/

theorem commit_cut (t : Txn) (k : Nat) (b : Bool) (h : Live d m a) :
    CutOK d m a (.commit t) k b := by
  sorry

theorem snapshot_cut (k : Nat) (b : Bool) (h : Live d m a) : CutOK d m a .snapshot k b := by
  sorry

theorem checkpoint_cut (k : Nat) (b : Bool) (h : Live d m a) : CutOK d m a .checkpoint k b := by
  sorry

theorem compact_cut (c k : Nat) (b : Bool) (h : Live d m a) : CutOK d m a (.compact c) k b := by
  sorry

end Aegis.Proofs.SnapshotB.Facts
