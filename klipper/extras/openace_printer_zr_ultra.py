"""ZR-Ultra Printer implementation: the motion half of the adapter.

Identification, the vendor-macro scan and the heater primitive stay in `openace_adapter_zr_ultra.py`.
This file is the ZR-Ultra TARGET: what is true of this machine only. The Klipper machinery every
target shares (bracketed macro runs, the motion barrier, sensor hooking, token preflight, event
emission, operation timers) lives in openace_printer_base.py. It
contains no sequencing and no ACE knowledge (`design.md:336`).

The rules the base enforces are stated there; the ZR-Ultra facts are these:

  1. **Every vendor macro is named in configuration and checked before it is called.** A macro that is
     not registered is a refusal naming it, never a silent skip and never a substitute. The defaults
     below come from `docs/research/local-repos-survey.md`; the ones marked PENDING have not been run on
     the machine, so an operator who leaves a default in place is told which check still owes evidence.
  2. **Physical selection calls `_CHANGE_TOOL` with the PHYSICAL index (R2).** The preserved vendor
     `T<n>` macro is NOT the primitive: it reads `save_variables.box_modify_t<n>` and calls
     `_CHANGE_TOOL T={mapped}`, so routing through it would apply the vendor's logical map on top of
     openACE's (probe 2026-09-16, `docs/research/target-environments.md` "Tool-change chain").
     `_CHANGE_TOOL T=<physical>` is the candidate primitive, and it is a CANDIDATE until its contract is
     recorded as verified: the adapter refuses selection while `change_tool` is unqualified.
  3. **An action is done when the machine says so, not when the script returns (R3).** Every action
     ends with `toolhead.wait_moves()` -- a macro returns as soon as its moves are QUEUED -- and then
     with evidence specific to the action: for selection, the active extruder is the target AND that
     head's dock sensor reports mounted. A shutdown while waiting is an ACTION_FAILED, never a DONE.
  4. **Heating never blocks the reactor.** `set_temp` issues the non-waiting physical primitive and arms
     a poll that emits HEATER_READY, so heating overlaps selection and unload as the spec requires
     (`design.md:117`).
  5. **Filament arrival is an EVENT, never a poll.** Sensor-guided feeding stops on the observation, so
     the latency between "filament reached the sensor" and "stop issued" is filament that has already
     gone past it. openACE chains Klipper's own `runout_helper.note_filament_present` callback -- the
     same debounced observation the vendor's runout logic acts on, delivered as it happens -- and never
     waits for a sampling tick. Chaining is additive: the original callable is kept and called first, so
     the vendor's behaviour is unchanged. A sensor object that does not expose that callback (a vendor
     fork, or `filament_motion_sensor`, which reports motion rather than presence) falls back to
     sampling, and status says which one is in use, because the fallback is materially weaker evidence.

Sensor semantics are PENDING hardware confirmation. `filament_switch_sensor filament<n>` is read as
"filament is present at head n" and the hub's `path_<n>` as "filament is in the path to head n"; both
readings, and which of them actually changes when filament arrives at the extruder, are recorded in
`docs/testing/phase3-acceptance.md` as unverified until the on-device step passes.

Two more rules from the machine (hardware fixes round 2, read on the ZR-Ultra 2026-09-18):

  6. **Dock polarity is a per-adapter fact: on the ZR-Ultra `docked<n>` True means the tool is IN ITS
     DOCK.** With tool 2 on the carriage `docked2` read False and the other three True, and the vendor's
     `_CHECK_AND_LOCK` refuses to lock when `docked<T>.filament_detected == False` ("tool is not properly
     placed on the mounting bracket"). Mounted is therefore ONE predicate, read fresh in one pass and
     failing closed (D3): the head's extruder is active, its dock switch reads exactly False, and the
     hall object's `Raw` is a finite number inside the vendor's own band (3450..6000 inclusive, the
     complement of `_check_hall_sensor`'s rejection). Anything missing, unreadable, non-finite or
     outside the band is "not mounted", and `mount_evidence` names the failing piece.
  7. **A macro that raises part-way never reaches its own RESTORE_GCODE_STATE, so the adapter owns the
     error path.** Before every bracketed invocation the adapter saves an OUTER state of its own
     (`_openace_outer`, one constant name), and after a failure -- never after a shutdown, when dispatch
     is gone, and never when that invocation's own save did not succeed -- restores it without MOVE,
     keeping the original error as the reason. Because the save is the adapter's and precedes the
     macro's template render, a failure can only ever restore the state saved by that same invocation:
     a validation error raised inside the macro before ITS save cannot reach an older operation's state.
"""
import importlib.util
import logging
import math
import os
import sys

from openace.domain.tip_recipe import remainder_mm
from openace.interfaces.types import EventKind, OpResult


def _load_base():
    """The shared base is a sibling file loaded the way the adapter loads this module: by path, cached
    in sys.modules, so an installed (symlinked) klipper/extras works without a package path."""
    name = "openace_printer_base"
    module = sys.modules.get(name)
    if module is None:
        path = os.path.join(os.path.dirname(os.path.realpath(__file__)), name + ".py")
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules[name] = module
    return module


