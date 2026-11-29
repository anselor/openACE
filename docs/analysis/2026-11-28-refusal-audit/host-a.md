# host-a (klipper/extras/openace.py lines 1-2600)

## Summary

Scope note: this half of the file holds start-up, unit binding, status, the configuration/editor commands, the dryer, and the hand-fed-head commands. The motion handlers (SELECT, UNLOAD, RECOVER, ACE_RETRACT, QUALIFY, `_refuse`, `_checkpoint`) are in the other half; none of the six example refusals from the brief originate here. What this half does contribute is the set of *host-side holds* (`self.operation`, `_busy_heads`, `_unit_settings_busy`, `_job_active`) that turn a failed or stopped operation into "run OPENACE_RECOVER first" for unrelated commands.

Counts: KEEP 26, SOFTEN 17, REMOVE 3, UNSURE 1 (47 findings).

Top 5:
1. `openace.py:980` `_unit_settings_busy` -- OPENACE_SOURCE_SET (the command that sets `path_clear_mm`) is refused whenever a head holds filament from that unit, a job exists (even paused), or a stop is unconfirmed; the operator cannot supply the very value a retry complained was missing.
2. `openace.py:1229` OPENACE_UNIT_ACCEPT refused while a job is active, with the text "finish or cancel the print" -- a unit identity change mid-print can only be resolved by ending the print (rule 1).
3. `openace.py:1807` `_sync_qualify_operation` holds `self.operation` for a trial that is stopped or aborted; until RECOVER, tool-map edits, hand loads, reset, unit settings and ACE auto-reconnect are all blocked (rules 5, 7).
4. `openace.py:822` `_auto_reconnect` does nothing while `self.operation` is set -- which is the whole of a select including its retry loop, so a unit that dropped during a load cannot come back until the retries have all failed against a dead link.
5. `openace.py:415` / `438` a saved-state/override mismatch at klippy:ready raises `config_error`: Klipper will not start, though a read-only fallback for corrupt state already exists a few lines below.

Also worth a look: `1258` (`_busy_heads`: stale reservations block edits until RECOVER), `1930` (`_fence` revision moves on unrelated slot-empty/USB events), `2350` (LOAD_DIRECT DONE refuses an unreadable sensor), `2497` (RESET_STATE demands RECOVER first), and two dead refusals (`2278`, `2290`).

## Findings

### klipper/extras/openace.py:123 tool-map port refuses while any operation exists
- class: SOFTEN
- trigger: a screen calls `tool_maps.apply` (line 123) or `assign_slots` (line 138) while `host.operation` is not None -- any select/unload/purge/hand-load in flight, and the whole life of a qualification trial including stopped/aborted (see 1807).
- today: returns `{"ok": False, "state": "refused"}`; nothing changes.
- message: "<operation> is in progress; wait for it to finish"
- should: drop the blanket check. The Editor already refuses per head (`check_route_change` + `_busy_heads`): a remap on head 2 is not hurt by a load on head 0. The console equivalents (`cmd_MAP_TOOL`, `cmd_ASSIGN_SLOT`, lines 1979-1997) have no such check, so the screen is stricter than the console for no reason.
- risk of changing: low -- the per-head guard stays.

### klipper/extras/openace.py:232 config-file errors at load (232, 240, 269, 275, 294)
- class: KEEP
- trigger: duplicate `[openace_path]`, unparsable `[openace]`/head/unit options, target defaults conflict, adapter-declared head problems, invalid unit/source overrides.
- today: `config.error` -- Klipper refuses to start with the message.
- message: "openace: duplicate source path ...", "openace: invalid unit/source configuration: ..." etc.
- should: input validation of a file a person wrote; no print can be running.
- risk of changing: low -- n/a.

### klipper/extras/openace.py:244 retired options refused (motion_enabled, verified_actions)
- class: REMOVE
- trigger: `[openace]` still contains `motion_enabled` or `verified_actions`.
- today: `config.error`, Klipper will not start.
- message: "openace: [openace] motion_enabled no longer exists (motion is gated by the print lifecycle); remove it"
- should: delete the block. It is a leftover of the removed dev-time gates. Without it Klipper's own unknown-option check still reports the stale key (the option would simply no longer be read), so nothing is silently ignored.
- risk of changing: low -- only the wording of a start-up error changes.

