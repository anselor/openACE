# Roadmap and known limitations

Everything under "Not built" is **not built**. It is recorded here so that a gap is recognisable as a
deliberate boundary rather than a defect, and so nobody spends an evening looking for a feature that
was never written. Items that were on this list and have since been built are under
"Done since this list was written", further down.

The first release is scoped as a toolhead loader and filament swapper with full operator control of
topology and inventory. That scope was chosen deliberately, and the items below were left out of it
just as deliberately.

## Release plan

The owner confirmed this grouping on 2026-11-28 ("reasonable for now"), with humidity drying moved
into R1. Items marked *decided* carry an explicit owner decision; the rest are placed by judgment. **R0** is openACE working reliably on the owner's
ZR-Ultra with the WonderMaker+ screen. **R1** is the first public release. The tracker has the
detail for anything with an id.

### R0: working on the ZR-Ultra

- Try on hardware what was changed on 2026-11-28: Resume after a pause, Extrude/Retract while paused
  (`OPENACE_JOG`), Stop in a print and in a calibration, hand-fed load and unload (idle and paused),
  the ACE-disconnect notice.
- **Every reasonably addressable way a print can be lost** (*decided*: part of R0). Known today: a
  swap that fails during print start (Resume replays the start sequence; RB-14) and a fault inside a
  vendor macro openACE has not wrapped (AUD-06). With it, a clear division of responsibility
  (*decided*): openACE stays printer-agnostic; printer-specific knowledge lives in openACE's printer
  target layer or in WonderMaker+.
- Pull-back limit on the hub swap path, which needs the ACE's reverse under-read measured (AUD-02).
- The remaining proof-of-state checks from the refusal audit (AUD-05).
- A second ACE: detect, adopt, assign slots from the screen.
- Continue a saved print after a power loss, with the screen (*decided*: restore the map, select
  the tool that was printing, continue).
- Merge `rebuild` to `main`.

### R1: first public release

- **RFID tag reading, Anycubic tags only** (*decided*). Stock ACE firmware is enough; modified
  firmware that reads other makers' tags is not a dependency. Today the call site exists and is
  hardcoded off because no reader protocol has been verified; until it is built, filament identity is
  what you tell openACE it is.
- **Unit driver interface review** (*decided* to do before release; the public renames it found
  are done: a head's feed is `unit` or `direct`, and the maintenance commands are
  `OPENACE_UNIT_RETRACT` / `OPENACE_UNIT_FEED`): look at the interface a filament
  unit driver implements and make the small changes that keep config keys, saved state, status fields
  and commands from having to break when another kind of unit is added. Finding, not a decision: the
  core already reads units only through that interface, but registration is hard-coded to the two ACE
  generations and opening a unit assumes a framed serial port, so a non-serial unit needs a driver
  registry and a transport-neutral open path.
- openACE's printer config must not depend on WonderMaker+ macros (tip shaping ships with openACE;
  REL-04).
- Remove the qualification and measurement leftover (AUD-04).
- **Humidity-controlled drying** (*decided*: R1): run the dryer from the unit's humidity reading
  rather than only for a set time.
- Ride through a short USB drop without pausing.
- Installer and documentation.
- ACE 1 stays experimental: the owner has no ACE 1, so validation depends on community testers
  (*decided*). Open for it: a short pull-back after each assist stop.

### After R1

- Tag writing (*decided*: on the roadmap; blocked on writable tags to test with).
- Per-material and user-defined tip shaping (*decided*).
- Clog and air-print detection (*decided*).
- Background swap and parallel preload (*decided*: stay on the roadmap).
- Snapmaker U1 (*decided*: planned, not needed for R1).
- openACE's own UI, and Fluidd integration (*decided*: roadmap items).
- Other filament-unit drivers, once the registry and open path above exist.
- Firmware flashing as stand-alone commands (*decided*: never an openACE operation; wrappers may ship
  alongside).
- Spoolman sync; pressure advance stored per spool.
- A guided swap for hand-loaded heads; in-flight assist monitoring; a cheaper resume after a pause
  inside the start macro (the R0 item above fixes the lost-print half of this, not the time cost).
- Distant: substituting a spool on a different head when one runs out.

### Not planned

Deliberate boundaries (*decided*), not gaps:

- **Swap and loadout planning.** OrcaSlicer does it; openACE does not duplicate slicer work.
- **Online updates.**

## Not built

### Background swap while another head prints

A swap happens when the printer is not printing with that head. Preparing the next tool on a parked
head while a different head keeps printing would remove most of the time cost of a tool change, and it
needs a motion model and reservation rules that do not exist yet.

### Parallel preload

Depends on background swap.

### Per-material and custom tip shaping

