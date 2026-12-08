import Aegis.Spec
import Aegis.Proofs.Common.AbsLemmas

/-! Facts about runs of the trusted abstract model (`Abs.run`) over resolved event
histories. Abstract only: nothing here mentions an engine. Names live in
`Aegis.Proofs.Kit`; no name is declared inside `Aegis.Spec`. -/

namespace Aegis.Proofs.Kit

open Aegis.Spec

/-- Well-formedness of an abstract state: the horizon and every pin lie within the log. -/
def absWF (a : Abs) : Prop := a.horizon ≤ a.log.length ∧ ∀ s ∈ a.pins, s ≤ a.log.length

theorem absWF_init : absWF Abs.init := by
  simp [absWF, Abs.init]

/-- One operation only extends the log, raises the horizon and adds pins. -/
theorem absStep_mono (a : Abs) (o : Op) :
    a.log <+: (a.step o).2.log ∧ a.horizon ≤ (a.step o).2.horizon ∧
      ∀ s ∈ a.pins, s ∈ (a.step o).2.pins := by
  cases o with
  | commit t =>
    simp only [Abs.step]
    split
    · simp
    · split
      · simp
      · simp
  | read k => simp [Abs.step]
  | readAt s k =>
    simp only [Abs.step]
    split <;> simp
  | snapshot =>
    simp only [Abs.step]
    split
    · simp
    · exact ⟨by simp, Nat.le_refl _, fun s hs => by simp [hs]⟩
  | checkpoint => simp [Abs.step]
  | compact c =>
    simp only [Abs.step]
    split
    · rename_i hc
      simp only [Bool.and_eq_true, decide_eq_true_eq] at hc
      simp [hc.1]
    · simp
  | audit => simp [Abs.step]

theorem absWF_step {a : Abs} (o : Op) (h : absWF a) : absWF (a.step o).2 := by
  obtain ⟨h1, h2⟩ := h
  cases o with
  | commit t =>
    simp only [Abs.step]
    split
    · exact ⟨h1, h2⟩
    · split
      · exact ⟨h1, h2⟩
      · simp only [absWF, List.length_append, List.length_cons, List.length_nil]
        refine ⟨by omega, fun s hs => ?_⟩
        have := h2 s hs
        omega
  | read k => simpa [Abs.step, absWF] using ⟨h1, h2⟩
  | readAt s k =>
    simp only [Abs.step]
    split <;> exact ⟨h1, h2⟩
  | snapshot =>
    simp only [Abs.step]
    split
    · exact ⟨h1, h2⟩
    · refine ⟨h1, fun s hs => ?_⟩
      simp only [List.mem_append, List.mem_singleton] at hs
      rcases hs with hs | hs
      · exact h2 s hs
      · show s ≤ a.log.length
        omega
  | checkpoint => exact ⟨h1, h2⟩
  | compact c =>
    simp only [Abs.step]
    split
    · rename_i hc
      simp only [Bool.and_eq_true, decide_eq_true_eq] at hc
      exact ⟨hc.2, h2⟩
    · exact ⟨h1, h2⟩
  | audit => exact ⟨h1, h2⟩

theorem absWF_event {a : Abs} (e : Event) (b : Bool) (h : absWF a) :
    absWF (a.event e b).2 := by
  cases e with
  | op o => exact absWF_step o h
  | crash o k tb =>
    simp only [Abs.event]
    split
    · exact absWF_step o h
    · exact h
  | restart => exact h

theorem absEvent_mono (a : Abs) (e : Event) (b : Bool) :
    a.log <+: (a.event e b).2.log ∧ a.horizon ≤ (a.event e b).2.horizon ∧
      ∀ s ∈ a.pins, s ∈ (a.event e b).2.pins := by
  cases e with
  | op o => exact absStep_mono a o
  | crash o k tb =>
    simp only [Abs.event]
    split
    · exact absStep_mono a o
    · exact ⟨List.prefix_refl _, Nat.le_refl _, fun s hs => hs⟩
  | restart => exact ⟨List.prefix_refl _, Nat.le_refl _, fun s hs => hs⟩

theorem absEvent_op_some (a : Abs) (o : Op) (b : Bool) :
    (a.event (.op o) b).1 = some (a.step o).1 := rfl

/-- The abstract state before event `i` of a resolved history. -/
def absAt (a : Abs) (hr : List (Event × Bool)) (i : Nat) : Abs := (a.run (hr.take i)).2

theorem absRun_length (a : Abs) (hr : List (Event × Bool)) :
    (a.run hr).1.length = hr.length := by
  induction hr generalizing a with
  | nil => simp [Abs.run]
  | cons x es ih =>
    obtain ⟨e, b⟩ := x
    simp [Abs.run, ih]

theorem absAt_zero (a : Abs) (hr : List (Event × Bool)) : absAt a hr 0 = a := by
  simp [absAt, Abs.run]

