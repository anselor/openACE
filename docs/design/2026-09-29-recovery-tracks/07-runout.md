# Track 7 — runout, remaining strand and pending replacement

**Status: Codex draft for cross-review, 2026-09-30. Design only; not implemented.**

## Operator requirement — verbatim

> Have we captured expected errors during printing like:
> 1. ACE filament runout (which should be to continue printing until print head runs out. If this is a special state where we can't pull back so the solution is to hold the filament info (don't clear the slot info) but it must be purged if anything needs to be swapped. Up to user to manually remove or let the printer purge it all (configurable). Default to manual remove.
> 2. clog/tangle detection logic? Is that something the ACE/ACE2 even does?
> 3. Filament runout - but then user loads more filament. We should save this special state so we can finish the remaining filament and then load the new filament after we get the head filament sensor empty. (may be more of a future feature rather than error handling. Kind of straddles the line)
> Probably others I haven't thought of.

## Goal

Distinguish **slot empty**, **head sensor empty**, and **path clear for another source**. Let an
established load consume its remaining strand when the target can safely do so, retain its material
and history, and prepare a replacement without driving it into the old strand. Pause with an
achievable instruction when safe continuation cannot be established. Manual removal is the agreed
default; automatic disposal is opt-in and requires a qualified target contract.

Use [the shared evidence rules](00-evidence.md), track 2's pause/RESUME transaction, track 3's
position ledger, track 4's identity/recovery records and track 5's target treatments. This track
adds no second stop engine, pause manager, identity authority or lifecycle manager.

## Catalogue rows and corrections

Primary existing rows: **M9** (runout while printing), **L8** (runout during feed), **P7** (reseat
during standalone repair). Related: M3/M6/M7/M8 (ambiguous obstruction and sensing), F10 (sensor
restoration), P4 (repair changes what RESUME must load).

The historical M9 proposal “same-material stub; reload pushes it through” is not an admission rule.
Neither material equality nor sensor clear proves safe clearance. L8's “load a new spool; redo load”
also needs the old-strand and insertion checks below. P7 retention applies to the open runout repair
episode, including standalone failures; it does not become unconditional retention for every slot.

New **R1–R10** below are track-local proposed catalogue IDs; they do not silently modify the
revision-3 HTML catalogue.

## 1. Records and states

One recovery episode references two distinct material instances, even if both use the same slot:

| Record | Required meaning |
|---|---|
| **Old tail** | Head, original physical source and route version, immutable identity-version reference/material snapshot sufficient to interpret the old load, last established load evidence, loss event, current sensor evidence, grip/position uncertainty, disposal policy and completion evidence |
| **Pending replacement** | Physical source, insertion generation, current identity-store version/tag and any conflict, device/session, presence, autonomous-motion observations, position/grip evidence and admission state |

The old identity is historical provenance, not another editable assignment store. A new RFID tag or
operator edit updates the replacement through the existing overlay and never changes what material
the old tail represents. Non-RFID replacement retains the assignment with a visible “retained; check
material” notice. Source aliases share these records; the frozen job destination remains authoritative.

Episode phases:

- `PRINTING_REMAINING_STRAND`: **“printing remaining strand; feeder no longer grips it.”** This is
  an operational restriction (no authority to retract with the feeder), not a claim that the slot
  flag measured exactly where grip was lost. Entry requires the admission below.
- `TAIL_CLEARANCE_REQUIRED`: tool change requested, inlet cleared, or continuation cannot be proved.
  Remaining filament may still be in the tube, merger, extruder or nozzle.
- `REPLACEMENT_WAITING`: a replacement exists, but cannot advance into the occupied dependency path.
  This can coexist with either phase above.
- `REPLACEMENT_ADMITTED`: old-path clearance and replacement prerequisites are established; normal
  bounded load may begin. This is not yet a successful load.
- `RESOLVED`: disposal/clearance and the required load or explicit abandonment are reconciled.

