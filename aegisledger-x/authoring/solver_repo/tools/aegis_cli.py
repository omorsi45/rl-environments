"""Drive the compiled `aegis` binary through scenario files (used by `tools/replay`,
`tools/inspect` and `public_tests/`). Standard library only.

A scenario is a JSON object (or a bare JSON list of processes):

    {"description": "...",
     "processes": [process, ...],
     "outcomes": [{"resolution": "...", "responses": [[response, ...], ...]}, ...]}   (optional)

Each process is one command, run in order on one data directory:

    {"ops": ["commit 1 0=1", ...]}                                  aegis run
    {"ops": [...], "crash": {"op": I, "k": K, "torn": false}}       aegis run --crash-op I --crash-k K [--torn]
    {"recover": {"k": null, "torn": false}}                         aegis recover
    {"recover": {"k": K, "torn": true}}                             aegis recover --crash-k K [--torn]

`outcomes` lists every allowed result: for each process, the list of JSON objects it prints on
standard output. A scenario with crashes has one outcome per distinct way the crashed operations
can be resolved (docs/CONTRACT.md section 7.1); a run passes when its responses equal one of them
and every process exits as expected (0 for a clean `run` or `recover`, 3 for a crash).
"""

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

TIMEOUT_SECONDS = 120
_BLANK = " \t\r\n"


class ScenarioError(ValueError):
    """The scenario file is malformed."""


@dataclass
class ProcessResult:
    spec: dict
    argv: list
    exit_code: int
    responses: list  # parsed JSON objects printed on stdout
    stdout: str
    stderr: str
    writes: list = field(default_factory=list)  # `writes N` counts from --trace-writes
    disk: list = None  # the four files after the process (slot lines), when inspected


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def default_binary() -> Path:
    """The binary `lake build` makes in this repository."""
    return repo_root() / ".lake" / "build" / "bin" / "aegis"


def _count(value):
    return type(value) is int and value >= 0


def validate_process(spec, where="process"):
    if not isinstance(spec, dict):
        raise ScenarioError(f"{where} is not an object")
    if "recover" in spec:
        if set(spec) != {"recover"}:
            raise ScenarioError(f"{where}: `recover` cannot be combined with other keys")
        rec = spec["recover"]
        if not isinstance(rec, dict) or set(rec) != {"k", "torn"}:
            raise ScenarioError(f"{where}: `recover` needs exactly the keys k and torn")
        if rec["k"] is not None and not _count(rec["k"]):
            raise ScenarioError(f"{where}: recover k must be null or a non-negative integer")
        if type(rec["torn"]) is not bool or (rec["torn"] and rec["k"] is None):
            raise ScenarioError(f"{where}: recover torn must be a bool, and true only with k")
        return
    if set(spec) - {"ops", "crash"}:
        raise ScenarioError(f"{where} has unknown keys {sorted(set(spec) - {'ops', 'crash'})}")
    ops = spec.get("ops")
    if not isinstance(ops, list) or not all(isinstance(line, str) and "\n" not in line for line in ops):
        raise ScenarioError(f"{where}: `ops` must be a list of single-line strings")
    crash = spec.get("crash")
    if crash is not None:
        if not isinstance(crash, dict) or set(crash) != {"op", "k", "torn"}:
            raise ScenarioError(f"{where}: `crash` needs exactly the keys op, k and torn")
        if not _count(crash["op"]) or not _count(crash["k"]) or type(crash["torn"]) is not bool:
            raise ScenarioError(f"{where}: crash op and k must be non-negative integers, torn a bool")


