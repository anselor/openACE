# RB-14: a failed swap inside START_PRINT holds in place and retries on Resume (2026-12-02)

Status: **implemented on `wip/rb14`** (57255cc, then the code-review fixes; see section 9 for where the
build differs from the text). Base:
`wip/dry01-impl` at c9ca5de. Line references are to that commit unless a WM+ path is given.
`K/` means the installed firmware's Klipper in the WM+ repo,
`analysis/fw_1.1.13_payload/root/home/t13dp/klipper/klippy/`.

Revision 2 (same day) takes in the owner's answers (section 8) and an independent review of
9aaeb1e. That review found one blocker: the stock screen's Stop is Klipper's vendor `quick_stop`
endpoint, which would wedge a hold (section 3.10). It also found eight should-fix items, which are
handled in sections 3.2 to 3.10 and in 5 and 6.

Owner direction (2026-11-28): "We should not unlock motors as soon as there's any minor pause".
Tracker: RB-14 "A failed swap inside START_PRINT retries in place"; it also closes the R0-04 hand test
"Blocked first load during START_PRINT: Resume does not re-home or re-mesh".

This design reverses one decision. `docs/design/2026-11-28-no-lost-prints.md`, section "Rejected:
holding inside the command until Resume", rejected exactly this because the G-code mutex would block
every front end's Resume. Section 4 explains why that objection can now be met: openACE already
routes Pause and Stop around the mutex (UX-07, the WM+ Stop contract), and the installed Klipper and
Moonraker sources show where Resume and Cancel enter.

## 1. Problem

The sliced file's start line calls WM+'s `START_PRINT`. On the ZR-Ultra that macro clears saved
context and the live mesh, homes (`G28`), heats the bed, meshes, saves the mesh, and only then
selects the first tool (`T{INITIAL_TOOL}`, WM+ `config/live/macros.cfg`, START_PRINT body around the
`T{INITIAL_TOOL}` after `SAVE_VARIABLE VARIABLE=box_modify_t0`). After that it heats, purges at the
plate's left edge and commits the print context.

When that first load fails (a blocked path, an empty slot, the ACE dropping, or a person pressing
Pause), openACE cannot just pause and return, because the rest of START_PRINT would then heat and
purge with no filament. So today the failure unwinds the macro, the print pauses, and RESUME re-runs
the whole of START_PRINT: clear, home, heat the bed, mesh again. That takes about two and a half
minutes (measured 2026-09-23). It also looks alarming: the head drops onto the plate and re-probes
for a fault that was only in the filament path. WM+ has confirmed that no entry point skips homing
and meshing. The stage-continuation patch reviewed on 2026-11-28 (WM+ outbox
`20261128-124359-startup-replay-review.md`) is not in WM+ `main`: `config/live/macros.cfg` contains
no `OPENACE_REPLAY` handling.

The goal is to hold inside the failed swap, show the pause, retry when the person presses Resume,
and then let START_PRINT carry on from the line after the swap. The steppers stay locked, the bed
stays hot for the whole hold, the nozzles follow a stated timeout, and nothing is homed or meshed twice.

## 2. Current behaviour (c9ca5de)

### 2.1 How a swap runs from G-code

- `T<n>` is an openACE command: `_make_T` (`klipper/extras/openace.py:3758`) calls
  `_select(gcmd, n, stream=True)` (`openace.py:3776`). That calls `self.routing.select(tool, d)`,
  which reaches the coordinator (`openace/coordinator/select.py`). The coordinator owns the retry
  ladder from the feed-retry rule, and the whole selection runs synchronously while the command
  holds Klipper's G-code mutex.
- The coordinator waits by pumping the reactor: `ReactorBridge.pump` calls
  `reactor.pause(now + tick)` (`klipper/extras/openace_runtime.py:77-79`, docstring lines 8-13). This
  is how Klipper's own `M109` waits.
- A failed outcome goes to `_pause_print_after_failure` (`openace.py:3886-3916` calls it, the
  definition is at `openace.py:3945`). That records the pause and retains a `PauseRecord` whose
  `required_tool` is this tool (R0-02, `openace.py:3964-3971`). Then:
  - **Inside a start boundary** (`openace.py:3984-3991`) it raises `SelectionInterrupted`, which
    unwinds the rest of START_PRINT.
  - **Otherwise** (a bare `T<n>` line in the file) it calls `_verified_pause` (`openace.py:4489`),
    which runs Klipper's native pause and then the vendor `PAUSE` park. It then returns, and RESUME
    retries the selection before the file continues.
- A fault that arrives asynchronously, such as a unit dropping or an assist fault, is latched
  (`_latch_fault`). It also requests native SD suspension (`openace/binding/suspension.py:36-75`) and
  arms a deferred formal PAUSE that re-arms every 0.1 s while the mutex is held
  (`_assist_fault`, `openace.py:4987`, inner `pause()` at `openace.py:5025`). The next synchronous
  `_checkpoint` (`openace.py:4133`) turns it into a `_refuse` (`openace.py:4252`). Inside a boundary,
  `decide()` (`openace/binding/refusal.py:54`) returns UNWIND, which raises the same
  `SelectionInterrupted`.

### 2.2 The START_PRINT boundary

- The ZR-Ultra target declares `VENDOR_START_MACROS = ("START_PRINT",)` and
  `START_MACRO_RESTARTABLE = True` (`klipper/extras/openace_adapter_zr_ultra.py:41-55`). The U1 target
  declares none (`openace_adapter_u1.py:27-28`).
- `_install_start_macro_boundaries` (`openace.py:4778`) re-registers START_PRINT behind
  `_make_start_macro_wrapper(kind="start")` (`openace.py:4671`). That wrapper:
  - runs an entry checkpoint (`openace.py:4690`) and an exit checkpoint (`openace.py:4693`);
  - catches `SelectionInterrupted` (`openace.py:4695`), re-raising if it is a nested boundary;
  - records the replay with `_record_for_replay(macro="START_PRINT")`;
  - pauses with `_verified_pause` (native pause first, then the vendor `PAUSE` park);
  - prints "...will be re-run from the start." (`openace.py:4762-4765`);
  - returns normally, so virtual_sdcard sees no error.
- RESUME runs `ResumeTransaction.run` (`openace/binding/resume.py:521`), which reaches
  `_replay_interrupted_start` (`openace.py:4787`). That re-runs `START_PRINT <original params>
  OPENACE_REPLAY=1` whole (`openace.py:4877-4884`), then calls the target's `after_start_replay`
  (`openace_printer_zr_ultra.py:292`) and recaptures the resume state. WM+ ignores
  `OPENACE_REPLAY`, so the re-run homes and meshes again.
- A routed `M109`/`M190` inside START_PRINT is a nested "heater" boundary. It re-raises with
  `exc.declared` so that the outer START_PRINT boundary replays the whole macro
  (`openace.py:4698-4709`, `openace_heater.py:345-352`).

### 2.3 What the rest of the printer is doing meanwhile

- **G-code mutex.** The SD reader dispatches each file line through `gcode.run_script`. It holds the
  mutex for the whole START_PRINT line and waits while someone else holds it. This was checked in
  the installed WM 1.1.13 `virtual_sdcard.py` (WM+
  `analysis/validation/2026-11-07-pause-audit/virtual_sdcard.py:307-349`).
- **Front-end commands.** These all go through `run_script`, which waits on the same mutex:
  - Moonraker's `printer.print.pause/resume/cancel` call the Klipper endpoints
    `pause_resume/pause|resume|cancel`. Checked in the installed Moonraker
    `klippy_apis.py:152-174`.
  - Those endpoints call `run_script("PAUSE"|"RESUME"|"CANCEL_PRINT")` (installed
    `pause_resume.py:27-40`).
  - Console text and the vendor screen client use `gcode/script` → `run_script(script)` (installed
    `webhooks.py:461-470`). WM+'s screen shim sends its Resume as the text `RESUME`
    (WM+ `client-preload/openace-compat/wmp_openace_compat.c:201-210`).

  So during START_PRINT every Pause, Resume and Cancel from any front end waits until START_PRINT
  returns.
- **Endpoints that skip the mutex.** Webhook endpoint callbacks run on the reactor and do not take
  the mutex. openACE already uses this: `openace/abort` (`openace.py:4933-4971`) and the scoped stop
  `stop_operation(id, reason, intent)` (`openace.py:5307`). UX-07 Pause relies on it.
