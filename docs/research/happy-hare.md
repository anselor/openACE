# Happy Hare research (compatibility target study for openACE)

Date: 2026-09-07
Source studied: `moggieuk/Happy-Hare` `main` at commit `937968813ef2` (2026-09-07, version 4.0.0), cloned to
`/tmp/claude-1000/-home-anselor-source-openACE/95d35a59-d489-43c9-ad34-6c6e4254b624/scratchpad/Happy-Hare`.
All paths below are relative to that clone unless noted. Line numbers are from that commit.

OrcaSlicer paths refer to `~/src/OrcaSlicer` (branch `feature/toolchanger-mapping`, a fork of upstream).

## 0. Local repos checked first

| Repo | Relationship |
|---|---|
| `~/source/Hydra-Hare` | Excluded from this analysis at the user's direction (notional discussion, not a project). |
| `~/source/klipper_ams` | Unrelated to HH or ACE. Single design spec for a BambuBus master bridge (drive genuine Bambu AMS units from Klipper over RS-485). |
| `~/source/nozzlebuddy` | Unrelated. No HH or ACE references outside generic docs. |
| `~/source/multiACE` | The user's fork of multiACE (the ACE driver). Not studied here. |

Because none is an HH fork, Happy Hare was cloned fresh.

## 1. Architecture

### 1.1 Module layout

Happy Hare v4 is a Klipper `extras` package, not a single file (54k lines total).

| Path | Role |
|---|---|
| `extras/mmu_machine.py` | Klipper entry point. `[mmu_machine]` section. Builds units, `[mmu_parameters]`, the controller, and the persisted-variable manager. Registers the controller under the printer object name `mmu` (`extras/mmu_machine.py`, `self.printer.add_object('mmu', self.mmu_controller)`). |
| `extras/mmu/mmu_controller.py` (4035 lines) | `MmuController`: the logical MMU. Owns tool/gate selection, print state, pause/resume wrapping, `get_status()`. |
| `extras/mmu/mmu_filament_movement.py` (4142 lines) | Load/unload sequences, bowden moves, homing to sensors, tip forming and purge orchestration. Mixed into the controller. |
| `extras/mmu/mmu_gate_maps.py` | Gate map, TTG map, endless spool groups, slicer tool map, T-macro variable updates. |
| `extras/mmu/mmu_unit.py` | `MmuUnit`: one physical MMU. Reads `[mmu_unit <name>]`, builds gear drives, selector, sensors, encoder, espooler, LEDs, NFC, heater/fans. |
| `extras/mmu/unit/selectors/*.py` | Selector implementations, auto-discovered into `SELECTOR_REGISTRY`. |
| `extras/mmu/unit/mmu_drive.py` | `MmuDrive`: wraps the gear `MmuStepper` plus the extruder stepper and manages sync modes. |
| `extras/mmu/commands/*.py` | One class per G-code command, auto-discovered into `COMMAND_REGISTRY` (`extras/mmu/commands/__init__.py:25-38`). |
| `extras/mmu/mmu_print_state_machine.py` | Print state (`ready`, `started`, `printing`, `paused`, ...) and auto-detection of print start/end. |
| `extras/mmu_stepper.py` | `MmuStepper(ExtruderStepper)`: a Klipper stepper that can flip between manual and extruder-synced modes. Every gear and selector stepper is one of these. |
| `extras/mmu_servo.py`, `extras/mmu_led_effect.py` | Servo and LED helpers. |
| `components/mmu_server.py` | Moonraker component (section 3). |
| `config/base/*.cfg`, `config/macros/*.cfg` | Jinja/Kconfig templates rendered by `installer/build.py` (section 7). |

### 1.2 Object model

Three index spaces exist, and every UI and the slicer depends on the distinction:

- **Gate**: a physical filament path. Gates are numbered globally and sequentially across all units (`extras/mmu_machine.py`: `unit_by_gate[self.num_gates:self.num_gates + unit.num_gates]`; each `MmuUnit` receives `first_gate`). Special values: `TOOL_GATE_UNKNOWN = -1`, `TOOL_GATE_BYPASS = -2` (`extras/mmu/mmu_constants.py:76-77`).
- **Tool**: the logical `T<n>` the slicer uses. There are exactly `num_gates` tools. `ttg_map[tool] = gate` (`extras/mmu/mmu_gate_maps.py:82-88`, default identity).
- **Unit**: a physical MMU (`MmuUnit`), addressed by name or index. Commands that act on hardware take `UNIT=<name|index|ALL>` (`extras/mmu/commands/mmu_base_command.py:76-92`). With a single unit the parameter is implied.

**Gate map** (`extras/mmu/mmu_gate_maps.py:49-60`): nine parallel per-gate lists, all persisted:

| Attribute | Default | Persisted variable |
|---|---|---|
| `gate_status` | `-1` unknown | `mmu_state_gate_status` |
| `gate_filament_name` | `""` | `mmu_state_gate_filament_name` |
| `gate_material` | `""` | `mmu_state_gate_material` |
| `gate_vendor` | `""` | `mmu_state_gate_vendor` |
| `gate_color` | `""` | `mmu_state_gate_color` |
| `gate_temperature` | `default_extruder_temp` | `mmu_state_gate_temperature` |
| `gate_spool_id` | `-1` | `mmu_state_gate_spool_id` |
| `gate_speed_override` | `100` | `mmu_state_gate_speed_override` |
| `gate_spool_rfid` | `""` | `mmu_state_gate_spool_rfid` |

`gate_status` encoding (`extras/mmu/mmu_constants.py:79-82`): `-1` unknown, `0` empty, `1` available, `2` available from filament buffer.

**TTG map**: `ttg_map` list, persisted as `mmu_state_tool_to_gate_map`. `remap_tool(tool, gate)` (`mmu_gate_maps.py:263-270`) rewrites one entry, persists, then `ensure_ttg_match()` keeps `tool_selected` consistent with `gate_selected`.

**Endless spool**: `endless_spool_groups` list (group id per gate, default `range(num_gates)` so each gate is its own group) and `endless_spool_enabled`. On runout, `get_next_endless_spool_gate()` (`mmu_gate_maps.py:212-227`) walks the gates after the current one looking for the same group with `gate_status != EMPTY`, then the runout handler (`extras/mmu/mmu_controller.py:3844-3905`) marks the old gate empty, unloads (optionally ejecting to `endless_spool_eject_gate`), calls `remap_tool(tool_selected, next_gate)` and reloads the same tool. The remap is a normal TTG write, so the slicer's `T<n>` keeps working.

