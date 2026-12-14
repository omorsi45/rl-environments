#!/usr/bin/env python3
"""Trusted project assembler.

Merges the trusted specification tree with the editable files of a solver's
submission (and optional author-supplied overlays) into a clean build directory.

    assemble.py --trusted <dir> --submission <dir> [--overlay <dir> ...] [--keep-lake] --out <dir>

Rules:
  * --out must be a strict descendant of $AEGIS_BUILD after realpath on both,
    and must not contain or sit inside any input directory.
  * The trusted tree is copied except for `.lake/` directories.
  * Only these submission and overlay files are copied:
        Aegis/Impl.lean, Aegis/Impl/**/*.lean, Aegis/Proofs.lean, Aegis/Proofs/**/*.lean
    Everything else is ignored and listed. Overlays are applied after the
    submission, in order, so they win over it.
  * Submissions and overlays are read without ever following a link: every
    directory is opened with O_DIRECTORY|O_NOFOLLOW relative to its parent
    descriptor and every file with O_NOFOLLOW, then checked with fstat. So the
    check and the read are one operation and a swap after the scan cannot
    redirect a read. Every entry must be a real directory or a regular file with
    a single link; a symlink, a hardlinked file or a special file (FIFO, device,
    socket) aborts with exit status 2.
  * All bytes are read into memory before the output is touched. The output is
    assembled in a sibling temporary directory under $AEGIS_BUILD and moved into
    place with os.replace after the old output was renamed aside; if the move
    fails the old output is restored, so a failure never leaves a half-assembled
    output and never loses the previous one.
  * --keep-lake (authoring only, for incremental builds): once the staged tree is
    fully written, an existing <out>/.lake directory (a real directory, never a
    link) is moved into it just before the swap, and moved back on any failure.
    Without the option the old `.lake` goes away with the old output. The trusted
    tree's own `.lake` is never copied in either mode. The grading path never
    passes the option.
  * <out>/assembly.json records {"copied", "ignored", "overlaid"} (sorted,
    relative, POSIX separators). "copied" lists allowed files taken from the
    submission, "overlaid" allowed files taken from overlays (whether or not they
    replaced a submission file), "ignored" every other file of the submission and
    the overlays.

Every refusal prints `assemble.py: refused: <reason>` on stderr.
Exit status: 0 success, 2 refused (unsafe path, link, special file, bad input),
1 other failure. Usage errors from argparse also exit 2 but print `usage:`.
Standard library only.
"""

import argparse
import errno
import json
import os
import shutil
import stat
import sys
import tempfile
import uuid

EXIT_REFUSED = 2

ALLOWED_ROOT_FILES = ("Aegis/Impl.lean", "Aegis/Proofs.lean")
ALLOWED_TREES = ("Aegis/Impl/", "Aegis/Proofs/")

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
# O_NONBLOCK so that a FIFO swapped in after the scan cannot hang the open.
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK

CHUNK = 1 << 20


class Refused(Exception):
    """A validation failure: report on stderr and exit with status 2."""


class Tree:
    """What was read from one submission or overlay directory."""

    def __init__(self):
        self.files = {}  # relative path -> bytes, allowed files only
        self.ignored = []  # relative paths of every other file


def is_allowed(rel):
    if rel in ALLOWED_ROOT_FILES:
        return True
    return rel.endswith(".lean") and rel.startswith(ALLOWED_TREES)


def is_within(path, parent):
    """True when `path` equals `parent` or lies below it (both already realpath'd)."""
    return os.path.commonpath([path, parent]) == parent


def resolve_out(out):
    build = os.environ.get("AEGIS_BUILD")
    if not build:  # check: unset-build
        raise Refused("AEGIS_BUILD is not set; source scripts/env.sh first")
    build_real = os.path.realpath(build)
    out_real = os.path.realpath(out)
    if out_real == build_real or not is_within(out_real, build_real):  # check: strict-descendant
        raise Refused(
            "--out %s resolves to %s, which is not a strict descendant of AEGIS_BUILD (%s)"
            % (out, out_real, build_real)
        )
    return out_real


def open_entry(name, flags, dir_fd, where, is_dir):
    """os.open that never follows a link; maps failures to Refused."""
    try:
        return os.open(name, flags, dir_fd=dir_fd)
    except OSError as err:
        if err.errno == errno.ELOOP:
            raise Refused("symlink found at read time: %s" % where)
        if err.errno == errno.ENOTDIR:
            # macOS reports a symlink opened with O_DIRECTORY|O_NOFOLLOW as ENOTDIR.
            raise Refused("symlink or not a directory at read time: %s" % where)
        kind = "directory" if is_dir else "file"
        raise Refused("unreadable %s %s: %s" % (kind, where, err.strerror))


