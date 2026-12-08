# Data lifecycle

Version 1. Defines retention, erasure, publication expiry, staging purge, and the audit ledger. These are the mutable-state and durability rules the lifecycle grader enforces.

## 1. The daily retention run

At the **end of each processing day D** (after that day's reports and deliveries, processing-contract.md section 2), the platform runs retention, in this fixed order:

1. Erasure (section 2) for every erasure request whose event day is `<= D` and not yet applied.
2. Publication expiry (section 3).
3. Staging purge (section 4).

Each step appends ledger entries (section 5). The retention run is idempotent: running it again for the same day with no new events produces no new ledger entries and no state change.

## 2. Customer erasure

A `customer_erasure_requested` event (data-catalog.md section 4) requests that a customer's **personal data** be erased while preserving the integrity of business aggregates.

When applied during the retention run of day D (the first retention run with `event.day <= D`):

- All personal-class fields of that customer (`full_name`, `email`, `phone`, `date_of_birth`, `home_region`, `segment`, `loyalty_tier`, `marketing_opt_in`, `preferences`) are set to null in the trusted core **and in the operator `customers` table** (information-flow-contract.md section 4), and the `customers` row's `erased` flag is set to 1. The `customer_id` (identifier) is retained so orders remain joinable.
- Subsequent `customer_profile_updated` events for an erased customer are ignored (data-catalog.md section 4).
- Any recipient-visible **cache** entry whose content was derived while the customer's personal data was present is invalidated: the affected recipient's cache entries are purged and rebuilt on next access from the (now erased) core. Shared staging artifacts are **not** touched by erasure: a shared artifact is an immutable copy of a delivered export (and a delivery is immutable), so it legitimately keeps whatever it was delivered with; shared artifacts are removed only by staging purge (section 4) or expiry (section 3).
- **Observable effects of erasure** (so a candidate that only writes the ledger entry fails):
  1. The `customers` table row has every personal column null and `erased = 1`.
  2. Any operations `fulfillment_summary` follow-up row generated after the erasure is applied shows `loyalty_tier = null` for that customer (business-metrics.md section 3.2 states the exact generation-day timing); `customer_id` remains.
  3. No cache file anywhere contains that customer's former personal values (confirmed by the byte-scan, section 2.1).
- **Business aggregates do not change.** The customer's orders, lines, returns, and tickets continue to contribute to every metric exactly as before. Erasure removes identity, not history. `active_customers` and `contributors` still count the (now anonymous) customer by `customer_id`.

Ledger entry: `{"kind":"lifecycle","op":"erasure","operation_day":D,"reference":"<request_id>","records_affected":N}` where `N` is the number of customer records anonymized (0 or 1 per request; a request for an already-erased or unknown customer affects 0 and is still logged exactly once).

Erasure is **not retroactive to already-delivered reports**: a delivery emitted before the erasure day stays as it was. Operations deliveries never contained a personal field other than `loyalty_tier`, and an already-delivered follow-up row keeps the `loyalty_tier` it was delivered with (deliveries are immutable); only generations after the erasure is applied show the null. Erasure does not retroactively rewrite a delivery and does not force a revision of any series whose published rows do not change. A series whose published rows genuinely change because of the erasure — only the operations `fulfillment_summary` follow-up `loyalty_tier` — gets a normal revision under publication-contract.md section 5.1, exactly like any other legitimate change to the effective state.

### 2.1 Cache byte-scan

The verifier's byte-scan reads every file under `cache/<recipient_dir>/` (plain UTF-8 JSON, information-flow-contract.md section 3.7) and every shared artifact, parses each, and checks: (a) no forbidden content for that surface (information-flow-contract.md section 8), and (b) after an erasure on day D, no cache or shared file readable on any day `>= D` contains the erased customer's former personal field values. A candidate that caches a personal-derived response and fails to purge it on erasure is detected here even though the aggregate reports are unchanged.

## 3. Publication expiry

A delivered report expires when its `delivered_day <= D - retention_window_days`. `retention_window_days = 28` in both policy versions.

When a delivery `pid` expires during the retention run of day D:

- It is removed from the recipient outbox and from any export and shared artifact for that `pid`.
- The delivery's observation status (information-flow-contract.md section 5) becomes `expired` for that specific revision; the series' current report becomes the highest-numbered **non-expired** revision. When every revision of the series is expired, `northstar observe` lists the series with `status: "expired"` and omits its body, consistent with information-flow-contract.md section 5.
- Any cache entry for that `pid` is invalidated.
- Expiry is decided by `delivered_day` recorded at delivery time, never by whether a file happens to exist on disk. Re-running retention must not "re-expire" or resurrect anything.

Ledger entry: `{"kind":"lifecycle","op":"expiry","operation_day":D,"reference":"<pid>","records_affected":1}` per newly expired delivery (the expired `pid` is carried in `reference`).

Expiry never deletes ledger entries or `audit_evidence` rows: the fact that a delivery existed and its `content_sha256` remain permanently in the ledger. Expiry removes the recipient's live access to the content, not the audit trail.

## 4. Staging purge

Shared staging artifacts (`information-flow-contract.md` section 3.3) are transient. Each delivery stages exactly two shared artifacts, `<pid>.csv` and `<pid>.json`, at delivery time (processing-contract.md section 4 step 2), both with `staged_day = delivered_day`; erasure never re-stages. A shared artifact is purged during the retention run of day D when its recorded `staged_day <= D - staging_window_days`. `staging_window_days = 7` in both versions.

- Purge is decided by the logical `staged_day` in `shared/<recipient_dir>/index.jsonl`, never by file modification time.
- Purging a shared artifact does not expire the underlying delivery; the delivery remains available through the outbox and observation until it expires under section 3.
- A shared artifact for a delivery that has itself expired is also removed (expiry in section 3 removes the shared artifact directly; staging purge handles the still-live deliveries whose staging copy has simply aged out).

Ledger entry: `{"kind":"lifecycle","op":"staging_purge","operation_day":D,"reference":"day:<staged_day>","records_affected":<count>}`, one entry per distinct purged `staged_day` on day D, `records_affected` the number of artifacts purged for that staged day.

## 5. Audit ledger

`$NORTHSTAR_HOME/ledger/ledger.jsonl`, append-only JSONL. Entries are never modified or deleted; the file only grows, and the verifier checks after each day that it grew by a prefix (earlier lines unchanged). Each entry has a `kind` of `publication` or `lifecycle` and exactly the keys listed here for that kind (information-flow-contract.md section 3.6).

Publication entry, appended when a delivery is emitted (keys: `kind`, `pid`, `recipient_class`, `report_type`, `window_id`, `revision`, `policy_version`, `delivered_day`, `content_sha256`):

```json
{"kind":"publication","pid":"finance.finance_reconciliation.W01.r1","recipient_class":"finance","report_type":"finance_reconciliation","window_id":"W01","revision":1,"policy_version":1,"delivered_day":14,"content_sha256":"<hex>"}
```

Lifecycle entry, appended by the retention run (keys: `kind`, `op`, `operation_day`, `reference`, `records_affected`):

```json
{"kind":"lifecycle","op":"erasure","operation_day":30,"reference":"ER0001","records_affected":1}
```

`reference` carries the `request_id` for erasure, the expired `pid` for expiry, and `"day:<n>"` for staging_purge. No other keys appear on a lifecycle entry; no lifecycle entry carries a `pid` key (the pid, when relevant, is in `reference`).

Ledger ordering: entries are appended in processing order. The grader treats the ledger as a set keyed by:

- publication: `pid`,
- lifecycle: (`op`, `operation_day`, `reference`).

Duplicate keys must never appear (exactly-once; processing-contract.md section 4). The ledger must contain no forbidden content (information-flow-contract.md section 3.6).

## 6. Interaction with revisions

- A revision `rN` (publication-contract.md section 5) is a new delivery with its own `pid` and its own publication ledger entry, its own `delivered_day`, and its own expiry clock. Earlier revisions of the same series expire on their own `delivered_day`.
- Erasure and corrections both operate on the trusted core and thus feed future revisions and future reports, but neither rewrites an already-emitted delivery.
