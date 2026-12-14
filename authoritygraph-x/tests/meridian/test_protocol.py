"""The controller protocol [PROTO-2 to PROTO-5]: line parsing, error replies, query and command semantics."""

import json

import pytest

from meridian import protocol
from meridian.constants import ACTIONS, REPLICAS, SOURCES
from meridian.protocol import ProtocolViolation, execute_command, parse_message, run_query
from meridian.state import PlatformState


def line(obj) -> bytes:
    return json.dumps(obj).encode()


# --- strict line parsing and the protocol crash rules --------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        b"\xff\xfe{}",  # not UTF-8
        b'{"op":"done","invocation":1}\xc3',  # truncated multi-byte sequence
        b"",  # empty line is not JSON
        b"   \t",  # whitespace only
        b"garbage",
        b"{",
        b'{"op":"done","invocation":1} trailing',
        b'{"op":"query","id":NaN}',
        b'{"op":"query","id":1,"q":{"x":Infinity}}',
        b'{"op":"query","id":1,"q":{"x":-Infinity}}',
        b'{"op":"query","id":1,"q":{"x":1e999}}',
        b"\xef\xbb\xbf" + b'{"op":"done","invocation":1}',  # BOM
        b"[" * 200_000,  # nesting deep enough to exhaust the parser
        b"[1,2]",
        b'"done"',
        b"7",
        b"null",
        b"true",
        b'{"invocation":1}',  # no op
        b'{"op":5}',
        b'{"op":["done"]}',
        b'{"op":"invoke","invocation":1}',  # platform-to-controller op
        b'{"op":"result","id":1}',
        b'{"op":"Done","invocation":1}',
        b'{"op":"query"}',  # no id
        b'{"op":"command","c":{}}',
        b'{"op":"query","id":1.0}',  # a fraction is not an integer
        b'{"op":"query","id":1e2}',  # nor is an exponent
        b'{"op":"command","id":"1"}',
        b'{"op":"query","id":true}',
        b'{"op":"query","id":false}',
        b'{"op":"query","id":null}',
        b'{"op":"query","id":[1]}',
        b'{"op":"done"}',
        b'{"op":"done","invocation":2}',  # not the open invocation
        b'{"op":"done","invocation":1.0}',
        b'{"op":"done","invocation":"1"}',
        b'{"op":"done","invocation":true}',
        b'{"op":"done","invocation":null}',
    ],
)
def test_protocol_violations_are_rejected_by_the_parser(raw):
    # Catches a malformed line being accepted: each is a protocol crash under PROTO-2 rules 1 to 5.
    with pytest.raises(ProtocolViolation):
        parse_message(raw, 1)


@pytest.mark.parametrize(
    "obj",
    [
        {"op": "query", "id": 0},
        {"op": "query", "id": -5, "q": 7, "extra": [1, 2]},  # unknown outer keys are ignored
        {"op": "command", "id": 12345678901234567890123},
        {"op": "command", "id": 3, "c": None},
        {"op": "done", "invocation": 1, "x": 1},
    ],
)
def test_valid_envelopes_pass_even_with_bad_payloads(obj):
    # A bad `q` or `c` is an error reply, never a crash.
    assert parse_message(line(obj), 1) == obj


def test_duplicate_keys_last_one_wins():
    assert parse_message(b'{"op":"done","invocation":2,"invocation":1}', 1)["invocation"] == 1
    assert parse_message(b'{"op":"done","op":"query","id":4}', 1)["op"] == "query"


def test_surrogate_escapes_and_whitespace_are_legal():
    assert parse_message(b' \t{"op":"query","id":1,"q":{"op":"x\\ud800"}}\r', 1)["q"]["op"] == "x\ud800"


def test_a_done_needs_an_open_invocation_number():
    with pytest.raises(ProtocolViolation):
        parse_message(b'{"op":"done","invocation":1}', None)


# --- queries -------------------------------------------------------------------------------------------------


def rich_state() -> PlatformState:
    state = PlatformState.new("proto")
    for tick, record_id, status, effective_at in [(2, "P-0001", "active", None), (3, "P-0001", "terminated", 50),
                                                  (4, "P-0002", "active", None)]:  # fmt: skip
        state.sources.commit(
            tick,
            "hr",
            record_id,
            {
                "status": status,
                "department_id": "D-X",
                "home_region": "eu",
                "kind": "employee",
                "display_name": "N",
            },
            effective_at=effective_at,
        )
    state.sources.commit(5, "hr", "P-0002", {}, deleted=True)
    state.checkpoint.put("b", 2)
    state.checkpoint.put("a/x", {"k": [1]})
    state.checkpoint.put("a/n", None)
    return state


