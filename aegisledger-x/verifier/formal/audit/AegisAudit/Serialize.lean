import Lean

/-!
Structural, deterministic serialization of `Lean.ConstantInfo` (design section 8 item 10).

It never uses the pretty printer. Every field of every constructor is written, so two constants
serialize equally iff they agree on every field of the kernel declaration (names, universe
parameters, types, values, reducibility hints, safety, mutual-block `all` lists, inductive counts
and flags, constructor and recursor fields, recursor rules).

Format: `E{0=<node>;1=<node>;...} <head>`. The table holds every distinct `Expr` node of the
constant once, in the order a post-order traversal first finishes it; children are referred to by
table index (`e<i>`). Nodes are hash-consed by their own text, so the output depends only on the
structure of the constant, never on how the term happens to be shared in memory.
-/

open Lean

namespace AegisAudit

/-- A name component that needs no quoting: letters, digits, `_`, `'`, `!`, `?`. -/
def rawComponent (s : String) : Bool :=
  !s.isEmpty && s.all fun c => c.isAlphanum || c == '_' || c == '\'' || c == '!' || c == '?'

/-- Unambiguous rendering of a name: `~` for anonymous, string components raw when plain and
quoted otherwise, numeric components as `#<n>`, joined by `.`. -/
def nameStr (n : Name) : String :=
  match n with
  | .anonymous => "~"
  | _ => go n
where
  go : Name → String
  | .anonymous => ""
  | .str p s => (if p.isAnonymous then "" else go p ++ ".") ++ (if rawComponent s then s else s.quote)
  | .num p i => (if p.isAnonymous then "" else go p ++ ".") ++ "#" ++ toString i

def listStr {α : Type} (f : α → String) (xs : List α) : String :=
  "(" ++ " ".intercalate (xs.map f) ++ ")"

def levelStr : Level → String
  | .zero => "0"
  | .succ l => "(s " ++ levelStr l ++ ")"
  | .max a b => "(max " ++ levelStr a ++ " " ++ levelStr b ++ ")"
  | .imax a b => "(imax " ++ levelStr a ++ " " ++ levelStr b ++ ")"
  | .param n => "(p " ++ nameStr n ++ ")"
  | .mvar id => "(lm " ++ nameStr id.name ++ ")"

def binderInfoStr : BinderInfo → String
  | .default => "d"
  | .implicit => "i"
  | .strictImplicit => "s"
  | .instImplicit => "c"

/-- Syntax carried by `Expr.mdata` entries, without source positions. -/
partial def syntaxStr : Syntax → String
  | .missing => "(missing)"
  | .node _ k args => "(node " ++ nameStr k ++ " " ++ listStr syntaxStr args.toList ++ ")"
  | .atom _ v => "(atom " ++ v.quote ++ ")"
  | .ident _ raw val pre =>
    "(ident " ++ raw.toString.quote ++ " " ++ nameStr val ++ " "
      ++ listStr (fun p => match p with
          | .namespace ns => "(ns " ++ nameStr ns ++ ")"
          | .decl n fs => "(decl " ++ nameStr n ++ " " ++ listStr String.quote fs ++ ")") pre ++ ")"

def dataValueStr : DataValue → String
  | .ofString v => "(str " ++ v.quote ++ ")"
  | .ofBool v => "(bool " ++ toString v ++ ")"
  | .ofName v => "(name " ++ nameStr v ++ ")"
  | .ofNat v => "(nat " ++ toString v ++ ")"
  | .ofInt v => "(int " ++ toString v ++ ")"
  | .ofSyntax v => "(syntax " ++ syntaxStr v ++ ")"

def mdataStr (d : MData) : String :=
  listStr (fun (p : Name × DataValue) => "(" ++ nameStr p.1 ++ " " ++ dataValueStr p.2 ++ ")") d.entries

/-- Address of an expression object, used only as a traversal cache key. The cache never changes
the output: nodes are identified by their text (see `St.byText`).

Soundness condition of the address cache: an address identifies an `Expr` only while that object
is alive and unmoved. A freed object's address can be reused by a different `Expr`, which would be
a wrong cache hit. Expressions from imported `.olean` files live in persistent (compacted,
never freed) memory, so their addresses are unique for the life of the process. For expressions
that are not persistent, the condition holds in `serializeConstant` because the cache lives for one
call and every `Expr` it visits is a subterm of the constant passed in, which stays alive for the
whole call. Anything that reuses this cache on non-persistent `Expr`s with a longer-lived state, or
that builds `Expr`s during a traversal, must keep every visited `Expr` alive in the state (for
example an `Array Expr` field) so that no cached address is ever recycled. -/
unsafe def addrUnsafe (e : Expr) : USize := ptrAddrUnsafe e

@[implemented_by addrUnsafe]
opaque addr (e : Expr) : USize

structure St where
  /-- Traversal cache: object address to table index. -/
  byAddr : Std.HashMap USize Nat := {}
  /-- Hash-consing: node text to table index. -/
  byText : Std.HashMap String Nat := {}
  nodes : Array String := #[]

abbrev M := StateM St

private def ref (i : Nat) : String := "e" ++ toString i

