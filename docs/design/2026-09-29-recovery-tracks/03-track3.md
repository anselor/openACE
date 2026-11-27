# Track 3 — position uncertainty and bounded cleanup

**Status: Codex draft for cross-review, 2026-09-29. No implementation authorised by this document.**
Uses [00-evidence.md](00-evidence.md), including its amended two-phase reverse rule and composable
blocking flags. The remaining coordinate/admission clarifications below need merging into 00.
D1 and D2 remain joint recommendations awaiting operator approval. The existing uncommitted
stage-1/2 ledger is input to this design, not a completed implementation or a deployable subset.

## Goal

Make every automatic filament recovery use an attributable position estimate, an explicit withdrawal
bound and a reserved cleanup budget. Neither repeated contact, partial motion, encoder overshoot,
discovery, nor RESUME may create fresh reverse allowance or quietly discard displacement.

An automatic recovery may conclude that no filament move is justified. Its output must distinguish
parking established, stopped with position unconfirmed, and stop unconfirmed. It must not claim that
a relative extension cap is a physical feeder-retention floor.

## Shared contract and remaining clarifications

The updated 00 owns disengagement versus withdrawal, unknown unbounded travel, composable holds and
conjunctive retry gates. This track implements those contracts; it does not maintain alternatives.
The remaining clarifications are:

- Expected, attributable inlet transitions update evidence. Unexpected transitions invalidate it.
  A sibling slot edge invalidates the shared-merger clearance assertion; it does not by itself prove
  that every other source's measured displacement changed. Unknown-scope activity conservatively
  invalidates the entire potentially affected resource set.
- `PARKED` can be proved by a declared native park endpoint or a safe interval; it need not require
  an exact encoder coordinate.
- Possibly-executed travel has a finite interval only when an independent displacement bound exists.
  A requested length is not automatically that bound, and unbounded assist has no requested length.
- NOT_SUBMITTED changes no physical displacement, but still consumes time/admission budget. A repeated
  similar-length NO_ARRIVAL alone is not an approved diagnostic or a new two-attempt policy.

## Catalogue rows and boundaries

Primary: **L2, L3, U6, N3, N4, M2, M4, M10**. Physical-budget portions of **L1, L9, U5, U9, U13,
M5, M12, M13, F1, F2**. Unknown-position attribution interacts with **M8** and track 4; this track
does not adopt revision-2's blind candidate pre-clears or its fragment/continuity diagnoses.

Track 1 supplies typed outcomes and durable-in-memory motion obligations before reporting failure.
Track 2 owns print suspension/replay and the continuation transaction. Track 4 owns evidence
invalidation events, failed-swap record persistence and identity policy. Track 5 supplies target phase
and disengagement contracts. Track 6 alone decides when verification may cause a reload.

## 1. Owners and contracts

### Recovery episode and source ledger

A `RecoveryEpisode` belongs to the failed selection/unload and survives its short-lived operation
handles. It carries an episode id and generation, involved resources, frozen geometry versions,
per-source position records, cumulative physical budgets and cleanup state. A new operation handle on
RESUME attaches to this episode; it does not mint fresh floor headroom.

Key source records by **physical source** `(unit, slot)`, with head/route context separately frozen.
Two tool aliases must not produce two ledgers or two extension allowances. Manual sources have no
ACE coordinate or feeder floor; their target evidence remains separate.

Each source record contains:

```text
source, head/route fingerprint, device/session, evidence_generation
datum {kind, reference, uncertainty, established_by}
position {state, lo_mm?, hi_mm?, evidence_ids, invalidation_reason?}
grip_state, merger_clearance_evidence
bounds [{kind, coordinate_or_budget, evidence, validity}]
fixed_park_region, occupant_baseline, extension_limit
measured_forward/reverse, commanded_exposure, attempts/time/commands_consumed
```

The ledger represents filament position only under its declared route/slack/measurement assumptions.
Feeder encoder travel is not unconditionally physical tip displacement. A discontinuity, external
pull, unobserved regulated assist or uncertain target phase invalidates that inference.

### One admission and accounting path

