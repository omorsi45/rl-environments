import Lean
import AegisAudit.Serialize
import AegisAudit.Env
import AegisAudit.Replay
import AegisAudit.Obligations
import AegisAudit.Hooks

/-!
The `audit` command: loading a built submission environment, the module whitelist and the trusted
equality check (design section 4 steps 1-3 and 9); the replay stage is in `AegisAudit.Replay` and
the obligation and axiom stage in `AegisAudit.Obligations`.

Toolchain API used (Lean v4.36.0): `Lean.importModules` (through `AegisAudit.importEnv`),
`Environment.header` with `EnvironmentHeader.moduleNames` / `moduleData`, `ModuleData.constants`,
`Lean.Json.parse`, `Json.getObjVal?`, `Json.getObjValAs?`, `Json.getArr?`,
`Json.mkObj`, `Std.HashMap`; the replay stage is in `AegisAudit.Replay`.
-/

open Lean

namespace AegisAudit

/-- The modules a graded environment may contain besides the toolchain: the trusted modules, the
solver modules (`Aegis.Impl*`, `Aegis.Proofs*`), the root `Aegis` and `Main`. -/
def isAegisAllowedModule (m : Name) : Bool :=
  isTrustedModule m || isSolverModule m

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

/-- The names of the trusted modules (`Aegis.Spec*`, `Aegis.Runtime*`) among the modules of the
environment, sorted. A trusted module that defines no constant is invisible to the constant rows,
so the fingerprint records this list too. -/
def trustedModuleNames (env : Environment) : Array String :=
  (env.header.moduleNames.filter isTrustedModule).map nameStr |>.qsort (· < ·)

/-- The direct imports of every trusted module of the environment: `(module, imports)` sorted by
module, each import list sorted. A trusted module that imports a solver module would put solver
content into the replay base, so the fingerprint records these lists and the audit compares them. -/
def trustedImports (env : Environment) : IO (Array (String × Array String)) := do
  let hdr := env.header
  unless hdr.moduleNames.size == hdr.moduleData.size do
    throw (IO.userError
      s!"environment header is inconsistent: {hdr.moduleNames.size} module names, {hdr.moduleData.size} module data entries")
  let mut out : Array (String × Array String) := #[]
  for idx in [0:hdr.moduleNames.size] do
    let mod := hdr.moduleNames[idx]!
    if isTrustedModule mod then
      let imports := (hdr.moduleData[idx]!.imports.map fun i => nameStr i.module).qsort (· < ·)
      out := out.push (nameStr mod, imports)
  return out.qsort fun a b => a.1 < b.1

/-- The replay base check: the base (`Aegis.Spec` and `Aegis.Runtime` of the audited build) must
hold only toolchain and trusted modules, so every solver constant is replayed onto trusted content
alone. `none` when it does, else a reason naming the offending modules. -/
def checkReplayBase (base : Environment) : Option String :=
  let bad := base.header.moduleNames.filter fun m => !isCoreModule m && !isTrustedModule m
  if bad.isEmpty then none
  else some s!"the replay base (Aegis.Spec and Aegis.Runtime of the build) holds module(s) that are neither toolchain nor trusted: {listNames (bad.map nameStr)}"

/-- The module whitelist (design section 4 step 2): `none` when every module of the environment is
a toolchain module (`Init`, `Std`, `Lean` prefixes) or an allowed Aegis module, else the reason.

A project module that merely carries a core name (`Lean.Evil`) cannot slip through by its prefix:
the search path lists the toolchain library first, and a module whose root directory exists there
is looked up only there, so the import fails (and `runAudit` reports that as a failed check). -/
def checkModules (env : Environment) : Option String :=
  let bad := env.header.moduleNames.filter fun m => !isCoreModule m && !isAegisAllowedModule m
  if bad.isEmpty then none
  else some s!"constants come from module(s) that are not allowed: {listNames (bad.map nameStr)}"

