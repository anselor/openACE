# Adding a printer

openACE separates what is true of every machine from what is true of yours. The general layers know
about filament, slots, heads and jobs. They know nothing about your printer's macro names, its park
position, or how it heats a nozzle. That knowledge lives in a **target**, and adding a printer means
writing one.

Nothing in the general layers may branch on which printer is attached. If you find yourself wanting to
add a printer name to a file outside `klipper/extras/openace_adapter_*.py`,
`klipper/extras/openace_printer_*.py` or `config/openace-*.cfg`, the contract is missing something and
widening it is the right fix.

## The three files

A target is three files, named after the model:

| File | What it is |
|---|---|
| `klipper/extras/openace_adapter_<model>.py` | Recognition and declaration. What the vendor's commands are called, what openACE may take over, what the defaults are. |
| `klipper/extras/openace_printer_<model>.py` | Motion. How this machine actually parks, extrudes, retracts and purges. |
| `config/openace-<model>.cfg` | The config template an operator starts from. |

Discovery is by filename. openACE globs `openace_adapter_*.py`, so a new adapter is available as a
`printer_adapter` value the moment the file exists; there is no registry to edit.

## Start with the adapter

The adapter answers questions; it does not move anything. Write it first, because it is what lets
openACE load at all, and because you can write it from a printer you can only reach over the network.

The two existing adapters are the worked examples, and they are deliberately different from each other:

- `openace_adapter_zr_ultra.py` is complete and verified on hardware.
- `openace_adapter_u1.py` is a recognition layer with **no** motion layer. It shows the adapter contract
  in isolation, and its docstrings are explicit about which claims rest on evidence and which do not.

What an adapter declares:

- **`NAME`** — the value an operator puts in `printer_adapter`.
- **`vendor_contract()`** — how to recognise this printer and decide what openACE may take over. Which
  commands exist, what their macro bodies look like, what must be preserved.
- **`target_defaults()`** — the macro names and sensor names openACE should use when the operator has
  not said otherwise. An operator's explicit setting always wins; a blank one is an error rather than a
  silent fallback.
- **`VENDOR_START_MACROS`** — every vendor macro in which an openACE refusal can occur and whose
  remaining body would be unsafe to run afterwards. This is the single most important declaration in
  the file. See [Protected macros](#protected-macros).
- **`INITIAL_TOOL_PARAM`** — the parameter your start macro carries the print's first tool in, if it is
  not `INITIAL_TOOL`.
- **`make_printer()`** — builds the motion layer. Returning `None` means the target cannot drive a
  print, and openACE refuses it rather than failing later.
- **`heater_primitive()`** — how to heat a physical extruder, or why that is unavailable.
- **`head_sensor_default()`** — the filament sensor for a head, if the machine has one.

### Declaring an unsupported target

A target that recognises a printer but cannot drive it should say so:

```python
SUPPORTED = False
UNSUPPORTED_REASON = "the motion layer is not built"
```

openACE then refuses that `printer_adapter` at startup, naming the reason, unless the operator sets
`allow_unsupported_adapter: true`. That override exists for the person building the target, not for
anyone else.

## Then the motion layer

`klipper/extras/openace_printer_base.py` carries the shared Klipper machinery. A target subclasses it
and fills in what is genuinely machine-specific: the macro names, the park tolerance, whether the
nozzle may stay hot while parked, and the hooks for selection, mount checks and load envelopes.

`openace/interfaces/printer.py` is the contract. It lists required and optional methods, and openACE
refuses to start a target that does not satisfy it, rather than discovering the gap during a print.

## Protected macros

This is where a target most easily goes wrong.

When openACE refuses something from inside a running print, it has to decide between reporting an
error, pausing, and unwinding the macro it is inside. Pausing does not stop a macro that is already
executing: the remaining lines still run, and on a real printer that meant heating and purging after a
tool change had already been refused.

So openACE only unwinds macros the target has **declared**. Anything else it cannot reason about, and
it will pause and unwind anyway as a last resort, accepting that the print may end, because a macro
continuing past a filament fault is worse than a lost print.

At startup openACE scans every macro body, follows literal macro-to-macro calls, and warns by name
about any macro that reaches a command it owns without being declared. Watch the log the first time you
bring up a target. A macro that builds a command name dynamically, such as selecting a tool with
`T{INITIAL_TOOL}`, cannot be classified statically and is reported separately: if it can reach an
openACE command, declare it.

## The config template

`config/openace-zr_ultra.cfg` is the model. Comment every value that is a physical measurement, because
an operator has to take those with a ruler and no default can be right for them. Say plainly which
values are verified on hardware and which are guesses.

The installer LINKS this file into the printer's config directory as `openace-target.cfg`, so it is
openACE's file, updated by every pull, and never the user's. Rules (REL-02,
`docs/design/2026-12-02-installer-config-upgrade.md`):

- The `[openace]` section sets only `printer_adapter`. Never restate a core default.
- It names no screen product's commands or objects (`tests/lint/test_no_screen_product_names.py`). A
  screen extends openACE through openACE-named hooks it defines itself, such as `_OPENACE_PRE_HOME` or
  a resume macro marked `variable_openace_hold_resume: True`.
- Every macro declares `variable_openace_rev`. The target's Python lists each macro's revision, the
  sha256 of its `gcode` body and its variables (`SHIPPED_MACROS`, with `MACRO_LABELS`); change a body,
  bump the revision and update the hash, or `tests/klipper/test_shipped_macros.py` fails.
- A user changes a value by writing just that section header and line in their `openace.cfg`.

## Checking your work

```sh
make gate
```

The gate is the whole suite. `tests/klipper/test_u1_profile.py` is a useful pattern to copy: it
exercises a target's recognition layer without needing that printer to exist.

The things most worth asserting about a new target are that takeover preserves every vendor handler it
does not own, that an unrecognised macro body refuses takeover rather than replacing something it did
not understand, and that every declared macro name actually exists on the machine.
