# openACE architecture review — Codex — 2026-09-28

## Verdict

openACE has strong safety logic and unusually good executable evidence, but its application architecture
does not yet match that quality. The protocol/transport/driver side is now reasonably layered. The two
largest objects above it are not: `Coordinator` is a shared mutable namespace assembled from nine mixins,
and `OpenACE` is a 3,128-line Klipper object whose helper objects reach back into its private fields. Both
are implicit service locators. Correctness currently depends on method-resolution order, naming
conventions for operation ids, and remembering which dictionaries must be updated together.

This is publishable as working software, but not yet a good architecture to extend. Adding another unit
family or printer target is safer now; adding another workflow, lifecycle transition, or recovery rule is
still likely to create cross-cutting state and tests coupled to internals.

## 1. Actual layers and dependency direction

The package-level import graph under `openace/` is:

```text
model       -> model
interfaces  -> interfaces, model
protocol    -> protocol
transport   -> protocol
drivers     -> drivers, interfaces, model, transport
coordinator -> coordinator, interfaces, model
binding     -> binding, interfaces, model

Klipper composition/platform layer
             -> binding, coordinator, drivers, interfaces, model,
                protocol, transport, target modules
```

There are no package-level import cycles. That is good. The intended direction is nevertheless blurred.

### Dependency violations and misplaced dependencies

1. **The contracts layer depends on a domain implementation.**
   `openace/interfaces/types.py:5` imports `FilamentIdentity` from `model.loaded`. Interfaces should be
   the stable inward-facing port boundary. Either identity is a domain value type in a lower `domain`
   package used by both, or unit snapshots should carry a smaller contract-owned identity view. As
   written, a hardware port cannot exist without the loaded-state implementation.

2. **The driver imports application-domain inventory.**
   `openace/drivers/runtime.py:43` imports `FilamentIdentity`. A driver may report device RFID fields,
   but it should not construct the same type that represents operator/editor identity and loaded-state
   provenance. Introduce a driver-owned `FilamentTag`/`SlotIdentityObservation`; translate it at the
   application boundary.

3. **The generic printer implementation imports binding configuration.**
   `klipper/extras/openace_printer_base.py:37` imports `CAPTURE_STEP_DEFAULT_MM` from
   `binding.config_model`. A printer port implementation must receive resolved values; it should not
   know where parsing defaults live. Move the default to `interfaces/defaults.py` or pass it at
   construction.

4. **Coordinator modules have sideways implementation dependencies rather than shared services.**
   `measure.py:6` imports `Trial`, `QualifyOutcome`, and `_Halt` from `qualify.py`; `qualify.py:55`
   imports recovery implementation types. These are signs that qualification, measurement, and recovery
   share an unmodelled operation framework. Shared lifecycle types belong in an application-level
   operation module, not in one workflow.

5. **The Klipper layer is both composition root and application logic.**
   Concrete construction in `openace_runtime.py:286-301` is appropriate. Routing, job provenance,
   persistence policy, fault classification, command ownership, status projection, publication,
   lifecycle recovery, and UI command behavior in `openace.py:110-255` are not all composition concerns.
   The imports are legal because this is the outermost layer, but the responsibilities should be
   delegated to explicit application services.

The desired dependency rule is:

```text
domain values/policies <- application ports <- application workflows
          ^                       ^                    ^
          |                       |                    |
device protocol/transport/drivers |         Klipper binding/controllers
                                  |
                         printer target adapters
```

Infrastructure implements ports and may depend inward. Domain and ports never depend on binding,
Klipper, transport, or concrete drivers.

## 2. High-impact responsibility tangles

### P0 — `Coordinator` is one object with nine partial owners

`openace/coordinator/select.py:120` composes `Coordinator` from nine mixins. Its constructor initializes
state owned by several of them (`select.py:124-165`), then calls four `_init_*` methods. The mixins freely
read and mutate each other's private dictionaries. Examples:

