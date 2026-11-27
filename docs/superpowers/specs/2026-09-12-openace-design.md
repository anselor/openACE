# openACE design

Status: **all six sections approved by the user** (section dates in headings; self-review 2026-09-15). Approach A (Klipper owns execution and configuration; Moonraker is a companion API) was approved 2026-09-10. Research and the question/answer round: `docs/research/`. Diagrams: `docs/diagrams/openace-proposed.html` (architecture), `docs/diagrams/openace-job-start.html` (mapped print start).

## Decision log (user decisions that shaped this design)

| Date | Decision |
|---|---|
| 2026-09-09 | Standalone Klipper extra, AFC-shaped data for compatibility; AFC cohabitation kept in mind. Support ACE and ACE 2; no four-tool limit; 32 virtual tools by default. Both stock Orca (default map) and the user's Orca branch (explicit map) supported. Material and temperature must match profiles. Editing via gcode, then Moonraker API, then Orca UI. Release one: tool changing, load/swap, parallel heating. Additive, reversible installs. GPL-3.0 accepted for reused ACE code. |
| 2026-09-10 | Approach A approved. |
| 2026-09-12 | Section 1 approved with refinements; advance preheating (`OPENACE_PREHEAT`) approved. |
| 2026-09-22 | **Qualification tokens and `motion_enabled` removed (operator: "dev time nonsense"); live checks decide.** `verified_actions`/`motion_enabled` are parsed and ignored; every former token is a live fact at the point of use (macro registered, sensor object present, unit connected, slot positively present, driver capability, configured/learned number); `own_tool_commands` defaults to `auto`; `assist_mode` defaults to `buffer` on ace2. **Start boundary + submission preflight:** a refused selection inside the adapter-declared vendor start macro unwinds it and pauses (never an error); RESUME replays the macro whole and refreshes the pause states; every reachable tool is preflighted at submission and a problem refuses the start. Live cause: a T0 refused inside START_PRINT (slot 2 lacked a hand-written token) was followed by the macro's cold purge and the print errored. |
| 2026-09-22 | **`MMU_SLICER_TOOL_MAP` removed (operator):** "nothing about us will make any client think we're Happy Hare; everything else is AFC-shaped; nothing uses it." The expectations model (section 3) remains, fed by the file's flush matrix; per-tool identity expectations have no emitter until the Orca side sends one in openACE's own vocabulary, if ever. |
| 2026-09-24 | **`lane_data` trimmed; filament names structured (operator). Supersedes the lane_data key list in the 2026-09-22 Orca interop row.** Rows carry AFC's keys plus `unit` (the grouping key), `unit_name` (display label only, never a key), `slot`, `name` and `loaded`. `head`, `extruder`, `present`, `load_evidence` and `map` are removed: derivable from `extruder_index` or internal, and all available in `printer.openace`. `map` is removed too: a row is a tool, so `lane` is the tool number (Orca reads it from `lane` as of its commit fed845c81a). Filament identity gains `vendor`, `line`, `color_name`; the display name is `<maker> <line> <material> <colour>` ("Sunlu Basic PLA Green"), parts stored apart as SpoolmanDB does. Do not reintroduce the removed keys. |
| 2026-09-22 | **Orca interop (operator + Orca maintainer's agent).** Orca passes the per-print routing as `OPENACE_MAP` on `SDCARD_PRINT_FILE` (section 3, unchanged) and pushes filament edits with AFC's lane-keyed `SET_COLOR` / `SET_MATERIAL`, which openACE registers as an interop surface over the editor (single-field patch, no invented temperature, declined when a real AFC exists). `lane_data` keeps every AFC key and adds `map`, `unit`, `unit_name`, `slot`, `head`, `extruder`, `name`, `present`, `loaded` (verified only) and `load_evidence`; it republishes on load-record and slot-presence changes under a monotonic publication sequence independent of `config_revision`. Live cause: a single-filament print sliced as T0 with the vendor's `box_modify_t0=3` mapping printed green on h0, because openACE bypasses (and did not read) the vendor mapping and nothing passed `OPENACE_MAP`. |
| 2026-09-21 | **Core/target separation (operator).** Nothing printer-specific is hard-coded in the shared core; a per-printer TARGET (`openace_adapter_<model>.py` + `openace_printer_<model>.py` + `config/openace-<model>.cfg`) supplies it. Batch A: target defaults (`TargetDefaults`), vendor fingerprints (`VendorContract`) and filament commands (`FilamentCommand`) come from the adapter; `openace/interfaces/printer.py` is a checked contract (required vs capability-gated methods). Batch B: `openace_printer_base.py` `KlipperPrinterBase` holds the printer-neutral Klipper machinery; `ZrUltraPrinter` is a target subclass (selection command, dock/hall mount evidence, tip-shaping, delayed-pause cancel). Batch C: hub geometry and motion policy are bounded `[openace]` options (`hub_spring_mm`, `preclear_mm`, `retract_mm`, `assisted_reverse_step_mm`, `fast_load_*`, `feed_to_sensor_mm`; not in the learned-clearance fingerprint); `[openace_head] extruder_index` declares the physical index (permutation of 0..n-1; the ZR-Ultra requires it to agree with the extruder name because its heater primitive heats by name). The ZR-Ultra purge position stays X-13 Y80 (stock; it lives only in `config/openace-zr_ultra.cfg`; the aux-fan intake gets a screen). Deferred: filament-diameter override (template and Python must share one cross-section), a typed unload-preparation result, the U1 printer on the base. |
| 2026-09-20 | `OPENACE_PREHEAT` removed (operator): routed `M104`/`M109 T<n>` cover speculative heating; the same-head case follows `stock_temp_policy`. Public commands publish `gcode_macro` facades for Fluidd/Mainsail; vendor `LOAD/UNLOAD/RETRACT/EXTRUDE_FILAMENT` are routed on ACE-fed heads; `OPENACE_RESUME`/`OPENACE_LEARNED_PATHS` folded into `RESUME`/`OPENACE_STATUS`. |
| 2026-09-13 | Section 3 approved. No map embedded in G-code files; per-print map only via `SDCARD_PRINT_FILE OPENACE_MAP=`; no request id or config-revision start parameters; expectations via Happy Hare's `MMU_SLICER_TOOL_MAP` format. |
| 2026-09-14 | Section 4 approved. |
| 2026-09-15 | Sections 2, 5, 6 approved. Temperature tolerance 10 °C. |
| 2026-09-16 | **Persistence limitation accepted.** Klipper's `save_variables` rewrites its variables file in place (no atomic replace) and, on the ZR-Ultra, that file is the vendor's own `saved_variables.cfg` shared with `box_modify_t*` and friends. openACE commits an edit only after `SAVE_VARIABLE` returns. Three cases are distinguished: (1) a malformed `openace_state` value → openACE loads defaults, reports `status.persistence = "corrupt"`, and refuses every edit until `OPENACE_RESET_STATE FORCE=1` rewrites only that key; (2) an unparseable variables file → Klipper refuses to start before openACE loads, so openACE cannot mitigate it — the user restores the file from the copy the installer takes before its first write (sha256 in the manifest); (3) a failed write → openACE reports the failure, leaves in-memory state and revision unchanged, makes no claim about the file's contents, and does not retry automatically; (4) a document that parses but assigns tools above the configured `max_virtual_tools` → openACE loads defaults without touching the document, reports `status.persistence = "incompatible"` naming the offending tools, and refuses edits until the limit is raised (the saved assignments then load intact) or `OPENACE_RESET_STATE FORCE=1` is issued. |

Excluded by user direction: `~/source/Hydra-Hare` is not part of this project and is not cited.

## 1. Module layout and core data model — approved with refinements (2026-09-12)

### Repository layout

```
openACE/
  openace/                 # pure Python, no Klipper imports, fully unit-tested
    model/                 # topology, maps, validation, loaded-state machine
    interfaces/            # hardware contracts, capabilities, snapshots, typed events; no Klipper imports
    drivers/               # generation-specific unit behavior behind FilamentUnit; selected upstream reuse
    protocol/              # ACE / ACE 2 framing and command encoding (reused from upstream ACE projects after provenance/dependency review)
    coordinator/           # operation sequencing: heat, unload, load, select; owns reservations and loaded state
  klipper/extras/
    openace.py             # Klipper binding: config, commands, status, T<n> registration
    openace_ace.py         # binds unit drivers to serial transport and Klipper reactor scheduling
    openace_adapter_*.py   # one per printer family: u1, zr_ultra — machine-specific actions only, no sequencing
  config/                  # sample openace.cfg, per-printer macro includes
  install/                 # install/uninstall script + per-printer install profiles
  tests/                   # pytest for openace/*, fake-Klipper harness for extras
  docs/
```

### Core objects (all in the Klipper-free model package)

- **Head** `h`: a physical toolhead. Has a Klipper extruder name, the vendor physical-select command, and a feed kind: `ace` or `direct`.
- **Unit** `u`: one ACE, identified by a stable id assigned in config (e.g. `ace0`). Hardware binding is explicit in config (USB serial number if the device exposes one, otherwise a sysfs port path); openACE verifies the binding at connect time and refuses to assign an ambiguously identified device rather than guessing. Stable USB identity is a capability to verify per generation, not an assumption. Has a generation and driver-reported capabilities, including slot count (four for ACE and ACE 2); the core does not hardcode that count.
- **Slot** `(u, s)`: reported presence, RFID or user-entered material, color, temperatures.
- **Destination** `d`: where filament can end up. Either `(head, unit, slot)` for an ACE-fed head or `(head)` for a direct head. The **wiring** map is the set of destinations: which slots feed which head. Any subset of a unit's slots may feed any head. This is the "physical mapping" edited without config files.
- **Default tool map**: virtual tool `T<n>` for `n` in `0..N-1` (N default 32) to a destination or unassigned. Published to Orca as `lane_data`, one lane per assigned tool, with `extruder_index` = head.
- **Job map**: a per-print override from sliced tool to destination. Absent by default. Never persisted.
- **Loaded state**, per head: `unknown`, `empty`, or `loaded(destination)` where the destination may be an ACE slot or the head's direct spool, plus a filament identity (material, color, spool id when known). Carries a verification marker: after a restart the persisted value is a historical observation, not verified current state, until reconciled against ACE and toolhead evidence. Sensor presence alone proves filament is present, never which filament. Never derived from the maps.

### Resolution rule

For every tool command: sliced `T<n>` → job map entry if present, else default map → destination. Unassigned → error, print pauses.

### Persistence

Wiring, default map, and last-known loaded state are written through Klipper's `[save_variables]` under an `openace_` prefix with a schema version, so restarts recover them. Job maps are never persisted.

### Invariants (enforced by the model, covered by tests)

- A slot feeds at most one head.
- A head is either direct or has at least one slot.
- A wiring change that removes the slot a head is currently loaded from is rejected until that head is unloaded.
- A wiring change that would invalidate an active job map, or that affects a head with a load, unload, or swap in progress, is rejected.
- The default map only references destinations that exist.

### Hardware interfaces (coordinator ↔ hardware)

The coordinator never talks to a serial protocol or a printer macro directly. It depends on two contracts in `openace/interfaces/`, each exposing **current-state snapshots**, **typed change events**, and **capabilities**. ACE and ACE 2 drivers translate generation-specific behavior into the FilamentUnit contract; U1 and ZR-Ultra adapters implement the Printer contract. Protocol framing and transport remain separate from operation policy. New generations implement or extend these contracts rather than adding generation checks throughout the coordinator.

| Interface | Operations (names are indicative; final signatures fixed in the implementation plan) | State and notifications |
|---|---|---|
| **FilamentUnit** | Bounded feed/retract, stop, optional feed assist, slot-state refresh, optional dryer control | Slot presence and known identity, connection and fault state, motion results, insertion/removal, optional dryer status |
| **Printer** | Select head, set temperature, prepare unload, finish load, purge, park | Active/mounted/docked head, per-head temperatures and filament sensors; sensor changes, selection results, heater readiness, action failures |

Capabilities describe slot count, available sensors and identity sources, feed-assist and dryer support, motion limits, stop/disconnect behavior, and resource/concurrency restrictions. Printer capabilities describe sensors per head, available preparation actions, and whether heating is supported while docked. Unknown or unsupported capabilities are explicit; the coordinator selects a supported strategy or rejects the operation with a reason. It must not silently emulate a safety-critical capability it cannot provide. The exact operation signatures remain subject to driver selection and printer inspection.

Drivers may obtain updates by polling or device notification. Both become the same events and snapshots; the coordinator does not depend on how an update arrived. Snapshots identify their source, connection session, freshness, and unavailable/unknown values. Events carry the source and session, an observation sequence, and an operation id for command-related results. A sensor event describes an observation, not proof of filament identity or which command caused it.

All coordinator state changes occur through Klipper's reactor in production, and a controllable scheduler in tests. Serial worker threads, if required by an upstream driver, hand results to the reactor; they never mutate coordinator state or invoke printer actions directly. The core does not import Klipper, block on serial I/O, or sleep while waiting for hardware. Typed callbacks and state snapshots suffice; no general message broker is needed.

An operation registers its event handling and checks a current snapshot before starting motion, without a gap that could lose a sensor transition. Results from a cancelled operation or an earlier connection session cannot complete a later operation. Repeated observations are harmless; reconnect requires fresh state and reconciliation before motion resumes.

A command acknowledgement proves command acceptance only. A reported bounded-move completion does not by itself prove filament reached the head. Sensor-guided loading requires the expected sensor evidence; reaching a length/time limit first is a failure. A sensorless head requires an explicitly configured, calibrated length-based strategy, and loaded state records the weaker evidence used. An already-triggered sensor must be reconciled with the known path and loaded state before feeding; it cannot identify a newly selected slot.

Every feed/retract has a travel bound and deadline. Feed assist also has a bounded lifetime or a verified device-side expiry/watchdog strategy. Driver review must establish which bounds survive loss of the host connection: a host timeout alone cannot guarantee a disconnected unit stopped. The coordinator uses bounded device commands where available and refuses unattended motion modes whose stopping behavior cannot meet the required limits.

Slot insertion events update inventory and status even while no operation is running. Automatic loading on insertion is a separate, explicit policy, subject to resource reservations; it is not enabled by default. Removal, faults, and disconnects affecting an active operation interrupt it. Background notifications do not expand release one into automatic runout substitution.

### Codex review (2026-09-12)

Four refinements accepted and applied above: reuse of upstream ACE control code is selected after provenance and dependency review rather than assumed to be a multiACE port; the operation coordinator is an explicit module so sequencing is not duplicated across adapters; loaded state carries a destination and filament identity so direct-spool heads are representable, and persisted state is historical until reconciled; device identity is a verified explicit binding that refuses ambiguity. Wiring changes must also preserve active job maps and in-progress operations.

## 2. Tool commands, resolution, and the change flow — approved (2026-09-15)

### Command surface (native, always present)

| Command | Purpose |
|---|---|
| `OPENACE_SELECT TOOL=<n>` | Resolve logical tool `n` and perform whatever head change and filament change are needed. The single entry point every `T<n>` alias calls. |
| `T<n>` for `n` in `0..N-1` | Registered only when openACE owns tool commands (see ownership). Each is a thin alias for `OPENACE_SELECT TOOL=n`. |
| `SDCARD_PRINT_FILE ... OPENACE_MAP="[[s,v],...]"` | The start command's optional parameter is the only way to supply a per-print map (section 3). Pairs are sliced tool `s` → virtual tool `v`; each `v` is resolved to a destination and frozen at start, so later default-map edits cannot change a running job. No map command exists inside G-code files. |
| `OPENACE_JOB_CLEAR` | Drop an active job map (recovery use). The map also clears automatically on print complete, cancel, error, and Klipper restart. |
| `OPENACE_LOAD HEAD=<h> [UNIT=<u> SLOT=<s>]`, `OPENACE_UNLOAD HEAD=<h>` | Manual load/unload outside a print; used by front ends and the touchscreen. |
| `OPENACE_RECOVER [HEAD=<h>]` | Reconcile loaded state against ACE and toolhead evidence; required after any failure before printing resumes. |
| `OPENACE_STATUS` | Console dump of topology, maps, and loaded state. |
| `OPENACE_PREHEAT TOOL=<n> TARGET=<t>` | Advance notice that logical tool `n` will be selected soon. Resolves `n` through the active maps; heats the destination head only if it is a *different* head from the active one and the adapter reports docked heating is supported. A same-head swap leaves the active head's temperature unchanged. No motion, no loading. Orca's existing `preheat_time` machinery is the intended emitter. |

Wiring and default-map editing commands are section 4.

### Resolution and the change flow

`OPENACE_SELECT TOOL=n` runs in the coordinator:

1. **Resolve.** `n` → job map entry if present, else default map → destination `d = (h, u, s)` or `(h)`. Unassigned → pause with a clear message naming `n`.
2. **Validate.** If the job supplied per-tool expectations (material, nozzle temperature) for `n`, compare with the destination's filament identity. Nozzle-diameter and material mismatches are rejected. Temperature is compared with a tolerance, `temp_tolerance` in `[openace]`, default 10 °C (user decision 2026-09-15): a difference within the tolerance passes, a larger one rejects. The user fixes profiles, filament identity, or the map, then resumes. Color differences are accepted.
3. **Start heating early.** Ask the adapter to bring head `h` to the target temperature now, so heating overlaps with the ACE work below. This is the parallel heating in release one.
4. **Physical head change, if needed.** If `h` is not the active head, the adapter selects it via the wrapped vendor tool-change macro. Nothing else in openACE moves the gantry. Heating from step 3 continues meanwhile.
5. **Filament change on head `h`, if needed.** Skipped when loaded state for `h` is `loaded(d)` and verified. Otherwise the adapter first parks the active head at the purge position (a prerequisite of every unload or load, whether or not step 4 changed heads) and the coordinator waits for the temperature required by the material being unloaded or loaded. Then:
   - If `h` currently holds a different ACE slot: adapter runs its unload preparation (tip shaping via the vendor macro or openACE's default), then the ACE retracts that slot within bounds. Loaded state becomes `empty`.
   - The FilamentUnit driver feeds slot `s` within the configured travel/time bounds. With a toolhead sensor, its expected observation ends this phase; reaching a bound first is a failure. A sensorless head uses only an explicitly configured length-based strategy. The coordinator stops feeding or transitions to supported feed assist, waits for the required head temperature, then asks the Printer adapter to finish loading (purge, wipe). Only after these steps succeed does loaded state become `loaded(d)`, with the evidence used recorded.
   - For a direct head `(h)` no ACE action occurs; loaded state comes from the toolhead sensor plus the user-entered identity.
6. **Done.** Confirm the selected head is at the required printing temperature, including when no filament change was needed. Update status; the print continues.

The flow is asynchronous and feedback-driven. Each step issues a bounded operation through FilamentUnit or Printer, then yields to the reactor until its completion condition is met or cancellation, a fault, or a timeout intervenes. Heater readiness, sensor observations, and motion results are distinct conditions. Waiting must let callbacks run while preventing subsequent print moves from overtaking an unfinished tool change.

For example, feeding to a head sensor reserves the head and affected unit resources, reconciles the current sensor state, starts bounded feeding, and watches both interfaces. The expected head-sensor observation triggers stop or a supported transition to feed assist; an ACE fault or expired deadline triggers abort and reconciliation. ACE command acceptance alone never completes this step. Feed assist during extruder loading is used only when the driver supports a bounded strategy; unsupported hardware needs an explicitly supported alternative.

Reservations follow driver capabilities: serialize an entire unit if required or if concurrency is unknown; allow independent slots only when that behavior is verified. Printer motion and each affected head also have reservations, so unrelated insertion notifications cannot initiate conflicting actions.

### Advance preheating — accepted (2026-09-12)

`OPENACE_PREHEAT TOOL=<n> TARGET=<t>` is a nonblocking hint emitted ahead of an upcoming logical tool selection. Orca supplies the lead time using its preheat scheduling machinery; openACE does not scan ahead in the print file or rely on motion lookahead to predict tool changes. Enhanced Orca must emit the explicit hint for speculative heating so its intent survives print-time remapping. Files without hints retain heating at selection and the existing readiness checks.

The coordinator resolves `n` through the active job map, falling back to the default map, and compares the resulting physical head with the currently active head. For a different head, it validates the target against the configured heater/material constraints and asks the Printer interface to start heating if docked heating is supported and no conflicting operation owns its temperature. If the destination is the active head, the hint is a no-op: it neither changes that head's temperature nor stores a pending temperature change. Unknown active-head state, unsupported docked heating, or an operation conflict skips speculative heating with a reported reason; malformed targets and unassigned logical tools are reported as command errors.

The hint performs no physical selection, parking, ACE feeding, or filament swapping and does not mark filament as loaded. It applies equally to ACE-fed and direct-spool destinations. At the eventual `OPENACE_SELECT`, the coordinator resolves and validates the selection again and checks actual temperature readiness even if preheating was requested. The authoritative selection/unload/load temperatures take precedence over any speculative target.

Preheat bookkeeping belongs to the current job and is cleared on job completion, cancel, failed start, and restart. Pending callbacks cannot reapply an old job's target. Heater cleanup follows the printer adapter's end/cancel policy; bookkeeping cleanup alone does not turn a heater off or override a newer explicit temperature command.

Section 3 must specify openACE capability detection and the Orca emitter contract, including replacing speculative `M104` output with this hint only for openACE-enabled profiles. Ordinary temperature commands retain a separate contract below. Lead-time tuning and pause/standby behavior will be specified with the printer thermal policy.

### Heater routing

`M104`/`M109` with a `T<n>` argument are wrapped by the adapter only when openACE owns tool commands: `n` is resolved through the same maps to head `h`'s extruder. Without a `T` argument they pass through unchanged. Speculative preheating is expressed with `OPENACE_PREHEAT`. Routing must be reconciled with the ZR-Ultra's own `box_modify_t<n>` indirection through its printer adapter.

**Consensus (2026-09-13):** ordinary `M104`/`M109` keep their standard semantics by default after routing: the target is applied immediately to the resolved head and `M109` blocks. Deferring based only on "logical alias differs from the selected tool" cannot infer intent; counterexamples are an end macro addressing the shared heater through another alias (`M104 T0 S0` would be swallowed) and a maintenance macro (`M109 T0 S230` followed by extrusion would not wait). Speculative heating in enhanced profiles is expressed only through `OPENACE_PREHEAT`. For stock profiles that collapse several aliases onto one head, an explicitly enabled compatibility option `stock_temp_policy: defer_same_head` records such commands as pending until selection; it is off by default, documented with its shutdown, maintenance, and wait caveats, and covered by tests. Neither policy makes an arbitrary stock profile safe; profile review still applies.

### Ownership of `T<n>`

Config option `own_tool_commands: auto | true | false`.

- `auto` claims ownership only when no `AFC` printer object exists and the adapter recognizes the existing `T0..T<heads-1>` handlers as that printer's vendor macros. Anything unrecognized means openACE declines and logs why; the user can force it with `true`.
- When owning, the existing vendor `T<h>` macros are preserved under a private name the adapter calls for physical selection, and `T0..T(N-1)` are registered as aliases. The stock `PRINT_START` contract of each printer (for example Snapmaker's `TOOL=` and `T<n>_TEMP=` parameters) is left intact.
- When not owning, only `OPENACE_SELECT` and the other native commands exist. This is coexistence groundwork, not full AFC cohabitation.

### Failure handling

A failed hardware step pauses the print with a reason, marks affected loaded state `unknown`, and requires `OPENACE_RECOVER` before resume. Cancellation and failure enter an abort phase that stops active feeding and feed assist through the driver and checks the outcome when communication permits. Reservations are not released for new conflicting motion while stopping remains unresolved. If disconnected, stopping cannot be assumed: report the uncertainty, rely only on verified device-side bounds, and require reconciliation before further motion. ACE disconnects mark every head fed by that unit `unknown`.

Retries are bounded and operation-aware. State reads may be retried; motion commands must not be blindly resent after an ambiguous acknowledgement because the first command may already have executed. Retry motion only when the driver can establish that doing so cannot duplicate movement.

### Planned contract and coordinator tests

Use fake FilamentUnit and Printer implementations plus a controllable clock, without Klipper or physical hardware, to cover:

- A head-sensor observation stops bounded ACE feeding and permits the next load phase only after heater readiness.
- Already-triggered sensors, missed/stale observations, duplicate events, and late results from cancelled operations cannot falsely complete a new load.
- Timeout, disconnect, and cancellation interrupt loading and preserve unknown state when stopping or filament location cannot be established.
- Slot insertion updates inventory while idle or busy, without causing an unsolicited load.
- Missing sensors, unsupported assist modes, and different slot/concurrency capabilities select an explicit supported strategy or fail clearly.
- An advance hint heats an eligible inactive head without motion or ACE activity; selection still checks actual temperature readiness.
- A job map that collapses the hinted tool onto the active head leaves its target unchanged, including for different logical aliases.
- Unsupported docked heating and conflicting operations skip speculation; old-job callbacks cannot reapply a preheat target after cleanup.

These tests validate coordination semantics; actual stopping bounds, sensor placement, and device behavior still require driver review and hardware verification.

## 3. OrcaSlicer and Moonraker contracts — approved (2026-09-13)

This section specifies the native openACE contract and its AFC-shaped inventory projection. Command names, field names, and encoding below are approved API choices, not yet implemented endpoints. Section 2's advance-preheat behavior is already accepted. Diagram: [mapped print start](../../diagrams/openace-job-start.html).

### Discovery and authoritative status

Enhanced Orca discovers the `openace` object using Moonraker's object list, then queries its status and subscribes over the existing persistent connection. It uses the native contract when the advertised API version is supported. A missing object allows the existing generic `lane_data`, then HH fallback; an existing but unsupported native version produces a compatibility message and must not silently activate a guessed openACE command dialect. These transports are existing Moonraker APIs, including object queries/subscriptions and G-code execution. [Moonraker printer APIs](https://moonraker.readthedocs.io/en/latest/external_api/printer/).

The discovery path must also run for Snapmaker's specialized agent. Selecting the U1 transport must not hide an installed openACE runtime or let native U1 inventory overwrite openACE-owned destinations. Head identifiers and vendor commands remain the printer adapter's responsibility.

Fields under `printer.openace`:

| Field | Meaning |
|---|---|
| `api_version`, `software_version` | Integer contract major version (initially 1), plus diagnostic software version. Additive fields are tolerated within a major version. |
| `session_id`, `config_revision`, `state_revision` | New session on runtime restart; configuration revision changes when topology/default mappings change (informational for clients; not a start parameter); state revision orders runtime snapshots within a session. |
| `capabilities` | Supported job-map/preheat versions, actual T-command ownership, native selection support, command-size/alias limits, and inventory-publication availability. Capabilities describe enabled behavior, not merely installed code. |
| `heads`, `units`, `destinations`, `default_tool_map` | Stable IDs and explicit relationships, including direct-spool destinations; head records expose numeric `extruder_index`, Klipper extruder name, and physical capabilities. |
| `inventory`, `loaded` | Slot/direct-spool metadata and availability separate from per-head loaded identity, evidence, and freshness. Unknown values remain explicit. |
| `job` | Job/request identity, confirmed filename, override/default source, configuration revision used, and resolved effective map. |
| `operation`, `last_error`, `inventory_publication` | Current operation/phase, failure reason, and whether the compatibility projection is current or stale. |

Clients query a fresh baseline after reconnect and merge subscription deltas within the session. They never infer loaded filament from a tool map, treat a remembered snapshot as current hardware evidence, or write status fields to change configuration. A future structured configuration API in Moonraker forwards requests to Klipper's section 4 commands; it never makes the Moonraker database authoritative.

### AFC-shaped inventory projection

Publish the default map through the existing Moonraker database namespace `lane_data`; active job overrides never renumber this inventory. Each assigned virtual tool has an openACE-owned key such as `openace_tool_3`. The `lane` value is the virtual tool's zero-based index as a **string**; `extruder_index` is the physical head's zero-based **integer** index. Multiple rows may share an extruder index or destination.

Example row, at default virtual tool 3 mapped to head 1:

```json
{
  "lane": "3",
  "extruder_index": 1,
  "material": "PLA",
  "color": "#FF6600",
  "bed_temp": 60,
  "nozzle_temp": 220,
  "spool_id": null,
  "weight": null
}
```

Color is published as `#RRGGBB` with the leading `#`, matching what AFC writes (`AFC_spool.py:222`, `AFC_lane.py:1741`); Orca strips it. `spool_id` and `weight` are included when known, as AFC does. Material/color/temperature values come from the destination's configured or observed filament metadata. For an assigned but empty or unavailable destination, retain the lane index and publish empty material/color rather than stale usable filament. Preserve richer known metadata and presence/unknown distinctions in native status. Unassigned aliases have no lane entry; assigning a lane does not establish that it is loaded in the nozzle. Direct-spool entries follow the same model with user-provided metadata and available sensor evidence.

The inspected Orca reader consumes `lane`, material, color, and temperatures; it ignores `extruder_index` and treats empty material as an empty tray. Native openACE sync therefore imports all destinations grouped by head and identifies the loaded destination separately, instead of equating every lane with a nozzle. See [Orca research](../../research/orcaslicer.md), and the current local reader at `OrcaSlicer/src/slic3r/Utils/MoonrakerPrinterAgent.cpp:864–902`.

A small publisher in the Klipper binding uses the existing database HTTP API asynchronously with bounded requests; no custom Moonraker component or configuration API is required for this first projection. Publication is derived, retryable work outside the motion path. Coalesce updates by revision, publish the latest snapshot after reconnect, and delete only stale openACE-owned keys. A failed write reports stale publication while native Klipper state remains authoritative. Existing database APIs support item insertion/update and deletion. [Moonraker database API](https://moonraker.readthedocs.io/en/latest/external_api/database/).

Release one enables this projection in the standalone supported installation. If real AFC/HH or another publisher owns this namespace/index space, decline shared publication and report why; native openACE status/commands remain available. Key prefixes alone do not resolve numeric lane collisions or AFC's namespace-wide cleanup. Full shared inventory remains future work. No `AFC`/`mmu` object or AFC control-panel command facade is advertised without a separately verified consumer contract.

### Job-map representation and lifetime

**Wire format (consensus):** compact JSON integer pairs supplied only as a start parameter:

```gcode
SDCARD_PRINT_FILE FILENAME="model.gcode" OPENACE_MAP="[[0,3],[1,3],[2,0]]"
```

Both sides of every pair are zero-based: `[sliced_logical_tool, default_virtual_tool]`. Repeated destinations are allowed; duplicate source IDs, nonintegers, negative/out-of-range IDs, and unassigned destination aliases are rejected. The complete payload is validated before any map is changed; JSON is parsed as data, never evaluated as Python. Advertise and enforce payload/alias limits; oversize requests fail without truncation.

**Precedence (user decision 2026-09-13):** (1) the map supplied through the start command for this print; (2) otherwise the printer's configured default map. There is no map embedded in G-code files. A later touchscreen or Mainsail reprint therefore uses the printer default unless a new override is supplied; this matches Orca's actual workflow and removes an unused command and precedence layer.

At job start, resolve destination aliases and freeze the entire effective map, including default fallback for omitted source IDs. Within a job, fallback means the job's captured default map, so later idle configuration changes cannot alter its interpretation. An empty pair list means all-default mapping. Loaded state remains independently observed. Mid-print map replacement is rejected; pause/resume retains the map. Completion, cancellation, terminal print failure, failed start, and Klipper restart clear it. A recoverable tool-change fault that pauses a continuing job retains its map during recovery. All supported start paths reset prior job context before interpreting the new file.

The clearing mechanism must be implemented with verified Klipper hooks, because upstream `print_stats` mutates its state without emitting transition events: openACE wraps the start entry points it can see (`SDCARD_PRINT_FILE`, `M23`/`M24`, and the adapter's vendor start command) to reset job context before the first file command runs, wraps `CANCEL_PRINT`, observes `virtual_sdcard`/`print_stats` state on a reactor timer for terminal states (complete, error), and reconciles on `klippy:ready`. No openACE-specific end command exists; existing printer end macros keep handling parking and heater shutdown.

An override belongs to exactly one start and is not a persistent property of the file.

### Starting a mapped job through Orca

**Consensus (2026-09-13, replaces the earlier `OPENACE_START` proposal):** openACE wraps the existing `SDCARD_PRINT_FILE` handler (and the adapter's vendor start command, e.g. Snapmaker's `SDCARD_PRINT_FILE_WITH_PARAMETERS`) and accepts one optional namespaced parameter:

```gcode
SDCARD_PRINT_FILE FILENAME="model.gcode" OPENACE_MAP="[[0,3],[1,3],[2,0]]"
```

- With `OPENACE_MAP`: validate and freeze the map (including the captured default), bind it to this start as the override, then delegate to the original handler with all vendor parameters and the filename untouched. If validation or the start fails, the staged override is cleared.
- Without it: standard behavior; the printer's default map applies.
- No request id or configuration-revision parameter (user decision 2026-09-13): duplicate-start protection is a general print-start concern handled by Orca checking printer state before retrying an uncertain start, and a map built against stale destinations is caught by start-time validation against the current default map and expectations.

Orca uses its existing `start_script` transport: upload, receive the confirmed path, then render this command through `/printer/gcode/script`. Klipper's extended-command parser already accepts the quoted filename, and the map payload contains no spaces or quotes, so no additional encoding is needed; the existing raw filename substitution in `Moonraker.cpp:368–378` remains valid. No server-side G-code rewriting or web preflight is introduced, and no new user-facing start command exists.

The override must be bound before any file start G-code runs. On a lost HTTP response Orca queries print state before any retry and never blindly starts again. Upload-only stages no override and performs no print action. Per-printer lifecycle hooks must establish these guarantees before that install profile is considered supported.

### G-code, thermal expectations, and compatibility

Enhanced openACE profiles emit logical `T<n>` selections without suppressing a change merely because two filaments share one physical head. When openACE does not own T commands, a supported native profile emits `OPENACE_SELECT TOOL=n`; this alone does not establish full AFC cohabitation. Preserve slicer filament identity for purge planning even when several logical tools share a destination.

Orca supplies the intended filament requirements separately from the destination inventory: material/profile identity, nozzle diameter, first-layer and normal nozzle/bed targets, and relevant purge settings. These expectations must be available before heating/selection. **Encoding (consensus 2026-09-13, user-prompted):** adopt Happy Hare's `MMU_SLICER_TOOL_MAP` vocabulary and semantics rather than inventing a new command. The command is registered under Happy Hare's name, `MMU_SLICER_TOOL_MAP`, so HH-style profiles work unchanged; if an `mmu` printer object already exists at startup (a real Happy Hare), openACE does not register it and logs that expectations must come through Happy Hare in that installation. Fields: `TOOL=<n> MATERIAL= COLOR= TEMP= NAME= USED=` per referenced sliced tool, plus `RESET=1 NUM_SLICER_TOOLS= INITIAL_TOOL= TOTAL_TOOLCHANGES= PURGE_VOLUMES=` as in Happy Hare; documented optional additions for what HH lacks: `NOZZLE=<mm> FIRST_TEMP=<c> BED=<c>`. `AUTOMAP` is rejected in release one. `RESET` clears expectations only, never the post-slice map. Purge volumes keep HH's matrix shape but are interpreted after physical mapping: a same-nozzle swap and a change to another already-loaded nozzle take different actions under openACE's coordination rules. The enhanced Orca profile's start gcode emits these lines with real values (Orca does not depend on Happy Hare's Moonraker preprocessor tokens), so file-only starts carry the same expectations; expectations describe the sliced file and are not a mapping, which stays on `SDCARD_PRINT_FILE`. Expectations are validated at `OPENACE_SELECT`. A tool with no expectation line produces a warning naming the unchecked tool when the job did not declare expectations (stock Orca); a job that sends `RESET=1` first is treated as declaring them and fails on any missing referenced tool. Applicable expectations are also checked before speculative preheating, not only at selection.

For advance heating, reuse Orca's timing machinery but emit `OPENACE_PREHEAT TOOL=n TARGET=t` for the upcoming logical tool. openACE decides whether that means another physical head after mapping. Selection remains responsible for final temperature readiness. Any future advance cooling/standby hints also need explicit intent; reusing ordinary temperature commands can cool the active head after mappings collapse.

**Ordinary temperature commands:** see the section 2 consensus: standard semantics by default, explicit hints for speculation, and an opt-in `defer_same_head` compatibility policy for stock profiles.

Stock Orca inventory sync remains useful, but does not prove every stock toolchanger profile is safe with multiple aliases per head. Supported stock profiles must be checked for unsuppressed selection, correct heater addressing, purge behavior, and speculative standby/preheat commands. Default-map printing follows the AFC-shaped tool indices. Arbitrary post-slice remapping is supported through the enhanced openACE contract; a profile that embeds incompatible head geometry, heater, fan, or purge assumptions cannot be made compatible by a map alone.

### Validation and remaining decisions

Before implementation acceptance, use fixtures for discovery/version fallback; empty and sparse lane data; direct spools and multiple destinations per head; duplicate/invalid mapping pairs; frozen default fallback; upload renames and unusual filenames; override-vs-default precedence; start failure and lost-response retries; restart/reprint/pause cleanup; and same-head preheat suppression. Printer tests must cover vendor start hooks and heater routing on both U1 and ZR-Ultra.

Decided: compact pair JSON; per-job expectation delivery via the HH-compatible slicer tool map; temperature tolerance 10 °C default (section 2). The diagram illustrates the approved start path and preheat behavior; none of these APIs is implemented yet.

## 4. Configuration, topology editing, and persistence — approved (2026-09-14)

### Static configuration (`openace.cfg`, edited once at install)

Only what cannot change without a restart lives in Klipper config:

```ini
[openace]
printer_adapter: zr_ultra            # or u1
max_virtual_tools: 32                # T0..T31 when owning tool commands
own_tool_commands: auto              # auto | true | false
stock_temp_policy: standard          # standard | defer_same_head (section 2)
temp_tolerance: 10                   # °C; expectation vs filament identity (section 2)
inventory_publication: auto          # auto | off (lane_data projection, section 3)

[openace_head h0]
extruder: extruder                   # Klipper extruder name; extruder_index derived as in AFC
feed: ace                            # ace | direct
toolhead_sensor: filament_switch_sensor e0_filament   # optional, per adapter capabilities

[openace_unit ace0]
generation: ace2                     # ace | ace2
usb_serial: 5A2B...                  # explicit binding; or usb_path: 1-1.3 when no serial is exposed
```

Heads and units are declared here because they are hardware facts. Everything relational (wiring, default map, filament identity for direct spools) is runtime state, editable by command and persisted by openACE.

### Editing commands (native, release one)

| Command | Effect |
|---|---|
| `OPENACE_WIRE HEAD=<h> UNIT=<u> SLOTS=<s,s,...>` | Declare that these slots of unit `u` feed head `h`; replaces that head's slot set for that unit. Rejected while the head is loaded from a slot being removed, while an operation is in progress on that head, or while a job map references a destination being removed. |
| `OPENACE_UNWIRE HEAD=<h> [UNIT=<u>]` | Remove wiring for a head (all units or one). Same guards. |
| `OPENACE_MAP_TOOL TOOL=<n> HEAD=<h> [UNIT=<u> SLOT=<s>]` | Assign virtual tool `n` to a destination; direct heads omit unit/slot. Rejected if the destination is not wired. Many tools may share a destination. |
| `OPENACE_UNMAP_TOOL TOOL=<n>` | Make `n` unassigned. |
| `OPENACE_MAP_DEFAULT [LAYOUT=head_major\|unit_major]` | Regenerate the whole default map from wiring: head-major (`T0..` = head 0's slots in order, then head 1's...) or unit-major (multiACE's convention). Default layout is head-major; the user picks. |
| `OPENACE_SET_FILAMENT HEAD=<h> [UNIT=<u> SLOT=<s>] MATERIAL= COLOR= TEMP= [BED= NAME= SPOOL_ID=]` | Set filament identity for a slot or a direct-spool head. For ACE slots with RFID, RFID data wins unless `OVERRIDE=1`. |
| `OPENACE_RENAME_UNIT UNIT=<u> NAME=<display>` | Cosmetic display name, published in status. |

Every command validates the whole resulting state against section 1's invariants before committing, persists atomically, bumps `config_revision`, and republishes `lane_data`. Errors name the violated invariant. All commands are usable from any console, Mainsail/Fluidd, the touchscreen, or `/printer/gcode/script`, which is what makes remote configuration from Orca possible before any Moonraker API exists.

### Persistence

The runtime state (wiring, default map, filament identities for direct spools and user overrides, last-known loaded state, layout preference) is stored through `[save_variables]` as a small set of `openace_*` keys holding JSON with a `schema` version. openACE owns these keys entirely; users never edit the file. On startup, a missing or older schema is migrated forward; an unreadable value is reported and treated as empty with `unknown` loaded state, never guessed. `[save_variables]` must be configured; the install profile adds it if absent.

Rationale for `save_variables` over Moonraker's database (Approach A): Klipper always has its configuration even when Moonraker is down, there is one copy of the truth, and the mechanism already exists on every Klipper install. A later Moonraker component forwards structured requests to the commands above; it never becomes a second authority.

### Bootstrap experience

A fresh install with heads and units declared but no wiring is valid: all virtual tools are unassigned, `lane_data` is empty, and every selection fails with a message pointing at `OPENACE_WIRE`. Direct heads with no filament identity publish an empty-material lane. The intended path for a new user is three commands per head (`OPENACE_WIRE`, `OPENACE_SET_FILAMENT` per slot if no RFID, `OPENACE_MAP_DEFAULT`), which the Orca configuration screens and the touchscreen can later drive.

## 5. Printer adapters and installation — approved (2026-09-15)

### What an adapter is

An adapter implements the Printer interface from section 1 for one printer family and nothing else: it knows the vendor's macro names, sensor names, start command, and quirks, and turns coordinator requests into those calls. It contains no sequencing, no map logic, and no ACE knowledge. Two adapters ship in release one, selected by `printer_adapter:` in `[openace]`. Everything listed under "verify on hardware" is a fact the research established from config files and must be confirmed on the machine before that adapter is called supported.

### `u1` adapter (Snapmaker U1)

| Printer interface operation | U1 implementation | Source / status |
|---|---|---|
| `select_head(h)` | Call the preserved stock `T<h>` macro (`T<h> A=0` form, which AFC also passes through) | `afc.md` §7.2; verify on hardware |
| `park(h)` / purge position | Stock `MOVE_TO_DISCARD_FILAMENT_POSITION`, `SNAPMAKER_PARK_BEFORE_LOAD`, exit via `SNAPMAKER_EXIT_DISCARD_BIN` (the same hooks AFC's U1 template uses) | `afc.md` §7.2 |
| `unload_prep(h)` | `SNAPMAKER_MOVE_THEN_UNLOAD` (tip shaping) | `afc.md` §7.2 |
| `finish_load(h)` / `purge` | `SNAPMAKER_PURGE`, `ROUGHLY_CLEAN_NOZZLE` | `afc.md` §7.2 |
| `set_temp(h, t, wait)` | `M104`/`M109` with `T=<h>` on `extruder<h>`; docked heating supported (stock `T<n>_TEMP` preheat in `PRINT_START` proves it) | `local-repos-survey.md` |
| Toolhead sensor | `filament_motion_sensor e<h>_filament` | `afc.md` §7.2 |
| Head mounted/docked | `park_detector` per extruder | `afc.md` §1.3 |
| Start command | Wrap `SDCARD_PRINT_FILE_WITH_PARAMETERS` in addition to `SDCARD_PRINT_FILE`; preserve `MAP_TABLE`, `BED_LEVEL` and any other vendor parameters untouched | `orcaslicer.md` |
| Stock feeder | The U1's own `filament_feed` module and `FEED_AUTO` remain in place for direct heads; openACE never replaces vendor modules (additive install, user decision Q21). multiACE's approach of patching `filament_feed`/extruder files is explicitly not followed. | `multiace.md` |
| Vendor state sync | Optionally write `print_task_config` so the touchscreen shows the right filament, as AFC's `set_snapmaker_filament_params` does; deferred until the user's screen work defines what it wants | `afc.md` §7.2 |

Ownership auto-detection recognizes the stock `T0..T3` macros by their `A=` parameter signature. `SM_PRINT_PREEXTRUDE_FILAMENT` (pre-extrusion at print start) is wrapped so it targets the resolved destination for the initial tool, or is skipped for ACE-fed heads when openACE performs the initial load itself; verify on hardware.

### `zr_ultra` adapter (Wondermaker ZR-Ultra)

| Printer interface operation | ZR-Ultra implementation | Source / status |
|---|---|---|
| `select_head(h)` | Call the preserved stock `T<h>` macro, which reads `box_modify_t<h>` and runs `_CHANGE_TOOL T=<h>` with dock sensors, lock/unlock, and offsets | `local-repos-survey.md`, `change_macros.cfg:221-240` |
| `park(h)` / purge position | Stock `PARK_CURRENT_TOOL` and the left-edge purge routine from `Wondermaker_plus`; verify names on hardware | `local-repos-survey.md` |
| `unload_prep(h)` | The material-specific unload/tip-shaping sequences in `Wondermaker_plus` (ported from U1 and MMU3 profiles), selected by the material openACE knows for that head | `local-repos-survey.md` |
| `finish_load(h)` / `purge` | Stock load-and-purge macro; single-purge behavior from `Wondermaker_plus` | `local-repos-survey.md` |
| `set_temp(h, t, wait)` | The stock `M104`/`M109` macros resolve `T` through `box_modify_t<n>`; the adapter calls the underlying heater on `extruder<h>` directly for routed commands so the two indirections cannot disagree, and keeps `box_modify_t<n>` consistent with openACE's physical-head numbering | `Wondermaker_plus/config/live/macros.cfg:530` (Codex) |
| Toolhead sensor | Per-head filament sensor if present; the ZR-Ultra has dock sensors (`docked<n>`) and a load cell; whether each head has a filament-presence sensor is **verify on hardware**; without one, the sensorless length-based strategy from section 1 applies and loaded state records the weaker evidence | `local-repos-survey.md` |
| Head mounted/docked | `filament_switch_sensor docked<n>` | `local-repos-survey.md` |
| Start command | Wrap `SDCARD_PRINT_FILE` | |
| Material identity | The optional `wm_material` extra (touchscreen slot settings) is a filament-identity source for direct heads and a target for `OPENACE_SET_FILAMENT` publication, pending the user's screen work | `local-repos-survey.md` |

Ownership auto-detection recognizes the stock `T0..T3` macros by their `box_modify_t` variable reads and `_CHANGE_TOOL` call.

### Install profiles

An install profile is data, not code: paths, service names, which config files to include, and how to reverse. The installer (`install/install.sh`) takes `--printer u1|zr_ultra` and:

1. Verifies SSH-level prerequisites for that printer (Klipper path, config path, Python version, `[save_variables]` present or addable, Moonraker reachable).
2. Backs up every file it will touch to a timestamped directory and writes a manifest.
3. Symlinks `klipper/extras/openace*.py` into the vendor Klipper's `extras/` directory. No vendor file is modified or replaced.
4. Adds `[include openace.cfg]` to `printer.cfg` and writes `openace.cfg` from the printer's template (heads and extruder names pre-filled for that printer; units left for the user to bind).
5. Adds a Moonraker `[update_manager openace]` entry so updates flow through the normal front-end mechanism.
6. Restarts Klipper and verifies the `openace` object appears.

`install/uninstall.sh` reverses the manifest exactly. Both printers run vendor Klipper on embedded Linux (U1 at `/home/lava`; ZR-Ultra on an RK3308), so the profiles carry those paths and any vendor-specific service restart command. Anything a profile cannot do additively (for example, if a vendor Klipper lacks `[save_variables]` support) is reported as a blocker, not worked around by patching.

### What is deliberately not in release one

Replacing vendor feeder or extruder modules; touchscreen integration beyond optional state sync; klipper-toolchanger (`[toolchanger]`) support, since neither target uses it, though the adapter interface leaves room for a third adapter that calls `SELECT_TOOL`.

## 6. Testing strategy and error handling — approved (2026-09-15)

### Test layers

| Layer | What it covers | Runs where | Hardware |
|---|---|---|---|
| **Model unit tests** (`tests/model/`) | Topology invariants, wiring/default-map/job-map operations, resolution rule, validation of expectations, persistence schema migration, `lane_data` projection shape (exact AFC field formats) | pytest, any machine | none |
| **Protocol unit tests** (`tests/protocol/`) | ACE and ACE 2 frame encode/decode against captured byte fixtures, CRC/end-marker validation on receive for both generations, unknown-method handling, payload limits | pytest | none; fixtures captured once from real units |
| **Coordinator contract tests** (`tests/coordinator/`) | The section 1 list: sensor observation ends bounded feeding; already-triggered, stale, duplicate, and cross-session events cannot complete a later operation; timeout/disconnect/cancel leave `unknown` state; insertion updates inventory without loading; capability-driven strategy selection; reservations on shared units; parallel heating overlap; same-head vs cross-head flows; temperature-policy behavior for both `standard` and `defer_same_head` | pytest with fake FilamentUnit and Printer implementations and a controllable clock | none |
| **Klipper binding tests** (`tests/klipper/`) | Command registration and parsing (including `SDCARD_PRINT_FILE` wrapping with vendor parameters preserved, `MMU_SLICER_TOOL_MAP` parsing, `own_tool_commands` auto-detection against recorded vendor macro signatures), status object shape, lifecycle hooks | pytest with a fake-Klipper harness (fake `printer`, `gcode`, `reactor`, `save_variables`) | none |
| **Adapter tests** | Each adapter's operation → vendor macro mapping against the printer's recorded config (macro names and parameters exist, sensor objects exist) | pytest against the checked-in vendor config snapshots from `Wondermaker_plus` and the U1 template | none |
| **Hardware acceptance** (`docs/testing/acceptance.md`) | A scripted checklist per printer: bind units, wire, set filament, map default, dry-run select on an idle printer, load/unload each head, same-head swap, cross-head change, a two-color print with stock Orca, a print with an Orca job map, cancel mid-swap and recover, unplug an ACE mid-print | on the U1 and ZR-Ultra | yes; results recorded per firmware version |

Everything above hardware acceptance runs in CI on every change. No behavior is declared supported until its acceptance row has passed on the target printer.

### ACE emulator (added 2026-09-15)

ACEResearch ships an ACE emulator (`emulator/main.py` in github.com/printers-for-people/ACEResearch) that exposes a virtual serial port, speaks the original ACE framing and CRC, and returns a fixed status response. openACE reuses it, with these limits stated up front:

- As-is it covers **ACE (V1) serial transport and framing integration tests** only: connect, request/response, CRC and end-marker handling, malformed frames.
- It does **not** simulate changing filament state, motion results, or the ACE 2 protocol. openACE extends it (under `tests/emulator/`, keeping its license and attribution) with stateful slot presence, feed/retract progress, faults, disconnects, and an ACE 2 variant, each behavior checked against byte captures from the user's real units before it is trusted.
- The simulated Printer implementation (toolhead sensors, heaters, docking) stays separate so coordinator tests exercise both sides together.
- Hardware acceptance remains required for mechanical behavior and for the actual stopping guarantees after a disconnect; the emulator can never stand in for those.

### Error handling principles

- **Every failure is named.** Console and status messages say which tool, head, unit, slot, and step failed, and which command recovers. No bare tracebacks reach the user.
- **Pause, don't guess.** Any hardware ambiguity pauses the print, marks the affected loaded state `unknown`, and requires `OPENACE_RECOVER` before resume. openACE never infers filament identity from a map or from presence alone.
- **Stop what can be stopped.** Cancellation or failure enters an abort phase that stops feeding and feed assist through the driver where the connection allows, reports uncertainty when it does not, and holds reservations until stopping is resolved.
- **Bounded, evidence-checked motion.** Every feed and retract has a length and time bound; reaching a bound before the expected sensor evidence is a failure, not a success.
- **No blind motion retries.** State reads may retry; motion commands retry only when the driver can prove the first command did not execute.
- **Fail closed on identity.** An ambiguously identified ACE unit is refused, not guessed. An expectations mismatch on nozzle, material, or temperature beyond the configured tolerance rejects the selection.
- **Publication is not the motion path.** A failed `lane_data` write marks publication stale and never affects printing.
- **Recovery is explicit.** `OPENACE_RECOVER` reconciles loaded state against ACE slot presence, toolhead sensors, and the user's answers to a short prompt when evidence is insufficient (e.g. "Is head 1 loaded with slot ace0:2? Y/N"), then clears the fault.

### Observability

`OPENACE_STATUS` prints the full model; `printer.openace` exposes it for front ends; every state transition and hardware command is logged at Klipper's info level with the operation id, so a failed print can be reconstructed from `klippy.log` alone. A `OPENACE_DEBUG LEVEL=` command raises transport logging for bug reports.

## 7. Delivery order (guidance for the implementation plan)

Each phase is independently testable and leaves the printer usable.

1. **Core without hardware.** `openace/model`, `openace/protocol` (with the ACE emulator and captured fixtures), `openace/coordinator` against fake FilamentUnit and Printer. Full unit and contract test coverage before any Klipper code.
2. **Klipper binding, no motion.** `openace.py` with config parsing, section 4 editing commands, persistence, `printer.openace` status, `lane_data` publication, `T<n>` ownership detection, and the `SDCARD_PRINT_FILE` wrapper accepting `OPENACE_MAP` and `MMU_SLICER_TOOL_MAP`. Installable on both printers and verifiable with stock Orca filament sync, while every `OPENACE_SELECT` still refuses because no ACE driver is loaded.
3. **ACE driver and one adapter.** `openace_ace.py` for ACE 2 first (the user's hardware), then ACE; the `zr_ultra` adapter (the user's primary machine, per their config work) through the hardware acceptance checklist: manual load/unload, same-head swap, cross-head change, stock-Orca print, cancel and recover, unplug mid-print.
4. **Second adapter.** `u1`, through the same checklist.
5. **Enhanced Orca.** openACE discovery, per-tool expectations emission, `OPENACE_PREHEAT` emission, job-map start through `start_script`. Lives in the user's OrcaSlicer branch, outside this repository, against the contract in section 3.
6. **Later.** Moonraker configuration API, touchscreen integration, background swaps, endless spool, AFC panel façade if a consumer is identified.
