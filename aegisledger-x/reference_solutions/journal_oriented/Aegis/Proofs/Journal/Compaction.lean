import Aegis.Spec
import Aegis.Impl
import Aegis.Proofs.Common.AbsLemmas
import Aegis.Proofs.Kit.RunFacts
import Aegis.Proofs.Journal.Numbering
import Aegis.Proofs.Journal.Invariants
import Aegis.Proofs.Journal.Views
import Aegis.Proofs.Journal.Recovery
import Aegis.Proofs.Journal.Steps

/-! Engine A: compaction. Compacting to `c` keeps the representation relation for the abstract
state whose horizon is `c`, and the two replace writes (new base, then the filtered journal)
are crash safe at every cut. -/

namespace Aegis.Proofs.Journal

open Aegis.Spec Aegis.Impl Aegis.Impl.Journal Aegis.Proofs.Common Aegis.Proofs.Kit

/-- A pin entry of the journal is a pin of `jpins`. -/
private theorem mem_jpins (m : Mem) (s : Nat) : s ∈ jpins m ↔ Entry.pin s ∈ m.journal := by
  unfold jpins
  constructor
  · intro h
    obtain ⟨e, he, hs⟩ := List.mem_filterMap.mp h
    cases e <;> simp [pinOf] at hs
    subst hs
    exact he
  · intro h
    exact List.mem_filterMap.mpr ⟨_, h, rfl⟩

/-- The compaction target is available: the horizon is at most `c`, which is within the log. -/
private theorem available_target {a : Abs} {c : Nat} (h1 : a.horizon ≤ c) (h2 : c ≤ a.log.length) :
    a.available c = true := by
  unfold Abs.available
  simp only [Bool.or_eq_true, Bool.and_eq_true, decide_eq_true_eq]
  exact Or.inr ⟨h1, h2⟩

