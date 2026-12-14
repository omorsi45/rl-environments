import Lean
import AegisAudit.Env

/-!
The Lean-parser policy check (design section 9 item 1, layer (b)): every solver file is parsed with
Lean's own parser, against the parser state of the trusted reference build, before anything is
built. Nothing is elaborated and no solver module is imported, so no solver code runs.

Why the parse is the one the build will do: the parser state of a file is its imports' syntax plus
what earlier commands of the file change. The trusted modules import only `Init` and add no syntax
(checked here, `checkTrustedEnv`), and solver files cannot add syntax (every syntax-defining
command and parser attribute is a violation of this check), so every solver file starts from
`Init`'s parser state, the state this check starts from. Between commands the frontend changes the
parser's input in two ways: the options of the scope (`set_option`; of those the parser reads only
`doc.verso` and `doc.verso.module`, which are violations here, and
`internal.parseQuotWithCurrentStage`, which matters only inside quotations of parsers the solver
cannot define) and its scope (`Lean.Elab.Frontend` passes the current scope's
namespace and `open` declarations and an environment whose scoped extensions follow `open`,
`namespace`, `section` and `end`). This check keeps the same scope, the way the frontend does
(`Lean/Elab/BuiltinCommand.lean`, `Lean/Elab/Open.lean`):
* `namespace A.B`: one scope per component (header `A`, then `B`), the namespace registered, every
  scoped extension's scope pushed and the new namespace's scoped entries activated;
* `section` / `section A.B`: one scope (per component), pushed, nothing activated;
* `end` / `end A.B`: pops as many scopes, but only where the frontend does (a missing, wrong or
  extra name is an elaboration error that pops nothing, so the scope stays as it was);
* `open` (top level): the namespaces resolved as `elabOpenDecl` resolves them, in this environment;
  the simple, `scoped` and `hiding` forms activate their scoped entries, the simple and `hiding`
  forms add `open` declarations; an identifier that does not resolve stops the command where the
  elaborator throws (activations so far kept, no `open` declarations added). `open ... (a b)` and
  `renaming` add only declaration aliases, which no parser reads;
* `open ... in`, `set_option ... in` and the term and tactic forms are parsed by the parser itself
  (`withOpenDeclFnCore`), with the scope above; after the command the scope is as before (`in`
  expands to a section).

What the check cannot know: the build resolves `open X` against the namespaces of its own
environment, which also has the namespaces of the solver's declarations and of exactly the trusted
modules the file imports. Namespaces outside `Init` never carry scoped syntax, so the scoped syntax
an `open` activates can only differ when such a namespace changes which `Init` namespace `X`
resolves to. A namespace is *certain* when an `Init` module or an earlier `namespace` command of the
file registers it, *possible* when a trusted module registers it or a solver file of the run may
(every prefix of a declared name and of a name declared under a declaration, and every namespace a
`namespace` command enters: `solverNamespaces`), and absent otherwise. An `open` is a violation
(`scoped-syntax`) when the scoped syntax it leaves active could differ:
* its identifier resolves, walking out from the current namespace, to a namespace with scoped syntax
  (or a prefix of one) that a possible namespace nearer the current namespace could shadow (write
  `_root_.X`);
* in a top-level `open` of several names, a name that may not resolve (no certain namespace) comes
  before a name with scoped syntax (the elaborator stops at the first name that does not resolve),
  or the command adds the `open` declaration of a prefix of a scoped namespace (which an unresolved
  name drops);
* a top-level `open X hiding ...` of such a namespace whose resolution might not be unique, or
  whose hidden names might not resolve, in the build.

Rules (`kind` of a violation):
* `parse-error`: any message of the parser (no error recovery is accepted);
* `file`: the file is not valid UTF-8;
* `header`: a `module` or `prelude` header;
* `import`: an import of a module that is not under `Aegis` (by name components), or a `public`,
  `meta` or `all` import form;
* `command`: a command kind outside the allowlist (declarations, `namespace`, `section`, `end`,
  `open`, `variable`, `universe`, `set_option`, `attribute`, `mutual`, `deriving instance`, `in`,
  `omit`, `include`, `#check`, `#print` and its forms, module doc comments); `#exit` and a late
  `import` are reported too; a `namespace`, `section` or `end` on either side of `in`;
* `declaration`: a declaration kind outside `def`, `theorem`, `abbrev`, `instance`, `example`,
  `structure`, `class`, `inductive`, `class inductive` (so `axiom`, `opaque`, `coinductive`);
* `keyword`: the tokens `unsafe`, `partial`, `meta`, `native_decide`, `run_tac`, `by_elab`,
  `run_cmd`, `run_elab`, `run_meta` anywhere (modifiers, terms, tactics);
* `identifier`: an identifier whose last component starts with `unsafe`, or is `ofReduceBool`,
  `ofReduceNat`, `reduceBool`, `reduceNat` or `ptrAddrUnsafe`;
* `tactic`: `decide` with a `native` option (`decide +native`, `(native := true)`, a config);
* `option`: `set_option debug.*` and `set_option doc.verso*` (command, term and tactic forms);
* `attribute`: an attribute outside the design allowlist, or an argument other than a numeral,
  `←`, `<-`, `=`, `→`, `->`, `↓`, `high`, `mid`, `low`, `default`;
* `scoped-syntax`: an `open` whose effect on the parser this check cannot determine (above).

