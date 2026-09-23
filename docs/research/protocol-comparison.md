# AFC vs Happy Hare as the openACE compatibility target

Date: 2026-09-07. Author: Claude. Status: **independent view, provisional pending consensus with Codex and user decisions.** Sources: `afc.md`, `happy-hare.md`, `multiace.md`, `orcaslicer.md`, `local-repos-survey.md` in this directory. All file:line evidence lives in those documents; this one only compares.

## 1. "Compatible" is three separate contracts

The requirement "compatible with existing moonraker protocols for filament management as defined by AFC or Happy Hare" decomposes into three contracts with very different cost and value. They can be decided independently.

| Contract | Consumer | AFC form | Happy Hare form | Cost to emulate |
|---|---|---|---|---|
| **C1. Slicer filament sync** | OrcaSlicer (`MoonrakerPrinterAgent.cpp`) | Moonraker DB namespace `lane_data`, one doc per lane: `lane` (string index), `material`, `color`, `bed_temp`, `nozzle_temp` (+ `vendor_name`, `name`, `spool_id`, `filament_id`, ignored today) | Same `lane_data` namespace (HH adopted the AFC schema in 2026); fallback is `printer.mmu` `num_gates`/`gate_status`/`gate_material`/`gate_color`/`gate_temperature` | Trivial. Any Klippy extra can write the namespace over Moonraker HTTP. Object-name agnostic. |
| **C2. Front-end panels** | Mainsail / Fluidd / KlipperScreen | `printer.AFC` + `printer.AFC_lane <name>` status objects and generated macro shims (`SET_MAP`, `CHANGE_TOOL LANE=`, `TOOL_LOAD/UNLOAD`, `SET_COLOR`, ...) | `printer.mmu` + `printer.mmu_machine` with the field set in `happy-hare.md` §2 including deprecated aliases; `MMU_*` commands | Medium. Data-shape work. Panels are keyed to the object name, so one object satisfies only one ecosystem. AFC panel field usage could not be verified from source (afcproject.dev blocked). |
| **C3. Runtime / command dialect and start-gcode** | Printer profiles, macros, users | `T<n>` (assigned at PREP), `CHANGE_TOOL`, `TOOL_LOAD`, `SET_MAP`, `RESET_AFC_MAPPING`, hijacked `PAUSE/RESUME/M104/M109` | `MMU_START_SETUP ... !tokens!`, `MMU_CHANGE_TOOL TOOL=`, `MMU_TTG_MAP`, `MMU_SLICER_TOOL_MAP`, `MMU_END`; Moonraker preprocessor fills `!tokens!` and rewrites `T<n>` | High for HH (needs a Moonraker `METADATA_SCRIPT` preprocessor, of which only one can exist); medium for AFC. |

Key consequence: **C1 does not force a choice.** Writing `lane_data` satisfies OrcaSlicer sync for both dialects, and neither dialect's C1 *as consumed by Orca* carries slot-to-head topology (AFC does publish `extruder_index` in `lane_data`, but Orca ignores it), loaded-in-nozzle identity, or a tool-to-gate map. Orca treats lane *n* as tool *n* and ignores `ttg_map` and `extruder_index`.

## 2. Model fit for "tool = physical head + ACE slot"

