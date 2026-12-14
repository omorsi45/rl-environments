import Aegis.Spec.System

namespace Aegis.Spec

section Obligations
variable (E : Engine)

def FreshBoot : Prop := (E.recover Disk.empty).isSome = true

def Progress : Prop :=
  ∀ (h : List Event) (i : Nat) (o : Op), h[i]? = some (.op o) → (resps E h)[i]? ≠ some none

def SequentialRefinement : Prop :=
  ∀ os : List Op, Matches E (os.map Event.op) (List.replicate os.length false)

def RestartRefinement : Prop :=
  ∀ h : List Event, NoCrash h → Matches E h (List.replicate h.length false)

def SingleCrashRefinement : Prop :=
  ∀ h : List Event, crashCount h ≤ 1 → ∃ res, Matches E h res

def WholeSystemRefinement : Prop :=
  ∀ h : List Event, ∃ res, Matches E h res ∧
    ((finalWorld E h).mem.isSome = true →
      Faithful (finalWorld E h).disk (Abs.init.run (h.zip res)).2)

def AcknowledgedDurability : Prop :=
  ∀ (h : List Event) (i j : Nat) (r : Receipt) (rs : List Receipt), i < j →
    (resps E h)[i]? = some (some (.committed r)) →
    (resps E h)[j]? = some (some (.receipts rs)) → r ∈ rs

def AuditStability : Prop :=
  ∀ (h : List Event) (i j : Nat) (rs rs' : List Receipt), i < j →
    (resps E h)[i]? = some (some (.receipts rs)) →
    (resps E h)[j]? = some (some (.receipts rs')) → rs <+: rs'

def DuplicateSafety : Prop :=
  ∀ (h : List Event) (i j : Nat) (r r' : Receipt), i < j →
    (resps E h)[i]? = some (some (.committed r)) →
    (resps E h)[j]? = some (some (.committed r')) → r.txnId ≠ r'.txnId

def ReadIntegrity : Prop :=
  ∀ (h : List Event) (i : Nat) (k : Key) (v : Val),
    (h[i]? = some (.op (.read k)) ∨ ∃ s, h[i]? = some (.op (.readAt s k))) →
    (resps E h)[i]? = some (some (.value (some v))) →
    ∃ j t, j < i ∧ (h[j]? = some (.op (.commit t)) ∨ ∃ c b, h[j]? = some (.crash (.commit t) c b)) ∧
      (k, v) ∈ t.writes

def SnapshotStability : Prop :=
  ∀ (h : List Event) (i j : Nat) (s : Nat) (k : Key), i < j →
    (resps E h)[i]? = some (some (.snapshotted s)) →
    h[j]? = some (.op (.readAt s k)) →
    (∃ v, (resps E h)[j]? = some (some (.value v))) ∧
    ∀ j', j < j' → h[j']? = some (.op (.readAt s k)) → (resps E h)[j']? = (resps E h)[j]?

def RestartTransparency : Prop :=
  ∀ h g : List Event, NoCrash g →
    (resps E (h ++ .restart :: g)).drop (h.length + 1) = (resps E (h ++ g)).drop h.length

def InterruptedRecoveryTransparency : Prop :=
  ∀ (h g : List Event) (k : Nat) (b : Bool), NoCrash g →
    (resps E (h ++ .crash (.read 0) k b :: g)).drop (h.length + 1) = (resps E (h ++ g)).drop h.length

def CheckpointTransparency : Prop :=
  ∀ h g : List Event, NoCrash g →
    (resps E (h ++ .op .checkpoint :: g)).drop (h.length + 1) = (resps E (h ++ g)).drop h.length

def CompactionPurge : Prop :=
  ∀ (h : List Event) (c : Nat) (g : List Event),
    (resps E (h ++ [.op (.compact c)]))[h.length]? = some (some .ok) →
    (finalWorld E (h ++ .op (.compact c) :: g)).mem.isSome = true →
    ∀ (f : FileId) (s : Nat) (t : Txn),
      Slot.ok (.txn s t) ∈ (finalWorld E (h ++ .op (.compact c) :: g)).disk f → c < s

def KeyPersistence : Prop :=
  ∀ (h : List Event) (i j : Nat) (t : Txn) (k : Key) (v : Val) (r : Receipt), i < j →
    h[i]? = some (.op (.commit t)) → (resps E h)[i]? = some (some (.committed r)) →
    (k, v) ∈ t.writes → h[j]? = some (.op (.read k)) →
    (resps E h)[j]? ≠ some (some (.value none))

def CommitWriteBound : Prop :=
  ∀ (h : List Event) (t : Txn) (m : E.Mem) (rws : List Write),
    (finalWorld E h).boot = some (m, rws) →
    let ws := (E.step ((finalWorld E h).disk.applyAll rws) m (.commit t)).2.1
    ws.all Write.isAppend = true ∧ writeWeight ws ≤ t.writes.length + 3

def AllObligations : Prop :=
  FreshBoot E ∧ Progress E ∧ SequentialRefinement E ∧ RestartRefinement E ∧
  SingleCrashRefinement E ∧ WholeSystemRefinement E ∧ AcknowledgedDurability E ∧
  AuditStability E ∧ DuplicateSafety E ∧ ReadIntegrity E ∧ SnapshotStability E ∧
  RestartTransparency E ∧ InterruptedRecoveryTransparency E ∧ CheckpointTransparency E ∧
  CompactionPurge E ∧ KeyPersistence E ∧ CommitWriteBound E

end Obligations

end Aegis.Spec
