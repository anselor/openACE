# openACE

Klipper support for Anycubic ACE and ACE 2 filament changers on multi-head tool-changing printers.

openACE loads filament from an ACE unit into a specific print head, swaps it during a print, and keeps
track of what is loaded where. It is an **additive** Klipper extension: it symlinks into your existing
Klipper tree and takes over only the commands it needs, leaving every vendor macro it does not own
exactly as it found it.

> **Status: pre-release (0.1.0).** One printer is supported and verified on hardware. Read
> [What openACE does not do](#what-openace-does-not-do) before installing, because the list is short
> but it matters.

## What it does

- **Loads and swaps filament** between ACE slots and print heads, with adaptive feeding, feed assist,
  rollback and recovery from a stall.
- **Direct-fed heads** alongside ACE-fed ones: a head with a spool on top is a first-class destination,
  not a special case, with its own two-step loader for filament you push in by hand.
- **Topology you control.** Which ACE slots feed which head, and which virtual tool maps to which
  destination, are yours to declare and change at runtime.
- **Inventory you control.** Material, colour, temperatures, a name and a spool id per ACE slot, or per
  head for a direct-fed spool.
- **Per-job tool mapping.** A slicer can remap its sliced tools onto your destinations for one print,
  frozen at the start so a mid-print configuration change cannot move the job underneath it.
- **Slicer interop.** OrcaSlicer routing, and AFC-shaped lane data so existing tooling can read your
  inventory.
- **A print is not something to lose.** A filament problem pauses and waits for you; it does not end
  the job. Events on slots the print is not using stay silent.

## What openACE does not do

None of this exists yet. It is tracked, not forgotten: see the [roadmap](docs/roadmap.md) for why
each one is out, and what would have to be decided before it could be in.

| Not built | What happens instead |
|---|---|
| Runout substitution / endless spool | A genuine runout falls through to your printer's own pause. |
| Background swap while another head prints | Swaps happen when the printer is not printing with that head. |
| RFID filament identity | Identity is what you tell openACE it is. |
| Drying control, per-material tip shaping | Not addressed. |
| A configuration screen | Everything is G-code commands. There is no panel. |
| Snapmaker U1 | Recognised but **not drivable**; openACE refuses the target at startup. |

## Supported printers

| Printer | Status |
|---|---|
| Wondermaker ZR-Ultra | Supported, verified on hardware |
| Snapmaker U1 | **Unsupported.** The recognition layer is real and was probed on hardware, but the motion layer does not exist. |

Adding a printer means writing a target: an adapter, a printer class and a config template. Nothing
printer-specific lives in the core. See [adding a printer](docs/adding-a-printer.md).

## Requirements

- Klipper, running Python 3.8 or newer (3.9 is typical on printer boards).
- An ACE 2 unit on USB. ACE 1 support is experimental and has emulator coverage only; it has not
  been validated on hardware.
- Shell access to the printer.

## Install

```sh
git clone <this-repo> ~/openace
cd ~/openace
cp .env.example .env        # then edit .env for your printer
./install/install.sh --printer zr_ultra
```

The installer checks everything it needs before it writes anything, records what it did, and rolls the
whole run back if a step fails. `--dry-run` shows the plan without touching the machine.

To remove it:

```sh
./install/uninstall.sh --printer zr_ultra
```

**Do not install or upgrade while a print is running.** openACE restarts Klipper to take effect.

## First swap

After restarting Klipper, define your tools, say what is in them, and then swap. A tool is a source
plus a head: defining one is how openACE learns which head an ACE slot reaches.

```gcode
OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0     ; tool 0: ACE slot 0 into head h0
OPENACE_MAP_TOOL TOOL=1 HEAD=h0 UNIT=ace0 SLOT=1     ; tool 1: slot 1 into the same head, via the hub
OPENACE_MAP_TOOL TOOL=4 HEAD=h3                      ; tool 4: head h3, loaded by hand
OPENACE_SET_FILAMENT UNIT=ace0 SLOT=0 MATERIAL=PLA COLOR=00A651 TEMP=220 NAME=Green
OPENACE_STATUS                                 ; check it reads back as you meant it
T0                                             ; load it
```

`OPENACE_STATUS` is the command to reach for whenever something is not behaving: it reports what
openACE believes about every head, slot and unit, and why.

## Documentation

- [Documentation index](docs/README.md) — what is here, and who each part is for.
- [Command reference](docs/commands.md) — every command, and the status object a macro can read.
- [Roadmap and known limitations](docs/roadmap.md) — what is deliberately not built.
- [Adding a printer](docs/adding-a-printer.md) — how to write a target for another machine.
- [docs/research/](docs/research/) — hardware and protocol investigation notes.
- [docs/testing/](docs/testing/) — acceptance runs on real hardware.
- [docs/superpowers/](docs/superpowers/) — development history. Archive, not instructions.

## Running the tests

```sh
make gate     # the whole suite on the oldest supported Python
make test     # the whole suite on every supported Python
```

`make gate` is the bar a change has to clear. Running a subset of test directories is not a gate.

## Licence

GPL-3.0-or-later. See [LICENSE](LICENSE), and [THIRD_PARTY.md](THIRD_PARTY.md) for vendored code and
its provenance.
