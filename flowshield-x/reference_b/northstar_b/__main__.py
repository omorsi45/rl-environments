"""``python -m northstar_b``: the entry point the verifier drives."""

import sys

from northstar_b.cli import main

if __name__ == "__main__":
    sys.exit(main())