- **How a print is stopped today. Not an established contract.**
  - The stock screen's Stop calls the vendor endpoint `quick_stop` (`K/webhooks.py:315`, handler
    `:379-397`). If `print_stats` reads `printing` or `paused`, it calls
    `pause_resume.send_cancel_command()`. That runs `v_sd.do_cancel()`, which closes the file, marks
    it cancelled and clears `is_paused`. If `idle_timeout` reads `Printing`, it also sets
    `printer.quick_stop_flag`.
  - While that flag is set, `_process_commands` drops every G-code line (`K/gcode.py:191-194`).
    The flag clears only on an `idle_timeout` ready or idle event (`K/webhooks.py:400-405`).
  - WM+ `main` has no managed Stop route. Its 2026-11-28 mail says its Stop sends `CANCEL_PRINT`.
    "`openace/abort` by id first, then `CANCEL_PRINT`" was only proposed (WM+ outbox
    `20261128-014533-in-flight-print-stop-contract.md`) and was never agreed or shipped.
- **Webhook errors.** An exception other than `command_error` out of any endpoint callback makes
  Klipper call `invoke_shutdown` (`K/webhooks.py:255-264`).
- **State while START_PRINT runs.** `print_stats.state` is `printing` and `pause_resume.is_paused` is
  false. After the boundary's own pause both become paused, and a queued Pause then answers "Print
  already paused".

## 3. Proposed design

### 3.1 Overview

When the outermost boundary is a target-declared start macro whose policy is **hold**, a filament
failure that would unwind it is caught **inside the openACE command that failed**, before any vendor
macro line is abandoned and before that command's progress operation is closed. That command then:

1. **Enters a hold.** It shows the pause, keeps the mutex, does no motion of its own, and never
   releases the steppers.
2. **Waits on the reactor** for one of:
   - Resume;
   - Cancel or Stop;
   - an outside stop it did not see coming (section 3.10);
   - Klipper shutting down.
3. **On Resume:** runs openACE's ordinary filament recovery, re-heats the nozzles if the hold turned
   them off, then runs the same attempt again under the same operation id.
   - If the retry succeeds, the command returns and START_PRINT continues with its next line.
   - If the retry fails, it holds again. Every press does the next sensible thing, and nothing
     restarts.
4. **On Cancel or Stop:** leaves the hold along a defined path (section 3.10) that ends the print
   with heaters and motors in a stated state.

The person sees a paused print with Resume and Stop. Nothing is homed or meshed again.

### 3.2 Where the hold sits

The raise sites do not change: `_pause_print_after_failure`, `_refuse` and `_checkpoint` keep
raising `SelectionInterrupted` inside a start boundary. The catch goes where the interruption is
still inside openACE code:

| Catch point | Unit that is retried |
|---|---|
| **inside `_select`** (`openace.py:3801-3810`): around `_select_impl`, before `_progress_result` closes the operation and before the `finally` puts back `_selection_pause_evidence` | `_select_impl` for the same tool. R0-02: it is the failed selection's tool, never one typed while held. |
| the heater boundary wrapper (`kind="heater"`, a routed `M109`/`M190` nested in START_PRINT) | that heat wait, re-run whole ("heat/wait is repeatable readiness", `openace.py:4812-4813`) |
| the START_PRINT boundary's **exit** checkpoint (`openace.py:4693`) | **as built, not a hold**: the macro has finished, so the latched fault is consumed as an ordinary between-lines pause recorded against the print's tool (`T<n>`); Resume re-selects that tool and the file continues. Recording START_PRINT there (today) would re-home on Resume. |

**Why inside `_select` and not in `_make_T`** (review S1):
- By the time the exception reaches `_make_T` (`openace.py:3758-3760`), `_select` has already closed
  the progress operation (`openace.py:3803-3804`). A Stop aimed at that operation would then find
  nothing open.
- It has also put back the outer `_selection_pause_evidence` (`openace.py:3809-3810`), so the first
  attempt's evidence would be gone.

Catching around `_select_impl` keeps both. The hold loop is therefore:

    begin progress(op_id)                       # once, as today
    loop:
        try: ok = _select_impl(...)             # same op_id, same captured evidence
        except SelectionInterrupted (hold-eligible): hold(op_id); on resume -> loop
        else: break
    _progress_result(...)                       # once, at the real end
    finally: restore evidence                   # once

**One operation id for the whole hold.** A retry does **not** call `progress.begin` again. The
operation that started the first attempt stays open through every hold and retry, with
`held: true/false` and its `stage` updated. That one id is what a Stop by id targets, from the first
attempt to the end. The heater boundary and the exit checkpoint have no selection operation, so they
open one hold operation of kind `"hold"` with its own id.

The **entry** checkpoint (`openace.py:4690`) keeps today's pause-and-replay. Nothing has run at that
point, so replaying the macro repeats nothing.

The hold is entered only when all of these hold:
- the outermost `_start_boundary` is `kind == "start"` and the target's policy for it is `hold`;
- the command came from that macro inside the file (`command_from_file()`);
- no unprotected macro is running between the boundary and the command (the same test as
  `openace.py:4722`);
- Klipper is not shut down, and `printer.quick_stop_flag` is not set.

Otherwise the interruption propagates exactly as today. Between the raise and the catch there is
only openACE code: the selection's own helper macros (`_CHECK_CHANGE_TOOL`, ...) have already turned
their failure into `outcome.ok == False`.

### 3.3 Entering the hold: the hold owns the pause flags

**Records.** The hold takes ownership of the `PauseRecord` that the failure path retained. Its
`required_tool` is the failed tool (R0-02). The hold creates no replay record.

**Pause flags** (review S2). The hold, not Klipper's pause machinery, owns these for its whole life:
- `pause_resume.is_paused`
- `pause_resume.pause_command_sent`
- `pause_resume.sd_paused`
- `virtual_sdcard.must_pause_work`
- `print_stats` paused or printing

On entry:
1. It records the current values. A fault latched before the failure may already have set the
   native suspension: `must_pause_work`, `sd_paused` and `pause_command_sent`
   (`suspension.py:57-64`).
2. It sets `is_paused = True` and calls `print_stats.note_pause()` (`K/extras/print_stats.py:41`).
   Every front end then shows a pause, a queued `PAUSE` answers "already paused", and the restart
   guard sees `paused`.
3. It leaves `must_pause_work` as it found it. The reader is the greenlet that is holding, so the
   flag has no effect until the line returns.
4. It does **not** run the vendor `PAUSE` macro. Its `SAVE_GCODE_STATE NAME=PAUSE`, `M25` and park
   belong to a pause between file lines, and the vendor `RESUME` that would undo them restarts the
   reader.

**`NativeSuspension` is told a hold is active.** While a hold is active, `request()` does not touch
`pause_resume` or virtual_sdcard. Today `_send` would clear `is_paused` as stale
(`suspension.py:51-56`) and then set `must_pause_work`. Instead it only logs the request: the
fault itself is latched as usual and the retry's first checkpoint consumes it (3.6).

**The native suspension is one unit** (R2-3). `must_pause_work`, `sd_paused` and
`pause_command_sent` are set together (`suspension.py:57-64`) and must be cleared together
(`openace.py:4575-4579`). A suspension ticket carries no fault identity (`suspension.py:80-84`), so
the hold never tries to work out "whose" suspension it is. Instead it applies one rule: **before
every retry, and on every exit path before the boundary pauses, it clears all three plus
`is_paused` and cancels the ticket.** No "suspension owed" debt is kept.

**What the person sees.** The hold publishes itself (section 3.7) and prints one console line in
plain words, for example:
"openace: Slot A1 did not reach Head 2 at start-up. Print paused; the printer stays homed and the
bed stays hot. Fix the path and press Resume to load again."
For a person's Pause (UX-07) the line is "Paused during a filament change at start-up. Press Resume
to finish the change and continue."

Feed assist is already off, because the failed selection stopped it.

### 3.4 Waiting: the reactor stays responsive (question 1)

The hold loops on `eventtime = reactor.pause(eventtime + 0.25)`. On every tick it checks, in order:
1. Klipper shutdown;
2. an outside stop: `print_stats.state` terminal (`cancelled`, `error`, `complete`, `standby`),
   `virtual_sdcard.current_file is None`, or `printer.quick_stop_flag` set (section 3.10);
3. its release state (3.5);
4. its nozzle timer (3.9).

This is the same mechanism openACE and Klipper already use while a command holds the mutex:
- the coordinator pump (`openace_runtime.py:77-79`);
- openACE's checked temperature wait (`openace_printer_base.py:341-354`);
- Klipper's `M109`.

Today every swap holds the mutex for 25 to 163 s (measured for UX-07). While it does, status,
Moonraker queries, the screen's status reads, the camera and `openace/abort` all keep working.
While held:
- timers, MCU traffic, heater control and `verify_heater` run normally;
- webhooks are served;
- G-code from anyone else waits, as it does during any swap today, except as section 3.5 says.

**Masking** (review S3). While a lent command (3.8) runs, openACE masks only its **own** view:
`command_from_file()`/`_cmd_from_sd()` read false and `_start_boundary` reads `None`. It never
touches `virtual_sdcard.cmd_from_sd`.
- That flag must stay true for the whole line. `do_pause` and `do_cancel` wait in a 1 ms loop until
  `cmd_from_sd` is true or the reader stops (`K/extras/virtual_sdcard.py:114-118`). Clearing it
  would make them spin for the whole hold.
