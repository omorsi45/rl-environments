import Aegis.Spec.Abstract

open Aegis.Spec

namespace SpecTests.Abstract

def t1 : Txn := ⟨1, [(1, 10)]⟩
def t2 : Txn := ⟨2, [(1, 11), (2, 5)]⟩
def tBig : Txn := ⟨7, [(1, 10), (2, 20)]⟩

def a1 : Abs := (Abs.init.step (.commit t1)).2
def a2 : Abs := (a1.step (.commit t2)).2
def a3 : Abs := ((a2.step .snapshot).2.step (.compact 2)).2

-- Commit: exact receipt, exact state, and the digest formula.
#guard Abs.init.step (.commit tBig) ==
  (.committed ⟨1, 7, 7008244041072⟩, ⟨[tBig], 0, []⟩)
#guard digest tBig == 7008244041072

-- Validity: empty and duplicate-key transactions are rejected.
#guard (Abs.init.step (.commit ⟨7, []⟩)).1 == .rejected
#guard (Abs.init.step (.commit ⟨7, [(1, 10), (1, 20)]⟩)).1 == .rejected
#guard (Abs.init.step (.commit ⟨7, []⟩)).2 == Abs.init
#guard (Abs.init.step (.commit ⟨7, [(1, 10), (1, 20)]⟩)).2 == Abs.init

-- Duplicate detection: the second commit of the same id returns the first receipt.
#guard (a1.step (.commit t1)).1 == .duplicate ⟨1, 1, digest t1⟩
#guard (a1.step (.commit t1)).2 == a1

-- Reads on a2.
#guard (a2.step (.read 1)).1 == .value (some 11)
#guard (a2.step (.read 3)).1 == .value none
#guard (a2.step (.readAt 1 1)).1 == .value (some 10)
#guard (a2.step (.readAt 0 1)).1 == .value none
#guard (a2.step (.readAt 3 1)).1 == .unavailable

-- Pinned and unpinned reads after snapshot and compact on a3.
#guard (a3.step (.readAt 2 1)).1 == .value (some 11)
#guard (a3.step (.readAt 1 1)).1 == .unavailable
#guard (a3.step (.compact 1)).1 == .rejected
#guard (a3.step (.compact 2)).1 == .ok
#guard (a3.step (.compact 3)).1 == .rejected

-- Snapshot responses and pin idempotence.
#guard (Abs.init.step .snapshot).1 == .snapshotted 0
#guard ((Abs.init.step .snapshot).2.step .snapshot).2 == ⟨[], 0, [0]⟩

-- Audit lists receipts, and compaction keeps them.
#guard (a2.step .audit).1 == .receipts [⟨1, 1, digest t1⟩, ⟨2, 2, digest t2⟩]
#guard (a3.step .audit).1 == .receipts [⟨1, 1, digest t1⟩, ⟨2, 2, digest t2⟩]

end SpecTests.Abstract
