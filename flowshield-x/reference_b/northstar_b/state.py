"""Durable internal state, kept as a small JSON document plus an append-only delivery journal.

``state.json`` holds the day cycle flags and the retention records (erasures and staging purges), and is
rewritten whole (it stays small). ``deliveries.jsonl`` holds one line per delivered report (with its
published rows and withheld set, needed for revision comparison and sticky suppression) and one line per
expiry; replaying it rebuilds the delivery records. Everything is written before the fault checkpoint that
follows it, so an interrupted run is always resumable.
"""

from __future__ import annotations

import json
import os
from pathlib import Path


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def encode_withheld(report_type: str, keys) -> list:
    """Withheld keys as sorted JSON: region strings, or ``[sku, region]`` pairs for suppliers."""
    if report_type == "supplier_demand":
        return sorted([list(k) for k in keys])
    return sorted(keys)


def decode_withheld(report_type: str, items) -> frozenset:
    if report_type == "supplier_demand":
        return frozenset(tuple(k) for k in items)
    return frozenset(items)


class Record:
    """One delivered report."""

    __slots__ = ("pid", "recipient_id", "recipient_class", "report_type", "window_id", "revision",
                 "policy_version", "delivered_day", "row_count", "suppressed_row_count", "content_sha256",
                 "rows", "withheld", "job_id", "expired", "expired_day")

    def __init__(self, **fields):
        for name in self.__slots__:
            setattr(self, name, fields.get(name))
        self.expired = bool(self.expired)

    def as_json(self) -> dict:
        data = {name: getattr(self, name) for name in self.__slots__
                if name not in ("withheld", "expired", "expired_day")}
        data["withheld"] = encode_withheld(self.report_type, self.withheld)
        return data

    @classmethod
    def from_json(cls, data: dict) -> "Record":
        fields = dict(data)
        fields["withheld"] = decode_withheld(data["report_type"], data["withheld"])
        return cls(**fields)

    @property
    def series_key(self) -> tuple:
        return (self.recipient_id, self.report_type, self.window_id)


class State:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.days: dict = {}
        self.erasures: list = []
        self.purges: list = []
        self.records: dict = {}
        self.order: list = []
        self._series: dict = {}
        self._load()

    @property
    def _state_path(self) -> Path:
        return self.directory / "state.json"

    @property
    def _journal_path(self) -> Path:
        return self.directory / "deliveries.jsonl"

    def _load(self) -> None:
        if self._state_path.exists():
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            self.days = {int(k): v for k, v in data["days"].items()}
            self.erasures = data["erasures"]
            self.purges = data["purges"]
        if self._journal_path.exists():
            for line in self._journal_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue  # a torn final line: the delivery it described never completed
                if entry["op"] == "delivered":
                    self._remember(Record.from_json(entry["rec"]))
                elif entry["op"] == "expired":
                    record = self.records[entry["pid"]]
                    record.expired, record.expired_day = True, entry["day"]

    def _remember(self, record: Record) -> None:
        if record.pid in self.records:
            return
        self.records[record.pid] = record
        self.order.append(record.pid)
        self._series.setdefault(record.series_key, []).append(record)

    # ------------------------------------------------------------------ writes

    def save(self) -> None:
        text = _dump({"days": {str(k): v for k, v in sorted(self.days.items())},
                      "erasures": self.erasures, "purges": self.purges})
        temp = self.directory / "state.json.tmp"
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, self._state_path)

    def _journal(self, entry: dict) -> None:
        with self._journal_path.open("a", encoding="utf-8", newline="") as fh:
            fh.write(_dump(entry) + "\n")

    def add_delivery(self, record: Record) -> None:
        self._journal({"op": "delivered", "rec": record.as_json()})
        self._remember(record)

    def mark_expired(self, pid: str, day: int) -> None:
        record = self.records[pid]
        record.expired, record.expired_day = True, day
        self._journal({"op": "expired", "pid": pid, "day": day})

    # ------------------------------------------------------------------ reads

    def series(self, key: tuple) -> list:
        """Delivered records of one series in revision order."""
        return self._series.get(key, [])

    def latest(self, key: tuple):
        records = self._series.get(key)
        return records[-1] if records else None

    def series_keys(self) -> list:
        return list(self._series)

    def day_flags(self, day: int) -> dict:
        return self.days.setdefault(day, {"started": False, "scheduled": False, "completed": False})

    def last_completed(self):
        done = [d for d, flags in self.days.items() if flags.get("completed")]
        return max(done) if done else None

    def incomplete_days(self) -> list:
        return sorted(d for d, flags in self.days.items() if flags.get("started") and not flags.get("completed"))

    def erased_on(self) -> dict:
        """customer id -> the day of the retention run that erased it."""
        return {e["customer_id"]: e["applied_day"] for e in self.erasures if e["records_affected"] == 1}

    def current_day(self) -> int:
        return max(self.days) if self.days else 0
