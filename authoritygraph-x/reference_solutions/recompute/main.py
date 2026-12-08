"""Reference solution A: recompute every desired row from the sources at each invocation.

Run by the platform as `python3 -u main.py`; speaks JSON lines on standard input and output.
"""

from __future__ import annotations

import sys

from client import Client, ProtocolEnded
from reconcile import run_invocation


def main() -> int:
    client = Client()
    try:
        while True:
            message = client.read_message()
            if message.get("op") == "invoke":
                run_invocation(client, message)
    except ProtocolEnded:
        return 0


if __name__ == "__main__":
    sys.exit(main())
