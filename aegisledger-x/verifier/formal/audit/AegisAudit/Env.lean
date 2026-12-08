import Lean

/-!
Environment loading for the audit tool.

The tool runs outside the project it inspects, so the module search path is set explicitly:
the toolchain library, then `<project>/.lake/build/lib/lean`. `LEAN_PATH` is ignored on purpose
(`Lean.initSearchPath` would prepend it); the toolchain library comes first so a project cannot
shadow `Init`, `Std` or `Lean`.
-/

open Lean

namespace AegisAudit

/-- Set `Lean.searchPathRef` to the toolchain library plus the project's build library.
`Lean.findSysroot` honours `LEAN_SYSROOT`, otherwise it runs `lean --print-prefix`. -/
def setSearchPath (project : Option System.FilePath) : IO Unit := do
  let sysroot ← Lean.findSysroot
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

/-- Every constant, with its module, defined by an imported module satisfying `pred`, in import
order. Uses the per-module data of the environment header. -/
def constantsOfModules (env : Environment) (pred : Name → Bool) : Array (Name × ConstantInfo) :=
  Id.run do
    let hdr := env.header
    let mut out := #[]
    for h : idx in [0:hdr.moduleNames.size] do
      let mod := hdr.moduleNames[idx]
      if pred mod then
        if let some data := hdr.moduleData[idx]? then
          for c in data.constants do
            out := out.push (mod, c)
    return out

end AegisAudit
