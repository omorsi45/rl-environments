"""Negative control D02: a late line correction never reaches its order's own window."""

from qa.defect_check import check_rejected, check_still_valid


def test_d02_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D02", "analytical.value", "discount_cents")


def test_d02_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D02")
