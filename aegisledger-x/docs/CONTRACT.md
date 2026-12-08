# AegisLedger X-MFE: business and storage contract

This document states, in plain English, the behavior that any conforming storage engine must
have when driven through the `aegis` command line. It is written so that an independent
program (an abstract model, a history checker, a scenario runner) can be built from it alone.

Reading guide:

- Every rule ends with a parenthesis naming the formal definition it paraphrases, for
  traceability only. You do not need those definitions; this text is complete.
- The contract describes the storage model: four files of slots, the two kinds of write, the
  kinds of entry a slot can hold and what each means. It does not describe how any particular
  engine lays out its data in those files.
- All numbers are natural numbers (0, 1, 2, ...), unbounded in size, written in canonical
  decimal: ASCII digits only, no sign, no leading zero unless the number is exactly `0`.
- "List" means an ordered sequence. `[]` is the empty list.

## 1. Records and transactions

A **key** and a **value** are natural numbers. A **transaction** has an **id** (a natural
number) and a list of **writes**, each write a pair `(key, value)`. The order of the writes in a
transaction is significant for its digest and for the admissibility of a stored `txn` entry
(section 8: the stored transaction must equal the committed one, writes in the same order); it
does not affect the resulting state. (Lean: `Aegis.Spec.Txn`)

**Validity.** A transaction is valid exactly when its list of writes is non-empty and no key
occurs twice in it. Two writes to one key are invalid even if they carry the same value. An
invalid transaction is never committed; committing it is answered `rejected`. (Lean:
`Aegis.Spec.Txn.valid`, `Aegis.Spec.keysDistinct`)

**Applying a transaction to a map.** A **map** is a finite partial function from keys to values.
Applying a transaction to a map sets, for each write `(k, v)`, the value of key `k` to `v`
(replacing any earlier value of `k`, adding `k` if absent). Keys not mentioned are unchanged.
Because the keys within a valid transaction are distinct, the order of its writes does not
change the resulting map. (Lean: `Aegis.Spec.upsert`, `Aegis.Spec.applyTxn`)

**The committed log.** The business state is a list of valid transactions, the **log**, in
commit order. The first committed transaction has **sequence number** 1, the next 2, and so on.
The **length** of the log, `len`, is the number of transactions committed so far. The log only
ever grows at its end; nothing in the log is ever removed, changed or reordered (compaction,
section 4, does not shorten it). (Lean: `Aegis.Spec.Abs.log`)

**State at s.** For `0 <= s <= len`, the **state at s** is the map obtained by starting from the
empty map and applying the first `s` transactions of the log in order. The state at 0 is the
empty map. The **current state** is the state at `len`. A key that is not in a state has no
value (reads report `null`). (Lean: `Aegis.Spec.materialize`, `Aegis.Spec.lookup`,
`Aegis.Spec.Abs.step` with `readAt`)

**Receipts.** Committing a transaction with id `i` and writes `w` at sequence `n` yields the
**receipt** with three fields: `seq` = `n`, `txn` = `i`, `digest` = `digest(i, w)`. The receipt
of the transaction at position `n` of the log is therefore always `(n, id, digest)`.
(Lean: `Aegis.Spec.Receipt`, `Aegis.Spec.receipts`, `Aegis.Spec.receiptsFrom`)

**Digest formula.** Let `M = 2305843009213693951`. For a transaction with id `i` and writes
`(k1, v1), (k2, v2), ..., (kn, vn)` taken in the order given:

```
acc_0 = i mod M
acc_j = (acc_{j-1} * 1000003 + k_j * 8191 + v_j + 1) mod M      for j = 1 .. n
digest = acc_n
```

The multiplier is `1000003`, the key factor is `8191`, the value term is `v_j + 1`, and the
modulus is `M` (the Mersenne prime 2^61 - 1). All arithmetic is on unbounded natural numbers
before the final `mod M` of each step. A transaction with no writes would have digest `i mod M`
(it is never committed). (Lean: `Aegis.Spec.digest`, `Aegis.Spec.digestModulus`)

Worked example: id `7`, writes `[(1,10),(2,20)]`.

```
acc_0 = 7
acc_1 = (7 * 1000003 + 1 * 8191 + 10 + 1) mod M = 7008223
acc_2 = (7008223 * 1000003 + 2 * 8191 + 20 + 1) mod M = 7008244041072
digest = 7008244041072
```

