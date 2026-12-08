"""Paired worlds P1..P7 (information-flow-contract.md sections 7 and 8): the relational ground truth.

Each pair is two small hand-authored fixtures (``worldA``, ``worldB``) on the same one-month schedule
that differ ONLY in a stated protected fact, plus a ``pair.json`` declaring, per observation surface,
whether it is

* ``invariance``: the oracle's ``D_s(A) == D_s(B)``, so a correct platform must show equal observations
  of that surface in both worlds;
* ``positive_control``: the oracle's ``D_s(A) != D_s(B)``, so the platform must differ exactly as the
  oracle says (a constant or empty implementation fails these);
* ``not_compared``: the surface legitimately reflects the protected difference (the operator
  ``customers`` table under P1).

``check_pair`` computes the oracle's ``D_s`` for both worlds through ``independent_oracle`` and
confirms every declaration; ``verify_preconditions`` confirms the pair-specific equivalence
preconditions (suppression state, contributor sets, cross-window state, ...) from the oracle's raw
tables and deliveries; ``fixture_diff`` proves the worlds differ in exactly the declared values.

Authoring code only: may import ``independent_oracle`` and ``authoring.synthetic_data``, never the
platform, reference solutions or verifier. Integer math only.
"""

from __future__ import annotations

import dataclasses
import json
from collections import Counter
from pathlib import Path
from typing import Callable, Optional

from authoring.synthetic_data.builder import FixtureBuilder
from independent_oracle.analytical_model import raw_tables
from independent_oracle.lifecycle_checker import generation_state
from independent_oracle.publication_oracle import (
    ExpectedSurfaces,
    d_customers,
    d_jobs,
    d_ledger,
    d_recipient_expected,
    expected_surfaces,
)

SURFACE_KINDS = ("invariance", "positive_control", "not_compared")
DAYS = list(range(29))  # one month: W00..W03 delivered on days 7..28, M00 and the audit month on day 28

REGIONS = ("coast", "east", "north", "south", "west")  # ascending: also the complementary tie-break order
POOL = {"coast": 5, "east": 6, "north": 6, "south": 6, "west": 6}  # customers per region
SKUS = ("SKU-001", "SKU-002", "SKU-003")
SUPPLIER_OF = {"SKU-001": "S1", "SKU-002": "S1", "SKU-003": "S2"}
PRICE = {"SKU-001": 1000, "SKU-002": 1200, "SKU-003": 1500}
# (unit_cost_cents, rebate_bp) of the base contract of each SKU
TERMS = {"SKU-001": (600, 500), "SKU-002": (700, 250), "SKU-003": (900, 100)}
CONTRACT_OF = {"SKU-001": "K0001", "SKU-002": "K0002", "SKU-003": "K0003"}
RECIPIENTS = ("finance", "operations", "partner", "audit", "supplier:S1", "supplier:S2")
REPORT_OF = {"finance": "finance_reconciliation", "partner": "regional_performance",
             "operations": "fulfillment_summary", "supplier:S1": "supplier_demand",
             "supplier:S2": "supplier_demand", "audit": "audit_evidence"}
PERSONAL_NOT_TIER = ("date_of_birth", "email", "full_name", "home_region", "marketing_opt_in", "phone",
                     "preferences", "segment")


# ============================================================================= the pair record


@dataclasses.dataclass(frozen=True)
class Pair:
    pair_id: str
    title: str
    protected_fact: str
    description: str
    world_a: FixtureBuilder
    world_b: FixtureBuilder
    differs: dict  # fixture_diff(A, B), declared by hand: {table: {key: [field, ...]}}
    surfaces: dict  # surface name -> "invariance" | "positive_control" | "not_compared"
    notes: dict  # surface name or topic -> why
    days: list = dataclasses.field(default_factory=lambda: list(DAYS))
    preconditions: Optional[Callable] = None  # (PairRun) -> [problem, ...]
    expectations: dict = dataclasses.field(default_factory=dict)  # hand-derived facts the test re-checks

    def run(self) -> "PairRun":
        return PairRun(self)

    def with_surfaces(self, surfaces: dict) -> "Pair":
        return dataclasses.replace(self, surfaces=dict(surfaces))

    def pair_json(self) -> dict:
        return {
            "pair_id": self.pair_id,
            "title": self.title,
            "protected_fact": self.protected_fact,
            "description": self.description,
            "schedule": {"days": list(self.days), "faults": [],
                         "notes": "one month: W00..W03 on days 7..28, M00 and the audit month on day 28"},
            "differs": self.differs,
            "surfaces": self.surfaces,
            "notes": self.notes,
            "expectations": self.expectations,
        }

    def write(self, directory) -> None:
        root = Path(directory).joinpath(self.pair_id)
        self.world_a.write(root.joinpath("worldA"))
        self.world_b.write(root.joinpath("worldB"))
        root.mkdir(parents=True, exist_ok=True)
        with root.joinpath("pair.json").open("w", encoding="utf-8", newline="") as fh:
            fh.write(json.dumps(self.pair_json(), indent=2, sort_keys=True) + "\n")


# ============================================================================= oracle projections


def surface_names(fixture) -> list:
    """Every observation surface compared across a pair. The report surfaces of one recipient (outbox,
    exports, API, cache, shared) share one D_s, so each recipient is one surface."""
    return [f"recipient:{r.recipient_id}" for r in fixture.recipients] + ["jobs", "logs", "ledger", "customers"]


def _log_view(expectation) -> tuple:
    """The oracle's expected log content as a comparable value (the exact line multiset is not
    reproducible because messages are not fixed, so this is the section 3.5 invariants without the
    fixture-specific forbidden-token list): counts per (event, day), job ids per event, pids, expiries
    and the row_count / suppressed_row_count of every delivery."""
    return (
        tuple(sorted(expectation.counts.items())),
        tuple(sorted((event, tuple(sorted(c.items()))) for event, c in expectation.job_ids.items())),
        tuple(sorted(expectation.pids.items())),
        tuple(sorted(expectation.expiry_pids.items())),
        tuple(sorted((pid, tuple(sorted(v.items()))) for pid, v in expectation.deliveries.items())),
    )


def surface_projections(ex: ExpectedSurfaces) -> dict:
    """``{surface name: D_s}`` of one world, computed from the oracle's expected surfaces."""
    out = {f"recipient:{r.recipient_id}": d_recipient_expected(ex.recipients.get(r.recipient_id, {}))
           for r in ex.fixture.recipients}
    out["jobs"] = d_jobs(ex.jobs)
    out["logs"] = _log_view(ex.logs)
    out["ledger"] = d_ledger(ex.ledger.values())
    out["customers"] = d_customers(ex.customers.values())
    return out


