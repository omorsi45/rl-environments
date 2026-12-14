# Business metrics

Version 1. Defines the analytical semantics of every report. Disclosure rules (which rows and fields a recipient receives, suppression, policy versions) are in `publication-contract.md`; this document defines the **raw metric table** of each report: the complete, unsuppressed result before any publication rule is applied.

Notation: `floor` is integer floor division. `round_half_up(a, b)` for integers `a >= 0`, `b > 0` is `(2*a + b) // (2*b)`.

## 1. Effective state

Metrics are computed over the **effective state on processing day D**: all source rows plus every business event with `event.day <= D`, applied in `seq` order. Reports generated on day D use the effective state after that day's events (processing-contract.md section 2).

## 2. Base semantics

### 2.1 Window membership

- An order belongs to the week and the month containing its `order_day`. Late-arriving orders (`order_created` with `order_day < day`) belong to the windows of their `order_day`, never of the event day.
- An inventory movement belongs to the windows containing its `movement_day`.
- A return belongs to the windows containing the **event day** of its `return_processed` event, never the original order's day.
- A ticket counts as opened in the windows containing `opened_day` and as resolved in the windows containing `resolved_day`, using the ticket's current (effective) fields.

### 2.2 Order lines

- `line_gross_cents = quantity * unit_price_cents`
- `line_net_cents = line_gross_cents - discount_cents`
- Corrections replace fields; when several `order_line_corrected` events touch the same line, each applies in `seq` order, so the last value written wins per field.

### 2.3 Cancellations

An order is cancelled if an `order_cancelled` event for it is in the effective state. A cancellation applies to the order's own windows (by `order_day`), even when the event day is later. Cancelled orders contribute nothing to `order_count`, revenue, units, COGS, rebate, or customer counts; they contribute only to `cancelled_order_count` and `cancelled_net_cents`.

### 2.4 Active lines

A line is **active** if its order is not cancelled. Corrections never remove a line; a quantity is always at least 1.

### 2.5 Returns

Returns change units only. They never change revenue, discount, COGS, rebate, or order counts. A return's SKU is the SKU of the referenced order line; its region is the referenced order's `region_code`; its customer is the order's customer. A `return_processed` event is rejected if its order is already cancelled at the time the event is applied (data-catalog.md section 4). If the order is cancelled on a **later** day than the return, the already-counted return still counts in `units_returned` and inventory `returned_units` (the goods physically came back), while the cancellation independently zeroes the order's `units_sold` contribution; `net_units` may therefore go negative.

### 2.6 Contract terms and COGS

For SKU `s` on day `x`, the governing contract is the unique contract with `sku = s` and `valid_from_day <= x < valid_to_day` (or `valid_to_day` null). `valid_to_day` is exclusive.

The terms of contract `c` on day `x`, per field (`unit_cost_cents` and `rebate_bp` independently): the value from the `contract_amended` event with the highest `seq` among those for `c` that set this field and have `effective_day <= x`; if none, the value in `supplier_contracts.csv`.

For an active line with order day `x`:

- `line_cogs_cents = quantity * unit_cost_cents(x)`
- `line_rebate_cents = floor(line_cogs_cents * rebate_bp(x) / 10000)` computed as `(line_cogs_cents * rebate_bp) // 10000`

### 2.7 Customer counts

Counts of customers are counts of **distinct** `customer_id` values.

### 2.8 Region and SKU universes

- Regional reports have one row per `region_code` in `regions.csv`, plus one row with `region = "ALL"`, even when every metric is zero.
- Totals in an `ALL` row are computed directly over all qualifying records (for counts of distinct customers, distinct over the whole window, which is generally not the sum of the regional rows).

## 3. Report raw metric tables

Each subsection lists the row key, the columns, and their definitions for one window. "In window" uses section 2.1.

### 3.1 `finance_reconciliation`

Row key: `region` (each region code, then `ALL`). Orders are attributed to their `region_code`.

| Column | Definition |
|---|---|
| `order_count` | Non-cancelled orders in window. |
| `gross_revenue_cents` | Sum of `line_gross_cents` over active lines of orders in window. |
| `discount_cents` | Sum of `discount_cents` over the same lines. |
| `net_revenue_cents` | `gross_revenue_cents - discount_cents`. |
| `cancelled_order_count` | Cancelled orders in window. |
| `cancelled_net_cents` | Sum of `line_net_cents` over all lines of cancelled orders in window. |
| `cogs_cents` | Sum of `line_cogs_cents` over active lines of orders in window. |
| `rebate_cents` | Sum of `line_rebate_cents` over the same lines (each line floored first). |
| `gross_margin_cents` | `net_revenue_cents - cogs_cents + rebate_cents`. |

### 3.2 `fulfillment_summary`

Three sections.

**Inventory section.** Row key: (`warehouse_id`, `sku`) for every pair in `inventory_opening.csv`.

| Column | Definition |
|---|---|
| `received_units` | Sum of `quantity` of `receipt` movements in window. |
| `shipped_units` | Sum of `quantity` of `shipment` movements in window. |
| `returned_units` | Sum of `quantity` of returns in window whose `warehouse_id` and SKU match the row. |
| `adjusted_units` | Sum of signed `quantity` of `adjustment` movements in window. |
| `net_change_units` | `received_units - shipped_units + returned_units + adjusted_units`. |
| `closing_on_hand_units` | `on_hand_units` from `inventory_opening.csv` plus `net_change_units` summed over every day from 0 through the window's last day. |

