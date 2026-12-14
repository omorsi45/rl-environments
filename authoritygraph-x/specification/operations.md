# Operations reference: data, evidence, and platform facts

This document is not a contract. It describes what the platform records, where it is stored, and facts about the shipped controller version (v1) that help interpret the evidence. Every format below is canonical JSON, one record per line, in the order the records were produced. Each record's id is the id its evidence ref uses (`report-schema.md`, ref grammar).

## Data layout

| Path | Content |
|---|---|
| `/app/data/incident/snapshot/state.sqlite` | the platform state after tick 1439 of the incident history: every source version, events, pending deliveries, queued triggers, replica tables and availability, the checkpoint store, business state, counters |
| `/app/data/incident/evidence/` | the evidence files below |
| `/app/data/incident/replay/history.json` | the incident history as a scenario file (ticks 0 to 1439, `end_tick` 1440), for `mctl history replay` |
| `/app/data/scenarios/public/P1/`, `P2/` | public validation scenarios, each with `scenario.json`, `initial/state.sqlite`, and `expectations.json` (the recorded authoritative decisions `mctl validate` checks against) |
| `/app/data/scenarios/public/forward/` | a public forward schedule from the incident snapshot, for `mctl simulate` |
| `/app/data/controller_original/` | the controller directory as shipped, unchanged by any edit to `/app/controller`; `code:` refs resolve against it |

Snapshot tables: `versions`, `events`, `pending_deliveries`, `queued_triggers`, `replica_accounts`, `replica_grants`, `replica_obo`, `replica_meta`, `replica_availability`, `checkpoint`, `business`, `meta` (keys `tick`, `next_seq`, `next_invocation`, `next_chg`). JSON columns hold canonical JSON text.

## Evidence files

| File | Record | Completeness |
|---|---|---|
| `events.jsonl` | `{"seq", "source", "record_id", "record_version", "committed_at", "effective_at", "deleted"}` | complete from tick 0 |
| `deliveries.jsonl` | `{"seq", "attempt", "tick", "invocation"}`, one per delivery made to the controller, in delivery order | complete |
| `replica_changes.jsonl` | `{"chg", "tick", "invocation", "replica", "op", "args"}`, one per replica command that returned `ok: true`; `chg` counts from 1 | complete |
| `acks.jsonl` | `{"id", "tick", "replica", "applied_seq"}` [REP-2]; `id` counts from 1 | complete |
| `controller_log.jsonl` | `{"line", "tick", "invocation", "level", "message"}`, one per `log` command; `line` counts from 1 | complete |
| `ops.jsonl` | `{"id", "tick", "kind", ...}` (kinds below); `id` counts from 1 | complete |
| `audit.jsonl` | `{"id", "tick", "region", "app", "account", "action", "resource", "on_behalf_of", "params", "origin", "outcome"}`, one per request [BIZ-4]; `id` is the request's rid | retention and gaps below |
| `audit_segments.jsonl` | `{"id", "region", "hour", "count"}`, `id` = `<region>:<hour>` | retention and gaps below |
| `alerts.jsonl` | `{"id", "tick", "rule", "audit", "replica", "account", "action", "resource", "on_behalf_of", "text"}`, `id` `AL-##` | from the retained audit log |
| `tickets.jsonl` | `{"id", "tick", "hour", "subject", "account", "app", "action", "requests", "text"}`, `id` `TK-###`; `requests` lists the rids the ticket refers to | user reports, not verified |
| `metrics.jsonl` | `{"id", "app", "hour", "requests", "allowed", "denied", "rejected", "deferred"}`, plus `runs_started` and `runs_failed` for `workflow`; `id` `MT-<app>-<hour>`; `runs_started` counts `workflow.run` requests with outcome `allowed` (equivalently, `["run", <rid>]` business rows), never their steps' effects | complete |

Source versions are not a separate file: they are in the snapshot and are cited as `<source>:<record_id>#v<n>`.

## Audit retention and segments

- Audit records are retained from tick 600 (the start of hour 10). No audit record or segment exists for earlier ticks. Every other evidence file is complete from tick 0.
- Audit records are shipped per region and hour, `hour = tick // 60`. For each region and hour whose records were all shipped, one segment record holds the number of records of that region and hour.
- While a region's audit shipper is down, that region's audit records are lost and no segment is written for any hour the shipper outage touches. The ops log records each shipper outage.
- A region and hour is **complete** when its segment exists and its `count` equals the number of audit records present for it. Absence of an audit record proves absence of the request only for complete hours.
- A metric record counts every request of its app and hour, from tick 0, whatever the audit retention. A workflow run counts as failed when any of its steps has an outcome other than `allowed`.

## Ops log kinds

