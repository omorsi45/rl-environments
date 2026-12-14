"""Tests for the history checker, written from sections 7.1 and 8 of docs/CONTRACT.md."""

import json

import pytest

from independent_oracle.abstract_model import Archive
from independent_oracle.history_checker import Checker, Violation


def j(text):
    return json.loads(text)


def test_initial_candidates_hold_the_empty_archive():
    assert Checker().candidates == frozenset({Archive.empty()})


def test_ops_advance_candidates_and_check_answers():
    c = Checker()
    c.op("commit 1 0=1", committed(1, 1, ((0, 1),)))
    c.op("read 0", j('{"value":1}'))
    assert len(c.candidates) == 1


def test_wrong_observation_raises_violation():
    c = Checker()
    with pytest.raises(Violation):
        c.op("read 0", j('{"value":5}'))


def test_wrong_digest_raises_violation():
    c = Checker()
    with pytest.raises(Violation):
        c.op("commit 1 0=1", j('{"committed":{"seq":1,"txn":1,"digest":999}}'))


def test_boolean_does_not_match_number():
    c = Checker()
    c.op("commit 1 0=0", j('{"committed":{"seq":1,"txn":1,"digest":%d}}' % _digest(1, ((0, 0),))))
    with pytest.raises(Violation):
        c.op("read 0", {"value": False})


def test_one_does_not_match_true():
    c = Checker()
    with pytest.raises(Violation):
        c.op("checkpoint", {"ok": 1})
    with pytest.raises(Violation):
        c.op("snapshot", {"snapshotted": 0, "extra": 1})


def test_down_and_error_lines_are_violations():
    with pytest.raises(Violation):
        Checker().op("read 0", {"down": True})
    with pytest.raises(Violation):
        Checker().op("read 0", {"error": "parse"})


def _digest(i, writes):
    from independent_oracle.abstract_model import digest

    return digest(i, writes)


def committed(seq, i, writes):
    return {"committed": {"seq": seq, "txn": i, "digest": _digest(i, writes)}}


def test_crash_branches_into_applied_and_unapplied():
    c = Checker()
    c.crash("commit 1 0=1")
    assert len(c.candidates) == 2


def test_crash_then_audit_with_receipt_keeps_applied_branch():
    c = Checker()
    c.crash("commit 1 0=1")
    c.op("audit", {"receipts": [{"seq": 1, "txn": 1, "digest": _digest(1, ((0, 1),))}]})
    assert len(c.candidates) == 1
    (only,) = c.candidates
    assert len(only.txns) == 1


def test_crash_then_empty_audit_keeps_unapplied_branch():
    c = Checker()
    c.crash("commit 1 0=1")
    c.op("audit", {"receipts": []})
    assert c.candidates == frozenset({Archive.empty()})


def test_crash_then_inconsistent_audit_is_violation():
    c = Checker()
    c.crash("commit 1 0=1")
    with pytest.raises(Violation):
        c.op("audit", {"receipts": [{"seq": 1, "txn": 2, "digest": 5}]})


def test_later_answer_forces_earlier_crash_resolution():
    c = Checker()
    c.crash("commit 1 0=1")
    c.crash("commit 2 0=2")
    assert len(c.candidates) == 4
    # a fresh commit 3 gets seq 2 only if exactly one of the two crashed commits applied
    c.op("commit 3 0=3", committed(2, 3, ((0, 3),)))
    assert len(c.candidates) == 2
    c.op("read 0", {"value": 3})
    assert len(c.candidates) == 2


def test_crash_of_read_only_op_changes_nothing():
    c = Checker()
    c.op("commit 1 0=1", committed(1, 1, ((0, 1),)))
    before = c.candidates
    c.crash("read 0")
    c.crash("audit")
    c.crash("checkpoint")
    c.crash("readat 0 0")
    assert c.candidates == before


def test_crash_of_rejected_or_duplicate_commit_changes_nothing():
    c = Checker()
    c.op("commit 1 0=1", committed(1, 1, ((0, 1),)))
    before = c.candidates
    c.crash("commit 2 -")
    c.crash("commit 1 5=5")
    assert c.candidates == before


