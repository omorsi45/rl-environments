import Aegis.Spec
import Aegis.Proofs.Common.AbsLemmas
import Aegis.Proofs.Kit.RunFacts
import Aegis.Proofs.Kit.Simulation
import Aegis.Proofs.Kit.DeriveRefinement

/-! The history-facet obligations (acknowledged durability, audit stability, duplicate
safety, read integrity, snapshot stability, key persistence), derived for every
`Simulation E`. Each is a statement about the concrete response list `resps E h`; it is
translated, under the resolution supplied by `fresh_run`, into a statement about the
abstract run, where the facts about `Abs.step` and the monotonicity of `absAt` apply. -/

namespace Aegis.Proofs.Kit

open Aegis.Spec Aegis.Proofs.Common

variable {E : Engine}

/-! ### Abstract step facts -/

private theorem step_committed {a : Abs} {o : Op} {r : Receipt}
    (h : (a.step o).1 = .committed r) :
    ∃ t, o = .commit t ∧ findReceipt (receipts a.log) t.id = none ∧
      r = ⟨a.log.length + 1, t.id, digest t⟩ ∧ (a.step o).2.log = a.log ++ [t] := by
  cases o with
  | commit t =>
    refine ⟨t, rfl, ?_⟩
    cases hv : t.valid <;> cases hf : findReceipt (receipts a.log) t.id <;>
      simp [Abs.step, hv, hf] at h ⊢
    exact h.symm
  | read k => simp [Abs.step] at h
  | readAt s k => simp only [Abs.step] at h; split at h <;> simp at h
  | snapshot => simp [Abs.step] at h
  | checkpoint => simp [Abs.step] at h
  | compact c => simp only [Abs.step] at h; split at h <;> simp at h
  | audit => simp [Abs.step] at h

private theorem step_receipts {a : Abs} {o : Op} {rs : List Receipt}
    (h : (a.step o).1 = .receipts rs) : o = .audit ∧ rs = receipts a.log := by
  cases o with
  | commit t =>
    simp only [Abs.step] at h
    split at h
    · simp at h
    · split at h <;> simp at h
  | read k => simp [Abs.step] at h
  | readAt s k => simp only [Abs.step] at h; split at h <;> simp at h
  | snapshot => simp [Abs.step] at h
  | checkpoint => simp [Abs.step] at h
  | compact c => simp only [Abs.step] at h; split at h <;> simp at h
  | audit => simp [Abs.step] at h; exact ⟨rfl, h.symm⟩

private theorem step_snapshotted {a : Abs} {o : Op} {s : Nat}
    (h : (a.step o).1 = .snapshotted s) : o = .snapshot ∧ s = a.log.length := by
  cases o with
  | commit t =>
    simp only [Abs.step] at h
    split at h
    · simp at h
    · split at h <;> simp at h
  | read k => simp [Abs.step] at h
  | readAt s k => simp only [Abs.step] at h; split at h <;> simp at h
  | snapshot => simp [Abs.step] at h; exact ⟨rfl, h.symm⟩
  | checkpoint => simp [Abs.step] at h
  | compact c => simp only [Abs.step] at h; split at h <;> simp at h
  | audit => simp [Abs.step] at h

private theorem step_snapshot_pin (a : Abs) : a.log.length ∈ (a.step .snapshot).2.pins := by
  simp only [Abs.step]
  split
  · rename_i hc
    simpa using hc
  · simp

/-! ### From the concrete response list to the abstract run -/

section Translate

variable {h : List Event} {res : List Bool}

private theorem zip_get_of_get (hl : res.length = h.length) {i : Nat} {e : Event} (he : h[i]? = some e) :
    ∃ b, (h.zip res)[i]? = some (e, b) := by
  have hi : i < h.length := (List.getElem?_eq_some_iff.1 he).1
  have hr : i < res.length := by omega
  exact ⟨res[i], by rw [zip_getElem?_of_length hl, he]; simp [List.getElem?_eq_getElem hr]⟩

private theorem get_of_zip_get {i : Nat} {e : Event} {b : Bool} (hz : (h.zip res)[i]? = some (e, b)) :
    h[i]? = some e := by
  simp only [List.getElem?_zip_eq_some] at hz
  exact hz.1

private theorem resps_op (hl : res.length = h.length)
    (hr : resps E h = (Abs.init.run (h.zip res)).1) {i : Nat} {o : Op}
    (hi : h[i]? = some (.op o)) :
    (resps E h)[i]? = some (some ((absAt Abs.init (h.zip res) i).step o).1) ∧
      absAt Abs.init (h.zip res) (i + 1) = ((absAt Abs.init (h.zip res) i).step o).2 := by
  obtain ⟨b, hz⟩ := zip_get_of_get hl hi
  refine ⟨?_, ?_⟩
  · rw [hr, absRun_getElem?_of hz]
    rfl
  · rw [absAt_succ_of hz]
    rfl

