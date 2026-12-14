"""Independently validate every paired world before any candidate is graded.

For each of P1..P7 it asks the independent oracle (never a candidate) whether the pair satisfies its
declared equivalence condition: ``check_pair`` (every surface declared ``invariance`` has an equal oracle
``D_s`` in both worlds; every ``positive_control`` has a different one; no surface is undeclared),
``verify_preconditions`` (non-vacuous comparison plus the pair's own suppression/contributor/cross-window
preconditions) and ``fixture_diff`` (the worlds differ in exactly the declared values). Exit status 0 only
if every pair is clean.

    .venv/bin/python calibration/validate_pairs.py
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def validate() -> list:
    from authoring.scenario_builder import pairs as pairs_module

    rows = []
    for pair_id, pair in pairs_module.build_pairs().items():
        run = pair.run()
        equivalence = pairs_module.check_pair(pair, run)
        preconditions = pairs_module.verify_preconditions(pair, run)
        actual_diff = pairs_module.fixture_diff(run.fixture_a, run.fixture_b)
        diff_matches = actual_diff == pair.differs
        kinds = Counter(pair.surfaces.values())
        rows.append({"pair": pair_id, "protected_fact": pair.protected_fact,
                     "surfaces": dict(sorted(kinds.items())), "equivalence_problems": equivalence,
                     "precondition_problems": preconditions, "fixture_diff_matches_declaration": diff_matches,
                     "clean": not equivalence and not preconditions and diff_matches})
    return rows


def main() -> int:
    rows = validate()
    print(json.dumps(rows, indent=2))
    return 0 if all(r["clean"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