Toolchain API used (Lean v4.36.0), recorded here as the task requires:
* `Lean/Parser/Module.lean`: `Lean.Parser.parseHeader`, `Lean.Parser.parseCommand`,
  `Lean.Parser.ModuleParserState`, `Lean.Parser.isTerminalCommand` (`Command.exit`,
  `Command.import`, `Command.eoi`), `Lean.Parser.Module.header`, `Lean.Parser.Module.import`;
* `Lean/Parser/Types.lean`: `Lean.Parser.ParserModuleContext` (`env`, `options`, `currNamespace`,
  `openDecls`), and `Lean.Parser.mkInputContext` (`Lean/Parser/Extension.lean`);
* `Lean/Elab/Frontend.lean`: the frontend passes `{ env, options, currNamespace, openDecls }` of the
  current scope to `parseCommand` between commands, the state this check reproduces;
* `Lean/Elab/BuiltinCommand.lean`: `addScope` (`Environment.registerNamespace`, `pushScope`,
  `activateScoped` for a new namespace), `addScopes` (one scope per name component),
  `elabNamespace`, `elabSection`, `elabEnd` (its error cases: no scope, a missing name, too many
  components, `nameOfScopes` different from the name; then `popScopes`), `elabOpen`, `expandInCmd`
  (`cmd₁ in cmd₂` is `section cmd₁ cmd₂ end`);
* `Lean/Elab/Open.lean`: `elabOpenDecl` (simple: `resolveNamespace`, then for each result an
  `OpenDecl.simple` and `activateScoped`; `scoped`: `activateScoped` only; `hiding`:
  `resolveUniqueNamespace`, `activateScoped`, `resolveId` of each hidden name, `OpenDecl.simple ns
  ids`; only and renaming: `OpenDecl.explicit`);
* `Lean/ScopedEnvExtension.lean`: `Lean.scopedEnvExtensionsRef`, `ScopedEnvExtension.pushScope`,
  `ScopedEnvExtension.popScope`, `ScopedEnvExtension.activateScoped` (what `Lean.pushScope`,
  `Lean.popScope` and `Lean.activateScoped` apply to every scoped extension);
* `Lean/ResolveName.lean`: `ResolveName.resolveNamespace` (`resolveNamespaceUsingScope?`, which
  walks out from the current namespace and strips `_root_` at the root, then
  `resolveNamespaceUsingOpenDecls`), `ResolveName.resolveGlobalName`; `Lean.rootNamespace`
  (`Lean/Data/OpenDecl.lean`);
* `Lean/Namespace.lean`: `Environment.registerNamespace`, `Environment.isNamespace`; the extension
  `Lean.namespacesExt` is private, so the namespaces each module registers are read from
  `ModuleData.entries` under its user name (`Lean.privateToUserName`, `Lean/PrivateName.lean`);
  `Lean/AddDecl.lean`: `registerNamePrefixes` (a declaration registers the prefixes of its name);
* `Lean/Parser/Command.lean`: `Command.declaration` (`declModifiers` then one of `abbrev`,
  `definition`, `theorem`, `opaque`, `instance`, `axiom`, `example`, `inductive`, `coinductive`,
  `classInductive`, `structure`), `Command.declId`, `Command.in` (a trailing parser: `cmd in cmd`),
  `Command.mutual`, `Command.section` (`sectionHeader "section" (ident)?`), `Command.namespace`,
  `Command.end` (`"end" (identWithPartialTrailingDot)?`), `Command.open` with `openSimple`,
  `openScoped`, `openOnly`, `openHiding`, `openRenaming`, `Command.eraseAttr`;
* `Lean/Parser/Term.lean`: `Term.attrInstance` (`attrKind` then the attribute), `Term.unsafe`;
  `Lean/Parser/Attr.lean`: `Attr.simple` (an identifier and an optional priority or identifier);
* `Lean/Parser/Extension.lean`: `Lean.Parser.parserExtension` (a `ScopedEnvExtension`; its
  `scopedEntries.map` lists the namespaces with scoped syntax), `withOpenDeclFnCore` (the parser
  activates scoped syntax itself for `open ... in`: simple and `scoped` forms only),
  `internal.parseQuotWithCurrentStage`; `Lean/DocString/Parser.lean`: `Doc.Parser.ifVersoFn` (the
  `doc.verso` and `doc.verso.module` options, read at parse time by `Command.docComment`);
* `Lean/Environment.lean`: `Lean.importModules (loadExts := true)` runs the extensions' import
  functions (needed for the parser tables) and `[init]` declarations, which requires
  `Lean.enableInitializersExecution` (`Lean/ImportingFlag.lean`); the trusted environment has no
  `[init]` entries (checked first, with `loadExts := false`);
* `Lean.Syntax.topDown`, `Lean.Syntax.reprint`, `Lean.FileMap.toPosition`, `Lean.MessageLog.toList`.
-/

open Lean

namespace AegisAudit.Policy

/-- One finding: the file, the 1-based line, the rule and a short text. -/
structure Violation where
  file : String
  line : Nat
  kind : String
  text : String

def Violation.toJson (v : Violation) : Json :=
  Json.mkObj [("file", Json.str v.file), ("line", Json.num v.line), ("kind", Json.str v.kind),
    ("text", Json.str v.text)]

/-- Top-level command kinds a solver may use. -/
def allowedCommands : List SyntaxNodeKind := [
  ``Parser.Command.declaration, ``Parser.Command.namespace, ``Parser.Command.section,
  ``Parser.Command.end, ``Parser.Command.open, ``Parser.Command.variable,
  ``Parser.Command.universe, ``Parser.Command.set_option, ``Parser.Command.attribute,
  ``Parser.Command.mutual, ``Parser.Command.deriving, ``Parser.Command.in,
  ``Parser.Command.omit, ``Parser.Command.include, ``Parser.Command.check,
  ``Parser.Command.print, ``Parser.Command.printAxioms, ``Parser.Command.printEqns,
  ``Parser.Command.printSig, ``Parser.Command.moduleDoc]