### klipper/extras/openace.py:251 unsupported adapter needs allow_unsupported_adapter
- class: UNSURE
- trigger: `printer_adapter` names a target whose module sets `SUPPORTED = False` (today only `openace_adapter_u1.py:23`) and `allow_unsupported_adapter` is not true.
- today: `config.error`, Klipper will not start.
- message: "openace: printer_adapter 'u1' is NOT SUPPORTED in this release: ... Set allow_unsupported_adapter: true to load it anyway for development."
- should: this is literally a development override left in the product (rule 5), but it guards a target with no motion layer rather than an operation. Need to know: is the U1 adapter meant to ship? If not, drop the adapter file and this flag together; if yes, the flag goes.
- risk of changing: low -- start-up only.

### klipper/extras/openace.py:398 head names a missing extruder
- class: KEEP
- trigger: `[openace_head x] extruder:` names an object Klipper does not have.
- today: `config_error` at klippy:ready.
- message: "openace: [openace_head h1] names an extruder that is not configured"
- should: config validation; otherwise heater routing fails mid-print with an upstream error (cold-extrusion / wrong-heater risk).
- risk of changing: low.

### klipper/extras/openace.py:415 saved state or settings inconsistent at ready (415-417, 438-441)
- class: SOFTEN
- trigger: `store.load_document` raises `PersistenceError` (e.g. an `[openace_path ace0:2]` or unit override that no longer matches the registered inventory: state_store.py:93-104), or `_refresh_effective_settings` raises `ConfigError`.
- today: `config_error` raised from the ready handler -- Klipper does not come up; the printer is unusable until someone edits files by hand.
- message: "openace: incomplete unit/source config override: ..." / "openace: invalid effective unit settings: ..."
- should: do what the corrupt/incompatible branches at 427-435 already do: set `persistence`, set `editor.read_only_reason` to the message, publish it in `last_error`, and start with the config-file topology. Units are meant to be managed by commands/screen, never config edits; a stale override must not brick the printer.
- risk of changing: medium -- must make sure a half-merged settings view is not used for motion (fall back to defaults for the offending source).

### klipper/extras/openace.py:468 one-shot settle of hand-fed heads gives up if anything is running
- class: SOFTEN
- trigger: 3 s after ready, `self.operation` is set, or no coordinator.
- today: returns `reactor.NEVER`; the hand-fed head whose sensor reads filament stays "unknown" for the session.
- message: none
- should: reschedule (as `_settle_unrecorded_heads` does at 727) instead of never; the head sensor is to be trusted for presence (rule 4).
- risk of changing: low.

### klipper/extras/openace.py:718 settle of unrecorded heads skipped during a job / held unknown (718, 729)
- class: KEEP
- trigger: a job is active at ready+3 s, or the head's unknown was declared on purpose (FORGET / interrupted change).
- today: no record is written; busy case is retried every 3 s (727).
- message: none
- should: harmless bookkeeping; writing "empty" over a record an in-flight operation is about to set would be wrong. Only observation: with a job active it never retries -- acceptable because selection handles unknown heads.
- risk of changing: low.

### klipper/extras/openace.py:638 printer target has no motion / lacks required methods (638-651)
- class: KEEP
- trigger: the adapter's `make_printer` returns None, or the object lacks a method of the Printer contract.
- today: devices are not started; `printer_refusal` shows in OPENACE_STATUS; every routed command refuses later.
- message: "the <adapter> printer target lacks required methods: ...; devices are not started"
- should: prevents an AttributeError in the middle of a tool change (a print-ending exception). Start-up only.
- risk of changing: low.

### klipper/extras/openace.py:675 two units resolve to one USB endpoint: both refused (675-684, 789-793)
- class: KEEP
- trigger: two registered units bind to the same serial device.
- today: both left `unbound` with the reason; the hot-plug timer retries every 10 s.
- message: "units ace0, ace1 resolve to the same endpoint /dev/...; openACE refuses all of them rather than choosing one"
- should: guessing would send feed/retract for one unit's slot to the other unit -- wrong spool moved, possible hub collision.
- risk of changing: high -- wrong-device motion.

