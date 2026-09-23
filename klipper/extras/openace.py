"""openACE Klipper extra: binds the pure-Python openace core into klippy (spec sections 2-4).

This file is the only place that touches Klipper objects. Everything it decides is decided by a pure
function in openace/binding/ or openace/model/; this module translates, registers and marshals threads.
"""
import importlib
import importlib.util
import logging
import re
from types import SimpleNamespace
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", ".."))
if os.path.isdir(os.path.join(_ROOT, "openace")) and _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

core = importlib.import_module("openace")
if getattr(core, "__file__", "").replace("\\", "/").endswith("extras/openace.py"):
    raise ImportError("openace core package not found on sys.path; run install/install.sh")

from openace.binding.commands import CORRUPT_STATE, NO_PERSISTENCE, Editor, EditError, resolve_lane_key  # noqa: E402
from openace.binding.config_model import ConfigError, build_topology, parse_config, parse_paths, parse_unload_modes   # noqa: E402
from openace.binding.target import FILAMENT_ROLES, resolve_target                    # noqa: E402
from openace.binding.refusal import RAISE, UNWIND, UNWIND_UNPROTECTED, decide                  # noqa: E402
from openace.interfaces.faults import (OpenACEFault, FILAMENT_ABSENT, MOTION_UNRESOLVED,        # noqa: E402
                                       UNIT_COMMUNICATION, RETRY_AFTER_FIX, RETRY_AFTER_RECOVERY,
                                       STRICTNESS as _STRICTER)
from openace.interfaces.types import EventKind                                        # noqa: E402
from openace.binding.ownership import (ORIGIN_OPENACE, ORIGIN_OTHER, decide_command_registration,  # noqa: E402
                                       ORIGIN_VENDOR, Ownership, VendorMacro,
                                       decide_ownership)
from openace.binding.start_parsers import SlicerExpectations                          # noqa: E402
from openace.binding.state_store import StateStore                                   # noqa: E402
from openace.binding.status import build_status                                      # noqa: E402
from openace.drivers.ace2 import Ace2Config                                          # noqa: E402
from openace.interfaces.printer import missing_printer_methods                      # noqa: E402
from openace.model.maps import resolve                                               # noqa: E402
from openace.model.topology import Destination                                       # noqa: E402

STATE_KEY = "openace_state"
MAIN_KEYS = ("printer_adapter", "max_virtual_tools", "own_tool_commands", "stock_temp_policy",
             "temp_tolerance", "inventory_publication", "moonraker_url", "ready_band_c", "standby_temp",
             "job_poll_interval", "sensor_fallback_hz", "allow_unsupported_adapter",
             "shutdown_stop_deadline", "change_tool_macro", "park_macro", "unload_prep_macro",
             "purge_macro", "wipe_macro", "mount_hall", "mount_hall_band", "feed_retry_mm",
             "adaptive_timeout_s", "adaptive_probe_s", "adaptive_attempts", "adaptive_corrections",
             "adaptive_backoff_mm", "adaptive_clearance_mm", "adaptive_travel_mm",
             "hub_spring_mm", "preclear_mm", "retract_mm", "assisted_reverse_step_mm", "fast_load_speed",
             "fast_load_fraction", "feed_to_sensor_mm")
UNBOUND_RETRY_S = 10.0   # how often a unit that was absent at start is looked for
HEAD_KEYS = ("extruder", "feed", "toolhead_sensor", "nozzle", "dock_sensor", "capture_mm",
             "capture_step_mm", "extruder_index")
UNIT_KEYS = ("generation", "usb_serial", "usb_path", "slots", "assist_mode",
             "stop_survives_disconnect", "feed_speed", "retract_speed", "max_feed_mm")


def _load_sibling(name):
    """Load a sibling `klipper/extras/*.py` by path.

    The same mechanism the adapter has always used, for the same reason: inside klippy these files live
    in the vendor's `extras/` package, while the test harness execs `openace.py` standalone, and a plain
    `from extras import ...` works in only one of those two worlds.
    """
    path = os.path.join(_HERE, "%s.py" % name)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _discover_adapters():
    """Printer targets are the sibling `openace_adapter_<name>.py` files, found WITHOUT importing them
   : a name that has no file is a config error naming the file; a file that fails
    to load is that adapter's own error, reported when it is loaded."""
    names = set()
    for entry in os.listdir(_HERE):
        if entry.startswith("openace_adapter_") and entry.endswith(".py"):
            names.add(entry[len("openace_adapter_"):-3])
    return names


def _load_adapter(name):
    return _load_sibling("openace_adapter_%s" % name).load_adapter()


# Loaded ONCE, at import: the device runtime is shared machinery rather than per-instance state, and a
# single module object is also what lets a test patch it (`mod.runtime.UnitRuntime.open`) the way it
# would patch any other module.
runtime = _load_sibling("openace_runtime")


class _MacroFacade:
    """What a front end sees for a Python-registered openACE command (see _publish_macro_facade)."""
    def __init__(self, name, desc):
        self.alias, self.cmd_desc, self.variables = name, desc, {}

    def get_status(self, eventtime):
        return dict(self.variables)


