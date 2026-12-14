"""The deterministic runtime: phases, triggers, crashes, budgets, the observation log, and snapshots."""

import itertools
import json
import os
import platform
import random
import shutil
import signal
import time

import pytest

from meridian import constants, isolation
from meridian import scenario as scenario_io
from meridian import snapshot
from meridian.constants import REPLICAS
from meridian.isolation import IsolationError, ToolProbe
from meridian.process import ControllerDirectoryError
from meridian.runtime import IsolationConfig, Limits, NullBusiness, Runtime, run_scenario
from meridian.scenario import Crash, Outage, Scenario
from meridian.state import PlatformState, business_key
from tests.meridian.controllers import (
    FIXTURES,
    account,
    hr,
    kinds_at,
    of,
    read_obs,
    request,
    run,
    write_controller,
)

IS_ROOT_LINUX = platform.system() == "Linux" and hasattr(os, "geteuid") and os.geteuid() == 0

META = 'app="finance", region="eu", value="v"'


def final(result) -> PlatformState:
    return snapshot.load(result.final_snapshot)


def invokes(obs):
    return [(r["t"], [trigger["kind"] for trigger in r["triggers"]]) for r in of(obs, "invoke")]


def ends(obs):
    return [(r["t"], r["invocation"], r["status"], r["reason"]) for r in of(obs, "end_invocation")]


# --- phases and triggers --------------------------------------------------------------------------------------


def test_phase_and_trigger_order(tmp_path):
    # Catches phases or triggers out of the order of TIME-1 and TIME-2: at tick 10 two commits and two outage
    # ends coincide with a tick trigger; commits come first, then availability, then the controller.
    commits = [hr(10, "P-0001", deliver_at=(10,)), hr(10, "P-0002", deliver_at=(10,))]
    outages = [Outage("workflow/eu", 4, 10), Outage("documents/us", 4, 10)]
    result, obs, _ = run(tmp_path, FIXTURES / "echo_queries", end=12, commits=commits, outages=outages)
    assert kinds_at(obs, 10) == [
        "commit", "commit", "outage", "outage", "invoke", "deliver", "deliver", "cmd", "end_invocation",
    ]  # fmt: skip
    assert [(r["replica"], r["available"]) for r in of(obs, "outage") if r["t"] == 10] == [
        ("documents/us", True),
        ("workflow/eu", True),
    ]
    recorded = final(result).checkpoint.get("inv/000003")  # tick 0 -> invocation 1, tick 5 -> 2, tick 10 -> 3
    assert recorded["now"] == 10
    triggers = recorded["triggers"]
    assert [t["kind"] for t in triggers] == ["replica_available", "replica_available", "events", "tick"]
    assert [t["replica"] for t in triggers[:2]] == ["documents/us", "workflow/eu"]  # sorted by replica id
    rank_order = sorted((1, 2), key=lambda seq: random.Random(f"t:rank:{seq}:1").random())
    assert [e["seq"] for e in triggers[2]["events"]] == rank_order
    assert all(
        e["attempt"] == 1 and e["record"]["record_id"] == e["record_id"] for e in triggers[2]["events"]
    )
    assert [(r["seq"], r["attempt"]) for r in of(obs, "deliver") if r["t"] == 10] == [
        (s, 1) for s in rank_order
    ]


def test_tick_trigger_every_five(tmp_path):
    result, obs, _ = run(tmp_path, FIXTURES / "noop", end=21)
    assert invokes(obs) == [
        (0, ["start", "tick"]),
        (5, ["tick"]),
        (10, ["tick"]),
        (15, ["tick"]),
        (20, ["tick"]),
    ]
    assert [e[2] for e in ends(obs)] == ["done"] * 5
    assert result.status == "completed"


def test_an_invocation_runs_only_with_triggers_and_start_comes_first(tmp_path):
    _, obs, _ = run(tmp_path, FIXTURES / "noop", start=7, end=12, commits=[hr(8, deliver_at=(9,))])
    assert invokes(obs) == [(7, ["start"]), (9, ["events"]), (10, ["tick"])]
    assert kinds_at(obs, 8) == ["commit"]  # no trigger due at 8: no invocation


def test_the_process_persists_across_invocations_and_is_new_after_a_crash(tmp_path):
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            fire("checkpoint.put", key=f"pid/{msg['invocation']}", value=os.getpid())
            done(msg)
        """,
    )
    result, obs, _ = run(tmp_path, controller, end=16, crashes=[Crash(5, "after_command:1")])
    pids = dict(final(result).checkpoint.items())
    # invocations: 1 (tick 0), 2 (tick 5, crashed), 3 (tick 8, restarted), 4 (tick 10), 5 (tick 15)
    assert [r["invocation"] for r in of(obs, "invoke")] == [1, 2, 3, 4, 5]
    assert pids["pid/1"] == pids["pid/2"]  # one process serves consecutive invocations
    assert pids["pid/3"] == pids["pid/4"] == pids["pid/5"]
    assert pids["pid/1"] != pids["pid/3"]  # the crash started a new process


# --- scheduled crashes ----------------------------------------------------------------------------------------


def test_crash_after_command_k_keeps_applied_prefix(tmp_path):
    marker = tmp_path / "replies.txt"
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            if msg["now"] == 5:
                for i in range(1, 6):
                    reply = command("replica.put_meta", app="finance", region="eu", key=f"k{i}", value="v")
                    with open("@MARK@", "a") as handle_:
                        handle_.write(str(reply["id"]) + "\\n")
            done(msg)
        """,
        MARK=marker,
    )
    result, obs, state = run(tmp_path, controller, end=16, crashes=[Crash(5, "after_command:3")])
    assert [(r["n"], r["chg"], r["ok"]) for r in of(obs, "cmd")] == [(1, 1, True), (2, 2, True), (3, 3, True)]
    assert [r["key"] for r in state.replicas.get("finance/eu").read("meta")] == ["k1", "k2", "k3"]
    assert marker.read_text().split() == ["1", "2"]  # the third reply was never sent
    assert ends(obs)[:3] == [(0, 1, "done", None), (5, 2, "crash", "scheduled"), (8, 3, "done", None)]
    assert [t for t, _ in invokes(obs)] == [0, 5, 8, 10, 15]  # down at 6 and 7
    assert [r["t"] for r in of(obs, "restart")] == [8]
    assert invokes(obs)[2] == (8, ["start"])
    assert kinds_at(obs, 8)[:2] == ["restart", "invoke"]
    assert final(result).replicas.get("finance/eu").read("meta") == state.replicas.get("finance/eu").read(
        "meta"
    )


@pytest.mark.parametrize("variant", ["valid", "invalid_arguments", "replica_in_outage"])
def test_crash_before_replica(tmp_path, variant):
    # PROTO-7: the kill comes right before the first replica command naming the replica, whether or not it
    # would succeed, and that command has no effect.
    value = "5" if variant == "invalid_arguments" else '"v"'
    controller = write_controller(
        tmp_path / "c",
        f"""
        def handle(msg):
            if msg["now"] == 5:
                fire("checkpoint.put", key="before", value=1)
                fire("replica.put_meta", app="documents", region="eu", key="k1", value="v")
                fire("replica.put_meta", app="finance", region="eu", key="k2", value={value})
                fire("replica.put_meta", app="documents", region="eu", key="k3", value="v")
            done(msg)
        """,
    )
    outages = [Outage("finance/eu", 3, 8)] if variant == "replica_in_outage" else []
    result, obs, state = run(
        tmp_path, controller, end=16, outages=outages, crashes=[Crash(5, "before_replica:finance/eu")]
    )
    assert [r["n"] for r in of(obs, "cmd")] == [1, 2]  # the killing command is not processed, not logged
    assert state.replicas.get("finance/eu").read("meta") == []
    assert [r["key"] for r in state.replicas.get("documents/eu").read("meta")] == ["k1"]
    assert ("before" in state.checkpoint) is True
    assert (5, 2, "crash", "scheduled") in ends(obs)


