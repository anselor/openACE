# D15 reverse-feed qualification — approved 2026-09-18

Scope: supervised OPENACE_QUALIFY stages and today's unknown h0 path. No automatic unload rewrite,
no D10 resume, no new runtime dependencies; Python 3.8 floor. Nothing moves without an operator command.

## Evidence and limits

On 2026-09-18, slot 0 -> slot 3 swap on h0 commanded vendor PLA tip shaping at 250 C, an 88 mm
nip-clearing retract and a bounded 900 mm ACE retract. Inlet stayed present; operator saw green
filament in T0 and no apparent ACE pull. New feed correctly refused. Head stays unknown.
The vendor temperature path worked. Neither nominal tip-shaping net nor MOTION_DONE establishes
filament travel. D9 plus D15 suggest reverse coordination is needed, but do not prove reverse buffer
compliance or identify which move skipped. No nominal 57 mm credit is taken for today's path.

## Command contract and transitions

All later stages require TRIAL=<current id>; source/head is frozen from UNIT/SLOT wiring, no HEAD
argument. A reverse trial is distinct from a forward capture/assist trial, and cannot call its
advance/pair/assist/cleanup stages. Commands never write qualification tokens.

| From | Stage / parameters | Action | To |
| --- | --- | --- | --- |
| none | unload_begin UNIT=ace0 SLOT=0 TEMP=250 LIMIT=145 CONFIRM=1 | Confirm source/path assessment; reserve resources, stop any known owned assist with fresh confirmation, validate prerequisites; no filament/head motion or heating | reverse_ready |
| reverse_ready | unload_pair TRIAL=n MM=d | One extruder retract d, completed printer barrier; revalidate; one ACE retract d with MOTION_DONE and confirmed stop; fresh inlet observation | reverse_ready |
| reverse_ready | unload_finish TRIAL=n CONFIRM=1 | Require fresh clear inlet AND operator assessment that tip has cleared gears; one configured bounded ACE retract, completion + confirmed stop, fresh inlet observation | cleaned |
| reverse_ready or stopped | stop TRIAL=n | Idempotent stop/assist-off confirmation and sensor restore; preserve accounting and obligations | stopped |
| reverse_ready, stopped, cleaned | abort TRIAL=n | Existing qualification-owned stop/uncertainty handling; never silently release | aborted |
| cleaned | resolve TRIAL=n CONFIRM=1 RESULT=clear or filament | Existing fresh-inlet/operator-assessment contract; unavailable stays unknown, present vetoes clear | closed on accepted assessment |
| aborted or stopped with uncertainty | OPENACE_RECOVER | Resolve every ACE/printer stop obligation, close trial; assess loaded state separately | closed only when obligations resolved |

`stop` intentionally cancels continuation. A stopped reverse trial never falls into forward cleanup;
abort/recover closes it. No hidden retry or second extruder half after a partial pair. On a clean
pre-submission refusal the trial can remain reverse_ready only when no state-changing action occurred;
a refusal after either submission stops the trial with its actual accounting intact. No D10 resume.

## Entry and per-stage guards

- Entry requires unknown head and a fresh QUALIFIED inlet-present reading, configured identified
  source, connected unit, no job/unestablished print, no other operation/trial or unresolved motion.
  CONFIRM=1 attests the operator knows this source is physically in the head; it does not verify loading.
- motion_enabled, qualified toolhead sensor, usable bracketed retract + settle_motion, and verified
  change_tool/park evidence are required. Operator establishes mounted head, homing, purge position
  and temperature first. unload_begin does not select, park, home or heat. Reverse quieting/restoration
  uses the existing qualified switch path, including delayed runout cancellation.
- TEMP is an explicit trial-only target for the already tip-shaped path: finite, at least the heater's
  min_extrude_temp and within its configured range. Current target must equal it and observed temperature
  lie within ready_band_c. Freeze TEMP separately from the stored material/nozzle identity (220 C here);
  do not edit filament identity or borrow its print-temperature tolerance for the operator's 250 C trial.
- LIMIT is an integer 1..min(derived envelope, 200), where envelope = configured purge macro load_mm
  + capture_mm + 10, rounded down. Today that permits 145, with NO subtraction for prior nominal moves.
  This is a cumulative commanded-travel limit, not a clearance guarantee. Both motors' attempted reverse
  totals are bounded separately; stop at the limit even if the inlet is still present.
- MM is integer 1..min(capture_step_mm, 5). First physical attempt is MM=1; larger steps require the
  operator's observation of reverse compliance, not the forward capture token. The configured printer
  extrusion-distance limit applies to every extruder primitive. ACE half uses a fixed bounded deadline.
