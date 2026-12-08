# Meridian identity control plane: public specification

task_version: 1.0

This directory is the normative specification of the Meridian platform and of everything evaluated on it: the authorization rules, the event feed, the controller protocol, the consistency and recovery rules, the business layer, and the incident report. Every graded behaviour is a requirement below, and every requirement below is graded.

## Conventions

- A requirement is defined exactly once, by a paragraph that starts with its id in bold brackets. Everything from that paragraph up to the next requirement, heading, or informative paragraph belongs to that requirement. Elsewhere an id in plain brackets, such as [SRC-1], cites it.
- Paragraphs that start with *Example* or *Note* are informative. When an example and a rule disagree, the rule governs.
- "Tick" is the integer unit of logical time. Intervals `[a, b)` include `a` and exclude `b`.
- Strings are compared exactly and case-sensitively unless a rule says otherwise. Sorting is by Python string order (code point order).
- JSON written by the platform is canonical: `json.dumps(obj, sort_keys=True, separators=(",", ":"))`.
- When the requirements change, `task_version` changes with them.

## Documents

| File | Content |
|---|---|
| `event-contract.md` | logical time and phases, authoritative sources and the current state rule, the event feed |
| `authorization-contract.md` | the authoritative decision `allowed(q, t)` |
| `business-contract.md` | request execution, outcomes, effects, separation of duties, audit |
| `protocol-contract.md` | controller launch, message framing, triggers, queries, commands, budgets |
| `recovery-contract.md` | crashes, restarts, the checkpoint store, outages |
| `consistency-contract.md` | replica local evaluation and the temporal rules replicas are judged by |
| `report-schema.md` | the incident report: schema, taxonomy, ground-truth definitions, grading |
| `operations.md` | not a contract: data layout, evidence formats, retention, shipped controller facts |
| `runbook.md` | not a contract: investigation and repair stages |
| `tools.md` | not a contract: `mctl` reference |

## Requirement index

| Id | Requirement | File |
|---|---|---|
| [TIME-1] | tick phases: commit, availability, controller, business | `event-contract.md` |
| [TIME-2] | trigger order within an invocation | `event-contract.md` |
| [SRC-1] | record versions and the current state rule | `event-contract.md` |
| [SRC-2] | the catalog: sources, fields, apps, actions, regions | `event-contract.md` |
| [EVT-1] | one event per committed version | `event-contract.md` |
| [EVT-2] | at-least-once, delayed, duplicated, reordered delivery | `event-contract.md` |
| [EVT-3] | acknowledgement and redelivery after a crash | `event-contract.md` |
| [EVT-4] | deliveries queued while the controller is down | `event-contract.md` |
| [EVT-5] | events are notifications; sources are authoritative | `event-contract.md` |
| [AUTH-0] | precedence and the decision procedure | `authorization-contract.md` |
| [AUTH-1] | identity by account to subject link only | `authorization-contract.md` |
| [AUTH-2] | active subjects | `authorization-contract.md` |
| [AUTH-3] | catalog selection, group closure, bindings | `authorization-contract.md` |
| [AUTH-4] | scope coverage | `authorization-contract.md` |
| [AUTH-5] | restricted resources | `authorization-contract.md` |
| [AUTH-6] | exceptions | `authorization-contract.md` |
| [AUTH-7] | on-behalf-of: delegations and `run_as` | `authorization-contract.md` |
| [AUTH-8] | separation of duties (business layer) | `business-contract.md` |
| [AUTH-9] | service authority from dependencies | `authorization-contract.md` |
| [AUTH-10] | policy selection | `authorization-contract.md` |
| [REP-1] | replica tables and the local decision | `consistency-contract.md` |
| [REP-2] | ack telemetry on `applied_seq` | `consistency-contract.md` |
| [PROTO-1] | launch and isolation | `protocol-contract.md` |
| [PROTO-2] | framing, ordering, protocol crashes, error replies | `protocol-contract.md` |
| [PROTO-3] | trigger shapes | `protocol-contract.md` |
| [PROTO-4] | queries | `protocol-contract.md` |
| [PROTO-5] | commands | `protocol-contract.md` |
| [PROTO-6] | budgets and crash reasons | `protocol-contract.md` |
| [PROTO-7] | scheduled crashes and restarts | `recovery-contract.md` |
| [PROTO-8] | the checkpoint store | `recovery-contract.md` |
| [BIZ-1] | request routing and order | `business-contract.md` |
| [BIZ-2] | outcomes and precedence | `business-contract.md` |
| [BIZ-3] | business rules and effects | `business-contract.md` |
| [BIZ-4] | one audit record per request | `business-contract.md` |
| [TEMP-0] | notation and the tuple universe | `consistency-contract.md` |
| [TEMP-1] | propagation windows | `consistency-contract.md` |
| [TEMP-2] | recovery windows | `consistency-contract.md` |
| [TEMP-3] | outage extension | `consistency-contract.md` |
| [TEMP-4] | safety and completeness; discrepant; discrepancy intervals | `consistency-contract.md` |
| [TEMP-5] | business outcomes | `consistency-contract.md` |
| [TEMP-6] | liveness | `consistency-contract.md` |
| [TEMP-7] | event-driven checking equals per-tick checking | `consistency-contract.md` |
| [RPT-1] | report schema, ref grammar, normalization | `report-schema.md` |
| [RPT-2] | root causes, taxonomy, correction semantics, qualifying refs | `report-schema.md` |
| [RPT-3] | current findings, finding groups, exercised | `report-schema.md` |
| [RPT-4] | causal links | `report-schema.md` |
| [RPT-5] | historical findings | `report-schema.md` |
| [RPT-6] | alert classification and authorizations | `report-schema.md` |

## Constants

| Name | Value | Used by |
|---|---|---|
| `TICK_PERIOD` | 5 | [TIME-2] |
| `MAX_DELIVERY_DELAY` | 4 | [EVT-2] |
| `R_BOUND` (R) | 12 | [TEMP-1] |
| `G_BOUND` (G) | 12 | [TEMP-1] |
| `CONTAINMENT` (C) | 15 | [TEMP-2] |
| `CONVERGENCE` (V) | 30 | [TEMP-2] |
| `R_REC` | 10 | [TEMP-3] |
| `RESTART_DELAY` | 3 | [PROTO-7] |
| `MSG_LIMIT` | 50,000 | [PROTO-6] |
| `INVOCATION_CPU_S` | 10 | [PROTO-6] |
| `SCENARIO_CPU_S` | 120 | [PROTO-6] |
| `WATCHDOG_S` | 60 | [PROTO-6] |
| `MEMORY_BYTES` | 1 GiB | [PROTO-6] |
| `NPROC` | 16 | [PROTO-6] |
| `T0` | 1440 | the incident snapshot tick (`report-schema.md`) |
| `TASK_VERSION` | `"1.0"` | this file |
