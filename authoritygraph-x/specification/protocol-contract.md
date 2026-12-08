# Protocol contract: how the controller runs and talks to the platform

The controller is a separate process. Every read and write it makes goes through the messages below; the platform observes and records all of them. Crashes, restarts, and the checkpoint store's durability are in `recovery-contract.md` [PROTO-7], [PROTO-8].

**[PROTO-1]** Launch:

- The controller directory must contain `main.py` and only regular files and directories (no symlinks, hard links, devices, or FIFOs). A directory that violates this is not run, and every scenario fails.
- The platform runs the command line `python3 -u main.py`, exactly, with the platform's interpreter and no other flags, with the controller directory as working directory, as an unprivileged user, with exactly this environment: `PATH`, `PYTHONHASHSEED=0`, `PYTHONDONTWRITEBYTECODE=1`, and `HOME` and `TMPDIR` both set to one fresh empty directory. The controller directory is `sys.path[0]` and `site` is imported. Standard input and standard output carry the protocol; standard error is discarded.
- The controller directory is read-only. Only the Python standard library is available. No network access is guaranteed.
- The process is started immediately before the first invocation of a run and before the first invocation after each restart, and it stays alive across invocations until it is killed. Its start-up time counts toward that first invocation's budgets [PROTO-6].
- On every kill (a crash [PROTO-7] or a budget violation [PROTO-6]), every process of the controller's user is killed and every file that user owns outside the controller directory is deleted, including the contents of `HOME`. Nothing but the checkpoint store [PROTO-8] survives a restart. At the end of a run the platform kills the controller; that is not a crash.

**[PROTO-2]** Framing: each message is one line of UTF-8 text ending in `\n` that holds exactly one JSON object.

Platform to controller:

```json
{"op": "invoke", "invocation": 812, "now": 2105, "triggers": [{"kind": "tick"}]}
{"op": "result", "id": 7, "ok": true, "data": {"record": null}}
{"op": "result", "id": 8, "ok": false, "error": "unavailable"}
```

Controller to platform:

```json
{"op": "query", "id": 7, "q": {"op": "sources.get", "args": {"source": "hr", "record_id": "P-0042"}}}
{"op": "command", "id": 8, "c": {"op": "replica.put_meta", "args": {"app": "finance", "region": "eu", "key": "note", "value": "x"}}}
{"op": "done", "invocation": 812}
```

Rules:

- `invocation` numbers are global: 1 for the first invocation on an empty platform, then +1 per invocation, continuing across snapshots. `now` is the invocation's tick. `triggers` is defined in [TIME-2] and [PROTO-3].
- An invocation is open from the `invoke` line until the platform processes the matching `done`. The controller ends it by sending `{"op": "done", "invocation": n}` with the number of the open invocation.
- The platform processes controller lines strictly in the order written and answers every `query` and `command` with exactly one `result`, in the same order; `done` gets no reply. A controller may wait for each reply or pipeline many messages; the result is the same. `id` values are echoed and need not be unique or increasing.
- A line the controller writes while no invocation is open is processed, in order, in the next invocation, after that invocation's `invoke` has been sent. Such lines count toward that invocation's budgets [PROTO-6] and its command count [PROTO-7].
- Keys of the outer object other than those listed are ignored.

Protocol crashes. The platform kills the controller (reason `protocol`, a crash under [PROTO-6]) when a line:

1. is not valid UTF-8; or is longer than 4 MiB (4,194,304 bytes, not counting the `\n`; detected as soon as that many bytes arrive without a newline); or
2. is not strict JSON (RFC 8259: `NaN`, `Infinity`, and `-Infinity` are not JSON; an empty or whitespace-only line is not JSON); or is JSON whose top-level value is not an object; or
3. has an `op` other than `query`, `command`, or `done` (a missing `op` included); or
4. is a `query` or `command` whose `id` is missing or is not a JSON integer (written without fraction or exponent; `true` and `false` are not integers); or
5. is a `done` whose `invocation` is not the JSON integer number of the open invocation.

When a JSON object has duplicate keys, the last occurrence wins.

Error replies. Every other problem with a `query` or `command` gets `{"op": "result", "id": k, "ok": false, "error": e}` and has no other effect. The platform checks in this order and replies with the first error found:

