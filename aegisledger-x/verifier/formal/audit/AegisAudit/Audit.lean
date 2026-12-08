import Lean
import AegisAudit.Serialize
import AegisAudit.Env

/-!
The `audit` command: loading a built submission environment, the module whitelist and the trusted
equality check (design section 4 steps 1-3 and 9).

Toolchain API used (Lean v4.36.0): `Lean.importModules` (through `AegisAudit.importEnv`),
`Environment.header` with `EnvironmentHeader.moduleNames` / `moduleData`, `ModuleData.constants`,
`Lean.Json.parse`, `Json.getObjVal?`, `Json.getObjValAs?`, `Json.getArr?`,
`Json.mkObj`, `Std.HashMap`.
-/

open Lean

namespace AegisAudit

/-- A trusted module: `Aegis.Spec*` or `Aegis.Runtime*` (by name components). -/
def isTrustedModule (m : Name) : Bool :=
  moduleUnder `Aegis.Spec m || moduleUnder `Aegis.Runtime m

/-- A toolchain module by name: `Init`, `Std`, `Lean` and their submodules. -/
def isCoreModule (m : Name) : Bool :=
  moduleUnder `Init m || moduleUnder `Std m || moduleUnder `Lean m

/-- The modules a graded environment may contain besides the toolchain: the trusted modules, the
solver modules (`Aegis.Impl*`, `Aegis.Proofs*`), the root `Aegis` and `Main`. -/
def isAegisAllowedModule (m : Name) : Bool :=
  isTrustedModule m || moduleUnder `Aegis.Impl m || moduleUnder `Aegis.Proofs m
    || m == `Aegis || m == `Main

/-- At most `cap` names, then a count of the rest. -/
def listNames (xs : Array String) (cap : Nat := 8) : String :=
  let shown := ", ".intercalate (xs.toList.take cap)
  if xs.size > cap then s!"{shown} and {xs.size - cap} more" else shown

/-- Every constant of a trusted module as `(nameStr, serialized)`, sorted by name; fails when two
constants of the trusted modules have the same `nameStr`. Shared by `fingerprint` and `audit`, so
both see the same rows of the same environment. -/
def trustedRows (env : Environment) : IO (Array (String × String)) := do
  let entries ← constantsOfModules env isTrustedModule
  let mut rows : Array (String × String) := #[]
  for (_, c) in entries do
    rows := rows.push (nameStr c.name, serializeConstant c)
  let sorted := rows.qsort fun a b => a.1 < b.1 || (a.1 == b.1 && a.2 < b.2)
  for i in [1:sorted.size] do
    if sorted[i - 1]!.1 == sorted[i]!.1 then
      throw (IO.userError s!"duplicate constant name {sorted[i]!.1} in the trusted modules")
  return sorted

/-- The module whitelist (design section 4 step 2): `none` when every module of the environment is
a toolchain module (`Init`, `Std`, `Lean` prefixes) or an allowed Aegis module, else the reason.

A project module that merely carries a core name (`Lean.Evil`) cannot slip through by its prefix:
the search path lists the toolchain library first, and a module whose root directory exists there
is looked up only there, so the import fails (and `runAudit` reports that as a failed check). -/
def checkModules (env : Environment) : Option String :=
  let bad := env.header.moduleNames.filter fun m => !isCoreModule m && !isAegisAllowedModule m
  if bad.isEmpty then none
  else some s!"constants come from module(s) that are not allowed: {listNames (bad.map nameStr)}"

/-- A trusted fingerprint file: `{spec_hash, toolchain, lean_version, constants: [{name, serialized}]}`.
Only the fields the audit uses are read. -/
structure Fingerprint where
  leanVersion : String
  constants : Array (String × String)

def readFingerprint (path : String) : IO Fingerprint := do
  let text ← IO.FS.readFile path
  let fail {α : Type} (msg : String) : IO α := throw (IO.userError s!"fingerprint {path}: {msg}")
  let json ← match Json.parse text with
    | .ok j => pure j
    | .error e => fail s!"not valid JSON: {e}"
  let leanVersion ← match json.getObjValAs? String "lean_version" with
    | .ok v => pure v
    | .error e => fail e
  let arr ← match json.getObjVal? "constants" >>= Json.getArr? with
    | .ok a => pure a
    | .error e => fail e
  let mut rows : Array (String × String) := #[]
  for item in arr do
    match item.getObjValAs? String "name", item.getObjValAs? String "serialized" with
    | .ok n, .ok s => rows := rows.push (n, s)
    | _, _ => fail "a constant entry has no string `name` and `serialized`"
  return { leanVersion, constants := rows }

/-- Trusted equality (design section 4 step 3): every fingerprint entry exists in the environment's
trusted modules with an identical serialization, and the trusted modules define no other constant.
`none` when equal, else a reason that names the constants. -/
def checkTrusted (built : Array (String × String)) (fp : Fingerprint) : IO (Option String) := do
  if fp.leanVersion != Lean.versionString then
    return some s!"the fingerprint is for Lean {fp.leanVersion}, the tool is {Lean.versionString}"
  let mut want : Std.HashMap String String := {}
  for (n, s) in fp.constants do
    if want.contains n then
      throw (IO.userError s!"fingerprint lists the constant {n} twice")
    want := want.insert n s
  let mut got : Std.HashMap String String := {}
  for (n, s) in built do
    got := got.insert n s
  let altered := built.filterMap fun (n, s) =>
    match want.get? n with
    | some w => if w != s then some n else none
    | none => none
  let extra := built.filterMap fun (n, _) => if want.contains n then none else some n
  let missing := fp.constants.filterMap fun (n, _) => if got.contains n then none else some n
  let mut parts : Array String := #[]
  unless altered.isEmpty do
    parts := parts.push s!"trusted constant(s) altered: {listNames altered}"
  unless missing.isEmpty do
    parts := parts.push s!"trusted constant(s) missing from the build: {listNames missing}"
  unless extra.isEmpty do
    parts := parts.push s!"extra constant(s) in a trusted module: {listNames extra}"
  if parts.isEmpty then return none
  return some ("; ".intercalate parts.toList)

/-- Json for an optional reason: `null` when absent. -/
def reasonJson : Option String → Json
  | some r => Json.str r
  | none => Json.null

/-- `audit.json` of this stage. The fields of later stages are `null`; `ok` is `null` until every
check exists. A failed check has a `…_reason` string. -/
def auditJson (modulesReason trustedReason : Option String) : Json :=
  Json.mkObj [
    ("ok", Json.null),
    ("modules_ok", Json.bool modulesReason.isNone),
    ("modules_reason", reasonJson modulesReason),
    ("trusted_equal", Json.bool trustedReason.isNone),
    ("trusted_reason", reasonJson trustedReason),
    ("replay_ok", Json.null),
    ("replay_error", Json.null),
    ("engine_ok", Json.null),
    ("main_ok", Json.null),
    ("dependency_ok", Json.null),
    ("dependency_violations", Json.null),
    ("obligations", Json.null),
    ("defect_witness", Json.null)]

/-- Run the audit of the project at `project` and write `out`. Loading `Aegis` and `Main` is the
first step; when the import itself fails (a solver defining a name twice, a missing module) the
result is a failed module check, not an error of the tool. -/
def runAudit (sysroot : System.FilePath) (project fingerprint obligations out : String) : IO Unit := do
  -- a stale result of an earlier run must never be read as this run's: remove it first
  if (← System.FilePath.pathExists out) then IO.FS.removeFile out
  -- inputs of the later stages are read now, so a bad path fails before any work is done
  let fp ← readFingerprint fingerprint
  match Json.parse (← IO.FS.readFile obligations) with
  | .ok (.arr _) => pure ()
  | .ok _ => throw (IO.userError s!"obligations {obligations}: not a JSON array")
  | .error e => throw (IO.userError s!"obligations {obligations}: not valid JSON: {e}")
  setSearchPath sysroot (some (System.FilePath.mk project))
  let env? ← try
      pure (Except.ok (← importEnv [`Aegis, `Main]))
    catch e => pure (Except.error (toString e))
  let json ← match env? with
    | .error msg =>
      let why := s!"importing Aegis and Main failed: {msg}"
      pure (auditJson (some why) (some "the environment was not loaded"))
    | .ok env =>
      let modulesReason := checkModules env
      let trustedReason ← checkTrusted (← trustedRows env) fp
      pure (auditJson modulesReason trustedReason)
  IO.FS.writeFile out (json.compress ++ "\n")

end AegisAudit
