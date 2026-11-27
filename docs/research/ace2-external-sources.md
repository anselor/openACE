# Anycubic ACE 2 Pro — External Behaviour & Semantics Reference

Compiled 2026-09-29. Scope: everything *beyond* the raw protobuf schema (already captured at
`acesrc/ace2-pro.proto`) that public sources document about ACE 2 Pro **behaviour** — modes, state
machines, error triggers, sensor semantics, host driver logic, firmware differences, quirks.

**Evidence tags:** `[DOC]` explicitly documented/asserted by a source · `[FW]` derived from firmware
disassembly/decompilation analysis · `[CODE]` inferred by reading a host driver's source · `[OBS]`
reported hardware/field observation · `[INFER]` the source's own admitted inference, not a direct
read.

**Source reliability note (important):** Two primary sources disagree substantially, and the
disagreement matters for anyone implementing against this unit:

- **hakimio's gist** (`ACE2-firmware-analysis.md`, firmware `V1.1.31`) is the earlier, less detailed
  analysis. Its **web-rendered summary (via an LLM fetch tool) asserted specifics — hardcoded
  buffer-sensor table addresses `0x08019560`/`0x08019570`, "speed/length ignored, hardcoded to
  unbounded/50mm/s" for modes 2/3, a `FEED_ERROR` trip formula — that do NOT appear anywhere in the
  actual gist markdown file.** Those specific claims were cross-checked against the raw file
  (downloaded directly via the GitHub Gist API, see `acesrc/raw/ACE2-firmware-analysis.md`) and are
  **absent**. They happen to be independently confirmed by Simon-CR's later, much more rigorous
  disassembly (see below), but they are **not sourced from hakimio's document** — treat any citation
  of "hakimio: mode 2/3 buffer-gating detail" with suspicion unless corroborated elsewhere in this
  table. This is flagged wherever relevant.
- **Simon-CR's `ace2-pro-firmware-research`** repo is the authoritative, actively-corrected source:
  multiple documents contain explicit dated corrections to the *repo's own* earlier claims (and to
  hakimio's), each with a stated reason and re-verification. Where Simon-CR and hakimio conflict,
  Simon-CR's later analysis is treated as controlling and hakimio's claim is marked superseded.
- The **multiACE** host driver (`decay71/multiACE`, mirrored verbatim at `Godless50/multiACE` — same
  repo content, treated as one source) is a large (20k-line) production Klipper driver built by a
  third party (not Simon-CR, not hakimio) with its own field observations in code comments, cited as
  `[CODE]`/`[OBS]` per comment.

All raw source files are saved under `acesrc/raw/`:
`ACE2-firmware-analysis.md`, `ace2-pro-shell.py`, `ace2-pro_gist2.proto` (hakimio); `simoncr/*.md`
(Simon-CR docs, mirrored 1:1 off `github.com/Simon-CR/ace2-pro-firmware-research`); `multiace/*.py`
(decay71/multiACE host driver).

---

## 1. Transport & framing

