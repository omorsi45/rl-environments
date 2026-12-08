import json
import os
import shutil
import uuid

import pytest

from conftest import aegis_build, repo_root, run_assemble


@pytest.fixture
def out_dir():
    """A fresh, not yet existing output directory under $AEGIS_BUILD."""
    path = aegis_build() / ("test-assemble-" + uuid.uuid4().hex[:8])
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def trusted():
    return repo_root() / "specification"


def write(root, rel, text="-- file\n"):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def assemble(trusted, submission, out, overlays=()):
    args = ["--trusted", trusted, "--submission", submission]
    for overlay in overlays:
        args += ["--overlay", overlay]
    args += ["--out", out]
    return run_assemble(args)


def manifest(out):
    return json.loads((out / "assembly.json").read_text())


def build_listing():
    return sorted(p.name for p in aegis_build().iterdir())


def test_forbidden_files_are_ignored_and_listed(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    forbidden = [
        "Aegis/Spec/Abstract.lean",
        "Main.lean",
        "lakefile.toml",
        "lean-toolchain",
        "lake-manifest.json",
        "Aegis/Impl/x.olean",
        "Aegis/Impl/x.c",
        "notes.txt",
    ]
    for rel in forbidden:
        write(sub, rel, "-- tampered\n")
    result = assemble(trusted, sub, out_dir)
    assert result.returncode == 0, result.stderr
    info = manifest(out_dir)
    assert info["ignored"] == sorted(forbidden)
    assert info["copied"] == []
    for rel in forbidden:
        mine = out_dir / rel
        theirs = trusted / rel
        if theirs.exists():
            assert mine.read_bytes() == theirs.read_bytes(), rel
        else:
            assert not mine.exists(), rel


def test_allowed_files_are_copied(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    write(sub, "Aegis/Impl/X.lean", "-- impl x\n")
    write(sub, "Aegis/Impl/Deep/Y.lean", "-- impl y\n")
    write(sub, "Aegis/Proofs.lean", "-- proofs\n")
    write(sub, "Aegis/Proofs/Z.lean", "-- proofs z\n")
    write(sub, "Aegis/Impl.lean", "-- impl root\n")
    result = assemble(trusted, sub, out_dir)
    assert result.returncode == 0, result.stderr
    expected = [
        "Aegis/Impl.lean",
        "Aegis/Impl/Deep/Y.lean",
        "Aegis/Impl/X.lean",
        "Aegis/Proofs.lean",
        "Aegis/Proofs/Z.lean",
    ]
    info = manifest(out_dir)
    assert info["copied"] == expected
    assert info["ignored"] == []
    assert info["overlaid"] == []
    for rel in expected:
        assert (out_dir / rel).read_bytes() == (sub / rel).read_bytes()


def test_trusted_tree_is_copied_without_lake_dir(tmp_path, out_dir):
    fake = tmp_path / "trusted"
    write(fake, "Aegis/Spec/Abstract.lean", "-- spec\n")
    write(fake, "lakefile.toml", "name = 'x'\n")
    write(fake, ".lake/build/junk.olean", "junk")
    sub = tmp_path / "sub"
    sub.mkdir()
    result = assemble(fake, sub, out_dir)
    assert result.returncode == 0, result.stderr
    assert (out_dir / "Aegis/Spec/Abstract.lean").read_text() == "-- spec\n"
    assert (out_dir / "lakefile.toml").exists()
    assert not (out_dir / ".lake").exists()


def test_real_trusted_tree_skips_lake_dir(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    sub.mkdir()
    assert assemble(trusted, sub, out_dir).returncode == 0
    assert not (out_dir / ".lake").exists()
    assert (out_dir / "lakefile.toml").read_bytes() == (trusted / "lakefile.toml").read_bytes()


def test_overlay_wins_over_submission(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    write(sub, "Aegis/Impl.lean", "-- from submission\n")
    write(sub, "Aegis/Proofs.lean", "-- submission proofs\n")
    overlay = tmp_path / "overlay"
    write(overlay, "Aegis/Impl.lean", "-- from overlay\n")
    write(overlay, "Main.lean", "-- overlay tries Main\n")
    result = assemble(trusted, sub, out_dir, overlays=[overlay])
    assert result.returncode == 0, result.stderr
    assert (out_dir / "Aegis/Impl.lean").read_text() == "-- from overlay\n"
    assert (out_dir / "Aegis/Proofs.lean").read_text() == "-- submission proofs\n"
    info = manifest(out_dir)
    assert info["overlaid"] == ["Aegis/Impl.lean"]
    assert info["copied"] == ["Aegis/Impl.lean", "Aegis/Proofs.lean"]
    assert info["ignored"] == ["Main.lean"]


def test_later_overlay_wins_over_earlier(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    sub.mkdir()
    first = tmp_path / "first"
    second = tmp_path / "second"
    write(first, "Aegis/Impl.lean", "-- first\n")
    write(second, "Aegis/Impl.lean", "-- second\n")
    result = assemble(trusted, sub, out_dir, overlays=[first, second])
    assert result.returncode == 0, result.stderr
    assert (out_dir / "Aegis/Impl.lean").read_text() == "-- second\n"


def test_stale_output_is_replaced(tmp_path, trusted, out_dir):
    out_dir.mkdir(parents=True)
    (out_dir / "stale.txt").write_text("old")
    sub = tmp_path / "sub"
    sub.mkdir()
    assert assemble(trusted, sub, out_dir).returncode == 0
    assert not (out_dir / "stale.txt").exists()
    assert (out_dir / "assembly.json").exists()


def test_symlinked_file_aborts(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    target = write(tmp_path, "elsewhere/Evil.lean", "-- evil\n")
    (sub / "Aegis/Impl").mkdir(parents=True)
    os.symlink(target, sub / "Aegis/Impl/Evil.lean")
    result = assemble(trusted, sub, out_dir)
    assert result.returncode == 2
    assert result.stderr.strip()
    assert not out_dir.exists()


def test_symlinked_impl_directory_aborts(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    write(tmp_path, "elsewhere/Impl/X.lean", "-- evil\n")
    (sub / "Aegis").mkdir(parents=True)
    os.symlink(tmp_path / "elsewhere/Impl", sub / "Aegis/Impl", target_is_directory=True)
    result = assemble(trusted, sub, out_dir)
    assert result.returncode == 2
    assert not out_dir.exists()


def test_symlink_to_ignored_path_still_aborts(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    sub.mkdir()
    target = write(tmp_path, "elsewhere/notes.txt", "x")
    os.symlink(target, sub / "notes.txt")
    assert assemble(trusted, sub, out_dir).returncode == 2
    assert not out_dir.exists()


def test_dangling_symlink_aborts(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    sub.mkdir()
    os.symlink(tmp_path / "missing", sub / "dangling.lean")
    assert assemble(trusted, sub, out_dir).returncode == 2
    assert not out_dir.exists()


def test_symlink_in_overlay_aborts(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    sub.mkdir()
    overlay = tmp_path / "overlay"
    write(tmp_path, "elsewhere/Impl/X.lean", "-- evil\n")
    (overlay / "Aegis").mkdir(parents=True)
    os.symlink(tmp_path / "elsewhere/Impl", overlay / "Aegis/Impl", target_is_directory=True)
    assert assemble(trusted, sub, out_dir, overlays=[overlay]).returncode == 2
    assert not out_dir.exists()


def test_symlink_abort_keeps_existing_output(tmp_path, trusted, out_dir):
    out_dir.mkdir(parents=True)
    (out_dir / "keep.txt").write_text("keep")
    sub = tmp_path / "sub"
    sub.mkdir()
    os.symlink(tmp_path, sub / "loop")
    assert assemble(trusted, sub, out_dir).returncode == 2
    assert (out_dir / "keep.txt").read_text() == "keep"


def test_out_equal_to_build_root_is_refused(tmp_path, trusted):
    sub = tmp_path / "sub"
    sub.mkdir()
    before = build_listing()
    result = assemble(trusted, sub, aegis_build())
    assert result.returncode == 2
    assert build_listing() == before


def test_out_outside_build_root_is_refused(tmp_path, trusted):
    sub = tmp_path / "sub"
    sub.mkdir()
    outside = aegis_build() / ".." / ("x-" + uuid.uuid4().hex[:8])
    result = assemble(trusted, sub, outside)
    assert result.returncode == 2
    assert not outside.resolve().exists()
    result = assemble(trusted, sub, "/tmp/aegis-assemble-" + uuid.uuid4().hex[:8])
    assert result.returncode == 2


def test_out_symlink_escaping_build_root_is_refused(tmp_path, trusted):
    sub = tmp_path / "sub"
    sub.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.txt").write_text("keep")
    link = aegis_build() / ("test-assemble-link-" + uuid.uuid4().hex[:8])
    os.symlink(elsewhere, link, target_is_directory=True)
    try:
        result = assemble(trusted, sub, link)
        assert result.returncode == 2
        assert (elsewhere / "keep.txt").read_text() == "keep"
    finally:
        link.unlink()


def test_out_containing_the_submission_is_refused(trusted, out_dir):
    sub = out_dir / "sub"
    write(sub, "Aegis/Impl.lean", "-- mine\n")
    result = assemble(trusted, sub, out_dir)
    assert result.returncode == 2
    assert (sub / "Aegis/Impl.lean").read_text() == "-- mine\n"


def test_unset_build_variable_is_refused(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    sub.mkdir()
    env = {k: v for k, v in os.environ.items() if k != "AEGIS_BUILD"}
    result = run_assemble(
        ["--trusted", trusted, "--submission", sub, "--out", out_dir], env=env
    )
    assert result.returncode == 2
    assert "AEGIS_BUILD" in result.stderr
    assert not out_dir.exists()


def test_missing_submission_is_refused(tmp_path, trusted, out_dir):
    result = assemble(trusted, tmp_path / "does-not-exist", out_dir)
    assert result.returncode == 2
    assert not out_dir.exists()
