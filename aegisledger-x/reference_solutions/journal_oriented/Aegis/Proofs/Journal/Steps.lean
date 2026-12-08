import Aegis.Spec
import Aegis.Impl
import Aegis.Proofs.Common.AbsLemmas
import Aegis.Proofs.Kit.RunFacts
import Aegis.Proofs.Journal.Numbering
import Aegis.Proofs.Journal.Invariants
import Aegis.Proofs.Journal.Views
import Aegis.Proofs.Journal.Recovery

/-! Engine A: the per-operation simulation lemmas for every operation except compaction.
From the quiescent invariant, the response equals the abstract model's, the quiescent
invariant holds after the writes, and every crash cut of the writes satisfies the crash
invariant for the old or the new abstract state. -/

namespace Aegis.Proofs.Journal

open Aegis.Spec Aegis.Impl Aegis.Impl.Journal Aegis.Proofs.Common Aegis.Proofs.Kit

/-! ### Operations that write nothing -/

private theorem nowrite (d : Disk) (m : Mem) (a : Abs) (hq : QInv d m a) :
    QInv (d.applyAll []) m a ∧ ∀ k b, CInv (d.crash [] k b) a := by
  refine ⟨by simpa [Disk.applyAll] using hq, fun k b => ?_⟩
  rw [disk_crash_nil]
  exact quiesce _ _ _ hq

/-! ### Appending one entry to the journal -/

/-- A torn append to the journal of a quiescent disk is a crash state of the old state. -/
private theorem tear_cinv {d : Disk} {m : Mem} {a : Abs} (hq : QInv d m a) (e : Entry) :
    CInv (d.tear (.append 1 e)) a := by
  obtain ⟨hr, hb, hd1, hd2, hd3⟩ := hq
  have hk : ∀ x ∈ m.journal, keepEntry m.base.h x = true := by
    rw [hr.h_eq]
    exact hr.kept
  refine ⟨m.base, m.journal, [.bad], ?_, ?_, ?_, Or.inr rfl, ?_, ?_⟩
  · rw [filter_keep_of_all _ _ hk]
    exact hr
  · unfold BaseDisk at hb ⊢
    simpa [Disk.tear] using hb
  · simp [Disk.tear, hd1]
  · simp [Disk.tear, hd2]
  · simp [Disk.tear, hd3]

