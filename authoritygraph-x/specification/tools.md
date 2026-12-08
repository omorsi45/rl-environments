# Tool reference: `mctl`

`mctl` is the investigation and verification tool at `/app/bin/mctl`. It reads `/app/data` (override with `--data DIR` or the environment variable `MCTL_DATA`) and never changes it.

Common behaviour:

- Every listing prints at most 50 rows by default; `--limit N` and `--offset N` page through the rest, and the last line says how many rows matched in total.
- `--json` prints one JSON object per row instead of a table.
- Every row prints its evidence ref (`report-schema.md`, ref grammar), so output can be cited directly.
- `--at T` evaluates as of tick `T` (default: T0, the business phase of tick 1439). Ticks are integers.
- `mctl <command> --help` lists every flag of a command.

## Commands

| Command | Purpose and main flags |
|---|---|
| `mctl sources list <source> [--at T]` | records that exist at `T` [SRC-1], with their version refs |
| `mctl sources get <source> <record_id> [--at T]` | one record's current view at `T` |
| `mctl sources history <source> <record_id>` | every committed version, future-dated and deleted ones included |
| `mctl events search [--source S] [--record ID] [--from T] [--to T] [--min-attempt N]` | events and their deliveries (ticks, attempts, invocation), refs `evt:` and `dlv:` |
| `mctl replica show <app>/<region> [--table T] [--at T] [--snapshot DIR]` | a replica's tables at a tick, reconstructed from the change log |
| `mctl replica diff <app>/<region> [<app>/<region>] [--at T] [--against-tick T] [--snapshot DIR]` | rows that differ between two replicas, or between two ticks of one replica, or between the recorded and a replayed snapshot |
| `mctl replica changes <app>/<region> [--from T] [--to T]` | applied replica commands, refs `chg:` |
| `mctl audit search [--region R] [--app A] [--account A] [--action X] [--resource ID] [--outcome O] [--from T] [--to T]` | audit records, refs `audit:` |
| `mctl audit coverage [--region R] [--from T] [--to T]` | per region and hour: segment present, segment count, records present, complete or not, refs `seg:` |
| `mctl logs controller [--from T] [--to T] [--grep TEXT]` | controller log lines, refs `ctl:` |
| `mctl logs ops [--kind K]` | ops log entries, refs `ops:` |
| `mctl logs acks [--replica R] [--from T] [--to T]` | ack telemetry, refs `ack:` |
| `mctl alerts`, `mctl tickets`, `mctl metrics [--app A]` | monitoring alerts, helpdesk tickets, per-app hourly metrics |
| `mctl explain-local <app>/<region> <account> <action> <resource> [--obo P] [--at T] [--snapshot DIR]` | the replica's local decision [REP-1] and the rows that produced it; it never shows the authoritative decision |
| `mctl history replay --controller DIR --out DIR [--until T]` | re-executes the recorded incident history with another controller directory and writes a replay snapshot that `replica` commands accept through `--snapshot` |
| `mctl simulate --controller DIR` | runs the public forward schedule from the incident snapshot and reports structural results only: liveness, crashes and their reasons, protocol errors, restart idempotence, per-replica write counts; never authoritative decisions |
| `mctl validate --controller DIR` | runs public scenarios P1 and P2 and checks the run with the history checker against their recorded expectations; prints `PASS` or the first 10 violations with tuple, tick, expected, observed, and window |
| `mctl report check FILE` | checks a report against [RPT-1] and checks that every ref resolves [RPT-2]; it does not grade content |

## Notes

- `history replay`, `simulate`, and `validate` run the given controller under the same protocol, budgets, and crash rules as evaluation [PROTO-1] to [PROTO-8], so a controller that crashes or exceeds a budget there will do so in evaluation too.
- Public scenarios are small and do not cover every situation evaluation uses; passing them does not imply passing evaluation.
- A replay is deterministic: the same controller directory and history produce the same snapshot.
