import Aegis.Proofs.Common.AbsLemmas

/-! Engine B proof framework, layer 1: facts about the abstract run `Abs.run` alone (no engine).

* `Grows a a'`: the log of `a'` extends the log of `a`, every pin of `a` is a pin of `a'`, and the
  horizon does not go down. Every abstract step, event and run grows its state.
* `pre a l i`: the abstract state before index `i` of a resolved history `l`; `run_at` reads the
  answer at `i` and the state after it off `pre`.
* Inversion of the answers of `Abs.step` (`committed`, `receipts`, `snapshotted`, `value`, `ok`).
* `run_log_origin`: a transaction in the log was committed by an earlier event of the history. -/

namespace Aegis.Proofs.SnapshotB

open Aegis.Spec Aegis.Proofs.Common

/-! ### Growth of the abstract state -/

/-- `a'` extends `a`: log prefix, pins kept, horizon monotone. -/
def Grows (a a' : Abs) : Prop :=
  a.log <+: a'.log ∧ (∀ s ∈ a.pins, s ∈ a'.pins) ∧ a.horizon ≤ a'.horizon

theorem Grows.refl (a : Abs) : Grows a a :=
  ⟨List.prefix_refl _, fun _ h => h, Nat.le_refl _⟩

theorem Grows.trans {a b c : Abs} (h1 : Grows a b) (h2 : Grows b c) : Grows a c :=
  ⟨h1.1.trans h2.1, fun s hs => h2.2.1 s (h1.2.1 s hs), Nat.le_trans h1.2.2 h2.2.2⟩

theorem step_grows (a : Abs) (o : Op) : Grows a (a.step o).2 := by
  cases o with
  | commit t =>
    simp only [Abs.step]
    split
    · exact Grows.refl a
    · split
      · exact Grows.refl a
      · exact ⟨List.prefix_append _ _, fun _ h => h, Nat.le_refl _⟩
  | read k => exact Grows.refl a
  | readAt s k =>
    simp only [Abs.step]
    split <;> exact Grows.refl a
  | snapshot =>
    simp only [Abs.step]
    split
    · exact Grows.refl a
    · exact ⟨List.prefix_refl _, fun _ h => List.mem_append_left _ h, Nat.le_refl _⟩
  | checkpoint => exact Grows.refl a
  | compact c =>
    simp only [Abs.step]
    split
    · rename_i hc
      simp only [Bool.and_eq_true, decide_eq_true_eq] at hc
      exact ⟨List.prefix_refl _, fun _ h => h, hc.1⟩
    · exact Grows.refl a
  | audit => exact Grows.refl a

theorem event_grows (a : Abs) (e : Event) (b : Bool) : Grows a (a.event e b).2 := by
  cases e with
  | op o => exact step_grows a o
  | crash o k t =>
    cases b
    · exact Grows.refl a
    · exact step_grows a o
  | restart => exact Grows.refl a

theorem run_grows (a : Abs) (l : List (Event × Bool)) : Grows a (a.run l).2 := by
  induction l generalizing a with
  | nil => exact Grows.refl a
  | cons p l ih => exact (event_grows a p.1 p.2).trans (ih _)

theorem abs_run_length (a : Abs) (l : List (Event × Bool)) : (a.run l).1.length = l.length := by
  induction l generalizing a with
  | nil => rfl
  | cons p l ih => simp [Abs.run, ih]

/-! ### The state before an index -/

/-- The abstract state before index `i` of the resolved history `l`, started from `a`. -/
def pre (a : Abs) (l : List (Event × Bool)) (i : Nat) : Abs := (a.run (l.take i)).2

theorem pre_zero (a : Abs) (l : List (Event × Bool)) : pre a l 0 = a := by
  simp [pre, Abs.run]

theorem pre_grows (a : Abs) (l : List (Event × Bool)) {i j : Nat} (hij : i ≤ j) :
    Grows (pre a l i) (pre a l j) := by
  unfold pre
  have e : j = i + (j - i) := by omega
  rw [e, List.take_add, Abs.run_append]
  exact run_grows _ _

