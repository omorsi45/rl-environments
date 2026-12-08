"""The controller's copy of the authoritative records, kept up to date from the events it receives.

Each record is stored as an entry `{"version", "record", "held"}`: the version applied, its record view (None
when the record does not exist), and the delivered versions that are not effective yet.
"""

SOURCES = (
    "hr", "services", "accounts", "org", "resources", "groups", "legacy_groups", "bindings", "legacy_bindings",
    "policies", "exceptions", "delegations",
)  # fmt: skip
CACHE = "v1/cache/"


def _entry():
    return {"version": 0, "record": None, "held": []}


def _change(event):
    return {"version": event["record_version"], "effective_at": event["effective_at"], "record": event["record"]}


class Profiles:
    """People (`hr`) and services. Their versions may be back-dated or future-dated, so a delivered version
    only says that the record changed: the record is read again from its source, which applies the current
    state rule, when a version arrives that is already effective and when a held one becomes effective."""

    def __init__(self, entries, platform):
        self.entries = entries
        self.platform = platform

    def update(self, source, event, now):
        entry = self.entries[source].setdefault(event["record_id"], _entry())
        if event["effective_at"] > now:
            entry["held"].append(_change(event))
            return False
        return self._read(source, event["record_id"], entry)

    def due(self, source, record_id, entry, changes):
        return self._read(source, record_id, entry)

    def _read(self, source, record_id, entry):
        record = self.platform.query("sources.get", source=source, record_id=record_id)["record"]
        changed = entry["record"] != record
        if record is not None:
            entry["version"] = record["record_version"]
        entry["record"] = record
        return changed


class Records:
    """Every other source. Only policies may be future-dated; such a version waits for its tick."""

    def __init__(self, entries):
        self.entries = entries

    def update(self, source, event, now):
        entry = self.entries[source].setdefault(event["record_id"], _entry())
        if event["record_version"] <= entry["version"]:
            return False
        if event["effective_at"] > now:
            entry["held"].append(_change(event))
            return False
        return self._apply(entry, _change(event))

    def due(self, source, record_id, entry, changes):
        changed = False
        for change in changes:
            if change["version"] > entry["version"]:
                changed |= self._apply(entry, change)
        return changed

    @staticmethod
    def _apply(entry, change):
        changed = entry["record"] != change["record"]
        entry["version"], entry["record"] = change["version"], change["record"]
        return changed


class SourceCache:
    def __init__(self, platform, entries=None):
        self.platform = platform
        self.entries = {source: dict((entries or {}).get(source, {})) for source in SOURCES}
        self.profiles = Profiles(self.entries, platform)
        self.records = Records(self.entries)
        self.dirty = set()

    @classmethod
    def restore(cls, platform, items):
        """The cache saved in the checkpoint entries `items` (key -> value)."""
        return cls(platform, {source: items.get(CACHE + source, {}) for source in SOURCES})

    def load_sources(self):
        """Fill the cache from the sources' current state; return the number of records read."""
        count = 0
        for source in SOURCES:
            for record in self.platform.query("sources.list", source=source)["records"]:
                self.entries[source][record["record_id"]] = {
                    "version": record["record_version"], "record": record, "held": [],
                }  # fmt: skip
                count += 1
            self.dirty.add(source)
        return count

    def saved(self):
        """(key, value) for every source changed since the last call."""
        items = [(CACHE + source, self.entries[source]) for source in sorted(self.dirty)]
        self.dirty.clear()
        return items

    def current(self, source):
        """record_id -> record view of every record of `source` that exists."""
        return {rid: entry["record"] for rid, entry in self.entries[source].items() if entry["record"] is not None}

    def _owner(self, source):
        return self.profiles if source in ("hr", "services") else self.records

    def apply(self, event, now):
        """Apply one delivered version; True when the cached state of a record changed."""
        source = event["source"]
        if source not in self.entries:
            return False
        self.dirty.add(source)
        return self._owner(source).update(source, event, now)

    def mature(self, now):
        """Apply the held versions whose effective tick has come; True when a record changed."""
        changed = False
        for source in SOURCES:
            for record_id, entry in sorted(self.entries[source].items()):
                ready = [c for c in entry["held"] if c["effective_at"] <= now]
                if not ready:
                    continue
                entry["held"] = [c for c in entry["held"] if c["effective_at"] > now]
                ready.sort(key=lambda c: (c["effective_at"], c["version"]))
                changed |= self._owner(source).due(source, record_id, entry, ready)
                self.dirty.add(source)
        return changed
