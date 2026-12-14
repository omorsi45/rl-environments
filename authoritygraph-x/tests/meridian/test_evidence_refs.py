"""Evidence refs: the grammar of `report-schema.md` and resolution against a small hand-built incident directory."""

from __future__ import annotations

import json
import os

import pytest

from meridian import snapshot
from meridian.evidence_refs import EvidenceIndex, ref_kind
from meridian.state import PlatformState

EVIDENCE = {
    "events": [{"seq": 1, "source": "hr", "record_id": "P-0001", "record_version": 1, "committed_at": 0,
                "effective_at": 0, "deleted": False}],
    "deliveries": [{"seq": 1, "attempt": 1, "tick": 0, "invocation": 1}, {"seq": 1, "attempt": 2, "tick": 2,
                                                                          "invocation": 2}],
    "replica_changes": [{"chg": 7, "tick": 0, "invocation": 1, "replica": "finance/eu", "op": "replica.put_meta",
                         "args": {"app": "finance", "region": "eu", "key": "k", "value": "v"}}],
    "acks": [{"id": 3, "tick": 0, "replica": "finance/eu", "applied_seq": "1"}],
    "controller_log": [{"line": 4, "tick": 0, "invocation": 1, "level": "info", "message": "hello"}],
    "ops": [{"id": 5, "tick": 9, "kind": "note", "text": "x"}],
    "audit": [{"id": "R-000010.s2", "tick": 600, "region": "eu", "app": "finance", "account": "a-one",
               "action": "finance.review", "resource": "FINANCE-S-01", "on_behalf_of": None, "params": {},
               "origin": "workload", "outcome": "denied"}],
    "audit_segments": [{"id": "us:10", "region": "us", "hour": 10, "count": 0}],
    "alerts": [{"id": "AL-01"}],
    "tickets": [{"id": "TK-001"}],
    "metrics": [{"id": "MT-finance-0"}],
}  # fmt: skip


@pytest.fixture(scope="module")
def index(tmp_path_factory):
    root = tmp_path_factory.mktemp("incident")
    evidence = root / "evidence"
    evidence.mkdir()
    for name, records in EVIDENCE.items():
        (evidence / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    state = PlatformState.new()
    state.sources.commit(0, "hr", "P-0001", {"status": "active"})
    state.sources.commit(5, "hr", "P-0001", {"status": "terminated"}, effective_at=2000)
    state.sources.commit(1439, "bindings", "B-9", {"x": 1})
    snapshot.save(state, root / "snapshot")
    tree = tmp_path_factory.mktemp("controller")
    (tree / "main.py").write_text("")
    (tree / "lib").mkdir()
    (tree / "lib" / "util.py").write_text("")
    os.symlink(tree / "main.py", tree / "alias.py")
    return EvidenceIndex(root, tree)


@pytest.mark.parametrize("ref", [
    "evt:1", "dlv:1:1", "dlv:1:2", "audit:R-000010.s2", "seg:us:10", "ack:3", "chg:7", "ctl:4", "ops:5",
    "alert:AL-01", "ticket:TK-001", "metric:MT-finance-0", "hr:P-0001#v1", "hr:P-0001#v2", "bindings:B-9#v1",
    "code:controller/main.py", "code:controller/lib/util.py",
])  # fmt: skip
def test_present_refs_resolve(index, ref):
    """Catches a ref form whose evidence lookup is wired to the wrong file or field: every named id that exists
    resolves, a future-dated version included (it is committed by tick 1439)."""
    assert index.resolves(ref), ref


@pytest.mark.parametrize("ref", [
    "evt:2", "dlv:1:3", "dlv:2:1", "audit:R-000010", "seg:eu:10", "ack:1", "chg:1", "ctl:1", "ops:1",
    "alert:AL-02", "ticket:TK-002", "metric:MT-finance-1", "hr:P-0001#v3", "hr:P-0002#v1", "groups:B-9#v1",
    "code:controller/nope.py", "code:controller/lib", "code:controller/MAIN.py", "code:controller/alias.py",
    "code:controller/./main.py", "code:controller//main.py", "code:controller/lib/../main.py",
])  # fmt: skip
def test_absent_refs_do_not_resolve(index, ref):
    """Catches resolution that accepts what the evidence does not hold: an unknown id or version, a version ref of
    the wrong source, a directory, a case-folded file name, a symbolic link, or a path with `.`, empty, or `..`
    parts."""
    assert not index.resolves(ref), ref


@pytest.mark.parametrize("ref", [
    "evt:01", "evt:0", "evt:1\n", " evt:1", "dlv:1", "audit:R-00010", "seg:emea:10", "seg:eu:01", "chg:-1",
    "metric:MT-Finance-0", "hr:P 1#v1", "hr:P-0001#v0", "people:P-0001#v1", "code:main.py",
    "code:controller/a\\b.py", "code:controller/../x.py", 7, None,
])  # fmt: skip
def test_grammar_rejects_malformed_refs(index, ref):
    """Catches a grammar check that is not anchored at both ends (a trailing newline), accepts leading zeros or
    unknown forms, or accepts `..` or a backslash in a code path."""
    assert ref_kind(ref) is None
    assert not index.resolves(ref)


def test_record_existence(index):
    """Catches `has_record` answering for records with no version at all."""
    assert index.has_record("hr", "P-0001") and index.has_record("bindings", "B-9")
    assert not index.has_record("bindings", "B-10") and not index.has_record("groups", "B-9")
