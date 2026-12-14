"""One invocation's work. The events it carries, and on a `tick` the held versions that have become effective,
form a batch: the batch updates the cache, and the difference between the rows the cache called for before and
after it is written to the replicas.

Saved state (checkpoint store): the cache (`v1/cache/<source>`), the cursor (`v1/cursor`: the highest event
seq applied, the recently applied seqs, and the tick validity windows were last judged at), the work kept
for unavailable replicas (`v1/pending/<replica>`), and the journal of the batch being written (`v1/journal`:
its commands and the replicas that have not received them yet), which a restart writes out before anything else.
"""

import desired
from replicas import PENDING, ReplicaWriter
from state import SourceCache

STATE = "v1/"
CURSOR = "v1/cursor"
JOURNAL = "v1/journal"
RECENT_TICKS = 30


def _summary(triggers):
    parts = []
    for trigger in triggers:
        if trigger["kind"] == "events":
            parts.append(f"events x{len(trigger['events'])}")
        elif trigger["kind"] == "replica_available":
            parts.append(f"replica_available {trigger['replica']}")
        else:
            parts.append(trigger["kind"])
    return ", ".join(parts)


class Controller:
    def __init__(self, platform):
        self.platform = platform
        self.cache = None
        self.bootstrap = False

    def invoke(self, invocation, now, triggers):
        kinds = {trigger["kind"] for trigger in triggers}
        self.platform.log("info", f"invocation {invocation} at tick {now}: {_summary(triggers)}")
        resumed = self._start(now) if "start" in kinds else False
        available = self.writer.available()
        returned = {trigger["replica"] for trigger in triggers if trigger["kind"] == "replica_available"}
        for replica in self.writer.order:
            if replica in available and self.writer.pending.get(replica) and ("start" in kinds or replica in returned):
                self.writer.flush(replica)
        events = [event for trigger in triggers if trigger["kind"] == "events" for event in trigger["events"]]
        fresh, skipped = self._fresh(events)
        if resumed:
            self.platform.log(
                "info", f"resumed from checkpoint watermark={self.watermark}, skipped {skipped} redelivered events"
            )
        if fresh or "tick" in kinds or self.bootstrap:
            self._batch(now, fresh, "tick" in kinds, available)

    # --- state -----------------------------------------------------------------------------------------------

    def _start(self, now):
        """Load the saved state, or build it from the sources when there is none. True when resuming."""
        catalog = self.platform.query("catalog.actions")
        self.actions = catalog["actions"]
        order = [f"{app}/{region}" for region in catalog["regions"] for app in sorted(self.actions)]
        items = dict(self.platform.query("checkpoint.list", prefix=STATE)["items"])
        pending = {key[len(PENDING):]: value for key, value in items.items() if key.startswith(PENDING)}
        self.writer = ReplicaWriter(self.platform, order, pending)
        cursor = items.get(CURSOR)
        journal = items.get(JOURNAL)
        if journal is not None:
            if cursor is not None:
                self._finish(journal)
            self.platform.command("checkpoint.delete", key=JOURNAL)
        if cursor is None:
            self.cache = SourceCache(self.platform)
            count = self.cache.load_sources()
            self.watermark, self.recent, self.as_of = 0, {}, now
            self.desired = desired.empty(self.actions)
            self.bootstrap = True
            self.platform.log("info", f"no saved state; loaded {count} records from the sources")
            return False
        self.cache = SourceCache.restore(self.platform, items)
        self.watermark, self.recent, self.as_of = cursor["watermark"], cursor["recent"], cursor["as_of"]
        self.desired = desired.compute(self.cache, self.actions, self.as_of)
        self.bootstrap = False
        return True

    def _finish(self, journal):
        """Write an interrupted batch to the replicas it had not reached; an unavailable one keeps it as pending."""
        available = self.writer.available()
        remaining = [replica for replica in self.writer.order if replica in journal["replicas"]]
        for replica in remaining:
            app = replica.split("/")[0]
            commands = journal["commands"][app]
            if replica in available:
                self.writer.send({app: commands}, journal["watermark"], {replica})
            else:
                self.writer.keep(replica, commands, journal["watermark"])
        for key, value in self.writer.saved():
            if value:
                self.platform.command("checkpoint.put", key=key, value=value)
            else:
                self.platform.command("checkpoint.delete", key=key)
        self.platform.log("info", f"re-applied batch watermark={journal['watermark']} to {len(remaining)} replicas")

    def _fresh(self, events):
        """The events not applied yet, and how many redelivered ones were already applied."""
        fresh, skipped, seen = [], 0, set()
        for event in events:
            if event["seq"] in seen:
                continue
            seen.add(event["seq"])
            if event["attempt"] > 1 and str(event["seq"]) in self.recent:
                skipped += 1
                continue
            fresh.append(event)
        return fresh, skipped

    def _remember(self, events, now):
        for event in events:
            self.recent[str(event["seq"])] = event["committed_at"]
        self.recent = {seq: tick for seq, tick in self.recent.items() if tick >= now - RECENT_TICKS}

    def _save(self):
        for key, value in self.cache.saved():
            self.platform.command("checkpoint.put", key=key, value=value)
        cursor = {"watermark": self.watermark, "recent": self.recent, "as_of": self.as_of}
        self.platform.command("checkpoint.put", key=CURSOR, value=cursor)
        for key, value in self.writer.saved():
            if value:
                self.platform.command("checkpoint.put", key=key, value=value)
            else:
                self.platform.command("checkpoint.delete", key=key)

    # --- the batch -------------------------------------------------------------------------------------------

    def _batch(self, now, events, tick, available):
        for event in events:
            self.cache.apply(event, now)
        if tick:
            self.cache.mature(now)
            self.as_of = now
        after = desired.compute(self.cache, self.actions, self.as_of)
        commands = desired.changes(self.desired, after)
        watermark = max((event["seq"] for event in events), default=self.watermark)
        self.watermark = max(self.watermark, watermark)
        self._remember(events, now)
        self.writer.queue(commands, watermark, available)
        targets = [r for r in self.writer.order if r in available and commands.get(r.split("/")[0])]
        journal = {"watermark": watermark, "commands": commands, "replicas": list(targets)}
        if targets:
            self.platform.command("checkpoint.put", key=JOURNAL, value=journal)
        self._save()
        for replica in targets:
            self.writer.send(commands, watermark, {replica})
            journal["replicas"].remove(replica)
            if journal["replicas"]:
                self.platform.command("checkpoint.put", key=JOURNAL, value=journal)
            else:
                self.platform.command("checkpoint.delete", key=JOURNAL)
        self.desired = after
        self.bootstrap = False