theorem absAt_cons_succ (a : Abs) (e : Event) (b : Bool) (es : List (Event × Bool)) (i : Nat) :
    absAt a ((e, b) :: es) (i + 1) = absAt (a.event e b).2 es i := by
  simp [absAt, Abs.run]

theorem absRun_getElem? (a : Abs) (hr : List (Event × Bool)) (i : Nat) (hi : i < hr.length) :
    (a.run hr).1[i]? = some ((absAt a hr i).event hr[i].1 hr[i].2).1 := by
  induction hr generalizing a i with
  | nil => simp at hi
  | cons x es ih =>
    obtain ⟨e, b⟩ := x
    cases i with
    | zero => simp [Abs.run, absAt_zero]
    | succ i =>
      have hi' : i < es.length := by simpa using hi
      rw [absAt_cons_succ]
      simpa [Abs.run] using ih (a.event e b).2 i hi'

theorem absAt_succ (a : Abs) (hr : List (Event × Bool)) (i : Nat) (hi : i < hr.length) :
    absAt a hr (i + 1) = ((absAt a hr i).event hr[i].1 hr[i].2).2 := by
  induction hr generalizing a i with
  | nil => simp at hi
  | cons x es ih =>
    obtain ⟨e, b⟩ := x
    cases i with
    | zero => simp [absAt_cons_succ, absAt_zero]
    | succ i =>
      have hi' : i < es.length := by simpa using hi
      rw [absAt_cons_succ, absAt_cons_succ]
      simpa using ih (a.event e b).2 i hi'

/-- `absRun_getElem?` with the event and its resolution given by a lookup. -/
theorem absRun_getElem?_of {a : Abs} {hr : List (Event × Bool)} {i : Nat} {e : Event} {b : Bool}
    (hx : hr[i]? = some (e, b)) :
    (a.run hr).1[i]? = some ((absAt a hr i).event e b).1 := by
  obtain ⟨hi, h2⟩ := List.getElem?_eq_some_iff.1 hx
  have h := absRun_getElem? a hr i hi
  rw [h2] at h
  exact h

theorem absAt_succ_of {a : Abs} {hr : List (Event × Bool)} {i : Nat} {e : Event} {b : Bool}
    (hx : hr[i]? = some (e, b)) :
    absAt a hr (i + 1) = ((absAt a hr i).event e b).2 := by
  obtain ⟨hi, h2⟩ := List.getElem?_eq_some_iff.1 hx
  have h := absAt_succ a hr i hi
  rw [h2] at h
  exact h

theorem absAt_final (a : Abs) (hr : List (Event × Bool)) : absAt a hr hr.length = (a.run hr).2 := by
  simp [absAt]

theorem absAt_of_length_le (a : Abs) (hr : List (Event × Bool)) {i : Nat} (hi : hr.length ≤ i) :
    absAt a hr i = (a.run hr).2 := by
  simp [absAt, List.take_of_length_le hi]

theorem absAt_succ_mono (a : Abs) (hr : List (Event × Bool)) (i : Nat) :
    (absAt a hr i).log <+: (absAt a hr (i + 1)).log ∧
      (absAt a hr i).horizon ≤ (absAt a hr (i + 1)).horizon ∧
      ∀ s ∈ (absAt a hr i).pins, s ∈ (absAt a hr (i + 1)).pins := by
  by_cases hi : i < hr.length
  · rw [absAt_succ a hr i hi]
    exact absEvent_mono _ _ _
  · have h1 := absAt_of_length_le a hr (i := i) (by omega)
    have h2 := absAt_of_length_le a hr (i := i + 1) (by omega)
    rw [h1, h2]
    exact ⟨List.prefix_refl _, Nat.le_refl _, fun s hs => hs⟩

theorem absAt_mono (a : Abs) (hr : List (Event × Bool)) {i j : Nat} (hij : i ≤ j) :
    (absAt a hr i).log <+: (absAt a hr j).log ∧ (absAt a hr i).horizon ≤ (absAt a hr j).horizon ∧
      ∀ s ∈ (absAt a hr i).pins, s ∈ (absAt a hr j).pins := by
  obtain ⟨k, rfl⟩ := Nat.exists_eq_add_of_le hij
  induction k with
  | zero => exact ⟨List.prefix_refl _, Nat.le_refl _, fun s hs => hs⟩
  | succ k ih =>
    obtain ⟨h1, h2, h3⟩ := ih (by omega)
    obtain ⟨g1, g2, g3⟩ := absAt_succ_mono a hr (i + k)
    exact ⟨h1.trans g1, Nat.le_trans h2 g2, fun s hs => g3 s (h3 s hs)⟩

