"""Every scenario of `public_fixtures/` against the binary: each process must exit as expected (0
clean, 3 crashed) and the answers of all processes must equal one of the scenario's allowed
outcomes. To see what happened in a failing scenario: `tools/replay public_fixtures/<name>.json --check`.
"""

from pathlib import Path

import pytest

import aegis_cli

FIXTURES = sorted((Path(__file__).resolve().parents[1] / "public_fixtures").glob("*.json"))


@pytest.mark.parametrize("fixture", FIXTURES, ids=[f.stem for f in FIXTURES])
def test_scenario(fixture, aegis_bin, tmp_path):
    scenario = aegis_cli.load_scenario(fixture)
    _, problem = aegis_cli.run_and_check(aegis_bin, scenario, tmp_path)
    assert problem is None, f"{fixture.name}: {scenario['description']}\n{problem}"
