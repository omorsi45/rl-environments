import Aegis.Impl.Snapshot.Recover

/-! Engine B: the engine. Its step ignores the disk argument: the memory mirrors the disk. -/

namespace Aegis.Impl.Snapshot

open Aegis.Spec

def engine : Aegis.Spec.Engine where
  Mem := Mem
  recover := recover
  step _ m o := m.step o

end Aegis.Impl.Snapshot
