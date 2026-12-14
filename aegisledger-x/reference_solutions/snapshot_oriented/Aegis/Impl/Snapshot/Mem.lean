import Aegis.Spec

/-! Engine B (snapshot-oriented): durable layout, memory and the views the answers come from.

Durable layout:
* file 0, the manifest, only ever replaced: `[horizon h]`; an empty file means horizon 0.
* file 1, images: `image s kv`, the state at `s`. Appended by `snapshot` and `checkpoint` (an image
  of the current state) and by `compact c` (an image at `c` when none is stored); rewritten by
  compaction and recovery, which keep the images at or above the horizon and the pinned ones.
* file 2, deltas: `txn s t` for every `s` above the horizon, appended by `commit`.
* file 3, the ledger: `receipt r` and `pin s` entries in append order. A commit appends its receipt
  after its delta, a snapshot its pin after its image: the second append is the commit point of a
  snapshot, the first (the delta) the commit point of a commit.

The memory mirrors the readable entries of files 1 to 3 and the horizon of file 0, in file order,
and caches the current state `cur`. The base of every state at or above the horizon is the image at
the horizon (the empty state when there is none, which happens only at horizon 0); the states of
pinned snapshots below the horizon are their images. -/

namespace Aegis.Impl.Snapshot

open Aegis.Spec

structure Mem where
  /-- The current state, the state at `len`. -/
  cur : KV
  /-- The images of file 1, in file order. -/
  imgs : List (Nat × KV)
  /-- The deltas of file 2 (sequence number, transaction), in file order. -/
  deltas : List (Nat × Txn)
  /-- The receipts of file 3, in file order (sequence order). -/
  rcpts : List Receipt
  /-- The pins of file 3, in file order. -/
  pins : List Nat
  /-- The horizon of file 0. -/
  hor : Nat

namespace Mem

/-- The number of committed transactions: one receipt each. -/
def len (m : Mem) : Nat := m.rcpts.length

end Mem

def imageEntry (p : Nat × KV) : Entry := .image p.1 p.2

def deltaEntry (p : Nat × Txn) : Entry := .txn p.1 p.2

/-- The first image stored at exactly `s`. -/
def imageAt? (imgs : List (Nat × KV)) (s : Nat) : Option KV :=
  (imgs.find? fun p => p.1 == s).map (·.2)

/-- Whether an image at exactly `s` is stored. -/
def hasImage (imgs : List (Nat × KV)) (s : Nat) : Bool :=
  imgs.any fun p => p.1 == s

/-- Apply, in order, the transactions of the deltas whose sequence number is at most `s`. -/
def replay (base : KV) (ds : List (Nat × Txn)) (s : Nat) : KV :=
  ((ds.filter fun d => decide (d.1 ≤ s)).map (·.2)).foldl applyTxn base

namespace Mem

/-- The state at the horizon: its image, or the empty state when there is none. -/
def base (m : Mem) : KV := (imageAt? m.imgs m.hor).getD []

/-- The state at `s`: at or above the horizon, the base plus the deltas up to `s`; below it, the
image at `s` (stored for every pinned `s`). -/
def stateAt (m : Mem) (s : Nat) : KV :=
  if m.hor ≤ s then replay m.base m.deltas s else (imageAt? m.imgs s).getD []

/-- `readAt s` can be answered: `s` is pinned, or between the horizon and the length. -/
def available (m : Mem) (s : Nat) : Bool :=
  m.pins.contains s || (decide (m.hor ≤ s) && decide (s ≤ m.len))

end Mem

end Aegis.Impl.Snapshot
