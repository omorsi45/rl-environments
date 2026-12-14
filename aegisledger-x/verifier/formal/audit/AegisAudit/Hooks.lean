import Lean
import AegisAudit.Serialize
import AegisAudit.Env
import AegisAudit.Replay
import AegisAudit.Obligations

/-!
The engine, main, dependency and compiler-hook audit (design section 4 steps 6, 7 and 9, section 8
items 6 and 7, section 9 item 3).

What the kernel proved is about the kernel definitions. The binary runs the compiled code, and the
compiler can be told to compile something else: `@[implemented_by]`, `@[extern]`, `@[export]`,
`@[init]` and `@[builtin_init]` (run at start-up), and `@[csimp]` (a rewrite of one constant into
another in compiled code). This stage checks that none of that happens:

* hooks: every module that is neither a toolchain module nor a trusted one contributes zero entries
  to the six hook extensions, and every trusted module contributes exactly what the reference
  (trusted-only) build contributes (the fingerprint records the counts);
* engine: `Aegis.Impl.engine` is a safe definition of type `Aegis.Spec.Engine`;
* main: `Main.main` is the trusted application `Aegis.Runtime.mainWith Aegis.Impl.engine`, and the
  other constants of module `Main` are internal;
* dependencies: nothing reachable from the engine (through types and values, transitively) that
  lives in a solver module is unsafe, partial or opaque, and `IO.RealWorld` is not reachable (safe
  code can run `IO` through `EStateM.run`), nor is a core `@[extern]` constant whose type mentions
  `IO`, `EIO` or `BaseIO`.

Toolchain API used (Lean v4.36.0), recorded here as the task requires:
* the hook extensions are read from `ModuleData.entries : Array (Name × Array EnvExtensionEntry)`
  of the environment header (`Lean/Environment.lean`), by extension name. The registered extension
  objects are not used for the entries: the tool imports with `loadExts := false`, so the
  `PersistentEnvExtension.getModuleEntries` view (`importedEntries` of the extension state) is not
  populated by it. The extension names come from the registered objects themselves:
  `Lean.Compiler.implementedByAttr.ext.name` (`Lean/Compiler/ImplementedByAttr.lean`),
  `Lean.externAttr.ext.name` (`ExternAttr.lean`), `Lean.exportAttr.ext.name` (`ExportAttr.lean`),
  `Lean.regularInitAttr.ext.name` and `Lean.builtinInitAttr.ext.name` (`InitAttr.lean`),
  `Lean.Compiler.CSimp.ext.ext.name` (`CSimpAttr.lean`, a `ScopedEnvExtension`, whose `ext` field is
  the `PersistentEnvExtension`);
* the entry types, to read the declaration an entry belongs to (an `unsafeCast` of the opaque
  `EnvExtensionEntry`; the cast is to the type the extension declares): `Name × α` for the
  parametric attributes (`ParametricAttribute`, `Lean/Attributes.lean`) and
  `ScopedEnvExtension.Entry Compiler.CSimp.Entry` (`.global`/`.scoped`, with `thmName`) for csimp;
* `Lean.Expr.getUsedConstants`, `Lean.Expr.eta`, `Lean.Name.isInternal`,
  `Lean.ConstantInfo.isUnsafe` / `isPartial`, `DefinitionVal.safety`.
-/

open Lean

namespace AegisAudit

/-! ### The hook extensions -/

/-- One compiler-hook extension: the label used in reasons and the extension's name. -/
structure HookKind where
  label : String
  ext : Name

/-- The six extensions through which compiled code can differ from the kernel definitions. -/
def hookKinds : Array HookKind := #[
  { label := "implemented_by", ext := Lean.Compiler.implementedByAttr.ext.name },
  { label := "extern", ext := Lean.externAttr.ext.name },
  { label := "export", ext := Lean.exportAttr.ext.name },
  { label := "init", ext := Lean.regularInitAttr.ext.name },
  { label := "builtin_init", ext := Lean.builtinInitAttr.ext.name },
  { label := "csimp", ext := Lean.Compiler.CSimp.ext.ext.name }]

