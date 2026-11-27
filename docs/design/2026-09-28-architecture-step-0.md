# Architecture migration step 0: characterize the current contracts

**Status: approved (Claude review, 2026-09-28).** This is the detailed design for step 0 of
[the architecture plan](2026-09-28-architecture-plan.md). It adds tests only. It does not bless the
current architecture as desirable; every pinned private dependency is explicitly technical debt that a
later step must remove or update deliberately.

## Review of the reconciled plan

The plan merges the two reviews accurately, and the overall order is right: model state before extracting
its owner, extract operation/motion ownership before moving workflows, then dismantle the Klipper host and
printer inheritance after the application seams exist.

Five qualifications should guide implementation:

1. **Step 1 is small only if identity translation is kept narrow.** Moving `FilamentIdentity` below the
   interfaces is mechanical. Making drivers report a device tag rather than a domain/editor identity is a
   real contract change and should be a separately gated substep (1a/1b), even if one commit contains both.
2. **Split step 2 internally.** Land `AssistOwner` and its status DTO first, then `OperationRecord`. They
   touch overlapping safety state, but neither needs the other. Smaller failure surfaces matter here.
3. **Keep recovery involved through steps 2–4.** Recovery is listed last in the workflow extraction, which
   is correct, but `OperationRecord`, `OperationManager`, and `MotionExecutor` must model recovery-held
   state from their first version. Deferring held-operation semantics would force a second representation.
4. **Clarify the two executors.** The application `MotionExecutor` coordinates typed unit/printer actions.
   The later Klipper `PrinterActionExecutor` is the platform implementation of the printer-action port.
   The diagram is consistent with this, but the names are close enough to invite accidental duplication.
5. **Step 10's physical policy should move opportunistically.** Do not preserve a workflow literal merely
   because the named-policy batch is later. When a workflow is extracted in step 6, move the literals it
   owns into a named policy at the same time; step 10 closes the residue.

The diagram has one semantic shorthand to remember: “FilamentUnit port / AceRuntime” depicts both a port
and one infrastructure implementation in one box. Code must keep them separate even though the diagram
compresses them.

## Goals

Step 0 must answer four questions during every later refactor:

1. Did the effective Coordinator method chain change unintentionally?
2. Did an operation finish while leaving state behind, or discard state that recovery still needed?
3. Did production code add another private reach between the current god objects?
4. Did the externally published status shape or JSON types change?

These tests are characterization, not new behavior. They run in the ordinary whole-suite gate, need no
hardware, use deterministic fakes, and avoid timing sleeps.

Create `tests/architecture/` with the following files and fixtures.

## 1. Coordinator composition and MRO characterization

### File

`tests/architecture/test_coordinator_composition.py`

### Assertions

Do not assert the entire `Coordinator.__mro__` tuple: that produces noisy failures when an unrelated base
is inserted. Pin the safety-relevant resolutions and cooperative chains instead:

- `Coordinator._halt is MeasureMixin._halt` and `MeasureMixin._halt` delegates to
  `QualifyMixin._halt` for both a `MeasureTrial` and an ordinary `Trial`.
- `Coordinator._assess_guard is MeasureMixin._assess_guard`, with the same delegation rule.
- `Coordinator.qualify_stop` and `qualify_abort` resolve through `MeasureMixin` and delegate ordinary
  qualification trials to `QualifyMixin`.
- `Coordinator.recover is QualifyMixin.recover`, and the qualification recovery path invokes the shared
  obligation/head recovery behavior exactly once.
- The primitive owners are pinned: `_begin_op`, `_end_op`, `abort`, `_track_slot`, and motion-evidence
  registration resolve to their current defining classes.
- Construction subscribes unit events in the required order: observation ledger first, scheduler second,
  unit fault handler third (`select.py:159-165`). A synthetic completion whose waiter immediately reads
  the ledger proves the order behaviorally; do not only compare callback names.

The test should include a comment above each assertion naming the later migration step that deletes it.
When step 6 removes mixins, this file is replaced by workflow contract tests rather than updated to pin a
new facade MRO.

## 2. Operation-cleanup invariant matrix

