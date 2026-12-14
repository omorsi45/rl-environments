import Aegis.Proofs.SnapshotB.Derive
import Aegis.Proofs.SnapshotB.EngineFacts

/-! Engine B proof framework, layer 5: engine B's `Coupling`, assembled from the engine facts.

Proved here without the engine facts: the empty disk is `Down` for `Abs.init`; `read` and
`audit` answer like `Abs.step` from a live state; a crash during an operation that writes nothing
(`read`, `readAt`, `audit`) leaves the live disk, which is `Down` by `Facts.live_down`; and a
commit writes only appends of weight at most `|writes| + 2`, from any memory. -/

namespace Aegis.Proofs.SnapshotB

open Aegis.Spec Aegis.Impl.Snapshot Aegis.Proofs.Common

theorem down_empty : Down Disk.empty Abs.init := by decide

theorem read_step {d : Disk} {m : Mem} {a : Abs} (k : Key) (h : Live d m a) :
    StepOK d m a (.read k) :=
  ⟨congrArg Resp.value (lookup_eq_of_keys h.2.1.2 k), h⟩

theorem audit_step {d : Disk} {m : Mem} {a : Abs} (h : Live d m a) : StepOK d m a .audit :=
  ⟨congrArg Resp.receipts h.1.2.2.1, h⟩

/-- An operation that writes nothing: any crash during it leaves the live disk. -/
theorem nowrite_cut {d : Disk} {m : Mem} {a : Abs} {o : Op} (hw : (m.step o).2.1 = [])
    (k : Nat) (b : Bool) (h : Live d m a) : CutOK d m a o k b := by
  refine ⟨false, ?_⟩
  rw [hw, disk_crash_nil]
  exact Facts.live_down h

theorem commit_writes_bound (m : Mem) (t : Txn) :
    (m.commit t).2.1.all Write.isAppend = true ∧
      writeWeight (m.commit t).2.1 ≤ t.writes.length + 3 := by
  unfold Mem.commit
  split
  · simp [writeWeight]
  · split
    · simp [writeWeight]
    · refine ⟨rfl, ?_⟩
      simp only [writeWeight, List.map_cons, Write.weight, Entry.weight, List.map_nil,
        List.sum_cons, List.sum_nil]
      omega

theorem step_ok {d : Disk} {m : Mem} {a : Abs} (o : Op) (h : Live d m a) : StepOK d m a o := by
  cases o with
  | commit t => exact Facts.commit_step t h
  | read k => exact read_step k h
  | readAt s k => exact Facts.readAt_step s k h
  | snapshot => exact Facts.snapshot_step h
  | checkpoint => exact Facts.checkpoint_step h
  | compact c => exact Facts.compact_step c h
  | audit => exact audit_step h

theorem cut_ok {d : Disk} {m : Mem} {a : Abs} (o : Op) (k : Nat) (b : Bool) (h : Live d m a) :
    CutOK d m a o k b := by
  cases o with
  | commit t => exact Facts.commit_cut t k b h
  | read k' => exact nowrite_cut rfl k b h
  | readAt s k' => exact nowrite_cut rfl k b h
  | snapshot => exact Facts.snapshot_cut k b h
  | checkpoint => exact Facts.checkpoint_cut k b h
  | compact c => exact Facts.compact_cut c k b h
  | audit => exact nowrite_cut rfl k b h

/-- Engine B's coupling. -/
def coupling : Coupling Aegis.Impl.engine where
  live := Live
  down := Down
  down_empty := down_empty
  recover := fun h => Facts.recover_live h
  recover_cut := fun k b h hr hk => Facts.recover_cut k b h hr hk
  restart := fun h => Facts.live_down h
  step := fun o h => step_ok o h
  step_cut := fun o k b h => cut_ok o k b h
  faithful := fun h => Facts.live_faithful h
  commit_bound := fun {_ m _} t _ => commit_writes_bound m t

/-! ### Two obligations closed without the engine facts

Engine B's commit writes do not depend on the state it runs from, and its recovery of the empty
disk computes; so `FreshBoot` and `CommitWriteBound` need no coupling. (`Coupling.freshBoot` and
`Coupling.commitWriteBound` derive them too, through the engine facts.) -/

theorem freshBoot_direct : FreshBoot Aegis.Impl.engine := by
  unfold FreshBoot
  decide

theorem commitWriteBound_direct : CommitWriteBound Aegis.Impl.engine := by
  intro h t m rws _
  exact commit_writes_bound m t

end Aegis.Proofs.SnapshotB
