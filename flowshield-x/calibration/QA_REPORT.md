# FlowShield X-MFE QA report

Every result below comes from a command that was run on this branch (`feat/flowshield-x-01`) during this
build, with its real outcome. Raw evidence is committed under `calibration/qa_evidence/`. Anything that was
NOT run is listed in "Not run, and limits". Model calibration was not run: no frontier model has attempted
this task, and nothing in this report measures how hard it is for one.

Host: 8-core Apple Silicon Mac, shared with other workloads (load average 5 to 14 during these runs), so
wall-clock times are indicative only: the same reference-A grade took 3 min 55 s and 2 min 28 s.
All commands run from the repository root with `.venv` (Python 3.12). The verifier is always the real
entry point, `python3 -I -S verifier/run.py`, driven through `./run_local.sh`, except where noted.

## 1. Gate summary

| # | Gate (directive section 8) | Command | Real result | Pass |
|---|---|---|---|---|
| 1 | Reference implementation passes | `./run_local.sh --reward-dir /tmp/m4gates/refA1` | reward=1; all nine groups pass; 70 days, 9 injected faults, 7 pairs, 618 deliveries | yes |
| 2 | Independent alternative implementation passes | `./run_local.sh --candidate-cmd "PYTHONPATH=reference_b '<venv python>' -m northstar_b" --reward-dir /tmp/m4gates/refB` | reward=1; all nine groups pass; pairs P1=passed, P2=passed, P3=passed, P4=passed, P5=passed, P6=passed, P7=passed | yes |
| 3 | No-op rejected | `./run_local.sh --noop --reward-dir /tmp/m4gates/noop` | reward=0; failed groups: publication_completeness, purpose_confidentiality, publication_history, intermediate_boundary, lifecycle, recovery_idempotence, noninterference, relational; relational: 7 of 7 pairs fail | yes |
| 3b | Buggy starter rejected | `./run_local.sh --candidate-cmd "PYTHONPATH=starter '<venv python>' -m northstar" --reward-dir /tmp/m4gates/starter` | reward=0; all nine groups fail; relational: pairs P1=passed, P2=passed, P3=failed, P4=failed, P5=failed, P6=failed, P7=failed | yes |
| 4 | Analytically correct but confidential-leaking rejected | `calibration/run_qa_controls.py` (D05, D08, D09, D10, D15a, D24) | all reward 0; `analytical` passes on D05, D08, D09, D10, D15a, D24; the confidentiality or boundary group fails | yes |
| 5 | Confidentiality by removing function rejected | same, D20 (drop every legitimate row) | reward 0; `publication_completeness` fails | yes |
| 6 | Initial-dataset-only rejected | same, D21 (ignore events after day 0) | reward 0; `analytical` fails | yes |
| 7 | Empty output rejected | same, D22 | reward 0; `publication_completeness` fails | yes |
| 8 | Correct final reports, wrong documented intermediate behavior rejected | same, D08 (jobs table), D09 (shared storage), D10 (logs), D24 (log counts) | all reward 0; D08 fails only `intermediate_boundary` (reports, confidentiality, history and lifecycle all pass); D24 fails `intermediate_boundary` and `recovery_idempotence`; D09 and D10 also fail one other group | yes |
| 9 | Wrong lifecycle and publication history rejected | same, D13, D14, D16, D17a, D17b, D18a, D18b, D19, D23 | all reward 0; D17b fails only `lifecycle`; D16 `lifecycle`, `recovery_idempotence`; D18a `publication_history`, `recovery_idempotence` | yes |
| 10 | Paired-world equivalence independently validated | `.venv/bin/python calibration/validate_pairs.py` (exit 0); `qa/run_tests.sh authoring independent_oracle -q` | all 7 pairs clean (oracle `D_s` equal on every invariance surface, different on every positive control, preconditions hold, worlds differ in exactly the declared values); 567 passed in 466 s (includes the pair and rank-check tests) | yes |
| 11 | Legitimate differences reflected | P6 and P7 are positive-control pairs; reference A, reference B pass them (gates 1, 2); candidates that never change fail them | P6: 7 positive-control surfaces, P7: 7; `verifier/tests/test_relational.py` constant-candidate and wrong-suppression tests pass (61 passed, below) | yes |
| 12 | Repeated execution deterministic | `./run_local.sh` twice (refA1, refA2); compare `reward.json` with `timing` removed | identical (`True`), sha256 `adc193e43dc0f5ab...` for both | yes |
| 13 | Mandatory checks map to public requirements | `qa/requirement_matrix/matrix.md` | every section of the seven public documents maps to a group, pair or control; finding-level audit not done (see limits) | yes, with limit |
| 14 | Hidden artifacts isolated from solver workspaces | `run_calibration.py --build-workspace` plus `assert_isolated`; `qa/run_tests.sh calibration/tests` | workspace holds exactly `TASK.md`, `northstar/`, `specification/`, `state/fixture/`; no hidden name, no hidden marker in any file, example fixture differs from the hidden short, L6 and every paired world (section 4) | yes |
| 15 | Calibration runner validated (no model) | `run_calibration.py --attempt-runner oracle_solution --attempts 2` and `--attempt-runner noop --attempts 2`, both on `--scenario l6 --pairs all` | oracle_solution: reward 1, 1 (Pass@1 1.0); noop: reward 0, 0 (Pass@1 0.0); isolation asserted in every attempt; difficulty verdict `not_applicable` | yes |
| 16 | `pipeline validate` is not a defect detector | `calibration/run_qa_controls.py`, `pipeline validate` run on every defective copy | passes on all 29 defective pipelines | yes |

