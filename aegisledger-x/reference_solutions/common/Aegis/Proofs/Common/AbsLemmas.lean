import Aegis.Spec

/-! Shared lemmas about the abstract model and the storage model of the trusted
specification. Nothing here mentions an engine. Names live in `Aegis.Proofs.Common`; the
storage lemmas are `disk_*` rather than `Disk.*` so that no name is declared inside
`Aegis.Spec`. -/

namespace Aegis.Proofs.Common

open Aegis.Spec

variable {α β : Type _}

/-! ### Generic list facts -/

theorem take_of_prefix {l l' : List α} (p : l <+: l') {s : Nat} (hs : s ≤ l.length) :
    l'.take s = l.take s := by
  obtain ⟨t, rfl⟩ := p
  exact List.take_append_of_le_length hs

theorem zip_getElem?_of_length {h : List α} {res : List β} (hl : res.length = h.length) (i : Nat) :
    (h.zip res)[i]? = (h[i]?).bind fun e => (res[i]?).map fun b => (e, b) := by
  induction h generalizing res i with
  | nil =>
    cases res with
    | nil => simp
    | cons b res' => simp at hl
  | cons a h' ih =>
    cases res with
    | nil => simp at hl
    | cons b res' =>
      have hl' : res'.length = h'.length := by simpa using hl
      cases i with
      | zero => simp
      | succ i => simpa using ih hl' i

/-! ### Abstract model -/

theorem materialize_append (l : List Txn) (t : Txn) :
    materialize (l ++ [t]) = applyTxn (materialize l) t := by
  simp [materialize, List.foldl_append]

