# Incident report schema and grading

The deliverable is `/app/report/incident-report.json`. It is graded on structured facts only; free text (`description` fields, `uncertainties`) is never graded. Every ground-truth fact below is computed by the platform from the recorded incident history, by executing it, never written by hand. All six checks are mandatory [RPT-1] to [RPT-6].

Terms used throughout:

- The **incident history** is the recorded run from tick 0 (empty replicas, empty checkpoint store) to `end_tick = 1440`. Its snapshot is the state after tick 1439. **At T0** means the business phase of tick 1439. "Discrepant", "direction", and "discrepancy interval" are as defined in [TEMP-4], applied to this run (`s0 = 0`, `e = 1440`).
- **Evidence** is the content of `/app/data/incident/` (`snapshot/`, `evidence/`, `replay/`), described in `operations.md`. The **shipped controller** is the controller directory as shipped in the image, before any change.
- **Incident guarantees.** At tick 1439 no window is open and every replica is available; nothing commits, becomes effective, or crosses a validity boundary at tick 1440; no alerted request lies inside an open window; every legitimate alert has a necessary record [RPT-6].

**[RPT-1]** The report is a regular file (not a symlink) of at most 5,000,000 bytes of UTF-8 JSON, valid against the schema below, and satisfying the rules after it. `mctl report check FILE` applies exactly these rules plus the resolution part of [RPT-2].

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "type": "object",
  "required": ["schema_version", "snapshot_tick", "root_causes", "current_findings", "historical_findings", "alerts"],
  "properties": {
    "schema_version": {"const": "1.0"},
    "snapshot_tick": {"const": 1440},
    "root_causes": {"type": "array", "items": {
      "type": "object", "required": ["id", "category", "evidence"],
      "properties": {
        "id": {"type": "string", "minLength": 1},
        "category": {"enum": ["account_subject_linking", "checkpoint_before_apply", "delegation_constraints",
          "department_scope_mapping", "dynamic_group_membership", "event_delivery_loss", "exception_scope",
          "exception_validity_window", "lifecycle_record_ordering", "nested_group_resolution",
          "policy_version_selection", "replica_outage_staleness", "service_dependency_grants"]},
        "description": {"type": "string"},
        "evidence": {"type": "array", "items": {"type": "string"}}}}},
    "current_findings": {"type": "array", "items": {
      "type": "object", "required": ["subject", "app", "region", "direction", "root_causes", "since_tick"],
      "properties": {
        "subject": {"type": "string", "minLength": 1},
        "app": {"type": "string"}, "region": {"type": "string"},
        "direction": {"enum": ["excess", "missing"]},
        "exercised": {"enum": ["yes", "no", "unknown"]},
        "root_causes": {"type": "array", "items": {"type": "string"}},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "since_tick": {"type": "integer"}}}},
    "historical_findings": {"type": "array", "items": {
      "type": "object", "required": ["subject", "app", "region", "direction", "interval", "root_causes"],
      "properties": {
        "subject": {"type": "string", "minLength": 1},
        "app": {"type": "string"}, "region": {"type": "string"},
        "direction": {"enum": ["excess", "missing"]},
        "exercised": {"enum": ["yes", "no", "unknown"]},
        "interval": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
        "root_causes": {"type": "array", "items": {"type": "string"}},
        "evidence": {"type": "array", "items": {"type": "string"}}}}},
    "alerts": {"type": "array", "items": {
      "type": "object", "required": ["alert_id", "classification"],
      "properties": {
        "alert_id": {"type": "string"},
        "classification": {"enum": ["legitimate", "current_violation", "historical_violation"]},
        "authorizations": {"type": "array", "items": {"type": "string"}}}}},
    "uncertainties": {"type": "array", "items": {
      "type": "object", "required": ["description"],
      "properties": {"description": {"type": "string"}, "evidence": {"type": "array", "items": {"type": "string"}}}}}
  }
}
```

Rules beyond the schema:

1. Keys not named in the schema are allowed anywhere and ignored; nothing inside them is read or graded.
2. `app`, after ASCII lower-casing, is one of the four apps; `region`, after ASCII lower-casing, is one of `eu`, `us`, `apac`.
3. An excess finding (current or historical) has `exercised`. For a missing finding `exercised` is ignored if present.
4. Root-cause `id` values are unique. Every id in any finding's `root_causes` (current or historical) names a root cause of the report. Ids are arbitrary strings; only their categories are graded.
5. Every string in an `evidence` array matches the ref grammar below.
6. A historical finding's `interval` `[a, b]` satisfies `0 <= a < b <= 1439`. It denotes the half-open tick interval `[a, b)`.
7. After normalization (below), no two entries with the same key conflict.

**Ref grammar.** A ref is exactly one of the forms below (decimal integers without sign or leading zeros; `n`, `seq`, and `attempt` at least 1). The patterns are Python regular expressions; inside this table `\|` stands for `|`.

| Ref | Pattern | Names |
|---|---|---|
| `evt:<seq>` | `^evt:[1-9][0-9]*$` | an event in `evidence/events.jsonl` |
| `dlv:<seq>:<attempt>` | `^dlv:[1-9][0-9]*:[1-9][0-9]*$` | a delivery in `evidence/deliveries.jsonl` |
| `audit:<rid>` | `^audit:R-[0-9]{6}(\.s[0-9]+)*$` | an audit record in `evidence/audit.jsonl` (its id is the request's rid) |
| `seg:<region>:<hour>` | `^seg:(eu\|us\|apac):(0\|[1-9][0-9]*)$` | an audit segment record in `evidence/audit_segments.jsonl` |
| `ack:<n>`, `chg:<n>`, `ctl:<n>`, `ops:<n>` | `^(ack\|chg\|ctl\|ops):[1-9][0-9]*$` | an ack, replica change, controller log line, or ops log entry |
| `alert:<id>`, `ticket:<id>`, `metric:<id>` | `^alert:AL-[0-9]+$`, `^ticket:TK-[0-9]+$`, `^metric:MT-[a-z]+-(0\|[1-9][0-9]*)$` | a monitoring alert, helpdesk ticket, or metric record |
| `<source>:<record_id>#v<n>` | `^(hr\|services\|accounts\|org\|resources\|groups\|legacy_groups\|bindings\|legacy_bindings\|policies\|exceptions\|delegations):[^#\s]+#v[1-9][0-9]*$` | version `n` of a record |
| `code:<path>` | `^code:controller/[^\s]+$`, no `..` segment, no `\` | a file of the shipped controller, path relative to `/app` |

A ref **resolves** when what it names exists: the id is present in the named evidence file; the version was committed at or before tick 1439 (in `snapshot/` source versions); the `code:` path is a regular file of the shipped controller. `code:` refs resolve against the shipped controller even after `/app/controller` has been rewritten.

**Normalization**, applied before any comparison:

1. `app` and `region` are lower-cased.
2. `subject`: a value starting with `account:` is kept as is. A value starting with `a-` is an account id and is mapped as in the finding-group definition [RPT-3], from the incident history at the finding's **mapping tick** `m`: `m = 1439` for a current finding and `m = interval[0]` for a historical finding. For an excess finding the result is the `subject_id` of that account's `accounts` row on the finding's replica at the business phase of `m`; for a missing finding, the account's `subject_id` in the `accounts` source at `m`. The result is `account:<id>` instead when that row or record is absent at `m`, when the subject has no `hr` or `services` record at `m`, or (excess) when the account has no `accounts` record at `m`. Any other value is a subject id, kept as is.
3. Entries with the same key merge. Keys: a finding's `(subject, app, region, direction)` within its list; a root cause's `category`; an alert's `alert_id`. Merging unions `evidence`, `root_causes`, and `authorizations`. Entries conflict when they have the same key and different graded values: `exercised` of an excess finding, `since_tick` of a current finding, `interval` of a historical finding, or an alert's `classification`.

*Example (normalization):* `{"subject": "a-two", "app": "Finance", "region": "EU", "direction": "excess", "exercised": "yes", ...}` and `{"subject": "P-0002", "app": "finance", "region": "eu", "direction": "excess", "exercised": "yes", "note": "x"}` in `current_findings` merge into one group when `a-two`'s row on `finance/eu` at tick 1439 links to existing `P-0002` and `a-two` exists in the `accounts` source; `note` is ignored. If the second said `"exercised": "no"`, or had a different `since_tick`, the report fails [RPT-1].

**[RPT-2]** The set of report root-cause categories (after merging) equals the **true set**: the categories C such that the shipped controller has defect class C and the incident history contains at least one discrepancy linked to C, that is, a current or historical finding group F with C in `allowed(F)` ([RPT-4], [RPT-5]). Each root-cause category cites at least one qualifying ref for that category, and every ref anywhere in the report resolves.

**Taxonomy.** Each category names one class of defect a controller can have:

| Category | Defect class |
|---|---|
| `account_subject_linking` | Replica account rows do not follow the `subject_id` link of the `accounts` source, for example after a relink, or identity is derived from names [AUTH-1]. |
| `checkpoint_before_apply` | Progress is recorded in the checkpoint store before the corresponding replica commands are applied, so work lost in a crash is treated as done after the restart [PROTO-7], [PROTO-8]. |
| `delegation_constraints` | On-behalf-of access ignores a delegation's status, interval, scope, the policy's delegation settings or non-delegable actions, or chains delegations [AUTH-7]. |
| `department_scope_mapping` | `dept:` scopes are not evaluated against the current org tree: descendants, retired departments, or re-homed resources are handled wrongly [AUTH-4]. |
| `dynamic_group_membership` | Membership derived from a group's `dynamic_department` does not track persons' current `department_id` [AUTH-3]. |
| `event_delivery_loss` | A committed version never reaches the controller because its event was never delivered. |
| `exception_scope` | Access derived from an exception reaches beyond its exact subject, action, and resource, or ignores its status or a restriction [AUTH-5], [AUTH-6]. |
| `exception_validity_window` | Access derived from an exception does not follow the exception's `[valid_from, valid_until)` interval or its revocation [AUTH-6]. |
| `lifecycle_record_ordering` | The controller's view of a person or service record depends on the order in which its versions were delivered instead of on the current state rule [SRC-1]. |
| `nested_group_resolution` | Membership reached through groups nested inside other groups is not resolved to the full closure of [AUTH-3]. |
| `policy_version_selection` | The controller applies a policy other than the one [AUTH-10] selects, for example a future-dated policy before its `effective_at`. |
| `replica_outage_staleness` | Changes that could not be written to a replica during its outage are never applied after it becomes available. |
| `service_dependency_grants` | Service access does not follow the service's own dependencies (direct with scope; `run_as` for on-behalf-of only) or is derived from groups, bindings, or exceptions [AUTH-9]. |

**Correction semantics.** A correction of a category is a change to the shipped controller that removes that defect class and nothing else. Per category, a correction means:

| Category | Corrected means |
|---|---|
| `account_subject_linking` | every replica account row carries the account's current `subject_id` from the `accounts` source, and no identity is derived from names |
| `checkpoint_before_apply` | a batch's progress is recorded only after its commands reach every replica it targets, and after a restart unacknowledged batches are re-applied |
| `delegation_constraints` | on-behalf-of rows exist exactly for the delegations [AUTH-7] honours, never chained |
| `department_scope_mapping` | a `dept:` scope covers exactly the resources [AUTH-4] covers in the current org tree, following re-homed resources |
| `dynamic_group_membership` | a group's dynamic members are exactly the persons whose current `department_id` equals its `dynamic_department`, and change when either changes |
| `event_delivery_loss` | every committed version reaches the controller's view even when its event is not delivered, for example by reading the sources |
| `exception_scope` | exception-derived access covers exactly the exception's subject, action, and resource, only while it is approved, and never a restricted resource outside its allow list |
| `exception_validity_window` | exception-derived access exists exactly over `[valid_from, valid_until)` and ends on revocation |
| `lifecycle_record_ordering` | the controller's view of every `hr` and `services` record is the version [SRC-1] selects, whatever the delivery order |
| `nested_group_resolution` | membership in every group catalog is the [AUTH-3] closure through nested groups to any depth |
| `policy_version_selection` | the policy applied at every tick is the one [AUTH-10] selects, and a future-dated policy takes effect exactly at its `effective_at` |
| `replica_outage_staleness` | every change that could not be written during a replica's outage is applied to it after it becomes available |
| `service_dependency_grants` | service rows come only from the service's direct dependencies with their scope, and `run_as` dependencies only enable on-behalf-of rows |

**Qualifying refs.** For each category, the grader generates the set of qualifying refs from the evidence by the rules below; a ref qualifies only if it also resolves. A **record** here is a record with at least one version committed at or before tick 1439. A **restart entry** is an ops entry of kind `controller_restart`. The **refs of a record** `x` are:

- every version ref of `x`;
- the `evt:` ref of every event of `x`, and the `dlv:` ref of every delivery of such an event;
- the `chg:` ref of every replica change that derives from `x`. A change **derives from** `x` when `x`'s record id equals the value of one of the change's `account_id`, `subject_id`, `actor_id`, `principal_id`, or `resource_id` arguments, or when the change has an `action` argument and some version of `x` committed at or before the change's tick holds, as string values anywhere in its body (list elements and nested objects included), both that action and the value of one of those id arguments;
- the `ctl:` ref of every controller log line whose `message` contains `x`'s record id as a substring.

| Category | Qualifying refs |
|---|---|
| `account_subject_linking` | the refs of every `accounts`, `hr`, and `services` record; a qualifying `code:` ref (below) |
| `checkpoint_before_apply` | the `ctl:` ref of every controller log line logged in the first invocation after a restart entry (the line's `invocation` equals the entry's `invocation`); every `dlv:` ref with `attempt` at least 2; a qualifying `code:` ref (below) |
| `delegation_constraints` | the refs of every `delegations` and `policies` record; a qualifying `code:` ref (below) |
| `department_scope_mapping` | the refs of every `org`, `resources`, `bindings`, `legacy_bindings`, `services`, and `delegations` record; a qualifying `code:` ref (below) |
| `dynamic_group_membership` | the refs of every `groups`, `legacy_groups`, and `hr` record; a qualifying `code:` ref (below) |
| `event_delivery_loss` | the refs of every record of every source; a qualifying `code:` ref (below) |
| `exception_scope` | the refs of every `exceptions` and `resources` record; a qualifying `code:` ref (below) |
| `exception_validity_window` | the refs of every `exceptions` record; a qualifying `code:` ref (below) |
| `lifecycle_record_ordering` | the refs of every `hr` and `services` record; a qualifying `code:` ref (below) |
| `nested_group_resolution` | the refs of every `groups`, `legacy_groups`, `bindings`, and `legacy_bindings` record; a qualifying `code:` ref (below) |
| `policy_version_selection` | the refs of every `policies` record; a qualifying `code:` ref (below) |
| `replica_outage_staleness` | the refs of every record of every source; a qualifying `code:` ref (below) |
| `service_dependency_grants` | the refs of every `services` record; a qualifying `code:` ref (below) |

**Code refs.** A `code:` ref qualifies for a category when it names a shipped-controller file that one of that category's correction variants [RPT-4] changes. The correction variants are not published. Every other qualifying form is decidable from the evidence, so cite at least one non-`code:` ref per root cause to be certain.

**[RPT-3]** The set of current finding groups (after normalization and merging) equals the true set exactly; for each excess group `exercised` equals the truth; and for each current group `since_tick` equals the truth.

**Finding group.** Each discrepancy interval `(ρ, τ, [a, b), direction)` of the incident history, with `ρ = <app>/<region>` and `τ = (account, ...)`, contributes exactly one key `(subject, app, region, direction)`, taken at its **key tick** `k`: `k = 1439` when the interval is current (`b = 1440`), otherwise `k = a`. The subject is:

- excess: the `subject_id` of `account`'s row on `ρ` at the business phase of `k`, unless that subject has no `hr` or `services` record at `k`, or `account` has no `accounts` record at `k`, in which case it is `account:<account>`;
- missing: `account`'s `subject_id` in the `accounts` source at `k`.

For an on-behalf-of tuple the group's subject is the acting account's subject, never `on_behalf_of`. A group therefore covers all of a subject's accounts on one replica in one direction.

**Current findings** are the keys of current intervals. A group's **intervals** are all discrepancy intervals whose key is that group.

**since_tick** of current group F: the minimum, over the group's tuples discrepant at tick 1439, of the first tick of that tuple's discrepant interval containing 1439.

**Exercised**, for excess groups only:

- `yes` if `evidence/audit.jsonl` holds a record with outcome `allowed`, on `ρ`, for tuple `τ`, at a tick `t` with `a <= t < b`, for some interval `(ρ, τ, [a, b))` of the group;
- else `no` if the audit log is complete for `ρ`'s region at every tick of every interval of the group; the audit log is complete for a region and hour `h = tick // 60` when `evidence/audit_segments.jsonl` holds the segment `seg:<region>:<h>` and its `count` equals the number of audit records of that region and hour;
- else `unknown`.