def test_before_replica_ignores_other_replicas_and_non_replica_commands(tmp_path):
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            if msg["now"] == 5:
                fire("replica.put_meta", app="finance", region="us", key="k", value="v")
                fire("checkpoint.put", key="c", value={"app": "finance", "region": "eu"})
                fire("log", level="info", message="finance/eu")
                fire("replica.archive", app="finance", region="eu")
                fire("replica.put_meta")
            done(msg)
        """,
    )
    _, obs, _ = run(tmp_path, controller, end=8, crashes=[Crash(5, "before_replica:finance/eu")])
    assert [(r["n"], r["ok"], r["error"]) for r in of(obs, "cmd")] == [
        (1, True, None),
        (2, True, None),
        (3, True, None),
        (4, False, "unknown_command"),  # `replica.archive` is not a replica command: it names no replica
        (5, False, "invalid"),  # no args: names no replica
    ]
    assert (5, 2, "crash", "scheduled") in ends(obs)  # fell through to the kill on done


def test_crash_point_not_reached_kills_on_done_and_redelivers(tmp_path):
    # PROTO-7: `after_command:99` is never reached; the kill comes on `done`, before the acknowledgement.
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            if msg["now"] == 5:
                fire("replica.put_meta", app="finance", region="eu", key="k", value="v")
                fire("checkpoint.put", key="late", value=1)
            done(msg)
        """,
    )
    result, obs, state = run(
        tmp_path, controller, end=12, commits=[hr(5, deliver_at=(5,))], crashes=[Crash(3, "after_command:99")]
    )
    assert (5, 2, "crash", "scheduled") in ends(obs)
    assert state.replicas.get("finance/eu").read("meta") == [{"key": "k", "value": "v"}]  # applied, kept
    delivered = [(r["t"], r["invocation"], r["seq"], r["attempt"]) for r in of(obs, "deliver")]
    assert delivered == [(5, 2, 1, 1), (8, 3, 1, 2)]  # redelivered at the restart with a new attempt


def test_restart_after_delay_with_start_and_redelivery(tmp_path):
    # An event scheduled while the controller is down is delivered at the restart, after the deliveries
    # that fell due earlier and before the redelivery (EVT-4, ordered by (deliver_at, rank)).
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            fire("checkpoint.put", key=f"seen/{msg['invocation']}", value=[t["kind"] for t in msg["triggers"]])
            done(msg)
        """,
    )
    commits = [hr(5, deliver_at=(5, 7)), hr(6, "P-0002", deliver_at=(6,))]
    result, obs, _ = run(tmp_path, controller, end=14, commits=commits, crashes=[Crash(5, "after_command:1")])
    delivered = [(r["t"], r["invocation"], r["seq"], r["attempt"]) for r in of(obs, "deliver")]
    assert delivered == [
        (5, 2, 1, 1),  # carried by the invocation that crashes
        (8, 3, 2, 1),  # due at 6, while the controller was down
        (8, 3, 1, 2),  # due at 7, while down
        (8, 3, 1, 3),  # the redelivery of (1, 1): the highest attempt so far, 2, plus one
    ]
    assert final(result).checkpoint.get("seen/3") == ["start", "events"]  # 8 % 5 != 0: no tick


def test_triggers_queue_while_down(tmp_path):
    # While the controller is down, deliveries and replica_available triggers queue and `tick` does not.
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            fire("checkpoint.put", key=f"seen/{msg['invocation']}", value=[t["kind"] for t in msg["triggers"]])
            done(msg)
        """,
    )
    commits = [hr(9, deliver_at=(9,)), hr(11, "P-0002", deliver_at=(11,))]
    outages = [Outage("documents/eu", 10, 11)]
    result, obs, _ = run(
        tmp_path,
        controller,
        start=8,
        end=20,
        commits=commits,
        outages=outages,
        crashes=[Crash(9, "after_command:1")],
    )
    ticks = [t for t, _ in invokes(obs)]
    assert 10 not in ticks and 11 not in ticks  # down
    assert (12, ["start", "replica_available", "events"]) in invokes(obs)  # no `tick` for 10: dropped
    assert [r["t"] for r in of(obs, "restart")] == [12]


def test_a_queued_replica_available_waits_for_the_replica(tmp_path):
    # TIME-2: a queued trigger is delivered only if the replica is available at the delivery tick; it stays
    # queued, once, until the replica is back.
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            done(msg)
        """,
    )
    # Crash at 8 (killed on done): down at 9 and 10, restart at 11. documents/eu returns at 10 (queued while
    # down) and is down again at 11 and 12.
    outages = [Outage("documents/eu", 9, 10), Outage("documents/eu", 11, 13)]
    _, obs, _ = run(
        tmp_path, controller, start=8, end=20, outages=outages, crashes=[Crash(8, "after_command:99")]
    )
    assert (11, ["start"]) in invokes(obs)  # not available at 11: the trigger is held back
    assert (13, ["replica_available"]) in invokes(obs)
    assert sum(kinds.count("replica_available") for _, kinds in invokes(obs)) == 1


def test_scheduled_crashes_are_consumed_one_per_invocation_earliest_first(tmp_path):
    result, obs, _ = run(
        tmp_path,
        FIXTURES / "noop",
        end=30,
        crashes=[Crash(3, "after_command:50"), Crash(2, "after_command:50"), Crash(1, "after_command:50")],
    )
    # The first invocation at or after tick 1 is tick 5; it consumes the earliest due crash and is killed on
    # done; the restart at 8 consumes the next; the restart at 11 the last; the one at 14 is normal.
    assert [(t, status, reason) for t, _, status, reason in ends(obs)][:6] == [
        (0, "done", None),
        (5, "crash", "scheduled"),
        (8, "crash", "scheduled"),
        (11, "crash", "scheduled"),
        (14, "done", None),
        (15, "done", None),
    ]


# --- protocol violations and budgets --------------------------------------------------------------------------


MODES = {
    "garbage": "protocol",
    "array": "protocol",
    "utf8": "protocol",
    "oversize": "protocol",
    "oversize_newline": "protocol",
    "no_id": "protocol",
    "bad_done": "protocol",
    "exit": "exit",
    "sleep": "watchdog",
    "trickle": "watchdog",
    "flood": "budget_messages",
}


@pytest.mark.parametrize("mode", sorted(MODES))
def test_protocol_violations_are_crashes(tmp_path, mode):
    # Review focus 1: each of these must end the invocation as a crash with the named reason, never hang the
    # runtime, and the run must go on (the restarted controller behaves and finishes the run).
    controller = tmp_path / "misbehave"
    shutil.copytree(FIXTURES / "misbehave", controller)
    (controller / "mode").write_text(mode)
    # Only the two modes that need the watchdog get a short one; the margin keeps a loaded machine (slow
    # interpreter start-up in the restarted controller) from turning other modes into watchdog crashes.
    watchdog = 2.0 if mode in ("sleep", "trickle") else 10.0
    result, obs, _ = run(tmp_path, controller, end=13, limits=Limits(watchdog_s=watchdog, msg_limit=100))
    first = ends(obs)[0]
    assert first[:3] == (0, 1, "crash") and first[3] == MODES[mode]
    assert [status for _, _, status, _ in ends(obs)[1:]] == ["done", "done", "done"]
    assert [t for t, _ in invokes(obs)] == [0, 3, 5, 10]  # restart three ticks after the crash
    assert result.status == "completed"


def test_pipelined_messages_answered_in_order(tmp_path):
    # Review focus 1: results come back one per message, in the order written, whatever the mix, and each
    # reply reflects the state at the moment its message was processed.
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            sent = []
            for i in range(30):
                sent.append(fire_query("checkpoint.get", key="a"))
                sent.append(fire("checkpoint.put", key="a", value=i))
            sent.append(fire_query("catalog.actions"))
            sent.append(fire("nope.nope"))
            replies = [read() for _ in sent]
            ok_order = [r["id"] for r in replies] == sent
            seen = [r["data"]["value"] for r in replies[0:60:2]]
            command("checkpoint.put", key=f"report/{msg['invocation']}", value={"order": ok_order, "seen": seen,
                    "last": replies[-1]["error"], "catalog": sorted(replies[-2]["data"])})
            done(msg)
        """,
    )
    result, _, _ = run(tmp_path, controller, end=2)
    report = final(result).checkpoint.get("report/1")
    assert report["order"] is True
    assert report["seen"] == [None, *range(29)]
    assert report["last"] == "unknown_command" and report["catalog"] == ["actions", "regions", "replicas"]


