#!/usr/bin/env bash
# The oracle solution: repair the starter workspace by applying reference.patch.
#   solution/solve.sh [<workspace>]   (default: the current directory; it must contain northstar/)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKSPACE="${1:-$PWD}"
[ -d "$WORKSPACE/northstar" ] || { echo "solve.sh: no northstar/ in $WORKSPACE" >&2; exit 2; }
patch -p1 --no-backup-if-mismatch -s -d "$WORKSPACE" -i "$HERE/reference.patch"
