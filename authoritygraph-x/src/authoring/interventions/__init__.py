"""Correction variants of the shipped controller (`controller/`), two per defect class.

A variant is a directory `<category>/<a|b>/` holding replacement files for the shipped controller; applying it
copies the controller and puts those files over the copy. Each variant changes only the file of its own defect
class, so variants of different classes combine (`apply_overlays`). The variants are authoring content: they
decide the causal links of the ground truth [RPT-4] and are never shipped to the solver.
"""

from __future__ import annotations

import shutil
from pathlib import Path

__all__ = ["CATEGORIES", "ROOT", "VARIANTS", "apply_overlay", "apply_overlays", "variant_files"]

ROOT = Path(__file__).resolve().parent
CATEGORIES: tuple[str, ...] = (
    "checkpoint_before_apply",
    "exception_validity_window",
    "lifecycle_record_ordering",
    "nested_group_resolution",
)
VARIANTS: tuple[str, ...] = tuple(f"{category}/{name}" for category in CATEGORIES for name in ("a", "b"))
_SKIP = {"__pycache__"}


def variant_files(variant: str) -> list[str]:
    """The controller-relative paths a variant replaces, sorted."""
    if variant not in VARIANTS:
        raise ValueError(f"unknown correction variant {variant!r}; known: {', '.join(VARIANTS)}")
    base = ROOT / variant
    return sorted(
        p.relative_to(base).as_posix()
        for p in base.rglob("*")
        if p.is_file() and not _SKIP.intersection(p.relative_to(base).parts) and p.suffix != ".pyc"
    )


def apply_overlays(base: Path, variants: list[str], out: Path) -> Path:
    """Copy the controller `base` to `out` and apply every variant in `variants`; return `out`.

    Raise ValueError for an unknown variant or when two variants replace the same file, and FileExistsError
    when `out` exists and is not empty. Nothing is written when a check fails.
    """
    owner: dict[str, str] = {}
    for variant in variants:
        for name in variant_files(variant):
            if name in owner:
                raise ValueError(f"{owner[name]} and {variant} both replace {name}")
            owner[name] = variant
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f"{out} exists and is not empty")
    for name in owner:
        if not (Path(base) / name).is_file():
            raise ValueError(f"{owner[name]} replaces {name}, which the controller does not have")
    shutil.copytree(base, out, ignore=shutil.ignore_patterns(*_SKIP, "*.pyc"), dirs_exist_ok=True)
    for name, variant in sorted(owner.items()):
        shutil.copyfile(ROOT / variant / name, out / name)
    return out


def apply_overlay(base: Path, variant: str, out: Path) -> Path:
    """Copy the controller `base` to `out` with one correction variant applied; return `out`."""
    return apply_overlays(base, [variant], out)