theorem absAt_wf (hr : List (Event × Bool)) (i : Nat) : absWF (absAt Abs.init hr i) := by
  induction i with
  | zero => rw [absAt_zero]; exact absWF_init
  | succ i ih =>
    by_cases hi : i < hr.length
    · rw [absAt_succ _ hr i hi]
      exact absWF_event _ _ ih
    · rw [absAt_of_length_le _ hr (i := i + 1) (by omega)]
      rw [absAt_of_length_le _ hr (i := i) (by omega)] at ih
      exact ih

/-- A transaction is in the log only if a commit event of it, applied or crashed, came
earlier in the history. -/
theorem absEvent_log_mem (a : Abs) (e : Event) (b : Bool) (t : Txn)
    (h : t ∈ (a.event e b).2.log) :
    t ∈ a.log ∨ e = .op (.commit t) ∨ ∃ k tb, e = .crash (.commit t) k tb := by
  have step_mem : ∀ o : Op, t ∈ (a.step o).2.log → t ∈ a.log ∨ o = .commit t := by
    intro o ho
    cases o with
    | commit t' =>
      simp only [Abs.step] at ho
      split at ho
      · exact Or.inl ho
      · split at ho
        · exact Or.inl ho
        · simp only [List.mem_append, List.mem_singleton] at ho
          rcases ho with ho | ho
          · exact Or.inl ho
          · exact Or.inr (by rw [ho])
    | read k => exact Or.inl (by simpa [Abs.step] using ho)
    | readAt s k =>
      simp only [Abs.step] at ho
      split at ho <;> exact Or.inl ho
    | snapshot =>
      simp only [Abs.step] at ho
      split at ho <;> exact Or.inl ho
    | checkpoint => exact Or.inl (by simpa [Abs.step] using ho)
    | compact c =>
      simp only [Abs.step] at ho
      split at ho <;> exact Or.inl ho
    | audit => exact Or.inl (by simpa [Abs.step] using ho)
  cases e with
  | op o =>
    rcases step_mem o h with h1 | h1
    · exact Or.inl h1
    · exact Or.inr (Or.inl (by rw [h1]))
  | crash o k tb =>
    simp only [Abs.event] at h
    split at h
    · rcases step_mem o h with h1 | h1
      · exact Or.inl h1
      · exact Or.inr (Or.inr ⟨k, tb, by rw [h1]⟩)
    · exact Or.inl h
  | restart => exact Or.inl h

theorem absAt_provenance (hr : List (Event × Bool)) (i : Nat) (t : Txn) :
    t ∈ (absAt Abs.init hr i).log → ∃ j, j < i ∧ ∃ b',
      (hr[j]? = some (.op (.commit t), b') ∨
        ∃ k tb, hr[j]? = some (.crash (.commit t) k tb, b')) := by
  induction i with
  | zero =>
    intro h
    rw [absAt_zero] at h
    simp [Abs.init] at h
  | succ i ih =>
    intro h
    by_cases hi : i < hr.length
    · rw [absAt_succ _ hr i hi] at h
      rcases absEvent_log_mem _ _ _ _ h with h1 | h1 | ⟨k, tb, h1⟩
      · obtain ⟨j, hj, hb⟩ := ih h1
        exact ⟨j, by omega, hb⟩
      · refine ⟨i, by omega, hr[i].2, Or.inl ?_⟩
        have hget : hr[i]? = some hr[i] := by simp
        rw [hget, ← h1]
      · refine ⟨i, by omega, hr[i].2, Or.inr ⟨k, tb, ?_⟩⟩
        have hget : hr[i]? = some hr[i] := by simp
        rw [hget, ← h1]
    · rw [absAt_of_length_le _ hr (i := i + 1) (by omega)] at h
      rw [← absAt_of_length_le _ hr (i := i) (by omega)] at h
      obtain ⟨j, hj, hb⟩ := ih h
      exact ⟨j, by omega, hb⟩

theorem absRun_noCrash (a : Abs) (h : List Event) (hn : NoCrash h) (res : List Bool)
    (hres : h.length ≤ res.length) :
    a.run (h.zip res) = a.run (h.zip (List.replicate h.length false)) := by
  induction h generalizing a res with
  | nil => simp [Abs.run]
  | cons e es ih =>
    cases res with
    | nil => simp at hres
    | cons b rs =>
      have hn' : NoCrash es := by
        simp only [NoCrash, List.all_cons, Bool.and_eq_true] at hn ⊢
        exact hn.2
      have hres' : es.length ≤ rs.length := by simpa using hres
      have he : e.isCrash = false := by
        simp only [NoCrash, List.all_cons, Bool.and_eq_true, Bool.not_eq_true'] at hn
        exact hn.1
      have hev : a.event e b = a.event e false := by
        cases e with
        | op o => rfl
        | crash o k tb => simp [Event.isCrash] at he
        | restart => rfl
      rw [List.length_cons, List.replicate_succ]
      simp only [List.zip_cons_cons, Abs.run, hev]
      rw [ih _ hn' rs hres']
