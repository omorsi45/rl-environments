"""Consistency of the public specification's requirement ids.

Every requirement is defined exactly once, as `**[ID]**` at the start of a line, and every `[ID]`
reference names a defined requirement. The verifier's requirement matrix keys on these ids, so a
missing, duplicated, or dangling id breaks traceability between published and graded behaviour.
"""

import re
from pathlib import Path

SPEC = Path(__file__).resolve().parent.parent / "specification"

EXPECTED_IDS = (
    [f"TIME-{n}" for n in range(1, 3)]
    + [f"SRC-{n}" for n in range(1, 3)]
    + [f"EVT-{n}" for n in range(1, 6)]
    + [f"AUTH-{n}" for n in range(0, 11)]
    + [f"REP-{n}" for n in range(1, 3)]
    + [f"PROTO-{n}" for n in range(1, 9)]
    + [f"BIZ-{n}" for n in range(1, 5)]
    + [f"TEMP-{n}" for n in range(0, 8)]
    + [f"RPT-{n}" for n in range(1, 7)]
)

SPEC_FILES = [
    "README.md",
    "authorization-contract.md",
    "event-contract.md",
    "protocol-contract.md",
    "consistency-contract.md",
    "recovery-contract.md",
    "business-contract.md",
    "report-schema.md",
    "operations.md",
    "runbook.md",
    "tools.md",
]

QUERIES = [
    "sources.list",
    "sources.get",
    "sources.history",
    "replica.read",
    "replica.status",
    "checkpoint.get",
    "checkpoint.list",
    "catalog.actions",
]

COMMANDS = [
    "replica.put_account",
    "replica.delete_account",
    "replica.put_grant",
    "replica.delete_grant",
    "replica.put_obo",
    "replica.delete_obo",
    "replica.put_meta",
    "checkpoint.put",
    "checkpoint.delete",
    "log",
]

TAXONOMY = [
    "lifecycle_record_ordering",
    "nested_group_resolution",
    "exception_validity_window",
    "checkpoint_before_apply",
    "account_subject_linking",
    "dynamic_group_membership",
    "department_scope_mapping",
    "exception_scope",
    "delegation_constraints",
    "service_dependency_grants",
    "policy_version_selection",
    "replica_outage_staleness",
    "event_delivery_loss",
]

ID = r"[A-Z]+-\d+"
DEFINITION = re.compile(rf"\*\*\[({ID})\]\*\*")
LINE_START_DEFINITION = re.compile(rf"^\*\*\[({ID})\]\*\*", re.MULTILINE)
REFERENCE = re.compile(rf"(?<!\*\*)\[({ID})\](?!\*\*)")


def _texts() -> dict[str, str]:
    return {name: (SPEC / name).read_text(encoding="utf-8") for name in SPEC_FILES}


def _definitions(texts: dict[str, str]) -> list[str]:
    return [m for text in texts.values() for m in DEFINITION.findall(text)]


def test_every_specification_file_exists():
    missing = [name for name in SPEC_FILES if not (SPEC / name).is_file()]
    assert missing == []


def test_defined_ids_are_exactly_the_published_set_each_once():
    defined = _definitions(_texts())
    duplicates = sorted({i for i in defined if defined.count(i) > 1})
    assert duplicates == []
    assert sorted(defined) == sorted(EXPECTED_IDS)


def test_every_definition_starts_its_paragraph():
    texts = _texts()
    anywhere = sorted(_definitions(texts))
    at_line_start = sorted(m for text in texts.values() for m in LINE_START_DEFINITION.findall(text))
    assert anywhere == at_line_start


def test_every_reference_names_a_defined_id():
    texts = _texts()
    defined = set(_definitions(texts))
    dangling = sorted(
        {f"{name}: [{ref}]" for name, text in texts.items() for ref in REFERENCE.findall(text) if ref not in defined}
    )
    assert dangling == []


def test_reference_pattern_distinguishes_definitions_from_references():
    sample = "**[AUTH-1]** text that cites [AUTH-2] and [TEMP-4], but not [302, 521] or [\"RC-1\"]."
    assert DEFINITION.findall(sample) == ["AUTH-1"]
    assert REFERENCE.findall(sample) == ["AUTH-2", "TEMP-4"]


def test_protocol_contract_names_every_query_and_command():
    text = (SPEC / "protocol-contract.md").read_text(encoding="utf-8")
    missing = [name for name in QUERIES + COMMANDS if f"`{name}`" not in text and f'"{name}"' not in text]
    assert missing == []


def test_report_schema_lists_every_taxonomy_value():
    text = (SPEC / "report-schema.md").read_text(encoding="utf-8")
    missing = [value for value in TAXONOMY if f"`{value}`" not in text]
    assert missing == []


def test_readme_holds_the_task_version():
    assert re.search(r"^task_version: 1\.0$", (SPEC / "README.md").read_text(encoding="utf-8"), re.MULTILINE)


def test_no_em_dashes_in_the_specification():
    offenders = [name for name, text in _texts().items() if "\u2014" in text]
    assert offenders == []