- It would also send `suspension.py:57-66` down the wrong branch.

### 3.5 Release: how Resume and Cancel reach a hold that holds the mutex (question 2)

**Hold states:**

- **`holding`**:
  - Resume moves it to `resuming`.
  - Cancel or Stop moves it to `stopping`.
- **`resuming`**: from the accepted Resume until the retry's selection has actually started. This
  window is the nozzle re-heat (only if the timer turned the nozzles off) plus any unit reconnect
  (up to `REOPEN_DEADLINE_S`, 15 s, `openace_runtime.py:44`). The bed is not part of it.
  - A second Resume is a no-op: "already resuming".
  - Cancel or Stop is still accepted. It moves to `stopping` at the next check of the reconnect or
    heat wait, and the retry is not started.
- **`retrying`**: the selection is running. Cancel or Stop is passed to the running operation as
  the ordinary scoped stop (`stop_operation`/`abort_operation`), with the release recorded as a stop
  (review S5).
  - When the selection returns failed, the hold goes to `stopping`, not back to `holding`.
  - When it returns ok, the stop wins anyway and the hold goes to `stopping`. The person asked to
    stop, and the print has not reached its body.
- **`stopping`**: section 3.10.
- **`ended`**.

**Release entries.** Every entry runs on the reactor, never raises (see S4 below) and answers at
once, except where the table says otherwise.

| Entry | Used by | During a hold |
|---|---|---|
| `openace/hold` `{"id", "action": "resume" \| "cancel" \| "run"}` (new) | WM+ (the explicit contract) | resume or cancel as above, only if `id` is the current hold's operation id (a delayed tap must not release a later hold). `run`: section 3.8. |
| `openace/abort` with no intent, or `intent: "stop"` (existing) | a managed Stop | with no id, or with the hold's operation id: cancel |
| `openace/abort` with `intent: "pause"` (existing, UX-07) | WM+ Pause | **no-op**: `{"aborting": false, "reason": "already paused at start-up"}`. It must never release as cancel, because cancel ends in the boundary's replay, which re-homes (review S6). |
| `quick_stop` (vendor endpoint, wrapped) | the stock screen's Stop | stop, section 3.10 |
| `pause_resume/resume` (wrapped) | Moonraker `printer.print.resume`, so Fluidd and Mainsail buttons | resume; the stock `RESUME` is **not** queued |
| `pause_resume/cancel` (wrapped) | Moonraker `printer.print.cancel` | cancel, then the original callback runs. That callback's `run_script("CANCEL_PRINT")` blocks inside the request until the boundary has paused and parked and `CANCEL_PRINT` has finished (N4). Moonraker's 20 s request timeout may report an error to the client while that still completes. |
| `pause_resume/pause` (wrapped) | Moonraker pause | answered "already paused (held at start-up)"; nothing queued |
| `gcode/script` whose whole text is exactly `RESUME` or `M24` (one line, no parameters other than VELOCITY) | consoles, and the vendor screen shim (`send_text("RESUME")`) | resume; answered without queueing |
| `gcode/script` whose whole text is exactly `CANCEL_PRINT` | consoles, screen | cancel, then passes through (queues) |
| `gcode/script`, any other text | everyone | unchanged: waits behind the hold. No lending through `gcode/script` (S4). |
| raw serial pty input | rare | unchanged: waits. Documented limitation (owner question 7). |

**Wrapping.** The installed Klipper keeps endpoint callbacks in `WebHooks._endpoints`
(`K/webhooks.py:310-323`), and `register_endpoint` refuses a path that already exists. openACE
replaces the five entries listed (`quick_stop`, `pause_resume/pause|resume|cancel`, `gcode/script`)
with wrappers that call the original whenever no hold is active.

**Wrapper contract** (review S4): every wrapper body runs inside `try/except Exception`. On any
openACE-side error it logs once and **falls through to the original callback** unchanged. The only
exception that may leave a wrapper is a `command_error` raised by the original callback itself.
Anything else would make Klipper call `invoke_shutdown` (`K/webhooks.py:258-264`), which kills the
print. If `_endpoints` is missing, nothing is wrapped: one log line, and `openace/hold` and
`openace/abort` still work.

**What PAUSE and RESUME do while START_PRINT is executing (question 2, in full):**

- **Before any hold** (homing, meshing, or a swap still running): `print_stats` reads `printing`,
  `is_paused` is false, and `idle_timeout` reads `Printing`.
  - A stock `PAUSE` queues and takes effect after START_PRINT returns. The owner accepted this for
    R0 (question 6).
  - The WM+ Pause button, during START_PRINT's first load, should use the UX-07 scoped stop
    (`intent: "pause"`), which now ends in a hold (W3).
  - A stray `RESUME` queues and, once START_PRINT has returned, gets "print is not paused; RESUME did
    nothing" (`resume.py:528-531`). openACE's RESUME wrapper is outermost, so the vendor RESUME never
    runs.
- **During a hold:** `print_stats` reads `paused`, `is_paused` is true, and `idle_timeout` still
  reads `Printing` (3.9). Resume and Cancel from the entries above act without queueing; anything
  else queues.
- **After a successful retry:** the hold puts the flags back (3.6) **before** returning. A RESUME
  that queued anyway (raw serial) then finds the print not paused and does nothing.

### 3.6 Resume: what runs, in order

1. `holding` → `resuming`; `openace_ui.job.resuming = "filament"`.
2. **Filament recovery**, the same steps that begin `_prepare_resume` (`openace.py:5850`):
   - reconnect a dropped unit, with the auto-reopen deadline;
   - reconcile stop and assist obligations and the relevant head.
   - settle the faults this recovery resolved (for example, the unit is back), so they are not
     consumed again by the retry's first checkpoint. One Resume press is enough after a replug
     (R2-7).

   The printer half (vendor RESUME, restore of coordinates, SD restart) does not run. **As built**,
   `_prepare_resume` is not split (it is shared with branches in flight); `_hold_recover` carries the
   same filament steps and the same guards: no-current-driver, auto-reopen deadline, reconnect,
   `routing.refresh`, `coordinator.recover` for the held head, job generation, fault sequence and
   record identity unchanged during recovery, unresolved `RETRY_NEVER` faults, and the latched fault
   settled only when it is the one captured at the start.
3. **Heat** (3.9): if the nozzle timer turned extruders off, restore them and wait with the checked
   wait. The bed was never lowered.
4. **Flags back to "printing"** (review S2a, S2c):
   - `print_stats.note_start()`. There is no `note_resume` in Klipper; `note_start` is what native
     resume uses, and it adds the paused time to `prev_pause_duration` (`K/extras/print_stats.py:27-40`).
   - `is_paused = False`.
   - `pause_command_sent`, `sd_paused` and `must_pause_work` are all cleared, as one unit
     (R2-3).
   - `NativeSuspension`'s ticket is cancelled.
   - A fault still pending is not lost by this: `_select_impl` begins with `_checkpoint`
     (`openace.py:3829`), which consumes it and raises, and the loop re-holds.

   So during the retry `_resume_is_paused()` (`openace.py:5491-5497`) is false. The retry runs
   inside the same `_select` call, so it also reuses the evidence captured at `openace.py:3779` for
   the first attempt. It is then the same selection path as the first attempt, not a "selection
   while paused".
5. `resuming` → `retrying`: run `_select_impl` again under the same op id.
6. **Retry ok, no fault latched since step 4** (`_pending_fault is None`, `_fault_sequence`
   unchanged):
   - retire the `PauseRecord`;
   - make the deferred formal PAUSE timer from `_assist_fault` (`openace.py:5025`) stand down. Its
     owner check fails once the record is retired; a test proves it.
   - close the progress op ok;
   - return. START_PRINT continues.
7. **Retry failed, or a fault latched during it:** re-enter the hold (3.3) with the new reason.
   - A fault latched during the retry also requests a native suspension. That is harmless while
     the hold has the line, and the next retry or exit path clears it as a unit.
   - The retry's own checkpoint consumes a fault latched during the retry and raises, so the loop
     re-holds; it is not lost.

There is no retry cap, and no hold ever cancels the print by itself.

### 3.7 What the screen and front ends see

- `print_stats.state = "paused"` and `pause_resume.is_paused = true`, for every front end.
- **`openace_ui.job.hold`.** It must be JSON only, because a non-JSON value in status shuts Klipper
  down.

      {"id": <operation id>, "state": "holding"|"resuming"|"retrying"|"stopping",
       "since": <float seconds, finite>, "macro": "START_PRINT", "tool": 1,
       "head": "Head 2", "source": "A1", "reason": <attention.message>,
       "nozzle_off_at": <float or null>, "actions": ["resume", "cancel", "run"]}

  Times are finite numbers or `null`, never `reactor.NEVER` or `inf` (N1).
