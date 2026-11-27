# Independent review of the recovery catalogue, revision 2

Date: 2026-09-29. Reviewer: Codex.

## Scope and verdict

**Do not implement revision 2 wholesale.** Its main control-flow findings are real, but several proposed “correct programmed recoveries” depend on physical facts the available evidence cannot establish. Some would introduce more hazardous motion than the failure they address.

I reviewed committed `HEAD=d7d451a`, using `git show HEAD:…` and an isolated archive for reproductions. `git diff 2e27bdc..HEAD -- openace klipper config` is empty: these findings apply to the deployed code described in the catalogue. The uncommitted stage-1/2 position-ledger changes are **not** included in this verdict. No production code, existing tests, diagrams, or catalogue were edited.

The inputs were revision 2 of the catalogue, all five workflow JSONs, the three HEAD traces, and—after forming my initial conclusions—the prior adversarial review. References below are **committed HEAD line numbers**, which differ from the working tree in places.

Ten focused reproduction/characterisation tests passed against the isolated HEAD archive: **10 passed in 5.22 s**. A passing reproduction asserts the observed defect or correction, **not** that the behaviour is acceptable. I did not rerun the whole suite or touch a printer. No software-only review can prove a tip, tube, sensor, or feeder behaves as assumed under a physical jam.

## 1. Fix the meaning of “evidence” before adding recovery motion

These distinctions are essential across the catalogue:

- **Stopped** says motion has ended; it does not say where filament ended, whether it broke, or whether it remains gripped.
- **Inlet present** says something operates that switch; it does not identify the source or prove a continuous strand to the nozzle. **Inlet clear** does not prove an empty hotend.
- A completed extruder move is commanded stepper displacement after a barrier, not measured filament extrusion. The new purge report is useful phase/progress evidence, not a nozzle-output sensor.
- A feeder encoder measures at the feeder. It cannot distinguish advancing a continuous strand from pushing a fragment, filling slack, or spilling filament through a disconnected tube.
- A **sampled lower bound** below a threshold cannot establish that actual travel was below that threshold. A high lower bound can establish sufficient movement at the measuring point; the converse does not follow.
- A learned hub-clearance distance and a session forward approach distance are not absolute feeder-to-inlet geometry. Neither alone establishes how much filament remains gripped in the feeder after arbitrary reseating.

“Try programmed recovery first” should mean **execute the permitted recovery decision procedure**, including confirming stops and obtaining evidence. It cannot mean “always perform another filament move.” The procedure must be allowed to conclude that no automatic move is presently justified and pause with a precise instruction.

Likewise, the parking rule needs two explicit terminal states: `parked, evidence …` and `stopped but position/parking unconfirmed`. A disconnect or unconfirmed stop makes guaranteed automatic parking impossible. Do not manufacture a park coordinate to satisfy the wording.

## 2. Highest-priority code findings and omissions

### 2.1 U5 is real, but fix the ownership of motion uncertainty as well as the unload caller

`unload.py:168–172` returns on a failed reverse without stopping. In an adaptive clearance, `select.py:863–880` can immediately retry it. A flow-level reproduction recorded:

```
retract select-2:path:0:0 50
retract select-2:path:1:0 50
stop    select-2:path:1:0:stop
```

The first reverse fault occurred before the second reverse; there was no intervening stop.

There is also a lower-level gap: `drivers/runtime.py:737–744` removes the move after an acknowledgement failure and emits `MOTION_FAULT(stop_confirmed=False)` without installing a driver stop obligation. `_expire_moves` does the same at `runtime.py:845–858`. `_busy_reason` only protects what is still represented (`runtime.py:682–707`). An injected acknowledgement timeout against the real driver left `stop_obligations()==[]`, and another feed was admitted.

**Recommendation:** every accepted-or-possibly-written motion failure must retain uncertainty until a correlated stop resolves it. Make the contract explicit at the driver/executor boundary; do not rely on every caller remembering it. Distinguish definitely-not-submitted rejection from possibly-executed failure. Then repair unload retries to recover/confirm first and carry attributable partial travel only. A motor-error or unresolved motion must never become retryable because its message contains “ACE reverse failed.”

### 2.2 P1/P2/P4/P6 are real; RESUME needs a transaction, not independent flag clearing

I reproduced:

