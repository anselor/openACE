# The filament-unit contract (design, 2026-09-28)

**Status: implemented (steps 1–7, 2026-09-28); revision 3 approved.** Codex reviewed revision 1 (21 findings) and revision 2 (5 contract details), approving with
changes both times. This revision incorporates all of those findings. It implements ranked steps 1+2 of
[the driver boundary audit](../analysis/2026-09-28-driver-boundary-audit.md).

**Operator decisions this follows (2026-09-28):**

- Fix the interface before any more hardware print tests.
- Keep device-specific behaviour out of the core.
- Movement readings must allow a unit that **cannot measure distance** (a future Bambu AMS).
- ACE 1 ships as experimental.

## Why

`FilamentUnit` declares 7 methods, but the core calls 17 and discovers about 20 more attributes through
`getattr`, `try/except TypeError` or direct assignment. Every such reach puts device behaviour in the
core, and each one is a place where the next fix will be bolted on.

These are the reaches the migration must remove (review finding 1):

| Reach | Where |
|---|---|
| `supports_motion_telemetry` | 7 sites in `coordinator/*` |
| `requires_buffer_assist`, `unit.config.assist_mode` | `adaptive.py`, `assist.py`, `select.py` |
| `driver.config.feed_speed` | `measure.py:189,788` |
| `feed(..., speed=)` with a `TypeError` fallback | `edge_feed.py:252-258` |
| `has_stop_obligation`, `stop_obligations` | `measure.py:181`, `adaptive.py:424`, `recovery.py:86` |
| `stop_delivery_diagnostics` | 4 sites in `select.py` and `assist.py` |
| `delayed_stop_guard`, `_guards`, `stop_request_ids`, `service_stops` | shutdown in `openace.py` |
| `cancel_pending` | `adaptive.py:88,524`, `assist.py:180,226` |
| `clear_error` | `recovery.py` |
| `slot_report()` telemetry rows | `measure.py`, `unload.py:194`, `edge_feed.py:297,353`, `adaptive.py` |
| the concrete `identity` structure | `measure.py:408`, `edge_feed.py:121,135`, qualification helpers |
| `driver.activity_callback =` | `openace_runtime.py:94` |
| `motion_diagnostics()`, `slot_report()` | `openace_runtime.py:495-498` (status) |
| `_openace_publication_watch` stored on the driver | `openace.py:3117-3129` |

## Principles

1. **The core sees semantics, never firmware.** No status words, filament enumerations, telemetry field
   names, sign conventions, steps-per-mm, timing quirks or config objects cross the boundary.
2. **The driver owns evidence and integrity verdicts. The core owns workflow, workflow bounds and
   deadlines.** The driver decides whether a reading is trustworthy. The core decides whether a
   trustworthy reading is acceptable for the step it is running (for example `PROBE_LIMIT`).
3. **Every optional behaviour is a declared capability,** read from one typed object. Nothing is
   discovered with `getattr` or by catching `TypeError`.
4. **An unmeasured move is never treated as a measured one.** Without observed travel the core commands
   bounded moves and relies on sensor edges or semantic device states. It never feeds commanded distance
   into anything that expects observed distance, and it never saves commanded distance as a learned
   physical length. A feature that fundamentally needs observed travel refuses, with a precise reason, on
   a unit that cannot provide it.
5. **Plain data out.** Every value a unit returns that can reach printer status is JSON-safe.

## Two protocols, not one (finding 2)

- **`FilamentUnit`**: the contract the coordinator uses for motion and evidence. The coordinator's
  `self.units` holds these.
- **`ManagedUnit`**: the runtime wrapper the binding uses for port discovery, open and reopen,
  replacement acceptance, `describe`, publication and status. `OpenACE.units` holds these, and each one
  owns a `FilamentUnit`.

The activity and publication callbacks become a `ManagedUnit` registration
(`set_listeners(activity, publication)`). The binding stops assigning attributes on the driver.

## `FilamentUnit`

### Capabilities (`UnitCapabilities`)

Existing fields stay: `slots`, `max_feed_mm`, `max_feed_s`, `concurrent_slots`, `rfid`, `dryer`,
`stop_survives_disconnect`. Added or reshaped:

