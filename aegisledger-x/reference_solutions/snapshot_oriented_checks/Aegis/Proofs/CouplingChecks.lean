import Aegis.Proofs.SnapshotB.Rel

/-! Executable checks of engine B's engine facts (`Aegis.Proofs.SnapshotB.Facts`), evaluated at
build time with `#guard`. Authoring overlay only, never graded (the policy scan forbids `#guard`).

The relations `Live` and `Down` (`Rel`) are decidable, so the statements of the engine facts can
be tested on concrete states before they are proved:

* `walk`: pseudo-random histories (operations, crashes at random cuts with random tearing,
  restarts) run through `World.event`. At every state the coupling must hold for the abstract state
  followed so far; a crash is resolved to whichever of the two candidate states the crash disk is
  `Down` for. At every live state each candidate operation is checked for `StepOK` and for every
  cut `k` (torn or not) of its writes for `CutOK`, plus `Faithful` and `live_down`. At every down
  state `recover_live` and every `recover_cut` are checked.
* Sensitivity: the relation must reject wrong abstract states (an extra pin, a missing
  transaction), and no crash may be `Down` for two different candidate states; the coverage
  counters must show applied and unapplied crashes, ok compactions, pins below the horizon, torn
  slots and missing receipts.
* Mutants: a commit that writes its receipt before its delta, a compaction that writes its manifest
  before the image at the new horizon, and a recovery that does not regenerate a missing receipt
  each break a stated fact at the expected cut.

If B3 strengthens `Live` or `Down`, these checks are the quick way to see that the new relation still
holds on reachable states. -/

namespace Aegis.Proofs.CouplingChecks

open Aegis.Spec Aegis.Impl.Snapshot Aegis.Proofs.SnapshotB

instance (d : Disk) (m : Mem) (a : Abs) (o : Op) : Decidable (StepOK d m a o) := by
  unfold StepOK; infer_instance

/-! ### Generators -/

def next (s : Nat) : Nat := (s * 6364136223846793005 + 1442695040888963407) % 18446744073709551616

def pick (s n : Nat) : Nat := (s / 65536) % n

/-- A transaction with a small id, zero to two writes on keys 0 to 2 (so invalid ones occur). -/
def genTxn (s : Nat) : Txn :=
  let s1 := next s
  let s2 := next s1
  let s3 := next s2
  let s4 := next s3
  let s5 := next s4
  let k1 := pick s2 3
  let k2 := pick s3 3
  ⟨pick s 5, match pick s1 3 with
    | 0 => []
    | 1 => [(k1, pick s4 4)]
    | _ => [(k1, pick s4 4), (k2, pick s5 4)]⟩

def genOp (a : Abs) (s : Nat) : Op :=
  let len := a.log.length
  let s1 := next s
  let s2 := next s1
  match pick s 12 with
  | 0 | 1 | 2 | 3 => .commit (genTxn s1)
  | 4 => .commit ⟨len + 50, [(pick s1 3, len)]⟩
  | 5 => .read (pick s1 3)
  | 6 => .readAt (pick s1 (len + 2)) (pick s2 3)
  | 7 => .snapshot
  | 8 => .checkpoint
  | 9 | 10 => .compact (pick s1 (len + 2))
  | _ => .audit

def genEvent (a : Abs) (s : Nat) : Event :=
  let s1 := next s
  let s2 := next s1
  let s3 := next s2
  let r := pick s 20
  if r < 13 then .op (genOp a s1)
  else if r < 18 then .crash (genOp a s1) (pick s2 7) (pick s3 2 == 1)
  else .restart

/-- The operations checked at a live state: new, duplicate and invalid commits, every read, every
`readAt` up to one past the length, snapshot, checkpoint, every compaction target up to one past
the length, audit. -/
def candidates (a : Abs) (s : Nat) : List Op :=
  let len := a.log.length
  let dup := match a.log with
    | t :: _ => [Op.commit ⟨t.id, [(2, 9)]⟩]
    | [] => []
  [.commit (genTxn s), .commit (genTxn (next s)), .commit ⟨len + 100, [(0, len), (1, len + 1)]⟩,
   .commit ⟨len + 101, []⟩, .commit ⟨len + 102, [(1, 1), (1, 2)]⟩,
   .read 0, .read 1, .read 2, .snapshot, .checkpoint, .audit] ++ dup ++
  (List.range (len + 2)).flatMap (fun s => [.readAt s 0, .readAt s 1, .readAt s 2]) ++
  (List.range (len + 2)).map Op.compact

/-! ### The facts at one state -/

/-- The engine facts at a live state, as failure labels (empty when all hold). -/
def liveFacts (d : Disk) (m : Mem) (a : Abs) (s : Nat) : List String :=
  let base := if decide (Live d m a) then [] else ["live"]
  let fa := if decide (Faithful d a) then [] else ["live_faithful"]
  let ld := if decide (Down d a) then [] else ["live_down"]
  let ops := (candidates a s).flatMap fun o =>
    let r := m.step o
    let st := if decide (StepOK d m a o) then [] else [s!"step {repr o}"]
    let cuts := (List.range (r.2.1.length + 2)).flatMap fun k => [false, true].flatMap fun b =>
      let d' := d.crash r.2.1 k b
      if decide (Down d' (a.step o).2) || decide (Down d' a) then []
      else [s!"cut {repr o} {k} {b}"]
    st ++ cuts
  base ++ fa ++ ld ++ ops

