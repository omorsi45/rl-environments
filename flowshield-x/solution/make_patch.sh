#!/usr/bin/env bash
# Regenerate solution/reference.patch: starter/northstar -> pipeline/northstar.
# Paths are a/northstar/<file>; apply with `patch -p1` inside starter/ (the directory that holds northstar/).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
"$ROOT/.venv/bin/python" - <<'PY'
import re
from pathlib import Path

from qa.harness import diff_trees

root = Path(".").resolve()
text = diff_trees(root / "starter" / "northstar", root / "pipeline" / "northstar")
# diff_trees roots paths at the tree it is given; re-root them under northstar/
text = re.sub(r"^(--- a/|\+\+\+ b/)", r"\1northstar/", text, flags=re.M)
Path("solution/reference.patch").write_text(text, encoding="utf-8")
PY