- A fault latched between file commands survives two RESUME attempts; both remain paused. `_prepare_resume` recovers, but `_select` consumes the latch in console context, `_refuse` raises, and `_checkpoint` restores it (`openace.py:1790–1807, 2006–2012, 2057–2061, 2523–2552`).
- A successfully replayed ordinary `M104` retains `_interrupted_start`; vendor RESUME never runs (`openace.py:2089–2101, 2330–2352`). Only the wrapped macro path clears the record automatically.
- Two `_verified_pause` calls run the vendor PAUSE twice while native PAUSE runs once (`openace.py:2227–2261`). The saved vendor resume position can therefore be overwritten.

P4 follows directly from `unload_only.py:132` recording `tool=None`, and `openace.py:2525,2543–2544` treating that as permission to resume without reselecting.

**Required design:** preserve a job-scoped *required print tool*, separate from the last successful tool and from a standalone unload request; a typed replay item (ordinary command versus restartable macro); the first pause's saved print coordinates; and a fault generation being acknowledged. Recover first, acknowledge only the captured fault generation that this pass resolved, replay/reselect once, verify the completion, and only then permit vendor RESUME. A new fault arriving during recovery must survive. “Clear the latch after recovery succeeds” without a generation check repeats the obligation-loss race already fixed elsewhere.

### 2.3 Missing: a load can commit after its inlet becomes clear during purge

A full coordinator selection with the printer simulator made the inlet clear during `finish_load`. Selection returned success and stored a verified load despite the final sensor reading being false.

`select.py:1253–1288` checks arrival/capture execution, but there is no final inlet corroboration before `loaded.set(..., evidence)` at `select.py:977–981`. `capture_feed` checks unit/slot/session evidence, not the head inlet (`edge_feed.py:391–423`). A runout sensor is intentionally quiet during this phase.

**Add a row:** loss/unavailability of head presence after arrival, during capture, purge, or the final barrier. Do not automatically interpret it as an empty head or reuse the earlier arrival evidence as current verification. Confirm stops; preserve source attribution as historical; distinguish an expected target-specific sensor transition from an unexplained one. If the target expects the inlet to stay occupied, refuse verified commit until that invariant is restored. Test both a clear and an unreadable final reading.

### 2.4 Missing: recovery accepts contradictory or unreadable sensor state for already-verified records

`recovery.py:448–454` handles a clear sensor first, then accepts an already-verified loaded record without requiring a usable positive reading. My reproduction set the loaded head's sensor to `None`; `recover('h0')` returned `ok=True` and left it verified. The analogous verified-empty branch also accepts a present/unreadable reading without reconciling the contradiction.

This differs from F2, which concerns an *unknown record*, and from M7, which concerns a *clear reading*. Cover all three sensor values against all load evidence states. Declared sensorless heads remain a separate supported case; a configured sensor becoming unreadable must not silently acquire sensorless semantics.

### 2.5 L3 is real; the cleanup budget must exist before forward motion is admitted

The adaptive path returns on deadline/attempt exhaustion before retreat (`adaptive_flow.py:334–338,416–418`). Overfeed withdrawal can exhaust its remaining command allowance (`select.py:1117–1120`).

However, “reserve one retreat” is insufficient: the required withdrawal may exceed one device command, may need measured catch-up, and needs its own stop-confirmation time. Reserve a bounded **cleanup envelope** before beginning the approach. It must cover the legal withdrawal sequence and stops, be debited globally, and be unavailable after operator abort, lost attribution, changed session, or unresolved stop. If cleanup cannot be established, publish “incoming possibly in hub” and block occupant motion. Do not make deadline expiry a loophole that permits unlimited cleanup.

### 2.6 F6 currently classifies insufficient evidence as physical failure

`load_verification.py:110–119` accepts a sampler with gaps when `reason` is empty, then declares `failed` whenever its lower bound is below the threshold. A reproduction with a 100 mm target, 4 mm lower bound, and one gap produces `failed`. The existing test in `tests/coordinator/test_load_verification_stage1.py:120` pins that decision.

The driver explicitly creates gaps for invalid samples, wrong direction and ambiguous resets without necessarily setting the window-level reason (`drivers/burst_sampling.py:245–282`). Even periodic reads without reported gaps can miss whole bursts; absence of an observed reset is not proof that no reset occurred between reads.