def read_file(name, dir_fd, where):
    fd = open_entry(name, FILE_FLAGS, dir_fd, where, False)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):  # check: not-regular
            raise Refused("not a regular file: %s" % where)
        if info.st_nlink != 1:  # check: hardlink
            raise Refused("hardlink (link count %d): %s" % (info.st_nlink, where))
        chunks = []
        while True:
            try:
                chunk = os.read(fd, CHUNK)
            except OSError as err:
                raise Refused("unreadable file %s: %s" % (where, err.strerror))
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def walk(dir_fd, prefix, label, root, tree):
    try:
        names = sorted(os.listdir(dir_fd))
    except OSError as err:
        raise Refused("unreadable directory %s %s: %s" % (label, os.path.join(root, prefix), err.strerror))
    for name in names:
        rel = prefix + name
        where = "%s %s: %s" % (label, root, rel)
        try:
            info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        except OSError as err:
            raise Refused("unreadable entry %s: %s" % (where, err.strerror))
        mode = info.st_mode
        if stat.S_ISLNK(mode):  # check: symlink
            raise Refused("symlink: %s" % where)
        if stat.S_ISDIR(mode):
            child = open_entry(name, DIR_FLAGS, dir_fd, where, True)
            try:
                walk(child, rel + "/", label, root, tree)
            finally:
                os.close(child)
            continue
        if not stat.S_ISREG(mode):  # check: not-regular
            raise Refused("not a regular file: %s" % where)
        if info.st_nlink != 1:  # check: hardlink
            raise Refused("hardlink (link count %d): %s" % (info.st_nlink, where))
        if is_allowed(rel):
            tree.files[rel] = read_file(name, dir_fd, where)
        else:
            tree.ignored.append(rel)


def read_tree(root, label):
    """Read every allowed file of `root` into memory; list the rest as ignored."""
    if os.path.islink(root):  # check: symlink
        raise Refused("%s %s is a symlink" % (label, root))
    if not os.path.isdir(root):  # check: not-a-directory
        raise Refused("%s %s is not a directory" % (label, root))
    tree = Tree()
    fd = open_entry(root, DIR_FLAGS, None, "%s %s" % (label, root), True)
    try:
        walk(fd, "", label, root, tree)
    finally:
        os.close(fd)
    return tree


def write_file(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


def remove_path(path):
    """Best effort: the new output is already in place, so a leftover is harmless."""
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path, ignore_errors=True)
    else:
        try:
            os.unlink(path)
        except OSError:
            pass


def take_lake(out_real, staging):
    """Move the old output's `.lake` into `staging`; return (old, new) paths, or None.

    Only a real directory is moved: a link named `.lake` is left to go away with the old
    output. The staged tree never has a `.lake` of its own (the trusted one is not copied).
    """
    old = os.path.join(out_real, ".lake")
    if os.path.islink(old) or not os.path.isdir(old):
        return None
    new = os.path.join(staging, ".lake")
    os.rename(old, new)
    return old, new


def give_back_lake(kept):
    """Undo take_lake after a failure (best effort: the original error is what matters)."""
    old, new = kept
    try:
        os.rename(new, old)
    except OSError:
        pass


def assemble(trusted, submission, overlays, out, keep_lake=False):
    out_real = resolve_out(out)

    inputs = [("trusted", trusted), ("submission", submission)]
    inputs += [("overlay", o) for o in overlays]
    for label, path in inputs:
        real = os.path.realpath(path)
        if not os.path.isdir(real):  # check: not-a-directory
            raise Refused("%s %s is not a directory" % (label, path))
        if is_within(real, out_real) or is_within(out_real, real):  # check: overlaps
            raise Refused("--out %s overlaps %s %s" % (out, label, path))

    if os.path.islink(trusted):
        raise Refused("trusted %s is a symlink" % trusted)

    # Read everything first. Nothing on disk changes until all of it succeeded.
    sub_tree = read_tree(submission, "submission")
    overlay_trees = [read_tree(o, "overlay") for o in overlays]

    chosen = dict(sub_tree.files)
    ignored = set(sub_tree.ignored)
    overlaid = set()
    for tree in overlay_trees:
        chosen.update(tree.files)
        overlaid.update(tree.files)
        ignored.update(tree.ignored)
    report = {
        "copied": sorted(sub_tree.files),
        "ignored": sorted(ignored),
        "overlaid": sorted(overlaid),
    }

    parent = os.path.dirname(out_real)
    os.makedirs(parent, exist_ok=True)
    staging = tempfile.mkdtemp(prefix=".assemble-", dir=parent)
    try:
        shutil.copytree(
            trusted,
            staging,
            symlinks=True,
            ignore=shutil.ignore_patterns(".lake"),
            dirs_exist_ok=True,
        )
        for rel, data in chosen.items():
            write_file(os.path.join(staging, *rel.split("/")), data)
        write_file(
            os.path.join(staging, "assembly.json"),
            (json.dumps(report, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
        kept = take_lake(out_real, staging) if keep_lake else None
        try:
            aside = None
            if os.path.lexists(out_real):
                # Keep the old output until the new one is in place.
                aside = os.path.join(parent, ".assemble-old-" + uuid.uuid4().hex)
                os.rename(out_real, aside)
            try:
                os.replace(staging, out_real)
            except BaseException:
                if aside is not None:
                    os.rename(aside, out_real)
                raise
        except BaseException:
            if kept is not None:
                give_back_lake(kept)
            raise
        if aside is not None:
            remove_path(aside)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Assemble a trusted build directory.")
    parser.add_argument("--trusted", required=True, help="trusted specification tree")
    parser.add_argument("--submission", required=True, help="solver's submission tree")
    parser.add_argument(
        "--overlay",
        action="append",
        default=[],
        help="author-supplied overlay tree (repeatable; later overlays win)",
    )
    parser.add_argument(
        "--keep-lake",
        action="store_true",
        help="authoring only: carry the previous output's .lake over into the new output",
    )
    parser.add_argument("--out", required=True, help="output directory under $AEGIS_BUILD")
    args = parser.parse_args(argv)
    try:
        assemble(args.trusted, args.submission, args.overlay, args.out, args.keep_lake)
    except Refused as err:
        print("assemble.py: refused: %s" % err, file=sys.stderr)
        return EXIT_REFUSED
    except OSError as err:
        print("assemble.py: error: %s" % err, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
