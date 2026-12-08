"""Negative control D25: a complementary tie is broken by a hidden metric."""

from qa.defect_check import check_rejected, check_still_valid


def test_d25_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D25", "confidentiality.suppressed_row", "supplier_demand")


def test_d25_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D25")
