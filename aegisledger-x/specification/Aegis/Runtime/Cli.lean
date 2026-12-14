import Aegis.Spec
import Aegis.Runtime.Codec
import Aegis.Runtime.Protocol
import Aegis.Runtime.Store

/-! Trusted command line. Every event goes through `Spec.World.event`, so the
executed semantics are the specification's. Simulated crashes are produced only by
the specification's `Disk.crash` (inside the crash event). -/

namespace Aegis.Runtime

open Aegis.Spec

structure Opts where
  data : Option String := none
  crashOp : Option Nat := none
  crashK : Option Nat := none
  torn : Bool := false
  trace : Bool := false

/-- Parse flags. `allowed` lists the flags the command accepts; a repeated or unknown
flag, a missing value, or a non-canonical number is a failure. -/
def parseOpts (allowed : List String) (o : Opts) : List String → Option Opts
  | [] => some o
  | "--torn" :: rest =>
    if allowed.contains "--torn" && !o.torn then parseOpts allowed { o with torn := true } rest
    else none
  | "--trace-writes" :: rest =>
    if allowed.contains "--trace-writes" && !o.trace then
      parseOpts allowed { o with trace := true } rest
    else none
  | "--data" :: v :: rest =>
    if allowed.contains "--data" && o.data.isNone && !v.startsWith "--" then
      parseOpts allowed { o with data := some v } rest
    else none
  | "--crash-op" :: v :: rest =>
    if allowed.contains "--crash-op" && o.crashOp.isNone then
      match parseNat v with
      | some n => parseOpts allowed { o with crashOp := some n } rest
      | none => none
    else none
  | "--crash-k" :: v :: rest =>
    if allowed.contains "--crash-k" && o.crashK.isNone then
      match parseNat v with
      | some n => parseOpts allowed { o with crashK := some n } rest
      | none => none
    else none
  | _ => none

def usage : String :=
  "usage: aegis run --data DIR [--crash-op I --crash-k K] [--torn] [--trace-writes]\n" ++
  "       aegis recover --data DIR [--crash-k K] [--torn] [--trace-writes]\n" ++
  "       aegis inspect --data DIR"

def usageError : IO UInt32 := do
  IO.eprintln usage
  pure 2

/-- Total number of writes the event for `o` would issue, recovery writes included.
`none` when the world cannot boot. -/
def writeCount {E : Engine} (w : World E) (o : Op) : Option Nat :=
  match w.boot with
  | none => none
  | some (m, rws) => some (rws ++ (E.step (w.disk.applyAll rws) m o).2.1).length

def stripNewline (s : String) : String :=
  if s.endsWith "\n" then (s.dropEnd 1).toString else s

def runCmd (E : Engine) (o : Opts) (dir : System.FilePath) : IO UInt32 := do
  let disk ← loadDisk dir
  let mut w : World E := ⟨disk, none⟩
  let stdin ← IO.getStdin
  let mut idx : Nat := 0
  let mut code : UInt32 := 0
  repeat
    let raw ← stdin.getLine
    if raw.isEmpty then break
    let line := stripNewline raw
    if line.all Char.isWhitespace then continue
    match parseOp line with
    | none => IO.println "{\"error\":\"parse\"}"
    | some op =>
      let crashHere := o.crashOp == some idx
      let ev : Event := if crashHere then .crash op (o.crashK.getD 0) o.torn else .op op
      if o.trace then
        if let some n := writeCount w op then IO.eprintln s!"writes {n}"
      let booted := w.boot.isSome
      let (r, w') := w.event ev
      persist dir w.disk w'.disk
      w := w'
      if crashHere then
        if booted then
          code := 3
        else
          IO.println "{\"down\":true}"
          code := 4
        break
      match r with
      | none =>
        IO.println "{\"down\":true}"
        code := 4
        break
      | some resp => IO.println (renderResp resp)
      idx := idx + 1
  pure code

def recoverCmd (E : Engine) (o : Opts) (dir : System.FilePath) : IO UInt32 := do
  let disk ← loadDisk dir
  let w : World E := ⟨disk, none⟩
  let op : Op := .read 0
  match writeCount w op with
  | none =>
    IO.println "{\"down\":true}"
    pure 4
  | some n =>
    if o.trace then IO.eprintln s!"writes {n}"
    let (_, w') := w.event (.crash op (o.crashK.getD n) o.torn)
    persist dir w.disk w'.disk
    pure (if o.crashK.isSome then 3 else 0)

def inspectCmd (dir : System.FilePath) : IO UInt32 := do
  let disk ← loadDisk dir
  let render (f : FileId) : String :=
    "[" ++ ",".intercalate ((disk f).map fun s => "\"" ++ encodeSlot s ++ "\"") ++ "]"
  let files := ([0, 1, 2, 3] : List FileId).map render
  IO.println ("{\"files\":[" ++ ",".intercalate files ++ "]}")
  pure 0

def mainWith (E : Engine) (args : List String) : IO UInt32 :=
  match args with
  | "run" :: rest =>
    match parseOpts ["--data", "--crash-op", "--crash-k", "--torn", "--trace-writes"] {} rest with
    | some o =>
      match o.data with
      | some d =>
        if o.crashOp.isSome != o.crashK.isSome || (o.torn && o.crashK.isNone) then usageError
        else runCmd E o d
      | none => usageError
    | none => usageError
  | "recover" :: rest =>
    match parseOpts ["--data", "--crash-k", "--torn", "--trace-writes"] {} rest with
    | some o =>
      match o.data with
      | some d => if o.torn && o.crashK.isNone then usageError else recoverCmd E o d
      | none => usageError
    | none => usageError
  | "inspect" :: rest =>
    match parseOpts ["--data"] {} rest with
    | some o =>
      match o.data with
      | some d => inspectCmd d
      | none => usageError
    | none => usageError
  | _ => usageError

end Aegis.Runtime
