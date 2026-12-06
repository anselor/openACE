# PRELOAD-01: load a hand-fed head from a gripped filament

Status: design, revision 3 (2026-12-06; approved for build after the rev-2 review; changes at the end). Docs only. Base: `wip/int-11` at 386c5c1.

## Agreed (owner, through WM+)

Auto-preload for hand-fed ("external") heads, the `openace_ui.heads[]` rows with `feed == "direct"`:

1. WM+ sees filament inserted into an empty hand-fed head and grips it cold (`FORCE_MOVE` 15 mm).
   openACE ignores the sensor trip, as today: an idle trip changes no record. The person saves the
   filament with `OPENACE_SET_FILAMENT HEAD=hN`. WM+ then calls the load below once per gripped head,
   mounted head first, then by head number, one call at a time.
2. A new mode of the existing command, one blocking call:
   `OPENACE_LOAD_DIRECT HEAD=hN GRIPPED=<mm> [ID=<id>] [ORIGIN=preload]`.
3. It reports `openace_progress.operation`, can be stopped through `openace/abort` by id, and a stop
   after filament moved leaves the head uncertain, as today.
4. Feature `"preload"`; WM+ grips only when it is listed.
5. In a pause, only the paused head grips, and it reloads through the normal M600/RESUME path (§4).

## 1. Behaviour

