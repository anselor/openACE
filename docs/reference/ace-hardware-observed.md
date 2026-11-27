# ACE / ACE 2: openACE implementation and observed hardware behaviour

Draft for the joint hardware reference, 2026-09-29. Code inspected at
`567ca01a4a1af2b22b1b4ffcbf838dcef9a419ac`. This document does not qualify new
hardware behaviour or prescribe experiments. No printer commands were run for this review.
Claude's external-source review is to be merged separately; codec support is not evidence
that a command works on a particular firmware.

Evidence labels:

- **H** — recorded observation on our hardware, with the repository record linked. These
  are operator/agent reports; this review did not independently replay their raw logs.
- **R** — observation relayed in this project's conversation; an enduring experiment
  artifact still needs attaching before publication.
- **C** — what the current code implements or assumes, not a new hardware observation.
- **E** — emulator evidence only, not hardware qualification.
- **X** — unresolved interpretation or conflict requiring the external-source merge.

Source line numbers below identify this revision. Historical acceptance documents contain
retired qualification tokens and old recovery policies: their experimental observations
remain useful, but their old instructions are not the current operating contract.

## 1. Generations and the layers of meaning

| Item | ACE / ACE 1 | ACE 2 Pro | Evidence |
|---|---|---|---|
| Framing implemented | JSON requests/responses in a binary envelope; 115200 baud; USB match `28e9:018a` | Protobuf command payloads; 230400 baud; USB match `1a86:55d3` | **C** `openace/protocol/v1.py:41`, `v2.py:151` |
| Identity used | `get_info`, then status; USB serial/location binding where firmware has no distinguishable UID | Discover UID triple, info, status; firmware UID checked separately from cable identity | **C** `openace/drivers/profiles.py`; **H** September 17 identification, [acceptance](../testing/phase3-acceptance.md), line 166 |
| Supported confidence | Explicitly experimental | Hardware exercised here on V1.1.31 | **C** `profiles.py:136`; **H** observation table below |
| Finite-move measured travel exposed | No | Yes, subject to per-observation validation | **C** profile declaration; this is not proof ACE 1 physically lacks an encoder |
| Unloaded assist-probe travel exposed | No | Qualified for exact firmware string `V1.1.31`; other firmware uses finite-feed probes | **C** `runtime.py:263–296`, `telemetry.py:180`; **H** September 29 experiment |
| Rollback assist / counter sampler / error-clear movement | Not exposed | Exposed with guards | **C** `profiles.py:136–139` |
| RFID and drying | Declared capabilities | Declared capabilities | **C** profile flags; not proof of complete operator UI or hardware qualification |
| Native unload-to-park | Unsupported | Unsupported | **C** `runtime.py:397` |

There are three different vocabularies. The firmware has movement modes and status words.
The driver normalizes these into presence/motion and correlated observations. The coordinator
has workflow concepts such as captured, loaded, parked and source attribution. A firmware
`ready` word is not a declaration that the filament is parked, gripped, at the inlet or loaded.

Both codecs use the reflected `0x8408` CRC with initial `0xffff` (check value `0x6f91`
for `123456789`): CRC-16/MCRF4XX. The historical `crc16_kermit` function name is misleading.
ACE 1 has a CRC/header-collision workaround that changes an unsent request ID, not a
retry of already-written movement (`v1.py`, `v2.py:58`, `transport/session.py:650`). **C**

## 2. Operating modes and commands

### Motion and assist

| Mode or action | Wire representation in ACE 2 | Driver meaning and limits | Evidence |
|---|---|---|---|
| Finite forward feed | Command 8, mode 0, slot/speed/length | `feed_filament`; positive bounded request. ACK is acceptance, later fresh status establishes semantic completion; telemetry separately establishes travel | **C** `v2.py:233`, `runtime.py:367`, `runtime.py:828` |
| Finite rollback | Command 8, mode 1 | `unwind_filament`; driver uses positive requested magnitude, decoder travel is signed negative | **C** `v2.py:239`, `runtime.py:372`, `telemetry.py:208` |
| Forward assist | Command 8, mode 2, wire length 0 | `start_feed_assist`; long-lived owner, firmware regulation. Length 0 does not establish a host-enforced distance bound | **C** `v2.py:221`, `runtime.py:471` |
| Rollback assist | Command 8, mode 3, wire length 0 | `start_rollback_assist`; ACE 2 capability, used while the target pulls filament backward | **C** same locations; **R** successful unload after OFF-hook change |
| Stop either feed or assist | Command 9, slot | `stop_feed_filament` / `stop_feed_assist` share the wire action. Driver confirms independently of ACK | **C** `v2.py:230,247`, `stop_engine.py` |
| Update finite-feed speed | Command 10, slot/speed | Codec supports `update_feeding_speed`; not proof it changes an already-armed assist's physical speed | **C** `v2.py:250` |
| Preloading | Reported slot state 5 | Recognized as feeding for motion safety. openACE does not expose a separate `preload` command in this codec | **C** `v2.py:46`, `status.py:36`; actual automatic triggers belong in external review |
| Upgrade/init | Reported upgrade or initialization states | Not normal load/unload operations; no upgrade workflow qualified here | **C** enum definitions; unknown is not idle |

