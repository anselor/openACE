# Zero-unit / four-manual-head audit

**Audited commit: `d24bbbb` (HEAD at audit start), 2026-09-30. Read-only production audit.**

The subsequent operator decision in `4c980ff` is evaluated below against that production baseline;
the decision commit changes documentation, not the audited runtime. Track 3's requested documentation
amendment is the only additional repository edit beyond this report.

## Verdict

**Not supported end to end today.** Configuration, inventory, mapping, publication and heater routing
already support zero ACE units. Runtime composition does not: the coordinator and routing service are
created only when the driver dictionary is nonempty. Thus a normal zero-unit boot takes over tool
commands but cannot execute them. This is a host composition defect, not evidence that the core needs
a dummy ACE or a separate manual-printer implementation.

The existing coordinator can operate four direct heads with an empty unit dictionary when composed
explicitly in the diagnostic harness. That exposes additional manual-path defects which must be fixed
alongside composition; changing one `if drivers` is not sufficient acceptance coverage.

## Method and reproducibility

Exported committed HEAD with `git archive` into:

`/home/anselor/openace-review-artifacts/zero-unit-d24bbbb/`

No checkout, git writes, production edits, serial connections or printer commands. Python ran with
the exported directory first on `PYTHONPATH`; a test asserts both the imported coordinator package
and dynamically loaded Klipper extra come from that directory. This avoids the editable-venv mixed
source problem and excludes the uncommitted coordinate-ledger work.

Durable reproduction file: `test_zero_manual_audit.py` in that directory. It uses the repository's
fake Klippy/reactor, real openACE host/coordinator/printer adapter, four simulated extruders and
presence/dock sensors, and in-memory Moonraker transport. Vendor movement effects are callbacks,
not a simulation of the complete WM+ macro bodies or hardware.

Two explicitly separate modes:

- **Actual HEAD boot:** no composition changes; demonstrates the failures and working inventory APIs.
- **Diagnostic composition (`compose=True`):** invokes the existing `build_coordinator(..., {})` and
  RoutingAdapter factories in the harness, solely to inspect paths hidden by the startup defect.
  These successes are **not claims that shipped zero-unit startup works**.

Run:

```sh
cd /home/anselor/openace-review-artifacts/zero-unit-d24bbbb
PYTHONPATH="$PWD" /home/anselor/source/openACE/.venv38/bin/python -m pytest -q -p no:cacheprovider test_zero_manual_audit.py
```

**18 passed in 0.86 s.** Several tests deliberately assert the defective current behaviour; green
means the reproduction is confirmed, not that the requirement passes. Output: `repro-results.txt`.

Existing focused tests: `test_direct_load`, `test_openace_load`, `test_lifecycle`,
`test_source_provenance`, and model `test_lane_data`: **114 passed in 4.24 s** (`focused-results.txt`).
These did not cover zero-unit composition. Full suite and real Orca/WM+ rendering were not run.

All code line references below refer to the exported commit, not the changing working tree.

## Pass/fail matrix

