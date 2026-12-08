"""Strict fixture loading (data-catalog.md sections 1-4)."""

import dataclasses
import json
import shutil
from pathlib import Path

import pytest

from independent_oracle import loader, model
from independent_oracle.loader import FixtureError, load_fixture

MINI = Path(__file__).parent / "fixtures" / "mini"


@pytest.fixture
def mini_copy(tmp_path):
    dest = tmp_path / "fx"
    shutil.copytree(MINI, dest)
    return dest


def rewrite(path, old, new):
    text = path.read_text(encoding="utf-8")
    assert old in text, (old, text)
    path.write_text(text.replace(old, new, 1), encoding="utf-8", newline="")


def set_events(root, events):
    (root / "events.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in events), encoding="utf-8", newline=""
    )


# ------------------------------------------------------------------- happy path


def test_mini_fixture_loads_with_parsed_types():
    fx = load_fixture(MINI)
    assert [r.region_code for r in fx.regions] == ["north", "south"]
    assert fx.suppliers[0].portal_enabled is True and fx.suppliers[1].portal_enabled is False
    assert fx.recipients[-1].recipient_id == "supplier:S1"
    assert fx.orders[0] == model.Order("O000001", "C00001", 9, "north", "web")
    assert fx.order_lines[0] == model.OrderLine("O000001", 1, "SKU-001", 2, 1000, 100)
    assert fx.inventory_movements[2].quantity == -2  # signed adjustment
    assert len(fx.inventory_opening) == 4


def test_quoted_fields_unicode_and_nulls():
    fx = load_fixture(MINI)
    ada, grace = fx.customers
    assert ada.full_name == "Lovelace, Ada"
    assert ada.preferences == 'likes "tea" ☕'
    assert ada.marketing_opt_in is True
    assert grace.preferences is None and grace.marketing_opt_in is False
    assert grace.created_day == 3
    t1, t2 = fx.support_tickets
    assert t1.confidential_note == "late, but fine" and t1.resolved_day == 12
    assert t2.order_id is None and t2.resolved_day is None


def test_contract_open_ended_valid_to_is_null():
    fx = load_fixture(MINI)
    assert [k.valid_to_day for k in fx.supplier_contracts] == [10, None, None]


def test_events_loaded_in_order_with_raw_data():
    fx = load_fixture(MINI)
    assert [e.seq for e in fx.events] == [1, 2, 3, 4, 5]
    assert fx.events[2].data == {"ticket_id": "T00002", "resolved_day": None, "severity": "high"}
    assert fx.events[3].data["order"]["order_id"] == "O000003"
    assert fx.events[3].data["lines"][0]["sku"] == "SKU-002"


def test_loaded_mini_fixture_feeds_the_model():
    fx = load_fixture(MINI)
    st = model.EffectiveState.at_day(fx, 17)
    assert st.cancelled == {"O000002"}
    assert st.lines[("O000001", 1)].quantity == 4
    assert "O000003" in st.orders
    assert st.erased == {"C00001"}
    assert st.tickets["T00002"].severity == "high"


def test_schema_columns_match_model_dataclasses():
    for name, (cls, cols, _keys, _check) in loader.SOURCE_SCHEMAS.items():
        assert [c.name for c in cols] == [f.name for f in dataclasses.fields(cls)], name


# ------------------------------------------------------------- malformed CSV