_base = _load_base()
KlipperPrinterBase = _base.KlipperPrinterBase
# Re-exported for callers and tests that read them from this module.
ACTIONS = _base.ACTIONS
OUTER_STATE = _base.OUTER_STATE
MAX_EXTRUDE_STEP_MM = _base.MAX_EXTRUDE_STEP_MM
MAX_RETRACT_MM = _base.MAX_RETRACT_MM
PARK_TOLERANCE_MM = _base.PARK_TOLERANCE_MM
DEFAULT_MIN_EXTRUDE_TEMP = _base.DEFAULT_MIN_EXTRUDE_TEMP
DEFAULT_MAX_EXTRUDE_ONLY_MM = _base.DEFAULT_MAX_EXTRUDE_ONLY_MM
ACTIVE_POLL_S = _base.ACTIVE_POLL_S
MAX_FALLBACK_HZ = _base.MAX_FALLBACK_HZ
HOOK_MARKER = _base.HOOK_MARKER
MOTION_SENSOR_PREFIX = _base.MOTION_SENSOR_PREFIX
MAX_CALLS_HISTORY = _base.MAX_CALLS_HISTORY
_finite = _base._finite
_number = _base._number

# Vendor macro defaults. VERIFIED entries were read from the machine (target-environments.md);
# PENDING entries come from the vendor config survey and must be confirmed before motion acceptance.
# D4/D5 (2026-09-18 audit): `SM_UNLOAD_PREP`, `SM_PURGE` and `CLEAN_NOZZLE` do not exist on the machine,
# and `PARK_CURRENT_TOOL` UNLOCKS the tool into its dock, so it can never be the park of a filament
# change. The real vendor entry point is `WIPE_NOZZLE`; park and purge are openACE's own
# `_OPENACE_ZRU_*` macros, shipped in config/openace-zr_ultra.cfg so a fresh install has them. Tip
# shaping is openACE's own (TIP-01): no macro.
DEFAULT_MACROS = {
    "change_tool": "_CHANGE_TOOL",          # the vendor's tool change, called with the PHYSICAL index (R2)
    "park": "_OPENACE_ZRU_PARK",
    "purge": "_OPENACE_ZRU_PURGE",
    "wipe": "WIPE_NOZZLE",
    # The printer's own homing (owner, 2026-12-01: the adapter calls a printer-specific homing macro):
    # openACE's `_OPENACE_ZRU_HOME AXIS=<X|Y>` (config/openace-zr_ultra.cfg) runs stock `G28 <axis>`
    # through the vendor's [homing_override], one axis at a time, never bare (a bare G28 picks up the
    # probe tool); the screen software's own Z reference step, when it is installed, lives in that macro.
    "home": "_OPENACE_ZRU_HOME",
    "feed_position": "_OPENACE_ZRU_FEED_POSITION",   # optional: alternate feed positions (config file)
}
ACTIONS = ("change_tool", "park", "purge", "wipe")
# openACE's own macros (config/openace-zr_ultra.cfg). `preflight_load` names each one that is missing:
# a template that was not installed is a refusal before anything moves, never a mid-load surprise.
MACRO_PARK = "_OPENACE_ZRU_PARK"
MACRO_EXTRUDE = "_OPENACE_ZRU_EXTRUDE"
MACRO_PURGE = "_OPENACE_ZRU_PURGE"            # declares `load_mm`, as any configured purge macro must
MACRO_RETRACT = "_OPENACE_ZRU_RETRACT"        # the extruder-alone reverse of a paired unload
MACRO_HOME = "_OPENACE_ZRU_HOME"              # one axis through the printer's own homing
OPENACE_MACROS = (MACRO_PARK, MACRO_EXTRUDE, MACRO_PURGE, MACRO_RETRACT, MACRO_HOME)
# REL-02: every macro config/openace-zr_ultra.cfg ships, with its `variable_openace_rev`, the sha256 of
# its `gcode` body as Klipper's config reader returns it, and the variables it declares. A change to a
# body fails tests/klipper/test_shipped_macros.py until the revision and the hash here are updated.
SHIPPED_MACROS = {
    "_OPENACE_ZRU_EXTRUDE": (1, "a1b35a623334f8eb59bccb3ad669c6c000fc2fa81d69c5e4f32e00f285df81bc",
                             ("openace_rev",)),
    "_OPENACE_ZRU_FEED_POSITION": (1, "f597ce7d543553a9f9e3eaef1ac0b785777ca9992362e851717df6365f9c1b9c",
                                   ("openace_rev", "positions", "at", "back_y", "edge_margin", "front_y",
                                    "speed")),
    "_OPENACE_ZRU_HOME": (1, "08f65225e0f764b9d1557b2cad93c288ad309fe2c65080f2e34316842cc6e419",
                          ("openace_rev",)),
    "_OPENACE_ZRU_PARK": (1, "9712493bebe779b4425f54d1a2fd6bfeb0a22829db6064813b1f557d156cd841",
                          ("openace_rev", "park_x", "park_y", "lane_y")),
    "_OPENACE_ZRU_PURGE": (2, "c99a65f61f68def0df843c7e018307467e609e6ab5100a9fffdc9a5641d0cd42",
                           ("openace_rev", "load_mm", "openace_push_mm", "openace_extruded_mm")),
    "_OPENACE_ZRU_RETRACT": (1, "c33b43712b6c06b1ce2c854c0df5a1a48976dde5ee28646669b67752f862732c",
                             ("openace_rev",)),
}
MACRO_LABELS = {"_OPENACE_ZRU_EXTRUDE": "extrude macro", "_OPENACE_ZRU_FEED_POSITION": "feed-position macro",
                "_OPENACE_ZRU_HOME": "home macro", "_OPENACE_ZRU_PARK": "park macro",
                "_OPENACE_ZRU_PURGE": "purge macro", "_OPENACE_ZRU_RETRACT": "retract macro"}
