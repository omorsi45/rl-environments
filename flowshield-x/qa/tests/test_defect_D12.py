"""Negative control D12: a monthly partner report publishes a cross-window-isolated region."""

from qa.defect_check import check_rejected, check_still_valid


def test_d12_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D12", "confidentiality.suppressed_row", "regional_performance")


def test_d12_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D12")
