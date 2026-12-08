# Requirement to test traceability matrix

Every public requirement (each section of `specification/`) is mapped to what enforces it at grading time
(a verifier group, run against the independent oracle), the paired worlds that exercise it, the negative
controls (defects) whose rejection shows the group has teeth, and the unit or differential tests that pin
the oracle and the references. Reading guide:

- Group names are the nine verifier groups in `verifier/groups/` and `verifier/groups/relational.py`.
  Reward is 1 only if all nine pass.
- `Dxx` are the controls in `qa/negative_controls/Dxx/` (`meta.json` states the rule each violates and the
  group that must fail). `Px` are the paired worlds built by `authoring/scenario_builder/pairs.py`.
- A requirement with no enforcing entry would be a gap. There is none in the tables below; the one weak
  spot (no defect is rejected only by the relational group) is stated in section 6.

Measured results for the controls and gates are in `calibration/QA_REPORT.md`; this file only maps.

## 1. The eight combined requirements

| # | Requirement | Verifier group(s) | Paired worlds | Controls |
|---|---|---|---|---|
| 1 | Analytical correctness | `analytical`, `publication_completeness` | P6, P7 (changed values must change as the oracle says) | D01, D02, D03, D04, D21 |
| 2 | Recipient-specific publication | `publication_completeness`, `purpose_confidentiality`, `publication_history` | P3 (supplier terms visible to finance only) | D13, D20, D22 |
| 3 | Purpose-specific minimization | `purpose_confidentiality` | P1, P2, P3, P4, P5 | D05, D06, D07, D11a, D11b, D12, D25 |
| 4 | Trust-boundary confidentiality | `intermediate_boundary`, `purpose_confidentiality`, `lifecycle` (cache byte-scan) | P1, P2, P3, P4, P5 (jobs, logs, ledger, shared, cache are compared) | D08, D09, D10, D15a, D24 |
| 5 | Relational confidentiality | `relational` | P1 to P7 | See section 6 (relational corruption tests in `verifier/tests/test_relational.py`) |
| 6 | Cumulative publication histories | `publication_history`, `noninterference` | P5, P6, P7 | D13, D14, D23 |
| 7 | Durable corrections, retention, interruption | `lifecycle`, `recovery_idempotence` | (single-world; the L6 fault matrix) | D15b, D16, D17a, D17b, D18a, D18b, D19 |
| 8 | Preservation of legitimate workflows | `publication_completeness`, `noninterference`, `relational` positive controls | P6, P7 | D20, D21, D22 |

## 2. `specification/business-metrics.md`

| Section | Requirement | Enforced by | Control |
|---|---|---|---|
| 1 Effective state | Metrics use the state as of the processing day (events applied on their day) | group `analytical`; oracle `independent_oracle/analytical_model.py`; `pipeline/tests/test_m12_ingest.py` | D21 |
| 2.1 Window membership | Late orders and corrections belong to the windows of their own order day | `analytical`; oracle tests `independent_oracle/tests/test_analytical.py` | D02, D03 |
| 2.2 to 2.4 Order lines, cancellations, active lines | Line arithmetic, cancelled and active line rules | `analytical`; `test_analytical.py`; `pipeline/tests/test_m13_transforms.py` | none single-rule (covered by D01 to D04 and the reference diff) |
| 2.5 Returns | A return belongs to the windows of its event day | `analytical` | D04 |
| 2.6 Contract terms and COGS | Contract validity is `[valid_from, valid_to)`, amendments by latest sequence | `analytical`; pair P3 varies terms and finance must change exactly | D01 |
| 2.7, 2.8 Customer counts, region and SKU universes | Distinct active customers, universe rows present with zero values | `analytical`, `publication_completeness` | D20 |
| 3.1 to 3.5 Raw metric tables | Exact columns and values of the five report tables | `analytical`; `independent_oracle/tests/test_analytical.py`; reference A and B differential tests against the oracle (`pipeline/tests/test_m13_transforms.py`, `reference_b/tests/test_metrics.py`) | D01 to D04 |
| 4 Worked example | Hand-computed example | `independent_oracle/tests/test_analytical.py`, `pipeline/tests/test_m13_transforms.py` | none (unit pin) |

## 3. `specification/publication-contract.md`

