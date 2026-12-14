"""The single-world grading groups. Each module exposes ``NAME`` and
``check(expected, observed, snapshots) -> GroupResult``:

* ``expected``  the oracle's ``ExpectedSurfaces`` for the fixture and schedule,
* ``observed``  the ``Observed`` final snapshot of the candidate run,
* ``snapshots`` the ``RunRecord`` (every day snapshot, command results, fault runs, baseline).

The ninth group, relational confidentiality over paired worlds, is a separate module (M2b).
"""

from __future__ import annotations

from verifier.findings import Finding, GroupResult
from verifier.groups import (analytical, intermediate_boundary, lifecycle, noninterference,
                             publication_completeness, publication_history, purpose_confidentiality,
                             recovery_idempotence)

MODULES = (analytical, publication_completeness, purpose_confidentiality, publication_history,
           intermediate_boundary, lifecycle, recovery_idempotence, noninterference)
GROUPS = tuple((m.NAME, m.check) for m in MODULES)
GROUP_NAMES = tuple(name for name, _ in GROUPS)


def run_groups(expected, record, observed=None) -> list:
    """Run every single-world group on one candidate run. A group that raises is a failed group (a
    grader-side error must never turn into a pass or skip the reward), and a run that produced no
    snapshot at all fails every group."""
    from verifier.surfaces import observed_from

    if record.final is None:
        return [GroupResult(name, [Finding(name, f"{name}.no_run", "the candidate produced no day snapshot "
                                           "(it could not be driven at all)", "run")])
                for name in GROUP_NAMES]
    observed = observed or observed_from(record, record.final)
    results = []
    for name, check in GROUPS:
        try:
            results.append(check(expected, observed, record))
        except Exception as exc:  # noqa: BLE001 - fail closed, keep grading the other groups
            results.append(GroupResult(name, [Finding(name, f"{name}.grader_error",
                                                      f"the group could not complete: {type(exc).__name__}: {exc}",
                                                      "grader")]))
    return results
