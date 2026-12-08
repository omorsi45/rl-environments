"""The at-least-once event feed: EVT-1 to EVT-4."""

import random

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from meridian.constants import MAX_DELIVERY_DELAY
from meridian.events import EventFeed
from meridian.sources import SourceStore


def body(status: str = "active") -> dict:
    return {"status": status, "department_id": "D-X", "home_region": "eu", "kind": "employee",
            "display_name": "N"}  # fmt: skip


class World:
    """A store and a feed wired the way the runtime wires them: commit, then on_commit."""

    def __init__(self, seed: str = "seed"):
        self.store = SourceStore()
        self.feed = EventFeed(seed)

    def commit(self, tick, record_id="P-0001", deliver_at=None, status="active", **kwargs):
        version = self.store.commit(tick, "hr", record_id, body(status), **kwargs)
        return self.feed.on_commit(version, deliver_at)


def drain(feed: EventFeed, start: int, end: int):
    """Deliver everything due at each tick in [start, end), acknowledging every invocation."""
    seen = []
    for tick in range(start, end):
        due = feed.due(tick)
        if due:
            feed.carry(tick, due)
            feed.ack(tick)
            seen.extend((tick, event["seq"], attempt) for event, attempt in due)
    return seen


def delivery_ticks(feed: EventFeed, seq: int) -> list[tuple[int, int]]:
    """(deliver_at, attempt) of every pending delivery of one event, in attempt order."""
    return sorted((row["deliver_at"], row["attempt"]) for row in feed.pending() if row["seq"] == seq)


# --- event shape (EVT-1) ---------------------------------------------------------------------------


def test_event_shape_and_seq_starts_at_one():
    world = World()
    first = world.commit(5, status="active")
    second = world.commit(5, record_id="P-0002", status="leave")
    assert (first["seq"], second["seq"]) == (1, 2)
    assert "attempt" not in first
    assert first == {
        "seq": 1,
        "source": "hr",
        "record_id": "P-0001",
        "record_version": 1,
        "committed_at": 5,
        "effective_at": 5,
        "deleted": False,
        "record": {
            "record_id": "P-0001",
            "record_version": 1,
            "committed_at": 5,
            "effective_at": 5,
            **body("active"),
        },
    }


def test_event_carries_the_committed_version_not_the_current_state():
    # Catches building the record from the current state: a future-dated commit has current state v1.
    world = World()
    world.commit(1)
    event = world.commit(2, status="terminated", effective_at=500)
    assert event["record_version"] == 2
    assert event["record"]["status"] == "terminated"
    assert event["effective_at"] == 500


def test_deleted_version_event_has_null_record():
    world = World()
    world.commit(1)
    version = world.store.commit(2, "hr", "P-0001", {}, deleted=True)
    event = world.feed.on_commit(version, [2])
    assert event["deleted"] is True
    assert event["record"] is None


def test_event_is_not_aliased_to_feed_state():
    world = World()
    event = world.commit(1, deliver_at=[1])
    event["record"]["status"] = "junk"
    due_event, _ = world.feed.due(1)[0]
    assert due_event["record"]["status"] == "active"
    due_event["record"]["status"] = "junk"
    again, _ = world.feed.due(1)[0]
    assert again["record"]["status"] == "active"


def test_seq_continues_from_a_loaded_next_seq():
    # Catches restarting seq at 1 on a platform continued from a snapshot (EVT-1).
    feed = EventFeed("seed")
    feed.next_seq = 4711
    store = SourceStore()
    version = store.commit(1, "hr", "P-0001", body())
    assert feed.on_commit(version, [1])["seq"] == 4711
    assert feed.next_seq == 4712


# --- delivery schedule (EVT-2) ---------------------------------------------------------------------


@settings(max_examples=200)
@given(seed=st.text(max_size=12), commit_tick=st.integers(0, 5000), n_events=st.integers(1, 6))
def test_default_delivery_schedule_bounds(seed, commit_tick, n_events):
    # Catches a default schedule that leaves [c, c + 4], has no delivery, or has more than two.
    world = World(seed)
    for i in range(n_events):
        event = world.commit(commit_tick, record_id=f"P-{i:04d}")
        ticks = [tick for tick, _ in delivery_ticks(world.feed, event["seq"])]
        assert 1 <= len(ticks) <= 2
        assert all(commit_tick <= tick <= commit_tick + MAX_DELIVERY_DELAY for tick in ticks)


