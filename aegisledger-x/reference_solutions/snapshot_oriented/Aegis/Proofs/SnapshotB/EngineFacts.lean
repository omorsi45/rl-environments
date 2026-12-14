import Aegis.Proofs.SnapshotB.CompactLemmas

/-! ENGINE FACTS OF ENGINE B (stated in task B2, proved in task B3). Part B3a proved the recovery
side (`recover_live`, `recover_cut`, `live_down`, `live_faithful`) from the structural lemmas in
`Lemmas`; part B3b proved the plain operations and their crash cuts (`commit`, `readAt`,
`snapshot`, `checkpoint`) from the lemmas in `OpsLemmas`; part B3c proved compaction and its
crash cuts from the lemmas in `CompactLemmas`. No fact uses `sorry`.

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

open Aegis.Spec Aegis.Impl.Snapshot Aegis.Proofs.SnapshotB Aegis.Proofs.Common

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
  obtain ⟨hm, hc, hd⟩ := h
  have hl := hm.len_eq
  have hf : findReceipt (receipts a.log) t.id = findReceipt m.rcpts t.id := by
    rw [hm.2.2.1]
  show (m.commit t).1 = (a.step (.commit t)).1 ∧
    Live (d.applyAll (m.commit t).2.1) (m.commit t).2.2 (a.step (.commit t)).2
  unfold Mem.commit
  simp only [Abs.step, hf]
  cases hv : t.valid
  · exact ⟨rfl, hm, hc, hd⟩
  · cases hr : findReceipt m.rcpts t.id with
    | some r => exact ⟨rfl, hm, hc, hd⟩
    | none =>
      simp only [Bool.not_true, Bool.false_eq_true, ↓reduceIte]
      refine ⟨by rw [hl], hm.commit t _, ?_, (hd.append_delta _ t).append_receipt _⟩
      apply KVRep.curRep
      show KVRep (applyTxn m.cur t) (materialize (a.log ++ [t]))
      rw [materialize_append]
      exact hc.kvRep.applyTxn t

