"""The observation log: one canonical JSON record per line, with the exact fields of the Shared formats."""

from __future__ import annotations

import json
from pathlib import Path
from typing import IO, Any

_VERSION = ("source", "record_id", "record_version", "committed_at", "effective_at", "deleted", "body")

# kind -> the fields every record of that kind has (besides `k`)
RECORD_FIELDS: dict[str, tuple[str, ...]] = {
    "header": ("scenario_id", "start_tick", "end_tick", "task_version", "constants"),
    "init_version": _VERSION,
    "init_row": ("replica", "table", "row"),
    "init_availability": ("replica", "available"),
    "init_business": ("app", "key", "value"),
    "commit": ("t", "seq", *_VERSION),
    "outage": ("t", "replica", "available"),
    "invoke": ("t", "invocation", "triggers"),
    "deliver": ("t", "invocation", "seq", "attempt"),
    "cmd": ("t", "invocation", "n", "chg", "replica", "op", "args", "ok", "error"),
    "end_invocation": ("t", "invocation", "status", "reason"),
    "ack": ("t", "ack_id", "replica", "applied_seq"),
    "restart": ("t",),
    "request": (
        "t",
        "rid",
        "region",
        "account",
        "action",
        "resource",
        "on_behalf_of",
        "params",
        "origin",
        "outcome",
    ),  # fmt: skip
    "effect": ("t", "rid", "app", "effect"),
    "end": ("t",),
}


def encode(record: dict[str, Any]) -> str:
    """Canonical JSON of a record: sorted keys, compact separators, ASCII escapes (one line, no newline)."""
    return json.dumps(record, sort_keys=True, separators=(",", ":"))


class ObservationLog:
    """Appends records to `observation.jsonl`; `emit` refuses a record whose fields differ from its kind's."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file: IO[str] | None = open(self.path, "w", encoding="ascii", newline="\n")  # noqa: SIM115

    def emit(self, kind: str, **fields: Any) -> None:
        expected = RECORD_FIELDS[kind]
        if set(fields) != set(expected):
            raise ValueError(f"{kind} record has fields {sorted(fields)}, expected {sorted(expected)}")
        if self._file is None:
            raise ValueError("the observation log is closed")
        self._file.write(encode({"k": kind, **fields}))
        self._file.write("\n")

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None
