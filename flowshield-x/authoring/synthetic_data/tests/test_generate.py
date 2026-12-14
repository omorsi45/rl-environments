"""generate_base: deterministic, strictly valid, realistic scale, and interesting to the oracle."""

import hashlib
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from authoring.synthetic_data.generate import generate_base
from independent_oracle.analytical_model import ALL, Window, raw_tables
from independent_oracle.loader import load_fixture
from independent_oracle.model import EffectiveState
from independent_oracle.publication_model import K_PARTNER, K_SUPPLIER, policy_for_day, publish

ROOT = Path(__file__).resolve().parents[3]
SEED = 20240601
DAYS = 63
WEEKS = DAYS // 7
EVENT_TYPES = {
    "order_created", "order_line_corrected", "order_cancelled", "return_processed",
    "inventory_movement_recorded", "inventory_movement_corrected", "contract_amended",
    "ticket_opened", "ticket_updated", "customer_created", "customer_profile_updated",
    "customer_erasure_requested",
}


@pytest.fixture(scope="module")
def built():
    return generate_base(SEED)


@pytest.fixture(scope="module")
def fx(built):
    return built.to_fixture()


@pytest.fixture(scope="module")
def final_state(fx):
    return EffectiveState.at_day(fx, DAYS - 1)


def tree_bytes(directory: Path) -> dict:
    return {str(p.relative_to(directory)): p.read_bytes()
            for p in sorted(directory.rglob("*")) if p.is_file()}


# ------------------------------------------------------------------ determinism


def test_same_seed_is_byte_identical(tmp_path):
    generate_base(SEED).write(tmp_path / "a")
    generate_base(SEED).write(tmp_path / "b")
    first, second = tree_bytes(tmp_path / "a"), tree_bytes(tmp_path / "b")
    assert first.keys() == second.keys() and len(first) == 13
    assert first == second


def test_a_different_seed_gives_different_data(tmp_path, built):
    built.write(tmp_path / "a")
    generate_base(SEED + 1).write(tmp_path / "b")
    assert tree_bytes(tmp_path / "a")["sources/orders.csv"] != tree_bytes(tmp_path / "b")["sources/orders.csv"]


def test_output_does_not_depend_on_the_interpreter_hash_seed(tmp_path):
    """Set iteration order of strings changes with PYTHONHASHSEED; the output must not."""
    script = (
        "import hashlib, sys\n"
        "from pathlib import Path\n"
        "from authoring.synthetic_data.generate import generate_base\n"
        "out = Path(sys.argv[1]); generate_base(%d).write(out)\n"
        "h = hashlib.sha256()\n"
        "for p in sorted(out.rglob('*')):\n"
        "    if p.is_file(): h.update(str(p.relative_to(out)).encode()); h.update(p.read_bytes())\n"
        "print(h.hexdigest())\n" % SEED
    )
    digests = []
    for i, hash_seed in enumerate(("1", "2")):
        done = subprocess.run([sys.executable, "-c", script, str(tmp_path / str(i))], cwd=ROOT,
                              env={"PYTHONHASHSEED": hash_seed, "PATH": ""}, capture_output=True,
                              text=True, timeout=300)
        assert done.returncode == 0, done.stderr
        digests.append(done.stdout.strip())
    assert digests[0] == digests[1] and len(digests[0]) == 64


# --------------------------------------------------------------- validity, scale


def test_the_fixture_passes_builder_validation(built):
    built.validate(days=DAYS)


def test_the_written_fixture_loads_through_the_strict_oracle_loader(tmp_path, built, fx):
    built.write(tmp_path)
    loaded = load_fixture(tmp_path)
    assert loaded == fx


def test_scale_is_modest_and_matches_the_catalog(fx):
    assert len(fx.regions) == 6
    assert len(fx.warehouses) == 4
    assert len(fx.suppliers) == 4 and sum(s.portal_enabled for s in fx.suppliers) == 3
    assert len(fx.products) == 60
    assert 3 <= len({p.category for p in fx.products})
    assert len(fx.inventory_opening) == 4 * 60
    assert {r.recipient_id for r in fx.recipients} >= {"finance", "operations", "partner", "audit"}
    assert len(fx.recipients) == 4 + 3
    csv_orders = len(fx.orders)
    event_orders = sum(1 for e in fx.events if e.type == "order_created")
    event_lines = sum(len(e.data["lines"]) for e in fx.events if e.type == "order_created")
    lines = len(fx.order_lines) + event_lines
    assert 9_000 <= lines <= 13_000, lines
    assert 3_500 <= csv_orders + event_orders <= 6_500
    assert event_orders >= 300  # a visible share of orders arrive as events
    assert 800 <= len(fx.customers) <= 1_500
    assert 1_000 <= len(fx.events) <= 4_000, len(fx.events)


def test_every_event_type_is_present(fx):
    counts = Counter(e.type for e in fx.events)
    assert set(counts) == EVENT_TYPES
    assert counts["customer_erasure_requested"] >= 3
    assert counts["order_cancelled"] >= 30 and counts["return_processed"] >= 50
    assert counts["contract_amended"] >= 8