### klipper/extras/openace.py:795 port still owned by a closing session (795-799, 1031-1034, helper 1082)
- class: KEEP
- trigger: a unit is re-bound to a device whose previous worker threads have not terminated.
- today: unit stays `unbound` with the reason; the 10 s hot-plug tick retries on its own.
- message: the session's termination text (status only)
- should: two writers on one serial port corrupt framing and can lose a stop.
- risk of changing: medium.

### klipper/extras/openace.py:822 automatic reconnect suspended while any operation exists
- class: SOFTEN
- trigger: a unit's link is down, its port is back, and `self.operation` is not None -- i.e. during a whole `select T<n>` (2798-2822) including its retry loop, an unload, a runout, or for the entire life of a qualification trial (1807).
- today: returns silently; tried again 10 s later, and again skipped while the operation lasts.
- message: none
- should: reopen regardless (the reopen is asynchronous and feeds nothing; `_unit_ready` already swaps the driver into the coordinator). Rule: "ACE disconnect auto-recovers", and retries after a USB-hub reset are pointless if the unit is not allowed back until they have all failed. At most skip only while *this unit* has a command in flight.
- risk of changing: medium -- `replace_unit` during an operation on the same unit must not orphan an in-flight request; needs a test.

### klipper/extras/openace.py:483 shutdown/disconnect: stop every slot, mark heads unknown (483-513, 585-591)
- class: KEEP
- trigger: klippy:shutdown or klippy:disconnect.
- today: emergency stop to every slot of every connected unit; all heads fed by them marked unknown in memory (not persisted, 1302); `last_error` says "run OPENACE_RECOVER before printing".
- message: "<reason>: openACE issued stops to ace0 and could not confirm them; run OPENACE_RECOVER before printing"
- should: keeps an ACE from feeding into a dead printer (jam / spool unwound). The print is already lost at this point. The "run RECOVER before printing" wording is a proof-of-state demand, but the process restarts and the unknown is not written to disk, so it has no lasting effect.
- risk of changing: high -- runaway feed.

### klipper/extras/openace.py:980 unit/source settings refused while "busy" (980-1002, plus unit_settings.py:28)
- class: SOFTEN
- trigger: OPENACE_UNIT_SET / UNIT_ADD / UNIT_REMOVE / SOURCE_SET / SOURCE_RESET when any of: an operation exists (982); a coordinator reservation is held (985, 991); **any head holds filament loaded from that unit** (988); the unit has an unresolved stop (995); a slot reports motion (1000); or a job is active, paused or not (unit_settings.py:28).
- today: `EditResult(False, ...)` -> `gcmd.error` on the console; nothing changes.
- message: "head h1 retains filament from unit ace0; unload or resolve it first" / "unit ace0 has unresolved stops; run OPENACE_RECOVER" / "a job is active; change unit/source settings after the job is cleared"
- should: split by what the edit does. A *source* setting (`path_clear_mm`, `unload_mode`, `feeder_hold_mm`, `feeder_to_inlet_mm`) reopens nothing (`_activate_unit_settings` only rebuilds units whose registration changed, 1006) and should be accepted whenever no motion command is executing -- including with filament loaded and during a paused print. That is exactly the moment an operator needs it: a retry refused with "path_clear_mm must be measured" cannot be answered while the head still holds the filament. Keep 982 and 1000 (really moving). For a *registration* change (rebinds the port) keep "not while a slot is moving", drop "retains filament" and "run RECOVER".
- risk of changing: medium -- a changed distance takes effect on the next move; that is the intent, but check nothing caches the old value mid-operation.

### klipper/extras/openace.py:1059 unit binding validation before saving (1075, 1077)
- class: KEEP
- trigger: UNIT_ADD/SET would make two units select the same endpoint, or discovery errors.
- today: edit refused, console error.
- message: "units ace0 and ace1 select the same endpoint ...; no configuration was saved"
- should: input validation; same harm as 675.
- risk of changing: low.