/-- Compacting to `c` keeps the representation relation for the state with horizon `c`. -/
theorem compact_rel (m : Mem) (a : Abs) (c : Nat) (hr : Rel m a) (h1 : a.horizon ≤ c)
    (h2 : c ≤ a.log.length) :
    Rel ⟨compactBase m c, m.journal.filter (keepEntry c)⟩ { a with horizon := c } := by
  have hwf := hr.wf
  refine ⟨?_, rfl, ?_, ?_, ?_, ?_, ?_, ?_, ?_⟩
  · exact ⟨h2, hwf.2⟩
  · exact stateAt_eq hr c (available_target h1 h2)
  · show (allReceipts m).take c = receipts (a.log.take c)
    rw [allReceipts_eq hr]
    unfold receipts
    exact receiptsFrom_take 1 c a.log
  · show txnSeqs (m.journal.filter (keepEntry c)) = numbered (c + 1) (a.log.drop c)
    rw [txnSeqs_filter_keep, hr.txns_eq]
    exact numbered_filter_drop a.log a.horizon c h1
  · intro e he
    exact (List.mem_filter.mp he).2
  · intro s hs
    exact hr.jpin s (List.mem_filter.mp hs).1
  · intro s
    show s ∈ a.pins ↔
      (s ∈ (m.base.pinImgs ++ ((jpins m).filter (· < c)).map
          (fun s => (s, stateAt m s))).map (·.1) ∨
        Entry.pin s ∈ m.journal.filter (keepEntry c))
    rw [hr.pins_iff s]
    simp only [List.map_append, List.map_map, List.mem_append, List.mem_map, List.mem_filter,
      Function.comp_def, decide_eq_true_eq, keepEntry]
    constructor
    · rintro (h | h)
      · exact Or.inl (Or.inl h)
      · by_cases hc : s < c
        · exact Or.inl (Or.inr ⟨s, ⟨(mem_jpins m s).mpr h, hc⟩, rfl⟩)
        · exact Or.inr ⟨h, by omega⟩
    · rintro ((h | ⟨s', ⟨hs', _⟩, rfl⟩) | ⟨h, _⟩)
      · exact Or.inl h
      · exact Or.inr ((mem_jpins m _).mp hs')
      · exact Or.inr h
  · intro s kv hs
    show s < c ∧ s ∈ a.pins ∧ kv = materialize (a.log.take s)
    rcases List.mem_append.mp hs with hs | hs
    · obtain ⟨hlt, hp, hkv⟩ := hr.pinImg s kv hs
      exact ⟨by omega, hp, hkv⟩
    · obtain ⟨s', hs', hp⟩ := List.mem_map.mp hs
      obtain ⟨hs1, hs2⟩ := List.mem_filter.mp hs'
      obtain ⟨rfl, rfl⟩ := Prod.mk.inj hp
      have hlt : s' < c := by simpa using hs2
      have hpin : s' ∈ a.pins := hr.jpin s' ((mem_jpins m s').mp hs1)
      refine ⟨hlt, hpin, ?_⟩
      apply stateAt_eq hr
      unfold Abs.available
      simp [hpin]

/-- The disk after the two replaces: file 0 is the new base, file 1 the filtered journal. -/
private theorem disk_new_0 (d : Disk) (es0 es1 : List Entry) :
    ((d.apply (.replace 0 es0)).apply (.replace 1 es1)) 0 = es0.map .ok := by
  simp [Disk.apply]

private theorem disk_new_1 (d : Disk) (es0 es1 : List Entry) :
    ((d.apply (.replace 0 es0)).apply (.replace 1 es1)) 1 = es1.map .ok := by
  simp [Disk.apply]

private theorem disk_new_2 (d : Disk) (es0 es1 : List Entry) :
    ((d.apply (.replace 0 es0)).apply (.replace 1 es1)) 2 = d 2 := by
  simp [Disk.apply]

private theorem disk_new_3 (d : Disk) (es0 es1 : List Entry) :
    ((d.apply (.replace 0 es0)).apply (.replace 1 es1)) 3 = d 3 := by
  simp [Disk.apply]

/-- Operation `compact c`: the response, the quiescent invariant after the writes, and every
crash cut of the two replaces (new base first, then the filtered journal). -/
theorem step_ok_compact (d : Disk) (m : Mem) (a : Abs) (c : Nat) (hq : QInv d m a) :
    (Aegis.Impl.engine.step d m (.compact c)).1 = (a.step (.compact c)).1 ∧
    QInv (d.applyAll (Aegis.Impl.engine.step d m (.compact c)).2.1)
      (Aegis.Impl.engine.step d m (.compact c)).2.2 (a.step (.compact c)).2 ∧
    ∀ k b, CInv (d.crash (Aegis.Impl.engine.step d m (.compact c)).2.1 k b) a ∨
      CInv (d.crash (Aegis.Impl.engine.step d m (.compact c)).2.1 k b)
        (a.step (.compact c)).2 := by
  have hr := hq.1
  obtain ⟨hn1, hn2⟩ := nowrite d m a hq
  have hl := len_eq hr
  have hh := hr.h_eq
  by_cases hg : a.horizon ≤ c ∧ c ≤ a.log.length
  · have hg' : (decide (m.base.h ≤ c) && decide (c ≤ len m)) = true := by
      simp only [Bool.and_eq_true, decide_eq_true_eq]
      omega
    have hg2 : (decide (a.horizon ≤ c) && decide (c ≤ a.log.length)) = true := by
      simp only [Bool.and_eq_true, decide_eq_true_eq]
      exact hg
    have e1 : Aegis.Impl.engine.step d m (.compact c) =
        (.ok, [.replace 0 (encodeBase (compactBase m c)),
               .replace 1 (m.journal.filter (keepEntry c))],
          ⟨compactBase m c, m.journal.filter (keepEntry c)⟩) := by
      simp only [Aegis.Impl.engine, Aegis.Impl.Journal.step, hg', ↓reduceIte]
    have e2 : a.step (.compact c) = (.ok, { a with horizon := c }) := by
      simp only [Abs.step, hg2, ↓reduceIte]
    rw [e1, e2]
    have hr' := compact_rel m a c hr hg.1 hg.2
    have hb : BaseDisk ((d.apply (.replace 0 (encodeBase (compactBase m c)))))
        (compactBase m c) := by
      right
      simp [Disk.apply]
    have hq' : QInv (d.applyAll [.replace 0 (encodeBase (compactBase m c)),
        .replace 1 (m.journal.filter (keepEntry c))])
        ⟨compactBase m c, m.journal.filter (keepEntry c)⟩ { a with horizon := c } := by
      refine ⟨hr', ?_, ?_, ?_, ?_⟩
      · right
        exact disk_new_0 d (encodeBase (compactBase m c)) (m.journal.filter (keepEntry c))
      · exact disk_new_1 d (encodeBase (compactBase m c)) (m.journal.filter (keepEntry c))
      · rw [Disk.applyAll]
        simp only [List.foldl_cons, List.foldl_nil]
        rw [disk_new_2 d (encodeBase (compactBase m c)) (m.journal.filter (keepEntry c)), hq.2.2.2.1]
      · rw [Disk.applyAll]
        simp only [List.foldl_cons, List.foldl_nil]
        rw [disk_new_3 d (encodeBase (compactBase m c)) (m.journal.filter (keepEntry c)), hq.2.2.2.2]
    refine ⟨rfl, hq', fun k b => ?_⟩
    rw [disk_crash_two_replace d _ _ rfl rfl k b]
    by_cases hk0 : k = 0
    · simp only [hk0, ↓reduceIte]
      exact Or.inl (quiesce _ _ _ hq)
    · by_cases hk1 : k = 1
      · simp only [hk1, ↓reduceIte, Nat.one_ne_zero]
        right
        refine ⟨compactBase m c, m.journal, [], ?_, hb, ?_, Or.inl rfl, ?_, ?_⟩
        · exact hr'
        · simp [Disk.apply, hq.2.2.1]
        · simp [Disk.apply, hq.2.2.2.1]
        · simp [Disk.apply, hq.2.2.2.2]
      · simp only [hk0, hk1, ↓reduceIte]
        right
        exact quiesce _ _ _ hq'
  · have hg' : (decide (m.base.h ≤ c) && decide (c ≤ len m)) = false := by
      rw [Bool.eq_false_iff]
      simp only [ne_eq, Bool.and_eq_true, decide_eq_true_eq]
      omega
    have hg2 : (decide (a.horizon ≤ c) && decide (c ≤ a.log.length)) = false := by
      rw [Bool.eq_false_iff]
      simp only [ne_eq, Bool.and_eq_true, decide_eq_true_eq]
      exact hg
    have e1 : Aegis.Impl.engine.step d m (.compact c) = (.rejected, [], m) := by
      simp only [Aegis.Impl.engine, Aegis.Impl.Journal.step, hg', Bool.false_eq_true, ↓reduceIte]
    have e2 : a.step (.compact c) = (.rejected, a) := by
      simp only [Abs.step, hg2, Bool.false_eq_true, ↓reduceIte]
    rw [e1, e2]
    exact ⟨rfl, hn1, fun k b => Or.inl (hn2 k b)⟩

end Aegis.Proofs.Journal
