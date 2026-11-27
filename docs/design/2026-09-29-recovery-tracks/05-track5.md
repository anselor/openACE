# Track 5 — qualified target recovery contracts

**Status: draft (Claude), for Codex cross-review.** Vocabulary: [00-evidence.md](00-evidence.md).

## Goal

Printer-specific phases (tip shaping, capture, purge) report enough structured evidence for
openACE to decide recovery without guessing. Physical treatments become automatic one at a time,
only after they are qualified on hardware. Until then, the outcome of each phase failure is a safe
refusal with an actionable manual instruction. Core openACE stays target-neutral: the target owns
the physics and core owns the decision procedure.

## Catalogue rows

U1, U3, U4 (the tip-stuck branch), F1, F3, F4, F5, M1, M2, M3, M6, M7, M9. L2's variations (slower
approach, wiggle, the alternate feed mode).

## Phase report contract (per target action)

Every target action that can move filament or the extruder returns a structured report, not only
ok/failed:

```text
PhaseReport {
  operation_id, action_id, generation, target_session,  # exact invocation correlation
  action, phase_reached,            # e.g. tip: ram / retract / cool / wipe / done
  before_motion: bool,              # refused before any queued E or motion
  completed_e_mm?,                  # known completed commanded displacement; None when unknown
  barrier_ok: bool,
  mount, park, temperature_at_end,
  inlet_transitions_expected: [...] # declared sensor transitions during this action (track 1 I6)
  gripped: yes | no | unknown       # the target's claim, with its basis
}
```

`completed_e_mm` is commanded stepper displacement (00 §2), not filament position. The ZR target
already publishes `openace_extruded_mm` for the purge. Tip shaping and capture need the equivalent.
(amended: Codex review) The report above is reset/correlated for each invocation before submission;
missing fields are unknown, not zero or previous-action values. A failed barrier must preserve known
completed prefixes separately from queued/possibly-executed motion. Grip and expected sensor
transitions require declared phase-specific evidence, not a boolean inferred from final net E.

## Per-phase decision (until qualified)

| Phase failure | With the report | Without the report (today) |
|---|---|---|
| **Tip shaping, `before_motion`** | Revalidate the refusal cause; one bounded retry only if all failure classes permit it. Heating only under the existing target temperature contract | Same only with typed before-motion evidence; no blind retry. (amended: Codex review) |
| **Tip shaping, mid-macro** | Pause `STOPPED_POSITION_UNCONFIRMED` with the phase and `completed_e_mm` in the message. No forward re-extrusion guess (the PLA sequence reaches +40 mm before −57 mm). | Pause, extruder held, "inspect the tip" |
| **Reverse makes no measured progress, inlet present** | Stop; report "tip stuck suspected" with evidence. T-TIP is a qualification experiment, not an automatic branch | Same; no location diagnosis. (amended: Codex review) |
| **Capture shortfall** | Confirm stops; establish phase, source and grip evidence. A paired disengagement/re-feed is admissible only under a qualified target recovery contract and track-3 bounds. Until then pause with the phase/evidence | Confirm stops and pause; absence of a report cannot authorise reversal. (amended: Codex review) |
| **Heater not ready** | No filament motion; a bounded retry only for typed recoverable readiness failure within the total thermal/time envelope. Heater safety errors propagate | Same; no automatic deadline expansion. (amended: Codex review) |
| **Assist start not acked** | Confirmed stop, retry start once, then pause. No finite-feed fallback on buffer-assist units. | Same |
| **Purge fails, `before_motion`** | Revalidate the cause; retry once only if every failure class permits it | Pause unless before-motion evidence is independently established. (amended: Codex review) |
| **Purge fails mid-way** | Preserve phase and known completed commanded E; confirm stops/barrier and pause. Re-purge/replay requires a qualified target restart contract and restored evidence; the report alone grants neither | Confirm stops and pause, retaining uncertainty. (amended: Codex review) |
| **Inlet absent before unload on a recorded load (U1)** | Slot empty: runout, `possible_detached_filament`, pause "reload slot N". Otherwise `continuity_unestablished`, pause. | Same |

## Candidate treatments (each needs qualification before it becomes automatic)

Each candidate has:
- a precondition set (all 00 §5 gates, plus its own);
- a force, travel and thermal envelope;
- a hardware qualification protocol with the operator present;
- a success/failure evidence definition;
- a kill criterion.

(amended: Codex review) Candidates are supervised experiments with operator approval, not a new
`experimental_treatments` configuration attestation. Automatic availability comes from an implemented,
qualified target contract with its model/firmware/geometry scope and runtime admission checks.
Qualification and promotion require independent review and operator approval; a token cannot stand
in for either. Missing or out-of-scope contracts refuse the treatment.

| ID | Treatment | For | Why it is not automatic yet |
|---|---|---|---|
| T-TIP | Investigate target-bounded thermal/tip recovery; do not equate net completed E to a compensating forward distance | Suspected tip difficulty (U4) | Needs phase, grip and displacement evidence plus qualification; a report alone is insufficient. (amended: Codex review) |
| T-STUB | Purge a suspected stub through the nozzle, bounded by the head's own length | U1, M9 | Continuity is unestablished; the stub may not reach the gears |
| T-WIGGLE | Short retreat and re-push, slower final approach | L2 after the extension cap | Might grind a snag; not qualified |
| T-ALTMODE | One attempt in the other feed mode | L2 | Behaviour differs by firmware |
| T-UNWEDGE | 5 × 10 mm back-offs of the incoming only | M2 | Force envelope unknown |
| T-CLOG | +15 °C, a 10 mm re-purge | M6 | Clog detection is only suspected |

## Suspicion reporting (no motion)

M1 (fragment), M3 (tangle), M4 (grinding) and M6 (clog) raise *suspected* notices with evidence
(00 §7). None authorises motion. M5 remains a suspicion; track 3 bounds cumulative forward exposure without diagnosing a popped tube. (amended: Codex review) M7's
sensor contradiction is handled by track 1 I7.

## Tests

- For each phase: a failure injected at every `phase_reached` value produces the table's outcome,
  with no motion beyond it.
- An unqualified/missing target recovery contract never runs automatically. A qualified one runs
  only when every precondition holds and within shared attempt/physical budgets. A configuration
  value cannot bypass this. (amended: Codex review)
- Stale generation, missing phase fields, exception before report reset, and barrier failure never
  reuse the preceding action's progress/grip report. (amended: Codex review)
- Capture shortfall and partial purge, with and without a report: no compensating reverse/re-purge
  absent a qualified contract. Stop failure, disconnect, lost presence and abort during any admitted
  recovery preserve the corresponding holds. (amended: Codex review)
- An operator abort during a candidate stops it immediately.

## Does not do

It does not guess positions. It does not make any candidate the default. It adds nothing core-side
that is printer-specific.
