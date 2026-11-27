# AFC-Klipper-Add-On (v1.2.0) — research notes for openACE

Source examined: `~/source/AFC-Klipper-Add-On` at `a06f14d Release v1.2.0 #770` (main).
OrcaSlicer side: `~/source/OrcaSlicer` (fork `anselor/OrcaSlicer`, working tree `2.5.0-dev`).
All line numbers below refer to those checkouts. Where a claim could not be verified from
source it is marked **unverified**.

Executive summary:

- AFC is a Klipper `extras/` plugin. Everything a front-end or slicer sees comes from three
  places: the `printer.objects` status of `AFC`, `AFC_stepper <lane>` / `AFC_lane <lane>`,
  `AFC_hub`, `AFC_extruder`, `AFC_buffer`, and unit objects; a webhooks endpoint
  `printer/afc/status`; and a Moonraker **database namespace `lane_data`** that AFC pushes into
  over HTTP.
- OrcaSlicer's "sync filament from printer" reads
  `GET /server/database/item?namespace=lane_data` first and uses exactly five keys per lane; it
  only falls back to Klipper status (`printer.mmu`, Happy Hare's object) if that namespace is
  absent. The AFC contract is therefore the database namespace, and it is trivial to reproduce without AFC.
- Tool mapping is `T<n>` G-code handlers registered dynamically at first `PREP`, backed by a
  dict `afc.tool_cmds[T<n>] = lane_name`, changeable at runtime with `SET_MAP` and persisted in
  `AFC.var.unit` (JSON). Lanes bind to a specific `AFC_extruder`, and `AFC_extruder` binds to a
  Klipper extruder plus an optional `[AFC_Toolchanger]` unit, so lane→toolhead mapping exists.
- Multi-toolhead support is real but young: a `[AFC_Toolchanger]` unit type, `AFC_SELECT_TOOL`,
  and the Snapmaker U1 template are in-tree and use klipper-toolchanger semantics
  (`SELECT_TOOL T=n`) or custom pick/park macros.
- AFC's core load/unload state machine assumes an `AFCLane` with hub/load/prep sensors and a
  stepper, but it already has escape hatches for firmware-driven units: `stepperless_drive`,
  `unit_load_lane` / `unit_unload_lane`, `lane_move`, `lane_unload`, virtual hub pins, and
  `custom_load_cmd` / `custom_unload_cmd`. OpenAMS (`AFC_OpenAMS.py`) is a working example of a
  serial/MCU-driven unit living inside AFC without forking the core.

---

## 1. Architecture overview

### 1.1 Module inventory (`extras/*.py`)

| Module | Lines | Klipper section | Role |
|---|---|---|---|
| `AFC.py` | 2999 | `[AFC]` | Core singleton `afc`: config, state, TOOL_LOAD/UNLOAD/CHANGE_TOOL state machine, `get_status`, webhooks endpoint, var-file persistence. |
| `AFC_unit.py` | 996 | (base class) | `afcUnit` base: unit-level config inheritance, LED hooks, movement hooks, calibration prompts. |
| `AFC_BoxTurtle.py` | 654 | `[AFC_BoxTurtle name]` | Reference stepper-per-lane unit; `system_Test`, calibration, `prep_load`, `eject_lane`. |
| `AFC_NightOwl.py` | 39 | `[AFC_NightOwl]` | Subclass of BoxTurtle (2-lane). |
| `AFC_QuattroBox.py` | 60 | `[AFC_QuattroBox]` | Subclass of NightOwl with logo/spool LEDs. |
| `AFC_HTLF.py` | 260 | `[AFC_HTLF]` | Selector unit: one drive stepper + one selector stepper, lanes are `[AFC_lane]`. |
| `AFC_vivid.py` | 353 | `[AFC_vivid]` | Selector unit with per-lane selector switches, virtual hub. |
| `AFC_Claymore.py` | 128 | `[AFC_Claymore]` | Subclass of ViViD. |
| `AFC_EMU.py` | 117 | `[AFC_EMU]` | Per-lane MCU units, virtual hub with `use_dist_hub`. |
| `AFC_OpenAMS.py` / `AFC_OAMS.py` / `temperature_oams.py` | 3857 / 1506 / 312 | `[AFC_OpenAMS]`, `[AFC_OAMS]` | **Stepperless, firmware-driven unit** (OpenAMS). Closest analog to an ACE. |
| `AFC_Toolchanger.py` | 307 | `[AFC_Toolchanger]` | Unit that owns one virtual lane per toolhead; tool select/unselect. |
| `AFC_lane.py` | 2349 | `[AFC_lane name]` | `AFCLane`: per-lane state, sensors, spool data, `get_status`, `send_lane_data`; `AFCU1Lane` subclass for Snapmaker feeders. |
| `AFC_stepper.py` | 923 | `[AFC_stepper name]` | `AFCExtruderStepper(AFCLane)`: lane that owns a Klipper `ExtruderStepper`, homing to endstops. |
| `AFC_hub.py` | 209 | `[AFC_hub name]` | Hub switch, bowden length, optional hub cutter. |
| `AFC_extruder.py` | 1087 | `[AFC_extruder name]` | Wraps a Klipper extruder: toolhead sensors, `lane_loaded`, toolchanger binding, LED, stats. |
| `AFC_buffer.py` | 1592 | `[AFC_buffer name]` | TurtleNeck / FPS-PSF buffers, rotation-distance trimming, fault detection. |
| `AFC_spool.py` | 609 | (auto) | Spool metadata commands, Spoolman fetch, `SET_MAP`, `RESET_AFC_MAPPING`, Snapmaker `print_task_config` sync. |
| `AFC_prep.py` | 291 | `[AFC_prep]` | `PREP` command: loads `AFC.var.unit`, connects Moonraker, runs `system_Test` per lane, assigns T commands. |
| `AFC_functions.py` | 2039 | (auto) | Helpers: command registration + GUI macro shims, `TcmdAssign`, lookups, calibration, LED. |
| `AFC_utils.py` | 756 | — | `add_filament_switch`, `AFC_moonraker` HTTP client, `AFC_PrintFileMetaData`, virtual sensors. |
| `AFC_error.py`, `AFC_respond.py`, `AFC_logger.py`, `AFC_stats.py`, `AFC_led.py`, `AFC_assist.py` (espooler), `AFC_form_tip.py`, `AFC_poop.py`, `AFC_button.py` | — | — | Error/pause handling, console output, logging, Moonraker-DB stats, LED chains, N20 spool assist, tip forming, misc. |

Klipper loading: `AFC.py:69 load_config` returns the singleton; the unit modules, lanes, hubs,
extruders and buffers use `load_config_prefix` (e.g. `AFC_lane.py:2348`, `AFC_hub.py:209`,
`AFC_extruder.py:1086`, `AFC_BoxTurtle.py:654`). `AFC_spool`, `AFC_error`, `AFC_functions` are
`load_object`'d from `afc.__init__` (`AFC.py:83-87`).

### 1.2 Object hierarchy and wiring

```
afc (AFC.py)                          # singleton, printer.lookup_object('AFC')
 ├─ units:   {name: afcUnit}          # AFC_BoxTurtle / AFC_HTLF / AFC_OpenAMS / AFC_Toolchanger ...
 ├─ lanes:   {name: AFCLane|AFCExtruderStepper}
 ├─ hubs:    {name: afc_hub}
 ├─ tools:   {klipper_extruder_name: AFCExtruder}   # keyed by th_extruder_name ('extruder', 'extruder1'...)
 ├─ buffers: {name: AFCBuffer}
 └─ tool_cmds: {'T0': 'lane1', 'T1': 'lane2', ...}  # the mapping table
```

Registration happens at connect time:

- `afcUnit.handle_connect` (`AFC_unit.py:203-243`) registers the unit in `afc.units`, resolves its
  `hub:` / `extruder:` / `buffer:` names to objects, then fires `AFC_unit_<name>:connect`.
- `AFCLane.handle_unit_connect` (`AFC_lane.py:564-708`) receives that event, stores `unit_obj`,
  registers itself in `afc.lanes`, `unit.lanes`, `hub.lanes`, `extruder.lanes`, `buffer.lanes`, and
  inherits every unset option (LED colours, speeds, hub, extruder, buffer) from the unit. Lane
  config `unit: <UnitName>:<index>` gives the lane its unit and slot index (`AFC_lane.py:151-156`).
- `afc_hub.__init__` adds itself to `afc.hubs` (`AFC_hub.py:73`); `AFCExtruder.handle_connect`
  adds itself to `afc.tools` keyed by the *Klipper* extruder name (`AFC_extruder.py:437-444`),
  erroring on duplicates.
- Hub may be `direct` / `direct_load` (no hub sensor; `AFC_lane.py:847-860`) or a hub with
  `switch_pin: virtual` (hub state = any lane's raw load state; `AFC_hub.py:78-85`).

Two lane flavours:

- `[AFC_stepper laneN]` → `AFCExtruderStepper` (`AFC_stepper.py:94`): owns a Klipper
  `ExtruderStepper`, TMC current switching, endstops for prep/load/hub/tool/buffer homing.
- `[AFC_lane laneN]` → `AFCLane` (`AFC_lane.py:96`): no stepper; for selector units it borrows the
  unit's `drive_stepper_obj` (`AFC_lane.py:710-756`); for `stepperless_drive` units it returns
  early and never gets a stepper (`AFC_lane.py:724`).

Lane-level lists that gate behaviour (`AFC_lane.py:39-45`):

```python
ONLY_LOAD_TYPES = ["HTLF", "Claymore", "OpenAMS"]   # load switch doubles as prep
EXCLUDE_TYPES   = ONLY_LOAD_TYPES + ["ViViD"]        # only AFC_lane sections are lanes
INVALID_UNIT_NAMES = ["AFC_buffer", "AFC_button", "AFC_extruder", ...]
SENSORLESS_UNITS = ["OpenAMS"]                       # AFC_unit.py:44
```

### 1.3 Multiple extruders / toolheads

AFC is multi-extruder-aware at the data model level:

- `afc.tools` holds one `AFCExtruder` per Klipper extruder. `AFCExtruder.th_extruder_name`
  (`extruder_name:` option, default = section name) must contain "extruder"
  (`AFC_extruder.py:222-224`, `_check_extruder_name`).
- Each lane has exactly one `extruder_obj`; `get_current_lane()` is
  `afc.tools[toolhead.get_extruder().name].lane_loaded` (`AFC_functions.py:402-412`), so "current
  load" is per active extruder.
- `TOOL_LOAD` calls `cur_lane.tool_swap()` when the lane's extruder is not the active one
  (`AFC.py:1490-1492`), which delegates to the extruder's `AfcToolchanger.tool_swap`
  (`AFC_lane.py:1725-1730`, `AFC_Toolchanger.py:198-263`). `TOOL_UNLOAD` performs the same swap
  before deciding whether the toolhead actually needs unloading (`AFC.py:1917-1945`): if the next
  lane belongs to a different extruder, the current one is left loaded and only the tool is swapped.
- `AFC_Toolchanger.tool_swap` runs either `custom_tool_swap` or `SELECT_TOOL T=<n>`
  (klipper-toolchanger), then `lane.activate_toolhead_extruder()` (`AFC_lane.py:1624-1634`), which
  calls `toolhead.set_extruder` directly and emits `extruder:activate_extruder`.
- `AFCExtruder.on_shuttle()` (`AFC_extruder.py:897-931`) decides whether a toolhead is physically
  mounted, via klipper-toolchanger `tool` detect state, a Snapmaker `park_detector`, or
  unconditionally True when neither is configured.
- The `_AFC_<MACRO>_VARS_<extruder>` companion-macro convention lets park/cut/poop/wipe positions
  differ per toolhead (`config/AFC_Macro_Vars.cfg:280-299`; e.g. `config/macros/Park.cfg:8-12`).
- M104/M109 are wrapped (`AFC.py:2609-2740`) to accept `T<n>` and route temperature to the
  extruder owning the mapped lane.

So: yes, lanes map to specific toolheads, and AFC already drives tool changes on a toolchanger.
The CHANGELOG shows this landed across 2025-2026 (`CHANGELOG.md:10, 78-116, 196-197, 313-349`).

---

## 2. Klipper printer-object status API

Everything below is what `printer.objects.query` / `subscribe` returns (Moonraker
`printer.objects.query?AFC&AFC_stepper lane1...`). Object names are the config section names.

### 2.1 `AFC` (`AFC.py:2531-2564`)

| Field | Type | Meaning |
|---|---|---|
| `current_load` | str/None | Lane name loaded in the *active* extruder (`afc.current` property → `get_current_lane()`). |
| `current_lane` | str/None | Lane currently being loaded/unloaded (`current_loading`). |
| `next_lane` | str/None | Lane a CHANGE_TOOL is about to load. |
| `current_state` | str | `State` enum string: `Initialized, Idle, Error, Loading, Unloading, ToolSwap, ToolDock, ToolPickup, Ejecting, Moving, Restoring` (`AFC.py:51-66`). |
| `current_toolchange`, `number_of_toolchanges` | int | Progress counters (from file metadata `filament_change_count`). |
| `spoolman` | str/None | Spoolman server URL discovered from Moonraker `server/config`. |
| `td1_present`, `lane_data_enabled` | bool | TD-1 colour sensor present; Moonraker `[lane_data]` component detected. |
| `error_state`, `bypass_state`, `quiet_mode`, `position_saved` | bool | |
| `units` | list[str] | `"<type> <name>"` per unit that has lanes, e.g. `"Box_Turtle Turtle_1"`. |
| `lanes` | list[str] | All lane names. |
| `maps` | list[str] | All T-command names (`tool_cmds.keys()`), e.g. `["T0","T1",...]`. |
| `extruders`, `hubs`, `buffers` | list[str] | Names. |
| `message` | dict | Current queued message `{message, type}`-style (see `_get_message`, `AFC.py:2515`). |
| `led_state` | bool | |

### 2.2 `AFC_stepper <lane>` and `AFC_lane <lane>` (`AFC_lane.py:2183-2235`)

Returned as `{}` until `connect_done`. Fields (status mode, not `save_to_file`):

| Field | Type | Notes |
|---|---|---|
| `name` | str | Lane name. |
| `unit` | str | Unit name. |
| `hub` | str/None | Hub name, or `direct` / `direct_load`. |
| `extruder` | str | **AFC_extruder** section name (not necessarily the Klipper extruder name). |
| `buffer`, `buffer_status` | str/None | |
| `lane` | int | Slot index inside the unit (`unit: name:index`). |
| `map` | str | T-command name, e.g. `T3`. **Primary tool mapping field.** |
| `load` | bool | Load-switch state (or `loaded_to_hub` for virtual hubs, `AFC_lane.py:1093-1100`). |
| `prep` | bool | Prep-switch state (filament inserted). |
| `selector` | bool | Only for selector lanes. |
| `tool_loaded` | bool | Filament from this lane is in its toolhead. |
| `loaded_to_hub` | bool | Filament staged at the hub. |
| `material` | str/None | |
| `remember_spool` | bool | |
| `spool_id` | int/None | Spoolman spool id. |
| `color` | str | `#RRGGBB` (Spoolman) or whatever `SET_COLOR` supplied. |
| `filament_name`, `multi_color_hexes`, `initial_weight` | str, list, float | Added 2026-07 (`CHANGELOG.md:11`). |
| `weight` | float | Remaining grams. |
| `extruder_temp`, `bed_temp` | int/None | Spool temps (from Spoolman or `AFC_SET_SPOOL_TEMP`). |
| `runout_lane` | str/None | Infinite-spool partner. |
| `filament_status` | str | `Not Ready` / `Prep` / `Ready` / `In Tool` (`AFC_functions.py:529-536`). |
| `filament_status_led` | str | Hex colour for that state. |
| `status` | str | `AFCLaneState`: `None, Loaded, Tooled, Tool Loading, Tool Loaded, Tool Unloading, Ejecting, Infinite Runout ...` (`AFC_lane.py:65-78`). |
| `dist_hub` | float | |
| `td1_td`, `td1_color`, `td1_scan_time` | | TD-1 data. |
| `endstops` | str | Comma list of endstop names (stepper lanes only). |

`save_to_file=True` (used by `save_vars`) swaps in `density`, `diameter`, `empty_spool_weight`,
`need_purge`, `td1_data` and drops `filament_name` / `multi_color_hexes` / `initial_weight`.

### 2.3 Unit objects, e.g. `AFC_BoxTurtle Turtle_1` (`AFC_unit.py:264-277`)

`{lanes: [..], extruders: [..], hubs: [..], buffers: [..]}` — names only. Unit `type` is not in
status here but appears in `AFC.units` as the `"<type> <name>"` string and in the webhooks
endpoint.

### 2.4 `AFC_hub <name>` (`AFC_hub.py:193-207`)

`state` (bool), `cut`, `cut_cmd`, `cut_dist`, `cut_clear`, `cut_min_length`,
`cut_servo_pass_angle`, `cut_servo_clip_angle`, `cut_servo_prep_angle`, `lanes` (list),
`afc_bowden_length`.

### 2.5 `AFC_extruder <name>` (`AFC_extruder.py:1065-1084`)

`tool_stn`, `tool_stn_unload`, `tool_sensor_after_extruder`, `tool_unload_speed`,
`tool_load_speed`, `buffer`, `lane_loaded` (str/None), `tool_start` (pin or `"buffer"`),
`tool_start_status` (bool), `tool_end`, `tool_end_status`, `lanes` (list), `on_shuttle` (bool),
`is_standalone` (bool), `next_pickup` (bool), `status` (State string).

### 2.6 `AFC_buffer <name>` (`AFC_buffer.py:664-704`, FPS variant `:1565`)

`state`, `lanes`, `enabled`, `rotation_distance`, `active_lane`, `multiplier_high/low`,
`multiplier`, `fault_detection_enabled`, `error_sensitivity`, `fault_timer`,
`distance_to_fault`, `filament_error_pos`, `current_pos`.

### 2.7 Virtual filament sensors

With `enable_sensors_in_gui: True`, every prep/load/hub/tool_start/tool_end/selector pin is also
registered as a `filament_switch_sensor <lane>_prep`, `<lane>_load`, `<hub>_Hub`,
`<extruder>_tool_start`, etc. (`AFC_utils.py:42-103 add_filament_switch`), so Mainsail/Fluidd
show them in the standard filament-sensor panel. Additionally `filament_switch_sensor
virtual_bypass` and `quiet_mode` are always created (`AFC.py:439-451`), and
`QUERY_FILAMENT_SENSOR` / `SET_FILAMENT_SENSOR` work on them (`AFC_utils.py:282-366`).

### 2.8 Webhooks endpoint `printer/afc/status` (`AFC.py:92, 2566-2606`)

Registered via `webhooks.register_endpoint("afc/status")`, so it is reachable as Moonraker
`GET /printer/afc/status` (Moonraker proxies unknown `printer/*` endpoints to Klipper). Shape:

```json
{"status:": {"AFC": {
  "<unit>": {"system": {"type": "Box_Turtle", "hub_loaded": false},
             "lane1": {...lane get_status...}, "lane2": {...}},
  "system": {"current_load": "lane1", "num_units": 1, "num_lanes": 4, "num_extruders": 1,
             "spoolman": "http://...", "td1_present": false, "lane_data_enabled": false,
             "current_toolchange": 0, "number_of_toolchanges": 0,
             "extruders": {"extruder": {...}}, "hubs": {"Turtle_1": {...}},
             "buffers": {...}, "led_state": true}
}}}
```

(Note the literal key `"status:"` with a colon — a quirk consumers must match.)

### 2.9 Front-end consumers

Mainsail upstream `src/store/printer/getters.ts` has no AFC references (checked); the AFC panels
for Mainsail/Fluidd/KlipperScreen are maintained out of tree and documented on afcproject.dev,
which returned HTTP 403 to fetches from here. **Unverified** which exact fields those panels read;
from the code the intended UI surface is `AFC.units/lanes/maps/current_load/current_state/
message`, per-lane `map/prep/load/tool_loaded/loaded_to_hub/material/color/weight/spool_id/
filament_status/filament_status_led/status`, hub `state`, extruder `lane_loaded/tool_start_status/
on_shuttle`, and the auto-generated `gcode_macro` shims (section 4.1) which are what give the
panels their buttons.

---

## 3. Moonraker integration

There is **no Moonraker component** shipped by AFC and no `[afc]` Moonraker section. The installer
only adds `[update_manager afc-software]` (`include/constants.sh:72-82`,
`include/update_commands.sh:147-163`). Everything else is AFC-in-Klippy calling Moonraker's HTTP
API from the `AFC_moonraker` class (`AFC_utils.py:368-686`), connected lazily at first `PREP`
(`AFC.py:388-420`, `AFC_prep.py:104`):

| Purpose | Endpoint | Where |
|---|---|---|
| Wait for Moonraker | `GET server/info` | `AFC_utils.py:434-450` |
| Detect Spoolman, TD-1, `[lane_data]` | `GET server/config` (reads `orig.spoolman.server`, `orig.td1`, `orig.lane_data`) | `AFC_utils.py:452-463, 555-568` |
| Print-file metadata | `GET server/files/metadata?filename=` → `filament_change_count`, `filament_temps` (or Snapmaker `nozzle_temp`) | `AFC_utils.py:465-474, 688-756`; used by `AFC.py:624-652` |
| Stats | `server/database/item` namespace `afc_stats` (get/post/delete) | `AFC_utils.py` ~480-555, `AFC_stats.py` |
| Spool lookup | `GET server/spoolman/proxy` (`get_spool`) | `AFC_utils.py`, consumed in `AFC_spool.py:421-475` |
| Active spool | Klipper webhooks remote method `spoolman_set_active_spool` (registered by Moonraker's spoolman component) | `AFC_spool.py:308-320` |
| TD-1 | `machine/td1/data`, `machine/td1/reboot` | `AFC_utils.py:570-603` |
| **Lane data for slicers** | `POST server/database/item` `{"namespace":"lane_data","key":"<lane>","value":{...}}`; `DELETE` per key on boot | `AFC_utils.py:605-663`, `AFC_lane.py:1733-1779` |
| DB backup | `POST server/database/backup` | `AFC_utils.py:665-686` |

`lane_data` document written per lane (`AFC_lane.py:1741-1756`), only if the lane has a `T` map:

```json
{"color": "#RRGGBB", "material": "PLA", "bed_temp": 60, "nozzle_temp": 210,
 "scan_time": "", "td": "", "lane": "3", "extruder_index": 0,
 "spool_id": 123, "weight": 850.0}
```

`lane` is the map with the leading `T` stripped, **as a string** (`lane_index`,
`AFC_lane.py:423-431`); `extruder_index` is the integer suffix of the Klipper extruder name
(`AFC_lane.py:435-453`). It is re-sent on `SET_COLOR/SET_MATERIAL/SET_SPOOL_ID/SET_MAP/
AFC_SET_SPOOL_TEMP`, at PREP after T assignment, and on prep-sensor load; `clear_lane_data`
blanks the strings on unload. `delete_lane_data()` wipes the namespace at every Klipper start
so stale lanes disappear (`AFC.py:400-402`). Comments say a `machine/set_lane_data` endpoint once
existed and may return (`AFC_utils.py:605-623`).

### 3.1 State persistence

AFC does **not** use `[save_variables]`. It writes its own JSON at `<VarFile>.unit`
(`AFC.py:1215-1253 save_vars`), default `~/printer_data/config/AFC/AFC.var.unit`:

```json
{"Turtle_1": {"lane1": {<lane get_status(save_to_file=True)>}, ...},
 "system": {"current_load": "lane1", "num_units": 1, "num_lanes": 4, "num_extruders": 1,
            "extruders": {"extruder": {"lane_loaded": "lane1"}},
            "bypass": {"enabled": false}}}
```

`PREP` reads it back (`AFC_prep.py:107-200`): spool_id (re-fetched from Spoolman if configured),
material, color, weight, density, diameter, temps, runout_lane, `map` (re-populating
`afc.tool_cmds`), loaded_to_hub, tool_loaded, td1_data, plus each extruder's `lane_loaded`. Saves
are suppressed until PREP completes (`prep_done`). Runtime-tuned config values are written back
into the user's `.cfg` files or `AFC_auto_vars.cfg` by `ConfigRewrite` / `write_auto_variables`
(`AFC_functions.py:160-234`).

---

## 4. G-code command surface

### 4.1 Registration mechanics

`afcFunction.register_commands` / `register_mux_command` (`AFC_functions.py:822-843`) register the
Python handler as `_NAME` when `show_macros` is true (default, `AFC.py:312`) and inject a synthetic
`[gcode_macro NAME]` whose body is `_NAME {rawparams}` plus dummy `params.X|default(...)` lines
so Mainsail/Fluidd render a button with typed parameters (`AFC_functions.py:809-862`). Commands
registered directly with `gcode.register_command` (TOOL_UNLOAD, CHANGE_TOOL, ...) have no GUI shim.
`_rename` (`AFC_functions.py:146-158`) hijacks existing handlers: `M104/M109` (`AFC.py:514-516`),
`RESUME/PAUSE/UNLOAD_FILAMENT` (`AFC_prep.py:44-59`), and user `T<n>` macros.

### 4.2 Tool change and mapping commands

| Command | Params | Handler | Notes |
|---|---|---|---|
| `T<n>` | `PURGE_LENGTH=`, `NEW_EXTRUDER_TEMP=`, `A=` (Snapmaker) | `afc.cmd_CHANGE_TOOL` `AFC.py:2287` | Registered per lane at first PREP by `TcmdAssign`. Values arrive as `"=200"` for single-letter commands and are `lstrip('=')`-ed (`AFC.py:2334-2347`). |
| `CHANGE_TOOL LANE=<lane>` | same | same | Reverse-looks-up `tool_cmds` (`AFC.py:2360-2373`). |
| `TOOL_LOAD LANE=` (mux) | `PURGE_LENGTH` | `AFC.py:1421` | Load lane into toolhead (swaps tool first if needed). |
| `TOOL_UNLOAD [LANE=]` | | `AFC.py:1822` | Also aliased as `UNLOAD_FILAMENT`. |
| `LANE_UNLOAD LANE=` (mux) | | `AFC.py:1315` | Eject spool back out of unit. |
| `LANE_MOVE LANE= DISTANCE= FORCE=` (mux) | | `AFC.py:1011` | Manual jog. |
| `HUB_LOAD LANE=` (mux) | | `AFC.py:1255` | Not registered for ViViD. |
| `SET_MAP LANE=<lane> MAP=T<n>` (mux) | | `AFC_spool.py:148` | **Swaps** the T name with whichever lane currently owns it; updates `lane_data`, saves vars. Does not touch gcode handlers. |
| `RESET_AFC_MAPPING [RUNOUT=yes/no]` | | `AFC_spool.py:528` | Reassign T names in config order, honouring manual `map:`; clears runout lanes. Meant for PRINT_END. |
| `SET_RUNOUT LANE= RUNOUT=<lane|NONE>` | | `AFC_spool.py:488` | Infinite spool. |
| `SET_COLOR / SET_WEIGHT / SET_MATERIAL / SET_SPOOL_ID / AFC_SET_SPOOL_TEMP LANE=` | `COLOR`, `WEIGHT`, `MATERIAL DENSITY DIAMETER EMPTY_SPOOL_WEIGHT`, `SPOOL_ID`, `BED_TEMP EXTRUDER_TEMP` | `AFC_spool.py:197-325, 120` | All push `lane_data`. |
| `SET_NEXT_SPOOL_ID SPOOL_ID=` | | `AFC_spool.py:575` | Pre-assign spool for next insert (NFC flows). |
| `SET_LANE_LOADED LANE=`, `UNSET_LANE_LOADED`, `AFC_RECOVER_LANE LANE=` | | `AFC_lane.py:1922, 2157`; `AFC.py:955` | Manual state recovery. |
| `PREP` | | `AFC_prep.py:97` | Boot-time sync; run by `[delayed_gcode afc_welcome]`. |
| `AFC_STATS [SHORT=]`, `AFC_RESET_STATS`, `AFC_CHANGE_BLADE` | | `AFC.py:2857-2935` | |
| `AFC_M104 / AFC_M109` (and hijacked `M104/M109`) | `T S D A` | `AFC.py:2609-2740` | T-aware temperature routing. |
| `AFC_SELECT_TOOL TOOL=<AFC_extruder|klipper extruder>`, `AFC_UNSELECT_TOOL`, `AFC_SET_TOOLHEAD_LED MAP= TURN_ON=` | | `AFC_Toolchanger.py:119-300` | Only when `[AFC_Toolchanger]` exists. |
| `AFC_QUIET_MODE`, `AFC_TOGGLE_MACRO`, `TURN_ON/OFF_AFC_LED`, `AFC_CLEAR_MESSAGE`, `SET_AFC_TOOLCHANGES` (deprecated) | | `AFC.py` | |
| `RESET_FAILURE`, `AFC_RESUME` (hijacks `RESUME`), hijacked `PAUSE` | | `AFC_error.py:58-260` | |
| Calibration: `CALIBRATE_AFC`, `AFC_CALIBRATION`, `UNIT_*_CALIBRATION UNIT=`, `SET_BOWDEN_LENGTH HUB=`, `SET_HUB_DIST/SAVE_HUB_DIST LANE=`, `AFC_LANE_RESET`, `AFC_RESET`, `TEST_LANE`, `AFC_TEST_LANES`, `HUB_CUT_TEST` | | `AFC_functions.py`, `AFC_unit.py:241-262` | |
| Tuning: `SET_LONG_MOVE_SPEED`, `SET_SPEED_MULTIPLIER`, `SAVE_SPEED_MULTIPLIER`, `AFC_SET_REMEMBER_SPOOL LANE=`; `UPDATE_TOOLHEAD_SENSORS / SAVE_EXTRUDER_VALUES EXTRUDER=`; `AFC_STEPPER_HOME STEPPER=`; buffer `QUERY_BUFFER / ENABLE_BUFFER / DISABLE_BUFFER / SET_ROTATION_FACTOR / SET_BUFFER_MULTIPLIER / AFC_SET_ERROR_SENSITIVITY / AFC_SET_FPS_SET_POINT BUFFER=`; espooler `SET_ESPOOLER_VALUES / TEST|ENABLE|DISABLE_ESPOOLER_ASSIST LANE=`; tip forming `GET/SET_TIP_FORMING`, `TEST_AFC_TIP_FORMING` | | `AFC_lane.py:696-701`, `AFC_extruder.py:364-371`, `AFC_stepper.py:118`, `AFC_buffer.py:115-124, 1005`, `AFC_assist.py:467-476`, `AFC_form_tip.py:31-33` | |
| OpenAMS: `OAMS_LOAD_SPOOL / OAMS_UNLOAD_SPOOL / OAMS_FOLLOWER / OAMS_CALIBRATE_* / OAMS_PID_* OAMS=`, `AFC_OAMS_CALIBRATE_* / AFC_OAMS_CLEAR_ERRORS UNIT=`, `AFC_START/STOP_OAMS_FOLLOWER` | | `AFC_OAMS.py:515-541`, `AFC_OpenAMS.py:730-747` | Example of unit-specific commands. |

Things that **do not exist** despite the names being common in forum posts: `AFC_STATUS`,
`SET_LANE`, `AFC_PAUSE` (only the hijacked `PAUSE`). No `T<n>` macros are shipped in any cfg; the
installer even strips legacy ones (`include/update_commands.sh:135`).

Wrapper macros in `config/macros/AFC_macros.cfg`: `BT_TOOL_UNLOAD`, `BT_CHANGE_TOOL LANE=<int>`,
`BT_LANE_EJECT`, `BT_LANE_MOVE`, `BT_RESUME`, `BT_PREP`, `AFC_DISABLE/ENABLE_SKEW`. The
toolchange helper macros AFC *calls* are `AFC_CUT`, `AFC_PARK`, `AFC_POOP`, `AFC_KICK`,
`AFC_BRUSH` (`config/macros/*.cfg`), selected by `tool_cut_cmd`, `park_cmd`, etc. in `[AFC]`.

### 4.3 How a sliced `T3` becomes a physical lane

1. At first `PREP` after boot, each unit's `system_Test(lane, delay, assignTcmd=True, ...)` calls
   `TcmdAssign(lane)` (`AFC_BoxTurtle.py:145`, `AFC_Toolchanger.py:60`, `AFC_OpenAMS.py:1487`;
   `AFC_functions.py:236-269`). If the lane has no `map` (from config `map:` or restored from
   `AFC.var.unit`), the first free `T<x>` for x in 0..98 is chosen, skipping names manually assigned
   to other lanes, names already in `tool_cmds`, and (unless `force_assign_map`) names already
   present in `gcode.ready_gcode_handlers` (i.e. user macros).
2. `afc.tool_cmds[map] = lane.name`, then the handler is registered: `gcode.register_command(map,
   cmd_CHANGE_TOOL)`, or via `_rename` (existing `T3` moved to `_T3`) when the map was manual or
   `force_assign_map` is set. The U1 template sets `force_assign_map: True` and the U1 installer
   comments out Snapmaker's stock `[gcode_macro T0..3]` (`include/U1_extended_firmware_install.sh:91-102`).
3. When the print sends `T3`, `cmd_CHANGE_TOOL` reads the raw command word, looks up
   `self.lanes[self.tool_cmds["T3"]]` and calls `CHANGE_TOOL(lane, ...)` (`AFC.py:2349-2373`).
4. `CHANGE_TOOL` (`AFC.py:2375-2513`): optional heat-next/cool-old extruder logic, `save_pos`,
   `TOOL_UNLOAD(current)` (which may only swap toolheads if the next lane lives on another
   extruder), `TOOL_LOAD(lane)` (which swaps the tool if needed, runs `load_sequence`, then
   poop/kick/wipe), `restore_pos`.
5. Per-tool temperatures come from Moonraker file metadata `filament_temps[idx]` where
   `idx = int(lane.map.lstrip('T'))` (`AFC.py:711-725`) — the map name is therefore assumed to be
   the slicer's tool index.

**Remapping at print time exists**: `SET_MAP` mutates `tool_cmds`/`lane.map` at any time (all
`T<n>` handlers point at the same `cmd_CHANGE_TOOL`, which resolves at call time). Infinite-spool
runout also rewrites maps implicitly (`_perform_infinite_runout`, `AFC_lane.py:985`), which is why
`RESET_AFC_MAPPING` is recommended in PRINT_END.

---

## 5. Lane → tool mapping model

- Source of a lane's T name, in precedence order: `AFC.var.unit` saved `map` (`AFC_prep.py:192`) >
  config `map:` (legacy `cmd:`; `AFC_lane.py:160-166`) > auto-assign in `TcmdAssign`.
- `lane._map` retains the *config* value so `RESET_AFC_MAPPING` can restore manual assignments.
- Persistence: `save_vars()` after every mapping change; the file is JSON, not `save_variables`.
- User-facing change without editing config: `SET_MAP LANE=lane2 MAP=T0` (swap), or
  `RESET_AFC_MAPPING`. The Mainsail/Fluidd AFC panels expose SET_MAP through the generated
  macro shims; there is no dedicated Moonraker API for it.
- Mapping a lane to an extruder/toolhead: `extruder:` on the unit section (inherited) or on the
  lane section (override) (`AFC_lane.py:158`, `AFC_unit.py:77`). Because `TOOL_LOAD` swaps tools
  based on `lane.extruder_obj.th_extruder_name`, the extruder binding *is* the toolhead binding.
  `lane_data.extruder_index` exports it.
- Constraints: T names are global across units (`tool_cmds` is one dict); a lane has exactly one
  extruder; `AFC_extruder` sections must map 1:1 to Klipper extruders.

---

## 6. OrcaSlicer integration

Verified in `~/source/OrcaSlicer/src/slic3r/Utils/MoonrakerPrinterAgent.cpp` (+ `.hpp`).

- Entry: `fetch_filament_info()` (`:659-690`) tries `fetch_moonraker_filament_data()` first
  (comment at `:667` names AFC and Happy Hare ≥ 2026-02-15), then Happy Hare's
  `/printer/objects/query?mmu`, else "No MMU system detected".
- **AFC path** (`:820-914`): `GET <base>/server/database/item?namespace=lane_data` with optional
  `X-Api-Key`. Expected shape `{"result": {"namespace": "lane_data", "value": {"lane1": {...}}}}`.
  Per lane object it reads only:

  | key | parsed as | used for |
  |---|---|---|
  | `lane` | **string** → `stoi` (skips lane if empty/non-string/negative) | slot index = tool index |
  | `material` | string | `tray_type`; `has_filament = !material.empty()`; preset id via `filament_id_by_type` or generic table (`:703-740`) |
  | `color` | string | `tray_color`, normalised by `normalize_color_value()` (`:786-818`): strips `#`/`0x`, uppercases, appends `FF` |
  | `bed_temp` | int | `bed_temp` |
  | `nozzle_temp` | int | `nozzle_temp_max` (only if > 0) |

  Object keys (`lane1`), `spool_id`, `weight`, `extruder_index`, `td`, `scan_time` are ignored.
  Vendor/spool id are not used (commit message says "eventually").
- Trays are packed into a fake Bambu AMS payload (`build_ams_payload`, `:475-597`) and parsed by
  `DevFilaSystemParser::ParseV1_0`. This fork uses `AmsUnitShape::Toolchanger` (one 1-slot unit per
  lane, `ams_count = max_lane_index + 1`); upstream Orca uses `Box4` (4 slots per pseudo-AMS).
  Gaps in lane indices become placeholder trays. Multiple AFC units are invisible; lanes are
  flattened by their `lane` integer.
- No detection of AFC vs Happy Hare — whoever wrote `lane_data` wins. `/printer/objects/list` is
  only used for heater/fan/bed-mesh capability probing (`:1596-1615`), never for `AFC`.
- UI: sidebar sync button (`Plater.cpp:3292-3296`), Filament Inventory "Sync from printer"
  (`FilamentInventoryEditor.cpp:307-320, 646-690`), preference `sync_ams_filament_mode`
  (`Preferences.cpp:2004-2008`). Moonraker agent selection is by host type; no per-preset AFC flag.
- History: lane_data fetch introduced `9233005725` (2026-01-27), Happy Hare fallback `055f24ca7a`
  (#12307, 2026-02-14), rename to `fetch_moonraker_filament_data` `189bcafee0` (2026-03-13); all in
  tags v2.3.2+ / v2.4.x. Other agents (Qidi, Snapmaker U1 `SnapmakerPrinterAgent.cpp:163`,
  Creality CFS) use their own endpoints; the Snapmaker agent reads `print_task_config` +
  `filament_detect`, which is exactly what AFC's `set_snapmaker_filament_params` populates
  (`AFC_spool.py:47-118`).

**Consequence:** to be "AFC-compatible" for OrcaSlicer, openACE only has to write
`lane_data/<key>` documents with `lane` (string tool index), `material`, `color`, `bed_temp`,
`nozzle_temp`. Everything else in section 2 is for GUI panels, not the slicer.

---

## 7. Configuration file structure and installer

### 7.1 Files

- `config/AFC.cfg` — `[AFC]` (VarFile, speeds, temps, LED colours, toolchange macro chain:
  `tool_cut/park/poop/kick/wipe/form_tip` + `*_cmd`, hooks `park_pre_load`, `post_load_macro`,
  `post_unload_macro`), `[AFC_prep] enable`, `[delayed_gcode afc_welcome]` → `PREP`,
  `[AFC_form_tip]`. Full option list with defaults lives in `AFC.py:150-320` (every option has a
  trailing comment; `utilities/generate_config_options.py` scrapes them).
- `config/AFC_Macro_Vars.cfg` — `[include macros/*.cfg]` + variable-holder macros
  `_AFC_GLOBAL_VARS`, `_AFC_CUT_TIP_VARS`, `_AFC_POOP_VARS`, `_AFC_KICK_VARS`,
  `_AFC_BRUSH_VARS`, `_AFC_PARK_VARS`, and the per-toolhead `_AFC_<X>_VARS_<extruder>` override
  convention (lines 280-299).
- `config/macros/{AFC_macros,Cut,Park,Poop,Kick,Brush}.cfg` — the helper macros.
- `config/mcu/*.cfg` — board pin aliases (AFC_Lite, MMB, ERB, TurtleNeckv2, ...).
- `templates/AFC_Hardware-*.cfg` — `[force_move]`, `[AFC_extruder extruder]` (`pin_tool_start`
  = pin | `buffer` | `AMS_extruder`, `tool_stn`, `tool_stn_unload`, `tool_sensor_after_extruder`,
  speeds), optional `[AFC_buffer TN]`, commented `[filament_switch_sensor bypass]`.
- `templates/AFC_<Unit>_1.cfg` — per unit type. Pattern:

```ini
[AFC_BoxTurtle Turtle_1]
hub: Turtle_1
extruder: extruder
#buffer: TN

[AFC_stepper lane1]
unit: Turtle_1:1
step_pin/dir_pin/enable_pin, microsteps, rotation_distance
dist_hub: 155
led_index: AFC_Indicator:1
prep: ^!Turtle_1:TRG1
load: ^Turtle_1:EXT1
afc_motor_rwd/fwd/enb ...          # espooler

[AFC_hub Turtle_1]
switch_pin: ...
afc_bowden_length: 1725
move_dis: 75

[AFC_led AFC_Indicator]
```

  Selector units (HTLF/ViViD/Claymore) use `[AFC_stepper <drive>]`, `[AFC_stepper <selector>]`
  and `[AFC_lane laneN]` with `unit:`, `dist_hub`, `load`, `selector`. OpenAMS
  (`templates/AFC_AMS_1.cfg`) uses `[AFC_OAMS OAMS1]` (mcu, thresholds, PTFE length) +
  `[AFC_OpenAMS AMS_1] oams: OAMS1` + `[AFC_lane lane0-3] unit: AMS_1:N load_to_hub: False`
  with **no pins**, `[AFC_hub AMS_1] switch_pin: virtual`, `[AFC_buffer FPS_buffer1] type: FPS_PSF`.

### 7.2 Snapmaker U1 template (`templates/AFC_Hardware_U1.cfg`, `templates/u1_macros/*`)

This is the in-tree toolchanger reference and directly relevant to openACE:

```ini
[AFC_Toolchanger Tools]           # empty section; type defaults to "Toolchanger"

[AFC_extruder e0]
u1_filament_sensor_name: e0_filament   # Snapmaker filament_motion_sensor used as tool_start
toolchanger_unit: Tools
custom_tool_swap: PICK_EXTRUDER0       # Snapmaker stock macros
custom_unselect: PARK_EXTRUDER0
u1_park_detector_name: extruder0
extruder_name: extruder0
custom_load_cmd: AFC_STANDALONE_LOAD_U1
feed_module: left                      # [filament_feed left|right]
feed_channel: e0
tool_stn: 50 / tool_stn_unload: 60 / tool_load_speed: 25 ...
# e1..e3 likewise; no AFC_stepper, AFC_lane, AFC_hub or AFC_led sections at all
```

`AFCExtruder.__init__` sees `toolchanger_unit` and **synthesises a lane** from its own config
section: sets `unit`, `extruder`, `hub: direct`, `standalone: True`, constructs `AFCU1Lane` (or
`AFCLane`) and registers it as `printer.objects["AFC_lane e0"]` (`AFC_extruder.py:284-320`). If
real lanes later attach to the extruder, that synthetic lane is removed (`check_lanes`,
`AFC_extruder.py:392-402`); otherwise the extruder is "standalone" (`no_lanes`,
`AFC_extruder.py:404-421, 955-962`). `AFCU1Lane` mirrors the Snapmaker feeder's presence into
`prep_state/_load_state` via the `filament_feed:port` event (`AFC_lane.py:2237-2346`).

`templates/u1_macros/AFC.cfg` overrides: `force_assign_map: True`, `tool_cut: False`,
`park_pre_load_cmd: SNAPMAKER_PARK_BEFORE_LOAD`, `park_cmd: MOVE_TO_DISCARD_FILAMENT_POSITION`,
`poop_cmd: SNAPMAKER_PURGE`, `wipe_cmd: ROUGHLY_CLEAN_NOZZLE`, `form_tip_cmd:
SNAPMAKER_MOVE_THEN_UNLOAD`, `post_load/unload_macro: SNAPMAKER_EXIT_DISCARD_BIN`,
`tool_max_unload_attempts: 0`. `Snapmaker_macros.cfg` defines those plus
`AFC_STANDALONE_LOAD_U1` (calls Snapmaker `FEED_AUTO MODULE= CHANNEL= LOAD=1`).
`u1_print_start.txt` is an Orca start-gcode with Snapmaker's auto-feed lines commented out.

Runtime U1 hooks: `afc.snapmaker_printer` (`AFC.py:363-369`, detects
`Printer.get_snapmaker_config_dir`), `T<n> A=<val>` pass-through to the renamed stock macro
(`AFC.py:2308-2322`), 15-arg `trapq_append` shim (`AFC_stepper.py:39-92`),
`set_snapmaker_filament_params` writes `print_task_config` so the U1 screen/resume logic sees the
right filament (`AFC_spool.py:47-118`).

### 7.3 Installer (`install-afc.sh`, `include/*.sh`)

Flags `-a <moonraker addr> -k <klipper dir> -m <moonraker.conf> -n <port> -s <service> -b <branch>
-p <printer cfg dir> -y <venv> -t`. Refuses if Happy Hare `mmu.py` is present
(`include/check_commands.sh:72`). Detects Snapmaker via `/etc/os-release` (`include/utils.sh:493-501`)
and switches to `include/U1_extended_firmware_install.sh` (backs up Snapmaker's bundled AFC-lite
files, comments stock T macros, symlinks, restarts `S60klipper`). Otherwise `install_afc()`
(`include/install_functions.sh:235-405`): copies `config/` to `printer_data/config/AFC/`, symlinks
`extras/*.py` into `klippy/extras/` (`link_extensions`, `:15-33`) and adds them to Klipper's
`.git/info/exclude`, copies the chosen unit template + MCU file + hardware file, inserts
`[include AFC/*.cfg]` into `printer.cfg`, patches `pin_tool_start`, toggles, unit rename, absolute
`VarFile`, and appends `[update_manager afc-software]` to `moonraker.conf`. Prompts cover unit type
(`installation_options`, `include/constants.sh:37`), board, buffer type, toolhead sensor vs ramming,
and the macro toggles.

### 7.4 Docs and tests

`docs/` in-tree is six one-line stubs pointing to afcproject.dev. Developer guidance is in
`AGENTS.md` (style + strict unit-test rules), `CONTRIBUTING.md` (PRs to `DEV`, ruff, klippy test
setup). Tests: ~3000 pytest unit tests under `tests/` with a mocked Klippy (`tests/conftest.py`),
and Klippy simulation tests under `tests/klippy/` (`*.test` files with `CONFIG`/`DICTIONARY`,
`ASSERT` gcode from `tests/klippy_testing_plugin.py`, STM32H723 dict). `run-tests.sh --unit|--klippy`.
`tests/klippy/afc_with_lane.cfg` is the minimal working AFC config (one BoxTurtle, one stepper
lane, one hub, `[AFC_extruder extruder]`).

---

## 8. Extensibility: adding a serial-driven unit (ACE)

### 8.1 Hooks that exist today

`afcUnit` (`AFC_unit.py`) is the base class. What the core calls on a unit, and what is
overridable:

| Hook | Called from | Base behaviour | Override needed for ACE? |
|---|---|---|---|
| `system_Test(lane, delay, assignTcmd, enable_movement)` | `PREP` (`AFC_prep.py:220`) | logs "not defined" | **Yes** — must call `TcmdAssign` when `assignTcmd`, set prep/load/loaded state from hardware, call `lane.set_afc_prep_done()`. |
| `prep_load(lane)` / `prep_post_load(lane)` | prep-sensor callback (`AFC_lane.py:1194+`) | not defined | Yes (no-ops are fine, see OpenAMS `:1344-1358`). |
| `eject_lane(lane)` | `LANE_UNLOAD` (`AFC.py:1358`) | not defined | Yes. |
| `unit_load_lane(lane, extruder)` | `load_sequence` (`AFC.py:1644`) via `hasattr` | absent | **Yes** — replaces the whole stepper hub/bowden/toolhead sequence. |
| `unit_unload_lane(lane, extruder)` | `unload_sequence` (`AFC.py:2045`) via `hasattr` | absent | **Yes**. |
| `lane_move(lane, distance, speed_mode)` | `AFCLane.move_advanced` when `stepperless_drive` (`AFC_lane.py:962-969`) | absent | Yes (LANE_MOVE, hub clearing). |
| `lane_unload(lane)` | AFC_functions reset paths | absent | Optional. |
| `get_lane_reset_command(lane, dis)` | `AFC_functions.py:1671` | absent | Optional. |
| `move_to_hub`, `move_to_load`, `load_then_home` | core load/unload when no `unit_load_lane` | stepper homing moves | Only if you don't provide `unit_load_lane` (Toolchanger overrides them to no-ops, `AFC_Toolchanger.py:82-113`). |
| `select_lane`, `unselect_lane`, `return_to_home`, `check_runout` | many | no-ops | Optional. |
| `on_filament_insert/remove` | lane callbacks | sends `afc:lane_inserted` | Optional. |
| LED hooks `lane_loaded/unloaded/loading/tool_loaded/...` | everywhere | drive `AFC_led` | Optional (base handles `led_index=None`). |
| `calibrate_*` | calibration prompts | not defined | Optional; return a message from `calibration_lane_message`. |

Lane-level escape hatches: `stepperless_drive = True` on the unit skips stepper lookup
(`AFC_lane.py:724`); `[AFC_hub x] switch_pin: virtual` makes the hub state the OR of lanes'
`raw_load_state` (`AFC_hub.py:78`, `AFC_lane.py:1093-1100`); a lane with no `load:` pin has
`_load_state = True` by default (`AFC_lane.py:249`) and its `prep_state/_load_state` can be set
directly from polling code (OpenAMS `_poll_oams_sensors`, `AFC_OpenAMS.py:942-1000`);
`custom_load_cmd/custom_unload_cmd` on a lane bypass the unit entirely (`AFC.py:1628-1643,
2033-2043`).

### 8.2 What OpenAMS does (the proof it works)

`afcAMS(afcUnit)` (`AFC_OpenAMS.py:681+`): `stepperless_drive = True`; `[AFC_OAMS]` is a separate
Klipper object that talks to the OAMS MCU; the unit polls `f1s_hes_value`/`hub_hes_value` every
2 s and writes them into `lane.prep_state` / `lane._load_state` / `lane.loaded_to_hub`
(`:901-1000`); `unit_load_lane` drives the OAMS transport then lets AFC's shared toolhead phase run
(`:1569-1657`); `unit_unload_lane` does quick-pull, cut/tip-form via `afc.do_tool_cut_tip_form`,
OAMS retract, `set_tool_unloaded` (`:1589-1615`); `system_Test` reads sensors and assigns T
commands (`:1412-1492`). It registers its own `OAMS_*`/`AFC_OAMS_*` commands and even a
`temperature_oams` sensor factory. It needed no change to `AFC.py` beyond the generic
`hasattr(unit, "unit_load_lane")` hooks (which were added for it; CHANGELOG 2026-07-20).

### 8.3 Assumptions that would still bite an ACE unit

1. **Toolhead phase is shared and stepper-flavoured.** After `unit_load_lane` returns, AFC
   expects `cur_extruder.tool_start` semantics (sensor or `buffer` ramming), `tool_stn` pushes via
   the *Klipper extruder*, and `lane.sync_to_extruder()` (no-op without `drive_stepper`). For ACE,
   whose feeder must keep pushing while the toolhead extruder pulls, you need either the ACE
   "assist/feed" mode running during the toolhead phase, or to do the entire load inside
   `unit_load_lane` and mark `tool_loaded` yourself (as OpenAMS's follower motor does).
2. **Sensor model**: prep (spool present), load (filament at feeder exit), hub (filament past
   merger), tool_start/tool_end. ACE reports per-slot presence and RFID plus a global status; hub
   must be `virtual` or `direct`, and the AFC concepts `loaded_to_hub`/`dist_hub`/
   `afc_bowden_length` become nominal.
3. **Synchronous, blocking command style.** AFC calls hooks synchronously inside the G-code
   handler and uses `reactor.pause`/`toolhead.dwell` for waits (OpenAMS `_wait_for_idle`,
   `:3012`). A serial protocol with async status needs a reactor timer or a background reader; it
   fits, but must never block the reactor for long.
4. **One `extruder_obj` per lane, T names global.** Fine for ACE on a toolchanger, but with two
   ACEs feeding four toolheads the lane→extruder binding must be static config (it is), and
   `SET_MAP` can only swap T names, not move a lane to another toolhead.
5. **Calibration and LED prompts** assume BoxTurtle-style distances; `UNIT_CALIBRATION` etc. will
   print "not defined" unless overridden. Harmless but noisy.
6. **`extras/` symlink install** and `AFC_functions` GUI macro shims are global; the ACE unit
   should reuse `register_mux_command` so it shows up in the same panels.
7. **Version coupling**: the hook surface (`unit_load_lane`, `stepperless_drive`, `lane_move`) has
   no stability guarantee; OpenAMS was reworked in 2026-07 (`CHANGELOG.md:27`). An out-of-tree
   unit module (`AFC_ACE.py` symlinked next to the others) would track a moving target.

### 8.4 Can it be done without forking?

Yes, structurally: an `AFC_ACE.py` providing `load_config_prefix` for `[AFC_ACE ace_1]`, a
`[AFC_lane]` per slot with no pins, `[AFC_hub ace_1] switch_pin: virtual`, `[AFC_extruder eN]`
with `toolchanger_unit` on toolchanger printers, and a serial transport object (analogous to
`[AFC_OAMS]`) would plug into the existing hooks. That is a *plugin to AFC*, which requires the
user to install AFC (installer, Moonraker update_manager, macros, `AFC.var`) and inherits its
stepper-centric core, its hijacking of `M104/M109/PAUSE/RESUME`, and its release cadence.

---

## 9. Toolchanger references (grep summary)

- `AFC_Toolchanger.py` — unit type; `tool_swap` (`SELECT_TOOL T=n` or `custom_tool_swap`),
  `cmd_AFC_UNSELECT_TOOL` (`UNSELECT_TOOL` or `custom_unselect`), toolhead LEDs.
- `AFC_extruder.py:270-278` `toolchanger_unit`, `tool` (klipper-toolchanger `[tool]` object),
  `map`, `custom_tool_swap`, `custom_unselect`; `:897-962` `on_shuttle`, `prep_on_shuttle_check`,
  `is_standalone`; `:1079-1080` status.
- `AFC_lane.py:1725-1730` `tool_swap`; `:1624-1634` `activate_toolhead_extruder`;
  `:435-453` `lane_extruder_index`; `:1653-1692` runout gating on `on_shuttle`/`is_standalone`.
- `AFC.py:94` `extruder:activate_extruder` → `handle_activate_extruder`
  (`AFC_functions.py:538-600`: unsync/disable all non-active lanes, enable current);
  `:266` `disable_homing_check`; `:1490` tool swap in TOOL_LOAD; `:1917-1945` in TOOL_UNLOAD;
  `:2385-2410` heat-next/cool-old in CHANGE_TOOL; `:2740-2815` `_heat_next_extruder`,
  `_cooldown_last_extruder`.
- `AFC_prep.py:128-136` ACTIVATE_EXTRUDER for the toolhead on the shuttle at boot.
- `AFC_functions.py:1418, 1449` calibration selects/unselects tools; `:1255-1256` filters
  standalone-only units from prompts.
- `config/AFC_Macro_Vars.cfg:280-299` per-toolhead macro variable overrides;
  `config/macros/Kick.cfg` is IDEX-aware.
- CI runs on a `multi_extruder` branch (`.github/workflows/tests.yaml`).

---

## Implications for openACE

**What "AFC-compatible" actually buys, ranked by how much of AFC you must imitate:**

1. **OrcaSlicer filament sync — cheap, high value.** The contract is a Moonraker DB namespace,
   not AFC itself. openACE can write `lane_data/<key> = {lane:"<toolidx>", material, color,
   bed_temp, nozzle_temp}` (plus AFC's extra keys for good measure) and delete stale keys at
   startup, exactly as `AFC_lane.send_lane_data` does. Orca cannot tell the difference. Keep
   `lane` a string, `bed_temp`/`nozzle_temp` numbers, `color` `#RRGGBB`. Note the caveats: Orca
   flattens all units by tool index and ignores `extruder_index`; this fork renders one slot per
   lane (`Toolchanger` shape), upstream groups by four.
2. **Spoolman — cheap.** AFC only uses Moonraker's spoolman proxy and the
   `spoolman_set_active_spool` remote method. Both are available to any Klippy extra.
3. **GUI panels (Mainsail/Fluidd/KlipperScreen AFC panels) — medium cost, uncertain value.**
   They read the `AFC` and `AFC_stepper|AFC_lane <name>` printer objects and call the generated
   macro shims. To satisfy them openACE would have to publish objects with those exact names and
   the field set in sections 2.1-2.2 (`units` as `"<type> <name>"`, `maps`, `current_load`,
   `current_state` strings, per-lane `map/prep/load/tool_loaded/loaded_to_hub/material/color/
   weight/spool_id/filament_status/filament_status_led/status`) and register `SET_MAP`,
   `SET_COLOR`, `SET_SPOOL_ID`, `TOOL_LOAD`, `TOOL_UNLOAD`, `LANE_UNLOAD`, `CHANGE_TOOL`, `PREP`
   with matching parameters. That is doable as a shim layer (a `get_status` façade) but I could not
   verify the panels' exact field usage from source; the panels are out of tree and afcproject.dev
   blocked fetches. Treat this as "emulate the documented surface, verify against a panel build."
4. **Full AFC semantics (macro chain, AFC.var, PREP, calibration, buffers) — high cost, low
   value for ACE.** Most of it is about steppers, hubs and bowden lengths that ACE hardware does
   not expose.

**Two viable architectures:**

- **A. Plugin unit inside AFC (`AFC_ACE.py`).** Reuses everything (T mapping, toolchanger
  swaps, macro chain, panels, lane_data, Spoolman, stats) for free; OpenAMS proves the hook set is
  sufficient for a firmware-driven unit. Costs: users must install AFC; ACE feed-during-extrude
  must be squeezed into `unit_load_lane` + the shared toolhead phase; you are coupled to AFC's
  unstable internal hooks and to its hijacking of `M104/M109/PAUSE/RESUME`; multi-ACE + multi-tool
  is expressed purely through static `extruder:` bindings.
- **B. Independent Klipper extra with an AFC-shaped compatibility façade.** Own the ACE
  protocol, state machine and tool-change flow (which for a toolchanger is mostly "select tool,
  feed slot N, purge"), then expose: (1) `lane_data` documents; (2) `printer.objects` named `AFC`
  and `AFC_lane <lane>` with the field subset above; (3) the small command set the panels and
  slicer profiles use (`T<n>`, `CHANGE_TOOL LANE=`, `TOOL_LOAD/UNLOAD`, `SET_MAP`, `SET_COLOR`,
  `SET_MATERIAL`, `SET_SPOOL_ID`, `SET_RUNOUT`, `RESET_AFC_MAPPING`, `PREP`). Costs: must not be
  co-installed with real AFC (name clash on the `AFC` object), and the panel contract is
  reverse-engineered rather than inherited.

**My assessment:** AFC is a good *protocol* target and a mediocre *runtime* target for ACE. Its
externally observable surface is small and stable enough to copy: the `lane_data` namespace
(which Orca and, since Feb 2026, Happy Hare also speak, so it is becoming the de-facto Klipper
MMU→slicer contract), the `AFC`/`AFC_lane` status objects, and a dozen commands. Its internals are
built around stepper lanes homing to switches; ACE fits only through the same escape hatches
OpenAMS uses. If openACE's primary goals are Orca sync and front-end visibility on toolchanger
printers, option B (own core + façade) gets there with far less coupling, and the façade can be
validated against AFC's own `get_status` shapes documented above. If the goal includes reusing
AFC's toolchanger choreography (`AFC_Toolchanger`, per-tool macro vars, heat-next/cool-old,
Snapmaker U1 integration already in-tree), option A is the faster path and the U1 template is a
ready-made starting point: replace `custom_load_cmd: AFC_STANDALONE_LOAD_U1` and the
`filament_feed` mirroring in `AFCU1Lane` with an ACE transport, and the rest already exists.

Open items worth confirming before committing: the exact fields the Mainsail/Fluidd/KlipperScreen
AFC panels read (needs their source), whether Moonraker's `[lane_data]` component is still
planned (AFC keeps the flag), and whether upstream Orca will ever consume `spool_id`/`vendor`
from `lane_data` (commit `189bcafee0` hints it might).
