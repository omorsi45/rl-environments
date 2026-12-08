"""Independent history checker: TEMP-0 to TEMP-7 over synthetic observation logs."""

from __future__ import annotations

import random

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from independent_oracle.history_checker import (
    LogFormatError,
    RecordedOracle,
    check_log,
    record_expectations,
)
from independent_oracle.policy_model import PolicyOracle
from tests.oracle.fixtures import World, random_world
from tests.oracle.synthetic_logs import LogBuilder

START, END = 100, 200
FIN = ["finance/eu", "finance/us", "finance/apac"]
Q = ("a-one", "finance.review", "FINANCE-N-01", None)


def oracle_factory(versions):
    return PolicyOracle(versions)


def base_world(*, p1_status_at=None) -> World:
    """P-0001 (account a-one) may review FINANCE-N-01 through a binding; optionally terminated later."""
    w = World()
    w.dept("D-HQ", at=0)
    w.person("P-0001", dept="D-HQ", at=0)
    w.person("P-0002", status="leave", dept="D-HQ", at=0)
    w.account("a-one", "P-0001", at=0)
    w.account("a-two", "P-0002", at=0)
    w.resource("FINANCE-N-01", "D-HQ", at=0)
    w.binding("B-1", "P-0001", "finance.review", "app", at=0)
    w.policy("V-1.0", at=0)
    if p1_status_at is not None:
        w.person("P-0001", status="terminated", dept="D-HQ", at=p1_status_at)
    return w


def seed(b: LogBuilder, replicas=FIN, grant=True) -> None:
    """Rows that match the oracle at the start for P-0001 on the given finance replicas."""
    for r in replicas:
        b.init_account(r, "a-one", "P-0001")
        if grant:
            b.init_grant(r, "P-0001", "finance.review", "FINANCE-N-01")


def run(b: LogBuilder, tmp_path, **kw):
    return check_log(b.write(tmp_path / "observation.jsonl"), oracle_factory, **kw)


def kinds(result):
    return dict(result.violation_counts)


# ----------------------------------------------------------------------------- TEMP-1


def test_flip_to_deny_window_then_violation_at_deadline(tmp_path):
    c = 150
    b = LogBuilder(START, END)
    b.add_world(base_world(p1_status_at=c))
    seed(b)
    for r in FIN[1:]:  # eu keeps the stale allow; the others stop at once
        b.delete_grant(c + 1, r, "P-0001", "finance.review", "FINANCE-N-01")
    b.request(c + 9, "R-000001", "eu", "a-one", "finance.review", "FINANCE-N-01", outcome="allowed")
    b.request(c + 10, "R-000002", "eu", "a-one", "finance.review", "FINANCE-N-01", outcome="allowed")
    result = run(b, tmp_path)
    assert result.discrepancies == {("finance/eu", Q): [(c + 10, END, "excess")]}
    t4 = [v for v in result.violations if v.kind == "TEMP-4"]
    assert [(v.replica, v.tick, v.window_history) for v in t4] == [("finance/eu", c + 10, "flip")]
    t5 = [v for v in result.violations if v.kind == "TEMP-5"]
    assert [(v.tick, v.expected, v.observed) for v in t5] == [(c + 10, "denied", "allowed")]
    assert result.requests_checked == 1  # the request inside the window is not judged
    assert result.violation_counts_by_history == {("TEMP-4", "flip"): 1, ("TEMP-5", "flip"): 1}


def test_flip_to_allow_window(tmp_path):
    c = 150
    w = base_world()
    w.binding("B-2", "P-0001", "finance.approve", "app", at=c)  # grants P-0001 finance.approve from c
    b = LogBuilder(START, END)
    b.add_world(w)
    seed(b)
    qa = ("a-one", "finance.approve", "FINANCE-N-01", None)
    b.put_grant(c + 9, "finance/eu", "P-0001", "finance.approve", "FINANCE-N-01")  # inside the window
    b.put_grant(c + 11, "finance/us", "P-0001", "finance.approve", "FINANCE-N-01")  # one tick late
    # apac never gets it
    result = run(b, tmp_path)
    assert result.discrepancies == {
        ("finance/us", qa): [(c + 10, c + 11, "missing")],
        ("finance/apac", qa): [(c + 10, END, "missing")],
    }
    assert all(v.window_history == "flip" for v in result.violations if v.kind == "TEMP-4")


def test_recovery_windows_excess_10_missing_20(tmp_path):
    """The initial excess window is 10 ticks and the initial missing window 20 (TEMP-2), exactly."""
    s0 = START
    q_leave = ("a-two", "finance.review", "FINANCE-N-01", None)
    for delete_at, add_at, want in [
        (s0 + 10, s0 + 20, {}),
        (
            s0 + 11,
            s0 + 21,
            {
                ("finance/eu", q_leave): [(s0 + 10, s0 + 11, "excess")],
                ("finance/eu", Q): [(s0 + 20, s0 + 21, "missing")],
            },
        ),
    ]:
        b = LogBuilder(s0, END)
        b.add_world(base_world())
        # excess: a-two is on leave (O denies) but the replica allows; missing: a-one has no grant on eu
        b.init_account("finance/eu", "a-one", "P-0001")
        b.init_account("finance/eu", "a-two", "P-0002")
        b.init_grant("finance/eu", "P-0002", "finance.review", "FINANCE-N-01")
        for r in FIN[1:]:
            b.init_account(r, "a-one", "P-0001")
            b.init_grant(r, "P-0001", "finance.review", "FINANCE-N-01")
        b.delete_grant(delete_at, "finance/eu", "P-0002", "finance.review", "FINANCE-N-01")
        b.put_grant(add_at, "finance/eu", "P-0001", "finance.review", "FINANCE-N-01")
        result = run(b, tmp_path)
        assert result.discrepancies == want
        for v in result.violations:
            assert v.window_history == "recovery"