**Keep this metric observational until the failure criterion is qualified.** A high lower bound supports a pass for feeder movement. A low lower bound with missing/reset-ambiguous evidence is unverified, not evidence authorising an unload/reload. Define a separately justified negative criterion with sampling coverage and buffer/slack bounds. The user can choose a conservative pause on inconclusive data, but label it honestly. Do not turn this predicate into five destructive retries unchanged.

### 2.7 Missing: physical progress is discarded on some failure exits

`adaptive.py:512–519` reads the reverse observation only when no earlier failure remains. `_adaptive_backoff` only credits a child when it has no reason (`adaptive.py:440–444`). `_overfeed_retract` similarly breaks on a reason before adding any partial `actual_mm` (`select.py:1126–1131`). Edge-feed exits on a guard/fault before collecting its observation (`edge_feed.py:315–349`).

A move can physically occur and then fail a final sensor, stop, or session check. “No credit for success” must not become “zero displacement in the coordinate ledger.” Retain any attributable partial observation alongside the failure; if displacement cannot be trusted, widen/invalidate the position estimate. Otherwise the proposed absolute floor is computed from a fictitious position and later retries can retract too far.

### 2.8 Missing: ordinary T selection has a broad exception-to-pause path outside the typed refusal policy

`openace.py:1805–1817` catches **any** exception and sends it through `_pause_print_after_failure`. This contradicts `_refuse`'s documented rule that arbitrary vendor exceptions and Klipper safety errors must propagate (`openace.py:2050–2056`). Actual shutdown is separately checked, so this does not defeat a completed Klipper shutdown; it does flatten non-shutdown command/programming errors into retryable-looking swap failures.

Together with P5, there are still two different boundary policies. Unify typed recoverable filament failures, unknown/programming failures, and Klipper safety failures without making all `command_error`s recoverable. In an undeclared macro, simply deleting the unwind branch would reintroduce continuation after a failed tool change.

## 3. Proposed recoveries I would not approve as written

### 3.1 U3: final net retract is not worst-case partial retract

The proposed 27–57 mm “known worst-case” is the **final net sum** of the vendor branches (`openace_printer_zr_ultra.py:130–135`). It is not an observed prefix displacement or a bound on every intermediate position. The same comment gives the PLA sequence: its cumulative position reaches +40 mm before finishing at −57 mm. A failure may occur after forward ramming, after a retract, during cooling, or during the wipe. Re-extruding 57 mm in all those cases does not undo the interrupted macro.

Require a target-owned recovery contract with phase, completed queued E displacement, successful barrier, current mount/park and temperature, and whether the filament is still gripped. Even that displacement is not proof of actual filament position under slip. Without that contract, programmed recovery should confirm stop/heat/state and ask for inspection, not guess a forward distance. This is a safety precondition, not a choice between complying with rule 1 and doing nothing.

### 3.2 U1/M7/M9: the proposed continuity test cannot establish continuity

Extruding while seeing feeder movement can occur with a continuous strand, with a break being pushed together, or while buffer slack is being filled. Seeing no feeder movement can be slack, sampling loss, a clog, or lost grip. It does not select the branches “continuous, unload normally” versus “stub, purge it.” The current target report is commanded extrusion, and the sampler measures at the ACE, not the hotend.

For M7, automatic forward probing can push against an actually loaded extruder whose sensor has failed. For M9, an empty ACE slot does not locate the entire detached tail; it may still span the tube and hub. “No clearance owed for the old tail” needs more than that flag.

Use explicit states such as `source continuity unestablished` and `possible detached filament`. A target may supply a separately qualified stub-clear procedure; do not present generic continuity diagnosis as implemented or proven.

### 3.3 M1: early arrival is not permission to capture and push through a fragment

A short approach is normal when the source starts nearer the inlet. The current reference is a maximum observed forward approach (`adaptive_flow.py:93–101`), not a promised starting coordinate. Early arrival therefore does not identify a fragment. Neither “double purge” nor “one push-through” proves that a detached piece can traverse the merger/gears/nozzle safely or be fully cleared.

Log a route/position anomaly when a known starting datum supports that conclusion. Do not automatically capture/push an unidentified obstruction as a recovery default. Also, “the old filament is confirmed clear” must mean a physically justified merger clearance, not merely inlet clear or a previous successful stop.

### 3.4 M8: failure of the first candidate to clear the inlet does not identify a stuck switch

