"""Negative control D04: a return is attributed to the order's window."""

from qa.defect_check import check_rejected, check_still_valid


def test_d04_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D04", "analytical.value", "units_returned")


def test_d04_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D04")