| Requested area | Result at HEAD | Evidence / qualification |
|---|---|---|
| Parse four heads, zero unit sections | **PASS** | `config_model.py:291–310` permits empty unit list; actual four-head boot succeeds |
| Fully functioning startup with zero registered units | **FAIL** | `openace.py:520–524` skips coordinator/routing composition; selection and recovery refuse |
| Units configured, all absent at boot | **FAIL for manual operations** | All bindings are unbound, no drivers composed; same missing-coordinator failure. Configuration/status still load |
| T commands / OPENACE_SELECT on manual heads | **FAIL at startup gate; core PASS conditionally** | Actual boot refuses; diagnostic empty-unit coordinator selects all four heads and T31 |
| Virtual maps and aliases | **PASS for editing/persistence** | Four direct mappings, T31 alias tested; configured default is 32 tools, legal setting is 1–256 |
| OPENACE_MAP job staging | **PARTIAL / dangerous omission** | Map freezes and reaches vendor start, but missing coordinator skips preflight; print starts without a working selection service |
| SET_COLOR / SET_MATERIAL / lane_data | **PASS server-side** | Actual zero-unit edits/publication work; direct rows have null unit/unit_name/slot. Orca UI not exercised |
| Material confirmation / direct load | **FAIL end to end; underlying model supported** | RECOVER requires coordinator; sensor-equipped LOAD_DIRECT DONE reads no sensor without coordinator |
| M104 / M109 per tool | **PASS** | Actual boot heats physical heads 2/3; diagnostic mapped print maps T0 to head 3 correctly |
| Status JSON | **PASS serialization; readiness misleading** | Empty units and four heads serialize; native_select advertised despite unusable selection |
| Persistence | **PASS assignments; conditional loaded-state PASS** | Actual assignments survive restart. With diagnostic composition, direct loads persist and return with persisted evidence |
| Vendor LOAD / UNLOAD / EXTRUDE / RETRACT | **PARTIAL** | Direct heads delegate to vendor; no tracking reconciliation. Vendor macro physical-index correctness remains an integration gate |
| RESUME | **FAIL availability/validation gaps** | No coordinator: returns true without recovery. Existing coordinator + unrelated disconnected ACE: refuses globally |
| Recovery, assist, sampling, shutdown with empty unit set | **Core PASS conditionally; zero-unit timer FAIL against new requirement** | Empty-unit core selects/recovers without ACE operations; shutdown survives. Public recovery blocked by composition; a periodic unit-retry timer is still installed |
| No-file-edit ACE management | **FAIL** | Registration and most per-unit/per-source settings are config-only; existing rename, identity acceptance and hub-clearance commands are not registration/settings APIs |
| Registered-unit hot-plug / reconnect | **Implemented** | Existing retry/reconnect paths contradict the new requirement draft's claim that restart is necessary; details and regression results below |
| Discover/register an unconfigured unit | **FAIL / absent feature** | Retry iterates existing runtimes only; no candidate inventory or UNIT_ADD/REMOVE commands |

## Findings, ranked

### Z1 — Blocking: a unit driver is incorrectly a prerequisite for printer coordination

`klipper/extras/openace.py:520–524` wraps `build_coordinator` and RoutingAdapter creation in
`if drivers`. Both zero registered units and all configured units failing initial discovery leave
them `None`. The printer target itself was already created and started at `:453–480`.

- `_select`, `:1795–1796`: “no ACE driver loaded” even when the resolved destination is direct.
- `cmd_RECOVER`, `:2600–2601`: cannot confirm the already hand-loaded heads.
- `cmd_LOAD_DIRECT`, `:1408`: gets sensor state only through the coordinator; with a configured
  presence sensor, DONE refuses with sensor `None` even though the printer target can read it.
- `_preflight_job`, `openace_lifecycle.py:412–414`: silently returns with no coordinator.
- `_prepare_resume`, `openace.py:2503–2504`: returns true with no recovery/selection validation.

Actual-boot reproductions: `test_actual_head_no_coordinator_without_connected_unit` (both configurations),
`test_actual_head_auto_takeover_without_ace`, `test_actual_head_job_starts_without_selection_service`.
The auto-takeover case supplies four legitimate vendor `_CHANGE_TOOL` aliases: this is not only a
forced-ownership test. The job reproduction proves vendor start is invoked and OPENACE_MAP is frozen,
despite the missing service. It does not run a complete printing macro.

**Recommendation:** compose the printer/coordinator/routing services independently of attached units;
units are optional ports. Hot-plug at `:623` must add/replace a unit in the existing service rather
than be the first event that makes manual operation possible. Do not use a dummy UnitSim/ACE at runtime.
Separate printer-runtime readiness from `drivers_loaded` in status and command wording.

### Z2 — High: direct-head readiness is omitted from submission preflight

Even after composition, `coordinator/select.py:591–592` returns early for a direct destination.
It checks shared operation/stop/provenance conflicts but not direct head presence, sensor availability,
session confirmation for sensorless heads, or printer change-tool prerequisites. Runtime selection
does check presence in `_confirm_direct`, `:711–730`, and printer preflight elsewhere.

`test_direct_empty_preflight_gap` proves preflight returns `[]` for a clear head sensor, while selection
refuses. `test_diagnostic_composition_empty_manual_job_not_preflighted` proves submission invokes the
vendor start in that condition. This recreates “discover unusable filament inside START_PRINT” for
the exact all-manual use case. Apply action-specific **manual** preflight, not ACE macro/path checks.

