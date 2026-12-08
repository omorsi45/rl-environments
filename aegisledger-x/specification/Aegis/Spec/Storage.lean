import Aegis.Spec.Abstract

namespace Aegis.Spec

inductive Entry
  | txn (seq : Nat) (t : Txn)
  | image (seq : Nat) (kvs : KV)
  | receipt (r : Receipt)
  | pin (s : Nat)
  | horizon (h : Nat)
deriving DecidableEq, Repr, Inhabited

inductive Slot
  | ok (e : Entry)
  | bad
deriving DecidableEq, Repr, Inhabited

abbrev FileId := Fin 4
abbrev Disk := FileId → List Slot

def Disk.empty : Disk := fun _ => []

inductive Write
  | append (f : FileId) (e : Entry)
  | replace (f : FileId) (es : List Entry)
deriving DecidableEq, Repr

def Write.isAppend : Write → Bool
  | .append .. => true
  | .replace .. => false

def Disk.apply (d : Disk) : Write → Disk
  | .append f e => fun g => if g = f then d g ++ [.ok e] else d g
  | .replace f es => fun g => if g = f then es.map .ok else d g

def Disk.applyAll (d : Disk) (ws : List Write) : Disk := ws.foldl Disk.apply d

def Disk.tear (d : Disk) : Write → Disk
  | .append f _ => fun g => if g = f then d g ++ [.bad] else d g
  | .replace _ _ => d

def Disk.crash (d : Disk) (ws : List Write) (k : Nat) (torn : Bool) : Disk :=
  let d' := d.applyAll (ws.take k)
  if torn then (match ws[k]? with | some w => d'.tear w | none => d') else d'

def Entry.weight : Entry → Nat
  | .txn _ t => t.writes.length + 1
  | .image _ kvs => kvs.length + 1
  | _ => 1

def Write.weight : Write → Nat
  | .append _ e => e.weight
  | .replace _ es => (es.map Entry.weight).sum + 1

def writeWeight (ws : List Write) : Nat := (ws.map Write.weight).sum

end Aegis.Spec
