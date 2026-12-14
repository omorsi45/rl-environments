# The starter's six bugs and the behavioral cases that catch them

The task's starter (`authoring/starter/`) is engine A's executable code with exactly six bugs
(design 06-P6, part P6a item 1). Each bug is also kept as a single-bug variant of engine A in the
mutant format of `authoring/testsupport/mutants.py` (`<dir>/mutation.json`, one exact text of
`reference_solutions/journal_oriented/Aegis/Impl/Journal/Engine.lean` replaced, plus an empty
`Aegis/Proofs.lean`), so QA can reuse them:

| Variant | Bug | Replacement in `Engine.lean` |
|---|---|---|
| `starter_no_torn_tail` | recovery returns `none` on any bad slot: a torn append makes the engine unbootable | `slotEntries (stripBad (d 1))` becomes `slotEntries (d 1)` |
| `starter_journal_first` | compaction rewrites the journal before writing the new base: a crash between them loses transactions | the compaction writes `[.replace 0 .., .replace 1 j]` become `[.replace 1 j, .replace 0 ..]` (the same change as `a_journal_first`) |
| `starter_drops_receipts` | compaction drops the receipts of compacted transactions: `audit` loses them, a compacted id is committed again | the new base's receipts `(allReceipts m).take c` become `[]` |
| `starter_drops_pin_images` | compaction drops the images of pinned snapshots below the new horizon: those pins become unavailable | the new base's pinned images become `[]` |
| `starter_memory_pins` | `snapshot` keeps a new pin only in memory: after a restart the pin is lost (until a compaction happens to write it) | the snapshot's write `[.append 1 (.pin (len m))]` becomes `[]` |
| `starter_keeps_stale` | recovery keeps the journal entries an interrupted compaction left below the new horizon: they are counted again and the disk is not faithful | `es1.filter (keepEntry b.h)` becomes `es1` |

`tests/test_starter.py` checks that the starter's code is engine A's code with exactly these six
replacements applied (comments aside; the starter also drops engine A's helper `stripBad`, which
only the torn-tail tolerance uses) and that each variant changes engine A by itself.

## Full suite results

`python -m verifier.behavioral.run_suite --bin <binary> --out <json>` on the authoring Mac
(8 cores, 8 GB), 2026-12-08, three suites at a time. Failing cases per family are `failed/total`.

| Binary | Passed / total | Failing per family | Seconds |
|---|---|---|---|
| starter | 7146 / 9937 | fixed 15/25, single 291/783, second 627/1671, interrupted 1857/7457, property 1/1 | 180 |
| `starter_no_torn_tail` | 10458 / 10748 | fixed 0/25, single 80/844, second 198/1947, interrupted 11/7931, property 1/1 | 209 |
| `starter_journal_first` | 13387 / 13956 | fixed 0/25, single 40/844, second 208/2526, interrupted 320/10560, property 1/1 | 298 |
| `starter_drops_receipts` | 11496 / 14285 | fixed 15/25, single 247/831, second 677/2619, interrupted 1849/10809, property 1/1 | 303 |
| `starter_drops_pin_images` | 11789 / 13978 | fixed 6/25, single 98/830, second 478/2556, interrupted 1606/10566, property 1/1 | 349 |
| `starter_memory_pins` | 11527 / 11994 | fixed 2/25, single 8/796, second 136/2052, interrupted 320/9120, property 1/1 | 403 |
| `starter_keeps_stale` | 13129 / 13986 | fixed 0/25, single 40/844, second 336/2556, interrupted 480/10560, property 1/1 | 302 |

Engine A passes all 13980 cases (`qa/acceptance_breadth/README.md`). The totals differ between
binaries because the crash families are generated from each binary's own traced write counts and
crashed states.

The first runs of the starter and of `starter_no_torn_tail` reported 32 and 44 failures as
`infrastructure:` (a write trace of a crashed state whose next boot fails exits 4). That was a
classification bug of the suite: an engine that cannot boot on a reachable disk is an engine
failure (`docs/CONTRACT.md` section 6), and the grader flagged `infrastructure_error` for it. It is
fixed (`EngineDown` in `independent_oracle/scenario_runner.py`,
`verifier/behavioral/tests/test_engine_down_classification.py`); the rows above for those two are
the runs after the fix, with no `infrastructure:` failure and the same pass counts as before.

## The cases that catch each bug

Each bug's own symptom, from the full runs (the case ids are those of the hidden suite):

| Variant | Family that catches it | Example case and message |
|---|---|---|
| `starter_no_torn_tail` | `single` (torn appends), `second`, `interrupted` | `single:T1:op0:k1:torn:same:direct`: `process 1: engine down (exit 4)` |
| `starter_journal_first` | `single` (a cut between the two compaction writes), `second`, `interrupted` | `single:T3:op2:k1:plain:same:direct`: the next commit gets `seq` 1 (two committed transactions lost) |
| `starter_drops_receipts` | `fixed` (any audit or duplicate after a compaction) and every crash family | `fixed:duplicate-of-a-compacted-id-returns-the-original-receipt`: `commit 1 0=9` answered `committed` |
| `starter_drops_pin_images` | `fixed` (a readat of a pin below the horizon) and every crash family | `fixed:pinned-snapshot-below-the-horizon`: `readat 1 0` answered `unavailable` |
| `starter_memory_pins` | `fixed` (only with a restart between the snapshot and a compaction past it) | `fixed:restart-between-every-op-T2`: `readat 1 0` answered `unavailable`; the single-process `fixed:pinned-snapshot-below-the-horizon` passes |
| `starter_keeps_stale` | `single` (a cut between the two compaction writes), `second`, `interrupted`; also durable-state failures (`not faithful`) | `single:T3:op2:k1:plain:same:direct`: the next commit gets `seq` 5 (the two stale transactions counted again) |

`verifier/behavioral/tests/test_starter_variants.py` (slow) builds each variant and runs the suite
filtered to the family in the second column, asserting the example case fails with its symptom and
no failure is `infrastructure:`. `verifier/formal/tests/test_grade_starter.py` (slow) grades the
starter: reward 0, policy and build pass, all 17 statements present with the right type and
`sorryAx`, none counted, the suite run and failed, no infrastructure error.

The public fixtures the starter fails are listed in `authoring/testsupport/golden.py`
(`STARTER_FAILS`): every compaction and crash fixture; it passes the sequential ones and the
crash-free restart.
