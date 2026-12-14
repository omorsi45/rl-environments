"""The allowed outcomes of a public scenario, computed with the independent oracle
(`independent_oracle/abstract_model.py`), for the golden check of `authoring/solver_repo/public_fixtures/`.

A scenario is the `processes` list of a fixture (format: `authoring/solver_repo/tools/aegis_cli.py`).
Its events (docs/CONTRACT.md section 7.4): a clean `run` gives one `op` event per parsed op line
and a restart; a crashing `run` gives `op` events for the ops before the crash op and a `crash`
event for it; a `recover` gives `crash (read 0)`, which changes nothing either way. Every resolution
of the crash events (applied or not) gives one list of responses per process; the allowed outcomes
are the distinct ones.
"""

import itertools
import json
import sys
from pathlib import Path

from independent_oracle.abstract_model import Archive, parse_op

_BLANK = " \t\r\n"

# The public fixtures the starter (`authoring/starter/`) fails, and why (its bugs, design 06-P6
# P6a item 1); the sequential ones (`seq-*`) and the crash-free restart without snapshots pass.
STARTER_FAILS = {
    "compact-audit-and-duplicates",   # compaction drops the receipts of compacted transactions
    "compact-pinned-snapshot",        # pins kept only in memory, pinned images dropped by compaction
    "crash-commit-torn",              # recovery refuses the torn append (engine down)
    "crash-compaction",               # the journal is rewritten before the base: transactions lost
    "crash-interrupted-recovery",     # recovery refuses the torn append (engine down)
}


def parsed_ops(lines):
    """The parsed op lines of a process, in order, with None for a parse error; blank lines dropped."""
    return [(line, parse_op(line)) for line in lines if line.strip(_BLANK) != ""]


def check_crash_ops(processes):
    """Every crash names an op the process has (an index beyond the input would make it clean)."""
    for i, spec in enumerate(processes):
        crash = spec.get("crash") if "ops" in spec else None
        if crash is not None:
            count = sum(op is not None for _, op in parsed_ops(spec["ops"]))
            if crash["op"] >= count:
                raise ValueError(f"process {i}: crash op {crash['op']} but only {count} parsed op(s)")


def _responses(processes, decisions):
    """The responses of every process under one resolution (`decisions`: one bool per crashing run)."""
    state = Archive.empty()
    out = []
    choice = iter(decisions)
    for spec in processes:
        printed = []
        if "recover" in spec:
            out.append(printed)
            continue
        crash = spec.get("crash")
        index = 0
        for _line, op in parsed_ops(spec["ops"]):
            if op is None:
                printed.append({"error": "parse"})
                continue
            if crash is not None and index == crash["op"]:
                if next(choice):
                    state = state.apply(op)[1]
                break
            response, state = state.apply(op)
            printed.append(response)
            index += 1
        out.append(printed)
    return out


def outcomes(processes):
    """The allowed outcomes, as `[{"resolution": text, "responses": [[...], ...]}]` in a fixed order:
    resolutions enumerated with "applied" first for each crashing run, equal response lists merged."""
    check_crash_ops(processes)
    crashing = [i for i, spec in enumerate(processes) if "ops" in spec and spec.get("crash") is not None]
    merged = {}
    order = []
    for decisions in itertools.product((True, False), repeat=len(crashing)):
        responses = _responses(processes, decisions)
        key = json.dumps(responses, sort_keys=True)
        label = ", ".join(f"the crashed op of process {p} {'took effect' if d else 'did not take effect'}"
                          for p, d in zip(crashing, decisions)) or "no crash"
        if key not in merged:
            merged[key] = {"resolution": label, "responses": responses}
            order.append(key)
        else:
            merged[key]["resolution"] += "; or " + label
    return [merged[k] for k in order]


def refresh(path) -> None:
    """Rewrite the `outcomes` of the fixture at `path` from its `processes` (one-space JSON)."""
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data = {"description": data["description"], "processes": data["processes"],
            "outcomes": outcomes(data["processes"])}
    path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    # python -m authoring.testsupport.golden <fixture.json> ...: refresh the outcomes after editing
    # a fixture's processes (tests/test_public_fixtures.py checks them)
    for name in sys.argv[1:]:
        refresh(name)
