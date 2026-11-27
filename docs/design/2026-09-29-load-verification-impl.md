# Qualified assist observations and verified load retries

**Status: approved with changes (Claude review, 2026-09-29).** This combines step 3 of
[driver-owned burst sampling](2026-09-29-burst-sampling.md) with the load-verification and retry rule
in [feed retry revision 2](2026-09-28-feed-retry.md). The qualifying experiment is commit `3137f68`:
12 of 12 unloaded adaptive probes on ACE 2 firmware V1.1.31 were one continuous burst, with no counter
reset. Regulated assist while the extruder pulls remains multi-burst.

The observation change and all of its consumers ship as one reviewed unit. There must never be an
intermediate deployed build that rejects regulated assist observations while a workflow still expects
them to be measured.

## Decisions

1. An assist submission declares its physical purpose. The driver never infers purpose from an op-id,
   command name, elapsed time, or final counter value.
2. A stop-time counter reading is an exact `OBS_MEASURED` observation only for a qualified **unloaded
   probe**. For ACE 2 that qualification is exact firmware V1.1.31. Every regulated feed/rollback
   assist reading is `OBS_REJECTED`; its final burst is not the whole session.
3. A purge is verified by a `BurstWindowResult`, not by an `Observation`. Its decoder value remains a
   conservative lower bound.
4. Missing samples do not invalidate movement already proved. A usable window passes when its decoder
   lower bound reaches the threshold, even if the sampler labels it `activity` because it contains a
   gap. A gap can only under-count.
5. Only negative evidence from a working verification window triggers a load retry. Missing capability
   or a runtime failure to obtain evidence is reported as unsupported or unverified and never invents a
   feed failure.
6. The head's loaded record is not committed during an attempt. A failed attempt is pulled back first;
   exhaustion pauses with the head unknown. A terminal `passed`, `disabled`, `unsupported`, or
   `unverified` outcome may commit the existing sensor/capture evidence, with the verification verdict
   published separately.

## 1. Assist purpose and the observation boundary

### Explicit purpose

Add a required assist-use value to the unit contract and to the driver's tracked move:

```text
AssistUse.UNLOADED_PROBE    # ACE advances without an extruder pulling
AssistUse.REGULATED_PULL    # capture, purge, print, vendor extrusion or rollback tip shaping
```

`FilamentUnit.assist(..., purpose=...)` requires the keyword when `on=True`. `on=False` remains a stop
request and uses the purpose already stored on the live move. Omitting or supplying an unknown purpose
is refused. An AST contract test checks every production assist-start call. The mappings are:

| Caller | Purpose |
|---|---|
| adaptive arrival probe | `UNLOADED_PROBE` |
| supervised measurement assist probe | `UNLOADED_PROBE` |
| persistent buffer owner used for capture/load/purge/print | `REGULATED_PULL` |
| `run_with_assist` vendor extrusion | `REGULATED_PULL` |
| rollback-assist tip shaping and assisted reverse | `REGULATED_PULL` |

The purpose is stored in `_Move`, copied into the telemetry record at submission, retained through a
stop's `origin`, and checked by `_observation_refusal`. Replacing or superseding a move cannot replace
its purpose.

### Firmware qualification

`AceProfile` gains an explicit unloaded-probe observation policy. ACE2 declares the canonical exact
firmware set `{V1.1.31}`; ACE1 declares none. The runtime compares the identified device firmware, not
configuration or user attestation. The active qualification and reason appear in driver diagnostics.
A different, missing or malformed firmware string fails closed and produces `OBS_REJECTED` with a
clear “unloaded-probe counter qualification is unavailable for firmware …” reason. Qualification of a
new firmware requires the same hardware experiment and a profile change.

For a travel-measuring unit, assist observation rules become:

| Assist purpose | Profile/firmware qualified | Observation |
|---|---:|---|
| unloaded probe | yes | today's integrity checks, then `OBS_MEASURED` |
| unloaded probe | no | `OBS_REJECTED` |
| regulated pull | any | `OBS_REJECTED` (`burst-local final reading`) |
| unknown purpose | any | `OBS_REJECTED` |

Finite feed/retract observations do not change. An unmeasured unit still returns `OBS_UNMEASURED`.
Adaptive arrival/contact/forward accounting and supervised assist credit continue to consume the
qualified unloaded-probe observation exactly as today. The experiment found four mid-probe sampler
timeouts, but the stop-time counter remained monotonic for the whole single burst; those diagnostic
timeouts do not affect the qualified stop-time observation.

The temporary adaptive-probe capture wiring and `burst_capture` option are then removed. The burst
sampler remains part of the unit contract for regulated purge verification.

