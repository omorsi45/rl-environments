"""Entry point of the trusted verifier: ``python3 -I -S verifier/run.py``.

Isolated mode puts neither this directory nor ``PYTHONPATH`` on ``sys.path``, so the repository root is
inserted here before anything else is imported. Stdlib only; the candidate is only ever a subprocess.
"""

import json
import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    from verifier.groups import GROUP_NAMES

    if argv == ["--list-groups"]:
        print(json.dumps(list(GROUP_NAMES)))
        return 0
    print("usage: run.py --list-groups", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