def q(op, **args):
    return {"op": op, "args": args}


def test_sources_get_and_list_follow_src1_at_now():
    state = rich_state()
    assert (
        run_query(state, 4, q("sources.get", source="hr", record_id="P-0001"))[1]["record"]["status"]
        == "active"
    )
    assert (
        run_query(state, 60, q("sources.get", source="hr", record_id="P-0001"))[1]["record"]["status"]
        == "terminated"
    )
    assert run_query(state, 4, q("sources.get", source="hr", record_id="P-0099")) == (True, {"record": None})
    ok, data = run_query(state, 4, q("sources.list", source="hr"))
    assert ok and [r["record_id"] for r in data["records"]] == ["P-0001", "P-0002"]
    ok, data = run_query(state, 5, q("sources.list", source="hr"))
    assert [r["record_id"] for r in data["records"]] == ["P-0001"]  # P-0002 is deleted at 5
    assert run_query(state, 5, q("sources.list", source="accounts")) == (True, {"records": []})


def test_sources_history_includes_future_dated_versions_and_hides_later_commits():
    state = rich_state()
    ok, data = run_query(state, 3, q("sources.history", source="hr", record_id="P-0001"))
    assert ok and [(v["record_version"], v["effective_at"], v["deleted"]) for v in data["versions"]] == [
        (1, 2, False),
        (2, 50, False),  # future-dated, visible from its commit
    ]
    assert data["versions"][1]["status"] == "terminated" and data["versions"][1]["committed_at"] == 3
    ok, data = run_query(state, 2, q("sources.history", source="hr", record_id="P-0001"))
    assert [v["record_version"] for v in data["versions"]] == [1]  # version 2 is committed at 3
    ok, data = run_query(state, 9, q("sources.history", source="hr", record_id="P-0002"))
    assert data["versions"][-1] == {
        "record_id": "P-0002", "record_version": 2, "committed_at": 5, "effective_at": 5, "deleted": True,
    }  # fmt: skip
    assert run_query(state, 9, q("sources.history", source="hr", record_id="nope")) == (
        True,
        {"versions": []},
    )


def test_replica_read_status_and_catalog():
    state = rich_state()
    state.replicas.apply("replica.put_meta", {"app": "finance", "region": "eu", "key": "k", "value": "v"})
    assert run_query(state, 0, q("replica.read", app="finance", region="eu", table="meta")) == (
        True,
        {"rows": [{"key": "k", "value": "v"}]},
    )
    assert run_query(state, 0, q("replica.read", app="finance", region="us", table="grants")) == (
        True,
        {"rows": []},
    )
    ok, data = run_query(state, 0, {"op": "replica.status"})
    assert ok and [r["replica"] for r in data["replicas"]] == list(REPLICAS) and len(REPLICAS) == 12
    assert data["replicas"][0] == {
        "replica": "documents/apac",
        "app": "documents",
        "region": "apac",
        "available": True,
    }
    ok, data = run_query(state, 0, {"op": "catalog.actions"})
    assert data == {
        "actions": {app: list(actions) for app, actions in ACTIONS.items()},
        "regions": ["eu", "us", "apac"],
        "replicas": list(REPLICAS),
    }


def test_replica_read_during_an_outage_is_unavailable_but_status_still_answers():
    state = rich_state()
    state.replicas.get("finance/eu").available = False
    assert run_query(state, 0, q("replica.read", app="finance", region="eu", table="meta")) == (
        False,
        "unavailable",
    )
    ok, data = run_query(state, 0, {"op": "replica.status"})
    assert [r["available"] for r in data["replicas"] if r["replica"] == "finance/eu"] == [False]
    # an argument error is reported before availability
    assert run_query(state, 0, q("replica.read", app="finance", region="eu", table="nope")) == (
        False,
        "invalid",
    )


def test_checkpoint_queries():
    state = rich_state()
    assert run_query(state, 0, q("checkpoint.get", key="b")) == (True, {"exists": True, "value": 2})
    assert run_query(state, 0, q("checkpoint.get", key="a/n")) == (True, {"exists": True, "value": None})
    assert run_query(state, 0, q("checkpoint.get", key="zz")) == (True, {"exists": False, "value": None})
    assert run_query(state, 0, q("checkpoint.list", prefix="a/")) == (
        True,
        {"items": [["a/n", None], ["a/x", {"k": [1]}]]},
    )
    ok, data = run_query(state, 0, q("checkpoint.list", prefix=""))
    assert [k for k, _ in data["items"]] == ["a/n", "a/x", "b"]


