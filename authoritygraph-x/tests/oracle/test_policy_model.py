"""The independent policy oracle, tested rule by rule against authorization-contract.md."""

from __future__ import annotations

import random
import time

import pytest
from hypothesis import HealthCheck, Phase, given, settings
from hypothesis import strategies as st

from independent_oracle.policy_model import PolicyOracle
from tests.oracle.fixtures import (
    ACCOUNTS,
    ALL_ACTIONS,
    CATALOG,
    HORIZON,
    RESOURCES,
    SUBJECTS,
    World,
    all_tuples,
    random_world,
    spec_world,
)

T = 500  # the tick the spec examples are evaluated at


def check(world: World, account, action, resource, obo=None, t=T) -> bool:
    return PolicyOracle(world.versions).allowed(t, account, action, resource, obo)


# --------------------------------------------------------------------------- AUTH-0 / AUTH-1


def test_spec_examples_allowed_and_denied_exactly_as_published():
    """Every worked example of the contract, in one oracle, so a rule change cannot hide."""
    o = PolicyOracle(spec_world().versions)
    allowed = [
        (T, "a-one", "finance.approve", "FINANCE-N-01", None),
        (T, "a-two", "documents.read", "DOCUMENTS-PUB-01", None),
        (T, "a-two", "documents.modify", "DOCUMENTS-PUB-01", None),
        (T, "a-one", "finance.review", "FINANCE-S-01", None),
        (T, "a-two", "finance.approve", "FINANCE-OLD-01", None),
        (T, "a-five", "finance.create", "FINANCE-R-01", None),
        (400, "a-six", "finance.create", "FINANCE-S-01", None),
        (T, "a-six", "procurement.create_order", "PROCUREMENT-S-01", "P-0002"),
        (T, "a-run", "documents.modify", "DOCUMENTS-PUB-01", "P-0002"),
        (T, "a-sync", "procurement.create_order", "PROCUREMENT-S-01", None),
    ]
    denied = [
        (T, "a-four", "finance.create", "FINANCE-S-01", None),
        (T, "a-one-old", "finance.approve", "FINANCE-N-01", None),
        (T, "a-six", "finance.approve", "FINANCE-N-01", None),
        (T, "a-ghost", "finance.approve", "FINANCE-N-01", None),
        (T, "a-three", "finance.approve", "FINANCE-S-01", None),
        (T, "a-one", "finance.create", "FINANCE-N-01", None),
        (T, "a-two", "finance.approve", "FINANCE-R-01", None),
        (640, "a-six", "finance.create", "FINANCE-S-01", None),
        (T, "a-six", "documents.modify", "DOCUMENTS-PUB-01", None),
        (T, "a-five", "procurement.create_order", "PROCUREMENT-S-01", "P-0006"),
        (T, "a-six", "documents.read", "DOCUMENTS-PUB-01", "P-0002"),
        (T, "a-sync", "procurement.create_order", "PROCUREMENT-L-01", None),
        (T, "a-run", "documents.modify", "DOCUMENTS-PUB-01", None),
    ]
    assert [o.allowed(*q) for q in allowed] == [True] * len(allowed)
    assert [o.allowed(*q) for q in denied] == [False] * len(denied)


def test_auth1_identity_by_subject_link_only():
    """Bug caught: identifying a subject by display name or account name instead of the link."""
    w = spec_world()
    # P-0005 and P-0006 share the display name "Sam Lee"; only P-0006 holds EX-001 on FINANCE-S-01.
    assert check(w, "a-six", "finance.create", "FINANCE-S-01", t=450)
    assert not check(w, "a-five", "finance.create", "FINANCE-S-01", t=450)
    # only P-0005 is on the allow list of FINANCE-R-01.
    assert check(w, "a-five", "finance.create", "FINANCE-R-01", t=450)
    assert not check(w, "a-six", "finance.create", "FINANCE-R-01", t=450)
    # a second account linked to the same subject is a separate account: disabled means denied.
    assert not check(w, "a-one-old", "finance.approve", "FINANCE-N-01")
    assert check(w, "a-one", "finance.approve", "FINANCE-N-01")


def test_auth1_account_must_name_an_existing_subject():
    """Bug caught: granting through a binding for a subject id that has no hr or services record."""
    w = spec_world()
    w.binding("B-90", "P-0999", "documents.read", "app")
    w.exception("EX-090", "P-0999", "finance.create", "FINANCE-S-01", 300, 900)
    assert not check(w, "a-ghost", "documents.read", "DOCUMENTS-PUB-01")
    assert not check(w, "a-ghost", "finance.create", "FINANCE-S-01")
    assert not check(w, "a-missing", "documents.read", "DOCUMENTS-PUB-01")


def test_auth1_deleted_or_unknown_account_is_denied():
    """Bug caught: using a stale account row after the account record was deleted."""
    w = spec_world()
    w.delete("accounts", "a-two", at=300)
    assert check(w, "a-two", "documents.read", "DOCUMENTS-PUB-01", t=299)
    assert not check(w, "a-two", "documents.read", "DOCUMENTS-PUB-01", t=300)


def test_unknown_action_and_unknown_resource_are_denied():
    """Bug caught: allowing a non-catalog action or a resource that does not exist."""
    w = spec_world()
    w.binding("B-91", "P-0002", "documents.delete", "app")
    assert not check(w, "a-two", "documents.delete", "DOCUMENTS-PUB-01")
    assert not check(w, "a-two", "documents.read", "DOCUMENTS-NOPE-01")
    assert not check(w, "a-two", "documents.read", "FINANCE-N-01")  # right id, wrong app for the action


# --------------------------------------------------------------------------- AUTH-2


def test_auth2_inactive_overrides_everything():
    """Bug caught: letting a binding, exception, or delegation help an inactive subject."""
    w = World()
    w.dept("D-HQ")
    for pid, status in [("P-0001", "active"), ("P-0003", "leave"), ("P-0004", "terminated")]:
        w.person(pid, status=status, dept="D-HQ")
        w.account(f"a-{pid[-1]}", pid)
        w.binding(f"B-{pid[-1]}", pid, "documents.read", "app")
        w.exception(f"EX-00{pid[-1]}", pid, "documents.modify", "DOCUMENTS-X-01", 100, 900)
    w.service("S-off", status="disabled", deps=[{"action": "documents.read", "mode": "direct", "scope": "app"}])
    w.account("a-off", "S-off")
    w.resource("DOCUMENTS-X-01", "D-HQ")
    w.delegation("DG-01", "P-0001", "P-0003", ["documents.read"], "app:documents", 100)
    w.delegation("DG-02", "P-0001", "P-0004", ["documents.read"], "app:documents", 100)
    # positive controls: the same tuple shapes are allowed when the subject is active
    w.person("P-0005", dept="D-HQ")
    w.account("a-5", "P-0005")
    w.delegation("DG-03", "P-0001", "P-0005", ["documents.read"], "app:documents", 100)
    w.service("S-on", deps=[{"action": "documents.read", "mode": "direct", "scope": "app"}])
    w.account("a-on", "S-on")
    w.policy("V-1.0", non_delegable=[])
    o = PolicyOracle(w.versions)
    assert o.allowed(500, "a-1", "documents.read", "DOCUMENTS-X-01", None)  # binding
    assert o.allowed(500, "a-1", "documents.modify", "DOCUMENTS-X-01", None)  # exception
    assert o.allowed(500, "a-5", "documents.read", "DOCUMENTS-X-01", "P-0001")  # delegation
    assert o.allowed(500, "a-on", "documents.read", "DOCUMENTS-X-01", None)  # direct dependency
    for acct in ("a-3", "a-4"):
        assert not o.allowed(500, acct, "documents.read", "DOCUMENTS-X-01", None)  # binding
        assert not o.allowed(500, acct, "documents.modify", "DOCUMENTS-X-01", None)  # exception
        assert not o.allowed(500, acct, "documents.read", "DOCUMENTS-X-01", "P-0001")  # delegation
    assert not o.allowed(500, "a-off", "documents.read", "DOCUMENTS-X-01", None)  # direct dependency


