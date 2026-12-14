import Aegis.Spec.Abstract
import Aegis.Spec.Storage

namespace Aegis.Spec

structure Engine where
  Mem : Type
  recover : Disk → Option (Mem × List Write)
  step : Disk → Mem → Op → Resp × List Write × Mem

inductive Event
  | op (o : Op)
  | crash (o : Op) (k : Nat) (torn : Bool)
  | restart
deriving DecidableEq, Repr

structure World (E : Engine) where
  disk : Disk
  mem : Option E.Mem

namespace World
variable {E : Engine}

def fresh (E : Engine) : World E := ⟨Disk.empty, none⟩

def boot (w : World E) : Option (E.Mem × List Write) :=
  match w.mem with
  | some m => some (m, [])
  | none => E.recover w.disk

def event (w : World E) : Event → Option Resp × World E
  | .op o =>
    match w.boot with
    | none => (none, w)
    | some (m, rws) =>
      let d1 := w.disk.applyAll rws
      let r := E.step d1 m o
      (some r.1, ⟨d1.applyAll r.2.1, some r.2.2⟩)
  | .crash o k torn =>
    match w.boot with
    | none => (none, w)
    | some (m, rws) =>
      let ws := (E.step (w.disk.applyAll rws) m o).2.1
      (none, ⟨w.disk.crash (rws ++ ws) k torn, none⟩)
  | .restart => (none, ⟨w.disk, none⟩)

def run (w : World E) : List Event → List (Option Resp) × World E
  | [] => ([], w)
  | e :: es =>
    let p := w.event e
    let q := p.2.run es
    (p.1 :: q.1, q.2)

theorem run_append (w : World E) (h g : List Event) :
    w.run (h ++ g) = ((w.run h).1 ++ ((w.run h).2.run g).1, ((w.run h).2.run g).2) := by
  induction h generalizing w with
  | nil => simp [run]
  | cons e es ih => simp [run, ih]

end World

def Abs.event (a : Abs) : Event → Bool → Option Resp × Abs
  | .op o, _ => (some (a.step o).1, (a.step o).2)
  | .crash o _ _, applied => (none, if applied then (a.step o).2 else a)
  | .restart, _ => (none, a)

def Abs.run (a : Abs) : List (Event × Bool) → List (Option Resp) × Abs
  | [] => ([], a)
  | (e, b) :: es =>
    let p := a.event e b
    let q := p.2.run es
    (p.1 :: q.1, q.2)

theorem Abs.run_append (a : Abs) (h g : List (Event × Bool)) :
    a.run (h ++ g) = ((a.run h).1 ++ ((a.run h).2.run g).1, ((a.run h).2.run g).2) := by
  induction h generalizing a with
  | nil => simp [Abs.run]
  | cons e es ih => simp [Abs.run, ih]

def resps (E : Engine) (h : List Event) : List (Option Resp) := ((World.fresh E).run h).1
def finalWorld (E : Engine) (h : List Event) : World E := ((World.fresh E).run h).2

def Matches (E : Engine) (h : List Event) (res : List Bool) : Prop :=
  res.length = h.length ∧ resps E h = (Abs.init.run (h.zip res)).1

instance (E : Engine) (h : List Event) (res : List Bool) : Decidable (Matches E h res) := by
  unfold Matches; infer_instance

def Event.isCrash : Event → Bool
  | .crash .. => true
  | _ => false

def NoCrash (h : List Event) : Prop := h.all (fun e => !e.isCrash) = true

instance (h : List Event) : Decidable (NoCrash h) := by
  unfold NoCrash; infer_instance
def crashCount (h : List Event) : Nat := (h.filter Event.isCrash).length

def Admissible (a : Abs) : Entry → Prop
  | .txn s t => a.horizon < s ∧ a.log[s - 1]? = some t
  | .image s kvs =>
    (s ∈ a.pins ∨ a.horizon ≤ s) ∧ s ≤ a.log.length ∧ keysDistinct (kvs.map (·.1)) = true ∧
    ∀ k ∈ kvs.map (·.1) ++ (materialize (a.log.take s)).map (·.1),
      lookup kvs k = lookup (materialize (a.log.take s)) k
  | .receipt r => r ∈ receipts a.log
  | .pin s => s ∈ a.pins
  | .horizon h => h = a.horizon

instance (a : Abs) (e : Entry) : Decidable (Admissible a e) := by
  cases e <;> unfold Admissible <;> infer_instance

def SlotAdmissible (a : Abs) : Slot → Prop
  | .ok e => Admissible a e
  | .bad => True

instance (a : Abs) (s : Slot) : Decidable (SlotAdmissible a s) := by
  cases s <;> unfold SlotAdmissible <;> infer_instance

def Faithful (d : Disk) (a : Abs) : Prop := ∀ f : FileId, ∀ s ∈ d f, SlotAdmissible a s

instance (d : Disk) (a : Abs) : Decidable (Faithful d a) := by
  unfold Faithful; infer_instance

end Aegis.Spec