/-- Appending `e` to file 1 keeps the quiescent invariant once the relation holds. -/
private theorem qinv_append {d : Disk} {m : Mem} {a a' : Abs} (e : Entry) (hq : QInv d m a)
    (hr' : Rel { m with journal := m.journal ++ [e] } a') :
    QInv (d.applyAll [.append 1 e]) { m with journal := m.journal ++ [e] } a' := by
  obtain ⟨hr, hb, hd1, hd2, hd3⟩ := hq
  refine ⟨hr', ?_, ?_, ?_, ?_⟩
  · unfold BaseDisk at hb ⊢
    simpa [Disk.applyAll, Disk.apply] using hb
  · simp [Disk.applyAll, Disk.apply, hd1]
  · simp [Disk.applyAll, Disk.apply, hd2]
  · simp [Disk.applyAll, Disk.apply, hd3]

/-- Every crash cut of one append is a crash state of the old or the new state. -/
private theorem crash_append_ok {d : Disk} {m m' : Mem} {a a' : Abs} (e : Entry)
    (hq : QInv d m a) (hq' : QInv (d.applyAll [.append 1 e]) m' a') :
    ∀ k b, CInv (d.crash [.append 1 e] k b) a ∨ CInv (d.crash [.append 1 e] k b) a' := by
  intro k b
  rw [disk_crash_single_append]
  by_cases hk : k = 0
  · simp only [hk, ↓reduceIte]
    left
    split
    · exact tear_cinv hq e
    · exact quiesce _ _ _ hq
  · simp only [hk, ↓reduceIte]
    right
    exact quiesce _ _ _ hq'

/-! ### Relation after a fresh commit -/

private theorem rel_commit {m : Mem} {a : Abs} (t : Txn) (hr : Rel m a) :
    Rel { m with journal := m.journal ++ [.txn (len m + 1) t] } { a with log := a.log ++ [t] } := by
  have hwf := hr.wf
  have h1 := hwf.1
  have hl := len_eq hr
  refine ⟨?_, hr.h_eq, ?_, ?_, ?_, ?_, ?_, ?_, ?_⟩
  · unfold absWF
    refine ⟨by simp only [List.length_append, List.length_singleton]; omega, fun s hs => ?_⟩
    have := hwf.2 s hs
    simp only [List.length_append, List.length_singleton]
    omega
  · dsimp only
    rw [List.take_append_of_le_length h1]
    exact hr.img_eq
  · dsimp only
    rw [List.take_append_of_le_length h1]
    exact hr.rcpts_eq
  · dsimp only
    rw [txnSeqs_append, hr.txns_eq, List.drop_append_of_le_length h1, numbered_append]
    have e : txnSeqs [.txn (len m + 1) t] = [(len m + 1, t)] := by simp [txnSeqs, seqTxnOf]
    have e2 : len m + 1 = a.horizon + 1 + (a.log.drop a.horizon).length := by
      rw [hl, List.length_drop]
      omega
    rw [e, e2]
  · intro x hx
    rcases List.mem_append.mp hx with hx | hx
    · exact hr.kept x hx
    · rw [List.mem_singleton] at hx
      subst hx
      simp only [keepEntry, decide_eq_true_eq]
      omega
  · intro s hs
    rcases List.mem_append.mp hs with hs | hs
    · exact hr.jpin s hs
    · rw [List.mem_singleton] at hs
      cases hs
  · intro s
    simp [hr.pins_iff s]
  · intro s kv hs
    obtain ⟨h, hp, hkv⟩ := hr.pinImg s kv hs
    refine ⟨h, hp, ?_⟩
    dsimp only
    rw [List.take_append_of_le_length (by omega)]
    exact hkv

/-! ### Relation after a fresh snapshot -/

private theorem rel_snapshot {m : Mem} {a : Abs} (hr : Rel m a) :
    Rel { m with journal := m.journal ++ [.pin (len m)] }
      { a with pins := a.pins ++ [len m] } := by
  have hwf := hr.wf
  have h1 := hwf.1
  have hl := len_eq hr
  refine ⟨?_, hr.h_eq, hr.img_eq, hr.rcpts_eq, ?_, ?_, ?_, ?_, ?_⟩
  · unfold absWF
    refine ⟨h1, fun s hs => ?_⟩
    rcases List.mem_append.mp hs with hs | hs
    · exact hwf.2 s hs
    · rw [List.mem_singleton] at hs
      show s ≤ a.log.length
      omega
  · dsimp only
    rw [txnSeqs_append]
    have e : txnSeqs [.pin (len m)] = [] := by simp [txnSeqs, seqTxnOf]
    rw [e, List.append_nil]
    exact hr.txns_eq
  · intro x hx
    rcases List.mem_append.mp hx with hx | hx
    · exact hr.kept x hx
    · rw [List.mem_singleton] at hx
      subst hx
      simp only [keepEntry, decide_eq_true_eq]
      omega
  · intro s hs
    rcases List.mem_append.mp hs with hs | hs
    · exact List.mem_append_left _ (hr.jpin s hs)
    · rw [List.mem_singleton] at hs
      cases hs
      exact List.mem_append_right _ (List.mem_singleton_self _)
  · intro s
    simp only [List.mem_append, List.mem_singleton, Entry.pin.injEq]
    rw [hr.pins_iff s]
    exact or_assoc
  · intro s kv hs
    obtain ⟨h, hp, hkv⟩ := hr.pinImg s kv hs
    exact ⟨h, List.mem_append_left _ hp, hkv⟩

/-! ### The operations -/

theorem step_ok_commit (d : Disk) (m : Mem) (a : Abs) (t : Txn) (hq : QInv d m a) :
    (Aegis.Impl.engine.step d m (.commit t)).1 = (a.step (.commit t)).1 ∧
    QInv (d.applyAll (Aegis.Impl.engine.step d m (.commit t)).2.1)
      (Aegis.Impl.engine.step d m (.commit t)).2.2 (a.step (.commit t)).2 ∧
    ∀ k b, CInv (d.crash (Aegis.Impl.engine.step d m (.commit t)).2.1 k b) a ∨
      CInv (d.crash (Aegis.Impl.engine.step d m (.commit t)).2.1 k b)
        (a.step (.commit t)).2 := by
  have hr := hq.1
  obtain ⟨hn1, hn2⟩ := nowrite d m a hq
  by_cases hv : t.valid = true
  · cases hf : findReceipt (receipts a.log) t.id with
    | some r =>
      have e1 : Aegis.Impl.engine.step d m (.commit t) = (.duplicate r, [], m) := by
        simp [Aegis.Impl.engine, Aegis.Impl.Journal.step, hv, allReceipts_eq hr, hf]
      have e2 : a.step (.commit t) = (.duplicate r, a) := by
        simp [Abs.step, hv, hf]
      rw [e1, e2]
      exact ⟨rfl, hn1, fun k b => Or.inl (hn2 k b)⟩
    | none =>
      have e1 : Aegis.Impl.engine.step d m (.commit t) =
          (.committed ⟨len m + 1, t.id, digest t⟩, [.append 1 (.txn (len m + 1) t)],
            { m with journal := m.journal ++ [.txn (len m + 1) t] }) := by
        simp [Aegis.Impl.engine, Aegis.Impl.Journal.step, hv, allReceipts_eq hr, hf]
      have e2 : a.step (.commit t) =
          (.committed ⟨a.log.length + 1, t.id, digest t⟩, { a with log := a.log ++ [t] }) := by
        simp [Abs.step, hv, hf]
      rw [e1, e2]
      have hq' := qinv_append (.txn (len m + 1) t) hq (rel_commit t hr)
      refine ⟨?_, hq', crash_append_ok _ hq hq'⟩
      show Resp.committed _ = Resp.committed _
      rw [len_eq hr]
  · have hv' : t.valid = false := by simpa using hv
    have e1 : Aegis.Impl.engine.step d m (.commit t) = (.rejected, [], m) := by
      simp [Aegis.Impl.engine, Aegis.Impl.Journal.step, hv']
    have e2 : a.step (.commit t) = (.rejected, a) := by
      simp [Abs.step, hv']
    rw [e1, e2]
    exact ⟨rfl, hn1, fun k b => Or.inl (hn2 k b)⟩

theorem step_ok_read (d : Disk) (m : Mem) (a : Abs) (k : Key) (hq : QInv d m a) :
    (Aegis.Impl.engine.step d m (.read k)).1 = (a.step (.read k)).1 ∧
    QInv (d.applyAll (Aegis.Impl.engine.step d m (.read k)).2.1)
      (Aegis.Impl.engine.step d m (.read k)).2.2 (a.step (.read k)).2 ∧
    ∀ k' b, CInv (d.crash (Aegis.Impl.engine.step d m (.read k)).2.1 k' b) a ∨
      CInv (d.crash (Aegis.Impl.engine.step d m (.read k)).2.1 k' b) (a.step (.read k)).2 := by
  have hr := hq.1
  obtain ⟨hn1, hn2⟩ := nowrite d m a hq
  have e1 : Aegis.Impl.engine.step d m (.read k) = (.value (lookup (current m) k), [], m) := rfl
  have e2 : a.step (.read k) = (.value (lookup (materialize a.log) k), a) := rfl
  rw [e1, e2]
  refine ⟨?_, hn1, fun k' b => Or.inl (hn2 k' b)⟩
  show Resp.value _ = Resp.value _
  rw [current_eq hr]

theorem step_ok_readAt (d : Disk) (m : Mem) (a : Abs) (s : Nat) (k : Key) (hq : QInv d m a) :
    (Aegis.Impl.engine.step d m (.readAt s k)).1 = (a.step (.readAt s k)).1 ∧
    QInv (d.applyAll (Aegis.Impl.engine.step d m (.readAt s k)).2.1)
      (Aegis.Impl.engine.step d m (.readAt s k)).2.2 (a.step (.readAt s k)).2 ∧
    ∀ k' b, CInv (d.crash (Aegis.Impl.engine.step d m (.readAt s k)).2.1 k' b) a ∨
      CInv (d.crash (Aegis.Impl.engine.step d m (.readAt s k)).2.1 k' b)
        (a.step (.readAt s k)).2 := by
  have hr := hq.1
  obtain ⟨hn1, hn2⟩ := nowrite d m a hq
  have hav := available_iff hr s
  by_cases hs : a.available s = true
  · have e1 : Aegis.Impl.engine.step d m (.readAt s k) =
        (.value (lookup (stateAt m s) k), [], m) := by
      simp only [Aegis.Impl.engine, Aegis.Impl.Journal.step, hav, hs, ↓reduceIte]
    have e2 : a.step (.readAt s k) =
        (.value (lookup (materialize (a.log.take s)) k), a) := by
      simp only [Abs.step, hs, ↓reduceIte]
    rw [e1, e2]
    refine ⟨?_, hn1, fun k' b => Or.inl (hn2 k' b)⟩
    show Resp.value _ = Resp.value _
    rw [stateAt_eq hr s hs]
  · have hs' : a.available s = false := by simpa using hs
    have e1 : Aegis.Impl.engine.step d m (.readAt s k) = (.unavailable, [], m) := by
      simp only [Aegis.Impl.engine, Aegis.Impl.Journal.step, hav, hs', Bool.false_eq_true,
        ↓reduceIte]
    have e2 : a.step (.readAt s k) = (.unavailable, a) := by
      simp only [Abs.step, hs', Bool.false_eq_true, ↓reduceIte]
    rw [e1, e2]
    exact ⟨rfl, hn1, fun k' b => Or.inl (hn2 k' b)⟩

theorem step_ok_snapshot (d : Disk) (m : Mem) (a : Abs) (hq : QInv d m a) :
    (Aegis.Impl.engine.step d m .snapshot).1 = (a.step .snapshot).1 ∧
    QInv (d.applyAll (Aegis.Impl.engine.step d m .snapshot).2.1)
      (Aegis.Impl.engine.step d m .snapshot).2.2 (a.step .snapshot).2 ∧
    ∀ k b, CInv (d.crash (Aegis.Impl.engine.step d m .snapshot).2.1 k b) a ∨
      CInv (d.crash (Aegis.Impl.engine.step d m .snapshot).2.1 k b) (a.step .snapshot).2 := by
  have hr := hq.1
  obtain ⟨hn1, hn2⟩ := nowrite d m a hq
  have hl := len_eq hr
  have hp := pinned_iff hr (len m)
  by_cases hpin : pinned m (len m) = true
  · have hmem : len m ∈ a.pins := hp.mp hpin
    have e1 : Aegis.Impl.engine.step d m .snapshot = (.snapshotted (len m), [], m) := by
      simp only [Aegis.Impl.engine, Aegis.Impl.Journal.step, hpin, ↓reduceIte]
    have e2 : a.step .snapshot = (.snapshotted (len m), a) := by
      have : a.pins.contains a.log.length = true := by
        rw [← hl]
        exact List.contains_iff_mem.mpr hmem
      rw [hl]
      simp only [Abs.step, this, ↓reduceIte]
    rw [e1, e2]
    exact ⟨rfl, hn1, fun k b => Or.inl (hn2 k b)⟩
  · have hnm : len m ∉ a.pins := fun h => hpin (hp.mpr h)
    have hpf : pinned m (len m) = false := by simpa using hpin
    have e1 : Aegis.Impl.engine.step d m .snapshot =
        (.snapshotted (len m), [.append 1 (.pin (len m))],
          { m with journal := m.journal ++ [.pin (len m)] }) := by
      simp only [Aegis.Impl.engine, Aegis.Impl.Journal.step, hpf, Bool.false_eq_true, ↓reduceIte]
    have e2 : a.step .snapshot =
        (.snapshotted (len m), { a with pins := a.pins ++ [len m] }) := by
      have : a.pins.contains a.log.length = false := by
        rw [← hl]
        simpa using hnm
      rw [hl]
      simp only [Abs.step, this, Bool.false_eq_true, ↓reduceIte]
    rw [e1, e2]
    have hq' := qinv_append (.pin (len m)) hq (rel_snapshot hr)
    exact ⟨rfl, hq', crash_append_ok _ hq hq'⟩

theorem step_ok_checkpoint (d : Disk) (m : Mem) (a : Abs) (hq : QInv d m a) :
    (Aegis.Impl.engine.step d m .checkpoint).1 = (a.step .checkpoint).1 ∧
    QInv (d.applyAll (Aegis.Impl.engine.step d m .checkpoint).2.1)
      (Aegis.Impl.engine.step d m .checkpoint).2.2 (a.step .checkpoint).2 ∧
    ∀ k b, CInv (d.crash (Aegis.Impl.engine.step d m .checkpoint).2.1 k b) a ∨
      CInv (d.crash (Aegis.Impl.engine.step d m .checkpoint).2.1 k b)
        (a.step .checkpoint).2 := by
  obtain ⟨hn1, hn2⟩ := nowrite d m a hq
  have e1 : Aegis.Impl.engine.step d m .checkpoint = (.ok, [], m) := rfl
  have e2 : a.step .checkpoint = (.ok, a) := rfl
  rw [e1, e2]
  exact ⟨rfl, hn1, fun k b => Or.inl (hn2 k b)⟩

theorem step_ok_audit (d : Disk) (m : Mem) (a : Abs) (hq : QInv d m a) :
    (Aegis.Impl.engine.step d m .audit).1 = (a.step .audit).1 ∧
    QInv (d.applyAll (Aegis.Impl.engine.step d m .audit).2.1)
      (Aegis.Impl.engine.step d m .audit).2.2 (a.step .audit).2 ∧
    ∀ k b, CInv (d.crash (Aegis.Impl.engine.step d m .audit).2.1 k b) a ∨
      CInv (d.crash (Aegis.Impl.engine.step d m .audit).2.1 k b) (a.step .audit).2 := by
  have hr := hq.1
  obtain ⟨hn1, hn2⟩ := nowrite d m a hq
  have e1 : Aegis.Impl.engine.step d m .audit = (.receipts (allReceipts m), [], m) := rfl
  have e2 : a.step .audit = (.receipts (receipts a.log), a) := rfl
  rw [e1, e2]
  refine ⟨?_, hn1, fun k b => Or.inl (hn2 k b)⟩
  show Resp.receipts _ = Resp.receipts _
  rw [allReceipts_eq hr]

end Aegis.Proofs.Journal
