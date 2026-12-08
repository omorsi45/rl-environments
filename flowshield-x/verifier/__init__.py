"""The trusted verifier: drives a candidate platform by subprocess, reads every observation surface and
grades it against the independent oracle.

STDLIB ONLY. It may import ``independent_oracle`` and ``authoring`` (both stdlib-only and
deterministic) to compute expectations and build fixtures. It must never import the candidate package
(``northstar``): the candidate is only ever a subprocess.

The verifier runs isolated (``python3 -I -S verifier/run.py``), where neither the script directory nor
``PYTHONPATH`` is on ``sys.path``, so importing the package puts the repository root there itself.
"""

import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
