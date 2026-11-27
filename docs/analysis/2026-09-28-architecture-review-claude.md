# Architecture review: Claude's independent view (2026-09-28)

Written independently of Codex's review (`2026-09-28-architecture-review-codex.md`). The two are to be
reconciled into one plan. Measurements come from AST scripts over the tree at c842ed3.

## What is already right

- **Package dependencies point one way.** `klipper` → {binding, coordinator, drivers, transport,
  protocol, interfaces, model}; coordinator → {interfaces, model}; drivers → {interfaces, model,
  transport}; transport → protocol; interfaces → model. There are no cycles and no upward imports.
- **The unit boundary is enforced.** After the unit-contract work (steps 1–8 and audit steps 3–4), the
  core reads units only through `FilamentUnit`/`UnitDriver`, and a guard test enforces that.
- **The printer-side interface exists.** `interfaces/printer.py` exists, and `KlipperPrinterBase` is a
  reasonably cohesive platform layer (its host coupling is 7 attributes, none of them private).

The problems are *inside* two god objects, one per side, and in how their parts talk to each other.

## Findings, ranked

### 1. The Coordinator is one object with 286 methods and 84 state attributes across 9 mixins

`class Coordinator(ObservationMixin, AdaptiveFlowMixin, AdaptiveSwapMixin, AutoUnloadMixin,
UnloadOnlyMixin, BufferAssistMixin, MeasureMixin, QualifyMixin, RecoveryMixin)` (`select.py:120`).
The mixins are files, not components: every one reads the others' private state.

- 13 state attributes are *written* by more than one mixin:
  - `_adaptive_pending`, `_preparing_select`, `_selection_*` (3), `_trial`, `abort_requested`,
    `adaptive_status`;
  - `last_action_reason` (recovery, select);
  - `last_error` (qualify, recovery);
  - `last_motion_reason` (measure, recovery, select);
  - `last_note` (4 mixins).
- Cross-mixin private reads are the norm. `qualify` reads 8 of recovery's attributes, for example
  `_head_for_op`, `_motion_uncertain`, `_op_slots`, `_sub_stopped` and `_unresolved`. `select` reads 7
  of recovery's.
- **Results travel through side channels.** `_motion()`/`_action()` return a bool, and the reason is
  left in `self.last_motion_reason`/`self.last_action_reason` for the caller to read afterwards. Three
  mixins write these, so an interleaved callback can overwrite the reason.

### 2. The operation model is implicit and scattered

An operation (a select, unload, qualification trial, measurement, recovery or assist session) has:

- an id, a head, and the slots it touched: `_begin_op`/`_track_slot`/`_head_for_op`/`_op_slots`,
  owned by recovery;
- reservations: `reservations.acquire/release`, called directly in 7 files;
- an abort state: `abort_requested`, `_aborting_ops`, `_aborting(op)`;
- unresolved obligations: `_unresolved`, `stop_pending`, `_motion_uncertain`, `_sub_stopped`;
- a guard deciding whether it may continue.

No `Operation` object holds these. Each workflow reassembles them, and the guard is injected by
**overriding coordinator primitives through the MRO**:

- `MeasureMixin._settle` (`measure.py:700`) replaces the global wait primitive for every workflow. It
  exempts stops by testing `'stop' in waiter.op_id`.
- `MeasureMixin` overrides `qualify`, `revalidate`, `_move_guard`, `_ace_stop`,
  `_trial_motion_uncertain` and `_assess_guard`.
- `QualifyMixin.recover` shadows `RecoveryMixin.recover`.

Correctness therefore depends on the base-class order and on op-id spelling.

### 3. The binding's `OpenACE` is the Klipper-side god object, and its "extracted collaborators" are not encapsulated

`klipper/extras/openace.py` has 3128 lines, 145 methods and 22 G-code commands. It holds lifecycle,
device runtime, persistence, status, command registration, ownership, the async fault latch, the refusal
primitive, the vendor start-macro boundary, capture qualification, and Orca/AFC interop.

The split into `openace_lifecycle.py` / `openace_heater.py` / `openace_publication.py` did not
encapsulate anything:

- Each collaborator takes the whole `host` and reaches back into its private state. Lifecycle uses 22
  private host attributes: `_staged` ×11, `_job_depth` ×10, `_start_in_progress`, `_job_established`,
  `_job_closing`, `_poll_timer`, and more. Heater uses 7; publication uses 9.