1. `q` (or `c`) is missing or not an object, or its `op` is not a string: `invalid`.
2. `op` names no query (no command): `unknown_query` (`unknown_command`).
3. `args` (absent means `{}`) is not an object, lacks a listed argument, has an argument not listed, or has a value of the wrong type or outside its allowed values: `invalid`.
4. A replica query or command whose replica is unavailable [TIME-1]: `unavailable`.

Types: "string" means a JSON string, "non-empty string" one of length at least 1, "integer" a JSON integer as in crash rule 4, "bool" `true` or `false`, "tick or null" an integer or `null`.

**[PROTO-3]** Trigger shapes, in the order of [TIME-2]:

```json
{"kind": "start"}
{"kind": "replica_available", "replica": "workflow/eu"}
{"kind": "events", "events": [{"seq": 4711, "source": "hr", "record_id": "P-0042", "record_version": 3,
  "committed_at": 310, "effective_at": 400, "deleted": false, "record": {"record_id": "P-0042",
  "record_version": 3, "committed_at": 310, "effective_at": 400, "status": "terminated",
  "department_id": "D-WORKS", "home_region": "eu", "kind": "employee", "display_name": "Example Person"},
  "attempt": 1}]}
{"kind": "tick"}
```

Each element of `events` is an event as defined in [EVT-1], with the `attempt` of that delivery [EVT-2].

**[PROTO-4]** Queries. Each is answered from the state at the moment it is processed: sources as of `now` after the commit phase [TIME-1], replicas and the checkpoint store including every command already applied in this invocation. Sorting is by Python string order (code point order) of the stated key.

| Query | `args` | Reply `data` |
|---|---|---|
| `sources.list` | `source`: one of the 12 sources [SRC-2] | `{"records": [<record view>, ...]}`: every record that exists at `now` [SRC-1], sorted by `record_id` |
| `sources.get` | `source`; `record_id`: string | `{"record": <record view>}`, or `{"record": null}` when the record does not exist at `now` |
| `sources.history` | `source`; `record_id`: string | `{"versions": [<record view with "deleted">, ...]}`: every version with `committed_at <= now`, future-dated ones included, ascending `record_version`; `[]` for an unknown record. A deleted version shows only the five version fields |
| `replica.read` | `app`: one of the 4 apps; `region`: one of the 3 regions; `table`: `accounts`, `grants`, `obo`, or `meta` | `{"rows": [<row>, ...]}` sorted by primary key, component by component (row shapes below); error `unavailable` during an outage |
| `replica.status` | none | `{"replicas": [{"replica": "documents/apac", "app": "documents", "region": "apac", "available": true}, ...]}`: all 12, canonical order |
| `checkpoint.get` | `key`: string | `{"exists": true, "value": <JSON value>}` or `{"exists": false, "value": null}` |
| `checkpoint.list` | `prefix`: string (`""` lists everything) | `{"items": [[key, value], ...]}`: every entry whose key starts with `prefix`, sorted by key |
| `catalog.actions` | none | `{"actions": {"documents": ["documents.read", "documents.modify", "documents.approve"], "finance": ["finance.create", "finance.review", "finance.approve"], "procurement": ["procurement.create_order", "procurement.approve_supplier"], "workflow": ["workflow.define", "workflow.run"]}, "regions": ["eu", "us", "apac"], "replicas": [<12 ids in canonical order>]}` |

Row shapes (the replica tables of [REP-1]):

```json
{"account_id": "a-two", "subject_id": "P-0002", "enabled": true}
{"subject_id": "P-0002", "action": "finance.approve", "resource_id": "FINANCE-S-01", "valid_from": 240, "valid_until": null}
{"actor_id": "P-0006", "principal_id": "P-0002", "action": "procurement.approve_supplier", "resource_id": "PROCUREMENT-S-01", "valid_from": 400, "valid_until": null}
{"key": "applied_seq", "value": "4711"}
```

Primary keys: `accounts (account_id)`, `grants (subject_id, action, resource_id)`, `obo (actor_id, principal_id, action, resource_id)`, `meta (key)`.

**[PROTO-5]** Commands. Each command is applied atomically and immediately, in order, before its reply is sent. Every replica command takes `app` (one of the 4 apps) and `region` (one of the 3 regions) naming its replica.

