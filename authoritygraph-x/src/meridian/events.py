"""The at-least-once event feed [EVT-1 to EVT-4]."""

from __future__ import annotations

import copy
import random
from typing import Any

from meridian.constants import MAX_DELIVERY_DELAY
from meridian.model import Event, Version, record_view
from meridian.sources import SourceStore

Delivery = tuple[Event, int]

_EVENT_ROW_KEYS = ("seq", "source", "record_id", "record_version", "committed_at", "effective_at", "deleted")


class EventFeed:
    """Assigns `seq`, schedules deliveries, and tracks acknowledgement per invocation."""

    def __init__(self, seed: str) -> None:
        self._seed = seed
        self.next_seq = 1
        self._events: dict[int, Event] = {}
        self._max_attempt: dict[int, int] = {}
        # Undelivered deliveries: (seq, attempt) -> (deliver_at, rank).
        self._pending: dict[tuple[int, int], tuple[int, float]] = {}
        # Deliveries carried by an invocation that has not ended yet, in carried order.
        self._carried: dict[int, list[tuple[int, int]]] = {}

    @property
    def seed(self) -> str:
        """The scenario seed that orders deliveries (rank) and draws default schedules."""
        return self._seed

    def _rank(self, seq: int, attempt: int) -> float:
        return random.Random(f"{self._seed}:rank:{seq}:{attempt}").random()

    def _default_schedule(self, seq: int, commit_tick: int) -> list[int]:
        rng = random.Random(f"{self._seed}:{seq}")
        first = commit_tick + rng.choice([0, 0, 0, 1, 1, 2])
        ticks = [first]
        if rng.random() < 0.05 and first + 1 <= commit_tick + MAX_DELIVERY_DELAY:
            ticks.append(rng.randint(first + 1, commit_tick + MAX_DELIVERY_DELAY))
        return ticks

    def on_commit(self, version: Version, deliver_at: list[int] | None) -> Event:
        """Produce the event of a committed version and schedule its deliveries.

        Attempts are assigned here, 1, 2, ... in delivery-tick order; deliveries for the same tick keep
        the order the schedule lists them [EVT-2]. Returns the event without `attempt`.
        """
        commit_tick = version["committed_at"]
        seq = self.next_seq
        ticks = self._default_schedule(seq, commit_tick) if deliver_at is None else list(deliver_at)
        if not ticks:
            raise ValueError("an event needs at least one scheduled delivery")
        if any(not commit_tick <= tick <= commit_tick + MAX_DELIVERY_DELAY for tick in ticks):
            raise ValueError(
                f"deliveries {ticks} are outside [{commit_tick}, {commit_tick + MAX_DELIVERY_DELAY}]"
            )
        self.next_seq = seq + 1
        event: Event = {
            "seq": seq,
            "source": version["source"],
            "record_id": version["record_id"],
            "record_version": version["record_version"],
            "committed_at": commit_tick,
            "effective_at": version["effective_at"],
            "deleted": version["deleted"],
            "record": None if version["deleted"] else record_view(version),
        }
        self._events[seq] = event
        for attempt, tick in enumerate(sorted(ticks), start=1):  # sorted() is stable
            self._pending[(seq, attempt)] = (tick, self._rank(seq, attempt))
        self._max_attempt[seq] = len(ticks)
        return copy.deepcopy(event)

    def due(self, tick: int) -> list[Delivery]:
        """Every pending delivery with `deliver_at <= tick` as `(event, attempt)`, ordered by
        `(deliver_at, rank)`. Past-due deliveries (queued while the controller was down) and
        redeliveries are included. Pure: nothing leaves the queue until `carry`.
        """
        ready = [
            (deliver_at, rank, seq, attempt)
            for (seq, attempt), (deliver_at, rank) in self._pending.items()
            if deliver_at <= tick
        ]
        ready.sort()
        return [self._delivery(seq, attempt) for _, _, seq, attempt in ready]

    def _delivery(self, seq: int, attempt: int) -> Delivery:
        event = copy.deepcopy(self._events[seq])
        event["attempt"] = attempt
        return event, attempt

    def carry(self, invocation: int, deliveries: list[Delivery]) -> None:
        """Hand deliveries to an invocation: they leave the queue until it is acknowledged or requeued."""
        keys = [(event["seq"], attempt) for event, attempt in deliveries]
        for key in keys:
            if key not in self._pending:
                raise ValueError(f"delivery {key} is not pending")
        for key in keys:
            del self._pending[key]
        self._carried.setdefault(invocation, []).extend(keys)

    def ack(self, invocation: int) -> None:
        """The invocation ended with `done`: its deliveries are acknowledged [EVT-3]."""
        self._carried.pop(invocation, None)

    def requeue_unacked(self, invocation: int, tick: int) -> None:
        """The invocation did not end with `done`: redeliver every delivery it carried at `tick`.

        Each redelivery gets the highest attempt assigned so far to its event plus one [EVT-2].
        """
        for seq, _ in self._carried.pop(invocation, []):
            attempt = self._max_attempt[seq] + 1
            self._max_attempt[seq] = attempt
            self._pending[(seq, attempt)] = (tick, self._rank(seq, attempt))

    def pending(self) -> list[dict[str, Any]]:
        """Undelivered deliveries as snapshot rows (`pending_deliveries`), in delivery order."""
        rows = [
            {"seq": seq, "attempt": attempt, "deliver_at": deliver_at, "rank": rank}
            for (seq, attempt), (deliver_at, rank) in self._pending.items()
        ]
        rows.sort(key=lambda row: (row["deliver_at"], row["rank"], row["seq"], row["attempt"]))
        return rows

    def events(self) -> list[dict[str, Any]]:
        """Every event as snapshot rows (`events`: no record body, which the versions hold), by `seq`.

        `max_attempt` is the highest attempt assigned so far to the event, so redelivery numbering survives
        a snapshot even when the highest attempt is no longer pending.
        """
        rows = []
        for seq in sorted(self._events):
            row = {key: self._events[seq][key] for key in _EVENT_ROW_KEYS}
            row["max_attempt"] = self._max_attempt[seq]
            rows.append(row)
        return rows

    def load_events(self, rows: list[dict[str, Any]], store: SourceStore) -> None:
        """Restore events from snapshot rows; each `record` is rebuilt from the stored version."""
        for row in rows:
            version = store.version(row["source"], row["record_id"], row["record_version"])
            if version is None:
                raise ValueError(f"event {row['seq']} names a version that is not in the store")
            event = {key: row[key] for key in _EVENT_ROW_KEYS}
            event["record"] = None if row["deleted"] else record_view(version)
            self._events[row["seq"]] = event
            self._max_attempt[row["seq"]] = max(
                self._max_attempt.get(row["seq"], 0), row.get("max_attempt", 0)
            )
            self.next_seq = max(self.next_seq, row["seq"] + 1)

    def load_pending(self, rows: list[dict[str, Any]]) -> None:
        """Restore undelivered deliveries from snapshot rows; call `load_events` first."""
        for row in rows:
            seq, attempt = row["seq"], row["attempt"]
            if seq not in self._events:
                raise ValueError(f"pending delivery names unknown event {seq}")
            self._pending[(seq, attempt)] = (row["deliver_at"], row["rank"])
            self._max_attempt[seq] = max(self._max_attempt.get(seq, 0), attempt)
