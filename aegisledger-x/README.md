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
| `authoring/starter/` | The task's starter solver files (engine A's code with six bugs, the 17 obligations as `sorry`) |
| `authoring/solver_repo/` | The solver-facing sources: docs, public fixtures and tests, tools, the task instruction |
| `authoring/packaging/` | `repository.py`: lays out the solver repository (`/app/aegis` in the task) |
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
| `make test-formal` | Runs the formal verifier's tests (`verifier/formal`): policy scanners, audit tool, grader |
| `make test-fast` | All five test targets without the tests marked `slow` (about 1 minute) |
| `make test` | `test-spec`, `test-python`, `test-oracle`, `test-behavioral`, `test-formal` |
| `make clean-scratch` | Removes what test runs create under `$AEGIS_BUILD` (fixtures, test builds, grade work directories, pytest's temporary directories, the grader's default trusted reference) and prints what is left. Every test already removes its own scratch when its pytest scope ends; this is for a run that was interrupted, or one made with `AEGIS_KEEP_SCRATCH=1` (exactly `1`: keep every test's fixtures and builds for inspection). Never touches the toolchain or the venv (they live in the main checkout's `toolchain.nosync/`) |
| `make grade SUB=<dir> [OUT=<dir>]` | Grades a submission in local-authoring mode (see Grading below); results in `OUT`, by default `$AEGIS_BUILD/grades/<basename of SUB>` |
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

## Engine B

