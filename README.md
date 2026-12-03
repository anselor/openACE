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
- **Its own tip shaping.** Before an unload openACE shapes the filament's tip itself, from a recipe it
  shares with the touchscreen software (`docs/reference/tip-shaping-recipe.md`), per material. You can
  add your own tip profiles and choose one per material, slot or hand-fed head
  (`OPENACE_TIP_PROFILE_SET`, `OPENACE_TIP_SELECT`); they are saved with openACE's state. Not yet
  compared on hardware with the screen's own tip shaping.
- **Inventory you control.** Material, colour, temperatures, a name and a spool id per ACE slot, or per
  head for a direct-fed spool.
- **Per-job tool mapping.** A slicer can remap its sliced tools onto your destinations for one print,
  frozen at the start so a mid-print configuration change cannot move the job underneath it.
- **Slicer interop.** OrcaSlicer routing, and AFC-shaped lane data so existing tooling can read your
  inventory.
- **A print is not something to lose.** A filament problem pauses and waits for you; it does not end
  the job. Events on slots the print is not using stay silent.
- **A failed load is retried.** openACE pulls the filament back and tries again, 5 attempts by
  default (`load_attempts`). Only then does it pause, and `RESUME` starts the attempts again.
- **A stall gets a second push.** When the feed stops short of the head, openACE backs the filament
  off 50 mm and pushes again before it counts the attempt as failed.
- **Alternate feed positions on the ZR-Ultra.** When a load fails at the head, the next attempt moves
  the head to another position round the outside of the bed, in case the angle of the feed tube was
  the problem, and returns it to the purge position before purging.
- **Runout handling.** When a spool runs out, the print keeps going on the filament left in the tube.
  When the tail reaches the head, openACE purges it and then does one of three things: loads the new
  spool if the slot has already been refilled, switches to another slot feeding the same head (on
  the same ACE or a different one) that holds the same maker, material and colour, or stays paused until you replace the spool and `RESUME`.
- **Drying by material.** `OPENACE_DRY` starts a unit's dryer. The filament in the unit sets the
  temperature limit (the lowest-temperature material present wins), and the temperature is lowered
  while a print is feeding from that unit. Started from the touchscreen and held at temperature on a
  ZR-Ultra; the lowered temperature during a print has not yet been checked on hardware.
- **New units are detected.** openACE lists attached USB devices every 10 seconds, so a newly
  plugged-in ACE appears as a candidate by itself. You still register it with `OPENACE_UNIT_ADD`.
- **Tool numbers are managed for you.** `OPENACE_ASSIGN_SLOT` says which head a slot feeds and openACE
  picks the tool number, so a screen only deals in slots and heads. `OPENACE_MAP_TOOL` is there when
  you want to choose the number yourself.

## What openACE does not do

None of this exists yet. See the [roadmap](docs/roadmap.md) for why each one is out, and what would
have to be decided before it could be in.

- Background swap while another head prints. A swap happens when the printer is not printing with
  that head.
- RFID filament identity. Identity is what you tell openACE it is.
- A panel of its own. openACE is driven by G-code commands. It publishes status objects for a
  touchscreen client ([the contract](docs/contracts/openace-status-v1/README.md)), but the screen
  itself is not part of this repository.
- Unloading hand-fed filament. A person pulls it out and reports it with `OPENACE_UNLOADED_DIRECT`.
- Snapmaker U1. It is recognised but not drivable; openACE refuses the target at startup.

## Supported printers

- Wondermaker ZR-Ultra: supported, verified on hardware.
- Snapmaker U1: **unsupported.** The recognition layer is real and was probed on hardware, but the
  motion layer does not exist.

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

### Two config files

The installer sets up two files in the printer's config directory, and `printer.cfg` includes them in
this order:

| File | Whose | What is in it |
|---|---|---|
| `openace-target.cfg` | openACE's: a link into this checkout | the printer's openACE settings and macros. A pull updates it. **Do not edit it**, not even from the Fluidd or Mainsail editor: a save there writes into the checkout, the installer then refuses to run, and the screen reports the changed macro. |
| `openace.cfg` | yours | created once with no settings; the installer never changes it. Put only what you change here, for example a section `[gcode_macro _OPENACE_ZRU_PURGE]` with just `variable_load_mm: 95`. It overrides that one shipped value. |

