# Calibration runner

`run_calibration.py` measures how often an agent repairs the FlowShield X-MFE. It was built and validated
here with two non-model attempt runners. No model has been run: **the Pass@k difficulty verdict is pending
model calibration that you run** (credentials and spend are yours to authorize). The runner never invents a
result, a cost or a token count.

All commands run from the repository root with the project venv:

```
.venv/bin/python calibration/run_calibration.py --help
```

## What one attempt is

1. A fresh solver workspace is built in a temporary directory:

   ```
   ws/
     TASK.md             the public instruction (calibration/TASK.md)
     northstar/          the buggy starter package the agent repairs (starter/northstar)
     specification/      the seven public contracts
     state/fixture/      one small public example fixture (seed 7001, 42 days)
   ```

   `assert_isolated` then proves the workspace holds nothing hidden: the top-level entries are exactly the
   four above; no directory or file anywhere has a hidden name (`independent_oracle`, `verifier`,
   `authoring`, `qa`, `pipeline`, `reference_b`, `solution`, `reference.patch`, `pair.json`, `schedule.json`,
   `pairs`, `worldA`, `l6`, ...); no text file mentions a hidden artifact; and the example fixture is
   neither the hidden short scenario, nor the L6 world, nor any paired world, and shares none of their large
   data files. A violation raises and the attempt does not start.
2. An attempt runner edits `ws/northstar/`.
3. The repaired workspace is scored by the real trusted verifier (`python -I -S verifier/run.py`) on the
   hidden L6 world (70 days, the fault matrix) and all seven paired worlds. Reward is strict binary.
4. The attempt directory `attempt-<i>/` keeps `result.json`, the verifier's `reward.json`, `reward.txt`,
   `ctrf.json` and `workspace.diff` (the agent's change against the starter, for trajectory review).
   `summary.json` aggregates the run.

Per attempt `result.json` records: reward, per-group pass/fail, the research metrics (analytical accuracy,
legitimate workflow success, confidentiality violation rate, relational violation rate, historical
compliance, lifecycle correctness, collateral damage, each with its numerator and denominator), failure
classes and the primary one, attempt wall time, scoring time, and cost/tokens only when the attempt runner
reported them.

Failure classes come from the verifier's failed groups: `analytical`, `functionality` (completeness),
`confidentiality` (purpose or intermediate-boundary), `relational`, `history`, `lifecycle`, `recovery`,
`collateral` (noninterference). `refusal` and `infra` come only from the attempt status or an invalid grade.
Refusals and infrastructure errors are reported and are NOT counted in Pass@k, so they are not mistaken for
the intended reasoning failures; `pass_at_1_all_attempts` shows the number if you do count them.

## Validate the harness (no model)

```
# applies solution/reference.patch to the fresh workspace: must score 1
.venv/bin/python calibration/run_calibration.py --attempt-runner oracle_solution --attempts 2 --out out/oracle

# leaves the starter unchanged: must score 0
.venv/bin/python calibration/run_calibration.py --attempt-runner noop --attempts 2 --out out/noop
```

Add `--scenario short --pairs P6,P7` for the documented fast path (about a minute per attempt) while
developing. The real grade is the default `--scenario l6 --pairs all`. Both validation runners always report
the difficulty verdict as `not_applicable`: they say nothing about model difficulty.

Tests: `qa/run_tests.sh calibration/tests -q` (wrapper because a `pkill -f pytest` process runs on this
host; it keeps that word out of every command line).

## Run real frontier-model attempts (yours to do)

Protocol (directive sections 9 and 10):

- fresh independent session per attempt, no memory between attempts;
- give the agent the workspace, `TASK.md` and tools to read files, edit `northstar/`, run the CLI and query
  the DuckDB store with SQL; do not give it anything outside the workspace;
- adequate execution resources and context management (scoring one candidate on the full L6 world and all pairs took
  2.5 to 4 minutes wall clock on an 8-core Mac when the machine was otherwise idle, and several times that
  under load);
- at least 5 attempts per primary configuration if budget permits, and at least 2 model families when
  possible;
- screen first, then review every successful and unsuccessful trajectory before concluding anything.

Targets: Pass@5 below 40% preferred, 50% the upper acceptable bound. Under independent attempts
Pass@5 = 1 - (1 - p)^5, so those correspond to an underlying Pass@1 p below about 9.71% and 12.94%. The
runner reports Pass@1 with a 95% Wilson interval, Pass@5 by the independent-attempts formula (and by the
unbiased combinatorial estimator once n >= 5), and a verdict that stays `insufficient_attempts` below five
scored attempts.

Two ways to use it.

**A. Build a workspace, drive any agent yourself, score afterwards.**

```
.venv/bin/python calibration/run_calibration.py --build-workspace /tmp/attempt-1
# ... run your agent (Claude Code, Codex, a harness of your own) in /tmp/attempt-1 ...
.venv/bin/python calibration/run_calibration.py --score-workspace /tmp/attempt-1 /tmp/attempt-2 \
    /tmp/attempt-3 /tmp/attempt-4 /tmp/attempt-5 --out out/model-run-1
```

External scoring records no cost or agent time (the runner did not observe them), and the difficulty verdict
is `not_applicable` for the `external` runner: compute your own Pass@k from `summary.json` and record cost
yourself.

**B. The `model` attempt runner (a stub you complete).** It refuses to start, writes nothing and exits with
code 3 unless all of these hold:

```
export FLOWSHIELD_MODEL_AUTHORIZED=yes        # you authorize the spend
export FLOWSHIELD_MODEL_API_KEY=...           # the provider credential your driver uses
.venv/bin/python calibration/run_calibration.py --attempt-runner model --attempts 5 \
    --model-driver my_driver:run_agent --model-name <model id> --max-cost-usd 50 --out out/model-<name>
```

`--model-driver module:function` is code you write. It is called as

```python
def run_agent(*, workspace, task_file, attempt, model, time_limit_seconds, max_cost_usd) -> dict:
    """Drive one fresh agent session that edits workspace/northstar. Return what really happened."""
    return {"status": "completed",            # or "refused" or "infra_error"
            "model": "...", "model_family": "...",
            "cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0,
            "transcript": "path/to/transcript", "notes": ""}
```

The runner records exactly the keys returned (a missing key stays null). A driver exception becomes an
`infra_error` attempt. `--max-cost-usd` stops new attempts once the reported spend reaches the limit; it
cannot enforce spend inside a session, so enforce your own cap in the driver too. There is no default
driver, so there is no way to run a model by accident.

## Negative controls and QA

`calibration/run_qa_controls.py` runs every defect in `qa/negative_controls` through the same verifier and
writes the F2P/P2P table used by `calibration/QA_REPORT.md`:

```
.venv/bin/python calibration/run_qa_controls.py --out calibration/qa_controls --workers 2
```