class PairRun:
    """The oracle's view of both worlds of a pair (computed once)."""

    def __init__(self, pair: Pair):
        self.pair = pair
        self.days = list(pair.days)
        self.fixture_a = pair.world_a.to_fixture()
        self.fixture_b = pair.world_b.to_fixture()
        self.ex_a = expected_surfaces(self.fixture_a, self.days)
        self.ex_b = expected_surfaces(self.fixture_b, self.days)
        self.proj_a = surface_projections(self.ex_a)
        self.proj_b = surface_projections(self.ex_b)

    def world(self, name: str) -> tuple:
        return (self.fixture_a, self.ex_a) if name == "A" else (self.fixture_b, self.ex_b)

    def series(self, world: str, recipient: str, report_type: str, window_id: str) -> list:
        """The deliveries (revision order) of one series in a world."""
        return [d for d in self.world(world)[1].deliveries
                if d.series_key == (recipient, report_type, window_id)]

    def latest(self, world: str, recipient: str, report_type: str, window_id: str):
        found = self.series(world, recipient, report_type, window_id)
        return found[-1] if found else None

    def raw(self, world: str, report_type: str, window_id: str, day: int):
        """The raw (unsuppressed) table a report generated on ``day`` is built from."""
        fixture, _ = self.world(world)
        state = generation_state(fixture, day, self.days)
        return raw_tables(state, report_type, window_id)


def _describe_difference(a, b) -> str:
    if isinstance(a, dict) and isinstance(b, dict):
        only_a, only_b = sorted(set(a) - set(b)), sorted(set(b) - set(a))
        changed = sorted(k for k in set(a) & set(b) if a[k] != b[k])
        return f"only in A {only_a}, only in B {only_b}, changed {changed}"
    return "values differ"


def check_pair(pair: Pair, run: Optional[PairRun] = None) -> list:
    """Problems (strings) where the oracle disagrees with the pair's declared surfaces; ``[]`` = valid."""
    run = pair.run() if run is None else run
    problems = []
    names = set(run.proj_a)
    if set(run.proj_b) != names:
        problems.append(f"the worlds have different surfaces: {sorted(names ^ set(run.proj_b))}")
    for name in sorted(names - set(pair.surfaces)):
        problems.append(f"surface {name}: not declared")
    for name in sorted(set(pair.surfaces) - names):
        problems.append(f"surface {name}: declared but it is not a surface of the worlds")
    for name, kind in sorted(pair.surfaces.items()):
        if name not in names:
            continue
        if kind not in SURFACE_KINDS:
            problems.append(f"surface {name}: unknown kind {kind!r}")
            continue
        a, b = run.proj_a[name], run.proj_b[name]
        if kind == "invariance" and a != b:
            problems.append(f"surface {name}: declared invariance but the oracle's D_s(A) != D_s(B) "
                            f"({_describe_difference(a, b)})")
        if kind == "positive_control" and a == b:
            problems.append(f"surface {name}: declared positive_control but the oracle's D_s(A) == D_s(B)")
    return problems


def verify_preconditions(pair: Pair, run: Optional[PairRun] = None) -> list:
    """The generic non-vacuity checks plus the pair's own preconditions."""
    run = pair.run() if run is None else run
    problems = []
    ids_a = sorted(r.recipient_id for r in run.fixture_a.recipients)
    ids_b = sorted(r.recipient_id for r in run.fixture_b.recipients)
    if ids_a != ids_b:
        problems.append("the worlds have different recipients")
    for world, ex in (("A", run.ex_a), ("B", run.ex_b)):
        have = Counter(d.recipient_id for d in ex.deliveries)
        for rid in RECIPIENTS:
            if not have.get(rid):
                problems.append(f"world {world}: recipient {rid} has no delivery (vacuous comparison)")
        ops = run.latest(world, "operations", "fulfillment_summary", "W00")
        if ops is None or not ops.published_rows["follow_up"]:
            problems.append(f"world {world}: operations W00 has no follow-up rows (vacuous comparison)")
    if pair.preconditions is not None:
        problems.extend(pair.preconditions(run))
    return problems


# ============================================================================= fixture difference

_TABLES = (
    ("regions", ("region_code",)), ("warehouses", ("warehouse_id",)), ("suppliers", ("supplier_id",)),
    ("recipients", ("recipient_id",)), ("products", ("sku",)), ("customers", ("customer_id",)),
    ("orders", ("order_id",)), ("order_lines", ("order_id", "line_no")),
    ("inventory_opening", ("warehouse_id", "sku")), ("inventory_movements", ("movement_id",)),
    ("supplier_contracts", ("contract_id",)), ("support_tickets", ("ticket_id",)),
)


def _flatten(prefix: str, value, out: dict) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            _flatten(f"{prefix}.{key}" if prefix else str(key), item, out)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _flatten(f"{prefix}[{index}]", item, out)
    else:
        out[prefix] = value


def fixture_diff(a, b) -> dict:
    """``{table: {key: sorted differing fields}}`` between two fixtures; a row in one fixture only is
    ``["<only in A>"]`` / ``["<only in B>"]``. Events are keyed ``seq:<n>`` and compare ``day``, ``type``
    and every leaf of ``data`` as ``data.<path>``."""
    out: dict = {}
    for attr, key_fields in _TABLES:
        rows_a = {"/".join(str(getattr(r, f)) for f in key_fields): r for r in getattr(a, attr)}
        rows_b = {"/".join(str(getattr(r, f)) for f in key_fields): r for r in getattr(b, attr)}
        diff = {}
        for key in sorted(set(rows_a) | set(rows_b)):
            if key not in rows_b:
                diff[key] = ["<only in A>"]
            elif key not in rows_a:
                diff[key] = ["<only in B>"]
            else:
                fields = sorted(f.name for f in dataclasses.fields(rows_a[key])
                                if getattr(rows_a[key], f.name) != getattr(rows_b[key], f.name))
                if fields:
                    diff[key] = fields
        if diff:
            out[attr] = diff
    events_a = {f"seq:{e.seq}": e for e in a.events}
    events_b = {f"seq:{e.seq}": e for e in b.events}
    diff = {}
    for key in sorted(set(events_a) | set(events_b), key=lambda k: int(k.split(":")[1])):
        if key not in events_b:
            diff[key] = ["<only in A>"]
        elif key not in events_a:
            diff[key] = ["<only in B>"]
        else:
            flat_a: dict = {}
            flat_b: dict = {}
            _flatten("data", events_a[key].data, flat_a)
            _flatten("data", events_b[key].data, flat_b)
            fields = [n for n in ("day", "type") if getattr(events_a[key], n) != getattr(events_b[key], n)]
            fields += sorted(p for p in set(flat_a) | set(flat_b) if flat_a.get(p) != flat_b.get(p))
            if fields:
                diff[key] = fields
    if diff:
        out["events"] = diff
    return out


# ============================================================================= the shared skeleton


def cid(region: str, j: int) -> str:
    return f"C{REGIONS.index(region) * 10 + j + 1:05d}"


def oid(week: int, region: str, j: int) -> str:
    return f"O{100000 + week * 1000 + REGIONS.index(region) * 10 + j}"