Unknown-source attribution deliberately tests multiple candidates. Retracting a candidate that is **not** the occupant should leave the inlet present. The proposed “stop after the first source whose measured retract gives no clear edge” would reject ordinary attribution, and “sensor stuck” would be an unjustified diagnosis (`adaptive_flow.py:202–274`).

It is reasonable to prohibit blind attribution against potentially gripped filament, but then say attribution requires operator/target assistance. Do not pretend the first negative candidate test diagnoses the sensor.

### 3.5 M12/L9: recovery after power loss/disconnect must not pull the occupant before clearing the incoming source

M12 explicitly says “old one first, then the new one.” That violates the hub-jam rule when the incoming source may remain in the merger. L9's “pre-clear the occupant … before any forward move” has the same hole unless incoming clearance is established first.

A persisted phase is evidence of **intent**, not completion: power can fail after submission and before the next state write. Recovery needs motion/position uncertainty and involvement of both sources. Do not reverse an unknown-position source simply because the old phase says it was being cleared. If neither ordering can be justified, confirm stops and ask the operator to establish the path. This is also required by the approved stage-5 prohibition on reversing unknown positions.

### 3.6 F2/rule 8: matching sensor levels and the same device do not preserve a coordinate across intervention

An operator can move or cut filament while the slot and inlet switches stay present. A reconnect to the same UID can include a feeder power cycle or manual repositioning. No slot edge plus the same final inlet level is insufficient to prove no change. A small ACE retract used for attribution may itself pull against engaged gears—the condition F1 correctly warns about.

Carry forward the **consumed risk budgets** and historical positions across RESUME, but carry the positions' validity/uncertainty too. Reseating must invalidate the affected datum even when retaining material identity is authorised. Re-establish through a safe known transition or explicit operator confirmation. Never translate identity retention into position retention.

### 3.7 P8: do not silently redefine CLEAR_PAUSE as a physical loading attestation

Today it explicitly reports “pause cleared without retry” (`openace.py:2605–2612`). Making the same command suddenly assert “I loaded the paused tool by hand” is a dangerous compatibility change. It also conflates manual-feed provenance with manually feeding the ACE's source through its tube. The former must disable ACE assist, not restart it.

Preserve the required print tool independently of clearing a coordinator pause. Use the existing explicit destination confirmation, or a newly explicit repair command, to attest source identity. Clearing a retry must not erase the still-unfulfilled T command from the print.

### 3.8 P5/P14: macro declarations and blocking in place are not generic recovery mechanisms

A declaration permits a known unwind/restart contract; it does not make an arbitrary macro restartable. Macros can contain relative moves, stateful accounting, tool changes, and purges already partly completed. Dynamic command construction also defeats a complete static scan. Preserve the fail-closed unprotected case until a supported boundary can safely suspend and resume it.

Blocking a T handler holds the G-code mutex. Ordinary RESUME, heaters, manual repair commands and CANCEL_PRINT can then queue behind the thing they are meant to repair. The abort webhook is not a complete alternate operator interface (`openace.py:2368–2380`). Do not replace the last-resort error path with an indefinite pump loop without a separate, tested control channel, exit protocol, and heater policy.

### 3.9 L2/M2/M3/M6/U4: hard-coded physical treatments are hypotheses, not established recovery recipes

Slower feed, “wiggle,” five 10 mm pulls, ±10 mm contact matching, +15 °C, or “net retract +10 mm” may be useful qualified target procedures. They are not consequences of the current evidence. In particular, repeated contact at the same feeder coordinate does not uniquely distinguish spool drag, branch friction, a merger obstruction, or a fragment; transport compliance can hide the occupant's movement.

Express these as optional experiments/target policies with force/travel/thermal envelopes. Reject motion when either feeder or extruder stop is unresolved. Do not claim location or a clog as a fact; use “suspected” and list the evidence. Five retries remain an upper bound subject to safety, not authority to drive through an exhausted floor.

## 4. Corrections to “what happens today” and scope