**Slicer tool map** (`mmu_gate_maps.py:566-567`): `{'tools': {"<t>": {color, material, temp, name, in_use}}, 'referenced_tools': [...], 'initial_tool': n|None, 'purge_volumes': [[...]], 'total_toolchanges': n|None}`. Populated only at print start, cleared by `MMU_SLICER_TOOL_MAP RESET=1`.

### 1.3 Multi-unit support (verified)

Yes. `[mmu_machine]` has `units: unit0, unit1, ...` and one `[mmu_unit <name>]` per unit (`extras/mmu_machine.py`). The controller routes every per-gate operation through `mmu.mmu_unit(gate)` (`mmu_controller.py:571-582`). Status arrays for per-gate features are concatenated across units (`mmu_controller.py:695-710`). Only one unit may expose a bypass. The doc page `GettingStarted-Multi-Unit` describes mixing dissimilar units (ERCF + Box Turtle + 3MS) feeding one toolhead through a combiner.

### 1.4 Multi-extruder / toolchanger support

Partial, and only "one MMU unit per extruder":

- Each `[mmu_unit]` has `extruder_name` (default `extruder`) and `toolhead` (name of a `[mmu_toolhead <name>]` section) (`extras/mmu/mmu_unit.py:250-262, 391-405`, `config/base/mmu_hardware.cfg`). Wrappers are shared when two units name the same extruder/toolhead (`add_unit()` in `extras/mmu/unit/mmu_extruder_wrapper.py:76`, `mmu_toolhead_wrapper.py:150`).
- The README claims "multiple toolheads on the same printer". This is IDEX-style: unit A feeds `extruder`, unit B feeds `extruder1`.
- There is no concept of a tool that is a physical head, no docking, and no integration with `klipper-toolchanger`. HH owns the `T<n>` macros (they are generated as `gcode_macro T<n>` calling `MMU_CHANGE_TOOL TOOL=<n>`, `config/base/mmu_macro_vars.cfg:53-56`), which collides with a tool changer that also owns `T<n>`. Open issues #573 (IDEX + ERCF, 2024) and #853 (Bondtech INDX + ViViD, 2025-12) ask for "distinguish tool from filament" and have no maintainer response. Grep for `toolchanger|stealthchanger|tapchanger` in `extras/`, `config/`, `installer/`, README returns nothing.

## 2. Klipper status API: `printer.mmu.get_status()`

Source: `extras/mmu/mmu_controller.py:631-727` plus the dicts it merges in. Queried by Moonraker as `GET /printer/objects/query?mmu`.

### 2.1 Top-level fields

| Field | Type / encoding | Notes |
|---|---|---|
| `enabled` | bool | `MMU ENABLE=0/1` |
| `num_gates` | int | Total across units |
| `is_homed` | bool | All unit selectors homed |
| `print_state` | str | `initialized`, `ready`, `started`, `printing`, `pause_locked`, `paused`, `complete`, `cancelled`, `error`, `standby`, `idle` (`mmu_print_state_machine.py:251-272`, `mmu_controller.py:425,2267,2326,2895`) |
| `unit` | int | Index of selected unit |
| `tool` | int | Selected tool, `-1` unknown, `-2` bypass |
| `gate` | int | Selected gate (or the gate being selected during a move), `-1`/`-2` as above |
| `active_filament` | dict | Attributes of loaded filament |
| `num_toolchanges` | int | Count this print |
| `last_tool`, `next_tool` | int | `next_tool` valid only during a change |
| `slicer_purge` | float | Last `SLICER_PURGE` value, `-1` unset |
| `toolchange_purge_volume` | float | From purge matrix for the current change |
| `last_toolchange` | str | e.g. `T0 > T1` |
| `operation` | str | Saved toolhead operation (`toolchange`, `runout`, ...) |
| `filament` | str | `Loaded`, `Unloaded`, `Unknown` |
| `filament_position` | float | mm from gate |
| `filament_pos` | int | State machine position, `-1..10`: `0` unloaded (parked in gate), `1` homed gate, `2` start bowden, `3` in bowden, `4` end bowden, `5` homed entry, `6` homed extruder, `7` past extruder entry, `8` homed toolhead sensor, `9` in extruder, `10` loaded to nozzle (`mmu_constants.py:84-95`) |
| `filament_direction` | int | `1` load, `0` unknown, `-1` unload |
| `pending_spool_id` | int | Spoolman "next spool" |
| `tool_extrusion_multipliers`, `tool_speed_multipliers` | list[float] per tool | M221/M220 overrides |
| `action` | str | `Idle`, `Loading`, `Unloading`, `Loading Ext`, `Exiting Ext`, `Forming Tip`, `Cutting Tip`, `Heating`, `Checking`, `Homing`, `Selecting`, `Cutting Filament`, `Purging`, `Preload` (`mmu_controller.py:1224-1237`) |
| `sync_drive` | bool | Gear synced to extruder |
| `reason_for_pause` | str | Non-empty while MMU-paused |
| `spoolman_support` | str | `off`, `readonly`, `push`, `pull` |
| `bowden_progress` | int | 0-100, `-1` when idle |
| `print_start_detection` | int | For Klippain |
| `encoder` | dict or None | `encoder_pos`, `detection_length`, `min_headroom`, `headroom`, `desired_headroom`, `detection_mode`, `enabled`, `flow_rate` (`extras/mmu/unit/mmu_encoder.py`) |
| `espooler` | list[str] per gate | `''`, `off`, `rewind`, `assist`, `print` |
| `drying_state` | list per gate | Environment manager state |
| `nfc` | list of per-unit dicts | Only units with readers |
| `selector` | dict | At minimum `has_bypass` (`mmu_base_selectors.py:174-177`), subclasses add more |
| `sensors` | dict[str, bool or None] | Active sensor name to `filament_present`, `None` when disabled (`mmu_sensor_manager.py`) |
| Deprecated but still emitted | `espooler_active`, `runout`, `is_paused`, `is_locked` (alias of `is_paused`, "still referenced in Mainsail"), `is_in_print`, `has_bypass` (always `True`), `clog_detection`, `clog_detection_enabled` | Keep these for front-end compatibility |

### 2.2 Merged from `MmuGateMaps.get_status()` (`mmu_gate_maps.py:846-867`)