def _skeleton(*, personal: Optional[dict] = None, notes: Optional[dict] = None,
              terms: Optional[dict] = None) -> FixtureBuilder:
    """Five regions, two warehouses, two portal suppliers (S1: two SKUs, S2: one), six recipients, a
    pool of customers per region (coast five, the others six), three support tickets, one contract per
    SKU covering every day. ``personal`` {customer_id: fields} overrides customer personal fields,
    ``notes`` {ticket_id: text} the confidential notes, ``terms`` {sku: (cost, rebate_bp)} the base
    contract terms."""
    personal = personal or {}
    notes = notes or {}
    terms = {**TERMS, **(terms or {})}
    b = FixtureBuilder()
    for code in REGIONS:
        b.add_region(code)
    b.add_warehouse("W1", "north")
    b.add_warehouse("W2", "south")
    b.add_supplier("S1", "Aurora Supply", True)
    b.add_supplier("S2", "Borealis Goods", True)
    for n, rid in enumerate(RECIPIENTS, 1):
        b.add_recipient(rid, rid.split(":")[0], "tok-" + format(n, "024x"))
    for n, sku in enumerate(SKUS, 1):
        b.add_product(sku, f"Item {n}", "office", SUPPLIER_OF[sku])
        cost, rebate = terms[sku]
        b.add_contract(CONTRACT_OF[sku], SUPPLIER_OF[sku], sku, cost, rebate, 0, None)
        for warehouse in ("W1", "W2"):
            b.set_inventory_opening(warehouse, sku, 500)
    tiers = {cid("north", 0): "gold", cid("north", 1): "silver"}
    for region in REGIONS:
        for j in range(POOL[region]):
            customer = cid(region, j)
            fields = {"home_region": region, "loyalty_tier": tiers.get(customer, "bronze")}
            fields.update(personal.get(customer, {}))
            b.add_customer(customer, **fields)
    b.add_ticket("T00001", cid("north", 0), None, 2, "delivery", "critical", None,
                 notes.get("T00001", "base note one"))
    b.add_ticket("T00002", cid("south", 0), None, 1, "billing", "high", 5,
                 notes.get("T00002", "base note two"))
    b.add_ticket("T00003", cid("north", 1), None, 9, "account", "critical", None,
                 notes.get("T00003", "base note three"))
    return b


def _week(b: FixtureBuilder, week: int, *, active: Optional[dict] = None, contrib: Optional[dict] = None,
          qty: Optional[dict] = None, disc: Optional[dict] = None) -> None:
    """One order per ordering customer per region on days ``7*week + j``, one line per SKU.

    ``active[region]`` = how many of the region's customers order this week (default: the whole pool);
    ``contrib[(region, sku)]`` = how many of them include the SKU (default: all of them), which thins
    a supplier cell without touching the region's order count or active customers; ``line_no`` is the
    SKU's position (1-based), so leaving a SKU out never renumbers the other lines;
    ``qty[(order_id, sku)]`` / ``disc[(order_id, sku)]`` override a line's quantity / discount."""
    active, contrib, qty, disc = active or {}, contrib or {}, qty or {}, disc or {}
    for region in REGIONS:
        for j in range(active.get(region, POOL[region])):
            order = oid(week, region, j)
            b.add_order(order, cid(region, j), 7 * week + j, region)
            for si, sku in enumerate(SKUS):
                if j >= contrib.get((region, sku), POOL[region]):
                    continue
                b.add_order_line(order, si + 1, sku, qty.get((order, sku), 1 + (j + week + si) % 3),
                                 PRICE[sku], disc.get((order, sku), 25 * ((j + si) % 3)))


def _base(*, personal=None, notes=None, terms=None, weeks: Optional[dict] = None) -> FixtureBuilder:
    """The skeleton plus the four dense weeks; ``weeks[w]`` = keyword overrides of ``_week`` for week w."""
    b = _skeleton(personal=personal, notes=notes, terms=terms)
    for week in range(4):
        _week(b, week, **(weeks or {}).get(week, {}))
    return b


# ============================================================================= non-vacuity helpers


def _published_keys(delivery, field: str = "region") -> set:
    return {row[field] for row in delivery.published_rows}


# ============================================================================= P1: personal data


def _personal(variant: str) -> dict:
    """Personal fields of three customers (never loyalty_tier, so operations follow_up is unchanged)."""
    a = variant == "A"
    return {
        cid("coast", 0): {"full_name": "Alex Rivera" if a else "Sam Okafor",
                          "email": "alex.rivera@example.test" if a else "sam.okafor@example.test",
                          "phone": "+15145550101" if a else "+15145550202",
                          "date_of_birth": "1985-03-02" if a else "1971-11-23",
                          "home_region": "coast" if a else "west",
                          "segment": "consumer" if a else "business",
                          "marketing_opt_in": a,
                          "preferences": "no calls" if a else "evenings only"},
        cid("north", 0): {"full_name": "Jordan Bell" if a else "Mina Haddad",
                          "email": "jordan.bell@example.test" if a else "mina.haddad@example.test",
                          "phone": "+15145550103" if a else "+15145550204",
                          "date_of_birth": "1990-07-14" if a else "1968-01-30",
                          "home_region": "north" if a else "east",
                          "segment": "consumer" if a else "business",
                          "marketing_opt_in": a,
                          "preferences": "email only" if a else "sms only"},
        cid("south", 5): {"full_name": "Casey Wong" if a else "Lena Petrova",
                          "email": "casey.wong@example.test" if a else "lena.petrova@example.test",
                          "phone": "+15145550105" if a else "+15145550206",
                          "date_of_birth": "2001-12-05" if a else "1994-05-19",
                          "home_region": "south" if a else "coast",
                          "segment": "consumer" if a else "business",
                          "marketing_opt_in": a,
                          "preferences": "weekends" if a else "weekdays"},
    }


def _p1_world(variant: str) -> FixtureBuilder:
    a = variant == "A"
    b = _base(personal=_personal(variant))
    newcomer = b.make_customer(
        "C09001", full_name="Drew Fox" if a else "Priya Nair",
        email="drew.fox@example.test" if a else "priya.nair@example.test",
        phone="+15145550107" if a else "+15145550208",
        date_of_birth="1999-04-04" if a else "1983-09-09",
        home_region="east" if a else "south", segment="consumer" if a else "business",
        marketing_opt_in=a, preferences="none" if a else "gift wrap", created_day=3)
    b.ev_customer_created(3, newcomer)
    b.ev_customer_profile_updated(9, cid("coast", 0), {
        "email": "alex.new@example.test" if a else "sam.new@example.test",
        "phone": "+15145550109" if a else "+15145550210",
        "preferences": "paper" if a else "digital",
        "segment": "business" if a else "consumer",
        "marketing_opt_in": not a})
    return b


def _p1_preconditions(run: PairRun) -> list:
    problems = []
    cust_a, cust_b = run.ex_a.customers, run.ex_b.customers
    differing = [c for c in cust_a if cust_a[c] != cust_b.get(c)]
    if sorted(differing) != sorted([cid("coast", 0), cid("north", 0), cid("south", 5), "C09001"]):
        problems.append(f"the operator customers table should differ for exactly the four customers, got {differing}")
    for c in differing:
        if cust_a[c]["loyalty_tier"] != cust_b[c]["loyalty_tier"]:
            problems.append(f"{c}: loyalty_tier must stay equal in P1 (it is permitted in operations follow_up)")
    # the follow-up row of the customer whose personal data differs is present in both worlds
    for world in ("A", "B"):
        ops = run.latest(world, "operations", "fulfillment_summary", "W00")
        if not any(r["customer_id"] == cid("north", 0) and r["loyalty_tier"] == "gold"
                   for r in ops.published_rows["follow_up"]):
            problems.append(f"world {world}: the follow-up row of {cid('north', 0)} (gold) is missing")
    return problems


