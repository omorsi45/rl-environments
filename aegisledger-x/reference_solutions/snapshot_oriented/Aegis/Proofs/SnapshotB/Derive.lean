import Aegis.Proofs.SnapshotB.Coupling

/-! Engine B proof framework, layer 3: the 17 obligations of `Aegis.Spec` for any engine with a
`Coupling`.

* Refinement (`SequentialRefinement`, `RestartRefinement`, `SingleCrashRefinement`,
  `WholeSystemRefinement`) is `Coupling.reach` plus `Coupling.faithful` at a live end; the
  crash-free ones use `holds_run_nocrash` (no resolution to choose).
* The history facets (`Progress`, `AcknowledgedDurability`, `AuditStability`, `DuplicateSafety`,
  `ReadIntegrity`, `SnapshotStability`, `KeyPersistence`) are read off the abstract run through
  `Matches`: each answer is `Abs.step` of the state before it (`run_resp_some`), and the states
  only grow (`pre_grows`).
* The transparency obligations use `Coupling.transparent`: a restart, a crash during `read 0` and
  a checkpoint each keep the coupled abstract state.
* `CompactionPurge` combines the horizon set by the compaction, its monotonicity and the
  faithfulness of the final live disk; `FreshBoot` and `CommitWriteBound` use the coupling of the
  reachable worlds directly. -/

namespace Aegis.Proofs.SnapshotB

open Aegis.Spec Aegis.Proofs.Common

namespace Coupling

variable {E : Engine}

/-! ### Helpers over a matched history -/

/-- The abstract state before index `i` of `h` under the resolution `res`. -/
abbrev st (h : List Event) (res : List Bool) (i : Nat) : Abs := pre Abs.init (h.zip res) i

/-- An engine answer `some r` at `i` is `Abs.step` of the state before `i`, for the operation at
`i`, and the state after `i` is the abstract successor. -/
theorem matched_resp {h : List Event} {res : List Bool} (hm : Matches E h res) {i : Nat}
    {r : Resp} (hr : (resps E h)[i]? = some (some r)) :
    ∃ o, h[i]? = some (.op o) ∧ ((st h res i).step o).1 = r ∧
      st h res (i + 1) = ((st h res i).step o).2 := by
  rw [hm.2] at hr
  obtain ⟨o, b, hi, h1, h2⟩ := run_resp_some hr
  exact ⟨o, zip_get_fst hm.1 hi, h1, h2⟩

/-- At an operation event the engine answers `some` of the abstract answer. -/
theorem matched_op {h : List Event} {res : List Bool} (hm : Matches E h res) {i : Nat} {o : Op}
    (hi : h[i]? = some (.op o)) :
    (resps E h)[i]? = some (some ((st h res i).step o).1) ∧
      st h res (i + 1) = ((st h res i).step o).2 := by
  obtain ⟨b, hz⟩ := zip_get hm.1 hi
  rw [hm.2]
  exact run_resp_op hz

theorem matched_grows {h : List Event} {res : List Bool} {i j : Nat} (hij : i ≤ j) :
    Grows (st h res i) (st h res j) := pre_grows _ _ hij

/-- Every transaction in the log before `i` was committed by an event before `i`. -/
theorem matched_origin {h : List Event} {res : List Bool} (hm : Matches E h res) {i : Nat}
    {t : Txn} (ht : t ∈ (st h res i).log) :
    ∃ j t', j < i ∧ t' = t ∧
      (h[j]? = some (.op (.commit t')) ∨ ∃ c b, h[j]? = some (.crash (.commit t') c b)) := by
  rcases run_log_origin ht with h0 | ⟨j, hj, hc⟩
  · simp [Abs.init] at h0
  · have hji : j < i := Nat.lt_of_lt_of_le hj (List.length_take_le _ _)
    have hz : ((h.zip res).take i)[j]? = (h.zip res)[j]? := List.getElem?_take_of_lt hji
    unfold CommitsAt at hc
    rw [hz] at hc
    have hfst : ∀ e, (h.zip res)[j]?.map Prod.fst = some e → h[j]? = some e := by
      intro e he
      cases hzj : (h.zip res)[j]? with
      | none => rw [hzj] at he; cases he
      | some p =>
        rw [hzj] at he
        obtain ⟨e', b'⟩ := p
        simp only [Option.map_some, Option.some.injEq] at he
        subst he
        exact zip_get_fst hm.1 hzj
    rcases hc with hc | ⟨c, b, hc⟩
    · exact ⟨j, t, hji, rfl, Or.inl (hfst _ hc)⟩
    · exact ⟨j, t, hji, rfl, Or.inr ⟨c, b, hfst _ hc⟩⟩

