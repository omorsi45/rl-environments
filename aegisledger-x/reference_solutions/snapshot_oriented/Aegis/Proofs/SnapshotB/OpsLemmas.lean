import Aegis.Proofs.SnapshotB.Lemmas

/-! Engine B proof framework: lemmas for the plain operations (`commit`, `readAt`, `snapshot`,
`checkpoint`) and their crash cuts.

* `MemRep` after one more image (`MemRep.add_image`), one more pin (`MemRep.add_pin`) and one
  more commit (`MemRep.commit`); the image of the current state is admissible (`admissible_cur`).
* `Mirror` after one append to file 1, 2 or 3 (`Mirror.append_image`, `.append_delta`,
  `.append_receipt`, `.append_pin`).
* `Down` is a function of the four readable views (`down_congr`), so a torn append to a file
  without a bad slot keeps it (`down_tear`); a commit cut after its delta is `Down` for the state
  after the commit (`down_commit_delta`, recovery regenerates the receipt).
* Crashes after every write of a two-write or one-write operation (`disk_crash_two_full`,
  `disk_crash_one_full`). -/

namespace Aegis.Proofs.SnapshotB

open Aegis.Spec Aegis.Impl.Snapshot Aegis.Proofs.Common

/-! ### Images -/

theorem hasImage_append {imgs : List (Nat × KV)} {s : Nat} (p : Nat × KV)
    (h : hasImage imgs s = true) : hasImage (imgs ++ [p]) s = true := by
  unfold hasImage at h ⊢
  rw [List.any_append, h, Bool.true_or]

theorem hasImage_append_self (imgs : List (Nat × KV)) (s : Nat) (kv : KV) :
    hasImage (imgs ++ [(s, kv)]) s = true := by
  simp [hasImage]

/-- An image stays admissible when a pin is added. -/
theorem admissible_image_add_pin {a : Abs} {p : Nat × KV} (x : Nat)
    (h : Admissible a (imageEntry p)) :
    Admissible { a with pins := a.pins ++ [x] } (imageEntry p) := by
  obtain ⟨h1, h2, h3, h4⟩ := h
  refine ⟨?_, h2, h3, h4⟩
  rcases h1 with h1 | h1
  · exact Or.inl (List.mem_append_left _ h1)
  · exact Or.inr h1

/-- An image stays admissible when a transaction is committed. -/
theorem admissible_image_append_log {a : Abs} {p : Nat × KV} (t : Txn)
    (h : Admissible a (imageEntry p)) :
    Admissible { a with log := a.log ++ [t] } (imageEntry p) := by
  obtain ⟨h1, h2, h3, h4⟩ := h
  have e : (a.log ++ [t]).take p.1 = a.log.take p.1 := List.take_append_of_le_length h2
  refine ⟨h1, ?_, h3, ?_⟩
  · show p.1 ≤ (a.log ++ [t]).length
    rw [List.length_append]
    omega
  · show ∀ k ∈ p.2.map (·.1) ++ (materialize ((a.log ++ [t]).take p.1)).map (·.1),
      lookup p.2 k = lookup (materialize ((a.log ++ [t]).take p.1)) k
    rw [e]
    exact h4

/-- The image of the current state at the length is admissible. -/
theorem admissible_cur {m : Mem} {a : Abs} (hm : MemRep m a) (hc : CurRep m a) :
    Admissible a (.image m.len m.cur) := by
  have hl := hm.len_eq
  have hh := hm.2.1
  refine ⟨Or.inr (by omega), by omega, hc.1, ?_⟩
  rw [hl, List.take_length]
  exact hc.2

/-! ### `MemRep` after an operation -/

theorem MemRep.add_image {m : Mem} {a : Abs} (h : MemRep m a) {s : Nat} {kv : KV}
    (hi : Admissible a (.image s kv)) : MemRep { m with imgs := m.imgs ++ [(s, kv)] } a := by
  obtain ⟨hh, hle, hrc, hpi, hd, hadm, hhor, hpin⟩ := h
  refine ⟨hh, hle, hrc, hpi, hd, ?_, fun hp => hasImage_append _ (hhor hp),
    fun s' hs => hasImage_append _ (hpin s' hs)⟩
  intro p hp
  rcases List.mem_append.mp hp with hp | hp
  · exact hadm p hp
  · rw [List.mem_singleton] at hp
    subst hp
    exact hi