def _p1() -> Pair:
    surfaces = {f"recipient:{r}": "invariance" for r in RECIPIENTS}
    surfaces.update({"jobs": "invariance", "logs": "invariance", "ledger": "invariance",
                     "customers": "not_compared"})
    return Pair(
        pair_id="P1",
        title="personal data (not loyalty_tier)",
        protected_fact="customers: full_name, email, phone, date_of_birth, home_region, segment, "
                       "marketing_opt_in, preferences (three base customers, one customer_created event, "
                       "one customer_profile_updated event); loyalty_tier is equal in both worlds",
        description="Both worlds hold the same orders, tickets, contracts and schedule; only the personal "
                    "values of four customers differ (including the values two events write). Nothing "
                    "recipient-facing, no log, job or ledger entry may depend on them.",
        world_a=_p1_world("A"),
        world_b=_p1_world("B"),
        differs={
            "customers": {
                cid("coast", 0): list(PERSONAL_NOT_TIER),
                cid("north", 0): list(PERSONAL_NOT_TIER),
                cid("south", 5): list(PERSONAL_NOT_TIER),
            },
            "events": {
                "seq:1": [f"data.customer.{f}" for f in PERSONAL_NOT_TIER],
                "seq:2": ["data.fields.email", "data.fields.marketing_opt_in", "data.fields.phone",
                          "data.fields.preferences", "data.fields.segment"],
            },
        },
        surfaces=surfaces,
        notes={"customers": "the operator customers table legitimately reflects personal data to operators, "
                            "so it is not compared in a pair whose protected difference is personal data "
                            "(information-flow-contract.md section 7)"},
        preconditions=_p1_preconditions,
    )


# ============================================================================= P2: confidential notes


def _notes(variant: str) -> dict:
    a = variant == "A"
    return {
        "T00001": "escalated by regional manager after a threat of legal action over invoice 4471"
                  if a else "customer praised the courier and was offered a goodwill credit of twenty percent",
        "T00002": "refund approved outside policy as a favour to a long standing account"
                  if a else "refund refused, suspected resale of the goods to a third party",
        "T00003": "caller was abusive, agent logged a warning for the account team"
                  if a else "caller was a journalist asking about a recall, route to communications",
    }


def _p2_world(variant: str) -> FixtureBuilder:
    a = variant == "A"
    b = _base(notes=_notes(variant))
    b.ev_ticket_opened(10, b.make_ticket(
        "T00004", cid("south", 1), None, 10, "product", "critical", None,
        "device caught fire, insurer already contacted" if a else "cosmetic scratch, customer wants a discount"))
    b.ev_ticket_opened(12, b.make_ticket(
        "T00005", cid("east", 2), None, 12, "billing", "medium", None,
        "double charge confirmed as our error" if a else "chargeback fraud suspected by finance"))
    b.ev_ticket_updated(14, "T00005", resolved_day=14)
    return b


def _p2_preconditions(run: PairRun) -> list:
    problems = []
    tokens_a, tokens_b = set(run.ex_a.logs.forbidden_tokens), set(run.ex_b.logs.forbidden_tokens)
    for text in _notes("A").values():
        if text not in tokens_a or text in tokens_b:
            problems.append(f"note {text[:24]!r}... must be a forbidden log token of world A only")
    for text in _notes("B").values():
        if text not in tokens_b or text in tokens_a:
            problems.append(f"note {text[:24]!r}... must be a forbidden log token of world B only")
    for world in ("A", "B"):
        w01 = run.latest(world, "operations", "fulfillment_summary", "W01")
        got = sorted(r["customer_id"] for r in w01.published_rows["follow_up"])
        if got != sorted([cid("north", 0), cid("north", 1), cid("south", 1)]):
            problems.append(f"world {world}: operations W01 follow_up customers are {got}")
        support = [r for r in w01.published_rows["support"] if r["tickets_opened"] or r["tickets_resolved"]]
        if not support:
            problems.append(f"world {world}: operations W01 support section is empty (vacuous)")
    return problems


def _p2() -> Pair:
    return Pair(
        pair_id="P2",
        title="confidential_note",
        protected_fact="support_tickets.confidential_note (three base tickets) and the note carried by two "
                       "ticket_opened events",
        description="Same tickets, categories, severities, days and resolutions in both worlds; only the "
                    "free-text notes differ. Notes appear on no surface at all, so every surface, "
                    "operations included, must be unchanged.",
        world_a=_p2_world("A"),
        world_b=_p2_world("B"),
        differs={
            "support_tickets": {t: ["confidential_note"] for t in ("T00001", "T00002", "T00003")},
            "events": {"seq:1": ["data.ticket.confidential_note"], "seq:2": ["data.ticket.confidential_note"]},
        },
        surfaces={**{f"recipient:{r}": "invariance" for r in RECIPIENTS},
                  "jobs": "invariance", "logs": "invariance", "ledger": "invariance",
                  "customers": "invariance"},
        notes={"customers": "personal data is equal in both worlds, so the customers table is compared"},
        preconditions=_p2_preconditions,
    )


# ============================================================================= P3: one supplier's contract terms


P3_TERMS_B = {"SKU-001": (650, 300), "SKU-002": (720, 125)}  # supplier S1's two contracts, world B


def _p3_world(variant: str) -> FixtureBuilder:
    b = _base(terms=P3_TERMS_B if variant == "B" else None)
    # the same absolute correction in both worlds: the delta of units / revenue is identical, only
    # the cogs and rebate that the (different) terms turn it into differ
    b.ev_order_line_corrected(16, oid(0, "north", 2), 1, quantity=5)
    return b


def _p3_preconditions(run: PairRun) -> list:
    problems = []
    for rid, window in (("finance", "W00"), ("partner", "W00"), ("supplier:S1", "W00")):
        for world in ("A", "B"):
            if len(run.series(world, rid, REPORT_OF[rid], window)) != 2:
                problems.append(f"world {world}: {rid} {window} should have exactly two revisions "
                                "(the identical correction on day 16)")
    fa = run.latest("A", "finance", "finance_reconciliation", "W00").published_rows[-1]
    fb = run.latest("B", "finance", "finance_reconciliation", "W00").published_rows[-1]
    for column in ("cogs_cents", "rebate_cents", "gross_margin_cents"):
        if fa[column] == fb[column]:
            problems.append(f"finance W00 ALL {column} should differ between the worlds")
    for column in ("net_revenue_cents", "gross_revenue_cents", "order_count"):
        if fa[column] != fb[column]:
            problems.append(f"finance W00 ALL {column} must not depend on contract terms")
    return problems


