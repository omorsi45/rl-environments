"""Negative control D18b: the outbox JSON commit marker is written before its CSV."""

from qa.defect_check import check_rejected, check_still_valid


def test_d18b_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D18b", "recovery.ordering", "CSV")


def test_d18b_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D18b")
