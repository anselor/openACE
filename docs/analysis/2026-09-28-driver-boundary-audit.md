# Driver boundary audit (2026-09-28)

**Question (operator):** do all device communications share common behaviour, or are critical driver
behaviours duplicated across the code? Is every hardware-specific behaviour and quirk encapsulated below
the shared openACE core, and are the adapter base classes free of one device's quirks?

**Method.** Two independent audits of the same scope, done without consulting each other, then merged:
one by Claude, one by Codex. Every finding below says who found it; findings from only one audit were
checked against the code before inclusion. Code references are to `main` at `c6428ab` plus the
uncommitted stop-handling consolidation of 2026-09-28.

**Scope.** "Driver logic" means all code that drives hardware-specific behaviour:
`openace/drivers/*`, `openace/transport/*`, `openace/protocol/*`, the printer target layer
(`klipper/extras/openace_printer_*.py`, `openace_adapter_*.py`, `openace/binding/target.py`), the unit and
printer interfaces (`openace/interfaces/*`), and every place the shared core (`openace/coordinator/*`,
`openace/binding/*`, `openace/model/*`, `klipper/extras/openace.py`) reaches into device or printer
specifics.

## Verdict

The transport layer is sound and mostly consolidated, and the shared Klipper printer base carries no
ZR-Ultra names. The problem is the **unit boundary**: `FilamentUnit` is far narrower than what the core
actually needs, so the core reaches past it into concrete driver fields and re-implements device
behaviour itself. That is why stop handling, telemetry interpretation and assist rules exist in several
places, and why the last week's fixes kept landing in different files. The second structural problem is
that **the ACE 1 driver is a subclass of the ACE 2 driver**, so every ACE 2 behaviour is inherited by
ACE 1 until someone remembers to switch it off.

## A. The same critical behaviour, implemented more than once

| # | Behaviour | Copies | Found by |
|---|---|---|---|
| A1 | **Stop submission and confirmation** | Driver lifecycle and acknowledgement policy (`drivers/ace2.py`, `drivers/stop_guard.py`); coordinator confirmation (`coordinator/select.py` `_confirmed_stop`, `_stop_confirmed`); edge-feed's own stop/wait/retry (`coordinator/edge_feed.py:157`); urgent and inlet-edge stops (`coordinator/adaptive.py:78`, `coordinator/unload.py:266`); qualification's direct stops (`coordinator/qualify.py:490`); **shutdown delivery re-implementing the ACE 2 duplicate-stop mechanics** by reaching into `driver._guards`, `driver.stop_request_ids` and `driver.service_stops()` (`klipper/extras/openace.py:360-440`) | both (shutdown path: Claude) |
| A2 | **Move completion** | The driver tracks acknowledgement, status correlation, expiry and completion (`drivers/ace2.py:662-890`); coordinator paths also interpret driver diagnostics and status to decide completion (`select.py:1241`, `edge_feed.py:235`, `adaptive.py:78`). Waiting and deadlines in the coordinator are legitimate orchestration; the defect is the coordinator deciding the *verdict* from driver evidence. | Codex, verified |
| A3 | **Motion-telemetry interpretation** | Two near-identical validators in the core: `coordinator/adaptive.py:98-153` and `coordinator/measure.py:378-445`, both hard-coding the ACE 2 V1.1.31 sign convention (motor fields unsigned, direction only on the decoder) and the `12.34855` steps-per-mm constant. `edge_feed.py:300` and `unload.py:196` consume the `measure.py` copy. | both |
| A4 | **Assist regulation** | The driver knows whether assist is bounded and how the firmware encodes it (`drivers/ace2.py:300-319`); the coordinator separately reads the driver's config and decides firmware-level behaviour (`coordinator/assist.py:31-115`). Ownership by head and job, reservation conflicts and recovery obligations rightly stay in the core; firmware mode, bounds, acknowledgement, stop confirmation and recoverability belong in the driver. | both |
| A5 | **Slot presence** | Normalised once in `drivers/status.py:130-186`, but the raw firmware fields `filament_state`/`filament_word` escape through `SlotSnapshot` (`interfaces/types.py:58-69`) and are re-checked as `filament_state == 0` in `coordinator/unload.py:398` and `unload_only.py:157`. The raw check is redundant (`present` is already derived from it), so removing it preserves behaviour. | Codex, verified |
| A6 | CRC-16/MCRF4XX | Two implementations: `protocol/v1.py:29-39`, `protocol/v2.py:58-66`. Low risk. | Codex |

## B. Hardware specifics above the driver / target boundary

