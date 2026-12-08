import Aegis.Spec
import Aegis.Impl

/-! Sanity checks for engine A against the trusted abstract model. `#guard` only, no
theorems. Each history states the resolution list (one Bool per event, true = "the crash
was applied"; the value is ignored for `op` and `restart` events) that engine A's behavior
implies, derived by hand in the comment above it. -/

namespace Aegis.Proofs.Sanity

open Aegis.Spec

def t1 : Txn := ⟨1, [(0, 1)]⟩
def t2 : Txn := ⟨2, [(1, 2)]⟩
def t3 : Txn := ⟨3, [(0, 3)]⟩
def t9 : Txn := ⟨9, [(2, 9)]⟩

/-- Engine A answers history `h` as the abstract model does under resolution `res`. -/
def answers (h : List Event) (res : List Bool) : Bool :=
  res.length == h.length && resps Aegis.Impl.engine h == (Abs.init.run (h.zip res)).1

/-- The disk after `h` is faithful to the abstract state under resolution `res`. -/
def faithfulEnd (h : List Event) (res : List Bool) : Bool :=
  decide (Faithful (finalWorld Aegis.Impl.engine h).disk (Abs.init.run (h.zip res)).2)

/-- Every prefix of a crash-free history is faithful (each prefix ends in an `op`, or is
empty), with the all-false resolution. -/
def allPrefixesFaithful (h : List Event) : Bool :=
  (List.range (h.length + 1)).all fun n =>
    faithfulEnd (h.take n) (List.replicate n false)

/-! History 1: business rules, no crash. Commit 1 gets seq 1; commit 2 seq 2; commit id 1
again is a duplicate (original receipt); `commit 3 -` is invalid; `commit 5` with a repeated
key is invalid; read 0 is 3 (from commit 2); audit lists two receipts. The resolution is
irrelevant (no crash): all false. -/
def h1 : List Event :=
  [.op (.commit ⟨1, [(0, 1), (1, 2)]⟩), .op (.commit ⟨2, [(0, 3)]⟩),
   .op (.commit ⟨1, [(0, 9)]⟩), .op (.commit ⟨3, []⟩),
   .op (.commit ⟨5, [(0, 1), (0, 2)]⟩), .op (.read 0), .op .audit]
def r1 : List Bool := List.replicate 7 false
#guard answers h1 r1
#guard faithfulEnd h1 r1
#guard allPrefixesFaithful h1

/-! History 2: a torn append of commit 2 at k = 0 leaves a bad slot and no txn: the crash
is not applied. Recovery drops the bad slot, so commit 3 gets seq 2. -/
def h2 : List Event :=
  [.op (.commit t1), .crash (.commit t2) 0 true, .op (.commit t3), .op .audit]
def r2 : List Bool := List.replicate 4 false
#guard answers h2 r2
#guard faithfulEnd h2 r2

/-! History 3: crash of commit 2 at k = 1 (the append lands whole): applied. Audit shows
two receipts. -/
def h3 : List Event := [.op (.commit t1), .crash (.commit t2) 1 false, .op .audit]
def r3 : List Bool := [false, true, false]
#guard answers h3 r3
#guard faithfulEnd h3 r3

/-! History 4: template T2 (compaction with pins). commit 1,2,3 with pins at 1,2,3;
`compact 2` turns pin 1 into an image and keeps pins 2 and 3; `compact 3` has a pin in
[h, c) (2), a pin at c (3) and an existing pinned image (1); commit id 1 again is a duplicate
of a compacted id; `readat 1 0` is `value (some 1)`; `readat 2 1` is `value (some 2)`. -/
def h4 : List Event :=
  [.op (.commit ⟨1, [(0, 1)]⟩), .op .snapshot, .op (.commit ⟨2, [(1, 2)]⟩), .op .snapshot,
   .op (.commit ⟨3, [(0, 3)]⟩), .op .snapshot, .op (.compact 2),
   .op (.commit ⟨4, [(2, 4)]⟩), .op (.compact 3), .op (.commit ⟨1, [(0, 7)]⟩),
   .op (.readAt 1 0), .op (.readAt 2 1), .op .audit]
def r4 : List Bool := List.replicate 13 false
#guard answers h4 r4
#guard faithfulEnd h4 r4
#guard allPrefixesFaithful h4
#guard (resps Aegis.Impl.engine h4).getLast? == some (some (.receipts
  [⟨1, 1, digest ⟨1, [(0, 1)]⟩⟩, ⟨2, 2, digest ⟨2, [(1, 2)]⟩⟩,
   ⟨3, 3, digest ⟨3, [(0, 3)]⟩⟩, ⟨4, 4, digest ⟨4, [(2, 4)]⟩⟩]))