| Field | Meaning |
|---|---|
| `measures_travel` | the unit can report observed travel for its own moves |
| `assist` | `AssistCaps(kind, rollback, bounded, required_while_loading)`. `kind` is `none`, `buffer` or `bounded`. `required_while_loading`: an idle unit blocks the extruder from pulling filament, so a load must keep assist on. |
| `speeds` | `None`, or `SpeedCaps(min_mm_s, max_mm_s, default_mm_s)`, meaning `feed`/`retract` accept `speed_mm_s` (finding 3) |
| `max_feed_chunk_mm` | the largest single move the unit considers safe when feeding toward a sensor. The core uses `min(core_policy_chunk, max_feed_chunk_mm)` (finding 18). |
| `recovers_errors` | the unit can clear its own latched slot errors with `recover_error` |
| `feeds_unflagged` | `feed_regardless` feeds a slot that reads empty, as a tracked, measured move (`OPENACE_UNIT_FEED`; ACE 2 yes, live 2026-11-27) |
| `park` | `None`, or `ParkCaps(native_unload, reports_parked)`: the unit has its own unload-to-park operation, or reports parked as a state (finding 16) |
| `experimental` | the declarations are unverified on hardware. Shown in status, never used for control. |

The following fold into these fields and stop being attributes the core reads:

- `feed_assist` and `assist_device_bounded`;
- `supports_motion_telemetry`;
- `requires_buffer_assist` and `supports_rollback_assist`;
- `delayed_stop_guard`;
- `clear_error = None`;
- the `feed_speed` config.

Concrete declarations (finding 21):

