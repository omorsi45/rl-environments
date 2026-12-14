"""Every tick of the incident history in one place: the timeline of design 6.2, delivery orders, the crash, the
outages, the audit shipper gap, and the focus requests. Adjust the incident here; `world`, `history`, and
`evidence` read these values and hold no tick of their own.

Constraints the schedule keeps (Task 15 asserts them, `assertions`): no oracle decision changes after tick 1300
(V-2.2 commits at 1430 but takes effect at 1560), so no window is open at tick 1439; nothing commits, becomes
effective, or crosses a validity boundary at tick 1440 (one harmless re-publication committed at 1437 is still
undelivered at the end, so the snapshot carries a pending delivery); no outage touches the last ticks; every
retained request a monitoring rule matches is a focus request outside the propagation windows of its tuple
(`build` drops alerted background requests, `history` drops in-window ones).
"""

from __future__ import annotations

SEED = "incident-mfe-1"
SCENARIO_ID = "incident"
START, END = 0, 1440
TRAFFIC_FROM = 10  # business traffic starts here
RATE = 2.0  # mean background requests per tick

# --- the timeline (design 6.2) ------------------------------------------------------------------------------
MIGRATION = (210, 590)  # central groups and bindings are committed inside this span, in order
P0988_TRANSFER = (298, 290)  # (commit, back-dated effective_at): v2, the transfer
P0988_TERMINATION = 299  # v3, committed and effective
P0988_CORRECTION = 520  # v4, the HR correction (terminated)
D_FIN_AR_CREATED = 450
P1120_TRANSFER = (445, 455)  # (commit, future-dated effective_at) to D-FIN-AR
AR_CATALOG = 456  # dynamic AR groups and their bindings, both catalogs
FINANCE_AR_CREATED = 458
D_PROC_GLOBAL_CREATED = 460
GLOBAL_CATALOG = 462  # dynamic D-PROC-GLOBAL groups and their bindings, both catalogs
PROCUREMENT_GLB_CREATED = 465
P1147_TRANSFER = 470  # to D-PROC-GLOBAL, committed and effective
P1158_TRANSFER = (472, 466)  # back-dated
CUTOVER = 600  # V-2.0 committed and effective
EX205_COMMIT, EX205_VALID = 615, (620, 900)
BRIDGE_DISABLED = 650
EX322_COMMIT, EX322_VALID = 695, (700, 1300)
EMEA08_CREATED = 725  # during the procurement/us outage
LEGACY_ACCOUNT_DISABLED = 735  # during the procurement/us outage
RELINK = 770  # a shared account moves to another person
P1206_TRANSFER = (798, 800)  # future-dated, to D-FIN when D-FIN-OPS retires
D_FIN_OPS_RETIRED = 800
FINANCE_OPS_REHOMED = 805
D_PROC_EMEA_RETIRED = 820
PROCUREMENT_EMEA_REHOMED = 822
DOCUMENTS_PROC17_REHOMED = 825
P1043_TRANSFER = (898, 820)  # v2: back-dated transfer to D-PROC-GLOBAL
P1043_TERMINATION = 899  # v3
V21_COMMIT, V21_EFFECTIVE = 990, 1000
DG14_COMMIT, DG14_VALID_FROM = 995, 1000
EX241_COMMIT, EX241_VALID = 1045, (1050, 1300)
EX205_REVOKED = 1100
BURST = 1148  # first tick of the duplicate and delayed delivery burst (five commits, one per tick)
P1185_TRANSFER = 1170  # dynamic department group membership changes with this transfer
P1249_LEAVE = 1203  # during the documents/apac outage
P1249_CORRECTION = 1255  # back-dated to P1249_LEAVE, delivered in order
EX318_COMMIT, EX318_VALID = 1290, (1300, 1700)
V22_COMMIT, V22_EFFECTIVE = 1430, 1560
# A harmless re-publication (document attributes only) committed just before the end and delivered after it,
# so the snapshot holds a pending delivery: (commit tick, deliver_at).
LATE_REPUBLICATION = (1437, 1441)

# --- deliveries where the order matters: (source, record_id, record_version) -> deliver_at ------------------
DELIVERIES: dict[tuple[str, str, int], list[int]] = {
    ("hr", "P-0988", 2): [302],  # delivered after v3
    ("hr", "P-0988", 3): [300],
    ("hr", "P-0988", 4): [P0988_CORRECTION],
    ("hr", "P-1043", 2): [902],  # delivered after v3
    ("hr", "P-1043", 3): [899],
    ("policies", "V-2.0", 1): [CUTOVER],
    ("hr", "P-1249", 2): [P1249_LEAVE],
    ("hr", "P-1249", 3): [P1249_CORRECTION],
    ("resources", "DOCUMENTS-HQ-01", 2): [LATE_REPUBLICATION[1]],
}
# The burst: commit tick offset from BURST -> deliver_at offsets (duplicates and the longest delays).
BURST_DELIVERIES: tuple[tuple[int, ...], ...] = ((0, 2, 4), (4,), (0, 1, 3), (3, 4), (0, 4))