/-- The declaration an entry of a hook extension belongs to (for csimp, the theorem). Unsafe cast
of the opaque entry to the type the extension declares. -/
unsafe def entryDeclUnsafe (isCSimp : Bool) (e : EnvExtensionEntry) : Name :=
  if isCSimp then
    match (unsafeCast e : ScopedEnvExtension.Entry Compiler.CSimp.Entry) with
    | .global x => x.thmName
    | .scoped _ x => x.thmName
  else
    (unsafeCast e : Name × Unit).1

@[implemented_by entryDeclUnsafe]
opaque entryDecl (isCSimp : Bool) (e : EnvExtensionEntry) : Name

/-- The implementation an entry of the `implemented_by` extension names (`Name × Name`). -/
unsafe def entryImplUnsafe (e : EnvExtensionEntry) : Name :=
  (unsafeCast e : Name × Name).2

@[implemented_by entryImplUnsafe]
opaque entryImpl (e : EnvExtensionEntry) : Name

/-- One hook entry: the module that contributes it, the hook and the declaration. -/
structure HookEntry where
  module : Name
  kind : String
  decl : Name
  /-- the implementation named by an `implemented_by` entry; anonymous for the other hooks -/
  impl : Name := .anonymous

private def checkHeader (env : Environment) : IO Unit := do
  let hdr := env.header
  unless hdr.moduleNames.size == hdr.moduleData.size do
    throw (IO.userError
      s!"environment header is inconsistent: {hdr.moduleNames.size} module names, {hdr.moduleData.size} module data entries")

/-- Every hook entry contributed by a module of the environment satisfying `pred`. -/
def hookEntries (env : Environment) (pred : Name → Bool) : IO (Array HookEntry) := do
  checkHeader env
  let hdr := env.header
  let mut out : Array HookEntry := #[]
  for idx in [0:hdr.moduleNames.size] do
    let mod := hdr.moduleNames[idx]!
    if pred mod then
      for (extName, entries) in hdr.moduleData[idx]!.entries do
        for k in hookKinds do
          if k.ext == extName then
            for e in entries do
              out := out.push { module := mod, kind := k.label, decl := entryDecl (k.label == "csimp") e,
                                impl := if k.label == "implemented_by" then entryImpl e else .anonymous }
  return out

/-- For every trusted module of the environment, how many entries it contributes to each hook
extension (only the non-zero counts, sorted by label), sorted by module. -/
def trustedHookCounts (env : Environment) : IO (Array (String × Array (String × Nat))) := do
  let entries ← hookEntries env isTrustedModule
  let mut out : Array (String × Array (String × Nat)) := #[]
  for mod in trustedModuleList env do
    let mine := entries.filter (·.module == mod)
    let counts := (hookKinds.map (·.label)).qsort (· < ·) |>.filterMap fun label =>
      let n := (mine.filter (·.kind == label)).size
      if n == 0 then none else some (label, n)
    out := out.push (nameStr mod, counts)
  return out.qsort fun a b => a.1 < b.1
where
  trustedModuleList (env : Environment) : Array Name := env.header.moduleNames.filter isTrustedModule

/-- Every constant of a module that is neither a toolchain module nor a trusted one, by name. -/
def solverLike (m : Name) : Bool := !isCoreModule m && !isTrustedModule m

/-- Entries of every extension of every non-toolchain module (a test helper): `(module, [(extension,
count)])` for the extensions with at least one entry. -/
def extensionCounts (env : Environment) : IO (Array (String × Array (String × Nat))) := do
  checkHeader env
  let hdr := env.header
  let mut out := #[]
  for idx in [0:hdr.moduleNames.size] do
    let mod := hdr.moduleNames[idx]!
    unless isCoreModule mod do
      let counts := hdr.moduleData[idx]!.entries.filterMap fun (n, es) =>
        if es.isEmpty then none else some (nameStr n, es.size)
      out := out.push (nameStr mod, counts.qsort fun a b => a.1 < b.1)
  return out

/-! ### The one hook the toolchain registers itself