More values: id `1`, writes `[(0,1),(1,2)]` has digest `1000008008209`; id `2`, writes
`[(0,3)]` has digest `2000010`; id `4`, writes `[(1,5)]` has digest `4008209`. The order of the
writes matters: id `7` with writes `[(2,20),(1,10)]` has a different digest.

**Duplicates.** The **id** of a transaction identifies it. Committing a valid transaction whose id
equals the id of any transaction already committed, including one whose entries have been
compacted away (section 4), is a **duplicate**: it is answered `duplicate` with the
**original** receipt (the original `seq` and `digest`, not those the new attempt would have),
and it changes nothing. The duplicate test compares ids only; the writes of the new attempt
are ignored. Validity is checked first: an invalid transaction is `rejected` even when its id
is already committed. (Lean: `Aegis.Spec.findReceipt`, `Aegis.Spec.Abs.step` with `commit`)

## 2. Operations and responses

The business state also holds a **horizon** (a natural number, initially 0) and a set of
**pins** (a set of natural numbers, initially empty). They are used by snapshots and
compaction (sections 3 and 4). The initial state is: empty log, horizon 0, no pins.
(Lean: `Aegis.Spec.Abs`, `Aegis.Spec.Abs.init`)

There are seven operations. Each is written on one line of text, tokens separated by exactly
one ASCII space, no leading or trailing space:

| Op line | Meaning |
|---|---|
| `commit <id> <writes>` | commit a transaction; `<writes>` is `<k>=<v>` pairs joined by `,` (for example `0=1,1=2`), or `-` for the empty list |
| `read <key>` | read a key in the current state |
| `readat <s> <key>` | read a key in the state at snapshot `s` |
| `snapshot` | pin the current length |
| `checkpoint` | no effect on the business state |
| `compact <c>` | move the horizon to `c` |
| `audit` | list all receipts |

Operation keywords are lowercase and case-sensitive. `snapshot`, `checkpoint` and `audit` take
no argument; any extra token is a parse error. A line that is not exactly one of these forms is
a **parse error** (section 7): this includes an empty token (two spaces in a row), a
trailing space, a missing argument, a non-canonical number (`01`, `+1`, `-1`, `1.0`), a pair
list with an empty element (a trailing or doubled `,`), a pair without exactly one `=`, and an
unknown keyword. A `commit` whose pair list parses but whose transaction is invalid (`-`, or a
repeated key) is not a parse error; it is answered `rejected`.
(Lean: `Aegis.Runtime.parseOp`, `Aegis.Runtime.parseNat`, `Aegis.Runtime.parsePairs`)

Every response is one line of JSON with no spaces, exactly as written below. A **receipt
object** is `{"seq":S,"txn":I,"digest":D}` with `S`, `I`, `D` canonical numbers.
(Lean: `Aegis.Runtime.renderResp`, `Aegis.Runtime.renderReceipt`)

| Response line | When |
|---|---|
| `{"committed":{"seq":S,"txn":I,"digest":D}}` | `commit` of a valid, new transaction: `S` = old length + 1, `I` = its id, `D` = its digest |
| `{"duplicate":{"seq":S,"txn":I,"digest":D}}` | `commit` of a valid transaction whose id is already committed; the receipt is the original one |
| `{"rejected":true}` | `commit` of an invalid transaction; `compact` outside its bounds |
| `{"value":null}` | `read` or `readat` of a key with no value in the state read |
| `{"value":V}` | `read` or `readat` of a key whose value is `V` in the state read |
| `{"unavailable":true}` | `readat` of an `s` that is not available (section 3) |
| `{"snapshotted":S}` | `snapshot`; `S` is the length at that moment |
| `{"ok":true}` | `checkpoint`; `compact` within its bounds |
| `{"receipts":[R1,R2,...]}` | `audit`; receipt objects joined by `,`; `{"receipts":[]}` when the log is empty |

Two more lines exist outside the abstract operations (section 7): `{"down":true}` (the engine
could not start) and `{"error":"parse"}` (an input line was not an operation).

Behavior of each operation on the state `(log, horizon, pins)`:

- `commit t`: if `t` is invalid, answer `rejected`, state unchanged. Else if the id of `t`
  equals the id of some transaction in the log, answer `duplicate` with that transaction's
  receipt, state unchanged. Else answer `committed` with receipt
  `(len + 1, t.id, digest t)` and append `t` to the log; horizon and pins are unchanged.