#guard ((resps Aegis.Impl.engine h4).drop 10).take 2 ==
  [some (.value (some 1)), some (.value (some 2))]

/-! History 5: crash of `compact 2` after one write (the base replace, the commit point of
compaction): applied. The stale journal still holds txn 1, 2 and pin 1; recovery drops the
entries the base now covers. Commit 3 then gets seq 3; the snapshot is 3. -/
def h5 : List Event :=
  [.op (.commit t1), .op .snapshot, .op (.commit t2), .crash (.compact 2) 1 false,
   .op (.commit t3), .op .snapshot, .op .audit]
def r5 : List Bool := [false, false, false, true, false, false, false]
#guard answers h5 r5
#guard faithfulEnd h5 r5

/-! History 6: crash of `compact 2` at k = 0 torn: the first write is a replace, so
nothing happens: not applied. -/
def h6 : List Event :=
  [.op (.commit t1), .op .snapshot, .op (.commit t2), .crash (.compact 2) 0 true,
   .op (.commit t3), .op .snapshot, .op .audit]
def r6 : List Bool := List.replicate 7 false
#guard answers h6 r6
#guard faithfulEnd h6 r6

/-! History 7: a torn first write of commit 2, then two crashes of `read 0` that run
recovery (the second also torn after one recovery write). Recovery is idempotent, so commit 3
gets seq 2. -/
def h7 : List Event :=
  [.op (.commit t1), .crash (.commit t2) 0 true, .crash (.read 0) 0 false,
   .crash (.read 0) 1 true, .op (.commit t3), .op .audit]
def r7 : List Bool := List.replicate 6 false
#guard answers h7 r7
#guard faithfulEnd h7 r7

/-! History 8: edges. snapshot at 0 pins 0; `compact 0` is accepted (horizon 0); after
commit 1, `compact 0` is accepted again, `compact 5` is beyond the log (rejected);
`readat 0 0` is available (pinned) and null; `readat 2 0` is unavailable. -/
def h8 : List Event :=
  [.op .snapshot, .op (.compact 0), .op (.commit t1), .op (.compact 0), .op (.compact 5),
   .op (.readAt 0 0), .op (.readAt 2 0)]
def r8 : List Bool := List.replicate 7 false
#guard answers h8 r8
#guard faithfulEnd h8 r8
#guard allPrefixesFaithful h8

/-! History 9: compaction below the horizon is rejected (the last response). -/
def h9 : List Event :=
  [.op (.commit t1), .op (.commit t2), .op (.compact 2), .op (.compact 1)]
def r9 : List Bool := List.replicate 4 false
#guard answers h9 r9
#guard faithfulEnd h9 r9
#guard (resps Aegis.Impl.engine h9).getLast? == some (some .rejected)

/-! History 10: commit write shape at a booted state. After histories 1, 2, 5 and the empty
history, a commit of t9 on the booted engine issues exactly one append to file 1 of a
`txn` entry holding t9, and its weight is the number of writes of t9 plus 1. -/
def commitShape (h : List Event) : Bool :=
  match (finalWorld Aegis.Impl.engine h).boot with
  | some (m, rws) =>
    let d := (finalWorld Aegis.Impl.engine h).disk.applyAll rws
    let ws := (Aegis.Impl.engine.step d m (.commit t9)).2.1
    (match ws with
      | [.append 1 (.txn _ t)] => t == t9
      | _ => false) && writeWeight ws == t9.writes.length + 1
  | none => false
#guard commitShape h1
#guard commitShape h2
#guard commitShape h5
#guard commitShape []

/-- History 11: a crash between compaction's two replaces, then a read of the pin that moved
into the base (pin 1 is below the new horizon 2), then a second compaction crash while the
recovery rewrite of the journal is still pending (cut 2 = recovery replace + base replace).
Resolution: first compaction applied (cut 1 landed the base replace); the read is answered
from the pinned image; second compaction applied (its base replace landed). -/
def h11 : List Event :=
  [.op (.commit t1), .op .snapshot, .op (.commit t2), .crash (.compact 2) 1 false,
   .op (.readAt 1 0), .op (.commit t3), .op .snapshot, .crash (.compact 3) 0 false,
   .crash (.compact 3) 2 false, .op (.readAt 1 0), .op (.readAt 3 0), .op .audit]
def r11 : List Bool :=
  [false, false, false, true, false, false, false, false, true, false, false, false]
#guard answers h11 r11
#guard faithfulEnd h11 r11
#guard (resps Aegis.Impl.engine h11)[4]? == some (some (.value (some 1)))

end Aegis.Proofs.Sanity