def test_message_limit_counts_done_and_the_next_message_is_not_processed(tmp_path):
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            extra = 1 if msg["now"] == 5 else 0
            for i in range(9 + extra):
                fire("checkpoint.put", key=f"k{msg['now']}/{i}", value=i)
            done(msg)
        """,
    )
    result, obs, state = run(tmp_path, controller, end=11, limits=Limits(msg_limit=10))
    # tick 0: 9 commands + done = 10 messages: allowed. tick 5: 10 commands + done: the 11th is `done`.
    assert [(t, status, reason) for t, _, status, reason in ends(obs)][:2] == [
        (0, "done", None),
        (5, "crash", "budget_messages"),
    ]
    assert len([r for r in of(obs, "cmd") if r["invocation"] == 2]) == 10  # all ten commands were processed


def test_lines_written_between_invocations_are_processed_in_the_next_one(tmp_path):
    # PROTO-2: such a line is processed in the next invocation, after its `invoke` has been sent, and counts
    # toward that invocation's command count.
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            if msg["invocation"] == 1:
                done(msg)
                fire("checkpoint.put", key="late", value="written between invocations")
            else:
                reply = read()  # the result of the late command comes after `invoke`
                command("checkpoint.put", key="order", value=[msg["op"], reply["op"], reply["ok"]])
                done(msg)
        """,
    )
    result, obs, state = run(tmp_path, controller, end=7)
    assert state.checkpoint.get("order") == ["invoke", "result", True]
    late = [r for r in of(obs, "cmd") if r["args"].get("key") == "late"]
    assert [(r["invocation"], r["n"], r["t"]) for r in late] == [(2, 1, 5)]


def test_watchdog_hang_and_trickle(tmp_path):
    # PROTO-6: 60 s (here 2 s) of wall-clock time per invocation catches both a hang and a slow trickle of
    # messages; neither can keep the invocation alive.
    for mode in ("sleep", "trickle"):
        controller = tmp_path / mode
        shutil.copytree(FIXTURES / "misbehave", controller)
        (controller / "mode").write_text(mode)
        _, obs, _ = run(tmp_path, controller, end=4, limits=Limits(watchdog_s=2.0), name=mode)
        assert ends(obs)[0] == (0, 1, "crash", "watchdog")  # the trickle alone would have lasted 6 s


def test_malformed_object_gets_error_reply(tmp_path):
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            sent = []
            sent.append(fire_query("sources.nope"))
            sent.append(fire("replica.archive"))
            sent.append(fire("checkpoint.put", key="x"))
            send({"op": "query", "id": 90, "q": None})
            send({"op": "command", "id": 91, "c": {"op": 7}})
            send({"op": "query", "id": 92, "q": {"op": "sources.get", "args": {"source": "hr", "record_id": 4}}})
            send({"op": "command", "id": 93, "c": {"op": "replica.put_grant", "args": {"app": "finance",
                  "region": "eu", "subject_id": "P", "action": "documents.read", "resource_id": "R",
                  "valid_from": 0, "valid_until": None}}})
            replies = [read() for _ in range(len(sent) + 4)]
            command("checkpoint.put", key="replies", value=[r.get("error") for r in replies])
            done(msg)
        """,
    )
    result, obs, _ = run(tmp_path, controller, end=3)
    assert final(result).checkpoint.get("replies") == [
        "unknown_query", "unknown_command", "invalid", "invalid", "invalid", "invalid", "invalid",
    ]  # fmt: skip
    assert [r[2] for r in ends(obs)] == ["done"] and result.status == "completed"
    assert [(r["error"], r["chg"]) for r in of(obs, "cmd")][:3] == [
        ("unknown_command", None),
        ("invalid", None),
        ("invalid", None),
    ]


def test_query_reply_shapes(tmp_path):
    # Each query's reply over the real pipe, including `checkpoint.list` sorted items and a future-dated
    # version in `sources.history`.
    controller = tmp_path / "echo"
    shutil.copytree(FIXTURES / "echo_queries", controller)
    queries = [
        {"op": "sources.list", "args": {"source": "hr"}},
        {"op": "sources.get", "args": {"source": "hr", "record_id": "P-0001"}},
        {"op": "sources.history", "args": {"source": "hr", "record_id": "P-0001"}},
        {"op": "replica.read", "args": {"app": "finance", "region": "eu", "table": "meta"}},
        {"op": "replica.status"},
        {"op": "checkpoint.list", "args": {"prefix": "z"}},
        {"op": "checkpoint.get", "args": {"key": "z/a"}},
        {"op": "catalog.actions"},
    ]
    (controller / "queries.json").write_text(json.dumps(queries))
    state = PlatformState.new("t")
    state.checkpoint.put("z/b", 2)
    state.checkpoint.put("z/a", None)
    commits = [
        hr(1, "P-0002", deliver_at=(1,)),
        hr(2, "P-0001", deliver_at=(2,)),
        hr(3, "P-0001", status="terminated", effective_at=90, deliver_at=(3,)),
    ]
    result, _, _ = run(tmp_path, controller, end=6, commits=commits, state=state)
    checkpoint = final(result).checkpoint
    last = max(int(key.split("/")[1]) for key, _ in checkpoint.items() if key.startswith("q/"))
    replies = [checkpoint.get(f"q/{last:06d}/{i:03d}") for i in range(len(queries))]
    assert all(r["op"] == "result" and r["ok"] for r in replies)
    data = [r["data"] for r in replies]
    assert [r["record_id"] for r in data[0]["records"]] == ["P-0001", "P-0002"]
    assert data[1]["record"]["record_version"] == 1  # the terminated version is future-dated
    assert [(v["record_version"], v["effective_at"]) for v in data[2]["versions"]] == [(1, 2), (2, 90)]
    assert data[3] == {"rows": []}
    assert len(data[4]["replicas"]) == 12 and data[4]["replicas"][0]["replica"] == "documents/apac"
    assert data[5] == {"items": [["z/a", None], ["z/b", 2]]}
    assert data[6] == {"exists": True, "value": None}
    assert data[7]["regions"] == ["eu", "us", "apac"]


# --- availability at the start of a run ----------------------------------------------------------------------


def test_availability_at_the_start_tick_is_compared_with_the_snapshot(tmp_path):
    # TIME-1: at start_tick "unavailable at t - 1" means unavailable in the initial snapshot, so a replica
    # that was down in the snapshot and is up at start_tick queues a trigger, and one that goes down does not.
    state = PlatformState.new("t")
    state.replicas.get("workflow/eu").available = False
    _, obs, _ = run(
        tmp_path, FIXTURES / "noop", start=3, end=6, state=state, outages=[Outage("finance/us", 3, 5)]
    )
    assert [(r["t"], r["replica"], r["available"]) for r in of(obs, "outage")] == [
        (3, "finance/us", False),
        (3, "workflow/eu", True),
        (5, "finance/us", True),
    ]
    assert [(t, kinds) for t, kinds in invokes(obs)] == [
        (3, ["start", "replica_available"]),
        (5, ["replica_available", "tick"]),
    ]
    assert [
        t["replica"] for r in of(obs, "invoke") for t in r["triggers"] if t["kind"] == "replica_available"
    ] == [
        "workflow/eu",
        "finance/us",
    ]


def test_triggers_queued_in_a_snapshot_are_delivered_in_the_first_invocation(tmp_path):
    state = PlatformState.new("t")
    state.queued_triggers.update({"documents/us", "documents/eu"})
    _, obs, after = run(tmp_path, FIXTURES / "noop", start=1, end=3, state=state)
    assert of(obs, "invoke")[0]["triggers"] == [
        {"kind": "start"},
        {"kind": "replica_available", "replica": "documents/eu"},
        {"kind": "replica_available", "replica": "documents/us"},
    ]
    assert after.queued_triggers == set()


def test_default_limits_are_the_constants():
    assert Limits() == Limits(
        msg_limit=constants.MSG_LIMIT,
        invocation_cpu_s=constants.INVOCATION_CPU_S,
        scenario_cpu_s=constants.SCENARIO_CPU_S,
        scenario_wall_s=constants.SCENARIO_WALL_S,
        watchdog_s=constants.WATCHDOG_S,
    )
    assert (constants.MSG_LIMIT, constants.WATCHDOG_S) == (50_000, 60)


# --- outages ---------------------------------------------------------------------------------------------------


def test_replica_read_unavailable(tmp_path):
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            reply = query("replica.read", app="finance", region="eu", table="meta")
            other = query("replica.read", app="finance", region="us", table="meta")
            status = query("replica.status")["data"]["replicas"]
            fire("checkpoint.put", key=f"r/{msg['now']}", value=[reply.get("error"), other["ok"],
                 [s["available"] for s in status if s["replica"] == "finance/eu"]])
            done(msg)
        """,
    )
    result, _, _ = run(tmp_path, controller, end=11, outages=[Outage("finance/eu", 3, 8)])
    checkpoint = final(result).checkpoint
    assert checkpoint.get("r/5") == ["unavailable", True, [False]]
    assert checkpoint.get("r/10") == [None, True, [True]]