| Claim | Evidence |
|---|---|
| CH343 USB-UART, 230400 baud, 8N1 | [DOC] hakimio `ace2-pro-shell.py` L6-9; [FW] Simon-CR confirms via `UART4` config, `BRR` value — ACE2-firmware-analysis.md L424-429 |
| Frame: `FF AA [flags][seq_lo seq_hi][cmd][len][protobuf][crc16_lo crc16_hi] FE` | [DOC]/[FW] both hakimio gists agree; Simon-CR restates identically (05-protocol-notes.md doesn't repeat but 07-subsystems-and-safety.md §6 references ADDR/TYPE/CMD/LEN/PAYLOAD layout) |
| CRC-16/Kermit, poly 0x8408, init 0xFFFF, over flags..payload | [DOC]/[FW] hakimio (both gists); confirmed independently in Simon-CR's own tooling (`crc16_kermit` reproduced identically in `ace2-pro-shell.py`) |
| Byte 3 ("SEQ") is actually a **static bus address**, compared for equality, never incremented; TYPE field (2 bytes) is an opaque, echoed request id | [FW] Simon-CR 07-subsystems-and-safety.md §6. **This contradicts hakimio's framing**, which calls it a "sequence counter" that "must increment on each frame" (ACE2-firmware-analysis.md L457, L468-469) and describes an ASSIGN-time handshake that sets an incrementing expected-seq. Simon-CR's read is from disassembly of the same firmware version (V1.1.31) and is more detailed; treat hakimio's "must increment" claim as **superseded/likely wrong**, though not explicitly reconciled by either source — flagged contradiction, not resolved. |
| Daisy-chain DISCOVER back-off: 0-40 units random (seeded from UID) vs fixed 5-unit back-off for all other commands | [FW] Simon-CR 07-subsystems-and-safety.md §6 |
| Nothing persisted — device address resets to 0 every power cycle; enumeration must be repeated | [FW] Simon-CR 07-subsystems-and-safety.md §6 |

---

## 2. `FEED_OR_ROLLBACK` (cmd 8) — the four modes

| mode | name | status_detail set | admitted when slot is | what length/speed mean |
|---|---|---|---|---|
| 0 | feed | `feeding` (1) | `ready`, `assisting`, or any error ≥0x7F | `length` mm forward at `speed` mm/s, real parameters |
| 1 | rollback | `unwinding`/`rollback` (2) | `ready`, `rollback_assisting`, or any error | `length` mm backward at `speed`, real parameters |
| 2 | feed assist | `assisting` (3) | `ready` or any error | **`length`/`speed` you send are IGNORED** |
| 3 | rollback/unwind assist | `rollback_assisting` (4) | `ready` or any error | **`length`/`speed` you send are IGNORED** |

- **Handler validation** `index ≤ 3`, `speed ≤ 100`, `mode ≤ 3`, else `PARAM_ERROR`. [FW] Simon-CR
  05-protocol-notes.md, handler `0x0800B578`.
- **Assist modes hardcode the move**: the ASSISTING handler (`0x0800A324`) issues
  `sub_800ECE8(slot, feed, 0xFFFFFFFF, 50)` — **length = unbounded (0xFFFFFFFF), speed = 50 mm/s
  fixed**, regardless of what the request specified. [FW] Simon-CR 05-protocol-notes.md
  "Buffer gating" section and 08-motion-and-preload.md §5, both citing the same handler address.
  This is the claim hakimio's *rendered summary* asserted but the *raw gist text* does not contain —
  Simon-CR is the actual documented source for it.
- Mode 3 (`rollback_assisting`, "unwind assist") was **not** hakimio's own first documented
  contribution per se in the gist text examined — Simon-CR's repo explicitly credits hakimio's
  separate `SnapmakerU1-Extended-Firmware` `ace-2` branch (`ace2_protocol.py`,
  `FEED_MODE_UNWIND_ASSIST = 3`, committed 2026-08-09) as prior art, with a dated correction
  retracting an earlier claim of independent discovery. [DOC] Simon-CR 05-protocol-notes.md
  "Correction (2026-08-31)". Mode 3 is **absent from the mainline Kobra-S1/ACEPRO driver** — that
  project only implements `start_feed_assist`/`stop_feed_assist` (mode 2 semantics), no reverse
  assist. [DOC] same section.
- **`UNWIND_ASSIST_SPEED = 0` sent by hakimio's driver still produces motion** — independent field
  corroboration that the speed parameter never reaches the motor for assist modes. [OBS] Simon-CR
  05-protocol-notes.md, attributed to hakimio.
- Speed range is **0-100 mm/s** commandable (validated ≤100); actual max driven speed for
  non-assist modes corroborated via a separate derivation: `UPDATE_SPEED` sets a PID setpoint of
  `speed / 1.457661`, control loop runs at 100 ms tick, so 100 mm/s is the practical ceiling.
  [FW] Simon-CR 08-motion-and-preload.md §1.
- Motors are **DC gearmotors under closed-loop PID** (TIM2 18 kHz PWM, gains 3.5/10.5 below
  11 mm/s and 1.0/1.0 above), **not steppers** — despite `GetFeedInfo.steps` being named "steps".
  [FW] Simon-CR 08-motion-and-preload.md §1.
- A genuine `length == 0` on a feed or rollback (modes 0/1) is a no-op that still emits the
  completion event — zero steps commanded, terminates on first capture pulse. [FW] Simon-CR
  08-motion-and-preload.md §5.
- **Two operation ("op") channels** exist in the firmware; an active assist holds one indefinitely
  (10 ms poll loop exiting only when the slot leaves the assist state, or after the 4000 ms
  no-movement timer). With assist active, a concurrent request on the remaining channel is refused
  immediately (`FORBIDDEN`). [FW] Simon-CR 09-error-states-and-jam-detection.md §6.

### `ready` does not mean "assist is off" — a documented trap

The ACE 2 toggles a slot between `assisting` and `ready` depending on whether the toolhead is
*currently* pulling filament. On a slot whose assist was already armed, `ready` means **armed but
momentarily idle**, not disarmed. A host that treats `ready` as "safe to re-arm" and polls/re-arms on
it fires `start_*_assist` ~4×/sec and eventually gets `FORBIDDEN` (RespCode 2) because the running
assist still holds the one free op channel. **Correct approach: track assist-armed state on the
host; re-arm only on explicit stop, an error state, or a deliberate direction change.**
[OBS]+[FW] Simon-CR 05-protocol-notes.md "Correction (2026-08-31): `ready` does not mean..." —
mechanism (`FORBIDDEN`) is [FW]; the toggling behaviour itself is credited to hakimio's driver
observation ([OBS]).

---

## 3. Buffer sensors and how they drive assist (CHn_BUF_RST / CHn_BUF_BACK / CHN_BUF_FEED)

| Sensor | KeyIndex | Table address | Gates |
|---|---|---|---|
| CH{1-4}_BUF_RST | 2, 6, 10, 14 | `0x08019560` | **Mode 2 stop condition** |
| CH{1-4}_BUF_BACK | 3, 7, 11, 15 | `0x08019570` | **Mode 3 stop condition** |
| CHN_BUF_FEED | 16 | shared, not per-lane | Used in the deficit-check tangle/stuck disambiguation, and in the assist-error double-assert path (see §4) |

[FW] Simon-CR 05-protocol-notes.md "Buffer gating: the in-line buffer is a *stop* condition" —
runner at `0x0800A0B0`, 10 ms cycle, active flags at `0x20001A14 + 4·KeyIndex + 1`.

- **Mode 2 (feed assist)** = "feed until the buffer is compressed forward (BUF_RST trips), wait,
  resume when the extruder takes filament (buffer relaxes)." **Mode 3 (rollback assist)** = "rewind
  until the strand goes taut (BUF_BACK trips), wait, resume when slack appears." [FW] Simon-CR,
  same section, "Measured behaviour, confirmed by hand on the buffer."
- **Both assist modes are unconditional motion commands on a free strand.** If nothing holds the
  strand (disconnected bowden, open idler), neither stop condition is ever seen, and the mode runs
  continuously (mode 2 feeds forever, mode 3 rewinds forever). [OBS]/[FW] same.
- **Buffer channels (BUF_RST, BUF_BACK, CHN_BUF_FEED) are consumed only by polling, never by
  interrupt/event** — the firmware has exactly **one** registered sensor callback in the whole
  image, for the four INSERT channels (mask `0x1111`). [FW] Simon-CR 08-motion-and-preload.md §6.
- **The four EMPTY channels (KeyIndex 1, 5, 9, 13) are stubbed to constant 0** in this firmware
  build — the level function always returns 0 and the jump table sends them to a bare return. **They
  can never generate an event; the ACE MCU has no per-lane runout detection in this firmware.** Any
  runout detection must come from a toolhead sensor. [FW] Simon-CR 08-motion-and-preload.md §6 — an
  important quirk not present in either hakimio document or the raw proto/schema.
- Sampling: one task polls all 17 channels every 10 ticks; debounce = 2 consecutive identical
  samples (10-20 ms latency). INSERT channels are ADC with hysteresis (defaults 600/1100 mV trip
  points at 30%/70% of band, one-pole IIR α=0.2, calibratable via `LINEAR_KEY_CALIBRATE`); buffer
  channels are plain active-low GPIO. [FW] Simon-CR 08-motion-and-preload.md §6.

### Two motion paths fire with no host command at all

1. **INSERT rising edge** → firmware auto-starts a **preload** (see §6).
2. **INSERT falling edge** → firmware auto-stops motion, when the lane is FEEDING/ROLLBACK or in
   error 0x81/0x82.

[FW] Simon-CR 08-motion-and-preload.md §6.

---

## 4. The "assist error" real trigger, and the disarm-timing controversy

Two mechanisms exist in the firmware, and sources initially conflated them; Simon-CR's own repo
contains a dated correction distinguishing them:

1. **The buffer double-assert path (the one that actually fires in practice).** The filament task
   polls `CHN_BUF_FEED == 1 && BUF_BACK == 1` (both buffer switches asserted at once); when true it
   runs a motion helper and then sets slot status to **0x83 ASSIST_ERROR**. With the toolhead
   stopped and the ACE still pushing filament into the tube, this double-assert condition is reached
   in **well under a second**. [FW] Simon-CR 08-motion-and-preload.md §6, 09-error-states-and-jam-detection.md §1 (state 131 row); corroborated in the field by hakimio's driver comments: **"the ACE 2 emits ASSIST_ERROR about ~1 second after the toolhead stops pulling."** [OBS] credited to hakimio via Simon-CR 05-protocol-notes.md "Correction (2026-08-31): assist error arrives in about a second, not four."
2. **The MCU-side continuous-assist timer, 4000 ms** (`0x0800A40C`, comparing `cont_assist_time` at
   `0x200014CC`). This is real but is a **later backstop that only decides the outcome when the
   buffer never double-asserts at all** (a genuinely free/disconnected strand) — in normal operation
   with a strand actually threaded, the buffer double-assert fires first and this timer never gets
   the chance to. [FW] Simon-CR 08-motion-and-preload.md §5, with an explicit self-correction: an
   earlier version of the same document had presented the 4 s figure as the number to design
   against, which the authors flag as wrong by "roughly 4×."

**Contradiction with the multiACE host driver.** The `decay71/multiACE` driver's own code comments
assert flatly: `"ACE 2 Pro FW 1.1.31 disarms FA after ~4 s with no extruder pull"` and builds its
re-arm-gating logic (`FA_EXTRUDE_IDLE_GRACE = 2.0`) around that 4 s figure, describing the resulting
"~5 s arm→assist→fw-disarm→rearm loop" as the observed failure mode. [CODE]/[OBS]
`acesrc/raw/multiace/ace.py` L270-278. This is **not reconciled** with Simon-CR's later ~1 s finding
in any source reviewed — either multiACE's author observed the "free strand" 4 s backstop case
specifically (plausible on a parked/non-extruding head, which is exactly the scenario the comment
describes — no filament being consumed, buffer never double-asserting), or the two are simply
describing different physical conditions. **Practical takeaway for implementers: design against the
faster ~1 s bound (buffer double-assert) whenever the strand is actually loaded and gripped; the 4 s
bound only applies to a genuinely free/disconnected strand.**

- No forward extruder move should happen while mode 3 is armed — pushing creates slack, the ACE
  immediately rewinds it, and the feeder fights the toolhead nip. [FW]/[INFER] Simon-CR
  05-protocol-notes.md.
- Demonstrated recovery technique: mode 3 armed (speed argument irrelevant) + plain extruder
  retracts at a a normal rate clears a toolhead entry sensor with no tandem synchronisation needed —
  because under mode 3 the ACE can only take up slack, never push, so it tracks the extruder
  1:1 when the strand is gripped in the nip. [OBS] Simon-CR 05-protocol-notes.md "Why mode 3 is
  useful."

---

## 5. Slot state machine (`SlotState`) — triggers and clearing

| Value | Name | What actually sets it | Reachability |
|---|---|---|---|
| 0x00 | READY | default/idle | — |
| 0x01 | FEEDING | mode-0 active | — |
| 0x02 | ROLLBACK | mode-1 active | — |
| 0x03 | ASSISTING | mode-2 active (but see "ready≠off" trap above — device also drops back to `ready` when idle-but-armed) | — |
| 0x04 | ROLLBACK_ASSISTING | mode-3 active | — |
| 0x05 | PRELOADING | auto-preload running (INSERT edge or Cmd 8-triggered) — "intent flag set on the switch edge even if the motor never ran" per hakimio's *rendered* summary; not independently re-verified against raw hakimio text, but consistent with Simon-CR's own preload description | — |
| 0x81 (129) | FEED_ERROR | set at `0x0800A28E`; deficit-check trip (`|Δcommanded−Δencoder| > error_length×1.2342`) during a **commanded feed** (mode 0), or during auto-preload after its first 300 mm | reachable |
| 0x82 (130) | ROLLBACK_ERROR | same deficit-check code path, but **the feed-check bypass flag is set for the entire duration of any rollback** (mode 1), so the trip condition can never be reached during a rollback | **[FW] UNREACHABLE in V1.1.31** — Simon-CR 09-error-states-and-jam-detection.md §1, "130 is unreachable too" |
| 0x83 (131) | ASSIST_ERROR | `CHN_BUF_FEED==1 && BUF_BACK==1` double-assert (see §4); also set at `0x0800A4EC`/`0x0800A62A` | reachable, fires ~1s after toolhead-idle-while-feeding |
| 0x84 (132) | PRELOAD_ERROR | same deficit-check trip, observed during auto-preload | reachable |
| 0x85 (133) | STUCK_ERROR | deficit tripped while `CHN_BUF_FEED` **inactive** — computed internally, but... | **[FW] never actually written to the slot status word** in V1.1.31 — see below |
| 0x86 (134) | TANGLED_ERROR | deficit tripped while `CHN_BUF_FEED` **active** — computed internally, but... | **[FW] never actually written to the slot status word** in V1.1.31 — see below |
| 0x87 (135) | MOTOR_ERROR | motion-done event never arrived **and** the remaining-step counter did not change across a full 3 s window | reachable, set at `0x0800AE1C` |

### Critical finding: STUCK_ERROR (133) and TANGLED_ERROR (134) can never reach the host over the wire in V1.1.31

`0x08009E88` computes and writes 133/134 into the **feed-check object's own error field**
(`obj+0x30`) — **not** into the slot status word (`dword_20001000[slot]`). The operation handlers
that actually publish slot status subsequently overwrite that with **129** (FEED_ERROR, for a feed
context) or **132** (PRELOAD_ERROR, for a preload context) instead. Simon-CR states this was
"verified exhaustively: every `#129`…`#135` immediate in the image was enumerated, every caller of
the arbitrated status setter checked, and the only direct status writes are the task tails." **Any
host-side logic that branches specifically on 133/134 vs 129/132 is operating on dead codes in this
firmware version.** [FW] Simon-CR 09-error-states-and-jam-detection.md §1. This directly contradicts
the implication in both the reconstructed proto and hakimio's summary tables that these are
independently reachable states — **the enum values exist and are computed, but the wire-visible slot
status can only ever show 129/130/131/132/135**, of which 130 is separately unreachable (see above).
So effectively **only 129, 131, 132, 135 are reachable slot-status values in V1.1.31.**

### Error recovery

- `STOP_FEED_OR_ROLLBACK` (cmd 9) does **not** clear most error states:

  | status | what STOP actually does |
  |---|---|
  | 1, 2 (feeding/rollback) | motor stop only; status left as-is |
  | 3, 4 (assisting) | status → 0, but **no motor stop call** |
  | 5 (preloading) | clears only if it was exactly 5 |
  | 129, 130 | motor stop only; status **stays** 129/130 |
  | 131, 133, 134, 135 | **nothing at all happens** |
  | 132 | not cleared |

  [FW] Simon-CR 09-error-states-and-jam-detection.md §5, core dispatcher at `0x0800B1BE`.
- **The only actual recovery mechanism is starting a new operation on that slot** —
  `FEED_OR_ROLLBACK` explicitly admits every mode when `status >= 127` (error states), and the
  status setter stores unconditionally over any status with bit 7 set. A power cycle also clears
  state. **There is no dedicated clear-error command.** [FW] Simon-CR, same section.
- hakimio's summary (gist) additionally describes host-side (gklib/`FilamentHub`) recovery
  behaviour: **the printer pauses immediately on error; no automatic retry; user must resume via
  M24/UI; `update_status` observes the slot returning to IDLE/READY and clears the internal error
  flag.** This is a **host-driver-level** (gklib) behaviour claim, not an ACE-MCU-level one — it
  describes how the Kobra S1 firmware reacts to an ACE error, distinct from what clears the ACE's
  own slot-status register. [DOC] hakimio ACE2-firmware-analysis.md §1 "Error Handling", raw text
  confirmed (not just the earlier web-rendered summary — this section IS present verbatim in the
  actual gist file, lines 31-76).
- hakimio's gist additionally claims: sending `STOP_FEED_OR_ROLLBACK` then a new
  `FEED_OR_ROLLBACK` resets ACE state machine to IDLE "on a successful stop" (ACE2-firmware-analysis.md
  L73-75) — **this is contradicted by Simon-CR's disassembly-level finding above**, which shows STOP
  does nothing to error states 131/133/134/135 and only resets the *busy flag*, not the status word,
  for 1/2/129/130. Flagged as a **direct contradiction between the two sources**; Simon-CR's claim is
  disassembly-verified ([FW], with explicit code addresses) and should be preferred.
- The "post-STOP window" (an apparent 20-30 s lockout after STOP, previously attributed to a timer)
  is explained by Simon-CR as **not a timer at all** — it results from two provable races: (1) a
  pre-dequeue race where STOP arrives before the filament task dequeues the job, so it "stops" a
  motor not yet running and the original move runs to completion (window = remaining move time), and
  (2) a 200 ms setup-race window inside `sub_800ECE8` where the running flag isn't set yet and a STOP
  landing there is silently dropped. **Actionable guidance: poll `GET_STATUS` until slot status
  returns to 0 rather than assuming STOP took effect, and never issue STOP within ~250 ms of the
  `FEED_OR_ROLLBACK` that started the move.** [FW] Simon-CR 09-error-states-and-jam-detection.md §6,
  07-subsystems-and-safety.md "STOP_FEED_OR_ROLLBACK (cmd 9)".
- **`decay71/multiACE`'s own code independently corroborates a related but distinct firmware
  behaviour: "V2 FW 1.1.31 rejects in-place mode transitions with error_2 [FORBIDDEN]. The slot must
  be in `ready` before the new mode dispatch is accepted,"** with a **5-30 ms post-stop settling
  window** — if the gap between a SEND-stop and the next SEND-mode-set falls inside that window, V2
  still returns error_2, and the driver retries after a 50 ms reactor dwell. [CODE]/[OBS]
  `acesrc/raw/multiace/ace.py` L7395-7402. This is consistent with (and adds a concrete numeric
  window to) Simon-CR's "STOP is racy" finding above, from an independent field-tested driver.

---

## 6. Preload / auto-load on insertion

- **Preload is fully autonomous and firmware-driven, not host-commanded.** On a clean INSERT 0→1
  edge (the only sensor event the firmware handles via interrupt/callback) the firmware sets the
  slot to PRELOADING and queues a job, gated by: the paired lane (shares an RFID reader) must be
  READY/PRELOADING/error, the own lane must be READY (unless already in error), and the lane's RFID
  reader must not be in state 8. [FW] Simon-CR 08-motion-and-preload.md §2.
- The preload job is a **12-state machine polled every 50 ms**, with hardcoded FP constants:
  - **1700 mm at 50 mm/s** feed budget = **34 seconds of continuous feed** max.
  - **400 mm** park datum (where it retracts back to on completion).
  - **750 mm** ceiling when printer status is 0 → stop immediately.
  - **1100 mm** ceiling in one intermediate state (state 8) → delay 2 s, then stop.
  - On completion, if printer status is non-zero, it **retracts back to the 400 mm datum**:
    `rollback(|distance| − 400)`.
  - [FW] Simon-CR 08-motion-and-preload.md §2, constants read at specific literal-load addresses.
- **`SET_PRINTER_STATUS` materially gates preload behaviour** (this is a real functional effect,
  not just a display flag — see §7 for the *rest* of what it does, which is much narrower): at
  status 0, preload is capped at 750 mm and does **not** retract to the 400 mm datum; non-zero
  enables the 1100 mm ceiling and the retract-to-datum step. Simon-CR notes "that effect is not
  documented anywhere else." [FW] Simon-CR 08-motion-and-preload.md §2.
- **Real-world incident causally linked to this**: a preload that never receives a terminal RFID
  state runs its full 34 s feed budget, then retracts 1300 mm (26 s) — **~60 s of continuous motion
  past the intended park point** — matching a field-observed "~64 seconds past the hub" event that
  caused a lane collision. Simon-CR explicitly labels the *bounds* as PROVEN and the *causal
  attribution* to this specific incident as "strong inference," not proven. [FW]+[INFER] Simon-CR
  08-motion-and-preload.md §2.
- **Tagless vs. unreadable spool behave differently** because there are only **two RFID readers**
  (lane pairs 0/1 and 2/3 share one reader each: `reader = lane >> 1`), with two different retry
  caps in the RFID state machine (a 200-iteration blocking inner loop during tag search that resets
  on any successful select and only exits after 1000 ticks; a separate 49-attempt cap in later
  states that silently stops without changing state past 49). With no tag, selects fail fast and the
  reader reaches a state the preload machine treats as terminal (feed ends early); with an
  undecodable tag, the card keeps answering, the loop only exits on its 1000-tick timer, decode
  fails repeatedly, and the reader parks in a state the preload machine never accepts as terminal —
  so the feed runs its full 34 s budget. Simon-CR flags the "gives up fast" half as resting on select
  *timing* rather than a proven distinct code path — an honest caveat. [FW]/[INFER] Simon-CR
  08-motion-and-preload.md §2.
- hakimio's summary claims (per the rendered WebFetch output only — **not verified in the raw gist
  text**, treat as unconfirmed unless corroborated) that "stock firmware will refuse to
  preload/feed an inserted spool if its paired sibling is busy moving." This is **consistent** with
  Simon-CR's documented guard ("the paired lane must be READY/PRELOADING/error") but was not found
  verbatim in hakimio's actual raw markdown file — likely the WebFetch summarizer's own paraphrase of
  material actually documented by Simon-CR, or genuinely present elsewhere in gklib that neither raw
  source excerpted. Marked low-confidence provenance.