These are workflow phases, not replacements for the shared physical terminal states. Any pause
reports `PARKED`, `STOPPED_POSITION_UNCONFIRMED` or `STOP_UNCONFIRMED` as actually supported, with
composable blocking flags. A freely moving detached tail is not “parked.” Abandoning the job does
not resolve the occupied path.

## 2. Invariants and admission

1. **Absence is not a diagnosis.** A slot-empty report can be runout, removal, break or a device
   interpretation. Enter remaining-strand mode only for a previously established printing load,
   with usable current head presence, same session/route, no contradictory intervention or fault,
   and a target contract for consuming a detached tail. Otherwise confirm stops and pause.
2. **Stop the feeder, not necessarily the print.** Retire the assist through the shared stop path;
   unresolved stops prohibit continuation. Native suspension may be needed while establishing this
   state. Only the owned pause transaction may continue the file, and never if the user paused or a
   newer fault arrived. Ordinary slicer retractions require target qualification for a detached
   tail; “no ACE reverse” is not proof that every extruder movement is safe.
3. **Retain identity before callbacks yield.** Open runout scope before identity cleanup, preserving
   the current printing strand separately from any replacement. Current load provenance becomes
   detached-tail history, not a verified continuous ACE load and not a manual load.
4. **No feeder recovery of the tail.** No ACE withdrawal, occupant extension or reverse-to-identify
   may act on a strand whose feeder grip is lost. Reinserted filament is a new material instance;
   its grip cannot be used as evidence for the old one.
5. **A clear inlet is a trigger to stop and reconcile, not clearance.** Pause at the qualified head
   runout trigger before continuing print extrusion without controlled supply. Residual filament
   below the switch remains possible. Never load a replacement merely because this switch cleared.
6. **Clear the relevant path before another source enters it.** Manual removal requires an explicit
   scoped confirmation backed by available sensor evidence and the target's physical procedure.
   A configured unreadable sensor is not an empty sensor. No generic CONFIRM/CLEAR_PAUSE acquires
   new meaning. Automatic disposal needs track 5's target contract: outlet/waste handling, temperature,
   bounds, permitted direction, stop conditions and evidence of completion. Extruder step counts
   alone are not proof that a clog or fragment was purged.
7. **Insertion is motion-capable.** [Hardware reference A1](../../reference/ace-hardware.md) describes
   autonomous ACE 2 preload. Do not instruct insertion into a connected occupied route until a
   qualified physical isolation or device-control procedure prevents collision. Host polling and
   sending STOP after insertion are containment attempts, not proof no collision occurred. No
   supported preload-disable or safe SET_PRINTER_STATUS policy is assumed.
8. **All faults still apply.** Unreadable sensors, link loss, device errors, operator abort and
   unknown-scope motion block continuation according to the shared precedence/set rules. Preserve
   every obligation. “Runout” never suppresses a simultaneous suspected tangle or stop failure.
9. **Clear only this episode's generations.** Successful replacement does not clear another head's
   error, a newer fault or a persistence hold. No repeated event/retry/RESUME resets physical budgets.

## 3. Decision table