/-- Declaration kinds (the second child of `Command.declaration`) a solver may use. -/
def allowedDeclarations : List SyntaxNodeKind := [
  ``Parser.Command.definition, ``Parser.Command.theorem, ``Parser.Command.abbrev,
  ``Parser.Command.instance, ``Parser.Command.example, ``Parser.Command.structure,
  ``Parser.Command.inductive, ``Parser.Command.classInductive]

/-- Tokens that are violations wherever they occur. -/
def bannedAtoms : List String :=
  ["unsafe", "partial", "meta", "native_decide", "run_tac", "by_elab", "run_cmd", "run_elab", "run_meta"]

/-- Identifiers (last component) that are violations. -/
def bannedIdents : List String := ["ofReduceBool", "ofReduceNat", "reduceBool", "reduceNat", "ptrAddrUnsafe"]

/-- The attribute allowlist (design section 8 item 3). -/
def allowedAttributes : List String := ["simp", "reducible", "irreducible", "semireducible", "inline",
  "specialize", "grind", "instance", "ext", "induction_eliminator", "cases_eliminator", "match_pattern",
  "elab_as_elim", "default_instance"]

/-- The tokens an allowed attribute may take as arguments (besides numerals). -/
def allowedAttributeArgs : List String := ["←", "<-", "=", "→", "->", "↓", "high", "mid", "low", "default"]

/-- The commands that open or close a scope. -/
def scopeCommands : List SyntaxNodeKind :=
  [``Parser.Command.namespace, ``Parser.Command.section, ``Parser.Command.end]

/-- The last component of a name as a string (`""` for a numeric or anonymous name). -/
def lastString (n : Name) : String :=
  match n.eraseMacroScopes with
  | .str _ s => s
  | _ => ""

/-- The atoms, identifiers and numeral nodes of a syntax tree, in order (a numeral is one leaf). -/
partial def leaves (stx : Syntax) : Array Syntax :=
  match stx with
  | .node _ k args =>
    if k == numLitKind then #[stx] else args.foldl (fun acc a => acc ++ leaves a) #[]
  | .atom .. => #[stx]
  | .ident .. => #[stx]
  | .missing => #[]

/-- Whether the tree holds an identifier whose last component is `s`. -/
def hasIdent (stx : Syntax) (s : String) : Bool :=
  (leaves stx).any fun l => l.isIdent && lastString l.getId == s

/-- Short, single-line text of a syntax tree. -/
def snippet (stx : Syntax) : String :=
  let text := (stx.reprint.getD (toString stx)).trimAscii.copy
  let text := text.replace "\n" " "
  if text.length > 80 then (text.take 80).copy ++ "..." else text

/-- `n` and all its non-anonymous prefixes added to the prefix-closed set `s`. -/
partial def insertPrefixes (s : NameSet) (n : Name) : NameSet :=
  if n.isAnonymous || s.contains n then s else insertPrefixes (s.insert n) n.getPrefix

/-- What the check knows about the namespaces of a build of a solver file. -/
structure Known where
  /-- registered by an `Init` module: in the build of every solver file -/
  initNs : NameSet := {}
  /-- registered by a trusted module (and not by `Init`): in a build whose file imports it -/
  trustedNs : NameSet := {}
  /-- every namespace a solver file of the run may register (prefix-closed over-approximation) -/
  solverNs : NameSet := {}
  /-- the namespaces with scoped parser entries -/
  scopedNs : NameSet := {}
  /-- the proper, non-anonymous prefixes of those (an `open` declaration of one of them lets a later
  `open` reach a scoped namespace under it) -/
  scopedPrefixes : NameSet := {}

/-- A namespace whose `open` or `open` declaration can change the parser. -/
def Known.relevant (k : Known) (n : Name) : Bool := k.scopedNs.contains n || k.scopedPrefixes.contains n

/-- One scope of the file, the parts of `Lean.Elab.Command.Scope` that reach the parser. -/
structure Scope where
  header : String := ""
  currNamespace : Name := .anonymous
  openDecls : List OpenDecl := []
  /-- an `open` declaration in effect was added by an `open` the check could not fully resolve (the
  build may hold namespaces in its `open` declarations that this scope lacks) -/
  opaqueOpens : Bool := false

/-- The per-file checker. -/
structure Ctx where
  file : String
  fileMap : FileMap
  known : Known

/-- The evolving state of one file. -/
structure FileState where
  env : Environment
  /-- innermost first; the last one is the file's base scope (never popped) -/
  scopes : List Scope := [{}]
  /-- namespaces registered by `namespace` commands of this file so far: certain from here on -/
  fileNs : NameSet := {}
  /-- every namespace this file may register (contribution to `Known.solverNs`) -/
  declared : NameSet := {}

def FileState.scope (s : FileState) : Scope := s.scopes.head?.getD {}

def Ctx.line (c : Ctx) (stx : Syntax) (fallback : Nat := 0) : Nat :=
  match stx.getPos? with
  | some pos => (c.fileMap.toPosition pos).line
  | none => fallback

def Ctx.mk' (c : Ctx) (stx : Syntax) (kind text : String) (fallback : Nat := 0) : Violation :=
  { file := c.file, line := c.line stx fallback, kind, text }

