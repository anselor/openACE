# OrcaSlicer research for openACE

Research date: 2026-09-07. Author: Codex. Primary source: user's local `~/source/OrcaSlicer`, branch `feature/toolchanger-mapping`, commit `7b1a3d26f29ba65eb2bedc8ab86344f1cefbf743`. Fourteen local feature/fix commits follow `af9fd10d7a`; local status reports ahead 14/behind 313 relative to the cached tracking branch. No fetch was performed, so this is not a current upstream comparison. Untracked user artifacts were not modified. Cross-review pending.

## Main finding

Filament inventory sync and print-time filament mapping are different contracts. The inspected branch reads generic Moonraker `lane_data`, then Happy Hare status as fallback. Its new printer-owned print-time mapping protocol currently implements Snapmaker only. Neither inventory reader supplies arbitrary ACE-slot-to-head topology, and generic Moonraker does not already send an AFC/HH job map.

The branch is a strong foundation for openACE: it already separates project filaments from physical tools, stores physical filament inventory, supports mapping dialogs and same-tool filament changes, and adds a printer-owned protocol extension point. ACE support should build on these distinctions, with an explicit decision about which mapping knowledge stays in the slicer.

## Exact inventory discovery/read contract

Source: `src/slic3r/Utils/MoonrakerPrinterAgent.cpp:656` (`fetch_filament_info`), `:817` (`fetch_moonraker_filament_data`), and `:920` (`fetch_hh_filament_info`). Paths below refer to the local checkout.

Order of attempts:

1. `GET /server/database/item?namespace=lane_data`.
2. If it does not yield valid lanes, `GET /printer/objects/query?mmu`.
3. Return no detected filament system if neither succeeds.

Requests carry `X-Api-Key` when configured, with connect/total timeouts of 5/10 seconds. This is pull-mode sync, as declared in `MoonrakerPrinterAgent.hpp`. There is no required AFC object-name detection step in this path. The comment mentioning Happy Hare first is beneath the generic database attempt; the actual execution order is database first.

Expected database envelope:

```json
{
  "result": {
    "namespace": "lane_data",
    "value": {
      "some_lane_key": {
        "lane": "0",
        "color": "FF0000",
        "material": "PLA",
        "bed_temp": 60,
        "nozzle_temp": 210
      }
    }
  }
}
```

| Field | Reader behavior |
|---|---|
| `result.value` | Must be an object; individual non-object entries are skipped. Entry keys are not used as lane indexes. |
| `lane` | Must be a string parsable by `std::stoi` to a nonnegative integer. A JSON integer is not accepted by the string accessor. Used as the zero-based slot/tool index. |
| `material` | String; nonempty means `has_filament`. No independent presence/error field is consulted. |
| `color` | String; normalized later for the internal tray payload. |
| `bed_temp`, `nozzle_temp` | Numeric; absent/wrong type becomes 0. |

The database reader does **not** consume lane-to-head wiring, unit IDs, loaded-in-nozzle identity, spool IDs, availability flags, or tool-to-gate maps. It resolves an Orca filament preset ID from material type, rather than assuming an RFID identity is a matching Orca profile.

Happy Hare fallback expects `result.status.mmu` with numeric positive `num_gates` and arrays `gate_status`, `gate_material`, `gate_color`, and `gate_temperature`. Missing arrays default to empty arrays; explicitly non-array values cause failure. Gates with status <= 0 or empty material are skipped. Status 1/2 means available in the code comment; the actual acceptance condition is > 0. `gate_idx` becomes the slot index. Bed temperature is set to 0. **`ttg_map` is not read.** Thus gate identity is not translated through HH's logical-tool mapping by this reader.

Empty/unknown HH gates at the end can disappear from the derived count because it uses the highest accepted gate index, not the original `num_gates`. The database path includes valid indexed entries even with empty material, allowing explicit empty rows. This difference matters for stable inventory shape and stale-state handling.

## The user's branch changes the inventory presentation

`build_ams_payload()` at `MoonrakerPrinterAgent.cpp:474` adapts results into Orca's internal BBL-style tray representation. On this branch the generic Moonraker and HH paths request `AmsUnitShape::Toolchanger`: one unit per reported index, one tray per unit, unit n/tray 0 = global index n. The alternative `Box4` presentation still exists for callers that request it.

