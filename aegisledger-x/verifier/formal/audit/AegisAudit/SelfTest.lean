import Lean
import AegisAudit.Serialize
import AegisAudit.Replay

/-!
Serializer self-test (`aegis-audit selftest`).

Every case is a pair of constants that differ in exactly one field. The serializer is injective on
the fields it claims to cover only if every pair serializes differently. A control pair (two
separately built, equal constants) must serialize equally, so the test cannot pass by
serializing everything differently.
-/

open Lean

namespace AegisAudit.SelfTest

private def nat : Expr := mkConst `Nat
private def x : Expr := mkConst `x

private def cvOf (name : Name := `T) (lps : List Name := [`u]) (type : Expr := nat) : ConstantVal :=
  { name := name, levelParams := lps, type := type }

private def defn (value : Expr) (type : Expr := nat) (hints : ReducibilityHints := .abbrev)
    (safety : DefinitionSafety := .safe) (all : List Name := [`T]) : ConstantInfo :=
  .defnInfo { toConstantVal := cvOf `T [`u] type, value := value, hints := hints, safety := safety,
              all := all }

private def thm (value : Expr) (all : List Name := [`T]) : ConstantInfo :=
  .thmInfo { toConstantVal := cvOf, value := value, all := all }

private def opaqueC (unsafe_ : Bool) (all : List Name := [`T]) : ConstantInfo :=
  .opaqueInfo { toConstantVal := cvOf, value := x, isUnsafe := unsafe_, all := all }

private def axiomC (unsafe_ : Bool) : ConstantInfo :=
  .axiomInfo { toConstantVal := cvOf, isUnsafe := unsafe_ }

private def quotC (k : QuotKind) : ConstantInfo :=
  .quotInfo { toConstantVal := cvOf, kind := k }

private def inductV : InductiveVal :=
  { toConstantVal := cvOf, numParams := 0, numIndices := 0, all := [`T], ctors := [`T.mk],
    numNested := 0, isRec := false, isUnsafe := false, isReflexive := false }

private def ctorV : ConstructorVal :=
  { toConstantVal := cvOf `T.mk, induct := `T, cidx := 0, numParams := 0, numFields := 0,
    isUnsafe := false }

private def recV : RecursorVal :=
  { toConstantVal := cvOf `T.rec, all := [`T], numParams := 0, numIndices := 0, numMotives := 1,
    numMinors := 1, rules := [{ ctor := `T.mk, nfields := 0, rhs := x }], k := false,
    isUnsafe := false }

private def md (key : Name) (v : DataValue) (body : Expr := x) : Expr :=
  .mdata ({ entries := [(key, v)] } : MData) body

/-- `(label, a, b)`: `a` and `b` differ in exactly the field named by the label. -/
private def differing : List (String × ConstantInfo × ConstantInfo) :=
  let lam (bi : BinderInfo) := defn (.lam `y nat (.bvar 0) bi)
  [ -- Expr fields
    ("binder info default/implicit", lam .default, lam .implicit),
    ("binder info default/strictImplicit", lam .default, lam .strictImplicit),
    ("binder info default/instImplicit", lam .default, lam .instImplicit),
    ("binder name", defn (.lam `y nat (.bvar 0) .default), defn (.lam `z nat (.bvar 0) .default)),
    ("lam/forallE", defn (.lam `y nat (.bvar 0) .default), defn (.forallE `y nat (.bvar 0) .default)),
    ("letE nondep", defn (.letE `y nat x (.bvar 0) false), defn (.letE `y nat x (.bvar 0) true)),
    ("letE value", defn (.letE `y nat x (.bvar 0) false),
      defn (.letE `y nat (mkConst `w) (.bvar 0) false)),
    ("natVal", defn (.lit (.natVal 1)), defn (.lit (.natVal 2))),
    ("natVal/strVal", defn (.lit (.natVal 1)), defn (.lit (.strVal "1"))),
    ("strVal", defn (.lit (.strVal "a")), defn (.lit (.strVal "b"))),
    ("mdata value", defn (md `k (.ofNat 1)), defn (md `k (.ofNat 2))),
    ("mdata key", defn (md `k (.ofNat 1)), defn (md `k2 (.ofNat 1))),
    ("mdata value kind", defn (md `k (.ofNat 1)), defn (md `k (.ofBool true))),
    ("mdata present/absent", defn (md `k (.ofNat 1)), defn x),
    ("mdata syntax", defn (md `k (.ofSyntax (.atom .none "a"))), defn (md `k (.ofSyntax (.atom .none "b")))),
    ("proj index", defn (.proj `S 0 x), defn (.proj `S 1 x)),
    ("proj structure", defn (.proj `S 0 x), defn (.proj `S2 0 x)),
    ("bvar index", defn (.bvar 0), defn (.bvar 1)),
    ("level succ/param", defn nat (type := .sort (.succ .zero)), defn nat (type := .sort (.param `u))),
    ("level param name", defn nat (type := .sort (.param `u)), defn nat (type := .sort (.param `v))),
    ("level max/imax", defn nat (type := .sort (.max .zero (.param `u))),
      defn nat (type := .sort (.imax .zero (.param `u)))),
    ("const levels", defn (.const `c [.zero]), defn (.const `c [.succ .zero])),
    ("app order", defn (.app x (mkConst `w)), defn (.app (mkConst `w) x)),
    -- ConstantVal fields
    ("name", defn x, .defnInfo { toConstantVal := cvOf `U, value := x, hints := .abbrev,
                                  safety := .safe, all := [`T] }),
    ("levelParams", defn x, .defnInfo { toConstantVal := cvOf `T [`v], value := x, hints := .abbrev,
                                         safety := .safe, all := [`T] }),
    ("type", defn x, defn x (type := mkConst `Int)),
    -- DefinitionVal fields
    ("hints abbrev/opaque", defn x (hints := .abbrev), defn x (hints := .opaque)),
    ("hints regular 1/2", defn x (hints := .regular 1), defn x (hints := .regular 2)),
    ("hints abbrev/regular", defn x (hints := .abbrev), defn x (hints := .regular 0)),
    ("safety safe/unsafe", defn x (safety := .safe), defn x (safety := .unsafe)),
    ("safety safe/partial", defn x (safety := .safe), defn x (safety := .partial)),
    ("defn all", defn x (all := [`T]), defn x (all := [`T, `U])),
    ("defn value", defn x, defn (mkConst `w)),
    -- TheoremVal, OpaqueVal, AxiomVal, QuotVal
    ("thm all", thm x [`T], thm x [`T, `U]),
    ("thm value", thm x, thm (mkConst `w)),
    ("thm/defn", thm x, defn x),
    ("opaque isUnsafe", opaqueC false, opaqueC true),
    ("opaque all", opaqueC false [`T], opaqueC false [`T, `U]),
    ("axiom isUnsafe", axiomC false, axiomC true),
    ("quot kind", quotC .lift, quotC .ind),
    -- InductiveVal
    ("induct numNested", .inductInfo inductV, .inductInfo { inductV with numNested := 1 }),
    ("induct numParams", .inductInfo inductV, .inductInfo { inductV with numParams := 1 }),
    ("induct numIndices", .inductInfo inductV, .inductInfo { inductV with numIndices := 1 }),
    ("induct isRec", .inductInfo inductV, .inductInfo { inductV with isRec := true }),
    ("induct isUnsafe", .inductInfo inductV, .inductInfo { inductV with isUnsafe := true }),
    ("induct isReflexive", .inductInfo inductV, .inductInfo { inductV with isReflexive := true }),
    ("induct ctors", .inductInfo inductV, .inductInfo { inductV with ctors := [`T.mk, `T.mk2] }),
    ("induct all", .inductInfo inductV, .inductInfo { inductV with all := [`T, `U] }),
    -- ConstructorVal
    ("ctor cidx", .ctorInfo ctorV, .ctorInfo { ctorV with cidx := 1 }),
    ("ctor numFields", .ctorInfo ctorV, .ctorInfo { ctorV with numFields := 1 }),
    ("ctor numParams", .ctorInfo ctorV, .ctorInfo { ctorV with numParams := 1 }),
    ("ctor isUnsafe", .ctorInfo ctorV, .ctorInfo { ctorV with isUnsafe := true }),
    ("ctor induct", .ctorInfo ctorV, .ctorInfo { ctorV with induct := `U }),
    -- RecursorVal
    ("rec k", .recInfo recV, .recInfo { recV with k := true }),
    ("rec numMotives", .recInfo recV, .recInfo { recV with numMotives := 2 }),
    ("rec numMinors", .recInfo recV, .recInfo { recV with numMinors := 2 }),
    ("rec numParams", .recInfo recV, .recInfo { recV with numParams := 1 }),
    ("rec numIndices", .recInfo recV, .recInfo { recV with numIndices := 1 }),
    ("rec isUnsafe", .recInfo recV, .recInfo { recV with isUnsafe := true }),
    ("rec all", .recInfo recV, .recInfo { recV with all := [`T, `U] }),
    ("rec rule nfields", .recInfo recV,
      .recInfo { recV with rules := [{ ctor := `T.mk, nfields := 1, rhs := x }] }),
    ("rec rule ctor", .recInfo recV,
      .recInfo { recV with rules := [{ ctor := `T.mk2, nfields := 0, rhs := x }] }),
    ("rec rule rhs", .recInfo recV,
      .recInfo { recV with rules := [{ ctor := `T.mk, nfields := 0, rhs := mkConst `w }] }),
    ("rec rules count", .recInfo recV,
      .recInfo { recV with rules := recV.rules ++ recV.rules }) ]