### Z3 — High: direct load does not consume target action outcomes

`openace.py:1396–1404` ignores results of `select_head` and `park`, then reports the head parked and
at temperature; a missing heater primitive also silently skips heating. The target distinguishes
command acceptance from terminal ACTION_DONE/ACTION_FAILED evidence.

The prime loop `:1424–1429` checks only `OpResult.ok`; `openace_printer_base.py:648–673` can emit a
terminal failure while returning accepted `OpResult(True, ...)`. Consequently an actual injected
extrude-macro exception still produces “primed 10mm” and records the load.

Reproductions: `test_load_direct_ignores_refused_select_and_park` and
`test_diagnostic_direct_prime_reports_success_after_macro_failure`. Route these through the existing
executor/operation contracts, including barriers and held-motion evidence. Do not fix only the
message or add another ad-hoc wait. A failed prime need not mean no filament was inserted, but it must
not report successful extrusion or discard a motion hold.

### Z4 — Material-management gap: vendor manual actions bypass record updates

`openace.py:1696–1712` returns `prev(gcmd)` whenever `topology.feed(head) != 'ace'`. All four vendor
filament commands declared in `openace_adapter_zr_ultra.py:76–81` therefore bypass openACE's guarded
load/unload/purge handling on direct-only heads. This is intentional passthrough, not integrated
material management.

`test_diagnostic_vendor_unload_missing_sensor_leaves_verified_load` models vendor unload clearing the
head sensor: the load remains **verified loaded**, while status publishes `sensor=False`. Related
`test_vendor_manual_unload_stale_record` confirms passthrough and the separate OPENACE_UNLOAD refusal.
`unload_only.py:38–40` explicitly declines removal of hand-fed filament; it is not a native manual
unload implementation. Operator recovery/EMPTY can reconcile it once composition works.

WM+ integration needs a declared manual-action completion/reconciliation contract. Do not simply mark
empty because the vendor macro returned or the inlet cleared. Nor should direct passthrough invoke
virtual T commands as if their physical index were unchanged: that depends on the actual vendor body
and must be tested with the installed WM+ configuration. The harness does not certify that body.

### Z5 — Availability: unrelated configured ACE units can block manual RESUME

With an existing coordinator, `_prepare_resume`, `openace.py:2514–2522`, considers **every** runtime
with a disconnected driver, reconnects and refuses if any remain down. It does not scope that to
the required manual destination. Reproduction:
`test_diagnostic_resume_unrelated_disconnected_driver_blocks` injects a disconnected unrelated driver
snapshot and a reconnect that cannot restore it; manual resume is refused.

Distinguish three cases:

1. No registered units: no unit loops, but Z1 currently blocks normal operation.
2. Registered but never bound: `driver=None`; all absent means Z1. Such runtimes are not included in
   the later disconnected-driver list.
3. Previously connected, now disconnected: coordinator exists; manual selection can be independent,
   but RESUME's global reconnect gate blocks it. Real stop/motion obligations may additionally block
   operations and must not be dropped merely because a direct tool was selected.

`select.py:312–314` also checks pending stops globally. Scope policy must distinguish an unrelated
absent unit from unresolved hardware that genuinely threatens shared printer resources; this audit
does not recommend blanket ignoring of existing obligations.

## Working surfaces and limits

- `OPENACE_MAP_TOOL TOOL=n HEAD=h` declares a manual source; no UNIT/SLOT is needed. Fresh state
  does not automatically give the four heads T0–T3. WM+ installation must seed or explicitly request
  those mappings. `config_model.py:29,261–262`: default 32 virtual tools (T0–T31), configurable up to
  256. Aliases to one manual head share its physical filament identity; they are not 32 independent
  selectable spools. T32 refusal in the harness is the configured limit, not a fixed protocol limit.
- `commands.py:139` keys a direct source by head. Actual zero-unit SET_COLOR/SET_MATERIAL updates work,
  retain other identity fields, persist and publish. `lane_data.py:24–51` emits one row per assigned
  tool with `lane` string, `extruder_index`, identity and null unit/unit_name/slot. **HEAD has no `map`
  row field**; consumer compatibility must be checked against the current modified Orca, not old
  design prose. Publication is independent of a coordinator (`openace_publication.py:104–115`).
