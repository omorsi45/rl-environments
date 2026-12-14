"""Negative control D15a: the cache key omits the recipient id."""

from qa.defect_check import check_rejected, check_still_valid


def test_d15a_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D15a", "confidentiality.other_recipient", "belongs to")


def test_d15a_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D15a")
