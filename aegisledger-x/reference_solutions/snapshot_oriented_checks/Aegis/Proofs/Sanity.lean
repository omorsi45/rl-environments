import Aegis.Impl

/-! Sanity checks for engine B (snapshot-oriented), evaluated at build time with `#guard`.

Each history below is resolved by hand: the crashes listed as applied are the ones whose commit
point landed (a commit's delta, a snapshot's pin, a compaction's manifest). The checks compare
`resps engine h` with `(Abs.init.run (h.zip res)).1` (through the trusted `Matches`), check that
the opposite resolution of the interesting crash does not match (so the history really
distinguishes the two), and check `Faithful` at quiescent ends. These checks are evidence for
authoring only; the obligations are proved elsewhere. This file is an authoring overlay and is
never part of the graded tree. -/

namespace Aegis.Proofs.Sanity

open Aegis.Spec

abbrev B : Engine := Aegis.Impl.engine

def cmt (id : Nat) (ws : List (Key × Val)) : Op := .commit ⟨id, ws⟩
def op (o : Op) : Event := .op o
def crash (o : Op) (k : Nat) (torn : Bool) : Event := .crash o k torn

/-- The resolution of `h` in which exactly the events at the indices `applied` are applied. -/
def resolve (h : List Event) (applied : List Nat) : List Bool :=
  (List.range h.length).map fun i => applied.contains i

/-- The responses of engine B match the abstract run under that resolution (the trusted `Matches`:
`resps engine h = (Abs.init.run (h.zip res)).1` and equal lengths). -/
def agrees (h : List Event) (applied : List Nat) : Bool :=
  decide (Matches B h (resolve h applied))

/-- The final disk is faithful to the abstract state the resolution reaches. -/
def faithful (h : List Event) (applied : List Nat) : Bool :=
  decide (Faithful (finalWorld B h).disk (Abs.init.run (h.zip (resolve h applied))).2)

/-- Every `op` event of `h` got a response (no `down`). -/
def progress (h : List Event) : Bool :=
  (h.zip (resps B h)).all fun p =>
    match p.1 with
    | .op _ => p.2.isSome
    | _ => true

/-- A history with a quiescent end: memory live, responses match, disk faithful, progress. -/
def quiescentOk (h : List Event) (applied : List Nat) : Bool :=
  (finalWorld B h).mem.isSome && agrees h applied && faithful h applied && progress h

/-- File `f` of the disk after `h`. -/
def file (h : List Event) (f : FileId) : List Slot := (finalWorld B h).disk f

/-- The commit write bound after `h` for the transaction `t`: boot if needed, then the commit's
own writes are appends of weight at most `|t.writes| + 3`. -/
def boundOk (h : List Event) (t : Txn) : Bool :=
  match (finalWorld B h).boot with
  | none => false
  | some (m, rws) =>
    let ws := (B.step ((finalWorld B h).disk.applyAll rws) m (.commit t)).2.1
    ws.all Write.isAppend && decide (writeWeight ws ≤ t.writes.length + 3)

/-- Restart transparency for one split (`RestartTransparency`). -/
def restartTransparent (h g : List Event) : Bool :=
  (resps B (h ++ .restart :: g)).drop (h.length + 1) == (resps B (h ++ g)).drop h.length

/-- Checkpoint transparency for one split (`CheckpointTransparency`). -/
def checkpointTransparent (h g : List Event) : Bool :=
  (resps B (h ++ op .checkpoint :: g)).drop (h.length + 1) == (resps B (h ++ g)).drop h.length

/-- Interrupted-recovery transparency for one split and cut (`InterruptedRecoveryTransparency`). -/
def recoveryTransparent (h g : List Event) (k : Nat) (b : Bool) : Bool :=
  (resps B (h ++ crash (.read 0) k b :: g)).drop (h.length + 1) == (resps B (h ++ g)).drop h.length

def bools : List Bool := [false, true]

/-! ### Boot -/

#guard (B.recover Disk.empty).isSome
-- recovery always rewrites the images, the deltas and the ledger
#guard (B.recover Disk.empty).map (·.2.length) == some 3

def diskWith (f : FileId) (ss : List Slot) : Disk := fun g => if g = f then ss else []

-- one trailing bad slot is dropped; a bad slot anywhere else, or a malformed manifest, is refused
#guard (B.recover (diskWith 1 [.bad])).isSome
#guard (B.recover (diskWith 3 [.ok (.pin 0), .bad])).isSome
#guard (B.recover (diskWith 2 [.bad, .bad])).isNone
#guard (B.recover (diskWith 2 [.bad, .ok (.pin 0)])).isNone
#guard (B.recover (diskWith 0 [.bad])).isNone
#guard (B.recover (diskWith 0 [.ok (.pin 1)])).isNone
#guard (B.recover (diskWith 0 [.ok (.horizon 0), .ok (.horizon 0)])).isNone

/-! ### 1. The worked session of the contract (section 2), then the same with restarts -/

def r1 : Receipt := ⟨1, 1, 1000008008209⟩
def r2 : Receipt := ⟨2, 2, 2000010⟩
def r3 : Receipt := ⟨3, 4, 4008209⟩

def worked : List Event :=
  [op (cmt 1 [(0, 1), (1, 2)]), op (cmt 2 [(0, 3)]), op (cmt 1 [(0, 9)]), op (cmt 3 []),
   op (cmt 5 [(0, 1), (0, 2)]), op (.read 0), op (.read 1), op (.read 7), op .snapshot,
   op (cmt 4 [(1, 5)]), op (.readAt 2 1), op (.readAt 3 1), op (.readAt 4 1), op (.compact 2),
   op (.readAt 1 0), op (.readAt 2 0), op (.compact 1), op (.compact 9), op (cmt 2 [(0, 0)]),
   op .audit]

#guard resps B worked ==
  [some (.committed r1), some (.committed r2), some (.duplicate r1), some .rejected, some .rejected,
   some (.value (some 3)), some (.value (some 2)), some (.value none), some (.snapshotted 2),
   some (.committed r3), some (.value (some 2)), some (.value (some 5)), some .unavailable,
   some .ok, some .unavailable, some (.value (some 3)), some .rejected, some .rejected,
   some (.duplicate r2), some (.receipts [r1, r2, r3])]
#guard quiescentOk worked []
-- every prefix of the session is a quiescent point
#guard (List.range worked.length).all fun n => quiescentOk (worked.take (n + 1)) []

def interleave : List Event → List Event
  | [] => []
  | e :: es => e :: .restart :: interleave es

#guard agrees (interleave worked) [] && faithful (interleave worked) []
#guard (resps B (interleave worked)).filterMap id == (resps B worked).filterMap id
#guard quiescentOk (interleave worked).dropLast []

/-! ### 2. Torn commit: the delta append tears, nothing is applied -/

def t1 : Txn := ⟨1, [(0, 1)]⟩

def tornCommit : List Event :=
  [op (cmt 1 [(0, 1)]), crash (cmt 2 [(0, 5)]) 0 true, op .audit, op (.read 0),
   op (cmt 2 [(0, 6)]), op .audit]

#guard file (tornCommit.take 2) 2 == [.ok (.txn 1 t1), .bad]
#guard quiescentOk tornCommit []
#guard !agrees tornCommit [1]

-- the same as the first event of a process: the cut list is 3 recovery replaces, then the commit
def tornCommitFirst : List Event :=
  [op (cmt 1 [(0, 1)]), .restart, crash (cmt 2 [(0, 5)]) 3 true, op .audit, op (.read 0)]

#guard file (tornCommitFirst.take 3) 2 == [.ok (.txn 1 t1), .bad]
#guard quiescentOk tornCommitFirst []
#guard !agrees tornCommitFirst [2]

-- a commit cut anywhere in recovery writes plus its own two appends: applied iff the delta landed
def commitFirstCut (k : Nat) (torn : Bool) : List Event :=
  [op (cmt 1 [(0, 1)]), .restart, crash (cmt 2 [(0, 2)]) k torn, op .audit, op (.read 0)]

#guard (List.range 7).all fun k => bools.all fun torn =>
  let applied := if 4 ≤ k then [2] else []
  let other := if 4 ≤ k then [] else [2]
  quiescentOk (commitFirstCut k torn) applied && !agrees (commitFirstCut k torn) other

/-! ### 3. Crash between the delta and the receipt: applied, the receipt is regenerated -/

def deltaOnly (torn : Bool) : List Event :=
  [op (cmt 1 [(0, 1)]), crash (cmt 2 [(0, 5), (1, 6)]) 1 torn, op .audit, op (.read 1),
   op (cmt 2 [(9, 9)]), op (.readAt 2 0), op (cmt 3 [(1, 7)]), op .audit]

#guard file ((deltaOnly false).take 2) 3 == [.ok (.receipt ⟨1, 1, digest t1⟩)]
#guard file ((deltaOnly true).take 2) 3 == [.ok (.receipt ⟨1, 1, digest t1⟩), .bad]
#guard (file ((deltaOnly false).take 2) 2).length == 2
#guard bools.all fun torn => quiescentOk (deltaOnly torn) [1] && !agrees (deltaOnly torn) []
-- the regenerated receipt is on the disk after the next boot
#guard (file ((deltaOnly false).take 3) 3).length == 2

/-! ### 4. Crash between the image and the pin: the pin is the commit point -/

def imageOnly (k : Nat) (torn : Bool) : List Event :=
  [op (cmt 1 [(0, 1)]), crash .snapshot k torn, op (cmt 2 [(0, 2)]), op (.compact 2),
   op (.readAt 1 0), op .snapshot, op (.readAt 2 0), op (.readAt 1 0)]

-- k = 0 (the image tears or nothing lands), k = 1 (the image lands, the pin tears or not):
-- not applied, so 1 is not pinned and is unavailable below the horizon 2
#guard [(0, true), (0, false), (1, false), (1, true)].all fun (k, torn) =>
  quiescentOk (imageOnly k torn) [] && !agrees (imageOnly k torn) [1]
-- k = 2: the pin landed, applied, and 1 stays readable
#guard bools.all fun torn => quiescentOk (imageOnly 2 torn) [1] && !agrees (imageOnly 2 torn) []
-- the orphan image of 1 is admissible above the horizon, and compaction drops it
#guard (file ((imageOnly 1 false).take 3) 1).contains (.ok (.image 1 [(0, 1)]))
#guard quiescentOk ((imageOnly 1 false).take 3) []
#guard !(file ((imageOnly 1 false).take 4) 1).contains (.ok (.image 1 [(0, 1)]))
#guard file ((imageOnly 1 true).take 2) 3 == [.ok (.receipt ⟨1, 1, digest t1⟩), .bad]

/-! ### 5. Crash at each compaction cut -/

def compactPrefix : List Event :=
  [op (cmt 1 [(0, 1)]), op (cmt 2 [(1, 2)]), op (cmt 3 [(0, 3)])]

def compactSuffix : List Event :=
  [op (.readAt 1 0), op (.readAt 2 1), op (.read 0), op .audit, op (.compact 1),
   op (cmt 4 [(2, 4)]), op (.readAt 2 0), op (.readAt 3 2)]

-- live memory: the writes are [append image 2, replace manifest, replace images, replace deltas];
-- the manifest is the commit point, so the compaction is applied iff k ≥ 2
def compactCut (k : Nat) (torn : Bool) : List Event :=
  compactPrefix ++ crash (.compact 2) k torn :: compactSuffix

#guard (List.range 6).all fun k => bools.all fun torn =>
  let applied := if 2 ≤ k then [3] else []
  let other := if 2 ≤ k then [] else [3]
  quiescentOk (compactCut k torn) applied && !agrees (compactCut k torn) other

-- the cuts leave what the design says on the disk
#guard file ((compactCut 0 true).take 4) 1 == [.bad]
#guard file ((compactCut 1 false).take 4) 0 == []
#guard file ((compactCut 2 false).take 4) 0 == [.ok (.horizon 2)]
#guard (file ((compactCut 2 false).take 4) 2).length == 3
#guard (file ((compactCut 3 false).take 4) 2).length == 3
#guard (file ((compactCut 4 false).take 4) 2).length == 1

-- the same compaction as the first event of a process: 3 recovery writes come first
def compactCutFirst (k : Nat) (torn : Bool) : List Event :=
  compactPrefix ++ .restart :: crash (.compact 2) k torn :: compactSuffix

#guard (List.range 9).all fun k => bools.all fun torn =>
  let applied := if 5 ≤ k then [4] else []
  let other := if 5 ≤ k then [] else [4]
  quiescentOk (compactCutFirst k torn) applied && !agrees (compactCutFirst k torn) other

-- a compaction whose target already has an image (a snapshot at 1) issues no append: applied iff k ≥ 1
def compactPinned (k : Nat) (torn : Bool) : List Event :=
  [op (cmt 1 [(0, 1)]), op .snapshot, op (cmt 2 [(0, 2)]), crash (.compact 1) k torn,
   op (.readAt 0 0), op (.compact 0), op (.readAt 1 0), op (.readAt 2 0)]

#guard (List.range 5).all fun k => bools.all fun torn =>
  let applied := if 1 ≤ k then [3] else []
  let other := if 1 ≤ k then [] else [3]
  quiescentOk (compactPinned k torn) applied && !agrees (compactPinned k torn) other

/-! ### 6. Interrupted recovery -/

-- a delta without its receipt, then recovery cut after one and after two replaces (torn has no
-- effect on a replace), then cut before any write
def interrupted : List Event :=
  [op (cmt 1 [(0, 1)]), crash (cmt 2 [(0, 5)]) 1 false, crash (.read 0) 1 false,
   crash (.read 0) 2 true, crash (.read 0) 0 true, op .audit, op (.read 0)]

#guard quiescentOk interrupted [1] && !agrees interrupted []
#guard (file (interrupted.take 4) 3).length == 1  -- the ledger is the third replace: not yet written

-- a compaction crash with stale deltas on the disk, then two interrupted recoveries
def interruptedCompact : List Event :=
  compactPrefix ++
  [crash (.compact 2) 2 false, crash (.read 0) 1 true, crash (.read 0) 2 false,
   op (.readAt 2 1), op (.readAt 1 0), op .audit, op (.compact 3), op (.read 0)]

#guard (file (interruptedCompact.take 5) 2).length == 3
#guard (file (interruptedCompact.take 6) 2).length == 1
#guard quiescentOk interruptedCompact [3] && !agrees interruptedCompact []

-- a torn delta survives an interrupted recovery that rewrote only the images
def interruptedTorn : List Event :=
  [op (cmt 1 [(0, 1)]), crash (cmt 2 [(0, 5)]) 0 true, crash (.read 0) 1 false,
   crash (.read 0) 3 true, op .audit, op (cmt 2 [(0, 6)]), op (.read 0)]

#guard file (interruptedTorn.take 3) 2 == [.ok (.txn 1 t1), .bad]
#guard quiescentOk interruptedTorn []

-- the recovery cut changes no later answer, at every cut
#guard (List.range 5).all fun k => bools.all fun b =>
  recoveryTransparent (compactPrefix ++ [crash (.compact 2) 2 false]) compactSuffix k b &&
  recoveryTransparent ((deltaOnly false).take 2) ((deltaOnly false).drop 2) k b &&
  recoveryTransparent compactPrefix compactSuffix k b

/-! ### 7. Pinned snapshots below the horizon, across restarts; restart and checkpoint transparency -/

def pinnedBelow : List Event :=
  [op (cmt 1 [(0, 1)]), op .snapshot, op (cmt 2 [(0, 2)]), op (cmt 3 [(0, 3)]),
   op (.compact 3), .restart, op (.readAt 1 0), op (.readAt 2 0), op (.readAt 3 0),
   op .snapshot, op .checkpoint, op (.compact 3), .restart, op (.readAt 1 0),
   op (.readAt 3 0), op .audit]

#guard quiescentOk pinnedBelow []
#guard ((resps B pinnedBelow).drop 6).take 6 ==
  [some (.value (some 1)), some .unavailable, some (.value (some 3)), some (.snapshotted 3),
   some .ok, some .ok]

#guard (List.range 6).all fun n =>
  restartTransparent (pinnedBelow.take n) (pinnedBelow.drop n) &&
  checkpointTransparent (pinnedBelow.take n) (pinnedBelow.drop n)
#guard (List.range 4).all fun n =>
  restartTransparent (compactPrefix.take n) (compactPrefix.drop n ++ compactSuffix) &&
  checkpointTransparent (compactPrefix.take n) (compactPrefix.drop n ++ compactSuffix)

/-! ### 8. Template T5: snapshot of the empty log, compaction at the horizon -/

def t5 : List Event :=
  [op .snapshot, op (.compact 0), op (cmt 1 [(0, 1)]), op (.compact 0), op (.compact 5),
   op (.readAt 0 0), op (.readAt 2 0), op .audit]

#guard quiescentOk t5 []
#guard (resps B t5).drop 4 ==
  [some .rejected, some (.value none), some .unavailable, some (.receipts [⟨1, 1, digest t1⟩])]

/-! ### 9. Duplicates and rejections after compaction and restart -/

def dupAfterCompact : List Event :=
  [op (cmt 1 [(0, 1)]), op (cmt 2 [(0, 2)]), op (.compact 2), .restart, op (cmt 1 [(5, 5)]),
   op (cmt 3 []), op (cmt 4 [(0, 1), (0, 2)]), op (cmt 2 [(1, 1)]), op .audit, op (.read 0)]

#guard quiescentOk dupAfterCompact []
#guard ((resps B dupAfterCompact).drop 4).take 3 ==
  [some (.duplicate ⟨1, 1, digest t1⟩), some .rejected, some .rejected]

/-! ### 10. The commit write bound after every kind of history -/

def probes : List Txn :=
  [⟨77, [(0, 1), (1, 2), (2, 3)]⟩, ⟨1, [(0, 9)]⟩, ⟨78, []⟩, ⟨79, [(0, 1), (0, 2)]⟩, ⟨80, [(4, 4)]⟩]

def boundHistories : List (List Event) :=
  [[], worked, interleave worked, tornCommit, tornCommit.take 2, tornCommitFirst.take 3,
   (deltaOnly false).take 2, (deltaOnly true).take 2, (imageOnly 1 false).take 2,
   (compactCut 2 false).take 4, (compactCut 0 true).take 4, (compactCutFirst 6 false).take 5,
   interrupted.take 4, interruptedCompact.take 6, pinnedBelow, t5, dupAfterCompact]

#guard boundHistories.all fun h => probes.all (boundOk h)
#guard boundHistories.all progress

-- a live commit appends exactly the delta and the receipt (weight |writes| + 2)
#guard match (finalWorld B worked).boot with
  | some (m, []) =>
    (B.step (finalWorld B worked).disk m (cmt 9 [(1, 1), (2, 2)])).2.1 ==
      [.append 2 (.txn 4 ⟨9, [(1, 1), (2, 2)]⟩), .append 3 (.receipt ⟨4, 9, digest ⟨9, [(1, 1), (2, 2)]⟩⟩)]
  | _ => false

end Aegis.Proofs.Sanity
