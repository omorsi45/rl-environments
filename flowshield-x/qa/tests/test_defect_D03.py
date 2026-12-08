"""Negative control D03: a late order is attributed to its event day."""

from qa.defect_check import check_rejected, check_still_valid


def test_d03_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D03", "analytical.value", "order_count")


def test_d03_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D03")
