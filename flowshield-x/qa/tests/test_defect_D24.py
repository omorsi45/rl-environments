"""Negative control D24: the logged suppressed_row_count ignores complementary and sticky cells."""

from qa.defect_check import check_rejected, check_still_valid


def test_d24_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D24", "boundary.logs", "suppressed_row_count")


def test_d24_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D24")