Workflows request a `WithdrawalPlan`/`ApproachPlan`; they do not locally clamp a number and then
call the unit. The plan identifies the episode, source, target region, evidence generation, motion
phase, permitted displacement and reserved cleanup. The executor validates the still-current plan
immediately before submission, after any yielding preconditions.

Every result supplies both the typed outcome and its physical-effect evidence. Success credit and
position accounting are separate: failure after partial travel still updates the interval if the
observation is attributable. A rejected/unavailable observation contributes uncertainty, never zero.
Account each submission/observation once, including duplicate events and stop-origin observations.

Stops remain owned by MotionExecutor/StopEngine. The ledger never implements another stop-and-wait
loop. The OperationManager retains leases and obligations; an episode is not a second lease manager.

## 2. Coordinates, floors and quantisation

Use forward-positive coordinates. An inlet datum can define `q = 0` at an attributable arrival or
unload transition, including the sensor's positional tolerance. A withdrawal moves toward smaller q.
An entry-relative datum is legal too, but cannot be compared to an inlet-relative floor without an
established transform. Changing datum transforms **all** bounds and targets; it resets no budgets.

For an inlet-relative coordinate:

- A qualified feeder-to-inlet length `L` and retention margin `H` give physical floor `F = H - L`.
  Validate finite values and `L > H`, including persisted/default and explicit development-override
  combinations. With interval evidence for L, admission uses the conservative floor implied by the
  shortest credible length; it must not silently use the midpoint as exact geometry.
- A conservative merger-clear coordinate `M` bounds the feeder side of the merger. A parked source
  requires its whole credible interval within the permitted region: `lo >= F` and `hi <= M`, plus
  grip/disengagement and confirmed-stop evidence. If those bounds do not overlap, no automatic park
  exists under this geometry.
- Learned hub clearance and session approach distance are history, **not L**. They may inform a
  qualified relative park/clearance policy but must not be labelled a feeder floor.

The uncommitted defaults are `feeder_hold_mm = 100` and
`max_clearance_extension_mm = 100`. Retain them as proposed policy defaults for review; neither number
proves the installation's geometry. Hardware/installation evidence must justify a physical floor.
Absent that evidence, permit only the withdrawal justified by another valid relative/native-park
contract; otherwise stop and request establishment. `baseline + 100` is an extension cap, not a
substitute proof that the filament remains in the feeder.

For current interval `[lo, hi]` and a proposed reverse with **justified possible actual travel**
`[r_min, r_max]`, the predicted interval is `[lo-r_max, hi-r_min]`. Admission requires
`lo-r_max >= F` and all other active bounds. This replaces the unexplained `floor + (hi-lo)` target
formula in 00. A contact may make `r_min = 0`; progress alone therefore cannot certify arrival at park.
After completion, corroborated observations refine the interval. Merger clearance is checked on the
resulting **upper** endpoint, not the commanded distance.

Account device quantisation and credible overshoot before submission. Never `ceil()` a clamped
fractional headroom into a command that exceeds it. If no legal positive command fits, stop at the
bound. A driver's telemetry plausibility envelope is not automatically a proven mechanical maximum.
Unexpected overshoot past a predicted bound ends further automatic motion; record the violation
rather than moving the floor to accommodate it.

### 2.1 Geometry is persisted and command-managed

**Operator decision, 2026-09-30:** WM+ ships with no ACE sections; managing ACEs must require no
manual config-file changes. See [zero-unit/manual-mode requirement](../2026-09-30-zero-unit-manual-mode.md).
This supersedes this track's earlier config-option framing and the uncommitted parser experiment.

- `feeder_hold_mm` (H), `feeder_to_inlet_mm` (declared L), and qualified measured L are per-physical-
  source records in the versioned StateStore document, edited through the same command API the
  screen uses. Source keys are stable registered unit ID + slot, not USB enumeration order or a
  virtual tool alias. Neither setting exists for a direct/manual source.
- Proposed API responsibilities: a source-geometry setter/resetter, a read-only effective-settings
  report, and explicit acceptance of a qualified measurement candidate. Command spellings remain
  part of the registration/settings API design; no command described here exists at HEAD. A normal
  installation must not need `[openace_path]` edits to set or qualify either value.
