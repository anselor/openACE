# Recovery tracks — 00: evidence, states and the rules every track uses

**Status: draft for Claude/Codex consensus (2026-09-29).** Part of the replacement for
[`2026-09-29-load-retry-stage5.md`](../2026-09-29-load-retry-stage5.md), which is superseded once
this set is agreed. The failure catalogue it implements is
[`docs/diagrams/openace-recovery-catalogue.html`](../../diagrams/openace-recovery-catalogue.html)
(revision 3, commit 857d13c). The code review behind it is
[`docs/analysis/2026-09-29-recovery-catalogue-codex-review.md`](../../analysis/2026-09-29-recovery-catalogue-codex-review.md).
Row IDs (U5, L3, P1, N1 …) are catalogue revision-3 IDs.

Track files:

| File | Track | Draft owner |
|---|---|---|
| 01-track1.md | Close unsafe continuation | Claude |
| 02-track2.md | Pause and RESUME as one transaction | Claude |
| 03-track3.md | Position uncertainty and bounded cleanup | Codex |
| 04-track4.md | Attribution, identity, standalone continuation | Codex |
| 05-track5.md | Qualified target recovery contracts | Claude |
| 06-track6.md | Verification drives retries | Claude |

Each file is cross-reviewed by the other agent.

## 1. Operator rules (binding), as interpreted by consensus

1. **Programmed recovery first, then pause, never end a print for a filament problem.** A
   programmed recovery is a *decision procedure*. It confirms stops, gathers evidence, then either
   performs a justified bounded action or concludes that no automatic action is justified. In the
   latter case it pauses with a precise instruction. It is not a promise of another filament move.
2. **Halts are reserved** for Klipper shutdown and heater safety, and for the printer being
   unpausable. An unprotected macro retains the fail-closed unwind even when native suspension
   succeeds: its remaining body must not continue after a failed selection. Failed suspension has
   its own explicit escalation in track 2. (amended: Codex review)
3. **A pause ends in one of the named terminal states (§4), truthfully.** openACE never invents a
   park position to satisfy the parking rule.
4. **Hub jam rule.** The incoming source is withdrawn clear of the merger before the occupant is
   moved further back. This also applies after a power loss or disconnect. If neither order can be
   justified, stop and ask.