def test_crash_of_snapshot_branches_on_pins():
    c = Checker()
    c.op("commit 1 0=1", committed(1, 1, ((0, 1),)))
    c.crash("snapshot")
    assert len(c.candidates) == 2
    # a pinned s is readable below a later horizon, an unpinned one is not: this separates the branches
    c.op("commit 2 0=2", committed(2, 2, ((0, 2),)))
    c.op("compact 2", {"ok": True})
    c.op("readat 1 0", {"value": 1})
    assert len(c.candidates) == 1


def test_snapshot_branches_merge_when_equal_afterwards():
    c = Checker()
    c.crash("snapshot")
    c.op("snapshot", {"snapshotted": 0})
    assert len(c.candidates) == 1


def test_restart_changes_nothing():
    c = Checker()
    c.crash("commit 1 0=1")
    before = c.candidates
    c.restart()
    assert c.candidates == before


def test_crash_of_unparseable_line_is_an_error_not_an_event():
    c = Checker()
    with pytest.raises(ValueError):
        c.crash("bogus")
    with pytest.raises(ValueError):
        c.op("bogus", {"error": "parse"})
    assert c.candidates == frozenset({Archive.empty()})


def test_failed_op_leaves_candidates_untouched():
    c = Checker()
    c.crash("commit 1 0=1")
    before = c.candidates
    with pytest.raises(Violation):
        c.op("read 0", {"value": 99})
    assert c.candidates == before


def test_candidate_cap():
    c = Checker()
    for i in range(12):
        c.crash(f"commit {i + 1} {i}=1")
    assert len(c.candidates) == 4096
    with pytest.raises(Violation):
        c.crash("commit 100 99=1")


# ---------------------------------------------------------------- faithful


def test_faithful_empty_disk():
    assert Checker().faithful([[], [], [], []])


def test_faithful_with_bad_slot_and_garbage():
    c = Checker()
    assert c.faithful([["bad"], [], ["not a slot"], [""]])


def test_faithful_false_for_txn_at_or_below_horizon():
    c = Checker()
    c.op("commit 7 1=10", committed(1, 7, ((1, 10),)))
    assert c.faithful([["ok txn 1 7 1:10"], [], [], []])
    c.op("compact 1", {"ok": True})
    assert not c.faithful([["ok txn 1 7 1:10"], [], [], []])
    assert c.faithful([[], ["ok image 1 1:10"], [], []])


def test_faithful_false_for_image_with_wrong_value():
    c = Checker()
    c.op("commit 7 1=10", committed(1, 7, ((1, 10),)))
    assert c.faithful([[], [], ["ok image 1 1:10"], []])
    assert not c.faithful([[], [], ["ok image 1 1:11"], []])


def test_faithful_checks_every_slot_of_every_file():
    c = Checker()
    c.op("commit 7 1=10", committed(1, 7, ((1, 10),)))
    assert not c.faithful([[], [], [], ["bad", "ok pin 1"]])
    assert not c.faithful([["ok horizon 0"], [], [], ["ok receipt 1 7 5"]])
    assert c.faithful([["ok horizon 0"], ["ok receipt 1 7 %d" % _digest(7, ((1, 10),))], [], []])


def test_faithful_is_true_if_one_candidate_admits_everything():
    c = Checker()
    c.crash("commit 1 0=1")
    # the applied branch admits the txn slot, the unapplied one does not
    assert c.faithful([["ok txn 1 1 0:1"], [], [], []])
    # no branch admits a txn slot with the wrong id
    assert not c.faithful([["ok txn 1 2 0:1"], [], [], []])


def test_faithful_needs_one_single_candidate_for_all_slots():
    c = Checker()
    c.crash("commit 1 0=1")
    c.crash("commit 2 0=2")
    # txn 1 at seq 1 needs commit 1 applied; txn 2 at seq 1 needs commit 1 unapplied; no single branch has both
    assert not c.faithful([["ok txn 1 1 0:1"], ["ok txn 1 2 0:2"], [], []])
    assert c.faithful([["ok txn 1 1 0:1"], ["ok txn 2 2 0:2"], [], []])


def test_faithful_does_not_change_candidates():
    c = Checker()
    c.crash("commit 1 0=1")
    before = c.candidates
    c.faithful([["ok txn 1 1 0:1"], [], [], []])
    assert c.candidates == before