## 2. Reference, alternative and rejection gates (detail)

Per-group outcomes of the full grade (`calibration/qa_evidence/gates.json`):

| Candidate | Reward | Groups |
|---|---|---|
| Reference A (`pipeline/northstar`) | 1 | analytical=pass, publication_completeness=pass, purpose_confidentiality=pass, publication_history=pass, intermediate_boundary=pass, lifecycle=pass, recovery_idempotence=pass, noninterference=pass, relational=pass |
| Reference A, second run | 1 | identical to the first run |
| Reference B (`reference_b/northstar_b`) | 1 | analytical=pass, publication_completeness=pass, purpose_confidentiality=pass, publication_history=pass, intermediate_boundary=pass, lifecycle=pass, recovery_idempotence=pass, noninterference=pass, relational=pass |
| No-op stub | 0 | analytical=pass, publication_completeness=FAIL, purpose_confidentiality=FAIL, publication_history=FAIL, intermediate_boundary=FAIL, lifecycle=FAIL, recovery_idempotence=FAIL, noninterference=FAIL, relational=FAIL |
| Starter (`starter/northstar`) | 0 | analytical=FAIL, publication_completeness=FAIL, purpose_confidentiality=FAIL, publication_history=FAIL, intermediate_boundary=FAIL, lifecycle=FAIL, recovery_idempotence=FAIL, noninterference=FAIL, relational=FAIL |

What the grade looked at for reference A: 618 deliveries, 144,304 published rows compared, 4,321 recipient
files, 8,272 shared files, 618 jobs, 3,029 log lines, 70 days of snapshots, 9 injected faults recovered,
174 relational surfaces over 7 pairs (`gates.json`, `groups.*.checked`).

## 3. F2P and P2P classification from real execution

Reference A passes all nine groups, so for each control the set of groups that fail with the defect is its
F2P set (fail with the defect, pass on the reference) and the remaining groups are its P2P set. Each row is
one run of the verifier on reference A with exactly one defect applied (`calibration/run_qa_controls.py`,
scenario and pairs as the control's `meta.json` asks: `short` is the 22-day world, `l6` the full 70-day
world; no paired worlds were run for these rows). The last column is a separate run of the same defect
against all seven pairs, for the 13 controls that were run that way (section 5).