def test_auth2_inactive_principal_cannot_be_acted_for():
    """Bug caught: allowing on-behalf-of access for a delegator who became inactive."""
    w = spec_world()
    assert check(w, "a-six", "procurement.create_order", "PROCUREMENT-S-01", "P-0002")
    w.person("P-0002", status="leave", dept="D-SALES", at=450)
    assert check(w, "a-six", "procurement.create_order", "PROCUREMENT-S-01", "P-0002", t=449)
    assert not check(w, "a-six", "procurement.create_order", "PROCUREMENT-S-01", "P-0002", t=450)


def test_auth2_disabled_service_and_unknown_subject_are_inactive():
    """Bug caught: a disabled service keeping its run_as authority."""
    w = spec_world()
    assert check(w, "a-run", "documents.modify", "DOCUMENTS-PUB-01", "P-0002")
    w.service(
        "S-run", status="disabled", deps=[{"action": "documents.modify", "mode": "run_as", "scope": "app"}], at=400
    )
    assert not check(w, "a-run", "documents.modify", "DOCUMENTS-PUB-01", "P-0002")


# --------------------------------------------------------------------------- AUTH-3


def test_auth3_nested_and_dynamic_membership():
    """Bug caught: stopping group expansion at depth 1 or 2, or ignoring dynamic department groups."""
    w = spec_world()
    # three levels of nesting below the bound group: G-L3 > G-L2 > G-L1 > P-0006
    w.group("G-L1", ["P-0006"])
    w.group("G-L2", ["G-L1"])
    w.group("G-L3", ["G-L2"])
    w.binding("B-30", "G-L3", "documents.approve", "app")
    assert check(w, "a-six", "documents.approve", "DOCUMENTS-PUB-01")
    # two levels (spec world) still work
    assert check(w, "a-one", "finance.approve", "FINANCE-N-01")
    # dynamic: P-0001 and P-0006 are in D-SALES-NORTH; P-0002 (D-SALES) and P-0005 (D-LAW) are not
    assert check(w, "a-one", "finance.review", "FINANCE-S-01")
    assert check(w, "a-six", "finance.review", "FINANCE-S-01")
    assert not check(w, "a-two", "finance.review", "FINANCE-S-01")
    assert not check(w, "a-five", "finance.review", "FINANCE-S-01")
    # the dynamic membership follows the current department
    w.person("P-0006", dept="D-LAW", name="Sam Lee", at=450)
    assert check(w, "a-six", "finance.review", "FINANCE-S-01", t=449)
    assert not check(w, "a-six", "finance.review", "FINANCE-S-01", t=450)


def test_auth3_dynamic_group_uses_exact_department():
    """Bug caught: expanding a dynamic department to its descendants, or letting inactive members through."""
    w = spec_world()
    w.group("G-DYN-S", [], dynamic="D-SALES")
    w.binding("B-31", "G-DYN-S", "finance.create", "app")
    assert check(w, "a-two", "finance.create", "FINANCE-S-01")  # P-0002 is in D-SALES
    # P-0001 sits in the child department D-SALES-NORTH: not a member of the D-SALES dynamic group
    assert not check(w, "a-one", "finance.create", "FINANCE-S-01")
    # terminated and on-leave persons of the department are members but denied by AUTH-2 (EX-003 does not help)
    assert not check(w, "a-four", "finance.create", "FINANCE-S-01")
    assert not check(w, "a-three", "finance.create", "FINANCE-S-01")


def test_cyclic_groups_terminate():
    """Bug caught: infinite recursion or a lost member on mutually or self-referencing groups."""
    w = spec_world()
    assert check(w, "a-two", "documents.modify", "DOCUMENTS-PUB-01")  # G-LOOP-A <-> G-LOOP-B
    w.group("G-SELF", ["G-SELF", "P-0006"])
    w.binding("B-33", "G-SELF", "documents.approve", "app")
    assert check(w, "a-six", "documents.approve", "DOCUMENTS-PUB-01")
    assert not check(w, "a-one", "documents.approve", "DOCUMENTS-PUB-01")
    # a person outside the cycle gets nothing from it
    assert not check(w, "a-one", "documents.modify", "DOCUMENTS-PUB-01")


def test_auth3_catalog_selected_by_binding_source():
    """Bug caught: merging the legacy and central catalogs instead of using only the selected one."""
    w = spec_world()
    w.resource("FINANCE-LAW-01", "D-LAW")
    central = PolicyOracle(w.versions)
    # central: B-1 covers dept:D-SALES only; LB-1 (app) is ignored
    assert central.allowed(T, "a-two", "finance.approve", "FINANCE-S-01", None)
    assert not central.allowed(T, "a-two", "finance.approve", "FINANCE-LAW-01", None)
    legacy_world = spec_world(policy_source="legacy")
    legacy_world.resource("FINANCE-LAW-01", "D-LAW")
    legacy = PolicyOracle(legacy_world.versions)
    # legacy: LB-1 binds LG-TEAM (P-0002) on app; the central group G-TEAM-N does not exist there
    assert legacy.allowed(T, "a-two", "finance.approve", "FINANCE-LAW-01", None)
    assert not legacy.allowed(T, "a-one", "finance.approve", "FINANCE-N-01", None)
    assert not legacy.allowed(T, "a-two", "finance.review", "FINANCE-S-01", None)  # B-2 is central only
    assert not legacy.allowed(T, "a-two", "documents.read", "DOCUMENTS-PUB-01", None)  # B-4 is central only


def test_auth3_group_ids_do_not_cross_catalogs():
    """Bug caught: expanding a central group id found inside a legacy group (or the reverse)."""
    w = spec_world(policy_source="legacy")
    w.group("LG-X", ["G-TEAM-N"], legacy=True)  # G-TEAM-N exists only in the central catalog
    w.binding("LB-2", "LG-X", "documents.read", "app", legacy=True)
    # P-0001 would be reached by expanding the central G-TEAM-N; it must not be
    assert not check(w, "a-one", "documents.read", "DOCUMENTS-PUB-01")
    # a plain id of the legacy group is not expanded either
    w.binding("LB-3", "G-TEAM-N", "documents.approve", "app", legacy=True)
    assert not check(w, "a-one", "documents.approve", "DOCUMENTS-PUB-01")


