"""Merge solution directories into one submission tree for tests.

`merged(*dirs, dest)` copies each directory's `Aegis/` tree into `dest/Aegis/`, later directories
overwriting earlier ones, which is what the assembler does with a solution plus overlays. Engine A
as a submission is `merged(reference_solutions/journal_oriented, reference_solutions/common, dest=...)`.
Only `.lean` files under `Aegis/` are taken (the files a solver controls).
"""

import shutil
from pathlib import Path


def merged(*dirs, dest) -> Path:
    """Copy the `Aegis/` tree of every directory in `dirs` into `dest`; return `dest`."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for directory in dirs:
        root = Path(directory)
        source = root / "Aegis"
        if not source.is_dir():
            raise FileNotFoundError(f"{root} has no Aegis/ directory")
        for path in sorted(source.rglob("*.lean")):
            target = dest / path.relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
    return dest
