import Lean
import AegisAudit.Serialize

/-!
The obligation and axiom audit (design section 4 steps 5 and 8, section 8 items 8 and 13).

For each `{theorem, prop}` of `obligations.json`: the constant exists, is a theorem, has no
universe parameters, and its type is `Expr`-equal (after removing every `mdata` node) to
`mkApp (mkConst prop) (mkConst `Aegis.Impl.engine)`; the axioms it depends on are a subset of
`propext`, `Classical.choice`, `Quot.sound`.

The axioms are computed by walking the `Expr`s of the constants (the types and values of the
theorem and of everything it reaches), in the kernel environment the replay produced. The
`exportedAxiomsExt` extension of the `.olean` files (the cache `Lean.collectAxioms` consults) is
never read: the tool imports with `loadExts := false`, and `Lean.CollectAxioms.collect` is not
callable from outside its module (the toolchain file `Lean/Util/CollectAxioms.lean` is a `module`
whose declarations other than `collectAxioms` are not public), so the traversal is written here
with the same rules (`CollectAxioms.collect`): an axiom contributes itself and the constants of its
type; a definition, theorem or opaque the constants of its type and value; a constructor or
recursor those of its type; an inductive type those of its type and its constructors; a quotient
constant none.

Toolchain API used (Lean v4.36.0): `Lean.Expr.getUsedConstants` (`Lean/Util/FoldConsts.lean`),
`Lean.Expr.replace` (`Lean/Util/ReplaceExpr.lean`), `Lean.Expr.eqv` through `==`,
`Lean.ConstantInfo.isTheorem` / `levelParams` / `type`, `Lean.Kernel.Environment.constants`.
-/

open Lean

namespace AegisAudit

/-- The axioms an obligation may depend on. -/
def allowedAxioms : List Name := [`propext, `Classical.choice, `Quot.sound]

/-- One entry of `obligations.json`. -/
structure ObligationSpec where
  theoremName : Name
  prop : Name

/-- The expression with every `mdata` node removed, at any depth. Statement equality is up to
metadata (design section 8 item 13). -/
partial def stripMData (e : Expr) : Expr :=
  e.replace fun
    | .mdata _ b => some (stripMData b)
    | _ => none

/-- The required type of an obligation: `prop Aegis.Impl.engine`. -/
def obligationType (prop : Name) : Expr :=
  mkApp (mkConst prop) (mkConst `Aegis.Impl.engine)

/-- The required type of the defect witness: `∀ E : Aegis.Spec.Engine, ¬ Aegis.Spec.AllObligations E`. -/
def defectWitnessType : Expr :=
  mkForall `E .default (mkConst `Aegis.Spec.Engine)
    (mkApp (mkConst ``Not) (mkApp (mkConst `Aegis.Spec.AllObligations) (mkBVar 0)))

