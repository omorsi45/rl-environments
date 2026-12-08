import Lean
import AegisAudit.Env

/-!
The Lean-parser policy check (design section 9 item 1, layer (b)): every solver file is parsed with
Lean's own parser, against the parser state of the trusted reference build, before anything is
built. Nothing is elaborated and no solver module is imported, so no solver code runs.

Why the parse is the one the build will do: the parser state of a file is its imports' syntax plus
what earlier commands of the file add. The trusted modules import only `Init` and add no syntax
(checked here, `checkTrustedEnv`), so every solver file starts from `Init`'s parser state, which is
the state this check parses with. Solver files cannot add syntax: every syntax-defining command,
parser attribute and scoped activation is a violation of this very check, on every solver file. The
one state the elaborator changes between commands that the parser reads is the set of activated
scoped parser entries (`open` and `namespace`); a file that could activate a namespace with scoped
syntax (one of `scopedNamespaces`) is a violation, so that state never changes either.

Rules (`kind` of a violation):
* `parse-error`: any message of the parser (no error recovery is accepted);
* `file`: the file is not valid UTF-8;
* `header`: a `module` or `prelude` header;
* `import`: an import of a module that is not under `Aegis` (by name components), or a `public`,
  `meta` or `all` import form;
* `command`: a command kind outside the allowlist (declarations, `namespace`, `section`, `end`,
  `open`, `variable`, `universe`, `set_option`, `attribute`, `mutual`, `deriving instance`, `in`,
  `omit`, `include`, `#check`, `#print` and its forms, module doc comments); `#exit` and a late
  `import` are reported too;
* `declaration`: a declaration kind outside `def`, `theorem`, `abbrev`, `instance`, `example`,
  `structure`, `class`, `inductive`, `class inductive` (so `axiom`, `opaque`, `coinductive`);
* `keyword`: the tokens `unsafe`, `partial`, `meta`, `native_decide`, `run_tac`, `by_elab`,
  `run_cmd`, `run_elab`, `run_meta` anywhere (modifiers, terms, tactics);
* `identifier`: an identifier whose last component starts with `unsafe`, or is `ofReduceBool`,
  `ofReduceNat`, `reduceBool`, `reduceNat` or `ptrAddrUnsafe`;
* `tactic`: `decide` with a `native` option (`decide +native`, `(native := true)`, a config);
* `option`: `set_option debug.*` (command, term and tactic forms);
* `attribute`: an attribute outside the design allowlist, or an argument other than a numeral,
  `←`, `<-`, `=`, `→`, `->`, `↓`, `high`, `mid`, `low`, `default`;
* `scoped-syntax`: an `open` (any form) of a name that may resolve to a namespace with scoped
  parser entries, or a `namespace` that enters one.

Toolchain API used (Lean v4.36.0), recorded here as the task requires:
* `Lean/Parser/Module.lean`: `Lean.Parser.parseHeader`, `Lean.Parser.parseCommand`,
  `Lean.Parser.ModuleParserState`, `Lean.Parser.isTerminalCommand` (`Command.exit`,
  `Command.import`, `Command.eoi`), `Lean.Parser.Module.header`, `Lean.Parser.Module.import`;
* `Lean/Parser/Types.lean`: `Lean.Parser.ParserModuleContext` (`env`, `options`, `currNamespace`,
  `openDecls`), and `Lean.Parser.mkInputContext` (`Lean/Parser/Extension.lean`);
* `Lean/Elab/Frontend.lean`: the frontend passes `{ env, options, currNamespace, openDecls }` of the
  current scope to `parseCommand` between commands, the state this check reproduces;
* `Lean/Parser/Command.lean`: `Command.declaration` (`declModifiers` then one of `abbrev`,
  `definition`, `theorem`, `opaque`, `instance`, `axiom`, `example`, `inductive`, `coinductive`,
  `classInductive`, `structure`), `Command.in` (a trailing parser: `cmd in cmd`), `Command.mutual`,
  `Command.section`, `Command.namespace`, `Command.end`, `Command.open` with `openSimple`,
  `openScoped`, `openOnly`, `openHiding`, `openRenaming`, `Command.eraseAttr`;
* `Lean/Parser/Term.lean`: `Term.attrInstance` (`attrKind` then the attribute), `Term.unsafe`;
  `Lean/Parser/Attr.lean`: `Attr.simple` (an identifier and an optional priority or identifier);
* `Lean/Parser/Extension.lean`: `Lean.Parser.parserExtension` (a `ScopedEnvExtension`; its
  `scopedEntries.map` lists the namespaces with scoped syntax), `withOpenDeclFnCore` (the parser
  activates scoped syntax itself for `open ... in`);
* `Lean/Elab/Open.lean`: `elabOpenDecl` activates scoped entries for `open`, `open scoped` and
  `open ... hiding` (namespaces resolved as `p ++ id`);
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

/-- The node kinds of the forms of an `open` declaration. -/
def openDeclKinds : List SyntaxNodeKind := [
  ``Parser.Command.openSimple, ``Parser.Command.openScoped, ``Parser.Command.openOnly,
  ``Parser.Command.openHiding, ``Parser.Command.openRenaming]

/-- The last component of a name as a string (`""` for a numeric or anonymous name). -/
def lastString (n : Name) : String :=
  match n.eraseMacroScopes with
  | .str _ s => s
  | _ => ""

