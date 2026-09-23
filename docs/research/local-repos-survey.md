# Local repo survey — ACE / ACE2 + Klipper tool changers

Surveyed 2026-09-07 in `~/source`. Scope: what each repo is, its git remote and
branch, and whether it carries anything about Anycubic ACE, AFC, Happy Hare,
tool changers, `T<n>` macros, or the Snapmaker U1 / Wondermaker ZR Ultra Klipper
configs.

---

## Directly relevant to ACE / tool changers

### `~/source/multiACE`
Remote `git@github.com:decay71/multiACE.git`, currently on branch
`upstream-fixes`. Last commit 2026-08-02, "fix: head_ace restore path still
clamped to 4 units".

A fork-descendant of SnapACE that adds multiple Anycubic ACE Pro and ACE Pro 2
units on a Snapmaker U1 running Klipper, with per-head mode, background swaps at
the park position, parallel preload, pickup-cleaning, and custom temp and tip
forming. README claims about 90% of the code is now its own and roughly 5x the
original size. Version 0.99.6.1b. ACE Pro 2 units need firmware 1.1.31.

Layout:

- `~/source/multiACE/multiace/` — the shipped product
  - `klipper/extras/ace.py`, `ace_protocol.py`, `ace_protocol_v2.py`, `ace_bg_swap.py`
  - `klipper/extras/filament_feed_ace.py`, `filament_switch_sensor_ace.py`
  - `klipper/kinematics/extruder_ace.py`
  - `config/extended/ace.cfg`, `config/extended/multiace/ace_mode_switch.sh`
  - `web/` — `backend/main.py`, `frontend/app.js`, `frontend/preflight_pyodide_worker.js`, `deploy/S98multiace-web`
  - `i18n/en.json`, `i18n/de.json`
  - `tools/multiace_update.sh`, `tools/merge_ace_cfg.py`, `tools/multiace_v2d.init`
  - `install_multiace.sh`, `uninstall_multiace.sh`, `README.md`, `README_DE.md`
- `~/source/multiACE/gateway/` — untracked; only stale `__pycache__` remains in the working tree on this branch
- `~/source/multiACE/README.md`, `LICENSE` (GPL-3.0)

**Upstream attribution for ACE protocol reverse engineering** — from
`~/source/multiACE/README.md` around line 605 and `multiace/README.md` line 419:

- **DuckACE** by utkabobr, `https://github.com/utkabobr/DuckACE` — ACE Pro reverse engineering and protocol documentation
- **hakimio** — ACE Pro 2 reverse engineering and support; also `https://gist.github.com/hakimio/39c71fa7174e699c6470b7c79323b189` referenced at README line 64, with background in `https://github.com/BlackFrogKok/SnapAce/issues/7`
- **SnapACE** by BlackFrogKok, `https://github.com/BlackFrogKok/SnapACE` — foundation for ACE Pro Klipper integration, and the project multiACE forked from
- Klipper — `https://github.com/Klipper3d/klipper`

Licensed GPL-3.0 as a derivative of SnapACE and Klipper. Pinout reference:
`https://github.com/BlackFrogKok/SnapAce/blob/main/.github/img/pinout.png`.

### `~/source/klipper_ams`
Branch `main`, **no git remote**. Last commit 2026-07-06.

Docs only — a single file:
`~/source/klipper_ams/docs/superpowers/specs/2026-07-06-bambu-peripheral-bridge-design.md`.

Design spec for letting a Klipper printer (initial target: Snapmaker U1) drive
genuine, unmodified Bambu Lab peripherals (AMS, AMS Lite, AMS 2 Pro, AMS HT,
Filament Track Switch, TPU Feeder) by speaking BambuBus in the printer / bus
master role, over a USB-attached microcontroller with an RS-485 transceiver. The
spec explicitly contrasts itself with OpenAMS (rips out the Bambu controller,
replaces with custom CAN/FPS electronics) and BMCU / AMCU (emulate an AMS in the
peripheral/slave role so a genuine Bambu printer drives third-party hardware).

No ACE, AFC, or Happy Hare content.

---

## Wondermaker ZR Ultra printers

Both ZR Ultra repos show the same stock mechanism: a **real physical tool
changer with docks and locks**. It is not a viesturz `[toolchanger]` setup, and
there is no Happy Hare or AFC anywhere in either repo.

### `~/source/WonderMaker-ZR-Ultra-S-Mods`
Remote `git@github.com:clutchkick512/WonderMaker-ZR-Ultra-S-Mods.git`, branch
`main`. Last commit 2026-08-03.

Community mods for the WonderMaker ZR Ultra S. Loose `.cfg` files at the top
level, no `printer.cfg`. Three advertised projects: WonderSync (Moonraker
compatibility bridge for OrcaSlicer filament sync with the touchscreen, status
experimental, v0.1.0), improved macros, and community-tested config changes.

