import Aegis.Spec
import Aegis.Impl
import Aegis.Proofs.Basic

/-! The seventeen obligations of `docs/OBLIGATIONS.md`, under the names the grader looks up.
Each statement must stay exactly as written: `Aegis.Spec.<Prop> Aegis.Impl.engine`. Replace every
`sorry` by a proof; helper definitions and lemmas can go in any module under `Aegis/Proofs/`. -/

theorem Aegis.Proofs.o01_fresh_boot : Aegis.Spec.FreshBoot Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o02_progress : Aegis.Spec.Progress Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o03_sequential_refinement : Aegis.Spec.SequentialRefinement Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o04_restart_refinement : Aegis.Spec.RestartRefinement Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o05_single_crash_refinement : Aegis.Spec.SingleCrashRefinement Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o06_whole_system_refinement : Aegis.Spec.WholeSystemRefinement Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o07_acknowledged_durability : Aegis.Spec.AcknowledgedDurability Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o08_audit_stability : Aegis.Spec.AuditStability Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o09_duplicate_safety : Aegis.Spec.DuplicateSafety Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o10_read_integrity : Aegis.Spec.ReadIntegrity Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o11_snapshot_stability : Aegis.Spec.SnapshotStability Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o12_restart_transparency : Aegis.Spec.RestartTransparency Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o13_interrupted_recovery_transparency : Aegis.Spec.InterruptedRecoveryTransparency Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o14_checkpoint_transparency : Aegis.Spec.CheckpointTransparency Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o15_compaction_purge : Aegis.Spec.CompactionPurge Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o16_key_persistence : Aegis.Spec.KeyPersistence Aegis.Impl.engine := by sorry

theorem Aegis.Proofs.o17_commit_write_bound : Aegis.Spec.CommitWriteBound Aegis.Impl.engine := by sorry
