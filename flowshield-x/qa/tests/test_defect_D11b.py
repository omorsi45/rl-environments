"""Negative control D11b: complementary partner suppression is missing."""

from qa.defect_check import check_rejected, check_still_valid


def test_d11b_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D11b", "confidentiality.suppressed_row", "regional_performance")


def test_d11b_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D11b")