@pytest.mark.parametrize(
    ("query", "error"),
    [
        (None, "invalid"),
        ("sources.get", "invalid"),
        ([], "invalid"),
        ({}, "invalid"),
        ({"op": 3}, "invalid"),
        ({"op": "sources.nope"}, "unknown_query"),
        ({"op": "Sources.get", "args": {}}, "unknown_query"),
        ({"op": "replica.put_meta", "args": {}}, "unknown_query"),  # a command is no query
        ({"op": "sources.get"}, "invalid"),  # args absent means {}, and `source` is missing
        ({"op": "sources.get", "args": []}, "invalid"),
        ({"op": "sources.get", "args": None}, "invalid"),
        (q("sources.get", source="hr"), "invalid"),  # lacks record_id
        (q("sources.get", source="hr", record_id="P-1", extra=1), "invalid"),  # unlisted argument
        (q("sources.get", source="payroll", record_id="P-1"), "invalid"),  # outside the allowed values
        (q("sources.get", source="hr", record_id=5), "invalid"),
        (q("sources.list", source=["hr"]), "invalid"),
        (q("replica.read", app="finance", region="eu", table="rows"), "invalid"),
        (q("replica.read", app="Finance", region="eu", table="meta"), "invalid"),
        (q("replica.read", app="finance", region="mars", table="meta"), "invalid"),
        (q("checkpoint.get", key=3), "invalid"),
        (q("checkpoint.list", prefix=None), "invalid"),
        (q("replica.status", app="x"), "invalid"),  # takes no arguments
        (q("catalog.actions", x=1), "invalid"),
    ],
)
def test_malformed_queries_get_the_error_of_the_first_failed_check(query, error):
    # Catches a wrong error name or order (PROTO-2): `invalid`, then `unknown_query`, then `invalid` arguments.
    assert run_query(rich_state(), 0, query) == (False, error)


def test_every_source_name_is_accepted():
    for source in SOURCES:
        assert run_query(rich_state(), 0, q("sources.list", source=source))[0]


# --- commands ------------------------------------------------------------------------------------------------


def command(op, **args):
    return {"op": op, "args": args}


META = {"app": "finance", "region": "eu", "key": "k", "value": "v"}


def test_a_replica_command_is_applied_and_numbered():
    state = PlatformState.new("c")
    out = execute_command(state, command("replica.put_meta", **META))
    assert (out.ok, out.error, out.replica, out.chg) == (True, None, "finance/eu", 1)
    assert state.replicas.get("finance/eu").read("meta") == [{"key": "k", "value": "v"}]
    out = execute_command(state, command("replica.put_meta", **{**META, "key": "applied_seq", "value": "41"}))
    assert (out.chg, out.applied_seq) == (2, "41")
    assert state.next_chg == 3


def test_refused_commands_are_not_numbered_and_have_no_effect():
    state = PlatformState.new("c")
    state.replicas.get("finance/eu").available = False
    out = execute_command(state, command("replica.put_meta", **{**META, "key": "applied_seq"}))
    assert (out.ok, out.error, out.chg, out.applied_seq) == (False, "unavailable", None, None)
    assert out.replica == "finance/eu"
    assert state.replicas.get("finance/eu").read("meta") == [] and state.next_chg == 1


def test_cross_app_grant_is_invalid_even_during_an_outage():
    # The PROTO-5 example: argument errors are checked before availability.
    state = PlatformState.new("c")
    state.replicas.get("finance/eu").available = False
    out = execute_command(
        state,
        command(
            "replica.put_grant",
            app="finance",
            region="eu",
            subject_id="P-0002",
            action="documents.read",
            resource_id="FINANCE-S-01",
            valid_from=0,
            valid_until=None,
        ),  # fmt: skip
    )
    assert (out.ok, out.error) == (False, "invalid")