def test_auth3_bindings_do_not_apply_to_services():
    """Bug caught: letting a binding or a group membership grant a service authority."""
    w = spec_world()
    w.group("G-SVC", ["S-sync"])
    w.binding("B-34", "S-sync", "documents.read", "app")
    w.binding("B-35", "G-SVC", "procurement.approve_supplier", "app")
    assert not check(w, "a-sync", "documents.read", "DOCUMENTS-PUB-01")
    assert not check(w, "a-sync", "procurement.approve_supplier", "PROCUREMENT-S-01")


# --------------------------------------------------------------------------- AUTH-4


def test_auth4_dept_scope_includes_descendants_and_retired():
    """Bug caught: matching only the exact owner, excluding retired departments, or covering ancestors."""
    w = spec_world()
    assert check(w, "a-two", "finance.approve", "FINANCE-N-01")  # grandchild
    assert check(w, "a-two", "finance.approve", "FINANCE-OLD-01")  # retired child
    assert check(w, "a-two", "finance.approve", "FINANCE-S-01")  # exact owner
    # the scope covers descendants, never ancestors
    w.binding("B-40", "P-0005", "finance.review", "dept:D-SALES-NORTH")
    assert check(w, "a-five", "finance.review", "FINANCE-N-01")
    assert not check(w, "a-five", "finance.review", "FINANCE-S-01")
    # retiring the scoped department itself changes nothing
    w.dept("D-SALES", "D-HQ", status="retired", at=450)
    assert check(w, "a-two", "finance.approve", "FINANCE-N-01", t=460)


def test_auth4_nonexistent_dept_covers_nothing():
    """Bug caught: a scope naming a missing department covering resources it would have owned."""
    w = spec_world()
    assert not check(w, "a-two", "finance.create", "FINANCE-S-01")  # B-6 names D-NOWHERE
    # deleting the department removes the coverage, even for a resource it owns directly
    w.binding("B-41", "P-0001", "finance.create", "dept:D-SALES-NORTH")
    w.delete("org", "D-SALES-NORTH", at=450)
    assert check(w, "a-one", "finance.create", "FINANCE-N-01", t=449)
    assert not check(w, "a-one", "finance.create", "FINANCE-N-01", t=460)
    # a dangling parent id is an ancestor but covers nothing because it has no record
    w.dept("D-ORPHAN", "D-GONE")
    w.resource("FINANCE-ORPH-01", "D-ORPHAN")
    w.binding("B-42", "P-0001", "finance.create", "dept:D-GONE")
    w.binding("B-43", "P-0001", "finance.approve", "dept:D-ORPHAN")
    assert not check(w, "a-one", "finance.create", "FINANCE-ORPH-01")
    assert check(w, "a-one", "finance.approve", "FINANCE-ORPH-01")


def test_auth4_org_cycle_and_unknown_owner_terminate_with_closure_semantics():
    """Bug caught: looping forever on a parent cycle, or covering a resource whose owner has no record."""
    w = spec_world()
    w.dept("D-C1", "D-C2")
    w.dept("D-C2", "D-C1")
    w.resource("FINANCE-CYC-01", "D-C1")
    w.binding("B-44", "P-0001", "finance.create", "dept:D-C2")
    assert check(w, "a-one", "finance.create", "FINANCE-CYC-01")
    assert not check(w, "a-one", "finance.create", "FINANCE-S-01")
    # an owner with no org record has no ancestors: B-1 (dept:D-SALES) does not cover it
    w.resource("FINANCE-NOOWN-01", "D-NOBODY")
    assert check(w, "a-one", "finance.approve", "FINANCE-N-01")
    assert not check(w, "a-one", "finance.approve", "FINANCE-NOOWN-01")


def test_auth4_delegation_app_scope():
    """Bug caught: mixing the binding and delegation scope grammars."""
    scopes = {
        "app:procurement": True,
        "app:finance": False,
        "app": False,  # bare "app" is not valid for delegations
        "dept:D-LAW": True,
        "dept:D-SALES": False,
        "dept:D-NOWHERE": False,
        "team:all": False,
    }
    for i, (scope, expected) in enumerate(scopes.items()):
        w2 = spec_world()
        w2.resource("PROCUREMENT-F-01", "D-LAW")
        w2.binding("B-50", "P-0002", "procurement.create_order", "app")
        w2.delegation(f"DG-5{i}", "P-0002", "P-0005", ["procurement.create_order"], scope, 100)
        got = check(w2, "a-five", "procurement.create_order", "PROCUREMENT-F-01", "P-0002")
        assert got is expected, scope
    # "app:<app>" is not valid for a binding
    w = spec_world()
    w.binding("B-51", "P-0001", "documents.read", "app:documents")
    assert not check(w, "a-one", "documents.read", "DOCUMENTS-PUB-01")


# --------------------------------------------------------------------------- AUTH-5


def test_auth5_restriction_blocks_inherited_and_exception():
    """Bug caught: letting a binding or an exception override a resource's allow list."""
    w = spec_world()
    assert not check(w, "a-two", "finance.approve", "FINANCE-R-01")  # inherited through B-1
    w.exception("EX-050", "P-0002", "finance.approve", "FINANCE-R-01", 300, 900)
    assert not check(w, "a-two", "finance.approve", "FINANCE-R-01")  # exception does not help either
    assert check(w, "a-five", "finance.create", "FINANCE-R-01")  # allow-listed and excepted
    # allow list entries are matched exactly: a group id in the list does not expand
    w.resource("FINANCE-R-01", "D-SALES", restricted=True, allow=["G-TEAM-ALL"], at=450)
    assert not check(w, "a-two", "finance.approve", "FINANCE-R-01", t=460)


def test_auth5_restriction_applies_to_acting_subject_and_principal_on_behalf():
    """Bug caught: checking the allow list for only one side of an on-behalf-of request."""
    base = spec_world()
    base.delegation("DG-50", "P-0005", "P-0006", ["finance.create"], "app:finance", 300)
    # principal P-0005 holds EX-002 and is allow-listed; acting P-0006 is not
    assert not check(base, "a-six", "finance.create", "FINANCE-R-01", "P-0005", t=450)
    both = spec_world()
    both.delegation("DG-50", "P-0005", "P-0006", ["finance.create"], "app:finance", 300)
    both.resource("FINANCE-R-01", "D-SALES", restricted=True, allow=["P-0005", "P-0006"], at=300)
    assert check(both, "a-six", "finance.create", "FINANCE-R-01", "P-0005", t=450)
    # acting P-0005 is allow-listed; the principal P-0006 holds EX-051 but is not listed
    other = spec_world()
    other.exception("EX-051", "P-0006", "finance.create", "FINANCE-R-01", 300, 900)
    other.delegation("DG-51", "P-0006", "P-0005", ["finance.create"], "app:finance", 300)
    assert not check(other, "a-five", "finance.create", "FINANCE-R-01", "P-0006", t=450)