Lean generates, for every inductive type `I` that eliminates into `Type`, a function
`I.ctorIdx : I → Nat` (`Lean/Meta/Constructions/CtorIdx.lean`) registered with
`@[implemented_by I.ctorIdx._impl]`, where `_impl` is an unsafe definition that reads the object
tag (`getObjTagNat`). So every solver module with an inductive type contributes such an entry, and
so do the trusted modules of the reference build. The entry is accepted only when the declaration
and its implementation have exactly the shape the generator produces: the declaration is
`fun params x => I.casesOn params motive indices x (fun .. => 0) (fun .. => 1) ...` (the literal
`0` when `I` has one constructor), and the implementation is `fun .. x => getObjTagNat _ x`. The
constructor index the kernel computes then equals the tag the binary reads. -/

/-- The body of nested lambdas. -/
def stripLambdas : Expr → Expr
  | .lam _ _ b _ => stripLambdas b
  | e => e

/-- Whether `decl`/`impl` is the `ctorIdx` pair the toolchain generates for an inductive type. -/
def isGeneratedCtorIdx (find : Name → Option ConstantInfo) (decl impl : Name) : Bool :=
  let ind := decl.getPrefix
  let shape : Bool :=
    match find ind, find decl, find impl with
    | some (.inductInfo iv), some (.defnInfo d), some (.defnInfo i) =>
      let implBody := stripLambdas (stripMData i.value)
      let implOk := i.safety == .unsafe && implBody.getAppFn.isConstOf `getObjTagNat &&
        implBody.getAppNumArgs == 2 && implBody.appArg! == .bvar 0
      let body := stripLambdas (stripMData d.value)
      let n := iv.ctors.length
      let args := body.getAppArgs
      let declOk := d.safety == .safe &&
        (if n == 1 then body == .lit (.natVal 0)
         else
           body.getAppFn.isConstOf (Name.mkStr ind "casesOn") &&
           args.size == iv.numParams + 1 + iv.numIndices + 1 + n &&
           (List.range n).all fun k => stripLambdas (stripMData args[args.size - n + k]!) == .lit (.natVal k))
      implOk && declOk
    | _, _, _ => false
  decl == Name.mkStr ind "ctorIdx" && impl == Name.mkStr decl "_impl" && shape

/-! ### The report -/

/-- One finding of the dependency audit. -/
structure Violation where
  constant : String
  module : String
  reason : String

def Violation.toJson (v : Violation) : Json :=
  Json.mkObj [("constant", Json.str v.constant), ("module", Json.str v.module),
    ("reason", Json.str v.reason)]

/-- The outcome of this stage. -/
structure DependencyReport where
  engineReason : Option String
  mainReason : Option String
  violations : Array Violation
  /-- how many constants are reachable from the engine (a sanity figure) -/
  reached : Nat
  /-- the reachable constants that solver modules define, sorted (what the checks above looked at) -/
  reachedSolver : Array Name

def DependencyReport.engineOk (r : DependencyReport) : Bool := r.engineReason.isNone
def DependencyReport.mainOk (r : DependencyReport) : Bool := r.mainReason.isNone
def DependencyReport.dependencyOk (r : DependencyReport) : Bool := r.violations.isEmpty

/-! ### Engine and main -/

def engineName : Name := `Aegis.Impl.engine
def mainName : Name := `main
def mainWithName : Name := `Aegis.Runtime.mainWith

/-- The engine is a safe definition of type `Aegis.Spec.Engine` with no universe parameters,
defined in an `Aegis.Impl*` module. `none` when it is. -/
def checkEngine (find : Name → Option ConstantInfo) (modOf : Name → Option Name) : Option String :=
  match find engineName with
  | none => some "Aegis.Impl.engine does not exist"
  | some (.defnInfo v) =>
    if v.safety != .safe then some "Aegis.Impl.engine is not a safe definition (it is unsafe or partial)"
    else if !v.levelParams.isEmpty then
      some s!"Aegis.Impl.engine has universe params: {", ".intercalate (v.levelParams.map nameStr)}"
    else if stripMData v.type != mkConst `Aegis.Spec.Engine then
      some "the type of Aegis.Impl.engine is not Aegis.Spec.Engine"
    else match modOf engineName with
      | some m => if moduleUnder `Aegis.Impl m then none
          else some s!"Aegis.Impl.engine is defined in module {nameStr m}, not in an Aegis.Impl module"
      | none => some "Aegis.Impl.engine is not defined by a solver module"
  | some _ => some "Aegis.Impl.engine is not a definition (it is an opaque constant, theorem, axiom, ...)"

