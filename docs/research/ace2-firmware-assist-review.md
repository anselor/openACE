# ACE 2 firmware notes: assist and stop review

Research against openACE a4241c3; proposed next-round input, not hardware qualification.

## Source pin and licence

Repository: Simon-CR/ace2-pro-firmware-research.
Pinned master revision: `87c6c3bb172c815d798bf6c1ba9b4bc6473b44e3`.

- [Protocol notes at the pin](https://github.com/Simon-CR/ace2-pro-firmware-research/blob/87c6c3bb172c815d798bf6c1ba9b4bc6473b44e3/docs/05-protocol-notes.md)
- [Licence at the pin](https://github.com/Simon-CR/ace2-pro-firmware-research/blob/87c6c3bb172c815d798bf6c1ba9b4bc6473b44e3/LICENSE)
- [Credits and scope](https://github.com/Simon-CR/ace2-pro-firmware-research/blob/87c6c3bb172c815d798bf6c1ba9b4bc6473b44e3/README.md)

The repository labels its original code/documentation MIT, with copyright/permission notice retention.
Its licence explicitly excludes referenced third-party work; follow each original licence separately.
Nothing is vendored in this change; it adds our analysis/design only. No firmware download or flashing.
Checksums of the exact fetched files:

| File | SHA256 |
| --- | --- |
| LICENSE | 2695a7c1ccca1dcadb083a3d3c754546f9bc29bb88d33a15f8500937a002160d |
| docs/05-protocol-notes.md | 17c40c68467a5c9e4fb17d077e0c3eaa6d39968ab908798aa50664695d7eb8e1 |

## Source findings relevant here (reported V1.1.31 evidence)

The notes describe modes 2/3 as forward/reverse buffer-regulated assist, ignoring requested distance
and speed; their effective speed is reported as 50 mm/s. An unrestrained strand can keep moving.
Assist ownership can persist while status is ready. Direction changes require stopping first;
rollback is admissible under rollback assist, but not forward assist. The notes credit hakimio for
prior mode-3 implementation. They warn of idle-assist 0x83 and two lost-stop races, including a 200 ms
setup delay; their recommendation combines status polling with avoiding stops in roughly the first
250 ms. These are source claims to reconcile with our hardware, not new openACE acceptance results.

## Independent comparison with our code

| Area | a4241c3 evidence | Consequence |
| --- | --- | --- |
| Wire mode | openace/protocol/v2.py defines FEED_MODE_ROLLBACK_ASSIST=3 but exposes only start_feed_assist | Add an explicit reverse-assist encoder method; a constant alone is not an API. |
| Interface | interfaces/filament_unit.py assist(slot,on,op_id) has no direction | Add a backward-compatible direction argument and explicit unsupported-generation refusal. |
| Persistent armed state | drivers/ace2.py _settle_move retains buffer assist on ready; coordinator/assist.py owns its lease | Already aligned with the important ready-versus-disarmed distinction. Preserve it. |
| Direction diagnostics | drivers/status.py normalizes both assist words to assisting | Retain movement normalization, add independent requested/owned direction; do not lose the raw word. |
| Stop confirmation | Ace2Driver.stop uses priority admission, invalidates queued motion; _settle_move requires known idle from a poll requested after stop ACK | Good correlation barrier, but NO recent-start timing/dequeue-race guard. A fresh idle sample is not necessarily final if firmware can start later. |
| Timing | _Move has no start-write timestamp; stop can follow an immediate inlet edge | Track actual transport write/acceptance timing; ACK alone is neither motion start nor stop. |
| Idle policy | operator observed 60 s idle assist, then successful pull, and selected assist whenever loaded | Do not replace that policy from contradictory external evidence. Add a several-minute idle/error row. |
| Unload | coordinator/unload.py now alternates reverse halves, separately qualifies tip shaping and path clearance | Retain as explicitly selected fallback; add reverse assist only after stop and hardware qualification. |

The stop concern is a static contract gap, not a reproduction on the live printer. The next test must
model ACK + transient idle + delayed motion. Passing today's PTY emulator cannot settle it: that
emulator lacks these firmware scheduling races. A timing window needs measured qualification, not
a claim that 250 ms is a universal guarantee. Unexpected post-stop motion must retain/reassert stop
obligations, never be silently discarded because the original move record was removed.

## Calibration input

Collision-based hub calibration remains a proposal. A commanded feed count includes buffer storage,
slip and release when the blocking strand withdraws; it is not independently measured filament travel.
Keep a finite manual budget and a witnessed datum, expose uncertainty and margin, and qualify every
source's final clearance recipe. A common head-side tube may justify sharing an estimate, not silently
copying source qualification. Existing D16 remains the way to clear A before calibration is established.


## Preload is firmware insertion behavior, not a host probe primitive

Evidence only, same reviewed source pin; no additional vendoring:
[Motion and preload notes §2, 87c6c3bb172c815d798bf6c1ba9b4bc6473b44e3](https://github.com/Simon-CR/ace2-pro-firmware-research/blob/87c6c3bb172c815d798bf6c1ba9b4bc6473b44e3/docs/08-motion-and-preload.md).
The source describes insertion-triggered autonomous preload with lane/RFID admission,
internal feed limits, and parking behavior affected by printer status. It distinguishes
RFID outcomes and explicitly qualifies part of its tagless-spool explanation as inferred.
These observations do not establish a safe host-callable insertion-equivalent primitive.

openACE's supervised assist probe uses explicit assist and confirmed stop; it does not
simulate insertion, trigger preload, or alter printer-status, RFID or feed-check settings.
Any apparent similarity between firmware parking and a short probe is not a calibrated
path datum. The source's idle-assist error warning still needs hardware reconciliation
with this unit's successful earlier idle hold; it is not silently substituted for observed
behavior or promoted to a qualified time/distance bound.