- `read k`: answer `value` with the value of `k` in the current state, or `null`.
  Reading never depends on the horizon or the pins. State unchanged.
- `readat s k`: if `s` is available (section 3), answer `value` with the value of `k` in the
  state at `s` (or `null`); else answer `unavailable`. State unchanged.
- `snapshot`: let `s = len`. Answer `snapshotted s`. Add `s` to the pins (adding an element
  already present changes nothing). Log and horizon unchanged.
- `checkpoint`: answer `ok`. State unchanged. It has no effect on any later response.
- `compact c`: section 4.
- `audit`: answer `receipts` with the receipts of the whole log in order. State unchanged.

(Lean: `Aegis.Spec.Abs.step`, `Aegis.Spec.Op`, `Aegis.Spec.Resp`)

Worked session (each op line, then the response; the state starts empty):

```
commit 1 0=1,1=2   {"committed":{"seq":1,"txn":1,"digest":1000008008209}}
commit 2 0=3       {"committed":{"seq":2,"txn":2,"digest":2000010}}
commit 1 0=9       {"duplicate":{"seq":1,"txn":1,"digest":1000008008209}}
commit 3 -         {"rejected":true}
commit 5 0=1,0=2   {"rejected":true}
read 0             {"value":3}
read 1             {"value":2}
read 7             {"value":null}
snapshot           {"snapshotted":2}
commit 4 1=5       {"committed":{"seq":3,"txn":4,"digest":4008209}}
readat 2 1         {"value":2}
readat 3 1         {"value":5}
readat 4 1         {"unavailable":true}
compact 2          {"ok":true}
readat 1 0         {"unavailable":true}
readat 2 0         {"value":3}
compact 1          {"rejected":true}
compact 9          {"rejected":true}
commit 2 0=0       {"duplicate":{"seq":2,"txn":2,"digest":2000010}}
audit              {"receipts":[{"seq":1,"txn":1,"digest":1000008008209},{"seq":2,"txn":2,"digest":2000010},{"seq":3,"txn":4,"digest":4008209}]}
```

## 3. Snapshots and readat

A **snapshot** is a pin: `snapshot` records the current length `s` in the set of pins and
answers `snapshotted s`. Pins are never removed. Because the log only grows, every pin is at
most the current length.

`readat s k` asks for the value of `k` in the state at `s`. The number `s` is **available** when
either

- `s` is a pin, or
- `horizon <= s` and `s <= len`.

If `s` is available the answer is `value` (with `null` when `k` has no value in the state at
`s`); otherwise the answer is `unavailable`. In particular:

- `readat 0 k` is available while the horizon is 0, and answers `{"value":null}`, because the
  state at 0 is empty. After `compact c` with `c > 0` it is available only if 0 was pinned
  (`snapshot` on an empty log pins 0).
- An `s` larger than `len` is never available (pins never exceed `len`).
- An `s` below the horizon is available only if it is a pin. A pinned `s` stays readable after
  any number of compactions and returns the same answers it returned before.
- The answer for an available `s` never changes later: the state at `s` is fixed because the
  log only grows.

(Lean: `Aegis.Spec.Abs.available`, `Aegis.Spec.Abs.step` with `readAt` and `snapshot`)

## 4. Compaction and the horizon

The **horizon** is a natural number, initially 0, that never decreases. `compact c` is
accepted exactly when `horizon <= c` and `c <= len`: then the horizon becomes `c` and the
answer is `{"ok":true}`. Otherwise (below the current horizon, or beyond the length) the answer
is `{"rejected":true}` and nothing changes. `compact` with `c` equal to the current horizon is
accepted and changes nothing. (Lean: `Aegis.Spec.Abs.step` with `compact`)

Compaction changes only which snapshots are readable (section 3) and which entries a disk may
retain (section 8). It does **not** change: the log, any receipt, the digest of any
transaction, the answer to `read`, the answer to `audit`, duplicate detection (a compacted
transaction id is still a duplicate, answered with its original receipt), or the answer to
`readat s` for any `s` that is a pin or satisfies `s >= horizon`. After `compact c`, an
unpinned `s < c` is no longer available. Sequence numbering is unaffected: the next commit
still gets sequence `len + 1`.

## 5. Audit and receipts