- `BufferAssistMixin` writes loaded records, `_head_tool`, `stop_pending`, `_unresolved`, reservations,
  and abort scope (`assist.py:61-90`).
- `RecoveryMixin` owns operation slots, printer submissions, motion holds, assist timers, quieted sensors,
  aborts, and recovery questions (`recovery.py:19-90`).
- `QualifyMixin` directly reads or changes buffer owners, operation registries, reservations, loaded
  state, printer-operation state, and recovery state.
- `edge_feed()` is a free function that receives the entire coordinator and calls its private methods
  and mutates `edge_feed_status` (`edge_feed.py:86-108`). `capture_feed()` does the same
  (`edge_feed.py:328-367`).

This is inheritance used as textual inclusion, not polymorphism. There is no interface between workflow
and infrastructure. A change to recovery bookkeeping can silently alter every workflow.

The MRO is behaviorally significant. `MeasureMixin._halt` calls `super()` so that it reaches
`QualifyMixin._halt` only because `MeasureMixin` precedes `QualifyMixin` in `Coordinator`'s base list
(`measure.py:779-783`, `qualify.py:1276-1298`). `QualifyMixin.recover` shadows
`RecoveryMixin.recover` and manually composes obligation and trial recovery (`qualify.py:1016+`). A
base-class reorder can change safety behavior while type checking and imports remain green.

**Natural seams:**

- `OperationManager`: operation identity, phase, head/slots, reservation lease, abort request,
  outstanding stops, printer submissions, motion uncertainty, and terminal cleanup.
- `MotionExecutor`: issue/wait/correlate one unit or printer action and return typed evidence.
- `AssistService`: typed `AssistOwner` objects and their stop/reconcile lifecycle.
- `LoadStateService`: the only writer of `LoadedRegistry` and logical-tool provenance.
- Workflow objects (`SelectWorkflow`, `UnloadWorkflow`, `AdaptiveSwapWorkflow`, `MeasureWorkflow`,
  `QualifyWorkflow`, `RecoveryWorkflow`) that receive those services, not each other's dictionaries.

### P0 — `OpenACE` is a second god object and a private-state bus

`klipper/extras/openace.py:110-246` initializes configuration, runtime units, editor, persistence,
ownership, job state, fault state, publication state, command registry, printer target, lifecycle timers,
and many generations/tokens on one object. `Lifecycle`, `Publication`, and `HeaterRouting` are nominal
objects but hold `host` and mutate its private fields. `openace_lifecycle.py:117-300` directly reads and
writes `_start_in_progress`, `_job_seen_busy`, `_job_established`, `_job_map`, `_staged`,
`_pending_fault`, `_pending_temp`, `_job_closing`, `_job_generation`, and timers. This is a split file,
not encapsulation.

The host also reaches into coordinator internals: shutdown modifies `_head_for_op`, `_op_slots`, and
`_unresolved` (`openace.py:327-330`); command handling calls `_adaptive_fingerprint`, `_pause`,
`_unit_stop_refusal`, and reads `_head_for_op` (`openace.py:1294,1798,2403,2906`).
`RoutingAdapter.selection_for` reads `_head_tool` (`openace_runtime.py:664-667`). These reaches bypass
the coordinator's invariants and make replacement impossible without imitating its internal layout.

**Natural seams:**

- `JobSession`: staged/frozen map, expectations, generation, start-boundary interruption, pending fault,
  and clear/activate transitions.
- `UnitRegistry`: discovery, endpoint claims, identity acceptance, session/driver replacement, polling.
- `CommandController`: parse G-code and translate typed application results to responses only.
- `FaultController`: SD-origin decision, pause/unwind behavior, pending-fault latch.
- `StatusAssembler` and `InventoryPublisher`: immutable reads, no host mutation.
- A small Klipper `OpenACE` composition root that wires these and registers commands.

### P1 — `KlipperPrinterBase` combines four abstractions

At 1,080 lines, `KlipperPrinterBase` is simultaneously:

