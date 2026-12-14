"""Negative control D22: every report is empty."""

from qa.defect_check import check_rejected, check_still_valid


def test_d22_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D22", "completeness.missing_delivery", "is not in the outbox")


def test_d22_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D22")