| Row | Correction grounded in HEAD |
|---|---|
| **U0** | Too broad. Preflight failures before an operation return directly, without invalidating the head (`select.py:323–336,348–365`). Persist-before-motion failure explicitly restores the old load (`837–840`). Early heater rejection really does lose provenance through abort, reproduced. Separate never-submitted filament motion from possibly executed vendor actions. |
| **U8** | **Incorrect for the production store.** `state_store.py:154–166` validates every read, treats corrupt/incompatible state as no cache, and rejects mismatched fingerprints. `model/persistence.py:53–86` rejects NaN, negative, nonnumeric and >10000 values. Reproduced rejection. A custom callback can violate that contract; safe source geometry also needs a tighter semantic bound. Neither is “corrupt store used unchecked.” |
| **U9** | Zero path clearance can indeed skip long retraction. But verified-empty is a head-content claim, not proof of an empty merger; the next adaptive load has discovery/pre-clear handling (`adaptive_flow.py:197–299`). “The next load hits the old tail” is a possible consequence, not inevitable. A default 900 mm rollback is not proven merger clearance for a route that previously needed 1094–1118 mm. |
| **U12** | The hook is mode-independent (`unload.py:438–450`), but that is not by itself a bug. It assists the vendor's fast tip pulls, whereas `pairs`/`rollback_assist` chooses the **subsequent** clearing phase. Blindly disabling the hook in pairs mode can restore the unassisted pull that motivated it. Define tip-phase versus clearing-phase requirements separately; test inlet edges during the tip macro in both modes. |
| **U13** | `TO_UNIT=1` intentionally ejects for a spool change (`unload_only.py:153–155`). Clamping it to a keep-gripped floor changes that explicit command's purpose. Keep ejection as an explicit exception, not the default retry park. |
| **U13/M13** | RECOVER scans all connected units but commands a 1 mm rollback only on slots actually reporting error, with driver admission checks (`recovery.py:270–286`, `runtime.py:414–429`). It does not retract every unit indiscriminately. Scope it to the recovery resource set, including obligations that predate the current operation—not only current-operation slots. |
| **F7** | Unqualified firmware does not disable finite telemetry or necessarily regulated sampling. The qualification bit gates unloaded assist probes; they fall back to feed probes (`adaptive.py:244–268`, `runtime.py:263–294`). Do not conflate these capabilities. |
| **F8** | A held commit already retains the loaded registry in the ordinary case. `select.py:981` records loaded, then `468–473` returns failure if terminal evidence remains held; this path does **not** call `_fail`/abort. That failure/PAUSE is required by unresolved motion. Improve the outcome to say “load completed; stop recovery required,” not unconditional success. A separate later buffer fault can legitimately invalidate evidence. |
| **F9** | The save result is ignored by selection, but the error is not silent: `_persist_loaded` logs it and sets host `last_error` (`openace.py:888–891`). Retry/warning policy still needs a decision. Disk is conservatively interrupted only if the prior write really succeeded; do not assume an arbitrary failed write is atomic. |
| **P2/P5** | U1 examples are hypothetical future-target cases. The shipped U1 has `SUPPORTED=False` and refuses startup (`openace_adapter_u1.py:18–28`). The ZR ordinary-command replay and undeclared-macro defects are real. |
| **P9** | An unrelated disconnected unit may block needlessly, but an unresolved **printer motion** hold or a source sharing the same hub is not unrelated merely because its tool is absent from the job map. Scope recovery by resource dependencies. Fixing only `_prepare_resume` is insufficient: selection still calls `_unit_stop_refusal(*self.units)` (`select.py:312`). |
| **P10/P11** | Preserve old obligations before every driver replacement, but distinguish obligations already retained by coordinator disconnect handling (`recovery.py:218–225`) from driver-only ones. Initial all-slot reconciliation exists for buffer units (`assist.py:316–329`); it is not a universal reopen-stop policy. Bootstrap stops need fresh-session confirmation and must not let an “opening/ready” transition authorise motion early. |

## 5. Further gaps the revised plan should include

