import Aegis.Spec
import Aegis.Impl.Journal.Base

/-! Engine A: sequence numbering. The journal's transactions carry sequence numbers; the
representation relation says they are exactly the numbering of the abstract log above the
horizon. These lemmas are the list algebra behind that statement. -/

namespace Aegis.Proofs.Journal

open Aegis.Spec Aegis.Impl.Journal

/-- Transactions numbered from `n`. -/
def numbered : Nat → List Txn → List (Nat × Txn)
  | _, [] => []
  | n, t :: ts => (n, t) :: numbered (n + 1) ts

/-- The sequence-numbered transaction of a journal entry, if it is one. -/
def seqTxnOf : Entry → Option (Nat × Txn)
  | .txn s t => some (s, t)
  | _ => none

/-- Sequence-numbered transactions of a journal. -/
def txnSeqs (j : List Entry) : List (Nat × Txn) := j.filterMap seqTxnOf

theorem txnSeqs_append (j j' : List Entry) : txnSeqs (j ++ j') = txnSeqs j ++ txnSeqs j' := by
  simp [txnSeqs, List.filterMap_append]

theorem txnSeqs_filter_keep (c : Nat) (j : List Entry) :
    txnSeqs (j.filter (keepEntry c)) = (txnSeqs j).filter (fun p => decide (c < p.1)) := by
  induction j with
  | nil => simp [txnSeqs]
  | cons e es ih =>
    cases e with
    | txn s t =>
      by_cases hc : c < s
      · simp [txnSeqs, seqTxnOf, keepEntry, hc] at ih ⊢
        exact ih
      · simp [txnSeqs, seqTxnOf, keepEntry, hc] at ih ⊢
        exact ih
    | image s kvs => simpa [txnSeqs, seqTxnOf, keepEntry, List.filterMap_cons] using ih
    | receipt r => simpa [txnSeqs, seqTxnOf, keepEntry, List.filterMap_cons] using ih
    | pin s =>
      by_cases hc : c ≤ s
      · simpa [txnSeqs, seqTxnOf, keepEntry, List.filterMap_cons, hc] using ih
      · simpa [txnSeqs, seqTxnOf, keepEntry, List.filterMap_cons, hc] using ih
    | horizon h => simpa [txnSeqs, seqTxnOf, keepEntry, List.filterMap_cons] using ih

theorem numbered_append (n : Nat) (l : List Txn) (t : Txn) :
    numbered n (l ++ [t]) = numbered n l ++ [(n + l.length, t)] := by
  induction l generalizing n with
  | nil => simp [numbered]
  | cons u us ih =>
    have e : n + 1 + us.length = n + (us.length + 1) := by omega
    simp [numbered, ih, e]

private theorem fst_ge_of_mem_numbered (n : Nat) (l : List Txn) (p : Nat × Txn)
    (hp : p ∈ numbered n l) : n ≤ p.1 := by
  induction l generalizing n with
  | nil => simp [numbered] at hp
  | cons t ts ih =>
    simp only [numbered, List.mem_cons] at hp
    rcases hp with rfl | hp
    · exact Nat.le_refl _
    · have := ih (n + 1) hp
      omega

private theorem filter_numbered_drop (l : List Txn) (n k : Nat) :
    (numbered n l).filter (fun p => decide (n + k ≤ p.1)) = numbered (n + k) (l.drop k) := by
  induction l generalizing n k with
  | nil => simp [numbered]
  | cons t ts ih =>
    cases k with
    | zero =>
      simp only [Nat.add_zero, List.drop_zero]
      apply List.filter_eq_self.mpr
      intro p hp
      simpa using fst_ge_of_mem_numbered n _ p hp
    | succ k =>
      have e : n + (k + 1) = n + 1 + k := by omega
      have hn : ¬ (n + (k + 1) ≤ n) := by omega
      simp only [numbered, List.filter_cons, hn, decide_false, Bool.false_eq_true, ite_false,
        List.drop_succ_cons]
      rw [e]
      exact ih (n + 1) k

theorem numbered_filter_drop (log : List Txn) (h c : Nat) (hc : h ≤ c) :
    (numbered (h + 1) (log.drop h)).filter (fun p => decide (c < p.1)) =
      numbered (c + 1) (log.drop c) := by
  have := filter_numbered_drop (log.drop h) (h + 1) (c - h)
  have e : h + 1 + (c - h) = c + 1 := by omega
  rw [e, List.drop_drop, Nat.add_sub_cancel' hc] at this
  rw [← this]
  apply List.filter_congr
  intro p _
  simp only [decide_eq_decide]
  omega

theorem numbered_map_snd (n : Nat) (l : List Txn) : (numbered n l).map (·.2) = l := by
  induction l generalizing n with
  | nil => simp [numbered]
  | cons t ts ih => simp [numbered, ih]

theorem jtxns_eq_map (m : Mem) : jtxns m = (txnSeqs m.journal).map (·.2) := by
  unfold jtxns txnSeqs
  induction m.journal with
  | nil => simp
  | cons e es ih =>
    cases e <;> simp [txnOf, seqTxnOf, List.filterMap_cons, ih]

theorem mem_numbered (n : Nat) (l : List Txn) (s : Nat) (t : Txn) :
    (s, t) ∈ numbered n l ↔ n ≤ s ∧ l[s - n]? = some t := by
  induction l generalizing n with
  | nil => simp [numbered]
  | cons u us ih =>
    simp only [numbered, List.mem_cons, ih]
    constructor
    · rintro (h | ⟨h1, h2⟩)
      · obtain ⟨rfl, rfl⟩ := Prod.mk.inj h
        simp
      · refine ⟨by omega, ?_⟩
        have e : s - n = (s - (n + 1)) + 1 := by omega
        rw [e]
        simpa using h2
    · rintro ⟨h1, h2⟩
      by_cases hs : s = n
      · subst hs
        left
        simp at h2
        rw [h2]
      · right
        refine ⟨by omega, ?_⟩
        have e : s - n = (s - (n + 1)) + 1 := by omega
        rw [e] at h2
        simpa using h2

end Aegis.Proofs.Journal
