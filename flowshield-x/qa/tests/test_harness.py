"""The defect harness: a defect applies to a temporary copy of ``pipeline/`` and reverts cleanly, and a
change that does not alter behaviour still scores reward 1 (so a reward of 0 for a real defect is the
defect's doing, not the harness's)."""

import hashlib
import json
from pathlib import Path

import pytest

from qa import author, harness
from verifier.driver import Candidate

IDENTITY_PATCH = """--- a/northstar/__init__.py
+++ b/northstar/__init__.py
@@ -1 +1,2 @@
 \"\"\"Northstar Analytics pipeline (FlowShield X-MFE reference A).\"\"\"
+# a comment is not a behaviour change
"""


def _tree_digest(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file() and "__pycache__" not in p.parts
            and p.suffix == ".py"}


def _write_defect(root: Path, defect_id: str, kind: str, **extra) -> None:
    directory = root / defect_id
    directory.mkdir(parents=True)
    meta = {"id": defect_id, "rule": "none: the harness sanity check", "expected_failing_group": "analytical",
            "kind": kind, "description": "changes nothing observable"}
    meta.update(extra)
    (directory / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


@pytest.fixture()
def identity_patch_dir(tmp_path):
    root = tmp_path / "defects"
    _write_defect(root, "ID1", "patch")
    (root / "ID1" / "patch.diff").write_text(IDENTITY_PATCH, encoding="utf-8")
    return root


@pytest.fixture()
def identity_overlay_dir(tmp_path):
    root = tmp_path / "defects"
    _write_defect(root, "ID2", "overlay")
    overlay = root / "ID2" / "overlay" / "northstar"
    overlay.mkdir(parents=True)
    source = (harness.PIPELINE_DIR / "northstar" / "__init__.py").read_text(encoding="utf-8")
    (overlay / "__init__.py").write_text(source + "# identical behaviour\n", encoding="utf-8")
    return root


def test_apply_defect_changes_only_the_copy_and_returns_the_candidate_command(identity_patch_dir, tmp_path):
    before = _tree_digest(harness.PIPELINE_DIR)
    dest = tmp_path / "copy"
    command = harness.apply_defect("ID1", dest, identity_patch_dir)
    assert _tree_digest(harness.PIPELINE_DIR) == before  # pipeline/ was only read
    assert "a comment is not a behaviour change" in (dest / "northstar" / "__init__.py").read_text()
    parsed = Candidate.parse(command, cwd=harness.ROOT)  # quoting survives a path with spaces
    assert dict(parsed.env) == {"PYTHONPATH": str(dest)}
    assert parsed.argv == (str(harness.VENV_PYTHON), "-m", "northstar")


def test_apply_defect_refuses_a_non_empty_destination_and_unknown_ids(identity_patch_dir, tmp_path):
    (tmp_path / "busy").mkdir()
    (tmp_path / "busy" / "x").write_text("x")
    with pytest.raises(harness.HarnessError, match="not empty"):
        harness.apply_defect("ID1", tmp_path / "busy", identity_patch_dir)
    with pytest.raises(harness.HarnessError, match="unknown defect"):
        harness.apply_defect("NOPE", tmp_path / "other", identity_patch_dir)


def test_a_patch_that_does_not_apply_is_a_loud_error_not_a_silent_pass(tmp_path):
    root = tmp_path / "defects"
    _write_defect(root, "BAD", "patch")
    (root / "BAD" / "patch.diff").write_text(IDENTITY_PATCH.replace("Northstar Analytics pipeline", "Wrong"),
                                             encoding="utf-8")
    with pytest.raises(harness.HarnessError, match="does not apply"):
        harness.apply_defect("BAD", tmp_path / "copy", root)


def test_the_overlay_kind_replaces_files(identity_overlay_dir, tmp_path):
    dest = tmp_path / "copy"
    harness.apply_defect("ID2", dest, identity_overlay_dir)
    assert (dest / "northstar" / "__init__.py").read_text().endswith("# identical behaviour\n")


def test_the_committed_defect_metadata_is_well_formed():
    ids = harness.list_defects()
    assert ids, "no negative controls are stored"
    for defect_id in ids:
        meta = harness.meta_of(defect_id)
        assert meta.id == defect_id and meta.kind == "patch" and meta.rule
        assert meta.expected_failing_group in ("analytical", "publication_completeness",
                                               "purpose_confidentiality", "publication_history",
                                               "intermediate_boundary", "lifecycle", "recovery_idempotence",
                                               "noninterference", "relational")
        assert (harness.DEFECTS_DIR / defect_id / "patch.diff").is_file()


def test_the_stored_patches_are_what_the_authoring_edits_generate():
    """A stale ``patch.diff`` (the reference moved, or an edit changed) must be regenerated."""
    for defect in author.DEFECTS:
        meta, patch = author.render(defect)
        stored = harness.DEFECTS_DIR / defect.id
        assert (stored / "meta.json").read_text(encoding="utf-8") == meta, defect.id
        assert (stored / "patch.diff").read_text(encoding="utf-8") == patch, defect.id


def test_every_stored_defect_applies_to_a_clean_copy(tmp_path):
    for n, defect_id in enumerate(harness.list_defects()):
        harness.apply_defect(defect_id, tmp_path / f"copy{n}")


def test_an_identity_patch_still_scores_reward_one_and_cleans_up(identity_patch_dir, monkeypatch, tmp_path):
    seen = []
    real = harness.tempfile.mkdtemp

    def tracking(*args, **kwargs):
        path = real(*args, dir=str(tmp_path), **kwargs) if "dir" not in kwargs else real(*args, **kwargs)
        seen.append(Path(path))
        return path

    monkeypatch.setattr(harness.tempfile, "mkdtemp", tracking)
    before = _tree_digest(harness.PIPELINE_DIR)
    reward, failing, findings = harness.score_defect("ID1", defects_dir=identity_patch_dir)
    assert (reward, failing, findings) == (1, [], [])
    assert _tree_digest(harness.PIPELINE_DIR) == before
    assert seen and not any(p.exists() for p in seen)  # the temporary directory is gone


def test_scoring_is_deterministic(identity_patch_dir):
    first = harness.score_defect("ID1", defects_dir=identity_patch_dir)
    second = harness.score_defect("ID1", defects_dir=identity_patch_dir)
    assert first == second