### klipper/extras/openace.py:1098 settings option validation (1105, 1108)
- class: KEEP
- trigger: unknown parameter name; both USB_SERIAL and USB_PATH.
- today: `gcmd.error`.
- message: "openace: unknown setting(s): ..." / "openace: choose USB_SERIAL or USB_PATH, not both"
- should: typed-command validation.
- risk of changing: low.

### klipper/extras/openace.py:1225 UNIT_ACCEPT: unknown unit / nothing to accept (1225, 1227)
- class: KEEP
- trigger: UNIT= not configured, or the unit has no identity change pending.
- today: `gcmd.error`.
- message: "openace: no unit 'x' is configured" / "openace: unit ace0 has no unresolved identity change to accept"
- should: typed-command validation.
- risk of changing: low.

### klipper/extras/openace.py:1229 UNIT_ACCEPT refused while a job is active
- class: SOFTEN
- trigger: a unit was flagged replaced (identity differs after a reconnect, e.g. after a USB hub reset or a `usb_path`-bound unit) and a print exists, running or paused.
- today: `gcmd.error`; the unit stays refused, so every tool it feeds stays unusable for the rest of the print.
- message: "openace: a job is active; finish or cancel the print before accepting a different unit"
- should: allow it while the print is paused (as SET_CLEARANCE, LOAD_DIRECT do), mark the unit's heads unknown as now, and let RESUME reconcile. The message must never tell an operator to cancel (rule 1). Refuse only while actually printing, with "pause first".
- risk of changing: medium -- after accept the loaded record is unknown; RESUME must cope (it already has to after any disconnect).

