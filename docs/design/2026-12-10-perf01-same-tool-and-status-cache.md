# PERF-01: a same-tool T<n> is a true no-op; status is rebuilt on change, not on a timer

Status: rev 2b (tracker PERF-01, 2026-12-10): rev 2 (rb34-review's A1 and lows) plus the Orca evidence and the M109
T5 trace. **Part B is dropped** (lead decision on WM+'s on-board numbers, below); PERF-01 ships Part A only. Base: `wip/int24` at `2da2f6f`. Read-only analysis; the
printer was printing and was not touched.

## What was seen (int-24, live print, 2026-12-10)

The owner saw a short freeze right after the purge line. The vendor client re-sent its print-start scripts late, and
openACE received T1 twice (14:23:32.890 and :33.542) while T1 / A1 was already selected and loaded in Head 2. Each
reported "A1 loaded into Head 2" in 0.1 s / 0.0 s, with no status reads or builds.

### Finding A: a same-tool T<n> never waits for moves, but it heats and can wait on the heater

The path (line numbers at `2da2f6f`):

- `openace.py:4917` `_make_T` → `_select` (`:4935`). In a print it captures the pause evidence (`:4939` →
  `openace_printer_base.py:117-142, 205-217`): a direct SAVE_GCODE_STATE copy and the heater targets. No script, no
  wait.
- `_select_impl` → `routing.select` → `select.py:1088` `_select_destination_once`. With the head loaded, verified and
  naming the requested slot, `needs_change` is False (`:1168`). It still:
  - opens an operation with reservations (`:1234`) and `begin_printer` (`:1252`);
  - sets the heater (`:1268-1272`): `set_temp(load_temp)`, where `load_temp` = `selection_temperature` (the slicer's
    expectation for the tool, else the identity's nozzle_temp). On the ZR-Ultra that is `M99104 S.. T<i>`
    (`openace_adapter_zr_ultra.py:26-28`; upstream M104, a lookahead callback, no flush);
  - waits in `heater_ready` (`motion_executor.py:280-310`): immediate when within the ready band, otherwise it blocks
    until the heater gets there;
  - in a print, keeps the feed assist in the state the print needs (`assist.py:449-475`): nothing when the owner is
    already enabled for the slot; the RB-31 tail release when `_on_tail(d)`; otherwise it starts an owner (unit I/O);
  - begins and finishes a progress record (a UI rebuild) and finishes the operation (`end_printer`).
- After success, at idle, `openace.py:5102` `heater.idle_standby` sets the same head to `standby_temp`
  (`openace_heater.py:150-170`; 0, off).

The only motion barrier on the selection path is `openace_printer_base.py` `_run_script` (`:716-874`), which always
ends with `_barrier()` = `toolhead.wait_moves()` (`:876-889`). It is reached only through `select_head`, at
`select.py:1275` (another head active) or `:1283` (active but not mounted). With the head active and mounted, neither
runs: no vendor `_CHANGE_TOOL`, no `wait_moves`.

So openACE's two T1s at 14:23:32 did not drain the queue. They were 0.1 s / 0.0 s non-move commands, which do not
flush Klipper's lookahead. The freeze more likely came from the re-sent vendor start script itself, whose content is
not in this repository.

**A real print bug, found on the way:** a same-tool T<n> overrides the temperature the slicer set before it and waits
for the new target. When they differ (a first-layer or purge-line temperature against the tool's temperature), the
T command blocks while the heater moves, the G-code stream stops, and the motion queue drains. At idle, a same-tool T
heats the head, waits, then turns it off.

### Finding B: status is rebuilt on a timer, whether anything changed or not

- `openace` (`openace.py:2526`): a TTL cache of `STATUS_CACHE_S` = 0.5 s (`:2524`; armed only under the real klippy,
  `:763`). Every 0.5 s it rebuilds in full (`_get_status_now`, `:2539`), then compares sections
  (`reuse_equal_sections`, REL-04 F2a). The comparison saves serialisation, not the build.
- `openace_ui` (`ui_status.py:494-528`, `UiPublication`): interval `UI_INTERVAL_ACTIVE_S` = 0.25 s while printing
  (`openace.py:8522-8533`), so it rebuilds on every Klipper read during a print and compares the content after.
- `openace_editor` (`_EditorLookup`, `openace.py:287`) is signature-cached already (0.04 ms).

Bench, WSL x86 host, `test_full_extra` rig (ZR-Ultra adapter, 2 heads, 1 ACE, T0 loaded), 200 calls each:

| object | per build | size |
|---|---|---|
| `openace` | 1.67 ms | 12.5 KB (the printer's is ~18 KB) |
| `openace_ui` (source / through get_status) | 0.61 / 0.80 ms | 2.4 KB |
| `openace` cached hit | 0.002 ms | |

Scaled by an assumed 5-10x for the printer's controller (not measured on the printer): ~10-20 ms per `openace` build
x 2/s, plus ~4-8 ms x 4/s for the UI, about 3-7 % of the reactor while printing. Unlikely to freeze motion (the MCU
queue is seconds deep, each build a few ms), but steady waste on a single-threaded reactor (see the 2026-11-27
performance findings).

## Part A: a same-tool T<n> is a true no-op

### The print start (why the no-op is safe there)

WM+'s live START_PRINT (`~/source/Wondermaker_plus/config/live/macros.cfg`, e67071d1; stock 1.1.08 has the same
order) runs, after homing, bed heat and mesh:
- `:183` `M400`; `:192` `T{INITIAL_TOOL}` (the select);
- `:213` `M109 S{EXTRUDER} T{INITIAL_TOOL}` (EXTRUDER = Orca's `[nozzle_temperature_initial_layer]`, from the
  sliced start line `START_PRINT EXTRUDER=... INITIAL_TOOL=...`,
  `tests/binding/fixtures/orca_zru_fastpurge_4x3x3.txt:405`);
- `:219` the purge line (`G1 Y150.0 E20 F1000.0`);
- `:231` `T{INITIAL_TOOL}` again, right after the purge line.

So the first extrusion of every job is preceded by START_PRINT's own `M109` to the first-layer temperature, after
the select.

**Orca's file (WM+, matched against the int-24 log):** right after the START_PRINT line, the owner's sliced file has
`T5` and then `M109 S220 T5`. So Orca also heats the initial tool itself with M109, after its T. Decision: **the no-op applies everywhere, including before the first extrusion**; the heat a print
needs comes from the start macro and the slicer, never from a same-tool T. And `:231` is the T the owner saw right
after the purge line: today it sets the heater from the first-layer temperature to the tool's temperature and, when
they differ, waits for it, with the purge line's moves draining.

### The two same-tool selects at 14:23:32.9 and :33.5 (M109 T5 trace)

Neither M109 path selects a tool:
- openACE's routed M104/M109 (`openace_heater.py:278-396`, `make_wrapper`): resolve the tool through the job map
  (`route_temp_command`), then `heat_physical(_checked)` on the physical index (`M99109 S.. T<i>`); "defer" records a
  pending target. No `_select`, no `routing.select`.
- WM+'s M109 macro (`config/live/macros.cfg:882-905`): maps `T` through `box_modify_t<T>`, then
  `SET_HEATER_TEMPERATURE` and `TEMPERATURE_WAIT`. No `T<n>`.

So `M109 S220 T5`'s `T5` heats, it does not select. The two selects 0.65 s apart are the two `T` lines that come right
after the purge line: START_PRINT's own `:231` `T{INITIAL_TOOL}`, then Orca's `T5`. Each was a same-tool T; under
Part A both are no-ops, and Orca's `M109 S220 T5` sets and waits for the temperature itself.

### Where

One predicate, `same_tool_noop(selection, paused)` (`select.py`, pure: it reads, never writes or yields), used in
two places:
- **The binding** (`openace.py` `_select`, before `progress.begin` at `:4957`): when it holds, the binding runs its
  own preflight (`_select_impl` up to `routing.select`), then `routing.select_noop(tool, d)` instead of
  `routing.select`, and never begins or finishes a progress record (no UI churn). Nothing between the predicate and
  `select_noop` yields to the reactor, so the state it judged is the state it acts on.
- **The coordinator** (`_select_destination_once`, for callers without the binding, `select_tool`): after
  `_resolve_kind_change`, before any reservation (between `:1168` and `:1234`).

Both return `Outcome(True, ALREADY_LOADED, "already loaded", op)`, where `ALREADY_LOADED` is a new stage constant.

### When (all must hold)

1. `tool == self.current_tool` and `self._head_tool.get(d.head) == tool`. After a restart `current_tool` is None, so
   the first same-tool T takes the full path; intended: it re-establishes the assist and the heat evidence once.
2. The destination resolved for this command is the one the head's record names (the binding resolves through the
   job map: a changed mapping is a different destination and fails this).
3. The head's record: `loaded`, verified, `destination == d`; `needs_change` False, with no recycle and no reseat for
   this head (`_in_transit_recycle`, `_in_transit_reseat`).
4. `printer.snapshot()`: `active_head == d.head` and `mounted[d.head]`.
5. The head sensor reads present (trusted, owner rule), where the head has one.
6. **No pause record for this job** (A1): the `paused` captured at `select.py:1094-1099`, BEFORE
   `_supersede_pause` (`:1101`) clears it through `resume()`; never `self.paused` read after. In the binding, the
   predicate runs before any supersede. Also no recovery obligation and no unresolved stop on the head's units.
7. The feed assist is already in the state the print needs: in a print (`print_active`), an owner enabled for `d`
   (state `ASSIST_ENABLED`, direction feed, the unit's current session); at idle, no owner on the head.
8. Not `_on_tail(d)`: a re-select in a print releases a held tail (RB-31 B4), so it keeps the full path.
9. A hand-fed head (`d.is_direct`) keeps the full path (`_confirm_direct`); this item is about ACE routes only.

If any one fails, the full path runs exactly as today.

### What it skips

The operation and its reservations, `begin_printer` / `end_printer`, `set_temp`, `heater_ready`, `select_head` (and so
the vendor `_CHANGE_TOOL` and its `wait_moves`), the purge, any assist start or stop, the binding's progress
begin/finish (`:4957`, `_progress_result`), and `heater.idle_standby` (`:5102`), skipped on the typed signal
`outcome.stage == ALREADY_LOADED`, never on reason text. Nothing moves and no heater is touched.

### What it still does

- In the binding, as today: `_reconcile_print_state`, the pause-evidence capture in a print (`:4939`),
  `_require_established`, `_resolve_or_error`, the unit-blocked and operation-in-progress refusals, and the C4
  `_checkpoint` before success (a latched fault still pauses).
- `_selection_from_tool` / `job_key` provenance, `current_tool`, `_head_tool[d.head]` and, in the binding,
  `_current_tool`.
- The existing console line "A1 loaded into Head 2", unchanged. The log line `openace: T%d -> %s (already loaded)`
  at INFO only; no extra console text.

### Tests (written first, each failing on `2da2f6f` unless marked a guard)

1. In a print, T1 with A1 loaded, active and mounted, the assist owner enabled: no `select_head`, no `set_temp`
   (no `M99104` in the fake printer's calls), no `wait_moves`, no operation opened, no progress record begun; the
   heater target the slicer set (different from the tool's temperature) is unchanged; the console line is the usual
   one; INFO has "(already loaded)".
2. At idle, the same T1: the heater target is unchanged and `idle_standby` does not run.
3. Guard: a head that is active but not mounted takes the full path (mounts it).
4. Guard: a held tail (`_on_tail`) takes the full path (RB-31 release).
5. A latched fault still pauses (C4) and does not report success.
6. Guard: a changed mapping (T1 now names A2) takes the full path.
7. A1: a pause record for this job, with the coordinator's own ordering (`paused` captured, then
   `_supersede_pause` clears it): the full path runs.
8. Guard: in a print with no assist owner, the full path starts it.
9. The print start, modelled on START_PRINT `:192-:231`: A1 already loaded; `T1`, `M109 S215 T1`, a purge
   `G1 E20`, `T1`: the heater ends at 215, neither T changes it, and the second T returns without waiting.
10. Guard: after a restart (`current_tool` None) the first T1 takes the full path.

## Part B: dropped (2026-12-10)

WM+ measured on the board (`_WMP_STATUS_COST`, single calls about 1.2 s apart at idle, so real rebuilds behind a
stale TTL): `openace` 0.13-0.23 ms, `openace_ui` 0.34-0.95 ms per rebuild. At 2-4 rebuilds/s that is about 0.3 % of a
core, well under rev 1's estimate scaled from the x86 bench (10-20 ms). The saving does not justify a signature cache's
stale-screen risk and its complexity (owner: no over-building). Rev 2's Part B (the input-signature key, the 5 s
max-age, the audit table and the stale-cache detector) was built and is reverted on the branch (`c5d3b7c`); it stays
in the history should the numbers change.

## Not in scope

- The vendor client's late re-sent start scripts (vendor and WM+ side).
- Status caching (Part B, dropped above).
