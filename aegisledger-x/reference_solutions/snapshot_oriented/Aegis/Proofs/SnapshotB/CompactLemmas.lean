import Aegis.Proofs.SnapshotB.OpsLemmas

/-! Engine B proof framework: lemmas for compaction (`compact c`) and its crash cuts.

Compaction's writes split in two (`compact_eq`): the optional image at `c` (`compactPre`), then
three replaces (`compactTail`) computed from the memory with that image added
(`{ m with imgs := m.withImage c }`, which stores an image at `c`: `hasImage_withImage`). So the
proofs go through that memory:

* `live_withImage`: after the optional image the disk is live for the memory with the image and
  the old abstract state (the image of `stateAt c` is admissible: `admissible_stateAt`).
* From a live memory `M` that stores an image at `c`, with `horizon ≤ c ≤ length`:
  - `MemRep.compact`: the memory after the replaces (`compactMem M c`) represents
    `{ a with horizon := c }`;
  - `compactTail_live`: after all three replaces the disk is live for it;
  - `down_compact_manifest`: once the manifest replace has landed (the commit point), with or
    without the images replace, the disk is `Down` for `{ a with horizon := c }`, because
    recovery's filters at the new horizon compute exactly the compacted memory
    (`rebuild_compact`);
  - `crash_compactTail`: a cut of the replaces is a prefix of them (a replace is never torn).

`EngineFacts.compactTail_cut` combines these with `live_down` (a crash before the manifest
leaves the live disk). -/

namespace Aegis.Proofs.SnapshotB

open Aegis.Spec Aegis.Impl.Snapshot Aegis.Proofs.Common

/-- Compaction's optional first write: the image at `c` unless one is stored. -/
def compactPre (m : Mem) (c : Nat) : List Write :=
  if hasImage m.imgs c then [] else [.append 1 (.image c (m.stateAt c))]

/-- Compaction's three replaces, from a memory that stores an image at `c`: the manifest (the
commit point), the images the new horizon keeps, the deltas above it. -/
def compactTail (m : Mem) (c : Nat) : List Write :=
  [.replace 0 [.horizon c], .replace 1 ((m.imgs.filter (keepImage c m.pins)).map imageEntry),
   .replace 2 ((m.deltas.filter (keepDelta c)).map deltaEntry)]

/-- The memory after compaction's replaces. -/
def compactMem (m : Mem) (c : Nat) : Mem :=
  { m with
    imgs := m.imgs.filter (keepImage c m.pins)
    deltas := m.deltas.filter (keepDelta c)
    hor := c }

/-! ### The operation -/

/-- An accepted compaction: its writes and its memory, through the memory with the image at `c`. -/
theorem compact_eq {m : Mem} {a : Abs} {c : Nat} (hm : MemRep m a) (hc1 : a.horizon ≤ c)
    (hc2 : c ≤ a.log.length) :
    m.compact c = (.ok, compactPre m c ++ compactTail { m with imgs := m.withImage c } c,
      compactMem { m with imgs := m.withImage c } c) := by
  have h1 : m.hor ≤ c := by rw [hm.1]; exact hc1
  have h2 : c ≤ m.len := by rw [hm.len_eq]; exact hc2
  unfold Mem.compact
  simp only [h1, h2, decide_true, Bool.and_self, ↓reduceIte]
  rfl

/-- A rejected compaction writes nothing and keeps the memory. -/
theorem compact_rejected {m : Mem} {a : Abs} {c : Nat} (hm : MemRep m a)
    (hc : ¬ (a.horizon ≤ c ∧ c ≤ a.log.length)) : m.compact c = (.rejected, [], m) := by
  have hb : (decide (m.hor ≤ c) && decide (c ≤ m.len)) = false := by
    rw [hm.1, hm.len_eq]
    simpa using hc
  unfold Mem.compact
  simp only [hb, Bool.false_eq_true, ↓reduceIte]

theorem abs_compact_eq {a : Abs} {c : Nat} (hc1 : a.horizon ≤ c) (hc2 : c ≤ a.log.length) :
    a.step (.compact c) = (.ok, { a with horizon := c }) := by
  simp only [Abs.step, hc1, hc2, decide_true, Bool.and_self, ↓reduceIte]