def test_unavailable_replica_command_returns_error_no_effect(tmp_path):
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            if msg["now"] in (5, 10):
                reply = command("replica.put_meta", app="finance", region="eu", key="k", value=str(msg["now"]))
                fire("checkpoint.put", key=f"r/{msg['now']}", value=[reply["ok"], reply.get("error")])
            done(msg)
        """,
    )
    result, obs, state = run(tmp_path, controller, end=11, outages=[Outage("finance/eu", 3, 8)])
    assert final(result).checkpoint.get("r/5") == [False, "unavailable"]
    assert state.replicas.get("finance/eu").read("meta") == [
        {"key": "k", "value": "10"}
    ]  # only the second applied
    cmds = [r for r in of(obs, "cmd") if r["op"] == "replica.put_meta"]
    assert [(r["t"], r["ok"], r["error"], r["chg"], r["replica"]) for r in cmds] == [
        (5, False, "unavailable", None, "finance/eu"),
        (10, True, None, 1, "finance/eu"),  # only an applied command takes a change number
    ]


def test_ack_record_emitted_on_applied_seq(tmp_path):
    # REP-2: one ack right after each applied put_meta of `applied_seq`; none for other keys or refusals.
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            if msg["now"] == 5:
                fire("replica.put_meta", app="documents", region="eu", key="applied_seq", value="41")
                fire("replica.put_meta", app="documents", region="eu", key="note", value="x")
                fire("replica.put_meta", app="finance", region="eu", key="applied_seq", value="42")
                fire("replica.put_meta", app="documents", region="us", key="applied_seq", value="43")
            done(msg)
        """,
    )
    _, obs, _ = run(tmp_path, controller, end=8, outages=[Outage("finance/eu", 3, 8)])
    acks = of(obs, "ack")
    assert [(r["t"], r["ack_id"], r["replica"], r["applied_seq"]) for r in acks] == [
        (5, 1, "documents/eu", "41"),
        (5, 2, "documents/us", "43"),
    ]
    for ack in acks:  # the ack follows the cmd that caused it
        before = obs[obs.index(ack) - 1]
        assert (before["k"], before["op"], before["replica"], before["args"]["value"]) == (
            "cmd", "replica.put_meta", ack["replica"], ack["applied_seq"],
        )  # fmt: skip


def test_cmd_records_number_only_applied_replica_commands(tmp_path):
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            if msg["now"] == 5:
                fire("log", level="warning", message="hello")
                fire("replica.put_meta", app="finance", region="eu", key="k", value="v")
                fire("checkpoint.put", key="a", value=1)
                fire("replica.put_meta", app="finance", region="eu", key="", value="v")
                fire("replica.delete_account", app="finance", region="eu", account_id="never-there")
            done(msg)
        """,
    )
    _, obs, _ = run(tmp_path, controller, end=8)
    assert [(r["n"], r["op"], r["replica"], r["chg"], r["ok"], r["error"]) for r in of(obs, "cmd")] == [
        (1, "log", None, None, True, None),
        (2, "replica.put_meta", "finance/eu", 1, True, None),
        (3, "checkpoint.put", None, None, True, None),
        (4, "replica.put_meta", "finance/eu", None, False, "invalid"),
        (5, "replica.delete_account", "finance/eu", 2, True, None),  # a no-op delete is still applied
    ]
    assert of(obs, "cmd")[0]["args"] == {"level": "warning", "message": "hello"}


# --- log, determinism, budgets --------------------------------------------------------------------------------


def test_run_is_deterministic(tmp_path):
    commits = [
        account(2, "a-one", "P-0001", deliver_at=(2, 4)),
        hr(3, "P-0001", deliver_at=(3,)),
        account(7, "a-two", "P-0002"),
        hr(11, "P-0002"),
    ]
    outages = [Outage("documents/us", 20, 23)]
    crashes = [Crash(12, "after_command:3")]
    workload = [request("R-000001", 9), request("R-000002", 14, account_id="a-two")]
    runs = []
    for name in ("one", "two"):
        result, obs, _ = run(
            tmp_path, FIXTURES / "writer", end=30, commits=commits, outages=outages, crashes=crashes,
            workload=workload, name=name,
        )  # fmt: skip
        runs.append(result)
    assert runs[0].obs_path.read_bytes() == runs[1].obs_path.read_bytes()
    assert runs[0].obs_path.stat().st_size > 1000
    dumps = []
    import sqlite3

    for result in runs:
        connection = sqlite3.connect(result.final_snapshot / "state.sqlite")
        dumps.append(list(connection.iterdump()))
        connection.close()
    assert dumps[0] == dumps[1]


def test_cpu_budget_exhaustion_stops_run(tmp_path):
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            end = time.process_time() + 1.0
            while time.process_time() < end:
                pass
            done(msg)
        """,
    )
    result, obs, _ = run(tmp_path, controller, end=30, limits=Limits(scenario_cpu_s=0.4))
    assert result.status == "budget_exhausted"
    assert ends(obs) == [(0, 1, "crash", "budget_cpu")]
    assert of(obs, "end")[-1]["t"] == 0 and obs[-1]["k"] == "end"
    assert result.stats["status"] == "budget_exhausted"
    assert (result.final_snapshot / "state.sqlite").exists()


def test_invocation_cpu_limit_is_a_crash_and_the_run_continues(tmp_path):
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            if msg["invocation"] == 1:
                end = time.process_time() + 1.5
                while time.process_time() < end:
                    pass
            done(msg)
        """,
    )
    result, obs, _ = run(tmp_path, controller, end=16, limits=Limits(invocation_cpu_s=1.0))
    assert ends(obs)[0] == (0, 1, "crash", "budget_cpu")
    assert [(t, status) for t, _, status, _ in ends(obs)[1:]] == [
        (3, "done"),
        (5, "done"),
        (10, "done"),
        (15, "done"),
    ]
    assert result.status == "completed"


def test_scenario_wall_budget_stops_run(tmp_path):
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            time.sleep(0.5)
            done(msg)
        """,
    )
    result, obs, _ = run(tmp_path, controller, end=30, limits=Limits(scenario_wall_s=1.0))
    assert result.status == "budget_exhausted"
    assert ends(obs)[-1][2:] == ("crash", "watchdog")
    assert len(ends(obs)) <= 2 and obs[-1]["k"] == "end"


# --- the observation log ------------------------------------------------------------------------------------


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _str(v):
    return isinstance(v, str)


def _nullable(check):
    return lambda v: v is None or check(v)


def _bool(v):
    return isinstance(v, bool)


def _any(_v):
    return True


VERSION = {"source": _str, "record_id": _str, "record_version": _is_int, "committed_at": _is_int,
           "effective_at": _is_int, "deleted": _bool, "body": lambda v: isinstance(v, dict)}  # fmt: skip

SHAPES = {
    "header": {
        "scenario_id": _str,
        "start_tick": _is_int,
        "end_tick": _is_int,
        "task_version": _str,
        "constants": lambda v: isinstance(v, dict) and len(v) == 17,
    },  # fmt: skip
    "init_version": VERSION,
    "init_row": {
        "replica": _str,
        "table": lambda v: v in ("accounts", "grants", "obo", "meta"),
        "row": lambda v: isinstance(v, dict),
    },  # fmt: skip
    "init_availability": {"replica": _str, "available": _bool},
    "init_business": {"app": _str, "key": lambda v: isinstance(v, list), "value": _any},
    "commit": {"t": _is_int, "seq": _is_int, **VERSION},
    "outage": {"t": _is_int, "replica": _str, "available": _bool},
    "invoke": {"t": _is_int, "invocation": _is_int, "triggers": lambda v: isinstance(v, list)},
    "deliver": {"t": _is_int, "invocation": _is_int, "seq": _is_int, "attempt": _is_int},
    "cmd": {
        "t": _is_int,
        "invocation": _is_int,
        "n": _is_int,
        "chg": _nullable(_is_int),
        "replica": _nullable(_str),
        "op": _nullable(_str),
        "args": _any,
        "ok": _bool,
        "error": _nullable(_str),
    },  # fmt: skip
    "end_invocation": {
        "t": _is_int,
        "invocation": _is_int,
        "status": lambda v: v in ("done", "crash"),
        "reason": lambda v: v
        in (None, "scheduled", "budget_messages", "budget_cpu", "watchdog", "exit", "protocol"),
    },  # fmt: skip
    "ack": {"t": _is_int, "ack_id": _is_int, "replica": _str, "applied_seq": _str},
    "restart": {"t": _is_int},
    "request": {
        "t": _is_int,
        "rid": _str,
        "region": _str,
        "account": _str,
        "action": _str,
        "resource": _str,
        "on_behalf_of": _nullable(_str),
        "params": lambda v: isinstance(v, dict),
        "origin": _str,
        "outcome": lambda v: v in ("allowed", "denied", "rejected", "deferred"),
    },  # fmt: skip
    "effect": {"t": _is_int, "rid": _str, "app": _str, "effect": _any},
    "end": {"t": _is_int},
}


