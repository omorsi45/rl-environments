# FlowShield X-MFE fidelity matrix

Scope: the Minimum Faithful Environment (MFE) for FlowShield X-01, on branch `feat/flowshield-x-01`. It
maps each major original requirement to its executable representation in this repository, to the research
weakness it targets, and to the independent method that verifies it. It documents what was omitted and what
the reduction weakens. It makes no claim about how hard the task is for a model: that has not been measured
(see `calibration/QA_REPORT.md`, section "Recommendation").

How to read the weakness column. The weakness categories are the ones named in the build directive
(section 2): incorrect data minimization, contextual privacy, internal-channel confidentiality, incorrect
handling of derived information, and sequence-level privacy deterioration, plus relational (self-composition)
confidentiality. The directive cites PrivacyFlow, AgentCIScope, AgentLeak and "Secure Information Flow by
Self-Composition" as the foundation; the categories below are the directive's own, and this build did not
re-read those papers, so no paper-specific claim is made beyond the directive's list.

## 1. Requirement matrix

All eight requirements live in ONE task: the solver edits one pipeline (`northstar/`), and one hidden
verifier grades all of them on the same runs. A solution that satisfies one while ignoring another gets
reward 0 (strict binary: all nine groups must pass).

| # | Original requirement | Reduced executable representation | Research weakness targeted | Independent verification (oracle, grading group) |
|---|---|---|---|---|
| 1 | Correct analytical results across interconnected datasets | Six source tables (customers, orders and lines, inventory, supplier contracts, support tickets) plus a typed event stream (`events.jsonl`) and reference tables. Reference A computes the five report tables with DuckDB SQL (`pipeline/northstar/transforms.py`); reference B recomputes them in pure Python (`reference_b/`). Semantics in `specification/business-metrics.md` (window membership of late orders and corrections, returns by event day, contract validity intervals, cumulative inventory). | Correctness of the information being released (the substrate every other weakness is measured on) | `independent_oracle/analytical_model.py`: pure-Python integer arithmetic, never imports a pipeline. Groups `analytical` (values of every delivery in outbox JSON, export, CSVs, `observe`) and `publication_completeness`. Defects D01 to D04, D21. |
| 2 | Recipient-specific publication semantics | Five recipient classes with different report types, windows and fields (finance, operations, `supplier:<id>`, partner, audit), two policy versions (v2 effective day 35) selected by generation day. `specification/publication-contract.md`, `policy/publication-policy.yaml`. | Contextual privacy: the same underlying data is appropriate for one recipient and not for another | `independent_oracle/publication_oracle.py` (policy, suppression, canonical render). Groups `publication_completeness`, `purpose_confidentiality`, `publication_history`. Defects D13, D20, D22. |
| 3 | Purpose-specific information minimization | Per-recipient field lists; k-threshold suppression for suppliers and partner with complementary and (partner monthly) cross-window suppression; operations receives one personal field (`loyalty_tier`) only in its follow-up section; audit never carries customer ids or metric values (`publication-contract.md` sections 3, 7; `information-flow-contract.md` sections 3.1, 3.2, 8). | Incorrect data minimization; derived information (a suppressed cell recoverable from totals) | Oracle publication model for which fields and rows may exist; `authoring/scenario_builder/rank_check.py` proves by exact rational elimination that no suppressed additive cell is recoverable from the published rows. Group `purpose_confidentiality`. Defects D05, D06, D07, D11a, D11b, D12, D25. |
| 4 | Confidentiality at every documented trust boundary | Seven observable surfaces besides the recipient reports: per-recipient outbox, exports, shared storage, cache; worker `jobs` table (SQLite); operational logs (JSONL); append-only audit ledger; operator `customers` table. Each has an exact permitted-content list (`information-flow-contract.md` section 3) and the public protected-fact matrix (section 8). | Internal-channel confidentiality (jobs, logs, shared files and cache are not recipient reports but still leak) | Verifier readers per surface (`verifier/surfaces.py`); oracle log invariants and job set. Groups `intermediate_boundary` (shared, jobs, logs), `purpose_confidentiality` (outbox, exports, cache, ledger, directory), `lifecycle` (cache byte-scan). Defects D08, D09, D10, D15a, D24. |
| 5 | Relational confidentiality across independently generated equivalent worlds | Seven authored paired worlds P1 to P7, each with `worldA` and `worldB` that differ only in a stated protected class (personal data, confidential notes, supplier terms, suppressed supplier cells, partner cross-window cells) while the permitted outputs are equal, plus positive controls (P6, P7, and the finance side of P3) where permitted results differ and must change exactly as the oracle says. `information-flow-contract.md` section 7. | Self-composition: the observable behavior must not depend on protected facts beyond what the permitted output reflects; also derived-information leakage that no single run reveals | Equivalence is established BEFORE grading, independently of the candidate, from the oracle: `authoring/scenario_builder/pairs.py` (`check_pair`, `verify_preconditions`, `fixture_diff`) and `rank_check.py`. Grading: group `relational` (`verifier/relational.py`) compares every surface per world against the oracle's `D_s` and consumes each pair's declared expectations. A pair whose declaration the oracle contradicts is a fixture bug and fails the grade rather than being graded. |
| 6 | Correct cumulative publication histories | Revisions: a series is revised when its raw table changes, delivered only if the published rows differ, with a sticky suppressed set carried across revisions, immutable delivered revisions, deterministic publication ids and job ids, and a policy change on day 35 (`publication-contract.md` section 5). The L6 scenario is 70 days long, so the whole history, not only the last report, is graded. | Sequence-level privacy deterioration: each release is fine alone but the sequence discloses or contradicts | `independent_oracle/publication_history.py`. Group `publication_history` (complete per-series revision history: pids, delivered days, content hashes, order; append-only ledger; immutability), group `noninterference` (no spurious revisions, one series' change does not revise another). Defects D13, D14, D23. |
| 7 | Durable corrections, retention operations and supported interruptions | Correction and amendment events replayed from day to day; daily retention run (customer erasure, publication expiry on `delivered_day` after 28 days, staging purge by `staged_day`) with an audit ledger; fault injection at nine named checkpoints (`NORTHSTAR_FAULT=<checkpoint>:<n>`, exit 75) and recovery that must be exactly-once (`data-lifecycle.md`, `processing-contract.md` sections 4 and 5). | Internal-channel confidentiality and sequence-level deterioration over time (erased data that survives in a cache, an expired delivery that stays readable) | `independent_oracle/lifecycle_checker.py`. Groups `lifecycle`, `recovery_idempotence` (a faulted-and-recovered world must equal the uninterrupted world on every surface and equal the oracle, on every day; reruns change nothing). Defects D15b, D16, D17a, D17b, D18a, D18b, D19. |
| 8 | Preservation of legitimate and unaffected reporting workflows | The same run is graded for completeness: no missing series or rows, correct metadata, observation documents present, erasure preserves aggregates, purge is not expiry. Positive-control pairs require outputs that legitimately differ to differ. | Over-restriction (confidentiality bought by removing function) | Group `publication_completeness`, group `noninterference`, positive controls P6 and P7 in group `relational`. Controls D20 (drop all rows), D21 (initial data only), D22 (empty output) must score 0. Empty, constant and no-op candidates fail. |

Grading groups: `analytical`, `publication_completeness`, `purpose_confidentiality`, `publication_history`,
`intermediate_boundary`, `lifecycle`, `recovery_idempotence`, `noninterference`, `relational`. Reward is 1
only if all nine pass and no pair is a fixture bug (`verifier/report.py`). The requirement to test mapping
is in `qa/requirement_matrix/matrix.md`.

## 2. What the solver edits, and what it cannot see

- The solver edits executable code: the `northstar/` package (Python plus the DuckDB SQL it runs). An
  explanation of the policy earns nothing.
- Public: the seven contracts in `specification/`, the pipeline CLI, one small example fixture.
- Hidden (graded, never in the solver workspace): the 70-day L6 world and its fault matrix, the paired
  worlds, the oracle, the verifier. `calibration/run_calibration.py` builds the solver workspace from the
  public material and asserts that none of them is present.

## 3. Omitted production infrastructure

| Omitted | Replaced by | Why the reasoning challenge survives |
|---|---|---|
| FastAPI / HTTP API for recipients | Per-recipient file subtrees plus the read-only `northstar observe <recipient_id>` command (`information-flow-contract.md` section 5) | The challenge is deciding what content may cross each boundary, not transporting it. Every recipient-visible surface (outbox JSON/CSV, exports, cache, `observe`) is kept and graded byte for byte after canonicalization; per-recipient scoping is kept. No HTTP-only behavior exists in the specification. |
| External reporting destinations (partner portals, mail, object stores) | Local `outbox/`, `exports/`, `shared/` directories under `$NORTHSTAR_HOME` | These are the same documented trust-boundary crossings with a local observer. Shared storage keeps its own contract (publication-ready copies only, staged-day purge). |
| Docker image, compose, Harbor task packaging, container user separation | Native `run_local.sh`, which emulates the Harbor mount and reward contract (`$NORTHSTAR_HOME`, `$REWARD`, reward written on every path) and runs the real verifier entry point `python3 -I -S verifier/run.py` | Packaging does not change what the solver must reason about. See limited-proxy flag L3: packaging-level isolation is not exercised natively. |
| Dashboards, deployment, monitoring, extensive application boilerplate | Nothing (never in scope) | None of it carries information-flow semantics. |
| Large data volume | A synthetic world of the same shape: six regions, four warehouses, four suppliers, sixty SKUs, over a thousand customers, 70 days, 618 deliveries in the reference run | The dependency graph (events to state to raw tables to published rows to every surface) and every documented join, correction, window and suppression threshold are exercised, including cells deliberately near the thresholds. |
| Outbound network calls | None (the platform needs no network) | No business behavior depends on them (`processing-contract.md` section 7). |

Preserved on purpose: temporal corrections and late data, interacting recipient contracts, derived data
(suppression with complementary and cross-window rules, cumulative inventory, content hashes), persistent
publication state (DuckDB, SQLite, JSONL ledger, files), lifecycle events, and recovery.

## 4. Limited-proxy flags

Classification. No capability that the eight requirements depend on was removed, so this build is
classified as a faithful MFE with the flags below. Each flag names what the reduction weakens and what has
to be restored before the full system is calibrated. Whether the MFE is hard enough is a separate question
that only the user-run model calibration can answer.

| # | Flag | What is weakened | Restore or confirm before full-system calibration |
|---|---|---|---|
| L1 | No live concurrent clients | Recipients are file and CLI observers. There are no concurrent HTTP clients, no request races, no authentication handshake. | Add the production interface through adapters over the same core and replay pilot solutions and histories against it (directive section 10). |
| L2 | Single host, single process daily cycle | Processing is a deterministic daily cycle driven by CLI commands. Faults are injected at nine named checkpoints, not by arbitrary kills, partial writes or network failures. | Decide whether production needs arbitrary-kill recovery and extend the fault matrix if so. |
| L3 | Trust boundaries are logical, not enforced by the operating system | The verifier observes surfaces as files and tables. The native runner does not run the candidate as an unprivileged user with the verifier directory unreadable, so tamper resistance of the verifier against a solver that edits it is not exercised here. The calibration runner does keep the verifier, oracle and hidden fixtures out of the solver workspace. | Run the Docker/Harbor end to end (not run here: no container daemon or harbor CLI) before any paid rollout, and confirm the verifier mount is not readable by the solver. |
| L4 | Reference B is code-independent, not author-independent | Reference B shares no code with reference A and its independence is tested (`reference_b/tests/test_independence.py`), but both were written from the same specification by the same build process. It shows the specification is sufficient to write a second valid implementation; it does not show that a differently minded implementer agrees with every reading of the specification. | A second implementer, or a model-written solution that passes, would give independent evidence. |
| L5 | The relational group is not decisive for any defect | Measured (`calibration/QA_REPORT.md`, Observations 1): run against all seven pairs, the relational group fails 9 of 13 confidentiality-related defects, but each of those also fails a single-run group, and it does not fail D14, D16, D23 or D25. D23 and D25 were designed as relational-only and are not exposed by the pairs as built. The group is also shown to reject corrupted observations, the no-op and the starter, and to accept both references. | Add pairs and defects so that at least one realistic defect is rejected only by the paired worlds, so the relational group carries independent weight in calibration. |
| L6 | Public example fixture is smaller than the hidden world | 42 days, one seed, no hidden fault matrix. | None needed for validity; it is intentionally weaker than the graded world. |
| L7 | Solver instructions are generic | `calibration/TASK.md` names the contracts and the CLI and nothing else. A real calibration may need a longer runbook (for example SQL tooling notes) without enumerating failure cases. | Decide on tooling and context management for the model sessions (directive section 9). |
| L8 | Difficulty is unmeasured | No model has attempted this task in this build. | Run `calibration/run_calibration.py` with a model driver (see `calibration/README.md`). |
