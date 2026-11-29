# No lost prints: faults inside macros, and who owns what (2026-11-28)

Status: **proposal for the owner**. Nothing here is implemented. Owner direction it answers
(2026-11-28): R0 must address every reasonably addressable way a print can be lost, with a clear
division between WonderMaker+ and openACE; openACE stays printer-agnostic and printer-specific
knowledge goes to openACE's printer target layer or to WM+.

## The problem

A filament fault can happen while a g-code macro is part-way through its body: `START_PRINT` selects
the first tool, a tool-change macro calls `T2`, a heat macro waits on a routed heater. openACE cannot
pause and simply return, because the rest of the macro would then run as if the swap had worked
(heat, purge and print with the wrong or no filament). So the fault is raised to unwind the macro, and
something has to catch it once the macro's body is gone.

Today there is one catcher, and only for macros the printer target lists (`VENDOR_START_MACROS`,
`START_PRINT` on the ZR-Ultra). That leaves two ways to lose a print:

1. **A fault inside any other macro a print can reach.** Nothing catches the unwind, Klipper sees an
   error on the print stream and the print ends (`openace/binding/refusal.py`, `UNWIND_UNPROTECTED`:
   the one place openACE knowingly accepts a lost print). On the ZR-Ultra the start-up log names 23
   such macros at every boot.
2. **A fault inside `START_PRINT`.** It is caught and the print pauses, but RESUME re-runs the whole
   macro, which re-homes and re-meshes (two and a half minutes measured on 2026-09-23, and the owner's
   objection on 2026-11-28: "We should not unlock motors as soon as there's any minor pause"). Not a
   lost print, but the recovery is so costly and so alarming that it is treated as one here.

## Proposal

### 1. Catch the unwind everywhere, with no declaration (core, printer-agnostic)

openACE already computes, at start-up, every macro from which one of its own commands can be reached
(`_warn_about_unprotected_macros`). Today it only logs them. Instead it wraps each of them with the
same kind of boundary `START_PRINT` has.

When a fault unwinds into the outermost such boundary during a print:

- the print is paused (Klipper's own pause first, then the printer's pause macro, as today);
- the rest of that macro is **abandoned**, and the boundary returns normally, so Klipper sees no error;
- the failed filament operation is kept as the thing RESUME retries first (this already exists for a
  bare `T<n>` line in a file: "pause and return");
- after RESUME's retry succeeds, the print continues from the **next line of the file**.

What is lost is whatever the abandoned macro would have done after the failed command. For a
tool-change macro that is typically "move back and wipe"; the file's next travel move covers it. That
is a much smaller cost than the print, and it is the same end state a bare `T<n>` line already
produces. A macro whose remainder really matters is handled by rule 2.

Nested macros behave as today: only the outermost boundary catches; inner ones let the unwind pass.
A command typed by a person still just reports an error; nothing is paused.

This removes `UNWIND_UNPROTECTED` and the start-up warning with it. No printer has to declare
anything to be safe.

### 2. "Replay" stays available, but it is the macro owner's job to make it cheap (target + WM+)

For a macro whose remaining body cannot be skipped (print start-up: heat, prime, the rest of the
start sequence), the printer target keeps declaring it, and RESUME re-runs it as today. Two changes:

- openACE adds one neutral parameter to the re-run, `OPENACE_REPLAY=1`, and promises nothing else.
- The macro's owner decides what a replay skips. On the ZR-Ultra `START_PRINT` belongs to WM+, so
  WM+ makes it skip homing and bed mesh when the machine is still homed and the mesh is still loaded,
  and do them when it is not. openACE never learns what homing or a mesh is.

The same split answers the motors question: whether steppers stay energised through a pause, and for
how long, is the printer's pause behaviour (WM+ macros and Klipper's idle timeout), not openACE's.
openACE's part is to never ask for a re-home.

### 3. Faults inside RESUME itself

`RESUME` and `M24` are in the list of 23 because they restore the tool and heat. They are issued by a
person or a screen, not by the print file, so a fault inside them is reported as an ordinary error and
the print simply stays paused; pressing Resume again runs them again. That is already the behaviour
and it is the right one. Rule 1 must not change it (the boundary only acts for commands that came
from the file).

## Who owns what