theorem abs_compact_rejected {a : Abs} {c : Nat} (hc : ¬ (a.horizon ≤ c ∧ c ≤ a.log.length)) :
    a.step (.compact c) = (.rejected, a) := by
  have hb : (decide (a.horizon ≤ c) && decide (c ≤ a.log.length)) = false := by
    simpa using hc
  simp only [Abs.step, hb, Bool.false_eq_true, ↓reduceIte]

/-! ### Images -/

/-- An image kept by compaction's filter. -/
theorem hasImage_filter_keepImage {imgs : List (Nat × KV)} {c s : Nat} {pins : List Nat}
    (hi : hasImage imgs s = true) (hk : c ≤ s ∨ s ∈ pins) :
    hasImage (imgs.filter (keepImage c pins)) s = true := by
  obtain ⟨p, hp, rfl⟩ := hasImage_iff.mp hi
  refine hasImage_iff.mpr ⟨p, List.mem_filter.mpr ⟨hp, ?_⟩, rfl⟩
  simp only [keepImage, Bool.or_eq_true, decide_eq_true_eq, List.contains_iff_mem]
  exact hk

theorem hasImage_withImage (m : Mem) (c : Nat) : hasImage (m.withImage c) c = true := by
  unfold Mem.withImage
  cases hi : hasImage m.imgs c
  · simp only [Bool.false_eq_true, ↓reduceIte]
    exact hasImage_append_self _ _ _
  · simp only [↓reduceIte]
    exact hi

/-- The image of the state at `c` is admissible for `horizon ≤ c ≤ length`. -/
theorem admissible_stateAt {m : Mem} {a : Abs} {c : Nat} (h : MemRep m a) (hc1 : a.horizon ≤ c)
    (hc2 : c ≤ a.log.length) : Admissible a (.image c (m.stateAt c)) := by
  have r := h.stateAt_rep (Or.inr ⟨hc1, hc2⟩)
  exact ⟨Or.inr hc1, hc2, r.1, fun k _ => r.2 k⟩

/-- After compaction's optional image the disk is live for the memory with the image. -/
theorem live_withImage {d : Disk} {m : Mem} {a : Abs} {c : Nat} (h : Live d m a)
    (hc1 : a.horizon ≤ c) (hc2 : c ≤ a.log.length) :
    Live (d.applyAll (compactPre m c)) { m with imgs := m.withImage c } a := by
  obtain ⟨hm, hc, hd⟩ := h
  unfold compactPre Mem.withImage
  cases hi : hasImage m.imgs c
  · simp only [Bool.false_eq_true, ↓reduceIte]
    exact ⟨hm.add_image (admissible_stateAt hm hc1 hc2), hc, hd.append_image _ _⟩
  · simp only [↓reduceIte]
    exact ⟨hm, hc, hd⟩

/-! ### The compacted memory -/

/-- The compacted memory represents the abstract state at the new horizon. -/
theorem MemRep.compact {M : Mem} {a : Abs} {c : Nat} (h : MemRep M a)
    (hi : hasImage M.imgs c = true) (hc1 : a.horizon ≤ c) (hc2 : c ≤ a.log.length) :
    MemRep (compactMem M c) { a with horizon := c } := by
  obtain ⟨hh, hle, hrc, hpi, hd, hadm, hhor, hpin⟩ := h
  refine ⟨rfl, hc2, hrc, hpi, ?_, ?_, fun _ => hasImage_filter_keepImage hi (Or.inl (Nat.le_refl c)),
    fun s hs => hasImage_filter_keepImage (hpin s hs) (Or.inr (hpi ▸ hs))⟩
  · show M.deltas.filter (keepDelta c) = canonDeltas { a with horizon := c }
    rw [hd, canonDeltas_filter_keepDelta_of_le hc1]
    rfl
  · intro p hp
    obtain ⟨hp, hk⟩ := List.mem_filter.mp hp
    obtain ⟨_, h2, h3, h4⟩ := hadm p hp
    refine ⟨?_, h2, h3, h4⟩
    simp only [keepImage, Bool.or_eq_true, decide_eq_true_eq, List.contains_iff_mem] at hk
    rw [hpi] at hk
    exact hk.symm