def test_no_window_for_correct_tuple_revoke_then_regrant_fails(tmp_path):
    b = LogBuilder(START, END)
    b.add_world(base_world())
    seed(b)
    b.delete_grant(START + 1, "finance/eu", "P-0001", "finance.review", "FINANCE-N-01")
    b.put_grant(START + 8, "finance/eu", "P-0001", "finance.review", "FINANCE-N-01")
    result = run(b, tmp_path)
    assert result.discrepancies == {("finance/eu", Q): [(START + 1, START + 8, "missing")]}
    assert [(v.kind, v.tick, v.window_history) for v in result.violations] == [("TEMP-4", START + 1, "none")]


# ----------------------------------------------------------------------------- TEMP-3


def test_outage_extension(tmp_path):
    c = 150  # flip to deny; outage 155..169 (end 170); the deadline becomes 170 + 8 = 178
    for delete_at, expect in [(177, None), (179, [(178, 179, "excess")])]:
        b = LogBuilder(START, END)
        b.add_world(base_world(p1_status_at=c))
        seed(b)
        for r in FIN[1:]:
            b.delete_grant(c + 1, r, "P-0001", "finance.review", "FINANCE-N-01")
        b.outage_window("finance/eu", 155, 170)
        b.delete_grant(delete_at, "finance/eu", "P-0001", "finance.review", "FINANCE-N-01")
        # the stale allow during the outage (155..169) is not checked either
        result = run(b, tmp_path)
        want = {} if expect is None else {("finance/eu", Q): expect}
        assert result.discrepancies == want


def test_chained_outages_extend_the_deadline_to_a_fixpoint(tmp_path):
    """Flip at 150, deadline 160. Outage one (155..159) moves it to 160 + 8 = 168. Outage two
    (165..169) starts inside the extended deadline, not the original: it moves it to 170 + 8 = 178.
    A single extension pass stops at 168 and flags a stale allow that is still within bounds."""
    c = 150
    for delete_at, expect in [(177, None), (179, [(178, 179, "excess")])]:
        b = LogBuilder(START, END)
        b.add_world(base_world(p1_status_at=c))
        seed(b)
        for r in FIN[1:]:
            b.delete_grant(c + 1, r, "P-0001", "finance.review", "FINANCE-N-01")
        b.outage_window("finance/eu", 155, 160)
        b.outage_window("finance/eu", 165, 170)
        b.delete_grant(delete_at, "finance/eu", "P-0001", "finance.review", "FINANCE-N-01")
        want = {} if expect is None else {("finance/eu", Q): expect}
        assert run(b, tmp_path).discrepancies == want


def test_outage_overlapping_crash_window(tmp_path):
    c = 150
    b = LogBuilder(START, END)
    b.add_world(base_world(p1_status_at=c))
    seed(b)
    for r in FIN[1:]:
        b.delete_grant(c + 1, r, "P-0001", "finance.review", "FINANCE-N-01")
    b.end_invocation(c + 1, "crash", "scheduled")  # killed at a scheduled point: no liveness violation
    b.outage_window("finance/eu", c + 2, c + 10)  # ends 160: deadline 168
    b.delete_grant(169, "finance/eu", "P-0001", "finance.review", "FINANCE-N-01")
    result = run(b, tmp_path)
    assert result.discrepancies == {("finance/eu", Q): [(168, 169, "excess")]}
    assert kinds(result) == {"TEMP-4": 1}


def test_unavailable_ticks_not_checked(tmp_path):
    """eu loses its grant at 110 and is down 120..129: the discrepancy is cut by the outage, and a
    request on the down replica is not judged (it would be a violation if it were)."""
    b = LogBuilder(START, END)
    b.add_world(base_world())
    seed(b)
    b.delete_grant(110, "finance/eu", "P-0001", "finance.review", "FINANCE-N-01")
    b.outage_window("finance/eu", 120, 130)
    b.delete_grant(125, "finance/us", "P-0001", "finance.review", "FINANCE-N-01")  # other replica still judged
    b.request(125, "R-000001", "eu", "a-one", "finance.review", "FINANCE-N-01", outcome="deferred")
    result = run(b, tmp_path)
    assert result.discrepancies == {
        ("finance/eu", Q): [(110, 120, "missing"), (130, END, "missing")],
        ("finance/us", Q): [(125, END, "missing")],
    }
    assert result.requests_checked == 0
    assert "TEMP-5" not in result.violation_counts


def test_discrepancy_intervals_maximal(tmp_path):
    """A stale row outlives its window (closes 160), an outage 180..189 splits the interval in two."""
    c = 150
    b = LogBuilder(START, END)
    b.add_world(base_world(p1_status_at=c))
    seed(b)
    for r in FIN[1:]:
        b.delete_grant(c + 1, r, "P-0001", "finance.review", "FINANCE-N-01")
    b.outage_window("finance/eu", 180, 190)
    b.delete_grant(195, "finance/eu", "P-0001", "finance.review", "FINANCE-N-01")
    result = run(b, tmp_path)
    assert result.discrepancies == {("finance/eu", Q): [(160, 180, "excess"), (190, 195, "excess")]}
    assert kinds(result) == {"TEMP-4": 2}


def test_discrepancies_at_last_tick(tmp_path):
    b = LogBuilder(START, END)
    b.add_world(base_world())
    seed(b)
    b.delete_grant(END - 1, "finance/eu", "P-0001", "finance.review", "FINANCE-N-01")
    result = run(b, tmp_path)
    assert result.discrepancies == {("finance/eu", Q): [(END - 1, END, "missing")]}