| Field | Type |
|---|---|
| `ttg_map` | list[int] gate per tool |
| `endless_spool_groups` | list[int] per gate |
| `endless_spool_enabled` | bool |
| `endless_spool` | bool, deprecated alias used by KlipperScreen/Mainsail/Fluidd |
| `gate_status` | list[int] per gate, `-1/0/1/2` |
| `gate_filament_name` | list[str] |
| `gate_material` | list[str] |
| `gate_vendor` | list[str] |
| `gate_color` | list[str], hex `RRGGBB` or `RRGGBBAA` without `#`, or a W3C color name as entered |
| `gate_temperature` | list[int] |
| `gate_spool_id` | list[int], `-1` none |
| `gate_speed_override` | list[int] percent |
| `gate_spool_rfid` | list[str] |
| `gate_color_rgb` | list[(r,g,b)] floats 0..1 |
| `slicer_tool_map` | dict, shape in 1.2 |
| `slicer_color_rgb` | list[(r,g,b)] per gate |

### 2.3 Merged from sync feedback and extruder wrapper

`sync_feedback_state`, `sync_feedback_enabled`, `sync_feedback_bias_raw`, `sync_feedback_bias_modelled`, `sync_feedback_flow_rate`, `flowguard`, `tangle_prevention` (`extras/mmu/unit/mmu_sync_feedback.py`, all `None` when not fitted, always present "so Moonraker can establish stable subscriptions"). `extruder_filament_remaining`, `filament_remaining`, `filament_remaining_color` (`mmu_extruder_wrapper.py`).

### 2.4 Static machine status: `printer.mmu_machine`

`extras/mmu_machine.py` `get_status()` returns `happy_hare_version`, `num_units`, `num_gates`, and `unit_<i>` dicts from `MmuUnit.get_status()` (`extras/mmu/mmu_unit.py:964-981`): `name`, `display_name`, `vendor`, `version`, `num_gates`, `first_gate`, `selector_type`, `is_homed`, `variable_rotation_distances`, `variable_bowden_lengths`, `require_bowden_move`, `filament_always_gripped`, `has_bypass`, `can_crossload`, `multi_gear`, `filament_buffer`.

### 2.5 Klipper events

`printer.send_event` names (grep of `extras/`): `mmu:bootup`, `mmu:initialized`, `mmu:enabled`, `mmu:disabled`, `mmu:gate_selected`, `mmu:tool_selected`, `mmu:unit_selected`, `mmu:toolchange`, `mmu:printing`, `mmu:not_printing`, `mmu:mmu_paused`, `mmu:mmu_resumed`, `mmu:synced`, `mmu:unsynced`, `mmu:sync_feedback`, `mmu:spoolid_pending`, `mmu:spoolid_not_pending`, `mmu:espooler_burst`, `mmu:espooler_burst_done`. Macro callbacks: `_MMU_ACTION_CHANGED`, `_MMU_PRINT_STATE_CHANGED`, `_MMU_EVENT` (with `EVENT=restart|gate_map_changed|filament_gripped`), `_MMU_PRE_LOAD`, `_MMU_POST_LOAD`, `_MMU_PRE_UNLOAD`, `_MMU_POST_FORM_TIP`, `_MMU_POST_UNLOAD`, `_MMU_POST_PRELOAD` (`config/base/mmu.cfg` `[mmu_parameters]`).

## 3. Moonraker component (`components/mmu_server.py`, 2306 lines)

Section `[mmu_server]`, installed as a symlink into `moonraker/components/`. Options (`mmu_server.py:215,351,1855-1860`):

| Option | Default | Effect |
|---|---|---|
| `enable_file_preprocessor` | True | Placeholder substitution in uploaded gcode |
| `enable_toolchange_next_pos` | True | Inject `NEXT_POS=` into tool changes |
| `update_spoolman_location` | True | Write spool `location` string in Spoolman |
| `num_gates` | 1 | Only for standalone use without a Klipper `mmu` object |

`installer/moonraker_update.txt` adds an `[update_manager happy-hare]` git_repo section plus the three booleans; `installer/build.py:708-733` merges without overwriting user values.

### 3.1 G-code preprocessor (yes, it rewrites uploaded files)

It is not an event hook. At load, `setup_placeholder_processor` replaces `file_manager.METADATA_SCRIPT` with the path of `mmu_server.py` itself plus `-m -n` flags (`mmu_server.py:1855-1860`). Moonraker runs that script on every metadata extraction (upload, first scan). The script rewrites the `.gcode` in place, prepends `; processed by HappyHare` (`:1877`), then chains to the real `metadata.py`.

Slicer detection: `; generated by (PrusaSlicer|SuperSlicer|OrcaSlicer)` or `; BambuStudio` (`:1875-1880`). Metadata parsed (`:1882-1917`):

```
TOOL_DISCOVERY_REGEX = r"((^MMU_CHANGE_TOOL(_STANDALONE)? .*?TOOL=)|(^T))(?P<tool>\d{1,2})"
OrcaSlicer colors    : r"^;\s*filament_colour\s*=\s*(#.*;*.*)$"
TEMPS_REGEX          : r"^;\s*(nozzle_)?temperature\s*=\s*(.*)$"
MATERIALS_REGEX      : r"^;\s*filament_type\s*=\s*(.*)$"
PURGE_VOLUMES_REGEX  : r"^;\s*(flush_volumes_matrix|wiping_volumes_matrix)\s*=\s*(.*)$"
FLUSH_MULTIPLIER     : r"^;\s*flush_multiplier\s*=\s*(.*)$"
FILAMENT_NAMES_REGEX : r"^;\s*(filament_settings_id)\s*=\s*(.*)$"
```

Placeholders substituted on non-comment lines (`:2177-2202`):

| Token | Replacement |
|---|---|
| `!referenced_tools!` | `0,1,3` (sorted tools seen in `T<n>` / `MMU_CHANGE_TOOL` lines; `0` if none) |
| `!total_toolchanges!` | count of those lines |
| `!colors!` | `FF0000,00FF00` (no `#`) |
| `!temperatures!` | `210,220` |
| `!materials!` | `PLA,PETG` |
| `!purge_volumes!` | flat NxN matrix, multiplied by `flush_multiplier` for Orca < 2.3.2 |
| `!filament_names!` | `filament_settings_id` values |

Comment markers `CP TOOLCHANGE WIPE` / `CP TOOLCHANGE END` get `_MMU_STEP_SET_ACTION STATE=12` / `RESTORE=1` appended (purging state for LEDs/UI).

