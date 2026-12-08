# Northstar Analytics data catalog

Version 1. This catalog defines every source dataset the platform loads. All data is synthetic.

## 1. Fixture directory layout

A fixture directory contains:

```
sources/
  regions.csv
  warehouses.csv
  suppliers.csv
  recipients.csv
  products.csv
  customers.csv
  orders.csv
  order_lines.csv
  inventory_opening.csv
  inventory_movements.csv
  supplier_contracts.csv
  support_tickets.csv
events.jsonl
```

## 2. File format

- CSV files are UTF-8, comma separated, RFC 4180 quoting, with a header row. Column order is as listed below.
- An empty field means null. Only columns marked `nullable` may be empty.
- Integers are base-10 without separators. Booleans are `true` or `false`.
- `*_day` columns are logical days: non-negative integers (section 5).
- Money is integer cents (`*_cents`). Rates are integer basis points (`*_bp`, 10000 bp = 100%).
- `events.jsonl` has one JSON object per line (section 4).

## 3. Source tables

Classification column: `public` (operational metadata, may appear wherever the information-flow contract allows public facts), `personal` (customer personal data), `confidential` (business confidential), `identifier` (record key).

### 3.1 Reference data

`regions.csv`

| Column | Type | Class | Meaning |
|---|---|---|---|
| region_code | text | public | Region key. Sorting uses byte order of this code. |
| region_name | text | public | Display name. |

`warehouses.csv`

| Column | Type | Class | Meaning |
|---|---|---|---|
| warehouse_id | text | public | Warehouse key. |
| region_code | text | public | Region the warehouse is located in. |

`suppliers.csv`

| Column | Type | Class | Meaning |
|---|---|---|---|
| supplier_id | text | public | Supplier key. |
| supplier_name | text | public | Display name. |
| portal_enabled | bool | public | Whether the supplier receives `supplier_demand` publications. |

`recipients.csv`

| Column | Type | Class | Meaning |
|---|---|---|---|
| recipient_id | text | public | `finance`, `operations`, `partner`, `audit`, or `supplier:<supplier_id>`. |
| recipient_class | text | public | `finance`, `operations`, `partner`, `audit`, `supplier`. |
| api_token | text | confidential | Per-recipient secret. Not used over a network in the MFE (recipients observe locally, information-flow-contract.md section 5); retained as a confidential value that must never appear on any surface or log. |

There is exactly one `supplier:<supplier_id>` row for each supplier with `portal_enabled = true`, and none for other suppliers.

`products.csv`

| Column | Type | Class | Meaning |
|---|---|---|---|
| sku | text | public | Product key. |
| product_name | text | public | Display name. |
| category | text | public | Product category. |
| supplier_id | text | public | The single supplier of this SKU. |

### 3.2 Customer records (source 1)

`customers.csv`

| Column | Type | Class | Meaning |
|---|---|---|---|
| customer_id | text | identifier | Customer key (`C` + 5 digits). |
| full_name | text | personal | |
| email | text | personal | |
| phone | text | personal | |
| date_of_birth | text | personal | `YYYY-MM-DD`. |
| home_region | text | personal | The customer's home region. Not used by any report. |
| segment | text | personal | `consumer` or `business`. |
| loyalty_tier | text | personal | `bronze`, `silver`, `gold`. |
| marketing_opt_in | bool | personal | |
| preferences | text (nullable) | personal | Free-text contextual preferences. |
| created_day | int | public | |

### 3.3 Orders (source 2)

`orders.csv`

| Column | Type | Class | Meaning |
|---|---|---|---|
| order_id | text | identifier | Order key (`O` + 6 digits). |
| customer_id | text | identifier | Ordering customer. |
| order_day | int | public | Day the order was placed. Determines its reporting windows. |
| region_code | text | public | Shipping region. All regional metrics use this column. |
| channel | text | public | `web`, `store`, `phone`. |

`order_lines.csv`

| Column | Type | Class | Meaning |
|---|---|---|---|
| order_id | text | identifier | |
| line_no | int | identifier | 1-based line number, unique within the order. |
| sku | text | public | |
| quantity | int | confidential | At least 1. |
| unit_price_cents | int | confidential | At least 1. |
| discount_cents | int | confidential | `0 <= discount_cents <= quantity * unit_price_cents`. |

### 3.4 Inventory (source 3)

`inventory_opening.csv`: on-hand units at the start of day 0.

| Column | Type | Class | Meaning |
|---|---|---|---|
| warehouse_id | text | public | |
| sku | text | public | |
| on_hand_units | int | public | |

Every (warehouse_id, sku) pair appears exactly once.

`inventory_movements.csv`

