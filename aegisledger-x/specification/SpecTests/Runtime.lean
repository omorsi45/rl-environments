import Aegis.Runtime.Codec
import Aegis.Runtime.Protocol

open Aegis.Spec Aegis.Runtime

namespace SpecTests.Runtime

def samples : List Slot :=
  [ .bad
  , .ok (.txn 1 ⟨5, [(1, 2)]⟩)
  , .ok (.txn 1 ⟨5, []⟩)
  , .ok (.txn 2 ⟨5, [(1, 2), (1, 3)]⟩)
  , .ok (.txn 3 ⟨0, [(0, 0), (7, 2305843009213693950)]⟩)
  , .ok (.image 0 [])
  , .ok (.image 4 [(1, 2), (3, 4)])
  , .ok (.receipt ⟨1, 5, 7008244041072⟩)
  , .ok (.pin 0)
  , .ok (.pin 2305843009213693950)
  , .ok (.horizon 0)
  , .ok (.horizon 12) ]

-- Round trip for every constructor and the edge cases.
#guard samples.all fun s => decodeSlot (encodeSlot s) == s
#guard decodeEntry (encodeEntry (.txn 1 ⟨5, []⟩)) == some (.txn 1 ⟨5, []⟩)

-- Exact disk text.
#guard encodeSlot (.ok (.txn 1 ⟨5, [(1, 2)]⟩)) == "ok txn 1 5 1:2"
#guard encodeEntry (.txn 1 ⟨5, [(1, 2)]⟩) == "txn 1 5 1:2"
#guard encodeSlot (.ok (.txn 1 ⟨5, []⟩)) == "ok txn 1 5 -"
#guard encodeSlot (.ok (.txn 2 ⟨5, [(1, 2), (1, 3)]⟩)) == "ok txn 2 5 1:2,1:3"
#guard encodeSlot (.ok (.image 0 [])) == "ok image 0 -"
#guard encodeSlot (.ok (.image 4 [(1, 2), (3, 4)])) == "ok image 4 1:2,3:4"
#guard encodeSlot (.ok (.receipt ⟨1, 5, 9⟩)) == "ok receipt 1 5 9"
#guard encodeSlot (.ok (.pin 0)) == "ok pin 0"
#guard encodeSlot (.ok (.horizon 12)) == "ok horizon 12"
#guard encodeSlot .bad == "bad"

-- Anything unparseable is a bad slot.
#guard decodeSlot "ok txn 01 5 -" == .bad
#guard decodeSlot "ok pin 1_0" == .bad
#guard decodeSlot "ok pin +1" == .bad
#guard decodeSlot "ok pin 1 " == .bad
#guard decodeSlot "ok  pin 1" == .bad
#guard decodeSlot "garbage" == .bad
#guard decodeSlot "" == .bad
#guard decodeSlot "ok" == .bad
#guard decodeSlot "ok " == .bad
#guard decodeSlot " ok pin 1" == .bad
#guard decodeSlot "ok pin" == .bad
#guard decodeSlot "ok pin 1 2" == .bad
#guard decodeSlot "ok pin -1" == .bad
#guard decodeSlot "ok pin 1.0" == .bad
#guard decodeSlot "ok pin " == .bad
#guard decodeSlot "ok txn 1 5 1:2," == .bad
#guard decodeSlot "ok txn 1 5 1:" == .bad
#guard decodeSlot "ok txn 1 5 1:2:3" == .bad
#guard decodeSlot "ok txn 1 5 " == .bad
#guard decodeSlot "ok image 1 01:2" == .bad
#guard decodeSlot "ok receipt 1 5" == .bad
#guard decodeSlot "ok pin ١" == .bad
#guard decodeSlot "ok pin 0" == .ok (.pin 0)
#guard decodeSlot "ok pin 10" == .ok (.pin 10)
#guard decodeSlot "bad" == .bad

-- Operation parser.
#guard parseOp "commit 5 1=2,1=3" == some (.commit ⟨5, [(1, 2), (1, 3)]⟩)
#guard parseOp "commit 5 -" == some (.commit ⟨5, []⟩)
#guard parseOp "commit 0 0=0" == some (.commit ⟨0, [(0, 0)]⟩)
#guard parseOp "read 3" == some (.read 3)
#guard parseOp "readat 2 1" == some (.readAt 2 1)
#guard parseOp "snapshot" == some .snapshot
#guard parseOp "checkpoint" == some .checkpoint
#guard parseOp "compact 4" == some (.compact 4)
#guard parseOp "compact 0" == some (.compact 0)
#guard parseOp "audit" == some .audit
#guard parseOp "read" == none
#guard parseOp "commit 5 1=2," == none
#guard parseOp "commit 5 1:2" == none
#guard parseOp "commit 5" == none
#guard parseOp "commit 05 -" == none
#guard parseOp "compact 007" == none
#guard parseOp "compact" == none
#guard parseOp "read 1 2" == none
#guard parseOp "read  1" == none
#guard parseOp "read 1 " == none
#guard parseOp " read 1" == none
#guard parseOp "readat 2" == none
#guard parseOp "snapshot 1" == none
#guard parseOp "audit " == none
#guard parseOp "Audit" == none
#guard parseOp "" == none
#guard parseOp "read 1_0" == none
#guard parseOp "read +1" == none

-- Response renderer: exact text for every constructor.
#guard renderResp (.committed ⟨1, 5, 9⟩) == "{\"committed\":{\"seq\":1,\"txn\":5,\"digest\":9}}"
#guard renderResp (.duplicate ⟨2, 6, 10⟩) == "{\"duplicate\":{\"seq\":2,\"txn\":6,\"digest\":10}}"
#guard renderResp .rejected == "{\"rejected\":true}"
#guard renderResp (.value (some 7)) == "{\"value\":7}"
#guard renderResp (.value none) == "{\"value\":null}"
#guard renderResp .unavailable == "{\"unavailable\":true}"
#guard renderResp (.snapshotted 3) == "{\"snapshotted\":3}"
#guard renderResp .ok == "{\"ok\":true}"
#guard renderResp (.receipts []) == "{\"receipts\":[]}"
#guard renderResp (.receipts [⟨1, 5, 9⟩]) ==
  "{\"receipts\":[{\"seq\":1,\"txn\":5,\"digest\":9}]}"
#guard renderResp (.receipts [⟨1, 5, 9⟩, ⟨2, 6, 10⟩]) ==
  "{\"receipts\":[{\"seq\":1,\"txn\":5,\"digest\":9},{\"seq\":2,\"txn\":6,\"digest\":10}]}"

-- Canonicity edge cases: none of these lines may decode to a readable slot.
#guard decodeSlot "ok txn 1 5 -,1:2" == .bad
#guard decodeSlot "ok txn 1 5 1:2,,1:3" == .bad
#guard decodeSlot "ok pin 1\r" == .bad
#guard decodeSlot "ok bad" == .bad
#guard decodeSlot "ok pin\t1" == .bad
#guard parseNat "" == none
#guard parseNat "0" == some 0

end SpecTests.Runtime