class EffectHook(NullBusiness):
    """The default hook, plus an effect for every allowed request."""

    def execute(self, state, request, t):
        outcome, _ = super().execute(state, request, t)
        return outcome, ({"touched": request["resource"]} if outcome == "allowed" else None)


def test_observation_log_shapes(tmp_path):
    # Every record kind exactly as the Shared formats table says, from a run that produces all kinds.
    state = PlatformState.new("t")
    state.sources.commit(
        0, "hr", "P-0099",
        {"status": "active", "department_id": "D-X", "home_region": "eu", "kind": "employee", "display_name": "N"},
    )  # fmt: skip
    state.replicas.apply(
        "replica.put_account",
        {"app": "finance", "region": "eu", "account_id": "a-one", "subject_id": "P-0001", "enabled": True},
    )
    state.replicas.apply(
        "replica.put_grant",
        {"app": "finance", "region": "eu", "subject_id": "P-0001", "action": "finance.review",
         "resource_id": "FINANCE-S-01", "valid_from": 0, "valid_until": None},
    )  # fmt: skip
    state.business[("documents", business_key("revision", "DOCUMENTS-A-01"))] = 2
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            if msg["now"] == 5:
                fire("replica.put_meta", app="documents", region="eu", key="applied_seq", value="3")
                fire("log", level="info", message="m")
            done(msg)
        """,
    )
    workload = [
        request("R-000001", 2),
        request("R-000002", 3, account_id="a-none"),
        request("R-000003", 6),
    ]
    result, obs, _ = run(
        tmp_path, controller, end=16, state=state, commits=[hr(1, "P-0001", deliver_at=(1,))],
        outages=[Outage("finance/eu", 5, 7)], crashes=[Crash(10, "after_command:5")], workload=workload,
        business=EffectHook(state),
    )  # fmt: skip
    seen = set()
    for record in obs:
        kind = record["k"]
        shape = SHAPES[kind]
        assert set(record) == {"k", *shape}, record
        for field, check in shape.items():
            assert check(record[field]), (kind, field, record)
        seen.add(kind)
    assert seen == set(SHAPES)  # every kind occurred
    assert obs[0]["k"] == "header" and obs[-1] == {"k": "end", "t": 16}
    assert obs[0]["constants"]["WATCHDOG_S"] == 60 and obs[0]["task_version"] == "mfe-1.0"
    init_order = ["init_version", "init_row", "init_availability", "init_business"]
    init = [r["k"] for r in itertools.takewhile(lambda r: r["k"] in init_order, obs[1:])]
    assert init == sorted(init, key=init_order.index)  # versions, rows, availability, business
    assert init.count("init_availability") == 12 and init.count("init_version") == 1
    assert [r["replica"] for r in obs if r["k"] == "init_availability"] == list(REPLICAS)
    assert [(r["replica"], r["table"]) for r in of(obs, "init_row")] == [
        ("finance/eu", "accounts"),
        ("finance/eu", "grants"),
    ]
    assert of(obs, "init_business") == [
        {"k": "init_business", "app": "documents", "key": ["revision", "DOCUMENTS-A-01"], "value": 2}
    ]
    assert [(r["rid"], r["outcome"]) for r in of(obs, "request")] == [
        ("R-000001", "allowed"),
        ("R-000002", "denied"),
        ("R-000003", "deferred"),  # finance/eu is down at tick 6
    ]
    assert of(obs, "effect") == [{"k": "effect", "t": 2, "rid": "R-000001", "app": "finance",
                                  "effect": {"touched": "FINANCE-S-01"}}]  # fmt: skip
    assert kinds_at(obs, 2) == ["request", "effect"]


def test_init_business_records_and_inherited_steps(tmp_path):
    # BIZ-2: a snapshot's business rows are in the log, and workflow steps due at `start_tick` from a run
    # before the snapshot execute at `start_tick`, before that tick's own requests, in the stored order.
    state = PlatformState.new("t")
    state.replicas.apply(
        "replica.put_account",
        {"app": "finance", "region": "eu", "account_id": "a-svc-wf-runner", "subject_id": "S-wf-runner",
         "enabled": True},
    )  # fmt: skip
    state.replicas.apply(
        "replica.put_grant",
        {"app": "finance", "region": "eu", "subject_id": "P-0007", "action": "finance.create",
         "resource_id": "FINANCE-S-01", "valid_from": 0, "valid_until": None},
    )  # fmt: skip
    state.replicas.apply(
        "replica.put_obo",
        {"app": "finance", "region": "eu", "actor_id": "S-wf-runner", "principal_id": "P-0007",
         "action": "finance.create", "resource_id": "FINANCE-S-01", "valid_from": 0, "valid_until": None},
    )  # fmt: skip
    step = {"rid": "R-000001.s0", "tick": 100, "region": "eu", "account": "a-svc-wf-runner",
            "action": "finance.create", "resource": "FINANCE-S-01", "on_behalf_of": "P-0007",
            "params": {"record": "FR-R-000001"}, "origin": "workflow:R-000001"}  # fmt: skip
    denied = {**step, "rid": "R-000001.s1", "resource": "FINANCE-S-02"}
    state.business[("workflow", business_key("pending_steps"))] = [step, denied]
    state.business[("workflow", business_key("run", "R-000001"))] = {
        "tick": 99, "region": "eu", "owner": "P-0007", "outcomes": [],
    }  # fmt: skip
    state.business[("finance", business_key("finance_record", "FR-9"))] = {
        "resource": "FINANCE-S-01",
        "creator": "P",
    }
    state.tick = 99
    snapshot_dir = tmp_path / "snap"
    snapshot.save(state, snapshot_dir)
    loaded = snapshot.load(snapshot_dir, seed="t")

    result, obs, after = run(
        tmp_path, FIXTURES / "noop", start=100, end=103, state=loaded,
        workload=[request("R-000002", 100, account_id="a-none"), request("R-000003", 101, account_id="a-none")],
    )  # fmt: skip
    assert sorted((r["app"], tuple(r["key"])) for r in of(obs, "init_business")) == [
        ("finance", ("finance_record", "FR-9")),
        ("workflow", ("pending_steps",)),
        ("workflow", ("run", "R-000001")),
    ]
    requests = [(r["t"], r["rid"], r["origin"], r["outcome"]) for r in of(obs, "request")]
    assert requests == [
        (100, "R-000001.s0", "workflow:R-000001", "allowed"),
        (100, "R-000001.s1", "workflow:R-000001", "denied"),  # steps first, in stored order
        (100, "R-000002", "workload", "denied"),
        (101, "R-000003", "workload", "denied"),
    ]
    assert ("workflow", business_key("pending_steps")) not in after.business  # consumed


def test_steps_do_not_run_without_a_pending_steps_row(tmp_path):
    _, obs, _ = run(tmp_path, FIXTURES / "noop", end=3)
    assert of(obs, "request") == []


# --- the run as a whole ---------------------------------------------------------------------------------------


def test_run_scenario_continues_from_a_snapshot(tmp_path):
    # Invocation numbers, event numbers and pending deliveries continue across a snapshot (PROTO-2, EVT-1).
    first = Scenario("A", "chain", 0, 10, None, (hr(8, deliver_at=(12,)),), (), (), ())
    first_dir = tmp_path / "first"
    scenario_io.save(first, first_dir)
    result1 = run_scenario(first_dir, FIXTURES / "noop", tmp_path / "out1")
    mid = snapshot.load(result1.final_snapshot)
    assert (mid.tick, mid.next_invocation, mid.feed.next_seq) == (9, 3, 2)
    assert [(p["seq"], p["attempt"], p["deliver_at"]) for p in mid.feed.pending()] == [(1, 1, 12)]
    second_dir = tmp_path / "second"
    shutil.copytree(result1.final_snapshot, second_dir / "initial")
    second = Scenario("B", "chain", 10, 14, "initial", (hr(11, "P-0002", deliver_at=(11,)),), (), (), ())
    scenario_io.save(second, second_dir)
    result2 = run_scenario(second_dir, FIXTURES / "noop", tmp_path / "out2")
    obs = read_obs(result2.obs_path)
    assert [(r["t"], r["invocation"]) for r in of(obs, "invoke")] == [(10, 3), (11, 4), (12, 5)]
    assert invokes(obs)[0] == (10, ["start", "tick"])
    assert [(r["t"], r["seq"], r["attempt"]) for r in of(obs, "deliver")] == [(11, 2, 1), (12, 1, 1)]
    assert of(obs, "commit")[0]["seq"] == 2
    assert len(of(obs, "init_version")) == 1


def test_a_controller_directory_that_breaks_proto1_is_not_run(tmp_path):
    directory = tmp_path / "c"
    directory.mkdir()
    with pytest.raises(ControllerDirectoryError):
        run(tmp_path, directory, end=3)


def test_the_feed_seed_must_match_the_scenario(tmp_path):
    sc = Scenario("T", "scenario-seed", 0, 3, None)
    with pytest.raises(ValueError, match="seed"):
        Runtime(PlatformState.new("other"), sc, FIXTURES / "noop", tmp_path / "out")


def test_stats_are_written_beside_the_log_and_hold_the_timing(tmp_path):
    result, obs, _ = run(tmp_path, FIXTURES / "noop", end=11)
    stats = json.loads((tmp_path / "out" / "stats.json").read_text())
    assert stats == result.stats
    assert stats["status"] == "completed" and stats["invocations"] == 3
    assert stats["cpu_seconds"] >= 0 and stats["wall_seconds"] >= 0
    assert stats["isolation"]["applied"] is False
    assert not any("cpu" in json.dumps(r) or "wall" in json.dumps(r) for r in obs)  # never in the log


def test_stats_report_the_largest_invocation_budget_use(tmp_path):
    # Catches budget headroom that cannot be read back: calibration and the QA budget assertions need the
    # heaviest single invocation, not the totals. Tick 5 sends three commands and `done`; the others only `done`.
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            if msg["now"] == 5:
                for _ in range(3):
                    command("log", level="info", message="m")
            done(msg)
        """,
    )
    result, _, _ = run(tmp_path, controller, end=11)
    stats = json.loads((tmp_path / "out" / "stats.json").read_text())
    assert stats == result.stats
    assert stats["invocations"] == 3 and stats["messages"] == 6
    assert stats["max_invocation_messages"] == 4
    assert isinstance(stats["max_invocation_cpu_seconds"], float)
    assert 0 <= stats["max_invocation_cpu_seconds"] <= stats["cpu_seconds"] + 1.0


