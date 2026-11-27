# Load verification: prove the extruder takes the filament, retry up to 5 times (design, 2026-09-28)

**Status: proposed, revision 2 (Claude).** This is the operator's rule, 2026-09-28:

> "If there's ever a feeding error we should always pull back and try again a configurable number of
> times. Bambu usually will try 5 times and then give the user a chance to fix before resume and try
> again. We should mirror that."
>
> "The 5 retries was specifically related to loading filament and verifying it extruded. Which is
> probably best verified by seeing that after load that extruding filament results in an expected feed
> from the ACE."

## The idea

A load is not proved by the inlet sensor alone. The sensor proves the tip reached the head; it does not
prove the extruder gripped it. When the extruder draws filament, the ACE's buffer assist must feed to
keep up, and the ACE measures that feed on its encoder.

So **after the load, the purge is the proof**: the purge extrudes a known filament length, and the ACE
must report feeding a reasonable share of it. If it does not, the extruder is not taking the filament
(the tip missed the gears, it slipped, or it is blocked). We pull back, reload and verify again.

## The loop

For each selection that loads a head from an ACE source:

1. Load as today: an adaptive or plain feed to the inlet, then capture.
2. **Purge with a measured assist window.** Buffer assist runs during the purge, as today. The purge's
   filament length is `purge_mm3 / (π·(d/2)²)` for the filament diameter, or the target's reported
   extruded length. The ACE's travel over exactly that window is read (see "Reading the travel").
3. **Verify:** `ace_travel ≥ load_verify_fraction × extruded_length`. The default fraction is 0.3: a
   lenient bound, because the buffer absorbs some and the operator rule is that any real movement
   counts. A strict band is wrong here; this catches "nothing moved", not "10 % short".
4. **On failure:** pull the filament back out of the extruder (the paired extruder retract that unload
   already uses) and clear of the inlet and hub (the hub-jam rule). Then go to 1.
5. **After `load_attempts` attempts** (default 5, counting the first), pause, never cancel. The message
   names the source, the head, the attempts, and the travel versus the extruded length each time, and
   says what to check (the extruder gears, the tip, the tube at the head). **RESUME starts a fresh
   `load_attempts`**, which RESUME already does, because it redoes the swap.

The same loop also covers the other load-leg failures that pause at once today, all of them "the
filament did not get where it must": a probe error, an overfeed without the inlet tripping, an
exhausted budget, a failed plain feed, a failed capture step. Each of those also pulls back and retries
within the same `load_attempts` count.

**Safety conditions are never retried.** They pause at once and need OPENACE_RECOVER, as today:

- an unconfirmed stop or an unresolved stop obligation;
- a disconnected unit, or a changed session or identity;
- a device fault that needs RECOVER;
- an empty source slot;
- a pull-back that itself failed.