@pytest.mark.parametrize(
    "filename, old, new, needle",
    [
        ("orders.csv", ",9,north", ",nine,north", "order_day"),  # bad int
        ("orders.csv", ",9,north", ", 9,north", "order_day"),  # whitespace in int
        ("orders.csv", ",9,north", ",+9,north", "order_day"),  # plus sign
        ("orders.csv", ",9,north", ",09,north", "order_day"),  # leading zero
        ("orders.csv", ",9,north", ",-1,north", "order_day"),  # negative logical day
        ("orders.csv", ",9,north", ",9.0,north", "order_day"),  # float syntax
        ("suppliers.csv", ",true\n", ",True\n", "portal_enabled"),  # bool must be lowercase
        ("suppliers.csv", ",true\n", ",1\n", "portal_enabled"),
        ("orders.csv", ",web\n", ",fax\n", "channel"),  # enumerated value
        ("regions.csv", "north,North", "north,", "region_name"),  # empty non-nullable
        ("order_lines.csv", ",2,1000,100", ",0,1000,100", "quantity"),  # quantity >= 1
        ("order_lines.csv", ",2,1000,100", ",2,1000,2001", "discount"),  # discount > gross
        ("supplier_contracts.csv", ",400,250,", ",400,10001,", "rebate_bp"),
        ("inventory_movements.csv", ",shipment,4", ",shipment,-4", "quantity"),  # magnitude positive
        ("inventory_movements.csv", ",adjustment,-2", ",adjustment,0", "quantity"),  # non-zero
        ("support_tickets.csv", ",9,delivery,low,12,", ",9,delivery,low,8,", "resolved_day"),
    ],
)
def test_malformed_cell_raises_clear_error(mini_copy, filename, old, new, needle):
    rewrite(mini_copy / "sources" / filename, old, new)
    with pytest.raises(FixtureError) as err:
        load_fixture(mini_copy)
    message = str(err.value)
    assert filename in message
    assert needle in message


def test_error_names_file_and_line(mini_copy):
    rewrite(mini_copy / "sources" / "orders.csv", ",10,south", ",ten,south")
    with pytest.raises(FixtureError, match=r"orders\.csv:3"):
        load_fixture(mini_copy)


def test_missing_required_column_raises(mini_copy):
    rewrite(mini_copy / "sources" / "orders.csv", "order_id,customer_id,order_day,region_code,channel",
            "order_id,customer_id,order_day,channel")
    with pytest.raises(FixtureError, match="header"):
        load_fixture(mini_copy)


def test_wrong_column_order_raises(mini_copy):
    rewrite(mini_copy / "sources" / "orders.csv", "order_day,region_code", "region_code,order_day")
    with pytest.raises(FixtureError, match="header"):
        load_fixture(mini_copy)


def test_extra_column_raises(mini_copy):
    rewrite(mini_copy / "sources" / "regions.csv", "region_code,region_name\n",
            "region_code,region_name,extra\n")
    with pytest.raises(FixtureError, match="header"):
        load_fixture(mini_copy)


def test_short_row_raises(mini_copy):
    rewrite(mini_copy / "sources" / "regions.csv", "south,South", "south")
    with pytest.raises(FixtureError, match="fields"):
        load_fixture(mini_copy)


def test_missing_file_raises(mini_copy):
    (mini_copy / "sources" / "products.csv").unlink()
    with pytest.raises(FixtureError, match="products.csv"):
        load_fixture(mini_copy)


def test_missing_events_file_raises(mini_copy):
    (mini_copy / "events.jsonl").unlink()
    with pytest.raises(FixtureError, match="events.jsonl"):
        load_fixture(mini_copy)


def test_duplicate_primary_key_raises(mini_copy):
    rewrite(mini_copy / "sources" / "regions.csv", "south,South", "north,South")
    with pytest.raises(FixtureError, match="duplicate"):
        load_fixture(mini_copy)


def test_empty_nullable_columns_are_the_only_empties(mini_copy):
    # confidential_note is not nullable
    rewrite(mini_copy / "sources" / "support_tickets.csv", "needs call", "")
    with pytest.raises(FixtureError, match="confidential_note"):
        load_fixture(mini_copy)


def test_non_utf8_file_raises(mini_copy):
    (mini_copy / "sources" / "regions.csv").write_bytes(b"region_code,region_name\nnorth,\xff\xfe\n")
    with pytest.raises(FixtureError, match="UTF-8"):
        load_fixture(mini_copy)


# ---------------------------------------------------------------- events


def ev(seq, day, type_, **data):
    return {"seq": seq, "day": day, "type": type_, "data": data}