1. a Klipper object gateway (lookup, scripts, heaters, sensors);
2. an asynchronous printer-operation adapter and event emitter;
3. macro contract validation and G-code state bracketing;
4. physical-head policy (capture sizes, park geometry, mount evidence, extrusion limits).

Its constructor has mutable caches, callback restoration, heat watches, timers, sensor notes, operation
tokens, and a public diagnostic call history (`openace_printer_base.py:97-128`). It obtains topology
through `self.host.store` (`:1017-1025`), tying an allegedly reusable printer adapter to the entire
Klipper host. Target hooks such as `_selection_command` and `_mount_check` are useful seams
(`:130-139`), but target-independent macro execution (`:394-430`) and target-specific physical policy
still live in the same class.

Split this into `KlipperGateway` (scripts, barriers, heaters, sensors), `PrinterActionExecutor`
(correlation/events/operation scope), and a target policy object (selection commands, mount evidence,
park/load/unload contracts). The ZR-Ultra target should compose these rather than subclass a large base.

### P1 — `UnitRuntime` mixes connection supervision and identity policy

`klipper/extras/openace_runtime.py:194-330` owns discovery, endpoint exclusivity, serial-session creation,
driver selection, persistent identity comparison, replacement acceptance, polling, reopen epochs, and
status projection. These are related but independently testable state machines. Split `UnitConnection`
(session/open/reopen/close), `UnitIdentityBinding` (candidate and persisted identity decisions), and
`UnitSupervisor` (polling/status/handoff). The recent `AceRuntime`/profile/stop-engine work is a good
example of the composition this layer should follow.

## 3. Encapsulation and duplicated state

1. **Operation state is distributed.** One operation is represented across reservations,
   `_head_for_op`, `_op_slots`, `_unresolved`, `_motion_uncertain`, `_held_after_abort`,
   `_printer_subs`, `_sub_index`, `_motion_at`, `_motion_sub`, `_assist_tokens`, `_quieted`, and perhaps
   a buffer-owner dict (`recovery.py:19-90`). `_begin_op` records only the head and `_end_op` manually
   clears the rest (`recovery.py:106-135`). There is no object whose invariant is “this operation is
   complete.” This is the largest correctness risk.

2. **Assist owners are untyped dictionaries.** Keys such as `id`, `parent`, `session`, `state`,
   `destination`, `edge_stop`, and `direction` are created and consumed across assist, adaptive,
   unload, measure, select, and recovery (`assist.py:122-170`). A prior `Waiter` accidentally entered
   this published dictionary and shut Klipper down; `_plain` now filters it (`assist.py:8-16,55-59`).
   Filtering serialization is useful defense, but a typed private owner plus a separate status DTO
   prevents the category error.

3. **Routing/job/load provenance has multiple authorities.** The binding owns the effective job map,
   while coordinator retains `default_map`, `job`, `expectations`, `current_tool`, `_head_tool`, and
   `job_key`. `RoutingAdapter.refresh` replaces five coordinator references on every entry
   (`openace_runtime.py:650-667`). This is temporal coupling. Pass an immutable `RoutingSnapshot` and
   `SelectionRequest` to each workflow; keep logical tool provenance in one job-session object.

4. **Status dictionaries are part state and part presentation.** `adaptive_status`, edge-feed status,
   unload status, qualification status, abort observations, and buffer owners are mutable workflow
   internals later exposed to JSON. The top-level JSON sanitizer prevents crashes but can hide a
   programming error from clients. Each owner should expose a typed/read-only snapshot assembled on
   demand.

5. **Private host/coordinator state is treated as API.** The concrete reaches listed above are production
   examples, not only tests. Public queries/actions should replace them: `active_operations()`,
   `register_shutdown_obligation()`, `pause_selection()`, `stop_refusal()`, `selection_provenance()`.

## 4. Workflow and operation model

There is a partial coherent model: operation ids, `Reservations`, scheduler `Waiter`s, correlated events,
`_motion`/`_action`, abort scope, and recovery-held obligations. Those primitives are sound. They are not
assembled into one lifecycle.