`assist_mode: disabled`, `buffer` and `device_bounded` are host configuration choices,
not three additional wire modes. Both current generations declare no proven device-bounded
assist contract. A buffer owner can remain armed while its slot reports `ready`.
The two `AssistUse` values, `UNLOADED_PROBE` and `REGULATED_PULL`, describe the host's
purpose; they use the same assist command but have different telemetry validity.
Sources: `runtime.py:51,298,819`; `interfaces/types.py:54`. **C**

The runtime enforces speed 1–100 mm/s, configured finite-move budgets and serialized
unit use. These are openACE contracts, not a claim that every accepted speed is physically
safe, that assist honors that speed, or that the hardware can never move concurrent slots.
Default status polling is 2 s idle / 0.2 s active; request timeout is 3 s. **C**
`runtime.py:55–85,263,673`. The approximately 0.5 requests/s idle cadence was observed. **H**

### Complete ACE 2 codec method inventory beyond motion

All rows below are **C**, from `openace/protocol/v2.py:214–303`. Some are diagnostic/configuration
facilities, not methods used automatically during loading. The runtime's tier declarations
are at `runtime.py:64–70`; normal identification does not configure drying or feed checks.

| Method(s) | Command | Payload / interpretation |
|---|---:|---|
| `discover_device` | 0 | UID triple returned |
| `assign_device_id` | 1 | UID triple plus requested device ID; no bus reassignment qualification here |
| `get_status` | 6 | Slot, dryer and selected environmental fields; limitations below |
| `get_info` | 7 | Firmware and boot version; model string `ACE 2 Pro` is supplied by codec |
| `drying`, `drying_stop` | 11 | Temperature/duration; stop encodes both zero. Start hardcodes field 3 to true; external sources must establish its motor/auto-roll consequences before treating this as heat-only |
| `set_dry_temp` | 12 | Temperature |
| `get_filament_info` | 13 | Cached filament metadata, slot requested |
| `set_rfid_enable` | 14 | Slot and enable boolean |
| `set_feed_check` | 19 | `check_length`, `error_length`, each default 254; units, disable semantics and per-mode applicability require firmware evidence |
| `get_temp` | 64 | Dedicated temperature payload; current mapping is disputed, see §3 |
| `set_valve` | 66 | Two booleans; no physical interpretation qualified here |
| `filament_identify` | 68 | Requests identification for a slot; not the same as reading cached metadata |
| `rfid_test` | 69 | Enable boolean; firmware support unqualified |
| `set_fan_speed` | 71 | Speed and two enable booleans derived from speed > 0 |
| `get_key_state` | 73 | Raw numbered fields, no semantic channel mapping in openACE |
| `get_feed_info` | 76 | Four lanes of steps, motor length and decoder length |

Constants for IAP version (5) and drying power (65) do not imply a translated/public method.
Unknown methods raise rather than silently sending a status request. ACE 1 sends JSON method
names through its own codec: sharing a runtime method does not imply matching binary command
numbers or identical firmware semantics. **C**

## 3. Sensors, status words and readings

### Slot presence and motion are separate