## 2. Target-reported extrusion

`finish_load` must report how many filament millimetres the target's extruder actually completed,
including a partial action. The coordinator never derives this from `purge_mm3`, filament diameter,
macro variables or requested motion.

The printer target emits plain action-event data equivalent to:

```text
FinishLoadReport(
    extruded_mm: Optional[float],  # completed positive extruder motion in this action
    complete: bool,
    source: str,                   # target-specific evidence source
)
```

`MotionExecutor.action()` keeps the event data, and a small typed adapter validates the report:
finite, non-negative, from the same printer session/submission, and present on both success and partial
failure when the target can measure it. `extruded_mm` is commanded-and-completed extruder motion; the
ACE evidence answers the separate question of whether filament followed that motion.

For the ZR-Ultra, the report covers `_OPENACE_ZRU_PURGE`'s `load_mm` push plus its purge extrusion, not
the wipe. The target layer owns the conversion and evidence. Its implementation must observe completed
extruder movement across the bracket/barrier so a raised macro can report a partial value rather than
blindly echoing the request. The macro's `2.405` conversion remains target-owned. A custom purge macro
that cannot provide this evidence is supported for loading but reports verification `unsupported`.

Zero completed extrusion proves nothing. It never passes verification. A future target may expose a
dedicated nonzero verification extrusion; otherwise zero is `unsupported` (or `disabled` when the
operator set the fraction to zero).

## 3. Purge verification window

Verification applies only when loading an ACE source. Direct/manual tools retain their current path.
The exact order for one load attempt is:

1. Reach the inlet and capture the filament. The head remains persisted unknown.
2. Start or borrow the persistent feed-assist owner for this destination with purpose
   `REGULATED_PULL`; require the same connected session, slot, direction, owner id and lease.
3. Begin the sampler window and wait for its accepted baseline **before** starting `finish_load`.
4. Run the target's finish-load action. Its macro completion, motion barrier, mount verification and
   target event remain mandatory.
5. After the action/barrier, finish the window with a settle no longer than the declared sampler cap
   (initially 0.5 s and below the ACE idle-assist error interval). The persistent assist is not stopped.
6. Validate correlation again and classify the target report plus immutable sampler result.
7. Only after the attempt's terminal classification may the loaded registry be committed or cleanup
   begin.

The window uses a threshold of:

```text
required_mm = load_verify_fraction * finish_load.extruded_mm
```

The window is usable when its baseline was accepted, it closed normally, unit/device/session/slot/
owner/direction still match, and it has no fatal cancellation, reconnect, identity change or maximum-
window failure. Individual timed-out or invalid reads are nonfatal gaps: they contribute zero and
cannot inflate the lower bound.

### Verification verdict

The public status supports five values. The first four are the configuration/capability outcomes from
revision 2; `unverified` distinguishes a supported facility that failed at runtime from unsupported
hardware.

| Verdict | Condition | Retry? | Commit load? |
|---|---|---:|---:|
| `passed` | usable window and `decoder_lower_bound_mm >= required_mm`, even with gaps / sampler `activity` | no | yes |
| `failed` | usable window, positive target extrusion, and lower bound below threshold, including working-window `no_observation` | yes | no |
| `disabled` | `load_verify_fraction == 0` | no | yes |
| `unsupported` | unit lacks burst sampling or target cannot report a positive extrusion length | no | yes, marked unverified |
| `unverified` | capable setup, but baseline/window/correlation/transport failed at runtime | no | yes, marked unverified |

Thus an `activity` sampler verdict passes when its conservative lower bound reaches the threshold and
fails when it does not. A working `no_observation` window plus confirmed positive extruder motion is
negative evidence and fails. A sampler failure is absence of evidence, not evidence of a feed failure;
it is logged and published but never starts the retry loop.

An action failure is classified before verification. Its partial report and window are retained for
diagnosis, but neither can turn the action into success.

Status publishes a compact record:

```text
load_verify: {
  attempt, of, verdict, extruded_mm, required_mm,
  ace_lower_bound_mm, sampler_verdict, gaps, reset_epochs, reason
}
```

The operation keeps an attempt table for the final message. Full raw samples go to the log, never the
frequently polled status DTO.

## 4. Bounded retry loop

Configuration becomes:

| `[openace]` option | Default | Range | Meaning |
|---|---:|---:|---|
| `load_attempts` | 5 | 1..20 | complete load attempts, including the first |
| `load_verify_fraction` | 0.3 | 0..1 finite | required share; zero disables verification |
| `unload_attempts` | 5 | 1..20 | attempts for the original departing filament only |

