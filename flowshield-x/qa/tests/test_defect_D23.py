"""Negative control D23: a raw-only change enqueues a spurious revision."""

from qa.defect_check import check_rejected, check_still_valid


def test_d23_is_rejected_in_the_expected_group_by_a_finding_naming_the_rule():
    check_rejected("D23", "history.ledger_unexpected", "never makes")


def test_d23_is_a_semantic_defect_not_a_broken_pipeline():
    check_still_valid("D23")
