# openACE screen status contract, v1

Status objects a touchscreen (WM+) subscribes to through Moonraker `printer.objects.subscribe`, and
the commands it sends. **Status: `openace_ui` and `openace_progress` are implemented**
(`openace/binding/ui_status.py`, `progress_status.py`); the dryer object, the editor lookup and the
commands marked "to build" are specified here and not yet implemented. The fixtures in this directory are produced
by the code (`tests/contracts/test_ui_status_fixtures.py`), never written by hand.

## Rules for every object

| Field | Meaning |
|---|---|
| `schema` | Integer, `1`. Changes only when a field's meaning changes. |
| `session` | String, new for each Klipper start. A different value means everything before is void. |
| `revision` | Integer, +1 only when this object's content changes. An unchanged object is not re-sent. |

No timestamps, counters or diagnostics. Temperatures are whole degrees C. Sources are spelled one way:
`ace0:1` (unit id, slot index from 0) or `external:h0` (a hand-fed head). Never parse `message` text;
branch on `code`. Absent optional keys mean "not applicable", not "unknown".

## `openace_ui` — units, heads, routes, ownership, attention

| Field | Type | Meaning |
|---|---|---|
| `config_revision` | int | Bumps when units, wiring or the tool map change. Bind editor reads to it. |
| `busy` | null or object | null: openACE holds no operation (the idle/ownership condition; re-check at dispatch). Otherwise `{kind, head, source, tool}` with `kind` one of `select`, `unload`, `load_direct`, `other`. |
| `editor_revision` | int | Moves when anything an editor shows changes (filament identities, unit names, discovery candidates, wiring, the configured map). An open editor re-reads its lookup when it moves; progress and busy changes never move it. |
| `job` | object | `active`: a print owns routing. `paused_tool`: the tool RESUME will retry, or null. `tools`: the ACTIVE print's map (same row shape as `tools`), present only while a job is active; it can differ from the configured map. |
| `units[]` | list | `id`, `name`, `connected`, `dryer` (has one), `slots[]`. |
| `units[].slots[]` | list | `index`, `present` (true / false / null = unknown or unit disconnected), `head` (the physical head this slot's tube goes to, or null; independent of any tool), and the filament summary `material`, `color`, `name`, `vendor`, `temp`. |
| `heads[]` | list | `id`, `feed` (`ace` or `direct`), `state`, `source`, `sensor` (head filament sensor: true / false / null), `can`, and the filament summary of what it holds. |
| `heads[].state` | string | `loaded`, `empty`, `in_transit` (a change is under way or was interrupted; `source` names the only filament that can be in the head), `unknown`. |
| `heads[].can` | list | Actions the backend will accept for this head now. Today: `["unload"]` for an ACE-fed `loaded` or `in_transit` head, else `[]`. `in_transit` never enables anything that needs empty or loaded. |
| `tools` | object | The CONFIGURED map: tool number (string) to `{head, source}`, plus `blocked` when the route cannot be selected now. `blocked` is omitted when usable. |
| `tools[].blocked` | string | `head_hand_loaded`, `unit_disconnected`, `slot_empty`. |
| `attention` | null or object | The one highest-priority problem needing the operator: `{code, head, source, tool, message, resume}`. `resume` true means RESUME retries it. Cleared when resolved. |
| `attention.code` | string | `feed_failed`, `unload_stuck`, `unknown_filament`, `heater_not_ready`, `toolhead_not_ready`, `storage_failed`, `operation_failed`, `assist_runaway`, `stop_unconfirmed`, `unit_disconnected`. More will be added for runout and tangle; treat an unknown code as a generic problem and show `message`. |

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
- The finished row stays until the next operation starts. Match a result by `session` + `id`.
- `result` today: `complete`, `failed` (outside a print, or not resumable) or `paused` (RESUME retries).
  `stopped` arrives with `OPENACE_STOP`.
- Reported for `OPENACE_SELECT`, in-print `T<n>` and `OPENACE_UNLOAD`. An in-print change has openACE's
  own id (`oa-<session>-<n>`).

Fixtures: `openace_progress.idle.json`, `.running.json`, `.retry.json` (second attempt after a
pull-back), `.paused.json`, `.complete.json`.

## `openace_dryer` — only when a unit has a dryer (specified, not implemented)

`units: {"ace0": {state, target, temp, remaining_min}}` with `state` one of `off`, `heating`,
`holding`, `error`. Limits (`min`, `max`, `max_min`) are in the editor lookup.

## Editor lookup (specified, not implemented)

A separate object `openace_editor` with its own `revision`, read on entering an editor screen or when
its revision changes; never subscribed for live drawing. Contents: unit discovery and replacement
candidates with device identity and context; per unit the editable name, physical slot-to-head
assignments and dryer limits; per source the editable identity and temperature settings; and, for a
removal or assignment review, the affected tools. A write names the `session` and editor `revision` it
read; a superseded read is refused.

## Commands

Plain G-code. Each accepts an optional `ID=<[A-Za-z0-9_-]{1,96}>`, echoed in
`openace_progress.operation.id`. A refused command answers with a normal G-code error and changes no
state.

| Command | Status |
|---|---|
| `OPENACE_SELECT TOOL=<n> [ID=]` | exists |
| `OPENACE_UNLOAD HEAD=<h> [ID=]` | exists |
| `OPENACE_STOP ID=<operation id>` — refused unless that operation is running | to build |
| `OPENACE_SET_FILAMENT`, `OPENACE_MAP_TOOL`, `OPENACE_UNMAP_TOOL`, `OPENACE_UNIT_ADD`, `OPENACE_UNIT_ACCEPT`, `OPENACE_UNIT_REMOVE`, `OPENACE_RENAME_UNIT` | exist |
| `OPENACE_LOAD_DIRECT HEAD=<h> DONE=1 PRIME=<mm>` | exists |
| `OPENACE_UNLOADED_DIRECT HEAD=<h>` | to build |
| `OPENACE_DRY UNIT= TEMP= MINUTES=`, `OPENACE_DRY_STOP UNIT=` | to build |

Pause, resume and cancel are the printer's own `PAUSE`, `RESUME` and `CANCEL_PRINT`, which openACE
wraps. There is no separate openACE cancel port.
