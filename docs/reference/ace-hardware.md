# ACE Pro and ACE 2 Pro: modes, sensors, readings and what they mean

**Status: draft for Codex cross-review, 2026-09-29.** This merges:

- [ace-hardware-observed.md](ace-hardware-observed.md) (Codex): what openACE's code implements and
  what we have observed on our hardware. That file keeps the full observation table and code line
  references; this one does not duplicate them.
- External reverse-engineering sources (Claude): per-claim cited notes in
  [ace-v1-external-sources.md](../research/ace-v1-external-sources.md) and
  [ace2-external-sources.md](../research/ace2-external-sources.md). Their `acesrc/raw/` paths refer
  to raw downloads of the public sources, which are not vendored here.

It exists so that recovery design ([recovery tracks](../design/2026-09-29-recovery-tracks/00-README.md))
rests on what each reading actually means, not on what its name suggests.

## Evidence labels and source reliability

| Label | Meaning |
|---|---|
| **OBS-US** | Observed on our hardware (ZR-Ultra with ACE 2 Pro V1.1.31). Record in ace-hardware-observed.md §6 or the named memory/log |
| **FW** | From disassembly of ACE 2 firmware V1.1.31 (Simon-CR). Addresses are cited in that repo |
| **DOC** | Asserted by a project's documentation, without its own disassembly trace |
| **CODE** | Inferred from a third-party host driver |
| **OBS-EXT** | Hardware observation reported by another project |
| **OURS** | openACE's implementation choice or assumption (not hardware evidence) |
| **?** | Unresolved: sources conflict, or nobody has established it |

Source hierarchy, where sources conflict:

1. **ACE 2:** [Simon-CR/ace2-pro-firmware-research](https://github.com/Simon-CR/ace2-pro-firmware-research)
   (local clone `~/source/ace2-pro-firmware-research`). It is disassembly of V1.1.31, with dated
   self-corrections, and is the preferred version-specific analysis, not independently verified ground truth. Its own chapters conflict in places (§9). (amended: Codex review)
2. **ACE 2:** hakimio's [protocol gist](https://gist.github.com/hakimio/551915aa02b7e248721bed672ad46e0b)
   (schema and shell) and
   [firmware-behaviour gist](https://gist.github.com/hakimio/4916ff69add458fdc51aeea76f21efb9). The
   behaviour gist is superseded by Simon-CR where they conflict.
3. **ACE 2:** [multiACE](https://github.com/decay71/multiACE), a third-party production driver whose
   comments record field observations.
4. **ACE Pro (v1):** one canonical `PROTOCOL.md`. It originates in
   [ACEResearch](https://github.com/printers-for-people/ACEResearch) and is copied verbatim into
   ACEPRO, ACEPROK1Max and ValgACE, so it is **one** source, not four. Its author says it is
   untested. Driver evidence comes from
   [Kobra-S1/ACEPRO](https://github.com/Kobra-S1/ACEPRO) (most detailed), DuckACE, BunnyACE, ValgACE
   and multiACE.

A research caution: a web-page summariser invented ACE 2 details that are not in hakimio's raw gist.
Every ACE 2 claim below was checked against raw source text. Claims found only in a rendered summary
were dropped or marked **?**.

---

## 1. What matters for openACE (read this first)

These findings change openACE design or code. Each is detailed in the section named.

| # | Finding | Evidence | Consequence for openACE |
|---|---|---|---|
| A1 | **An insertion can start autonomous ACE 2 preload when its state/reader gates permit it.** (amended: Codex review) It can feed up to 750 mm (printer status 0) or run about 60 s of motion (RFID-read failure case). No host command is involved. | FW chapter 08 §2; long-motion incident is OBS-EXT plus causal inference | A reseat during a pause can drive filament toward the merger by itself. Track 4 (reseat during repair) must treat insertion as possible unattributed motion, and invalidate the reseated source’s position/grip plus shared-merger clearance; widen source-position invalidation only when motion scope is unknown (00-evidence §3). openACE has no `SET_PRINTER_STATUS` sender or ACE 2 codec mapping (OURS). **This does not establish status 0:** chapter 07 §2 places the printer-status byte in persistent settings, so a previous host may have set it. The 750 mm/no-datum branch is conditional on status 0, not a proven bound on our unit. (amended: Codex review) |
| A2 | **openACE's `drying` request hardcodes `auto_roll = true`.** With it set, the ACE rolls back every active slot 5 mm about every 4 minutes during drying, without checking whether a lane is threaded to a head. | FW §9; OURS (ace-hardware-observed §2) | The ACE 2 codec encodes `pb_bool(3, True)` in `openace/protocol/v2.py:255–259`. No current production caller sends `drying`; this is a latent codec hazard, not evidence that openACE currently starts automatic rolling. Change the encoding before exposing drying. The reversing source explicitly names ACEPRO as setting false; do not equate that third-party driver with the stock Anycubic host. (amended: Codex review) |
| A3 | **The ACE's slip check (`SET_FEED_CHECK`) is bypassed during rollback and both assist modes.** It applies only to commanded feed (mode 0) and preload. | FW §4 | The encoder-disagreement protection is unavailable in those modes; buffer-limit/error and motor-stall mechanisms are separate. Host recovery must not assume that firmware detects a filament jam. (amended: Codex review) |
| A4 | **Error codes 130 (rollback), 133 (stuck) and 134 (tangled) never reach the host on V1.1.31.** Reachable slot errors are 129, 131, 132 and 135. | FW §4 | Do not expect those codes as distinct diagnoses on V1.1.31. Keep defensive fault handling if they arrive; that would contradict the analysis, not justify ignoring the fault. (amended: Codex review) |
| A5 | **The four per-slot EMPTY switches are stubbed to 0 in firmware.** Slot emptiness comes from the INSERT channel and identification state. | FW §5 | There is no usable independent EMPTY-channel reading on this firmware. The reported filament state also involves identification/settings logic; it is not a raw INSERT edge. See §8. (amended: Codex review) |
| A6 | **Assist modes ignore the requested length and speed** (unbounded, fixed 50 mm/s). The normal regulating stop is a buffer switch. A free strand can feed continuously, but “forever” conflicts with the same source’s 4000 ms/error paths; neither a universal time bound nor infinite duration is established. (amended: Codex review) | FW §3 | Matches our runaway incident and catalogue M16. An assist has no host-enforced distance bound, so its travel is unbounded by construction (recovery-tracks 00 §4.1). |
| A7 | **`ready` does not mean assist is off.** An armed assist toggles between `assisting` and `ready` with toolhead pull. | FW+OBS-EXT §3 | Already OURS (assist ownership is tracked host-side). Never infer disarm from `ready`. |
| A8 | **`ASSIST_ERROR` fires about 1 s after the toolhead stops pulling while the ACE pushes** (buffer double-assert). A separate 4000 ms path is described; its free-strand interpretation and “no movement” wording conflict across chapters. Do not rely on it as a qualified motion limit. (amended: Codex review) | FW, OBS-EXT §3 | Explains the OFF-hook fix (OBS-US): end assist promptly when pulling stops. |
| A9 | **STOP clears almost nothing, and has a 200 ms setup race.** An error state is cleared only by starting a new operation (or a power cycle). | FW §6 | Matches OURS: a delayed duplicate stop at 0.3 s, quiet-sample confirmation, and a 1 mm rollback error clear. There is no dedicated clear-error command. |
| A10 | **`GET_SENSOR_STATE` (cmd 73) exposes per-slot buffer switches** (`BUF_RST`, `BUF_BACK`) and a shared `CHN_BUF_FEED`. openACE’s codec can decode raw numbered fields, but the production driver does not poll this command. It does not decode named buffer inputs. (amended: Codex review) | FW, DOC §5 | A candidate source of buffer-tension evidence (e.g. "assist is compressing", "strand taut"). It needs a qualification experiment before any recovery relies on it. |
| A11 | **`SET_SLOT_STATUS` and `SET_MATERIAL_NAME` erase flash on every call**, even when the value is unchanged. There is no wear levelling. | FW §9 | openACE must never call them in a per-swap path. It does not today (OURS). |
| A12 | **`DRY_CMD` (75) disarms the dryer's thermal-runaway protection.** `MOTOR_TEST` (77) drives motors with no interlock, even in error states. | FW §9 | Never expose either. openACE does not today. |
| A13 | **No usable dedicated ACE Pro (v1) jam/tangle fault is established by the surveyed sources.** Absence of every possible slot-error state is not proven. (amended: Codex review) A blocked assist keeps pumping with `status: ready`; only `cont_assist_time` grows. | DOC, OBS-EXT §3.2 | Any v1 recovery must rely on host evidence only. The v1 profile stays experimental. |

---

## 2. Transport

| | ACE Pro (v1) | ACE 2 Pro |
|---|---|---|
| Link | USB-CDC, opened at 115200 by every driver (nominal for CDC). USB ID `28e9:018a` (CODE, single source) | CH343 USB-UART, 230400 8N1. USB ID `1a86:55d3` (OURS) |
| Frame | `FF AA`, u16 LE length, JSON, u16 LE CRC, `FE` | `FF AA`, flags (0x00 request / 0x80 response), 2 bytes, cmd, len, protobuf (package `ace_com`), CRC, `FE` |
| CRC | CRC-16/MCRF4XX (reflected 0x8408, init 0xFFFF). Several projects call it "Kermit"; OURS verified the check value 0x6F91 | Same algorithm |
| Framing hazards | Frames over 1024 bytes freeze the unit unrecoverably (DOC). A CRC equal to 0xAAFF can fake a start marker: regenerate the request id (DOC; OURS does). An incomplete frame after 3 s drops the link (DOC) | Byte 3 is a static bus address, not a sequence counter (FW; conflicts with hakimio's "must increment": **?**, Simon-CR preferred). The address resets to 0 on every power cycle, so enumeration repeats (FW) |
| Envelope | `{"id","method","params"}` / `{"id","result","code","msg"}` | Protobuf per command. `RespCode` 0 SUCCESS, 1 PARAM_ERROR, 2 FORBIDDEN, 3 FAILED, 4 ANTICOLLISION, 5 NOTAG, 6 READFAILED, 400 UNSUPPORTED |
| Unimplemented commands (ACE 2 V1.1.31) | n/a | 67 `DRY_TEST`, 69 `RFID_TEST` and 74 `SET_KEY_LOG_ENABLE` return 400 (FW) |

Timing caveat (amended: Codex review): chapter 09 §7 derives 1 ms ticks assuming a 120 MHz system clock; chapter 08’s timing caveat predates that refinement. Firmware-derived millisecond figures and externally measured wall-clock delays are different evidence.

## 3. Operating modes

### 3.1 ACE 2 Pro: `FEED_OR_ROLLBACK` (cmd 8) and `STOP` (cmd 9)

| Mode | Firmware state while active | Admitted when slot is | Length / speed | How it stops by itself | openACE use |
|---|---|---|---|---|---|
| 0 feed | 1 FEEDING | ready, assisting, any error | Honoured. Speed validated ≤ 100 mm/s. Length 0 is a no-op that still completes | Length reached; INSERT falling edge (auto-stop); slip check (§4) | Finite feed (OURS) |
| 1 rollback | 2 ROLLBACK | ready, rollback-assisting, any error | Honoured | Length reached; INSERT falling edge. **It does not stop at the outlet:** a plain rollback runs the filament out of the gear, and the slot then reports empty (OBS-US 2026-09-20) | Finite rollback |
| 2 feed assist | 3 ASSISTING (toggles to 0 ready while idle, but still armed) | ready, any error | **Ignored:** unbounded length, 50 mm/s (FW) | Stops pushing when `BUF_RST` trips (buffer compressed forward), resumes when the extruder pulls. A free strand may not trip the buffer stop; duration/error limits remain disputed (§9). (amended: Codex review) | Buffer assist during printing and probes |
| 3 rollback ("unwind") assist | 4 ROLLBACK_ASSISTING | ready, any error | **Ignored** (FW; a speed of 0 still moves, OBS-EXT) | Stops rewinding when `BUF_BACK` trips (strand taut), resumes when slack appears. A free strand may not trip the buffer stop; do not infer a safe endpoint or universal duration. (amended: Codex review) | Rollback assist during the unload tip pull (OURS) |

- **Two operation channels** exist. An armed assist holds one indefinitely, and a concurrent request
  on the remaining channel gets `FORBIDDEN` (FW).
- **Admission is mode-dependent:** firmware permits finite feed from ASSISTING and finite rollback from ROLLBACK_ASSISTING, while starting another assist requires READY/error (chapter 05 admission table; chapter 08 §7). A host should still stop/confirm before changing ownership or direction; READY alone does not prove disarm. A 5–30 ms settling window is a third-party driver observation, not the complete rule. (amended: Codex review)
- **No forward extruder moves while mode 3 is armed:** the ACE takes up the slack and fights the
  extruder's grip (FW/DOC).
- Under mode 3, plain extruder retracts track 1:1 with no synchronisation needed (OBS-EXT). This is
  the basis of our rollback-assist unload, which also has OBS-US support.
- **Motors are DC gearmotors under closed-loop PID, not steppers.** The field named `steps` is a
  motor-side count (FW).

**STOP (cmd 9)** by slot state (FW):

| State | What STOP does |
|---|---|
| 1, 2 (feed, rollback) | Motor stop; status left as-is until the task ends |
| 3, 4 (assist) | Status set to 0, **without a motor-stop call** |
| 5 (preload) | Cleared only if exactly 5 |
| 129, 130 | Motor stop; the error status stays |
| 131, 133, 134, 135 | Nothing |
| 132 | Not cleared |

STOP races:
- A STOP that arrives before the job is dequeued lets the whole move run.
- A STOP inside the 200 ms setup window is silently dropped.

A return to 0 alone is insufficient: distinguish fresh stop confirmation from armed-assist idle. A STOP during setup may need a later duplicate; **do not delay the urgent first stop** merely to wait out the race. (amended: Codex review) This matches openACE's delayed duplicate stop at 0.3 s and its two-quiet-sample confirmation
(OURS). The ACE 2 written-STOP ACK sometimes times out while the slot reads ready (OBS-US).

### 3.2 ACE Pro (v1)

| Method | Parameters | Notes |
|---|---|---|
| `feed_filament` / `update_feeding_speed` / `stop_feed_filament` | index, length, speed | DOC |
| `unwind_filament` / `update_unwinding_speed` / `stop_unwind_filament` | index, length, speed, mode (0 normal, 1 "enhanced") | The meaning of "enhanced" is unknown (**?**) |
| `start_feed_assist` / `stop_feed_assist` | index | Feed assist only. No rollback-assist method is established in these v1 sources or exposed by openACE; this is not disassembly proof of hardware impossibility. (amended: Codex review) |
| `drying` / `drying_stop` | temp, fan_speed (RPM), duration (min) | Whether fan_speed is required is **?** |
| `get_status`, `get_info`, `get_filament_info`, `enable_rfid`, `disable_rfid` | | |

- v1 top-level `status` is `ready` or `busy`; `action` is feeding, unwinding or shifting (DOC).
- **The surveyed v1 interface provides no established dedicated jam/tangle verdict.** Other undocumented slot-error states remain unknown. Blocked assist with `status: ready` is an external observation, not proof that all faults look this way. (amended: Codex review)
- After about 5 s of starved pumping, `action` briefly becomes `unwinding`, which resets
  `feed_assist_count`. The slot then reports `empty` about 4 s later. A tangle looks identical to a
  runout (OBS-EXT, Kobra-S1).
- No source enumerates v1 non-zero `code` values (**?**).
- The ValgACE methods `ace_connect`, `ace_connection_status` and `check_filament_sensor` are that
  driver's own API, not device methods.

### 3.3 Autonomous motion (no host command)

These matter because recovery assumes that filament does not move unless openACE moves it.

| Trigger | Motion | Evidence |
|---|---|---|
| INSERT rising edge (spool pushed in) | **Preload.** It is gated by: the paired lane (shared RFID reader) being ready, preloading or in error; the own lane ready; and the reader state. Budget 1700 mm at 50 mm/s (34 s). **All preload distances (1700, 1100, 750, 400) are hardcoded firmware literals, not configurable; there is no command to set a preload length or to disable preload. `SET_PRINTER_STATUS` only selects which fixed branch runs.** 750 mm is a ceiling, not a target: a terminal RFID state (e.g. a tagless spool) ends preload earlier. With printer status 0 (**not established for our unit**): stop at 750 mm, no retract to the 400 mm datum. With status ≠ 0: retract to the 400 mm datum. An RFID read that never terminates can run about 60 s of motion (a field incident with a lane collision) | FW chapter 08 §2; the ~60 s incident is OBS-EXT with a strong-inference attribution, not a measured bound on our unit. Status is persistent per chapter 07 §2. (amended: Codex review) |
| INSERT falling edge | Auto-stop of FEEDING or ROLLBACK, and of errors 129/130 | FW |
| Drying with `auto_roll` | 5 mm rollback at 18 mm/s on all active slots about every 4 min, once near temperature | FW, CODE (multiACE) |
| Armed assist | Feeds or rewinds when its buffer regulation requests motion; no qualified host distance bound | FW; OBS-US runaway report (attach log); timer conflict in §9. (amended: Codex review) |

## 4. Slot states, errors and how they clear (ACE 2 V1.1.31)

`SlotStatus` = {`status` (SlotState), `filament` (FilamentState)} per slot.

| Code | Name | What sets it | Reachable on V1.1.31 | openACE |
|---|---|---|---|---|
| 0 | READY | Idle, **or an armed assist momentarily idle** | yes | Idle sample; not "assist off" |
| 1 | FEEDING | mode 0 | yes | Moving |
| 2 | ROLLBACK | mode 1 | yes | Moving |
| 3 | ASSISTING | mode 2 pushing | yes | Assisting |
| 4 | ROLLBACK_ASSISTING | mode 3 rewinding | yes | Assisting |
| 5 | PRELOADING | Autonomous preload (§3.3) | yes | Moving |
| 6 | UPGRADING | Firmware update | n/a | Not idle |
| 129 | FEED_ERROR | Slip-check trip during mode 0, or preload after its first 300 mm | **yes** | Error |
| 130 | ROLLBACK_ERROR | Slip check, but bypassed for the whole rollback | **no** | Error (dead code) |
| 131 | ASSIST_ERROR | Buffer double-assert path or separately described continuous-assist timer. The ~1 s timing is OBS-EXT, not a universal firmware delay; the code alone does not identify which path fired. (amended: Codex review) | **yes** | Error; 1 mm rollback clear (OBS-US `3f73c61`) |
| 132 | PRELOAD_ERROR | Slip-check trip during preload | **yes** | Error |
| 133 | STUCK_ERROR | Computed (slip while `CHN_BUF_FEED` inactive), then overwritten with 129/132 | **no** | Error (dead code) |
| 134 | TANGLED_ERROR | Computed (slip while `CHN_BUF_FEED` active), then overwritten with 129/132 | **no** | Error (dead code) |
| 135 | MOTOR_ERROR | No motion-done event and no step change for 3 s | **yes** | Error; never cleared by moving (OURS) |

- **Clearing.** Only a new operation on the slot (the firmware admits every mode from an error
  state) or a power cycle clears an error. There is no clear-error command (FW). openACE's 1 mm
  rollback is exactly this.
- **ASSIST_ERROR timing is disputed (?).** It is about 1 s (FW, and hakimio's field note) against
  multiACE's observed "disarms after about 4 s with no extruder pull". A free-strand explanation is an unverified reconciliation; chapter 09 §6 instead calls it a no-movement timer. Do not treat the timing as a qualified motion bound. (amended: Codex review)
- **Slip check (`SET_FEED_CHECK`, cmd 19).** Every `check_length × 1.2342` mm of motor travel, the
  firmware trips if `|Δmotor − Δencoder| > error_length × 1.2342` (FW).
  - Bounds: `check ∈ [3, 254]`, `error ∈ [3, check]`.
  - It is not readable back.
  - A unit that has never been configured may boot inert (3/10).
  - Anycubic hosts set 100/90.
  - It applies to mode 0 and preload only.
  - hakimio's "check_length is a pass floor" reading is superseded; lowering check_length tightens
    the interval rather than widening tolerance.
  - openACE's codec defaults are 254/254, but runtime identification does not send them (OURS),
    so the unit's stored values apply. Those values are unknown to us (**?**).

## 5. Sensors and readings

### 5.1 Physical sensors (ACE 2)

| Sensor | Per slot | Read via | Meaning | Caveats |
|---|---|---|---|---|
| INSERT | yes (key 0, 4, 8, 12) | Key mask bit; drives `filament` state and events | Filament present at the slot entry. ADC with hysteresis, calibratable (FW) | The only sensor with an interrupt: its edges start preload and auto-stop motion |
| EMPTY | yes (key 1, 5, 9, 13) | Key mask bit | **Stubbed to 0 in V1.1.31** (FW) | Never informative on this firmware |
| BUF_RST | yes (2, 6, 10, 14) | Key mask bit (polled, 10 ms, 2-sample debounce) | Buffer compressed forward: stops mode 2 | Not decoded by openACE (OURS); polarity and physical position unqualified |
| BUF_BACK | yes (3, 7, 11, 15) | Key mask bit | Strand taut: stops mode 3 | Same |
| CHN_BUF_FEED | shared (16) | Key mask bit | Buffer feed switch; used by the ASSIST_ERROR double-assert and by 133/134 selection | Shared across all four slots |
| Filament encoder | yes | `GET_FEED_INFO.decoder` | **Physical filament travel at the ACE**, 1.2342 mm/count, quadrature (FW) | Not head or nozzle motion (00-evidence §2) |
| Motor count | yes | `GET_FEED_INFO.steps` / `length` | Motor-side travel. 12.34855 counts/mm; `steps` over-reads by a constant +6 (FW) | Motor turning ≠ filament moving (OBS-US: motor 195 mm vs decoder 1 mm) |
| RFID | 2 readers, one per slot pair (`reader = lane >> 1`) | `GET_RFID_CACHE` (13, cached, normal use), `GET_FILAMENT_INFO` (68, live, debug) | Tag data | Two tags on one reader: ANTICOLLISION |
| Dryer thermistors, humidity | box | `GET_STATUS` temp/humidity; `GET_TEMP` (64) | Dryer climate | openACE's `get_temp` field names are disputed (**?**) |

The **ACE Pro (v1)** hardware, per ACEResearch `HARDWARE.md`, which its author calls untested:
- a GD32F303 MCU;
- an optical filament detector per slot;
- two Hall-effect buffer sensors per slot;
- two NFC readers;
- PTC dryers;
- an internal GL852G USB hub.

The surveyed v1 protocol has no established raw buffer/encoder channel API. It does expose other fields, including slot status, RFID metadata and dryer/environment data; the three listed activity fields are not its complete sensor surface. (amended: Codex review)

**Not an ACE sensor:** the head inlet sensor belongs to the printer (target layer). The ZR side-module
`path_0..3` switches are also printer inputs: all four read present in the September 18 test, including an empty slot. The September 26 report identifies path_2 as a compression switch responding when its outlet is pushed back toward the ACE. That does not qualify it as filament-presence or merger-clearance evidence. (OBS-US; amended: Codex review)

### 5.2 `GET_STATUS` fields (ACE 2)

| Field | Meaning | Caveats |
|---|---|---|
| `status` (WorkState 0 INIT, 1 IDLE, 2 BUSY, 3 UPGREAD) | Unit work state | openACE ignores it and **synthesizes** a top-level ready/busy from slot states (OURS) |
| `dry_status` {state, target_temp, duration, remain_time} | Dryer. States 0 FREE, 1 STARTING, 2 KEEPING, 3 STOPPING, 4 PTC_ERROR, 5 NTC_ERROR | Omitted entirely when the dryer is idle (FW). PTC/NTC errors latch until a power cycle (FW). openACE defaults a missing value to "stop", which is not heater-off evidence |
| `temp`, `humidity` | Box climate | Location and units only partly established |
| `rfid1_enable`, `rfid2_enable` | Reader enables | |
| `feed_assist_count` | Assist activity count | Not an odometer (FW). v1: increments while pumping; drivers use it to detect "arrived" |
| `cont_assist_time` | Continuous assist time, **ms** (FW; v1 unit disputed: ms vs s, ms favoured) | The external notes attribute an 8 s watch to Anycubic’s host and a similar ceiling to third-party drivers; label host-source attribution separately from MCU disassembly. It is a host heuristic, not a firmware error. (amended: Codex review) |
| `slot_status[4]` | Per-slot SlotState and FilamentState | See §4 and §5.3 |

`fan_speed` does not exist in the ACE 2 status. openACE's `fan_speed = 0` is synthesized (OURS).

### 5.3 Slot presence: `FilamentState`

| Value | Name | Meaning | openACE |
|---|---|---|---|
| 0 | EMPTY | No filament at INSERT | Presence false. A valid slot with the field omitted means 0 (protobuf default; OBS-US for empty slots) |
| 1 | UNKNOWN | Present, not identified (e.g. a non-RFID spool) | Presence true (OBS-US: non-RFID PLA+) |
| 2 | IDENTIFIED | Present, tag read | Presence true |
| 3 | IDENTIFYING | Present, read in progress | Presence true |

The complete transition function tying INSERT, RFID and persisted state together is not established by the reviewed sources (**?**). (amended: Codex review) A padded or unreported slot is presence unknown, not empty (OURS).

### 5.4 Telemetry: `GET_FEED_INFO` (cmd 76)

- Per slot: `steps`, `length` (motor side), `decoder` (filament encoder), all signed int32.
- **There is no odometer.** Every move zeroes the counters at its start (FW). Under regulated assist,
  counters reset per refill burst (OBS-US 2026-09-28). A single unloaded assist probe on V1.1.31 read
  as one burst in 12/12 trials (OBS-US 2026-09-29).
- A non-atomic read can produce a one-off ±65535-count glitch at a counter wrap (FW). openACE's
  plausibility envelope must reject it (OURS; see observed §4).
- Decoder sign: positive forward, negative rollback (OURS, OBS-US).
- The external source reports Anycubic host logging rather than using these counters for slip decisions (host CODE analysis, not MCU disassembly alone). openACE does use validated observations for host-side decisions. (amended: Codex review)

## 6. RFID and identity

- CMD 13 reads the cache; CMD 68 is a live read. Anycubic's host uses 13 in production (FW).
- `diameter` is in 0.01 mm. `remainder` is in mm, and may be a geometric estimate from
  tag-pass intervals (**?**, unresolved by the source).
- **The mainline ACEPRO driver misdecodes the cmd 68 response:** the echoed slot index is read as a
  result code (FW/CODE). Check openACE's `filament_identify` decoder, which "ignores the result
  field" (observed §3), against the real `FilamentInfoResponse` layout.
- `SET_MATERIAL_NAME` accepts only slots 0–1 and `SET_SLOT_STATUS` only 0–2. Both wear flash
  (§1 A11). A read-after-write of the name returns stale data (FW).
- The reviewed ACE2-Open fork uses an "O" firmware suffix (CODE); a suffix alone is not authenticated provenance. (amended: Codex review) openACE qualifies **unloaded-assist probe travel** only for the exact string `V1.1.31`; other firmware retains finite-move measurement and uses finite-feed probing. This is not a blanket firmware-support refusal (OURS). (amended: Codex review)

## 7. Hazardous or restricted commands (never in automatic paths)

| Command | Hazard | Evidence |
|---|---|---|
| 17 `SET_SLOT_STATUS`, 18 `SET_MATERIAL_NAME` | Flash erase on every call | FW |
| 75 `DRY_CMD` / "SET_PTC_TEMP" | Raw heater target with no upper bound; disarms thermal-runaway shutdown | FW |
| 65 `SET_DRY_POWER` | Bypasses dryer safety | FW |
| 77 `MOTOR_TEST` | Unbounded motion, no print interlock, runs even in error states | FW |
| 11 `DRYING` with `auto_roll = true` | Periodic rollback of all active slots | FW; **openACE’s codec sets it if drying is requested; no production caller today (amended: Codex review)** (A2) |
| 71 `SET_FAN` | Direct fan control has no heat interlock; chapter 07 §5 also says PWM speed zero does not reliably stop the timer and fan-enable bits can be ignored. Do not promise that zero silences the fans. (amended: Codex review) | FW |
| 20 `SET_PRINTER_STATUS` | Change-gated flash update, not motion-neutral: chapter 08 §2 reports preload effects, contradicting chapter 07 §3’s “nothing safety-related” conclusion. State is persistent. Do not add automatically without qualification. (amended: Codex review) | FW |

## 8. What each reading can and cannot establish

This refines [recovery-tracks 00-evidence §2](../design/2026-09-29-recovery-tracks/00-evidence.md)
with the hardware facts above.

- **Slot `ready`** is a reported idle sample, not proof that an accepted command cannot start later, assist is disarmed, or a stop is confirmed. The synthesized *unit* ready is weaker still: openACE can report it while slots assist or carry errors. (amended: Codex review)
- **`filament = EMPTY`** is the firmware's slot-absence indication. It does not prove a fresh INSERT falling edge, feeder-to-head continuity, or an empty tube/hub/head. The exact RFID/settings-to-FilamentState transition is not established (§5.3). A returning present level does not restore attribution. (amended: Codex review)
- **Error 129 / 132**, under the cited V1.1.31 analysis, indicates a feed-check trip. Its symmetric comparator can trip on encoder lead as well as deficit; it does not uniquely diagnose slip, jam, tangle or grinding. (amended: Codex review)
- **Error 131** is an assist fault, with multiple described trigger paths; it does not alone prove double-assert, absent toolhead pull or a jam. Correlated raw switch readings would be additional evidence. (amended: Codex review)
- **Error 135** reports the firmware's motor-progress/completion watchdog condition, not a unique electrical or mechanical diagnosis. openACE refuses motion-based recovery of it as a safety policy (OURS), not because firmware makes new motion impossible. (amended: Codex review)
- **Validated, attributed finite-move decoder travel** establishes local displacement at the ACE encoder for that move. Raw counters alone lack that attribution. Qualified unloaded probes may use a stop-time reading; regulated assist resets per burst and needs window sampling. None establishes nozzle flow or continuity. (amended: Codex review)
- **Motor ≫ decoder** is disagreement evidence. Possible causes include slipping, obstruction, an empty gear path, lost continuity or bad sensing; it establishes neither a blockage nor its location. (amended: Codex review)
- **Sampler lower bound ≥ threshold** establishes observed feeder activity in its correlated window, not nozzle extrusion. Below threshold establishes no negative criterion, even without gaps: whole bursts can be missed. (amended: Codex review)
- **Stop confirmed** is the same-session driver contract for ended commanded motion, not a park coordinate or a guarantee against later autonomous insertion/drying/armed-assist activity. New activity invalidates the dependent position/clearance evidence. (amended: Codex review)
- **Absence of an assist/rollback error** is not positive evidence of successful transport: the encoder slip check is bypassed. Other firmware protection mechanisms do not supply a verified load verdict. (amended: Codex review)
- **V1 observations** provide no qualified dedicated jam/tangle verdict here. Use only declared host evidence; undocumented error behaviour remains unknown. (amended: Codex review)

## 9. Conflicts and open questions

| Topic | Positions | Status |
|---|---|---|
| ACE 2 address/request-ID fields | Chapter 07 §6 calls the address static and the two-byte TYPE an echoed request ID; hakimio uses different naming/sequence semantics | openACE uses `flags` plus a two-byte request ID (`v2.py:encode/decode`). Hardware success validates that implementation on our link, not both competing interpretations. Specify offsets explicitly before changing bus handling. (amended: Codex review) |
| ASSIST_ERROR / free-strand duration | Chapter 05 “Buffer gating” says continuous free-strand motion; chapter 08 §5 describes a 4000 ms continuous-assist backstop; chapter 09 §6 calls it 4000 ms with no movement | ~1 s is an external loaded-buffer observation. Multiple paths/timer wording are unresolved; neither “forever” nor “stops safely after 4 s” is a qualified general claim. (amended: Codex review) |
| `SET_FEED_CHECK` semantics | Interval plus symmetric comparator (Simon-CR) vs pass floor (hakimio) | Simon-CR preferred |
| STOP followed by a new command resets to IDLE | hakimio yes; Simon-CR: STOP leaves errors, only a new op clears | Simon-CR preferred |
| `GET_TEMP` field layout | openACE's 6 names vs a local firmware note's 7-field layout | Unresolved; do not publish openACE's names as validated |
| Slip-check bypass, chapters 08/09 | [08 §4](https://github.com/Simon-CR/ace2-pro-firmware-research/blob/main/docs/08-motion-and-preload.md) says neither assist sets the bypass; [09 §2](https://github.com/Simon-CR/ace2-pro-firmware-research/blob/main/docs/09-error-states-and-jam-detection.md) says modes 2/3 set it at `0x0800A438` | Prefer the explicit assist-path analysis for planning; do not rely on slip protection. This remains an internal source contradiction until independently checked. (amended: Codex review) |
| Printer-status effects, chapters 07/08 | [07 §3](https://github.com/Simon-CR/ace2-pro-firmware-research/blob/main/docs/07-subsystems-and-safety.md) claims exhaustive readers and no feed/safety effect; 08 §2 gives preload constants at `0x0800A0C2–0x0800A0D6`, the 750/1100 ceilings and conditional datum return | Treat preload as a possible hazard. Do not combine these into “nothing safety-related changes.” 07 §2 also places the byte in persistent settings, defeating the inference that no sender means zero. (amended: Codex review) |
| Rollback jam expectation, chapters 09/10 | 09 §1/§2 says rollback bypass makes 130 unreachable; [10 “magnitude_mm measures…”](https://github.com/Simon-CR/ace2-pro-firmware-research/blob/main/docs/10-spool-drive-and-feed-telemetry.md) observes no error on an empty-lane rollback, then predicts enabling the check would cause one | Preserve the chapter 10 hardware observation; its final enable-and-trip prediction is inference and conflicts with chapter 09. Do not use it as a recovery guarantee. (amended: Codex review) |
| v1 `cont_assist_time` unit | ms (ACEResearch, Kobra-S1) vs s (ValgACE) | ms favoured |
| The FilamentState transition function; the `remainder` source; RFID reader state 8 | Undocumented | Open |
| USB hub reset at a retract speed of 100 | OBS-US 4× on 2026-09-20 (kernel "port3 disabled by hub (EMI?)"); clean at 50 | Correlation only; logs in the printer's `~/printer_data/logs/usb-events.log` |
| Stored `check_length` / `error_length` on our unit | Not readable over the protocol | Unknown; set explicitly if the slip check is ever relied on |

## 10. Follow-up actions (proposed, not yet approved)

1. Encode `auto_roll = false` for `drying` before exposing a production drying caller (A2); test the payload. No configuration command needs sending merely to fix the codec. (amended: Codex review)
2. Recovery track 4: treat INSERT edges and preload as possible unattributed motion on the whole
   merger. Evaluate whether to send `SET_PRINTER_STATUS`, which changes the preload datum behaviour,
   before relying on reseat-during-pause (A1).
3. Document the reported V1.1.31 unreachability of 130/133/134. If one nevertheless arrives, retain it as a real fault/contradictory evidence; never ignore it because the analysis predicted otherwise. (amended: Codex review)
4. A qualification experiment for the key-state buffer bits (A10): decode `BUF_RST`, `BUF_BACK` and
   `CHN_BUF_FEED` (shared), record them during assist, unload and a stall, then decide whether they
   become evidence.
5. Check openACE's cmd 68 decoder against the real `FilamentInfoResponse` (§6).
6. Settle the `GET_TEMP` layout before exposing temperature names.