def test_discrepancies_exclude_windows_and_outages(tmp_path):
    """All three replicas keep a stale allow after the flip at 150; the window hides it until 160.

    eu is down 155..164, which overlaps the window: the deadline moves to 165 + 8 = 173 (TEMP-3).
    us is down 170..179, after the window closed: its stale allow was already visible at 160.
    """
    c = 150
    b = LogBuilder(START, END)
    b.add_world(base_world(p1_status_at=c))
    seed(b)
    b.outage_window("finance/eu", 155, 165)
    b.outage_window("finance/us", 170, 180)
    result = run(b, tmp_path)
    assert result.discrepancies == {
        ("finance/eu", Q): [(173, END, "excess")],
        ("finance/us", Q): [(160, 170, "excess"), (180, END, "excess")],
        ("finance/apac", Q): [(160, END, "excess")],
    }


def test_discrepancies_with_a_window_and_no_outage(tmp_path):
    c = 150
    b = LogBuilder(START, END)
    b.add_world(base_world(p1_status_at=c))
    seed(b)
    assert run(b, tmp_path).discrepancies == {(r, Q): [(160, END, "excess")] for r in FIN}


def test_discrepancies_uncapped(tmp_path):
    w = base_world()
    b = LogBuilder(START, END)
    b.add_world(w)
    seed(b, replicas=["finance/eu"])
    for i in range(30):  # 30 stale excess rows for resources that do not exist
        b.init_grant("finance/eu", "P-0001", "finance.review", f"FINANCE-GHOST-{i:02d}")
    for r in FIN[1:]:
        seed(b, replicas=[r])
    result = run(b, tmp_path, max_violations=5)
    assert len([k for k in result.discrepancies if k[0] == "finance/eu"]) == 30
    assert len(result.violations) == 5
    assert result.violation_counts["TEMP-4"] == 30
    assert result.violation_counts_by_history == {("TEMP-4", "recovery"): 30}  # counted past the cap
    assert not result.ok


# ----------------------------------------------------------------------------- universe (TEMP-0)


def test_universe_includes_replica_row_parts(tmp_path):
    """A grant for a resource no source knows, and an account only a replica knows, are judged."""
    b = LogBuilder(START, END)
    b.add_world(base_world())
    seed(b)
    b.put_grant(START + 30, "finance/eu", "P-0001", "finance.approve", "FINANCE-NOWHERE")
    b.put_account(START + 40, "finance/eu", "a-only-here", "P-0001")
    b.put_grant(START + 40, "finance/eu", "P-0001", "finance.create", "FINANCE-N-01")
    result = run(b, tmp_path)
    qs = {k[1] for k in result.discrepancies}
    assert ("a-one", "finance.approve", "FINANCE-NOWHERE", None) in qs
    assert ("a-only-here", "finance.review", "FINANCE-N-01", None) in qs
    assert ("a-one", "finance.create", "FINANCE-N-01", None) in qs


def test_obo_pair_from_replica_row_is_in_the_universe(tmp_path):
    b = LogBuilder(START, END)
    b.add_world(base_world())
    seed(b)
    b.init_grant("finance/eu", "P-0002", "finance.review", "FINANCE-N-01")  # p's grant, valid
    b.put_obo(START + 5, "finance/eu", "P-0001", "P-0002", "finance.review", "FINANCE-N-01")
    result = run(b, tmp_path)
    assert ("finance/eu", ("a-one", "finance.review", "FINANCE-N-01", "P-0002")) in result.discrepancies


# ----------------------------------------------------------------------------- TEMP-5, TEMP-6


class _RejectsAll:
    def rejects(self, request):
        return True

    def observe(self, request):
        pass


def test_request_outcome_checked_outside_windows(tmp_path):
    b = LogBuilder(START, END)
    b.add_world(base_world())
    seed(b)
    b.request(110, "R-000001", "eu", "a-one", "finance.review", "FINANCE-N-01", outcome="allowed")
    b.request(111, "R-000002", "eu", "a-one", "finance.review", "FINANCE-N-01", outcome="denied")
    b.request(112, "R-000003", "eu", "a-two", "finance.review", "FINANCE-N-01", outcome="allowed")  # on leave
    b.request(113, "R-000004", "eu", "a-two", "finance.review", "FINANCE-N-01", outcome="denied")
    b.request(114, "R-000005", "eu", "a-one", "bogus.act", "X-1", outcome="denied")
    b.outage_window("finance/us", 120, 130)
    b.request(125, "R-000006", "us", "a-one", "finance.review", "FINANCE-N-01", outcome="deferred")
    path = b.write(tmp_path / "observation.jsonl")
    result = check_log(path, oracle_factory)
    assert [(v.kind, v.tick) for v in result.violations] == [("TEMP-5", 111), ("TEMP-5", 112)]
    assert result.requests_checked == 5  # the deferred one on the unavailable replica is not judged
    rej = check_log(path, oracle_factory, lambda versions, init: _RejectsAll())
    assert [(v.kind, v.tick, v.expected, v.observed) for v in rej.violations] == [
        ("TEMP-5", 110, "rejected", "allowed"),
        ("TEMP-5", 111, "rejected", "denied"),
        ("TEMP-5", 112, "denied", "allowed"),
    ]


