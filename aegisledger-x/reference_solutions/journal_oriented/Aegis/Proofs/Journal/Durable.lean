import Aegis.Spec
import Aegis.Impl
import Aegis.Proofs.Common.AbsLemmas
import Aegis.Proofs.Kit.RunFacts
import Aegis.Proofs.Journal.Numbering
import Aegis.Proofs.Journal.Invariants
import Aegis.Proofs.Journal.Views

/-! Engine A: durable-state faithfulness (every readable slot of a quiescent disk is
admissible for the abstract state) and the commit write bound. -/

namespace Aegis.Proofs.Journal

open Aegis.Spec Aegis.Impl Aegis.Impl.Journal Aegis.Proofs.Common Aegis.Proofs.Kit

/-- A transaction entry of a journal contributes its numbered transaction. -/
theorem mem_txnSeqs_of_txn {j : List Entry} {s : Nat} {t : Txn} (h : Entry.txn s t ∈ j) :
    (s, t) ∈ txnSeqs j :=
  List.mem_filterMap.mpr ⟨_, h, rfl⟩

/-- The image of the abstract state at an available `s` is an admissible entry. -/
private theorem image_adm (a : Abs) (s : Nat) (hs : s ∈ a.pins ∨ a.horizon ≤ s)
    (hle : s ≤ a.log.length) : Admissible a (.image s (materialize (a.log.take s))) := by
  simp only [Admissible]
  exact ⟨hs, hle, keysDistinct_materialize _, by simp⟩

/-- Every entry of the encoded base is admissible. -/
private theorem base_adm {m : Mem} {a : Abs} (hr : Rel m a) (e : Entry)
    (he : e ∈ encodeBase m.base) : Admissible a e := by
  have hwf := hr.wf
  simp only [encodeBase, List.mem_append, List.mem_cons, List.mem_map] at he
  rcases he with (rfl | rfl | ⟨p, hp, rfl⟩) | ⟨r, hr', rfl⟩
  · exact hr.h_eq
  · rw [hr.h_eq, hr.img_eq]
    exact image_adm a a.horizon (Or.inr (Nat.le_refl _)) hwf.1
  · obtain ⟨-, hpin, hkv⟩ := hr.pinImg p.1 p.2 hp
    obtain ⟨s, kv⟩ := p
    simp only at hpin hkv ⊢
    rw [hkv]
    exact image_adm a s (Or.inl hpin) (hwf.2 s hpin)
  · rw [hr.rcpts_eq] at hr'
    exact mem_receipts_take hr'

/-- Every entry of the journal is admissible. -/
private theorem journal_adm {m : Mem} {a : Abs} (hr : Rel m a) (e : Entry)
    (he : e ∈ m.journal) : Admissible a e := by
  have hk := hr.kept e he
  cases e with
  | txn s t =>
    simp only [keepEntry, decide_eq_true_eq] at hk
    have hm := mem_txnSeqs_of_txn he
    rw [hr.txns_eq, mem_numbered] at hm
    obtain ⟨h1, h2⟩ := hm
    rw [List.getElem?_drop] at h2
    have eq : a.horizon + (s - (a.horizon + 1)) = s - 1 := by omega
    rw [eq] at h2
    exact ⟨hk, h2⟩
  | pin s => exact hr.jpin s he
  | image s kvs => simp [keepEntry] at hk
  | receipt r => simp [keepEntry] at hk
  | horizon h => simp [keepEntry] at hk

theorem faithful (d : Disk) (m : Mem) (a : Abs) (h : QInv d m a) : Faithful d a := by
  obtain ⟨hr, hb, hd1, hd2, hd3⟩ := h
  intro f s hs
  have hf : ∀ f : FileId, f = 0 ∨ f = 1 ∨ f = 2 ∨ f = 3 := by decide
  rcases hf f with rfl | rfl | rfl | rfl
  · rcases hb with ⟨h0, -⟩ | h0
    · rw [h0] at hs
      simp at hs
    · rw [h0] at hs
      obtain ⟨e, he, rfl⟩ := List.mem_map.mp hs
      exact base_adm hr e he
  · rw [hd1] at hs
    obtain ⟨e, he, rfl⟩ := List.mem_map.mp hs
    exact journal_adm hr e he
  · rw [hd2] at hs
    simp at hs
  · rw [hd3] at hs
    simp at hs

theorem bound (d : Disk) (m : Mem) (a : Abs) (t : Txn) (_h : QInv d m a) :
    (Aegis.Impl.engine.step d m (.commit t)).2.1.all Write.isAppend = true ∧
      writeWeight (Aegis.Impl.engine.step d m (.commit t)).2.1 ≤ t.writes.length + 3 := by
  simp only [Aegis.Impl.engine, Aegis.Impl.Journal.step]
  split
  · simp [writeWeight]
  · split
    · simp [writeWeight]
    · simp [writeWeight, Write.weight, Entry.weight, Write.isAppend]

end Aegis.Proofs.Journal
