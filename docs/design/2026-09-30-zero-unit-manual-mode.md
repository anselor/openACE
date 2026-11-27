# Zero-unit operation: openACE as the material manager for manually loaded heads

**Status: requirement and draft design (Claude), 2026-09-30; operator decisions recorded below.
Audit of committed HEAD: [`2026-09-30-zero-unit-manual-audit.md`](../analysis/2026-09-30-zero-unit-manual-audit.md)
(Codex). Blocking finding Z1: no ACE driver means no coordinator.**

## Operator requirement (verbatim)

> Our plan for WM+ is to always have openACE installed. Which means openACE should be able to handle
> the case with 0 ACE MMUs registered and 4 print heads all loaded manually. We would still do the
> material tracking etc but no ACE operations since 0 ACE units are attached/registered. It gives WM+
> the benefit of the advanced material management interactions far above/beyond what stock WM can do.

## Scope

openACE runs on every WM+ printer, whether or not an ACE is present. With **zero ACE units**, it is
the material manager for **hand-fed (direct) heads**. With one or more units, the same material
features apply to ACE-fed and hand-fed destinations alike. Zero units is a first-class supported
configuration, not a degraded error state.

Two distinct cases must both work:

| Case | Meaning | Expected behaviour |
|---|---|---|
| **Zero registered** | No `[openace_unit]` sections | No discovery, reconnect timers, stop engine, sampling, assist or unit status polling. No warnings about missing units. Status reports an empty unit list |
| **Registered but absent** | Unit sections exist, none attached | Existing behaviour: the unit is reported absent and its destinations unavailable. Hand-fed heads keep working. An absent unit must not block hand-fed selections, RESUME (track 2, P9) or material edits |

## Required behaviour with zero units

1. **Startup and config.** Heads (`[openace_head]`) are required, units optional
   (`config_model.py:269`, heads only). Every head's destination is direct. No error, warning or
   degraded status arises from having no units.
2. **Tool selection.**
   - `T<n>` / `OPENACE_SELECT` on a direct head performs the printer-side tool change (select/mount)
     and the material bookkeeping, with no feeder motion.
   - Virtual tools map to heads through the same tool table (`openace-tool-table-model`: a tool
     *is* the route; for a direct head the route is the head).
3. **Material identity per head.** The operator (or slicer) assigns material, colour, temperatures
   and name to each hand-loaded head. Identity persists across restart.
   - Existing interfaces must accept head-targeted identity: `OPENACE_SET_FILAMENT HEAD=`, AFC
     `SET_COLOR` / `SET_MATERIAL`, and lane_data (`lane_data.py:25` keys direct destinations by head).
4. **Slicer interop.**
   - `OPENACE_MAP` / Orca mapping of slicer filaments to the four heads.
   - Expectation checks (slicer material vs loaded material) with the same refuse/pause policy.
   - lane_data enriched for each head.
5. **Temperature routing.** `M104/M109 T=` resolve through the tool table to the head's heater, using
   the head's material temperatures where configured.
6. **Load / unload.** Vendor `LOAD_FILAMENT` / `UNLOAD_FILAMENT` / `EXTRUDE_FILAMENT` on a direct head
   stay the printer's own procedures. openACE records the result (loaded or empty, with manual
   provenance) and never issues ACE commands.
7. **Status.**
   - `printer.openace` keeps the same JSON shape with an empty units collection, so the UI and WM+
     never special-case "no openACE".
   - Head contents, identity and provenance (`manual`) are published.
8. **Recovery.** Tracks that only concern ACE motion no-op cleanly with zero units: track 1's unit
   obligations, track 3's feeder ledger, track 5's feeder treatments, and track 6's ACE verification.
   These still apply to hand-fed heads:
   - track 2's pause/RESUME transaction, e.g. a refused T for a missing identity;
   - track 4's identity and attribution per head;
   - track 1 I6/I7's head-sensor evidence rules, where a head sensor exists;
   - track 7's runout, where the head sensor clearing on a hand-fed head is a runout → pause.
9. **Adding an ACE later.** Adding a `[openace_unit]` section (and restarting) turns on ACE features
   without changing hand-fed head records. A unit plugged in after Klipper start, with its section
   already configured, currently needs a restart to bind (known gap, `openace-zru-printer-hazards`).
   It is not required by this document but should be recorded.

## Invariants

- **Z1.** No code path issues a unit command, schedules a unit timer, or waits on unit evidence when
  zero units are registered.
- **Z2.** No readiness, RESUME, job-start or status check requires a unit when the tools in use are all
  direct.
- **Z3.** Manual provenance is exclusive (track 4 invariant 4). A hand-fed head is never treated as
  ACE-fed, and vice versa.