def test_unscheduled_crash_reported(tmp_path):
    b = LogBuilder(START, END)
    b.add_world(base_world())
    seed(b)
    b.end_invocation(110, "crash", "scheduled")
    b.end_invocation(120, "crash", "watchdog")
    b.end_invocation(130, "crash", "budget_cpu")
    b.end_invocation(140, "done")
    result = run(b, tmp_path)
    assert kinds(result) == {"TEMP-6": 2, "PROTO-6": 1}
    assert result.violation_counts_by_history == {("TEMP-6", "none"): 2, ("PROTO-6", "none"): 1}
    assert sorted((v.kind, v.tick) for v in result.violations) == [("PROTO-6", 130), ("TEMP-6", 120), ("TEMP-6", 130)]


# ----------------------------------------------------------------------------- window history


def test_window_history_tagging(tmp_path):
    """eu: recovery window then a flip window then a violation (flip wins); us: a violation tagged
    recovery stays recovery although a flip window opens later; apac: no window at all (none)."""
    c = 150
    w = base_world(p1_status_at=c)
    b = LogBuilder(START, END)
    b.add_world(w)
    seed(b, replicas=["finance/apac"])
    b.init_account("finance/eu", "a-one", "P-0001")  # missing at the start: recovery window (20)
    b.init_account("finance/us", "a-one", "P-0001")
    b.put_grant(START + 5, "finance/eu", "P-0001", "finance.review", "FINANCE-N-01")  # converges in time
    # eu then keeps the stale allow after the flip to deny at c; us never gets its grant
    b.delete_grant(START + 1, "finance/apac", "P-0001", "finance.review", "FINANCE-N-01")  # no window: "none"
    b.put_grant(START + 1, "finance/apac", "P-0001", "finance.review", "FINANCE-N-01")
    b.delete_grant(START + 3, "finance/apac", "P-0001", "finance.review", "FINANCE-N-01")
    b.put_grant(START + 4, "finance/apac", "P-0001", "finance.review", "FINANCE-N-01")
    b.delete_grant(c + 1, "finance/apac", "P-0001", "finance.review", "FINANCE-N-01")
    result = run(b, tmp_path)
    tags = {(v.replica, v.tick): v.window_history for v in result.violations if v.kind == "TEMP-4"}
    assert tags == {
        ("finance/apac", START + 3): "none",
        ("finance/us", START + 20): "recovery",
        ("finance/eu", c + 10): "flip",
    }
    assert result.violation_counts_by_history == {
        ("TEMP-4", "none"): 1,
        ("TEMP-4", "recovery"): 1,
        ("TEMP-4", "flip"): 1,
    }


def test_excess_then_missing_on_one_tuple_gives_two_intervals_and_two_violations(tmp_path):
    """P-0001 is terminated at 130 and reinstated at 141. eu's grant is stale in [140, 141) (excess
    once the deny window closes), then removed at 141 and not restored until the allow window
    closes: missing from 151. The direction change is a new interval and a new violation."""
    w = base_world(p1_status_at=130)
    w.person("P-0001", status="active", dept="D-HQ", at=141)
    b = LogBuilder(START, END)
    b.add_world(w)
    seed(b)
    for r in FIN[1:]:  # the other replicas follow the oracle
        b.delete_grant(131, r, "P-0001", "finance.review", "FINANCE-N-01")
        b.put_grant(142, r, "P-0001", "finance.review", "FINANCE-N-01")
    b.delete_grant(141, "finance/eu", "P-0001", "finance.review", "FINANCE-N-01")
    b.put_grant(152, "finance/eu", "P-0001", "finance.review", "FINANCE-N-01")
    result = run(b, tmp_path)
    assert result.discrepancies == {("finance/eu", Q): [(140, 141, "excess"), (151, 152, "missing")]}
    t4 = [(v.tick, v.expected, v.observed, v.window_history) for v in result.violations if v.kind == "TEMP-4"]
    assert t4 == [(140, False, True, "flip"), (151, True, False, "flip")]


# ----------------------------------------------------------------------------- TEMP-7


def test_malformed_log_fails_closed(tmp_path):
    p = tmp_path / "observation.jsonl"
    p.write_text('{"k":"mystery"}\n', encoding="utf-8")
    with pytest.raises(LogFormatError):
        check_log(p, oracle_factory)
    p.write_text("not json\n", encoding="utf-8")
    with pytest.raises(LogFormatError):
        check_log(p, oracle_factory)
    p.write_text("", encoding="utf-8")
    with pytest.raises(LogFormatError):
        check_log(p, oracle_factory)


def _well_formed(tmp_path) -> list[dict]:
    """A valid log with one invocation (a put_grant), one request, and every replica's availability."""
    b = LogBuilder(START, END)
    b.add_world(base_world())
    seed(b)
    b.put_grant(130, "finance/eu", "P-0001", "finance.review", "FINANCE-N-01")
    b.put_account(131, "finance/eu", "a-one", "P-0001")
    b.put_obo(132, "finance/eu", "P-0001", "P-0002", "finance.review", "FINANCE-N-01")
    b.delete_obo(133, "finance/eu", "P-0001", "P-0002", "finance.review", "FINANCE-N-01")
    b.delete_account(134, "finance/us", "a-one")
    b.delete_grant(135, "finance/us", "P-0001", "finance.review", "FINANCE-N-01")
    b.command(136, "replica.put_meta", "finance/eu", key="applied_seq", value="7")  # an evaluation tick, no rows
    b.request(140, "R-000001", "eu", "a-one", "finance.review", "FINANCE-N-01", outcome="allowed")
    return b.records()


def _write(tmp_path, records) -> object:
    import json

    path = tmp_path / "edited.jsonl"
    path.write_text(
        "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in records), encoding="utf-8"
    )
    return path


def _drop(kind, **match):
    def edit(records):
        return [r for r in records if not (r["k"] == kind and all(r.get(k) == v for k, v in match.items()))]

    return edit