5. **Reverse-motion evidence rule** (consensus wording of "no long retract unless the head sensor
   confirms filament"). Two kinds of reverse motion are distinguished.

   **(a) Disengagement reverse.** This is the coordinated extruder-and-feeder reverse that brings an
   engaged filament's tip up out of the head: tip shaping, then paired or rollback-assisted
   reverse. It happens *before* the inlet clears, so it cannot require a clear transition. It is
   permitted when:
   - the head's load is attributed to that source;
   - the inlet confirms filament at its start;
   - the target recipe for the frozen material bounds it (today: extruder remainder ≤ 200 mm,
     paired ACE reverse ≤ 50 mm observed);
   - preceding stops are confirmed.

   It ends at the fresh clear transition or at its bound, whichever comes first.

   **(b) Withdrawal reverse** is any feeder-only reverse beyond disengagement: hub clearance,
   occupant extension, incoming park, cleanup. It requires:
   - an attributable source position;
   - established freedom from extruder grip;
   - retained feeder engagement;
   - confirmed preceding stops;
   - a valid withdrawal bound.

   Freedom from grip is established this way:
   - **Filament previously engaged in the head:** successful disengagement (a) ending in a
     *fresh* inlet-clear transition produced by that disengagement.
   - **Incoming filament that never reached the head:** its attributable approach history
     (measured forward travel since a known datum, with no arrival).
   - **Sensorless targets:** they declare their own disengagement evidence in their target
     contract.

   Inlet presence alone never authorises pulling against gears.
6. **A short measured move is progress.** Carry the shortfall forward within the admitted envelope.
   Positive progress never overrides a fault, operator abort or exhausted physical/time/command
   budget. Unmeasured completion is not measured progress. A no-progress diagnostic probe must use
   an explicitly bounded small plan, not silently inherit the maximum device chunk. (amended: Codex review)
7. **No filament motion after an unconfirmed stop.** Obey an operator stop immediately.
8. **Attempts are maximum opportunities, not authority.** `load_attempts` and `unload_attempts`
   (default 5) cap retries. Physical envelopes cap them first: the source's retention floor, the
   cumulative occupant-extension cap, and the reserved cleanup envelope. Consumed physical budgets
   and position history carry across RESUME. Position *validity* is re-evaluated at RESUME (§3).

## 2. What each observation establishes

"Establishes" means a track may base a motion decision on it. "Does not establish" means it may
only be logged, or raise suspicion.

| Observation | Establishes | Does not establish |
|---|---|---|
| **Stop confirmed** (StopTicket finished in the same connected session) | Commanded motion on that slot has ended | Where the filament ended; whether it broke; whether it is still gripped |
| **Stop unconfirmed** | Motion may still be in progress; a stop obligation exists | Anything about position |
| **Inlet present** (fresh read) | Something operates the switch now | Which source; a continuous strand to the feeder or nozzle |
| **Inlet clear** (fresh read) | Nothing at the switch now | An empty hotend or gears; a clear merger |
| **Fresh inlet-clear transition caused by our own reverse of an attributed source** | That source's tip has passed above the switch (the unload case of rule 5) | That the merger is clear |
| **Inlet unreadable** (configured sensor returns None) | Nothing | It must never be treated as sensorless or as clear |
| **Slot present / empty** (ACE flag) | Something is / is not in the feeder slot | Where the filament's tip is; that the tail left the tube and hub (M9) |
| **Slot unreadable** | Nothing | Treat as stop: re-read after a bounded settle |
| **ACE encoder travel** (driver-accepted finite-move observation) | Feeder displacement during that move | Continuity to the head; a strand vs a fragment, slack or a spilled tube (M1, M5) |
| **Commanded extruder displacement after a completed barrier** | The extruder stepper moved | Filament extruded (slip, clog) |
| **Target extrusion report** (`openace_extruded_mm`) | The purge macro's phase and progress | Nozzle output |
| **Sampler lower bound ≥ threshold** | Feeder activity reached the threshold during the window | Nozzle output; continuity |
| **Sampler lower bound < threshold** | Nothing, even with zero recorded gaps: whole bursts can fall between reads | Insufficient feed |
| **Learned hub clearance / session forward reference** | Historical route distances | Absolute feeder-to-inlet geometry; how much filament the feeder still grips after a reseat |
| **Retained material identity** (config/slicer/RFID) | Which material the operator assigned | Any position |
| **Persisted record after restart** | What was intended or last written | The current physical load |
| **Operator confirmation** (explicit CONFIRM of a destination) | Operator-attested source identity at the head | Position beyond "at the head" |

## 3. Evidence lifetime

Every position and head-content fact carries its evidence and the events that invalidate it.
These events invalidate the positions of the affected sources (not their material identity):

- a slot presence edge invalidates that source's position/grip evidence and the shared-merger
  clearance assertion. Independently attributable displacement on a sibling source can remain
  recorded, but cannot authorise shared-path motion while clearance is unresolved; (amended: Codex review)
- driver replacement or reconnect of the unit, even to the same device UID;
- a session change;
- unattributed or inadequately bounded motion invalidates the potentially affected sources.
  Unknown-scope activity covers the whole dependent resource set. Attributable finite uncertain
  motion instead updates its interval only when a justified displacement bound exists (§4.1); (amended: Codex review)
- a pause during which the operator may have intervened. At RESUME, positions are demoted to
  *historical* and must be re-established by a safe known transition or explicit operator
  confirmation. Consumed budgets are *not* reset.
- a Klipper restart;
- route, geometry or target-contract changes invalidate positions relying on the changed datum;
- unexplained inlet transitions invalidate the related head/source evidence. Expected attributable
  transitions update evidence under the target contract rather than destroying it. (amended: Codex review)

A returning sensor level after an unexplained loss does not restore provenance (N1).

## 4. States

### 4.1 Source position (per source, per selection)

| State | Meaning | Reverse allowed? |
|---|---|---|
| `measured[lo, hi]` | Attributed coordinate interval with a known datum. Account partial travel and uncertainty. A possibly-executed finite command uses a justified maximum displacement, including overshoot/quantisation, not automatically its requested length. Unbounded assist or missing credible bounds makes position `unknown`. (amended: Codex review) | Only when the entire predicted interval satisfies every bound; see the calculation below. |
| `attributed_unmeasured` | Source is known; travel is commanded-only (ACE1, unmeasured units) | Only the target contract's declared bounded withdrawal (track 3) |
| `historical` | Last known before a pause or invalidating event | No; re-establish first |
| `unknown` | Nothing usable | No |

For forward-positive coordinates, reverse travel in `[r_min, r_max]` transforms `[lo, hi]` to
`[lo-r_max, hi-r_min]`. Retention requires `lo-r_max >= floor`; merger clearance requires the
resulting upper endpoint outside the merger. All coordinates must share an established datum.
Do not round a clamped distance upward into a floor violation. A telemetry plausibility envelope
is not itself a proven physical displacement bound. (amended: Codex review)

### 4.2 Head content (per head)

`verified_loaded(source, evidence)` · `loaded_stop_recovery_required(source)` (F8) ·
`engaged(source, k_mm)` · `above_inlet(source)` · `verified_empty` ·
`continuity_unestablished(source?)` · `possible_detached_filament` · `unknown`.

`verified_loaded` requires current declared target evidence consistent with provenance: usable
configured presence sensing, or the explicitly declared sensorless alternative. An unreadable
configured sensor never becomes sensorless. `verified_empty` requires established empty-head
evidence; inlet clear alone does not resolve interrupted/contradictory unknown or a possible
fragment. It is never a merger-clearance claim. `engaged(source, k_mm)` must label k as target
commanded progress, not measured filament position. (amended: Codex review)

### 4.3 Stop state (per unit/slot)

`stopped` (confirmed) · `stop_unconfirmed` (obligation held; blocks all motion on the unit's
dependent resources until recovered).

### 4.4 Pause terminal states

A pause reports a **position state** (`PARKED` or `STOPPED_POSITION_UNCONFIRMED`) plus any
**blocking flags** that apply: `STOP_UNCONFIRMED` and `INTERNAL_ERROR_HOLD`. The flags compose;
none hides another. `STOP_UNCONFIRMED` always forces the position state to
`STOPPED_POSITION_UNCONFIRMED`, and its instruction is shown first.

| State or flag | When | Operator instruction shape |
|---|---|---|
| `PARKED` | Stops confirmed; every involved source within a justified safe park interval or at a declared semantic/native park endpoint; an exact encoder coordinate is not required. (amended: Codex review) | "Fix <cause>, then RESUME" |
| `STOPPED_POSITION_UNCONFIRMED` | Position/parking is unestablished. Stops are confirmed only when the separate STOP_UNCONFIRMED flag is absent; the position label must not conceal that flag. (amended: Codex review) | "Check <sources>; RESUME will re-establish positions before moving" |
| `STOP_UNCONFIRMED` | At least one stop obligation outstanding | "Check <unit>; if it is still feeding, power it off. RECOVER, then RESUME" |
| `INTERNAL_ERROR_HOLD` | Non-typed exception contained at a boundary (track 2, D4) | "Internal error <id>; RECOVER reports what it restored; RESUME re-attempts once only if integrity is established" |

The status and the pause message name the state, the sources, their positions with evidence, and
the budgets consumed.

## 5. Typed failure classes and retry eligibility

Every motion or target-action outcome is classified from structured results, never from message
text. An outcome carries the **set** of all classes that apply, not one winner:

- **Every blocking condition applies.** A retry is permitted only if *every* class in the set is
  retry-eligible and all blocking obligations/preconditions are resolved. Merely retaining an
  obligation in a held record does not satisfy it. Unresolved obligations remain recorded and
  prevent the retry. (amended: Codex review)
- The order below only chooses which cause the message leads with. The original mechanical cause is
  always kept in the message and status.

| Message order | Class | Retry-eligible on its own? | Notes |
|---|---|---|---|
| 1 | `OPERATOR_ABORT` | No | Obey immediately |
| 2 | `STOP_UNCONFIRMED` | No | Terminal `STOP_UNCONFIRMED` |
| 3 | `SESSION_OR_DEVICE_CHANGED` | No (within this attempt set) | Positions invalidated (§3) |
| 4 | `POSSIBLY_EXECUTED` (accepted or possibly-written command failed: ack timeout, bound expiry, transport loss) | Only after a confirmed stop. A finite command uses the justified possible-displacement bound of §4.1; requested length alone is insufficient. (amended: Codex review) An assist or other unbounded motion makes the position `unknown`, so no withdrawal until it is re-established. | U5 |
| 5 | `SENSOR_UNREADABLE` | After a bounded re-read only | U7, N2 |
| 6 | `DEVICE_ERROR(code)` | Only for declared clearable codes on the recovery dependency set, including retained earlier obligations; the clearing move also requires its own safe admission | M13; `motor_error` never. (amended: Codex review) |
| 7 | `TARGET_ACTION_FAILED(phase, before_motion?)` | Only if `before_motion` is true, or the target contract says the phase is recoverable (track 5) | U3, F5 |
| 8 | `INTERNAL_ERROR` | No automatic retry | D4 |
| 9 | `NOT_SUBMITTED` (refused before any possible motion) | Only after its cause permits retry | No displacement charged; elapsed time/admission attempts remain bounded. (amended: Codex review) |
| 10 | `CONTACT` / `NO_PROGRESS` (measured) | Yes, within physical envelopes | L2, U6 |
| 11 | `NO_ARRIVAL` (envelope fed, inlet never tripped) | After justified complete withdrawal, within retention, cleanup and cumulative no-arrival forward budgets; similarity alone is not a cutoff | L1, M5; see §6.1. (amended: Codex review) |
| 12 | `VERIFY_FAILED` | Not yet (track 6; operator decision D2) | F6 |

## 6. Cleanup reservation

Before any forward motion that could place filament in the merger or head, the selection reserves
a **cleanup envelope**: the commands, measured catch-up, stop-confirmation time and travel needed to
withdraw the incoming source to its fixed park target. It is debited globally and cannot be
consumed by forward motion. It becomes unavailable after an operator abort, lost attribution, a
changed session or an unresolved stop. Its exhaustion leaves `STOPPED_POSITION_UNCONFIRMED` with
"incoming possibly in merger", and blocks occupant motion. Detail is in track 3.

### 6.1 Cumulative no-arrival forward exposure (L1, M5)

(amended: Codex review) A popped tube can spill filament around the gantry. Therefore each physical
source has a cumulative forward-exposure budget for its approach attempts, shared across aliases,
inner retries and RESUME. Reverse motion does not refund it. Similar failure distances do not by
themselves diagnose a popped tube or end attempts.

Proposed default: **2 × A**, configurable per source, where A is the frozen finite **single-approach
arrival envelope including its margin**. An existing learned/known approach reference may help
choose A; learned hub clearance must not be renamed feeder-to-inlet route length. Where no valid
reference exists, use an explicitly bounded configured discovery/arrival envelope. Freeze the chosen
value and its basis before motion; later forward travel or RESUME cannot increase it. This is a
spill-exposure policy, not proof that spilling up to this amount is harmless. The numeric default
requires operator acceptance as part of track 3's physical-budget configuration.

Reserve possible forward exposure before each approach command, including its displacement
uncertainty; use attributable measurements to reconcile only when they justify a tighter bound.
A lower-bound-only observation cannot justify refunding unobserved exposure. For assist without a
credible forward bound, use a bounded alternative or refuse further approach under this contract.
Debit all approach motion, not just the final command that returns NO_ARRIVAL. A successful terminal
selection closes the selection budget; a failed selection/retry does not. A genuinely established
new physical repair episode follows track 4, never an implicit RESUME reset.

At exhaustion, admit no further forward attempt. Perform only already-reserved, still-safe cleanup,
confirm stops and report STOPPED_POSITION_UNCONFIRMED with "tube disconnected?" explicitly a
suspicion and the consumed exposure shown. Preserve any separately established incoming/occupant
park facts in status, and add STOP_UNCONFIRMED if necessary. Exhaustion establishes neither the
cause nor global path continuity; do not claim all sources/path are safely parked from it.

Test exhaustion with different attempt lengths, measured overshoot, missing observations, both
measured/unmeasured units, two tool aliases, and repeated RESUME. A retreat or an updated learned
reference must not restore the allowance.

## 7. Suspicion vocabulary

When evidence supports a hypothesis but does not establish it, messages say *suspected* and list the
evidence. Examples: "nozzle clog suspected (extruder reported 40 mm, feeder lower bound 2 mm, one
sampling gap)" and "possible fragment". A suspicion never authorises motion by itself.

