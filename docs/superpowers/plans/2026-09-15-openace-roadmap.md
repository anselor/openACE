# openACE implementation roadmap

Status: the [design](../specs/2026-09-12-openace-design.md) is fully approved. Phases 1 and 2 are implemented, cross-reviewed, and merged; phase 2 merged at `eea314e`. Phase 3 planning is next. Milestones below follow design section 7 phases 1–6.

Implementation merged and hardware acceptance complete are separate outcomes. Phase 2's on-device checks remain pending in [the acceptance checklist](../../testing/phase2-acceptance.md); a passing software gate does not close them. Complete the ZR-Ultra non-moving installation, restart, configuration/status, stock Orca sync, command-preservation, and rollback checks before its phase-3 motion testing. U1's pending checks remain tracked for its own installation and phase-4 acceptance; they do not block pure or simulated phase-3 work.

The initial implementation covers ACE and ACE 2, ZR-Ultra and U1 adapters, configuration through G-code APIs, filament loading/swapping, parallel heating, stock Orca inventory sync, and enhanced Orca post-slice mapping. Hardware support claims depend on the acceptance evidence recorded for each generation and printer.

## Ownership and review

- Codex owns this roadmap. Claude owns `2026-09-15-openace-phase1-core.md` in this directory, containing the task-level core plan. Each partner reviews the other's file; the owner applies findings.
- The approved spec is frozen. Propose any needed contract change by message, reach agreement, then have Claude apply it as the assigned spec editor.
- Assign implementation files before parallel work. The user's Orca checkout remains a separate, coordinated workstream with existing WIP preserved.
- Claude handles all git writes. Each phase follows plan, partner plan review, implementation, partner implementation review, logical squash, and merge. Live-printer installation and physical test setup are coordinated separately from planning and simulated execution.

## Contract carried into implementation

Klipper owns configuration and routing. Persistent topology/default maps, a frozen effective map for each job, and observed loaded state remain separate. Direct-spool heads and configurable virtual-tool counts work independently of ACE slot and physical-head counts.

The standard start command accepts `OPENACE_MAP="[[s,v],...]"`, with sliced logical IDs on the left and default virtual aliases on the right. There is no embedded mapping or new start/end command. Expectations use `MMU_SLICER_TOOL_MAP`; its reset declares and clears expectations without clearing the job map. Ordinary `M104`/`M109` behavior remains the default; speculative heating uses `OPENACE_PREHEAT`. Profile temperature tolerance defaults to 10 °C and is distinct from heater readiness.

Native status and AFC-shaped `lane_data` are the first integration surfaces. Collision detection does not establish full AFC/HH cohabitation. Reuse selected upstream ACE control libraries and the ACEResearch emulator with provenance; do not port multiACE's application or preflight workflow.

## Milestone dependencies

| Design phase | Dependencies | Exit demonstration |
|---|---|---|
| 1. Core without hardware | Approved design; source/runtime evidence gathered within this phase | Model, codec fixtures, in-process simulators, and coordinator verified without Klipper or serial transport |
| 2. Klipper binding, no motion | Phase 1 behavior and interface contracts | Reversible installation on both printers, remote configuration, native status, stock Orca inventory sync |
| 3. ACE drivers and ZR-Ultra | Phase 2; verified device and vendor interfaces | ACE2 first, then ACE driver; first printer passes the supported hardware acceptance rows |
| 4. U1 adapter | Phase 3 shared runtime; U1 evidence gathered earlier | Second printer passes the same checklist plus U1-specific integration checks |
| 5. Enhanced Orca | Contract fixtures from phase 1; runtime for final integration | Post-slice mapping, expectations, logical changes, and advance heating demonstrated end to end |
| 6. Later extensions | Stable runtime and a separately agreed feature plan | Incremental APIs/UI and advanced filament features with their own acceptance criteria |

Phase 5 contract and fixture work can proceed alongside phases 2–4 in the user's Orca branch. Phase 6 is outside initial-release completion. ACE V1 hardware availability must be tracked separately from ACE2 progress; missing access cannot be represented as a passed acceptance test.

## Phase 1 — core without hardware

The detailed task sequence belongs to Claude's phase-1 plan. This roadmap specifies its scope and exit checks rather than duplicating that sequence.

Establish the Python test environment, shared interfaces, dependency provenance, and target-runtime constraints. Read-only printer evidence can be gathered now without writing Klipper integration code: firmware/Python versions, vendor macro bodies, sensor definitions, USB identity, configuration paths, and persistence behavior. Record unknowns explicitly.

