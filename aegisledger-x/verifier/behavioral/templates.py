"""Operation templates T1..T5 of the behavioral suite (design 02-P2, section 8 item 6), verbatim.

Keys are 0..2. Each template is a list of op lines; none contains a blank or a parse-error line,
so the index of a line is its parsed operation index.
"""

TEMPLATES = {
    # commits: committed, duplicate, rejected, snapshot, read, audit
    "T1": [
        "commit 1 0=1,1=2", "commit 2 0=3", "commit 1 0=9", "commit 3 -",
        "snapshot", "commit 4 1=5", "read 0", "audit",
    ],
    # compaction with pins: after `compact 2` pin 1 (below the horizon) becomes an image, pins 2 and 3
    # stay; `compact 3` then has a pin in [h, c) (2), a pin at c (3) and a pinned image below h (1);
    # the second `commit 1` is a duplicate of a compacted id
    "T2": [
        "commit 1 0=1", "snapshot", "commit 2 1=2", "snapshot", "commit 3 0=3", "snapshot",
        "compact 2", "commit 4 2=4", "compact 3", "commit 1 0=7", "readat 1 0", "readat 2 1", "audit",
    ],
    # compact then commit
    "T3": [
        "commit 1 0=1", "commit 2 0=2", "compact 2", "commit 3 1=3",
        "commit 4 0=4", "compact 4", "read 0", "audit",
    ],
    # checkpoints
    "T4": [
        "commit 1 0=1", "checkpoint", "commit 2 1=1", "checkpoint", "snapshot",
        "checkpoint", "compact 1", "checkpoint", "readat 2 1",
    ],
    # edges
    "T5": [
        "snapshot", "compact 0", "commit 1 0=1", "compact 0", "compact 5",
        "readat 0 0", "readat 2 0", "audit",
    ],
}
