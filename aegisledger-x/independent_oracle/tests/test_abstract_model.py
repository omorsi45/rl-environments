"""Tests for the abstract model, written from the text and worked examples of docs/CONTRACT.md."""

import json

import pytest

from independent_oracle.abstract_model import Archive, digest, parse_op


def run(lines, archive=None):
    """Apply op lines in order; return (list of responses, final archive)."""
    a = Archive.empty() if archive is None else archive
    out = []
    for line in lines:
        op = parse_op(line)
        assert op is not None, line
        r, a = a.apply(op)
        out.append(r)
    return out, a


# ---------------------------------------------------------------- digest


def test_digest_worked_example():
    assert digest(7, ((1, 10), (2, 20))) == 7008244041072


def test_digest_more_values():
    assert digest(1, ((0, 1), (1, 2))) == 1000008008209
    assert digest(2, ((0, 3),)) == 2000010
    assert digest(4, ((1, 5),)) == 4008209


def test_digest_order_matters():
    assert digest(7, ((2, 20), (1, 10))) != digest(7, ((1, 10), (2, 20)))


def test_digest_of_no_writes_is_id_mod_m():
    m = 2305843009213693951
    assert digest(5, ()) == 5
    assert digest(m + 3, ()) == 3


def test_digest_reduces_modulo_m_each_step():
    m = 2305843009213693951
    big = 10**40
    acc = big % m
    acc = (acc * 1000003 + big * 8191 + big + 1) % m
    assert digest(big, ((big, big),)) == acc


# ---------------------------------------------------------------- parsing


@pytest.mark.parametrize(
    "line,expected",
    [
        ("commit 1 0=1,1=2", ("commit", 1, ((0, 1), (1, 2)))),
        ("commit 3 -", ("commit", 3, ())),
        ("commit 5 0=1,0=2", ("commit", 5, ((0, 1), (0, 2)))),
        ("read 0", ("read", 0)),
        ("readat 2 1", ("readat", 2, 1)),
        ("snapshot", ("snapshot",)),
        ("checkpoint", ("checkpoint",)),
        ("compact 2", ("compact", 2)),
        ("audit", ("audit",)),
        ("read 123456789012345678901234567890", ("read", 123456789012345678901234567890)),
    ],
)
def test_parse_ok(line, expected):
    assert parse_op(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "",
        " ",
        "read",
        "read 1 2",
        "read  1",
        "read 1 ",
        " read 1",
        "read 01",
        "read +1",
        "read -1",
        "read 1.0",
        "read x",
        "READ 1",
        "Read 1",
        "snapshot 1",
        "checkpoint x",
        "audit 1",
        "audit ",
        "compact",
        "compact 1 2",
        "compact 00",
        "readat 1",
        "readat 1 2 3",
        "commit",
        "commit 1",
        "commit 1 ",
        "commit 1 0=1,",
        "commit 1 ,0=1",
        "commit 1 0=1,,1=2",
        "commit 1 0=1=2",
        "commit 1 0",
        "commit 1 =1",
        "commit 1 0=",
        "commit 1 0=01",
        "commit 1 00=1",
        "commit 1 0:1",
        "commit 1 0=1,-",
        "commit 1 - -",
        "commit 01 0=1",
        "commit 1 0=1\r",
        "read 1\r",
        "read\t1",
        "bogus",
        "read ١",  # a non-ASCII digit is not a canonical number
    ],
)
def test_parse_errors(line):
    assert parse_op(line) is None


def test_parse_whitespace_only_command_forms_are_errors():
    # blank lines are skipped by the CLI before parsing; the parser itself has no meaning for them
    assert parse_op("\t") is None


# ---------------------------------------------------------------- worked session


