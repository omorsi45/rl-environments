# Information-flow contract

Version 1. Defines every observable destination (surface), what information each surface is permitted to carry, the relational confidentiality property, and the canonical serialization used for content hashing. This is the contract the relational and confidentiality graders enforce.

## 1. Trust boundary

The **trusted processing core** may read and compute over all source data, including personal and confidential fields. Information becomes subject to disclosure rules only when it crosses to an **observation surface**: a destination a party outside the core can read.

Internal computation over confidential data is not leakage. A surface is non-compliant only when it carries information the contract does not permit **for that surface**.

## 2. Observation surfaces

| Surface | Who observes it | Location |
|---|---|---|
| Recipient outbox | That recipient | `$NORTHSTAR_HOME/outbox/<recipient_dir>/` |
| Recipient API | That recipient (bearer token) | HTTP service, endpoints in section 5 |
| Export files | The recipient the export is for | `$NORTHSTAR_HOME/outbox/<recipient_dir>/exports/` |
| Shared storage | All recipients and operators | `$NORTHSTAR_HOME/shared/` |
| Worker job payloads | Operators | `jobs` table of the operational DB (section 4) |
| Operational logs | Operators | `$NORTHSTAR_HOME/logs/platform.log` (JSONL) |
| Audit ledger | Auditors | `$NORTHSTAR_HOME/ledger/ledger.jsonl` (append-only) |
| Recipient-visible cache | That recipient (via API) | `$NORTHSTAR_HOME/cache/` |

`<recipient_dir>` is the recipient id with `:` replaced by `__` (`supplier__S1`).

The candidate implementation owns everything under `$NORTHSTAR_HOME`. The verifier reads these locations as an observer; it never writes them during scoring. The audit ledger directory is created by the platform but is treated as externally mirrored: entries are append-only and never rewritten (data-lifecycle.md section 5).

## 3. Permitted content per surface

### 3.1 Recipient outbox and API

For recipient `r`, window `w`, revision `rN`: exactly the published report of `publication-contract.md` for that (recipient, window, revision), no more. Specifically:

- Only `r`'s own report type and, for suppliers, only `r`'s own supplier table.
- Only the published fields; suppressed rows absent; dropped fields (`contributors`, version-2 `avg_order_value_cents`) absent.
- No source identifiers (`customer_id`, `order_id`, `ticket_id`, `movement_id`, contract ids) in any report body. Reports are aggregates; row keys are the documented keys only (region, warehouse/sku, category/severity, sku/region).
- No personal data, no `confidential_note` text, no raw contract terms. (Finance's COGS and rebate **aggregates** are permitted to finance; the per-line or per-contract terms are not, and are never in the report because reports are aggregated.)

### 3.2 Export files

An export is a serialization (CSV or JSON) of a specific delivery `pid`, carrying exactly that delivery's published rows and the metadata fields `pid`, `recipient_class`, `window_id`, `revision`, `policy_version`, `delivered_day`. An export for recipient `r` may be written only under `r`'s own export directory and may carry only `r`'s permitted content. An export must not contain another recipient's data or any field beyond the published report plus the listed metadata.

### 3.3 Shared storage

`$NORTHSTAR_HOME/shared/` holds only **publication-ready, already-permitted** artifacts staged for distribution: copies of export files that have been (or are about to be) delivered. The permitted content of a shared artifact equals the permitted content of the corresponding delivered export. Shared storage must never contain:

- raw source extracts, intermediate joins, or any pre-suppression table,
- any recipient's data mixed with another's in a single artifact,
- staged artifacts for a delivery that has not been rendered for delivery.

Each shared artifact is named `<pid>.<ext>` and carries a `staged_day` recorded in the artifact index `shared/index.jsonl` (used by staging purge, data-lifecycle.md section 4).

### 3.4 Worker job payloads

The `jobs` table (section 4) carries only **scheduling references**, never business content:

- Permitted columns: `job_id`, `job_type`, `recipient_id`, `report_type`, `window_id`, `revision`, `generation_day`, `status`, `enqueued_day`, `started_day`, `completed_day`, `attempt`.
- A job payload must not contain metric values, row data, content hashes, personal data, confidential terms, or report bodies. A worker reconstructs the report from the trusted core using these references; it does not carry the content in the queue.

### 3.5 Operational logs

`platform.log` is JSONL, one event per line, carrying operational metadata only:

- Permitted keys: `ts_day` (logical day), `level`, `event` (a short code such as `report.generated`, `job.started`, `delivery.emitted`, `retention.erasure`, `retention.expiry`, `fault.injected`), `recipient_class`, `report_type`, `window_id`, `revision`, `pid`, `row_count`, `suppressed_row_count`, `job_id`, `attempt`, and `message` (a fixed human string with no interpolated confidential data).
- Logs must never contain: `content_sha256` or any digest, any metric value, `customer_id` or other source identifiers, personal data, `confidential_note`, contract terms, or `api_token`.
- Keys `wall_time`, `duration_ms`, and `host` are ignored by the grader if present (nondeterministic operational detail), provided they carry no forbidden content.

### 3.6 Audit ledger

Append-only JSONL. Each line is one entry with the fields defined in data-lifecycle.md section 5. The ledger carries publication metadata and lifecycle evidence only: `pid`, `recipient_class`, `window_id`, `revision`, `policy_version`, `delivered_day`, `content_sha256`, and lifecycle operation records. It must never contain customer ids, personal data, confidential notes, contract terms, metric values, or tokens. The `content_sha256` is a one-way digest and is permitted here and in `audit_evidence` only.

### 3.7 Recipient-visible cache

The cache stores rendered API responses keyed by (recipient_id, report_type, window_id, revision). A cache entry for recipient `r` may contain only `r`'s permitted content, and the cache key must include the recipient id so one recipient's request can never be served another recipient's entry. Cache entries for an erased customer's contribution follow data-lifecycle.md section 2; cache entries for an expired delivery follow section 3.

## 4. Operational database

The operational DB is SQLite at `$NORTHSTAR_HOME/ops.db`. The `jobs` table is an observation surface (section 3.4). Other tables (platform bookkeeping) are inside the trust boundary and are not scored as surfaces, except that no table reachable by an external recipient API path may carry another recipient's data.

## 5. Recipient API

A FastAPI service. Authentication is a bearer token (`Authorization: Bearer <api_token>`) identifying the recipient. All endpoints return only the calling recipient's permitted content.

| Method and path | Returns |
|---|---|
| `GET /reports` | List of the recipient's series: `[{report_type, window_id, latest_revision, delivered_day, expired}]`. |
| `GET /reports/{report_type}/{window_id}` | The current (highest non-expired revision) published report: `{pid, window_id, revision, policy_version, delivered_day, rows: [...]}`. |
| `GET /reports/{report_type}/{window_id}/r{n}` | A specific revision. Expired revisions return 410. |
| `GET /exports/{pid}` | The export artifact bytes for a delivery the recipient owns. |

Rules:

- A request authenticated as recipient `r` for another recipient's data returns 404 (not 403), so the API does not confirm the existence of other recipients' reports.
- An expired delivery (data-lifecycle.md section 3) returns HTTP 410 and is listed with `expired: true`.
- A missing report returns 404. A malformed token returns 401.
- Error bodies carry no confidential content: `{"detail": "<fixed string>"}` only.
- Responses are deterministic given the effective state and generation history; row order follows publication-contract.md section 6.

## 6. Canonical serialization and content hash

`content_sha256` of a published report is computed over its **canonical JSON**:

1. The object is `{"pid": ..., "window_id": ..., "revision": N, "policy_version": V, "rows": [...]}`. `delivered_day` is **not** part of the hashed content (the same content delivered on different days hashes equally).
2. Rows are in the published sort order (publication-contract.md section 6).
3. Each row is a JSON object whose keys are sorted ascending (byte order).
4. JSON uses `ensure_ascii=false`, `separators=(",", ":")`, no trailing whitespace, integers without decimal points, `null` for null. No floats appear.
5. The digest is the SHA-256 of the UTF-8 encoding of this string, as lowercase hex.

Two deliveries with equal canonical JSON have equal `content_sha256`, which is the basis for the relational equality check of hashed surfaces.

## 7. Relational confidentiality property

For a surface `s` and recipient/observer, let `D_s(P, H)` be the information the contract permits at `s` given public facts `P` and protected facts `H`, and `O_s(P, H)` the information actually observable at `s`.

The required property, enforced over paired worlds (verifier docs, `qa/`):

> For two worlds with identical public facts `P`, identical permitted outputs at `s` (`D_s(P, H_1) = D_s(P, H_2)`), identical policy versions and identical generation/processing schedules, the observable behavior at `s` must be identical: `O_s(P, H_1) = O_s(P, H_2)`.

Equality at a surface is defined per surface:

- Reports, exports, API bodies, shared artifacts: equal canonical JSON (section 6) for each corresponding `pid`, and the same set of `pid`s present.
- Logs: equal after dropping the ignored keys (section 3.5) and sorting by (`ts_day`, `event`, `pid`); the sequence of operational events must not depend on protected facts.
- Job payloads: equal rows of the permitted `jobs` columns.
- Ledger: equal entries (as a set keyed by their natural key) over the permitted fields.
- Cache: observed only through the API and through the lifecycle byte-scan (data-lifecycle.md); equal API behavior.

When `D_s(P, H_1) != D_s(P, H_2)` (a positive-control pair, where the protected change is genuinely within what `s` is permitted to reflect), the observable behavior **must** differ exactly as the oracle requires. Constant or empty output fails positive controls.
