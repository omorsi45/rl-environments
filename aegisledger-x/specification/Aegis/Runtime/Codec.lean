import Aegis.Spec

/-! Trusted text codec for disk slots. Total, no `partial`. -/

namespace Aegis.Runtime

/-- A number is a non-empty run of ASCII digits with no leading `0`, unless it is exactly `0`. -/
def parseNat (s : String) : Option Nat :=
  match s.toList with
  | [] => none
  | cs =>
    if cs.all (fun c => '0' ≤ c && c ≤ '9') && (cs.head? != some '0' || cs.length == 1) then
      some (cs.foldl (fun n c => n * 10 + (c.toNat - 48)) 0)
    else none

/-- `-` for the empty list, else `a<sep>b` pairs joined by `,`. -/
def encodePairs (sep : String) (kvs : List (Nat × Nat)) : String :=
  match kvs with
  | [] => "-"
  | _ => ",".intercalate (kvs.map fun p => toString p.1 ++ sep ++ toString p.2)

def parsePair (sep : String) (s : String) : Option (Nat × Nat) :=
  match s.splitOn sep with
  | [a, b] => do
    let k ← parseNat a
    let v ← parseNat b
    pure (k, v)
  | _ => none

def parsePairs (sep : String) (s : String) : Option (List (Nat × Nat)) :=
  if s == "-" then some [] else (s.splitOn ",").mapM (parsePair sep)

def encodeEntry : Spec.Entry → String
  | .txn seq t => s!"txn {seq} {t.id} {encodePairs ":" t.writes}"
  | .image seq kvs => s!"image {seq} {encodePairs ":" kvs}"
  | .receipt r => s!"receipt {r.seq} {r.txnId} {r.digest}"
  | .pin s => s!"pin {s}"
  | .horizon h => s!"horizon {h}"

def decodeEntry (s : String) : Option Spec.Entry :=
  match s.splitOn " " with
  | ["txn", seq, id, ws] => do
    let q ← parseNat seq
    let i ← parseNat id
    let w ← parsePairs ":" ws
    pure (.txn q ⟨i, w⟩)
  | ["image", seq, kvs] => do
    let q ← parseNat seq
    let w ← parsePairs ":" kvs
    pure (.image q w)
  | ["receipt", seq, id, dg] => do
    let q ← parseNat seq
    let i ← parseNat id
    let d ← parseNat dg
    pure (.receipt ⟨q, i, d⟩)
  | ["pin", n] => do
    let v ← parseNat n
    pure (.pin v)
  | ["horizon", n] => do
    let v ← parseNat n
    pure (.horizon v)
  | _ => none

def encodeSlot : Spec.Slot → String
  | .bad => "bad"
  | .ok e => "ok " ++ encodeEntry e

/-- Anything that does not parse is a bad slot. -/
def decodeSlot (s : String) : Spec.Slot :=
  if s.startsWith "ok " then
    match decodeEntry (s.drop 3).toString with
    | some e => .ok e
    | none => .bad
  else .bad

end Aegis.Runtime
