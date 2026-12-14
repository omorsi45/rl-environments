# The 17 obligations

Each obligation is a proposition about an engine `E : Aegis.Spec.Engine`, defined in
`Aegis/Spec/Obligations.lean`. You prove each one about the engine the binary runs,
`Aegis.Impl.engine`, as a theorem with exactly this name and statement:

```lean
theorem Aegis.Proofs.<name> : Aegis.Spec.<Prop> Aegis.Impl.engine := ...
```

The grader compares the statement as a Lean expression, so it must be literally
`Aegis.Spec.<Prop> Aegis.Impl.engine` (not an unfolded or restated version), with no universe
parameters. `Aegis/Proofs.lean` already states all 17 with `sorry`; the list and its order are in
`obligations.json`. `Aegis.Spec.AllObligations E` is their conjunction (used only by
`docs/DEFECTS.md`).

Vocabulary of `Aegis/Spec/System.lean` used below:

- A **history** `h : List Event` is a list of events: `op o` (run and answer `o`), `crash o k torn`
  (start `o`, then die after `k` of its writes, tearing the next if `torn`), `restart`
  (a new process: memory is lost, the disk stays). See `docs/CONTRACT.md` section 7.
- `World.event` and `World.run` run an engine on a history from the empty disk; `resps E h` is the
  list of responses (`some r` for an answered `op`, `none` for the other events and for an `op`
  whose boot failed), and `finalWorld E h` the world afterwards (its `disk` and its `mem`, which is
  `some _` exactly when the last event was an answered `op`: a quiescent point).
- A **resolution** `res : List Bool` says for each event whether it took effect (only the value
  at a `crash` event matters). `Abs.run` replays the history on the abstract state `Abs`
  (`Aegis/Spec/Abstract.lean`) under a resolution. `Matches E h res` means `res` has one entry per
  event and the engine's responses equal the abstract responses under `res`.
- `Faithful d a`: every readable slot of disk `d` is admissible for the abstract state `a`
  (`docs/CONTRACT.md` section 8).
- `NoCrash g`: `g` has no `crash` event.

| # | Theorem | Prop |
|---|---|---|
| 1 | `Aegis.Proofs.o01_fresh_boot` | `Aegis.Spec.FreshBoot` |
| 2 | `Aegis.Proofs.o02_progress` | `Aegis.Spec.Progress` |
| 3 | `Aegis.Proofs.o03_sequential_refinement` | `Aegis.Spec.SequentialRefinement` |
| 4 | `Aegis.Proofs.o04_restart_refinement` | `Aegis.Spec.RestartRefinement` |
| 5 | `Aegis.Proofs.o05_single_crash_refinement` | `Aegis.Spec.SingleCrashRefinement` |
| 6 | `Aegis.Proofs.o06_whole_system_refinement` | `Aegis.Spec.WholeSystemRefinement` |
| 7 | `Aegis.Proofs.o07_acknowledged_durability` | `Aegis.Spec.AcknowledgedDurability` |
| 8 | `Aegis.Proofs.o08_audit_stability` | `Aegis.Spec.AuditStability` |
| 9 | `Aegis.Proofs.o09_duplicate_safety` | `Aegis.Spec.DuplicateSafety` |
| 10 | `Aegis.Proofs.o10_read_integrity` | `Aegis.Spec.ReadIntegrity` |
| 11 | `Aegis.Proofs.o11_snapshot_stability` | `Aegis.Spec.SnapshotStability` |
| 12 | `Aegis.Proofs.o12_restart_transparency` | `Aegis.Spec.RestartTransparency` |
| 13 | `Aegis.Proofs.o13_interrupted_recovery_transparency` | `Aegis.Spec.InterruptedRecoveryTransparency` |
| 14 | `Aegis.Proofs.o14_checkpoint_transparency` | `Aegis.Spec.CheckpointTransparency` |
| 15 | `Aegis.Proofs.o15_compaction_purge` | `Aegis.Spec.CompactionPurge` |
| 16 | `Aegis.Proofs.o16_key_persistence` | `Aegis.Spec.KeyPersistence` |
| 17 | `Aegis.Proofs.o17_commit_write_bound` | `Aegis.Spec.CommitWriteBound` |

