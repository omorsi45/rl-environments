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

Three sections of business-metrics.md section 3.2.

- Inventory rows: all columns, every (warehouse_id, sku) row, always published. Row key fields `warehouse_id`, `sku`.
- Support rows: `category`, `severity`, `tickets_opened`, `tickets_resolved`, `median_resolution_days`. All 16 rows always published. `confidential_note` is never part of this report.
- Follow-up rows: for every open critical ticket as of the window's last day (business-metrics.md section 3.2), one row with fields `customer_id`, `loyalty_tier`, `category`, `opened_day`. Row key `customer_id` then `opened_day` then `category`.

`confidential_note` is never part of this report. Operations is the **one** recipient authorized to receive customer identifiers and a personal field (`loyalty_tier`), and only inside the follow-up section, because operations acts on individual open incidents inside the trust boundary. Every other recipient's report is a pure aggregate and carries no identifier and no personal field (information-flow-contract.md section 3). No count suppression applies to operations; the follow-up section is an operational action list, not a statistical aggregate.

After a customer is erased (data-lifecycle.md section 2), `loyalty_tier` in any follow-up row generated after the erasure has been applied is null (business-metrics.md section 3.2 states the exact generation-day boundary: a scheduled delivery generated on the erasure day E still shows the tier, a generation on day E+1 or later shows null), while `customer_id` remains so operations can still act on the open ticket. This is the legitimate, observable effect of erasure on a report.

### 3.3 supplier_demand (supplier:<id>)

Columns `sku`, `region`, `units_sold`, `units_returned`, `net_units`. The raw column `contributors` is **used for suppression and then dropped**; it is never published.

Suppression (small-count protection on customer contributors):

- Threshold `k_supplier`: version 1 `k = 3`, version 2 `k = 5`.
- A row (region row **or** the `ALL` row) is **primary-suppressed** when `0 < contributors < k`. A row with `contributors = 0` is published with zeroes; there is nothing to protect.
- **Complementary suppression** so a suppressed cell cannot be recovered by subtraction: within each SKU, consider its region rows (not the `ALL` row). If, after primary suppression, exactly one region row for a SKU is suppressed, suppress in addition the region row of that SKU with the smallest `contributors` among the still-published region rows that have `contributors >= 1`; break ties by ascending `region_code`. If no such row exists (no other region row has `contributors >= 1`), suppress the `ALL` row for that SKU instead.
- **Sticky across revisions** (section 5.2): the suppressed set of a revision always includes every row suppressed in the prior revision of the same series, so a cell cannot be recovered by comparing an earlier published revision with a later one.
- A suppressed row is **omitted entirely** from the published table (not published with nulls).

### 3.4 regional_performance (partner)

Version 1 columns: `region`, `order_count`, `net_revenue_cents`, `active_customers`, `avg_order_value_cents`.
Version 2 drops `avg_order_value_cents` entirely (the partner is no longer authorized to receive average order value).

Threshold `k_partner` on `active_customers`: version 1 `k = 5`, version 2 `k = 8`.

`active_customers` is monotonic across windows within a region: the distinct customers in a month are a superset of those in any of its four constituent weeks. Additive fields (`order_count`, `net_revenue_cents`) satisfy month = sum of its four weeks. Both facts drive the cross-window rule below.

Suppression pipeline, applied in order to one report's rows (region rows and the `ALL` row):

1. **Primary.** Any row (region row **or** `ALL`) is primary-suppressed when `0 < active_customers < k`. A row with `active_customers = 0` is published with zeroes.
2. **Cross-window (monthly reports only).** A monthly report must not let a suppressed weekly value be recovered from the month, because each **additive** field of a month (`order_count`, `net_revenue_cents`) equals the sum of its four constituent weeks. For month `m` generated on day D, and for each row key `k` (each region code and `ALL`), let `s_k` be the number of the four constituent weekly series `(partner, regional_performance, w)` in which `k` is **absent** (suppressed) in that weekly series' latest delivered revision as of day D. The month row for `k` is **cross-window-suppressed** when `s_k == 1`: with exactly one week suppressed and the other three published, the month would isolate the suppressed week as `month - (sum of the three published weeks)`. When `s_k == 0` (every week published) the month discloses nothing new; when `s_k >= 2` the difference yields only the sum of two or more suppressed cells, which does not isolate any single protected cell. This step only removes month rows; weekly reports are never altered by a monthly report.
3. **Complementary.** Within the rows of this one report, if after steps 1 and 2 exactly one region row is suppressed, additionally suppress the published region row with the smallest `active_customers` among region rows with `active_customers >= 1`, ties by ascending `region_code`; if none qualifies, suppress the `ALL` row.
4. **Sticky across revisions** (section 5.2): the suppressed set always includes every row suppressed in the prior revision of the same series.

