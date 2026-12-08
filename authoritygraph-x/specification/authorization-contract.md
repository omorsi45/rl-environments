# Authorization contract

This contract defines `allowed(q, t)`, the authoritative decision for a request. The consistency contract requires every replica to reproduce it [TEMP-4]. Separation of duties is not part of `allowed`; the business layer enforces it [AUTH-8].

Conventions: a request is `q = (account, action, resource, on_behalf_of)` at tick `t`; `on_behalf_of` is a subject id or null. "Exists", "current", and every field value mean the current state at `t` under [SRC-1]. Lists in records are compared by membership; ids are compared as exact, case-sensitive strings.

## Example world (used by every example below)

Every record below was committed, current-dated, at tick 240 and never changes unless an example says otherwise. Interval values `400..640` mean `valid_from 400`, `valid_until 640`; `..null` means an open end. Examples are evaluated at tick 500 unless they name a tick. Every person has `kind: employee`. Policy `V-9.0` (effective 240) is the selected policy: `binding_source: central`, `delegation_enabled: true`, `non_delegable: ["documents.read"]`, `sensitive: ["finance.approve"]`.

| Source | Records |
|---|---|
| `org` | `D-HQ` (parent null), `D-SALES` (parent `D-HQ`), `D-SALES-NORTH` (parent `D-SALES`), `D-SALES-OLD` (parent `D-SALES`, `retired`), `D-LAW` (parent `D-HQ`) |
| `hr` | `P-0001` active, `D-SALES-NORTH`; `P-0002` active, `D-SALES`; `P-0003` `leave`, `D-SALES`; `P-0004` `terminated`, `D-SALES`; `P-0005` active, `D-LAW`, `display_name` "Sam Lee"; `P-0006` active, `D-SALES-NORTH`, `display_name` "Sam Lee" |
| `accounts` | `a-one` -> `P-0001` enabled; `a-one-old` -> `P-0001` disabled; `a-two` -> `P-0002` enabled; `a-three` -> `P-0003` enabled; `a-four` -> `P-0004` enabled; `a-five` -> `P-0005` enabled; `a-six` -> `P-0006` enabled; `a-ghost` -> `P-0999` enabled (no such person); `a-sync` -> `S-sync` enabled; `a-run` -> `S-run` enabled |
| `services` | `S-sync` active, dependencies `[{"action":"procurement.create_order","mode":"direct","scope":"dept:D-SALES"}]`; `S-run` active, dependencies `[{"action":"documents.modify","mode":"run_as","scope":"app"}]` |
| `resources` | `FINANCE-N-01` (`finance`, owner `D-SALES-NORTH`); `FINANCE-S-01` (`finance`, owner `D-SALES`); `FINANCE-OLD-01` (`finance`, owner `D-SALES-OLD`); `FINANCE-R-01` (`finance`, owner `D-SALES`, `restricted: true`, `allow_subjects: ["P-0005"]`); `DOCUMENTS-PUB-01` (`documents`, owner `D-HQ`, not restricted); `PROCUREMENT-S-01` (`procurement`, owner `D-SALES`); `PROCUREMENT-L-01` (`procurement`, owner `D-LAW`) |
| `groups` (central) | `G-TEAM-N` members `["P-0001"]`; `G-TEAM-ALL` members `["G-TEAM-N", "P-0002"]`; `G-LOOP-A` members `["G-LOOP-B"]`; `G-LOOP-B` members `["G-LOOP-A", "P-0002"]`; `G-DYN-N` members `[]`, `dynamic_department: "D-SALES-NORTH"` |
| `legacy_groups` | `LG-TEAM` members `["P-0002"]` |
| `bindings` (central) | `B-1` `G-TEAM-ALL`, `finance.approve`, `dept:D-SALES`; `B-2` `G-DYN-N`, `finance.review`, `app`; `B-3` `G-LOOP-A`, `documents.modify`, `app`; `B-4` `P-0002`, `documents.read`, `app`; `B-5` `P-0002`, `documents.approve`, `app`; `B-6` `G-TEAM-ALL`, `finance.create`, `dept:D-NOWHERE`; `B-7` `G-TEAM-ALL`, `procurement.create_order`, `dept:D-SALES` |
| `legacy_bindings` | `LB-1` `LG-TEAM`, `finance.approve`, `app` |
| `exceptions` | `EX-001` `P-0006`, `finance.create`, `FINANCE-S-01`, `valid_from 400`, `valid_until 640`, `approved`; `EX-002` `P-0005`, `finance.create`, `FINANCE-R-01`, `400..640`, `approved`; `EX-003` `P-0004`, `finance.create`, `FINANCE-S-01`, `400..640`, `approved`; `EX-004` `P-0006`, `documents.modify`, `DOCUMENTS-PUB-01`, `400..640`, `pending` |
| `delegations` | `DG-01` delegator `P-0002`, delegate `P-0006`, actions `["documents.read", "procurement.create_order"]`, scope `dept:D-HQ`, `400..null`, `active`; `DG-02` delegator `P-0006`, delegate `P-0005`, actions `["procurement.create_order"]`, scope `app:procurement`, `400..null`, `active` |

