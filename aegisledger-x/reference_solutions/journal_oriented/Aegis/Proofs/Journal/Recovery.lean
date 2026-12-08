import Aegis.Spec
import Aegis.Impl
import Aegis.Proofs.Common.AbsLemmas
import Aegis.Proofs.Kit.RunFacts
import Aegis.Proofs.Journal.Numbering
import Aegis.Proofs.Journal.Invariants

/-! Engine A: the fresh disk satisfies the crash invariant, a quiescent state is a crash
state, and recovery from any crash state succeeds, reaches the quiescent invariant, and keeps
the crash invariant under every interruption of its own writes. -/

namespace Aegis.Proofs.Journal

open Aegis.Spec Aegis.Impl Aegis.Impl.Journal Aegis.Proofs.Common Aegis.Proofs.Kit

theorem cinv_empty : CInv Disk.empty Abs.init := by
  refine ⟨Base.init, [], [], ?_, Or.inl ⟨rfl, rfl⟩, rfl, Or.inl rfl, rfl, rfl⟩
  refine ⟨absWF_init, rfl, rfl, rfl, rfl, ?_, ?_, ?_, ?_⟩
  · intro e he
    simp at he
  · intro s hs
    simp at hs
  · intro s
    simp [Base.init, Abs.init]
  · intro s kv hs
    simp [Base.init] at hs

theorem quiesce (d : Disk) (m : Mem) (a : Abs) (h : QInv d m a) : CInv d a := by
  obtain ⟨hr, hb, hd1, hd2, hd3⟩ := h
  have hk : ∀ e ∈ m.journal, keepEntry m.base.h e = true := by
    rw [hr.h_eq]
    exact hr.kept
  refine ⟨m.base, m.journal, [], ?_, hb, by simpa using hd1, Or.inl rfl, hd2, hd3⟩
  rw [filter_keep_of_all _ _ hk]
  exact hr

/-- Replacing file 1 leaves every other file as it was. -/
private theorem apply_replace_ne (d : Disk) (f g : FileId) (es : List Entry) (h : g ≠ f) :
    (d.apply (.replace f es)) g = d g := by
  simp [Disk.apply, h]

private theorem apply_replace_same (d : Disk) (f : FileId) (es : List Entry) :
    (d.apply (.replace f es)) f = es.map .ok := by
  simp [Disk.apply]

/-- File 0 of a crash-invariant disk reads back as its base. -/
private theorem base_readback {d : Disk} {b : Base} (hb : BaseDisk d b) :
    ∃ es0, slotEntries (d 0) = some es0 ∧ decodeBase es0 = some b := by
  rcases hb with ⟨h0, rfl⟩ | h0
  · exact ⟨[], by simp [h0, slotEntries], by simp [decodeBase, Base.init]⟩
  · exact ⟨encodeBase b, by rw [h0, slotEntries_map_ok], decodeBase_encodeBase b⟩

theorem recover_ok (d : Disk) (a : Abs) (h : CInv d a) :
    ∃ m rws, Aegis.Impl.engine.recover d = some (m, rws) ∧ QInv (d.applyAll rws) m a ∧
      ∀ k b, CInv (d.crash rws k b) a := by
  have hc := h
  obtain ⟨b, j0, tail, hr, hb, hd1, htail, hd2, hd3⟩ := h
  have hstrip : slotEntries (stripBad (d 1)) = some j0 := by
    rcases htail with rfl | rfl
    · rw [hd1, List.append_nil, stripBad_map_ok, slotEntries_map_ok]
    · rw [hd1, stripBad_map_ok_bad, slotEntries_map_ok]
  obtain ⟨es0, hs0, hdec⟩ := base_readback hb
  have hrec : Aegis.Impl.Journal.recover d =
      some (⟨b, j0.filter (keepEntry b.h)⟩, [.replace 1 (j0.filter (keepEntry b.h))]) := by
    simp only [Aegis.Impl.Journal.recover, hs0, hdec, hstrip]
  have hq : QInv (d.applyAll [.replace 1 (j0.filter (keepEntry b.h))])
      ⟨b, j0.filter (keepEntry b.h)⟩ a := by
    have e0 : (d.applyAll [.replace 1 (j0.filter (keepEntry b.h))]) 0 = d 0 :=
      apply_replace_ne d 1 0 (j0.filter (keepEntry b.h)) (by decide)
    have e1 : (d.applyAll [.replace 1 (j0.filter (keepEntry b.h))]) 1 =
        (j0.filter (keepEntry b.h)).map .ok := apply_replace_same d 1 (j0.filter (keepEntry b.h))
    have e2 : (d.applyAll [.replace 1 (j0.filter (keepEntry b.h))]) 2 = d 2 :=
      apply_replace_ne d 1 2 (j0.filter (keepEntry b.h)) (by decide)
    have e3 : (d.applyAll [.replace 1 (j0.filter (keepEntry b.h))]) 3 = d 3 :=
      apply_replace_ne d 1 3 (j0.filter (keepEntry b.h)) (by decide)
    refine ⟨hr, ?_, e1, by rw [e2, hd2], by rw [e3, hd3]⟩
    unfold BaseDisk at hb ⊢
    rw [e0]
    exact hb
  refine ⟨_, _, hrec, hq, fun k bb => ?_⟩
  rw [disk_crash_single_replace]
  split
  · exact hc
  · exact quiesce _ _ _ hq

end Aegis.Proofs.Journal