def test_event_seq_must_strictly_increase(mini_copy):
    set_events(mini_copy, [ev(1, 5, "order_cancelled", order_id="O000001"),
                           ev(1, 6, "order_cancelled", order_id="O000002")])
    with pytest.raises(FixtureError, match="seq"):
        load_fixture(mini_copy)


def test_event_day_must_not_decrease(mini_copy):
    set_events(mini_copy, [ev(1, 6, "order_cancelled", order_id="O000001"),
                           ev(2, 5, "order_cancelled", order_id="O000002")])
    with pytest.raises(FixtureError, match="day"):
        load_fixture(mini_copy)


def test_unknown_event_type_raises(mini_copy):
    set_events(mini_copy, [ev(1, 5, "order_teleported")])
    with pytest.raises(FixtureError, match="type"):
        load_fixture(mini_copy)


def test_event_unknown_data_key_raises(mini_copy):
    set_events(mini_copy, [ev(1, 5, "order_cancelled", order_id="O000001", reason="x")])
    with pytest.raises(FixtureError, match="reason"):
        load_fixture(mini_copy)


def test_event_missing_required_key_raises(mini_copy):
    set_events(mini_copy, [ev(1, 5, "order_line_corrected", order_id="O000001")])
    with pytest.raises(FixtureError, match="line_no"):
        load_fixture(mini_copy)


def test_event_needs_at_least_one_optional_field(mini_copy):
    set_events(mini_copy, [ev(1, 5, "order_line_corrected", order_id="O000001", line_no=1)])
    with pytest.raises(FixtureError, match="at least one"):
        load_fixture(mini_copy)


@pytest.mark.parametrize("bad", [2.0, "2", True, None, 0])
def test_event_quantity_must_be_a_real_positive_int(mini_copy, bad):
    set_events(mini_copy, [ev(1, 5, "order_line_corrected", order_id="O000001", line_no=1, quantity=bad)])
    with pytest.raises(FixtureError, match="quantity"):
        load_fixture(mini_copy)


def test_ticket_updated_allows_explicit_null_resolved_day(mini_copy):
    set_events(mini_copy, [ev(1, 5, "ticket_updated", ticket_id="T00001", resolved_day=None)])
    assert load_fixture(mini_copy).events[0].data == {"ticket_id": "T00001", "resolved_day": None}


def test_nested_order_object_is_validated(mini_copy):
    bad = {"order_id": "O000009", "customer_id": "C00001", "order_day": "x", "region_code": "north",
           "channel": "web"}
    set_events(mini_copy, [ev(1, 5, "order_created", order=bad, lines=[])])
    with pytest.raises(FixtureError, match="order_day"):
        load_fixture(mini_copy)


def test_event_line_that_is_not_json_raises_with_line_number(mini_copy):
    (mini_copy / "events.jsonl").write_text('{"seq": 1\n', encoding="utf-8")
    with pytest.raises(FixtureError, match=r"events\.jsonl:1"):
        load_fixture(mini_copy)


def test_blank_event_line_raises(mini_copy):
    line = json.dumps(ev(1, 5, "order_cancelled", order_id="O000001"))
    (mini_copy / "events.jsonl").write_text(line + "\n\n", encoding="utf-8")
    with pytest.raises(FixtureError, match=r"events\.jsonl:2"):
        load_fixture(mini_copy)


def test_duplicate_json_key_raises(mini_copy):
    (mini_copy / "events.jsonl").write_text(
        '{"seq":1,"day":1,"type":"order_cancelled","data":{"order_id":"O1","order_id":"O2"}}\n',
        encoding="utf-8")
    with pytest.raises(FixtureError, match="duplicate"):
        load_fixture(mini_copy)


def test_erasure_request_id_format(mini_copy):
    set_events(mini_copy, [ev(1, 5, "customer_erasure_requested", request_id="X1", customer_id="C00001")])
    with pytest.raises(FixtureError, match="request_id"):
        load_fixture(mini_copy)
