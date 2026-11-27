# ACE 2 motion telemetry — supervised worksheet

**Hardware qualification: PENDING.** This worksheet adds no motion command, automatic obstruction
probe, calibration algorithm or qualification token. Run it after the stop-race hardware row in
[phase 3 acceptance](phase3-acceptance.md). Every movement needs its own operator authorization and
the existing motion, source, sensor and recovery prerequisites. Keep SET_FEED_CHECK unchanged.

Reference evidence is Simon-CR/ace2-pro-firmware-research at
[`87c6c3bb172c815d798bf6c1ba9b4bc6473b44e3`, motion notes](https://github.com/Simon-CR/ace2-pro-firmware-research/blob/87c6c3bb172c815d798bf6c1ba9b4bc6473b44e3/docs/08-motion-and-preload.md).
Its firmware observations are not measurements of our unit. It reports counters reset at move start,
approximately 1.2342 mm encoder quantization, a motor-step offset and possible torn counter reads.
The three signed int32 siblings are firmware-reported `steps` (motor counts), `length` (motor-side
mm) and `decoder` (filament-encoder mm). Do not multiply `decoder` by 1.2342 again. Preserve zero,
negative values, validity and raw values; invalid or unavailable is not zero.

## What to record

Read each source's `devices.units.<id>.slots[].telemetry` status after its move, and save the entire
record before authorizing another move. Status reads cause no device telemetry polling. The driver
captures once at finite completion or confirmed stop before admitting the next same-slot move.
Capture is bounded to at most 0.5 s within the existing deadline; refusal, timeout or exhausted budget
can leave an indeterminate record while the original motion result remains successful. Safety stops
never wait for telemetry. Assist is sampled only at confirmed stop, as an assist-session observation:
it does not establish displacement over the entire armed interval.

| Record | Operator entry |
| --- | --- |
| Date, operator, deployed revision, Klipper process ID | |
| Printer, unit, source slot, device UID, firmware, USB binding | |
| Existing stop qualification and motion procedure used | |
| Filament material, physical marks, fixed datum, measuring method and uncertainty | |
| Routing, restraint, visible tip position and buffer position before/after | |
| Session, driver move generation, operation ID, direction/kind | |
| Commanded distance/speed; actual measurement at each visible datum | |
| Start-write, read request/receipt times, completion cause | |
| Raw steps/length/decoder, explicit units, field validity and reason | |
| Classification, provenance/staleness, any intervening move or disconnect | |
| Immediate/confirmed stop timing and observed physical cessation | |
| Operator assessment, discrepancies and final recovery state | |

The encoder is at the ACE, not at the hub or nozzle. Buffer take-up, tube compression and slack can
separate encoder movement from tip movement. Little encoder movement does not locate an obstruction
or distinguish it from poor grip or spool resistance. The bins `motion_observed`,
`insufficient_movement` and `indeterminate` describe observations only; none means hub blocked/clear,
filament loaded, force measured or motion stopped. Request correlation alone cannot prove which
physical movement produced the counters.

`valid` concerns a decoded sample passing the coarse plausibility checks, not proof of
attribution or physical travel. Assist can therefore have `valid: true` and still be
indeterminate. A reported ±1 mm remains indeterminate because integer-mm encoding
rounds the source-reported encoder quantum; zero on a sufficiently large command is
insufficient movement. Raw outliers are retained but marked invalid/indeterminate.
The `last_completed` field retains only the preceding completed record, not a history.

## Supervised cases

1. **Marked free travel, both directions.** Use existing separately authorized short finite moves
   with a visible physical datum and a clear path. Record each move before the next starts. Repeat
   enough to inspect sign, repeatability, quantization and error; record actual distance, never
   substitute commanded distance. Determine whether the siblings reset for every move and whether
   feed and retract signs match their physical directions. If a procedure issues multiple moves
   before returning, its final record is not evidence for earlier moves; choose a single-move stage
   or leave that case pending.
2. **Buffer take-up.** Record the buffer position and visible tip separately while executing an
   already authorized short move. Compare encoder and motor values to physical travel at both
   visible locations. A moving encoder with a stationary tip may reflect stored slack/compression;
   do not classify it as passage through the hub.
3. **Operator-observed obstruction.** Only in an explicitly authorized, supervised setup with an
   agreed escape procedure, compare a short finite move to the operator's independent observation
   of restrained travel. This worksheet does not authorize pushing into another filament or a
   mechanical stop. Do not repeat slipping/grinding to obtain a cleaner number; stop and recover
   using the existing controls. Record the location and how the operator established obstruction.
   If it cannot be tested without unacceptable stress, leave the row pending.
4. **Completion versus confirmed stop.** Compare separately observed natural-completion and
   interrupted-move captures. Check whether STOP itself changes/resets counters. Save timing and
   raw data even if the result is indeterminate. An ACK, telemetry response or zero decoder is not
   stop evidence; the existing guarded confirmation remains mandatory.
5. **Attribution boundary.** Confirm the previous record is captured before the next same-slot
   move resets counters, and retains the previous operation/session provenance. After a controlled
   disconnect/reconnect, historical records must be stale and must not be reused as current travel.
   Never unplug during motion merely to satisfy this worksheet; use the separately authorized
   disconnect acceptance procedure if that case is required.
6. **Assist observation, if separately qualified.** Save the record at confirmed assist-off and
   mark it as a session observation, indeterminate for finite travel. Firmware may restart counters
   during assist. Do not infer whole-session displacement or a length bound.

| Hardware case | Result and saved evidence | Status |
| --- | --- | --- |
| Free feed/retract: sign, reset, repeatability, quantization/error | | PENDING |
| Buffer take-up versus visible tip movement | | PENDING |
| Operator-observed obstruction versus free travel | | PENDING |
| STOP counter behavior and bounded completion capture | | PENDING |
| Next-move attribution and stale-session handling | | PENDING |
| Qualified assist-stop observation | | PENDING |

Synthetic codec/PTY tests verify implementation contracts, not physical metrology. No measured
value is written to `path_clear_mm` automatically. Keep the
[physical path-clearance worksheet](path-clearance-measurement.md) as the operational fallback.