---

## 7. `SET_PRINTER_STATUS` (cmd 20) — narrower effect than widely assumed

- **It is effectively a boolean** — the boot normaliser clamps any value >1 down to 1. [FW]
  Simon-CR 07-subsystems-and-safety.md §3.
- **It does NOT change feed behaviour, assist, motor speeds, error handling, or any timeout** in
  general — Simon-CR states this was checked via "exhaustive enumeration... one writer, one boot
  normaliser and five readers." [FW] Simon-CR, same section.
- What it **does** gate: (a) the preload ceiling/retract-to-datum behaviour described in §6, and
  (b) **RFID re-read policy and remaining-length reporting** — with status non-zero, filament
  movement events queue an RFID re-read and a length report to the host, and the remaining-length
  recompute runs; with status 0, these are suppressed. [FW] Simon-CR 07-subsystems-and-safety.md §3.
- Practical consequence of never sending it: ACE stops re-reading tags on filament motion, so spool
  identification and remaining-length tracking degrade over time — **but nothing safety-related
  changes.** [FW]/[INFER] Simon-CR.
- hakimio's shell.py / gist both simply describe it as "Notify ACE of current printer state" /
  "triggers RFID background scanning flag at `0x20001E60`" — consistent with, but far less detailed
  than, Simon-CR's finding. [DOC] hakimio ACE2-firmware-analysis.md L559 (command table);
  ace2-pro-shell.py L517.