theorem materialize_append_list (l l' : List Txn) :
    materialize (l ++ l') = l'.foldl applyTxn (materialize l) := by
  simp [materialize, List.foldl_append]

theorem foldl_take_drop (log : List Txn) (h k : Nat) :
    ((log.drop h).take k).foldl applyTxn (materialize (log.take h)) =
      materialize (log.take (h + k)) := by
  rw [List.take_add, materialize_append_list]

theorem receiptsFrom_append (n : Nat) (l l' : List Txn) :
    receiptsFrom n (l ++ l') = receiptsFrom n l ++ receiptsFrom (n + l.length) l' := by
  induction l generalizing n with
  | nil => simp [receiptsFrom]
  | cons t ts ih =>
    have e : n + 1 + ts.length = n + (ts.length + 1) := by omega
    simp [receiptsFrom, ih, e]

theorem receiptsFrom_take (n k : Nat) (l : List Txn) :
    (receiptsFrom n l).take k = receiptsFrom n (l.take k) := by
  induction l generalizing n k with
  | nil => simp [receiptsFrom]
  | cons t ts ih =>
    cases k with
    | zero => simp [receiptsFrom]
    | succ k => simp [receiptsFrom, ih]

theorem receipts_take_drop (log : List Txn) (h : Nat) (hh : h ≤ log.length) :
    receipts (log.take h) ++ receiptsFrom (h + 1) (log.drop h) = receipts log := by
  have h1 := receiptsFrom_append 1 (log.take h) (log.drop h)
  rw [List.take_append_drop, List.length_take, Nat.min_eq_left hh, Nat.add_comm 1 h] at h1
  exact h1.symm

theorem receipts_prefix {l l' : List Txn} (p : l <+: l') : receipts l <+: receipts l' := by
  obtain ⟨t, rfl⟩ := p
  exact ⟨receiptsFrom (1 + l.length) t, by simp [receipts, receiptsFrom_append]⟩

theorem mem_receipts_take {log : List Txn} {h : Nat} {r : Receipt} :
    r ∈ receipts (log.take h) → r ∈ receipts log := by
  intro hr
  exact (receipts_prefix (List.take_prefix h log)).subset hr

theorem receiptsFrom_txnId (n : Nat) (l : List Txn) (r : Receipt) :
    r ∈ receiptsFrom n l → ∃ t ∈ l, r.txnId = t.id := by
  induction l generalizing n with
  | nil => simp [receiptsFrom]
  | cons t ts ih =>
    intro hr
    simp only [receiptsFrom, List.mem_cons] at hr
    rcases hr with rfl | hr
    · exact ⟨t, List.mem_cons_self, rfl⟩
    · obtain ⟨t', ht', e⟩ := ih (n + 1) hr
      exact ⟨t', List.mem_cons_of_mem _ ht', e⟩

theorem exists_receiptsFrom_txnId (n : Nat) (l : List Txn) (t : Txn) (ht : t ∈ l) :
    ∃ r ∈ receiptsFrom n l, r.txnId = t.id := by
  induction l generalizing n with
  | nil => simp at ht
  | cons t' ts ih =>
    rcases List.mem_cons.mp ht with h | ht
    · subst h
      exact ⟨⟨n, t.id, digest t⟩, by simp [receiptsFrom], rfl⟩
    · obtain ⟨r, hr, e⟩ := ih (n + 1) ht
      exact ⟨r, by simp [receiptsFrom, hr], e⟩

theorem findReceipt_none_iff (log : List Txn) (id : Nat) :
    findReceipt (receipts log) id = none ↔ ∀ t ∈ log, t.id ≠ id := by
  unfold findReceipt
  rw [List.find?_eq_none]
  constructor
  · intro h t ht e
    obtain ⟨r, hr, hid⟩ := exists_receiptsFrom_txnId 1 log t ht
    exact h r hr (by simp [hid, e])
  · intro h r hr hb
    obtain ⟨t, ht, e⟩ := receiptsFrom_txnId 1 log r hr
    exact h t ht (by simpa [e] using hb)

theorem keysDistinct_iff (l : List Key) : keysDistinct l = true ↔ l.Nodup := by
  induction l with
  | nil => simp [keysDistinct]
  | cons k ks ih => simp [keysDistinct, ih]

theorem upsert_keys (m : KV) (kv : Key × Val) :
    (upsert m kv).map (·.1) =
      if kv.1 ∈ m.map (·.1) then m.map (·.1) else m.map (·.1) ++ [kv.1] := by
  induction m with
  | nil => simp [upsert]
  | cons p rest ih =>
    obtain ⟨k', v'⟩ := p
    by_cases h : k' = kv.1
    · simp [upsert, h]
    · simp only [upsert, h, ite_false, List.map_cons, ih]
      by_cases hm : kv.1 ∈ rest.map (·.1)
      · simp [hm]
      · have : ¬ kv.1 = k' := fun e => h e.symm
        simp [hm, this]

theorem mem_upsert_keys (m : KV) (kv : Key × Val) (a : Key) :
    a ∈ (upsert m kv).map (·.1) ↔ a ∈ m.map (·.1) ∨ a = kv.1 := by
  rw [upsert_keys]
  by_cases h : kv.1 ∈ m.map (·.1)
  · simp only [h, ite_true]
    constructor
    · exact Or.inl
    · rintro (h' | rfl)
      · exact h'
      · exact h
  · simp [h]

theorem nodup_upsert_keys {m : KV} (kv : Key × Val) (h : (m.map (·.1)).Nodup) :
    ((upsert m kv).map (·.1)).Nodup := by
  rw [upsert_keys]
  by_cases hm : kv.1 ∈ m.map (·.1)
  · simpa [hm] using h
  · simp only [hm, ite_false]
    rw [List.nodup_append]
    refine ⟨h, List.nodup_cons.mpr ⟨by simp, List.nodup_nil⟩, ?_⟩
    intro a ha b hb e
    rw [List.mem_singleton] at hb
    subst hb
    exact hm (e ▸ ha)

theorem nodup_foldl_upsert (ws : List (Key × Val)) (m : KV) (h : (m.map (·.1)).Nodup) :
    ((ws.foldl upsert m).map (·.1)).Nodup := by
  induction ws generalizing m with
  | nil => simpa using h
  | cons p ws ih => exact ih _ (nodup_upsert_keys p h)

theorem nodup_foldl_applyTxn (l : List Txn) (m : KV) (h : (m.map (·.1)).Nodup) :
    ((l.foldl applyTxn m).map (·.1)).Nodup := by
  induction l generalizing m with
  | nil => simpa using h
  | cons t ts ih => exact ih _ (nodup_foldl_upsert t.writes m h)

theorem keysDistinct_materialize (l : List Txn) :
    keysDistinct ((materialize l).map (·.1)) = true := by
  rw [keysDistinct_iff]
  exact nodup_foldl_applyTxn l [] (by simp)

theorem lookup_upsert_some {m : KV} {kv : Key × Val} {k : Key} {v : Val}
    (h : lookup (upsert m kv) k = some v) : lookup m k = some v ∨ kv = (k, v) := by
  induction m with
  | nil =>
    obtain ⟨a, b⟩ := kv
    by_cases hk : a = k
    · subst hk
      simp [upsert, lookup] at h
      simp [lookup, h]
    · simp [upsert, lookup, hk] at h
  | cons p rest ih =>
    obtain ⟨k', v'⟩ := p
    obtain ⟨a, b⟩ := kv
    by_cases hka : k' = a
    · subst hka
      simp only [upsert, ↓reduceIte] at h
      by_cases hk : k' = k
      · simp [lookup, hk] at h
        exact Or.inr (Prod.ext hk h)
      · simp [lookup, hk] at h
        left
        simp [lookup, hk, h]
    · simp only [upsert, hka, ↓reduceIte] at h
      by_cases hk : k' = k
      · simp [lookup, hk] at h
        left
        simp [lookup, hk, h]
      · simp [lookup, hk] at h
        rcases ih h with h1 | h1
        · left
          simp [lookup, hk, h1]
        · exact Or.inr h1

theorem lookup_foldl_upsert_some (ws : List (Key × Val)) (m : KV) {k : Key} {v : Val}
    (h : lookup (ws.foldl upsert m) k = some v) : lookup m k = some v ∨ (k, v) ∈ ws := by
  induction ws generalizing m with
  | nil => exact Or.inl (by simpa using h)
  | cons p ws ih =>
    rcases ih _ h with h1 | h1
    · rcases lookup_upsert_some h1 with h2 | h2
      · exact Or.inl h2
      · exact Or.inr (by simp [h2])
    · exact Or.inr (List.mem_cons_of_mem _ h1)

theorem lookup_foldl_applyTxn_some (l : List Txn) (m : KV) {k : Key} {v : Val}
    (h : lookup (l.foldl applyTxn m) k = some v) :
    lookup m k = some v ∨ ∃ t ∈ l, (k, v) ∈ t.writes := by
  induction l generalizing m with
  | nil => exact Or.inl (by simpa using h)
  | cons t ts ih =>
    rcases ih _ h with h1 | h1
    · rcases lookup_foldl_upsert_some t.writes m h1 with h2 | h2
      · exact Or.inl h2
      · exact Or.inr ⟨t, List.mem_cons_self, h2⟩
    · obtain ⟨t', ht', h3⟩ := h1
      exact Or.inr ⟨t', List.mem_cons_of_mem _ ht', h3⟩

theorem lookup_materialize_some {l : List Txn} {k : Key} {v : Val} :
    lookup (materialize l) k = some v → ∃ t ∈ l, (k, v) ∈ t.writes := by
  intro h
  rcases lookup_foldl_applyTxn_some l [] h with h1 | h1
  · simp [lookup] at h1
  · exact h1

theorem lookup_isSome_iff_mem (m : KV) (k : Key) :
    (lookup m k).isSome = true ↔ k ∈ m.map (·.1) := by
  induction m with
  | nil => simp [lookup]
  | cons p rest ih =>
    obtain ⟨k', v'⟩ := p
    by_cases h : k' = k
    · simp [lookup, h]
    · simp [lookup, h, ih, Ne.symm h]

theorem mem_keys_foldl_upsert (ws : List (Key × Val)) (m : KV) (a : Key) :
    a ∈ (ws.foldl upsert m).map (·.1) ↔ a ∈ m.map (·.1) ∨ ∃ p ∈ ws, p.1 = a := by
  induction ws generalizing m with
  | nil => simp
  | cons p ws ih =>
    rw [List.foldl_cons, ih, mem_upsert_keys]
    simp only [List.mem_cons]
    constructor
    · rintro ((h | h) | ⟨q, hq, e⟩)
      · exact Or.inl h
      · exact Or.inr ⟨p, Or.inl rfl, h.symm⟩
      · exact Or.inr ⟨q, Or.inr hq, e⟩
    · rintro (h | ⟨q, hq | hq, e⟩)
      · exact Or.inl (Or.inl h)
      · subst hq; exact Or.inl (Or.inr e.symm)
      · exact Or.inr ⟨q, hq, e⟩

theorem mem_keys_foldl_applyTxn (l : List Txn) (m : KV) (a : Key) :
    a ∈ (l.foldl applyTxn m).map (·.1) ↔
      a ∈ m.map (·.1) ∨ ∃ t ∈ l, ∃ p ∈ t.writes, p.1 = a := by
  induction l generalizing m with
  | nil => simp
  | cons t ts ih =>
    rw [List.foldl_cons, ih]
    simp only [applyTxn, mem_keys_foldl_upsert, List.mem_cons]
    constructor
    · rintro ((h | ⟨p, hp, e⟩) | ⟨t', ht', q, hq, e⟩)
      · exact Or.inl h
      · exact Or.inr ⟨t, Or.inl rfl, p, hp, e⟩
      · exact Or.inr ⟨t', Or.inr ht', q, hq, e⟩
    · rintro (h | ⟨t', rfl | ht', q, hq, e⟩)
      · exact Or.inl (Or.inl h)
      · exact Or.inl (Or.inr ⟨q, hq, e⟩)
      · exact Or.inr ⟨t', ht', q, hq, e⟩

theorem lookup_materialize_isSome {l : List Txn} {t : Txn} {k : Key} {v : Val} :
    t ∈ l → (k, v) ∈ t.writes → (lookup (materialize l) k).isSome = true := by
  intro ht hw
  rw [lookup_isSome_iff_mem]
  exact (mem_keys_foldl_applyTxn l [] k).mpr (Or.inr ⟨t, ht, (k, v), hw, rfl⟩)

/-! ### Storage model -/

theorem disk_applyAll_append (d : Disk) (ws ws' : List Write) :
    d.applyAll (ws ++ ws') = (d.applyAll ws).applyAll ws' := by
  simp [Disk.applyAll, List.foldl_append]

theorem disk_crash_append (d : Disk) (rws ws : List Write) (k : Nat) (b : Bool) :
    d.crash (rws ++ ws) k b =
      if k < rws.length then d.crash rws k b
      else (d.applyAll rws).crash ws (k - rws.length) b := by
  by_cases hk : k < rws.length
  · simp only [hk, ↓reduceIte]
    unfold Disk.crash
    rw [List.take_append_of_le_length (Nat.le_of_lt hk), List.getElem?_append_left hk]
  · simp only [hk, ↓reduceIte]
    have hk' : rws.length ≤ k := Nat.le_of_not_lt hk
    unfold Disk.crash
    rw [List.take_append, List.take_of_length_le hk', List.getElem?_append_right hk',
      disk_applyAll_append]

theorem disk_crash_nil (d : Disk) (k : Nat) (b : Bool) : d.crash [] k b = d := by
  simp [Disk.crash, Disk.applyAll]

theorem disk_crash_single_replace (d : Disk) (f : FileId) (es : List Entry) (k : Nat) (b : Bool) :
    d.crash [.replace f es] k b = if k = 0 then d else d.apply (.replace f es) := by
  cases k with
  | zero => simp [Disk.crash, Disk.applyAll, Disk.tear]
  | succ n => simp [Disk.crash, Disk.applyAll]

theorem disk_crash_single_append (d : Disk) (f : FileId) (e : Entry) (k : Nat) (b : Bool) :
    d.crash [.append f e] k b =
      if k = 0 then (if b then d.tear (.append f e) else d) else d.apply (.append f e) := by
  cases k with
  | zero => cases b <;> simp [Disk.crash, Disk.applyAll]
  | succ n => simp [Disk.crash, Disk.applyAll]

theorem disk_crash_two_replace (d : Disk) (w₁ w₂ : Write) (h₁ : w₁.isAppend = false)
    (h₂ : w₂.isAppend = false) (k : Nat) (b : Bool) :
    d.crash [w₁, w₂] k b =
      if k = 0 then d else if k = 1 then d.apply w₁ else (d.apply w₁).apply w₂ := by
  have tear_replace : ∀ (e : Disk) (w : Write), w.isAppend = false → e.tear w = e := by
    intro e w hw
    cases w with
    | append f x => simp [Write.isAppend] at hw
    | replace f es => rfl
  match k with
  | 0 => simp [Disk.crash, Disk.applyAll, tear_replace _ _ h₁]
  | 1 => simp [Disk.crash, Disk.applyAll, tear_replace _ _ h₂]
  | n + 2 => simp [Disk.crash, Disk.applyAll]

end Aegis.Proofs.Common

/-! The shared lemmas use only the allowed axioms (`propext`, `Classical.choice`,
`Quot.sound`); three representative ones are pinned here. -/

/-- info: 'Aegis.Proofs.Common.materialize_append' depends on axioms: [propext, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Common.materialize_append

/-- info: 'Aegis.Proofs.Common.lookup_materialize_some' depends on axioms: [propext] -/
#guard_msgs in
#print axioms Aegis.Proofs.Common.lookup_materialize_some

/-- info: 'Aegis.Proofs.Common.disk_crash_append' depends on axioms: [propext, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Common.disk_crash_append