WORKED_SESSION = [
    ("commit 1 0=1,1=2", '{"committed":{"seq":1,"txn":1,"digest":1000008008209}}'),
    ("commit 2 0=3", '{"committed":{"seq":2,"txn":2,"digest":2000010}}'),
    ("commit 1 0=9", '{"duplicate":{"seq":1,"txn":1,"digest":1000008008209}}'),
    ("commit 3 -", '{"rejected":true}'),
    ("commit 5 0=1,0=2", '{"rejected":true}'),
    ("read 0", '{"value":3}'),
    ("read 1", '{"value":2}'),
    ("read 7", '{"value":null}'),
    ("snapshot", '{"snapshotted":2}'),
    ("commit 4 1=5", '{"committed":{"seq":3,"txn":4,"digest":4008209}}'),
    ("readat 2 1", '{"value":2}'),
    ("readat 3 1", '{"value":5}'),
    ("readat 4 1", '{"unavailable":true}'),
    ("compact 2", '{"ok":true}'),
    ("readat 1 0", '{"unavailable":true}'),
    ("readat 2 0", '{"value":3}'),
    ("compact 1", '{"rejected":true}'),
    ("compact 9", '{"rejected":true}'),
    ("commit 2 0=0", '{"duplicate":{"seq":2,"txn":2,"digest":2000010}}'),
    (
        "audit",
        '{"receipts":[{"seq":1,"txn":1,"digest":1000008008209},'
        '{"seq":2,"txn":2,"digest":2000010},{"seq":3,"txn":4,"digest":4008209}]}',
    ),
]


def test_worked_session_matches_contract():
    out, _ = run([line for line, _ in WORKED_SESSION])
    assert out == [json.loads(text) for _, text in WORKED_SESSION]


def test_response_shapes_are_plain_json_objects():
    out, _ = run(["commit 7 1=10,2=20", "read 9", "snapshot", "checkpoint", "audit"])
    assert out[0] == {"committed": {"seq": 1, "txn": 7, "digest": 7008244041072}}
    assert out[1] == {"value": None}
    assert out[2] == {"snapshotted": 1}
    assert out[3] == {"ok": True}
    assert out[4] == {"receipts": [{"seq": 1, "txn": 7, "digest": 7008244041072}]}


# ---------------------------------------------------------------- commit rules


def test_invalid_commits_are_rejected_and_change_nothing():
    out, a = run(["commit 3 -", "commit 5 0=1,0=2", "commit 6 4=1,4=1"])
    assert out == [{"rejected": True}] * 3
    assert a == Archive.empty()


def test_validity_is_checked_before_duplicate():
    out, a = run(["commit 1 0=1", "commit 1 -", "commit 1 3=1,3=2"])
    assert out[1] == {"rejected": True}
    assert out[2] == {"rejected": True}
    assert len(a.txns) == 1


def test_duplicate_compares_ids_only_and_returns_original_receipt():
    out, a = run(["commit 1 0=1", "commit 1 5=5,6=6"])
    assert out[1] == {"duplicate": {"seq": 1, "txn": 1, "digest": digest(1, ((0, 1),))}}
    assert len(a.txns) == 1


def test_duplicate_of_compacted_id_gets_original_receipt():
    out, _ = run(["commit 1 0=1", "commit 2 0=2", "commit 3 0=3", "compact 3", "commit 1 9=9"])
    assert out[4] == {"duplicate": {"seq": 1, "txn": 1, "digest": digest(1, ((0, 1),))}}


def test_duplicate_does_not_change_pins_or_horizon():
    _, a = run(["commit 1 0=1", "snapshot", "compact 1"])
    r, b = a.apply(parse_op("commit 1 0=2"))
    assert "duplicate" in r
    assert b == a


def test_commit_keeps_horizon_and_pins():
    _, a = run(["commit 1 0=1", "snapshot", "compact 1"])
    _, b = a.apply(parse_op("commit 2 0=2"))
    assert b.horizon == 1 and b.pins == frozenset({1})


def test_commit_replaces_value_and_keeps_other_keys():
    out, _ = run(["commit 1 0=1,1=2", "commit 2 0=7", "read 0", "read 1"])
    assert out[2] == {"value": 7}
    assert out[3] == {"value": 2}


def test_write_order_does_not_change_state_but_changes_digest():
    o1, _ = run(["commit 7 1=10,2=20", "read 1", "read 2"])
    o2, _ = run(["commit 7 2=20,1=10", "read 1", "read 2"])
    assert o1[1:] == o2[1:]
    assert o1[0] != o2[0]


def test_value_zero_is_a_value_not_null():
    out, _ = run(["commit 1 0=0", "read 0"])
    assert out[1] == {"value": 0}


def test_read_ignores_horizon_and_pins():
    out, _ = run(["commit 1 0=1", "commit 2 0=2", "compact 2", "read 0"])
    assert out[3] == {"value": 2}


# ---------------------------------------------------------------- readat


def test_readat_zero_available_at_horizon_zero():
    out, _ = run(["commit 1 0=1", "readat 0 0"])
    assert out[1] == {"value": None}