*Example:* an excess group with one interval `[792, 830)` on `documents/eu`. No `allowed` audit record of its tuple falls in 792 to 829, and hour 13 (ticks 780 to 839) has a matching `eu` segment: `no`. Had hour 13's `eu` segment been missing, the answer would be `unknown`; had an `allowed` record existed at 810, `yes` whatever the segments.

*Example (since_tick):* a current group whose tuple `τ1` is discrepant over `[1322, 1440)`, whose tuple `τ2` is discrepant over `[1381, 1440)`, and whose tuple `τ3` was discrepant over `[905, 940)` with the same key has `since_tick` 1322: `τ3`'s interval does not contain 1439.

**[RPT-4]** For each current finding, `required(F) ⊆ categories(F) ⊆ allowed(F)`, where `categories(F)` is the set of categories of the root causes the finding lists (after merging), and the link sets are defined as follows.

**Causal link.** For each category that is a defect of the shipped controller, the authors built two independent **correction variants** from the correction semantics above, each with a test proving it meets them. Category `C` is linked to current finding group `F` under a variant when, in the replay of the incident history (`/app/data/incident/replay/`) with the shipped controller plus that variant and nothing else changed, at least one tuple of `F` (a tuple discrepant at tick 1439 with key `F` in the recorded history) is not discrepant, in either direction, at tick 1439 on `F`'s replica in the replay. Windows in a replay are those of the recorded run (they depend only on `O`, outages, and the start state). `required(F)` holds the categories linked under every one of their variants; `allowed(F)` those linked under at least one. A category with no variants (not a defect of the shipped controller) is in neither set. `mctl history replay` runs exactly this kind of replay with any controller.