### Files

- `tests/architecture/test_operation_cleanup_contract.py`
- `tests/architecture/helpers.py`

### One normalized footprint

Add a test-only `operation_footprint(coordinator, op_id)` helper. It reads the current private structures
in one place and returns plain data:

```python
{
    "head": ...,
    "slots": ...,
    "reservation_keys": ...,
    "unresolved_units": ...,
    "motion_uncertain": ...,
    "held_after_abort": ...,
    "printer_submissions": ...,
    "assist_tokens": ...,
    "quieted_head": ...,
    "buffer_owner_ids": ...,
}
```

Keep this helper in tests. Production must not gain a diagnostic method that exposes the scattered design
we intend to remove. Step 2 changes the helper to read `OperationRecord`; the scenario assertions remain.

### Scenario matrix

Use existing coordinator/PrinterSim/UnitSim fixtures and assert:

| Scenario | Required terminal footprint |
|---|---|
| successful no-op/already-loaded selection | empty; printer operation ended |
| successful load or swap | empty for the selection op; persistent assist has its own distinct owner/lease only |
| preflight refusal before `_begin_op` | empty; loaded state unchanged |
| failure after motion with all stops confirmed | operation footprint empty; head is persisted unknown when motion made provenance uncertain |
| failure with one unconfirmed unit stop | reservation, affected slot, unresolved unit and held marker retained; unrelated state absent |
| late printer barrier failure | printer submission/motion hold retained until matching evidence or recovery |
| external abort with confirmed stops | operation removed, sensor restored, reservation released |
| external abort with unresolved stop | held exactly like the ordinary failure case |
| supervised qualification stop | trial/lease deliberately retained, active operation entry ended as currently specified |
| measure stop | credit/candidate cleared and the same supervised hold retained |
| successful recovery | all held state for the recovered operation removed exactly once |
| failed recovery | original hold and question remain; no partial release |
| persistent assist stop failure | typed-equivalent current owner remains uncertain and its lease/stop obligation remains |

For every “empty” assertion, compare the full footprint to one canonical empty value. Do not assert only
the field involved in the test. Also assert `printer.begin_operation` and `end_operation` balance for each
terminal path; today double-ending can be hidden by adapter idempotence.

Add a property-style parametrized test over every terminal public workflow outcome exercised by the
fixture: if no hold is reported, no operation-specific footprint may survive. This is not a general
fuzzer; it is a table of named paths with readable failures.

## 3. Production private-reach ratchet

### File

`tests/architecture/test_private_reach_baseline.py`

Reuse the AST and alias-propagation ideas from `tests/interfaces/test_no_private_reach.py`; extract shared
AST utilities into `tests/architecture/ast_helpers.py` only if doing so makes both guards simpler.

### Scope A: reaches into Coordinator

Scan `klipper/extras/openace*.py`. Track values that are:

- `self.coordinator`, `host.coordinator`, `routing.coordinator`;
- aliases assigned from those expressions;
- function parameters passed known coordinator expressions;
- the local coordinator returned from `build_coordinator` after assignment.

Record private reads, writes, deletes, calls, and mutation through a returned container. The baseline must
at least catch the current production reaches to `_head_for_op`, `_op_slots`, `_unresolved`,
`_adaptive_fingerprint`, `_pause`, `_unit_stop_refusal`, `_head_tool`, and the other actual reaches found
by the scanner. A write/subscript mutation is reported separately from a read.

### Scope B: reaches into the OpenACE host

Scan sibling collaborators (`openace_lifecycle.py`, `openace_heater.py`, `openace_publication.py`,
`openace_runtime.py`, printer modules and adapters). Track `self.host`, `host`, and aliases. Record every
private host attribute access. This captures the current lifecycle state bus (`_job_map`, `_staged`,
`_pending_fault`, `_job_closing`, `_job_generation`, timers, and related fields).

### Baseline representation and ratchet rule

Store the allow-list in the test as:

```python
(relative_file, enclosing_class, enclosing_function, receiver_kind, attribute, access_kind) -> max_count
```