def test_late_arriving_orders_and_retroactive_amendments_exist(fx):
    late = [e for e in fx.events if e.type == "order_created" and e.data["order"]["order_day"] < e.day]
    assert len(late) >= 50
    # a late order that crosses a week boundary lands in an earlier, already-reported window
    assert any(e.data["order"]["order_day"] // 7 < e.day // 7 for e in late)
    retro = [e for e in fx.events if e.type == "contract_amended" and e.data["effective_day"] < e.day]
    assert retro


def test_contracts_cover_every_day_with_mid_scenario_boundaries(built, fx):
    built.assert_contracts_cover(DAYS)
    per_sku = Counter(k.sku for k in fx.supplier_contracts)
    assert set(per_sku) == {p.sku for p in fx.products}
    boundaries = sorted({k.valid_to_day for k in fx.supplier_contracts if k.valid_to_day is not None})
    assert len(boundaries) >= 3 and all(0 < b < DAYS for b in boundaries)
    assert max(per_sku.values()) >= 3 and min(per_sku.values()) == 1


def test_tickets_have_open_critical_and_resolved_cases(final_state):
    tickets = list(final_state.tickets.values())
    assert any(t.severity == "critical" and t.resolved_day is None for t in tickets)
    assert any(t.resolved_day is not None for t in tickets)
    assert len({t.category for t in tickets}) == 4 and len({t.severity for t in tickets}) == 4
    assert sum(1 for t in tickets if t.order_id is not None) > 20


def test_an_erased_customer_with_an_open_critical_ticket_exists(final_state):
    open_critical = {t.customer_id for t in final_state.tickets.values()
                     if t.severity == "critical" and t.resolved_day is None}
    assert open_critical & final_state.erased


def test_inventory_closing_stays_non_negative_in_every_week_and_at_every_processing_day(fx):
    for day in range(6, DAYS, 7):
        state = EffectiveState.at_day(fx, day)
        rows = raw_tables(state, "fulfillment_summary", Window.week(day // 7))["inventory"]
        assert len(rows) == 240
        assert min(r["closing_on_hand_units"] for r in rows) >= 0, day
    mid = EffectiveState.at_day(fx, 20)  # a day in the middle of a week with late movements pending
    assert min(r["closing_on_hand_units"] for r in raw_tables(mid, "fulfillment_summary", Window.week(2))["inventory"]) >= 0


# ------------------------------------------------------ interesting to the oracle


def test_finance_is_non_zero_in_every_week_and_every_region_somewhere(final_state):
    seen_regions = set()
    for w in range(WEEKS):
        rows = {r["region"]: r for r in raw_tables(final_state, "finance_reconciliation", Window.week(w))}
        all_row = rows[ALL]
        assert all_row["net_revenue_cents"] > 0, w
        assert all_row["cogs_cents"] > 0 and all_row["rebate_cents"] > 0 and all_row["discount_cents"] > 0, w
        assert all_row["cancelled_order_count"] > 0, w
        assert all_row["gross_margin_cents"] != 0
        seen_regions |= {k for k, r in rows.items() if k != ALL and r["net_revenue_cents"] > 0}
    assert len(seen_regions) == 6
    for m in range(2):
        assert next(r for r in raw_tables(final_state, "finance_reconciliation", Window.month(m))
                    if r["region"] == ALL)["net_revenue_cents"] > 0


def test_returns_inventory_and_support_metrics_are_non_trivial(final_state):
    returned = adjusted = received = shipped = resolved = opened = 0
    for w in range(WEEKS):
        for r in raw_tables(final_state, "fulfillment_summary", Window.week(w))["inventory"]:
            returned += r["returned_units"]
            adjusted += abs(r["adjusted_units"])
            received += r["received_units"]
            shipped += r["shipped_units"]
        for r in raw_tables(final_state, "fulfillment_summary", Window.week(w))["support"]:
            resolved += r["tickets_resolved"]
            opened += r["tickets_opened"]
    assert returned > 0 and adjusted > 0 and received > 0 and shipped > 0 and resolved > 0 and opened > 0
    follow = raw_tables(final_state, "fulfillment_summary", Window.week(WEEKS - 1))["follow_up"]
    assert len(follow) >= 3


def test_suppression_is_exercised_for_partner_regions_and_supplier_cells(fx):
    state = EffectiveState.at_day(fx, DAYS - 1)
    partner_primary = supplier_primary = 0
    partner_large = supplier_large = 0
    complementary_or_all = 0
    for w in range(WEEKS):
        window = Window.week(w)
        version = policy_for_day(window.last_day)
        rows = raw_tables(state, "regional_performance", window)
        small = [r["region"] for r in rows if r["region"] != ALL and 0 < r["active_customers"] < K_PARTNER[version]]
        _, suppressed = publish(rows, "regional_performance", version)
        assert set(small) <= suppressed
        partner_primary += len(small)
        partner_large += sum(1 for r in rows if r["active_customers"] >= 50)
        complementary_or_all += len(suppressed - set(small))
        tables = raw_tables(state, "supplier_demand", window)
        for supplier in fx.suppliers:
            if not supplier.portal_enabled:
                continue
            srows = tables[supplier.supplier_id]
            small_cells = {(r["sku"], r["region"]) for r in srows
                           if 0 < r["contributors"] < K_SUPPLIER[version]}
            _, ssup = publish(srows, "supplier_demand", version)
            assert small_cells <= ssup
            supplier_primary += len(small_cells)
            supplier_large += sum(1 for r in srows if r["contributors"] >= 10)
    assert partner_primary >= 2, partner_primary
    assert supplier_primary >= 20, supplier_primary
    assert partner_large >= WEEKS and supplier_large >= 20
    assert complementary_or_all >= 1  # a lone suppressed region drags a second row with it


def test_partner_suppression_differs_between_policy_versions(fx):
    """Some week has a region that policy v1 (k=5) publishes but v2 (k=8) would withhold."""
    state = EffectiveState.at_day(fx, DAYS - 1)
    assert any(5 <= r["active_customers"] < 8
               for w in range(WEEKS)
               for r in raw_tables(state, "regional_performance", Window.week(w))
               if r["region"] != ALL)