| Raw ACE 2 value | Meaning used by openACE | What it cannot establish | Evidence |
|---|---|---|---|
| Filament 0: `empty` | Presence false | No downstream stub, no filament anywhere in the route, or a verified parked tip | **C** `status.py:151`; **H** empty-slot omitted-field observation |
| Filament 1: `unknown` | Presence true, identification absent | Material identity or unknown physical presence; the word refers to identification | **H** September 18 non-RFID PLA+; **C** `status.py:151` |
| Filament 2: `identified` | Presence true, firmware-identified true | That the retained configuration describes this exact spool, or that it reaches the selected head | **C** |
| Filament 3: `identifying` | Presence true | Successful identification | **C** |
| Missing slot, malformed/duplicate presence field, unsupported value | Presence unknown | Empty or present | **C** `v2.py:434`, `status.py:151` |
| Valid reported slot omits filament field 2 | Protobuf zero: empty | This default must not be applied to a padded/unreported slot | **H** comment and September 18 record; **C** `v2.py:442` |
| Motion 0 `ready` | Known idle status sample | No armed assist, no queued delayed start, no stop obligation, no filament gripping | **C**, corroborated by assist ownership and stop incidents |
| Motion 1 / 5 | Feeding / preloading, normalized feeding | Measured filament movement | **C** |
| Motion 2 | Rollback, normalized retracting | Successful withdrawal or grip release | **C** |
| Motion 3 / 4 | Forward / rollback assist, normalized assisting | Continuous motor movement or cumulative travel | **C**, **H** burst observations |
| Motion 6 / unknown word | Upgrading / unknown, not idle | Stop confirmation | **C** |

ACE 1 normalization is less informative: explicit slot motion wins if supplied; otherwise
unit `ready` permits slot idle, while unit `busy` leaves individual slot motion unknown.
It does not assume every slot moves. The current V1 status fixture is emulator-derived,
not a captured hardware response (`status.py` module notes, `normalize_v1` at line 176). **C/E**

### Error states

`v2.py:46–56` recognizes 129 `feed_error`, 130 `rollback_error`, 131 `assist_error`,
132 `preload_error`, 133 `stuck_error`, 134 `tangled_error`, 135 `motor_error`.
All normalize to motion error, not idle (`status.py`). **C** Recognition of an enum is
not proof every firmware emits it; external reversing notes question reachability of
130/133/134 on V1.1.31. **X** Do not document these as seven observed failure mechanisms.

The ACE 2 recovery entry point permits feed/rollback/assist/preload errors to be cleared
by a tracked **1 mm rollback**, then a newly confirmed stop. It refuses motor error and
other states, concurrent movement/capture, conflicting stops and unacknowledged stale
stops (`runtime.py:389–442`). This is real movement, not an error-register write. **C**
The 1 mm method cleared the live slot-2 assist error on deployment `3f73c61`. **R**
ACE 1 does not inherit this treatment; its profile declares error-clear movement unsupported.

### Environmental, identity and raw input fields

| Reading | Current extraction and limitation | Evidence |
|---|---|---|
| Top-level status | Synthesized `busy` only for feeding/rollback/preloading; otherwise `ready`. Raw work-state field 1 is not used. An error, assist or unknown slot can coexist with this synthesized `ready` | **C** `v2.py:493–504` |
| Dryer | Nested field 2: status, target temperature, duration, remaining time. States stop/starting/keeping/stopping/PTC error/NTC error. Missing data and unknown dryer-state enum currently default to stop: not trustworthy heater-off evidence | **C** `v2.py:478` |
| Status temperature/humidity | Top-level fields 3/4, default zero; physical location, units and missing-data meaning need external corroboration | **C** `v2.py:499` |
| RFID enable | Field 5 converted to 0/1 | **C**; no proof every slot's tag was read |
| Fan speed | Always synthesized zero in `get_status`, not a tachometer or observed command setting | **C** `v2.py:502` |
| Assist count/time | Fields 7/8 (`feed_assist_count`, `cont_assist_time`) | **C**; duration units/reset scope not experimentally established here |
| Dedicated `get_temp` | Code names fields 1–6 box1, box2, PTC1, PTC2, environment temperature/humidity | **C** `v2.py:329`; **X** local firmware notes describe a different seven-field layout. Do not publish these names as validated sensor positions |
| Filament metadata | Index, SKU, type and nested RGB are extracted. Brand is blank. `rfid=2` is synthesized from nonempty type, not a tag serial | **C** `v2.py:338–359` |
| Tag identity | Normalizer only preserves a string RFID value as a tag ID; a synthesized numeric identification flag does not identify a spool | **C** `status.py:133`; equal material/color does not prove equal spool |
| Key state | Raw protobuf field numbers and values only; no named insert/compression channels decoded | **C** `v2.py:362`; external source needed for channels/polarity |
| Device identity | Firmware UID on ACE 2; cable USB serial is distinct | **H** September 17; **C** profiles |
| Position | Snapshot position defaults unknown; it is not an absolute tip-position sensor | **C** `interfaces/types.py`, `runtime.py:328` |

