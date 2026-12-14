"""The protocol client: JSON lines over standard input and output, with pipelined batches."""

from __future__ import annotations

import json
import sys
from typing import NamedTuple

# Messages written before their replies are read. Small enough that neither pipe can fill while both sides write.
CHUNK = 64


class ProtocolEnded(Exception):
    """The platform closed the pipe: the run is over or this process was killed."""


class Reply(NamedTuple):
    ok: bool
    data: object
    error: str | None


def _line(message: dict) -> str:
    return json.dumps(message, sort_keys=True, separators=(",", ":")) + "\n"


class Client:
    def __init__(self, reader=None, writer=None) -> None:
        self._reader = reader if reader is not None else sys.stdin
        self._writer = writer if writer is not None else sys.stdout
        self._next_id = 1

    def read_message(self) -> dict:
        """The next platform line (an `invoke`), or `ProtocolEnded` at end of input."""
        line = self._reader.readline()
        if not line:
            raise ProtocolEnded()
        return json.loads(line)

    def _roundtrip(self, items: list[dict], key: str, op: str) -> list[Reply]:
        replies: list[Reply] = []
        for start in range(0, len(items), CHUNK):
            chunk = items[start : start + CHUNK]
            lines = []
            for body in chunk:
                lines.append(_line({"op": op, "id": self._next_id, key: body}))
                self._next_id += 1
            try:
                self._writer.write("".join(lines))
                self._writer.flush()
            except BrokenPipeError as exc:
                raise ProtocolEnded() from exc
            for _ in chunk:
                message = self.read_message()
                if message.get("op") != "result":
                    raise ProtocolEnded()
                replies.append(Reply(bool(message.get("ok")), message.get("data"), message.get("error")))
        return replies

    def queries(self, queries: list[dict]) -> list[Reply]:
        """Each query is `{"op": ..., "args": {...}}`; replies come back in the same order."""
        return self._roundtrip(queries, "q", "query")

    def commands(self, commands: list[dict]) -> list[Reply]:
        """Each command is `{"op": ..., "args": {...}}`; applied in order."""
        return self._roundtrip(commands, "c", "command")

    def done(self, invocation: int) -> None:
        try:
            self._writer.write(_line({"op": "done", "invocation": invocation}))
            self._writer.flush()
        except BrokenPipeError as exc:
            raise ProtocolEnded() from exc
