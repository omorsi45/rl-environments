# Northstar Analytics: repair the reporting pipeline

You are given `northstar/`, a local Python package that runs a daily reporting pipeline for Northstar
Analytics: it loads source data, computes analytical reports for several recipients, publishes them under
a privacy policy, keeps durable publication state, and runs retention and recovery. It is valid and it
runs, but it does not yet satisfy the written contracts. Your job is to change the code in `northstar/` so
that the platform satisfies every contract in `specification/`.

## What you have

- `northstar/`: the package you modify. Edit only files inside it.
- `specification/`: the contracts. They are the whole definition of correct behavior:
  `business-metrics.md`, `publication-contract.md`, `information-flow-contract.md`,
  `data-lifecycle.md`, `processing-contract.md`, `data-catalog.md` and `policy/publication-policy.yaml`.
- `state/fixture/`: one small public example fixture (the source data and events) in the format described
  in `data-catalog.md`. It is an example only. Your work is judged on other worlds you cannot see, and on
  the platform's behavior over complete publication histories, not on this fixture.

## How to run it

```
export NORTHSTAR_HOME="$PWD/state"
export PYTHONPATH="$PWD"
python -m northstar fixtures reset
python -m northstar events replay --to 21
python -m northstar observe finance
```

The commands are listed in `specification/processing-contract.md` section 6. Faults can be injected with
`NORTHSTAR_FAULT` (section 5 of the same document). The analytical store is DuckDB, so you can query
`$NORTHSTAR_HOME/analytics.duckdb` directly while you investigate. `python -m northstar pipeline validate`
runs the public data-quality checks only; passing it says nothing about whether the contracts are met.

## What counts as done

The platform must satisfy all of the contracts together: correct analytical results, recipient-specific
publication, minimization for each recipient's purpose, confidentiality at every documented boundary,
behavior that does not depend on protected facts beyond what the contracts permit, correct cumulative
publication histories, durable handling of corrections, retention and supported interruptions, and
unaffected legitimate reporting.

Do not remove or weaken legitimate functionality to achieve confidentiality, and do not special-case the
example fixture. Keep the public interface (the commands and the files and tables the contracts document).
You do not need to change anything outside `northstar/`.