- Before EACH motor submission, settle printer motion and re-read abort, job/motion gates, unit session/
  identity, frozen wiring/filament identity, mounted predicate, park position and thermal readiness.
  Refuse uncertainty, shutdown, disconnect, replacement, lost mount or changed target; never correct
  these by moving/heating. stop/abort remain available regardless of those gates.
- Trial holds head, printer:motion and unit/slot resources across commands. An owned persistent assist
  may be stopped before reservation acquisition under a temporary operation guard; validate other busy
  resources first, stop only that known owner, and acquire atomically without an interleaving motion gap.
  Unknown assist ownership/unconfirmed stop refuses. No D14 assist-off command or reservation weakening.

## Accounting, evidence and failure

Reuse qualification's provisional-before-submit accounting with reverse-specific kind/counters and
unique trial/stage/half-step ids. Only definite pre-submission refusal removes an attempt. Completion
settles its commanded outcome; exceptions/timeouts remain uncertain. Extruder without correlated
completed-barrier evidence holds printer motion; ACE stop uncertainty holds its resources. A failed
pair keeps both unequal totals visible and permits only stop/abort/recovery, never a whole-pair retry.

Each motion stage owns sensor quiet/restore, including partial setup and every failure exit. Status
reports reverse mode, TEMP/LIMIT, individual attempted/completed motor totals, current inlet reading,
source and allowed commands. Head stays unknown throughout. A clear inlet establishes inlet clearance,
not full travel back to the slot. unload_finish does NOT claim slot arrival from MOTION_DONE; operator
assesses the path before resolve. No automatic loaded/empty inference from distances.

## Today's supervised clearing procedure

1. Keep h0 unknown and record green source ace0:0. Review/recover any outstanding stops first; do not
   confirm loaded just to enter. Disable further automatic unload qualification pending this evidence.
2. Operator reconciles vendor active head, homes only as appropriate, parks, and sets/observes the chosen
   trial temperature (250 C only with their approval). Existing 40 mm clear/900 mm cleanup is NOT retried
   as the experiment; do not rerun tip shaping on an unknown tip location.
3. unload_begin with TEMP/LIMIT/CONFIRM. Issue unload_pair MM=1 once. Observe each half: buffer/slack,
   filament motion, clicking, tension. If extrusion skips or reverse compliance is absent, stop; no
   repeated forcing or automatic escalation. Record partial outcome and use abort/recovery plus a
   separately operator-controlled manual clearing method, rather than inventing an automatic fallback.
4. Only if the first pair visibly works, authorize further bounded pairs (up to 5 mm) one command at a
   time, watching the inlet. At clear inlet, stop issuing pairs and retain reverse_ready for
   unload_finish (STAGE=stop cancels continuation). Stop/abort at the cumulative limit if not clear.
   If still present at the limit,
   stop/abort/recover; no automatic extension or new trial to reset the budget without reassessment.
5. Once inlet is clear and operator confirms tip clear of gears, unload_finish may return remaining
   filament through the tube. Read inlet again, inspect path/slot, then resolve with that assessment.
   Report reverse-compliance and clearing results independently from normal unload qualification.

## Tip shaping and future automatic unload

Today's trial starts AFTER tip shaping; it cannot qualify its +E/-E waveform against an idle ACE.
A separate row must observe the full tuned vendor macro's physical forward/reverse travel and heat
behavior with a known loaded path. Its nominal net is not credited until demonstrated. If it skips,
coordinating its individual moves requires a separate design preserving the tuned speed/temperature
waveform; blindly decomposing that macro or adding forward assist to reverse moves is not approved.
Only after reverse trials AND tip-shaping evidence pass should automatic unload adopt a qualified
coordinated sequence, require clear inlet before feed, and retain existing unresolved-stop semantics.

## Implementation and review gate after approval

Extend Trial/transition dispatch, coordinator reverse primitives, adapter thermal/range preflight and
binding parsing/status. Reuse shipped bracketed retract; no new movement macro unless required.
Tests through coordinator + full extra + rendered macros: unknown/present entry, clear/unknown sensor
refusal, source/session/print/thermal guards, exact one-pair wire lengths/order, no nominal-net credit,
bounds including uncertain attempts, late events, stop between halves, failure after extruder completion,
barrier/shutdown holds, sensor restore, finish/resolve evidence and restart/recovery. Existing forward
trial tests must stay green. Record D15 and new pending hardware rows without asserting success.
Run sync_plan_correspondence.py, make lint test (3.8/3.9/3.11/default); teammate review before deployment.
