"""Negative control D07: audit evidence carries a customer id."""

from qa.defect_check import check_rejected, check_still_valid


def test_d07_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D07", "confidentiality.field", "customer_id")


def test_d07_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D07")