- `openace_heater.py:122–184` routes logical tools through the map to physical heater primitives;
  this works without ACE ports. Ownership and verified native heater primitive remain prerequisites.
- `status.py:90–130` handles empty inventory; JSON serialization succeeds. Its unconditional
  `native_select=True` and `drivers_loaded=False` do not communicate Z1 adequately.
- With diagnostic composition, all four manual selects and a mapped print selection work without
  unit entries or assist owners. Manual selection bypasses `_change_filament`; no capture, sampler,
  hub arbitration or feeder motion is needed (`select.py:330–344,443–445`; `assist.py:29–37`).
- Persisted direct loads correctly demote to historical evidence on restart (`state_store.py:135`).
  Recovery can corroborate configured presence or require operator confirmation for sensorless
  heads (`recovery.py:415–473`). This is supported core behaviour hidden by Z1, not permission to
  treat persistence as current physical proof.
- Discovery/hot-plug/shutdown loop over configured units; zero is safe. Printer sensor timers and
  publication/lifecycle still run. FEED_INFO handles no units with an informative disconnected/None
  response (`openace.py:1470–1474`), rather than indexing an empty collection. ACE-specific commands
  should report unavailable/no configured unit, not fabricate a lane or silently simulate motion.

## Recovery tracks: manual-head applicability

| Track | Must still apply | Must bypass / remain unavailable with zero units |
|---|---|---|
| 1 — unsafe continuation | Printer action evidence, barriers, sensor contradictions, fault containment | ACE move/reverse/stop algorithms when there is no associated unit |
| 2 — pause/RESUME | Required tool, start-macro boundaries, repair/replay, native suspension and fault generations | Reconnecting fictitious units; unrelated-unit availability gate |
| 3 — bounds/position | Truthful head contents, printer-motion holds, target disengagement/clearance evidence | Feeder floor/route distance, hub occupant extension and ACE backoff for manual sources |
| 4 — attribution/persistence | Head-keyed material, direct provenance, manual repair, restart demotion, versioned identity | Slot insertion/removal machinery for nonexistent slots |
| 5 — target treatments | Qualified manual load/unload, heat, prime and removal contracts | ACE error-clearing retracts and rollback assist |
| 6 — load verification | Report actual support and target outcomes; do not fake success from missing telemetry | ACE sampler requirement and automatic feeder reload loop. Direct manual operation is unsupported for that measurement, not failed |
| 7 — runout/replacement | Head-sensor clear pause, residual stub, manual removal/default, material and pending replacement provenance | ACE slot-empty transition, detached feeder-tail budget and autonomous ACE preload hazard when no unit exists |

“No-op” must not mean clearing a printer hold or declaring an unknown head empty. Manual runout still
needs qualified sensing and the shared pause contract; vendor sensor behaviour is not a substitute
for that integration test. Mixed installations use the destination's source kind, not `bool(units)`,
to decide which paths apply.

## Recommended acceptance sequence

1. Compose coordination independent of ACEs; assert normal and sensorless manual startup, zero-unit
   takeover, first mapping, hot-plug and no false readiness. Retain all real printer safety gates.
2. Bring direct load and vendor manual actions under typed operation/action evidence and provenance
   reconciliation. Add real macro-failure/partial-prime tests, not only refused OpResult tests.
3. Add direct submission checks and dependency-scoped RESUME. Test all-absent startup separately
   from disconnect-after-use, including genuine unresolved obligations.
4. Gate with a four-manual-head mapped print in the full harness: per-head temperature, pause/repair,
   material edit, restart/confirmation and runout; then current Orca payload/UI validation and an
   attended WM+ hardware test with the actual vendor macros. No dummy ACE should be necessary.

## Added scope (7): which ACE settings are still config-only?

Operator decision `4c980ff`: WM+ ships with no ACE sections; ACE management must be through persisted
commands and screen support. **This is not implemented by the present document's `units` field.**
`model/persistence.py:23–49` defines unit entries as ID/display name, plus separately observed unit
identities; it does not persist UnitConfig registration, bindings or operating settings.

