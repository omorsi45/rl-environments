import Aegis.Impl.Snapshot.Mem

/-! Engine B: the operations. Each returns the answer, the writes, and the next memory; the writes
change the disk exactly as the memory changes (see `Mem`). The disk is never read here: the
memory mirrors it. -/

namespace Aegis.Impl.Snapshot

open Aegis.Spec

/-- Compaction to `c` keeps the images at or above `c` and the pinned ones. -/
def keepImage (c : Nat) (pins : List Nat) (p : Nat × KV) : Bool :=
  decide (c ≤ p.1) || pins.contains p.1

/-- Compaction to `c` keeps the deltas above `c`. -/
def keepDelta (c : Nat) (d : Nat × Txn) : Bool :=
  decide (c < d.1)

namespace Mem

/-- A new valid transaction appends its delta (the commit point), then its receipt. -/
def commit (m : Mem) (t : Txn) : Resp × List Write × Mem :=
  if !t.valid then (.rejected, [], m)
  else match findReceipt m.rcpts t.id with
    | some r => (.duplicate r, [], m)
    | none =>
      let r : Receipt := ⟨m.len + 1, t.id, digest t⟩
      (.committed r, [.append 2 (.txn (m.len + 1) t), .append 3 (.receipt r)],
       { m with cur := applyTxn m.cur t, deltas := m.deltas ++ [(m.len + 1, t)],
                rcpts := m.rcpts ++ [r] })

def readAt (m : Mem) (s : Nat) (k : Key) : Resp :=
  if m.available s then .value (lookup (m.stateAt s) k) else .unavailable

/-- A new pin appends the image of the current state, then the pin (the commit point). -/
def snapshot (m : Mem) : Resp × List Write × Mem :=
  if m.pins.contains m.len then (.snapshotted m.len, [], m)
  else (.snapshotted m.len, [.append 1 (.image m.len m.cur), .append 3 (.pin m.len)],
        { m with imgs := m.imgs ++ [(m.len, m.cur)], pins := m.pins ++ [m.len] })

/-- Stores an image of the current state unless one is stored at the length. -/
def checkpoint (m : Mem) : Resp × List Write × Mem :=
  if hasImage m.imgs m.len then (.ok, [], m)
  else (.ok, [.append 1 (.image m.len m.cur)], { m with imgs := m.imgs ++ [(m.len, m.cur)] })

/-- The images with an image at `c` added unless one is stored. -/
def withImage (m : Mem) (c : Nat) : List (Nat × KV) :=
  if hasImage m.imgs c then m.imgs else m.imgs ++ [(c, m.stateAt c)]

/-- The images kept by compaction to `c`. -/
def compactImgs (m : Mem) (c : Nat) : List (Nat × KV) :=
  (m.withImage c).filter (keepImage c m.pins)

/-- The deltas kept by compaction to `c`. -/
def compactDeltas (m : Mem) (c : Nat) : List (Nat × Txn) :=
  m.deltas.filter (keepDelta c)

/-- Compaction to `c`: the image at `c` first (unless stored), then the manifest (the commit
point), then the images and the deltas the new horizon keeps. -/
def compactWrites (m : Mem) (c : Nat) : List Write :=
  (if hasImage m.imgs c then [] else [.append 1 (.image c (m.stateAt c))]) ++
  [.replace 0 [.horizon c], .replace 1 ((m.compactImgs c).map imageEntry),
   .replace 2 ((m.compactDeltas c).map deltaEntry)]

def compact (m : Mem) (c : Nat) : Resp × List Write × Mem :=
  if decide (m.hor ≤ c) && decide (c ≤ m.len) then
    (.ok, m.compactWrites c,
     { m with imgs := m.compactImgs c, deltas := m.compactDeltas c, hor := c })
  else (.rejected, [], m)

def step (m : Mem) : Op → Resp × List Write × Mem
  | .commit t => m.commit t
  | .read k => (.value (lookup m.cur k), [], m)
  | .readAt s k => (m.readAt s k, [], m)
  | .snapshot => m.snapshot
  | .checkpoint => m.checkpoint
  | .compact c => m.compact c
  | .audit => (.receipts m.rcpts, [], m)

end Mem

end Aegis.Impl.Snapshot
