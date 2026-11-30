# openACE documentation

Start with the [README](../README.md) at the repository root. It covers what openACE is, what it
deliberately does not do, how to install it and how to perform a first swap.

Everything here is grouped by who it is for. The distinction matters: roughly a third of this tree is
development history, kept because the reasoning is often the only record of why something works the way
it does, and it is not written for someone trying to use openACE.

## If you are using openACE

- **[roadmap.md](roadmap.md)**: what openACE does NOT do, and why, plus what has been built since
  the page was first written. Read this before concluding something is broken.
- **[commands.md](commands.md)**: every command openACE registers, what it takes, and the status
  object your macros can read. This is the reference you will actually keep open.

## If you are building a screen or front end

- **[contracts/openace-status-v1/README.md](contracts/openace-status-v1/README.md)**: the status objects
  a touchscreen client reads (`openace_ui`, `openace_progress`, `openace_dryer`, `openace_editor`) and
  the commands it sends.

## If you are adding a printer

- **[adding-a-printer.md](adding-a-printer.md)**: what a target is, the three files it consists of,
  and the declaration that most often goes wrong.

The two existing targets are the worked examples, and are meant to be read as such:

- `klipper/extras/openace_adapter_zr_ultra.py` with `openace_printer_zr_ultra.py`: a complete,
  hardware-verified target.
- `klipper/extras/openace_adapter_u1.py`: a recognition layer without a motion layer, which shows the
  adapter contract in isolation and is honest in its own docstrings about what is unverified.
- `openace/interfaces/printer.py`: the contract a target must satisfy, and the list of methods that
  are required versus optional.
- `config/openace-zr_ultra.cfg`: a config template, heavily commented, including which values are
  physical measurements an operator has to take. It describes the heads and the printer's macros; ACE
  units are registered by command, not in this file.

## If you are investigating hardware or protocol behaviour

**[research/](research/)**: what was learned about the ACE protocol, the printers, and neighbouring
projects, with the evidence that supports each conclusion. `target-environments.md` is the most useful
starting point for a new printer, and `protocol-comparison.md` for the wire format.

**[reference/](reference/)**: ACE hardware notes, documented and observed.

**[testing/](testing/)**: acceptance runs against real hardware, including what failed and why, and the
supervised measurement procedures that use `OPENACE_QUALIFY`.

## Archive

**[superpowers/](superpowers/)**: the plans and specifications that produced the implementation, in
the order they were written. This is development history. It records decisions and the arguments behind
them, some of which have since been superseded, and it is deliberately not maintained as documentation.
Read it to understand why something is the way it is, never to learn how to use openACE.

**[design/](design/)** and **[analysis/](analysis/)**: later design notes and review findings, dated.
Development history, like the plans above.

**[release-tracker/](release-tracker/)**: the release status page and its data.

**[diagrams/](diagrams/)**: architecture and flow diagrams, with editable sources alongside the
rendered pages. `openace-asbuilt` reflects what exists; `openace-proposed` and `openace-roadmap` do not,
and are marked accordingly. See `diagrams/README.md` for how to view and regenerate them.