`GRIPPED=` selects the new mode. The head sensor already reads filament, so there is no two-step wait.
`GRIPPED=` with `DONE=` or `PRIME=` is refused (different modes). `TEMP=` keeps its meaning (overrides
the filament's temperature as the new temperature).

**Checks, before anything moves** (each refusal moves and heats nothing; result `failed`):

1. Print state: refused while a print is running **and while paused** (§4).
2. `printer.openace.operation` must be null (no other openACE operation).
3. The head has a hand-fed tool (`_direct_head`, as today) and no unit slot assigned (`feed` is
   `direct`). Its record names no unit slot **in any state**: `load.destination` is None or direct
   (today's `_direct_head` and `_source_conflict` check only `loaded`; an in-transit or uncertain ACE
   record must refuse too). A hand-fed record that is empty, loaded, in transit or uncertain is
   accepted, so the same call is the retry after a failed or stopped preload.
4. The head sensor, read fresh, is `true`. `false` or unreadable refuses.
5. A temperature: the head's filament identity's `nozzle_temp`, or `TEMP=`.
6. `GRIPPED` is finite, `>= 0` and, when the head has `sensor_to_nozzle_mm`, at most that minus 1 mm
   (below a 1 mm push, `_push_mm` would fall back to `load_mm`).
7. `plan = resolve_purge(head, identity, in_print=False, t_new=temp)` is computed here, so the target
   checks see the real numbers: `printer.preflight(("change_tool", "park", "purge", "wipe"))`,
   `plan.mm3` finite and non-negative, and `printer.preflight_load(head, plan.t_new, plan.mm3,
   capture_mm=0)` (temperature against `min_extrude_temp`, `load_mm + capture_mm + purge` against
   `max_extrude_only_distance`, with `capture_mm` 0). Not `_preflight_capture`: it demands the ACE capture settings and
   `extrude`, which this mode never uses.

**Then, as one coordinator operation** (keys `head:hN`, `printer:motion`, like `prepare_direct`):

1. **Position:** pick up / mount the head (`select_head`, verified mounted), then `_park`: the target's
   purge position (save_variables `purge_position`, set to [-13, 285] on this printer).
2. **Heat:** heat to `plan.t_high` and wait for the ready band (PURGE-02 §C: hotter residue purges at
   the higher temperature).
3. **Before the push:** read the head sensor again (clear fails here, nothing pushed, record
   unchanged); arm `_watch_inlet(head)`; quiet the head's runout and path sensors with
   `_quiet_sensor(head, op)` (the ZR-Ultra path switch paused the printer during an extrusion,
   ZRU-M006; Klipper's runout helper acts whenever the toolhead is busy, not only in a print), so a
   quiet failure leaves the record untouched; then persist `loaded.mark_in_transit(head,
   Destination(head), identity)` (a refused save fails here, nothing pushed).
4. **Push, purge, wipe:** `printer.finish_load(head, plan.mm3, op, push_mm=push, step_down_c=...,
   prime_mm3=purge_minimum_mm3, on_step=...)`, exactly the call the ACE load makes (`select.py:2253`).
   It pushes, purges the computed amount, steps down to `t_new` with the 15 mm³ prime when
   `t_high > t_new`, and wipes. `restore_quieted(op)` on every exit, as the ACE load. `push =
   sensor_to_nozzle_mm - GRIPPED`; not measured: the purge macro's `load_mm`, logged once (PURGE-02 §A).
   `GRIPPED` is what WM+ commanded, not measured: filament pushed past the grip makes the push err
   long; a grip that slipped makes it err short by the slip, and the purge covers it.
5. **Record:** `_inlet_continuity_lost(Destination(head), caps)` (a fresh read now, and no clear edge
   since the watch was armed); then
   `loaded.commit_load(head, HeadLoad.loaded(Destination(head), identity, Evidence.TOOLHEAD_SENSOR))`,
   which also sets `last_through`.
6. **Standby:** `heater.idle_standby(...)` as today's `DONE=1`. Outside a print the head's heater goes to
   standby on every end (complete, failed, stopped) once motion has ended; nothing else moves.

**Purge spot.** The purge and wipe happen only inside `finish_load`, at the target's purge position.
The gripped mode never calls `extrude` or the `PRIME=` stepping (`complete_direct`), so there is no
purge anywhere else. If `purge_position` is missing or unreadable the ZR-Ultra target falls back to
`DEFAULT_PURGE_POSITION` (-13, 80), as every ACE load does; no new gate here, but the hardware check
first confirms `target_status.purge_position.source == "saved"`.

**Purge amount** (PURGE-02 §B, outside a print): the colour/material rule from the head's
`last_through` to the new identity, x the head's `purge_multiplier` (ZR-Ultra 0.38), at least 15 mm³.
Logged by `_purge_log`: the klippy log says "openace: head h1: purge 210 mm3, colour formula, same PLA
x0.38"; only the console line is relabelled ("Head 2").

**Stops and failures.** `openace/abort` with the operation's id stops it (`stop_operation`, which needs
`self.operation` set: the binding sets `"openace_load_direct hN"` before the progress row begins).

| Ends during | Record | Result |
|---|---|---|
| checks | unchanged | `failed` |
| position, heat, pre-push read (no filament moved by openACE) | unchanged; the grip still holds it; a new call retries | `stopped` / `failed` |
| push, purge, wipe; unconfirmed motion | in transit (persisted before the push; `abort` leaves it, `recovery.py:180-183`) | `stopped` / `failed` |
| sensor clear now, or a clear edge since the push started | in transit | `failed` |
| step-down prime only (push and purge done) | loaded; note logged, as the ACE load | `complete` |

No result is `paused`: this mode never runs in a print.

## 2. Status

`openace_progress.operation`:

- `kind`: `"load_direct"` (already a `busy.kind` value in `openace_ui`).
- `origin`: `"preload"` only when the call says `ORIGIN=preload` (WM+'s automatic call). Not defaulted
  from `GRIPPED=`: a person pressing Load to retry is not an automatic start. Any other value is
  refused.
- `id`: `ID=` (`_operation_id`), else openACE's own `oa-<session>-<n>`.
- `head`: the head; `source` null; `tool` null.
- `phases`: `position`, `heat`, `purge`. No new phase or step keys: steps `pick_up`, `park`, `heat`,
  `push` ("Pushing the filament to the nozzle of Head 2", the existing head-only wording), `purge`
  ("Purging"). The wipe runs inside `purge`, as in an ACE load.
- `result`: `complete`, `failed` or `stopped`; `message` set with a non-complete result.

No success notice; WM+ closes silently on `complete` (no-success-dialogs). A failure shows `message`.

## 3. Error texts

All through `_say`/`user_text`, so a person reads labels ("Head 2", "A2"), never `h1` or `ace0:1`:

| Case | Text |
|---|---|
| print running | Head 2 cannot be loaded while a print is running. |
| print paused | A print is paused; Head 2 is loaded through the print's filament change, not here. |
| busy | openACE is busy with another operation; try again when it finishes. |
| no hand-fed tool | (existing `_direct_head` text) |
| fed from a unit | Head 2 is fed from ACE A; load it from its slot. |
| record names a unit slot (any state) | Head 2 holds filament from A2, or may; unload it first. |
| sensor clear | Head 2 reads no filament at its sensor. The filament may have slipped out, or the sensor may not be reporting. Insert it until the head grips it, then try again. |
| sensor unreadable | Head 2's filament sensor cannot be read; check it, then try again. |
| no temperature | Head 2 has no filament temperature; set its filament first. |
| bad `GRIPPED` | GRIPPED=<v> must be a length from 0 to <n-1> mm. |
| record not saved | Head 2's record could not be saved; nothing was pushed. |
| `GRIPPED` with `DONE`/`PRIME` | GRIPPED cannot be combined with DONE or PRIME. |
| pick-up | Head 2 could not be picked up: <reason>. |
| heat | Head 2 did not reach <t> °C. |
| filament lost before the push | Head 2 reads no filament at its sensor, so nothing was pushed. The filament may have slipped out, or the sensor may not be reporting. |
| push/purge/wipe | Loading Head 2 did not finish: <reason>. Its filament may be part way in; check the head. |
| sensor clear after the push started | Head 2's sensor read clear during the load (<now / at some point>). The filament may have slipped or broken, or the sensor may not be reporting; check the head. |
| stopped | Loading Head 2 was stopped. |

## 4. While paused: refuse `GRIPPED=`

Decision: **`GRIPPED=` is refused while a print is paused** (as well as while it runs). `LOAD_DIRECT`
without `GRIPPED=`, `LOADED_DIRECT` and `UNLOADED_DIRECT` keep today's paused allowance.

Why, from the code:

- openACE has no RESUME reload for a hand-fed head. `_resume_tool` (`openace.py:348-368`) returns None
  for a hand-fed head: "its sensor decides, and the printer's own resume continues the print"
  (AUD-05 D2). The hand-fed M600 is WM+'s (decision 2026-11-27): WM+ parks, prompts, reloads and
  resumes, and records with `OPENACE_SET_FILAMENT HEAD=` and `OPENACE_LOADED_DIRECT`. Treating
  `GRIPPED=` as "the RESUME reload" would invent a second reload path inside openACE.
- The gripped load would break the paused print: it re-mounts and parks the head (the print's saved
  pause position and its selected head are the printer's), purges by the out-of-print rule instead of
  the print's, and `idle_standby` is skipped in a job, so the step-down/standby heat policy would not
  match the print's temperatures.

So WM+ grips the paused head and runs its own M600 reload; the purge and wipe there are WM+'s (same
X-13 Y285 rule, by co-development). openACE's part is unchanged: the identity and the loaded record.

## 5. Where each piece lives

| Piece | Where |
|---|---|
| `GRIPPED=`/`ORIGIN=` parsing, checks 1-6, progress begin/finish, `self.operation`, standby | `klipper/extras/openace.py` `cmd_LOAD_DIRECT` (new branch before the `done` split) |
| The operation (position, heat, in-transit record, inlet watch, quieted sensors, push/purge/wipe, record, abort) | `openace/coordinator/select.py`, new `load_gripped(head, gripped_mm, identity, temp)` beside `prepare_direct`/`complete_direct` |
| Push length from a given past-sensor length | `openace/coordinator/purge.py` `_push_mm(head, caps, past_sensor_mm=None)`; the ACE load passes nothing (`capture_mm`, unchanged) |
| Purge amount and temperatures | `resolve_purge`, unchanged |
| Push, purge, wipe moves | `printer.finish_load`, unchanged (`openace_printer_base.py:1052`) |
| `sensor_to_nozzle_mm` (80), park = purge position X-13 Y285, purge and wipe macros | ZR-Ultra target and config, unchanged |
| Feature `"preload"` | `openace/binding/ui_status.py` `FEATURES` |
| `origin` comment | `openace/binding/progress_status.py` `begin` |
| Contract | `docs/contracts/openace-status-v1/README.md`: feature `preload`; `origin` wording; `kind` `load_direct` is new in `openace_progress` (until now only an `openace_ui` `busy.kind`); add `OPENACE_LOAD_DIRECT GRIPPED=` to the "Reported for" line (README.md:126); fixture list |
| Fixture `openace_progress.preload.json` (running, `push` step) | generated by `tests/contracts/test_progress_fixtures.py`, never hand-written |
| Diagrams | PRELOAD-01 entry in `docs/diagrams` status and roadmap (proposed) |
| Command reference | `docs/commands.md` `OPENACE_LOAD_DIRECT` row |

Nothing printer-specific enters core: the distance and the purge spot come from the target.

The contract's `origin` wording changes from "present only on an operation openACE started itself" to
"present only on an operation started automatically, not by a person's or the print's request":
`runout_auto_load` (openACE) and `preload` (the screen, after an insertion).

## 6. Tests

- Refusals with no printer call and no heater call: running print, paused print, busy, unit-fed head,
  ACE record loaded / in transit / uncertain, sensor false, sensor unreadable, no temperature,
  `GRIPPED` negative / NaN / above `sensor_to_nozzle_mm - 1`, `GRIPPED` with `DONE` or `PRIME`, unknown
  `ORIGIN`, `preflight_load` problem (push + purge over the extrude-only distance). No ACE capture
  setting is required.
- Retry accepted on a hand-fed record that is in transit or uncertain.
- Happy path call order: select (mounted) -> park -> heat to `t_high` -> sensor read -> watch armed ->
  sensors quieted -> `mark_in_transit` persisted -> `finish_load` with `push_mm = sensor_to_nozzle_mm -
  GRIPPED`, `plan.mm3`, step-down args -> sensors restored -> continuity check -> `commit_load` (sets
  `last_through`) -> standby. No `extrude` call.
- `mark_in_transit` refused: failed, nothing pushed.
- Sensor flicker: a clear edge during the purge with the sensor present again at the end -> `failed`,
  in transit.
- Sensors restored on complete, failed and stopped.
- `sensor_to_nozzle_mm` unset: `push_mm` None, one log line.
- Purge: out-of-print rule x `purge_multiplier`, minimum 15 mm³; hotter `last_through` heats to `t_high`
  and steps down.
- Progress: `kind` `load_direct`, `origin` `preload`, `id` = `ID=` or `oa-...`, phases position/heat/
  purge, steps in order, 1-based labels in every `message`; results `complete`, `failed`, `stopped`.
- `origin` present only with `ORIGIN=preload`.
- Abort by id: during heat -> `stopped`, record unchanged; during the push -> `stopped`, the persisted
  record is in transit; a wrong id is not accepted.
- Failures: pick-up, heat, filament lost before the push (nothing pushed, unchanged), `finish_load`
  failure (in transit), step-down only (loaded).
- Heater goes to standby on complete, failed and stopped outside a print.
- `"preload"` in `features`; the new fixture validates; status stays JSON (`allow_nan=False`).
- The ACE load's push is unchanged (`_push_mm` with no argument uses `capture_mm`).
- Core neutrality test still passes (no product names in core).

Hardware (purges only at X-13 Y285; first confirm `target_status.purge_position.source == "saved"`;
report each purge and whether the waste was cleared): grip by hand
(or WM+) 15 mm, run `OPENACE_LOAD_DIRECT HEAD=h1 GRIPPED=15`: filament reaches first plastic within the
push, purge and wipe at the wiper only, no runout pause, head recorded loaded, heater at standby; then
a stop during the push leaves the head in transit, and the same call loads it.

## 7. Out of scope

- Detecting the insertion and the cold grip (WM+).
- The paused-print reload (WM+'s M600, §4).
- Ordering several gripped heads (WM+ calls one at a time).
- Changing the two-step `LOAD_DIRECT`, `DONE=1`/`PRIME=` or `LOADED_DIRECT`.
- Any user measuring of the grip or push length; `GRIPPED` is what WM+ moved.
- Docking the head after the load (only the heater goes to standby).

## Settled questions (rev 2)

1. `ORIGIN=` stays (it is in the agreed WM+ call shape), with one accepted value, and is not defaulted
   from `GRIPPED=`.
2. The heater goes to standby on every end outside a print, after motion has ended (2026-09-20: nothing
   outside a print needs heat; a retry reheats; matches `DONE=1`).

## Revision 2 changes (independent review of a171d51)

1. The record goes in transit, persisted before the push; `abort` alone left it unchanged. Retries are
   accepted on an in-transit or uncertain hand-fed record.
2. Check 7 uses `preflight_load(..., capture_mm=0)`, not `_preflight_capture`; `resolve_purge` moved
   into the checks.
3. Inlet watch and `_inlet_continuity_lost` at commit; sensor texts give evidence and possible causes.
4. Purge spot worded as the target's `purge_position`, with the Y80 fallback stated and a hardware
   precondition.
5. Runout and path sensors quieted around push, purge and wipe.
6. `GRIPPED` is commanded, not measured: a slip makes the push short by the slip.
7. `GRIPPED <= sensor_to_nozzle_mm - 1`.
8. Any unit-slot record refuses, whatever its state.
9. Contract: `kind` in `openace_progress`, "Reported for" line, fixture generator, diagrams.
10. Purge log example matches the klippy log.
11. Paused refusal text fits any head.

## Revision 3 changes (rev-2 review)

1. The sensors are quieted before the in-transit record is saved: a quiet failure leaves the record
   untouched.
2. Check 7 wording: `load_mm + capture_mm + purge` (with `capture_mm` 0) against the extrude-only
   distance.

## Build notes (code review of 9324cce)

- The unit-fed check (`topology.feed(head) != "direct"`) runs in the coordinator; the unit-record
  check is the coordinator's any-state check only (`_direct_head` skips its own for `GRIPPED=`), so
  neither leaks internal ids.
- The heater goes to standby on every ending once the operation opened (failure, stop, exception),
  keyed on `coordinator.preload_opened`; a refusal during the checks never touches it.
- Unreadable-sensor texts outside a print say "check it, then try again", never "press Resume".
