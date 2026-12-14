import Aegis.Proofs.SnapshotB.Rel

/-! Engine B proof framework: structural lemmas shared by the engine facts.

* Lengths and receipts: `MemRep.len_eq` (`m.len = a.log.length`).
* `seqFrom` and `canonDeltas`: membership, projections, append, and the filters by sequence
  number that `replay`, compaction and recovery apply.
* Map representation `KVRep x y` (distinct keys in `x`, same lookups as `y`), kept by `applyTxn`.
* Images: `imageAt?`, `hasImage`, and the state views `Mem.base` and `Mem.stateAt` from `MemRep`.
* Disk writes on single files, readable entries (`okEntries`), the projections `imageOf`,
  `deltaOf`, `receiptOf`, `pinOf`, `slotEntry`, and `missingReceipts`.
* `Down` as an existential (`down_iff`), `rebuild` of a mirrored disk, and `rebuild` under
  recovery's replaces of files 1 and 2.
* Recovery's writes: the files after them (`recovered_file0` to `recovered_file3`), the mirror of
  the rebuilt memory (`mirror_recovered`), and a cut of them as a prefix of the three replaces
  (`crash_recoveryWrites`). -/

namespace Aegis.Proofs.SnapshotB

open Aegis.Spec Aegis.Impl.Snapshot Aegis.Proofs.Common

/-! ### Receipts and lengths -/

theorem length_receiptsFrom (n : Nat) (l : List Txn) : (receiptsFrom n l).length = l.length := by
  induction l generalizing n with
  | nil => rfl
  | cons t ts ih => simp [receiptsFrom, ih]

theorem length_receipts (l : List Txn) : (receipts l).length = l.length :=
  length_receiptsFrom 1 l

theorem MemRep.len_eq {m : Mem} {a : Abs} (h : MemRep m a) : m.len = a.log.length := by
  unfold Mem.len
  rw [h.2.2.1, length_receipts]

/-- The receipts after one more transaction. -/
theorem receipts_append_single (l : List Txn) (t : Txn) :
    receipts (l ++ [t]) = receipts l ++ [⟨l.length + 1, t.id, digest t⟩] := by
  simp only [receipts, receiptsFrom_append, receiptsFrom, Nat.add_comm 1 l.length]

/-! ### `seqFrom` and `canonDeltas` -/

theorem length_seqFrom (n : Nat) (l : List Txn) : (seqFrom n l).length = l.length := by
  induction l generalizing n with
  | nil => rfl
  | cons t ts ih => simp [seqFrom, ih]

theorem seqFrom_map_snd (n : Nat) (l : List Txn) : (seqFrom n l).map (·.2) = l := by
  induction l generalizing n with
  | nil => rfl
  | cons t ts ih => simp [seqFrom, ih]

theorem mem_seqFrom {n : Nat} {l : List Txn} {p : Nat × Txn} :
    p ∈ seqFrom n l ↔ n ≤ p.1 ∧ l[p.1 - n]? = some p.2 := by
  induction l generalizing n with
  | nil => simp [seqFrom]
  | cons t ts ih =>
    simp only [seqFrom, List.mem_cons, ih]
    constructor
    · rintro (rfl | ⟨h1, h2⟩)
      · simp
      · refine ⟨by omega, ?_⟩
        rw [show p.1 - n = (p.1 - (n + 1)) + 1 by omega, List.getElem?_cons_succ]
        exact h2
    · rintro ⟨h1, h2⟩
      by_cases e : p.1 = n
      · left
        rw [e, Nat.sub_self, List.getElem?_cons_zero, Option.some.injEq] at h2
        exact Prod.ext e h2.symm
      · right
        refine ⟨by omega, ?_⟩
        rw [show p.1 - n = (p.1 - (n + 1)) + 1 by omega, List.getElem?_cons_succ] at h2
        exact h2

