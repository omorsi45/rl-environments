"""Structure and arithmetic checks for docs/CONTRACT.md.

The contract is the only source the independent oracle author may read, so these tests
guard what that author needs: the ten sections in order, every operation keyword, every
response form, every slot line prefix, the exit codes, and a digest formula whose worked
example is correct.
"""

import re

import pytest

from conftest import repo_root

HEADINGS = [
    "## 1. Records and transactions",
    "## 2. Operations and responses",
    "## 3. Snapshots and readat",
    "## 4. Compaction and the horizon",
    "## 5. Audit and receipts",
    "## 6. Storage and fault model",
    "## 7. Processes and events (CLI)",
    "## 8. Durable-state rule",
    "## 9. Commit write bound",
    "## 10. Glossary",
]

OP_KEYWORDS = ["commit", "read", "readat", "snapshot", "checkpoint", "compact", "audit"]

RESPONSE_FORMS = [
    '{"committed":',
    '{"duplicate":',
    '{"rejected":true}',
    '{"value":',
    '{"unavailable":true}',
    '{"snapshotted":',
    '{"ok":true}',
    '{"receipts":[',
    '{"down":true}',
    '{"error":"parse"}',
]

SLOT_PREFIXES = ["bad", "ok txn", "ok image", "ok receipt", "ok pin", "ok horizon"]

# The digest formula exactly as the contract states it.
DIGEST_MODULUS = 2305843009213693951
DIGEST_MULTIPLIER = 1000003
DIGEST_KEY_FACTOR = 8191


def contract_digest(txn_id, writes):
    acc = txn_id % DIGEST_MODULUS
    for key, value in writes:
        acc = (acc * DIGEST_MULTIPLIER + key * DIGEST_KEY_FACTOR + value + 1) % DIGEST_MODULUS
    return acc


@pytest.fixture(scope="module")
def contract():
    path = repo_root() / "docs" / "CONTRACT.md"
    assert path.is_file(), "docs/CONTRACT.md is missing"
    return path.read_text(encoding="utf-8")


def section(text, number):
    """Text of section `number` (from its heading up to the next `## ` heading)."""
    start = text.index(HEADINGS[number - 1])
    nxt = text.find("\n## ", start + 1)
    return text[start:] if nxt == -1 else text[start:nxt]


def test_ten_headings_in_order(contract):
    positions = [contract.find("\n" + h + "\n") for h in HEADINGS]
    assert all(p >= 0 for p in positions), [h for h, p in zip(HEADINGS, positions) if p < 0]
    assert positions == sorted(positions)
    top_level = re.findall(r"^## .*$", contract, flags=re.M)
    assert top_level == HEADINGS


def test_digest_example_matches_formula(contract):
    assert contract_digest(7, [(1, 10), (2, 20)]) == 7008244041072
    assert "7008244041072" in section(contract, 1)


def test_digest_constants_and_steps_are_stated(contract):
    body = section(contract, 1)
    for constant in (str(DIGEST_MODULUS), str(DIGEST_MULTIPLIER), str(DIGEST_KEY_FACTOR)):
        assert constant in body
    # the worked example shows the intermediate value after the first write
    first = (7 * DIGEST_MULTIPLIER + 1 * DIGEST_KEY_FACTOR + 10 + 1) % DIGEST_MODULUS
    assert first == 7008223
    assert "7008223" in body


# The op-line forms exactly as section 2 writes them, one table row each.
OP_LINE_FORMS = [
    "commit <id> <writes>",
    "read <key>",
    "readat <s> <key>",
    "snapshot",
    "checkpoint",
    "compact <c>",
    "audit",
]


def test_op_line_forms_cover_every_keyword():
    assert [form.split()[0] for form in OP_LINE_FORMS] == OP_KEYWORDS


@pytest.mark.parametrize("form", OP_LINE_FORMS)
def test_every_op_line_form_is_written_out_in_section_2(contract, form):
    rows = section(contract, 2).splitlines()
    assert any(line.startswith(f"| `{form}` |") for line in rows), form


@pytest.mark.parametrize("form", RESPONSE_FORMS)
def test_every_response_form_is_written_out(contract, form):
    assert form in contract


@pytest.mark.parametrize("prefix", SLOT_PREFIXES)
def test_every_slot_line_prefix_is_written_out(contract, prefix):
    assert f"`{prefix}" in section(contract, 6)


def exit_code_list(contract):
    """The bullets of the exit-code list: from its heading in section 7 to the next heading."""
    body = section(contract, 7)
    start = body.index("### 7.3 Exit codes and failure output")
    nxt = body.find("\n### ", start + 1)
    block = body[start:] if nxt == -1 else body[start:nxt]
    return re.findall(r"^- Exit code (\d+):", block, flags=re.M)


def test_exit_code_list_is_exactly_0_2_3_4(contract):
    assert exit_code_list(contract) == ["0", "2", "3", "4"]


@pytest.mark.parametrize("code", ["0", "2", "3", "4"])
def test_exit_codes_in_section_7(contract, code):
    assert code in exit_code_list(contract)


def test_cli_flags_and_inspect_shape_are_documented(contract):
    body = section(contract, 7)
    for flag in ("--data", "--crash-op", "--crash-k", "--torn", "--trace-writes"):
        assert flag in body
    assert '{"files":[' in body


def test_contract_is_engine_neutral(contract):
    lowered = contract.lower()
    for word in ("journal", "aegis.impl", "journal_oriented", "reference_solutions"):
        assert word not in lowered, word


def test_no_em_dashes(contract):
    assert "\u2014" not in contract


def test_every_section_cites_the_lean_definitions(contract):
    # trailing parenthesis of the form (Lean: `Aegis.Spec...`)
    for number in range(1, 10):
        assert "(Lean:" in section(contract, number), number


@pytest.mark.parametrize(
    "overclaim",
    [
        "have no writes of their own",
        "has no writes of its own",
        "no writes of its own",
        "number of recovery writes",
        "all recovery writes land",
        "trivially satisfies it by writing nothing",
        "chosen once for",
    ],
)
def test_contract_keeps_no_claim_the_lean_spec_does_not_make(contract, overclaim):
    # Engine.step may return writes for any op, and a resolution is per history (Lean:
    # World.event, WholeSystemRefinement); the contract must not say otherwise.
    assert overclaim not in contract
