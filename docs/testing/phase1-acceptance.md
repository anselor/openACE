# Phase 1 acceptance

Phase 1 is complete when, on a clean checkout:

- `make lint` passes under Python 3.8 (no serial/Klipper imports under `openace/`).
- `make test` passes under both Python 3.8 and the default interpreter with 0 failures, and every test file listed in the plan is present.
- The spec's section 1 contract list is covered, each row below by a coordinator-level test:

  | Contract item | Test |
  |---|---|
  | A head-sensor observation stops bounded ACE feeding and permits the next load phase only after heater readiness | `tests/coordinator/test_select.py::test_first_selection_loads_slot_via_sensor`, `test_heating_overlaps_with_load` |
  | Already-triggered sensor cannot identify a newly selected slot | `tests/coordinator/test_contracts.py::test_already_triggered_sensor_on_verified_empty_head_is_rejected` |
  | Stale/cross-session events cannot complete a later operation | `tests/coordinator/test_failures.py::test_stale_completion_from_previous_session_is_ignored_by_the_flow`, `test_stale_printer_session_sensor_event_does_not_complete_feed` |
  | Duplicate events cannot double-complete an operation | `tests/coordinator/test_contracts.py::test_duplicate_event_delivery_after_completion_is_harmless` |
  | Timeout leaves loaded state `unknown` | `tests/coordinator/test_failures.py::test_feed_bound_reached_before_sensor_is_failure` |
  | Disconnect leaves loaded state `unknown` and preserves reservations until a confirmed stop | `tests/coordinator/test_failures.py::test_disconnect_mid_feed_keeps_reservation_until_confirmed_stop` |
  | Cancellation interrupts loading and leaves loaded state `unknown` | `tests/coordinator/test_contracts.py::test_cancel_all_during_feed_fails_selection_and_stops_the_unit` |
  | Slot insertion updates inventory while idle, without an unsolicited load | `tests/coordinator/test_failures.py::test_insertion_updates_identity_but_never_loads` |
  | Slot insertion updates inventory while busy, without disturbing the running operation | `tests/coordinator/test_contracts.py::test_insertion_while_busy_updates_identity_without_disturbing_running_op` |
  | Slot removal retracts a stale identity from inventory (spec section 3) | `tests/coordinator/test_failures.py::test_slot_removal_clears_identity_and_lane_data_shows_empty` |
  | Sensor-guided capability strategy (`toolhead_sensor`) | `tests/coordinator/test_select.py::test_first_selection_loads_slot_via_sensor` |
  | Sensorless capability strategy (`sensorless_load_mm`), and its refusal when unconfigured | `tests/coordinator/test_contracts.py::test_sensorless_head_loads_with_length_only_evidence`, `test_sensorless_head_without_sensorless_load_mm_fails_at_feed` |
  | Unsupported feed-assist capability selects a safe fallback (no assist call) | `tests/coordinator/test_contracts.py::test_unsupported_assist_capability_never_issues_assist_on` |
  | A non-verified persisted-empty head is not fed into without reconciliation | `tests/coordinator/test_failures.py::test_persisted_empty_not_verified_is_not_fed_into` |
  | Reservations serialize a whole unit by default; `concurrent_slots=True` allows independent per-slot reservations | `tests/coordinator/test_reservations.py`, `tests/coordinator/test_contracts.py::test_concurrent_slots_allows_independent_slot_reservations` |
  | Printer action failures (`ACTION_FAILED`) fail the selection promptly at the right stage, not after the full timeout | `tests/coordinator/test_failures.py::test_failed_head_selection_reports_promptly_not_after_timeout`, `tests/coordinator/test_contracts.py::test_printer_action_failure_park_fails_selection_and_marks_head_unknown`, `test_printer_action_failure_finish_load_fails_selection_and_stops_the_unit` |
  | Parallel heating overlaps head selection/park, including when an old filament must first be unloaded | `tests/coordinator/test_select.py::test_heating_overlaps_with_load`, `test_unload_heat_starts_before_park_overlapping_selection` |

  Three related section-1 wiring invariants (rejecting a wiring change that would strand a loaded head,
  invalidate an active job map, or touch a busy head) live in the pure `openace/model/guards.py` helper
  and `tests/model/test_guards.py`; the phase-2 `OPENACE_WIRE`/`OPENACE_UNWIRE` commands must call it
  before committing an edit (see the guards module docstring).
- Both framings round-trip and reject corrupted frames; V2 refuses unknown methods.

## Environment setup

The gate needs two things: a Python 3.8 interpreter, and pytest installed
for it.

### Python 3.8 interpreter

The Makefile resolves `PY38` in this order:

1. `python3.8` on `PATH`.
2. `uv python find 3.8` — covers a uv-managed 3.8 install that isn't on
   `PATH` (e.g. `uv python install 3.8` puts it under
   `~/.local/share/uv/python/...`).
3. Neither is found: `make` fails with a message telling you to install
   3.8 via pyenv or `uv python install 3.8`.

### Test dependencies under 3.8

`pytest` isn't part of the standard library, so a bare 3.8 interpreter
can't run the suite. Create a dedicated venv once:

```bash
uv venv --python 3.8 .venv38
uv pip install --python .venv38/bin/python -e ".[test]"
```

`.venv38/` is gitignored. When it exists, `make test` runs the 3.8 leg
with `.venv38/bin/python -m pytest -q` (this is the interpreter that
actually has pytest installed); the `python3.8`/`uv python find 3.8`
resolution above is still used for `make lint` (`compileall`, which needs
no third-party packages) and as the fallback test interpreter if
`.venv38` hasn't been created.

### Default interpreter

The default-interpreter leg of `make test` uses `.venv/bin/python` (the
project's normal dev venv, created however you normally set up openACE,
e.g. `python -m venv .venv && .venv/bin/pip install -e ".[test]"`) when
present, falling back to a bare `python` on `PATH` otherwise.

## Running the gate

```bash
make lint
make test
```

`make lint` runs `python3.8 -m compileall -q openace tests` (or the
`uv python find 3.8` equivalent) and greps `openace/` for
`import serial` / `klippy`, failing if either is found — phase 1 core
must stay standalone.

`make test` runs the full suite under both the 3.8 test venv (or bare
3.8 interpreter) and the default interpreter; both must report 0
failures.