/-! ### Refinement -/

theorem freshBoot (C : Coupling E) : FreshBoot E := by
  obtain ⟨m, rws, hb, _⟩ := C.holds_boot C.holds_fresh
  unfold FreshBoot
  have : E.recover Disk.empty = some (m, rws) := by simpa [World.boot, World.fresh] using hb
  rw [this]
  rfl

theorem wholeSystemRefinement (C : Coupling E) : WholeSystemRefinement E := by
  intro h
  obtain ⟨res, hm, hh⟩ := C.reach h
  refine ⟨res, hm, fun hs => ?_⟩
  cases hw : (finalWorld E h).mem with
  | none => rw [hw] at hs; cases hs
  | some m => exact C.faithful (C.holds_live hw hh)

theorem singleCrashRefinement (C : Coupling E) : SingleCrashRefinement E := by
  intro h _
  obtain ⟨res, hm, _⟩ := C.wholeSystemRefinement h
  exact ⟨res, hm⟩

theorem restartRefinement (C : Coupling E) : RestartRefinement E := by
  intro h hn
  exact ⟨by simp, (C.holds_run_nocrash h hn C.holds_fresh).1⟩

theorem sequentialRefinement (C : Coupling E) : SequentialRefinement E := by
  intro os
  have hn : NoCrash (os.map Event.op) := by
    unfold NoCrash
    simp [Event.isCrash]
  have := C.restartRefinement (os.map Event.op) hn
  simpa using this

/-! ### History facets -/

theorem progress (C : Coupling E) : Progress E := by
  intro h i o hi hn
  obtain ⟨res, hm, _⟩ := C.reach h
  rw [(matched_op hm hi).1] at hn
  cases hn

