# Recovery tracks — index and consensus

**Status (2026-09-29): Claude/Codex consensus reached on all technical points. The operator
decisions below are pending.** This set supersedes
[`2026-09-29-load-retry-stage5.md`](../2026-09-29-load-retry-stage5.md).

Inputs:
- the failure catalogue, [`openace-recovery-catalogue.html`](../../diagrams/openace-recovery-catalogue.html),
  revision 3;
- the independent code review,
  [`2026-09-29-recovery-catalogue-codex-review.md`](../../analysis/2026-09-29-recovery-catalogue-codex-review.md);
- the flow maps of the deployed code, `docs/diagrams/openace-recovery-*.html`.

| File | Track | Drafted by | Cross-reviewed by |
|---|---|---|---|
| [00-evidence.md](00-evidence.md) | Evidence vocabulary, states, failure classes, reverse-motion rule | Claude | Codex (amended) |
| [01-track1.md](01-track1.md) | Close unsafe continuation | Claude | Codex (amended) |
| [02-track2.md](02-track2.md) | Pause and RESUME as one transaction | Claude | Codex (amended) |
| [03-track3.md](03-track3.md) | Position uncertainty and bounded cleanup | Codex | Claude |
| [04-track4.md](04-track4.md) | Attribution, retained identity, standalone continuation | Codex | Claude |
| [05-track5.md](05-track5.md) | Qualified target recovery contracts | Claude | Codex (amended) |
| [06-track6.md](06-track6.md) | Verification drives retries (last) | Claude | Codex (amended) |
| [07-runout.md](07-runout.md) | Runout, remaining strand, pending replacement | Codex | Claude |
| [08-midprint-change.md](08-midprint-change.md) | Operator filament change during a print | Claude | Codex (amended, with HEAD audit) |

Passages marked "(amended: Codex review)" were changed by Codex on Claude's drafts, with Claude's
agreement.

## Consensus points reached in review (beyond the track files)

1. **A programmed recovery is an evidence procedure, not a promise of motion.** It may conclude that
   no automatic move is justified; it then pauses with a precise instruction.
2. **A pause reports a truthful position state** (`PARKED` or `STOPPED_POSITION_UNCONFIRMED`) plus
   composable blocking flags (`STOP_UNCONFIRMED`, `INTERNAL_ERROR_HOLD`). No park position is
   invented.
3. **The reverse-motion rule has two cases.**
   - *Disengagement:* bounded by the target recipe while the inlet confirms attributed filament.
   - *Withdrawal:* needs established freedom from extruder grip.
4. **Unknown internal errors during a swap** are contained and pause the print. RESUME re-attempts
   once, only if integrity is established. Klipper safety errors still propagate.
5. **A failed final save after a good load** keeps printing with a warning and one retry of the
   current document. The next physical transition requires a successful write.
6. **No-arrival exposure** is cumulative per source per selection: default 2 × the frozen
   single-approach arrival envelope. It persists across RESUME, and backoff never refunds it.
   Exhaustion pauses, with "tube disconnected?" as a suspicion.
7. **If native suspension of a print cannot be established after one retry, openACE invokes a
   Klipper shutdown explicitly.** This is the "printer cannot be paused" halt. A vendor park failure
   alone is a repair hold, not a shutdown.
8. **The working T0/T1 swap is preserved** under a *relative withdrawal contract*: the same source,
   route, recipe and unit behaviour as a recorded successful sequence, bounded by the previously
   exercised distance from a fresh inlet datum.
   - The 900 mm rollback and the saved clearance are one envelope, not additive allowances.
   - Evidence is per physical source.
   - Acceptance gate: the recorded T0/T1 multi-swap sequence, replayed in the simulator, completes
     with zero additional pauses and equivalent filament command totals.
9. **The feeder-to-inlet length L** can be measured per source by a supervised procedure from a
   bounded feeder-side tip datum (not simply the slot-present edge). With an interval
   L ∈ [L_min, L_max] and margin H, the physical floor is F = H_max − L_min. It is not required
   before existing installations can swap.
10. **Shipping order.** Tracks 1 and 2 ship first, each self-contained and independently reviewed,
    with its own hardware gate. Track 3 ships as one complete deployment covering every motion path,
    with the persistence and continuation parts of track 4 it needs. Tracks 5 and 6 follow.

## Operator decisions (joint recommendations; the operator decides)

- **D1. Fewer automatic physical recoveries at first.** Kept: pull-back and retry after a measured
  contact or no-arrival, within reserved cleanup and fixed park bounds. Deferred until each is
  qualified on hardware:
  - wiggle;
  - heat bump;
  - stub purge;
  - push-through;
  - capture reversal;
  - purge replay;
  - **the extra 100 mm occupant extension**, which successful baseline swaps do not qualify.

  Consequence: more pauses than Bambu-like behaviour, for now.
- **D2. The purge check stays observational.** The requested 5-reload loop on a failed check waits
  for a qualified negative criterion, real false-failure data, and a qualified unload/reload
  treatment. Today's classifier bug (evidence gaps counted as "failed") is fixed regardless.
- **D3. No blind identification after a restart.** With unknown filament in the head, openACE no
  longer pulls candidate sources back to find the one in the head. The operator establishes the
  source and a safe disengagement, or removes the filament by hand.
- **D4. Migration pauses.** Some continuations that retry today (a reverse fault, message-matched
  retries) become pauses once track 1 ships, until tracks 3 and 5 supply the missing evidence.