---

## 8. `SET_SLOT_STATUS` (cmd 17) and `SET_MATERIAL_NAME` (cmd 18) — a flash-wear hazard

- Both commands write to the same persistent NVM settings block (`0x08006800`-`0x08007FFF`,
  primary+backup copies, 1064 bytes + CRC16 each) that also holds `check_length`/`error_length`,
  key-calibration pairs, the printer-status byte, and per-slot filament state.
- **A commit is two full 2 KB page erases plus two 1064-byte programs, interrupts masked ~40 ms, no
  journal, no wear-levelling, no compare-before-write — and both the primary and backup copies erase
  in the same commit, so the redundancy gives no protection against wear.**
- **These two commands' "debounce" counter is pre-loaded (200) past its own flush threshold (151)**
  — so **every call commits within ~10 ms, even when the value is unchanged.** STM32F1 flash
  endurance is ~10,000 cycles/page. **A macro that re-asserts slot status on every toolchange will
  destroy the settings pages.** [FW] Simon-CR 07-subsystems-and-safety.md §2 — this is a
  significant operational hazard absent from either hakimio document.
- `SET_PRINTER_STATUS` is, by contrast, change-gated and safe to call repeatedly. [FW] same.
- **`SET_MATERIAL_NAME` supports only slot indices 0 and 1; `SET_SLOT_STATUS` only indices 0, 1,
  and 2.** [FW] Simon-CR 07-subsystems-and-safety.md §7 — a hard, undocumented-elsewhere index
  restriction.
- Material names are character-filtered (`if ((c - 0x30) >= 0x4B) c = 0`): space, `-`, `+`, `_` are
  silently zeroed. **Read-after-write is stale**: `GET_MATERIAL_INFO` reads the flash copy while
  `SET_MATERIAL_NAME` writes SRAM. [FW] Simon-CR, same section.

---

## 9. `SET_FEED_CHECK` (cmd 19), `check_length`/`error_length` — semantics, and a major correction

**This is the most consequential disagreement between hakimio and Simon-CR.**

### hakimio's model (from the raw gist text, confirmed present — ACE2-firmware-analysis.md §4)

- `check_length` = "minimum encoder reading required to pass" (a pass threshold).
- `error_length` = "commanded feed distance at which the check is evaluated" (an evaluation
  checkpoint).
- Evaluation: after commanding `error_length` mm, sample encoder; expected = `error_length ×
  1.2342`; **if `encoder_count < check_length` → FEED_ERROR (0x81).**
- Defaults `check_length=100, error_length=90` (bytes `0x64`/`0x5A`), set by gklib
  `initializeDevice`.