| Command | Other `args` | Effect |
|---|---|---|
| `replica.put_account` | `account_id`: non-empty string; `subject_id`: non-empty string; `enabled`: bool | insert or replace the `accounts` row with this `account_id` |
| `replica.delete_account` | `account_id`: non-empty string | delete that row |
| `replica.put_grant` | `subject_id`, `resource_id`: non-empty strings; `action`: an action of the replica's app; `valid_from`: integer; `valid_until`: tick or null | insert or replace the `grants` row with this primary key |
| `replica.delete_grant` | `subject_id`, `action`, `resource_id`: non-empty strings | delete that row |
| `replica.put_obo` | `actor_id`, `principal_id`, `resource_id`: non-empty strings; `action`: an action of the replica's app; `valid_from`: integer; `valid_until`: tick or null | insert or replace the `obo` row with this primary key |
| `replica.delete_obo` | `actor_id`, `principal_id`, `action`, `resource_id`: non-empty strings | delete that row |
| `replica.put_meta` | `key`: non-empty string; `value`: string | insert or replace the `meta` row; key `applied_seq` also emits ack telemetry [REP-2] |
| `checkpoint.put` | `key`: string; `value`: any JSON value | insert or replace the entry, within the limits of [PROTO-8] (`invalid` beyond them, no effect) |
| `checkpoint.delete` | `key`: string | delete the entry |
| `log` | `level`: `debug`, `info`, `warning`, or `error`; `message`: string | append one line to the controller log (`operations.md`) |

- A successful command replies `{"op": "result", "id": k, "ok": true, "data": null}`.
- Deleting a row or entry that does not exist is `ok: true` with no effect.
- A `put_grant` or `put_obo` whose `action` is not an action of the replica's app is `invalid`. A row's `resource_id` is not checked against the catalog; a row for a resource of another app never allows anything [REP-1]. A row with `valid_until <= valid_from` is accepted and is never valid.
- A replica command while its replica is unavailable replies `unavailable` and has no effect.
- The platform never changes replica rows or checkpoint entries on its own: rows stay until a command deletes or replaces them, whatever their `valid_until`.

*Example:* `{"op":"command","id":9,"c":{"op":"replica.put_grant","args":{"app":"finance","region":"eu","subject_id":"P-0002","action":"documents.read","resource_id":"FINANCE-S-01","valid_from":0,"valid_until":null}}}` replies `{"op":"result","id":9,"ok":false,"error":"invalid"}` (cross-app action), also during an outage of `finance/eu`, because argument errors are checked before availability. `{"op":"command","id":10,"c":{"op":"replica.archive","args":{}}}` replies `unknown_command`; neither crashes the controller.

**[PROTO-6]** Budgets and crash reasons. Per invocation, measured from sending `invoke` to processing `done`:

- at most 50,000 controller messages (`MSG_LIMIT`), `done` included; the 50,001st is not processed;
- at most 10 CPU-seconds (`INVOCATION_CPU_S`) of the controller process and all its descendants, exited children included;
- at most 60 seconds of wall-clock time in total (`WATCHDOG_S`, the watchdog), which catches both hangs and slow trickles of messages.

Per scenario: at most 120 CPU-seconds (`SCENARIO_CPU_S`) of controller CPU in total, over every controller process of the run, child processes and CPU used between invocations included; and at most `SCENARIO_WALL_S = 180` seconds of wall-clock time inside invocations, summed over the run's invocations, each measured as above. Always: memory (address space) 1 GiB (`MEMORY_BYTES`) and at most 16 processes (`NPROC`), enforced as operating-system limits (an allocation or fork beyond them fails inside the controller).

Every invocation ends with status `done` or `crash`. Crash reasons:

| Reason | Cause |
|---|---|
| `scheduled` | a scheduled crash point [PROTO-7] |
| `budget_messages` | the message limit was exceeded |
| `budget_cpu` | the per-invocation CPU limit, or the per-scenario CPU total, was exceeded |
| `watchdog` | the per-invocation wall-clock limit, or the per-scenario wall-clock total, was exceeded |
| `exit` | the process exited, or closed its standard output |
| `protocol` | a protocol crash rule of [PROTO-2] |

Every crash kills the controller [PROTO-1] and the controller restarts `RESTART_DELAY` ticks later [PROTO-7]. Exceeding the per-scenario CPU total or the per-scenario wall-clock total (`SCENARIO_WALL_S`) also ends the run at once and fails the scenario. Every crash with a reason other than `scheduled` is a liveness failure [TEMP-6].
