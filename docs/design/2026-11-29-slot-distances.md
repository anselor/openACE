# Per-slot hub and head distances, learned by discovery (RB-25)

Status: owner design, 2026-11-29. Replaces the per-head "learned hub clearance" and the zero-distance
unload (hardware 2026-11-29: Unload of Head 4 after B1 loaded withdrew only the 25 mm tip-shaping
pulls, recorded the head empty, and A3 then jammed into B1 at the hub). Supersedes the parked
branches wip/rb24-routes and wip/rb24-minimal (read them for ideas only).

## What openACE knows about each slot

Measured from the slot's **resting position** (where the ACE leaves the filament after its own
load: tip held at the unit's feeder), per (unit, slot, head) route:

| Distance | Meaning | Exists for |
|---|---|---|
| `hub_mm` | travel from rest to just short of the shared hub (stall point minus the margin) | slots whose head is fed by more than one slot |
| `head_mm` | travel from rest to the head's filament sensor | every slot |

Persisted with the state store, keyed so a rewire or a replaced unit invalidates the entry (reuse
the existing learned-path fingerprint, but NOT unit/head settings that do not change geometry).
Values are finite, whole mm, sane bounds (e.g. 20..5000). Logged once at info when learned or
corrected ("A2: hub 412 mm, head 1650 mm"). `hub_margin_mm` default 50 (config, whole mm).

## Where filament ends up

- **Swap A -> B on a shared head**: A goes back only to just behind the hub
  (withdraw `head_mm[A] - hub_mm[A] + hub_margin_mm` after tip shaping). Saves time.