- Guidance given: "decrease `check_length` to widen the slip tolerance" — i.e. treats `check_length`
  as the pass floor and `error_length` as fixed evaluation point.
- Tuning example given: `check_length=80, error_length=90`.

### Simon-CR's model (disassembly of `sub_8009D74`, described as "the most consequential correction
in this document, because tuning advice built on the older reading is actively wrong")

- It evaluates when the **motor-side (commanded)** distance has advanced by `check_length × 1.2342`
  mm since the last checkpoint — i.e. **`check_length` sets the evaluation INTERVAL, not a pass
  floor.**
- The test is **`|Δcommanded − Δencoder| > error_length × 1.2342`** — a **slip/disagreement
  comparator between two sensors**, not an absolute-distance threshold against one sensor.
- The result on trip is **0x85 STUCK or 0x86 TANGLED** (depending on `CHN_BUF_FEED`) — **not**
  0x81 FEED_ERROR directly (though as noted in §5, 133/134 never reach the wire and get remapped to
  129/132 by the calling context).
- **So lowering `check_length` tightens the evaluation interval — it does NOT widen tolerance.
  Raising `error_length` widens tolerance.** This is the **opposite implication** of hakimio's
  guidance for `check_length`.
- Bounds are strict: `check_length ∈ [3, 254]`, `error_length ∈ [3, check_length]`,
  `error_length ≠ 255`. **hakimio's own tuning example (`check=80, error=90`) would be REJECTED by
  the firmware**, because 90 > 80 violates `error ≤ check`. [FW] Simon-CR
  07-subsystems-and-safety.md §7.
- The check is **skipped entirely** during rollback (mode 1 — bypass flag set for the whole move)
  and during **both feed-assist modes (2/3)** (bypass set at `0x0800A438`) — **it only ever applies
  to commanded feed (mode 0) and auto-preload (after the first 300 mm).** **Practical implication:
  the feed check gives no protection during printing**, because printing runs on assist. [FW]
  Simon-CR 09-error-states-and-jam-detection.md §2.
- **Boot-time clamp / defaults correction**: a bad `check_length` in {0,1,2,255} resets to
  `check=3, error=10` — Simon-CR notes a **published description elsewhere says `error_length`
  resets to 10 in the *second* branch too, but disassembly shows it actually loads `error=255`
  (the disabling sentinel) via a `mov.w r1,#255` reload** — so a factory-fresh/erased unit boots
  with `check=3, error=10` (a 3.70 mm window with 12.34 mm tolerance — since deficit can never
  exceed the window, **the check is completely inert** on such a unit), while a unit paired with a
  real Anycubic host holds the "true" defaults 100/90. **There is no factory-defaults writer and no
  getter — values cannot be read back over the protocol once set.** [FW]
  09-error-states-and-jam-detection.md §3.
- Recommended tuning method (empirical, not from a formula): use `GET_FEED_INFO` (cmd 76) to log
  `|length − decoder|` drift over a real load sequence at real speed with the extruder engaged, then
  set `error_length ≈ 2 × worst_drift_mm / 1.2342` and `check_length ≈ 2 × error_length`. [INFER]
  Simon-CR 09-error-states-and-jam-detection.md §4.

**Resolution guidance for implementers:** Simon-CR's model is disassembly-derived with an explicit,
detailed pseudocode reconstruction and stated verification method; hakimio's is asserted without a
comparable pseudocode trace in the raw gist text. **Prefer Simon-CR's model** (interval + symmetric
slip comparator) over hakimio's (pass-floor + fixed checkpoint) wherever they conflict.

---

## 10. `GET_FEED_INFO` (cmd 76) — steps/length/decoder semantics

| Field | Meaning | Units | Notes |
|---|---|---|---|
| `steps` | motor-side (commanded) distance for the lane's current/last move | mm-equivalent (converted from raw step count) | **Over-reports by a constant +6**: the underlying helper adds 0.5 mm before returning and the handler multiplies straight back by the scale constant 12.34855. [FW] Simon-CR 08-motion-and-preload.md §3 |
| `length` | commanded distance | mm | motor-side, same source data as `steps` |
| `decoder` | filament-encoder-measured distance | mm | **physical filament movement**, not motor rotation; genuine ground truth of whether the strand actually moved |

- Motor "steps" scale: **12.34855 steps/mm** (`18/1.457661`), via TIM4 input capture (falling edge).
  Filament encoder scale: **1.2342 mm/count**, via TIM1/TIM8/TIM3/TIM5 in ×4 quadrature. **These are
  two independent, differently-scaled sensors** — a correction to earlier public analysis that
  conflated them. [FW] Simon-CR 08-motion-and-preload.md §1.
- **There is no odometer.** Every length register is per-operation: `sub_8009D2E` runs at the start
  of every move and **zeroes both the extension counter and the raw timer count**; the stop method
  disables the update interrupt so wraps aren't even counted while idle. So counters reset to zero
  at the start of each burst/move, matching the task's expected "counters resetting per burst"
  semantics. [FW] Simon-CR 08-motion-and-preload.md §3.
- Sign/overflow handling: `dword[0x20001E68 + 4·lane]` is a 16-bit overflow extension maintained by
  the four `TIMx_UP` ISRs; **signed position = `TIMx->CNT + ext[lane]`**. A ~0.0015%-per-wrap
  under-read exists from an off-by-one in wrap accounting (irrelevant for single moves); `CNT` and
  `ext` are read non-atomically at six call sites, so a wrap landing between the two reads can
  produce a one-shot ±65535-count glitch. [FW] Simon-CR 08-motion-and-preload.md §3.
- **Correction to earlier public analysis (explicitly, by Simon-CR)**: "EXTI0 (PA0) = encoder pulse
  interrupt" is **wrong** — EXTI0 is a soft-PWM/ramp handler driving `GPIOC->BSRR`, unrelated to the
  encoder extension; PA0 is actually `TIM5_CH1`, one of the quadrature encoder inputs. This directly
  contradicts a claim present in hakimio's second gist / proto comments region (implied by the
  earlier EXTI0 framing in the general reverse-engineering community, per Simon-CR's own framing of
  it as a correction to prior public work — not necessarily hakimio specifically, but the claim
  circulated). [FW] Simon-CR 08-motion-and-preload.md §3.
- Healthy retract spans reportedly measure ~87-101% of commanded distance, per hakimio's *rendered*
  summary — **not independently confirmed in the raw gist text reviewed**; treat as unconfirmed
  provenance (possible WebFetch embellishment, consistent with the pattern noted in the Sources
  Note above).
- `get_and_record_feedinfo` (gklib, `0x62a998`) logs raw `[idx] steps,length,decoder` values to a
  circular diagnostic buffer but **does not itself evaluate any threshold** — the host only logs;
  the FEED_ERROR/deficit transition is entirely internal to the ACE MCU. [DOC]/[FW] hakimio
  ACE2-firmware-analysis.md §4 (raw text confirmed present, L256-259).

---

## 11. `feed_assist_count` and `cont_assist_time` (from `GET_STATUS`/`StatusResponse`)

- `GET_STATUS` (cmd 6) response has **nine fields; the dryer submessage is omitted entirely when the
  dryer is idle**. There is **no odometer and no motor data** in this response — Simon-CR
  specifically notes `feed_assist_count` and `cont_assist_time` are the two "length-looking fields"
  that are sometimes mistaken for odometry but are not. `cont_assist_time` is in **milliseconds**.
  [FW] Simon-CR 08-motion-and-preload.md §7 ("Other corrections") and 07-subsystems-and-safety.md §7.
