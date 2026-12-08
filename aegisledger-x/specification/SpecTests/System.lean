import Aegis.Spec.Abstract
import Aegis.Spec.Storage
import Aegis.Spec.System

open Aegis.Spec

namespace SpecTests.System

def t : Txn := ⟨1, [(1, 10)]⟩
def e : Entry := .pin 1
def e' : Entry := .pin 2

/-- A tiny engine whose behavior is easy to predict by hand. -/
def counterEngine : Engine where
  Mem := Nat
  recover d := some ((d 0).length, if (d 1).isEmpty then [] else [.replace 1 []])
  step _ m
    | .commit t => (.ok, [.append 0 (.txn (m + 1) t)], m + 1)
    | .checkpoint => (.ok, [.replace 1 [.pin m], .append 2 (.horizon m)], m)
    | _ => (.value (some m), [], m)

-- Torn append: the first write lands, the second leaves a bad slot.
#guard Disk.crash Disk.empty [.append 0 e, .append 0 e'] 1 true 0 == [.ok e, .bad]

-- Torn replace is atomic: the old contents survive.
def d1 : Disk := Disk.empty.apply (.append 1 (.pin 3))
#guard Disk.crash d1 [.replace 1 [e]] 0 true 1 == [.ok (.pin 3)]

-- A cut past the end of the write list applies every write, torn or not.
def ws : List Write := [.append 0 e, .replace 1 [e']]
#guard decide (∀ f : Fin 4, Disk.crash Disk.empty ws 5 true f = Disk.empty.applyAll ws f)

-- A whole history through the world: commits, restart, checkpoint, crash, read.
def hist : List Event :=
  [.op (.commit t), .op (.commit t), .restart, .op .checkpoint, .crash (.read 0) 0 false,
   .op (.read 0)]
#guard resps counterEngine hist ==
  [some .ok, some .ok, none, some .ok, none, some (.value (some 2))]
#guard ((finalWorld counterEngine hist).disk 0).length == 2

-- A crash inside recovery writes: the replace is not torn.
def wRec : World counterEngine := ⟨d1, none⟩
#guard ((wRec.event (.crash (.read 0) 0 true)).2.disk 1) == [.ok (.pin 3)]

-- Empty history, no-crash predicate, crash counting.
#guard resps counterEngine [] == []
#guard decide (NoCrash [.restart])
#guard !decide (NoCrash [.crash (.read 0) 0 false])
#guard crashCount [.crash (.read 0) 0 false, .restart] == 1

-- Faithful: empty disk is faithful, an unexplained txn slot is not, bad slots are allowed.
#guard decide (Faithful Disk.empty Abs.init)
#guard !decide (Faithful (Disk.empty.apply (.append 0 (.txn 1 t))) Abs.init)
#guard decide (Faithful (Disk.empty.apply (.append 0 (.pin 0)) |>.tear (.append 0 (.pin 0)))
  ⟨[], 0, [0]⟩)

-- The append lemmas rely only on the stated axioms.
/-- info: 'Aegis.Spec.World.run_append' depends on axioms: [propext] -/
#guard_msgs in
#print axioms Aegis.Spec.World.run_append

/-- info: 'Aegis.Spec.Abs.run_append' depends on axioms: [propext] -/
#guard_msgs in
#print axioms Aegis.Spec.Abs.run_append

-- Write weights: payload length plus one for txn entries, plus one per replace.
#guard writeWeight [.append 0 (.txn 1 ⟨1, [(1, 1), (2, 2)]⟩), .replace 1 [.pin 0, .horizon 0]] == 6
#guard (Write.append 0 (.pin 0)).isAppend && !(Write.replace 0 []).isAppend

end SpecTests.System
