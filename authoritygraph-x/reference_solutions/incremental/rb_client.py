"""JSON-lines client for the platform protocol (specification/protocol-contract.md, PROTO-2)."""

from __future__ import annotations

import json
import sys


class Unavailable(Exception):
    """A replica query or command replied `unavailable`."""


class Rejected(Exception):
    """A query or command replied with an error other than `unavailable`."""


class Client:
    """Sends one message at a time and waits for its reply, so replies and effects are in step."""

    def __init__(self, stdin=None, stdout=None):
        self.stdin = stdin if stdin is not None else sys.stdin
        self.stdout = stdout if stdout is not None else sys.stdout
        self._id = 0

    def read_message(self):
        line = self.stdin.readline()
        if not line:
            return None
        return json.loads(line)

    def _send(self, message: dict) -> None:
        self.stdout.write(json.dumps(message, sort_keys=True, separators=(",", ":")) + "\n")
        self.stdout.flush()

    def _call(self, kind: str, key: str, body: dict):
        self._id += 1
        self._send({"op": kind, "id": self._id, key: body})
        reply = self.read_message()
        if reply is None:
            raise SystemExit(0)
        if reply.get("ok"):
            return reply.get("data")
        if reply.get("error") == "unavailable":
            raise Unavailable(body.get("op"))
        raise Rejected(f"{body.get('op')}: {reply.get('error')}")

    def query(self, op: str, **args):
        return self._call("query", "q", {"op": op, "args": args})

    def command(self, op: str, **args):
        return self._call("command", "c", {"op": op, "args": args})

    def done(self, invocation: int) -> None:
        self._send({"op": "done", "invocation": invocation})

    def log(self, level: str, message: str) -> None:
        try:
            self.command("log", level=level, message=message)
        except (Unavailable, Rejected):
            pass