## 8. Pending operator decisions (joint recommendation, awaiting approval)

- **D1. Fewer automatic physical treatments at first.**
  - Kept: evidence-sound pull-back-and-retry after a measured contact or no-arrival, within the
    cleanup envelope and a fixed park target.
  - Deferred: other treatments (wiggle, heat bump, stub purge, push-through) until each is
    qualified on hardware.
  - Consequence: more pauses than Bambu-like behaviour, for now.
- **D2. Verification stays observational.** The automatic unload and reload on a failed purge
  check waits for a qualified negative criterion and real false-failure data, which defers the
  requested 5-retry loop.

## 9. Anomalous readings: report, do not diagnose (operator, 2026-10-04)

Operator, verbatim:

> this applies to all sensors we have. We detect when there's an anamolous reading and if we determine
> it's not something openACE can handle automatically we gather all available data and report it. The
> user can diagnose from there.

Applies to **every** reading openACE consumes:
- the head inlet sensor;
- ACE slot presence and identification state;
- the ACE encoder and motor counters (`GET_FEED_INFO`), and the sampler;
- ACE status words, errors, dryer/temperature and buffer-related fields;
- the printer's runout/hub sensors and heater readiness;
- target action reports.

Rules:
1. **Trust readable values** in normal flow. An unreadable/missing value is not a reading and settles
   nothing.
2. **Detect anomalies** where readings disagree with each other or with the commanded motion/expected
   sequence. Examples:
   - motor vs encoder disagreement;
   - travel without arrival;
   - presence edges with no motion;
   - wrong-sign or implausible telemetry;
   - a status that contradicts an acknowledged command;
   - a slot that reads empty while the strand is gripped.
3. If openACE cannot resolve the anomaly automatically within its rules, it **stops/pauses per the
   tracks** and **reports everything it has**, in the message, the status and the log:
   - the raw values and the times they were read;
   - the commanded action and measured travel;
   - every related sensor reading;
   - the possible causes, naming each sensor that could be at fault.
4. openACE **does not diagnose**. There is no sensor-health state, suspect flag or guided self-test.
   The operator diagnoses from the report.