def test_default_schedule_follows_the_documented_formula():
    # Pins the RNG derivation and call order of the platform note in EVT-2, including the duplicate rule.
    world = World("formula")
    duplicates = 0
    for i in range(600):
        c = 100 + i
        event = world.commit(c, record_id=f"P-{i:04d}")
        rng = random.Random(f"formula:{event['seq']}")
        first = c + rng.choice([0, 0, 0, 1, 1, 2])
        expected = [first]
        if rng.random() < 0.05 and first + 1 <= c + 4:
            expected.append(rng.randint(first + 1, c + 4))
        duplicates += len(expected) - 1
        assert [tick for tick, _ in delivery_ticks(world.feed, event["seq"])] == expected
    assert duplicates > 0  # the duplicate branch is actually exercised


def test_delivery_is_deterministic():
    # Catches unseeded randomness or hash-order dependence: same seed, same commits, same deliveries.
    def run(seed):
        world = World(seed)
        for i in range(40):
            world.commit(10 + i // 4, record_id=f"P-{i:04d}")
        return drain(world.feed, 0, 70)

    assert run("alpha") == run("alpha")
    assert run("alpha") != run("beta")


def test_explicit_deliver_at_used():
    world = World()
    event = world.commit(100, deliver_at=[103, 101, 101])
    assert delivery_ticks(world.feed, event["seq"]) == [(101, 1), (101, 2), (103, 3)]


def test_attempts_assigned_at_commit_in_delivery_tick_order():
    # EVT-2: attempts follow delivery-tick order, not list order, and are fixed at commit.
    world = World()
    event = world.commit(100, deliver_at=[104, 100])
    assert delivery_ticks(world.feed, event["seq"]) == [(100, 1), (104, 2)]
    delivered = [(e["attempt"], a) for e, a in world.feed.due(104)]
    assert sorted(a for _, a in delivered) == [1, 2]
    assert all(e_attempt == a for e_attempt, a in delivered)


@pytest.mark.parametrize("deliver_at", [[], [99], [105], [100, 105]])
def test_deliver_at_outside_the_window_is_rejected(deliver_at):
    # EVT-2: every scheduled delivery is in [c, c + 4] and an event has at least one.
    world = World()
    version = world.store.commit(100, "hr", "P-0001", body())
    with pytest.raises(ValueError):
        world.feed.on_commit(version, deliver_at)


def test_order_within_tick_can_differ_from_seq():
    # The rank rule orders deliveries of one tick; some seed must reorder against seq (reordering is real).
    reordered = None
    for i in range(200):
        seed = f"order-{i}"
        world = World(seed)
        for j in range(4):
            world.commit(10, record_id=f"P-{j:04d}", deliver_at=[10])
        order = [event["seq"] for event, _ in world.feed.due(10)]
        expected = sorted(
            range(1, 5), key=lambda seq: random.Random(f"{seed}:rank:{seq}:1").random()
        )  # fmt: skip
        assert order == expected
        if order != sorted(order):
            reordered = seed
    assert reordered is not None


def test_due_orders_by_deliver_at_before_rank():
    # Catches ranking across ticks: an older deliver_at always comes first.
    world = World()
    world.commit(10, record_id="P-0001", deliver_at=[12])
    world.commit(10, record_id="P-0002", deliver_at=[10])
    world.commit(10, record_id="P-0003", deliver_at=[11])
    assert [e["record_id"] for e, _ in world.feed.due(12)] == ["P-0002", "P-0003", "P-0001"]


def test_due_is_pure_and_excludes_future_deliveries():
    world = World()
    world.commit(10, deliver_at=[10, 13])
    assert [a for _, a in world.feed.due(10)] == [1]
    assert [a for _, a in world.feed.due(10)] == [1]
    assert [a for _, a in world.feed.due(12)] == [1]  # still pending until carried
    assert world.feed.due(9) == []
    assert [a for _, a in world.feed.due(13)] == [1, 2]


def test_due_returns_deliveries_queued_while_the_controller_was_down():
    # EVT-4: deliveries that fell due earlier come first, then those due now, each group by rank.
    world = World()
    world.commit(10, record_id="P-0001", deliver_at=[11])
    world.commit(10, record_id="P-0002", deliver_at=[10])
    world.commit(14, record_id="P-0003", deliver_at=[14])
    got = world.feed.due(14)
    assert [e["record_id"] for e, _ in got] == ["P-0002", "P-0001", "P-0003"]


# --- acknowledgement and redelivery (EVT-3) --------------------------------------------------------


def test_carried_deliveries_leave_the_queue():
    world = World()
    world.commit(10, deliver_at=[10])
    due = world.feed.due(10)
    world.feed.carry(1, due)
    assert world.feed.due(10) == []
    assert world.feed.pending() == []


def test_unacked_deliveries_redelivered_with_attempt_plus_one():
    # Catches redelivery reusing the attempt or numbering it from the delivered attempt: the redelivery
    # gets the highest attempt assigned so far plus one (EVT-2), here 3 because attempt 2 is scheduled.
    world = World()
    event = world.commit(100, deliver_at=[100, 104])
    first = world.feed.due(100)
    assert [(e["seq"], a) for e, a in first] == [(event["seq"], 1)]
    world.feed.carry(7, first)
    world.feed.requeue_unacked(7, 103)
    assert delivery_ticks(world.feed, event["seq"]) == [(103, 3), (104, 2)]
    redelivered = world.feed.due(103)
    assert [(e["seq"], a, e["attempt"]) for e, a in redelivered] == [(event["seq"], 3, 3)]
    # Attempts are unique but not increasing in delivery order: 3 at tick 103, then 2 at tick 104.
    world.feed.carry(8, redelivered)
    world.feed.ack(8)
    assert [a for _, a in world.feed.due(104)] == [2]


def test_redelivery_attempt_is_the_highest_assigned_so_far_even_when_already_delivered():
    world = World()
    event = world.commit(100, deliver_at=[100, 101])
    for invocation, tick in ((1, 100), (2, 101)):
        due = world.feed.due(tick)
        world.feed.carry(invocation, due)
    world.feed.requeue_unacked(1, 105)
    world.feed.requeue_unacked(2, 105)
    attempts = sorted(a for _, a in world.feed.due(105))
    assert attempts == [3, 4]
    assert event["seq"] == 1


def test_requeue_covers_every_delivery_of_the_invocation_with_distinct_attempts():
    # Catches redelivering one entry per event: two deliveries carried together are both redelivered.
    world = World()
    world.commit(100, deliver_at=[100, 100])
    due = world.feed.due(100)
    assert sorted(a for _, a in due) == [1, 2]
    world.feed.carry(5, due)
    world.feed.requeue_unacked(5, 103)
    assert sorted(a for _, a in world.feed.due(103)) == [3, 4]


def test_redelivery_repeats_after_another_crash():
    world = World()
    world.commit(100, deliver_at=[100])
    for expected_attempt, (invocation, tick) in enumerate([(1, 100), (2, 103), (3, 106)], start=1):
        due = world.feed.due(tick)
        assert [a for _, a in due] == [expected_attempt]
        world.feed.carry(invocation, due)
        world.feed.requeue_unacked(invocation, tick + 3)


def test_acked_deliveries_are_never_redelivered():
    world = World()
    world.commit(100, deliver_at=[100])
    world.feed.carry(1, world.feed.due(100))
    world.feed.ack(1)
    world.feed.requeue_unacked(1, 103)
    assert world.feed.due(200) == []


def test_ack_is_per_invocation():
    # Catches an ack that clears every invocation's carried set.
    world = World()
    world.commit(100, record_id="P-0001", deliver_at=[100])
    world.commit(100, record_id="P-0002", deliver_at=[101])
    world.feed.carry(1, world.feed.due(100))
    world.feed.carry(2, world.feed.due(101))
    world.feed.ack(2)
    world.feed.requeue_unacked(1, 105)
    world.feed.requeue_unacked(2, 105)
    assert [e["record_id"] for e, _ in world.feed.due(105)] == ["P-0001"]


def test_requeue_without_carry_is_a_no_op():
    world = World()
    world.commit(100, deliver_at=[100])
    world.feed.requeue_unacked(99, 103)
    assert [a for _, a in world.feed.due(103)] == [1]


def test_requeued_redelivery_sorts_after_deliveries_that_fell_due_earlier():
    # EVT-4 with EVT-3: a redelivery's deliver_at is the restart tick, so deliveries queued while the
    # controller was down (earlier deliver_at) precede it, and deliveries due at the restart tick tie by rank.
    world = World()
    world.commit(100, record_id="P-0001", deliver_at=[100])
    world.commit(100, record_id="P-0002", deliver_at=[101])
    world.feed.carry(1, world.feed.due(100))
    world.feed.requeue_unacked(1, 103)
    got = world.feed.due(103)
    assert [(e["record_id"], a) for e, a in got] == [("P-0002", 1), ("P-0001", 2)]


# --- persistence (EVT-4: pending deliveries are kept in the snapshot) ------------------------------------


def test_pending_round_trip_through_snapshot_rows():
    world = World("persist")
    for i in range(12):
        world.commit(10 + i % 3, record_id=f"P-{i:04d}")
    world.feed.carry(1, world.feed.due(10))
    world.feed.requeue_unacked(1, 20)
    rows = world.feed.pending()
    events = world.feed.events()
    assert {"seq", "attempt", "deliver_at", "rank"} == set(rows[0])
    assert {
        "seq", "source", "record_id", "record_version", "committed_at", "effective_at", "deleted",
        "max_attempt",
    } == set(events[0])  # fmt: skip
    restored = EventFeed("persist")
    restored.load_events(events, world.store)
    restored.load_pending(rows)
    restored.next_seq = world.feed.next_seq
    assert restored.pending() == rows
    assert restored.due(30) == world.feed.due(30)
    assert restored.next_seq == world.feed.next_seq


def test_loaded_redelivery_keeps_attempts_unique():
    # A redelivery queued before the snapshot (attempt 3) must not collide after it is loaded and delivered.
    world = World()
    event = world.commit(100, deliver_at=[100, 104])
    world.feed.carry(1, world.feed.due(100))
    world.feed.requeue_unacked(1, 103)
    restored = EventFeed("seed")
    restored.load_events(world.feed.events(), world.store)
    restored.load_pending(world.feed.pending())
    assert delivery_ticks(restored, event["seq"]) == [(103, 3), (104, 2)]
    due = restored.due(104)
    restored.carry(9, due)
    restored.requeue_unacked(9, 107)
    assert sorted(a for _, a in restored.due(107)) == [4, 5]


def test_max_attempt_survives_a_snapshot_when_a_higher_attempt_was_already_acked():
    # Catches redelivery numbering reusing an attempt after a save/load (EVT-2: `(seq, attempt)` is unique):
    # attempt 3 (a redelivery) was delivered and acknowledged, attempt 2 is still pending, so the pending rows
    # alone only show 2. The events rows carry the highest attempt ever assigned.
    world = World()
    event = world.commit(100, deliver_at=[100, 104])
    world.feed.carry(1, world.feed.due(100))
    world.feed.requeue_unacked(1, 103)  # attempt 3 at 103
    world.feed.carry(2, world.feed.due(103))
    world.feed.ack(2)
    assert [(row["seq"], row["attempt"]) for row in world.feed.pending()] == [(event["seq"], 2)]
    assert [row["max_attempt"] for row in world.feed.events()] == [3]
    restored = EventFeed("seed")
    restored.load_events(world.feed.events(), world.store)
    restored.load_pending(world.feed.pending())
    restored.carry(3, restored.due(104))
    restored.requeue_unacked(3, 107)
    assert delivery_ticks(restored, event["seq"]) == [(107, 4)]


def test_feed_exposes_its_seed():
    assert EventFeed("abc").seed == "abc"


def test_load_pending_rejects_an_unknown_event():
    feed = EventFeed("seed")
    with pytest.raises(ValueError):
        feed.load_pending([{"seq": 3, "attempt": 1, "deliver_at": 5, "rank": 0.5}])


# --- whole-feed properties --------------------------------------------------------------------------


@settings(max_examples=100, deadline=None)
@given(
    seed=st.text(max_size=8),
    commits=st.lists(st.tuples(st.integers(0, 15), st.integers(0, 3)), min_size=1, max_size=12),
    crash_plan=st.lists(st.booleans(), min_size=40, max_size=40),
)
def test_every_event_is_eventually_acked_and_seq_attempt_is_unique(seed, commits, crash_plan):
    # Catches lost deliveries and duplicate (seq, attempt) pairs under any crash pattern (EVT-2, EVT-3).
    world = World(seed)
    by_tick: dict[int, list[int]] = {}
    for tick, rec in commits:
        by_tick.setdefault(tick, []).append(rec)
    delivered: list[tuple[int, int]] = []
    acked: set[int] = set()
    down_until = -1
    invocation = 0
    plan = iter(crash_plan)
    for tick in range(0, 80):
        for rec in by_tick.get(tick, []):
            world.commit(tick, record_id=f"P-{rec:04d}")
        if tick < down_until:
            continue
        due = world.feed.due(tick)
        if not due:
            continue
        invocation += 1
        world.feed.carry(invocation, due)
        delivered.extend((e["seq"], a) for e, a in due)
        if next(plan, False) and tick < 60:
            world.feed.requeue_unacked(invocation, tick + 3)
            down_until = tick + 3
        else:
            world.feed.ack(invocation)
            acked.update(e["seq"] for e, _ in due)
    assert len(delivered) == len(set(delivered))
    assert acked == set(range(1, world.feed.next_seq))
    assert world.feed.pending() == []