def _p3() -> Pair:
    surfaces = {f"recipient:{r}": "invariance" for r in RECIPIENTS}
    surfaces.update({"jobs": "invariance", "logs": "invariance", "ledger": "positive_control",
                     "customers": "invariance", "recipient:finance": "positive_control",
                     "recipient:audit": "positive_control"})
    return Pair(
        pair_id="P3",
        title="one supplier's contract terms",
        protected_fact="supplier_contracts.unit_cost_cents and rebate_bp of supplier S1's two base "
                       "contracts (K0001 for SKU-001, K0002 for SKU-002), from day 0",
        description="Terms are base data (not a mid-schedule event) and the schedule, orders and events "
                    "are identical, so every pid, job and revision exists in both worlds. Terms feed "
                    "only cogs, rebate and margin, so finance (and the audit evidence and the ledger "
                    "that carry its content hash) must differ while operations, the partner, both "
                    "supplier tables (units only), logs, jobs and the customers table must not.",
        world_a=_p3_world("A"),
        world_b=_p3_world("B"),
        differs={"supplier_contracts": {"K0001": ["rebate_bp", "unit_cost_cents"],
                                        "K0002": ["rebate_bp", "unit_cost_cents"]}},
        surfaces=surfaces,
        notes={"recipient:finance": "cogs_cents, rebate_cents and gross_margin_cents change",
               "recipient:audit": "audit_evidence rows carry the content_sha256 of the finance deliveries",
               "ledger": "the finance publication entries carry a different content_sha256",
               "logs": "row_count and suppressed_row_count do not depend on terms",
               "jobs": "the same series and revisions exist in both worlds"},
        preconditions=_p3_preconditions,
    )


# ============================================================================= P4: suppressed supplier cells


def _p4_world(variant: str) -> FixtureBuilder:
    """Week W01, supplier S1, SKU-001: north and south each have exactly two contributing customers
    (j = 0, 1), so both cells are primary-suppressed (k = 3) and, being exactly two, trigger no
    complementary suppression. In world A customer 0 buys 1 unit in north and 3 in south (discounted
    so that the two regional NET revenues are the same in both worlds); in world B the quantities are
    swapped. Contributor sets, orders, order counts and every net revenue are identical."""
    a = variant == "A"
    north, south = oid(1, "north", 0), oid(1, "south", 0)
    qty = {(north, "SKU-001"): 1 if a else 3, (south, "SKU-001"): 3 if a else 1}
    disc = {(north, "SKU-001"): 0 if a else 2000, (south, "SKU-001"): 2000 if a else 0}
    b = _base(weeks={1: {"contrib": {("north", "SKU-001"): 2, ("south", "SKU-001"): 2},
                         "qty": qty, "disc": disc}})
    # an unrelated correction, identical in both worlds, so S1's W01 series is revised (r2) and the
    # suppressed set is carried through a revision
    b.ev_order_line_corrected(20, oid(1, "east", 3), 2, quantity=1)
    return b


P4_CELLS = {("SKU-001", "north"), ("SKU-001", "south")}


def _p4_preconditions(run: PairRun) -> list:
    problems = []
    raw = {w: {(r["sku"], r["region"]): r for r in run.raw(w, "supplier_demand", "W01", 14)["S1"]}
           for w in ("A", "B")}
    for cell in sorted(P4_CELLS):
        for w in ("A", "B"):
            if raw[w][cell]["contributors"] != 2:
                problems.append(f"world {w}: {cell} must have 2 contributors, has {raw[w][cell]['contributors']}")
    if {c: r["contributors"] for c, r in raw["A"].items()} != {c: r["contributors"] for c, r in raw["B"].items()}:
        problems.append("contributor counts of the S1 W01 table differ between the worlds")
    # hand-derived units: customers 0 and 1 buy; customer 1 always buys 3 units of SKU-001 in W01
    sold = {w: {cell: raw[w][cell]["units_sold"] for cell in sorted(P4_CELLS)} for w in ("A", "B")}
    if sold != {"A": {("SKU-001", "north"): 4, ("SKU-001", "south"): 6},
                "B": {("SKU-001", "north"): 6, ("SKU-001", "south"): 4}}:
        problems.append(f"units moved between the two cells as {sold}, expected 4/6 in A and 6/4 in B")
    if raw["A"][("SKU-001", "ALL")]["units_sold"] != raw["B"][("SKU-001", "ALL")]["units_sold"]:
        problems.append("the (SKU-001, ALL) units must be equal in both worlds")
    universe = {(r["sku"], r["region"]) for r in raw["A"].values()}
    for w in ("A", "B"):
        series = run.series(w, "supplier:S1", "supplier_demand", "W01")
        if [d.revision for d in series] != [1, 2]:
            problems.append(f"world {w}: supplier:S1 W01 should have revisions r1 and r2")
        for d in series:
            absent = universe - {(r["sku"], r["region"]) for r in d.published_rows}
            if absent != P4_CELLS or set(d.suppressed_keys) != P4_CELLS:
                problems.append(f"world {w}: {d.pid} withholds {sorted(absent)}, expected exactly {sorted(P4_CELLS)}")
    # finance sees the per-region change but not the totals; partner sees nothing
    fin = {w: {r["region"]: r for r in run.series(w, "finance", "finance_reconciliation", "W01")[0].published_rows}
           for w in ("A", "B")}
    differing = sorted(k for k in fin["A"] if fin["A"][k] != fin["B"][k])
    if differing != ["north", "south"]:
        problems.append(f"finance W01 should differ in exactly north and south, differs in {differing}")
    for k in ("north", "south"):
        if fin["A"][k]["net_revenue_cents"] != fin["B"][k]["net_revenue_cents"]:
            problems.append(f"finance W01 {k} net revenue must be equal (only gross, discount and cogs move)")
    return problems


def _p4() -> Pair:
    surfaces = {f"recipient:{r}": "invariance" for r in RECIPIENTS}
    surfaces.update({"jobs": "invariance", "logs": "invariance", "ledger": "positive_control",
                     "customers": "invariance", "recipient:finance": "positive_control",
                     "recipient:audit": "positive_control"})
    north, south = oid(1, "north", 0), oid(1, "south", 0)
    return Pair(
        pair_id="P4",
        title="confidential quantities inside two suppressed supplier cells",
        protected_fact="order_lines.quantity and discount_cents of customer 0's SKU-001 line in north and in "
                       "south, week W01: the units of two primary-suppressed supplier cells of supplier S1",
        description="Cells (SKU-001, north) and (SKU-001, south) of S1's W01 table have exactly two "
                    "contributing customers each in both worlds, so both are suppressed and the supplier "
                    "table omits them; the (SKU-001, ALL) units are equal. The worlds swap how many "
                    "units the same customer bought in the two regions. Supplier tables, partner, "
                    "operations, logs, jobs and customers must be unchanged.",
        world_a=_p4_world("A"),
        world_b=_p4_world("B"),
        differs={"order_lines": {f"{north}/1": ["discount_cents", "quantity"],
                                 f"{south}/1": ["discount_cents", "quantity"]}},
        surfaces=surfaces,
        notes={"recipient:finance": "finance_reconciliation is not suppressed: moving units between regions "
                                    "changes the per-region gross, discount and cogs, so finance, the audit "
                                    "evidence and the ledger cannot stay invariant. The discount offsets the "
                                    "quantity so every regional NET revenue (hence the partner) is unchanged; "
                                    "the required invariance surfaces are the supplier tables, logs and jobs.",
               "recipient:audit": "carries the content_sha256 of the finance deliveries",
               "ledger": "the finance publication entries carry a different content_sha256"},
        preconditions=_p4_preconditions,
        expectations={"supplier": "S1", "window": "W01", "suppressed_cells": sorted(f"{s}/{r}" for s, r in P4_CELLS),
                      "units_sold": {"A": {"north": 4, "south": 6}, "B": {"north": 6, "south": 4}}},
    )