/-- After the three replaces the disk mirrors the compacted memory (file 3 is untouched). -/
theorem mirror_compactTail {D : Disk} {M : Mem} (h : Mirror D M) (c : Nat) :
    Mirror (D.applyAll (compactTail M c)) (compactMem M c) := by
  obtain ⟨_, _, _, h3b, h3l, h3r, h3p⟩ := h
  have e3 : D.applyAll (compactTail M c) 3 = D 3 := by
    simp [compactTail, Disk.applyAll, Disk.apply]
  refine ⟨?_, ?_, ?_, ?_, ?_, ?_, ?_⟩
  · simp [compactTail, Disk.applyAll, Disk.apply, manifestHorizon, compactMem]
  · simp [compactTail, Disk.applyAll, Disk.apply, compactMem]
  · simp [compactTail, Disk.applyAll, Disk.apply, compactMem]
  · rw [e3]; exact h3b
  · rw [e3]; exact h3l
  · rw [e3]; exact h3r
  · rw [e3]; exact h3p

theorem compactTail_live {D : Disk} {M : Mem} {a : Abs} {c : Nat} (h : Live D M a)
    (hi : hasImage M.imgs c = true) (hc1 : a.horizon ≤ c) (hc2 : c ≤ a.log.length) :
    Live (D.applyAll (compactTail M c)) (compactMem M c) { a with horizon := c } :=
  ⟨h.1.compact hi hc1 hc2, h.2.1, mirror_compactTail h.2.2 c⟩

/-! ### Recovery after the manifest replace -/

/-- Recovery at the new horizon, from file 1 holding `is` (whose kept images are `M`'s kept
images) and file 2 holding `M`'s deltas, rebuilds the compacted memory. -/
theorem rebuild_compact {M : Mem} {a : Abs} {e3 : List Entry} (h : MemRep M a) (c : Nat)
    (hr : e3.filterMap receiptOf = M.rcpts) (hp : e3.filterMap pinOf = M.pins)
    {is : List (Nat × KV)}
    (his : is.filter (keepImage c M.pins) = M.imgs.filter (keepImage c M.pins)) :
    rebuild c (is.map imageEntry) (M.deltas.map deltaEntry) e3 = { compactMem M c with cur := [] } := by
  have hmiss : missingReceipts M.rcpts.length (M.deltas.filter (keepDelta c)) = [] := by
    apply missingReceipts_eq_nil
    intro p hp'
    exact h.deltas_le p (List.mem_filter.mp hp').1
  unfold rebuild
  simp only [filterMap_imageOf_map, filterMap_deltaOf_map, hr, hp, his, hmiss, List.append_nil]
  rfl

/-- The disk after the manifest replace and possibly the images replace is `Down` for the
compacted state. -/
theorem down_compact_manifest {D D' : Disk} {M : Mem} {a : Abs} {c : Nat} (h : Live D M a)
    (hi : hasImage M.imgs c = true) (hc1 : a.horizon ≤ c) (hc2 : c ≤ a.log.length)
    {is : List (Nat × KV)}
    (his : is.filter (keepImage c M.pins) = M.imgs.filter (keepImage c M.pins))
    (h0 : D' 0 = [.ok (.horizon c)]) (h1 : D' 1 = (is.map imageEntry).map Slot.ok)
    (h2 : D' 2 = D 2) (h3 : D' 3 = D 3) :
    Down D' { a with horizon := c } := by
  obtain ⟨hm, _, _, _, hd2, h3b, h3l, h3r, h3p⟩ := h
  refine down_iff.mpr ⟨c, is.map imageEntry, M.deltas.map deltaEntry, (D 3).filterMap slotEntry,
    ?_, ?_, ?_, ?_, ?_, h3l⟩
  · rw [h0]; rfl
  · rw [h1, okEntries_map_ok]
  · rw [h2, hd2, okEntries_map_ok]
  · rw [h3]; exact okEntries_of_bad_not_mem h3b
  · rw [rebuild_compact hm c h3r h3p his]
    exact hm.compact hi hc1 hc2

/-- A cut of the three replaces is a prefix of them (a replace is never torn). -/
theorem crash_compactTail (D : Disk) (M : Mem) (c k : Nat) (b : Bool) :
    D.crash (compactTail M c) k b = D.applyAll ((compactTail M c).take k) := by
  unfold Disk.crash compactTail
  cases b with
  | false => rfl
  | true =>
    simp only [↓reduceIte]
    match k with
    | 0 => rfl
    | 1 => rfl
    | 2 => rfl
    | n + 3 => rfl

end Aegis.Proofs.SnapshotB