`load_attempts` replaces `load_retries`; `unload_attempts` replaces `unload_retries`. Compatibility is
an explicit config migration error or documented one-release alias, not two active limits.

One outer attempt contains arrival, capture, regulated assist, finish-load and verification. Existing
adaptive probes/corrections and finite-motion catch-up are progress inside that attempt, not another
load attempt. The old `_assist_load` contact retry is removed or called with zero retries. The original
filament's unload loop runs once before this outer load loop and is not repeated.

On a retryable load-leg or verification failure:

1. Stop the feed-assist owner through the executor and require a confirmed stop.
2. Pull the attempted filament out with the target's material-aware unload/tip-shaping recipe whenever
   capture or extrusion may have gripped/heated it. Before capture, use the existing bounded route
   backoff. Hub ordering remains incoming-filament-back-first.
3. Require a clear inlet, complete withdrawal, connected unchanged unit/session/identity, a positively
   present source slot, no stop obligation, no held motion and no device error.
4. Keep the head persisted unknown, reset attempt-local arrival/capture/status, and begin the next
   attempt. Do not save learned clearance from a failed attempt.

The cleanup pull-back is attempted once. It does not invoke `unload_attempts`; failure is a safety
stop. Per-attempt motion envelopes reset, but the parent operation owns one explicit cumulative time,
forward-travel, reverse-travel and command budget sized for at most `load_attempts` complete attempts.
Inner corrections consume that shared budget, so the configuration cannot multiply five outer loads
by four hidden load retries or by fresh unbounded deadlines.

### Typed classifier

The retry classifier consumes typed `MotionResult`, `ActionResult`, `StopResult`, sampler result and
operation obligations. `FeedAttempt`/`EdgeFeedResult` carry their terminal motion and stop evidence.
No branch searches message text.

Retryable feed outcomes include no inlet arrival within a valid envelope, no progress/contact,
confirmed finite feed/capture shortfall, and verification `failed`. The following pause immediately
and never consume another attempt:

- unconfirmed stop or any stop/recovery obligation;
- disconnect, session/device/identity change;
- empty or unknown source presence;
- device fault requiring recovery;
- printer mount/heater/safety failure or an arbitrary target exception;
- failed or incomplete cleanup pull-back;
- reservation, lease or operation-lifecycle failure.

After `load_attempts` retryable failures, openACE pauses, never cancels or raises through the SD
reader. The message names source/head, lists each attempt's stage and compact verification evidence,
and asks the operator to inspect the tip, extruder gears and tube entry. `RESUME` re-runs the frozen
selection with a fresh `load_attempts`; `OPENACE_RECOVER` resolves obligations but does not silently
mark the load successful.

## 5. State and lifecycle invariants

- There is one selection `Operation`; each attempt is a child stage, not an independent operation that
  can leak a lease.
- Every sampler window and assist owner is correlated to the attempt and parent operation. A retry
  stops and releases the old owner before creating the next. Success hands the one live persistent
  owner to print; failure cannot orphan it.
- Printer `begin_operation`/`end_operation` remain exactly once for the selection, including all
  attempts and exception paths.
- The head remains durable unknown from first filament motion until the terminal commit. A failed
  verification never writes a verified destination.
- A failed cleanup or uncertain stop returns `HoldForOperator` with the real obligations and leases.
  A clean exhausted retry returns `Abort`/pause with no hidden motion.
- Existing unload clearance, hub-jam ordering, stop confirmation and fault-pause rules remain intact.

## 6. Implementation stages

Each stage gets focused tests and the whole upstream-emulator suite. Stages 2 and 3 below are one
review/deployment unit; no intermediate build is deployed.

1. **Characterisation and contracts (no behavior change).** Pin today's adaptive/measurement probe
   observations, finish-load event/status bytes, assist-owner handoff, failed-load cleanup and RESUME.
   Add `AssistUse`, target extrusion DTO, verification DTO/config parsing and typed failure classes
   behind unused adapters.
2. **Target evidence.** Make printer targets report completed extrusion, including partial failure.
   ZR macro harness tests cover load push + purge, zero purge, wipe exclusion, barrier ordering and a
   failure after partial extrusion. A target without evidence declares it unsupported.
3. **Atomic observation migration.** Thread required assist purpose through every driver, simulator and
   caller; add the exact V1.1.31 profile policy; reject regulated stop-time observations; keep qualified
   adaptive and measurement behavior byte-identical; remove adaptive diagnostic capture. Driver and
   wire tests prove purpose survives stop attribution and mismatched firmware fails closed.
4. **Single-attempt verification.** Put the sampler around finish-load, classify all five verdicts,
   publish compact status, preserve the assist owner, and keep the loaded registry unknown until the
   terminal classification. Raw sample logs are bounded.
