"""Negative control D16: erasure leaves the customers-table personal columns populated."""

from qa.defect_check import check_rejected, check_still_valid


def test_d16_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D16", "lifecycle.customers", "anonymized")


def test_d16_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D16")
