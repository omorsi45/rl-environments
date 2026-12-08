import Aegis.Spec
import Aegis.Impl.Journal.Base

/-! Engine A: recovery and the seven operations. Memory mirrors the disk exactly: every
write below updates `Mem` the same way. -/

namespace Aegis.Impl.Journal

open Aegis.Spec

/-- Readable entries of a file, or `none` if any slot is bad. -/
def slotEntries : List Slot → Option (List Entry)
  | [] => some []
  | .ok e :: rest => (slotEntries rest).map (e :: ·)
  | .bad :: _ => none

/-- Drop one trailing bad slot (a torn append). -/
def stripBad (d : List Slot) : List Slot :=
  if d.getLast? = some .bad then d.dropLast else d

/-- Boot. File 0 must be fully readable and decode to a base. File 1 loses a trailing bad slot
and every entry the base already covers, and is always rewritten (one recovery write). -/
def recover (d : Disk) : Option (Mem × List Write) :=
  match slotEntries (d 0) with
  | none => none
  | some es0 =>
    match decodeBase es0 with
    | none => none
    | some b =>
      match slotEntries (stripBad (d 1)) with
      | none => none
      | some es1 =>
        let kept := es1.filter (keepEntry b.h)
        some (⟨b, kept⟩, [.replace 1 kept])

/-- The base after compacting to `c` (`m.base.h ≤ c ≤ len m`): the image at `c`, the pinned
images below `c` (old ones, then the journal pins below `c`) and the first `c` receipts. -/
def compactBase (m : Mem) (c : Nat) : Base :=
  ⟨c, stateAt m c,
   m.base.pinImgs ++ ((jpins m).filter (· < c)).map (fun s => (s, stateAt m s)),
   (allReceipts m).take c⟩

def step (_d : Disk) (m : Mem) : Op → Resp × List Write × Mem
  | .commit t =>
    if !t.valid then (.rejected, [], m)
    else match findReceipt (receiptsFrom (m.base.h + 1) (jtxns m)) t.id with
      | some r => (.duplicate r, [], m)
      | none =>
        let e : Entry := .txn (len m + 1) t
        (.committed ⟨len m + 1, t.id, digest t⟩, [.append 1 e],
          { m with journal := m.journal ++ [e] })
  | .read k => (.value (lookup (current m) k), [], m)
  | .readAt s k =>
    if pinned m s || (decide (m.base.h ≤ s) && decide (s ≤ len m)) then
      (.value (lookup (stateAt m s) k), [], m)
    else (.unavailable, [], m)
  | .snapshot =>
    if pinned m (len m) then (.snapshotted (len m), [], m)
    else
      (.snapshotted (len m), [.append 1 (.pin (len m))],
        { m with journal := m.journal ++ [.pin (len m)] })
  | .checkpoint => (.ok, [], m)
  | .compact c =>
    if decide (m.base.h ≤ c) && decide (c ≤ len m) then
      let b := compactBase m c
      let j := m.journal.filter (keepEntry c)
      (.ok, [.replace 0 (encodeBase b), .replace 1 j], ⟨b, j⟩)
    else (.rejected, [], m)
  | .audit => (.receipts (allReceipts m), [], m)

end Aegis.Impl.Journal