| ID / condition | Programmed recovery | Result / continuation |
|---|---|---|
| **R1 / M9:** active slot empty, established load still at head | Retain old identity, end feeder assist with confirmed stop, evaluate remaining-strand admission | If admitted, `PRINTING_REMAINING_STRAND`; otherwise pause, position unconfirmed with any stop flags |
| **R2 / L8:** slot empty during approach/capture, load not established | Stop; preserve possible detached incoming strand and occupied-path scope; no reverse using a new spool | Pause for path inspection/removal; no ordinary load retry until clearance established |
| **R3:** inlet clears while consuming tail | Suspend via track 2; confirm relevant stops; retain residual-below-sensor possibility | `TAIL_CLEARANCE_REQUIRED`; manual removal default, optional qualified disposal |
| **R4:** tool change requested before tail finishes, including change to another head | Intercept before ordinary unload or target tool-change recipe; establish clearance required by that target's change contract | Pause for manual removal by default; no automatic long retract. Requesting the same destination is not permission to re-feed it |
| **R5:** replacement inserted while printing remaining tail or paused | Record replacement separately; contain any autonomous motion through existing stop service; invalidate affected route/merger evidence | Pause on unqualified insertion/motion. Keep both records; never resume merely because slot is present again |
| **R6:** replacement identity differs or RFID changes | Preserve old identity; validate replacement against job/material expectations and recipe; request explicit resolution of conflict | Hold replacement admission; same-material replacement still needs path clearance |
| **R7:** restart/reconnect/power loss at any phase | Restore intent, identities, budgets and obligations as historical; re-read hardware and reconcile physical state | No automatic resume or insertion; old tail remains potentially present until re-established/removed |
| **R8:** inlet returns present, chatters, stays present past a disposal bound or becomes unreadable | Stop/hold, bounded re-read where allowed; retain contradiction | No sensor-only source restoration and no endless purge. Manual inspection or target-qualified repair |
| **R9 / P7:** cancellation, job completion, standalone failure or repair | Stop owned actions; preserve unresolved tail/replacement episode and its scoped identity retention | Job intent can end; occupied-path hold remains. Close retention only when the episode is physically resolved |
| **R10:** old path proven clear and pending replacement admissible | Persist conservative intent; use normal load/capture/purge with existing physical and attempt budgets | Commit new provenance only at its normal terminal point; track 2 resumes the required tool, not an unrelated successful repair |

Clog/tangle evidence stays a separate fault class, not a new certain diagnosis: ACE 1 has no qualified
dedicated verdict here; ACE 2 feed/assist errors and motor-versus-decoder disagreement are ambiguous
([reference §8](../../reference/ace-hardware.md)). Do not label an empty slot as confirmed runout
when evidence also indicates obstruction, or apply a push-through treatment based on that label.

## 4. Persistence, publication and restart

Extend track 4's versioned recovery document rather than creating a separate store. Persist both
material-instance references, phase intent, route/session history, obligations, selected disposal
policy and consumed bounds. Write admission/intent before new motion; a failed prerequisite write
pauses a print without that motion. On asynchronous runout, suspend/contain first as necessary; failure
to persist must not allow unrecorded automatic continuation. Do not write every sensor poll.

Publication distinguishes slot inventory from head contents: slot empty + old tail still printing;
replacement present + old tail uncleared; sensor clear + residual path unknown. Use one source of
truth for status, inventory and workflow decisions. A head tail must not inherit the replacement's
new temperature/name from a live slot lookup.

Restart must not manufacture either continuity or clearance. Missing episode data means unknown,
not “tail removed.” Persisted `PRINTING_REMAINING_STRAND` is historical, never authorization to restart
extrusion. Reconnect to the same UID does not restore position. A replacement admitted before a crash
must be revalidated; possibly executed loading stays possibly executed. Downgrade warnings name the
new document paths, following existing feature-level policy.

## 5. Operator decisions and qualification gates

Already stated by the operator: consume the remaining strand when possible; retain filament info;
manual removal is the default; automatic purging is configurable; persist the pending-replacement
situation. These are not reopened as choices here.

- **OD-R1 — delivery scope:** recommend shipping the durable records/manual recovery first, then
  automatic tail consumption and replacement loading after target qualification. Approval is needed
  if that sequencing defers the requested automatic continuation.
- **OD-R2 — replacement insertion procedure:** choose an acceptable hardware procedure if insertion
  cannot be proven safe on the connected occupied route. Recommended initial UI instruction is
  “do not insert yet; clear the old strand first,” with early replacement allowed only through a
  qualified isolated procedure. This limits early replenishment; it must be explicit to the user.
- **OD-R3 — opt-in automatic disposal:** define target/material limits, waste location and accepted
  completion evidence through attended qualification. No generic purge length is proposed as a safe
  default. Until qualified, selecting this policy reports unsupported and retains the manual path.
- **OD-R4 — different-material replacement:** recommend requiring explicit job/material approval,
  never silently treating matching color or slot number as compatibility. Exact substitution policy
  remains a user decision; an unchanged assignment is not proof the inserted spool is unchanged.