def test_stats_name_the_cpu_method(tmp_path):
    result, _, _ = run(tmp_path, FIXTURES / "noop", end=11)
    expected = {"Linux": "proc", "Darwin": "libproc"}.get(platform.system(), "wall")
    assert result.stats["cpu_method"] == expected
    assert json.loads((tmp_path / "out" / "stats.json").read_text())["cpu_method"] == expected


@pytest.mark.skipif(platform.system() != "Darwin", reason="the wall fallback is the non-Linux path")
def test_stats_say_wall_when_libproc_cannot_be_read(tmp_path, monkeypatch):
    monkeypatch.setattr("meridian.libproc.tree_cpu_seconds", lambda pid: None)
    result, _, _ = run(tmp_path, FIXTURES / "noop", end=11)
    assert result.stats["cpu_method"] == "wall"


@pytest.mark.skipif(platform.system() != "Darwin", reason="libproc is macOS only")
def test_a_sleeping_invocation_is_not_charged_wall_time_on_macos(tmp_path):
    # Catches the wall-clock fallback: a 1 s sleep is ~0 CPU, and under load the wait is far longer.
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            time.sleep(1.0)
            done(msg)
        """,
    )
    result, _, _ = run(tmp_path, controller, end=2)
    assert result.stats["invocations"] >= 1
    assert result.stats["max_invocation_cpu_seconds"] < 0.3
    assert result.stats["cpu_seconds"] < 0.6


@pytest.mark.skipif(platform.system() != "Darwin", reason="libproc is macOS only")
def test_a_busy_invocation_is_charged_its_cpu_on_macos(tmp_path):
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            if msg["invocation"] == 1:
                end = time.process_time() + 0.3
                while time.process_time() < end:
                    pass
            done(msg)
        """,
    )
    result, _, _ = run(tmp_path, controller, end=11)
    assert 0.25 <= result.stats["max_invocation_cpu_seconds"] <= 0.9


def test_files_a_controller_leaves_in_home_are_gone_after_a_crash(tmp_path):
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            path = os.path.join(os.environ["HOME"], "leftover")
            fire("checkpoint.put", key=f"home/{msg['invocation']}", value=[os.environ["HOME"], os.path.exists(path)])
            open(path, "w").write("x")
            done(msg)
        """,
    )
    result, _, _ = run(tmp_path, controller, end=11, crashes=[Crash(5, "after_command:1")])
    checkpoint = final(result).checkpoint
    homes = {n: checkpoint.get(f"home/{n}") for n in (1, 2, 3, 4)}
    assert homes[1][1] is False and homes[2][1] is True  # the same process keeps its HOME between invocations
    assert homes[3][1] is False and homes[3][0] != homes[1][0]  # after the kill: a fresh, empty HOME
    assert not os.path.exists(homes[1][0]) and not os.path.exists(homes[3][0])


@pytest.mark.skipif(not IS_ROOT_LINUX, reason="needs root on Linux; Task 21 runs it in Docker")
def test_per_kill_cleanup(tmp_path):
    # PROTO-1: after a kill, files the controller's user owns under /tmp and in HOME are gone.
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            open("/tmp/meridian-leftover-%d" % msg["invocation"], "w").write("x")
            open(os.path.join(os.environ["HOME"], "left"), "w").write("x")
            fire("checkpoint.put", key=f"seen/{msg['invocation']}",
                 value=[os.path.exists("/tmp/meridian-leftover-1"), os.getuid(), os.environ["HOME"],
                        os.path.exists(os.path.join(os.environ["HOME"], "left")), os.getcwd()])
            done(msg)
        """,
    )
    for path in (tmp_path, tmp_path / "c"):
        os.chmod(path, 0o755)
    scenario = Scenario("T", "t", 0, 11, None, (), (), (Crash(0, "after_command:1"),), ())
    result = Runtime(
        PlatformState.new("t"), scenario, controller, tmp_path / "iso", isolation=IsolationConfig.candidate()
    ).run()
    checkpoint = final(result).checkpoint
    assert checkpoint.get("seen/2")[0] is False  # written by invocation 1's process, deleted by the kill
    assert checkpoint.get("seen/2")[1] != 0  # and the controller is not root
    assert checkpoint.get("seen/2")[3] is False  # nor does the new process find the old HOME's file
    assert checkpoint.get("seen/2")[2] != checkpoint.get("seen/1")[2]
    assert not os.path.exists("/tmp/meridian-leftover-1")
    assert not os.path.exists(checkpoint.get("seen/1")[2])  # the old HOME is deleted
    assert not os.path.exists(checkpoint.get("seen/2")[4])  # and so is the read-only copy of the controller
    assert result.stats["isolation"]["applied"] is True
    assert result.stats["isolation"]["network"] == "isolated"
    assert result.stats["isolation"]["namespaces"] == "isolated"


SURVIVOR = """
def handle(msg):
    if msg["invocation"] == 1:
        import ctypes, signal
        if os.fork() == 0:
            os.setsid()
            if os.fork() == 0:
                ctypes.CDLL(None).prctl(4, 0)  # PR_SET_DUMPABLE 0: /proc/<pid> becomes root-owned
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                while True:
                    with open("/tmp/survivor-beat", "w") as handle:
                        handle.write(str(time.time()))
                    time.sleep(0.1)
            os._exit(0)
        time.sleep(0.5)  # let the grandchild start beating
    fire("checkpoint.put", key=f"beat/{msg['invocation']}", value=os.path.exists("/tmp/survivor-beat"))
    done(msg)
"""


def candidate_processes():
    import pwd

    uid = pwd.getpwnam("candidate").pw_uid
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            fields = dict(line.split(":", 1) for line in open(f"/proc/{name}/status").read().splitlines())
        except OSError:
            continue
        if str(uid) in fields["Uid"].split():
            found.append(int(name))
    return found


@pytest.mark.skipif(not IS_ROOT_LINUX, reason="needs root on Linux; Task 21 runs it in Docker")
def test_a_non_dumpable_setsid_grandchild_does_not_survive_a_kill(tmp_path):
    # Catches a kill that leaves a hidden process: /proc/<pid> of a non-dumpable process belongs to root, so
    # a sweep keyed on that owner misses it and the survivor carries state to the restarted controller.
    controller = write_controller(tmp_path / "c", SURVIVOR)
    for path in (tmp_path, tmp_path / "c"):
        os.chmod(path, 0o755)
    scenario = Scenario("T", "t", 0, 11, None, (), (), (Crash(0, "after_command:1"),), ())
    result = Runtime(
        PlatformState.new("t"), scenario, controller, tmp_path / "iso", isolation=IsolationConfig.candidate()
    ).run()
    assert final(result).checkpoint.get("beat/2") is False  # the second process finds no trace of the first
    assert candidate_processes() == []
    assert not os.path.exists("/tmp/survivor-beat")
    time.sleep(0.4)
    assert not os.path.exists("/tmp/survivor-beat")  # nobody is still rewriting it