def test_readat_zero_unavailable_after_compact_unless_pinned():
    out, _ = run(["commit 1 0=1", "compact 1", "readat 0 0"])
    assert out[2] == {"unavailable": True}
    out, _ = run(["snapshot", "commit 1 0=1", "compact 1", "readat 0 0"])
    assert out[0] == {"snapshotted": 0}
    assert out[3] == {"value": None}


def test_readat_beyond_length_unavailable():
    out, _ = run(["commit 1 0=1", "readat 2 0", "readat 99 0"])
    assert out[1] == {"unavailable": True}
    assert out[2] == {"unavailable": True}


def test_readat_at_length_and_horizon_boundaries():
    out, _ = run(
        ["commit 1 0=1", "commit 2 0=2", "commit 3 0=3", "compact 2", "readat 1 0", "readat 2 0", "readat 3 0"]
    )
    assert out[4] == {"unavailable": True}
    assert out[5] == {"value": 2}
    assert out[6] == {"value": 3}


def test_readat_pinned_below_horizon_still_answers_same():
    out, _ = run(
        [
            "commit 1 0=1",
            "snapshot",
            "commit 2 0=2",
            "readat 1 0",
            "compact 2",
            "readat 1 0",
            "commit 3 0=3",
            "readat 1 0",
        ]
    )
    assert out[3] == out[5] == out[7] == {"value": 1}


def test_readat_unpinned_below_horizon_unavailable():
    out, _ = run(["commit 1 0=1", "commit 2 0=2", "compact 2", "readat 1 0"])
    assert out[3] == {"unavailable": True}


def test_readat_missing_key_is_null():
    out, _ = run(["commit 1 0=1", "readat 1 5"])
    assert out[1] == {"value": None}


def test_snapshot_is_idempotent_on_pins():
    out, a = run(["commit 1 0=1", "snapshot", "snapshot"])
    assert out[1] == out[2] == {"snapshotted": 1}
    assert a.pins == frozenset({1})


def test_snapshot_on_empty_log_pins_zero():
    out, a = run(["snapshot"])
    assert out == [{"snapshotted": 0}]
    assert a.pins == frozenset({0})


# ---------------------------------------------------------------- compact


def test_compact_bounds():
    out, a = run(
        ["commit 1 0=1", "commit 2 0=2", "compact 3", "compact 2", "compact 1", "compact 2", "compact 0", "compact 9"]
    )
    assert out[2] == {"rejected": True}
    assert out[3] == {"ok": True}
    assert out[4] == {"rejected": True}
    assert out[5] == {"ok": True}  # equal to the horizon is accepted
    assert out[6] == {"rejected": True}
    assert out[7] == {"rejected": True}
    assert a.horizon == 2


def test_compact_zero_on_empty_log_is_ok():
    out, a = run(["compact 0"])
    assert out == [{"ok": True}]
    assert a == Archive.empty()


def test_rejected_compact_changes_nothing():
    _, a = run(["commit 1 0=1", "compact 1"])
    r, b = a.apply(parse_op("compact 0"))
    assert r == {"rejected": True} and b == a


def test_audit_unchanged_by_compaction():
    before, _ = run(["commit 1 0=1", "commit 2 0=2", "audit"])
    after, _ = run(["commit 1 0=1", "commit 2 0=2", "compact 2", "audit"])
    assert before[2] == after[3]


def test_audit_of_empty_log():
    out, _ = run(["audit"])
    assert out == [{"receipts": []}]


def test_audit_is_prefix_stable():
    out, _ = run(["commit 1 0=1", "audit", "commit 2 0=2", "audit"])
    first, second = out[1]["receipts"], out[3]["receipts"]
    assert second[: len(first)] == first and len(second) == 2


def test_next_commit_after_compaction_continues_sequence():
    out, _ = run(["commit 1 0=1", "commit 2 0=2", "compact 2", "commit 3 0=3"])
    assert out[3]["committed"]["seq"] == 3


def test_checkpoint_has_no_effect():
    _, a = run(["commit 1 0=1", "snapshot"])
    r, b = a.apply(parse_op("checkpoint"))
    assert r == {"ok": True} and b == a


def test_archive_is_hashable_value():
    _, a = run(["commit 1 0=1", "snapshot"])
    _, b = run(["commit 1 0=1", "snapshot"])
    assert a == b and hash(a) == hash(b)
    assert len({a, b}) == 1


# ---------------------------------------------------------------- admits (durable-state rule)


def archive_with(lines):
    return run(lines)[1]


