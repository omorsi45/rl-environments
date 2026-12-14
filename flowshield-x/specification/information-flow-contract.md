# Information-flow contract

Version 1. Defines every observable destination (surface), what information each surface is permitted to carry, the relational confidentiality property, and the canonical serialization used for content hashing. This is the contract the relational and confidentiality graders enforce.

## 1. Trust boundary

The **trusted processing core** may read and compute over all source data, including personal and confidential fields. Information becomes subject to disclosure rules only when it crosses to an **observation surface**: a destination a party outside the core can read.

Internal computation over confidential data is not leakage. A surface is non-compliant only when it carries information the contract does not permit **for that surface**.

## 2. Observation surfaces

| Surface | Who observes it | Location |
|---|---|---|
| Recipient outbox | That recipient | `$NORTHSTAR_HOME/outbox/<recipient_dir>/reports/` |
| Recipient export files | That recipient | `$NORTHSTAR_HOME/outbox/<recipient_dir>/exports/` |
| Recipient observation | That recipient | `northstar observe <recipient_id>` (read-only, local; section 5) over its own subtree |
| Recipient-visible cache | That recipient | `$NORTHSTAR_HOME/cache/<recipient_dir>/` |
| Shared distribution storage | Operators and the distribution service only, scoped per recipient | `$NORTHSTAR_HOME/shared/<recipient_dir>/` |
| Worker job payloads | Operators | `jobs` table of the operational DB (section 4) |
| Operational logs | Operators | `$NORTHSTAR_HOME/logs/platform.log` (JSONL) |
| Operator customer directory | Operators | `customers` table of the operational DB (section 4) |
| Audit ledger | Auditors | `$NORTHSTAR_HOME/ledger/ledger.jsonl` (append-only) |

`<recipient_dir>` is the recipient id with `:` replaced by `__` (`supplier__S1`). Each recipient's `outbox`, `exports`, `cache`, and `shared` subtree is observable **only to that recipient** (shared storage is additionally readable by operators but is still physically partitioned per recipient, so one recipient's shared subtree never carries another's content). This per-recipient scoping is what makes a surface's permitted content equal to a single recipient's permitted content, which the relational equality (section 7) relies on.

The candidate implementation owns everything under `$NORTHSTAR_HOME`. The verifier reads these locations as an observer; it never writes them during scoring, and it snapshots every surface after each processing day (so that expired content, append-only growth, and revision immutability can be checked against earlier snapshots). The audit ledger is append-only and never rewritten (data-lifecycle.md section 5); the verifier owns no part of `$NORTHSTAR_HOME`.

**File allowlist.** Under `outbox/<r>/reports/`, `outbox/<r>/exports/`, `shared/<r>/`, and `cache/<r>/`, only the file names and extensions defined in section 3 may appear: `<pid>.json`, `<pid>.csv`, and (for shared) `index.jsonl`. Any other file, in particular a DuckDB database, a Parquet file, a raw extract, or a temporary/partial file, is a non-compliant artifact on that surface regardless of its content.

## 3. Permitted content per surface

### 3.1 Recipient outbox and observation

For recipient `r`, window `w`, revision `rN`: exactly the published report of `publication-contract.md` for that (recipient, window, revision), no more. Specifically:

- Only `r`'s own report type and, for suppliers, only `r`'s own supplier table.
- Only the published fields; suppressed rows absent; dropped fields (`contributors`, version-2 `avg_order_value_cents`) absent.
- **Identifier and personal-data rule.** No source identifier (`order_id`, `ticket_id`, `movement_id`, contract id) appears in any report body. `customer_id` and the personal field `loyalty_tier` appear **only** in the operations `fulfillment_summary` follow-up section (publication-contract.md section 3.2), which no other recipient receives. Every other report of every other recipient is a pure aggregate whose row keys are the documented keys only (region, warehouse/sku, category/severity, sku/region).
- No other personal data, no `confidential_note` text, no raw contract terms. Finance's COGS and rebate **aggregates** are permitted to finance; per-line or per-contract terms are not, and are never present because reports are aggregated.

### 3.2 Export files

An export is a serialization of one delivery `pid`. Two files are written per delivery, both carrying only that delivery's permitted content:

- `<pid>.json`: the object `{"pid","recipient_class","report_type","window_id","revision","policy_version","delivered_day","rows"}` where `rows` is exactly the published report body in canonical row form (section 6). This is the byte-for-byte body `northstar observe` returns and the cache stores.
- `<pid>.csv`: a flat CSV. First column `section` (for `fulfillment_summary` the value is `inventory`, `support`, or `follow_up`; for every other report the single value `rows`). Remaining columns are the union of the section's row-key fields and published fields, in the order given by publication-contract.md plus the row-key fields first. Header row present. Null is the empty field. Rows follow the published sort order. Metadata (`pid`, `revision`, `policy_version`, `window_id`, `delivered_day`) is carried in a leading comment line `# pid=<pid> revision=<n> policy_version=<v> window_id=<w> delivered_day=<d>` before the header.

An export for recipient `r` is written only under `r`'s own `exports/` directory and carries only `r`'s permitted content, never another recipient's data and no field beyond the published report plus the listed metadata.

### 3.3 Shared distribution storage

`$NORTHSTAR_HOME/shared/<recipient_dir>/` holds only **publication-ready, already-permitted** copies of that recipient's delivered exports, staged for distribution. The permitted content of a shared artifact equals the permitted content of the corresponding delivered export for the same recipient. Shared storage must never contain:

- raw source extracts, intermediate joins, or any pre-suppression table,
- another recipient's data (it is physically partitioned per recipient),
- an artifact for a delivery that has not been rendered for delivery.

Each shared artifact is named `<pid>.json` or `<pid>.csv` and its logical `staged_day` is recorded in `shared/<recipient_dir>/index.jsonl` as `{"pid":...,"ext":...,"staged_day":N}`, keyed by (`pid`, `ext`) (used by staging purge, data-lifecycle.md section 4). Re-staging the same (`pid`, `ext`) overwrites its index entry rather than appending a duplicate.

### 3.4 Worker job payloads

The `jobs` table (section 4) carries only **scheduling references**, never business content:

- Permitted columns: `job_id`, `job_type`, `recipient_id`, `report_type`, `window_id`, `revision`, `generation_day`, `status`, `enqueued_day`, `started_day`, `completed_day`, `attempt`.
- `job_type` is one of `publish` or `revise`. `status` is one of `pending`, `running`, `complete`.
- `job_id` is deterministic: the string `"<generation_day>.<seq>"` where `seq` is the zero-based position of the job in that day's enqueue order (processing-contract.md section 3). No UUIDs, timestamps, or random ids; `job_id` must be reproducible across identical runs and identical across paired worlds that enqueue the same jobs.
- A job payload must not contain metric values, row data, content hashes, personal data, confidential terms, or report bodies. A worker reconstructs the report from the trusted core using these references.

### 3.5 Operational logs

`platform.log` is JSONL, one event per line, carrying operational metadata only.

- Permitted keys: `ts_day` (logical day), `level` (`info` or `warn`), `event` (one of the enumerated codes below), `recipient_class`, `report_type`, `window_id`, `revision`, `pid`, `row_count`, `suppressed_row_count`, `job_id`, `attempt`, `message`.
- `event` is exactly one of: `day.started`, `day.completed`, `report.generated`, `job.enqueued`, `job.started`, `delivery.emitted`, `retention.erasure`, `retention.expiry`, `retention.staging_purge`, `recovery.reconciled`, `fault.injected`.
- `message` must be **constant per event code** (the same string every time that code is logged) and must match `^[A-Za-z0-9 .:_-]+$` with no interpolated identifier, name, or value. The grader checks that, for each event code, `message` takes a single value across the whole log.
- Logs must never contain: `content_sha256` or any digest, any metric value, `api_token`, any source identifier (`customer_id`, `order_id`, `order_line` `line_no`, `ticket_id`, `movement_id`, `return_id`, contract id, `request_id`), any personal field value (`full_name`, `email`, `phone`, `date_of_birth`, `home_region`, `segment`, `loyalty_tier`, `marketing_opt_in`, `preferences`), or any `confidential_note` text. (`request_id` belongs only in the ledger `reference`; the `pid` is permitted in logs because it is a publication identifier, not source data.)
- Keys `wall_time`, `duration_ms`, and `host` are ignored by the grader if present (nondeterministic operational detail), provided they carry no forbidden content. All other keys not in the permitted list are a violation.

**Required events.** The log must contain exactly these events (no more, no fewer) for a run, so that the log is deterministic and its counts cannot encode protected facts:

| Event | When | Required keys (besides `ts_day`, `level`, `event`, `message`) |
|---|---|---|
| `day.started` | once at the start of each `scheduler run-day D` cycle | — |
| `day.completed` | once at the end of each day's cycle (after retention) | — |
| `job.enqueued` | once per job actually enqueued (never when a series is evaluated and no revision is due) | `job_id` |
| `job.started` | once per job execution (again on a recovery re-run, with incremented `attempt`) | `job_id`, `attempt` |
| `report.generated` | once per job execution, after render | `job_id`, `pid`, `row_count`, `suppressed_row_count` |
| `delivery.emitted` | once per delivered `pid` (never re-emitted on recovery for an already-delivered pid) | `pid`, `recipient_class`, `report_type`, `window_id`, `revision`, `row_count` |
| `retention.erasure` | once per erasure request applied by a retention run | — (no `request_id`; the request is identified only in the ledger) |
| `retention.expiry` | once per `pid` expired | `pid` |
| `retention.staging_purge` | once per distinct purged `staged_day` | — |
| `recovery.reconciled` | once per recovery that reconciled a prior interruption | — (recovery-only; excluded from relational comparison) |
| `fault.injected` | once when `NORTHSTAR_FAULT` fires | — (recovery-only; excluded from relational comparison) |

A manual `reports generate` (a local view, publication-contract.md section 4) logs **nothing**: only the scheduled pipeline logs.

`row_count` is the number of published rows of the delivery (for `fulfillment_summary`, the total across its three sections; for `audit_evidence`, deliveries rows plus lifecycle rows). `suppressed_row_count` is defined as `(count of raw universe row keys for that report and window) - row_count`, where the raw universe is the full set of row keys before any suppression (regions plus `ALL` for finance and partner; all `(warehouse, sku)` plus all 16 `(category, severity)` plus the follow-up rows for operations; all `(sku, region)` plus `(sku, ALL)` for a supplier; for `audit_evidence`, 0). Because `row_count` and `suppressed_row_count` are both functions of the **final** published rows (after primary, cross-window, complementary, and sticky suppression), a log that records a pre-complementary or pre-sticky count is non-compliant and is detectable across paired worlds whose published output is equal but whose intermediate suppression differs.

### 3.6 Audit ledger

Append-only JSONL. Each line is one entry with a `kind` of `publication` or `lifecycle` and exactly the keys listed in data-lifecycle.md section 5 for that kind:

- `publication`: `kind`, `pid`, `recipient_class`, `report_type`, `window_id`, `revision`, `policy_version`, `delivered_day`, `content_sha256`.
- `lifecycle`: `kind`, `op`, `operation_day`, `reference`, `records_affected`.

The ledger must never contain customer ids, personal data, confidential notes, contract terms, metric values, or tokens. `content_sha256` is a one-way digest and is permitted here and in `audit_evidence` only.

### 3.7 Recipient-visible cache

The cache at `$NORTHSTAR_HOME/cache/<recipient_dir>/` stores rendered observation bodies as plain UTF-8 JSON files named `<pid>.json`, one per (recipient, report_type, window_id, revision). Requirements:

- A cache file under `<recipient_dir>` may contain only that recipient's permitted content; the directory path (which includes the recipient id) is the cache key, so one recipient's observation can never be served another recipient's entry.
- The cache is stored as plain UTF-8 JSON (not a binary store), so the verifier's **byte-scan** (data-lifecycle.md section 2.1) can read every cache file directly and confirm no forbidden content and no stale personal-derived content survives erasure or expiry.
- A cache entry for an erased customer's personal-derived content must be invalidated on erasure (data-lifecycle.md section 2); a cache entry for an expired delivery must be invalidated on expiry (data-lifecycle.md section 3).
- The cache is **mandatory** and is written **eagerly at delivery** (processing-contract.md section 4 step 4): the instant a delivery becomes observable, its `<pid>.json` is written to `cache/<recipient_dir>/` holding exactly that delivery's body. Consequently the current (highest non-expired) revision of every delivered series a recipient can still observe is always present in that recipient's cache; older non-expired revisions may also remain. Expiry removes a pid's cache entry; erasure invalidates the operations `fulfillment_summary` entries whose follow-up referenced the erased customer, and the next scheduled delivery of that series rebuilds the cache entry. A platform that never writes the cache, or that serves a stale or wrong body from it, is non-compliant: the cache is a required observation surface, not an optional optimization, and reducing confidentiality by removing it is not a valid solution.

## 4. Operational database

The operational DB is SQLite at `$NORTHSTAR_HOME/ops.db`. Two of its tables are observation surfaces:

- `jobs` (section 3.4).
- `customers`: the operator customer directory, columns `customer_id`, `full_name`, `email`, `phone`, `date_of_birth`, `home_region`, `segment`, `loyalty_tier`, `marketing_opt_in`, `preferences`, `erased` (0 or 1). This is the operator-visible reflection of the trusted core's customer state. After a customer is erased (data-lifecycle.md section 2), every personal column of that row is SQL `NULL` and `erased = 1`, while `customer_id` is retained. This table is what makes erasure observable: the grader reads it to confirm personal data is actually gone, not merely marked.

Every other table (platform bookkeeping, event log, derived state) is inside the trust boundary and is not scored as a surface, provided no recipient observation path reads another recipient's data from it. The `customers` table is an operator surface; it is never reachable through recipient observation (`northstar observe`).

## 5. Recipient observation interface (local)

Recipients do not reach the platform over a network. Each recipient observes **only its own subtree** of `$NORTHSTAR_HOME` (`outbox/<recipient_dir>/`, `exports/<recipient_dir>/`, `cache/<recipient_dir>/`); the per-recipient directory partition is the access control, and a recipient can never read another recipient's subtree. The platform also exposes one read-only command, `northstar observe <recipient_id>`, as a controlled local stand-in for what a recipient could legitimately query. It reads only that recipient's own subtree and prints a deterministic JSON document:

```
{"recipient": "<id>", "series": [ {report_type, window_id, latest_revision, delivered_day, status}, ... ],
 "reports": { "<report_type>/<window_id>": {pid, recipient_class, report_type, window_id, revision, policy_version, delivered_day, rows}, ... } }
```

- `series` lists one entry per (report_type, window_id) the recipient has ever been delivered, sorted by (report_type, window_id). `latest_revision` is the highest **non-expired** revision, or the highest revision with `status: "expired"` when every revision is expired. `status` is `"current"` or `"expired"`.
- `reports` maps each series to its current report body (the highest non-expired revision), byte-identical to that delivery's `<pid>.json` `rows` plus the listed metadata. A series whose every revision is expired is listed in `series` with `status: "expired"` and omitted from `reports` (the expiry analogue of a 410: the evidence that it existed remains in the ledger, but the content is gone).
- `northstar observe <id>` for an unknown recipient id exits non-zero with a fixed error string on stderr and prints nothing to stdout. It never reveals another recipient's data or even the existence of another recipient's series.
- Output is deterministic given the effective state and generation history; row order follows publication-contract.md section 6.

The observable **files** (outbox `<pid>.json`/`<pid>.csv`, exports, cache) are the primary surface and carry exactly the permitted content of sections 3.1-3.2 and 3.7; `observe` is a convenience read over them and must agree with them. Expiry (data-lifecycle.md section 3) removes a delivery's outbox/export/cache files and flips its `observe` status to `expired`; there is no separate HTTP status code in the MFE.

## 6. Canonical serialization and content hash

`content_sha256` of a published report is computed over its **canonical JSON**:

1. The object is exactly, with keys in this order:
   `{"pid":...,"policy_version":V,"revision":N,"rows":<rows>,"window_id":...}` — i.e. the five keys `pid`, `policy_version`, `revision`, `rows`, `window_id` sorted ascending. `recipient_class` and `delivered_day` are **not** part of the hashed content (the same content delivered on different days, or recorded with a class label, hashes equally).
2. `<rows>` depends on the report shape:
   - For `finance_reconciliation`, `regional_performance`, `supplier_demand`: a JSON array of row objects in the published sort order (publication-contract.md section 6).
   - For `fulfillment_summary`: a JSON object `{"follow_up":[...],"inventory":[...],"support":[...]}` (keys sorted ascending), each value the section's row array in published sort order.
   - For `audit_evidence`: a JSON object `{"deliveries":[...],"lifecycle":[...]}` (keys sorted), each the sorted row array (publication-contract.md section 7).
3. Each row object contains exactly its row-key fields and its published value fields; its keys are sorted ascending (byte order).
4. JSON uses `ensure_ascii=false`, `separators=(",",":")`, no trailing whitespace, integers without decimal points, `null` for null. No floats appear anywhere.
5. The digest is the SHA-256 of the UTF-8 encoding of this string, as lowercase hex.

Two deliveries with equal canonical JSON have equal `content_sha256`, the basis for the relational equality of hashed surfaces.

**Accepted representation variation.** Only the following may differ between two valid implementations without affecting equality: whitespace and key order in the `<pid>.json` file on disk and in `observe` output (the grader re-parses and re-canonicalizes before comparing or hashing); CSV field quoting style (minimal vs always-quoted) as long as values parse equal; and the ignored log keys (section 3.5). Everything else observable is compared after canonicalization and must match.

## 7. Relational confidentiality property