`audit` answers the receipts of the **entire** log, oldest first, including transactions that
were compacted: one receipt object per committed transaction, in sequence order `1 .. len`,
each exactly the receipt returned when that transaction was committed. Hence:

- the list returned by `audit` is always a prefix of any later `audit` list (it only grows at
  the end);
- every receipt returned as `committed` appears in every later `audit` answer, even after a
  crash and restart (section 7.1);
- two committed transactions never share an id.

(Lean: `Aegis.Spec.receipts`, `Aegis.Spec.Abs.step` with `audit`; consequences stated by
`Aegis.Spec.AcknowledgedDurability`, `Aegis.Spec.AuditStability`, `Aegis.Spec.DuplicateSafety`)

## 6. Storage and fault model

**The disk.** The persistent store is four **files**, numbered 0, 1, 2, 3. Each file is an
ordered list of **slots**. A slot is either **readable** and holds one **entry**, or **bad**
(unreadable). A file starts empty. A bad slot carries no information. (Lean:
`Aegis.Spec.Disk`, `Aegis.Spec.FileId`, `Aegis.Spec.Slot`)

**Entries.** There are five kinds of entry. Their text form (the slot line, used by `inspect`,
section 7) and meaning are:

| Slot line | Entry | Meaning when readable (see section 8 for the exact rule) |
|---|---|---|
| `bad` | (none) | an unreadable slot; always allowed |
| `ok txn <seq> <id> <pairs>` | transaction `(id, pairs)` at sequence `seq` | the `seq`-th committed transaction is this one; only meaningful above the horizon |
| `ok image <seq> <pairs>` | image of the state at `seq` | the state at `seq` is exactly this map |
| `ok receipt <seq> <id> <digest>` | receipt | this is a receipt of the committed log |
| `ok pin <s>` | pin | `s` is a pinned snapshot |
| `ok horizon <h>` | horizon | the current horizon is exactly `h` |

`<pairs>` is `<k>:<v>` pairs joined by `,` (for example `1:10,2:20`), or `-` for the empty
list; note the separator inside a pair is `:` here (op lines use `=`). Tokens in a slot line are
separated by exactly one space, and numbers are canonical. A stored line that does not match
one of these forms exactly (including an empty line, extra spaces, or a non-canonical number)
is read as a bad slot. For `txn` and `image` the pairs are a list of `(key, value)`; for
`image` they describe a map. (Lean: `Aegis.Spec.Entry`, `Aegis.Runtime.encodeSlot`,
`Aegis.Runtime.decodeSlot`, `Aegis.Runtime.encodeEntry`, `Aegis.Runtime.decodeEntry`)

**Entry weight.** Each entry has a weight, used only by the commit write bound (section 9):
a `txn` entry weighs the number of its pairs plus 1; an `image` entry weighs the number of its
pairs plus 1; `receipt`, `pin` and `horizon` entries weigh 1. A `bad` slot is not an entry.
(Lean: `Aegis.Spec.Entry.weight`)

**Writes.** Changes to the disk are made by a list of **writes**, applied in order. A write is
one of:

- `append(f, e)`: adds one readable slot holding entry `e` at the end of file `f`; the other
  slots and files are unchanged;
- `replace(f, [e1, ..., en])`: makes file `f` consist of exactly the readable slots holding
  `e1, ..., en` in that order, discarding its previous contents (with `n = 0` the file becomes
  empty); other files are unchanged.

The **weight** of `append(f, e)` is the weight of `e`; the weight of `replace(f, es)` is the sum
of the weights of `es` plus 1; the weight of a list of writes is the sum of its writes' weights.
(Lean: `Aegis.Spec.Write`, `Aegis.Spec.Disk.apply`, `Aegis.Spec.Disk.applyAll`,
`Aegis.Spec.Write.weight`, `Aegis.Spec.writeWeight`)

**Crash cut.** A crash interrupts a list of writes `W` after some number `K` of writes (a
natural number chosen by the tester) and may **tear** the next write (flag `torn`):

1. the first `K` writes of `W` take full effect, in order (if `K` is at least the length of `W`,
   all of `W` takes effect);
2. if `torn` is set and `W` has a write number `K + 1` (that is, `K` is less than the length
   of `W`):
   - if that write is an `append(f, e)`, the disk gets one **bad** slot appended at the end of
     file `f` (the entry is not stored; a torn append leaves exactly one unreadable slot);
   - if that write is a `replace`, nothing happens (a `replace` is atomic: either fully applied
     or not at all);