`NEXT_POS` injection (`:2128-2175`): every `T<n>` line (optionally carrying `SLICER_PURGE=`, `SLICER_RETRACTION=`, `SLICER_FW_RETRACTION=`) is replaced with `MMU_CHANGE_TOOL TOOL=<n> <params> NEXT_POS="<x>,<y>" ; T<n>` using the first following `G0/G1` with X and Y. This is how HH knows where to park/restore after a change. Note the file therefore contains `MMU_CHANGE_TOOL`, not `T<n>`, after upload.

### 3.2 Spoolman

Requires Moonraker `[spoolman]` and Spoolman >= 0.18.1. On init it creates spool extra fields `printer_name`, `mmu_gate_map`, `rfid_tag` (`:83-86, 243-278`). All requests carry `X-Printer-Name: <hostname>`. Remote methods registered (`:192-209`): `spoolman_refresh`, `spoolman_get_filaments`, `spoolman_push_gate_map`, `spoolman_pull_gate_map`, `spoolman_clear_spools_for_printer`, `spoolman_set_spool_gate`, `spoolman_unset_spool_gate`, `spoolman_get_spool_info`, `spoolman_display_spool_location`, `spoolman_get_spool_by_uid`, `spoolman_set_spool_uid`, plus (always) `moonraker_push_lane_data`, `moonraker_cleanup_lane_data`. Klipper calls them via `webhooks.call_remote_method` (`mmu_controller.py:3325-3622`). Results come back as G-code: `MMU_GATE_MAP MAP="{gate: {spool_id, material, color, name, temp, bed_temp, vendor, filament_id, rfids}}" [REPLACE=1] FROM_SPOOLMAN=1 QUIET=1`, parsed with `ast.literal_eval` (`extras/mmu/commands/mmu_gate_map.py:81-89`). Modes: `readonly` (fetch attributes only), `push` (local map is truth), `pull` (Spoolman is truth). Active spool is set via Moonraker's built-in `spoolman_set_active_spool`.

### 3.3 Moonraker database `lane_data` (what OrcaSlicer reads)

`push_lane_data()` (`mmu_server.py:1746-1819`) queries the Klipper `mmu` object and writes namespace `lane_data`, key `lane<gate>` (0-based), via `database.insert_batch`:

```python
{"vendor_name": ..., "name": ..., "color": gate_color[gate], "td": None,
 "material": gate_material[gate], "bed_temp": <spoolman or None>,
 "nozzle_temp": gate_temperature[gate] or 200, "scan_time": None,
 "lane": str(gate), "spool_id": spool_id if > 0 else None, "filament_id": <spoolman or None>}
```

Empty or unknown gates (`gate_status` in `-1, 0`) get all-`None` values with only `lane` set. Written at bootup, on every `persist_gate_map()` and on `set_gate_status()` becoming non-empty (`mmu_gate_maps.py:204-205, 321`). `cleanup_lane_data(num_gates)` deletes stale keys. This schema is deliberately AFC-shaped so that OrcaSlicer's generic path works.

**Adoption date, verified.** The claim that HH adopted `lane_data` in February 2026 is correct. GitHub commit history for `components/mmu_server.py`:

| Commit | Date | Message |
|---|---|---|
| `40cc2e5b87` | 2026-02-15 | feat: push gate info to moonraker lane_data to support new orca feature |
| `cca29a5bb3` | 2026-02-24 | feat(mmu_server): populate more data in lane_data for slicers/orca to eventually consume |

The first commit landed one day after OrcaSlicer PR #12307 (2026-02-14) added HH sync; the second added `vendor_name`, `name`, `spool_id`, `filament_id`. Current code: writer `push_lane_data` at `components/mmu_server.py:1746-1819`, cleanup at `:1822-1850`, remote methods registered at `:206-209`, Klipper call sites at `extras/mmu/mmu_controller.py:3325` and `:3337`.

**Per-gate extruder/toolhead information: not exposed.** Each `[mmu_unit]` stores `extruder_name` and `toolhead` (`extras/mmu/mmu_unit.py:255-262, 391-405`), but neither `MmuUnit.get_status()` (`mmu_unit.py:964-992`: `name`, `display_name`, `vendor`, `version`, `num_gates`, `first_gate`, `selector_type`, `is_homed`, feature flags, sensor/heater names) nor `printer.mmu` nor `lane_data` publishes which extruder a unit or gate feeds. A consumer can only infer unit membership from `first_gate`/`num_gates` in `printer.mmu_machine.unit_<i>`. There is no per-gate head field anywhere in HH.

### 3.4 HTTP endpoints

None. No `register_endpoint`, no notifications. Server-internal events `spoolman:set_spool_gate`, `spoolman:unset_spool_gate`, `spoolman:clear_spool_gates` only.

## 4. G-code command surface

Commands are `BaseCommand` subclasses registered with `gcode.register_command` (`extras/mmu/commands/mmu_base_command.py:43-118`). Every command accepts `HELP=1`. Per-unit commands accept `UNIT=`.

### 4.1 Core

| Command | Key parameters | Purpose |
|---|---|---|
| `MMU` | `ENABLE=0/1` | Enable/disable (re-enable resets state) |
| `MMU_CHANGE_TOOL` | `TOOL=` or `GATE=`, `STANDALONE`, `QUIET`, `RESTORE`, `SKIP_TIP`, `SKIP_PURGE`, `NEXT_POS="x,y"`, `SLICER_PURGE`, `SLICER_RETRACTION`, `SLICER_FW_RETRACTION` | The tool change. `T<n>` macros call it. |
| `MMU_LOAD` | `EXTRUDER_ONLY`, `SKIP_PURGE`, `RESTORE` | Load current tool/gate |
| `MMU_UNLOAD` | `EXTRUDER_ONLY`, `SKIP_TIP`, `RESTORE` | Unload |
| `MMU_EJECT` | `GATE`, `FORCE`, `EXTRUDER_ONLY`, `SKIP_TIP`, `RESTORE` | Unload and push out of gate |
| `MMU_SELECT` | `TOOL=` / `GATE=` / `BYPASS=1`, `QUIET` | Select without loading |
| `MMU_SELECT_BYPASS` | | Alias |
| `MMU_PRELOAD` | `GATE` | Pull filament into gate |
| `MMU_HOME` | `UNIT`, `TOOL`, `SKIP_HOMED` | Home selector(s) |
| `MMU_CHECK_GATE` | `TOOLS=`, `GATES=`, `TOOL`, `GATE`, `ALL`, `QUIET` | Probe gates, set availability |
| `MMU_RECOVER` | `TOOL`, `GATE`, `BYPASS`, `LOADED=0/1`, `STRICT` | Fix tool/gate/filament state |
| `MMU_PAUSE` / `MMU_UNLOCK` | `MSG`, `FORCE_IN_PRINT` | MMU pause with lock; unlock restores temps |
| `MMU_RESET` | `CONFIRM=1` | Forget persisted state |
| `MMU_STATUS` | `SHOWCONFIG`, `DETAIL` | Dump state |
| `MMU_STATS` | `RESET`, `TOTAL`, `DETAIL`, counters | Statistics |
| `MMU_PRINT_START` / `MMU_PRINT_END` | `STATE=complete|error|cancelled`, `IDLE_TIMEOUT` | Bookends (usually auto-detected) |
| `MMU_MOTORS_OFF` / `MMU_MOTORS_ON` | `UNIT` | |
| `MMU_SENSORS` | `UNIT`, `SENSOR`, `ENABLE` | Query/enable sensors |
| `MMU_LOG` | `MSG`, `ERROR`, `DEBUG` | Console/log output (used by Moonraker component) |
| `MMU_HELP` | `ALL`, `PARAMS`, category flags | |
| `MMU_TOOL_OVERRIDES` | `TOOL`, `M220`, `M221`, `RESET` | Per-tool speed/extrusion factors |
| `MMU_SYNC_GEAR_MOTOR` | `SYNC=0/1` | |

