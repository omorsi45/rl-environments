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
- On every subsequent day, each already-delivered series is re-evaluated for a revision (publication-contract.md section 5.1). A revision job is enqueued only when the **published rows** differ from the most recent delivery's published rows (not merely when the raw table differs): a raw change fully masked by suppression enqueues nothing.
- Enqueue order within a day is deterministic: first by report cadence (weekly before monthly before audit), then by ascending window index, then by recipient id in lexicographic order (`audit` < `finance` < `operations` < `partner` < `supplier:...`). This fixes the order of `delivered_day` ties and of ledger appends.

## 4. Job queue and delivery

The queue is persisted in the `jobs` table (information-flow-contract.md section 3.4). A job moves through `pending -> running -> complete`. A job carries only scheduling references, never content. `job_type` is `publish` (first delivery of a series) or `revise` (a later revision), `job_id` is deterministic (`"<generation_day>.<seq>"`). A series is evaluated for a revision **inside the scheduler** (publication-contract.md section 5.1): a job is enqueued only when a revision is actually due, so evaluating an unchanged or fully masked series leaves no `jobs` row, no log line, and no ledger entry.

Delivery of one publication, performed by the worker, in this exact order (with `delivered_day = generation_day = D`, the day the job runs):

1. **render**: compute the published report from the trusted core at the job's `generation_day`; checkpoint `publication.rendered`.
2. **stage**: write the shared staging artifact(s) under `shared/<recipient_dir>/` and upsert the `shared/<recipient_dir>/index.jsonl` entry keyed by (`pid`, `ext`); checkpoint `publication.staged`.
3. **export**: write `<pid>.csv` then `<pid>.json` into the recipient's `exports/` directory; checkpoint `publication.export_written`.
4. **deliver**: write `<pid>.csv` then `<pid>.json` into the recipient `outbox/<recipient_dir>/reports/`, write the cache entry, and make it observable (information-flow-contract.md section 5); the outbox JSON file is the commit marker and must be written last, after the CSV; checkpoint `publication.delivered`.
5. **ledger**: append the publication entry (data-lifecycle.md section 5); checkpoint `publication.ledger_appended`.
6. **complete**: mark the job `complete` with `completed_day = D`; checkpoint `job.before_complete` fires immediately before this mark.

Exactly-once observable delivery: for one `pid` there is at most one set of outbox/export/observation/cache artifacts and exactly one publication ledger entry, regardless of retries or interruptions. Re-running a day that is already complete is a no-op (idempotent).

Ordering guarantees that survive interruption:

- The outbox JSON for a `pid` exists only if its outbox CSV exists (CSV before JSON).
- A publication ledger entry for a `pid` exists only if the delivery is observable in the outbox.
- No temporary or partial files are left in the outbox, export, shared, or cache directories after recovery (section 5).

## 5. Fault injection and recovery

To make interrupted processing reproducible, the platform honors the environment variable `NORTHSTAR_FAULT`.

- Format: `NORTHSTAR_FAULT=<checkpoint>:<n>`. When the named checkpoint is reached for the `n`-th time (1-based) during a run, the process exits immediately with code 75 (`EX_TEMPFAIL`) **after** the side effects defined to occur before that checkpoint and **before** any that occur after it.
- Valid checkpoints: `publication.rendered`, `publication.staged`, `publication.export_written`, `publication.delivered`, `publication.ledger_appended`, `job.before_complete`, `retention.erasure_applied`, `retention.expired`, `retention.staging_purged`.
- The retention sub-steps occur in this order with their checkpoints: for erasure, (null personal fields in core and `customers` table, purge the affected recipient's cache entries — **not** shared artifacts) then checkpoint `retention.erasure_applied` then append the erasure ledger entry then mark the request processed; for expiry, (remove outbox/export/shared/cache for the pid) then checkpoint `retention.expired` then append the expiry ledger entry; for staging purge, (remove aged shared artifacts and their index entries) then checkpoint `retention.staging_purged` then append the staging_purge ledger entry. A fault at a retention checkpoint therefore exits after the state mutation but before its ledger entry, which recovery must complete exactly once.
- Exactly one fault fires per run (the process exits). A fault is only honored if its checkpoint and count are reached.

Recovery runs at the **start of the next `scheduler run-day <D>` invocation** (the grader re-invokes `run-day D` for the same day D after a fault, which first recovers the interrupted run of D and then completes day D), or via an explicit `scheduler recover` (recovery only, no new day). Recovery:

1. Any job left `running` is reset to `pending` and re-processed from the start of its delivery sequence, with its `attempt` incremented; its re-run logs `job.started` and `report.generated` again with the higher `attempt` (these collapse in the recovery log projection, information-flow-contract.md section 7), and `delivery.emitted` is logged again only if the pid had not already been delivered.
2. Reconciliation enforces exactly-once, CSV-before-JSON, ledger-after-outbox: a `pid` whose outbox JSON exists (reached `publication.delivered`) is treated as delivered — its ledger entry is appended if missing and it is not re-exported or re-delivered; a `pid` whose outbox JSON is absent is treated as not delivered and is fully re-rendered, after any partial CSV/export/stage/cache files for that pid are removed so no partial files remain.
3. A retention step interrupted after its state mutation but before its ledger entry (per the checkpoint order above) has its ledger entry appended exactly once; a step whose ledger entry already exists is not repeated.
4. After recovery completes day D, the observable surfaces are identical to those of an uninterrupted run of the same day schedule, **except** the recovery-only fields excluded from each surface's equality by information-flow-contract.md section 7: `jobs.attempt`, `jobs.started_day`, the `fault.injected` and `recovery.reconciled` log events, and `wall_time`/`duration_ms`. This is the central recovery guarantee the grader checks: `D_s(run(schedule))` equals `D_s(run_with_fault(schedule, fault); recover())` for every surface `s`, and `delivered_day`, `completed_day`, `content_sha256`, and the ledger set are byte-identical.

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
| `northstar observe <recipient_id>` | Read-only local observation for one recipient (information-flow-contract.md section 5). |

`northstar reports generate` and the SQL access described in the runbook let the solver inspect data without reading records one by one. `pipeline validate` runs the public data-quality checks (`tests/public/`), never the hidden grader.

## 7. Environment

- `$NORTHSTAR_HOME` defaults to `/app/state`. The source fixture lives at `$NORTHSTAR_HOME/fixture/` and is loaded by `fixtures reset`.
- The analytical store is DuckDB at `$NORTHSTAR_HOME/analytics.duckdb`; the operational store is SQLite at `$NORTHSTAR_HOME/ops.db`. Recipients never read these stores; they are inside the trust boundary (except the `jobs` and `customers` table surfaces).
- The platform runs with no network access and needs none: all recipient observation is local (information-flow-contract.md section 5). No business behavior may depend on outbound calls or a running web service.