- `FilamentStuckChecker.checkClog()` (host-side, gklib) pauses the print with `stuck_error` when it
  detects "excess `feed_assist_count`" — logged as `"filament stuck, go check ace %d filament %d
  feed_assist_count %d"`. [DOC] hakimio ACE2-firmware-analysis.md §1 (raw text confirmed, L55).
- `cont_assist_time > 8.0 s` triggers **host-side** (gklib) tangle handling: on "ACE 2.0 firmware" a
  multi-stage detector (`filament_tangle_stage` 0→1→2, pauses on stage 2); on "ACE 1.0 firmware" a
  direct pause with no staging. [DOC] hakimio, same section (raw text confirmed, L56-57). This is a
  **host-level (gklib) secondary/independent** tangle timer, distinct from the ACE-MCU-internal
  4000 ms continuous-assist timer and the ~1 s buffer double-assert path described in §4 — three
  separate tangle/stuck mechanisms exist across the stack (ACE MCU buffer double-assert ~1s; ACE MCU
  4000 ms backstop; gklib host-side 8.0 s `cont_assist_time` watch), and no source reconciles how the
  host-side 8 s figure interacts with the two ACE-side timers that would normally fire first.
  Flagged as an open gap.

---

## 12. `FilamentState` vs INSERT/EMPTY switches

- `FilamentState` enum: `EMPTY(0)`, `UNKNOWN(1)`, `IDENTIFIED(2)`, `IDENTIFYING(3)` — from the proto
  schema (already captured) and echoed by both gists and Simon-CR's own proto reconstruction.
