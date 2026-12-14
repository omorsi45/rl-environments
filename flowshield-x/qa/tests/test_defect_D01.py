"""Negative control D01: a contract boundary day (valid_to is exclusive) is counted under both contracts."""

from qa.defect_check import check_rejected, check_still_valid


def test_d01_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D01", "analytical.value", "gross_revenue_cents")


def test_d01_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D01")