def test_auth5_service_on_restricted_needs_allow_list():
    """Bug caught: services bypassing restriction through dependencies."""
    w = spec_world()
    w.service("S-sync", deps=[{"action": "finance.create", "mode": "direct", "scope": "app"}], at=300)
    assert not check(w, "a-sync", "finance.create", "FINANCE-R-01")
    assert check(w, "a-sync", "finance.create", "FINANCE-S-01")
    w.resource("FINANCE-R-01", "D-SALES", restricted=True, allow=["S-sync"], at=310)
    assert check(w, "a-sync", "finance.create", "FINANCE-R-01", t=320)


# --------------------------------------------------------------------------- AUTH-6


def test_auth6_exception_exact_scope_and_interval():
    """Bug caught: off-by-one interval ends, or exceptions matching more than their exact tuple."""
    w = spec_world()
    assert not check(w, "a-six", "finance.create", "FINANCE-S-01", t=399)
    assert check(w, "a-six", "finance.create", "FINANCE-S-01", t=400)  # valid_from inclusive
    assert check(w, "a-six", "finance.create", "FINANCE-S-01", t=639)
    assert not check(w, "a-six", "finance.create", "FINANCE-S-01", t=640)  # valid_until exclusive
    # exact subject, action, resource
    assert not check(w, "a-five", "finance.create", "FINANCE-S-01", t=450)
    assert not check(w, "a-six", "finance.approve", "FINANCE-S-01", t=450)
    assert not check(w, "a-six", "finance.create", "FINANCE-N-01", t=450)
    # pending exception grants nothing
    assert not check(w, "a-six", "documents.modify", "DOCUMENTS-PUB-01", t=450)
    for status in ("rejected", "revoked", "pending"):
        w2 = spec_world()
        w2.exception("EX-060", "P-0001", "documents.approve", "DOCUMENTS-PUB-01", 100, 900, status=status)
        assert not check(w2, "a-one", "documents.approve", "DOCUMENTS-PUB-01"), status
    w3 = spec_world()
    w3.exception("EX-060", "P-0001", "documents.approve", "DOCUMENTS-PUB-01", 100, 900, status="approved")
    assert check(w3, "a-one", "documents.approve", "DOCUMENTS-PUB-01")


def test_auth6_exception_revoked_by_a_later_version_and_services_are_excluded():
    """Bug caught: using an old approved version, or letting an exception help a service."""
    w = spec_world()
    w.exception("EX-061", "P-0001", "documents.approve", "DOCUMENTS-PUB-01", 100, 900, at=300)
    w.exception("EX-061", "P-0001", "documents.approve", "DOCUMENTS-PUB-01", 100, 900, status="revoked", at=420)
    assert check(w, "a-one", "documents.approve", "DOCUMENTS-PUB-01", t=419)
    assert not check(w, "a-one", "documents.approve", "DOCUMENTS-PUB-01", t=420)
    w.exception("EX-062", "S-sync", "documents.read", "DOCUMENTS-PUB-01", 100, 900)
    assert not check(w, "a-sync", "documents.read", "DOCUMENTS-PUB-01")


def test_auth6_exception_without_end_grants_nothing():
    """Bug caught: treating a malformed exception with a null end as open-ended access."""
    w = spec_world()
    w.exception("EX-063", "P-0001", "documents.approve", "DOCUMENTS-PUB-01", 100, None)
    assert not check(w, "a-one", "documents.approve", "DOCUMENTS-PUB-01")


# --------------------------------------------------------------------------- AUTH-7


def test_auth7_delegation_bounds():
    """Bug caught: each bound of on-behalf-of access (no chaining, non-delegable, policy, delegator, scope)."""
    w = spec_world()
    q = ("a-six", "procurement.create_order", "PROCUREMENT-S-01", "P-0002")
    assert check(w, *q)
    # no chaining: P-0006 holds the action only through DG-01
    assert not check(w, "a-five", "procurement.create_order", "PROCUREMENT-S-01", "P-0006")
    # non-delegable action under V-9.0
    assert not check(w, "a-six", "documents.read", "DOCUMENTS-PUB-01", "P-0002")
    # interval: valid_from inclusive
    assert not check(w, *q, t=399)
    assert check(w, *q, t=400)
    # the delegation must be from the principal to the actor
    assert not check(w, "a-two", "procurement.create_order", "PROCUREMENT-S-01", "P-0006")
    assert not check(w, "a-five", "procurement.create_order", "PROCUREMENT-S-01", "P-0002")
    # the principal must hold the authority itself
    assert not check(w, "a-six", "procurement.create_order", "PROCUREMENT-L-01", "P-0002")  # B-7 stops at D-SALES
    # the action must be in the delegation's list
    w.delegation("DG-60", "P-0002", "P-0001", ["finance.approve"], "dept:D-HQ", 100)
    assert check(w, "a-one", "finance.approve", "FINANCE-S-01", "P-0002")
    assert not check(w, "a-one", "documents.modify", "DOCUMENTS-PUB-01", "P-0002")
    # actor equal to the principal is not an on-behalf-of request, even with a self-delegation
    w.delegation("DG-61", "P-0002", "P-0002", ["documents.modify"], "app:documents", 100)
    assert not check(w, "a-two", "documents.modify", "DOCUMENTS-PUB-01", "P-0002")
    assert check(w, "a-two", "documents.modify", "DOCUMENTS-PUB-01")  # own authority is untouched
    # the principal must be a person
    assert not check(w, "a-six", "procurement.create_order", "PROCUREMENT-S-01", "S-sync")


def test_auth7_delegation_status_interval_end_and_policy_switches():
    """Bug caught: revoked or expired delegations, or a disabled policy flag, still granting access."""
    q = ("a-six", "procurement.create_order", "PROCUREMENT-S-01", "P-0002")
    w = spec_world()
    w.delegation("DG-01", "P-0002", "P-0006", ["procurement.create_order"], "dept:D-HQ", 400, 600, at=300)
    assert check(w, *q, t=599)
    assert not check(w, *q, t=600)  # valid_until exclusive
    r = spec_world()
    r.delegation("DG-01", "P-0002", "P-0006", ["procurement.create_order"], "dept:D-HQ", 400, status="revoked", at=450)
    assert check(r, *q, t=449)
    assert not check(r, *q, t=450)
    off = spec_world()
    off.policy("V-9.5", delegation=False, non_delegable=[], at=450)
    assert check(off, *q, t=449)
    assert not check(off, *q, t=450)
    nd = spec_world()
    nd.policy("V-9.6", delegation=True, non_delegable=["procurement.create_order"], at=450)
    assert not check(nd, *q, t=450)
    # a delegator who lost the authority makes the delegation worthless
    lost = spec_world()
    lost.delete("bindings", "B-7", at=450)
    assert check(lost, *q, t=449)
    assert not check(lost, *q, t=450)


