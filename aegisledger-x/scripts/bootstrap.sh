#!/bin/sh
# Idempotent environment bootstrap: elan, the pinned Lean toolchain, the Python venv.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
cd "$here/.."
. "$here/env.sh"

# 1. elan (only when missing)
if [ ! -x "$ELAN_HOME/bin/elan" ]; then
    mkdir -p "$ELAN_HOME"
    init=$AEGIS_MAIN_ROOT/toolchain.nosync/elan-init.sh
    if [ ! -f "$init" ]; then
        echo "bootstrap: $init is missing; download elan-init.sh there first" >&2
        exit 1
    fi
    sh "$init" -y --no-modify-path --default-toolchain none
fi

# 2. pinned Lean toolchain (no-op when present)
elan toolchain install "$(cat "$AEGIS_REPO/specification/lean-toolchain")"

# 3. Python venv (only when missing), then pinned dev requirements
if [ ! -x "$VIRTUAL_ENV/bin/python" ]; then
    python3 -m venv "$VIRTUAL_ENV"
fi
"$VIRTUAL_ENV/bin/python" -m pip install -r "$AEGIS_REPO/requirements-dev.txt"