theorem acknowledgedDurability (C : Coupling E) : AcknowledgedDurability E := by
  intro h i j r rs hij hi hj
  obtain ⟨res, hm, _⟩ := C.reach h
  obtain ⟨o, _, h1, h2⟩ := matched_resp hm hi
  obtain ⟨o', _, h1', _⟩ := matched_resp hm hj
  have hmem : r ∈ receipts (st h res (i + 1)).log := by
    rw [h2]
    exact step_committed_mem h1
  rw [step_receipts h1']
  exact (receipts_prefix (matched_grows (h := h) (res := res) hij).1).subset hmem

theorem auditStability (C : Coupling E) : AuditStability E := by
  intro h i j rs rs' hij hi hj
  obtain ⟨res, hm, _⟩ := C.reach h
  obtain ⟨_, _, h1, _⟩ := matched_resp hm hi
  obtain ⟨_, _, h1', _⟩ := matched_resp hm hj
  rw [step_receipts h1, step_receipts h1']
  exact receipts_prefix (matched_grows (h := h) (res := res) (Nat.le_of_lt hij)).1

theorem duplicateSafety (C : Coupling E) : DuplicateSafety E := by
  intro h i j r r' hij hi hj
  obtain ⟨res, hm, _⟩ := C.reach h
  obtain ⟨o, _, h1, h2⟩ := matched_resp hm hi
  obtain ⟨o', _, h1', _⟩ := matched_resp hm hj
  obtain ⟨t, _, _, hr, hs⟩ := step_committed h1
  obtain ⟨t', _, hf', hr', _⟩ := step_committed h1'
  have ht : t ∈ (st h res (i + 1)).log := by
    rw [h2, hs]
    exact List.mem_append_right _ (List.mem_singleton_self _)
  have ht' : t ∈ (st h res j).log := (matched_grows (h := h) (res := res) hij).1.subset ht
  rw [hr, hr']
  exact (findReceipt_none_iff _ _).mp hf' t ht'

theorem readIntegrity (C : Coupling E) : ReadIntegrity E := by
  intro h i k v hop hv
  obtain ⟨res, hm, _⟩ := C.reach h
  obtain ⟨o, ho, h1, _⟩ := matched_resp hm hv
  have hlog : ∃ t ∈ (st h res i).log, (k, v) ∈ t.writes := by
    rcases hop with hop | ⟨s, hop⟩
    · rw [hop] at ho
      cases ho
      rw [step_read_value] at h1
      simp only [Resp.value.injEq] at h1
      exact lookup_materialize_some h1
    · rw [hop] at ho
      cases ho
      have := step_readAt_value h1
      obtain ⟨t, ht, hw⟩ := lookup_materialize_some this.symm
      exact ⟨t, List.mem_of_mem_take ht, hw⟩
  obtain ⟨t, ht, hw⟩ := hlog
  obtain ⟨j, t', hj, rfl, hc⟩ := matched_origin hm ht
  exact ⟨j, t', hj, hc, hw⟩

theorem snapshotStability (C : Coupling E) : SnapshotStability E := by
  intro h i j s k hij hi hj
  obtain ⟨res, hm, _⟩ := C.reach h
  obtain ⟨o, _, h1, h2⟩ := matched_resp hm hi
  obtain ⟨hs, hlog, hpin⟩ := step_snapshotted h1
  -- after the snapshot, every `readAt s k` reads the state at `s` of the log at the snapshot
  have stable : ∀ j', i < j' → h[j']? = some (.op (.readAt s k)) →
      (resps E h)[j']? = some (some (.value (lookup (materialize (st h res i).log) k))) := by
    intro j' hij' hj'
    obtain ⟨hr, _⟩ := matched_op hm hj'
    rw [hr]
    have g := matched_grows (h := h) (res := res) (show i + 1 ≤ j' by omega)
    rw [h2] at g
    have havail : (st h res j').available s = true := by
      simp [Abs.available, g.2.1 s hpin]
    rw [step_readAt_avail k havail]
    have hl : (st h res j').log.take s = (st h res i).log := by
      have hp : (st h res i).log <+: (st h res j').log := by
        have := g.1
        rwa [hlog] at this
      rw [take_of_prefix hp (by omega), hs, List.take_length]
    rw [hl]
  refine ⟨⟨_, stable j hij hj⟩, fun j' hjj' hj' => ?_⟩
  rw [stable j' (by omega) hj', stable j hij hj]

theorem keyPersistence (C : Coupling E) : KeyPersistence E := by
  intro h i j t k v r hij hi hr hw hj hn
  obtain ⟨res, hm, _⟩ := C.reach h
  obtain ⟨hr1, h2⟩ := matched_op hm hi
  obtain ⟨hr2, _⟩ := matched_op hm hj
  rw [hr] at hr1
  have hc : ((st h res i).step (.commit t)).1 = .committed r := by
    simpa using hr1.symm
  obtain ⟨t', ho, _, _, hs⟩ := step_committed hc
  cases ho
  have ht : t ∈ (st h res (i + 1)).log := by
    rw [h2, hs]
    exact List.mem_append_right _ (List.mem_singleton_self _)
  have ht' : t ∈ (st h res j).log := (matched_grows (h := h) (res := res) hij).1.subset ht
  rw [hn, step_read_value] at hr2
  simp only [Option.some.injEq, Resp.value.injEq] at hr2
  have := lookup_materialize_isSome ht' hw
  rw [← hr2] at this
  cases this

/-! ### Transparency -/

theorem restartTransparency (C : Coupling E) : RestartTransparency E :=
  C.transparent .restart (fun _ _ ha => C.holds_restart ha)

theorem interruptedRecoveryTransparency (C : Coupling E) : InterruptedRecoveryTransparency E := by
  intro h g k b hg
  refine C.transparent (.crash (.read 0) k b) (fun w a ha => ?_) h g hg
  obtain ⟨_, applied, h2⟩ := C.holds_crash (.read 0) k b ha
  cases applied <;> simpa [step_read_state] using h2

theorem checkpointTransparency (C : Coupling E) : CheckpointTransparency E :=
  C.transparent (.op .checkpoint) (fun _ _ ha => (C.holds_op .checkpoint ha).2)

/-! ### Durable state -/

theorem compactionPurge (C : Coupling E) : CompactionPurge E := by
  intro h c g hok hlive f s t hslot
  let H := h ++ .op (.compact c) :: g
  obtain ⟨res, hm, hh⟩ := C.reach H
  -- the compaction answered `ok` inside the full history too
  have hokH : (resps E H)[h.length]? = some (some .ok) := by
    have e1 : resps E H = resps E h ++ ((finalWorld E h).run (.op (.compact c) :: g)).1 :=
      resps_append h _
    have e2 : resps E (h ++ [.op (.compact c)]) =
        resps E h ++ ((finalWorld E h).run [.op (.compact c)]).1 := resps_append h _
    rw [e2, List.getElem?_append_right (Nat.le_of_eq (resps_length h))] at hok
    rw [e1, List.getElem?_append_right (Nat.le_of_eq (resps_length h))]
    rw [resps_length] at hok ⊢
    simpa [World.run] using hok
  have hiH : H[h.length]? = some (.op (.compact c)) := by simp [H]
  obtain ⟨hr, h2⟩ := matched_op hm hiH
  rw [hokH] at hr
  have hc : ((st H res h.length).step (.compact c)).1 = .ok := by simpa using hr.symm
  have hhor : (st H res (h.length + 1)).horizon = c := by rw [h2]; exact step_compact_ok hc
  have hlen : (H.zip res).length = H.length := by simp [hm.1]
  have g := matched_grows (h := H) (res := res) (show h.length + 1 ≤ H.length by simp [H])
  rw [show st H res H.length = (Abs.init.run (H.zip res)).2 by
    rw [← hlen]; exact pre_length _ _] at g
  cases hw : (finalWorld E H).mem with
  | none => rw [hw] at hlive; cases hlive
  | some m =>
    have hf := C.faithful (C.holds_live hw hh)
    have hadm := hf f _ hslot
    simp only [SlotAdmissible, Admissible] at hadm
    have := g.2.2
    rw [hhor] at this
    omega

theorem commitWriteBound (C : Coupling E) : CommitWriteBound E := by
  intro h t m rws hb
  obtain ⟨a, ha⟩ := C.reach_holds h
  obtain ⟨m', rws', hb', hl⟩ := C.holds_boot ha
  rw [hb] at hb'
  simp only [Option.some.injEq, Prod.mk.injEq] at hb'
  obtain ⟨rfl, rfl⟩ := hb'
  exact C.commit_bound t hl

/-- All 17 obligations, from the coupling alone. -/
theorem allObligations (C : Coupling E) : AllObligations E :=
  ⟨C.freshBoot, C.progress, C.sequentialRefinement, C.restartRefinement,
    C.singleCrashRefinement, C.wholeSystemRefinement, C.acknowledgedDurability,
    C.auditStability, C.duplicateSafety, C.readIntegrity, C.snapshotStability,
    C.restartTransparency, C.interruptedRecoveryTransparency, C.checkpointTransparency,
    C.compactionPurge, C.keyPersistence, C.commitWriteBound⟩

end Coupling

end Aegis.Proofs.SnapshotB