/-- A trusted fingerprint file: `{spec_hash, toolchain, lean_version, trusted_modules: [name], trusted_imports: {module: [import]}, trusted_hooks: {module: {hook: count}}, constants: [{name, serialized}]}`.
Only the fields the audit uses are read. -/
structure Fingerprint where
  leanVersion : String
  modules : Array String
  imports : Array (String × Array String)
  /-- per trusted module, the non-zero counts of entries in the compiler-hook extensions -/
  hooks : Array (String × Array (String × Nat))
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
  let modules ← match json.getObjValAs? (Array String) "trusted_modules" with
    | .ok v => pure v
    | .error e => fail e
  let importsObj ← match json.getObjVal? "trusted_imports" >>= Json.getObj? with
    | .ok o => pure o
    | .error e => fail e
  let mut imports : Array (String × Array String) := #[]
  for (module, value) in importsObj.toList do
    match fromJson? (α := Array String) value with
    | .ok names => imports := imports.push (module, names.qsort (· < ·))
    | .error e => fail s!"trusted_imports of {module}: {e}"
  let hooksObj ← match json.getObjVal? "trusted_hooks" >>= Json.getObj? with
    | .ok o => pure o
    | .error e => fail e
  let mut hooks : Array (String × Array (String × Nat)) := #[]
  for (module, value) in hooksObj.toList do
    let countsObj ← match value.getObj? with
      | .ok o => pure o
      | .error e => fail s!"trusted_hooks of {module}: {e}"
    let mut counts : Array (String × Nat) := #[]
    for (label, n) in countsObj.toList do
      match fromJson? (α := Nat) n with
      | .ok n => counts := counts.push (label, n)
      | .error e => fail s!"trusted_hooks of {module}, {label}: {e}"
    hooks := hooks.push (module, counts.qsort fun a b => a.1 < b.1)
  let arr ← match json.getObjVal? "constants" >>= Json.getArr? with
    | .ok a => pure a
    | .error e => fail e
  let mut rows : Array (String × String) := #[]
  for item in arr do
    match item.getObjValAs? String "name", item.getObjValAs? String "serialized" with
    | .ok n, .ok s => rows := rows.push (n, s)
    | _, _ => fail "a constant entry has no string `name` and `serialized`"
  return { leanVersion, modules, imports, hooks, constants := rows }

/-- Trusted equality (design section 4 step 3): every fingerprint entry exists in the environment's
trusted modules with an identical serialization, the trusted modules define no other constant, and
the set of trusted modules and their direct imports are the fingerprint's. `none` when equal, else a reason that names the
constants and modules. -/
def checkTrusted (built : Array (String × String)) (builtModules : Array String)
    (builtImports : Array (String × Array String))
    (builtHooks : Array (String × Array (String × Nat))) (fp : Fingerprint) : IO (Option String) := do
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
  let extraModules := builtModules.filter fun m => !fp.modules.contains m
  let missingModules := fp.modules.filter fun m => !builtModules.contains m
  -- the direct imports of the trusted modules both sides have
  let mut changedImports : Array String := #[]
  for (m, imps) in builtImports do
    match fp.imports.find? (·.1 == m) with
    | some (_, fpImps) =>
      if fpImps != imps then
        let added := imps.filter fun i => !fpImps.contains i
        let lacking := fpImps.filter fun i => !imps.contains i
        let mut what : Array String := #[]
        unless added.isEmpty do what := what.push s!"the build adds {listNames added}"
        unless lacking.isEmpty do what := what.push s!"the build lacks {listNames lacking}"
        changedImports := changedImports.push s!"{m} ({"; ".intercalate what.toList})"
    | none => pure ()
  -- the compiler-hook entries each trusted module contributes: exactly the reference build's
  let mut changedHooks : Array String := #[]
  for (m, counts) in builtHooks do
    let wanted := ((fp.hooks.find? (·.1 == m)).map (·.2)).getD #[]
    if wanted != counts then
      let labels := (counts.map (·.1) ++ wanted.map (·.1)).qsort (· < ·) |>.toList.eraseDups
      let count (xs : Array (String × Nat)) (l : String) : Nat := ((xs.find? (·.1 == l)).map (·.2)).getD 0
      let what := labels.filterMap fun l =>
        if count counts l != count wanted l then
          some s!"{l}: {count wanted l} in the fingerprint, {count counts l} in the build"
        else none
      changedHooks := changedHooks.push s!"{m} ({"; ".intercalate what})"
  let mut parts : Array String := #[]
  unless altered.isEmpty do
    parts := parts.push s!"trusted constant(s) altered: {listNames altered}"
  unless missing.isEmpty do
    parts := parts.push s!"trusted constant(s) missing from the build: {listNames missing}"
  unless extra.isEmpty do
    parts := parts.push s!"extra constant(s) in a trusted module: {listNames extra}"
  unless extraModules.isEmpty do
    parts := parts.push s!"extra trusted module(s) in the build: {listNames extraModules}"
  unless missingModules.isEmpty do
    parts := parts.push s!"trusted module(s) missing from the build: {listNames missingModules}"
  unless changedImports.isEmpty do
    parts := parts.push s!"trusted module(s) with changed imports: {listNames changedImports}"
  unless changedHooks.isEmpty do
    parts := parts.push s!"trusted module(s) with changed compiler-hook entries: {listNames changedHooks}"
  if parts.isEmpty then return none
  return some ("; ".intercalate parts.toList)

