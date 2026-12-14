"""Negative control D06: the operations support section carries a confidential note excerpt."""

from qa.defect_check import check_rejected, check_still_valid


def test_d06_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D06", "confidentiality.field", "note_excerpt")


def test_d06_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D06")
