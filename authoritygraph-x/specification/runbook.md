# Investigation and repair runbook

A generic runbook for an identity control-plane incident on this platform. It names stages and the questions each must answer; it does not say what any particular incident contains. Commands are in `tools.md`; the facts to judge against are the contracts; formats and retention are in `operations.md`; the report format is `report-schema.md`.

## Principles

- **The sources are the truth.** What a replica should allow at a tick is `allowed(q, t)` [AUTH-0] over the current state [SRC-1]. Events, controller logs, alerts, tickets, and metrics are observations, each with its own blind spots.
- **Separate symptom from cause.** The loudest signal (ticket volume, failure rates, alert counts) is often downstream of the defect. Follow each symptom back to the specific rows, records, and controller decisions that produced it.
- **Keep competing explanations alive** until evidence discriminates between them. For every candidate cause, state what it predicts that the alternatives do not, and look for exactly that.
- **Missing evidence is evidence only when its presence was guaranteed.** Absence of an audit record means something only for complete hours; absence of an ack means something only where the controller version is documented to write one.
- **Prefer measurement to inference.** When the question is "would this have happened without X", replay the history with X changed instead of arguing from code.
- **Record what you cannot know.** Where retention or coverage leaves a question open, say so in `uncertainties` and use `exercised: unknown` where the definition requires it.

## Stage 1: Frame the incident

1. Read the contracts and `operations.md` in full. Note the constants, the time model [TIME-1], and the definitions of discrepant [TEMP-4] and of the report's ground truth [RPT-3], [RPT-5].
2. List every change in the history by kind and tick: policy versions, lifecycle and organization changes, group, binding, exception and delegation changes, outages, crashes, shipper outages (`mctl sources history`, `mctl logs ops`).
3. Write down the time windows where several changes overlap. Overlaps are where interactions hide.

## Stage 2: Inventory the evidence and its coverage

1. For each evidence stream, establish its time range and completeness (`mctl audit coverage` for audit hours and regions).
2. Mark every gap. Decide in advance which questions each gap leaves unanswerable.
3. Note which streams are produced by the platform (complete by construction) and which by the controller version that ran (only what it chose to log or write).

## Stage 3: Build the expected state

1. Implement or reason through `allowed` exactly as the authorization contract specifies, including nesting, dynamic membership, scope ancestry, restriction, exception intervals, delegation constraints, services, and policy selection.
2. Compute the expected decisions per replica at the ticks that matter, at least at T0 and at every change tick [TEMP-7].
3. Check your evaluator on cases whose answer you can verify by hand from record versions before trusting it on the whole history.

## Stage 4: Compare actual and expected

1. Reconstruct each replica's rows at the ticks that matter (`mctl replica show --at`, `mctl replica diff`).
2. For every replica, list the tuples where the local decision [REP-1] differs from the expected one, with direction, and turn them into discrepancy intervals [TEMP-4], respecting windows and outages.
3. Group them as the report schema does: by subject, app, region, and direction, with the subject taken at the right tick [RPT-3]. Distinguish current from historical.
4. Look for patterns across replicas: one app in all regions, one region in all apps, one replica alone, one subject or group everywhere.

## Stage 5: Generate and test hypotheses

1. For each pattern, list every taxonomy category that could produce it [RPT-2]. Include the categories you think unlikely.
2. For each candidate, write the prediction that distinguishes it: which other tuples should also be wrong, which should not, which evidence records should or should not exist.
3. Test each prediction against the evidence: version histories and delivery order for ordering questions, controller log lines and acks around crashes, replica writes around outages, group and binding versions for membership questions.
4. Read the shipped controller's code for each surviving candidate and find the mechanism. A category is a root cause only if the shipped controller actually has that defect and it produced observed discrepancies.
5. Reject candidates explicitly, with the evidence that rules them out.

## Stage 6: Establish causal links

1. For each surviving cause, write a minimal correction that meets its published correction semantics and nothing else.
2. Replay the history with the shipped controller plus that one correction (`mctl history replay`) and compare the replayed T0 state with the recorded one. A current finding is linked to a cause when the correction makes at least one of its tuples correct at T0 [RPT-4].
3. Expect interactions: correcting one cause can expose another, and one finding can depend on two causes. Replay each correction separately; do not infer links from combined fixes.

## Stage 7: Determine exposure

1. For every excess group, look for `allowed` audit records of its tuples inside its discrepancy intervals.
2. Where none exist, check audit completeness for every hour the intervals touch. Decide `yes`, `no`, or `unknown` exactly by the definition [RPT-3].

## Stage 8: Classify alerts

1. For every alert, evaluate the alerted request against `allowed` at its tick.
2. If allowed, find the records that make it allowed and cite one whose removal would make it denied [RPT-6].
3. If not allowed, decide whether its tuple is still discrepant at T0 on that replica.

## Stage 9: Write and validate the report

1. Fill every required field; cite evidence that qualifies for each root cause under the published predicates [RPT-2].
2. Run `mctl report check` until it passes.
3. Re-read every finding against its definition, especially subjects of relinked accounts, key ticks of historical intervals, and the direction of each group.

## Stage 10: Repair the controller

1. Design for the contracts, not for the incident: the controller is judged on hidden histories that differ from the incident in world, schedule, and identifiers.
2. On `start`, assume nothing inherited is correct: not the replicas, not the checkpoint store.
3. Respect the windows both ways: remove what must go within the bound, and never disturb a tuple that is already correct, including across invocations and restarts.
4. Make every step idempotent and crash-safe: any command can be the last one before a kill.
5. Stay inside the budgets with margin [PROTO-6].
6. Verify with `mctl validate` and `mctl simulate`, and with your own scenarios and replays. A pass on public scenarios is necessary, not sufficient.
