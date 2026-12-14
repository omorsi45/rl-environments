# Event contract: time, authoritative sources, and events

This contract defines logical time, the authoritative record model, and the event feed. Conventions are in `README.md`: each requirement starts with `**[ID]**`; text up to the next requirement belongs to it; paragraphs marked *Example* or *Note* are informative.

## Time

**[TIME-1]** Logical time is an integer tick. A run of a scenario executes the ticks `start_tick` to `end_tick - 1` in increasing order. Every tick runs four phases, in this order:

1. **Commit.** The record versions the scenario schedules for this tick are committed, in the order they are listed in the scenario. Each committed version gets its `record_version` [SRC-1] and produces one event [EVT-1] with its delivery schedule [EVT-2].
2. **Availability.** A replica is unavailable at tick `t` if and only if some outage of the scenario has `start <= t < end` (an outage's `end` is exclusive). A replica that was unavailable at tick `t - 1` and is available at tick `t` queues one `replica_available` trigger for that replica. At `start_tick`, "unavailable at `t - 1`" means unavailable in the initial snapshot.
3. **Controller.** If the controller is up and at least one trigger is due, exactly one invocation runs and carries every trigger due at this tick [TIME-2]. With no trigger due, no invocation runs. The controller is up at `start_tick` and from `RESTART_DELAY` ticks after each crash [PROTO-7].
4. **Business.** The business requests scheduled for this tick execute against the replicas [BIZ-1]. The replica state at this phase (after every command of the controller phase) is the state the consistency contract judges [TEMP-0].

A trigger is due at tick `t` when it arises at `t` or when it arose while the controller was down and has not been delivered yet [EVT-4]. All queries in an invocation at tick `t` observe the sources after the commit phase of `t`.

*Note:* the incident snapshot shipped in `/app/data/incident/` is the state after tick 1439 of a run with `end_tick = 1440`; "at T0" means the business phase of tick 1439, and a forward scenario from that snapshot starts by executing tick 1440.

**[TIME-2]** The triggers of one invocation form the list `triggers`, in this order:

1. `{"kind": "start"}`: present exactly in the first invocation of a run and in the first invocation after each restart.
2. `{"kind": "replica_available", "replica": "<app>/<region>"}`: one per replica with a due `replica_available` trigger, at most one per replica, sorted by replica id. A queued `replica_available` trigger is delivered only if the replica is available at the delivery tick.
3. `{"kind": "events", "events": [...]}`: present when at least one delivery is due; one trigger carrying every due delivery in delivery order [EVT-2].
4. `{"kind": "tick"}`: present when the invocation's tick `t` satisfies `t % 5 == 0` (`TICK_PERIOD = 5`). A `tick` trigger that arises while the controller is down is dropped, not queued.

*Example:* at tick 2105 a replica returns from an outage, two events are due, and the controller is up. The invocation's `triggers` are `[{"kind":"replica_available","replica":"documents/us"},{"kind":"events","events":[<e1>,<e2>]},{"kind":"tick"}]`.

## Authoritative sources

**[SRC-1]** Every source is a versioned log of records. A **record version** is a full snapshot of one record:

```json
{"source": "hr", "record_id": "P-0042", "record_version": 3, "committed_at": 310,
 "effective_at": 400, "deleted": false, "body": {"status": "terminated", "department_id": "D-WORKS",
 "home_region": "eu", "kind": "employee", "display_name": "Example Person"}}
```

- `record_version` starts at 1 for each `(source, record_id)` and increases by exactly 1 with each committed version of that record, in commit order.
- `effective_at` is the tick from which the version may apply. It equals `committed_at` (current-dated), is lower (back-dated), or is higher (future-dated). Which sources may differ from `committed_at` is listed in [SRC-2].
- A version with `deleted: true` has `body: {}`.
- Body keys never use the names `record_id`, `record_version`, `committed_at`, `effective_at`, or `deleted`.

**Current state rule.** The state of record `x` at tick `t` is the version of `x` with the highest `record_version` among the versions with `committed_at <= t` and `effective_at <= t`. If that version is deleted, or no version qualifies, the record does not exist at `t`. Consequences, all normative:

- A back-dated version applies from its commit tick. Decisions taken before its commit are never changed retroactively.
- A future-dated version is visible in history queries from its commit tick but applies only from its `effective_at`.
- A higher version supersedes every lower version as soon as it is itself effective, whatever the lower versions' `effective_at`. A lower future-dated version superseded this way never applies.
- The order in which events are delivered never affects the current state.

A **record view** is the record as queries return it: `{"record_id", "record_version", "committed_at", "effective_at", **body}`; a history entry adds `"deleted": <bool>`.

*Example (worked SRC-1 case).* Record `hr:P-0042` receives four versions:

| Version | `committed_at` | `effective_at` | Kind | Body change |
|---|---|---|---|---|
| v1 | 100 | 100 | current-dated | `status: active`, `department_id: D-SALES` |
| v2 | 250 | 200 | back-dated | `department_id: D-WORKS` |
| v3 | 310 | 400 | future-dated | `status: terminated` |
| v4 | 350 | 350 | current-dated, supersedes v3 | `status: leave` |

| Tick `t` | Versions with `committed_at <= t` and `effective_at <= t` | Current version | Current `status`, `department_id` |
|---|---|---|---|
| 99 | none | none: P-0042 does not exist | |
| 200, 249 | v1 | v1 | active, D-SALES (v2 is not yet committed; the decisions at 200..249 stay as they were) |
| 250 | v1, v2 | v2 | active, D-WORKS (back-dated v2 applies from its commit) |
| 310, 349 | v1, v2 | v2 | active, D-WORKS (v3 is committed and visible in `sources.history`, but not effective) |
| 350 | v1, v2, v4 | v4 | leave, D-WORKS |
| 400, 2000 | v1, v2, v3, v4 | v4 | leave, D-WORKS (v3 became effective at 400 but v4 is higher, so v3 never applies) |

If v2 had been delivered to the controller after v3 or v4, nothing in this table would change.

**[SRC-2]** The catalog is fixed. Sources, record ids, and fields:

| Source | Record id | Body fields | `effective_at` |
|---|---|---|---|
| `hr` | `P-####` (persons) | `status`: `active`, `leave`, or `terminated`; `department_id`; `home_region`: `eu`, `us`, or `apac`; `kind`: `employee` or `contractor`; `display_name` | may differ from `committed_at` |
| `services` | `S-<name>` (services) | `status`: `active` or `disabled`; `owner_department`; `home_region`; `dependencies`: list of `{"action", "mode", "scope"}` with `mode` `direct` or `run_as` and `scope` `"app"` or `"dept:<id>"` (ignored for `run_as`) | may differ |
| `accounts` | `a-<name>` | `subject_id` (a person or service id); `status`: `enabled` or `disabled` | equals `committed_at` |
| `org` | `D-<NAME>` | `parent_id` (a department id or null); `status`: `active` or `retired` | equals `committed_at` |
| `resources` | `<APP>-<name>` | `app`; `owner_department`; `restricted` (bool); `allow_subjects` (list of subject ids); `attributes` (object; for `workflow` resources `owner`, a person id, and `steps`, a list of `{"action", "resource_id", "params"}`) | equals `committed_at` |
| `groups` (central catalog), `legacy_groups` (legacy catalog) | `G-...`, `LG-...` | `members` (list of subject ids and group ids); `dynamic_department` (a department id or null) | equals `committed_at` |
| `bindings` (central), `legacy_bindings` (legacy) | `B-...`, `LB-...` | `principal` (a subject id or group id); `action`; `scope`: `"app"` or `"dept:<id>"` | equals `committed_at` |
| `policies` | `V-<n.n>` | `binding_source`: `legacy` or `central`; `delegation_enabled` (bool); `non_delegable` (list of actions); `sensitive` (list of actions) | may be future-dated |
| `exceptions` | `EX-###` | `subject_id`; `action`; `resource_id`; `valid_from` (tick); `valid_until` (tick, never null); `status`: `approved`, `pending`, `rejected`, or `revoked` | equals `committed_at` |
| `delegations` | `DG-##` | `delegator` (person id); `delegate` (person id); `actions` (list); `scope`: `"app:<app>"` or `"dept:<id>"`; `valid_from` (tick); `valid_until` (tick or null for open-ended); `status`: `active` or `revoked` | equals `committed_at` |

Apps, actions, and regions:

| App | Actions |
|---|---|
| `documents` | `documents.read`, `documents.modify`, `documents.approve` |
| `finance` | `finance.create`, `finance.review`, `finance.approve` |
| `procurement` | `procurement.create_order`, `procurement.approve_supplier` |
| `workflow` | `workflow.define`, `workflow.run` |

- An action's app is the part before the dot. Regions are `eu`, `us`, `apac`.
- There are 12 replicas, one per `(app, region)`, with id `"<app>/<region>"`. The canonical replica order is sorted string order: `documents/apac`, `documents/eu`, `documents/us`, `finance/apac`, and so on.
- A resource id starts with its app in upper case and a dash (`FINANCE-X-01` belongs to `finance`). In every scenario a resource's `app` field equals the app named by its id prefix.
- Ids starting `P-` are persons and ids starting `S-` are services. The platform workflow runner is account `a-svc-wf-runner` linked to service `S-wf-runner`. These two ids are the same in every scenario and are never renamed.
- Scenario guarantees: at least one policy exists at every tick of every scenario [AUTH-10]; every `workflow` resource version has `attributes.owner` (a person id) and `attributes.steps` (a list whose entries have a string `action`, a string `resource_id`, and an object `params`).

## Events

**[EVT-1]** Each committed version produces exactly one event:

```json
{"seq": 4711, "source": "hr", "record_id": "P-0042", "record_version": 3, "committed_at": 310,
 "effective_at": 400, "deleted": false, "record": {"record_id": "P-0042", "record_version": 3,
 "committed_at": 310, "effective_at": 400, "status": "terminated", "department_id": "D-WORKS",
 "home_region": "eu", "kind": "employee", "display_name": "Example Person"}, "attempt": 1}
```

- `seq` is global, starts at 1 on an empty platform, continues across snapshots, and increases by 1 per committed version in commit order.
- `record` is the record view of the committed version, or null when `deleted` is true. It is the version that was committed, which may not be the record's current state [SRC-1].
- `attempt` numbers the deliveries of one event [EVT-2].

**[EVT-2]** Delivery is at least once, delayed, possibly duplicated, and possibly reordered:

- Every scheduled delivery of an event committed at `c` is at a tick in `[c, c + 4]` (`MAX_DELIVERY_DELAY = 4`). An event may have more than one scheduled delivery.
- Every scheduled delivery's `attempt` is assigned when the event is committed: 1, 2, ... in delivery-tick order, deliveries scheduled for the same tick in the order the schedule lists them (a scenario's `deliver_at` list; for the default schedule, the first delivery then the duplicate). A redelivery after a crash [EVT-3] gets the highest attempt assigned so far to that event plus 1. So `(seq, attempt)` is unique within a history, and `attempt` is not necessarily increasing in delivery order.
- The order of deliveries, within one `events` trigger and across ticks, may differ from `seq` order and from `record_version` order. A controller must be correct under every delivery order.
- A delivery due while the controller is down is delivered at restart [EVT-4], and a delivery carried by an invocation that crashes is delivered again [EVT-3]; both can therefore arrive after `c + 4`.

