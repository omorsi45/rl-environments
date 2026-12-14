"""Negative control D17a: expiry is re-applied every run instead of once."""

from qa.defect_check import check_rejected, check_still_valid


def test_d17a_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D17a", "lifecycle.ledger", "not due")


def test_d17a_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D17a")
