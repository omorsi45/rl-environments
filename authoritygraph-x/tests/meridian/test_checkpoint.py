"""Checkpoint store: durable JSON key-value store and its limits [PROTO-8]."""

import json

from meridian.checkpoint import CheckpointStore

MIB = 1 << 20
TOTAL_LIMIT = 64 * MIB


def canonical_len(value) -> int:
    return len(json.dumps(value, sort_keys=True, separators=(",", ":")))


def test_get_distinguishes_absent_from_stored_null():
    # Catches a store that drops a null value or cannot tell "stored null" from "absent" (the protocol
    # reports exists: true for null).
    store = CheckpointStore()
    assert store.get("k") is None
    assert "k" not in store
    assert store.put("k", None) == (True, None)
    assert store.get("k") is None
    assert "k" in store
    store.delete("k")
    assert "k" not in store


def test_put_get_roundtrip_and_replace():
    store = CheckpointStore()
    value = {"seq": 12, "nested": [1, 2.5, "x", None, True]}
    assert store.put("w", value) == (True, None)
    assert store.get("w") == value
    assert store.put("w", "second") == (True, None)
    assert store.get("w") == "second"
    assert store.items() == [("w", "second")]


def test_values_are_copied_in_and_out():
    # Catches aliasing: the controller's later mutation, or a caller mutating a returned value, must not
    # change the durable entry.
    store = CheckpointStore()
    value = {"a": [1]}
    store.put("k", value)
    value["a"].append(2)
    assert store.get("k") == {"a": [1]}
    store.get("k")["a"].append(3)
    store.list("")[0][1]["a"].append(4)
    assert store.get("k") == {"a": [1]}


def test_list_filters_by_prefix_and_sorts_by_key():
    # Catches insertion-order output, a substring match instead of a prefix match, and a case-folded sort.
    store = CheckpointStore()
    for key in ("b/2", "a/1", "ab", "B/1", "a/10", "a/2", ""):
        store.put(key, key)
    assert store.list("a/") == [["a/1", "a/1"], ["a/10", "a/10"], ["a/2", "a/2"]]
    assert [k for k, _ in store.list("")] == ["", "B/1", "a/1", "a/10", "a/2", "ab", "b/2"]
    assert store.list("/") == []
    assert store.list("zz") == []
    assert [pair for pair in store.list("a/1")] == [["a/1", "a/1"], ["a/10", "a/10"]]


def test_delete_absent_key_is_a_no_op_and_delete_removes_one_entry():
    store = CheckpointStore()
    store.delete("nothing")
    store.put("a", 1)
    store.put("ab", 2)
    store.delete("a")
    assert store.items() == [("ab", 2)]


def test_checkpoint_limits():
    # Catches a missing or off-by-one key limit (256 code points, not bytes), a value limit measured on the
    # raw string instead of the canonical encoding, and one that lets an over-limit put have an effect.
    store = CheckpointStore()
    assert store.put("k" * 256, 1) == (True, None)
    assert store.put("k" * 257, 1) == (False, "invalid")
    assert "k" * 257 not in store
    assert store.put("é" * 256, 1) == (True, None)  # 512 bytes but 256 code points
    assert store.put("é" * 257, 1) == (False, "invalid")
    # A string value of n characters encodes to n + 2: 1,048,574 characters is exactly 1 MiB.
    assert store.put("big", "x" * (MIB - 2)) == (True, None)
    assert store.put("big2", "x" * (MIB - 1)) == (False, "invalid")
    assert "big2" not in store
    # A failed replace leaves the old value in place.
    assert store.put("big", "x" * (MIB - 1)) == (False, "invalid")
    assert store.get("big") == "x" * (MIB - 2)


def test_value_limit_uses_ascii_escaped_canonical_encoding():
    # Catches measuring the value as raw text: a non-ASCII character counts six characters (\u00e9) and
    # a supplementary-plane character twelve (a surrogate pair), exactly as json.dumps writes them.
    store = CheckpointStore()
    n = (MIB - 2) // 6
    assert canonical_len("é" * n) == 6 * n + 2 <= MIB
    assert store.put("a", "é" * n) == (True, None)
    assert store.put("b", "é" * (n + 1)) == (False, "invalid")
    m = (MIB - 2) // 12
    assert store.put("c", "\U0001f600" * m) == (True, None)
    assert store.put("d", "\U0001f600" * (m + 1)) == (False, "invalid")
    # Key order and spacing do not matter: the canonical form is sorted and compact.
    store.put("e", {"b": 1, "a": 2})
    assert store.get("e") == {"a": 2, "b": 1}


def test_total_limit_counts_key_bytes_plus_canonical_value_and_replacement_credits_the_old_entry():
    # Catches a total that ignores keys, counts key characters instead of UTF-8 bytes, double counts a
    # replaced entry, or fails to free space on delete.
    store = CheckpointStore()
    # 64 entries of exactly 1 MiB each (2-byte key + 1,048,574 canonical characters) fill the store.
    value = "x" * (MIB - 4)
    for i in range(64):
        assert store.put(f"{i:02d}", value) == (True, None), i
    assert store.put("~", None) == (False, "invalid")  # one more entry, even a tiny one, is over
    assert "~" not in store
    # Replacing an entry with a value of the same size is fine: the old size is credited.
    assert store.put("01", value) == (True, None)
    # Replacing it with a larger one is not, and the old value stays.
    assert store.put("01", "x" * (MIB - 3)) == (False, "invalid")
    assert store.get("01") == value
    # Freeing one entry frees exactly its size. A 4-byte key leaves MIB - 4 characters for the value.
    store.delete("00")
    assert store.put("\U0001f600", "x" * (MIB - 5)) == (False, "invalid")
    assert store.put("\U0001f600", "x" * (MIB - 6)) == (True, None)
    assert store.put("k", None) == (False, "invalid")


def test_invalid_keys_and_values_are_refused_without_effect():
    # Catches a store that raises on a value the JSON encoder cannot write (or writes it non-strictly), and
    # on a key that cannot be stored as UTF-8 text.
    store = CheckpointStore()
    assert store.put("k", {1, 2}) == (False, "invalid")
    assert store.put("k", float("nan")) == (False, "invalid")
    assert store.put("k", float("inf")) == (False, "invalid")
    assert store.put("k", {"a": object()}) == (False, "invalid")
    assert store.put(5, "v") == (False, "invalid")
    assert store.put("\ud800", "v") == (False, "invalid")  # a lone surrogate cannot be stored as UTF-8
    assert store.items() == []
    assert store.get("\ud800") is None
    store.delete("\ud800")
