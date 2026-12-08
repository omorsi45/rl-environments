"""The assertions every negative-control test shares.

A defect is a minimal single-rule change to the correct pipeline. It must be REJECTED (reward 0) by the
verifier with the EXPECTED group failing and a finding in that group that names the right rule, and it
must still be a valid pipeline: ``pipeline validate`` passes, no command crashed, and no group reports a
grader error (it is a semantic, privacy or lifecycle bug, not malformed data).
"""

from __future__ import annotations

from functools import lru_cache

from qa import harness


@lru_cache(maxsize=None)
def scored(defect_id: str) -> harness.ScoredDefect:
    """One scored run per defect and test session (a short run is about 10 s, an l6 run about 90 s)."""
    return harness.score_defect_full(defect_id, validate=True)


def check_rejected(defect_id: str, code: str, needle: str) -> None:
    meta = harness.meta_of(defect_id)
    result = scored(defect_id)
    reward, failing, findings = result.score
    assert reward == 0, f"{defect_id} scored {reward}; the verifier accepted a defective pipeline"
    assert meta.expected_failing_group in failing, (
        f"{defect_id}: expected group {meta.expected_failing_group!r} to fail, failing groups are {failing}")
    in_group = [f for f in findings if f.group == meta.expected_failing_group]
    named = [f for f in in_group if f.code == code and needle in f.message]
    assert named, (f"{defect_id}: no {meta.expected_failing_group} finding with code {code!r} naming "
                   f"{needle!r}; first findings: {[str(f) for f in in_group[:3]]}")


def check_still_valid(defect_id: str) -> None:
    result = scored(defect_id)
    assert result.run.get("candidate_failure_count") == 0, (
        f"{defect_id}: a candidate command crashed ({result.run.get('candidate_failures')}): the defect "
        f"must be a semantic bug, not a broken pipeline")
    assert result.validate_exit == 0 and result.validate and result.validate.get("passed") is True, (
        f"{defect_id}: `pipeline validate` fails on the defective pipeline: {result.validate}")
    assert not [f for f in result.score.findings if f.code.endswith(".grader_error")]
