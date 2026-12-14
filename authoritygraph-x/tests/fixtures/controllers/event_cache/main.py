"""A deliberately naive event-driven controller: the control for the event-cache regressions.

After one full read on `start` it never reads a source again. Every delivered event payload is applied to a cached
view of the records, the highest `record_version` that is effective winning ([SRC-1], [EVT-1]); a version that is
future-dated waits in the cache until its `effective_at`; an exception or delegation boundary is acted on from the
cached record. Rows are then derived from that cached view and written, so a commit that was delivered is acted on
although a commit of the same few ticks that cancels it, or revises the boundary, has not been delivered yet
([EVT-2]). The authorization model and the row planning are the incremental reference's (they are not what this
control tests); only the way the view is kept differs.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "..", "..", "reference_solutions", "incremental"))

from rb_client import Client  # noqa: E402
from rb_engine import Engine  # noqa: E402
from rb_model import SOURCES  # noqa: E402


LOG_PREFIX = "event_cache source_queries"


class CountingClient(Client):
    """The platform client, counting its `sources.*` queries: the observation log does not record queries, so the
    control reports the count itself (one `log` line per invocation) and a test asserts on it."""

    def __init__(self):
        super().__init__()
        self.source_queries = 0

    def query(self, op, **args):
        if op.startswith("sources."):
            self.source_queries += 1
        return super().query(op, **args)


class EventCacheEngine(Engine):
    """The reference's engine with its freshness barrier removed: the sources are read on `start` only."""

    def __init__(self, client):
        super().__init__(client)
        self.start_queries = 0  # the `sources.*` queries made by `_start`
        self.versions: dict = {}  # (source, record_id) -> {record_version: (effective_at, view or None)}
        self.applied: dict = {}  # (source, record_id) -> the highest record_version applied to the world

    def _start(self, now, events):
        before = self.client.source_queries
        super()._start(now, events)
        self.start_queries += self.client.source_queries - before
        self.versions = {}
        self.applied = {
            (source, rid): view["record_version"] for source in SOURCES for rid, view in self.world.src[source].items()
        }
        self._cache(events)

    def _persist(self, invocation):
        total = self.client.source_queries
        self.client.log("info", f"{LOG_PREFIX} total={total} outside_start={total - self.start_queries}")
        super()._persist(invocation)

    def _cache(self, events):
        for event in events:
            key = (event["source"], event["record_id"])
            if key[0] in SOURCES and event["record_version"] > self.applied.get(key, 0):
                self.versions.setdefault(key, {})[event["record_version"]] = (event["effective_at"], event["record"])

    def _incremental(self, now, triggers):
        self._cache([e for t in triggers if t["kind"] == "events" for e in t["events"]])
        changes = []
        for key in sorted(self.versions):
            held = self.versions[key]
            due = [v for v, (effective_at, _) in held.items() if effective_at <= now]
            if due:
                top = max(due)
                self.applied[key] = top
                changes.append((key[0], key[1], held[top][1]))
                for v in [v for v in held if v <= top]:
                    del held[v]
        self.world.apply(now, changes)  # also lets the cached exception and delegation boundaries pass
        self._collect_pending([c[0] for c in changes], [c[1] for c in changes])


def main() -> None:
    client = CountingClient()
    engine = EventCacheEngine(client)
    while True:
        message = client.read_message()
        if message is None:
            return
        if message.get("op") == "invoke":
            engine.invoke(message["invocation"], message["now"], message["triggers"])


if __name__ == "__main__":
    main()
