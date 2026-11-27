# openACE target architecture and migration plan (2026-09-28)

**Status: proposed.** This plan reconciles two independent reviews:

- [Codex](../analysis/2026-09-28-architecture-review-codex.md)
- [Claude](../analysis/2026-09-28-architecture-review-claude.md)

It follows the unit-contract and driver-composition work. The diagram is
[openace-target-architecture](../diagrams/openace-target-architecture.html) (proposed).

## Where the two reviews agree

Both found the same central problem independently. Above the now well-layered unit stack, openACE has
**two god objects that act as shared mutable state buses**:

- **`Coordinator`**: 9 mixins, 286 methods, 84 state attributes. Every mixin reads the others'
  privates, 13 attributes are written by more than one mixin, results come back through side channels
  (`last_motion_reason`, `last_action_reason`, `last_note`), and safety behaviour depends on the MRO
  (`MeasureMixin._settle`, `_halt`, `revalidate`; `QualifyMixin.recover`).
- **`OpenACE`** (`klipper/extras/openace.py`): 3,128 lines. Its "extracted" collaborators take the host
  and mutate its private job state; lifecycle alone uses 22 host privates. The binding also writes the
  coordinator's dictionaries directly.

**The operation is not modelled.** One operation is spread across reservations, `_head_for_op`,
`_op_slots`, `_unresolved`, `_motion_uncertain`, `_held_after_abort`, `_printer_subs`,
`_assist_tokens`, `_quieted` and buffer-owner dictionaries. `_end_op` clears them by hand. No object
holds the invariant "this operation is complete". **This is the largest correctness risk.**

Shared principle: **establish state ownership and contracts first; file splits follow.** Splitting files
first reproduces the current problem, as the lifecycle, heater and publication split did.

## Additional findings (one reviewer, the other agrees)

| # | Finding | From |
|---|---|---|
| 1 | `interfaces/types.py` imports `FilamentIdentity` from `model.loaded`; the driver constructs it too. Identity should be a domain value below `interfaces`, with the driver reporting a device-owned tag view. | Codex |
| 2 | `openace_printer_base.py` imports a default from `binding.config_model`, and reads topology through `host.store`. | Codex |
| 3 | Assist owners are untyped dictionaries shared by 6 modules; the Waiter that reached published status and shut Klipper down came from exactly this. | Codex |
| 4 | Routing and job provenance have two authorities: `RoutingAdapter.refresh` swaps five coordinator references on every entry. | Codex |
| 5 | `KlipperPrinterBase` mixes gateway, action correlation, macro contract and physical policy. `UnitRuntime` mixes connection, identity binding and supervision. | Codex (Claude had rated the base cleaner; Codex is right) |
| 6 | `Printer` is one broad protocol with `getattr`-optional methods, so capability, method presence and refusal are three sources of truth. Split it into ports. | Codex |
| 7 | Physical policy lives as literals (50 mm chunks, 5/10 mm thresholds, the 100 mm nudge, unload bounds). | Claude (audit B4) |
| 8 | Tests reach private members about 1,100 times (417 in coordinator tests, 482 Klipper, 187 driver): the missing seams, measured. | Codex |

## Target architecture

```
composition root   klipper/extras/openace.py   small: parse config, construct, register
Klipper platform   command controllers, JobSource/lifecycle adapter, status and publication adapters,
                   KlipperGateway, PrinterActionExecutor
printer targets    TargetSpec + physical procedures per printer (ZR-Ultra, U1), composed, not inherited
application        OperationManager, MotionExecutor, AssistService, LoadStateService, JobSession,
                   workflows: Select, Unload, UnloadOnly, AdaptiveSwap, Qualify, Measure, Recovery;
                   a Coordinator facade for the binding
ports (contracts)  FilamentUnit / UnitDriver (done); printer ports: State, Motion, Thermal,
                   FilamentProcedure, RunoutControl; Clock, Persistence, Publication
domain             destinations, topology, tool maps, filament identity, loaded facts, expectations,
                   route fingerprints, named physical policy
device infra       protocol, transport, AceRuntime + profiles + stop engine, discovery,
                   UnitSupervisor (connection, identity binding, polling)
```

The dependency rule: infrastructure and the Klipper platform depend inward. Domain and ports never
depend on the binding, Klipper, transport or drivers.

### State ownership (each state has exactly one writer)

| State | Owner |
|---|---|
| active and held operations, reservations, abort scope, stop and motion obligations, printer submissions | `OperationManager` |
| loaded records, per-head tool provenance | `LoadStateService` |
| assist sessions (typed `AssistOwner`) | `AssistService` |
| job map, expectations, start interruption, pending print fault | `JobSession` |
| transport and driver replacement, identity binding | `UnitSupervisor` |
| unit motion, stops, telemetry | drivers (done) |
| printer submission correlation, motion barriers | `PrinterActionExecutor` |
| trials | the `Qualify` / `Measure` workflows |

No module mutates another owner's state. Cross-owner changes go through methods that return typed
results. Status is a read-only snapshot each owner assembles on demand, never a live internal
dictionary.

### The operation lifecycle

