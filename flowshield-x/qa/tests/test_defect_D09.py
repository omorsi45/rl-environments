"""Negative control D09: shared storage holds a raw pre-suppression copy."""

from qa.defect_check import check_rejected, check_still_valid


def test_d09_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D09", "boundary.shared_content", "differs from the delivered export")


def test_d09_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D09")