Special response decoders initialize response code to success and do not necessarily
decode command-specific error fields. In particular, filament identification's external
schema result field needs comparing with the current decoder, which ignores it. Empty
metadata is not proof of a successful physical scan. **C/X** `v2.py:305–374`.

The printer's inlet sensor is separate hardware accessed through the printer target,
not an ACE sensor. `path_0..3` on the ZR side module are also distinct from ACE slot presence.
On September 18 all four read present, including the empty lane; insertion/removal did not
change them in a 75-second observation. That experiment did not establish their function.
Later slot-2 observations identify a compression switch actuated by pushing the outlet
back toward the ACE (**R**, attach log). Neither reading establishes merger clearance.
**H** [acceptance](../testing/phase3-acceptance.md), lines 708–717.

## 4. Movement telemetry: what is measured

`get_feed_info` has repeated lane records; each contains signed int32 fields 1 `steps`,
2 `length`, 3 `decoder`. openACE assigns lane index by record order. Proto3 omitted scalars
are zero only inside a present valid record. Missing lanes are padded and invalid; malformed,
duplicate or wrong-wire-type fields are invalid. Rollback decoder values may use protobuf's
64-bit sign-extended encoding. **C** `v2.py:376–432`.

| Counter | Meaning adopted in code | Limits |
|---|---|---|
| `steps` | Motor-side count; scaling constant 12.34855 per mm | The name does not prove a stepper motor; not independent filament displacement |
| `length` | Motor-side length in mm | Motor activity can occur while filament slips or fills a buffer |
| `decoder` | Filament encoder travel, positive forward / negative rollback | Measures travel at the encoder, not at the head or nozzle; burst-local in regulated assist |

The 1.2342 mm decoder quantum and motor-count scale are code constants
(`telemetry.py:7–8`), not a calibration newly demonstrated by this review. **C**
Motor 195 mm versus decoder 1 mm with no inlet arrival was observed; it does not locate
the obstruction. **H** [acceptance](../testing/phase3-acceptance.md), lines 850–860.

The driver accepts measured travel only with correlated unit/session/device/operation,
valid fields, correct direction and request/write/read/receive ordering. Finite readings
have plausibility bounds including requested length plus max(4 quanta, 25%); assist has
an elapsed-time envelope. These are rejection envelopes, not physical measurements or
proof of a route being clear (`telemetry.py:123–250`). **C**

Finite completion and assist stop events can carry an `Observation`: measured, unmeasured
or rejected. Original movement op ID and stop op ID are distinct. A stop without attributable
movement cannot manufacture measured zero. Current purpose policy:

- Finite ACE 2 moves retain measurement on unqualified firmware.
- Unloaded probes on V1.1.31 may use validated stop-time decoder travel.
- Unloaded probes on other firmware are unmeasured; workflows use finite-feed probing.
- Regulated assist's stop-time reading is rejected as whole-session travel.
- ACE 1 has unmeasured observations under the current profile.

**C** `telemetry.py:180–250`, `profiles.py:136`. The V1.1.32 fallback is emulator-tested,
not a hardware observation of V1.1.32. **E**

### Sampled regulated-assist windows

Sampling is single-flight and attributed to device/session/slot/assist operation/direction.
Capabilities bound interval to 0.2–0.5 s and the window to 30 s; actual sample arrival can
be slower. Baseline acceptance precedes the measured printer action; the window closes
after action completion and motion barrier, with bounded settle. **C**
`interfaces/types.py:96`, `drivers/burst_sampling.py:46–93`.

Positive deltas and coherent decreases across all three counters identify observed burst
epochs. A coherent reset contributes the new burst's observed count. A wrong-direction
baseline/sample, ambiguous decrease, invalid record or timed-out read prevents a clean
verified window; it cannot create travel credit. Decoder sign is reversed for rollback,
while motor counters remain magnitude evidence. **C** `burst_sampling.py:241–300`.

Results are **verified / activity / no_observation**, with lower bounds, reset epochs,
gaps and sample count. This is a sampler vocabulary, distinct from load verification's
verdict. Entire bursts can be missed between reads; even a clean window is a lower bound,
not a full odometer. `no_observation` does not itself mean no filament moved. Activity
does not establish nozzle extrusion. A target-reported completed extruder command is also
not a downstream flow sensor.

## 5. Stop, delivery and loss of communication

