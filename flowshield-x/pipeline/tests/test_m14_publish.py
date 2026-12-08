"""M1.4 (publication): policy selection, suppression, sticky set, field drops, and content hashes,
differentially tested against the independent oracle."""

from pathlib import Path

import pytest
import yaml

from independent_oracle.analytical_model import raw_tables as oracle_raw_tables
from independent_oracle.canonical import content_sha256 as oracle_sha
from independent_oracle.model import EffectiveState
from independent_oracle.publication_model import policy_for_day as oracle_policy_for_day
from independent_oracle.publication_model import publish as oracle_publish
from northstar import canonical, fixtures, ingest, publish, stores, transforms

ROOT = Path(__file__).resolve().parents[2]
ALL = "ALL"
WEEKS = tuple(f"W{w:02d}" for w in range(9))
MONTHS = ("M00", "M01")
SUPPLIERS = ("S1", "S2", "S3", "S4")
GEN_DAYS = (13, 27, 34, 35, 41, 62)


class World:
    def __init__(self, name, con, oracle):
        self.name, self.con, self.oracle = name, con, oracle


@pytest.fixture(scope="module", params=("base", "l6"))
def world(request, tmp_path_factory, base_fixture_dir):
    """The generated base fixture, and the L6 flagship scenario (which holds the partner cross-window
    month, the sticky sequences, and the complementary ties the base data does not)."""
    import shutil

    from independent_oracle.loader import load_fixture
    from northstar import config

    root = tmp_path_factory.mktemp("m14") / "state"
    if request.param == "base":
        shutil.copytree(base_fixture_dir, root / "fixture")
    else:
        from authoring.scenario_builder.l6 import build_l6

        build_l6().write(root / "fixture")
    lay = config.Layout(root)
    fixtures.reset(lay)
    connection = stores.open_analytics(lay)
    ingest.explode_events(connection)
    yield World(request.param, connection, load_fixture(root / "fixture"))
    connection.close()


@pytest.fixture(scope="module")
def con(world):
    return world.con


@pytest.fixture(scope="module")
def oracle_fixture(world):
    return world.oracle


# ------------------------------------------------------------------- policy


def test_policy_for_day_matches_oracle_and_boundaries():
    for day in range(0, 80):
        assert publish.policy_for_day(day) == oracle_policy_for_day(day), day
    assert publish.policy_for_day(34) == 1 and publish.policy_for_day(35) == 2
    with pytest.raises(ValueError):
        publish.policy_for_day(-1)


def test_policy_constants_match_the_yaml_contract():
    doc = yaml.safe_load((ROOT / "specification" / "policy" / "publication-policy.yaml").read_text())
    for policy in doc["policies"]:
        v = policy["version"]
        assert publish.policy_for_day(policy["effective_day"]) == v
        reports = policy["reports"]
        assert publish.K_SUPPLIER[v] == reports["supplier_demand"]["suppression"]["k"]
        assert publish.K_PARTNER[v] == reports["regional_performance"]["suppression"]["k"]
        assert list(publish.PARTNER_COLUMNS[v][1:]) == reports["regional_performance"]["fields"]
        assert list(publish.SUPPLIER_COLUMNS[2:]) == reports["supplier_demand"]["fields"]
        assert list(publish.FINANCE_FIELDS) == reports["finance_reconciliation"]["fields"]
        assert list(publish.INVENTORY_FIELDS) == reports["fulfillment_summary"]["inventory_fields"]
        assert list(publish.SUPPORT_FIELDS) == reports["fulfillment_summary"]["support_fields"]


# ------------------------------------------------------------------- hand-built tables (spec examples)