# 1.75 mm filament: mm^3 per mm of filament (the slicer's purge volumes are mm^3, the extruder moves mm).
MM3_PER_MM = 2.405
# PURGE-01 (docs/design/2026-12-02-purge-position.md): the screen firmware keeps the purge spot in
# `save_variables.purge_position = [x, y]` (G-code frame). openACE reads it before every move to that
# spot and falls back to the default below, which is also what config/openace-zr_ultra.cfg declares:
# X-13 Y285, by the wiper (owner, 2026-12-06: purges only by the wiper; dev-time values ship as
# defaults). It was the vendor's X-13 Y80, over the chamber fan intake.
PURGE_POSITION_VARIABLE = "purge_position"
DEFAULT_PURGE_POSITION = (-13.0, 285.0)
# The lateral-safe lane of the park (machine Y): the screen firmware's own `dock_lane_y` setting, read
# together with purge_position. Default as the screen firmware's and _OPENACE_ZRU_PARK's lane_y.
DOCK_LANE_VARIABLE = "dock_lane_y"
DEFAULT_DOCK_LANE_Y = 260.0
DESCRIBE_MAX_CHARS = 60

# RB-25C rev 10 (docs/design/2026-12-07-rb25-unknown-routes-converge.md §3.4.4): dev-time route values for
# heads whose slots share one hub. Core asks for them only while nothing is measured: E (the expected clear
# point of an occupant) only while the head has no measured route and no learned `clear_mm`; a slot's
# `route_mm` (rest -> head sensor, forward count) only while that slot has no run, reach or `head_mm`; the
# occupant bound U only while no route length is shipped. Keyed by head id and slot label.
#
# Head 2 (h1: A1, A2, A4 through one hub) is INTERIM: E 1500 is the int-13 dev-time measurement, U 1700 is
# E + the 200 mm no-progress window. H0 (spec §8, on hardware, before deploy) measures A1, A2 and A4's route
# lengths from a clean REST and ships the SMALLER of two readings, rounded DOWN to 25 mm, in `route_mm`.
# tools/deploy_check_rb25c.py refuses a deploy while an interim entry lacks any of those route lengths.
ROUTE_DEFAULTS = {
    "h1": {
        "interim": True,                     # E is still interim (H7 refines it); routes are measured (H0)
        "expected_clear_mm": 1500,           # INTERIM: int-13 (2026-12-06), H7 refines it
        "occupant_bound_mm": 1700,           # INTERIM fallback only; route_mm - 100 applies per slot now
        "route_slots": ("A1", "A2", "A4"),   # the slots H0 measures
        # H0 2026-12-07 on int-16, rest -> Head 2 sensor by the unit's count, from the owner's seat; the
        # smaller reading of two, rounded down to 25 mm: A1 1619/1632, A2 1652/1681, A4 1634 (later A4
        # readings 1714/1787 started behind the seat; RB-34: A4's counts are not repeatable run to run and its
        # reverse encoder over-reads to ~1.3, so the smaller count is credited).
        "route_mm": {"A1": 1600, "A2": 1650, "A4": 1625},
    },
}


def _describe(value):
    """A short, never-raising rendering of a saved value for a log line or status text (`repr` of a
    huge int raises on Python 3.11+, and a long list would flood the screen)."""
    try:
        text = repr(value)
    except Exception:
        text = "<unprintable %s>" % type(value).__name__
    return text if len(text) <= DESCRIBE_MAX_CHARS else text[:DESCRIBE_MAX_CHARS - 3] + "..."


