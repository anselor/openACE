# Phase 3 source-selection memo: ACE 2 / ACE drivers + ZR-Ultra adapter

Scope: openACE phase 3 per `docs/superpowers/plans/2026-09-15-openace-roadmap.md:70-86` — integrate ACE 2 control first on the user's hardware, then ACE V1 through the same interface; add serial transport; integrate the upstream ACEResearch V1 PTY emulator; normalize device events into the reactor; implement ZR-Ultra printer actions with motion enabled. Read-only research. Sources: openACE repo (`~/src/openACE`, branch `main`) and multiACE checkout (`~/src/multiACE`, GPL-3.0).

**Headline finding:** phase 1 already ported the ACE/ACE2 wire-protocol codecs (`openace/protocol/{common,v1,v2}.py`) directly from multiACE's `ace_protocol*.py`, including openACE-specific correctness fixes (receive-side CRC/end-marker checks, unknown-method rejection). What phase 3 is missing is the **transport/threading layer** (`ace.py`'s reader/writer threads, reactor marshalling, USB discovery-to-stable-identity binding, reconnect/recovery, heartbeat polling) and the **V1 PTY emulator**, which was not found in any local checkout (see §6).

---

## 1. multiACE module/function relevance table

All multiACE paths relative to `~/source/multiACE/multiace/`.

