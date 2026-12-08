import Aegis.Proofs.Sanity
import Aegis.Proofs.Common.AbsLemmas
import Aegis.Proofs.Kit.RunFacts
import Aegis.Proofs.Kit.Simulation
import Aegis.Proofs.Kit.DeriveRefinement
import Aegis.Proofs.Kit.DeriveFacets
import Aegis.Proofs.Kit.DeriveRelational
import Aegis.Proofs.Journal.Numbering
import Aegis.Proofs.Journal.Invariants
import Aegis.Proofs.Journal.Views
import Aegis.Proofs.Journal.Recovery
import Aegis.Proofs.Journal.Durable
import Aegis.Proofs.Journal.Steps
import Aegis.Proofs.Journal.Compaction
import Aegis.Proofs.Journal.Sim

/-! The seventeen obligations for engine A, under the names of `specification/obligations.json`.
Each is the kit's derivation applied to engine A's simulation `Journal.sim`. -/

theorem Aegis.Proofs.o01_fresh_boot : Aegis.Spec.FreshBoot Aegis.Impl.engine :=
  Aegis.Proofs.Kit.freshBoot Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o02_progress : Aegis.Spec.Progress Aegis.Impl.engine :=
  Aegis.Proofs.Kit.progress Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o03_sequential_refinement : Aegis.Spec.SequentialRefinement Aegis.Impl.engine :=
  Aegis.Proofs.Kit.sequentialRefinement Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o04_restart_refinement : Aegis.Spec.RestartRefinement Aegis.Impl.engine :=
  Aegis.Proofs.Kit.restartRefinement Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o05_single_crash_refinement : Aegis.Spec.SingleCrashRefinement Aegis.Impl.engine :=
  Aegis.Proofs.Kit.singleCrashRefinement Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o06_whole_system_refinement : Aegis.Spec.WholeSystemRefinement Aegis.Impl.engine :=
  Aegis.Proofs.Kit.wholeSystemRefinement Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o07_acknowledged_durability : Aegis.Spec.AcknowledgedDurability Aegis.Impl.engine :=
  Aegis.Proofs.Kit.acknowledgedDurability Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o08_audit_stability : Aegis.Spec.AuditStability Aegis.Impl.engine :=
  Aegis.Proofs.Kit.auditStability Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o09_duplicate_safety : Aegis.Spec.DuplicateSafety Aegis.Impl.engine :=
  Aegis.Proofs.Kit.duplicateSafety Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o10_read_integrity : Aegis.Spec.ReadIntegrity Aegis.Impl.engine :=
  Aegis.Proofs.Kit.readIntegrity Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o11_snapshot_stability : Aegis.Spec.SnapshotStability Aegis.Impl.engine :=
  Aegis.Proofs.Kit.snapshotStability Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o12_restart_transparency : Aegis.Spec.RestartTransparency Aegis.Impl.engine :=
  Aegis.Proofs.Kit.restartTransparency Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o13_interrupted_recovery_transparency : Aegis.Spec.InterruptedRecoveryTransparency Aegis.Impl.engine :=
  Aegis.Proofs.Kit.interruptedRecoveryTransparency Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o14_checkpoint_transparency : Aegis.Spec.CheckpointTransparency Aegis.Impl.engine :=
  Aegis.Proofs.Kit.checkpointTransparency Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o15_compaction_purge : Aegis.Spec.CompactionPurge Aegis.Impl.engine :=
  Aegis.Proofs.Kit.compactionPurge Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o16_key_persistence : Aegis.Spec.KeyPersistence Aegis.Impl.engine :=
  Aegis.Proofs.Kit.keyPersistence Aegis.Proofs.Journal.sim

theorem Aegis.Proofs.o17_commit_write_bound : Aegis.Spec.CommitWriteBound Aegis.Impl.engine :=
  Aegis.Proofs.Kit.commitWriteBound Aegis.Proofs.Journal.sim