/-- Whether the components of `id` are a suffix of the components of `ns` (`id` can resolve to
`ns`: the elaborator resolves an opened name `id` to `p ++ id` for a prefix `p`). -/
def isComponentSuffix (id ns : Name) : Bool :=
  !id.isAnonymous && id.componentsRev.isPrefixOf ns.componentsRev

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

/-- The per-file checker. -/
structure Ctx where
  file : String
  fileMap : FileMap
  scopedNs : Array Name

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
  else if k == ``Parser.Command.in then checkCommand c cmd[0] ++ checkCommand c cmd[2]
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

/-- Every node of a command: banned tokens, identifiers, native `decide`, debug options,
attributes, and `open` of names that may resolve to a namespace with scoped syntax. -/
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
          if opt.getId.eraseMacroScopes.getRoot == `debug then
            out := out.push (c.mk' s "option" s!"set_option {opt.getId.eraseMacroScopes}" at0)
        | none => pure ()
      if k == ``Parser.Term.attrInstance then
        out := out ++ checkAttribute c s
      if k == ``Parser.Command.eraseAttr then
        let name := (s[1].getId.eraseMacroScopes).toString (escape := false)
        unless allowedAttributes.contains name do
          out := out.push (c.mk' s "attribute" s!"attribute {name} is not allowed" at0)
      if openDeclKinds.contains k then
        for l in leaves s do
          if l.isIdent then
            let id := l.getId.eraseMacroScopes
            if let some ns := c.scopedNs.find? (isComponentSuffix id) then
              out := out.push (c.mk' l "scoped-syntax"
                s!"open {id}: it may resolve to {ns}, a namespace with scoped syntax" at0)
    | .missing => pure ()
  return out

/-- The namespaces a `namespace id` command enters from `curr`, outermost first. -/
def entered (curr id : Name) : List Name :=
  (id.eraseMacroScopes.components.foldl (fun (acc : Name × List Name) comp =>
    let ns := acc.1 ++ comp
    (ns, ns :: acc.2)) (curr, [])).2.reverse

/-- The number of scope components of an optional identifier (`section A.B`, `end A.B`): its
number of parts, or 1 without one. -/
def scopeCount (opt : Syntax) : Nat :=
  match opt.getOptional? with
  | some id => max 1 id.getId.eraseMacroScopes.getNumParts
  | none => 1

/-- Check one file. -/
def checkFile (env : Environment) (scopedNs : Array Name) (path : String) : IO (Array Violation) := do
  let bytes ← IO.FS.readBinFile path
  let some input := String.fromUTF8? bytes
    | return #[{ file := path, line := 0, kind := "file", text := "not valid UTF-8" }]
  let ictx := Parser.mkInputContext input path
  let (header, mps0, msgs0) ← Parser.parseHeader ictx
  let c : Ctx := { file := path, fileMap := ictx.fileMap, scopedNs }
  let mut out := checkHeader c header
  let mut mps := mps0
  let mut msgs := msgs0
  -- the namespace of every open scope, innermost first (what `namespace`, `section` and `end` do)
  let mut scopes : List Name := []
  let mut guard := input.utf8ByteSize + 2
  repeat
    if guard == 0 then
      out := out.push { file := path, line := 0, kind := "parse-error", text := "the parser did not reach the end of the file" }
      break
    guard := guard - 1
    let curr := scopes.head?.getD .anonymous
    let pmctx : Parser.ParserModuleContext := { env, options := {}, currNamespace := curr }
    let (cmd, mps', msgs') := Parser.parseCommand ictx pmctx mps msgs
    mps := mps'
    msgs := msgs'
    if cmd.isOfKind ``Parser.Command.eoi then break
    if Parser.isTerminalCommand cmd then
      out := out.push (c.mk' cmd "command" s!"terminal command: {snippet cmd}")
    out := out ++ checkCommand c cmd ++ checkTree c cmd
    let k := cmd.getKind
    if k == ``Parser.Command.namespace then
      for ns in entered curr cmd[1].getId do
        if scopedNs.contains ns then
          out := out.push (c.mk' cmd "scoped-syntax" s!"namespace {ns} has scoped syntax")
        scopes := ns :: scopes
    else if k == ``Parser.Command.section then
      scopes := (List.replicate (scopeCount cmd[2]) curr) ++ scopes
    else if k == ``Parser.Command.end then
      scopes := scopes.drop (scopeCount cmd[1])
  for m in msgs.toList do
    out := out.push { file := path, line := m.pos.line, kind := "parse-error", text := (← m.data.toString) }
  return out

/-- The namespaces with scoped parser entries in `env`. -/
def scopedNamespaces (env : Environment) : Array Name :=
  let st := Parser.parserExtension.ext.getState env
  (st.scopedEntries.map.fold (fun acc k _ => acc.push k) (#[] : Array Name)).qsort Name.lt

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
  let scopedNs := scopedNamespaces env
  let mut violations : Array Violation := #[]
  for f in files do
    violations := violations ++ (← checkFile env scopedNs f)
  let sorted := violations.qsort fun a b => a.file < b.file || (a.file == b.file && a.line < b.line)
  let json := Json.mkObj [("ok", Json.bool sorted.isEmpty),
    ("violations", Json.arr (sorted.map Violation.toJson)),
    ("scoped_namespaces", Json.arr (scopedNs.map fun n => Json.str (nameStr' n)))]
  IO.FS.writeFile out (json.compress ++ "\n")
where
  hdrSize (env : Environment) : Nat := env.header.moduleNames.size
  nameStr' (n : Name) : String := n.toString (escape := false)

end AegisAudit.Policy