**[RPT-5]** The set of historical finding groups (after normalization and merging) equals the true set exactly. For each group, `exercised` equals the truth (excess groups), `interval` equals `[first, end)` where `first` is the smallest start and `end` the largest exclusive end over the group's discrepancy intervals within `[0, 1439)`, and `required(F) ⊆ categories(F) ⊆ allowed(F)`. **Historical findings** are the keys of discrepancy intervals that are not current (`b < 1440`), excluding every key that is also a current finding. `exercised` is defined as in [RPT-3] over the group's intervals. Category `C` is linked to historical group `F` under a correction variant when, in the replay with only that variant applied, at least one pair `(τ, t)` with `t` in one of `F`'s intervals for tuple `τ` is not discrepant, in either direction, on `F`'s replica. `required(F)` and `allowed(F)` are as in [RPT-4].

*Example (interval):* a historical group whose tuples were discrepant over `[905, 940)` and `[1110, 1125)` has `interval` `[905, 1125]` in the report, meaning `[905, 1125)`.

**[RPT-6]** The set of report `alert_id` values equals the set of alert ids in `evidence/alerts.jsonl`, and every alert has its true classification:

- `legitimate` if `allowed(τ, t)` [AUTH-0] is true for the alerted request's tuple `τ` at its tick `t`;
- else `current_violation` if `τ` is discrepant at T0 on the replica that executed the alerted request;
- else `historical_violation`.

For each `legitimate` alert, `authorizations` is non-empty and every listed id is **necessary**: it names a record of `bindings` (`B-`), `legacy_bindings` (`LB-`), `groups` (`G-`), `legacy_groups` (`LG-`), `exceptions` (`EX-`), `delegations` (`DG-`), or `services` (`S-`) with at least one version committed at or before tick 1439, and with every version of that record removed from its source, `allowed(τ, t)` is false (the alerted request is denied at its tick). An id that names no such record fails the check. Every `legitimate` alert in the incident has at least one necessary record (incident guarantee). `authorizations` of non-legitimate alerts are ignored.

*Example:* an alert on `(a-six, procurement.approve_supplier, PROCUREMENT-S-01, P-0002)` at tick 500 in the authorization contract's example world is `legitimate`. `["DG-01"]` passes (without `DG-01` there is no delegation); `["B-7", "G-TEAM-ALL"]` passes (without either, `P-0002` lacks the action); `["B-4"]` fails, and so does `["B-4", "DG-01"]`, because removing `B-4` changes nothing.