### 4.2 Mapping and filament management

| Command | Parameters |
|---|---|
| `MMU_TTG_MAP` (aka `MMU_REMAP_TTG`, brief says so) | `MAP=g,g,g` bulk (index = tool), or `TOOL=t GATE=g [AVAILABLE=0/1]`, `RESET=1`, `DETAIL=1`, `QUIET=1`. No args prints the map. |
| `MMU_GATE_MAP` | `GATE=g` / `GATES=g,g`, `NAME`, `MATERIAL`, `VENDOR`, `COLOR` (W3C name or `RRGGBB[AA]` no `#`), `SPOOLID`, `TEMP`, `SPEED=%`, `RFID`, `AVAILABLE=-1/0/1/2`, `BYPASS=1`, `NEXT_SPOOLID`, `RESET=1`, `DETAILS=1`, `QUIET=1`; hidden `MAP=` dict + `REPLACE=1 FROM_SPOOLMAN=1` used by Moonraker. |
| `MMU_ENDLESS_SPOOL` | `ENABLE=0/1`, `GROUPS=a,a,b,b`, `RESET=1`, `QUIET` |
| `MMU_SLICER_TOOL_MAP` | See section 5 |
| `MMU_CALC_PURGE_VOLUMES` | `MIN`, `MAX`, `MULTIPLIER`, `SOURCE` |
| `MMU_SPOOLMAN` | `SYNC=1`, `CLEAR=1`, `REFRESH=1`, `FIX=1`, `SPOOLID= GATE=`, `PRINTER=`, `SPOOLINFO=` |
| `MMU_SPOOLMAN_TAG`, `MMU_NFC`, `MMU_NFC_SCAN` | NFC/RFID |

### 4.3 Hardware, calibration, test, internal

`MMU_CALIBRATE_GEAR`, `MMU_CALIBRATE_ENCODER`, `MMU_CALIBRATE_SELECTOR`, `MMU_CALIBRATE_SELECTOR_INDEXES`, `MMU_CALIBRATE_ROTARY_SELECTOR`, `MMU_CALIBRATE_SERVO_SELECTOR`, `MMU_CALIBRATE_GATE`, `MMU_CALIBRATE_BOWDEN`, `MMU_CALIBRATE_TOOLHEAD`, `MMU_CALIBRATE_PSENSOR`, `MMU_SERVO`, `MMU_GRIP`, `MMU_RELEASE`, `MMU_ENCODER`, `MMU_ESPOOLER`, `MMU_FAN`, `MMU_HEATER`, `MMU_FLOWGUARD`, `MMU_SYNC_FEEDBACK`, `MMU_LED`, `MMU_SET_LED`, `MMU_TEST_*` (BUZZ_MOTOR, CONFIG, FORM_TIP, GRIP, HOMING_MOVE, LOAD, MOVE, PURGE, RUNOUT, TRACKING), `MMU_SOAKTEST_*`, `_MMU_STEP_*` (LOAD_GATE, UNLOAD_GATE, LOAD_BOWDEN, UNLOAD_BOWDEN, HOME_EXTRUDER, LOAD_TOOLHEAD, UNLOAD_TOOLHEAD, SET_FILAMENT, SET_ACTION; the composable steps for user-defined sequences), `__MMU_SENSOR_INSERT/REMOVE/RUNOUT`, `__MMU_ENCODER_INSERT/RUNOUT`, `__MMU_BOOTUP`, `_MMU_TEST`.

HH also wraps `PAUSE`, `RESUME`, `CLEAR_PAUSE`, `CANCEL_PRINT` by renaming the originals to `__PAUSE` etc. and registering its own (`mmu_controller.py:242-262`), so it is always the outermost wrapper.

### 4.4 Macro-level commands (in `config/macros/mmu_software.cfg`)

`MMU_START_SETUP`, `MMU_START_CHECK`, `MMU_START_LOAD_INITIAL_TOOL`, `MMU_END [UNLOAD=1]`, plus the generated `T0..T<n-1>` macros (`gcode: MMU_CHANGE_TOOL TOOL=<i>`, with `variable_color` / `variable_spool_id` updated at runtime by `update_t_macros()` so Mainsail/Fluidd show tool colors, `mmu_gate_maps.py:519-556`).

### 4.5 How `T<n>` resolves to a gate

1. Slicer emits `T3`. After upload the Moonraker preprocessor has rewritten it to `MMU_CHANGE_TOOL TOOL=3 NEXT_POS="x,y" ; T3`. If not preprocessed, the `T3` macro calls `MMU_CHANGE_TOOL TOOL=3`.
2. `MMU_CHANGE_TOOL` (`extras/mmu/commands/mmu_change_tool.py:118-147`) accepts `TOOL=` or a UI-driven `GATE=`; for `GATE=` it finds tools mapped to that gate and may remap the current tool.
3. `select_tool(tool)` (`mmu_controller.py:3233-3245`): `gate = self.ttg_map[tool]`, then `select_gate(gate)` which resolves the unit by gate, homes if needed, calls `unit.selector.select_gate(gate)`, and fires `mmu:gate_selected` / `mmu:tool_selected`.
4. Print-time remapping: `MMU_TTG_MAP TOOL=t GATE=g` (or the UI) rewrites `ttg_map`; endless spool does the same automatically on runout; `MMU_SLICER_TOOL_MAP ... AUTOMAP=<strategy>` at print start remaps each referenced tool to the gate whose filament name / material / color best matches (`mmu_gate_maps.py:692-815`; `spool_id` strategy is a placeholder).