| # | Leak | Where | Found by |
|---|---|---|---|
| B1 | The core reads concrete driver fields outside `FilamentUnit`: `supports_motion_telemetry` (7 places in 6 files), `unit.config.assist_mode`, `requires_buffer_assist`, `delayed_stop_guard`, `stop_delivery_diagnostics`, `cancel_pending`, `clear_error`, `slot_report`, `identity` — about 20 `getattr` reaches in all. `FilamentUnit` declares only 7 methods. | `coordinator/*`, `openace.py` | both |
| B2 | ACE 2 wording and knowledge in core messages and logic: "ACE2 load requires assist_mode: buffer" (`assist.py:46`), the ACE 2's ~1 s assist-error timing (`unload.py:456`), the 1 mm error-clearing retract named in recovery's report (`recovery.py:349-374`). | coordinator | both |
| B3 | ACE 2 firmware telemetry conventions in the core (see A3). | `adaptive.py:147`, `measure.py:439` | both |
| B4 | Physical motion policy as bare constants in the core: 50 mm feed chunks and 5/10 mm progress thresholds (`edge_feed.py:14-67,204-213`), the 100 mm load nudge (`select.py:114`), unload bounds (`unload.py:29-30`). Not necessarily ACE 2 quirks, but device-constrained values should come from unit capabilities and the rest should be named policy with its evidence. | coordinator | Codex |
| B5 | The Klipper binding imports the ACE 2 driver's config type and builds it for both generations. A symptom of C1 rather than separate duplication; it goes away with the inheritance. | `openace.py:37,766` | Codex, verified |
| B6 | The ZR-Ultra's mount-evidence mechanism is first-class generic configuration: `mount_hall`, `mount_hall_band` and per-head `dock_sensor` live in the generic config schema and target resolution. | `binding/config_model.py:75-85,234-275`, `binding/target.py:35-73`, `openace.py:48-56,477-479,777` | Claude |
| B7 | The V1 framing quirk reaches the shared transport: `transport/session.py` imports and catches the ACE 1 `CrcCollision` exception. | `session.py:77,653-687` | Codex, verified |

## C. Base-class contamination

| # | Problem | Found by |
|---|---|---|
| C1 | **`Ace1Driver(Ace2Driver)`** (`drivers/ace1.py:23-41`). ACE 1 inherits the whole ACE 2 implementation and switches behaviour off with class flags (`supports_motion_telemetry`, `requires_buffer_assist`, `delayed_stop_guard`, `supports_rollback_assist`) and `clear_error = None`. ACE 1 differs in framing, status fidelity, telemetry, assist, stop strategy and concurrency. `clear_error = None`, added on 2026-09-26 only because a reviewer noticed the inheritance, is the failure mode in action. | both |
| C2 | **`StopGuardMixin`** mixes the common two-sample quiet confirmation with the ACE 2-only delayed duplicate stop and written-timeout tolerance, switched by `delayed_stop_guard`. | both |
| C3 | **`KlipperPrinterBase`** is a sound Klipper platform layer (reactor, G-code, motion barriers, sensor subscriptions, heaters, status) but also fixes one macro ABI as if universal: `PURGE=<mm3>`, `MM=<mm>`, `load_mm`, `park_x`/`park_y` (`openace_printer_base.py:1-31,904-938`). It carries no ZR-Ultra names; the macro contract is still the ZR-Ultra's. | Codex; Claude confirmed no printer names |
| C4 | **One target, two authorities.** ZR-Ultra facts are split between the adapter (`openace_adapter_zr_ultra.py`: defaults, ownership, heater routing, start boundaries) and the printer target (`openace_printer_zr_ultra.py`: actions, geometry, mount evidence, LEDs), and the macro names are defined in both (`adapter:83-96`, `printer:108-124`). | Codex, verified |

## What is sound

- The transport: sessions, queueing, deadlines, cancellation and delivery tracking are shared by both generations.
- Status normalisation in `drivers/status.py`, including keeping "unknown" distinct from "idle".
- The shared printer base names no printer; ZR-Ultra specifics are in the ZR-Ultra files.
- The ZR-Ultra LED feedback (2026-09-27) sits in the target, where it belongs. It touches Klipper's `LEDHelper` internals, so it should become an optional target capability, not move into the base.

## Recommended structure

**Units:** four explicit layers.