theorem readAt_step (s : Nat) (k : Key) (h : Live d m a) : StepOK d m a (.readAt s k) := by
  have hm := h.1
  have hav : m.available s = a.available s := by
    unfold Mem.available Abs.available
    rw [hm.2.2.2.1, hm.1, hm.len_eq]
  have ha : (a.step (.readAt s k)).2 = a := by
    simp only [Abs.step]
    split <;> rfl
  refine ⟨?_, ?_⟩
  · show m.readAt s k = (a.step (.readAt s k)).1
    unfold Mem.readAt
    rw [hav]
    by_cases hs : a.available s = true
    · simp only [Abs.step, hs, ↓reduceIte]
      have hs' : s ∈ a.pins ∨ (a.horizon ≤ s ∧ s ≤ a.log.length) := by
        simpa [Abs.available] using hs
      exact congrArg Resp.value ((hm.stateAt_rep hs').2 k)
    · simp only [Abs.step, hs, Bool.false_eq_true, ↓reduceIte]
  · show Live d m (a.step (.readAt s k)).2
    rw [ha]
    exact h

theorem snapshot_step (h : Live d m a) : StepOK d m a .snapshot := by
  obtain ⟨hm, hc, hd⟩ := h
  have hl := hm.len_eq
  have hcond : a.pins.contains a.log.length = m.pins.contains m.len := by
    rw [hm.2.2.2.1, hl]
  show m.snapshot.1 = (a.step .snapshot).1 ∧
    Live (d.applyAll m.snapshot.2.1) m.snapshot.2.2 (a.step .snapshot).2
  unfold Mem.snapshot
  simp only [Abs.step, hcond]
  rw [← hl]
  cases hp : m.pins.contains m.len
  · exact ⟨rfl, (hm.add_image (admissible_cur hm hc)).add_pin (hasImage_append_self _ _ _), hc,
      (hd.append_image _ _).append_pin _⟩
  · exact ⟨rfl, hm, hc, hd⟩

theorem checkpoint_step (h : Live d m a) : StepOK d m a .checkpoint := by
  obtain ⟨hm, hc, hd⟩ := h
  show m.checkpoint.1 = Resp.ok ∧ Live (d.applyAll m.checkpoint.2.1) m.checkpoint.2.2 a
  unfold Mem.checkpoint
  cases hi : hasImage m.imgs m.len
  · exact ⟨rfl, hm.add_image (admissible_cur hm hc), hc, hd.append_image _ _⟩
  · exact ⟨rfl, hm, hc, hd⟩

theorem compact_step (c : Nat) (h : Live d m a) : StepOK d m a (.compact c) := by
  unfold StepOK
  show (m.compact c).1 = _ ∧ Live (d.applyAll (m.compact c).2.1) (m.compact c).2.2 _
  by_cases hc : a.horizon ≤ c ∧ c ≤ a.log.length
  · obtain ⟨hc1, hc2⟩ := hc
    rw [compact_eq h.1 hc1 hc2, abs_compact_eq hc1 hc2, disk_applyAll_append]
    exact ⟨rfl, compactTail_live (live_withImage h hc1 hc2) (hasImage_withImage m c) hc1 hc2⟩
  · rw [compact_rejected h.1 hc, abs_compact_rejected hc]
    exact ⟨rfl, h⟩

/-! ### Crash cuts of the operations that write -/

/-- An operation that writes nothing: any crash during it leaves the live disk. -/
theorem cut_of_no_writes {o : Op} (hw : (m.step o).2.1 = []) (k : Nat) (b : Bool)
    (h : Live d m a) : CutOK d m a o k b :=
  ⟨false, by rw [hw, disk_crash_nil]; exact live_down h⟩

theorem commit_cut (t : Txn) (k : Nat) (b : Bool) (h : Live d m a) :
    CutOK d m a (.commit t) k b := by
  have hs := commit_step t h
  have n02 : (0 : FileId) ≠ 2 := by decide
  have n03 : (0 : FileId) ≠ 3 := by decide
  have n32 : (3 : FileId) ≠ 2 := by decide
  have hb2 : Slot.bad ∉ d 2 := by rw [h.2.2.2.2.1]; exact bad_not_mem_map_ok _
  have hb3 : Slot.bad ∉ d.apply (.append 2 (.txn (m.len + 1) t)) 3 := by
    rw [disk_apply_append_ne _ _ n32]; exact h.2.2.2.2.2.1
  cases hv : t.valid
  · exact cut_of_no_writes (by simp [Mem.step, Mem.commit, hv]) k b h
  · cases hr : findReceipt m.rcpts t.id with
    | some r => exact cut_of_no_writes (by simp [Mem.step, Mem.commit, hv, hr]) k b h
    | none =>
      have hw : (m.step (.commit t)).2.1 =
          [.append 2 (.txn (m.len + 1) t), .append 3 (.receipt ⟨m.len + 1, t.id, digest t⟩)] := by
        simp [Mem.step, Mem.commit, hv, hr]
      have ha : (a.step (.commit t)).2 = { a with log := a.log ++ [t] } := by
        simp [Abs.step, hv, ← h.1.2.2.1, hr]
      unfold CutOK
      rw [hw, ha]
      match k, b with
      | 0, false => exact ⟨false, live_down h⟩
      | 0, true => exact ⟨false, down_tear n02 hb2 (.txn (m.len + 1) t) (live_down h)⟩
      | 1, false => exact ⟨true, down_commit_delta h t⟩
      | 1, true =>
        exact ⟨true,
          down_tear n03 hb3 (.receipt ⟨m.len + 1, t.id, digest t⟩) (down_commit_delta h t)⟩
      | n + 2, _ =>
        refine ⟨true, ?_⟩
        rw [disk_crash_two_full]
        have := live_down hs.2
        rw [hw, ha] at this
        exact this

theorem snapshot_cut (k : Nat) (b : Bool) (h : Live d m a) : CutOK d m a .snapshot k b := by
  have hs := snapshot_step h
  obtain ⟨hm, hc, hd⟩ := h
  have n01 : (0 : FileId) ≠ 1 := by decide
  have n03 : (0 : FileId) ≠ 3 := by decide
  have n31 : (3 : FileId) ≠ 1 := by decide
  have hb1 : Slot.bad ∉ d 1 := by rw [hd.2.1]; exact bad_not_mem_map_ok _
  have hb3 : Slot.bad ∉ d.apply (.append 1 (.image m.len m.cur)) 3 := by
    rw [disk_apply_append_ne _ _ n31]; exact hd.2.2.2.1
  have hck : Live (d.apply (.append 1 (.image m.len m.cur)))
      { m with imgs := m.imgs ++ [(m.len, m.cur)] } a :=
    ⟨hm.add_image (admissible_cur hm hc), hc, hd.append_image _ _⟩
  cases hp : m.pins.contains m.len
  · have hw : (m.step .snapshot).2.1 =
        [.append 1 (.image m.len m.cur), .append 3 (.pin m.len)] := by
      simp only [Mem.step, Mem.snapshot, hp, Bool.false_eq_true, ↓reduceIte]
    unfold CutOK
    rw [hw]
    match k, b with
    | 0, false => exact ⟨false, live_down ⟨hm, hc, hd⟩⟩
    | 0, true => exact ⟨false, down_tear n01 hb1 (.image m.len m.cur) (live_down ⟨hm, hc, hd⟩)⟩
    | 1, false => exact ⟨false, live_down hck⟩
    | 1, true => exact ⟨false, down_tear n03 hb3 (.pin m.len) (live_down hck)⟩
    | n + 2, _ =>
      refine ⟨true, ?_⟩
      rw [disk_crash_two_full]
      have := live_down hs.2
      rw [hw] at this
      exact this
  · exact cut_of_no_writes (by simp only [Mem.step, Mem.snapshot, hp, ↓reduceIte]) k b
      ⟨hm, hc, hd⟩

theorem checkpoint_cut (k : Nat) (b : Bool) (h : Live d m a) : CutOK d m a .checkpoint k b := by
  have hs := checkpoint_step h
  have n01 : (0 : FileId) ≠ 1 := by decide
  have hb1 : Slot.bad ∉ d 1 := by rw [h.2.2.2.1]; exact bad_not_mem_map_ok _
  cases hi : hasImage m.imgs m.len
  · have hw : (m.step .checkpoint).2.1 = [.append 1 (.image m.len m.cur)] := by
      simp [Mem.step, Mem.checkpoint, hi]
    unfold CutOK
    rw [hw]
    match k, b with
    | 0, false => exact ⟨false, live_down h⟩
    | 0, true => exact ⟨false, down_tear n01 hb1 (.image m.len m.cur) (live_down h)⟩
    | n + 1, _ =>
      refine ⟨true, ?_⟩
      rw [disk_crash_one_full]
      have := live_down hs.2
      rw [hw] at this
      exact this
  · exact cut_of_no_writes (by simp [Mem.step, Mem.checkpoint, hi]) k b h

/-- A crash at any cut of compaction's three replaces, from a live memory that stores an image at
`c`: before the manifest (the commit point) the disk is `Down` for `a`, from it on for
`{ a with horizon := c }`. -/
theorem compactTail_cut {D : Disk} {M : Mem} {c : Nat} (h : Live D M a)
    (hi : hasImage M.imgs c = true) (hc1 : a.horizon ≤ c) (hc2 : c ≤ a.log.length)
    (k : Nat) (b : Bool) :
    ∃ applied : Bool, Down (D.crash (compactTail M c) k b)
      (if applied then { a with horizon := c } else a) := by
  have hd1 := h.2.2.2.1
  have n01 : (0 : FileId) ≠ 1 := by decide
  have n10 : (1 : FileId) ≠ 0 := by decide
  have n20 : (2 : FileId) ≠ 0 := by decide
  have n21 : (2 : FileId) ≠ 1 := by decide
  have n30 : (3 : FileId) ≠ 0 := by decide
  have n31 : (3 : FileId) ≠ 1 := by decide
  rw [crash_compactTail]
  match k with
  | 0 => exact ⟨false, live_down h⟩
  | 1 =>
    refine ⟨true, ?_⟩
    show Down (D.apply (.replace 0 [.horizon c])) { a with horizon := c }
    refine down_compact_manifest h hi hc1 hc2 (is := M.imgs) rfl ?_ ?_ ?_ ?_
    · rw [disk_apply_replace_self]; rfl
    · rw [disk_apply_replace_ne _ _ n10]; exact hd1
    · rw [disk_apply_replace_ne _ _ n20]
    · rw [disk_apply_replace_ne _ _ n30]
  | 2 =>
    refine ⟨true, ?_⟩
    show Down ((D.apply (.replace 0 [.horizon c])).apply
      (.replace 1 ((M.imgs.filter (keepImage c M.pins)).map imageEntry))) { a with horizon := c }
    refine down_compact_manifest h hi hc1 hc2 (is := M.imgs.filter (keepImage c M.pins)) ?_ ?_ ?_
      ?_ ?_
    · simp only [List.filter_filter, Bool.and_self]
    · rw [disk_apply_replace_ne _ _ n01, disk_apply_replace_self]; rfl
    · rw [disk_apply_replace_self]
    · rw [disk_apply_replace_ne _ _ n21, disk_apply_replace_ne _ _ n20]
    · rw [disk_apply_replace_ne _ _ n31, disk_apply_replace_ne _ _ n30]
  | n + 3 =>
    refine ⟨true, ?_⟩
    have e : (compactTail M c).take (n + 3) = compactTail M c :=
      List.take_of_length_le (by show 3 ≤ n + 3; omega)
    rw [e]
    exact live_down (compactTail_live h hi hc1 hc2)

theorem compact_cut (c k : Nat) (b : Bool) (h : Live d m a) : CutOK d m a (.compact c) k b := by
  by_cases hc : a.horizon ≤ c ∧ c ≤ a.log.length
  · obtain ⟨hc1, hc2⟩ := hc
    have hw : (m.step (.compact c)).2.1 =
        compactPre m c ++ compactTail { m with imgs := m.withImage c } c := by
      show (m.compact c).2.1 = _
      rw [compact_eq h.1 hc1 hc2]
    have ha : (a.step (.compact c)).2 = { a with horizon := c } := by
      rw [abs_compact_eq hc1 hc2]
    unfold CutOK
    rw [hw, ha, disk_crash_append]
    by_cases hk : k < (compactPre m c).length
    · -- a crash at the optional image append: the commit point (the manifest) did not land
      simp only [hk, ↓reduceIte]
      have n01 : (0 : FileId) ≠ 1 := by decide
      have hb1 : Slot.bad ∉ d 1 := by rw [h.2.2.2.1]; exact bad_not_mem_map_ok _
      unfold compactPre at hk ⊢
      cases hi : hasImage m.imgs c
      · simp only [hi, Bool.false_eq_true, ↓reduceIte, List.length_singleton,
          Nat.lt_one_iff] at hk ⊢
        subst hk
        cases b
        · exact ⟨false, live_down h⟩
        · exact ⟨false, down_tear n01 hb1 (.image c (m.stateAt c)) (live_down h)⟩
      · simp only [hi, ↓reduceIte, List.length_nil, Nat.not_lt_zero] at hk
    · simp only [hk, ↓reduceIte]
      exact compactTail_cut (live_withImage h hc1 hc2) (hasImage_withImage m c) hc1 hc2 _ b
  · exact cut_of_no_writes (by show (m.compact c).2.1 = []; rw [compact_rejected h.1 hc]) k b h

end Aegis.Proofs.SnapshotB.Facts
