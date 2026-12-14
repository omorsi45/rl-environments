import json
import re
from pathlib import Path

import pytest

SPEC = Path(__file__).resolve().parent.parent / "specification"

PUBLISHED_CONSTANTS = (
    "TICK_PERIOD",
    "MAX_DELIVERY_DELAY",
    "R_BOUND",
    "G_BOUND",
    "CONTAINMENT",
    "CONVERGENCE",
    "R_REC",
    "RESTART_DELAY",
    "MSG_LIMIT",
    "INVOCATION_CPU_S",
    "SCENARIO_CPU_S",
    "SCENARIO_WALL_S",
    "WATCHDOG_S",
    "MEMORY_BYTES",
    "NPROC",
    "T0",
    "TASK_VERSION",
)


def _spec_value(text: str):
    """Parse a constant value as the specification prints it: `50,000`, `1 GiB`, or a JSON literal."""
    text = text.strip().strip("`")
    if text.endswith(" GiB"):
        return int(text.removesuffix(" GiB")) << 30
    try:
        return int(text.replace(",", "").replace("_", ""))
    except ValueError:
        return json.loads(text)


def test_catalog_shapes():
    from meridian import constants as c

    assert c.REPLICAS == tuple(sorted(f"{a}/{r}" for a in c.APPS for r in c.REGIONS))
    assert len(c.ALL_ACTIONS) == 10 and c.app_of_action("finance.approve") == "finance"
    assert c.app_of_resource("DOCUMENTS-LEG-03") == "documents" and c.app_of_resource("junk") is None
    assert (c.R_BOUND, c.G_BOUND, c.CONTAINMENT, c.CONVERGENCE, c.R_REC) == (10, 10, 10, 20, 8)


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
        "SCENARIO_WALL_S": c.SCENARIO_WALL_S,
        "WATCHDOG_S": c.WATCHDOG_S,
        "MEMORY_BYTES": c.MEMORY_BYTES,
        "NPROC": c.NPROC,
        "T0": c.T0,
        "TASK_VERSION": c.TASK_VERSION,
    } == {
        "TICK_PERIOD": 5,
        "MAX_DELIVERY_DELAY": 4,
        "R_BOUND": 10,
        "G_BOUND": 10,
        "CONTAINMENT": 10,
        "CONVERGENCE": 20,
        "R_REC": 8,
        "RESTART_DELAY": 3,
        "MSG_LIMIT": 50_000,
        "INVOCATION_CPU_S": 10,
        "SCENARIO_CPU_S": 120,
        "SCENARIO_WALL_S": 180,
        "WATCHDOG_S": 60,
        "MEMORY_BYTES": 1 << 30,
        "NPROC": 16,
        "T0": 1440,
        "TASK_VERSION": "mfe-1.0",
    }
    assert (c.WORKFLOW_RUNNER_ACCOUNT, c.WORKFLOW_RUNNER_SUBJECT) == ("a-svc-wf-runner", "S-wf-runner")


def test_readme_constants_table_publishes_every_module_value():
    # Catches the spec and the runtime drifting apart: the oracle copies the published values.
    from meridian import constants as c

    readme = (SPEC / "README.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| `([A-Z][A-Z0-9_]*)`(?: \([A-Za-z_]+\))? \| ([^|]+) \|", readme, re.MULTILINE)
    published = {name: _spec_value(value) for name, value in rows}
    assert sorted(published) == sorted(PUBLISHED_CONSTANTS)
    assert published == {name: getattr(c, name) for name in PUBLISHED_CONSTANTS}


def test_every_inline_constant_in_the_specification_matches_the_module():
    # Catches a stale `NAME = value` left in a contract after a constant changes.
    from meridian import constants as c

    stale = []
    for path in sorted(SPEC.glob("*.md")):
        for name, value in re.findall(r"`([A-Z][A-Z0-9_]*) = ([^`]+)`", path.read_text(encoding="utf-8")):
            if name not in PUBLISHED_CONSTANTS or _spec_value(value) != getattr(c, name):
                stale.append(f"{path.name}: {name} = {value}")
    assert stale == []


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
