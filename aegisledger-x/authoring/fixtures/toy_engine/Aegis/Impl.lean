import Aegis.Spec

/-! Toy engine fixture for the runtime and CLI tests. It is not a reference engine:
its recovery counts every slot of file 0 (bad ones included) and its operations are
whatever is easy to predict by hand. -/

namespace Aegis.Impl

open Aegis.Spec

def engine : Aegis.Spec.Engine where
  Mem := Nat
  recover d := some ((d 0).length, if (d 1).isEmpty then [] else [.replace 1 []])
  step _ m
    | .commit t => (.ok, [.append 0 (.txn (m + 1) t)], m + 1)
    | .checkpoint => (.ok, [.replace 1 [.pin m], .append 2 (.horizon m)], m)
    | _ => (.value (some m), [], m)

end Aegis.Impl