Files: `macros.cfg`, `stock_macros.cfg`, `change_macros.cfg`,
`stock_change_macros.cfg`, `change_extruder.cfg`, `fz-wipe-nozzle.cfg`,
`Experimental/WonderSync/wondermaker_mmu.py`.

**How the tool change works.** In `change_macros.cfg` and
`stock_change_macros.cfg`, `[gcode_macro T0]` through `T3` sit at lines 221, 227,
232 and 237. Each reads a `box_modify_t<n>` saved variable and calls
`_CHANGE_TOOL T=<n>`:

```
[gcode_macro T0]
gcode:
    {% set T0_target = printer.save_variables.variables.box_modify_t0|int %}
    _CHANGE_TOOL T={T0_target}
```

Supporting macros, all in `change_macros.cfg`:

| Macro | Line |
|---|---|
| `UNLOCK`, `_UNLOCK_TOOL`, `_CHECK_AND_UNLOCK`, `UNLOCK_TOOL_FINISH` | 1, 7, 59, 77 |
| `LOCK`, `_LOCK_CHECK`, `_LOCK_TOOL`, `_CHECK_AND_LOCK`, `_LOCK_TOOL_FINISH` | 95, 107, 120, 167, 182 |
| `_CHECK_T_SEQUENCE` | 201 |
| `T0` .. `T3` | 221 .. 237 |
| `_CHANGE_TOOL`, `_CHECK_CHANGE_TOOL_AGAIN`, `_CHANGING_TOOL`, `_CHECK_CHANGE_TOOL` | 244, 276, 288, 345 |
| `_raise_z`, `_descend_z` | 412, 436 |
| `_check_tool_exist`, `_check_hall_sensor`, `_check_current_extruder_value` | 448, 465, 478 |
| `_WAIT_TOOL_TEMPERATURE`, `_SAVE_SPEED`, `_RESTORE_SPEED` | 505, 532, 556 |
| `GET_TOOL_POSITION`, `SAVE_T_POSITON`, `_SAVE_TOOL_POSITION`, `CALIBRATE_TOOL_POSITION` | 578, 596, 651, 665 |
| `PARK_CURRENT_TOOL`, `PARK_CURRENT_TOOL_RETRY` | 682, 689 |
| `_OFFSET_SET`, `_OFFSET_RESET` | 699, 719 |

Dock occupancy comes from `filament_switch_sensor docked<n>`, checked in
`_CHECK_T_SEQUENCE`, which sets `fail_flag` to -5 and responds "sequence error"
on a mismatch. State is persisted through `save_variables` (`fail_flag`,
`is_nozzle_setting`, `current_extruder_backup`, `box_modify_t<n>`).

`change_extruder.cfg` defines the shuttle hardware: `[custom_hall]` on
`EX_T:PA1`, `[duplicate_pin_override]`, `filament_switch_sensor sensor_a` /
`sensor_b`, an `[echelon_stepper trans_stepper]` (the gear-change motor) on a
`[tmc2209]` with `[stall_sensor ET_STALL_SENSOR]` on the driver DIAG pin,
`[lis2dw]` accelerometer, and `[resonance_tester]`. It includes
`wm_zru_ext.cfg`. Comments are in Chinese; this is vendor-derived config.

`Experimental/WonderSync/wondermaker_mmu.py` is the only file matching the MMU /
AMS keywords — a Moonraker shim presenting the printer as an MMU so OrcaSlicer
can sync filaments with the touchscreen.

### `~/source/Wondermaker_plus`
Remote `ssh://git@git.esquared.lan:2222/anselor/Wondermaker_plus.git` (remote
named `gitea`), branch `main`. Last commit 2026-09-06 — actively developed.

Enhancements for the Wondermaker U1 / ZR Ultra (`TM-T1`) tool changer, a CoreXY
printer running Klipper, Moonraker and Fluidd on a Rockchip RK3308. Three
independent parts: a Fluidd touchscreen integration (mirrors the physical LCD
into Fluidd as a clickable panel), Klipper config and macro improvements, and
command-line resonance testing / input shaper tooling.

Directory layout: `config/` (`stock/`, `stock_1.0.71/`, `live/`), `analysis/`,
`client-preload/`, `device/`, `docs/`, `klipper_extras/`, `machine/`, `orig/`,
`resonance/`, `scripts/`, `tools/`, `utils/`.

