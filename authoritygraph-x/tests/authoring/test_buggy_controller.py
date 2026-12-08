"""The shipped controller v1 (`controller/`): each of its four defects shows on a scenario built for it, and it
handles ordinary changes correctly, with the acks, pending work, and log lines `operations.md` describes."""

from __future__ import annotations

import pytest

from qa.tests.helpers import REPO_ROOT, check, read_log, run
from tests.authoring import controller_scenarios as cs

CONTROLLER = REPO_ROOT / "controller"
REGION_MAJOR = [f"{app}/{region}" for region in ("eu", "us", "apac")
                for app in ("documents", "finance", "procurement", "workflow")]  # fmt: skip


def _judge(build, tmp_path, controller=None):
    result = run(build(tmp_path / "scenarios"), controller or CONTROLLER, tmp_path / "runs")
    return result, check(result.obs_path)


def _row_commands(log):
    return [r for r in log if r["k"] == "cmd" and r["replica"] and r["op"] != "replica.put_meta"]


@pytest.fixture(scope="module")
def ordinary_run(tmp_path_factory):
    root = tmp_path_factory.mktemp("ordinary")
    result = run(cs.ordinary(root / "scenarios"), CONTROLLER, root / "runs")
    return result, check(result.obs_path), read_log(result)


def test_bug_L_manifests(tmp_path):
    """Catches a controller whose view of a person follows delivery order: v3 (terminated) is delivered before
    the back-dated v2, so P-0001 must stay terminated [SRC-1]; v1 lets v2 overwrite v3 and grants again."""
    _, outcome = _judge(cs.lifecycle, tmp_path)
    assert cs.manifests(outcome, "lifecycle_record_ordering"), outcome.discrepancies


def test_bug_G_manifests(tmp_path):
    """Catches central-catalog membership that stops at the bound group's direct members: P-0003 is a member of
    G-FIN-ALL only through G-FIN-TEAM [AUTH-3], so the approval grant is missing on every finance replica."""
    _, outcome = _judge(cs.nested_groups, tmp_path)
    assert cs.manifests(outcome, "nested_group_resolution"), outcome.discrepancies


def test_bug_E_manifests(tmp_path):
    """Catches exception access that outlives `valid_until` [AUTH-6]: EX-101 ends at 23 and is never revoked."""
    _, outcome = _judge(cs.exception_window, tmp_path)
    assert cs.manifests(outcome, "exception_validity_window"), outcome.discrepancies


def test_bug_R_manifests(tmp_path):
    """Catches progress recorded before the commands it stands for: the batch is killed before `finance/apac`,
    its redelivered event is skipped after the restart, and only `finance/apac` keeps the terminated person's
    grant [PROTO-7, EVT-3]."""
    _, outcome = _judge(cs.crash_mid_batch, tmp_path)
    assert cs.manifests(outcome, "checkpoint_before_apply"), outcome.discrepancies
    for key in cs.R_UNTOUCHED:
        assert key not in outcome.discrepancies, (key, outcome.discrepancies[key])


def test_buggy_controller_correct_without_triggers(ordinary_run):
    """Catches a defect outside the four classes: with in-order delivery, flat central groups, exceptions that
    end only by revocation, and no crash, v1 must satisfy TEMP-4 to TEMP-6 throughout, including the catalog
    switch, the future-dated termination, the delegation, the relink, the workflow run, and the outage."""
    result, outcome, log = ordinary_run
    assert outcome.ok, [(v.kind, v.replica, v.tuple, v.tick, v.expected, v.observed) for v in outcome.violations[:5]]
    assert outcome.requests_checked >= 6
    assert [r for r in log if r["k"] == "end_invocation" and r["status"] != "done"] == []
    errors = [r["args"]["message"] for r in log if r["k"] == "cmd" and r["op"] == "log" and r["args"]["level"] == "error"]
    assert errors == []
    allowed = {r["rid"] for r in log if r["k"] == "request" and r["outcome"] == "allowed"}
    assert {"R-000003", "R-000004", "R-000005.s0"} <= allowed  # an own grant, a delegation, a workflow step


