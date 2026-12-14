"""Launcher of `mctl`, run as `python3 -I -S /app/bin/mctl.py` (the `/app/bin/mctl` wrapper does that).

`-I` ignores `PYTHONPATH`, so the launcher puts the platform directory on `sys.path` itself: `/app/platform`.
Only when Python runs without `-I` (the platform's own tests) does the environment variable `MCTL_PLATFORM`
name another directory.
"""

import os
import sys

PLATFORM = "/app/platform"


def platform_dir() -> str:
    if not sys.flags.isolated and os.environ.get("MCTL_PLATFORM"):
        return os.environ["MCTL_PLATFORM"]
    return PLATFORM


def main() -> int:
    platform = platform_dir()
    if not os.path.isdir(os.path.join(platform, "meridian", "mctl")):
        sys.stderr.write(f"mctl: the platform is not installed at {platform}\n")
        return 2
    sys.path.insert(0, platform)
    from meridian.mctl import main as mctl_main

    return mctl_main(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
