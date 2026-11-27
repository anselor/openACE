# Track 6 — verification drives retries (last)

**Status: draft (Claude), for Codex cross-review.** Vocabulary: [00-evidence.md](00-evidence.md).
Awaiting operator decision D2.

## Goal

The Bambu-like rule the operator asked for: when a load does not extrude as expected, pull back,
reload and try again, up to 5 times, then pause. Here "does not extrude as expected" is a
*qualified negative criterion*, not today's low lower bound.

## Catalogue rows

F6, F7, and the verification half of M6.

## Current defect to fix first (independent of D2)

`load_verification.py:110-119` classifies `failed` whenever the sampler lower bound is below the
threshold and `reason` is empty, even with gaps. The driver records gaps (invalid samples, wrong
direction, ambiguous resets) without setting a window reason (`drivers/burst_sampling.py:245-282`).
Change:

- a lower bound ≥ threshold → `passed` (feeder activity only; 00 §2);
- a lower bound < threshold, with any gap, reset ambiguity or unknown coverage → `unverified`;
- `failed` is reserved for the qualified criterion below; until it exists, the classifier never
  emits `failed`.

The existing test pinning the old decision (`tests/coordinator/test_load_verification_stage1.py:120`)
is updated deliberately.

## Qualifying a negative criterion

Record-only data collection continues on every swap and print. A negative criterion needs:

1. **Sampling coverage:** (amended: Codex review) establish a defensible bound on missed motion
   for the declared firmware/profile, including request latency, scheduling gaps, resets and burst
   duration. The shortest burst seen in a finite experiment is not a guaranteed minimum. Dense
   polling and zero recorded gaps alone cannot prove absence of missed bursts. If no sufficient
   bound can be established, keep the result unverified or change the measurement mechanism;
   qualification must not assume success in advance.
2. **Slack bound:** an upper bound on how much the extruder can draw from tube slack without the
   ACE feeding, per route. This is measured.
3. **A false-failure rate** near zero across a stated number of real swaps, with no induced faults.
4. **A true-failure demonstration:** an induced no-grip and an induced break, each detected.

Promotion to a retry trigger is an operator decision, with that data presented.

## Once qualified (D2 approved)

(amended: Codex review) Qualifying a negative verification criterion does not automatically qualify
its physical treatment. For a `VERIFY_FAILED` load:

1. Consult track 5's phase/source/grip and recovery contract plus all blocking failure classes.
   A diagnostic re-purge is **optional and separately qualified**, with a target-owned extrusion,
   thermal and shared-budget envelope. There is no unconditional 10–20 mm move. Later feeder
   activity may satisfy a qualified verification predicate, but does not prove that slack was the
   cause or that filament exited the nozzle.
2. If the target's qualified disengagement/unload contract and track-3 bounds allow it, unload the
   attempted filament, reload and re-verify, consuming one shared `load_attempts` opportunity.
   Material identity alone does not authorise that unload; partial phase or uncertain grip can
   require a pause instead. All consumed physical budgets persist across RESUME.
3. If treatment is not admissible or attempts are exhausted, perform only still-safe reserved
   cleanup, then pause with the truthful position/stop states and suspected causes. Parking is
   never invented when cleanup fails.

Inner loops never multiply the outer attempts.

## Tests

- **Classifier:** gaps give `unverified`; no gaps with a low bound give `unverified`, not `failed`,
  until qualified; a high bound gives `passed`.
- **After qualification:** n−1 failures then a pass commits; n failures park and pause; RESUME gets n
  fresh attempts with physical budgets carried over.
- **A fault during the cleanup unload** (stop unconfirmed, disconnect) ends in the correct 00 §4.4
  state.
- A qualified negative criterion with no qualified physical treatment yields a pause, not a
  diagnostic re-purge or unload. A missing coverage bound never produces `failed`, including after
  a firmware change. (amended: Codex review)
- A new fault or phase-evidence loss during an admitted diagnostic/recovery action prevents its
  next motion, retains obligations, and does not reset attempts/exposure. (amended: Codex review)

## Does not do

It does not claim nozzle output. It does not turn the metric into retries before qualification and
operator approval.
