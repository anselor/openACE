# openACE documentation

Start with the [README](../README.md): what openACE does, the hardware, installing and setting up.

## Using openACE

- [commands.md](commands.md): every command and its options, and the status objects macros can read.
- [roadmap.md](roadmap.md): what is planned, and known limitations.

## Building a screen

- [contracts/openace-status-v1/README.md](contracts/openace-status-v1/README.md): the status objects a
  touchscreen reads and the commands it sends.

## Adding a printer

- [adding-a-printer.md](adding-a-printer.md): what a printer target is and how to write one. The
  ZR-Ultra target (`klipper/extras/openace_adapter_zr_ultra.py`, `openace_printer_zr_ultra.py` and
  `config/openace-zr_ultra.cfg`) is the worked example.

## Hardware and protocol

- [reference/ace-hardware.md](reference/ace-hardware.md): research notes on how the ACE Pro and ACE 2
  Pro behave, from firmware analysis and our own observations.
- [reference/tip-shaping-recipe.md](reference/tip-shaping-recipe.md): the tip-shaping recipe.
- [research/](research/): protocol and printer research notes.

## Development records

`design/`, `analysis/`, `superpowers/`, `testing/`, `release-tracker/` and `diagrams/` are dated
development notes and history. They explain why things are the way they are; they are not instructions
and are not kept up to date.