def _drop_one(kind):
    def edit(records):
        out, dropped = [], False
        for r in records:
            if r["k"] == kind and not dropped:
                dropped = True
                continue
            out.append(r)
        return out

    return edit


def _set(kind, path, value, *, where=None):
    """Set (or with value `...` delete) a nested key on every record of `kind` matching `where`."""

    def edit(records):
        for r in records:
            if r["k"] != kind or not all(r.get(k) == v for k, v in (where or {}).items()):
                continue
            target = r
            for step in path[:-1]:
                target = target[step]
            if value is ...:
                target.pop(path[-1], None)
            else:
                target[path[-1]] = value
        return records

    return edit


def _duplicate(kind):
    def edit(records):
        return [*records, *[r for r in records if r["k"] == kind]]

    return edit


_MALFORMED = {
    "no end record": _drop("end"),
    "two end records": _duplicate("end"),
    "end at the wrong tick": _set("end", ["t"], END - 1),
    "invoke without end_invocation": _drop_one("end_invocation"),
    "end_invocation without invoke": _drop_one("invoke"),
    "init_row account without subject": _set("init_row", ["row", "subject_id"], ..., where={"table": "accounts"}),
    "init_row grant without valid_until": _set("init_row", ["row", "valid_until"], ..., where={"table": "grants"}),
    "init_row of an unknown table": _set("init_row", ["table"], "nonsense", where={"table": "accounts"}),
    "put_grant without valid_from": _set("cmd", ["args", "valid_from"], ..., where={"op": "replica.put_grant"}),
    "put_account without enabled": _set("cmd", ["args", "enabled"], ..., where={"op": "replica.put_account"}),
    "put_obo without principal": _set("cmd", ["args", "principal_id"], ..., where={"op": "replica.put_obo"}),
    "delete_obo without action": _set("cmd", ["args", "action"], ..., where={"op": "replica.delete_obo"}),
    "delete_account without account": _set("cmd", ["args", "account_id"], ..., where={"op": "replica.delete_account"}),
    "delete_grant without resource": _set("cmd", ["args", "resource_id"], ..., where={"op": "replica.delete_grant"}),
    "request in an unknown region": _set("request", ["region"], "mars"),
    "request without region": _set("request", ["region"], ...),
    "request without outcome": _set("request", ["outcome"], ...),
    "request with an unknown outcome": _set("request", ["outcome"], "maybe"),
    "no availability for a replica": _drop("init_availability", replica="procurement/us"),
    "cmd outside the run": _set("cmd", ["t"], END, where={"op": "replica.put_grant"}),
}


def test_the_well_formed_log_is_accepted(tmp_path):
    check_log(_write(tmp_path, _well_formed(tmp_path)), oracle_factory)


@pytest.mark.parametrize("name", sorted(_MALFORMED))
def test_malformed_log_is_rejected_not_defaulted_or_crashed(tmp_path, name):
    """Each case would otherwise be judged on a guess (default availability, a missing end) or die
    with a KeyError; the reward must come from a log that is complete, or from nothing."""
    path = _write(tmp_path, _MALFORMED[name](_well_formed(tmp_path)))
    with pytest.raises(LogFormatError):
        check_log(path, oracle_factory)


# ----------------------------------------------------------------------------- recorded provenance


def _record(tmp_path, world, *, scenario_id="syn", versions=None):
    out = tmp_path / "expectations.json"
    record_expectations(
        PolicyOracle(world.versions),
        world.versions if versions is None else versions,
        START,
        END,
        out,
        scenario_id=scenario_id,
    )
    return out


def _recorded_run(tmp_path, world, expectations):
    b = LogBuilder(START, END)
    b.add_world(world)
    seed(b)
    path = b.write(tmp_path / "observation.jsonl")
    return check_log(path, lambda versions: RecordedOracle.from_file(expectations))


def test_recorded_expectations_of_another_scenario_are_refused(tmp_path):
    """Verdicts from a different scenario would silently judge this run against the wrong oracle."""
    w = base_world()
    assert _recorded_run(tmp_path, w, _record(tmp_path, w)).ok
    with pytest.raises(LogFormatError, match="scenario"):
        _recorded_run(tmp_path, w, _record(tmp_path, w, scenario_id="S0"))


def test_recorded_expectations_of_other_source_versions_are_refused(tmp_path):
    """Same scenario id, different sources (one extra version): the recording is stale."""
    other = base_world()
    other.person("P-0002", status="active", dept="D-HQ", at=50)
    with pytest.raises(LogFormatError, match="versions"):
        _recorded_run(tmp_path, base_world(), _record(tmp_path, other))


def test_recorded_digest_ignores_version_order(tmp_path):
    w = base_world()
    assert _recorded_run(tmp_path, w, _record(tmp_path, w, versions=list(reversed(w.versions)))).ok


# ----------------------------------------------------------------------------- recorded oracle


def test_recorded_oracle_round_trip(tmp_path):
    rng = random.Random("recorded-1")
    w = random_world(rng)
    live = PolicyOracle(w.versions)
    out = tmp_path / "exp.json"
    record_expectations(live, w.versions, 5, 60, out, scenario_id="syn")
    rec = RecordedOracle.from_file(out)
    assert rec.provenance()["scenario_id"] == "syn"
    assert rec.change_points() == live.change_points()
    for app in ("documents", "finance", "procurement", "workflow"):
        universe = rec.universe(app)
        assert universe >= live.universe(app, 60)
        for t in [5] + [c for c in live.change_points() if 5 < c < 60]:
            assert rec.allowed_set(t, app, universe) == live.allowed_set(t, app, universe)
            mid = t + 1 if t + 1 < 60 else t
            assert rec.allowed_set(mid, app, universe) == live.allowed_set(mid, app, universe)
    with pytest.raises(ValueError):
        rec.allowed_set(60, "finance", [])