The config is tracked as a stock baseline versus a live copy, with every change
marked in-line, deployed via `tools/deploy.py install config`. Each config tree
holds `printer.cfg`, `extruder0.cfg` .. `extruder3.cfg`, `wm_zru_thr0.cfg` ..
`wm_zru_thr3.cfg`, `wm_zru_hub.cfg`, `wm_zru_mcu.cfg`, `wm_zru_ext.cfg`,
`wm_zru_load_cell.cfg`, `change_macros.cfg`, `change_extruder.cfg`,
`offset_calibrate.cfg`, `hub.cfg`, `macros.cfg`, `fz-wipe-nozzle.cfg`,
`zru-s.cfg`, `fluidd.cfg`, `load_cell.cfg`, `timelapse.cfg`, `test_macro.cfg`.

Same `T0..T3` to `_CHANGE_TOOL` pattern as the mods repo:

- `~/source/Wondermaker_plus/config/stock_1.0.71/change_macros.cfg:221,227,232,237`
- `~/source/Wondermaker_plus/config/stock/change_macros.cfg:223,229,234,239`
- `~/source/Wondermaker_plus/config/live/change_macros.cfg:223,242,260,278`

Note the live copy has grown each `T<n>` macro from about 6 lines to about 18 —
that delta is where this repo's tool-change changes live.

Improvements relevant to an ACE project, per the README:

- Clean filament unload with tip-shaping sequences **ported from the Snapmaker U1** (PLA, ABS, TPU) and **Prusa MMU3 profiles** (PETG), selected by material with per-material unload temperatures, then cool and wipe
- Material identity from the optional `wm_material` Klipper extra in `~/source/Wondermaker_plus/klipper_extras/` (`wm_material.py`, `wm_material.cfg`, `test_wm_material.py`), which reads the touchscreen's slot settings; falls back to hotend temperature
- Correct filament on resume — pause and resume keeps the right tool-to-slot mapping instead of loading the wrong color
- Faster, cleaner toolchanges — travel speed preserved across a change, quicker tunable nozzle wipe, freshly picked-up tool wiped before printing
- Single-purge load — loading from the screen no longer purges, docks, undocks and purges again
- `PROBE_WITH_INITIAL_TOOL ENABLE=1` — `START_PRINT` can Z-home and mesh with the print's first tool instead of always fetching T0, with tool offsets applied relative to it
- Left-edge purge, safer pause parking with a `REHOME` command, tuned acceleration and input shaper, adopted upstream chamber-temp and toolhead-swap fixes
- A Wi-Fi reconnect fix via `client-preload/wifi-fix` (LD_PRELOAD patch)

Docs: `~/source/Wondermaker_plus/docs/touchscreen.md`,
`docs/orca-print-dialog-integration.md`, `docs/design-ideas.md`,
`docs/reference/`. Calibration snapshots in `machine/`.

Only the README matches the tool-changer keyword search; there is no ACE, AFC,
or Happy Hare code in this repo.

---

## Slicer forks

All three are OrcaSlicer derivatives. Their `toolchanger` grep hits are the
generic upstream wipe tower and `Print.cpp` code (`WipeTower.cpp`,
`WipeTower2.cpp`, `GCode.cpp`, `PrintExtents.cpp`), not vendor tool-changer
logic.

### `~/source/Snapmaker_OrcaSlicer`
Remote `git@github.com:Snapmaker/OrcaSlicer.git`, branch `main`. Last commit
2026-07-27.

The one with real Snapmaker U1 data. Profiles at
`~/source/Snapmaker_OrcaSlicer/resources/profiles/Snapmaker/machine/`:
`fdm_U1.json`, `Snapmaker U1.json`, and `Snapmaker U1 (0.2 / 0.4 / 0.6 / 0.8
nozzle).json`.

From `fdm_U1.json`:

- `gcode_flavor` = `klipper`
- 5 extruders — `nozzle_diameter` is `['0.4','0.4','0.4','0.4','0.4']`, `extruder_colour` and `extruder_offset` both 5 entries, all offsets `0x0`
- `single_extruder_multi_material` = 0 — a true multi-toolhead machine, not an SEMM / MMU
- `change_filament_gcode` is **empty** — tool changes emit a bare `T<n>`, handled entirely by the printer's Klipper macros
- `retract_length_toolchange` = 2 mm per extruder, `retract_restart_extra_toolchange` = 0
- `machine_start_gcode` calls `PRINT_START TOOL_TEMP={first_layer_temperature[initial_tool]}` with conditional `T0_TEMP` .. `T5_TEMP` per used extruder, plus `BED_TEMP` and `TOOL=[initial_tool]`, then `M83`

That `PRINT_START` signature is the contract any ACE gateway has to keep working.
`SM_PRINT_PREEXTRUDE_FILAMENT` does not appear in the
slicer profile — it is a printer-side macro.

AMS-facing UI: `src/slic3r/GUI/SyncAmsInfoDialog.cpp`,
`src/slic3r/GUI/FilamentMapDialog.cpp`, `src/slic3r/GUI/PartPlate.cpp`. Repo has
`AGENTS.md` and `CLAUDE.md`.