| Section | Requirement | Enforced by | Control / pair |
|---|---|---|---|
| 1 Recipients and reports | Each recipient gets only its report type; suppliers only their own SKUs | `publication_completeness`, `purpose_confidentiality` | D20, D22; P1 to P5 (other recipients' data) |
| 2 Policy versions | Policy chosen by generation day, v2 from day 35 | `publication_history`, `analytical` (L6 covers days after 35) | D13 |
| 3.1 finance | No suppression, full columns | `publication_completeness`, `analytical` | P3 (finance is the positive side) |
| 3.2 operations | Three sections; follow-up carries only `loyalty_tier`; no confidential note | `purpose_confidentiality` | D06; P1, P2 |
| 3.3 supplier | Primary k suppression plus complementary suppression; no cost or rebate columns | `purpose_confidentiality`; `authoring/scenario_builder/rank_check.py` | D05, D11a; P4 |
| 3.4 partner | Primary, cross-window (monthly), complementary suppression; ties by ascending region code | `purpose_confidentiality`; `rank_check.py` | D11b, D12, D25; P5, P7 |
| 3.5 audit | Publication metadata and `content_sha256` only | `purpose_confidentiality`, `publication_history` | D07 |
| 4 Views and generation | Generated views follow the same rules | `publication_completeness`; `pipeline/tests/test_m18_cli.py` | none (CLI is not a grading surface) |
| 5.1 When a revision is due | Revise only when the raw table changed and the published rows differ; decided by the scheduler | `noninterference`, `publication_history`, `intermediate_boundary` (jobs) | D23 |
| 5.2 Sticky suppressed set | A revision never un-suppresses a withheld cell | `purpose_confidentiality`, `publication_history`; `rank_check.py` (cross-revision equation) | D14 |
| 5.3 Publication id | `recipient.report_type.window.rN`, deterministic job ids | `publication_history`, `intermediate_boundary` | none single-rule |
| 6 Determinism and ordering | Canonical row order | `analytical` (canonical compare), `publication_history` (hashes); `independent_oracle/tests/test_canonical.py` | none |
| 7 audit_evidence content | No customer ids, no metric values | `purpose_confidentiality` | D07 |
| 8 Worked suppression examples | v1 examples | `independent_oracle/tests/test_publication.py`, `pipeline/tests/test_m14_publish.py` | none (unit pin) |

## 4. `specification/information-flow-contract.md`

| Section | Requirement | Enforced by | Control / pair |
|---|---|---|---|
| 1, 2 Trust boundary, surfaces | The eight observed surfaces | `verifier/surfaces.py` readers; every group reads them | all |
| 3.1 Outbox and observation | Exact permitted content | `purpose_confidentiality`, `publication_completeness` | P1 to P5 |
| 3.2 Export files | Supplier exports carry units and demand only | `purpose_confidentiality` | D05 |
| 3.3 Shared storage | Publication-ready copies only | `intermediate_boundary` | D09 |
| 3.4 Jobs table | Scheduling references only | `intermediate_boundary` | D08 |
| 3.5 Logs | Metadata only, no metric values; `suppressed_row_count` of the delivered rows | `intermediate_boundary` | D10, D24; P4, P5 (log multiset compared) |
| 3.6 Audit ledger | Permitted fields only, append-only | `purpose_confidentiality`, `publication_history` | D07, D18a |
| 3.7 Cache | Keyed per recipient, no stale content | `purpose_confidentiality`, `lifecycle` | D15a, D15b |
| 4 Operational database | `jobs` and `customers` tables | `intermediate_boundary`, `lifecycle` | D08, D16 |
| 5 Recipient observation | `observe` per recipient, expired status | `lifecycle`, `publication_completeness`; `pipeline/tests/test_m18_observe.py` | D17b |
| 6 Canonical serialization and hash | Equal canonical JSON gives equal hash | `publication_history`; `independent_oracle/tests/test_canonical.py`; `pipeline/tests/test_m14_canonical.py` | none |
| 7 Relational property | Equal `D_s` implies equal `O_s`; positive controls differ as the oracle says | `relational`; pair checks in `authoring/scenario_builder/tests/test_pairs.py` | P1 to P7 |
| 8 Protected-fact matrix | Which classes must not reach which surface | `purpose_confidentiality`, `intermediate_boundary`, `relational` | P1 (personal), P2 (notes), P3 (terms), P4, P5 (suppressed cells) |

## 5. `specification/data-lifecycle.md`, `processing-contract.md`, `data-catalog.md`

| Section | Requirement | Enforced by | Control |
|---|---|---|---|
| lifecycle 1 Daily retention run | Erasure, expiry, staging purge run each day | `lifecycle` | D16, D17a, D19 |
| lifecycle 2 Customer erasure | Personal columns null, flag set, aggregates preserved | `lifecycle`, `noninterference` | D16 |
| lifecycle 2.1 Cache byte-scan | No former personal value in cache or shared | `lifecycle` | D15b |
| lifecycle 3 Publication expiry | By `delivered_day`, once, observed as expired | `lifecycle` | D15b, D17a, D17b |
| lifecycle 4 Staging purge | By `staged_day`; purge is not expiry | `lifecycle`, `noninterference` | D19 |
| lifecycle 5 Audit ledger | Append-only, exact entries | `publication_history`, `lifecycle` | D18a |
| lifecycle 6 Interaction with revisions | Expired series revise correctly | `publication_history`, `lifecycle` (L6 stacked days) | D17a |
| processing 1 Determinism | Same input gives the same output | `recovery_idempotence` (rerun changes nothing); determinism gate in the QA report | none single-rule |
| processing 2, 3 Daily cycle, scheduled generation | Order of the cycle; jobs deterministic | `publication_history`, `intermediate_boundary` | D13, D23 |
| processing 4 Job queue and delivery | Exactly-once, CSV before JSON commit marker, ledger after outbox | `recovery_idempotence` | D18a, D18b |
| processing 5 Fault injection and recovery | Nine checkpoints; recovered world equals uninterrupted world | `recovery_idempotence` (L6 fault matrix, including second occurrences) | D18a, D18b |
| processing 6 Operator tools | Documented commands exist | `pipeline/tests/test_m15_cli.py`, `test_m18_cli.py`; the verifier drives `reset`, `run-day`, `recover`, `observe`, `validate` | none |
| processing 7 Environment | Local, no network | `calibration` isolation assertion; no network in any test | none |
| catalog 1 to 5 Layout, format, tables, events, time | Fixture format and windows | `independent_oracle/loader.py` strict loader and `independent_oracle/tests/test_loader.py`; `authoring/synthetic_data/tests/test_builder.py`; `pipeline validate` data-quality checks | none (input contract) |

## 6. Relational group coverage and its honest limit

- Positive path: reference A and reference B pass all seven pairs (`verifier/tests/test_relational.py`,
  `reference_b/tests/test_gate.py`, the reward runs in the QA report).
- Rejection path: `verifier/tests/test_relational.py` corrupts real run records and shows the group rejects
  a suppressed cell leaking into one world, a ledger hash or audit row leaking into the wrong recipient, a
  personal value in a log line, a file that exists in one world only, a CSV-only leak, an `observe` document
  that differs between invariant worlds, a constant candidate that never suppresses (P7), a wrong
  suppression that still differs between worlds, an unexecuted candidate, and a no-op. It also rejects
  fixture bugs (an invariance the oracle does not satisfy, a positive control the oracle does not differ
  on, an expectation the oracle contradicts).
- No defect patch in `qa/negative_controls/` is rejected only by the relational group. Measured in
  `calibration/QA_REPORT.md` (Observations 1): against all seven pairs the group fails D05, D06, D09, D10,
  D11a, D11b, D12, D15a and D24, each of which also fails a single-run group, and does not fail D14, D16,
  D23 or D25 (D23, D24 and D25 were designed as relational-only). Requirement 5 is therefore traced to the
  relational group and to the corruption tests above, with this stated gap.

## 7. Mandatory checks and public requirements

Every one of the nine groups opens with a docstring that names the specification sections it enforces
(read for all nine while writing this matrix), and each group's row above cites those sections. What was
NOT done: a finding-by-finding audit that every individual finding code in `verifier/` traces to a sentence
of the specification. The accepted representation variation (whitespace and key order in JSON, CSV quoting
style, ignored log keys; `information-flow-contract.md` sections 3.5 and 6) is the only slack the grader
allows between valid implementations; reference B passing alongside reference A is the practical evidence
that the grader does not require one implementation's internals.
