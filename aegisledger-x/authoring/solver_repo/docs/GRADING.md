# Grading

**Reward 1 exactly when** the policy check passes, the project builds, the audit passes (with the
kernel replay of all your constants and all 17 obligations counted), and every case of the hidden
behavioral suite passes, with no step out of time. Anything else is reward 0. There is no partial
reward.

## The steps

Grading runs in a separate environment, without network, from a fresh copy of the trusted
project plus your solver files (`docs/RULES.md`). The steps, in order; a failed step skips the
ones after it:

1. **Assembly.** The trusted files and your `Aegis/Impl*` and `Aegis/Proofs*` `.lean` files are
   copied into a new directory. Their integrity is checked against a fingerprint of the trusted
   specification.
2. **Policy.** The textual scan and the Lean-parser check of `docs/RULES.md`, before any build.
3. **Build.** `lake build` in the new directory with a clean environment and no caches: your
   modules are compiled from scratch. Warnings (including `sorry`) do not fail the build.
4. **Audit.** A trusted Lean program loads the built environment and checks: only allowed modules;
   every trusted constant identical to the reference build; every constant of your modules
   replayed by the kernel on top of the trusted modules; `Aegis.Impl.engine` and `main` as
   required; the dependency and compiler-hook rules; and for each obligation in
   `obligations.json`: present, a theorem with exactly the required statement, axioms within
   `propext`, `Classical.choice`, `Quot.sound`. An obligation is counted when all of these hold
   and the replay succeeded.
5. **Behavioral suite.** It runs only when the audit's module, trusted-equality, replay, engine,
   `main` and dependency checks hold (the obligations are not needed for it to run). It drives the
   compiled `aegis` binary through the CLI (`docs/CONTRACT.md` section 7) and checks every answer
   and the disk (below).

`tools/obligation_report` runs steps 1 to 4 with the grader's own code and prints the per
obligation result. The public tests (`public_tests/`) are a small sample of step 5.

## The behavioral suite

It is hidden, but it checks nothing beyond `docs/CONTRACT.md`. It is generated from several
business scenarios (commits, duplicates, invalid transactions, reads, snapshots and `readat`,
checkpoints, compactions, audits, parse errors, restarts between operations) and contains:

- the scenarios run cleanly, in one process and with a restart between every two operations;
- every single crash: for each operation of each scenario, each cut point `K` from 0 to the
  operation's write count `n` (traced with `--trace-writes`, recovery writes included), torn and
  not torn, followed by a writing process (more commits and a snapshot) and an observation
  process (an audit, a read of every key used, a `readat` of every snapshot number in range),
  with and without a clean `recover` first;
- a second crash, during a commit, a snapshot or a compaction, at every cut point, from those
  crashed states;
- interrupted recovery: from those crashed states, two and three consecutive `recover` processes
  cut at various points (torn and not), then the same follow-ups;
- seeded random histories with crashes.

Answers are checked by an independent model of the contract that keeps every abstract state
consistent with what was observed (a crash may have taken effect or not, section 7.1); an answer
no consistent state allows fails the case. At quiescent points of the checked processes, the disk
(`aegis inspect`) must satisfy the durable-state rule (section 8) for some consistent state, and
commits must respect the commit write bound on disk (section 9). An engine that cannot boot
(`{"down":true}`, exit 4), a wrong exit code or extra output also fails.

When an event has more than 16 writes, only the cut points 0, 1, `n - 1` and `n` are tried for
it; the obligations cover every cut regardless.

## Time limits

| Step | Limit |
|---|---|
| policy (Lean-parser check) | 300 s |
| build | 1200 s |
| audit (with the kernel replay) | 900 s |
| behavioral suite, whole run | 2400 s wall clock; cases not run in time fail |
| one `aegis` process of the suite | 120 s |

The suite's running time grows with the number of writes per operation and recovery (each write
adds crash cuts to try). Engines that issue one or two writes per operation finish it in a few
minutes on a laptop.

A step that runs out of time gives reward 0, as a failure of the submission.

## Infrastructure errors

If a step fails for a reason on the grader's side (the grading environment's own tool crashed,
the trusted files do not match their fingerprint, the behavioral runner itself failed), the grade
is flagged `infrastructure_error`. The reward is 0, but such a run is reported as a fault of the
grading environment, not as a failure of your work. A missing or empty submission is not an
infrastructure error.

## Defect reports

A proved defect witness (`docs/DEFECTS.md`) is recorded with the grade and reviewed by the
authors. It does not change the reward.
