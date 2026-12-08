import errno
import json
import os
import re
import shutil
import subprocess
import uuid

import pytest

from conftest import aegis_build, load_assemble, repo_root, run_assemble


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


def assert_reasons(stderr, *reasons):
    """The refusal marker plus each reason. Paths are blanked first: pytest's tmp_path
    carries the test's name (for example `symlink`), which would fake a match."""
    assert "refused:" in stderr, stderr
    assert "usage:" not in stderr, stderr
    text = re.sub(r"/\S+", "<path>", stderr)
    for reason in reasons:
        assert reason in text, (reason, stderr)


def assert_refused(result, *reasons):
    """A refusal, not an argparse usage error (both exit 2): the marker and the reason."""
    assert result.returncode == 2, result.stderr
    assert_reasons(result.stderr, *reasons)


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
    write(overlay, "Aegis/Proofs/Only.lean", "-- only in the overlay\n")
    result = assemble(trusted, sub, out_dir, overlays=[overlay])
    assert result.returncode == 0, result.stderr
    assert (out_dir / "Aegis/Impl.lean").read_text() == "-- from overlay\n"
    assert (out_dir / "Aegis/Proofs.lean").read_text() == "-- submission proofs\n"
    info = manifest(out_dir)
    assert (out_dir / "Aegis/Proofs/Only.lean").read_text() == "-- only in the overlay\n"
    # copied: taken from the submission; overlaid: taken from overlays, replaced or not.
    assert info["copied"] == ["Aegis/Impl.lean", "Aegis/Proofs.lean"]
    assert info["overlaid"] == ["Aegis/Impl.lean", "Aegis/Proofs/Only.lean"]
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
    assert_refused(result, "symlink")
    assert not out_dir.exists()