- A measurement candidate records its datum, bounds/uncertainty, source/device/route generations,
  method and evidence. An accepted record additionally retains the qualification result. A saved
  number or operator-entered L is not automatically qualified physical evidence. Do not transform
  learned hub clearance or a session approach distance into L merely because they have units of mm.
- A slot-entry edge to fresh inlet arrival on an independently established empty route is a proposed
  measurement procedure, not an already-qualified geometry contract. Qualify the slot sensor's
  offset to the feeder retention datum, continuous attribution/grip, slip uncertainty and arrival
  timing before using the result to authorize a physical floor. Interrupted measurements remain
  candidates, never accepted settings.
- Config values, if retained, are **development/test overrides only**. Effective settings follow
  explicit override over persisted choice/evidence over declared default. For L, an explicit
  persisted choice selects declared geometry or an accepted measurement; do not silently let a
  newly measured value win. Missing qualified L remains unknown. Status reports value, origin
  (`override`, `persisted`, `default` or `unknown`), evidence and invalidation reason, including the
  stored value hidden by an override. Overrides do not rewrite the persisted record.
- A setter validates `L > H` and finite positive values before saving, persists the candidate before
  publishing/applying it, and refuses changes affecting an in-flight operation or active frozen
  repair plan. Changes invalidate dependent floor/park evidence and plans; they do not move the
  filament, erase consumed budgets or resurrect invalidated positions. A controlled repair edit
  requires quiescence and a newly admitted plan, not a mid-yield settings replacement.
- Unit replacement, route edits and device/session evidence invalidations follow tracks 3/4.
  Retain historical measurement records for explanation, but do not silently treat them as current
  after geometry changes. Restart restores settings/evidence history, not a live filament position.
  New document fields use the existing feature-counter/downgrade-warning policy.

Acceptance tests include command-set/save/restart with **no ACE config sections**, discovered-unit
registration followed by geometry assignment, malformed/contradictory values, failed persistence,
shared tool aliases, stale measurement acceptance, override precedence/removal, and changes attempted
during motion or a held recovery. Accepted geometry must feed the same admission service on every
motion path; no workflow reads raw config as a competing geometry authority.

## 3. Fixed parks and occupant extension

Freeze a park region for the incoming source before entering the shared path. If a spring allowance
is justified, incorporate it **once** into that region. On each retry calculate the remaining reverse
from the current interval; do not reset `source_forward` or add another spring allowance. A measured
overshoot updates the position, and subsequent approach accounting starts there.

After target disengagement establishes an inlet-relative occupant datum, freeze the baseline
clearance `B` and total extension limit `E`. The absolute extension boundary is `-(B+E)` in that datum,
combined with any stronger physical bound. It is not recalculated from later approach travel.

This applies identically to saved-clearance, discovery-arrival and inlet-identification paths.
The ordinary initial rollback (currently 900 mm without a saved/configured alternative) remains the
baseline recipe, not a 100 mm extension. Its execution still requires the route and grip preconditions;
preserving the recipe does not make 900 mm universally safe. Prior measured rollback counts toward it.

Before any occupant extension or optional forward restoration, confirm the incoming source is outside
the merger and stopped. If incoming withdrawal fails or its uncertainty spans the merger, the occupant
does not move. Exhausting E disables further extension, not remaining otherwise-safe incoming retries.
Preserve the operator's five-attempt opportunity; do not introduce an unexplained second-failure cap
based merely on a repeated contact coordinate. Physical/time budgets and new safety evidence can end
it earlier and must say which bound did so.

No mandatory occupant restoration is needed to obtain a reload-friendly pause: a stopped, feeder-held
occupant already safely behind the merger may stay there. Restoration is a separately admissible
forward plan, never compensation automatically performed during exception cleanup.

## 4. Uncertainty and unmeasured units

