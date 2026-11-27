# Track 2 — pause and RESUME as one transaction

**Status: draft (Claude), for Codex cross-review.** Vocabulary: [00-evidence.md](00-evidence.md).
Line numbers are committed HEAD (d7d451a). Host abbreviations: `oa` = klipper/extras/openace.py,
`lc` = openace_lifecycle.py.

## Goal

A tool-change failure in a print produces exactly one verified pause. RESUME then either completes
the interrupted work and continues the print, or stays paused with the reason shown. It never
loops, never silently does nothing, never continues without the tool the print needs, and never
loses a fault that arrived during recovery.

## Catalogue rows

P1, P2, P3, P4, P5 (boundary policy), P6, P8 (preserve semantics), P9, P12, P13, M11, M15, and D4
(internal error hold).

## The pause record (single source of truth)

One job-scoped record replaces today's separate `coordinator.paused`, `_pending_fault`,
`_interrupted_start` and `_fault_pause` (`_fault_pause` is written but never read):

```text
PauseRecord {
  job_identity, generation,
  required_tool,          # the tool the print needs next; never None while the print needs one
  last_good_tool,         # separate; only informational
  replay: None | Command(raw, completion) | RestartableMacro(name, raw, completion, refresh),
  faults: [FaultEntry(kind, generation, source, detail)],   # captured, not yet acknowledged
  terminal_state,         # 00 §4.4
  vendor_pause_coords: captured once at the first verified pause,
  created_by, reason, origin_error_id
}
```

- `required_tool` is set from the failed selection's target. A standalone `OPENACE_UNLOAD` during
  a pause never overwrites it (P4).
- `OPENACE_RECOVER CLEAR_PAUSE=1` keeps its present meaning ("pause cleared without retry"). It
  clears the retry of the *coordinator* swap, but `required_tool` survives, so RESUME still
  reselects it (P8).
- The record is in `get_status` in JSON-safe form, so the latch and the replay are visible (P12).
- Replay completion and post-replay coordinate refresh are explicit per-item states in the record
  above; completing an item never deletes the transaction. (amended: Codex review)

## Pausing: once, verified, never twice

1. **Single pause path.** The async fault path (`_assist_fault` → `_pause_print_for_fault`,
   `oa:2401-2431`) and the synchronous failure path (`_pause_print_after_failure`,
   `oa:1838-1865`) both call one `pause_once(record)`. It checks at *run time*, not at scheduling
   time, whether the print is paused or a pause is in flight. It runs the vendor PAUSE macro at
   most once per record. Ordinary recovery preserves its original resume coordinates; only a
   successfully restarted target macro may explicitly refresh them under its post-replay contract,
   never through a second PAUSE. (amended: Codex review)
2. **Failed async pause.** (amended: Codex review) The callback records the fault and requests
   native SD suspension without invoking a vendor macro or waiting for the G-code mutex. Verify
   the native suspension handshake, not just `is_paused`: a stopped reader or accepted
   `must_pause_work` request is evidence; the latter does not interrupt the current macro body.
   Use one non-blocking, generation-correlated retry of the native request on the next reactor
   turn. Check the handshake immediately after each request; do not wait for the current macro to
   return. The retry/verification callback is armed independently of the file's commands. No callback raises an exception expecting virtual_sdcard to catch it.

   If the handshake is still absent immediately after that retry (or the native suspension API is
   unavailable), call Klipper's
   `printer.invoke_shutdown(reason)` from the reactor context, once for that escalation generation.
   This is the explicit rule-2 **unpausable-machine** fallback, not the ordinary filament-fault
   response. It requires no G-code dispatch, next openACE command, mutex acquisition or cooperative
   vendor macro. Log/status must state that suspension failed and why shutdown was invoked. If
   already shut down, do not attempt another pause or move. Device stop obligations remain; do not
   delay this fallback while waiting for serial acknowledgements.

   Confirmed native suspension instead retains the normal typed latch/checkpoint boundary policy
   for the current macro. A vendor park failure alone, when the reader is safely suspended, is a
   repair hold rather than proof that the machine is unpausable. Test the actual installed Klipper
   native API and the reactor timing contract before deployment; no new global G1 wrapper.
3. **The last_error label.** It records the actual origin (selection stage, unit fault,
   internal), not "buffer assist" for everything (P12).

## RESUME transaction

RESUME runs only if the print is paused and no RESUME is already running. Otherwise it is a no-op
with a message (M11). Steps, in order. Any step that fails leaves the print paused, with the record
updated and the reason shown:

1. **Snapshot** `generation = record.generation` and the fault entries to acknowledge.
2. **Reconnect** the units the print *depends on*: units feeding `required_tool` or any tool still
   mapped for the job, plus units holding a stop obligation or sharing a merger with them. Other
   disconnected units do not block. Obligations on the old driver are preserved before any driver
   replacement, on every reconnect path (P9, P10; with track 4).
3. **Recover:** confirm stops, verify printer motion stopped, and evaluate head evidence (track 1
   I7). RECOVER reports which invariants it established. Positions become `historical` (00 §3).
4. **Acknowledge faults:** clear exactly the fault entries captured in step 1 that recovery
   resolved. A fault with a newer generation that arrived during steps 2–3 survives and stops the
   transaction (P1).