Implementation depends on tracks 1–4's evidence/stop/pause/record contracts; automatic disposal also
depends on track 5. It does not require track 6 to reinterpret purge verification as a negative test.
Independent review precedes any hardware test. Run attended standalone tail/removal/insertion tests
with a controlled path first, then an attended runout during printing; no unattended preload experiment.

- **OD-R5 — what "until the print head runs out" means** (Claude review): recommended meaning is
  "print until the head inlet sensor clears, then pause." The stub below the sensor (inlet to gears
  to nozzle) is still gripped by the extruder, but continuing past the clear edge prints with an
  unknown remaining length and under-extrudes at an unpredictable point. The pause leaves a short,
  extruder-held stub: manual removal by default; the opt-in automatic disposal (OD-R3) would purge it.
  Printing beyond the clear edge would need a qualified per-target stub length and is not proposed.

## 6. Fault-during-recovery tests

1. R1 admission matrix: established versus ambiguous load; head present/clear/unreadable; empty versus
   unknown slot; same versus changed session. Only the qualified case continues, with zero ACE reverse.
2. Immediate and delayed stop acknowledgement failures during runout use the common stop engine.
   A still-unconfirmed stop blocks tail consumption; confirmed stops do not imply path clearance.
3. Two records survive repeated removal/insertion and RFID/identity changes. Old-tail recipe and status
   stay on the old identity while slot inventory shows the replacement. Aliased tools do not duplicate them.
4. Mid-tail tool change on same or different head cannot enter the ordinary long-unload path; the
   required destination survives manual repair and RESUME. Same-tool reissue cannot start replacement feed.
5. Fresh head-clear event pauses; remaining gears/nozzle filament is not marked absent. Returning
   presence, a stuck switch and unreadable readings cannot admit a new strand.
6. Emulate autonomous preload immediately on insertion, before a host status poll, while paused and
   while printing. No replacement load is admitted; containment retains possible motion/merger evidence.
   A STOP timeout preserves obligations and never prints “path clear.”
7. Restart at every intent/completion write boundary, including failed writes and record downgrade:
   no lost identity, restored spent budget, automatic extrusion or false empty-head settlement.
8. Abort, disconnect, target action failure and second fault during manual/automatic disposal keep
   the new fault generation, end leases only as evidence allows, and do not replay a partial purge blindly.
9. Automatic disposal partial progress, bounds exhausted and apparent stepper motion without clearance
   all stop with a precise manual instruction; no unbounded purge and no unqualified pushing by replacement.
10. Cancel/end print leaves unresolved tail scope; explicit physical resolution closes it. Unrelated
    idle slot removal retains the pre-existing removal policy. Standalone failure reports an error
    after the same containment; filament faults during printing pause under the shared boundary rules.
11. RESUME cannot bypass unresolved insertion/identity/clearance questions, double-pause or duplicate
    a replacement load. Newer faults and independent holds survive successful continuation.
12. An unrelated tangle, sensor fault or unknown-unit motion cannot be hidden by runout classification;
    same-slot present after reload never restores old-strand continuity.

Gates: model/persistence and driver-contract tests, coordinator/Klipper/architecture suites, then the
full upstream-emulator suite. Hardware tests must establish sensor-to-grip timing, tail behaviour
under normal slicer retractions, and insertion containment for each enabled target/unit generation.

## Explicitly does not do

- No declaration that ACE slot absence proves an empty tube, merger, extruder or nozzle.
- No automatic feeder retraction of a detached tail; no replacement-as-ram to purge a fragment.
- No assumption that STOP prevents future insertion-triggered preload, or that SET_PRINTER_STATUS
  disables it. No ACE 2 result automatically qualifies ACE 1 or another firmware.
- No certain clog/tangle diagnosis from a firmware error, feed counters or a low sampler bound.
- No automatic same-material spare-spool selection/infinite-spool policy, job-map rewrite or new
  identity authority. Those can later consume this track's admission contract.
- No change to pending D1/D2 decisions, no unconditional five reload retries, and no suppression of
  Klipper safety/shutdown handling. These are design additions only, not shipped behaviour.
