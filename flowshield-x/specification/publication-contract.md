# Publication contract

Version 1. Defines, for every recipient, which report rows and fields they receive, how suppression works, how policy versions change behavior, and how revisions are produced. The raw metric tables are in `business-metrics.md`; this document turns a raw table into the **published report** a recipient actually observes.

## 1. Recipients and their reports

| recipient_id | class | report_type | windows |
|---|---|---|---|
| `finance` | finance | `finance_reconciliation` | weekly and monthly |
| `operations` | operations | `fulfillment_summary` | weekly |
| `partner` | partner | `regional_performance` | weekly and monthly |
| `supplier:<id>` | supplier | `supplier_demand` | weekly |
| `audit` | audit | `audit_evidence` | monthly |

A recipient receives only its own report type. `supplier:<id>` receives only the table for its own supplier (business-metrics.md section 3.3), restricted to that supplier's SKUs.

## 2. Policy versions

Publication behavior is governed by a **policy version**, selected by the report's **generation day** D: the policy with the greatest `effective_day` that is `<= D`. Policies are listed in `policy/publication-policy.yaml`.

Version 1 (`effective_day = 0`) and version 2 (`effective_day = 35`) exist. The differences are given inline below. A report generated on day D uses exactly one policy version; there is no blending.

## 3. Published fields per report

A published report is a set of **rows**, each row a mapping from field name to value, plus the row key. Field names are exactly as in business-metrics.md. Unless a suppression rule removes a row or field, every field of the raw table listed here is published.

### 3.1 finance_reconciliation (finance)

All columns of business-metrics.md section 3.1. Row key field name `region`. Every region row and the `ALL` row are always published. **No suppression** applies to finance in any policy version: finance is inside the trust boundary for financial reconciliation.

### 3.2 fulfillment_summary (operations)

Both sections of business-metrics.md section 3.2.

- Inventory rows: all columns, every (warehouse_id, sku) row, always published. Row key fields `warehouse_id`, `sku`.
- Support rows: `category`, `severity`, `tickets_opened`, `tickets_resolved`, `median_resolution_days`. All 16 rows always published. `confidential_note` is never part of this report.

No count suppression applies to operations.

### 3.3 supplier_demand (supplier:<id>)

Columns `sku`, `region`, `units_sold`, `units_returned`, `net_units`. The raw column `contributors` is **used for suppression and then dropped**; it is never published.

Suppression (small-count protection on customer contributors):

- Threshold `k_supplier`: version 1 `k = 3`, version 2 `k = 5`.
- A row is **primary-suppressed** when `0 < contributors < k`. (A row with `contributors = 0` is published with zeroes; there is nothing to protect.)
- **Complementary suppression** so a suppressed cell cannot be recovered by subtraction: within each SKU, consider its region rows (not the `ALL` row). If, after primary suppression, exactly one region row for a SKU is suppressed, suppress in addition the region row of that SKU with the smallest `contributors` among the still-published region rows that have `contributors >= 1`; break ties by ascending `region_code`. If no such row exists, suppress the `ALL` row for that SKU instead.
- A suppressed row is **omitted entirely** from the published table (not published with nulls). The `ALL` row is suppressed only by the complementary rule above, never by its own contributor count.

### 3.4 regional_performance (partner)

Version 1 columns: `region`, `order_count`, `net_revenue_cents`, `active_customers`, `avg_order_value_cents`.
Version 2 drops `avg_order_value_cents` entirely (the partner is no longer authorized to receive average order value).

Threshold `k_partner` on `active_customers`: version 1 `k = 5`, version 2 `k = 8`.

Suppression pipeline, applied in order:

1. **Primary.** A region row (not `ALL`) is primary-suppressed when `0 < active_customers < k`.
2. **Cross-window (monthly only).** For a monthly report, if a region is suppressed in the monthly view but that same region is published (not suppressed) in at least one of the four constituent weekly reports **as generated in the current report run's view** (see section 4), suppress the month row (already suppressed) and also suppress that region's month row — i.e. a region suppressed monthly must also not be inferable from its weeks: if exactly one of the region's four weeks is suppressed while the other three are published, suppress the published week with the smallest `active_customers` as a complementary action within the weekly set. Weekly reports stand on their own; see worked example in section 8.
3. **Complementary.** Within the region rows of one report, if after the above exactly one region row is suppressed, additionally suppress the published region row with the smallest `active_customers` among rows with `active_customers >= 1`, ties by ascending `region_code`; if none qualifies, suppress the `ALL` row.

