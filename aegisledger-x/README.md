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
| `make test-spec` | Builds `SpecTests` (the specification's own checks, including non-vacuity) |
| `make test-python` | Runs the Python tests (`tests/`) with the environment loaded, including the slow trusted-only build |
| `make test-oracle` | Runs the independent oracle's tests (`independent_oracle/tests`) |
| `make test-behavioral` | Runs the behavioral verifier's tests, including the full suite on engine A and on the three mutants (slow, about 25 minutes) |
| `make test-fast` | All four test targets without the tests marked `slow` (about 1 minute) |
| `make test` | `test-spec`, `test-python`, `test-oracle`, `test-behavioral` |
| `make build SOL=<dir>` | Assembles the trusted specification plus the solution's editable files into `$AEGIS_BUILD/<basename of SOL>` and runs `lake build` (warnings do not fail it, so a `sorry` still yields a binary; set `AEGIS_WFAIL=1` to add `--wfail`); runs no policy scan, so it is not the grading build by itself; prints the binary path last. Set `AEGIS_BUILD_NAME=<name>` to name the output directory yourself, so two solutions with the same basename do not collide. Set `AEGIS_KEEP_LAKE=1` (exactly `1`; authoring only, never the grading path) to carry the previous build's `.lake` over so Lean rebuilds only what changed. Engine A needs the shared proof lemmas: `sh scripts/build_solution.sh reference_solutions/journal_oriented reference_solutions/common` |

Later tasks add more targets.

## CLI notes

The compiled `aegis` binary takes `run`, `recover` and `inspect` (see `usage` in
`specification/Aegis/Runtime/Cli.lean`). Exit codes: 0 done, 2 usage error, 3 a simulated
crash ended the run, 4 the engine could not boot. A failed boot looks the same on every
path: `run` (on the first operation or on the crash operation) and `recover` print
`{"down":true}` on stdout, exit 4, and leave the data files unchanged.

## Trust boundary and the trusted-only build

Trusted modules (`Aegis/Spec*`, `Aegis/Runtime*`) never import `Aegis.Impl*` or
`Aegis.Proofs*`, and `specification/Main.lean` is exactly `import Aegis` plus the one-line
`main` that runs `Aegis.Impl.engine` through `Aegis.Runtime.mainWith`.
`tests/test_trust_boundary.py` and `tests/test_obligations_json.py` guard both, and
check that `specification/obligations.json` matches `Aegis/Spec/Obligations.lean`.

To build only the trusted modules (P4 uses this to prebuild the reference trusted
environment), copy `specification/` without `.lake/` to a directory that has no
`Aegis/Impl*` or `Aegis/Proofs*`, and run in that copy:

```sh
. scripts/env.sh
rm -rf "$AEGIS_BUILD/trusted-only" && rsync -a --exclude .lake specification/ "$AEGIS_BUILD/trusted-only/"
cd "$AEGIS_BUILD/trusted-only" && lake build --wfail Aegis.Spec Aegis.Runtime
```

Plain module targets work: Lake builds `Aegis.Spec` and `Aegis.Runtime` and their imports
without resolving the default `Aegis` root (which imports the missing `Aegis.Impl` and
`Aegis.Proofs`), so no extra `lean_lib` is needed. The test for this is marked `slow`
(registered in `pytest.ini`) and stays in the default run.

## Engine A's proofs

Engine A (`reference_solutions/journal_oriented`, with the `reference_solutions/common` overlay) carries closed proofs of all 17 obligations in `Aegis/Proofs/Obligations.lean` (`Aegis/Proofs.lean` only imports it), under the names listed in `specification/obligations.json`. The graded tree holds no `#guard`, `#guard_msgs` or other `#`-command beyond `#check` and `#print`, so it passes the policy scan (`python -m verifier.formal.policy_scan <assembled project>`). The `#guard` sanity checks of engine A against the abstract model live in the authoring-only overlay `reference_solutions/journal_oriented_checks` (its `Aegis/Proofs.lean` imports `Aegis.Proofs.Obligations` and `Aegis.Proofs.Sanity`); build them with `AEGIS_WFAIL=1 sh scripts/build_solution.sh reference_solutions/journal_oriented reference_solutions/common reference_solutions/journal_oriented_checks`. Never grade with that overlay. Build and check the graded tree with `. scripts/env.sh && AEGIS_WFAIL=1 sh scripts/build_solution.sh reference_solutions/journal_oriented reference_solutions/common` (add `AEGIS_KEEP_LAKE=1` for incremental authoring builds; warnings are errors, so a `sorry` fails the build). The independent check is `python -m pytest tests/test_reference_a_proofs.py -q --basetemp=$AEGIS_BUILD/pytest-p3` (marked `slow`): it rebuilds engine A into a unique build directory, generates a `Check.lean` that restates every obligation as `example : <Prop> Aegis.Impl.engine := @<theorem>` from the JSON, and asserts that Lean accepts it and that each theorem's axioms are a subset of `propext`, `Classical.choice` and `Quot.sound`. The same file holds negative controls (a theorem paired with the wrong Prop, and a missing theorem), which must make the harness fail.