On the roadmap (owner, 2026-11-28). Today the tip-shaping recipes live in the printer's own macros,
chosen by a coarse material class. Wanted: a recipe per material, and recipes a user can define.
Prior art worth reading first: multiACE's per-material token table (moves, pauses, temperatures and
fan steps, looked up by maker and material, then material, then a default).

### Clog and air-print detection

On the roadmap (owner, 2026-11-28): notice a clog or a head printing air from the sensors a printer
has. Back-pressure where the printer provides it (the Snapmaker U1 does, the ZR-Ultra does not), and
the ACE's own feed travel compared against what the print should be consuming. How much tolerance
that comparison needs is an open question, not a settled rule. See also "In-flight assist
monitoring" below, which is the same gap seen from the ACE side.

### Later

Noted, not scheduled: Spoolman sync; pressure advance stored per spool. Distant: substituting a
spool on a different head when one runs out (today a substitute must feed the same head).

### A guided swap for hand-loaded heads

A head that holds hand-loaded filament is out of swaps: openACE can't pull that filament out, so the
head's ACE tools and slots are blocked (and published as blocked) until someone empties it. A later
version could walk a person through it instead: heat, ask them to pull the filament, confirm the head
is empty with the sensor, then carry on with the swap, or ask for the next spool to be fed by hand.

### A cheaper resume after a mid-print pause

When a fault pauses a print inside the start macro, RESUME replays that macro **whole**. That is
deliberate: a partial replay cannot know which of the macro's side effects already happened, and
guessing is how a printer ends up heating a head it did not select or skipping a step that mattered.

The cost is real, and was measured on hardware on 2026-09-23. A resume after an interrupted start took
two and a half minutes before filament moved again, almost all of it re-homing and re-running a bed
mesh that was still perfectly good.

What already behaves well: the bed stays at temperature across the pause, and openACE drops the
NOZZLE to standby rather than cooking filament in a stationary hotend.

What is missing is a way for a target to say which part of its start macro is safe to skip when the
machine never lost position. That needs a declaration from the target, not a guess by openACE, and it
needs the pause to guarantee that steppers stay energised so position is still trustworthy. Until both
exist, replaying everything is the only honest option.

### In-flight assist monitoring

Feed-assist telemetry is sampled when an assist completes or stops, never while it runs. During a load
this is covered indirectly, because the feed loop has its own no-progress detection and a stalled
assist shows up as a feed that stops advancing. The uncovered case is buffer assist during a print: a
silent stall there depends on your printer's own sensors to be noticed.

## Done since this list was written

### Runout substitution and endless spool (done)

When the ACE slot feeding the printing head runs out, the print continues on the filament left in the
tube. When the tail reaches the head, openACE purges it (`runout_purge_mm`, default 100 mm) and then:
loads the new spool if the same slot has already been refilled, or switches to another slot that
holds the same filament (on the same ACE or on a different one, as long as it feeds the same head), or stays paused until the spool is replaced and `RESUME` is run.

The substitution rule that was the open question is settled as the strict one: only another slot
feeding the same head, with the same maker, material and colour, and only when all three are set on
the slot that ran out.

### Drying control (done; started and held on hardware 2026-11-27, in-print derating not yet checked)

`OPENACE_DRY` and `OPENACE_DRY_STOP` start and stop a unit's dryer. The filament in the unit limits the
temperature, and the temperature is lowered while a print is feeding from the unit. See the
[command reference](commands.md).

### A configuration interface (done on the openACE side)

openACE now publishes status objects for a touchscreen client and accepts the editing commands such a
client sends, including `OPENACE_ASSIGN_SLOT`, which assigns a slot to a head without the client
handling tool numbers, and the `OPENACE_UNIT_*` commands, which register and remove units without a
config edit. The surface is specified in
[contracts/openace-status-v1/README.md](contracts/openace-status-v1/README.md). The screen itself is a
separate project and is not in this repository. In Fluidd and Mainsail the buttons are still macro
facades that run the same commands.

## Supported hardware

| Printer | Status |
|---|---|
| Wondermaker ZR-Ultra | Supported, verified on hardware |
| Snapmaker U1 | **Unsupported.** openACE refuses the target at startup. |

The U1 has a real adapter, probed over the network, that recognises the printer and its vendor
commands. What it does not have is a motion layer, so nothing can drive a print. The adapter, its
config template and its install profile are kept as the starting point for that work.

## Multi-carriage printers

Mount evidence is modelled as one sensor for the machine, not one per head. That is true for both
printers looked at so far. A genuine independent-carriage printer, with a separate sensor per head,
would need that contract widened.

## How to read this page

If something here matters to you, the useful thing is to say which one and why, because the order is
not fixed. Several of these are blocked on a design decision rather than on effort, and a concrete use
case is usually what settles those.