Do not include line numbers: moving code without changing the dependency should not rewrite the baseline.
The assertion is:

- every observed key must exist in the baseline;
- its count must be less than or equal to the baseline count;
- missing baseline keys are allowed and reported in the assertion message as removable debt, but do not
  fail the build.

Thus deletion passes immediately, adding a new reach or another occurrence fails, and an old allowance
cannot authorize the same reach from a new function. Include negative tests with aliases, assignment,
subscript mutation, method calls, `getattr`, and container mutation so a green scanner proves coverage.

This guard intentionally does **not** scan cross-mixin accesses inside `openace/coordinator` yet: nearly
the entire implementation would be the allow-list. Step 2 introduces state owners; step 11 adds the
single-writer/cross-owner guard after there are real owner boundaries to enforce.

## 4. Status DTO golden snapshots

### Files

- `tests/architecture/test_status_contract.py`
- `tests/architecture/fixtures/status/*.json`

Snapshot the public `printer.openace` document returned by `OpenACE.get_status`, not internal workflow
dictionaries individually. Use the full Klipper fake fixture so the snapshots exercise the assembler and
the final JSON sanitizer.

### Deterministic normalization

Before comparison:

- replace session ids, timestamps, PIDs, port paths, and monotonic sequence values with named sentinels;
- sort dictionaries and lists whose public contract is order-insensitive;
- retain every key, null, boolean, number/string type, state name, destination, evidence, and nested
  status shape;
- assert `json.dumps(document)` succeeds before normalization.

The normalizer must use an explicit path table for volatile fields. Never recursively replace every
integer or every path-looking string; tool numbers, slots, distances, temperatures, and revisions are
part of the contract.

### Golden states

Capture at least:

1. configured but not ready / no drivers;
2. ready and idle with routed and unrouted slots, an empty head, a verified ACE load, and a hand load;
3. active operation with adaptive/edge-feed/unload status populated;
4. persistent assist owner active;
5. failed operation held for recovery with abort observations and stop obligations;
6. open qualification trial and open measure trial;
7. disconnected/replaced unit and unknown presence;
8. active job with frozen map, expectations, pending fault/pause, and blocked tools.

Each fixture begins with `_meta` containing the scenario and intentional volatile paths; the test strips
`_meta` before comparing to the runtime status. A focused schema assertion additionally checks that no
private Python object is silently dropped by `_json_safe`: the normal scenarios must produce no new
“dropped status path” log. Keep the existing malicious-object sanitizer test separately.

Golden updates require a short comment in the changing test explaining the public status decision. A
blanket snapshot rewrite is not acceptable.

## 5. Import-boundary baseline

Although the migration table names package-import enforcement in step 11, add one non-blocking
characterization in step 0: `tests/architecture/test_import_graph_baseline.py` computes the current
package graph and asserts the exact seven package-level edges recorded in the review. Mark the three
known inversions (`interfaces -> model`, `drivers -> model`, printer base -> binding) explicitly as
temporary allowances tied to step 1. Step 1 removes those allowances and turns the test into a directed
layer rule. This prevents a new inversion from landing between step 0 and step 1.

## Acceptance

Step 0 is complete when:

- all new tests fail against a deliberately introduced MRO change, leaked cleanup field, new private
  reach, and status-key/type change. The ratchet and import-graph guards prove this with in-suite
  negative tests on source snippets. The MRO, cleanup and status tests prove it with a one-off
  mutation check whose results are recorded in the implementation report (Claude review);
- their unmodified run passes on the current tree;
- no production file changes;
- the ordinary whole suite passes with the upstream emulator required;
- test runtime remains dominated by existing integration fixtures, with no sleeps and no hardware.

Expected files:

```text
tests/architecture/__init__.py
tests/architecture/ast_helpers.py              # only if shared
tests/architecture/helpers.py
tests/architecture/test_coordinator_composition.py
tests/architecture/test_operation_cleanup_contract.py
tests/architecture/test_private_reach_baseline.py
tests/architecture/test_status_contract.py
tests/architecture/test_import_graph_baseline.py
tests/architecture/fixtures/status/*.json
```

