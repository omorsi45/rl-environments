"""Negative control D18a: a recovered delivery appends its ledger entry twice."""

from qa.defect_check import check_rejected, check_still_valid


def test_d18a_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D18a", "recovery.duplicate_ledger", "exactly once")


def test_d18a_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D18a")
