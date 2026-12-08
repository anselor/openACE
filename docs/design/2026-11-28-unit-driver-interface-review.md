# Unit driver interface review (2026-11-28)

Status: a review, not a decision. The owner asked for the unit ("MMU") driver interface to be looked at
before the first release. This is the survey that was run; the owner has not yet decided the two
renames in section 4A (head feed value `"ace"`, the `OPENACE_ACE_*` commands). Done since it was
written: `OPENACE_UNIT_ADD` saves the detected generation; an `[openace_unit]` section with no USB key
is reported instead of dropped silently. Line numbers are those of the working tree on that day.


All paths are relative to the repository root. Everything below was read
in the working tree (which has uncommitted edits in `klipper/extras/openace.py` and
`openace/binding/ui_status.py`; line numbers are the working tree's). Items marked **(inference)** were
reasoned, not traced end to end. No tests were run.

## Verdict

The coordinator boundary is in good shape: the core imports nothing from `openace/drivers` or
`openace/transport`, never compares a generation string, and gates every optional behaviour on
`UnitCapabilities`. A unit with no measured travel, no assist and independent lanes is already expressible,
and the test simulator (`tests/emulator/unit_sim.py:23`) proves the protocol can be implemented without a
serial port. What blocks a new changer is entirely on the binding side: the type list is hard-coded in
six places, a unit must have exactly one USB binding, and `UnitRuntime` always builds a framed serial
session and hands the driver nothing but that session (no Klipper `printer` object). None of that is
public surface, so it can wait.

The public surface that would have to break later is small, and it is naming: the head feed value `"ace"`
(read by the WM+ screen), the two maintenance commands `OPENACE_ACE_RETRACT` / `OPENACE_ACE_FEED`, and
the fact that a saved unit registration omits `generation` and silently means `ace2`. Those three are
worth settling before release. The `generation` key itself, `usb_serial` / `usb_path`, `assist_mode` and
`unload_mode` can all stay: new values and new keys are additive. I recommend not adding any new
interface method or capability now; the gaps for a Bambu-like unit (native load, hub sensor) are additive
when a real driver exists.

One thing that is not a naming issue: the design doc's "native unload-to-park" path is declared in the
interface but the core never calls it (section 1, section 5).

---

## 1. The interface as it is

### `FilamentUnit` (`openace/interfaces/filament_unit.py:16-74`) — what the coordinator drives

| Member | Line | Core use |
|---|---|---|
| `unit_id` | 17 | Key in `Coordinator.units`; `Event.source` is matched against it. |
| `capabilities()` | 19 | Every optional-behaviour decision (see capability table). |
| `snapshot()` | 20 | Session id for attributing events, `connected`, per-slot `present` / `motion` / `identity` (e.g. `coordinator/assist.py:53`, `recovery.py:219`). |
| `subscribe(cb)` | 21 | Delivers `Event`s to `on_unit_event` (`coordinator/recovery.py:215`). |
| `feed(slot, mm, timeout, op_id, speed_mm_s=None)` | 25 | All bounded forward moves (edge feed, capture, purge support). |
| `retract(...)` | 27 | Bounded reverse moves in unload, recovery, maintenance retract. |
| `assist(slot, on, op_id, direction="feed", purpose=None)` | 29 | Buffer assist while printing/loading; `direction="rollback"` for assisted unload (`coordinator/assist.py:249-251`); `purpose` is `AssistUse.UNLOADED_PROBE` or `REGULATED_PULL`. |
| `cancel_pending(op_id)` | 31 | Withdraw queued requests on abort. |
| `stop(slot, op_id)` | 34 | Every stop. |
| `stop_status(slot, op_id)` | 35 | Was the stop delivered/confirmed (`select.py` imports `STOP_CONFIRMED/CONFIRMING`, `select.py:42`). |
| `stop_obligations()` | 39 | Slots whose motion is not known to have ended; blocks new motion, raises alerts. |
| `begin_emergency_stops(slots)` | 40 | Klipper shutdown path (`klipper/extras/openace.py:514`). |
| `recover_error(slot, op_id)` | 46 | Clear a latched slot error, only if `recovers_errors` (`coordinator/recovery.py:286-298`). |
| `unload_to_park(slot, op_id)` | 47 | **Never called** outside `openace/drivers` and `openace/interfaces` (grep). |
| `begin/finish/cancel_assist_window` | 50-55 | Load verification by sampling assist counters, only if `counter_sampling.assist_bursts` (`coordinator/select.py:1231-1301`). |
| `dryer_status()` / `set_dryer(...)` | 59, 70 | Binding only: `openace_dryer` status and `OPENACE_DRY` (`klipper/extras/openace.py:2143-2262`). |
| `feed_emptied(slot, mm, op_id, on_reply)` | 60 | Binding only: `OPENACE_ACE_FEED` (`openace.py:4670`). **Removed by RB-31 (2026-12-07):** an untracked feed in the contract; the tail advance is driver-private. |
| `watch_spent_slot(slot)` | 65 | Called when a spool runs out under a printing head (`coordinator/assist.py:173`). |
| `diagnostics()` | 74 | Status/logs only (`klipper/extras/openace_runtime.py:484`). |

### `UnitDriver` (`filament_unit.py:77-92`) — what the binding's runtime needs on top

| Member | Use |
|---|---|
| `open(on_done)` / `close(reason)` | Connect and identify. `on_done` receives a report whose `.ok`, `.reason`, `.identity` are read at `openace_runtime.py:315-327`; the report type lives in `openace/drivers/profiles.py:33-37`, not in the interface (typed `Any` at `filament_unit.py:78`). |
| `poll()` / `next_poll_interval()` | Reactor heartbeat (`openace_runtime.py:122-125`). An event-driven unit can make `poll` a no-op. |
| `has_active_operation()` | Refuse a link renewal under motion (`openace_runtime.py:349`). |
| `on_connection(event)` | Wired straight to the serial session (`openace_runtime.py:302`). |
| `service_stops()` | Advance stop delivery during shutdown (`openace.py:558`). |
| `read_feed_counters(on_done)` | `OPENACE_FEED_INFO` (`openace.py:2544`). |
| `feed_progress(slot, on_done)` | "Is filament still moving" during the unloaded assist probe (`coordinator/adaptive.py:250`). Declared on `UnitDriver` but called by the core. |
| `set_activity_listener(fn)` | Wake the poller when work is admitted (`openace_runtime.py:95`). |

### `ManagedUnit` (`filament_unit.py:95-102`)

`driver`, `open(on_done, marshal, port_factory, candidate)`, `close`, `describe`, `accept_replacement`.
The only implementation is `UnitRuntime` (`openace_runtime.py:195`). The `open` signature already names a
port.

### `UnitCapabilities` (`openace/interfaces/types.py:114-133`)

| Field | Core reader |
|---|---|
| `slots` (default 4) | Bounds checks (`adaptive.py:374`, `recovery.py:223`, `assist.py:490`). |
| `max_feed_mm` | Caps a single move (`select.py:1936`, `unload.py:645`, `adaptive.py:376`). |
| `max_feed_s` | No reader found outside drivers (grep). |
| `concurrent_slots` | Reservation granularity: per slot or whole unit (`coordinator/reservations.py:41-44`). |
| `stop_survives_disconnect` | Whether a non-buffer assist may be used for the purge (`select.py:1763`). |
| `measures_travel` | Gate on every distance-dependent path (`unit_caps.py:9`; `measure.py:112`, `edge_feed.py`, `adaptive_flow.py`, `unload.py`). |
| `assist_probe_travel` | Gate on the assisted probe (`measure.py:114`). |
| `assist.kind` | `buffer` is the only kind the core has a workflow for (`unit_caps.py:19-21`, `assist.py:39-42`). `bounded` is only reached through `select.py:1763`. |
| `assist.rollback` | Default unload mode and the tip-macro hook (`unload.py:51`, `assist.py:217`, `qualify.py:436`). |
| `assist.bounded` | `select.py:1763` only. |
| `assist.required_while_loading` | Load must keep assist on; also read as "holds filament when idle" (`unit_caps.py:24-46`). |
| `speeds` | Whether `speed_mm_s` may be passed, and the default (`unit_caps.py:29-36`). |
| `max_feed_chunk_mm` | Chunk size toward a sensor (`edge_feed.py:295`). |
| `recovers_errors` | `recovery.py:286`. |
| `park.native_unload`, `park.reports_parked` | **No reader** in core or binding (grep for `native_unload`, `reports_parked`, `POSITION_`, `.position`). |
| `counter_sampling` | `select.py:1231-1274`. |
| `rfid` | No reader outside drivers (grep). RFID identity arrives through `SlotSnapshot.tag` instead. |
| `dryer` | `openace_ui.units[].dryer` (`openace.py:1690`). |
| `experimental` | No reader in core, binding or extras (grep). The doc says "shown in status"; I did not find where. |

### Events (`types.py:8-24`) a unit emits and the core consumes

| Kind | Consumer |
|---|---|
| `MOTION_DONE` / `MOTION_STOPPED` | Completion waits (`motion_executor.py`); `data["observation"]` recorded in the ledger (`coordinator/observations.py`). |
| `MOTION_FAULT` | Failure of an op; `data["reason"]`, `data["failure_class"]` (`edge_feed.py`, `adaptive.py`); with `data["unexpected_motion"]` and no op it latches a hold and aborts (`recovery.py:217-233`). |
| `ASSIST_READY` | Assist start acknowledged (`assist.py:246-256`, `adaptive.py:199-262`, `measure.py:494-510`). |
| `SLOT_INSERTED` | Adopt an RFID identity (`recovery.py:241-245`). |
| `SLOT_REMOVED` | Abort operations on that slot; assist owners treat it as possible runout (`recovery.py:246-262`, `assist.py`). |
| `SLOT_PRESENCE_CHANGED` | Republish only; the core ignores it (`types.py:12-14`). |
| `CONNECTION_LOST` / `CONNECTION_RESTORED` | Demote loads to "persisted", mark ops unresolved (`recovery.py:234-240`). |

`SENSOR_CHANGED`, `HEAD_SELECTED`, `HEATER_READY`, `ACTION_DONE/FAILED` are printer-side events, not unit events.

### Data types

- `Observation` (`types.py:203-222`): `unit, session, slot, op_id, status (measured|unmeasured|rejected), travel_mm, reason, detail`. Core uses `measured` / `travel_mm`; `detail` is supposed to be diagnostics only (but see leak L7).
- `StopStatus` (`types.py:241-251`): `delivery`, `confirmation`, `detail`.
- `UnitSnapshot` (`types.py:324-332`): `unit, session, seq, connected, slots, fault, device: DeviceIdentity(key, model, firmware, serial)`.
- `SlotSnapshot` (`types.py:283-309`): `index, present (True/False/None), has_identity, motion, identity, firmware_identified, filament_state, filament_word, position, tag: SpoolTag`.
- `BurstWindowResult` / `BurstCounterSample` (`types.py:141-194`): assist-counter sampling.

---

## 2. Leaks outside `openace/drivers` and `openace/transport`

Classification: **(i)** real coupling a new driver trips over, **(ii)** naming only, **(iii)** fine
(binding-layer code allowed to know the device).

Confirmed clean: no import of `openace.drivers` or `openace.transport` anywhere under
`openace/coordinator`, `openace/binding`, `openace/model`, `openace/interfaces` (grep). No comparison
against `"ace2"` or a generation in `openace/coordinator`. The guard test
`tests/interfaces/test_no_private_reach.py` covers attribute reaches in `coordinator/*.py` and
`klipper/extras/openace*.py`; note it does **not** scan `openace/binding/*.py` (its `SOURCES`, lines 21-22).

### Registration and transport (all (i), all internal)

| # | Where | What |
|---|---|---|
| R1 | `openace/model/topology.py:58-64` | `Unit.generation` must be `ace` or `ace2`; `binding` is documented as `usb_serial:` / `usb_path:`. |
| R2 | `openace/model/unit_settings.py:10-11, 70-71, 72-73` | Closed key set; generation whitelist; `assist_mode` whitelist; "one USB binding". Line 60-61 also bakes the ACE speed range 1..100 into the model. |
| R3 | `openace/binding/config_model.py:294-296, 302-303` | Generation whitelist, default `ace2`; `usb_serial or usb_path is required`; `assist_mode` choices. |
| R4 | `openace/binding/state_store.py:90-98` | Absent `generation` means `ace2`; absent `slots` means 4; "requires exactly one USB binding". |
| R5 | `klipper/extras/openace.py:226` | An `[openace_unit]` section with neither USB key is **silently dropped** before parsing. A non-USB unit declared in config would simply not exist, with no message. |
| R6 | `klipper/extras/openace_runtime.py:23-35` | Imports both ACE drivers, `AceConfig`, both framings, discovery, `open_port`, `SerialSession`; `FRAMINGS` / `DRIVERS` tables. |
| R7 | `klipper/extras/openace_runtime.py:229-237, 287-301` | `bind()` always runs USB sysfs discovery; `open()` always builds a `SerialSession` with a framing and calls the driver as `Driver(unit_id, session, config, usb_serial=, location_bound=, now=)`. The driver gets no Klipper `printer` or reactor handle. |
| R8 | `klipper/extras/openace_runtime.py:166` | `IdentityRecord.observed` reads `identity.uid` and `identity.key()`: the ACE driver's `UnitIdentity` (`openace/drivers/profiles.py:14-30`), not the neutral `DeviceIdentity` the snapshot already carries (`types.py:264-270`). |
| R9 | `klipper/extras/openace.py:50, 1201-1206` | Host builds an `AceConfig` for every unit from ACE-named settings. |
| R10 | `klipper/extras/openace.py:684, 768-791, 836-837, 1031-1032, 1072-1095, 1126, 4943-4978` | Host reads `rt.candidate.device` (a tty path) to detect endpoint collisions and `rt.session.pending_termination()` to guard reopen. A unit with no port has no `candidate`; most sites already tolerate `None`, the reopen path at `4943-4978` I did not trace. |
| R11 | `klipper/extras/openace.py:1410-1415` | `_device_status` reads `unit.session.id_space_exhausted`, `ids_remaining()`, `session.ids.status()`: the serial session's request-id pool. Guarded by `session is not None`. |
| R12 | `klipper/extras/openace.py:1028-1029` | Carries `runtime.ids` over when the generation is unchanged. |
| R13 | `openace/transport/serial_port.py:22-27`, `openace/drivers/status.py:212` | Per-generation tables inside the driver/transport packages; listed for completeness, allowed there. |

### ACE vocabulary in core logic

| # | Where | What | Class |
|---|---|---|---|
| L1 | `openace/coordinator/unit_caps.py:19-21`; `assist.py:39-42, 214-215` | Assist during print/load exists only for `kind == "buffer"`; the refusal text is `"assist_mode: buffer is required"` (a config key name inside core). | (i) for a unit with a different assist model; (ii) for the text |
| L2 | `openace/coordinator/assist.py:68` | `"ACE2 load requires assist_mode: buffer; idle ACE2 blocks extruder pulling"`. | (ii) |
| L3 | `openace/coordinator/measure.py:122-123` | `'ACE 2 buffer-mode support required'`. The check itself is capability-based. | (ii) |
| L4 | `openace/coordinator/assist.py:208-217, 249-251`; `unload.py:51-57, 668-724`; `qualify.py:62-65, 425-470` | The word "rollback" is the core's name for assist toward the unit; `unload_mode` values `pairs` / `rollback_assist`. Capability-gated (`assist.rollback`). | (ii); the values are public (section 4) |
| L5 | `openace/coordinator/assist_state.py:57, 107-108`; `assist.py:237-238`; `adaptive.py:175` | Assist owner records carry `mode="buffer"` and `regulation="device buffer; no length bound or USB-loss guarantee"`, published under `printer.openace.assist` (`openace.py:1545`). | (ii) |
| L6 | `openace/interfaces/types.py:292-294, 312-321`; `openace/coordinator/typed_failure.py:129-134` | `SlotSnapshot.filament_state` / `filament_word` / `firmware_identified` are ACE status words. The design doc said they would leave the snapshot (`docs/design/2026-09-28-unit-contract.md:117-118`); they are still read for refusal text. A new driver leaves them `None` and the text reads "filament state None/None". | (ii) |
| L7 | `openace/coordinator/typed_failure.py:110-125` | Reads `Observation.detail` keys `requested_mm`, `motor_length_mm`, `motor_steps`, `decoder_mm` to build operator text "ACE motor ... encoder ...". The contract says core never reads `detail` (`types.py:209`). Message-only, tolerant of missing keys. | (ii) |
| L8 | `openace/interfaces/types.py:104-111, 141-194` | `CounterSamplingCaps.fields = ("steps","length","decoder")` and `BurstWindowResult.decoder_lower_bound_mm / length_lower_bound_mm / steps_lower_bound` are the ACE's three counters by name. Capability-gated. | (ii) |
| L9 | `openace/coordinator/adaptive.py:363` (`ace_retract`), `unload.py:185-220` (`_auto_ace_retract*`), `"motor": "ace"` rows at `measure.py:316, 463, 600, 630`, `qualify.py:165, 178, 411, 639, 785, 881, 954`, `unload.py:173-174, 236` | Method names and worksheet labels. `"ace"` vs `"ext"` is a row label in qualification/unload status. | (ii) |
| L10 | `openace/coordinator/recovery.py:243` | `ident.source == "rfid"` to adopt a tag identity on insert. Semantic (`FilamentIdentity.source`), set by `openace/binding/unit_identity.py:19-21`. | (iii) |
| L11 | `openace/coordinator/*.py` operator messages | About 125 lines contain "ACE" (grep count per file: select 28, unload 26, qualify 22, assist 10, unload_only 10, adaptive 7, edge_feed 7, typed_failure 6, measure 3, recovery 3, load_verification 2, adaptive_flow 2), e.g. `assist.py:104-105` "The ACE is disconnected. Check its USB cable and its power", `unload_only.py:177-188`, `typed_failure.py:96-100`, `select.py:479, 1595`. | (ii) |

### Binding and Klipper extra

| # | Where | What | Class |
|---|---|---|---|
| B1 | `openace/model/topology.py:105`; `openace/binding/status.py:68, 113`; `openace/binding/ui_status.py:169`; `klipper/extras/openace.py:1666, 2779` | A unit-fed head is `feed: "ace"`; head `contents` is `"ace"`. `openace.py:2779` compares against the literal. **Public** (contract README line 33, 117; 11 fixture occurrences). | (ii), public |
| B2 | `klipper/extras/openace.py:1941-1942` | Commands `OPENACE_ACE_RETRACT`, `OPENACE_ACE_FEED`. **Public** command names. | (ii), public |
| B3 | `klipper/extras/openace.py:1937-1940` | Hooks `_OPENACE_ROLLBACK_ASSIST_ON/OFF` called from vendor tip-shape macros. Semi-public (macro authors). | (ii) |
| B4 | `klipper/extras/openace.py:4678-4684` | `cmd_ACE_FEED` reads `reply.response.code` / `.msg`: the ACE protocol reply object, passed through `feed_emptied(on_reply)`. | (i), small |
| B5 | `klipper/extras/openace.py:2135-2136, 2152-2168` | `_DRYER_STATES` maps ACE dryer words (`keeping`, `ptc_error`, `ntc_error`); `dryer_status()` dict keys (`target_c`, `limits.minimum_c`...) are an undeclared shape. | (i), small: the dict shape should be the contract, the word map belongs in the driver |
| B6 | `klipper/extras/openace.py:2138-2141, 4667` | `hasattr(driver, "set_dryer")` / `hasattr(driver, "feed_emptied")`: probing, which the contract forbids (`filament_unit.py:8-9`). | (ii) |
| B7 | `klipper/extras/openace.py:2556-2557` | `OPENACE_FEED_INFO` prints `steps` / `length` / `decoder`. | (iii) diagnostic |
| B8 | `klipper/extras/openace_runtime.py:493-508` | `describe()` publishes `port`, `port_present`, `assist_mode`, `assist_regulation`, `rollback_assist_supported` under `printer.openace.devices.<unit>`; reads `self.driver_config.assist_mode` (an `AceConfig` field). | (i) internally (config reach); the status keys are diagnostics outside the WM+ contract |
| B9 | `klipper/extras/openace.py:1068, 1125-1147, 1719-1720`; `openace/binding/ui_status.py` (`unclaimed_candidates`) | Discovery is USB-only; candidate rows are `{device, generation, usb_serial, usb_path, claimed_by}`. Public in `openace_editor.candidates[]` (README line 119). | (iii) for USB units; additive for others |
| B10 | `klipper/extras/openace.py:1655-1657` | `openace_editor.units.<id>` publishes `generation`, `usb_serial`, `usb_path`. Public (README line 115). | (iii); null for a non-USB unit |
| B11 | `openace/binding/status.py:120` | `printer.openace.units[]`: `generation`, `binding` (`"usb_serial:<sn>"`). | (iii) |
| B12 | `openace/binding/ui_status.py:264` | `"ACE unit %s is not connected"`. | (ii) |
| B13 | Slot count 4 | Defaults only: `types.py:124`, `topology.py:60`, `config_model.py:108, 298`, `state_store.py:98`, `drivers/runtime.py:77`. No `range(4)` or `== 4` in core, binding or extras (grep). Loops use `unit.slots` / `capabilities().slots`. | fine |
| B14 | `openace/binding/unit_identity.py:9-21` | `SpoolTag` to `FilamentIdentity` only when the tag has a stable `tag_id`. Neutral. | (iii) |
| B15 | `klipper/extras/openace.py:1151-1154`; `openace/binding/unit_settings.py:77-83` | `OPENACE_UNIT_ADD` saves only the parameters given. The screen sends `UNIT= USB_SERIAL=` (README line 133), so `generation` is not saved and reads back as `ace2` (R4). **(inference)** adopting an ACE 1 that way registers it as `ace2`, and `resolve_binding(..., generation="ace2")` (`openace_runtime.py:236-237`, `transport/discovery.py:173`) then cannot find its candidate. I found no code that fills generation from the candidate. | (i), and a saved-state default that becomes permanent |

---

## 3. The three candidate units against the interface

### (a) ace2k — ACE 2 as a native Klipper MCU

Fits as is:
- `feed` / `retract` / `stop` / `stop_status` / `stop_obligations` / `begin_emergency_stops`: unchanged.
- Independent lanes: `concurrent_slots=True` is supported by the core (`reservations.py:41-44`). The ACE drivers ship it `False` (`drivers/runtime.py:81`), so the `True` path has no hardware mileage **(inference)**.
- Measured travel: `measures_travel=True` with `Observation` on completion events.
- Runout as an event: `SLOT_REMOVED` (`recovery.py:246`), with `snapshot().slots[n].present` kept current. The core never requires polling; `poll()` can be a no-op and `next_poll_interval()` large.
- `stop_survives_disconnect`: finally declarable as true if the MCU stops on host loss.

Needs care, no signature change:
- "Follow" covering pull and push-back: declare `assist.kind="buffer"`, `rollback=True`, and map both `direction` values to the one mode. The core treats feed and rollback as two separate sessions and refuses to start one while the other's owner exists (`assist.py:225-232`), so it will stop and restart at the unload boundary. Harmless. A later additive `AssistCaps.bidirectional` could skip that; not needed now.
- Jam as an event: there is no unsolicited "jam" event kind. A jam during an owned assist can be reported as `MOTION_FAULT` under the assist's `op_id`; a jam with no owner would have to use the `unexpected_motion` flavour (`recovery.py:217`), whose meaning is different. If jam detection is wanted as a first-class signal, that is one new `EventKind` (additive). Do not add it before the firmware exists.
- `watch_spent_slot`, `feed_emptied`, `read_feed_counters`, assist windows: implement or return `UNSUPPORTED`.

Blocked by registration/transport:
- R6/R7: no serial port and no framing. `UnitRuntime.open` cannot build this driver, and the driver factory has no way to receive the Klipper `printer` object it needs to look up the MCU.
- R2/R3/R4/R5: a registration must carry exactly one USB key.
- R8: identity must come from `DeviceIdentity`, not `UnitIdentity.uid`.
- Naming question: same hardware, different firmware. `generation: ace2k` works if `generation` is read as "driver id" (section 4, item 4).

### (b) Bambu-AMS-like — no measured travel, own sequencing, RFID, hub with a sensor

Fits as is:
- No measured travel: `measures_travel=False`; every distance-dependent path already refuses or takes its bounded path (design doc table, `docs/design/2026-09-28-unit-contract.md:233-240`; ACE 1 exercises this declaration).
- RFID: `SlotSnapshot.tag: SpoolTag` and `identity_from_tag` (`binding/unit_identity.py:9-21`) adopt an identity when the tag has a stable id.
- Dryer, `recovers_errors`, events: as is.

Needs something new (all additive, none before release):
- Native load. The interface has `feed(slot, length_mm, ...)` with a required length and nothing like "load this slot to your outlet". There is no `native_load` capability. The core's load is built from bounded feeds toward the head sensor (`coordinator/edge_feed.py`), so a unit that sequences its own load needs a new capability-gated operation and a core branch that uses it.
- Native unload. `unload_to_park` and `ParkCaps` exist, but the core has no caller and no reader of `position` (section 1). The doc's "native unload-to-park when declared" row is not implemented. This is the larger piece of work for (b), and it is core workflow, not interface.
- Hub sensor. `SlotSnapshot.present` is the only unit-side sensor. A hub sensor has nowhere to go; a later `UnitSnapshot.sensors: Dict[str, Optional[bool]]` would be additive. The core's "hub" logic today is learned clearance from measured travel (`coordinator/adaptive_flow.py`), which this unit cannot use.
- Assist: if the unit follows the extruder by itself with no host command, `assist.kind="none"` and `required_while_loading=False` describe it correctly, and the core then issues no assist at all (`assist.py:211-212`).

Blocked by registration/transport: same as (a), plus whatever its link is (not USB serial with ACE framing).

### (c) BoxTurtle/AFC-like lane — one motor per lane, pre-gate sensor, no buffer assist

Fits as is, with no interface change:
- `feed` / `retract` with `speed_mm_s` (`SpeedCaps`), `stop` (synchronous confirm).
- Pre-gate sensor maps to `SlotSnapshot.present`; insert/remove to `SLOT_INSERTED` / `SLOT_REMOVED`.
- `assist.kind="none"`: `_print_assist` and `_buffer_required` are both false, so no assist is started (`assist.py:31-39, 211-212`); the purge branch at `select.py:1763` is skipped; unload defaults to `pairs` (`unload.py:51`).
- `concurrent_slots=True`, `measures_travel=False` (no encoder in the one-line description), `recovers_errors=False`, `park` unset.
- `holds_filament_when_idle` is derived from `assist.required_while_loading` (`unit_caps.py:39-46`). A geared lane with its motor idle but engaged does hold the filament, yet it needs no assist to load. Those are two facts sharing one flag; the only reader of the "holds" side is the tip-macro hook (`unload.py:678`). For this unit the flag is `False` and the hook is a no-op, which is acceptable. Splitting the flag can wait.

Blocked by registration/transport: R5/R6/R7 again. This driver is made of Klipper objects (a stepper and a switch per lane), so it needs the `printer` handle and has no port, no discovery and no identity (`DeviceIdentity.key` would be the config name).

### Common conclusion

All three are blocked by the same four things, and none of them is in the coordinator: the hard-coded type
tables, the mandatory USB binding, the serial-only `UnitRuntime.open`, and a driver factory that cannot
receive Klipper objects. (a) and (c) need nothing new in `FilamentUnit`. (b) needs new core workflow
(native load/unload), which should be designed against a real device.

---

## 4. Ranked smallest changes

### A. Do before release — public surface, breaking later

**A1. Head feed value `"ace"` becomes a unit-neutral word (suggest `"unit"`).**
What: `heads[].feed` in `openace_ui`, `openace_editor.heads.<id>.feed`, `printer.openace.heads[].feed`,
and `printer.openace.heads[].contents` value `"ace"`.
Files: `openace/model/topology.py:105`, `openace/binding/status.py:68`, `klipper/extras/openace.py:2779`
(literal comparison), contract README lines 33 and 117, 11 fixture occurrences (regenerated by
`tests/contracts/test_ui_status_fixtures.py`), tests.
Size: about 5 code lines plus fixtures. Risk: low in openACE; **requires the WM+ screen to change the same
day**, since it branches on this value. If the owner prefers not to touch WM+ now, the alternative is to
freeze `"ace"` as meaning "fed by a unit" in the README; that costs nothing but is a permanent misnomer.

**A2. `OPENACE_UNIT_ADD` saves `generation` (and `slots`) explicitly.**
What: when adopting by `USB_SERIAL=` / `USB_PATH=` without `GENERATION=`, fill it from the matching
discovery candidate (candidates already carry it, `openace.py:1127`); refuse if no candidate matches and
none was given. Stop relying on "absent means ace2 / 4" for newly written registrations
(`state_store.py:90, 98`). Keep the read-side default for documents already saved.
Files: `klipper/extras/openace.py:1151-1154` (or `binding/unit_settings.py:77-83`), one test.
Size: about 10-15 lines. Risk: low. Why now: every registration saved without the field pins the default
forever, and it appears to make screen adoption of an ACE 1 fail (B15, inference).

**A3. Rename `OPENACE_ACE_RETRACT` / `OPENACE_ACE_FEED` to `OPENACE_UNIT_RETRACT` / `OPENACE_UNIT_FEED`.**
Files: `klipper/extras/openace.py:1941-1942`, the message at `:4631-4700`, README/docs, any WM+
maintenance button that calls them (I did not check the WM+ side). Optionally rename
`Coordinator.ace_retract` (`adaptive.py:363`, `openace.py:4640`) at the same time.
Size: about 10 lines plus docs. Risk: low; coordinate with WM+ if its maintenance screen sends them.
Registering the old names as aliases for one release is cheap if that coordination is awkward.

**A4. Decide and write down what `generation` means; do not rename it.**
What: one sentence in the contract README and the config docs: "`generation` is the unit driver's id;
treat an unknown value as opaque". Today it is public in `[openace_unit] generation`, the saved
`registrations`, `GENERATION=`, `openace_editor.units.<id>.generation`, `candidates[].generation`,
`printer.openace.units[].generation`. New values are additive; a rename later would break all six.
Size: documentation only. Risk: none. (If the owner would rather call it `driver` or `type`, now is the
only cheap moment: about 40 lines across the files in R1-R4, B9-B11 plus fixtures and WM+.)

**A5. Contract README: say which unit fields may be null/absent for a unit that is not on USB.**
What: `openace_editor.units.<id>.usb_serial` / `usb_path` and `candidates[]` are "USB units only; other
unit types may omit them". Documentation only; it lets the screen be written tolerant now.

Explicitly **not** worth changing before release (public, but additive later):
- `usb_serial` / `usb_path` keys, `USB_SERIAL=` / `USB_PATH=` parameters, `units[].binding` string: keep. A new link type adds a key.
- `assist_mode` and its values, `feed_speed`, `retract_speed`, `max_feed_mm`, `stop_survives_disconnect`: keep as ACE-driver settings. A new driver adds its own keys to the flat set.
- `unload_mode: pairs | rollback_assist`: keep. A native unload adds a value.
- `_OPENACE_ROLLBACK_ASSIST_ON/OFF`: keep; a unit without it already no-ops (`unload.py:678-683`).
- Source spelling `ace0:1`: already `<unit id>:<slot>`; nothing ACE-specific but the example.
- `openace_dryer`, `OPENACE_DRY`: neutral.
- Saved `unit_identities {location, adapter, device}`: neutral enough.
- Attention `code` values: neutral. Message texts are not contract (README line 17-18).

### B. Internal refactors that can wait (ranked by value for the first new driver)

**B1. One unit-type registry.** A table keyed by driver id with: driver factory, "needs a port" flag,
framing/port opener, USB ids for discovery, accepted settings and their validation. Replaces the six
hard-coded sites (R1-R4, R6, R13) and the `ace`/`ace2` whitelists. Suggested home: a new small module
under `openace/drivers/` imported only by `openace_runtime.py`; the model layer receives the allowed ids
and a per-type validator instead of literal tuples. Size: about 80-120 lines moved, little new logic.
Risk: medium-low (touches config validation and saved-state validation; well covered by tests).

**B2. Make the USB binding optional per type.** `state_store.py:94-96`, `config_model.py:295-296`,
`unit_settings.py:72-73`, and above all the silent filter at `openace.py:226`. Size: about 20 lines once
B1 exists. Risk: low. Until then at least make `openace.py:226` say why a section was ignored (3 lines).

**B3. Split `UnitRuntime` into "port-bound" and "generic".** `bind()` and the session construction
(`openace_runtime.py:218-302`) move behind the registry's opener; the factory receives a context object
(reactor/clock, marshal, and the Klipper `printer`) instead of positional `session, config, usb_serial,
location_bound`. Host sites that read `rt.candidate.device` / `rt.session` (R10, R11) go through two
methods on the runtime (`endpoint()`, `link_status()`). Size: about 100-150 lines. Risk: medium; this is
reconnect/reopen code, which the project's own rule says needs an independent review before deploy.

**B4. Move `OpenReport` and identity onto the interface.** Put the open report in
`openace/interfaces/types.py` with `ok`, `reason`, `device: DeviceIdentity`; have
`IdentityRecord.observed` use `device.key` instead of `identity.uid` (R8). Size: about 25 lines. Risk: low.

**B5. Declare the dryer and "feed emptied" shapes.** A small `DryerStatus` dataclass (or a documented
dict) with neutral state words produced by the driver, so `_DRYER_STATES` leaves `openace.py:2135`;
`feed_emptied`'s callback receives `OpResult` instead of a protocol reply (B4/B5 in section 2); drop the
two `hasattr` probes (B6). Size: about 40 lines. Risk: low.

**B6. Finish the snapshot cleanup the design doc promised.** Remove `filament_state` / `filament_word` /
`firmware_identified` from `SlotSnapshot` in favour of one optional `detail: str` for refusal text
(`types.py:292-294, 312-321`, `typed_failure.py:129-134`); have `typed_failure.telemetry_values` take a
driver-provided summary string instead of reading `Observation.detail` keys (L7). Size: about 40 lines.
Risk: low; message text changes.

**B7. Wording pass.** "ACE" to "unit" in about 125 core message lines (L11), `assist_mode: buffer is
required` (L1), `ACE 2 buffer-mode support required` (L3), `"ACE unit %s is not connected"` (B12). Note
`retired_warnings` matches exact console texts (README line 26), but both sides of that match come from
openACE, so changing texts is safe. Size: mechanical. Risk: tests that pin message text.

**B8. Extend the guard test to `openace/binding/*.py`** (`tests/interfaces/test_no_private_reach.py:21-22`)
and add a check that nothing outside the registry names a driver id. Size: about 15 lines.

### Where NOT to generalize yet

- No native load/unload operation, no hub-sensor field, no jam event, no `bidirectional` assist flag. Each is additive, and each would be a guess without the device.
- Do not wire `unload_to_park` / `ParkCaps` / `position` into the core now; either leave them declared-but-unused with a note, or delete them until a driver needs them. They are not public.
- Do not abstract discovery. USB sysfs discovery serves both real drivers; a Klipper-native unit has nothing to discover.
- Do not invent a per-driver settings namespace. The flat registration key set extends additively.
- Do not rename `rollback` inside the core or the assist-counter field names (`steps`/`length`/`decoder`); they are capability-gated and not public.
- Do not split `required_while_loading` from "holds filament when idle" until a unit needs them to differ.

---

## 5. Could not determine

- Whether the WM+ screen branches on `feed == "ace"`, sends `OPENACE_ACE_RETRACT/FEED`, or reads anything under `printer.openace.devices.*`. I only read openACE's contract README, not WM+ code. A1 and A3 depend on this.
- B15 end to end: I read `cmd_UNIT_ADD`, the editor's `add`, the store default and `resolve_binding`'s generation filter, and found nothing that fills `generation` from the candidate; I did not run it or trace `_activate_unit_settings` for a late fill.
- Where `UnitCapabilities.experimental` is shown. I found no reader outside drivers.
- Whether `max_feed_s` and `rfid` capability fields have any consumer in tests or tools outside the directories I searched (`openace/`, `klipper/extras/`).
- The reopen path at `klipper/extras/openace.py:4943-4978` with a unit that has no `candidate`; I listed it under R10 without tracing it.
- Whether the `concurrent_slots=True` path has ever run on hardware; the ACE config default is `False` with the comment "until concurrency is verified" (`drivers/runtime.py:81`).
- How the unit-side `on_connection(event)` object is shaped for a non-serial link; it is typed `Any` (`filament_unit.py:83`) and defined by `openace/transport/session.py`, which I did not read in full.
- Any real behaviour of ace2k, a Bambu AMS or a BoxTurtle: section 3 reasons only from the one-line descriptions given.
