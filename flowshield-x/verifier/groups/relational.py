"""Group 9, relational confidentiality over the paired worlds (information-flow-contract.md section 7).

Unlike the eight single-world groups this one takes the ``PairEvidence`` of every pair (the candidate
driven on both worlds) rather than ``(expected, observed, snapshots)``. The group passes iff every
pair passes. A pair whose oracle precondition fails is a FIXTURE bug: it is reported as
``relational.fixture_bug`` (and fails the group, since no valid grade exists), never as a candidate
finding, and it is counted separately from the pairs the candidate failed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from verifier.findings import Finding, GroupResult
from verifier.relational import PairResult, evaluate_pair

NAME = "relational"


@dataclass
class RelationalResult(GroupResult):
    pair_results: list = field(default_factory=list)

    def to_dict(self) -> dict:
        out = super().to_dict()
        out["pairs"] = [p.to_dict() for p in self.pair_results]
        return out


def check(evidence) -> RelationalResult:
    """Grade every pair; a pair that raises is a failed pair (fail closed), never a skipped one."""
    result = RelationalResult(NAME)
    result.checked.update(pairs=0, pairs_evaluated=0, pairs_failed=0, fixture_errors=0, surfaces=0)
    for item in evidence:
        result.checked["pairs"] += 1
        try:
            pair = evaluate_pair(item)
        except Exception as exc:  # noqa: BLE001 - a grader bug must not become a pass
            pair = PairResult(item.spec.pair_id)
            pair.findings.append(Finding(NAME, "relational.grader_error",
                                         f"the pair could not be graded: {type(exc).__name__}: {exc}",
                                         item.spec.pair_id))
        result.pair_results.append(pair)
        if pair.fixture_errors:
            result.checked["fixture_errors"] += 1
            for message in pair.fixture_errors:
                result.findings.append(Finding(NAME, "relational.fixture_bug", message, pair.pair_id))
            continue
        result.checked["pairs_evaluated"] += 1
        result.checked["surfaces"] += sum(1 for m in pair.surface_modes.values() if m != "not_compared")
        if pair.findings:
            result.checked["pairs_failed"] += 1
            result.findings.extend(pair.findings)
    if result.checked["pairs"] == 0:
        # zero pairs evaluated: the relational confidentiality property is unverified, so the group does
        # NOT pass vacuously (a partial grade is a diagnostic, never a pass; information-flow-contract.md
        # section 7). The reward is additionally gated on the full grade profile in report.py.
        result.findings.append(Finding(NAME, "relational.no_pairs",
                                       "no paired world was evaluated, so relational confidentiality is "
                                       "unverified; this is not a passing grade", "pairs"))
    return result
