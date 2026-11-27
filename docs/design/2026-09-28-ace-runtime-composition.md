# ACE runtime by composition, and a split stop engine (design, 2026-09-28)

**Status: approved with changes (Codex, 2026-09-28); revision 2.** This covers ranked steps 3 and 4 of
[the driver boundary audit](../analysis/2026-09-28-driver-boundary-audit.md), after the
[unit contract](2026-09-28-unit-contract.md). Both steps preserve behaviour. ACE 1 remains experimental
and is verified in simulation only.

## Problem

- **C1.** `Ace1Driver(Ace2Driver)` inherits the whole ACE 2 driver and switches parts of it off with
  class flags: `supports_motion_telemetry`, `requires_buffer_assist`, `delayed_stop_guard`,
  `supports_rollback_assist`, `clear_error = None` and `recovers_errors`. It also overrides `_identify`
  and `_normalize`. Every new ACE 2 behaviour is ACE 1 behaviour too, unless someone remembers to add a
  flag.
- **C2.** `StopGuardMixin` mixes the confirmation both generations share (two post-barrier idle samples
  a quiet interval apart) with the ACE 2-only strategy (setup guard, delayed duplicate stop, tolerance
  of a written stop whose acknowledgement timed out). The strategy is switched by `delayed_stop_guard` in
  eight places.

## Design

### The stop engine (step 3): `openace/drivers/stop_engine.py`

`StopEngine`, a mixin on the runtime, owns **every stop transition**: creation, replacement and
submission (`stop`), refusal, the immediate and follow-up acknowledgements, confirmation cleanup,
disconnect verdicts, deadline expiry, and the per-session reset. It calls back into the runtime only to
complete motion (`_complete_motion`, which attaches the observation) and to emit events (Codex review:
leaving these in the runtime would keep the audit problem under a new file layout). It also owns:

- stop records;
- verdicts and `stop_status`;
- delivery aggregation;
- the common quiet confirmation (`_stop_sample`, `_watch_stopped`);
- `begin_emergency_stops`;
- the acknowledgement-failure log.

It delegates every strategy decision to `self._stop_strategy`, an object with this interface:

| Method | QuietStops (ACE 1) | DelayedDuplicateStops (ACE 2) |
|---|---|---|
| `prepare(engine, slot, stop) -> StopGuard` | `required_stops_issued=True` (no duplicate to send) | `required_stops_issued=False`, records the setup guard |
| `submitted(engine, slot, stop, handle)` | nothing | records `immediate_handle` for diagnostics |
| `service(engine)` | nothing | sends the due duplicate stop (today's `service_stops`) |
| `ack_failed(engine, slot, stop, result) -> bool` | False (the stop faults) | today's written-timeout tolerance; True when handled |
| `pending_writes(engine, slot, op_id) -> bool` | False | the follow-up is still due |
| `detail(engine, slot, op_id, detail)` | nothing | `waiting_for`, `followup_due_at`, `immediate_acknowledged` |

The shared confirmation needs two facts, and asks neither by generation:

- `guard.required_stops_issued` (was `followup`): every stop write the strategy requires has been
  submitted.
- `stop.stop_barrier >= 0`: the latest of them was acknowledged, so samples requested after it may
  confirm.

These are different facts. ACE 1 has issued everything at once but still waits for its acknowledgement.
ACE 2's duplicate may be issued with its acknowledgement still pending (Codex review).

### The runtime and profiles (step 4)

- `openace/drivers/runtime.py`: `AceRuntime(TelemetryMixin, StopEngine)` is today's `Ace2Driver` body.
  It reads every per-generation fact from `self.profile`.
- `openace/drivers/profiles.py`: a frozen `AceProfile` per generation, holding plain facts and
  per-generation functions:
  - `model_name`, `generation`, `experimental`;
  - `normalize` (`normalize_v2` / `normalize_v1`);
  - `measures_travel`, `assist_rollback`, `assist_required_while_loading`, `recovers_errors`;
  - `stop_strategy` (a factory);
  - `rfid`, `dryer`: declared per profile. Both stay True for ACE 1, unverified.
  - `identity`: a stateless strategy object (`Ace2Identity`, `Ace1Identity`) with
    `identify(runtime, on_done)`. ACE 2 identifies by `discover_device` UID; ACE 1 by USB serial or
    location binding plus `get_info`. `_request`, `_mapping`, `_accept_identity` and `_finish_open` stay
    common in the runtime.
- `Ace2Driver` and `Ace1Driver` become `class Ace2Driver(AceRuntime): profile = ACE2` and
  `class Ace1Driver(AceRuntime): profile = ACE1`. They choose a profile and override nothing, so ACE 1 no
  longer inherits from ACE 2. The names stay because the binding's `DRIVERS` table and the tests use
  them.
- `Ace2Config` / `Ace1Config` become one `AceConfig`, keeping the old names as aliases. This closes B5.
- `recover_error` returns `UNSUPPORTED` unless `profile.recovers_errors`; the old `clear_error = None`
  goes away. `clear_error` becomes `_clear_error`, reached through `recover_error`.
- Rollback assist is refused unless `profile.assist_rollback`.

## Order (each step green on the full suite; Codex's gates)

1. Step 3: extract the stop engine, with every stop lifecycle transition, and the two strategies. No
   behaviour change. The full suite, plus strategy-table tests for both generations: send refusal, ACK
   success and failure, timeout tolerance, duplicate delivery, confirmation, supersede, disconnect,
   expiry, emergency shutdown and retained status.
2. Step 4: the profiles and the runtime. `ace1.py` and `ace2.py` shrink to their profile, their identify
   function and the class binding. A test asserts that `Ace1Driver` is not a subclass of `Ace2Driver`,
   and that neither class overrides any runtime method. The full suite and the upstream V1 emulator
   gate pass. No generation flag remains in the runtime, telemetry or stop-engine code.
3. Docs: the audit's C1/C2 marked closed, and ACE 1 labelled experimental in the README and the
   acceptance matrix.

## Risks

- ACE 1 cannot be checked on hardware. The simulated device and the upstream V1 emulator tests are the
  only evidence, as before.
- Stop behaviour is the safety core. Step 3 is a pure move, gated by the existing stop-race suite, and
  goes to Codex for review before step 4 starts.
