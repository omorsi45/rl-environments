import Aegis.Spec
import Aegis.Impl
import Aegis.Proofs.Kit.Simulation
import Aegis.Proofs.Journal.Invariants
import Aegis.Proofs.Journal.Recovery
import Aegis.Proofs.Journal.Durable
import Aegis.Proofs.Journal.Steps
import Aegis.Proofs.Journal.Compaction

/-! Engine A's simulation value: the quiescent and crash invariants of `Invariants.lean`
packaged with the recovery, step, faithfulness and write-bound lemmas as a
`Kit.Simulation Aegis.Impl.engine`. The seventeen obligations follow from it through the
kit's derivations (see `Aegis/Proofs.lean`). -/

namespace Aegis.Proofs.Journal

open Aegis.Spec

/-- Every operation: the response agrees with the abstract model, the quiescent invariant
holds after the writes, and every crash cut satisfies the crash invariant for the old or
the new abstract state. -/
theorem step_ok (d : Disk) (m : Aegis.Impl.Journal.Mem) (a : Abs) (o : Op)
    (hq : Aegis.Proofs.Journal.QInv d m a) :
    (Aegis.Impl.engine.step d m o).1 = (a.step o).1 ∧
    Aegis.Proofs.Journal.QInv (d.applyAll (Aegis.Impl.engine.step d m o).2.1)
      (Aegis.Impl.engine.step d m o).2.2 (a.step o).2 ∧
    ∀ k b, Aegis.Proofs.Journal.CInv (d.crash (Aegis.Impl.engine.step d m o).2.1 k b) a ∨
      Aegis.Proofs.Journal.CInv (d.crash (Aegis.Impl.engine.step d m o).2.1 k b) (a.step o).2 := by
  cases o with
  | commit t => exact step_ok_commit d m a t hq
  | read k => exact step_ok_read d m a k hq
  | readAt s k => exact step_ok_readAt d m a s k hq
  | snapshot => exact step_ok_snapshot d m a hq
  | checkpoint => exact step_ok_checkpoint d m a hq
  | compact c => exact step_ok_compact d m a c hq
  | audit => exact step_ok_audit d m a hq

/-- Engine A as a crash-refinement simulation of the abstract model. -/
def sim : Aegis.Proofs.Kit.Simulation Aegis.Impl.engine where
  QInv := Aegis.Proofs.Journal.QInv
  CInv := Aegis.Proofs.Journal.CInv
  init := Aegis.Proofs.Journal.cinv_empty
  quiesce := Aegis.Proofs.Journal.quiesce
  recover_ok := Aegis.Proofs.Journal.recover_ok
  step_ok := step_ok
  faithful := Aegis.Proofs.Journal.faithful
  bound := Aegis.Proofs.Journal.bound

end Aegis.Proofs.Journal