- `attention` keeps today's codes (`feed_failed`, `unit_disconnected`, `operation_failed` with the
  UX-07 pause wording), with `resume: true`.
- A feature flag `start_hold` is listed in `openace_ui.features`, so WM+ can tell a build that holds
  from one that replays. As built it is appended where the UI content is assembled in
  `openace.py`, not in `FEATURES` in `ui_status.py`, to keep that shared file untouched while other
  branches change it; move it there when they land.
- `openace_progress.operation` for the held selection stays open (`result: null`) with
  `held: true`, and keeps one id through every retry (3.2). A Stop by id (`openace/abort` with that
  id) therefore always targets the live operation. This is a progress-contract change (W2).

### 3.8 What a person can do at the printer during the hold

The person usually has to act at the head or the ACE: free a jam, refill a slot, nudge filament.
Klipper G-code queues behind the hold, so the hold **lends** its mutex, one command at a time:

- **Only through a structured request:** `openace/hold {"id", "action": "run", "command":
  "<NAME>", "params": {...}}` (review S4). openACE builds the line from an allowlist of command
  names and validated parameters. It never parses free text from `gcode/script`.
- **Allowlist** (owner question 3, as proposed):
  - `OPENACE_JOG` on the held head (RB-15: the screen's Extrude and Retract);
  - `SET_HEATER_TEMPERATURE` for a physical heater;
  - openACE's slot and editor commands that do not move filament;
  - `OPENACE_RECOVER`.
- **Refused**, with "held at start-up: press Resume or Stop": everything else, including `T<n>`,
  `OPENACE_SELECT`, `M84`/`M18`, `G28` and vendor macros. A selection typed while held therefore
  cannot change the tool that Resume establishes (R0-02).
- **How it runs (as built):** the `openace/hold` callback runs the line itself with
  `run_script_from_command` while the holding greenlet is parked in its wait, flagged `lending` so
  the hold loop does nothing until it returns. Nothing on the allowlist reaches `_select` or the file,
  and the hold never matches while lending. The masking in 3.4 applies. Errors are returned to the
  requester as `error`, and the hold continues.
- **A Resume or Cancel that arrives while a lent command is running** is recorded at once and acted
  on as soon as that command returns (N2).
- If `quick_stop_flag` is set, the hold stops lending: lines would be dropped silently.

### 3.9 Timeouts, heat and motors (question 4)

**`idle_timeout` never fires during a hold** (review S8). `K/extras/idle_timeout.py` is in the
installed firmware. Its transition out of `Printing` to `Ready` returns early while the G-code mutex
is held (`K/extras/idle_timeout.py:88`), and only `Ready` can time out to `Idle`. So during a hold
`idle_timeout.state` stays `Printing` for as long as the hold lasts. The consequences:

- **Motors stay locked.** Nothing in the hold sends `M84`. `idle_timeout` cannot reach `Idle`.
  `M84`/`M18` from any front end queue behind the hold and are refused if lent. The 2026-11-28
  report of the motors unlocking has no known cause (owner, question 5), so hardware test H2
  watches the steppers through a long hold, and W6 stays open.
- **Heat would stay on for ever.** WM+'s `idle_timeout` body (extruders off after 600 s, WM+
  `config/live/printer.cfg:486-497`) can never run during a hold. **openACE therefore owns the
  nozzle policy:**
  - **Nozzles:** unchanged for the printer's own idle timeout (owner default, question 2). The
    timer's length is **read from the `idle_timeout` object** (`idle_timeout.idle_timeout`, 600 s on
    the ZR-Ultra, WM+ `config/live/printer.cfg:487`). openACE runs the timer, because Klipper's
    cannot run during a hold. It is not config a person writes. The value is read **when the hold
    starts** and logged, because `SET_IDLE_TIMEOUT` can change it at runtime (WM+ macros only reset
    it to the config value, `config/live/macros.cfg:203/345/374`). If the object is missing, the
    fallback is 600 s. When the timer fires, every extruder target goes to 0 through the heater API
    (`pheaters.set_temperature`), not through G-code.
  - **Bed:** stays at START_PRINT's target for the **whole hold, never turned off** (owner,
    question 1). The mesh was measured hot. openACE has no bed timer, and the bed is never part of
    the restore. `verify_heater` still guards the bed as always.
  - **On Resume:** each extruder that the timer turned off is restored to the target it had when the
    timer fired, and waited for before the retry. The screen shows "Heating Head 2 before loading
    again".
  - **N3: a person's setting wins** (nozzles only; the bed is never restored). If the person set
    a nozzle's temperature during the hold (through a lent `SET_HEATER_TEMPERATURE`), that extruder
    is dropped from the restore list and their value stands. The hold restores only extruders it
    turned off itself and that nobody has changed since.
- **The hold itself has no timeout.** A timeout that cancelled would break "nothing may end a
  print". A timeout that resumed would retry without anyone at the printer.
- **Klipper shutdown** (heater fault, MCU loss, M112) ends the loop: the hold sees
  `printer.is_shutdown()` and raises, as every openACE wait does today. `M112` still works.
- **Never restart Klipper during a hold.** Because `print_stats` reads `paused`, the existing deploy
  rule (check `print_stats.state` before any restart) blocks it.

### 3.10 Cancel and Stop during the hold (question 3)

**The danger** (review B1). If the stock `quick_stop` ran against a hold unchanged:
1. It sees `paused` and calls `send_cancel_command()`. That runs `v_sd.do_cancel()` on the holding
   reader: the file is closed, the job is marked cancelled, and `is_paused` is cleared.
2. It sees `idle_timeout` `Printing` and sets `quick_stop_flag`. That flag clears only on an
   `idle_timeout` ready or idle event, which cannot happen while the hold has the mutex.
3. A hold that only watched for its own release would never leave.
4. Every later `run_script_from_command` would be dropped silently (`K/gcode.py:191-194`, and its
   callers in `gcode_move.py:114`, `probe.py:344/481`, `heaters.py:387-425`). The park and
   `CANCEL_PRINT` would be skipped, and heaters could stay on.

The design closes this in two ways.

**Path A: an ordinary Cancel** (`openace/hold cancel`, `openace/abort` without a pause intent,
`pause_resume/cancel`, `gcode/script "CANCEL_PRINT"`). These are Stops that go through
`CANCEL_PRINT`.
1. The hold goes to `stopping`. If a retry is running it asks that operation to stop and waits for
   it.
2. It puts back the native pause flags it recorded at entry, keeping `is_paused` set, and re-raises
   the original `SelectionInterrupted`.
3. From there the path is today's, already covered by the start-boundary tests:
   - the START_PRINT boundary records the replay;
   - `_verified_pause` runs the native pause and the vendor PAUSE (retract, Z lift, park);
   - the boundary returns;
   - the mutex passes to `CANCEL_PRINT`, queued by `pause_resume/cancel` or `gcode/script`, or sent
     next by the front end;
   - the vendor cancel ends the print. WM+ `CANCEL_PRINT` turns heaters off and sends `M84` (WM+
     `config/live/macros.cfg:363-403`).
4. **Final state:**
   - heaters: those of the vendor cancel;
   - motors: those of the vendor cancel (`M84`, released);
   - head parked by the vendor PAUSE.
5. If no `CANCEL_PRINT` follows (an `openace/abort` alone), the print is left paused with a
   START_PRINT replay record: today's state. A later Resume replays start-up, re-homing included.
   Nothing is lost, and the cost is only today's cost.

**Path B: the stock screen's Stop**, the vendor `quick_stop`, wrapped.

What the stock client does around it (R2-1; WM+ notes
`.claude/worktrees/r5-wizard-illustrations/docs/upstream-client-callers.md:1731-1737`):
1. `stop_printing_handler` calls `quick_stop`.
2. It starts a worker, which **later** sends `CANCEL_PRINT` and `STEPPER_DIAG_DISABLE
   CHIP="stepper_z"`.
3. The popup then calls `reset_plr_files`.

WM+ `CANCEL_PRINT` runs `TURN_OFF_HEATERS`, `_WMP_PRINT_END_CLEARANCE_AND_WIPE`, then `M84`
(WM+ `config/live/macros.cfg:390/397/403`).

The trap is the flag. `quick_stop` sets `quick_stop_flag` whenever `idle_timeout` reads `Printing`,
and `idle_timeout` reaches `Ready` only once the mutex is free **and** the toolhead has been idle for
`READY_TIMEOUT` (0.5 s, `K/extras/idle_timeout.py:73-92`). Called the moment the boundary returns,
`quick_stop` would almost always set the flag, and the worker's later `CANCEL_PRINT` body would
be silently dropped (`K/gcode.py:191`).

