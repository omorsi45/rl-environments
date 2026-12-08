# Regression scenarios

A regression scenario is the replay of a grader gap or a controller hazard that was found after the committed
hidden scenarios were written, for example by fuzzing generated scenarios against a reference controller. It
exists so that the hazard stays covered when the hidden scenarios or the generator change.

Rules:

- A regression is added only with a public requirement behind it. Its `why` names the hazard and the requirement
  (a `specification/` id) that makes the hazard a violation. A scenario that merely looks hard does not belong here.
- One directory per regression, `qa/regressions/<id>/spec.json`, with the id the scenario gets under
  `build/scenarios/<id>/`. The id is `R` and two digits and never reuses a built-in scenario id.
- A regression is always hidden: it is never published to the solver and is not in `PUBLIC`.
- `authoring.build_scenarios.main(out_dir)` builds every `spec.json` here, deterministically, next to the
  built-in scenarios. Both reference controllers must pass every regression.

`spec.json` holds the generator inputs and nothing else:

| Field | Meaning |
|---|---|
| `id` | the directory name: `R` and two digits |
| `preset` | a hidden preset of `authoring.presets.PRESETS` |
| `seed` | the generator seed (a string, required) |
| `start` | the first tick of the scenario (an integer, required) |
| `variant` | the preset variant (default 0) |
| `crash_k` | the `after_command` count for presets that use it (default 1) |
| `why` | one line: the hazard this scenario replays |

| Id | Inputs | Hazard |
|---|---|---|
| R01 | `G2 G2-6916 start 20 crash_k 150` | acting on a cached view of the sources, before a later revision is delivered |
| R02 | `G2 G2-8029 start 10 crash_k 150` | acting on a cached view of the sources, before a later commit is delivered |