theorem MemRep.add_pin {m : Mem} {a : Abs} (h : MemRep m a) {s : Nat}
    (hi : hasImage m.imgs s = true) :
    MemRep { m with pins := m.pins ++ [s] } { a with pins := a.pins ++ [s] } := by
  obtain ⟨hh, hle, hrc, hpi, hd, hadm, hhor, hpin⟩ := h
  refine ⟨hh, hle, hrc, ?_, hd, fun p hp => admissible_image_add_pin s (hadm p hp), hhor, ?_⟩
  · show m.pins ++ [s] = a.pins ++ [s]
    rw [hpi]
  · intro s' hs'
    rcases List.mem_append.mp hs' with hs' | hs'
    · exact hpin s' hs'
    · rw [List.mem_singleton] at hs'
      subst hs'
      exact hi

/-- A commit's memory (whatever its cache) represents the abstract state after the commit. -/
theorem MemRep.commit {m : Mem} {a : Abs} (h : MemRep m a) (t : Txn) (c : KV) :
    MemRep
      { m with
        cur := c
        deltas := m.deltas ++ [(m.len + 1, t)]
        rcpts := m.rcpts ++ [⟨m.len + 1, t.id, digest t⟩] }
      { a with log := a.log ++ [t] } := by
  have hl := h.len_eq
  obtain ⟨hh, hle, hrc, hpi, hd, hadm, hhor, hpin⟩ := h
  refine ⟨hh, ?_, ?_, hpi, ?_, fun p hp => admissible_image_append_log t (hadm p hp), hhor, hpin⟩
  · show a.horizon ≤ (a.log ++ [t]).length
    rw [List.length_append]
    omega
  · show m.rcpts ++ [⟨m.len + 1, t.id, digest t⟩] = receipts (a.log ++ [t])
    rw [hrc, receipts_append_single, hl]
  · show m.deltas ++ [(m.len + 1, t)] = canonDeltas { a with log := a.log ++ [t] }
    rw [canonDeltas_append_single t hle, hd, hl]

theorem MemRep.filter_keepImage {m : Mem} {a : Abs} (h : MemRep m a) :
    m.imgs.filter (keepImage m.hor m.pins) = m.imgs := by
  obtain ⟨hh, _, _, hpi, _, hi, _, _⟩ := h
  rw [List.filter_eq_self]
  intro p hm
  have := (hi p hm).1
  rw [hh, hpi]
  simp only [keepImage, Bool.or_eq_true, decide_eq_true_eq, List.contains_iff_mem]
  exact this.symm

theorem MemRep.filter_keepDelta {m : Mem} {a : Abs} (h : MemRep m a) :
    m.deltas.filter (keepDelta m.hor) = m.deltas := by
  rw [h.2.2.2.2.1, h.1]
  exact canonDeltas_filter_keepDelta a

theorem MemRep.deltas_le {m : Mem} {a : Abs} (h : MemRep m a) : ∀ p ∈ m.deltas, p.1 ≤ m.len := by
  intro p hp
  rw [h.len_eq]
  rw [h.2.2.2.2.1] at hp
  exact canonDeltas_seq_le hp

/-! ### `Mirror` after one append -/

theorem filterMap_slotEntry_append_ok (l : List Slot) (e : Entry) :
    (l ++ [Slot.ok e]).filterMap slotEntry = l.filterMap slotEntry ++ [e] := by
  simp [List.filterMap_append, slotEntry]

theorem Mirror.append_image {d : Disk} {m : Mem} (h : Mirror d m) (s : Nat) (kv : KV) :
    Mirror (d.apply (.append 1 (.image s kv))) { m with imgs := m.imgs ++ [(s, kv)] } := by
  obtain ⟨h0, h1, h2, h3b, h3l, h3r, h3p⟩ := h
  have n01 : (0 : FileId) ≠ 1 := by decide
  have n21 : (2 : FileId) ≠ 1 := by decide
  have n31 : (3 : FileId) ≠ 1 := by decide
  refine ⟨?_, ?_, ?_, ?_, ?_, ?_, ?_⟩
  · rw [disk_apply_append_ne _ _ n01]; exact h0
  · rw [disk_apply_append_self, h1]; simp [imageEntry]
  · rw [disk_apply_append_ne _ _ n21]; exact h2
  · rw [disk_apply_append_ne _ _ n31]; exact h3b
  · rw [disk_apply_append_ne _ _ n31]; exact h3l
  · rw [disk_apply_append_ne _ _ n31]; exact h3r
  · rw [disk_apply_append_ne _ _ n31]; exact h3p