1. **Transport:** bytes, session identity, queueing, deadlines, cancellation. Protocol-neutral, including the "retry with another request id" signal.
2. **Protocol profile** per generation: framing, commands, status and telemetry decoding, firmware quirks.
3. **Filament-unit runtime:** common operation tracking and a semantic API, composed with an ACE 1 or ACE 2 profile, not inherited.
4. **Coordinator:** source/head/tool workflow using only typed capabilities and semantic results.

**Printers:** a Klipper platform runtime composed with one `TargetSpec` per printer. The runtime owns
reactor, G-code, barriers, sensors and heaters. The target owns macro names and their argument contract,
mount evidence, geometry, the unload recipe, heater routing, start boundaries and feedback such as LEDs,
declared once.

**The unit contract the core should be able to rely on** (all of it typed, none of it `getattr`):
capabilities (telemetry, assist kind and bounds, rollback assist, concurrency, device limits such as
chunk sizes); a **stop handle** that reports delivery (not admitted / queued / written) and motion
confirmation (confirmed / still confirming / faulted / disconnected) separately, so shutdown can use it
too without inspecting driver internals; moves that return
their outcome and a semantic observation (`actual_mm`, `direction_valid`, `attributed`); assist on/off
with its own confirmation; `recover_error(slot) → outcome`; and presence as `present`/`parked`, never
raw firmware numbers.

## Ranked refactor plan

Ordered for safety value against risk. Every step is meant to preserve behaviour, and each goes through
the usual loop (plan, Codex review, implement, full suite, Codex review, live check). Do not batch them:
each stop- or driver-structure change should pass focused simulated fault injection and a short
hardware stop/swap run before the next begins.

| Rank | Refactor | Impact | Risk | Closes |
|---|---|---|---|---|
| 1+2 | **Specify the widened unit contract first, then implement it in two commits.** (1) One stop operation owned by the driver: every stop (normal, edge, urgent, qualification, shutdown) goes through one driver state machine returning a stop handle with separate delivery and confirmation outcomes; coordinator deadlines become caller policy only, and shutdown stops touching driver internals. Today's consolidation is the first step. (2) Widen `FilamentUnit` and `UnitCapabilities` and remove every `getattr` reach and `unit.config` read from the core. Designed together so the stop handle is not given an interface that step 2 immediately replaces. | highest (safety) | medium | A1, B1, B2 |
| 3 | **Split the stop engine:** common quiet confirmation plus a pluggable per-generation strategy (ACE 2 adds the setup guard, delayed duplicate and timeout tolerance). Smaller than 4, and lowers its risk. | medium | medium | C2 |
| 4 | **Replace `Ace1Driver(Ace2Driver)` with composition:** a shared runtime plus `Ace1Profile`/`Ace2Profile`. Delete the null overrides. | high | medium | C1 |
| 5 | **Drivers return typed motion observations.** Sign rules, torn-read rejection, counter resets, attribution and plausibility move into the ACE 2 profile; one validator, not two. | high | medium | A2, A3, B3 |
| 6 | **Error recovery as a driver capability:** `recover_error(slot)` replaces `clear_error` discovery; recovery stops knowing about the 1 mm retract. | medium–high | medium | B2 |
| 7 | **Presence as semantic fields only;** raw `filament_state` becomes private. | medium | low | A5 |
| 8 | **One `TargetSpec` per printer,** consumed by both the adapter and the printer actions; mount evidence (hall/dock) moves out of the generic config schema into options the target declares and parses, so operators keep a supported override. | medium | low–medium | B6, C4 |
| 9 | **Split `KlipperPrinterBase`** into the platform runtime and target actions; the macro ABI moves to the target, with a reusable default `MacroTargetActions` that keeps today's ZR-Ultra contract for targets that want it. | medium | medium | C3 |
| 10 | **Physical policy as named values:** device limits from capabilities, the rest as documented policy with evidence (after 2 and 5, so the two are not mixed again). | medium | medium | B4 |
| 11 | Shared CRC; a protocol-neutral retry signal in the transport. | low | low | A6, B7 |

## Decisions for the operator

1. **Order of work.** Recommended: 1+2, then 3, 4, 5, one at a time with a hardware check after each,
   before long unattended prints; the recent print faults all came from A1/A3-shaped code. 6–11 follow.
2. **ACE 1.** No ACE 1 hardware exists, so step 4 can only be verified in simulation. Recommendation
   (both audits): keep it in the release, labelled **experimental**, with no parity claim.
3. **Macro ABI (C3).** Recommendation (Codex; Claude agrees): move it into the target, with a reusable
   default implementation that keeps today's ZR-Ultra contract, so `PURGE=`, `MM=`, `load_mm` and the park
   variables stop being mandatory printer-interface semantics.
