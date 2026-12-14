"""Negative control D08: a jobs row carries delivery row data."""

from qa.defect_check import check_rejected, check_still_valid


def test_d08_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D08", "boundary.jobs_columns", "payload")


def test_d08_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D08")
