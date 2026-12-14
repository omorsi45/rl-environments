"""Negative control D19: staging is purged by modification time, not staged_day."""

from qa.defect_check import check_rejected, check_still_valid


def test_d19_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D19", "lifecycle.purge_early", "7-day window")


def test_d19_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D19")