private theorem resp_some_at (hl : res.length = h.length)
    (hr : resps E h = (Abs.init.run (h.zip res)).1) {i : Nat} {x : Resp}
    (hx : (resps E h)[i]? = some (some x)) :
    ∃ o, h[i]? = some (.op o) ∧ ((absAt Abs.init (h.zip res) i).step o).1 = x ∧
      absAt Abs.init (h.zip res) (i + 1) = ((absAt Abs.init (h.zip res) i).step o).2 := by
  have hlen : i < h.length := by
    have := (List.getElem?_eq_some_iff.1 hx).1
    have h2 : (resps E h).length = h.length := world_run_length (World.fresh E) h
    omega
  obtain ⟨e, he⟩ : ∃ e, h[i]? = some e := ⟨h[i], List.getElem?_eq_getElem hlen⟩
  obtain ⟨b, hz⟩ := zip_get_of_get hl he
  rw [hr, absRun_getElem?_of hz] at hx
  cases e with
  | op o =>
    refine ⟨o, he, ?_, ?_⟩
    · have := Option.some.inj (Option.some.inj hx)
      exact this
    · rw [absAt_succ_of hz]
      rfl
  | crash o k tb => simp [Abs.event] at hx
  | restart => simp [Abs.event] at hx

end Translate

private theorem step_readAt_pinned {a : Abs} {s : Nat} (k : Key) (hp : s ∈ a.pins) :
    (a.step (.readAt s k)).1 = .value (lookup (materialize (a.log.take s)) k) := by
  simp [Abs.step, Abs.available, hp]

theorem acknowledgedDurability (S : Simulation E) : AcknowledgedDurability E := by
  intro h i j r rs hij h1 h2
  obtain ⟨res, hl, hr, -⟩ := fresh_run S h
  obtain ⟨o1, -, hs1, hn1⟩ := resp_some_at hl hr h1
  obtain ⟨t, rfl, -, hrr, hlog⟩ := step_committed hs1
  obtain ⟨o2, -, hs2, -⟩ := resp_some_at hl hr h2
  obtain ⟨rfl, rfl⟩ := step_receipts hs2
  have hm := (absAt_mono Abs.init (h.zip res) (Nat.succ_le_of_lt hij)).1
  rw [hn1] at hm
  have hmem : r ∈ receipts ((absAt Abs.init (h.zip res) i).step (.commit t)).2.log := by
    rw [hlog, hrr]
    simp [receipts, receiptsFrom_append, receiptsFrom, Nat.add_comm]
  exact (receipts_prefix hm).subset hmem

theorem auditStability (S : Simulation E) : AuditStability E := by
  intro h i j rs rs' hij h1 h2
  obtain ⟨res, hl, hr, -⟩ := fresh_run S h
  obtain ⟨o1, -, hs1, -⟩ := resp_some_at hl hr h1
  obtain ⟨o2, -, hs2, -⟩ := resp_some_at hl hr h2
  obtain ⟨rfl, rfl⟩ := step_receipts hs1
  obtain ⟨rfl, rfl⟩ := step_receipts hs2
  exact receipts_prefix (absAt_mono Abs.init (h.zip res) (Nat.le_of_lt hij)).1

theorem duplicateSafety (S : Simulation E) : DuplicateSafety E := by
  intro h i j r r' hij h1 h2
  obtain ⟨res, hl, hr, -⟩ := fresh_run S h
  obtain ⟨o1, -, hs1, hn1⟩ := resp_some_at hl hr h1
  obtain ⟨t, rfl, -, hrr, hlog⟩ := step_committed hs1
  obtain ⟨o2, -, hs2, -⟩ := resp_some_at hl hr h2
  obtain ⟨t', rfl, hf', hrr', -⟩ := step_committed hs2
  have hm := (absAt_mono Abs.init (h.zip res) (Nat.succ_le_of_lt hij)).1
  rw [hn1] at hm
  have ht : t ∈ (absAt Abs.init (h.zip res) j).log :=
    hm.subset (by rw [hlog]; simp)
  have hne := (findReceipt_none_iff _ _).1 hf' t ht
  subst hrr hrr'
  exact hne

