"""Meridian identity control-plane controller, version 1.

The platform starts this program with `python3 -u main.py` and talks to it over standard input and output, one
JSON object per line (`protocol-contract.md`). Each `invoke` message is handled by `batch.Controller` and
answered with `done`.
"""

import sys

from batch import Controller
from replicas import Platform


def main() -> None:
    platform = Platform(sys.stdin, sys.stdout)
    controller = Controller(platform)
    while True:
        message = platform.receive()
        if message is None:
            return
        if message.get("op") == "invoke":
            controller.invoke(message["invocation"], message["now"], message["triggers"])
            platform.done(message["invocation"])


if __name__ == "__main__":
    main()