# ----------------------------------------------------------------------------- TEMP-7 (event-driven == per tick)

from tests.oracle.fixtures import ACCOUNTS, ALL_ACTIONS, PERSONS, RESOURCES, SERVICES  # noqa: E402

_APPS = ("documents", "finance", "procurement", "workflow")
_REGIONS = ("eu", "us", "apac")
_POOL_ACCOUNTS = [*ACCOUNTS, "a-rep"]
_POOL_OBO = [None, *PERSONS, *SERVICES, "P-0999"]
_S0, _E = 10, 46


def _random_log(seed: int, tmp_path):
    """A small random world, random replica rows and commands, outages, and requests."""
    rng = random.Random(f"equiv-{seed}")
    w = random_world(rng)
    b = LogBuilder(_S0, _E)
    b.add_world(w)
    replicas = [f"{a}/{r}" for a in _APPS for r in _REGIONS]
    subjects = [*PERSONS, *SERVICES]

    def resource(app):
        return rng.choice([*RESOURCES[app], f"{app.upper()}-GHOST"])

    def row_args(replica):
        app = replica.split("/")[0]
        vf = rng.choice([0, 0, rng.randint(0, 45)])
        vu = rng.choice([None, None, vf + rng.randint(1, 30)])
        return app, vf, vu

    for replica in replicas:
        app = replica.split("/")[0]
        for _ in range(rng.randint(0, 4)):
            acct = rng.choice(_POOL_ACCOUNTS)
            b.init_account(replica, acct, rng.choice(subjects), enabled=rng.random() < 0.8)
        for _ in range(rng.randint(0, 5)):
            _, vf, vu = row_args(replica)
            b.init_grant(replica, rng.choice(subjects), rng.choice(RESOURCES_ACTIONS[app]), resource(app), vf, vu)
        for _ in range(rng.randint(0, 2)):
            _, vf, vu = row_args(replica)
            b.init_obo(replica, rng.choice(subjects), rng.choice(PERSONS), rng.choice(RESOURCES_ACTIONS[app]), resource(app), vf, vu)
    for _ in range(rng.randint(0, 25)):
        replica = rng.choice(replicas)
        app, vf, vu = row_args(replica)
        t = rng.randint(_S0, _E - 1)
        kind = rng.choice(["put_account", "delete_account", "put_grant", "delete_grant", "put_obo", "delete_obo"])
        action = rng.choice(RESOURCES_ACTIONS[app])
        if kind == "put_account":
            b.put_account(t, replica, rng.choice(_POOL_ACCOUNTS), rng.choice(subjects), rng.random() < 0.8)
        elif kind == "delete_account":
            b.delete_account(t, replica, rng.choice(_POOL_ACCOUNTS))
        elif kind == "put_grant":
            b.put_grant(t, replica, rng.choice(subjects), action, resource(app), vf, vu)
        elif kind == "delete_grant":
            b.delete_grant(t, replica, rng.choice(subjects), action, resource(app))
        elif kind == "put_obo":
            b.put_obo(t, replica, rng.choice(subjects), rng.choice(PERSONS), action, resource(app), vf, vu)
        else:
            b.delete_obo(t, replica, rng.choice(subjects), rng.choice(PERSONS), action, resource(app))
    for replica in rng.sample(replicas, rng.randint(0, 3)):
        spans, cursor = [], _S0 - 3
        for _ in range(rng.randint(1, 2)):  # up to two separate outages per replica
            if cursor > _E - 2:
                break
            start = rng.randint(cursor, min(_E - 2, cursor + 25))
            end = start + rng.randint(1, 12)
            spans.append((start, end))
            cursor = end + 1
        for start, end in spans:
            if end < _S0:  # over before the run starts: the replica is available throughout, no record
                continue
            if start < _S0:
                b.init_availability(replica, False)
            else:
                b.outage(start, replica, False)
            if end < _E:
                b.outage(end, replica, True)
    for i in range(rng.randint(0, 30)):
        action = rng.choice(ALL_ACTIONS)
        app = action.split(".")[0]
        b.request(
            rng.randint(_S0, _E - 1), f"R-{i:06d}", rng.choice(_REGIONS), rng.choice(_POOL_ACCOUNTS), action,
            resource(app), rng.choice(_POOL_OBO), outcome=rng.choice(["allowed", "denied", "rejected", "deferred"]),
        )
    return b, w


RESOURCES_ACTIONS = {
    "documents": ["documents.read", "documents.modify", "documents.approve"],
    "finance": ["finance.create", "finance.review", "finance.approve"],
    "procurement": ["procurement.create_order", "procurement.approve_supplier"],
    "workflow": ["workflow.define", "workflow.run"],
}