This is not evidence that a lane/gate physically represents a separate nozzle. Publishing 16 ACE slots through this path currently presents them as 16 one-slot toolchanger units. openACE support must distinguish physical heads from filament destinations when connecting this inventory to the new model.

`src/libslic3r/FilamentInventory.hpp` defines:

- `PhysicalFilament`: stable per-machine positive ID, color, type, preset, and `Kind { Manual, Mmu }`; `Mmu` is marked reserved for future AMS-style slots.
- `FilamentInventory.tools`: lists grouped by physical tool. Element 0 is the currently loaded filament; later elements are alternative swappable filaments.
- Persistent inventories keyed by printer preset, plus project assignments that refer to stable physical filament IDs.

`apply_synced_loaded_slot()` updates only the tool's loaded row and leaves its additional swappable rows intact. It is not yet an importer of all ACE slot identities and their topology. Relevant UI sources are `FilamentInventoryEditor.cpp`, `FilamentInventoryStore.cpp`, `FilamentMapDialog.cpp`, and `FilamentMapRowsPanel.cpp`.

Snapmaker has a separate agent, `SnapmakerPrinterAgent`, overriding filament fetch and push. Its push uses `SET_PRINT_FILAMENT_CONFIG`. Adding openACE to a U1 therefore also requires deciding how the selected agent discovers openACE and whether native U1 inventory remains authoritative for any heads.

## Branch feature progression

Read-only `git log` and diff against `af9fd10d7a` establish the following sequence:

| Commit | Relevant result |
|---|---|
| `78f45ab725` | Physical filament inventory model. |
| `b1836ae7f7` | Opt-in engine separation of filament IDs from physical tools. |
| `ccbb539a42` | Durable per-device slot assignments in project data. |
| `8e5b66a7f9`, `8f3c6b8a0b` | Inventory editing/sync and mapping dialog/slice-time use. |
| `37a52f3c44`, `b5da94fa68` | Settings/profile enablement and U1 native mapping selection. |
| `18131826ad` | Per-printer filament-mapping protocol and printer-owned slicing behavior. |
| `31fd98e2b6` | Map delivery at print start. |
| `7b1a3d26f2` | Explicit bed-level flag on Snapmaker mapped print starts. |

Other local commits fix repeated apply behavior, wipe-tower determinism/heater indexing, and WonderMaker profiles. This research does not review the entire approximately 11,700-line addition as a production correctness audit.

## Slice-time versus printer-owned G-code

`FilamentMappingProtocol` in `PrintConfig.hpp:102` has `fmpNone` and `fmpSnapmaker`. Helpers in `PrintConfig.cpp:124` onward separate protocol selection, slicer mapping enablement, and physical filament UI enablement.

For ordinary slicer-owned mapping:

- `filament_map` is a **1-based physical-tool selection per project filament**. This differs from zero-based emitted `T<n>` and zero-based protocol pairs.
- `GCodeWriter::toolchange()` (`GCodeWriter.cpp:693`) emits physical tool numbers when mapping is active, including `physical_extruder_map` where applicable.
- If a new filament uses the already selected physical tool, the writer suppresses the redundant `T` line. `GCode.cpp:9591` and the parallel tower emission path use `filament_swap_gcode` instead of the normal tool-selection template.
- `; FILAMENT_CHANGE`-style reserved tags carry filament identity for the preview/processor. They are comments, not a runtime ACE command contract.
- Distinct logical filaments merged onto the same physical filament can suppress an unnecessary transition.
- Change templates get both physical-tool placeholders (`previous_extruder`, `next_extruder`) and filament placeholders (`previous_filament_id`, `next_filament_id`, type/color/number information).

The WonderMaker common profile enables slicer mapping and supplies a manual swap template ending in `PAUSE`. It does not yet perform ACE swaps.

For Snapmaker's printer-owned mapping:

- `protocol_keeps_slicer_mapping(fmpSnapmaker)` returns false. Config normalization near `PrintConfig.cpp:9768` disables slicer mapping and restores logical-space mapping data for slicing.
- The physical inventory/mapping UI remains enabled so it can collect a map for print start.
- The U1 profile selects `filament_mapping_protocol = snapmaker`.
- This is the existing native U1 contract; do not assume its “printer resolves everything” slicing behavior is sufficient for a shared nozzle that must purge between different ACE filaments.

For openACE, a runtime `T<n>` alias system requires the emitted identifier to retain enough information to resolve the selected filament destination. Mapping several ACE filaments to one physical head through the current slicer-owned path may suppress the very `T` commands openACE would need. An ACE-aware protocol/profile must preserve logical selection or emit explicit filament-selection commands in same-head transitions.