/-- Json for an optional reason: `null` when absent. -/
def reasonJson : Option String → Json
  | some r => Json.str r
  | none => Json.null

/-- `audit.json`. `ok` is `modules_ok ∧ trusted_equal ∧ replay_ok ∧ engine_ok ∧ main_ok ∧
dependency_ok ∧` every obligation counted; it is `false` when the environment was not loaded. A
failed check has a `…_reason` (the replay: `replay_error`, with `replay_error_kind`; an obligation:
its `reason`; the engine and main checks: `engine_reason` and `main_reason`; the dependency check:
the rows of `dependency_violations`, each `{constant, module, reason}`). `obligations` is `null`
only when the environment was not loaded. -/
def auditJson (modulesReason trustedReason : Option String) (replay : Option ReplayResult)
    (replayNote : Option String) (report : Option ObligationReport := none)
    (deps : Option DependencyReport := none) : Json :=
  let replayError : Option String := match replay with
    | some r => r.error
    | none => replayNote
  let replayOk := replayError.isNone
  let obligationsCounted := match report with
    | some r => r.allOk && replayOk
    | none => false
  let notLoaded := "the environment was not loaded"
  let engineReason := match deps with | some d => d.engineReason | none => some notLoaded
  let mainReason := match deps with | some d => d.mainReason | none => some notLoaded
  let dependencyOk := match deps with | some d => d.dependencyOk | none => false
  let ok := modulesReason.isNone && trustedReason.isNone && replayOk && engineReason.isNone &&
    mainReason.isNone && dependencyOk && obligationsCounted
  Json.mkObj [
    ("ok", Json.bool ok),
    ("modules_ok", Json.bool modulesReason.isNone),
    ("modules_reason", reasonJson modulesReason),
    ("trusted_equal", Json.bool trustedReason.isNone),
    ("trusted_reason", reasonJson trustedReason),
    ("replay_ok", Json.bool replayOk),
    ("replay_error", reasonJson replayError),
    ("replay_error_kind", match replayError with
      | some e => Json.str (classifyReplayError e)
      | none => Json.null),
    ("replay_checked", match replay with | some r => Json.num r.checked | none => Json.null),
    ("replay_skipped", match replay with | some r => Json.num r.skipped | none => Json.null),
    ("replay_obligations_checked",
      match replay with | some r => Json.num r.obligationsChecked | none => Json.null),
    ("engine_ok", Json.bool engineReason.isNone),
    ("engine_reason", reasonJson engineReason),
    ("main_ok", Json.bool mainReason.isNone),
    ("main_reason", reasonJson mainReason),
    ("dependency_ok", Json.bool dependencyOk),
    ("dependency_violations", match deps with
      | some d => Json.arr (d.violations.map Violation.toJson)
      | none => Json.arr #[(Violation.toJson
          { constant := "", module := "", reason := notLoaded })]),
    ("dependency_reached", match deps with | some d => Json.num d.reached | none => Json.null),
    ("dependency_reached_solver", match deps with
      | some d => Json.arr (d.reachedSolver.map fun n => Json.str (nameStr n))
      | none => Json.null),
    ("obligations", match report with | some r => Json.arr r.rows | none => Json.null),
    ("defect_witness", match report with | some r => r.defect | none => Json.null)]