class ZrUltraPrinter(KlipperPrinterBase):
    RESUME_STATE_NAMES = ("PAUSE_STATE", "PAUSE", "PAUSEPARK")
    RETURN_STATE_NAMES = ("PAUSE_STATE", "PAUSE")
    """Implements `openace/interfaces/printer.py` for the Wondermaker ZR-Ultra, on the shared base."""
    EXTRUDE_MACRO = MACRO_EXTRUDE
    RETRACT_MACRO = MACRO_RETRACT
    OPENACE_MACROS = OPENACE_MACROS
    SHIPPED_MACROS = SHIPPED_MACROS
    MACRO_LABELS = MACRO_LABELS
    INSTALL_HINT = "install config/openace-zr_ultra.cfg"
    HEAT_WHILE_PARKED = True          # the ZR-Ultra heats a docked tool without complaint (live since 2026-09-18)
    DIRECT_PRIME_MM = 80              # grip to nozzle for a hand load, with a little over (live 2026-09-27)
    # PURGE-02: the ACE load's length from the head sensor to first plastic: WM+ 55 mm default + 25
    # (openACE DIRECT_PRIME_MM) = 80, confirmed by the 2026-12-05 Head 4 measurement (~78 mm sensor to
    # first plastic).
    SENSOR_TO_NOZZLE_MM = DIRECT_PRIME_MM
    # The vendor's toolhead LED colours (macros _RGB_LOAD / _RGB_UNLOAD): blue with filament, red without.
    LED_OBJECT = "neopixel T%d_RGB"
    LED_PRESENT = (0.0, 0.0, 1.0, 0.0)
    LED_ABSENT = (1.0, 0.0, 0.0, 0.0)

    def __init__(self, host, macros=None, ready_band_c=2.0,
                 dock_sensors=None, fallback_poll_hz=0.0, abort_check=None, mount_hall="custom_hall",
                 mount_hall_band=(3450.0, 6000.0), capture_mm=None, capture_step_mm=None, heads=None,
                 owned_action_fault=None, boundary_action_fault=None):
        effective = dict(DEFAULT_MACROS)
        effective.update(macros or {})
        KlipperPrinterBase.__init__(self, host, effective, ready_band_c, fallback_poll_hz,
                                    abort_check, capture_mm, capture_step_mm, heads, owned_action_fault,
                                    boundary_action_fault)
        self.mount_hall = mount_hall or ""
        self.mount_hall_band = (float(mount_hall_band[0]), float(mount_hall_band[1]))
        self.dock_sensors = dict(dock_sensors or {})
        self._purge_status = {}           # the last resolutions, published by target_status()
        self._lane_status = {}
        self._setting_logged = {}         # setting -> last problem logged, so each is logged once

    # ------------------------------------------------------------------ purge position (PURGE-01)
    def park(self, head, op_id):
        self._apply_purge_position()
        return KlipperPrinterBase.park(self, head, op_id)

    # feed_position() is deliberately NOT refreshed: the alternate-position loop starts from, and
    # returns to, where the last park actually went, with the lane that park used. Re-reading
    # mid-operation would make the first leg a straight move from the old spot to a new one, across
    # the bed at print height.

    # ------------------------------------------------------------------ route defaults (RB-25C rev 10)
    @staticmethod
    def _route_entry(head):
        entry = ROUTE_DEFAULTS.get(head)
        return entry if isinstance(entry, dict) else None

    def expected_clear_mm(self, head):
        """Where an occupant on `head` is expected to have cleared the shared hub, withdrawn from the head's
        sensor (mm), for a head with nothing measured; None when this target ships none."""
        entry = self._route_entry(head)
        value = entry.get("expected_clear_mm") if entry else None
        return float(value) if _finite(value) and value > 0 else None

    def route_mm(self, head, label):
        """The shipped route length of slot `label` on `head`, rest -> head sensor (mm); None when not shipped."""
        entry = self._route_entry(head)
        value = (entry.get("route_mm") or {}).get(label) if entry else None
        return float(value) if _finite(value) and value > 0 else None

    def interim_occupant_bound_mm(self, head):
        """The interim occupant bound (mm from the head's sensor) for a head whose route lengths are not shipped
        yet; None otherwise."""
        entry = self._route_entry(head)
        value = entry.get("occupant_bound_mm") if entry and entry.get("interim") else None
        return float(value) if _finite(value) and value > 0 else None

    def target_status(self):
        status = {}
        if self._purge_status:
            status["purge_position"] = dict(self._purge_status)
        if self._lane_status:
            status["dock_lane_y"] = dict(self._lane_status)
        return status

    def _apply_purge_position(self):
        """Copy the purge position and the dock lane into openACE's own park macro's `park_x`/`park_y`
        and `lane_y`: the contract the macro's moves, `_OPENACE_ZRU_FEED_POSITION` and `at_park` read.
        Both are read together, at use time, from save_variables (set from the screen). An operator's
        own `park_macro:` owns its target and is left alone. Never raises: a bad setting is not a
        reason to stop a print."""
        if self.macros.get("park") != MACRO_PARK:
            return
        macro = self.printer.lookup_object("gcode_macro %s" % MACRO_PARK, None)
        if macro is None or not isinstance(getattr(macro, "variables", None), dict):
            return    # preflight / _qualified name the missing macro
        variables, read_problem = self._saved_variables()
        try:
            (x, y), source, problem = self._resolve_purge_position(variables, read_problem)
        except Exception as exc:     # belt and braces: resolution itself must never fail a park
            (x, y), source, problem = DEFAULT_PURGE_POSITION, "default", "purge_position check failed: %s" % exc
        try:
            lane, lane_source, lane_problem = self._resolve_dock_lane(variables, read_problem)
        except Exception as exc:
            lane, lane_source, lane_problem = DEFAULT_DOCK_LANE_Y, "default", "dock_lane_y check failed: %s" % exc
        self._log_once("purge", problem, "using the default X%g Y%g" % (x, y))
        self._log_once("lane", lane_problem, "using the default Y%g" % lane)
        self._purge_status = {"x": float(x), "y": float(y), "source": source, "problem": problem}
        self._lane_status = {"y": float(lane), "source": lane_source, "problem": lane_problem}
        # What Klipper's own SET_GCODE_VARIABLE does: replace the dict, never mutate it in place.
        updated = dict(macro.variables)
        updated["park_x"], updated["park_y"] = float(x), float(y)
        updated["lane_y"] = float(lane)
        macro.variables = updated

    def _log_once(self, key, problem, action):
        """One warning per distinct problem per setting, not one per park."""
        if problem and problem != self._setting_logged.get(key):
            logging.warning("openace: %s; %s", problem, action)
        self._setting_logged[key] = problem or None

    def _saved_variables(self):
        """`(variables, problem)`: save_variables' current dict, `{}` when there is none."""
        saved = self.printer.lookup_object("save_variables", None)
        if saved is None:
            return {}, ""
        try:
            variables = (saved.get_status(self.reactor.monotonic()) or {}).get("variables") or {}
        except Exception as exc:
            return {}, "could not be read: %s" % exc
        return (variables, "") if isinstance(variables, dict) else ({}, "could not be read: not a dict")

    @staticmethod
    def _finite_number(item):
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return None, "is not a number"
        try:
            value = float(item)
        except (OverflowError, ValueError):     # an int too large for a float
            return None, "is not finite"
        if not math.isfinite(value):
            return None, "is not finite"
        return value, ""

    def _resolve_purge_position(self, variables, read_problem=""):
        """`((x, y), source, problem)`. `source` is "saved" or "default"; `problem` is "" unless a saved
        value was rejected or save_variables could not be read."""
        default = DEFAULT_PURGE_POSITION
        if read_problem:
            return default, "default", "purge_position %s" % read_problem
        if PURGE_POSITION_VARIABLE not in variables:
            return default, "default", ""
        value = variables[PURGE_POSITION_VARIABLE]
        prefix = "purge_position %s" % _describe(value)
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            return default, "default", "%s is not a list of two numbers [x, y]" % prefix
        point = []
        for axis, item in zip("XY", value):
            number, why = self._finite_number(item)
            if why == "is not a number":
                return default, "default", "%s: %s %s is not a number" % (prefix, axis, _describe(item))
            if why:
                return default, "default", "%s: %s is not finite" % (prefix, axis)
            point.append(number)
        for index, axis in enumerate("XY"):
            limits = self._travel_limits(index)
            if limits is None:
                continue
            low, high = limits
            if not low <= point[index] <= high:
                return default, "default", ("%s: %s %g is outside the travel limits %g..%g"
                                            % (prefix, axis, point[index], low, high))
        return (point[0], point[1]), "saved", ""

    def _resolve_dock_lane(self, variables, read_problem=""):
        """`(y, source, problem)` for save_variables `dock_lane_y`: a finite number inside the Y travel
        limits. It is a MACHINE coordinate (the park macro converts it), so the limits are not shifted
        by the tool offset."""
        default = DEFAULT_DOCK_LANE_Y
        if read_problem:
            return default, "default", "dock_lane_y %s" % read_problem
        if DOCK_LANE_VARIABLE not in variables:
            return default, "default", ""
        value = variables[DOCK_LANE_VARIABLE]
        prefix = "dock_lane_y %s" % _describe(value)
        number, why = self._finite_number(value)
        if why:
            return default, "default", "%s %s" % (prefix, why)
        limits = self._travel_limits(1, machine=True)
        if limits is not None and not limits[0] <= number <= limits[1]:
            return default, "default", ("%s is outside the Y travel limits %g..%g"
                                        % (prefix, limits[0], limits[1]))
        return number, "saved", ""

    def _travel_limits(self, index, machine=False):
        """The G-code-frame range of axis `index` (0 = X, 1 = Y) for the mounted tool: the toolhead's
        machine limits (from [stepper_x]/[stepper_y]) shifted by the current G-code offset, the same
        conversion `_OPENACE_ZRU_FEED_POSITION` makes (`machine=True`: unshifted). None when the
        limits cannot be read."""
        toolhead = self.printer.lookup_object("toolhead", None)
        try:
            status = toolhead.get_status(self.reactor.monotonic()) or {}
            low = float(status["axis_minimum"][index])
            high = float(status["axis_maximum"][index])
        except Exception:
            return None
        if not (math.isfinite(low) and math.isfinite(high)) or low > high:
            return None
        if machine:
            return low, high
        offset = 0.0
        gcode_move = self.printer.lookup_object("gcode_move", None)
        try:
            move = gcode_move.get_status(self.reactor.monotonic()) or {}
            offset = float(move["position"][index]) - float(move["gcode_position"][index])
        except Exception:
            offset = 0.0
        if not math.isfinite(offset):
            offset = 0.0
        return low - offset, high - offset

    # ------------------------------------------------------------------ target hooks
    def _sensor_edge_feedback(self, head, present):
        """Set the head's LED the moment its inlet sensor changes, while openACE is running an operation.

        Operator, 2026-09-27: the LED lagged the sensor during loads and swaps. The vendor's screen client
        sends _RGB_LOAD / _RGB_UNLOAD promptly, but through the G-code queue, where it waits behind the
        openACE command still running -- up to minutes. Outside an operation the client's own update is
        prompt, so nothing is done here then. The LED is driven directly (no G-code), from the reactor."""
        host = self.host
        coordinator = getattr(host, "coordinator", None)
        busy = (getattr(host, "operation", None) is not None
                or bool(coordinator and coordinator.has_active_operations()))
        if not busy or present is None:
            return
        led = self.printer.lookup_object(self.LED_OBJECT % self._index(head), None)
        helper = getattr(led, "led_helper", None)
        if helper is None:
            return
        helper.set_color(None, self.LED_PRESENT if present else self.LED_ABSENT)
        helper.check_transmit(None)

    def _selection_command(self, head):
        """`_CHANGE_TOOL T=<physical>` (R2). Not the preserved `T<n>` macro: that one maps the index
        through `box_modify_t<n>` first, so calling it would apply a second logical map on top of
        openACE's."""
        return "%s T=%d" % (self.macros["change_tool"], self._index(head))

    def _mount_prerequisite_problems(self, head):
        """The dock switch and the hall object the mount evidence reads, each named when missing."""
        problems = []
        dock = self.dock_sensors.get(head)
        if not dock:
            problems.append("no dock sensor is configured for head %s" % head)
        elif self.printer.lookup_object(dock, None) is None:
            problems.append("dock switch %r for head %s is not a registered object" % (dock, head))
        if not self.mount_hall:
            problems.append("no mount_hall object is configured in [openace]")
        elif self.printer.lookup_object(self.mount_hall, None) is None:
            problems.append("hall object %r missing" % self.mount_hall)
        return problems

    def _load_entry_point_problems(self, head):
        """The capture helper the load calls by literal name. Tip shaping needs no macro (openACE runs its
        own, TIP-01), and the pull-back after it is the coordinator's, through the retract helper."""
        problems = []
        for macro in (MACRO_EXTRUDE,):
            if not self._macro_registered(macro):
                problems.append("%s is not registered on this printer: install config/openace-zr_ultra.cfg "
                                "(the openACE macros are not in the vendor's files)" % macro)
        return problems

    def _load_envelope_problems(self, head, load_mm, capture_mm, purge_mm3):
        """The whole load as extrude-only motion: `load_mm` + `capture_mm` + the purge in mm (1.75 mm
        filament), against this head's max_extrude_only_distance."""
        settings = self._extruder_settings(head)
        section = self._extruder_name(head)
        total = load_mm + float(capture_mm) + float(purge_mm3) / MM3_PER_MM
        if total > settings["max_extrude_only_distance"]:
            return ["a load on head %s needs %.1f mm of extrude-only motion (load_mm %g + "
                    "capture_mm %g + %.1f mm^3 / %.3f) but [%s] max_extrude_only_distance is %g"
                    % (head, total, load_mm, float(capture_mm), float(purge_mm3), MM3_PER_MM,
                       section, settings["max_extrude_only_distance"])]
        return []

    # The ZR-Ultra's feed-path ("tangle") switch per head: `filament_switch_sensor path_<n>` with
    # pause_on_runout. It reads filament_detected=False while the path is under tension. openACE's own
    # unload and feed put the path under tension for moments, and the vendor monitor then pauses the
    # print after an otherwise good swap (live 2026-11-27, ZRU-M006 during a swap). So it is quieted
    # with the runout sensor for the duration of a filament change, and read once the load is done.
    PATH_SENSOR = "path_%d"

    def _path_sensor(self, head):
        short = self.PATH_SENSOR % self._index(head)
        return short, self.printer.lookup_object("filament_switch_sensor " + short, None)

    def quiet_sensor(self, head):
        ok, reason = KlipperPrinterBase.quiet_sensor(self, head)
        try:
            short, sensor = self._path_sensor(head)
            quieted = self.__dict__.setdefault("_path_quieted", set())
            if sensor is not None and head not in quieted and self._sensor_enabled(sensor):
                self.gcode.run_script_from_command("SET_FILAMENT_SENSOR SENSOR=%s ENABLE=0" % short)
                quieted.add(head)
        except Exception as exc:
            if self._critical_exception(exc):
                raise
            logging.warning("openace: could not quiet the feed-path sensor of %s: %s", head, exc)
        return ok, reason

    def restore_sensor(self, head):
        quieted = self.__dict__.setdefault("_path_quieted", set())
        if head in quieted and not self.printer.is_shutdown():
            try:
                short, _sensor = self._path_sensor(head)
                self.gcode.run_script_from_command("SET_FILAMENT_SENSOR SENSOR=%s ENABLE=1" % short)
                quieted.discard(head)
            except Exception as exc:
                if self._critical_exception(exc):
                    raise
                logging.warning("openace: could not re-enable the feed-path sensor of %s: %s", head, exc)
        return KlipperPrinterBase.restore_sensor(self, head)

    def feed_path_problem(self, head):
        """"" when the head's feed path is free, else why not: the switch still reads tension after a
        load, which is a snag or tangle between the spool and the head."""
        try:
            short, sensor = self._path_sensor(head)
            if sensor is None:
                return ""
            detected = sensor.get_status(self.reactor.monotonic()).get("filament_detected")
        except Exception as exc:
            if self._critical_exception(exc):
                raise
            return ""
        if detected is False:
            return ("the feed path to head %s is under tension (its tangle switch is tripped): the spool, "
                    "tube or feeder is snagged" % head)
        return ""

    def _cancel_vendor_runout_pause(self, head):
        """Retracting past the inlet switch schedules a `PAUSE` through `delayed_gcode delayed_pause<n>`
        on this machine; one already scheduled is cancelled."""
        delayed = "delayed_pause%d" % self._index(head)
        if self.printer.lookup_object("delayed_gcode %s" % delayed, None) is not None:
            try:
                self.gcode.run_script_from_command("UPDATE_DELAYED_GCODE ID=%s DURATION=0" % delayed)
            except Exception as exc:
                return False, "could not cancel delayed_gcode %s: %s" % (delayed, exc)
        return True, ""

    def after_start_replay(self):
        """After RESUME re-ran START_PRINT: the pause states (Klipper's PAUSE_STATE, the vendor PAUSE
        macro's PAUSE / PAUSEPARK) still point at the aborted start-up's position. Re-save them at the
        position START_PRINT just finished in, so the vendor RESUME continues from there instead of
        travelling back to where the selection failed."""
        for name in self.RESUME_STATE_NAMES:
            self.gcode.run_script_from_command("SAVE_GCODE_STATE NAME=%s" % name)

    def prepare_return_state(self, saved, head):
        """A finite saved point cannot establish the ZR's current XYZ reference.

        Check fresh target evidence before the vendor's extrusion/wipe tail.
        Never home here, and preserve native safety exceptions from the read.
        """
        toolhead = self.printer.lookup_object("toolhead", None)
        read = getattr(toolhead, "get_status", None)
        status = read(self.reactor.monotonic()) if callable(read) else None
        homed = status.get("homed_axes") if isinstance(status, dict) else None
        if (not isinstance(homed, str) or any(axis not in "xyz" for axis in homed)
                or len(set(homed)) != len(homed)):
            raise RuntimeError("ZR return homing evidence is unreadable (homed_axes=%r); "
                               "restore the target's axis reference before RESUME" % homed)
        missing = "".join(axis for axis in "xyz" if axis not in homed)
        if missing:
            raise RuntimeError("ZR return axes %s are not homed (homed_axes=%r); "
                               "restore the target's axis reference before RESUME; no automatic homing" %
                               (missing, homed))
        return super().prepare_return_state(saved, head)

    @staticmethod
    def _resume_heater_targets(intent):
        """Use declared selection intent without rewriting the observed pause targets."""
        targets = dict(intent['heaters'])
        targets.update(intent.get('selection_heaters', {}))
        return targets

    def prepare_resume_handoff(self, head, intent=None):
        """Restore frozen physical print targets into WM's metadata before its RESUME.

        Recovery heat is not sliced intent. A captured zero means off; without a
        capture, only the vendor's existing positive saved target is established.
        """
        macro = self.printer.lookup_object("gcode_macro RESUME", None)
        variables = getattr(macro, "variables", {})
        if intent is not None:
            targets = self._resume_heater_targets(intent)
            values = {"resume_temperature%d" % self.heads.get(h).physical_index:
                      targets[self.heads.get(h).extruder] for h in self.heads.ids()}
            if "heater_bed" in targets:
                values["resume_bed"] = targets["heater_bed"]
            for name, value in values.items():
                if name in variables:
                    self.gcode.run_script_from_command(
                        "SET_GCODE_VARIABLE MACRO=RESUME VARIABLE=%s VALUE=%.4f" % (name, value))
            return
        index = self.heads.get(head).physical_index
        name = "resume_temperature%d" % index
        if name not in variables:
            return  # a RESUME without this WM+ contract (native, or another macro) is left untouched
        saved = _number(variables[name], None)
        if saved is not None and saved > 0:
            return
        raise RuntimeError("head %s's original print temperature is not established; recovery heat is not print intent" % head)

    def _resume_status(self, name):
        obj = self.printer.lookup_object(name, None)
        read = getattr(obj, 'get_status', None)
        value = read(self.reactor.monotonic()) if callable(read) else None
        return value if isinstance(value, dict) else {}

    def pause_macro_owns_native(self):
        """A PAUSE macro that renames the native handler to BASE_PAUSE saves the print position and
        calls BASE_PAUSE itself, and is a no-op when the print is already paused."""
        row = self._resume_status('configfile').get('settings', {}).get('gcode_macro pause', {})
        source = row.get('gcode')
        return (str(row.get('rename_existing', '')).upper() == 'BASE_PAUSE' and isinstance(source, str)
                and 'BASE_PAUSE' in source and 'pause_resume.is_paused' in source)

    # ------------------------------------------------------------------ mount evidence (rule 6, D3)
    def _mount_check(self, head):
        """`(mounted, evidence)` read fresh in one pass: active extruder, dock switch, hall band.

        The order is the order an operator would check: which extruder Klipper thinks is active, then
        the dock switch (`docked<n>` True = IN THE DOCK on this machine), then the hall reading the
        vendor's `_check_hall_sensor` accepts. The first piece that fails is the evidence.
        """
        active = self._read_active_head()
        if active != head:
            return False, ("the active extruder is %s's, not %s's" % (active, head) if active
                           else "no configured head owns the active extruder")
        name = self.dock_sensors.get(head)
        if not name:
            return False, ("no dock sensor is configured for head %s, so openACE has no evidence that it "
                           "is mounted" % head)
        if self.printer.lookup_object(name, None) is None:
            return False, "dock switch %r is not a registered object" % name
        docked = self._read_dock(head)
        if docked is None:
            return False, "dock switch %r reports no filament_present reading" % name
        if docked is not False:
            return False, "dock switch %r reads True: tool is in its dock" % name
        if not self.mount_hall:
            return False, "no mount_hall object is configured in [openace]"
        hall = self.printer.lookup_object(self.mount_hall, None)
        if hall is None:
            return False, "hall object %r missing" % self.mount_hall
        raw = self._read_hall(hall)
        lo, hi = self.mount_hall_band
        if raw is None:
            return False, "hall object %r reports no Raw reading" % self.mount_hall
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return False, "hall Raw %r is not a number" % (raw,)
        if not math.isfinite(raw):
            return False, "hall Raw %r is not finite" % (raw,)
        if not lo <= raw <= hi:
            return False, "hall Raw %s outside %g..%g" % (raw, lo, hi)
        return True, ("active extruder is %s's, dock switch %r reads False (tool on the carriage), hall "
                      "Raw %s within %g..%g" % (head, name, raw, lo, hi))

    def _read_hall(self, hall):
        get_status = getattr(hall, "get_status", None)
        if get_status is not None:
            try:
                status = get_status(self.reactor.monotonic()) or {}
            except Exception:
                status = {}
            if "Raw" in status:
                return status["Raw"]
        return getattr(hall, "Raw", None)

    def _read_dock(self, head):
        """The ZR-Ultra's `docked<n>`. None when no dock sensor is configured for this head."""
        name = self.dock_sensors.get(head)
        if not name:
            return None
        sensor = self.printer.lookup_object(name, None)
        if sensor is None:
            return None
        helper = getattr(sensor, "runout_helper", sensor)
        present = getattr(helper, "filament_present", None)
        return None if present is None else bool(present)

    # ------------------------------------------------------------------ unload (tip shaping)
    def auto_unload_recipe(self, head, profile):
        """TIP-01: openACE shapes its own tips (the coordinator chooses the profile and runs it through
        the base's tip primitives). This is the per-profile check: what the extruder still retracts after
        the tip shape (`load_mm + capture_mm + 10 - net`, within max_extrude_only_distance) and the
        target pieces the automatic unload needs."""
        problems = []
        if self.host.heater_primitive is None:
            problems.append("unload requires the verified physical heater primitive")
        if not self._macro_registered(MACRO_RETRACT):
            problems.append("%s is not registered; %s" % (MACRO_RETRACT, self.INSTALL_HINT))
        if not self._macro_registered(_base.TIP_CHECKPOINT):
            problems.append("%s is not registered: openACE's tip shaping needs it" % _base.TIP_CHECKPOINT)
        limits, problem = self.tip_limits(head)
        if limits is None:
            problems.append("set up %s before unloading: %s" % (self._head_label(head), problem))
            return None, problems
        remainder = remainder_mm(profile, limits)
        if not _finite(remainder) or remainder <= 0:
            problems.append("tip shape %s leaves nothing to clear the nip with (remainder %s)"
                            % (profile.display, remainder))
        elif remainder > limits.max_extrude_only_distance:
            problems.append("unload remainder %g mm exceeds [%s] max_extrude_only_distance %g"
                            % (remainder, self._extruder_name(head), limits.max_extrude_only_distance))
        return {"remainders": {profile.name: remainder}, "profile": profile.name}, problems


def make_printer(host, macros=None, ready_band_c=2.0, dock_sensors=None,
                 fallback_poll_hz=0.0, abort_check=None, mount_hall="custom_hall",
                 mount_hall_band=(3450.0, 6000.0), capture_mm=None, capture_step_mm=None, heads=None,
                 owned_action_fault=None, boundary_action_fault=None):
    return ZrUltraPrinter(host, macros, ready_band_c, dock_sensors, fallback_poll_hz,
                          abort_check, mount_hall, mount_hall_band, capture_mm, capture_step_mm, heads,
                          owned_action_fault, boundary_action_fault)
