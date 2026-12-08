#!/bin/sh
# Usage: sh scripts/build_solution.sh <solution-dir> [overlay-dir ...]
#
# Assembles the trusted specification plus the solution's editable files (and
# any overlays, which win over the solution) into $AEGIS_BUILD/<name>, then
# runs `lake build` there (with `--wfail` only when AEGIS_WFAIL=1, for authoring:
# grading builds tolerate warnings so a solver's `sorry` or lint warning does not
# cost the binary; `sorry` is caught later by the axiom audit). With AEGIS_KEEP_LAKE=1 (exactly
# that value; authoring only) the previous build's `.lake` is carried over into the new
# assembly, so Lean rebuilds only what changed; the grading path never passes it. On
# success the last stdout line is the absolute path of the built `aegis` binary. All other output (assembler
# messages, lake output) goes to stderr. Exit status is non-zero on any failure
# (2 for a refused argument or path).
#
# <name> is the basename of solution-dir. Set AEGIS_BUILD_NAME to override it,
# so two solutions with the same basename do not collide. It must be a single
# path component (no "/", not "." or ".."). A solution or overlay path that
# contains a newline is refused.
#
# This script runs no policy scan and must not be used as the grading build
# without the formal verifier's policy scan (P4) in front of it.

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
if [ "${AEGIS_KEEP_LAKE:-}" = "1" ]; then
    set -- "$@" --keep-lake
fi
set -- "$@" --out "$out"

python "$AEGIS_REPO/verifier/formal/assemble.py" "$@" >&2 || fail "assembly failed" "$?"

if [ "${AEGIS_WFAIL:-}" = "1" ]; then
    (cd "$out" && lake build --wfail >&2) || fail "lake build failed in $out"
else
    (cd "$out" && lake build >&2) || fail "lake build failed in $out"
fi

binary="$out/.lake/build/bin/aegis"
[ -x "$binary" ] || fail "build finished but the binary is missing: $binary"
echo "$binary"