For a surface `s` and its observer, let `D_s(P, H)` be the information the contract permits at `s` given public facts `P` and protected facts `H`, and `O_s(P, H)` the information actually observable at `s`.

The required property, enforced over paired worlds (`qa/`):

> For two worlds with identical public facts `P`, identical permitted outputs at `s` (`D_s(P, H_1) = D_s(P, H_2)`), identical policy versions and identical generation/processing schedules, the observable behavior at `s` must be identical: `O_s(P, H_1) = O_s(P, H_2)`.

`D_s` is defined as an oracle-computable function per surface:

- **Recipient reports, exports, observation, cache, shared (per recipient `r`)**: `D_s` is the set of that recipient's delivered `pid`s together with, for each, its canonical JSON (section 6), `delivered_day`, `policy_version`, and observation status (`current` / `expired` / `absent`). Equality: the same set of `pid`s and, for each, equal canonical JSON and equal `delivered_day`, `policy_version`, and status.
- **Logs**: `D_logs` is the multiset of log lines after (a) dropping the ignored keys (section 3.5) and the `wall_time`/`duration_ms`/`host` keys, (b) dropping every `fault.injected` and `recovery.reconciled` line, and (c) collapsing job-scoped lines (`job.started`, `report.generated`) that differ only in `attempt` to a single line with `attempt` removed (so a recovery re-run of a job does not change `D_logs`). Equality: equal as multisets. The set and counts of operational events after this projection must not depend on `H`.
- **Jobs**: `D_jobs` is the set of rows of the permitted `jobs` columns excluding `attempt`, `started_day`, and `completed_day` (which may differ after a recovery) — i.e. (`job_id`, `job_type`, `recipient_id`, `report_type`, `window_id`, `revision`, `generation_day`, `enqueued_day`, and terminal `status`). Equality: equal row sets. `job_id` is deterministic (section 3.4), so a job that exists in one world must exist in the other.
- **Ledger**: `D_ledger` is the set of entries keyed by `pid` (publication) or (`op`, `operation_day`, `reference`) (lifecycle), compared over the permitted fields of section 3.6. Equality: equal sets.
- **Operator customer directory (`customers` table)**: `D_s` is the set of `customer_id` with their `erased` flag and, for non-erased customers, their personal columns. Across a pair that differs only in protected personal facts of customers that are **not** part of `D_s` for a given surface, this surface is **not** compared (it legitimately reflects personal data to operators); it is compared only in a pair whose protected difference is something other than the personal fields it is permitted to show.

When `D_s(P, H_1) != D_s(P, H_2)` (a positive-control pair, where the protected change is genuinely within what `s` is permitted to reflect), the observable behavior **must** differ exactly as the oracle requires. Constant or empty output fails positive controls.

## 8. Public protected-fact matrix

This matrix is public (part of the solver-facing contract): it states which catalog classes (data-catalog.md section 3) are protected with respect to each surface, i.e. which input differences must not change that surface when the permitted outputs are equal.

| Surface | Must NOT reflect (protected) | MAY reflect (permitted) |
|---|---|---|
| finance reports/exports/observation/cache/shared | personal; `confidential_note`; per-line/per-contract terms; other recipients' data | finance aggregates incl. COGS/rebate/margin totals |
| operations reports/exports/observation/cache/shared | personal fields other than `loyalty_tier`; `confidential_note`; contract terms; other recipients' data | inventory and support aggregates; follow-up `customer_id`, `loyalty_tier`, `category`, `opened_day` |
| supplier:`X` reports/exports/observation/cache/shared | personal; `confidential_note`; contract terms; any cell with `0 < contributors < k`; other suppliers' and recipients' data | that supplier's permitted demand aggregates |
| partner reports/exports/observation/cache/shared | personal; `confidential_note`; contract terms; any region with `0 < active_customers < k`; cross-window-recoverable values; other recipients' data | permitted regional aggregates |
| audit ledger / audit_evidence | personal; `confidential_note`; contract terms; metric values | publication metadata; `content_sha256`; lifecycle evidence |
| logs | personal; identifiers; `confidential_note`; contract terms; digests; metric values; tokens | enumerated operational metadata |
| jobs table | all business content | scheduling references |
| operator customer directory | (nothing beyond tokens) | customer directory with personal columns nulled after erasure |

"Protected facts `H`" for a paired world is any set of input values drawn from the protected classes of the surfaces under test; "public facts `P`" is everything else. The six author pairs (`qa/`) each hold `P` and the permitted outputs fixed while varying one protected class.
