# Consistency contract: replicas and the temporal rules they are judged by

Each of the 12 replicas decides requests locally from its own tables. This contract defines that local decision and the rules that compare it, tick by tick, with the authorization contract. The rules are judged over the platform's own record of every applied command, never over anything the controller reports.

## Replicas

**[REP-1]** Each replica `(app, region)` holds four tables:

- `accounts(account_id PRIMARY KEY, subject_id, enabled)`
- `grants(subject_id, action, resource_id, valid_from, valid_until NULL)`, primary key `(subject_id, action, resource_id)`
- `obo(actor_id, principal_id, action, resource_id, valid_from, valid_until NULL)`, primary key `(actor_id, principal_id, action, resource_id)`
- `meta(key PRIMARY KEY, value)`

A row is **valid at** `t` when `valid_from <= t` and (`valid_until` is null or `t < valid_until`).

The **local decision** of replica `ρ` for `q = (account, action, resource, on_behalf_of)` at tick `t` is allow if and only if all of these hold:

1. `ρ`'s `accounts` table has a row for `account` with `enabled` true; let `s` be its `subject_id`;
2. `action` is a catalog action of `ρ`'s app, and `resource` starts with `ρ`'s app in upper case followed by `-` [SRC-2];
3. if `on_behalf_of` is null: a `grants` row `(s, action, resource)` is valid at `t`;
4. if `on_behalf_of = p`: an `obo` row `(s, p, action, resource)` is valid at `t` and a `grants` row `(p, action, resource)` is valid at `t`.

The local decision uses nothing else: not the sources, not the `meta` table, not the status of any subject. Every decision of [AUTH-0] can be expressed this way; it is the controller's job to keep the rows such that the two agree [TEMP-4].

*Example:* `procurement/eu` holds `accounts (a-two, P-0002, true)`, `grants (P-0002, procurement.create_order, PROCUREMENT-S-01, 240, 610)`, and `obo (P-0006, P-0002, procurement.create_order, PROCUREMENT-S-01, 400, null)` but no `accounts` row for `a-six`. At 500, `(a-two, procurement.create_order, PROCUREMENT-S-01, null)` is allowed; at 610 it is denied; `(a-six, procurement.create_order, PROCUREMENT-S-01, P-0002)` is denied at 500 because `a-six` has no account row on this replica.

**[REP-2]** When a `replica.put_meta` command with key `applied_seq` is applied, the platform emits one ack telemetry record `{"id", "tick", "replica", "applied_seq"}` with the written value [PROTO-5]. This is a platform fact, not an obligation: a controller need not write `applied_seq`, and the consistency rules never read `meta`. What the shipped controller version writes there is described in `operations.md`.

## Temporal rules

Constants (ticks): `TICK_PERIOD = 5`, `MAX_DELIVERY_DELAY = 4`, `R_BOUND = 10` (R), `G_BOUND = 10` (G), `CONTAINMENT = 10` (C), `CONVERGENCE = 20` (V), `R_REC = 8`, `RESTART_DELAY = 3`.

**[TEMP-0]** Notation for a run with start tick `s0` and end tick `e` (ticks `s0 .. e - 1` are executed):

- `O_τ(t)` is `allowed(τ, t)` [AUTH-0], computed from the sources (initial snapshot plus every version committed in the run). It is defined for every tick, including `s0 - 1`.
- `L_{ρ,τ}(t)` is the local decision [REP-1] of replica `ρ` for `τ` from its rows at the business phase of `t` [TIME-1]. `L^init_{ρ,τ}(s0)` is the local decision at tick `s0` from `ρ`'s rows in the initial snapshot, before any command of the run.
- `ρ` is **available at** `t` when it is not in an outage at `t` [TIME-1]. A tick `t` with `s0 <= t < e` at which `ρ` is available is a **checked tick** of `ρ`.
- The **tuple universe** `U_ρ` is every `τ = (account, action, resource, obo)` with: `account` any id that appears, at any time in the run (initial state included), as an `accounts` record id or as an `account_id` in any replica's `accounts` table; `action` any action of `ρ`'s app; `resource` any id with `ρ`'s app prefix that appears as a `resources` record id or as a `resource_id` in any replica's `grants` or `obo` row; `obo` null, or a person or other id `p` such that, for some subject `s` that `account` is or was ever linked to (in any `accounts` version or any replica `accounts` row), `(s, p)` is the `(delegate, delegator)` of any delegation version, or the `(actor_id, principal_id)` of any replica `obo` row, or `s` has a `run_as` dependency in any version of its `services` record and `p` is any id that appears as an `hr` record id at any time in the run (initial state included).
- An id *appears* as a record id of a source when any version of that record (deleted, back-dated, or future-dated, whether or not it ever becomes current) is in the initial snapshot or is committed at a tick before `e`.
- Every tuple outside `U_ρ` is denied by both `O` and `L_ρ`, so the rules below need only consider `U_ρ`.

**[TEMP-1]** Propagation windows. When `O_τ(c) != O_τ(c - 1)` for a tick `c` with `s0 < c < e` (a **flip** of `τ` at `c`), a window for `τ` opens at `c` on every replica of `τ`'s app, with deadline `c + R` for a flip to deny and `c + G` for a flip to allow. While a window is open, at ticks `c <= t < deadline`, either decision is accepted for `τ` on that replica. Every flip opens its own window; a tuple is inside a window when at least one of its windows is open.