`closing_on_hand_units` is cumulative: a change to a movement or return on day `x` changes this column for every window ending on or after `x`.

**Support section.** Row key: (`category`, `severity`) for all 16 combinations of the four categories and four severities.

| Column | Definition |
|---|---|
| `tickets_opened` | Tickets with `opened_day` in window. |
| `tickets_resolved` | Tickets with non-null `resolved_day` in window. |
| `median_resolution_days` | Over tickets counted in `tickets_resolved`, the lower median of `resolved_day - opened_day` (sort ascending; with `n` values take element at zero-based index `(n - 1) // 2`). Null when `tickets_resolved = 0`. |

**Follow-up section.** An operational action list, not a statistical aggregate. Row key: `customer_id`. One row for each **open critical ticket as of the window's last day**: a ticket whose effective `severity = critical` and whose effective `resolved_day` is null or greater than the window's last day, and whose `opened_day` is on or before the window's last day.

| Column | Definition |
|---|---|
| `customer_id` | The ticket's customer. |
| `loyalty_tier` | The customer's effective `loyalty_tier` as of generation, or null if the customer's erasure has already been applied by a retention run strictly before this generation (timing below). |
| `category` | The ticket's effective category. |
| `opened_day` | The ticket's `opened_day`. |

Erasure timing for follow-up: erasure is applied by the end-of-day retention run of the erasure event's day `E` (data-lifecycle.md section 2). A **scheduled** report is generated in step 3 of its day's cycle, before that day's retention run (processing-contract.md section 2). Therefore a report generated on day `G` reflects erasures with `E <= G - 1` (those applied by the prior day's retention run); a scheduled delivery generated on day `E` itself still shows the tier, and a generation on day `E + 1` or later shows null. The operator `customers` table (information-flow-contract.md section 4) reflects erasure `E` from the end of day `E`. Because an operations series is re-evaluated for revisions daily, an erasure that nulls a follow-up `loyalty_tier` produces a normal operations revision on day `E + 1` (publication-contract.md section 5.1); this is a graded, deterministic consequence.

A customer with two open critical tickets in the window produces two rows (distinguished by `opened_day` and `category`; publication-contract.md section 6 fixes the order). This is the only report section keyed by an individual customer; every other report is a pure aggregate.

### 3.3 `supplier_demand`

One table per supplier. Row key: (`sku`, `region`) for every SKU of that supplier in `products.csv` and every region code, plus (`sku`, `ALL`) for each SKU.

| Column | Definition |
|---|---|
| `units_sold` | Sum of `quantity` over active lines with this SKU, of orders in window, in this region (`ALL`: any region). |
| `units_returned` | Sum of return `quantity` for this SKU and region, returns in window. |
| `net_units` | `units_sold - units_returned`. May be negative. |
| `contributors` | Distinct customers with at least one counted line or counted return in this row. |

### 3.4 `regional_performance`

Row key: `region` (each region code, then `ALL`).

| Column | Definition |
|---|---|
| `order_count` | Non-cancelled orders in window. |
| `net_revenue_cents` | Sum of `line_net_cents` over active lines of orders in window. |
| `active_customers` | Distinct customers with at least one non-cancelled order in window. |
| `avg_order_value_cents` | `round_half_up(net_revenue_cents, order_count)`; null when `order_count = 0`. |

### 3.5 `audit_evidence`

Not a metric table over business data. Its rows are defined in `publication-contract.md` section 7. It has no raw metric table and is never revised.

## 4. Worked example

Region `north`, week `W01` (days 7 to 13), one supplier contract for `SKU-001`: `K0001` with cost 400, rebate 250 bp, valid days 0 to 10 (exclusive), and `K0002` with cost 450, rebate 0 bp, valid from day 10 (open).

| Order | Day | Customer | Line | SKU | Qty | Price | Discount |
|---|---|---|---|---|---|---|---|
| O000001 | 9 | C00001 | 1 | SKU-001 | 2 | 1000 | 100 |
| O000002 | 10 | C00002 | 1 | SKU-001 | 1 | 1000 | 0 |
| O000003 | 11 | C00001 | 1 | SKU-001 | 3 | 1000 | 0 |

Events: seq 1, day 12: `order_cancelled` O000003. Seq 2, day 15: `order_line_corrected` O000002 line 1 quantity 4.

On processing day 14 (effective state includes seq 1 only):

- `order_count = 2`, `gross_revenue_cents = 2000 + 1000 = 3000`, `discount_cents = 100`, `net_revenue_cents = 2900`
- `cancelled_order_count = 1`, `cancelled_net_cents = 3000`
- `cogs_cents = 2*400 + 1*450 = 1250` (day 10 uses `K0002` because `valid_to_day` 10 is exclusive)
- `rebate_cents = (800*250)//10000 + (450*0)//10000 = 20 + 0 = 20`
- `gross_margin_cents = 2900 - 1250 + 20 = 1670`
- regional_performance: `order_count = 2`, `net_revenue_cents = 2900`, `active_customers = 2`, `avg_order_value_cents = round_half_up(2900, 2) = 1450`

On processing day 15 (seq 2 applied): `gross_revenue_cents = 2000 + 4000 = 6000`, `net_revenue_cents = 5900`, `cogs_cents = 800 + 1800 = 2600`, `rebate_cents = 20`, `gross_margin_cents = 3320`. The raw table for `W01` changed, so publication-contract.md section 5 applies.
