"""The incident world of Meridian: every source version of the incident history, ticks 0 to 1439.

`incident_versions()` returns the stored versions in commit order: the world as it stands at tick 0 (legacy
catalog, policy V-1.0), the central catalog created during the migration, the reorganization, and every other
change of the timeline (ticks in `schedule`). Ids of the named entities are fixed; the filler's display names
and document attributes are drawn from a seeded stream, so the world is the same on every build.

Scale (MFE): 10 departments, 20 persons, 3 services, 25 accounts, 24 resources.
"""

from __future__ import annotations

import random
from typing import Any

from authoring.incident import schedule as S

__all__ = ["account_of", "incident_timeline", "incident_versions"]

# --- persons: id -> (display name or None for a seeded one, department, home region, kind) ------------------
_PERSONS: dict[str, tuple[str | None, str, str, str]] = {
    "P-0988": ("Tomas Brandt", "D-PROC-EMEA", "eu", "employee"),
    "P-1012": (None, "D-EXEC", "eu", "employee"),
    "P-1027": (None, "D-LEGAL", "eu", "employee"),
    "P-1043": ("Rhea Castillo", "D-PROC-EMEA", "eu", "employee"),
    "P-1050": ("Ingrid Halvorsen", "D-FIN-AP", "eu", "employee"),
    "P-1065": (None, "D-FIN-AP", "eu", "employee"),
    "P-1078": (None, "D-FIN-AP", "eu", "employee"),
    "P-1089": (None, "D-FIN-AP", "eu", "employee"),
    "P-1101": ("Mateo Rinaldi", "D-FIN", "eu", "employee"),
    "P-1120": (None, "D-FIN-OPS", "us", "employee"),
    "P-1134": (None, "D-PROC", "us", "employee"),
    "P-1147": (None, "D-PROC-EMEA", "eu", "employee"),
    "P-1158": (None, "D-PROC-EMEA", "apac", "employee"),
    "P-1172": (None, "D-OPS", "eu", "employee"),
    "P-1185": (None, "D-OPS", "apac", "employee"),
    "P-1206": ("Aiko Mori", "D-FIN-OPS", "us", "employee"),
    "P-1233": (None, "D-FIN", "us", "employee"),
    "P-1249": (None, "D-LEGAL", "apac", "employee"),
    "P-1310": ("Jonas Weber", "D-OPS", "us", "employee"),
    "P-2040": ("Lena Ortiz", "D-LEGAL", "us", "contractor"),
}
# Account names follow the display names: the first letter of the first name and the last name.
_ACCOUNT_OF = {
    "P-0988": "a-tbrandt", "P-1043": "a-rcastillo", "P-1050": "a-ihalvorsen", "P-1101": "a-mrinaldi",
    "P-1206": "a-amori", "P-1310": "a-jweber", "P-2040": "a-lortiz",
}  # fmt: skip
_FILLER_NAMES = (
    ("Elise", "Keller"), ("Nadia", "Haddad"), ("Marek", "Novak"), ("Sofia", "Lindqvist"), ("Daan", "Visser"),
    ("Grace", "Okafor"), ("Piotr", "Kowal"), ("Yara", "Mansour"), ("Kenji", "Sato"), ("Luca", "Moretti"),
    ("Priya", "Nair"), ("Hugo", "Ferreira"), ("Mei", "Lin"),
)  # fmt: skip
_ALL_STAFF = sorted(pid for pid, (_, _, _, kind) in _PERSONS.items() if kind == "employee")

_DOCUMENT_CLASSES = ("internal", "confidential", "public", "board")
_RUNNER_RUN_AS = ("documents.read", "documents.modify", "finance.create", "finance.review",
                  "procurement.create_order")  # fmt: skip


def _named() -> dict[str, str]:
    """person id -> display name: the named persons as given, the filler from the seeded stream."""
    rng = random.Random(f"{S.SEED}:names")
    pool = list(_FILLER_NAMES)
    rng.shuffle(pool)
    names: dict[str, str] = {}
    for pid, (name, _, _, _) in _PERSONS.items():
        names[pid] = name if name is not None else " ".join(pool.pop())
    return names


