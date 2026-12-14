import Aegis.Spec

/-! Engine A (journal-oriented): the in-memory mirror of the disk and its derived views.

Durable layout:
* file 0 (base), written only by `replace`: the horizon, the image at the horizon, the
  images of pinned snapshots below the horizon, and the receipts of the first `h`
  transactions. An empty file 0 is the initial base.
* file 1 (journal): `txn` and `pin` entries in operation order, above the base.
* files 2 and 3 are never written. -/

namespace Aegis.Impl.Journal

open Aegis.Spec

structure Base where
  h : Nat
  img : KV
  pinImgs : List (Nat × KV)
  rcpts : List Receipt

def Base.init : Base := ⟨0, [], [], []⟩

/-- The entries of file 0 for a base. -/
def encodeBase (b : Base) : List Entry :=
  .horizon b.h :: .image b.h b.img :: (b.pinImgs.map fun p => .image p.1 p.2) ++
    b.rcpts.map .receipt

def isImage : Entry → Bool
  | .image .. => true
  | _ => false

def isReceipt : Entry → Bool
  | .receipt _ => true
  | _ => false

def imageOf : Entry → Option (Nat × KV)
  | .image s kvs => some (s, kvs)
  | _ => none

def receiptOf : Entry → Option Receipt
  | .receipt r => some r
  | _ => none

/-- Read file 0 back: `[]` is the initial base; otherwise a horizon entry, the image at that
horizon, a block of images, then a block of receipts. Anything else is rejected. -/
def decodeBase : List Entry → Option Base
  | [] => some Base.init
  | .horizon h :: .image s img :: rest =>
    if s = h then
      let imgs := rest.takeWhile isImage
      let rcs := rest.drop imgs.length
      if rcs.all isReceipt then
        some ⟨h, img, imgs.filterMap imageOf, rcs.filterMap receiptOf⟩
      else none
    else none
  | _ => none

structure Mem where
  base : Base
  journal : List Entry

/-- The journal entries that stay above horizon `h`: transactions with `seq > h` and pins
with `s ≥ h`. Recovery uses it with the base horizon, compaction with the new horizon. -/
def keepEntry (h : Nat) : Entry → Bool
  | .txn s _ => decide (h < s)
  | .pin s => decide (h ≤ s)
  | _ => false

/-- The transaction of a journal entry, if it is one. -/
def txnOf : Entry → Option Txn
  | .txn _ t => some t
  | _ => none

/-- The pin of a journal entry, if it is one. -/
def pinOf : Entry → Option Nat
  | .pin s => some s
  | _ => none

/-- The transactions of the journal, in order. -/
def jtxns (m : Mem) : List Txn := m.journal.filterMap txnOf

/-- The pins of the journal, in order. -/
def jpins (m : Mem) : List Nat := m.journal.filterMap pinOf

/-- Length of the committed log. -/
def len (m : Mem) : Nat := m.base.h + (jtxns m).length

/-- Receipts of the whole log: the base's, then those of the journal transactions. -/
def allReceipts (m : Mem) : List Receipt :=
  m.base.rcpts ++ receiptsFrom (m.base.h + 1) (jtxns m)

def pinned (m : Mem) (s : Nat) : Bool :=
  (m.base.pinImgs.map (·.1)).contains s || (jpins m).contains s

/-- The current state. -/
def current (m : Mem) : KV := (jtxns m).foldl applyTxn m.base.img

/-- The state at `s`, for an available `s`: a pinned image below the horizon, else a replay
of the journal prefix from the base image. -/
def stateAt (m : Mem) (s : Nat) : KV :=
  if s < m.base.h then
    ((m.base.pinImgs.find? (fun p => p.1 == s)).map (·.2)).getD []
  else
    ((jtxns m).take (s - m.base.h)).foldl applyTxn m.base.img

end Aegis.Impl.Journal
