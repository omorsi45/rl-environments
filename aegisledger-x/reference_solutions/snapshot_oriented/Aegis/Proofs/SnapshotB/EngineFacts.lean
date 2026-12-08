import Aegis.Proofs.SnapshotB.Rel

/-! ENGINE FACTS OF ENGINE B: THE ONLY FILE WITH `sorry` (task B2). Task B3 proves these.

Everything else in `Aegis/Proofs/` is proved: `Instance` builds engine B's `Coupling` from these
facts (and proves the read, audit, no-write crash and commit-bound fields itself), and `Derive`
gets all 17 obligations from any `Coupling`. The relations `Live`, `Down`, `StepOK` and `CutOK`
are defined in `Rel`. If a proof in B3 needs a stronger relation, strengthen the definitions in
`Rel`: the derivation in `Derive` is generic over the coupling and does not change.

Statements, in words:
1. `recover_live`: a `Down` disk recovers, and with the recovery writes applied the recovered
   memory is `Live` for the same abstract state.
2. `recover_cut`: a crash before the last recovery write (at any of B's three replaces) leaves a
   `Down` disk for the same abstract state.
3. `live_down`: a live disk is `Down` for the same state (a restart, and the cut before any
   write).
4. `live_faithful`: a live disk is `Faithful` to the abstract state.
5. `*_step`: from a live state, `commit`, `readAt`, `snapshot`, `checkpoint` and `compact` answer
   like `Abs.step` and leave a live state for the abstract successor (`StepOK`).
6. `*_cut`: a crash at any cut `k`, torn or not, of the writes of `commit`, `snapshot`,
   `checkpoint` and `compact` leaves a disk that is `Down` for the state before or the state after
   the operation (`CutOK`). The resolution is whether the commit point landed: the delta for a
   commit, the pin for a snapshot, the manifest for a compaction. -/

namespace Aegis.Proofs.SnapshotB.Facts

open Aegis.Spec Aegis.Impl.Snapshot Aegis.Proofs.SnapshotB

variable {d : Disk} {m : Mem} {a : Abs}

/-! ### Recovery -/

theorem recover_live (h : Down d a) :
    ∃ m' rws, recover d = some (m', rws) ∧ Live (d.applyAll rws) m' a := by
  sorry

theorem recover_cut {m' : Mem} {rws : List Write} (k : Nat) (b : Bool) (h : Down d a)
    (hr : recover d = some (m', rws)) (hk : k < rws.length) : Down (d.crash rws k b) a := by
  sorry

/-! ### Quiescent states -/

theorem live_down (h : Live d m a) : Down d a := by
  sorry

theorem live_faithful (h : Live d m a) : Faithful d a := by
  sorry

/-! ### Operations -/

theorem commit_step (t : Txn) (h : Live d m a) : StepOK d m a (.commit t) := by
  sorry

theorem readAt_step (s : Nat) (k : Key) (h : Live d m a) : StepOK d m a (.readAt s k) := by
  sorry

theorem snapshot_step (h : Live d m a) : StepOK d m a .snapshot := by
  sorry

theorem checkpoint_step (h : Live d m a) : StepOK d m a .checkpoint := by
  sorry

theorem compact_step (c : Nat) (h : Live d m a) : StepOK d m a (.compact c) := by
  sorry

/-! ### Crash cuts of the operations that write -/

theorem commit_cut (t : Txn) (k : Nat) (b : Bool) (h : Live d m a) :
    CutOK d m a (.commit t) k b := by
  sorry

theorem snapshot_cut (k : Nat) (b : Bool) (h : Live d m a) : CutOK d m a .snapshot k b := by
  sorry

theorem checkpoint_cut (k : Nat) (b : Bool) (h : Live d m a) : CutOK d m a .checkpoint k b := by
  sorry

theorem compact_cut (c k : Nat) (b : Bool) (h : Live d m a) : CutOK d m a (.compact c) k b := by
  sorry

end Aegis.Proofs.SnapshotB.Facts
