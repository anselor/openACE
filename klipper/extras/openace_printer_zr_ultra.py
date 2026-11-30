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
from contextlib import contextmanager
import importlib.util
import logging
import math
import os
import sys

from openace.binding.gcode_params import quote_param_value
from openace.interfaces.types import EventKind, OpResult


def _load_base():
    """The shared base is a sibling file loaded the way the adapter loads this module: by path, cached
    in sys.modules, so an installed (symlinked) klipper/extras works without a package path."""
    name = "openace_printer_base"
    module = sys.modules.get(name)
    if module is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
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
# change. The real vendor entry point is `WIPE_NOZZLE`; park, purge and unload prep are openACE's own
# `_OPENACE_ZRU_*` macros, shipped in config/openace-zr_ultra.cfg so a fresh install has them.
DEFAULT_MACROS = {
    "change_tool": "_CHANGE_TOOL",          # the vendor's tool change, called with the PHYSICAL index (R2)
    "park": "_OPENACE_ZRU_PARK",
    "unload_prep": "_OPENACE_ZRU_UNLOAD_PREP",
    "purge": "_OPENACE_ZRU_PURGE",
    "wipe": "WIPE_NOZZLE",
    "feed_position": "_OPENACE_ZRU_FEED_POSITION",   # optional: alternate feed positions (config file)
}
ACTIONS = ("change_tool", "park", "unload_prep", "purge", "wipe")
# openACE's own macros (config/openace-zr_ultra.cfg). `preflight_load` names each one that is missing:
# a template that was not installed is a refusal before anything moves, never a mid-load surprise.
MACRO_PARK = "_OPENACE_ZRU_PARK"
MACRO_EXTRUDE = "_OPENACE_ZRU_EXTRUDE"
MACRO_PURGE = "_OPENACE_ZRU_PURGE"            # declares `load_mm`, as any configured purge macro must
MACRO_UNLOAD_PREP = "_OPENACE_ZRU_UNLOAD_PREP"
MACRO_UNLOAD_CLEAR = "_OPENACE_ZRU_UNLOAD_CLEAR"
MACRO_RETRACT = "_OPENACE_ZRU_RETRACT"        # the extruder-alone reverse of a paired unload
OPENACE_MACROS = (MACRO_PARK, MACRO_EXTRUDE, MACRO_PURGE, MACRO_UNLOAD_PREP, MACRO_UNLOAD_CLEAR, MACRO_RETRACT)
# 1.75 mm filament: mm^3 per mm of filament (the slicer's purge volumes are mm^3, the extruder moves mm).
MM3_PER_MM = 2.405
# The operator's full MATERIAL= path owns classification and its unload-temperature table.
# Read its freshly written result only AFTER the macro (including M109 and tip moves) returns.
VENDOR_TIP_SHAPE = "_TIP_SHAPE_RETRACT"
# The numbers are the SUM OF THE E MOVES in each `_TIP_SHAPE_MOVES` branch of the shipped WM+ macros
# (53d7bbe), recipe v1, docs/reference/tip-shaping-recipe.md:
#   pla  20+10-35-5+25+15-35-5-100 = -110 (WM+'s header: "Net retraction -110 mm PLA"; until
#        2026-11-30 this table said 57, the final pull of the 2026-09-18 capture, which is today's abs)
#   abs  20+10-35-5+25+15-35-5-47 = -57;  soft 5-27-5.5-29.5 = -57;
#   petg 15+25-40, three cooling pairs +10/-10, a stamp +35/-35, then -27 = -27 (the vendor's trailing
#        comment says "net -67" and is WRONG; the moves are what the extruder does).
NET_RETRACT_MM = {"pla": 110, "abs": 57, "soft": 57, "petg": 27}
UNLOAD_MARGIN_MM = 10