ACE 2 uses a delayed duplicate stop after the start/setup guard (0.300 s). Both generations
then require two known-idle samples from fresh polls separated by at least 0.200 s. ACE 1
uses the quiet-confirmation strategy without the ACE 2 duplicate. **C**
`stop_engine.py:17–104` and its sample/confirmation logic.

An ACE 2 written STOP can fail to return its ACK within 3 s while the slot reports ready.
That is observed for immediate capture stops and delayed duplicates, not merely a theoretical
race. The driver may tolerate only the qualified written-timeout cases, issue the required
real duplicate, then confirm from fresh quiet samples. It does not translate a timeout into
success. Unwritten, disconnected or otherwise failed submissions do not use that exception.
**C** stop strategies; **R** print results below.

`StopStatus` separates delivery from confirmation, with session/slot/op correlation and
60 s retained verdicts. Delivery is not_admitted/queued/written/timed_out/failed/unknown;
confirmation is confirming/confirmed/faulted/superseded/disconnected/unknown. Reconnect
invalidates old-session proof. A written transport handle proves a host write, not device
execution. A confirmed stop does not prove a reload-friendly parked position. **C**
`interfaces/types.py`, `stop_engine.py`, `transport/session.py:423`.

Host errors `timeout`, `queue_full`, `disconnected`, `session_closed`, `not_connected`,
`encode_failed`, `cancelled`, `id_space_exhausted`, `open_failed` are transport outcomes,
not firmware error-state numbers (`transport/session.py:90–102`). Nonzero generic firmware
response codes become `error_N`; do not infer their meaning from host timeout names.

## 6. Recorded hardware observations and their scope

| Date / build | Observation | What it establishes / does not establish | Evidence |
|---|---|---|---|
| Sep 17–18, `b01a72c` and follow-up | ACE 2 V1.1.31 identified by firmware UID distinct from cable serial; unplug/replug reidentified unit | Identity and reconnect, not position recovery | **H** [acceptance](../testing/phase3-acceptance.md):166–170 |
| Sep 18, `8bfc39a` | Loaded non-RFID PLA+ was filament state 1, word unknown, physically present; empty slots omitted field 2 | Identification unknown must not mean presence unknown | **H** same:161–164; decoder comment `v2.py:442` |
| Sep 18, `7880d71` | Nominal 100 mm loading completed, but nozzle produced no filament; extruder clicked and ACE buffer did not move | Command completion is insufficient load evidence; idle feeder can resist extrusion | **H** same:217 |
| Sep 18, `b35d623` | Forward assist held extended buffer during 60 s idle; assisted 100 mm pull produced nozzle flow without clicking | Tested regulation on that route, not universal idle/runaway or disconnect guarantee | **H** same:184,489–501 |
| Sep 18, same run | USB-loss observation showed no refill on a raw 20 mm extrusion and no observed runaway | One observation, not a firmware disconnect-stop contract | **H** same:499–501 |
| Sep 18, `07b276d` | Aborts at 8/108/309 ms after reported feeding stopped with about 5 mm physical motion and idle within 0.5 s | Sampled abort cases, not proof all setup races are closed | **H** same:830–860 |
| Sep 18 | Motor length 195 mm, decoder 1 mm, no inlet arrival; operator saw buffer push and slipping | Motor travel is not filament transport; does not identify jam location | **H** same:854 |
| Sep 19, `9538dca` + `85a3296` | Finite-feed experiment included measured contact/backoff; a motor/decoder reverse discrepancy stopped for inspection | Evidence for finite telemetry use with checks, not unlimited safe reverse | **H** same:1065 onward |
| Sep 28, print `07eb7c5` | Approximately 6 s sampling: slot 3 read 7,5,6,6,0,2 mm; slot 0 read 3,3,1 mm | Regulated assist counters reset per refill burst; start/end subtraction or last reading cannot total a purge | **H** [feed-retry](../design/2026-09-28-feed-retry.md):137–155 |
| Sep 29, `8a251f2` | Eight standalone swaps, 12 unloaded assist probes, no observed resets; monotonic decoder 168–416 mm | Supports V1.1.31 unloaded-probe qualification; does not test low-travel contact or every firmware/unit | **H** [burst experiment](../design/2026-09-29-burst-sampling.md):217–249 |
| Sep 29, stage 4 | Target reported 100 mm; ACE lower bound 118 mm over six reset epochs | Confirms multi-burst purge sampling in a real load; not proof actual nozzle output was 100/118 mm | **H** [retry design](../design/2026-09-29-load-retry-stage5.md):11–12 |
| Sep 29, preceding stall | Green stopped around 450 mm; four 100 mm occupant extensions and repeated extra-margin retreats left both strands near feeder exit | A successful learned withdrawal is not unlimited extension headroom; recovery itself can eject filament | **H** same:13 onward |
| Live error recovery, `3f73c61` | Latched slot-2 assist error cleared with 1 mm rollback and stops then confirmed | Demonstrates this specific recovery; not a blanket license to clear every motor fault by moving | **R** project conversation; attach printer log |
| OFF-hook deployment, `8ab478a` | Ending rollback assist after the final tip-shape pull prevented previously observed assist error during subsequent cooling/wiping | Supports keeping assist lifetime aligned with physical pulling; no universal one-second threshold established by this report | **R** project conversation |
| Prints `c842ed3`, `b54aa54` | 18 swaps completed; three and five stop-ACK timeouts respectively absorbed | Tolerance has real print evidence; not justification to accept every unacknowledged stop | **R** project conversation; see also timeout context in [executor design](../design/2026-09-28-architecture-step-4.md) |

