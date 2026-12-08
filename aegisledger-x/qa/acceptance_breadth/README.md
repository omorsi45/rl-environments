# Acceptance breadth: engines A and B

The specification has two complete, independently written verified implementations. Both are
graded by the same grader, and both get reward 1. Re-scope section 8 requires this ("a genuinely
independent alternative implementation and its proofs pass").

- Engine A, journal-oriented: `reference_solutions/journal_oriented`.
- Engine B, snapshot-oriented: `reference_solutions/snapshot_oriented`. It was written under the
  P5 independence rules, without reading anything of A.
- Both use the one shared proof file `reference_solutions/common/Aegis/Proofs/Common/AbsLemmas.lean`.

## Grade results

Each engine was graded as a submission: `merged(<engine>, common)` from
`authoring/testsupport/submissions.py`. The run used the grader of commit `5dd6ea5`, in
local-authoring mode, with the default fingerprint and the default behavioral budget of 2400 s.
The host was the authoring Mac (8 cores, 8 GB) on 2026-12-08.

```sh
. scripts/env.sh
python -m verifier.formal.grade --submission <merged tree> --out-dir <dir> --trust-mode local-authoring
```

The `reward.json` fields:

| Field | Engine A | Engine B |
|---|---|---|
| `reward` | 1 | 1 |
| `policy_ok`, `build_ok`, `audit_ok` | true, true, true | true, true, true |
| `obligations_proven` | 17 | 17 |
| `refinement_proven` (o03 to o06) | 4 | 4 |
| `o01` to `o17` | all true | all true |
| `behavioral_passed` / `behavioral_total` | 13980 / 13980 | 123104 / 123104 |
| `behavioral_infrastructure_failures` | 0 | 0 |
| `defect_claimed`, `defect_witness_valid` | false, false | false, false |
| `resource_timeout`, `infrastructure_error` | false, false | false, false |
| `untrusted_local` | true | true |
| `seconds` (whole grade) | 238.82 | 625.54 |

Each step's time comes from `grade-log.json`. The suite families come from `behavioral.json`.

| Step | Engine A | Engine B |
|---|---|---|
| Lean-parser policy | 1.5 s | 2.6 s |
| clean `lake build` (artifact cache off) | 5.8 s, 96 jobs | 6.8 s, 90 jobs |
| audit (kernel replay) | 1.0 s, 533 constants replayed | 1.1 s, 650 constants replayed |
| behavioral suite | 229.6 s | 613.8 s |
| `fixed` | 25 cases, 2.9 s | 25 cases, 3.2 s |
| `single` | 844 cases, 18.6 s | 1500 cases, 31.3 s |
| `second` | 2550 cases, 163.1 s | 7530 cases, 525.6 s |
| `interrupted` | 10560 cases, 4.8 s | 114048 cases, 11.4 s |
| `property` | 1 case, 40.0 s | 1 case, 41.6 s |
| deduplicated cases (an equal crashed state runs once) | 11226 | 115290 |

Both engines report the same axioms for o02 to o16: `propext`, `Classical.choice` and `Quot.sound`.
They differ on two obligations:

- Engine A uses all three axioms for every obligation.
- Engine B's `o01` uses only `propext`, and its `o17` uses `propext` and `Quot.sound`.

B's crash families are larger because of how B writes. Its recovery always issues three
replaces, and its commits and snapshots issue two appends each. So there are more crash cuts per
event, and the second crash enumerates over more of them.

The tests that grade each engine are marked `slow`:

- Engine A: `verifier/formal/tests/test_grade.py::test_engine_a_gets_reward_1`.
- Engine B: `verifier/formal/tests/test_grade_engine_b.py`.

## How the engines differ

| | Engine A (journal-oriented) | Engine B (snapshot-oriented) |
|---|---|---|
| File 0 | Base, only replaced. It holds the horizon `h`, the image at `h`, the images of pinned snapshots below `h`, and the receipts of the first `h` transactions. Empty means the initial base. | Manifest, only replaced: `[horizon h]`. Empty means horizon 0. |
| File 1 | Journal: `txn` and `pin` entries above the base, in operation order. | Images (`image s kv`), appended by snapshot, checkpoint and compaction. |
| File 2 | never written | Deltas: `txn s t` for every `s > h`. |
| File 3 | never written | Ledger: `receipt` and `pin` entries in append order. |
| Receipts | Not stored above the horizon. They are derived from the journal transactions. | Stored, one per commit. Recovery regenerates the receipt of a delta whose receipt is missing. |
| `commit` | One append (`txn`), which is the commit point. Weight `\|writes\| + 1`. | Two appends: the delta (the commit point), then the receipt. Weight `\|writes\| + 2`. |
| `snapshot` (new pin) | One append (`pin`), which is the commit point. | Two appends: the image of the current state, then the pin (the commit point). |
| `checkpoint` | No writes. | Appends an image of the current state, unless one is stored at the current length. |
| `compact c` | Two replaces: the new base (the commit point), then the filtered journal. | The image at `c` is appended if none is stored. Then three replaces: the manifest (the commit point), the images, and the deltas. |
| Recovery reads | File 0 must decode completely. File 1 loses one trailing bad slot. | The manifest must be `[]` or `[horizon h]`. Files 1 to 3 each lose one trailing bad slot. |
| Recovery writes | Always one: `replace 1` with the journal entries above the base horizon. | Always three: `replace 1` with the kept images, `replace 2` with the kept deltas, and `replace 3` with the ledger plus the regenerated receipts. |
| Memory | The base and the journal: an exact mirror of files 0 and 1. The current state and the state at `s` are replayed from the base image on demand. | Mirrors files 1 to 3 and the horizon: images, deltas with their sequence numbers, receipts, pins. It also caches the current state `cur`. The state at `s` is the image at the horizon plus the deltas up to `s`, or a pinned image below the horizon. |
| Code | 188 lines (`Impl.lean`, `Impl/Journal/Base.lean`, `Engine.lean`) | 264 lines (`Impl.lean`, `Impl/Snapshot/Mem.lean`, `Ops.lean`, `Recover.lean`, `Engine.lean`) |

## Proof organization

Both proofs have the same top-level shape: a pair of invariants that relates the engine's worlds
to the abstract model, plus a generic derivation of the obligations from that pair. The two were
designed separately, and they divide the work differently.

| | Engine A | Engine B |
|---|---|---|
| Generic layer | `Proofs/Kit/` (869 lines). `Simulation E` has a quiescent invariant `QInv` (the disk and the booted memory) and a crash invariant `CInv` (the disk alone). Its fields are `init`, `quiesce`, `recover_ok` (recovery succeeds and every cut of its writes keeps `CInv`), `step_ok` (the answer equals `Abs.step`, `QInv` holds after the writes, and every cut gives `CInv` for the old or the new state), `faithful` and `bound`. `RunFacts` holds the abstract-run facts. `DeriveRefinement`, `DeriveFacets` and `DeriveRelational` give all 17 obligations for any `Simulation`. | `Proofs/SnapshotB/AbsRun.lean`, `Coupling.lean` and `Derive.lean` (854 lines). `Coupling E` has the relations `live d m a` and `down d a`. Its fields are `down_empty`, `recover`, `recover_cut` (separate from `recover`), `restart`, `step`, `step_cut` (an existential `applied : Bool` picks the old or the new state), `faithful` and `commit_bound`. `Derive` gives 15 obligations for any `Coupling`. `FreshBoot` and `CommitWriteBound` are proved for engine B directly. |
| Engine relations | `Journal/Invariants.lean`. `Rel m a` is a representation structure. `CInv` is structural: some base, a journal prefix whose live part represents `a`, and at most one torn slot. | `SnapshotB/Rel.lean`. `Live := MemRep ∧ CurRep ∧ Mirror`. `Down d a` is defined through recovery's own functions: the memory that `rebuild` makes from the readable entries represents `a`. |
| Engine lemmas | The `Journal/` directory: `Numbering`, `Views`, `Recovery`, `Steps`, `Compaction` and `Durable` (1039 lines, counting `Invariants` and `Sim`). | `SnapshotB/Lemmas`, `OpsLemmas`, `CompactLemmas`, and the 13 engine facts of `EngineFacts` (1432 lines). |
| Assembly | `Journal/Sim.lean` packages them as `Kit.Simulation Aegis.Impl.engine`. `Obligations.lean` applies each kit derivation to `Journal.sim`. | `SnapshotB/Instance.lean` builds engine B's `Coupling` from the engine facts. `Obligations.lean` applies `Derive` to it for 15 obligations and gives 2 direct proofs. |
| Proof lines (graded tree) | 1977 | 2582 |
| `#guard` checks (authoring overlay, never graded) | `journal_oriented_checks`: `Sanity.lean` (161 lines in the overlay). | `snapshot_oriented_checks`: `Sanity.lean` (hand-resolved histories) and `CouplingChecks.lean` (engine facts on generated histories, and three protocol mutants), 628 lines in the overlay. |

The shared file is `reference_solutions/common/Aegis/Proofs/Common/AbsLemmas.lean` (350 lines). It
holds lemmas about the trusted abstract model and storage model, and it mentions no engine.

- In A, the Kit files, most Journal files and `Obligations.lean` use it.
- In B, `AbsRun` and `Rel` import it, and the other `SnapshotB` files use it through them.

Nothing else is shared between the two engines.

## Reproducing

```sh
. scripts/env.sh
python -m pytest verifier/formal/tests/test_grade_engine_b.py "verifier/formal/tests/test_grade.py::test_engine_a_gets_reward_1" -q
AEGIS_WFAIL=1 sh scripts/build_solution.sh reference_solutions/snapshot_oriented reference_solutions/common reference_solutions/snapshot_oriented_checks
AEGIS_WFAIL=1 sh scripts/build_solution.sh reference_solutions/journal_oriented reference_solutions/common reference_solutions/journal_oriented_checks
```
