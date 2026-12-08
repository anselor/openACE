# openACE status and control interface, v1 (`openace-status-v1`)

The generic interface any front end (a touchscreen, a web UI, a script) uses: status objects it
subscribes to through Moonraker `printer.objects.subscribe`, and the commands and endpoints it sends.
Nothing here is specific to one screen product; WonderMaker+ is the first screen built on it. Until
2026-11-29 this was named `wmplus-status-v1`; the content is unchanged. **Status: `openace_ui` and `openace_progress` are implemented**
(`openace/binding/ui_status.py`, `progress_status.py`); `openace_editor` and `openace_dryer` are implemented as described below. The fixtures in this directory are produced
by the code (`tests/contracts/test_ui_status_fixtures.py`), never written by hand.

## Rules for every object

| Field | Meaning |
|---|---|
| `schema` | Integer, `1`. Changes only when a field's meaning changes. |
| `session` | Decimal integer string (`str(printer.openace.session_id)`), the same in all four objects, new for each Klipper start. A different value means everything before is void. |
| `revision` | Integer, +1 only when this object's content changes. An unchanged object is not re-sent. |

No timestamps, counters or diagnostics. Temperatures are whole degrees C. Sources are spelled one way:
`ace0:1` (unit id, slot index from 0) or `external:h0` (a hand-fed head). Never parse `message` text;
branch on `code`. Absent optional keys mean "not applicable", not "unknown".

### Colours (COLOR-01, 2026-12-08)

Every filament `color` in every object is `""` (none) or `"#RRGGBB"`, never more digits; null where a
field says so. Beside it, `transparent` (bool) says the filament is clear: Orca's alpha 0. `transparent` is
false whenever the colour is empty or unknown; it is null only in a `last_through` whose `known` is false.
For clear filament `color` is the recorded RGB (normally `#FFFFFF`): a screen that ignores `transparent`
draws white. Draw a clear swatch (never solid white) and say "Clear" where text shows the colour.
To record clear, send `COLOR=FFFFFF00` (the RGB plus `00`); any 6-digit `COLOR` records an opaque colour,
so a screen that sends back the status `color` of a clear slot must add `00` while `transparent` is true.
The same pair is in `printer.openace` `inventory` and `loaded[].identity` (`docs/commands.md`).
Published `lane_data` (for Orca) carries `#RRGGBB00` for clear. Examples: slot A4 of `openace_ui.idle.json`
(generated) and slot A4 of `openace_editor.live.json`.

### Labels: what a person sees

People do not see `ace0` or `ace0:1`. Each registered unit has a display **letter** (`"A"`, `"B"`, ...)
that openACE owns, saves and publishes, so every front end agrees. A unit takes the lowest free letter
when it is registered and keeps it across reconnects, renames, restarts and the removal of another unit
(remove A and B stays B; the next unit added takes A). A slot's label is the letter and the 1-based
slot number: `ace0` slot index 1 is `"A2"`. The unit's custom `name` is an added description, never a
replacement for the letter. `name` is `""` when there is no description (it is never the internal id);
show "ACE A" alone, or "ACE A - left" when `name` is "left". An editor starts with the field empty.
Ids, keys, `source` values and command arguments are unchanged. Show `label`; send ids. The fields are
present when `"labels"` is in `openace_ui.features`. Every `message` and `detail` openACE writes uses
the labels ("ACE A is disconnected", "Slot A2 is not feeding").

## `openace_ui` — units, heads, routes, ownership, attention

