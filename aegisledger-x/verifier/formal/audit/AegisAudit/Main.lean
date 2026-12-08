import Lean
import AegisAudit.Serialize
import AegisAudit.Env

/-!
`aegis-audit`, the grader's audit executable.

Commands:
* `fingerprint --project DIR --spec-hash HEX --toolchain STR --out PATH`
* `show --import MODULE NAME...` (unit-test helper: serialize named constants of a toolchain module)
-/

open Lean AegisAudit

def usage : String :=
  "usage: aegis-audit fingerprint --project DIR --spec-hash HEX --toolchain STR --out PATH\n" ++
  "       aegis-audit show --import MODULE NAME..."

/-- `--key value` options of a command line. -/
def parseOptions (args : List String) : Except String (List (String × String)) :=
  go args []
where
  go : List String → List (String × String) → Except String (List (String × String))
  | [], acc => .ok acc.reverse
  | k :: v :: rest, acc =>
    if k.startsWith "--" then go rest ((k, v) :: acc) else .error s!"unexpected argument {k}"
  | [k], _ => .error s!"missing value for {k}"

def option (opts : List (String × String)) (key : String) : Except String String :=
  match opts.find? (·.1 == key) with
  | some (_, v) => .ok v
  | none => .error s!"missing option {key}"

/-- Whether a module is trusted: `Aegis.Spec*` or `Aegis.Runtime*`. -/
def isTrustedModule (m : Name) : Bool :=
  moduleUnder `Aegis.Spec m || moduleUnder `Aegis.Runtime m

def runFingerprint (args : List String) : IO UInt32 := do
  let fail (msg : String) : IO UInt32 := do
    IO.eprintln s!"aegis-audit: {msg}\n{usage}"
    return 2
  let opts ← match parseOptions args with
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
  setSearchPath (some (System.FilePath.mk project))
  let env ← importEnv [`Aegis.Spec, `Aegis.Runtime]
  let entries := constantsOfModules env isTrustedModule
  let mut rows : Array (String × String) := #[]
  for (_, c) in entries do
    rows := rows.push (c.name.toString, serializeConstant c)
  let sorted := rows.qsort fun a b => a.1 < b.1 || (a.1 == b.1 && a.2 < b.2)
  let constants := sorted.map fun (n, s) => Json.mkObj [("name", Json.str n), ("serialized", Json.str s)]
  let json := Json.mkObj [
    ("spec_hash", Json.str specHash),
    ("toolchain", Json.str toolchain),
    ("constants", Json.arr constants)]
  IO.FS.writeFile out (json.compress ++ "\n")
  return 0

def runShow (args : List String) : IO UInt32 := do
  match args with
  | "--import" :: m :: names =>
    setSearchPath none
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
  | _ =>
    IO.eprintln usage
    return 2

def main (args : List String) : IO UInt32 := do
  try
    match args with
    | "fingerprint" :: rest => runFingerprint rest
    | "show" :: rest => runShow rest
    | _ =>
      IO.eprintln usage
      return 2
  catch e =>
    IO.eprintln s!"aegis-audit: {e}"
    return 1
