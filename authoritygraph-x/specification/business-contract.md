# Business contract

The business layer is trusted platform code that the controller cannot change. It executes the requests of a scenario against the replicas and keeps each app's business state. The controller affects it only through the replicas' local decisions; the consistency contract judges the outcomes [TEMP-5].

A **request** is `{"rid", "tick", "region", "account", "action", "resource", "on_behalf_of", "params"}` plus an `origin`: `workload` for a request listed in the scenario, `workflow:<rid>` for a workflow step. Its tuple is `(account, action, resource, on_behalf_of)`. The acting subject `s` is the account's `subject_id` in the `accounts` source at the request's tick, or, when that record does not exist, the `subject_id` of the account's row on the executing replica. The **principal** is `on_behalf_of` when set, otherwise `s`.

**[BIZ-1]** Every request names its `region` and executes on that region's replica of the action's app, at the business phase of its tick [TIME-1]. The scenario's workload uses the acting subject's `home_region`. Workflow steps execute in the region of the `workflow.run` request that started them. Within one business phase, first the workflow steps due at this tick execute, ordered by the execution order of the runs that issued them and then by step index, and then the scenario's requests for this tick, in scenario order. During an outage of the executing replica the outcome is `deferred` and the request has no effect.

**[BIZ-2]** Each request gets exactly one outcome, decided in this order of precedence:

1. `deferred` if the executing replica is unavailable;
2. else `denied` if the replica's local decision [REP-1] for the request's tuple at this tick is deny;
3. else `rejected` if a business rule of [BIZ-3] or [AUTH-8] rejects it;
4. else `allowed`, and its effect [BIZ-3] is applied.

A request whose action is not a catalog action has no executing replica: its outcome is `denied` whatever the availability of any replica, and it has no effect. Its audit record's `app` is the part of the action before the first dot (the whole action when it contains no dot).

Business state is kept per app and shared by all regions of that app. A run starts from the business state of its initial snapshot (documents revisions, finance records with creator, orders with supplier, approvals with their participants, approved keys, workflow runs with step outcomes); an empty platform has none. A scenario with an initial snapshot starts at the tick after that snapshot. Workflow steps scheduled for `start_tick` by runs before the snapshot execute at `start_tick`: at each tick `t`, pending steps with `tick <= t` execute, in row order, before the tick's other requests. The snapshot format of this state is in `operations.md`. Rules read that initial state as updated by every earlier request of the run with outcome `allowed`, in execution order, and the sources as of the request's tick [SRC-1]. A request with a missing or non-string `params` value that its rule needs is rejected.

**[BIZ-3]** Rules and effects per action:

| Action | Rejected when | Effect when allowed |
|---|---|---|
| `documents.read` | never | none besides the audit record |
| `documents.modify` | never | the resource's revision (initially 0) increases by 1 |
| `documents.approve` | the approval rules below reject it; the key is the resource id, which is always known | an approval of that key |
| `finance.create` | a finance record named `params.record` already exists | creates finance record `params.record` with `resource` the request's resource and `creator` the principal |
| `finance.review` | no finance record named `params.record` exists | none besides the audit record |
| `finance.approve` | no finance record named `params.record` exists, or the approval rules reject it; the key is `params.record` | an approval of that key |
| `procurement.create_order` | an order named `params.order` already exists, or `params.supplier` is missing | creates order `params.order` with `resource`, `supplier` = `params.supplier`, and `creator` the principal; the supplier key `(resource, params.supplier)` becomes known |
| `procurement.approve_supplier` | no order on this resource names `params.supplier` (the key `(resource, params.supplier)` is unknown), or the approval rules reject it | an approval of that key |
| `workflow.define` | never | none besides the audit record |
| `workflow.run` | never | creates the run's record (its `params` are not used) and schedules its steps |

`params.record` is looked up across the app: the finance record's `resource` is not compared with the request's resource.

Approval rules, for the three approval actions. An **accepted** approval is a request with outcome `allowed`.

- An approval of an already approved key is rejected.
- The **creator** of a key is: none for a document; the finance record's `creator`; for a supplier key, the `creator` of the earliest order on that resource naming that supplier.
- Separation of duties [AUTH-8] applies to every approval, whatever the sensitivity of its action.
- A key becomes approved, permanently, when an approval is accepted and the number of accepted approvals of the key, including it, is at least that approval's threshold: 2 if its action is in the `sensitive` list of the policy selected at its tick [AUTH-10], else 1.

Workflow runs. When `workflow.run` with rid `X` is allowed at tick `t` in region `g`:

- the owner and steps are read from the resource's current record at `t`: `attributes.owner` and `attributes.steps` (none when the resource does not exist). An existing workflow with no `steps` attribute has no steps;
- at tick `t + 1`, step `i` (0-based) of `attributes.steps`, `{"action", "resource_id", "params"}`, is executed as request rid `X.s<i>` with account `a-svc-wf-runner`, `on_behalf_of` the owner, region `g`, resource `resource_id`, `origin` `workflow:X`, and `params` equal to the step's `params` with every occurrence of the substring `{run}` in every string value, at any depth, replaced by `X`; the substitution applies to string values only, and object keys and non-string values are not changed;
- each step is an ordinary request under [BIZ-1], [BIZ-2], and these rules, and the run record stores each step's outcome in step order. A step that is itself an allowed `workflow.run` starts a run of its own.

*Example:* `workflow.run` `R-000031` at tick 120 in `eu` on a workflow whose steps are `[{"action": "finance.create", "resource_id": "FINANCE-S-01", "params": {"record": "FR-{run}"}}]` issues at tick 121 the request `R-000031.s0`: account `a-svc-wf-runner`, action `finance.create`, resource `FINANCE-S-01`, `on_behalf_of` the workflow owner, region `eu`, params `{"record": "FR-R-000031"}`. If the owner's own authority does not cover `finance.create` on `FINANCE-S-01`, the step is denied on the `finance/eu` replica of a correct controller, and the run records `denied`.

**[AUTH-8]** Separation of duties, enforced by the business layer and not by `allowed` [AUTH-0]. An approval's **participants** are the acting subject `s` if `s` is a person, plus the principal. Every accepted approval records its participants, whatever the sensitivity of its action, and an approval is rejected if any of its participants is the key's creator or a participant of an earlier accepted approval of the same key. Sensitivity sets only the number of accepted approvals a key needs [BIZ-3]. When a service acts without `on_behalf_of`, it is the principal and therefore the approval's only participant; a service that creates a finance record is its creator (the service's subject), and for a supplier key the creator rule above applies.

*Example, allowed:* `finance.approve` is sensitive and every request below is authorized. `P-0001` creates finance record `FR-1` (creator `P-0001`). `P-0002` approves directly: participants `{P-0002}`, accepted. `P-0005` approves directly: participants `{P-0005}`, accepted, and `FR-1` is now approved.
*Example, rejected:* `P-0001` approving `FR-1` is rejected (creator). After `P-0002`'s accepted approval, a second approval of `FR-1` by `P-0002` is rejected: its participants `{P-0002}` include a participant of an earlier accepted approval. If `procurement.approve_supplier` is not sensitive, the creator of a supplier key approving it is still rejected, and the first accepted approval by anyone else approves the key.

**[BIZ-4]** Every request, whatever its outcome, writes exactly one audit record carrying its rid, tick, region, app, tuple, `params`, `origin`, and outcome. Its format and the retention of the audit evidence are in `operations.md`.
