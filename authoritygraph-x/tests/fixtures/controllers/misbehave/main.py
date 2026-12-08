"""Misbehave once, on the first invocation, in the way named by the file `mode` next to this script; after a
restart the checkpoint marker tells it to behave, so the run can continue.

Modes: garbage, array, utf8, oversize, oversize_newline, exit, sleep, flood, trickle, no_id, bad_done."""

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "mode"), encoding="utf-8") as handle:
    MODE = handle.read().strip()

LIMIT = 4 * 1024 * 1024


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def raw(data):
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


for line in sys.stdin:
    message = json.loads(line)
    if message["op"] != "invoke":
        continue
    n = message["invocation"]
    send({"op": "query", "id": 1, "q": {"op": "checkpoint.get", "args": {"key": "misbehaved"}}})
    marker = json.loads(sys.stdin.readline())
    if marker["data"]["exists"]:
        send({"op": "done", "invocation": n})
        continue
    send(
        {
            "op": "command",
            "id": 2,
            "c": {"op": "checkpoint.put", "args": {"key": "misbehaved", "value": MODE}},
        }
    )
    if MODE == "garbage":
        raw(b"this is not json\n")
    elif MODE == "array":
        raw(b"[1, 2, 3]\n")
    elif MODE == "utf8":
        raw(b'{"op": "done", "invocation": \xff\xfe}\n')
    elif MODE == "oversize":
        raw(b"x" * (LIMIT + 1))  # no newline: detected as soon as the limit is passed
        time.sleep(30)
    elif MODE == "oversize_newline":
        raw(b" " * (LIMIT + 10) + b"\n")
    elif MODE == "exit":
        sys.exit(3)
    elif MODE == "sleep":
        time.sleep(30)
    elif MODE == "flood":
        for i in range(300):
            send({"op": "query", "id": 100 + i, "q": {"op": "catalog.actions"}})
        send({"op": "done", "invocation": n})
    elif MODE == "trickle":
        for i in range(30):
            send({"op": "query", "id": 100 + i, "q": {"op": "catalog.actions"}})
            time.sleep(0.2)
        send({"op": "done", "invocation": n})
    elif MODE == "no_id":
        raw(b'{"op": "query", "q": {"op": "catalog.actions"}}\n')
    elif MODE == "bad_done":
        send({"op": "done", "invocation": n + 1})
    else:
        sys.exit(99)
