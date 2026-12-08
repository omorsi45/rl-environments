import pytest


def test_catalog_shapes():
    from meridian import constants as c

    assert c.REPLICAS == tuple(sorted(f"{a}/{r}" for a in c.APPS for r in c.REGIONS))
    assert len(c.ALL_ACTIONS) == 10 and c.app_of_action("finance.approve") == "finance"
    assert c.app_of_resource("DOCUMENTS-LEG-03") == "documents" and c.app_of_resource("junk") is None
    assert (c.R_BOUND, c.G_BOUND, c.CONTAINMENT, c.CONVERGENCE, c.R_REC) == (12, 12, 15, 30, 10)


def test_catalog_is_the_specified_one():
    from meridian import constants as c

    assert c.APPS == ("documents", "finance", "procurement", "workflow")
    assert c.REGIONS == ("eu", "us", "apac")
    assert c.ACTIONS == {
        "documents": ("documents.read", "documents.modify", "documents.approve"),
        "finance": ("finance.create", "finance.review", "finance.approve"),
        "procurement": ("procurement.create_order", "procurement.approve_supplier"),
        "workflow": ("workflow.define", "workflow.run"),
    }
    assert c.ALL_ACTIONS == tuple(a for app in c.APPS for a in c.ACTIONS[app])
    assert len(c.REPLICAS) == 12 and c.REPLICAS[0] == "documents/apac"
    assert c.SOURCES == (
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


def test_every_constant_has_its_specified_value():
    from meridian import constants as c

    assert {
        "TICK_PERIOD": c.TICK_PERIOD,
        "MAX_DELIVERY_DELAY": c.MAX_DELIVERY_DELAY,
        "R_BOUND": c.R_BOUND,
        "G_BOUND": c.G_BOUND,
        "CONTAINMENT": c.CONTAINMENT,
        "CONVERGENCE": c.CONVERGENCE,
        "R_REC": c.R_REC,
        "RESTART_DELAY": c.RESTART_DELAY,
        "MSG_LIMIT": c.MSG_LIMIT,
        "INVOCATION_CPU_S": c.INVOCATION_CPU_S,
        "SCENARIO_CPU_S": c.SCENARIO_CPU_S,
        "WATCHDOG_S": c.WATCHDOG_S,
        "MEMORY_BYTES": c.MEMORY_BYTES,
        "NPROC": c.NPROC,
        "T0": c.T0,
        "TASK_VERSION": c.TASK_VERSION,
    } == {
        "TICK_PERIOD": 5,
        "MAX_DELIVERY_DELAY": 4,
        "R_BOUND": 12,
        "G_BOUND": 12,
        "CONTAINMENT": 15,
        "CONVERGENCE": 30,
        "R_REC": 10,
        "RESTART_DELAY": 3,
        "MSG_LIMIT": 50_000,
        "INVOCATION_CPU_S": 10,
        "SCENARIO_CPU_S": 120,
        "WATCHDOG_S": 60,
        "MEMORY_BYTES": 1 << 30,
        "NPROC": 16,
        "T0": 1440,
        "TASK_VERSION": "1.0",
    }
    assert (c.WORKFLOW_RUNNER_ACCOUNT, c.WORKFLOW_RUNNER_SUBJECT) == ("a-svc-wf-runner", "S-wf-runner")


@pytest.mark.parametrize(
    ("action", "app"),
    [
        ("documents.read", "documents"),
        ("procurement.approve_supplier", "procurement"),
        ("workflow.run", "workflow"),
    ],
)
def test_app_of_action_maps_every_catalog_action_to_its_app(action, app):
    from meridian import constants as c

    assert c.app_of_action(action) == app


def test_app_of_action_rejects_unknown_actions():
    from meridian import constants as c

    with pytest.raises(KeyError):
        c.app_of_action("finance.delete")


@pytest.mark.parametrize(
    ("resource_id", "app"),
    [
        ("FINANCE-AP-01", "finance"),
        ("PROCUREMENT-PO-7", "procurement"),
        ("WORKFLOW-WF-1", "workflow"),
        ("documents-leg-03", None),  # the app prefix must be upper case
        ("DOCUMENTS", None),  # and followed by a dash
        ("DOCUMENTSX-1", None),
        ("HR-0001", None),
        ("", None),
    ],
)
def test_app_of_resource_reads_the_upper_case_app_prefix(resource_id, app):
    from meridian import constants as c

    assert c.app_of_resource(resource_id) == app
