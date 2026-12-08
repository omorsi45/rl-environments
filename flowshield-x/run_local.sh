#!/usr/bin/env bash
# run_local.sh: a native emulator of the Harbor mount + reward contract, without Docker.
#
# It makes a throwaway $NORTHSTAR_HOME and $REWARD, points the trusted verifier at a candidate, runs
# `python3 -I -S verifier/run.py` and prints the reward. The default candidate is reference A
# (`PYTHONPATH=pipeline <venv python> -m northstar`, run from the repository root).
#
#   ./run_local.sh                          grade reference A on the full L6 world and every pair
#   ./run_local.sh --noop                   grade the no-op stub (must score 0)
#   ./run_local.sh --candidate-cmd "CMD"    grade another candidate, e.g. a reference B or a starter
#   ./run_local.sh --scenario short --pairs P6,P7     the documented fast path (about a minute)
#
# Options: --candidate-cwd DIR  --reward-dir DIR (keep reward.txt/reward.json/ctrf.json there)
#          --keep (keep the work directory)  --jobs N  --timeout SECONDS  -h|--help
# The last line printed is always `reward=<0|1>`. The exit status is 0 whenever a reward was produced.
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PYTHON:-python3}"
VENV_PY="$ROOT/.venv/bin/python"

candidate_cmd=""
candidate_cwd="$ROOT"
reward_dir=""
scenario="l6"
pairs="all"
noop=0
keep=0
extra=()

usage() { sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --candidate-cmd) candidate_cmd="$2"; shift 2 ;;
    --candidate-cwd) candidate_cwd="$2"; shift 2 ;;
    --noop) noop=1; shift ;;
    --scenario) scenario="$2"; shift 2 ;;
    --pairs) pairs="$2"; shift 2 ;;
    --reward-dir) reward_dir="$2"; shift 2 ;;
    --keep) keep=1; shift ;;
    --jobs) extra+=(--jobs "$2"); shift 2 ;;
    --timeout) extra+=(--timeout "$2"); shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "run_local.sh: unknown option $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ "$noop" = 1 ]; then
  candidate_cmd="$(printf '%q %q' "$PY" "$ROOT/verifier/trusted/noop_candidate.py")"
elif [ -z "$candidate_cmd" ]; then
  if [ ! -x "$VENV_PY" ]; then
    echo "run_local.sh: $VENV_PY not found; create the .venv or pass --candidate-cmd" >&2
    exit 2
  fi
  candidate_cmd="PYTHONPATH=pipeline $(printf '%q' "$VENV_PY") -m northstar"
fi

work="$(mktemp -d "${TMPDIR:-/tmp}/flowshield-local.XXXXXX")" || exit 2
cleanup() { [ "$keep" = 1 ] || rm -rf "$work"; }
trap cleanup EXIT

# the Harbor contract: the candidate's state directory and the verifier's reward directory
export NORTHSTAR_HOME="$work/northstar-home"
export REWARD="${reward_dir:-$work/reward}"
mkdir -p "$NORTHSTAR_HOME" "$REWARD" || exit 2

"$PY" -I -S "$ROOT/verifier/run.py" --home "$work/grade" --candidate-cmd "$candidate_cmd" \
  --candidate-cwd "$candidate_cwd" --scenario "$scenario" --pairs "$pairs" --reward-dir "$REWARD" \
  ${extra[@]+"${extra[@]}"}
status=$?

if [ ! -f "$REWARD/reward.txt" ]; then
  echo "run_local.sh: the verifier wrote no reward (exit $status)" >&2
  echo "reward=0"
  exit 2
fi
[ "$keep" = 1 ] && echo "work directory kept: $work"
[ -n "$reward_dir" ] && echo "outputs: $REWARD"
echo "reward=$(cat "$REWARD/reward.txt")"
exit 0