| | ACE 2 (verified) | ACE 1 (experimental, all unverified) | Bambu AMS (future) |
|---|---|---|---|
| `measures_travel` | yes | no | expected no |
| `assist` | buffer; rollback; unbounded; required while loading | buffer; no rollback; unbounded; required while loading (the same firmware family) | tbd |
| `speeds` | 1–100 mm/s (the driver's own validation), default from config | the same as ACE 2 | tbd |
| `max_feed_chunk_mm` | none beyond `max_feed_mm` | none beyond `max_feed_mm` | tbd |
| `recovers_errors` | yes | no | tbd |
| `park` | none | none | expected native unload plus reports parked |
| `concurrent_slots` | 1 | 1 | tbd |

### Snapshot (`SlotSnapshot`)

The snapshot keeps `index`, `present` (True / False / None), `motion` (`idle`, `moving`, `error`,
`unknown`), `has_identity` and a **semantic `identity`**, using the existing neutral `FilamentIdentity`
(`model/loaded.py`). The core never reads the raw RFID structure.

**Device identity** (revision-2 finding 2): `UnitSnapshot` gains `device: DeviceIdentity(key, model,
firmware, serial)`. `key` is the stable correlation key that fingerprints, qualification and reconnect
guards use in place of `unit.identity.uid`. The other fields are for display.

It adds `position` (`unknown`, `parked`, `loaded_to_feeder`, `unloaded`). This is reported only by units
whose `park.reports_parked` is set; all others report `unknown`.

`filament_state` and `filament_word` leave the public snapshot. The driver uses them to derive
`present`, and they stay visible in `diagnostics()`.

### Moves and observations

```text
feed(slot, mm, timeout_s, op_id, speed_mm_s=None)
retract(slot, mm, timeout_s, op_id, speed_mm_s=None)
```

Passing `speed_mm_s` to a unit whose `speeds` is None, or a value outside its range, is refused with
`OpResult` `ERR_UNSUPPORTED` / `ERR_RANGE`. The `TypeError` fallback goes.

The completion event (`MOTION_DONE` / `MOTION_STOPPED`) carries `data["observation"]` (finding 4):

```text
Observation(
    unit, session, slot, op_id,   # the exact operation this describes; never reused by another
    travel_mm: Optional[float],   # signed: + toward the head, - toward the unit; None = not observed
    status: "measured" | "unmeasured" | "rejected",
    reason: str,                  # why unmeasured or rejected; "" when measured
    detail: dict,                 # JSON-safe device evidence (e.g. motor length, steps); diagnostics
                                  # and the supervised worksheet only, never core logic (finding 6)
)
```

- The driver owns generation and before-sample tracking. It already records a fresh telemetry generation
  and the operation, session, identity, request handle, write time, read time and completion at
  submission (`drivers/telemetry.py:27-114`). Because the observation is attached to its own operation's
  completion, the core no longer takes a "before" snapshot.
- A unit with `measures_travel = False` always reports `unmeasured`.
- **`measured` means every integrity check passed** (finding 7). These are:
  - operation, session, identity and generation attribution;
  - write-before-read ordering;
  - the required wire fields;
  - finite values;
  - the torn-read plausibility envelope;
  - the firmware sign convention;
  - the expected move kind and direction.

  Workflow bounds such as `measure.py`'s `PROBE_LIMIT` stay in the core and are reported as the core's
  own rejection, not the driver's.
- **The pinned envelope** (finding 8) is today's effective rule. An observation is accepted only if both
  of today's checks pass, and the driver keeps both:
  - **Finite moves:** `requested + max(4 × quantum, 25 %)`, which is the driver's `valid` flag,
    together with the coordinator's `2 × requested + 50`. The driver check is the binding one; the
    coordinator check can never reject what the driver accepted, so the pair collapses to the driver
    envelope.
  - **Assist sessions:** `elapsed × 100 + 50` mm on the decoder, `× 12.34855 + 6` on steps.

  An equivalence test pins "new verdict == old verdict" for every recorded scenario before either
  coordinator validator is deleted. Any tightening or loosening is a separate, explicit decision.

**The originating operation** (finding 5; revision-2 finding 4): `Observation.op_id` is always the
**motion operation that caused the travel**. When a stop ended that motion, the event carries
`stop_op_id` separately. This covers a stopped feed or retract and an assist turned off; both end with
`MOTION_STOPPED` under the stop's operation ID. An assist observation covers the whole assist session.

### Stops

`stop(slot, op_id) -> OpResult` is unchanged at the call site. The driver keeps its one acknowledgement
policy (`StopGuardMixin._stop_ack_failed`, from `ceffde3`).

`stop_status(slot, op_id) -> StopStatus` replaces `stop_delivery_diagnostics`, `has_stop_obligation`
and the core's string matching (finding 9):

```text
StopStatus(
    unit, session, slot, op_id,
    delivery: "not_admitted" | "queued" | "written" | "timed_out" | "failed" | "unknown",
    confirmation: "confirming" | "confirmed" | "faulted" | "superseded" | "disconnected" | "unknown",
    detail: dict,   # JSON-safe, diagnostics only; the core never interprets it
)
```

- **Retention:** the driver keeps a stop's final status for at least `STOP_STATUS_RETAIN_S` (60 s) after
  it reaches a final state, and until the next session is established; after that, `unknown` is
  returned. `StopStatus.session` is the session the stop **belonged to**, so a disconnect's verdict stays
  readable after the transport has moved on. The caller compares it with the session it issued the stop
  on. Coordinator deadlines are well within this window.
- **`confirming` is authoritative** (finding 10): it means the driver still owns that exact stop and
  will emit a terminal event. `_driver_still_confirming` becomes `status.confirmation == "confirming"`.
- `stop_obligations() -> [slot]` stays, and is declared.

**Emergency stops at shutdown** (finding 11):

- `begin_emergency_stops(slots) -> {slot: op_id}` submits the stops and returns at once, without
  blocking.
- The binding's existing reactor-yielding shutdown loop then polls `stop_status` for each `op_id` until
  its own deadline, and reports the per-slot `op_id` and delivery.
- ACE 2's delayed duplicate stop is part of the driver's strategy, scheduled on the reactor like any other
  follow-up.

### Assist

`assist(slot, on, op_id, direction)` is unchanged. The core reads `capabilities().assist` instead of the
unit's config. `cancel_pending(op_id)` is declared. Head and job ownership, reservations and recovery
obligations stay in the coordinator.

### Errors

`recover_error(slot, op_id) -> OpResult` completes with `MOTION_DONE` (carrying an `Observation`) or
`MOTION_FAULT` under `op_id`. A unit that does not declare `recovers_errors` leaves an error when it is
stopped: the stop is its recovery (Codex review of 37ec831). Every `FilamentUnit` implements every protocol method
(revision-2 finding 3). A unit without the capability returns `ERR_UNSUPPORTED`; the core checks the
capability first and never probes for the method. The same rule applies to `unload_to_park(slot, op_id)`
(the `park.native_unload` operation). The core reports the outcome without naming the mechanism.

### Diagnostics

`diagnostics() -> dict` is JSON-safe and replaces the status reads of `motion_diagnostics()` and
`slot_report()`. The consumers to migrate are `openace_runtime.py:495-498` and the telemetry fields
published in `printer.openace`.

## What each core path does without observed travel (findings 12–17, 19)

| Path | With `measured` | Without observed travel |
|---|---|---|
| `edge_feed` to the inlet | as today | Bounded envelopes; only a **fresh inlet edge** counts as arrival. Using up the envelope means "did not arrive", never "contact". There is no slip detection and no distance catch-up. (This already exists at `edge_feed.py:205-221`; it becomes explicit.) |
| `capture_feed` | as today | One bounded command paired with the printer's movement. Success means the device completed the move and the head sensor agrees. It never claims the commanded millimetres were delivered. A new path is needed: `edge_feed.py:326-358` always uses `MotionProgress` today. |
| `MotionProgress` users (the manual retract at `adaptive.py:351`, adaptive backoff at `adaptive.py:449`, `edge_feed.py:205,328`, adaptive rollback at `unload.py:118`) | as today | `MotionProgress` is **never** given commanded distance. Each caller either takes its bounded or semantic path (below), or refuses. |
| Adaptive hub discovery and clearance learning (`adaptive_flow.py:161-389`, `adaptive.py:262-266`, `unload.py:115-147,536-552`) | as today | **Refused** (finding 15). The unit uses its configured clearance, or a native unload-to-park (`park.native_unload`), or waits for the sensor to show the filament has cleared the head. Contact detection, overfeed accounting and withdrawal attribution all need observed travel. No clearance is learned or saved from sensor edges alone (finding 19). |
| The supervised measurement tool (`measure.py`) | as today | **Refused**, with the reason "needs measured travel". Its withdrawal-credit safety invariant cannot be satisfied (finding 17). |
| Unload | as today | A native unload-to-park when declared; otherwise the configured clearance as bounded retracts, ending only on a declared semantic `position` (`parked`/`unloaded`), native unload completion, or the presence semantics the driver supplies. A device-specific flag is never a universal endpoint: ACE 2 stays `present` when parked (revision-2 finding 6). The retract-bound rule still applies: no full-length retract unless the head sensor confirms filament. |

## Implementation order (each step keeps the full suite green) (finding 20)

1. Add the types and optional protocol members. No caller changes; old attributes stay.
2. The drivers produce `Observation`, `StopStatus`, capabilities and `diagnostics()` alongside the old
   outputs. The simulator implements them, including a `measures_travel = False` mode.
3. Equivalence tests: new verdicts equal old verdicts for every existing telemetry and stop scenario.
4. Migrate one consumer family at a time, in this order:
   1. capabilities (assist, speed, telemetry flags);
   2. presence and identity;
   3. `cancel_pending`;
   4. stop status in `select.py` and `assist.py`;
   5. observations in `measure.py`, then `edge_feed.py`, `adaptive.py`/`adaptive_flow.py` and
      `unload.py` (deleting the two validators last);
   6. `recover_error`;
   7. diagnostics and status;
   8. the `ManagedUnit` listeners.
5. For each function in the table above, add its unmeasured behaviour (or refusal) and its tests before
   switching that function to the new contract.
6. Migrate shutdown to `begin_emergency_stops`, last among the stop consumers, after reactor-yielding
   tests pass.
7. Remove the old attributes. A conformance test fails if the core or binding reads any unit name outside
   the two protocols.
8. Full unmeasured-unit workflow tests in the simulator: load, swap, unload, recovery, and every
   refusal.

ACE 1 by composition (audit step 4) and splitting the stop engine (audit step 3) come after this. They
rely on this contract to be safe.

## Implementation notes (2026-09-28)

What was built, where it differs in detail from the text above, and why:

- **Commits:** d4ac992 (types, simulator), 593d655 and c7b3d2f (drivers), b5c0ea0 (capabilities),
  37ec831 (stops, cancellation, obligations, recovery), ea354d6 and 536bf0f (observations, binding),
  32cc26b (shutdown), then step 7 (old surface removed, guard test).
- **The observation ledger** (`openace/coordinator/observations.py`). The core records every
  `Observation` its units emit, keyed by (unit, session, op_id). It accepts one only from that unit's own
  `MOTION_DONE`/`MOTION_STOPPED`, under the unit's own name and session. The core asks for the
  observation of the move it made; nothing is read from driver telemetry rows.
- **A stop remembers the motion it ended** (`_Move.origin`, inherited by a retry stop). A feed whose late
  ACK drops its superseded record still gets its observation.
- **`StopStatus.session` is the session the stop belonged to.** A disconnect's verdict stays readable
  until the next session is established.
- **Shutdown delivery is one answer per stop**, covering every write the unit's strategy intends. An
  ACE2 stop whose follow-up never went out is `timed out`, not `written`; the log carries the detail.
  The ":followup" keys are gone.
- **`UnitCapabilities` lost `feed_assist`, `assist_device_bounded` and `rollback_assist`.** They live in
  `assist` (`kind`, `bounded`, `rollback`).
- **`stop_delivery_diagnostics` is gone.** Its content is `StopStatus.detail`. `slot_report` and
  `motion_diagnostics` remain as driver internals behind `diagnostics()`.
- **Guard:** `tests/interfaces/test_no_private_reach.py` parses the core and the binding. It fails on any
  attribute or `getattr` taken off a unit or driver that the protocols do not declare.
