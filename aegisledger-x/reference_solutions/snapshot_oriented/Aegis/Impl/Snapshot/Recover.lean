import Aegis.Impl.Snapshot.Ops

/-! Engine B: recovery. It reads the disk, cleans what an interrupted operation left, and rebuilds
the memory.

* The manifest must be `[]` (horizon 0) or `[horizon h]`, else the boot fails.
* In files 1 to 3 one trailing bad slot (a torn append) is dropped; any other bad slot fails the
  boot (the fault model never makes one).
* The images kept are those at or above `h` or pinned (pins from the ledger), the deltas those
  above `h`: an interrupted compaction whose manifest landed is finished here.
* A delta above the receipt count (a commit cut after its delta) gets its receipt regenerated.
* The current state is recomputed from the base at the horizon and the deltas.

The recovery writes are always the three replaces of files 1, 2 and 3; replaying them on a
partially recovered disk gives the same result. -/

namespace Aegis.Impl.Snapshot

open Aegis.Spec

/-- The readable entries of a file whose only bad slot, if any, is the last one. -/
def okEntries : List Slot → Option (List Entry)
  | [] => some []
  | [.bad] => some []
  | .bad :: _ :: _ => none
  | .ok e :: rest => (okEntries rest).map (e :: ·)

/-- The horizon recorded in the manifest. -/
def manifestHorizon : List Slot → Option Nat
  | [] => some 0
  | [.ok (.horizon h)] => some h
  | _ => none

def imageOf : Entry → Option (Nat × KV)
  | .image s kv => some (s, kv)
  | _ => none

def deltaOf : Entry → Option (Nat × Txn)
  | .txn s t => some (s, t)
  | _ => none

def receiptOf : Entry → Option Receipt
  | .receipt r => some r
  | _ => none

def pinOf : Entry → Option Nat
  | .pin s => some s
  | _ => none

/-- The receipt of a delta. -/
def deltaReceipt (d : Nat × Txn) : Receipt := ⟨d.1, d.2.id, digest d.2⟩

/-- The receipts of the deltas above the first `n` sequence numbers (missing receipts). -/
def missingReceipts (n : Nat) (ds : List (Nat × Txn)) : List Receipt :=
  (ds.filter fun d => decide (n < d.1)).map deltaReceipt

/-- The memory rebuilt from the cleaned contents, before `cur` is computed. -/
def rebuild (h : Nat) (e1 e2 e3 : List Entry) : Mem :=
  let pins := e3.filterMap pinOf
  let rs := e3.filterMap receiptOf
  let ds := (e2.filterMap deltaOf).filter (keepDelta h)
  { cur := [], imgs := (e1.filterMap imageOf).filter (keepImage h pins), deltas := ds,
    rcpts := rs ++ missingReceipts rs.length ds, pins := pins, hor := h }

/-- The recovery writes: the kept images, the kept deltas, and the ledger with the regenerated
receipts appended. -/
def recoveryWrites (h : Nat) (e1 e2 e3 : List Entry) : List Write :=
  let m := rebuild h e1 e2 e3
  let rs := e3.filterMap receiptOf
  [.replace 1 (m.imgs.map imageEntry), .replace 2 (m.deltas.map deltaEntry),
   .replace 3 (e3 ++ (missingReceipts rs.length m.deltas).map .receipt)]

def recover (d : Disk) : Option (Mem × List Write) :=
  match manifestHorizon (d 0), okEntries (d 1), okEntries (d 2), okEntries (d 3) with
  | some h, some e1, some e2, some e3 =>
    let m := rebuild h e1 e2 e3
    some ({ m with cur := m.stateAt m.len }, recoveryWrites h e1 e2 e3)
  | _, _, _, _ => none

end Aegis.Impl.Snapshot
