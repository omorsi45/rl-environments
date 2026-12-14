import Aegis.Spec
import Aegis.Impl.Journal.Base
import Aegis.Impl.Journal.Engine
import Aegis.Proofs.Common.AbsLemmas
import Aegis.Proofs.Kit.RunFacts
import Aegis.Proofs.Journal.Numbering

/-! Engine A: the representation relation between its memory and the abstract state, and the
quiescent and crash invariants over a disk. -/

namespace Aegis.Proofs.Journal

open Aegis.Spec Aegis.Impl.Journal Aegis.Proofs.Common Aegis.Proofs.Kit

/-- Engine A's memory represents the abstract state `a`. -/
structure Rel (m : Mem) (a : Abs) : Prop where
  wf : absWF a
  h_eq : m.base.h = a.horizon
  img_eq : m.base.img = materialize (a.log.take a.horizon)
  rcpts_eq : m.base.rcpts = receipts (a.log.take a.horizon)
  txns_eq : txnSeqs m.journal = numbered (a.horizon + 1) (a.log.drop a.horizon)
  kept : ∀ e ∈ m.journal, keepEntry a.horizon e = true
  jpin : ∀ s, Entry.pin s ∈ m.journal → s ∈ a.pins
  pins_iff : ∀ s, s ∈ a.pins ↔ (s ∈ m.base.pinImgs.map (·.1) ∨ Entry.pin s ∈ m.journal)
  pinImg : ∀ s kv, (s, kv) ∈ m.base.pinImgs →
    s < a.horizon ∧ s ∈ a.pins ∧ kv = materialize (a.log.take s)

/-- File 0 holds the base: empty for the initial base, else its encoding. -/
def BaseDisk (d : Disk) (b : Base) : Prop :=
  (d 0 = [] ∧ b = Base.init) ∨ d 0 = (encodeBase b).map .ok

/-- Quiescent invariant: memory mirrors the disk exactly. -/
def QInv (d : Disk) (m : Mem) (a : Abs) : Prop :=
  Rel m a ∧ BaseDisk d m.base ∧ d 1 = m.journal.map .ok ∧ d 2 = [] ∧ d 3 = []

/-- Crash invariant: the disk is a base, a journal prefix of entries whose live part
represents `a`, and at most one torn slot. -/
def CInv (d : Disk) (a : Abs) : Prop :=
  ∃ (b : Base) (j0 : List Entry) (tail : List Slot),
    Rel ⟨b, j0.filter (keepEntry b.h)⟩ a ∧ BaseDisk d b ∧ d 1 = j0.map .ok ++ tail ∧
    (tail = [] ∨ tail = [.bad]) ∧ d 2 = [] ∧ d 3 = []

/-- The image block of an encoded base is the longest image prefix, since receipts follow. -/
private theorem takeWhile_images (ps : List (Nat × KV)) (rs : List Receipt) :
    (ps.map (fun p => Entry.image p.1 p.2) ++ rs.map Entry.receipt).takeWhile isImage =
      ps.map (fun p => Entry.image p.1 p.2) := by
  induction ps with
  | nil => cases rs <;> simp [isImage]
  | cons p ps ih => simp [List.takeWhile_cons, isImage, ih]

theorem decodeBase_encodeBase (b : Base) : decodeBase (encodeBase b) = some b := by
  obtain ⟨h, img, ps, rs⟩ := b
  have hT := takeWhile_images ps rs
  simp [encodeBase, decodeBase, hT, Function.comp_def, imageOf, receiptOf, isReceipt]

theorem slotEntries_map_ok (es : List Entry) : slotEntries (es.map .ok) = some es := by
  induction es with
  | nil => simp [slotEntries]
  | cons e es ih => simp [slotEntries, ih]

theorem stripBad_map_ok (es : List Entry) : stripBad (es.map .ok) = es.map .ok := by
  simp [stripBad, List.getLast?_map]

theorem stripBad_map_ok_bad (es : List Entry) : stripBad (es.map .ok ++ [.bad]) = es.map .ok := by
  simp [stripBad]

theorem filter_keep_idem (h : Nat) (j : List Entry) :
    (j.filter (keepEntry h)).filter (keepEntry h) = j.filter (keepEntry h) := by
  simp [List.filter_filter]

theorem filter_keep_of_all (h : Nat) (j : List Entry) (hj : ∀ e ∈ j, keepEntry h e = true) :
    j.filter (keepEntry h) = j :=
  List.filter_eq_self.mpr hj

end Aegis.Proofs.Journal