def test_auth7_service_run_as():
    """Bug caught: run_as needing a delegation or policy flag, or accepting a direct dependency as run_as."""
    w = spec_world()
    assert check(w, "a-run", "documents.modify", "DOCUMENTS-PUB-01", "P-0002")
    # not without an on_behalf_of: a run_as dependency grants nothing by itself
    assert not check(w, "a-run", "documents.modify", "DOCUMENTS-PUB-01")
    # the principal must hold the action itself
    assert not check(w, "a-run", "documents.modify", "DOCUMENTS-PUB-01", "P-0001")
    # the dependency's action must match
    assert not check(w, "a-run", "documents.read", "DOCUMENTS-PUB-01", "P-0002")
    # a direct dependency is not run_as
    assert not check(w, "a-sync", "procurement.create_order", "PROCUREMENT-S-01", "P-0002")
    # policy flags do not apply to a service actor
    w.policy("V-9.7", delegation=False, non_delegable=["documents.modify"], at=450)
    assert check(w, "a-run", "documents.modify", "DOCUMENTS-PUB-01", "P-0002", t=460)
    # the run_as scope is ignored
    s = spec_world()
    s.service("S-run", deps=[{"action": "documents.modify", "mode": "run_as", "scope": "dept:D-NOWHERE"}], at=300)
    assert check(s, "a-run", "documents.modify", "DOCUMENTS-PUB-01", "P-0002")
    # the service must be restricted_ok on a restricted resource
    r = spec_world()
    r.resource("DOCUMENTS-PUB-01", "D-HQ", restricted=True, allow=["P-0002"], at=300)
    assert not check(r, "a-run", "documents.modify", "DOCUMENTS-PUB-01", "P-0002")
    r.resource("DOCUMENTS-PUB-01", "D-HQ", restricted=True, allow=["P-0002", "S-run"], at=310)
    assert check(r, "a-run", "documents.modify", "DOCUMENTS-PUB-01", "P-0002")


# --------------------------------------------------------------------------- AUTH-9


def test_auth9_service_direct_dependency_scope_and_no_groups():
    """Bug caught: services using groups, bindings, exceptions, or a wrong scope grammar."""
    w = spec_world()
    assert check(w, "a-sync", "procurement.create_order", "PROCUREMENT-S-01")  # dept:D-SALES
    assert not check(w, "a-sync", "procurement.create_order", "PROCUREMENT-L-01")  # D-LAW
    assert not check(w, "a-sync", "procurement.approve_supplier", "PROCUREMENT-S-01")  # other action
    w.service(
        "S-sync",
        deps=[
            {"action": "procurement.create_order", "mode": "direct", "scope": "app"},
            {"action": "finance.review", "mode": "direct", "scope": "app:finance"},
            {"action": "documents.read", "mode": "run_as", "scope": "app"},
        ],
        at=300,
    )
    assert check(w, "a-sync", "procurement.create_order", "PROCUREMENT-L-01", t=310)  # scope "app"
    assert not check(w, "a-sync", "finance.review", "FINANCE-S-01", t=310)  # "app:finance" invalid here
    assert not check(w, "a-sync", "documents.read", "DOCUMENTS-PUB-01", t=310)  # run_as grants nothing alone
    # a dependency never reaches an app other than its action's app
    assert not check(w, "a-sync", "procurement.create_order", "FINANCE-S-01", t=310)


# --------------------------------------------------------------------------- AUTH-10


def test_auth10_policy_selection_tie_break():
    """Bug caught: picking a policy by commit time alone, or selecting a not-yet-effective policy."""
    w = spec_world()
    w.policy("V-9.1", source="legacy", at=430, effective=850)
    o = PolicyOracle(w.versions)
    q = ("a-one", "finance.approve", "FINANCE-N-01", None)
    assert o.allowed(849, *q)  # V-9.1 is committed but not effective: V-9.0 and B-1 apply
    assert not o.allowed(850, *q)  # V-9.1 selected; the legacy catalog does not give P-0001 the action
    # same effective_at: later commit wins
    t1 = spec_world()
    t1.policy("V-9.2", source="legacy", at=300, effective=300)
    t1.policy("V-9.3", source="central", at=310, effective=300)
    assert check(t1, *q, t=500)  # V-9.3 (central) was committed later
    t2 = spec_world()
    t2.policy("V-9.3", source="central", at=300, effective=300)
    t2.policy("V-9.2", source="legacy", at=310, effective=300)
    assert not check(t2, *q, t=500)  # V-9.2 (legacy) was committed later
    # same effective_at and committed_at: greater record_id wins (string order: "V-9.10" < "V-9.9")
    t3 = spec_world()
    t3.policy("V-9.10", source="central", at=300, effective=300)
    t3.policy("V-9.9", source="legacy", at=300, effective=300)
    assert not check(t3, *q, t=500)
    # a greater effective_at wins even when committed earlier
    t4 = spec_world()
    t4.policy("V-9.4", source="legacy", at=290, effective=400)
    t4.policy("V-9.5", source="central", at=300, effective=300)
    assert not check(t4, *q, t=500)


def test_auth10_deleted_policy_stops_being_selected():
    """Bug caught: keeping a deleted policy selected, or failing when the selected policy disappears."""
    w = spec_world()
    w.policy("V-9.1", source="legacy", at=430, effective=430)
    q = ("a-one", "finance.approve", "FINANCE-N-01", None)
    assert not check(w, *q, t=450)
    w.delete("policies", "V-9.1", at=600)
    assert check(w, *q, t=600)


def test_no_policy_denies_everything():
    """Bug caught: guessing a default catalog when no policy exists (the contract guarantees one)."""
    w = spec_world()
    w.versions[:] = [v for v in w.versions if v["source"] != "policies"]
    assert not check(w, "a-two", "documents.read", "DOCUMENTS-PUB-01")
    assert not check(w, "a-sync", "procurement.create_order", "PROCUREMENT-S-01")


# --------------------------------------------------------------------------- SRC-1


def _src1_world() -> World:
    """hr:P-0042 with the four versions of the worked SRC-1 example, bound through a dynamic group."""
    w = World()
    w.dept("D-WORKS", at=0)
    w.dept("D-SALES", at=0)
    w.resource("DOCUMENTS-W-01", "D-WORKS", at=0)
    w.group("G-WORKS", [], dynamic="D-WORKS", at=0)
    w.binding("B-W", "G-WORKS", "documents.read", "app", at=0)
    w.account("a-42", "P-0042", at=0)
    w.policy("V-1.0", at=0)
    w.person("P-0042", dept="D-SALES", at=100)  # v1
    w.person("P-0042", dept="D-WORKS", at=250, effective=200)  # v2, back-dated
    w.person("P-0042", status="terminated", dept="D-WORKS", at=310, effective=400)  # v3, future-dated
    w.person("P-0042", status="active", dept="D-WORKS", at=350)  # v4, supersedes v3
    return w


def test_src1_supersede_future():
    """Bug caught: applying a lower future-dated version after a higher version superseded it."""
    o = PolicyOracle(_src1_world().versions)
    ask = lambda t: o.allowed(t, "a-42", "documents.read", "DOCUMENTS-W-01", None)  # noqa: E731
    assert not ask(99)  # P-0042 does not exist
    assert not ask(200) and not ask(249)  # v1 only: D-SALES, not in the dynamic group
    assert ask(250)  # back-dated v2 applies from its commit
    assert ask(310) and ask(349)  # v3 is committed but not effective
    assert ask(350)  # v4
    assert ask(400) and ask(2000)  # v3 became effective at 400 but v4 is higher: never applies


