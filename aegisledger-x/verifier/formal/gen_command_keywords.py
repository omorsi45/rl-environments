#!/usr/bin/env python3
"""Generate the list of Lean command keywords from the pinned toolchain sources.

    python -m verifier.formal.gen_command_keywords [--src DIR] [--out PATH] [--check]

Reads every `.lean` file under the toolchain's `src/lean` (default
`$ELAN_HOME/toolchains/leanprover--lean4---v4.36.0/src/lean`). A command keyword is the first
string atom of the body of

  * a parser definition carrying `@[builtin_command_parser]` or `@[command_parser]`, or
  * a `syntax ... : command`, `macro ... : command` or `elab ... : command` declaration.

Atoms are taken after the optional prefix parsers (`docComment`, `declModifiers`, `attrKind`,
`attributes`, `visibility`, ...), which carry no string of their own that matters here. When a
body has no string atom of its own (`declaration`, `mixfix`, `initialize`), the atoms of the
same-file parser definitions it names are collected instead, one per `<|>` alternative. Trailing
parsers such as `in` start with a space in the source (`" in"`), so the first atom is `in`.

An atom is kept when, after stripping surrounding spaces and one trailing `%`, it is
identifier-like (`[A-Za-z_][A-Za-z0-9_'!?]*`) or starts with `#` followed by such an identifier.
The sorted list is written one word per line. The words that are not on the allowlist of the
policy scanner are printed (these are the banned keywords) so a reviewer can read them.

Standard library only.
"""

import argparse
import os
import re
import sys
from pathlib import Path

from verifier.formal.policy_scan import COMMAND_ALLOWLIST, SPECIAL_COMMANDS, banned_commands

TOOLCHAIN = "leanprover--lean4---v4.36.0"

# Prefix parsers that never contribute the keyword of a command.
SKIP_IDS = frozenset(
    """optional many many1 sepBy sepBy1 group atomic withPosition withoutPosition ppSpace ppLine
    ppIndent ppDedent ppGroup docComment declModifiers attrKind attributes visibility
    suppressInsideQuot recover checkColGt checkColGe checkNoWsBefore checkWsBefore
    nonReservedSymbol symbol termParser commandParser ident false true leading_parser
    trailing_parser sectionHeader""".split()
)

KEYWORD_RE = re.compile(r"^#?[A-Za-z_][A-Za-z0-9_'!?]*$")
ATTR_COMMAND_PARSER = re.compile(r"\b(builtin_command_parser|command_parser)\b")
CHAR_LIT = re.compile(r"'(?:\\(?:x[0-9a-fA-F]{2}|u\{[0-9a-fA-F]+\}|.)|[^\\'\n])'")


def default_src() -> Path:
    elan_home = os.environ.get("ELAN_HOME")
    if not elan_home:
        raise SystemExit("gen_command_keywords: ELAN_HOME is not set (source scripts/env.sh)")
    return Path(elan_home) / "toolchains" / TOOLCHAIN / "src" / "lean"


