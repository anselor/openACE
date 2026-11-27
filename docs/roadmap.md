# Roadmap and known limitations

Everything on this page is **not built**. It is recorded here so that a gap is recognisable as a
deliberate boundary rather than a defect, and so nobody spends an evening looking for a feature that
was never written.

The first release is scoped as a toolhead loader and filament swapper with full operator control of
topology and inventory. That scope was chosen deliberately, and the items below were left out of it
just as deliberately.

## Not built

### Runout substitution and endless spool

A genuine filament runout falls through to your printer's own pause behaviour. openACE manages the
runout sensor around its own operations, so a swap does not trip it, but it does not react to a runout
by loading a different spool.

The unanswered design question is the substitution rule: only another slot on the same head, matching
strictly on filament identity, or any compatible slot on any head. Those give different answers on a
multi-head machine and the choice is not obvious.

### Background swap while another head prints

A swap happens when the printer is not printing with that head. Preparing the next tool on a parked
head while a different head keeps printing would remove most of the time cost of a tool change, and it
needs a motion model and reservation rules that do not exist yet.

### Parallel preload

Depends on background swap.

### RFID filament identity

The ACE can read tags. openACE does not: the call site exists and is hardcoded off, because no reader
protocol for these units has been verified. Filament identity is what you tell openACE it is.

### Drying control

Carried over from earlier projects as an idea, never scoped.

### Per-material tip shaping

There is one tip-shaping macro per head. Per-material profiles would need somewhere to store them and a
way to choose between them at swap time.

### A guided swap for hand-loaded heads

A head that holds hand-loaded filament is out of swaps: openACE can't pull that filament out, so the
head's ACE tools and slots are blocked (and published as blocked) until someone empties it. A later
version could walk a person through it instead: heat, ask them to pull the filament, confirm the head
is empty with the sensor, then carry on with the swap, or ask for the next spool to be fed by hand.

### A configuration interface

There is none. Topology and inventory are G-code commands, and the buttons that appear in a web
interface are macro facades that run those same commands. A real configuration surface is roadmapped
behind a Moonraker API, and nothing exists today.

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