Implement `openace/model`, `openace/interfaces`, protocol codecs, and the coordinator against separate fake FilamentUnit and Printer interfaces. Use in-process unit/printer simulators and independently sourced codec fixtures in this phase. The upstream V1 PTY emulator and virtual-serial integration move to phase 3 alongside transport code. Keep core imports independent of Klipper and serial transport.

Exit checks:

- Topology/routing cases include arbitrary slot partitions, multiple units, more than four heads, sparse aliases, direct spools, shared destinations, and frozen default fallback. Invalid configuration transactions preserve the original state.
- Persistence schema/migration and inventory/expectation contracts are tested independently of the eventual backing store. Historical loaded state never becomes verified merely by restarting.
- Independently sourced protocol fixtures cover framing, CRC, fragmented/concatenated traffic, malformed frames, and request correlation. Synthetic fixtures and hardware captures are labeled separately.
- Coordinator traces verify physical selection before a required filament change, parking for every unload/load, appropriate material temperatures, bounded feeding, purge/wipe, final heater readiness, and skipped motion when the correct destination is verified loaded.
- Fault tests cover deadlines, cancellation, disconnects, stale events, unresolved stopping reservations, and explicit recovery. Slot insertion updates inventory without initiating a load. Interface fakes supply printer sensor/heater events independently of the ACE emulator.
- The pure `route_temp_command` decision function (phase-1 Task 16) covers standard and opt-in temperature policy decisions; different-head speculative preheat has coordinator coverage. Actual `M104`/`M109` wrappers and their wait/defer execution belong to phase 2. The upstream static V1 responder is not treated as proof of mechanical behavior or ACE2 support.

Evidence: passing unit/contract and codec-fixture suites, fixture provenance, interface definitions, and an explicit in-process simulator-coverage table. All planned core behavior must pass before phase 2 Klipper code begins.

## Phase 2 — Klipper binding, no motion

Bind config declarations and editing commands, versioned storage through `[save_variables]`, native status, asynchronous `lane_data` publication, tool-command ownership detection, HH expectation parsing, and standard/vendor print-start lifecycle handling. Implement `M104`/`M109` wrappers using the phase-1 policy function, with standard blocking behavior and opt-in pending-target handling tested at the binding. Build additive install profiles for both printers. Physical selection remains unavailable at this milestone.

Exit checks:

- Every section 4 editing command validates before committing. Restart restores configuration with unverified loaded state; Moonraker outages do not prevent local configuration. Corruption is reported without silently overwriting its evidence.
- Stock Orca sees string lane IDs, numeric physical `extruder_index`, approved metadata, and stable empty entries. Publishing retries/coalesces without blocking the reactor or deleting another publisher's data; collision/staleness is visible in native status.
- Command registration tests cover recognized vendor signatures, unknown handlers, AFC/HH object and command collisions, and explicit ownership settings. Initial printer installation uses `own_tool_commands: false` to preserve working stock tool changes during non-moving validation.
- Mapped and ordinary starts preserve filenames and vendor parameters. Nested wrappers initialize once. Start failure, EOF, cancel, restart, immediate reprint, and pause/resume obey job-map lifetime rules, including files too short for timer-only start detection. A failed new start cannot erase an unrelated active job.
- Fake-Klipper tests are checked against the target parser/lifecycle behavior before enabling wrappers on printers. `MMU_SLICER_TOOL_MAP RESET=1` never changes routing; missing declared expectations fail; unsupported `AUTOMAP` fails explicitly.
- Installer dry runs and fixture-directory install/reinstall/uninstall tests account for every modification. The shared Python package is importable by vendor Klipper; extras symlinks alone are insufficient. Rollback preserves unrelated subsequent user edits.
- Both printers demonstrate configuration/status and stock Orca sync with every `OPENACE_SELECT` refusing motion as specified.

Evidence: binding tests, actual target-version compatibility findings, install manifests/rollback checks, and a non-moving acceptance record for each printer.

## Phase 3 — ACE drivers and ZR-Ultra

Integrate selected ACE2 control code first, using the user's hardware, then ACE V1 through the same interface. Add serial transport and integrate the upstream ACEResearch V1 PTY emulator here; document stateful extensions and separate V2 transport simulation from the V1 baseline. Normalize device events into the reactor; an upstream worker thread must not mutate coordinator state directly. Implement ZR-Ultra actions using verified vendor hooks and enable tool ownership only for the motion-acceptance stage.

Sequence:

