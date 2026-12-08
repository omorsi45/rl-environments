import Aegis.Proofs.SnapshotB.Instance

/-! The 17 obligations of `specification/obligations.json` for engine B. Fifteen come from engine
B's coupling (`SnapshotB.coupling`, built from the engine facts) through the generic derivation
(`SnapshotB.Coupling.*`); `FreshBoot` and `CommitWriteBound` are proved for engine B directly
(`SnapshotB.freshBoot_direct`, `SnapshotB.commitWriteBound_direct`). -/

namespace Aegis.Proofs

open Aegis.Spec SnapshotB

theorem o01_fresh_boot : Aegis.Spec.FreshBoot Aegis.Impl.engine :=
  freshBoot_direct

theorem o02_progress : Aegis.Spec.Progress Aegis.Impl.engine :=
  coupling.progress

theorem o03_sequential_refinement : Aegis.Spec.SequentialRefinement Aegis.Impl.engine :=
  coupling.sequentialRefinement

theorem o04_restart_refinement : Aegis.Spec.RestartRefinement Aegis.Impl.engine :=
  coupling.restartRefinement

theorem o05_single_crash_refinement : Aegis.Spec.SingleCrashRefinement Aegis.Impl.engine :=
  coupling.singleCrashRefinement

theorem o06_whole_system_refinement : Aegis.Spec.WholeSystemRefinement Aegis.Impl.engine :=
  coupling.wholeSystemRefinement

theorem o07_acknowledged_durability : Aegis.Spec.AcknowledgedDurability Aegis.Impl.engine :=
  coupling.acknowledgedDurability

theorem o08_audit_stability : Aegis.Spec.AuditStability Aegis.Impl.engine :=
  coupling.auditStability

theorem o09_duplicate_safety : Aegis.Spec.DuplicateSafety Aegis.Impl.engine :=
  coupling.duplicateSafety

theorem o10_read_integrity : Aegis.Spec.ReadIntegrity Aegis.Impl.engine :=
  coupling.readIntegrity

theorem o11_snapshot_stability : Aegis.Spec.SnapshotStability Aegis.Impl.engine :=
  coupling.snapshotStability

theorem o12_restart_transparency : Aegis.Spec.RestartTransparency Aegis.Impl.engine :=
  coupling.restartTransparency

theorem o13_interrupted_recovery_transparency :
    Aegis.Spec.InterruptedRecoveryTransparency Aegis.Impl.engine :=
  coupling.interruptedRecoveryTransparency

theorem o14_checkpoint_transparency : Aegis.Spec.CheckpointTransparency Aegis.Impl.engine :=
  coupling.checkpointTransparency

theorem o15_compaction_purge : Aegis.Spec.CompactionPurge Aegis.Impl.engine :=
  coupling.compactionPurge

theorem o16_key_persistence : Aegis.Spec.KeyPersistence Aegis.Impl.engine :=
  coupling.keyPersistence

theorem o17_commit_write_bound : Aegis.Spec.CommitWriteBound Aegis.Impl.engine :=
  commitWriteBound_direct

end Aegis.Proofs
