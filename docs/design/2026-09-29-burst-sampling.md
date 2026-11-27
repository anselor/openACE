# Driver-owned assist burst sampling

**Status: approved with one sequencing constraint (Claude review, 2026-09-29).** This design follows the hardware finding and
decision in [load verification](2026-09-28-feed-retry.md): ACE 2 `get_feed_info` counters describe the
current assist burst, not cumulative travel since assist was armed. A reading at assist-off therefore
cannot establish travel over a purge or probe.

## Contract

Burst sampling is an optional `FilamentUnit` capability. Every unit implements the methods; a unit
without the capability returns `UNSUPPORTED` and the workflow reports verification as unsupported.
The proposed capability is plain data under `UnitCapabilities`:

```text
CounterSamplingCaps(
    assist_bursts=True,
    min_interval_s=0.2,
    max_interval_s=0.5,
    max_window_s=30.0,
    fields=("steps", "length", "decoder"),
)
```

The driver exposes non-blocking methods equivalent to:

```text
begin_assist_window(slot, assist_op_id, window_id, direction,
                    interval_s, on_ready) -> OpResult
finish_assist_window(window_id, settle_s, required_mm, on_done) -> OpResult
cancel_assist_window(window_id, reason) -> None
```

`begin` first verifies the connected session, live assist move, slot, assist operation id and
direction. It then obtains a baseline sample before reporting the window ready. The workflow must not
start the printer action before that readiness result. `finish` is asynchronous and returns one
immutable `BurstWindowResult`. At most one counter request is in flight per unit. The next sample is
scheduled only after the preceding response completes, so slow serial responses reduce coverage
rather than queue overlapping reads.

The result carries `unit`, device identity, session, slot, assist owner/op id, window id, direction,
requested and actual interval, open/baseline/close timestamps, every accepted and rejected raw sample,
reset epochs, gaps, directional lower bounds for all three counters, the required decoder threshold,
and one of:

- `verified`: the trustworthy decoder lower bound reached the supplied threshold;
- `activity`: valid directional decoder movement was observed, but its lower bound did not reach the
  threshold or coverage was incomplete;
- `no_observation`: no usable directional decoder movement was observed.

These are evidence verdicts. `activity` and `no_observation` do not prove a feed failure. Transport
errors, invalid fields, a session/identity/owner change, cancellation, or an excessive window are
recorded explicitly. A result from another session, slot, owner or window is unusable.

Sampling requests are diagnostic traffic and must not delay safety work. A stop, disconnect,
recovery, shutdown, or cancellation closes the window immediately and prevents further reads. Any
queued sampler read uses the window as its parent operation so the driver can cancel it before a stop
is submitted. Stop delivery and normal status polling retain priority.

## Raw counters and the lower bound

Each accepted sample stores request and receipt times plus the decoded `steps`, motor-side `length`
and filament `decoder`, including the wire validity flags. No field is silently defaulted. Samples
with torn, padded, non-finite, wrong-session or otherwise invalid siblings remain in diagnostics but
contribute nothing.

The decoder is the only quantity that proves filament movement. Motor length and steps corroborate a
burst reset and show that the ACE motor acted; they never substitute for decoder travel. Motor-only
activity is reported in detail but does not produce the `activity` verdict used by load verification.

The driver normalizes decoder direction before accumulation:

- feed: positive decoder is forward;
- rollback: negative decoder is reverse and is converted to a positive directional magnitude;
- a material opposite-sign value rejects that sample and makes the window inconclusive.

The baseline belongs to the already-running assist and contributes zero. For consecutive valid
samples in one apparent burst, only a positive increase contributes. A coherent drop in decoder and
the motor siblings begins a new burst; the new directional decoder value contributes as the portion
of that burst observed since reset. A drop that is not corroborated is ambiguous: it begins a new
diagnostic epoch, but its current value is not added. Later positive increases may contribute.

This deliberately under-counts:

- complete bursts can occur between samples;
- a reset followed by a value above the preceding sample may be invisible;
- invalid or missed reads create gaps;
- an ambiguous reset discards the value at the boundary.

It must never over-count. The result is therefore named `decoder_lower_bound_mm`, not `travel_mm`.
Steps and motor length get their own lower bounds for diagnostics. Reaching the threshold is positive
evidence; failing to reach it is inconclusive.

