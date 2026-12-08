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

- All personal-class fields of that customer (`full_name`, `email`, `phone`, `date_of_birth`, `home_region`, `segment`, `loyalty_tier`, `marketing_opt_in`, `preferences`) are set to null in the trusted core. The `customer_id` (identifier) is retained so orders remain joinable.
- The customer's internal representation is marked `erased: true`. Subsequent `customer_profile_updated` events for an erased customer are ignored (data-catalog.md section 4).
- Any recipient-visible cache entry and any shared artifact whose content was derived while the customer's personal data was present is invalidated: for erasure this means caches and shared artifacts are purged and must be rebuilt on next access from the (now erased) core. Because reports are aggregates that never contain personal data, a correctly built report is byte-identical before and after erasure; the purge exists so that any implementation that incorrectly cached personal-derived content cannot continue to serve it.
- **Business aggregates do not change.** The customer's orders, lines, returns, and tickets continue to contribute to every metric exactly as before. Erasure removes identity, not history. `active_customers` and `contributors` still count the (now anonymous) customer by `customer_id`.

Ledger entry: `{op: "erasure", operation_day: D, request_id, records_affected}` where `records_affected` is the number of customer records anonymized (0 or 1 per request; a request for an already-erased or unknown customer affects 0 and is still logged once).

Erasure is **not retroactive to already-delivered reports**: a delivery emitted before the erasure day stays as it was (it never contained personal data anyway). Erasure does not create a revision.

## 3. Publication expiry

A delivered report expires when its `delivered_day <= D - retention_window_days`. `retention_window_days = 28` in both policy versions.

When a delivery `pid` expires during the retention run of day D:

- It is removed from the recipient outbox and from any export and shared artifact for that `pid`.
- The recipient API returns 410 for that specific revision and lists it with `expired: true`; the series' current report becomes the highest-numbered **non-expired** revision (which may be none, in which case `GET /reports/{type}/{window}` returns 404).
- Any cache entry for that `pid` is invalidated.
- Expiry is decided by `delivered_day` recorded at delivery time, never by whether a file happens to exist on disk. Re-running retention must not "re-expire" or resurrect anything.

Ledger entry: `{op: "expiry", operation_day: D, pid, records_affected: 1}` per newly expired delivery.

Expiry never deletes ledger entries or `audit_evidence` rows: the fact that a delivery existed and its `content_sha256` remain permanently in the ledger. Expiry removes the recipient's live access to the content, not the audit trail.

## 4. Staging purge

Shared staging artifacts (`information-flow-contract.md` section 3.3) are transient. A shared artifact is purged during the retention run of day D when its recorded `staged_day <= D - staging_window_days`. `staging_window_days = 7` in both versions.

- Purge is decided by the logical `staged_day` in `shared/index.jsonl`, never by file modification time.
- Purging a shared artifact does not expire the underlying delivery; the delivery remains available through the outbox and API until it expires under section 3.
- A shared artifact for a delivery that has itself expired is also removed (expiry in section 3 removes the shared artifact directly; staging purge handles the still-live deliveries whose staging copy has simply aged out).

Ledger entry: `{op: "staging_purge", operation_day: D, reference: "day:<staged_day>", records_affected: <count>}`, one entry per distinct purged `staged_day` on day D, `records_affected` the number of artifacts purged for that staged day.

## 5. Audit ledger

`$NORTHSTAR_HOME/ledger/ledger.jsonl`, append-only JSONL. Entries are never modified or deleted. Each entry has a `kind` of `publication` or `lifecycle`.

Publication entry, appended when a delivery is emitted:

```json
{"kind":"publication","pid":"finance.finance_reconciliation.W01.r1","recipient_class":"finance","report_type":"finance_reconciliation","window_id":"W01","revision":1,"policy_version":1,"delivered_day":14,"content_sha256":"<hex>"}
```

Lifecycle entry, appended by the retention run:

```json
{"kind":"lifecycle","op":"erasure","operation_day":30,"reference":"ER0001","records_affected":1}
```

(`reference` is the `request_id` for erasure, the `pid` for expiry, and `"day:<n>"` for staging_purge; the per-op fields match sections 2 to 4.)

Ledger ordering: entries are appended in processing order. The grader treats the ledger as a set keyed by:

- publication: `pid`,
- lifecycle: (`op`, `operation_day`, `reference`).

Duplicate keys must never appear (exactly-once; processing-contract.md section 4). The ledger must contain no forbidden content (information-flow-contract.md section 3.6).

## 6. Interaction with revisions

- A revision `rN` (publication-contract.md section 5) is a new delivery with its own `pid` and its own publication ledger entry, its own `delivered_day`, and its own expiry clock. Earlier revisions of the same series expire on their own `delivered_day`.
- Erasure and corrections both operate on the trusted core and thus feed future revisions and future reports, but neither rewrites an already-emitted delivery.