1. Extract lifecycle, heater routing, and publication from `klipper/extras/openace.py` into binding modules with explicit dependencies. Registration and composition stay in the extra. This task preserves behavior: the existing gate must pass unchanged before driver work begins, and no new lifecycle behavior is bundled with extraction.
2. Fix the deferred publisher `_attempt` double-increment when a transport error and a raising result callback occur in the same work cycle. Keep this a separate, regression-backed change.
3. Select and pin upstream device-control code, recording provenance, licenses, dependencies, and local modifications. The source-selection memo determines what to port, reference, and exclude; multiACE's application and preflight remain excluded.
4. Implement serial ownership, bounded queues, correlation, session invalidation, deadlines, shutdown, and PTY/fault tests through the real transport and codecs. V1 emulator integration can proceed alongside ACE2 work.
5. Bring up ACE2 through read-only identification/status, then bounded device actions. Connect the coordinator to reactor-marshalled device and printer events and verified ZR-Ultra actions, then qualify integrated behavior on hardware.
6. Add ACE V1 through the same interface, with transport-owned request IDs and fresh-ID retry on `CrcCollision`; encoding never changes a request ID. Keep V1 hardware acceptance pending if no unit is available.

Motion and tool-command takeover remain explicit opt-ins, including after hardware qualification. Assist stays disabled unless its bounded-motion or disconnect-stop capability has been established. Confirm physical routing and the filament-path setup with the operator before filament motion tests. Planning and pure/simulated work can proceed while the first live installation and hardware setup await the user's go-ahead.

Out of scope: U1 motion, background swaps, endless-spool/runout replacement, and optional UI/API expansion. Basic fault detection and cancellation/recovery remain required; deferred automatic replacement does not defer stopping on a fault.

Exit checks:

- The real transport/codec path passes virtual-serial request/response and fault tests, with isolated PTY endpoints and deterministic teardown. Upstream static responses, added simulated behaviors, and independently captured hardware evidence remain distinguishable.
- Unit identity stays stable across reconnects and ambiguous USB matches fail. Capabilities, request acceptance versus completion, feed bounds, stop behavior, and assist transitions are verified for each claimed generation.
- ZR-Ultra routing reaches the intended physical head exactly once. Preserved `box_modify_t`/`_CHANGE_TOOL` behavior and temperature wrappers cannot apply a second logical map or recurse.
- Sensor observations prove the condition used by the loading strategy. If no suitable arrival sensor exists, only an explicitly configured, calibrated sensorless strategy is allowed, with weaker evidence recorded.
- Hardware checks progress from status and bounded idle loading/unloading to same-head swaps, cross-head changes, already-loaded selections, direct-spool heads, different-head preheating, stock-profile printing, cancellation/recovery, and controlled disconnect testing. Verify parking/purge/wipe, old-material unload temperature, new-material load temperature, and final readiness. Printing acceptance names the exact profile/settings and includes mapped start and cancel/recovery behavior.
- Abort outcomes distinguish confirmed stop from uncertain stop. Protocol timeouts alone are not accepted as proof that a disconnected unit stopped moving.
- ACE V1 receives generation-specific fixtures and hardware qualification when access is available. Unavailable hardware rows remain pending and constrain release claims.

Evidence: driver tests, captured device behavior with firmware identifiers, ZR-Ultra acceptance logs, and an acceptance matrix indexed by printer × ACE generation × capability. Each row identifies software/firmware versions, checks actually run, evidence source (simulation or hardware), and pending limitations. Passing a simulator row never qualifies a hardware row; implementation merge alone never enables motion by default.

## Phase 4 — U1 adapter

Reuse the established runtime and implement U1 actions through preserved vendor hooks. Account for physical selection with the vendor mapping bypass, stock feeder behavior, initial pre-extrusion, parking/purge/wipe, and vendor start parameters without patching vendor modules.

Exit checks:

- The phase 3 printer checklist passes on U1. Multiple-unit/arbitrary-partition cases are covered across the documented hardware matrix, rather than assuming all simulated layouts were physically tested.
- `SDCARD_PRINT_FILE_WITH_PARAMETERS` preserves options such as `MAP_TABLE` and bed leveling while maintaining one routing authority and one job initialization.
- `SM_PRINT_PREEXTRUDE` and stock feeder hooks do not duplicate ACE-fed initial loading; direct-spool operation remains valid.
- Heater actions address resolved physical heaters without re-entering logical wrappers. The semantics of `filament_motion_sensor` observations are verified before using them as arrival evidence.
- Installation and rollback pass on the actual U1 runtime and retain the preserved stock handlers.

Evidence: U1 vendor fixtures, adapter tests, installation record, and hardware acceptance results with firmware/configuration versions.

## Phase 5 — enhanced Orca and initial-release qualification