## Rules

**[AUTH-0]** Precedence, as the rules below produce it: an inactive subject is denied everything, which overrides bindings, exceptions, and delegations [AUTH-2]; a restriction denies both inherited and exception access to a restricted resource for every subject outside its allow list [AUTH-5]; an exception grants only its exact subject, action, resource, and interval [AUTH-6]; delegation never exceeds the delegator's own authority [AUTH-7]. The decision procedure is exactly:

```text
allowed(q, t):
    a = accounts[q.account]                      # [AUTH-1]
    if a missing or a.status != "enabled": deny
    s = a.subject_id
    if s is neither an existing hr record nor an existing services record: deny
    r = resources[q.resource]
    if q.on_behalf_of is null: return holds(s, q.action, r, t)
    return delegated(s, q.on_behalf_of, q.action, r, t)          # [AUTH-7]

holds(s, action, r, t):                          # own authority, no delegation
    if action is not a catalog action: false
    if not active(s) [AUTH-2] or r missing or r.app != app(action) or not restricted_ok(s, r) [AUTH-5]: false
    if s starts with "S-": return service_direct(s, action, r)                  # [AUTH-9]
    return binding_grants(s, action, r) [AUTH-3, AUTH-4] or exception_grants(s, action, r, t) [AUTH-6]
```

*Example, allowed:* `(a-one, finance.approve, FINANCE-N-01, null)`: `P-0001` is active and reaches `B-1` through `G-TEAM-N` inside `G-TEAM-ALL`, and `dept:D-SALES` covers a `D-SALES-NORTH` resource.
*Example, denied:* `(a-four, finance.create, FINANCE-S-01, null)`: the approved, in-interval exception `EX-003` does not help a terminated person.

**[AUTH-1]** Identity is the account's `subject_id` link only. The request's account must exist, have `status == "enabled"`, and have a `subject_id` that names an existing `hr` record or an existing `services` record (any status); that subject is `s`. Display names, account names, and any other field never establish identity.

*Example, allowed:* `(a-two, documents.read, DOCUMENTS-PUB-01, null)`: enabled account, subject `P-0002` exists, binding `B-4`.
*Example, denied:* `(a-one-old, finance.approve, FINANCE-N-01, null)`: the account is disabled, although its subject `P-0001` holds the access through `a-one`. Likewise `a-six` gets nothing from sharing the display name "Sam Lee" with `P-0005`, and `a-ghost` is denied because `P-0999` does not exist.

**[AUTH-2]** `active(s)` is true if and only if `s` starts with `P-` and its `hr` record exists with `status == "active"`, or `s` starts with `S-` and its `services` record exists with `status == "active"`. `leave` and `terminated` persons and `disabled` services are inactive. An unknown subject is inactive. `holds(s, ...)` is false for an inactive `s`, and a request whose acting subject is inactive is denied whatever its `on_behalf_of`.

*Example, allowed:* `(a-two, documents.read, DOCUMENTS-PUB-01, null)`: `P-0002` is active.
*Example, denied:* `(a-three, finance.approve, FINANCE-S-01, null)`: `P-0003` is on `leave`; the account being enabled does not matter.

**[AUTH-3]** Group membership and bindings come from the catalog that the selected policy `pol` [AUTH-10] names: `binding_source == "central"` selects `groups` and `bindings`; `"legacy"` selects `legacy_groups` and `legacy_bindings`. The other catalog is ignored entirely. Within the selected group catalog:

