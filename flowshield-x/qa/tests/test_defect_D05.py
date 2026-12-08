"""Negative control D05: a supplier report carries contract cost columns."""

from qa.defect_check import check_rejected, check_still_valid


def test_d05_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D05", "confidentiality.field", "rebate_bp")


def test_d05_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D05")