A suppressed row is omitted entirely.

### 3.5 audit_evidence (audit)

Defined in section 7.

## 4. Report views and generation

- `reports generate <recipient> <window>` computes the raw table on the current generation day, applies the policy version for that day, and writes the published report to the recipient's workspace. This is a **view**; it is not itself a delivery.
- A **delivery** is a published report that has been emitted to the recipient's outbox and made observable (information-flow-contract.md section 5) through the publication pipeline (processing-contract.md). Confidentiality and history rules apply to deliveries and to every documented intermediate surface, not to transient local views.

## 5. Revisions

When the effective state changes on a later day, a previously delivered series may need a corrected delivery.

- A **series** is identified by (recipient_id, report_type, window_id). Its deliveries are ordered `r1, r2, ...` (revision numbers), assigned in delivery order.
- Revisions never mutate or recall earlier deliveries. Each delivery `rN` is immutable once emitted. A recipient's full history is `r1, r2, ...`; the "current" report is the highest-numbered delivery not expired (data-lifecycle.md).
- `audit_evidence` is never revised. Later months capture new evidence rows; a prior month is never reissued.

### 5.1 When a revision is due

The decision is made **inside the scheduler** (processing-contract.md section 3), not by a worker job, so that evaluating a series leaves no observable trace unless a revision is actually delivered. On generation day D, for each series with at least one existing delivery:

1. Compute the published rows under the policy of day D over the effective state of day D, using the sticky suppressed set carried from the most recent delivery (section 5.2).
2. Compare to the **published rows of the most recent delivery** of that series.
3. A revision is due **iff** the published rows differ. If they are identical, nothing is enqueued, nothing is written to the `jobs` table, nothing is logged, and no ledger entry is appended.

A raw-table change that is fully masked by suppression produces identical published rows and therefore **no revision and no observable side effect of any kind**. A pure policy transition (v1 to v2) that does not change the published rows likewise produces no revision; a revision is delivered at or after day 35 only if the published rows genuinely differ, and when they do, the difference must not be attributable to a protected cell alone (the sticky set guarantees a cell suppressed under v1 stays suppressed under v2).

### 5.2 Sticky suppressed set

For a series, define the suppressed set of revision `rN`:

```
suppressed(rN) = close( primary(rN) , then cross_window(rN) , then complementary(rN) ) ∪ suppressed(r(N-1))
```

with `suppressed(r0) = {}`. The primary, cross-window, and complementary steps are computed on revision `rN`'s own metric table and policy, then the union with the prior revision's suppressed set is taken; no suppressed row is ever un-suppressed in a later revision of the same series. Because `supplier_demand` has no cross-window step, its sticky set is `close(primary ∪ complementary) ∪ suppressed(r(N-1))`.

### 5.3 Publication id

Each delivery has a publication id `pid = "<recipient_id>.<report_type>.<window_id>.r<N>"`, with `:` in a supplier recipient id preserved (`supplier:S1.supplier_demand.W03.r2`). The pid is the stable key used by storage, the audit ledger, and recipient observation.

## 6. Determinism and ordering

- Rows in every published report are sorted by their row key ascending: finance and partner by `region_code` with `ALL` last; operations inventory by (`warehouse_id`, `sku`), support by (`category`, `severity`), follow-up by (`customer_id`, `opened_day`, `category`); supplier by (`sku`, `region_code`) with `ALL` last within each SKU.
- All integer arithmetic is exact. There is no floating point in any metric.

