# AegisLedger X-MFE

A Minimum Faithful Environment for AegisLedger X: a compact executable Lean storage
engine (abstract committed state, concrete persistent state, transactions, snapshots,
archival maintenance, recovery, durable outcomes) with a fixed trusted specification.
A solver must produce the implementation and the proofs together. A trusted formal
grader and an independent Python behavioral verifier check the result.

## Layout

| Path | Purpose |
|---|---|
| `specification/` | Trusted Lean project: the fixed formal contract and its toolchain pin |
| `verifier/` | Independent formal audit and Python behavioral verifier |
| `authoring/fixtures/` | Reference, alternative and deliberately broken candidate solutions |
| `tests/` | Tests for the verifier and the environment |
| `scripts/` | Environment scripts (`env.sh`, `bootstrap.sh`, `check_env.sh`) |

## Environment and the `.nosync` rule

The repository lives on a Desktop that syncs to iCloud Drive. Reading large, freshly
written trees in a synced folder can block forever, so every heavy or generated
directory sits in a folder whose name ends in `.nosync`:

- `toolchain.nosync/elan` (`ELAN_HOME`) and `toolchain.nosync/venv` (`VIRTUAL_ENV`) under the main checkout root
- `build.nosync/` (`AEGIS_BUILD`) inside each checkout or worktree
- `.lake/` for the Lean project, inside a `.nosync` worktree

Load the environment from any directory inside the repo or a worktree:

```sh
. scripts/env.sh
```

It exports `AEGIS_MAIN_ROOT` (main checkout), `AEGIS_REPO` (this checkout), `ELAN_HOME`,
`VIRTUAL_ENV`, `AEGIS_BUILD`, and puts `$ELAN_HOME/bin` and `$VIRTUAL_ENV/bin` on `PATH`.
The default elan toolchain is `none`: `lean` and `lake` resolve only inside a directory
with a `lean-toolchain` file, such as `specification/`.

## Make targets

| Target | Does |
|---|---|
| `make bootstrap` | Idempotent: installs elan if missing, installs the pinned Lean toolchain, creates the venv, installs `requirements-dev.txt` |
| `make env-check` | Verifies Lean 4.36.0, lake, pytest and hypothesis, and the `.nosync` paths; prints `ok:` or `fail:` per check |

| `make test-python` | Runs the Python tests (`tests/`) with the environment loaded |
| `make build SOL=<dir>` | Assembles the trusted specification plus the solution's editable files into `$AEGIS_BUILD/<basename of SOL>` and runs `lake build --wfail`; prints the binary path last. Set `AEGIS_BUILD_NAME=<name>` to name the output directory yourself, so two solutions with the same basename do not collide |

Later tasks add more targets.