The classifier works from typed evidence (architecture step 4's `MotionResult`/`ActionResult` and the
operation's held obligations), never from message text.

## Reading the travel over the purge window

The assist that runs during the purge is the persistent owner that keeps running into the print.
There are two ways to measure the window; the choice depends on firmware evidence:

- **(A) Preferred, if the ACE2 allows it:** a driver capability `assist_travel(slot)`. It returns the
  measured travel of the running assist session so far, as an `Observation`, read at the start and the
  end of the purge without stopping the assist. It needs evidence that `get_feed_info` counters are
  monotonic within one assist session and do not restart. The telemetry notes say "counter restarts not
  qualified", so this must be checked on the hardware first: a scripted read during a manual assist.
- **(B) Fallback, known to work:** stop the assist after the purge, which yields its `Observation`,
  verify, then restart the assist for the print. This costs one confirmed stop and one start per swap,
  and it carries the ACE2 stop-acknowledgement behaviour that the stop engine already absorbs. Outside a
  print the assist is stopped after a load anyway, so the observation is free there.

A unit that **cannot measure travel** (ACE 1, a future AMS) cannot verify this way. It keeps today's
evidence, the head sensor present after the purge, and retries only the load-leg failures. Its status
says the load is unverified.

## Configuration

| `[openace]` option | Default | Meaning |
|---|---|---|
| `load_attempts` | 5 | Attempts in total, including the first; valid range 1..20. Replaces the internal `load_retries` (4). |
| `load_verify_fraction` | 0.3 | The share of the purged length the ACE must report feeding; valid range 0..1, and 0 disables verification. |
| `unload_attempts` | 5 | For symmetry with the unload side (replaces `unload_retries`). |

## Status

`printer.openace` shows `load_verify: {attempt, of, extruded_mm, ace_travel_mm, verdict}` for the
latest load, so a slicer or UI can say "load attempt 2 of 5: extruder not taking filament".

## Tests

- A load whose purge shows ACE travel passes on the first attempt.
- A load whose purge shows no ACE travel pulls back and retries: n−1 bad then good loads with no pause;
  n bad pauses with the attempt table; RESUME gives a fresh n.
- Each safety condition pauses at once, with no retry.
- (A) and (B) each have a driver-level test; unmeasured units skip verification.
- Config ranges; a fraction of 0 disables verification.

## Order

This lands after architecture step 4's stage 4 (typed motion and action results). The travel-reading
choice between (A) and (B) needs one hardware check first: read `get_feed_info` during a manual assist
while extruding, and see whether the counters grow monotonically. It gets the independent review and a
print gate, like every load-path change.

## Codex design review (2026-09-28): to be folded in before implementation

1. **Carry motion and stop evidence on the feed result.** `FeedAttempt`/`EdgeFeedResult` must carry
   the terminal `MotionResult`/`StopResult`, so the classifier never parses text. Status projection
   can leave it out.
2. **The printer target reports the extruded length.** `finish_load` reports the filament millimetres
   it actually extruded, including a partial run. Where it cannot, verification is *unsupported*; the
   length is never inferred from a diameter setting.
3. **A zero purge proves nothing.** Expected extrusion of 0 means verification is disabled or
   unverified, never passed. A target may declare a dedicated verification extrusion instead.
4. **Option A needs correlation.** Both readings must carry session, slot, assist owner/op and a
   counter epoch or generation. A reset, wrap, reconnect or owner replacement rejects the comparison.
5. **Option B preserves the owner's lifecycle.** The verification stop's observation is correlated to
   the original assist op. The restart keeps the lease, destination, abort scope and session. A failed
   restart pauses in a recoverable held state, with no orphaned or duplicate owner.
6. **A narrow measurement window.** It is armed after assist is acknowledged, immediately before the
   extrusion, and closed after the printer action and its motion barrier. A bounded settle allows for
   ACE lag, never long enough to trip `assist_error`.
7. **The retry pull-back is an unload.** After a purge the tip may be molten, so the pull-back uses the
   target's tip-shaping/unload recipe and needs confirmed complete withdrawal. A failed pull-back stays
   a safety condition.
8. **Retries don't multiply.** The outer `load_attempts` resets per-attempt state but keeps cumulative
   safety limits. Inner retry loops (the probe's contact retry) must not turn 5 attempts into dozens of
   moves.
9. **Registry honesty.** The head stays unknown until verification passes, and a failed verification
   never publishes a verified load. On exhaustion, the held operation carries the real physical
   uncertainty.
10. **Distinct verdicts:** `passed`, `failed`, `disabled`, `unsupported`.

Codex prefers option B unless the live counters prove stable *and* the API carries
session/owner/epoch correlation.

## Hardware finding (2026-09-28, print on 07eb7c5): feed counters are per burst

`OPENACE_FEED_INFO` was polled every ~6 s during printing, with buffer assist on and the extruder
pulling. The active slot's `get_feed_info` counters were **not cumulative** within one assist session:

- slot 3 while printing T1: 7, 5, 6, 6, 0, 2 mm;
- slot 0 while printing T0: 3, 3, 1 mm.

The ACE refills the buffer in short bursts, and each burst resets the counters to that burst's own
length. Consequences:

- **Option A is impossible:** the start and end readings do not bracket the window.
- **Option B measures only the last burst:** reading at assist stop does not measure the purge.
- **Existing code** (Codex): an assist session's stop-time reading is `OBS_MEASURED` through a
  validation gap (`telemetry.py:143,200`, labelled "counter restarts not qualified"). The adaptive
  probe's "travel < 5 mm = contact" (`adaptive.py:237`) and measurement's assist credit
  (`measure.py:557`) therefore rest on the last burst. A multi-burst probe that ends on a short burst
  would read as contact. The consequence is an unnecessary pull-back and retry, not a halt; measurement
  under-credits (conservative).

**Decision:**

1. Build **driver-owned burst sampling** first. The driver reads the counters single-flight, several
   times a second, through a window, correlated to session, slot and assist owner and timestamped. It
   sums a **lower bound** (a drop means a new burst) and reports one of three results:
   - `verified`: the lower bound is at or above the threshold;
   - `activity`: movement was seen but the amount is inconclusive;
   - `no_observation`.
   Only `verified` passes; the design decides what the other two do (not an automatic feed failure).
2. Use one hardware run of that sampler during adaptive probes to learn whether an unloaded probe is a
   single burst. Until then the probe's contact rule is **left unchanged**: it has run many live swaps,
   and a false contact costs a retry.
3. Close the validation gap either way: an assist stop-time reading must not be `OBS_MEASURED` unless
   the sampler vouches for the whole window.
