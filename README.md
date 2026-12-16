# openACE

Klipper support for Anycubic ACE Pro filament units on multi-head tool-changing printers.

openACE feeds filament from ACE slots into your print heads, changes it during a print, and keeps track
of what is loaded where. Hand-fed heads (a spool on top of the head) work alongside ACE-fed ones.

**Supported printer:** Wondermaker ZR-Ultra.
**Supported filament unit:** ACE 2 Pro. ACE Pro (the first generation) is experimental and has not been
tested on hardware.

## What it does

- **Tool changes from the ACE.** `T0`, `T1` and so on load the slot you assigned to that tool into its
  head. If the head holds other filament, openACE shapes its tip, pulls it back and purges after the load.
- **Several slots per head.** Feed one head from several slots, on one ACE or several, through a hub.
- **Hand-fed heads.** A head with its own spool is a normal tool. openACE tracks its material too, and
  the screen guides the load.
- **Filament records.** Material, colour, temperature and name for every slot and hand-fed head, which
  the screen and the slicer can read.
- **Problems pause, never cancel.** A failed load is pulled back and retried (5 attempts by default)
  before the print pauses. Press Resume to try again.
- **Runout.** When a spool runs out, the print continues on the filament left in the tube. When the end
  reaches the head, openACE purges it, then loads a refilled slot, or switches to another slot on that
  head holding the same filament, or pauses for you to replace the spool.
- **Drying.** Start an ACE's dryer by material or temperature, or dry to a humidity level and keep the
  box dry. The filament in the unit limits the temperature, and the dryer turns down while a print is
  feeding from that unit.
- **Learns the tube lengths.** No measuring: openACE learns each slot's distance to the hub and to the
  head during the first loads.
- **Slicer support.** OrcaSlicer tool routing, and AFC-style lane data for tools that read it.