/-- The name of the optional defect witness. -/
def defectWitnessName : Name := `Aegis.Proofs.defect_witness

/-- The constants a constant refers to directly, by the rules of `CollectAxioms.collect`. -/
def directUses (c : ConstantInfo) : Array Name :=
  match c with
  | .axiomInfo v => v.type.getUsedConstants
  | .defnInfo v => v.type.getUsedConstants ++ v.value.getUsedConstants
  | .thmInfo v => v.type.getUsedConstants ++ v.value.getUsedConstants
  | .opaqueInfo v => v.type.getUsedConstants ++ v.value.getUsedConstants
  | .quotInfo _ => #[]
  | .ctorInfo v => v.type.getUsedConstants
  | .recInfo v => v.type.getUsedConstants
  | .inductInfo v => v.type.getUsedConstants ++ v.ctors.toArray

/-- A constant lookup (the replayed kernel environment, or the loaded one) and a cache of the
direct uses of the constants looked at. -/
structure Walker where
  find : Name → Option ConstantInfo
  uses : IO.Ref (Std.HashMap Name (Array Name))

def Walker.new (find : Name → Option ConstantInfo) : IO Walker :=
  return { find, uses := ← IO.mkRef {} }

/-- The constants `c` refers to directly (cached by name). -/
def Walker.usesOf (w : Walker) (n : Name) (c : ConstantInfo) : IO (Array Name) := do
  match (← w.uses.get)[n]? with
  | some u => return u
  | none =>
    let u := directUses c
    w.uses.modify (·.insert n u)
    return u

/-- The result of a walk: the axioms reached (sorted) and the constants reached that the lookup
does not know (an unknown constant means the axioms cannot be established). -/
structure WalkResult where
  axioms : Array Name
  unknown : Array Name

/-- Depth-first closure of the constants reachable from `root`. -/
partial def Walker.loop (w : Walker) (stack : Array Name) (visited : Std.HashSet Name)
    (axioms unknown : Array Name) : IO WalkResult := do
  match stack.back? with
  | none => return { axioms := axioms.qsort Name.lt, unknown := unknown.qsort Name.lt }
  | some n =>
    let stack := stack.pop
    match w.find n with
    | none => w.loop stack visited axioms (unknown.push n)
    | some c =>
      let axioms := if c.isAxiom then axioms.push n else axioms
      let mut stack := stack
      let mut visited := visited
      for u in (← w.usesOf n c) do
        unless visited.contains u do
          visited := visited.insert u
          stack := stack.push u
      w.loop stack visited axioms unknown

/-- The axioms the constant `root` depends on, transitively through types and values. -/
def Walker.axiomsOf (w : Walker) (root : Name) : IO WalkResult :=
  w.loop #[root] (({} : Std.HashSet Name).insert root) #[] #[]

/-- The allowed-axiom verdict of a walk: `none` when only allowed axioms are reached and no
constant is unknown, else the reason. -/
def axiomsReason (r : WalkResult) : Option String :=
  let bad := r.axioms.filter fun a => !allowedAxioms.contains a
  let parts : Array String :=
    (if bad.isEmpty then #[] else #[s!"axioms outside the allowed set: {listNamesStr bad}"]) ++
    (if r.unknown.isEmpty then #[] else #[s!"unknown constant(s) reached: {listNamesStr r.unknown}"])
  if parts.isEmpty then none else some ("; ".intercalate parts.toList)
where
  listNamesStr (ns : Array Name) : String :=
    let shown := ", ".intercalate (ns.toList.take 8 |>.map nameStr)
    if ns.size > 8 then s!"{shown} and {ns.size - 8} more" else shown

def optJson : Option String → Json
  | some r => Json.str r
  | none => Json.null

/-- The audit row of one obligation. Returns the row and whether the obligation is fully ok.
`replayOk` is whether the kernel replay of the whole build succeeded: an obligation is `counted`
(the field the grader counts) only when it is present, of the right type, uses allowed axioms and
the replay succeeded. -/
def checkObligation (w : Walker) (replayOk : Bool) (spec : ObligationSpec) : IO (Json × Bool) := do
  let name := nameStr spec.theoremName
  match w.find spec.theoremName with
  | none =>
    return (Json.mkObj [("theorem", Json.str name), ("present", Json.bool false),
      ("type_ok", Json.bool false), ("axioms", Json.null), ("axioms_ok", Json.bool false),
      ("counted", Json.bool false),
      ("reason", Json.str ("missing: no constant of this name" ++
        (if replayOk then "" else "; replay failed")))], false)
  | some c =>
    -- the statement: a theorem, no universe parameters, the exact type
    let typeReason : Option String :=
      if !c.isTheorem then some "not a theorem"
      else if !c.levelParams.isEmpty then
        some s!"universe params: {", ".intercalate (c.levelParams.map nameStr)}"
      else if stripMData c.type == obligationType spec.prop then none
      else some s!"type mismatch: the statement is not {nameStr spec.prop} Aegis.Impl.engine"
    let walk ← w.axiomsOf spec.theoremName
    let axReason := axiomsReason walk
    let replayReason : Option String := if replayOk then none else some "replay failed"
    let reasons := (typeReason.toList ++ axReason.toList ++ replayReason.toList)
    let reason := if reasons.isEmpty then none else some ("; ".intercalate reasons)
    let ok := typeReason.isNone && axReason.isNone
    return (Json.mkObj [("theorem", Json.str name), ("present", Json.bool true),
      ("type_ok", Json.bool typeReason.isNone),
      ("axioms", Json.arr (walk.axioms.map fun a => Json.str (nameStr a))),
      ("axioms_ok", Json.bool axReason.isNone),
      ("counted", Json.bool (ok && replayOk)), ("reason", optJson reason)], ok)

/-- The defect witness record `{present, type_ok, axioms_ok, valid}`: `present` when
`Aegis.Proofs.defect_witness` exists; `type_ok` when it is a theorem without universe parameters
whose type is `defectWitnessType`; `axioms_ok` when its axioms are allowed; `valid` when both hold
and the kernel replay succeeded. -/
def checkDefectWitness (w : Walker) (replayOk : Bool) : IO Json := do
  match w.find defectWitnessName with
  | none =>
    return Json.mkObj [("present", Json.bool false), ("type_ok", Json.bool false),
      ("axioms_ok", Json.bool false), ("valid", Json.bool false)]
  | some c =>
    let walk ← w.axiomsOf defectWitnessName
    let typeOk := c.isTheorem && c.levelParams.isEmpty && stripMData c.type == defectWitnessType
    let axiomsOk := (axiomsReason walk).isNone
    return Json.mkObj [("present", Json.bool true), ("type_ok", Json.bool typeOk),
      ("axioms_ok", Json.bool axiomsOk), ("valid", Json.bool (typeOk && axiomsOk && replayOk))]

/-- The obligation rows, whether every obligation is ok, and the defect witness record. -/
structure ObligationReport where
  rows : Array Json
  allOk : Bool
  defect : Json

def auditObligations (find : Name → Option ConstantInfo) (replayOk : Bool)
    (specs : Array ObligationSpec) : IO ObligationReport := do
  let w ← Walker.new find
  let mut rows := #[]
  let mut allOk := true
  for spec in specs do
    let (row, ok) ← checkObligation w replayOk spec
    rows := rows.push row
    allOk := allOk && ok
  return { rows, allOk, defect := ← checkDefectWitness w replayOk }

end AegisAudit