def blank_comments(text: str) -> str:
    """Replace comments by spaces (newlines kept); strings and char literals are left alone."""
    out = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
        elif c == "'" and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] in "_'!?")):
            m = CHAR_LIT.match(text, i)
            if m:
                out.append(m.group(0))
                i = m.end()
            else:
                out.append(c)
                i += 1
        elif text.startswith("--", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif text.startswith("/-", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if text.startswith("/-", j):
                    depth, j = depth + 1, j + 2
                elif text.startswith("-/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            out.append("".join(ch if ch == "\n" else " " for ch in text[i:j]))
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


TOKEN_RE = re.compile(
    r'''(?P<str>"(?:\\.|[^"\\])*")'''
    r"|(?P<ident>«[^»]*»|[A-Za-z_][A-Za-z0-9_'!?.]*)"
    r"|(?P<sym><\|>|[()\[\]{}]|\S)"
)


def tokenize(text: str):
    """Tokens (kind, value). The antiquotation names in `mkAntiquot "name"` are not atoms."""
    toks = []
    for m in TOKEN_RE.finditer(text):
        if m.lastgroup == "str":
            if len(toks) >= 2 and toks[-1] == ("sym", "(") and toks[-2][1].startswith("mkAntiquot"):
                continue
            if toks and toks[-1][1].startswith("mkAntiquot"):
                continue
            toks.append(("str", m.group("str")[1:-1]))
        elif m.lastgroup == "ident":
            toks.append(("ident", m.group("ident").replace("«", "").replace("»", "")))
        else:
            toks.append(("sym", m.group("sym")))
    return toks


def keyword_of(atom: str):
    """The keyword an atom contributes, or None."""
    word = atom.strip()
    if word.endswith("%"):
        word = word[:-1]
    m = KEYWORD_RE.match(word)
    return word if m else None


def split_alternatives(toks):
    alts, cur, depth = [], [], 0
    for tok in toks:
        if tok == ("sym", "<|>") and depth == 0:
            alts.append(cur)
            cur = []
            continue
        if tok[0] == "sym" and tok[1] in "([{":
            depth += 1
        elif tok[0] == "sym" and tok[1] in ")]}":
            depth -= 1
        cur.append(tok)
    alts.append(cur)
    return alts


def atoms_of(toks, defs, seen):
    """Candidate keywords of a parser body: first string atom of each top-level alternative."""
    found = set()
    for alt in split_alternatives(toks):
        first = next((v for k, v in alt if k == "str"), None)
        if first is not None:
            word = keyword_of(first)
            if word:
                found.add(word)
            continue
        for kind, value in alt:
            if kind == "ident" and value not in SKIP_IDS and value in defs and value not in seen:
                found |= atoms_of(defs[value], defs, seen | {value})
    return found


def chunks(text: str):
    """Top-level statements: a chunk starts at a line whose first character is not whitespace."""
    lines = text.split("\n")
    cur: list = []
    out = []
    for line in lines:
        if line and not line[0].isspace() and cur:
            out.append("\n".join(cur))
            cur = []
        cur.append(line)
    if cur:
        out.append("\n".join(cur))
    merged, pending = [], ""
    for chunk in out:
        if re.fullmatch(r"\s*@\[[^\]]*\]\s*", chunk):
            pending += chunk + "\n"
            continue
        merged.append(pending + chunk)
        pending = ""
    return merged


DEF_RE = re.compile(
    r"(?:@\[(?P<attrs>[^\]]*)\]\s*)?(?:(?:private|protected|partial|unsafe|noncomputable)\s+)*"
    r"def\s+(?P<name>«[^»]+»|[A-Za-z_][A-Za-z0-9_'.]*)[^:=]*:=(?P<body>.*)\Z",
    re.S,
)
SYNTAX_RE = re.compile(
    r"(?:@\[[^\]]*\]\s*)?(?:(?:private|protected|local|scoped)\s+)*(?P<kw>syntax|macro|elab)\b(?P<rest>.*)\Z",
    re.S,
)


def command_keywords_of_file(text: str) -> set:
    text = blank_comments(text)
    defs, command_defs, found = {}, [], set()
    for chunk in chunks(text):
        m = DEF_RE.match(chunk)
        if m:
            name = m.group("name").replace("«", "").replace("»", "")
            toks = tokenize(m.group("body"))
            defs[name] = toks
            if m.group("attrs") and ATTR_COMMAND_PARSER.search(m.group("attrs")):
                command_defs.append(name)
            continue
        m = SYNTAX_RE.match(chunk)
        if not m:
            continue
        toks = tokenize(m.group("rest"))
        # the header ends at the category `: command`; a `=>` outside strings ends it earlier
        end = None
        for i, tok in enumerate(toks):
            if tok == ("sym", "="):
                if i + 1 < len(toks) and toks[i + 1] == ("sym", ">"):
                    break
            if tok == ("sym", ":") and i + 1 < len(toks) and toks[i + 1] == ("ident", "command"):
                end = i
                break
        if end is None:
            continue
        first = next((v for k, v in toks[:end] if k == "str"), None)
        word = keyword_of(first) if first is not None else None
        if word:
            found.add(word)
    for name in command_defs:
        found |= atoms_of(defs[name], defs, {name})
    return found


def generate(src: Path) -> list:
    words = set()
    files = sorted(src.rglob("*.lean"))
    if not files:
        raise SystemExit(f"gen_command_keywords: no .lean files under {src}")
    for path in files:
        words |= command_keywords_of_file(path.read_text(encoding="utf-8", errors="replace"))
    return sorted(words)


def main(argv=None) -> int:
    here = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--src", type=Path, default=None, help="toolchain src/lean directory")
    ap.add_argument("--out", type=Path, default=here / "lean_command_keywords.txt")
    ap.add_argument("--check", action="store_true", help="do not write; fail if --out differs")
    args = ap.parse_args(argv)
    words = generate(args.src or default_src())
    text = "".join(w + "\n" for w in words)
    if args.check:
        if not args.out.exists() or args.out.read_text(encoding="utf-8") != text:
            print(f"gen_command_keywords: {args.out} is stale", file=sys.stderr)
            return 1
    else:
        args.out.write_text(text, encoding="utf-8", newline="\n")
    off_list = [w for w in words if w not in COMMAND_ALLOWLIST]
    print(f"{len(words)} command keywords, {len(off_list)} not on the allowlist (banned):")
    for w in off_list:
        note = "  (checked by the import rule)" if w in SPECIAL_COMMANDS else ""
        print(w + note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