openACE has no screen of its own. It is driven by G-code commands, and it publishes status for a
touchscreen. On the ZR-Ultra, [WonderMaker+](#the-touchscreen) uses that status for its filament screens.

## What it does not do (yet)

- Change filament on one head while another head is printing.
- Read RFID tags. You enter each spool's material and colour, on the screen or with a command.
- Unload hand-fed filament for you. You pull it out, and the screen (or `OPENACE_UNLOADED_DIRECT`)
  records the head as empty.
- Run on printers other than the ZR-Ultra. See [adding a printer](docs/adding-a-printer.md).

The [roadmap](docs/roadmap.md) lists what is planned.

## Hardware

### USB cable

To connect an ACE to the printer's USB port you need a USB data cable made for the ACE's connector:

- **ACE 2 Pro:** one cable per unit. With two or more units, use a USB hub.
- **ACE Pro:** units can be chained with the cables that come with them; the first one needs the USB
  cable.

The [ACE Pro / ACE 2 Pro cable guide](https://postapocalyptic-diy.com/ace-pro-1-2-cable-guide/) covers
the cable, the parts to build one and where to buy one. The cable carries data only. **Never connect
the ACE's power pin to USB power:** each ACE has its own power supply.

Fit a clip-on ferrite core at the printer end of each ACE cable. Without them we saw the USB hub drop an
ACE for a moment while the unit's motors ran.

ACE 2 Pro needs firmware 1.1.31 or later; openACE was tested with 1.1.31.

### Filament tubes

- Run a PTFE tube from each ACE slot you use to the head it feeds.
- **One slot feeds one head.** A slot cannot be split between heads.
- **Several slots into one head** need a hub (a Y or multi-way filament merger) near the head. The hub
  can be shared by slots on different ACE units.
- Every ACE-fed head needs a working filament sensor. The ZR-Ultra's heads have one.
- Tube lengths do not need to match; openACE learns each one.
- Heads you feed by hand need no tube.

Example, two ACE units on a four-head printer:

```
ACE A slot 1 ───────────────────────── Head 1
ACE A slot 2 ──┐
ACE A slot 3 ──┼── hub ─────────────── Head 2
ACE B slot 1 ──┘
ACE B slot 2 ───────────────────────── Head 3
                     spool on the head  Head 4 (hand-fed)
```

## Install

openACE installs on the printer itself. You need SSH access to the printer, and the printer must not be
printing.

```sh
ssh <user>@<printer>
git clone https://github.com/anselor/openACE.git ~/openACE
cd ~/openACE
./install/install.sh --printer zr_ultra
sudo systemctl restart klipper
```

`./install/install.sh --printer zr_ultra --dry-run` shows what the installer would change without
changing anything.

The installer:

- links openACE into Klipper (one file, `klippy/extras/openace.py`),
- adds two lines to `printer.cfg` that include `openace-target.cfg` and `openace.cfg`,
- sets up `[save_variables]` if your printer has none (openACE keeps its state there),
- adds openACE to Moonraker's update manager, so you can update it from Fluidd or Mainsail.

It checks everything before writing anything, and if any step fails it puts back what it already
changed. Running it again on an installed printer changes nothing.

### Updating

Update from the update manager in Fluidd or Mainsail, or run `git pull` in `~/openACE`. Then restart
Klipper. Update only when the printer is idle: a Klipper restart ends a running print.

### Uninstalling

```sh
cd ~/openACE
./install/uninstall.sh --printer zr_ultra
sudo systemctl restart klipper
```

The uninstaller removes only what the installer added and has not been changed since.

## Configure

ACE units, slots and filament are set up with commands or on the touchscreen. Nothing about your ACE
units goes in a config file, and nothing needs measuring.

### Config files

| File | What it is |
|---|---|
| `openace-target.cfg` | openACE's settings for your printer. It is a link into `~/openACE` and updates with it. **Do not edit it**, not even from the Fluidd or Mainsail editor. |
| `openace.cfg` | Yours, and empty to start with. To change one setting, put its section header and that one line here; it overrides the shipped value. |

Example `openace.cfg` that changes one setting:

```ini
[openace]
load_attempts: 3
```

Do not copy whole sections or macros from `openace-target.cfg` into `openace.cfg`. A copy hides every
later fix, and the installer refuses a copied macro.

### Set up an ACE

With the ACE plugged in and switched on:

```gcode
OPENACE_UNIT_SCAN
```

lists the ACE units attached over USB, with their serial numbers. A newly plugged-in ACE is also found
by itself within 10 seconds, and the touchscreen offers it.

Add it, name it, and say which head each of its four slots feeds:

```gcode
OPENACE_UNIT_ADOPT USB_SERIAL=<serial from the scan> NAME="Shelf" SLOTS=h0,h1,h1,none
```

Heads are `h0` to `h3` in commands (Head 1 to Head 4 on the screen and in messages). `none` leaves a
slot unused. The first ACE becomes ACE A with slots A1 to A4, the next ACE B, and so on. openACE
numbers the tools for you; `OPENACE_STATUS` shows which tool is which.

To change a slot's head later:

```gcode
OPENACE_ASSIGN_SLOT SLOT=A3 HEAD=h2
```

### Say what is loaded

Give each slot its filament. `COLOR` is a hex colour without `#`.

```gcode
OPENACE_SET_FILAMENT UNIT=ace0 SLOT=0 MATERIAL=PLA COLOR=00A651 TEMP=215 VENDOR=Sunlu COLOR_NAME=Green
```

`UNIT` is the unit id that `OPENACE_UNIT_ADOPT` reported (`ace0` for ACE A) and `SLOT` counts from 0
(`SLOT=0` is A1). For a hand-fed head, use `HEAD=h3` instead of `UNIT` and `SLOT`.

### Hand-fed heads

Map a tool to a head with no ACE slot:

```gcode
OPENACE_MAP_TOOL TOOL=3 HEAD=h3
```

To load it, run `OPENACE_LOAD_DIRECT HEAD=h3`: openACE picks up and heats the head and waits. Push the
filament in until the extruder grips it, then run `OPENACE_LOAD_DIRECT HEAD=h3 DONE=1`.

### Load, unload, check

```gcode
T0                          ; load tool 0
OPENACE_UNLOAD HEAD=h0      ; send the filament in Head 1 back to its ACE
OPENACE_STATUS              ; what openACE knows about every head, slot and unit
```

`OPENACE_STATUS` is the first thing to check when something is not doing what you expect.

### The touchscreen

On the ZR-Ultra, WonderMaker+ provides the filament screens: adding an ACE, assigning slots, setting
filament, load and unload, drying and the prompts during a pause. WonderMaker+ is optional; everything
it does is also available as a command.

## Printing

Slice with one tool per filament. Each tool the print uses must belong to a slot or a hand-fed head;
`OPENACE_STATUS` shows which tool is which.

OrcaSlicer can read openACE's filament list through the AFC-style lane data, so the slicer shows what
is loaded.

openACE purges next to the nozzle wiper, and the purged filament drops there. Clear it away between
prints.

## Commands

[docs/commands.md](docs/commands.md) lists every command, its options, and the status objects macros
and screens can read.

## Licence

GPL-3.0-or-later. See [LICENSE](LICENSE). Some protocol code is adapted from
[multiACE](https://github.com/decay71/multiACE) (GPL-3.0); [THIRD_PARTY.md](THIRD_PARTY.md) lists it.