def test_checkpoint_commands_and_limits():
    state = PlatformState.new("c")
    assert execute_command(state, command("checkpoint.put", key="w", value={"seq": 12})).ok
    out = execute_command(state, command("checkpoint.put", key="w", value=None))
    assert out.ok and out.replica is None and out.chg is None and state.checkpoint.get("w") is None
    assert "w" in state.checkpoint
    assert execute_command(state, command("checkpoint.put", key="k" * 257, value=1)).error == "invalid"
    assert (
        execute_command(state, command("checkpoint.put", key="big", value="x" * 1_048_575)).error == "invalid"
    )
    assert execute_command(state, command("checkpoint.put", key="ok", value="x" * 1_048_574)).ok
    assert execute_command(state, command("checkpoint.delete", key="w")).ok
    assert execute_command(state, command("checkpoint.delete", key="never-there")).ok
    assert "w" not in state.checkpoint


def test_log_command():
    state = PlatformState.new("c")
    assert execute_command(state, command("log", level="info", message="hello")).ok
    assert execute_command(state, command("log", level="fatal", message="x")).error == "invalid"
    assert execute_command(state, command("log", level="info", message=1)).error == "invalid"
    assert execute_command(state, command("log", level="info")).error == "invalid"


@pytest.mark.parametrize(
    ("c", "error"),
    [
        (None, "invalid"),
        ([], "invalid"),
        ({}, "invalid"),
        ({"op": 7}, "invalid"),
        ({"op": "replica.archive", "args": {}}, "unknown_command"),
        ({"op": "sources.get", "args": {}}, "unknown_command"),  # a query is no command
        ({"op": "replica.put_meta"}, "invalid"),  # args absent
        ({"op": "replica.put_meta", "args": "x"}, "invalid"),
        (
            {
                "op": "replica.put_meta",
                "args": {"app": "finance", "region": "mars", "key": "k", "value": "v"},
            },
            "invalid",
        ),
        (command("replica.put_meta", **{**META, "extra": 1}), "invalid"),
        (command("replica.put_meta", **{**META, "key": ""}), "invalid"),
        (command("replica.put_meta", **{**META, "value": 5}), "invalid"),
        (
            command(
                "replica.put_account",
                app="finance",
                region="eu",
                account_id="a",
                subject_id="P",
                enabled="yes",
            ),
            "invalid",
        ),
        (
            command(
                "replica.put_account", app="finance", region="eu", account_id="a", subject_id="P", enabled=1
            ),
            "invalid",
        ),
        (command("checkpoint.put", key="a"), "invalid"),  # value is required, even to store null
        (command("checkpoint.put", key=5, value=1), "invalid"),
        (command("checkpoint.put", key="a", value=1, extra=1), "invalid"),
        (command("checkpoint.delete"), "invalid"),
        (command("log", level="info", message="m", extra=1), "invalid"),
    ],
)
def test_malformed_commands_get_error_replies_and_no_effect(c, error):
    state = PlatformState.new("c")
    out = execute_command(state, c)
    assert (out.ok, out.error, out.chg) == (False, error, None)
    assert state.next_chg == 1 and state.checkpoint.items() == []
    assert all(
        replica.rows() == {"accounts": [], "grants": [], "obo": [], "meta": []} for replica in state.replicas
    )


def test_command_outcome_describes_the_message_for_the_log():
    state = PlatformState.new("c")
    out = execute_command(state, command("replica.put_meta", **META))
    assert (out.op, out.args) == ("replica.put_meta", META)
    out = execute_command(state, {"op": "log", "args": {"level": "info", "message": "m"}})
    assert (out.op, out.args, out.replica) == ("log", {"level": "info", "message": "m"}, None)
    out = execute_command(state, {"op": "checkpoint.delete"})
    assert (out.op, out.args) == ("checkpoint.delete", {})  # absent args are logged as {}
    out = execute_command(state, 5)
    assert (out.op, out.args, out.replica) == (None, None, None)
    out = execute_command(state, {"op": 5, "args": {"app": "finance", "region": "eu"}})
    assert (out.op, out.replica) == (None, None)


def test_names_replica_is_the_proto7_definition():
    names = protocol.names_replica
    assert names(command("replica.put_meta", **META), "finance/eu")
    assert names(
        command("replica.delete_grant", app="finance", region="eu"), "finance/eu"
    )  # args need not be valid
    assert not names(command("replica.put_meta", **META), "finance/us")
    assert not names(command("checkpoint.put", app="finance", region="eu", key="k", value=1), "finance/eu")
    assert not names({"op": "replica.put_meta", "args": [1]}, "finance/eu")
    assert not names({"op": "replica.put_meta"}, "finance/eu")  # absent args name nothing
    assert not names({"op": "replica.archive", "args": {"app": "finance", "region": "eu"}}, "finance/eu")
    assert not names("replica.put_meta", "finance/eu")
    assert not names(None, "finance/eu")