5. **Outer retries.** Replace legacy load/unload retry counts, introduce the shared attempt budget,
   implement typed classification and cleanup, aggregate attempt evidence, and wire pause/RESUME.
6. **Cleanup and guards.** Remove old reason-text load classification and retired config fields. Add an
   AST/contract guard requiring assist purpose and forbidding regulated workflows from reading raw
   stop-time assist travel.

## 7. Tests and hardware gates

### Automated

- Driver matrix: qualified/unqualified firmware; unloaded/regulated/rollback purposes; late stop;
  superseded origin; reconnect; malformed firmware; ACE1 unmeasured.
- Sampler matrix: single/multiple bursts, mid-window timeout, invalid sample, reset, gap with lower
  bound above/below threshold, no observation, baseline/final failure, owner/session change and settle.
- Target matrix: exact and partial extrusion reports, zero, unsupported target, macro raise, barrier and
  mount failure.
- Verification matrix: all five public verdicts; gaps above threshold pass; activity below fails;
  working no-observation fails; sampler failure is unverified and never retries; fraction zero disables.
- Retry matrix: attempts 1 and 5; n−1 failures then success; n failures pause; every retryable load
  stage; every safety condition; cleanup failure; hub route; direct head excluded; no nested retry
  multiplication; registry unknown until commit; one assist owner and balanced printer lifecycle.
- RESUME starts a fresh attempt budget while preserving frozen routing/provenance. Status snapshots and
  operator messages are pinned.
- Architecture guards cover typed result classification, explicit assist purpose and no raw regulated
  observation consumer.

### Delivery gates

1. Independent review of the profile/purpose and target-extrusion changes before printer deployment.
2. Print-state-guarded deployment. Confirm the live unit identifies exactly as ACE 2 V1.1.31 and status
   reports unloaded-probe qualification active.
3. Standalone T0/T1 swap check: probe/contact behavior unchanged; finish-load window shows positive
   target extrusion and a correlated lower bound. Repeat with an injected sampler read timeout; a gap
   still passes when the lower bound reaches the threshold.
4. Operator-supervised retry check using a reversible missed-grip setup. Prove failed verification,
   confirmed pull-back, one fresh reload and success; then prove a forced safety fault pauses without a
   retry. No raw motion command bypasses the workflow.
5. Pause/RESUME check: exhaust a reduced test attempt count, fix the path, RESUME, and verify a fresh
   count succeeds without stale owners, leases or obligations.
6. Monitored Cube_PLA gate with the normal configuration and repeated swaps. Require no halt/cancel,
   bounded status size, balanced operation lifecycle, no unresolved stops, and successful absorption of
   any natural stop-ack timeout. If no timeout occurs, the existing emulator/PTY stop evidence remains
   the gate; one is not forced on hardware.

Only after these gates does `load_verify_fraction` default to 0.3 in shipped configuration. Rollback is
the previous deployed build plus configuration; no persisted loaded record or learned clearance schema
change is required.

## Review-point coverage

The ten earlier review points map directly to this design: typed terminal evidence (§4), target-reported
actual extrusion (§2), zero proves nothing (§2–3), full owner/session correlation (§1, §3), persistent
owner lifecycle (§3, §5), narrow barrier-bounded window (§3), material-aware unload cleanup (§4), one
outer attempt counter and shared budgets (§4), registry honesty (§5), and distinct published verdicts
(§3).

## Review changes (Claude)

1. **An unqualified firmware degrades; it does not halt.** Exact-V1.1.31 qualification that fails
   closed would make every adaptive load pause ("load probe has no reliable measured forward travel")
   after a vendor firmware update, which the operator does from time to time. That is a halting
   failure for a qualification reason, against the no-halting-errors rule. Instead:
   - A unit whose firmware is unqualified for unloaded-probe counters reports `measures_travel` for
     probes as false.
   - The load and adaptive paths then take the **unmeasured** path already specified in the unit
     contract: bounded envelopes, arrival only on a fresh inlet edge, no contact inference, no learned
     clearance.
   - Status and the log warn: "ACE firmware <x> is not qualified for probe counters; run the burst
     experiment to requalify".
   - Measurement refuses, as for any unmeasured unit.
   - A test covers a V1.1.32-style string taking the unmeasured path and printing.
2. **The ZR-Ultra target change touches printer config.** `_OPENACE_ZRU_PURGE`'s extrusion report
   lives in openACE's shipped `config/openace-zr_ultra.cfg`, but the printer's installed copy is edited
   only with the operator's approval, with a backup, as always. The target must fall back to
   `unsupported` when an older macro is installed, never error.
