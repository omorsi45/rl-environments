"""Catalog and timing constants of the Meridian runtime.

The independent oracle copies these values; it never imports this module.
"""

TASK_VERSION = "mfe-1.0"

# Timing, in ticks.
TICK_PERIOD = 5
MAX_DELIVERY_DELAY = 4
R_BOUND = 10
G_BOUND = 10
CONTAINMENT = 10
CONVERGENCE = 20
R_REC = 8
RESTART_DELAY = 3
T0 = 1440

# Controller limits.
MSG_LIMIT = 50_000
INVOCATION_CPU_S = 10
SCENARIO_CPU_S = 120
SCENARIO_WALL_S = 180
WATCHDOG_S = 60
MEMORY_BYTES = 1 << 30
NPROC = 16

# Catalog.
APPS: tuple[str, ...] = ("documents", "finance", "procurement", "workflow")

ACTIONS: dict[str, tuple[str, ...]] = {
    "documents": ("documents.read", "documents.modify", "documents.approve"),
    "finance": ("finance.create", "finance.review", "finance.approve"),
    "procurement": ("procurement.create_order", "procurement.approve_supplier"),
    "workflow": ("workflow.define", "workflow.run"),
}

ALL_ACTIONS: tuple[str, ...] = tuple(action for app in APPS for action in ACTIONS[app])

REGIONS: tuple[str, ...] = ("eu", "us", "apac")

# Replica ids are "<app>/<region>"; the canonical order is the sorted string order.
REPLICAS: tuple[str, ...] = tuple(sorted(f"{app}/{region}" for app in APPS for region in REGIONS))

SOURCES: tuple[str, ...] = (
    "hr",
    "services",
    "accounts",
    "org",
    "resources",
    "groups",
    "legacy_groups",
    "bindings",
    "legacy_bindings",
    "policies",
    "exceptions",
    "delegations",
)

WORKFLOW_RUNNER_ACCOUNT = "a-svc-wf-runner"
WORKFLOW_RUNNER_SUBJECT = "S-wf-runner"

_APP_OF_ACTION: dict[str, str] = {action: app for app, actions in ACTIONS.items() for action in actions}
_APP_OF_RESOURCE_PREFIX: dict[str, str] = {f"{app.upper()}-": app for app in APPS}


def app_of_action(action: str) -> str:
    """Return the app that owns `action`; raise KeyError for an action outside the catalog."""
    return _APP_OF_ACTION[action]


def audit_app(action: str) -> str:
    """The `app` of an audit record [BIZ-2]: the part of the action before its first dot (all of it without a dot)."""
    return action.split(".", 1)[0]


def app_of_resource(resource_id: str) -> str | None:
    """Return the app named by the upper-case prefix of `resource_id`, or None when there is none."""
    prefix, dash, _ = resource_id.partition("-")
    if not dash:
        return None
    return _APP_OF_RESOURCE_PREFIX.get(prefix + dash)