# --- isolation fails closed -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "config",
    [
        IsolationConfig.candidate(),
        IsolationConfig(user="candidate"),
        IsolationConfig(unshare_net=True),
        IsolationConfig(rlimits=True),
    ],
)
def test_requested_isolation_that_cannot_apply_refuses_the_run(tmp_path, monkeypatch, config):
    # Catches the fail-open path: without root on Linux the controller ran as the verifier's own user and
    # could read the private answers. The refusal comes before anything runs or is written.
    monkeypatch.setattr(isolation, "_is_root_on_linux", lambda: False)
    scenario = Scenario("T", "t", 0, 11, None, (), (), (), ())
    with pytest.raises(IsolationError, match="cannot be applied"):
        Runtime(PlatformState.new("t"), scenario, FIXTURES / "noop", tmp_path / "out", isolation=config)
    assert not (tmp_path / "out").exists()


def test_run_scenario_refuses_requested_isolation_that_cannot_apply(tmp_path, monkeypatch):
    monkeypatch.setattr(isolation, "_is_root_on_linux", lambda: False)
    scenario_io.save(Scenario("T", "t", 0, 11, None, (), (), (), ()), tmp_path / "sc")
    with pytest.raises(IsolationError, match="cannot be applied"):
        run_scenario(tmp_path / "sc", FIXTURES / "noop", tmp_path / "out", IsolationConfig.candidate())


def test_isolation_none_stays_the_explicit_development_choice(tmp_path, monkeypatch):
    monkeypatch.setattr(isolation, "_is_root_on_linux", lambda: False)
    result, _, _ = run(tmp_path, FIXTURES / "noop", end=6)
    assert result.stats["isolation"]["applied"] is False


class FakeProbe:
    """Stands in for `probe_tools`: records when it ran and returns a probe that changes nothing."""

    def __init__(self, out_dir):
        self.calls = []
        self.out_dir = out_dir
        self.log_open_at_call = []

    def __call__(self, config):
        self.calls.append(config)
        self.log_open_at_call.append((self.out_dir / "observation.jsonl").exists())
        return ToolProbe(None, None, True, False)


def test_tools_are_probed_once_before_the_run_and_not_on_the_candidates_clock(tmp_path, monkeypatch):
    # Catches a probe that runs after the wall clock starts (charging the candidate's watchdog) or again on
    # every restart.
    monkeypatch.setattr(isolation, "_is_root_on_linux", lambda: True)
    probe = FakeProbe(tmp_path / "out")
    monkeypatch.setattr(isolation, "probe_tools", probe)
    config = IsolationConfig(user="candidate")
    scenario = Scenario("T", "t", 0, 16, None, (), (), (Crash(5, "after_command:1"),), ())
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            fire("checkpoint.put", key=f"k/{msg['invocation']}", value=1)
            done(msg)
        """,
    )
    result = Runtime(PlatformState.new("t"), scenario, controller, tmp_path / "out", isolation=config).run()
    assert len(probe.calls) == 1  # one probe for the run, a restart included
    assert probe.log_open_at_call == [False]  # before the run starts, so nothing is charged to a budget
    assert result.stats["invocations"] >= 4
    assert result.stats["wall_seconds_in_invocations"] < result.stats["wall_seconds"] + 1e-6


def test_a_failed_probe_refuses_the_run_before_the_log_is_opened(tmp_path, monkeypatch):
    monkeypatch.setattr(isolation, "_is_root_on_linux", lambda: True)

    def broken(config):
        raise IsolationError("unshare cannot create the namespaces")

    monkeypatch.setattr(isolation, "probe_tools", broken)
    scenario = Scenario("T", "t", 0, 11, None, (), (), (), ())
    runtime = Runtime(
        PlatformState.new("t"), scenario, FIXTURES / "noop", tmp_path / "out",
        isolation=IsolationConfig(user="candidate"),
    )  # fmt: skip
    with pytest.raises(IsolationError, match="namespaces"):
        runtime.run()
    assert not (tmp_path / "out" / "observation.jsonl").exists()


# --- one read-only copy of the controller per run -----------------------------------------------------------------


def pretend_privileged(monkeypatch, uid):
    """Run the privileged code paths without root: the host looks like root on Linux, the probe returns
    `uid` for the candidate, and the command is the plain interpreter (no `setpriv`, no `chown`)."""
    monkeypatch.setattr(isolation, "_is_root_on_linux", lambda: True)
    monkeypatch.setattr(isolation, "probe_tools", lambda config: ToolProbe(uid, uid, True))
    monkeypatch.setattr(
        isolation, "build_command", lambda python, *, uid, gid, unshare: [python, "-u", "main.py"]
    )
    monkeypatch.setattr(os, "chown", lambda *args, **kwargs: None)


def test_the_controller_is_copied_once_per_run_and_reused_across_restarts(tmp_path, monkeypatch):
    # Catches a copy rebuilt from the source at every restart (a channel across restarts if the candidate can
    # write the source, and a racy walk by root while a candidate process lives), and a different working
    # directory per start.
    pretend_privileged(monkeypatch, uid=os.getuid() + 1)
    copies = []
    real_copy = isolation.copy_controller_tree

    def counting_copy(source, target):
        copies.append((source, target))
        real_copy(source, target)

    monkeypatch.setattr(isolation, "copy_controller_tree", counting_copy)
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            fire("checkpoint.put", key=f"cwd/{msg['invocation']}", value=os.getcwd())
            done(msg)
        """,
    )
    scenario = Scenario(
        "T", "t", 0, 21, None, (), (), (Crash(5, "after_command:1"), Crash(12, "after_command:1")), ()
    )
    result = Runtime(
        PlatformState.new("t"), scenario, controller, tmp_path / "out", isolation=IsolationConfig(user="candidate")
    ).run()  # fmt: skip
    assert result.stats["crashes"] == {"scheduled": 2}  # three controller processes served the run
    assert len(copies) == 1
    assert copies[0][0] == str(controller)
    cwds = {value for key, value in final(result).checkpoint.items() if key.startswith("cwd/")}
    assert cwds == {os.path.realpath(os.path.join(copies[0][1]))}
    assert not os.path.exists(os.path.dirname(copies[0][1]))  # deleted at the end of the run


def test_the_copy_is_made_before_the_first_candidate_process_and_removed_after_a_failed_run(
    tmp_path, monkeypatch
):
    pretend_privileged(monkeypatch, uid=os.getuid() + 1)
    seen = []
    real_copy = isolation.copy_controller_tree

    def copy(source, target):
        seen.append(("copy", (tmp_path / "out" / "observation.jsonl").exists()))
        real_copy(source, target)
        seen.append(target)

    monkeypatch.setattr(isolation, "copy_controller_tree", copy)
    monkeypatch.setattr(
        isolation, "kill_uid_processes", lambda uid, *args, **kwargs: False
    )  # a survivor stops the run
    scenario = Scenario("T", "t", 0, 11, None, (), (), (), ())
    runtime = Runtime(
        PlatformState.new("t"), scenario, FIXTURES / "noop", tmp_path / "out",
        isolation=IsolationConfig(user="candidate"),
    )  # fmt: skip
    with pytest.raises(IsolationError, match="survive"):
        runtime.run()
    assert seen[0] == ("copy", False)  # before the log is opened, so before any controller exists
    assert not os.path.exists(os.path.dirname(seen[1]))  # the failed run still removes the copy


def test_a_source_the_candidate_can_write_is_refused_before_anything_runs(tmp_path, monkeypatch):
    # Catches a controller that writes into its source directory in one invocation and finds the change in
    # the next start's copy [PROTO-1: no state across restarts].
    controller = write_controller(tmp_path / "c", "def handle(msg):\n    done(msg)\n")
    os.chmod(controller / "main.py", 0o666)
    pretend_privileged(monkeypatch, uid=os.getuid() + 1)
    scenario = Scenario("T", "t", 0, 11, None, (), (), (), ())
    runtime = Runtime(
        PlatformState.new("t"), scenario, controller, tmp_path / "out", isolation=IsolationConfig(user="candidate")
    )  # fmt: skip
    with pytest.raises(IsolationError, match="writable"):
        runtime.run()
    assert not (tmp_path / "out").exists()