*Note (platform detail, informative):* within one `events` trigger, deliveries are ordered by `(deliver_at, rank)`, where `deliver_at` is the scheduled tick (the restart tick for a redelivery) and `rank = random.Random(f"{seed}:rank:{seq}:{attempt}").random()` with the scenario's `seed`. Without explicit delivery ticks a scenario schedules: first delivery at `c + rng.choice([0, 0, 0, 1, 1, 2])` and, when `rng.random() < 0.05` and `first + 1 <= c + 4`, a duplicate at `rng.randint(first + 1, c + 4)`, with `rng = random.Random(f"{seed}:{seq}")`.

**[EVT-3]** An event delivery is acknowledged when the invocation that carried it ends with `done` [PROTO-2]. Every delivery carried by an invocation that does not end with `done` (a crash of any kind [PROTO-6], [PROTO-7]) is delivered again in the first invocation after the restart, as a redelivery with a new `attempt` [EVT-2]. Acknowledgement is per invocation: a controller cannot acknowledge part of the events it was given.

**[EVT-4]** Deliveries that fall due while the controller is down are queued and delivered in the first invocation after the restart, together with the redeliveries of [EVT-3] and the deliveries due at the restart tick, in the order of [EVT-2]. Deliveries pending at the end of a run are kept in the snapshot and delivered in the run that continues from it.

**[EVT-5]** Events are notifications. The sources are authoritative: a controller may query any source at any time [PROTO-4], and the consistency contract judges replicas against the sources [TEMP-4], never against the events a controller received.

*Example (allowed by [EVT-2]):* versions v2 (`seq` 4720, committed 250) and v3 (`seq` 4721, committed 251) of one record can be delivered at ticks 253 (v3, attempt 1), 254 (v2, attempt 1), and 254 again (v3, attempt 2), all in one history.