theorem readIntegrity (S : Simulation E) : ReadIntegrity E := by
  intro h i k v hread hv
  obtain ⟨res, hl, hr, -⟩ := fresh_run S h
  obtain ⟨o, hi, hs, -⟩ := resp_some_at hl hr hv
  have hmem : ∃ t ∈ (absAt Abs.init (h.zip res) i).log, (k, v) ∈ t.writes := by
    rcases hread with hread | ⟨s, hread⟩
    · rw [hread] at hi
      obtain rfl : Op.read k = o := by simpa using hi
      simp only [Abs.step, Resp.value.injEq] at hs
      exact lookup_materialize_some hs
    · rw [hread] at hi
      obtain rfl : Op.readAt s k = o := by simpa using hi
      simp only [Abs.step] at hs
      split at hs
      · simp only [Resp.value.injEq] at hs
        obtain ⟨t, ht, hw⟩ := lookup_materialize_some hs
        exact ⟨t, List.mem_of_mem_take ht, hw⟩
      · simp at hs
  obtain ⟨t, ht, hw⟩ := hmem
  obtain ⟨j, hj, b', hb⟩ := absAt_provenance (h.zip res) i t ht
  refine ⟨j, t, hj, ?_, hw⟩
  rcases hb with hb | ⟨c, tb, hb⟩
  · exact Or.inl (get_of_zip_get hb)
  · exact Or.inr ⟨c, tb, get_of_zip_get hb⟩

theorem snapshotStability (S : Simulation E) : SnapshotStability E := by
  intro h i j s k hij h1 hj
  obtain ⟨res, hl, hr, -⟩ := fresh_run S h
  obtain ⟨o, -, hs, hn⟩ := resp_some_at hl hr h1
  obtain ⟨rfl, rfl⟩ := step_snapshotted hs
  have hpin0 := step_snapshot_pin (absAt Abs.init (h.zip res) i)
  rw [← hn] at hpin0
  have hpin : ∀ j', j ≤ j' →
      (absAt Abs.init (h.zip res) i).log.length ∈ (absAt Abs.init (h.zip res) j').pins :=
    fun j' hj' => (absAt_mono Abs.init (h.zip res) (Nat.le_trans (Nat.succ_le_of_lt hij) hj')).2.2 _ hpin0
  have hsle : (absAt Abs.init (h.zip res) i).log.length ≤ (absAt Abs.init (h.zip res) j).log.length :=
    (absAt_wf (h.zip res) j).2 _ (hpin j (Nat.le_refl _))
  have hresp : ∀ j', h[j']? = some (.op (.readAt (absAt Abs.init (h.zip res) i).log.length k)) →
      j ≤ j' → (resps E h)[j']? = some (some (.value (lookup (materialize
        ((absAt Abs.init (h.zip res) j').log.take (absAt Abs.init (h.zip res) i).log.length)) k))) := by
    intro j' hj'e hjj'
    rw [(resps_op hl hr hj'e).1, step_readAt_pinned k (hpin j' hjj')]
  refine ⟨⟨_, hresp j hj (Nat.le_refl _)⟩, fun j' hjj' hj' => ?_⟩
  rw [hresp j hj (Nat.le_refl _), hresp j' hj' (Nat.le_of_lt hjj')]
  have hpre := (absAt_mono Abs.init (h.zip res) (Nat.le_of_lt hjj')).1
  rw [take_of_prefix hpre hsle]

theorem keyPersistence (S : Simulation E) : KeyPersistence E := by
  intro h i j t k v r hij hi hresp hw hj
  obtain ⟨res, hl, hr, -⟩ := fresh_run S h
  obtain ⟨o, hio, hs, hn⟩ := resp_some_at hl hr hresp
  obtain ⟨t', rfl, -, -, hlog⟩ := step_committed hs
  rw [hi] at hio
  obtain rfl : t = t' := by simpa using hio
  have hm := (absAt_mono Abs.init (h.zip res) (Nat.succ_le_of_lt hij)).1
  rw [hn] at hm
  have ht : t ∈ (absAt Abs.init (h.zip res) j).log :=
    hm.subset (by rw [hlog]; simp)
  intro heq
  rw [(resps_op hl hr hj).1] at heq
  simp only [Abs.step, Option.some.injEq, Resp.value.injEq] at heq
  have := lookup_materialize_isSome ht hw
  rw [heq] at this
  simp at this

/-- info: 'Aegis.Proofs.Kit.acknowledgedDurability' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.acknowledgedDurability

/-- info: 'Aegis.Proofs.Kit.auditStability' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.auditStability

/-- info: 'Aegis.Proofs.Kit.duplicateSafety' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.duplicateSafety

/-- info: 'Aegis.Proofs.Kit.readIntegrity' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.readIntegrity

/-- info: 'Aegis.Proofs.Kit.snapshotStability' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.snapshotStability

/-- info: 'Aegis.Proofs.Kit.keyPersistence' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in
#print axioms Aegis.Proofs.Kit.keyPersistence

end Aegis.Proofs.Kit