Each workflow chooses its own combination of:

- reservation acquisition and release;
- `_begin_op`/`_end_op` and printer `begin_operation`/`end_operation`;
- when loaded state becomes unknown;
- how a failure calls `_fail`, `_halt`, `_escape`, or direct cleanup;
- whether reservations survive failure;
- how stop and motion uncertainty enter recovery;
- mutable status reporting.

For example, select uses `_fail -> abort`, qualification uses a distinct `_halt` that deliberately keeps
the trial, measurement subclasses that behavior through MRO, and unload-only has another explicit
success/failure cleanup path. The difference is sometimes required, but it is encoded as control-flow
duplication rather than policy.

Create an `Operation` aggregate with explicit states:

```text
CREATED -> RESERVED -> ACTIVE -> SETTLING -> SUCCEEDED
                              \-> ABORTING -> HELD_FOR_RECOVERY -> RESOLVED
                              \-> SUPERVISED_STOPPED -> RESOLVED
```

It owns its lease, affected head/slots, submitted actions, stop obligations, motion evidence, quieted
sensor token, and load-state dirtiness. A workflow returns a typed terminal decision: `Commit`,
`Abort`, or `HoldForOperator`. Qualification's intentional hold is then a policy, not a parallel
cleanup engine. `RecoveryWorkflow` consumes held operations rather than reverse-engineering dictionaries.

`MotionExecutor` should offer `run_unit_motion`, `confirm_stop`, `run_printer_action`, and
`wait_heater`, all returning typed evidence. `edge_feed` and `capture_feed` should depend on this
interface and a workflow context, not on the whole coordinator.

## 5. Printer/binding/target boundary

The `Printer` protocol is a valuable boundary, but it is too broad and inconsistently optional.
`interfaces/printer.py:15-24` lists methods separately from the `Protocol`, and coordinator still uses
`getattr` for optional behavior. That makes capability declaration, method presence, and runtime refusal
three sources of truth.

Recommended split:

- `PrinterStatePort`: snapshots, presence, mount evidence, temperatures.
- `PrinterMotionPort`: select, park, extrude/retract, barrier.
- `PrinterThermalPort`: set/wait temperature.
- `FilamentProcedurePort`: target-defined unload preparation, purge/wipe, recipes and preflight.
- `RunoutControlPort`: quiet/restore sensor.

Capabilities should carry optional port objects or declared procedure descriptors. A workflow cannot call
an unavailable operation because it never receives that port. The binding resolves configuration and
constructs these ports. The target supplies physical facts and procedure implementations. The base
Klipper gateway supplies mechanics only.

`openace_adapter_zr_ultra.py` should remain target metadata/factory code. `openace_printer_zr_ultra.py`
should contain ZR physical policy. Generic Klipper event correlation, barriers, script bracketing, and
sensor subscription belong in reusable platform services. U1 then supplies policies without inheriting
ZR assumptions or copying the gateway.

## 6. Testability symptoms

The test suite is strong but reveals missing seams. A mechanical scan finds roughly 417 private-member
accesses in coordinator tests, 482 in Klipper tests, and 187 in driver tests. Some are legitimate focused
unit tests. Many are required because state has no public observation or injectable service:

- adaptive tests replace `_adaptive_probe`, `_adaptive_backoff`, and `_adaptive_retract_source`;
- recovery tests directly populate `_motion_uncertain`, `_unresolved`, `_printer_subs`, and
  `_held_after_abort`;
- lifecycle tests manipulate `_job_map`, `_pending_fault`, `_job_established`, and timers;
- printer tests drive `_poll`, `_heat_watch`, and `_fast_until`;
- driver tests inspect `_stops`, `_guards`, and `_moves`.

The remedy is not public setters for all internals. Provide narrow fakes at the seams above and immutable
diagnostic snapshots: `OperationSnapshot`, `JobSessionSnapshot`, `AssistSnapshot`, `StopStatus`. Workflow
tests can then script executor results and assert state transitions. Keep a smaller set of white-box tests
for each state machine.