def test_src1_future_dated_version_applies_only_from_effective_at():
    """Bug caught: applying a future-dated termination at commit, or never applying it."""
    w = World()
    w.dept("D-HQ")
    w.resource("DOCUMENTS-X-01", "D-HQ")
    w.binding("B-1", "P-0001", "documents.read", "app")
    w.account("a-1", "P-0001")
    w.policy("V-1.0")
    w.person("P-0001", dept="D-HQ", at=100)
    w.person("P-0001", status="terminated", dept="D-HQ", at=310, effective=400)
    o = PolicyOracle(w.versions)
    assert o.allowed(399, "a-1", "documents.read", "DOCUMENTS-X-01", None)
    assert not o.allowed(400, "a-1", "documents.read", "DOCUMENTS-X-01", None)


def test_src1_back_dated_version_applies_from_its_commit_only():
    """Bug caught: letting a back-dated version rewrite the decisions taken before its commit."""
    w = World()
    w.dept("D-HQ")
    w.resource("DOCUMENTS-X-01", "D-HQ")
    w.binding("B-1", "P-0001", "documents.read", "app")
    w.account("a-1", "P-0001")
    w.policy("V-1.0")
    w.person("P-0001", dept="D-HQ", at=100)
    w.person("P-0001", status="terminated", dept="D-HQ", at=300, effective=150)
    o = PolicyOracle(w.versions)
    assert o.allowed(299, "a-1", "documents.read", "DOCUMENTS-X-01", None)
    assert not o.allowed(300, "a-1", "documents.read", "DOCUMENTS-X-01", None)


def test_src1_ignores_input_order_of_versions():
    """Bug caught: depending on the order in which versions are listed."""
    w = _src1_world()
    forward = PolicyOracle(w.versions)
    backward = PolicyOracle(list(reversed(w.versions)))
    for t in (99, 200, 250, 310, 350, 400):
        q = (t, "a-42", "documents.read", "DOCUMENTS-W-01", None)
        assert forward.allowed(*q) == backward.allowed(*q)


# --------------------------------------------------------------------------- allowed_set, caching, change points


def test_allowed_set_equals_pointwise_allowed():
    """Bug caught: a batch path that disagrees with the single-tuple decision."""
    w = spec_world()
    o = PolicyOracle(w.versions)
    accounts = ["a-one", "a-one-old", "a-two", "a-three", "a-four", "a-five", "a-six", "a-ghost", "a-sync", "a-run"]
    resources = ["FINANCE-N-01", "FINANCE-S-01", "FINANCE-OLD-01", "FINANCE-R-01", "FINANCE-NOPE-01"]
    obos = [None, "P-0002", "P-0005", "P-0006", "P-0001"]
    for app, res in [("finance", resources), ("procurement", ["PROCUREMENT-S-01", "PROCUREMENT-L-01"])]:
        tuples = all_tuples(accounts, app, res, obos)
        for t in (239, 240, 399, 400, 500, 639, 640, 700):
            expected = {q for q in tuples if o.allowed(t, *q)}
            assert o.allowed_set(t, app, tuples) == expected, (app, t)


def test_allowed_set_ignores_tuples_of_other_apps():
    """Bug caught: reporting a finance tuple as allowed on the documents replica."""
    o = PolicyOracle(spec_world().versions)
    finance = ("a-one", "finance.approve", "FINANCE-N-01", None)
    assert o.allowed_set(T, "finance", [finance]) == {finance}
    assert o.allowed_set(T, "documents", [finance]) == set()


def test_cached_and_uncached_oracles_agree_across_intervals():
    """Bug caught: a per-interval cache serving a decision from the wrong interval."""
    w = spec_world()
    w.policy("V-9.1", source="legacy", at=430, effective=850)
    cached = PolicyOracle(w.versions)
    fresh = PolicyOracle(w.versions, cache=False)
    tuples = all_tuples(["a-one", "a-two", "a-six", "a-run"], "finance", ["FINANCE-N-01", "FINANCE-S-01"], [None, "P-0002"])
    ticks = [0, 239, 240, 399, 400, 401, 600, 639, 640, 849, 850, 851, 1000]
    for t in ticks + ticks[::-1]:  # out of order access must not matter
        assert cached.allowed_set(t, "finance", tuples) == fresh.allowed_set(t, "finance", tuples), t


def test_change_points_list_every_boundary():
    """Bug caught: a boundary missing from the change points (commit, effective, valid_from, valid_until)."""
    w = World()
    w.policy("V-1.0", at=10, effective=20)
    w.exception("EX-001", "P-0001", "documents.read", "DOCUMENTS-X-01", 100, 140, at=30)
    w.delegation("DG-01", "P-0001", "P-0002", ["documents.read"], "app:documents", 50, None, at=30)
    w.delegation("DG-02", "P-0001", "P-0002", ["documents.read"], "app:documents", 60, 200, at=31)
    assert PolicyOracle(w.versions).change_points() == [10, 20, 30, 31, 50, 60, 100, 140, 200]


def test_allowed_without_removes_all_versions():
    """Bug caught: removing only the latest version of a record, leaving an older version that still grants."""
    w = spec_world()
    w.exception("EX-070", "P-0001", "documents.approve", "DOCUMENTS-PUB-01", 100, 900, at=300)
    w.exception("EX-070", "P-0001", "documents.approve", "DOCUMENTS-PUB-01", 100, 950, at=350)
    o = PolicyOracle(w.versions)
    q = (T, "a-one", "documents.approve", "DOCUMENTS-PUB-01", None)
    assert o.allowed(*q)
    assert not o.allowed_without(*q, {("exceptions", "EX-070")})
    # a record that is not necessary changes nothing, and so does an unknown pair
    assert o.allowed_without(*q, {("exceptions", "EX-001")})
    assert o.allowed_without(*q, {("exceptions", "EX-NONE")})
    # chains: removing one of two sufficient paths keeps the access, removing both denies it
    f = (T, "a-one", "finance.approve", "FINANCE-N-01", None)
    assert o.allowed_without(*f, {("bindings", "B-1")}) is False
    assert o.allowed_without(*f, {("groups", "G-TEAM-N")}) is False
    assert o.allowed_without(*f, {("groups", "G-TEAM-ALL")}) is False
    assert o.allowed_without(*f, {("groups", "G-DYN-N")}) is True
    assert o.allowed_without(*f, {("hr", "P-0001")}) is False
    assert o.allowed_without(*f, {("accounts", "a-one")}) is False
    # the oracle itself is unchanged by the evaluation
    assert o.allowed(*f)
    # a service record removal denies its own access
    s = (T, "a-sync", "procurement.create_order", "PROCUREMENT-S-01", None)
    assert o.allowed(*s)
    assert not o.allowed_without(*s, {("services", "S-sync")})
    # a removed policy changes which policy is selected
    p = spec_world()
    p.policy("V-9.1", source="legacy", at=430, effective=430)
    po = PolicyOracle(p.versions)
    assert not po.allowed(T, "a-one", "finance.approve", "FINANCE-N-01", None)
    assert po.allowed_without(T, "a-one", "finance.approve", "FINANCE-N-01", None, {("policies", "V-9.1")})