## 5. The slicer tool map and what OrcaSlicer must emit

HH receives per-tool data only through `MMU_START_SETUP`, which is expected in the printer profile's start gcode (from `config/macros/mmu_software.cfg:30-37` and the OpenEYE profile in Orca):

```
MMU_START_SETUP INITIAL_TOOL={initial_tool} TOTAL_TOOLCHANGES=!total_toolchanges! REFERENCED_TOOLS=!referenced_tools! TOOL_COLORS=!colors! TOOL_TEMPS=!temperatures! TOOL_MATERIALS=!materials! FILAMENT_NAMES=!filament_names! PURGE_VOLUMES=!purge_volumes!
MMU_START_CHECK
MMU_START_LOAD_INITIAL_TOOL
...
MMU_END          ; in end gcode
```

`MMU_START_SETUP` (`mmu_software.cfg:67-190`) calls `MMU_PRINT_START`, tolerates unsubstituted `!tokens!`, then issues `MMU_SLICER_TOOL_MAP RESET=1 PURGE_VOLUMES=... NUM_SLICER_TOOLS=... INITIAL_TOOL=... TOTAL_TOOLCHANGES=...` followed by one `MMU_SLICER_TOOL_MAP TOOL=t TEMP= MATERIAL= COLOR= NAME= [USED=0] AUTOMAP=<strategy>` per slicer extruder. `MMU_SLICER_TOOL_MAP` (`extras/mmu/commands/mmu_slicer_tool_map.py`) accepts `PURGE_VOLUMES` of length 1, N, 2N or NxN and expands to an NxN matrix indexed `[to][from]`. `MMU_START_CHECK` runs `MMU_CHECK_GATE TOOLS=<referenced>`; `MMU_START_LOAD_INITIAL_TOOL` runs `MMU_CHANGE_TOOL STANDALONE=1 RESTORE=0 TOOL=<initial>`.

OrcaSlicer itself emits nothing HH-specific. The `{initial_tool}` placeholder is standard Orca; the `!...!` tokens are inert text that HH's Moonraker preprocessor fills from `; filament_colour`, `; filament_type`, `; nozzle_temperature`/`; temperature`, `; filament_settings_id`, `; flush_volumes_matrix` comments. If the file bypasses Moonraker's metadata step (e.g. USB, OctoPrint), HH logs "gcode pre-processor is probably disabled" and continues with defaults.

## 6. OrcaSlicer integration (grep of `~/source/OrcaSlicer/src`)

Implemented in `src/slic3r/Utils/MoonrakerPrinterAgent.cpp` as a pull-mode `fetch_filament_info()` (`MoonrakerPrinterAgent.hpp:72-74`), triggered by the sidebar "sync filaments" action (`Plater.cpp:4225-4260`) and the fork's `FilamentInventoryEditor.cpp:650-660`.

Detection order (`MoonrakerPrinterAgent.cpp:659-690`):

