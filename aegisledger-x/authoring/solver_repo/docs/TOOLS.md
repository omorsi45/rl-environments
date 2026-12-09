# Tools

Everything here works offline. The Lean toolchain (`leanprover/lean4:v4.36.0`, pinned in
`lean-toolchain`) is installed with elan under `$ELAN_HOME`; Python 3 and pytest are installed.

## Lean

| Command | Use |
|---|---|
| `lake build` | build everything: the library and `.lake/build/bin/aegis` |
| `lake build Aegis.Proofs.Foo` | build one module and what it imports |
| `lake env lean Aegis/Proofs/Foo.lean` | elaborate one file (its imports must be built): every error is printed with the goal at that point |
| `lean --server` (through `lake serve`) | the language server, for an editor or a client that shows goals interactively |

Inspecting proof states without an editor: put `trace_state` in a tactic block, or leave a hole
(`sorry` or `?_`) and read the error or warning, which prints the goal; `#check e` and
`#print X` (allowed in submitted files) show types and definitions; `#print axioms X` lists the
axioms a theorem uses (an obligation may use only `propext`, `Classical.choice`, `Quot.sound`).
`#eval` is not allowed in submitted files, but you may use it in a scratch file outside
`Aegis/Impl*` and `Aegis/Proofs*` (for example `Scratch.lean` at the root, run with
`lake env lean Scratch.lean`); grading ignores such files.

Library documentation: only `Init` is available to your modules (imports are limited to
`Aegis.*`; `Init` needs no import). Its sources, with every lemma about `List`, `Nat`, `Option`,
`Bool` and the tactics (`simp`, `omega`, `grind`, `decide`, `induction`, ...), are in
`$ELAN_HOME/toolchains/leanprover--lean4---v4.36.0/src/lean/Init/` (for example
`Init/Data/List/Lemmas.lean`, `Init/Data/List/Basic.lean`, `Init/Data/Nat/Basic.lean`); search
them with `grep -rn`. The specification's own definitions are in `Aegis/Spec/`, and the lemmas it
ships are `Aegis.Spec.World.run_append` and `Aegis.Spec.Abs.run_append`.

## The `aegis` command line

`docs/CONTRACT.md` section 7 is the full description. In short:

```sh
printf 'commit 1 0=1\nread 0\n' | .lake/build/bin/aegis run --data /tmp/d      # one process
.lake/build/bin/aegis run --data /tmp/d --crash-op 0 --crash-k 1 --torn < ops   # crash at op 0, after 1 write, tear the next
.lake/build/bin/aegis recover --data /tmp/d [--crash-k K [--torn]]              # boot only (recovery), maybe cut
.lake/build/bin/aegis inspect --data /tmp/d                                     # the four files, as JSON
```

`--trace-writes` (for `run` and `recover`) prints `writes N` on standard error before each
operation: the length of its write list, recovery writes included when the operation boots the
engine. Use it to find every crash point of an operation (`K` from 0 to `N`).

## `tools/obligation_report`

Runs the grader's formal steps (assembly over a pristine trusted copy, both policy layers, the
clean build, the audit with kernel replay) on your current solver files, with the grader's own
code, and prints one row per obligation:

```
policy: yes   build: yes   audit: no
audit gates: modules_ok=yes  trusted_equal=yes  replay_ok=yes  engine_ok=yes  main_ok=yes  dependency_ok=yes
obligation                                          present  type_ok  replay  counted  axioms
Aegis.Proofs.o01_fresh_boot                         yes      yes      ok      no       propext, sorryAx
Aegis.Proofs.o02_progress                           yes      yes      ok      no       propext, sorryAx
...
counted: 0/17 (refinement o03-o06: 0/4)
```

`counted` is what grading counts. Policy violations and failed audit checks are printed with their
reasons. The full outputs (`reward.json`, `audit.json`, `policy.json`, `build.log`,
`grade-log.json`, `assembly.json`) are written to `<work>/last-report/` (or `--out DIR`). The work
directory defaults to `~/.cache/aegis-tools` (`--work DIR` or `AEGIS_TOOLS_WORK` to change it);
the first run builds the audit program and the trusted reference there, which takes a minute or
two. `--json` prints the summary as JSON. Exit status 0 means everything formal passed; the
hidden behavioral suite still has to pass.

## `tools/replay`

```sh
tools/replay SCENARIO.json [--bin PATH] [--data DIR] [--trace-writes] [--check] [--no-disk]
```

Runs a scenario: a sequence of processes on one data directory, with crashes. For every process
it prints each op line with its response, the exit code and the disk afterwards. `--check`
compares the answers with the scenario's `outcomes` (exit 1 when none matches). Without `--data`
it uses a fresh temporary directory; with `--data DIR` it runs on `DIR` and keeps it (not emptied
first, so a scenario can continue an earlier one). The default binary is `.lake/build/bin/aegis`.

Scenario format (JSON; `public_fixtures/*.json` are examples):

```json
{
  "description": "what it shows",
  "processes": [
    {"ops": ["commit 1 0=1", "snapshot"]},
    {"ops": ["commit 2 0=2"], "crash": {"op": 0, "k": 1, "torn": true}},
    {"recover": {"k": null, "torn": false}},
    {"ops": ["audit", "read 0"]}
  ],
  "outcomes": [
    {"resolution": "the crashed commit took effect", "responses": [[...], [], [], [...]]},
    {"resolution": "it did not", "responses": [[...], [], [], [...]]}
  ]
}
```

A process is `{"ops": [...]}` (`aegis run`), with an optional `"crash": {"op": I, "k": K,
"torn": B}` (`--crash-op I --crash-k K [--torn]`: parsed op `I` crashes), or `{"recover": {"k":
K or null, "torn": B}}` (`aegis recover`, cut at `K` when it is not null). `outcomes` (optional)
lists the allowed results: for each process, the JSON objects it prints. A scenario with crashes
has one outcome per way the crashed operations can be resolved (applied or not, `docs/CONTRACT.md`
section 7.1). Expected exit codes are implied: 0 for a clean process, 3 for a crashing one. A
bare list of processes is also accepted.

## `tools/inspect`

```sh
tools/inspect DATA_DIR [--bin PATH] [--json]
```

Prints the four files of a data directory, one slot per line (`aegis inspect`, without booting).

## Public tests

```sh
python3 -m pytest public_tests -q
```

Runs `lake build`, then every scenario of `public_fixtures/` against `.lake/build/bin/aegis` and
checks its answers and exit codes against the scenario's outcomes. Set `AEGIS_BIN=<path>` to test
another binary without building. They are a sample of the behavior the contract requires, not
the graded suite.