- `OpenACE` keeps a thin wrapper per moved method (`openace.py:2956-3039`), so the job state lives on
  the host while the logic that owns it lives elsewhere.

### 4. The binding reaches into the coordinator's privates

The binding uses `_head_for_op`, `_op_slots`, `_unresolved` (shutdown, `openace.py:327-330`, and
`:2403`), `_head_tool` (`:667`), `_pause` (`:1798`), `_unit_stop_refusal` (`:2906`) and
`_adaptive_fingerprint` (`:1294`). The shutdown path marks obligations by writing the coordinator's
dictionaries directly; the coordinator should expose one call for that.

### 5. The printer target is split across two authorities

This is the audit's C3/C4. ZR-Ultra facts live in both `openace_adapter_zr_ultra.py` and
`openace_printer_zr_ultra.py`, with the macro names defined in both. `KlipperPrinterBase` fixes one
macro contract (`PURGE=`, `MM=`, park variables) as if it were universal. Mount evidence (hall/dock) is
generic configuration.

### 6. Physical policy is spread out as literals

The audit's B4, still open: 50 mm chunks, 5/10 mm progress thresholds, the 100 mm nudge and the unload
bounds are literals across `edge_feed`, `select`, `unload` and `adaptive_flow`.

### 7. Testability follows from 1–4

Tests build the whole `Coordinator` to exercise one workflow, and they patch privates such as
`c._head_for_op` and `driver._moves` because no component boundary gives them a seam.

## Target architecture (proposal)

```
klipper/extras (thin Klipper glue: config, G-code registration, reactor, events)
   │  uses
binding (application services: JobService, DeviceService, StatusService, InteropService)
   │  uses
coordinator (workflows over one OperationRuntime)
   ├── OperationRuntime   one Operation object per op: id, head, touched slots, reservations,
   │                      abort, obligations, guard, result (reason as data, not a side channel)
   ├── MotionService      _motion/_action/_confirmed_stop/observations; returns typed results
   ├── Workflows          Select, Unload, UnloadOnly, AdaptiveSwap, Qualify, Measure, Recovery,
   │                      BufferAssist: each a class that receives the services it uses
   └── CoordinatorFacade  the public API the binding calls (select_tool, recover, status, ...)
interfaces (FilamentUnit / UnitDriver / Printer / PrinterTarget contracts)
model (topology, maps, loaded registry, persistence)
drivers / transport / protocol   (unit side, already separated)
targets (per printer: one TargetSpec, actions composed from a reusable default macro ABI)
```

State ownership:

| State | Owner |
|---|---|
| op ids, reservations, abort, obligations | `OperationRuntime` |
| loaded / identity / topology | `model` via the `LoadedRegistry` API |
| buffer owners | `BufferAssist` |
| trials | `Qualify` / `Measure` |
| job staging and depth | `JobService` |

Cross-workflow calls go through a named method on a service, never an attribute.

## Migration (behaviour-preserving, each step green and reviewed)

1. **Result objects instead of side channels.** `_motion`/`_action` return `MotionResult(ok, reason,
   event)`. Retire `last_motion_reason` / `last_action_reason` as outputs; `last_error` stays as status
   only.
2. **An `Operation` object and `OperationRuntime`.** Move `_begin_op`, `_track_slot`, `_head_for_op`,
   `_op_slots`, `_unresolved`, `stop_pending`, abort and reservations behind it. Give the binding a
   `mark_uncertain(reason)` call instead of dictionary writes.
3. **Per-operation guards.** A workflow registers the guard on its `Operation`; `_settle` consults
   `operation.guard` and exempts stops by the waiter's declared kind, not by op-id text. Remove the MRO
   overrides (`_settle`, `revalidate`, `_move_guard`, and the others) in favour of the measurement
   trial's own guard.
4. **Split the mixins into workflow classes**, one at a time, starting with the most self-contained:
   Measure/Qualify, then BufferAssist, Recovery, Unload, AdaptiveSwap, Select. Each receives the
   services it needs; the Coordinator becomes a facade.
5. **Binding services.** `JobService` owns the lifecycle state it manipulates; the host keeps a
   reference and stops holding `_staged`/`_job_*`. The same goes for heater routing and publication. No
   collaborator reads a host private (guard test, as for units).
6. **TargetSpec** (the audit's 8–9), then **named physical policy** (the audit's 10).

Each step gets a Codex plan review, the full suite, a Codex code review and a hardware swap check before
the next. The ordering is my recommendation, and the reconciliation with Codex's review decides it.
