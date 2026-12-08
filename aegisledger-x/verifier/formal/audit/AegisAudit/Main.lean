import Lean
import AegisAudit.Serialize
import AegisAudit.Env
import AegisAudit.SelfTest
import AegisAudit.Audit
import AegisAudit.Hooks
import AegisAudit.Policy

/-!
`aegis-audit`, the grader's audit executable.

Commands:
* `fingerprint --project DIR --spec-hash HEX --toolchain STR --out PATH [--sysroot DIR]`
* `show [--sysroot DIR] --import MODULE NAME...` (unit-test helper: serialize named constants of a
  toolchain module)
* `modules --project DIR [--roots A,B] [--sysroot DIR]` (unit-test helper: which imported `Aegis.*`
  module defines which constants, by the environment header; the roots default to `Aegis.Spec,Aegis.Runtime`)
* `extensions --project DIR [--roots A,B] [--sysroot DIR]` (unit-test helper: the number of entries
  every non-toolchain module contributes to each environment extension)
* `selftest` (serializer self-test: pairs of constants differing in one field)
* `audit --project DIR --fingerprint PATH --obligations PATH --out PATH [--sysroot DIR]` (loads the
  built `Aegis` and `Main`, checks the module whitelist, the trusted equality and the kernel replay
  of the solver constants, the obligations and the axioms they depend on, the defect witness;
  writes `audit.json`)
* `policy --trusted-project DIR --file F [--file F ...] --out PATH [--sysroot DIR]` (the Lean-parser
  policy check of solver source files against the trusted reference build at DIR, which must be
  built; writes `{ok, violations: [{file, line, kind, text}], scoped_namespaces}`; see
  `AegisAudit.Policy`)

The sysroot is required: `--sysroot DIR` or else the `LEAN_SYSROOT` environment variable. There is
no `lean --print-prefix` fallback.
-/

open Lean AegisAudit

def usage : String :=
  "usage: aegis-audit fingerprint --project DIR --spec-hash HEX --toolchain STR --out PATH [--sysroot DIR]\n" ++
  "       aegis-audit show [--sysroot DIR] --import MODULE NAME...\n" ++
  "       aegis-audit modules --project DIR [--roots A,B] [--sysroot DIR]\n" ++
  "       aegis-audit extensions --project DIR [--roots A,B] [--sysroot DIR]\n" ++
  "       aegis-audit selftest\n" ++
  "       aegis-audit audit --project DIR --fingerprint PATH --obligations PATH --out PATH [--sysroot DIR]\n" ++
  "       aegis-audit policy --trusted-project DIR --file F [--file F ...] --out PATH [--sysroot DIR]\n" ++
  "the sysroot is required: --sysroot DIR or the LEAN_SYSROOT environment variable"

/-- `--key value` options of a command line. Only the keys in `allowed` are accepted, and each at
most once. -/
def parseOptions (allowed : List String) (args : List String) :
    Except String (List (String × String)) :=
  go args []
where
  go : List String → List (String × String) → Except String (List (String × String))
  | [], acc => .ok acc.reverse
  | k :: v :: rest, acc =>
    if !k.startsWith "--" then .error s!"unexpected argument {k}"
    else if !allowed.contains k then .error s!"unknown option {k}"
    else if acc.any (·.1 == k) then .error s!"duplicate option {k}"
    else go rest ((k, v) :: acc)
  | [k], _ =>
    if k.startsWith "--" then .error s!"missing value for {k}" else .error s!"unexpected argument {k}"

def option (opts : List (String × String)) (key : String) : Except String String :=
  match opts.find? (·.1 == key) with
  | some (_, v) => .ok v
  | none => .error s!"missing option {key}"