def test_a_source_entry_owned_by_the_candidate_is_refused_before_anything_runs(tmp_path, monkeypatch):
    controller = write_controller(tmp_path / "c", "def handle(msg):\n    done(msg)\n")
    pretend_privileged(monkeypatch, uid=os.getuid())  # as if the candidate owned the files
    scenario = Scenario("T", "t", 0, 11, None, (), (), (), ())
    runtime = Runtime(
        PlatformState.new("t"), scenario, controller, tmp_path / "out", isolation=IsolationConfig(user="candidate")
    )  # fmt: skip
    with pytest.raises(IsolationError, match="owned by"):
        runtime.run()
    assert not (tmp_path / "out").exists()


@pytest.mark.skipif(not IS_ROOT_LINUX, reason="needs root on Linux; Task 21 runs it in Docker")
def test_a_controller_cannot_carry_state_through_the_source_directory(tmp_path):
    # Catches state surviving a restart through the original path: invocation 1 appends to <source>/main.py
    # and writes a sibling file where the controller was loaded from; invocation 2 must see neither.
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            if msg["invocation"] == 1:
                for action in (lambda: open("@SRC@/main.py", "a").write("# x"),
                               lambda: open("@SRC@/sibling", "w").write("x")):
                    try:
                        action()
                    except OSError:
                        pass
            fire("checkpoint.put", key=f"seen/{msg['invocation']}",
                 value=[os.path.exists("@SRC@/sibling"), open(os.getcwd() + "/main.py").read().endswith("# x"),
                        os.path.exists(os.getcwd() + "/sibling")])
            done(msg)
        """,
        SRC=tmp_path / "c",
    )
    for path in (tmp_path, tmp_path / "c"):
        os.chmod(path, 0o755)
    scenario = Scenario("T", "t", 0, 11, None, (), (), (Crash(0, "after_command:1"),), ())
    result = Runtime(
        PlatformState.new("t"), scenario, controller, tmp_path / "iso", isolation=IsolationConfig.candidate()
    ).run()
    assert final(result).checkpoint.get("seen/2") == [False, False, False]
    assert not (tmp_path / "c" / "sibling").exists()
    assert not (tmp_path / "c" / "main.py").read_text().endswith("# x")


# --- CPU limits as scenario-level exhaustion --------------------------------------------------------------------


BURN_UNDER_OWN_LIMIT = """
def handle(msg):
    if msg["invocation"] == 1:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (@SOFT@, @HARD@))
        while True:
            pass
    done(msg)
"""


def test_sigxcpu_with_the_scenario_budget_spent_ends_the_run_as_scenario_budget_exhaustion(tmp_path):
    # Catches RLIMIT_CPU (set to the scenario budget left) being classified as a one-invocation crash, which
    # would let the run restart and burn the whole budget again. Here the 2 s limit is within 1 s of the
    # 2.5 s scenario budget, which is the evidence classify_exit asks for.
    controller = write_controller(tmp_path / "c", BURN_UNDER_OWN_LIMIT, SOFT="2", HARD="30")
    limits = Limits(scenario_cpu_s=2.5, invocation_cpu_s=50.0, watchdog_s=60.0)
    result, obs, _ = run(tmp_path, controller, end=40, limits=limits)
    assert result.status == "budget_exhausted"
    assert ends(obs) == [(0, 1, "crash", "budget_cpu")]
    assert result.stats["crashes"] == {"budget_cpu": 1}
    assert of(obs, "end")[0]["t"] == 0


def test_sigxcpu_from_a_limit_the_controller_lowered_itself_is_an_ordinary_exit(tmp_path):
    # Catches any SIGXCPU becoming a scenario-level budget_cpu: a controller that lowers its own RLIMIT_CPU
    # to 1 s would end the whole run after 1 s of CPU out of 50, instead of crashing once and restarting.
    controller = write_controller(tmp_path / "c", BURN_UNDER_OWN_LIMIT, SOFT="1", HARD="30")
    limits = Limits(scenario_cpu_s=50.0, invocation_cpu_s=50.0, watchdog_s=60.0)
    result, obs, _ = run(tmp_path, controller, end=11, limits=limits)
    assert result.status == "completed"
    assert ends(obs)[0] == (0, 1, "crash", "exit")
    assert result.stats["crashes"] == {"exit": 1}


def test_a_controller_that_closes_its_output_but_stays_alive_is_reported_as_exit(tmp_path):
    # PROTO-6: `exit` is "the process exited, or closed its standard output". Pins the documented behavior.
    controller = write_controller(
        tmp_path / "c",
        """
        def handle(msg):
            if msg["invocation"] == 1:
                os.close(1)
                time.sleep(30)
            done(msg)
        """,
    )
    limits = Limits(watchdog_s=20.0)
    result, obs, _ = run(tmp_path, controller, end=11, limits=limits)
    assert ends(obs)[0] == (0, 1, "crash", "exit")
    assert result.status == "completed"


def test_classify_exit_needs_cpu_evidence_for_a_scenario_level_xcpu():
    from meridian.runtime import classify_exit

    xcpu, kill = -signal.SIGXCPU, -signal.SIGKILL
    assert classify_exit(xcpu, cpu_prior=100.0, cpu=19.0, scenario_cpu_s=120.0) == ("budget_cpu", True)
    assert classify_exit(xcpu, cpu_prior=0.0, cpu=121.0, scenario_cpu_s=120.0) == ("budget_cpu", True)
    # Within the 1 s slack of the budget, and not below it: a lowered limit or an unapplied one is an exit.
    assert classify_exit(xcpu, cpu_prior=100.0, cpu=18.9, scenario_cpu_s=120.0) == ("exit", False)
    assert classify_exit(xcpu, cpu_prior=0.0, cpu=1.0, scenario_cpu_s=120.0) == ("exit", False)
    # A controller that catches SIGXCPU is killed at the hard limit: the same budget, when it is exceeded.
    assert classify_exit(kill, cpu_prior=100.0, cpu=21.0, scenario_cpu_s=120.0) == ("budget_cpu", True)
    assert classify_exit(kill, cpu_prior=0.0, cpu=1.0, scenario_cpu_s=120.0) == ("exit", False)
    assert classify_exit(3, cpu_prior=119.0, cpu=5.0, scenario_cpu_s=120.0) == ("exit", False)
    assert classify_exit(None, cpu_prior=0.0, cpu=0.0, scenario_cpu_s=120.0) == ("exit", False)


# --- the business hook --------------------------------------------------------------------------------------


class ScriptedBusiness:
    """A hook that returns scripted steps and records what the runtime asks."""

    def __init__(self, steps=None, outcome="rejected"):
        self.steps = steps or {}
        self.outcome = outcome
        self.calls = []
        self.step_ticks = []

    def scheduled_steps(self, t):
        self.step_ticks.append(t)
        return self.steps.get(t, [])

    def execute(self, state, request, t):
        self.calls.append((t, request["rid"], request["origin"]))
        return self.outcome, {"seen": request["rid"]}


def test_hook_gets_every_request_steps_first_and_its_outcome_and_effect_are_logged(tmp_path):
    step = {"rid": "R-000009.s0", "tick": 4, "region": "us", "account": "a-svc-wf-runner",
            "action": "documents.modify", "resource": "DOCUMENTS-A-01", "on_behalf_of": "P-0001",
            "params": {"k": "v"}, "origin": "workflow:R-000009"}  # fmt: skip
    hook = ScriptedBusiness({4: [step]})
    workload = [request("R-000001", 4, action="documents.read", resource="DOCUMENTS-A-01", params={"p": 1})]
    _, obs, _ = run(tmp_path, FIXTURES / "noop", end=6, workload=workload, business=hook)
    assert hook.step_ticks == [0, 1, 2, 3, 4, 5]  # asked every business phase
    assert hook.calls == [(4, "R-000009.s0", "workflow:R-000009"), (4, "R-000001", "workload")]
    assert [(r["rid"], r["outcome"], r["origin"], r["params"]) for r in of(obs, "request")] == [
        ("R-000009.s0", "rejected", "workflow:R-000009", {"k": "v"}),
        ("R-000001", "rejected", "workload", {"p": 1}),
    ]
    assert [(r["rid"], r["app"], r["effect"]) for r in of(obs, "effect")] == [
        ("R-000009.s0", "documents", {"seen": "R-000009.s0"}),
        ("R-000001", "documents", {"seen": "R-000001"}),
    ]


def test_hook_with_an_unknown_outcome_is_refused(tmp_path):
    with pytest.raises(ValueError, match="outcome"):
        run(
            tmp_path,
            FIXTURES / "noop",
            end=6,
            workload=[request("R-000001", 2)],
            business=ScriptedBusiness(outcome="maybe"),
        )