1. **Unmeasured hardware.** L1/F1/U5/U6 rely on measured remaining distance, credit and exact reverse-to-park. ACE1 and future non-measuring units cannot execute those contracts. The deployed unmeasured edge path can issue an entire envelope when no device chunk ceiling is declared (`edge_feed.py:248–256`), not universally 50 mm. Specify bounded commanded uncertainty, semantic native park if supported, or stop-and-request-assistance. Never convert commanded distance into measured position.
2. **The spring margin must not be added on every retry.** L3 still says “forward distance plus 30 mm.” Applied afresh, that recreates the deployed drift (`adaptive_flow.py:423–458`). Set one absolute park target with its datum, then compute each required displacement to that target, respecting uncertainty. The floor is a restriction on future admissible motion, not a value that can be shifted backward when previous travel overshot it.
3. **Rule 5 needs precise wording.** Actual clearance deliberately requires inlet **clear**, after an attributable unload (`unload.py:417`). “No long retract unless the head sensor confirms filament” conflicts literally with U6/U9. State the intended evidence chain: verified source attribution, completed disengagement/fresh clear transition, source retained, stops confirmed, valid route bound. Presence alone is not authorisation to pull against gears.
4. **Recovery while a job is running.** Normal `OPENACE_RECOVER` lacks the explicit job/operation refusals applied to FORGET/EMPTY (`openace.py:2592–2670`), and recovery may move errored slots and reconcile head records. M11 is only the RESUME instance of a broader admission problem. Define which RECOVER phases are read-only, which require verified suspension, and which hold affected resources across yielding work.
5. **Error precedence.** Preserve the original mechanical cause, but make unresolved stop/session change/abort dominate retry eligibility. Today `_adaptive_backoff_once` can keep an earlier reason with `why or 'backoff stop unconfirmed'` (`adaptive.py:506–511`). A safe classifier must inspect structured stop evidence, never reason precedence.
6. **Stop retries still have an extra outer policy.** `_adaptive_stop_completed` calls `_confirmed_stop`, then may call it again with `:retry` (`adaptive.py:398–409`); each executor call already has a retry (`motion_executor.py:388–408`). Document/count the total and avoid token reuse before consolidating. Do not casually remove hardware-proven timeout tolerance while fixing load retries.
7. **Evidence lifetime versus retry lifetime.** Positions and purge provenance need their own validity and phase history. They must survive a failed attempt when justified, but invalidation after a slot edge, driver replacement, operator intervention, or unsampled motion must also survive. Recovery should not “repair” these by copying the old verified load back indiscriminately.
8. **Explicit standalone continuation.** The catalogue says standalone failures raise a G-code error, while coordinator pause can prohibit all future selections (`select.py:308–311`). Define one usable standalone retry command with the same parking/identity semantics, without requiring a fictional print's vendor RESUME. Test it independently of print recovery.

## 6. Diagram corrections

The diagrams are valuable, but they currently mix first-draft issue IDs with revision-2 catalogue IDs. They need a stable mapping before becoming acceptance specifications.

- **All five:** `[L-1]`, `[L-3]`, `[L-6]`, `[P-2]`, `[R-K…]`, `[U-A]` etc. do not consistently reference revision-2 row IDs. For example, adaptive-load's `[L-1]` means budget exhaustion (now **L3**), while its `[L-3]` means retreat drift (now **L2**); pause duplication is **P6**, not `[P-2]`.
- **Overview, `n_preflight`:** “reserve — no motion” hides `_prepare_buffer_selection` issuing stops/reconciliation before ordinary reservation (`select.py:367–386`). Separate pure validation from stopping/assist preparation. Stops are commands, even when no filament is intentionally advanced.
- **Adaptive-load, `ad1 → ad7`:** a known occupant with no saved clearance performs its initial rollback before the first target fast leg (`adaptive_flow.py:296–299`). The current direct edge “saved / learn clearance” skips that distinction. A discovery candidate arriving is an occupant-identification transition, not always terminal target arrival (`395–410`).
- **Load-finish, `L3 → L2`:** “nudge <10 mm, loop” is incomplete: sufficient nudge progress continues; little progress falls through to contact/backoff handling. The fast-leg failure edge should also distinguish physical contact from a safety failure, which does not authorise pull-back.
- **Load-finish, `CAP → C11`:** capture already waits for load temperature before its first extruder step (`select.py:1265–1269`). Showing heat only after capture is physically misleading. Keep the later heat recheck as a separate node.
- **Load-finish, `H2 → abort_unknown`:** a held commit returns a held failure directly, rather than aborting and making the recorded load unknown (`select.py:468–473`). Draw a separate “loaded + unresolved motion” terminal.
- **Pause-resume, `undeclared_macro → print_ended`:** the edge labelled “pause fails (deliberate)” is wrong. `UNWIND_UNPROTECTED` raises even if the pause succeeds (`openace.py:2067–2077`). Separate that refusal path from `_pause_print_after_failure`, which can return inside the undeclared macro.
- **Pause-resume:** native suspend/latch is not yet verified PAUSE/park. An async latch alone leaves the current macro executing until a checkpoint; show that intermediate state. The protected START_PRINT unwind/replay branch is important enough to draw explicitly.
- **Unload, `done`:** “old filament clear” conflates inlet/nip clearance with merger clearance. The zero-clearance branch expressly says the latter is not established (`unload.py:432–435`).
- **Plain feed:** “50 mm chunks” is not true for every ACE1/unmeasured path; show the measured/unmeasured branch or qualify the label.

