#!/bin/sh
# Usage: sh scripts/build_solution.sh <solution-dir> [overlay-dir ...]
#
# Assembles the trusted specification plus the solution's editable files (and
# any overlays, which win over the solution) into $AEGIS_BUILD/<name>, then
# runs `lake build --wfail` there. On success the last stdout line is the
# absolute path of the built `aegis` binary. All other output (assembler
# messages, lake output) goes to stderr. Exit status is non-zero on any failure
# (2 for a refused argument or path).
#
# <name> is the basename of solution-dir. Set AEGIS_BUILD_NAME to override it,
# so two solutions with the same basename do not collide. It must be a single
# path component (no "/", not "." or ".."). A solution or overlay path that
# contains a newline is refused.

fail() {
    echo "build_solution.sh: $1" >&2
    exit "${2:-1}"
}

[ $# -ge 1 ] || fail "usage: build_solution.sh <solution-dir> [overlay-dir ...]" 2

# Paths are passed on newline-separated lists below, so a newline would split one.
nl='
'
for arg in "$@"; do
    case $arg in
        *"$nl"*) fail "refused: a solution or overlay path contains a newline" 2 ;;
    esac
done

here=$(cd "$(dirname "$0")" && pwd) || fail "cannot locate the scripts directory"

# Resolve every directory argument to an absolute path before changing directory.
sol_arg=$1
shift
[ -d "$sol_arg" ] || fail "solution directory not found: $sol_arg" 2
solution=$(cd "$sol_arg" && pwd -P) || fail "cannot enter solution directory: $sol_arg" 2
name=$(basename "$solution")
if [ -n "${AEGIS_BUILD_NAME:-}" ]; then
    case $AEGIS_BUILD_NAME in
        */* | . | ..) fail "refused: AEGIS_BUILD_NAME must be a single path component: $AEGIS_BUILD_NAME" 2 ;;
    esac
    name=$AEGIS_BUILD_NAME
fi

overlay_args=""
for overlay in "$@"; do
    [ -d "$overlay" ] || fail "overlay directory not found: $overlay" 2
    abs=$(cd "$overlay" && pwd -P) || fail "cannot enter overlay directory: $overlay" 2
    overlay_args="$overlay_args
$abs"
done

cd "$here/.." || fail "cannot enter the repository root"
. "$here/env.sh" || fail "cannot load scripts/env.sh"

out="$AEGIS_BUILD/$name"

# Build the assembler argument list in the positional parameters (POSIX sh has
# no arrays). Overlay paths are newline separated so spaces survive.
set -- --trusted "$AEGIS_REPO/specification" --submission "$solution"
oldifs=$IFS
IFS='
'
for abs in $overlay_args; do
    set -- "$@" --overlay "$abs"
done
IFS=$oldifs
set -- "$@" --out "$out"

python "$AEGIS_REPO/verifier/formal/assemble.py" "$@" >&2 || fail "assembly failed" "$?"

(cd "$out" && lake build --wfail >&2) || fail "lake build failed in $out"

binary="$out/.lake/build/bin/aegis"
[ -x "$binary" ] || fail "build finished but the binary is missing: $binary"
echo "$binary"
