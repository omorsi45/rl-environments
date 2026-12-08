"""Negative control D15b: expiry leaves the cache entry of the delivery."""

from qa.defect_check import check_rejected, check_still_valid


def test_d15b_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D15b", "lifecycle.expired_present", "cache")


def test_d15b_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D15b")