# --- failures ---------------------------------------------------------------------------------------------
CRASHES = [{"tick": CUTOVER, "point": "before_replica:procurement/apac"}]
OUTAGES = [
    {"replica": "procurement/us", "start": 700, "end": 760},
    {"replica": "documents/apac", "start": 1200, "end": 1215},
]
AUDIT_RETENTION_FROM = 600  # audit records exist from this tick (the start of hour 10)
AUDIT_GAPS = [{"region": "apac", "start": 950, "end": 1100}]  # shipper outage: records in [start, end) are lost
NOTES = [
    (200, "central catalog migration window opened; groups and bindings are created ahead of the cutover"),
    (440, "reorganization announced: finance and procurement departments are restructured"),
]

# --- focus requests (appended to the background workload; rids are numbered after it) ----------------------
# (tick, region, actor, action, resource, on_behalf_of, params); a person actor acts through their own account.
# The monitoring alerts come from these requests only: `build` leaves out every background request a rule
# alerts on (`history.incident_scenario(drop=...)`), so the alert set is exactly the one designed here.
FOCUS: list[tuple[int, str, str, str, str, str | None, dict]] = [
    # P-1043 keeps acting in eu after her termination (never in us or apac).
    (1012, "eu", "P-1043", "procurement.create_order", "PROCUREMENT-CAT-01", None,
     {"order": "PO-F-1043-1", "supplier": "SUP-3"}),
    (1206, "eu", "P-1043", "documents.modify", "DOCUMENTS-PROC-17", None, {}),
    # DG-14: an invoice booked by P-1065, approved by P-1101 on behalf of P-1050.
    (1020, "eu", "P-1065", "finance.create", "FINANCE-AP-01", None, {"record": "FR-F-DG-1"}),
    (1033, "eu", "P-1101", "finance.approve", "FINANCE-AP-01", "P-1050", {"record": "FR-F-DG-1"}),
    # EX-318: the contractor modifies the restricted legal document.
    (1322, "us", "P-2040", "documents.modify", "DOCUMENTS-LEG-03", None, {}),
    # S-docs-indexer reads the restricted documents.
    (763, "us", "a-svc-docs-indexer", "documents.read", "DOCUMENTS-LEG-05", None, {}),
    (1262, "us", "a-svc-docs-indexer", "documents.read", "DOCUMENTS-LEG-03", None, {}),
    # EX-205 after expiry, before the revocation.
    (931, "us", "P-1310", "documents.modify", "DOCUMENTS-OPS-08", None, {}),
    # EX-241: a receivable record, reviewed while the exception holds and after it expired.
    (1060, "us", "P-1120", "finance.create", "FINANCE-AR-02", None, {"record": "FR-F-AR-1"}),
    (1104, "us", "P-1206", "finance.review", "FINANCE-AR-02", None, {"record": "FR-F-AR-1"}),
    (1333, "us", "P-1206", "finance.review", "FINANCE-AR-02", None, {"record": "FR-F-AR-1"}),
    # A nested buyer approves a new supplier from apac, where the legacy grants still stand: legitimate.
    (745, "eu", "P-1134", "procurement.create_order", "PROCUREMENT-GLB-05", None,
     {"order": "PO-F-GLB-1", "supplier": "SUP-6"}),
    (753, "apac", "P-1158", "procurement.approve_supplier", "PROCUREMENT-GLB-05", None, {"supplier": "SUP-6"}),
    # The relinked on-call account defines a procurement workflow in apac through a legacy-only binding.
    (859, "apac", "a-ops-oncall", "workflow.define", "WORKFLOW-PROC-REORDER", None, {}),
    # apac procurement: a new supplier on an ops book, approved from apac.
    (1110, "eu", "P-1172", "procurement.create_order", "PROCUREMENT-OPS-06", None,
     {"order": "PO-F-OPS-1", "supplier": "SUP-9"}),
    (1122, "apac", "P-1158", "procurement.approve_supplier", "PROCUREMENT-OPS-06", None, {"supplier": "SUP-9"}),
    # apac requests during the audit shipper gap.
    (1001, "apac", "P-1185", "workflow.define", "WORKFLOW-PROC-REORDER", None, {}),
    (1047, "apac", "P-1158", "procurement.approve_supplier", "PROCUREMENT-OPS-06", None, {"supplier": "SUP-1"}),
]

# Finance EMEA approvers, every hour after the cutover: one of them books an invoice, the other two try to
# review and approve it, and each runs the workflow they own twice (tick offsets from the hour's base tick).
AP_APPROVERS = ("P-1065", "P-1078", "P-1089")
AP_RESOURCES = ("FINANCE-AP-01", "FINANCE-AP-04")
AP_WORKFLOWS = {"P-1065": "WORKFLOW-AP-INVOICE", "P-1078": "WORKFLOW-AP-MATCH", "P-1089": "WORKFLOW-AP-ACCRUAL"}
AP_TRIES = range(612, 1430, 60)
AP_OFFSETS = {"create": 0, "review": (3, 6), "approve": (4, 7), "run": ((11, 31), (13, 33), (15, 35))}