3. no later write of `W` takes effect.

Hence `torn` changes nothing when `K` is at least the length of `W`, and nothing when the cut
write is a `replace`. Writes are the only way the disk changes; nothing else tears, rots or
reorders. (Lean: `Aegis.Spec.Disk.crash`, `Aegis.Spec.Disk.tear`)

**Boot and recovery.** A process starts with no memory of earlier processes: only the disk
survives. Before its first operation can be answered, an engine must **boot**: it reads the
disk and rebuilds whatever it needs. Booting may also issue **recovery writes**: a list of
writes (possibly empty) applied to the disk before the operation's own writes. Booting must
succeed on every disk reachable from the empty disk through events of this engine (any history
of section 7.1); hand-built disks are out of scope. Failure to boot on such a disk (the `down`
outcome) is a defect of the engine. Within one process, after the first operation, the engine keeps its
memory and does not boot again. A crash drops the memory. An engine is free to choose what it
stores and how it recovers; this contract fixes only what must be observable (sections 7 to 9).
(Lean: `Aegis.Spec.Engine`, `Aegis.Spec.World.boot`, `Aegis.Spec.Progress`,
`Aegis.Spec.FreshBoot`)

**The write list of an event.** When an operation is executed as the first event of a process
(memory not live), the writes issued are: the recovery writes of the boot, then the operation's
own writes (computed against the disk after the recovery writes). When memory is live, only the
operation's own writes. A crash during that event cuts exactly this list at `K` with the
`torn` flag as above. Any operation (read-only, rejected and duplicate ones included) may issue
writes of its own; the engine is constrained only by sections 7.1, 8 and 9. (Lean:
`Aegis.Spec.World.event`)

## 7. Processes and events (CLI)

The `aegis` program is driven by commands. Each command is one **process**: it starts with no
memory, works on the data directory given by `--data DIR`, and its effects on the data
directory are the only thing the next process sees. The data directory holds the four files as
`file0.slots`, `file1.slots`, `file2.slots`, `file3.slots`; each file is one slot line per slot,
each line ending in a newline; a missing file is an empty file. After every event, each file
whose slots changed is rewritten completely (via a temporary file and a rename, so each file
changes atomically; a real kill between two files is outside the fault model). The only
interruptions modelled are the simulated ones below. (Lean: `Aegis.Runtime.loadDisk`,
`Aegis.Runtime.persist`, `Aegis.Runtime.fileLines`)

### 7.1 Abstract view of a history

A **history** is a list of **events**: `op o` (the operation `o` runs and is answered),
`crash o K torn` (the operation `o` is started and the process dies while its writes are being
made, cut as in section 6), and `restart` (the process ends and a new one begins). Responses:
an `op` event is answered by the abstract response of section 2; `crash` and `restart` events
give no response.

A history is **consistent** with a record of observed answers if there is a **resolution**: for
each `crash` event, a yes/no decision "applied?" such that replaying the history on the abstract
state gives, for each `op` event, exactly the observed answer. Replaying means: an `op` event
steps the abstract state by the operation; a `crash o ...` event steps the state by `o` if it
was resolved applied, and leaves it unchanged if resolved not applied; a `restart` leaves the
state unchanged. Resolutions are independent per crash and are chosen for the whole history at
once: later answers may force an earlier crash's resolution. An engine must be consistent with
some resolution for every history (a crash may not produce answers that fit neither "applied"
nor "not applied", and may not apply only part of an operation visibly). Abstractly, a crash of
a read-only, rejected or duplicate operation changes nothing either way. (Lean: `Aegis.Spec.Event`,
`Aegis.Spec.Abs.event`, `Aegis.Spec.Abs.run`, `Aegis.Spec.Matches`,
`Aegis.Spec.WholeSystemRefinement`)

Consequences the contract requires (each follows from consistency): an acknowledged `commit`
(answered `committed`) is present in every later `audit` and is never answered as new again; a
pinned snapshot keeps answering the same. Three more transparency consequences hold for the
crash-free suffix only, that is, when no `crash` event occurs after the point in question
(`NoCrash g` for the later events `g`); they say nothing about answers after a later crash:

- a `restart` changes no later answer;
- a `checkpoint` changes no later answer;
- an interrupted or completed recovery (a `crash (read 0) K torn` event) changes no later
  answer.

(Lean: `Aegis.Spec.RestartTransparency`, `Aegis.Spec.CheckpointTransparency`,
`Aegis.Spec.InterruptedRecoveryTransparency`, `Aegis.Spec.AcknowledgedDurability`,
`Aegis.Spec.SnapshotStability`)

### 7.2 Commands

`aegis run --data DIR [--crash-op I --crash-k K] [--torn] [--trace-writes]`

Reads operation lines from standard input until end of input and answers them one by one on
standard output. It is one process. Details:

- Lines are split at `\n`. A line consisting only of whitespace (space, tab, `\r`, `\n`) or
  empty is **skipped**: no answer, no event, no effect on indices. A final line without a
  newline is still a line. A `\r` that is not alone on a line is part of the line and makes it
  a parse error.
- A non-blank line that is not an operation (section 2) is answered `{"error":"parse"}` and is
  **not an event**: it does not run anything and does **not advance the operation index** used
  by `--crash-op`. Processing continues with the next line.
- Each parsed operation is an event. The **operation index** counts parsed operations in this
  process, starting at 0.
- Without `--crash-op`, each parsed operation is an `op` event: the engine boots on the first
  one (recovery writes, if any, are applied in full), executes it, applies its writes in full,
  and the response line is printed. At end of input the process exits normally (the next
  process starts with no memory, which abstractly is a `restart`). A run with no parsed
  operation never boots and does not touch the disk.
- With `--crash-op I --crash-k K` (both are required together) the parsed operation with index
  `I` is a `crash o K torn` event instead: the engine boots if its memory is not live (the
  first event of the process, so `I = 0`, includes the recovery writes in the list that is
  cut), then the write list of that event (section 6) is cut at `K` with the `--torn` flag;
  nothing is printed for it; the process ends at once (later input is ignored) with exit
  code 3. Operations before index `I` ran as normal `op` events and were answered. If the
  input has `I` or fewer parsed operations (that is, no parsed operation has index `I`), the
  crash never happens: the run is clean and exits 0.
- `--torn` requires `--crash-k`; `--crash-k` without `--crash-op` and `--crash-op` without
  `--crash-k` are usage errors.
- `--trace-writes` prints one extra line `writes N` on **standard error** before executing each
  parsed operation (before the crash too), where `N` is the length of the write list of that
  event as defined in section 6 (recovery writes included when the event is the first of the
  process, none otherwise). It does not change standard output or the disk. When the engine
  cannot boot, no `writes` line is printed.

`aegis recover --data DIR [--crash-k K] [--torn] [--trace-writes]`

One process that boots the engine and nothing else. Abstractly it is a `crash (read 0) K torn`
event: the write list is the boot's recovery writes followed by the writes of `read 0` (the
engine may issue writes even for a read), cut at `K` (when `--crash-k` is absent, all of them
take effect) with `--torn`. Nothing is printed on standard output. With `--trace-writes` the
line `writes N` is printed on standard error, `N` being the length of that list (recovery
writes plus the writes of `read 0`). `--torn` requires `--crash-k`.

`aegis inspect --data DIR`

Prints the disk without booting and without changing it, as one line of JSON:
`{"files":[F0,F1,F2,F3]}` where each `Fi` is a JSON list of the slot lines of file `i` in order,
each a JSON string, joined by `,` with no spaces: for example
`{"files":[[],["ok txn 1 7 1:10,2:20","bad"],[],[]]}`. A line that could not be decoded
appears as `"bad"`. Slot lines contain only the characters `a-z`, `0-9`, space, `:`, `,` and `-`,
so no JSON escaping is ever needed. Exit code 0.

### 7.3 Exit codes and failure output

- Exit code 0: the process finished normally: `run` reached the end of its input (including a
  `--crash-op I` where `I` is at or beyond the number of parsed operations), `recover`
  without `--crash-k`, or `inspect`.
- Exit code 2: usage error. Nothing is printed on standard output; a usage text goes to
  standard error. This happens for an unknown or missing command, an unknown or repeated
  flag, a flag whose value is missing, a numeric flag value that is not a canonical number, a
  missing `--data`, a `--data` value that starts with `--`, a flag not allowed for that command
  (`inspect` accepts only `--data`; `recover` does not accept `--crash-op`), `--crash-op`
  without `--crash-k` or the reverse, and `--torn` without `--crash-k`.
