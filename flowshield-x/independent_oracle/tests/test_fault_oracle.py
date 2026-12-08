"""The fault-point oracle (independent_oracle/fault_oracle.py): the expected partial surface state at a
fault point (processing-contract.md sections 4 and 5), computed as a pure function of the fixture."""

from pathlib import Path

import pytest

from independent_oracle.fault_oracle import (FAULTING_SURFACES, FaultPointError, fault_point_state)
from independent_oracle.loader import load_fixture
from independent_oracle.publication_oracle import expected_surfaces

MINI = Path(__file__).resolve().parent / "fixtures" / "mini"
SCHEDULE = list(range(60))


@pytest.fixture(scope="module")
def expected():
    return expected_surfaces(load_fixture(MINI), SCHEDULE)


def _day_with_deliveries(expected, minimum=2):
    by_day = {}
    for d in expected.deliveries:
        by_day.setdefault(d.delivered_day, []).append(d)
    for day in sorted(by_day):
        if len(by_day[day]) >= minimum:
            return day, by_day[day]
    raise AssertionError("no day has enough deliveries in the mini fixture")


def test_a_publication_fault_commits_the_jobs_before_it_and_the_faulting_one_up_to_its_checkpoint(expected):
    day, today = _day_with_deliveries(expected, minimum=2)
    state = fault_point_state(expected, day, "publication.delivered", 2)
    # the first job of the day is fully committed and ledgered
    first = today[0]
    assert state.committed.get(first.recipient_id, {}).get(first.pid) == first.canonical_json
    assert first.pid in state.ledger_pubs
    # the faulting (second) job reached deliver: its outbox is committed but it is not ledgered yet
    second = today[1]
    assert state.faulting_pid == second.pid
    assert state.faulting_surfaces == FAULTING_SURFACES["publication.delivered"]
    assert state.committed.get(second.recipient_id, {}).get(second.pid) == second.canonical_json
    assert second.pid not in state.ledger_pubs and state.faulting_ledgered is False


def test_the_faulting_surfaces_grow_with_the_checkpoint(expected):
    day, today = _day_with_deliveries(expected, minimum=1)
    rendered = fault_point_state(expected, day, "publication.rendered", 1)
    staged = fault_point_state(expected, day, "publication.staged", 1)
    appended = fault_point_state(expected, day, "publication.ledger_appended", 1)
    assert rendered.faulting_surfaces == frozenset()
    assert staged.faulting_surfaces == frozenset({"shared"})
    assert appended.faulting_surfaces == frozenset({"shared", "export", "cache", "outbox"})
    # only after ledger_appended is the faulting delivery ledgered
    assert rendered.faulting_pid not in rendered.ledger_pubs
    assert appended.faulting_pid in appended.ledger_pubs and appended.faulting_ledgered is True


def test_the_committed_set_before_the_day_matches_the_oracle_view(expected):
    day, _today = _day_with_deliveries(expected, minimum=1)
    state = fault_point_state(expected, day, "publication.rendered", 1)
    # at the first render of the day nothing of the day is committed yet: the committed set is exactly
    # the present outbox at the end of the previous day
    prev_present = {rid: {pid for pid, e in view.items() if e["status"] == "present"}
                    for rid, view in expected.recipients_on(day - 1).items()}
    got = {rid: set(pids) for rid, pids in state.committed.items() if pids}
    prev = {rid: pids for rid, pids in prev_present.items() if pids}
    assert got == prev


def test_an_out_of_range_fault_count_is_a_fault_point_error(expected):
    day, today = _day_with_deliveries(expected, minimum=1)
    with pytest.raises(FaultPointError):
        fault_point_state(expected, day, "publication.delivered", len(today) + 1)


def test_an_unknown_checkpoint_is_rejected(expected):
    with pytest.raises(FaultPointError):
        fault_point_state(expected, 30, "nope.whatever", 1)