| Field | Type | Meaning |
|---|---|---|
| `config_revision` | int | Bumps when units, wiring or the tool map change. Bind editor reads to it. |
| `busy` | null or object | null: openACE holds no operation (the idle/ownership condition; re-check at dispatch). Otherwise `{kind, head, source, tool}` with `kind` one of `select`, `unload`, `load_direct`, `other` (includes the runout tail purge). |
| `retired_warnings` | list of strings | Up to 8 exact console error texts (without the leading `!! `) that openACE raised for conditions since resolved: the print resumed, the job ended, or an idle load succeeded. Remove a warning from your list when its text equals one of these; leave every other warning alone. A text raised again for a live problem leaves this list at once. |
| `unclaimed_candidates` | int | Number of unclaimed USB candidates with a serial or path. Show Adopt when positive. Full candidates stay in the on-demand editor lookup. |
| `editor_revision` | int | Moves when anything an editor shows changes (filament identities, unit names, discovery candidates, wiring, the configured map). An open editor re-reads its lookup when it moves; progress and busy changes never move it. |
| `features` | list of strings | What this build supports beyond the base contract: `"slot_position"` (`units[].slots[].position`), `"jog"` (`OPENACE_JOG`), `"unit_remove_unmap"` (`OPENACE_UNIT_REMOVE UNIT= UNMAP=1`), `"labels"` (unit letters and slot labels: `units[].label`, `units[].slots[].label`, `heads[].source_label`, and `label` on `openace_editor` units and candidates), `"feed_unit"` (a head's `feed` and `contents` say `unit`, not `ace`, and the maintenance commands are `OPENACE_UNIT_RETRACT` / `OPENACE_UNIT_FEED`; a screen built for this must not pair with a build that lacks it), `"adopt_unit"` (`tool_maps.adopt_unit`, `OPENACE_UNIT_ADOPT` and `slots` on `openace_editor.candidates[]`). `"tip_profiles"` (openACE shapes its own tips: `units[].slots[].tip_profile`, `heads[].tip_profile`, `printer.openace.tip_shaping` and the `OPENACE_TIP_*` commands; see "Tip shaping" below). `"step_message"` (a running `openace_progress.operation.message` is the current step in labels, with `step` its key; `""` = show the active phase's name). `"preload"` (PRELOAD-01, 2026-12-06: `OPENACE_LOAD_DIRECT HEAD= GRIPPED=<mm> [ID=] [ORIGIN=preload]` loads a hand-fed head the screen already gripped, reported in `openace_progress` with `kind` `load_direct`; a screen grips only when this is listed). Show a control only when its name is present; an absent key or name means not supported. |
| `job` | object | `active`: a print owns routing. `paused_tool`: the tool RESUME will retry, or null. `resuming`: null, or where an accepted RESUME is: `"filament"` while openACE retries or re-selects filament, then `"printer"` while the printer's own resume heats and returns to the print; null again when the file is running or the resume failed (feature `job_resuming`). `tools`: the ACTIVE print's map (same row shape as `tools`), present only while a job is active; it can differ from the configured map. |
| `units[]` | list | `id`, `label` (the unit's display letter, `"A"`), `name`, `connected`, `dryer` (has one), `unidentified` (bool: the unit has records but no recorded firmware UID, so it cannot tell whether an attached ACE is it; offer Remove), `error` (why the unit is not connected, in labels, e.g. `"waiting: another ACE is being identified on its USB connection"`; `null` when there is nothing to say), `slots[]`. |
| `units[].slots[]` | list | `index`, `label` (`"A2"`: the unit's letter and the 1-based slot number), `present` (true / false / null = unknown or unit disconnected), `head` (the physical head this slot's tube goes to, or null; independent of any tool), `position` (feature `slot_position`, see below), `tip_profile` (feature `tip_profiles`: the tip profile chosen for this slot, or null), and the filament summary `material`, `color`, `transparent`, `name`, `vendor`, `temp` (see Colours below). |
| `heads[]` | list | `id`, `feed` (`unit` when a filament unit slot is assigned to the head, `direct` when it is fed by hand; was `ace` before 2026-11-28), `state`, `source`, `source_label` (`"A2"` when `source` is a unit slot; null for a hand-fed head or no source), `sensor` (head filament sensor: true / false / null), `can`, and the filament summary of what it holds. |
| `heads[].last_through` | object | PURGE-02 (2026-12-05): the filament last through this head's nozzle, which its next load purges from: `{material, color ("#RRGGBB"), transparent, additional_colors (list of "#RRGGBB"), appearance, nozzle_temp, known}` (`transparent` is null only when `known` is false). Kept through an unload (the residue is still in the nozzle). Unknown (filament openACE did not load, a record that could not be saved, or none yet): every field null and `known` false. |
| `heads[].state` | string | `loaded`, `empty`, `in_transit` (a change is under way or was interrupted; `source` names the only filament that can be in the head; a load of a measured (RB-25) slot that failed after pulling its filament back, with the head sensor reading clear and the slot's position known within a narrow range, leaves the head `empty`, 2026-12-02), `unknown`. |
| `heads[].can` | list | Actions the backend will accept for this head now. `["load", "unload"]` for an ACE-fed `in_transit` head (a Load of the same slot feeds it on; a Load of any other slot of the head first brings the interrupted filament back and withdraws it clear of the hub, then loads; Unload withdraws it); `["unload"]` for a `loaded` one whose sensor does not read clear; else `[]`. An `empty` head accepts a load as before (not listed here). This is the admission fact for a screen: do not also gate on the legacy `openace.loaded[].verified`. A load remembered across a restart is corroborated against the head sensor by openACE when the operation starts. |
| `tools` | object | The CONFIGURED map: tool number (string) to `{head, source}`, plus `blocked` when the route cannot be selected now. `blocked` is omitted when usable. |
| `tools[].blocked` | string | `head_hand_loaded`, `unit_disconnected`, `slot_empty`. |
| `attention` | null or object | The one highest-priority problem needing the operator: `{code, head, source, tool, message, resume, detail}`. `message` is what to show: what happened and what to do, with no internal wording. `detail` is openACE's own account of what failed (may be empty), for a log or an optional "more" view; never show it in place of `message`. `resume` true means RESUME can act on it now; for `unit_disconnected` it is false while the unit is still unplugged and becomes true when it reconnects, so a Resume control should follow it. Cleared when resolved. |
| `attention.code` | string | `feed_failed`, `unload_stuck` (also openACE's purge of filament its slot did not pull back, when the head still reads filament: broken filament or a faulty sensor), `unknown_filament` (a head has filament openACE did not load and could not match to a spool; `message` lists what each slot did), `hand_loaded` (an ACE tool was wanted on a head holding hand-loaded filament: openACE freed it; pull it out, then Resume), `heater_not_ready`, `toolhead_not_ready`, `storage_failed`, `operation_failed`, `assist_runaway`, `stop_unconfirmed`, `unit_disconnected`, `runout` (the spool ran out; the tail was purged; replace the spool and RESUME). `tangle` (the feed path is under tension after a load), `printer_error` (a printer macro failed during a change), `head_empty` (Resume found the printing head empty and nothing says which filament to load: load the head, then Resume; `resume` true). `config_notice` (lowest priority: openACE ignored a setting this version does not use, or a macro it ships is an old copy or was edited. It is the attention only while no print is printing or paused and openACE has no pause or start-up hold of its own; otherwise it is only in `config_notice` below. `message` is one short line, `detail` lists every item in labels, `head` is null, `resume` false; it clears after the config is fixed and Klipper restarts). More may be added; treat an unknown code as a generic problem and show `message`. |
| `config_notice` | null or object | REL-02: the same object as a `config_notice` attention (`{code, head, source, tool, message, resume, detail}`, `head` null, `message` one short line), published whenever there is one, including during a print or a pause, when it is never the attention. A screen may show it in a settings or status corner; it never needs RESUME. |

`tangle` also appears for a pause openACE did not make: the print is paused and the printer's own feed-path switch reads tension on a head fed from a unit (the ZR-Ultra's ZRU-M006). `head`, `source` and `tool` name the filament, `resume` is true, and it stays until the print leaves the pause even after the filament has been freed.

`runout_pending` is a standing notice, not a pause: during a print, a head is `loaded` from an ACE slot that now reads empty (the spool's end has left the ACE; the rest is in the tube). The print keeps running. It carries one extra key, `next`, naming what happens when the tail reaches the head: `"pause"` (purge the tail, pause with `runout`, RESUME after the spool is replaced) or `"load"` (a replacement is already in the slot: purge the tail, load it and continue without RESUME; a failed load pauses with `feed_failed`). The value changes from `"pause"` to `"load"` when filament is inserted in the slot. With `"load"`, optional `next_source` names another slot on the same head that holds the same filament (same maker, material and colour) and reads present: the original slot is still empty and the print will continue on that one (endless spool); the print's `job.tools` then resolve the tool to it. Show `message` for any `next` value you do not know. Fixture: `openace_ui.runout_pending_endless.json`. `resume` is false. Fixture: `openace_ui.runout_pending.json`.

`slot_empty` attention is a standing condition derived from state (a head `in_transit` whose sensor reads filament while its ACE slot reads empty); it is published whoever started the operation that found it, and clears when the state no longer matches. Fixture: `openace_ui.slot_empty.json`.

Live captures from the printer (2026-11-27), not generated: `openace_dryer.live.json` (dryer holding at 45 C), `openace_editor.live.json` (COLOR-01, 2026-12-08: `transparent` added to every `filament` and a clear filament put in slot A4 by hand, matching what the code now publishes).

Fixtures: `openace_ui.idle.json`, `openace_ui.running.json` (a select in progress, head `in_transit`),
`openace_ui.paused.json` (feed failed after retries, RESUME available), `openace_ui.disconnected.json`
(the delta from idle when the unit drops: `connected` false, every `present` null, tools blocked,
attention set).

## Tip shaping (feature `tip_profiles`)

openACE shapes the tip itself before every ACE unload, from the shared recipe
(`docs/reference/tip-shaping-recipe.md`). The existence of `printer.openace.tip_shaping` means exactly
that: a screen does not run its own tip-shaping macro on an openACE-managed head. The old hooks
`_OPENACE_ROLLBACK_ASSIST_ON` / `_OFF` are inert ("openACE shapes its own tips; ignored") for at least one
release; a screen guards its calls on the command being registered.

- `openace_ui`: `units[].slots[].tip_profile` and `heads[].tip_profile`: the profile chosen for that slot
  or hand-fed head, or null (the choice only; what an unload would use also depends on the material).
- `printer.openace.tip_shaping` (example: `openace.tip_shaping.json`): `recipe_version`,
  `profiles_revision` (bumped by any profile or choice change: re-read the moves then),
  `available` / `unavailable_reason`, `profiles[]` (`name`, `label`, `builtin`, `net_retract_mm`,
  `forward_mm`, `reverse_mm`, `unload_temp_c`, `fan` (null), `duration_s`, `in_use_by[]` of
  `{kind: "material"|"slot"|"head", id, label}`; no move lists), `material_map` (material key → profile),
  `last` (`head`, `head_label`, `profile`, `net_mm`, `target_c`, `result` `running`|`done`|`stopped`|`failed`,
  `reason` in plain words) or null.
- Commands: `OPENACE_TIP_PROFILE_SET NAME= [FROM=] [MOVES=] [TEMP=]`, `OPENACE_TIP_PROFILE_DELETE NAME=`,
  `OPENACE_TIP_PROFILE_GET [NAME=]` (one JSON line, with the moves as `"E@F,...,|,..."`),
  `OPENACE_TIP_SELECT MATERIAL=|SLOT=|HEAD= PROFILE=<name>|DEFAULT` (see docs/commands.md). A refusal
  is a plain sentence naming the head ("Head 2: move 1 (50 mm/s) is faster than ...").
- While a stop is being obeyed during a tip shape, the screen can say "Stopping after the current
  move": it takes effect at the next move boundary (up to about 12 s on the slow PLA pull).

## `openace_progress` — the running operation

`operation`: null, or
`{id, kind, head, source, tool, phases: [{key, state}], attempt, of, result, message}`.

- `id`: the `ID=` the screen sent with the command, or openACE's own.
- `phases[].key`, in published order: `position` (dock/mount/move), `heat`, `unload`, `feed`,
  `capture`, `purge`. `state`: `pending`, `active`, `done`, `failed`. Keys only; the screen localizes.
- `attempt` / `of`: the feed retry count.
- `result`: null while running, then `complete`, `failed`, `paused` or `stopped`. `message` is set with
  a non-complete result.
- While running (feature `step_message`, 2026-12-02), `message` says what is happening now, in labels:
  "Homing", "Picking up Head 4", "Moving Head 4 to the purge position", "Heating Head 4", "Unloading
  A2 from Head 4", "Shaping the tip", "Pulling B1 back to ACE B", "Feeding B1 to Head 4", "Loading B1
  into Head 4", "Pushing B1 to the nozzle of Head 4" (PURGE-02, 2026-12-05: the measured push that opens
  the `purge` phase), "Purging" (and for a `detail`: "Pushing B1 again", "Moving Head 4 to another feed
  position", "Moving Head 4 back to the purge position", and during a hub check "Checking B2" for each
  slot it probes). `""` while running means openACE has no
  sentence for this moment: show the active phase's name. The text is cleared whenever a phase starts,
  so it is never left over from an earlier step. Show it as the step line; do not substitute a fallback
  of your own.
- `step` (optional string, 2026-12-02) is the key of that sentence, present only while running and
  only with a non-empty `message`: `homing`, `pick_up`, `park`, `heat`, `unload`, `tip_shape`,
  `pull_back`, `feed`, `repush`, `reposition`, `return`, `hub_check`, `capture`, `push`, `purge`, `free_tail`
  (2026-12-07, RB-31: "Freeing the end of the A2 spool", before a head on a spent spool's tail extrudes). For localizing; ignore
  values you do not know and show `message`.
- `detail` (optional string) says what the active phase is doing when that is more than its name: `"repush"` (a stalled feed backed off 50 mm and is pushing again), `"pull_back"` (a failed attempt's filament is returning to the unit before the next attempt), `"reposition"` (the head is moving to another feed position), `"return"` (the head is coming back to the purge position), `"hub_check"` (a load stopped near the hub of a head several slots feed: the head's other slots are each fed forward and back, one at a time). Absent otherwise; it clears when the phase changes. Ignore values you do not know.
- `stopping` (optional, `true`) is present only while a requested stop is waiting for the tip or the pull-back to finish (see Stop below): say "Stopping after the tip" while `step` is `tip_shape`, else "Stopping after the pull-back". Absent otherwise, and never on a finished row.
- `origin` (optional string) is present only on an operation started automatically, not by a person's or the print's request. `"runout_auto_load"` (openACE): the reload after a runout with a replacement already in the slot; the print reads paused while it runs, RESUME is not needed, and a failure ends in `paused` with `feed_failed` as usual. `"preload"` (the screen, PRELOAD-01): `OPENACE_LOAD_DIRECT ... ORIGIN=preload`, the screen's load of a hand-fed head it gripped after an insertion; never in a print, so it ends `complete`, `failed` or `stopped`. Absent on everything else, including a person's retry without `ORIGIN=`.
- The finished row stays until the next operation starts. Match a result by `session` + `id`.
- `result`: `complete`, `failed` (outside a print, or not resumable), `paused` (RESUME retries) or
  `stopped` (the stop call below named this operation).
- Reported for `OPENACE_SELECT`, in-print `T<n>`, `OPENACE_UNLOAD` and `OPENACE_LOAD_DIRECT GRIPPED=`
  (`kind` `"load_direct"`, `source` and `tool` null, phases `position`, `heat`, `purge`; the wipe runs
  inside `purge`). An in-print change has openACE's
  own id (`oa-<session>-<n>`).
- Also reported while a RESUME waits for the printing head to reach its print temperature: `kind`
  `"resume"`, one `heat` phase, and `message` set WHILE it runs ("Waiting for Head 1 to reach 220 °C").
  It ends `complete`, or `paused` with the reason (the attention row then has `heater_not_ready`).

Fixtures: `openace_progress.idle.json`, `.running.json`, `.retry.json` (second attempt after a
pull-back), `.paused.json`, `.complete.json`, `.push.json` (the `push` step of the purge phase), `.preload.json`
(a gripped hand-fed load at its push).

A slot whose `present` is false carries empty filament fields in `openace_ui`: an empty slot holds
nothing. The last filament's details stay on record and are offered by `openace_editor` (the slot's
`filament`, with `last_known: true`) as the default when editing; they show again when the slot has
filament.

`units[].slots[].position` (feature `slot_position`, 2026-11-30) says where openACE left that slot's
filament: `"rest"` (where the ACE itself leaves it after loading; also every slot openACE has not moved
out of rest), `"hub"` (after a filament change openACE pulled it back only to just behind the shared hub,
so the next change to it is quicker; any openACE action on it first takes it the rest of the way home),
or `"unknown"` (openACE moved it and could not measure where it ended). Show "Waiting at hub" for
`"hub"`; show nothing new for `"rest"`; for `"unknown"` nothing is required. A slot that is the source
of a head is described by that head's row (`heads[].source`), not by `position`. Always one of these
three strings; treat any other value as `"rest"`. Fixture: `openace_ui.slot_at_hub.json`.

## `openace_dryer` — units with a controllable dryer

`units: {"ace0": {state, target, temp, humidity, remaining_min, remaining_s, min, max, max_min, policy, plan}}`, whole numbers; `humidity` is the relative humidity in the box in percent, or null when the unit does not report one (hide the reading then, do not draw "-- %"); a unit
without dryer control is absent. `remaining_s` (optional) is whole seconds and is present only inside the
last hour (show mm:ss from it); above an hour it is null and `remaining_min` is the value to show as h:mm. `state`: `off`, `heating`, `holding`, `error`, `unknown` (no fresh
reading). `min`/`max` are degrees C and `max_min` minutes: the limits a start must respect.
Rebuilt at most every 2 s; it changes when a degree or a minute does.

`policy` (optional, per unit): what the dryer may be set to now. The lowest-temperature material among
the slots that read present sets the ceiling, and a print feeding from the unit lowers what is actually
applied.

| Field | Meaning |
|---|---|
| `limit` | Highest nominal temperature a start may ask for. |
| `limited_by` | The source (`ace0:1`) whose material sets `limit`, or null when the unit's own maximum does. A present slot with no material set counts as the most cautious material. |
| `feeding`, `feeding_limit` | A print is feeding from this unit now; the ceiling applied while it does. |
| `recommended` | The `choices[].material` to preselect, or null. |
| `choices[]` | `{material, temp, effective, minutes, min_min, max_min}`, highest first, only those at or below `limit`. `material` is a stable token (`PLA`, `PVA`, `TPU`, `PETG`, `ABS`, `ASA`, `PA`, `PC`); `temp` is the nominal selection; `effective` is what the unit would be set to right now; `minutes` the default duration of a timer dry; `min_min` the material's usual drying time (a humidity plan's fallback time) and `max_min` the most a humidity plan dries for (twice `min_min`, capped by the unit), both minutes, from the user's drying profile when one is saved. |

Show `effective`; send `OPENACE_DRY UNIT= MINUTES= [MATERIAL=<token> | TEMP=<nominal>]` (neither means
`recommended`). The backend validates against the slots as they are at execution, refuses a nominal
above `limit` naming the limiting slot, applies the feeding reduction itself, and lowers a running dryer
when a print starts feeding from the unit. Fixture: `openace_dryer.policy_mixed.json`.

### `plan` (per unit): humidity drying (DRY-01)

`plan` is null when the unit has no humidity plan, otherwise an object of strings, whole numbers and
null. It changes at most about once a minute. Timer drying (`MINUTES=` alone) is not a plan.

| Field | Meaning |
|---|---|
| `mode` | `until_dry` (stops when the box is dry) or `keep_dry` (dries, then keeps the box dry until a person turns it off). |
| `kind` | `full` (continuous heat, back-to-back 2-hour unit timers), `maintenance` (one 1-hour heat, when the box started within 5 points of the level), or null when not heating. |
| `phase` | `drying`, `settling` (below the level, checking it stays there), `keeping` (Keep dry, heater off), `done`, `stopped`. |
| `level` | The selected level, % RH as it would read at room temperature. |
| `humidity_room` | The box's humidity converted to room temperature (whole %), comparable with `level` whether the heater is on or off; null when the room temperature is not known yet (the box was warm at the start) or there is no reading. Show "Humidity: `humidity_room` / `level` %". When null, show the raw `humidity` with "box warm; target applies once it has cooled". |
| `room_temp` | The room temperature the conversion uses (whole C, taken from a settled box), or null. |
| `target_temp` | The plan's drying temperature. |
| `commanded_temp` | What the unit is set to now: lower than `target_temp` while a print feeds from the unit or a cooler spool sits in it ("Temperature: `temp` / `commanded_temp` °C (lowered while printing)"). |
| `humidity_trend` | `falling`, `rising`, `level` or `unknown`. |
| `elapsed_min` | Minutes of the current drying episode (downtime is never counted). |
| `min_min`, `max_min` | The material's usual time (the fallback) and the maximum, minutes. |
| `run_min` | The length of one unit timer (120, or 60 for a maintenance heat): if the printer loses touch with the dryer it switches itself off within this. |
| `reason` | Why the plan is where it is: `""`, `no humidity reading`, `humidity reading not changing`, `maximum time reached`, `dryer did not start`, `dryer did not heat`, `dryer not reaching its temperature`, `dryer not holding its temperature`, `dryer stopped early`, `dryer did not stop`, `dryer fault`, `dryer status not recognised`, `unit error`, `unit could not be read`, `capped while printing`, `daily heating limit reached`, `replaced`, `stopped`, `a different unit is connected`, `a cooler spool was added`, `resumed after the printer restarted`, `printer shutdown`, `humidity too coarse to judge; dried for the set time`, `levelled off above the selected level`, `internal error`, `unit disconnected`. Treat an unknown reason as plain text. |

Phase lines (never a dialog): `drying` + `full` "Drying (full)", `drying` + `maintenance` "Drying (1-hour
top-up)", `humidity_trend` `rising` early in a full dry "Humidity rising as the spool warms", `settling`
"Checking it stays below `level` %", `keeping` "Keeping dry (heater off)" or, with reason `daily heating
limit reached`, "Keeping dry: daily heating limit reached", `done` "Done: `humidity_room` %" or "Done:
`reason`", `stopped` with `printer shutdown` "Stopped: the printer shut down (a fault such as a heater
problem). Press Start to dry again." No drying with a fault: a plan stopped by a printer shutdown, a dryer fault or unrecognised dryer status, a unit error, a unit disconnect, a start that did not start, heat or reach its temperature, a dryer not holding its temperature or stopped early, or a missing or stuck humidity reading (phase `stopped`, the reason names it) never restarts by itself, not even after a restart; Start begins a new plan, and is refused in words while the fault is still present. Slot errors, an empty slot, runout or a print pause do not stop drying.