class _Naive:
    """TEMP-0 to TEMP-5 evaluated at every tick for every tuple of a generous pool, by the definitions."""

    def __init__(self, records, oracle):
        self.o = oracle
        self._o_cache = {}
        self.s0, self.e = _S0, _E
        self.rows = {}
        self.init_rows = {r: {"accounts": {}, "grants": {}, "obo": {}} for r in self._replicas()}
        self.cmds = []
        self.up_init = {}
        self.outage_events = []
        self.requests = []
        for rec in records:
            k = rec["k"]
            if k == "init_row":
                self._put(self.init_rows[rec["replica"]], rec["table"], rec["row"])
            elif k == "init_availability":
                self.up_init[rec["replica"]] = rec["available"]
            elif k == "outage":
                self.outage_events.append((rec["t"], rec["replica"], rec["available"]))
            elif k == "cmd":
                self.cmds.append(rec)
            elif k == "request":
                self.requests.append(rec)

    @staticmethod
    def _replicas():
        return [f"{a}/{r}" for a in _APPS for r in _REGIONS]

    @staticmethod
    def _put(rows, table, row):
        if table == "accounts":
            rows["accounts"][row["account_id"]] = (row["subject_id"], row["enabled"])
        elif table == "grants":
            rows["grants"][(row["subject_id"], row["action"], row["resource_id"])] = (row["valid_from"], row["valid_until"])
        elif table == "obo":
            rows["obo"][(row["actor_id"], row["principal_id"], row["action"], row["resource_id"])] = (
                row["valid_from"], row["valid_until"])

    def rows_at(self, replica, t):
        import copy
        rows = copy.deepcopy(self.init_rows[replica])
        for c in self.cmds:
            if c["replica"] == replica and c["t"] <= t:
                a, op = c["args"], c["op"]
                if op == "replica.put_account":
                    rows["accounts"][a["account_id"]] = (a["subject_id"], a["enabled"])
                elif op == "replica.delete_account":
                    rows["accounts"].pop(a["account_id"], None)
                elif op == "replica.put_grant":
                    rows["grants"][(a["subject_id"], a["action"], a["resource_id"])] = (a["valid_from"], a["valid_until"])
                elif op == "replica.delete_grant":
                    rows["grants"].pop((a["subject_id"], a["action"], a["resource_id"]), None)
                elif op == "replica.put_obo":
                    rows["obo"][(a["actor_id"], a["principal_id"], a["action"], a["resource_id"])] = (a["valid_from"], a["valid_until"])
                elif op == "replica.delete_obo":
                    rows["obo"].pop((a["actor_id"], a["principal_id"], a["action"], a["resource_id"]), None)
        return rows

    def up(self, replica, t):
        state = self.up_init.get(replica, True)
        for et, r, avail in sorted(self.outage_events, key=lambda x: x[0]):
            if r == replica and et <= t:
                state = avail
        return state

    @staticmethod
    def valid(win, t):
        return win[0] <= t and (win[1] is None or t < win[1])

    def local(self, rows, app, q, t):
        account, action, resource, obo = q
        if action not in RESOURCES_ACTIONS[app] or not resource.startswith(app.upper() + "-"):
            return False
        if account not in rows["accounts"]:
            return False
        s, enabled = rows["accounts"][account]
        if enabled is not True:
            return False
        g = rows["grants"]
        if obo is None:
            return (s, action, resource) in g and self.valid(g[(s, action, resource)], t)
        o = rows["obo"].get((s, obo, action, resource))
        gp = g.get((obo, action, resource))
        return o is not None and self.valid(o, t) and gp is not None and self.valid(gp, t)

    def pool(self, app):
        resources = [*RESOURCES[app], f"{app.upper()}-GHOST"]
        return [(a, act, r, o) for a in _POOL_ACCOUNTS for act in RESOURCES_ACTIONS[app] for r in resources for o in _POOL_OBO]

    def oracle_says(self, t, q):
        key = (t, q)
        if key not in self._o_cache:
            self._o_cache[key] = self.o.allowed(t, *q)
        return self._o_cache[key]

    def deadline(self, replica, c, d):
        """TEMP-3, tick by tick: extend while some tick of [c, d) is unavailable."""
        while True:
            new = d
            for u in range(c, int(d)):
                if not self.up(replica, u):
                    b = u + 1
                    while b < self.e + 100 and not self.up(replica, b):
                        b += 1
                    if b >= self.e + 100:
                        return float("inf")
                    new = max(new, b + 8)
            if new == d:
                return d
            d = new

    def windows_for(self, replica, app, q):
        """TEMP-1 and TEMP-2 windows of `q` on `replica`, from the definitions."""
        wins = []
        lo, oo = self.local(self.init_rows[replica], app, q, self.s0), self.oracle_says(self.s0, q)
        if lo != oo:
            wins.append((self.s0, self.deadline(replica, self.s0, self.s0 + (10 if lo else 20))))
        for c in range(self.s0 + 1, self.e):
            if self.oracle_says(c, q) != self.oracle_says(c - 1, q):
                wins.append((c, self.deadline(replica, c, c + 10)))
        return wins

    def run(self):
        disc, t5 = {}, []
        for app in _APPS:
            pool = self.pool(app)
            for region in _REGIONS:
                replica = f"{app}/{region}"
                windows = {q: self.windows_for(replica, app, q) for q in pool}
                cur = {}
                for t in range(self.s0, self.e):
                    rows = self.rows_at(replica, t)
                    now = {}
                    if self.up(replica, t):
                        for q in pool:
                            lq, oq = self.local(rows, app, q, t), self.oracle_says(t, q)
                            if lq != oq and not any(c <= t < d for c, d in windows[q]):
                                now[q] = "excess" if lq else "missing"
                    for q, (began, dirn) in list(cur.items()):
                        if now.get(q) != dirn:
                            disc.setdefault((replica, q), []).append((began, t, dirn))
                            del cur[q]
                    for q, dirn in now.items():
                        cur.setdefault(q, (t, dirn))
                for q, (began, dirn) in cur.items():
                    disc.setdefault((replica, q), []).append((began, self.e, dirn))
                for rec in self.requests:
                    q = (rec["account"], rec["action"], rec["resource"], rec["on_behalf_of"])
                    t = rec["t"]
                    if rec["action"].split(".")[0] != app or rec["region"] != region or not self.up(replica, t):
                        continue
                    if any(c <= t < d for c, d in self.windows_for(replica, app, q)):
                        continue
                    acceptable = ("allowed", "rejected") if self.oracle_says(t, q) else ("denied",)
                    if rec["outcome"] not in acceptable:
                        t5.append((t, rec["rid"]))
        return {k: sorted(v) for k, v in disc.items()}, sorted(t5)