def runFingerprint (args : List String) : IO UInt32 := do
  let fail (msg : String) : IO UInt32 := do
    IO.eprintln s!"aegis-audit: {msg}\n{usage}"
    return 2
  let opts ← match parseOptions ["--project", "--spec-hash", "--toolchain", "--out", "--sysroot"] args with
    | .ok o => pure o
    | .error e => return (← fail e)
  let get (k : String) : IO String := do
    match option opts k with
    | .ok v => pure v
    | .error e => throw (IO.userError e)
  let project ← get "--project"
  let specHash ← get "--spec-hash"
  let toolchain ← get "--toolchain"
  let out ← get "--out"
  let sysroot ← resolveSysroot (opts.find? (·.1 == "--sysroot") |>.map (·.2))
  setSearchPath sysroot (some (System.FilePath.mk project))
  let env ← importEnv [`Aegis.Spec, `Aegis.Runtime]
  -- the JSON `name` is the serializer's own `nameStr`, so two distinct names never collide
  let sorted ← trustedRows env
  let constants := sorted.map fun (n, s) => Json.mkObj [("name", Json.str n), ("serialized", Json.str s)]
  let json := Json.mkObj [
    ("spec_hash", Json.str specHash),
    ("toolchain", Json.str toolchain),
    ("lean_version", Json.str Lean.versionString),
    ("trusted_modules", Json.arr ((trustedModuleNames env).map Json.str)),
    ("trusted_imports", Json.mkObj ((← trustedImports env).toList.map fun (m, imps) =>
      (m, Json.arr (imps.map Json.str)))),
    ("trusted_hooks", Json.mkObj ((← trustedHookCounts env).toList.map fun (m, counts) =>
      (m, Json.mkObj (counts.toList.map fun (label, n) => (label, Json.num n))))),
    ("constants", Json.arr constants)]
  IO.FS.writeFile out (json.compress ++ "\n")
  return 0

/-- `show [--sysroot DIR] --import MODULE NAME...`: the options come first, then the names. -/
def runShow (args : List String) : IO UInt32 := do
  let fail (msg : String) : IO UInt32 := do
    IO.eprintln s!"aegis-audit: {msg}\n{usage}"
    return 2
  -- split the leading `--key value` pairs from the names
  let rec split : List String → List String → List String × List String
    | acc, k :: v :: rest => if k.startsWith "--" then split (acc ++ [k, v]) rest else (acc, k :: v :: rest)
    | acc, rest => (acc, rest)
  let (optArgs, names) := split [] args
  let opts ← match parseOptions ["--sysroot", "--import"] optArgs with
    | .ok o => pure o
    | .error e => return (← fail e)
  let some m := (opts.find? (·.1 == "--import")).map (·.2)
    | return (← fail "missing option --import")
  if names.any (·.startsWith "--") then
    return (← fail "options must come before the constant names")
  let sysroot ← resolveSysroot (opts.find? (·.1 == "--sysroot") |>.map (·.2))
  setSearchPath sysroot none
  let env ← importEnv [m.toName]
  let mut rows : List (String × Json) := []
  for n in names do
    match env.find? n.toName with
    | some c => rows := rows ++ [(n, Json.str (serializeConstant c))]
    | none =>
      IO.eprintln s!"aegis-audit: unknown constant {n}"
      return 1
  IO.println (Json.mkObj rows).compress
  return 0