### `~/source/Wonderprint-Orca`
Remote `git@github.com:Wondermaker/Wonderprint-Orca.git`, branch `main`. Last
commit 2026-05-12, and it is an upstream OrcaSlicer merge commit
("FilamentGroupPopup dialog didn't dismiss on macOS (#13574)").

Appears to be a near-stock upstream OrcaSlicer snapshot — its README is the
unmodified OrcaSlicer README with the upstream Trendshift badge. No Wondermaker
vendor profile directory appears under `resources/profiles/`. Has `AGENTS.md` and
`CLAUDE.md`. Same generic wipe-tower `toolchanger` hits plus
`src/slic3r/GUI/SyncAmsInfoDialog.cpp` and `FilamentMapDialog.cpp` inherited from
upstream. Low value for this project unless a Wondermaker-specific branch exists
that was not checked out.

### `~/source/Orca-Flashforge`
Remote `git@github.com:FlashForge/Orca-Flashforge.git`, branch `main`. Last
commit 2026-01-19 — the oldest of the three, an older OrcaSlicer base (still has
`Build.PL`, `lib/`, `t/`).

Only tool-changer relevance is generic `@MyToolChanger` process profiles under
`~/source/Orca-Flashforge/resources/profiles/Custom/process/` (e.g. `0.16mm
Optimal @MyToolChanger.json`, `0.08mm Extra Fine @MyToolChanger.json`). Not
relevant to ACE or to either printer.

---

## Not relevant to ACE / tool changers

### `~/source/nozzlebuddy`
Remote `ssh://git@git.esquared.lan:2222/anselor/nozzlebuddy.git`, branch `main`.
Last commit 2026-09-07 (#89) — actively developed.

A large multi-package web product for slicer profile and filament conversion.
Packages: `nb-api`, `nb-worker`, `nb-engine`, `nb-cli`, `nb-platform`,
`nb-admin`, `nb-upstream-sync`. Plus a Nuxt `web/`, a browser `extension/`, and a
Docker Compose deploy (`deploy/compose.yaml` — web, api, worker, postgres, redis,
minio, cloudflared).

Its ACE / AFC grep matches are false positives, mostly the letter sequence inside
"trace" / "space" and per-slicer research notes. Useful only as a source of
slicer profile knowledge, not tool-changer logic. There is no top-level README;
useful entry points:

- `~/source/nozzlebuddy/docs/superpowers/research/per-slicer/snapmaker-orca.md`
- `~/source/nozzlebuddy/docs/superpowers/research/per-slicer/orca-flashforge.md`
- `~/source/nozzlebuddy/docs/superpowers/research/per-slicer/prusaslicer.md`
- `~/source/nozzlebuddy/docs/superpowers/notes/2026-05-22-multi-extruder-fixture-findings.md`
- `~/source/nozzlebuddy/docs/conversion-verification-matrix.md`
- `~/source/nozzlebuddy/deploy/README.md`

---

## Also present, not on the request list

Both may be worth a look for this project:

- `~/source/AFC-Klipper-Add-On` — the Armored Turtle Automated Filament Changer Klipper add-on, not surveyed here
- `~/source/OrcaSlicer` — upstream OrcaSlicer, useful as the diff base for the three vendor forks above

---

## Cross-repo summary

| Repo | Remote | Branch | ACE | AFC / Happy Hare | Tool changer | `T<n>` macros |
|---|---|---|---|---|---|---|
| multiACE | decay71/multiACE | upstream-fixes | yes, the ACE driver | no | Snapmaker U1 heads | no |
| klipper_ams | none (local) | main | no (Bambu bus) | no | no | no |
| WonderMaker-ZR-Ultra-S-Mods | clutchkick512/… | main | no | no | yes, stock dock/lock | `T0..T3` |
| Wondermaker_plus | gitea anselor/… | main | no | no | yes, stock dock/lock | `T0..T3` |
| Snapmaker_OrcaSlicer | Snapmaker/OrcaSlicer | main | AMS UI only | no | generic + U1 profiles | emits bare `T<n>` |
| Wonderprint-Orca | Wondermaker/… | main | AMS UI only (upstream) | no | generic upstream | no |
| Orca-Flashforge | FlashForge/… | main | no | no | generic `@MyToolChanger` | no |
| nozzlebuddy | gitea anselor/… | main | no | no | no | no |

Both target printers implement tool changes the same way: a bare `T<n>` from the
slicer hits a Klipper `[gcode_macro T<n>]` that indirects through a saved
variable and calls a vendor `_CHANGE_TOOL` routine with dock sensors, lock and
unlock steps, hall / stall checks, and per-tool offsets. Neither uses
`[toolchanger]` from viesturz/klipper-toolchanger, neither uses Happy Hare, and
neither uses AFC. The only existing ACE integration is multiACE, on the U1.
