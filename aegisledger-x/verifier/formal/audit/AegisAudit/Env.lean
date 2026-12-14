import Lean

/-!
Environment loading for the audit tool.

The tool runs outside the project it inspects, so the module search path is set explicitly:
the toolchain library, then `<project>/.lake/build/lib/lean`. `LEAN_PATH` is ignored on purpose
(`Lean.initSearchPath` would prepend it); the sysroot is always given explicitly (`resolveSysroot`);
the toolchain library comes first so a project cannot
shadow `Init`, `Std` or `Lean`.
-/

open Lean

namespace AegisAudit

/-- The sysroot of the toolchain whose library the tool imports from: `explicit` (the `--sysroot`
option) or else the `LEAN_SYSROOT` environment variable. There is no fallback to
`lean --print-prefix` or to any other discovery: the grader names the sysroot. The directory must
hold `lib/lean/Init.olean`, and the `lean` binary in it must be the same Lean (version and commit)
as this tool, so the `.olean` files read are the ones this tool's kernel structures describe. -/
def resolveSysroot (explicit : Option String) : IO System.FilePath := do
  let value ← match explicit with
    | some s => pure s
    | none => match (← IO.getEnv "LEAN_SYSROOT") with
      | some s => pure s
      | none => throw (IO.userError "no sysroot: pass --sysroot DIR or set LEAN_SYSROOT")
  if value.isEmpty then
    throw (IO.userError "the sysroot is empty")
  let root : System.FilePath := value
  let init := root / "lib" / "lean" / "Init.olean"
  unless (← init.pathExists) do
    throw (IO.userError s!"not a Lean sysroot: {init} does not exist")
  let leanBin := root / "bin" / "lean"
  let out ← IO.Process.output { cmd := leanBin.toString, args := #["--version"] }
  if out.exitCode != 0 then
    throw (IO.userError s!"{leanBin} --version failed (exit {out.exitCode}): {out.stderr}")
  let text := out.stdout
  unless (text.splitOn s!"version {Lean.versionStringCore}").length > 1
      && (text.splitOn s!"commit {Lean.githash}").length > 1 do
    throw (IO.userError
      s!"the sysroot's Lean is not this tool's Lean ({Lean.versionString}, commit {Lean.githash}): {text.trimAscii}")
  return root

/-- Set `Lean.searchPathRef` to the toolchain library of `sysroot` plus the project's build
library. -/
def setSearchPath (sysroot : System.FilePath) (project : Option System.FilePath) : IO Unit := do
  let builtin ← Lean.getBuiltinSearchPath sysroot
  let projectLib := match project with
    | some p => [p / ".lake" / "build" / "lib" / "lean"]
    | none => []
  Lean.searchPathRef.set (builtin ++ projectLib)

/-- Import the given modules with no extension state and no initializers (`loadExts := false`),
kernel trust level 0. -/
def importEnv (mods : List Name) : IO Environment :=
  Lean.importModules (mods.toArray.map fun m => ({ module := m } : Import)) {}

/-- Whether `mod` is `root` or a submodule of it, by name components (`Aegis.SpecTests` is not under
`Aegis.Spec`). -/
def moduleUnder (root mod : Name) : Bool := root.isPrefixOf mod

/-- A trusted module: `Aegis.Spec*` or `Aegis.Runtime*` (by name components). -/
def isTrustedModule (m : Name) : Bool :=
  moduleUnder `Aegis.Spec m || moduleUnder `Aegis.Runtime m

/-- A toolchain module by name: `Init`, `Std`, `Lean` and their submodules. -/
def isCoreModule (m : Name) : Bool :=
  moduleUnder `Init m || moduleUnder `Std m || moduleUnder `Lean m

/-- At most `cap` names, then a count of the rest. -/
def listNames (xs : Array String) (cap : Nat := 8) : String :=
  let shown := ", ".intercalate (xs.toList.take cap)
  if xs.size > cap then s!"{shown} and {xs.size - cap} more" else shown

/-- Every constant, with its module, defined by an imported module satisfying `pred`, in import
order. Uses the per-module data of the environment header. -/
def constantsOfModules (env : Environment) (pred : Name → Bool) :
    IO (Array (Name × ConstantInfo)) := do
  let hdr := env.header
  -- module `i` has the constants of `moduleData[i]`: the two arrays must be parallel
  unless hdr.moduleNames.size == hdr.moduleData.size do
    throw (IO.userError
      s!"environment header is inconsistent: {hdr.moduleNames.size} module names, {hdr.moduleData.size} module data entries")
  let mut out := #[]
  for idx in [0:hdr.moduleNames.size] do
    let mod := hdr.moduleNames[idx]!
    if pred mod then
      for c in hdr.moduleData[idx]!.constants do
        out := out.push (mod, c)
  return out

end AegisAudit