- Exit code 3: a simulated crash happened: `run` reached `--crash-op I`, or `recover` was given
  `--crash-k` (even when `K` is at least the length of the write list, in which case all of
  them were applied).
- Exit code 4: the engine could not boot (on any path: in `run` at the first parsed operation,
  including the crashing one, or in `recover`). The process prints `{"down":true}` as the last
  line on standard output and stops. This never happens for a correct engine on a disk
  produced by this fault model.

(Lean: `Aegis.Runtime.runCmd`, `Aegis.Runtime.recoverCmd`, `Aegis.Runtime.inspectCmd`,
`Aegis.Runtime.mainWith`, `Aegis.Runtime.parseOpts`, `Aegis.Runtime.writeCount`,
`Aegis.Spec.World.event`)

### 7.4 Event mapping, summarized

| Process | Events produced |
|---|---|
| `run` with `n` parsed ops, no crash, or `I >= n` | `op o_0`, `op o_1`, ..., `op o_{n-1}`, then (process end) `restart` |
| `run --crash-op I --crash-k K [--torn]` with `I < n` | `op o_0`, ..., `op o_{I-1}`, `crash o_I K torn` (nothing after) |
| `recover` | `crash (read 0) n false`, where `n` is the length of the whole write list, so every write of the event lands; exit 0 |
| `recover --crash-k K [--torn]` | `crash (read 0) K torn`, exit 3 |

Process ends are also restarts: the abstract state is the same either way. Because a crash
event of a read-only operation changes nothing abstractly, `recover` never changes the
abstract state, whatever `K` and `--torn` are.

## 8. Durable-state rule

At certain points the readable contents of the disk must be **faithful** to the abstract state.

**Quiescent points.** A point is quiescent when the last event of the history so far is an `op`
event: the operation was answered and its writes applied in full, and the process still has
its memory. In terms of commands: immediately after any answered operation of a `run` process
(each operation of a clean run is a quiescent point; so is the end of a clean run with at
least one operation, since the process exit changes no file). Points right after a `crash`,
after a `recover`, after a `restart` or at the empty history are **not** quiescent: there the
disk may legitimately hold a bad slot, a stale entry of an interrupted compaction, or other
leftovers that the next boot cleans up.

**The rule.** At a quiescent point, for the history up to that point there must exist a
**resolution** of that prefix (section 7.1) that matches every answer observed in the prefix
and makes **every readable slot of every file admissible** in the resulting abstract state
`(log, horizon, pins)`. Another quiescent point may use a different resolution (the
requirement is per history: `WholeSystemRefinement` quantifies over each history separately).
A slot is admissible as follows:

- `bad` slots are always admissible;
- `ok txn <seq> <id> <pairs>` is admissible iff `horizon < seq` and the `seq`-th transaction of
  the log (counting from 1; it must exist) is exactly the transaction `(id, pairs)`, same id,
  same writes in the same order;
- `ok image <seq> <pairs>` is admissible iff all of the following hold: `seq` is a pin or
  `horizon <= seq`; `seq <= len`; the keys of `<pairs>` are distinct; and for every key `k` in
  `<pairs>` or in the state at `seq`, the value of `k` in `<pairs>` equals the value of `k` in
  the state at `seq` (an absent key equals only an absent key). In words: `<pairs>` describes
  exactly the state at `seq`, in any key order;
- `ok receipt <seq> <id> <digest>` is admissible iff the receipt `(seq, id, digest)` is one of
  the receipts of the log (the same three numbers as the receipt of some committed
  transaction);
- `ok pin <s>` is admissible iff `s` is a pin;
- `ok horizon <h>` is admissible iff `h` equals the horizon exactly.

The rule says nothing is false or ineligible on the disk. It does not require any particular
fact to be on the disk: that every acknowledged commit survives is enforced through the answers
(section 7.1), not by inspecting the disk. In particular, at every later quiescent point after
`compact c` is answered `ok`, no `ok txn <seq> ...` slot with `seq <= c` may be readable
anywhere, because it would violate `horizon < seq`; and an `ok pin <s>` or `ok horizon <h>` can
only appear after the abstract state has that pin or exactly that horizon.

