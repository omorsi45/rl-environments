"""``python -m northstar``: the entry point the verifier drives (the editable install may be hidden)."""

import sys

from northstar.cli import main

if __name__ == "__main__":
    sys.exit(main())