## Purge verification window

The load workflow uses this order:

1. Start or borrow the persistent feed-assist owner and wait for `ASSIST_READY`.
2. Begin the counter window and wait for its valid baseline. The window is correlated to that exact
   owner, unit session and slot.
3. Immediately run the printer target's purge/finish-load action. The target reports actual filament
   millimetres extruded; zero or unavailable length cannot be verified.
4. Wait for the printer action's motion barrier and target verification. A macro return without the
   barrier does not close the measurement.
5. Keep sampling for a bounded settle period, then take one final single-flight sample and close the
   window. Settle ends early after two unchanged valid samples. Its hard maximum is target/driver
   qualified, initially no more than 0.5 seconds and always below the ACE idle-assist error interval.
6. Compare the decoder lower bound with `load_verify_fraction * actual_extruded_mm` and publish the
   immutable result. Persistent assist remains owned for printing; sampling stops.

If the action fails, the workflow closes the sampler for diagnostics but cannot pass verification.
If assist stops, changes owner, reconnects, faults, or changes direction during the window, the result
is inconclusive and the existing safety/recovery path wins. Sampling never keeps assist running and
never weakens stop confirmation.

## Observation validation

An ordinary assist stop-time `get_feed_info` reading is burst-local. It must not become
`Observation(status="measured")`. The current path that labels the record “counter restarts not
qualified” while later promoting it to measured is closed.

The sampled window is a separate `BurstWindowResult`; it is not converted into a finite-motion
`Observation`, because its decoder value is a lower bound rather than an exact displacement. Assist
stop events may carry `OBS_REJECTED` with the raw final reading for diagnosis. A future driver may
produce an `OBS_MEASURED` assist observation only if a declared hardware facility accounts for the
entire requested window without resets or gaps; this burst sampler does not make that claim.

Finite feed and retract observations are unchanged.

## Standalone adaptive-probe experiment

One supervised hardware experiment determines whether an unloaded adaptive assist probe is one
firmware burst on the current ACE 2 and firmware:

1. Put the printer in standby with no SD print, no paused job and no other openACE operation. Confirm
   the target head inlet is clear, the old filament is safely withdrawn, the source is present, and
   the operator has the normal stop/recovery controls available.
2. Enable diagnostic burst capture for adaptive probes, then run a normal standalone tool selection
   that uses the existing adaptive assist probe. Do not send a raw assist command and do not bypass
   the normal reservations, inlet guard, deadline or confirmed stop.
3. Start with the source tip visibly far enough from the inlet that the probe must advance freely.
   Let the normal swap perform successive bounded probes until arrival or its existing budget ends.
4. For every probe log: unit identity/session/firmware, slot, assist owner and operation ids, start ACK,
   every counter request/write/receipt timestamp, the complete raw tuple and validity flags, detected
   reset epochs, lower bounds and gaps, slot motion words, inlet edges and fresh post-stop reading,
   urgent and confirmed-stop evidence, and the operator-observed initial/final tip positions.
5. Repeat enough standalone swaps to include free advance, inlet arrival and the existing low-travel
   contact case. A probe is multi-burst if one assist op contains a corroborated counter reset. Missing
   or invalid samples make that probe inconclusive, never single-burst.

One corroborated reset disproves the single-burst assumption. Repeated complete windows with exactly
one epoch qualify only this model/firmware and sampling cadence; a firmware or unit-generation change
requires the experiment again.

## Consequences for adaptive probing and measurement

Until the experiment is complete, the operator decision leaves the live adaptive `< 5 mm` contact
rule unchanged. The new sampler records evidence beside it, without changing motion. The stop-time
reading nevertheless stops being generally reusable as measured distance outside that explicitly
temporary rule.

After the experiment:

- **If probes are multi-burst**, remove the final-reading contact rule. `verified` means useful free
  progress occurred. `activity` means progress was observed but not quantified enough; it is not
  contact. `no_observation` is inconclusive and may use the existing bounded retry/nudge policy, never
  assert obstruction from the counters alone.
- **If probes are consistently single-burst**, contact may use a complete sampled window only: no
  inlet arrival, confirmed stop, one epoch, no gaps or invalid samples, and a decoder lower bound
  below the qualified threshold. The last stop-time reading alone remains insufficient.