/-- The type `List String → IO UInt32` of `main`. -/
def mainType : Expr :=
  mkForall `args .default (mkApp (mkConst ``List [Level.zero]) (mkConst ``String))
    (mkApp (mkConst ``IO) (mkConst ``UInt32))

/-- `main` is a safe definition, in module `Main`, of type `List String → IO UInt32` whose value is
`Aegis.Runtime.mainWith Aegis.Impl.engine` up to eta, and every other constant of module `Main` is
internal. `none` when all of that holds. -/
def checkMain (find : Name → Option ConstantInfo) (modOf : Name → Option Name)
    (mainConstants : Array Name) : Option String :=
  let others := mainConstants.filter fun n => n != mainName && !n.isInternal
  match find mainName with
  | none => some "main does not exist"
  | some (.defnInfo v) =>
    if v.safety != .safe then some "main is not a safe definition"
    else if !v.levelParams.isEmpty then some "main has universe params"
    else if modOf mainName != some `Main then some "main is not defined in module Main"
    else if stripMData v.type != mainType then some "the type of main is not List String → IO UInt32"
    else if (stripMData v.value).eta != mkApp (mkConst mainWithName) (mkConst engineName) then
      some "the value of main is not Aegis.Runtime.mainWith Aegis.Impl.engine"
    else if !others.isEmpty then
      some s!"module Main defines constant(s) other than main: {listNames (others.map nameStr)}"
    else none
  | some _ => some "main is not a definition"

/-! ### Reachability from the engine -/

/-- Constants whose type mentions one of these can run `IO`. -/
def ioConstants : List Name := [`IO.RealWorld, `IO, `EIO, `BaseIO]

/-- The chain of constants from the root to `n` (by the parent links of the walk), root first. -/
def pathTo (parent : Std.HashMap Name Name) (n : Name) : List Name := Id.run do
  let mut path := [n]
  let mut cur := n
  for _ in [0:100000] do
    match parent[cur]? with
    | some p => path := p :: path; cur := p
    | none => break
  return path

/-- A short rendering of a path: at most six names, the middle elided. -/
def pathStr (path : List Name) : String :=
  let names := path.map nameStr
  if names.length <= 6 then " -> ".intercalate names
  else " -> ".intercalate (names.take 3 ++ ["..."] ++ names.drop (names.length - 2))

/-- The names of the constants any module registers an `extern` for: the core constants that call
into C. -/
def externNames (env : Environment) : IO (Std.HashSet Name) := do
  checkHeader env
  let hdr := env.header
  let externExt := Lean.externAttr.ext.name
  let mut out : Std.HashSet Name := {}
  for idx in [0:hdr.moduleNames.size] do
    for (extName, entries) in hdr.moduleData[idx]!.entries do
      if extName == externExt then
        for e in entries do
          out := out.insert (entryDecl false e)
  return out

/-- Walk the constants reachable from `root` through types and values, in depth-first order; return
the visited constants (in visit order) and the parent link of each. Constants the lookup does not
know are returned separately. -/
partial def reach (find : Name → Option ConstantInfo) (root : Name) :
    Array Name × Std.HashMap Name Name × Array Name := Id.run do
  let mut stack : Array Name := #[root]
  let mut visited : Std.HashSet Name := ({} : Std.HashSet Name).insert root
  let mut parent : Std.HashMap Name Name := {}
  let mut order : Array Name := #[]
  let mut unknown : Array Name := #[]
  while !stack.isEmpty do
    let n := stack.back!
    stack := stack.pop
    match find n with
    | none => unknown := unknown.push n
    | some c =>
      order := order.push n
      for u in directUses c do
        unless visited.contains u do
          visited := visited.insert u
          parent := parent.insert u n
          stack := stack.push u
  return (order, parent, unknown)

