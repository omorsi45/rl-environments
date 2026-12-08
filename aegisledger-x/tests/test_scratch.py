"""The test-scratch owner (`authoring/testsupport/scratch.py`): every path a test creates under
`$AEGIS_BUILD` is removed when the pytest scope that owns it ends, unless AEGIS_KEEP_SCRATCH=1.

The inner sessions run with `pytester` so the removal can be observed after the scope ended.
"""

import os

import pytest

from authoring.testsupport import scratch

pytest_plugins = ["pytester"]

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_a_scope_removes_what_it_owns_on_close(tmp_path, monkeypatch):
    # catches: a scope that forgets a directory, a file or a link it was given
    monkeypatch.delenv(scratch.KEEP_ENV, raising=False)
    tree = tmp_path / "tree"
    (tree / "sub").mkdir(parents=True)
    (tree / "sub" / "f").write_text("x")
    single = tmp_path / "single.json"
    single.write_text("{}")
    link = tmp_path / "link"
    link.symlink_to(tree, target_is_directory=True)
    with scratch.Scope("t") as owner:
        for path in (tree, single, link):
            owner.add(path)
    assert not tree.exists() and not single.exists() and not link.is_symlink()


def test_a_link_is_removed_without_touching_its_target(tmp_path, monkeypatch):
    # catches: a removal that follows a link and deletes the target's contents
    monkeypatch.delenv(scratch.KEEP_ENV, raising=False)
    target = tmp_path / "target"
    target.mkdir()
    (target / "keep.txt").write_text("keep")
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    with scratch.Scope("t") as owner:
        owner.add(link)
    assert not link.is_symlink()
    assert (target / "keep.txt").read_text() == "keep"


def test_keep_scratch_keeps_everything(tmp_path, monkeypatch):
    # catches: a keep switch that is ignored (debugging a failed fixture needs its files)
    monkeypatch.setenv(scratch.KEEP_ENV, "1")
    tree = tmp_path / "tree"
    tree.mkdir()
    with scratch.Scope("t") as owner:
        owner.add(tree)
    assert tree.is_dir()
    scratch.discard(tree)
    assert tree.is_dir()


@pytest.mark.parametrize("value", ["0", "", "true", "yes"])
def test_only_exactly_one_keeps(tmp_path, monkeypatch, value):
    # catches: a keep switch that treats any value as "keep"
    monkeypatch.setenv(scratch.KEEP_ENV, value)
    tree = tmp_path / "tree"
    tree.mkdir()
    scratch.discard(tree)
    assert not tree.exists()


def test_a_scope_closes_when_its_body_raises(tmp_path, monkeypatch):
    # catches: a fixture whose build fails half way and leaves its directory behind
    monkeypatch.delenv(scratch.KEEP_ENV, raising=False)
    tree = tmp_path / "tree"
    with pytest.raises(RuntimeError):
        with scratch.Scope("t") as owner, owner.active():
            scratch.own(tree).mkdir()
            raise RuntimeError("build failed")
    assert not tree.exists()


def test_own_without_an_active_scope_is_an_error(tmp_path):
    # catches: a module or session fixture that creates scratch without saying who owns it (it
    # would otherwise be removed at the end of whatever scope happens to be active, too early, or
    # never)
    with pytest.raises(RuntimeError, match="no scratch scope"):
        scratch.own(tmp_path / "orphan")


def test_own_goes_to_the_innermost_active_scope(tmp_path, monkeypatch):
    monkeypatch.delenv(scratch.KEEP_ENV, raising=False)
    outer_path, inner_path = tmp_path / "outer", tmp_path / "inner"
    with scratch.Scope("outer") as outer, outer.active():
        scratch.own(outer_path).mkdir()
        with scratch.Scope("inner") as inner, inner.active():
            scratch.own(inner_path).mkdir()
        assert not inner_path.exists() and outer_path.is_dir()
    assert not outer_path.exists()


INNER_CONFTEST = f"""
import os, pathlib, sys
sys.path.insert(0, {REPO!r})
import pytest
from authoring.testsupport import scratch

ROOT = pathlib.Path(os.environ["SCRATCH_TEST_ROOT"])

@pytest.fixture(autouse=True)
def _test_scratch():
    with scratch.Scope("test") as owner, owner.active():
        yield

@pytest.fixture(scope="session")
def shared():
    with scratch.Scope("session") as owner:
        with owner.active():
            path = scratch.own(ROOT / "shared")
            path.mkdir()
        yield path
"""

INNER_TESTS = """
from conftest import ROOT
from authoring.testsupport import scratch

def test_one(shared):
    scratch.own(ROOT / "per-test").mkdir()
    (ROOT / "seen-one").write_text(str(shared.is_dir()))

def test_two(shared):
    # the first test's directory went at the end of that test; the session one is still here
    (ROOT / "seen-two").write_text(str((ROOT / "per-test").exists()) + " " + str(shared.is_dir()))
"""


def test_per_test_and_session_scopes_end_where_pytest_ends_them(pytester, monkeypatch, tmp_path):
    # catches: a per-test directory that survives its test, and a session build removed before the
    # session ends (a later test would lose it) or never removed
    monkeypatch.delenv(scratch.KEEP_ENV, raising=False)
    root = tmp_path / "scratch-root"
    root.mkdir()
    monkeypatch.setenv("SCRATCH_TEST_ROOT", str(root))
    pytester.makeconftest(INNER_CONFTEST)
    pytester.makepyfile(test_inner=INNER_TESTS)
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=2)
    assert (root / "seen-one").read_text() == "True"
    assert (root / "seen-two").read_text() == "False True"
    assert not (root / "per-test").exists()
    assert not (root / "shared").exists()