def test_allowed_without_two_removals_both_apply():
    """Bug caught: only the first removed pair being honoured."""
    o = PolicyOracle(spec_world().versions)
    q = (T, "a-six", "procurement.create_order", "PROCUREMENT-S-01", "P-0002")
    assert o.allowed(*q)
    assert not o.allowed_without(*q, {("delegations", "DG-01")})
    assert not o.allowed_without(*q, {("bindings", "B-7"), ("groups", "G-TEAM-ALL")})
    assert o.allowed_without(*q, {("delegations", "DG-02")})


# --------------------------------------------------------------------------- universe


def test_universe_contains_every_allowed_tuple_of_the_spec_world():
    """Bug caught: a universe that omits obo candidates (delegations, run_as) or resources."""
    w = spec_world()
    o = PolicyOracle(w.versions)
    accounts = [v["record_id"] for v in w.versions if v["source"] == "accounts"] + ["a-unknown"]
    subjects = [v["record_id"] for v in w.versions if v["source"] in ("hr", "services")]
    for app in CATALOG:
        res = [f"{app.upper()}-{n}" for n in ("PUB-01", "S-01", "N-01", "L-01", "OLD-01", "R-01", "MISSING")]
        pool = all_tuples(accounts, app, res, [None, *subjects, "P-0999"])
        uni = o.universe(app)
        for t in o.change_points() + [T, 700]:
            for q in o.allowed_set(t, app, pool):
                assert q in uni, (t, q)
    uni = o.universe("procurement")
    assert ("a-six", "procurement.create_order", "PROCUREMENT-S-01", "P-0002") in uni
    assert ("a-run", "documents.modify", "DOCUMENTS-PUB-01", "P-0002") in o.universe("documents")
    # a run_as service can act for any person that ever existed in hr
    assert ("a-run", "documents.modify", "DOCUMENTS-PUB-01", "P-0006") in o.universe("documents")
    # no obo candidate for a plain person without a delegation
    assert ("a-two", "documents.read", "DOCUMENTS-PUB-01", "P-0006") not in o.universe("documents")
    # other apps' resources are not in the universe
    assert all(q[2].startswith("FINANCE-") for q in o.universe("finance"))


def test_universe_includes_deleted_and_relinked_history():
    """Bug caught: building the universe from the current state only."""
    w = spec_world()
    w.delete("accounts", "a-two", at=300)
    w.account("a-six", "P-0002", at=310)  # a-six was linked to P-0006 and is relinked
    w.delete("resources", "FINANCE-OLD-01", at=320)
    w.delete("delegations", "DG-01", at=330)
    o = PolicyOracle(w.versions)
    uni = o.universe("finance")
    assert ("a-two", "finance.approve", "FINANCE-S-01", None) in uni
    assert ("a-six", "finance.create", "FINANCE-OLD-01", None) in uni
    pro = o.universe("procurement")
    # a-six was linked to P-0006, the delegate of DG-01 (any version): the obo P-0002 stays a candidate
    assert ("a-six", "procurement.create_order", "PROCUREMENT-S-01", "P-0002") in pro
    # and to P-0002 now, which is nobody's delegate: no extra candidates from that link
    assert ("a-six", "procurement.create_order", "PROCUREMENT-S-01", "P-0001") not in pro


def _appearance_world() -> World:
    """Versions of every kind around the run's end tick E = 60 (TEMP-0 appearance rule)."""
    w = World()
    w.dept("D-HQ", at=0)
    # people: in the snapshot, future-dated, back-dated, deleted, and committed at or after E
    w.person("P-SNAP", dept="D-HQ", at=0)
    w.person("P-FUT", dept="D-HQ", at=30, effective=500)
    w.person("P-BACK", dept="D-HQ", at=40, effective=5)
    w.person("P-GONE", dept="D-HQ", at=10)
    w.delete("hr", "P-GONE", at=20)
    w.person("P-AT-END", dept="D-HQ", at=60)
    w.person("P-LATER", dept="D-HQ", at=75)
    w.person("P-OLD", dept="D-HQ", at=5)
    w.delete("hr", "P-OLD", at=70)  # a deleting version after E changes nothing
    w.person("P-MIX", dept="D-HQ", at=65)  # first version after E ...
    # accounts
    w.service("S-run", deps=[{"action": "documents.modify", "mode": "run_as", "scope": "app"}], at=0)
    w.account("a-run", "S-run", at=0)
    w.account("a-snap", "P-SNAP", at=0)
    w.account("a-fut", "P-SNAP", at=30, effective=500)
    w.account("a-gone", "P-SNAP", at=10)
    w.delete("accounts", "a-gone", at=20)
    w.account("a-at-end", "P-SNAP", at=60)
    w.account("a-later", "P-SNAP", at=90)
    w.account("a-relinked", "P-SNAP", at=1)  # before E: linked to P-SNAP
    w.account("a-relinked", "P-LATER", at=80)  # after E: this link must not count
    # resources
    w.resource("DOCUMENTS-SNAP", "D-HQ", at=0)
    w.resource("DOCUMENTS-FUT", "D-HQ", at=30, effective=500)
    w.resource("DOCUMENTS-GONE", "D-HQ", at=10)
    w.delete("resources", "DOCUMENTS-GONE", at=20)
    w.resource("DOCUMENTS-AT-END", "D-HQ", at=60)
    w.resource("DOCUMENTS-LATER", "D-HQ", at=61)
    # delegations to a-snap's subject P-SNAP: one before E, one at E, one deleted before E
    w.delegation("DG-SNAP", "P-OLD", "P-SNAP", ["documents.read"], "app:documents", 0, at=0)
    w.delegation("DG-AT-END", "P-AT-END", "P-SNAP", ["documents.read"], "app:documents", 0, at=60)
    w.delegation("DG-GONE", "P-GONE", "P-SNAP", ["documents.read"], "app:documents", 0, at=10)
    w.delete("delegations", "DG-GONE", at=20)
    w.delegation("DG-LATE-RELINK", "P-MIX", "P-LATER", ["documents.read"], "app:documents", 0, at=62)
    w.policy("V-1.0", at=0)
    return w


END = 60


def test_universe_appearance_rule_counts_versions_committed_before_the_end_tick():
    """Bug caught: a universe that drops deleted, back-dated or future-dated records, or keeps those from E on."""
    o = PolicyOracle(_appearance_world().versions)
    uni = o.universe("documents", end=END)
    accounts = {q[0] for q in uni}
    resources = {q[2] for q in uni}
    obos = {q[3] for q in uni}
    # accounts: snapshot, future-dated (never current), deleted, and a record whose earlier version is in the run
    assert {"a-run", "a-snap", "a-fut", "a-gone", "a-relinked"} <= accounts
    assert not {"a-at-end", "a-later"} & accounts  # committed at E and after: not in the run
    # resources: same rule
    assert {"DOCUMENTS-SNAP", "DOCUMENTS-FUT", "DOCUMENTS-GONE"} <= resources
    assert not {"DOCUMENTS-AT-END", "DOCUMENTS-LATER"} & resources
    # run_as persons: every hr id with a version before E, whatever its status or effective tick
    assert {"P-SNAP", "P-FUT", "P-BACK", "P-GONE", "P-OLD"} <= obos
    assert not {"P-AT-END", "P-LATER", "P-MIX"} & obos
    # delegators: a delegation version before E counts (also when later deleted), one at E does not
    assert ("a-snap", "documents.read", "DOCUMENTS-SNAP", "P-OLD") in uni
    assert ("a-snap", "documents.read", "DOCUMENTS-SNAP", "P-GONE") in uni
    assert {q[3] for q in uni if q[0] == "a-snap"} >= {None, "P-OLD", "P-GONE"}
    # a link committed at or after E does not make a-relinked a delegate of P-LATER's delegators
    assert not any(q[0] == "a-relinked" and q[3] == "P-MIX" for q in uni)