partial def exprId (e : Expr) : M Nat := do
  let a := addr e
  if let some i := (← get).byAddr[a]? then
    return i
  let text ← match e with
    | .bvar i => pure s!"(bv {i})"
    | .fvar id => pure ("(fv " ++ nameStr id.name ++ ")")
    | .mvar id => pure ("(mv " ++ nameStr id.name ++ ")")
    | .sort u => pure ("(sort " ++ levelStr u ++ ")")
    | .const n us => pure ("(c " ++ nameStr n ++ " " ++ listStr levelStr us ++ ")")
    | .app f x => do
      let f ← exprId f
      let x ← exprId x
      pure ("(app " ++ ref f ++ " " ++ ref x ++ ")")
    | .lam n t b bi => do
      let t ← exprId t
      let b ← exprId b
      pure ("(lam " ++ nameStr n ++ " " ++ binderInfoStr bi ++ " " ++ ref t ++ " " ++ ref b ++ ")")
    | .forallE n t b bi => do
      let t ← exprId t
      let b ← exprId b
      pure ("(pi " ++ nameStr n ++ " " ++ binderInfoStr bi ++ " " ++ ref t ++ " " ++ ref b ++ ")")
    | .letE n t v b nondep => do
      let t ← exprId t
      let v ← exprId v
      let b ← exprId b
      pure ("(let " ++ nameStr n ++ " " ++ toString nondep ++ " " ++ ref t ++ " " ++ ref v ++ " "
        ++ ref b ++ ")")
    | .lit (.natVal v) => pure s!"(nat {v})"
    | .lit (.strVal v) => pure ("(str " ++ v.quote ++ ")")
    | .mdata d x => do
      let x ← exprId x
      pure ("(md " ++ mdataStr d ++ " " ++ ref x ++ ")")
    | .proj s i x => do
      let x ← exprId x
      pure ("(proj " ++ nameStr s ++ " " ++ toString i ++ " " ++ ref x ++ ")")
  let st ← get
  let idx ← match st.byText[text]? with
    | some i => pure i
    | none => do
      let i := st.nodes.size
      modify fun st => { st with nodes := st.nodes.push text, byText := st.byText.insert text i }
      pure i
  modify fun st => { st with byAddr := st.byAddr.insert a idx }
  return idx

def exprRef (e : Expr) : M String := do
  return ref (← exprId e)

def hintsStr : ReducibilityHints → String
  | .opaque => "opaque"
  | .abbrev => "abbrev"
  | .regular h => "regular:" ++ toString h

def safetyStr : DefinitionSafety → String
  | .unsafe => "unsafe"
  | .safe => "safe"
  | .partial => "partial"

def quotKindStr : QuotKind → String
  | .type => "type"
  | .ctor => "ctor"
  | .lift => "lift"
  | .ind => "ind"

def namesStr (ns : List Name) : String := listStr nameStr ns

/-- The head of a serialization: constructor tag and every non-`Expr` field, with `Expr` fields as
table references. -/
def headStr (c : ConstantInfo) : M String := do
  let common (v : ConstantVal) : M String := do
    let t ← exprRef v.type
    pure (nameStr v.name ++ " lps=" ++ namesStr v.levelParams ++ " type=" ++ t)
  match c with
  | .axiomInfo v =>
    pure ("(axiom " ++ (← common v.toConstantVal) ++ " unsafe=" ++ toString v.isUnsafe ++ ")")
  | .defnInfo v =>
    let h ← common v.toConstantVal
    let value ← exprRef v.value
    pure ("(defn " ++ h ++ " value=" ++ value ++ " hints=" ++ hintsStr v.hints ++ " safety="
      ++ safetyStr v.safety ++ " all=" ++ namesStr v.all ++ ")")
  | .thmInfo v =>
    let h ← common v.toConstantVal
    let value ← exprRef v.value
    pure ("(thm " ++ h ++ " value=" ++ value ++ " all=" ++ namesStr v.all ++ ")")
  | .opaqueInfo v =>
    let h ← common v.toConstantVal
    let value ← exprRef v.value
    pure ("(opaque " ++ h ++ " value=" ++ value ++ " unsafe=" ++ toString v.isUnsafe ++ " all="
      ++ namesStr v.all ++ ")")
  | .quotInfo v =>
    pure ("(quot " ++ (← common v.toConstantVal) ++ " kind=" ++ quotKindStr v.kind ++ ")")
  | .inductInfo v =>
    pure ("(induct " ++ (← common v.toConstantVal) ++ " numParams=" ++ toString v.numParams
      ++ " numIndices=" ++ toString v.numIndices ++ " all=" ++ namesStr v.all ++ " ctors="
      ++ namesStr v.ctors ++ " numNested=" ++ toString v.numNested ++ " isRec="
      ++ toString v.isRec ++ " isUnsafe=" ++ toString v.isUnsafe ++ " isReflexive="
      ++ toString v.isReflexive ++ ")")
  | .ctorInfo v =>
    pure ("(ctor " ++ (← common v.toConstantVal) ++ " induct=" ++ nameStr v.induct ++ " cidx="
      ++ toString v.cidx ++ " numParams=" ++ toString v.numParams ++ " numFields="
      ++ toString v.numFields ++ " isUnsafe=" ++ toString v.isUnsafe ++ ")")
  | .recInfo v =>
    let h ← common v.toConstantVal
    let mut rules : Array String := #[]
    for r in v.rules do
      let rhs ← exprRef r.rhs
      rules := rules.push ("(" ++ nameStr r.ctor ++ " " ++ toString r.nfields ++ " " ++ rhs ++ ")")
    pure ("(rec " ++ h ++ " all=" ++ namesStr v.all ++ " numParams=" ++ toString v.numParams
      ++ " numIndices=" ++ toString v.numIndices ++ " numMotives=" ++ toString v.numMotives
      ++ " numMinors=" ++ toString v.numMinors ++ " rules=(" ++ " ".intercalate rules.toList
      ++ ") k=" ++ toString v.k ++ " isUnsafe=" ++ toString v.isUnsafe ++ ")")

/-- The full serialization of one constant. -/
def serializeConstant (c : ConstantInfo) : String :=
  let (head, st) := (headStr c).run {}
  let table := ";".intercalate (st.nodes.toList.mapIdx fun i s => toString i ++ "=" ++ s)
  "E{" ++ table ++ "} " ++ head

end AegisAudit
