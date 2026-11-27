# openACE — open questions for the user

Date: 2026-09-07. Status: **consensus list, merged from Claude's draft and Codex's cross-review.** Each question states why it matters and, where we have a view, the current joint lean. Source evidence: the other documents in this directory.

## A. Scope and provenance

1. **multiACE reuse boundary and license.** multiACE's protocol/transport layer (`ace_protocol*.py`, per-device serial, reconnect, V1/V2 adaptation, feed assist, drying, RFID) is reusable; its printer integration (patched Snapmaker feed/sensor/extruder files, `/home/lava` installer, four heads hardcoded at `ace.py:227-256, 7600`, one-ACE-per-head rule, web preflight) requires printer-specific adaptation and cannot be adopted unchanged as the general runtime. May we **vendor/port** those files rather than depend on multiACE being installed? Reused code's license (GPL-3.0 per multiACE's README, itself derived from SnapACE and Klipper) and attribution must be preserved; what license do you want for openACE?
2. **Hardware in hand.** Which ACE generations (ACE Pro, ACE Pro 2), how many units, which firmware (multiACE requires ACE 2 fw 1.1.31), and how they connect to each printer (USB direct, USB-serial adapter, hub)? Both printers have four heads; should the design allow other head counts?
3. **Physical routing for partitions.** For a 2/2 or 3/1 split of one ACE across heads, what is the actual slot → PTFE → combiner/head path and what mechanical constraints are shared? Whether a swap on head A can run while head B prints from the same unit depends on this, and multiACE never supported it.

## B. Compatibility target (see `protocol-comparison.md`)

4. **AFC vs Happy Hare.** Joint lean: AFC as the primary dialect because it models extruders and toolchanger operations explicitly, defined the `lane_data` schema Orca reads first, and ships a U1 template. Borrow Happy Hare's many-to-one tool→gate mapping semantics, extended with a head dimension, since AFC's `SET_MAP` only swaps two lane labels. Defer any `printer.mmu` façade. Confirm.
5. **Runtime: AFC plugin (A) vs independent extra (B).** Joint lean: B, with the ACE driver packaged standalone. Codex's qualification: A stays viable if topology edits may be done by generating config and requesting an idle-printer restart, and if native AFC integration is a priority for you. Question for you: **may topology (wiring) edits require an idle restart**, as distinct from live job-map changes? And do you want A as a later deliverable?
6. **Front-end panels.** Do the Mainsail/Fluidd/KlipperScreen AFC panels need to work in release one? Joint lean: ship native openACE status plus `lane_data` first; add an AFC-shaped status façade only after identifying which panel fields and commands must work, since their field usage could not be verified from source.
7. **Co-installation with real AFC** (e.g. BoxTurtle on one head, ACE on another). In scope? Collisions go beyond the `AFC` object name: `T<n>` and heater command ownership, and `lane_data` ownership (AFC deletes existing namespace entries at initialization).

## C. Tool numbering and `T<n>` ownership

8. **Three identity spaces.** Sliced/logical tool `T<n>` as emitted by Orca; configured filament destination = (physical head, ACE unit, slot); physical head `T<h>` as the printer's stock macro understands it. Confirm this decomposition and that "physically mapped T<n>" in your requirements is the destination, not the head.
9. **Who owns `T0..T3`?** Both printers ship `[gcode_macro T0..T3]` → vendor `_CHANGE_TOOL` (ZR-Ultra via `box_modify_t<n>`; U1 via `T<n> A=`). openACE must be the single owner of logical routing, with an explicit physical-selection bypass. Options: (a) rename stock `T<h>` and own all `T<n>`; (b) wrap stock handlers while preserving the originals (as AFC does). Either way, sliced `T1` must be able to mean "head 0, slot 2". Lean: wrap-and-preserve with a documented physical-select hook per printer. Codex verified the ZR-Ultra's stock `M104/M109` resolve `T` through `box_modify_t<n>` (`Wondermaker_plus/config/live/macros.cfg:530`), so heater routing must go through the same map.
10. **Alias count.** Decouple the maximum number of logical aliases from the destination count: you explicitly need files sliced for more tools than destinations. Is the max a configured number (e.g. 16)? Default layout for alias → destination: unit-major (gate = unit×4 + slot, head = gate mod 4, multiACE's convention) or head-major (T0..T3 = head 0 slots 0..3)?
11. **Non-ACE heads.** Can a head have no ACE (manual spool or stock feeder) and still be a destination? multiACE supports manual/feeder heads; Orca's inventory has a `Manual` kind.

## D. Print-time mapping and Orca

12. **Orca target.** Stock upstream OrcaSlicer (only `lane_data` sync, one tray per lane, no topology, no print-time map) or your `feature/toolchanger-mapping` branch extended with an openACE protocol? The branch's printer-owned mapping seam (`filament_mapping_protocol`, `start_script` run via `/printer/gcode/script` on upload) is the natural delivery path for a job map.
13. **Same-head filament changes.** On your branch, when two logical filaments share a physical tool the writer suppresses the redundant `T` and emits the `filament_swap_gcode` template, which today is `M117 ... / PAUSE` (WonderMaker) or `M601` (U1). Placeholders available include `next_filament_id`, `next_extruder`, type and colour. An openACE profile could emit e.g. `OPENACE_SELECT TOOL={next_filament_id}` (proposed, not implemented) and the printer resolves it through the job map; the same command must cover initial selection and cross-head changes. Preferred: printer-owned mapping (Orca emits logical `T<n>`, delivers a map at start) or slicer-owned with that template?
14. **Job map lifetime, delivery, and precedence.** Paths: Orca direct send (`start_script`), upload then start from Mainsail/Fluidd, touchscreen start, reprint from the file list. Should the map persist with the file, be per-job runtime state, or require explicit selection each time? If both an embedded default and a `start_script` selection exist, which wins? Validation and activation should bind to the intended job. Lean: embedded default in the file, `start_script`/runtime selection overrides for that job only.
15. **Mapping validation.** When several sliced tools map to one destination, or a tool maps to a head whose nozzle, material, or temperature differs from what was sliced: reject incompatible nozzle/geometry outright; for material/temperature, reject, warn-and-confirm, or accept as an explicit user-approved substitution?
16. **Purge, priming, and thermal ownership.** Who purges on same-head swaps with no wipe tower (stock unload/load macros, an openACE purge macro, or the slicer template)? Also: cross-head changes, initial loading, preheat/cool commands when several aliases share one heater, and how slicer wipe-tower purge and runtime purge are accounted. Tip shaping per material exists in Wondermaker_plus and multiACE; which is the reference?

## E. Editing mappings without config files

17. **Protocol shape.** (a) Klipper gcode commands persisted via `save_variables`, usable from any console/UI; (b) plus a Moonraker HTTP/JSON surface for a future UI; (c) plus Orca-side editing through the inventory dialog. Lean: (a) in release one with a stable status object so (b)/(c) can follow. See Q5 on whether wiring edits may require a restart.
18. **Persistence and trust.** `save_variables` (multiACE) vs own JSON file (AFC). Persisted destination mappings must never be mistaken for verified loaded filament: define behavior after restart, failed load, manual unload, or ACE disconnect (multiACE's "ghost head" refusal is precedent). Lean: `save_variables` for maps; `lane_data` for slicer-facing inventory; reconcile persisted loaded identity with ACE and toolhead evidence at startup, retain an unknown state when identity cannot be established, and require recovery before printing.

## F. Behaviors carried over from multiACE

19. **Release-one requirements?** Background swap of a parked head while another prints; parallel preload; endless spool / runout substitution; RFID-driven filament identity; drying control macros; per-material tip forming.
20. **Runout on a shared nozzle:** substitute only from another slot on the same head (strict identity), or any compatible slot on any head?

## G. Deployment

21. **Install model.** Symlinked `extras/` into vendor Klipper on both printers, additive only? The U1 runs vendor Klipper at `/home/lava`; the ZR-Ultra runs vendor Klipper on an RK3308. Do we have root/SSH on both, and is replacing vendor `filament_feed`/extruder modules (as multiACE does) acceptable? Lean: additive only.