/-- Pairs that must serialize equally (the control: the test does not pass by differing always). -/
private def equal : List (String × ConstantInfo × ConstantInfo) :=
  [ ("equal defn", defn (.lam `y nat (.bvar 0) .default), defn (.lam `y nat (.bvar 0) .default)),
    ("equal inductive", .inductInfo inductV, .inductInfo { inductV with }),
    ("equal rec", .recInfo recV, .recInfo { recV with k := false }) ]

/-- Run every case; print one line per failure and a summary. 0 iff every case behaves. -/
def run : IO UInt32 := do
  let mut failures := 0
  for (label, a, b) in differing do
    if serializeConstant a == serializeConstant b then
      IO.eprintln s!"selftest FAIL: pair differing only in `{label}` serializes equally"
      failures := failures + 1
  for (label, a, b) in equal do
    if serializeConstant a != serializeConstant b then
      IO.eprintln s!"selftest FAIL: control pair `{label}` serializes differently"
      failures := failures + 1
  -- the replay error classes (a real kernel deep recursion is not reproducible in a fast test)
  let kinds : List (String × String) :=
    [ ("while replaying declaration 'X':\n(kernel) deep recursion detected, use `set_option maxRecDepth <num>` to increase the limit", "deep_recursion"),
      ("while replaying declaration 'X':\n(kernel) declaration type mismatch", "kernel"),
      ("(kernel) unknown constant 'Y'", "kernel"),
      ("the replay base holds module(s) that are neither toolchain nor trusted", "other"),
      ("the environment was not loaded", "other") ]
  for (msg, kind) in kinds do
    if classifyReplayError msg != kind then
      IO.eprintln s!"selftest FAIL: replay error kind of `{msg}` is {classifyReplayError msg}, expected {kind}"
      failures := failures + 1
  if failures == 0 then
    IO.println s!"selftest ok: {differing.length} differing pairs, {equal.length} equal pairs"
    return 0
  return 1

end AegisAudit.SelfTest