/-- The header: no `module`, no `prelude`, only plain imports of `Aegis.*` modules. -/
def checkHeader (c : Ctx) (header : Syntax) : Array Violation := Id.run do
  let mut out := #[]
  for s in header.topDown do
    match s with
    | .atom _ "module" => out := out.push (c.mk' s "header" "module system header `module`")
    | .atom _ "prelude" => out := out.push (c.mk' s "header" "`prelude`")
    | .atom _ v =>
      if v == "public" || v == "meta" || v == "all" then
        out := out.push (c.mk' s "import" s!"import form `{v}`")
    | .node _ k _ =>
      if k == ``Parser.Module.import then
        for l in leaves s do
          if l.isIdent then
            let m := l.getId.eraseMacroScopes
            unless m.getRoot == `Aegis && m.getNumParts ≥ 2 do
              out := out.push (c.mk' l "import" s!"import of {m}: only Aegis.* modules may be imported")
    | _ => pure ()
  return out

/-- The command kind check, through `in` and `mutual`. -/
partial def checkCommand (c : Ctx) (cmd : Syntax) : Array Violation :=
  let k := cmd.getKind
  if cmd.isMissing then #[]
  else if k == ``Parser.Command.in then
    let sides := #[cmd[0], cmd[2]].filterMap fun side =>
      if scopeCommands.contains side.getKind then
        some (c.mk' side "command" s!"`{snippet side}` with `in` leaves a scope open or closes one")
      else none
    sides ++ checkCommand c cmd[0] ++ checkCommand c cmd[2]
  else if k == ``Parser.Command.mutual then
    cmd[1].getArgs.foldl (fun acc s => acc ++ checkCommand c s) #[]
  else if k == ``Parser.Command.declaration then
    let d := cmd[1].getKind
    if allowedDeclarations.contains d then #[]
    else #[c.mk' cmd "declaration" s!"declaration kind {d}: {snippet cmd}"]
  else if allowedCommands.contains k then #[]
  else #[c.mk' cmd "command" s!"command {k}: {snippet cmd}"]

/-- An attribute instance: its name on the allowlist, its arguments allowed tokens or numerals. -/
def checkAttribute (c : Ctx) (inst : Syntax) : Array Violation := Id.run do
  let attr := inst[1]
  let ls := leaves attr
  let some first := ls[0]? | return #[c.mk' inst "attribute" s!"empty attribute: {snippet inst}"]
  let name := if first.isIdent then first.getId.eraseMacroScopes.toString (escape := false)
    else first.getAtomVal
  if !allowedAttributes.contains name then
    return #[c.mk' inst "attribute" s!"attribute {name} is not allowed"]
  let mut out := #[]
  for l in ls.extract 1 ls.size do
    let ok := l.isOfKind numLitKind || (l.isAtom && allowedAttributeArgs.contains l.getAtomVal)
    unless ok do
      out := out.push (c.mk' l "attribute" s!"argument {snippet l} of attribute {name} is not allowed" (c.line inst))
  return out

/-- Every node of a command: banned tokens, identifiers, native `decide`, debug options and
attributes. -/
def checkTree (c : Ctx) (cmd : Syntax) : Array Violation := Id.run do
  let mut out := #[]
  let at0 := c.line cmd
  for s in cmd.topDown do
    match s with
    | .atom _ v =>
      if bannedAtoms.contains v then out := out.push (c.mk' s "keyword" s!"`{v}`" at0)
    | .ident _ _ n _ =>
      let last := lastString n
      if last.startsWith "unsafe" || bannedIdents.contains last then
        out := out.push (c.mk' s "identifier" s!"identifier {n.eraseMacroScopes}" at0)
    | .node _ k _ =>
      if k == ``Parser.Tactic.decide && hasIdent s "native" then
        out := out.push (c.mk' s "tactic" s!"decide with the native option: {snippet s}" at0)
      if lastString k == "set_option" then
        match (leaves s).find? (·.isIdent) with
        | some opt =>
          let o := opt.getId.eraseMacroScopes
          if o.getRoot == `debug || Name.isPrefixOf `doc.verso o then
            out := out.push (c.mk' s "option" s!"set_option {o}" at0)
        | none => pure ()
      if k == ``Parser.Term.attrInstance then
        out := out ++ checkAttribute c s
      if k == ``Parser.Command.eraseAttr then
        let name := (s[1].getId.eraseMacroScopes).toString (escape := false)
        unless allowedAttributes.contains name do
          out := out.push (c.mk' s "attribute" s!"attribute {name} is not allowed" at0)
    | .missing => pure ()
  return out

/-! ### Names a solver file may register -/

/-- The full name a declaration with `declId` gets in namespace `curr` (`_root_` stripped). -/
def fullName (curr : Name) (declId : Syntax) : Name :=
  let id := declId[0].getId.eraseMacroScopes
  if id.getRoot == rootNamespace then id.replacePrefix rootNamespace .anonymous else curr ++ id

/-- Every namespace a command in namespace `curr` may register through its declarations: for each
declaration with a name `F`, `F` and its prefixes, and `F ++ x` for every identifier `x` in the
declaration (constructors, fields, `where` helpers and the names generated under `F`), with their
prefixes. A declaration without a name (an anonymous `instance`, `example`) registers only
generated names (`inst...`, `_example`) under `curr`, which never end in the components of a
namespace with scoped syntax, so they are left out. -/
def declaredNamespaces (curr : Name) (cmd : Syntax) (acc : NameSet) : NameSet := Id.run do
  let mut acc := acc
  for d in cmd.topDown do
    if d.isOfKind ``Parser.Command.declaration then
      if let some declId := d.find? (·.isOfKind ``Parser.Command.declId) then
        let f := fullName curr declId
        acc := insertPrefixes acc f
        for l in leaves d do
          if l.isIdent then
            acc := insertPrefixes acc (f ++ l.getId.eraseMacroScopes)
  return acc

/-! ### Namespace resolution, as `ResolveName.resolveNamespace` does it -/

/-- The candidates `resolveNamespaceUsingScope?` tries for `id` in namespace `curr`, in its order:
`curr ++ id`, then out through the enclosing namespaces, and `id` (with `_root_` stripped) at the
root. -/
def walkCandidates (curr id : Name) : List Name :=
  match curr with
  | .anonymous => [id.replacePrefix rootNamespace .anonymous]
  | .str p _ => (curr ++ id) :: walkCandidates p id
  | .num p _ => (curr ++ id) :: walkCandidates p id

/-- Certainly a namespace in the build at this point of the file. -/
def certain (c : Ctx) (st : FileState) (n : Name) : Bool := c.known.initNs.contains n || st.fileNs.contains n

/-- Possibly a namespace in the build, but not certainly. -/
def possible (c : Ctx) (st : FileState) (n : Name) : Bool :=
  !certain c st n && (c.known.trustedNs.contains n || c.known.solverNs.contains n)

/-- The (A) check: `id`, opened in namespace `curr`, resolves through the walk to a namespace with
scoped syntax (or a prefix of one) that a possible namespace nearer `curr` could shadow. -/
def shadowed (c : Ctx) (st : FileState) (curr id : Name) : Option String := Id.run do
  let cands := walkCandidates curr id
  let some k := cands.findIdx? (certain c st) | return none
  let hit := cands[k]!
  unless c.known.relevant hit do return none
  match (cands.take k).find? (possible c st) with
  | some shadow => some s!"open {id}: in the build it resolves to {hit}, a namespace with scoped syntax, \
      unless {shadow} is a namespace there (a solver or trusted namespace this check cannot rule out); \
      write `_root_.{id}` to open {hit}"
  | none => none

/-- `id` certainly resolves in the build: a certain walk candidate, or a certain namespace under an
`open` declaration of a prefix of a scoped namespace (which, by this check, the build has too). -/
def certainlyResolves (c : Ctx) (st : FileState) (curr : Name) (od : List OpenDecl) (id : Name) : Bool :=
  (walkCandidates curr id).any (certain c st) || od.any fun
    | .simple o exs => c.known.scopedPrefixes.contains o && !exs.contains id && certain c st (o ++ id)
    | _ => false

/-- The identifiers of an `openSimple` or `openScoped` node (what `withOpenDeclFnCore` reads). -/
def openIds (decl : Syntax) : Array Syntax :=
  if decl.isOfKind ``Parser.Command.openSimple then decl[0].getArgs
  else if decl.isOfKind ``Parser.Command.openScoped then decl[1].getArgs
  else #[]

/-- The (A) check on every `open` the parser itself resolves: the simple and `scoped` forms of
`open ... in` and of the term and tactic `open` (`withOpenDeclFnCore`) anywhere in a command that
is not itself a top-level `open` (`checkTopOpen` checks that one). -/
def checkParserOpens (c : Ctx) (st : FileState) (cmd : Syntax) : Array Violation := Id.run do
  let curr := st.scope.currNamespace
  let mut out := #[]
  for s in cmd.topDown do
    for idStx in openIds s do
      if let some why := shadowed c st curr idStx.getId.eraseMacroScopes then
        out := out.push (c.mk' idStx "scoped-syntax" why (c.line cmd))
  return out

/-- The constant `n` is defined by an `Init` module (so it is in every build). -/
def initConstant (env : Environment) (n : Name) : Bool :=
  match env.getModuleIdxFor? n with
  | some idx => moduleUnder `Init (env.header.moduleNames[idx.toNat]?.getD .anonymous)
  | none => false

/-- The checks of a top-level `open` declaration `decl` (the (A) check on each identifier, the
several-names and the `hiding` rules). -/
def checkTopOpen (c : Ctx) (st : FileState) (decl : Syntax) (at0 : Nat) : Array Violation := Id.run do
  let sc := st.scope
  let curr := sc.currNamespace
  let env := st.env
  let mut out := #[]
  let isSimple := decl.isOfKind ``Parser.Command.openSimple
  if isSimple || decl.isOfKind ``Parser.Command.openScoped then
    let ids := (openIds decl).map (·.getId.eraseMacroScopes)
    let mut od := sc.openDecls
    -- (A), and what each name resolves to here (the open declarations grow as `elabOpenDecl` adds them)
    let mut firstUncertain : Option Nat := none
    let mut activates : Array Bool := #[]
    let mut addsPrefix := false
    for i in [0:ids.size] do
      let id := ids[i]!
      if let some why := shadowed c st curr id then
        out := out.push { file := c.file, line := at0, kind := "scoped-syntax", text := why }
      if firstUncertain.isNone && !certainlyResolves c st curr od id then
        firstUncertain := some i
      let resolved := ResolveName.resolveNamespace env curr od id
      activates := activates.push (resolved.any c.known.scopedNs.contains)
      if isSimple then
        addsPrefix := addsPrefix || resolved.any c.known.scopedPrefixes.contains
        od := resolved.foldl (fun od ns => .simple ns [] :: od) od
    if let some i := firstUncertain then
      let later := (activates.extract (i + 1) activates.size).any (fun b => b)
      if later || addsPrefix then
        let names := " ".intercalate (ids.toList.map toString)
        let first := ids[i]!
        let text := s!"open {names}: {first} may not resolve in the build, which stops it before \
          the scoped syntax of the names after it (or drops the open declarations it adds); open \
          the namespace with scoped syntax in an open of its own"
        out := out.push { file := c.file, line := at0, kind := "scoped-syntax", text }
  else if decl.isOfKind ``Parser.Command.openHiding then
    let id := decl[0].getId.eraseMacroScopes
    let resolved := ResolveName.resolveNamespace env curr sc.openDecls id
    if resolved.any c.known.relevant then
      let fail (why : String) : Violation :=
        { file := c.file, line := at0, kind := "scoped-syntax",
          text := s!"open {id} hiding: {why}; write `open {id}` and qualify the hidden names" }
      if let some why := shadowed c st curr id then
        out := out.push { file := c.file, line := at0, kind := "scoped-syntax", text := why }
      else if resolved.length != 1 || sc.opaqueOpens then
        out := out.push (fail "whether the namespace resolves uniquely in the build cannot be told")
      else if (sc.openDecls.any fun
          | .simple o exs => !exs.contains id && (possible c st (o ++ id) || certain c st (o ++ id))
          | _ => false) then
        out := out.push (fail "an open declaration may make the namespace ambiguous in the build")
      else if c.known.scopedPrefixes.contains resolved[0]! then
        let hidden := decl[2].getArgs.map (·.getId.eraseMacroScopes)
        if hidden.any (fun a => !initConstant env (resolved[0]! ++ a)) then
          out := out.push (fail "a hidden name may not resolve in the build")
  return out

/-! ### The scope, as the frontend keeps it -/

/-- The scoped environment extensions (what `Lean.pushScope`, `Lean.popScope` and
`Lean.activateScoped` iterate over). -/
abbrev ScopedExts := Array (ScopedEnvExtension EnvExtensionEntry EnvExtensionEntry EnvExtensionState)

def pushExtScopes (exts : ScopedExts) (env : Environment) : Environment :=
  exts.foldl (fun env ext => ext.pushScope env) env

def popExtScopes (exts : ScopedExts) (env : Environment) : Environment :=
  exts.foldl (fun env ext => ext.popScope env) env

def activateAll (exts : ScopedExts) (env : Environment) (ns : Name) : Environment :=
  exts.foldl (fun env ext => ext.activateScoped env ns) env

/-- `addScope`: a new innermost scope; for a new namespace also registered and activated. -/
def addScope (exts : ScopedExts) (st : FileState) (isNewNamespace : Bool) (header : String)
    (newNamespace : Name) : FileState :=
  let env := pushExtScopes exts (st.env.registerNamespace newNamespace)
  let env := if isNewNamespace then activateAll exts env newNamespace else env
  { st with env, scopes := { st.scope with header, currNamespace := newNamespace } :: st.scopes,
            fileNs := if isNewNamespace then st.fileNs.insert newNamespace else st.fileNs }

/-- `addScopes`: one scope per string component of `header`. -/
def addScopes (exts : ScopedExts) (st : FileState) (isNewNamespace : Bool) (header : Name) : FileState :=
  header.components.foldl (init := st) fun st comp =>
    match comp with
    | .str .anonymous s =>
      let curr := st.scope.currNamespace
      addScope exts st isNewNamespace s (if isNewNamespace then Name.mkStr curr s else curr)
    | _ => st  -- `addScopes` throws "invalid scope" (not reachable from parsed identifiers)

/-- `nameOfScopes`: the headers of the innermost `n` scopes as a name, cut at an unnamed scope. -/
def nameOfScopes : List Scope → Nat → Name
  | _, 0 => .anonymous
  | [], _ => .anonymous
  | s :: ss, n + 1 => if s.header == "" then .anonymous else .str (nameOfScopes ss n) s.header

/-- How many scopes an `end` with `header?` closes, or `none` where `elabEnd` reports an error
(and closes none). -/
def endCount (scopes : List Scope) (header? : Option Name) : Option Nat :=
  let numScopes := scopes.length
  if numScopes == 1 then none
  else match header? with
    | none => if (scopes.head?.map (·.header)).getD "" == "" then some 1 else none
    | some h =>
      let endSize := h.getNumParts
      if endSize ≥ numScopes then none
      else if nameOfScopes scopes endSize != h then none
      else some endSize

/-- Whether the build may hold other `open` declarations than this check after an `open` of `id`
that adds them: a candidate namespace of `id` is possible but not certain, or `id` may not
resolve. -/
def opensOpaquely (c : Ctx) (st : FileState) (curr : Name) (od : List OpenDecl) (id : Name) : Bool :=
  (walkCandidates curr id).any (possible c st) ||
  (od.any fun | .simple o _ => possible c st (o ++ id) | _ => false) ||
  !certainlyResolves c st curr od id

/-- `elabOpenDecl` on the declaration of a top-level `open`, in this environment: the scope's open
declarations and the scoped activations it leaves. An identifier that does not resolve stops it
where the elaborator throws (activations so far kept, open declarations unchanged). -/
def applyOpen (c : Ctx) (exts : ScopedExts) (st : FileState) (decl : Syntax) : FileState := Id.run do
  let sc := st.scope
  let curr := sc.currNamespace
  let mut env := st.env
  let mut od := sc.openDecls
  let isSimple := decl.isOfKind ``Parser.Command.openSimple
  if isSimple || decl.isOfKind ``Parser.Command.openScoped then
    let mut opq := sc.opaqueOpens
    for idStx in openIds decl do
      let id := idStx.getId.eraseMacroScopes
      if isSimple then opq := opq || opensOpaquely c st curr od id
      let resolved := ResolveName.resolveNamespace env curr od id
      if resolved.isEmpty then
        -- "unknown namespace": nothing more is opened and the open declarations stay as they were
        -- (the build, which may resolve it, may hold more: opaque)
        return { st with env, scopes := { sc with opaqueOpens := opq } :: st.scopes.tail }
      for ns in resolved do
        if isSimple then od := .simple ns [] :: od
        env := activateAll exts env ns
    return { st with env, scopes := { sc with openDecls := od, opaqueOpens := opq } :: st.scopes.tail }
  else if decl.isOfKind ``Parser.Command.openHiding then
    let id := decl[0].getId.eraseMacroScopes
    let failed := { st with scopes := { sc with opaqueOpens := true } :: st.scopes.tail }
    let [ns] := ResolveName.resolveNamespace env curr od id | return failed
    env := activateAll exts env ns
    let hidden := decl[2].getArgs.map (·.getId.eraseMacroScopes)
    for a in hidden do
      unless env.contains (ns ++ a) ||
          (ResolveName.resolveGlobalName env {} curr od (ns ++ a)).any (·.2.isEmpty) do
        return { failed with env }
    let opq := sc.opaqueOpens || opensOpaquely c st curr od id || !certain c st ns
    return { st with env, scopes := { sc with openDecls := .simple ns hidden.toList :: od,
                                              opaqueOpens := opq } :: st.scopes.tail }
  return st

/-- The scope after a top-level command (`namespace`, `section`, `end`, `open`; nothing else changes
what the parser reads). -/
def applyCommand (c : Ctx) (exts : ScopedExts) (st : FileState) (cmd : Syntax) : FileState :=
  let k := cmd.getKind
  if k == ``Parser.Command.namespace then
    addScopes exts st true cmd[1].getId.eraseMacroScopes
  else if k == ``Parser.Command.section then
    match cmd[2].getOptional? with
    | some header => addScopes exts st false header.getId.eraseMacroScopes
    | none => addScope exts st false "" st.scope.currNamespace
  else if k == ``Parser.Command.end then
    let header? := if cmd[1].getNumArgs > 0 then some cmd[1][0].getId.eraseMacroScopes else none
    match endCount st.scopes header? with
    | some n =>
      { st with env := (List.replicate n ()).foldl (fun env _ => popExtScopes exts env) st.env,
                scopes := st.scopes.drop n }
    | none => st
  else if k == ``Parser.Command.open then
    applyOpen c exts st cmd[1]
  else st

/-- Check one file; also returns the namespaces it may register. -/
def checkFile (exts : ScopedExts) (env : Environment) (known : Known) (path : String) :
    IO (Array Violation × NameSet) := do
  let bytes ← IO.FS.readBinFile path
  let some input := String.fromUTF8? bytes
    | return (#[{ file := path, line := 0, kind := "file", text := "not valid UTF-8" }], {})
  let ictx := Parser.mkInputContext input path
  let (header, mps0, msgs0) ← Parser.parseHeader ictx
  let c : Ctx := { file := path, fileMap := ictx.fileMap, known }
  let mut out := checkHeader c header
  let mut mps := mps0
  let mut msgs := msgs0
  let mut st : FileState := { env }
  let mut guard := input.utf8ByteSize + 2
  repeat
    if guard == 0 then
      out := out.push { file := path, line := 0, kind := "parse-error", text := "the parser did not reach the end of the file" }
      break
    guard := guard - 1
    let sc := st.scope
    let pmctx : Parser.ParserModuleContext :=
      { env := st.env, options := {}, currNamespace := sc.currNamespace, openDecls := sc.openDecls }
    let (cmd, mps', msgs') := Parser.parseCommand ictx pmctx mps msgs
    mps := mps'
    msgs := msgs'
    if cmd.isOfKind ``Parser.Command.eoi then break
    if Parser.isTerminalCommand cmd then
      out := out.push (c.mk' cmd "command" s!"terminal command: {snippet cmd}")
    out := out ++ checkCommand c cmd ++ checkTree c cmd
    if cmd.isOfKind ``Parser.Command.open then
      out := out ++ checkTopOpen c st cmd[1] (c.line cmd)
    else
      out := out ++ checkParserOpens c st cmd
    st := { st with declared := declaredNamespaces sc.currNamespace cmd st.declared }
    st := applyCommand c exts st cmd
    -- a `namespace` command registers what it enters
    if cmd.isOfKind ``Parser.Command.namespace then
      st := { st with declared := insertPrefixes st.declared st.scope.currNamespace }
  for m in msgs.toList do
    out := out.push { file := path, line := m.pos.line, kind := "parse-error", text := (← m.data.toString) }
  return (out, st.declared)

/-- The namespaces with scoped parser entries in `env`. -/
def scopedNamespaces (env : Environment) : Array Name :=
  let st := Parser.parserExtension.ext.getState env
  (st.scopedEntries.map.fold (fun acc k _ => acc.push k) (#[] : Array Name)).qsort Name.lt

unsafe def entryNameUnsafe (e : EnvExtensionEntry) : Name := unsafeCast e

/-- An entry of the namespace extension (a `Name`); unsafe cast of the opaque entry. -/
@[implemented_by entryNameUnsafe]
opaque entryName (e : EnvExtensionEntry) : Name

/-- The namespaces the modules satisfying `pred` register (the entries of `Lean.namespacesExt` in
their module data), and whether any module had such entries. -/
def registeredNamespaces (env : Environment) (pred : Name → Bool) : NameSet × Bool := Id.run do
  let hdr := env.header
  let mut out : NameSet := {}
  let mut seen := false
  for idx in [0:hdr.moduleNames.size] do
    if pred hdr.moduleNames[idx]! then
      for (ext, entries) in hdr.moduleData[idx]!.entries do
        if privateToUserName ext == `Lean.namespacesExt then
          seen := true
          for e in entries do
            out := out.insert (entryName e)
  return (out, seen)

/-- What the check knows before reading the solver files (`solverNs` empty). Throws when the
environment does not have the shape the reasoning of this module relies on. -/
def knownOf (env : Environment) : IO Known := do
  let (initNs, seen) := registeredNamespaces env (moduleUnder `Init)
  unless seen && initNs.contains `List && initNs.contains `Lean do
    throw (IO.userError "the policy check found no namespaces of the Init modules (Lean.namespacesExt)")
  let (trusted, _) := registeredNamespaces env isTrustedModule
  let trustedNs := trusted.foldl (fun s n => if initNs.contains n then s else s.insert n) ({} : NameSet)
  let scopedArr := scopedNamespaces env
  let scopedNs := scopedArr.foldl (fun s n => s.insert n) ({} : NameSet)
  let scopedPrefixes := scopedArr.foldl (fun s n => insertPrefixes s n.getPrefix) ({} : NameSet)
  -- every namespace with scoped syntax, and every prefix of one, is an `Init` namespace (the
  -- reasoning above: no namespace outside `Init` carries scoped syntax)
  for n in scopedArr do
    unless initNs.contains n do
      throw (IO.userError s!"the namespace {n} has scoped syntax but no Init module registers it")
  for n in scopedPrefixes do
    unless initNs.contains n do
      throw (IO.userError s!"the namespace {n} (a prefix of one with scoped syntax) is not an Init namespace")
  return { initNs, trustedNs, scopedNs, scopedPrefixes }

/-- The trusted environment must not change what a solver file parses like: every module is `Init`
or trusted, and no trusted module has entries in the parser extension or an `[init]` declaration.
`none` when that holds, else the reason. -/
def checkTrustedEnv (env : Environment) : Option String := Id.run do
  let hdr := env.header
  let parserExt := Parser.parserExtension.ext.name
  let inits := [Lean.regularInitAttr.ext.name, Lean.builtinInitAttr.ext.name]
  for idx in [0:hdr.moduleNames.size] do
    let m := hdr.moduleNames[idx]!
    if moduleUnder `Init m then continue
    unless isTrustedModule m do
      return some s!"the trusted environment imports {m}, which is neither Init nor trusted"
    for (ext, entries) in hdr.moduleData[idx]!.entries do
      if !entries.isEmpty && (ext == parserExt || inits.contains ext) then
        return some s!"the trusted module {m} has {entries.size} entries in {ext}"
  return none

unsafe def enableInitializersUnsafe : IO Unit := Lean.enableInitializersExecution

@[implemented_by enableInitializersUnsafe]
opaque enableInitializers : IO Unit

/-- Run the check on `files` against the trusted build at `trusted` and write `{ok, violations}`
to `out`. Throws when the trusted environment is unusable (a tool failure, not a violation). -/
def run (sysroot : System.FilePath) (trusted : String) (files : List String) (out : String) : IO Unit := do
  if (← System.FilePath.pathExists out) then IO.FS.removeFile out
  setSearchPath sysroot (some (System.FilePath.mk trusted))
  let roots : Array Import := #[{ module := `Aegis.Spec }, { module := `Aegis.Runtime }]
  -- first without extensions or initializers, to check that loading them is harmless
  let plain ← Lean.importModules roots {}
  if hdrSize plain == 0 then throw (IO.userError "the trusted environment is empty")
  if let some why := checkTrustedEnv plain then
    throw (IO.userError s!"the trusted environment cannot be used for the policy check: {why}")
  enableInitializers
  let env ← Lean.importModules roots {} (loadExts := true)
  let exts ← scopedEnvExtensionsRef.get
  unless exts.any (·.ext.name == Parser.parserExtension.ext.name) do
    throw (IO.userError "the parser extension is not among the scoped environment extensions")
  let known ← knownOf env
  -- pass 1: the namespaces every file may register (the scope and the parse do not depend on
  -- them, so pass 2 parses the same commands); pass 2: the checks
  let mut solverNs : NameSet := {}
  for f in files do
    let (_, declared) ← checkFile exts env known f
    solverNs := declared.foldl (fun s n => s.insert n) solverNs
  let known := { known with solverNs }
  let mut violations : Array Violation := #[]
  for f in files do
    violations := violations ++ (← checkFile exts env known f).1
  let sorted := violations.qsort fun a b => a.file < b.file || (a.file == b.file && a.line < b.line)
  let json := Json.mkObj [("ok", Json.bool sorted.isEmpty),
    ("violations", Json.arr (sorted.map Violation.toJson)),
    ("scoped_namespaces", Json.arr ((scopedNamespaces env).map fun n => Json.str (nameStr' n)))]
  IO.FS.writeFile out (json.compress ++ "\n")
where
  hdrSize (env : Environment) : Nat := env.header.moduleNames.size
  nameStr' (n : Name) : String := n.toString (escape := false)

end AegisAudit.Policy