def test_acks_written_per_replica(ordinary_run):
    """Catches acks that do not follow `operations.md`: in every invocation, each replica that received a row
    command gets exactly one `applied_seq`, after its last row command, valued at the batch watermark (the
    highest seq the invocation's batch carries); a replica that received none gets no ack."""
    _, _, log = ordinary_run
    invocations = sorted({r["invocation"] for r in log if r["k"] == "cmd"})
    checked = 0
    for n in invocations:
        cmds = [r for r in log if r["k"] == "cmd" and r["invocation"] == n and r["replica"] and r["ok"]]
        written = {r["replica"] for r in cmds if r["op"] != "replica.put_meta"}
        acks = [r for r in cmds if r["op"] == "replica.put_meta" and r["args"]["key"] == "applied_seq"]
        invoke = next(r for r in log if r["k"] == "invoke" and r["invocation"] == n)
        flushed = {t["replica"] for t in invoke["triggers"] if t["kind"] == "replica_available"}
        assert {a["replica"] for a in acks} == written, n
        for replica in written:
            last = max((r for r in cmds if r["replica"] == replica), key=lambda r: r["n"])
            assert last["op"] == "replica.put_meta" and last["args"]["key"] == "applied_seq", (n, replica)
            if replica not in flushed:  # a returning replica also gets an ack for the work it was kept
                assert len([a for a in acks if a["replica"] == replica]) == 1, (n, replica)
        seqs = [r["seq"] for r in log if r["k"] == "deliver" and r["invocation"] == n]
        if seqs and not flushed:
            assert {a["args"]["value"] for a in acks} <= {str(max(seqs))}, n
        checked += len(acks)
    assert checked >= 20
    assert len([r for r in log if r["k"] == "ack"]) == checked


def test_replicas_written_region_major(ordinary_run):
    """Catches another replica order: within a batch, v1 writes eu, then us, then apac, and the apps of a region
    in alphabetical order (the order the incident's crash point depends on)."""
    _, _, log = ordinary_run
    checked = 0
    for n in sorted({r["invocation"] for r in _row_commands(log)}):
        invoke = next(r for r in log if r["k"] == "invoke" and r["invocation"] == n)
        if any(t["kind"] in ("replica_available", "start") for t in invoke["triggers"]):
            continue
        order = []
        for r in _row_commands(log):
            if r["invocation"] == n and (not order or order[-1] != r["replica"]):
                order.append(r["replica"])
        assert order == [r for r in REGION_MAJOR if r in order], (n, order)
        checked += 1
    assert checked >= 3


def test_pending_work_flushed_on_replica_available(ordinary_run):
    """Catches work lost during an outage: the catalog switch at 30 changes finance access while `finance/us`
    is down (25 to 40); v1 keeps those commands and writes them, with an ack, in the invocation that receives
    the replica's `replica_available` trigger at 40."""
    _, outcome, log = ordinary_run
    during = [r for r in log if r["k"] == "cmd" and r["replica"] == "finance/us" and 25 <= r["t"] < 40]
    assert all(r["ok"] is False and r["error"] == "unavailable" for r in during) or not during
    at_return = [r for r in log if r["k"] == "cmd" and r["replica"] == "finance/us" and r["t"] == 40 and r["ok"]]
    ops = [r["op"] for r in at_return]
    assert "replica.delete_grant" in ops and ops[-1] == "replica.put_meta", ops
    assert not [k for k in outcome.discrepancies if k[0] == "finance/us"]


def test_restart_logs_the_resumed_watermark(tmp_path):
    """Catches a restart log line other than the one `operations.md` documents for v1: the first invocation
    after the crash logs `resumed from checkpoint watermark=<n>, skipped <m> redelivered events`, with the
    watermark of the killed batch and the one redelivered event it skipped."""
    result, _ = _judge(cs.crash_mid_batch, tmp_path)
    log = read_log(result)
    termination = next(r for r in log if r["k"] == "commit" and r["record_id"] == "P-0001" and r["t"] == 20)
    restart = next(r for r in log if r["k"] == "restart")
    first = min(r["invocation"] for r in log if r["k"] == "invoke" and r["t"] >= restart["t"])
    lines = [r["args"]["message"] for r in log if r["k"] == "cmd" and r["op"] == "log" and r["invocation"] == first]
    assert f"resumed from checkpoint watermark={termination['seq']}, skipped 1 redelivered events" in lines, lines


def test_state_kept_under_v1_prefix(ordinary_run):
    """Catches checkpoint keys outside the controller's own namespace: every checkpoint command uses `v1/`."""
    _, _, log = ordinary_run
    keys = [r["args"]["key"] for r in log if r["k"] == "cmd" and r["op"].startswith("checkpoint.")]
    assert keys and all(key.startswith("v1/") for key in keys), sorted(set(keys))