| Aspect | AFC | Happy Hare |
|---|---|---|
| Notion of a toolhead | First-class: `[AFC_extruder]` per Klipper extruder, `[AFC_Toolchanger]` unit, `AFC_SELECT_TOOL`, `custom_tool_swap` / `SELECT_TOOL T=` (klipper-toolchanger), per-tool macro vars | None. One unit → one nozzle. Issues #573/#853 asking for tool-vs-filament separation are unanswered. |
| Lane/gate → head binding | Static config (`extruder:` on the lane). `SET_MAP` only renames `T` labels; cannot move a lane to another head without a config edit + restart. | Not representable. Would need additive extension fields. |
| Heater targeting for `M104/M109 T<n>` | Wrapped: routes to the extruder owning the mapped lane | Per-unit `extruder_name` exists, but no per-gate head routing or docking integration |
| Print-time remap of sliced T | `SET_MAP LANE= MAP=T<n>` (rename), `RESET_AFC_MAPPING` | Rich: `MMU_TTG_MAP`, `MMU_SLICER_TOOL_MAP ... AUTOMAP=`, endless spool. No head dimension. |
| Firmware-driven unit without steppers | Supported via `stepperless_drive`, `unit_load_lane`/`unit_unload_lane`, virtual hub; OpenAMS is the in-tree precedent | Not possible without a fork; every unit needs a real `MmuStepper` |
| Snapmaker U1 in-tree | Yes: `templates/AFC_Hardware_U1.cfg`, `u1_macros/*`, stock `T<n> A=` pass-through, `print_task_config` sync | No |
| ACE support anywhere | No | No (issue #786 unanswered) |

AFC's shape is closer to the openACE model on the head/extruder rows. Happy Hare is closer on one row that matters a lot: its many-to-one tool→gate map is the shape of the requested job mapping, whereas AFC's `SET_MAP` only swaps two lane labels (`AFC_spool.py:148`) and cannot express several sliced tools targeting one lane. HH also has the more mature front-end panels.

## 3. Reusing the runtime vs emulating the dialect

Three options, ranked by coupling.

**Option A: openACE as an AFC unit plugin (`AFC_ACE.py`).**
Pros: inherits T assignment, toolchanger swaps, `M104/M109` routing, park/poop/wipe macro chain, `lane_data`, Spoolman, panels, and the U1 template as a starting point. OpenAMS proves the hook set suffices for a serial/MCU unit.
Cons: users must install AFC; lane→head binding is static config, so topology edits would mean openACE generating config sections and requesting an idle restart (a UI could do that, but live rebinding needs an AFC extension); `SET_MAP` cannot express many-to-one job aliases, so a separate job-routing layer is needed anyway; AFC hijacks `PAUSE/RESUME/M104/M109` and renames stock `T` macros, which must be reconciled with multiACE-derived behavior and the ZR-Ultra's `_CHANGE_TOOL` flow; the unit hook surface has no stability guarantee and was reworked in July 2026; ACE feed-assist during the toolhead phase has to fit AFC's stepper-shaped load sequence.

**Option B: independent Klipper extra with an AFC-shaped façade.**
Own the ACE transport (lifted from multiACE's `ace_protocol*.py` + transport/recovery code), the topology model (head, unit, slot), the routing model (sliced tool → destination), and the tool-change flow, then publish: `lane_data` (C1), `printer.AFC` + `printer.AFC_lane <name>` with the documented field subset (C2), and the small AFC command set the panels and profiles use (C3), plus openACE-native topology/mapping commands and status fields additively.
Pros: no dependency on AFC's internals or release cadence; editable mappings are native; arbitrary partitions are native; can also publish a `printer.mmu` façade later if HH panels matter (different object name, so both can coexist for status; commands would differ).
Cons: must not be co-installed with real AFC (object name clash); AFC panel contract is reverse-engineered, not inherited; no free toolchanger choreography.

**Option C: Happy Hare dialect façade.**
Same as B but publishing `printer.mmu`/`mmu_machine` and `MMU_*` commands. Pros: best front-end panels; richest print-time remap vocabulary to borrow from. Cons: no head concept, so every head-related feature is a non-standard extension; HH's shipped start-gcode templates rely on a Moonraker preprocessor to fill `!tokens!` and inject `NEXT_POS`, though populated `MMU_START_SETUP` commands and plain `T<n>` macros work without it; HH's own workflow rewrites uploaded gcode, which is what the user wants to avoid.

## 4. My independent recommendation

1. **C1 first, unconditionally:** write `lane_data` in the AFC schema. This is what both dialects converge on and what OrcaSlicer checks first.
2. **AFC as the primary dialect** for C2/C3 because its per-extruder, per-toolchanger model distorts "tool = head + slot" least, and the U1 template shows AFC already thought about `T<n>` ownership on one of the two target printers.
3. **Option B for the runtime**, packaged so the ACE transport module is standalone and could later be wrapped as an AFC unit (Option A) if the community wants that. Do not build on AFC's internal hooks now.
4. **Borrow HH's print-time mapping vocabulary** (a tool-to-destination map, a slicer tool map delivered at print start, automap by material/color) as the semantics for openACE's own routing layer, extended with the head dimension. Do not publish a `printer.mmu` object in the first release.
5. **Use Orca's existing printer-owned mapping seam** (`filament_mapping_protocol` + `start_script` via `Moonraker::upload`) to deliver the job map, rather than a Moonraker preprocessor.

**Consensus with Codex (2026-09-07):** agree on 1, 2, 4, 5; on 3 Codex gives *qualified* agreement with B (A is viable if config-managed wiring with restarts is acceptable and AFC integration is a priority) and asks that the AFC status façade be conditional on identifying which panels must work, with native openACE status plus `lane_data` first. Codex also verified a concrete ZR-Ultra conflict: its stock `M104/M109` macros resolve `T` through `box_modify_t<n>` (`Wondermaker_plus/config/live/macros.cfg:530`) while AFC resolves `T` through `tool_cmds`, so any wrapper must own a single logical-routing map.

## 5. Open questions this comparison surfaces (feeds the ambiguity list)

- Do the Mainsail/Fluidd/KlipperScreen AFC (or HH) panels matter for release one? They drive most of C2's cost.
- Is co-installation with real AFC (e.g. a BoxTurtle on head 0 and an ACE on head 1) in scope? It rules out an `AFC`-named façade.
- Must openACE work with stock upstream OrcaSlicer, or only with the user's `feature/toolchanger-mapping` branch that will grow ACE awareness? This decides whether print-time mapping can rely on the new `start_script` seam.
