"""Consistency of the public specification's requirement ids.

Every requirement is defined exactly once, as `**[ID]**` at the start of a line, and every `[ID]`
reference names a defined requirement. The verifier's requirement matrix keys on these ids, so a
missing, duplicated, or dangling id breaks traceability between published and graded behaviour.
"""

import json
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
    "account_subject_linking",
    "checkpoint_before_apply",
    "delegation_constraints",
    "department_scope_mapping",
    "dynamic_group_membership",
    "event_delivery_loss",
    "exception_scope",
    "exception_validity_window",
    "lifecycle_record_ordering",
    "nested_group_resolution",
    "policy_version_selection",
    "replica_outage_staleness",
    "service_dependency_grants",
]

CATEGORY = re.compile(r"\b(" + "|".join(TAXONOMY) + r")\b")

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


def _json_category_arrays(value) -> list[list[str]]:
    if isinstance(value, dict):
        return [found for item in value.values() for found in _json_category_arrays(item)]
    if isinstance(value, list):
        found = [inner for item in value for inner in _json_category_arrays(item)]
        if value and all(isinstance(item, str) and item in TAXONOMY for item in value):
            found.append(value)
        return found
    return []


def _table_first_cell_categories(text: str) -> list[list[str]]:
    tables, current = [], []
    for line in text.splitlines() + [""]:
        if line.startswith("|"):
            current += CATEGORY.findall(line.split("|")[1])
        elif current:
            tables.append(current)
            current = []
    return tables


def _category_lists(text: str) -> list[list[str]]:
    """Every list of categories a reader meets in one file, each in reading order."""
    lists = [CATEGORY.findall(line) for line in text.splitlines()]
    lists += _table_first_cell_categories(text)
    for block in re.findall(r"```json\n(.*?)```", text, re.DOTALL):
        try:
            lists += _json_category_arrays(json.loads(block))
        except json.JSONDecodeError:
            continue  # multi-object framing blocks; their lines are checked above
    return [found for found in lists if len(found) > 1]


def test_every_category_list_is_in_alphabetical_order():
    # Any other order can carry a hint, for example the true categories listed first.
    assert TAXONOMY == sorted(TAXONOMY)
    out_of_order = [
        f"{name}: {found}" for name, text in _texts().items() for found in _category_lists(text) if found != sorted(found)
    ]
    assert out_of_order == []


def test_report_schema_category_enum_is_the_whole_taxonomy_in_order():
    text = (SPEC / "report-schema.md").read_text(encoding="utf-8")
    schema = json.loads(re.search(r"```json\n(\{\n  \"\$schema\".*?)```", text, re.DOTALL).group(1))
    assert schema["properties"]["root_causes"]["items"]["properties"]["category"]["enum"] == TAXONOMY


def test_report_schema_category_tables_cover_all_thirteen_in_order():
    # Taxonomy, correction semantics, and qualifying refs: every category, in order, none singled out.
    tables = _table_first_cell_categories((SPEC / "report-schema.md").read_text(encoding="utf-8"))
    assert len(tables) >= 3
    assert all(table == TAXONOMY for table in tables)


def test_readme_holds_the_task_version():
    assert re.search(r"^task_version: mfe-1\.0$", (SPEC / "README.md").read_text(encoding="utf-8"), re.MULTILINE)


def test_no_em_dashes_in_the_specification():
    offenders = [name for name, text in _texts().items() if "\u2014" in text]
    assert offenders == []


def test_proto7_says_a_crash_may_be_scheduled_at_the_start_tick():
    """Catches a recovery contract that is silent about a crash at a scenario's `start_tick`: such scenarios
    exist, and a solver must be able to learn from the public text that the crash fires in the first invocation."""
    text = (SPEC / "recovery-contract.md").read_text(encoding="utf-8")
    sentence = "A crash may be scheduled at a scenario's `start_tick`; it fires in the run's first invocation."
    assert sentence in text
    assert text.index(sentence) > text.index("**[PROTO-7]**")
    assert text.index(sentence) < text.index("**[PROTO-8]**")