5. **Replay or reselect, once:**
   - `replay = Command(raw)` (a refused `T`, `M104/M109` line) runs through the normal selection
     or heater path. Mark only that item complete after an explicit successful outcome; a handler
     returning normally after another pause is not success. Retain the transaction. (amended: Codex review)
   - `replay = RestartableMacro` runs only on a target that declares it restartable (today ZR
     `START_PRINT`). Otherwise stay paused: "this macro cannot be restarted on this printer".
     After successful replay, invoke its declared `after_start_replay` coordinate refresh. If refresh
     fails, preserve replay-complete and retry only refresh on the next RESUME; never purge again
     merely to refresh PAUSE state. (amended: Codex review)
   - No replay: reselect `required_tool` (one attempt set; tracks 3–6 decide what that attempt may
     do).
6. **Verify completion:** (amended: Codex review) both the replay obligation, if any, **and** the
   required-tool obligation must be fulfilled. A successful M104/M109 replay is not evidence of a
   loaded required tool. Reconcile/reselect that destination as needed through the normal operation
   path; do not double-select when replay already established it. Require current head/provenance
   evidence and no unresolved blocking condition. Check the fault/job generation after every yield.
7. **Vendor RESUME:** (amended: Codex review) use original pause coordinates for ordinary recovery,
   or the successfully refreshed coordinates from the target's restartable-macro contract. Keep the
   transaction until the resume handoff succeeds and generation checks pass. A fault during handoff
   survives and requests suspension through the same pause path; no unconditional final clear.
   Only then close the record and its resolved error generations. A successful replay followed by a
   failed handoff remains completed work; another RESUME does not replay it unnecessarily.

The power-loss case (P3): an unestablished job's replay record carries `job_identity = unestablished`.
`OPENACE_JOB_MAP` *adopts* it into the mapped job instead of it being dropped as "another job".

## Internal error hold (D4, consensus)

1. At a supported boundary, a non-typed exception during a tool change: capture the traceback,
   suspend the file, unwind the unsafe remainder of a protected macro. The record then gets
   an `INTERNAL_ERROR_HOLD` blocking flag and error id alongside the physical position/stop state.
   It never conceals a STOP_UNCONFIRMED flag. (amended: Codex review)
2. A cleanup path that tolerates incomplete bookkeeping confirms stops and reconciles resources.
   No filament treatment is started.
3. RECOVER reports what it established.
4. RESUME re-attempts **once**, only if operation/resource integrity, source evidence and a safe
   restart boundary are established. Otherwise it stays paused with a precise repair or restart
   instruction.
5. Klipper shutdown and safety errors propagate. An unprotected macro, or a failed suspension,
   keeps the fail-closed fallback. An arbitrary `command_error` is never classed as "not
   safety-related" merely because Klipper has not shut down yet.

## Macro boundaries (P5)

- A declaration permits a known unwind and restart contract. It does not make an arbitrary macro
  restartable.
- Targets declare their tool-changing macros with a boundary contract: restartable, or
  unwind-only.
- At startup, openACE warns about any macro containing a literal `T<n>` or `OPENACE_SELECT` that has
  no declaration. This is best effort; dynamic construction cannot be scanned.
- The existing `UNWIND_UNPROTECTED` fail-closed path stays until a supported boundary can safely
  suspend and resume that macro. Blocking in place under the G-code mutex is rejected.

## Routed heater commands (P13)

A routing failure in `M104/M109 T=` from a file line goes through the refusal policy
(`PAUSE_AND_RETURN` plus a `Command` replay), not a raw G-code error (`openace_heater.py:162, 173`).

## Standalone (no print)

There is no vendor PAUSE or RESUME. The same record exists with `job_identity = standalone`.
Re-issuing the command, or the standalone continuation command defined in track 4, runs steps 2–6.

## Fault-during-recovery tests

- **P1:** a latch between file commands, then RESUME; RESUME succeeds after recovery. A new fault
  injected during step 3 survives and keeps the print paused.
- **P2:** a refused `T1` is replayed successfully by RESUME and the record clears; vendor RESUME
  runs once. The replayed `T1` failing leaves the print paused with the record kept.
- **P3:** power-loss resume, `OPENACE_JOB_MAP`, RESUME; the swallowed `T` executes.
- **P4:** `OPENACE_UNLOAD` fails during a pause; RESUME reloads `required_tool`.
- **P6:** two concurrent pause requests run the vendor PAUSE once; the saved coordinates are
  unchanged.
- **M11:** a RESUME while printing is a no-op; a second RESUME during a running one is a no-op.
- **M15:** a failing async pause invokes the shutdown fallback once after its single next-reactor-turn
  retry even when the file contains only native G1 commands, or the current vendor macro yields
  without any openACE checkpoint. The callback never blocks on the G-code mutex. A successful
  native handshake or a vendor-park-only failure does not trigger this fallback. Stale timers do
  not shut down a later job. (amended: Codex review)
- **Replay conjunction:** M104 replay succeeds with the required head empty: vendor RESUME cannot
  run until the required load is established. A new fault during final validation/handoff survives.
  (amended: Codex review)
- **Restart refresh:** replayed START_PRINT completes, refresh fails, next RESUME retries refresh
  only; saved restore coordinates are the target's refreshed ones, not the original pre-start
  position. Ordinary replay leaves original pause coordinates unchanged. (amended: Codex review)
- **P9:** a disconnected unused unit does not block; a disconnected unit sharing the merger does.
- **P8:** CLEAR_PAUSE, then RESUME; `required_tool` is reselected, not the previous tool.
- **D4:** an exception injected after motion submission but before phase recording ends in
  `INTERNAL_ERROR_HOLD`; RESUME refuses until integrity is established.
- **Every step:** operator abort and disconnect injected during each yielding step.

## Does not do

It does not decide what a reselect attempt may do physically (tracks 3, 5, 6), and it does not
change the stop engine.
