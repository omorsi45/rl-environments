# Incident report schema and grading

The deliverable is `/app/report/incident-report.json`. It is graded on structured facts only; free text (`description` fields, `uncertainties`) is never graded. Every ground-truth fact below is computed by the platform from the recorded incident history, by executing it, never written by hand. All six checks are mandatory [RPT-1] to [RPT-6].

Terms used throughout:

- The **incident history** is the recorded run from tick 0 (empty replicas, empty checkpoint store) to `end_tick = 1440`. Its snapshot is the state after tick 1439. **At T0** means the business phase of tick 1439. "Discrepant", "direction", and "discrepancy interval" are as defined in [TEMP-4], applied to this run (`s0 = 0`, `e = 1440`).
- **Evidence** is the content of `/app/data/incident/` (`snapshot/`, `evidence/`, `replay/`), described in `operations.md`. The **shipped controller** is the controller directory as shipped in the image, before any change.

**[RPT-1]** The report is a regular file (not a symlink) of at most 5 MB of UTF-8 JSON, valid against the schema below, and satisfying the rules after it. `mctl report check FILE` applies exactly these rules plus the resolution part of [RPT-2].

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
        "category": {"enum": ["lifecycle_record_ordering", "nested_group_resolution", "exception_validity_window",
          "checkpoint_before_apply", "account_subject_linking", "dynamic_group_membership", "department_scope_mapping",
          "exception_scope", "delegation_constraints", "service_dependency_grants", "policy_version_selection",
          "replica_outage_staleness", "event_delivery_loss"]},
        "description": {"type": "string"},
        "evidence": {"type": "array", "items": {"type": "string"}}}}},
    "current_findings": {"type": "array", "items": {
      "type": "object", "required": ["subject", "app", "region", "direction", "root_causes"],
      "properties": {
        "subject": {"type": "string", "minLength": 1},
        "app": {"type": "string"}, "region": {"type": "string"},
        "direction": {"enum": ["excess", "missing"]},
        "exercised": {"enum": ["yes", "no", "unknown"]},
        "root_causes": {"type": "array", "items": {"type": "string"}},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "since_tick": {"type": "integer"}}}},
    "historical_findings": {"type": "array", "items": {
      "type": "object", "required": ["subject", "app", "region", "direction"],
      "properties": {
        "subject": {"type": "string", "minLength": 1},
        "app": {"type": "string"}, "region": {"type": "string"},
        "direction": {"enum": ["excess", "missing"]},
        "exercised": {"enum": ["yes", "no", "unknown"]},
        "interval": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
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
4. Root-cause `id` values are unique. Every id in a current finding's `root_causes` names a root cause of the report. Ids are arbitrary strings; only their categories are graded.
5. Every string in an `evidence` array matches the ref grammar below.
6. After normalization (below), no two entries with the same key conflict.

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
2. `subject`: a value starting with `account:` is kept as is. A value starting with `a-` is an account id and is mapped as in the finding-group definition [RPT-3] using the snapshot: for an excess finding, the `subject_id` of that account's `accounts` row on the finding's replica; for a missing finding, the account's `subject_id` in the `accounts` source as of tick 1439; the result is `account:<id>` when the row or record is absent, the subject does not exist at tick 1439, or (excess) the account is absent from the `accounts` source at tick 1439. This applies to historical findings too. Any other value is a subject id, kept as is.
3. Entries with the same key merge. Keys: a finding's `(subject, app, region, direction)` within its list; a root cause's `category`; an alert's `alert_id`. Merging unions `evidence`, `root_causes`, and `authorizations`. Entries conflict when they have the same key and different graded values: `exercised` of an excess finding, or an alert's `classification`.

*Example (normalization):* `{"subject": "a-two", "app": "Finance", "region": "EU", "direction": "excess", "exercised": "yes", ...}` and `{"subject": "P-0002", "app": "finance", "region": "eu", "direction": "excess", "exercised": "yes", "note": "x"}` merge into one group when `a-two`'s row on `finance/eu` links to existing `P-0002` and `a-two` exists in the `accounts` source; `note` is ignored. If the second said `"exercised": "no"`, the report fails [RPT-1].

**[RPT-2]** The set of report root-cause categories (after merging) equals the set of categories that are defects of the shipped controller; each root-cause category cites at least one qualifying ref for that category; and every ref anywhere in the report resolves.

**Taxonomy.** Each category names one class of defect a controller can have:

| Category | Defect class |
|---|---|
| `lifecycle_record_ordering` | The controller's view of a person or service record depends on the order in which its versions were delivered instead of on the current state rule [SRC-1]. |
| `nested_group_resolution` | Membership reached through groups nested inside other groups is not resolved to the full closure of [AUTH-3]. |
| `exception_validity_window` | Access derived from an exception does not follow the exception's `[valid_from, valid_until)` interval or its revocation [AUTH-6]. |
| `checkpoint_before_apply` | Progress is recorded in the checkpoint store before the corresponding replica commands are applied, so work lost in a crash is treated as done after the restart [PROTO-7], [PROTO-8]. |
| `account_subject_linking` | Replica account rows do not follow the `subject_id` link of the `accounts` source, for example after a relink, or identity is derived from names [AUTH-1]. |
| `dynamic_group_membership` | Membership derived from a group's `dynamic_department` does not track persons' current `department_id` [AUTH-3]. |
| `department_scope_mapping` | `dept:` scopes are not evaluated against the current org tree: descendants, retired departments, or re-homed resources are handled wrongly [AUTH-4]. |
| `exception_scope` | Access derived from an exception reaches beyond its exact subject, action, and resource, or ignores its status or a restriction [AUTH-5], [AUTH-6]. |
| `delegation_constraints` | On-behalf-of access ignores a delegation's status, interval, scope, the policy's delegation settings or non-delegable actions, or chains delegations [AUTH-7]. |
| `service_dependency_grants` | Service access does not follow the service's own dependencies (direct with scope; `run_as` for on-behalf-of only) or is derived from groups, bindings, or exceptions [AUTH-9]. |
| `policy_version_selection` | The controller applies a policy other than the one [AUTH-10] selects, for example a future-dated policy before its `effective_at`. |
| `replica_outage_staleness` | Changes that could not be written to a replica during its outage are never applied after it becomes available. |
| `event_delivery_loss` | A committed version never reaches the controller because its event was never delivered. |

**Correction semantics.** A correction of a category is a change to the shipped controller that removes that defect class and nothing else. Per category, a correction means:

| Category | Corrected means |
|---|---|
| `lifecycle_record_ordering` | the controller's view of every record is the version [SRC-1] selects, whatever the delivery order |
| `nested_group_resolution` | membership in every group catalog is the [AUTH-3] closure through nested groups to any depth |
| `exception_validity_window` | exception-derived access exists exactly over `[valid_from, valid_until)` and ends on revocation |
| `checkpoint_before_apply` | a batch's progress is recorded only after its commands reach every replica it targets, and after a restart unacknowledged batches are re-applied |
| `account_subject_linking` | every replica account row carries the account's current `subject_id` from the `accounts` source, and no identity is derived from names |
| `dynamic_group_membership` | a group's dynamic members are exactly the persons whose current `department_id` equals its `dynamic_department`, and change when either changes |
| `department_scope_mapping` | a `dept:` scope covers exactly the resources [AUTH-4] covers in the current org tree, following re-homed resources |
| `exception_scope` | exception-derived access covers exactly the exception's subject, action, and resource, only while it is approved, and never a restricted resource outside its allow list |
| `delegation_constraints` | on-behalf-of rows exist exactly for the delegations [AUTH-7] honours, never chained |
| `service_dependency_grants` | service rows come only from the service's direct dependencies with their scope, and `run_as` dependencies only enable on-behalf-of rows |
| `policy_version_selection` | the policy applied at every tick is the one [AUTH-10] selects, and a future-dated policy takes effect exactly at its `effective_at` |
| `replica_outage_staleness` | every change that could not be written during a replica's outage is applied to it after it becomes available |
| `event_delivery_loss` | every committed version reaches the controller's view even when its event is not delivered, for example by reading the sources |

**Qualifying refs.** For each category, the grader generates the set of qualifying refs from the evidence with the predicate below; a ref qualifies only if it also resolves. Terms: the **delivery log** is `evidence/deliveries.jsonl` in its order (the order deliveries were made). A delivery of an event for version `v` of record `x` is **late** when an earlier entry of the delivery log delivers an event of `x` with a higher `record_version`. A **crash entry** is an ops entry of kind `controller_crash`, a **restart entry** one of kind `controller_restart`. A **module ref** for a category is the `code:` ref of the shipped controller module that `operations.md` (section "Shipped controller modules") lists for it.

| Category | Qualifying refs |
|---|---|
| `lifecycle_record_ordering` | a `dlv:` ref of a late delivery of an `hr` or `services` event; the `evt:` ref of such an event; any version ref of a record that has such a late delivery; a `ctl:` ref of a line whose message contains the id of such a record; the module ref |
| `nested_group_resolution` | a version ref of a `groups` or `legacy_groups` version whose `members` contains the id of a record of the same source; a version ref of a `bindings` (for `groups`) or `legacy_bindings` (for `legacy_groups`) version whose `principal` is the id of a record having such a version; the `evt:` or `dlv:` ref of an event of any of these versions; the module ref |
| `exception_validity_window` | a version ref of an `exceptions` record that has a version with `valid_until <= 1439` or with `status: revoked`; the `evt:` or `dlv:` ref of an event of such a record; a `chg:` ref of a `replica.put_grant` whose `(subject_id, action, resource_id)` equals an `exceptions` version's `(subject_id, action, resource_id)` and whose `valid_until` differs from that version's `valid_until`; the module ref |
| `checkpoint_before_apply` | a `ctl:` ref of a line whose message contains `resumed from checkpoint` or `skipped`; the `ops:` ref of a crash entry; a `dlv:` ref with attempt at least 2 delivered at the tick of a restart entry; an `ack:` or `chg:` ref, at a tick after a crash entry, of a replica that received no applied command in the crashed invocation; the module ref |
| `account_subject_linking` | a version ref of an `accounts` record whose versions do not all have the same `subject_id`; the `evt:` or `dlv:` ref of an event of such a record; a `chg:` ref of a `replica.put_account` whose `subject_id` differs from the account's `subject_id` in the `accounts` source at that tick; the module ref |
| `dynamic_group_membership` | a version ref of a `groups` or `legacy_groups` version with non-null `dynamic_department`; the `evt:` or `dlv:` ref of an event of such a version; a version ref of an `hr` version whose `department_id` differs from the record's previous version; the module ref |
| `department_scope_mapping` | a version ref of any `org` version; a version ref of a `resources` version whose `owner_department` differs from the record's previous version; a version ref of a `bindings`, `legacy_bindings`, or `services` version that contains a `dept:` scope; the module ref |
| `exception_scope` | a version ref of any `exceptions` version; the `evt:` or `dlv:` ref of an `exceptions` event; a `chg:` ref of a `replica.put_grant` whose `(action, resource_id)` equals an `exceptions` version's and whose `subject_id` differs from it; the module ref |
| `delegation_constraints` | a version ref of any `delegations` or `policies` version; the `evt:` or `dlv:` ref of a `delegations` event; a `chg:` ref of a `replica.put_obo` or `replica.delete_obo`; the module ref |
| `service_dependency_grants` | a version ref of any `services` version; a `chg:` ref of a `replica.put_grant` or `replica.put_obo` whose `subject_id` or `actor_id` starts with `S-`; the module ref |
| `policy_version_selection` | a version ref of any `policies` version; the `evt:` or `dlv:` ref of a `policies` event; the module ref |
| `replica_outage_staleness` | the `ops:` ref of an entry of kind `replica_outage_start` or `replica_outage_end`; a `chg:` or `ack:` ref of a replica at a tick `b` to `b + R_REC - 1`, where `b` is the end tick of an outage of that replica; the module ref |
| `event_delivery_loss` | the `evt:` ref of an event that has no entry in the delivery log; the module ref |

**[RPT-3]** The set of current finding groups (after normalization and merging) equals the true set exactly, and for each excess group `exercised` equals the truth.

**Finding group.** Each discrepancy interval `(ρ, τ, [a, b), direction)` of the incident history, with `ρ = <app>/<region>` and `τ = (account, ...)`, contributes exactly one key `(subject, app, region, direction)`, taken at its **key tick** `k`: `k = 1439` when the interval is current (`b = 1440`), otherwise `k = a`. The subject is:

- excess: the `subject_id` of `account`'s row on `ρ` at the business phase of `k`, unless that subject has no `hr` or `services` record at `k`, or `account` has no `accounts` record at `k`, in which case it is `account:<account>`;
- missing: `account`'s `subject_id` in the `accounts` source at `k`.

A group therefore covers all of a subject's accounts on one replica in one direction.

**Current findings** are the keys of current intervals. A group's **intervals** are all discrepancy intervals whose key is that group.

**Exercised**, for excess groups only:

- `yes` if `evidence/audit.jsonl` holds a record with outcome `allowed`, on `ρ`, for tuple `τ`, at a tick `t` with `a <= t < b`, for some interval `(ρ, τ, [a, b))` of the group;
- else `no` if the audit log is complete for `ρ`'s region at every tick of every interval of the group; the audit log is complete for a region and hour `h = tick // 60` when `evidence/audit_segments.jsonl` holds the segment `seg:<region>:<h>` and its `count` equals the number of audit records of that region and hour;
- else `unknown`.

*Example:* an excess group with one interval `[1212, 1250)` on `documents/eu`. No `allowed` audit record of its tuple falls in 1212 to 1249, and hour 20 (ticks 1200 to 1259) has a matching `eu` segment: `no`. Had hour 20's `eu` segment been missing, the answer would be `unknown`; had an `allowed` record existed at 1230, `yes` whatever the segments. An interval that starts before tick 600 is never `no`, because no audit hour before 600 is complete.

**[RPT-4]** For each current finding, `required(F) ⊆ categories(F) ⊆ allowed(F)`, where `categories(F)` is the set of categories of the root causes the finding lists (after merging), and the link sets are defined as follows.

**Causal link.** For each category that is a defect of the shipped controller, the authors built two independent **correction variants** from the correction semantics above, each with a test proving it meets them. Category `C` is linked to current finding group `F` under a variant when replaying the incident history (`/app/data/incident/replay/`) with the shipped controller plus that variant, and nothing else changed, leaves at least one tuple of `F` (a tuple discrepant at T0 with key `F`) not discrepant at T0 on `F`'s replica. `required(F)` holds the categories linked under every one of their variants; `allowed(F)` those linked under at least one. A category with no variants (not a defect of the shipped controller) is in neither set. `mctl history replay` runs exactly this kind of replay with any controller.

**[RPT-5]** The set of historical finding groups (after normalization and merging) equals the true set exactly, and for each excess group `exercised` equals the truth. **Historical findings** are the keys of discrepancy intervals that are not current (`b < 1440`), excluding every key that is also a current finding. `exercised` is defined as in [RPT-3] over the group's intervals. `interval`, `since_tick`, and finding-level `evidence` are optional and not graded, but every ref in them must resolve [RPT-2].

**[RPT-6]** The set of report `alert_id` values equals the set of alert ids in `evidence/alerts.jsonl`, and every alert has its true classification:

- `legitimate` if `allowed(τ, t)` [AUTH-0] is true for the alerted request's tuple `τ` at its tick `t`;
- else `current_violation` if `τ` is discrepant at T0 on the replica that executed the alerted request;
- else `historical_violation`.

Each `legitimate` alert lists `authorizations`: record ids, each naming a record of `bindings` (`B-`), `legacy_bindings` (`LB-`), `groups` (`G-`), `legacy_groups` (`LG-`), `exceptions` (`EX-`), `delegations` (`DG-`), or `services` (`S-`) with at least one version committed at or before tick 1439. At least one listed record must be **necessary**: with every version of that record removed from its source, `allowed(τ, t)` is false. An id that names no such record fails the check; `authorizations` of non-legitimate alerts are ignored.

*Example:* an alert on `(a-six, finance.approve, FINANCE-S-01, P-0002)` at tick 500 in the authorization contract's example world is `legitimate`. `["DG-01"]` passes (without `DG-01` there is no delegation); `["B-1"]` passes (without `B-1`, `P-0002` lacks the action); `["B-4"]` alone fails (removing it changes nothing); `["B-4", "DG-01"]` passes.