1. `GET {base}/server/database/item?namespace=lane_data` (`:826`). Expected `{"result": {"namespace": "lane_data", "value": {"lane0": {...}, ...}}}`. Per lane it reads `lane` (string, parsed with `stoi`, used as the tool/slot index), `color`, `material`, `bed_temp`, `nozzle_temp` (`:868-889`). Lanes with a valid `lane` index but empty `material` are kept as empty trays (`has_filament=false`); only the `mmu` fallback path skips empty gates. `vendor_name`, `name`, `spool_id`, `filament_id` are ignored (open Orca issues #13006/#13048 ask for `filament_id` matching).
2. Fallback `GET {base}/printer/objects/query?mmu` (`:923`). Expected `{"result": {"status": {"mmu": {...}}}}`. Reads `num_gates` (must be > 0), and the arrays `gate_status`, `gate_material`, `gate_color`, `gate_temperature` (`:978-995`). Loop `gate_idx < num_gates`; `gate_status <= 0` skipped (comment: "-1 = unknown, 0 = empty, 1 or 2 = available"); tray index = gate index; `bed_temp = 0`. `ttg_map`, `gate_spool_id`, `gate_filament_name` and unit info are not read.

Mapping: material string to preset via `PresetCollection::filament_id_by_type` else a static table (`PLA`→`OGFL99`, `PETG`→`OGFG99`, `ABS`→`OGFB99`, ...) (`:703-770`); color normalized to `RRGGBBAA` (`:787-820`); everything is packed into a synthetic Bambu AMS JSON (`build_ams_payload`, `:474-620`) with one 1-slot unit per lane so the existing AMS UI maps trays to filaments. Tool n equals lane n equals gate n; Orca performs no TTG remapping.

History: PR #12307 (2026-02-14, "support Happy Hare as alternative to AFC") added the `mmu` path; commit `189bcafee0` (2026-03-13) made `lane_data` the preferred path because HH started writing it. AFC support predates both (Jan 2026).

Only vendor profiles carry HH gcode: `resources/profiles/OpenEYE/machine/fdm_openeye_common.json` (`MMU_START_SETUP ... MMU_START_CHECK ... MMU_START_LOAD_INITIAL_TOOL`, `MMU_END`, layer change `_MMU_UPDATE_HEIGHT`). `GCodeProcessor.cpp:4261-4278` parses `; EXTERNAL_PURGE <mm3>` comments emitted by HH purge macros.

**Practical consequence:** to make Orca's sync work, a project needs either (a) a Moonraker DB namespace `lane_data` with `lane<n>` docs carrying `lane`, `material`, `color`, `nozzle_temp`, `bed_temp`, or (b) a Klipper object literally named `mmu` with `num_gates`, `gate_status`, `gate_material`, `gate_color`, `gate_temperature`. Option (a) is the one Orca checks first and is Klipper-object-name agnostic.

## 7. Config structure

Installed layout (from `installer/build.py:778-800`): `printer.cfg` gets `[include mmu/base/*.cfg]` and `[include mmu/macros/*.cfg]`, optional `mmu/optional/client_macros.cfg` and `mmu_menu.cfg`. Templates in `config/base/` are rendered from Kconfig (`installer/Kconfig*`, `make menuconfig`) with `[[PARAM_X]]` and `[% jinja %]` syntax.

| File | Sections | Purpose |
|---|---|---|
| `mmu/base/mmu.cfg` | `[mmu_machine]` (`happy_hare_version`, `units`), `[mmu_parameters]` (shared software behavior: logging, speeds, tip forming, purge, `endless_spool_enabled`, `endless_spool_groups`, `endless_spool_eject_gate`, `spoolman_support`, `t_macro_color`, `default_extruder_temp`, `startup_reset_ttg_map`, `print_start_detection`, `gcode_load_sequence`, `gcode_unload_sequence`, all callback macro names), `[mmu_toolhead <name>]` (extruder/toolhead sensor pins, extruder-to-nozzle distances), `[mmu_led_effect ...]`, servos, blobifier | Software and shared machine |
| `mmu/base/mmu_hardware.cfg` | `[mcu ...]`, `[mmu_unit <name>]` (`vendor`, `version`, `num_gates`, `display_name`, `encoder`, `buffer`, `espooler`, `toolhead`, `extruder_name`, fans, sensors, heaters, NFC, `selector_stepper`, `selector_servo`, `gear_stepper` or `gear_steppers`, `selector_type`, `variable_bowden_lengths`, `variable_rotation_distances`, `require_bowden_move`, `filament_always_gripped`, `show_bypass`), `[mmu_stepper <unit>_gear[_i]]` + TMC sections, `[mmu_stepper <unit>_selector]`, `[mmu_servo ...]`, `[mmu_sensors <unit>]`, `[mmu_encoder <unit>]`, `[mmu_espooler <unit>]`, `[mmu_buffer <unit>]`, `[mmu_leds <unit>]`, `[mmu_nfc_reader ...]`, temperature/fan/heater sections | Physical hardware, one block per unit |
| `mmu/base/mmu_parameters.cfg` | `[mmu_unit_parameters <name>]` per unit: selector speeds/angles, `select_tool_macro`, gear speeds, `gate_homing_endstop`, `gate_parking_distance`, bowden, extruder homing, toolhead loading, sync, flowguard, espooler, heater, fan, NFC, `autocal_*`, `skip_cal_*`, `startup_home_selector`, `encoder_move_validation` | Per-unit tunables |
| `mmu/base/mmu_macro_vars.cfg` | `[save_variables] filename: mmu_vars.cfg`, generated `[gcode_macro T<i>]`, `[extruder] max_extrude_*` overrides, `[respond]`, `[pause_resume]`, `[virtual_sdcard]`, `_MMU_SOFTWARE_VARS`, `_MMU_SEQUENCE_VARS`, etc. | Macro variables and Klipper prerequisites |
| `mmu/macros/*.cfg` | `mmu_software.cfg` (print start/end), `mmu_sequence.cfg` (`_MMU_LOAD_SEQUENCE`, `_MMU_UNLOAD_SEQUENCE`, pre/post hooks), `mmu_form_tip.cfg`, `mmu_cut_tip.cfg`, `mmu_purge.cfg`, `blobifier.cfg`, `mmu_state.cfg`, `mmu_misc.cfg` | User-editable macros |
| `mmu_vars.cfg` | `[Variables]` file used by Klipper `save_variables` | Persistence |

Persistence (`extras/mmu/mmu_utils.py` `SaveVariableManager`): wraps Klipper `save_variables`, coalesces writes on a reactor timer, verifies by re-read. Keys are all `mmu_state_*` (gate map lists, `mmu_state_tool_to_gate_map`, `mmu_state_endless_spool_groups`, `mmu_state_enable_endless_spool`, `mmu_state_gate_selected`, `mmu_state_tool_selected`, `mmu_state_filament_pos`, `mmu_state_filament_remaining[_color]`, `mmu_state_sensor_enabled`), `mmu_statistics_*`, `mmu_bowden_lengths`, `mmu_gear_rotation_distances`, `mmu_selector_*`, `mmu_encoder_*`, `mmu__revision` (`mmu_constants.py:247-289`).

## 8. Extensibility: could an ACE be a Happy Hare unit without forking?

### 8.1 The selector abstraction

`BaseSelector` (`extras/mmu/unit/selectors/mmu_base_selectors.py:39-206`) is small: `home()`, `select_gate(gate)` (non-overridable; translates to unit-local `lgate` then calls `_select_gate(lgate)`), `restore_gate`, `filament_drive/release/hold_move`, `get_filament_grip_state`, `set_filament_grip`, `enable/disable_motors`, `buzz_motor`, `has_bypass`, `get_status`, `get_uncalibrated_gates`. Registered types (`extras/mmu/mmu_unit.py:55-62`): `VirtualSelector` (type-B, per-gate gear, "always homed"), `LinearSelector`, `LinearServoSelector`, `ServoSelector`, `RotarySelector`, `IndexedSelector` (ViViD), `LinearMultiGearSelector` (type-C), and `MacroSelector` (calls a user macro `select_tool_macro GATE=n LGATE=n [S0=..]`, `mmu_macro_selector.py`). New selectors are auto-registered by dropping a module into `extras/mmu/unit/selectors/` (`__init__.py`), so a `SerialSelector` would not require touching core code, but that alone is not enough (next point).

### 8.2 The hard constraint: every unit must have Klipper steppers

The selector only chooses a gate. Filament motion always goes through `MmuDrive` -> `MmuStepper(ExtruderStepper)` (`extras/mmu/unit/mmu_drive.py:26-34, 222`), and `MmuUnit.__init__` unconditionally instantiates `MmuStepper` from `[mmu_stepper <gear_stepper>]` (`extras/mmu/mmu_unit.py:335-345`, `config.getsection(section)` raises if absent). `MmuStepper` is a real Klipper `ExtruderStepper` and needs `step_pin`/`dir_pin`/`enable_pin`. Load/unload sequences (`mmu_filament_movement.py:2320-2700`) are written in terms of stepper moves homed to sensors or encoder.

There are two escape hatches, neither clean:

- `gcode_load_sequence: 1` / `gcode_unload_sequence: 1` (`mmu_filament_movement.py:2397-2407, 2689-2698`) route the whole load/unload to user macros `_MMU_LOAD_SEQUENCE FILAMENT_POS= LENGTH= FULL= HOME_EXTRUDER= SKIP_EXTRUDER= EXTRUDER_ONLY=` and `_MMU_UNLOAD_SEQUENCE ... PARK_POS=`. A macro could call an ACE serial driver's commands and then `_MMU_STEP_SET_FILAMENT STATE=10`. But the unit still needs a dummy `[mmu_stepper]` (unused MCU pins) to construct, calibration gates (`CALIBRATED_ESSENTIAL = GEAR_0|ENCODER|SELECTOR|BOWDENS`, `mmu_constants.py:319-326`) must be satisfied or skipped via `skip_cal_*`/`autocal_*`, and gate status probing (`MMU_CHECK_GATE`, runout detection, `validate_gate_status`) assumes HH-registered sensors.
- `MacroSelector` handles selection but still uses `MmuDrive` for feeding.

No serial/UART/CAN-command MMU exists in HH. QIDI Box is supported only by flashing Klipper onto the Box MCU and driving its steppers directly (`VENDOR_QIDI` profile, `mmu_unit.py:121,295`). Issue #786 (ACE Pro support, 2025-09) has no response. The only "ACE" code is the NFC tag parser for Anycubic spool tags (`extras/mmu/unit/nfc/tag_parser.py:877-910`), unrelated to the unit.

### 8.3 Fake-Klipper test harness

`test/` provides a fake Klipper harness (`make test`, `test/README.md`) that renders real config templates and runs commands without hardware. Useful reference if openACE wants a similar harness, and evidence that HH's core is testable off-printer.

## 9. Happy Hare with tool changers

No documented combination. Findings (details in section 1.4): README wording is "multiple toolheads" meaning one MMU unit bound per extruder; issues #573 and #853 request tool-versus-filament separation and are unanswered; `T<n>` ownership collides with klipper-toolchanger; nothing in code, config, installer or docs mentions toolchangers..


## Implications for openACE

**What "Happy Hare compatible" can realistically mean.** There are three different things that could be targeted, and they have very different costs:

1. **Front-end and slicer status compatibility**: publish a Klipper object named `mmu` whose `get_status()` carries the fields in section 2 (at least `enabled`, `num_gates`, `tool`, `gate`, `filament`, `filament_pos`, `print_state`, `action`, `is_locked`/`is_paused`, `ttg_map`, `gate_status`, `gate_material`, `gate_color`, `gate_temperature`, `gate_spool_id`, `gate_filament_name`, `endless_spool_groups`, `slicer_tool_map`), plus a Moonraker `lane_data` namespace with the section 3.3 schema. This is data-shape work only. Mainsail, Fluidd and KlipperScreen HH panels key on `printer.mmu` and on `printer.mmu_machine`, and OrcaSlicer's sync reads `lane_data` first, `mmu` second (section 6). Orca ignores `ttg_map` and treats lane n as tool n.
2. **Command compatibility**: accept `MMU_CHANGE_TOOL`, `MMU_LOAD`, `MMU_UNLOAD`, `MMU_EJECT`, `MMU_SELECT`, `MMU_HOME`, `MMU_CHECK_GATE`, `MMU_TTG_MAP`, `MMU_GATE_MAP`, `MMU_ENDLESS_SPOOL`, `MMU_SLICER_TOOL_MAP`, `MMU_RECOVER`, `MMU_PAUSE`/`MMU_UNLOCK`, `MMU_PRINT_START`/`MMU_PRINT_END`, `MMU_STATUS`, `MMU_LOG`, and the macro layer (`MMU_START_SETUP`, `MMU_START_CHECK`, `MMU_START_LOAD_INITIAL_TOOL`, `MMU_END`, `T<n>`). The front-ends issue a subset of these (change tool by gate, eject, check gate, gate map edits, TTG edits, endless spool toggle, recover). The parameter surfaces are documented in section 4 and are stable in practice.
3. **Running the actual Happy Hare code with an ACE as a unit**: not feasible without a fork (section 8.2). HH's motion core is stepper-centric, its calibration and sensor model assume HH-owned Klipper objects, and there is no serial-unit type. The macro-sequence escape hatch still requires a dummy stepper and would leave runout/gate-check semantics inconsistent.

**Fit against the toolchanger requirement.** This is the larger structural mismatch. HH has exactly `num_gates` tools, one filament path to one nozzle per unit, and owns `T<n>`. openACE needs a tool that resolves to (head, gate) and a `T<n>` that may be a head swap, a filament swap, or both; HH has no place in its object model for a head. Mimicking HH's status while adding head fields is additive and does not break HH-aware UIs, but front-end panels will show a flat gate list and will not understand heads.

**HH versus AFC as the compatibility target (structural view, AFC not deeply researched here).**

- AFC's model is lane/unit/extruder oriented: AFC has a first-class `extruder` object per toolhead and maps lanes to extruders, which is closer to a multi-head machine than HH's single-nozzle-per-unit model. HH's model is tool/gate with one toolhead per unit.
- AFC is what defined the `lane_data` Moonraker schema that OrcaSlicer prefers; HH adopted it in 2026. Either target satisfies Orca sync; the `lane_data` route is decoupled from the Klipper object name, so openACE can satisfy Orca without committing to either object name.
- HH's front-end ecosystem (Mainsail/Fluidd MMU panels, KlipperScreen) is mature and keys on `printer.mmu`. AFC has its own Mainsail/Fluidd panel keyed on `printer.AFC`. Both are hard-coded to their object; openACE cannot satisfy both with one object without publishing two.
- HH's Moonraker preprocessor rewrites `T<n>` into `MMU_CHANGE_TOOL ... NEXT_POS=` and fills `!placeholders!`; an openACE printer that wants HH start-gcode compatibility must either ship a compatible preprocessor (only one component can own `METADATA_SCRIPT`) or accept the `MMU_START_SETUP` parameters unfilled and read slicer metadata another way.

**Recommendation.** Treat HH as a *status and command dialect* to emulate, not as a runtime to extend: publish `printer.mmu` with the section 2 field set (including the deprecated aliases UIs still read), write `lane_data` with the section 3.3 schema, implement the section 4 core/mapping commands with HH parameter names, generate `T<n>` macros that call the openACE change-tool command, and extend the status with additive head fields (units, gate-to-head wiring, tool heads). Decide the AFC question after the AFC research lands, with the specific test being which of the two models represents "tool = head + gate" with the least distortion. If HH front-end panels matter more than a head-aware model, HH is the better dialect; if a per-extruder model matters more, AFC's shape is closer.