| Evidence at completion | Ledger effect | Permitted next step |
|---|---|---|
| Attributable finite partial/full observation, stop confirmed | Apply actual signed travel and its declared uncertainty even when another check failed | Re-evaluate every bound and fault |
| Definitely not submitted | No physical displacement; debit elapsed/admission budgets | Bounded retry only if the refusal's cause permits it |
| Possibly executed finite move, independent maximum known | Preserve the entire possible interval, including any known partial segment without double counting | Stop first; move only if all preconditions hold for the entire interval |
| Assist/target action with no credible travel bound | Position unknown/historical; retain causal history | Stop and re-establish; no guessed reverse |
| Unmeasured unit with declared native park/disengagement endpoint | Keep semantic endpoint evidence, not synthetic measured mm | Use the declared bounded contract |
| Unmeasured unit without such a contract or a defensible withdrawal bound | Cannot establish an exact reverse-to-park | Stopped-position-unconfirmed; request assistance |
| Wrong-sign, non-finite, negative-magnitude or miscorrelated observation | Typed evidence failure; never an uncaught numeric exception | Confirm stop; invalidate affected position |

Fresh forward arrival may re-establish an inlet datum for an attributed source **only when** head and
merger admission are independently established. It cannot justify pushing an unknown source against
possibly engaged filament. Discovery pre-clear on truly unknown sources is not grandfathered in:
refuse it until track 4 establishes provenance and track 5 supplies any necessary disengagement.
Known safe sources retain their supported discovery paths.

## 5. Cleanup reservation and terminal decisions

Before approach, reserve a bounded cleanup plan: legal withdrawal commands, possible catch-up,
stop-confirmation time including the existing timeout retry policy, and the corresponding physical
travel allowance. Finite-feed admission cannot consume this reserve. Capture requires a target-owned
disengagement plan; a pre-capture feeder backoff is not valid after the extruder has gripped the tip.
Until a partial target phase is qualified, failure there may end stopped-position-unconfirmed.

Keep separate ordinary-work and cleanup time limits under a bounded episode plan. Neither extends
because a loop retries. Tiny positive progress cannot bypass limits. Operator abort forbids additional
filament cleanup but not the stop commands needed to make the machine quiescent. A changed session,
lost attribution or unresolved stop invalidates the motion portion of a reserved cleanup plan.

| Condition | Recovery | Terminal/continuation |
|---|---|---|
| Measured contact/no arrival; all prerequisites valid | Incoming withdrawal to its fixed safe region using reserved cleanup | Retry if permitted; otherwise PARKED with evidence |
| Incoming parked; occupant extension still admissible | Move only the remaining absolute extension allowance | Retry; a failed extension is itself classified/stopped |
| Extension cap reached; incoming retry still safe | No more occupant extension | Remaining attempts allowed; report extension cap, not feeder floor |
| Physical floor, cleanup/time/command bound reached | Stop; do not move the bound or reset counters | PARKED only if its predicate actually holds; otherwise STOPPED_POSITION_UNCONFIRMED |
| Incoming may remain in merger | Confirm stops, prohibit occupant movement | STOPPED_POSITION_UNCONFIRMED |
| Stop fails during any cleanup | Preserve obligation and resource lease; no more filament commands | STOP_UNCONFIRMED |
| Operator abort or internal error | Stop through existing executor; no automatic compensating motion | Physical terminal plus abort/internal-error hold |
| Pause, reseat, reconnect or restart | Retain budgets/history, invalidate affected live evidence through track 4 | Re-establish or remain stopped; never blind reversal |

Status publishes the actual limiting bound (`extension_cap`, `configured_route_floor`,
`relative_park`, `cleanup_budget`, etc.), datum/evidence and whether each source is merger-clear.
A pause is a snapshot of established parking **at suspension**. RESUME revalidates it; status must not
present that snapshot as current proof after intervention.

## 6. Re-scope of the uncommitted work and caller coverage

Reuse the existing tests for initial 900 mm rollback, cumulative extension, drift, retry counts,
pre-clear accounting and value validation. Replace config-only geometry storage with the persisted
command surface in §2.1; config parsing remains only for explicit development/test overrides.
Replace the scalar `SourcePosition` defaults
(`established=True`, implicit zero datum) with explicit evidence. Keep measured totals as diagnostics;
they are not a replacement for interval validity. Rename misleading session feeder-reference helpers.
The current local ledger inside `_adaptive_arrive` is insufficient: it must be episode-owned and
shared with every path below before deploy.