Never copy a whole shipped macro into `openace.cfg`: the installer refuses a `gcode:` for a macro
openACE ships, because your copy would hide every later fix. A setting this version does not use
never stops Klipper: openACE ignores it and says so on the screen. Run `--dry-run` to see which
shipped values your `openace.cfg` overrides.

### Upgrading from an install made before the two-file layout (one time, by hand)

An older install copied the whole target file into `openace.cfg` and linked every module separately.
The installer refuses that layout and says what to change. With the printer idle:

1. Back up `printer.cfg`, `openace.cfg` and the variables file.
2. Compare `openace.cfg` with `config/openace-zr_ultra.cfg` from the commit it was copied from. Keep
   only lines you really changed, each under its own section header, and delete the rest, including
   every `gcode:` of an `_OPENACE_ZRU_*` macro.
3. In `printer.cfg`, replace everything between `# >>> openACE include >>>` and
   `# <<< openACE include <<<` with the two lines the installer prints.
4. Remove the old links: `klipper/klippy/openace` and every `klipper/klippy/extras/openace_*.py`
   link (keep `extras/openace.py`).
5. Run the installer again, then restart Klipper.

To remove it:

```sh
./install/uninstall.sh --printer zr_ultra
```

**Do not install or upgrade while a print is running.** openACE restarts Klipper to take effect.

## First swap

After restarting Klipper, register your ACE, define your tools, say what is in them, and then swap.
The installed config has no ACE sections: units are registered by command and saved in openACE's own
state, never in a config file. A tool is a source plus a head: defining one is how openACE learns which head an ACE slot
reaches.

Command arguments are 0-based: `SLOT=0` is the first slot and `h0` is the first head. Messages meant
for a person count from 1 ("Slot 1", "Head 1").

```gcode
OPENACE_UNIT_SCAN                                    ; list attached ACE units and their USB serials
OPENACE_UNIT_ADD UNIT=ace0 GENERATION=ace2 USB_SERIAL=<serial from the scan>
OPENACE_MAP_TOOL TOOL=0 HEAD=h0 UNIT=ace0 SLOT=0     ; tool 0: ACE slot 0 into head h0
OPENACE_MAP_TOOL TOOL=1 HEAD=h0 UNIT=ace0 SLOT=1     ; tool 1: slot 1 into the same head, via the hub
OPENACE_MAP_TOOL TOOL=4 HEAD=h3                      ; tool 4: head h3, loaded by hand
OPENACE_SET_FILAMENT UNIT=ace0 SLOT=0 MATERIAL=PLA COLOR=00A651 TEMP=220 NAME=Green
OPENACE_STATUS                                 ; check it reads back as you meant it
T0                                             ; load it
```

If you do not care which tool number a slot gets, `OPENACE_ASSIGN_SLOT UNIT=ace0 SLOT=0 HEAD=h0` does
the same job as the first `OPENACE_MAP_TOOL` line and picks the number for you.

`OPENACE_STATUS` is the command to reach for whenever something is not behaving: it reports what
openACE believes about every head, slot and unit, and why.

## Documentation

- [Documentation index](docs/README.md): what is here, and who each part is for.
- [Command reference](docs/commands.md): every command, and the status object a macro can read.
- [Roadmap and known limitations](docs/roadmap.md): what is not built, and what has been built since.
- [Screen status contract](docs/contracts/openace-status-v1/README.md): the status objects a touchscreen client reads.
- [Adding a printer](docs/adding-a-printer.md): how to write a target for another machine.
- [docs/research/](docs/research/): hardware and protocol investigation notes.
- [docs/testing/](docs/testing/): acceptance runs on real hardware.
- [docs/superpowers/](docs/superpowers/): development history. Archive, not instructions.

## Running the tests

```sh
make gate     # the whole suite on the oldest supported Python
make test     # the whole suite on every supported Python
```

`make gate` is the bar a change has to clear. Running a subset of test directories is not a gate.

## Licence

GPL-3.0-or-later. See [LICENSE](LICENSE), and [THIRD_PARTY.md](THIRD_PARTY.md) for vendored code and
its provenance.