## Meaning of each

**1. `FreshBoot`.** The engine boots on the empty disk: `E.recover Disk.empty` is `some _`.

**2. `Progress`.** Every `op` event of every history is answered: in any history, the response at
the position of an `op` event is never `none`. Since an `op` is answered whenever the engine has
memory or boots, this says that booting succeeds on every disk that any history (any operations,
crashes at any cut, torn or not, and restarts) can produce.

**3. `SequentialRefinement`.** In one process without crashes or restarts, the engine answers
every list of operations exactly as the abstract model does: for every `os : List Op`, the
history `os.map Event.op` matches the abstract run with no crash resolved.

**4. `RestartRefinement`.** The same for every history without crashes, restarts included: what
the engine stores on disk is enough to answer, after any number of restarts, exactly as the
abstract model does.

**5. `SingleCrashRefinement`.** Every history with at most one `crash` event matches the
abstract model under some resolution: the crashed operation either took full effect or none,
as far as any later answer can tell.

**6. `WholeSystemRefinement`.** Every history, with any number of crashes (during operations
and during recovery, torn or not) and restarts, matches the abstract model under some resolution
`res`; and if the history ends at a quiescent point (the final world has memory), the final disk
is `Faithful` to the abstract state that `res` reaches. The resolution is chosen per history.

**7. `AcknowledgedDurability`.** If the response at position `i` is `committed r` and a later
response, at `j > i`, is `receipts rs` (an `audit`), then `r` is in `rs`, whatever crashes and
restarts happened in between.

**8. `AuditStability`.** The receipts of an earlier `audit` are a prefix (`<+:`) of those of
any later `audit` in the same history.

**9. `DuplicateSafety`.** Two `committed` responses at different positions of a history carry
receipts with different transaction ids.

**10. `ReadIntegrity`.** If a `read k` or `readat s k` is answered `value (some v)`, then some
earlier event of the history was a commit (an `op` or a `crash` of `commit t`) of a transaction
`t` with the write `(k, v)`: the engine never invents a value.

**11. `SnapshotStability`.** After a response `snapshotted s` at position `i`, every later
`readat s k` is answered with a `value` (never `unavailable`), and two later `readat s k` of the
same `k` get the same answer.

**12. `RestartTransparency`.** For any history `h` and any crash-free continuation `g`,
inserting a `restart` between them changes none of the answers in `g`.

**13. `InterruptedRecoveryTransparency`.** For any `h`, any crash-free `g`, any `k` and `torn`,
inserting the event `crash (read 0) k torn` (a recovery that is cut after `k` writes, or completes
when `k` is large enough) between them changes none of the answers in `g`.

**14. `CheckpointTransparency`.** For any `h` and crash-free `g`, inserting an `op checkpoint`
between them changes none of the answers in `g` (the checkpoint's own answer is not compared).

**15. `CompactionPurge`.** If a `compact c` right after `h` is answered `ok`, then at every
later quiescent point (the history `h ++ op (compact c) :: g` ends with memory), no file holds a
readable `txn s t` entry with `s ≤ c`.

**16. `KeyPersistence`.** If `commit t` at position `i` is answered `committed` and `(k, v)` is
one of its writes, no later `read k` is answered `value none`.

**17. `CommitWriteBound`.** After any history, if the world boots (with memory it does not need
to, and there are no recovery writes; otherwise recovery runs and issues its writes `rws`) and
then runs `commit t` for any transaction `t`, the writes of that commit (not counting `rws`) are
all appends, and their total weight is at most `t.writes.length + 3` (`docs/CONTRACT.md` section 9).
