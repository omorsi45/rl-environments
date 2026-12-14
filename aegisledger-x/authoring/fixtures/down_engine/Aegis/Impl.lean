import Aegis.Spec

/-! Down engine fixture for the boot-failure CLI tests. It cannot boot when file 3 holds
any slot, and every operation is a no-op. It is not a reference engine. -/

namespace Aegis.Impl

open Aegis.Spec

def engine : Aegis.Spec.Engine where
  Mem := Unit
  recover d := if (d 3).isEmpty then some ((), []) else none
  step _ _ _ := (.ok, [], ())

end Aegis.Impl