class OpenACE:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object("gcode")
        main = {k: config.get(k) for k in MAIN_KEYS if config.get(k, None) is not None}
        heads = {}
        for sec in config.get_prefix_sections("openace_head "):
            hid = sec.get_name().split(" ", 1)[1]
            heads[hid] = {k: sec.get(k) for k in HEAD_KEYS if sec.get(k, None) is not None}
        units = {}
        for sec in config.get_prefix_sections("openace_unit "):
            uid = sec.get_name().split(" ", 1)[1]
            units[uid] = {k: sec.get(k) for k in UNIT_KEYS if sec.get(k, None) is not None}
        try:
            self.config, head_cfgs, unit_cfgs = parse_config(main, heads, units, adapters=_discover_adapters())
            paths = {}
            for sec in config.get_prefix_sections("openace_path "):
                source = sec.get_name().split(" ", 1)[1]
                if source in paths:
                    raise ConfigError("duplicate source path %s" % source)
                paths[source] = {"path_clear_mm": sec.get("path_clear_mm"),
                                 "unload_mode": sec.get("unload_mode", "pairs")}
            self.path_clear_mm = parse_paths(paths, {u.id: u for u in unit_cfgs})
            self.unload_modes = parse_unload_modes(paths, {u.id: u for u in unit_cfgs})
        except ConfigError as e:
            raise config.error("openace: %s" % e)
        # Retired options are now REFUSED rather than warned about. openACE has never been released, so
        # there is no installed base whose config has to keep loading; a stale option silently ignored is
        # worse than one that says plainly it no longer exists (phase 2, 2026-09-23).
        for retired, why in (("motion_enabled", "motion is gated by the print lifecycle"),
                             ("verified_actions", "usability is decided by live checks")):
            if config.get(retired, None) is not None:
                raise config.error("openace: [openace] %s no longer exists (%s); remove it" % (retired, why))
        self.adapter = _load_adapter(self.config.printer_adapter)
        # D3: a target may declare itself unsupported. Refusing HERE, by name and with the reason, beats
        # letting an operator configure it and meet a missing-capability refusal mid-print.
        if not getattr(self.adapter, "SUPPORTED", True):
            # The override exists for the people BUILDING that target, who need the recognition layer to
            # load while the motion layer does not yet exist. It is deliberately verbose and off by
            # default: nobody should reach an unsupported printer by accident, only on purpose.
            if not config.getboolean("allow_unsupported_adapter", False):
                raise config.error(
                    "openace: printer_adapter '%s' is NOT SUPPORTED in this release: %s. Set "
                    "allow_unsupported_adapter: true to load it anyway for development."
                    % (self.config.printer_adapter,
                       getattr(self.adapter, "UNSUPPORTED_REASON", "no reason given")))
            logging.warning("openace: loading UNSUPPORTED printer_adapter '%s' because "
                            "allow_unsupported_adapter is set: %s", self.config.printer_adapter,
                            getattr(self.adapter, "UNSUPPORTED_REASON", ""))
        # The target layer's defaults meet the operator's config ONCE, here, before any consumer
        # (`_dock_sensors`, `make_printer`); an explicit option always wins.
        try:
            self.target = resolve_target(self.config, self.adapter.target_defaults())
        except ConfigError as e:
            raise config.error("openace: %s" % e)
        # The target may refuse head declarations its own primitives cannot honour (batch C: a declared
        # extruder_index the ZR-Ultra heater primitive would route elsewhere).
        head_problems = getattr(self.adapter, "head_problems", None)
        problems = list(head_problems(head_cfgs)) if head_problems is not None else []
        if problems:
            raise config.error("openace: %s" % "; ".join(problems))
        # Behaviour lives in three collaborators; all of the state they touch stays on this object, so
        # every name the rest of the extra and the tests use keeps resolving here.
        self.runtime = runtime
        self.units = {}                  # unit id -> UnitRuntime
        self.coordinator = None
        self.routing = None              # the ONE binding->coordinator seam (R1)
        self.printer_actions = None      # the Printer implementation, once units are up
        self.bridge = None               # the reactor bridge, kept so OPENACE_RECOVER can pump (D1)
        self.lifecycle = _load_sibling("openace_lifecycle").Lifecycle(self)
        self.heater = _load_sibling("openace_heater").HeaterRouting(self)
        self.publication = _load_sibling("openace_publication").Publication(self)
        # Kept so OPENACE_RESET_STATE can rebuild exactly what the config file declares.
        self._head_cfgs, self._unit_cfgs = head_cfgs, unit_cfgs
        self.store = StateStore(build_topology(head_cfgs, unit_cfgs), self.config.max_virtual_tools)
        self.editor = Editor(self.store, busy_heads=self._busy_heads, job_active=self._job_active,
                             persist=self._persist_candidate, read_only_reason=None)
        self.ownership = Ownership(False, "not decided until klippy:ready")
        self.session_id = 0
        self.state_revision = 0
        self.last_error = None
        self.persistence = "unknown"
        # Whether the last observed unit identity reached the disk: saved | unsaved | failed | none.
        self.identity_persistence = "none"
        # unit -> {op_id: written | failed | timed out}. Delivery, never confirmation (R39).
        self.shutdown_stop_delivery = {}
        self.inventory_publication = "off" if self.config.inventory_publication == "off" else "pending"
        # phase 3 seam: nothing in phase 2 assigns this (no motion, so no long-running operation exists
        # to guard). The OPENACE_RESET_STATE refusal below that reads it is real; it just cannot fire yet.
        self.operation = None
        self.drivers_loaded = False
        self.printer_refusal = ""          # why the printer target was refused at start-up (A4), for status
        # The vendor start-macro boundary (2026-09-22): while a wrapped start macro runs, a refused
        # in-print selection raises SelectionInterrupted instead of pausing in place, so the macro's
        # remaining moves (heat, purge) never run; the wrapper records the interruption and pauses.
        self._start_boundary = None        # {"name", "raw", "job"} while inside a wrapped start macro
        self._interrupted_start = None     # {"macro", "raw", "job", "tool", "reason"} until RESUME replays it
        self.SelectionInterrupted = type("SelectionInterrupted", (self.printer.command_error,),
                                         {"__doc__": "A refused selection inside a vendor start macro"})
        self.heater_routing = "unavailable"
        self.heater_routing_reason = "not decided until klippy:ready"
        self.heater_primitive = None
        self.expectations = SlicerExpectations(self.config.max_virtual_tools)
        self._current_tool = None
        self._pending_temp = {}
        self._job_map = None
        self._job_depth = 0
        self._start_in_progress = False
        self._staged = None
        self.job_active = False
        self._job_established = True
        self.declined_commands = {}
        self.job = self._default_job()
        self._openace_registered = set()
        self.publisher = None
        self._publisher_generation = 0
        self._requested_revision = 0
        self._publish_seq = 0             # monotonic publication sequence (runtime rows change without a config revision)
        self._poll_timer = None          # owned by the print lifecycle
        # C3 (2026-09-23): a timer update cannot stop a callback that is ALREADY RUNNING -- Klipper's
        # reactor ignores update_timer for the running timer, and the callback's return value re-arms it
        # afterwards. Disarming therefore needs a flag the callback itself honours, checked after every
        # yield inside it, not just a NEVER on the timer.
        self._poll_stopped = True
        # C2 (2026-09-23): job teardown yields (assist-off waits on the unit), and everything it clears
        # is shared. The token blocks a new activation for the duration, so cleanup cannot resume into a
        # job someone else started; the generation is the belt-and-braces recheck across the same yield.
        self._job_closing = None
        self._job_generation = 0
        # C4 (2026-09-23): a fault arriving in an ASYNC callback cannot raise -- it would unwind whatever
        # greenlet happens to be running, not the macro that needs stopping. It is latched here instead,
        # correlated to the job generation and unit session it belongs to, and consumed at the next
        # SYNCHRONOUS checkpoint before anything physical happens.
        self._pending_fault = None
        self._retry_timer = None         # owned by publication
        self._register_commands()
        self.printer.register_event_handler("klippy:ready", self._on_ready)
        self.printer.register_event_handler("klippy:disconnect", self._on_disconnect)
        self.printer.register_event_handler("klippy:shutdown", self._on_shutdown)

    # ----------------------------------------------------------------- lifecycle
    def _check_head_extruders_exist(self):
        """A configured head whose extruder object does not exist builds a topology entry that never
        matches `_active_head()` but still accepts tool assignments -- the first symptom would otherwise
        surface much later as an upstream 'Extruder not configured' from inside heater routing, long
        after an operator has mapped tools to the head. Refuse at klippy:ready instead, before ownership
        is decided, naming every offending head so the fix is obvious."""
        missing = sorted(h.id for h in self.store.topology.heads.values()
                         if self.printer.lookup_object(h.extruder, None) is None)
        if missing:
            raise self.printer.config_error(
                "openace: [openace_head %s] names an extruder that is not configured"
                % ", ".join(missing))

    def _on_ready(self):
        self.session_id = int(self.reactor.monotonic())
        self._check_head_extruders_exist()
        sv = self.printer.lookup_object("save_variables", None)
        if sv is None:
            self.editor.read_only_reason = NO_PERSISTENCE
            self.persistence = "unconfigured"
            self.last_error = NO_PERSISTENCE
            logging.warning("openace: %s", NO_PERSISTENCE)
        else:
            for w in self.store.load_document(sv.allVariables.get(STATE_KEY)):
                logging.warning("openace: %s", w)
                self.last_error = w
            if self.store.document_status == "corrupt":
                self.persistence = "corrupt"
                self.editor.read_only_reason = CORRUPT_STATE
            elif self.store.document_status == "incompatible":
                self.persistence = "incompatible"
                # `load_document`'s own warning already names the offending tools and both remedies
                # (raise max_virtual_tools, or OPENACE_RESET_STATE FORCE=1); reuse it verbatim rather than
                # a generic constant that could not know which tools were involved.
                self.editor.read_only_reason = self.last_error
            else:
                self.persistence = "ok"
        # Every loaded-record change reaches the disk from here on (the document load above must not
        # write back what it just read). Live 2026-09-20: without this, only a learned path or a config
        # edit ever wrote the loaded registry, and a restart recovered a stale filament as loaded.
        self.store.loaded.on_change = self._persist_loaded
        self._clear_job("klippy:ready")
        self._decide_ownership()
        self._register_afc_lane_commands()
        self._install_heater_wrappers()
        self._install_lifecycle_hooks()
        self._install_start_macro_boundaries()
        self._warn_about_unprotected_macros()   # before anyone prints, not mid-job
        self._publish_macro_settings()       # from here on, a facade registered later writes its own entry
        self._start_publication()
        self._publish()
        self._start_units()
        self._register_abort_endpoint()

    def _on_disconnect(self):
        self._shut_down_background("klippy:disconnect")

    def _on_shutdown(self):
        self._shut_down_background("klippy:shutdown")

    def _on_shutdown_abort(self, reason):
        """A shutdown must not leave a tool change believing it is still running (R28-amended).

        The ACE stop goes out through the transport's RESERVED stop path, never through G-code dispatch:
        the G-code machinery is exactly what a shutdown has just taken away. Confirmation needs a status
        sample, which a shutdown does not leave time for, so the stop is recorded as uncertain and
        recovery is required afterwards.
        """
        if self.coordinator is not None:
            self.coordinator.request_abort(reason)
            self.coordinator.stop_buffers(reason, uncertain=True)
            for op, head in list(self.coordinator._head_for_op.items()):
                self.store.loaded.mark_unknown(head)
                for uid, _slot in self.coordinator._op_slots.get(op, []):
                    self.coordinator._unresolved.setdefault(op, set()).add(uid)
                    self.coordinator.stop_pending[uid] = True
        issued = []
        for unit_id, unit in sorted(self.units.items()):
            driver = unit.driver
            if driver is None or not driver.snapshot().connected:
                continue
            for slot in range(driver.capabilities().slots):
                # The common safety stop also disarms either assist direction. Unlike ordinary
                # assist-off it may supersede a pending stop: shutdown must always send immediately.
                result = driver.stop(slot, "%s:shutdown_stop:%d" % (unit_id, slot))
                issued.append((unit_id, slot, unit.session, result))
            if self.coordinator is not None:
                self.coordinator.stop_pending[unit_id] = True
            self._mark_unit_heads_unknown(unit_id)
        self._await_shutdown_delivery(issued, reason)

    def _await_shutdown_delivery(self, issued, reason):
        """Give the stops a BOUNDED chance to reach the wire, then close (R39).

        Waiting happens in reactor steps, never a sleep or a join: this runs on the reactor thread, and
        blocking it would stop the very timers and callbacks the writer's progress is reported through.
        Each stop ends in exactly one of three delivery states -- written, failed, timed out -- and
        **written is not confirmation**: it says the bytes were handed to the port. Whether the unit
        acted on them needs a post-barrier status sample, which a shutdown almost never leaves time
        for, so every affected unit keeps `stop_pending` and needs OPENACE_RECOVER.
        """
        deadline = self.reactor.monotonic() + self.config.shutdown_stop_deadline
        driver_of = dict((unit_id, dict(unit.driver.stop_request_ids))
                         for unit_id, unit in self.units.items() if unit.driver is not None)
        # A normal callback can retire a request before this shutdown reporter inspects it.
        # Stable diagnostic handles survive that retirement, so delivered stops stay "written".
        for unit_id, slot, _session, result in issued:
            driver = self.units[unit_id].driver
            detail = getattr(driver, "stop_delivery_diagnostics", lambda s, o: {})(slot, result.op_id)
            if detail.get("immediate_handle") is not None:
                driver_of.setdefault(unit_id, {})[result.op_id] = detail["immediate_handle"]
        outstanding = [entry for entry in issued if entry[3].ok]
        for unit_id, _slot, _session, result in issued:
            if not result.ok:
                self.shutdown_stop_delivery.setdefault(unit_id, {})[result.op_id] = "failed"
        def settled(entry):
            """The transport's terminal word on one stop, or None while it is still in flight."""
            unit_id, _slot, session, result = entry
            handle = driver_of.get(unit_id, {}).get(result.op_id)
            state = (session.delivery_state(handle)
                     if session is not None and handle is not None else "unknown")
            return state if state in ("written", "failed") else None

        followups = {}
        def service_followups():
            waiting = False
            for unit_id, slot, session, result in issued:
                driver = self.units[unit_id].driver
                if not result.ok or not getattr(driver, "delayed_stop_guard", False):
                    continue
                # Only reactor-side work, never G-code or a blocking serial write.
                if self.reactor.monotonic() < deadline:
                    driver.service_stops()
                guard = driver._guards.get(slot)
                key = (unit_id, result.op_id + ":followup")
                detail = getattr(driver, "stop_delivery_diagnostics", lambda s, o: {})(slot, result.op_id)
                current = detail.get("followup_handle", driver.stop_request_ids.get(result.op_id))
                original = driver_of.get(unit_id, {}).get(result.op_id)
                if current is not None and current != original:
                    followups[key] = (session, current)
                elif guard is not None and not guard.followup:
                    waiting = True
            for key, (session, handle) in followups.items():
                state = session.delivery_state(handle)
                if state in ("written", "failed"):
                    self.shutdown_stop_delivery.setdefault(key[0], {})[key[1]] = state
                else:
                    waiting = True
            return waiting

        followup_waiting = service_followups()
        while (outstanding or followup_waiting) and self.reactor.monotonic() < deadline:
            still = []
            for entry in outstanding:
                state = settled(entry)
                if state is None:
                    still.append(entry)
                else:
                    self.shutdown_stop_delivery.setdefault(entry[0], {})[entry[3].op_id] = state

            outstanding = still
            followup_waiting = service_followups()
            if outstanding or followup_waiting:
                self.reactor.pause(min(deadline, self.reactor.monotonic() + 0.02))
        # `timed out` is the LAST answer, never a shortcut past one the transport has already given
        # (R51). A stop whose write failed is reported failed even when the bound expired in the same
        # breath -- and even when the deadline left no time for a single pass through the loop.
        for entry in outstanding:
            self.shutdown_stop_delivery.setdefault(entry[0], {})[entry[3].op_id] = (
                settled(entry) or "timed out")
        # Follow-up scheduling never extends shutdown's original wall-clock budget. If setup or
        # delivery outlives it, the immediate stop may be written while the follow-up is timed out.
        for unit_id, slot, session, result in issued:
            driver = self.units[unit_id].driver
            if result.ok and getattr(driver, "delayed_stop_guard", False):
                key = (unit_id, result.op_id + ":followup")
                detail = getattr(driver, "stop_delivery_diagnostics", lambda s, o: {})(slot, result.op_id)
                handle = detail.get("followup_handle")
                data = (session, handle) if handle is not None else followups.get(key)
                state = data[0].delivery_state(data[1]) if data else "unknown"
                if state not in ("written", "failed"):
                    logging.warning("openace: %s: %s:%s follow-up delivery incomplete inside %.3fs "
                                    "shutdown budget: %s; this is not stopped evidence",
                                    reason, unit_id, slot, self.config.shutdown_stop_deadline, detail)
                self.shutdown_stop_delivery.setdefault(unit_id, {})[key[1]] = (
                    state if state in ("written", "failed") else "timed out")
        for unit_id in sorted(self.shutdown_stop_delivery):
            states = self.shutdown_stop_delivery[unit_id]
            logging.warning("openace: %s: shutdown stops for %s: %s. Delivery is not confirmation: "
                            "run OPENACE_RECOVER before printing.", reason, unit_id,
                            ", ".join("%s=%s" % (op, state) for op, state in sorted(states.items())))
        if self.coordinator is not None and self.shutdown_stop_delivery:
            self.coordinator.last_error = (
                "%s: openACE issued stops to %s and could not confirm them; run OPENACE_RECOVER before "
                "printing" % (reason, ", ".join(sorted(self.shutdown_stop_delivery))))

    def _shut_down_background(self, reason):
        """Each timer is disarmed through its own owner: publication must never silence the lifecycle poll."""
        self._on_shutdown_abort(reason)
        self._stop_publication(reason)
        self._stop_lifecycle_poll(reason)
        timer = getattr(self, "_hotplug_timer", None)
        if timer is not None:
            self.reactor.update_timer(timer, self.reactor.NEVER)   # a deliberate close is not reopened
        self._stop_units(reason)

    def head_nozzle(self, head_id):
        """Nozzle diameter for a head. It is configuration, not topology, so it is read from the
        parsed `[openace_head]` sections the extra keeps for exactly this kind of lookup."""
        for cfg in self._head_cfgs:
            if cfg.id == head_id:
                return cfg.nozzle
        return 0.4

    # ----------------------------------------------------------------- device runtime (phase 3)
    def _start_units(self):
        """Compose the device runtime at klippy:ready: drivers by generation, one coordinator, one
        routing seam (R1). Failure here never stops openACE loading -- status reports it and every
        routed command refuses by name."""
        bridge = self.bridge = self.runtime.ReactorBridge(self.reactor)
        clock = self.runtime.ReactorClock(self.reactor)
        self.printer_actions = self.adapter.make_printer(
            self, ready_band_c=self.config.ready_band_c,
            dock_sensors=self._dock_sensors(), fallback_poll_hz=self.config.sensor_fallback_hz,
            macros=dict(self.target.macros),
            mount_hall=self.target.mount_hall, mount_hall_band=self.target.mount_hall_band,
            capture_mm=self._capture_mm(), capture_step_mm=self._capture_step_mm(),
            abort_check=lambda: (self.coordinator.abort_requested if self.coordinator else ""))
        if self.printer_actions is None:
            logging.info("openace: the %s adapter has no motion implementation in this phase; "
                         "devices are not started", self.config.printer_adapter)
            return
        # The motion-target contract is checked BEFORE any hook, timer or port:
        # a target that lacks a required method is refused by name here, never discovered as an
        # AttributeError in the middle of a change.
        missing = missing_printer_methods(self.printer_actions)
        if missing:
            self.printer_refusal = ("the %s printer target lacks required methods: %s; devices are not started"
                                    % (self.config.printer_adapter, ", ".join(missing)))
            logging.error("openace: %s", self.printer_refusal)
            self.printer_actions = None
            return
        self.printer_actions.start()
        # BIND EVERY UNIT FIRST, then open (R33). Opening as we go would put a port in use before the
        # conflict that makes its binding meaningless has been noticed, and the operator would be left
        # with one unit working and one refused rather than a clear "these two collide".
        claimed = {}
        for unit_id, unit in sorted(self.store.topology.units.items()):
            runtime = self.runtime.UnitRuntime(unit, bridge,
                                               driver_config=self._driver_config(unit),
                                               identity_for_slot=lambda slot, uid=unit_id:
                                                   self.store.identities.get("%s:%d" % (uid, slot)),
                                               record=self.runtime.IdentityRecord.from_document(
                                                   self.store.unit_identity(unit_id)))
            self.units[unit_id] = runtime
            try:
                candidate = runtime.bind(claimed=claimed)
            except Exception as exc:
                runtime.status, runtime.error = "unbound", str(exc)
                logging.warning("openace: unit %s: %s", unit_id, exc)
                continue
            claimed[candidate.device] = unit_id
        for device, owner in sorted(claimed.items()):
            rivals = [uid for uid, rt in sorted(self.units.items())
                      if rt.candidate is not None and rt.candidate.device == device]
            if len(rivals) > 1:
                for unit_id in rivals:                 # BOTH refused: choosing one would be a guess
                    self.units[unit_id].status = "unbound"
                    self.units[unit_id].error = (
                        "units %s resolve to the same endpoint %s; openACE refuses all of them rather "
                        "than choosing one" % (", ".join(rivals), device))
                    logging.warning("openace: %s", self.units[unit_id].error)
        drivers = {}
        for unit_id, runtime in sorted(self.units.items()):
            if runtime.status == "unbound":
                continue
            # Reuse the SAME resolution just bound above (M5): re-running bind() here would be a second,
            # unconsulted discovery pass that does not see `claimed`.
            runtime.open(lambda ok, reason, uid=unit_id: self._unit_ready(uid, ok, reason),
                        candidate=runtime.candidate)
            drivers[unit_id] = runtime.driver
        if drivers:
            self.coordinator = self.runtime.build_coordinator(self, self.printer_actions, drivers,
                                                              clock, bridge)
            self.routing = self.runtime.RoutingAdapter(self, self.coordinator)
            self.drivers_loaded = True
        self._runtime_clock, self._runtime_bridge = clock, bridge
        # Operator (2026-09-20): a unit absent at start (ACE unplugged, USB hub reset) must bind when
        # it appears, and a unit that lost its link mid-print must come back on its own once its
        # port is present again -- without a Klipper restart or an operator command. Both are polled
        # here by sysfs presence; the timer runs for the life of the process (cheap: one stat per
        # unit that is not ready).
        self._hotplug_timer = self.reactor.register_timer(self._retry_unbound_units,
                                                          self.reactor.monotonic() + UNBOUND_RETRY_S)

    def _retry_unbound_units(self, eventtime):
        """Bind and open a unit that was absent at start, once its device appears. Rebinds against the
        endpoints already claimed, exactly as the first pass did; a coordinator is built if none exists
        yet, otherwise the new driver is added to it. Never raises out of the reactor."""
        if self.printer.is_shutdown():
            return eventtime + UNBOUND_RETRY_S
        try:
            return self._retry_unbound_units_once(eventtime)
        except Exception:
            logging.exception("openace: unit retry tick failed")
            return eventtime + UNBOUND_RETRY_S

    def _retry_unbound_units_once(self, eventtime):
        pending = False
        # Resolve EVERY unbound candidate against the endpoints already owned -- bound, opening or
        # ready -- before opening any of them, exactly as the first pass did (Codex review
        # 2026-09-20: two runtimes must never open the same endpoint while identification is pending).
        claimed = {rt.candidate.device: uid for uid, rt in self.units.items()
                   if rt.status != "unbound" and rt.candidate is not None}
        resolved = {}
        for unit_id, runtime in sorted(self.units.items()):
            if runtime.status != "unbound":
                continue
            try:
                candidate = runtime.bind(claimed=claimed)
            except Exception as exc:
                runtime.error = str(exc)
                pending = True
                continue
            if candidate is None or candidate.device in claimed:
                pending = True
                continue
            claimed[candidate.device] = unit_id
            resolved[unit_id] = candidate
        # A binding refused for a collision still records its candidate (M6): the rival scan must
        # see it, or the first claimant would open while the second is merely refused (Codex third
        # pass 2026-09-20: the contract is "refuse both").
        contenders = {}
        for uid, rt in self.units.items():
            if rt.status == "unbound" and rt.candidate is not None:
                contenders.setdefault(rt.candidate.device, []).append(uid)
        for unit_id, candidate in sorted(resolved.items()):
            runtime = self.units[unit_id]
            rivals = sorted(set(contenders.get(candidate.device, [])) | {uid for uid, c in resolved.items()
                                                                          if c.device == candidate.device})
            if len(rivals) > 1:
                runtime.error = ("units %s resolve to the same endpoint %s; openACE refuses all of them rather "
                                 "than choosing one" % (", ".join(sorted(rivals)), candidate.device))
                pending = True
                continue
            logging.info("openace: unit %s appeared at %s; binding it now", unit_id, candidate.device)
            runtime.status = "opening"      # owns the endpoint from now on; a later tick skips it
            runtime.open(lambda ok, reason, uid=unit_id: self._unit_ready(uid, ok, reason),
                         candidate=candidate)
            if runtime.driver is None:
                pending = True
                continue
            if self.coordinator is None:
                self.coordinator = self.runtime.build_coordinator(
                    self, self.printer_actions, {unit_id: runtime.driver}, self._runtime_clock, self._runtime_bridge)
                self.routing = self.runtime.RoutingAdapter(self, self.coordinator)
                self.drivers_loaded = True
            else:
                self.coordinator.replace_unit(unit_id, runtime.driver)
            self.state_revision += 1
            self._publish()
        self._auto_reconnect()
        return eventtime + UNBOUND_RETRY_S

    def _auto_reconnect(self):
        """Reopen every unit whose link is gone while its port is present again (operator,
        2026-09-20: an ACE that drops mid-print must recover by itself once it is back). Uses the same
        controlled reopen OPENACE_RECOVER uses; nothing is fed, and heads are reconciled by the
        RESUME wrapper or OPENACE_RECOVER afterwards."""
        if self.coordinator is None or self.operation is not None:
            return
        targets = [uid for uid, rt in sorted(self.units.items())
                   if rt.driver is not None and rt.status not in ("unbound", "opening")
                   and not rt.driver.snapshot().connected and rt.port_present() and not rt.may_reopen()]
        if not targets:
            return
        claimed = dict((rt.candidate.device, uid) for uid, rt in sorted(self.units.items())
                       if rt.driver is not None and rt.driver.snapshot().connected and rt.candidate is not None)
        for uid in targets:
            runtime = self.units[uid]
            if getattr(runtime, "_auto_reopen_pending", False):
                continue
            logging.info("openace: unit %s's port is back; reopening it", uid)
            runtime._auto_reopen_pending = True
            def done(ok, reason, uid=uid, rt=runtime):
                rt._auto_reopen_pending = False
                if ok:
                    logging.info("openace: unit %s reopened and re-identified (%s)", uid, rt.record.describe())
                else:
                    logging.warning("openace: unit %s could not be reopened: %s", uid, reason)
                self._unit_ready(uid, ok, reason)
            # Asynchronous on purpose: a reactor timer must never pump and wait (the command path's
            # _reconnect_units does that for the operator's synchronous report).
            try:
                if not runtime.reopen(done, claimed=claimed):
                    runtime._auto_reopen_pending = False
            except Exception as exc:
                runtime._auto_reopen_pending = False
                logging.warning("openace: unit %s reopen raised: %s", uid, exc)


    def _unit_ready(self, unit_id, ok, reason):
        """Record what the connection evidenced. Persisted the way every other edit is (R33).

        A failed write must not leave openACE believing it remembered an identity it did not: the
        in-memory record is rolled back and the failure is reported, so the next restart compares
        against the last identity that actually reached the disk.

        A reopen also builds a NEW driver (`UnitRuntime.open`), so the coordinator is re-pointed at it
        FIRST (C1). Skipping that would leave the coordinator talking to the old, closed driver after
        an `OPENACE_UNIT_ACCEPT`: every motion call through the unit refused, no event from the live
        driver ever reaching the scheduler, and status reporting the unit ready throughout. It is done
        for a failed open too, because the current driver is the honest one to refuse from.
        """
        runtime = self.units.get(unit_id)
        if self.coordinator is not None and runtime is not None and runtime.driver is not None:
            self.coordinator.replace_unit(unit_id, runtime.driver)
        if runtime is not None and runtime.driver is not None:
            self._watch_unit_for_publication(runtime.driver)
            # The driver's first samples (and their presence events) can precede this subscription, so
            # publish once now from the connected snapshot (live 2026-09-22: every `present` stayed None
            # after boot until some config edit happened to republish).
            self._publish()
        if not ok:
            self.last_error = "unit %s: %s" % (unit_id, reason)
            return
        observed = self.units[unit_id].record.to_document()
        if self.store.unit_identity(unit_id) == observed:
            return
        self._remember_identity(unit_id, observed)

    def _remember_identity(self, unit_id, observed):
        """Record an observed identity, through the SAME guard every other write passes (R40).

        `persistence` is `corrupt`, `incompatible` or `unconfigured` exactly when openACE must not write:
        the stored document is evidence the operator has not dealt with yet, and overwriting it with a
        document built from defaults would destroy it. The observation is kept in memory for this
        session, status says the identity is unsaved and why, and nothing is written.
        """
        # Two signals, because either one alone can be true: the Editor's refusal reason, and the
        # persistence state itself. `ok` is the only state in which openACE may write.
        blocked = self.editor.read_only_reason
        if not blocked and self.persistence != "ok":
            blocked = "persistence is %s" % self.persistence
        previous = self.store.unit_identity(unit_id)
        self.store.remember_unit_identity(unit_id, observed)
        if blocked:
            self.identity_persistence = "unsaved"
            self.last_error = ("openace: unit %s's identity is known for this session but not saved: %s"
                               % (unit_id, blocked))
            logging.warning("%s", self.last_error)
            return False
        try:
            self._persist_candidate(self.store.to_literal(), self.store.config_revision)
        except Exception as e:
            self.store.remember_unit_identity(unit_id, previous)
            self.identity_persistence = "failed"
            self.last_error = ("openace: could not record unit %s's identity: %s. It will be compared "
                               "against the last identity that was saved." % (unit_id, e))
            logging.warning("%s", self.last_error)
            return False
        self.identity_persistence = "saved"
        return True

    def _mark_unit_heads_unknown(self, unit_id):
        """Every head this unit can feed loses its loaded state, not only the heads loaded FROM it.

        "empty" is an observation about a unit's slots. When the unit is replaced, or was moving when
        the printer shut down, that observation is about a situation that no longer exists.
        """
        for (unit, _slot), head in sorted(self.store.topology.wiring.items()):
            if unit == unit_id:
                self.store.loaded.mark_unknown(head)
        self.store.loaded.mark_unit_unknown(unit_id)

    def _driver_config(self, unit):
        cfg = self._unit_cfg(unit.id)
        return Ace2Config(slots=unit.slots, assist_mode=cfg.assist_mode,
                          stop_survives_disconnect=cfg.stop_survives_disconnect,
                          feed_speed=cfg.feed_speed, retract_speed=cfg.retract_speed,
                          max_feed_mm=cfg.max_feed_mm)

    def _unit_cfg(self, unit_id):
        for cfg in self._unit_cfgs:
            if cfg.id == unit_id:
                return cfg
        raise KeyError(unit_id)

    def _dock_sensors(self):
        """Every head's dock sensor: the explicit `dock_sensor:` when one is configured, else the
        adapter's own default for that head (`filament_switch_sensor docked<n>` on the ZR-Ultra, D3).
        Before this, `dock_sensor_default` was defined and never called, so a stock install had no dock
        sensor at all and every selection was refused for want of mount evidence."""
        default = self.target.dock_sensor
        sensors = {}
        for cfg in self._head_cfgs:
            name = cfg.dock_sensor
            if not name and default is not None:
                name = default(self.store.topology.heads[cfg.id].extruder_index)
            if name:
                sensors[cfg.id] = name
        return sensors

    def _capture_mm(self):
        """Per-head `[openace_head] capture_mm` (inlet switch to gear nip, D6): the capture distance
        for a load and the adapter's unload arithmetic. 0 = unset, refused by name."""
        return dict((cfg.id, cfg.capture_mm) for cfg in self._head_cfgs)

    def _capture_step_mm(self):
        """Per-head `[openace_head] capture_step_mm` (D6), already validated to 1..10 by parse_config."""
        return dict((cfg.id, cfg.capture_step_mm) for cfg in self._head_cfgs)

    def _stop_units(self, reason):
        for unit in self.units.values():
            unit.close(reason)
        if self.printer_actions is not None:
            self.printer_actions.stop()

    def cmd_UNIT_ACCEPT(self, gcmd):
        """Adopt the unit that is attached now, after a replacement was detected (R9).

        Identity only: the filament in this unit's slots is not the filament that was in the old one's,
        so every head fed by it becomes `unknown` and needs OPENACE_RECOVER.
        """
        unit_id = gcmd.get("UNIT")
        unit = self.units.get(unit_id)
        if unit is None:
            raise gcmd.error("openace: no unit %r is configured" % unit_id)
        if not unit.replaced_reason:
            raise gcmd.error("openace: unit %s has no unresolved identity change to accept" % unit_id)
        self._reconcile_print_state()
        if self.job_active:
            raise gcmd.error("openace: a job is active; finish or cancel the print before accepting a "
                             "different unit")
        if self.operation is not None:
            raise gcmd.error("openace: %s is in progress; wait for it to finish" % self.operation)
        if self.coordinator is not None and self.coordinator.stop_pending.get(unit_id):
            raise gcmd.error("openace: unit %s has an unresolved stop; run OPENACE_RECOVER first"
                             % unit_id)
        # Persist BEFORE swapping, exactly as every editing command does (phase-2 rule 1): a failed
        # write must leave openACE still refusing this unit rather than believing it accepted one.
        accepted = unit.observed_record or unit.record
        if self.editor.read_only_reason:
            raise gcmd.error("openace: cannot accept unit %s while persistence is unusable: %s. "
                             "Accepting would have to be remembered, and openACE will not overwrite "
                             "the stored document to do it." % (unit_id, self.editor.read_only_reason))
        if not self._remember_identity(unit_id, accepted.to_document()):
            raise gcmd.error("openace: accepting unit %s failed, so nothing was changed: %s. The unit "
                             "is still refused." % (unit_id, self.last_error))
        unit.accept_replacement()
        # Reopen and RE-IDENTIFY against the accepted record (R33): accepting is a statement about which
        # unit is attached, and the only way to act on it is to look again.
        unit.close("accepted replacement")
        unit.open(lambda ok, reason, uid=unit_id: self._unit_ready(uid, ok, reason))
        self._mark_unit_heads_unknown(unit_id)
        self.state_revision += 1
        gcmd.respond_info("openace: unit %s accepted. Its loaded state is now unknown: run "
                          "OPENACE_RECOVER before printing." % unit_id)

    def _busy_heads(self):
        """The heads no configuration edit may touch, each with the reason it is held.

        Phase 2 left this a stub, because nothing could move; phase 3 gave the coordinator
        reservations and unresolved stops, and the stub then let an edit commit underneath both. The
        `self.operation` guard the editing commands already run is not the same thing: it covers a
        command that is still executing, while a reservation an aborted operation kept -- and a stop
        openACE is still waiting to confirm -- outlive the command entirely (R47).

        A unit contributes every head it feeds: what the edit would move is the wiring between them.
        """
        busy = self._busy_resources()
        reasons = {}
        for head, reason in sorted(busy["heads"].items()):
            reasons[head] = reason
        for unit_id, reason in sorted(busy["units"].items()):
            for (unit, _slot), head in sorted(self.store.topology.wiring.items()):
                if unit == unit_id:
                    reasons.setdefault(head, "is fed by unit %s, which %s" % (unit_id, reason))
        return sorted(reasons.items())

    def _busy_resources(self):
        """The coordinator's held resources, or nothing at all before one exists."""
        if self.coordinator is None:
            return {"heads": {}, "units": {}}
        return self.coordinator.busy_resources()

    def _job_active(self):
        """The Editor's guard. It reconciles FIRST: the poll is background detection, never the safety
        boundary. Otherwise an edit landing inside a poll interval is checked against a job state that is
        already stale - a print can have started or finished a millisecond ago."""
        self._reconcile_print_state()
        return self.job_active

    # ----------------------------------------------------------------- persistence
    def _persist_loaded(self, head, load, interrupted=False):
        """Write the state document after a loaded-record change. A failure never unwinds the record:
        what the head holds is a physical fact, and the disk is only its memory.

        `unknown` is never written: it is what a disconnect, a shutdown or a cancel says about the
        SESSION, not about the head, and the disk keeps the last verified fact (loaded X / empty) for
        recovery to weigh against the sensor after the restart -- exactly as before this hook existed."""
        self._publish()                  # lane_data `loaded` / `load_evidence` follow every record change
        if load.state == "unknown" and not interrupted:
            return None
        if self.persistence != "ok" or self.editor.read_only_reason:
            return None                  # nothing durable exists to resurrect a stale load from
        try:
            self._persist_candidate(self.store.to_literal(), self.store.config_revision)
            return True
        except Exception as e:
            self.last_error = "openace: loaded state changed but could not be saved: %s" % e
            logging.warning("%s", self.last_error)
            return False

    def _persist_candidate(self, literal, revision):
        """Called by the Editor BEFORE it swaps the candidate in. Raising aborts the edit."""
        warning = self.store.take_write_loss_warning()
        if warning:
            self.last_error = warning
            logging.warning("openace: %s", warning)
        sv = self.printer.lookup_object("save_variables", None)
        if sv is None:
            raise RuntimeError(NO_PERSISTENCE)
        gcmd = self.gcode.create_gcode_command("SAVE_VARIABLE", "SAVE_VARIABLE",
                                               {"VARIABLE": STATE_KEY, "VALUE": literal})
        sv.cmd_SAVE_VARIABLE(gcmd)

    # ----------------------------------------------------------------- status
    def _job_status(self):
        """The job dict plus the state of any staged-but-not-started map, so a blocked stage is visible."""
        job = dict(self.job)
        if self._staged is None:
            job["staged"], job["staged_reason"] = "none", ""
        elif self._staged.blocked_reason:
            job["staged"], job["staged_reason"] = "blocked", self._staged.blocked_reason
        else:
            job["staged"], job["staged_reason"] = "pending", ""
        return job

    def _device_status(self):
        """What an operator needs to act, not just to observe (R43).

        Every entry says what is wrong AND what to do about it. A status that reports `stop_pending`
        without saying that recovery is the way out leaves the reader to guess, and guessing about a
        unit that may still be moving is what this whole phase is built to avoid.
        """
        units = {}
        for unit_id, unit in sorted(self.units.items()):
            entry = unit.describe()
            session = unit.session
            entry["id_space"] = "exhausted" if (session is not None and session.id_space_exhausted) \
                else "ok"
            entry["ids_remaining"] = session.ids_remaining() if session is not None else None
            if entry["id_space"] == "exhausted":
                entry["action"] = ("openACE has used every request id it can issue without reusing "
                                   "one. Restart Klipper: it re-opens the port with a fresh runtime.")
            elif unit.replaced_reason:
                entry["action"] = unit.replaced_reason
            elif not entry["connected"] or unit.status != "ready":
                # The action names what actually works (D1, ruling 4). While the port is still
                # attached, `OPENACE_RECOVER` reopens the unit itself, so telling the operator to go
                # and check a cable that is plugged in -- and then to rerun a command that used to do
                # nothing for it -- was advice for a situation they were not in.
                why = entry["error"] or entry["status"]
                if entry["port_present"]:
                    # A PORT, and nothing more. The endpoint this unit last
                    # resolved to is still there; whether the unit behind it is the same one, or is
                    # answering at all, is what the reopen's identification is for.
                    entry["action"] = ("unit %s is not connected (%s); its port is still present: run "
                                       "OPENACE_RECOVER (or OPENACE_RECOVER UNIT=%s) to reopen and "
                                       "re-identify it. Its heads stay unknown until recovery proves "
                                       "them." % (unit_id, why, unit_id))
                else:
                    entry["action"] = ("unit %s is not connected (%s) and its port is not attached; "
                                       "check the cable, then run OPENACE_RECOVER"
                                       % (unit_id, why))
            elif not entry["identity_distinguishable"]:
                # The approved `usb_path:` fallback binds a PLACE (Global Constraint 6). openACE
                # connects on it, and says here what it therefore cannot promise: a different unit
                # plugged into that port satisfies the same binding and would not be noticed.
                entry["action"] = ("unit %s is bound to a port LOCATION only (%s). A different unit "
                                   "in that port satisfies the same binding, so openACE cannot tell a "
                                   "replacement from this one. Bind it with usb_serial: in "
                                   "[openace_unit %s] once it is on a port or adapter that reports a "
                                   "serial number." % (unit_id, entry["identity"], unit_id))
            else:
                entry["action"] = ""
            entry["shutdown_stop_delivery"] = dict(self.shutdown_stop_delivery.get(unit_id, {}))
            units[unit_id] = entry
        stop_pending = {}
        if self.coordinator is not None:
            for unit_id, pending in sorted(self.coordinator.stop_pending.items()):
                if not pending:
                    continue
                heads = sorted(head for (unit, _slot), head in self.store.topology.wiring.items()
                               if unit == unit_id)
                stop_pending[unit_id] = {
                    "heads": heads,
                    "reason": ("openACE could not confirm that %s stopped; every head it feeds (%s) is "
                               "unknown until OPENACE_RECOVER says otherwise"
                               % (unit_id, ", ".join(heads) or "none")),
                }
        abort = (self.coordinator.abort_status() if self.coordinator else
                 {"requested": False, "reason": "", "scopes": [], "observations": []})
        abort["endpoint"] = getattr(self, "abort_endpoint", None)
        return {
            "units": units,
            "sensors": self._sensor_status(),
            "stop_pending": stop_pending,
            "abort": abort,
            "identity_persistence": self.identity_persistence,
            "adaptive_swap": getattr(self.coordinator, "adaptive_status", None),
            "paused": getattr(self.coordinator, "paused", None),
        }

    def _sensor_status(self):
        """How each head's filament arrival actually reaches openACE (I3).

        `event` means Klipper's own sensor callback carries it, which is what sensor-guided feed
        termination is designed around. `sampled` means the callback could not be hooked and openACE is
        polling at up to the configured fallback rate instead -- materially weaker evidence, because
        filament keeps moving between the sample that missed the arrival and the one that sees it. An
        operator cannot judge a feed's precision without knowing which one is in use, so status says.
        """
        modes = {}
        if self.printer_actions is not None:
            reader = getattr(self.printer_actions, "sensor_modes", None)
            if reader is not None:
                modes = dict(reader())
        sampled = [head for head, mode in sorted(modes.items()) if mode == "sampled"]
        actions = []
        if sampled:
            actions.append("filament arrival on %s is SAMPLED, not delivered by the sensor callback: "
                           "openACE polls for it, so filament keeps moving between samples and arrival "
                           "is detected late. Check that the configured toolhead_sensor exists and "
                           "exposes note_filament_present." % ", ".join(sampled))
        # A runout sensor openACE quieted around a filament change and could not re-enable (a shutdown
        # took G-code dispatch away): the adapter never raises over it, so status is where it is said.
        notes = {}
        if self.printer_actions is not None:
            reader = getattr(self.printer_actions, "sensor_notes", None)
            if reader is not None:
                notes = dict(reader())
        actions.extend(notes[head] for head in sorted(notes))
        return {"modes": modes, "action": " ".join(actions), "notes": notes}

    def get_status(self, eventtime):
        status = self._build_status()
        status["devices"] = self._device_status()
        # Top-level for Moonraker subscriptions and UIs.  `_device_status()` retains the same field
        # for compatibility with clients that already read `devices.adaptive_swap`.
        status["adaptive_swap"] = (getattr(self.coordinator, "adaptive_status", None)
                                   if self.coordinator is not None else None)
        status["path_clear_mm"] = dict(self.path_clear_mm)
        status["unload_modes"] = dict(self.unload_modes)
        status["unload"] = getattr(self.coordinator, "unload_status", {})
        status["edge_feed"] = getattr(self.coordinator, "edge_feed_status", {})
        status["assist"] = self.coordinator.buffer_status() if self.coordinator else {}
        status["qualification"] = self._qualification_status()
        return status

    def _qualification_status(self):
        """`openace.qualification` (plan 2026-09-18, C4): the trial's frozen inputs and its accounting
        of what was COMMANDED. Before a coordinator exists there is nothing to report."""
        if self.coordinator is None:
            return {"trial": None, "open": False, "stage": "none", "unit": None, "slot": None, "head": None,
                    "frozen": {}, "edge_feed_bound_mm": None, "ace_positioning_mm": 0, "extruder_mm": 0,
                    "attempted": [], "inlet_after_cleanup": None, "note": ""}
        return self.coordinator.qualification_status()

    def _sync_qualify_operation(self):
        """`operation` is held for the life of a trial (open, stopped or aborted) and cleared only when
        the trial closes -- by `resolve` or by `OPENACE_RECOVER`. Nothing else may clear it, and it
        must never be left behind after a close."""
        if self.coordinator is None:
            return
        trial = self.coordinator.current_trial()
        if trial is not None:
            self.operation = "qualify #%d" % trial.id
        elif (self.operation or "").startswith("qualify #"):
            self.operation = None

    def _build_status(self):
        return build_status(self.store, self.config, self.ownership, self.session_id, self.state_revision,
                            self._job_status(), self.operation, self.last_error, self.inventory_publication,
                            self.drivers_loaded, self.persistence, self.heater_routing,
                            self.heater_routing_reason, self._pending_temp, self.expectations.exps.declared,
                            self.declined_commands, self._job_map)

    # ----------------------------------------------------------------- command registration
    def _register(self, name, func, desc=None):
        self.gcode.register_command(name, func, desc=desc)
        self._openace_registered.add(name)
        if not hasattr(self, "_macro_facades"):
            self._macro_facades = {}
        if not name.startswith("_") and not (name.startswith("T") and name[1:].isdigit()):
            self._publish_macro_facade(name, desc or "openACE command")

    def _publish_macro_facade(self, name, desc):
        """Fluidd and Mainsail list only `gcode_macro <name>` printer objects, with the description read
        from configfile settings (operator, 2026-09-20: "why don't our commands show up in Fluidd?").
        A Python-registered command is invisible there, so each public command gets a facade object
        and a settings entry; clicking it runs the command itself."""
        key = "gcode_macro %s" % name
        if self.printer.lookup_object(key, None) is None:
            self.printer.add_object(key, _MacroFacade(name, desc))
        # configfile rebuilds its status settings after every extra has loaded, so the description
        # entries are written at klippy:ready (see _publish_macro_settings); a facade registered AFTER
        # that sweep writes its own entry now. Live 2026-09-22: a `gcode_macro` object with no
        # settings entry crashes Fluidd's whole macros card (it reads config.description unguarded).
        self._macro_facades[name] = desc
        if getattr(self, "_macro_settings_live", False):
            self._publish_macro_settings()

    def _publish_macro_settings(self):
        configfile = self.printer.lookup_object("configfile", None)
        settings = getattr(configfile, "status_settings", None)
        if not isinstance(settings, dict):                       # upstream keeps them on a validator
            settings = getattr(getattr(configfile, "validate", None), "status_settings", None)
        if not isinstance(settings, dict):
            return
        for name, desc in sorted(getattr(self, "_macro_facades", {}).items()):
            settings.setdefault(("gcode_macro %s" % name).lower(), {"description": desc, "gcode": name})
        self._macro_settings_live = True

    def _register_commands(self):
        self._register("OPENACE_WIRE", self.cmd_WIRE, "Declare which ACE slots feed a head")
        self._register("OPENACE_UNWIRE", self.cmd_UNWIRE, "Remove wiring for a head")
        self._register("OPENACE_MAP_TOOL", self.cmd_MAP_TOOL, "Assign a virtual tool to a destination")
        self._register("OPENACE_UNMAP_TOOL", self.cmd_UNMAP_TOOL, "Unassign a virtual tool")
        self._register("OPENACE_MAP_DEFAULT", self.cmd_MAP_DEFAULT, "Regenerate the default tool map")
        self._register("OPENACE_SET_FILAMENT", self.cmd_SET_FILAMENT, "Set filament identity for a slot or direct head (COLOR=RRGGBB without the hash: Klipper drops everything after a #)")
        self._register("OPENACE_RENAME_UNIT", self.cmd_RENAME_UNIT, "Set a unit display name")
        self._register("OPENACE_STATUS", self.cmd_STATUS, "Print openACE topology, maps, and loaded state")
        self._register("OPENACE_SELECT", self.cmd_SELECT, "Select a virtual tool")
        self._register("OPENACE_ASSIST_OFF", self.cmd_ASSIST_OFF, "Stop persistent assist with confirmed stop")
        self._register("_OPENACE_ROLLBACK_ASSIST_ON", self.cmd_ROLLBACK_ASSIST_ON,
                       "Hook for the tip-shape macro: switch the ACE to assisted unload before the fast pulls")
        self._register("OPENACE_ACE_RETRACT", self.cmd_ACE_RETRACT, "Maintenance: pull a slot back a bounded distance at the ACE only (UNIT= SLOT= MM= CONFIRM=1)")
        self._register("OPENACE_RECOVER", self.cmd_RECOVER,
                       "Reconcile loaded state and resolve stops after a failure (CLEAR_PAUSE=1 drops a pending swap retry)")
        self._register("OPENACE_UNLOAD", self.cmd_UNLOAD,
                       "Unload a head's filament back toward its ACE without loading anything (TO_UNIT=1 parks it at the ACE)")
        self._register("OPENACE_JOB_CLEAR", self.cmd_JOB_CLEAR, "Drop the frozen job map")
        self._register("OPENACE_RESET_STATE", self.cmd_RESET_STATE,
                       "Discard an unreadable stored openace_state and start from defaults")
        self._register("OPENACE_UNIT_ACCEPT", self.cmd_UNIT_ACCEPT,
                       "Adopt a replacement unit after an identity change")
        self._register("OPENACE_JOB_MAP", self.cmd_JOB_MAP,
                       "Establish the job map for a print openACE did not start (after a resume or restart)")
        self._register("OPENACE_QUALIFY", self.cmd_QUALIFY,
                       "Maintenance and measurement: step-by-step supervised filament moves (clear a jam, measure a "
                       "path, test capture); grants nothing, reports candidate measurements")

    def _apply(self, gcmd, result):
        if not result.ok:
            raise gcmd.error("openace: %s" % result.message)
        self.state_revision += 1
        self._publish()
        gcmd.respond_info("openace: %s" % result.message)

    @staticmethod
    def _editor_call(gcmd, fn, *args, **kwargs):
        """Call an Editor command, translating its `EditError` (the pure boundary's own HEAD/UNIT/SLOT
        validation) into a named `gcmd.error`. Defense in depth: `_destination_args` already refuses an
        inconsistent combination before the Editor is ever reached through a gcode command, but the Editor
        does not trust that -- and neither should the one place that calls it."""
        try:
            return fn(*args, **kwargs)
        except EditError as e:
            raise gcmd.error("openace: %s" % e)

    @staticmethod
    def _slots(gcmd):
        raw = gcmd.get("SLOTS")
        try:
            return [int(x) for x in str(raw).split(",") if x.strip() != ""]
        except ValueError:
            raise gcmd.error("openace: SLOTS must be comma-separated integers, got %r" % raw)

    @staticmethod
    def _destination_args(gcmd):
        """UNIT and SLOT together address a slot destination; a destination must be exactly one of (HEAD
        alone = direct head) or (HEAD + UNIT + SLOT). Validated here, before the Editor, so an inconsistent
        combination is refused with a named error and never reaches `Destination.__str__`'s `%d`, which
        raises a bare TypeError on a missing SLOT."""
        unit = gcmd.get("UNIT", None)
        if unit is None:
            raw_slot = gcmd.get("SLOT", None)
            if raw_slot is not None:
                raise gcmd.error("openace: SLOT=%r given without UNIT; SLOT only makes sense together with "
                                 "UNIT" % raw_slot)
            return None, None
        slot = gcmd.get_int("SLOT", minval=0)   # required (no default): raises a named error if missing,
        return unit, slot                       # non-integer, or negative

    def cmd_WIRE(self, gcmd):
        self._apply(gcmd, self.editor.wire(gcmd.get("HEAD"), gcmd.get("UNIT"), self._slots(gcmd)))

    def cmd_UNWIRE(self, gcmd):
        self._apply(gcmd, self.editor.unwire(gcmd.get("HEAD"), gcmd.get("UNIT", None)))

    def cmd_MAP_TOOL(self, gcmd):
        unit, slot = self._destination_args(gcmd)
        result = self._editor_call(gcmd, self.editor.map_tool, gcmd.get_int("TOOL"), gcmd.get("HEAD"), unit, slot)
        self._apply(gcmd, result)

    def cmd_UNMAP_TOOL(self, gcmd):
        self._apply(gcmd, self.editor.unmap_tool(gcmd.get_int("TOOL")))

    def cmd_MAP_DEFAULT(self, gcmd):
        self._apply(gcmd, self.editor.map_default(gcmd.get("LAYOUT", "head_major")))

    def cmd_SET_FILAMENT(self, gcmd):
        unit, slot = self._destination_args(gcmd)
        result = self._editor_call(gcmd, self.editor.set_filament, gcmd.get("HEAD"), unit, slot,
                                   gcmd.get("MATERIAL"), gcmd.get("COLOR", ""), gcmd.get_int("TEMP"),
                                   gcmd.get_int("BED", 0), gcmd.get("NAME", ""),
                                   gcmd.get_int("SPOOL_ID", None),
                                   override=bool(gcmd.get_int("OVERRIDE", 0)), rfid_present=False)
        self._apply(gcmd, result)

    def cmd_RENAME_UNIT(self, gcmd):
        self._apply(gcmd, self.editor.rename_unit(gcmd.get("UNIT"), gcmd.get("NAME")))

    def cmd_STATUS(self, gcmd):
        st = self.get_status(0.0)
        lines = ["openACE %s api %d session %d config_rev %d" % (st["software_version"], st["api_version"],
                                                                 st["session_id"], st["config_revision"]),
                 "ownership: %s (%s)" % ("openACE owns T<n>" if st["capabilities"]["owns_tool_commands"]
                                         else "vendor owns T<n>", st["ownership_reason"]),
                 "persistence: %s; heater routing: %s%s" % (st["persistence"], st["heater_routing"],
                                                            (" (%s)" % st["heater_routing_reason"])
                                                            if st["heater_routing_reason"] else ""),
                 "publication: %s; drivers: %s" % (st["inventory_publication"],
                                                   "loaded" if st["capabilities"]["drivers_loaded"]
                                                   else ("not loaded (%s)" % self.printer_refusal
                                                         if self.printer_refusal else "not loaded (phase 3)")),
                 "job: %s%s" % (st["job"]["source"], " ACTIVE" if self.job_active else ""),
                 "learned hub clearances: %s" % (self.store.learned_paths or "none")]
        if self.coordinator is not None:
            for tool, d in sorted(self.store.default_map.assigned().items()):
                try:
                    report = self.coordinator.adaptive_fingerprint_report(d)
                    lines.append("  T%d -> %s route fingerprint %s" % (tool, d, report["fingerprint"][:12]))
                except Exception:
                    pass
        for (u, s), h in sorted(self.store.topology.wiring.items()):
            lines.append("wiring: %s <- %s:%d" % (h, u, s))
        for t, d in sorted(st["default_tool_map"].items(), key=lambda kv: int(kv[0])):
            lines.append("T%s -> %s%s" % (t, d["head"], "" if d["unit"] is None else " %s:%d" % (d["unit"], d["slot"])))
        for k, i in sorted(st["inventory"].items()):
            lines.append("filament %s: %s %s %dC" % (k, i["material"] or "-", i["color"] or "-", i["nozzle_temp"]))
        for h, l in sorted(st["loaded"].items()):
            lines.append("loaded %s: %s %s (%s)" % (h, l["state"], l["destination"] or "", l["evidence"]))
        q = st.get("qualification") or {}
        if q.get("trial") is not None:
            lines.append("qualification: trial %s %s on %s:%s -> %s; ACE positioning %s mm, extruder %s mm of "
                         "capture_mm %s; %s" % (q["trial"], q["stage"], q["unit"], q["slot"], q["head"],
                                                q["ace_positioning_mm"], q["extruder_mm"],
                                                q["frozen"].get("capture_mm"), q["note"]))
        if st["ownership_conflicts"]:
            lines.append("ownership conflicts: %s" % ", ".join(st["ownership_conflicts"]))
        if st["last_error"]:
            lines.append("last_error: %s" % st["last_error"])
        gcmd.respond_info("\n".join(lines))

    # ----------------------------------------------------------------- reset / job establishment
    # These three commands are, per the brief's Interfaces section, part of Task 8's own scope (their
    # semantics are specified there in prose), but the brief's printed Step 3 code registers them without
    # printing bodies -- the bodies appear only later, interleaved with Task 9/10 material outside the
    # cited copy range. The plan's own printed bodies were read under an explicit ruling that they are
    # authoritative for these three commands and are transcribed here verbatim. `cmd_JOB_MAP` builds
    # through the Task 10 staging machinery (`_frozen_default_job`/`_override_job`/`_activate`/`_StagedJob`/
    # `_print_file`), all of which are defined below in the print-lifecycle section.
    def cmd_RESET_STATE(self, gcmd):
        """Discard everything openACE has stored and start again from what printer.cfg declares.

        This is a real reset, not a flag flip: wiring, the default map, filament identities, unit names and
        loaded state all go back to the configured topology's defaults. It serves both corrupt-state
        recovery and a deliberate "start over", and the response says which one happened.

        The same commit protocol as every edit: build the candidate, PERSIST it, and only then swap. A
        failed write leaves the live configuration exactly as it was. Only the `openace_state` variable is
        written - SAVE_VARIABLE rebuilds the file from save_variables' own copy of every variable, so the
        vendor keys sharing it (box_modify_t0..3, current_extruder, ... on the ZR-Ultra) survive.
        """
        if not gcmd.get_int("FORCE", 0):
            raise gcmd.error("openace: OPENACE_RESET_STATE discards the stored configuration and cannot be "
                             "undone; repeat it with FORCE=1 if that is what you want")
        if self.printer.lookup_object("save_variables", None) is None:
            raise gcmd.error("openace: %s" % NO_PERSISTENCE)
        self._reconcile_print_state()
        if self.job_active:
            raise gcmd.error("openace: a job is active (%s); resetting the configuration under a running "
                             "print would change where its tools resolve. Finish or cancel the print first."
                             % self.job.get("state", "established"))
        if self.operation is not None:
            raise gcmd.error("openace: %s is in progress; wait for it to finish before resetting" % self.operation)
        # A reservation or an unconfirmed stop outlives the command that created it, so
        # the in-flight check above is not enough on its own. Resetting here would discard the wiring
        # that says which heads the unit openACE is still waiting on actually feeds.
        busy = self._busy_resources()
        if busy["heads"] or busy["units"]:
            raise gcmd.error(
                "openace: resources are still held (%s); resetting would discard the wiring that says "
                "what they belong to. Run OPENACE_RECOVER and let every stop be confirmed first."
                % "; ".join(["head %s %s" % (h, r) for h, r in sorted(busy["heads"].items())]
                            + ["unit %s %s" % (u, r) for u, r in sorted(busy["units"].items())]))
        was_corrupt = self.persistence == "corrupt"
        was_incompatible = self.persistence == "incompatible"
        fresh = StateStore(build_topology(self._head_cfgs, self._unit_cfgs), self.config.max_virtual_tools)
        revision = self.store.config_revision + 1
        try:
            self._persist_candidate(fresh.to_literal(), revision)
        except Exception as e:
            raise gcmd.error("openace: reset failed, so nothing was changed: %s. The in-memory "
                             "configuration is unchanged; the state file's contents are unknown" % e)
        self.store.apply(fresh.topology, fresh.default_map, fresh.identities, fresh.unit_names,
                         fresh.layout, revision)
        self.store.loaded = fresh.loaded
        self.store.loaded.on_change = self._persist_loaded
        self.persistence = "ok"
        self.editor.read_only_reason = None
        self.last_error = None
        self.state_revision += 1
        self._publish()
        if was_corrupt:
            what = "unreadable stored state discarded"
        elif was_incompatible:
            what = "incompatible stored state (assignments above max_virtual_tools) discarded"
        else:
            what = "stored state reset"
        gcmd.respond_info("openace: %s; wiring, tool maps, filament identities and unit names are back to "
                          "the defaults for the configured topology (other saved variables were not touched)"
                          % what)

    # ----------------------------------------------------------------- ownership
    def _vendor_macros(self):
        out = {}
        cf = self.printer.lookup_object("configfile", None)
        settings = cf.get_status(self.reactor.monotonic()).get("settings", {}) if cf is not None else {}
        for name in self.adapter.vendor_macro_names(len(self.store.topology.heads),
                                                    self.config.max_virtual_tools):
            if self.printer.lookup_object("gcode_macro %s" % name, None) is None:
                continue
            src = settings.get("gcode_macro %s" % name.lower(), {}).get("gcode", "") or ""
            out[name] = VendorMacro(name, src)
        return out

    def _registered_origins(self):
        """Classify every currently registered command so the ownership scan can refuse before it clobbers."""
        commands = self.gcode.get_status(self.reactor.monotonic()).get("commands", {})
        origins = {}
        for name in commands:
            if name in self._openace_registered:
                origins[name] = ORIGIN_OPENACE
            elif self.printer.lookup_object("gcode_macro %s" % name, None) is not None:
                origins[name] = ORIGIN_VENDOR
            else:
                origins[name] = ORIGIN_OTHER
        return origins

    def _decide_ownership(self):
        afc = self.printer.lookup_object("AFC", None) is not None
        self.ownership = decide_ownership(self.config.own_tool_commands, afc, self.adapter.vendor_contract(),
                                          self._vendor_macros(), len(self.store.topology.heads),
                                          self.config.max_virtual_tools, self._registered_origins())
        logging.info("openace: ownership: %s", self.ownership.reason)
        if not self.ownership.own:
            return
        for h, private in sorted(self.ownership.vendor_handlers.items()):
            prev = self.gcode.register_command("T%d" % h, None)
            if prev is not None:
                self.gcode.register_command(private, prev, desc="Preserved vendor T%d handler" % h)
                self._openace_registered.add(private)
        for n in range(self.config.max_virtual_tools):
            self.gcode.register_command("T%d" % n, None)
            self._register("T%d" % n, self._make_T(n), "openACE virtual tool T%d" % n)
        self._take_over_filament_macros()

    def _take_over_filament_macros(self):
        """The vendor's per-head filament commands, as the ADAPTER declares them
        (`vendor_filament_commands()`: name, role, head parameter, default index; batch A3), are what
        the touchscreen and Fluidd buttons run. On an ACE-fed head they must go through openACE
        (operator, 2026-09-20: the screen's unload tip-shaped the mounted head against an idle ACE);
        on a direct head the preserved vendor handler runs unchanged. Every private name is checked
        BEFORE any public handler is removed, so a collision leaves the vendor commands exactly as
        they were. An adapter that declares none takes nothing over."""
        plan = []
        commands = list(self.adapter.vendor_filament_commands())
        for command in commands:
            if command.role not in FILAMENT_ROLES:
                logging.warning("openace: the adapter declares %s with unknown role %r; left with the vendor",
                                command.name, command.role)
                continue
            name = command.name
            prev = self.gcode.register_command(name, None)
            if prev is None:
                continue
            self.gcode.register_command(name, prev)                     # put it straight back
            private = "_OPENACE_VENDOR_%s" % name
            occupied = self.gcode.register_command(private, None)
            if occupied is not None:
                self.gcode.register_command(private, occupied)
                logging.warning("openace: %s is already registered; %s stays with the vendor", private, name)
                continue
            plan.append((command, private, prev))
        for command, private, prev in plan:
            self.gcode.register_command(command.name, None)
            self.gcode.register_command(private, prev, desc="Preserved vendor %s" % command.name)
            self._openace_registered.add(private)
            self._register(command.name, self._make_filament_macro(command, prev),
                           "openACE-routed %s (%s=<head index>)" % (command.name, command.head_parameter))

    def _head_for_extruder_index(self, index):
        for head in self.store.topology.heads.values():
            if head.extruder_index == index:
                return head
        return None

    def _effective_map(self):
        return self._job_map if self._job_map is not None else self.store.default_map

    def _make_filament_macro(self, command, prev):
        name = command.name
        def handler(gcmd):
            index = gcmd.get_int(command.head_parameter, command.default_index)
            head = self._head_for_extruder_index(index)
            if head is None or head.feed != "ace":
                return prev(gcmd)                          # not a head openACE feeds: the vendor handles it
            if self.coordinator is None or self.routing is None:
                raise gcmd.error("openace: %s on ACE-fed head %s needs the ACE driver (not loaded); "
                                 "run OPENACE_RECOVER or check the unit" % (name, head.id))
            if command.role in ("unload", "retract"):
                self._unload_head_command(gcmd, head.id, bool(gcmd.get_int("TO_UNIT", 0)), name)
                return
            if command.role == "load":
                self._load_head_command(gcmd, head, name)
                return
            self._purge_head_command(gcmd, head, name, prev)
        return handler

    def _load_head_command(self, gcmd, head, name):
        """LOAD_FILAMENT on an ACE-fed head: the tool is TOOL= (resolved through the EFFECTIVE map
        and checked against T=), else the one tool that maps to the head's recorded filament; any
        ambiguity is refused rather than guessed. The lifecycle is reconciled
        first so a finished job's map is not the one the head check runs against."""
        self._reconcile_print_state()
        effective = self._effective_map()
        tool = gcmd.get_int("TOOL", None)
        if tool is None:
            load = self.store.loaded.get(head.id)
            assigned = effective.assigned()              # a job map: captured default + overrides
            if load.destination is not None:
                candidates = sorted(t for t, d in assigned.items() if d == load.destination)
            else:
                candidates = sorted(t for t, d in assigned.items() if d.head == head.id)
            if len(candidates) != 1:
                raise gcmd.error("openace: %s on %s: say which filament with TOOL=<n> (candidates: %s)"
                                 % (name, head.id, ", ".join("T%d" % t for t in candidates) or "none"))
            tool = candidates[0]
        d = resolve(int(tool), self._job_map, self.store.default_map)
        if d is None:
            raise gcmd.error("openace: T%d is unassigned" % tool)
        if d.head != head.id:
            raise gcmd.error("openace: T%d loads head %s, not %s (T=%d)" % (tool, d.head, head.id, head.extruder_index))
        self._select(gcmd, int(tool))

    def _purge_head_command(self, gcmd, head, name, prev):
        """EXTRUDE_FILAMENT on an ACE-fed head: only with a verified load, inside a guarded printer
        operation with the feed assist on; queued motion is settled even on error, an unsettled or
        unconfirmed end leaves the head uncertain."""
        self._reconcile_print_state()
        if self.job_active and self.lifecycle._print_state() != "paused":
            raise gcmd.error("openace: %s is refused while a print is running" % name)
        if self.operation is not None:
            raise gcmd.error("openace: %s is in progress; wait for it to finish" % self.operation)
        load = self.store.loaded.get(head.id)
        if not (load.state == "loaded" and load.destination is not None and load.verified):
            raise gcmd.error("openace: %s on %s needs a verified load; run OPENACE_RECOVER HEAD=%s first"
                             % (name, head.id, head.id))
        self.operation = "purge %s" % head.id
        try:
            why = self.coordinator.run_with_assist(load.destination, lambda: prev(gcmd))
        finally:
            self.operation = None
        if why:
            raise gcmd.error("openace: %s on %s: %s. Run OPENACE_RECOVER before printing resumes." % (name, head.id, why))

    def _make_T(self, n):
        def handler(gcmd):
            self._select(gcmd, n, stream=True)
        return handler

    # ----------------------------------------------------------------- native commands
    def _resolve_or_error(self, gcmd, tool):
        if self._require_established(gcmd):
            return None            # the refusal paused the print; the caller must not continue

        d = resolve(tool, self._job_map, self.store.default_map)
        if d is None:
            raise gcmd.error("openace: T%d is unassigned; run OPENACE_MAP_TOOL" % tool)
        return d

    def _select(self, gcmd, tool, stream=False):
        """The single routing authority (R1): resolve here, then hand the coordinator a destination.

        For a T command from the print stream (`stream=True`) inside a print, EVERY recoverable
        failure -- a pre-check refusal, a failed outcome or an exception out of the coordinator --
        goes through the pause path: an error out of a T command ends the
        print, which is unrecoverable (operator rule). Operator commands (OPENACE_SELECT, RESUME)
        keep raising their explicit errors."""
        self._reconcile_print_state()
        in_job = self.job_active
        started_in_job = in_job and stream          # pre-check refusals pause only for stream T commands
        d = None
        try:
            if self._checkpoint(gcmd):     # C4: a fault latched before this selection began
                return False
            d = self._resolve_or_error(gcmd, tool)
            if d is None:
                return False       # refused and paused by the refusal primitive
            if self.coordinator is None or self.routing is None:
                raise gcmd.error("openace: no ACE driver loaded; T%d resolves to %s" % (tool, d))
            if self.operation is not None:
                # A reconnect pumps the reactor, so another greenlet's T<n> can arrive in the middle of one
                # (D1, ruling 2). Selecting into a unit whose link is being rebuilt -- and whose outstanding
                # stop has not been confirmed yet -- is exactly what the reconnect is holding the line for.
                raise gcmd.error("openace: %s is in progress; wait for it to finish" % self.operation)
            blocked = self._unit_blocked(d)
            if blocked:
                raise gcmd.error(blocked)
        except Exception as exc:
            if started_in_job and self._pause_print_after_failure(gcmd, tool, d, "preflight", str(exc)):
                return False
            raise
        previous_head = self._active_head()
        self.operation = "select T%d" % tool
        try:
            outcome = self.routing.select(tool, d)
        except Exception as exc:
            logging.exception("openace: selecting T%d raised", tool)
            if in_job and self._pause_print_after_failure(gcmd, tool, d, "internal", "%s: %s" % (type(exc).__name__, exc)):
                return False
            raise
        finally:
            self.operation = None
        if not outcome.ok:
            # A failed swap inside a print pauses whoever asked for it (the stream or the operator).
            if in_job and self._pause_print_after_failure(gcmd, tool, d, outcome.stage, outcome.reason):
                return False
            message = "openace: selecting T%d failed at %s: %s" % (tool, outcome.stage, outcome.reason)
            self._reconcile_print_state()
            self.heater.failed_standby(gcmd, d.head, in_job)
            raise gcmd.error("%s. Run OPENACE_RECOVER before printing resumes." % message)
        self._current_tool = tool
        # C4: the selection yielded on the unit, so a fault may have landed during it. Consume it BEFORE
        # reporting success, because the caller's next statement is the one that heats and purges.
        if self._checkpoint(gcmd):
            return False
        self.heater.idle_standby(gcmd, previous_head, d.head, in_job)
        gcmd.respond_info("openace: T%d -> %s%s" % (tool, d, (" (%s)" % outcome.reason)
                                                    if outcome.reason else ""))
        return True

    def _pause_print_after_failure(self, gcmd, tool, d, stage, reason):
        """A failed swap inside a print PAUSES the print instead of erroring it out (operator,
        2026-09-20), so the operator can fix things and run RESUME (which redoes the swap first) --
        then RESUME. Returns False when the print is no longer active or Klipper is shut down, in which
        case the caller raises as before."""
        self._reconcile_print_state()
        if not self.job_active or self.printer.is_shutdown():
            return False
        message = "openace: selecting T%d failed at %s: %s" % (tool, stage, reason)
        if self.coordinator is not None and getattr(self.coordinator, "paused", None) is None:
            try:
                self.coordinator._pause(tool, d, stage, reason)   # captures job-scoped provenance itself
            except Exception as exc:
                logging.warning("openace: could not record the pause: %s", exc)
        if self._start_boundary is not None:
            # Inside a vendor start macro a pause here would not stop the macro's remaining lines
            # (live 2026-09-22: START_PRINT heated and purged a cold, wrong extruder after T0 was
            # refused and the print died). Unwind the macro instead; its wrapper pauses.
            exc = self.SelectionInterrupted("%s" % message)
            exc.tool, exc.stage, exc.detail = tool, stage, reason
            raise exc
        if not self._verified_pause(gcmd):
            # Codex review 2026-09-20: a PAUSE that did not take must not be reported as a pause --
            # the stream would go on printing after a failed swap. Fall through to the error path.
            gcmd.respond_raw("!! %s. The print could NOT be paused; erroring out instead." % message)
            return False
        gcmd.respond_raw("!! %s. Print paused: fix the cause, run RESUME." % message)
        return True

    # ------------------------------------------------------------------ the async fault latch (C4)

    def _current_session(self, unit_id):
        rt = self.units.get(unit_id) if unit_id else None
        driver = getattr(rt, "driver", None)
        try:
            return driver.snapshot().session if driver is not None else None
        except Exception:
            return None

    def _latch_fault(self, fault, session=None):
        """Record a fault that arrived asynchronously, and suspend the stream WITHOUT raising.

        Raising from a reactor callback unwinds whichever greenlet is running, which is not the macro
        that must stop, and can leave the operation that owned the hardware half-finished. So the fault
        is parked with the job generation it belongs to, the SD stream is suspended natively so no
        further file line is dispatched, and the next synchronous checkpoint converts it into the right
        outcome.

        The first fault WINS as the cause, because a later one describes a consequence. But the recovery
        obligation only ever ESCALATES (Codex, 2026-09-23): a lost link latched first, followed by
        unresolved motion, used to leave the weaker "retry after fix" policy standing while something
        might still be moving. The cause and its message are kept; the strictest obligation seen is the
        one that survives.

        The session is resolved and checked HERE, against the unit's current one, rather than deferred to
        the checkpoint, which never had it to compare against."""
        current = self._current_session(getattr(fault, "unit", None))
        if session is not None and current is not None and session != current:
            logging.info("openace: ignoring a fault from unit session %s (now %s): %s",
                         session, current, fault.describe())
            return False
        if self._pending_fault is not None:
            kept = self._pending_fault["fault"]
            if _STRICTER.get(fault.retry, 0) > _STRICTER.get(kept.retry, 0):
                logging.warning("openace: a later fault raises the recovery requirement from %s to %s: %s",
                                kept.retry, fault.retry, fault.describe())
                kept.retry = fault.retry
                if getattr(fault, "recovery", None):
                    kept.recovery = fault.recovery
            return False
        self._pending_fault = {"fault": fault, "generation": self._job_generation, "session": current}
        logging.warning("openace: latched an asynchronous fault: %s. The stream is suspended; the next "
                        "checkpoint will act on it.", fault.describe())
        pr = self.printer.lookup_object("pause_resume", None)
        if pr is not None:
            try:
                pr.send_pause_command()          # native suspend only: no vendor macro from a callback
            except Exception as exc:
                logging.warning("openace: native suspend for the latched fault raised: %s", exc)
        return True

    def _fault_concerns_print(self, ev):
        """Does this device fault actually touch the print that is running?

        The standing rule is that no filament event may kill a print, and that an INACTIVE slot changing
        stays silent. A fault is only allowed to pause when it concerns a source the print is actually
        using: a head's current load, or a destination reserved by the operation in flight. A jam on an
        idle spool in slot 3 must not stop a job printing from slot 0 (Codex, 2026-09-23).

        The exception is a LOST LINK, which is deliberately unit-wide: once the unit stops answering,
        nothing about any of its slots can be established any more, including the one being printed from.
        """
        if ev.kind == EventKind.CONNECTION_LOST:
            return any(l.destination is not None and l.destination.unit == getattr(ev, "source", None)
                       for l in self.store.loaded.all().values() if l.destination is not None)
        unit, slot = getattr(ev, "source", None), (getattr(ev, "data", None) or {}).get("slot")
        if unit is None or slot is None:
            return True                     # cannot place it: do not silently ignore a fault
        for load in self.store.loaded.all().values():
            d = load.destination
            if d is not None and d.unit == unit and d.slot == slot:
                return True                 # the head is loaded from this source
        coordinator = self.coordinator
        for res in (getattr(coordinator, "reservations", None).all().values()
                    if coordinator is not None and getattr(coordinator, "reservations", None) else ()):
            if getattr(res, "unit", None) == unit and getattr(res, "slot", None) == slot:
                return True                 # the change in flight is using it
        logging.info("openace: %s on %s:%s does not concern the running print; not pausing",
                     ev.kind, unit, slot)
        return False

    def _fault_for_event(self, ev):
        """Translate a device event into a fault. The retry policy is decided HERE, where what the
        hardware was doing is still known: a lost link can be retried once it is back, but unresolved
        motion means something may still be moving, so recovery has to confirm state before a resume."""
        data = getattr(ev, "data", None) or {}
        unit, slot = getattr(ev, "source", None), data.get("slot")
        if ev.kind == EventKind.CONNECTION_LOST:
            return OpenACEFault(UNIT_COMMUNICATION, "the ACE stopped responding during the print",
                                retry=RETRY_AFTER_FIX, unit=unit, slot=slot,
                                recovery="Reconnect the unit, then RESUME")
        if ev.kind == EventKind.MOTION_FAULT:
            return OpenACEFault(MOTION_UNRESOLVED,
                                data.get("reason") or "filament motion faulted during the print",
                                retry=RETRY_AFTER_RECOVERY, unit=unit, slot=slot)
        return OpenACEFault(FILAMENT_ABSENT, data.get("reason") or "an ACE action failed during the print",
                            retry=RETRY_AFTER_RECOVERY, unit=unit, slot=slot)

    def _checkpoint(self, gcmd, session=None):
        """Consume a latched fault, if one belongs here. Call BEFORE and AFTER anything that yields and
        anything physical: entering a start boundary, either side of a selection or a routed heat, and
        at boundary exit. Returns True when the caller must stop; raises when the fault unwinds."""
        pending = self._pending_fault
        if pending is None:
            return False
        if pending["generation"] != self._job_generation:
            logging.info("openace: discarding a latched fault from job generation %s (now %s): %s",
                         pending["generation"], self._job_generation, pending["fault"].describe())
            self._pending_fault = None
            return False
        if session is not None and pending["session"] is not None and pending["session"] != session:
            logging.info("openace: discarding a latched fault from unit session %s: %s",
                         pending["session"], pending["fault"].describe())
            self._pending_fault = None
            return False
        fault = pending["fault"]
        # Cleared only once the refusal has converted it into resumable state: if _refuse raises, the
        # boundary records the interruption and RESUME replays, so the latch has done its job.
        self._pending_fault = None
        return self._refuse(gcmd, fault)

    # ------------------------------------------------------------------ the refusal primitive (phase 1)

    def _protected_macros(self):
        """Vendor macros the target declared as ones an openACE refusal can occur inside, and whose
        remaining body must not run after one. These are the macros we wrap with a boundary."""
        return set(getattr(self.adapter, "VENDOR_START_MACROS", ()) or ())

    def _cmd_from_sd(self):
        """Did this command come out of the file being printed? Klipper answers it: virtual_sdcard sets
        the flag around each dispatched line and exposes `is_cmd_from_sd()` (upstream's own sdcard_loop
        uses it the same way). It stays true through nested macro expansion, and the gcode mutex stops a
        console command being mistaken for file input. No object, or no accessor: treat as operator
        input, because a target without virtual_sdcard must never silently get pause semantics."""
        sd = self.printer.lookup_object("virtual_sdcard", None)
        accessor = getattr(sd, "is_cmd_from_sd", None)
        if accessor is None:
            return False
        try:
            return bool(accessor())
        except Exception:
            return False

    def _macros_in_script(self):
        """The macros currently executing. Klipper exposes no ordered macro stack, but each gcode_macro
        keeps an `in_script` re-entry guard that is true while its body runs, so the SET is recoverable
        even though the order is not. The set is all the refusal decision needs."""
        running = set()
        try:
            objects = self.printer.lookup_objects("gcode_macro")
        except Exception:
            return running
        for name, obj in objects:
            if getattr(obj, "in_script", False):
                running.add(name.split(" ", 1)[1] if " " in name else name)
        return running

    def _refuse(self, gcmd, fault):
        """Turn an openACE fault into the right g-code outcome. THE single place that decides.

        Returns True when the print was paused and the caller should return normally, and raises
        otherwise. Never call this with an exception openACE did not construct: a thermal fault, an MCU
        shutdown or a vendor macro's error must propagate untouched, and wrapping one here to obtain
        pause semantics would trade a lost print for a damaged machine."""
        d = decide(self._cmd_from_sd(), self._start_boundary is not None,
                   self._macros_in_script(), self._protected_macros())
        message = fault.describe()
        if d.outcome == RAISE:
            raise gcmd.error("openace: %s" % message)
        if d.outcome == UNWIND:
            exc = self.SelectionInterrupted(message)
            exc.fault = fault
            exc.tool = getattr(fault, "tool", None)
            raise exc
        if d.outcome == UNWIND_UNPROTECTED:
            # Deliberate, and the one place openACE overrides "pause, never cancel" (see refusal.py).
            logging.error("openace: %s -- %s. Pausing and unwinding; the print may end. Declare the "
                          "macro in the target's VENDOR_START_MACROS to make this recoverable.",
                          message, d.why)
            self._verified_pause(gcmd, native_first=True)
            exc = self.SelectionInterrupted(
                "%s. This happened inside %s, which the target did not declare, so its remaining body "
                "could not be allowed to run." % (message, ", ".join(d.unprotected)))
            exc.fault = fault
            raise exc
        if not self._verified_pause(gcmd):
            gcmd.respond_raw("!! openace: %s. The print could NOT be paused; erroring out instead." % message)
            raise gcmd.error("openace: %s" % message)
        gcmd.respond_raw("!! openace: %s. Print paused: fix the cause, run RESUME." % message)
        return True

    def _macro_sources(self):
        """Every macro's body as TEXT, keyed by upper-case name (g-code names are case-insensitive).

        Klipper's TemplateWrapper does NOT retain the source: it keeps the COMPILED Jinja template in
        `.template` and the gcode OBJECT in `.gcode`, so reading either gives nothing useful and the
        first hands back a non-string that a regex would choke on. The source lives in configfile's
        status settings, which is also where openACE already reads macro descriptions."""
        configfile = self.printer.lookup_object("configfile", None)
        settings = getattr(configfile, "status_settings", None)
        if not isinstance(settings, dict):
            settings = getattr(getattr(configfile, "validate", None), "status_settings", None)
        sources = {}
        if not isinstance(settings, dict):
            return sources
        for section, values in settings.items():
            if not str(section).lower().startswith("gcode_macro "):
                continue
            body = (values or {}).get("gcode") if isinstance(values, dict) else None
            if isinstance(body, str):
                sources[str(section).split(None, 1)[1].strip().upper()] = body
        return sources

    def _owned_command_names(self):
        owned = {"M104", "M109"}
        owned |= {"T%d" % n for n in range(self.config.max_virtual_tools)}
        owned |= {str(n).upper() for n in self._openace_registered}
        return owned

    def _warn_about_unprotected_macros(self):
        """Name, before anyone prints, every macro from which a refusal could not be recovered.

        Reaching UNWIND_UNPROTECTED at runtime costs a print, so the cases are found here instead. Two
        things make this more than a literal grep (Codex, 2026-09-23):

          * TRANSITIVE reach. A macro that calls a helper that calls T0 is just as unsafe as one that
            calls T0 itself, so literal macro-to-macro calls form a graph and "reaches an owned
            command" is propagated to every caller.
          * DYNAMIC names. `T{INITIAL_TOOL}` is exactly how the ZR-Ultra's start macro selects its first
            tool, and no static reading can resolve it. Those are reported SEPARATELY and honestly, as
            macros whose command names could not be classified, rather than silently passing.

        This is a diagnostic, not a guarantee. The runtime fail-safe stays regardless."""
        sources = self._macro_sources()
        if not sources:
            return
        owned = self._owned_command_names()
        direct, dynamic, calls = set(), set(), {}
        for macro, body in sources.items():
            for line in body.splitlines():
                text = line.strip()
                if not text or text.startswith("#") or text.startswith(";"):
                    continue
                head = re.split(r"[\s{]", text, 1)[0].upper()
                if head in owned:
                    direct.add(macro)
                elif head in sources:
                    calls.setdefault(macro, set()).add(head)
                # `T{...}` / `M109 ... T{...}`: a command whose NAME is computed cannot be classified.
                if re.match(r"^T\s*\{", text, re.I) or re.match(r"^\{%?\s*", text) and "T{" in text:
                    dynamic.add(macro)
        reaching = set(direct)
        changed = True
        while changed:                     # propagate "reaches an owned command" up the call graph
            changed = False
            for macro, callees in calls.items():
                if macro not in reaching and callees & reaching:
                    reaching.add(macro)
                    changed = True
        protected = {str(n).upper() for n in self._protected_macros()}
        unsafe = sorted(reaching - protected)
        unclassified = sorted(dynamic - protected - reaching)
        if unsafe:
            logging.warning("openace: these macros reach a command openACE owns but are not declared in "
                            "the target's VENDOR_START_MACROS, so a refusal inside one cannot be "
                            "recovered and would end the print: %s", ", ".join(unsafe))
        if unclassified:
            logging.warning("openace: these macros build a command name dynamically (e.g. T{INITIAL_TOOL}) "
                            "so it cannot be classified here; if one can reach an openACE command, declare "
                            "it in the target's VENDOR_START_MACROS: %s", ", ".join(unclassified))

    def _verified_pause(self, gcmd, native_first=False):
        """Pause the print stream and confirm it. The PAUSE macro runs the vendor's park and saves the
        vendor's resume state; Klipper's NATIVE handler (`pause_resume.cmd_PAUSE`) suspends the
        virtual_sdcard, saves PAUSE_STATE and sets `is_paused`, so a later RESUME works. Both are run;
        `native_first` (inside a start-macro boundary) establishes the pause before the vendor macro
        gets to move anything. `is_paused` is the confirmation when the object exists; a raise with no
        way to confirm counts as not paused."""
        pr = self.printer.lookup_object("pause_resume", None)
        def paused_now():
            if pr is not None:
                return bool(getattr(pr, "is_paused", False))
            # No pause_resume object (not universal in Klipper): the print's own state is the evidence,
            # never the fact that a PAUSE macro returned.
            return self.lifecycle._print_state() == "paused"
        def native():
            if pr is not None:
                try:
                    pr.cmd_PAUSE(gcmd)
                except Exception as exc:
                    logging.warning("openace: native pause raised: %s", exc)
        def macro():
            try:
                self.gcode.run_script_from_command("PAUSE")
            except Exception as exc:
                logging.warning("openace: PAUSE after a failed swap raised: %s", exc)
        if native_first:
            native()
            macro()
            return paused_now()
        macro()
        if paused_now():
            return True
        native()
        return paused_now()

    # ----------------------------------------------------------------- vendor start-macro boundary
    def _job_identity(self):
        job = self.job if isinstance(getattr(self, "job", None), dict) else {}
        return (job.get("file"), job.get("config_revision"), job.get("source"))

    def _make_start_macro_wrapper(self, name, prev):
        """The boundary around a vendor start macro (e.g. START_PRINT). A SelectionInterrupted raised
        by a T command inside it has already unwound the macro's remaining lines; here the interruption
        is recorded for RESUME, the print is paused (native first) and the command RETURNS normally so
        virtual_sdcard sees no error. Any other error propagates untouched. Returns "ok",
        "interrupted" or raises when the print could not be paused."""
        def handler(gcmd):
            outer = self._start_boundary
            ctx = {"name": name, "raw": gcmd.get_raw_command_parameters(), "job": self._job_identity()}
            self._start_boundary = ctx
            try:
                # C4: entry, before the vendor macro moves anything. A checkpoint that PAUSED (rather
                # than unwinding) returns True, and the macro must then not run at all.
                if self._checkpoint(gcmd):
                    return
                prev(gcmd)
                if self._checkpoint(gcmd):      # C4: exit, before startup is declared complete
                    return
            except self.SelectionInterrupted as exc:
                if outer is not None:
                    # NESTED boundary (Codex, 2026-09-23). Protected macro A called protected macro B;
                    # catching here would pause the print and return normally, and A's remaining body --
                    # the heating and the purge -- would then run anyway. That is the very defect the
                    # boundary exists to prevent, reached one level further in. Only the OUTERMOST
                    # boundary converts an interruption into a pause; an inner one re-raises so the
                    # whole nest unwinds.
                    raise
                record = {"macro": name, "raw": ctx["raw"], "job": ctx["job"],
                          "tool": getattr(exc, "tool", None), "reason": str(exc)}
                self._interrupted_start = record
                if not self._verified_pause(gcmd, native_first=True):
                    self._interrupted_start = None
                    raise gcmd.error("%s. The print could NOT be paused; erroring out instead." % exc)
                gcmd.respond_raw("!! %s. %s was interrupted there: its remaining start-up (heating, purge) "
                                 "did not run. Fix the cause and RESUME: %s will be re-run from the start."
                                 % (exc, name, name))
                return
            finally:
                self._start_boundary = outer
            record = self._interrupted_start
            if record is not None and record["macro"] == name and record["job"] == self._job_identity():
                self._interrupted_start = None                # the replay completed
        return handler

    def _install_start_macro_boundaries(self):
        for name in getattr(self.adapter, "VENDOR_START_MACROS", ()):
            prev = self.gcode.register_command(name, None)
            if prev is None:
                logging.info("openace: %s is not registered; no start-macro boundary installed", name)
                continue
            self.gcode.register_command(name, self._make_start_macro_wrapper(name, prev),
                                        desc="openACE-wrapped %s (a refused selection pauses the print)" % name)

    def _replay_interrupted_start(self, gcmd):
        """RESUME after a start macro was interrupted: re-run it whole with its original parameters,
        inside the same boundary. True when it completed; False (with the reason reported) when the
        print must stay paused."""
        record = self._interrupted_start
        if record is None:
            return True
        if record["job"] != self._job_identity():
            self._interrupted_start = None                    # a different job: stale record
            return True
        if not getattr(self.adapter, "START_MACRO_RESTARTABLE", False):
            gcmd.respond_raw("!! openace: %s was interrupted at T%s (%s) and cannot be repeated on this "
                             "printer; cancel and restart the print" % (record["macro"], record["tool"], record["reason"]))
            return False
        if not record.get("replayed"):
            gcmd.respond_info("openace: re-running %s %s after the interrupted start-up" % (record["macro"], record["raw"]))
            try:
                self.gcode.run_script_from_command("%s %s" % (record["macro"], record["raw"]))
            except Exception as exc:
                gcmd.respond_raw("!! openace: %s failed while being re-run: %s; the print stays paused" % (record["macro"], exc))
                return False
            if self._interrupted_start is not None:          # the replay was interrupted again; it re-paused
                return False
        else:
            self._interrupted_start = None                   # only the state refresh is still owed
        after = getattr(self.printer_actions, "after_start_replay", None)
        if after is not None:
            try:
                after()
            except Exception as exc:
                # The start-up completed but the resume state is stale: keep the record so this RESUME
                # does not continue and the next one retries the refresh (the replay itself is done).
                self._interrupted_start = dict(record, replayed=True)
                gcmd.respond_raw("!! openace: could not refresh the resume state after %s: %s; the print stays paused"
                                 % (record["macro"], exc))
                return False
        return True

    def _register_abort_endpoint(self):
        """`openace/abort`: the interrupt path that does NOT go through the G-code stream (R28-amended).

        A tool change holds Klipper's G-code mutex for its whole duration, so a `CANCEL_PRINT` typed at a
        console or sent by a front end QUEUES BEHIND IT -- the same way a console command waits during an
        `M109` in stock Klipper. Webhooks endpoint callbacks run on the reactor and take no such lock
        (`klippy/webhooks.py`, the mechanism `pause_resume` uses for `pause_resume/cancel`), so an
        endpoint is the one ingress that can reach a change already in progress.

        **Limitation, stated plainly:** a stock `CANCEL_PRINT` submitted while a change is running is
        still queued behind it. Front ends (Moonraker, Orca, the touchscreen) should call this endpoint
        instead. Whether that is acceptable for release is a decision for the user before phase-3
        acceptance, not something openACE decides by being quiet about it.
        """
        webhooks = self.printer.lookup_object("webhooks", None)
        if webhooks is None:
            logging.warning("openace: no webhooks object; the only abort path is klippy:shutdown/M112")
            self.abort_endpoint = None
            return
        try:
            webhooks.register_endpoint("openace/abort", self._webhook_abort)
        except Exception as e:
            self.abort_endpoint = None
            logging.warning("openace: could not register the abort endpoint: %s", e)
            return
        self.abort_endpoint = "openace/abort"

    def _webhook_abort(self, web_request):
        """Runs on the reactor, holds no G-code mutex. Sets the flag the operation checks (R28)."""
        reason = web_request.get_str("reason", None) or "abort requested through openace/abort"
        requested = self.abort_operation(reason)
        web_request.send({"aborting": bool(requested), "reason": reason})

    def _assist_fault(self, reason):
        self.last_error = "buffer assist: " + reason
        if getattr(self, "_assist_pause_pending", False):
            return
        if self.lifecycle._print_state() == "paused":
            return                        # already paused: the fault is recorded, not re-announced
        self._assist_pause_pending = True
        def pause(eventtime):
            try:
                self._reconcile_print_state()
                if self.job_active and not self.printer.is_shutdown():
                    self._pause_print_for_fault(reason)
            finally:
                # Cleared only AFTER the pause handling: a failed assist-off on a
                # disconnected unit inside that handling must not schedule another pause.
                self._assist_pause_pending = False
        self.printer.get_reactor().register_async_callback(pause)

    def _pause_print_for_fault(self, reason):
        """An asynchronous filament fault (spool lost, assist error, link lost) pauses the print
        through the same verified path a failed swap uses, with the feed assist
        switched off while nothing pulls; the RESUME wrapper restores it."""
        self._fault_pause = reason
        try:
            if self.coordinator is not None:
                self.coordinator.stop_buffers("print paused: " + reason)
        except Exception as exc:
            logging.warning("openace: assist-off for the pause raised: %s", exc)
        gcmd = self.gcode.create_gcode_command("PAUSE", "PAUSE", {})
        if not self._verified_pause(gcmd):
            logging.error("openace: the print could not be paused after: %s", reason)

    def abort_operation(self, reason):
        """Stop an in-flight tool change. Every abort path comes here (R3-amended, R28-amended).

        Asks the operation to abort at its next settle AND cancels anything already in flight, so this
        works whether or not an operation is currently waiting.
        """
        if self.coordinator is None:
            return False
        # Raise the flag and invalidate queued motion; do NOT run the abort here. The operation aborts
        # itself at its next check, which is the only place that knows where it had got to. Aborting on
        # this thread would also clear the flag before the operation ever saw it -- and then the action
        # after the one in flight would run anyway (R37/R38).
        self.coordinator.request_abort(reason)
        if not self.coordinator._head_for_op:
            trial = self.coordinator.current_trial()
            if trial is not None:
                self.coordinator.qualify_abort(trial.id)
                self._sync_qualify_operation()
            else:
                self.coordinator.stop_buffers(reason)
        return bool(self.operation) or self.coordinator.has_aborting_operations()

    def _unit_blocked(self, destination):
        if destination.is_direct:
            return ""
        unit = self.units.get(destination.unit)
        if unit is None:
            return "openace: unit %s is not configured" % destination.unit
        if unit.replaced_reason:
            return unit.replaced_reason
        if unit.status != "ready":
            return "openace: unit %s is %s: %s" % (destination.unit, unit.status,
                                                   unit.error or "not connected")
        return ""

    def cmd_SELECT(self, gcmd):
        self._select(gcmd, gcmd.get_int("TOOL"))

    def cmd_ROLLBACK_ASSIST_ON(self, gcmd):
        if self.coordinator is None:
            gcmd.respond_info("openace: no coordinator; rollback assist not armed")
            return
        why = self.coordinator.rollback_assist_on()
        gcmd.respond_info("openace: %s" % (why or "rollback assist armed for the tip-shape pulls"))

    def _prepare_resume(self, gcmd):
        """Everything a print needs from openACE before it may continue after a pause, in order:
        a dropped unit comes back; stop/assist obligations and the RELEVANT head are reconciled
        (unrelated heads' questions stay visible but do not block); the tool the print is on is
        re-selected, which reloads an emptied head and restarts the feed assist. Returns False (with
        the reason reported and the retry kept) when the print must stay paused. Never raises."""
        coordinator = self.coordinator
        if coordinator is None or self.routing is None:
            return True                                   # nothing of ours to prepare
        try:
            self._reconcile_print_state()
            # An automatic reopen may be underway: a unit can read connected
            # while its identification and driver handoff are still pending. Give every pending
            # reopen its deadline before judging the link or starting another.
            deadline = self.reactor.monotonic() + self.runtime.REOPEN_DEADLINE_S
            while any(getattr(rt, "_auto_reopen_pending", False) for rt in self.units.values()) \
                    and self.reactor.monotonic() < deadline:
                self.bridge.pump()
            down = [uid for uid, rt in sorted(self.units.items())
                    if rt.driver is not None and not rt.driver.snapshot().connected]
            if down:
                self._reconnect_units(gcmd)
                still = [uid for uid in down if not self.units[uid].driver.snapshot().connected]
                if still:
                    gcmd.respond_raw("!! openace: unit %s is still disconnected; check its USB cable and resume again"
                                     % ", ".join(still))
                    return False
            self.routing.refresh()
            paused = getattr(coordinator, "paused", None)
            tool = paused["tool"] if paused else self._current_tool
            d = resolve(int(tool), self._job_map, self.store.default_map) if tool is not None else None
            report = coordinator.recover(d.head if d is not None else None)
            for line in report.applied:
                gcmd.respond_info("openace: %s" % line)
            if not report.ok:
                gcmd.respond_raw("!! openace: recovery incomplete; the print stays paused: %s" % "; ".join(report.questions))
                return False
            if paused:
                coordinator.resume()                      # the retry is ours now
            if self._interrupted_start is not None:
                # The start macro never finished: re-run it (it selects the tool itself) instead of a
                # bare re-select that would skip the rest of the start-up.
                self._resuming = True
                try:
                    return self._replay_interrupted_start(gcmd)
                finally:
                    self._resuming = False
            if tool is None:
                return True
            gcmd.respond_info("openace: re-selecting T%s before resuming" % tool)
            self._resuming = True
            try:
                ok = self._select(gcmd, int(tool), stream=True)
            finally:
                self._resuming = False
            if not ok:
                gcmd.respond_raw("!! openace: T%s could not be restored; the print stays paused" % tool)
                return False
            self._fault_pause = None
            return True
        except Exception as exc:
            logging.exception("openace: resume preparation failed")
            gcmd.respond_raw("!! openace: resume preparation failed (%s: %s); the print stays paused" % (type(exc).__name__, exc))
            return False

    def cmd_UNLOAD(self, gcmd):
        """Operator (2026-09-20): a spool change needs an unload that is not half of a swap. The
        vendor screen's unload cannot be used once openACE owns the T commands (its "extruder N"
        sends T<n-1>, which openACE maps to a virtual tool)."""
        head = gcmd.get("HEAD")
        if head not in self.store.topology.heads:
            raise gcmd.error("openace: unknown head %s" % head)
        self._unload_head_command(gcmd, head, bool(gcmd.get_int("TO_UNIT", 0)), "OPENACE_UNLOAD")

    def _unload_head_command(self, gcmd, head, to_unit, name):
        """The guards and cleanup every unload entry shares (OPENACE_UNLOAD, the vendor unload
        macros on an ACE-fed head): print not running, driver present, motion enabled, no other
        operation in flight."""
        self._reconcile_print_state()
        if self.job_active and self.lifecycle._print_state() != "paused":
            raise gcmd.error("openace: %s is refused while a print is running" % name)
        if self.coordinator is None or self.routing is None:
            raise gcmd.error("openace: no ACE driver loaded")
        if self.operation is not None:
            raise gcmd.error("openace: %s is in progress; wait for it to finish" % self.operation)
        self.operation = "unload %s" % head
        try:
            outcome = self.routing.unload(head, to_unit)
        finally:
            self.operation = None
        if not outcome.ok:
            self.heater.failed_standby(gcmd, head, False)
            raise gcmd.error("openace: unloading %s failed at %s: %s. Run OPENACE_RECOVER before printing resumes."
                             % (head, outcome.stage, outcome.reason))
        gcmd.respond_info("openace: %s unloaded%s" % (head, (" (%s)" % outcome.reason) if outcome.reason else ""))

    def cmd_RECOVER(self, gcmd):
        """Reconcile loaded state against evidence, and resolve unconfirmed stops (R26).

        Deliberately allowed while a stop is unresolved: resolving one is what this command is FOR, and
        refusing it there would leave the operator with no way forward. `CONFIRM=1` is how the operator
        supplies the evidence openACE cannot obtain -- which destination is actually loaded -- and it is
        refused without a destination, because "confirmed" with nothing named confirms nothing.
        """
        if self.coordinator is None or self.routing is None:
            raise gcmd.error("openace: no ACE driver loaded; there is nothing to reconcile against")
        if gcmd.get_int("CLEAR_PAUSE", 0):
            paused = getattr(self.coordinator, "paused", None) if self.coordinator is not None else None
            if paused:
                self.coordinator.resume()
                gcmd.respond_info("openace: pause cleared without retry (was: %s during %s)" % (paused["reason"], paused["stage"]))
            else:
                gcmd.respond_info("openace: not paused")
            return
        if gcmd.get("FORGET", None) is not None:
            if gcmd.get("FORGET") != "1" or any(gcmd.get(k, None) is not None for k in ("CONFIRM", "UNIT", "SLOT")):
                raise gcmd.error("openace: FORGET requires literal FORGET=1 and HEAD only")
            self._reconcile_print_state()
            if self.job_active or self.operation is not None:
                raise gcmd.error("openace: FORGET requires no active job or operation")
            head = gcmd.get("HEAD")
            self.routing.refresh()
            why = self.coordinator.forget_head(head)
            self.state_revision += 1
            if why:
                raise gcmd.error("openace: %s" % why)
            # Codex review 2026-09-20: an explicit FORGET is an operator statement and must survive a
            # restart; only the session-level unknowns (disconnect, cancel) are kept off the disk.
            if self.persistence == "ok" and not self.editor.read_only_reason:
                try:
                    self._persist_candidate(self.store.to_literal(), self.store.config_revision)
                except Exception as e:
                    self.last_error = "openace: FORGET for %s could not be saved: %s" % (head, e)
                    logging.warning("%s", self.last_error)
            gcmd.respond_info("openace: head %s marked UNKNOWN; no filament position inferred" % head)
            return
        self._reconnect_units(gcmd, gcmd.get("UNIT", None))
        head = gcmd.get("HEAD", None)
        confirm = None
        if gcmd.get_int("CONFIRM", 0):
            if head is None:
                raise gcmd.error("openace: CONFIRM=1 needs HEAD= (and UNIT=/SLOT= for an ACE slot): "
                                 "openACE will not record a confirmation that names no destination")
            unit, slot = self._destination_args(gcmd)
            confirm = Destination(head, unit, slot)
            if not self.store.topology.has_destination(confirm):
                raise gcmd.error("openace: %s is not a wired destination" % confirm)
        report = self.routing.recover(head, confirm)
        self._sync_qualify_operation()           # recovery may have closed a qualification trial
        for line in report.applied:
            gcmd.respond_info("openace: %s" % line)
        if not report.ok:
            raise gcmd.error("openace: recovery incomplete: %s" % "; ".join(report.questions))
        self.state_revision += 1
        gcmd.respond_info("openace: recovery complete")

    def cmd_ACE_RETRACT(self, gcmd):
        self._reconcile_print_state()
        if self.job_active and self.lifecycle._print_state() != "paused":
            # Operator (2026-09-20): a PAUSED print is exactly when the operator needs this tool to
            # put a filament right before RESUME; only a print that is actually running refuses.
            raise gcmd.error("openace: ACE-only retract refused while a print is running (pause it first)")
        if self.operation is not None:
            raise gcmd.error("openace: %s is in progress" % self.operation)
        if self.coordinator is None or self.routing is None:
            raise gcmd.error("openace: runtime not ready")
        if set(gcmd.get_command_parameters()) - {"UNIT", "SLOT", "MM", "CONFIRM"}:
            raise gcmd.error("openace: expected UNIT SLOT MM CONFIRM only")
        if gcmd.get("CONFIRM", None) != "1":
            raise gcmd.error("openace: CONFIRM=1 is required")
        unit = gcmd.get("UNIT")
        slot = gcmd.get_int("SLOT", minval=0)
        mm = gcmd.get_int("MM", minval=1, maxval=1500)
        self.operation = "ACE-only retract"
        try:
            self.routing.refresh()
            result = self.coordinator.ace_retract(unit, slot, mm, confirm=True)
        finally:
            self.operation = None
        if not result["ok"]:
            raise gcmd.error("openace: " + result["reason"])
        gcmd.respond_info("openace: %s:%d retract commanded %d mm, observed %g mm; "
                         "stop confirmed; head state unknown, assess before loading"
                         % (unit, slot, mm, result["actual_mm"]))

    def cmd_ASSIST_OFF(self, gcmd):
        self._reconcile_print_state()
        if self.job_active:
            raise gcmd.error("openace: assist-off refused during active/unestablished print")
        if self.operation is not None:
            raise gcmd.error("openace: %s is in progress" % self.operation)
        if self.coordinator is None:
            raise gcmd.error("openace: runtime not ready")
        self.operation = "assist off"
        try:
            reason = self.coordinator.assist_off(gcmd.get("HEAD"))
        finally:
            self.operation = None
        if reason:
            raise gcmd.error("openace: " + reason)
        gcmd.respond_info("openace: assist off; filament record retained. Select the head again before printing to restore assist.")

    # ----------------------------------------------------------------- capture qualification
    QUALIFY_STAGES = ("rollback_begin", "rollback_pull", "rollback_end", "unload_begin", "unload_pair", "unload_finish", "unload_more", "begin", "clear", "advance", "pair", "resume", "assist_begin", "assist_pull", "assist_end", "stop", "cleanup", "resolve", "abort")
    QUALIFY_MOVE_STAGES = ("rollback_begin", "rollback_pull", "unload_begin", "unload_pair", "unload_finish", "unload_more", "begin", "clear", "advance", "pair", "resume", "assist_begin", "assist_pull", "cleanup")

    MEASURE_STAGES = ("measure_begin", "measure_reference", "measure_retract", "measure_probe",
                      "measure_withdraw", "measure_confirm_withdraw", "measure_advance", "measure_result")

    def _cmd_measure(self, gcmd, stage):
        """Supervised measurement only. No token, map, or loaded-state inference."""
        allowed = {"STAGE", "TRIAL"}
        if stage == "measure_begin":
            allowed = {"STAGE", "UNIT", "SLOT", "PROBE_UNIT", "PROBE_SLOT", "CONFIRM",
                       "ACE_LIMIT", "PROBE_LIMIT", "REFERENCE_LIMIT", "GRANULARITY", "MARGIN"}
        elif stage in ("measure_retract", "measure_advance"):
            allowed |= {"MM", "CONFIRM"}
        elif stage == "measure_probe":
            allowed |= {"CONFIRM", "MODE", "PROBE_TIME_S", "QUALIFY_ASSIST_ARRIVAL"}
        elif stage == "measure_withdraw":
            allowed |= {"MM", "CONFIRM"}
        elif stage == "measure_confirm_withdraw":
            allowed |= {"CONFIRM", "RESULT"}
        else:
            allowed |= {"CONFIRM"}
        extra = set(gcmd.get_command_parameters()) - allowed
        if extra:
            raise gcmd.error("openace: %s does not accept %s" % (stage, ", ".join(sorted(extra))))
        if self.coordinator is None or self.routing is None:
            raise gcmd.error("openace: no ACE driver loaded")
        if self._require_established(gcmd):
            return
        if self.job_active:
            raise gcmd.error("openace: measurement never runs during a print; stop/abort remain available")
        confirmation = gcmd.get("CONFIRM", None)
        if "CONFIRM" in allowed and confirmation != "1" and (stage != "measure_withdraw" or confirmation is not None):
            raise gcmd.error("openace: %s requires literal CONFIRM=1" % stage)
        kwargs = {"confirm": confirmation == "1"}
        if stage == "measure_begin":
            if self.operation is not None:
                raise gcmd.error("openace: %s is in progress" % self.operation)
            kwargs.update(unit=gcmd.get("UNIT"), slot=gcmd.get_int("SLOT", minval=0),
                          probe_unit=gcmd.get("PROBE_UNIT"), probe_slot=gcmd.get_int("PROBE_SLOT", minval=0),
                          ace_limit=gcmd.get_int("ACE_LIMIT", 1000, minval=1, maxval=1000),
                          probe_limit=gcmd.get_int("PROBE_LIMIT", minval=1, maxval=1200),
                          reference_limit=gcmd.get_int("REFERENCE_LIMIT",
                              self.coordinator.config.feed_to_sensor_mm, minval=1,
                              maxval=self.coordinator.config.feed_to_sensor_mm),
                          granularity=gcmd.get_int("GRANULARITY", 5, minval=1, maxval=50),
                          margin=gcmd.get_int("MARGIN", minval=1, maxval=200))
            for uid, slot in ((kwargs["unit"], kwargs["slot"]),
                              (kwargs["probe_unit"], kwargs["probe_slot"])):
                head = self.store.topology.head_for_slot(uid, slot)
                if head is None:
                    raise gcmd.error("openace: %s:%s is not wired" % (uid, slot))
                blocked = self._unit_blocked(Destination(head, uid, slot))
                if blocked:
                    raise gcmd.error(blocked)
        else:
            kwargs["trial"] = gcmd.get_int("TRIAL", minval=1)
            if self.operation not in (None, "qualify #%d" % kwargs["trial"]):
                raise gcmd.error("openace: %s is in progress" % self.operation)
            if "MM" in allowed:
                kwargs["mm"] = gcmd.get_int("MM", minval=1, maxval=200 if stage == "measure_withdraw" else 50)
            if "RESULT" in allowed:
                kwargs["result"] = gcmd.get("RESULT")
            if stage == "measure_probe":
                kwargs["mode"] = gcmd.get("MODE", "assist").lower()
                if gcmd.get("PROBE_TIME_S", None) is not None:
                    kwargs["probe_time_s"] = gcmd.get_float("PROBE_TIME_S")
                if gcmd.get("QUALIFY_ASSIST_ARRIVAL", None) is not None:
                    gcmd.respond_info("openace: QUALIFY_ASSIST_ARRIVAL is no longer needed and is ignored")
        self.coordinator.qualification_guard = self._qualification_motion_refusal
        previous = self.operation
        self.operation = "qualification entry" if stage == "measure_begin" else previous
        try:
            outcome = self.routing.qualify(stage, **kwargs)
        finally:
            self.operation = previous
            self._sync_qualify_operation()
        self.state_revision += 1
        if not outcome.ok:
            raise gcmd.error("openace: measurement %s refused or failed: %s (trial state: %s)" %
                             (stage, outcome.reason, outcome.state))
        gcmd.respond_info("openace: qualification trial %s %s -> %s: %s" %
                          (outcome.trial, stage, outcome.state, outcome.reason))

    def cmd_QUALIFY(self, gcmd):
        """`OPENACE_QUALIFY` (plan 2026-09-18): the supervised capture qualification, one bounded
        commanded step per stage, with the guards split by what they protect.

        G-move stages (`begin`, `advance`, `pair`, `cleanup`) get the motion gate and the print
        lifecycle guard here, before the coordinator; `stop` and `abort` NEVER do -- they must work when
        a print has started or `motion_enabled` was turned off -- and `resolve` moves nothing. `begin`
        names the SOURCE slot (`UNIT=`/`SLOT=`; `HEAD=` is not accepted, the head is derived from the
        wiring) and reports the trial id; every later stage names `TRIAL=`. Nothing here writes
        `verified_actions`: the operator does, by hand, after assessing.
        """
        stage = str(gcmd.get("STAGE", "")).lower()
        if stage in self.MEASURE_STAGES:
            return self._cmd_measure(gcmd, stage)
        if stage not in self.QUALIFY_STAGES:
            raise gcmd.error("openace: STAGE must be one of %s, not %r" % (", ".join(self.QUALIFY_STAGES + self.MEASURE_STAGES),
                                                                            gcmd.get("STAGE", "")))
        if stage == "resume" and set(gcmd.get_command_parameters()) - {"STAGE", "TRIAL"}:
            raise gcmd.error("openace: resume accepts only TRIAL (no MM)")
        if stage == "resume":
            trial_id = gcmd.get_int("TRIAL")
            current = self.coordinator.current_trial() if self.coordinator else None
            why = self._qualification_motion_refusal()
            if why and current is not None and current.id == trial_id and current.state == "pair_pending":
                self.coordinator.qualify_stop(trial_id)
                self._sync_qualify_operation()
                raise gcmd.error("openace: resume discarded: " + why)
        reverse_params = {
            "rollback_begin": {"STAGE", "TRIAL", "CONFIRM"},
            "rollback_pull": {"STAGE", "TRIAL", "MM", "CONFIRM"},
            "rollback_end": {"STAGE", "TRIAL"},
            "unload_begin": {"STAGE", "UNIT", "SLOT", "TEMP", "LIMIT", "CONFIRM", "ACE_LIMIT"},
            "unload_pair": {"STAGE", "TRIAL", "MM"},
            "unload_more": {"STAGE", "TRIAL", "MM"},
            "unload_finish": {"STAGE", "TRIAL", "CONFIRM"},
        }
        if stage in reverse_params:
            extra = set(gcmd.get_command_parameters()) - reverse_params[stage]
            if extra:
                raise gcmd.error("openace: %s does not accept %s" % (stage, ", ".join(sorted(extra))))
        if self.coordinator is None or self.routing is None:
            raise gcmd.error("openace: no ACE driver loaded; nothing can be qualified")
        if stage in self.QUALIFY_MOVE_STAGES:
            if self._require_established(gcmd):
                return
            if self.job_active:
                raise gcmd.error("openace: a print is active (%s); the capture qualification never moves "
                                 "filament during a print. STAGE=stop and STAGE=abort still work."
                                 % self.job.get("state", "established"))
        self.coordinator.qualification_guard = self._qualification_motion_refusal
        if stage in ("begin", "clear", "unload_begin"):
            if gcmd.get("HEAD", None) is not None:
                raise gcmd.error("openace: HEAD= is not accepted by begin/clear; name the source with UNIT= "
                                 "and SLOT=, the head is derived from the wiring")
            if gcmd.get("TRIAL", None) is not None:
                raise gcmd.error("openace: TRIAL= is not accepted by begin/clear; the command allocates the id and "
                                 "reports it")
            unit = gcmd.get("UNIT")
            slot = gcmd.get_int("SLOT", minval=0)
            head = self.store.topology.head_for_slot(unit, slot)
            if head is None:
                raise gcmd.error("openace: %s:%d is not a wired destination; begin names a source slot that "
                                 "feeds a head" % (unit, slot))
            blocked = self._unit_blocked(Destination(head, unit, slot))
            if blocked:
                raise gcmd.error(blocked)
            if self.operation is not None:
                raise gcmd.error("openace: %s is in progress; wait for it to finish" % self.operation)
            kwargs = {}
            if stage == "clear":
                if gcmd.get("CONFIRM", None) != "1":
                    raise gcmd.error("openace: clear requires literal CONFIRM=1")
                kwargs = {"confirm": True, "mm": gcmd.get_int("MM", minval=1, maxval=40)}
            if stage == "unload_begin":
                if gcmd.get("CONFIRM", None) != "1":
                    raise gcmd.error("openace: unload_begin requires literal CONFIRM=1")
                kwargs = {"confirm": True, "temp": gcmd.get_float("TEMP"),
                          "limit": gcmd.get_int("LIMIT", minval=1, maxval=200),
                          "ace_limit": gcmd.get_int("ACE_LIMIT", 200, minval=1, maxval=1000)}
            self.operation = "qualification entry"
            try:
                outcome = self.routing.qualify(stage, unit=unit, slot=slot, **kwargs)
            finally:
                self.operation = None
                self._sync_qualify_operation()
        else:
            trial = gcmd.get_int("TRIAL")
            if stage in self.QUALIFY_MOVE_STAGES and self.operation not in (None, "qualify #%d" % trial):
                raise gcmd.error("openace: %s is in progress; wait for it to finish" % self.operation)
            kwargs = {"trial": trial}
            if stage in ("advance", "pair", "assist_pull", "unload_pair", "unload_more", "rollback_pull"):
                kwargs["mm"] = gcmd.get_int("MM")
            if stage in ("cleanup", "resolve"):
                kwargs["confirm"] = bool(gcmd.get_int("CONFIRM", 0))
            if stage in ("unload_finish", "rollback_begin", "rollback_pull"):
                if gcmd.get("CONFIRM", None) != "1":
                    raise gcmd.error("openace: %s requires literal CONFIRM=1" % stage)
                kwargs["confirm"] = True
            if stage == "resolve":
                kwargs["result"] = gcmd.get("RESULT", "")
            outcome = self.routing.qualify(stage, **kwargs)
        self._sync_qualify_operation()
        self.state_revision += 1
        label = "qualification trial %s" % outcome.trial if outcome.trial is not None else "qualification"
        if not outcome.ok:
            raise gcmd.error("openace: %s %s refused or failed: %s (trial state: %s)"
                             % (label, stage, outcome.reason, outcome.state))
        gcmd.respond_info("openace: %s %s -> %s: %s" % (label, stage, outcome.state, outcome.reason))

    def _qualification_motion_refusal(self):
        self._reconcile_print_state()
        if self.printer.is_shutdown():
            return "printer is shut down"
        if self.job_active:
            return "a print is active; reverse motion refused"
        return ""

    def _reconnect_units(self, gcmd, only=None):
        if gcmd is None:
            gcmd = SimpleNamespace(respond_info=lambda msg: logging.info(msg))
        """Reopen every configured unit whose session closed while its port stayed present (D1).

        This runs FIRST, before any head is reconciled, because the rest of recovery is built on
        evidence it cannot obtain from a closed port: an unresolved stop is confirmed by a fresh status
        sample from the unit, and a head fed by a disconnected unit cannot be verified at all. Before
        this existed `OPENACE_RECOVER` ran head recovery against a unit that was never going to answer,
        and the only way back was a Klipper restart.

        Three things hold while it runs, and they are the whole reason it is a separate pass:

          * **Selections are blocked** (`self.operation`). An unresolved stop does not block the
            reconnect -- resolving it is what the reconnect is FOR -- so the barrier has to come from
            somewhere, and it is here (ruling 2).
          * **The driver handoff completes before head recovery.** `UnitRuntime.reopen` builds a NEW
            driver, and `_unit_ready` re-points the coordinator at it (C1). Reconciling heads against
            the old, closed driver would answer every question with "disconnected".
          * **Nothing interrupted is retried.** A feed or retract that was in flight when the cable came
            out is never reissued; the only thing sent to the reopened unit is the stop that recovery
            issues to obtain fresh evidence.
        """
        if only is not None and only not in self.units:
            raise gcmd.error("openace: no unit %r is configured" % only)
        names = [uid for uid in sorted(self.units) if only is None or uid == only]
        connected = dict((uid, bool(self.units[uid].driver
                                    and self.units[uid].driver.snapshot().connected))
                         for uid in sorted(self.units))
        if self.coordinator is not None:
            # Preserve old-driver stop obligations before a recovery reconnect replaces it.
            self.coordinator._unit_stop_refusal(*names)
        targets = [uid for uid in names if not connected[uid]]
        if not targets:
            return
        # Endpoints the units that ARE connected already hold. A reopen must not adopt one of them: a
        # port that moved while the cable was out belongs to whoever resolved it first (R9).
        claimed = dict((self.units[uid].candidate.device, uid) for uid in sorted(self.units)
                       if connected[uid] and self.units[uid].candidate is not None)
        # Restored, not cleared, on the way out: a qualification trial holds `operation` for its whole
        # life, and a recovery that reconnected a unit must hand it back as it found it.
        previous = self.operation
        self.operation = "reconnecting %s" % ", ".join(targets)
        try:
            for unit_id in targets:
                runtime = self.units[unit_id]
                done = {}
                started = runtime.reopen(
                    lambda ok, reason, uid=unit_id, box=done: (box.update(ok=ok, reason=reason),
                                                               self._unit_ready(uid, ok, reason))[0],
                    claimed=claimed)
                if not started:
                    gcmd.respond_info("openace: unit %s was not reopened: %s"
                                      % (unit_id, done.get("reason", "")))
                    continue
                deadline = self.reactor.monotonic() + self.runtime.REOPEN_DEADLINE_S
                while not done and self.reactor.monotonic() < deadline:
                    self.bridge.pump()
                if not done:
                    # The attempt is DISOWNED, not merely given up on. Left
                    # alive it could complete after this command returned and make a unit the operator
                    # was told is down quietly become ready, identity comparison and driver handoff
                    # included. Getting it back takes another OPENACE_RECOVER.
                    reason = ("unit %s did not answer the reopen in time (%.0f s); the attempt was "
                              "abandoned and the unit stays disconnected. Run OPENACE_RECOVER again to "
                              "try once more." % (unit_id, self.runtime.REOPEN_DEADLINE_S))
                    runtime.abandon_reopen(reason)
                    gcmd.respond_info("openace: %s" % reason)
                    continue
                if done.get("ok"):
                    # Never a loaded-state restoration (ruling 1): the link is back, and what is in the
                    # slots or at the heads is still unknown until the rest of recovery proves it.
                    claimed[runtime.candidate.device] = unit_id
                    gcmd.respond_info("openace: unit %s reopened and re-identified (%s)"
                                      % (unit_id, runtime.record.describe()))
                else:
                    gcmd.respond_info("openace: unit %s could not be reopened: %s"
                                      % (unit_id, done.get("reason", "")))
        finally:
            self.operation = previous

    # ------------------------------------------------- delegation to the extracted collaborators
    # Thin, by design: the bodies live in openace_lifecycle.py / openace_heater.py /
    # openace_publication.py, and these keep every call site (and every test that replaces one of these
    # names on the instance or the class) pointing at exactly one place.
    def _default_job(self):
        return self.lifecycle._default_job()

    def _clear_job(self, reason):
        # Lifecycle._clear_job is the single clear entry point and syncs routing itself (R27); every
        # other clear path (the finished/failed poll, CANCEL_PRINT, a failed start, OPENACE_JOB_CLEAR)
        # calls it directly, so this wrapper does not repeat the call.
        return self.lifecycle._clear_job(reason)

    def _sync_routing(self):
        """Push job state into the coordinator through the ONE seam (R27).

        Called at every boundary where provenance changes: job activate, job clear, OPENACE_JOB_MAP, and
        an expectations update. It resets per-head purge provenance, because a tool id from the previous
        job would otherwise index the new job's purge matrix -- the same number meaning a different
        filament.
        """
        if self.routing is not None:
            self.routing.sync_job()

    def _reconcile_print_state(self):
        return self.lifecycle._reconcile_print_state()

    def _mark_unestablished(self, print_state, detail=None):
        return self.lifecycle._mark_unestablished(print_state, detail)

    def _require_established(self, gcmd):
        return self.lifecycle._require_established(gcmd)

    def _install_lifecycle_hooks(self):
        return self.lifecycle._install_lifecycle_hooks()

    def _stop_lifecycle_poll(self, reason):
        return self.lifecycle._stop_lifecycle_poll(reason)

    def _print_state(self):
        return self.lifecycle._print_state()

    def _print_file(self):
        return self.lifecycle._print_file()

    def _normalize_print_file(self, filename):
        return self.lifecycle._normalize_print_file(filename)

    def _same_print_file(self, a, b):
        return self.lifecycle._same_print_file(a, b)

    def cmd_JOB_MAP(self, gcmd):
        result = self.lifecycle.cmd_JOB_MAP(gcmd)
        self._sync_routing()
        return result

    def cmd_JOB_CLEAR(self, gcmd):
        return self.lifecycle.cmd_JOB_CLEAR(gcmd)

    def _active_head(self):
        return self.heater.active_head()

    def _install_heater_wrappers(self):
        return self.heater.install()

    def _make_transport(self):
        return self.publication.make_transport()

    def _make_runner(self):
        return self.publication.make_runner()

    def _start_publication(self):
        return self.publication.start()

    def _stop_publication(self, reason):
        return self.publication.stop(reason)

    def _apply_publish_result(self, res):
        return self.publication.apply_result(res)

    def _arm_retry(self, delay):
        return self.publication.arm_retry(delay)

    # ----------------------------------------------------------------- Orca / AFC interop (2026-09-22)
    AFC_LANE_COMMANDS = ("SET_COLOR", "SET_MATERIAL")
    # Presence can also become UNKNOWN without an insert/remove edge (a stale or unreadable slot word), so
    # every unit event republishes; the publisher coalesces, and a projection is a handful of dict rows.
    # Device-reported events that mean a running print can no longer be trusted to continue. A slot
    # simply appearing or going is NOT here: an inactive slot changing must never disturb a print.
    _LATCHING_EVENT_KINDS = (EventKind.CONNECTION_LOST, EventKind.MOTION_FAULT, EventKind.ACTION_FAILED)
    _PUBLISH_EVENT_KINDS = None

    def _register_afc_lane_commands(self):
        """AFC's lane-keyed filament commands as an interop surface: Orca (and AFC-aware front ends)
        already send `SET_COLOR LANE=<lane_data key> COLOR=` and `SET_MATERIAL LANE=<key> MATERIAL=`.
        Declined, listed in status and never given a facade when
        another handler holds the name or a real AFC object exists."""
        blocked = {}
        if self.printer.lookup_object("AFC", None) is not None:
            blocked = {name: "an AFC object exists; the command belongs to AFC" for name in self.AFC_LANE_COMMANDS}
        to_register, declined = decide_command_registration(self.AFC_LANE_COMMANDS, self._registered_origins(), blocked)
        self.declined_commands.update(declined)
        for name, reason in sorted(declined.items()):
            logging.info("openace: not registering %s: %s", name, reason)
        for name in to_register:
            if name in self._openace_registered:
                continue
            if name == "SET_COLOR":
                self._register(name, self.cmd_SET_COLOR, "Set a lane's filament colour (AFC form: LANE=openace_tool_<n> COLOR=RRGGBB)")
            else:
                self._register(name, self.cmd_SET_MATERIAL, "Set a lane's filament material (AFC form: LANE=openace_tool_<n> MATERIAL=)")

    def _lane_destination(self, gcmd):
        tool, d, why = resolve_lane_key(gcmd.get("LANE"), self.store.default_map)
        if d is None:
            raise gcmd.error("openace: %s" % why)
        return tool, d

    def cmd_SET_COLOR(self, gcmd):
        tool, d = self._lane_destination(gcmd)
        if not (gcmd.get("COLOR", "") or "").strip():
            raise gcmd.error("openace: COLOR is required (RRGGBB without the hash: Klipper drops everything after a #)")
        self._apply(gcmd, self._editor_call(gcmd, self.editor.patch_filament, d.head, d.unit, d.slot, None,
                                            gcmd.get("COLOR"), bool(gcmd.get_int("OVERRIDE", 0)), False))

    def cmd_SET_MATERIAL(self, gcmd):
        tool, d = self._lane_destination(gcmd)
        extras = [k for k in ("DENSITY", "DIAMETER", "EMPTY_SPOOL_WEIGHT") if gcmd.get(k, None) is not None]
        if extras:
            gcmd.respond_info("openace: %s ignored (openACE does not track %s)" % (", ".join(extras), ", ".join(extras).lower()))
        self._apply(gcmd, self._editor_call(gcmd, self.editor.patch_filament, d.head, d.unit, d.slot,
                                            gcmd.get("MATERIAL"), None, bool(gcmd.get_int("OVERRIDE", 0)), False))

    def _watch_unit_for_publication(self, driver):
        """Slot presence and connection changes alter lane_data rows without any config revision:
        republish (coalesced) from the reactor thread when the driver reports one."""
        if getattr(driver, "_openace_publication_watch", None) is self:
            return
        def on_event(ev, host=self):
            # C4: a fault the DEVICE reports asynchronously, while a print is running, is latched for the
            # next checkpoint. Nothing raises here: this is a driver thread, not the macro's greenlet.
            if host.job_active and ev.kind in host._LATCHING_EVENT_KINDS and host._fault_concerns_print(ev):
                host.reactor.register_async_callback(
                    lambda et, ev=ev: host._latch_fault(host._fault_for_event(ev), getattr(ev, "session", None)))
            if host._PUBLISH_EVENT_KINDS is None or ev.kind in host._PUBLISH_EVENT_KINDS:
                host.reactor.register_async_callback(lambda et: host._publish())
        try:
            driver.subscribe(on_event)
            driver._openace_publication_watch = self
        except Exception:
            logging.exception("openace: could not watch unit events for publication")

    def _publication_presence(self):
        presence = {}
        for unit_id, rt in self.units.items():
            driver = getattr(rt, "driver", None)
            if driver is None:
                continue
            try:
                snap = driver.snapshot()
            except Exception:
                continue
            for slot in snap.slots:
                presence["%s:%d" % (unit_id, slot.index)] = slot.present if snap.connected else None
        return presence

    def _publish(self):
        return self.publication.publish()


def load_config(config):
    return OpenACE(config)