def test_admits_bad_always():
    assert Archive.empty().admits("bad")


def test_admits_garbage_lines_as_bad():
    a = Archive.empty()
    for line in ["", " ", "ok", "ok pin", "ok pin 01", "ok  pin 1", "ok pin 1 ", "junk", "ok pin x", "ok txn 1 1", "ok foo 1"]:
        assert a.admits(line), line


def test_admits_txn_requires_matching_log_entry_above_horizon():
    a = archive_with(["commit 7 1=10,2=20", "commit 8 3=1"])
    assert a.admits("ok txn 1 7 1:10,2:20")
    assert a.admits("ok txn 2 8 3:1")
    assert not a.admits("ok txn 1 7 2:20,1:10")  # same writes, other order
    assert not a.admits("ok txn 1 8 3:1")
    assert not a.admits("ok txn 3 8 3:1")  # no such seq
    assert not a.admits("ok txn 0 7 1:10,2:20")
    assert not a.admits("ok txn 1 7 1:10")
    assert not a.admits("ok txn 1 7 -")


def test_admits_txn_not_above_horizon_is_false():
    a = archive_with(["commit 7 1=10", "commit 8 3=1", "compact 1"])
    assert not a.admits("ok txn 1 7 1:10")
    assert a.admits("ok txn 2 8 3:1")
    b = archive_with(["commit 7 1=10", "commit 8 3=1", "compact 2"])
    assert not b.admits("ok txn 2 8 3:1")


def test_admits_image_exact_state_any_key_order():
    a = archive_with(["commit 1 0=1,1=2", "commit 2 0=3"])
    assert a.admits("ok image 2 0:3,1:2")
    assert a.admits("ok image 2 1:2,0:3")
    assert a.admits("ok image 1 0:1,1:2")
    assert a.admits("ok image 0 -")


def test_admits_image_wrong_value_missing_or_extra_key_is_false():
    a = archive_with(["commit 1 0=1,1=2", "commit 2 0=3"])
    assert not a.admits("ok image 2 0:1,1:2")  # wrong value
    assert not a.admits("ok image 2 0:3")  # missing key
    assert not a.admits("ok image 2 0:3,1:2,5:5")  # extra key
    assert not a.admits("ok image 2 -")
    assert not a.admits("ok image 0 0:1")


def test_admits_image_duplicate_keys_even_with_same_value_is_false():
    a = archive_with(["commit 1 0=1"])
    assert not a.admits("ok image 1 0:1,0:1")


def test_admits_image_seq_beyond_length_is_false():
    a = archive_with(["commit 1 0=1"])
    assert not a.admits("ok image 2 0:1")


def test_admits_image_seq_below_horizon_needs_pin():
    a = archive_with(["commit 1 0=1", "commit 2 0=2", "compact 2"])
    assert not a.admits("ok image 1 0:1")
    assert a.admits("ok image 2 0:2")
    b = archive_with(["commit 1 0=1", "snapshot", "commit 2 0=2", "compact 2"])
    assert b.admits("ok image 1 0:1")
    assert not b.admits("ok image 0 -")


def test_admits_receipt_must_be_in_log():
    a = archive_with(["commit 7 1=10,2=20"])
    assert a.admits("ok receipt 1 7 7008244041072")
    assert not a.admits("ok receipt 1 7 5")
    assert not a.admits("ok receipt 2 7 7008244041072")
    assert not a.admits("ok receipt 1 8 7008244041072")
    assert not Archive.empty().admits("ok receipt 1 7 7008244041072")


def test_admits_receipt_survives_compaction():
    a = archive_with(["commit 7 1=10,2=20", "compact 1"])
    assert a.admits("ok receipt 1 7 7008244041072")


def test_admits_pin_and_horizon():
    a = archive_with(["commit 1 0=1", "snapshot", "compact 1"])
    assert a.admits("ok pin 1")
    assert not a.admits("ok pin 0")
    assert not a.admits("ok pin 2")
    assert a.admits("ok horizon 1")
    assert not a.admits("ok horizon 0")
    assert not a.admits("ok horizon 2")
    assert Archive.empty().admits("ok horizon 0")
    assert not Archive.empty().admits("ok pin 0")


def test_admits_large_numbers():
    big = 10**30
    a = archive_with([f"commit {big} {big}={big}"])
    assert a.admits(f"ok txn 1 {big} {big}:{big}")
    assert a.admits(f"ok receipt 1 {big} {digest(big, ((big, big),))}")