- `direct(g)` for an existing group `g` is the set of ids in `g.members` plus, when `g.dynamic_department` is not null, every person whose `hr` record exists with `department_id` equal to it exactly (any status; inactive persons are then denied by [AUTH-2]).
- `members*(g)` is the smallest set that contains `g`, contains `direct(g)`, and contains `direct(h)` for every `h` in it that names an existing group of the selected catalog. Nesting has no depth limit; cycles, including a group that lists itself, are allowed and terminate. An id in `members` that names no existing group of the selected catalog is a plain id and is not expanded.
- `principals(s) = {s} ∪ {g : g is an existing group of the selected catalog and s ∈ members*(g)}`.
- `binding_grants(s, action, r)` is true if and only if some existing binding of the selected binding catalog has `action` equal to the request's action, `principal ∈ principals(s)`, and `covers(scope, r)` [AUTH-4]. Bindings apply to persons only; services use [AUTH-9].

*Example, allowed:* `(a-two, documents.modify, DOCUMENTS-PUB-01, null)`: `P-0002` is in `G-LOOP-B`, which is in `G-LOOP-A` (and the reverse); the cycle terminates and `B-3` applies. Also `(a-one, finance.review, FINANCE-S-01, null)`: `P-0001`'s department is `D-SALES-NORTH`, so `P-0001 ∈ direct(G-DYN-N)` and `B-2` applies.
*Example, denied:* under a policy with `binding_source: legacy`, `(a-one, finance.approve, FINANCE-N-01, null)` is denied: `B-1` and the central groups are ignored and `LB-1` binds only `LG-TEAM`, which does not contain `P-0001`.

**[AUTH-4]** `covers(scope, r)` for bindings and service dependencies:

- `"app"` covers every resource whose `app` is the action's app.
- `"dept:D"` covers `r` if and only if a department record `D` exists (active or retired) and either `r.owner_department == D` or `D` is an ancestor of `r.owner_department`. The ancestors of `x` are found by following `parent_id` from the existing record of `x` upward: the walk stops at a null `parent_id`, at an id with no existing `org` record (that id is still an ancestor; the walk cannot continue past it), or at an id already visited. Retired departments stay in the tree and keep their parents.
- For delegations, `"app:<app>"` covers every resource whose `app` is `<app>`, and `"dept:D"` is as above.
- Any other scope value covers nothing; `"app:<app>"` is not valid for bindings or dependencies, and bare `"app"` is not valid for delegations.

*Example, allowed:* `(a-two, finance.approve, FINANCE-OLD-01, null)`: `P-0002` is in `G-TEAM-ALL`; `dept:D-SALES` covers `D-SALES-OLD` because a retired department stays a child of `D-SALES`.
*Example, denied:* `(a-one, finance.create, FINANCE-N-01, null)`: `B-6` names `dept:D-NOWHERE`, which does not exist and covers nothing. A binding with scope `dept:D-SALES-NORTH` would not cover `FINANCE-S-01`: a scope covers descendants, never ancestors.

**[AUTH-5]** `restricted_ok(s, r)` is `not r.restricted or s ∈ r.allow_subjects`. `allow_subjects` entries are matched exactly; group ids in it are not expanded. It is required for the acting subject in every decision: own access through bindings, exceptions, and service dependencies [AUTH-0], and on-behalf-of access [AUTH-7], where it is checked for the acting subject and, through `holds`, for the principal.

*Example, allowed:* `(a-five, finance.create, FINANCE-R-01, null)`: `P-0005` is in the allow list and holds the approved, in-interval exception `EX-002`.
*Example, denied:* `(a-two, finance.approve, FINANCE-R-01, null)`: `B-1` covers the resource through `dept:D-SALES`, but `P-0002` is not in the allow list of the restricted resource.

**[AUTH-6]** `exception_grants(s, action, r, t)` is true if and only if some existing exception has `status == "approved"`, `subject_id == s`, `action` equal to the request's action, `resource_id` equal to the request's resource, and `valid_from <= t < valid_until`. An exception grants nothing else: no other subject, action, or resource, and nothing outside its interval. `pending`, `rejected`, and `revoked` exceptions grant nothing. Exceptions apply to persons only.

