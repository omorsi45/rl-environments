"""Helpers that write small scripted controllers and run scenarios against them."""

import json
import textwrap
from pathlib import Path

from meridian.runtime import Runtime
from meridian.scenario import Commit, Scenario, WorkloadRequest
from meridian.state import PlatformState

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "controllers"

HEAD = """
import json, os, sys, time

_id = [0]


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()


def read():
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    return json.loads(line)


def fire_query(op, **args):
    _id[0] += 1
    send({"op": "query", "id": _id[0], "q": {"op": op, "args": args}})
    return _id[0]


def fire(op, **args):
    _id[0] += 1
    send({"op": "command", "id": _id[0], "c": {"op": op, "args": args}})
    return _id[0]


def query(op, **args):
    fire_query(op, **args)
    return read()


def command(op, **args):
    fire(op, **args)
    return read()


def done(msg):
    send({"op": "done", "invocation": msg["invocation"]})

"""

LOOP = """

while True:
    msg = read()
    if msg["op"] == "invoke":
        handle(msg)
"""


def write_controller(root: Path, handle_source: str, **substitutions: str) -> Path:
    """A controller directory whose `main.py` is the helpers, `def handle(msg)` from `handle_source`, and the loop.

    `@NAME@` in the source is replaced by `substitutions["NAME"]`.
    """
    source = textwrap.dedent(handle_source)
    for name, value in substitutions.items():
        source = source.replace(f"@{name}@", str(value))
    root.mkdir(parents=True, exist_ok=True)
    (root / "main.py").write_text(HEAD + source + LOOP)
    return root


def hr(tick, record_id="P-0001", status="active", deliver_at=None, effective_at=None, deleted=False):
    body = {} if deleted else {
        "status": status, "department_id": "D-X", "home_region": "eu", "kind": "employee", "display_name": "N",
    }  # fmt: skip
    return Commit(
        tick, "hr", record_id, effective_at, deleted, body, None if deliver_at is None else tuple(deliver_at)
    )


def account(tick, name, subject, deliver_at=None):
    body = {"subject_id": subject, "status": "enabled"}
    return Commit(
        tick, "accounts", name, None, False, body, None if deliver_at is None else tuple(deliver_at)
    )


def read_obs(path: Path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text().splitlines()]


def run(
    tmp_path, controller_dir, *, start=0, end=20, commits=(), outages=(), crashes=(), workload=(), seed="t",
    state=None, limits=None, business=None, name="out", initial_snapshot=None,
):  # fmt: skip
    """Run a scenario; return `(result, observation records, final state)`."""
    scenario = Scenario(
        "T",
        seed,
        start,
        end,
        initial_snapshot,
        tuple(commits),
        tuple(outages),
        tuple(crashes),
        tuple(workload),
    )
    state = state or PlatformState.new(seed)
    result = Runtime(state, scenario, controller_dir, tmp_path / name, limits=limits, business=business).run()
    return result, read_obs(result.obs_path), state


def request(rid, tick, account_id="a-one", action="finance.review", resource="FINANCE-S-01", region="eu",
            on_behalf_of=None, params=None):  # fmt: skip
    return WorkloadRequest(rid, tick, region, account_id, action, resource, on_behalf_of, params or {})


def kinds_at(obs, tick):
    return [r["k"] for r in obs if r.get("t") == tick]


def of(obs, kind):
    return [r for r in obs if r["k"] == kind]
