"""Negative control D14: a later revision un-suppresses a cell a prior revision withheld."""

from qa.defect_check import check_rejected, check_still_valid


def test_d14_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D14", "confidentiality.suppressed_row", "supplier_demand")


def test_d14_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D14")