- **Z4.** Status JSON shape is independent of unit count.
- **Z5.** Nothing printer-specific enters core (`openace-core-vs-target-separation`). WM+ targets supply
  the head and tool-change actions exactly as with an ACE.

## Test gates

- Emulator: zero-unit config boots, and the Klipper suite runs a print with 4 direct heads and T
  changes. Measure: zero unit I/O, zero timers, status shape snapshot equal to the with-unit shape
  minus units.
- Mixed: one unit registered but absent, while hand-fed heads print normally.
- Identity: set, persist, restart and restore for 4 direct heads; slicer map validation; lane_data.
- Hardware (attended, operator approval): ZR-Ultra with the ACE unplugged and the unit section
  removed, 4 hand-loaded heads, and a monitored multi-tool print.

## Operator decisions (2026-09-30)

- **WM+ ships with no ACE sections.** Zero units is the default installed state.
- **ACE management requires zero manual config-file changes.** It is fully managed through
  configuration commands and on-screen support (a standing requirement from the original requirements
  round: "auto-discovery / no-file-edit config", and "no manual JSON editing"). Operator, verbatim: "I
  think we already said that ACE management should require zero manual config file changes and be
  fully managed through configuration commands (and on-screen support)".

## Runtime unit management (consequence of the decision)

Today, units exist only as `[openace_unit]` sections (`openace.py:126`, `config_model.py:293-302`).
A **registered** unit that appears after start already binds without a restart
(`_retry_unbound_units`, `_auto_reconnect`, with existing emulator regressions; this corrects the
earlier "needs a restart" note). What is missing is the discovery and adoption of **unregistered**
devices, and persisted settings commands (audit §7–8). The decision requires:

1. **Discovery.** openACE watches for supported ACE devices (by USB ID and a firmware identify) at
   start and on hot-plug. A discovered, unregistered unit is reported (status and screen) as
   *available*, never used automatically.
2. **Registration by command.** A command adopts it, e.g. `OPENACE_UNIT_ADD`: the generation is
   detected, the binding is by firmware UID where available, otherwise by USB serial/path, with a
   display name. Registration is persisted in openACE's state store, not in a config file. There are
   matching commands to rename (existing `OPENACE_RENAME_UNIT`), accept a replacement (existing
   `OPENACE_UNIT_ACCEPT`) and remove a unit. Removal is refused while its sources are loaded, held or
   mapped into an active job.
3. **Hot-plug without restart.** This already works for registered units, and must be kept, extended
   to units registered at runtime by command. Existing identity checks apply: the UID must match;
   the replacement flow otherwise.
4. **Every per-unit and per-source setting is a command, and persisted:**
   - `assist_mode` and `stop_survives_disconnect`;
   - wiring slot → head (tool table);
   - `unload_mode`, `path_clear_mm`;
   - track 3's proposed `feeder_hold_mm` / `feeder_to_inlet_mm` and any measured L;
   - qualification results.

   **Config sections remain optional overrides for development and tests only.** A config value, if
   present, is reported as overriding the persisted value, never silently merged.
5. **On-screen support.** Status exposes discovered-but-unregistered units, registration state and
   every setting's source (persisted / override / default), so the WM+ screen can drive the same
   commands. No screen-only behaviour: the screen is a client of the commands.
6. **Zero units stays zero-cost.** Discovery is one cheap watcher, and no unit sessions exist until a
   registration (Z1 is amended accordingly: "no unit command or unit timer" still holds; a USB
   discovery watcher is permitted).

**Impact on the recovery tracks.** Track 3 introduces per-source config options (`feeder_hold_mm`,
`feeder_to_inlet_mm`). Under this decision they become persisted, command-set values, with a config
override for development only. Codex (track 3 owner) to amend.

## ZQ1 decided (operator, 2026-09-30): material identity is required to print

Operator, verbatim: "We should require it to be set to print."

- The job-submission preflight refuses the print start, in one message naming each head and tool,
  if any hand-fed head the job can reach has no material identity. It checks at least material and
  temperatures. The same rule already applies to ACE sources. The preflight must cover direct heads
  (audit Z2).
- Refusal happens before the print starts, so no motion and no print is lost. The operator sets the
  identity (`OPENACE_SET_FILAMENT HEAD=`, AFC `SET_MATERIAL`/`SET_COLOR`, or the screen) and starts
  again.
- If a head without identity is reached mid-print anyway (a tool the preflight could not see), the
  T is refused through the pause path (track 2), never by ending the print. RESUME re-checks once the
  identity is set.
- Outside a print, loading or selecting a hand-fed head without identity is allowed, but reported as
  "material not set". Identity is required to *print*, not to handle filament.
