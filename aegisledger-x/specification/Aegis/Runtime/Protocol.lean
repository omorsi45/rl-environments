import Aegis.Spec
import Aegis.Runtime.Codec

/-! Trusted text protocol: operations in, responses out. Total, no `partial`. -/

namespace Aegis.Runtime

def parseOp (s : String) : Option Spec.Op :=
  match s.splitOn " " with
  | ["commit", id, ws] => do
    let i ← parseNat id
    let w ← parsePairs "=" ws
    pure (.commit ⟨i, w⟩)
  | ["read", k] => do
    let key ← parseNat k
    pure (.read key)
  | ["readat", sq, k] => do
    let q ← parseNat sq
    let key ← parseNat k
    pure (.readAt q key)
  | ["snapshot"] => some .snapshot
  | ["checkpoint"] => some .checkpoint
  | ["compact", c] => do
    let n ← parseNat c
    pure (.compact n)
  | ["audit"] => some .audit
  | _ => none

def renderReceipt (r : Spec.Receipt) : String :=
  s!"\{\"seq\":{r.seq},\"txn\":{r.txnId},\"digest\":{r.digest}}"

def renderResp : Spec.Resp → String
  | .committed r => "{\"committed\":" ++ renderReceipt r ++ "}"
  | .duplicate r => "{\"duplicate\":" ++ renderReceipt r ++ "}"
  | .rejected => "{\"rejected\":true}"
  | .value none => "{\"value\":null}"
  | .value (some v) => s!"\{\"value\":{v}}"
  | .unavailable => "{\"unavailable\":true}"
  | .snapshotted s => s!"\{\"snapshotted\":{s}}"
  | .ok => "{\"ok\":true}"
  | .receipts rs => "{\"receipts\":[" ++ ",".intercalate (rs.map renderReceipt) ++ "]}"

end Aegis.Runtime
