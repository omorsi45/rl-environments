"""The platform state a run starts from and ends in: sources, events, replicas, checkpoint, business, counters."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from meridian.checkpoint import CheckpointStore, canonical
from meridian.events import EventFeed
from meridian.replicas import ReplicaSet
from meridian.sources import SourceStore


def business_key(*parts: Any) -> str:
    """The snapshot `business.key` text: the canonical JSON of the array `parts` (`operations.md`)."""
    return canonical(list(parts))


@dataclass
class PlatformState:
    """Everything a snapshot holds.

    `business` maps `(app, key)` to the decoded `value`, where `key` is the canonical JSON text of the
    row's key array (build it with `business_key`). The business hook of a run reads and writes it.

    `tick` is the last tick executed (`-1` on a platform that has not run). `queued_triggers` holds the
    replica ids of the `replica_available` triggers that arose and have not been delivered yet [EVT-4];
    no other kind of trigger is ever queued. `next_invocation` and `next_chg` are the numbers the next
    invocation and the next applied replica command get.
    """

    sources: SourceStore
    feed: EventFeed
    replicas: ReplicaSet
    checkpoint: CheckpointStore
    business: dict[tuple[str, str], Any] = field(default_factory=dict)
    tick: int = -1
    next_invocation: int = 1
    next_chg: int = 1
    queued_triggers: set[str] = field(default_factory=set)

    @classmethod
    def new(cls, seed: str = "") -> PlatformState:
        """An empty platform whose event feed draws its schedules and ranks from `seed`."""
        return cls(SourceStore(), EventFeed(seed), ReplicaSet(), CheckpointStore())
