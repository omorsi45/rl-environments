"""The solver repository: the tree that becomes `/app/aegis` in the agent image (design 06-P6, part
P6a item 3; the packaging script of part P6b writes it to `environment/repository/`).

    python -m authoring.packaging.repository --out DIR      writes the repository into DIR (under $AEGIS_BUILD)

Layout written by `write_repository(dest)`, in this order (later sources win on a clash, which the
function refuses):

1. the trusted project: every file of `specification/` except `.lake/` (`lean-toolchain`,
   `lakefile.toml`, `lake-manifest.json`, `Main.lean`, `Aegis.lean`, `Aegis/Spec*`, `Aegis/Runtime*`,
   `SpecTests*`, `obligations.json`), the same tree the grader assembles over;
2. the solver files: the `Aegis/` tree of each of `aegis_trees` (default: the starter), merged in
   order (only `.lean` files under `Aegis/Impl*` and `Aegis/Proofs*`);
3. `authoring/solver_repo/` without `instruction.md` (it becomes the task's `instruction.md`):
   `README.md`, `docs/`, `public_tests/`, `public_fixtures/`, `tools/`;
4. `docs/CONTRACT.md`, a copy of the authoring repo's `docs/CONTRACT.md`;
5. `tools/_lib/`: what the tools import, copied from the authoring repo (`TOOLS_LIB`), plus
   `tools/_lib/specification/`, a second pristine copy of `specification/` that
   `tools/obligation_report` assembles over (the grader's `specification/` role), so that edits
   to the repository's own trusted files do not reach the report, as in grading.

Every walk is sorted, file contents are copied byte for byte, and modes are fixed: 0755 for the
three tool scripts (`EXECUTABLES`), 0644 for every other file, 0755 for directories. Litter
(`.lake`, `__pycache__`, `.pytest_cache`, `.DS_Store`, `*.pyc`) is never copied.
"""

import argparse
import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SPECIFICATION = REPO / "specification"
STARTER = REPO / "authoring" / "starter"
SOLVER_REPO = REPO / "authoring" / "solver_repo"
CONTRACT = REPO / "docs" / "CONTRACT.md"

# Files of the authoring repo that tools/_lib/ holds at the same relative path (the grader's code
# that tools/obligation_report runs), and the audit tool's Lean sources.
TOOLS_LIB = (
    "verifier/__init__.py",
    "verifier/formal/__init__.py",
    "verifier/formal/assemble.py",
    "verifier/formal/audit_tool.py",
    "verifier/formal/grade.py",
    "verifier/formal/lean_command_keywords.txt",
    "verifier/formal/policy_scan.py",
    "verifier/formal/audit/lake-manifest.json",
    "verifier/formal/audit/lakefile.toml",
    "verifier/formal/audit/lean-toolchain",
)
TOOLS_LIB_TREES = ("verifier/formal/audit/AegisAudit",)
EXECUTABLES = ("tools/inspect", "tools/obligation_report", "tools/replay")
EXCLUDED_FROM_SOLVER_REPO = ("instruction.md",)
_LITTER_DIRS = {".lake", "__pycache__", ".pytest_cache", ".hypothesis"}
_LITTER_FILES = {".DS_Store"}


def _files(root: Path):
    """Relative posix paths of the regular files under `root`, sorted, litter skipped. A link or a
    special file is an error (nothing of the kind belongs in a source tree)."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _LITTER_DIRS)
        for name in sorted(filenames):
            if name in _LITTER_FILES or name.endswith(".pyc"):
                continue
            path = Path(dirpath) / name
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"not a regular file: {path}")
            out.append(path.relative_to(root).as_posix())
        for d in dirnames:
            if (Path(dirpath) / d).is_symlink():
                raise ValueError(f"a directory link: {Path(dirpath) / d}")
    return sorted(out)


def _solver_file(rel: str) -> bool:
    return rel in ("Aegis/Impl.lean", "Aegis/Proofs.lean") or (
        rel.endswith(".lean") and rel.startswith(("Aegis/Impl/", "Aegis/Proofs/")))


def plan(aegis_trees=None) -> dict:
    """{relative destination path: source path} of the repository, without writing anything."""
    entries = {}

    def put(rel, source):
        if rel in entries:
            raise ValueError(f"two sources for {rel}: {entries[rel]} and {source}")
        entries[rel] = source

    for rel in _files(SPECIFICATION):
        put(rel, SPECIFICATION / rel)
    solver = {}
    for tree in (aegis_trees if aegis_trees is not None else [STARTER]):
        tree = Path(tree)
        for rel in _files(tree):
            if rel.startswith("Aegis/"):
                if not _solver_file(rel):
                    raise ValueError(f"{tree}: {rel} is not a solver file")
                solver[rel] = tree / rel  # later trees win, like the assembler's overlays
    for rel, source in sorted(solver.items()):
        put(rel, source)
    for rel in _files(SOLVER_REPO):
        if rel not in EXCLUDED_FROM_SOLVER_REPO:
            put(rel, SOLVER_REPO / rel)
    put("docs/CONTRACT.md", CONTRACT)
    for rel in TOOLS_LIB:
        put(f"tools/_lib/{rel}", REPO / rel)
    for tree in TOOLS_LIB_TREES:
        for rel in _files(REPO / tree):
            put(f"tools/_lib/{tree}/{rel}", REPO / tree / rel)
    for rel in _files(SPECIFICATION):
        put(f"tools/_lib/specification/{rel}", SPECIFICATION / rel)
    return dict(sorted(entries.items()))


def write_repository(dest, aegis_trees=None) -> list:
    """Write the solver repository into `dest` (absent or empty); return the relative paths written."""
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise ValueError(f"{dest} is not empty")
    entries = plan(aegis_trees)
    dest.mkdir(parents=True, exist_ok=True)
    os.chmod(dest, 0o755)
    for rel, source in entries.items():
        target = dest / rel
        for parent in reversed(target.relative_to(dest).parents[:-1]):
            directory = dest / parent
            if not directory.is_dir():
                directory.mkdir()
                os.chmod(directory, 0o755)
        shutil.copyfile(source, target)
        os.chmod(target, 0o755 if rel in EXECUTABLES else 0o644)
    return list(entries)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="authoring.packaging.repository", description=__doc__.split("\n")[0])
    parser.add_argument("--out", required=True, help="an absent or empty directory under $AEGIS_BUILD")
    args = parser.parse_args(argv)
    build = os.environ.get("AEGIS_BUILD")
    out = Path(args.out).resolve()
    if not build or not out.is_relative_to(Path(build).resolve()) or out == Path(build).resolve():
        print("authoring.packaging.repository: --out must be below $AEGIS_BUILD (source scripts/env.sh)",
              file=sys.stderr)
        return 2
    written = write_repository(out)
    print(f"{len(written)} files written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