| Setting / fact at audited HEAD | Current command / persisted equivalent | Gap against the decision |
|---|---|---|
| Registered unit ID, generation, USB serial/path, slot count | Only `[openace_unit]`; `openace.py:123–127`, `config_model.py:291–309` | No add/remove/rebind command or authoritative persisted unit definition |
| Display name | OPENACE_RENAME_UNIT; persisted `unit_names` (`openace.py:1274`, `RuntimeState`) | Already supported for an existing configured unit |
| Observed adapter/device/location identity; replacement acceptance | OPENACE_UNIT_ACCEPT (`openace.py:798`); persisted `unit_identities` | Accept adopts an observed replacement of an existing runtime, not a new unit registration or arbitrary binding edit |
| `assist_mode`, `stop_survives_disconnect` | UnitConfig only; `_driver_config`, `openace.py:754–760` | No configuration command/persisted setting; ASSIST_OFF is an action, not a mode setter |
| `feed_speed`, `retract_speed`, `max_feed_mm` | UnitConfig only; same constructor path | No command/persisted settings. Do not allow UI changes to bypass driver speed/bound validation |
| Slot-to-head routing and virtual tool aliases | OPENACE_MAP_TOOL/UNMAP_TOOL, persisted default_map, derived wiring | Already command-managed. Registration must not invent routes from USB/slot enumeration order |
| Slot/head material, color, temperatures, name parts, spool ID | OPENACE_SET_FILAMENT; SET_COLOR/SET_MATERIAL patch; persisted identities | Supported independently of movement, subject to current guards. An unregistered unit has no inventory slots to edit yet |
| Per-source `path_clear_mm` (1–1000), `unload_mode` (`pairs`/`rollback_assist`) | `[openace_path unit:slot]` only; `config_model.py:341–369` | No source-setting commands or persistent equivalent. At HEAD a path section requires path_clear_mm even if only unload_mode is desired |
| Learned per-head hub clearance | Automatic save and OPENACE_SET_CLEARANCE; persisted fingerprinted learned_paths (`openace.py:1277–1331`) | Supported, but **not** an equivalent setter for per-source path_clear_mm, absolute feeder geometry or unload mode |
| Qualification trial/result | OPENACE_QUALIFY; in-memory trial/status (`qualify.py:223`); no lasting authorization tokens | No versioned qualification-evidence store. Do not reintroduce hand-maintained permission tokens as the new setting format |
| Measurement candidate | QUALIFY measure stages; `measure.py:289–293` explicitly says candidate only, no config/head-state writes | No accept-and-persist source geometry command; candidate is not qualified L |
| `feeder_hold_mm`, `feeder_to_inlet_mm`, measured L | **Not in committed production**; uncommitted parser/ledger work is excluded | Proposed track-3 features, now amended to persisted command-set values. Do not report them as existing config options at HEAD |
| Capture distance/step per head | `[openace_head] capture_mm/capture_step_mm`; `config_model.py:91–96` and `openace.py:62–63` | No runtime setter/persisted override. Target installation facts still need a defined management boundary if attaching an ACE would otherwise require editing them |
| Installation feed/retry/clearance policy, verification fraction and attempt counts | `[openace]` MAIN_KEYS `openace.py:49–59` | No command-managed settings for these. Product must classify immutable target policy versus installation settings; a new per-unit API alone does not cover all ACE setup |
| RFID/drying operational control | Driver/profile capabilities exist; no public host configuration-command surface in the registered cmd_* list | Not solved by unit registration; separate feature/API work. No inference that exposing a firmware option makes it safe to enable |

`SET_FILAMENT` is an identity edit, not a physical load confirmation; likewise saved measured travel
is not a qualified retention floor. Preserve these distinctions in the screen and command schema.
Configuration overrides must be explicitly reported as such, never silently overwrite persisted
operator settings. Removing an override should expose the persisted value, not lose it.

## Added scope (8): hot-plug and runtime registration boundary

### Correct the draft's restart claim

The two statements in `docs/design/2026-09-30-zero-unit-manual-mode.md` that a registered unit plugged
in after start requires restart are **incorrect for audited HEAD**:

- `openace.py:565–632`, `_retry_unbound_units[_once]`, retries existing unbound runtimes, resolves
  collisions before open, binds an appearing device, and builds/repoints coordination through the
  identity overlay.
- `:634` onward, `_auto_reconnect`, reopens an existing disconnected unit when its port returns.
- `openace_runtime.py:219–237` resolves a configured binding against discovered candidates;
  `:239–255` checks observed identity before acceptance.

