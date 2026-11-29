# Anycubic ACE Pro (v1, JSON protocol) — External Reference

Compiled 2026-09-29 from public repositories only. Read-only research; no printer
contact was made. Every claim is tagged with evidence type:

- **[DOC]** — asserted as documentation by a project (PROTOCOL.md / README / similar)
- **[CODE]** — inferred by reading a driver's source code (not asserted as doc)
- **[OBS]** — someone's reported hardware observation / field note (issue, changelog, architecture note describing real behaviour seen on hardware)

Where a value is not stated anywhere found, it is marked **unknown**.

## 0. Sources fetched

| Repo | Files used | Notes |
|---|---|---|
| `printers-for-people/ACEResearch` | `PROTOCOL.md`, `HARDWARE.md`, `README.md`, `emulator/main.py` | Origin reverse-engineering project (Jookia). Canonical `PROTOCOL.md`/`HARDWARE.md` text. Author states in README they stopped work and point to DuckACE as "the Klipper plugin". |
| `utkabobr/DuckACE` (branch `master`) | `extras/ace.py`, `README.md`, `ace.cfg` | First public Klipper driver for the ACE Pro (v1 only, referenced by ACEResearch README as canonical). |
| `swilsonnc/BunnyACE` (branch `master`) | `extras/ace.py`, `README.md` | Fork/derivative of DuckACE; near-identical driver code. |
| `agrloki/ValgACE` (branch `main`) | `extras/ace.py`, `docs/en/Protocol.md`, `docs/en/COMMANDS.md`, `docs/en/TROUBLESHOOTING.md`, `docs/changelog.md`, `README_EN.md` | Actively maintained fork; copies ACEResearch's `PROTOCOL.md` verbatim then appends driver-level RPC methods (`ace_connect`, `check_filament_sensor`, etc.) that are **ValgACE's own Moonraker-facing API, not device methods** — flagged below. |
| `swilsonnc/ACEPROK1Max` (branch `master`) | `extras/ace.py`, `PROTOCOL.md` | K1 Max-targeted fork; `PROTOCOL.md` is a byte-for-byte copy of ACEResearch's. |
| `Kobra-S1/ACEPRO` (branch `dev`) | `PROTOCOL.md`, `ARCHITECTURE.md`, `CONNECTION_SUPERVISION.md`, `PROTOCOL_REDETECTION.md`, `extras/ace/protocol_ace1.py`, `extras/ace/commands.py` | Most sophisticated driver found; explicitly supports both ACE1 (JSON, this doc's subject) and ACE2 (binary, RS-485 shared bus) and repeatedly calls out where behaviour differs between the two — very useful for isolating what is v1-specific. |
| `decay71/multiACE` (branch `main`) | `multiace/klipper/extras/ace_protocol_v1.py`, (skimmed) `ace.py` | Multi-generation driver; `ace_protocol_v1.py` is a clean, isolated re-implementation of just the v1 wire protocol — useful cross-check of framing/CRC and adds USB VID/PID. |
| `dherald007/BunnyACE-K1`, `butlerba/BunnyACE`, `agrloki/ValgACE-multi`, `agrloki/ValgAce-Lab` | found via GitHub search, not deeply fetched (time-boxed; `swilsonnc/BunnyACE` and `agrloki/ValgACE` were treated as representative and are near-identical to these forks by name/description) | Listed for completeness; not separately cited below. |

No independent "DuckACE" HARDWARE.md exists — hardware section relies solely on ACEResearch's `HARDWARE.md`, which itself is unverified by the author ("None of this has been tested by me and may be entirely wrong" — explicit doc disclaimer, [DOC]).

---

## 1. Transport & framing

**[DOC]** Source: `PROTOCOL.md` (identical text in `printers-for-people/ACEResearch/PROTOCOL.md` lines 1-45, `Kobra-S1/ACEPRO/PROTOCOL.md` lines 1-45, `swilsonnc/ACEPROK1Max/PROTOCOL.md` lines 1-45, `agrloki/ValgACE/docs/en/Protocol.md` lines 1-45 — four independent repos reproduce the exact same wording, i.e. it is one canonical text copied forward, not four independent confirmations):

- Transport is USB CDC (virtual serial). No flow control, no built-in data-integrity guarantee at the transport layer beyond the frame CRC.
- The device appears to share a single ring buffer for RX/TX: sending too fast can drop data; sending before a response arrives can lose data the ACE was sending.
- Max safe burst size ~1024 bytes in a short time span (explicitly hedged as possibly changing).
- Frame format:
  - 2 bytes: `0xFF 0xAA` (start marker)
  - 2 bytes: payload length, little-endian
  - JSON payload (UTF-8)
  - 2 bytes: CRC-16/MCRF4XX of the JSON payload, little-endian
  - N bytes ignored (padding not to be added by a sender)
  - 1 byte: `0xFE` (end marker)
- The ACE disconnects/reconnects if a frame isn't completely sent within **3 seconds**; this keepalive ignores data left over from a previous connection (frames may span connections).
- If the 2-byte start marker gets corrupted such that it still contains `0xFF 0xAA` somewhere in the corrupted frame, the ACE can freeze trying to read a large frame. Doc recommends regenerating payloads whose CRC would evaluate to bytes matching `0xFF 0xAA` little-endian (i.e. CRC value `0xAAFF`).
- Frames over 1024 bytes: "the ACE seems to freeze and enter an unrecoverable state. No amount of data sent to complete the frame's payload unfreezes the machine." — explicit doc warning about a hang bug.

**[CODE]** Confirmation/refinement from driver code:
- `DuckACE/extras/ace.py` (`_calc_crc`, lines 110-117) and `Kobra-S1/ACEPRO/extras/ace/protocol_ace1.py` (`serialize_request_frame`/`extract_responses`, lines 36-119) implement exactly this framing: `0xFF 0xAA` + little-endian `u16` length + JSON + little-endian `u16` CRC + `0xFE`.
- `decay71/multiACE/multiace/klipper/extras/ace_protocol_v1.py` independently reimplements the same CRC algorithm (`calc_crc`, lines 20-27, byte-identical to DuckACE's), confirming CRC-16/MCRF4XX with an all-ones (`0xFFFF`) initial value, and adds explicit constants: `MAX_PAYLOAD_LEN = 2048` (driver-side receive cap) vs `MAX_REQUEST_LEN = 1024` (request-side send cap, matching the doc's 1024-byte warning) (lines 13-14).
- `multiace/ace_protocol_v1.py` also defines `CRC_COLLISION = 0xAAFF` and actively regenerates the request id (up to 10 attempts) if the payload's CRC would equal that value (lines 55-68) — a direct implementation of the doc's workaround for the header-freeze bug.
- `Kobra-S1/ACEPRO`'s `_keep_split_header` (protocol_ace1.py lines 46-60) documents **[OBS]** a resync bug they found and fixed in their own parser: naively clearing the whole buffer on a corrupted/split header can eat one leading `0xFF` and cause the *next, valid* frame (now starting `0xAA...`) to also be discarded as junk — "one corruption event would cost two replies." This is a parser-implementation pitfall, not a device bug, but is useful for anyone else writing a v1 parser.
- **USB VID/PID** [CODE] `decay71/multiACE/multiace/klipper/extras/ace_protocol_v1.py` lines 8-9: `V1_VENDOR_ID = '28e9'`, `V1_PRODUCT_ID = '018a'`. Not stated in any other source found; unverified independently ([CODE], single source).
- **Baud rate**: [CODE] All five drivers inspected (DuckACE, BunnyACE, ValgACE, ACEPROK1Max, multiACE) open the serial port at `115200` baud by default (`config.getint('baud', 115200)`), even though the link is USB-CDC and baud is largely a formality for CDC-ACM. `multiace/ace_protocol_v1.py` also sets `rtscts=True, exclusive=True` as pyserial kwargs (lines 32-37), i.e. it treats the ACE1 port as exclusively owned by one process.
- `Kobra-S1/ACEPRO/ARCHITECTURE.md` line ~93 area states (in the context of its own driver's link-health logic, not the ACE's own doc) **[OBS]**: "The ACE1 watchdog resets every 2–3 s when idle, so at startup ... the ACE1 is frequently invisible" (`PROTOCOL_REDETECTION.md` line 17) — broadly consistent with, but a slightly tighter number than, the documented 3-second keepalive timeout above.

---

## 2. RPC envelope

**[DOC]** (`PROTOCOL.md`, all four copies, lines 41-61):

Request:
```json
{"id": <int>, "method": "<string>", "params": {<method-specific>}}
```
`params` may be omitted entirely if empty.

Response:
```json
{"id": <int, echoes request>, "result": {<method-specific>}, "code": <int>, "msg": "<string>"}
```

Doc explicitly flags this section as unverified: "**WARNING**: None of this has been tested and may be entirely wrong," and separately warns that a caller must serialize request+response pairs (hold a lock) because a naive keepalive background thread can race with foreground requests.

**[CODE]** Request-id handling differs across drivers, which is a driver behaviour, not a documented protocol requirement:
- `DuckACE/extras/ace.py` line 124: ids increment from 0 and wrap back to 0 at 300000.
- `Kobra-S1/ACEPRO/ARCHITECTURE.md` ("Request ID Behavior" section, ~line 640): "IDs start at 0 and increment indefinitely (no wraparound)... IDs never reset on reconnect to prevent collisions with pending responses."
- `Kobra-S1` also documents (same section) a **5.0 s default per-request timeout** (`DEFAULT_TIMEOUT_S = 5.0`), a 4-deep sliding request window (`WINDOW_SIZE = 4`), and logs "UNSOLICITED" for any response whose id has no pending callback (not necessarily an error — "ACE may respond slower than timeout window"). These are driver design choices layered over an unspecified device timing budget, not confirmed device-side limits.
- **`code`/`msg` semantics observed in code**: every driver treats `code != 0` as an error and surfaces `msg` as the error text (e.g. `DuckACE/extras/ace.py` lines 332-334, 343-345, 359-361, etc.: `if 'code' in response and response['code'] != 0: raise gcmd.error("ACE Error: " + response['msg'])`). **No source found enumerates the actual non-zero `code` values or their meanings** — see §7 below; this is an acknowledged gap in every project surveyed.

---

## 3. Methods (request/response)

All entries below are **[DOC]**, sourced from `PROTOCOL.md` (identical across ACEResearch, Kobra-S1, ACEPROK1Max; ValgACE's `docs/en/Protocol.md` reproduces the same content with minor RFID-constant annotations layered in — annotated inline). Code cross-references are **[CODE]**.

| Method | Request params | Response `result` params | Notes |
|---|---|---|---|
| `get_info` | none | `id`, `slots` (e.g. `4`), `model` (e.g. `"Anycubic Color Engine Pro"`), `firmware` (e.g. `"V1.3.82"`), `boot_firmware` (e.g. `"V1.0.1"`) | **[CODE]** `DuckACE/extras/ace.py` lines 289-292 sends this once on connect and echoes `model`/`firmware` to the console. |
| `get_status` | none | `status`, `action`, `dryer_status{}`, `temp`, `enable_rfid`, `fan_speed`, `feed_assist_count`, `cont_assist_time`, `slots[]` | See §4 for full field breakdown. **[CODE]** every driver polls this in a tight loop (see §6 for interval). |
| `get_filament_info` | `index` | `index`, `sku`, `brand`, `type`, `color` (RGB triplet), `rfid` (state code), `extruder_temp{min,max}`, `hotbed_temp{min,max}`, `diameter`, `total`, `current` | ValgACE's copy additionally documents (unclear if from real hardware or inference) `colors: [[R,G,B,A]]` (RGBA array) and `icon_type` as fields it has observed, and explicitly labels `color`/RGB-only as "legacy field" — **contradiction/extension**: ACEResearch's original doc does not mention `colors[]` or `icon_type` at all. Not corroborated by DuckACE/BunnyACE/ACEPROK1Max/Kobra-S1 code, which only reference `color`. Treat `colors[[R,G,B,A]]` and `icon_type` as **ValgACE-only, uncorroborated [DOC]** claims. |
| `enable_rfid` | none | none (just `msg`/`code`) | |
| `disable_rfid` | none | none | |
| `drying` | `temp` (°C), `fan_speed` (RPM, e.g. `7000`), `duration` (minutes, e.g. `240`) | none (`msg: "drying"`) | **[CODE]** `DuckACE`/`BunnyACE` send `fan_speed: 7000` unconditionally; `Kobra-S1/ACEPRO/protocol_ace1.py` `build_start_drying_request` (lines 217-223) omits `fan_speed` from the request entirely, sending only `temp`/`duration` — i.e. that driver relies on a firmware default rather than pinning `fan_speed`. Possible **contradiction** or simply an optional-param assumption never verified against real hardware by that project. |
| `drying_stop` | none | none | |
| `unwind_filament` (a.k.a. "retract") | `index`, `length` (mm, e.g. `300`/`70`), `speed` (mm/s, e.g. `10`/`15`), `mode` (`0`=normal, `1`=enhanced) | none | `mode` semantics ("enhanced") never further explained in any source. |
| `update_unwinding_speed` | `index`, `speed` | none | Live speed update during an in-progress unwind. |
| `stop_unwind_filament` | `index` | none | |
| `feed_filament` | `index`, `length` (mm, e.g. `2000`), `speed` (mm/s, e.g. `25`) | none | |
| `update_feeding_speed` | `index`, `speed` | none | |
| `stop_feed_filament` | `index` | none | |
| `start_feed_assist` | `index` | none | |
| `stop_feed_assist` | `index` | none (response `msg` shown as empty string `""` in the doc's example, vs `"success"` for most other methods — **[DOC]**, unexplained asymmetry, possibly just an example artifact) | |

Methods documented **only by ValgACE**, and explicitly **not present** in ACEResearch/Kobra-S1/ACEPROK1Max's copies of `PROTOCOL.md` — flagged because ValgACE's `docs/en/Protocol.md` appends them after an identical copy of the upstream doc, suggesting they are additions from ValgACE's own reverse-engineering or, more likely (given the names), **ValgACE's own Moonraker/driver-facing pseudo-RPC layer rather than the ACE device's own JSON-RPC method set**:

| "Method" | Params | Response | Assessment |
|---|---|---|---|
| `ace_connect` | none | `msg`/`code` | Name/shape strongly suggests a driver-level control command (open serial port), not a `method` string sent over the wire to the ACE itself. **[DOC]**, low confidence it is a real device method. |
| `ace_disconnect` | none | `msg`/`code` | Same caveat. |
| `ace_connection_status` | none | `status` (`"connected"`/`"disconnected"`), `model`, `firmware`, `serial_port`, `baud_rate` | The presence of `serial_port` and `baud_rate` in the "response" all but confirms this is describing ValgACE's own driver state, not a real ACE RPC reply (the ACE itself would have no notion of the host's `serial_port` path). |
| `check_filament_sensor` | none | `filament_detected`, `sensor_enabled`, `sensor_status` | Same caveat — most likely a driver-level convenience wrapping the toolhead filament sensor, not an ACE device call. |

**Conclusion for this table**: treat these four as **not part of the ACE Pro v1 device protocol**; they are undocumented, uncorroborated by any other source, and structurally consistent with being ValgACE's own internal API layer documented in the same file as the real protocol without a clear separation.

---

## 4. `get_status` fields in detail

**[DOC]** (`PROTOCOL.md`):

| Field | Type / values | Notes |
|---|---|---|
| `status` | `"ready"`, `"busy"` | Top-level device state. |
| `action` | `"feeding"`, `"unwinding"`, `"shifting"` (doc: "changing gears") | Only meaningful while `status == "busy"` (inferred from field semantics, not stated explicitly). |
| `dryer_status` | dict, see below | |
| `temp` | int, °C | Doc says "Dryer temperature in Celsius" — ambiguous whether this duplicates `dryer_status` info or is the case temperature; not clarified by any source. |
| `enable_rfid` | `1` (example only; presumably `0`/`1` boolean-as-int) | |
| `fan_speed` | int, RPM | |
| `feed_assist_count` | int, starts at `0` | **[CODE]** `DuckACE/extras/ace.py` (`_park_to_toolhead` callback, lines 208-235) uses *increments* of this counter as the sole signal that feed-assist is actively pumping filament forward — i.e. it's a pulse/encoder-style counter, not a distance value. It is polled once per ~0.25-0.7 s status cycle and compared to the previous reading. |
| `cont_assist_time` | float | ACEResearch's doc calls it "Continuous feeding time in milliseconds"; ValgACE's copy of the same field instead calls it "Continuous feed-assist pump duration, in seconds" — **explicit contradiction between two derivative copies of the same doc** on the unit (ms vs s). **[OBS]** `Kobra-S1/ACEPRO/ARCHITECTURE.md` (tangle-detection section, ~line 601) states as an implementation fact: "ACE2 reports `cont_assist_time` in milliseconds; the protocol decoder normalizes to seconds" — this is stated for ACE2 specifically but implies the Kobra-S1 team also treats the raw wire value as milliseconds and converts, siding with ACEResearch's original (ms) reading over ValgACE's. Given (a) two independent sources say milliseconds and (b) only ValgACE's derivative doc says seconds with no corroborating code comment, **ms is the better-supported unit**, but this is not settled with certainty. |
| `slots` | array of 4 slot-status dicts | See below. |

**Dryer status dict** [DOC]:

| Field | Values |
|---|---|
| `status` | `"stop"`, `"drying"` |
| `target_temp` | int °C, e.g. `60` |
| `duration` | int minutes, e.g. `300` |
| `remain_time` | int minutes, e.g. `50` |

**Slot status dict** [DOC]:

| Field | Values |
|---|---|
| `index` | 0-3 |
| `status` | `"ready"` shown in doc example; **[CODE]** every driver surveyed (DuckACE, BunnyACE, ValgACE, multiACE) also treats `"empty"` as a valid/expected slot status — it is the default/placeholder value drivers use for an unpopulated slot before first real status arrives, and ValgACE explicitly compares `current_status == 'empty'` in its Infinity-Spool logic (`ValgACE_ace.py` lines 2360, 2406). No source documents a third value; **[OBS]** `Kobra-S1/ACEPRO/ARCHITECTURE.md` describes marking a slot `status="empty"` on endless-spool swap-out (line ~436) as driver-initiated bookkeeping, not something the device itself reports at that moment — so it's unclear whether `"empty"` is always device-reported or sometimes a driver-side inference from `rfid`/sensor state. Treat `{"ready", "empty"}` as the confirmed value set; anything else is unknown. |
| `sku` | string, e.g. `"ABCDEF-01"` (ValgACE's realistic example: `"AHHSBK-103"`) | |
| `brand` | string, e.g. `"FakeBrand"` / ValgACE example `"AC"` (Anycubic abbreviation) | |
| `type` | string, e.g. `"PLA"`, `"PLA+"`, `"TPU"`, `"ABS"`, `"PETG"` (ValgACE adds `"PLA High Speed"` as an observed value) | Not an exhaustive enum in any source. |
| `color` | `[R,G,B]` ints 0-255 | |
| `rfid` | `0`,`1`,`2`,`3` — see §5 | |

---

## 5. RFID state codes

**[DOC]** (`PROTOCOL.md`, consistent across all four canonical copies):

| Value | Meaning |
|---|---|
| `0` | Information not found (no tag detected) |
| `1` | Failed to identify |
| `2` | Identified |
| `3` | Identifying (in progress) |

**[CODE]** Named constants matching this exactly appear in two independent drivers:
- `agrloki/ValgACE/extras/ace.py` doc annotation: `RFID_STATE_NO_INFO=0`, `RFID_STATE_FAILED=1`, `RFID_STATE_IDENTIFIED=2`, `RFID_STATE_IDENTIFYING=3`.
- `Kobra-S1/ACEPRO/ARCHITECTURE.md` lines 1054-1058: identical four constants, identical names and values, described as "RFID hardware state codes (from ACE status responses)".

Two independent teams converging on identical names/values is reasonably strong corroboration this enum is correct.

**[OBS]** `Kobra-S1/ACEPRO/ARCHITECTURE.md` line 665: field-observed symptom on a shared/misconfigured bus — "slot-state flip-flop + RFID churn every heartbeat" — caused by two physical units answering to the same logical `device_id` (a duplicate-response bug in that specific multi-unit shared-bus scenario). This is describing an **ACE2 shared-bus** failure mode (device-id collision on RS-485), not applicable to a single ACE Pro v1 on its own USB port — flagged so it isn't mistaken for a v1 quirk.

---

## 6. Timing / rate limits

| Behaviour | Value | Evidence |
|---|---|---|
| Frame-completion keepalive timeout | 3 seconds (device disconnects/reconnects if a frame isn't finished within this window) | **[DOC]** `PROTOCOL.md` |
| ACE1 idle watchdog reset | "every 2–3 s when idle" | **[OBS]** `Kobra-S1/ACEPRO/PROTOCOL_REDETECTION.md` line 17 — consistent with, but distinctly phrased from, the 3 s doc figure; could be the same phenomenon described independently. |
| Max safe burst size | ~1024 bytes | **[DOC]** `PROTOCOL.md` (hedged: "may change in the future") |
| Max request payload before freeze | >1024 bytes triggers unrecoverable freeze | **[DOC]** `PROTOCOL.md` |
| Driver receive buffer cap | 2048 bytes (`MAX_PAYLOAD_LEN`) | **[CODE]** `multiACE/ace_protocol_v1.py` line 13 |
| Status polling interval (driver choice, not device-mandated) | 0.25 s normal, 0.68-0.7 s while a park/toolchange assist is in progress | **[CODE]** `DuckACE/extras/ace.py` lines 145, 217, 241-245; `BunnyACE/extras/ace.py` mirrors this (lines ~148, 246, 271) |
| `_main_eval` reactor timer interval | 0.25 s | **[CODE]** `DuckACE/extras/ace.py` line 145 |
| Per-request timeout (Kobra-S1 driver default) | 5.0 s | **[OBS]/[CODE]** `Kobra-S1/ACEPRO/ARCHITECTURE.md` "Timeout Handling" section — driver-chosen, described as needed because "ACE devices can take several seconds to respond" |
| Feed-assist "give up" / starved-pump timing (ACE1) | Continuous pump ~5 s → transitions `action` to `"unwinding"` momentarily (which resets `feed_assist_count`) → slot then reports `"empty"` ~4 s after the pump-threshold crossing | **[OBS]** `Kobra-S1/ACEPRO/ARCHITECTURE.md` tangle-detection section (~line 601-610); described as "firmware-fixed timing, print-speed independent" |
| Tangle "hard ceiling" heuristic (driver-chosen, not device-reported) | Kobra-S1 driver default 8.0 s (min clamp 6.5 s) before declaring a confirmed tangle vs. runout | **[CODE]** same section — this is the *driver's* heuristic threshold built on top of the ~5 s firmware give-up behaviour above, not a device-side constant. |
| Reconnect backoff (Kobra-S1 driver) | 5 s min, 30 s max, ×1.5 factor | **[CODE]** `Kobra-S1/ACEPRO/CONNECTION_SUPERVISION.md` — driver policy, not device behaviour |
| Baud rate | 115200 (as opened by every host driver) | **[CODE]**, see §1 |

---

## 7. Error / fault codes

**No source enumerates the ACE Pro v1's `code` values.** Every driver treats `code != 0` in any response as a generic failure and surfaces the accompanying `msg` string verbatim to the user/log; none of the five drivers read has a lookup table mapping numeric codes to named faults for the v1/JSON protocol. This is an acknowledged gap across the entire surveyed ecosystem — **unknown**.

The only firmware-error *concept* found is `gear_err`, and it is explicitly attributed to the **ACE2** binary protocol, not confirmed for ACE1/v1:
> "poll `_get_slot_feed_error()` and abort immediately when the slot enters the firmware error state (`gear_err`; ACE2 details the fault via `status_detail`: feed/rollback/assist/preload/stuck/tangled/motor error)" — `Kobra-S1/ACEPRO/ARCHITECTURE.md` lines 368-371.

Whether the v1 ACE Pro firmware has any equivalent explicit fault/slot-error state (as opposed to just staying `"ready"`/`"busy"` and silently pumping against a blockage — see §8) is **unknown**; no source claims it does.

---

## 8. Operating modes & known quirks

### 8.1 Feed / unwind (retract)
**[DOC]** `feed_filament` pushes filament out of a slot toward the toolhead; `unwind_filament` pulls it back in ("retract"). Both take `index`, `length`, `speed`, and can have their speed live-updated (`update_feeding_speed`/`update_unwinding_speed`) or be stopped mid-move (`stop_feed_filament`/`stop_unwind_filament`). `unwind_filament` additionally takes `mode` (`0` normal, `1` "enhanced" — meaning never documented anywhere).

**[CODE]** `DuckACE`/`BunnyACE` estimate move duration client-side as `length / speed + 0.1` seconds and simply dwell the toolhead for that long rather than polling for actual completion via `get_status` (`cmd_ACE_FEED`/`cmd_ACE_RETRACT`, `DuckACE/extras/ace.py` lines 423-462) — i.e. the driver does not wait for `status` to return to `"ready"`, it estimates. Toolchange logic (`cmd_ACE_CHANGE_TOOL`, lines 495-502) does separately poll `self._info['status'] != 'ready'` in a loop before proceeding, so behaviour is inconsistent between simple feed/retract commands and toolchange retracts within the same driver.

### 8.2 Feed assist / buffer
**[DOC]** `start_feed_assist`/`stop_feed_assist` (params: `index`) engage/disengage a pumping mode that keeps tension on filament already at the toolhead, evidenced by the buffer hardware in §9 (two Hall-effect sensors per channel to detect movement).

**[CODE]** `DuckACE`'s park-to-toolhead routine (`_park_to_toolhead`/writer-thread callback, lines 208-235, 391-402) is the clearest documented use: it starts feed assist, then repeatedly polls `get_status`, watching `feed_assist_count` for increases. If the count doesn't increase for `park_hit_count` consecutive polls (config default `5`, `line 18`), it declares the filament parked and stops feed assist. This is a purely client-side heuristic for detecting "filament has reached the toolhead" — the device apparently gives no explicit "arrived" signal.

**[OBS] Feed-assist runaway / tangle quirk (the specific quirk the task asked about):** `Kobra-S1/ACEPRO/ARCHITECTURE.md` (~lines 596-610) states plainly for ACE1: during feed assist, if filament is tangled/blocked, **the device does not self-detect the blockage and keeps pumping indefinitely** — `status` stays `"ready"` the whole time; the only observable signal is that `cont_assist_time` keeps growing. The ACE1 firmware *does* eventually give up after a fixed ~5 s of continuous pumping, at which point `action` transitions to `"unwinding"` briefly (which resets `feed_assist_count`), and the slot then reports `"empty"` about 4 s later — but this "give up" behaviour is specific to a **starved** feed (spool run out), and the doc is explicit that a **real tangle looks identical** to a runout in this signal until the driver imposes its own longer "hard ceiling" wait (Kobra-S1 default 8 s) to disambiguate. In other words: **the ACE Pro v1 provides no dedicated tangle/jam fault at all** — third-party drivers have to build their own heuristic tangle detector on top of `cont_assist_time` growth plus slot-empty timing, precisely because the device's own `status`/`code` fields never flag it. This matches the general community reputation of "feed assist runaway" bugs referenced in the task, and is the most direct, named documentation of the mechanism found in any of the surveyed sources.

### 8.3 Drying
**[DOC]** `drying` (params `temp`, `fan_speed`, `duration` minutes) / `drying_stop`. Doc's dryer status sub-object exposes `status` (`"stop"`/`"drying"`), `target_temp`, `duration`, `remain_time`.
**[CODE]** `DuckACE/extras/ace.py` clamps requested `temp` to a configurable `max_dryer_temperature` (default 55 °C, line 19) client-side before sending — this is a driver safety clamp, not a device-enforced limit (no source states what happens if you request a higher `temp` directly).
**[OBS]** `ValgACE_TROUBLESHOOTING.md` (English summary) recommends a 20-55 °C range and 1-240 minute duration as practical guidance for troubleshooting stalled drying — consistent with, but not proof of, a hard device-side ceiling.

### 8.4 Preload / auto-load, endless spool
No v1 device method for "preload" or "auto-load" appears in `PROTOCOL.md` at all. All preload/auto-load/endless-spool behaviour found (`Kobra-S1/ACEPRO`'s `EndlessSpool`, `ValgACE`'s "Infinity Spool" feature) is **driver-level orchestration** built by sequencing the base methods (`feed_filament`, `unwind_filament`, `start_feed_assist`, polling `get_status`) — none of it is a documented or observed native ACE Pro v1 RPC method. Flagged so it isn't mistaken for device-native functionality.

### 8.5 USB disconnects
**[DOC]** 3-second frame-completion keepalive (§1) is the only documented disconnect trigger from the device side.
**[CODE]** Every driver (`DuckACE` lines 253-272, `BunnyACE` similarly) opens the serial port in a retry loop (10 attempts, 0.5 s apart) specifically because, per an inline comment, "We can catch timing where ACE reboots itself when no data is available from host" — i.e. connecting to a freshly-idle ACE Pro can race a self-reboot. On any `serial.serialutil.SerialException` during read or write, both drivers call `printer.invoke_shutdown` — a Klipper emergency shutdown, not a graceful pause — a notably blunt failure mode for a lost-USB event in these two (older/simpler) drivers. `Kobra-S1/ACEPRO`'s much more elaborate `CONNECTION_SUPERVISION.md` supervisor (exponential backoff reconnect, health counters for timeouts/unsolicited messages, instability detection at 4+ reconnects/3min) exists specifically to replace that blunt behaviour — implying the naive "shutdown on disconnect" approach was found inadequate in the field, though no source states this explicitly as the motivation (inferred from why a much more complex supervisor was built).

### 8.6 RFID reading behaviour
No source documents timing (how long `rfid=3` "Identifying" typically persists) or trigger conditions (spool insertion vs. periodic poll) for the v1 protocol specifically. **Unknown.**

---

## 9. Hardware / sensors present

**[DOC]** All of §9 is from `printers-for-people/ACEResearch/HARDWARE.md`, explicitly caveated by its own author as untested/possibly wrong ("None of this has been tested by me and may be entirely wrong"):

- **MCU**: GD32F303 (with SWD debug port).
- **Stepper drivers**: two GC6609 stepper controllers on the mainboard (note: only 2 driver ICs for up to 4 slots — implies shared/muxed motor control, not stated explicitly).
- **Filament detector**: 4 channels (one per slot), each with an optical sensor + indicator LED, on a separate PCB (`PORT_V0.6`) connecting to the mainboard's `INPUT` header.
- **Buffer board**: filament output path has **two Hall-effect sensors per channel** ("This helps ensure the filament is actually moving when the steppers move"), on PCB `OUTPUT_V0.4`, connecting to the mainboard's `OUTPUT` header. This is presumably the physical mechanism behind the `feed_assist_count`/`cont_assist_time` movement-detection fields in §4/§8.2.
- **RFID**: two NFC reader boards (`NFC_V0.4`), each handling 2 channels, using an **FM17580** NFC chip.
- **Drying**: two mains-powered PTC heating elements (rated 110 VAC — doc flags this as a possible problem for 230 VAC regions, unresolved), each with its own NTC thermistor (**BW-S100C**) for closed-loop regulation, plus fans (a **BCY3010D24H** 24V 0.08A and a **Coolcox BF5020H24S** 24V 0.20A DC brushless fan) circulating air.
- **USB**: internal **GL852G** USB 2.0 hub; external connector to the printer is a 4-pin Molex Microfit (pins: 3.5V unknown-purpose/unknown current capability, GND, D-, D+); a second 6-pin header exposes a further USB port for daisy-chaining a second ACE unit.
- **Mainboard variants**: `FilamentBox_V0.0.8` (uses an `HLK-30M240` PSU) and `FilamentBox_V0.0.9` (different, hard-to-read PSU marking, possibly `ZWLF-24...`). **[OBS]** doc notes user reports of the V0.0.8 board's power supply failing and needing replacement, with no official Anycubic acknowledgement found.
- **Power draw**: idle ~7 W; printing ~12 W average / 20 W peak; drying at 45 °C <100 W average / 380 W peak.
- **Steppers themselves**: explicitly "No information yet" in the source — **unknown**.
- No encoder is separately documented; the two Hall-effect sensors per channel appear to be the movement-detection mechanism (functionally encoder-like) but are not called an "encoder" anywhere.

---

## 10. Firmware version differences

**[DOC]** Only two firmware-version data points exist across all sources, both from the same `get_info` example in `PROTOCOL.md`: `firmware: "V1.3.82"`, `boot_firmware: "V1.0.1"`.
**[DOC]** `agrloki/ValgACE/docs/en/Protocol.md`'s `ace_connection_status` (driver-level, see §3 caveat) example shows `firmware: "V1.3.84"` "when connected, version may vary" — the only other firmware string seen, one patch version higher than ACEResearch's example, with no further detail on what changed between them.
No source documents concrete behavioural differences between firmware versions (no changelog, no "fixed in Vx.y.z" notes) for the v1/JSON protocol. **Unknown** beyond these two observed version strings.

---

## 11. Contradictions found (summary)

| Topic | Source A | Source B | Resolution |
|---|---|---|---|
| `cont_assist_time` unit | ACEResearch `PROTOCOL.md`: milliseconds | ValgACE `docs/en/Protocol.md`: seconds | Kobra-S1's ACE2 handling ("reports in ms, decoder normalizes to seconds") indirectly favors milliseconds as the raw wire unit; not conclusively settled for v1. |
| `drying` request needs `fan_speed`? | DuckACE/BunnyACE always send `fan_speed: 7000` | Kobra-S1's `build_start_drying_request` omits `fan_speed` entirely | Unresolved — could be an optional param with a firmware default, or Kobra-S1's helper may simply be incomplete/untested for ACE1. |
| Slot `status` value set | ACEResearch doc only shows `"ready"` in its example | Every driver's code also uses `"empty"` as a live value | Not a real contradiction — the doc's "values not known, static values are listed" caveat explains the gap; `"empty"` is well corroborated by code. |
| Are `ace_connect`/`ace_disconnect`/`ace_connection_status`/`check_filament_sensor` real device methods? | ValgACE's `Protocol.md` lists them alongside genuine device methods with no visual distinction | Structurally (params referencing `serial_port`, host-side state) they look like driver-internal pseudo-RPC | Treated as **not** part of the device protocol in this document (§3). |

---

## 12. Explicit unknowns

- Full enumeration of non-zero `code` values / error meanings for `get_status`/any method response.
- Whether ACE Pro v1 firmware has any native jam/tangle/error state distinct from `"ready"`/`"busy"` + `action`.
- Exact semantics of `unwind_filament`'s `mode: 1` ("enhanced mode").
- What the top-level `temp` field in `get_status` actually measures if distinct from `dryer_status`.
- RFID read timing/trigger conditions.
- Stepper motor part numbers/specs.
- Whether the 3.5 V pin on the Molex connector is load-bearing for anything.
- Behavioural differences between firmware versions (only two version strings known, no changelog).
- Rate limits enforced by the device itself (as opposed to driver-chosen polling intervals) beyond the documented 1024-byte/3-second constraints.

## Unload sequencing and tip shaping on ACE 1 (review of 2026-11-28)

Read from other projects' code and issue trackers; none of it measured by us (we have no ACE 1).
The clones used were temporary, so the references below are by project and file only.

What other projects establish:

- An idle ACE 1 lets filament pass in both directions; only the ACE 2 clamps when idle. Three
  independent sources: Kobra-S1/ACEPRO `extras/ace/rollback_assist.py` ("an ACE1 lets go by itself"),
  multiACE `multiace/klipper/extras/ace.py` ("the extruder pulls through a freewheeling V1"),
  DnG-Crafts/U1-Ace issues 28 and 45.
- Nobody uses a retract-assist command on ACE 1; the JSON protocol has none. The common sequence is
  `stop_feed_assist`, the extruder retracts alone against the idle unit, then `unwind_filament`. The
  stock Anycubic trace is stop assist, unwind 300 at 10, speed 15, stop, feed 2000, start assist.
- Closest to our tip shaping: SnapACE stops the assist, runs Snapmaker's stock tip forming (about
  70 mm net pull) with the ACE idle, then unwinds 650 mm. multiACE coordinates tip moves with the
  unit only on ACE 2; on ACE 1 it issues bare `G1 E` moves.
- Cutter-based ACE 1 drivers retract 20 to 50 mm extruder-only against an idle unit, then unwind.
- Nobody gives a number for how far an idle ACE 1 passes filament backward. Our PLA recipe's final
  pulls are 87 mm plus the remainder; the proven analogue is about 70 mm.
- The ACE 1 buffer can jam if feed assist is stopped without pulling the filament back (U1-Ace
  issue 45: 2 jams in 2000+ swaps). SnapACE retracts 5 mm after every assist stop; stock firmware
  always unwinds after the stop.

Findings in the rebuild (read at b6fba55):

1. Defect: every ACE 1 unload fails on the ZR-Ultra. The WM+ tip-shape macro calls
   `_OPENACE_ROLLBACK_ASSIST_ON` whenever openACE is present; on ACE 1 `_start_buffer(direction=
   "rollback")` returns a reason and `cmd_ROLLBACK_ASSIST_ON` raises "rather than pulling
   unassisted". Right for ACE 2, wrong for a unit that lets go when idle. Proposed: the hook is
   inert on a unit that does not clamp when idle, with a profile capability that says so by name.
2. Gap: ACE 1 never gets feed assist while printing (`assist_mode` defaults to disabled for it and
   `_buffer_required` is false). Most other projects run feed assist on ACE 1 while printing. Owner
   decision. If enabled, add the ~5 mm pull-back after each assist stop.
3. Difference, not a defect: after tip shaping ACE 1 unloads in alternating extruder/ACE steps
   ("pairs"). Others retract with the extruder first and then send one long unwind. Ours should
   work but is slow and has simulator coverage only.
4. Already right: the ACE 1 profile declares no rollback assist, no travel measurement, and no
   assist required while loading; the unload confirms assist off before tip shaping.

First question for any ACE 1 tester: with the unit idle, how far can the extruder push filament
back before it binds? Target: the recipe's 87 mm pull plus the remainder.

Decisions (owner, 2026-11-28) and what was changed:

- Finding 1: the rollback hook is inert on a unit that has no rollback assist and lets go when idle.
- Finding 2: an ACE 1 runs feed assist while printing; `assist_mode: buffer` is now the default for
  both generations (`disabled` still turns it off). Assist is on through the load purge and for as
  long as a print is active, off when idle, exactly as on an ACE 2.
- Not done: the ~5 mm pull-back after each assist stop. The stop path also runs during faults and
  aborts, so a motion there needs its own design. An unload already follows the stop with a retract;
  the exposure is a stop at a pause or at the end of a print.

Neither change has run on an ACE 1.
