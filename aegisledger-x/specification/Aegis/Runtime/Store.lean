import Aegis.Spec
import Aegis.Runtime.Codec

/-! Trusted on-disk store: the model disk lives in `file0.slots` .. `file3.slots`,
one `encodeSlot` line per slot. A changed file is written as `<file>.tmp` and then
renamed over the real file. -/

/-!
Only interruptions simulated through `Spec.Disk.crash` are modelled. A real process
kill between two file renames, or an OS crash without fsync, is outside the published
fault model: each file is replaced atomically, but a multi-file update is not.
-/

namespace Aegis.Runtime

open Aegis.Spec

def slotFileName (i : Nat) : String := s!"file{i}.slots"

/-- Split file text into lines. A final newline ends the last line; it does not start a new one. -/
def fileLines (content : String) : List String :=
  if content.isEmpty then []
  else
    let body := if content.endsWith "\n" then (content.dropEnd 1).toString else content
    body.splitOn "\n"

/-- A missing file is empty. A line that does not decode is a bad slot. -/
def loadFile (dir : System.FilePath) (i : Nat) : IO (List Slot) := do
  let path := dir / slotFileName i
  if ← path.pathExists then
    let content ← IO.FS.readFile path
    pure ((fileLines content).map decodeSlot)
  else
    pure []

def loadDisk (dir : System.FilePath) : IO Disk := do
  let files ← (List.range 4).mapM (loadFile dir)
  pure fun f => files.getD f.val []

def renderFile (ss : List Slot) : String :=
  String.join (ss.map fun s => encodeSlot s ++ "\n")

def saveFile (dir : System.FilePath) (i : Nat) (ss : List Slot) : IO Unit := do
  IO.FS.createDirAll dir
  let tmp := dir / (slotFileName i ++ ".tmp")
  IO.FS.writeFile tmp (renderFile ss)
  IO.FS.rename tmp (dir / slotFileName i)

/-- Write every file whose slots differ between `old` and `new`. -/
def persist (dir : System.FilePath) (old new : Disk) : IO Unit := do
  for f in ([0, 1, 2, 3] : List FileId) do
    if old f != new f then
      saveFile dir f.val (new f)

end Aegis.Runtime
