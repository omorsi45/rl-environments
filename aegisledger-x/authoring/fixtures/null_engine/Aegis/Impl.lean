import Aegis.Spec

/-! Null engine fixture for the grader tests. It boots on any disk, keeps no state, writes
nothing and answers every operation with `rejected`. It is pure and well-formed (every audit
gate holds), it proves none of the obligations and it fails the behavioral suite. It is not a
reference engine. -/

namespace Aegis.Impl

def engine : Aegis.Spec.Engine where
  Mem := Unit
  recover _ := some ((), [])
  step _ _ _ := (.rejected, [], ())

end Aegis.Impl