| multiACE path:symbol | What it does | Gen | openACE phase-1 coverage | Recommendation |
|---|---|---|---|---|
| `klipper/extras/ace_protocol_v1.py:20-27` `calc_crc` | V1 payload CRC (custom, not a named standard) | V1 | `openace/protocol/v1.py:29-36` `calc_crc` — byte-identical | DONE (ported phase 1) |
| `ace_protocol_v1.py:55-74` `encode_request` | Frame `FF AA` + len + JSON payload + CRC + `FE`; on CRC-collision, mutates `request['id']` in place and retries up to 10 times | V1 | `openace/protocol/v1.py:44-56` `V1Framing.encode` — ported, but deliberately does **not** mutate the id; raises `CrcCollision` for the caller to reallocate (`v1.py:23-27,50-54`) | DONE, with openACE's collision-handling change carried forward as-is; do not "fix" it back to upstream's in-place mutation — the docstring at `v1.py:1-6,30-32` explains why (id allocation belongs to the transport) |
| `ace_protocol_v1.py:76-105` `decode_frames` | Finds `FF AA`, reads length, extracts payload, **discards received CRC/end-marker without checking them** (`:97-98`), parses JSON | V1 | `openace/protocol/v1.py:58-97` `V1Framing.decode` — ported with the integrity fix: validates `crc_in`/`end` at `v1.py:83` and drops the frame on mismatch | DONE (ported + fixed). Phase 3 transport work must not silently reintroduce upstream's non-validating behavior when wiring this to real serial. |
| `ace_protocol_v1.py:39-53` `discover` (V1) | Scans `/dev/serial/by-path/`, resolves real tty, matches VID `28e9`/PID `018a` via `ace_protocol.py:_read_usb_ids` (sysfs ancestor walk, up to 8 levels, handles CDC-ACM vs USB-serial adapters) | V1 | Not present in openACE (protocol layer is transport-agnostic; `Framing.USB_IDS` at `openace/protocol/v1.py:41` and `v2.py:139` carry the VID:PID tuples but no discovery code) | PORT for phase 3 transport module, adapted: the `_read_usb_ids` sysfs-walk logic is solid and generation-agnostic; the sort-by-discovery-path identity model is NOT sufficient — see §3 |
| `ace_protocol_v2.py:139-164` `_scan_v2_serial_paths`/`discover` | Same sysfs scan for V2; VID `1a86`, PID `55d3`, plus configurable `EXTRA_USB_IDS` | V2 | Not present (see above); `openace/protocol/v2.py:139` has the ids as data | PORT the scan mechanism, REFERENCE the `EXTRA_USB_IDS` escape hatch (useful for USB-serial adapters/hubs with different reported PIDs) |
| `ace_protocol_v2.py:1-517` `AceProtocolV2` framing/codec | V2 binary frame, protobuf-lite payload, CRC-16/MCRF4XX, `_method_to_v2`/`_v2_response_to_v1` | V2 | `openace/protocol/v2.py:1-417` — ported near-verbatim, including the same field-number decode tables (`SLOT_STATES`, `FILAMENT_STATES`, `DRY_STATES` at `v2.py:46-56`) and the `crc16_kermit` name-correction note at `v2.py:58-60` | DONE (ported phase 1). openACE omits multiACE's `raw`, `feed_or_rollback_raw`, `set_fan_raw`, `drying_raw` diagnostic passthroughs (`ace_protocol_v2.py:319-321,338-345,355-361`) — EXCLUDE, consistent with openACE's decision to reject unknown methods rather than downgrade them (`openace/protocol/v2.py:4-6`) |
| `ace.py:2414-2517` `_open_ace` | Opens serial per unit index, spawns reader/writer threads (V2) or a single reader callback (V1), registers Klipper reactor fd/timers, `ACE_OPEN_TIMEOUT=8.0` deadline poll loop | Both | Not present — phase 3 scope | PORT the shape (reactor fd registration for V1's synchronous-ish read path, dedicated OS threads for V2's blocking `serial.read`), REFERENCE the exact timeout constant as a config default |
| `ace.py:2703-2798` `_make_v2_writer_thread_for` / `_make_v2_reader_thread_for` | Worker threads block on `queue.get`/`ser.read`; on any result they call `self.reactor.register_async_callback(...)` and never touch shared state directly | V2 | Not present | PORT this pattern directly — it **is** the reactor-marshalling contract the design spec requires (`docs/superpowers/specs/2026-09-12-openace-design.md:80`: "Serial worker threads ... hand results to the reactor; they never mutate coordinator state or invoke printer actions directly"). See §5. |
| `ace.py:2814` `send_request_to` | Per-unit request dispatch: allocates id, registers a callback keyed by id under `self._cb_locks[idx]`, enqueues to the writer thread (V2) or writes synchronously (V1) | Both | Not present | PORT the callback-correlation pattern; REFERENCE the per-unit `threading.Lock` used to guard the callback map (`ace.py:2540`) since it is the only cross-thread mutable state touched off the reactor |
| `ace.py:4198-4260+` `_make_heartbeat_tick_for` | Reactor timer per unit, `GET_STATUS` poll, diffs slot occupancy for auto-load and RFID-arrival triggers, reschedules `eventtime + 1.0` (both success and failure paths) | Both | Not present (coordinator has no poller yet) | REFERENCE ONLY for openACE's own poller: the diff-driven auto-load hook is explicitly a *policy* multiACE bakes in; the design spec (`design.md:129-131`) makes "automatic loading on insertion" an explicit, non-default policy — do not port the auto-trigger, only the poll-and-diff mechanism and the 1 s interval |
| `ace.py:3119` `_reconnect_or_pause` | On serial failure, marks unit failed, attempts reconnect within the same index using cached device path; falls back to pausing consuming operations | Both | Not present | REFERENCE the failure-classification shape; do NOT port unit re-identification by cached path alone — conflicts with the design's "verified binding, refuse ambiguity" requirement (`design.md:44`) |
| `ace.py:171-268` config options (`ace_device_count`, `feed_speed`, `retract_speed`, `retract_length`, `extra_purge_length`, `swap_retract_length`) | Static + per-unit-section config defaults | Both | Not present as config; openACE's `openace.cfg` model is `[openace_unit ace0]`-shaped (`design.md:301`) | REFERENCE the default values as phase-3 config/test-fixture defaults (see §4); do not port the multi-vs-head wiring-mode config, which openACE's explicit `(head, unit, slot)` wiring model (`design.md:46-58`) already generalizes past |
| `ace.py:227,234,252,256` per-head config loops; `cmd_ACE_SWAP_HEAD` `HEAD=0..3` (`ace.py:7587,7600-7601`) | Hardcodes 4 physical heads | Both | Not applicable — openACE's topology model has no head-count constant (`design.md:44`, "the core does not hardcode that count" re: slot count; same principle applies to heads) | EXCLUDE — four-head assumption, explicitly out of scope per `multiace.md:45` |
| `ace.py:593` onward `cmd_ACE_*` G-code command family (`ACE_LOAD_HEAD`, `ACE_FEED`, `ACE_ENABLE_FEED_ASSIST`, `ACE_START_DRYING`, etc.) | Public Klipper command surface | Both | openACE has its own command surface (`OPENACE_*`, `design.md:96-111,308-322`) | REFERENCE ONLY for behavioral evidence (argument validation, e.g. `cmd_ACE_FEED` at `ace.py:4699-4711` rejects `LENGTH<=0`/`SPEED<=0`); EXCLUDE the command names/surface itself |
| `ace.py:4699-4900` `cmd_ACE_FEED`/`_retract`/`_set_feeding_speed`/`_stop_feeding` | Feed/retract/assist operational bodies: length-then-dwell pattern (`dwell(delay=(length/speed)+0.1)` at `:4749`), V2 pre-stop-FA-before-unwind ordering (`:4726-4738`) | Both | Coordinator has the state machine (`openace/coordinator/select.py`) but no driver body yet | REFERENCE the pre-stop-before-unwind ordering as a hardware-proven sequencing constraint for the V2 driver; do NOT port the `dwell()`-based completion detection — it is a host-side timer racing the device, which the design spec explicitly forbids as sole evidence of motion completion (`design.md:82-90`: "A reported bounded-move completion does not by itself prove filament reached the head") |
| `ace.py:1548-1591` `get_retract_length`/`get_feed_speed`/`get_retract_speed` | Per-unit/per-section override resolution with global fallback | Both | Not present | REFERENCE the override-precedence pattern; PORT-adapt as phase-3 config defaults, not as a runtime override chain (openACE's config model already has per-unit sections) |
| `klipper/extras/filament_feed_ace.py`, `filament_switch_sensor_ace.py`, `kinematics/extruder_ace.py` | Patches/replaces stock Klipper filament-feed, switch-sensor, and extruder modules for U1 | Both | N/A | EXCLUDE — openACE is explicitly additive; U1 patching is not reused (`design.md:352`: "openACE never replaces vendor modules"; user decision Q21 per that line) |
| `install_multiace.sh`, mode-switch scripts, `/home/lava` paths | U1-specific installer | N/A | Covered by openACE's own `install/install.sh` profile system (`design.md:371-384`) | EXCLUDE |
| `web/backend/*`, `web/frontend/*`, `tools/post_process_virtual_toolheads.py`, `preflight_core.py` | Web UI, FastAPI backend, slicer-output rewriting | N/A | Explicitly out of scope (`docs/research/protocol-comparison.md` C1-C3 analysis; openACE avoids file rewriting) | EXCLUDE |
| `ace_bg_swap.py`, `ace_tipform.py` | Experimental background swap; tip-forming macros | Both | Out of phase-3 scope (background swap deferred per `multiace.md:82,116`) | EXCLUDE for phase 3; `ace_tipform.py` sequencing may be REFERENCE material for the ZR-Ultra `unload_prep` adapter body later, not phase 3's motion-acceptance stage |

---

## 2. ACE 2 control vocabulary

All from `ace_protocol_v2.py` (multiACE) cross-checked against `openace/protocol/v2.py` (openACE, phase 1 — already implements all of these except the four `_raw` diagnostics).

| Method | Params | Response fields (decoded) | multiACE source | openACE v2.py status |
|---|---|---|---|---|
| `discover_device` | none | `uid1,uid2,uid3` | `ace_protocol_v2.py:390-396` (equiv. decode in `_v2_response_to_v1`) | Encoded/decoded — `v2.py:201-202,291-296` |
| `assign_device_id` | `uid1,uid2,uid3,device_id` | ack | `:279-284` (openACE numbering) | `v2.py:279-284` |
| `get_info` | none | `model,firmware,boot_version` | decode ~`:397-404` | `v2.py:197-198,297-304` |
| `get_status` | none | full status (slots[], dryer_status, temp, humidity, enable_rfid, feed_assist_count, cont_assist_time) | decode `_decode_status` region | `v2.py:199-200,305-306,364-417` |
| `feed_filament` | `index,length,speed` | ack | `FEED_OR_ROLLBACK`, mode=FEED | `v2.py:213-219` |
| `unwind_filament` | `index,length,speed` | ack | mode=ROLLBACK | `v2.py:220-226` |
| `start_feed_assist` | `index,speed` | ack | mode=ASSIST, fixed `length=0` | `v2.py:203-209` |
| `stop_feed_assist` | `index` | ack | `STOP_FEED_OR_ROLLBACK` | `v2.py:210-212` |
| `stop_feed_filament` | `index` | ack | same cmd as stop-assist (device doesn't distinguish) | `v2.py:227-229` |
| `update_feeding_speed` | `index,speed` | ack | `UPDATE_SPEED` | `v2.py:230-233` |
| `get_filament_info` / `filament_identify` | `index` | `index,sku,type,brand,color[3],rfid` | decode ~`:410-425` | `v2.py:234-236,259-262,316-337` |
| `drying` | `temp,duration` | ack | `DRYING`, `auto_roll`/flag=true | `v2.py:237-241` |
| `drying_stop` | none | ack | `DRYING` with temp=0,duration=0 | `v2.py:242-243` |
| `set_dry_temp` | `temp` | ack | `SET_DRY_TEMP` | `v2.py:267-269` |
| `set_fan_speed` | `speed` | ack | `SET_FAN` | `v2.py:244-248` |
| `set_valve` | `v1,v2` (bool) | ack | `SET_VALVE` | `v2.py:270-273` |
| `set_feed_check` | `check_length,error_length` (default 254) | ack | `SET_FEED_CHECK` | `v2.py:274-278` |
| `set_rfid_enable` | `index,enable` | ack | `SET_RFID_ENABLE` | `v2.py:255-258` |
| `rfid_test` | `enable` | ack | `RFID_TEST` | `v2.py:263-266` |
| `get_temp` | none | `box1_temp,box2_temp,ptc1_temp,ptc2_temp,env_temp,env_humidity` | decode | `v2.py:249-250,307-315` |
| `get_feed_info` | none | `feed_info[]` (`steps,length,decoder` per slot) | decode | `v2.py:251-252,338-351` |
| `get_key_state` | none | raw field map | decode | `v2.py:253-254,352-356` |
| `raw` / `feed_or_rollback_raw` / `set_fan_raw` / `drying_raw` | passthrough cmd id / hex payload | ack | `ace_protocol_v2.py:319-321,338-345,355-361` | **Not implemented** — openACE rejects unknown methods with `ProtocolError` instead (`v2.py:285`, docstring `v2.py:4-6`). If phase-3 driver work needs raw diagnostics for hardware bring-up, add them explicitly rather than falling back silently. |

Status enums (`WORK_STATES`, `SLOT_STATES`, `FILAMENT_STATES`, `DRY_STATES`) and the `crc16_kermit` implementation are identical between the two repos (openACE `v2.py:46-66` vs multiACE `ace_protocol_v2.py:41-56` region) — confirmed hardware-proven bit values, not to be "corrected" despite the misleading name (openACE's own comment at `v2.py:58-60` flags this).

**Unmapped in phase 1, needed for phase 3 driver bodies:** none at the codec level — the codec is complete. What's needed is the *driver* (`openace/drivers/`, not yet created) that turns `FilamentUnit.feed/retract/stop/assist` calls into these `Request`s and turns `Response`/status polls into `Event`/`UnitSnapshot` objects per `openace/interfaces/filament_unit.py:7-16` and `openace/interfaces/types.py`.

---

## 3. USB identification

multiACE's identification is **topology/VID:PID based, not per-device-serial based**, and does not persist identity across reconnects beyond OS-level `/dev/serial/by-path` naming:

- `ace_protocol.py:_read_usb_ids` (in the local checkout, `klipper/extras/ace_protocol.py:8-33`) walks up to 8 sysfs ancestor levels from `/sys/class/tty/<dev>/device` looking for `idVendor`/`idProduct` files — handles both CDC-ACM (`ttyACM`, one level up) and USB-serial adapters like CH340/FTDI/CP210x (`ttyUSB`, two levels up, per the docstring at `:9-15`).
- `AceProtocolV1.discover` (`ace_protocol_v1.py:39-53`) and `AceProtocolV2._scan_v2_serial_paths`/`discover` (`ace_protocol_v2.py:139-158`) both enumerate `/dev/serial/by-path/*`, resolve the real tty, and keep only entries matching VID `28e9:018a` (V1) or VID `1a86` with PID `55d3` or an `EXTRA_USB_IDS` entry (V2).
- `ace.py:_scan_ace_devices` (`ace.py:806-829`) aggregates both protocol classes' `discover()` results, tags each path with its protocol class, and **sorts by `_ace_path_sort_key`** — i.e., unit index (`idx`) is derived from sorted discovery-path order, not from any device-reported serial number, UID, or persistent identifier.
- `discover_device` (V2 `Cmd.DISCOVER_DEVICE`) returns `uid1,uid2,uid3` (`ace_protocol_v2.py` decode region, mirrored at openACE `v2.py:291-296`) and `assign_device_id` can program a `device_id` onto the unit — but grep across `ace.py` found **no code that stores or compares a discovered `uid1/uid2/uid3` to re-identify a specific physical unit across reconnects or re-plugs**. The UID/assign-id commands exist in the protocol but multiACE does not use them for stable identity.
- No use of `/dev/serial/by-id/` (which typically carries a USB serial number when the device reports one) was found anywhere in `ace.py` or the protocol files.

**Evidence kept across reconnects:** none beyond `ace_devices.sort(key=self._ace_path_sort_key)` (`ace.py:823`) re-running the same scan-and-sort on every `_open_ace`/reconnect attempt (`ace.py:2414` onward) — i.e., identity is re-derived from USB topology each time, which is exactly the gap the design spec calls out: *"Connection ordering and device indexes are derived from discovered serial paths and caches. openACE needs stable configured unit identity across disconnect/reconnect and USB topology changes"* (`docs/research/multiace.md:39`) and *"openACE verifies the binding at connect time and refuses to assign an ambiguously identified device rather than guessing"* (`docs/superpowers/specs/2026-09-12-openace-design.md:44`).

**Recommendation:** PORT the sysfs VID:PID walk (`_read_usb_ids`) as the low-level discovery primitive; do not port the sort-by-path identity model. Phase 3 should bind each configured `openace_unit` to either a USB serial number (if the ACE firmware exposes one via descriptor — needs hardware verification, since `discover_device`'s `uid1/2/3` may be that value, unverified) or a stable sysfs/by-id path, and refuse to start if a configured unit's binding is ambiguous or missing, per `design.md:44`.

---

## 4. Timings and limits (phase-3 config defaults / test fixtures)

| Constant | Value | Source | Notes |
|---|---|---|---|
| `ACE_OPEN_TIMEOUT` | 8.0 s | `ace.py:96` | Deadline for the open-worker thread to report ready (`ace.py:2503-2516`) |
| V2 serial `timeout` (read) | 0.1 s | `ace_protocol_v2.py:136` `SERIAL_KWARGS` | Non-blocking-ish poll granularity for `pyserial` |
| V1 serial `timeout`/`write_timeout` | 0 (non-blocking) | `ace_protocol_v1.py:32-37` `SERIAL_KWARGS`; also `rtscts: True`, `exclusive: True` | V1 relies on RTS/CTS flow control and exclusive port access |
| V1 default baud | 115200 | `ace_protocol_v1.py:31`; matches `openace/protocol/v1.py:42` | |
| V2 default baud | 230400 | `ace_protocol_v2.py:133` (implied `DEFAULT_BAUD`); matches `openace/protocol/v2.py:140` | |
| Heartbeat/status-poll interval | 1.0 s (both success and error paths reschedule `eventtime + 1.0`) | `ace.py:4198-4260` region (`_make_heartbeat_tick_for`) | Design spec allows polling or notification (`design.md:78`); 1 s is a reasonable default poll cadence to carry forward as config default, not a hardcoded constant |
| `feed_speed` (config default) | 50 (mm/s, integer) | `ace.py:179` `config.getint('feed_speed', 50)` | |
| `retract_speed` (config default) | 50 | `ace.py:180` | |
| `retract_length` (config default) | 100 mm | `ace.py:181` | |
| `extra_purge_length` | 0 mm (0-200 range) | `ace.py:189` | |
| `swap_retract_length` | 0 mm (0-2000 range) | `ace.py:195` | |
| `feed_filament`/`start_feed_assist` default speed (protocol layer) | `speed=10` for assist, `speed=50` for feed/unwind if unspecified in params | `ace_protocol_v2.py` `_method_to_v2` (mirrored in openACE `v2.py:206,217,223`) | Protocol-layer fallback, distinct from the G-code command default above |
| `ace_device_count` | 1 (min 1, max 8) | `ace.py:171` | Transport/unit count ceiling; separate from the "4 heads" constant (see §1) |
| `V1_FA_REARM_MIN_INTERVAL` | 10.0 s | `ace.py:118` | Minimum interval between V1 feed-assist rearm attempts |
| `V1_FA_CONFIRM_TICKS` | 2 | `ace.py:117` | Ticks of confirmation before trusting V1 feed-assist state |
| `FA_STICK_CONFIRM_TIME` | 8.0 s | `ace.py:116` | Time to confirm a stuck feed-assist condition |
| `FA_REARM_MAX_FAILS` | 5 | `ace.py:115` | Max rearm failures before giving up |
| `FA_ASSIST_VERIFY_MARGIN` | 1.5 (multiplier) | `ace.py:97` | Margin used when verifying feed-assist engagement |
| `FA_EXTRUDE_IDLE_GRACE` | 2.0 s | `ace.py:99` | Grace period for extrude-idle detection around feed assist |
| `WAIT_ACE_FEEDING_MAX` | 4 (iterations, units unclear w/o more context) | `ace.py:91` | Upper bound while waiting for ACE feeding state |
| `PICK_GATE_ACE_PUSH_RETRIES` / `_RETRY_DELAY` | 3 / 1.0 s | `ace.py:110-111` | Retry policy for the gate-push step of swap/load sequencing |
| `V2_FEED_LOG_INTERVAL` | 2.0 s | `ace.py:80` | Telemetry log cadence, not a control timing |
| Generic operation wait deadlines (ad hoc) | 1.0 s (`ace.py:1745`), 300 s (`ace.py:6318,6824`), 3.0 s (`ace.py:7065`) | scattered `deadline = self.reactor.monotonic() + N` sites | These are per-call-site timeouts, not named constants — treat as REFERENCE, not directly portable defaults; each needs re-derivation against openACE's own bounded-operation contract (`design.md:86-90`: "Every feed/retract has a travel bound and deadline") |

These values are multiACE's operational defaults for the U1/ACE combination it targets; treat them as a *starting point* for phase-3 config defaults and test fixtures, not as hardware-verified constants for the user's actual ACE 2 unit and cabling — the design spec's "verify on hardware" discipline applies (`design.md:334`).

---

## 5. Threading model vs openACE's reactor-marshalling contract

multiACE's V2 path (the ACE 2 case, phase 3's first target) uses two dedicated OS threads per unit:

- **Writer** (`ace.py:_make_v2_writer_thread_for`, region `2703-2743`): blocks on `queue.get(timeout=0.5)` for outgoing `Request`s, calls `protocol.encode_request(...)`, writes to the blocking `pyserial` handle. On error, sets a per-unit failure flag and schedules reconnect via `self.reactor.register_async_callback(...)` — it does **not** touch coordinator/status state itself.
- **Reader** (`_make_v2_reader_thread_for`, region `2743-2798`): blocks on `ser.read(256)`, accumulates into a per-unit buffer, calls `protocol.decode_frames(buf)`, and for each decoded response looks up the pending callback under `self._cb_locks[idx]` (a `threading.Lock`, `ace.py:2540`) and — critically — **dispatches the callback itself via `self.reactor.register_async_callback(lambda et, c=cb, r=ret: c(self=self, response=r))`** rather than invoking it directly on the worker thread (`ace.py:2761-2771`).
- The only state touched *off* the reactor thread is: the per-unit `Lock`-guarded callback map (read/pop only, `ace.py:2540,2761-2765`), the writer `queue.Queue` (thread-safe by construction), and a per-unit `_serial_failed_per_ace` flag (a plain dict write — a benign race the design would need to either accept as append-only/idempotent or move behind the same lock).
- V1's path is simpler: no dedicated reader thread — polling happens via a reactor-registered fd callback `_make_reader_cb_for` (`ace.py:2675-2703`) that runs `ser.read()` directly on the reactor thread when `ser.in_waiting` is set, and calls `_process_data_for` synchronously. This is the pattern to prefer wherever the OS layer permits non-blocking reads (V1's `SERIAL_KWARGS` sets `timeout=0`, i.e. non-blocking, `ace_protocol_v1.py:32-37`), since it avoids a worker thread entirely.
- Explicit code comment confirming the intended contract: `ace.py:3123-3126` — *"reactor thread: the V2 threads marshal it via register_async_callback, the V1 reader (on the reactor thread) schedules it the same way, and the fds and is not thread-safe, so it must only run on the reactor."*

**Match to openACE's contract:** this lines up closely with `design.md:80` — *"Serial worker threads, if required by an upstream driver, hand results to the reactor; they never mutate coordinator state or invoke printer actions directly."* The V2 reader/writer pattern (marshal via `register_async_callback`, no direct state mutation) is directly PORTable as the shape of `openace_ace.py`'s (per `design.md:33`) worker-thread boundary. The V1 synchronous-reactor-fd pattern is preferable where feasible and should be the default; fall back to worker threads only where the driver truly requires blocking I/O (as V2's larger, timing-sensitive frames apparently do in multiACE's design).

**Gaps to close, not present in multiACE:** the design spec additionally requires "results from a cancelled operation or an earlier connection session cannot complete a later operation" (`design.md:82`) — multiACE's session-recovery on reconnect is checked in `_reconnect_or_pause` (`ace.py:3119`) but does not appear to carry a per-connection *session id* that stale in-flight callbacks are checked against before completing (openACE's own `tests/emulator/unit_sim.py:105,120-121,132-133` already builds this session-check into its fake, which the real V2 driver must replicate: `_done`/`_fault` check `session != self._session`).

---

## 6. V1 PTY emulator

**Not found locally.** No directory matching `ACEResearch`, `aceresearch`, or containing a PTY-based ACE emulator was located under `~/source` (checked all top-level directories and did a repo-wide `find`/`grep` for emulator/PTY-related file names). multiACE's own tree contains no PTY emulator either — only `tools/multiace_v2d.py`, described in `docs/research/multiace.md:31` as "a serial/Unix-socket bridge," not an emulator, and not confirmed present in the current local checkout's tracked tree by this pass (not independently re-verified this session; treat as unconfirmed).

The roadmap (`docs/superpowers/plans/2026-09-15-openace-roadmap.md:70,72`) assumes "the upstream ACEResearch V1 PTY emulator" will be integrated in phase 3 and that phase-3 work must "document stateful extensions and separate V2 transport simulation from the V1 baseline" — this presumes the emulator will be fetched (from `github.com/printers-for-people/ACEResearch`, credited at `docs/research/multiace.md:15`) as a new external source, not one already vendored locally. **This is a blocker to flag to the team lead**: phase 3 cannot "integrate" a local emulator that isn't present; either it needs to be fetched from upstream (license/provenance review needed, same as multiACE) or a PTY emulator needs to be built from scratch against the phase-1 protocol codecs.

**What openACE already has instead:** `tests/emulator/unit_sim.py` is an **in-process** (no serial, no PTY) `FilamentUnit` simulator used for coordinator contract tests (`tests/coordinator/`, per `design.md:396`) — it implements insert/remove/fault/disconnect/reconnect controls, a fake clock-driven feed/retract completion model, and session-based stale-callback rejection (`unit_sim.py:14-143`, esp. `:105,120-137`). This is **stateful** by construction (tracks per-slot presence, motion, faults, and a monotonically incrementing session on reconnect) — a step beyond "static responses."

**What a V2 simulation needs beyond a V1 PTY emulator (once one exists):**
1. A wire-level PTY or virtual-serial endpoint speaking the **binary/protobuf-lite V2 framing** (`openace/protocol/v2.py`), not V1's JSON framing — an ACEResearch V1 emulator, being V1-only, provides no direct precedent for V2's frame shape, CRC-16/MCRF4XX, or field-numbered payload decode.
2. Stateful slot/status responses to `GET_STATUS`/`GET_FEED_INFO`/`GET_TEMP` that evolve under `FEED_OR_ROLLBACK`/`STOP_FEED_OR_ROLLBACK` motion commands, mirroring `SLOT_STATES`/`FILAMENT_STATES`/`DRY_STATES` transitions (`openace/protocol/v2.py:46-56`), including the busy/motion-state aggregation multiACE and openACE both derive at `_decode_status` (`v2.py:404-406`).
3. Fault injection hooks equivalent to `unit_sim.py`'s `set_fault`/`disconnect`/`reconnect`, but exercised over the actual serial/PTY boundary so the phase-3 exit check "virtual-serial request/response and fault tests, with isolated PTY endpoints and deterministic teardown" (`roadmap.md:74`) is met at the transport layer, not just in-process.
4. A session/connection-id concept at the transport boundary (distinct from the protocol's `seq`/request-id) so reconnect tests can verify stale responses from a prior PTY session are discarded — matching `design.md:82` and `unit_sim.py`'s existing `_session` field.

---

## 7. License and provenance line to carry into ported files

multiACE is GPL-3.0 (top-level and `multiace/` license files per `docs/research/multiace.md:18`; confirmed present at `~/source/multiACE/LICENSE`). Declared lineage per the multiACE README and `docs/research/multiace.md:9-16`: **SnapACE** (U1 integration ancestor) → **DuckACE** (utkabobr; original Klipper ACE Pro driver, also documents the original USB connection) and **ACEResearch** (printers-for-people; original ACE protocol research and emulator sources) for ACE Pro/V1 research, and **hakimio**'s ACE 2 firmware-updater gist for ACE 2/V2 support. This is declared provenance, not a verified line-by-line ancestry for every function (`multiace.md:9`).

openACE's existing phase-1 ported files already carry the correct attribution pattern — use it as the template for phase-3 additions:

- `openace/protocol/v1.py:1-6`: *"Ported from multiACE `multiace/klipper/extras/ace_protocol_v1.py` (GPL-3.0), itself derived from DuckACE (utkabobr) and ACEResearch (printers-for-people). openACE change: received frames are CRC- and end-marker-checked before parsing."*
- `openace/protocol/v2.py:1-6`: *"Ported from multiACE `multiace/klipper/extras/ace_protocol_v2.py` (GPL-3.0); ACE 2 protocol work credited to hakimio. openACE changes: unknown methods raise ProtocolError instead of being downgraded to GET_STATUS; API renamed to the Framing base class; raw diagnostic methods omitted."*

Any phase-3 file that ports or closely adapts multiACE transport/threading code (`ace.py`) should carry an equivalent header: source file:line range in multiACE, GPL-3.0 note, upstream lineage (SnapACE/DuckACE/ACEResearch/hakimio as applicable to the specific code being ported), and an explicit list of openACE's behavioral changes — per `docs/research/multiace.md:18`: "Preserve source attribution and license notices when selecting reusable files." **A final openACE license choice has not been made** (`multiace.md:18`) — GPL-3.0 provenance in ported files constrains that choice; flag to the team lead/user if it hasn't been resolved before phase-3 code lands.

---

## Open items for the team lead

1. **No local ACEResearch/V1-PTY-emulator checkout exists** — the roadmap's phase-3 plan assumes one is available to "integrate." Needs a decision: fetch from upstream, or build a new PTY emulator from scratch against `openace/protocol/v1.py`/`v2.py` (the latter has no upstream PTY precedent at all — see §6).
2. **USB stable-identity gap**: multiACE has no verified per-unit stable identity across reconnects (§3). Phase 3's driver/transport module cannot port this piece; it must be designed against the design spec's "verified binding, refuse ambiguity" requirement using either a firmware-reported UID (via `discover_device`, unverified whether it's stable per-unit) or `/dev/serial/by-id` (not used by multiACE at all, would need independent verification that the ACE 2 exposes a serial number).
3. **openACE license choice still open** (carried over from `multiace.md`) — relevant now that phase 3 will port GPL-3.0 transport code, not just protocol codecs.

## 8. Corrections from partner review (Codex, 2026-09-16) — these override the sections above where they differ

1. **The V1 emulator is available upstream**: ACEResearch commit `d7145cf57ede717a8d92506ea8acc05371e99e26`, `emulator/main.py` (PTY, fixed status replies, endpoint `$XDG_RUNTIME_DIR/KobraACESimulator`, has watchdog/restart behaviour). Pinning it is a procurement task, not a blocker. A V2 emulator must be a separate implementation; reusing our own codec is not independent protocol validation.
2. **multiACE's thread pattern is reference architecture, not portable transport**: unbounded queues, shared callback/protocol state, worker-side failure-flag mutation. Binary framing does not by itself require blocking threads. Any design must give bounded writes/queues, deterministic teardown, reactor-owned operation state and session-checked delivery.
3. **Read-only bring-up excludes upstream initialization writes**: multiACE `_open_ace` sends `set_feed_check` immediately after opening a V2 unit; openACE's identification/status tier must not.
4. **Identity has three concepts**: physical ACE identity, USB adapter identity (the modified cable may be what a USB serial identifies), configured port location. The approved explicit `usb_path` fallback stays, with its location-bound limitation documented; discovery order is never a fallback; firmware UID stability must be verified on hardware.
5. **Correlation contract**: V2 masks request ids to 16 bits — wraparound, outstanding-id collisions, late replies after timeout, reconnect/session invalidation and response-command matching must all be specified and tested; V1 keeps transport-owned fresh-id retry on `CrcCollision`.
6. **Evidence corrections**: V1's CRC is CRC-16/MCRF4XX (check value 0x6F91 for "123456789"); upstream pre-stop-before-unwind is evidence of upstream sequencing only. Timings and completion assumptions stay pending hardware qualification.
7. **Pinned sources**: multiACE local HEAD `c4365cb4d5a20a8f058df016f8eb1b6925604eb3`; `multiace/tools/multiace_v2d.py` exists (serial/socket bridge). Cite revision-qualified references.
8. **License is decided**: GPL-3.0-or-later (pyproject; LICENSE added at e05c980). Provenance work reconciles per-file notices with actual grants; ACEResearch is CC0 with a separately identified bundled mjson exception.
