import Aegis.Impl
import Aegis.Proofs.Common.AbsLemmas

/-! Engine B proof framework, layer 4: the two relations of engine B's coupling. Definitions,
their decidability (so `snapshot_oriented_checks` can test the engine facts on concrete states),
and one lookup lemma; the facts about the relations are stated in `EngineFacts`.

* `MemRep m a`: the memory, apart from its cache `cur`, represents the abstract state `a`:
  horizon, receipts and pins equal; the deltas are exactly the transactions above the horizon with
  their sequence numbers (`canonDeltas`); every image is admissible for `a` (the true state at its
  sequence number, keys distinct, at or above the horizon or pinned); an image exists at the
  horizon when it is positive and at every pin.
* `CurRep m a`: the cache `cur` has distinct keys and the lookups of the current state.
* `Mirror d m`: the disk mirrors the memory: the manifest records the horizon, files 1 and 2 are
  exactly the images and the deltas, file 3 has no bad slot and holds receipts and pins only,
  whose receipts and pins in file order are the memory's.
* `Live d m a := MemRep m a ∧ CurRep m a ∧ Mirror d m` (the memory is up).
* `Down d a`: the disk is readable by recovery (manifest well formed, at most one bad slot per file
  and only last) and the memory recovery rebuilds from it (`rebuild`, before `cur` is computed)
  satisfies `MemRep` for `a`; the ledger holds receipts and pins only.

`Down` is phrased through B's own recovery functions (`manifestHorizon`, `okEntries`, `rebuild`), so
it covers every crash-time disk: a torn last append (dropped by `okEntries`), a commit cut after
its delta (the receipt `rebuild` regenerates), a compaction cut after its manifest (the images and
deltas `rebuild` filters away), an image whose pin did not land (kept: it is at or above the
horizon), and every cut of the recovery writes.

`StepOK` and `CutOK` are the per-operation shapes of the coupling's `step` and `step_cut` fields. -/

namespace Aegis.Proofs.SnapshotB

open Aegis.Spec Aegis.Impl.Snapshot

/-- `seqFrom n [t₁, t₂, ...] = [(n, t₁), (n + 1, t₂), ...]`. -/
def seqFrom : Nat → List Txn → List (Nat × Txn)
  | _, [] => []
  | n, t :: ts => (n, t) :: seqFrom (n + 1) ts

/-- The deltas engine B holds for `a`: every transaction above the horizon, with its sequence
number, in log order. -/
def canonDeltas (a : Abs) : List (Nat × Txn) := seqFrom (a.horizon + 1) (a.log.drop a.horizon)

/-- An entry the ledger (file 3) may hold: a receipt or a pin. -/
def ledgerEntry : Entry → Bool
  | .receipt _ => true
  | .pin _ => true
  | _ => false

/-- The entry of a readable slot. -/
def slotEntry : Slot → Option Entry
  | .ok e => some e
  | .bad => none

/-- The memory, apart from its cache `cur`, represents `a`. -/
def MemRep (m : Mem) (a : Abs) : Prop :=
  m.hor = a.horizon ∧ a.horizon ≤ a.log.length ∧ m.rcpts = receipts a.log ∧ m.pins = a.pins ∧
    m.deltas = canonDeltas a ∧ (∀ p ∈ m.imgs, Admissible a (imageEntry p)) ∧
    (0 < a.horizon → hasImage m.imgs a.horizon = true) ∧
    (∀ s ∈ a.pins, hasImage m.imgs s = true)

/-- The cache `cur` is the current state: distinct keys and the same lookups. -/
def CurRep (m : Mem) (a : Abs) : Prop :=
  keysDistinct (m.cur.map (·.1)) = true ∧
    ∀ k ∈ m.cur.map (·.1) ++ (materialize a.log).map (·.1),
      lookup m.cur k = lookup (materialize a.log) k

