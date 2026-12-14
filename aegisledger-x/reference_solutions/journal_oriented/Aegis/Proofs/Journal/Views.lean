import Aegis.Spec
import Aegis.Impl.Journal.Base
import Aegis.Proofs.Common.AbsLemmas
import Aegis.Proofs.Kit.RunFacts
import Aegis.Proofs.Journal.Numbering
import Aegis.Proofs.Journal.Invariants

/-! Engine A: its derived views (length, receipts, current state, pins, state at a snapshot)
agree with the abstract model whenever the memory represents the abstract state. -/

namespace Aegis.Proofs.Journal

open Aegis.Spec Aegis.Impl.Journal Aegis.Proofs.Common Aegis.Proofs.Kit

variable {m : Mem} {a : Abs}

theorem jtxns_eq (hr : Rel m a) : jtxns m = a.log.drop a.horizon := by
  rw [jtxns_eq_map, hr.txns_eq, numbered_map_snd]

theorem len_eq (hr : Rel m a) : len m = a.log.length := by
  have h1 := hr.wf.1
  unfold len
  rw [jtxns_eq hr, hr.h_eq, List.length_drop]
  omega

theorem allReceipts_eq (hr : Rel m a) : allReceipts m = receipts a.log := by
  unfold allReceipts
  rw [jtxns_eq hr, hr.h_eq, hr.rcpts_eq]
  exact receipts_take_drop a.log a.horizon hr.wf.1

theorem current_eq (hr : Rel m a) : current m = materialize a.log := by
  unfold current
  rw [jtxns_eq hr, hr.img_eq, ← materialize_append_list, List.take_append_drop]

theorem pinned_iff (hr : Rel m a) (s : Nat) : pinned m s = true ↔ s ∈ a.pins := by
  rw [hr.pins_iff s]
  unfold pinned
  simp only [Bool.or_eq_true, List.contains_iff_mem, jpins]
  constructor
  · rintro (h | h)
    · exact Or.inl h
    · right
      obtain ⟨e, he, hs⟩ := List.mem_filterMap.mp h
      cases e <;> simp [pinOf] at hs
      subst hs
      exact he
  · rintro (h | h)
    · exact Or.inl h
    · right
      exact List.mem_filterMap.mpr ⟨_, h, rfl⟩

theorem available_iff (hr : Rel m a) (s : Nat) :
    (pinned m s || (decide (m.base.h ≤ s) && decide (s ≤ len m))) = a.available s := by
  unfold Abs.available
  rw [len_eq hr, hr.h_eq]
  cases hp : pinned m s
  · have : s ∉ a.pins := fun h => by simpa [hp] using (pinned_iff hr s).mpr h
    simp [this]
  · have : s ∈ a.pins := (pinned_iff hr s).mp hp
    simp [this]

theorem stateAt_eq (hr : Rel m a) (s : Nat) (hs : a.available s = true) :
    stateAt m s = materialize (a.log.take s) := by
  unfold stateAt
  rw [hr.h_eq]
  by_cases hlt : s < a.horizon
  · simp only [hlt, ↓reduceIte]
    have hav : s ∈ a.pins := by
      unfold Abs.available at hs
      simp only [Bool.or_eq_true, List.contains_iff_mem, Bool.and_eq_true, decide_eq_true_eq] at hs
      rcases hs with h | h
      · exact h
      · omega
    have hmem : s ∈ m.base.pinImgs.map (·.1) := by
      rcases (hr.pins_iff s).mp hav with h | h
      · exact h
      · have := hr.kept _ h
        simp [keepEntry] at this
        omega
    obtain ⟨p, hp, hps⟩ := List.mem_map.mp hmem
    have hfind : ∃ q, m.base.pinImgs.find? (fun p => p.1 == s) = some q := by
      cases hf : m.base.pinImgs.find? (fun p => p.1 == s) with
      | some q => exact ⟨q, rfl⟩
      | none =>
        have := List.find?_eq_none.mp hf p hp
        simp [hps] at this
    obtain ⟨q, hq⟩ := hfind
    have hq1 := List.find?_some hq
    have hq2 := List.mem_of_find?_eq_some hq
    have hqs : q.1 = s := by simpa using hq1
    have := (hr.pinImg q.1 q.2 hq2).2.2
    rw [hq]
    simp only [Option.map_some, Option.getD_some]
    rw [this, hqs]
  · simp only [hlt, ↓reduceIte]
    rw [jtxns_eq hr, hr.img_eq]
    have := foldl_take_drop a.log a.horizon (s - a.horizon)
    have e : a.horizon + (s - a.horizon) = s := by omega
    rw [e] at this
    exact this

end Aegis.Proofs.Journal