def load_scenario(path) -> dict:
    """The scenario at `path` as {"description", "processes", "outcomes"} (outcomes may be None)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ScenarioError(f"cannot read {path}: {exc}") from exc
    if isinstance(data, list):
        data = {"processes": data}
    if not isinstance(data, dict) or not isinstance(data.get("processes"), list):
        raise ScenarioError(f"{path}: expected an object with a `processes` list, or a list")
    unknown = set(data) - {"description", "processes", "outcomes"}
    if unknown:
        raise ScenarioError(f"{path}: unknown keys {sorted(unknown)}")
    for i, spec in enumerate(data["processes"]):
        validate_process(spec, f"process {i}")
    outcomes = data.get("outcomes")
    if outcomes is not None:
        if not isinstance(outcomes, list) or not outcomes:
            raise ScenarioError(f"{path}: `outcomes` must be a non-empty list")
        for j, outcome in enumerate(outcomes):
            if (not isinstance(outcome, dict) or set(outcome) != {"resolution", "responses"}
                    or not isinstance(outcome["responses"], list)
                    or len(outcome["responses"]) != len(data["processes"])):
                raise ScenarioError(f"{path}: outcome {j} needs `resolution` and one response list per process")
    return {"description": data.get("description", ""), "processes": data["processes"], "outcomes": outcomes}


def command(binary, data, spec, trace_writes=False) -> list:
    """The argument vector of one process."""
    if "recover" in spec:
        argv = [str(binary), "recover", "--data", str(data)]
        rec = spec["recover"]
        if rec["k"] is not None:
            argv += ["--crash-k", str(rec["k"])] + (["--torn"] if rec["torn"] else [])
    else:
        argv = [str(binary), "run", "--data", str(data)]
        crash = spec.get("crash")
        if crash is not None:
            argv += ["--crash-op", str(crash["op"]), "--crash-k", str(crash["k"])]
            if crash["torn"]:
                argv.append("--torn")
    if trace_writes:
        argv.append("--trace-writes")
    return argv


def expected_exit(spec) -> int:
    """0 for a clean process, 3 for one that crashes (a crash op beyond the input is not a crash,
    so scenario files only use crash ops that exist)."""
    if "recover" in spec:
        return 0 if spec["recover"]["k"] is None else 3
    return 0 if spec.get("crash") is None else 3


def inspect(binary, data) -> list:
    """The disk of `data` as four lists of slot lines (`aegis inspect`)."""
    result = subprocess.run([str(binary), "inspect", "--data", str(data)], capture_output=True, text=True,
                            timeout=TIMEOUT_SECONDS)
    if result.returncode != 0:
        raise RuntimeError(f"aegis inspect exited {result.returncode}: {result.stderr.strip()}")
    return json.loads(result.stdout)["files"]


def run_process(binary, data, spec, trace_writes=False, inspect_after=True) -> ProcessResult:
    argv = command(binary, data, spec, trace_writes)
    stdin = "".join(line + "\n" for line in spec.get("ops", []))
    result = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
    responses = []
    for line in result.stdout.splitlines():
        try:
            responses.append(json.loads(line))
        except ValueError:
            responses.append({"unparsed output": line})
    writes = [int(line.split()[1]) for line in result.stderr.splitlines()
              if line.startswith("writes ") and line.split()[1].isdigit()]
    disk = inspect(binary, data) if inspect_after else None
    return ProcessResult(spec, argv, result.returncode, responses, result.stdout, result.stderr, writes, disk)


def run(binary, processes, data, trace_writes=False, inspect_after=True) -> list:
    """Run every process in order on the data directory `data` (created if missing)."""
    Path(data).mkdir(parents=True, exist_ok=True)
    return [run_process(binary, data, spec, trace_writes, inspect_after) for spec in processes]


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True)  # `true` and `1` stay different


def check(results, outcomes):
    """None when the results match one outcome (and every exit code is as expected), else a message."""
    for i, res in enumerate(results):
        want = expected_exit(res.spec)
        if res.exit_code != want:
            return f"process {i} exited {res.exit_code}, expected {want} (stdout {res.stdout!r})"
    observed = _canonical([res.responses for res in results])
    if any(_canonical(o["responses"]) == observed for o in outcomes):
        return None
    lines = [f"the responses match none of the {len(outcomes)} allowed outcome(s)",
             "observed: " + json.dumps([res.responses for res in results], separators=(",", ":"))]
    for outcome in outcomes:
        lines.append(f"allowed ({outcome['resolution']}): "
                     + json.dumps(outcome["responses"], separators=(",", ":")))
    return "\n".join(lines)


def run_and_check(binary, scenario, work=None):
    """Run `scenario` (as returned by `load_scenario`) on a fresh data directory; return
    (results, problem) with problem None when it passed."""
    owned = work is None
    work = Path(tempfile.mkdtemp(prefix="aegis-scenario-")) if owned else Path(work)
    try:
        data = work / "data"
        if data.exists():
            shutil.rmtree(data)
        results = run(binary, scenario["processes"], data, inspect_after=False)
        return results, check(results, scenario["outcomes"])
    finally:
        if owned:
            shutil.rmtree(work, ignore_errors=True)


def format_disk(disk) -> list:
    lines = []
    for f, slots in enumerate(disk):
        if not slots:
            lines.append(f"    file {f}: (empty)")
        for n, slot in enumerate(slots):
            lines.append(f"    file {f} slot {n}: {slot}")
    return lines


def format_process(i, res) -> list:
    """Human-readable lines for one process: each op line with its response, the exit code, the
    traced write counts and the disk afterwards."""
    lines = [f"process {i}: {' '.join(res.argv[1:])}"]
    responses = list(res.responses)
    writes = list(res.writes)
    crashed = res.exit_code == 3
    done = False
    for line in res.spec.get("ops", []):
        if line.strip(_BLANK) == "":
            lines.append(f"  {line!r:<24} (blank line: skipped)")
            continue
        if done:
            lines.append(f"  {line:<24} (not read: the process had crashed)")
            continue
        if responses:
            response = responses.pop(0)
            note = ""
            if response != {"error": "parse"} and writes:
                note = f"   [writes {writes.pop(0)}]"
            lines.append(f"  {line:<24} -> {json.dumps(response, separators=(',', ':'))}{note}")
        elif crashed:
            note = f"   [writes {writes.pop(0)}]" if writes else ""
            lines.append(f"  {line:<24} -> (crash here){note}")
            done = True
        else:
            lines.append(f"  {line:<24} -> (no response)")
    if "recover" in res.spec and writes:
        lines.append(f"  recover: writes {writes[0]}")
    for extra in responses:
        lines.append(f"  (extra output) {json.dumps(extra, separators=(',', ':'))}")
    lines.append(f"  exit {res.exit_code}" + ("" if res.exit_code == expected_exit(res.spec)
                                              else f" (expected {expected_exit(res.spec)})"))
    stderr = [line for line in res.stderr.splitlines() if not line.startswith("writes ")]
    for line in stderr:
        lines.append(f"  stderr: {line}")
    if res.disk is not None:
        lines.append("  disk after the process:")
        lines.extend(format_disk(res.disk))
    return lines