- **D5. Explicit Klipper shutdown when a print cannot be paused** (consensus point 7).
- **Track 7 (runout).** Its operator decisions are in [07-runout.md §5](07-runout.md):
  - OD-R1: records and manual recovery first, automatic tail consumption later;
  - OD-R2: replacement insertion procedure ("do not insert until the old strand is cleared");
  - OD-R3: automatic disposal qualification;
  - OD-R4: different-material replacement;
  - OD-R5: "until the head runs out" means pause at the head-sensor clear edge.

## Superseded

- [`2026-09-29-load-retry-stage5.md`](../2026-09-29-load-retry-stage5.md).
- Codex's uncommitted stage-1/2 position-ledger work is input to track 3, not a deployable subset.
- **Track 8 (mid-print change): decided 2026-09-30/10-01.** See [08-midprint-change.md](08-midprint-change.md):
  - openACE owns `M600`, with a from/to screen alert, and Orca declares the filaments;
  - substitution only within the same material family;
  - no temperature override;
  - a colour mismatch needs confirmation at RESUME.

  Track 7's OD-R4 (different-material replacement) follows the same family rule.
- **Also decided:** zero-unit operation, commands-only ACE management, and material identity required
  to print ([zero-unit design](../2026-09-30-zero-unit-manual-mode.md)).

## Operator answers, 2026-10-02 (given in Codex's session, relayed verbatim)

> D1 - yes, first pass let's get to the point where all recoverable faults pause rather than fail the print. We can subsequently work through each specific recovery case.
> D2 - ?
> D3 - This probably need discussion for each possible case?
> D4 - ok
> D5 - I guess? What exact cases can this happen?
> R1 - I think this is saying that the user needs to extract or extrude remaining filament if it can't be retracted? If so, yes, reasonable.
> R2 - Not sure what this means?
> R5 - Yes - pause as soon as head sensor trips.

| Item | Status |
|---|---|
| **D1** | **Decided.** The first pass makes every recoverable fault pause rather than fail the print. Specific physical recoveries are worked through afterwards, case by case |
| **D4** | **Decided.** Temporary extra pauses are accepted during the migration |
| **R5** | **Decided.** Pause as soon as the head sensor reports filament absent |
| **R1** | **Manual fallback decided:** the operator extracts or extrudes a tail that cannot be retracted. The delivery order (automatic tail consumption later) is still open |
| **D2** | Open. Clarification sent, awaiting an answer |
| **D3** | Open. To be reviewed case by case: saved source with sensor present; unknown source with sensor present; sensor clear after a load; sensor unreadable or absent |
| **D5** | Tentative ("I guess?"). Clarified: only when native suspension of the print cannot be established after one retry, never for an ACE stop timeout, failed unload or failed park. Awaiting confirmation |
| **R2** | Open. Clarification sent, awaiting an answer |

## Operator answers, 2026-10-02 (second round, relayed verbatim from Codex's session)

> D2 purge check should purge enough to trigger a reload. We've already measured the filament buffer size at some point (I think 30mm?) so we know what the minimum purge is to guarantee a reload.
>
> D3 I don't know how we can get into a present/unknown or clear/loaded+unknown states. But I thought it may be worth noting that, as I recall, the ACE itself can store spool settings (material, brand, maybe more) and may auto clear it when unloaded so you may be able to determine spool identify from the ACE itself.
>
> D5 - So this should be exceedingly rare if we do this right.
>
> R2 - I think the ACE loading happens irrespective of what you want to do right? We don't really control this.

Recorded outcome:

- **D2 decided, as a principle.** The verification purge must exceed the feeder buffer's slack, so that a working feeder has to refill.
  - The operator measured the ACE 2 buffer at about **14 mm** on 2026-09-18 (project memory; 30 mm is the hub-spring retreat allowance, not buffer capacity). It needs a recorded artifact before becoming a qualification bound.
  - The default 100 mm load push already exceeds it. The live stage-4 run (100 mm reported, 118 mm lower bound over 6 reset epochs) shows refill activity.
  - Two qualifications stay separate: the maximum slack, and whether the sampler reliably detects insufficient refill. Positive refill evidence supports a pass; a low sampled bound alone still cannot prove failure (track 6).
- **D3: case-by-case rules, with ACE-stored identity as an input.** The two puzzling states arise from interrupted operations: "unknown" is persisted before a swap moves anything, and runout, manual removal or an interrupted unload can contradict the last load record.
  - ACE-stored spool data (RFID/material, and possibly manually stored names; `SET_MATERIAL_NAME` is flash-wearing and slot-limited, see the [hardware reference](../../reference/ace-hardware.md)) identifies the **spool at the ACE**, not necessarily the strand in the head. An old tail and a replacement can coexist (track 7).
  - Use it as corroborating evidence in the per-case rules (track 4), never as sole proof of what is in the head.
- **D5 decided.** Shutdown is the exceedingly rare fallback, only when suspension of the print cannot be established.
- **R2 decided.** It is a hardware constraint we cannot control: ACE 2 preload starts on insertion when its firmware conditions allow. The design gives a safe replacement sequence, and warns while an old tail occupies the route. It never promises to prevent the feed.
- **Still open:** R1 delivery order (manual removal first, automatic tail consumption later).

## Operator answer, 2026-10-02 (R1, relayed verbatim)

> by manual tail removal - that's the case where filament can no longer be retracted because it's the remainder at the end of the spool. If so, yes, that's fine for now.

- **R1 decided.** Manual removal of a spool-end tail ships in the first release; automatic disposal comes later.
- **D3 decided.** Operator, verbatim: "D3 pause for now. discuss more when we have more working." If the source in the head cannot be established confidently, pause and ask the operator to identify or remove the filament; never retract candidate slots to guess. Automatic recovery per case is deferred.

**All operator decisions are now made (2026-10-02).** Implementation may start with track 1 once the operator says go.