/-- The engine facts at a down state (`recover_live`, every `recover_cut`). -/
def downFacts (d : Disk) (a : Abs) : List String :=
  if !decide (Down d a) then ["down"] else
  match recover d with
  | none => ["recover none"]
  | some (m, rws) =>
    (if decide (Live (d.applyAll rws) m a) then [] else ["recover_live"]) ++
    (List.range rws.length).flatMap fun k => [false, true].flatMap fun b =>
      if decide (Down (d.crash rws k b) a) then [] else [s!"recover_cut {k} {b}"]

abbrev B : Engine := Aegis.Impl.engine

def holds (w : World B) (a : Abs) : Bool :=
  match w.mem with
  | some m => let m' : Mem := m; decide (Live w.disk m' a)
  | none => decide (Down w.disk a)

def check (w : World B) (a : Abs) (s : Nat) : List String :=
  match w.mem with
  | some m => let m' : Mem := m; liveFacts w.disk m' a s
  | none => downFacts w.disk a

/-! ### Walks -/

structure St where
  w : World B
  a : Abs
  errs : List String := []
  states : Nat := 0
  applied : Nat := 0
  notApplied : Nat := 0
  bothHold : Nat := 0
  compactOk : Nat := 0
  pinBelow : Nat := 0
  badSlot : Nat := 0
  missingRcpt : Nat := 0
  wrongRejected : Nat := 0
  wrongTried : Nat := 0