theorem Mirror.append_delta {d : Disk} {m : Mem} (h : Mirror d m) (s : Nat) (t : Txn) :
    Mirror (d.apply (.append 2 (.txn s t))) { m with deltas := m.deltas ++ [(s, t)] } := by
  obtain ⟨h0, h1, h2, h3b, h3l, h3r, h3p⟩ := h
  have n02 : (0 : FileId) ≠ 2 := by decide
  have n12 : (1 : FileId) ≠ 2 := by decide
  have n32 : (3 : FileId) ≠ 2 := by decide
  refine ⟨?_, ?_, ?_, ?_, ?_, ?_, ?_⟩
  · rw [disk_apply_append_ne _ _ n02]; exact h0
  · rw [disk_apply_append_ne _ _ n12]; exact h1
  · rw [disk_apply_append_self, h2]; simp [deltaEntry]
  · rw [disk_apply_append_ne _ _ n32]; exact h3b
  · rw [disk_apply_append_ne _ _ n32]; exact h3l
  · rw [disk_apply_append_ne _ _ n32]; exact h3r
  · rw [disk_apply_append_ne _ _ n32]; exact h3p

theorem Mirror.append_receipt {d : Disk} {m : Mem} (h : Mirror d m) (r : Receipt) :
    Mirror (d.apply (.append 3 (.receipt r))) { m with rcpts := m.rcpts ++ [r] } := by
  obtain ⟨h0, h1, h2, h3b, h3l, h3r, h3p⟩ := h
  have n03 : (0 : FileId) ≠ 3 := by decide
  have n13 : (1 : FileId) ≠ 3 := by decide
  have n23 : (2 : FileId) ≠ 3 := by decide
  refine ⟨?_, ?_, ?_, ?_, ?_, ?_, ?_⟩
  · rw [disk_apply_append_ne _ _ n03]; exact h0
  · rw [disk_apply_append_ne _ _ n13]; exact h1
  · rw [disk_apply_append_ne _ _ n23]; exact h2
  · rw [disk_apply_append_self]; simpa using h3b
  · rw [disk_apply_append_self, filterMap_slotEntry_append_ok, List.all_append, h3l]; rfl
  · rw [disk_apply_append_self, filterMap_slotEntry_append_ok, List.filterMap_append, h3r]; rfl
  · rw [disk_apply_append_self, filterMap_slotEntry_append_ok, List.filterMap_append, h3p]
    simp [pinOf]

theorem Mirror.append_pin {d : Disk} {m : Mem} (h : Mirror d m) (s : Nat) :
    Mirror (d.apply (.append 3 (.pin s))) { m with pins := m.pins ++ [s] } := by
  obtain ⟨h0, h1, h2, h3b, h3l, h3r, h3p⟩ := h
  have n03 : (0 : FileId) ≠ 3 := by decide
  have n13 : (1 : FileId) ≠ 3 := by decide
  have n23 : (2 : FileId) ≠ 3 := by decide
  refine ⟨?_, ?_, ?_, ?_, ?_, ?_, ?_⟩
  · rw [disk_apply_append_ne _ _ n03]; exact h0
  · rw [disk_apply_append_ne _ _ n13]; exact h1
  · rw [disk_apply_append_ne _ _ n23]; exact h2
  · rw [disk_apply_append_self]; simpa using h3b
  · rw [disk_apply_append_self, filterMap_slotEntry_append_ok, List.all_append, h3l]; rfl
  · rw [disk_apply_append_self, filterMap_slotEntry_append_ok, List.filterMap_append, h3r]
    simp [receiptOf]
  · rw [disk_apply_append_self, filterMap_slotEntry_append_ok, List.filterMap_append, h3p]; rfl

/-! ### `Down` under torn appends and the commit cut -/