| Caller/path | Required integration |
|---|---|
| `adaptive_flow`: saved, discovery, inlet-identify, pre-clear, rollback, extension | Shared source records, one inlet datum/baseline, admissible pre-clear, fixed park and cap |
| `adaptive`: finite backoff and assist probes | Preserve partial results, stop-origin correlation, uncertain assist invalidation |
| `select`: fast leg, nudge, plain/assist load, overfeed, capture | Every approach reserves cleanup; every pull-back uses the same bound; capture changes grip phase |
| `edge_feed` / `capture_feed` | Explicit plans and attempt evidence through executor ports, no local geometry/stop policy |
| `unload` / `unload_only`: paired reverse, rollback assist, path clearance | Target disengagement separated from independent feeder withdrawal; shared bounds |
| `assist`: rollback hooks, regulated ownership | Every assist interval has source/purpose/phase; unmeasured regulated movement invalidates stale tip coordinates |
| `recovery`: error-clear 1 mm rollback | Declared device recovery contract plus source/phase admission; stop obligation alone is not reverse permission |
| `measure` / `qualify` / explicit ACE retract | Supervision does not bypass stop or retention evidence; attestation establishes only its stated fact |
| explicit `TO_UNIT=1` | Separate operator-requested ejection contract; never invoked by automatic retry parking |
| target tip/capture/purge and manual load | Report phase/effect or invalidate; generic core does not infer tip movement from net macro distance |

## 7. Fault-during-recovery tests and gates

Tests must assert wire-command ordering, bounds, interval state, obligations and status, not only the
returned reason. Run against both measured and unmeasured UnitSim; retain real-driver stop tests.

1. Four extension requests on each of saved, discovery-arrival and inlet-identify paths cannot exceed
   E; initial rollback stays 900 where the configured evidence permits it. Approach travel/rebasing
   never refreshes the cap. Remaining safe attempts still run after extension is exhausted.
2. Repeated contacts with actual reverse greater than requested retain every overshoot. No repeated
   spring term; no floor rounding upward; crossing a bound causes a hold, not a new bound.
3. A reverse moves partially then faults, or stops after its enclosing workflow faults: account the
   correlated partial travel once. NaN, infinity, wrong sign and duplicates never create safe credit.
4. Incoming withdrawal incomplete, stop timeout, late inlet edge, or abort during cleanup: **zero**
   occupant extension/restoration until incoming clearance is positively established.
5. Unknown discovery source with inlet present: zero blind pre-clear. Unknown incoming with an
   independently clear path may establish a fresh forward datum; a possibly occupied path refuses.
6. Deadline exhaustion after approach still has its pre-reserved bounded cleanup; insufficient
   reservation refuses approach. Tiny progress and repeated NOT_SUBMITTED results terminate boundedly.
7. Disconnect/reconnect, driver replacement, material/route change or a second fault during cleanup
   invalidates its plan generation. No stale-plan command; every newer obligation survives.
8. Error-clear rollback, manual unload, paired unload, supervised measurement and TO_UNIT paths each
   exercise their specific admission policy; none silently bypasses the episode's physical evidence.
9. Unmeasured semantic park succeeds only with declared evidence. Otherwise no fabricated mm,
   MotionProgress credit or learned clearance. A semantic park may report PARKED.
10. Failed persistence, restart and repeated RESUME retain conservative consumed budgets and involvement;
    neither restores a live coordinate merely from disk. Track 4 tests the journal boundary.

Stage implementation internally: ledger/admission contract; adaptive callers; plain load/capture;
unload/target phases; recovery/supervised paths; continuation/persistence integration. Focused tests
after each, full suite and independent review before the **single complete deployment**. Hardware
checks require operator approval, idle-state verification and an attended bounded contact test before
swaps/print. Log both source positions, actual bounds and stop evidence; never deliberately drive
to feeder ejection to validate a floor.

## Explicitly does not do

- No speculative wiggle, extra heat, fragment push-through or automatic continuity test.
- No promotion of verification into retries; D2/track 6 remain separate.
- No new stop implementation or removal of hardware-proven timeout tolerance.
- No claim that old learned distances or the 100 mm defaults establish physical feeder geometry.
- No blanket reverse permission after RECOVER, no position restoration from material identity, and
  no attempt-count reset to evade a physical bound.
