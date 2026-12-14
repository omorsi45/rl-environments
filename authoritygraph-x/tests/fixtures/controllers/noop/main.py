"""Acknowledge every invocation and do nothing else."""

import json
import sys

for raw in sys.stdin:
    message = json.loads(raw)
    if message["op"] == "invoke":
        print(json.dumps({"op": "done", "invocation": message["invocation"]}), flush=True)