def advance (st : St) (s : Nat) : St :=
  let errs := check st.w st.a s
  let e := genEvent st.a (next s)
  let p := st.w.event e
  let a := st.a
  let wrong1 : Abs := { a with pins := a.pins ++ [a.log.length + 7] }
  let wrong2 : Abs := { a with log := a.log.dropLast }
  let rejected := (if holds st.w wrong1 then 0 else 1) +
    (if a.log.isEmpty then 0 else if holds st.w wrong2 then 0 else 1)
  let tried := 1 + (if a.log.isEmpty then 0 else 1)
  let bad := (List.range 4).any fun f => (st.w.disk (Fin.ofNat 4 f)).contains .bad
  let pinBelow := a.pins.any fun s => decide (s < a.horizon)
  let missing := match st.w.mem, okEntries (st.w.disk 3) with
    | none, some e3 => decide ((e3.filterMap receiptOf).length < a.log.length)
    | _, _ => false
  let (a', more, ap, na, both, cok) : Abs × List String × Nat × Nat × Nat × Nat := match e with
    | .op o =>
      ((a.step o).2, (if p.1 == some (a.step o).1 then [] else ["answer"]), 0, 0, 0,
        match o with
        | .compact _ => if (a.step o).1 == .ok then 1 else 0
        | _ => 0)
    | .crash o _ _ =>
      let h1 := holds p.2 (a.step o).2
      let h0 := holds p.2 a
      let differ := (a.step o).2 != a
      let bothN := if h1 && h0 && differ then 1 else 0
      if h1 then ((a.step o).2, [], (if differ then 1 else 0), 0, bothN, 0)
      else if h0 then (a, [], 0, (if differ then 1 else 0), bothN, 0)
      else (a, ["crash coupling"], 0, 0, 0, 0)
    | .restart => (a, if holds p.2 a then [] else ["restart coupling"], 0, 0, 0, 0)
  { w := p.2, a := a', errs := st.errs ++ errs.map (fun x => s!"[{repr e}] {x}") ++ more,
    states := st.states + 1, applied := st.applied + ap, notApplied := st.notApplied + na,
    bothHold := st.bothHold + both, compactOk := st.compactOk + cok,
    pinBelow := st.pinBelow + (if pinBelow then 1 else 0),
    badSlot := st.badSlot + (if bad then 1 else 0),
    missingRcpt := st.missingRcpt + (if missing then 1 else 0),
    wrongRejected := st.wrongRejected + rejected, wrongTried := st.wrongTried + tried }

def walk (seed steps : Nat) : St :=
  (List.range steps).foldl (fun st i => advance st (next (seed * 1000003 + i)))
    { w := World.fresh B, a := Abs.init }

structure Summary where
  states : Nat
  errors : Nat
  firstErrors : List String
  applied : Nat
  notApplied : Nat
  bothHold : Nat
  compactOk : Nat
  pinBelow : Nat
  badSlot : Nat
  missingRcpt : Nat
  wrongRejected : Nat
  wrongTried : Nat
deriving Repr

def summary (seeds steps : Nat) : Summary :=
  let sts := (List.range seeds).map fun sd => walk (sd + 1) steps
  let sum (f : St → Nat) := (sts.map f).sum
  { states := sum (·.states), errors := sum (·.errs.length),
    firstErrors := (sts.flatMap (·.errs)).take 5, applied := sum (·.applied),
    notApplied := sum (·.notApplied), bothHold := sum (·.bothHold),
    compactOk := sum (·.compactOk), pinBelow := sum (·.pinBelow), badSlot := sum (·.badSlot),
    missingRcpt := sum (·.missingRcpt), wrongRejected := sum (·.wrongRejected),
    wrongTried := sum (·.wrongTried) }

/-- No fact fails, the relation is sensitive, and the walks reach the interesting states. To see
the counters and the first failures: `#eval summary 24 50` in a scratch file. -/
def walksOk (r : Summary) : Bool :=
  r.errors == 0 && r.bothHold == 0 && r.wrongRejected == r.wrongTried && r.wrongTried > 0 &&
    r.applied > 0 && r.notApplied > 0 && r.compactOk > 0 && r.pinBelow > 0 && r.badSlot > 0 &&
    r.missingRcpt > 0 && r.states == 24 * 50

/-! ### Mutants -/

def recoverNoRegen (d : Disk) : Option (Mem × List Write) :=
  match manifestHorizon (d 0), okEntries (d 1), okEntries (d 2), okEntries (d 3) with
  | some h, some e1, some e2, some e3 =>
    let m0 := rebuild h e1 e2 e3
    let m := { m0 with rcpts := e3.filterMap receiptOf }
    some ({ m with cur := m.stateAt m.len },
      [.replace 1 (m.imgs.map imageEntry), .replace 2 (m.deltas.map deltaEntry), .replace 3 e3])
  | _, _, _, _ => none

def commitReceiptFirst (m : Mem) (t : Txn) : List Write :=
  match (m.commit t).2.1 with
  | [w1, w2] => [w2, w1]
  | ws => ws

def compactManifestFirst (m : Mem) (c : Nat) : List Write :=
  [.replace 0 [.horizon c]] ++
  (if hasImage m.imgs c then [] else [.append 1 (.image c (m.stateAt c))]) ++
  [.replace 1 ((m.compactImgs c).map imageEntry), .replace 2 ((m.compactDeltas c).map deltaEntry)]

/-- The live state after running `os` from a fresh disk, with its abstract state. -/
def liveAfter (os : List Op) : Disk × Mem × Abs :=
  match recover Disk.empty with
  | none => (Disk.empty, ⟨[], [], [], [], [], 0⟩, Abs.init)
  | some (m0, rws) =>
    os.foldl (fun (d, m, a) o =>
      let r := m.step o
      (d.applyAll r.2.1, r.2.2, (a.step o).2)) (Disk.empty.applyAll rws, m0, Abs.init)

def cutOk (d : Disk) (ws : List Write) (a a' : Abs) (k : Nat) (b : Bool) : Bool :=
  let d' := d.crash ws k b
  decide (Down d' a') || decide (Down d' a)

def failingCuts (d : Disk) (ws : List Write) (a a' : Abs) (n : Nat) : List Nat :=
  (List.range n).filter fun k => [false, true].any fun b => !cutOk d ws a a' k b

def t1 : Txn := ⟨1, [(0, 5)]⟩
def t2 : Txn := ⟨2, [(1, 6)]⟩
def t3 : Txn := ⟨3, [(2, 7)]⟩

/-- Receipt-first commit: the cut after the receipt is `Down` for neither state. -/
def receiptFirstCaught : Bool :=
  let (d, m, a) := liveAfter [.commit t1]
  let a' := (a.step (.commit t2)).2
  failingCuts d (m.commit t2).2.1 a a' 4 == [] && failingCuts d (commitReceiptFirst m t2) a a' 4 == [1]

/-- Manifest-first compaction: the cut after the manifest is `Down` for neither state. -/
def manifestFirstCaught : Bool :=
  let (d, m, a) := liveAfter [.commit t1, .commit t2, .commit t3]
  let a' := (a.step (.compact 2)).2
  failingCuts d (m.compactWrites 2) a a' 6 == [] &&
    failingCuts d (compactManifestFirst m 2) a a' 6 == [1]

/-- No receipt regeneration: the disk cut after a delta is `Down` for the committed state and B's
recovery makes it live, but the mutant's recovery does not. -/
def noRegenCaught : Bool :=
  let (d, m, a) := liveAfter [.commit t1]
  let a' := (a.step (.commit t2)).2
  let dcut := d.crash (m.commit t2).2.1 1 false
  let engineLive := match recover dcut with
    | some (m1, rws) => decide (Live (dcut.applyAll rws) m1 a')
    | none => false
  let mutantLive := match recoverNoRegen dcut with
    | some (m1, rws) => decide (Live (dcut.applyAll rws) m1 a')
    | none => false
  decide (Down dcut a') && engineLive && !mutantLive

end Aegis.Proofs.CouplingChecks

open Aegis.Proofs.CouplingChecks in
#guard walksOk (summary 24 50)

#guard Aegis.Proofs.CouplingChecks.receiptFirstCaught
#guard Aegis.Proofs.CouplingChecks.manifestFirstCaught
#guard Aegis.Proofs.CouplingChecks.noRegenCaught
