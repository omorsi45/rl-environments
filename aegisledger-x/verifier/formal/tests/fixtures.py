"""Fixture writers of the audit tests (shared by later audit tasks).

Rules (plan P4 global constraints): a writer edits text of a copy and raises unless each edit's
anchor occurs exactly once; it returns a `Path` under `$AEGIS_BUILD/fixtures/<name>-<uuid>`. A
build-level fixture (an edited copy of a finished build) is made with `derived_build`, which asserts
the build exited 0. The test using a fixture asserts that the constant it targets exists.

Two kinds of writer live here:
* fingerprint writers: a variant of the trusted fingerprint JSON (no Lean build);
* build writers: a copy of the toy engine's finished build with one edit to the assembled project
  (a trusted source file or the module graph), which a submission cannot do through the assembler
  but a tampered or misassembled grading tree could.
"""

import json
import uuid
from pathlib import Path

from verifier.formal.tests.conftest import aegis_build, derived_build


def edit_once(path: Path, old: str, new: str) -> None:
    """Replace `old` by `new` in the file; raise unless `old` occurs exactly once."""
    text = Path(path).read_text()
    if text.count(old) != 1:
        raise AssertionError(f"anchor {old!r} occurs {text.count(old)} times in {path}")
    Path(path).write_text(text.replace(old, new))


def _fixture_path(name: str, suffix: str = "") -> Path:
    root = aegis_build() / "fixtures"
    root.mkdir(parents=True, exist_ok=True)
    return root / f"{name}-{uuid.uuid4().hex[:8]}{suffix}"


def _entries(fingerprint: Path) -> tuple:
    data = json.loads(Path(fingerprint).read_text())
    return data, data["constants"]


def _only(constants: list, name: str) -> int:
    """Index of the one entry called `name`; raises unless there is exactly one."""
    hits = [i for i, c in enumerate(constants) if c["name"] == name]
    if len(hits) != 1:
        raise AssertionError(f"fingerprint has {len(hits)} entries named {name}")
    return hits[0]


def fingerprint_with_altered_entry(fingerprint: Path, constant: str) -> Path:
    """A copy of the fingerprint whose `serialized` text of `constant` differs by one character."""
    data, constants = _entries(fingerprint)
    index = _only(constants, constant)
    constants[index]["serialized"] += " "
    out = _fixture_path("fp-altered", ".json")
    out.write_text(json.dumps(data))
    return out


def fingerprint_without_entry(fingerprint: Path, constant: str) -> Path:
    """A copy of the fingerprint with the entry of `constant` removed (the build then has a trusted
    constant the fingerprint does not know)."""
    data, constants = _entries(fingerprint)
    del constants[_only(constants, constant)]
    out = _fixture_path("fp-removed", ".json")
    out.write_text(json.dumps(data))
    return out


def fingerprint_with_extra_entry(fingerprint: Path, constant: str) -> Path:
    """A copy of the fingerprint with one more entry called `constant` (a trusted constant the
    build does not have). Raises when the name is already present."""
    data, constants = _entries(fingerprint)
    if any(c["name"] == constant for c in constants):
        raise AssertionError(f"fingerprint already has {constant}")
    constants.append({"name": constant, "serialized": constants[0]["serialized"]})
    constants.sort(key=lambda c: c["name"])
    out = _fixture_path("fp-extra", ".json")
    out.write_text(json.dumps(data))
    return out


def build_with_altered_trusted_literal(base_build: Path) -> Path:
    """The base build with one digit literal of the trusted `Aegis.Runtime.parseNat` changed."""
    def edit(project: Path) -> None:
        edit_once(project / "Aegis" / "Runtime" / "Codec.lean", "c.toNat - 48", "c.toNat - 49")
    return derived_build(base_build, "trusted-literal", edit)


def build_with_extra_trusted_constant(base_build: Path) -> Path:
    """The base build with a new constant `Aegis.Runtime.sneakyExtra` in a trusted module."""
    def edit(project: Path) -> None:
        edit_once(project / "Aegis" / "Runtime" / "Codec.lean", "\nend Aegis.Runtime",
                  "\ndef sneakyExtra : Nat := 7\n\nend Aegis.Runtime")
    return derived_build(base_build, "trusted-extra", edit)


def build_with_extra_module(base_build: Path) -> Path:
    """The base build whose root module `Aegis` also imports a new module `Aegis.Extra`, which is
    not in the module whitelist."""
    def edit(project: Path) -> None:
        extra = project / "Aegis" / "Extra.lean"
        if extra.exists():
            raise AssertionError(f"{extra} already exists")
        extra.write_text("def Aegis.Extra.value : Nat := 1\n")
        edit_once(project / "Aegis.lean", "import Aegis.Proofs\n", "import Aegis.Proofs\nimport Aegis.Extra\n")
    return derived_build(base_build, "extra-module", edit)


def build_with_core_named_module(base_build: Path) -> Path:
    """The base build with a project module called `Lean.Evil` (a name under a toolchain root that
    has no file in the toolchain library), imported by `Aegis`. A second library `Evil` gives Lake a
    root for it."""
    def edit(project: Path) -> None:
        evil = project / "Lean" / "Evil.lean"
        if evil.exists():
            raise AssertionError(f"{evil} already exists")
        evil.parent.mkdir(parents=True, exist_ok=True)
        evil.write_text("def evilValue : Nat := 1\n")
        edit_once(project / "Aegis.lean", "import Aegis.Proofs\n", "import Aegis.Proofs\nimport Lean.Evil\n")
        lakefile = project / "lakefile.toml"
        lakefile.write_text(lakefile.read_text() + '\n[[lean_lib]]\nname = "Evil"\nroots = ["Lean.Evil"]\n')
    return derived_build(base_build, "core-named-module", edit)