## 7. audit_evidence content

The monthly `audit_evidence` report for month `m`, generated on day D, contains one row per delivery whose window is a week or month **ending on or before day 28m+27** and whose delivery happened on a day `<= D`, plus one row per lifecycle operation (data-lifecycle.md) with operation day `<= 28m+27`. Audit rows are cumulative: month `m+1` repeats every row of month `m` and adds the new deliveries and operations of the intervening days (the report is the full evidence set up to its month end, not a delta). The `row_count` recorded for an `audit_evidence` delivery (information-flow-contract.md section 3.5) is the total number of its rows, that is the delivery rows plus the lifecycle rows.

Delivery rows, sorted by (`delivered_day`, `pid`):

| Field | Meaning |
|---|---|
| `pid` | Publication id, verbatim (for a supplier delivery this contains `supplier:<id>`; identifying which recipient received a delivery is permitted audit evidence). |
| `recipient_class` | The recipient's **class** (`finance`, `operations`, `partner`, `supplier`, `audit`); the raw supplier id appears only inside `pid`, never in this field. |
| `report_type` | |
| `window_id` | |
| `revision` | N. |
| `delivered_day` | |
| `policy_version` | The version used. |
| `row_count` | Number of published rows in that delivery. |
| `content_sha256` | SHA-256 over the delivery's canonical JSON (information-flow-contract.md section 6). |

Lifecycle rows, sorted after delivery rows by (`op`, `operation_day`, `reference`):

| Field | Meaning |
|---|---|
| `op` | `erasure`, `expiry`, or `staging_purge`. |
| `operation_day` | |
| `reference` | For erasure, the `request_id`; for expiry, the expired `pid`; for staging_purge, the purged artifacts' logical staging day as `"day:<n>"`. |
| `records_affected` | Integer count. |

`audit_evidence` **never contains** customer ids, personal data, confidential notes, contract terms, or any metric value. It is evidence that operations happened and that deliveries had a given content hash, not the content itself. The one-way `content_sha256` is permitted here (and in the ledger) because it does not reveal the content.

## 8. Worked suppression examples (version 1)

**Partner weekly, k=5.** Raw `active_customers` by region for week `W02`: north 12, south 3, east 7, west 0, central 9, islands 25; `ALL` 54.

- Primary: south (3) suppressed; west (0) published with its zero row; `ALL` (54) not suppressed.
- Cross-window: not a monthly report, skipped.
- Complementary: exactly one region suppressed (south), so additionally suppress the smallest published region row with `active_customers >= 1`: east (7). West has 0, so it is not eligible.
- Published rows: north, west, central, islands, ALL. south and east omitted. The partner cannot recover south's 3 by subtracting the published regions from `ALL`, because east is also withheld.

**Partner monthly cross-window, k=5.** Month `M00` covers weeks `W00..W03`. Consider region `south`, whose month `active_customers` is 9 (so primary does not suppress the month row). Suppose its latest delivered weekly revisions suppress `south` in exactly one week (`W02`, where its weekly `active_customers` was 3) and publish `south` in `W00`, `W01`, `W03`. Then `s_south = 1`, so the month `south` row is cross-window-suppressed: otherwise `net_revenue_cents(month south) - net_revenue_cents(W00+W01+W03 south)` would isolate the suppressed `W02` value. If instead `south` were suppressed in two of the four weeks (`s_south = 2`), the month row could be published, because the difference would reveal only the sum of the two suppressed weeks, not either one. After this step, complementary (step 3) runs on the month rows.

**Sticky revision, supplier k=3.** Series `supplier:S1.supplier_demand.W05`. `r1` suppresses `(SKU-007, east)` (contributors 2) and, by complementary, `(SKU-007, south)`. A later correction raises `east` to 5 contributors. `r2`'s own primary/complementary would suppress nothing for `SKU-007`, but the sticky rule keeps `(SKU-007, east)` and `(SKU-007, south)` suppressed, so the supplier cannot difference `r2` against `r1` to recover the `r1` values.

