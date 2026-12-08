#!/usr/bin/env python3
"""Trusted project assembler.

Merges the trusted specification tree with the editable files of a solver's
submission (and optional author-supplied overlays) into a clean build directory.

    assemble.py --trusted <dir> --submission <dir> [--overlay <dir> ...] --out <dir>

Rules:
  * --out must be a strict descendant of $AEGIS_BUILD after realpath on both,
    and must not contain or sit inside any input directory.
  * The trusted tree is copied except for `.lake/` directories.
  * Only these submission and overlay files are copied:
        Aegis/Impl.lean, Aegis/Impl/**/*.lean, Aegis/Proofs.lean, Aegis/Proofs/**/*.lean
    Everything else is ignored and listed. Overlays are applied after the
    submission, in order, so they win over it.
  * Any symlink (file or directory, at any depth) in a submission or overlay
    aborts with exit status 2 before anything is touched.
  * <out>/assembly.json records {"copied", "ignored", "overlaid"} (sorted,
    relative, POSIX separators). "copied" and "ignored" cover the submission and
    all overlays; "overlaid" is every file that came from an overlay.

Exit status: 0 success, 2 refused (usage, unsafe path, symlink), 1 other failure.
Standard library only.
"""

import argparse
import json
import os
import shutil
import sys

EXIT_REFUSED = 2

ALLOWED_ROOT_FILES = ("Aegis/Impl.lean", "Aegis/Proofs.lean")
ALLOWED_TREES = ("Aegis/Impl/", "Aegis/Proofs/")


class Refused(Exception):
    """A validation failure: report on stderr and exit with status 2."""


def is_allowed(rel):
    if rel in ALLOWED_ROOT_FILES:
        return True
    return rel.endswith(".lean") and rel.startswith(ALLOWED_TREES)


def is_within(path, parent):
    """True when `path` equals `parent` or lies below it (both already realpath'd)."""
    return os.path.commonpath([path, parent]) == parent


def resolve_out(out):
    build = os.environ.get("AEGIS_BUILD")
    if not build:
        raise Refused("AEGIS_BUILD is not set; source scripts/env.sh first")
    build_real = os.path.realpath(build)
    out_real = os.path.realpath(out)
    if out_real == build_real or not is_within(out_real, build_real):
        raise Refused(
            "--out %s resolves to %s, which is not a strict descendant of AEGIS_BUILD (%s)"
            % (out, out_real, build_real)
        )
    return out_real


def scan_tree(root, label):
    """Return sorted relative POSIX paths of every file in `root`.

    Raises Refused if `root` is not a real directory or contains a symlink.
    """
    if os.path.islink(root):
        raise Refused("%s %s is a symlink" % (label, root))
    if not os.path.isdir(root):
        raise Refused("%s %s is not a directory" % (label, root))
    files = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            full = os.path.join(dirpath, name)
            if os.path.islink(full):
                rel = os.path.relpath(full, root)
                raise Refused("%s %s contains a symlink: %s" % (label, root, rel))
        for name in filenames:
            files.append(os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/"))
    return sorted(files)


def plan(sources):
    """Decide what to copy. `sources` is [(root, is_overlay, files)] in order.

    Returns (chosen, ignored, overlaid): chosen maps relative path to source
    file path, later sources replacing earlier ones.
    """
    chosen = {}
    ignored = set()
    overlaid = set()
    for root, is_overlay, files in sources:
        for rel in files:
            if is_allowed(rel):
                chosen[rel] = os.path.join(root, *rel.split("/"))
                if is_overlay:
                    overlaid.add(rel)
            else:
                ignored.add(rel)
    # A path an overlay supplied stays "overlaid" even if a later source replaced it.
    return chosen, sorted(ignored), sorted(overlaid)


def assemble(trusted, submission, overlays, out):
    out_real = resolve_out(out)

    inputs = [("trusted", trusted), ("submission", submission)]
    inputs += [("overlay", o) for o in overlays]
    for label, path in inputs:
        real = os.path.realpath(path)
        if not os.path.isdir(real):
            raise Refused("%s %s is not a directory" % (label, path))
        if is_within(real, out_real) or is_within(out_real, real):
            raise Refused("--out %s overlaps %s %s" % (out, label, path))

    if not os.path.isdir(trusted) or os.path.islink(trusted):
        raise Refused("trusted %s is not a real directory" % trusted)

    sources = [(submission, False, scan_tree(submission, "submission"))]
    for overlay in overlays:
        sources.append((overlay, True, scan_tree(overlay, "overlay")))
    chosen, ignored, overlaid = plan(sources)

    # Everything has been validated; only now touch the filesystem.
    if os.path.lexists(out_real):
        shutil.rmtree(out_real)
    os.makedirs(os.path.dirname(out_real), exist_ok=True)
    shutil.copytree(trusted, out_real, symlinks=True, ignore=shutil.ignore_patterns(".lake"))

    for rel, src in chosen.items():
        dest = os.path.join(out_real, *rel.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(src, dest)

    report = {"copied": sorted(chosen), "ignored": ignored, "overlaid": overlaid}
    with open(os.path.join(out_real, "assembly.json"), "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, sort_keys=True)
        handle.write("\n")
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
    parser.add_argument("--out", required=True, help="output directory under $AEGIS_BUILD")
    args = parser.parse_args(argv)
    try:
        assemble(args.trusted, args.submission, args.overlay, args.out)
    except Refused as err:
        print("assemble.py: refused: %s" % err, file=sys.stderr)
        return EXIT_REFUSED
    except OSError as err:
        print("assemble.py: error: %s" % err, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
