# Track 1 — close unsafe continuation

**Status: draft (Claude), for Codex cross-review.** Vocabulary, states and failure classes:
[00-evidence.md](00-evidence.md). Line numbers are committed HEAD (d7d451a; code identical to
deployed 2e27bdc).

## Goal

No filament or extruder motion follows an outcome that leaves motion, position or head content
unresolved, and nothing unresolved becomes a verified load. This track adds no new recovery
motion. It removes continuations that the current code performs on insufficient evidence, and it
makes those outcomes typed so later tracks can decide on them.

## Catalogue rows

U5, U7, U10, N1, N2, L7 (typed classification), U4 (the message-text retry part only), U12 (tip
versus clearing phase definition only), and M16 (operator alarm).

## Invariants

1. **I1 — a possibly-executed move leaves an obligation.** Any motion command the device may have
   accepted or executed, whose completion is not positively observed, leaves a stop obligation at
   the driver/executor boundary:
   - acknowledgement failure after write (`drivers/runtime.py:737-744`);
   - bound expiry (`runtime.py:845-858`);
   - transport loss mid-move.

   The obligation exists before any caller sees the failure. Callers cannot forget it. The class is
   `POSSIBLY_EXECUTED`, distinct from `NOT_SUBMITTED` (refused before write).
2. **I2 — no motion on a unit with an unresolved stop.** Admission (`_busy_reason`,
   `runtime.py:682-707`, and the coordinator's `_unit_stop_refusal`) consults the obligation set
   from I1, not only still-represented moves. This holds across driver replacement (with track 2's
   reconnect handling).

   Known limitation (re-review round 2, residual gap 1): driver stop obligations are
   slot-granular. The obligation set says *that* a slot has an unresolved stop, not *whose* it is,
   so it cannot describe two independent causes on one slot. The executor's owned-stop exemption
   (an operation's own rollback edge-stop does not block that operation) is therefore keyed by
   token/session/slot, and an unrelated obligation on the same slot as the operation's own
   in-flight stop is protected today only because the ACE 2 stop engine supersedes the prior stop
   verdict when a new stop replaces the slot record, which removes the owned exemption. This is
   pinned by `test_ace2_external_same_slot_stop_invalidates_owned_exemption`. The future fix is
   ownership in the obligations interface: each obligation carries its cause/owner/session and an
   evidence generation, so an exemption can never mask another cause. A unit whose driver does
   not supersede the owned token on a second same-slot stop must not be admitted until that
   contract exists.
3. **I3 — retry eligibility is typed.** Every retry decision in select, unload, adaptive and
   edge-feed consumes the failure class and precedence of 00 §5. `UNLOAD_RETRYABLE`
   (`select.py:998-1002`) and all `"no-progress" in why`-style tests
   (`select.py:1089-1094, 1195`; `adaptive.py:278-282`; `adaptive_flow.py:248, 260`) are
   removed. A message whose text tells the operator to inspect before further motion maps to a
   non-retryable class.
4. **I4 — a finished operation does no more work.** Every workflow loop checks, before issuing
   its next command, that its operation handle is still open. An abort that ran and finished inside
   an event callback (`recovery.py:230-249`) therefore ends the loop (U7). `_aborting(op)` is not
   sufficient because the abort clears its own flag.
5. **I5 — unreadable is not permissive.** An unreadable slot flag (`present is None`,
   `unload.py:395`) and an unreadable configured inlet sensor both yield `SENSOR_UNREADABLE`. That
   is a stop condition with one bounded re-read. A configured sensor never acquires sensorless
   semantics.
6. **I6 — verified commit requires current head evidence.** Before `loaded.set(...verified...)`
   (`select.py:977-981`), the head's configured inlet must read present *now*. If the target
   declares that the inlet may legitimately clear during its purge, it must declare that as an
   expected transition in its contract (track 5). An unexplained clear or an unreadable reading
   gives the head content `continuity_unestablished(source)`, not verified, and the outcome is a
   pause in `STOPPED_POSITION_UNCONFIRMED`. A later return of presence does not upgrade it (N1).
   Re-review round 3: likewise a hand-fed tool never promotes presence over any deliberately held
   unknown head (interrupted, forgotten or continuity-unestablished), whether or not a historical
   source is recorded; a failed ACE load is held with no source. The head needs explicit
   resolution: `OPENACE_RECOVER CONFIRM=1` (with the destination), `EMPTY=1`, or manual removal
   followed by `EMPTY=1`. FORGET discards history but is not such evidence, so after FORGET a
   hand-fed tool still needs CONFIRM.
7. **I7 — recovery does not accept contradictory evidence.** `_recover_heads`
   (`recovery.py:448-454`) evaluates all three sensor values against all load-evidence states:

   | Record | Sensor present | Sensor clear | Sensor unreadable |
   |---|---|---|---|
   | verified loaded | keep | contradiction (M7): **pause**, never downgrade to empty | contradiction: keep "historical", pause |
   | verified empty | contradiction: pause | keep | pause |
   | never-recorded or previously established empty, with no interrupted-motion/fragment evidence | the existing attribution question | use only the target's established empty-head policy | pause |
   | interrupted, deliberately forgotten, contradictory or possible-fragment unknown | attribution/repair question remains | **not verified_empty**: clear inlet alone cannot settle the head contents | pause |

   The split above is mandatory: passing through `unknown` cannot erase the evidence that made a
   loaded-to-empty promotion unsafe. Declared sensorless heads keep their own evidence contracts;
   never-recorded is not blanket proof of an empty hotend. (amended: Codex review)
   Exception (review narrowing 2): the refusal of a CONFIRM over an unreadable sensor applies to a
   qualified presence sensor; for an intentionally unqualified sensor, CONFIRM is accepted as explicit
   operator evidence (`user_confirmed`), recorded as operator confirmation, never as sensor
   corroboration, and an unreadable configured sensor is never called "sensorless".
8. **I8 — the temperature guard applies on every attempt.** It is not dropped on retry
   (`unload.py:300`, U10).
9. **I9 — the "runaway assist" alarm.** When an assist-off stop stays unconfirmed during a pause,
   status carries a top-severity notice. The message says openACE cannot stop that unit, and tells
   the operator to power off or unplug it (M16).

## Decision table

| Condition | Programmed response | Terminal state |
|---|---|---|
| ACE move ack/bound/transport failure | Obligation (I1); confirmed stop via the executor. Confirmed: use a justified possible-displacement bound including overshoot, or mark position unknown when none exists; never assume requested length is a physical maximum. Class `POSSIBLY_EXECUTED`, then a later track decides (amended: Codex review) | Stop confirmed: `STOPPED_POSITION_UNCONFIRMED` unless track 3 re-establishes the position. Otherwise `STOP_UNCONFIRMED` |
| Unload reverse fails, stop unconfirmed | No further motion on the unit | `STOP_UNCONFIRMED` |
| Slot or inlet unreadable during motion | Confirmed stop; one re-read after a bounded settle (≤ 1 s) | Still unreadable: `STOPPED_POSITION_UNCONFIRMED` |
| Operation finished by a callback abort mid-loop | Loop exits at its next check; no command issued | Whatever the abort established |
| Inlet clears during purge, not declared by the target | Confirmed stops; head `continuity_unestablished` | `STOPPED_POSITION_UNCONFIRMED` |
| Loaded head, sensor clear at RECOVER | No downgrade; report the contradiction | Remains paused |
| Assist-off unconfirmed during a pause | Top-severity notice | `STOP_UNCONFIRMED` |

## Tip versus clearing phase (U12)

The rollback-assist hook during the vendor tip macro assists the macro's fast pulls, so it is
mode-independent by design. `pairs` / `rollback_assist` select only the *clearing* phase. Track 1
does not change the hook. It records the phase in the unload status and tests inlet edges during
the tip macro in both modes. Any change waits for track 5's tip contract.

## Fault-during-recovery tests (flow-level, assert command order and totals)

- **U5:** the ack timeout on a reverse leaves an obligation, and the next feed is refused.
  - Both at the driver level (the reproduction in the Codex review, `runtime.py`) and at the
    workflow level: the sequence `retract, retract, stop` must become `retract, stop, …`.
- **Stop timeout during the stop that follows a possibly-executed failure:** no motion, and
  `STOP_UNCONFIRMED`.
- **U7:** a slot-removed callback abort during a clearance retract; the loop issues zero further
  commands. Plus an unreadable slot flag mid-reverse.
- **N1:** the inlet clears during `finish_load`; the load does not commit as verified.
- **N1 variant:** the inlet clears and then returns before commit; still not verified.
- **N2:** an unreadable inlet at RECOVER on a verified-loaded head; not accepted.
- **Unknown laundering:** loaded -> interrupted/held unknown -> clear sensor -> RECOVER must not
  become verified_empty. A never-recorded head is assessed under its separate target policy, not
  confused with the interrupted case. (amended: Codex review)
- **L7:** no retry decision changes when every reason string is reworded (a mutation test: replace
  reasons with random text).
- **A second fault arriving while the first stop is being confirmed** leaves both obligations held.
- **Operator abort during a stop wait:** no further command.

## Does not do

- No new recovery motion, no parking, and no retries beyond those already present.
- No changes to the existing stop engine's timeout tolerance (the hardware-proven one `:retry`).
- The position ledger belongs to track 3. Track 1 records attributable partial/possible motion and its uncertainty, or invalidates position;
  it does not invent finite bounds before track 3 establishes them. (amended: Codex review)

## Consequence to state honestly

Some swaps that retry today will pause after track 1: a reverse fault, message-matched retries. That
is intended, because those retries were moving filament on insufficient evidence. Tracks 3 and 5
restore justified automatic recovery for them.

## Operator decision 2026-10-04: trust the head sensor; infer failure from event sequences

Operator, verbatim:

> I think the normal flow is you should trust the head sensor. You should also propose the sensor has
> failed in a sequence of events that *should* trip it but does not and conclude that the sensor has
> failed as a result of eliminating other possibilities.

Consequences (supersede the I7 rows "verified loaded + clear → contradiction" and F3 "restored load +
clear → contradiction"):

- **Presence (in or out).** A clear reading on a head recorded loaded is trusted: RECOVER records it
  empty, as before track 1. A present reading is trusted as presence.
- **Not provenance.** The sensor cannot identify which spool is present. The provenance rules (F5, R1,
  round 3: an unknown head is never relabelled, and a hand-fed tool cannot verify ACE filament) remain.
- **Sensor health.** A head's sensor becomes **suspect** only from an event sequence that should have
  changed it but did not, after eliminating other explanations. While suspect, openACE does not trust
  it for that head, alerts, and asks the operator to confirm loaded or empty. The proposed sequences
  S1–S5 await operator confirmation:
  - **S1:** a measured ACE retract of at least the route length ending in slot-empty, while the head
    still reads present.
  - **S2:** during printing, the head reads clear while the slot is present and the buffer refills.
  - **S3:** a full known arrival distance with no contact and no trip. This pauses as "sensor failed or
    tube disconnected".
  - **S4:** never changes across a completed measured unload.
  - **S5:** chatter with no motion.

### Refinement 2026-10-04: no sensor diagnosis; report the evidence and possible causes

Operator, verbatim:

> It's not really your job to diagnose the sensor. The user should be able to figure that out with the
> information provided by openACE in the event that happens. We just need to report what we know with
> the available data and note the sensor as a possibility in the cases where it's a possible cause.

This supersedes the "sensor health / suspect" bullet and S1–S5 above:

- There is **no sensor-health state, suspect flag or guided check.** Presence readings are trusted.
- Where an event sequence is inconsistent with the readings, openACE pauses with a message stating what
  it observed (measured travel, sensor readings, slot state) and the possible causes, **naming the head
  sensor where it is one**. Examples:
  - no arrival after the full known distance → "filament did not reach the head sensor after N mm
    without resistance: route, tube, or head sensor";
  - head clear while the slot is present during a print → "head sensor reads clear but the ACE slot is
    still loaded: filament break, tube disconnected, or head sensor";
  - still present after a completed bounded unload → "head sensor still reads present: filament retained
    at the head, or head sensor";
  - an unstable reading with no motion → "head sensor reading unstable".
- Provenance rules are unchanged: presence never identifies the spool.
