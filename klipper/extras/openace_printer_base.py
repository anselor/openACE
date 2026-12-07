"""Shared Klipper printer machinery for every openACE printer TARGET.

A target module (openace_printer_<model>.py) subclasses `KlipperPrinterBase` and supplies only what is
true of ITS machine: how the physical selection command is built, what counts as mount evidence and
which objects that evidence needs, the entry points its own config/openace-<model>.cfg installs, the
unload (tip-shaping) recipe, and how a vendor's runout pause is cancelled. Everything here is Klipper
itself or openACE's own macro conventions -- nothing names a printer model, a vendor sensor or a
vendor macro.

Rules every target inherits (moved verbatim from the first target implementation, where they were
proved on the machine):

  1. **Every macro is named in configuration and checked before it is called.** A macro that is not
     registered is a refusal naming it, never a silent skip and never a substitute.
  3. **An action is done when the machine says so, not when the script returns (R3).** Every action
     ends with `toolhead.wait_moves()` -- a macro returns as soon as its moves are QUEUED -- and then
     with evidence specific to the action. A shutdown while waiting is an ACTION_FAILED, never a DONE.
  4. **Heating never blocks the reactor.** `set_temp` issues the non-waiting physical primitive and arms
     a poll that emits HEATER_READY.
  5. **Filament arrival is an EVENT, never a poll.** openACE chains Klipper's own
     `runout_helper.note_filament_present` callback (original first, then ours); a sensor object that
     does not expose it falls back to sampling, and status says which one is in use.
  7. **A macro that raises part-way never reaches its own RESTORE_GCODE_STATE, so the adapter owns the
     error path.** Before every bracketed invocation the adapter saves an OUTER state of its own
     (`_openace_outer`) and after a failure -- never after a shutdown, never when that invocation's own
     save did not succeed -- restores it without MOVE, keeping the original error as the reason.

openACE macro CONVENTIONS the base relies on (documented contracts, not printer facts): the purge macro
takes `PURGE=<mm^3>` and declares `load_mm` (and, declaring `openace_push_mm`, takes `PUSH=<mm>`:
PURGE-02); the park macro declares `park_x`/`park_y`; the extrude,
retract and assist-pull helpers take `MM=<whole mm>`. A target supplies compatible macros or overrides
the method.
"""
import collections
import logging
import re
from copy import deepcopy
from dataclasses import dataclass
import math
from types import CodeType, FunctionType, MethodType

from openace.domain.tip_recipe import HeadLimits, UNLOAD_MARGIN_MM
from openace.interfaces.defaults import CAPTURE_STEP_DEFAULT_MM
from openace.interfaces.printer import PrinterHeads
from openace.interfaces.types import (SENSOR_MOTION, SENSOR_NONE, SENSOR_QUALIFIED,
                                      SENSOR_UNQUALIFIED, Event, EventKind, HeadCapabilities,
                                      OpResult, PrinterCapabilities, PrinterSnapshot)

ACTIONS = ("change_tool", "park", "purge", "wipe")
# The adapter's own outer SAVE_GCODE_STATE name (rule 7). One constant: the save precedes every render.
OUTER_STATE = "_openace_outer"
# openACE's own tip shaping (TIP-01): ONE named state saved before the first segment and restored on
# every exit (never after a shutdown); segments never save or restore state themselves. The checkpoint
# command between moves is registered by openACE and raises when a stop is pending.
TIP_STATE = "_openace_tip"
TIP_CHECKPOINT = "_OPENACE_TIP_CHECKPOINT"
TIP_HEAT_POLL_S = 0.25
# The extrude helper is one capture half-step; `capture_step_mm` is bounded to 1..10 (D6).
MAX_EXTRUDE_STEP_MM = 10

# The retract helper (the extruder half of a paired reverse) is bounded to 1..40.
MAX_RETRACT_MM = 40
# C1 revalidation: the toolhead must be within this of the park macro's target (plan 2026-09-18). A
# policy default of openACE's, overridable per target (class attribute), not a fact of any printer.
PARK_TOLERANCE_MM = 0.5
# Klipper's own defaults for [extruder] when the option is not set (klippy/kinematics/extruder.py).
DEFAULT_MIN_EXTRUDE_TEMP = 170.0
DEFAULT_MAX_EXTRUDE_ONLY_MM = 50.0
# Cadence (Global Constraints, R12). There is NO idle timer: with nothing in flight the adapter arms
# nothing at all and reads sensors fresh on demand. While an operation is in flight it samples at 5 Hz
# for heater readiness, and -- only where a sensor could not be hooked and only if an operator configured
# a fallback rate -- for presence as well, for that operation's lifetime and no longer.
ACTIVE_POLL_S = 0.2
MAX_FALLBACK_HZ = 10.0
HOOK_MARKER = "_openace_sensor_hook"
# Klipper's `filament_motion_sensor` reports that filament MOVED, not that it is there. It is never
# presence evidence, and recovery says so by name rather than reporting "no toolhead sensor" for a head
# that plainly has one configured (D2, ruling 6).
MOTION_SENSOR_PREFIX = "filament_motion_sensor"
# `calls` is surfaced in OPENACE_STATUS; bounded so an append-only log does
# not grow for the life of the session against Global Constraint 10's memory budget.
MAX_CALLS_HISTORY = 32


@dataclass(frozen=True)
class ScriptFailure:
    reason: str
    motion: str
    cause: object = None
    barrier_error: object = None
    restore_error: object = None
    submitted: bool = False
    completed: bool = False