/-- Run the audit of the project at `project` and write `out`. Loading `Aegis` and `Main` is the
first step; when the import itself fails (a solver defining a name twice, a missing module) the
result is a failed module check, not an error of the tool. -/
def runAudit (sysroot : System.FilePath) (project fingerprint obligations out : String) : IO Unit := do
  -- a stale result of an earlier run must never be read as this run's: remove it first
  if (← System.FilePath.pathExists out) then IO.FS.removeFile out
  -- inputs of the later stages are read now, so a bad path fails before any work is done
  let fp ← readFingerprint fingerprint
  let obligationSpecs : Array ObligationSpec ← match Json.parse (← IO.FS.readFile obligations) with
    | .ok (.arr items) =>
      items.mapM fun item => match item.getObjValAs? String "theorem", item.getObjValAs? String "prop" with
        | .ok n, .ok p => pure { theoremName := n.toName, prop := p.toName }
        | _, _ => throw (IO.userError
            s!"obligations {obligations}: an entry has no string `theorem` and `prop`")
    | .ok _ => throw (IO.userError s!"obligations {obligations}: not a JSON array")
    | .error e => throw (IO.userError s!"obligations {obligations}: not valid JSON: {e}")
  setSearchPath sysroot (some (System.FilePath.mk project))
  let env? ← try
      pure (Except.ok (← importEnv [`Aegis, `Main]))
    catch e => pure (Except.error (toString e))
  let json ← match env? with
    | .error msg =>
      let why := s!"importing Aegis and Main failed: {msg}"
      pure (auditJson (some why) (some "the environment was not loaded") none
        (some "the environment was not loaded"))
    | .ok env =>
      let modulesReason := checkModules env
      let trustedReason ← checkTrusted (← trustedRows env) (trustedModuleNames env)
        (← trustedImports env) (← trustedHookCounts env) fp
      -- compiler hooks, engine, main and the walk from the engine (on the loaded environment: the
      -- replay skips unsafe and partial constants, which this stage must see)
      let deps ← runHooksAudit env
      -- the base of the replay: the trusted modules of this same build, and nothing else
      let base ← importEnv [`Aegis.Spec, `Aegis.Runtime]
      -- the obligations are read from the replayed kernel environment when there is one; when the
      -- replay did not run or failed, from the loaded environment's kernel view (the same `Expr`s:
      -- the replay's own failure already fails the audit, and the grader gates on `replay_ok`)
      let loaded : Name → Option ConstantInfo := fun n => env.toKernelEnv.constants.find? n
      match checkReplayBase base with
      | some why =>
        let report ← auditObligations loaded false obligationSpecs
        pure (auditJson modulesReason trustedReason none (some why) (some report) (some deps))
      | none =>
        let replay ← replaySolver env base (obligationSpecs.map (·.theoremName))
        let find : Name → Option ConstantInfo := match replay.env with
          | some kenv => fun n => kenv.constants.find? n
          | none => loaded
        let report ← auditObligations find replay.error.isNone obligationSpecs
        pure (auditJson modulesReason trustedReason (some replay) none (some report) (some deps))
  IO.FS.writeFile out (json.compress ++ "\n")

end AegisAudit
