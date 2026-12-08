# AGENTS.md

Development rules for AuthorityGraph X-01. Python 3.12 only; `uv` manages the environment.

## Constraints

- Python `3.12` (`requires-python = ">=3.12,<3.13"`); dev dependencies pinned in `pyproject.toml`: `pytest==8.3.4`, `hypothesis==6.122.3`, `ruff==0.8.4`.
- Standard library only in `src/meridian`, `src/independent_oracle`, `src/verifier`, `controller/`, `reference_solutions/`, `solution/`, `packaging/`. `hypothesis` and `pytest` appear only under `tests/` and `qa/tests/`.
- Independence (checked by `qa/tests/test_import_independence.py`):
  - `src/independent_oracle` imports nothing from `meridian`, `verifier`, `authoring`, `controller`, or `reference_solutions`.
  - `src/independent_oracle/history_checker` imports nothing from `policy_model` or `business_model`.
  - `reference_solutions/recompute` and `reference_solutions/incremental` import nothing outside the standard library and their own directory.
  - `controller/` imports nothing outside the standard library and its own directory.
  - `src/meridian` imports nothing from `independent_oracle.policy_model`, `independent_oracle.business_model`, `verifier`, or `authoring`.
- Implementers of `src/independent_oracle`, `reference_solutions/recompute`, and `reference_solutions/incremental` read only `specification/`, the design, and their own brief; they never open `src/meridian`, `controller/`, or the other two of these three directories.
- Determinism: no wall-clock time, no unseeded randomness, no iteration over unordered sets into outputs; every JSON written by trusted code uses `json.dumps(obj, sort_keys=True, separators=(",", ":"))`; seeded RNG is `random.Random(<string seed>)`.
- Constants live in `src/meridian/constants.py` and are copied, not imported, by the oracle: `TICK_PERIOD = 5`, `MAX_DELIVERY_DELAY = 4`, `R_BOUND = 10`, `G_BOUND = 10`, `CONTAINMENT = 10`, `CONVERGENCE = 20`, `R_REC = 8`, `RESTART_DELAY = 3`, `MSG_LIMIT = 50_000`, `INVOCATION_CPU_S = 10`, `SCENARIO_CPU_S = 120`, `SCENARIO_WALL_S = 180`, `WATCHDOG_S = 60`, `MEMORY_BYTES = 1 << 30`, `NPROC = 16`, `T0 = 1440`, `TASK_VERSION = "mfe-1.0"`.
- Catalog: apps `documents`, `finance`, `procurement`, `workflow`; actions `documents.read`, `documents.modify`, `documents.approve`, `finance.create`, `finance.review`, `finance.approve`, `procurement.create_order`, `procurement.approve_supplier`, `workflow.define`, `workflow.run`; regions `eu`, `us`, `apac`; replica id `"<app>/<region>"`; canonical replica order sorted by `(app, region)` string; resource ids start with the upper-case app name and a dash (`DOCUMENTS-LEG-03`); person ids `P-####`, service ids `S-<name>`, account ids `a-<name>`, departments `D-<NAME>`, central groups `G-...`, legacy groups `LG-...`, central bindings `B-...`, legacy bindings `LB-...`, policies `V-<n.n>`, exceptions `EX-###`, delegations `DG-##`, requests `R-######`.
- Workflow runner: account `a-svc-wf-runner`, subject `S-wf-runner` (`WORKFLOW_RUNNER_ACCOUNT`, `WORKFLOW_RUNNER_SUBJECT`).
- Time boundary: a run executes ticks `start_tick .. end_tick - 1`. The incident history has `end_tick = 1440`; its snapshot is the state after tick 1439; "at T0" means the business phase of tick 1439; S0 starts at 1440.
- Launchers: every trusted or solver-facing Python entry point is run as `python3 -I -S <launcher.py>`; each launcher inserts its absolute source directory into `sys.path` itself.
- Generated build output goes to `build/` (git-ignored) except the Harbor task in `harbor/authoritygraph-x-01/`, which is committed.
- Commits use Conventional Commits (`feat(scope): ...`, `test(...)`, `docs: ...`, `fix: ...`). Design notes and plans stay outside the repository.

## Commands

Run from the repository root.

```
uv sync                                   # create .venv with the pinned dev dependencies
uv run pytest tests qa/tests -q           # all tests
uv run pytest <path> -q                   # one test file
uv run ruff check <paths>                 # lint the paths you changed
uv run ruff check .                       # lint everything (final review)
PYTHONPATH=src uv run python -m authoring.build_scenarios build/scenarios   # build every scenario (`src` is on the path only under pytest)
```