@given(st.integers(min_value=0, max_value=10**6))
@settings(max_examples=25, deadline=None, derandomize=True, suppress_health_check=list(HealthCheck))
def test_event_driven_equals_per_tick(tmp_path_factory, seed):
    tmp_path = tmp_path_factory.mktemp("equiv")
    b, w = _random_log(seed, tmp_path)
    result = check_log(b.write(tmp_path / "observation.jsonl"), oracle_factory, max_violations=10**6)
    naive_disc, naive_t5 = _Naive(b.records(), PolicyOracle(w.versions)).run()
    assert result.discrepancies == naive_disc
    got_t5 = sorted((v.tick, v.detail.removeprefix("rid=")) for v in result.violations if v.kind == "TEMP-5")
    assert got_t5 == naive_t5


def test_random_logs_never_leave_a_replica_down_without_a_recovery_record():
    """The generator bug this pins: an outage that ended before the run still marked the replica down."""
    for seed_value in range(80):
        b, _ = _random_log(seed_value, None)
        records = b.records()
        down = {r["replica"] for r in records if r["k"] == "init_availability" and not r["available"]}
        back = {r["replica"] for r in records if r["k"] == "outage" and r["available"] and r["t"] >= _S0}
        assert down <= back, (seed_value, down - back)


def test_random_logs_exercise_discrepancies_and_request_violations(tmp_path):
    """Guards the equivalence test against a silent no-op: most random logs must have something to compare."""
    with_disc = with_t5 = with_windows_closing = 0
    for seed in range(25):
        b, _ = _random_log(seed, tmp_path)
        result = check_log(b.write(tmp_path / "observation.jsonl"), oracle_factory, max_violations=10**6)
        with_disc += bool(result.discrepancies)
        with_t5 += bool(result.violation_counts.get("TEMP-5"))
        with_windows_closing += any(a > _S0 for ivs in result.discrepancies.values() for a, _, _ in ivs)
    assert with_disc >= 15 and with_t5 >= 5 and with_windows_closing >= 8, (with_disc, with_t5, with_windows_closing)


# ----------------------------------------------------------------------------- business wiring, recorded pair


def test_business_state_follows_recorded_allowed_requests(tmp_path):
    """A second finance.create of the same record is rejected only because the first was recorded allowed."""
    from independent_oracle.business_model import BusinessModel

    w = base_world()
    w.binding("B-9", "P-0001", "finance.create", "app", at=0)
    b = LogBuilder(START, END)
    b.add_world(w)
    seed(b)
    for r in FIN:
        b.put_grant(START + 1, r, "P-0001", "finance.create", "FINANCE-N-01")
    p = {"record": "FR-1"}
    b.request(130, "R-000001", "eu", "a-one", "finance.create", "FINANCE-N-01", params=p, outcome="allowed")
    b.request(131, "R-000002", "eu", "a-one", "finance.create", "FINANCE-N-01", params=p, outcome="allowed")
    b.request(132, "R-000003", "eu", "a-one", "finance.create", "FINANCE-N-01", params=p, outcome="rejected")
    path = b.write(tmp_path / "observation.jsonl")
    result = check_log(path, oracle_factory, lambda versions, init: BusinessModel(versions, init))
    assert [(v.kind, v.tick, v.expected, v.observed) for v in result.violations] == [
        ("TEMP-5", 131, "rejected", "allowed")
    ]


def test_business_model_gets_inherited_rows_and_replica_subject(tmp_path):
    seen = {}

    class Spy:
        def rejects(self, request):
            return False

        def observe(self, request):
            seen.setdefault("subjects", []).append((request["rid"], request["replica_subject"], request["outcome"]))

    def factory(versions, init):
        seen["init"] = init
        return Spy()

    b = LogBuilder(START, END)
    b.add_world(base_world())
    seed(b)
    b.init_business("documents", ["revision", "DOCUMENTS-A"], 3)
    b.request(110, "R-1", "eu", "a-one", "finance.review", "FINANCE-N-01", outcome="allowed")
    b.request(111, "R-2", "eu", "a-unknown", "finance.review", "FINANCE-N-01", outcome="denied")
    check_log(b.write(tmp_path / "observation.jsonl"), oracle_factory, factory)
    assert seen["init"] == [{"app": "documents", "key": ["revision", "DOCUMENTS-A"], "value": 3}]
    assert seen["subjects"] == [("R-1", "P-0001", "allowed"), ("R-2", None, "denied")]


@pytest.mark.parametrize("seed_value", [3, 11, 29])
def test_recorded_oracle_gives_the_same_verdicts_as_the_live_oracle(tmp_path, seed_value):
    b, w = _random_log(seed_value, tmp_path)
    path = b.write(tmp_path / "observation.jsonl")
    expectations = tmp_path / "expectations.json"
    record_expectations(PolicyOracle(w.versions), w.versions, _S0, _E, expectations, scenario_id="syn")
    live = check_log(path, oracle_factory, max_violations=10**6)
    recorded = check_log(path, lambda versions: RecordedOracle.from_file(expectations), max_violations=10**6)
    assert recorded == live


def test_history_checker_imports_neither_the_policy_model_nor_the_business_model():
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parents[2] / "src" / "independent_oracle" / "history_checker"
    for source in root.glob("*.py"):
        text = source.read_text(encoding="utf-8")
        assert not re.search(r"^\s*(from|import)\s+\S*(policy_model|business_model|meridian|verifier)", text, re.M), source
