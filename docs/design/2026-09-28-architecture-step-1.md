# Architecture migration step 1: dependency direction

**Status: approved with two additions (Claude review, 2026-09-28).** This step is behavior preserving. It removes three dependency inversions before
operation state is reworked: identity above the device contract, printer infrastructure reading binding
state, and a printer default owned by the binding.

## 1a. Domain values and printer inputs

Create `openace/domain/identity.py` and move `FilamentIdentity` there unchanged. `model.loaded` imports
and re-exports it, and `interfaces.types` imports it from `domain`; the existing import locations remain
valid during the migration. No persistence representation, equality, constructor order, or public status
field changes. `domain` contains immutable values only and imports no openACE package.

`FilamentIdentity` is the only model value currently imported by `interfaces`. No other model type moves
in this step.

Move `CAPTURE_STEP_DEFAULT_MM` to `openace/interfaces/defaults.py`; `binding.config_model` imports and
re-exports it. The printer base then has no `binding` import.

Add an immutable printer-head view to the printer interface: head id, extruder section, physical index,
and optional presence-sensor name, plus lookup by extruder. The composition root builds it once from the
configured topology and passes it to `make_printer`. `KlipperPrinterBase` stores this view and replaces
every `host.store.topology` read with it. The host remains responsible for Klipper services, logging and
head nozzle lookup; the printer implementation no longer reaches through the host into persistence or
routing state. Tests must prove that later mutation or replacement of `host.store` cannot change the
printer target's head view.

## 1b. Device tags and the identity boundary

Add `SpoolTag` to the unit interface as the device-owned, immutable view of tag evidence: the stable/raw
tag id when available, SKU, device material/type and colour, plus a plain diagnostic detail mapping.
It contains no nozzle temperature, bed temperature, operator name, weight or application provenance.
Drivers report only `SpoolTag` and firmware-identification state. `AceRuntime` loses
`identity_for_slot`, its configured-identity cache, and every construction or storage of
`FilamentIdentity`.

The named translation boundary is `IdentityOverlayUnit` in `openace/binding/unit_identity.py`. It wraps
the `FilamentUnit` supplied to the coordinator and delegates motion unchanged. Its snapshot combines the
device snapshot with the configured identity store:

- configured identity remains authoritative when present;
- a device tag is translated by the single pure `identity_from_tag()` function only when it contains
  usable identity fields;
- translation never invents temperatures or overwrites an operator identity silently;
- the application-facing slot view retains the current `identity`/`has_identity` behavior, so workflow
  and published-status behavior do not change.

The raw driver remains available to `UnitRuntime` for transport lifecycle and diagnostics; the
coordinator receives only the overlay. This is preferable to translation in the editor: snapshot
consumers need one coherent view during recovery and edge-feed correlation, while the editor owns
persistent user changes and must not be mutated merely by reading a device.

Characterization tests cover a configured non-RFID spool, a tag-only slot, conflicting configured/tag
data, an unidentified present slot, reconnect, and identity changes during a frozen operation. Driver
tests assert that no `FilamentIdentity` enters or leaves the driver package.

## Enforced dependency rule

Replace the frozen import graph with a directed allow-list rather than another exact snapshot:

| Package | May import |
|---|---|
| `domain` | `domain` |
| `protocol` | `protocol` |
| `interfaces` | `interfaces`, `domain` |
| `model` | `model`, `domain` |
| `transport` | `transport`, `protocol` |
| `drivers` | `drivers`, `interfaces`, `transport` |
| `coordinator` | `coordinator`, `interfaces`, `model`, `domain` |
| `binding` | `binding`, `interfaces`, `model`, `domain` |

The guard fails on any edge outside this table and retains an in-suite negative test for an upward
dependency. A separate AST assertion covers `klipper/extras/openace_printer_base.py`: no binding import,
no `.store` access, and no topology lookup through `host`. The old step-0 allowances are deleted rather
than renamed.

## Order and acceptance

1. Move/re-export `FilamentIdentity` and the capture-step default; enforce the new graph.
2. Inject the immutable printer-head view and remove every printer-base `host.store` read.
3. Introduce `SpoolTag` and driver snapshots, then place `IdentityOverlayUnit` at unit composition.
4. Delete driver identity injection and update focused driver, binding, coordinator, status-snapshot and
   architecture tests.

Each substep runs its focused suites and the whole upstream-emulator suite. Acceptance requires identical
application identity semantics and status DTO snapshots, no driver import of `model` or `domain`, no
printer-base dependency on binding/store, and the directed import guard green.

## Review additions (Claude)

1. **Every path that hands the coordinator a unit wraps it.** That includes the initial build and every
   reopen or replacement (`Coordinator.replace_unit`, `UnitRuntime.open` producing a new driver). One
   factory (`overlay_unit(driver, identities)`) is the only way the coordinator gets a unit, and a test
   proves a reopened unit is still overlaid.
2. **One identity view for everyone.** Status, `lane_data` publication and inventory read slot identity
   through the same overlay (or `identity_from_tag` plus the store) as the coordinator. A published
   identity must never disagree with the identity a workflow acted on. The step-0 status snapshots must
   stay byte-identical.
