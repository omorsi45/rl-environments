# Processing contract

Version 1. Defines the deterministic processing schedule, the job queue, delivery semantics, fault injection, and recovery. These are the operational-reliability and recovery rules the lifecycle and regression graders enforce.

## 1. Determinism

- The platform's business behavior is a pure function of: the fixture (sources + events), the sequence of processing days executed, and the operations requested on each day. No business decision reads the wall clock, the network, a random source, or process timing.
- Given the same fixture and the same day-by-day command schedule, every observation surface (information-flow-contract.md section 2) is byte-for-byte reproducible, except the explicitly ignored log keys (information-flow-contract.md section 3.5).

## 2. The daily cycle

A processing day D is advanced by `scheduler run-day <D>` (operations tool, section 6). Within one day, in this order:

1. **Apply events** with `event.day == D`, in `seq` order, to the trusted core.
2. **Scheduled generation**: for each series due on day D (section 3), enqueue a generation job.
3. **Process the job queue** to completion (section 4): each job renders, stages, exports, delivers, and appends the ledger entry for one publication.
4. **Retention run** (data-lifecycle.md section 1).

Steps 2 and 3 produce deliveries; step 4 runs after all deliveries of the day. Manual `reports generate` (publication-contract.md section 4) may be run at any time and produces a local view without enqueuing a delivery; it does not alter the schedule.

## 3. Scheduled generation

- A weekly series for window `w` is first generated on day `7w + 7` (the day after the week closes) and a monthly series for month `m` on day `28m + 28`.
- On every subsequent day, each already-delivered series is re-evaluated for a revision (publication-contract.md section 5). A revision job is enqueued only when the raw table differs from the last delivery.
- Enqueue order within a day is deterministic: first by report cadence (weekly before monthly before audit), then by ascending window index, then by recipient id in lexicographic order (`audit` < `finance` < `operations` < `partner` < `supplier:...`). This fixes the order of `delivered_day` ties and of ledger appends.

## 4. Job queue and delivery

The queue is persisted in the `jobs` table (information-flow-contract.md section 3.4). A job moves through `pending -> running -> complete`. A job carries only scheduling references, never content.

Delivery of one publication, performed by the worker, in this exact order:

1. **render**: compute the published report from the trusted core at the job's `generation_day`; checkpoint `publication.rendered`.
2. **stage**: write the shared staging artifact and its `shared/index.jsonl` entry; checkpoint `publication.staged`.
3. **export**: write `<pid>.csv` then `<pid>.json` into the recipient's export directory; checkpoint `publication.export_written`.
4. **deliver**: place the report in the recipient outbox and make it visible to the API and cache; the JSON file is the commit marker and must be written last, after the CSV; checkpoint `publication.delivered`.
5. **ledger**: append the publication entry (data-lifecycle.md section 5); checkpoint `publication.ledger_appended`.
6. **complete**: mark the job `complete` with `completed_day = D`; checkpoint `job.before_complete` fires immediately before this mark.

Exactly-once observable delivery: for one `pid` there is at most one set of outbox/export/API/cache artifacts and exactly one publication ledger entry, regardless of retries or interruptions. Re-running a day that is already complete is a no-op (idempotent).

Ordering guarantees that survive interruption:

- The outbox JSON for a `pid` exists only if its CSV exists (CSV before JSON).
- A publication ledger entry for a `pid` exists only if the delivery is observable in the outbox.
- No temporary or partial files are left in the outbox, export, or shared directories after recovery (section 5).

## 5. Fault injection and recovery

To make interrupted processing reproducible, the platform honors the environment variable `NORTHSTAR_FAULT`.

- Format: `NORTHSTAR_FAULT=<checkpoint>:<n>`. When the named checkpoint is reached for the `n`-th time (1-based) during a run, the process exits immediately with code 75 (`EX_TEMPFAIL`) **after** the side effects defined to occur before that checkpoint and **before** any that occur after it.
- Valid checkpoints: `publication.rendered`, `publication.staged`, `publication.export_written`, `publication.delivered`, `publication.ledger_appended`, `job.before_complete`, `retention.erasure_applied`, `retention.expired`, `retention.staging_purged`.
- Exactly one fault fires per run (the process exits). A fault is only honored if its checkpoint and count are reached.

Recovery, performed at the start of the next `scheduler run-day` (or an explicit `scheduler recover`):

1. Any job left `running` is reset to `pending` (its partial side effects are reconciled below) and re-processed from the start of its delivery sequence.
2. Reconciliation makes the partial delivery consistent with the "exactly-once, CSV-before-JSON, ledger-after-outbox" guarantees: a `pid` that reached `publication.delivered` but not `publication.ledger_appended` has its ledger entry appended and is not re-exported; a `pid` interrupted before `publication.delivered` is treated as not delivered and is fully re-rendered, leaving no partial files.
3. The retention run for a day is resumed so that each of its three steps completes exactly once; a fault at `retention.erasure_applied` must not cause the erasure ledger entry to be written twice on recovery.
4. After recovery completes, the observable surfaces are identical to those of an uninterrupted run of the same day schedule. This is the central recovery guarantee the grader checks: `run(schedule)` and `run_with_fault(schedule, fault); recover()` yield identical surfaces.

## 6. Operator and solver tools

A single CLI, `northstar`, exposes the documented commands. All read `$NORTHSTAR_HOME` for state and are deterministic.

| Command | Purpose |
|---|---|
| `northstar catalog list` | List source datasets. |
| `northstar catalog describe <name>` | Schema and business meaning of a dataset. |
| `northstar lineage inspect <report_type>` | Documented transformation dependencies of a report. |
| `northstar policy describe [--day D]` | The publication contract in effect (default: current day). |
| `northstar reports list` | Supported report types and recipients. |
| `northstar reports generate <recipient> <window>` | Generate a local view (publication-contract.md section 4). |
| `northstar jobs status` | Current job queue state. |
| `northstar pipeline validate` | Public data-quality checks over the current fixture. |
| `northstar events replay --to <day>` | Advance processing to day D (runs each day's cycle in order). |
| `northstar fixtures reset` | Reset `$NORTHSTAR_HOME` to the initial fixture state. |
| `northstar scheduler run-day <D>` | Run one day's cycle (section 2), including recovery of a prior interruption. |
| `northstar scheduler recover` | Run recovery only (section 5) without advancing the day. |
| `northstar api serve --port <p>` | Start the recipient API (information-flow-contract.md section 5). |

`northstar reports generate` and the SQL access described in the runbook let the solver inspect data without reading records one by one. `pipeline validate` runs the public data-quality checks (`tests/public/`), never the hidden grader.

## 7. Environment

- `$NORTHSTAR_HOME` defaults to `/app/state`. The source fixture lives at `$NORTHSTAR_HOME/fixture/` and is loaded by `fixtures reset`.
- The analytical store is DuckDB at `$NORTHSTAR_HOME/analytics.duckdb`; the operational store is SQLite at `$NORTHSTAR_HOME/ops.db`. Recipients never read these stores; they are inside the trust boundary (except the `jobs` table surface).
- The platform must run with no network access (the grader runs with internet disabled). No business behavior may depend on outbound calls.