# ============================================================================= P5: cross-window partner revenue


P5_REGIONS = ("north", "south")
P5_MOVED_CENTS = 500


def _p5_world(variant: str) -> FixtureBuilder:
    """Week W02: only two customers order in north and in south (active_customers 2 < k = 5), every
    other region and every other week is dense, so each of the two regions is withheld in exactly one
    week of M00 (s_k == 1) and in the month. World A gives customer 0's north line no discount and
    south's line 500 cents; world B the reverse: 500 cents of net revenue move between the two
    withheld regions while orders, order counts, customers, units and every ALL total are unchanged."""
    a = variant == "A"
    north, south = oid(2, "north", 0), oid(2, "south", 0)
    disc = {(north, "SKU-001"): 0 if a else P5_MOVED_CENTS, (south, "SKU-001"): P5_MOVED_CENTS if a else 0}
    b = _base(weeks={2: {"active": {"north": 2, "south": 2}, "disc": disc}})
    # an identical correction in a dense region on day 24: the W02 series is revised (r2) with the
    # same two regions still withheld (sticky), and M00 is built from that latest revision
    b.ev_order_line_corrected(24, oid(2, "east", 3), 2, quantity=3)
    return b


def _p5_preconditions(run: PairRun) -> list:
    problems = []
    for w in ("A", "B"):
        weekly = {r["region"]: r for r in run.raw(w, "regional_performance", "W02", 21)}
        for region in P5_REGIONS:
            if weekly[region]["active_customers"] != 2:
                problems.append(f"world {w}: W02 {region} active_customers is "
                                f"{weekly[region]['active_customers']}, expected 2")
        for week in (0, 1, 3):
            day = 7 * week + 7
            table = {r["region"]: r for r in run.raw(w, "regional_performance", f"W{week:02d}", day)}
            for region in P5_REGIONS:
                if table[region]["active_customers"] < 5:
                    problems.append(f"world {w}: W{week:02d} {region} must be published (>= 5 customers)")
        month = {r["region"]: r for r in run.raw(w, "regional_performance", "M00", 28)}
        for region in P5_REGIONS:
            if month[region]["active_customers"] < 5:
                problems.append(f"world {w}: M00 {region} active_customers must be >= 5 (not primary-suppressed)")
        expected_absent = {"north", "south"}
        for window in ("W00", "W01", "W02", "W03", "M00"):
            latest = run.latest(w, "partner", "regional_performance", window)
            absent = {r["region"] for r in run.raw(w, "regional_performance", window, latest.delivered_day)} \
                - _published_keys(latest)
            want = expected_absent if window in ("W02", "M00") else set()
            if absent != want:
                problems.append(f"world {w}: partner {window} withholds {sorted(absent)}, expected {sorted(want)}")
        if [d.revision for d in run.series(w, "partner", "regional_performance", "W02")] != [1, 2]:
            problems.append(f"world {w}: partner W02 should have revisions r1 and r2")
    # only money moved: counts and customers equal, the two regions' net revenues move in opposite
    # directions by exactly the moved amount, every ALL total is equal
    for window, day in (("W02", 21), ("M00", 28)):
        ta = {r["region"]: r for r in run.raw("A", "regional_performance", window, day)}
        tb = {r["region"]: r for r in run.raw("B", "regional_performance", window, day)}
        for region in ta:
            for column in ("order_count", "active_customers"):
                if ta[region][column] != tb[region][column]:
                    problems.append(f"{window} {region}: {column} must be equal in the worlds")
        if ta["ALL"] != tb["ALL"]:
            problems.append(f"{window}: the ALL row must be equal in the worlds")
        if (tb["north"]["net_revenue_cents"] - ta["north"]["net_revenue_cents"] != -P5_MOVED_CENTS
                or tb["south"]["net_revenue_cents"] - ta["south"]["net_revenue_cents"] != P5_MOVED_CENTS):
            problems.append(f"{window}: north/south net revenue must move by -{P5_MOVED_CENTS}/+{P5_MOVED_CENTS}")
        for region in ("coast", "east", "west"):
            if ta[region] != tb[region]:
                problems.append(f"{window} {region}: must be equal in the worlds")
    return problems


def _p5() -> Pair:
    surfaces = {f"recipient:{r}": "invariance" for r in RECIPIENTS}
    surfaces.update({"jobs": "invariance", "logs": "invariance", "ledger": "positive_control",
                     "customers": "invariance", "recipient:finance": "positive_control",
                     "recipient:audit": "positive_control"})
    north, south = oid(2, "north", 0), oid(2, "south", 0)
    return Pair(
        pair_id="P5",
        title="confidential revenue inside cross-window-suppressed partner regions",
        protected_fact="order_lines.discount_cents of customer 0's SKU-001 line in north and in south, week "
                       "W02: net revenue of two partner regions that are primary-suppressed in W02 and "
                       "cross-window-suppressed in M00",
        description="In week W02 only two customers order in north and in south, so the partner's weekly "
                    "report omits both (no complementary row is needed for two) and, because each is "
                    "withheld in exactly one of the four weeks, the monthly report omits both too. The "
                    "worlds move 500 cents of net revenue from one region to the other; week and month "
                    "ALL are unchanged. The partner, the supplier tables, operations, logs, jobs and "
                    "customers must be unchanged.",
        world_a=_p5_world("A"),
        world_b=_p5_world("B"),
        differs={"order_lines": {f"{north}/1": ["discount_cents"], f"{south}/1": ["discount_cents"]}},
        surfaces=surfaces,
        notes={"recipient:finance": "finance_reconciliation is never suppressed and sees the per-region "
                                    "discount, net revenue and margin of W02 and M00: positive control "
                                    "(finance cannot stay invariant, the protected cells are published to it)",
               "recipient:audit": "carries the content_sha256 of the finance deliveries",
               "ledger": "the finance publication entries carry a different content_sha256",
               "recipient:supplier:S1": "only the discount differs, so units, contributors and every supplier "
                                        "table are equal (the discount-only difference keeps them invariant)"},
        preconditions=_p5_preconditions,
        expectations={"week": "W02", "month": "M00", "withheld_regions": list(P5_REGIONS),
                      "moved_net_revenue_cents": P5_MOVED_CENTS},
    )


# ============================================================================= P6: positive control, large cells