| Layer | Owns | Must not know |
|---|---|---|
| openACE core (`openace/`) | Deciding pause vs. error; the retry loops for load and unload; what RESUME retries; the boundary mechanism; filament records | Any macro name, position, sensor name or sequence of a particular printer |
| openACE printer target (`klipper/extras/openace_printer_*.py`, `openace_adapter_*.py`, `config/openace-<printer>.cfg`) | Which macros need a replay; park, purge and feed positions; which sensor is which; how to mount a head; the helper macros openACE calls | Screen behaviour; what the printer's own start, pause and resume macros do internally |
| WM+ (macros and screen) | What `START_PRINT`, `PAUSE`, `RESUME` physically do, including what a replay may skip and whether motors stay on; power-loss recovery; every screen control | How a filament swap is retried; anything about the ACE protocol |

Consequences for existing code, to be done as part of this work:

- The tip-shaping recipes currently live in WM+ macros and openACE's config depends on them
  (REL-04). They are filament handling, so they move to the openACE target config.
- The ZR-Ultra target today names `START_PRINT` only. After rule 1 it needs to name nothing else.

## What has to be checked before building it

- That abandoning the remainder is safe for each macro a ZR-Ultra print can actually reach. I have
  not yet read all 23; the ones that matter are those called from a print file or from another macro
  a print calls (`_CHECK_CHANGE_TOOL`, `_WAIT_TOOL_TEMPERATURE`, `M191`, `G29` if used in a start
  sequence). Several of the 23 are calibration and test macros a print never calls.
- That re-registering a `gcode_macro` under a wrapper behaves the same for every one of them as it
  does for `START_PRINT` (rename handling, `rename_existing`, macros that call each other by name).
- That the "retry first, then continue with the next file line" path in RESUME behaves the same when
  the pause came from a macro boundary as it does today for a bare file line.

## What the WM+ source review added (same day, from its macro source; no changes made)

- **A replay flag alone is not enough for `START_PRINT`.** Its entry clears saved context and the
  live bed mesh before any check could run, so "skip homing and mesh" has to be a continuation from
  the stage that had completed, tracked by the macro. That is WM+'s to build; openACE's side is
  unchanged (re-run with the original parameters plus `OPENACE_REPLAY=1`). WM+'s rules for it: reuse
  preparation only for the same file and job with XYZ homed, its Z reference valid and the job's
  mesh still loaded; re-assert temperatures and wait again if they fell; never re-home or re-mesh
  over a part that has been printed on; do not repeat a purge that completed.
- **Motors.** WM+'s pause resets Klipper's idle timeout (600 s on the live config) whose body turns
  extruder heaters off and does not release the steppers; `M84` appears only in end and cancel. To
  be confirmed on the printer, including that no vendor supervisor releases them.
- **Which of the 23 a print file can reach.** On the ZR-Ultra: `START_PRINT` (handled by replay) and
  bare `T<n>` lines (already handled). The tool-change helpers (`_CHECK_CHANGE_TOOL`,
  `_CHECK_CHANGE_TOOL_AGAIN`, `_WAIT_TOOL_TEMPERATURE`) run inside openACE's own selection, where
  openACE already turns a failure into a pause and a retry; the rest are maintenance and calibration
  macros a person runs, plus `RESUME` and `M24` (rule 3). `M191` is slicer-callable but contains no
  routed tool command. So on this printer rule 1 is a safety net for macros nobody has written yet
  and for other printers, not a change to a path a print takes today.
- **A caution to keep in rule 1:** abandoning a remainder is only right because RESUME retries the
  failed selection before the file continues. The boundary must never report the selection as done.
- **Tip shaping:** WM+ agrees the recipes for unit-fed filament belong in openACE's printer target.
  WM+ keeps its own recipe for hand-fed heads.

## How it would be proved

1. In test: for each outcome above, a fault injected inside an undeclared macro during a simulated
   print leaves the print paused with no error on the stream, and RESUME retries and continues.
2. On hardware, with the owner: block a feed during a mid-print tool change that goes through the
   vendor tool-change macro; the print must pause, Resume must retry and carry on. Then block the
   first load inside `START_PRINT`; Resume must not home or mesh.

## Rejected: holding inside the command until Resume

The alternative considered was to never unwind at all: the failed command would wait inside its own
handler until the person presses Resume, retry, and return, so the macro continues exactly where it
was and nothing is replayed or abandoned. It is the most general answer, but while a g-code command
is waiting, Klipper's g-code queue is blocked: a `RESUME` sent by any front end would itself wait
behind the command it is meant to release, and so would Extrude, Retract and temperature changes.
Every control would have to be re-plumbed through a side channel that only a cooperating screen
would use. Too much machinery, and it would make openACE unusable from Fluidd or Mainsail.
