# openACE screen status contract, v1

Status objects a touchscreen (WM+) subscribes to through Moonraker `printer.objects.subscribe`, and
the commands it sends. **Status: `openace_ui` and `openace_progress` are implemented**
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

## `openace_ui` — units, heads, routes, ownership, attention

| Field | Type | Meaning |
|---|---|---|
| `config_revision` | int | Bumps when units, wiring or the tool map change. Bind editor reads to it. |
| `busy` | null or object | null: openACE holds no operation (the idle/ownership condition; re-check at dispatch). Otherwise `{kind, head, source, tool}` with `kind` one of `select`, `unload`, `load_direct`, `other` (includes the runout tail purge). |
| `unclaimed_candidates` | int | Number of unclaimed USB candidates with a serial or path. Show Adopt when positive. Full candidates stay in the on-demand editor lookup. |
| `editor_revision` | int | Moves when anything an editor shows changes (filament identities, unit names, discovery candidates, wiring, the configured map). An open editor re-reads its lookup when it moves; progress and busy changes never move it. |
| `job` | object | `active`: a print owns routing. `paused_tool`: the tool RESUME will retry, or null. `tools`: the ACTIVE print's map (same row shape as `tools`), present only while a job is active; it can differ from the configured map. |
| `units[]` | list | `id`, `name`, `connected`, `dryer` (has one), `slots[]`. |
| `units[].slots[]` | list | `index`, `present` (true / false / null = unknown or unit disconnected), `head` (the physical head this slot's tube goes to, or null; independent of any tool), and the filament summary `material`, `color`, `name`, `vendor`, `temp`. |
| `heads[]` | list | `id`, `feed` (`ace` or `direct`), `state`, `source`, `sensor` (head filament sensor: true / false / null), `can`, and the filament summary of what it holds. |
| `heads[].state` | string | `loaded`, `empty`, `in_transit` (a change is under way or was interrupted; `source` names the only filament that can be in the head), `unknown`. |
| `heads[].can` | list | Actions the backend will accept for this head now. Today: `["unload"]` for an ACE-fed `in_transit` head, or a `loaded` one whose sensor does not read clear; else `[]`. This is the admission fact for a screen: do not also gate on the legacy `openace.loaded[].verified`. A load remembered across a restart is corroborated against the head sensor by openACE when the operation starts. `in_transit` never enables anything that needs empty or loaded. |
| `tools` | object | The CONFIGURED map: tool number (string) to `{head, source}`, plus `blocked` when the route cannot be selected now. `blocked` is omitted when usable. |
| `tools[].blocked` | string | `head_hand_loaded`, `unit_disconnected`, `slot_empty`. |
| `attention` | null or object | The one highest-priority problem needing the operator: `{code, head, source, tool, message, resume}`. `resume` true means RESUME retries it. Cleared when resolved. |
| `attention.code` | string | `feed_failed`, `unload_stuck`, `unknown_filament`, `heater_not_ready`, `toolhead_not_ready`, `storage_failed`, `operation_failed`, `assist_runaway`, `stop_unconfirmed`, `unit_disconnected`, `runout` (the spool ran out; the tail was purged; replace the spool and RESUME). `tangle` (the feed path is under tension after a load), `printer_error` (a printer macro failed during a change). More may be added; treat an unknown code as a generic problem and show `message`. |

`tangle` also appears for a pause openACE did not make: the print is paused and the printer's own feed-path switch reads tension on a head fed from a unit (the ZR-Ultra's ZRU-M006). `head`, `source` and `tool` name the filament, `resume` is true, and it stays until the print leaves the pause even after the filament has been freed.