theorem pre_length (a : Abs) (l : List (Event × Bool)) : pre a l l.length = (a.run l).2 := by
  simp [pre]

/-- The answer at index `i` and the state after it. -/
theorem run_at {a : Abs} {l : List (Event × Bool)} {i : Nat} {e : Event} {b : Bool}
    (hi : l[i]? = some (e, b)) :
    (a.run l).1[i]? = some ((pre a l i).event e b).1 ∧
      pre a l (i + 1) = ((pre a l i).event e b).2 := by
  have hlt : i < l.length := by
    rcases Nat.lt_or_ge i l.length with h | h
    · exact h
    · rw [List.getElem?_eq_none h] at hi; cases hi
  have hget : l[i] = (e, b) := by
    rw [List.getElem?_eq_getElem hlt] at hi
    exact Option.some.inj hi
  have hsplit : l = l.take i ++ (e, b) :: l.drop (i + 1) := by
    conv => lhs; rw [← List.take_append_drop i l]
    rw [List.drop_eq_getElem_cons hlt, hget]
  constructor
  · have hrun : a.run l = a.run (l.take i ++ (e, b) :: l.drop (i + 1)) := congrArg _ hsplit
    have hlen' : (a.run (l.take i)).1.length = i := by
      rw [abs_run_length, List.length_take, Nat.min_eq_left (Nat.le_of_lt hlt)]
    rw [hrun, Abs.run_append, List.getElem?_append_right (by omega), hlen']
    simp [Abs.run, pre]
  · unfold pre
    rw [List.take_add_one, List.getElem?_eq_getElem hlt, hget]
    simp [Abs.run_append, Abs.run]

/-- An answer `some r` at index `i` comes from an operation event, answered by `Abs.step`. -/
theorem run_resp_some {a : Abs} {l : List (Event × Bool)} {i : Nat} {r : Resp}
    (h : (a.run l).1[i]? = some (some r)) :
    ∃ o b, l[i]? = some (.op o, b) ∧ ((pre a l i).step o).1 = r ∧
      pre a l (i + 1) = ((pre a l i).step o).2 := by
  have hlt : i < l.length := by
    rcases Nat.lt_or_ge i l.length with hl | hl
    · exact hl
    · rw [List.getElem?_eq_none (by rw [abs_run_length]; exact hl)] at h; cases h
  obtain ⟨⟨e, b⟩, hi⟩ : ∃ p, l[i]? = some p := ⟨_, List.getElem?_eq_getElem hlt⟩
  obtain ⟨h1, h2⟩ := run_at (a := a) hi
  rw [h1] at h
  cases e with
  | op o =>
    simp only [Abs.event, Option.some.injEq] at h
    exact ⟨o, b, hi, h, h2⟩
  | crash o k t => simp [Abs.event] at h
  | restart => simp [Abs.event] at h

/-- At an operation event the answer is `some` of the abstract answer. -/
theorem run_resp_op {a : Abs} {l : List (Event × Bool)} {i : Nat} {o : Op} {b : Bool}
    (hi : l[i]? = some (.op o, b)) :
    (a.run l).1[i]? = some (some ((pre a l i).step o).1) ∧
      pre a l (i + 1) = ((pre a l i).step o).2 := by
  obtain ⟨h1, h2⟩ := run_at (a := a) hi
  exact ⟨by simpa [Abs.event] using h1, by simpa [Abs.event] using h2⟩

/-! ### Resolved histories `h.zip res` -/

theorem zip_get {h : List Event} {res : List Bool} (hl : res.length = h.length) {i : Nat}
    {e : Event} (hi : h[i]? = some e) : ∃ b, (h.zip res)[i]? = some (e, b) := by
  have hlt : i < h.length := by
    rcases Nat.lt_or_ge i h.length with hh | hh
    · exact hh
    · rw [List.getElem?_eq_none hh] at hi; cases hi
  rw [zip_getElem?_of_length hl, hi]
  have hr : res[i]? = some res[i] := List.getElem?_eq_getElem (by omega)
  rw [hr]
  exact ⟨res[i], rfl⟩

theorem zip_get_fst {h : List Event} {res : List Bool} (hl : res.length = h.length) {i : Nat}
    {e : Event} {b : Bool} (hi : (h.zip res)[i]? = some (e, b)) : h[i]? = some e := by
  rw [zip_getElem?_of_length hl] at hi
  cases hh : h[i]? with
  | none => rw [hh] at hi; cases hi
  | some e' =>
    rw [hh] at hi
    cases hr : res[i]? with
    | none => rw [hr] at hi; cases hi
    | some b' =>
      rw [hr] at hi
      simp only [Option.bind_some, Option.map_some, Option.some.injEq, Prod.mk.injEq] at hi
      rw [hi.1]

/-! ### Inversion of the abstract answers -/

theorem receipts_append_one (l : List Txn) (t : Txn) :
    receipts (l ++ [t]) = receipts l ++ [⟨l.length + 1, t.id, digest t⟩] := by
  simp [receipts, receiptsFrom_append, receiptsFrom, Nat.add_comm]

theorem step_committed {a : Abs} {o : Op} {r : Receipt} (h : (a.step o).1 = .committed r) :
    ∃ t, o = .commit t ∧ findReceipt (receipts a.log) t.id = none ∧
      r = ⟨a.log.length + 1, t.id, digest t⟩ ∧ (a.step o).2 = { a with log := a.log ++ [t] } := by
  cases o with
  | commit t =>
    simp only [Abs.step] at h ⊢
    split at h
    · cases h
    · rename_i hv
      split at h
      · cases h
      · rename_i hf
        simp only [Resp.committed.injEq] at h
        refine ⟨t, rfl, hf, h.symm, ?_⟩
        simp only [hv, Bool.false_eq_true, ↓reduceIte]
  | read k => simp [Abs.step] at h
  | readAt s k =>
    simp only [Abs.step] at h
    split at h <;> cases h
  | snapshot => simp [Abs.step] at h
  | checkpoint => simp [Abs.step] at h
  | compact c =>
    simp only [Abs.step] at h
    split at h <;> cases h
  | audit => simp [Abs.step] at h

theorem step_committed_mem {a : Abs} {o : Op} {r : Receipt} (h : (a.step o).1 = .committed r) :
    r ∈ receipts (a.step o).2.log := by
  obtain ⟨t, _, _, hr, hs⟩ := step_committed h
  rw [hs, receipts_append_one, hr]
  exact List.mem_append_right _ (List.mem_singleton_self _)

theorem step_receipts {a : Abs} {o : Op} {rs : List Receipt} (h : (a.step o).1 = .receipts rs) :
    rs = receipts a.log := by
  cases o with
  | commit t =>
    simp only [Abs.step] at h
    split at h
    · cases h
    · split at h <;> cases h
  | read k => simp [Abs.step] at h
  | readAt s k =>
    simp only [Abs.step] at h
    split at h <;> cases h
  | snapshot => simp [Abs.step] at h
  | checkpoint => simp [Abs.step] at h
  | compact c =>
    simp only [Abs.step] at h
    split at h <;> cases h
  | audit =>
    simp only [Abs.step, Resp.receipts.injEq] at h
    exact h.symm

theorem step_snapshotted {a : Abs} {o : Op} {s : Nat} (h : (a.step o).1 = .snapshotted s) :
    s = a.log.length ∧ (a.step o).2.log = a.log ∧ s ∈ (a.step o).2.pins := by
  cases o with
  | commit t =>
    simp only [Abs.step] at h
    split at h
    · cases h
    · split at h <;> cases h
  | read k => simp [Abs.step] at h
  | readAt s k =>
    simp only [Abs.step] at h
    split at h <;> cases h
  | snapshot =>
    simp only [Abs.step, Resp.snapshotted.injEq] at h
    subst h
    refine ⟨rfl, ?_, ?_⟩
    · show (if a.pins.contains a.log.length then a
        else { a with pins := a.pins ++ [a.log.length] }).log = a.log
      split <;> rfl
    · show a.log.length ∈ (if a.pins.contains a.log.length then a
        else { a with pins := a.pins ++ [a.log.length] }).pins
      split
      · rename_i hc
        simpa using hc
      · exact List.mem_append_right _ (List.mem_singleton_self _)
  | checkpoint => simp [Abs.step] at h
  | compact c =>
    simp only [Abs.step] at h
    split at h <;> cases h
  | audit => simp [Abs.step] at h

theorem step_read_value (a : Abs) (k : Key) :
    (a.step (.read k)).1 = .value (lookup (materialize a.log) k) := rfl

theorem step_readAt_value {a : Abs} {s : Nat} {k : Key} {v : Option Val}
    (h : (a.step (.readAt s k)).1 = .value v) : v = lookup (materialize (a.log.take s)) k := by
  simp only [Abs.step] at h
  split at h
  · simp only [Resp.value.injEq] at h
    exact h.symm
  · cases h

theorem step_readAt_avail {a : Abs} {s : Nat} (k : Key) (h : a.available s = true) :
    (a.step (.readAt s k)).1 = .value (lookup (materialize (a.log.take s)) k) := by
  simp [Abs.step, h]

theorem step_compact_ok {a : Abs} {c : Nat} (h : (a.step (.compact c)).1 = .ok) :
    (a.step (.compact c)).2.horizon = c := by
  simp only [Abs.step] at h ⊢
  split at h
  · rename_i hc
    simp [hc]
  · cases h

theorem step_read_state (a : Abs) (k : Key) : (a.step (.read k)).2 = a := rfl

theorem step_checkpoint_state (a : Abs) : (a.step .checkpoint).2 = a := rfl

/-! ### Where the log's transactions come from -/

/-- Event `j` of `l` commits `t`: an operation `commit t`, or a crash during `commit t`. -/
def CommitsAt (l : List (Event × Bool)) (j : Nat) (t : Txn) : Prop :=
  (l[j]?.map Prod.fst = some (.op (.commit t))) ∨
    ∃ c tb, l[j]?.map Prod.fst = some (.crash (.commit t) c tb)

theorem step_log_mem {a : Abs} {o : Op} {t : Txn} (h : t ∈ (a.step o).2.log) :
    t ∈ a.log ∨ o = .commit t := by
  cases o with
  | commit t' =>
    simp only [Abs.step] at h
    split at h
    · exact Or.inl h
    · split at h
      · exact Or.inl h
      · simp only [List.mem_append, List.mem_singleton] at h
        rcases h with h | h
        · exact Or.inl h
        · exact Or.inr (by rw [h])
  | read k => exact Or.inl h
  | readAt s k =>
    simp only [Abs.step] at h
    split at h <;> exact Or.inl h
  | snapshot =>
    simp only [Abs.step] at h
    split at h <;> exact Or.inl h
  | checkpoint => exact Or.inl h
  | compact c =>
    simp only [Abs.step] at h
    split at h <;> exact Or.inl h
  | audit => exact Or.inl h

theorem run_log_origin {a : Abs} {l : List (Event × Bool)} {t : Txn}
    (h : t ∈ (a.run l).2.log) : t ∈ a.log ∨ ∃ j, j < l.length ∧ CommitsAt l j t := by
  induction l generalizing a with
  | nil => exact Or.inl h
  | cons p l ih =>
    obtain ⟨e, b⟩ := p
    rcases ih h with h1 | ⟨j, hj, hc⟩
    · have here : CommitsAt ((e, b) :: l) 0 t → t ∈ a.log ∨
          ∃ j, j < ((e, b) :: l).length ∧ CommitsAt ((e, b) :: l) j t :=
        fun hc => Or.inr ⟨0, by simp, hc⟩
      cases e with
      | op o =>
        rcases step_log_mem h1 with h2 | h2
        · exact Or.inl h2
        · subst h2; exact here (Or.inl rfl)
      | crash o k tb =>
        cases b
        · exact Or.inl h1
        · rcases step_log_mem h1 with h2 | h2
          · exact Or.inl h2
          · subst h2; exact here (Or.inr ⟨k, tb, rfl⟩)
      | restart => exact Or.inl h1
    · refine Or.inr ⟨j + 1, by simp; omega, ?_⟩
      unfold CommitsAt at hc ⊢
      simpa using hc

end Aegis.Proofs.SnapshotB