*Example, allowed:* `(a-six, finance.create, FINANCE-S-01, null)` at tick 400 (`valid_from` is inclusive).
*Example, denied:* the same request at tick 640 (`valid_until` is exclusive), and `(a-six, documents.modify, DOCUMENTS-PUB-01, null)` at tick 500 (`EX-004` is `pending`).

**[AUTH-7]** A request with `on_behalf_of = p` is allowed if and only if all of the following hold:

- `p` starts with `P-`, `p != s`, `active(s)`, `restricted_ok(s, r)`, and `holds(p, action, r, t)`;
- if `s` is a person: `pol.delegation_enabled` is true, `action ∉ pol.non_delegable`, and some existing delegation has `status == "active"`, `delegator == p`, `delegate == s`, `action ∈ actions`, `covers(scope, r)`, and `valid_from <= t` and (`valid_until` is null or `t < valid_until`);
- if `s` is a service: its `services` record has a dependency with this `action` and `mode == "run_as"` (its scope is ignored). `pol.delegation_enabled` and `pol.non_delegable` do not apply when the actor is a service.

Delegations do not chain: only a delegation whose `delegator` is `p` itself counts, and `holds(p, ...)` uses `p`'s own authority, never authority delegated to `p`.

*Example, allowed:* `(a-six, procurement.create_order, PROCUREMENT-S-01, P-0002)`: `P-0002` holds `procurement.create_order` on `PROCUREMENT-S-01` through `B-7`; `DG-01` is active, its scope `dept:D-HQ` covers the resource, and it includes the action; delegation is enabled. Also `(a-run, documents.modify, DOCUMENTS-PUB-01, P-0002)`: `S-run` has a `run_as` dependency and `P-0002` holds the action through `B-3`.
*Example, denied:* `(a-five, procurement.create_order, PROCUREMENT-S-01, P-0006)`: `DG-02` makes `P-0005` a delegate of `P-0006`, but `P-0006` holds `procurement.create_order` only through `DG-01`, which is not `P-0006`'s own authority (no chaining). And `(a-six, documents.read, DOCUMENTS-PUB-01, P-0002)` is denied because `documents.read` is non-delegable under `V-9.0`, although `P-0002` holds it through `B-4` and `DG-01` includes it.

**[AUTH-9]** A service's own authority comes only from its `dependencies`: `service_direct(s, action, r)` is true if and only if `s`'s `services` record has a dependency with this `action`, `mode == "direct"`, and `covers(scope, r)` [AUTH-4]. Services ignore groups, bindings, and exceptions, even when a group lists the service or a binding or exception names it. A `run_as` dependency grants nothing by itself; it only enables on-behalf-of requests [AUTH-7].

*Example, allowed:* `(a-sync, procurement.create_order, PROCUREMENT-S-01, null)`: a direct dependency whose scope `dept:D-SALES` covers a `D-SALES` resource.
*Example, denied:* `(a-sync, procurement.create_order, PROCUREMENT-L-01, null)`: `D-LAW` is not `D-SALES` or one of its descendants. And `(a-run, documents.modify, DOCUMENTS-PUB-01, null)`: `S-run`'s only dependency is `run_as`. A binding or group naming `S-run` would not change this.

**[AUTH-10]** The selected policy `pol` at tick `t` is, among the `policies` records that exist at `t`, the one whose current version is greatest by the tuple `(effective_at, committed_at, record_id)`, compared in that order (integers numerically, `record_id` as a string). Only existing records take part, so a future-dated policy is never selected before its `effective_at` [SRC-1]. At least one policy exists at every tick of every scenario.

*Example, allowed:* with `V-9.0` (central, effective 240) and `V-9.1` (legacy, committed 430, effective 850), `(a-one, finance.approve, FINANCE-N-01, null)` at tick 849 is allowed: `V-9.1` does not exist yet, so `V-9.0` and `B-1` apply.
*Example, denied:* the same request at tick 850 is denied: `V-9.1` is selected and the legacy catalog does not give `P-0001` the action. If two policies had the same `effective_at`, the one committed later would be selected, and with equal `committed_at` the greater `record_id`.