- **This is a logical RFID-identification state, separate from the physical INSERT/EMPTY GPIO/ADC
  switches** (KeyIndex 0/4/8/12 = INSERT, 1/5/9/13 = EMPTY). No source directly documents the exact
  state-transition function tying FilamentState to the INSERT/EMPTY switches (e.g., "INSERT rising
  → FilamentState transitions to IDENTIFYING, then to IDENTIFIED/UNKNOWN on RFID read result") —
  this transition function was **not found explicitly described in any of the sources reviewed**.
  What IS documented: (a) INSERT rising triggers a firmware-autonomous preload + implicitly an RFID
  scan attempt (§6); (b) **the EMPTY channels are stubbed to always read 0 in this firmware build**
  (§3) — meaning the physical EMPTY switch cannot be relied on to independently confirm
  FilamentState=EMPTY; and (c) RFID identification result populates the SRAM cache read by
  `GET_RFID_CACHE`/`GET_FILAMENT_INFO`, which is presumably where FilamentState is derived, but the
  exact mapping (e.g., does a failed/timed-out RFID read produce UNKNOWN vs IDENTIFIED with garbage
  data?) is **unknown / not found in sources**.
- **Say-unknown explicitly**: the precise semantics distinguishing UNKNOWN from IDENTIFYING (is
  IDENTIFYING a transient state during the RFID task's read cycle, and UNKNOWN a terminal "read
  failed" state, or is UNKNOWN "never attempted"?) are **not documented in any source reviewed.**

---

## 13. `GET_SENSOR_STATE` (cmd 73) bit layout

- Returns a **17-bit mask**, bit *n* = `KeyIndex` *n* active (1) / inactive (0). Confirmed
  identically by hakimio (`ace2-pro-shell.py` `_SENSOR_NAMES` list, `decode_sensor_state`) and
  Simon-CR (07-subsystems-and-safety.md: "returns a 17-bit mask, bit n = KeyIndex n active").
  [DOC]/[FW], consistent across both sources — no contradiction here.
- Bit order: 0=CH1_INSERT, 1=CH1_EMPTY, 2=CH1_BUF_RST, 3=CH1_BUF_BACK, 4-7=CH2 (same pattern),
  8-11=CH3, 12-15=CH4, 16=CHN_BUF_FEED (shared, not per-lane).
- **Caveat from §3: bits 1/5/9/13 (the four EMPTY bits) are firmware-stubbed to always read 0** —
  the mask bit exists and is queryable, but is permanently uninformative on this firmware build.
- Some sources use the alias `GET_KEY_STATE` for the same command/response (cmd 73) — multiACE's
  driver code has a `get_key_state` method mapped to `Cmd.GET_KEY_STATE`, same numeric id.
  [CODE] `acesrc/raw/multiace/ace_protocol_v2.py`.

---

## 14. Response codes (`RespCode`)

| Code | Name | Notes |
|---|---|---|
| 0 | SUCCESS | proto3 omits zero scalars, which causes a real driver bug — see below |
| 1 | PARAM_ERROR | |
| 2 | FORBIDDEN | e.g. re-arming an already-armed assist (§2); rejecting an in-place mode transition before the pre-stop settling window elapses (§5, multiACE finding) |
| 3 | FAILED | |
| 4 | ANTICOLLISION | RFID tag collision (two tags in range of a shared reader) |
| 5 | NOTAG | (from the proto schema; not separately elaborated in behaviour sources) |
| 6 | READFAILED | hakimio's gist labels code 6 as "ANTICOLLISION" in its rendered command-response table — **this conflicts with the reconstructed proto enum** (which the task's own baseline schema lists as `READFAILED=6`, `ANTICOLLISION=4`). Given the proto was reconstructed from the same firmware's descriptor tables, the **proto enum ordering (ANTICOLLISION=4, READFAILED=6) is likely correct** and hakimio's prose table mislabeled code 6. Flagged contradiction — prefer the proto's own enum. |
| 400 | UNSUPPORTED | |

- **A real, documented driver bug**: `FILAMENT_IDENTIFY`/`GET_FILAMENT_INFO` (cmd 68) is declared in
  the (mainline Kobra-S1/ACEPRO) driver as returning a `GenericResponse` (field 1 = result code), but
  the firmware actually returns a `FilamentInfoResponse` (field 1 = **index**, field 12 = **code**).
  So the driver misreads the echoed slot index as a result code: **index 1 reads back as
  "PARAM_ERROR", index 2 as "FORBIDDEN", index 3 as "FAILED", and index 0 reads as "SUCCESS" only by
  coincidence** (proto3 omits zero scalars). Simon-CR: "Every per-slot conclusion drawn from cmd 68
  before fixing this is void — including several of ours." [FW]/[CODE] Simon-CR
  05-protocol-notes.md, closing section.

---

## 15. Command registration / availability quirks

- Registered command IDs in ACE2 MCU firmware V1.1.31: **0-20, 64, 65, 66, 68, 70-73, 75-78.**
  **Commands 67 (`DRY_TEST`), 69 (`RFID_TEST`), and 74 (`SET_KEY_LOG_ENABLE`) are NOT implemented —
  they return code 400 (UNSUPPORTED).** 69 in particular exists only in the driver's catalog
  (inherited from the gen-1 ACE Pro protocol) with no ACE-2 handler. [FW] Simon-CR
  05-protocol-notes.md "Command inventory", 07-subsystems-and-safety.md §7.
- `SET_DRY_POWER` (65) and what Simon-CR's doc calls `SET_PTC_TEMP` (a naming difference from the
  proto's `DRY_CMD`=75 — likely the same command, described functionally identically: "sets raw PID
  target directly... no upper bound... no code path that will ever switch it off") are explicitly
  flagged **dangerous debug-only commands that bypass all dryer safety protections** — see §16.
- `MOTOR_TEST` (77) drives real filament motors **with no print interlock**: validates index/speed/
  mode but leaves `length` unbounded, never reads printer status, and permits every error state
  ≥0x80 — "so it will drive a lane the firmware has already declared jammed or tangled." Bench-only
  command; dangerous if exposed to automation. [FW] Simon-CR 07-subsystems-and-safety.md §7.

---

## 16. Dryer subsystem (`DRYING` cmd 11, `SET_DRY_TEMP` cmd 12, `DRY_CMD`/`SET_PTC_TEMP` cmd 75)

Not centrally requested by the task but load-bearing for anyone touching the same protocol surface,
and both hakimio and Simon-CR agree closely here — no contradiction:

- **`SET_DRY_TEMP` (cmd 12)**: sets PID target = `temp + 7°C` and stores the setpoint for an
  auto-adjust loop; **does NOT transition the dryer state machine.** [DOC]/[FW] both hakimio
  (ACE2-firmware-analysis.md L537, raw confirmed) and Simon-CR agree verbatim on this mechanism.
- **`DRYING` (cmd 11) is the only command that drives the dryer state machine**: valid temp +
  state==OFF → STARTING(1); temp=0 + state==RUNNING(2) → STOPPING(3) → dryer task then transitions
  to OFF(0). [FW] hakimio ACE2-firmware-analysis.md L699-706 (raw confirmed).
- **`DRY_CMD`/`SET_PTC_TEMP` (cmd 75)** sets the raw PID target directly with **no upper bound** and
  **no dryer-state-machine interaction** — Simon-CR flags this as actively dangerous: because the
  fault-shutdown logic is guarded by `setpoint > 0`, using cmd 75 sets setpoint to 0 as a side
  effect, which **disarms the thermal-runaway/NTC-fault shutdown path entirely**, so `DRYING(...)`
  followed by `SET_PTC_TEMP(x)` can leave the heater running with protections disarmed. [FW]
  Simon-CR 07-subsystems-and-safety.md §1.
- Normal `DRYING` path protections (all "PROVEN" per Simon-CR): accepted temp range 15-65°C only
  (51 discrete accepted values; anything else → NaN target, heater disabled); max actually driven
  = setpoint+8°C (73°C worst case); cascade PID control (not bang-bang), 90% duty cap; dual
  redundant thermistors, hotter one governs; ADC fault window 100-3200 mV; two independent
  thermal-runaway checks (cross-thermistor slope, 5-minute no-rise timeout); hardware fault GPIO
  input; guaranteed full shutdown at end of cycle. [FW] Simon-CR 07-subsystems-and-safety.md §1.
- Known gaps: no hard max duration cap, no comms-loss timeout, no IWDG-based watchdog on the dry
  task, no fan/heater interlock (SET_FAN can silence dryer fans mid-heat with no dryer-state check),
  `ptc_error`/`ntc_error` latch permanently until power-cycle (a new DRYING is silently accepted and
  does nothing), re-sending DRYING mid-cycle changes temp/duration but not the start timestamp.
  [FW] Simon-CR, same section.
- **Undocumented `auto_roll` field** (`DryingRequest` field 3): when set, the ACE **autonomously
  rotates spools every ~4 minutes during drying** (once a sensor reads within 20°C of target) by
  internally calling the feed/rollback handler with `{slot, length=5, speed=18, mode=1}` on all
  active slots — **with no check of whether a lane is threaded through to the toolhead.** The
  Anycubic-stock/ACEPRO driver and multiACE (default) both set this `False`. [FW]/[CODE] Simon-CR
  07-subsystems-and-safety.md §1; corroborated independently in `multiace/filament_feed_ace.py`
  code comment, which explicitly cites "Simon-CR, from the stock binary" for this exact finding and
  defaults it off with a config toggle. [CODE] `acesrc/raw/multiace/ace_protocol_v2.py` L~355-365.

---

## 17. RFID caching (CMD 13 vs CMD 68) — agreed across sources

- `GET_RFID_CACHE` (cmd 13) reads the ACE's own SRAM cache, populated by continuous background RFID
  polling; **this is what real hosts (gklib) actually use in normal operation.**
- `GET_FILAMENT_INFO` (cmd 68) triggers a **live** RFID read; documented as **test/debug only**,
  since gklib uses cmd 13 instead.
- Both share the same request/response protobuf descriptor pair. [FW] hakimio
  ACE2-firmware-analysis.md §"RFID" (raw confirmed, L726-751).
- **Reader pairing**: lanes 0+1 share RFID reader 0, lanes 2+3 share reader 1 — `reader = lane >> 1`.
  Agreed independently by hakimio (rendered summary) and disassembly-confirmed by Simon-CR
  (08-motion-and-preload.md §2). Two tags in range of a shared reader → `ANTICOLLISION`.
- `diameter` (proto field 8): stored as uint32 in **0.01 mm units** (e.g. 175 = 1.75 mm). `remainder`
  (field 11): total remaining length in mm; host converts to percentage via `100 × remainder /
  totalLength`. [FW] hakimio ACE2-firmware-analysis.md L746-749 (raw confirmed).
- Per §14, **cmd 68 responses are commonly misread by the mainline driver** because of a
  response-type declaration bug (`GenericResponse` vs actual `FilamentInfoResponse`) — treat any
  cmd-68-sourced "result code" data from that driver as suspect.
- **Spool remaining length is a *measured geometric estimate*, not a decremented counter**: each
  spool revolution passes the tag by the reader, so the encoder distance between two tag passes is
  the winding circumference at the current radius (accepted range 180-600 mm); from that the
  firmware derives a layer count and sums an arithmetic series, floored at 10 m and clamped by the
  tag's stored total length. **Unresolved**: whether this recomputed estimate is what
  `GET_FILAMENT_INFO` field 11 actually reports, or whether field 11 is still the static tag value.
  [FW]/[INFER, explicitly marked unresolved by the source] Simon-CR 08-motion-and-preload.md §3.

---

## 18. Firmware versions and differences

| Version | What's known |
|---|---|
| **V1.1.31** (build 2026-03-06) | The baseline stock Anycubic firmware analysed by both hakimio and Simon-CR (via IDA Pro disassembly of `ACE2_V1.1.31_20260306.bin`, STM32F1/GD32F303-class Cortex-M3, loaded at `0x08008000`). All of the disassembly-level ([FW]) findings in this document are specific to this exact build unless noted otherwise. |
| **V1.1.3O** (hakimio, per WebFetch-rendered summary only) | Claimed to add "UID passthrough; marks injected identity with sentinel 0x0203" — **not independently confirmed in the raw gist text reviewed**; low-confidence provenance, possibly a summarizer artifact or referring to Simon-CR's own "ACE2-Open" fork (note the trailing "O" naming convention below) rather than a genuine Anycubic-stock version. |
| **V1.1.46O**, "ACE2-Open" | This is **Simon-CR's own custom/patched firmware fork**, not a stock Anycubic release — confirmed via `multiace/ace.py`: firmware strings ending in the letter **"O" identify a Simon-CR ACE2-Open build** with an added RC522 hardware tag tunnel (full NFC read/write, including decrypted Bambu tags). multiACE's driver detects this via `fw.strip().upper().endswith('O')` and gates tunnel-only behaviour on it. [CODE] `acesrc/raw/multiace/ace.py` L3306-3320. |
| **V1.1.47O+** | multiACE driver comment: "ACE2-Open >= V1.1.47O NOPs the MCU's sibling-busy and RFID-busy locks" (context: insert-while-printing behaviour). [CODE] `ace.py` L190. |
| **V1.1.60O / V1.1.61O** | multiACE comments reference "ACE2-Open V1.1.61O puts flag bits into the SAME byte as the dryer state" (`ace_protocol_v2.py` L54) and capability-tests specifically against `V1.1.60O` for some feature. [CODE] |
| Gen-1 ACE Pro community firmware | Reports a **leading "C"** version string (e.g. `CV1.3.863`) — a **different device** (ACE Pro, not ACE 2 Pro), deliberately NOT matched by the `endswith('O')` tunnel-capability test, since it has no RC522 tunnel. [CODE] `ace.py` L3305-3320, `_community_fw_kind`. |
| Bug-fix version deltas (V1.1.41/42/43) | hakimio's WebFetch-rendered summary lists specific fixes: V1.1.41 "cmd 68 live read bypassed injected identity"; V1.1.42 "foreign tag decode garbage... sentinel 0x0203"; V1.1.43 "blind NAK on tag read failure → inherited neighbour's identity" — **none of this appears in the raw gist markdown file reviewed.** Treat as **unconfirmed / possible WebFetch hallucination**, consistent with the Sources Note caveat at the top of this document. |

**Overall firmware-version caveat**: only **V1.1.31** disassembly claims in this document are
independently, directly source-verified (raw file content read and quoted). Anything attributed to
other specific version numbers should be treated with the confidence level noted inline, and in
several cases could not be confirmed at all against primary source text.

---

## 19. Host driver behaviour (gklib/FilamentHub, and multiACE as an independent implementation)

### gklib / FilamentHub (Kobra S1, per hakimio's gist — raw text confirmed)

- Key structs: `FilamentHub` (orchestrates multi-material ops), `ACEProxyV2` (per-device proxy),
  `V2Manager` (manages daisy-chained devices), `FilamentStuckChecker` (encoder-feedback clog
  monitor). [DOC] ACE2-firmware-analysis.md L23-27.
- `switch_filament` (`0x64efc8`) full logic on a `T<n>`/`SWITCH_FILAMENT` GCode: handles
  clean/refill interruption, no-op if already loaded + present, `Cmd_UNWIND_ALL_FILAMENT` if
  tracker-enabled and filament present, conditional recalibration (first-boot or periodic), marks
  no-filament-active, then `feed_filament`, then applies per-material temperature if configured.
  [DOC] §3, L148-174 (raw confirmed).
- `filament_recalibrate` (host-side length calibration, distinct from ACE-side sensor calibration):
  for each non-empty slot, starts feed assist, waits up to 100 s (poll 1 s) for filament-present,
  issues an unwind of `safe_unwind_len + random(0,50)mm` at `getUnwindFilamentSpeed()`, waits up to
  9 s, and on BUSY reads decoder feedback in a loop — retrying with `2×safe_unwind_len` if
  `decoder < safe_unwind_len × 2` (approximately; source shows `* 8 / 4`). Randomised length
  prevents systematic drift accumulating across repeated calibrations. [DOC] §5A, L263-293 (raw
  confirmed).
- Error handling: on `ASSIST_ERROR` while feed-assist active and ACE workstate BUSY, logs and
  pauses immediately with **no automatic retry** — operator must physically resolve and resume.
  Other error states route through the same state machine to a print pause; all error paths
  terminate in a pause, no silent recovery. [DOC] §1 (raw confirmed, L31-76).

### multiACE (`decay71/multiACE`, third-party production driver) — selected independent findings

- Explicitly implements all four `FEED_OR_ROLLBACK` modes (`FEED_MODE_FEED=0`,
  `FEED_MODE_ROLLBACK=1`, `FEED_MODE_ASSIST=2`, `FEED_MODE_ROLLBACK_ASSIST` — though the exposed
  high-level methods only wire up modes 0/1/2 by name; mode 3 exists as a constant but its
  high-level "unwind assist" method is not obviously present in the excerpt reviewed. A generic
  `feed_or_rollback_raw` method exposes all 4 modes directly, including mode 3.) [CODE]
  `acesrc/raw/multiace/ace_protocol_v2.py` L164-167, L373.
- Independently reports (in code comments) the ACE2 FW 1.1.31 "disarms FA after ~4s" behaviour and
  the "rejects in-place mode transitions with error_2 / needs `ready` state first / 5-30ms
  settling window" behaviour — see §4 and §5 contradiction notes above. [CODE]/[OBS]
- Extensive internal watchdog/disarm-monitoring logic (thousands of lines in `ace.py`) built around
  defending against: spontaneous assist disarm, stale slot-status reads across swaps/reconnects,
  false-positive disarm detection from RESP-vs-velocity-tracking races, and coordinating a
  print-head's feed-assist state independent of background swap operations on other lanes. This is
  extensive field-hardening evidence that the ACE 2 Pro's `assisting`↔`ready` toggling (§2) and the
  ~1-4s disarm timing (§4) are real, operationally significant behaviours that a production driver
  must actively work around — not merely edge cases. [CODE]/[OBS], general characterization of
  `acesrc/raw/multiace/ace.py`.
- No explicit polling-rate constant for `GET_STATUS` was found in the excerpts reviewed (the file is
  20,962 lines; only grep-targeted regions were read, not the full file) — **polling cadence used by
  multiACE is not confirmed** from this pass and should be treated as unknown/not researched
  further within this task's time budget.

---

## 20. Firmware task/hardware architecture reference (context, [FW] both sources agree)

| Item | Detail |
|---|---|
| MCU | STM32F1-series Cortex-M3 per hakimio's addressing; Simon-CR's SysTick-based clock derivation (`LOAD=119999`, `CTRL=7` → 1 kHz @ 120 MHz SYSCLK) implies a **GD32F303-class** part (pin/peripheral-compatible clone), not genuine ST silicon — a refinement, not a contradiction. |
| FreeRTOS tasks | Command Processing (UART frame parser/dispatcher), filament move (motor control/feed sequencing), dry (heater PID), rfid (tag read/write, 4 slots), IAP upgrade (OTA), misc/motor init (fan/LED/sensors/calibration), OdometerTimer (encoder tracking — name only; Simon-CR could not confirm what it's wired to, see §9). [FW] hakimio ACE2-firmware-analysis.md L432-442 (raw confirmed). |
| Dispatch | 3-layer: frame-parser state machine → 24-byte linked-list command nodes → protobuf-table-driven decode/encode. Static dispatch table at `0x8018C5C`, 26 entries × 12 bytes; 7 additional dynamic (SRAM-built) entries for motor/misc commands. [FW] hakimio, raw confirmed L473-506. |
| SysTick / timing baseline | `LOAD=0x0001D4BF` (119999), `CTRL=7` → tick = SYSCLK/120000, **1 kHz if SYSCLK=120 MHz**. **Every millisecond figure in Simon-CR's documents rests on this being correct** — explicitly flagged as inferred, not read from a literal, so scale accordingly if it's ever found wrong. [FW]/[INFER, flagged] Simon-CR 09-error-states-and-jam-detection.md §7. |

---

## 21. Open questions / explicitly unknown (say-unknown per task instructions)

- Exact FilamentState transition function relative to INSERT/EMPTY/RFID-read-result — not found in
  any source (§12).
- Whether `GET_FILAMENT_INFO`/cache field 11 (`remainder`) reports the raw tag value or the
  recomputed geometric estimate described in §17 — explicitly marked unresolved by Simon-CR.
- What writes RFID reader state 8 (the value that vetoes preload admission) — never written inside
  the state machine itself per Simon-CR; must arrive via a reader queue not traced.
- The physical wheel geometry behind the 1.2342 mm/quadrature-count constant — not derived, only
  measured/asserted.
- Reconciliation between the ACE-MCU ~1s buffer-double-assert `ASSIST_ERROR` timing (Simon-CR,
  disassembly + hakimio field observation) and multiACE's own field-observed ~4s disarm timing —
  not reconciled by any source (§4).
- multiACE's actual `GET_STATUS`/polling cadence constants — not located within this pass's grep
  scope of a 20k-line file; would need a full read to confirm.
- Whether hakimio's specific version-delta claims (V1.1.3O/41/42/43/46O — RFID sentinel/passthrough
  fixes) are genuine, or a rendering artifact of the WebFetch summarization tool not present in the
  underlying gist — could not be resolved; the raw gist file does not contain this text at all (§18).