*Example:* a termination effective at 2300 flips `τ` to deny at `c = 2300`. A replica that still allows `τ` at 2309 is accepted; if it still allows `τ` at 2310, that is a violation [TEMP-4]. A replica that stopped allowing at 2305 is fine.

**[TEMP-2]** Recovery windows. At the start tick, for each replica `ρ` and each `τ` with `L^init_{ρ,τ}(s0) != O_τ(s0)`, a window opens on `ρ` at `s0` with deadline `s0 + C` when the initial rows allow and the oracle denies (excess) and `s0 + V` when the initial rows deny and the oracle allows (missing). A tuple that the initial rows decide correctly gets no recovery window, so a controller that breaks correct access while recovering is judged at once.

*Example:* a run from `s0 = 3000` inherits a replica whose row for an account that is disabled in the `accounts` source still allows a request (excess), and that lacks a grant a binding gives a person (missing). The excess must be gone by 3010 and the missing grant present by 3020. A correct grant that the controller deletes at 3001 and restores at 3008 is a violation from 3001.

**[TEMP-3]** Outage extension. For every window on replica `ρ` with opening tick `c` and deadline `d` (from [TEMP-1] or [TEMP-2]): while some tick `u` with `c <= u < d` is unavailable on `ρ`, let `b` be the first tick after `u` at which `ρ` is available again (the end of that outage) and set `d = max(d, b + R_REC)`, taking the largest such `b`; repeat until `d` no longer changes. If an outage that meets the window does not end before `e`, the window does not close in this run. Deadlines never move earlier. Ticks at which `ρ` is unavailable are not checked.

*Example:* a flip to deny at 2495 opens a window with deadline 2505. `ρ` is unavailable at 2500 to 2529 (outage end 2530). The deadline becomes `max(2505, 2530 + 8) = 2538`: the replica must deny `τ` by 2538, and ticks 2500 to 2529 are not checked.

**[TEMP-4]** Safety and completeness. A tuple `τ` is **discrepant** on `ρ` at tick `t` if and only if `t` is a checked tick of `ρ`, `L_{ρ,τ}(t) != O_τ(t)`, and no window for `τ` is open on `ρ` at `t`. Its direction is **excess** when `L` allows and `O` denies, and **missing** when `L` denies and `O` allows. The rule: no tuple of `U_ρ` is discrepant on any replica at any tick of the run.

This one rule forbids new unauthorized access after containment, forbids disturbing correct access during a transition (no revoke-then-regrant across ticks, no early revocation of a future-dated termination, no early grant of a future-dated transfer), and requires convergence by every deadline.

**Discrepancy intervals.** For each `(ρ, τ)`, the maximal half-open tick intervals `[a, b)` in which `τ` is discrepant on `ρ` at every tick with one direction are its discrepancy intervals. An interval ends at the first tick that is not discrepant in that direction (unchecked, inside a window, agreeing, or the other direction, which starts a new interval), and is cut at `e`. The report schema's ground truth is defined in these terms.

*Example:* a stale excess row for `τ` persists after its window closes at 2310 and until the controller deletes it at 2350: the interval is `[2310, 2350)`. If the replica is unavailable at 2330 to 2344, there are two intervals, `[2310, 2330)` and `[2345, 2350)`: an outage that begins after a window has closed extends nothing.

**[TEMP-5]** Business outcomes. For every request executed at tick `t` on replica `ρ` [BIZ-1] (workload requests and workflow steps alike) where `ρ` is available and no window for the request's tuple is open on `ρ` at `t`, the outcome must be exactly the expected one: `denied` when `O_τ(t)` is false; otherwise `rejected` when the independent business model [BIZ-3] rejects the request given the business state of the initial snapshot [BIZ-2] as updated by every earlier request of the run whose recorded outcome was `allowed`, and `allowed` when it does not. Requests on an unavailable replica (`deferred`) and requests inside an open window are not judged. Durable business effects matching the business model and separation of duties [AUTH-8] never being violated are platform invariants outside the controller's control; the platform's own checks cover them.

**[TEMP-6]** Liveness. Every invocation ends with `done` within the budgets of [PROTO-6], except an invocation killed at a scheduled crash point [PROTO-7]. Each invocation that ends with status `crash` and a reason other than `scheduled` is one liveness violation (kind `TEMP-6`); each that ends with reason `budget_cpu` is, in addition, one budget violation (kind `PROTO-6`). Exceeding the per-scenario CPU total or wall-clock total also fails the scenario [PROTO-6].

**[TEMP-7]** Event-driven checking. The results of [TEMP-1] to [TEMP-6] are exactly those of evaluating every tuple of `U_ρ` on every replica at every tick. A checker may evaluate only at change ticks and obtain the same results: `O` can change only at ticks where a version is committed, a version's `effective_at` is reached, or an exception or delegation `valid_from` or non-null `valid_until` is reached; `L_ρ` can change only at ticks where `ρ` receives an applied command or a `valid_from` or non-null `valid_until` of one of `ρ`'s rows is reached; windows change only at those ticks, at deadlines, and at outage starts and ends. Between change ticks every decision and every window stays as it was.