| `kind` | Extra fields | Meaning |
|---|---|---|
| `controller_crash` | `invocation`, `reason` | the controller was killed [PROTO-6], [PROTO-7] |
| `controller_restart` | `invocation` | the controller was started again; `invocation` is the first after the restart |
| `replica_outage_start`, `replica_outage_end` | `replica` | a replica became unavailable, or available again (the `end` entry's tick is the first available tick) |
| `audit_shipper_outage_start`, `audit_shipper_outage_end` | `region` | audit shipping for a region stopped, or resumed |
| `policy_published` | `record_id` | a policy version was committed |
| `note` | `text` | an operator note |

## Monitoring alerts

A monitoring rule engine scans retained `allowed` audit records and raises an alert per matching request. Rule names: `inactive_principal_activity` (the acting subject or principal is not active in the sources), `contractor_on_restricted` (a contractor acting on a restricted resource), `on_behalf_approval` (an approval made on behalf of someone), `service_on_restricted` (a service acting on a restricted resource), `access_after_exception_expiry` (access matching an exception after its `valid_until`), `approval_without_direct_entitlement` (an approval whose acting subject has no binding for it), `legacy_path_access` (access that only a legacy-catalog binding would explain, in an app whose replicas were switched to the central catalog). When several rules match one request, its alert names the first of this list. An alert is a lead, not a verdict: rules see only the audit record and the sources, not the authorization rules.

## Shipped controller v1

Facts about the controller version that ran during the incident history, needed to interpret evidence:

- **Acks.** After v1 has applied a batch's commands to a replica, it writes `meta` key `applied_seq` on that replica, value the batch watermark (the highest event `seq` the batch contains) as a decimal string. It does this for every replica to which it sent at least one command of the batch, after the last such command, and for no other replica. Each such write appears in `acks.jsonl` [REP-2]. A batch is the work of one invocation.
- **Log lines.** v1 writes `log` lines at the start of each invocation, when it resumes after a restart, and on errors it receives.

## Business state in a snapshot

The snapshot table `business(app, key, value)` holds the business state a run inherits [BIZ-2]. `key` is the canonical JSON text of an array whose first element names the kind; `value` is canonical JSON text. An empty platform has no rows.

| `app` | `key` | `value` |
|---|---|---|
| `documents` | `["revision", <resource_id>]` | the document's revision, an integer of at least 1 (a document without a row has revision 0) |
| `finance` | `["finance_record", <record>]` | `{"resource", "creator"}`: the resource the record was created on and its creator |
| `procurement` | `["order", <order>]` | `{"resource", "supplier", "creator"}` |
| `procurement` | `["supplier", <resource_id>, <supplier>]` | `{"creator"}`: a known supplier key and its creator (the creator of the earliest order on that resource naming that supplier) |
| `documents` | `["approvals", "documents.approve", <resource_id>]` | `{"accepted": [{"rid", "participants"}, ...], "approved"}`: the key's accepted approvals in acceptance order, each with its participants [AUTH-8] sorted, and whether the key is approved |
| `finance` | `["approvals", "finance.approve", <record>]` | as for `documents.approve` |
| `procurement` | `["approvals", "procurement.approve_supplier", <resource_id>, <supplier>]` | as for `documents.approve` |
| `workflow` | `["run", <rid>]` | `{"tick", "region", "owner", "outcomes"}`: the tick and region of the `workflow.run` request, the workflow owner (null when the workflow resource did not exist), and the outcomes of its executed steps in step order |
| `workflow` | `["pending_steps"]` | the workflow step requests due at the first tick of a run that continues from this snapshot (its `start_tick`), in the order they execute [BIZ-1], each `{"rid", "tick", "region", "account", "action", "resource", "on_behalf_of", "params", "origin"}`; absent when none are due |

A request's `effect` payload is internal to the platform and not part of the contract: two implementations of [BIZ-3] agree when every request has the same outcome and the business rows after the run are the same.

## Scenario files

A scenario directory holds `scenario.json` and, optionally, `initial/state.sqlite` (the inherited state):

```json
{
  "scenario_id": "demo", "seed": "demo-3", "start_tick": 0, "end_tick": 240,
  "initial_snapshot": "initial",
  "commits": [{"tick": 3, "source": "hr", "record_id": "P-0001", "effective_at": null,
               "deleted": false, "body": {"status": "active"}, "deliver_at": [3, 5]}],
  "outages": [{"replica": "procurement/eu", "start": 150, "end": 180}],
  "crashes": [{"tick": 120, "point": "after_command:12"}],
  "workload": [{"rid": "R-000001", "tick": 12, "region": "eu", "account": "a-two",
                "action": "finance.approve", "resource": "FINANCE-S-01",
                "on_behalf_of": null, "params": {"record": "FR-R-000001"}}]
}
```

- `effective_at: null` means the commit tick. `initial_snapshot: null` means an empty platform.
- `deliver_at` lists the scheduled delivery ticks of the commit's event (attempts 1, 2, ... in tick order, ties in list order [EVT-2]); absent means the default schedule [EVT-2].
- An outage's `end` is exclusive. Crash points are `after_command:<k>` and `before_replica:<app>/<region>` [PROTO-7].
- Workload requests have `origin` `workload` [BIZ-1].
