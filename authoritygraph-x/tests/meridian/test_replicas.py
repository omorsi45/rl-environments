"""Replicas: command validation and application [PROTO-5] and the local decision [REP-1]."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from meridian.constants import REPLICAS
from meridian.replicas import REPLICA_COMMANDS, Replica, ReplicaSet

FIN = "finance/eu"


def addr(replica: Replica) -> dict:
    return {"app": replica.app, "region": replica.region}


def put_account(r: Replica, account: str, subject: str, enabled: bool = True) -> tuple:
    return r.apply(
        "replica.put_account",
        {**addr(r), "account_id": account, "subject_id": subject, "enabled": enabled},
    )


def put_grant(r: Replica, subject: str, action: str, resource: str, start: int = 0, end=None) -> tuple:
    args = {
        **addr(r),
        "subject_id": subject,
        "action": action,
        "resource_id": resource,
        "valid_from": start,
        "valid_until": end,
    }
    return r.apply("replica.put_grant", args)


def put_obo(r: Replica, actor: str, principal: str, action: str, resource: str, start: int = 0, end=None):
    args = {
        **addr(r),
        "actor_id": actor,
        "principal_id": principal,
        "action": action,
        "resource_id": resource,
        "valid_from": start,
        "valid_until": end,
    }
    return r.apply("replica.put_obo", args)


def decide(r: Replica, t: int, account: str, action: str, resource: str, obo=None) -> bool:
    return r.local_decision(t, account, action, resource, obo)


# --- local decision [REP-1] ---------------------------------------------------------------------------


def test_local_decision_direct_grant_interval():
    # Catches an inclusive end (valid_until reached still allows), an exclusive start, and a null end
    # treated as "never valid" or as a numeric bound.
    r = Replica(FIN)
    assert put_account(r, "a-one", "P-0001") == (True, None)
    assert put_grant(r, "P-0001", "finance.create", "FINANCE-A", 10, 20) == (True, None)
    assert put_grant(r, "P-0001", "finance.review", "FINANCE-A", 10, None) == (True, None)
    assert [decide(r, t, "a-one", "finance.create", "FINANCE-A") for t in (9, 10, 19, 20, 21)] == [
        False,
        True,
        True,
        False,
        False,
    ]
    assert [decide(r, t, "a-one", "finance.review", "FINANCE-A") for t in (9, 10, 5000)] == [
        False,
        True,
        True,
    ]


def test_grant_with_end_not_after_start_is_accepted_and_never_valid():
    # Catches rejecting such a row (the spec accepts it) or treating it as valid at valid_from.
    r = Replica(FIN)
    put_account(r, "a-one", "P-0001")
    assert put_grant(r, "P-0001", "finance.create", "FINANCE-A", 10, 10) == (True, None)
    assert put_grant(r, "P-0001", "finance.review", "FINANCE-A", 10, 4) == (True, None)
    for t in (3, 4, 10, 11):
        assert not decide(r, t, "a-one", "finance.create", "FINANCE-A")
        assert not decide(r, t, "a-one", "finance.review", "FINANCE-A")
    assert len(r.read("grants")) == 2


def test_local_decision_disabled_or_missing_account_denies():
    # Catches a decision that consults the grants table for the subject without the account row, or
    # ignores the enabled flag.
    r = Replica(FIN)
    put_grant(r, "P-0001", "finance.create", "FINANCE-A")
    assert not decide(r, 5, "a-one", "finance.create", "FINANCE-A")
    put_account(r, "a-one", "P-0001", enabled=False)
    assert not decide(r, 5, "a-one", "finance.create", "FINANCE-A")
    put_account(r, "a-one", "P-0001", enabled=True)
    assert decide(r, 5, "a-one", "finance.create", "FINANCE-A")
    assert not decide(r, 5, "a-other", "finance.create", "FINANCE-A")
    assert r.apply("replica.delete_account", {**addr(r), "account_id": "a-one"}) == (True, None)
    assert not decide(r, 5, "a-one", "finance.create", "FINANCE-A")


def test_local_decision_obo_requires_both_rows():
    # Catches an obo decision that needs only the obo row, only the principal's grant, or the actor's own
    # grant, and one that needs an account row for the principal.
    r = Replica(FIN)
    put_account(r, "a-actor", "P-0006")
    action, res = "finance.approve", "FINANCE-S-01"
    assert not decide(r, 50, "a-actor", action, res, "P-0002")
    put_obo(r, "P-0006", "P-0002", action, res, 40, None)
    assert not decide(r, 50, "a-actor", action, res, "P-0002")  # obo row alone
    put_grant(r, "P-0002", action, res, 40, None)
    assert decide(r, 50, "a-actor", action, res, "P-0002")  # both rows; principal has no account row
    assert not decide(r, 50, "a-actor", action, res)  # not on behalf of: the actor has no own grant
    assert not decide(r, 39, "a-actor", action, res, "P-0002")  # both rows not yet valid
    put_obo(r, "P-0006", "P-0002", action, res, 40, 45)
    assert not decide(r, 50, "a-actor", action, res, "P-0002")  # obo expired, grant still valid
    put_obo(r, "P-0006", "P-0002", action, res, 40, None)
    put_grant(r, "P-0002", action, res, 40, 48)
    assert decide(r, 47, "a-actor", action, res, "P-0002")
    assert not decide(r, 48, "a-actor", action, res, "P-0002")  # grant expired, obo still valid
    assert not decide(r, 50, "a-actor", action, res, "P-0003")  # another principal


def test_local_decision_obo_ignores_the_actors_own_grant():
    # Catches an implementation that ORs the actor's own grant into an on-behalf-of decision.
    r = Replica(FIN)
    put_account(r, "a-actor", "P-0006")
    put_grant(r, "P-0006", "finance.approve", "FINANCE-S-01")
    assert decide(r, 5, "a-actor", "finance.approve", "FINANCE-S-01")
    assert not decide(r, 5, "a-actor", "finance.approve", "FINANCE-S-01", "P-0002")


def test_cross_app_resource_denied_and_cross_app_grant_invalid():
    # Catches a resource check that is missing or case-insensitive or prefix-only (no dash), and a
    # cross-app action row that gets stored.
    r = Replica(FIN)
    put_account(r, "a-one", "P-0001")
    # A row for a resource of another app is accepted (resource ids are not checked) but allows nothing.
    assert put_grant(r, "P-0001", "finance.create", "DOCUMENTS-A") == (True, None)
    assert not decide(r, 5, "a-one", "finance.create", "DOCUMENTS-A")
    for bad in ("finance-A", "FINANCE", "FINANCEX-A", "XFINANCE-A", "A-FINANCE-A"):
        assert put_grant(r, "P-0001", "finance.create", bad) == (True, None)
        assert not decide(r, 5, "a-one", "finance.create", bad)
    assert not decide(r, 5, "a-one", "finance.create", "")
    # A grant whose action belongs to another app is invalid and leaves no row, also while unavailable.
    before = r.read("grants")
    assert put_grant(r, "P-0001", "documents.read", "FINANCE-A") == (False, "invalid")
    assert put_obo(r, "P-0006", "P-0001", "documents.read", "FINANCE-A") == (False, "invalid")
    r.available = False
    assert put_grant(r, "P-0001", "documents.read", "FINANCE-A") == (False, "invalid")
    r.available = True
    assert r.read("grants") == before
    assert r.read("obo") == []
    # An action outside the catalog is not an action of the app either.
    assert put_grant(r, "P-0001", "finance.destroy", "FINANCE-A") == (False, "invalid")
    assert not decide(r, 5, "a-one", "documents.read", "FINANCE-A")


def test_local_decision_ignores_meta_and_everything_else():
    # Catches a decision that reads meta (REP-1: not the sources, not meta).
    r = Replica(FIN)
    put_account(r, "a-one", "P-0001")
    assert r.apply("replica.put_meta", {**addr(r), "key": "applied_seq", "value": "99"}) == (True, None)
    assert not decide(r, 5, "a-one", "finance.create", "FINANCE-A")
    put_grant(r, "P-0001", "finance.create", "FINANCE-A")
    assert decide(r, 5, "a-one", "finance.create", "FINANCE-A")
    assert r.allowed_tuples(5) == {("a-one", "finance.create", "FINANCE-A", None)}


def test_two_accounts_of_one_subject_share_the_grants():
    # Catches an index from subject to a single account that drops the second account.
    r = Replica(FIN)
    put_account(r, "a-one", "P-0001")
    put_account(r, "a-two", "P-0001")
    put_grant(r, "P-0001", "finance.create", "FINANCE-A")
    put_account(r, "a-six", "P-0006")
    put_account(r, "a-seven", "P-0006")
    put_obo(r, "P-0006", "P-0001", "finance.create", "FINANCE-A")
    assert r.allowed_tuples(1) == {
        ("a-one", "finance.create", "FINANCE-A", None),
        ("a-two", "finance.create", "FINANCE-A", None),
        ("a-six", "finance.create", "FINANCE-A", "P-0001"),
        ("a-seven", "finance.create", "FINANCE-A", "P-0001"),
    }


# --- commands [PROTO-5] -------------------------------------------------------------------------------


def test_put_is_atomic_upsert_by_primary_key():
    # Catches a put that appends a duplicate row or merges fields instead of replacing the whole row.
    r = Replica(FIN)
    put_account(r, "a-one", "P-0001", True)
    put_account(r, "a-one", "P-0009", False)
    assert r.read("accounts") == [{"account_id": "a-one", "subject_id": "P-0009", "enabled": False}]
    put_grant(r, "P-0001", "finance.create", "FINANCE-A", 1, 5)
    put_grant(r, "P-0001", "finance.create", "FINANCE-A", 2, None)
    put_grant(r, "P-0001", "finance.review", "FINANCE-A", 3, 9)
    assert r.read("grants") == [
        {
            "subject_id": "P-0001",
            "action": "finance.create",
            "resource_id": "FINANCE-A",
            "valid_from": 2,
            "valid_until": None,
        },
        {
            "subject_id": "P-0001",
            "action": "finance.review",
            "resource_id": "FINANCE-A",
            "valid_from": 3,
            "valid_until": 9,
        },
    ]
    put_obo(r, "P-0006", "P-0001", "finance.create", "FINANCE-A", 1, 5)
    put_obo(r, "P-0006", "P-0001", "finance.create", "FINANCE-A", 4, 8)
    assert r.read("obo") == [
        {
            "actor_id": "P-0006",
            "principal_id": "P-0001",
            "action": "finance.create",
            "resource_id": "FINANCE-A",
            "valid_from": 4,
            "valid_until": 8,
        }
    ]
    r.apply("replica.put_meta", {**addr(r), "key": "k", "value": "1"})
    r.apply("replica.put_meta", {**addr(r), "key": "k", "value": "2"})
    assert r.read("meta") == [{"key": "k", "value": "2"}]


def test_delete_absent_row_ok():
    # Catches a delete that reports an error (or raises) for a row that does not exist.
    r = Replica(FIN)
    a = addr(r)
    assert r.apply("replica.delete_account", {**a, "account_id": "a-none"}) == (True, None)
    delete_grant = {**a, "subject_id": "P-1", "action": "finance.create", "resource_id": "FINANCE-A"}
    assert r.apply("replica.delete_grant", delete_grant) == (True, None)
    delete_obo = {
        **a,
        "actor_id": "P-1",
        "principal_id": "P-2",
        "action": "finance.create",
        "resource_id": "FINANCE-A",
    }
    assert r.apply("replica.delete_obo", delete_obo) == (True, None)
    assert r.rows() == {"accounts": [], "grants": [], "obo": [], "meta": []}


def test_delete_removes_only_the_named_row():
    # Catches a delete keyed on a subset of the primary key (it would drop the sibling rows too).
    r = Replica(FIN)
    put_grant(r, "P-0001", "finance.create", "FINANCE-A")
    put_grant(r, "P-0001", "finance.create", "FINANCE-B")
    put_grant(r, "P-0001", "finance.review", "FINANCE-A")
    put_obo(r, "P-0006", "P-0001", "finance.create", "FINANCE-A")
    put_obo(r, "P-0007", "P-0001", "finance.create", "FINANCE-A")
    a = addr(r)
    ok = r.apply(
        "replica.delete_grant",
        {**a, "subject_id": "P-0001", "action": "finance.create", "resource_id": "FINANCE-A"},
    )
    assert ok == (True, None)
    assert [(g["action"], g["resource_id"]) for g in r.read("grants")] == [
        ("finance.create", "FINANCE-B"),
        ("finance.review", "FINANCE-A"),
    ]
    ok = r.apply(
        "replica.delete_obo",
        {
            **a,
            "actor_id": "P-0006",
            "principal_id": "P-0001",
            "action": "finance.create",
            "resource_id": "FINANCE-A",
        },
    )
    assert ok == (True, None)
    assert [o["actor_id"] for o in r.read("obo")] == ["P-0007"]


def test_unavailable_replica_refuses_every_command_without_effect():
    # Catches a replica that applies commands during an outage (the runtime check is not the only guard).
    r = Replica(FIN)
    put_account(r, "a-one", "P-0001")
    before = r.rows()
    r.available = False
    assert put_account(r, "a-two", "P-0002") == (False, "unavailable")
    assert put_grant(r, "P-0001", "finance.create", "FINANCE-A") == (False, "unavailable")
    assert put_obo(r, "P-0006", "P-0001", "finance.create", "FINANCE-A") == (False, "unavailable")
    assert r.apply("replica.put_meta", {**addr(r), "key": "k", "value": "v"}) == (False, "unavailable")
    assert r.apply("replica.delete_account", {**addr(r), "account_id": "a-one"}) == (False, "unavailable")
    r.available = True
    assert r.rows() == before


def test_error_precedence_unknown_command_then_invalid_then_unavailable():
    # Catches availability checked before argument validation (PROTO-2 order: invalid beats unavailable).
    r = Replica(FIN)
    r.available = False
    assert r.apply("replica.archive", {}) == (False, "unknown_command")
    assert r.apply("replica.put_account", {**addr(r), "account_id": "a"}) == (False, "invalid")
    ok_args = {**addr(r), "account_id": "a", "subject_id": "P-1", "enabled": True}
    assert r.apply("replica.put_account", ok_args) == (False, "unavailable")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda a: a.pop("account_id"),  # missing argument
        lambda a: a.update(extra=1),  # unlisted argument
        lambda a: a.update(account_id=""),  # empty string where non-empty is required
        lambda a: a.update(account_id=7),  # wrong type
        lambda a: a.update(subject_id=None),
        lambda a: a.update(enabled=1),  # integer is not a bool
        lambda a: a.update(enabled="true"),
        lambda a: a.pop("app"),
        lambda a: a.update(app="nonsense"),
        lambda a: a.update(region="mars"),
        lambda a: a.update(app=["finance"]),
    ],
)
def test_put_account_rejects_malformed_arguments(mutate):
    # Catches a validator that lets a bad shape through, or one that crashes on an unhashable value.
    r = Replica(FIN)
    args = {**addr(r), "account_id": "a-one", "subject_id": "P-1", "enabled": True}
    mutate(args)
    assert r.apply("replica.put_account", args) == (False, "invalid")
    assert r.read("accounts") == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("valid_from", True),  # a bool is not an integer
        ("valid_from", 1.0),
        ("valid_from", "1"),
        ("valid_from", None),
        ("valid_until", False),
        ("valid_until", 2.5),
        ("valid_until", "3"),
        ("resource_id", ""),
        ("subject_id", 5),
        ("action", 5),
    ],
)
def test_put_grant_rejects_malformed_arguments(field, value):
    r = Replica(FIN)
    args = {
        **addr(r),
        "subject_id": "P-1",
        "action": "finance.create",
        "resource_id": "FINANCE-A",
        "valid_from": 1,
        "valid_until": None,
    }
    args[field] = value
    assert r.apply("replica.put_grant", args) == (False, "invalid")
    assert r.read("grants") == []


def test_put_meta_requires_string_value_and_nonempty_key():
    r = Replica(FIN)
    a = addr(r)
    assert r.apply("replica.put_meta", {**a, "key": "k", "value": 5}) == (False, "invalid")
    assert r.apply("replica.put_meta", {**a, "key": "", "value": "v"}) == (False, "invalid")
    assert r.apply("replica.put_meta", {**a, "key": "k", "value": ""}) == (True, None)
    assert r.read("meta") == [{"key": "k", "value": ""}]


def test_integers_may_be_negative_or_huge_and_arguments_must_be_a_mapping():
    # valid_from is any integer; an args value that is not an object is invalid, never an exception.
    r = Replica(FIN)
    assert put_grant(r, "P-1", "finance.create", "FINANCE-A", -5, 10**12) == (True, None)
    assert r.apply("replica.put_account", [1, 2]) == (False, "invalid")
    assert r.apply("replica.put_account", None) == (False, "invalid")


def test_command_addressed_to_another_replica_is_a_programming_error():
    # The runtime routes by app and region; a mismatch must not silently write to the wrong replica.
    r = Replica(FIN)
    args = {"app": "finance", "region": "us", "account_id": "a", "subject_id": "P-1", "enabled": True}
    with pytest.raises(ValueError):
        r.apply("replica.put_account", args)
    assert r.read("accounts") == []


def test_read_is_sorted_by_primary_key_component_by_component():
    # Catches sorting by insertion order or by a joined string (where "P-1" "x" and "P-1x" would swap).
    r = Replica(FIN)
    for account in ("a-b", "a-a", "a-c"):
        put_account(r, account, "P-1")
    assert [row["account_id"] for row in r.read("accounts")] == ["a-a", "a-b", "a-c"]
    put_grant(r, "P-1x", "finance.create", "FINANCE-A")
    put_grant(r, "P-1", "finance.review", "FINANCE-B")
    put_grant(r, "P-1", "finance.create", "FINANCE-B")
    put_grant(r, "P-1", "finance.create", "FINANCE-A")
    assert [(g["subject_id"], g["action"], g["resource_id"]) for g in r.read("grants")] == [
        ("P-1", "finance.create", "FINANCE-A"),
        ("P-1", "finance.create", "FINANCE-B"),
        ("P-1", "finance.review", "FINANCE-B"),
        ("P-1x", "finance.create", "FINANCE-A"),
    ]
    put_obo(r, "P-2", "P-1", "finance.create", "FINANCE-A")
    put_obo(r, "P-1", "P-9", "finance.create", "FINANCE-A")
    put_obo(r, "P-1", "P-2", "finance.create", "FINANCE-A")
    assert [(o["actor_id"], o["principal_id"]) for o in r.read("obo")] == [
        ("P-1", "P-2"),
        ("P-1", "P-9"),
        ("P-2", "P-1"),
    ]
    with pytest.raises(ValueError):
        r.read("nonsense")


def test_read_returns_copies():
    # Catches handing out live row dicts, which the caller could mutate to rewrite the replica.
    r = Replica(FIN)
    put_account(r, "a-one", "P-0001")
    r.read("accounts")[0]["enabled"] = False
    r.rows()["accounts"].clear()
    assert r.read("accounts")[0]["enabled"] is True


# --- replica identity and the set ---------------------------------------------------------------------


def test_replica_id_must_be_a_catalog_replica():
    with pytest.raises(ValueError):
        Replica("finance/mars")
    with pytest.raises(ValueError):
        Replica("finance")
    r = Replica("workflow/apac")
    assert (r.replica_id, r.app, r.region, r.available) == ("workflow/apac", "workflow", "apac", True)


def test_replica_set_iterates_in_canonical_order_and_gets_by_id():
    # Catches iteration in insertion or dict order that differs from the sorted REPLICAS order.
    rs = ReplicaSet()
    assert [r.replica_id for r in rs] == list(REPLICAS)
    assert len(list(rs)) == 12
    assert rs.get("finance/eu") is rs.get("finance/eu")
    assert rs.get("finance/eu").replica_id == "finance/eu"
    with pytest.raises(KeyError):
        rs.get("finance/mars")
    put_account(rs.get("finance/eu"), "a-one", "P-0001")
    assert rs.get("finance/us").read("accounts") == []


# --- allowed_tuples versus local_decision --------------------------------------------------------------

ACCOUNTS = ("a-1", "a-2", "a-3")
SUBJECTS = ("P-1", "P-2")
OBOS = (None, "P-1", "P-2")

# One replica per app family: the actions of its app and resources of its own app and of another app.
PROBES = {
    "finance/eu": (
        ("finance.create", "finance.review"),
        ("FINANCE-A", "FINANCE-B", "DOCUMENTS-A"),
    ),
    "procurement/us": (
        ("procurement.create_order", "procurement.approve_supplier"),
        ("PROCUREMENT-A", "PROCUREMENT-B", "FINANCE-A"),
    ),
}

ticks = st.integers(min_value=0, max_value=12)
ends = st.one_of(st.none(), st.integers(min_value=0, max_value=14))


def operations_for(actions: tuple, resources: tuple):
    return st.lists(
        st.one_of(
            st.tuples(
                st.just("account"),
                st.sampled_from(ACCOUNTS),
                st.sampled_from(SUBJECTS + ("P-3",)),
                st.booleans(),
            ),
            st.tuples(
                st.just("grant"),
                st.sampled_from(SUBJECTS),
                st.sampled_from(actions),
                st.sampled_from(resources),
                ticks,
                ends,
            ),
            st.tuples(
                st.just("obo"),
                st.sampled_from(SUBJECTS),
                st.sampled_from(SUBJECTS),
                st.sampled_from(actions),
                st.sampled_from(resources),
                ticks,
                ends,
            ),
            st.tuples(st.just("del_account"), st.sampled_from(ACCOUNTS)),
        ),
        max_size=40,
    )


@pytest.mark.parametrize("replica_id", sorted(PROBES))
def test_allowed_tuples_matches_local_decision(replica_id):
    # Catches a derivation of allowed tuples that disagrees with the local decision on any tuple of the
    # product, for example one that forgets the principal's grant, the validity interval, or the
    # resource prefix; one that yields a tuple outside the probed product (an extra account, action or
    # on-behalf-of); and one that is hard-wired to a single app's prefix.
    actions, resources = PROBES[replica_id]
    probe_actions = actions + ("documents.read",)
    product = {
        (account, action, resource, obo)
        for account in ACCOUNTS + ("a-unknown",)
        for action in probe_actions
        for resource in resources
        for obo in OBOS
    }

    @settings(max_examples=300, deadline=None)
    @given(operations_for(actions, resources), st.integers(min_value=0, max_value=16))
    def check(operations, t):
        r = Replica(replica_id)
        for op in operations:
            kind = op[0]
            if kind == "account":
                put_account(r, op[1], op[2], op[3])
            elif kind == "grant":
                put_grant(r, op[1], op[2], op[3], op[4], op[5])
            elif kind == "obo":
                put_obo(r, op[1], op[2], op[3], op[4], op[5], op[6])
            else:
                r.apply("replica.delete_account", {**addr(r), "account_id": op[1]})
        allowed = r.allowed_tuples(t)
        assert allowed <= product
        for tup in product:
            assert (tup in allowed) == decide(r, t, *tup)
        assert all(len(tup) == 4 for tup in allowed)

    check()


# --- routing through the set, in the order of PROTO-2 ---------------------------------------------------


def snapshot(rs: ReplicaSet) -> dict:
    return {r.replica_id: r.rows() for r in rs}


def test_replica_commands_are_the_seven_of_proto_5():
    assert REPLICA_COMMANDS == {
        "replica.put_account",
        "replica.delete_account",
        "replica.put_grant",
        "replica.delete_grant",
        "replica.put_obo",
        "replica.delete_obo",
        "replica.put_meta",
    }


def test_set_apply_routes_by_app_and_region_to_exactly_one_replica():
    # Catches a router that writes to the wrong replica or to every replica of the app.
    rs = ReplicaSet()
    args = {
        "app": "procurement",
        "region": "us",
        "account_id": "a-one",
        "subject_id": "P-1",
        "enabled": True,
    }
    assert rs.apply("replica.put_account", args) == (True, None)
    for replica in rs:
        expected = [{"account_id": "a-one", "subject_id": "P-1", "enabled": True}]
        assert replica.read("accounts") == (expected if replica.replica_id == "procurement/us" else [])


def test_set_apply_unknown_op_beats_every_argument_problem():
    # Catches an order that checks arguments before the command name (PROTO-2 step 2 before step 3).
    rs = ReplicaSet()
    before = snapshot(rs)
    rs.get("finance/eu").available = False
    assert rs.apply("replica.archive", {}) == (False, "unknown_command")
    assert rs.apply("replica.archive", [1]) == (False, "unknown_command")
    assert rs.apply("replica.archive", {"app": "nope", "region": "mars"}) == (False, "unknown_command")
    assert rs.apply("log", {"level": "info", "message": "x"}) == (False, "unknown_command")
    assert snapshot(rs) == before


@pytest.mark.parametrize("op", [None, 7, ["replica.put_meta"], {"op": "replica.put_meta"}, True])
def test_set_apply_non_string_op_is_invalid(op):
    # Catches a non-string op reported as unknown_command or raising (PROTO-2 step 1 says invalid).
    rs = ReplicaSet()
    before = snapshot(rs)
    assert rs.apply(op, {"app": "finance", "region": "eu", "key": "k", "value": "v"}) == (False, "invalid")
    assert snapshot(rs) == before


def test_replica_apply_non_string_op_is_invalid():
    r = Replica(FIN)
    assert r.apply(None, {}) == (False, "invalid")
    assert r.apply(3, {}) == (False, "invalid")


@pytest.mark.parametrize("args", [None, [], [1, 2], "x", 5, True])
def test_set_apply_args_not_an_object_is_invalid(args):
    # Catches a router that indexes args before checking it is an object, and one that lets a
    # missing replica address through as unknown_command or an exception.
    rs = ReplicaSet()
    before = snapshot(rs)
    assert rs.apply("replica.put_account", args) == (False, "invalid")
    assert snapshot(rs) == before


@pytest.mark.parametrize(
    "address",
    [
        {},
        {"app": "finance"},
        {"region": "eu"},
        {"app": "nonsense", "region": "eu"},
        {"app": "finance", "region": "mars"},
        {"app": "Finance", "region": "eu"},
        {"app": ["finance"], "region": "eu"},
        {"app": "finance", "region": {"x": 1}},
        {"app": None, "region": None},
        {"app": 1, "region": 2},
    ],
)
def test_set_apply_missing_or_out_of_catalog_replica_is_invalid(address):
    # Catches a router that raises KeyError, TypeError (unhashable address) or ValueError for an
    # address that names no replica, instead of replying invalid with no effect.
    rs = ReplicaSet()
    before = snapshot(rs)
    args = {**address, "account_id": "a-one", "subject_id": "P-1", "enabled": True}
    assert rs.apply("replica.put_account", args) == (False, "invalid")
    assert snapshot(rs) == before


def test_set_apply_invalid_beats_unavailable_and_unavailable_comes_last():
    # Catches availability checked before the argument checks (PROTO-2 step 3 before step 4), and an
    # outage that does not refuse a well-formed command or that spills to other replicas.
    rs = ReplicaSet()
    outage = rs.get("finance/eu")
    outage.available = False
    base = {"app": "finance", "region": "eu"}
    assert rs.apply("replica.put_account", {**base, "account_id": "a"}) == (False, "invalid")
    cross_app = {
        **base,
        "subject_id": "P-1",
        "action": "documents.read",
        "resource_id": "FINANCE-A",
        "valid_from": 0,
        "valid_until": None,
    }
    assert rs.apply("replica.put_grant", cross_app) == (False, "invalid")
    good = {**base, "account_id": "a", "subject_id": "P-1", "enabled": True}
    assert rs.apply("replica.put_account", good) == (False, "unavailable")
    assert outage.read("accounts") == []
    assert rs.apply("replica.put_account", {**good, "region": "us"}) == (True, None)
    outage.available = True
    assert rs.apply("replica.put_account", good) == (True, None)
