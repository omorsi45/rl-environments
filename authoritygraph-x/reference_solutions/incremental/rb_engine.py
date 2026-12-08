"""The event-driven controller: one full reconciliation on `start`, then work proportional to what changed."""

from __future__ import annotations

import heapq

from rb_client import Rejected, Unavailable
from rb_model import ACTION_APP, APP_ACTIONS, SOURCES, World
from rb_plan import Replica, plan

REGIONS = ("eu", "us", "apac")
REPLICA_IDS = sorted(f"{app}/{region}" for app in APP_ACTIONS for region in REGIONS)
# Sources whose versions can become effective later than they are committed [SRC-2]: they are also polled.
LATE_SOURCES = ("hr", "policies", "services")
TIMED_SOURCES = ("delegations", "exceptions")
CKPT = "rb/"


class Engine:
    def __init__(self, client):
        self.client = client
        self.world = World()
        self.replicas = {rid: Replica(*rid.split("/")) for rid in REPLICA_IDS}
        self.needs_full: set = set(REPLICA_IDS)
        self.pend: dict = {rid: set() for rid in REPLICA_IDS}
        self.idx: dict = {name: {} for name in SOURCES}
        self.sched: list = []
        self.sched_set: set = set()
        self.idx_dirty: set = set()
        self.sched_dirty = False
        self.stale_written = None
        self.broken = True
        self.now = 0

    # ---- scheduling ----------------------------------------------------------------------------------------

    def _schedule(self, tick, source, rid):
        entry = (tick, source, rid)
        if tick > self.now and entry not in self.sched_set:
            self.sched_set.add(entry)
            heapq.heappush(self.sched, entry)
            self.sched_dirty = True

    def _schedule_record(self, source, view):
        if source in TIMED_SOURCES and view is not None:
            for field in ("valid_from", "valid_until"):
                if isinstance(view.get(field), int):
                    self._schedule(view[field], source, view["record_id"])

    def _pop_due(self):
        dirty, timed = set(), False
        while self.sched and self.sched[0][0] <= self.now:
            entry = heapq.heappop(self.sched)
            self.sched_set.discard(entry)
            self.sched_dirty = True
            # A boundary is acted on only after reading the record again: a revision committed just before it
            # may not have been delivered yet, and the sources, not the cached copy, decide.
            dirty.add((entry[1], entry[2]))
            timed = timed or entry[1] in TIMED_SOURCES
        return dirty, timed

    # ---- reading sources -----------------------------------------------------------------------------------

    def _list(self, source):
        return self.client.query("sources.list", source=source)["records"]

    def _note_version(self, source, view):
        if view is not None:
            known = self.idx[source].get(view["record_id"], 0)
            if view["record_version"] > known:
                self.idx[source][view["record_id"]] = view["record_version"]
                self.idx_dirty.add(source)

    def _start(self, now, events):
        lists = {source: self._list(source) for source in SOURCES}
        self.world.rebuild(now, lists)
        self.world.touched_g.clear()
        self.world.touched_o.clear()
        self.idx = {source: {} for source in SOURCES}
        self.sched, self.sched_set = [], set()
        for source, views in lists.items():
            for view in views:
                self._note_version(source, view)
                self._schedule_record(source, view)
        self._restore_schedule()
        self._schedule_events(events)
        self.idx_dirty = set(SOURCES)
        self.sched_dirty = True
        self.needs_full = set(REPLICA_IDS)
        self.pend = {rid: set() for rid in REPLICA_IDS}

    def _restore_schedule(self):
        """Entries of an earlier life of this controller only add reads, so a wrong or foreign value is harmless."""
        stored = self.client.query("checkpoint.get", key=CKPT + "sched")
        value = stored.get("value") if stored.get("exists") else None
        if isinstance(value, list):
            for item in value[:2000]:
                if (
                    isinstance(item, list) and len(item) == 3 and isinstance(item[0], int)
                    and not isinstance(item[0], bool) and item[1] in SOURCES and isinstance(item[2], str)
                ):
                    self._schedule(item[0], item[1], item[2])

    def _schedule_events(self, events):
        for event in events:
            if event["effective_at"] > self.now and event["source"] in SOURCES:
                self._schedule(event["effective_at"], event["source"], event["record_id"])

    def _incremental(self, now, triggers):
        """Reacts to what the triggers say changed. Events, due boundaries, and the poll of the sources whose
        versions can become effective later are only *hints*: when one of them says something may have changed,
        the records are brought up to date from the sources as of `now` before anything is derived. Acting on a
        partial view is unsafe: commits of the same few ticks reach the controller in different invocations, and
        a delivered commit that grants access can be cancelled by one not delivered yet (or the other way round),
        so the net decision never flipped, no propagation window opens, and the written rows would be a violation."""
        events = [e for t in triggers if t["kind"] == "events" for e in t["events"]]
        hint = False
        for event in events:
            source = event["source"]
            if source in self.idx and event["record_version"] > self.idx[source].get(event["record_id"], 0):
                self.idx[source][event["record_id"]] = event["record_version"]
                self.idx_dirty.add(source)
                hint = True
        self._schedule_events(events)
        due, timed = self._pop_due()
        hint = hint or bool(due) or timed
        lists: dict = {}
        if any(t["kind"] == "tick" for t in triggers):
            for source in LATE_SOURCES:
                lists[source] = self._list(source)
                hint = hint or bool(self._diff(source, lists[source]))
        if not hint:
            return
        changes: list = []
        for source in SOURCES:
            if source not in lists:
                lists[source] = self._list(source)
            changes += self._diff(source, lists[source])
        for source, rid, record in changes:
            self._note_version(source, record)
            self._schedule_record(source, record)
        if changes or timed:
            self.world.apply(now, changes)
            self._collect_pending([c[0] for c in changes], [c[1] for c in changes])

    def _diff(self, source, views):
        listed = {view["record_id"]: view for view in views}
        known = self.world.src[source]
        out = [(source, rid, view) for rid, view in sorted(listed.items()) if known.get(rid) != view]
        out += [(source, rid, None) for rid in sorted(known) if rid not in listed]
        return out

    def _collect_pending(self, sources, rids):
        for key in self.world.touched_g:
            for region in REGIONS:
                self.pend[f"{ACTION_APP[key[1]]}/{region}"].add(("g", *key))
        for key in self.world.touched_o:
            for region in REGIONS:
                self.pend[f"{ACTION_APP[key[2]]}/{region}"].add(("o", *key))
        for source, rid in zip(sources, rids):
            if source == "accounts":
                for replica_id in REPLICA_IDS:
                    self.pend[replica_id].add(("a", rid))
        self.world.touched_g.clear()
        self.world.touched_o.clear()

    # ---- writing replicas ----------------------------------------------------------------------------------

    def _read_replica(self, replica):
        rows = {
            table: self.client.query("replica.read", app=replica.app, region=replica.region, table=table)["rows"]
            for table in ("accounts", "grants", "obo")
        }
        replica.load(rows["accounts"], rows["grants"], rows["obo"])

    def _sync(self, replica_id, available):
        replica = self.replicas[replica_id]
        if not available:
            self.needs_full.add(replica_id)
            self.pend[replica_id] = set()
            return
        try:
            if replica_id in self.needs_full or not replica.known:
                self._read_replica(replica)
                keys = None
            else:
                keys = self.pend[replica_id]
            self.pend[replica_id] = set()
            self.needs_full.discard(replica_id)
            commands = plan(
                replica, self.world.desired_accounts(), self.world.G_app[replica.app],
                self.world.O_app[replica.app], keys, self.now,
            )
            for op, args in commands:
                self.client.command(op, **args)
                replica.apply(op, args)
        except Unavailable:
            self.needs_full.add(replica_id)
        except Rejected as error:
            self.needs_full.add(replica_id)
            self.client.log("error", f"{replica_id}: {error}")

    # ---- persistence ---------------------------------------------------------------------------------------

    def _persist(self, invocation):
        put = self.client.command
        for source in sorted(self.idx_dirty):
            put("checkpoint.put", key=f"{CKPT}idx/{source}", value=self.idx[source])
        self.idx_dirty = set()
        if self.sched_dirty:
            put("checkpoint.put", key=CKPT + "sched", value=[list(e) for e in sorted(self.sched)])
            self.sched_dirty = False
        stale = sorted(self.needs_full)
        if stale != self.stale_written:
            put("checkpoint.put", key=CKPT + "stale", value=stale)
            self.stale_written = stale
        put("checkpoint.put", key=CKPT + "last", value={"invocation": invocation, "now": self.now})

    # ---- one invocation ------------------------------------------------------------------------------------

    def invoke(self, invocation, now, triggers):
        self.now = now
        try:
            status = self.client.query("replica.status")["replicas"]
            available = {r["replica"]: r["available"] for r in status}
            events = [e for t in triggers if t["kind"] == "events" for e in t["events"]]
            if self.broken or any(t["kind"] == "start" for t in triggers):
                self.broken = True
                self._start(now, events)
                self.broken = False
            else:
                self._incremental(now, triggers)
            for trigger in triggers:
                if trigger["kind"] == "replica_available":
                    self.needs_full.add(trigger["replica"])
            for replica_id in REPLICA_IDS:
                self._sync(replica_id, available.get(replica_id, False))
            self._persist(invocation)
        except (Unavailable, Rejected) as error:
            self.broken = True
            self.client.log("error", f"invocation {invocation}: {error}")
        except Exception as error:  # a defect must not stop the controller; the next invocation starts over
            self.broken = True
            self.client.log("error", f"invocation {invocation}: {type(error).__name__}: {error}")
        self.client.done(invocation)