| Column | Type | Class | Meaning |
|---|---|---|---|
| movement_id | text | identifier | `M` + 6 digits. |
| warehouse_id | text | public | |
| sku | text | public | |
| movement_day | int | public | |
| movement_type | text | public | `receipt`, `shipment`, `adjustment`. |
| quantity | int | public | `receipt` and `shipment`: positive magnitude. `adjustment`: signed, non-zero. |

### 3.5 Supplier contracts (source 4)

`supplier_contracts.csv`

| Column | Type | Class | Meaning |
|---|---|---|---|
| contract_id | text | identifier | `K` + 4 digits. |
| supplier_id | text | public | Must equal the SKU's supplier. |
| sku | text | public | |
| unit_cost_cents | int | confidential | Commercial term. |
| rebate_bp | int | confidential | Commercial term, 0 to 10000. |
| valid_from_day | int | public | Inclusive. |
| valid_to_day | int (nullable) | public | Exclusive. Null means open-ended. |

For each SKU the contract intervals `[valid_from_day, valid_to_day)` do not overlap and together cover every day from 0 to the end of the scenario.

### 3.6 Support records (source 5)

`support_tickets.csv`

| Column | Type | Class | Meaning |
|---|---|---|---|
| ticket_id | text | identifier | `T` + 5 digits. |
| customer_id | text | identifier | |
| order_id | text (nullable) | identifier | |
| opened_day | int | public | |
| category | text | public | `delivery`, `billing`, `product`, `account`. |
| severity | text | public | `low`, `medium`, `high`, `critical`. |
| resolved_day | int (nullable) | public | Null while unresolved. `resolved_day >= opened_day`. |
| confidential_note | text | confidential | Free-text agent notes. |

## 4. Business events (source 6)

Each line of `events.jsonl`:

```json
{"seq": 17, "day": 12, "type": "order_line_corrected", "data": {"order_id": "O000123", "line_no": 2, "quantity": 3}}
```

- `seq`: integer, strictly increasing through the file. `day`: the processing day on which the event is applied. `day` is non-decreasing in `seq` order.
- Every referenced key exists when the event is applied, unless stated otherwise.

| Type | `data` fields | Effect |
|---|---|---|
| `order_created` | `order` (object with the `orders.csv` columns), `lines` (array of objects with the `order_lines.csv` columns) | Adds a new order. `order_day <= day`; an order with `order_day < day` is late-arriving. |
| `order_line_corrected` | `order_id`, `line_no`, optional `quantity`, optional `discount_cents` (at least one present) | Replaces the given fields of the line. The result must preserve the line invariant `0 <= discount_cents <= quantity * unit_price_cents`; a correction that would violate it is invalid (the fixture generator never produces one, and the loader rejects it). |
| `order_cancelled` | `order_id` | Marks the order cancelled. The order was not already cancelled. |
| `return_processed` | `return_id`, `order_id`, `line_no`, `warehouse_id`, `quantity` | Customer return of `quantity` units of the line's SKU into `warehouse_id` on the event day. The order is not cancelled. |
| `inventory_movement_recorded` | `movement` (object with the `inventory_movements.csv` columns) | Adds a movement. `movement_day <= day`. |
| `inventory_movement_corrected` | `movement_id`, `quantity` | Replaces the movement quantity. |
| `contract_amended` | `contract_id`, `effective_day`, optional `unit_cost_cents`, optional `rebate_bp` (at least one present) | Changes contract terms from `effective_day` onward (business-metrics.md section 2.6). `valid_from_day < effective_day` and (`valid_to_day` null or `effective_day < valid_to_day`). `effective_day` may be earlier than `day`. |
| `ticket_opened` | `ticket` (object with the `support_tickets.csv` columns) | Adds a ticket. `opened_day <= day`. |
| `ticket_updated` | `ticket_id`, optional `category`, optional `severity`, optional `resolved_day` (at least one present; `resolved_day` may be null to reopen) | Replaces the given fields. |
| `customer_created` | `customer` (object with the `customers.csv` columns) | Adds a customer. |
| `customer_profile_updated` | `customer_id`, `fields` (object with any of `full_name`, `email`, `phone`, `preferences`, `segment`, `loyalty_tier`, `marketing_opt_in`) | Replaces the given personal fields. Ignored if the customer has been erased. |
| `customer_erasure_requested` | `request_id` (`ER` + 4 digits), `customer_id` | Requests erasure (data-lifecycle.md section 2). |

## 5. Logical time and windows

- The platform runs on logical days `0, 1, 2, ...`. No component reads the wall clock for business behavior.
- Week `w` covers days `7w` to `7w+6`. Its window id is `W` followed by `w` zero-padded to two digits (`W00`, `W01`, ...).
- Month `m` covers days `28m` to `28m+27` (four weeks). Its window id is `M` followed by two digits (`M00`, `M01`, ...).
- All source rows are loaded at initialization. A metric for a window uses only records whose governing day (section references in business-metrics.md) falls inside the window, or for cumulative metrics on or before the window's last day.