class ZrUltraPrinter(KlipperPrinterBase):
    RESUME_STATE_NAMES = ("PAUSE_STATE", "PAUSE", "PAUSEPARK")
    RETURN_STATE_NAMES = ("PAUSE_STATE", "PAUSE")
    """Implements `openace/interfaces/printer.py` for the Wondermaker ZR-Ultra, on the shared base."""
    EXTRUDE_MACRO = MACRO_EXTRUDE
    RETRACT_MACRO = MACRO_RETRACT
    OPENACE_MACROS = OPENACE_MACROS
    INSTALL_HINT = "install config/openace-zr_ultra.cfg"
    HEAT_WHILE_PARKED = True          # the ZR-Ultra heats a docked tool without complaint (live since 2026-09-18)
    DIRECT_PRIME_MM = 80              # grip to nozzle for a hand load, with a little over (live 2026-09-27)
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
        """The two helper macros the templates call by literal name, and the vendor's
        `_TIP_SHAPE_RETRACT` the unload chain runs."""
        problems = []
        for macro in (MACRO_EXTRUDE, MACRO_UNLOAD_CLEAR):
            if not self._macro_registered(macro):
                problems.append("%s is not registered on this printer: install config/openace-zr_ultra.cfg "
                                "(the openACE macros are not in the vendor's files)" % macro)
        if not self._macro_registered(VENDOR_TIP_SHAPE):
            problems.append("%s is not registered on this printer: it is the vendor's tip-shaping macro "
                            "that %s calls, and openACE's retraction table mirrors it" % (VENDOR_TIP_SHAPE,
                                                                                         MACRO_UNLOAD_PREP))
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
            return  # native/older handlers without this WM contract remain untouched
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
    @contextmanager
    def _unload_heater_scope(self, head):
        """The vendor emits logical M109 T=<slot>. Inside this mutex-held action only, route it
        directly to the selected physical head, regardless of vendor/openACE alias maps. Preserve
        the vendor's chosen S and M109 wait, and restore every previous handler in finally.
        """
        saved = []
        index = self.host.store.topology.heads[head].extruder_index
        def handler(wait):
            def heat(gcmd):
                if self.printer.is_shutdown():
                    raise gcmd.error("openace: unload heating aborted before the vendor heater call")
                if self.abort_check():
                    raise self.ActionInterrupted("openace: stopped")       # a requested stop, not a fault
                self.host.heater_primitive.heat_physical(index, gcmd.get_float("S", 0.), wait)
                if self.printer.is_shutdown():
                    raise gcmd.error("openace: unload heating aborted; no tip moves may follow")
                if self.abort_check():
                    raise self.ActionInterrupted("openace: stopped")
            return heat
        try:
            for name in ("M104", "M109"):
                scoped = handler(name == "M109")
                description = self.gcode.get_status(self.reactor.monotonic())["commands"].get(name, {}).get("help")
                previous = self.gcode.register_command(name, None)
                saved.append((name, previous, scoped, description))
                self.gcode.register_command(name, scoped)
            yield
        finally:
            for name, previous, scoped, description in reversed(saved):
                current_description = self.gcode.get_status(self.reactor.monotonic())["commands"].get(name, {}).get("help")
                current = self.gcode.register_command(name, None)
                # Do not overwrite a handler another owner installed while the native wait yielded.
                restore = previous if current is scoped else current
                if restore is not None:
                    self.gcode.register_command(name, restore, desc=description if current is scoped else current_description)

    @staticmethod
    def _tip_classes(material):
        # Matches the pinned vendor MATERIAL path; Unknown invokes temperature fallback.
        if material == "Unknown":
            return tuple(NET_RETRACT_MM)
        upper = material.upper()
        if upper.startswith(("TPU", "TPE")):
            return ("soft",)
        if upper.startswith(("PETG", "PCTG")) or upper == "PET":
            return ("petg",)
        if upper.startswith(("ABS", "ASA", "HIPS")) or upper == "WOOD":
            return ("abs",)
        return ("pla",)

    def auto_unload_recipe(self, head, material):
        """Validate without heating/moving; nominal class nets are bounds, not travel evidence."""
        problems = self.preflight(("unload_prep",))
        text = (material or "").strip()
        if not text:
            return None, ["set the filament identity (OPENACE_SET_FILAMENT) before unloading"]
        if any(c in text for c in "\"'\\#*;") or any(ord(c) < 32 for c in text):
            return None, ["unload material contains characters the vendor macro cannot quote safely"]
        if self.macros.get("unload_prep") not in (MACRO_UNLOAD_PREP, VENDOR_TIP_SHAPE):
            problems.append("automatic unload requires the verified MATERIAL/result contract of %s" % VENDOR_TIP_SHAPE)
        if self.host.heater_primitive is None:
            problems.append("unload requires the verified physical heater primitive for vendor M109")
        for macro in (VENDOR_TIP_SHAPE, MACRO_RETRACT):
            if not self._macro_registered(macro):
                problems.append("%s is not registered; install/verify the unload chain" % macro)
        vendor = self.printer.lookup_object("gcode_macro " + VENDOR_TIP_SHAPE, None)
        if vendor is None or "result" not in vendor.get_status(self.reactor.monotonic()):
            problems.append("%s must expose its selected class as result" % VENDOR_TIP_SHAPE)
        classes = self._tip_classes(text)
        load_mm, problem = self._load_mm(head)
        if problem:
            problems.append(problem)
        capture = self.capture_mm.get(head, 0)
        if not _finite(capture) or capture <= 0:
            problems.append("set capture_mm for head %s in [openace_head %s] before unloading" % (head, head))
        if problem or not _finite(capture) or capture <= 0:
            return None, problems
        total = load_mm + float(capture) + UNLOAD_MARGIN_MM
        max_only = self._extruder_settings(head)["max_extrude_only_distance"]
        remainders = {}
        for cls, net in NET_RETRACT_MM.items():
            remainder = total - net
            if not _finite(remainder) or remainder <= 0:
                problems.append("unload class %s has nothing to clear the nip with (remainder %s)" % (cls, remainder))
            elif remainder > max_only:
                problems.append("unload remainder %g mm exceeds [%s] max_extrude_only_distance %g" % (remainder, self._extruder_name(head), max_only))
            remainders[cls] = remainder
        return {"remainders": remainders, "classes": classes, "total_mm": total}, problems

    def preflight_auto_unload(self, head, material):
        return self.auto_unload_recipe(head, material)[1]

    def unload_prep(self, head, material, op_id):
        """Only tip shaping. The coordinator owns coordinated nip clearing and path clearance."""
        recipe, problems = self.auto_unload_recipe(head, material)
        if problems:
            return OpResult(False, op_id, problems[0])
        if self._read_active_head() != head:
            return OpResult(False, op_id, "head %s is not the active extruder; unload would drive another head" % head)
        settings = self._extruder_settings(head)
        current = self._current_temp(head)
        if current is None or current < settings["min_extrude_temp"]:
            return OpResult(False, op_id, "head %s is at %s C, below min_extrude_temp %g C" % (head, current, settings["min_extrude_temp"]))
        self.calls.append(("unload_prep", head, op_id))
        line = "%s MATERIAL=%s" % (self.macros["unload_prep"], quote_param_value(material.strip()))
        line = "SET_GCODE_VARIABLE MACRO=%s VARIABLE=result VALUE='\"\"'\n%s" % (VENDOR_TIP_SHAPE, line)
        with self._unload_heater_scope(head):
            if not self._run_bracketed(line, "unload_prep", head, op_id):
                return OpResult(True, op_id)
        vendor = self.printer.lookup_object("gcode_macro " + VENDOR_TIP_SHAPE)
        cls = vendor.get_status(self.reactor.monotonic()).get("result")
        if cls not in recipe["classes"]:
            self._fail(op_id, "unload_prep", head, "%s returned no supported fresh class: %r" % (VENDOR_TIP_SHAPE, cls))
            return OpResult(True, op_id)
        target = self._heater(head).get_status(self.reactor.monotonic()).get("target")
        if not _finite(target) or target < settings["min_extrude_temp"]:
            self._fail(op_id, "unload_prep", head, "vendor unload target is unavailable or below min_extrude_temp")
            return OpResult(True, op_id)
        self._emit(EventKind.ACTION_DONE, op_id, {"op": "unload_prep", "head": head,
                   "class": cls, "net": NET_RETRACT_MM[cls],
                   "remainder": recipe["remainders"][cls], "target": float(target)})
        return OpResult(True, op_id)


def make_printer(host, macros=None, ready_band_c=2.0, dock_sensors=None,
                 fallback_poll_hz=0.0, abort_check=None, mount_hall="custom_hall",
                 mount_hall_band=(3450.0, 6000.0), capture_mm=None, capture_step_mm=None, heads=None,
                 owned_action_fault=None, boundary_action_fault=None):
    return ZrUltraPrinter(host, macros, ready_band_c, dock_sensors, fallback_poll_hz,
                          abort_check, mount_hall, mount_hall_band, capture_mm, capture_step_mm, heads,
                          owned_action_fault, boundary_action_fault)