def partner_row(region, active, orders=10, net=1000):
    return {"region": region, "order_count": orders, "net_revenue_cents": net,
            "active_customers": active,
            "avg_order_value_cents": (2 * net + orders) // (2 * orders) if orders else None}


def test_partner_weekly_worked_example_from_the_spec():
    raw = [partner_row(r, a) for r, a in (("central", 9), ("east", 7), ("islands", 25), ("north", 12),
                                          ("south", 3), ("west", 0), ("ALL", 54))]
    rows, suppressed = publish.publish_rows(raw, "regional_performance", 1)
    assert [r["region"] for r in rows] == ["central", "islands", "north", "west", "ALL"]
    assert suppressed == {"south", "east"}
    assert [r for r in rows if r["region"] == "west"][0]["active_customers"] == 0


def test_partner_v2_drops_average_order_value():
    raw = [partner_row("north", 12), partner_row("ALL", 12)]
    v1, _ = publish.publish_rows(raw, "regional_performance", 1)
    v2, _ = publish.publish_rows(raw, "regional_performance", 2)
    assert set(v1[0]) == {"region", "order_count", "net_revenue_cents", "active_customers",
                          "avg_order_value_cents"}
    assert set(v2[0]) == {"region", "order_count", "net_revenue_cents", "active_customers"}


def test_partner_complementary_falls_back_to_all_when_no_region_qualifies():
    raw = [partner_row("a", 3), partner_row("b", 0), partner_row("c", 0), partner_row("ALL", 3)]
    rows, suppressed = publish.publish_rows(raw, "regional_performance", 1)
    assert suppressed == {"a", "ALL"}
    assert [r["region"] for r in rows] == ["b", "c"]


def test_partner_complementary_tie_break_by_region_code_bytes():
    raw = [partner_row("zeta", 6), partner_row("Alpha", 6), partner_row("low", 2), partner_row("ALL", 14)]
    _, suppressed = publish.publish_rows(raw, "regional_performance", 1)
    assert suppressed == {"low", "Alpha"}  # "Alpha" < "zeta" in byte order


def test_partner_two_suppressed_regions_need_no_complementary():
    raw = [partner_row("a", 2), partner_row("b", 3), partner_row("c", 9), partner_row("ALL", 14)]
    _, suppressed = publish.publish_rows(raw, "regional_performance", 1)
    assert suppressed == {"a", "b"}


def test_all_row_primary_suppression_does_not_count_as_a_region():
    raw = [partner_row("a", 2), partner_row("ALL", 2)]
    _, suppressed = publish.publish_rows(raw, "regional_performance", 1)
    assert suppressed == {"a", "ALL"}  # one region suppressed, nothing to add, ALL by primary


def month_raw():
    return [partner_row(r, a) for r, a in (("east", 40), ("north", 90), ("south", 9), ("ALL", 139))]


def test_cross_window_suppresses_only_when_exactly_one_week_is_absent():
    weeks = [set(), set(), set(), set()]
    base, _ = publish.publish_rows(month_raw(), "regional_performance", 1, cross_window_absent=weeks)
    assert [r["region"] for r in base] == ["east", "north", "south", "ALL"]

    one = [set(), {"south"}, set(), set()]  # s_south == 1
    rows, suppressed = publish.publish_rows(month_raw(), "regional_performance", 1,
                                            cross_window_absent=one)
    assert "south" in suppressed
    assert suppressed == {"south", "east"}  # complementary: smallest published active_customers
    assert [r["region"] for r in rows] == ["north", "ALL"]

    two = [set(), {"south"}, {"south"}, set()]  # s_south == 2: the sum of two cells, nothing isolated
    rows, suppressed = publish.publish_rows(month_raw(), "regional_performance", 1,
                                            cross_window_absent=two)
    assert suppressed == set()
    assert len(rows) == 4

    all_one = [set(), set(), {ALL}, set()]
    _, suppressed = publish.publish_rows(month_raw(), "regional_performance", 1,
                                         cross_window_absent=all_one)
    assert suppressed == {ALL}  # ALL absent in one week isolates that week's total


def test_cross_window_requires_four_weeks_and_rejects_a_flat_set():
    with pytest.raises(ValueError):
        publish.publish_rows(month_raw(), "regional_performance", 1, cross_window_absent=[set()] * 3)
    with pytest.raises(ValueError):
        publish.publish_rows(month_raw(), "regional_performance", 1, cross_window_absent={"south"})


def sup_row(sku, region, contributors, sold=5):
    return {"sku": sku, "region": region, "units_sold": sold, "units_returned": 1,
            "net_units": sold - 1, "contributors": contributors}


def sup_table():
    out = []
    for sku, counts in (("SKU-1", {"east": 2, "north": 8, "south": 3, "west": 6, "ALL": 19}),
                        ("SKU-2", {"east": 9, "north": 8, "south": 7, "west": 6, "ALL": 30}),
                        ("SKU-3", {"east": 0, "north": 0, "south": 0, "west": 0, "ALL": 0}),
                        ("SKU-4", {"east": 0, "north": 1, "south": 0, "west": 0, "ALL": 1})):
        out += [sup_row(sku, r, c) for r, c in counts.items()]
    return out


def test_supplier_primary_and_complementary_and_dropped_contributors():
    rows, suppressed = publish.publish_rows(sup_table(), "supplier_demand", 1)  # k = 3
    # SKU-1: east (2) primary; south has 3 == k: published. Complementary: smallest published >= 1 is south.
    assert {k for k in suppressed if k[0] == "SKU-1"} == {("SKU-1", "east"), ("SKU-1", "south")}
    # SKU-4: ALL (1) and north (1) primary; one region suppressed; no other region >= 1 -> ALL (already).
    assert {k for k in suppressed if k[0] == "SKU-4"} == {("SKU-4", "north"), ("SKU-4", "ALL")}
    assert not {k for k in suppressed if k[0] in ("SKU-2", "SKU-3")}
    assert all("contributors" not in r for r in rows)
    assert set(rows[0]) == {"sku", "region", "units_sold", "units_returned", "net_units"}
    assert any(r["sku"] == "SKU-3" and r["units_sold"] == 5 for r in rows)  # zero contributors: published


def test_supplier_v2_uses_k_five():
    _, suppressed = publish.publish_rows(sup_table(), "supplier_demand", 2)
    sku1 = {k for k in suppressed if k[0] == "SKU-1"}
    assert ("SKU-1", "east") in sku1 and ("SKU-1", "south") in sku1
    assert ("SKU-1", "west") not in sku1  # 6 >= 5, and not the complementary minimum


def test_supplier_complementary_falls_back_to_all_row():
    table = [sup_row("SKU-9", "east", 2), sup_row("SKU-9", "north", 0), sup_row("SKU-9", "south", 0),
             sup_row("SKU-9", "ALL", 2)]
    _, suppressed = publish.publish_rows(table, "supplier_demand", 1)
    assert suppressed == {("SKU-9", "east"), ("SKU-9", "ALL")}


def test_supplier_complementary_tie_break_by_region_code():
    table = [sup_row("SKU-9", r, c) for r, c in (("east", 1), ("north", 4), ("south", 4), ("ALL", 9))]
    _, suppressed = publish.publish_rows(table, "supplier_demand", 1)
    assert suppressed == {("SKU-9", "east"), ("SKU-9", "north")}


def test_sticky_set_never_unsuppresses_and_is_not_re_closed():
    first = [sup_row("SKU-1", "east", 2), sup_row("SKU-1", "north", 8), sup_row("SKU-1", "south", 3),
             sup_row("SKU-1", "ALL", 13)]
    rows1, s1 = publish.publish_rows(first, "supplier_demand", 1)
    assert s1 == {("SKU-1", "east"), ("SKU-1", "south")}
    second = [sup_row("SKU-1", "east", 5), sup_row("SKU-1", "north", 8), sup_row("SKU-1", "south", 6),
              sup_row("SKU-1", "ALL", 19)]
    rows2, s2 = publish.publish_rows(second, "supplier_demand", 1, prior_suppressed=s1)
    assert s2 == s1
    assert [(r["sku"], r["region"]) for r in rows2] == [("SKU-1", "north"), ("SKU-1", "ALL")]
    fresh, s_fresh = publish.publish_rows(second, "supplier_demand", 1)
    assert s_fresh == set() and len(fresh) == 4


def test_published_rows_are_new_objects_and_inputs_are_not_mutated():
    raw = sup_table()
    snapshot = [dict(r) for r in raw]
    rows, _ = publish.publish_rows(raw, "supplier_demand", 1)
    assert raw == snapshot
    rows[0]["units_sold"] = -1
    assert raw == snapshot


def test_unknown_policy_version_and_report_are_rejected():
    with pytest.raises(ValueError):
        publish.publish_rows([], "supplier_demand", 3)
    with pytest.raises(ValueError):
        publish.publish_rows([], "audit_evidence", 1)


# ------------------------------------------------------------------- differential vs the oracle


def oracle_pair(raw, report, version, prior=None, absent=None):
    return oracle_publish(raw, report, version, prior, absent)


@pytest.mark.parametrize("day", GEN_DAYS)
def test_weekly_publication_matches_oracle(con, oracle_fixture, day):
    state = EffectiveState.at_day(oracle_fixture, day)
    ingest.materialize(con, day)
    version = publish.policy_for_day(day)
    for window in WEEKS:
        for report in ("finance_reconciliation", "fulfillment_summary", "regional_performance"):
            raw = transforms.raw_tables(con, report, window)
            assert raw == oracle_raw_tables(state, report, window)
            got = publish.publish_rows(raw, report, version)
            assert got == oracle_pair(raw, report, version), (day, window, report)
        raw_all = transforms.raw_tables(con, "supplier_demand", window)
        for supplier in SUPPLIERS:
            got = publish.publish_rows(raw_all[supplier], "supplier_demand", version)
            assert got == oracle_pair(raw_all[supplier], "supplier_demand", version), (
                day, window, supplier)


def weekly_absent(con, month: str, version: int) -> list:
    """The four constituent weeks' absent key sets, from their (non-sticky) weekly publications."""
    first_week = int(month[1:]) * 4
    universe = {r["region"] for r in transforms.raw_tables(con, "regional_performance",
                                                           f"W{first_week:02d}")}
    out = []
    for w in range(first_week, first_week + 4):
        raw = transforms.raw_tables(con, "regional_performance", f"W{w:02d}")
        rows, _ = publish.publish_rows(raw, "regional_performance", version)
        out.append(universe - {r["region"] for r in rows})
    return out


@pytest.mark.parametrize("day", (28, 35, 41, 62))
def test_partner_monthly_cross_window_matches_oracle(con, oracle_fixture, day):
    ingest.materialize(con, day)
    version = publish.policy_for_day(day)
    for month in MONTHS:
        absent = weekly_absent(con, month, version)
        raw = transforms.raw_tables(con, "regional_performance", month)
        got = publish.publish_rows(raw, "regional_performance", version, cross_window_absent=absent)
        want = oracle_pair(raw, "regional_performance", version, absent=absent)
        assert got == want, (day, month)


def test_cross_window_actually_changes_real_month_rows(world, con):
    """Guards the differential test: on the L6 scenario some month row is isolated by exactly one
    absent week, so the cross-window branch is not vacuous."""
    if world.name != "l6":
        pytest.skip("the base fixture has no month with exactly one absent week")
    changed = 0
    for day in (28, 35, 41, 62):
        ingest.materialize(con, day)
        version = publish.policy_for_day(day)
        for month in MONTHS:
            absent = weekly_absent(con, month, version)
            raw = transforms.raw_tables(con, "regional_performance", month)
            with_cw, _ = publish.publish_rows(raw, "regional_performance", version,
                                              cross_window_absent=absent)
            without, _ = publish.publish_rows(raw, "regional_performance", version)
            changed += with_cw != without
    assert changed > 0


def test_partner_monthly_crafted_isolation_matches_oracle(con, oracle_fixture):
    ingest.materialize(con, 62)
    for month in MONTHS:
        raw = transforms.raw_tables(con, "regional_performance", month)
        for version in (1, 2):
            for absent in (
                [set(), {"north"}, set(), set()],
                [{"south", ALL}, set(), {"south"}, set()],
                [set(), set(), {"east"}, {"east", "west"}],
                [{ALL}, set(), set(), set()],
                [set(), set(), set(), set()],
            ):
                got = publish.publish_rows(raw, "regional_performance", version,
                                           cross_window_absent=absent)
                want = oracle_pair(raw, "regional_performance", version, absent=absent)
                assert got == want, (month, version, absent)


def series_days(window: str) -> tuple:
    """First generation day of a weekly series and two later revision days."""
    w = int(window[1:])
    return 7 * w + 7


@pytest.mark.parametrize("report", ("supplier_demand", "regional_performance"))
def test_two_revision_sticky_sequence_matches_oracle(world, con, oracle_fixture, report):
    """r1 at the first generation day, r2 later (across the v1 to v2 switch for early weeks)."""
    sticky_changed = 0
    for window in ("W01", "W02", "W03", "W04", "W05"):
        d1 = series_days(window)
        for d2 in (d1 + 7, 41, 62):
            if d2 <= d1:
                continue
            v1, v2 = publish.policy_for_day(d1), publish.policy_for_day(d2)
            ingest.materialize(con, d1)
            raw1 = transforms.raw_tables(con, report, window)
            ingest.materialize(con, d2)
            raw2 = transforms.raw_tables(con, report, window)
            tables = (
                [(s, raw1[s], raw2[s]) for s in SUPPLIERS] if report == "supplier_demand"
                else [("partner", raw1, raw2)]
            )
            for name, t1, t2 in tables:
                rows1, s1 = publish.publish_rows(t1, report, v1)
                o_rows1, o_s1 = oracle_pair(t1, report, v1)
                assert (rows1, s1) == (o_rows1, o_s1)
                rows2, s2 = publish.publish_rows(t2, report, v2, prior_suppressed=s1)
                o_rows2, o_s2 = oracle_pair(t2, report, v2, prior=o_s1)
                assert (rows2, s2) == (o_rows2, o_s2), (window, d1, d2, name)
                plain, _ = publish.publish_rows(t2, report, v2)
                sticky_changed += plain != rows2
                pid = f"{'supplier:' + name if report == 'supplier_demand' else 'partner'}" \
                      f".{report}.{window}"
                for rev, rows, version in ((1, rows1, v1), (2, rows2, v2)):
                    b = publish.build_body(f"{pid}.r{rev}", version, rev, window, rows)
                    assert publish.content_sha256(report, b) == oracle_sha(report, b)
    if report == "supplier_demand":  # the partner sticky case is hand-built, see below
        assert sticky_changed > 0, "the fixture never exercises the sticky rule"


def test_partner_two_revision_sticky_sequence_matches_oracle():
    """Hand-built partner series: r1 suppresses south and (complementary) east; later corrections lift
    both above k, but the sticky set keeps them withheld. Weekly and monthly (with cross-window)."""
    r1 = [partner_row(r, a) for r, a in (("central", 9), ("east", 7), ("north", 12), ("south", 3),
                                         ("ALL", 31))]
    r2 = [partner_row(r, a) for r, a in (("central", 9), ("east", 9), ("north", 12), ("south", 12),
                                         ("ALL", 42))]
    for version in (1, 2):
        rows1, s1 = publish.publish_rows(r1, "regional_performance", version)
        assert (rows1, s1) == oracle_pair(r1, "regional_performance", version)
        rows2, s2 = publish.publish_rows(r2, "regional_performance", version, prior_suppressed=s1)
        assert (rows2, s2) == oracle_pair(r2, "regional_performance", version, prior=s1)
        assert s1 <= s2
        plain, _ = publish.publish_rows(r2, "regional_performance", version)
        assert plain != rows2 or version == 2  # v2 (k = 8) withholds central, east, south anyway
    absent = [set(), {"central"}, set(), set()]
    m1 = [partner_row(r, a) for r, a in (("central", 30), ("east", 28), ("north", 45), ("south", 20),
                                         ("ALL", 123))]
    rows1, s1 = publish.publish_rows(m1, "regional_performance", 1, cross_window_absent=absent)
    assert (rows1, s1) == oracle_pair(m1, "regional_performance", 1, absent=absent)
    rows2, s2 = publish.publish_rows(m1, "regional_performance", 1, prior_suppressed=s1,
                                     cross_window_absent=[set()] * 4)
    assert (rows2, s2) == oracle_pair(m1, "regional_performance", 1, prior=s1,
                                      absent=[set()] * 4)
    assert s2 == s1 and "central" in s2


def test_content_sha256_of_every_report_type_matches_oracle(con):
    ingest.materialize(con, 41)
    version = publish.policy_for_day(41)
    for window in ("W02", "W04"):
        for report in ("finance_reconciliation", "fulfillment_summary", "regional_performance"):
            raw = transforms.raw_tables(con, report, window)
            rows, _ = publish.publish_rows(raw, report, version)
            b = publish.build_body(f"x.{report}.{window}.r1", version, 1, window, rows,
                                   recipient_class="x", delivered_day=41)
            assert publish.content_sha256(report, b) == oracle_sha(report, b)
            assert b["rows"] is rows or b["rows"] == rows


def test_build_body_has_the_hashed_keys_and_metadata():
    body = publish.build_body("finance.finance_reconciliation.W01.r2", 2, 2, "W01", [],
                              recipient_class="finance", delivered_day=15)
    assert body == {"pid": "finance.finance_reconciliation.W01.r2", "policy_version": 2,
                    "revision": 2, "rows": [], "window_id": "W01",
                    "recipient_class": "finance", "delivered_day": 15}
    assert publish.pid("supplier:S1", "supplier_demand", "W03", 2) == \
        "supplier:S1.supplier_demand.W03.r2"


def test_publication_does_not_reflect_withheld_cells(con):
    """A suppressed row's values must not appear anywhere in the canonical body."""
    ingest.materialize(con, 62)
    version = publish.policy_for_day(62)
    raw = transforms.raw_tables(con, "supplier_demand", "W05")["S1"]
    rows, suppressed = publish.publish_rows(raw, "supplier_demand", version)
    assert suppressed
    keys = {(r["sku"], r["region"]) for r in rows}
    assert not keys & suppressed
    assert all("contributors" not in r for r in rows)
    assert canonical.canonical_json("supplier_demand", publish.build_body("p", version, 1, "W05", rows))
