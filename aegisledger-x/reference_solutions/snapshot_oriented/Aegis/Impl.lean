import Aegis.Impl.Snapshot.Engine

/-! Engine B, the snapshot-oriented storage engine: the engine the CLI runs and the proofs are
about. The code is in `Aegis/Impl/Snapshot/` (layout and memory in `Mem`, operations in `Ops`,
recovery in `Recover`). -/

namespace Aegis.Impl

def engine : Aegis.Spec.Engine := Snapshot.engine

end Aegis.Impl