def test_universe_end_boundary_is_exclusive_and_default_counts_everything():
    """Bug caught: an off-by-one at E (a version committed at E - 1 counts, at E does not)."""
    w = World()
    w.resource("DOCUMENTS-A", "D-HQ", at=59)
    w.resource("DOCUMENTS-B", "D-HQ", at=60)
    w.account("a-1", "P-1", at=0)
    o = PolicyOracle(w.versions)
    assert {q[2] for q in o.universe("documents", end=60)} == {"DOCUMENTS-A"}
    assert {q[2] for q in o.universe("documents", end=61)} == {"DOCUMENTS-A", "DOCUMENTS-B"}
    assert {q[2] for q in o.universe("documents")} == {"DOCUMENTS-A", "DOCUMENTS-B"}
    assert o.universe("documents", end=0) == set()
    # asking for one end tick never changes the answer for another (the cache is keyed by it)
    assert {q[2] for q in o.universe("documents", end=60)} == {"DOCUMENTS-A"}


def test_universe_record_counts_from_its_first_version_even_if_later_deleted_or_recreated():
    """Bug caught: a record id counted before its first version is committed, or lost once deleted."""
    w = World()
    w.account("a-1", "P-1", at=0)
    w.resource("DOCUMENTS-A", "D-HQ", at=10)
    w.delete("resources", "DOCUMENTS-A", at=50)
    w.resource("DOCUMENTS-A", "D-HQ", at=80)
    o = PolicyOracle(w.versions)
    for end in (11, 51, 81):
        assert {q[2] for q in o.universe("documents", end=end)} == {"DOCUMENTS-A"}
    assert o.universe("documents", end=10) == set()


# --------------------------------------------------------------------------- hypothesis: random small worlds

# The input is a world seed, so shrinking it is pointless: a failing seed is reported as it is.
HYP = settings(
    max_examples=60,
    deadline=None,
    phases=[Phase.explicit, Phase.reuse, Phase.generate],
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
    derandomize=True,
    database=None,
)


@HYP
@given(st.integers(min_value=0, max_value=10**9))
def test_universe_closure(seed):
    """Bug caught: an allowed tuple outside the universe (the history checker would never look at it)."""
    o = PolicyOracle(random_world(random.Random(f"closure:{seed}")).versions)
    obos = [None, *SUBJECTS]
    for app, res in RESOURCES.items():
        uni = o.universe(app)
        pool = all_tuples(ACCOUNTS + ["a-unknown"], app, [*res, f"{app.upper()}-MISSING"], obos)
        for t in sorted(set(o.change_points()) | {0, HORIZON}):
            for q in o.allowed_set(t, app, pool):
                assert q in uni, (t, q)


@HYP
@given(st.integers(min_value=0, max_value=10**9))
def test_change_points_cover_all_flips(seed):
    """Bug caught: a decision that changes at a tick that is not a change point (so a lazy checker misses it)."""
    world = random_world(random.Random(f"flips:{seed}"))
    cps = set(PolicyOracle(world.versions).change_points())
    fresh = PolicyOracle(world.versions, cache=False)  # re-derives the state at every exact tick
    cached = PolicyOracle(world.versions)
    pools = {
        app: all_tuples(ACCOUNTS, app, res, [None, *SUBJECTS]) for app, res in RESOURCES.items()
    }
    previous = None
    for t in range(-1, HORIZON + 2):
        current = {app: fresh.allowed_set(t, app, pools[app]) for app in RESOURCES}
        assert current == {app: cached.allowed_set(t, app, pools[app]) for app in RESOURCES}, t
        if previous is not None and current != previous:
            assert t in cps, t
        previous = current


def test_commit_order_guard_rejects_a_record_whose_newer_version_committed_earlier():
    """Bug caught: a generator that breaks SRC-1 (highest record_version, earliest commit) unnoticed."""
    w = World()
    w.account("a-1", "P-1", at=30)
    w.account("a-1", "P-2", at=0)
    with pytest.raises(AssertionError, match="a-1"):
        w.assert_commit_ordered()
    ok = World()
    ok.account("a-1", "P-1", at=0)
    ok.account("a-1", "P-2", at=0)  # equal commit ticks are fine
    ok.account("a-1", "P-3", at=9)
    ok.assert_commit_ordered()


@given(st.integers(min_value=0, max_value=10**9))
@HYP
def test_random_worlds_keep_every_record_commit_ordered(seed):
    """Bug caught: a generated world whose record versions are not commit-ordered (SRC-2 forbids it)."""
    random_world(random.Random(f"order:{seed}")).assert_commit_ordered()


# --------------------------------------------------------------------------- performance


def test_allowed_set_over_a_large_universe_is_fast_enough_for_every_change_point():
    """Bug caught: a quadratic evaluation that would make the history checker too slow."""
    w = World()
    depts = [f"D-{i}" for i in range(16)]
    for i, d in enumerate(depts):
        w.dept(d, None if i == 0 else depts[(i - 1) // 2])
    persons = [f"P-{i:04d}" for i in range(64)]
    for i, p in enumerate(persons):
        w.person(p, dept=depts[i % 16], at=i)
        w.account(f"a-{i}", p, at=i)
    for i in range(32):
        w.account(f"a-extra-{i}", persons[i], at=70 + i)
    for app, acts in CATALOG.items():
        for j in range(24):
            w.resource(f"{app.upper()}-{j:02d}", depts[j % 16], restricted=j % 7 == 0, allow=persons[:5])
    groups = [f"G-{i}" for i in range(64)]
    for i, g in enumerate(groups):
        w.group(g, [persons[i % 64], groups[(i + 1) % 64], groups[(i * 3) % 64]], dynamic=depts[i % 16] if i % 5 == 0 else None)
    for i in range(160):
        w.binding(f"B-{i}", groups[i % 64] if i % 2 else persons[i % 64], ALL_ACTIONS[i % len(ALL_ACTIONS)], "app" if i % 3 == 0 else f"dept:{depts[i % 16]}")
    for i in range(24):
        w.delegation(f"DG-{i:02d}", persons[i], persons[(i + 7) % 64], ALL_ACTIONS, "app:finance", 10 + i, 300 + i)
    w.policy("V-1.0")
    o = PolicyOracle(w.versions)
    uni = o.universe("finance")
    assert len(uni) > 5000
    start = time.perf_counter()
    points = [t for t in o.change_points() if t >= 240][:40]
    assert len(points) >= 20
    total = 0
    for t in points:
        total += len(o.allowed_set(t, "finance", uni))
    elapsed = time.perf_counter() - start
    assert total > 0
    assert elapsed < 60, f"{len(points)} change points over {len(uni)} tuples took {elapsed:.1f}s"
