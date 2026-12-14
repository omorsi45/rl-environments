namespace Aegis.Spec

abbrev Key := Nat
abbrev Val := Nat
abbrev KV := List (Key × Val)

structure Txn where
  id : Nat
  writes : List (Key × Val)
deriving DecidableEq, Repr, Inhabited

structure Receipt where
  seq : Nat
  txnId : Nat
  digest : Nat
deriving DecidableEq, Repr, Inhabited

def keysDistinct : List Key → Bool
  | [] => true
  | k :: ks => !(ks.contains k) && keysDistinct ks

def Txn.valid (t : Txn) : Bool :=
  !t.writes.isEmpty && keysDistinct (t.writes.map (·.1))

def digestModulus : Nat := 2305843009213693951

def digest (t : Txn) : Nat :=
  t.writes.foldl (fun acc kv => (acc * 1000003 + kv.1 * 8191 + kv.2 + 1) % digestModulus)
    (t.id % digestModulus)

def upsert : KV → Key × Val → KV
  | [], kv => [kv]
  | (k, v) :: rest, kv => if k = kv.1 then (k, kv.2) :: rest else (k, v) :: upsert rest kv

def applyTxn (m : KV) (t : Txn) : KV := t.writes.foldl upsert m

def materialize (log : List Txn) : KV := log.foldl applyTxn []

def lookup : KV → Key → Option Val
  | [], _ => none
  | (k', v) :: rest, k => if k' = k then some v else lookup rest k

def receiptsFrom : Nat → List Txn → List Receipt
  | _, [] => []
  | n, t :: ts => ⟨n, t.id, digest t⟩ :: receiptsFrom (n + 1) ts

def receipts (log : List Txn) : List Receipt := receiptsFrom 1 log

def findReceipt (rs : List Receipt) (id : Nat) : Option Receipt :=
  rs.find? (fun r => r.txnId == id)

structure Abs where
  log : List Txn
  horizon : Nat
  pins : List Nat
deriving DecidableEq, Repr

def Abs.init : Abs := ⟨[], 0, []⟩

inductive Op
  | commit (t : Txn)
  | read (k : Key)
  | readAt (s : Nat) (k : Key)
  | snapshot
  | checkpoint
  | compact (c : Nat)
  | audit
deriving DecidableEq, Repr, Inhabited

inductive Resp
  | committed (r : Receipt)
  | duplicate (r : Receipt)
  | rejected
  | value (v : Option Val)
  | unavailable
  | snapshotted (s : Nat)
  | ok
  | receipts (rs : List Receipt)
deriving DecidableEq, Repr, Inhabited

def Abs.available (a : Abs) (s : Nat) : Bool :=
  a.pins.contains s || (decide (a.horizon ≤ s) && decide (s ≤ a.log.length))

def Abs.step (a : Abs) : Op → Resp × Abs
  | .commit t =>
    if !t.valid then (.rejected, a)
    else match findReceipt (receipts a.log) t.id with
      | some r => (.duplicate r, a)
      | none => (.committed ⟨a.log.length + 1, t.id, digest t⟩, { a with log := a.log ++ [t] })
  | .read k => (.value (lookup (materialize a.log) k), a)
  | .readAt s k =>
    if a.available s then (.value (lookup (materialize (a.log.take s)) k), a)
    else (.unavailable, a)
  | .snapshot =>
    let s := a.log.length
    (.snapshotted s, if a.pins.contains s then a else { a with pins := a.pins ++ [s] })
  | .checkpoint => (.ok, a)
  | .compact c =>
    if decide (a.horizon ≤ c) && decide (c ≤ a.log.length) then (.ok, { a with horizon := c })
    else (.rejected, a)
  | .audit => (.receipts (receipts a.log), a)

end Aegis.Spec