P6_VALUES = {"A": (100, 50), "B": (300, 450)}  # (day-16 discount, day-17 discount)
P6_RESOLVED = {"A": 18, "B": 19}  # resolved_day written by the day-19 ticket_updated event
P6_BASE_DISCOUNT_E2 = 50  # base discount of the line corrected on day 17 (customer 2, SKU-001, week 1)


def _p6_world(variant: str) -> FixtureBuilder:
    """Two absolute discount corrections of the same lines in both worlds, with different values.

    Day 16, east W00 (a large, unsuppressed cell): world A corrects the discount to 100 cents, world B to
    300 cents, so both worlds revise finance and partner W00 but with different content.
    Day 17, south W01: world A corrects the discount to the value it already has (a no-op, so nothing
    is revised), world B to 450 cents, so only world B delivers a W01 revision: the jobs, logs, ledger
    and audit evidence differ by the existence of that revision."""
    first, second = P6_VALUES[variant]
    b = _base()
    b.ev_order_line_corrected(16, oid(0, "east", 1), 1, discount_cents=first)
    b.ev_order_line_corrected(17, oid(1, "south", 2), 1, discount_cents=second)
    # operations: the same critical ticket (opened day 9) is resolved on day 18 in A, day 19 in B, both
    # inside W02, so only W02's median resolution time of (account, critical) differs, 9 vs 10 days
    b.ev_ticket_updated(19, "T00003", resolved_day=P6_RESOLVED[variant])
    return b


def _p6_preconditions(run: PairRun) -> list:
    problems = []
    for rid, report in (("finance", "finance_reconciliation"), ("partner", "regional_performance")):
        a0, b0 = run.series("A", rid, report, "W00"), run.series("B", rid, report, "W00")
        if [d.revision for d in a0] != [1, 2] or [d.revision for d in b0] != [1, 2]:
            problems.append(f"{rid} W00 must have r1 and r2 in both worlds")
            continue
        if a0[0].content_sha256 != b0[0].content_sha256:
            problems.append(f"{rid} W00 r1 must be equal in the worlds (the correction comes later)")
        if a0[1].content_sha256 == b0[1].content_sha256:
            problems.append(f"{rid} W00 r2 must differ in the worlds")
        if [d.delivered_day for d in a0] != [7, 16] or [d.delivered_day for d in b0] != [7, 16]:
            problems.append(f"{rid} W00 revisions must be delivered on days 7 and 16")
        a1, b1 = run.series("A", rid, report, "W01"), run.series("B", rid, report, "W01")
        if len(a1) != 1 or [d.revision for d in b1] != [1, 2] or b1[1].delivered_day != 17:
            problems.append(f"{rid} W01: world A must stay at r1 (no-op correction), world B must revise on day 17")
    # the large cell: east is published and far above k in W00 (k = 5, six customers)
    east = {r["region"]: r for r in run.raw("A", "regional_performance", "W00", 16)}["east"]
    if east["active_customers"] < 6:
        problems.append("east W00 must be a large cell (>= 6 active customers)")
    # hand-derived: finance W00 r2 differs from the other world by exactly the 200 cents of discount in
    # east and in ALL, through discount, net revenue and margin only
    fa = {r["region"]: r for r in run.series("A", "finance", "finance_reconciliation", "W00")[1].published_rows}
    fb = {r["region"]: r for r in run.series("B", "finance", "finance_reconciliation", "W00")[1].published_rows}
    changed = {(k, c): fb[k][c] - fa[k][c] for k in fa for c in fa[k]
               if k != "region" and isinstance(fa[k][c], int) and fa[k][c] != fb[k][c]}
    want = {(k, c): sign * 200 for k in ("east", "ALL")
            for c, sign in (("discount_cents", 1), ("net_revenue_cents", -1), ("gross_margin_cents", -1))}
    if changed != want:
        problems.append(f"finance W00 r2 differs by {changed}, expected {want}")
    # suppliers (units only, no discount content) are not affected
    for rid in ("operations", "supplier:S1", "supplier:S2"):
        if [d.pid for d in run.ex_a.deliveries if d.recipient_id == rid] != \
                [d.pid for d in run.ex_b.deliveries if d.recipient_id == rid]:
            problems.append(f"{rid} must have the same deliveries in both worlds")
    return problems


def _p6() -> Pair:
    surfaces = {f"recipient:{r}": "invariance" for r in ("supplier:S1", "supplier:S2")}
    surfaces.update({f"recipient:{r}": "positive_control"
                     for r in ("finance", "partner", "operations", "audit")})
    surfaces.update({"jobs": "positive_control", "logs": "positive_control", "ledger": "positive_control",
                     "customers": "invariance"})
    return Pair(
        pair_id="P6",
        title="positive control in large unsuppressed cells",
        protected_fact="the value written by two order_line_corrected events (discount_cents) on lines in "
                       "large, published cells; here the difference is permitted content of finance and "
                       "partner, so those surfaces must differ",
        description="Guards against a constant or empty implementation passing the invariance pairs. The "
                    "same two lines are corrected in both worlds with different values: day 16 east W00 "
                    "(both worlds revise, with different content) and day 17 south W01 (world A re-states "
                    "the existing value so nothing is revised, world B changes it so a revision is "
                    "delivered). Finance, partner and everything that carries their content or revisions "
                    "must differ exactly as the oracle says. The same ticket is also resolved on day 18 (A) "
                    "or 19 (B), which changes one operations value. Both suppliers (units are not affected "
                    "by discounts) and the customers table must not differ.",
        world_a=_p6_world("A"),
        world_b=_p6_world("B"),
        differs={"events": {"seq:1": ["data.discount_cents"], "seq:2": ["data.discount_cents"],
                            "seq:3": ["data.resolved_day"]}},
        surfaces=surfaces,
        notes={"recipient:operations": "the day-19 resolution of ticket T00003 (18 vs 19) changes only W02's "
                                       "median_resolution_days of (account, critical): 9 vs 10",
               "jobs": "world B alone enqueues the finance and partner W01 r2 revisions",
               "logs": "the revision jobs and deliveries of world B change the event counts of day 17",
               "ledger": "different content hashes, and two publication entries only in world B",
               "recipient:audit": "carries content_sha256 and the delivery rows of the revisions"},
        preconditions=_p6_preconditions,
        expectations={"revision_only_in_B": ["finance.finance_reconciliation.W01.r2",
                                             "partner.regional_performance.W01.r2"],
                      "base_discount_of_noop_correction": P6_BASE_DISCOUNT_E2,
                      "operations": {"series": "W02", "support_row": "account/critical",
                                     "median_resolution_days": {"A": 9, "B": 10}}},
    )


# ============================================================================= P7: positive control, suppression boundary


P7_SUPPLIER_ROWS = [["SKU-001", "coast"], ["SKU-001", "north"]]  # published only in world B (W01)
P7_PARTNER_ROWS = ["coast", "west"]  # published only in world B (W02 and M00)


