"""Build a solution into a binary through scripts/build_solution.sh.

Used by the test fixtures of tests/, independent_oracle/tests/ and verifier/behavioral/tests/.
Run the tests through `make` so that scripts/env.sh has exported AEGIS_BUILD.
"""

import os
import subprocess
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]


def build(solution: Path, *overlays: Path, name: str, extra_env=None) -> Path:
    """Build `solution` (plus `overlays`) as build directory `name`; return the binary path.

    Runs `sh scripts/build_solution.sh <solution> [overlay ...]` with AEGIS_BUILD_NAME=name,
    so two builds of directories with the same basename do not collide. The script's last
    stdout line is the binary path. Raises RuntimeError with the build output on any failure.
    """
    # Fixture builds are clean unless the caller asks otherwise: an exported AEGIS_KEEP_LAKE in
    # the operator's shell must not turn them incremental.
    env = {k: v for k, v in os.environ.items() if k != "AEGIS_KEEP_LAKE"}
    env.update(AEGIS_BUILD_NAME=name, **(extra_env or {}))
    command = ["sh", str(_REPO_ROOT / "scripts" / "build_solution.sh"),
               str(solution), *[str(o) for o in overlays]]
    result = subprocess.run(command, capture_output=True, text=True, env=env)
    if result.returncode != 0:
        raise RuntimeError(
            f"build of {solution} as {name} failed (exit {result.returncode}):\n"
            f"{result.stdout}\n{result.stderr}"
        )
    lines = result.stdout.strip().splitlines()
    if not lines:
        raise RuntimeError(f"build of {solution} as {name} printed no binary path:\n{result.stderr}")
    binary = Path(lines[-1])
    if not binary.is_file():
        raise RuntimeError(f"build of {solution} as {name}: binary not found: {binary}")
    return binary