## 7. Target architecture

### Layers

1. **Domain:** destinations, topology, tool maps, filament identity, loaded-state facts, expectations,
   route fingerprints. Pure values and policies.
2. **Application contracts:** unit, printer, clock/scheduler, persistence, publication, and job-source
   ports; typed events/evidence/results.
3. **Application services:** operation manager, load-state service, assist service, routing/job session,
   motion executor, and workflows.
4. **Device infrastructure:** protocol codecs, serial transport/session, ACE runtime/profile/stop engine,
   discovery.
5. **Klipper platform:** gateway, command controllers, lifecycle/job-source adapter, status/publication
   adapters.
6. **Printer targets:** immutable target description plus physical procedure implementations.
7. **Composition root:** a small `openace.py` that parses config, constructs services, and registers
   controllers.

### State ownership

- `OperationManager` exclusively owns active/held operations and reservations.
- `LoadStateService` exclusively owns loaded records and per-head tool provenance.
- `AssistService` exclusively owns assist sessions.
- `JobSession` exclusively owns map/expectations/start interruption/pending print fault.
- `UnitSupervisor` exclusively owns transport/driver replacement and identity binding.
- Drivers exclusively own motion/stop/telemetry state.
- Printer action executor exclusively owns printer submission correlation and motion barriers.

No module mutates another owner's dictionary. Cross-owner changes occur through methods returning typed
results and, where atomicity matters, an application transaction/commit method.

## 8. Behavior-preserving migration sequence

1. **Characterize current contracts.** Add architecture tests for Coordinator MRO, operation cleanup
   invariants, public/private production reaches, and current status DTOs. Freeze observable behavior;
   do not move logic yet.
2. **Introduce typed state without changing control flow.** Replace buffer-owner dicts and the scattered
   per-operation dictionaries with `AssistOwner` and `OperationRecord`, initially stored behind adapters
   that preserve existing methods/status.
3. **Extract `OperationManager`.** Move `_begin_op`, `_track_slot`, submission correlation, holds,
   reservations, abort scope, and `_end_op` into it. Coordinator delegates. Production callers stop
   touching coordinator private state.
4. **Extract `MotionExecutor`.** Move `_motion`, `_action`, `_printer_event`, heater waits, and confirmed
   stops behind one typed service. Convert `edge_feed`/`capture_feed` first because their current whole-
   coordinator parameter is an obvious seam.
5. **Extract `AssistService`.** Give it `OperationManager`, units, and `LoadStateService`; publish a
   separate DTO. Preserve every live-tested stop behavior.
6. **Convert workflows from mixins to collaborators one at a time.** Start with measure/qualify to remove
   the MRO dependency, then unload-only, unload, adaptive, and selection. Keep a facade named
   `Coordinator` so binding callers do not change all at once.
7. **Create `JobSession` and move lifecycle state.** `Lifecycle` owns it directly; `OpenACE` no longer
   exposes private job fields. Replace `RoutingAdapter.refresh` reference swapping with immutable request
   snapshots.
8. **Split the Klipper host into controllers.** Move command registration/parameter parsing, fault/pause
   policy, status, publication, and unit supervision out of `OpenACE`. Leave construction and Klipper
   event registration in the root.
9. **Split printer ports and replace inheritance with composition.** Extract gateway and action executor
   from `KlipperPrinterBase`; implement ZR policy against them; then implement U1 without copying the base.
10. **Correct the remaining dependency inversions.** Move shared domain values below interfaces,
    translate driver identity observations, and remove binding imports from printer infrastructure.
11. **Tighten enforcement.** Extend the existing AST boundary tests to package imports, production private
    reaches, state ownership, and target/core separation. At this point delete compatibility facades.

Steps 2–5 give the highest safety return. Steps 7–9 give the largest maintainability return. Do not begin
with file splitting: the current files are symptoms. Establish state ownership and contracts first, then
the code will separate naturally.