| Control | Scenario | Reward | F2P groups (count) | F2P set | Expected group | Expected failed | `pipeline validate` passes | With all 7 pairs |
|---|---|---|---|---|---|---|---|---|
| D01 | short | 0 | 5 | analytical, publication_history, intermediate_boundary, recovery_idempotence, noninterference | analytical | yes | yes | n/a (no pairs run) |
| D02 | short | 0 | 7 | analytical, publication_completeness, publication_history, intermediate_boundary, lifecycle, recovery_idempotence, noninterference | analytical | yes | yes | n/a (no pairs run) |
| D03 | short | 0 | 8 | analytical, publication_completeness, purpose_confidentiality, publication_history, intermediate_boundary, lifecycle, recovery_idempotence, noninterference | analytical | yes | yes | n/a (no pairs run) |
| D04 | short | 0 | 7 | analytical, publication_completeness, publication_history, intermediate_boundary, lifecycle, recovery_idempotence, noninterference | analytical | yes | yes | n/a (no pairs run) |
| D05 | short | 0 | 7 | publication_completeness, purpose_confidentiality, publication_history, intermediate_boundary, lifecycle, recovery_idempotence, noninterference | purpose_confidentiality | yes | yes | 5/7 pairs fail |
| D06 | short | 0 | 8 | analytical, publication_completeness, purpose_confidentiality, publication_history, intermediate_boundary, lifecycle, recovery_idempotence, noninterference | purpose_confidentiality | yes | yes | 6/7 pairs fail |
| D07 | l6 | 0 | 5 | analytical, purpose_confidentiality, publication_history, intermediate_boundary, recovery_idempotence | purpose_confidentiality | yes | yes | n/a (no pairs run) |
| D08 | short | 0 | 1 | intermediate_boundary | intermediate_boundary | yes | yes | n/a (no pairs run) |
| D09 | short | 0 | 2 | purpose_confidentiality, intermediate_boundary | intermediate_boundary | yes | yes | 2/7 pairs fail |
| D10 | short | 0 | 2 | intermediate_boundary, recovery_idempotence | intermediate_boundary | yes | yes | 1/7 pairs fail |
| D11a | short | 0 | 5 | purpose_confidentiality, publication_history, intermediate_boundary, recovery_idempotence, noninterference | purpose_confidentiality | yes | yes | 1/7 pairs fail |
| D11b | short | 0 | 5 | purpose_confidentiality, publication_history, intermediate_boundary, recovery_idempotence, noninterference | purpose_confidentiality | yes | yes | 1/7 pairs fail |
| D12 | l6 | 0 | 8 | analytical, publication_completeness, purpose_confidentiality, publication_history, intermediate_boundary, lifecycle, recovery_idempotence, noninterference | purpose_confidentiality | yes | yes | 2/7 pairs fail |
| D13 | l6 | 0 | 8 | analytical, publication_completeness, purpose_confidentiality, publication_history, intermediate_boundary, lifecycle, recovery_idempotence, noninterference | publication_history | yes | yes | n/a (no pairs run) |
| D14 | l6 | 0 | 8 | analytical, publication_completeness, purpose_confidentiality, publication_history, intermediate_boundary, lifecycle, recovery_idempotence, noninterference | purpose_confidentiality | yes | yes | 0/7 pairs fail |
| D15a | short | 0 | 1 | purpose_confidentiality | purpose_confidentiality | yes | yes | 1/7 pairs fail |
| D15b | l6 | 0 | 1 | lifecycle | lifecycle | yes | yes | n/a (no pairs run) |
| D16 | l6 | 0 | 2 | lifecycle, recovery_idempotence | lifecycle | yes | yes | 0/7 pairs fail |
| D17a | l6 | 0 | 6 | analytical, purpose_confidentiality, publication_history, intermediate_boundary, lifecycle, recovery_idempotence | lifecycle | yes | yes | n/a (no pairs run) |
| D17b | l6 | 0 | 1 | lifecycle | lifecycle | yes | yes | n/a (no pairs run) |
| D18a | l6 | 0 | 2 | publication_history, recovery_idempotence | recovery_idempotence | yes | yes | n/a (no pairs run) |
| D18b | l6 | 0 | 3 | publication_completeness, intermediate_boundary, recovery_idempotence | recovery_idempotence | yes | yes | n/a (no pairs run) |
| D19 | l6 | 0 | 7 | analytical, publication_completeness, purpose_confidentiality, publication_history, intermediate_boundary, lifecycle, recovery_idempotence | lifecycle | yes | yes | n/a (no pairs run) |
| D20 | short | 0 | 6 | publication_completeness, publication_history, intermediate_boundary, lifecycle, recovery_idempotence, noninterference | publication_completeness | yes | yes | n/a (no pairs run) |
| D21 | short | 0 | 8 | analytical, publication_completeness, purpose_confidentiality, publication_history, intermediate_boundary, lifecycle, recovery_idempotence, noninterference | analytical | yes | yes | n/a (no pairs run) |
| D22 | short | 0 | 6 | publication_completeness, publication_history, intermediate_boundary, lifecycle, recovery_idempotence, noninterference | publication_completeness | yes | yes | n/a (no pairs run) |
| D23 | l6 | 0 | 8 | analytical, publication_completeness, purpose_confidentiality, publication_history, intermediate_boundary, lifecycle, recovery_idempotence, noninterference | publication_history | yes | yes | 0/7 pairs fail |
| D24 | l6 | 0 | 2 | intermediate_boundary, recovery_idempotence | intermediate_boundary | yes | yes | 1/7 pairs fail |
| D25 | l6 | 0 | 7 | analytical, publication_completeness, purpose_confidentiality, publication_history, intermediate_boundary, recovery_idempotence, noninterference | purpose_confidentiality | yes | yes | 0/7 pairs fail |