class KlipperPrinterBase:
    """The printer-neutral half of `openace/interfaces/printer.py` for any Klipper machine.

    Target hooks (override in the subclass):
      `_selection_command(head)` -> the G-code line that makes `head` the mounted, active head.
      `_mount_check(head)` -> `(mounted, evidence)`, read fresh, failing closed.
      `_mount_prerequisite_problems(head)` -> objects the mount evidence needs that are missing
          (checked by preflight BEFORE the head is mounted; never a substitute for `_mount_check`).
      `_load_entry_point_problems(head)` -> the target's own load/unload helper macros that are missing.
      `_load_envelope_problems(head, load_mm, capture_mm, purge_mm3)` -> the target's extrude-only
          envelope check (filament geometry stays target-side until batch C).
      `_cancel_vendor_runout_pause(head)` -> `(ok, reason)` after a runout sensor was quieted.
    Class attributes: `EXTRUDE_MACRO`, `RETRACT_MACRO` (the helper entry points the
    base runs, None = the target has none), `OPENACE_MACROS` (names the target's cfg installs, for the
    install hint), `INSTALL_HINT` (how to install them), `PARK_TOLERANCE_MM`.
    """
    EXTRUDE_MACRO = None
    RETRACT_MACRO = None
    RESUME_STATE_NAMES = ("PAUSE_STATE",)
    RETURN_STATE_NAMES = ("PAUSE_STATE",)

    def capture_interrupt_state(self):
        """Snapshot native modal/position metadata without dispatching G-code or moving.

        Klipper's SAVE handler copies its current state synchronously. Calling that
        handler directly avoids the G-code mutex and reuses the installed fork's
        state layout; no script, reactor wait or motion belongs in this port.
        """
        move = self.printer.lookup_object("gcode_move", None)
        if move is None or not callable(getattr(move, "cmd_SAVE_GCODE_STATE", None)):
            raise RuntimeError("native G-code state capture is unavailable")
        name = "_OPENACE_INTERRUPTED_PRINT"
        previous = move.saved_states.get(name)
        try:
            command = self.gcode.create_gcode_command("SAVE_GCODE_STATE", "SAVE_GCODE_STATE", {"NAME": name})
            move.cmd_SAVE_GCODE_STATE(command)
            state = deepcopy(move.saved_states[name])
            position = state.get("last_position")
            if (not isinstance(position, (list, tuple)) or len(position) < 3
                    or any(not _finite(value) for value in position)):
                raise RuntimeError("native print position is unavailable or non-finite: %r" % (position,))
            return state
        finally:
            if previous is None:
                move.saved_states.pop(name, None)
            else:
                move.saved_states[name] = previous

    def bind_interrupt_state(self, saved, interrupted):
        """Use first-interruption return coordinates; keep the new vendor park state."""
        saved = deepcopy(saved)
        for name in self.RETURN_STATE_NAMES:
            if name not in saved:
                raise RuntimeError("pause did not establish return state %s" % name)
            saved[name] = deepcopy(interrupted)
        self.restore_resume_state(saved)
        return saved

    def pause_macro_owns_native(self):
        """True when the target's PAUSE macro itself calls the native pause (and does nothing when
        the print is already paused), so the host must not pause natively before running it."""
        return False

    def capture_resume_state(self):
        """Opaque metadata only; no motion. Vendor state names belong to the target subclass."""
        move = self.printer.lookup_object("gcode_move", None)
        states = getattr(move, "saved_states", {})
        return {name: deepcopy(states[name]) for name in self.RESUME_STATE_NAMES if name in states}

    def prepare_return_state(self, saved, head):
        """Rebase the original logical return point into the selected head's native frame.

        A native RESTORE overwrites homing/base offsets. Selection may have installed another
        head's offsets, so copying the old state wholesale would undo that selection. Preserve the
        original G92 shift and modal state, add the current-minus-original homing delta to XYZ base
        and machine return positions, and retain current homing offsets. No MOVE is issued here;
        native RESTORE still owns E compensation and the eventual return barrier.
        """
        if self._read_active_head() != head:
            raise RuntimeError("the required head %s is not selected for resume coordinates" % head)
        move = self.printer.lookup_object("gcode_move", None)
        current = getattr(move, "homing_position", None)
        def vector(value, label):
            if (not isinstance(value, (list, tuple)) or len(value) != 4
                    or any(not _finite(part) for part in value)):
                raise RuntimeError("resume coordinate frame %s is unreadable: %r" % (label, value))
            return value
        vector(current, "current homing offsets")
        prepared = deepcopy(saved)
        for name in self.RETURN_STATE_NAMES:
            if name not in prepared:
                raise RuntimeError("resume coordinate frame %s is missing" % name)
            state = prepared[name]
            old = vector(state.get("homing_position"), name + " original homing offsets")
            delta = [current[i] - old[i] for i in range(3)]
            if any(not _finite(value) for value in delta):
                raise RuntimeError("resume coordinate frame %s offset delta is non-finite" % name)
            for field in ("base_position", "last_position"):
                values = vector(state.get(field), name + " " + field)
                rebased = list(values)
                rebased[:3] = [values[i] + delta[i] for i in range(3)]
                vector(rebased, name + " rebased " + field)
                state[field] = tuple(rebased) if isinstance(values, tuple) else rebased
            offsets = list(old)
            offsets[:3] = current[:3]
            state["homing_position"] = tuple(offsets) if isinstance(old, tuple) else offsets
        self.restore_resume_state(prepared)
        return prepared

    def capture_print_intent(self):
        """Physical heater targets, including deliberately off heaters; never measured heat."""
        names = [self.heads.get(head).extruder for head in self.heads.ids()]
        if self.printer.lookup_object("heater_bed", None) is not None:
            names.append("heater_bed")
        targets = {}
        for name in names:
            obj = self.printer.lookup_object(name, None)
            target = _number(obj.get_status(self.reactor.monotonic()).get("target"), None) if obj else None
            if target is None or not _finite(target) or target < 0:
                raise RuntimeError("heater %s's original print target is unreadable" % name)
            targets[name] = target
        return {"heaters": targets}

    def wait_for_physical_heater(self, extruder, checkpoint):
        """Keep the native thermal wait, checking filament faults on each sample.

        Only this call's heater argument is wrapped. Native thermal/shutdown errors
        propagate unchanged; a recoverable filament pause ends this wait promptly.
        """
        heaters = self.printer.lookup_object("heaters")
        heater = heaters.lookup_heater(extruder)

        class WaitInterrupted(Exception):
            pass

        class CheckedHeater:
            def __getattr__(self, name):
                return getattr(heater, name)

            def check_busy(self, *args, **kwargs):
                busy = heater.check_busy(*args, **kwargs)
                if checkpoint():
                    raise WaitInterrupted()
                return busy

        try:
            heaters._wait_for_temperature(CheckedHeater())
        except WaitInterrupted:
            return False
        return True

    def restore_wait_target(self, sensor, intent):
        """Restore a captured heater target before replaying a consumed sensor wait.

        MINIMUM/MAXIMUM are arrival bounds, not heat commands. Recovery heat must
        never become the target of the resumed print. A non-heater sensor has no
        target to restore. Native heater validation and safety errors propagate.
        """
        targets = intent.get("heaters", {}) if intent is not None else {}
        configured = {self.heads.get(head).extruder for head in self.heads.ids()}
        configured.add("heater_bed")
        if sensor not in targets:
            if sensor in configured:
                raise ValueError("original print target for %s is unavailable; the print stays paused" % sensor)
            return
        target = _number(targets[sensor], None)
        if target is None or not _finite(target) or target < 0:
            raise ValueError("original print target for %s is invalid; the print stays paused" % sensor)
        obj = self.printer.lookup_object(sensor, None)
        if obj is None:
            raise ValueError("heater %s is unavailable; the print stays paused" % sensor)
        heater = obj.get_heater()
        self.printer.lookup_object("heaters").set_temperature(heater, target, False)

    def _native_temperature_wait_owner(self, original, gcmd):
        """Recognize a native leaf through standard extended/mux registration.

        Inspect only; never patch a handler, sensor getter or reactor. The
        registering class's native API and nested code objects identify wrappers.
        This is an API contract, not a runtime source/compiler fingerprint. Software
        mutation without a Klipper restart is outside the recovery contract.
        A different SENSOR leaf or unknown closure remains opaque.
        """
        gcode = self.printer.lookup_object("gcode")
        def native_dispatch(name):
            bound = getattr(gcode, name, None)
            method = getattr(type(gcode), name, None)
            return (isinstance(bound, MethodType) and bound.__self__ is gcode
                    and bound.__func__ is method
                    and method.__qualname__ == "GCodeDispatch." + name)
        def registered_wrapper(fn, method):
            if not isinstance(fn, FunctionType):
                return False
            code = fn.__code__
            register = getattr(type(gcode), method, None)
            parent = getattr(register, "__code__", None)
            return native_dispatch(method) and parent is not None and any(isinstance(item, CodeType) and item is code
                                             for item in parent.co_consts)
        def cells(fn):
            return dict(zip(fn.__code__.co_freevars,
                            (cell.cell_contents for cell in (fn.__closure__ or ()))))
        if registered_wrapper(original, "register_command"):
            if not native_dispatch("_get_extended_params"):
                return None
            closed = cells(original)
            if closed.get("self") is not gcode or "origfunc" not in closed:
                return None
            original = closed["origfunc"]
        if registered_wrapper(original, "register_mux_command"):
            if not native_dispatch("_cmd_mux"):
                return None
            closed = cells(original)
            if closed.get("self") is not gcode or closed.get("cmd") != "TEMPERATURE_WAIT":
                return None
            key, values = gcode.mux_commands.get("TEMPERATURE_WAIT", (None, {}))
            if key != "SENSOR":
                return None
            value = gcmd.get(key, None) if None in values else gcmd.get(key)
            original = values.get(value)
        owner = self.printer.lookup_object("heaters", None)
        method = getattr(type(owner), "cmd_TEMPERATURE_WAIT", None)
        if (owner is None or not isinstance(original, MethodType)
                or original.__self__ is not owner
                or getattr(original, "__func__", None) is not method):
            return None
        return owner if method.__qualname__ == "PrinterHeaters.cmd_TEMPERATURE_WAIT" else None

    def run_checked_temperature_wait(self, gcmd, original, checkpoint, prepare):
        """Run a qualified native sensor wait with scoped checks after samples.

        Native validation, lookup, logging, debug and shutdown order is retained.
        Sensor errors precede a coincident filament latch. prepare restores only
        explicitly captured bare-wait intent; it is not an arrival observation.
        False means the original custom/unqualified handler must be dispatched.
        """
        native = self._native_temperature_wait_owner(original, gcmd)
        if native is None:
            return False
        sensor_name = gcmd.get("SENSOR")
        minimum = gcmd.get_float("MINIMUM", float("-inf"))
        maximum = gcmd.get_float("MAXIMUM", float("inf"), above=minimum)
        if minimum == float("-inf") and maximum == float("inf"):
            raise gcmd.error("Error on 'TEMPERATURE_WAIT': missing MINIMUM or MAXIMUM.")
        if self.printer.get_start_args().get("debugoutput") is not None:
            return True
        sensor = native.heaters[sensor_name] if sensor_name in native.heaters else self.printer.lookup_object(sensor_name)
        toolhead = self.printer.lookup_object("toolhead")
        eventtime = self.reactor.monotonic()
        if prepare():
            return True
        while not self.printer.is_shutdown():
            temperature, target = sensor.get_temp(eventtime)
            if checkpoint():
                return True
            if minimum <= temperature <= maximum:
                return True
            toolhead.get_last_move_time()
            gcmd.respond_raw(native._get_temp(eventtime))
            eventtime = self.reactor.pause(eventtime + 1.)
        return True

    def restore_resume_state(self, saved):
        """Restore pre-handoff metadata after native re-pause, without a MOVE command."""
        move = self.printer.lookup_object("gcode_move", None)
        if move is None:
            raise RuntimeError("gcode_move is unavailable; original resume state cannot be restored")
        for name, state in saved.items():
            if name not in self.RESUME_STATE_NAMES:
                raise ValueError("resume state %s is not owned by this target" % name)
            move.saved_states[name] = deepcopy(state)

    def verify_print_ready(self, head):
        """Klipper owns the extrusion safety threshold; never invent one in the workflow."""
        extruder = self.printer.lookup_object(self.heads.get(head).extruder, None)
        if extruder is None:
            return False, "head %s's extruder object is unavailable" % head
        status = extruder.get_status(self.reactor.monotonic())
        if status.get("can_extrude") is not True:
            return False, "head %s reports can_extrude=%r; check its heater readings before continuing" % (
                head, status.get("can_extrude"))
        return True, ""

    def prepare_resume_handoff(self, head, intent=None):
        """Optional target metadata preparation. Shared Klipper has no vendor variables."""
        return None

    def target_status(self):
        """Target-specific facts for `printer.openace.printer_target`: JSON values only, cheap (it is
        read on every status build), never raising. Shared Klipper has none."""
        return {}

    OPENACE_MACROS = ()
    # REL-02: DATA ONLY. openACE's own macros this target's shipped config defines, as name ->
    # (variable_openace_rev, sha256 of the committed `gcode` body, the variables it declares), and a
    # person's name for each. The comparison lives in openace/binding/shipped_macros.py: GEN-04 keeps
    # hashing out of printer target and adapter files.
    SHIPPED_MACROS = {}
    MACRO_LABELS = {}
    INSTALL_HINT = "install this printer target's openACE macro file"
    PARK_TOLERANCE_MM = PARK_TOLERANCE_MM
    # Whether this machine tolerates heating a head that is parked / not mounted: a fact of the
    # printer model, so a target attribute (operator 2026-09-22: not a config token).
    HEAT_WHILE_PARKED = False
    # PURGE-02: the target's own head-sensor-to-first-plastic length when `[openace_head]
    # sensor_to_nozzle_mm` is not set; None = the target has none (the purge macro's load_mm is pushed).
    SENSOR_TO_NOZZLE_MM = None

    def __init__(self, host, macros=None, ready_band_c=2.0, fallback_poll_hz=0.0,
                 abort_check=None, capture_mm=None, capture_step_mm=None, heads=None,
                 owned_action_fault=None, boundary_action_fault=None):
        self.host = host
        self.ActionInterrupted = type("ActionInterrupted", (host.printer.command_error,), {})
        external_owned = owned_action_fault or (lambda exc: False)
        self.owned_action_fault = lambda exc: isinstance(exc, self.ActionInterrupted) or external_owned(exc)
        self.boundary_action_fault = boundary_action_fault or (lambda exc: False)
        if not isinstance(heads, PrinterHeads):
            raise TypeError("printer target requires an injected PrinterHeads view")
        self.heads = heads
        self.capture_mm = dict(capture_mm or {})   # head -> inlet switch to gear nip (D6), 0 = unset
        self.capture_step_mm = dict(capture_step_mm or {})   # head -> commanded step bound, 1..10
        # Returns a reason when an abort has been requested. Checked immediately after `wait_moves()`
        # returns, which is the moment the machine has actually stopped moving and the moment openACE
        # would otherwise issue the next thing (R28, second detail).
        self.abort_check = abort_check or (lambda: "")
        # Sampling presence is opt-in and capped: it is a fallback for a sensor that could not be
        # hooked, never the normal path, and the device-side feed length stays the hard bound (R12).
        rate = min(float(fallback_poll_hz or 0.0), MAX_FALLBACK_HZ)
        self.fallback_poll_s = (1.0 / rate) if rate > 0 else 0.0
        self.printer = host.printer
        self.gcode = host.gcode
        self.reactor = host.reactor
        self.ready_band_c = ready_band_c
        self.macros = dict(macros or {})
        self._subs = []
        self._session = 1
        self._seq = 0
        self._sensors = {}
        self._active_head = None
        self._heat_watch = {}
        self._op_token = None                   # identifies the in-flight operation, if any (I2)
        self._poll_timer = None
        self._fast_until = 0.0
        self._sensor_mode = {}                  # head -> "event" | "sampled"; reported in status
        self._unchain = []                      # restores every callback we chained, on stop()
        self._quieted = {}                      # head -> the runout sensor state the vendor left
        self._sensor_notes = {}                 # head -> a sensor openACE could not restore (status)
        self.calls = collections.deque(maxlen=MAX_CALLS_HISTORY)   # (action, head, op_id)

    # ------------------------------------------------------------------ target hooks
    def _selection_command(self, head):
        """The G-code line that makes `head` the mounted, active head (the target's tool-change
        primitive with ITS argument convention). Qualification, barrier, active-head and mount checks
        are the base's."""
        raise NotImplementedError("%s must implement _selection_command(head)" % type(self).__name__)

    def _mount_check(self, head):
        """`(mounted, evidence)` read fresh in one pass, failing closed."""
        return False, "the %s printer target implements no mount evidence" % type(self).__name__

    def _mount_prerequisite_problems(self, head):
        """Objects the mount evidence needs that are missing right now, for preflight."""
        return []

    def _load_entry_point_problems(self, head):
        """The target's own load/unload helper macros that are not registered, each named."""
        return []

    def _load_envelope_problems(self, head, load_mm, capture_mm, purge_mm3):
        """The target's extrude-only envelope check for a load (geometry stays target-side)."""
        return []

    def _cancel_vendor_runout_pause(self, head):
        """After `head`'s runout sensor was disabled: cancel any pause the vendor already scheduled.
        `(ok, reason)`; the base has nothing to cancel."""
        return True, ""

    # ------------------------------------------------------------------ lifecycle
    def start(self):
        """Hook the sensors. Nothing is armed: an idle printer runs no openACE timer at all (R12)."""
        self._sensors = dict((head, self._read_sensor(head)) for head in self._heads())
        self._active_head = self._read_active_head()
        for head in self._heads():
            self._subscribe_sensor(head)
        if self._poll_timer is None:
            self._poll_timer = self.reactor.register_timer(self._poll, self.reactor.NEVER)

    def stop(self):
        # UNREGISTER, not just park (M3): `UnitPoller.stop` states the rule and this is the same
        # situation -- a parked timer is still a registered timer, and "one owner per timer" wants the
        # owner gone when the adapter is. `start()` guards on `is None`, so a restart registers a fresh
        # one rather than a second.
        if self._poll_timer is not None:
            self.reactor.unregister_timer(self._poll_timer)
            self._poll_timer = None
        for head in list(self._quieted):        # a runout sensor quieted for an operation is not ours to keep
            self.restore_sensor(head)
        for restore in self._unchain:           # leave the vendor's objects exactly as they were found
            restore()
        self._unchain = []

    def sensor_modes(self):
        """`{head: "event" | "sampled" | "none"}` for status: sampled arrival is weaker evidence."""
        return dict((head, self._sensor_mode.get(head, "none")) for head in self._heads())

    def _subscribe_sensor(self, head):
        """Chain Klipper's own presence callback so arrival reaches openACE as it happens.

        `filament_switch_sensor` calls `runout_helper.note_filament_present(...)` from its button
        handler. Chaining it (original first, then ours) adds an observer without replacing vendor
        behaviour. Upstream has two signatures for it -- `(is_filament_present)` on older Klipper and
        `(eventtime, is_filament_present)` on current master -- so the wrapper reads the LAST positional
        argument and works under both.
        """
        name = self.heads.get(head).toolhead_sensor
        if not name:
            self._sensor_mode[head] = "none"
            return
        sensor = self.printer.lookup_object(name, None)
        helper = getattr(sensor, "runout_helper", None) if sensor is not None else None
        if helper is not None and getattr(helper, HOOK_MARKER, None) is self:
            return                                  # already hooked: never chain a callback twice
        original = getattr(helper, "note_filament_present", None)
        if original is None:
            self._sensor_mode[head] = "sampled" if sensor is not None else "none"
            if sensor is not None:
                logging.info("openace: %s exposes no note_filament_present; presence for %s can only "
                             "be sampled%s", name, head,
                             (" at %.1f Hz during operations" % (1.0 / self.fallback_poll_s)
                              if self.fallback_poll_s else " on demand (no fallback rate configured)"))
            return

        def chained(*args, **kwargs):
            result = original(*args, **kwargs)
            present = args[-1] if args else kwargs.get("is_filament_present")
            self._note_sensor(head, None if present is None else bool(present))
            return result

        helper.note_filament_present = chained
        setattr(helper, HOOK_MARKER, self)
        self._unchain.append(lambda h=helper, o=original, c=chained: self._restore(h, o, c))
        self._sensor_mode[head] = "event"

    @staticmethod
    def _restore(helper, original, installed):
        """Put the vendor's callback back, but ONLY if ours is still the one installed (R24).

        Something else may have chained the same callback after openACE did. Restoring blindly would
        then discard that add-on's wrapper and silently unhook it. If we are no longer on top, the hook
        stays where it is and openACE's own chain link simply stops being reached when the outer wrapper
        is removed.
        """
        if getattr(helper, "note_filament_present", None) is not installed:
            logging.info("openace: leaving %r hooked: something else wrapped it after openACE did",
                         helper)
            return
        helper.note_filament_present = original
        setattr(helper, HOOK_MARKER, None)

    def _note_sensor(self, head, present):
        if present == self._sensors.get(head):
            return
        self._sensors[head] = present
        source = self._sensor_mode.get(head, "none")
        try:
            # TIP-02 §6 step 1: every head-sensor change, for a hardware trace. Logging only.
            logging.info("openace: head sensor on %s (%s) now reads %s, source %s", self._head_label(head),
                         head, {True: "filament", False: "clear"}.get(present, "unknown"), source)
        except Exception:
            logging.exception("openace: logging a head sensor change failed")
        self._emit(EventKind.SENSOR_CHANGED, None, {"head": head, "present": present,
                                                    "source": source})
        try:
            self._sensor_edge_feedback(head, present)
        except Exception:
            logging.exception("openace: sensor feedback for %s failed", head)

    def _sensor_edge_feedback(self, head, present):
        """Target hook: show the operator a head sensor change as it happens. Default: nothing."""
        return None


    # ------------------------------------------------------------------ Printer
    def capabilities(self):
        """Capabilities are LIVE facts: what is configured and present on this machine right now."""
        heads = {}
        for head_id in self.heads.ids():
            head = self.heads.get(head_id)
            state = self._sensor_state(head_id)
            step = int(self.capture_step_mm.get(head_id, CAPTURE_STEP_DEFAULT_MM))
            heads[head_id] = HeadCapabilities(
                toolhead_sensor=(state == SENSOR_QUALIFIED),
                tip_shaping=True,           # openACE's own tip shaping (TIP-01) runs on any Klipper target
                heat_while_parked=(self.host.heater_primitive is not None and self.HEAT_WHILE_PARKED),
                nozzle=self.host.head_nozzle(head_id),
                sensor_state=state, sensor_name=head.toolhead_sensor or "",
                capture_mm=int(self.capture_mm.get(head_id, 0) or 0),
                capture_step_mm=step, sensor_to_nozzle_mm=self._sensor_to_nozzle(head_id))
        return PrinterCapabilities(heads)

    def preflight(self, actions=ACTIONS):
        """Every reason this printer could not carry out a change, found BEFORE one begins (R13).

        Discovering mid-change that the purge macro is missing leaves filament half-loaded in a hot
        nozzle; discovering it here is a refused command.
        """
        problems = []
        for action in actions:
            reason = self._qualified(action)
            if reason:
                problems.append(reason)
        return problems

    def _qualified(self, action):
        """"" when the action's macro is configured and registered; otherwise why it may not be used.
        An operator-supplied macro is expected to implement the documented contract (the purge macro
        takes PURGE=<mm^3> and declares load_mm; the park macro declares park_x/park_y)."""
        macro = self.macros.get(action)
        if not macro:
            return "no macro is configured for %s" % action
        if not self._macro_registered(macro):
            return ("%s is configured to call %r, which is not registered on this printer; set "
                    "%s_macro in [openace] to the vendor's own macro" % (action, macro, action))
        return ""

    def _sensor_qualified(self, head_id):
        """A configured presence sensor whose object exists on the printer is usable: its readings are
        taken fresh and an unreadable one refuses by name at the point of use."""
        name = self.heads.get(head_id).toolhead_sensor
        return bool(name) and self.printer.lookup_object(name, None) is not None

    def _sensor_state(self, head_id):
        """Which of the four sensor answers applies to this head (D2, ruling 6).

        Configuration, capability and qualification are three different facts and were collapsed into
        one boolean. On the machine every head had `toolhead_sensor:` configured and hooked, none had
        its per-head token recorded, and recovery told the operator there was no toolhead sensor -- so
        they went looking for a wiring fault that did not exist.
        """
        name = self.heads.get(head_id).toolhead_sensor
        if not name:
            return SENSOR_NONE
        if name.split()[0] == MOTION_SENSOR_PREFIX:
            return SENSOR_MOTION
        return SENSOR_QUALIFIED if self._sensor_qualified(head_id) else SENSOR_UNQUALIFIED

    def read_presence(self, head):
        """Read this head's presence sensor FRESH, right now (D2, ruling 5).

        The event path is the live source during operations and stays so: an arrival has to reach
        openACE as it happens, not on the next sample. But an edge is the only thing that path ever
        produces, so a head that has not changed since the adapter started -- or one whose hook was
        installed after the last change -- simply has no observation, and recovery was reading that
        absence as "no sensor". Recovery is not an operation and runs no timer; it asks once, here.

        Returns None when there is nothing that can answer: no sensor, a motion sensor, or an object
        that reports no presence field.
        """
        if not self.capabilities().heads[head].sensor_reports_presence:
            return None
        return self._read_sensor(head)

    def snapshot(self):
        """Sensors AND the active head are read FRESH here: there is no
        background timer keeping either cache warm, and a cached value with no timer behind it is
        just a stale value with a confident name. A vendor macro or a manual `ACTIVATE_EXTRUDER` can
        move the active extruder without going through openACE at all, and the coordinator's decision
        to skip a physical selection is read straight off this field -- a cached `active_head` would
        let that motion go unnoticed and the change would proceed against the wrong head.
        """
        self._active_head = self._read_active_head()
        for head in self._heads():
            if self._sensor_mode.get(head) != "event":
                self._sensors[head] = self._read_sensor(head)
        temps = {}
        for head_id in self._heads():
            heater = self._heater(head_id)
            if heater is None:
                temps[head_id] = (0.0, 0.0)
                continue
            status = heater.get_status(self.reactor.monotonic())
            temps[head_id] = (float(status.get("temperature", 0.0)), float(status.get("target", 0.0)))
        # `mounted` is EVIDENCE, not a restatement of which extruder is active. Deriving
        # it from the active extruder alone made it a second name for `active_head`, so a head whose
        # dock sensor said it was not latched still reported mounted -- and the coordinator's
        # already-active shortcut fed filament into it. The ONE predicate (rule 6, D3) answers here, in
        # `select_head` and after park; a head whose target evidence is missing has no evidence and
        # is therefore not mounted.
        mounted = dict((head_id, self.mounted(head_id)) for head_id in self._heads())
        return PrinterSnapshot(self._session, self._seq, self._active_head, mounted, temps,
                               dict(self._sensors))


    def select_head(self, head, op_id):
        """The target's selection command, then a motion barrier, then evidence (R2, R3).

        The command itself is the target's (`_selection_command`): which macro, and how the physical
        head is named to it, is a fact of the machine. Everything after it is not.
        """
        refusal = self._qualified("change_tool")
        if refusal:
            return OpResult(False, op_id, refusal)
        command = self._selection_command(head)
        self.calls.append(("select_head", head, op_id))
        if not self._run_script(command, "select_head", head, op_id):
            return OpResult(True, op_id)
        self._active_head = self._read_active_head()
        if self._active_head != head:
            self._fail(op_id, "select_head", head,
                       "after %s the printer reports %s active" % (command, self._active_head))
            return OpResult(True, op_id)
        ok, evidence = self._mount_check(head)
        if not ok:
            # The extruder is active but the machine does not report the head mounted. Reporting DONE
            # here would let the coordinator feed filament into a head that may not be latched.
            self._fail(op_id, "select_head", head,
                       "the active extruder is %s but it is not mounted: %s" % (head, evidence))
            return OpResult(True, op_id)
        self._emit(EventKind.HEAD_SELECTED, op_id, {"head": head, "evidence": evidence})
        return OpResult(True, op_id)

    def _run_script(self, line, action, head, op_id, failure_data=None):
        """Run a vendor script and WAIT FOR ITS MOTION (R3). False means the failure was already emitted.

        A macro returns as soon as its moves are queued, so without the barrier "done" means "the
        G-code was parsed". `wait_moves()` covers queued toolhead motion only; whether the full
        vendor tool-change chain has finished is a hardware question, which is why selection also checks its
        own evidence and why the action stays unqualified until that check passes (R3-amended).
        """
        outcome = self._run_script_outcome(line, action, head, op_id)
        if outcome is None:
            return True
        extra = failure_data(outcome.motion) if failure_data is not None else None
        self._report_script_failure(outcome, op_id, action, head, extra)
        return False

    def _critical_exception(self, exc):
        return exc is not None and (self.printer.is_shutdown() or (
            isinstance(exc, self.printer.command_error) and not self.owned_action_fault(exc)))

    def is_safety_exception(self, exc):
        """Target-owned classification; core must not import Klipper exception classes."""
        return self._critical_exception(exc)

    def _script_failure_errors(self, outcome):
        """One priority rule for actions: native, internal, carrier."""
        causes = (outcome.cause, outcome.barrier_error, outcome.restore_error)
        critical = next((exc for exc in causes
                         if self._critical_exception(exc)), None)
        unknown = next((exc for exc in causes if exc is not None and not self.owned_action_fault(exc)), None)
        boundary = next((exc for exc in causes if exc is not None and self.boundary_action_fault(exc)), None)
        # A trusted START/RESUME carrier must still unwind its macro, but never outrank an
        # independent native safety error from the motion barrier or modal-state restoration.
        original = critical if critical is not None else unknown if unknown is not None else boundary
        return critical, original

    def _report_script_failure(self, outcome, op_id, action, head, extra=None, quiet=None):
        # Exceptions stay local. Published action data never contains an exception object.
        critical, original = self._script_failure_errors(outcome)
        if quiet is not None and original is None and outcome.motion == "stopped":
            quiet.append(outcome.reason)       # the caller reports it (PURGE-02 step-down)
            return
        try:
            self._fail(op_id, action, head, outcome.reason, motion=outcome.motion, extra=extra)
        except Exception as reporting_error:
            if original is None:
                raise
            logging.exception("openace: action failure publication failed; preserving original exception")
            if critical is None and self._critical_exception(reporting_error):
                raise reporting_error from original
        if original is not None:
            raise original

    def _run_bracketed(self, line, action, head, op_id, failure_data=None, quiet=None):
        """`_run_script` inside the adapter's OWN gcode-state bracket (rule 7). False = failure emitted.

        The openACE macros save and restore modal state (M82/M83, M220, M221, feedrate) around their
        moves, but a macro that raises part-way never reaches its own RESTORE. So the adapter saves a
        fresh outer state first, and after a failure restores it -- without MOVE, never after a
        shutdown (G-code dispatch is gone), and never unless THIS invocation's save succeeded: a save
        that raised is reported as the failure and nothing is restored. The original error stays in
        front; what happened to the state is appended.

        `quiet` (a list): a failure with the machine stopped and no exception to carry is appended to it
        instead of being reported, for a caller whose action does not fail on it.
        """
        aborting = self.abort_check()
        if aborting:
            if quiet is not None:
                quiet.append("aborted before %s was issued: %s" % (action, aborting))
                return False
            self._fail(op_id, action, head, "aborted before %s was issued: %s" % (action, aborting))
            return False
        try:
            self.gcode.run_script_from_command("SAVE_GCODE_STATE NAME=%s" % OUTER_STATE)
        except Exception as exc:
            self._report_script_failure(ScriptFailure(
                "could not save gcode state before %s: %s" % (action, exc),
                "stopped", cause=exc), op_id, action, head, quiet=quiet)
            return False                            # no save succeeded: nothing may be restored
        outcome = self._run_script_outcome(line, action, head, op_id)
        if outcome is None:
            return True
        reason, motion = outcome.reason, outcome.motion
        restore_error = None
        if not self.printer.is_shutdown():
            try:
                self.gcode.run_script_from_command("RESTORE_GCODE_STATE NAME=%s" % OUTER_STATE)
            except Exception as exc:
                reason = "%s; could not restore gcode state: %s" % (reason, exc)
                restore_error = exc
            else:
                reason = "%s; gcode state restored" % reason
        extra = failure_data(motion) if failure_data is not None else None
        self._report_script_failure(ScriptFailure(reason, motion, outcome.cause,
            outcome.barrier_error, restore_error, outcome.submitted, outcome.completed),
            op_id, action, head, extra, quiet=quiet)
        return False

    def _run_script_outcome(self, line, action, head, op_id):
        """The body of `_run_script`: None on success, else `(reason, motion)` for the caller to emit."""
        aborting = self.abort_check()
        if aborting:
            # Checked BEFORE the vendor call as well as after it (R38): a purge that was already
            # delivered does not entitle the wipe that follows it to run.
            return ScriptFailure("aborted before %s was issued: %s" % (action, aborting), "stopped")
        during = ""
        failure = None
        try:
            self.gcode.run_script_from_command(line)
            # An abort landing here is RECORDED, not acted on (GC18, I1). The macro has returned as
            # soon as its moves were QUEUED, so returning at this point would declare the action
            # aborted while the vendor's toolhead moves are still executing -- and openACE would run
            # its abort bookkeeping, ACE stop confirmation included, against a machine still moving.
            # The barrier below therefore runs unconditionally; the check after it decides the
            # outcome, at the moment the machine has actually stopped.
            during = self.abort_check()
        except Exception as exc:
            # A macro that queued motion and THEN raised is the same situation as one that returned
            #: the moves are already on the toolhead. Failing straight out of here
            # skipped the barrier, so the coordinator released `printer:motion` and started its abort
            # bookkeeping while the machine was still executing them. The barrier runs in the
            # `finally` below whatever happened, and this ORIGINAL error is what gets reported.
            failure = exc
        finally:
            barrier = self._barrier()
        # A barrier that RETURNED because the printer shut down is not evidence that the queued moves
        # finished. Klipper stopped mid-flight, and where the
        # toolhead got to is exactly what nobody knows -- so a shutdown makes the motion state UNKNOWN
        # for the same reason a barrier that raised does, including when a macro error came first.
        shutdown = self.printer.is_shutdown()
        motion = "unknown" if (barrier is not None or shutdown) else "stopped"
        if barrier is not None:
            uncertain = "the motion barrier failed (%s)" % barrier
        elif shutdown:
            uncertain = "the printer shut down before the move completed"
        else:
            uncertain = ""
        if failure is not None:
            reason = str(failure)
            if uncertain:
                # Neither the macro nor the barrier can say where the machine stopped. The action is
                # ACTION_FAILED with the original error kept in front, plus the fact that the motion
                # state is unknown -- never DONE, and never a bare barrier error that would hide why
                # the action failed in the first place.
                reason = ("%s; %s, so whether the queued moves finished is UNKNOWN -- treat this head "
                          "as uncertain: check it, then try again" % (reason, uncertain))
            return ScriptFailure(reason, motion, failure, barrier, submitted=True)
        if uncertain:
            return ScriptFailure("%s after %s, so whether the queued moves finished is UNKNOWN -- treat this "
                    "head as uncertain: check it, then try again" % (uncertain, action), motion,
                    barrier_error=barrier, submitted=True)
        aborting = during or self.abort_check()
        if aborting:
            when = "while %s was running" % action if during else "after the moves completed"
            # The body and its barrier completed independently of the abort.
            # Stop evidence alone never supplies this completion fact.
            return ScriptFailure("aborted %s: %s" % (when, aborting), "stopped",
                                 submitted=True, completed=True)
        return None

    def _barrier(self):
        """`toolhead.wait_moves()`, returning the exception it raised rather than raising it.

        The caller needs the barrier to have run before it decides anything, and it needs to keep the
        error that brought it here. Returning the failure instead of propagating it is what lets both
        be true at once.
        """
        try:
            toolhead = self.printer.lookup_object("toolhead", None)
            if toolhead is not None:
                toolhead.wait_moves()
        except Exception as exc:
            return exc
        return None

    def _fail(self, op_id, action, head, reason, motion="stopped", extra=None):
        """`motion` is what the adapter can SAY about the machine, not about the action.

        "stopped" means a motion barrier completed (or none was ever needed, because the failure landed
        before anything was issued). "unknown" means `wait_moves()` itself could not answer, so queued
        moves may still be executing -- and the coordinator must keep holding the printer rather than
        handing it to the next operation.
        """
        data = {"op": action, "head": head, "reason": reason, "motion": motion}
        data.update(extra or {})
        self._emit(EventKind.ACTION_FAILED, op_id, data)

    def verify_motion_stopped(self):
        """Re-run the barrier for a recovery that is trying to release an uncertain hold.

        The only evidence openACE has that the toolhead is idle is a barrier that RETURNS. Returns
        `(ok, reason)`; `OPENACE_RECOVER` releases the printer reservation only on ok.
        """
        barrier = self._barrier()
        if barrier is not None:
            if self._critical_exception(barrier):
                raise barrier
            return False, "the motion barrier is still failing (%s)" % barrier
        if self.printer.is_shutdown():
            return False, "the printer is shut down; restart it before recovering"
        return True, ""

    def mounted(self, head):
        """Is `head` on the carriage, by the ONE predicate (rule 6, D3)? Fails closed."""
        return self._mount_check(head)[0]

    def mount_evidence(self, head):
        """What the mount evidence for `head` actually is, naming the piece that failed (or all of them).

        The coordinator refuses a selection whose head is already active but not mounted, and a refusal
        that does not name the sensor leaves the operator guessing which one to look at.
        """
        return self._mount_check(head)[1]

    def set_temp(self, head, target, op_id):
        """Non-blocking: issue the physical primitive and watch for readiness."""
        primitive = self.host.heater_primitive
        if primitive is None:
            return OpResult(False, op_id, "no verified physical heater primitive: %s"
                            % self.host.heater_routing_reason)
        self.calls.append(("set_temp", head, op_id))
        try:
            primitive.heat_physical(self._index(head), float(target), False)
        except Exception as exc:
            # A declared filament interruption is an action refusal. An implementation exception
            # must retain its identity for the host's bounded INTERNAL_ERROR_HOLD, not become an
            # indefinitely repeatable heater failure. Native safety errors propagate unchanged.
            if self._critical_exception(exc) or self.boundary_action_fault(exc) or not self.owned_action_fault(exc):
                raise
            return OpResult(False, op_id, "heater command failed: %s" % exc)
        self._heat_watch[head] = (float(target), op_id, self._op_token)
        self._arm()
        return OpResult(True, op_id)

    def _homing_lines(self, missing):
        """ONE call of the configured homing command for all `missing` axes, never bare, so a homing
        override's preamble (a Z lift, an endstop query) runs once. A traditional command takes the
        letters (`G28 X Y`); a macro takes `AXIS=XY`."""
        command = self.macros.get("home") or "G28"
        axes = [a.upper() for a in ("x", "y", "z") if a in missing]
        if re.match(r"^[A-Za-z][0-9]+(\.[0-9]+)?$", command):
            return ["%s %s" % (command, " ".join(axes))]
        return ["%s AXIS=%s" % (command, "".join(axes))]

    def _print_running(self):
        stats = self.printer.lookup_object("print_stats", None)
        state = (stats.get_status(self.reactor.monotonic()) or {}).get("state") if stats is not None else None
        paused = getattr(self.printer.lookup_object("pause_resume", None), "is_paused", False)
        return state in ("printing", "paused") or bool(paused)

    def unhomed_axes(self, axes):
        """Which of `axes` are not homed now: what `home_axes` would home (UX-11: the screen says
        "Homing" only then)."""
        toolhead = self.printer.lookup_object("toolhead", None)
        status = toolhead.get_status(self.reactor.monotonic()) if toolhead is not None else {}
        homed = str((status or {}).get("homed_axes", ""))
        return [a for a in axes if a not in homed]

    def home_axes(self, head, axes, op_id):
        """Home whichever of `axes` ("x", "y", ...) are not homed, with the printer's own homing.
        Nothing to do: ACTION_DONE at once, no G-code. Never inside a print (a home would move the
        print's reference): ACTION_FAILED with a plain reason, which pauses rather than ends it."""
        toolhead = self.printer.lookup_object("toolhead", None)
        status = toolhead.get_status(self.reactor.monotonic()) if toolhead is not None else {}
        homed = str((status or {}).get("homed_axes", ""))
        missing = [a for a in axes if a not in homed]
        if not missing:
            self._emit(EventKind.ACTION_DONE, op_id, {"op": "home", "head": head, "homed": []})
            return OpResult(True, op_id)
        if self._print_running():
            self._fail(op_id, "home", head, "the printer is not homed during a print; openACE will not "
                                            "home mid-print")
            return OpResult(True, op_id)
        command = self.macros.get("home") or ""
        if not command or not self._macro_registered(command):
            return OpResult(False, op_id, "no homing command is registered on this printer (%r)" % command)
        self.calls.append(("home", head, op_id))
        if not self._run_bracketed("\n".join(self._homing_lines(missing)), "home", head, op_id):
            return OpResult(True, op_id)
        status = toolhead.get_status(self.reactor.monotonic()) or {}
        still = [a for a in missing if a not in str(status.get("homed_axes", ""))]
        if still:
            self._fail(op_id, "home", head, "homing did not home %s" % ", ".join(a.upper() for a in still))
            return OpResult(True, op_id)
        self._emit(EventKind.ACTION_DONE, op_id, {"op": "home", "head": head, "homed": missing})
        return OpResult(True, op_id)

    def park(self, head, op_id):
        """Park keeps the tool MOUNTED (D5): the macro moves it to the purge position and nothing else.

        `PARK_CURRENT_TOOL` unlocks the tool into its dock, so a park that ran it would leave the
        coordinator feeding, purging and wiping with no tool on the carriage. Whatever macro is
        configured, the evidence after the barrier is re-read: a head that is no longer mounted is an
        ACTION_FAILED here, and the coordinator's existing failure path stops the change before
        tip shaping, retract and feed.
        """
        refusal = self._qualified("park")
        if refusal:
            return OpResult(False, op_id, refusal)
        self.calls.append(("park", head, op_id))
        if not self._run_bracketed(self.macros["park"], "park", head, op_id):
            return OpResult(True, op_id)
        ok, evidence = self._mount_check(head)
        if not ok:
            self._fail(op_id, "park", head, "head %s is no longer mounted after park: %s" % (head, evidence))
            return OpResult(True, op_id)
        self._emit(EventKind.ACTION_DONE, op_id, {"op": "park", "head": head})
        return OpResult(True, op_id)

    def feed_positions(self, head):
        """Alternate feed positions come from the target's own macro (`feed_position` in its macro
        map), which declares how many it offers in `variable_positions`. No macro: none."""
        name = self.macros.get("feed_position")
        macro = self.printer.lookup_object("gcode_macro %s" % name, None) if name else None
        if macro is None:
            return 0
        try:
            return max(0, int(macro.get_status(self.reactor.monotonic()).get("positions", 0)))
        except Exception:
            return 0

    def feed_position(self, head, index, op_id):
        name = self.macros.get("feed_position")
        if not name or self.printer.lookup_object("gcode_macro %s" % name, None) is None:
            return OpResult(False, op_id, "this printer offers no alternate feed positions")
        self.calls.append(("feed_position", head, op_id))
        if not self._run_bracketed("%s POS=%d" % (name, int(index)), "feed_position", head, op_id):
            return OpResult(True, op_id)
        ok, evidence = self._mount_check(head)
        if not ok:
            self._fail(op_id, "feed_position", head,
                       "head %s is no longer mounted after moving to a feed position: %s" % (head, evidence))
            return OpResult(True, op_id)
        self._emit(EventKind.ACTION_DONE, op_id, {"op": "feed_position", "head": head})
        return OpResult(True, op_id)

    def finish_load(self, head, purge_mm3, op_id, push_mm=None, step_down_c=None, prime_mm3=None,
                    on_step=None):
        """Push, purge, then wipe (PURGE-02 §E). Both must be qualified: a load that silently skips its
        purge is worse than a refusal, and a purge whose units were never checked is worse still.

        openACE's own purge macro (it declares `openace_push_mm`) is called twice: `PUSH=<push_mm>
        PURGE=0`, then `PUSH=0 PURGE=<purge_mm3>`; with `step_down_c`, the heater is then set to it and
        waited for, and `PUSH=0 PURGE=<prime_mm3>` primes at that temperature. `push_mm` None pushes
        the macro's `load_mm`. Any other macro (a custom `purge_macro`) gets one call (`PURGE=` only: it pushes its own
        `load_mm`), at the current temperature, with no step-down. `on_step(key)` says "push" and
        "purge" as each starts. The reported extrusion is the sum of the calls; `pushed_mm` is the push
        once it completed, else 0."""
        problems = self.preflight(("purge", "wipe"))
        if problems:
            return OpResult(False, op_id, "; ".join(problems))
        if not _finite(purge_mm3) or purge_mm3 < 0:
            return OpResult(False, op_id, "purge volume %r is not a finite, non-negative number of mm^3"
                            % (purge_mm3,))
        self.calls.append(("finish_load", head, op_id))
        purge_name = self.macros.get("purge") or ""
        purge_object = self.printer.lookup_object("gcode_macro %s" % purge_name, None)
        variables = self._macro_variables(purge_object)
        report_supported = "openace_extruded_mm" in variables
        staged = "openace_push_mm" in variables
        done = {"extruded": 0.0, "pushed": 0.0, "running": False}

        def reset_report():
            if not report_supported:
                return False
            try:
                self.gcode.run_script_from_command(
                    "SET_GCODE_VARIABLE MACRO=%s VARIABLE=openace_extruded_mm VALUE=-1" % purge_name)
            except Exception:
                # Evidence is optional: a custom purge macro (`purge_macro`) that does not report must
                # degrade verification to unsupported, never turn a valid load into an action error.
                return False
            return True

        def current(motion="stopped"):
            value = self._macro_variables(purge_object).get("openace_extruded_mm") if report_supported else None
            # A custom purge macro may have no reporting variable. Loading remains supported and the
            # later verifier sees `unsupported`; an uncertain barrier cannot prove queued extrusion.
            return float(value) if _finite(value) and value >= 0 and motion == "stopped" else None

        def report(complete, motion="stopped"):
            value = (current(motion) if done["running"] else 0.0) if supported[0] else None
            total = done["extruded"] + value if value is not None else None
            extrusion = {"extruded_mm": total, "complete": bool(complete),
                         "source": ("purge_macro" if total is not None else "unsupported")}
            if staged:
                extrusion["pushed_mm"] = done["pushed"]      # 0 or the whole push (one G1)
            return {"extrusion": extrusion}

        def call(line, step):
            if on_step is not None:
                on_step(step)
            supported[0] = reset_report() if supported[0] else False
            done["running"] = True
            if not self._run_bracketed(line, "finish_load", head, op_id,
                                       failure_data=lambda motion: report(False, motion)):
                return False
            done["running"] = False
            value = current()
            if value is None:
                supported[0] = False
            else:
                done["extruded"] += value
            return True

        supported = [report_supported]
        step_note = None
        name = self.macros["purge"]
        if staged:
            push = push_mm
            if push is None:
                load_mm, _problem = self._load_mm(head)
                push = load_mm or 0.0
                self._say_once("unmeasured:%s" % head, "openace: %s: load length not measured; using %g mm"
                               % (self._head_label(head), push))
            if not call("%s PUSH=%.2f PURGE=0" % (name, float(push)), "push"):
                return OpResult(True, op_id)
            done["pushed"] = float(push)
            if not call("%s PUSH=0 PURGE=%.1f" % (name, purge_mm3), "purge"):
                return OpResult(True, op_id)
            if step_down_c and prime_mm3:
                # The load is done: push and purge ran. A step-down that does not finish is a note on
                # the completed load, never a load failure (a retry would pull fresh filament back).
                why = self._step_down(head, float(step_down_c))
                if not why:
                    failed = []
                    if on_step is not None:
                        on_step("purge")
                    supported[0] = reset_report() if supported[0] else False
                    done["running"] = True
                    if self._run_bracketed("%s PUSH=0 PURGE=%.1f" % (name, float(prime_mm3)), "finish_load",
                                           head, op_id, quiet=failed):
                        value = current()
                        if value is None:
                            supported[0] = False
                        else:
                            done["extruded"] += value
                    else:
                        why = failed[0] if failed else "the prime at %.0f did not finish" % float(step_down_c)
                        supported[0] = False         # a partial prime's extrusion is not known
                    done["running"] = False
                if why:
                    step_note = {"done": False, "target": float(step_down_c), "reason": str(why)}
                    if self.abort_check():
                        # A stop or pause stops here: nothing more moves, and the load is not failed.
                        result = report(True)
                        if not supported[0]:
                            result["extrusion"].update(extruded_mm=None, source="unsupported")
                        self._emit(EventKind.ACTION_DONE, op_id, dict(
                            {"op": "finish_load", "head": head, "step_down": step_note}, **result))
                        return OpResult(True, op_id)
        else:
            self._say_once("single-call:%s" % name, "openace: purge macro %s takes no PUSH; the push and the purge "
                           "run as one call with its load_mm, with no step-down to the new temperature" % name)
            if not call("%s PURGE=%.1f" % (name, purge_mm3), "purge"):
                return OpResult(True, op_id)
        if not self._run_bracketed(self.macros["wipe"], "finish_load", head, op_id,
                                   failure_data=lambda motion: report(False, motion)):
            return OpResult(True, op_id)
        result = report(True)
        if not supported[0]:
            result["extrusion"].update(extruded_mm=None, source="unsupported")
        if step_note is not None:
            result["step_down"] = step_note
        self._emit(EventKind.ACTION_DONE, op_id, dict({"op": "finish_load", "head": head}, **result))
        return OpResult(True, op_id)

    def _sensor_to_nozzle(self, head):
        configured = getattr(self.heads.get(head), "sensor_to_nozzle_mm", None)
        return configured if configured is not None else self.SENSOR_TO_NOZZLE_MM

    def _macro_variables(self, macro):
        if macro is None:
            return {}
        try:
            values = macro.get_status(self.reactor.monotonic())
        except Exception:
            values = getattr(macro, "variables", None)
        return values if isinstance(values, dict) else {}

    def _say_once(self, key, text):
        said = self.__dict__.setdefault("_said_once", set())
        if key not in said:
            said.add(key)
            logging.info("%s", text)

    def _step_down(self, head, target):
        """PURGE-02 §C: set the new filament's temperature and wait for it before the last prime."""
        primitive = self.host.heater_primitive
        if primitive is None:
            return "no verified physical heater primitive: %s" % self.host.heater_routing_reason
        primitive.heat_physical(self._index(head), target, False)
        if not self.wait_for_physical_heater(self._extruder_name(head), lambda: bool(self.abort_check())):
            return "stopped while %s cooled to %.0f" % (self._head_label(head), target)
        return ""

    # ------------------------------------------------------------------ tip shaping (TIP-01)
    def is_shutdown(self):
        """Whether Klipper has shut down: no G-code may be sent (a tip shape then restores nothing)."""
        return bool(self.printer.is_shutdown())

    def _head_label(self, head):
        """What a person calls the head: "Head 4" (1-based physical number), never its id."""
        return "Head %d" % (self._index(head) + 1)

    def tip_limits(self, head):
        """`(HeadLimits, "")` for this head, or `(None, why it cannot be checked)`: the extrude-only
        distance and speed limits of its [extruder] section, the load and capture distances the unload
        remainder is built on, and the heater's range for an unload temperature."""
        settings = self._extruder_settings(head)
        load_mm, problem = self._load_mm(head)
        if problem:
            return None, problem
        capture = self.capture_mm.get(head, 0)
        if not _finite(capture) or capture <= 0:
            return None, "its capture distance is not set"
        velocity = settings.get("max_extrude_only_velocity")
        if velocity is None:
            return None, "its max_extrude_only_velocity cannot be read"
        return HeadLimits(self._head_label(head), settings["max_extrude_only_distance"],
                          velocity, float(load_mm), float(capture), UNLOAD_MARGIN_MM,
                          settings["min_extrude_temp"], settings.get("max_temp")), ""

    def tip_segment_lines(self, moves):
        """One segment as G-code: relative E from zero at 100 % speed and flow, the moves queued back to
        back with the stop checkpoint between them, then a barrier. `moves` are (E mm, F mm/min, dwell s)."""
        lines = ["M83", "G92 E0", "M220 S100", "M221 S100"]
        for i, (e, f, dwell) in enumerate(moves):
            if i:
                lines.append(TIP_CHECKPOINT)
            lines.append("G1 E%s F%s" % (_gnum(e), _gnum(f)))
            if dwell:
                lines.append("G4 P%d" % int(round(float(dwell) * 1000)))
        lines.append("M400")
        return lines

    def save_tip_state(self, head, op_id):
        """`SAVE_GCODE_STATE NAME=_openace_tip`, once before the first segment. `(ok, reason)`."""
        if self.printer.is_shutdown():
            return False, "the printer is shut down"
        try:
            self.gcode.run_script_from_command("SAVE_GCODE_STATE NAME=%s" % TIP_STATE)
        except Exception as exc:
            if self._critical_exception(exc):
                raise
            return False, "could not save the print's G-code state: %s" % exc
        self.calls.append(("save_tip_state", head, op_id))
        return True, ""

    def restore_tip_state(self, head, op_id):
        """`RESTORE_GCODE_STATE NAME=_openace_tip` without MOVE: the print's E mode, E position and
        speed/flow factors come back. Runs on every exit of a tip shape, a stop included (it is not an
        action, so a pending stop does not refuse it); never after a shutdown, when dispatch is gone.
        `(ok, reason)`."""
        if self.printer.is_shutdown():
            return False, "the printer shut down; the G-code state was not restored"
        try:
            self.gcode.run_script_from_command("RESTORE_GCODE_STATE NAME=%s" % TIP_STATE)
        except Exception as exc:
            if self._critical_exception(exc):
                raise
            return False, "could not restore the print's G-code state: %s" % exc
        self.calls.append(("restore_tip_state", head, op_id))
        return True, ""

    def run_tip_segment(self, head, moves, op_id):
        """One tip-shaping segment (`tip_segment_lines`), its barrier, and ACTION_DONE / ACTION_FAILED.

        No OUTER_STATE bracket: the tip shape's one named state (`save_tip_state`) is the only
        save/restore layer, and its restore always comes last. A stop pending at a checkpoint raises
        there; the barrier still runs before the failure is reported."""
        if self._read_active_head() != head:
            return OpResult(False, op_id, "%s is not the active head, so the tip shape would drive "
                                          "another head" % self._head_label(head))
        self.calls.append(("tip_segment", head, op_id))
        outcome = self._run_script_outcome("\n".join(self.tip_segment_lines(moves)), "tip_segment",
                                           head, op_id)
        if outcome is None:
            self._emit(EventKind.ACTION_DONE, op_id, {"op": "tip_segment", "head": head})
            return OpResult(True, op_id)
        self._report_script_failure(outcome, op_id, "tip_segment", head,
                                    {"submitted": bool(outcome.submitted), "completed": bool(outcome.completed)})
        return OpResult(True, op_id)

    def heat_and_settle(self, head, target_c, op_id, abort_check=None, timeout_s=300.0, settle_s=3.0,
                        band_c=2.0):
        """Heat or COOL `head` to `target_c` through the physical heater primitive (never the vendor's
        logical M109), then wait until it has been within `band_c` of the target for `settle_s`.
        The wait polls `abort_check` (a stop ends it at once, reported `stopped`) and fails after
        `timeout_s`. ACTION_DONE / ACTION_FAILED with `op` "tip_heat"."""
        primitive = self.host.heater_primitive
        if primitive is None:
            return OpResult(False, op_id, "no verified physical heater primitive: %s"
                            % self.host.heater_routing_reason)
        abort = abort_check or self.abort_check
        why = abort()
        if why:
            return OpResult(False, op_id, "aborted before heating: %s" % why)
        heater = self._heater(head)
        if heater is None:
            return OpResult(False, op_id, "head %s has no heater object" % head)
        self.calls.append(("tip_heat", head, op_id))
        target = float(target_c)
        state = {}

        def waiter(_name=None):
            eventtime = self.reactor.monotonic()
            deadline = eventtime + float(timeout_s)
            since = None
            while True:
                if self.printer.is_shutdown():
                    state["reason"] = "the printer shut down while heating"
                    return False
                stop = abort()
                if stop:
                    state["stopped"] = stop
                    return False
                temp = _number(heater.get_status(eventtime).get("temperature"), None)
                if temp is not None and abs(temp - target) <= band_c:
                    since = eventtime if since is None else since
                    if eventtime - since >= settle_s:
                        return True
                else:
                    since = None
                if eventtime >= deadline:
                    state["reason"] = ("head %s did not settle at %.0f C within %.0f s (it reads %s C)"
                                       % (head, target, float(timeout_s),
                                          "%.0f" % temp if temp is not None else "nothing"))
                    return False
                eventtime = self.reactor.pause(eventtime + TIP_HEAT_POLL_S)

        try:
            checked = getattr(primitive, "heat_physical_checked", None)
            if checked is not None:
                ok = checked(self._index(head), target, True, waiter)
            else:
                primitive.heat_physical(self._index(head), target, False)
                ok = waiter()
        except Exception as exc:
            if self._critical_exception(exc) or self.boundary_action_fault(exc) or not self.owned_action_fault(exc):
                raise
            self._fail(op_id, "tip_heat", head, "heater command failed: %s" % exc)
            return OpResult(True, op_id)
        if ok:
            self._emit(EventKind.ACTION_DONE, op_id, {"op": "tip_heat", "head": head, "target": target})
        elif "stopped" in state:
            self._fail(op_id, "tip_heat", head, "stopped while heating: %s" % state["stopped"],
                       extra={"stopped": True})
        else:
            self._fail(op_id, "tip_heat", head, state.get("reason", "heating did not complete"))
        return OpResult(True, op_id)

    def extrude(self, head, mm, op_id):
        """One capture half-step (D6): the extruder alone is COMMANDED `mm` whole millimetres.

        `EXTRUDE_MACRO MM=<d>` runs through the bracket, so it has the barrier, the abort
        checks and the shutdown rule every action has, and its state bracket makes the commanded
        length exactly `mm` whatever speed/flow override the caller had in force. Completion proves
        the motor ran its command, not that filament moved: whether the gears gripped, or the
        filament advanced, is established by the head sensor and the load's own verification. Integer
        because `Ace2Driver._move()` sends `int(length_mm)`: both motors are commanded the SAME `d`.
        """
        if isinstance(mm, bool) or not isinstance(mm, int) or not 1 <= mm <= MAX_EXTRUDE_STEP_MM:
            return OpResult(False, op_id, "extrude step must be a whole number of millimetres in 1..%d, "
                                          "not %r" % (MAX_EXTRUDE_STEP_MM, mm))
        if not self.EXTRUDE_MACRO:
            return OpResult(False, op_id, "the %s printer target has no extrude helper macro" % type(self).__name__)
        if not self._macro_registered(self.EXTRUDE_MACRO):
            return OpResult(False, op_id, "%s is not registered on this printer; %s"
                                          % (self.EXTRUDE_MACRO, self.INSTALL_HINT))
        if self._read_active_head() != head:
            return OpResult(False, op_id, "head %s is not the active extruder, so an extrude would drive "
                                          "another head" % head)
        self.calls.append(("extrude", head, op_id))
        if not self._run_bracketed("%s MM=%d" % (self.EXTRUDE_MACRO, mm), "extrude", head, op_id):
            return OpResult(True, op_id)
        self._emit(EventKind.ACTION_DONE, op_id, {"op": "extrude", "head": head, "mm": mm})
        return OpResult(True, op_id)

    def retract(self, head, mm, op_id):
        """The extruder ALONE is COMMANDED `mm` whole
        millimetres backwards, 1..40, through `RETRACT_MACRO MM=<d>` inside the bracket --
        the same contract as `extrude` with the sign reversed. Completion proves the motor ran its
        command, not that filament came back: cleanup's fresh inlet reading is what says anything
        about that, and only about the inlet."""
        if isinstance(mm, bool) or not isinstance(mm, int) or not 1 <= mm <= MAX_RETRACT_MM:
            return OpResult(False, op_id, "retract must be a whole number of millimetres in 1..%d, "
                                          "not %r" % (MAX_RETRACT_MM, mm))
        if not self.RETRACT_MACRO:
            return OpResult(False, op_id, "the %s printer target has no retract helper macro" % type(self).__name__)
        if not self._macro_registered(self.RETRACT_MACRO):
            return OpResult(False, op_id, "%s is not registered on this printer; %s"
                                          % (self.RETRACT_MACRO, self.INSTALL_HINT))
        if self._read_active_head() != head:
            return OpResult(False, op_id, "head %s is not the active extruder, so a retract would drive "
                                          "another head" % head)
        self.calls.append(("retract", head, op_id))
        if not self._run_bracketed("%s MM=%d" % (self.RETRACT_MACRO, mm), "retract", head, op_id):
            return OpResult(True, op_id)
        self._emit(EventKind.ACTION_DONE, op_id, {"op": "retract", "head": head, "mm": mm})
        return OpResult(True, op_id)

    def _park_target(self, head):
        """The park position is a CONTRACT of the configured park macro, like `load_mm` is of the
        purge macro: the `gcode_macro` object named by `park_macro` must declare `park_x` and
        `park_y`, the G90 target it moves to. `((x, y), "")` or `(None, problem)`."""
        name = self.macros.get("park") or ""
        if not name:
            return None, "no macro is configured for park, so its target is unknown"
        macro = self.printer.lookup_object("gcode_macro %s" % name, None)
        if macro is None:
            return None, ("park macro %s is not a registered gcode_macro, so its target is unknown%s"
                          % (name, ": %s" % self.INSTALL_HINT if name in self.OPENACE_MACROS else ""))
        variables = None
        get_status = getattr(macro, "get_status", None)
        if get_status is not None:
            try:
                variables = get_status(self.reactor.monotonic())
            except Exception:
                variables = None
        if not isinstance(variables, dict):
            variables = getattr(macro, "variables", None)
        variables = variables or {}
        target = []
        for axis in ("park_x", "park_y"):
            if axis not in variables:
                return None, ("park macro %s declares no %s variable; openACE needs the target it parks at "
                              "to revalidate the toolhead position" % (name, axis))
            value = variables[axis]
            if not _finite(value):
                return None, "park macro %s declares %s=%r, which is not a finite number" % (name, axis, value)
            target.append(float(value))
        return (target[0], target[1]), ""

    def at_park(self, head):
        """C1: is the toolhead within `self.PARK_TOLERANCE_MM` of the park macro's target, in the same
        frame the macro commands in (`gcode_move.gcode_position`, the G90 coordinates with the
        offsets the macro's own G0 saw)? Read fresh; `(ok, reason)`; nothing moves."""
        target, problem = self._park_target(head)
        if problem:
            return False, problem
        gcode_move = self.printer.lookup_object("gcode_move", None)
        if gcode_move is None:
            return False, "no gcode_move object, so the toolhead position cannot be read"
        try:
            status = gcode_move.get_status(self.reactor.monotonic()) or {}
        except Exception as exc:
            return False, "gcode_move status could not be read: %s" % exc
        position = status.get("gcode_position")
        if position is None:
            return False, "gcode_move reports no gcode_position, so the toolhead position cannot be read"
        try:
            x, y = float(position[0]), float(position[1])
        except (TypeError, ValueError, IndexError):
            return False, "gcode_move reports an unreadable gcode_position %r" % (position,)
        if not (math.isfinite(x) and math.isfinite(y)):
            return False, "gcode_position X%r Y%r is not finite" % (position[0], position[1])
        distance = math.hypot(x - target[0], y - target[1])
        tolerance = self.PARK_TOLERANCE_MM
        if distance > tolerance:
            return False, ("gcode position X%.1f Y%.1f is %.1f mm from the park target X%g Y%g (tolerance %g)"
                           % (x, y, distance, target[0], target[1], tolerance))
        return True, ("gcode position X%.1f Y%.1f is within %g mm of the park target X%g Y%g"
                      % (x, y, tolerance, target[0], target[1]))

    def settle_motion(self):
        """Run the motion barrier and say whether it RETURNED: the only evidence that
        queued toolhead motion -- a manual travel back to the park target included -- has finished
        before an unload reads position, mount and temperature. Same rule as
        `verify_motion_stopped`: a barrier that raised or a shut-down printer is not evidence."""
        return self.verify_motion_stopped()

    def preflight_load(self, head, target_c, purge_mm3, capture_mm=None):
        """Every load number checked before anything moves (R-preflight). Returns problem strings.

        The TARGET temperature is checked, not the current one (a cold head is a valid start; readiness
        is re-checked right before extrusion). The extrude-only distance is the whole load: `load_mm`
        (nip to nozzle, the macro variable) + `capture_mm` (switch to nip) + the purge in mm. The
        CONFIGURED park/purge/wipe macros (whatever `*_macro` resolved them to), the
        target's own helper entry points (`_load_entry_point_problems`) and the objects its mount
        evidence needs (`_mount_prerequisite_problems`) are each named individually when missing; the
        extrude-only envelope is the target's (`_load_envelope_problems`).
        """
        problems = []
        if capture_mm is None:
            capture_mm = self.capture_mm.get(head, 0)
        settings = self._extruder_settings(head)
        section = self._extruder_name(head)
        if not _finite(target_c):
            problems.append("load target temperature %r for head %s is not a finite number" % (target_c, head))
        elif float(target_c) < settings["min_extrude_temp"]:
            problems.append("load target %g C for head %s is below [%s] min_extrude_temp %g C"
                            % (float(target_c), head, section, settings["min_extrude_temp"]))
        if not _finite(purge_mm3) or purge_mm3 < 0:
            problems.append("purge volume %r for head %s is not a finite, non-negative number of mm^3"
                            % (purge_mm3, head))
        for action in ("park", "purge", "wipe"):
            macro = self.macros.get(action)
            if not macro:
                problems.append("no macro is configured for %s" % action)
            elif not self._macro_registered(macro):
                problems.append("%s is configured to call %r, which is not registered on this printer; set "
                                "%s_macro in [openace] to a registered macro%s"
                                % (action, macro, action,
                                   " (%s)" % self.INSTALL_HINT if macro in self.OPENACE_MACROS else ""))
        problems += list(self._load_entry_point_problems(head))
        measured = self._sensor_to_nozzle(head)
        if measured is not None and measured > settings["max_extrude_only_distance"]:
            problems.append("[openace_head %s] sensor_to_nozzle_mm %g exceeds [%s] max_extrude_only_distance %g"
                            % (head, measured, section, settings["max_extrude_only_distance"]))
        load_mm, problem = self._load_mm(head)
        if problem:
            problems.append(problem)
        elif _finite(purge_mm3) and purge_mm3 >= 0 and _finite(capture_mm):
            problems += list(self._load_envelope_problems(head, load_mm, float(capture_mm), float(purge_mm3)))
        problems += list(self._mount_prerequisite_problems(head))
        return problems

    def quiet_sensor(self, head):
        """Disable `head`'s runout sensor for the filament manipulation that follows (R-runout).

        Called AFTER selection and park, so whatever the vendor's `_ENABLE_SENSOR` did during the tool
        change is what gets recorded and later restored. Retracting past the inlet switch would
        otherwise schedule the vendor's runout pause; one already scheduled is cancelled through the
        target's `_cancel_vendor_runout_pause`. Returns `(ok, reason)`. A partial setup (disabled, but the cancel failed)
        keeps its record, so `restore_sensor` still puts the sensor back.
        """
        name = self.heads.get(head).toolhead_sensor
        if not name:
            return False, "head %s has no toolhead_sensor to quiet" % head
        if self.printer.is_shutdown():
            return False, "the printer is shut down, so %r cannot be quieted" % name
        sensor = self.printer.lookup_object(name, None)
        if sensor is None:
            return False, "toolhead sensor %r for head %s is not a registered object" % (name, head)
        record = self._quieted.get(head)
        if record is None:
            enabled = self._sensor_enabled(sensor)
            if enabled is None:
                return False, ("toolhead sensor %r does not report whether it is enabled, so openACE could "
                               "not restore it afterwards" % name)
            record = {"name": name, "enabled": bool(enabled), "disabled": False}
            self._quieted[head] = record
        short = name.split(" ", 1)[1] if " " in name else name
        try:
            self.gcode.run_script_from_command("SET_FILAMENT_SENSOR SENSOR=%s ENABLE=0" % short)
        except Exception as exc:
            if not record["disabled"]:
                self._quieted.pop(head, None)
            return False, "could not disable %r: %s" % (name, exc)
        record["disabled"] = True
        ok, reason = self._cancel_vendor_runout_pause(head)
        if not ok:
            return False, "disabled %r but %s" % (name, reason)
        return True, ""

    def restore_sensor(self, head):
        """Put `head`'s runout sensor back exactly as the vendor left it; on EVERY exit of an operation.

        Never raises: on a shutdown G-code dispatch is unavailable, so the sensor is left disabled,
        the fact is logged and recorded for status (`sensors.action`), and the ORIGINAL failure stays
        what the operator sees. Returns `(ok, reason)`.
        """
        record = self._quieted.pop(head, None)
        if record is None or not record["disabled"] or not record["enabled"]:
            return True, ""                     # nothing quieted, or the vendor had it disabled anyway
        name = record["name"]
        short = name.split(" ", 1)[1] if " " in name else name
        if self.printer.is_shutdown():
            note = ("sensor %s left disabled by shutdown: after the restart check that it is enabled "
                    "(SET_FILAMENT_SENSOR SENSOR=%s ENABLE=1)" % (name, short))
            logging.warning("openace: %s", note)
            self._sensor_notes[head] = note
            return False, note
        try:
            self.gcode.run_script_from_command("SET_FILAMENT_SENSOR SENSOR=%s ENABLE=1" % short)
        except Exception as exc:
            note = ("sensor %s could not be re-enabled (%s): run SET_FILAMENT_SENSOR SENSOR=%s ENABLE=1"
                    % (name, exc, short))
            logging.warning("openace: %s", note)
            self._sensor_notes[head] = note
            return False, note
        self._sensor_notes.pop(head, None)
        return True, ""

    def sensor_notes(self):
        """`{head: note}` for every runout sensor openACE quieted and could not restore (status)."""
        return dict(self._sensor_notes)

    def subscribe(self, callback):
        self._subs.append(callback)

    # ------------------------------------------------------------------ internals
    def _extruder_name(self, head):
        return self.heads.get(head).extruder

    def min_extrude_temp(self, head):
        """This head's [extruder] min_extrude_temp (Klipper's default when unset)."""
        return self._extruder_settings(head)["min_extrude_temp"]

    def _extruder_settings(self, head):
        """`min_extrude_temp` and `max_extrude_only_distance` of this head's [extruder] section, from
        `configfile` settings, with Klipper's own defaults when the option is not set."""
        section = self._extruder_name(head)
        configfile = self.printer.lookup_object("configfile", None)
        settings = {}
        if configfile is not None:
            try:
                settings = (configfile.get_status(self.reactor.monotonic()) or {}).get("settings", {})
                settings = settings.get(section.lower(), {}) or {}
            except Exception:
                settings = {}
        return {"min_extrude_temp": _number(settings.get("min_extrude_temp"), DEFAULT_MIN_EXTRUDE_TEMP),
                "max_extrude_only_distance": _number(settings.get("max_extrude_only_distance"),
                                                     DEFAULT_MAX_EXTRUDE_ONLY_MM),
                "max_extrude_only_velocity": self._max_extrude_only_velocity(head, settings),
                "max_temp": _number(settings.get("max_temp"), None)}

    def _max_extrude_only_velocity(self, head, settings):
        """mm/s: the [extruder] option, else the extruder object's own value (Klipper stores it as
        `max_e_velocity`), else Klipper's default (max_velocity x 4 nozzle^2 / filament area). None when
        none of these can be read."""
        value = _number(settings.get("max_extrude_only_velocity"), None)
        if value is not None and value > 0:
            return value
        extruder = self.printer.lookup_object(self._extruder_name(head), None)
        value = _number(getattr(extruder, "max_e_velocity", None), None)
        if value is not None and value > 0:
            return value
        configfile = self.printer.lookup_object("configfile", None)
        try:
            printer_settings = ((configfile.get_status(self.reactor.monotonic()) or {}).get("settings", {})
                                .get("printer", {})) if configfile is not None else {}
        except Exception:
            printer_settings = {}
        nozzle = _number(settings.get("nozzle_diameter"), None)
        filament = _number(settings.get("filament_diameter"), None)
        velocity = _number((printer_settings or {}).get("max_velocity"), None)
        if not (nozzle and filament and velocity) or nozzle <= 0 or filament <= 0 or velocity <= 0:
            return None
        return velocity * (4.0 * nozzle ** 2) / (math.pi * (filament / 2.0) ** 2)


    def _load_mm(self, head):
        """The loading distance is an explicit contract of the CONFIGURED purge macro.

        Whatever `purge_macro` names, that `gcode_macro` object must declare a `load_mm` variable: the
        nip-to-nozzle distance it pushes, which preflight bounds and the unload remainder are built on.
        Reading it from a fixed macro regardless of the configured name silently used 100 for a
        `MY_PURGE` that pushes 150. `(value, "")` or `(None, problem naming the macro and variable)`;
        the value must be a finite number in 1..`max_extrude_only_distance`.
        """
        name = self.macros.get("purge") or ""
        if not name:
            return None, "no macro is configured for purge, so load_mm is unknown"
        macro = self.printer.lookup_object("gcode_macro %s" % name, None)
        if macro is None:
            return None, ("purge macro %s is not a registered gcode_macro, so its load_mm is unknown%s"
                          % (name, ": %s" % self.INSTALL_HINT if name in self.OPENACE_MACROS else ""))
        variables = None
        get_status = getattr(macro, "get_status", None)
        if get_status is not None:
            try:
                variables = get_status(self.reactor.monotonic())
            except Exception:
                variables = None
        if not isinstance(variables, dict):
            variables = getattr(macro, "variables", None)
        variables = variables or {}
        if "load_mm" not in variables:
            return None, ("purge macro %s declares no load_mm variable; openACE needs the nip-to-nozzle "
                          "distance it pushes" % name)
        value = variables["load_mm"]
        max_only = self._extruder_settings(head)["max_extrude_only_distance"]
        if not _finite(value) or not 1 <= value <= max_only:
            return None, ("purge macro %s declares load_mm=%r; it must be a finite number of millimetres in "
                          "1..%g (max_extrude_only_distance)" % (name, value, max_only))
        return float(value), ""

    def _current_temp(self, head):
        heater = self._heater(head)
        if heater is None:
            return None
        try:
            return float(heater.get_status(self.reactor.monotonic()).get("temperature", 0.0))
        except Exception:
            return None

    @staticmethod
    def _sensor_enabled(sensor):
        """The sensor's `enabled`, by its two names; None when it reports neither."""
        get_status = getattr(sensor, "get_status", None)
        if get_status is not None:
            try:
                enabled = (get_status(0.0) or {}).get("enabled", None)
            except Exception:
                enabled = None
            if enabled is not None:
                return bool(enabled)
        helper = getattr(sensor, "runout_helper", sensor)
        enabled = getattr(helper, "sensor_enabled", None)
        return None if enabled is None else bool(enabled)

    def _poll(self, eventtime):
        """Heater readiness, plus presence for any head whose sensor could not be chained.

        A head in `event` mode is not sampled here at all: its arrival already reached openACE through
        the Klipper callback, and re-reading it would only add a second, later observation of the same
        transition. Presence sampling runs only while an OPERATION is in flight (R12) -- heating alone
        does not justify watching a filament sensor.
        """
        if eventtime < self._fast_until:
            for head in self._heads():
                if self._sensor_mode.get(head) != "sampled" or not self.fallback_poll_s:
                    continue
                self._note_sensor(head, self._read_sensor(head))
        for head, (target, op_id, _token) in list(self._heat_watch.items()):
            heater = self._heater(head)
            if heater is None:
                continue
            status = heater.get_status(eventtime)
            if abs(float(status.get("temperature", 0.0)) - target) <= self.ready_band_c:
                self._heat_watch.pop(head, None)
                self._emit(EventKind.HEATER_READY, op_id, {"head": head, "target": target})
        if not self._heat_watch and eventtime >= self._fast_until:
            return self.reactor.NEVER                 # nothing in flight: arm nothing (R12)
        step = min(ACTIVE_POLL_S, self.fallback_poll_s) if self.fallback_poll_s else ACTIVE_POLL_S
        return eventtime + step

    def begin_operation(self, seconds):
        """An operation is starting: sample for exactly as long as it may last, and no longer (R12)."""
        self._op_token = object()
        self._fast_until = self.reactor.monotonic() + float(seconds)
        self._arm()

    def end_operation(self):
        """Drop any heat watch this operation armed but never resolved.

        A watch is only ever removed by `_poll` when its head reaches the recorded target
        (heating while parked); an operation that fails or is cancelled before that -- an unreachable
        target, a cooling cancel policy -- leaves it stuck in `_heat_watch` forever, which keeps the
        0.2 s reactor timer armed for the life of the session. Tagging each watch with the token of
        the operation that armed it, and dropping only that operation's watches here, is what tells
        an abandoned watch apart from a heat call in flight for the NEXT operation.
        """
        token, self._op_token = self._op_token, None
        self._fast_until = 0.0
        for head in [h for h, (_t, _o, tok) in self._heat_watch.items() if tok is token]:
            del self._heat_watch[head]
        if not self._heat_watch and self._poll_timer is not None:
            self.reactor.update_timer(self._poll_timer, self.reactor.NEVER)

    def _arm(self):
        if self._poll_timer is not None:
            self.reactor.update_timer(self._poll_timer, self.reactor.monotonic() + ACTIVE_POLL_S)

    def _heads(self):
        return list(self.heads.ids())

    def _index(self, head):
        return self.heads.get(head).physical_index

    def _heater(self, head):
        extruder = self.printer.lookup_object(self.heads.get(head).extruder, None)
        return extruder.get_heater() if extruder is not None else None

    def _read_sensor(self, head):
        """`filament_switch_sensor`'s own answer, by its two names.

        `get_status()["filament_detected"]` is the documented, public one and is what a vendor fork is
        most likely to keep; `runout_helper.filament_present` is the attribute upstream happens to store
        it in. Asking for the published status first means a fork that renamed or dropped the attribute
        still answers, instead of openACE deciding the sensor does not exist.
        """
        name = self.heads.get(head).toolhead_sensor
        if not name:
            return None
        sensor = self.printer.lookup_object(name, None)
        if sensor is None:
            return None
        get_status = getattr(sensor, "get_status", None)
        if get_status is not None:
            try:
                present = (get_status(self.reactor.monotonic()) or {}).get("filament_detected", None)
            except Exception:
                present = None
            if present is not None:
                return bool(present)
        helper = getattr(sensor, "runout_helper", sensor)
        present = getattr(helper, "filament_present", None)
        return None if present is None else bool(present)

    def extruder_position(self, head):
        """The live extruder position (mm) from Klipper's motion report while `head` is the active
        extruder; None otherwise. For log lines only (TIP-02 §6 step 1)."""
        try:
            if self._read_active_head() != head:
                return None
            report = self.printer.lookup_object("motion_report", None)
            if report is None:
                return None
            position = report.get_status(self.reactor.monotonic()).get("live_position")
            value = float(position[3])
            return value if value == value else None
        except Exception:
            return None

    def _read_active_head(self):
        toolhead = self.printer.lookup_object("toolhead", None)
        if toolhead is None:
            return None
        return self.heads.head_for_extruder(toolhead.get_extruder().get_name())

    def _macro_registered(self, name):
        return name in self.gcode.get_status(self.reactor.monotonic()).get("commands", {})

    def _emit(self, kind, op_id, data):
        self._seq += 1
        event = Event(kind, "printer", self._session, self._seq, op_id, data)
        for callback in list(self._subs):
            callback(event)
        logging.debug("openace: printer event %s %s", kind, data)



def _gnum(value):
    """A G-code number: no trailing zeros, no exponent."""
    text = ("%.4f" % float(value)).rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _finite(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value))


def _number(value, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default