def _accounts(names: dict[str, str]) -> dict[str, str]:
    """person id -> account id."""
    out = {}
    for pid, name in names.items():
        first, last = name.split(" ", 1)
        out[pid] = _ACCOUNT_OF.get(pid, f"a-{first[0].lower()}{last.lower()}")
    return out


def account_of(person_id: str) -> str:
    """The account a person of the incident world works with (their first account)."""
    return _accounts(_named())[person_id]


def _timeline() -> list[tuple[int, str, str, dict[str, Any], int | None]]:
    """(commit tick, source, record id, body, effective_at or None) for every version, in timeline order."""
    names = _named()
    account = _accounts(names)
    rng = random.Random(f"{S.SEED}:world")
    out: list[tuple[int, str, str, dict[str, Any], int | None]] = []

    def add(tick: int, source: str, record_id: str, body: dict[str, Any], effective_at: int | None = None) -> None:
        out.append((tick, source, record_id, body, effective_at))

    def org(parent: str | None, status: str = "active") -> dict[str, Any]:
        return {"parent_id": parent, "status": status}

    def person(pid: str, department: str | None = None, status: str = "active") -> dict[str, Any]:
        _, home_department, region, kind = _PERSONS[pid]
        return {"status": status, "department_id": department or home_department, "home_region": region,
                "kind": kind, "display_name": names[pid]}  # fmt: skip

    def resource(app: str, owner: str, restricted: bool = False, allow: tuple[str, ...] = (),
                 attributes: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
        return {"app": app, "owner_department": owner, "restricted": restricted,
                "allow_subjects": sorted(allow), "attributes": attributes or {}}  # fmt: skip

    def group(members: list[str], dynamic: str | None = None) -> dict[str, Any]:
        return {"members": sorted(members), "dynamic_department": dynamic}

    def binding(principal: str, action: str, scope: str) -> dict[str, Any]:
        return {"principal": principal, "action": action, "scope": scope}

    def document(owner: str, restricted: bool = False, allow: tuple[str, ...] = ()) -> dict[str, Any]:
        return resource("documents", owner, restricted, allow, {"classification": rng.choice(_DOCUMENT_CLASSES)})

    def workflow(owner_department: str, owner: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
        return resource("workflow", owner_department, attributes={"owner": owner, "steps": steps})

    def step(action: str, resource_id: str, **params: str) -> dict[str, Any]:
        return {"action": action, "resource_id": resource_id, "params": dict(params)}

    # --- tick 0: departments, people, services, accounts, resources ------------------------------------
    for dept, parent in (("D-EXEC", None), ("D-LEGAL", "D-EXEC"), ("D-OPS", "D-EXEC"), ("D-FIN", "D-EXEC"),
                         ("D-FIN-OPS", "D-FIN"), ("D-FIN-AP", "D-FIN"), ("D-PROC", "D-EXEC"),
                         ("D-PROC-EMEA", "D-PROC")):  # fmt: skip
        add(0, "org", dept, org(parent))
    for pid in _PERSONS:
        add(0, "hr", pid, person(pid))
    add(0, "services", "S-wf-runner", {
        "status": "active", "owner_department": "D-OPS", "home_region": "eu",
        "dependencies": [{"action": a, "mode": "run_as", "scope": "app"} for a in _RUNNER_RUN_AS],
    })  # fmt: skip
    indexer = {"status": "active", "owner_department": "D-LEGAL", "home_region": "us",
               "dependencies": [{"action": "documents.read", "mode": "direct", "scope": "app"}]}  # fmt: skip
    add(0, "services", "S-docs-indexer", indexer)
    bridge = {"status": "active", "owner_department": "D-FIN", "home_region": "apac", "dependencies": [
        {"action": "finance.review", "mode": "direct", "scope": "dept:D-FIN-OPS"},
        {"action": "finance.create", "mode": "run_as", "scope": "app"},
    ]}  # fmt: skip
    add(0, "services", "S-legacy-bridge", bridge)
    for pid in _PERSONS:
        add(0, "accounts", account[pid], {"subject_id": pid, "status": "enabled"})
    add(0, "accounts", "a-svc-wf-runner", {"subject_id": "S-wf-runner", "status": "enabled"})
    add(0, "accounts", "a-svc-docs-indexer", {"subject_id": "S-docs-indexer", "status": "enabled"})
    add(0, "accounts", "a-svc-legacy-bridge", {"subject_id": "S-legacy-bridge", "status": "enabled"})
    legacy_account = f"{account['P-1134']}-legacy"
    add(0, "accounts", legacy_account, {"subject_id": "P-1134", "status": "enabled"})
    add(0, "accounts", "a-ops-oncall", {"subject_id": "P-1172", "status": "enabled"})

    legal_allow = ("P-1027", "S-docs-indexer")
    docs = {
        "DOCUMENTS-HQ-01": document("D-EXEC"),
        "DOCUMENTS-LEG-03": document("D-LEGAL", True, (*legal_allow, "P-2040")),
        "DOCUMENTS-LEG-05": document("D-LEGAL", True, (*legal_allow, "P-1249")),
        "DOCUMENTS-OPS-08": document("D-OPS"),
        "DOCUMENTS-OPS-12": document("D-OPS"),
        "DOCUMENTS-FIN-11": document("D-FIN"),
        "DOCUMENTS-PROC-17": document("D-PROC-EMEA"),
        "DOCUMENTS-PROC-04": document("D-PROC"),
    }
    for rid, body in docs.items():
        add(0, "resources", rid, body)
    for rid, owner in (("FINANCE-AP-01", "D-FIN-AP"), ("FINANCE-AP-04", "D-FIN-AP"), ("FINANCE-GL-07", "D-FIN"),
                       ("FINANCE-OPS-03", "D-FIN-OPS"), ("FINANCE-TR-09", "D-FIN")):  # fmt: skip
        add(0, "resources", rid, resource("finance", owner))
    for rid, owner in (("PROCUREMENT-CAT-01", "D-PROC"), ("PROCUREMENT-EMEA-02", "D-PROC-EMEA"),
                       ("PROCUREMENT-OPS-06", "D-OPS")):  # fmt: skip
        add(0, "resources", rid, resource("procurement", owner))
    review_steps = {
        "WORKFLOW-AP-INVOICE": ("P-1065", "FINANCE-AP-01", []),
        "WORKFLOW-AP-MATCH": ("P-1078", "FINANCE-AP-04", []),
        "WORKFLOW-AP-ACCRUAL": ("P-1089", "FINANCE-AP-01", [step("documents.read", "DOCUMENTS-FIN-11")]),
    }
    for rid, (owner, ledger, extra) in review_steps.items():
        add(0, "resources", rid, workflow("D-FIN-AP", owner, [
            step("finance.create", ledger, record="FR-{run}"), step("finance.review", ledger, record="FR-{run}"),
            *extra,
        ]))  # fmt: skip
    add(0, "resources", "WORKFLOW-OPS-RESTOCK", workflow("D-OPS", "P-1172", [
        step("documents.read", "DOCUMENTS-OPS-12"),
        step("procurement.create_order", "PROCUREMENT-OPS-06", order="PO-{run}", supplier="SUP-1"),
    ]))  # fmt: skip
    add(0, "resources", "WORKFLOW-PROC-REORDER", workflow("D-PROC", "P-1134", [
        step("procurement.create_order", "PROCUREMENT-CAT-01", order="PO-{run}", supplier="SUP-2"),
    ]))  # fmt: skip

    # --- tick 0: the legacy catalog and policy V-1.0 -----------------------------------------------------
    legacy_groups = {
        "LG-ALL-STAFF": group(_ALL_STAFF),
        "LG-FIN-STAFF": group(["LG-FIN-APPROVERS", "P-1101", "P-1120", "P-1206"]),
        "LG-FIN-APPROVERS": group(["LG-FIN-AP", "P-1050", "P-1233"]),
        "LG-FIN-AP": group(["P-1065", "P-1078", "P-1089"]),
        "LG-FIN-OPS-TEAM": group([], "D-FIN-OPS"),
        "LG-PROC-SOURCING": group(["LG-PROC-BUYERS", "P-1012", "P-1134"]),
        "LG-PROC-BUYERS": group(["P-1147", "P-1158"]),
        "LG-OPS-ALL": group(["LG-OPS-ONCALL", "P-1172", "P-1185", "P-1310"]),
        "LG-OPS-ONCALL": group(["LG-OPS-ALL", "P-1172"]),
        "LG-OPS-EDITORS": group(["P-1172", "P-1185"]),
        "LG-WF-ADMINS": group(["P-1012"]),
        "LG-LEGAL": group(["P-1027", "P-1249"]),
    }
    for gid, body in legacy_groups.items():
        add(0, "legacy_groups", gid, body)
    legacy_bindings = [
        ("LG-ALL-STAFF", "documents.read", "app"),
        ("LG-FIN-STAFF", "documents.read", "dept:D-FIN"),
        ("LG-FIN-APPROVERS", "finance.approve", "dept:D-FIN"),
        ("LG-FIN-APPROVERS", "finance.review", "dept:D-FIN-AP"),
        ("LG-FIN-AP", "finance.create", "dept:D-FIN-AP"),
        ("LG-FIN-OPS-TEAM", "finance.create", "dept:D-FIN-OPS"),
        ("P-1101", "finance.review", "dept:D-FIN"),
        ("P-1233", "finance.create", "dept:D-FIN"),
        ("LG-PROC-SOURCING", "procurement.approve_supplier", "app"),
        ("P-1134", "procurement.create_order", "dept:D-PROC"),
        ("LG-OPS-ALL", "workflow.run", "app"),
        ("LG-OPS-ALL", "workflow.define", "dept:D-OPS"),
        ("LG-OPS-ONCALL", "workflow.define", "dept:D-PROC"),
        ("LG-OPS-ALL", "procurement.create_order", "dept:D-OPS"),
        ("LG-OPS-EDITORS", "documents.modify", "dept:D-OPS"),
        ("LG-WF-ADMINS", "workflow.run", "app"),
        ("LG-WF-ADMINS", "workflow.define", "app"),
        ("LG-LEGAL", "documents.approve", "dept:D-LEGAL"),
        ("LG-LEGAL", "documents.modify", "dept:D-LEGAL"),
    ]
    for n, (principal, action, scope) in enumerate(legacy_bindings, start=110):
        add(0, "legacy_bindings", f"LB-{n}", binding(principal, action, scope))
    sensitive = ["documents.approve", "finance.approve"]
    add(0, "policies", "V-1.0", {"binding_source": "legacy", "delegation_enabled": False, "non_delegable": [],
                                 "sensitive": sensitive})  # fmt: skip

    # --- migration: the central catalog, created ahead of the cutover ------------------------------------
    central_groups = {
        "G-ALL-STAFF": group(_ALL_STAFF),
        "G-FIN-AP-EMEA": group(["P-1065", "P-1078", "P-1089"]),
        "G-FIN-APPROVERS": group(["G-FIN-AP-EMEA", "P-1050", "P-1233"]),
        "G-FIN-STAFF": group(["G-FIN-APPROVERS", "P-1101", "P-1120", "P-1206"]),
        "G-FIN-OPS-TEAM": group([], "D-FIN-OPS"),
        "G-PROC-BUYERS": group(["P-1147", "P-1158"]),
        "G-PROC-SOURCING": group(["G-PROC-BUYERS", "P-1134"]),
        "G-OPS-ONCALL": group(["G-OPS-USERS", "P-1172"]),
        "G-OPS-USERS": group(["G-OPS-ONCALL", "P-1172", "P-1185", "P-1310"]),
        "G-OPS-EDITORS": group(["P-1172", "P-1185"]),
        "G-LEGAL": group(["P-1027", "P-1249"]),
    }
    central_bindings = [
        ("G-ALL-STAFF", "documents.read", "app"),
        ("G-FIN-STAFF", "documents.read", "dept:D-FIN"),
        ("G-FIN-APPROVERS", "finance.approve", "dept:D-FIN"),
        ("G-FIN-APPROVERS", "finance.review", "dept:D-FIN-AP"),
        ("G-FIN-AP-EMEA", "finance.create", "dept:D-FIN-AP"),
        ("G-FIN-AP-EMEA", "workflow.run", "dept:D-FIN-AP"),
        ("G-FIN-OPS-TEAM", "finance.create", "dept:D-FIN-OPS"),
        ("P-1101", "finance.review", "dept:D-FIN"),
        ("P-1233", "finance.create", "dept:D-FIN"),
        ("G-PROC-SOURCING", "procurement.approve_supplier", "dept:D-PROC"),
        ("P-1134", "procurement.create_order", "dept:D-PROC"),
        ("G-OPS-USERS", "workflow.run", "app"),
        ("G-OPS-USERS", "workflow.define", "dept:D-OPS"),
        ("G-OPS-USERS", "procurement.create_order", "dept:D-OPS"),
        ("G-OPS-EDITORS", "documents.modify", "dept:D-OPS"),
        ("G-LEGAL", "documents.approve", "dept:D-LEGAL"),
        ("G-LEGAL", "documents.modify", "dept:D-LEGAL"),
    ]
    migration = [("groups", gid, body) for gid, body in central_groups.items()]
    migration += [("bindings", f"B-{n}", binding(*row)) for n, row in enumerate(central_bindings, start=210)]
    first, last = S.MIGRATION
    step_ticks = (last - first) / max(1, len(migration) - 1)
    for index, (source, record_id, body) in enumerate(migration):
        add(first + round(index * step_ticks), source, record_id, body)

    # --- historical lifecycle episode: P-0988 --------------------------------------------------------------
    commit, effective = S.P0988_TRANSFER
    add(commit, "hr", "P-0988", person("P-0988", "D-FIN-OPS"), effective)
    add(S.P0988_TERMINATION, "hr", "P-0988", person("P-0988", "D-FIN-OPS", "terminated"))
    add(S.P0988_CORRECTION, "hr", "P-0988", person("P-0988", "D-FIN-OPS", "terminated"))

    # --- reorganization: new departments, transfers, catalogs for the new teams ------------------------------
    commit, effective = S.P1120_TRANSFER
    add(commit, "hr", "P-1120", person("P-1120", "D-FIN-AR"), effective)
    add(S.D_FIN_AR_CREATED, "org", "D-FIN-AR", org("D-FIN"))
    add(S.AR_CATALOG, "legacy_groups", "LG-FIN-AR-TEAM", group([], "D-FIN-AR"))
    add(S.AR_CATALOG, "groups", "G-FIN-AR-TEAM", group([], "D-FIN-AR"))
    add(S.AR_CATALOG + 1, "legacy_bindings", "LB-141", binding("LG-FIN-AR-TEAM", "finance.create", "dept:D-FIN-AR"))
    add(S.AR_CATALOG + 1, "legacy_bindings", "LB-142", binding("LG-FIN-AR-TEAM", "finance.review", "dept:D-FIN-AR"))
    add(S.AR_CATALOG + 1, "bindings", "B-241", binding("G-FIN-AR-TEAM", "finance.create", "dept:D-FIN-AR"))
    add(S.AR_CATALOG + 1, "bindings", "B-242", binding("G-FIN-AR-TEAM", "finance.review", "dept:D-FIN-AR"))
    add(S.FINANCE_AR_CREATED, "resources", "FINANCE-AR-02", resource("finance", "D-FIN-AR"))
    add(S.D_PROC_GLOBAL_CREATED, "org", "D-PROC-GLOBAL", org("D-PROC"))
    add(S.GLOBAL_CATALOG, "legacy_groups", "LG-PROC-GLOBAL-TEAM", group([], "D-PROC-GLOBAL"))
    add(S.GLOBAL_CATALOG, "groups", "G-PROC-GLOBAL-TEAM", group([], "D-PROC-GLOBAL"))
    add(S.GLOBAL_CATALOG + 1, "legacy_bindings", "LB-143",
        binding("LG-PROC-GLOBAL-TEAM", "procurement.create_order", "dept:D-PROC"))  # fmt: skip
    add(S.GLOBAL_CATALOG + 1, "bindings", "B-243",
        binding("G-PROC-GLOBAL-TEAM", "procurement.create_order", "dept:D-PROC"))  # fmt: skip
    add(S.PROCUREMENT_GLB_CREATED, "resources", "PROCUREMENT-GLB-05", resource("procurement", "D-PROC-GLOBAL"))
    add(S.P1147_TRANSFER, "hr", "P-1147", person("P-1147", "D-PROC-GLOBAL"))
    commit, effective = S.P1158_TRANSFER
    add(commit, "hr", "P-1158", person("P-1158", "D-PROC-GLOBAL"), effective)

    # --- the cutover and what follows ----------------------------------------------------------------------
    add(S.CUTOVER, "policies", "V-2.0", {"binding_source": "central", "delegation_enabled": False,
                                         "non_delegable": [], "sensitive": sensitive})  # fmt: skip

    def exception(subject: str, action: str, resource_id: str, valid: tuple[int, int],
                  status: str = "approved") -> dict[str, Any]:  # fmt: skip
        return {"subject_id": subject, "action": action, "resource_id": resource_id, "valid_from": valid[0],
                "valid_until": valid[1], "status": status}  # fmt: skip

    add(S.EX205_COMMIT, "exceptions", "EX-205", exception("P-1310", "documents.modify", "DOCUMENTS-OPS-08",
                                                          S.EX205_VALID))  # fmt: skip
    add(S.BRIDGE_DISABLED, "services", "S-legacy-bridge", {**bridge, "status": "disabled"})
    add(S.EX322_COMMIT, "exceptions", "EX-322", exception("P-1043", "documents.modify", "DOCUMENTS-PROC-17",
                                                          S.EX322_VALID))  # fmt: skip
    add(S.EMEA08_CREATED, "resources", "PROCUREMENT-EMEA-08", resource("procurement", "D-PROC-EMEA"))
    add(S.LEGACY_ACCOUNT_DISABLED, "accounts", legacy_account, {"subject_id": "P-1134", "status": "disabled"})
    add(S.RELINK, "accounts", "a-ops-oncall", {"subject_id": "P-1185", "status": "enabled"})
    commit, effective = S.P1206_TRANSFER
    add(commit, "hr", "P-1206", person("P-1206", "D-FIN"), effective)
    add(S.D_FIN_OPS_RETIRED, "org", "D-FIN-OPS", org("D-FIN", "retired"))
    add(S.FINANCE_OPS_REHOMED, "resources", "FINANCE-OPS-03", resource("finance", "D-FIN"))
    add(S.D_PROC_EMEA_RETIRED, "org", "D-PROC-EMEA", org("D-PROC", "retired"))
    for rid in ("PROCUREMENT-EMEA-02", "PROCUREMENT-EMEA-08"):
        add(S.PROCUREMENT_EMEA_REHOMED, "resources", rid, resource("procurement", "D-PROC-GLOBAL"))
    proc17 = dict(docs["DOCUMENTS-PROC-17"], owner_department="D-PROC-GLOBAL")
    add(S.DOCUMENTS_PROC17_REHOMED, "resources", "DOCUMENTS-PROC-17", proc17)

    # --- the current lifecycle case: P-1043 ------------------------------------------------------------------
    commit, effective = S.P1043_TRANSFER
    add(commit, "hr", "P-1043", person("P-1043", "D-PROC-GLOBAL"), effective)
    add(S.P1043_TERMINATION, "hr", "P-1043", person("P-1043", "D-PROC-GLOBAL", "terminated"))

    # --- delegation enabled, exceptions, revocation ------------------------------------------------------------
    add(S.V21_COMMIT, "policies", "V-2.1", {"binding_source": "central", "delegation_enabled": True,
                                            "non_delegable": ["documents.approve"], "sensitive": sensitive},
        S.V21_EFFECTIVE)  # fmt: skip
    add(S.DG14_COMMIT, "delegations", "DG-14", {
        "delegator": "P-1050", "delegate": "P-1101", "actions": ["finance.approve"], "scope": "dept:D-FIN",
        "valid_from": S.DG14_VALID_FROM, "valid_until": None, "status": "active",
    })  # fmt: skip
    add(S.EX241_COMMIT, "exceptions", "EX-241", exception("P-1206", "finance.review", "FINANCE-AR-02",
                                                          S.EX241_VALID))  # fmt: skip
    add(S.EX205_REVOKED, "exceptions", "EX-205", exception("P-1310", "documents.modify", "DOCUMENTS-OPS-08",
                                                           S.EX205_VALID, "revoked"))  # fmt: skip

    # --- the delivery burst: harmless re-publications and corrections -----------------------------------------
    burst = [
        ("resources", "DOCUMENTS-OPS-12", dict(docs["DOCUMENTS-OPS-12"], attributes={"classification": "internal",
                                                                                     "retention": "7y"})),
        ("legacy_groups", "LG-LEGAL", legacy_groups["LG-LEGAL"]),
        ("hr", "P-1233", person("P-1233")),
        ("groups", "G-LEGAL", central_groups["G-LEGAL"]),
        ("accounts", account["P-1249"], {"subject_id": "P-1249", "status": "enabled"}),
    ]  # fmt: skip
    for offset, (source, record_id, body) in enumerate(burst):
        add(S.BURST + offset, source, record_id, body)

    # --- a transfer that moves a person between dynamic department groups ---------------------------------------
    add(S.P1185_TRANSFER, "hr", "P-1185", person("P-1185", "D-PROC-GLOBAL"))
    # --- a filler leave entered in error and corrected back-dated, delivered in order --------------------------
    add(S.P1249_LEAVE, "hr", "P-1249", person("P-1249", status="leave"))
    add(S.P1249_CORRECTION, "hr", "P-1249", person("P-1249"), S.P1249_LEAVE)

    # --- the contractor's legitimate exception, and the next policy -------------------------------------------
    add(S.EX318_COMMIT, "exceptions", "EX-318", exception("P-2040", "documents.modify", "DOCUMENTS-LEG-03",
                                                          S.EX318_VALID))  # fmt: skip
    add(S.V22_COMMIT, "policies", "V-2.2", {"binding_source": "central", "delegation_enabled": True,
                                            "non_delegable": ["documents.approve", "finance.approve"],
                                            "sensitive": sensitive}, S.V22_EFFECTIVE)  # fmt: skip
    # --- a re-publication of document attributes, still in flight at the end ------------------------------------
    hq = dict(docs["DOCUMENTS-HQ-01"], attributes={**docs["DOCUMENTS-HQ-01"]["attributes"], "retention": "10y"})
    add(S.LATE_REPUBLICATION[0], "resources", "DOCUMENTS-HQ-01", hq)
    return out


def incident_timeline() -> list[tuple[int, str, str, dict[str, Any], int | None]]:
    """The timeline in commit order (stable by tick): what `history` turns into scenario commits."""
    return sorted(_timeline(), key=lambda entry: entry[0])


def incident_versions() -> list[dict[str, Any]]:
    """Every stored version of the incident history, in commit order, numbered per record."""
    versions: list[dict[str, Any]] = []
    latest: dict[tuple[str, str], int] = {}
    for tick, source, record_id, body, effective_at in incident_timeline():
        number = latest.get((source, record_id), 0) + 1
        latest[(source, record_id)] = number
        versions.append({
            "source": source, "record_id": record_id, "record_version": number, "committed_at": tick,
            "effective_at": tick if effective_at is None else effective_at, "deleted": False, "body": body,
        })  # fmt: skip
    return versions
