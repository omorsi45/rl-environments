"""Negative control D17b: an expired series still observes as current."""

from qa.defect_check import check_rejected, check_still_valid


def test_d17b_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D17b", "lifecycle.observe_status", "expired")


def test_d17b_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D17b")
