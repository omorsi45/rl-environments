"""A deterministic controller that reacts to what it is told: for every delivered event it writes a
replica row, a meta row, and a checkpoint entry, pipelining its commands, and it acknowledges `applied_seq`."""

import json
import sys

_next_id = [0]


def send(kind, payload):
    _next_id[0] += 1
    key = "q" if kind == "query" else "c"
    sys.stdout.write(json.dumps({"op": kind, "id": _next_id[0], key: payload}) + "\n")


def command(op, **args):
    send("command", {"op": op, "args": args})


for raw in sys.stdin:
    message = json.loads(raw)
    if message["op"] != "invoke":
        continue
    now = message["now"]
    top = 0
    for trigger in message["triggers"]:
        if trigger["kind"] == "events":
            for event in trigger["events"]:
                top = max(top, event["seq"])
                command(
                    "checkpoint.put", key=f"event/{event['seq']}/{event['attempt']}", value=event["record_id"]
                )
                if event["source"] == "accounts" and event["record"] is not None:
                    command(
                        "replica.put_account",
                        app="finance",
                        region="eu",
                        account_id=event["record_id"],
                        subject_id=event["record"]["subject_id"],
                        enabled=True,
                    )
                    command(
                        "replica.put_grant",
                        app="finance",
                        region="eu",
                        subject_id=event["record"]["subject_id"],
                        action="finance.review",
                        resource_id="FINANCE-S-01",
                        valid_from=now,
                        valid_until=None,
                    )
        elif trigger["kind"] == "tick":
            command("replica.put_meta", app="documents", region="us", key="tick", value=str(now))
        elif trigger["kind"] == "replica_available":
            command("log", level="info", message="back " + trigger["replica"])
    if top:
        command("replica.put_meta", app="finance", region="eu", key="applied_seq", value=str(top))
    send("query", {"op": "sources.list", "args": {"source": "hr"}})
    sys.stdout.write(json.dumps({"op": "done", "invocation": message["invocation"]}) + "\n")
    sys.stdout.flush()