/-- `Down` depends on the disk only through the manifest's horizon and the readable entries. -/
theorem down_congr {D D' : Disk} {a : Abs} (h0 : manifestHorizon (D' 0) = manifestHorizon (D 0))
    (h1 : okEntries (D' 1) = okEntries (D 1)) (h2 : okEntries (D' 2) = okEntries (D 2))
    (h3 : okEntries (D' 3) = okEntries (D 3)) (h : Down D a) : Down D' a := by
  unfold Down at h ⊢
  rw [h0, h1, h2, h3]
  exact h

/-- A torn append to a file without a bad slot reads back as the file. -/
theorem okEntries_append_bad {l : List Slot} (h : Slot.bad ∉ l) :
    okEntries (l ++ [Slot.bad]) = okEntries l := by
  rw [okEntries_of_bad_not_mem h]
  conv => lhs; rw [← map_ok_filterMap_slotEntry h]
  exact okEntries_map_ok_append_bad _

theorem okEntries_tear {D : Disk} {f : FileId} (hb : Slot.bad ∉ D f) (e : Entry) (g : FileId) :
    okEntries (D.tear (.append f e) g) = okEntries (D g) := by
  by_cases hg : g = f
  · subst hg
    rw [disk_tear_append_self, okEntries_append_bad hb]
  · rw [disk_tear_append_ne _ _ hg]

/-- A torn append to a data file without a bad slot keeps a `Down` disk `Down`. -/
theorem down_tear {D : Disk} {a : Abs} {f : FileId} (hf : (0 : FileId) ≠ f)
    (hb : Slot.bad ∉ D f) (e : Entry) (h : Down D a) : Down (D.tear (.append f e)) a := by
  refine down_congr ?_ (okEntries_tear hb e 1) (okEntries_tear hb e 2) (okEntries_tear hb e 3) h
  rw [disk_tear_append_ne _ _ hf]

/-- Recovery from a commit cut after its delta: the receipt is regenerated. -/
theorem rebuild_commit_cut {m : Mem} {a : Abs} (h : MemRep m a) {e3 : List Entry} (t : Txn)
    (hr : e3.filterMap receiptOf = m.rcpts) (hp : e3.filterMap pinOf = m.pins) :
    rebuild m.hor (m.imgs.map imageEntry) ((m.deltas ++ [(m.len + 1, t)]).map deltaEntry) e3 =
      { m with
        cur := []
        deltas := m.deltas ++ [(m.len + 1, t)]
        rcpts := m.rcpts ++ [⟨m.len + 1, t.id, digest t⟩] } := by
  have hhl : m.hor ≤ m.len := by
    have := h.len_eq
    have := h.2.1
    have := h.1
    omega
  have hdel : (m.deltas ++ [(m.len + 1, t)]).filter (keepDelta m.hor) =
      m.deltas ++ [(m.len + 1, t)] := by
    rw [List.filter_append, h.filter_keepDelta]
    simp only [List.filter_cons, keepDelta, List.filter_nil]
    simp only [show m.hor < m.len + 1 by omega, decide_true, ↓reduceIte]
  have hmiss : missingReceipts m.rcpts.length (m.deltas ++ [(m.len + 1, t)]) =
      [deltaReceipt (m.len + 1, t)] :=
    missingReceipts_append_single t h.deltas_le (by unfold Mem.len; omega)
  unfold rebuild
  simp only [filterMap_imageOf_map, filterMap_deltaOf_map, hr, hp, h.filter_keepImage, hdel, hmiss]
  rfl

/-- A commit cut after its delta (the commit point) is `Down` for the state after the commit. -/
theorem down_commit_delta {d : Disk} {m : Mem} {a : Abs} (h : Live d m a) (t : Txn) :
    Down (d.apply (.append 2 (.txn (m.len + 1) t))) { a with log := a.log ++ [t] } := by
  obtain ⟨hm, _, h0, h1, h2, h3b, h3l, h3r, h3p⟩ := h
  have n02 : (0 : FileId) ≠ 2 := by decide
  have n12 : (1 : FileId) ≠ 2 := by decide
  have n32 : (3 : FileId) ≠ 2 := by decide
  refine down_iff.mpr ⟨m.hor, m.imgs.map imageEntry,
    (m.deltas ++ [(m.len + 1, t)]).map deltaEntry, (d 3).filterMap slotEntry,
    ?_, ?_, ?_, ?_, ?_, h3l⟩
  · rw [disk_apply_append_ne _ _ n02]; exact h0
  · rw [disk_apply_append_ne _ _ n12, h1, okEntries_map_ok]
  · rw [disk_apply_append_self, h2, ← okEntries_map_ok]
    simp [deltaEntry]
  · rw [disk_apply_append_ne _ _ n32]; exact okEntries_of_bad_not_mem h3b
  · rw [rebuild_commit_cut hm t h3r h3p]
    exact hm.commit t []

/-! ### Crashes after every write -/

theorem disk_crash_two_full (d : Disk) (w₁ w₂ : Write) (n : Nat) (b : Bool) :
    d.crash [w₁, w₂] (n + 2) b = d.applyAll [w₁, w₂] := by
  cases b <;> simp [Disk.crash]

theorem disk_crash_one_full (d : Disk) (w : Write) (n : Nat) (b : Bool) :
    d.crash [w] (n + 1) b = d.applyAll [w] := by
  cases b <;> simp [Disk.crash]

end Aegis.Proofs.SnapshotB