/-- The disk mirrors the memory exactly (file 3 up to the interleaving of receipts and pins). -/
def Mirror (d : Disk) (m : Mem) : Prop :=
  manifestHorizon (d 0) = some m.hor ∧
    d 1 = (m.imgs.map imageEntry).map Slot.ok ∧
    d 2 = (m.deltas.map deltaEntry).map Slot.ok ∧
    Slot.bad ∉ d 3 ∧
    ((d 3).filterMap slotEntry).all ledgerEntry = true ∧
    ((d 3).filterMap slotEntry).filterMap receiptOf = m.rcpts ∧
    ((d 3).filterMap slotEntry).filterMap pinOf = m.pins

/-- The memory `m` is up over the disk `d`, both representing `a`. -/
def Live (d : Disk) (m : Mem) (a : Abs) : Prop := MemRep m a ∧ CurRep m a ∧ Mirror d m

/-- No memory: the disk `d` recovers to a memory representing `a`. -/
def Down (d : Disk) (a : Abs) : Prop :=
  match manifestHorizon (d 0), okEntries (d 1), okEntries (d 2), okEntries (d 3) with
  | some h, some e1, some e2, some e3 => MemRep (rebuild h e1 e2 e3) a ∧ e3.all ledgerEntry = true
  | _, _, _, _ => False

/-- An operation from a live state answers like `Abs.step` and leaves a live state for the
abstract successor. -/
def StepOK (d : Disk) (m : Mem) (a : Abs) (o : Op) : Prop :=
  (m.step o).1 = (a.step o).1 ∧ Live (d.applyAll (m.step o).2.1) (m.step o).2.2 (a.step o).2

/-- A crash at cut `k` (torn when `b`) of an operation's writes leaves a disk that is `Down` for
the state before the operation or the state after it. -/
def CutOK (d : Disk) (m : Mem) (a : Abs) (o : Op) (k : Nat) (b : Bool) : Prop :=
  ∃ applied : Bool, Down (d.crash (m.step o).2.1 k b) (if applied then (a.step o).2 else a)

instance (m : Mem) (a : Abs) : Decidable (MemRep m a) := by
  unfold MemRep; infer_instance

instance (m : Mem) (a : Abs) : Decidable (CurRep m a) := by
  unfold CurRep; infer_instance

instance (d : Disk) (m : Mem) : Decidable (Mirror d m) := by
  unfold Mirror; infer_instance

instance (d : Disk) (m : Mem) (a : Abs) : Decidable (Live d m a) := by
  unfold Live; infer_instance

instance (d : Disk) (a : Abs) : Decidable (Down d a) := by
  unfold Down; split <;> infer_instance

/-- The bounded lookup equality of `CurRep` and `Admissible` gives equality at every key (keys of
neither map look up `none` in both). -/
theorem lookup_eq_of_keys {m₁ m₂ : KV}
    (h : ∀ k ∈ m₁.map (·.1) ++ m₂.map (·.1), lookup m₁ k = lookup m₂ k) (k : Key) :
    lookup m₁ k = lookup m₂ k := by
  by_cases hk : k ∈ m₁.map (·.1) ++ m₂.map (·.1)
  · exact h k hk
  · rw [List.mem_append, not_or] at hk
    have n₁ : (lookup m₁ k).isSome = false := by
      cases e : (lookup m₁ k).isSome
      · rfl
      · exact absurd ((Aegis.Proofs.Common.lookup_isSome_iff_mem m₁ k).mp e) hk.1
    have n₂ : (lookup m₂ k).isSome = false := by
      cases e : (lookup m₂ k).isSome
      · rfl
      · exact absurd ((Aegis.Proofs.Common.lookup_isSome_iff_mem m₂ k).mp e) hk.2
    rw [Option.isSome_eq_false_iff, Option.isNone_iff_eq_none] at n₁ n₂
    rw [n₁, n₂]

end Aegis.Proofs.SnapshotB
