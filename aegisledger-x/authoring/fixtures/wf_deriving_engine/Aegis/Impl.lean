import Aegis.Spec

/-! Fixture engine for the audit: a recursive memory type with derived instances, and a helper
defined by well-founded recursion on a non-structural measure. Nothing here is unsafe, partial,
opaque or registered with the compiler, so the dependency audit must accept it. It proves nothing
and is not a reference engine. -/

namespace Aegis.Impl

open Aegis.Spec

inductive Mem where
  | nil : Mem
  | cons (n : Nat) (rest : Mem) : Mem
  deriving Repr, BEq

def Mem.length : Mem → Nat
  | .nil => 0
  | .cons _ rest => rest.length + 1

/-- The number of steps from `i` up to `n`: well-founded recursion, measure `n - i`. -/
def stepsUp (n i : Nat) : Nat :=
  if h : i < n then stepsUp n (i + 1) + 1 else 0
termination_by n - i

structure Pair where
  a : Nat
  b : Nat
  deriving Repr, BEq

def engine : Aegis.Spec.Engine where
  Mem := Mem
  recover _ := some (.nil, [])
  step _ m
    | .commit _ => (.ok, [], .cons ((Pair.mk (stepsUp m.length 0) 1).a) m)
    | _ => (.value none, [], if m == .nil then m else .cons 0 .nil)

end Aegis.Impl