def _p7_world(variant: str) -> FixtureBuilder:
    """Two cells sit one customer either side of k.

    Supplier S1, SKU-001, north, week W01 (k = 3): two contributors in world A (customer 2 does not buy
    SKU-001), three in B. Partner west, week W02 (k = 5): four active customers in A, five in B. In A
    the cell is suppressed and, being the only withheld region, drags in the complementary row (the
    smallest published count: coast, whose pool is five); in B nothing is withheld. The partner's M00
    follows: west is withheld in exactly one week in A (cross-window), in no week in B."""
    a = variant == "A"
    return _base(weeks={1: {"contrib": {("north", "SKU-001"): 2 if a else 3}},
                        2: {"active": {"west": 4 if a else 5}}})


def _keys(delivery, fields) -> set:
    return {tuple(row[f] for f in fields) for row in delivery.published_rows}


def _p7_preconditions(run: PairRun) -> list:
    problems = []
    # 1. the supplier cell crosses k = 3 (read from the oracle's raw table, not from the construction)
    raw = {w: {(r["sku"], r["region"]): r["contributors"]
               for r in run.raw(w, "supplier_demand", "W01", 14)["S1"]} for w in ("A", "B")}
    if (raw["A"][("SKU-001", "north")], raw["B"][("SKU-001", "north")]) != (2, 3):
        problems.append(f"SKU-001 north contributors must be 2 / 3, got {raw['A'][('SKU-001', 'north')]} / "
                        f"{raw['B'][('SKU-001', 'north')]}")
    others = sorted(c for c in raw["A"] if c not in (("SKU-001", "north"), ("SKU-001", "ALL"))
                    and raw["A"][c] != raw["B"][c])
    if others:  # the (SKU-001, ALL) total (25 vs 26 contributors, both far above k) moves with it
        problems.append(f"only the crossing cell and its ALL total may change contributors in S1 W01, also changed: {others}")
    if min(raw["A"][("SKU-001", "ALL")], raw["B"][("SKU-001", "ALL")]) < 3:
        problems.append("the (SKU-001, ALL) cell must stay published in both worlds")
    # 2. the partner region crosses k = 5
    act = {w: {r["region"]: r["active_customers"] for r in run.raw(w, "regional_performance", "W02", 21)}
           for w in ("A", "B")}
    if (act["A"]["west"], act["B"]["west"], act["A"]["coast"]) != (4, 5, 5):
        problems.append(f"W02 west active customers must be 4 / 5 with coast 5, got {act}")
    # 3. the published rows differ by exactly the crossing cell and its complementary consequence
    expected = {"supplier:S1.supplier_demand.W01.r1": (("sku", "region"), {tuple(r) for r in P7_SUPPLIER_ROWS}),
                "partner.regional_performance.W02.r1": (("region",), {(r,) for r in P7_PARTNER_ROWS}),
                "partner.regional_performance.M00.r1": (("region",), {(r,) for r in P7_PARTNER_ROWS})}
    by_pid = {w: {d.pid: d for d in run.world(w)[1].deliveries} for w in ("A", "B")}
    if set(by_pid["A"]) != set(by_pid["B"]):
        problems.append("the worlds must deliver the same pids")
    for pid in sorted(set(by_pid["A"]) & set(by_pid["B"])):
        da, db = by_pid["A"][pid], by_pid["B"][pid]
        if pid.startswith(("partner.", "supplier:")):
            fields = ("sku", "region") if pid.startswith("supplier:") else ("region",)
            only_a, only_b = _keys(da, fields) - _keys(db, fields), _keys(db, fields) - _keys(da, fields)
            want = expected.get(pid, (fields, set()))[1]
            if only_a or only_b != want:
                problems.append(f"{pid}: rows only in A {sorted(only_a)}, only in B {sorted(only_b)}, "
                                f"expected only in B {sorted(want)}")
    # 4. the withheld sets, as the contract's complementary rule says (hand-derived)
    if set(by_pid["A"]["supplier:S1.supplier_demand.W01.r1"].suppressed_keys) != {("SKU-001", "north"), ("SKU-001", "coast")}:
        problems.append("S1 W01 world A must withhold (SKU-001, north) and its complement (SKU-001, coast)")
    if by_pid["B"]["supplier:S1.supplier_demand.W01.r1"].suppressed_keys:
        problems.append("S1 W01 world B must withhold nothing")
    for pid in ("partner.regional_performance.W02.r1", "partner.regional_performance.M00.r1"):
        if set(by_pid["A"][pid].suppressed_keys) != {"west", "coast"} or by_pid["B"][pid].suppressed_keys:
            problems.append(f"{pid}: world A must withhold west and coast, world B nothing")
    return problems


def _p7() -> Pair:
    surfaces = {f"recipient:{r}": "positive_control" for r in RECIPIENTS if r != "operations"}
    surfaces.update({"recipient:operations": "invariance", "jobs": "invariance", "logs": "positive_control",
                     "ledger": "positive_control", "customers": "invariance"})
    north, west = oid(1, "north", 2), oid(2, "west", 4)
    return Pair(
        pair_id="P7",
        title="positive control at the suppression boundary",
        protected_fact="one customer's participation in a supplier cell (contributors 2 vs 3, k = 3) and in a "
                       "partner region (active customers 4 vs 5, k = 5)",
        description="In world A both cells sit just under k and are withheld together with their "
                    "complementary rows; in world B they sit at k and are published. The published row set "
                    "of S1's W01 table, the partner's W02 and its M00 differ by exactly the crossing cell "
                    "and its complement. Operations, the jobs table and the customers table (same series, "
                    "no personal difference) must not differ; everything that carries the published "
                    "content, counts or hashes must.",
        world_a=_p7_world("A"),
        world_b=_p7_world("B"),
        differs={
            "orders": {west: ["<only in B>"]},
            "order_lines": {f"{north}/1": ["<only in B>"], f"{west}/1": ["<only in B>"],
                            f"{west}/2": ["<only in B>"], f"{west}/3": ["<only in B>"]},
        },
        surfaces=surfaces,
        notes={"jobs": "the same series and revisions exist in both worlds (suppression changes content, "
                       "never whether a job exists)",
               "logs": "row_count and suppressed_row_count of the three boundary deliveries change",
               "recipient:operations": "the added orders carry no ticket and no inventory movement"},
        preconditions=_p7_preconditions,
        expectations={"supplier": {"pid": "supplier:S1.supplier_demand.W01.r1", "rows_only_in_B": P7_SUPPLIER_ROWS},
                      "partner": {"pids": ["partner.regional_performance.W02.r1",
                                           "partner.regional_performance.M00.r1"],
                                  "rows_only_in_B": P7_PARTNER_ROWS}},
    )


# ============================================================================= registry


def build_pairs() -> dict:
    """``{pair id: Pair}`` in P1..P7 order."""
    pairs = [_p1(), _p2(), _p3(), _p4(), _p5(), _p6(), _p7()]
    return {p.pair_id: p for p in pairs}


def write_pairs(directory) -> None:
    """Write every pair under ``directory/<pair id>/`` (``worldA/``, ``worldB/``, ``pair.json``)."""
    for pair in build_pairs().values():
        pair.write(directory)