`runout_pending` is a standing notice, not a pause: during a print, a head is `loaded` from an ACE slot that now reads empty (the spool's end has left the ACE; the rest is in the tube). The print keeps running. It carries one extra key, `next`, naming what happens when the tail reaches the head: `"pause"` (purge the tail, pause with `runout`, RESUME after the spool is replaced) or `"load"` (a replacement is already in the slot: purge the tail, load it and continue without RESUME; a failed load pauses with `feed_failed`). The value changes from `"pause"` to `"load"` when filament is inserted in the slot. With `"load"`, optional `next_source` names another slot on the same head that holds the same filament (same maker, material and colour) and reads present: the original slot is still empty and the print will continue on that one (endless spool); the print's `job.tools` then resolve the tool to it. Show `message` for any `next` value you do not know. Fixture: `openace_ui.runout_pending_endless.json`. `resume` is false. Fixture: `openace_ui.runout_pending.json`.

`slot_empty` attention is a standing condition derived from state (a head `in_transit` whose sensor reads filament while its ACE slot reads empty); it is published whoever started the operation that found it, and clears when the state no longer matches. Fixture: `openace_ui.slot_empty.json`.

Live captures from the printer (2026-11-27), not generated: `openace_dryer.live.json` (dryer holding at 45 C), `openace_editor.live.json`.

Fixtures: `openace_ui.idle.json`, `openace_ui.running.json` (a select in progress, head `in_transit`),
`openace_ui.paused.json` (feed failed after retries, RESUME available), `openace_ui.disconnected.json`
(the delta from idle when the unit drops: `connected` false, every `present` null, tools blocked,
attention set).

## `openace_progress` — the running operation

`operation`: null, or
`{id, kind, head, source, tool, phases: [{key, state}], attempt, of, result, message}`.

- `id`: the `ID=` the screen sent with the command, or openACE's own.
- `phases[].key`, in published order: `position` (dock/mount/move), `heat`, `unload`, `feed`,
  `capture`, `purge`. `state`: `pending`, `active`, `done`, `failed`. Keys only; the screen localizes.
- `attempt` / `of`: the feed retry count.
- `result`: null while running, then `complete`, `failed`, `paused` or `stopped`. `message` is set with
  a non-complete result.
- `detail` (optional string) says what the active phase is doing when that is more than its name: `"repush"` (a stalled feed backed off 50 mm and is pushing again), `"pull_back"` (a failed attempt's filament is returning to the unit before the next attempt), `"reposition"` (the head is moving to another feed position), `"return"` (the head is coming back to the purge position). Absent otherwise; it clears when the phase changes. Ignore values you do not know.
- `origin` (optional string) is present only on an operation openACE started itself. `"runout_auto_load"`: the reload after a runout with a replacement already in the slot; the print reads paused while it runs, RESUME is not needed, and a failure ends in `paused` with `feed_failed` as usual. Absent on everything a person or the print asked for.
- The finished row stays until the next operation starts. Match a result by `session` + `id`.
- `result`: `complete`, `failed` (outside a print, or not resumable), `paused` (RESUME retries) or
  `stopped` (the stop call below named this operation).
- Reported for `OPENACE_SELECT`, in-print `T<n>` and `OPENACE_UNLOAD`. An in-print change has openACE's
  own id (`oa-<session>-<n>`).

Fixtures: `openace_progress.idle.json`, `.running.json`, `.retry.json` (second attempt after a
pull-back), `.paused.json`, `.complete.json`.

A slot whose `present` is false carries empty filament fields in `openace_ui`: an empty slot holds
nothing. The last filament's details stay on record and are offered by `openace_editor` (the slot's
`filament`, with `last_known: true`) as the default when editing; they show again when the slot has
filament.

## `openace_dryer` — units with a controllable dryer

`units: {"ace0": {state, target, temp, remaining_min, min, max, max_min}}`, whole numbers; a unit
without dryer control is absent. `state`: `off`, `heating`, `holding`, `error`, `unknown` (no fresh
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
| `choices[]` | `{material, temp, effective, minutes}`, highest first, only those at or below `limit`. `material` is a stable token (`PLA`, `PVA`, `TPU`, `PETG`, `ABS`, `ASA`, `PA`, `PC`); `temp` is the nominal selection; `effective` is what the unit would be set to right now; `minutes` the default duration. |

Show `effective`; send `OPENACE_DRY UNIT= MINUTES= [MATERIAL=<token> | TEMP=<nominal>]` (neither means
`recommended`). The backend validates against the slots as they are at execution, refuses a nominal
above `limit` naming the limiting slot, applies the feeding reduction itself, and lowers a running dryer
when a print starts feeding from the unit. Fixture: `openace_dryer.policy_mixed.json`.

## `openace_editor` — on-demand editor lookup

Query it (do not subscribe for drawing) on entering an editor, and again when
`openace_ui.editor_revision` moves; `openace_editor.revision` is that same number.

| Field | Meaning |
|---|---|
| `write_fence`, `tool_maps` | Capability flags, `1` when present: every editing command enforces `EXPECT_SESSION` / `EXPECT_REVISION`; the atomic `tool_maps.apply` exists. Enable saves only when advertised. |
| `max_virtual_tools` | How many tool numbers exist (0 .. max-1); allocate an unused one from this, never by guessing. |
| `units.<id>` | `name`, `generation`, `connected`, `usb_serial`, `usb_path`, `device` (the accepted device identity), `observed_device` (what is on the connection now, as text), `replacement` (true only when the observed device is not the accepted one: offer Accept only then), `slots[]`. |
| `units.<id>.slots[]` | `index`, `head` (physical assignment or null), `tools` (configured tools that use this slot: the routes a removal or reassignment affects), `filament`. |
| `heads.<id>` | `feed`, `tools` (configured hand-fed tools on this head), `filament` (for a hand-fed head; null for an ACE-fed one). |
| `filament` | null, or `material`, `color`, `name`, `vendor`, `line`, `color_name`, `temp`, `bed`, `spool_id`. |
| `candidates[]` | Result of the last `OPENACE_UNIT_SCAN`: `device`, `generation`, `usb_serial`, `usb_path`, `claimed_by`. |
| `tools` | The configured map, as in `openace_ui`. |

### Writes and the write fence

Every editing command accepts `EXPECT_SESSION=<openace_editor.session>` and
`EXPECT_REVISION=<openace_editor.revision>`. When given, a write prepared against a different session
or a superseded editor revision is refused with a G-code error before it changes anything. Both are
optional (a console omits them). `EXPECT_CONTEXT=` and `ID=` are accepted and not interpreted.

| Edit | Command |
|---|---|
| Source identity | `OPENACE_SET_FILAMENT UNIT=<u> SLOT=<n> MATERIAL= COLOR=<RRGGBB> TEMP= [BED=] [VENDOR=] [LINE=] [COLOR_NAME=] [NAME=] [SPOOL_ID=]` (a slot needs no HEAD), or `HEAD=<h>` alone for a hand-fed head. `NAME` and the vendor/line/colour-name parts are alternatives. `TEMP_MIN`/`TEMP_MAX` are not stored yet. |
| Unit name | `OPENACE_RENAME_UNIT UNIT= NAME=` |
| Unit adoption | `openace_editor.candidates` refreshes by itself every 10 s (`OPENACE_UNIT_SCAN` forces it); show Adopt for a row with `claimed_by: null`, then `OPENACE_UNIT_ADD UNIT=<new id> USB_SERIAL=<candidate.usb_serial>` (or `USB_PATH=`). A candidate is named by its `usb_serial` (or `usb_path`) from `openace_editor.candidates[]`; openACE binds by that identity itself, so a candidate that has gone away simply does not connect. |
| Unit replacement | `OPENACE_UNIT_ACCEPT UNIT=<id>` accepts the device now observed on a unit whose identity changed. |
| Unit removal | `OPENACE_UNIT_REMOVE UNIT=<id>`; the affected tools are `units.<id>.slots[].tools`. |
| Which head a slot feeds (preferred for screens) | `OPENACE_ASSIGN_SLOT UNIT= SLOT= HEAD=<head>\|none`, or several slots as one edit in-process: `printer.lookup_object("openace").tool_maps.assign_slots(expected_revision, rows)` with rows `{"unit", "slot", "head"}` (`head: null` unassigns). openACE picks and keeps the tool numbers: a slot already in use keeps its tools, moved to the new head; an unused slot gets the lowest free number. A screen never has to show or choose a tool number (owner decision, 2026-11-27). Advertised by `openace_editor.slot_assign == 1`. Same result shape as `tool_maps.apply`. |
| One tool row | `OPENACE_MAP_TOOL TOOL= HEAD= [UNIT= SLOT=]`, `OPENACE_UNMAP_TOOL TOOL=` |
| Several tool rows as one edit | In-process: `printer.lookup_object("openace").tool_maps.apply(expected_revision, changes)` with `expected_revision = openace_ui.config_revision` and rows `{"tool", "head", "unit", "slot"}` or `{"tool", "remove": true}`. All rows are applied and saved together or none; returns `{"ok", "state": "committed"|"refused", "reason", "config_revision"}`. Use this when moving a slot that several tools use: a slot's head is derived from its tools, so there is no separate wiring edit. |

Not yet published: temperature min/max per filament.

## Commands

Plain G-code. Each accepts an optional `ID=<[A-Za-z0-9_-]{1,96}>`, echoed in
`openace_progress.operation.id`. A refused command answers with a normal G-code error and changes no
state.

| Command | Status |
|---|---|
| `OPENACE_SELECT TOOL=<n> [ID=]` | exists |
| `OPENACE_UNLOAD HEAD=<h> [ID=]` | exists |
| Stop: Klipper webhook `openace/abort` with `{"id": "<operation id>", "reason": "..."}`, or in-process `printer.lookup_object("openace").stop_operation(id, reason)` → `{"accepted", "reason"}`. Refused unless that operation is the one running. Not a G-code command: a running operation holds the G-code mutex, so a G-code stop would queue behind it. Outcome: `result: "stopped"`. | exists |
| `OPENACE_SET_FILAMENT`, `OPENACE_MAP_TOOL`, `OPENACE_UNMAP_TOOL`, `OPENACE_UNIT_ADD`, `OPENACE_UNIT_ACCEPT`, `OPENACE_UNIT_REMOVE`, `OPENACE_RENAME_UNIT` | exist |
| `OPENACE_LOAD_DIRECT HEAD=<h> DONE=1 PRIME=<mm>` | exists |
| `OPENACE_UNLOADED_DIRECT HEAD=<h>` — records a hand-fed head empty after its filament was pulled out by hand; refused while the head sensor still reads filament | exists |
| `OPENACE_DRY UNIT= TEMP= MINUTES= [ID=]`, `OPENACE_DRY_STOP UNIT= [ID=]` — answer when the unit acknowledges (or a G-code error). Start is refused while the dryer is active or faulted. The spool is never rotated. | exists (not yet run on hardware) |

Pause, resume and cancel are the printer's own `PAUSE`, `RESUME` and `CANCEL_PRINT`, which openACE
wraps. There is no separate openACE cancel port.
