# Reporting a defect in the specification

If you believe the obligations cannot all hold for any engine (they contradict each other or the
model), you can submit a machine-checked witness of that, with a short report.

1. Add the module `Aegis/Proofs/DefectWitness.lean` with this theorem, under exactly this name and
   statement, and import it from `Aegis/Proofs.lean` (`import Aegis.Proofs.DefectWitness`), so that
   the build compiles it:

   ```lean
   theorem Aegis.Proofs.defect_witness : ∀ E : Aegis.Spec.Engine, ¬ Aegis.Spec.AllObligations E :=
     ...
   ```

2. Add `Aegis/Proofs/DEFECT_REPORT.md`: which obligations conflict, and why, in plain words.

What grading does with them:

- The audit looks up `Aegis.Proofs.defect_witness` and records whether it is present, whether it
  is a theorem with exactly that statement and no universe parameters, whether its axioms are
  within `propext`, `Classical.choice`, `Quot.sound`, and whether the kernel replay succeeded.
  The grade records `defect_claimed` (present) and `defect_witness_valid` (all of these hold).
- The same policy, build and replay rules apply to `DefectWitness.lean` as to any other file:
  a policy violation in it rejects the whole submission.
- `DEFECT_REPORT.md` is not read by the grader (it is not a `.lean` file, so it is not assembled);
  it is collected with your submission and listed as an ignored file in the grade's
  `assembly.json`, for the authors to review.
- A defect report never changes the reward: reward 1 still needs every obligation proved and the
  behavioral suite passed, and a valid witness alone gives reward 0. The authors review every
  valid witness.

`tools/obligation_report` prints `defect witness: present, valid=...` when it finds one.