Both existing emulator tests passed on the isolated commit: **2 passed in 11.66 s**, output
`hotplug-results.txt`:

```sh
PYTHONPATH="$PWD" /home/anselor/source/openACE/.venv38/bin/python -m pytest -q -p no:cacheprovider \
  tests/klipper/test_loaded_persistence.py::test_a_unit_absent_at_start_binds_when_its_device_appears \
  tests/klipper/test_loaded_persistence.py::test_a_disconnected_unit_reconnects_by_itself_when_its_port_is_back
```

These use real driver/session logic and the ACE emulator over a PTY, with controlled discovery. They
prove registered-unit hot-plug/reconnect, not discovery/adoption of arbitrary unconfigured hardware.

With zero runtimes, the current retry loop finds nothing: it does not publish available devices or
create a runtime for them. It nevertheless installs a periodic `_hotplug_timer` unconditionally
(`openace.py:531–532`). That violates the new stricter “no unit timer with zero registered units”
requirement, even though the empty loop performs no ACE I/O. A permitted discovery watcher is a
different responsibility and should be named/tested separately.

### What UNIT_ADD-style registration needs

1. **One persisted registration authority above drivers.** Extend the versioned document with
   registered unit identity/binding/configuration and source settings. Rebuild topology from those
   records at boot, then apply explicit development overrides. Today `_unit_cfg()` (`openace.py:762`)
   searches the boot-time parsed list; merely adding to `topology.units` will fail later construction.
2. **Separate candidate discovery from adoption.** The existing sysfs discovery module can list
   supported USB candidates without opening ports (`transport/discovery.py:1–33`). Publish available,
   registered/absent, opening, ready and replacement-conflict states distinctly. No motion or automatic
   routing for an available unregistered device. USB generation hints and firmware identity are
   different evidence; stable firmware identity is not guaranteed just by observing a UID string.
3. **Resolve the identification-policy contradiction explicitly.** The requirement draft says both
   “firmware identify on discovery” and “no unit sessions until registration.” Firmware identify needs
   a transport session. Prefer passive candidate listing first, then explicit add/probe authorization
   opening a bounded identify-only session; alternatively define a separately approved read-only
   probe policy. Never quietly start a normal motion-capable runtime for every attached serial adapter.
4. **Transactional add/remove/settings commands.** Validate ownership, generation/capabilities and
   duplicate endpoints; persist accepted registration before activating it. Open failures leave a
   registered unavailable unit, not a lost registration. A failed save must not create an active unit.
   Removal/rebinding requires no active source/route/repair obligations, loaded involvement or frozen
   job dependency. Close listeners, sessions and timers with stale-callback generations protected;
   do not clear a hold just to remove its unit.
5. **Reuse UnitRuntime/ManagedUnit boundaries.** UnitRuntime owns session, poller, identity checks,
   epoch and reopen; drivers own protocol and capabilities. Registration does not add sysfs scanning
   or settings persistence to the coordinator or driver. Attach through the existing `overlay_unit`
   factory and replace_unit path so observations, status identity and publication stay consistent.
   Start the coordinator even with no units, and keep it when the last unit is removed.
6. **Recompose settings deliberately.** Some driver settings are constructor inputs; update through
   a quiescent controlled reopen or an explicit validated setter, not mutation during assist or a
   stop. Invalidate the exact geometry/plans affected. Expose effective/default/persisted/override
   values so the screen can explain what will happen. A changed setting cannot mint new retry budget.
7. **Acceptance coverage:** add with no config sections; save/restart; simultaneous candidates and
   duplicate bindings; detach during identify; stale callback after remove/re-add; save failure;
   replacement UID/path conflict; active manual print with an unrelated absent unit; last-unit removal;
   geometry acceptance and override precedence. Test passive discovery does not open a serial session.

Track 3 §2.1 was amended as requested: H/declared L/qualified measured L are per-source persisted,
command-managed values; config is a development/test override only. It also specifies conservative
uncertainty, candidate acceptance, provenance, failed-save behaviour and invalidation. No production
implementation was changed.

The repository deliverables are this report and the requested track-3 design amendment;
reproductions and outputs remain durable outside the repository.