/-- `modules --project DIR [--roots A,B] [--sysroot DIR]`: imports the root modules (default
`Aegis.Spec` and `Aegis.Runtime`, like `fingerprint`) and prints `{"aegis": {module: [names]}, "others": N}`: the constants of every imported
module under the root `Aegis`, and the number of other (toolchain) modules. A test helper: it lets a
test check the fingerprint against the module structure instead of against name prefixes. -/
def runModules (args : List String) : IO UInt32 := do
  let opts ← match parseOptions ["--project", "--roots", "--sysroot"] args with
    | .ok o => pure o
    | .error e =>
      IO.eprintln s!"aegis-audit: {e}\n{usage}"
      return 2
  let some project := (opts.find? (·.1 == "--project")).map (·.2)
    | IO.eprintln s!"aegis-audit: missing option --project\n{usage}"; return 2
  let sysroot ← resolveSysroot (opts.find? (·.1 == "--sysroot") |>.map (·.2))
  setSearchPath sysroot (some (System.FilePath.mk project))
  let roots := match (opts.find? (·.1 == "--roots")).map (·.2) with
    | some r => (r.splitOn ",").map String.toName
    | none => [`Aegis.Spec, `Aegis.Runtime]
  let env ← importEnv roots
  let hdr := env.header
  unless hdr.moduleNames.size == hdr.moduleData.size do
    throw (IO.userError "environment header is inconsistent")
  let mut aegis : List (String × Json) := []
  let mut others : Nat := 0
  for idx in [0:hdr.moduleNames.size] do
    let mod := hdr.moduleNames[idx]!
    if moduleUnder `Aegis mod then
      let names := hdr.moduleData[idx]!.constants.toList.map fun c => Json.str (nameStr c.name)
      aegis := aegis ++ [(nameStr mod, Json.arr names.toArray)]
    else
      others := others + 1
  IO.println (Json.mkObj [("aegis", Json.mkObj aegis), ("others", Json.num others)]).compress
  return 0

/-- `extensions --project DIR [--roots A,B] [--sysroot DIR]`: imports the root modules (default
`Aegis.Spec` and `Aegis.Runtime`) and prints `{module: {extension: count}}` for every imported
module that is not a toolchain module, listing the extensions with at least one entry. A test
helper for the compiler-hook checks (the hook extension names are the ones the tool itself uses). -/
def runExtensions (args : List String) : IO UInt32 := do
  let opts ← match parseOptions ["--project", "--roots", "--sysroot"] args with
    | .ok o => pure o
    | .error e =>
      IO.eprintln s!"aegis-audit: {e}\n{usage}"
      return 2
  let some project := (opts.find? (·.1 == "--project")).map (·.2)
    | IO.eprintln s!"aegis-audit: missing option --project\n{usage}"; return 2
  let sysroot ← resolveSysroot (opts.find? (·.1 == "--sysroot") |>.map (·.2))
  setSearchPath sysroot (some (System.FilePath.mk project))
  let roots := match (opts.find? (·.1 == "--roots")).map (·.2) with
    | some r => (r.splitOn ",").map String.toName
    | none => [`Aegis.Spec, `Aegis.Runtime]
  let env ← importEnv roots
  let counts ← extensionCounts env
  IO.println (Json.mkObj (counts.toList.map fun (m, cs) =>
    (m, Json.mkObj (cs.toList.map fun (e, n) => (e, Json.num n))))).compress
  return 0

/-- `audit --project DIR --fingerprint PATH --obligations PATH --out PATH [--sysroot DIR]`. -/
def runAudit (args : List String) : IO UInt32 := do
  let opts ← match parseOptions ["--project", "--fingerprint", "--obligations", "--out", "--sysroot"] args with
    | .ok o => pure o
    | .error e =>
      IO.eprintln s!"aegis-audit: {e}\n{usage}"
      return 2
  let get (k : String) : IO String := do
    match option opts k with
    | .ok v => pure v
    | .error e => throw (IO.userError e)
  let project ← get "--project"
  let fingerprint ← get "--fingerprint"
  let obligations ← get "--obligations"
  let out ← get "--out"
  let sysroot ← resolveSysroot (opts.find? (·.1 == "--sysroot") |>.map (·.2))
  AegisAudit.runAudit sysroot project fingerprint obligations out
  return 0

/-- The options of `policy`: `--file` may repeat, `--trusted-project`, `--out` and `--sysroot`
appear at most once. Returns the files in order and the other options. -/
def parsePolicyOptions : List String → List String → List (String × String) →
    Except String (List String × List (String × String))
  | [], files, opts => .ok (files.reverse, opts.reverse)
  | "--file" :: f :: rest, files, opts => parsePolicyOptions rest (f :: files) opts
  | k :: v :: rest, files, opts =>
    if !["--trusted-project", "--out", "--sysroot"].contains k then .error s!"unknown option {k}"
    else if opts.any (·.1 == k) then .error s!"duplicate option {k}"
    else parsePolicyOptions rest files ((k, v) :: opts)
  | [k], _, _ => .error s!"missing value for {k}"

/-- `policy --trusted-project DIR --file F [--file F ...] --out PATH [--sysroot DIR]`. -/
def runPolicy (args : List String) : IO UInt32 := do
  let fail (msg : String) : IO UInt32 := do
    IO.eprintln s!"aegis-audit: {msg}\n{usage}"
    return 2
  match parsePolicyOptions args [] [] with
  | .error e => fail e
  | .ok (files, opts) =>
    let some trusted := (opts.find? (·.1 == "--trusted-project")).map (·.2)
      | fail "missing option --trusted-project"
    let some out := (opts.find? (·.1 == "--out")).map (·.2)
      | fail "missing option --out"
    if files.isEmpty then
      return (← fail "no --file given")
    let sysroot ← resolveSysroot (opts.find? (·.1 == "--sysroot") |>.map (·.2))
    AegisAudit.Policy.run sysroot trusted files out
    return 0

def main (args : List String) : IO UInt32 := do
  try
    match args with
    | "fingerprint" :: rest => runFingerprint rest
    | "show" :: rest => runShow rest
    | "modules" :: rest => runModules rest
    | "extensions" :: rest => runExtensions rest
    | "audit" :: rest => runAudit rest
    | "policy" :: rest => runPolicy rest
    | ["selftest"] => SelfTest.run
    | _ =>
      IO.eprintln usage
      return 2
  catch e =>
    IO.eprintln s!"aegis-audit: {e}"
    return 1
