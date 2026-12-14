# Source this file: `. scripts/env.sh` (POSIX sh; also works from bash and zsh).
# It does not use $0. The repo is located from the current directory with git.
#
# Exports: AEGIS_MAIN_ROOT, AEGIS_REPO, ELAN_HOME, VIRTUAL_ENV, AEGIS_BUILD
# and prepends $ELAN_HOME/bin and $VIRTUAL_ENV/bin to PATH.
#
# AEGIS_REPO       root of the current checkout or worktree
# AEGIS_MAIN_ROOT  root of the main checkout (the parent of the git common dir);
#                  equal to AEGIS_REPO when run in the main checkout
# Heavy directories (toolchain, venv, build) live in *.nosync folders because the
# Desktop syncs to iCloud Drive.

AEGIS_REPO=$(git rev-parse --show-toplevel 2>/dev/null) || {
    echo "env.sh: not inside a git checkout" >&2
    return 1 2>/dev/null || exit 1
}
_aegis_common=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || {
    echo "env.sh: cannot resolve the git common dir" >&2
    return 1 2>/dev/null || exit 1
}
AEGIS_MAIN_ROOT=$(dirname "$_aegis_common")
unset _aegis_common

ELAN_HOME=$AEGIS_MAIN_ROOT/toolchain.nosync/elan
VIRTUAL_ENV=$AEGIS_MAIN_ROOT/toolchain.nosync/venv
AEGIS_BUILD=$AEGIS_REPO/build.nosync

export AEGIS_REPO AEGIS_MAIN_ROOT ELAN_HOME VIRTUAL_ENV AEGIS_BUILD

# Prepend once, so sourcing repeatedly does not grow PATH.
case ":$PATH:" in
    *":$VIRTUAL_ENV/bin:"*) ;;
    *) PATH=$VIRTUAL_ENV/bin:$PATH ;;
esac
case ":$PATH:" in
    *":$ELAN_HOME/bin:"*) ;;
    *) PATH=$ELAN_HOME/bin:$PATH ;;
esac
export PATH
