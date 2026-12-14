"""Record every invocation's triggers in the checkpoint store, run the queries listed in `queries.json`
(when the file exists) and record their replies, then finish the invocation."""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_next_id = [0]


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def call(kind, payload):
    """Send one query or command and wait for its reply."""
    _next_id[0] += 1
    send({"op": kind, "id": _next_id[0], "q" if kind == "query" else "c": payload})
    for raw in sys.stdin:
        reply = json.loads(raw)
        if reply.get("op") == "result" and reply["id"] == _next_id[0]:
            return reply
    sys.exit(0)


def queries():
    path = os.path.join(HERE, "queries.json")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


for raw in sys.stdin:
    message = json.loads(raw)
    if message["op"] != "invoke":
        continue
    n = message["invocation"]
    call(
        "command",
        {
            "op": "checkpoint.put",
            "args": {
                "key": f"inv/{n:06d}",
                "value": {"now": message["now"], "triggers": message["triggers"]},
            },
        },
    )
    for i, q in enumerate(queries()):
        reply = call("query", q)
        call("command", {"op": "checkpoint.put", "args": {"key": f"q/{n:06d}/{i:03d}", "value": reply}})
    send({"op": "done", "invocation": n})