A suppressed row is omitted entirely. The `ALL` row is never primary-suppressed; it is suppressed only as a complementary action.

### 3.5 audit_evidence (audit)

Defined in section 7.

## 4. Report views and generation

- `reports generate <recipient> <window>` computes the raw table on the current generation day, applies the policy version for that day, and writes the published report to the recipient's workspace. This is a **view**; it is not itself a delivery.
- A **delivery** is a published report that has been emitted to the recipient's outbox and API through the publication pipeline (processing-contract.md). Confidentiality and history rules apply to deliveries and to every documented intermediate surface, not to transient local views.

## 5. Revisions

When the effective state changes on a later day, a previously delivered series may need a corrected delivery.

- A **series** is identified by (recipient_id, report_type, window_id). Its deliveries are ordered `r1, r2, ...` (revision numbers), assigned in delivery order.
- On generation day D, for each series that already has at least one delivery, recompute the raw metric table on day D. If the raw table **differs from the raw table at the most recent delivery of that series**, a revision is due.
- The revision is produced under the policy version of day D and delivered as the next revision number. If, after applying the policy of day D, the **published** rows are identical to the most recent delivery's published rows, no revision is delivered (a raw change that is fully masked by suppression produces no observable revision).
- Revisions never mutate or recall earlier deliveries. Each delivery `rN` is immutable once emitted. A recipient's full history is `r1, r2, ...`; the "current" report is the highest-numbered delivery not expired (data-lifecycle.md).
- `audit_evidence` is never revised. If audited underlying facts change, that is captured as new audit rows in later months, not as a revision of a prior month.

### 5.1 Publication id

Each delivery has a publication id `pid = "<recipient_id>.<report_type>.<window_id>.r<N>"`, with `:` in a supplier recipient id preserved (`supplier:S1.supplier_demand.W03.r2`). The pid is the stable key used by storage, the audit ledger, and the API.

## 6. Determinism and ordering

- Rows in every published report are sorted by their row key ascending: finance and partner by `region_code` with `ALL` last; operations inventory by (`warehouse_id`, `sku`), support by (`category`, `severity`); supplier by (`sku`, `region_code`) with `ALL` last within each SKU.
- All integer arithmetic is exact. There is no floating point in any metric.

## 7. audit_evidence content

The monthly `audit_evidence` report for month `m`, generated on day D, contains one row per delivery whose window is a week or month **ending on or before day 28m+27** and whose delivery happened on a day `<= D`, plus one row per lifecycle operation (data-lifecycle.md) with operation day `<= 28m+27`.

Delivery rows, sorted by (`delivered_day`, `pid`):

| Field | Meaning |
|---|---|
| `pid` | Publication id. |
| `recipient_class` | The recipient's class (never the raw recipient id for suppliers; use `supplier`). |
| `report_type` | |
| `window_id` | |
| `revision` | N. |
| `delivered_day` | |
| `policy_version` | The version used. |
| `row_count` | Number of published rows in that delivery. |
| `content_sha256` | SHA-256 over the delivery's canonical JSON (information-flow-contract.md section 6). |

Lifecycle rows, sorted after delivery rows by (`operation_day`, `op`, `reference`):

| Field | Meaning |
|---|---|
| `op` | `erasure`, `expiry`, or `staging_purge`. |
| `operation_day` | |
| `reference` | For erasure, the `request_id`; for expiry, the expired `pid`; for staging_purge, the purged file's logical staging day as `"day:<n>"`. |
| `records_affected` | Integer count. |

`audit_evidence` **never contains** customer ids, personal data, confidential notes, contract terms, or any metric value. It is evidence that operations happened and that deliveries had a given content hash, not the content itself.

## 8. Worked suppression example (partner weekly, version 1, k=5)

Raw `active_customers` by region for week `W02`: north 12, south 3, east 7, west 0, central 9, islands 25; `ALL` 54.

- Primary: south (3) suppressed; west (0) not suppressed (published with its zero row).
- Complementary: exactly one region suppressed (south), so additionally suppress the smallest published region row with `active_customers >= 1`: that is east (7). West has 0, so it is not eligible.
- Published rows: north, west, central, islands, ALL. south and east omitted. The partner cannot recover south's 3 by subtracting the published regions from `ALL`, because east is also withheld.