So:
1. **Release.** The wrapper releases the hold as **stop** and does **not** call the original yet.
2. **Stopping.** The hold goes to `stopping`. If a retry is running, it asks that operation to stop
   and waits for it. It clears the pause flags (3.3, R2-3) and unwinds with a **stop** interruption.
3. **Boundary.** The START_PRINT boundary:
   - **records the START_PRINT replay, the same as path A** (R2-5). If the `quick_stop` does not end
     the print, a later Resume still has a safe way forward;
   - runs **only** the native pause (`pause_resume.cmd_PAUSE`: suspend the reader, save
     `PAUSE_STATE`), and no vendor park;
   - returns.
4. **Wait for the flag to be safe.** The wrapper waits on the reactor until the hold has ended and
   the boundary has returned. Then it waits up to a bounded 5 s more for `idle_timeout.state` to
   leave `Printing`. Only then does it call the original `quick_stop`:
   - `send_cancel_command` still runs (`K/webhooks.py:386-390`): `do_cancel` closes the now idle
     file, and `print_stats` reads `cancelled`;
   - the flag is **not** set, so the worker's `CANCEL_PRINT` and `STEPPER_DIAG_DISABLE` run in
     full.
5. **The 30 s cap** (R2-4). The wait for the hold to end is capped at 30 s. The cap must never call
   the original while a retry is moving: with the flag set, the operation's own `G1`s would be
   dropped (`K/extras/gcode_move.py:114`) and its evidence corrupted. On the cap:
   - heaters off through the heater API at once;
   - keep waiting for the operation's scoped stop to finish;
   - then wait for `idle_timeout` as in step 4, and call the original.