### klipper/extras/openace.py:1232 UNIT_ACCEPT refused while an operation is in progress
- class: KEEP
- trigger: `self.operation` set.
- today: `gcmd.error`.
- message: "openace: <operation> is in progress; wait for it to finish"
- should: accept closes and reopens the port; doing that under a running feed loses its stop. (Becomes wrong only through 1807's stale trial hold.)
- risk of changing: medium.

### klipper/extras/openace.py:1234 UNIT_ACCEPT refused over an unresolved stop
- class: SOFTEN
- trigger: `coordinator.stop_pending[unit]` is set (a stop to the old/absent unit was never confirmed).
- today: `gcmd.error`.
- message: "openace: unit ace0 has an unresolved stop; run OPENACE_RECOVER first"
- should: proceed. The stop was owed by a device that is, by the operator's own statement, no longer the one attached; accept already reopens, re-identifies and marks every head unknown. Requiring RECOVER first is a prove-the-state step (rule 5) -- and RECOVER on a refused unit has nothing to talk to.
- risk of changing: medium -- confirm RECOVER can clear `stop_pending` afterwards, or clear it on accept.

### klipper/extras/openace.py:1240 UNIT_ACCEPT refused when the identity cannot be saved (1240-1246)
- class: SOFTEN
- trigger: persistence is unconfigured/corrupt/incompatible, or the SAVE_VARIABLE write fails.
- today: `gcmd.error`; unit stays refused.
- message: "openace: cannot accept unit ace0 while persistence is unusable: ... openACE will not overwrite the stored document to do it." / "accepting unit ace0 failed, so nothing was changed: ..."
- should: accept for this session and warn that it will be asked again after a restart. `_remember_identity` (902-933) already implements exactly that "known for this session but not saved" path for the automatic case.
- risk of changing: low.

### klipper/extras/openace.py:1258 _busy_heads: reservations and unconfirmed stops block edits until RECOVER
- class: SOFTEN
- trigger: the coordinator still holds a reservation (kept on purpose by a failed/aborted operation, or by a stopped qualification trial) or a unit has an unconfirmed stop; every head that unit feeds counts as busy. Consumed by the Editor for route edits (`check_route_change`) and identity edits (`_source_busy`, commands.py:255), and by `_unit_settings_busy` (984, 991) and RESET_STATE (2497).
- today: OPENACE_MAP_TOOL / ASSIGN_SLOT / UNMAP_TOOL / SET_FILAMENT fail with a console error.
- message: "head h1 is reserved by <op>, an operation in progress; route changes are rejected until it is released" / "is fed by unit ace0, which ..."
- should: count only operations that are executing now. A reservation left behind by an operation that has already ended, and a stop that is merely unconfirmed, are bookkeeping; editing a filament label or a tool row moves nothing. Keep the block only for heads/units with a live command.
- risk of changing: medium -- a route edit under a truly unresolved stop changes which head the later confirmation is attributed to; acceptable if the stop record carries its own head list.

### klipper/extras/openace.py:1285 route edits refused while a job is active
- class: KEEP
- trigger: any tool-map / wiring edit while a job map is frozen (print running or paused). `_job_active` reconciles print state first.
- today: edit refused, console error.
- message: "a job map is active; wiring changes are rejected until the job completes or is cleared"
- should: remapping tools under a print changes which spool a later T<n> pulls -- wrong material in the part (ruined print).
- risk of changing: high.

### klipper/extras/openace.py:296 filament identity edits allowed only while paused
- class: SOFTEN
- trigger: OPENACE_SET_FILAMENT (and the AFC SET_COLOR/SET_MATERIAL path through the Editor) while a print is running, not paused. `identity_edits_allowed` is `print_state == "paused"`, so a running job turns an identity-only edit into the route-edit refusal.
- today: console error, with a message about wiring that does not describe what was typed.
- message: "a job map is active; wiring changes are rejected until the job completes or is cleared"
- should: allow relabelling any source that is not loaded in a head right now (someone swaps a spool in an idle slot mid-print and wants to say what it is). Keep the refusal only for the source currently feeding a head, where the temperature would change under the nozzle, and say that.
- risk of changing: medium -- the job's frozen expectations must not be silently rewritten for an in-use source.

### klipper/extras/openace.py:1343 no save_variables: persist raises
- class: KEEP
- trigger: `[save_variables]` is not configured.
- today: `RuntimeError`, caught by every caller (edits refuse with the reason; `_persist_loaded` and `_remember_identity` carry on in memory).
- message: the NO_PERSISTENCE text
- should: an edit that cannot be remembered would silently revert at restart. Motion paths do not depend on it.
- risk of changing: low.

### klipper/extras/openace.py:1528 ID= format check
- class: KEEP
- trigger: a command carries ID= that is not 1-96 of `A-Z a-z 0-9 _ -`.
- today: `gcmd.error` before the operation starts.
- message: "openace: ID must be 1-96 characters of A-Z a-z 0-9 _ -"
- should: input validation of a caller-supplied token that is echoed into printer status. (If softened: ignore the bad ID and run the operation under openACE's own.)
- risk of changing: low.

### klipper/extras/openace.py:1930 _fence: write refused against superseded editor data (1940, 1943)
- class: SOFTEN
- trigger: EXPECT_SESSION differs from the session, or EXPECT_REVISION differs from `_refresh_editor_revision()`. That revision (1564-1578) moves not only on configuration edits but when any slot's presence flips to/from empty, when the USB candidate list changes (rescanned every 10 s), and on any identity change including RFID reads. Called by UNIT_ADD/SET/REMOVE/ACCEPT, SOURCE_SET/RESET, MAP_TOOL, ASSIGN_SLOT, UNMAP_TOOL, SET_FILAMENT, RENAME_UNIT.
- today: `gcmd.error`; the screen must re-read and the person re-enter the edit.
- message: "openace: the editor data changed since this edit was prepared (revision 12, now 13); read it again"
- should: keep the session check; compare EXPECT_REVISION against `store.config_revision` (what the edit could actually conflict with) rather than a signature of live sensor state. An edit to slot 1's colour should not bounce because slot 3 ran out or a USB device appeared.
- risk of changing: low -- contract note for the WM+ screen (it would send config_revision, already published).

### klipper/extras/openace.py:1945 edit-command plumbing and argument checks (1947, 1961, 1973, 2006)
- class: KEEP
- trigger: an Editor result that is not ok (`_apply`), an `EditError` (`_editor_call`), SLOT without UNIT (`_destination_args`), SET_FILAMENT with neither UNIT nor HEAD.
- today: `gcmd.error` with the Editor's text.
- message: "openace: SLOT='2' given without UNIT; ..." / "openace: OPENACE_SET_FILAMENT needs UNIT and SLOT (an ACE slot) or HEAD (a hand-fed head)"
- should: translation and typed-command validation only; the refusals themselves live in openace/binding/commands.py (other area).
- risk of changing: low.

### klipper/extras/openace.py:1807 _sync_qualify_operation holds `operation` for a stopped or aborted trial
- class: SOFTEN
- trigger: a qualification/maintenance trial exists in state open, stopped or aborted (`coordinator.current_trial()`, qualify.py:231). Called from 3918, 4459, 4628, 4661, 4720, 4737.
- today: `self.operation = "qualify #n"` stays set until the trial is resolved or OPENACE_RECOVER runs. While set: tool-map port refuses (123/138), UNIT_ACCEPT (1232), UNLOADED_DIRECT (2275), LOAD_DIRECT (2318), RESET_STATE (2492), unit/source settings (982), ACE auto-reconnect (822) and hand-fed settle (468) are all blocked.
- message: "openace: qualify #3 is in progress; wait for it to finish"
- should: hold `operation` only while a trial step is actually executing. A trial the operator stopped (rule 7) or that aborted is over; it should release on its own, not wait for RECOVER (rule 5). The message is also untrue -- nothing is in progress and waiting does not help.
- risk of changing: medium -- the trial's reserved head/slot must be released in the coordinator at the same time (other area).

### klipper/extras/openace.py:2036 OPENACE_SET_CLEARANCE checks (2038, 2040, 2044, 2046, 2049, 2051, 2055, 2060, 2067)
- class: KEEP
- trigger: missing/unknown HEAD, missing MM, MM outside 0..10000, print running (paused is allowed), no coordinator, head has no slot-fed tool, fingerprint or save failure.
- today: `gcmd.error`.
- message: e.g. "openace: OPENACE_SET_CLEARANCE is refused while a print is running"
- should: typed-command validation. The running-print refusal is defensible: a hand-typed clearance that is too long drives the next fast load into the hub/extruder at speed (jam), and paused is permitted.
- risk of changing: low.

### klipper/extras/openace.py:2079 _direct_head: HEAD missing/unknown, no hand-fed tool for it (2081, 2084, 2089)
- class: KEEP
- trigger: LOAD_DIRECT / UNLOADED_DIRECT without HEAD, with an unknown head, or for a head no tool loads by hand.
- today: `gcmd.error`.
- message: "openace: no tool loads h1 by hand; define one first, for example OPENACE_MAP_TOOL TOOL=<n> HEAD=h1"
- should: typed-command validation; "a tool IS the route" is the owner's model, and the message says what to do.
- risk of changing: low.

### klipper/extras/openace.py:2092 hand load refused while the record says ACE filament is in the head
- class: KEEP
- trigger: the head's record is `loaded` from an ACE slot.
- today: `gcmd.error`.
- message: "openace: head h1 holds filament from ace0:1; run OPENACE_UNLOAD HEAD=h1 first, then load it by hand"
- should: pushing a second filament into an occupied head/hub jams it. Caveat: it trusts the record, not the sensor; if the record is stale and the sensor reads clear the operator has to run an unload of nothing. Acceptable, but an obvious place to consult the head sensor (rule 4).
- risk of changing: medium -- a filament parked just above the sensor still collides.

### klipper/extras/openace.py:2208 dryer command: no driver / request refused (2212, 2217)
- class: KEEP
- trigger: UNIT not connected or without dryer control; the driver declines the request.
- today: `gcmd.error`.
- message: "openace: OPENACE_DRY: unit ace0 is not connected or has no dryer control"
- should: typed-command validation; nothing to act on.
- risk of changing: low.

### klipper/extras/openace.py:2221 dryer command fails when the unit does not answer in 8 s
- class: SOFTEN
- trigger: no acknowledgement within 8 s, or any state other than `acknowledged`.
- today: `gcmd.error` -- although the request was written and may well have been applied. If the command came from a print file or macro, a `gcmd.error` ends that print.
- message: "openace: OPENACE_DRY unknown: the unit did not answer in time"
- should: retry once (the ACE is known to drop overlapping requests), then report with `respond_info` that the dryer state is unconfirmed and let `openace_dryer` show the truth. Never raise for a dryer.
- risk of changing: low.

### klipper/extras/openace.py:2227 OPENACE_DRY argument and material-limit checks (2234, 2245, 2250, 2255)
- class: KEEP
- trigger: both TEMP and MATERIAL; TEMP above the limit set by the materials present; material not available; no TEMP when limits are unknown.
- today: `gcmd.error`.
- message: "openace: OPENACE_DRY refused: 70 C is above this unit's limit of 55 C, set by slot 2 (PLA)"
- should: over-temperature softens filament gripped in the feeder (deformed filament, jam). Real harm; owner-requested.
- risk of changing: medium.

### klipper/extras/openace.py:2273 OPENACE_UNLOADED_DIRECT refused while a print is running
- class: SOFTEN
- trigger: job active and print state is not paused.
- today: `gcmd.error`.
- message: "openace: OPENACE_UNLOADED_DIRECT is refused while a print is running"
- should: accept. The command moves nothing; it records "empty" only when the head sensor does not read filament (2287). During a print that is at worst a true statement about an idle head. If it is raised from a print-time macro, the `gcmd.error` would end the print.
- risk of changing: low.

### klipper/extras/openace.py:2275 UNLOADED_DIRECT refused while an operation is in progress
- class: KEEP
- trigger: `self.operation` set.
- today: `gcmd.error`.
- message: "openace: <operation> is in progress; wait for it to finish"
- should: avoids writing a head record under an operation that is about to write its own. Cheap and momentary (except through 1807).
- risk of changing: low.

### klipper/extras/openace.py:2278 UNLOADED_DIRECT duplicate "holds ACE filament" check
- class: REMOVE
- trigger: never: `_direct_head` (2092-2094), called at 2271, raises on the identical condition first, and nothing yields in between.
- today: unreachable.
- message: "openace: head h1 holds ACE filament from ace0:1; use OPENACE_UNLOAD HEAD=h1"
- should: delete; dead code that reads like a second gate.
- risk of changing: low.

### klipper/extras/openace.py:2287 UNLOADED_DIRECT refused while the head sensor reads filament
- class: KEEP
- trigger: head sensor reads present.
- today: `gcmd.error`.
- message: "openace: head h1 still reads filament at its sensor; pull it clear first"
- should: this is rule 4 applied correctly -- recording "empty" over a present reading would let an ACE load be pushed into an occupied head (jam). Unreadable sensor (None) is accepted on the operator's word.
- risk of changing: medium.

### klipper/extras/openace.py:2290 UNLOADED_DIRECT "record could not be saved"
- class: REMOVE
- trigger: never: `LoadedRegistry.set` returns None (openace/model/loaded.py:96), so `is False` cannot be true.
- today: unreachable.
- message: "openace: head h1 is empty, but the record could not be saved"
- should: delete. If it were live it would be wrong anyway: the in-memory record is already set, and `_persist_loaded` (1293) deliberately treats a failed write as a warning, not a failure.
- risk of changing: low.

### klipper/extras/openace.py:2316 OPENACE_LOAD_DIRECT preconditions (2317, 2319, 2322, 2335)
- class: KEEP
- trigger: print running (paused allowed); another operation in progress; printer target cannot move; no temperature known and none given.
- today: `gcmd.error`.
- message: "openace: OPENACE_LOAD_DIRECT is refused while a print is running" / "openace: no temperature for head h1: ..."
- should: the command selects, parks and heats a head -- toolhead motion during a print's moves ruins the print; priming without a temperature is cold extrusion.
- risk of changing: high.

### klipper/extras/openace.py:2339 LOAD_DIRECT relays coordinator refusals as hard errors (2341, 2360)
- class: SOFTEN
- trigger: `routing.prepare_direct` / `complete_direct` return not-ok. Their own preflights (openace/coordinator/select.py:357-372, 408-427) include "an operation is in progress; run OPENACE_RECOVER", "resources busy; run OPENACE_RECOVER", and on DONE "head h1 is not mounted; prepare the manual load first".
- today: `gcmd.error`; no retry; the operator starts over.
- message: "openace: h1 preparation failed at reserve: resources busy; run OPENACE_RECOVER" / "openace: manual load of h1 did not complete: head h1 is not mounted; prepare the manual load first"
- should: on DONE, if the head is no longer the mounted one, re-select and park it (the handler has everything `prepare_direct` needs) instead of sending the person back a step -- same family as "unload head is no longer parked". A stale reservation should not require RECOVER for a hand load (see 1258). Genuine motion failures can stay console errors: this command is not allowed in a running print.
- risk of changing: medium -- re-selecting moves the toolhead; fine since a print cannot be running, and a paused print restores position on RESUME.

### klipper/extras/openace.py:2350 LOAD_DIRECT DONE refused unless the sensor reads True
- class: SOFTEN
- trigger: the head has a filament sensor and the coordinator's cached snapshot value is not exactly True -- that includes None (unreadable / no report yet) as well as False.
- today: `gcmd.error`.
- message: "openace: head h1 still reports no filament (sensor says None); push it in further, or check the sensor"
- should: refuse only on a live False (that is rule 4, and prevents priming air and recording a load that is not there). Treat None as "no evidence" and accept on the operator's word, exactly as UNLOADED_DIRECT does at 2289. Read the sensor live (`printer_actions.read_presence`) rather than from `snapshot().sensors`, which can lag. The same test is repeated in select.py:419, so one of the two is redundant.
- risk of changing: low.

### klipper/extras/openace.py:2388 OPENACE_FEED_INFO gives up politely (2397, 2405, 2408)
- class: KEEP
- trigger: unit not connected; no answer in 2 s; driver returned an error.
- today: `respond_info` and return; never raises.
- message: "openace: FEED_INFO: ace0 did not answer within 2 s"
- should: read-only diagnostic; this is the right shape for a non-critical command (compare 2221).
- risk of changing: low.

### klipper/extras/openace.py:2482 OPENACE_RESET_STATE: FORCE, persistence, job, operation (2483, 2486, 2489, 2493)
- class: KEEP
- trigger: FORCE not given; no save_variables; a job is active; an operation is in progress.
- today: `gcmd.error`.
- message: "openace: a job is active (...); resetting the configuration under a running print would change where its tools resolve. Finish or cancel the print first."
- should: a destructive typed command; resetting maps under a print sends later tool changes to the wrong spool. Wording only: drop "or cancel" (rule 1).
- risk of changing: high.

### klipper/extras/openace.py:2497 RESET_STATE refused while resources are "held"
- class: SOFTEN
- trigger: `_busy_resources()` reports any reservation or unconfirmed stop (same sources as 1258, including a stopped qualification trial).
- today: `gcmd.error`.
- message: "openace: resources are still held (...); resetting would discard the wiring that says what they belong to. Run OPENACE_RECOVER and let every stop be confirmed first."
- should: proceed. RESET_STATE FORCE=1 is the operator's "start over"; it is the command people reach for precisely when state is confused, and it is gated on first proving the state (rule 5). In-flight operations are already excluded at 2492. Carry the unit-level stop obligations across (they are keyed by unit, and the units are rebuilt from the same registrations) and drop head reservations.
- risk of changing: medium -- a reset re-opens units whose registration changed; do not close a port with a stop still being written.

### klipper/extras/openace.py:2508 RESET_STATE: fresh state invalid / write failed (2516, 2521)
- class: KEEP
- trigger: config overrides are incomplete for a fresh store; SAVE_VARIABLE fails.
- today: `gcmd.error`; live configuration unchanged.
- message: "openace: reset failed, so nothing was changed: ..."
- should: commit-then-swap protection for a destructive edit; no motion involved.
- risk of changing: low.