theorem seqFrom_append (n : Nat) (l l' : List Txn) :
    seqFrom n (l ++ l') = seqFrom n l ++ seqFrom (n + l.length) l' := by
  induction l generalizing n with
  | nil => simp [seqFrom]
  | cons t ts ih =>
    simp only [List.cons_append, seqFrom, ih, List.length_cons]
    rw [show n + 1 + ts.length = n + (ts.length + 1) by omega]

/-- The deltas up to `s` (the filter of `replay`). -/
theorem seqFrom_filter_le (n s : Nat) (l : List Txn) :
    (seqFrom n l).filter (fun d => decide (d.1 ≤ s)) = seqFrom n (l.take (s + 1 - n)) := by
  induction l generalizing n with
  | nil => simp [seqFrom]
  | cons t ts ih =>
    by_cases hn : n ≤ s
    · rw [show s + 1 - n = (s - n) + 1 by omega, List.take_succ_cons]
      simp only [seqFrom, List.filter_cons, hn, decide_true, ↓reduceIte, ih]
      rw [show s + 1 - (n + 1) = s - n by omega]
    · rw [show s + 1 - n = 0 by omega, List.take_zero]
      simp only [seqFrom, List.filter_cons, hn, decide_false, Bool.false_eq_true, ↓reduceIte, ih]
      rw [show s + 1 - (n + 1) = 0 by omega, List.take_zero]
      rfl

/-- The deltas above `c` (the filter of compaction and recovery). -/
theorem seqFrom_filter_keepDelta (n c : Nat) (l : List Txn) :
    (seqFrom n l).filter (keepDelta c) = seqFrom (n + (c + 1 - n)) (l.drop (c + 1 - n)) := by
  induction l generalizing n with
  | nil => simp [seqFrom]
  | cons t ts ih =>
    by_cases hn : c < n
    · rw [show c + 1 - n = 0 by omega, Nat.add_zero, List.drop_zero]
      have := ih (n + 1)
      rw [show c + 1 - (n + 1) = 0 by omega, Nat.add_zero, List.drop_zero] at this
      simp only [seqFrom, List.filter_cons, keepDelta, hn, decide_true, ↓reduceIte]
      rw [this]
    · rw [show c + 1 - n = (c - n) + 1 by omega, List.drop_succ_cons]
      simp only [seqFrom, List.filter_cons, keepDelta, hn, decide_false, Bool.false_eq_true,
        ↓reduceIte]
      have := ih (n + 1)
      rw [show c + 1 - (n + 1) = c - n by omega,
        show n + 1 + (c - n) = n + (c - n + 1) by omega] at this
      simpa only [keepDelta] using this

theorem mem_canonDeltas {a : Abs} {p : Nat × Txn} (hp : p ∈ canonDeltas a) :
    a.horizon < p.1 ∧ a.log[p.1 - 1]? = some p.2 := by
  obtain ⟨h1, h2⟩ := mem_seqFrom.mp hp
  refine ⟨by omega, ?_⟩
  rw [List.getElem?_drop] at h2
  rw [show p.1 - 1 = a.horizon + (p.1 - (a.horizon + 1)) by omega]
  exact h2

theorem canonDeltas_seq_le {a : Abs} {p : Nat × Txn} (hp : p ∈ canonDeltas a) :
    p.1 ≤ a.log.length := by
  obtain ⟨h1, h2⟩ := mem_canonDeltas hp
  obtain ⟨hl, _⟩ := List.getElem?_eq_some_iff.mp h2
  omega

/-- The deltas after one more transaction. -/
theorem canonDeltas_append_single {a : Abs} (t : Txn) (h : a.horizon ≤ a.log.length) :
    canonDeltas { a with log := a.log ++ [t] } = canonDeltas a ++ [(a.log.length + 1, t)] := by
  unfold canonDeltas
  simp only [List.drop_append_of_le_length h, seqFrom_append, List.length_drop]
  rw [show a.horizon + 1 + (a.log.length - a.horizon) = a.log.length + 1 by omega]
  rfl

theorem canonDeltas_filter_keepDelta (a : Abs) :
    (canonDeltas a).filter (keepDelta a.horizon) = canonDeltas a := by
  rw [List.filter_eq_self]
  intro p hp
  simp only [keepDelta, decide_eq_true_eq]
  exact (mem_canonDeltas hp).1

/-- Compaction's filter: the deltas above `c` are those of `seqFrom (c + 1) (log.drop c)`. -/
theorem canonDeltas_filter_keepDelta_of_le {a : Abs} {c : Nat} (hc : a.horizon ≤ c) :
    (canonDeltas a).filter (keepDelta c) = seqFrom (c + 1) (a.log.drop c) := by
  unfold canonDeltas
  rw [seqFrom_filter_keepDelta, List.drop_drop,
    show a.horizon + 1 + (c + 1 - (a.horizon + 1)) = c + 1 by omega,
    show a.horizon + (c + 1 - (a.horizon + 1)) = c by omega]

/-- `replay`'s filter at `s` between the horizon and the length. -/
theorem canonDeltas_filter_le_map_snd {a : Abs} {s : Nat} (hs : a.horizon ≤ s) :
    ((canonDeltas a).filter (fun d => decide (d.1 ≤ s))).map (·.2) =
      (a.log.drop a.horizon).take (s - a.horizon) := by
  unfold canonDeltas
  rw [seqFrom_filter_le, seqFrom_map_snd, show s + 1 - (a.horizon + 1) = s - a.horizon by omega]

/-! ### Map representation -/

/-- `x` represents the map `y`: distinct keys and the same lookups everywhere. -/
def KVRep (x y : KV) : Prop := keysDistinct (x.map (·.1)) = true ∧ ∀ k, lookup x k = lookup y k

theorem lookup_upsert (m : KV) (kv : Key × Val) (k : Key) :
    lookup (upsert m kv) k = if kv.1 = k then some kv.2 else lookup m k := by
  induction m with
  | nil => simp [upsert, lookup]
  | cons p rest ih =>
    obtain ⟨k', v'⟩ := p
    obtain ⟨k₀, v₀⟩ := kv
    by_cases h1 : k' = k₀
    · subst h1
      by_cases h2 : k' = k
      · simp [upsert, lookup, h2]
      · simp [upsert, lookup, h2]
    · simp only [upsert, h1, ↓reduceIte, lookup, ih]
      by_cases h2 : k' = k
      · subst h2
        simp [Ne.symm h1]
      · simp [h2]

theorem lookup_foldl_upsert_congr {x y : KV} (h : ∀ k, lookup x k = lookup y k)
    (ws : List (Key × Val)) (k : Key) :
    lookup (ws.foldl upsert x) k = lookup (ws.foldl upsert y) k := by
  induction ws generalizing x y with
  | nil => exact h k
  | cons p ws ih =>
    exact ih (fun k' => by rw [lookup_upsert, lookup_upsert, h k'])

theorem lookup_foldl_applyTxn_congr {x y : KV} (h : ∀ k, lookup x k = lookup y k)
    (l : List Txn) (k : Key) :
    lookup (l.foldl applyTxn x) k = lookup (l.foldl applyTxn y) k := by
  induction l generalizing x y with
  | nil => exact h k
  | cons t ts ih => exact ih (fun k' => lookup_foldl_upsert_congr h t.writes k')

theorem KVRep.foldl_applyTxn {x y : KV} (h : KVRep x y) (l : List Txn) :
    KVRep (l.foldl applyTxn x) (l.foldl applyTxn y) := by
  refine ⟨?_, lookup_foldl_applyTxn_congr h.2 l⟩
  rw [keysDistinct_iff]
  exact nodup_foldl_applyTxn l x ((keysDistinct_iff _).mp h.1)

theorem KVRep.applyTxn {x y : KV} (h : KVRep x y) (t : Txn) :
    KVRep (applyTxn x t) (applyTxn y t) :=
  h.foldl_applyTxn [t]

theorem KVRep.nil : KVRep [] [] := ⟨rfl, fun _ => rfl⟩

theorem KVRep.of_image {a : Abs} {s : Nat} {kv : KV} (h : Admissible a (.image s kv)) :
    KVRep kv (materialize (a.log.take s)) :=
  ⟨h.2.2.1, lookup_eq_of_keys h.2.2.2⟩

/-- A cache representing the current state satisfies `CurRep`. -/
theorem KVRep.curRep {m : Mem} {a : Abs} (h : KVRep m.cur (materialize a.log)) : CurRep m a :=
  ⟨h.1, fun k _ => h.2 k⟩

theorem CurRep.kvRep {m : Mem} {a : Abs} (h : CurRep m a) : KVRep m.cur (materialize a.log) :=
  ⟨h.1, lookup_eq_of_keys h.2⟩

/-! ### Images and state views -/

theorem admissible_image {a : Abs} {p : Nat × KV} :
    Admissible a (imageEntry p) ↔
      (p.1 ∈ a.pins ∨ a.horizon ≤ p.1) ∧ p.1 ≤ a.log.length ∧
        keysDistinct (p.2.map (·.1)) = true ∧
        ∀ k ∈ p.2.map (·.1) ++ (materialize (a.log.take p.1)).map (·.1),
          lookup p.2 k = lookup (materialize (a.log.take p.1)) k :=
  Iff.rfl

theorem imageAt?_mem {imgs : List (Nat × KV)} {s : Nat} {kv : KV}
    (h : imageAt? imgs s = some kv) : (s, kv) ∈ imgs := by
  unfold imageAt? at h
  obtain ⟨p, hp, rfl⟩ := Option.map_eq_some_iff.mp h
  have e : p.1 = s := by simpa using List.find?_some hp
  have hm := List.mem_of_find?_eq_some hp
  rw [← e]
  exact hm

theorem imageAt?_of_hasImage {imgs : List (Nat × KV)} {s : Nat} (h : hasImage imgs s = true) :
    ∃ kv, imageAt? imgs s = some kv := by
  unfold hasImage at h
  unfold imageAt?
  have : (imgs.find? fun p => p.1 == s).isSome := by
    rw [List.find?_isSome]
    exact List.any_eq_true.mp h
  obtain ⟨p, hp⟩ := Option.isSome_iff_exists.mp this
  exact ⟨p.2, by rw [hp]; rfl⟩

theorem hasImage_iff {imgs : List (Nat × KV)} {s : Nat} :
    hasImage imgs s = true ↔ ∃ p ∈ imgs, p.1 = s := by
  simp [hasImage]

/-- A stored image at `s` represents the true state at `s`. -/
theorem MemRep.image_rep {m : Mem} {a : Abs} (h : MemRep m a) {s : Nat} {kv : KV}
    (hi : imageAt? m.imgs s = some kv) : KVRep kv (materialize (a.log.take s)) :=
  KVRep.of_image (h.2.2.2.2.2.1 _ (imageAt?_mem hi))

/-- A stored image lies within the log. -/
theorem MemRep.image_le {m : Mem} {a : Abs} (h : MemRep m a) {s : Nat}
    (hi : hasImage m.imgs s = true) : s ≤ a.log.length := by
  obtain ⟨p, hp, rfl⟩ := hasImage_iff.mp hi
  exact (h.2.2.2.2.2.1 p hp).2.1

theorem MemRep.base_rep {m : Mem} {a : Abs} (h : MemRep m a) :
    KVRep m.base (materialize (a.log.take a.horizon)) := by
  unfold Mem.base
  cases e : imageAt? m.imgs m.hor with
  | some kv =>
    rw [← h.1]
    exact h.image_rep e
  | none =>
    have h0 : a.horizon = 0 := by
      by_cases hp : 0 < a.horizon
      · obtain ⟨kv, hkv⟩ := imageAt?_of_hasImage (h.1 ▸ h.2.2.2.2.2.2.1 hp)
        rw [hkv] at e
        cases e
      · omega
    rw [h0]
    exact KVRep.nil

/-- The state view `stateAt s` is the true state at every pinned `s` and every `s` between the
horizon and the length (the readable `s`). -/
theorem MemRep.stateAt_rep {m : Mem} {a : Abs} (h : MemRep m a) {s : Nat}
    (hs : s ∈ a.pins ∨ (a.horizon ≤ s ∧ s ≤ a.log.length)) :
    KVRep (m.stateAt s) (materialize (a.log.take s)) := by
  unfold Mem.stateAt
  by_cases hh : m.hor ≤ s
  · simp only [hh, ↓reduceIte]
    rw [h.1] at hh
    have hsl : s ≤ a.log.length := by
      rcases hs with hp | ⟨_, hl⟩
      · exact h.image_le (h.2.2.2.2.2.2.2 s hp)
      · exact hl
    unfold replay
    rw [h.2.2.2.2.1, canonDeltas_filter_le_map_snd hh]
    have := h.base_rep.foldl_applyTxn ((a.log.drop a.horizon).take (s - a.horizon))
    rwa [foldl_take_drop, show a.horizon + (s - a.horizon) = s by omega] at this
  · simp only [hh, ↓reduceIte]
    rw [h.1] at hh
    have hp : s ∈ a.pins := by
      rcases hs with hp | ⟨hl, _⟩
      · exact hp
      · exact absurd hl hh
    obtain ⟨kv, hkv⟩ := imageAt?_of_hasImage (h.2.2.2.2.2.2.2 s hp)
    rw [hkv]
    exact h.image_rep hkv

theorem MemRep.stateAt_len {m : Mem} {a : Abs} (h : MemRep m a) :
    KVRep (m.stateAt m.len) (materialize a.log) := by
  have e := h.len_eq
  have := h.stateAt_rep (s := m.len) (Or.inr ⟨by have := h.2.1; omega, by omega⟩)
  rw [e, List.take_length] at this
  rw [e]
  exact this

/-! ### Disk writes on one file -/

theorem disk_apply_replace_self (d : Disk) (f : FileId) (es : List Entry) :
    d.apply (.replace f es) f = es.map .ok := by
  simp [Disk.apply]

theorem disk_apply_replace_ne (d : Disk) {f g : FileId} (es : List Entry) (h : g ≠ f) :
    d.apply (.replace f es) g = d g := by
  simp [Disk.apply, h]

theorem disk_apply_append_self (d : Disk) (f : FileId) (e : Entry) :
    d.apply (.append f e) f = d f ++ [.ok e] := by
  simp [Disk.apply]

theorem disk_apply_append_ne (d : Disk) {f g : FileId} (e : Entry) (h : g ≠ f) :
    d.apply (.append f e) g = d g := by
  simp [Disk.apply, h]

theorem disk_tear_append_self (d : Disk) (f : FileId) (e : Entry) :
    d.tear (.append f e) f = d f ++ [.bad] := by
  simp [Disk.tear]

theorem disk_tear_append_ne (d : Disk) {f g : FileId} (e : Entry) (h : g ≠ f) :
    d.tear (.append f e) g = d g := by
  simp [Disk.tear, h]

theorem disk_tear_replace (d : Disk) (f : FileId) (es : List Entry) :
    d.tear (.replace f es) = d :=
  rfl

/-! ### Readable entries and projections -/

theorem okEntries_map_ok (l : List Entry) : okEntries (l.map Slot.ok) = some l := by
  induction l with
  | nil => rfl
  | cons e rest ih => simp [okEntries, ih]

/-- One trailing bad slot (a torn append) is dropped. -/
theorem okEntries_map_ok_append_bad (l : List Entry) :
    okEntries (l.map Slot.ok ++ [Slot.bad]) = some l := by
  induction l with
  | nil => rfl
  | cons e rest ih => simp [okEntries, ih]

theorem map_ok_filterMap_slotEntry {l : List Slot} (h : Slot.bad ∉ l) :
    (l.filterMap slotEntry).map Slot.ok = l := by
  induction l with
  | nil => rfl
  | cons s rest ih =>
    cases s with
    | bad => exact absurd List.mem_cons_self h
    | ok e =>
      have h' : Slot.bad ∉ rest := fun hm => h (List.mem_cons_of_mem _ hm)
      simp [slotEntry, ih h']

theorem okEntries_of_bad_not_mem {l : List Slot} (h : Slot.bad ∉ l) :
    okEntries l = some (l.filterMap slotEntry) := by
  conv => lhs; rw [← map_ok_filterMap_slotEntry h]
  exact okEntries_map_ok _

theorem filterMap_slotEntry_map_ok (l : List Entry) : (l.map Slot.ok).filterMap slotEntry = l := by
  induction l with
  | nil => rfl
  | cons e rest ih => simp [slotEntry, ih]

theorem bad_not_mem_map_ok (l : List Entry) : Slot.bad ∉ l.map Slot.ok := by
  simp

theorem filterMap_imageOf_map (l : List (Nat × KV)) :
    (l.map imageEntry).filterMap imageOf = l := by
  induction l with
  | nil => rfl
  | cons p rest ih => simp [imageEntry, imageOf, ih]

theorem filterMap_deltaOf_map (l : List (Nat × Txn)) :
    (l.map deltaEntry).filterMap deltaOf = l := by
  induction l with
  | nil => rfl
  | cons p rest ih => simp [deltaEntry, deltaOf, ih]

theorem filterMap_receiptOf_map_receipt (l : List Receipt) :
    (l.map Entry.receipt).filterMap receiptOf = l := by
  induction l with
  | nil => rfl
  | cons r rest ih => simp [receiptOf, ih]

theorem filterMap_pinOf_map_receipt (l : List Receipt) :
    (l.map Entry.receipt).filterMap pinOf = [] := by
  simp [pinOf]

theorem all_ledgerEntry_map_receipt (l : List Receipt) :
    (l.map Entry.receipt).all ledgerEntry = true := by
  simp [ledgerEntry]

theorem manifestHorizon_eq_some {l : List Slot} {h : Nat} (e : manifestHorizon l = some h) :
    l = [] ∧ h = 0 ∨ l = [.ok (.horizon h)] := by
  unfold manifestHorizon at e
  split at e
  · cases e
    exact Or.inl ⟨rfl, rfl⟩
  · cases e
    exact Or.inr rfl
  · cases e

/-- No receipt is missing when every delta is within the receipt count. -/
theorem missingReceipts_eq_nil {n : Nat} {ds : List (Nat × Txn)} (h : ∀ p ∈ ds, p.1 ≤ n) :
    missingReceipts n ds = [] := by
  unfold missingReceipts
  rw [List.filter_eq_nil_iff.mpr]
  · rfl
  · intro p hp
    have := h p hp
    simp only [decide_eq_true_eq]
    omega

/-- The receipt of one delta above the receipt count is missing. -/
theorem missingReceipts_append_single {n s : Nat} {ds : List (Nat × Txn)} (t : Txn)
    (h : ∀ p ∈ ds, p.1 ≤ n) (hs : n < s) :
    missingReceipts n (ds ++ [(s, t)]) = [deltaReceipt (s, t)] := by
  unfold missingReceipts
  rw [List.filter_append, List.filter_eq_nil_iff.mpr]
  · simp [hs]
  · intro p hp
    have := h p hp
    simp only [decide_eq_true_eq]
    omega

/-! ### `Down` and `rebuild` -/

theorem down_iff {d : Disk} {a : Abs} :
    Down d a ↔ ∃ h e1 e2 e3, manifestHorizon (d 0) = some h ∧ okEntries (d 1) = some e1 ∧
      okEntries (d 2) = some e2 ∧ okEntries (d 3) = some e3 ∧
      MemRep (rebuild h e1 e2 e3) a ∧ e3.all ledgerEntry = true := by
  unfold Down
  constructor
  · intro H
    split at H
    · rename_i h e1 e2 e3 h0 h1 h2 h3
      exact ⟨h, e1, e2, e3, h0, h1, h2, h3, H⟩
    · exact H.elim
  · rintro ⟨h, e1, e2, e3, h0, h1, h2, h3, H⟩
    rw [h0, h1, h2, h3]
    exact H

/-- `MemRep` ignores the cache. -/
theorem memRep_with_cur {m : Mem} {a : Abs} (c : KV) : MemRep { m with cur := c } a ↔ MemRep m a :=
  Iff.rfl

/-- Recovery rebuilds a represented memory from its mirror (up to the cache). -/
theorem rebuild_mirror {m : Mem} {a : Abs} {e3 : List Entry} (h : MemRep m a)
    (hr : e3.filterMap receiptOf = m.rcpts) (hp : e3.filterMap pinOf = m.pins) :
    rebuild m.hor (m.imgs.map imageEntry) (m.deltas.map deltaEntry) e3 = { m with cur := [] } := by
  obtain ⟨hh, hle, hrc, hpi, hd, hi, _, _⟩ := h
  have himgs : m.imgs.filter (keepImage m.hor m.pins) = m.imgs := by
    rw [List.filter_eq_self]
    intro p hm
    have := (hi p hm).1
    rw [hh, hpi]
    simp only [keepImage, Bool.or_eq_true, decide_eq_true_eq, List.contains_iff_mem]
    exact this.symm
  have hdel : m.deltas.filter (keepDelta m.hor) = m.deltas := by
    rw [hd, hh]
    exact canonDeltas_filter_keepDelta a
  have hmiss : missingReceipts m.rcpts.length m.deltas = [] := by
    apply missingReceipts_eq_nil
    intro p hm
    rw [hrc, length_receipts]
    rw [hd] at hm
    exact canonDeltas_seq_le hm
  unfold rebuild
  simp only [filterMap_imageOf_map, filterMap_deltaOf_map, hr, hp, himgs, hdel, hmiss,
    List.append_nil]

/-- Rebuilding after recovery's replace of file 1 gives the same memory. -/
theorem rebuild_replace_imgs (h : Nat) (e1 e2 e3 : List Entry) :
    rebuild h ((rebuild h e1 e2 e3).imgs.map imageEntry) e2 e3 = rebuild h e1 e2 e3 := by
  simp only [rebuild, filterMap_imageOf_map, List.filter_filter, Bool.and_self]

/-- Rebuilding after recovery's replace of file 2 gives the same memory. -/
theorem rebuild_replace_deltas (h : Nat) (e1 e2 e3 : List Entry) :
    rebuild h e1 ((rebuild h e1 e2 e3).deltas.map deltaEntry) e3 = rebuild h e1 e2 e3 := by
  simp only [rebuild, filterMap_deltaOf_map, List.filter_filter, Bool.and_self]

/-- Rebuilding after recovery's replaces of files 1 and 2 gives the same memory. -/
theorem rebuild_replace_imgs_deltas (h : Nat) (e1 e2 e3 : List Entry) :
    rebuild h ((rebuild h e1 e2 e3).imgs.map imageEntry)
      ((rebuild h e1 e2 e3).deltas.map deltaEntry) e3 = rebuild h e1 e2 e3 := by
  simp only [rebuild, filterMap_imageOf_map, filterMap_deltaOf_map, List.filter_filter,
    Bool.and_self]

/-! ### Recovery's writes -/

theorem recoveryWrites_length (h : Nat) (e1 e2 e3 : List Entry) :
    (recoveryWrites h e1 e2 e3).length = 3 :=
  rfl

theorem recovered_file0 (d : Disk) (h : Nat) (e1 e2 e3 : List Entry) :
    d.applyAll (recoveryWrites h e1 e2 e3) 0 = d 0 := by
  simp [recoveryWrites, Disk.applyAll, Disk.apply]

theorem recovered_file1 (d : Disk) (h : Nat) (e1 e2 e3 : List Entry) :
    d.applyAll (recoveryWrites h e1 e2 e3) 1 =
      ((rebuild h e1 e2 e3).imgs.map imageEntry).map Slot.ok := by
  simp [recoveryWrites, Disk.applyAll, Disk.apply]

theorem recovered_file2 (d : Disk) (h : Nat) (e1 e2 e3 : List Entry) :
    d.applyAll (recoveryWrites h e1 e2 e3) 2 =
      ((rebuild h e1 e2 e3).deltas.map deltaEntry).map Slot.ok := by
  simp [recoveryWrites, Disk.applyAll, Disk.apply]

theorem recovered_file3 (d : Disk) (h : Nat) (e1 e2 e3 : List Entry) :
    d.applyAll (recoveryWrites h e1 e2 e3) 3 =
      (e3 ++ (missingReceipts (e3.filterMap receiptOf).length
        (rebuild h e1 e2 e3).deltas).map Entry.receipt).map Slot.ok := by
  simp [recoveryWrites, Disk.applyAll, Disk.apply]

/-- After recovery's writes the disk mirrors the rebuilt memory (whatever its cache). -/
theorem mirror_recovered {d : Disk} {h : Nat} {e1 e2 e3 : List Entry} (c : KV)
    (h0 : manifestHorizon (d 0) = some h) (hl : e3.all ledgerEntry = true) :
    Mirror (d.applyAll (recoveryWrites h e1 e2 e3)) { rebuild h e1 e2 e3 with cur := c } := by
  unfold Mirror
  simp only [recovered_file0, recovered_file1, recovered_file2, recovered_file3,
    filterMap_slotEntry_map_ok, List.all_append, List.filterMap_append,
    filterMap_receiptOf_map_receipt, filterMap_pinOf_map_receipt, List.append_nil, hl,
    all_ledgerEntry_map_receipt, Bool.and_self]
  refine ⟨h0, ?_, ?_, bad_not_mem_map_ok _, ?_, ?_, ?_⟩ <;> trivial

/-- A crash before the last of recovery's writes leaves the disk with the first `k` replaces
applied (a replace is never torn). -/
theorem crash_recoveryWrites (d : Disk) (h : Nat) (e1 e2 e3 : List Entry) (k : Nat) (b : Bool) :
    d.crash (recoveryWrites h e1 e2 e3) k b = d.applyAll ((recoveryWrites h e1 e2 e3).take k) := by
  unfold Disk.crash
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