The probe experiment table has an internal count inconsistency: four probes with one timeout
each, but five `activity` verdicts described as each downgraded by that timeout. Preserve the
raw counts as reported; reconcile against logs before publishing the reason for the fifth
downgrade. This does not change the reported zero resets. **X**

## 7. Claims still needing evidence or reconciliation

1. **ACE 1:** current profile and emulator coverage are not a hardware sensor/mode survey.
   Keep missing openACE capabilities distinct from missing hardware capabilities.
2. **USB hub reset at retract speed 100:** mentioned in the task's list of observations,
   but no supporting experiment record located in the repository search. Attach the actual
   event/log/date; do not turn association into a speed limit or proven electrical cause.
3. **Unloaded assist runaway / continuous feeding without downstream pull:** external
   firmware/control-loop evidence and particular physical buffer states must be stated.
   Our idle-held-buffer and USB-loss tests do not prove universal safety.
4. **Temperature/key-state layout:** current decoder names are not validated sensor labels.
   Compare firmware version, wire captures and physical channel experiments.
5. **Drying auto-roll:** field 3 is hardcoded true. Establish whether starting drying may
   move filament; codec support must not be advertised as a qualified heat-only operation.
6. **Slip/feed-check protection:** local reversing chapters disagree about mode coverage,
   particularly rollback versus assist. Resolve using firmware/version/address evidence;
   do not use the existence of `set_feed_check` as a safety guarantee.
7. **Printer-status/preload interactions:** local reversing summaries differ. Record mode,
   version and trigger conditions rather than stating that host status never affects motion.
8. **Error enums and RFID result codes:** distinguish declared values, reachable firmware
   paths and observed events; ensure the external command schema's error fields are not
   silently represented as successful empty data by our decoder.

The external review should use the supplied [hakimio shell/schema](https://gist.github.com/hakimio/551915aa02b7e248721bed672ad46e0b#file-ace2-pro-shell-py)
and the local firmware-research project's version-specific evidence. A shell command being
available is not evidence that it is read-only, implemented on V1.1.31, or safe during a print.

## 8. Recovery evidence boundaries

Tie these to [the shared recovery vocabulary](../design/2026-09-29-recovery-tracks/00-evidence.md)
when merging the final reference:

- Slot present proves a local presence reading, not source attribution, retained grip after
  arbitrary reverse, inlet arrival or an empty merger.
- Fresh inlet arrival is target evidence; loss/return of that signal does not restore source
  provenance automatically.
- Encoder travel is local displacement, not an absolute feeder-to-inlet coordinate. A learned
  clearance is not a measured total route length or feeder-retention floor.
- Motor/decoder disagreement supports suspicion of failed transport, not a unique diagnosis
  such as hub jam, spool drag, disconnected tube or extruder engagement.
- Idle status, delivered STOP, acknowledged STOP and confirmed stop are different evidence.
  Only the last satisfies the driver's stop contract; none alone establishes parking.
- Missing/invalid readings and communications loss remove evidence; they never establish
  zero movement or a clear path.
- Returning USB connectivity or identifying the same unit restores communication/identity,
  not filament coordinates, grip state, clearance or permission to repeat an interrupted move.
- Target extruder accounting plus sampled ACE activity is transport evidence. The current
  hardware offers no demonstrated sensor that proves nozzle flow or diagnoses every jam.
