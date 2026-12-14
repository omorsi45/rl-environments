# RL environments

Personal projects: three reinforcement-learning task environments that test coding agents on long, verifiable engineering problems. Each one pairs a task with an independent oracle, reference solutions, and a fail-closed verifier, so a reward of 1 means the result was checked rather than assumed.

Each folder started as its own repository; its full commit history is kept here.

| Folder | Environment | Stack |
|---|---|---|
| [`authoritygraph-x/`](authoritygraph-x/) | **AuthorityGraph X.** Investigate an identity control-plane incident, write a graded structured incident report, and repair the reconciliation controller that keeps twelve regional application replicas consistent with the central identity records. Runs on Meridian, a deterministic tick-driven simulator, with an independent policy oracle and history checker. | Python 3.12, standard library |
| [`flowshield-x/`](flowshield-x/) | **FlowShield X.** Repair an analytics pipeline so it is analytically correct and information-flow secure at the same time: purpose minimization, confidentiality at every trust boundary, relational confidentiality across paired worlds, correct publication histories, and durable lifecycle and recovery. | Python, DuckDB, SQLite |
| [`aegisledger-x/`](aegisledger-x/) | **AegisLedger X.** Implement and formally prove a crash-safe storage engine in Lean 4 against fixed machine-checked obligations covering record completeness, transaction atomicity, durability, snapshots, archival maintenance, and recovery. | Lean 4, Python |

## Status

Development is paused on all three. None has been calibrated against real agents, so no pass rates are claimed.

- **AuthorityGraph X:** simulator runtime, isolation, independent oracle and history checker, scenario generator, two reference controllers, the shipped controller with its incident defects, the incident generator and ground truth, the investigation tools, and the report grader are built and tested. Verifier orchestration, QA controls, packaging, and the calibration runner are not built.
- **FlowShield X:** specification, independent oracle, two reference pipelines, the buggy starter, the nine-group verifier, 29 negative controls, the fidelity matrix, and a calibration runner are built and pass their QA gates. Container isolation and per-day relational checks are not finished.
- **AegisLedger X:** trusted specification, two verified reference engines, the formal grader, the independent behavioral verifier, the starter, and the solver docs and tools are built. Task packaging, QA reports, and the calibration runner are not built.

See each folder's README for layout and commands.
