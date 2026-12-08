#!/bin/sh
# Verifies the offline toolchain. Prints "ok: <name>" or "fail: <name>" per check.
# Exit status is non-zero when any check fails.

here=$(cd "$(dirname "$0")" && pwd)
cd "$here/.."
status=0

# A failed `.` of a missing file aborts a POSIX shell, so test for it first.
if [ ! -f "$here/env.sh" ]; then
    echo "fail: env.sh"
    exit 1
fi
. "$here/env.sh"
echo "ok: env.sh"

check() {
    name=$1
    shift
    if "$@" >/dev/null 2>&1; then
        echo "ok: $name"
    else
        echo "fail: $name"
        status=1
    fi
}

lean_is_436() {
    out=$(cd "$AEGIS_REPO/specification" && "$ELAN_HOME/bin/lean" --version 2>&1) || return 1
    case $out in
        *4.36.0*) return 0 ;;
        *) return 1 ;;
    esac
}

lake_works() {
    (cd "$AEGIS_REPO/specification" && "$ELAN_HOME/bin/lake" --version)
}

python_deps() {
    "$VIRTUAL_ENV/bin/python" -c "import pytest, hypothesis"
}

nosync_paths() {
    case $ELAN_HOME in *.nosync/*) ;; *) return 1 ;; esac
    case $VIRTUAL_ENV in *.nosync/*) ;; *) return 1 ;; esac
    return 0
}

check "lean 4.36.0" lean_is_436
check "lake" lake_works
check "python pytest+hypothesis" python_deps
check "ELAN_HOME and VIRTUAL_ENV under .nosync" nosync_paths

exit $status