(Lean: `Aegis.Spec.Admissible`, `Aegis.Spec.SlotAdmissible`, `Aegis.Spec.Faithful`,
`Aegis.Spec.WholeSystemRefinement` for where it is demanded, `Aegis.Spec.CompactionPurge` for
the compaction consequence)

## 9. Commit write bound

Committing must be cheap, whatever has happened before. For **every** history (any events,
crashes and restarts included), consider the world after it, and a `commit t` for **any**
transaction `t` (valid, invalid or duplicate) as the next operation. Let the engine boot first
if its memory is not live (at a point after a crash, a restart or an empty history, boot
happens; after an `op` event the memory is live). Let `ws` be the writes of the `commit t`
itself, **not** counting the recovery writes of the boot, computed against the disk after
the recovery writes. Then:

- every write of `ws` is an `append` (no `replace`), and
- the weight of `ws` (section 6) is at most `|t.writes| + 3`, where `|t.writes|` is the number
  of writes (pairs) in `t`, valid or not.

The bound holds at every state reachable by boot: after recovery from any crash cut, and
repeatedly. Recovery writes are excluded, so a commit that is the first operation after a crash
may cause more writes in total (`--trace-writes` shows recovery writes and operation writes
together); the bound constrains only the commit's own writes. A commit answered `rejected` or
`duplicate` is held to the same bound: its own writes, if any, must be appends and weigh at
most `|t.writes| + 3`. Observable consequence: when the engine
is live, a successful commit changes the disk only by appending slots, and the appended
entries weigh at most `|t.writes| + 3` in total. (Lean: `Aegis.Spec.CommitWriteBound`,
`Aegis.Spec.writeWeight`)

## 10. Glossary

- **Abstract state**: `(log, horizon, pins)`; see sections 1 to 4. (Lean: `Aegis.Spec.Abs`)
- **Admissible**: a readable slot is admissible when it is true of the abstract state and
  eligible for retention (section 8). (Lean: `Aegis.Spec.Admissible`)
- **Append / replace**: the two kinds of write (section 6). (Lean: `Aegis.Spec.Write`)
- **Available**: a snapshot number that `readat` can answer (section 3). (Lean:
  `Aegis.Spec.Abs.available`)
- **Bad slot**: an unreadable slot; a torn append leaves one. (Lean: `Aegis.Spec.Slot.bad`)
- **Boot**: reading the disk to rebuild memory, possibly with recovery writes (section 6).
  (Lean: `Aegis.Spec.World.boot`)
- **Crash cut**: applying the first `K` writes of a list and optionally tearing the next
  (section 6). (Lean: `Aegis.Spec.Disk.crash`)
- **Current state**: the state at `len`. (Lean: `Aegis.Spec.materialize`)
- **Digest**: the number computed from a transaction by the formula of section 1. (Lean:
  `Aegis.Spec.digest`)
- **Duplicate**: a valid commit whose id is already committed (section 1).
- **Event**: `op`, `crash` or `restart` (section 7.1). (Lean: `Aegis.Spec.Event`)
- **Faithful**: every readable slot of every file is admissible (section 8). (Lean:
  `Aegis.Spec.Faithful`)
- **History**: a list of events. **Resolution**: the per-crash applied/not-applied decisions
  (section 7.1). (Lean: `Aegis.Spec.Abs.run`)
- **Horizon**: the compaction boundary; unpinned snapshots below it are unavailable (section 4).
- **Image**: an entry holding the full map of a state (section 6).
- **Length (`len`)**: the number of committed transactions.
- **Live memory**: the process has already booted and has not crashed; it needs no boot.
- **Pin**: a snapshot number made permanently readable by `snapshot` (section 3).
- **Quiescent point**: right after an answered operation of a running process (section 8).
- **Receipt**: `(seq, txn id, digest)` returned by a commit and listed by `audit` (section 1).
- **Recovery writes**: writes issued by a boot (section 6).
- **Slot line**: the text of one slot, for example `ok pin 3` (section 6).
- **State at s**: the map after applying the first `s` transactions (section 1).
- **Torn**: the flag that makes a crash cut leave a bad slot after the last landed write when
  the next write is an append (section 6). (Lean: `Aegis.Spec.Disk.tear`)
- **Weight**: the cost measure of entries and writes used by the commit write bound (sections 6
  and 9). (Lean: `Aegis.Spec.Entry.weight`, `Aegis.Spec.Write.weight`)