Coordinate this work in the user's Orca branch. Begin against shared contract fixtures; integrate with the actual runtime once drivers/adapters are available. Implement openACE discovery in generic and Snapmaker paths, topology-aware filament import, unsuppressed logical selections, real-valued HH expectations and approved extensions, explicit preheat hints, and post-slice mapping through the existing upload/start seam.

Exit checks:

- Fixture tests preserve material identity, physical-head grouping, map-pair direction, expectation fields, and purge semantics. Same-head destination changes still emit a logical selection.
- Real prints exercise two logical tools sharing one destination, distinct destinations sharing a head, and different-head advance heating. Profile requirements are checked before heating/selection.
- Confirmed upload filenames reach the standard start command intact. Upload-only does not stage a map; uncertain start responses trigger state checks rather than blind retries. No HH preprocessing dependency, embedded map, or server-side G-code rewriting is introduced.
- Stock-profile compatibility records identify the exact profile/settings tested. Neither default temperature semantics nor the optional deferral policy is advertised as making arbitrary stock profiles safe.
- Combined software suites pass, and the release's claimed printer/generation combinations have recorded hardware evidence. Documentation covers bootstrap, configuration, recovery, simulator limits, installation/uninstall, and reused-code notices.

Evidence: Orca contract/export tests, reproducible sample files, runtime logs from mapped prints, and a release support matrix. Pending physical verification is stated explicitly; simulated success is not a substitute.

## Phase 6 — later extensions

Plan the Moonraker configuration API, touchscreen integration, background swaps, endless-spool/runout substitution, and a consumer-specific AFC panel façade separately. The later Moonraker API forwards to Klipper's authority. Namespace-sharing and cohabitation need explicit contracts before either is claimed supported.

Each extension gets a bounded design, compatibility checks, and an acceptance matrix. These features do not delay completion of the approved initial runtime and Orca work.

## Integration risks and evidence gates

| Risk | Evidence or mitigation required | Gate |
|---|---|---|
| Reusing application assumptions from multiACE | Pin source/revision/license; select control/protocol code independently of its UI, four-head assumptions, and preflight | Phase 1 source selection |
| Vendor Python compatibility | Record target versions/dependencies and test the supported interpreter floor | Before phase 2 installation |
| Shared `openace` package unavailable inside klippy | Verify imports inside the actual klippy runtime using the installation layout; extras symlinks alone are insufficient | Before phase 2 installation |
| Persistence write semantics | Inspect target `save_variables`; demonstrate coherent logical transactions and interruption/corruption behavior without assuming atomic disk writes | Phase 2 storage acceptance |
| Command ownership and double routing | Recorded vendor signatures plus wrapper traces, including heating and nested starts; refuse ambiguous auto ownership | Before taking over tool commands |
| Misinterpreting sensor signals | Record placement and observed semantics; presence/motion alone cannot establish filament identity. `filament_motion_sensor` (the configured U1 filament-motion sensors, one per extruder; the vendor's own `filament_detect` and `filament_entangle_detect` objects are unverified) is a DISTINCT capability from `filament_switch_sensor`: it reports that filament moved, never that filament is present, so it cannot stand in for a presence check. The U1 load-completion strategy stays unresolved until that vendor behaviour is verified | Before sensor-dependent motion; U1 strategy is a phase 4 item |
| ACE concurrency and stop guarantees | Generation-specific evidence for resource limits, bounded operations, stop acknowledgements, and disconnect behavior | Before each driver's hardware claim |
| Lifecycle hooks missing a start/end | Exercise vendor/standard entry points, short files, failures, resume, and restart against actual target behavior | Phase 2; repeat per adapter |
| Emulator overstates support | Keep baseline V1, extensions, V2 fidelity, printer fakes, and hardware evidence distinct | Every driver/release review |
| Inventory/HH namespace collisions | Report ownership conflicts; decline conflicting publication/registration; do not infer that HH metadata automatically reaches openACE | Phase 2 compatibility review |
| Recovery needs user evidence | Specify a G-code/API response path during interface review; never block the Klipper reactor waiting for console input | Core recovery contract, then binding |
| Install/uninstall overwrites user work | Manifest ownership, collision checks, fixture tests, and preservation of edits made after install | Before either printer installation |

## Completion reporting

For each milestone, report artifacts, checks actually run, hardware rows still pending, and the next bounded task. Review interfaces and failure behavior before dependent integration begins. New evidence may change implementation details; changes to approved user-facing behavior return to explicit design agreement.

The next work is source-selection review and partner cross-review of the phase-3 task plan. Phase-2 on-device acceptance remains open alongside that planning; printer mutation and Orca changes stay in their assigned, coordinated workstreams.