## Exact print-time delivery already present

`SnapmakerProtocol::render_map_table()` and `build_start_script()` are in `src/slic3r/Utils/SnapmakerPrinterAgent.cpp:89` onward. Given a full project map `[3, 2, 2]` (one-based destinations), they render:

```gcode
SDCARD_PRINT_FILE_WITH_PARAMETERS FILENAME="example.gcode" MAP_TABLE="[[0, 2], [1, 1], [2, 1]]" BED_LEVEL="1"
```

Nonpositive/unassigned entries are omitted. The serializer supports multiple source filaments mapping to the same destination. This proves the branch's wire-format capability; it does not independently verify native printer firmware semantics or ACE support.

Two delivery paths share this renderer:

1. Agent path: `supports_print_time_mapping()` and `send_filament_mapping()` in `SnapmakerPrinterAgent` stage the selected map for the next print-start G-code builder; the builder consumes and clears it.
2. PrintHost path: `build_device_map_start_script()` in `PrintHost.cpp:43` handles the Snapmaker enum. `Moonraker::upload()` accepts generic `extended_info["start_script"]`, substitutes the confirmed uploaded filename, and executes it via `/printer/gcode/script` instead of plain `/printer/print/start`.

Generic Moonraker's transport therefore has a useful extension seam, but no openACE/AFC/HH job-map renderer exists in that switch at this snapshot. Inventory compatibility alone does not activate this feature.

## Consequences for the requested no-rewrite workflow

Recommended contract decomposition, pending partner/user decisions:

| Concern | Reuse or extension |
|---|---|
| Basic material/color sync | Existing `lane_data` read shape can provide immediate compatibility; exact semantics need agreement with AFC/HH research. |
| Physical topology and slot identity | Explicit capability/topology data is needed for many slots per head, multiple units, and arbitrary partitions. Existing flat sync does not carry it. |
| Job selection | Extend the branch's printer-owned protocol/start path to deliver a map bound to the selected file/job. Define replacement/reset and retry semantics. |
| Runtime selection | Keep sliced logical filament/tool IDs separate from stable configured destinations and physical heads. Define ownership of existing printer `T<n>` handlers. |
| Thermal and purge behavior | Specify logical versus physical heater addressing and who handles shared-nozzle purge, tip shaping, priming, and retraction. |

“No G-code rewrite” is compatible with a printer runtime interpreting logical `T` commands. It does not make arbitrary already-sliced physical-tool G-code portable: nozzle diameter, offsets, printable regions, temperature addressing, pressure advance, fans, purge, and docking assumptions may already be embedded. The requirement explicitly allows ACE-aware slicing, which is the appropriate place to establish these invariants.

## Questions to converge

1. Is “physically mapped T<n>” a stable filament destination ID distinct from the actual physical head's T command? Recommended: yes, with unambiguous API names even if both have T labels in the UI.
2. Which component owns `T0..T<head_count-1>` on U1 and ZR-Ultra, and what nonrecursive physical-selection hook can openACE call? “Register only missing macros” does not by itself intercept existing physical `T` commands for sliced aliases.
3. Where is the job map selected/delivered for Orca direct send, upload-only, a later Mainsail/Fluidd start, touchscreen start, and SD-card reprint? Should it persist with a file, last only for a job, or require explicit selection every time?
4. When several sliced filaments map to the same destination, are differing material/temperature/nozzle requirements rejected, confirmed, or deliberately accepted as substitutions? Mapping cannot retroactively change sliced extrusion assumptions.
5. Must post-slice mapping freely move a filament to any head, or stay within heads with compatible geometry/capabilities? Who owns the resulting heater and purge coordination?
6. Is first-release compatibility the user's Orca branch, a particular upstream release, or both? Additional openACE detection is anticipated by the user, so it need not be disguised as complete AFC/HH implementation.

Verification: traced readers, serializers, feature predicates, G-code writer/template branches, and profile values against the recorded local commit. No printer commands, builds, or hardware tests were run; none were required to document these source contracts. Existing relevant tests include `tests/libslic3r/test_filament_inventory.cpp`, `tests/fff_print/test_multifilament.cpp`, and `tests/slic3rutils/test_snapmaker_protocol.cpp`; they were located, not rerun as validation of this research.