/-- The nearest constant on `path`, from the end, that is defined by a solver module. -/
def nearestSolver (modOf : Name → Option Name) (path : List Name) : Option (Name × Name) :=
  path.reverse.findSome? fun n => (modOf n).map (n, ·)

/-- The dependency audit proper: hooks in the solver-like modules, and the walk from the engine. -/
def auditDependencies (env : Environment) (hasEngine : Bool) :
    IO (Array Violation × Nat × Array Name) := do
  let find : Name → Option ConstantInfo := fun n => env.toKernelEnv.constants.find? n
  -- which solver-like module defines a constant
  let entries ← constantsOfModules env solverLike
  let mut modMap : Std.HashMap Name Name := {}
  for (m, c) in entries do
    unless modMap.contains c.name do modMap := modMap.insert c.name m
  let modOf : Name → Option Name := fun n => modMap[n]?
  let mut violations : Array Violation := #[]
  -- 1. compiler hooks registered by any solver-like module
  for h in ← hookEntries env solverLike do
    if h.kind == "implemented_by" && isGeneratedCtorIdx find h.decl h.impl then continue
    violations := violations.push
      { constant := nameStr h.decl, module := nameStr h.module
        reason := s!"compiler hook: {h.kind} registered by a solver module" }
  -- 2. the walk from the engine
  let mut reached := 0
  let mut reachedSolver : Array Name := #[]
  if !hasEngine then
    violations := violations.push
      { constant := nameStr engineName, module := ""
        reason := "Aegis.Impl.engine does not exist, so its dependencies cannot be established" }
  else
    let externs ← externNames env
    let (order, parent, unknown) := reach find engineName
    reached := order.size
    for n in unknown do
      violations := violations.push
        { constant := nameStr n, module := ""
          reason := "unknown constant reached from the engine (its properties cannot be established)" }
    for n in order do
      let some c := find n | continue
      if let some m := modOf n then
        reachedSolver := reachedSolver.push n
        let reasons : Array String :=
          (if c.isUnsafe then #["unsafe"] else #[]) ++
          (if c.isPartial then #["partial"] else #[]) ++
          (match c with | .opaqueInfo _ => #["opaque"] | _ => #[])
        unless reasons.isEmpty do
          violations := violations.push
            { constant := nameStr n, module := nameStr m
              reason := s!"reachable from the engine and {", ".intercalate reasons.toList}" }
      -- IO: the real-world token, or a core extern whose type mentions IO
      let ioReason : Option String :=
        if n == `IO.RealWorld then some "IO.RealWorld"
        else if externs.contains n && c.type.getUsedConstants.any ioConstants.contains then
          some s!"extern constant {nameStr n} with an IO type"
        else none
      if let some why := ioReason then
        let path := pathTo parent n
        let (holder, holderMod) := match nearestSolver modOf path with
          | some (h, m) => (nameStr h, nameStr m)
          | none => (nameStr engineName, "")
        violations := violations.push
          { constant := holder, module := holderMod
            reason := s!"io reachable: {why} is reachable from Aegis.Impl.engine ({pathStr path})" }
  return (violations, reached, reachedSolver.qsort Name.lt)

/-- The constants of module `Main`. -/
def mainModuleConstants (env : Environment) : IO (Array Name) := do
  let entries ← constantsOfModules env (· == `Main)
  return entries.map (·.2.name)

/-- Run this stage on the loaded environment. -/
def runHooksAudit (env : Environment) : IO DependencyReport := do
  let find : Name → Option ConstantInfo := fun n => env.toKernelEnv.constants.find? n
  let entries ← constantsOfModules env solverLike
  let mut modMap : Std.HashMap Name Name := {}
  for (m, c) in entries do
    unless modMap.contains c.name do modMap := modMap.insert c.name m
  let modOf : Name → Option Name := fun n => modMap[n]?
  let engineReason := checkEngine find modOf
  let mainReason := checkMain find modOf (← mainModuleConstants env)
  let (violations, reached, reachedSolver) ← auditDependencies env (find engineName).isSome
  return { engineReason, mainReason, violations, reached, reachedSolver }

end AegisAudit