## 7. Recommended implementation order

1. **Close unsafe continuation first:** accepted-motion failure retains a stop obligation; unload cannot retry before confirmed stop; typed failure eligibility; terminal-operation checks; head-presence loss/unreadability cannot silently become verified load. Preserve the existing stop engine and its tolerated-timeout evidence.
2. **Repair pause/RESUME as one transaction:** once-only pause/park, ordinary-command replay versus macro restart, required-tool preservation, captured-generation acknowledgement, refusal when no resumable state exists, and new-fault injection during every yield. Do not wait for new jam heuristics to fix these dead-ends.
3. **Implement position uncertainty and bounded cleanup:** all moves, partial outcomes, both sources, fixed park targets, conservative feeder retention, shared budgets, and defined unmeasured fallback. Do not deploy a floor that only wraps one adaptive branch while unload/capture/recovery can reverse outside it.
4. **Preserve attribution and identity correctly:** failed-swap record, authorised identity retention, event/session/intervention invalidation, explicit re-establishment, standalone continuation, and persistence crash points. This makes RESUME useful without making it optimistic.
5. **Qualify target recovery contracts:** partial tip-shape/capture/purge phases, gripper coordination and thermal limits. First deploy the safe refusals with actionable manual recovery; add automatic treatments only with evidence for their preconditions.
6. **Promote verification into retry decisions last:** resolve the lower-bound/negative-evidence problem, distinguish commanded extrusion from filament movement, gather real false-positive data, then consume a single shared attempt/physical-risk budget. Five attempts must not multiply inner loops or reset physical limits across RESUME.

For each stage, require flow tests for **fault during the recovery itself**, not just fault then clean recovery: delayed stop confirmation, late sensor edge, operator abort, disconnect/reconnect, second fault, missing measurement, persist failure, and repeated RESUME. Tests must assert command ordering and total physical envelopes, not merely `Outcome.ok` or a final message.

## 8. Reproduction artifacts and results

The isolated source archive and additional tests are outside the repository:

`/home/anselor/openace-review-artifacts/recovery-20260929/head/`

It is an archive of committed HEAD, not a worktree. Imports were checked to resolve to this archive, avoiding the editable-venv mixed-source problem. Extra imports are also resolved relative to its own `tests/klipper/loader.py`.

Files:

- `tests/coordinator/test_review_catalogue.py`
  - `test_reverse_fault_is_followed_by_another_reverse_before_stop` — U5, adaptive workflow trace.
  - `test_loaded_head_sensor_unknown_is_accepted_by_recovery` — missing recovery evidence case.
  - `test_pre_motion_heating_refusal_discards_loaded_provenance` — the real subset of U0.
  - `test_inlet_lost_during_purge_still_commits_loaded` — missing post-arrival evidence case.
  - `test_unit_ack_timeout_drops_motion_without_a_driver_stop_obligation` — injected timeout at the real driver's acknowledgement callback; later motion admitted.
  - `test_low_lower_bound_with_gap_is_classified_as_failure_not_unknown` — F6 evidence gap.
- `tests/klipper/test_review_catalogue.py`
  - `test_idle_latch_survives_two_resume_attempts` — P1.
  - `test_successful_ordinary_line_replay_is_never_cleared` — P2.
  - `test_pause_vendor_macro_runs_again_when_already_paused` — P6.
  - `test_corrupt_cache_is_rejected_on_read` — disproves U8's production-store claim.

Run all ten:

```sh
cd /home/anselor/openace-review-artifacts/recovery-20260929/head
/home/anselor/source/openACE/.venv38/bin/python -m pytest -q -p no:cacheprovider tests/coordinator/test_review_catalogue.py tests/klipper/test_review_catalogue.py
```

Append `::test_name` to either filename to run one reproduction. These are review artifacts, not proposed regression tests to adopt unchanged: defect reproductions intentionally assert today's unsafe/refusing outcome. Convert them to desired invariants when fixing the code.