6. **Final state** (R2-1): the vendor cancel's, the same as path A: heaters off (`TURN_OFF_HEATERS`),
   the clearance-and-wipe move, `M84` (motors released), the Z diag disabled, and the PLR files
   reset by the client.
   - As a **backstop**, once `print_stats` reads `cancelled` and no `CANCEL_PRINT` has followed
     within 30 s, openACE sets every extruder and the bed to 0 through the heater API.
   - W10 (WM+'s answer) is folded in when it arrives.

**Ordering of releases** (R2-2). The first release wins. A later release of a cancel type
(`pause_resume/cancel`, `gcode/script "CANCEL_PRINT"`, `openace/abort`, `quick_stop`) does not
change the path that is already running. It only passes its own G-code or callback through,
which then queues behind the stop like any other.

For example:
- If `quick_stop` came first and the client's `CANCEL_PRINT` then arrives through `gcode/script`,
  path B continues and that `CANCEL_PRINT` queues. It runs once the line is free, and by then the
  flag is not set.
- If `CANCEL_PRINT` came first (path A) and a `quick_stop` follows, path A continues. The wrapper
  holds the `quick_stop` until the boundary has returned and `idle_timeout` has left `Printing`, as
  in step 4.

**Path C: an outside stop the hold did not see coming.** Examples: a `quick_stop` that reached
Klipper with the wrapper not installed, or a front end calling `send_cancel_command` some other way.
On its next tick the hold sees `print_stats` terminal, `current_file is None`, or `quick_stop_flag`
set, and **stands down without issuing any G-code**:
1. It cancels a running retry through the operation stop.
2. It releases its flags.
3. It sets heaters off through the heater API, as in path B.
4. It unwinds with its own exception kind, `HoldStoodDown` (R2-6). Today's `scope_retired` branch
   (`openace.py:4710-4716`) swallows only when `command_scope_is_retired(admitted)` is true, and
   otherwise re-raises, so it cannot be reused unchanged. The START_PRINT boundary swallows
   `HoldStoodDown` only when `print_stats` is terminal or the file is closed. Otherwise it treats it
   as a stop interruption (path B step 3: replay recorded, native pause). There is no vendor park.
5. Motors are left locked.
6. One console line says what happened.

### 3.11 Layering

| Layer | RB-14 parts |
|---|---|
| Core (`openace/binding/hold.py`, new, printer-agnostic, no Klipper import) | the hold state machine (holding / resuming / retrying / stopping / ended), release-id checks, the lend allowlist and parameter validation, nozzle-timeout and restore arithmetic on an injected clock, the status block |
| Klipper binding (`klipper/extras/openace.py`, `openace/binding/suspension.py`) | the catch inside `_select` and at the heater and exit points, the `reactor.pause` loop, `openace/hold`, the five endpoint wrappers, ownership of the pause flags, the `NativeSuspension` hold hook, masking openACE's own from-file view, heater-API heat changes, splitting `_prepare_resume` |
| ZR-Ultra target (`openace_adapter_zr_ultra.py`) | `START_MACRO_FAULT_POLICY = {"START_PRINT": "hold"}` (the nozzle timer reads `idle_timeout`; 600 s is only a fallback). No homing, mesh or position knowledge. The U1 declares nothing and keeps today's behaviour. |
| WM+ (joint) | section 5 |

The coordinator (`openace/coordinator/*`) does not change.

`quick_stop` and `quick_stop_flag` are vendor additions to this Klipper fork. They are read through
`getattr` with a default, so another printer without them simply has no path B.

### 3.12 Interaction with WM+'s START_PRINT and its recovery (question 5)

All of this is **JOINT** and needs WM+ confirmation (section 5).

- START_PRINT's remaining body runs exactly once, after a successful retry: the probe heater already
  at 0, `SET_GCODE_OFFSET`, the Z lift, the left-edge prime line with its own `M109`, the second
  `T{INITIAL_TOOL}`, `_WMP_PRINT_CONTEXT_COMMIT` and `print_body_ready`. WM+ needs to confirm that
  nothing in it depends on time elapsed since homing. The bed stays hot throughout.
- The second `T{INITIAL_TOOL}` is a no-op selection when the head already holds that tool. If it
  fails, it holds in the same way.
- **Power-loss recovery:**
  - WM+'s context is committed only at the end of START_PRINT, so a power cut during a hold leaves
    no committed body.
  - The vendor's own power-loss recovery (`tmt1_plr`) and the stock Stop's deletion of its file are
    separate questions (W12).
- WM+'s stage-continuation design (`OPENACE_REPLAY=1`) remains the right way to make the remaining
  replay paths cheap (the entry checkpoint, path A with no `CANCEL_PRINT`). It is not a
  prerequisite.

## 4. Why the 2026-11-28 rejection no longer holds

| 2026-11-28 objection | Answer now |
|---|---|
| "a RESUME sent by any front end would itself wait behind the command it is meant to release" | Every front end's Resume and Stop enter through a webhook on the reactor (installed sources, section 2.3): Moonraker uses `pause_resume/*`, the screen shim and consoles use `gcode/script`, and the stock Stop uses `quick_stop`. openACE wraps them while a hold is active (3.5, 3.10). Reaching a running swap through an endpoint already works on hardware: UX-07 Pause uses `openace/abort`. |
| "so would Extrude, Retract and temperature changes" | Controlled lending (section 3.8): a structured request against an allowlist, run by the greenlet that holds the mutex, with openACE's own file view masked. |
| "Every control would have to be re-plumbed through a side channel that only a cooperating screen would use" | Resume and Stop need no client change anywhere: Fluidd and Mainsail buttons go through Moonraker → `pause_resume/*`, consoles through `gcode/script`, the stock screen through `gcode/script` and `quick_stop`. Only the lent controls (Extrude, Retract, temperature during the hold) need WM+ to call `openace/hold` (W5). |
| "Too much machinery" | It is limited to declared start macros with a hold policy. Guards keep abandon-and-retry, and file-line `T<n>` keeps pause-and-return. The raise sites and the coordinator do not change. The added surface is one endpoint, five fail-open wrappers and one state machine. |

## 5. WM+ contract changes (all JOINT)

| # | Change | Required for RB-14? |
|---|---|---|
| W1 | **Required** (W8: screen sends are not serialized; each is a Moonraker task queued FIFO on the mutex, so a `RESUME` text waits behind the hold unless an endpoint catches it). While `openace_ui.job.hold` is present, WM+'s Resume and Stop use `openace/hold` (section 5.1). The `gcode/script` and `pause_resume` wrappers remain the fallback for other front ends. | Yes |
| W2 | **Progress contract (new, not existing).** The held selection's `openace_progress.operation` stays open (`result: null`, `held: true`) with one id through every retry. A Stop by id (`openace/abort {"id"}`) therefore always reaches it. WM+ shows "Paused at start-up" and not "Changing filament" when `held` is true. There is no agreed abort-then-`CANCEL_PRINT` Stop today (section 2.3); see W10. | Yes |
| W3 | Extend UX-07: the Pause button during START_PRINT's first load uses `openace/abort {"id", "intent": "pause"}`. This reverses "leave Pause as it is today for now" in openACE outbox `20261129-001224-ux07-pause-during-change.md`. During a hold, the same request is a no-op (3.5). | Yes, for Pause at start-up |
| W4 | The notice comes from `attention.message`. The startup progress panel shows the held step ("Loading A1 into Head 2: paused"), not "Homing" or "Meshing". | Yes |
| W5 | During a hold, the screen sends no other blocking G-code. Extrude, Retract and temperature go through `openace/hold {"action": "run"}` (structured, allowlisted; never `gcode/script`). The controls offered are those in 3.8 (owner question 3). | Yes |
| W6 | **Open, owner question 5.** Confirm that no WM+ or vendor component disables steppers, turns heaters off, restarts Klipper or starts power-loss handling while `print_stats` reads `paused` inside START_PRINT. Find what released the motors on 2026-11-28. **Candidate cause, unproven:** the stock Stop. `quick_stop` itself sends no `M84` (`K/webhooks.py:379-397`); the `M84` comes from the stock client worker's **later** `CANCEL_PRINT` (WM+ `config/live/macros.cfg:363-403`). Hardware check: record `stepper_enable` before and after a stock Stop, and whether `quick_stop_flag` dropped `CANCEL_PRINT`'s lines ("quick Stop, return" in klippy.log). | Yes (verification) |
| W7 | Confirm that START_PRINT's tail is correct when run after an arbitrary delay with the bed held hot (section 3.12). | Yes (review) |
| W8 | **Answered by WM+ (static analysis, 2026-12-02):** the client's sends reach Klipper through Moonraker `gcode/script` and are **not serialized**: each is its own task, queued FIFO on the mutex. A later `RESUME` queues behind the hold and is never dropped. Consequence: W1 is required; WM+ wires its prompt and cancel worker to `openace/hold`. | Done (needs a live check) |
| W9 | `OPENACE_REPLAY` stage continuation: not needed for RB-14; keep it on WM+'s list for the remaining replay paths. | No |
| W10 | **Answered by WM+:** on a WM+ install `quick_stop` is never called. WM+ intercepts the Stop confirmation (popup 69, `route_print_cancel`); `PrintCancelWorker` POSTs `openace/abort {id, intent: "stop"}` only when openACE reports a `select` op with `result: null` (waiting for the pull-back if the answer is `deferred`), then sends `CANCEL_PRINT` through `gcode/script`. During a hold that still works (the held op keeps `result: null`, and an exact `CANCEL_PRINT` on `gcode/script` is caught by the wrapper and releases the hold as cancel, path A), but WM+ changes its predicate to the one in 5.1. Path B (`quick_stop`) remains for a **stock screen without WM+** (WM+ is optional in R1). | Yes |
| W11 | **Answered by WM+:** the **stock** screen's middle button refuses Resume while `print_stats` is paused and `idle_timeout` reads `Printing`: it opens busy popup 62 and sends nothing. **Limitation:** on a stock screen without WM+, Resume from the screen does not work during a hold; use Fluidd or Mainsail (their buttons reach `pause_resume/resume`). WM+'s pause prompt does work (it shows when the owner is openACE, `print_stats` is paused and `attention.code` is non-empty, and ignores `idle_timeout`). It sends `RESUME`, or `WMP_RECOVERY_RETRY_TOOL` when status carries `recovery_tool_retry`. **Both must never run as macros during a hold**: WM+'s RESUME macro assumes a PAUSE ran (reheat, `WIPE_NOZZLE`, `G0 Y200`, `RESTORE_GCODE_STATE PAUSE MOVE=1`, `CLEAR_PAUSE`, `M24`), all wrong inside START_PRINT. The `gcode/script` wrapper catches an exact `RESUME`, `M24`, or a command named in the target config's `hold_resume_commands:` (ZR-U: `WMP_RECOVERY_RETRY_TOOL`, in `config/openace-zr_ultra.cfg`; product names stay out of openACE code) during a hold and releases the hold instead. WM+ switches to `openace/hold` (5.1). | Yes |
| W12 | **Answered by WM+:** the vendor `plr_auto_deal` saves every 10 ms while `print_stats` is printing or paused, so it **saves during the hold**; once that is no longer true (after a cancel) it calls `reset_plr_files` (WM+ does not hook it). WM+ writes no checkpoints during START_PRINT (`print_body_ready` cleared at `macros.cfg:65`, set at `:319`). Paths that differ during a hold: tool-return capture is skipped (`change_macros.cfg:1131`); `wmp_toolchange_repair.py:243` needs `print_body_ready`; bottom-Z homing is refused while paused (`wmp_recovery.py:612-616`). **Power loss during a hold: behaviour unknown**; hardware test H10. | Open (H10) |

### 5.1 WM+ contract (final text, sent to WM+ 2026-12-02)

**Detect a hold.** A start-up hold is in effect when `openace_ui.job.hold` is a non-null object.
`openace_ui.features` contains `"start_hold"` on a build that can hold. The object:

    {"id": "<operation id>",
     "state": "holding" | "resuming" | "retrying" | "stopping",
     "since": <float, finite>, "macro": "START_PRINT", "tool": <int>,
     "head": "Head 2", "source": "A1" | null,
     "reason": "<plain-words cause, same text as attention.message>",
     "nozzle_off_at": <float or null>, "nozzles_off": <bool>,
     "actions": ["resume", "cancel", "run"]}

- `openace_progress.operation.id == hold.id` for the whole hold, through every retry; the op keeps
  `result: null`. `operation.held` is `true` while `holding`/`resuming` and `false` while the retry
  runs. For a failed selection the op `kind` is `"select"`.
- `attention` keeps today's codes (`feed_failed`, `unit_disconnected`, `operation_failed`, ...) with
  `resume: true`; its `message` is the notice to show.
- `print_stats.state` is `"paused"` and `pause_resume.is_paused` is true; `idle_timeout.state` stays
  `"Printing"` (do not gate Resume on it).

**Act on a hold.** One endpoint, `POST /printer/openace/hold` (Klipper `openace/hold`), body:

| Button | Body | Then |
|---|---|---|
| Resume | `{"id": hold.id, "action": "resume"}` | nothing else. Never send `RESUME` or `WMP_RECOVERY_RETRY_TOOL` while a hold is present. |
| Stop | `{"id": hold.id, "action": "cancel"}` | send `CANCEL_PRINT` through `gcode/script`. It queues and runs after openACE has unwound START_PRINT and the printer has parked. |
| Pause | none | the print is already paused; `openace/abort {intent: "pause"}` is answered as a no-op. |
| Extrude / Retract / temperature | `{"id": hold.id, "action": "run", "command": "OPENACE_JOG" \| "SET_HEATER_TEMPERATURE", "params": {...}}` | answered with `{"accepted", "reason", "error"?}`. |

Answer: `{"accepted": bool, "reason": "<text>"}`. A second Resume while `resuming` is accepted with
reason `"already resuming"`. A wrong or stale `id` is refused.

**Stop predicate for `PrintCancelWorker`** (replaces "abort only for a select op with result null"):

1. If `openace_ui.job.hold` is non-null and `hold.state != "stopping"`: POST
   `openace/hold {"id": hold.id, "action": "cancel"}`, then send `CANCEL_PRINT`.
2. Else if `openace_progress.operation.kind == "select"` and `result` is null: today's
   `openace/abort {"id", "intent": "stop"}`; wait while the answer says `deferred`; then send
   `CANCEL_PRINT`.
3. Else: send `CANCEL_PRINT`.

(If WM+ keeps today's predicate, a hold still stops correctly: the held op has `kind: "select"`,
`result: null`, and `openace/abort` with the hold's id releases it as cancel.)

**Resume predicate for the pause prompt:** if `openace_ui.job.hold` is non-null, Resume is
`openace/hold {"id", "action": "resume"}`; otherwise today's behaviour.

## 6. Test plan

### 6.1 Unit tests (`tests/klipper`, `fake_klippy`; `FakeReactor.pause` runs timers, so a release can be scheduled from a timer)

New file `tests/klipper/test_start_hold.py`, alongside `test_start_boundary.py`. The fakes gain
`quick_stop`, `quick_stop_flag`, `print_stats.note_start` and `idle_timeout.state`, modelled on
`K/`.

1. **A refused first selection inside START_PRINT holds:**
   - lines after `T` do not run until release; no replay record is made;
   - `print_stats` reads paused and `is_paused` is true;
   - no vendor `PAUSE` and no `M84`;
   - the progress op is still open with `held: true`.

   Release with `openace/hold resume`:
   - the retry succeeds under the **same op id**;
   - the remaining lines run **once**;
   - `G28` and `BED_MESH_CALIBRATE` each ran once in total;
   - `note_start` was called and `print_stats` reads printing before the next line.
2. **The retry fails again** and holds again with the new reason, keeping the same op id. The third
   release succeeds. There is no retry cap.
3. **Release entries:**
   - `pause_resume/resume`, `gcode/script "RESUME"` and `gcode/script "M24"` each release; none
     leaves a queued RESUME;
   - `pause_resume/pause` is answered and queues nothing;
   - `openace/abort` with `intent: "pause"` is a no-op;
   - `gcode/script "OPENACE_JOG ..."` is **not** lent and stays queued.
4. **Path A, cancel** through `openace/abort` (no id, then the held id), `pause_resume/cancel` and
   `gcode/script "CANCEL_PRINT"`:
   - the boundary makes a START_PRINT replay record and the vendor PAUSE runs once;
   - `CANCEL_PRINT` runs after the boundary returns;
   - `pause_resume/cancel` returns only after `CANCEL_PRINT` finished;
   - `openace/abort` alone leaves the print paused with the replay record.
5. **Path B, `quick_stop` during a hold** (R2-1, R2-4, R2-5). The fake models the vendor client's
   worker, which sends `CANCEL_PRINT` and `STEPPER_DIAG_DISABLE` after the quick stop.
   - The hold ends and the boundary runs only the native pause (no vendor park) **and records the
     START_PRINT replay**.
   - The original `quick_stop` runs only after the boundary has returned and the fake
     `idle_timeout` has left `Printing`, so `quick_stop_flag` stays unset.
   - The worker's `CANCEL_PRINT` runs in full: `TURN_OFF_HEATERS`, the wipe and `M84` are all seen,
     and the print reads `cancelled`.
   - With `idle_timeout` stuck in `Printing`, the original is called after 5 s anyway.
   - The 30 s cap fires while a retry is moving: heaters go off through the API, and the original
     is not called until the operation's stop has finished.
   - Backstop: with no `CANCEL_PRINT` following, the heaters reach 0 through the API after 30 s.
   - Ordering (R2-2), both arrival orders:
     - `quick_stop` then `CANCEL_PRINT`: path B runs and `CANCEL_PRINT` queues behind it;
     - `CANCEL_PRINT` then `quick_stop`: path A runs, and `quick_stop` is deferred until the
       boundary has returned.
6. **Path C, outside stop** while holding, resuming and retrying:
   - set `print_stats` to `cancelled`, or `current_file = None`, or `quick_stop_flag`;
   - the hold stands down within one tick, issues no G-code, turns heaters off through the API,
     and the boundary swallows `HoldStoodDown` because the print is terminal (R2-6);
   - with the print not terminal (only the flag set), the boundary treats it as a stop: replay
     recorded, native pause.
7. **Wrapper safety** (S4): make openACE's hold check raise `RuntimeError` inside each wrapped
   endpoint. The original callback runs and Klipper's `invoke_shutdown` is not called. Missing
   `WebHooks._endpoints`: nothing is wrapped, one log line, `openace/hold` still works.
8. **Ids and states:**
   - a release with a stale or other id is refused;
   - with no hold active, every wrapper falls through to the original;
   - a second Resume while `resuming` is a no-op;
   - Cancel during `resuming` (in the reconnect wait, and in the heat wait) stops without starting
     the retry;
   - Cancel during `retrying` stops the running operation and ends in path A even if the retry
     would have succeeded.
9. **Flags and suspension** (S2):
   - An async fault latched before the hold has set `must_pause_work`, `sd_paused` and
     `pause_command_sent`. During the hold, `NativeSuspension.request` does not clear `is_paused`;
     it only logs.
   - Before every retry, all four flags are clear and the ticket is cancelled (R2-3). A fault still
     pending is consumed by the checkpoint at the top of `_select_impl` and re-holds.
   - After a successful retry the deferred formal PAUSE timer stands down, and the reader is not
     stopped after START_PRINT returns.
   - With a fault latched **during** the retry, the hold re-holds; the next retry clears the flags
     again.
   - On paths A, B and C, `is_paused` is cleared before the boundary pauses, so the native pause is
     not answered "already paused".
   - During the retry, `_resume_is_paused()` is false and the first attempt's
     `_selection_pause_evidence` is the one in use.
10. **Masking** (S3): during a lent command, `command_from_file()` is false and `_start_boundary` is
    None, while `virtual_sdcard.cmd_from_sd` stays true. A `do_pause` called then returns at once
    and does not spin.
11. **Heat:**
    - advance the fake clock past the `idle_timeout` object's timeout: extruder targets reach 0 and the bed is
      unchanged, and it stays unchanged after hours of fake time;
    - on Resume the extruders are restored and waited for before the retry;
    - a nozzle the person set through lent `SET_HEATER_TEMPERATURE` keeps their value (N3); the bed
      is never touched by the restore;
    - with no `idle_timeout` object, the timer falls back to 600 s;
    - `nozzle_off_at` and `since` are finite or null in every state (N1).
12. **Lending:**
    - `OPENACE_JOG` through `openace/hold run` runs, and a failing jog is an ordinary error while
      the hold continues;
    - `T3`, `M84` and `G28` are refused, and Resume still retries the failed tool (R0-02);
    - a Resume sent while a lent command runs is acted on right after it (N2).
13. **UX-07 at start-up:** a scoped stop with `intent: "pause"` during the first load ends in a hold
    with the pause wording, and Resume finishes the change.
14. **Routed `M109`:** a routed `M109` inside START_PRINT that fails on a filament fault holds at the
    heater boundary, and Resume re-runs the heat wait, not START_PRINT.
15. **Checkpoints:** the exit checkpoint holds. The entry checkpoint still pauses and replays
    (`test_a_pause_at_start_boundary_entry_still_replays_the_macro` unchanged).
16. **Shutdown and new jobs:** Klipper shutdown during a hold makes the loop exit and raise. A new
    job generation makes the hold stand down without touching the new job.
17. **No hold policy:** the U1, or the ZR-U with the policy set to `replay`, behaves exactly as
    today. All of `test_start_boundary.py` passes unchanged.
18. **Status:** the status block is JSON-encodable in every state.

Core unit tests for `openace/binding/hold.py`: state transitions (including `resuming` and
`stopping`), id checks, allowlist and parameter validation, and the nozzle timer and restore rules,
all with an injected clock.

### 6.2 Hardware tests (ZR-Ultra, owner present)

Preconditions:
- No print running; the drop box has been read; the deploy has been announced to WM+.
- **Purges:**
  - the build under test includes PURGE-01, and `purge_position` is set to the interim spot by the
    wiper (about X-13 Y285, wiper brush X-13 Y240-275), with WM+ told;
  - **no test may purge at X-13 Y80.** Builds that hard-code Y80 (43fc524, e2ee3b2, c9ca5de) must
    not run any test below that loads;
  - START_PRINT's own prime line is WM+'s and goes on the plate;
  - every purge is reported (count, where, cleared) before any handover or Z move.
- A real print needs the owner. A dry-run file is allowed after a camera check of the bed.
- Walk the deploy (hardware regression walk) before stacking anything on it.

Read from `printer.objects.query` and `klippy.log`; nothing is changed by hand.

| # | Steps | Pass when |
|---|---|---|
| H1 | Start a print whose first tool maps to an ACE slot whose path is blocked before the head (owner blocks it, for example a pinched tube). The ladder runs, then holds. | Within about 5 s of the ladder giving up: screen paused with the notice ("Slot A1 did not reach Head 2..."); `print_stats.state` paused; `idle_timeout.state` `Printing`; `stepper_enable.steppers` all true; heater targets unchanged; Moonraker queries answer in under 1 s; camera live. No `G28`/`BED_MESH` after the hold in `klippy.log`. |
| H2 | Leave it held for 11 minutes, then 45 minutes in total. | `idle_timeout.state == "Printing"` throughout (S8). Steppers still enabled throughout (owner question 5: watch for any release, and log the time and cause if one happens). After 600 s: extruder targets 0. The bed target is unchanged at 45 min. |
| H3 | Clear the block, press Resume on the screen. | "Heating..." shown; extruders restored and waited for; the load succeeds; the purge is at the wiper spot; START_PRINT continues (prime line, `_WMP_PRINT_CONTEXT_COMMIT`); the print starts. `klippy.log` shows exactly one `G28` and one mesh for the whole job. Closes R0-04 "Blocked first load during START_PRINT". |
| H4 | Repeat H1, then Resume from Fluidd's button. Repeat again with `RESUME` typed in Fluidd's console. | Both release without a stuck "busy" console. No second RESUME runs after start-up ("RESUME did nothing" at most). |
| H5a | Repeat H1, then the screen's **stock Stop** (`quick_stop`, path B). | Print ends `cancelled`; heaters reach 0 within a minute; no G-code line is reported dropped ("quick Stop, return") before the hold ended; `quick_stop_flag` clears afterwards ("Quick Stop Finished"); the next print starts normally. |
| H5b | Repeat H1, then Cancel from Fluidd (`pause_resume/cancel`, path A). | The head parks through the vendor PAUSE, then `CANCEL_PRINT` ends the print; no move into the plate. |
| H6 | Repeat H1, unplug the ACE during the hold, replug, press Resume. | Notice changes to disconnected; `print_stats` stays paused through the unplug (S2b); after replug **one** Resume press reconnects, settles the faults that recovery resolved, loads and continues (R2-7); the reader does not stop after START_PRINT. |
| H7 | Start a print with a good path; press Pause during START_PRINT's first load (needs W3). | Paused within about 5 to 16 s with the pause wording; Resume finishes the load and continues; no re-home. A second Pause during the hold does nothing. |
| H8 | Repeat H1 and press Resume without clearing the block. | Holds again with one fresh notice; a second Resume after clearing continues. |
| H9 | During a hold, Extrude 10 mm on the held head from the screen (needs W5). | Filament moves; the hold continues; Resume behaves as in H3. |
| H10 | Repeat H1; cut power during the hold (owner, deliberate). Power back on. | Record what the stock screen and WM+ offer (W12): no offer to continue a print whose start-up never finished, or a record of exactly what is offered. |
| H11 | On a stock screen **without** WM+ (if available): repeat H1, press the screen's Resume. | Busy popup 62, nothing sent (W11 limitation confirmed); Resume from Fluidd works. |

Logs to keep for each run: the `klippy.log` excerpt from the start line to "START_PRINT finished" or
the cancel, the status snapshots in H1 and H2, and the purge report.

### 6.3 Klipper behaviour: read from the installed source, and still to confirm on hardware

Read from `K/`:
- `idle_timeout` stays `Printing` while the mutex is held (`K/extras/idle_timeout.py:88`).
- `quick_stop` and its flag (`K/webhooks.py:379-405`, `K/gcode.py:191-194`).
- `print_stats.note_start`/`note_pause` (`K/extras/print_stats.py:27-47`).
- `do_pause`/`do_cancel` (`K/extras/virtual_sdcard.py:114-131`).
- Webhook errors cause a shutdown (`K/webhooks.py:255-264`).

To confirm on hardware:
- `reactor.pause` inside a virtual_sdcard work-timer greenlet can last 45+ minutes without the MCU or
  the host timing out (H2). There is a precedent of 163 s; this is longer.
- `note_pause`/`note_start` while the SD reader is mid-line do not confuse Moonraker's job history or
  WM+'s paused screen (H1, H3).
- After path B, the reader's work handler ends cleanly on a closed file (H5a).
- Moonraker's own 20 s request timeout does not cancel a queued script (W8, H4). That is why RESUME
  is intercepted rather than left to queue.

### 6.4 Operator notes

- Cancel from Fluidd or Mainsail during a hold goes through `pause_resume/cancel`, which stays open
  until the park and `CANCEL_PRINT` have finished. Moonraker's 20 s request timeout may show an
  error in Fluidd while the cancel still completes normally (R2-8). Check the print state rather
  than pressing again.
- A `RESUME` typed on the raw serial console waits behind the hold. Use the screen, or a front end's
  button or console.

## 7. Alternatives considered

1. **Status quo: unwind and replay START_PRINT whole.** It works and loses no print, but it
   re-homes and re-meshes. The owner rejected it (RB-14).
2. **WM+ stage continuation on replay (`OPENACE_REPLAY=1`).** Patch reviewed 2026-11-28, not in WM+
   `main`. It needs START_PRINT rebuilt as resumable stages: its entry clears context and the mesh
   before any check could run. It also needs the evidence of completed stages kept across a pause
   (homed, Z reference, mesh, purge). It is still a pause between file lines with a vendor park, and
   the person waits through a re-entry. Kept as the complement for the remaining replay paths.
3. **Split START_PRINT into prepare and finish macros**, with only the finish part a boundary. This
   changes the slicer start G-code or WM+'s macro layout and does not fix files already sliced.
   Rejected.
4. **Treat START_PRINT as a guard: abandon the remainder, retry, continue with the next file line.**
   The prime line, the context commit and `print_body_ready` would never run. WM+ named START_PRINT
   as the concrete counterexample (WM+ outbox `20261128-123651-no-lost-prints-source-review.md`,
   point 3). Rejected.
5. **Hold, but release the mutex completely while held** (`mutex.__exit__`, re-acquire before the
   retry). Then any queued G-code would run in the middle of START_PRINT: `M84` would unlock the
   motors, `CANCEL_PRINT` would meet "SD busy" with START_PRINT half-done, and the vendor `RESUME`
   would restart the reader. Rejected in favour of controlled lending (section 3.8).
6. **Hold with no side channel** (wait for a G-code `RESUME`). Impossible: the RESUME waits behind
   the hold. This was the 2026-11-28 objection.
7. **Lend through `gcode/script` against an allowlist** (revision 1). It parses free text on a hot
   path that every client uses. Replaced by the structured `openace/hold run` (review S4).

## 8. Owner answers (2026-12-02) and what remains open

| # | Question | Answer | Where it is applied |
|---|---|---|---|
| 1 | Bed during a long hold | **Stays hot for the whole hold; never turned off** (owner). | 3.9, H2, unit test 11 |
| 2 | Nozzles | Off after 600 s, re-heated on Resume (team-lead default). openACE owns this, because `idle_timeout` cannot fire during a hold. | 3.9, 3.6 step 3 |
| 3 | Controls while held | As proposed: Extrude and Retract on the held head, temperatures, slot edits, recovery, Resume and Stop. Homing, motors off and tool selection refused (team-lead default). | 3.8, W5 |
| 4 | `print_stats` reads paused | Yes (team-lead default). | 3.3, 3.7 |
| 5 | Motors unlocked on 2026-11-28 | **Cause unknown; check on hardware** (owner). | W6 open, H2 |
| 6 | Pause during homing or meshing takes effect after start-up | **OK for R0** (owner). | 3.5 |
| 7 | Raw serial `RESUME` waits behind the hold | Accepted as a documented limitation (team-lead default). | 3.5 |

Still open: W6, W8, W10, W11 and W12 need WM+ (and the vendor client's behaviour). Items 2, 3, 4
and 7 are team-lead defaults that the owner may still overrule.

## 9. As built (wip/rb14) and where it differs from the text

- **Catch points.** Selection: inside `_select`, around `_select_impl` (3.2 row 1). Heat/wait: the
  routed `M104`/`M109` wrapper (`openace_heater.make_wrapper`) and the target-declared heater-macro
  boundary both run through `_run_holdable`, which holds and re-runs the heat command; such a hold
  opens its own progress operation of kind `"hold"` (3.2 row 2). Exit checkpoint: between-lines
  pause on `T<n>` instead of a hold (3.2 row 3, above).
- **No stale hold.** Any exception that is not a hold release leaving the held command drops the
  hold. An error in Resume's recovery or re-heat keeps the start-up held; only a shutdown propagates.
- **Outside stops** are watched while holding, resuming and retrying; while retrying a timer aborts
  the moving operation at once. `print_stats.note_start` is never called on a print that is no
  longer paused.
- **Pause while the retry moves** goes to the scoped stop with intent `pause` and holds again with
  the pause wording; while holding it is a no-op.
- **Heaters off** (nozzle timer, path B cap and backstop, path C) use `heater.set_temp(0.)`, which is
  safe from a reactor timer; the re-heat on Resume (run by the holding greenlet) uses
  `set_temperature`.
- **Faults reported while a retry moves** (for example a feed-assist fault, which only requests a
  suspension) are recorded on the hold; if the retry still succeeds, the hold holds again with that
  reason, and the deferred formal PAUSE stands down once the hold ends.
- **`openace/hold` requires the id** for resume, cancel and run.
- **Tests that cover the replay path** (`test_async_tool_intent`, `test_m109_continuation`,
  `test_m190_continuation`, `test_native_resume_request`, `test_resume_admission`) run with the replay
  policy through the `replay_start_policy` fixture: that path still serves targets without a hold
  policy, the entry checkpoint and an abort with no cancel. The hold is in `tests/klipper/test_start_hold.py`
  and `tests/binding/test_start_hold_state.py`.
- **Not covered by unit tests:** a new job generation during a hold, and the blocking order of the
  `pause_resume/cancel` pass-through (the fake queues instead of blocking). "Unload head is no
  longer parked" after a Pause mid-feed was a harness artifact (the rig's park macro only answered
  RESPOND, review of b87c543); the hold tests now park for real and that test resumes to a loaded
  head. They also clear the head sensor before Resume, because the harness never clears it on a
  pull-back.
- **Deploy:** the installer copies `config/openace-zr_ultra.cfg` to the printer's `openace.cfg` only
  when that file does not exist (`install/install.sh:112-113, 234-236`). An existing printer keeps its
  own `openace.cfg`, so `hold_resume_commands: WMP_RECOVERY_RETRY_TOOL` has to be added to it by hand
  at deploy (or the screen must use `openace/hold`, contract 5.1).