Engine B (`reference_solutions/snapshot_oriented`, with the `reference_solutions/common` overlay) is the independent alternative engine. Its code is in `Aegis/Impl/Snapshot/` (`Mem.lean`: durable layout, memory and the state views; `Ops.lean`: the operations; `Recover.lean`: recovery; `Engine.lean`), and `Aegis/Impl.lean` defines `Aegis.Impl.engine` from it. File 0 holds the manifest (`[horizon h]`, only replaced), file 1 images of states, file 2 the deltas above the horizon, file 3 the ledger of receipts and pins; memory mirrors files 1 to 3 and caches the current state. A commit appends its delta (the commit point) then its receipt; a snapshot appends an image then its pin (the commit point); compaction appends the image at its target when none is stored, replaces the manifest (the commit point), then the images and the deltas; recovery always issues three replaces (images, deltas, ledger with regenerated receipts). Build the graded tree with `. scripts/env.sh && AEGIS_WFAIL=1 sh scripts/build_solution.sh reference_solutions/snapshot_oriented reference_solutions/common`. The proofs are in `Aegis/Proofs/`: `Obligations.lean` holds the 17 theorems; `SnapshotB/Derive.lean` derives all 17 for any engine with a `Coupling` (`SnapshotB/Coupling.lean`: a live and a down relation of disk, memory and abstract state, with fields for recovery, its crash cuts, restart, each operation, each operation's crash cuts, faithfulness and the commit write bound); `SnapshotB/Instance.lean` builds engine B's coupling from the relations of `SnapshotB/Rel.lean` and the engine facts of `SnapshotB/EngineFacts.lean`, proved in task B3 from the lemmas of `SnapshotB/Lemmas.lean`, `SnapshotB/OpsLemmas.lean` and `SnapshotB/CompactLemmas.lean` (no `sorry`; `AEGIS_WFAIL=1` builds clean). The `#guard` sanity checks (hand-resolved histories with crashes at every commit point, `Faithful` at quiescent ends, the commit write bound; `CouplingChecks.lean` tests the engine facts on generated histories and against three protocol mutants) live in the authoring-only overlay `reference_solutions/snapshot_oriented_checks`; build them by adding that directory as a third argument, and never grade with it. `verifier/behavioral/tests/test_suite_on_engine_b.py` (slow) runs the whole behavioral suite on engine B; the positive controls of `independent_oracle/tests/test_scenario_runner.py` run on both engines (the engine B variants are slow).

## Grading

`verifier/formal/grade.py` grades one submission (a directory with the solver's `Aegis/` tree)
end to end:

```sh
. scripts/env.sh
python -m verifier.formal.grade --submission <dir> --out-dir <dir> [--fingerprint PATH] [--budget-seconds N]
       [--trusted-build DIR] [--trust-mode isolated|local-authoring] [--run-as USER]
# or: make grade SUB=<dir> [OUT=<dir>]
```

Trust modes: `local-authoring` (the default) is for author-controlled submissions only; every step
runs as your own user and `reward.json` says `"untrusted_local": true`. Model submissions are
graded only in `isolated` mode, inside the verifier container: it requires `--run-as USER` (the
build, the audit and the behavioral suite run through `runuser -u USER --` with exactly their own
environment, and `pkill -KILL -u USER` runs after each) and `--fingerprint`, refuses
`--skip-policy`, and uses the installed audit binary. `--run-as` needs Linux and root; on macOS it
is refused with an error (its real test belongs to the container QA).

The build runs with a clean environment: only `PATH`, `HOME` and `TMPDIR` (directories of the
grade), `ELAN_HOME`, `LANG`, and Lake's artifact cache switched off (`LAKE_ARTIFACT_CACHE=false`,
`LAKE_CACHE_DIR` an empty directory of the grade, `LAKE_NO_CACHE=true`), so every grade compiles
the solver modules itself. Timeouts: build 1200 s, audit 900 s; either gives `resource_timeout`
and reward 0. The behavioral suite's wall-clock budget is `--budget-seconds`, by default 2400 s
(engine B's suite takes 630 to 697 s on the authoring host; the budget leaves room for slower
hosts); the grader forwards it to `run_suite` (whose own default is also 2400 s) and stops the
runner at the budget plus 600 s; cases not run in the budget are `resource:` failures. A
fingerprint whose `spec_hash` or `toolchain` differs from `specification/` is refused.

Engine A as a submission is the merged tree of `reference_solutions/journal_oriented` and
`reference_solutions/common` (`authoring/testsupport/submissions.py`, `merged`). Steps, in order:
assemble the trusted `specification/` with the submission's `Aegis/Impl*` and `Aegis/Proofs*` files
into a fresh `$AEGIS_BUILD/grade-<id>/project` (everything else in the submission is ignored and
listed in `assembly.json`); check the hash of the copy's trusted files against the fingerprint's
`spec_hash`; the two policy layers on the solver files, both before any build (the textual scan
`verifier/formal/policy_scan.py`, and the authoritative Lean-parser check `aegis-audit policy`, which
parses every solver file with Lean's own parser against the trusted reference build and rejects any
parse error, any command, declaration, modifier, attribute, option, identifier or tactic outside
the rules; its parser scope follows `open`, `namespace`, `section` and `end` the way Lean's frontend
does, so `open List` or `namespace List` activates `List`'s scoped syntax for what follows, and it
rejects only an `open` whose effect on the parser depends on namespaces it cannot see, for example
`open List` inside a namespace that also has a `List` of its own (write `open _root_.List`) or `open
Aegis.Spec List` (open `List` on its own line); both are recorded in
`policy.json`, and a violation of either stops the grade, nothing is built);
`lake build` with a clean environment; the audit (`aegis-audit audit`); the behavioral suite, only
when the audit gates `modules_ok`, `trusted_equal`, `replay_ok`, `engine_ok`, `main_ok` and
`dependency_ok` all hold. Without `--fingerprint` the grader builds and fingerprints
`specification/` itself under `$AEGIS_BUILD/trusted-ref/` (rebuilt when the specification, the
toolchain or the audit tool changes).

Outputs in `--out-dir`: `reward.json`, `reward.txt`, `grade-log.json` (every step's command, exit
code, duration and the first 4000 characters of its output), `build.log`, `audit.json`,
`behavioral.json`, `policy.json`, `assembly.json`. `reward.json` fields:

| Field | Meaning |
|---|---|
| `reward` | 1 iff `policy_ok`, `build_ok`, `audit_ok`, every behavioral case passed, and no resource timeout or infrastructure error; else 0 |
| `policy_ok` | both policy layers passed (null with the test-only `--skip-policy`, or when the Lean-parser check produced no result) |
| `build_ok` | the build succeeded (null when it did not run) |
| `audit_ok` | the audit's `ok`: all six gates and all 17 obligations (null when it did not run) |
| `obligations_proven` | obligations the audit counted (present, the exact statement, axioms within `propext`, `Classical.choice`, `Quot.sound`, and a successful kernel replay) |
| `refinement_proven` | the same for o03-o06 |
| `o01` .. `o17` | per obligation: counted |
| `behavioral_passed`, `behavioral_total`, `behavioral_infrastructure_failures` | from the behavioral results (null when the suite did not run) |
| `defect_claimed`, `defect_witness_valid` | `Aegis.Proofs.defect_witness` exists; the audit found it valid (null without an audit) |
| `seconds` | wall time of the grade |
| `untrusted_local` | true for a local-authoring grade (author-controlled submissions only), false in isolated mode |
| `resource_timeout` | a build or audit timeout, a replay `deep_recursion`, or a behavioral `resource:`/`timeout:` failure (a solver failure, separable in calibration) |
| `infrastructure_error` | a verifier-side fault (the audit tool crashed, the trusted-file hash differs, the behavioral runner failed): not a solver failure |

Exit status: 0 when `reward.json` was written, 2 when the grader refused to run (nothing is
written), 1 when the grader itself failed.

## Acceptance breadth

Engines A and B both get reward 1 from the grader. Each was graded as `merged(<engine>, common)`
in local-authoring mode with the default budget. `qa/acceptance_breadth/README.md` records both
engines' `reward.json` fields, the step and suite timings, and how the two engines differ: durable
files, commit protocol and write weight, recovery writes, memory, proof organization, and the one
shared proof file. Two slow tests repeat the grades. Engine A's is
`verifier/formal/tests/test_grade.py::test_engine_a_gets_reward_1`, and engine B's is
`verifier/formal/tests/test_grade_engine_b.py`, which also checks the assembled file list, every
obligation's axioms and replay, and every suite family.

## Starter and solver repository

The task gives the solver a repository (`/app/aegis`) that holds the trusted project, the starter's
solver files and the solver-facing sources. `python -m authoring.packaging.repository --out
<dir under $AEGIS_BUILD>` writes it (`write_repository` in `authoring/packaging/repository.py`
lists exactly what goes where).

- **Starter** (`authoring/starter/`): engine A's executable code with exactly six bugs, the ones
  `qa/incorrect_controls/STARTER_BUGS.md` lists (each also a single-bug variant of engine A,
  `qa/incorrect_controls/starter_*`, in the mutant format), and `Aegis/Proofs.lean` with the 17
  obligations stated with `sorry`. It builds, answers crash-free single-process histories without
  compaction like the abstract model, and fails the behavioral suite. Graded, it gets reward 0
  with no obligation counted (`verifier/formal/tests/test_grade_starter.py`).
- **Docs** (`authoring/solver_repo/docs/`): `OBLIGATIONS.md`, `RULES.md` (what the grader takes and
  restores, the policy layers' full lists), `GRADING.md`, `TOOLS.md`, `DEFECTS.md`; the repository
  also gets a copy of `docs/CONTRACT.md`. `tests/test_solver_repository.py` checks the lists and
  limits against the grader's code.
- **Public fixtures and tests** (`authoring/solver_repo/public_fixtures/`, `public_tests/`):
  hand-written scenarios with every outcome the contract allows. `tests/test_public_fixtures.py`
  checks the outcomes against the independent oracle (`authoring/testsupport/golden.py`; after
  editing a fixture's processes, `python -m authoring.testsupport.golden <file>` refreshes its
  outcomes) and, slow, against engines A and B and the starter (which fails exactly
  `golden.STARTER_FAILS`).
- **Tools** (`authoring/solver_repo/tools/`): `obligation_report` runs the grader's own code
  (`verifier/formal/grade.py` and what it imports, copied to `tools/_lib/` with a pristine
  `specification/`) minus the behavioral suite; `replay` runs a scenario file with crashes and
  shows answers and disks; `inspect` shows a data directory. `tests/test_solver_tools.py` (slow)
  runs them, and the public tests, from a generated repository without the authoring environment.
- **Instruction** (`authoring/solver_repo/instruction.md`): the task's `instruction.md`.