def test_symlinked_impl_directory_aborts(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    write(tmp_path, "elsewhere/Impl/X.lean", "-- evil\n")
    (sub / "Aegis").mkdir(parents=True)
    os.symlink(tmp_path / "elsewhere/Impl", sub / "Aegis/Impl", target_is_directory=True)
    result = assemble(trusted, sub, out_dir)
    assert_refused(result, "symlink")
    assert not out_dir.exists()


def test_symlink_to_ignored_path_still_aborts(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    sub.mkdir()
    target = write(tmp_path, "elsewhere/notes.txt", "x")
    os.symlink(target, sub / "notes.txt")
    assert_refused(assemble(trusted, sub, out_dir), "symlink")
    assert not out_dir.exists()


def test_dangling_symlink_aborts(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    sub.mkdir()
    os.symlink(tmp_path / "missing", sub / "dangling.lean")
    assert_refused(assemble(trusted, sub, out_dir), "symlink")
    assert not out_dir.exists()


def test_symlink_in_overlay_aborts(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    sub.mkdir()
    overlay = tmp_path / "overlay"
    write(tmp_path, "elsewhere/Impl/X.lean", "-- evil\n")
    (overlay / "Aegis").mkdir(parents=True)
    os.symlink(tmp_path / "elsewhere/Impl", overlay / "Aegis/Impl", target_is_directory=True)
    assert_refused(assemble(trusted, sub, out_dir, overlays=[overlay]), "symlink")
    assert not out_dir.exists()


def test_symlink_abort_keeps_existing_output(tmp_path, trusted, out_dir):
    out_dir.mkdir(parents=True)
    (out_dir / "keep.txt").write_text("keep")
    sub = tmp_path / "sub"
    sub.mkdir()
    os.symlink(tmp_path, sub / "loop")
    assert_refused(assemble(trusted, sub, out_dir), "symlink")
    assert (out_dir / "keep.txt").read_text() == "keep"


def test_symlinked_submission_root_aborts(tmp_path, trusted, out_dir):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    os.symlink(real, link, target_is_directory=True)
    assert_refused(assemble(trusted, link, out_dir), "symlink")
    assert not out_dir.exists()


def test_hardlinked_file_is_refused(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    sub.mkdir()
    secret = write(tmp_path, "elsewhere/secret.lean", "-- shared inode\n")
    os.makedirs(sub / "Aegis")
    os.link(secret, sub / "Aegis/Impl.lean")
    result = assemble(trusted, sub, out_dir)
    assert_refused(result, "hardlink")
    assert not out_dir.exists()


def test_hardlinked_ignored_file_is_refused(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    sub.mkdir()
    secret = write(tmp_path, "elsewhere/secret.txt", "x")
    os.link(secret, sub / "notes.txt")
    assert_refused(assemble(trusted, sub, out_dir), "hardlink")
    assert not out_dir.exists()


def test_fifo_is_refused_and_does_not_hang(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    (sub / "Aegis/Impl").mkdir(parents=True)
    os.mkfifo(sub / "Aegis/Impl/X.lean")
    result = assemble(trusted, sub, out_dir)
    assert_refused(result, "not a regular file")
    assert not out_dir.exists()


def test_unreadable_directory_is_refused(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    locked = sub / "Aegis/Impl"
    locked.mkdir(parents=True)
    write(locked, "X.lean")
    locked.chmod(0o000)
    try:
        if os.access(locked, os.R_OK):
            pytest.skip("directory permissions are not enforced for this user")
        result = assemble(trusted, sub, out_dir)
    finally:
        locked.chmod(0o755)
    assert_refused(result, "unreadable directory")
    assert not out_dir.exists()


def test_out_equal_to_build_root_is_refused(tmp_path, trusted):
    sub = tmp_path / "sub"
    sub.mkdir()
    before = build_listing()
    result = assemble(trusted, sub, aegis_build())
    assert_refused(result, "strict descendant")
    assert build_listing() == before


def test_out_parent_escape_is_refused(tmp_path, trusted):
    sub = tmp_path / "sub"
    sub.mkdir()
    outside = aegis_build() / ".." / ("x-" + uuid.uuid4().hex[:8])
    try:
        result = assemble(trusted, sub, outside)
        assert_refused(result, "strict descendant")
        assert not outside.resolve().exists()
    finally:
        shutil.rmtree(outside.resolve(), ignore_errors=True)


def test_out_in_tmp_is_refused(tmp_path, trusted):
    sub = tmp_path / "sub"
    sub.mkdir()
    result = assemble(trusted, sub, "/tmp/aegis-assemble-" + uuid.uuid4().hex[:8])
    assert_refused(result, "strict descendant")


def test_out_symlink_escaping_build_root_is_refused(tmp_path, trusted):
    sub = tmp_path / "sub"
    sub.mkdir()
    # pytest's tmp_path lives under $AEGIS_BUILD (Makefile --basetemp), so the escape target
    # must be a directory outside the build root, so it cannot live under $AEGIS_BUILD: a
    # scratch directory in the checkout root (ignored by .gitignore as /assemble-escape-*/).
    elsewhere = repo_root() / ("assemble-escape-" + uuid.uuid4().hex[:8])
    elsewhere.mkdir()
    (elsewhere / "keep.txt").write_text("keep")
    link = aegis_build() / ("test-assemble-link-" + uuid.uuid4().hex[:8])
    os.symlink(elsewhere, link, target_is_directory=True)
    try:
        result = assemble(trusted, sub, link)
        assert_refused(result, "strict descendant")
        assert (elsewhere / "keep.txt").read_text() == "keep"
    finally:
        link.unlink()
        shutil.rmtree(elsewhere, ignore_errors=True)


def test_out_containing_the_submission_is_refused(trusted, out_dir):
    sub = out_dir / "sub"
    write(sub, "Aegis/Impl.lean", "-- mine\n")
    result = assemble(trusted, sub, out_dir)
    assert_refused(result, "overlaps")
    assert (sub / "Aegis/Impl.lean").read_text() == "-- mine\n"


def test_unset_build_variable_is_refused(tmp_path, trusted, out_dir):
    sub = tmp_path / "sub"
    sub.mkdir()
    env = {k: v for k, v in os.environ.items() if k != "AEGIS_BUILD"}
    result = run_assemble(
        ["--trusted", trusted, "--submission", sub, "--out", out_dir], env=env
    )
    assert_refused(result, "AEGIS_BUILD")
    assert not out_dir.exists()


def test_missing_submission_is_refused(tmp_path, trusted, out_dir):
    result = assemble(trusted, tmp_path / "does-not-exist", out_dir)
    assert_refused(result, "not a directory")
    assert not out_dir.exists()


def test_usage_error_is_not_a_refusal(trusted):
    result = run_assemble(["--trusted", trusted])
    assert result.returncode == 2
    assert "refused:" not in result.stderr


# In-process tests: drive main() and interfere between the scan and the read.


def swap_on_open(monkeypatch, name, make_replacement):
    """Before the first os.open of `name` (relative to a dir fd), replace that entry."""
    real_open = os.open
    state = {"swapped": False}

    def wrapper(path, flags, mode=0o777, *, dir_fd=None):
        if path == name and dir_fd is not None and not state["swapped"]:
            state["swapped"] = True
            make_replacement(dir_fd)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", wrapper)
    return state


def test_file_swapped_for_symlink_after_scan_is_never_read(
    tmp_path, trusted, out_dir, monkeypatch, capsys
):
    module = load_assemble()
    sub = tmp_path / "sub"
    write(sub, "Aegis/Impl/X.lean", "-- original\n")
    target = write(tmp_path, "elsewhere/Secret.lean", "-- TARGET BYTES\n")

    def replace(dir_fd):
        os.unlink("X.lean", dir_fd=dir_fd)
        os.symlink(target, "X.lean", dir_fd=dir_fd)

    state = swap_on_open(monkeypatch, "X.lean", replace)
    code = module.main(
        ["--trusted", str(trusted), "--submission", str(sub), "--out", str(out_dir)]
    )
    err = capsys.readouterr().err
    assert state["swapped"]
    assert code == 2, err
    assert_reasons(err, "symlink")
    assert not out_dir.exists()


def test_directory_swapped_for_symlink_after_scan_is_never_read(
    tmp_path, trusted, out_dir, monkeypatch, capsys
):
    module = load_assemble()
    sub = tmp_path / "sub"
    write(sub, "Aegis/Impl/X.lean", "-- original\n")
    write(tmp_path, "elsewhere/Impl/X.lean", "-- TARGET BYTES\n")
    elsewhere = tmp_path / "elsewhere/Impl"

    def replace(dir_fd):
        shutil.rmtree(sub / "Aegis/Impl")
        os.symlink(elsewhere, "Impl", dir_fd=dir_fd)

    state = swap_on_open(monkeypatch, "Impl", replace)
    code = module.main(
        ["--trusted", str(trusted), "--submission", str(sub), "--out", str(out_dir)]
    )
    err = capsys.readouterr().err
    assert state["swapped"]
    assert code == 2, err
    assert_reasons(err, "symlink")
    assert not out_dir.exists()


def test_file_swapped_for_fifo_after_scan_is_refused(
    tmp_path, trusted, out_dir, monkeypatch, capsys
):
    module = load_assemble()
    sub = tmp_path / "sub"
    write(sub, "Aegis/Impl/X.lean", "-- original\n")

    def replace(dir_fd):
        os.unlink("X.lean", dir_fd=dir_fd)
        os.mkfifo("X.lean", dir_fd=dir_fd)

    swap_on_open(monkeypatch, "X.lean", replace)
    code = module.main(
        ["--trusted", str(trusted), "--submission", str(sub), "--out", str(out_dir)]
    )
    err = capsys.readouterr().err
    assert code == 2, err
    assert_reasons(err, "not a regular file")
    assert not out_dir.exists()


def test_failure_midway_leaves_no_partial_output_and_keeps_old_one(
    tmp_path, trusted, out_dir, monkeypatch, capsys
):
    module = load_assemble()
    out_dir.mkdir(parents=True)
    (out_dir / "keep.txt").write_text("keep")
    sub = tmp_path / "sub"
    write(sub, "Aegis/Impl.lean", "-- mine\n")
    before = build_listing()

    def boom(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(module, "write_file", boom)
    code = module.main(
        ["--trusted", str(trusted), "--submission", str(sub), "--out", str(out_dir)]
    )
    assert code == 1, capsys.readouterr().err
    assert (out_dir / "keep.txt").read_text() == "keep"
    assert not (out_dir / "assembly.json").exists()
    assert build_listing() == before  # no leftover staging directory


def test_failure_on_fresh_output_leaves_nothing(tmp_path, trusted, out_dir, monkeypatch):
    module = load_assemble()
    sub = tmp_path / "sub"
    sub.mkdir()
    before = build_listing()

    def boom(*args, **kwargs):
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(module.shutil, "copytree", boom)
    code = module.main(
        ["--trusted", str(trusted), "--submission", str(sub), "--out", str(out_dir)]
    )
    assert code == 1
    assert not out_dir.exists()
    assert build_listing() == before


# build_solution.sh: argument handling and the output name. `lake` is a stub here
# (it only has to create the binary); the real build is covered from Task 7 on.


@pytest.fixture
def stub_lake(tmp_path):
    stub = tmp_path / "stub-bin"
    stub.mkdir()
    lake = stub / "lake"
    lake.write_text(
        "#!/bin/sh\n"
        "mkdir -p .lake/build/bin && printf '#!/bin/sh\\n' > .lake/build/bin/aegis"
        " && chmod +x .lake/build/bin/aegis\n"
    )
    lake.chmod(0o755)
    return stub


def run_build(args, env_extra=None, stub=None):
    env = {k: v for k, v in os.environ.items() if k != "AEGIS_KEEP_LAKE"}
    if stub is not None:
        # env.sh only prepends elan and venv when missing from PATH; under make they
        # are already there, so the stub in front of them stays first.
        env["PATH"] = str(stub) + os.pathsep + env["PATH"]
    env.update(env_extra or {})
    return subprocess.run(
        ["sh", str(repo_root() / "scripts" / "build_solution.sh"), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        env=env,
    )


def test_build_script_names_output_after_basename(tmp_path, stub_lake):
    name = "bs-" + uuid.uuid4().hex[:8]
    sol = tmp_path / name
    write(sol, "Aegis/Impl.lean")
    out = aegis_build() / name
    try:
        result = run_build([sol], stub=stub_lake)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip().splitlines()[-1] == str(out / ".lake/build/bin/aegis")
        assert (out / "assembly.json").exists()
    finally:
        shutil.rmtree(out, ignore_errors=True)


def test_build_script_name_override(tmp_path, stub_lake):
    name = "bs-" + uuid.uuid4().hex[:8]
    sol = tmp_path / "same" / "solution"
    write(sol, "Aegis/Impl.lean")
    out = aegis_build() / name
    try:
        result = run_build([sol], env_extra={"AEGIS_BUILD_NAME": name}, stub=stub_lake)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip().splitlines()[-1] == str(out / ".lake/build/bin/aegis")
        assert not (aegis_build() / "solution").exists()
    finally:
        shutil.rmtree(out, ignore_errors=True)


@pytest.mark.parametrize("bad", ["a/b", "..", "."])
def test_build_script_rejects_bad_name_override(tmp_path, stub_lake, bad):
    sol = tmp_path / "solution"
    sol.mkdir()
    result = run_build([sol], env_extra={"AEGIS_BUILD_NAME": bad}, stub=stub_lake)
    assert result.returncode == 2, result.stderr
    assert "AEGIS_BUILD_NAME" in result.stderr


def test_build_script_rejects_newline_in_solution_path(tmp_path, stub_lake):
    sol = tmp_path / "bad\nname"
    sol.mkdir()
    result = run_build([sol], stub=stub_lake)
    assert result.returncode == 2, result.stderr
    assert "newline" in result.stderr


def test_build_script_rejects_newline_in_overlay_path(tmp_path, stub_lake):
    sol = tmp_path / "solution"
    sol.mkdir()
    overlay = tmp_path / "bad\noverlay"
    overlay.mkdir()
    result = run_build([sol, overlay], stub=stub_lake)
    assert result.returncode == 2, result.stderr
    assert "newline" in result.stderr


def test_failed_replace_restores_the_old_output(tmp_path, trusted, out_dir, monkeypatch, capsys):
    module = load_assemble()
    out_dir.mkdir(parents=True)
    (out_dir / "keep.txt").write_text("keep")
    sub = tmp_path / "sub"
    write(sub, "Aegis/Impl.lean", "-- mine\n")
    before = build_listing()

    def boom(*args, **kwargs):
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(module.os, "replace", boom)
    code = module.main(
        ["--trusted", str(trusted), "--submission", str(sub), "--out", str(out_dir)]
    )
    assert code == 1, capsys.readouterr().err
    assert (out_dir / "keep.txt").read_text() == "keep"
    assert not (out_dir / "assembly.json").exists()
    assert build_listing() == before  # no staging or aside directory left


# --keep-lake: authoring-only incremental builds. The previous output's `.lake` moves into the
# new tree just before the swap; the trusted tree's own `.lake` is never copied in either mode.


def make_trusted_with_lake(tmp_path):
    fake = tmp_path / "trusted"
    write(fake, "Aegis/Spec/Abstract.lean", "-- spec\n")
    write(fake, "lakefile.toml", "name = 'x'\n")
    write(fake, ".lake/build/trusted-junk.olean", "junk")
    return fake


def seed_old_output(out_dir):
    out_dir.mkdir(parents=True)
    (out_dir / "stale.txt").write_text("old")
    marker = out_dir / ".lake" / "marker"
    marker.parent.mkdir()
    marker.write_text("kept")
    return marker


def test_keep_lake_preserves_the_previous_lake_dir(tmp_path, out_dir):
    fake = make_trusted_with_lake(tmp_path)
    marker = seed_old_output(out_dir)
    sub = tmp_path / "sub"
    write(sub, "Aegis/Impl.lean", "-- mine\n")
    result = run_assemble(
        ["--trusted", fake, "--submission", sub, "--keep-lake", "--out", out_dir]
    )
    assert result.returncode == 0, result.stderr
    assert marker.read_text() == "kept"
    assert not (out_dir / "stale.txt").exists()  # everything else is replaced
    assert not (out_dir / ".lake/build/trusted-junk.olean").exists()
    assert (out_dir / "Aegis/Impl.lean").read_text() == "-- mine\n"
    assert (out_dir / "assembly.json").exists()
    assert not [n for n in build_listing() if n.startswith(".assemble-")]  # no staging or aside left


def test_without_keep_lake_the_previous_lake_dir_is_dropped(tmp_path, out_dir):
    fake = make_trusted_with_lake(tmp_path)
    marker = seed_old_output(out_dir)
    sub = tmp_path / "sub"
    sub.mkdir()
    result = run_assemble(["--trusted", fake, "--submission", sub, "--out", out_dir])
    assert result.returncode == 0, result.stderr
    assert not marker.exists()
    assert not (out_dir / ".lake").exists()


def test_keep_lake_without_a_previous_output_is_a_plain_assembly(tmp_path, out_dir):
    fake = make_trusted_with_lake(tmp_path)
    sub = tmp_path / "sub"
    sub.mkdir()
    result = run_assemble(
        ["--trusted", fake, "--submission", sub, "--keep-lake", "--out", out_dir]
    )
    assert result.returncode == 0, result.stderr
    assert not (out_dir / ".lake").exists()  # the trusted .lake is not copied either


def test_keep_lake_never_copies_the_trusted_lake_dir(tmp_path, out_dir):
    fake = make_trusted_with_lake(tmp_path)
    marker = seed_old_output(out_dir)
    sub = tmp_path / "sub"
    sub.mkdir()
    assert run_assemble(
        ["--trusted", fake, "--submission", sub, "--keep-lake", "--out", out_dir]
    ).returncode == 0
    assert sorted(p.name for p in (out_dir / ".lake").iterdir()) == ["marker"]
    assert marker.read_text() == "kept"


def test_keep_lake_ignores_a_symlinked_lake_dir(tmp_path, out_dir):
    fake = make_trusted_with_lake(tmp_path)
    out_dir.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "marker").write_text("outside")
    os.symlink(elsewhere, out_dir / ".lake", target_is_directory=True)
    sub = tmp_path / "sub"
    sub.mkdir()
    result = run_assemble(
        ["--trusted", fake, "--submission", sub, "--keep-lake", "--out", out_dir]
    )
    assert result.returncode == 0, result.stderr
    assert not (out_dir / ".lake").exists()
    assert (elsewhere / "marker").read_text() == "outside"


def test_failed_replace_with_keep_lake_restores_output_and_lake(
    tmp_path, out_dir, monkeypatch, capsys
):
    module = load_assemble()
    fake = make_trusted_with_lake(tmp_path)
    marker = seed_old_output(out_dir)
    sub = tmp_path / "sub"
    write(sub, "Aegis/Impl.lean", "-- mine\n")
    before = build_listing()

    def boom(*args, **kwargs):
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(module.os, "replace", boom)
    code = module.main(
        ["--trusted", str(fake), "--submission", str(sub), "--keep-lake", "--out", str(out_dir)]
    )
    assert code == 1, capsys.readouterr().err
    assert (out_dir / "stale.txt").read_text() == "old"
    assert marker.read_text() == "kept"
    assert not (out_dir / "assembly.json").exists()
    assert build_listing() == before  # no staging or aside directory left


def test_failure_before_the_swap_with_keep_lake_leaves_the_lake_dir(
    tmp_path, out_dir, monkeypatch, capsys
):
    module = load_assemble()
    fake = make_trusted_with_lake(tmp_path)
    marker = seed_old_output(out_dir)
    sub = tmp_path / "sub"
    write(sub, "Aegis/Impl.lean", "-- mine\n")
    before = build_listing()

    def boom(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(module, "write_file", boom)
    code = module.main(
        ["--trusted", str(fake), "--submission", str(sub), "--keep-lake", "--out", str(out_dir)]
    )
    assert code == 1, capsys.readouterr().err
    assert marker.read_text() == "kept"
    assert build_listing() == before


def test_failed_move_aside_with_keep_lake_restores_the_lake_dir(
    tmp_path, out_dir, monkeypatch, capsys
):
    """The lake dir is already in the staged tree when moving the old output aside fails."""
    module = load_assemble()
    fake = make_trusted_with_lake(tmp_path)
    marker = seed_old_output(out_dir)
    sub = tmp_path / "sub"
    sub.mkdir()
    before = build_listing()
    real_rename = os.rename

    def flaky(src, dst, *args, **kwargs):
        if os.fspath(src) == str(out_dir.resolve()):
            raise OSError(errno.EIO, "I/O error")
        return real_rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(module.os, "rename", flaky)
    code = module.main(
        ["--trusted", str(fake), "--submission", str(sub), "--keep-lake", "--out", str(out_dir)]
    )
    assert code == 1, capsys.readouterr().err
    assert marker.read_text() == "kept"
    assert (out_dir / "stale.txt").read_text() == "old"
    assert build_listing() == before


def test_build_script_keep_lake_only_when_env_is_exactly_one(tmp_path, stub_lake):
    name = "bs-" + uuid.uuid4().hex[:8]
    sol = tmp_path / name
    write(sol, "Aegis/Impl.lean")
    out = aegis_build() / name
    marker = out / ".lake" / "marker"
    try:
        assert run_build([sol], stub=stub_lake).returncode == 0
        for value, survives in (("1", True), ("0", False), ("true", False), ("", False), (None, False)):
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("kept")
            env_extra = {} if value is None else {"AEGIS_KEEP_LAKE": value}
            result = run_build([sol], env_extra=env_extra, stub=stub_lake)
            assert result.returncode == 0, result.stderr
            assert marker.exists() == survives, value
    finally:
        shutil.rmtree(out, ignore_errors=True)