- **Explicit Unload** (person's Unload, shared or single-slot head): all the way back to rest
  (withdraw `head_mm[X]`).
- Long withdrawals go in steps (<= 300 mm per ACE command), measured; the head sensor and slot
  flag are watched as today. Never one 1500 mm command.

## Discovery (owner's procedure)

Swap A -> B on a shared head, A in the head:

1. Tip-shape A as today.
2. If `hub_mm[B]` is unknown: advance B until it stalls against A in the shared tube (bounded by
   `head_mm[B]` if known, else the existing feed bound). Back B off `hub_margin_mm`; save
   `hub_mm[B] = stall - margin`.
3. Withdraw A:
   - `hub_mm[A]` and `head_mm[A]` known: to just behind the hub (above).
   - only `head_mm[A]` known: back to rest (`head_mm[A]`).
   - neither known: the existing adaptive learning rollback (today's behaviour, `retract_mm`).
4. Advance B to the head.
   - **B still blocked** before the head: A's hub distance is wrong (A not clear of the hub).
     Back A off gradually (e.g. 25 mm steps) and retry B until B passes; save the corrected
     `hub_mm[A] = head_mm[A] - total_withdrawn_of_A + margin`. Bounded by `head_mm[A]`; past that,
     hand over to the existing retry ladder / hub check.
   - **B reaches the head**: save `head_mm[B]` (from rest: B's total forward travel, including
     the travel before its step-2 back-off).
5. A's `hub_mm` unknown: it is learned naturally on a later swap where A is the incoming slot
   (step 2 with roles swapped). No extra motion is added just to learn it.

Both unknown: the existing "try each until one reaches the head" heuristic resolves them.

## Explicit Unload with unknown `head_mm`

Fall back to the configured `retract_mm` (the normal full rollback, already a config default),
stepped and measured. Never 0. Never report success or record the head empty after a 0 mm
withdrawal. No refusal, no "pull it back by hand" ceremony (owner: go straight to the designed
approach; no ceremony).

## Only first-attempt, from-rest loads set `head_mm`

A load that starts part-way (feeding on an interrupted or stranded record, a reseat, a retry after
a short pull-back, a RESUME redo mid-feed) does not set `head_mm`; it may only confirm or extend
knowledge via the discovery steps above. How a newer measurement replaces an older one is set by
the owner decisions in §5 of the plan (`hub_mm` keeps the smallest; `head_mm` grows freely, shrinks
only from a clean ACE rest).

## Wording (carried from wip/rb24-minimal)

- Outside a print, an operator stop: "Stopped. Head 4 was not loaded." / "...not unloaded.",
  no pause or attention left behind. Inside a print unchanged.
- Load success console line: "B1 loaded into Head 4" / "Head 2 selected (hand-fed)"; the purge
  note goes to the log only.
- Learned distances are reported in plain words in the log; no screen text change needed.

## Acceptance (hardware)

- B1 loaded into Head 4, then Unload: B1 returns to rest (about its head distance withdrawn, in
  steps), then A3 loads first time.
- First swap A3 -> B1 on Head 4 learns B1's hub distance (log line), second swap pulls A3/B1 back
  only behind the hub.
- A deliberately wrong (too short) hub distance corrects itself on the next blocked load.
- On an upgraded printer, each slot must first load once from rest under RB-25 (no head record naming
  it, nothing parked) so its head distance is learned; until then an Unload of it falls back to the
  normal rollback and the Unload test above means nothing. Watch the log for "<slot>: head N mm".
- Calibration: after an Unload, the next load of that slot logs "the last withdrawal home read X mm
  by the ACE's count and was about Y mm (reverse reads Z %)". `rest_withdraw_fraction` (default 0.90)
  must stay at or below the worst Z seen.

## Implementation plan

Status: proposed (planner, 2026-11-29), not implemented. Scope: units that measure travel
(`measures_travel`); a unit without per-move telemetry keeps today's configured `path_clear_mm`
recipe unchanged (it cannot learn, and its unload already refuses an unmeasured distance).

### 1. Where each rule lands; data; persistence; config

| Spec rule | Lands in |
|---|---|
| distances per (unit, slot, head) | new `openace/coordinator/slot_distances.py` `SlotDistanceMixin`: `_distances(d) -> (hub_mm, head_mm)`, `_save_distances(d, hub=, head=, why=)`, `_slot_fingerprint(d)`; mixed into `Coordinator` next to `AdaptiveFlowMixin` |
| swap withdraws to just behind the hub | `select.py` `select_destination` (~709-721: plan frozen before motion) -> recipe `path_clear_mm`; executed by `unload.py` `_clearance_retract` |
| Unload to rest, stepped | `unload_only.py` `unload_head` (recipe distance) + `unload.py` `_clearance_retract` (step size) |
| discovery step 2 (stage B) | new `SlotDistanceMixin._stage_incoming`, called from `select.py` `_change_filament` between tip shaping and A's withdrawal |
| step 4 gradual back-off of A | `adaptive_flow.py` `_adaptive_arrive` (saved-clearance contact branch ~449-464) + `_extend_occupant_clearance` (step from config, bound by `head_mm[A]`) |
| save head_mm on first-attempt from-rest load | replaces `_adaptive_save_success` (adaptive_flow 482) with `_distances_save_success`, called from `_purge_and_commit` (select ~550); from-rest flag set in `select_destination`, cleared on attempt > 1 (pattern from wip/rb24-routes `_route_load_from_rest` / `_route_attempt_from_rest`) |
| never 0 mm withdrawal | `_unload_recipe` gains `distance_floor`; `unload_head`, `_pull_back_for_retry` and the swap all pass `head_mm` -> `retract_mm` fallback, never `path_clear_mm = 0` |
| wording | port from wip/rb24-minimal: `klipper/extras/openace.py` `_stopped_text`, `_progress_result` stop branch, success line in the T-command and `cmd_UNLOAD` paths |

**Distances (cache, fingerprinted).** New document key `slot_distances`, FEATURE_LEVEL 5
(`model/persistence.py`). Key = `route_key(head, unit, slot)` (`"h3<-ace1:0"`, reuse
`route_key`/validation shape from wip/rb24-routes). Entry `{head, unit, slot, hub_mm, head_mm,
fingerprint}`; each distance null or a whole int in 20..5000, `hub_mm < head_mm` when both. A
malformed entry is a cache miss plus a load warning (as `learned_paths`). `StateStore`:
`read_slot_distances(d, fp)`, `slot_distance_candidate(d, fp, **fields)`, `apply_slot_distances(c)`
(persist first, cache-only apply, revision guard: copy of `learned_path_candidate`/`apply_learned_path`).
Config edits keep entries whose route still exists (`_route_wired`). Binding callbacks
`read_slot_distances`/`save_slot_distances` in `openace_runtime.build_coordinator` (~545), same
`host._persist_candidate` path as `save_path`.

**Fingerprint.** `_slot_fingerprint(d)` = sha256 of `("slot-distances-v1", (unit, slot, head),
repr(topology.heads[head]), repr(topology.units[unit]), _unit_identity(unit), that slot's
feeder_hold_mm/feeder_to_inlet_mm)`. Not included: other slots' wiring, capture_mm/step,
unload_modes, `path_clear_mm`, the binding's `adaptive_config_fingerprint` (speeds, budgets).

**Positions (filament records, never a cache).** A slot openACE leaves out of rest must stay on
record (owner: never lose track). New `LoadedRegistry.parked`: `{route_key: {out_mm, exact}}`,
persisted as document key `parked` through the registry's `on_change` hook (persist before motion,
like `mark_in_transit`). Written: before step 2 (`out_mm = bound, exact=False`), after step 2
(measured), after a hub-behind withdrawal of A (`head_mm[A] - withdrawn`), after any fallback
withdrawal whose end is not rest (`out_mm = None` = unknown). Cleared: slot reaches rest by a
withdrawal of its whole known `head_mm`, or becomes the head's loaded/in-transit record. A
malformed entry reads as "unknown position", never as rest. Rest for learning = no head record and
no parked record for the slot.

**Legacy per-head clearance (`learned_paths`).** Recommend: stop writing it; keep reading it in
exactly two places as a lower bound while a slot has no `head_mm`: the unknown-unknown rollback
(`max(retract_mm, legacy)`, today's `initial_rollback_mm`) and the arrival bound in
`_adaptive_arrive`/`_assist_load`. Leave the document key round-tripped untouched (downgrade
safe); delete in the release after. Reason: the hardware value (1195 > 900) prevents a regression
on the first swap after upgrade, and it can never shorten a withdrawal.

**Config (`[openace]`, whole mm, validated at parse):** `hub_margin_mm` 50 (20..300),
`hub_backoff_step_mm` 25 (5..100), `withdraw_step_mm` 300 (50..300; the per-command cap, replaces
`ROUTE_STEP_MM` of rb24). `retract_mm` stays the unknown fallback. `clearance_extension_mm` (100)
is retired for measuring units (step 4 uses `hub_backoff_step_mm`).

### 2. Swap A -> B on a shared head (code-level)

S0 plan (in `select_destination`, before reservations): read `(hubA, headA)`, `(hubB, headB)`,
`parked[A]`, `parked[B]`. Withdrawal of A, frozen in the recipe:
(a) hubA and headA: `headA - hubA + margin`, `clearance_known=True`;
(b) headA only: `headA` (to rest), `clearance_known=True`;
(c) neither: `max(retract_mm, legacy)`, `clearance_known=False` (today's learning path).
Today's `initial_rollback` (adaptive_flow 274) moves INTO the recipe, so all of A's withdrawal runs
inside the unload stop window (fixes the held-stop "empty after a 0 mm pull-back" record by
construction; rb24-minimal's guard becomes unnecessary). `stage_b = hubB is None and B's position
is known (rest or exact parked) and len(sources) > 1`.

S1 tip shape (record: `in_transit_out(A)`, today). `_automatic_unload(recipe, op,
defer_clearance=True)` runs `_automatic_unload_steps` to the fresh inlet-clear and returns before
`_clearance_retract`. Unload retries (re-seat) unchanged.

S2 `_stage_incoming(B, op, bound)` only if `stage_b` and no held stop (`stop_deferred()`).
`bound = headB` if known else `adaptive_arrival_cap_mm`, minus `parked[B].out_mm`.
1. Persist `parked[B] = (bound, exact=False)`; a failed save skips S2 (log; learning never blocks).
2. Loop of plain measured feeds, 50 mm each (`_edge_feed(B, sub, total_override=50,
   tail_override=0, command_limit=1)`; the inlet stays clear, so an edge is arrival). Before each:
   `_adaptive_check` (session, identity, wiring, abort, deadline) and `stop_deferred()`.
3. Stall = typed contact: the chunk's `NO_PROGRESS` (observed < min(5 mm, 10 %)) or `feed.contact`,
   as `_adaptive_probe` maps it; confirmed by one further 25 mm chunk that also shows no progress
   (rejects a one-off slip; same idea as the nudge). Stall point `s = parked_out + forward`.
4. Outcomes:
   - stall with `forward >= max(preclear_mm, 20)`: back B off `margin` (`_adaptive_backoff(...,
     rollback=True)`, measured); save `hub_mm[B] = round(s - margin)` at once (log "B1: hub 412 mm");
     `parked[B] = (s - backoff, exact)`.
   - stall earlier: not the hub (B's own feeder/spool); withdraw B its measured forward, restore
     `parked[B]`, learn nothing, continue (S4 meets the real problem in the retry ladder).
   - inlet trips: A was not in the shared tube; if B started at rest save `head_mm[B] = s`;
     withdraw B by `PULL_BACK_FRACTION` of forward, record its position, continue.
   - bound reached with no stall: withdraw B its forward, learn nothing, continue.
   - any failure (session, unconfirmed stop, abort): return the reason; `parked[B]` is rewritten
     with the measured out while the reactor still holds it, else keeps the bound.
5. Stop: a held stop seen between chunks ends S2 promptly (<= one 50 mm chunk), backs B off its
   measured forward (a pull-back, finished), then S3, then the stop. A second press is the
   ordinary immediate abort. Link loss: the unit's fault ends the feed; records stand.

S3 withdraw A: `_clearance_retract(recipe)`, commands of at most `withdraw_step_mm`, each measured
and credited (`_adaptive_retract_source`), slot flag and inlet guarded (today's `_auto_guard`).
Then `_take_deferred_stop` (the held-stop decision point, unchanged). Records: (a) `parked[A] =
headA - withdrawn`; (b) parked cleared (rest); (c) `parked[A] = unknown`. Head record stays
`in_transit_out(A)` until S4 writes `mark_in_transit(head, B)`.

S4 advance B: `_adaptive_arrive(B, occupied=A, saved_clearance=True)`, with `source_forward[B]`
counted from B's staged position (not rest) and the arrival bound `headB - parked_out + margin`
(else legacy/cap). B blocked (contact) with forward <= `margin + hub_spring_mm + 25` = blocked at
the hub (A not clear):
- retreat B by its S4 forward + `hub_spring_mm` (hub-jam rule: incoming first; existing code),
- `_extend_occupant_clearance`: A back `hub_backoff_step_mm` (25), measured,
- retry. Bound: A's total withdrawal <= `headA` (rest) and the shared `adaptive_attempts` budget;
  case (c) bound = `adaptive_clearance_mm` as today. Past the bound: the existing failure text,
  and the outer `load_attempts` ladder (pull-back, alternate positions, pause).
- On success save `hub_mm[A] = headA - total_withdrawn_A + margin` (log "A3: hub corrected 380 ->
  355 mm"); `parked[A]` updated.
A block further than that is not A's hub: today's contact handling, the retry ladder, and later
the hub check. B arrives: if this is attempt 1 and B started at rest, pending
`head_mm[B] = s2_forward_before_backoff - backoff + s4_forward` (spec: total from rest), saved in
`_purge_and_commit` after the commit; a part-way start may only extend (`parked_out + forward >
head_mm`) or confirm.

Nothing kills a print: every new failure returns through the existing `_LoadFailure("feed")` ->
`_pause` path; RESUME re-enters `select_destination`, where `_corroborate_persisted` first
withdraws any `parked` slot on this head with `out_mm` past `hubX` (or unknown) before reseating
the occupant (hub-jam rule): exact -> withdraw `out_mm`; unknown/bound -> stepped 50 mm
withdrawals until a step shows no progress, never past the bound.

### 3. Explicit Unload to rest

`unload_head`: withdrawal = `head_mm[X]` minus the extruder reverse already done (tip shaping +
inlet clear, from `unload_status.attempts`), then `PULL_BACK_FRACTION` above 200 mm (the ACE
under-reads reverse). Unknown `head_mm`: `feeder_to_inlet_mm` when declared for the slot, else
`retract_mm`, record `parked[X] = unknown`. `_clearance_retract` steps of <= `withdraw_step_mm`,
measured; a slot-empty reading after >= 90 % of the target ends the walk as "came out of its
unit" (plain note, head empty); earlier it stays today's INSPECT failure. The head is recorded
empty only after a measured withdrawal > 0 (assert in `unload_head`; never after tip shaping
alone). Same distance rule in `_pull_back_for_retry` (today `path_clear_mm` can be 0 there too):
`head_mm[d]`, else this attempt's measured forward x fraction, else `retract_mm`. Stop during the
withdrawal: unload_head keeps "never held" (owner: unchanged) but the outside-print text becomes
"Stopped. Head 4 was not unloaded." with no pause left behind.

### 4. Tests

Changed (why):
- `test_adaptive_select.py` `test_known_swap_without_clearance_learns_only_after_real_finish`,
  `test_saved_distance_swap_unloads_only_a_then_feeds_b_without_discovery`,
  `test_saved_distance_load_stall_backs_target_off_but_does_not_relearn`: per-slot reads/saves
  replace `read/save_learned_path`; call order gains the S2 stage when `hub_mm[B]` is unknown;
  "4 longer retracts" becomes 25 mm steps bounded by `head_mm[A]`.
- `test_adaptive_flow.py` 164 (budget: rollback now in the recipe), 219, 272, 294, 342 (the
  "never lowered" rule inverts: `hub_mm` only shrinks by correction, grows only by a new S2 stall).
- `test_load_retry.py::test_the_retry_pull_back_uses_the_learned_route_when_the_head_was_empty`:
  `head_mm` instead of the head's clearance.
- `test_stop_after_pull_back.py`: the held stop now waits for S3 (A's whole withdrawal).
- `test_stranded_unload.py`, `test_stranded_incoming.py`: parked slots withdrawn first.
- `tests/binding/test_learned_paths.py`: no writes; read-only fallback.
- `tests/model/test_persistence.py`, `tests/klipper/test_adaptive_persistence.py`: feature 5,
  new keys, unknown-path listing; architecture status fixtures if `adaptive_status.learned` changes.
- Port rb24-minimal `test_plain_stop_and_success.py` and its `test_full_extra.py` edits.

New, `tests/coordinator/test_slot_distances.py`, on a `tube_rig` (wip/rb24-routes
`positional_rig` extended: per-slot position, `hub_at`, `head_at`; feeds stall when the other
slot is past the hub, arrive at `head_at`, retracts move position, slot reads empty below 0):
`test_first_load_from_rest_saves_head_mm`, `test_retry_attempt_does_not_save_head_mm`,
`test_reseat_or_stranded_feed_does_not_save_head_mm`, `test_part_way_load_only_extends_head_mm`,
`test_newer_from_rest_measurement_replaces_head_mm`, `test_unload_withdraws_head_mm_in_steps`,
`test_unload_unknown_head_mm_uses_retract_mm_never_zero`,
`test_unload_never_records_empty_after_zero_withdrawal`,
`test_swap_learns_incoming_hub_by_stall_and_backs_off_margin`,
`test_swap_with_both_known_withdraws_only_behind_hub`,
`test_swap_with_head_only_withdraws_to_rest`, `test_swap_unknown_unknown_keeps_adaptive_rollback`,
`test_short_hub_corrects_by_25mm_steps_and_saves`,
`test_hub_correction_bounded_by_head_mm_then_retry_ladder`,
`test_early_stall_is_not_a_hub_and_learns_nothing`, `test_stage_bound_without_stall_learns_nothing`,
`test_stop_during_stage_ends_feed_then_finishes_pull_backs`,
`test_second_stop_during_stage_aborts_at_once_and_records_b`,
`test_link_loss_during_stage_keeps_parked_record`,
`test_resume_withdraws_staged_incoming_before_occupant`,
`test_parked_record_survives_restart`, `test_failed_parked_save_skips_learning_not_the_swap`,
`test_rewire_or_replaced_unit_invalidates_distances`,
`test_speed_or_budget_change_keeps_distances`, `test_legacy_head_clearance_is_a_floor_only`,
`test_non_measuring_unit_keeps_configured_recipe`, plus binding
`test_slot_distances_persist_and_validate` and Klipper `test_learned_distance_log_lines`.

### 5. Owner decisions (2026-11-30) — these override anything above that disagrees

1. **No record = at rest.** A slot with no parked record counts as at rest. A slot-flag
   empty -> present transition (the ACE loaded a fresh spool) clears its parked record and makes
   the next load a clean from-rest load.
2. **How the distances change.**
   - `hub_mm` is per slot, and **chained hubs** are expected (more than 4 slots: A1/A2 may merge
     at one hub and that hub merge with B's at another). The point where slot X meets slot Y can
     differ from where X meets slot Z, so each slot's numbers differ and a single stall only tells
     the merge with that partner. Rule: **keep the measurement furthest from the head** (the
     smallest `hub_mm`). A later stall at a smaller distance lowers `hub_mm`; a stall further
     along is ignored. Withdrawing a slot to its smallest `hub_mm` then clears every merge it
     shares. A step-4 correction (A not clear) lowers it the same way. `hub_mm` never grows from
     openACE's own measurements; a wrongly short value only costs travel time (safe).
   - `head_mm` may **grow** (the hub-to-head tube got longer): a longer measurement from a
     first-attempt load that started at rest or near-rest replaces it. A **shorter** measurement
     replaces it only when the load started from a clean ACE rest (point 1); a shorter one after
     openACE's own approximate withdrawal is ignored. This replaces "latest wins" above.
3. **Stop during S2** as in S2.5: the incoming feed ends within one 50 mm chunk, the pull-backs
   finish, then the stop; a second press aborts at once.
4. **openACE remembers whether each slot is at the hub or at home** (`parked`). Any openACE action
   on a slot waiting at the hub (Unload, spool change/eject, recover, runout of that slot) first
   pulls it the rest of the way home. A load from it feeds only the remaining distance. The status
   contract gains a per-slot position (`"rest"`, `"hub"`, `"unknown"`); the screen shows
   "Waiting at hub" for `"hub"` (and nothing new for `"rest"`). Unknown position is handled as in
   §2 (stepped withdrawals until no progress, bounded).

### 6. Risks and open questions (original proposals, kept for the record)

1. *Slots that never reach a known rest.* After fallback (c) or an unknown-distance Unload a slot
   is "position unknown" and its loads cannot set `head_mm`. Proposal: a slot with no record counts
   as at rest (the ACE's own state after its load); a slot-flag empty -> present transition (spool
   reloaded by the ACE) clears its record; upgrade starts with no records, so every slot learns
   on its next load.
2. *Rest after openACE's own withdrawal is approximate* (ACE reverse under-read, fraction). Proposal:
   it counts as near-rest: later loads confirm or extend `head_mm`, never shrink it; only an
   ACE-established rest may shrink it (healing a shortened tube needs one spool reload).
3. *Stop during S2*: as in S2.5 (prompt end of B's feed, then the two pull-backs finish). Confirm.
4. *Parked filament 1 m+ out of the ACE* (swap behind the hub): the ACE's own eject or the screen's
   spool change would not know. Proposal: any openACE slot action (eject, runout of a parked slot,
   recover) withdraws the parked `out_mm` first; the screen shows "parked behind the hub".
5. *S2 stall vs a soft hub spring*: the merger's `hub_spring_mm` may let B travel on; the confirm
   chunk plus `margin` (50 > spring 30) should cover it; verify on Head 4 before release.
6. *wip/hub-check*: RB-25 parked records name what the check used to guess (`loaded.hub_checked`,
   offset records); when the check is merged it must reuse `parked` rather than add a second
   record type, and `hub_mm` lets it classify a stall at `hub_mm[B] +- margin` as "another slot in
   the hub" before moving bystanders. Not merged now; S4 hands over to the retry ladder only.
7. *Writes per swap* grow by two or three `save_variables` writes (parked A, parked B, distances);
   acceptable (seconds), but none may occur while a print is extruding (all happen at park).

### 7. Implementation notes (wip/rb25, 2026-11-30)

Implemented in `openace/coordinator/slot_distances.py` (SlotDistanceMixin) with hooks in `select.py`,
`adaptive_flow.py`, `unload.py`, `unload_only.py`, `recovery.py`; persistence feature 5 (`slot_distances`,
`parked`); `openace_ui` slot `position` (feature `slot_position`). Judgement calls, pending owner review:
a configured `path_clear_mm` keeps today's recipe; S2 is skipped when no distance store exists; when
blocked at a known hub the incoming slot retreats only to its hub distance + spring (not to rest), so
25 mm corrections stay short pushes; an Unload also takes the head's hub-parked slots home; a slot whose
position is entirely unknown (no bound) is never pulled blind; recover/runout pull-home not wired.
Hardware verification of the acceptance list above is still required.

Review round 1 (2026-11-30): head_mm is learned only from a first attempt starting at rest (no record,
clean-rest mark, or a to-rest withdrawal) or staged from rest, with no retreat beyond a hub back-off; a
hub-parked start (a reverse reading, which the ACE under-reads) never changes it. To-rest withdrawals aim at
rest (the ACE's resting position keeps well over a feeder grip in the unit; owner 2026-11-30): from where
the withdrawal starts (head distance + capture - tip shaping and inlet-clear reverse), as a command
(0.95 share for the under-read). A position reached by a measured reverse is recorded with its upper
bound (for hub checks) and its nearest-rest estimate `low_mm` (all a pull-home withdraws).
Staging writes a narrow bound (<= 200 mm) to disk before each stretch it moves and is skipped unless the
write is confirmed. Every parked slot of the head that may be in the hub (measured past its hub, hub
unknown, or a bound past it), the requested one included, is taken back before the occupant moves (Load,
RESUME, Unload). A bounded slot is pulled back only by its lower bound (never past rest); a bound wider
than 250 mm pauses with plain words instead. The slot-empty flag is always a stop. The S4 correction runs
only for the behind-the-hub plan; the S2 back-off is margin + hub spring; the clean-rest mark is saved
with the parked records.

Review round 2 (2026-11-30): staging re-plans from the live record (a slot taken back from the hub
before the swap starts from where it is now; an approximate position is never staged), and every bound
it writes includes its start's own uncertainty. To-rest withdrawals command `rest_withdraw_fraction`
(0.90) so any real under-read up to 10 % ends at or short of rest; a near-rest start after openACE's own
withdrawal grows `head_mm` only by more than that withdrawal's possible reading error (the record keeps
`back_mm`/`from_mm` for that and for the calibration log). The fast leg covers a share of what is left
from the slot's start. Pull-backs before a load run under the held-stop window. Unload of an empty head
brings its parked slots home. Parked records are validated strictly (a combination this build never
writes reads as an unknown position).

Owner decision N10 (2026-11-30): there is no "pull it back by hand" pause. A slot whose position is not
known, or bounded too widely to withdraw safely, is localized by a bounded forward probe (`_localize`:
S2 mechanics, 50 mm measured chunks, a stall confirmed by a further 25 mm chunk, the same checks between
chunks; an edge feed when the head's sensor is clear, a plain measured feed when another filament is in
the head). Contact: backed off margin + spring, behind the hub (an exact record from its hub distance when
known, else a `clear` record: behind the hub, distance unknown; the screen shows it at the hub). The
sensor: at its head distance when known (then home), else the head's in-transit record names it. The
bound (its width, or `adaptive_arrival_cap_mm`): what was fed comes back. It runs before the occupant
moves (hub-jam order), under the held-stop window, inside and outside a print; a failure pauses through
the usual path and the next press localizes again.

Review round 3 (2026-11-30): a localization writes `clear` only on evidence (a confirmed contact, or its
budget reached with no contact); a stop or a failure keeps the record it had. Its budget is the bound's
width, or the withdrawal that left the slot unknown (`back_mm`, else `retract_mm`), never past the hub
point or head distance when known; each chunk is one command, and a chunk delivering under half its
command is contact (also in staging). A contact counts as the hub only where the hub should be given the
bound; it is recorded where the slot ends (behind the hub). A slot found at an empty head's sensor with
no route known goes back the normal rollback and the action carries on. The fast leg stops at least
150 mm short of the expected sensor, allowing for a near rest's own uncertainty, and is skipped under
300 mm left. An explicit Unload with no route known takes the normal rollback as that slot's rest from
then on (so an upgraded slot learns on its next load; hub and behind-the-hub distances are differences
of two measurements from the same reference). Staged and pulled-back positions keep a range (upper for
hub checks, lower for what a pull-home withdraws). A stop during a localization ends it at the end of
the current 50 mm chunk (owner decision 3, as for staging), then what was fed comes back.

Review round 4 (2026-11-30): a localization contact is taken for the hub only when the slot's start is
bounded narrowly enough to tell the hub from a snag short of it; otherwise it is `clear`. An explicit
Unload with no route known takes the normal rollback's end as the slot's rest only when the head has a
clearance an older build learned and the rollback reached it; else the position is unknown (with how far
it came back). Localizing at an empty head runs to the sensor (it stops the probe; running short there
proves nothing); a slot found there with no route known becomes the head's record and the same request is
planned again as a change from it, in the same command (the adaptive swap's learning path takes it back as
far as the incoming filament needs); within an Unload, or from a bounded start, it goes back what it was fed.
Behind-the-hub pulls command their whole distance. A plain measured feed that stops short is pulled back
(hub-jam rule; the assisted load always did).

RB-27 (2026-11-30, after the Head 4 run where B1 never learned): a load learns from any attempt whose
start is known. An arrival measured from rest by attempt 1 stands when a later attempt of the same load
succeeds (the capture-miss case: B1 reached the sensor at 1697 mm on attempt 1). A retry starts from a
range (previous start + measured forward - the pull-back's reverse reading, off by up to 1 -
rest_withdraw_fraction either way); head_mm is learned from the range's LOWER side when the range is no
wider than 2 x hub_margin_mm, else not at all. Lower is the safe side: a withdrawal home ends short of
rest, the fast leg ends short of the sensor, and a behind-the-hub withdrawal still clears the hub. A
pull-back of a filament that reached the sensor goes home by that arrival, and an Unload with nothing
saved uses this session's measured route (its lower side) instead of the blind normal rollback.

RB-29 (2026-11-30, owner: never published, so no older build): the per-head `learned_paths` cache and
every read of it, OPENACE_SET_CLEARANCE, the RB-25 `upgrade_rest` plan, ignored/retired [openace]
options and schema-0 documents are gone.