```
CREATED -> RESERVED -> ACTIVE -> SETTLING -> SUCCEEDED
                              \-> ABORTING -> HELD_FOR_RECOVERY -> RESOLVED
                              \-> SUPERVISED_STOPPED -> RESOLVED      (a qualification's deliberate hold)
```

A workflow returns a typed terminal decision: `Commit`, `Abort` or `HoldForOperator`. The operation
carries its own guard (replacing the MRO override of `_settle`). Waits are exempted from the guard by
their declared kind (stop, recovery), not by op-id text. Recovery consumes held operations.

## Migration: behaviour-preserving steps

Each step gets a Codex plan review, the full suite, a Codex code review and a commit, with a hardware
swap check where it touches motion or stops.

| # | Step | Why this order |
|---|---|---|
| 0 | **Characterise.** Architecture tests: the Coordinator MRO, operation-cleanup invariants, production private reaches (a guard over coordinator and host privates, as for units), status DTO snapshots. | Freeze behaviour before moving anything |
| 1 | **Quick dependency fixes.** Identity becomes a domain value below `interfaces` and the driver reports a tag view; the printer base stops importing binding config and reading `host.store`. | Small, low risk, unblocks the layering tests |
| 2 | **Typed state behind adapters.** `AssistOwner` replaces owner dictionaries (status via a DTO); `OperationRecord` replaces the per-op dictionaries, keeping existing method signatures. | The Waiter class of bug; prepares step 3 |
| 3 | **`OperationManager`.** `_begin_op`, `_track_slot`, submissions, holds, reservations, abort scope, obligations and `_end_op` move behind it. The binding uses `active_operations()` and `register_shutdown_obligation()` in place of dictionary writes. | The largest correctness risk |
| 4 | **`MotionExecutor`.** `_motion`, `_action`, printer events, heater waits and confirmed stops return typed results; `last_motion_reason` / `last_action_reason` stop being outputs. `edge_feed` / `capture_feed` take the executor, not the coordinator. | Removes the side channels |
| 5 | **`AssistService`.** It owns assist sessions, and every live-tested stop behaviour is preserved. | |
| 6 | **Workflows out of mixins**, one at a time: Measure/Qualify first (removing the MRO overrides and the `_settle` override via operation guards), then UnloadOnly, Unload, AdaptiveSwap, Select, Recovery. A `Coordinator` facade keeps the binding stable. | Safety behaviour stops depending on the MRO |
| 7 | **`JobSession`.** The lifecycle owns job state; immutable routing snapshots replace `RoutingAdapter.refresh`. | |
| 8 | **Split the Klipper host** into command controllers, a fault/pause controller, status/publication adapters and `UnitSupervisor`. `openace.py` becomes the composition root. | |
| 9 | **Printer ports and targets.** `KlipperGateway` + `PrinterActionExecutor`; the ZR-Ultra target composes them with a `TargetSpec` and its procedures; mount evidence becomes target-declared; one macro ABI default. (Audit steps 8–9.) | U1 then needs no copy |
| 10 | **Named physical policy** (audit step 10), then shared CRC and a neutral transport retry (audit step 11). | |
| 11 | **Enforce.** AST tests for package imports, production private reaches, single writers, target/core separation. Delete the compatibility facades. | |

Steps 2–5 give the highest safety return; steps 7–9 the largest maintainability return.

## Qualifications from Codex's plan review (accepted)

1. Step 1 has two parts: 1a moves `FilamentIdentity` below `interfaces` (mechanical); 1b has drivers
   report a device tag, a contract change gated separately.
2. Step 2 lands `AssistOwner` (with its status DTO) before `OperationRecord`.
3. `OperationRecord`, `OperationManager` and `MotionExecutor` model recovery-held state from their first
   version.
4. The application `MotionExecutor` and the Klipper `PrinterActionExecutor` (which implements the
   printer-action port) are different things.
5. Physical literals move into named policy when the workflow that owns them is extracted (step 6);
   step 10 closes the residue.

Step 0 design: [2026-09-28-architecture-step-0.md](2026-09-28-architecture-step-0.md).

## Division of labour

Codex implements most steps (Codex has the sandbox and the external perspective the user asked to lean
on). Claude writes each step's plan and reviews the implementation. Each step's design is reviewed by
the other agent before it is implemented. Claude does all git writes.

## Progress (2026-09-29)

| Step | Commits | Hardware |
|---|---|---|
| 0 characterise | b31971d | n/a |
| 1 dependency direction | 69aaa7e | swap |
| 2 AssistOwner, OperationRecord | 8c98f3c, 34b7509 | swap, print (faulted on two pre-existing bugs, fixed: ed9cb7b, 682b583) |
| 3 OperationManager | 1a4ea43…6c4500e, fixes b54aa54 (independent review, 3 passes) | print completed (18 swaps) |
| 4 MotionExecutor | 9b19786, ad3f2d1, 020405c, 47a83ce, 62658cc | prints completed after stage 4 and stage 6 |

Next: driver-owned burst sampling and load verification (docs/design/2026-09-28-feed-retry.md), then
steps 5–11.