Measurement never credits a raw stop-time assist reading. It may grant
`floor(max(0, decoder_lower_bound_mm - 3))` only from a complete, correctly correlated sampled window;
`activity`, `no_observation`, a gap, or an ambiguous reset grants zero credit and ends the supervised
stage without establishing an obstruction. Reverse credit uses the normalized rollback sign and the
same lower-bound rule.

## Tests and delivery

Driver tests cover single burst, coherent resets, reset between polls, multiple missed bursts,
ambiguous drops, invalid siblings, wrong sign, rollback normalization, slow/refused reads,
single-flight behavior, threshold crossing, session/identity/owner changes, stop/cancel priority,
bounded settle and immutable JSON-safe results. Emulator tests must model burst-local resets rather
than a cumulative assist counter.

Coordinator tests cover window ordering around the action and barrier, zero/unavailable extrusion,
all four published verification states (`passed`, `failed`, `disabled`, `unsupported`) plus the three
sampler evidence verdicts, and preservation of persistent assist ownership. The hardware probe
experiment precedes any change to contact or measurement-credit behavior. Load verification then gets
the normal swap check and monitored print gate.

## Review constraint (Claude): close the gap only together with its consumers

Marking assist stop-time readings `OBS_REJECTED` breaks today's loads unless every consumer moves in
the same change:

- the load loop (`select.py` `_assist_load`) returns "load probe has no reliable measured forward
  travel" when a probe's travel is missing, and uses the travel for overfeed detection
  (`forward > expected`);
- the adaptive flow uses it for discovery and contact;
- measurement uses it for credit.

**Order therefore:**

1. **The sampler lands record-only**, beside today's behaviour, and adds diagnostic burst capture for
   the experiment. No observation status changes, and no motion or decision changes.
2. **The hardware experiment.**
3. **One change migrates every consumer and closes the gap together**, reviewed as a unit:
   - probe contact and forward accounting move to the sampled window's evidence, or to an explicit
     burst-local reading that is not `OBS_MEASURED`;
   - overfeed detection uses the commanded bound where travel is a lower bound;
   - measurement credit follows the rule above.
4. **Load verification** on top.

At every step a standalone swap and an adaptive load must behave exactly as today until step 3's
reviewed change.

## Experiment result (2026-09-29, ZR-Ultra, ACE 2 V1.1.31, 8a251f2)

`burst_capture: adaptive_probes` was enabled for 8 standalone swaps (T0/T1 × 4, all clean) and
captured 12 adaptive assist probes at a 0.2 s sampling interval (about 0.4–0.6 s actual):

| Result | Value |
|---|---|
| Corroborated resets in any probe | **0** (12/12 probes a single burst) |
| Decoder | rose steadily from 0 to the end in every probe: 168–174 mm (shorter probes), 338–416 mm (10 s probes) |
| Samples per probe | 7–26 |
| Timed-out reads | 4 probes had one `get_feed_info` read time out (about 3 s); the counter kept climbing across the gap |
| Sampler verdicts | 7 verified, 5 `activity` (each downgraded by that single timed-out read) |

**Conclusion.** On this unit and firmware, an unloaded adaptive probe is one continuous burst. Its
stop-time decoder reading is the probe's whole travel. The probe contact rule (`< 5 mm`) and
measurement's assist credit therefore rest on valid evidence **for probes**. The multi-burst behaviour
seen during printing comes from buffer regulation while the extruder pulls: it applies to the purge and
printing, not to an unloaded probe.

**Not covered:** the low-travel contact case (no probe met resistance in this run). A firmware or unit
change requires the experiment again.

**Consequences for step 3 of this design:**

- Probe stop-time readings stay `OBS_MEASURED`, qualified by this experiment for ACE 2 V1.1.31. This
  is recorded as an explicit per-profile qualification (`AceProfile`) rather than an unconditional
  rule, so a new firmware must requalify.
- The validation gap closes for assist sessions that are *not* unloaded probes (regulated assist),
  where the stop-time reading is `OBS_REJECTED`.
- Purge verification uses the sampler (a regulated, multi-burst window).
- The timed-out mid-probe reads show that `get_feed_info` can be slow during active assist. The
  sampler already treats a timeout as a gap; the verification threshold must tolerate gaps (the lower
  bound still counts every read that answered).