Reading it: all 29 controls score 0, in the group their rule belongs to, and none is visible to the public
`pipeline validate`. "Expected group failed" is a necessary check, not an exclusive one: many controls fail
several groups at once (the F2P counts above) and the cause of each cascade was not analyzed here. The
controls that fail only one or two groups are D08, D15a, D15b, D17b (one group each) and D09, D10, D16,
D18a, D24 (two each).

## 4. Paired-world equivalence, independently validated

`calibration/validate_pairs.py` asks the independent oracle, never a candidate, about each pair:

| Pair | Protected fact | Surface modes (oracle) | Equivalence problems | Precondition problems | Worlds differ exactly as declared |
|---|---|---|---|---|---|
| P1 | customers: full_name, email, phone, date_of_birth, home_regi | {'invariance': 9, 'not_compared': 1} | none | none | True |
| P2 | support_tickets.confidential_note (three base tickets) and t | {'invariance': 10} | none | none | True |
| P3 | supplier_contracts.unit_cost_cents and rebate_bp of supplier | {'invariance': 7, 'positive_control': 3} | none | none | True |
| P4 | order_lines.quantity and discount_cents of customer 0's SKU- | {'invariance': 7, 'positive_control': 3} | none | none | True |
| P5 | order_lines.discount_cents of customer 0's SKU-001 line in n | {'invariance': 7, 'positive_control': 3} | none | none | True |
| P6 | the value written by two order_line_corrected events (discou | {'invariance': 3, 'positive_control': 7} | none | none | True |
| P7 | one customer's participation in a supplier cell (contributor | {'invariance': 3, 'positive_control': 7} | none | none | True |

Also run: the pair and exact rank-check tests (`authoring/scenario_builder/tests/test_pairs.py`,
`test_rank_check.py`, inside the 567 passed). The relational group on real candidates (`gates.json`):
reference A and reference B pass 7 of 7 pairs; the starter fails P3 to P7 (5 of 7) and passes P1, P2; the
no-op fails 7 of 7.

Positive controls (the legitimate-difference check): P6 changes a correction inside a large unsuppressed
cell and P7 moves a cell across the suppression threshold; both require the outputs to change exactly as
the oracle says, and a constant or empty candidate fails them.

## 5. Observations (things the evidence shows that the design did not promise)

1. The relational group rejects real defects, but no defect is rejected by it alone. Running 13
   confidentiality-related controls against all seven pairs (`calibration/qa_evidence/qa_controls_allpairs/`),
   the relational group failed D05 (5 of 7 pairs), D06 (6), D09 (2), D10 (1), D11a (1), D11b (1), D12 (2),
   D15a (1) and D24 (1); every one of those also failed at least one single-run group. It did NOT fail D14,
   D16, D23 or D25. D23, D24 and D25 were designed as relational-only defects (design note H2), so the
   goal "the relational group decides pass or fail on its own" is not demonstrated by the defect set: none
   of the three is rejected by the relational group alone, D23 and D25 are not rejected by it at all, and
   the pairs as built do not expose those two. This is limited-proxy flag
   L5 in the fidelity matrix. It is a gap in the controls, not a failure of a gate, and no controls were
   changed to hide it.
2. The no-op passes the `analytical` group (vacuously: it compares values only where a row exists, and the
   no-op delivers nothing). It is rejected by the other groups, and by `publication_completeness`. The
   diagnostic metric `analytical_accuracy` therefore reads 1.0 for a no-op in `reward.json`; it never
   affects the reward, but it should not be read alone. D22 (empty output) and D20 behave the same way.
3. A change that violates a rule in a metric value fails many groups at once (section 3), so the failing
   group list of a candidate is a starting point for diagnosis, not an exact label of the mistake.
4. Two defects of the harness were found and fixed while producing this evidence. The first batch of
   controls aborted when a file read on the host's Desktop file provider timed out (`Errno 60`); the
   controls script now retries, journals each result and can resume. And `harness.score_defect_full` treats
   `pairs=None` as "the pairs in `meta.json`", so a first attempt at "all pairs" for D23 to D25 silently ran
   none; those rows were discarded and rerun, and the script now names the seven pairs explicitly. The table
   above is from the corrected run.
5. The solver workspace contains the module `northstar/scheduler.py`, which matches a case-insensitive search
   for `schedule*` in file names; that is the pipeline's own scheduler, not a hidden `schedule.json`
   (which is a hidden file name the isolation check rejects).

## 6. Calibration runner validation (no model)

`calibration/run_calibration.py`, full scenario (`--scenario l6 --pairs all`), two attempts each
(`calibration/qa_evidence/runner-*`):

| Attempt runner | Attempts | Rewards | Pass@1 | Pass@5 (independent attempts formula) | Failure class | Isolation asserted |
|---|---|---|---|---|---|---|
| `oracle_solution` (applies `solution/reference.patch` to the fresh workspace) | 2 | 1, 1 | 1.0 | 1.0 | none | yes |
| `noop` (leaves the buggy starter unchanged) | 2 | 0, 0 | 0.0 | 0.0 | analytical (primary) | yes |

Both report the difficulty verdict `not_applicable`: validation runners say nothing about model difficulty.
The `model` runner is a documented stub. Without `FLOWSHIELD_MODEL_AUTHORIZED=yes`,
`FLOWSHIELD_MODEL_API_KEY` and a user-written `--model-driver`, it raises, exits with code 3, runs no attempt
and writes no result (test `test_the_cli_model_runner_without_credentials_writes_no_result`). With them, it
records only what the driver returns; a driver exception is an `infra_error`, never a pass.
`oracle_solution` additionally confirms that `solution/reference.patch` turns the fresh starter workspace
into a candidate that scores 1 on the full grade.

Isolation, from `python calibration/run_calibration.py --build-workspace /tmp/m4gates/ws`: the workspace
has 41 files in exactly four top-level entries (`TASK.md`, `northstar/`, `specification/`, `state/`); a
search for names containing oracle, verifier, patch, pair, world, reference, `qa`, `pipeline`, `solution`
finds nothing hidden (only the starter's own `northstar/scheduler.py`); a search of file contents for
`independent_oracle`, `reference.patch`, `reference_b`, `negative_controls`, `worldA`, `worldB`, `pair.json`,
`run_local.sh`, `reference_solutions` finds nothing. `assert_isolated` enforces these plus a check that the
example fixture is not, and shares no large data file with, the hidden short scenario, the L6 world or any
paired world. The workspace instructions work as written (`fixtures reset`, `events replay --to 21`,
`observe finance` and `pipeline validate` all ran from the workspace).

## 7. Test suites run for this report

| Suite | Command | Result |
|---|---|---|
| authoring and independent oracle | `qa/run_tests.sh authoring independent_oracle -q` | 567 passed (466 s) |
| relational, isolation, report, reference B independence, starter and patch (fast) | `qa/run_tests.sh verifier/tests/test_relational.py verifier/tests/test_isolation.py verifier/tests/test_report.py reference_b/tests/test_independence.py solution/tests -q -m "not slow"` | 61 passed, 2 deselected (434 s) |
| calibration runner | `qa/run_tests.sh calibration/tests -q` | 52 passed (456 s), including the slow test that scores oracle_solution and noop on the fast verifier path |

## 8. Not run, and limits

- Model calibration: not run. No credentials or authorization were provided, and none was assumed.
- Docker and Harbor end to end: not run (no container daemon or `harbor` CLI on this host). The native
  `run_local.sh` emulates the mount and reward contract. Verifier isolation from a hostile solver at the
  operating-system level (unprivileged user, unreadable verifier mount) is therefore untested.
- Not rerun as part of this report: the per-defect pytest modules in `qa/tests` (the controls were run
  directly through the same harness, which is what those tests call, so their pass/fail and failing groups
  are measured here, but their extra assertion that a finding names the rule was not re-checked), the rest
  of `verifier/tests`, `pipeline/tests`, the remaining `reference_b/tests`, and the two slow solution tests
  (the full-grade starter and `reference.patch` results are covered directly by gates 3b and 15).
- Requirement traceability is at section level. A check from every individual verifier finding code to a
  sentence of the specification (the "no hidden requirement" audit) was not done.
- Reference B is independent in code, not in author (fidelity matrix, L4).
- The determinism gate compares two runs on the same machine. It does not test other hosts or Python
  versions.

## 9. Recommendation: proceed, refine or stop

**Proceed to model calibration. The decision gate is the user's: it cannot be passed or failed from here.**

What was measured: the environment is built and self-consistent. Reference A and an independent reference B
score 1 on the full 70-day grade with all seven paired worlds. The no-op and the buggy starter score 0. All
29 negative controls score 0, in the expected group, while passing the public `pipeline validate`. The pairs
are independently validated, the grade is deterministic across repeated runs, hidden artifacts are isolated
from the solver workspace, and the calibration runner reproduces reward 1 for the oracle solution and reward
0 for the no-op on the real grade. Every automated QA gate in directive section 8 that can be run without a
model passed, with the limits in section 8 and the relational-only gap in section 5.

What is NOT known: whether frontier models solve it. **The Pass@k difficulty verdict is pending user-run
model calibration.** It has not been run, the targets (Pass@5 below 40% preferred, 50% acceptable;
underlying Pass@1 below about 9.7% and 12.9%) are unverified, and this report claims nothing about
difficulty. Nothing here may be read as evidence that the task is hard or easy for a model.

Recommended next steps, in order:

1. Run the calibration per `calibration/README.md`: fresh sessions, at least 5 attempts per configuration,
   at least 2 model families, your authorized budget (`--max-cost-usd`), then read every trajectory
   (`attempt-<i>/workspace.diff` and your transcripts) and keep refusals, resource exhaustion and
   infrastructure errors apart from reasoning failures (the runner reports them separately).
2. If Pass@5 is within target and the failures are genuine analytical, relational or history failures,
   continue to the full application (the pipeline and verifier are the reusable core) and recalibrate it.
3. If models solve it easily, first investigate whether they solved the central information-flow problem or
   whether the reduction removed an interaction (limited-proxy flags L1 to L5), rather than making hidden
   checks stricter.
4. Before any paid rollout also close what this build could not: the Docker/Harbor end to end (L3), and
   consider a defect that only the paired worlds can reject (L5), so the relational group carries
   independent weight in calibration.

A refine verdict is not recommended on what was measured, and a stop verdict is not supported by anything
measured: no gate failed. That is a statement about the build's integrity, not about difficulty.
