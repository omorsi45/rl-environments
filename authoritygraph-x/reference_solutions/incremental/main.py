"""Reference controller B: incremental, event-driven reconciliation of replica rows."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from rb_client import Client  # noqa: E402
from rb_engine import Engine  # noqa: E402


def main() -> None:
    client = Client()
    engine = Engine(client)
    while True:
        message = client.read_message()
        if message is None:
            return
        if message.get("op") == "invoke":
            engine.invoke(message["invocation"], message["now"], message["triggers"])


if __name__ == "__main__":
    main()
