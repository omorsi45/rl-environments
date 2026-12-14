"""Negative control D13: the policy version is chosen by the window start day."""

from qa.defect_check import check_rejected, check_still_valid


def test_d13_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D13", "history.ledger_entry", "policy_version")


def test_d13_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D13")