Commands: `OPENACE_DRY UNIT= [MATERIAL=|TEMP=] [HUMIDITY=<5-60>] [MODE=until_dry|keep_dry] [MINUTES=<max>]`
starts a plan (`HUMIDITY=` alone means `until_dry`; `MINUTES=` overrides `max_min`) and replaces any plan
the unit has; `OPENACE_DRY_STOP UNIT=` ends it and stops the dryer (always available). A unit without a
humidity reading (ACE 1) refuses a humidity mode in words. `OPENACE_DRY_PROFILE_SET MATERIAL= [TEMP=]
[HUMIDITY=] [MIN_HOURS=] [MAX_HOURS=]` and `OPENACE_DRY_PROFILE_RESET MATERIAL=` edit the user drying
profiles (saved state). Alerts are console lines in words with labels ("ACE B's dryer did not heat (24 °C
after 15 minutes); it may need a power cycle."). Fixture: `openace_dryer.plan.json`.

## `openace_editor` — on-demand editor lookup

Query it (do not subscribe for drawing) on entering an editor, and again when
`openace_ui.editor_revision` moves; `openace_editor.revision` is that same number.

The revision moves exactly once for each real change of this object's content, and never for a
rebuild that changed nothing (a no-op edit, a re-scan that found the same devices, a reconnect that
restored identical data). Since REL-04 it also follows a unit's `connected`, `replacement`,
`observed_device`, `device` and registration (`usb_serial`, `usb_path`): a unit whose link drops moves
it once, and moves it once more when the link comes back. Revisions only increase.

