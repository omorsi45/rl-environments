# FlowShield X-MFE

A Minimum Faithful Environment for the FlowShield X research task: can a frontier agent repair one
information-processing pipeline so it is simultaneously analytically correct, purpose-minimizing,
confidential at every trust boundary, relationally confidential across equivalent worlds, correct across
cumulative publication histories, and durable under corrections, retention, and interrupted processing?

The environment runs entirely locally and deterministically. No network, no web service, no Docker is
required to grade a candidate.

## Layout

| Path | What it is |
|---|---|
| `specification/` | The public contracts the solver is given: data catalog, business metrics, publication, information-flow, data-lifecycle, processing, and the versioned policy YAML. |
| `independent_oracle/` | The trusted, stdlib-only reference computation (analytical + publication + relational D_s + lifecycle). Never imports any pipeline. The grading authority. |
| `authoring/` | Deterministic synthetic-data generator, the L6 flagship scenario + schedule + fault matrix, the paired worlds P1-P7 (with an exact rank check), and L1-L5 diagnostics. |
| `pipeline/` | Reference A: the correct minimum faithful pipeline (`northstar` CLI, DuckDB analytics, SQLite ops, local file surfaces). |
| `reference_b/` | Reference B: a genuinely independent pure-Python implementation (`northstar_b`), no DuckDB, no shared code. Acceptance-breadth gate. |
| `starter/` | The buggy pipeline the solver receives (13 coupled, documented single-rule bugs spanning all 9 grading groups). |
| `solution/` | `reference.patch` (starter -> reference A) and `solve.sh`, the oracle solution. |
| `verifier/` | The trusted stdlib grader: driver, surface readers, 9 grading groups, relational checker, strict-binary reward + research metrics + CTRF. Runs as `python3 -I -S verifier/run.py`. |
| `qa/` | The 29 negative-control defects + harness, and the requirement-to-test traceability matrix. |
| `calibration/` | Fidelity-backed QA report, the reproducible calibration runner, and the proceed/refine/stop recommendation. |
| `MFE_FIDELITY_MATRIX.md` | Maps every original requirement to its reduced representation, research weakness, and verification method; documents what production infrastructure was omitted and why. |
| `run_local.sh` | Native end-to-end grade: builds a workspace, runs the verifier, prints the reward. |

## Quick start

```sh
# Score the correct reference implementation (expects reward=1):
./run_local.sh

# Score the no-op stub (expects reward=0):
./run_local.sh --noop

# Score reference B (expects reward=1):
./run_local.sh --candidate-cmd "PYTHONPATH=reference_b .venv/bin/python -m northstar_b"
```

## Grading model

Strict binary reward: 1 only if all 9 mandatory groups pass (analytical, publication completeness,
purpose confidentiality, relational, publication history, intermediate boundary, lifecycle, recovery and
idempotence, noninterference). `reward.json` additionally records diagnostic research metrics
(analytical accuracy, confidentiality / relational violation rates, historical and lifecycle correctness,
collateral damage) for analysis.

## Difficulty calibration

The environment is built, self-consistent, and passes every automated QA gate. The genuine-difficulty
verdict (Pass@k) requires running the calibration runner against frontier models, which needs the
operator's API access and has not been performed here. See `calibration/README.md` and
`calibration/QA_REPORT.md`. No difficulty is claimed before it is measured.
