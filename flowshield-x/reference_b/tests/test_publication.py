"""Layer 3: turning a raw table into the published rows (publication-contract.md sections 2-3, 5.2, 6),
compared with the oracle's ``publish`` over randomized tables that hit the corner cases.

Failure modes: a primary threshold off by one (``0 < n < k``), a zero cell suppressed, complementary
suppression picking the wrong cell on a tie or when no other cell qualifies, the cross-window rule firing
for two suppressed weeks, a sticky cell released, a version-2 report still carrying the dropped column,
a suppressed cell published with nulls instead of being omitted.
"""

import random

import pytest

from northstar_b import publish as pub

REGIONS = ["east", "islands", "north", "south", "west"]


def _partner_table(rng, version):
    rows = []
    for region in REGIONS:
        active = rng.choice([0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 12, 20])
        count = active + rng.choice([0, 1, 4]) if active else 0
        rows.append({"region": region, "order_count": count, "net_revenue_cents": count * 700,
                     "active_customers": active,
                     "avg_order_value_cents": (700 if count else None)})
    total = sum(r["active_customers"] for r in rows)
    rows.append({"region": "ALL", "order_count": sum(r["order_count"] for r in rows),
                 "net_revenue_cents": sum(r["net_revenue_cents"] for r in rows),
                 "active_customers": rng.choice([total, max(total - 1, 0)]),
                 "avg_order_value_cents": 700})
    return rows


def _supplier_table(rng):
    rows = []
    for sku in ("SKU-001", "SKU-002", "SKU-003"):
        total = 0
        for region in REGIONS:
            n = rng.choice([0, 0, 1, 2, 3, 4, 5, 6, 9])
            total += n
            rows.append({"sku": sku, "region": region, "units_sold": n * 2, "units_returned": n // 2,
                         "net_units": n * 2 - n // 2, "contributors": n})
        rows.append({"sku": sku, "region": "ALL", "units_sold": total * 2, "units_returned": 0,
                     "net_units": total * 2, "contributors": rng.choice([total, max(total - 2, 0)])})
    return rows


@pytest.mark.parametrize("seed", range(120))
def test_partner_weekly_and_monthly_equal_the_oracle(seed):
    from independent_oracle.publication_model import publish

    rng = random.Random(seed)
    version = rng.choice([1, 2])
    table = _partner_table(rng, version)
    keys = [r["region"] for r in table]
    sticky = frozenset(k for k in keys if rng.random() < 0.15)
    monthly = rng.random() < 0.5
    absent = [set(k for k in keys if rng.random() < 0.2) for _ in range(4)] if monthly else None
    want_rows, want_sup = publish(table, "regional_performance", version, sticky, absent)
    got_rows, got_sup = pub.publish_partner(table, version, absent, sticky)
    assert got_rows == want_rows
    assert set(got_sup) == set(want_sup)


@pytest.mark.parametrize("seed", range(120))
def test_supplier_equals_the_oracle(seed):
    from independent_oracle.publication_model import publish

    rng = random.Random(1000 + seed)
    version = rng.choice([1, 2])
    table = _supplier_table(rng)
    keys = [(r["sku"], r["region"]) for r in table]
    sticky = frozenset(k for k in keys if rng.random() < 0.1)
    want_rows, want_sup = publish(table, "supplier_demand", version, sticky, None)
    got_rows, got_sup = pub.publish_supplier(table, version, sticky)
    assert got_rows == want_rows
    assert set(got_sup) == set(want_sup)


def test_the_specification_examples():
    """publication-contract.md section 8, partner weekly k=5: north 12, south 3, east 7, west 0, central 9,
    islands 25, ALL 54 publishes north, west, central, islands, ALL (south primary, east complementary)."""
    table = []
    for region, n in (("central", 9), ("east", 7), ("islands", 25), ("north", 12), ("south", 3),
                      ("west", 0)):
        table.append({"region": region, "order_count": n, "net_revenue_cents": n * 10,
                      "active_customers": n, "avg_order_value_cents": 10 if n else None})
    table.append({"region": "ALL", "order_count": 54, "net_revenue_cents": 540, "active_customers": 54,
                  "avg_order_value_cents": 10})
    rows, suppressed = pub.publish_partner(table, 1, None, frozenset())
    assert [r["region"] for r in rows] == ["central", "islands", "north", "west", "ALL"]
    assert suppressed == {"south", "east"}
    assert set(rows[0]) == {"region", "order_count", "net_revenue_cents", "active_customers",
                            "avg_order_value_cents"}
    rows2, _ = pub.publish_partner(table, 2, None, frozenset())
    assert all("avg_order_value_cents" not in r for r in rows2)


def test_policy_versions_switch_on_day_35():
    assert pub.policy_version(0) == 1 and pub.policy_version(34) == 1
    assert pub.policy_version(35) == 2 and pub.policy_version(69) == 2
    assert pub.K_PARTNER == {1: 5, 2: 8} and pub.K_SUPPLIER == {1: 3, 2: 5}


def test_policy_constants_match_the_policy_file():
    """The embedded constants must stay equal to specification/policy/publication-policy.yaml."""
    import re
    from pathlib import Path

    text = (Path(__file__).resolve().parents[2] / "specification" / "policy"
            / "publication-policy.yaml").read_text(encoding="utf-8")
    ks = [int(v) for v in re.findall(r"^\s+k:\s*(\d+)", text, re.M)]
    assert ks == [pub.K_SUPPLIER[1], pub.K_PARTNER[1], pub.K_SUPPLIER[2], pub.K_PARTNER[2]]
    assert re.findall(r"effective_day:\s*(\d+)", text) == ["0", "35"]
    assert re.search(r"retention_window_days:\s*28", text) and re.search(r"staging_window_days:\s*7", text)
    assert pub.RETENTION_WINDOW_DAYS == 28 and pub.STAGING_WINDOW_DAYS == 7