| Field | Meaning |
|---|---|
| `write_fence`, `tool_maps` | Capability flags, `1` when present: every editing command enforces `EXPECT_SESSION` / `EXPECT_REVISION`; the atomic `tool_maps.apply` exists. Enable saves only when advertised. |
| `max_virtual_tools` | How many tool numbers exist (0 .. max-1); allocate an unused one from this, never by guessing. |
| `units.<id>` | `label` (the unit's display letter), `name`, `generation`, `connected`, `usb_serial`, `usb_path`, `device` (the accepted device identity), `observed_device` (what is on the connection now, as text), `replacement` (true only when the observed device is not the accepted one: offer Accept only then), `slots[]`. |
| `units.<id>.slots[]` | `index`, `head` (physical assignment or null), `tools` (configured tools that use this slot: the routes a removal or reassignment affects), `filament`. |
| `heads.<id>` | `feed`, `tools` (configured hand-fed tools on this head), `filament` (for a hand-fed head; null for an ACE-fed one). |
| `filament` | null, or `material`, `color`, `transparent`, `name`, `vendor`, `line`, `color_name`, `temp`, `bed`, `spool_id`. |
| `candidates[]` | Result of the last `OPENACE_UNIT_SCAN`: `device`, `generation`, `usb_serial`, `usb_path`, `claimed_by`, `label` (for an unclaimed row, the letter the unit WOULD get if adopted now, i.e. the lowest free one; for a claimed row, its unit's letter), `slots` (int: how many slots the unit has; for an unclaimed row, the count it will have once adopted, so an adoption page draws exactly that many slot rows with indexes `0..slots-1`). |
| `tools` | The configured map, as in `openace_ui`. |

### Writes and the write fence

Every editing command accepts `EXPECT_SESSION=<openace_editor.session>` and
`EXPECT_REVISION=<openace_editor.revision>`. When given, a write prepared against a different session
or a superseded editor revision is refused with a G-code error before it changes anything. Both are
optional (a console omits them). `EXPECT_CONTEXT=` and `ID=` are accepted and not interpreted.

| Edit | Command |
|---|---|
| Source identity | `OPENACE_SET_FILAMENT UNIT=<u> SLOT=<n> MATERIAL= COLOR=<RRGGBB or RRGGBB00 for clear> TEMP= [BED=] [VENDOR=] [LINE=] [COLOR_NAME=] [NAME=] [SPOOL_ID=]` (a slot needs no HEAD), or `HEAD=<h>` alone for a hand-fed head. `NAME` and the vendor/line/colour-name parts are alternatives. `TEMP_MIN`/`TEMP_MAX` are not stored yet. |
| Unit name | `OPENACE_RENAME_UNIT UNIT= NAME=` |
| Unit adoption | `openace_editor.candidates` refreshes by itself every 10 s (`OPENACE_UNIT_SCAN` forces it); show Adopt for a row with `claimed_by: null`, then `OPENACE_UNIT_ADD UNIT=<new id> USB_SERIAL=<candidate.usb_serial>` (or `USB_PATH=`). A candidate is named by its `usb_serial` (or `usb_path`) from `openace_editor.candidates[]`; openACE binds by that identity itself, so a candidate that has gone away simply does not connect. |
| Unit removal | `OPENACE_UNIT_REMOVE UNIT=<id> UNMAP=1`: unassigns the unit's slots and removes it, one command, no tool numbers. Refused only while a print is active, an operation is running, or a head still holds that unit's filament (the message names the head). Show the person which slots and heads are affected from `units.<id>.slots[]` before they confirm; there is no preview call and no session or revision to pass. After it returns, the unit is gone from `openace_ui.units`; if it is still there with no slots assigned, the second half failed and pressing Remove again finishes it. |
| Unit adoption as one commit (preferred for screens) | In-process: `printer.lookup_object("openace").tool_maps.adopt_unit(expected_revision, request)` with `expected_revision = openace_ui.config_revision` and `request = {"usb_serial": "<candidate.usb_serial>"` or `"usb_path": "<candidate.usb_path>"`, `"name": "" \| "Dry box"`, `"slots": [{"slot": 0, "head": "h3" \| null}, ...]}`. Registers the unit, stores the name and assigns the slots as ONE saved edit, or does nothing: nothing is registered before the call, and a refusal or a failed save leaves the configuration, the revision and the runtime exactly as they were. openACE chooses the unit id (the lowest free `ace<N>`), its letter (the candidate's `label`), its generation (the attached device's) and the tool numbers (the lowest free ones, as `assign_slots` does). `name` empty or absent stores no custom name. `slots` rows may come in any order; a slot not listed, or listed with `head: null`, is unassigned. Refused with nothing changed: `usb_serial`/`usb_path` already used by a registered unit, an unknown head, a slot index outside `candidates[].slots`, the same slot twice, a job in progress. Returns `{"ok", "state": "committed"\|"refused", "reason", "code", "config_revision", "unit", "detail"}`: the `tool_maps.apply` shape and codes plus `unit`, the new unit's id (`"ace1"`) on success and `null` on a refusal, and `detail`, what was done in words. `code` is `"stale_revision"` (revision not current), `"busy"` (an operation is running, or a print is in progress: try again later) or `"refused"` (this request cannot be adopted as given). On success `detail` reads like "ACE B adopted (ace1): B1 -> Head 4, ..." and ends with "unavailable: <why>" when the unit was saved but could not be opened; show that, because `state: "committed"` alone would hide it. After a commit the unit is opened and `openace_ui.units` / `openace_editor.units` carry it. Advertised by `"adopt_unit"` in `openace_ui.features`. Console form: `OPENACE_UNIT_ADOPT USB_SERIAL=<s> \| USB_PATH=<p> [NAME=<text>] [SLOTS=h3,h3,none,h1]` (positional by slot; `none` or empty = unassigned), which honours `EXPECT_SESSION` / `EXPECT_REVISION` and answers `ACE B adopted (ace1): B1 -> Head 4, B2 -> Head 4, B3 unassigned, B4 -> Head 1`. |
| Which head a slot feeds (preferred for screens) | `OPENACE_ASSIGN_SLOT UNIT= SLOT= HEAD=<head>\|none`, or several slots as one edit in-process: `printer.lookup_object("openace").tool_maps.assign_slots(expected_revision, rows)` with rows `{"unit", "slot", "head"}` (`head: null` unassigns). openACE picks and keeps the tool numbers: a slot already in use keeps its tools, moved to the new head; an unused slot gets the lowest free number. A screen never has to show or choose a tool number (owner decision, 2026-11-27). Advertised by `openace_editor.slot_assign == 1`. Same result shape as `tool_maps.apply`. |
| One tool row | `OPENACE_MAP_TOOL TOOL= HEAD= [UNIT= SLOT=]`, `OPENACE_UNMAP_TOOL TOOL=` |
| Several tool rows as one edit | In-process: `printer.lookup_object("openace").tool_maps.apply(expected_revision, changes)` with `expected_revision = openace_ui.config_revision` and rows `{"tool", "head", "unit", "slot"}` or `{"tool", "remove": true}`. All rows are applied and saved together or none; returns `{"ok", "state": "committed"|"refused", "reason", "code", "config_revision"}`. `code` is `""` on success; on a refusal it is `"stale_revision"` (the `expected_revision` was not current), `"busy"` (an operation is running) or `"refused"` (anything else). `stale_revision` and `busy` are decided before anything is built, written or queued, so nothing changed and the same edit may be sent again with the returned `config_revision`; `assign_slots` returns the same shape. Use this when moving a slot that several tools use: a slot's head is derived from its tools, so there is no separate wiring edit. |

Not yet published: temperature min/max per filament.

## Commands

Plain G-code. Each accepts an optional `ID=<[A-Za-z0-9_-]{1,96}>`, echoed in
`openace_progress.operation.id`. A refused command answers with a normal G-code error and changes no
state.

| Command | Status |
|---|---|
| `OPENACE_SELECT TOOL=<n> [ID=]` | exists |
| `OPENACE_UNLOAD HEAD=<h> [ID=]` | exists |
| Stop: Klipper webhook `openace/abort` with `{"id": "<operation id>", "reason": "..."}`, or in-process `printer.lookup_object("openace").stop_operation(id, reason)` → `{"accepted", "reason"}`. Refused unless that operation is the one running. Not a G-code command: a running operation holds the G-code mutex, so a G-code stop would queue behind it. Outcome: `result: "stopped"`. Optional `"intent": "pause"` (in-process: third argument): the person pressed Pause while a filament change was running. It is the same stop (a queued PAUSE would wait for the whole change, up to three minutes); the print ends paused with the change unfinished, the attention reads "Paused during a filament change. Press Resume to finish the change and continue the print." with `resume` true, and Resume finishes the change. Use it for the Pause control whenever `openace_progress.operation` is a running selection of a print, not only during a Resume redo. Finish the pull-back first (2026-11-29): `"intent": "pause"` and a second value, `"intent": "stop"` (an operator stop, worded as the plain stop), also ask that a change which is pulling the old filament back finishes that pull-back before it stops, so the filament is not left half way out. The change then stops before anything of the new filament moves, with the head recorded empty, and Resume loads the new filament. Tip shaping (UX-07, 2026-12-07): a request held while the change is shaping the tip of the old filament (`step` is `tip_shape` from the moment the change opens its tip window, before the tip heat) lets the tip finish and then stops WITHOUT the pull-back; if no tip segment has started yet (the tip heat), it stops at once and nothing is shaped. The old filament stays in the head with its shaped tip, and Resume pulls it back without shaping it again (unless something pushed the filament forward since) and finishes the change. A Stop followed by a cancel leaves the head loaded that way; the next change or unload of that head pulls it back. Anywhere else in the change (position, heating, feed, capture, purge), and in every other operation, the stop is immediate as before. No `intent` is always the immediate stop. A second request for the same operation while the first is being held stops at once: send it when the person presses again. The same thing for a stop without an id (a print's Stop): `{"reason": "...", "finish_unload": true}`, in-process `abort_operation(reason, finish_unload=True)`; without the field it is immediate. Both webhook replies carry `"deferred": true\|false` (`{"aborting", "reason", "deferred"}`) and `stop_operation` returns `{"accepted", "reason", "deferred"}`: true means the stop is held until the tip or the pull-back ends. While it is held, `openace_progress.operation.stopping` is `true` ("Stopping after the tip" while `step` is `tip_shape`, else "Stopping after the pull-back"); the key is absent at every other time, including on the finished row. A held stop waits for ONE pull-back only: it never waits through an unload retry or through forward motion (a stop pressed while a stranded filament is being fed back to the head is immediate). If that pull-back fails by itself, the stop wording is withdrawn and the attention reports the real fault. A second request while `stopping` is true stops at once: keep the control live. | exists |
| `OPENACE_SET_FILAMENT`, `OPENACE_MAP_TOOL`, `OPENACE_UNMAP_TOOL`, `OPENACE_UNIT_ADD`, `OPENACE_UNIT_REMOVE`, `OPENACE_RENAME_UNIT` | exist |
| `OPENACE_LOAD_DIRECT HEAD=<h> DONE=1 PRIME=<mm>` | exists |
| `OPENACE_JOG HEAD=<h> MM=<signed> [SPEED=<mm/s>]` — short extrude or retract on the mounted head, idle or paused, at most 50 mm (retract at most 10 mm on a head holding ACE filament); openACE runs the ACE feed assist for an extrude on an ACE-fed head. Detect it by `OPENACE_JOG` in `printer.gcode.commands` | exists |
| `OPENACE_LOADED_DIRECT HEAD=<h>` — records a hand-fed head loaded after a load the caller performed itself; moves and heats nothing; refused while the head sensor reads clear | exists |
| `OPENACE_UNLOADED_DIRECT HEAD=<h>` — records a hand-fed head empty after its filament was pulled out by hand; refused while the head sensor still reads filament | exists |
| `OPENACE_DRY UNIT= TEMP= MINUTES= [ID=]`, `OPENACE_DRY_STOP UNIT= [ID=]` — answer when the unit acknowledges (or a G-code error). Start is refused while the dryer is active or faulted. The spool is never rotated. | exists (not yet run on hardware) |

Pause, resume and cancel are the printer's own `PAUSE`, `RESUME` and `CANCEL_PRINT`, which openACE
wraps. There is no separate openACE cancel port.

## Continuing a saved print after a power loss

Owner decision, 2026-11-28: restore the map, select the tool that was printing, continue. Nothing is
proved beforehand; if the filament was changed while the printer was off, the normal check finds it
and the print pauses.

Save with the recovery record, from `printer.openace.job` while the print is active (at print start,
and `current_tool` again after each tool change):

| Field | Use |
|---|---|
| `job.source` | Begins with `default` (`default`, `default_frozen`): restore with `OPENACE_JOB_MAP DEFAULT=1`. `override`: use `pairs`. |
| `job.pairs` | `[[sliced, virtual], ...]`: restore with `OPENACE_JOB_MAP MAP="<that list as JSON>"`. |
| `job.current_tool` | openACE's tool number of the last successful selection in this print, or null. |

On Continue, once `print_stats` shows the recovered print as printing or paused and before the first
recovered file line: `OPENACE_JOB_MAP ...`, then `T<current_tool>`. Selecting the tool the mounted
head already holds moves no filament; it turns the ACE feed assist on, which an ACE 2 needs before
the extruder can pull. A second `OPENACE_JOB_MAP` for the same job is refused as already established;
on a retry send only the `T` line.

## Units that are not an ACE on USB

Nothing else exists today; these two rules keep a later unit type from being a breaking change.

- `generation` is a driver id. `"ace"` and `"ace2"` are the values today; treat any other value as an
  opaque name to display, not as an error.
- `usb_serial`, `usb_path` and the USB fields of `candidates[]` describe a USB-attached unit. A unit
  attached another way will not have them; do not require them to show or manage a unit.
