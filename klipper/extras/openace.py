"""openACE Klipper extra: binds the pure-Python openace core into klippy (spec sections 2-4).

This file is the only place that touches Klipper objects. Everything it decides is decided by a pure
function in openace/binding/ or openace/model/; this module translates, registers and marshals threads.
"""
import copy
import functools
import importlib
import importlib.util
import json
import logging
import math
import time
import weakref
import re
from types import SimpleNamespace
import os
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
_ROOT = os.path.realpath(os.path.join(_HERE, "..", ".."))


def _load_core_package():
    """The `openace` package from this checkout (REL-02: Klipper loads this file through ONE link,
    resolved above). Loaded by its own location, never by putting the checkout root on sys.path, so
    the checkout's other top-level directories (config/, scripts/, install/ ...) can never be imported
    by name as if they were code. Its submodules resolve through the package's own __path__."""
    if "openace" in sys.modules:
        return sys.modules["openace"]
    package = os.path.join(_ROOT, "openace")
    init = os.path.join(package, "__init__.py")
    if not os.path.isfile(init):
        return importlib.import_module("openace")       # a development layout: whatever sys.path has
    spec = importlib.util.spec_from_file_location("openace", init, submodule_search_locations=[package])
    module = importlib.util.module_from_spec(spec)
    sys.modules["openace"] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop("openace", None)
        raise
    return module


core = _load_core_package()
if getattr(core, "__file__", "").replace("\\", "/").endswith("extras/openace.py"):
    raise ImportError("openace core package not found on sys.path; run install/install.sh")

from openace.binding.commands import CORRUPT_STATE, NO_PERSISTENCE, Editor, EditError, resolve_lane_key  # noqa: E402
from openace.binding.unit_settings import UnitSettingsEditor
from openace.binding.commands import EditResult as _UnitEditResult
from openace.binding.ui_status import UiPublication, build_ui, same_filament_source, source_key, user_text
from openace.domain.purge_rule import is_clear, opaque_part                        # noqa: E402
from openace.binding.progress_status import ID_PATTERN, PHASE_STEPS, Progress, step_words
from openace.binding.config_model import ConfigError, build_topology, parse_config, parse_paths, parse_unload_modes   # noqa: E402
from openace.binding.target import FILAMENT_ROLES, resolve_target                    # noqa: E402
from openace.binding.refusal import RAISE, UNWIND, UNWIND_UNPROTECTED, decide                  # noqa: E402
from openace.binding.resume import ResumeTransaction                                      # noqa: E402
from openace.binding.suspension import NativeSuspension                                   # noqa: E402
from openace.interfaces.faults import (OpenACEFault, FILAMENT_ABSENT, MOTION_UNRESOLVED, SELECTION_FAILED, INTERNAL_ERROR, ROUTING_UNKNOWN,  # noqa: E402
                                       UNIT_COMMUNICATION, RETRY_AFTER_FIX, RETRY_AFTER_RECOVERY, RETRY_NEVER,
                                       STRICTNESS as _STRICTER)
from openace.interfaces.types import (EventKind, OpResult, STOP_FAILED, STOP_NOT_ADMITTED,   # noqa: E402
                                      STOP_WRITTEN)
from openace.binding.ownership import (ORIGIN_OPENACE, ORIGIN_OTHER, decide_command_registration,  # noqa: E402
                                       ORIGIN_VENDOR, Ownership, VendorMacro,
                                       decide_ownership)
from openace.binding.start_parsers import SlicerExpectations                          # noqa: E402
from openace.model.expectations import selection_temperature                         # noqa: E402
from openace.model.labels import (apply_label_params, next_free_letter, relabel_units,  # noqa: E402
                                  slot_label, unit_title)
from openace.model.persistence import PersistenceError
from openace.model.unit_settings import DEFAULT_FEEDER_HOLD_MM
from openace.binding.state_store import StateStore                                   # noqa: E402
from openace.binding.status import blocked_tools, build_status, hand_loaded_heads                                     # noqa: E402
from openace.binding.unit_identity import overlay_unit                              # noqa: E402
from openace.binding.unit_views import UnitViews                                    # noqa: E402
from openace.binding.section_reuse import reuse_equal_sections                      # noqa: E402
from openace.drivers.runtime import AceConfig, MOTION_AFTER_STOP_FAULT               # noqa: E402
from openace.drivers.sensor_log import INTERVAL_S as SENSOR_LOG_INTERVAL_S, MINUTES as SENSOR_LOG_MINUTES  # noqa: E402
from openace.interfaces.printer import PrinterHead, PrinterHeads, missing_printer_methods  # noqa: E402
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad                  # noqa: E402
from openace.model import drying                                                    # noqa: E402
from openace.model import drying_plan                                               # noqa: E402
from openace.drivers.profiles import HumidityReading                                # noqa: E402
from openace.model.labels import assign_unit_letters, slot_words                             # noqa: E402
from openace.model.maps import JobMap, resolve                                               # noqa: E402
from openace.model.topology import DEFAULT_UNIT_SLOTS, Destination                                       # noqa: E402
from openace.coordinator.tip_shaping import default_tip_book                       # noqa: E402
from openace.coordinator.motion_executor import MotionExecutor                       # noqa: E402
from openace.coordinator.select import ALREADY_LOADED                              # noqa: E402

STATE_KEY = "openace_state"
# The option lists live in config_model so the installer can read them without klippy (REL-02).
UNBOUND_RETRY_S = 10.0   # how often a unit that was absent at start is looked for
# Unit-is-its-UID 1.1: while a unit with a firmware UID is absent, ports held by no connected unit are
# identified again this often (no motion), to find an ACE swapped behind an unchanged cable.
PORT_RECHECK_S = 30.0
# OPENACE_UNIT_ADOPT identifies the attached ACE first: waiting for another opener and the
# identification share ADOPT_IDENTIFY_S, then up to ADOPT_REAP_S for its connection to end. A screen's
# request times out at 15 s (WM+), so the worst case stays under 12 s.
ADOPT_IDENTIFY_S = 10.0
ADOPT_REAP_S = 1.5
# Read on the screen: no tty path, no unit id (A1 review 9).
WAITING_FOR_PORT = "waiting: another ACE is being identified on its USB connection"


def _unit_order(unit_id):
    """Unit ids in numeric order: ace2 before ace10 (A1 review 8)."""
    match = re.match(r"^(.*?)(\d+)$", str(unit_id))
    return (match.group(1), int(match.group(2)), "") if match else (str(unit_id), -1, str(unit_id))


def key_alive(sessions):
    """Whether any of these sessions still has a thread running."""
    return any(session.pending_termination() for session in (sessions or ()))


def _tty_stamps(fingerprint):
    """{tty name: sysfs inode} from an inventory fingerprint (its first part), or {}."""
    try:
        return dict(fingerprint[0])
    except Exception:
        return {}
# How often the attached USB devices are listed for units nobody has added yet (a few sysfs reads).
CANDIDATE_SCAN_S = 10.0
SETTLE_HEADS_S = 3.0    # after ready, before an unrecorded head is read: a switch's first report can lag ready
from openace.binding.config_model import MAIN_KEYS, HEAD_KEYS, UNIT_KEYS, PATH_KEYS, SECTION_KEYS  # noqa: E402


def sweep_unknown_options(config):
    """Read every option of every `openace*` section that this version does not use, so Klipper's
    start-up check (configfile.py:294-313) does not refuse the config; return them as sorted
    (section name, option) pairs. `get` only marks the option read (configfile.py:41-42): the value is
    never parsed, so a malformed stale value cannot raise either. A section of a type openACE does not
    know is swept whole. An EMPTY section has nothing to read and still stops Klipper."""
    ignored = []
    for sec in config.get_prefix_sections("openace"):
        name = sec.get_name()
        known = SECTION_KEYS.get(name.split()[0], ())
        for option in sec.get_prefix_options(""):
            if option.lower() in known:
                continue
            sec.get(option, None)
            ignored.append((name, option.lower()))
    return sorted(set(ignored))


def marked_hold_resume_macros(printer):
    """Names of the gcode_macros a screen marked as its hold resume (`variable_openace_hold_resume:
    True`), upper-cased as G-code commands, in a stable order. `lookup_objects("gcode_macro")` also
    returns the bare `gcode_macro` module object (klippy.py:82-90), which has no `variables`: skipped.
    A macro made with `rename_existing` is matched by its own section name, the command the screen
    sends; the renamed original is never matched."""
    names = []
    for name, obj in printer.lookup_objects("gcode_macro"):
        variables = getattr(obj, "variables", None)
        if not isinstance(variables, dict) or variables.get("openace_hold_resume") is not True:
            continue
        parts = str(name).split(None, 1)
        if len(parts) == 2 and parts[0] == "gcode_macro":
            names.append(parts[1].strip().upper())
    return tuple(sorted(set(names)))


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



def _with_next_step(reason, step):
    """RB-25C §3.0.4: `reason`, ended with `step` unless it already ends with its own next step (hardware
    2026-12-07: "... then try again. Try again."). One sentence end, never two."""
    text = str(reason or "").rstrip().rstrip(".").rstrip()
    tail = text.lower()[-40:]
    if tail.endswith("try again") or tail.endswith("press resume") or "resume to try again" in tail:
        return text + "."
    return "%s. %s" % (text, step)

class _ToolMaps:
    """In-process port for a screen: `apply(expected_revision, changes)` commits several tool rows as
    one edit. Returns {"ok", "state": "committed"|"refused", "reason", "config_revision"}."""

    def __init__(self, host):
        self._host = host

    def apply(self, expected_revision, changes):
        host = self._host
        if host.operation is not None:
            result_ok, message, code = False, "%s is in progress; wait for it to finish" % host.operation, "busy"
        else:
            result = host.editor.map_tools(expected_revision, changes)
            result_ok, message, code = result.ok, result.message, result.code
            if result_ok:
                host.state_revision += 1
                host._publish()
        # `code`: "stale_revision" and "busy" are refusals decided before anything is built, written
        # or queued, so the same edit may be sent again against the current revision.
        return {"ok": bool(result_ok), "state": "committed" if result_ok else "refused",
                "reason": "" if result_ok else message, "code": "" if result_ok else (code or "refused"),
                "config_revision": host.store.config_revision}

    def assign_slots(self, expected_revision, changes):
        """Slot -> head assignments as one edit; openACE picks the tool numbers. Rows
        {"unit", "slot", "head"} (head None unassigns). Same result shape as `apply`."""
        host = self._host
        if host.operation is not None:
            result_ok, message, code = False, "%s is in progress; wait for it to finish" % host.operation, "busy"
        else:
            result = host.editor.assign_slots(expected_revision, changes)
            result_ok, message, code = result.ok, result.message, result.code
            if result_ok:
                host.state_revision += 1
                host._publish()
        # `code`: "stale_revision" and "busy" are refusals decided before anything is built, written
        # or queued, so the same edit may be sent again against the current revision.
        return {"ok": bool(result_ok), "state": "committed" if result_ok else "refused",
                "reason": "" if result_ok else message, "code": "" if result_ok else (code or "refused"),
                "config_revision": host.store.config_revision}

    def adopt_unit(self, expected_revision, request):
        """Register a newly attached unit, name it and assign its slots as ONE commit, or nothing.
        `request`: {"usb_serial" | "usb_path", "name", "slots": [{"slot", "head"}, ...]}. Same result
        shape as `apply`, plus "unit": the id openACE chose (None when refused)."""
        host = self._host
        unit_id = None
        if host.operation is not None:
            result_ok, message, code = False, "%s is in progress; wait for it to finish" % host.operation, "busy"
        elif getattr(host, "job_active", False):
            # Decided here, before anything is built: a print in progress is "busy", not a fault of
            # the request, so a screen can tell "try again later" from "this cannot be adopted".
            result_ok, message, code = False, "a print is in progress; adopt the unit when it has finished", "busy"
        else:
            result, unit_id = host._adopt_unit(expected_revision, request)
            result_ok, message, code = result.ok, result.message, result.code
            if result_ok:
                host.state_revision += 1
                host._publish()
        return {"ok": bool(result_ok), "state": "committed" if result_ok else "refused",
                "reason": "" if result_ok else host._relabel(message),
                "code": "" if result_ok else (code or "refused"),
                "config_revision": host.store.config_revision,
                "unit": unit_id if result_ok else None,
                # What was done, in words; on success it also carries "... unavailable: <why>" when the
                # unit was saved but could not be opened, which "committed" alone would hide.
                "detail": host._relabel(message)}


class _EditorLookup:
    """Klipper object `openace_editor`: rebuilt only when an input moves, and its revision bumped only
    when the rebuilt content differs (REL-04 F2b)."""

    def __init__(self, host):
        self._host, self._cached = host, None

    def get_status(self, eventtime=None):
        host = self._host
        host.cost_report.counters.add("status_reads.openace_editor")
        try:
            self._cached = host._editor_state()
        except Exception:
            logging.exception("openace: editor lookup could not be built")
            return self._cached or {"schema": 1, "revision": 0}
        return self._cached


class _MacroFacade:
    """What a front end sees for a Python-registered openACE command (see _publish_macro_facade)."""
    def __init__(self, name, desc):
        self.alias, self.cmd_desc, self.variables = name, desc, {}

    def get_status(self, eventtime):
        return dict(self.variables)


# Marks a value `_json_safe` removed from printer status.
_DROPPED = object()
# Exactly these types (not subclasses) are JSON leaves `_json_safe` returns as they are.
_JSON_LEAF_TYPES = frozenset((str, bool, int, float, type(None)))


class OpenACE:
    @property
    def _pending_fault(self):
        return self.resume_transaction.latch

    @_pending_fault.setter
    def _pending_fault(self, value):
        self.resume_transaction.latch = value

    @property
    def _interrupted_start(self):
        return self.resume_transaction.replay

    @_interrupted_start.setter
    def _interrupted_start(self, value):
        self.resume_transaction.replay = value

    @property
    def _current_tool(self):
        """The tool openACE last selected, in or out of a print. It outlives a print, so it says what
        was selected last and never what a later print needs: resume decisions read `_print_tool`."""
        return self.__dict__.get("_selected_tool")

    @_current_tool.setter
    def _current_tool(self, value):
        self.__dict__["_selected_tool"] = value
        # A selection made in this print, or by a person before it started, is this print's tool
        # until the print ends; `forget_print_tool` drops it when a print ends.
        self._print_tool = value

    def forget_print_tool(self):
        """A print ended: what it selected is not the next print's resume intent
        (a paused print that had run no T command was resumed by re-selecting the previous print's
        tool, which is the wrong filament whenever the two prints differ)."""
        self._print_tool = None

    def _tool_for_destination(self, d):
        """The print's tool number for a slot or a hand-fed head, through this print's map."""
        if d is None:
            return None
        for tool in range(int(getattr(self.store.default_map, "max_tools", 32))):
            if resolve(tool, self._job_map, self.store.default_map) == d:
                return tool
        return None

    def _resume_tool(self):
        """The tool this print must have when it continues: the one it selected itself, or else the
        tool for what its active head is recorded as holding from a unit (or as having held while a
        change was cut short). Never another print's selection and never a guess (review 2026-11-29: with neither, a
        print resumed with an empty head)."""
        if self._print_tool is not None:
            return self._print_tool
        head = self._active_head()
        if head is None:
            return None
        try:
            load = self.store.loaded.get(head)
        except Exception:
            return None
        d = getattr(load, "destination", None)
        if d is not None and d.is_direct:
            # A hand-fed head has nothing for openACE to re-establish: its sensor decides, and the
            # printer's own resume continues the print (AUD-05 D2).
            return None
        return self._tool_for_destination(d)

    def _derived_resume_tool(self):
        """(tool, derived): `_resume_tool()`, and whether it only came from the head record because
        the print has selected nothing itself. A derived target gives way to a selection a person
        makes while the print is paused (AUD-05 D1)."""
        tool = self._resume_tool()
        return tool, tool is not None and self._print_tool is None

    def _active_head_unmounted(self):
        """The active head when the printer reports it not mounted, else None. No reading is no
        verdict (the printer's own resume then decides, as before)."""
        head = self._active_head()
        if head is None or self.printer_actions is None:
            return None
        try:
            mounted = self.printer_actions.snapshot().mounted.get(head)
        except Exception:
            return None
        return head if mounted is False else None

    def _active_head_reads_empty(self):
        """True only when the active head's own sensor reads clear right now."""
        head = self._active_head()
        if head is None or self.printer_actions is None:
            return False
        try:
            return self.printer_actions.read_presence(head) is False
        except Exception:
            return False

    @property
    def last_error(self):
        return getattr(self, "_last_error", None)

    @last_error.setter
    def last_error(self, value):
        self._last_error = value
        self.error_revision = getattr(self, "error_revision", 0) + 1
        # Most writers describe storage, identity or setup warnings. A recovery transaction may
        # acknowledge only an error explicitly attached to its filament recovery scope.
        self.error_scope = None

    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object("gcode")
        self._quiet_requested_stop()
        main = {k: config.get(k) for k in MAIN_KEYS if config.get(k, None) is not None}
        heads = {}
        for sec in config.get_prefix_sections("openace_head "):
            hid = sec.get_name().split(" ", 1)[1]
            heads[hid] = {k: sec.get(k) for k in HEAD_KEYS if sec.get(k, None) is not None}
        units = {}
        for sec in config.get_prefix_sections("openace_unit "):
            uid = sec.get_name().split(" ", 1)[1]
            units[uid] = {k: sec.get(k) for k in UNIT_KEYS if sec.get(k, None) is not None}
            if not units[uid].get("usb_serial") and not units[uid].get("usb_path"):
                # Such a section used to vanish without a word (driver-interface review, 2026-11-28).
                logging.warning("openace: [openace_unit %s] has no usb_serial or usb_path and is ignored; "
                                "register units with OPENACE_UNIT_ADD or from the screen", uid)
        # REL-02 (owner, 2026-12-02): a stale or unknown option never stops Klipper. Read and drop it,
        # so klippy's check_unused_options passes; it is reported at ready.
        self._ignored_options = sweep_unknown_options(config)
        self._config_notices = []
        try:
            self.config, head_cfgs, unit_cfgs = parse_config(main, heads,
                {uid: values for uid, values in units.items() if values.get("usb_serial") or values.get("usb_path")},
                adapters=_discover_adapters())
            paths = {}
            for sec in config.get_prefix_sections("openace_path "):
                source = sec.get_name().split(" ", 1)[1]
                if source in paths:
                    raise ConfigError("duplicate source path %s" % source)
                paths[source] = {key: sec.get(key) for key in PATH_KEYS if sec.get(key, None) is not None}
            # Raw, explicitly supplied fields remain separate from parser defaults.
            self._main_options, self._head_options = dict(main), heads
            self.path_clear_mm, self.unload_modes = {}, {}
        except ConfigError as e:
            raise config.error("openace: %s" % e)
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
        self._retiring_units = []       # closed ports whose workers may still be terminating
        self.unit_candidates = []       # the screen's attached-device rows (replaced only when they change)
        # Unit-is-its-UID: which firmware UID each attached port identified as, the ports being handed
        # to their unit, and the identification-only connections in flight (section 1).
        self._ports = runtime.PortTable()
        self._handovers = {}             # port key -> {"owner", "candidate", "waiting": [sessions]}
        self._handover_timer = None
        self._probes = {}                # port key -> identification-only UnitRuntime
        self._stuck_ports = {}           # port key -> {"sessions" past JOIN_DEADLINE_S, still alive; "unit"}
        self._adopt_identifying = set()  # port keys OPENACE_UNIT_ADOPT is identifying
        self._next_recheck = 0.0
        self._said_unidentified = set()  # units whose "no recorded identity" line was said
        self.candidates_revision = 0     # moves with every new unit_candidates list (REL-04 F2b)
        self.coordinator = None
        # TIP-01: the shared recipe and the user's tip profiles (saved state only); the coordinator
        # shares this book once it exists.
        self.tip_book = default_tip_book()
        self.routing = None              # the ONE binding->coordinator seam (R1)
        self.printer_actions = None      # the Printer implementation, once units are up
        self.bridge = None               # the reactor bridge, kept so OPENACE_RECOVER can pump (D1)
        self.lifecycle = _load_sibling("openace_lifecycle").Lifecycle(self)
        self.heater = _load_sibling("openace_heater").HeaterRouting(self, self._refuse)
        self.publication = _load_sibling("openace_publication").Publication(self)
        # REL-04 F6: what openACE costs the printer (status builds, lane_data requests, scans, replies).
        self.cost_report = _load_sibling("openace_cost").CostReport(self)
        # Kept so OPENACE_RESET_STATE can rebuild exactly what the config file declares.
        self._head_cfgs, self._unit_cfgs = head_cfgs, unit_cfgs
        try:
            self.store = StateStore(build_topology(head_cfgs, unit_cfgs), self.config.max_virtual_tools,
                                    registration_overrides=units, source_overrides=paths)
        except PersistenceError as exc:
            raise config.error("openace: invalid unit/source configuration: %s" % exc)
        self.editor = Editor(self.store, busy_heads=self._busy_heads, job_active=self._job_active,
                             identity_edits_allowed=lambda: self.lifecycle._print_state() == "paused",
                             persist=self._persist_candidate, read_only_reason=None)
        self.ownership = Ownership(False, "not decided until klippy:ready")
        self.session_id = 0
        self.state_revision = 0
        self.last_error = None
        # Console errors openACE has raised and not yet seen resolved, and the last few that were
        # (published as openace_ui.retired_warnings so a screen can drop exactly those lines).
        self._warnings_open = []
        self._warnings_retired = []
        hook = getattr(self.gcode, "register_output_handler", None)
        if hook is not None:
            hook(self._note_output)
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
        self.resume_transaction = ResumeTransaction(self)
        # The compact status a screen subscribes to (docs/contracts/openace-status-v1). Registered as
        # its own Klipper object so a subscriber to it never pays for the full `openace` status.
        self.progress = Progress()
        self.progress.observer = self.cost_report.on_progress
        self.progress_status = UiPublication(self.progress.content, time.monotonic)
        self.progress_status.MIN_INTERVAL_S = 0.0     # cheap to build, and phase changes should not lag
        if self.printer.lookup_object("openace_progress", None) is None:
            self.printer.add_object("openace_progress", self.progress_status)
        self.tool_maps = _ToolMaps(self)
        self.dryer_status = UiPublication(self._dryer_content, time.monotonic)
        self._dryer_retargeting = set()                 # units with a dryer stop/start in flight
        self._derate_attempts = {}                      # unit -> the cap last attempted (or "plan") this feeding episode (§2)
        self._dryer_cap_seen = {}                       # unit -> (cap inputs, the feeding cap computed for them)
        # DRY-01 humidity drying: one plan per unit, a settle tracker per dryer unit, one timer.
        self._drying_plans = {}                         # unit id -> drying_plan.Plan
        self._dry_captures = {}                         # unit id -> capture file name (DRY-02)
        self._settle_trackers = {}                      # unit id -> drying_plan.SettleTracker
        self._plan_cutting = set()                      # units whose in-flight flag a plan's cut-short holds
        self._drying_timer = None
        self._drying_boot_id = self._read_boot_id()
        self._drying_save_warned = False
        self.dryer_status.MIN_INTERVAL_S = 2.0
        if self.printer.lookup_object("openace_dryer", None) is None:
            self.printer.add_object("openace_dryer", self.dryer_status)
        self.editor_status = _EditorLookup(self)
        if self.printer.lookup_object("openace_editor", None) is None:
            self.printer.add_object("openace_editor", self.editor_status)
        self.ui_status = UiPublication(self._ui_content, time.monotonic)
        self.ui_status.interval = self._ui_interval
        self.ui_status.counters, self.ui_status.counter_name = self.cost_report.counters, "openace_ui"
        self.ui_status.reuse_sections = True
        if self.printer.lookup_object("openace_ui", None) is None:
            self.printer.add_object("openace_ui", self.ui_status)
        self._interrupted_start = None     # {"macro", "raw", "job", "tool", "reason"} until RESUME replays it
        self._guarded_macros = set()       # macros wrapped so a fault inside them pauses instead of ending the print
        self.SelectionInterrupted = type("SelectionInterrupted", (self.printer.command_error,),
                                         {"__doc__": "A refused selection inside a vendor start macro"})
        self.ResumeInterrupted = type("ResumeInterrupted", (self.printer.command_error,),
                                      {"__doc__": "A known filament fault at this RESUME handoff"})
        self.PauseInterrupted = type("PauseInterrupted", (self.printer.command_error,),
                                     {"__doc__": "An obsolete vendor PAUSE dispatch must unwind"})
        self.FilamentActionInterrupted = type("FilamentActionInterrupted", (self.printer.command_error,),
                                             {"__doc__": "An owned filament refusal inside a target action"})
        # RB-14: a start-up hold that left because the print was stopped from outside (path C). A
        # SelectionInterrupted so every boundary that unwinds today unwinds it too.
        self.HoldStoodDown = type("HoldStoodDown", (self.SelectionInterrupted,),
                                  {"__doc__": "A start-up hold stood down after an outside stop"})
        self._hold = None                  # RB-14: the StartHold while a start-up swap is held in place
        self._hold_lend = False            # a lent command is running: openACE's own from-file view is off
        self._hold_unwinding = False       # a hold has released a stop and the start boundary has not returned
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
        self._background_stopped = True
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
        self._fault_sequence = 0
        self._resume_required_tool = None
        self.native_suspension = NativeSuspension(self)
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

    def _option_label(self, section, option):
        """A person's name for a config option: "openACE setting x", "Head 2 setting x"."""
        kind, _sep, ident = section.partition(" ")
        if kind == "openace":
            return "openACE setting %s" % option
        if kind == "openace_head":
            heads = sorted(getattr(self, "_head_options", None) or {})
            if ident in heads:
                return "Head %d setting %s" % (heads.index(ident) + 1, option)
            return "head setting %s" % option
        if kind == "openace_unit":
            return "%s setting %s" % (unit_title(getattr(self.store, "unit_letters", {}), ident), option)
        if kind == "openace_path":
            unit_id, _c, slot = ident.partition(":")
            try:
                where = slot_label(getattr(self.store, "unit_letters", {}), unit_id, int(slot))
            except ValueError:
                where = ident
            return "Slot %s path setting %s" % (where, option)
        return "setting %s in a [%s] section" % (option, kind)

    def _note_ignored_options(self):
        """REL-02: each option swept at start is logged once and becomes a config notice."""
        self._config_notices = [n for n in getattr(self, "_config_notices", []) if n["kind"] != "ignored_option"]
        for section, option in getattr(self, "_ignored_options", []):
            logging.warning("openace: [%s] %s is not used by this version of openACE and was ignored",
                            section, option)
            self._config_notices.append({"kind": "ignored_option", "label": self._option_label(section, option)})

    def _note_shipped_macro_problems(self):
        """REL-02: an old, shadowing or edited copy of a macro this target ships is a config notice,
        logged once; never a halt, never a refused load."""
        from openace.binding.shipped_macros import shipped_macro_problems
        problems = []
        shipped = getattr(self.printer_actions, "SHIPPED_MACROS", None) or {}
        if shipped:
            try:
                configfile = self.printer.lookup_object("configfile", None)
                settings = ((configfile.get_status(self.reactor.monotonic()) or {}).get("settings", {})
                            if configfile is not None else {})
                problems = shipped_macro_problems(settings, shipped,
                                                  getattr(self.printer_actions, "MACRO_LABELS", None) or {},
                                                  with_short=True)
            except Exception as exc:
                logging.warning("openace: could not compare the shipped macros: %s", exc)
        self._config_notices = [n for n in getattr(self, "_config_notices", []) if n["kind"] != "shipped_macro"]
        for message, short in problems:
            logging.warning("openace: %s", message)
            self._config_notices.append({"kind": "shipped_macro", "message": message, "short": short})

    def _config_notice(self):
        """REL-02: what openACE ignored in the config, or a shipped macro that does not match this
        version, as {code, head, source, tool, message, resume, detail}; None when there is nothing.
        `message` is ONE short line (a screen's filament page shows one line); `detail` has every item
        in full. Published as `openace_ui.config_notice`, and as the attention only when
        `_config_notice_may_be_attention` allows."""
        notices = getattr(self, "_config_notices", None) or []
        if not notices:
            return None
        options = [n["label"] for n in notices if n["kind"] == "ignored_option"]
        long_parts, short_parts = [], []
        if len(options) == 1:
            long_parts.append("%s in your openACE config is not used by this version and was ignored. "
                              "You can remove the line." % options[0])
        elif options:
            long_parts.append("%d settings in your openACE config are not used by this version and were "
                              "ignored: %s. You can remove those lines." % (len(options), ", ".join(options)))
        short_parts.extend("%s was ignored: not used by this version." % o for o in options)
        for n in notices:
            if n["kind"] != "ignored_option":
                long_parts.append(n["message"])
                short_parts.append(n.get("short") or n["message"])
        if len(short_parts) == 1:
            message = short_parts[0]
        else:
            message = "%d openACE config items to check; see the details." % len(short_parts)
        return {"code": "config_notice", "head": None, "source": None, "tool": None,
                "message": " ".join(message.split()), "resume": False, "detail": " ".join(long_parts)}

    def _config_notice_may_be_attention(self):
        """Never while a print is printing or paused, nor while openACE's own pause or start-up hold is
        active: a screen that reads the attention while paused treats it as the pause reason and may
        send RESUME. Then the notice lives only in `openace_ui.config_notice`."""
        try:
            stats = self.printer.lookup_object("print_stats", None)
            state = (stats.get_status(self.reactor.monotonic()) or {}).get("state") if stats is not None else None
        except Exception:
            state = None
        if state in ("printing", "paused"):
            return False
        if getattr(self, "_hold", None) is not None:
            return False
        if self.coordinator is not None and getattr(self.coordinator, "paused", None):
            return False
        pause_resume = self.printer.lookup_object("pause_resume", None)
        if pause_resume is not None and getattr(pause_resume, "is_paused", False):
            return False
        return True

    def _on_ready(self):
        self._background_stopped = False
        # Only under the real Klipper host: tests read status immediately after changing state.
        if type(self.printer).__module__ in ("__main__", "klippy"):
            self._status_cache_s = self.STATUS_CACHE_S
        self.session_id = int(self.reactor.monotonic())
        self.progress.session = str(self.session_id)
        self._check_head_extruders_exist()
        self._note_ignored_options()
        self._marked_hold_resume = marked_hold_resume_macros(self.printer)
        logging.info("openace: hold resume commands: %s",
                     ", ".join(("RESUME",) + self._hold_resume_commands()))
        sv = self.printer.lookup_object("save_variables", None)
        try:
            state_warnings = self.store.load_document(sv.allVariables.get(STATE_KEY) if sv else None)
        except PersistenceError as exc:
            raise self.printer.config_error("openace: incomplete unit/source config override: %s" % exc)
        if sv is None:
            self.editor.read_only_reason = NO_PERSISTENCE
            self.persistence = "unconfigured"
            self.last_error = NO_PERSISTENCE
            logging.warning("openace: %s", NO_PERSISTENCE)
        else:
            for w in state_warnings:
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
        for w in self.tip_book.load_state(self.store.tip_profiles):
            logging.warning("openace: %s", w)
        if self.tip_book.recipe is None:
            logging.warning("openace: every unload is refused: tip shaping is unavailable: %s",
                            self.tip_book.recipe_problem)
        try:
            self._refresh_effective_settings()
        except ConfigError as exc:
            raise self.printer.config_error("openace: invalid effective unit settings: %s" % exc)
        # Every loaded-record change reaches the disk from here on (the document load above must not
        # write back what it just read). Live 2026-09-20: without this, only a learned path or a config
        # edit ever wrote the loaded registry, and a restart recovered a stale filament as loaded.
        self._hand_loaded_known = set()
        self.store.loaded.on_change = self._persist_loaded
        for head in sorted(hand_loaded_heads(self.store)):
            self._log_hand_loaded(head)   # a hand load restored from disk blocks its tools too: say so
        self._clear_job("klippy:ready")
        self._decide_ownership()
        self._register_afc_lane_commands()
        self._install_heater_wrappers()
        self._install_lifecycle_hooks()
        self._install_start_macro_boundaries()
        self._install_guard_boundaries()
        self._warn_about_unprotected_macros()   # before anyone prints, not mid-job
        self._publish_macro_settings()       # from here on, a facade registered later writes its own entry
        self._start_publication()
        self._publish()
        self._start_units()
        self._start_drying()
        self._register_abort_endpoint()
        self.reactor.register_timer(self._settle_direct_heads, self.reactor.monotonic() + 3.0)
        self.reactor.register_timer(self._scan_candidates, self.reactor.monotonic() + 4.0)
        self._arm_alert_timer()

    def _settle_direct_heads(self, eventtime=None):
        """Shortly after start: a hand-fed head whose sensor reads filament is loaded, with nothing to
        confirm. Never during an operation; a failure here costs nothing but the convenience."""
        try:
            if self.coordinator is None or self.operation is not None or self.printer.is_shutdown():
                return self.reactor.NEVER
            for head in self.coordinator.settle_direct_heads():
                logging.info("openace: %s: hand-fed head, sensor reads filament -> loaded", head)
                self.state_revision += 1
        except Exception:
            logging.exception("openace: settling hand-fed heads failed")
        return self.reactor.NEVER

    def _on_disconnect(self):
        self._cancel_alert_timer()
        self._shut_down_background("klippy:disconnect")

    def _on_shutdown(self):
        # DRY-01 §1.9: first, every drying plan is marked stopped and saved, so nothing heats again by
        # itself after a fault shutdown.
        self._drying_on_shutdown()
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
            for record in self.coordinator.active_operations():
                self.store.loaded.mark_unknown(record.head)
                for uid, _slot in record.slots:
                    self.coordinator.register_shutdown_obligation(record.op_id, uid)
        issued = []
        for unit_id, unit in sorted(self.units.items()):
            driver = unit.driver
            if driver is None or not driver.snapshot().connected:
                continue
            # The common safety stop also disarms either assist direction. Unlike ordinary assist-off
            # it may supersede a pending stop: shutdown must always send immediately. Submission
            # returns at once; delivery is followed below, in reactor steps.
            slots = list(range(driver.capabilities().slots))
            operations = MotionExecutor.begin_emergency_stops(driver, slots)
            for slot, op_id in sorted(operations.items()):
                issued.append((unit_id, slot, unit.session, OpResult(True, op_id)))
            if self.coordinator is not None:
                self.coordinator.register_shutdown_obligation("shutdown:%s" % unit_id, unit_id)
            self._unit_heads_uncertain(unit_id)
        self._await_shutdown_delivery(issued, reason)

    def _await_shutdown_delivery(self, issued, reason):
        """Give the stops a BOUNDED chance to reach the wire, then close (R39).

        Waiting happens in reactor steps, never a sleep or a join: this runs on the reactor thread, and
        blocking it would stop the very timers and callbacks the writer's progress is reported through.
        Each stop ends in exactly one of three delivery states -- written, failed, timed out -- and
        **written is not confirmation**: it says the bytes were handed to the port. Whether the unit
        acted on them needs a post-barrier status sample, which a shutdown almost never leaves time
        for, so every affected unit keeps `stop_pending` and needs OPENACE_RECOVER.

        The unit says what each stop's delivery is (`stop_status`), counting every write its strategy
        intends (the ACE2 follow-up included), and `service_stops` advances those writes without
        G-code. This never reaches into a driver (the unit contract).
        """
        deadline = self.reactor.monotonic() + self.config.shutdown_stop_deadline

        def delivery(entry):
            """written | failed, or None while the unit is still delivering."""
            unit_id, slot, _session, result = entry
            if not result.ok:
                return "failed"
            driver = self.units[unit_id].driver
            try:
                status = driver.stop_status(slot, result.op_id)
            except Exception:
                logging.exception("openace: %s: stop status for %s:%s unavailable", reason, unit_id, slot)
                return None
            if status.delivery in (STOP_FAILED, STOP_NOT_ADMITTED):
                return "failed"
            return "written" if status.delivery == STOP_WRITTEN else None

        def service():
            for unit_id in sorted(set(entry[0] for entry in issued)):
                driver = self.units[unit_id].driver
                if driver is not None and self.reactor.monotonic() < deadline:
                    try:
                        driver.service_stops()     # reactor-side only, never G-code or a blocking write
                    except Exception:
                        logging.exception("openace: %s: advancing %s stop delivery failed", reason, unit_id)

        outstanding = list(issued)
        while True:
            service()
            still = []
            for entry in outstanding:
                state = delivery(entry)
                if state is None:
                    still.append(entry)
                else:
                    self.shutdown_stop_delivery.setdefault(entry[0], {})[entry[3].op_id] = state
            outstanding = still
            if not outstanding or self.reactor.monotonic() >= deadline:
                break
            self.reactor.pause(min(deadline, self.reactor.monotonic() + 0.02))
        # `timed out` is the LAST answer, never a shortcut past one the unit has already given (R51):
        # a stop whose write failed is reported failed even when the bound expired in the same breath.
        for entry in outstanding:
            unit_id, slot, _session, result = entry
            state = delivery(entry) or "timed out"
            if state == "timed out":
                try:
                    detail = self.units[unit_id].driver.stop_status(slot, result.op_id).detail
                except Exception:
                    detail = {}
                logging.warning("openace: %s: %s:%s stop delivery incomplete inside %.3fs shutdown budget: "
                                "%s; this is not stopped evidence", reason, unit_id, slot,
                                self.config.shutdown_stop_deadline, detail)
            self.shutdown_stop_delivery.setdefault(unit_id, {})[result.op_id] = state
        for unit_id in sorted(self.shutdown_stop_delivery):
            states = self.shutdown_stop_delivery[unit_id]
            logging.warning("openace: %s: shutdown stops for %s: %s. Delivery is not confirmation: "
                            "the next load or unload confirms them first.", reason, unit_id,
                            ", ".join("%s=%s" % (op, state) for op, state in sorted(states.items())))
        if self.coordinator is not None and self.shutdown_stop_delivery:
            self.coordinator.last_error = (
                "%s: openACE issued stops to %s and could not confirm them; the next load or unload "
                "confirms them first" % (reason, ", ".join(sorted(self.shutdown_stop_delivery))))

    def _shut_down_background(self, reason):
        """Each timer is disarmed through its own owner: publication must never silence the lifecycle poll."""
        # Delivery of emergency stops yields. Revoke deferred G-code dispatch
        # before that first yield, including on disconnect without a shutdown.
        self._background_stopped = True
        self.native_suspension.cancel()
        self._on_shutdown_abort(reason)
        self._stop_publication(reason)
        self._stop_lifecycle_poll(reason)
        if getattr(self, "_drying_timer", None) is not None:
            self.reactor.update_timer(self._drying_timer, self.reactor.NEVER)
        timer = getattr(self, "_hotplug_timer", None)
        if timer is not None:
            self.reactor.update_timer(timer, self.reactor.NEVER)   # a deliberate close is not reopened
        # DRY-02: after the emergency stops are submitted, every sensor log ends, so `_stop_units`
        # finds it ended and adds nothing.
        self._end_dry_captures("Klipper stopped")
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
            heads=PrinterHeads(PrinterHead(h.id, h.extruder, h.extruder_index, h.toolhead_sensor,
                                           self._sensor_to_nozzle_mm().get(h.id))
                               for h in self.store.topology.heads.values()),
            dock_sensors=self._dock_sensors(), fallback_poll_hz=self.config.sensor_fallback_hz,
            macros=dict(self.target.macros),
            mount_hall=self.target.mount_hall, mount_hall_band=self.target.mount_hall_band,
            capture_mm=self._capture_mm(), capture_step_mm=self._capture_step_mm(),
            owned_action_fault=lambda exc: (isinstance(exc, (self.FilamentActionInterrupted, self.PauseInterrupted,
                                                            self.SelectionInterrupted, self.ResumeInterrupted))
                                            and isinstance(getattr(exc, "fault", None), OpenACEFault)),
            boundary_action_fault=lambda exc: (isinstance(exc, (self.SelectionInterrupted, self.ResumeInterrupted))
                                               and isinstance(getattr(exc, "fault", None), OpenACEFault)),
            abort_check=lambda: (self.coordinator.abort_reason()
                                 if self.coordinator else ""))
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
        self._note_shipped_macro_problems()
        # Once the sensors have reported, record an unrecorded head whose sensor reads empty as empty. A
        # short delay, because a switch's first report can land just after ready and reading before it
        # would call a loaded head empty.
        self.reactor.register_timer(self._settle_unrecorded_heads,
                                    self.reactor.monotonic() + SETTLE_HEADS_S)
        # BIND EVERY UNIT FIRST, then open (R33). Opening as we go would put a port in use before the
        # conflict that makes its binding meaningless has been noticed, and the operator would be left
        # with one unit working and one refused rather than a clear "these two collide".
        claimed = {}
        # Unit-is-its-UID 1.6: units with a firmware UID bind first; a unit without one waits behind
        # them for a shared connection rather than taking it.
        order = sorted(self.store.topology.units.items(),
                       key=lambda item: (not self.store.unit_identity(item[0]).get("device"), item[0]))
        for unit_id, unit in order:
            runtime = self.runtime.UnitRuntime(unit, bridge,
                                               driver_config=self._driver_config(unit),
                                               record=self._identity_record(unit_id))
            self._wire_runtime(runtime)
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
            if len(rivals) > 1 and any(self.units[uid].record.device for uid in rivals):
                # Unit-is-its-UID 1.6: units with a firmware UID are not refused for naming one port.
                # The first of them opens it (they bind first); its identification says whose it is,
                # and the port is handed to that unit. The others wait (unbound) and look again.
                for unit_id in rivals:
                    if unit_id != owner:
                        self.units[unit_id].status = "unbound"
                        self.units[unit_id].error = WAITING_FOR_PORT
                continue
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
            runtime.open(lambda ok, reason, uid=unit_id, expected=runtime:
                         self._unit_ready(uid, ok, reason, expected),
                        candidate=runtime.candidate)
            drivers[unit_id] = self._overlay_runtime(runtime)
        # Printer workflows also serve hand-fed heads. An empty device inventory, or
        # registered devices that are temporarily absent, must not remove those services.
        self.coordinator = self.runtime.build_coordinator(self, self.printer_actions, drivers,
                                                          clock, bridge)
        self.coordinator.tip_book = self.tip_book
        self.coordinator.last_print_target = self.heater.last_print_target
        self._check_tip_shapes()
        self.routing = self.runtime.RoutingAdapter(self, self.coordinator)
        self.drivers_loaded = bool(drivers)
        self._runtime_clock, self._runtime_bridge = clock, bridge
        # Operator (2026-09-20): a unit absent at start (ACE unplugged, USB hub reset) must bind when
        # it appears, and a unit that lost its link mid-print must come back on its own once its
        # port is present again -- without a Klipper restart or an operator command. Both are polled
        # here by sysfs presence; the timer runs for the life of the process (cheap: one stat per
        # unit that is not ready).
        if self.units:
            self._hotplug_timer = self.reactor.register_timer(self._retry_unbound_units,
                                                              self.reactor.monotonic() + UNBOUND_RETRY_S)

    def _check_tip_shapes(self):
        """Start-up (TIP-01 section 2.7): each recipe shape against each head's limits; a shape that does
        not fit is refused on that head only, and said so."""
        limits_of = getattr(self.printer_actions, "tip_limits", None)
        if limits_of is None or self.tip_book.recipe is None:
            return
        limits = {}
        for head in sorted(self.store.topology.heads):
            try:
                limits[head] = limits_of(head)[0]
            except Exception:
                logging.exception("openace: could not read the tip-shaping limits of %s", head)
                limits[head] = None
        for reason in self.tip_book.check_heads(limits):
            logging.warning("openace: %s", reason)

    def _settle_unrecorded_heads(self, eventtime):
        """Operator, 2026-09-24: a head with no record whose sensor reads no filament is empty, and
        openACE should say so without waiting for a RECOVER. Only heads in state `unknown` that nobody
        declared unknown (an interrupted change, a FORGET), and only a QUALIFIED sensor: a reading becomes evidence here exactly as it does in recovery. A head whose
        sensor sees filament stays unknown -- the sensor proves filament, never whose -- and status
        shows it as `present_unknown_source`."""
        actions = self.printer_actions
        if actions is None or self.job_active:
            return self.reactor.NEVER          # a print owns the heads now; recovery judges them
        mutex = getattr(self.gcode, "get_mutex", None)
        busy = (self.operation is not None
                or (self.coordinator is not None and self.coordinator.has_active_operations())
                or (mutex is not None and mutex().test()))
        if busy:
            # A command is running -- a selection, a RECOVER -- and may yield to the reactor midway.
            # Its record wins; look again once it is done (Codex review 2026-09-24).
            return eventtime + SETTLE_HEADS_S
        for head in sorted(self.store.topology.heads):
            if self.store.loaded.get(head).state != "unknown" or self.store.loaded.is_held_unknown(head):
                continue                       # recorded, or unknown on purpose: not ours to settle
            try:
                if not actions.capabilities().heads[head].toolhead_sensor:
                    continue
                if actions.read_presence(head) is not False:
                    continue
            except Exception:
                continue
            self.store.loaded.set(head, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
            logging.info("openace: %s had no record and its sensor reads no filament; recorded as empty", head)
        return self.reactor.NEVER

    def _retry_unbound_units(self, eventtime):
        """Bind and open a unit that was absent at start, once its device appears. Rebinds against the
        endpoints already claimed, exactly as the first pass did; the new driver is added to the
        existing printer services. Never raises out of the reactor."""
        if self.printer.is_shutdown():
            return eventtime + UNBOUND_RETRY_S
        try:
            return self._retry_unbound_units_once(eventtime)
        except Exception:
            logging.exception("openace: unit retry tick failed")
            return eventtime + UNBOUND_RETRY_S

    def _retry_unbound_units_once(self, eventtime):
        if not self.units:
            return self.reactor.NEVER
        pending = False
        # Unit-is-its-UID 1.1: forget the ports whose link was lost or which left the inventory.
        self._note_link_losses()
        self._busy_ports()            # frees stuck ports whose old thread has ended, and their words
        cache = self._candidate_cache()
        if cache.candidates is not None and cache.fingerprint is not None:
            self._ports.retain(cache.candidates, _tty_stamps(cache.fingerprint))
        # Resolve EVERY unbound candidate against the endpoints already owned -- bound, opening or
        # ready -- before opening any of them, exactly as the first pass did (Codex review
        # 2026-09-20: two runtimes must never open the same endpoint while identification is pending).
        claimed = {rt.candidate.device: uid for uid, rt in self.units.items()
                   if rt.status != "unbound" and rt.candidate is not None}
        # REL-04 F4: the only bind() that may use the shared list rather than walking sysfs itself, and
        # only while that list is current. The scan and this retry run on separate 10 s timers, so the
        # inventory may have changed since the last walk (a hot-plug, udev finishing its links): then
        # bind() walks, as every other caller does, and refreshes the cache.
        cache = self._candidate_cache()
        cached = None if cache.needs_walk(self.runtime.inventory_fingerprint()) else cache.candidates
        resolved = {}
        for unit_id, runtime in sorted(self.units.items()):
            if runtime.status != "unbound":
                continue
            try:
                if cached is not None:
                    candidate = runtime.bind(claimed=claimed, candidates=cached)
                else:
                    candidate = runtime.bind(claimed=claimed)
            except Exception as exc:
                rival = self.units.get(claimed.get(getattr(runtime.candidate, "device", None)))
                if (isinstance(exc, self.runtime.AmbiguousBinding) and runtime.record.device
                        and rival is not None and rival.record.device):
                    runtime.error = WAITING_FOR_PORT       # 1.6: identification settles whose it is
                elif runtime.last_port_key in self._stuck_ports and \
                        key_alive(self._stuck_ports[runtime.last_port_key]["sessions"]):
                    # Delta review L1: keep saying why, not "no attached device matches".
                    runtime.error = self._previous_connection_words(unit_id)
                else:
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
            if len(rivals) > 1 and any(self.units[uid].record.device for uid in rivals):
                # Unit-is-its-UID 1.6: a unit with a UID opens the port first and identification
                # settles whose it is; a unit without one waits behind it.
                first = sorted(rivals, key=lambda uid: (not self.units[uid].record.device, uid))[0]
                if unit_id != first:
                    runtime.error = WAITING_FOR_PORT
                    pending = True
                    continue
            # A UID-less unit left waiting here keeps a stale `candidate` (delta review L2). Harmless:
            # units with a UID bind first, and only a unit connected on a port, or opening it, claims
            # it (`_busy_ports`, `_refresh_candidates`, `_activate_unit_settings`).
            elif len(rivals) > 1:
                runtime.error = ("units %s resolve to the same endpoint %s; openACE refuses all of them rather "
                                 "than choosing one" % (", ".join(sorted(rivals)), candidate.device))
                pending = True
                continue
            logging.info("openace: unit %s appeared at %s; binding it now", unit_id, candidate.device)
            refusal = self._retired_port_refusal(candidate, wait=False)
            if refusal:
                runtime.status, runtime.error = "unbound", refusal
                pending = True
                continue
            runtime.status = "opening"      # owns the endpoint from now on; a later tick skips it
            # The old driver's stop obligations move to the coordinator before a new driver replaces
            # it (A1 review 4): a unit left unbound by a refusal may still owe a stop.
            if self.coordinator is not None and unit_id in getattr(self.coordinator, "units", {}):
                self.coordinator.preserve_unit_stop_obligations(unit_id)
            runtime.open(lambda ok, reason, uid=unit_id, expected=runtime:
                         self._unit_ready(uid, ok, reason, expected),
                         candidate=candidate)
            if runtime.driver is None:
                pending = True
                continue
            # Printer services already exist, including with an empty inventory.
            # A hot-plug adds a device without replacing those services or their
            # manual-head state, and factual driver availability changes here.
            self.coordinator.replace_unit(unit_id, self._overlay_runtime(runtime))
            self.drivers_loaded = True
            self.state_revision += 1
            self._publish()
        self._auto_reconnect()
        self._recheck_ports(eventtime)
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
                   and not rt.driver.snapshot().connected and rt.port_present() and not rt.may_reopen()
                   and rt.candidate in self._ports_for(rt, [rt.candidate])]
        if not targets:
            return
        claimed = dict((rt.candidate.device, uid) for uid, rt in sorted(self.units.items())
                       if rt.driver is not None and rt.driver.snapshot().connected and rt.candidate is not None)
        for uid in targets:
            runtime = self.units[uid]
            if getattr(runtime, "_auto_reopen_pending", False):
                continue
            logging.info("openace: unit %s's port is back; reopening it", uid)
            self.coordinator.preserve_unit_stop_obligations(uid)       # before a new driver replaces it
            runtime._auto_reopen_pending = True
            def done(ok, reason, uid=uid, rt=runtime):
                rt._auto_reopen_pending = False
                if ok:
                    logging.info("openace: unit %s reopened and re-identified (%s)", uid, rt.record.describe())
                else:
                    logging.warning("openace: unit %s could not be reopened: %s", uid, reason)
                self._unit_ready(uid, ok, reason, rt)
            # Asynchronous on purpose: a reactor timer must never pump and wait (the command path's
            # _reconnect_units does that for the operator's synchronous report).
            try:
                if not runtime.reopen(done, claimed=claimed):
                    runtime._auto_reopen_pending = False
            except Exception as exc:
                runtime._auto_reopen_pending = False
                logging.warning("openace: unit %s reopen raised: %s", uid, exc)

    def _overlay_runtime(self, runtime):
        """One identity view per concrete driver, reused by build, reopen and replacement."""
        current = getattr(runtime, "view", None)
        if current is not None and getattr(current, "driver", None) is runtime.driver:
            return current
        runtime.view = overlay_unit(runtime.driver, lambda self=self: self.store.identities)
        return runtime.view

    def _unit_ready(self, unit_id, ok, reason, expected=None):
        """Record what the connection evidenced. Persisted the way every other edit is (R33).

        A failed write must not leave openACE believing it remembered an identity it did not: the
        in-memory record is rolled back and the failure is reported, so the next restart compares
        against the last identity that actually reached the disk.

        A reopen also builds a NEW driver (`UnitRuntime.open`), so the coordinator is re-pointed at it
        FIRST (C1). Skipping that would leave the coordinator talking to the old, closed driver after
        a reopen: every motion call through the unit refused, no event from the live
        driver ever reaching the scheduler, and status reporting the unit ready throughout. It is done
        for a failed open too, because the current driver is the honest one to refuse from.
        """
        runtime = self.units.get(unit_id)
        if expected is not None and runtime is not expected:
            return
        connection_error = (self.error_scope, self.error_revision)
        if self.coordinator is not None and runtime is not None and runtime.driver is not None:
            current = getattr(self.coordinator, "units", {}).get(unit_id)
            if current is not None and getattr(current, "driver", None) is not runtime.driver:
                # A new driver replaces the one the coordinator holds: its stop obligations move to
                # the coordinator first (A1 review 4).
                self.coordinator.preserve_unit_stop_obligations(unit_id)
            self.coordinator.replace_unit(unit_id, self._overlay_runtime(runtime))
        if runtime is not None and runtime.driver is not None:
            self._watch_unit_for_publication(runtime.driver)
            # The driver's first samples (and their presence events) can precede this subscription, so
            # publish once now from the connected snapshot (live 2026-09-22: every `present` stayed None
            # after boot until some config edit happened to republish).
            self._publish()
        if not ok:
            self.last_error = "unit %s: %s" % (unit_id, reason)
            self.error_scope = ("unit_connection", unit_id)
            return
        if runtime is not None:
            runtime._linked = True       # a later loss of this link clears its port's entry (1.1)
            self._ports.set(self.runtime.port_key(runtime.candidate), runtime.record.device,
                            *self._port_stamp(runtime.candidate))
        if (connection_error[0] == ("unit_connection", unit_id)
                and (self.error_scope, self.error_revision) == connection_error
                and runtime is not None and runtime.driver is not None
                and runtime.driver.snapshot().connected):
            # Re-identification resolves only this unit's captured connection
            # label. Later persistence failures and other units' errors survive.
            self.last_error = None
        observed = self.units[unit_id].record.to_document()
        if self.store.unit_identity(unit_id) == observed:
            return
        self._remember_identity(unit_id, observed)

    # ------------------------------------------------------------ unit-is-its-UID (section 1)

    def _identity_record(self, unit_id):
        """The identity record a unit runtime starts from. Section 5: a UID saved for two units (only a
        past A1 adoption could do that) stays with the lower unit id; the other starts as never
        identified, withdrawn from taking a first UID, and the console names both once."""
        record = self.runtime.IdentityRecord.from_document(self.store.unit_identity(unit_id))
        if record.device:
            for other in sorted(self.store.unit_identities, key=_unit_order):
                if _unit_order(other) >= _unit_order(unit_id):
                    break
                if other in self.store.topology.units and \
                        self.store.unit_identity(other).get("device") == record.device:
                    record.device = None
                    record.withdrawn = True
                    if ("duplicate", unit_id) not in self._said_unidentified:
                        self._said_unidentified.add(("duplicate", unit_id))
                        self.gcode.respond_info(self._relabel(
                            "openace: %s and %s were saved with the same ACE identity; it stays "
                            "with %s. Remove %s and add its ACE again." % (
                                self._unit_label(other), self._unit_label(unit_id),
                                self._unit_label(other), self._unit_label(unit_id))))
                    break
        return record

    def _wire_runtime(self, runtime):
        """What every unit runtime is given by the host: the shared candidate cache, the slot words,
        and the identity decision and port filter of the unit-is-its-UID design."""
        runtime.candidate_cache = self._candidate_cache()
        runtime.slot_text = self._slot_words
        runtime.identify = self._identify_unit
        runtime.port_filter = self._ports_for
        runtime.uid_withdrawn = bool(getattr(runtime.record, "withdrawn", False))

    def _uid_owner(self, uid):
        """The registered unit whose recorded firmware UID is `uid`, or None."""
        if not uid:
            return None
        for unit_id, rt in sorted(self.units.items()):
            if getattr(rt, "record", None) is not None and rt.record.device == uid:
                return unit_id
        return None

    def _unit_connected(self, unit_id):
        rt = self.units.get(unit_id)
        return bool(rt is not None and rt.driver is not None and rt.driver.snapshot().connected)

    def _unit_opening(self, rt):
        """An open is in flight: a first open ("not started" until it answers), an open or reopen, or
        an automatic reopen queued."""
        return (rt.status in ("opening", "reopening", "not started")
                or getattr(rt, "_auto_reopen_pending", False) or getattr(rt, "reopen_in_progress", False))

    def _unit_absent(self, unit_id):
        """A unit with a firmware UID on record that has no live connection and none being opened."""
        rt = self.units.get(unit_id)
        return bool(rt is not None and rt.record.device and not self._unit_connected(unit_id)
                    and not self._unit_opening(rt))

    def _port_stamp(self, candidate):
        """(tty name, sysfs inode, now) of a port, so the table forgets it when its node changes."""
        if candidate is None:
            return (None, None, self.reactor.monotonic())
        tty = os.path.basename(candidate.device)
        return (tty, _tty_stamps(self._candidate_cache().fingerprint).get(tty), self.reactor.monotonic())

    def _busy_ports(self, asking=None):
        """Port keys some opener already holds (one opener per port): a live session, an open in
        progress, an identification (a probe or OPENACE_UNIT_ADOPT) or a handover. `asking` is the unit
        asking, whose own port does not count against it."""
        for key, stuck in list(self._stuck_ports.items()):
            if not key_alive(stuck["sessions"]):
                del self._stuck_ports[key]             # the old thread has ended: the port is free
                rt = self.units.get(stuck["unit"])
                if rt is not None and rt.error == self._previous_connection_words(stuck["unit"]):
                    rt.error = ""                      # it no longer says what is happening
        busy = (set(self._handovers) | set(self._probes) | set(self._adopt_identifying)
                | set(self._stuck_ports))
        for unit_id, rt in self.units.items():
            if rt is asking or rt.candidate is None:
                continue
            if self._unit_connected(unit_id) or self._unit_opening(rt):
                busy.add(self.runtime.port_key(rt.candidate))
        return busy

    def _ports_for(self, runtime, candidates):
        """The ports `runtime` may open: never a busy one, and never one the table says is another
        ACE's (section 1.2). A unit with no UID yet may take a port whose ACE nobody owns."""
        busy = self._busy_ports(asking=runtime)
        mine = runtime.record.device
        out = []
        for candidate in candidates:
            key = self.runtime.port_key(candidate)
            if key in busy:
                continue
            uid = self._ports.uid(key)
            if uid and uid != mine:
                if self._uid_owner(uid) is not None:
                    continue                   # another registered unit's port (or last seen there)
                if mine and self._ports.confirmed(key):
                    continue                   # a new ACE is there, identified since its last link
            out.append(candidate)
        return out

    def _unit_has_records(self, unit_id):
        """Section 1.7: what a unit with no UID yet would be guessing about if it took the first UID it
        saw -- tool routes, slot wiring, or a head or parked record naming it."""
        if any(not d.is_direct and d.unit == unit_id for d in self.store.default_map.assigned().values()):
            return True
        if any(uid == unit_id for (uid, _slot) in self.store.topology.wiring):
            return True
        loaded = self.store.loaded
        if any(load.destination is not None and not load.destination.is_direct
               and load.destination.unit == unit_id for load in loaded.all().values()):
            return True
        return any(entry.get("unit") == unit_id for entry in loaded.parked_records().values())

    def _identify_unit(self, runtime, observed):
        """Unit-is-its-UID section 1.3, called when a unit's connection identified. Returns a refusal
        or "" (this unit's ACE)."""
        uid, unit_id = observed.device, runtime.unit.id
        if not uid:
            return ""                                   # 1.8: the binding stays its identity
        key = self.runtime.port_key(runtime.candidate)
        self._ports.set(key, uid, *self._port_stamp(runtime.candidate))
        mine = runtime.record.device
        runtime.unidentified = False
        if mine == uid:
            return ""
        owner = self._uid_owner(uid)
        if (mine is None and owner is None and not getattr(runtime, "uid_withdrawn", False)
                and (runtime.record.awaiting_uid or not self._unit_has_records(unit_id))):
            # 1.7: a fresh unit records its first UID. "Fresh": nothing on record about it yet, or
            # registered by ADD/ADOPT and saved as waiting for its first UID (an unplugged ACE whose
            # slots were assigned for the ACE that would be plugged in there). An empty saved
            # identity alone proves nothing: a save may have failed (A1 review 7).
            return ""
        if owner is not None and owner != unit_id:
            self._hand_port(owner, runtime.candidate, [runtime])
            return self._relabel("unit %s is not connected: its USB connection reaches unit %s's ACE, "
                                 "which is connected as unit %s" % (unit_id, owner, owner))
        if mine is None:
            runtime.unidentified = True
            self._say_unidentified(unit_id)
            return self._relabel("unit %s has no recorded identity; remove it and add the attached ACE "
                                 "again" % unit_id)
        self._announce_new_ace(key, near=unit_id)
        return self._relabel("unit %s is not connected: a new ACE is on its USB connection" % unit_id)

    def _say_unidentified(self, unit_id):
        if unit_id in self._said_unidentified:
            return
        self._said_unidentified.add(unit_id)
        self.gcode.respond_info(self._relabel(
            "openace: unit %s has no recorded identity, so openACE cannot tell whether the ACE attached "
            "is it. Remove it and add the attached ACE again." % unit_id))

    def _announce_new_ace(self, key, near=None):
        """Section 2: once per plug-in or link loss, never per re-check."""
        if not self._ports.announce(key):
            return
        letter = next_free_letter(self.store.unit_letters.values())
        text = "openace: a new ACE is attached (it would be ACE %s)." % letter
        if near is not None and near in self.units:
            text += " %s is not connected and keeps its slots and tools." % self._unit_label(near)
        self.gcode.respond_info(text)

    def _hand_port(self, owner_id, candidate, waiting):
        """Section 1.4: give a port to the unit whose UID answered on it, once every session that
        touched the port and the owner's old session are dead. Never two sessions for one unit."""
        key = self.runtime.port_key(candidate)
        sessions = [rt.session for rt in waiting if getattr(rt, "session", None) is not None]
        self._handovers[key] = {"owner": owner_id, "candidate": candidate, "waiting": sessions}
        self._poke_handovers()

    def _run_handovers(self, eventtime):
        try:
            self._reap_probes()
            for key, item in sorted(self._handovers.items(), key=lambda kv: str(kv[0])):
                owner = self.units.get(item["owner"])
                if owner is None:
                    del self._handovers[key]
                    continue
                if self._unit_connected(item["owner"]) or self._unit_opening(owner):
                    continue          # its old session still answers, or an open is in flight: wait
                if any(session.pending_termination() for session in item["waiting"]):
                    self._handover_overdue(key, item, item["waiting"], "waiting")
                    continue
                # The owner's old session is shut down, then waited for until nothing of it is left:
                # one unit never has two sessions, not even briefly (A1 review 6).
                if owner.session is not None and item.get("ended") is not owner.session:
                    if self.coordinator is not None:
                        self.coordinator.preserve_unit_stop_obligations(item["owner"])
                    owner.close("port handed over")
                    owner.session.shutdown("port handed over")
                    item["ended"] = owner.session
                    continue
                if owner.session is not None and owner.session.pending_termination():
                    self._handover_overdue(key, item, [owner.session], "owner")
                    continue
                del self._handovers[key]
                self._open_on(item["owner"], item["candidate"])
        except Exception:
            logging.exception("openace: handing a port to its unit failed")
        if self._handovers or self._probes:
            return eventtime + 0.05
        self._handover_timer = None
        return self.reactor.NEVER

    def _handover_overdue(self, key, item, sessions, phase):
        """Delta review L1: a session that has not ended within JOIN_DEADLINE_S is not waited for at
        20 Hz forever. The handover is dropped, the port stays busy for as long as that thread is
        alive (never two openers), and the unit's error says why -- as `await_termination` does."""
        now = self.reactor.monotonic()
        if item.get("phase") != phase:                 # each wait has its own deadline
            item["phase"], item["waiting_since"] = phase, now
        if now - item["waiting_since"] < self.runtime.JOIN_DEADLINE_S:
            return
        del self._handovers[key]
        self._stuck_ports[key] = {"sessions": list(sessions), "unit": item["owner"]}
        owner = self.units.get(item["owner"])
        if owner is not None and not self._unit_connected(item["owner"]):
            owner.error = self._previous_connection_words(item["owner"])

    def _previous_connection_words(self, unit_id):
        return ("the previous connection to %s has not ended; openACE will not open a second connection "
                "over it. It is connected again once that connection ends" % self._unit_label(unit_id))

    def _open_on(self, unit_id, candidate):
        """Open a unit on a port its UID answered on (carries its obligations over, as a reopen)."""
        runtime = self.units[unit_id]
        if self.coordinator is not None:
            # The old driver's stop obligations move to the coordinator before a new driver replaces
            # it, exactly as a reconnect does; the new session confirms them.
            self.coordinator.preserve_unit_stop_obligations(unit_id)
        logging.info("openace: unit %s's ACE is on %s; connecting it there", unit_id, candidate.device)
        runtime.status, runtime.error = "opening", ""
        runtime.open(lambda ok, reason, uid=unit_id, expected=runtime: self._unit_ready(uid, ok, reason, expected),
                     candidate=candidate)
        if runtime.driver is not None and self.coordinator is not None:
            self.coordinator.replace_unit(unit_id, self._overlay_runtime(runtime))
            self.drivers_loaded = True
        self.state_revision += 1
        self._publish()

    def _probe_port(self, candidate, on_done=None):
        """Identify one port (open, discover_device, close; no motion) for the re-check and for
        OPENACE_UNIT_ADOPT. The answer goes to the table and, when the UID is an absent unit's, the port
        is handed to it."""
        key = self.runtime.port_key(candidate)
        unit = SimpleNamespace(id="probe", generation=candidate.generation, slots=DEFAULT_UNIT_SLOTS,
                               binding="usb_path:%s" % (candidate.by_path or candidate.device))
        probe = self.runtime.UnitRuntime(unit, self._runtime_bridge)
        probe.identify = lambda rt, observed: "identification only"
        probe.identification_only = True
        probe.started = self.reactor.monotonic()
        self._probes[key] = probe

        def done(ok, reason):
            uid = probe.observed.device if probe.observed is not None else None
            probe.close("identification only")
            if probe.session is not None:
                probe.session.shutdown("identification only")
            try:
                if uid:
                    self._ports.set(key, uid, *self._port_stamp(candidate))
                    owner = self._uid_owner(uid)
                    if owner is not None and self._unit_absent(owner):
                        self._hand_port(owner, candidate, [probe])
                    elif owner is None and on_done is None:
                        self._announce_new_ace(key, near=self._unit_named_by(candidate))
                if on_done is not None:
                    on_done(uid, probe.observed is not None)        # (UID or None, it answered)
            finally:
                self.state_revision += 1
                self._poke_handovers()
        # The reaper runs from the start (A1 review 5): a probe that never answers is abandoned at
        # REOPEN_DEADLINE_S and its port freed, rather than kept busy forever.
        self._poke_handovers()
        probe.open(done, candidate=candidate)

    def _poke_handovers(self):
        """Run the handover/probe timer now (it re-arms itself while there is work)."""
        if self._handover_timer is None:
            self._handover_timer = self.reactor.register_timer(self._run_handovers,
                                                               self.reactor.monotonic())
        else:
            self.reactor.update_timer(self._handover_timer, self.reactor.monotonic())

    def _reap_probes(self):
        now = self.reactor.monotonic()
        for key, probe in list(self._probes.items()):
            if probe.status in ("opening", "not started"):
                if now - probe.started < self.runtime.REOPEN_DEADLINE_S:
                    continue
                probe.abandon_reopen("identification did not answer")   # never answers late
                continue
            if probe.session is not None and probe.session.pending_termination():
                # Delta review L1: a probe's connection that has not ended within JOIN_DEADLINE_S is
                # no longer polled; its port stays busy while the thread lives, and the unit last on
                # that port says why.
                ended = probe.__dict__.setdefault("ended_at", now)
                if now - ended < self.runtime.JOIN_DEADLINE_S:
                    continue
                near = self._unit_named_by(probe.candidate) if probe.candidate is not None else None
                self._stuck_ports[key] = {"sessions": [probe.session], "unit": near}
                del self._probes[key]
                if near is not None:
                    self.units[near].error = self._previous_connection_words(near)
                continue
            del self._probes[key]

    def _unit_named_by(self, candidate):
        """The absent unit whose binding or last-seen hint names this port, for the console line."""
        for unit_id, rt in sorted(self.units.items()):
            if self._unit_connected(unit_id):
                continue
            hints = [rt.unit.binding]
            if rt.record.location:
                hints.append("usb_path:%s" % rt.record.location)
            if rt.record.adapter:
                hints.append("usb_serial:%s" % rt.record.adapter)
            for hint in hints:
                try:
                    self.runtime.resolve_binding(unit_id, hint, [candidate])
                    return unit_id
                except Exception:
                    continue
        return None

    def _note_link_losses(self):
        """Section 1.1: a unit whose live link was lost forgets its port's entry; the ACE behind that
        cable may have been swapped without USB noticing."""
        for unit_id, rt in sorted(self.units.items()):
            if getattr(rt, "_linked", False) and not self._unit_connected(unit_id):
                rt._linked = False
                # Not forgotten (review of e1f9773): the unit last there goes first, and its own
                # reopen identifies again whatever is behind the cable now.
                self._ports.unconfirm(self.runtime.port_key(rt.candidate))

    def _recheck_ports(self, now):
        """Section 1.1: while a unit with a firmware UID is absent, identify again (slowly, no motion)
        every port no unit holds. Skipped while the inventory is settling (udev's links) and for any
        port with an opener."""
        absent = [uid for uid in sorted(self.units) if self._unit_absent(uid)]
        if not absent or now < self._next_recheck or self.operation is not None:
            return                             # an operation (a reconnect) owns the ports meanwhile
        cache = self._candidate_cache()
        if cache.candidates is None or cache.needs_walk(self.runtime.inventory_fingerprint()):
            return
        self._next_recheck = now + PORT_RECHECK_S
        generations = {self.units[uid].unit.generation for uid in absent}
        busy = self._busy_ports()
        for candidate in cache.candidates:
            key = self.runtime.port_key(candidate)
            if candidate.generation not in generations or key in busy:
                continue
            owner = self._uid_owner(self._ports.uid(key))
            if owner is not None and self._unit_absent(owner):
                self._hand_port(owner, candidate, [])
                continue
            at = self._ports.identified_at(key)
            if at is not None and now - at < PORT_RECHECK_S:
                continue                       # identified moments ago: no second open for nothing
            self._probe_port(candidate)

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

    def _unit_heads_uncertain(self, unit_id):
        """RB-28 (Invariant S, R-h): a head whose record names this unit keeps that source as history
        (PERSISTED), to be corroborated by its sensor at the next press; a record already moving keeps
        its in-transit statement."""
        loaded = self.store.loaded
        for head, load in sorted(loaded.all().items()):
            d = load.destination
            if d is None or d.is_direct or d.unit != unit_id or load.moving:
                continue
            loaded.mark_uncertain(head, d, moved=False)

    def _refresh_effective_settings(self):
        # Parse defaults once at the binding boundary, after persisted fields and
        # explicit config overrides have been merged per field by the store.
        _config, _heads, units = parse_config(
            self._main_options, self._head_options, self.store.effective_registrations())
        self._unit_cfgs = units
        sources = self.store.effective_source_settings()
        self.path_clear_mm = {key: int(value["path_clear_mm"]) for key, value in sources.items()
                              if "path_clear_mm" in value}
        self.unload_modes = {key: value.get("unload_mode", "pairs") for key, value in sources.items()}
        if getattr(self, "coordinator", None) is not None:
            self.coordinator.config.path_clear_mm = dict(self.path_clear_mm)
            self.coordinator.config.unload_modes = dict(self.unload_modes)
            self.coordinator.config.source_settings = sources

    def _unit_settings_status(self):
        cfgs = list(self._unit_cfgs)
        origins = self.store.all_setting_origins("registration", [cfg.id for cfg in cfgs])
        return {cfg.id: {"effective": {key: value for key, value in vars(cfg).items() if key != "id"},
                         "origins": {key: origins[cfg.id].get(key, "default")
                                     for key in vars(cfg) if key != "id"}}
                for cfg in cfgs}

    def _source_settings_status(self):
        keys = ["%s:%d" % (uid, slot) for uid, unit in self.store.topology.units.items()
                for slot in range(unit.slots)]
        if not keys:
            return {}       # as before REL-03: with no slots, no settings are merged or validated
        # One merge and validation of every slot's settings, not one per slot (REL-03): values are
        # scalars, so a shallow copy per slot is as detached as the per-key result it replaces.
        sources = self.store.effective_source_settings()
        all_origins = self.store.all_setting_origins("source", keys)
        result = {}
        for key in keys:
            effective = dict(sources.get(key, {}))
            effective.setdefault("feeder_hold_mm", DEFAULT_FEEDER_HOLD_MM)
            origins = all_origins[key]
            origins.setdefault("feeder_hold_mm", "default")
            result[key] = {"effective": effective, "origins": origins,
                           "geometry": "declared" if "feeder_to_inlet_mm" in effective else "unestablished"}
        return result

    def _settings_status_sections(self):
        """(`unit_settings`, `source_settings`) for printer.openace, rebuilt only when an input changed.

        Inputs: the store object (a reset replaces it), its config revision, the parsed unit configs
        (`_refresh_effective_settings` replaces the list) and `StateStore.settings_inputs()` -- every
        registration/source record, override and the topology, each replaced, never edited in place.
        The key holds those objects, so a freed object's id can never be mistaken for a live one. The
        cached sections are only ever handed to `_json_safe`, which copies every container."""
        store = self.store
        key = (store, store.config_revision, self._unit_cfgs) + store.settings_inputs()
        cached = self.__dict__.get("_settings_status_cache")
        if (cached is not None and len(cached[0]) == len(key)
                and all(a is b or (type(a) is int and a == b) for a, b in zip(cached[0], key))):
            return cached[1]
        sections = (self._unit_settings_status(), self._source_settings_status())
        self._settings_status_cache = (key, sections)
        return sections
    def _unit_settings_busy(self, unit_id):
        if self.operation is not None:
            return "%s is in progress" % self.operation
        busy = self._busy_resources()
        if unit_id in busy["units"]:
            return busy["units"][unit_id]
        for head, load in self.store.loaded.all().items():
            if load.destination is not None and load.destination.unit == unit_id:
                return "head %s retains filament from unit %s; unload or resolve it first" % (head, unit_id)
        for (uid, _slot), head in self.store.topology.wiring.items():
            if uid == unit_id and head in busy["heads"]:
                return busy["heads"][head]
        runtime = self.units.get(unit_id)
        if runtime is not None and runtime.driver is not None:
            if runtime.driver.stop_obligations() and self.coordinator is not None:
                self.coordinator.settle_stops(unit_id)      # the next press confirms it first
            if runtime.driver.stop_obligations():
                return "unit %s has not confirmed that it stopped; check its connection, then try again" % unit_id
            snapshot = runtime.driver.snapshot()
            if snapshot.connected:
                for slot in snapshot.slots:
                    if slot.motion != "idle":
                        return "%s reports %s; wait for it to stop before changing settings" % (
                            slot_label(self.store.unit_letters, unit_id, slot.index), slot.motion)
        return ""

    def _activate_unit_settings(self, previous, current):
        self._refresh_effective_settings()
        changed = {uid for uid in set(previous["units"]) | set(current["units"])
                   if previous["units"].get(uid) != current["units"].get(uid)}
        for uid in sorted(changed):
            old = self.units.pop(uid, None)
            if self.coordinator is not None:
                self.coordinator.remove_unit(uid)
            if old is not None:
                old.close("unit registration/settings changed")
                self._retiring_units.append(old)
            if uid not in self.store.topology.units:
                continue
            unit = self.store.topology.units[uid]
            runtime = self.runtime.UnitRuntime(
                unit, self._runtime_bridge, driver_config=self._driver_config(unit),
                record=self._identity_record(uid))
            if old is not None and old.unit.generation == unit.generation:
                runtime.ids = old.ids
            self._wire_runtime(runtime)
            self.units[uid] = runtime
            # Only a unit connected on a port, or opening it, claims it: an absent unit's stale
            # candidate (on the printer, the very tty of the cable a new ACE is now behind) claims
            # nothing (A1 review 10).
            claimed = {rt.candidate.device: other for other, rt in self.units.items()
                       if other != uid and rt.candidate is not None
                       and (self._unit_connected(other) or self._unit_opening(rt))}
            try:
                candidate = runtime.bind(claimed=claimed)
            except Exception as exc:
                runtime.status, runtime.error = "unbound", str(exc)
                continue
            refusal = self._retired_port_refusal(candidate, wait=True)
            if refusal:
                runtime.status, runtime.error = "unbound", refusal
                continue
            runtime.open(lambda ok, reason, name=uid, expected=runtime:
                         self._unit_ready(name, ok, reason, expected), candidate=candidate)
            self.coordinator.replace_unit(uid, self._overlay_runtime(runtime))
        if self.routing is not None:
            self.routing.refresh()
        self.drivers_loaded = any(rt.driver is not None for rt in self.units.values())
        timer = getattr(self, "_hotplug_timer", None)
        if self.units and timer is None:
            self._hotplug_timer = self.reactor.register_timer(
                self._retry_unbound_units, self.reactor.monotonic() + UNBOUND_RETRY_S)
        elif not self.units and timer is not None:
            self.reactor.update_timer(timer, self.reactor.NEVER)
            self._hotplug_timer = None
        unavailable = ["unit %s unavailable: %s" % (uid, self.units[uid].error)
                       for uid in sorted(changed) if uid in self.units and self.units[uid].status in
                       ("unbound", "failed")]
        return "; ".join(unavailable)

    def _unit_settings_editor(self):
        return UnitSettingsEditor(self.store, self._persist_candidate, self._job_active,
                                  self._unit_settings_busy, self._activate_unit_settings,
                                  self.editor.read_only_reason,
                                  validate_candidate=self._unit_binding_problems,
                                  route_violations=self.editor.route_violations)

    def _unit_binding_problems(self, candidate):
        topology = self.store.configuration_topology(candidate)
        discovered = self._walk_candidates()
        # A connected port's established identity is useful even if sysfs temporarily
        # omitted it. This reads metadata; it never opens a second connection.
        known = {item.device for item in discovered}
        discovered += [rt.candidate for rt in self.units.values()
                       if rt.candidate is not None and rt.candidate.device not in known]
        claimed = {}
        adopting = set(topology.units) - set(self.store.topology.units) \
            if getattr(self, "_adopt_identity", None) else set()
        for uid, unit in sorted(topology.units.items()):
            try:
                port = self.runtime.resolve_binding(uid, unit.binding, discovered,
                                                    generation=unit.generation)
            except self.runtime.BindingNotFound:
                continue  # Registering an unplugged unit is supported.
            except self.runtime.DiscoveryError as exc:
                return str(exc)
            if port.device in claimed:
                # Unit-is-its-UID 1.6: units that BOTH have a firmware UID (or one of them is the ACE
                # being adopted, identified) may name one port: identification settles whose it is.
                # A unit without a UID beside one with a UID would be refused at every restart.
                pair = (claimed[port.device], uid)
                if all(self.store.unit_identity(other).get("device") or other in adopting
                       for other in pair) or adopting & set(pair):
                    continue
                return "units %s and %s select the same endpoint %s; no configuration was saved" % (
                    claimed[port.device], uid, port.device)
            claimed[port.device] = uid
        return ""

    def _retired_port_refusal(self, candidate, wait=False):
        retained, reason = [], ""
        for old in self._retiring_units:
            if old.session is None:
                continue
            pending = old.session.pending_termination()
            if pending and old.candidate is not None and old.candidate.device == candidate.device:
                pending = old.await_termination() if wait else pending
                if pending:
                    reason = str(pending)
            if pending:
                retained.append(old)
        self._retiring_units = retained
        return reason

    @staticmethod
    def _settings_options(gcmd, names, source=False):
        parameters = gcmd.get_command_parameters()
        # EXPECT_CONTEXT and ID are a screen's own correlation tokens: accepted and not interpreted.
        # EXPECT_SESSION / EXPECT_REVISION are the write fence, checked by `_fence`.
        unknown = (set(parameters) - ({"UNIT", "SLOT"} if source else {"UNIT"}) - {name.upper() for name in names}
                   - {"EXPECT_CONTEXT", "ID", "EXPECT_SESSION", "EXPECT_REVISION"})
        if unknown:
            raise gcmd.error("openace: unknown setting(s): %s" % ", ".join(sorted(unknown)))
        result = {name: parameters[name.upper()] for name in names if name.upper() in parameters}
        if result.get("usb_serial") and result.get("usb_path"):
            raise gcmd.error("openace: choose USB_SERIAL or USB_PATH, not both")
        if "usb_serial" in result:
            result["usb_path"] = None
        elif "usb_path" in result:
            result["usb_serial"] = None
        return result

    def _candidate_cache(self):
        """REL-04 F4: the shared result of the last full sysfs walk (see `CandidateCache`)."""
        cache = self.__dict__.get("_candidate_cache_obj")
        if cache is None:
            cache = self._candidate_cache_obj = self.runtime.CandidateCache(self.cost_report.counters)
        return cache

    def _walk_candidates(self):
        """Walk sysfs for every framing (no port is opened) and refresh the shared cache with the
        fingerprint taken just before. Operator commands always walk."""
        fingerprint = self.runtime.inventory_fingerprint()
        found = list(self.runtime.discover(list(self.runtime.FRAMINGS.values())))
        self._candidate_cache().record(fingerprint, found)
        return found

    def _refresh_candidates(self, walk=True):
        """List the supported USB devices attached right now (no port is opened) and record them for
        the screen. Returns (candidates, claimed, changed).

        `walk=False` (REL-04 F4) rebuilds the rows from the shared cache without touching sysfs: the
        rows still change when a unit is bound or removed (`claimed_by`), which reads no sysfs."""
        if walk or self._candidate_cache().candidates is None:
            candidates = self._walk_candidates()
        else:
            candidates = list(self._candidate_cache().candidates)
        # Unit-is-its-UID 1.9: a port is claimed only by a unit connected on it (or opening it), matched
        # by by-path and serial, never by tty name: an absent unit's stale tty claims nothing.
        key = self.runtime.port_key
        held = {key(rt.candidate): uid for uid, rt in self.units.items()
                if rt.candidate is not None and (self._unit_connected(uid) or self._unit_opening(rt))}
        claimed = {item.device: held[key(item)] for item in candidates if key(item) in held}
        rows = [{"device": item.device, "generation": item.generation,
                 "usb_serial": item.serial_number, "usb_path": item.by_path,
                 "claimed_by": claimed.get(item.device),
                 # The firmware UID this port identified as, when known (section 2).
                 "uid": (self._ports.uid(key(item)) if self._ports.confirmed(key(item)) else None)}
                for item in candidates]
        changed = rows != list(getattr(self, "unit_candidates", ()))
        if changed:
            # REL-04 F2b: a new list, and a new candidates_revision, only when the rows changed.
            self.unit_candidates = rows
            self.candidates_revision = self.__dict__.get("candidates_revision", 0) + 1
        return candidates, claimed, changed

    def _scan_candidates(self, eventtime=None):
        """Owner, 2026-11-27: a newly plugged-in ACE shows up on its own, with nothing to press. The
        same listing OPENACE_UNIT_SCAN does, on a timer; published only when it changed.

        REL-04 F4: sysfs is walked only when the USB inventory fingerprint moved since the last walk
        (and once more after that, for udev's links). The rows are rebuilt from the cached list on
        every tick, so `claimed_by` follows a unit being bound or removed with no walk."""
        self.cost_report.counters.add("candidate_ticks")
        try:
            walk = self._candidate_cache().needs_walk(self.runtime.inventory_fingerprint())
            if self._refresh_candidates(walk=walk)[2]:
                self._publish(verify=False)
        except Exception:
            logging.exception("openace: scanning for newly attached units failed")
        return self.reactor.monotonic() + CANDIDATE_SCAN_S

    def cmd_UNIT_SCAN(self, gcmd):
        candidates, claimed, _changed = self._refresh_candidates()
        rows = ["%s generation=%s serial=%s path=%s claimed_by=%s" % (
                    item.device, item.generation, item.serial_number, item.by_path, claimed.get(item.device))
                for item in candidates]
        self._publish()
        gcmd.respond_info("openace: " + ("; ".join(rows) if rows else "no supported USB candidates attached"))

    def cmd_UNIT_ADD(self, gcmd):
        self._fence(gcmd)
        options = self._settings_options(gcmd, UNIT_KEYS)
        if "generation" not in options:
            # Save what was detected, not nothing: an unsaved generation reads back as the default,
            # so an ACE 1 adopted from a screen (which sends only the USB key) would be opened as an
            # ACE 2 and never bind (driver-interface review, 2026-11-28).
            detected = self._detected_generation(options.get("usb_serial"), options.get("usb_path"))
            if detected:
                options["generation"] = detected
        self._apply(gcmd, self._unit_settings_editor().add(gcmd.get("UNIT"), options))

    def _adopt_unit(self, expected_revision, request):
        """(EditResult, unit id or None): registration, name and slot assignments as one commit. The
        generation is the attached device's, as OPENACE_UNIT_ADD detects it."""
        generation, identity = None, None
        if isinstance(request, dict) and expected_revision == self.store.config_revision:
            serial, path = request.get("usb_serial"), request.get("usb_path")
            serial = serial if isinstance(serial, str) else None
            path = path if isinstance(path, str) else None
            generation = self._detected_generation(serial, path)
            # Refusals that need no device come first (review 2026-12-06): identifying can take seconds
            # of reactor pumping, and a console ADOPT during a print must never stall the G-code queue.
            editor = self._unit_settings_editor()
            problem = (("%s is in progress" % self.operation) if self.operation is not None
                       else editor._problem(editor.free_unit_id()))
            if problem:
                return _UnitEditResult(False, problem), None
            # Unit-is-its-UID section 2: identify BEFORE saving. An ACE that is a registered unit is
            # that unit, and nothing is added; nothing is ever saved and then undone.
            refusal, identity = self._identify_for_adoption(serial, path)
            if refusal:
                return _UnitEditResult(False, refusal), None
        self._adopt_identity = identity
        try:
            result, unit_id = self._unit_settings_editor().adopt(expected_revision, request, generation,
                                                                 identity)
        finally:
            self._adopt_identity = None
        if result.ok:
            try:
                self._refresh_candidates()  # the adopted device reads as claimed in the same publish
            except Exception:
                # The unit is saved and active; a failed re-scan must not turn that into an error
                # (review 2026-11-28). The periodic scan catches up within ten seconds.
                logging.exception("openace: re-scan after adopting %s failed", unit_id)
        return result, unit_id

    def cmd_UNIT_ADOPT(self, gcmd):
        """OPENACE_UNIT_ADOPT USB_SERIAL=<s> | USB_PATH=<p> [NAME=<text>] [SLOTS=h3,h3,none,h1]:
        register an attached unit, name it and say which head each slot feeds, in one save. SLOTS is
        positional by slot; `none` or an empty entry leaves that slot unassigned."""
        self._fence(gcmd)
        parameters = gcmd.get_command_parameters()
        unknown = set(parameters) - {"USB_SERIAL", "USB_PATH", "NAME", "SLOTS", "EXPECT_CONTEXT", "ID",
                                     "EXPECT_SESSION", "EXPECT_REVISION"}
        if unknown:
            raise gcmd.error("openace: unknown setting(s): %s" % ", ".join(sorted(unknown)))
        serial, path = gcmd.get("USB_SERIAL", None), gcmd.get("USB_PATH", None)
        if bool(serial) == bool(path):
            raise gcmd.error("openace: OPENACE_UNIT_ADOPT needs USB_SERIAL or USB_PATH, one of them")
        request = {"name": gcmd.get("NAME", ""), "slots": []}
        request["usb_serial" if serial else "usb_path"] = serial or path
        for index, entry in enumerate(gcmd.get("SLOTS", "").split(",")):
            text = entry.strip()
            if not text or text.lower() == "none":
                continue
            request["slots"].append({"slot": index, "head": text})
        if self.operation is not None:
            raise gcmd.error("openace: %s is in progress; wait for it to finish" % self.operation)
        result, _unit_id = self._adopt_unit(self.store.config_revision, request)
        self._apply(gcmd, result)

    def _identify_for_adoption(self, usb_serial, usb_path):
        """(refusal, identity or None) for the attached device a USB key names. Not attached: ("",
        None), and the unit is registered unplugged, as before. Attached: identified NOW (about a
        second, no motion), never taken from the port table -- an ACE can be swapped behind a cable
        with no session open to notice. Waiting for another opener of the port, the identification
        and the end of its connection share one deadline, ADOPT_IDENTIFY_S, so a screen's request
        (15 s) always gets an answer. No answer: refused, nothing added."""
        try:
            found = self._walk_candidates()
        except Exception:
            return "", None
        candidate = None
        for item in found:
            if (usb_serial and item.serial_number == usb_serial) or (
                    usb_path and usb_path in (item.device, item.by_path, item.by_id)):
                candidate = item
                break
        if candidate is None:
            return "", None
        key = self.runtime.port_key(candidate)

        def connected_here():
            for unit_id, rt in sorted(self.units.items()):
                if (rt.candidate is not None and self.runtime.port_key(rt.candidate) == key
                        and self._unit_connected(unit_id)):
                    return "that is %s; nothing added" % self._unit_label(unit_id)
            return ""
        refusal = connected_here()
        bridge = getattr(self, "_runtime_bridge", None)
        if refusal or bridge is None:
            return refusal, None
        no_answer = ("the ACE on that USB connection did not answer; nothing added. Check that it is "
                     "switched on, then try again")
        deadline = self.reactor.monotonic() + ADOPT_IDENTIFY_S
        while key in self._busy_ports() and self.reactor.monotonic() < deadline:
            bridge.pump()
        refusal = connected_here()           # a reopen that finished meanwhile put a unit there
        if refusal:
            return refusal, None
        if key in self._busy_ports():
            return no_answer, None
        answer = {}
        self._adopt_identifying.add(key)
        try:
            self._probe_port(candidate, on_done=lambda found_uid, answered: answer.update(
                uid=found_uid, answered=answered))
            while "uid" not in answer and self.reactor.monotonic() < deadline:
                bridge.pump()
            if "uid" not in answer and key in self._probes:
                self._probes[key].abandon_reopen("identification did not answer")
            # Its own connection must be gone before a unit opens the port.
            while key in self._probes and self.reactor.monotonic() < deadline + ADOPT_REAP_S:
                self._reap_probes()
                bridge.pump()
        finally:
            self._adopt_identifying.discard(key)
        uid = answer.get("uid")
        if not answer.get("answered"):
            return no_answer, None
        owner = self._uid_owner(uid)
        if owner is not None:
            if self._unit_absent(owner):
                self._hand_port(owner, candidate, [])
            return "that is %s; nothing added" % self._unit_label(owner), None
        if key in self._probes:
            # It answered; only its identification connection is slow to end. The port stays busy
            # until it has, and the new unit connects at the next retry after that.
            logging.info("openace: the identification of %s is still closing; the new unit connects "
                         "once it has", candidate.device)
        if not uid:
            return "", None                  # 1.8: an ACE with no firmware UID keeps binding identity
        return "", {"location": candidate.by_path or candidate.device,
                    "adapter": candidate.serial_number, "device": uid}

    def _detected_generation(self, usb_serial, usb_path):
        """The generation of the attached device this USB key names, or None when it is not attached
        (registering an unplugged unit is supported; it keeps the default)."""
        try:
            found = self._walk_candidates()
        except Exception:
            return None
        for candidate in found:
            if usb_serial and candidate.serial_number == usb_serial:
                return candidate.generation
            if usb_path and usb_path in (candidate.device, candidate.by_path, candidate.by_id):
                return candidate.generation
        return None

    def cmd_UNIT_SET(self, gcmd):
        self._fence(gcmd)
        options = self._settings_options(gcmd, UNIT_KEYS)
        self._apply(gcmd, self._unit_settings_editor().set_unit(gcmd.get("UNIT"), options))

    def cmd_UNIT_REMOVE(self, gcmd):
        """OPENACE_UNIT_REMOVE UNIT=<id> [UNMAP=1]: forget a unit. With UNMAP=1 its slots are
        unassigned first, so a screen removes a unit with one command and never deals in tool numbers
        (screen review 2026-11-28). The two saves are separate: if the second fails the unit is left registered
        with no slots assigned, which is visible and harmless, and the same command finishes the job.
        A head that still holds this unit's filament is named and the removal refused: unload it first,
        or its filament would belong to a unit that no longer exists."""
        self._fence(gcmd)
        unit = gcmd.get("UNIT")
        if gcmd.get_int("UNMAP", 0):
            holding = sorted(
                head for head in self.store.topology.heads
                for load in [self.store.loaded.get(head)]
                if load.state == "loaded" and load.destination is not None
                and not load.destination.is_direct and load.destination.unit == unit)
            if holding:
                raise gcmd.error("openace: %s still holds filament from %s; unload it first"
                                 % (", ".join("Head %d" % (self.store.topology.heads[h].extruder_index + 1)
                                              for h in holding), unit))
            slots = sorted({d.slot for d in self.store.default_map.assigned().values()
                            if not d.is_direct and d.unit == unit})
            if slots:
                self._apply(gcmd, self.editor.assign_slots(
                    self.store.config_revision, [{"unit": unit, "slot": slot, "head": None} for slot in slots]))
        self._apply(gcmd, self._unit_settings_editor().remove(unit))

    def cmd_SOURCE_SET(self, gcmd):
        self._fence(gcmd)
        names = ("path_clear_mm", "unload_mode", "feeder_hold_mm", "feeder_to_inlet_mm")
        options = self._settings_options(gcmd, names, source=True)
        self._apply(gcmd, self._unit_settings_editor().set_source(
            gcmd.get("UNIT"), gcmd.get_int("SLOT", minval=0), options))

    def cmd_SOURCE_RESET(self, gcmd):
        self._fence(gcmd)
        fields = tuple(field.strip().lower() for field in gcmd.get("FIELDS").split(",") if field.strip())
        self._apply(gcmd, self._unit_settings_editor().reset_source(
            gcmd.get("UNIT"), gcmd.get_int("SLOT", minval=0), fields))

    def _driver_config(self, unit):
        cfg = self._unit_cfg(unit.id)
        return AceConfig(slots=unit.slots, assist_mode=cfg.assist_mode,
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

    def _sensor_to_nozzle_mm(self):
        """PURGE-02: per-head `[openace_head] sensor_to_nozzle_mm`, the measured push; None = not measured."""
        return dict((cfg.id, cfg.sensor_to_nozzle_mm) for cfg in self._head_cfgs)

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
        self._publish(verify=False)      # lane_data `loaded` / `load_evidence` follow every record change
        self._log_hand_loaded(head)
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

    def _log_hand_loaded(self, head):
        """Say when a head starts or stops holding hand-loaded filament, since that switches its ACE tools
        off and on (operator, 2026-09-24: a manual load "should be logged")."""
        now = head in hand_loaded_heads(self.store)
        known = getattr(self, "_hand_loaded_known", set())
        if now == (head in known):
            return
        # Slot labels, never tool numbers (owner: user text names slots and heads).
        slots = sorted({(d.unit, d.slot) for d in self.store.default_map.assigned().values()
                        if d.head == head and not d.is_direct})
        names = ", ".join("%s:%d" % s for s in slots)
        if now:
            known.add(head)
            if names:
                msg = ("openace: head %s holds hand-loaded filament; its slots (%s) can load once it is "
                       "pulled out and its filament sensor reads clear" % (head, names))
            else:
                msg = "openace: head %s holds hand-loaded filament" % head   # no ACE slot to block
        else:
            known.discard(head)
            msg = ("openace: head %s no longer holds hand-loaded filament; its slots (%s) can load again"
                   % (head, names) if names else "openace: head %s no longer holds hand-loaded filament" % head)
        msg = self._say(msg)
        self._hand_loaded_known = known
        logging.info("%s", msg)
        try:
            self.gcode.respond_info(msg)
        except Exception:
            pass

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
        # The tool the print last selected successfully: what a recovery after power loss selects again
        # to turn the feed assist back on (WM+ saved-print Continue, owner 2026-11-28).
        job["current_tool"] = self._print_tool if self.job_active else None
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
            entry["id_space"] = "unavailable" if (session is not None and session.id_space_exhausted) \
                else "ok"
            entry["ids_remaining"] = session.ids_remaining() if session is not None else None
            if entry["id_space"] == "unavailable":
                entry["id_pool"] = session.ids.status()
                entry["action"] = ("ordinary request IDs are temporarily in use or waiting for the "
                                   "late-response guard; inspect the connection and retry when IDs "
                                   "become eligible. Stop IDs are reserved separately.")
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
                    entry["action"] = ("unit %s is not connected (%s); its port is still present: the "
                                       "next load, unload or Resume reopens and re-identifies it"
                                       % (unit_id, why))
                else:
                    entry["action"] = ("unit %s is not connected (%s) and its port is not attached; "
                                       "check its connection, then try again" % (unit_id, why))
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
                               "unknown until the next load or unload confirms the stop"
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

    # Building the full status costs tens of milliseconds on the printer's controller, and Klipper's
    # reactor is single-threaded: every status subscriber and every helper that reads openACE status
    # pays it again (measured 2026-11-27: the reactor was ~100% busy building status while idle, and
    # ACE replies timed out behind it). One build serves all readers for this long.
    STATUS_CACHE_S = 0.5

    def get_status(self, eventtime):
        self.cost_report.counters.add("status_reads.openace")
        ttl = self.__dict__.get("_status_cache_s", 0.0)
        if ttl:
            cached = self.__dict__.get("_status_cache")
            now = time.monotonic()
            if cached is not None and now - cached[0] < ttl:
                return cached[1]
            status = self._get_status_now()
            self._status_cache = (time.monotonic(), status)
            return status
        return self._get_status_now()

    def _get_status_now(self):
        self.cost_report.counters.add("status_builds.openace")
        status = self._build_status()
        status["devices"] = self._device_status()
        status["recovery"] = self.resume_transaction.status()
        # Top-level for Moonraker subscriptions and UIs.
        status["adaptive_swap"] = (getattr(self.coordinator, "adaptive_status", None)
                                   if self.coordinator is not None else None)
        status["load_verify"] = (getattr(self.coordinator, "load_verify", None)
                                 if self.coordinator is not None else None)
        status["path_clear_mm"] = dict(self.path_clear_mm)
        status["unload_modes"] = dict(self.unload_modes)
        status["unit_settings"], status["source_settings"] = self._settings_status_sections()
        status["unit_discovery"] = list(getattr(self, "unit_candidates", ()))
        status["unload"] = getattr(self.coordinator, "unload_status", {})
        status["edge_feed"] = getattr(self.coordinator, "edge_feed_status", {})
        status["hub_check"] = getattr(self.coordinator, "hub_check_status", {})
        status["assist"] = self.coordinator.buffer_status() if self.coordinator else {}
        status["alerts"] = self._alerts()
        status["tip_shaping"] = self._tip_status()
        status["printer_target"] = self._printer_target_status()
        # REL-04 F2a: on the fully assembled, cleaned output only. Always a new top-level dict.
        served, reused = reuse_equal_sections(self._json_safe(status), self.__dict__.get("_status_served"))
        self._status_served = served
        if reused:
            self.cost_report.counters.add("sections_reused", reused)
        return served

    def _printer_target_status(self):
        """`printer_target`: the printer target's own facts (e.g. the ZR-Ultra purge position it last
        used). Never raises: status is read mid-print."""
        target_status = getattr(getattr(self, "printer_actions", None), "target_status", None)
        if target_status is None:
            return {}
        try:
            return dict(target_status() or {})
        except Exception:
            logging.exception("openace: printer target status failed")
            return {}

    def _tip_status(self):
        """`tip_shaping` (TIP-01 section 4): no move lists (a screen reads them with
        OPENACE_TIP_PROFILE_GET when `profiles_revision` changes); `in_use_by` is built once per
        revision and label set, never per poll."""
        book = self.tip_book
        letters = tuple(sorted(self.store.unit_letters.items()))
        key = (book.revision, letters, id(book.recipe))
        cached = self.__dict__.get("_tip_profiles_cache")
        if cached is None or cached[0] != key:
            from openace.binding.tip_commands import profile_summary
            rows = []
            for profile in book.profiles():
                row = profile_summary(book, profile, False)
                row["in_use_by"] = [{"kind": kind, "id": ident, "label": self._tip_where(kind, ident)}
                                    for kind, ident in book.in_use_by(profile.name)]
                rows.append(row)
            cached = (key, rows, book.effective_material_map())
            self._tip_profiles_cache = cached
        last = getattr(self.coordinator, "tip_last", None) if self.coordinator is not None else None
        if last:
            last = dict(last)
            last["reason"] = user_text(last.get("reason", ""), self.store.topology.units,
                                       self.store.topology.heads, self.store.unit_letters)
        return {"recipe_version": book.version, "profiles_revision": book.revision,
                "available": book.recipe is not None,
                "unavailable_reason": book.recipe_problem if book.recipe is None else "",
                "profiles": cached[1], "material_map": cached[2], "last": last or None}

    def _progress_event(self, event, value):
        if event == "plan":
            self.progress.plan(value)
        elif event == "phase":
            self.progress.phase(value)
            if value in PHASE_STEPS and not (value == "unload" and (self.progress.operation or {}).get("kind") != "unload"):
                # (a swap's unload names the OUTGOING slot: the coordinator says it)
                self._progress_step(PHASE_STEPS[value])
        elif event == "attempt":
            self.progress.attempt(*value)
        elif event == "detail":
            self.progress.detail(value)
            # (a hub check probes the head's OTHER slots: until the first probe it names the head only)
            self._progress_step(value, own_source=value != "hub_check")
        elif event == "phase_done":
            self.progress.phase_done(value)
        elif event == "step":
            key, source = value if isinstance(value, tuple) else (value, None)
            self._progress_step(key, source)

    def _progress_step(self, key, source=None, own_source=True):
        """UX-11: the running row says what is happening now, in labels ("Feeding B1 to Head 4").
        `source` names the slot that moves when it is not the operation's own."""
        if not self.progress.running():
            return
        op = self.progress.operation
        words = step_words(key, op.get("head"), source or (op.get("source") if own_source else None))
        if words:
            self.progress.step(key, self._say(words))

    def _operation_id(self, gcmd):
        """The caller's ID= (echoed in openace_progress), or None for openACE's own."""
        try:
            value = gcmd.get("ID", None)
        except Exception:
            value = None
        if value is None:
            return None
        if not ID_PATTERN.match(value):
            raise gcmd.error("openace: ID must be 1-96 characters of A-Z a-z 0-9 _ -")
        return value

    def _progress_result(self, ok, error=None):
        """Close the progress row: what the screen learns the operation's outcome from."""
        if not self.progress.running():
            return
        if ok:
            self.progress.finish("complete")
            try:
                self.derate_dryers_for_print()          # a load may have just put this unit's filament in a head
            except Exception:
                logging.exception("openace: dryer check after the operation failed")
            return
        by_id = self.__dict__.get("_stop_requested") == self.progress.operation["id"]
        stopped = (self.__dict__.get("_stopped_progress") == self.progress.operation["id"]
                   and getattr(self.coordinator, "operator_stop", False))
        if by_id or (not self.job_active and stopped):
            # (any stop counts outside a print, with or without an operation id: hardware 2026-11-29,
            # an idle Load stopped through openace/abort left "Press Resume to continue the print")
            self._stop_requested = None
            if not self.job_active and getattr(self.coordinator, "paused", None):
                # Outside a print, the operator's stop is the whole story: nothing is waiting on a
                # RESUME, so no pause is left behind to block the next command.
                self.coordinator.resume()
            self.progress.finish("stopped", "stopped by the operator" if self.job_active else
                                 self._stopped_text(self.progress.operation))
            return
        paused = getattr(self.coordinator, "paused", None) if self.coordinator is not None else None
        message = str(error) if error is not None else (paused or {}).get("reason") or self.last_error or ""
        text = self._say(message)
        if paused:
            # The screen shows this row's message: give it the same plain words as the attention, never
            # the console's "openace: selecting T6 failed at feed: ..." (owner, 2026-11-29).
            try:
                shown = (self._ui_content() or {}).get("attention") or {}
                # A config notice (REL-02) is not this pause's story: never its progress text.
                if shown.get("message") and shown.get("code") != "config_notice":
                    text = shown["message"]
            except Exception:
                logging.exception("openace: plain progress message")
        self.progress.finish("paused" if paused else "failed", text)

    def _stopped_text(self, operation):
        """What a stop outside a print says: the head was left as it was (owner, 2026-11-29)."""
        head = (operation or {}).get("head")
        if not head:
            return "Stopped."
        return self._say("Stopped. head %s was not %s." % (
            head, "unloaded" if (operation or {}).get("kind") == "unload" else "loaded"))

    def _refresh_editor_revision(self):
        """`openace_editor.revision`, brought up to date; `openace_ui.editor_revision` is the same number."""
        return self._editor_state()["revision"]

    def _editor_key(self):
        """REL-04 F2b: everything the editor content shows, as VALUES compared with `==` (never snapshot
        objects: a new snapshot arrives with every status sample). It only decides when to rebuild; the
        rebuilt content decides the revision, so an extra input costs a rebuild, never a spurious move."""
        self.cost_report.counters.add("editor_signatures")
        store = self.store
        # One pass over the unit snapshots serves the identities, the presence and `connected`.
        snaps, identities, presence = self._unit_views().views(self.units, store.identities)
        snaps = dict(snaps)
        registrations = self._effective_registrations()
        units = []
        for unit_id in sorted(store.topology.units):
            runtime = self.units.get(unit_id)
            snap = snaps.get(unit_id)
            connected = bool(snap.connected) if snap is not None else False
            record = getattr(runtime, "record", None)
            try:
                observed = record.describe() if record is not None else None
            except Exception:
                observed = None
            units.append((unit_id, connected, bool(getattr(runtime, "unidentified", False)), observed,
                          (store.unit_identities.get(unit_id) or {}).get("device"),
                          tuple(sorted((registrations.get(unit_id) or {}).items()))))
        return (str(self.session_id), store, store.config_revision,
                tuple(sorted(identities.items())),
                tuple(sorted(k for k, there in presence.items() if there is False)),
                tuple(sorted(store.unit_names.items())), tuple(sorted(store.unit_letters.items())),
                tuple(units), self.__dict__.get("candidates_revision", 0))

    def _effective_registrations(self):
        """`store.effective_registrations()`, derived once per registrations document. An edit replaces
        `store.registrations` (a deep copy, then a swap; never changed in place), and the config
        overrides are fixed for the life of the store, so those objects key it."""
        store = self.store
        key = (store, store.registrations, store.registration_overrides)
        cached = self.__dict__.get("_effective_registrations_cache")
        if cached is None or any(a is not b for a, b in zip(cached[0], key)):
            cached = (key, store.effective_registrations())
            self._effective_registrations_cache = cached
        return cached[1]

    def _editor_state(self):
        """The served `openace_editor` content. Rebuilt when the key moves; the revision moves only when
        the rebuilt content (its `revision` aside) differs from the previous one -- two screen paths
        refuse a write when the revision moved, so a no-op edit, a re-scan with the same rows or a
        reconnect that restores identical data must not move it. Revisions only increase."""
        key = self._editor_key()
        cached = self.__dict__.get("_editor_cache")
        if cached is not None and cached[0] == key:
            return cached[2]
        body = self._editor_body()
        if cached is not None and cached[1] == body:
            served = cached[2]
        else:
            self._editor_revision = self.__dict__.get("_editor_revision", 0) + 1
            served = dict(body, revision=self._editor_revision)
        self._editor_cache = (key, body, served)
        return served

    def _editor_content(self):
        """A fresh build of the editor content with the current revision (never cached)."""
        body = self._editor_body()
        return dict(body, revision=self._refresh_editor_revision())

    def _editor_body(self):
        """The on-demand lookup an editor screen reads (contract v1): what can be edited and what a
        change would affect. Not for live drawing; `openace_ui` is. `revision` is a 0 placeholder,
        filled in by `_editor_state`."""
        self.cost_report.counters.add("status_builds.openace_editor")
        identities = self.identity_view()
        topo = self.store.topology
        tools = dict(self.store.default_map.assigned())

        def filament(ident):
            if ident is None:
                return None
            # COLOR-01: `color` is "" or "#RRGGBB"; `transparent` says clear filament.
            return {"material": ident.material or "", "color": opaque_part(ident.color or ""),
                    "transparent": is_clear(ident.color), "name": ident.display_name() or "", "vendor": ident.vendor or "", "line": ident.line or "",
                    "color_name": ident.color_name or "", "temp": int(ident.nozzle_temp or 0),
                    "bed": int(ident.bed_temp or 0), "spool_id": ident.spool_id}

        empty = self._publication_presence()
        units = {}
        for unit in sorted(topo.units.values(), key=lambda u: u.id):
            runtime = self.units.get(unit.id)
            view = getattr(runtime, "view", None)
            try:
                connected = bool(view.snapshot().connected)
            except Exception:
                connected = False
            registration = self.store.effective_registrations().get(unit.id, {})
            observed = self.store.unit_identities.get(unit.id, {})
            try:
                described = runtime.describe() if runtime is not None else {}
            except Exception:
                described = {}
            slots = []
            for index in range(unit.slots):
                key = "%s:%d" % (unit.id, index)
                row = {"index": index, "head": topo.wiring.get((unit.id, index)),
                       "tools": sorted(t for t, d in tools.items()
                                       if d.unit == unit.id and d.slot == index),
                       "filament": filament(identities.get(key))}
                if empty.get(key) is False and row["filament"] is not None:
                    # The slot is empty: these are the LAST filament's details, offered as the default
                    # when editing, not what the slot holds (openace_ui shows the slot blank).
                    row["last_known"] = True
                slots.append(row)
            units[unit.id] = {"name": ("" if self.store.unit_names.get(unit.id) in (None, unit.id) else self.store.unit_names.get(unit.id)),
                              # The unit's display letter; its slots read "<label>1", "<label>2", ...
                              "label": self.store.unit_letters.get(unit.id),
                              "generation": unit.generation, "connected": connected,
                              "usb_serial": registration.get("usb_serial"),
                              "usb_path": registration.get("usb_path"),
                              "device": observed.get("device"),
                              # Unit-is-its-UID 1.7: registered with records but no recorded identity,
                              # so it cannot tell whether an attached ACE is it. The screen offers Remove.
                              "unidentified": bool(getattr(runtime, "unidentified", False)),
                              "observed_device": described.get("identity"),
                              "slots": slots}
        heads = {}
        for head in sorted(topo.heads.values(), key=lambda h: h.id):
            feed = topo.feed(head.id)
            heads[head.id] = {"feed": feed,
                              "tools": sorted(t for t, d in tools.items() if d.head == head.id and d.is_direct),
                              "filament": filament(identities.get(head.id)) if feed == "direct" else None}
        return {"schema": 1, "session": str(self.session_id),
                # Capabilities a screen checks before enabling writes: 1 = every editing command
                # enforces EXPECT_SESSION / EXPECT_REVISION; `tool_maps` = the atomic map edit exists.
                "write_fence": 1, "tool_maps": 1, "slot_assign": 1,
                "max_virtual_tools": int(self.store.default_map.max_tools),
                "config_revision": int(self.store.config_revision),
                "revision": 0,
                "units": units, "heads": heads,
                # An unclaimed candidate carries the letter it WOULD get if adopted now (the lowest
                # free one); a claimed one carries its unit's letter. `slots`: how many slots the
                # unit has (its registered count once claimed, the count an adoption gives it before).
                "candidates": [dict(row, label=(self.store.unit_letters.get(row.get("claimed_by"))
                                                if row.get("claimed_by") else
                                                next_free_letter(self.store.unit_letters.values())),
                                    slots=int(topo.units[row["claimed_by"]].slots
                                              if row.get("claimed_by") in topo.units else DEFAULT_UNIT_SLOTS))
                               for row in getattr(self, "unit_candidates", ())],
                "tools": {str(t): {"head": d.head, "source": source_key(d)} for t, d in sorted(tools.items())}}

    def _ui_unit_error(self, text):
        """A unit's error as a person reads it, relabelled once per text and configuration."""
        if not text:
            return None
        cache = self.__dict__.setdefault("_ui_error_words", {})
        key = (str(text), self.store.config_revision)
        words = cache.get(key)
        if words is None:
            if len(cache) > 64:
                cache.clear()
            words = cache[key] = self._relabel(str(text))
        return words

    def _ui_content(self):
        connected, dryers = {}, set()
        unit_states = {unit_id: (bool(getattr(runtime, "unidentified", False)),
                                 self._ui_unit_error(getattr(runtime, "error", "")))
                       for unit_id, runtime in self.units.items()}
        for unit_id, runtime in self.units.items():
            view = getattr(runtime, "view", None)
            try:
                connected[unit_id] = bool(view.snapshot().connected)
            except Exception:
                connected[unit_id] = False
            try:
                if view.capabilities().dryer:
                    dryers.add(unit_id)
            except Exception:
                pass
        coordinator = self.coordinator
        paused = getattr(coordinator, "paused", None) if coordinator is not None else None
        if paused is None:
            paused = self._feed_path_pause()
        try:
            alerts = list(coordinator.assist_alerts()) if coordinator is not None else []
        except Exception:
            alerts = []
        identities = self.identity_view()
        try:
            self._refresh_editor_revision()
            self._editor_refresh_failed = False
        except Exception:
            # The screen status must keep updating: it shows the previous editor revision until the
            # editor content can be built again. Logged once per failure episode, not on every build.
            if not self.__dict__.get("_editor_refresh_failed"):
                self._editor_refresh_failed = True
                logging.exception("openace: the editor content could not be built; openace_ui keeps "
                                  "editor_revision %s", self.__dict__.get("_editor_revision", 0))
        job_map = self._job_map if self.job_active else None
        try:
            job_tools = dict(job_map.assigned()) if job_map is not None else None
        except Exception:
            job_tools = None
        try:
            spent = [source_key(o.destination) for o in coordinator.buffer_owners.values()
                     if getattr(o, "spent", False)] if coordinator is not None else []
        except Exception:
            spent = []
        content = build_ui(self.session_id, self.store.config_revision, self.store, self.operation,
                        bool(self.job_active), paused, connected, self._publication_presence(),
                        self._head_sensor_readings(), identities, dryers, alerts,
                        job_tools=job_tools, editor_revision=self.__dict__.get("_editor_revision", 0), spent=spent,
                        resuming=getattr(self.resume_transaction, "stage", None),
                        tip_slots=dict(self.tip_book.slots), tip_heads=dict(self.tip_book.heads),
                        unit_states=unit_states)
        notice = self._config_notice()
        content["config_notice"] = notice
        if content.get("attention") is None and notice is not None and self._config_notice_may_be_attention():
            content["attention"] = dict(notice)
        # RB-14: the start-up hold, kept local here so ui_status.py stays untouched.
        if isinstance(content.get("job"), dict):
            content["job"]["hold"] = self._hold_status()
        if isinstance(content.get("features"), list) and "start_hold" not in content["features"]:
            content["features"].append("start_hold")
        content["retired_warnings"] = list(self._warnings_retired)
        content["unclaimed_candidates"] = sum(
            row["claimed_by"] is None and bool(row["usb_serial"] or row["usb_path"])
            for row in getattr(self, "unit_candidates", ()))
        return content

    def _feed_path_pause(self):
        """A pause openACE did not make, with the printer's own feed-path switch reading tension on a
        head fed from a unit: the printer paused for a snag or tangle. Live 2026-11-27: the vendor's
        tangle pause (ZRU-M006) left the screen with nothing from openACE to show. The finding is
        kept until the print leaves the pause, because the switch releases once someone frees the
        filament. None when there is nothing to say; never raises."""
        try:
            if self._print_state() != "paused":
                self._feed_path_latch = None
                return None
            latch = getattr(self, "_feed_path_latch", None)
            if latch is not None:
                return latch
            printer = getattr(self.coordinator, "printer", None)
            check = getattr(printer, "feed_path_problem", None)
            if check is None:
                return None
            job_map = self._job_map if self.job_active else None
            tools = dict((job_map or self.store.default_map).assigned())
            for head, load in sorted(self.store.loaded.all().items()):
                d = load.destination
                if load.state != "loaded" or d is None or d.is_direct or not check(head):
                    continue
                tool = next((t for t, dest in sorted(tools.items()) if dest == d), None)
                self._feed_path_latch = {
                    "stage": "tangle", "head": head, "tool": tool,
                    "reason": "The filament feeding %s is snagged or tangled, and the printer paused. Free "
                              "the spool, the tube and the feeder so the filament pulls easily, then "
                              "press Resume." % head}
                return self._feed_path_latch
        except Exception:
            logging.exception("openace: could not read the feed path for a pause")
        return None

    # How long a (warning, critical) alert must stand before it is said on the console.
    ALERT_SAY_AFTER_S = (20.0, 6.0)

    # How often the alert timer looks (REL-04 F3). One `assist_alerts()` call a second.
    ALERT_TICK_S = 1.0

    def _alerts(self):
        """Top-severity operator alerts (track 1 I9), always a list. Shown whatever print_stats says: a
        native suspension or a failed pause can leave it reading "printing" while the hazard remains
        (review F9). Pure (REL-04 F3): a status read lists them and changes nothing; saying them on the
        console is `_announce_alerts`'s job, on its own timer."""
        alerts = []
        if self.coordinator is not None:
            try:
                alerts = list(self.coordinator.assist_alerts())
            except Exception:
                logging.exception("openace: assist alerts could not be built")
        # A person reads `message`: units and slots by their labels. `unit` and `slot` keep the ids.
        return [dict(alert, message=self._relabel(alert.get("message"))) for alert in alerts]

    def _arm_alert_timer(self):
        """At klippy:ready, with or without a coordinator. It keeps running through a shutdown (an
        unconfirmed assist stop matters most then) and is cancelled only at klippy:disconnect."""
        if self.__dict__.get("_alert_timer") is None:
            self._alert_timer = self.reactor.register_timer(
                self._announce_alerts, self.reactor.monotonic() + self.ALERT_TICK_S)

    def _cancel_alert_timer(self):
        timer = self.__dict__.get("_alert_timer")
        if timer is not None:
            self._alert_timer = None
            try:
                self.reactor.unregister_timer(timer)
            except Exception:
                logging.exception("openace: the alert timer could not be cancelled")

    def _announce_alerts(self, eventtime):
        """The alert timer: never raises out of the reactor, always re-arms."""
        try:
            self._announce_alerts_once()
        except Exception:
            logging.exception("openace: announcing alerts failed")
        return self.reactor.monotonic() + self.ALERT_TICK_S

    def _announce_alerts_once(self):
        """Say each alert once, when it has stood for its grace period; one that clears and comes back
        is said again. Every stop openACE sends is "unconfirmed" for the second or two until a status
        sample confirms it, so an alert is SAID only once it has stood for a while (owner, 2026-11-27:
        the console was flooded with "could not confirm ... stopped" during ordinary loads, and "unplug
        it now" was printed for stops that confirmed moments later). It is still listed at once."""
        alerts = self._alerts()
        keys = {(a["kind"], a["unit"], a["slot"]) for a in alerts}
        known = self.__dict__.get("_alerts_known", set()) & keys
        now = self.reactor.monotonic()
        first = self.__dict__.setdefault("_alerts_first_seen", {})
        for key in list(first):
            if key not in keys:
                del first[key]
        for alert in alerts:
            key = (alert["kind"], alert["unit"], alert["slot"])
            grace = self.ALERT_SAY_AFTER_S[alert.get("severity") == "critical"]
            if now - first.setdefault(key, now) < grace:
                continue
            if key not in known:
                known.add(key)
                critical = alert.get("severity") == "critical"
                msg = "openace: %s: %s" % ("CRITICAL" if critical else "WARNING", alert["message"])
                (logging.error if critical else logging.warning)("%s", msg)
                try:
                    self.gcode.respond_info(msg)
                except Exception:
                    pass
        self._alerts_known = known

    def _json_safe(self, value, path="openace"):
        """The last boundary before Klipper's JSON encoder, where an unencodable value is a SHUTDOWN
        (live 2026-09-27: a Waiter in an owner record ended a print). Plain data is copied through;
        anything else is dropped and its path logged once, so a defect is visible but never fatal.

        The path is carried as a chain of (parent, separator, part) links and only formatted into
        text when something is dropped (REL-03: formatting ~500 paths per build that nobody read was
        a third of the build). `_json_path_text` produces exactly the text the eager form did."""
        return self._json_clean(value, path)

    def _json_clean(self, value, path):
        if value is None or isinstance(value, (str, bool, int, float)):
            return value
        if isinstance(value, (list, tuple)):
            out = []
            for i, v in enumerate(value):
                # The exact built-in scalar types are returned unchanged by the call, so they skip it.
                clean = v if type(v) in _JSON_LEAF_TYPES else self._json_clean(v, (path, "[", i))
                if clean is not _DROPPED:
                    out.append(clean)
            return out
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if not isinstance(k, (str, int, float, bool)) and k is not None:
                    self._note_dropped("%s.<%s key>" % (self._json_path_text(path), type(k).__name__))
                    continue
                clean = v if type(v) in _JSON_LEAF_TYPES else self._json_clean(v, (path, ".", k))
                if clean is not _DROPPED:
                    out[k] = clean
            return out
        self._note_dropped("%s (%s)" % (self._json_path_text(path), type(value).__name__))
        return _DROPPED

    @staticmethod
    def _json_path_text(path):
        """A lazy `_json_clean` path as text: `parent[i]` for a list index, `parent.key` for a key."""
        parts = []
        while not isinstance(path, str):
            path, separator, part = path
            parts.append("[%d]" % part if separator == "[" else ".%s" % (part,))
        parts.append(path)
        return "".join(reversed(parts))

    def _note_dropped(self, where):
        seen = self.__dict__.setdefault("_dropped_status_paths", set())
        if where not in seen:
            seen.add(where)
            logging.error("openace: dropped a non-JSON value from printer status at %s; this is a bug", where)

    def _build_status(self):
        return build_status(self.store, self.config, self.ownership, self.session_id, self.state_revision,
                            self._job_status(), self.operation, self.last_error, self.inventory_publication,
                            self.drivers_loaded, self.persistence, self.heater_routing,
                            self.heater_routing_reason, self._pending_temp, self.expectations.exps.declared,
                            self.declined_commands, self._job_map, self._publication_presence(),
                            self._head_sensor_readings(), self.identity_view())

    def _head_sensor_readings(self):
        """Each head's presence sensor, read now. Nothing without a printer target, and None for a head
        whose sensor cannot report presence or cannot be read."""
        actions = self.printer_actions
        out = {}
        if actions is None:
            return out
        for head in self.store.topology.heads:
            try:
                out[head] = actions.read_presence(head)
            except Exception:
                out[head] = None
        return out

    # ----------------------------------------------------------------- command registration
    def _labelled_command(self, name, func):
        """A command openACE registers, as a person reads it: every console line it says and every error it raises
        names heads by number and units and slots by their labels (int-23: "h0 recorded empty" reached the console;
        a command argument such as `HEAD=h0` keeps the id a person types). An OPENACE_ command also takes `UNIT=A`
        and `SLOT=A2`, turned into the internal forms before it runs (every existing form is untouched);
        OPENACE_UNIT_ADD is exempt on the way in: its UNIT is the id of a unit that does not exist yet."""
        @functools.wraps(func)
        def handler(gcmd):
            self._label_responses(gcmd)
            if name.startswith("OPENACE_") and name != "OPENACE_UNIT_ADD":
                problem = None
                try:
                    problem = apply_label_params(gcmd.get_command_parameters(), self.store.unit_letters)
                except Exception:
                    logging.exception("openace: reading unit labels in %s failed", name)
                if problem:
                    raise gcmd.error("openace: %s" % problem)
            try:
                return func(gcmd)
            except Exception as exc:
                try:
                    if exc.args and isinstance(exc.args[0], str):
                        exc.args = (self._relabel(exc.args[0]),) + tuple(exc.args[1:])
                except Exception:
                    pass
                raise
        return handler

    def _label_responses(self, gcmd):
        """`gcmd`'s console lines go out relabelled (labels, never ids)."""
        for attr in ("respond_info", "respond_raw"):
            original = getattr(gcmd, attr, None)
            if original is None or getattr(original, "_openace_labelled", False):
                continue

            def labelled(msg, *args, _original=original, **kwargs):
                return _original(self._relabel(msg), *args, **kwargs)
            labelled._openace_labelled = True
            try:
                setattr(gcmd, attr, labelled)
            except Exception:
                logging.exception("openace: console lines of %s could not be relabelled", attr)

    def _register(self, name, func, desc=None):
        func = self._labelled_command(name, func)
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
        self._register("OPENACE_MAP_TOOL", self.cmd_MAP_TOOL, "Assign a virtual tool to a destination")
        self._register("OPENACE_UNMAP_TOOL", self.cmd_UNMAP_TOOL, "Unassign a virtual tool")
        self._register("OPENACE_ASSIGN_SLOT", self.cmd_ASSIGN_SLOT,
                       "Say which head an ACE slot feeds (HEAD=none unassigns); openACE picks the tool number")
        self._register("OPENACE_SET_FILAMENT", self.cmd_SET_FILAMENT, "Set filament identity for a slot or direct head (COLOR=RRGGBB, or RRGGBB00 for clear filament, without the hash: Klipper drops everything after a #)")
        self._register("OPENACE_RENAME_UNIT", self.cmd_RENAME_UNIT, "Set a unit display name")
        self._register("OPENACE_LOAD_DIRECT", self.cmd_LOAD_DIRECT,
                       "Prepare a directly-fed head for a filament you push in by hand (DONE=1 to confirm)")
        self._register("OPENACE_DRY", self.cmd_DRY, "Start a unit's dryer: UNIT= TEMP= MINUTES=")
        self._register("OPENACE_DRY_STOP", self.cmd_DRY_STOP, "Stop a unit's dryer: UNIT=")
        self._register("OPENACE_DRY_CAPTURE", self.cmd_DRY_CAPTURE,
                       "Record a unit's dryer sensors to a log file: UNIT= [MINUTES=110] [INTERVAL=20]")
        self._register("OPENACE_DRY_CAPTURE_STOP", self.cmd_DRY_CAPTURE_STOP,
                       "Stop recording a unit's dryer sensors: UNIT=")
        self._register("OPENACE_DRY_PROFILE_SET", self.cmd_DRY_PROFILE_SET,
                       "Save a drying profile: MATERIAL= [TEMP=] [HUMIDITY=] [MIN_HOURS=] [MAX_HOURS=]")
        self._register("OPENACE_DRY_PROFILE_RESET", self.cmd_DRY_PROFILE_RESET,
                       "Go back to the built-in drying profile: MATERIAL=")
        self._register("OPENACE_LOADED_DIRECT", self.cmd_LOADED_DIRECT,
                       "Record a hand-fed head as loaded (sensor checked); moves and heats nothing")
        self._register("OPENACE_UNLOADED_DIRECT", self.cmd_UNLOADED_DIRECT,
                       "Record that a hand-fed head's filament was pulled out by hand")
        self._register("OPENACE_JOG", self.cmd_JOG,
                       "Short extrude (+) or retract (-) on the mounted head: HEAD= MM= [SPEED=]; "
                       "idle or paused; the ACE feeds along on an ACE-fed head")
        self._register("OPENACE_CHECKPOINT", self.cmd_CHECKPOINT,
                       "Act on a filament fault latched since the last checkpoint (for vendor macros)")
        self._register("OPENACE_STATUS", self.cmd_STATUS, "Print openACE topology, maps, and loaded state")
        self._register("OPENACE_COUNTERS", self.cmd_COUNTERS,
                       "Read-only: openACE's own cost counters since boot or the last RESET=1")
        self._register("OPENACE_FEED_INFO", self.cmd_FEED_INFO,
                       "Read-only: report the ACE's per-slot feed counters now")
        self._register("OPENACE_SELECT", self.cmd_SELECT, "Select a virtual tool")
        self._register("OPENACE_ASSIST_OFF", self.cmd_ASSIST_OFF, "Stop persistent assist with confirmed stop")
        self._register("OPENACE_TIP_PROFILE_SET", self.cmd_TIP_PROFILE_SET,
                       "Create or change a tip profile: NAME= [FROM=<profile>] [MOVES=\"E@F,...,|,...\"] [TEMP=]")
        self._register("OPENACE_TIP_PROFILE_DELETE", self.cmd_TIP_PROFILE_DELETE,
                       "Delete a tip profile that nothing uses: NAME=")
        self._register("OPENACE_TIP_PROFILE_GET", self.cmd_TIP_PROFILE_GET,
                       "Read tip profiles as one JSON line: [NAME=]")
        self._register("OPENACE_TIP_SELECT", self.cmd_TIP_SELECT,
                       "Choose a tip profile: MATERIAL=<key> | SLOT=<A1> | HEAD=<head>, PROFILE=<name>|DEFAULT")
        self._register("_OPENACE_TIP_CHECKPOINT", self.cmd_TIP_CHECKPOINT,
                       "Between the moves of openACE's own tip shaping: stop here when a stop is pending")
        self._register("_OPENACE_ROLLBACK_ASSIST_ON", self.cmd_ROLLBACK_ASSIST_ON,
                       "Inert: openACE shapes its own tips (kept so an older tip-shape macro does not fail)")
        self._register("_OPENACE_ROLLBACK_ASSIST_OFF", self.cmd_ROLLBACK_ASSIST_OFF,
                       "Inert: openACE shapes its own tips (kept so an older tip-shape macro does not fail)")
        self._register("OPENACE_UNIT_RETRACT", self.cmd_UNIT_RETRACT, "Maintenance: pull a slot back a bounded distance at the ACE only (UNIT= SLOT= MM= CONFIRM=1)")
        self._register("OPENACE_UNIT_FEED", self.cmd_UNIT_FEED, "Maintenance: push a slot forward a bounded distance at the ACE only, even when it reads empty (UNIT= SLOT= MM= CONFIRM=1)")
        self._register("OPENACE_RECOVER", self.cmd_RECOVER,
                       "Reconcile loaded state and resolve stops after a failure (CLEAR_PAUSE=1 drops a pending swap retry)")
        self._register("OPENACE_UNLOAD", self.cmd_UNLOAD,
                       "Unload a head's filament back toward its ACE without loading anything (TO_UNIT=1 parks it at the ACE)")
        self._register("OPENACE_JOB_CLEAR", self.cmd_JOB_CLEAR, "Drop the frozen job map")
        self._register("OPENACE_RESET_STATE", self.cmd_RESET_STATE,
                       "Discard an unreadable stored openace_state and start from defaults")
        for command, handler, description in (
                ("OPENACE_UNIT_SCAN", self.cmd_UNIT_SCAN, "List USB candidates without opening a port"),
                ("OPENACE_UNIT_ADD", self.cmd_UNIT_ADD, "Persist an explicitly bound unit, then activate it"),
                ("OPENACE_UNIT_ADOPT", self.cmd_UNIT_ADOPT,
                 "Register an attached unit, name it and assign its slots in one save"),
                ("OPENACE_UNIT_SET", self.cmd_UNIT_SET, "Persist unit settings while its sources are idle"),
                ("OPENACE_UNIT_REMOVE", self.cmd_UNIT_REMOVE, "Remove an unmapped idle unit registration"),
                ("OPENACE_SOURCE_SET", self.cmd_SOURCE_SET, "Persist a slot's policy and declared geometry"),
                ("OPENACE_SOURCE_RESET", self.cmd_SOURCE_RESET, "Reset named saved settings without clearing filament state")):
            self._register(command, handler, description)
        self._register("OPENACE_JOB_MAP", self.cmd_JOB_MAP,
                       "Establish the job map for a print openACE did not start (after a resume or restart)")

    def _fence(self, gcmd):
        """EXPECT_SESSION= / EXPECT_REVISION= (the `session` and `revision` of the openace_editor read
        the edit was reviewed against): a write made against superseded data is refused before it
        changes anything. Both optional, for a console."""
        try:
            session = gcmd.get("EXPECT_SESSION", None)
            revision = gcmd.get("EXPECT_REVISION", None)
        except Exception:
            return
        if session is not None and session != str(self.session_id):
            raise gcmd.error("openace: this edit was prepared in an earlier session; read the editor data again")
        if revision is not None and revision != str(self._refresh_editor_revision()):
            raise gcmd.error("openace: the editor data changed since this edit was prepared "
                             "(revision %s, now %d); read it again" % (revision, self._refresh_editor_revision()))

    def _apply(self, gcmd, result):
        if not result.ok:
            raise gcmd.error("openace: %s" % self._relabel(result.message))
        self.state_revision += 1
        self._publish()
        gcmd.respond_info("openace: %s" % self._relabel(result.message))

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

    def cmd_MAP_TOOL(self, gcmd):
        self._fence(gcmd)
        unit, slot = self._destination_args(gcmd)
        result = self._editor_call(gcmd, self.editor.map_tool, gcmd.get_int("TOOL"), gcmd.get("HEAD"), unit, slot)
        self._apply(gcmd, result)

    def cmd_ASSIGN_SLOT(self, gcmd):
        """OPENACE_ASSIGN_SLOT UNIT= SLOT= HEAD=<head>|none: which head a slot feeds. openACE picks and
        keeps the tool number; nobody has to know it."""
        self._fence(gcmd)
        unit, slot = gcmd.get("UNIT"), gcmd.get_int("SLOT", minval=0)
        head = gcmd.get("HEAD")
        head = None if head.strip().lower() in ("", "none") else head
        self._apply(gcmd, self.editor.assign_slots(
            self.store.config_revision, [{"unit": unit, "slot": slot, "head": head}]))

    def cmd_UNMAP_TOOL(self, gcmd):
        self._fence(gcmd)
        self._apply(gcmd, self.editor.unmap_tool(gcmd.get_int("TOOL")))

    def cmd_SET_FILAMENT(self, gcmd):
        self._fence(gcmd)
        unit, slot = self._destination_args(gcmd)
        # HEAD is needed only for a hand-fed head; an ACE slot is named by UNIT and SLOT alone, whether
        # or not a tool routes it yet (the screen's slot editor sends exactly that).
        head = gcmd.get("HEAD", None)
        if head is None and unit is None:
            raise gcmd.error("openace: OPENACE_SET_FILAMENT needs UNIT and SLOT (an ACE slot) or HEAD (a hand-fed head)")
        result = self._editor_call(gcmd, self.editor.set_filament, head, unit, slot,
                                   gcmd.get("MATERIAL"), gcmd.get("COLOR", ""), gcmd.get_int("TEMP"),
                                   gcmd.get_int("BED", 0), gcmd.get("NAME", ""),
                                   gcmd.get_int("SPOOL_ID", None),
                                   override=bool(gcmd.get_int("OVERRIDE", 0)), rfid_present=False,
                                   vendor=gcmd.get("VENDOR", ""), line=gcmd.get("LINE", ""),
                                   color_name=gcmd.get("COLOR_NAME", ""))
        self._apply(gcmd, result)

    def cmd_RENAME_UNIT(self, gcmd):
        self._fence(gcmd)
        self._apply(gcmd, self.editor.rename_unit(gcmd.get("UNIT"), gcmd.get("NAME")))

    def _direct_head(self, gcmd, name, check_record=True):
        """The head named by HEAD=, checked to have a tool that loads it BY HAND.

        2026-09-24: a head may have both ACE tools and a manual tool (operator), so "is this head fed by
        an ACE" is the wrong question -- it refused a head that has a manual tool merely because it ALSO
        has an ACE one. The right questions are whether a manual tool exists for it, and whether the
        filament in it right now came from somewhere else. Load provenance is exclusive per head.
        """
        head_id = gcmd.get("HEAD", None)
        if not head_id:
            raise gcmd.error("openace: %s needs HEAD=<head>" % name)
        head = self.store.topology.heads.get(head_id)
        if head is None:
            raise gcmd.error("openace: no head %r; configured heads are %s"
                             % (head_id, ", ".join(sorted(self.store.topology.heads))))
        manual = Destination(head.id)
        if not self.store.topology.has_destination(manual):
            # A tool IS the route, so a hand load needs a tool that says this head is loaded by hand.
            raise gcmd.error("openace: no tool loads %s by hand; define one first, for example "
                             "OPENACE_MAP_TOOL TOOL=<n> HEAD=%s" % (head_id, head_id))
        load = self.store.loaded.get(head.id)
        if (check_record and load.state == "loaded" and load.destination is not None
                and not load.destination.is_direct):
            raise gcmd.error("openace: head %s holds filament from %s; run OPENACE_UNLOAD HEAD=%s first, "
                             "then load it by hand" % (head_id, load.destination, head_id))
        return head

    _DRYER_STATES = {"stop": "off", "starting": "heating", "keeping": "holding", "stopping": "off",
                     "ptc_error": "error", "ntc_error": "error"}

    def _dryer_driver(self, unit_id):
        runtime = self.units.get(unit_id)
        driver = getattr(runtime, "driver", None)
        return driver if driver is not None and hasattr(driver, "set_dryer") else None

    def _dryer_content(self):
        """`openace_dryer` (contract v1): whole numbers only, so it changes when a degree or a minute
        does, not on every poll."""
        units = {}
        for unit_id in sorted(self.units):
            driver = self._dryer_driver(unit_id)
            if driver is None:
                continue
            try:
                row = driver.dryer_status()
            except Exception:
                continue
            if not row.get("supported"):
                continue
            limits = row.get("limits") or {}
            whole = lambda v: None if v is None else int(round(v))
            units[unit_id] = {"state": self._DRYER_STATES.get(row.get("state"), "unknown"),
                              "target": whole(row.get("target_c")), "temp": whole(row.get("temperature_c")),
                              # Relative humidity in the box, whole percent; null when the unit does
                              # not report one (owner, 2026-11-28: needed for R0).
                              "humidity": whole(row.get("humidity_percent")),
                              "remaining_min": whole(row.get("remaining_minutes")),
                              # Whole seconds, only inside the last hour (a screen shows mm:ss there
                              # and h:mm above it); null otherwise, so this object does not change
                              # every second for a whole drying run.
                              "remaining_s": (int(round(row["remaining_minutes"] * 60))
                                              if isinstance(row.get("remaining_minutes"), (int, float))
                                              and 0 <= row["remaining_minutes"] < 60 else None),
                              "min": limits.get("minimum_c"), "max": limits.get("maximum_c"),
                              "max_min": limits.get("maximum_minutes")}
            block = self._dryer_policy(unit_id, limits)
            if block is not None:
                units[unit_id]["policy"] = block
            plan = self._drying_plans.get(unit_id)
            units[unit_id]["plan"] = plan.status() if plan is not None else None
        return {"schema": 1, "session": str(self.session_id), "units": units}

    def _dryer_policy(self, unit_id, limits=None):
        """What this unit's dryer may be set to now, from the materials in the slots that read present
        and whether a print is feeding from it (`openace.model.drying`). None when its limits are
        not known."""
        if limits is None:
            driver = self._dryer_driver(unit_id)
            try:
                limits = (driver.dryer_status().get("limits") or {}) if driver is not None else {}
            except Exception:
                limits = {}
        low, high, longest = limits.get("minimum_c"), limits.get("maximum_c"), limits.get("maximum_minutes")
        if None in (low, high, longest):
            return None
        identities = self.identity_view()
        present = {}
        for key, there in self._publication_presence().items():
            if there is True and key.split(":")[0] == unit_id:
                ident = identities.get(key)
                present[key] = getattr(ident, "material", None) if ident is not None else None
        feeding = False
        if self.job_active:
            for load in self.store.loaded.all().values():
                d = load.destination
                if load.state == "loaded" and d is not None and not d.is_direct and d.unit == unit_id:
                    feeding = True
        return drying.policy(present, int(low), int(high), int(longest), feeding)

    def _feeding_units(self):
        """Units a print is feeding from now: cheap (the loaded registry only, no identity walk)."""
        if not self.job_active:
            return set()
        units = set()
        for load in self.store.loaded.all().values():
            d = load.destination
            if load.state == "loaded" and d is not None and not d.is_direct:
                units.add(d.unit)
        return units

    def _dryer_cap_inputs(self, unit_id):
        """What a unit's print cap depends on, cheaply: which unit it is and, per slot, whether it reads
        present and what material it holds. The cap cache is valid only while this is unchanged (a
        spool put in or taken out, a material set, another unit at that id). No identity walk."""
        identities = self.store.identities
        slots = []
        for key, there in sorted(self._publication_presence().items()):
            if key.split(":")[0] == unit_id:
                held = identities.get(key)
                slots.append((key, there, getattr(held, "material", None)))
        return self._unit_identity_key(unit_id), tuple(slots)

    def derate_dryers_for_print(self):
        """A print is now feeding from a unit whose dryer is set hotter than filament should sit at
        while gripped in a feeder: lower it, keeping the time that was left (owner, 2026-11-27, after
        Bambu). The unit only accepts a new setting when stopped, so this stops it and starts it again
        at the lower temperature once it reports stopped. Nothing waits on it.

        Runs on every job poll (DRY-01 §2), so a print that starts with filament already loaded is
        capped too, and it is cheap first: the cached dryer row and the last cap computed for the same
        inputs (`_dryer_cap_inputs`) decide whether `_dryer_policy` (which walks identities) is needed at
        all. A cap is attempted once per feeding episode, and again whenever the cap falls below the last
        one attempted (a cooler spool put into another slot mid-print). The episode's cache and attempts
        are forgotten when it ends, so the next print starts afresh. A unit with a humidity plan belongs
        to the plan (its next tick is brought forward instead)."""
        feeding = self._feeding_units()
        for table in (self._derate_attempts, self._dryer_cap_seen):
            for unit_id in list(table):
                if unit_id not in feeding:
                    del table[unit_id]                    # that feeding episode is over
        for unit_id in sorted(feeding):
            if unit_id in self._dryer_retargeting:
                continue                                  # a stop/start for it is in flight
            plan = self._drying_plans.get(unit_id)
            if plan is not None and plan.watching:
                # A plan owns the unit: its cap, or a run a disconnect left behind, which the plan stops
                # (verified, §5). Lowering that run would make the watch take it for a person's dryer.
                if self._derate_attempts.get(unit_id) != "plan":
                    self._derate_attempts[unit_id] = "plan"
                    if self._drying_timer is not None:
                        self.reactor.update_timer(self._drying_timer, self.reactor.monotonic())
                continue
            if self._derate_attempts.get(unit_id) == "plan":
                del self._derate_attempts[unit_id]        # the plan has ended: the cap is ours again
            driver = self._dryer_driver(unit_id)
            if driver is None:
                continue
            try:
                row = driver.dryer_status()
            except Exception:
                continue
            target, left = row.get("target_c"), row.get("remaining_minutes")
            if row.get("state") not in ("starting", "keeping") or target is None:
                continue
            inputs = self._dryer_cap_inputs(unit_id)
            seen = self._dryer_cap_seen.get(unit_id)
            if seen is not None and seen[0] == inputs and (target <= seen[1]
                                                           or self._derate_attempts.get(unit_id) == seen[1]):
                continue                                  # cheap: at or below the cap for these spools, or
                                                          # that cap was already tried (it may have given up)
            block = self._dryer_policy(unit_id)
            if block is None or not block["feeding"]:
                continue
            cap = int(block["feeding_limit"])
            self._dryer_cap_seen[unit_id] = (inputs, cap)
            if target <= cap:
                continue
            tried = self._derate_attempts.get(unit_id)
            if isinstance(tried, int) and cap >= tried:
                continue                                  # this cap was tried this episode (it may have failed)
            # Recorded before anything is sent: a send that raises is not repeated on every poll.
            self._derate_attempts[unit_id] = cap
            minutes = max(1, int(math.ceil(left or 1)))
            label = self._unit_label(unit_id)
            # What the person had set, so it comes back when this print stops feeding from the unit
            # (hardware 2026-12-01: after CANCEL_PRINT ACE B stayed at the lowered 40 C). A second lowering
            # in the same print keeps the person's temperature, not openACE's first cap.
            record = self.store.dryer_derated.get(unit_id)
            nominal = (record["nominal"] if record is not None and record.get("cap") == int(round(target))
                       else int(round(target)))
            self.gcode.respond_info("openace: %s dryer lowered from %d C to %d C while this print feeds from it"
                                    % (label, int(round(target)), cap))
            self._set_dryer_derated(unit_id, {"nominal": nominal, "cap": cap})
            self._retarget_dryer(driver, unit_id, cap, minutes, "lowering")

    def _set_dryer_derated(self, unit_id, record):
        """Remember (or, with None, forget) what openACE lowered a unit's dryer from, on disk too, so a
        restart right after a print ends does not lose it. A failed save is logged; nothing waits."""
        derated = self.store.dryer_derated
        if record is None:
            if derated.pop(unit_id, None) is None:
                return
        else:
            if derated.get(unit_id) == record:
                return
            derated[unit_id] = dict(record)
        if self.persistence != "ok" or self.editor.read_only_reason:
            return
        try:
            self._persist_candidate(self.store.to_literal(), self.store.config_revision)
        except Exception as exc:
            logging.warning("openace: the dryer record for %s could not be saved: %s", unit_id, exc)

    def _retarget_dryer(self, driver, unit_id, temperature, minutes, what, previous=None, restoring=False):
        """The unit only accepts a new setting when stopped: stop it, then start it again at
        `temperature` for `minutes` once it reports stopped. Nothing waits on it.

        `what` says which: "lowering" (the print-time derate to a material cap), "restoring" (with
        `restoring` True) or "starting" (OPENACE_DRY's timer replacing a plan on a running unit).

        A lowering that is refused or raises is tried once more at the cap, never at the hotter target
        it had: a print feeds from the unit. If that fails too, the dryer is left off and the console
        says so once. A refused timer start leaves the dryer off and says so; it is not a print lowering.

        `restoring`: a restore to the person's target, `previous` being the lowered target. If a print
        has started feeding from the unit again meanwhile, it goes back at the lowered target instead,
        and the record stays. A refused restore falls back to the lowered target, which is cooler.

        One retarget per unit at a time: while one is in flight, derate and restore skip that unit
        (`_dryer_retargeting`), so overlapping polls never issue a second stop/start."""
        self._dryer_retargeting.add(unit_id)
        try:
            driver.set_dryer(0, 0, lambda result: None)
        except Exception:
            self._dryer_retargeting.discard(unit_id)
            raise
        deadline = self.reactor.monotonic() + 30.0

        def start(target):
            try:
                sent = driver.set_dryer(int(target), int(minutes), lambda result: None)
            except Exception as exc:
                logging.exception("openace: %s the dryer on %s failed", what, unit_id)
                return "it raised %s" % exc
            return "" if sent.ok else (sent.reason or "it was refused")

        def settle_at(target, lowering):
            why = start(target)
            if not why:
                return
            if lowering:
                # Never hotter than the cap while a print feeds from the unit: once more at the cap,
                # then off.
                again = start(target)
                if again:
                    logging.warning("openace: lowering the %s dryer to %d C failed (%s, then %s)",
                                    unit_id, target, why, again)
                    self._drying_alert("%s's dryer could not be set to %d °C for this print, so it is off."
                                       % (self._unit_label(unit_id), target))
                return
            if previous is not None:
                again = start(previous)               # a restore: back to the lowered target, cooler
                self.gcode.respond_info(self._say(
                    "openace: %s dryer could not be set to %d C (%s); %s" % (
                        self._unit_label(unit_id), target, why,
                        "left at %d C" % previous if not again else
                        "it could not go back to %d C either (%s) and is off" % (previous, again))))
                return
            self.gcode.respond_info(self._say("openace: %s dryer could not be set to %d C (%s); it "
                                              "is off" % (self._unit_label(unit_id), target, why)))

        def step(eventtime):
            try:
                stopped = driver.dryer_status().get("state") == "stop"
            except Exception:
                logging.exception("openace: %s the dryer on %s failed", what, unit_id)
                return self.reactor.NEVER
            if stopped:
                target, lowering = temperature, what == "lowering"
                if restoring and previous is not None:
                    block = self._dryer_policy(unit_id)
                    if block is not None and block["feeding"]:
                        # A print feeds from it again: it stays at the lowered target, and is
                        # restored when that print stops feeding.
                        target, lowering = previous, True
                        self._set_dryer_derated(unit_id, {"nominal": temperature, "cap": previous})
                settle_at(target, lowering)
                self.dryer_status._at = None
                return self.reactor.NEVER
            if eventtime > deadline:
                logging.warning("openace: %s dryer did not report stopped; gave up", unit_id)
                if what == "starting":
                    self._drying_alert("%s's dryer did not stop, so the new drying time was not started."
                                       % self._unit_label(unit_id))
                elif not restoring:
                    # One alert that says what the person can do; not retried at this cap this feeding
                    # episode (`_derate_attempts` holds it).
                    try:
                        hot = driver.dryer_status().get("target_c")
                    except Exception:
                        hot = None
                    self._drying_alert("%s's dryer could not be lowered for the print; it is still at %s. "
                                       "Stop drying on the screen if this spool is printing."
                                       % (self._unit_label(unit_id), "%d °C" % int(round(hot))
                                          if hot is not None else "its drying temperature"))
                return self.reactor.NEVER
            return eventtime + 1.0

        def restart(eventtime):
            # The in-flight flag clears on every exit that ends this timer, an exception included:
            # a flag left set would silently stop every later derate and restore for the unit.
            done = True
            try:
                try:
                    result = step(eventtime)
                except Exception:
                    logging.exception("openace: %s the dryer on %s failed", what, unit_id)
                    return self.reactor.NEVER
                done = result == self.reactor.NEVER
                return result
            finally:
                if done:
                    self._dryer_retargeting.discard(unit_id)
        try:
            self.reactor.register_timer(restart, self.reactor.monotonic() + 1.0)
        except Exception:
            self._dryer_retargeting.discard(unit_id)
            raise

    def restore_dryers_after_print(self):
        """A dryer openACE lowered for a print goes back to what the person had set once no print feeds
        from that unit any more (the print completed, was cancelled or failed, or its feed moved to another
        unit), keeping the time that is left. Only if the dryer is still running at the lowered target:
        a person who changed or stopped it since has the last word, and the record is dropped. Called on
        every print-state poll, so it happens within one poll."""
        derated = self.store.dryer_derated
        if not derated:
            return
        for unit_id in sorted(derated):
            if unit_id in self._dryer_retargeting:
                continue                                  # a stop/start for it is in flight
            plan = self._drying_plans.get(unit_id)
            if plan is not None and plan.watching:
                self._set_dryer_derated(unit_id, None)    # a plan owns the unit (§2, §5)
                continue
            record = dict(derated[unit_id])
            driver = self._dryer_driver(unit_id)
            if driver is None:
                continue                                  # disconnected: decide when it is back
            block = self._dryer_policy(unit_id)
            if block is not None and block["feeding"]:
                continue                                  # a print still feeds from it
            self._derate_attempts.pop(unit_id, None)      # that feeding episode is over
            self._dryer_cap_seen.pop(unit_id, None)
            self._set_dryer_derated(unit_id, None)
            try:
                row = driver.dryer_status()
            except Exception:
                continue
            target, left = row.get("target_c"), row.get("remaining_minutes")
            if row.get("state") not in ("starting", "keeping") or target is None \
                    or int(round(target)) != record["cap"]:
                continue                                  # stopped, finished or changed by a person
            nominal = record["nominal"]
            if block is not None and block.get("limit") is not None:
                nominal = min(nominal, int(block["limit"]))   # the slots' materials still decide the ceiling
            if nominal <= record["cap"]:
                continue
            minutes = max(1, int(math.ceil(left or 1)))
            self.gcode.respond_info("openace: %s dryer back to %d C; no print feeds from it now"
                                    % (self._unit_label(unit_id), nominal))
            self._retarget_dryer(driver, unit_id, nominal, minutes, "restoring", previous=record["cap"],
                                 restoring=True)

    def _dryer_command(self, gcmd, name, temperature, minutes):
        unit_id = gcmd.get("UNIT")
        driver = self._dryer_driver(unit_id)
        if driver is None:
            raise gcmd.error("openace: %s: %s is not connected or has no dryer control"
                             % (name, self._named_unit(unit_id)))
        self._operation_id(gcmd)                      # ID= is accepted; a dryer request has no progress row
        plan = self._drying_plans.get(unit_id)
        if plan is not None and plan.orphan_run is not None:
            plan.forget_left_behind()                 # the person has the dryer now (§5)
            self._save_drying()
        answered = []
        submitted = driver.set_dryer(temperature, minutes, answered.append)
        if not submitted.ok:
            raise gcmd.error("openace: %s refused: %s" % (name, submitted.reason))
        deadline = self.reactor.monotonic() + 8.0
        while not answered and self.reactor.monotonic() < deadline:
            self.reactor.pause(self.reactor.monotonic() + 0.1)
        result = answered[0] if answered else {"state": "unknown", "reason": "the unit did not answer in time"}
        if result.get("state") != "acknowledged":
            raise gcmd.error("openace: %s %s: %s" % (name, result.get("state"), result.get("reason") or ""))
        self.dryer_status._at = None                  # show the new state on the next read
        return unit_id

    def _dry_temperature(self, gcmd, unit_id, block, material, requested):
        """(nominal, effective, note) for an OPENACE_DRY request under the unit's policy `block`. The
        materials in the unit decide what it may be heated to (owner, 2026-11-27); checked here, against
        the slots as they are now, so the console is protected like the screen."""
        nominal, effective, why = drying.resolve(block, material, requested)
        if why == "limit":
            held = self.identity_view().get(block["limited_by"]) if block["limited_by"] else None
            what = (getattr(held, "material", "") or "filament with no material set") if block["limited_by"] else ""
            where = ""
            if block["limited_by"]:
                unit, slot = block["limited_by"].split(":")
                where = ", set by slot %s (%s)" % (slot_label(self.store.unit_letters, unit, int(slot)), what)
            raise gcmd.error("openace: OPENACE_DRY refused: %d C is above this unit's limit of %d C%s"
                             % (requested, block["limit"], where or " (the unit's maximum)"))
        if why:
            raise gcmd.error("openace: OPENACE_DRY refused: %s" % why)
        note = ""
        if effective < nominal:
            note = " (lowered from %d C while a print is feeding from this unit)" % nominal
        return nominal, effective, note

    def cmd_DRY(self, gcmd):
        """Start a unit's dryer. The spool is never rotated (no auto-roll).

        `MINUTES=` alone dries for a set time, as before; refused when the unit is already drying or
        reports a dryer fault (stop it and look at the status first). `HUMIDITY=<level %>` and/or
        `MODE=until_dry|keep_dry` start a humidity plan (DRY-01). On a unit that already has a plan the
        request replaces it: the person always wins."""
        unit_id = gcmd.get("UNIT")
        mode = str(gcmd.get("MODE", "") or "").strip().lower()
        level = gcmd.get_int("HUMIDITY", None, minval=drying.LEVEL_RANGE[0], maxval=drying.LEVEL_RANGE[1])
        if mode and mode not in ("timer", "until_dry", "keep_dry"):
            raise gcmd.error("openace: OPENACE_DRY: MODE is timer, until_dry or keep_dry")
        if not mode:
            mode = "until_dry" if level is not None else "timer"
        if mode == "timer" and level is not None:
            raise gcmd.error("openace: OPENACE_DRY: HUMIDITY= needs MODE=until_dry or MODE=keep_dry")
        requested = gcmd.get_int("TEMP", None, minval=1)
        material = gcmd.get("MATERIAL", None)
        if requested is not None and material is not None:
            raise gcmd.error("openace: OPENACE_DRY takes TEMP or MATERIAL, not both")
        if mode != "timer":
            self._start_drying_plan(gcmd, unit_id, mode, level, material, requested)
            return
        minutes = gcmd.get_int("MINUTES", minval=1)
        temperature, note = requested, ""
        block = self._dryer_policy(unit_id)
        if block is not None:
            _nominal, temperature, note = self._dry_temperature(gcmd, unit_id, block, material, requested)
        elif temperature is None:
            raise gcmd.error("openace: OPENACE_DRY needs TEMP: this unit's limits are not known")
        plan = self._drying_plans.get(unit_id)
        if plan is not None and plan.active:
            # A timer replaces the plan. The unit only takes a new setting when stopped: stop it, then
            # start the timer once it reports stopped. Nothing waits on it.
            self._end_drying_plan(unit_id, "replaced")
            driver = self._dryer_driver(unit_id)
            if driver is None:
                raise gcmd.error("openace: OPENACE_DRY: %s is not connected or has no dryer control"
                                 % self._named_unit(unit_id))
            state = (driver.dryer_status() or {}).get("state")
            if state in ("starting", "keeping", "stopping"):
                self._retarget_dryer(driver, unit_id, temperature, minutes, "starting")
                gcmd.respond_info(self._relabel("openace: %s drying at %d C for %d minutes once the current "
                                                "run has stopped%s" % (unit_id, temperature, minutes, note)))
                return
        unit_id = self._dryer_command(gcmd, "OPENACE_DRY", temperature, minutes)
        gcmd.respond_info(self._relabel("openace: %s drying at %d C for %d minutes%s"
                                        % (unit_id, temperature, minutes, note)))

    def cmd_DRY_STOP(self, gcmd):
        """Stop a unit's dryer, and end its humidity plan if it has one."""
        self._end_drying_plan(gcmd.get("UNIT"), "stopped")
        unit_id = self._dryer_command(gcmd, "OPENACE_DRY_STOP", 0, 0)
        gcmd.respond_info(self._relabel("openace: %s dryer stopped" % unit_id))

    # ----------------------------------------------------------------- dryer sensor capture (DRY-02)

    def _dry_capture_dir(self):
        """Klipper's log folder (Moonraker's logs, downloadable from the web UI), or None."""
        try:
            log_file = self.printer.get_start_args().get("log_file")
        except Exception:
            log_file = None
        if not log_file:
            return None
        return os.path.dirname(os.path.abspath(log_file))

    @staticmethod
    def _open_dry_capture(folder, letter, wall):
        """Exclusive create; on a clash `-2`, `-3` ... is added."""
        stem = "openace-dry-capture-%s-%s" % (letter, time.strftime("%Y%m%d-%H%M", time.localtime(wall)))
        attempt = 1
        while True:
            name = stem + ("" if attempt == 1 else "-%d" % attempt) + ".jsonl"
            path = os.path.join(folder, name)
            try:
                return open(path, "x"), name
            except FileExistsError:
                attempt += 1
                if attempt > 99:
                    raise

    def cmd_DRY_CAPTURE(self, gcmd):
        """Record a unit's dryer sensors for hardware run H1 (DRY-02 §1.3). A diagnostic: it moves and
        heats nothing."""
        unit_id = gcmd.get("UNIT")
        minutes = gcmd.get_int("MINUTES", 110, minval=SENSOR_LOG_MINUTES[0], maxval=SENSOR_LOG_MINUTES[1])
        interval = gcmd.get_int("INTERVAL", drying_plan.TICK_S, minval=SENSOR_LOG_INTERVAL_S[0],
                                maxval=SENSOR_LOG_INTERVAL_S[1])
        label = self._named_unit(unit_id)
        runtime = self.units.get(unit_id)
        driver = getattr(runtime, "driver", None)
        if driver is None:
            raise gcmd.error("openACE: OPENACE_DRY_CAPTURE: %s is not connected" % label)
        if not (driver.dryer_status() or {}).get("humidity_supported"):
            raise gcmd.error("openACE: OPENACE_DRY_CAPTURE refused: %s reports no humidity" % label)
        if driver.sensor_log_running():
            raise gcmd.error("openACE: OPENACE_DRY_CAPTURE refused: %s is already recording its sensors"
                             % label)
        folder = self._dry_capture_dir()
        if folder is None:
            raise gcmd.error("openACE: OPENACE_DRY_CAPTURE refused: Klipper is not writing a log file, so "
                             "there is no logs folder to record into")
        wall = time.time()
        try:
            handle, name = self._open_dry_capture(folder, label.split()[-1], wall)
        except OSError as exc:
            raise gcmd.error("openACE: OPENACE_DRY_CAPTURE refused: cannot create the log file in %s: %s"
                             % (folder, exc.strerror or exc))
        captures = self._dry_captures

        def sink(record):
            handle.write(json.dumps(record, allow_nan=False, separators=(",", ":")) + "\n")
            handle.flush()

        def ended(reason, samples):
            captures.pop(unit_id, None)
            try:
                handle.close()
            except Exception:
                logging.exception("openace: closing %s failed", name)
            text = ("openACE: stopped recording %s; %d samples" % (label, samples) if reason == "stopped"
                    else "openACE: stopped recording %s (%s); %d samples" % (label, reason, samples))
            logging.info("openace: %s (%s)", text, name)
            try:
                self.gcode.respond_info(self._relabel(text))
            except Exception:
                logging.exception("openace: reporting the end of %s failed", name)

        captures[unit_id] = name
        started = driver.start_sensor_log(label, interval, minutes, sink, ended, time.time)
        if not started.ok:
            captures.pop(unit_id, None)
            try:
                handle.close()
                os.remove(os.path.join(folder, name))
            except OSError:
                pass
            raise gcmd.error("openACE: OPENACE_DRY_CAPTURE refused: %s" % started.reason)
        if unit_id not in captures:
            return                      # the start record could not be written; `ended` said so
        text = ("openACE: recording %s's dryer sensors every %d s for %d minutes to %s"
                % (label, interval, minutes, name))
        if driver.has_active_operation():
            text += ". %s is busy, so samples hold the status reading only until it is idle." % label
        gcmd.respond_info(text)

    def cmd_DRY_CAPTURE_STOP(self, gcmd):
        unit_id = gcmd.get("UNIT")
        label = self._named_unit(unit_id)
        driver = getattr(self.units.get(unit_id), "driver", None)
        if driver is None or not driver.stop_sensor_log():
            raise gcmd.error("openACE: OPENACE_DRY_CAPTURE_STOP: %s is not recording its sensors" % label)
        # The end reply ("stopped recording ACE B; 47 samples") comes from the log's own end report.

    def _end_dry_captures(self, reason):
        for unit_id in sorted(getattr(self, "_dry_captures", {})):    # also before __init__ finished
            driver = getattr(self.units.get(unit_id), "driver", None)
            try:
                if driver is not None:
                    driver.stop_sensor_log(reason)
            except Exception:
                logging.exception("openace: ending the sensor log of %s failed", unit_id)

    # ----------------------------------------------------------------- humidity drying (DRY-01)
    @staticmethod
    def _boottime():
        """The boot clock: survives a Klipper restart and does not jump when the wall clock is set."""
        try:
            return time.clock_gettime(time.CLOCK_BOOTTIME)
        except (AttributeError, OSError, ValueError):
            pass
        try:
            with open("/proc/uptime") as handle:
                return float(handle.read().split()[0])
        except (OSError, ValueError, IndexError):
            return time.monotonic()

    @staticmethod
    def _read_boot_id():
        try:
            with open("/proc/sys/kernel/random/boot_id") as handle:
                return handle.read().strip()
        except OSError:
            return ""

    def _unit_label(self, unit_id):
        """"ACE B": a unit's label for a person, also for a unit that has no letter assigned yet."""
        letters = self.store.unit_letters
        if unit_id not in letters:
            letters = assign_unit_letters(letters, set(self.store.topology.units) | {unit_id})
        return "ACE %s" % letters[unit_id]

    def _named_unit(self, unit_id):
        """A configured unit by its label; a UNIT= that names no unit is quoted as it was typed."""
        if unit_id in self.store.topology.units:
            return self._unit_label(unit_id)
        return "unit %s" % unit_id

    @staticmethod
    def _humidity_reading(row):
        """The H1 outcome the unit's dryer status carries, or None (the gate is closed)."""
        reading = row.get("humidity_reading")
        if not isinstance(reading, dict):
            return None
        return HumidityReading(reading["source"], float(reading["resolution_rh"]), int(reading["min_samples"]),
                               float(reading.get("resolution_c", 1.0)))

    def _unit_fault(self, unit_id):
        """The unit's own fault text while it is connected (`UnitSnapshot.fault`), or None."""
        driver = self._dryer_driver(unit_id)
        try:
            snap = driver.snapshot() if driver is not None else None
        except Exception:
            return None
        if snap is None or not snap.connected or not snap.fault or snap.fault == MOTION_AFTER_STOP_FAULT:
            return None                     # motion after a stop is a feed matter, not a dryer fault (§1.10)
        return snap.fault

    def _drying_fault(self, unit_id, row):
        """§1.10: why no humidity plan may start on this unit now, in words, or ""."""
        label = self._unit_label(unit_id)
        if row.get("state") in ("ptc_error", "ntc_error"):
            return "%s's dryer reports a heater fault; it needs a power cycle." % label
        if row.get("abnormal"):
            return ("%s's dryer reports a status openACE does not recognise, so it cannot dry now. Check the "
                    "unit, then try again." % label)
        fault = self._unit_fault(unit_id)
        if fault:
            return "%s reports an error (%s), so it cannot dry now. Try again once it is cleared." % (label, fault)
        return ""

    def _present_families(self, unit_id):
        """The material families of the slots that read present ("" for a slot with no material set), or
        None while any of the unit's slots has not been read (a plan waits for it, §4)."""
        presence = {k: v for k, v in self._publication_presence().items() if k.split(":")[0] == unit_id}
        if not presence or any(there is None for there in presence.values()):
            return None
        identities = self.identity_view()
        families = set()
        for key, there in presence.items():
            if there is True:
                families.add(drying.family(getattr(identities.get(key), "material", None)) or "")
        return sorted(families)

    def _unit_identity_key(self, unit_id):
        """Which physical unit is at this id (`UnitSnapshot.device.key`), or None until it is identified."""
        try:
            driver = self._dryer_driver(unit_id) or self.units[unit_id].driver
            device = driver.snapshot().device
        except Exception:
            failed = self.__dict__.setdefault("_identity_read_failed", set())
            if unit_id not in failed:               # said once per unit, not on every poll
                failed.add(unit_id)
                logging.exception("openace: the identity of %s could not be read", unit_id)
            return None
        key = getattr(device, "key", None)
        return key if isinstance(key, str) and key else None

    def _start_drying(self):
        """At klippy:ready: load the saved plans (they resume once their unit is read, §4) and start the
        one drying timer. A plan saved `stopped` (a fault shutdown, §1.9) stays stopped."""
        bt = self._boottime()
        for unit_id, record in sorted(((self.store.drying or {}).get("plans") or {}).items()):
            try:
                plan = drying_plan.Plan.from_record(record, self._drying_boot_id, bt)
            except Exception:
                logging.exception("openace: the saved drying plan of %s could not be read; dropped", unit_id)
                continue
            plan.label = self._unit_label(unit_id)
            self._drying_plans[unit_id] = plan
        self._drying_timer = self.reactor.register_timer(self._drying_tick,
                                                         self.reactor.monotonic() + drying_plan.TICK_S)

    def _drying_tick(self, eventtime):
        if self._background_stopped or self.printer.is_shutdown():
            return self.reactor.NEVER
        try:
            self._drying_pass()
        except Exception:
            logging.exception("openace: the drying tick failed")
        return eventtime + drying_plan.TICK_S

    def _drying_pass(self):
        """One tick: every dryer unit's reading feeds its settle tracker (cheap: the cached row), and
        each active plan is ticked. Nothing blocks."""
        bt = self._boottime()
        save = False
        for unit_id in sorted(self.units):
            driver = self._dryer_driver(unit_id)
            if driver is None:
                continue
            try:
                row = driver.dryer_status()
            except Exception:
                continue
            if not row.get("supported"):
                continue
            tracker = self._settle_trackers.setdefault(unit_id, drying_plan.SettleTracker())
            tracker.observe(bt, row.get("state") if row.get("connected") else "unknown",
                            row.get("temperature_c"), row.get("humidity_percent"))
            plan = self._drying_plans.get(unit_id)
            if plan is None or not plan.watching:
                continue                                  # (watching: active, or a run left behind, §5)
            if unit_id in self._dryer_retargeting and unit_id not in self._plan_cutting:
                continue                                  # a stop/start for it is in flight
            save = self._tick_plan(unit_id, plan, driver, row, tracker, bt) or save
        if save or any(p.save_due(bt) for p in self._drying_plans.values()):
            self._save_drying(bt)

    def _tick_plan(self, unit_id, plan, driver, row, tracker, bt):
        """Tick one plan and carry out what it returns. An exception ends that plan (§1.8). The
        in-flight flag its cut-short holds is released in `finally`, on every exit."""
        try:
            try:
                plan.label = self._unit_label(unit_id)
                plan.reading = self._humidity_reading(row)
                actions = plan.tick(self._drying_observation(unit_id, plan, row, tracker, bt))
                return self._drying_actions(unit_id, plan, driver, actions, bt)
            except Exception:
                logging.exception("openace: the drying plan of %s failed", unit_id)
                return self._drying_internal_error(unit_id, plan, driver)
        finally:
            if plan.active and plan.cutting:
                self._plan_cutting.add(unit_id)
                self._dryer_retargeting.add(unit_id)
            elif unit_id in self._plan_cutting:
                self._plan_cutting.discard(unit_id)
                self._dryer_retargeting.discard(unit_id)

    def _drying_observation(self, unit_id, plan, row, tracker, bt):
        connected = bool(row.get("connected"))
        allowed, feeding = None, False
        block = self._dryer_policy(unit_id, row.get("limits") or {})
        if block is not None:
            feeding = bool(block.get("feeding"))
            allowed = min(block["limit"], block["feeding_limit"]) if feeding else block["limit"]
        return drying_plan.Observation(
            now=plan.now(bt), connected=connected, state=row.get("state") if connected else "unknown",
            target_c=row.get("target_c"), remaining_min=row.get("remaining_minutes"),
            duration_min=row.get("duration_minutes"), temp_c=row.get("temperature_c"),
            rh=row.get("humidity_percent"), allowed_c=allowed, feeding=feeding,
            identity=self._unit_identity_key(unit_id), families=self._present_families(unit_id),
            settled=tracker.settled, room_c=tracker.room, settled_rh=tracker.rh,
            dryer_abnormal=bool(row.get("abnormal")) if connected else False,
            unit_fault=self._unit_fault(unit_id) if connected else None)

    def _drying_alert(self, text):
        """An alert in words, on the console (never a dialog), with labels, never ids."""
        line = self._say("openace: %s" % text)
        logging.warning("%s", line)
        try:
            self.gcode.respond_info(line)
        except Exception:
            logging.exception("openace: a drying alert could not be shown")

    def _drying_actions(self, unit_id, plan, driver, actions, bt):
        save = False
        for action in actions:
            kind = action[0]
            if kind == "save":
                # Saved before a start is sent (T7); a failed save is reported and the plan goes on.
                self._save_drying(bt)
            elif kind == "alert":
                self._drying_alert(action[1])
            elif kind in ("start", "stop"):
                temperature, minutes = (int(action[1]), int(action[2])) if kind == "start" else (0, 0)

                def answered(result, kind=kind):
                    # "unknown": sent, but no answer (a lost acknowledgement) -- the plan reads the unit.
                    plan.on_result(kind, result.get("state") == "acknowledged", result.get("reason") or "",
                                   unanswered=result.get("state") == "unknown")
                try:
                    sent = driver.set_dryer(temperature, minutes, answered)
                except Exception as exc:
                    logging.exception("openace: the drying plan's %s on %s failed", kind, unit_id)
                    plan.on_result(kind, False, str(exc), unanswered=True)   # it may have gone out
                    continue
                if not sent.ok:
                    plan.on_result(kind, False, sent.reason or "refused")
                self.dryer_status._at = None
        return save

    def _drying_internal_error(self, unit_id, plan, driver):
        plan.end("internal error")
        try:
            driver.set_dryer(0, 0, lambda result: None)       # once, not waited on
        except Exception:
            logging.exception("openace: the stop after a drying error on %s failed", unit_id)
        self._drying_alert("openACE stopped %s's drying after an internal error; the dryer may run until "
                           "its current run ends." % self._unit_label(unit_id))
        return True

    def _save_drying(self, bt=None):
        """Write the plans (and user profiles) with the rest of the saved state. A failed save is said
        once; the plans go on in memory (T12)."""
        bt = self._boottime() if bt is None else bt
        plans = {unit_id: plan.record(bt) for unit_id, plan in sorted(self._drying_plans.items())}
        state = dict(self.store.drying or {})
        state["plans"] = plans
        state.setdefault("profiles", {})
        self.store.drying = state
        if self.persistence != "ok" or self.editor.read_only_reason:
            return False
        try:
            self._persist_candidate(self.store.to_literal(), self.store.config_revision)
        except Exception as exc:
            if not self._drying_save_warned:
                self._drying_save_warned = True
                self._drying_alert("drying plans could not be saved (%s); drying goes on, but a restart "
                                   "now would lose it." % exc)
            return False
        self._drying_save_warned = False
        for plan in self._drying_plans.values():
            plan.saved(bt)
        return True

    def _drying_on_shutdown(self):
        """§1.9: on a fault shutdown every plan stops starting runs (nothing is sent: a running run ends
        by itself) and is saved `stopped`, so a restart does not heat again by itself."""
        try:
            stopped = False
            for plan in self._drying_plans.values():
                if plan.active:
                    plan.end("printer shutdown")
                    stopped = True
            if stopped and not self._save_drying():
                logging.warning("openace: drying plans were stopped at shutdown but could not be saved; "
                                "they would resume after a restart")
        except Exception:
            logging.exception("openace: drying plans could not be stopped at shutdown")
        if self._drying_timer is not None:
            self.reactor.update_timer(self._drying_timer, self.reactor.NEVER)

    def _end_drying_plan(self, unit_id, reason):
        plan = self._drying_plans.get(unit_id)
        if plan is None or not plan.active:
            return False
        plan.end(reason)
        if unit_id in self._plan_cutting:
            self._plan_cutting.discard(unit_id)
            self._dryer_retargeting.discard(unit_id)
        self._save_drying()
        return True

    def _start_drying_plan(self, gcmd, unit_id, mode, level, material, requested):
        driver = self._dryer_driver(unit_id)
        label = self._unit_label(unit_id)
        if driver is None:
            raise gcmd.error("openace: OPENACE_DRY: %s is not connected or has no dryer control" % label)
        row = driver.dryer_status()
        fault = self._drying_fault(unit_id, row)
        if fault:
            # No drying with a fault (§1.10); the unit's own fault text may carry an id.
            raise gcmd.error(self._relabel("openace: %s" % fault))
        if not row.get("humidity_supported"):
            raise gcmd.error("openace: %s does not report humidity, so it can only dry for a set time. Choose "
                             "a time on the Duration button, or use MINUTES=." % label)
        limits = row.get("limits") or {}
        block = self._dryer_policy(unit_id, limits)
        if block is None:
            raise gcmd.error("openace: OPENACE_DRY: %s's dryer limits are not known yet" % label)
        nominal, _effective, _note = self._dry_temperature(gcmd, unit_id, block, material, requested)
        name = material if material is not None else block["recommended"]
        profile = drying.profile(name, limits["maximum_minutes"], (self.store.drying or {}).get("profiles"))
        temp_c = nominal if requested is not None else min(profile["temp_c"], nominal)
        min_min, max_min = profile["min_min"], profile["max_min"]
        minutes = gcmd.get_int("MINUTES", None, minval=1, maxval=limits["maximum_minutes"])
        if minutes is not None:
            max_min = minutes
            min_min = min(min_min, max_min)
        level = profile["level_rh"] if level is None else level
        identity, families = self._unit_identity_key(unit_id), self._present_families(unit_id)
        if identity is None or families is None:
            # The plan records which unit and which spools it dries; it is not started on a guess.
            raise gcmd.error("openace: %s has not been read yet; try again in a moment." % label)
        self._end_drying_plan(unit_id, "replaced")
        self._set_dryer_derated(unit_id, None)            # one owner per unit (§2)
        bt = self._boottime()
        plan = drying_plan.Plan.new(mode, temp_c, level, min_min, max_min, identity, families,
                                    self._drying_boot_id, bt)
        plan.label = label
        plan.reading = self._humidity_reading(row)
        self._drying_plans[unit_id] = plan
        self._save_drying(bt)
        what = "until dry" if mode == "until_dry" else "and keeping dry"
        gcmd.respond_info("openace: %s drying %s at %d C, level %d %%; if the printer loses touch with the "
                          "dryer, it switches itself off within %d hours." % (label, what, temp_c, level,
                                                                              drying_plan.RUN_MIN // 60))
        if self._drying_timer is not None:
            self.reactor.update_timer(self._drying_timer, self.reactor.monotonic())

    def cmd_DRY_PROFILE_SET(self, gcmd):
        """Save a user drying profile for a material family (saved state only, zero-config)."""
        name = drying.family(gcmd.get("MATERIAL")) or str(gcmd.get("MATERIAL")).upper()
        if name not in drying.TABLE:
            raise gcmd.error("openace: OPENACE_DRY_PROFILE_SET: %s is not a known material family (%s)"
                             % (name, ", ".join(sorted(drying.TABLE))))
        low, high, longest = (15, 65, 1440)
        current = drying.profile(name, longest, (self.store.drying or {}).get("profiles"))
        temp_c = gcmd.get_int("TEMP", current["temp_c"])
        level = gcmd.get_int("HUMIDITY", current["level_rh"])
        min_h = gcmd.get_float("MIN_HOURS", None)
        max_h = gcmd.get_float("MAX_HOURS", None)
        if any(h is not None and not h > 0 for h in (min_h, max_h)):
            raise gcmd.error("openace: OPENACE_DRY_PROFILE_SET: MIN_HOURS and MAX_HOURS must be above 0")
        min_min = int(round(min_h * 60)) if min_h is not None else current["min_min"]
        max_min = int(round(max_h * 60)) if max_h is not None else (current["max_min"] if min_h is None
                                                                       else min(2 * min_min, longest))
        why = drying.check_profile(name, temp_c, level, min_min, max_min, low, high, longest)
        if why:
            raise gcmd.error("openace: OPENACE_DRY_PROFILE_SET refused: %s" % why)
        self._change_drying_profiles(gcmd, name, {"temp_c": temp_c, "level_rh": level, "min_min": min_min,
                                                  "max_min": max_min})
        gcmd.respond_info("openace: %s drying profile: %d C, level %d %%, %d to %d minutes"
                          % (name, temp_c, level, min_min, max_min))

    def cmd_DRY_PROFILE_RESET(self, gcmd):
        name = drying.family(gcmd.get("MATERIAL")) or str(gcmd.get("MATERIAL")).upper()
        if name not in drying.TABLE:
            raise gcmd.error("openace: OPENACE_DRY_PROFILE_RESET: %s is not a known material family" % name)
        self._change_drying_profiles(gcmd, name, None)
        gcmd.respond_info("openace: %s drying profile is the built-in one again" % name)

    def _change_drying_profiles(self, gcmd, name, entry):
        before = copy.deepcopy(self.store.drying or {})
        state = copy.deepcopy(before)
        profiles = dict(state.get("profiles") or {})
        if entry is None:
            profiles.pop(name, None)
        else:
            profiles[name] = entry
        state["profiles"] = profiles
        state.setdefault("plans", {u: p.record(self._boottime()) for u, p in self._drying_plans.items()})
        self.store.drying = state
        if self.persistence != "ok" or self.editor.read_only_reason:
            self.store.drying = before
            raise gcmd.error("openace: drying profiles cannot be saved now: %s"
                             % (self.editor.read_only_reason or "saved state is not writable"))
        try:
            self._persist_candidate(self.store.to_literal(), self.store.config_revision)
        except Exception as exc:
            self.store.drying = before
            raise gcmd.error("openace: the drying profile could not be saved: %s" % exc)

    def cmd_LOADED_DIRECT(self, gcmd):
        """Record that a hand-fed head now holds filament. Nothing moves and no heater is touched.

        For whoever did the physical load (a person, or the printer's own load procedure driven from
        the screen, 2026-11-28): OPENACE_LOAD_DIRECT DONE=1 also primes and manages heat, which a
        caller that already owns both does not want. The head sensor decides: filament at the sensor
        records the head loaded with the identity set for it; a clear sensor is refused, because the
        report would be wrong.
        """
        name = "OPENACE_LOADED_DIRECT"
        head = self._direct_head(gcmd, name)
        self._reconcile_print_state()
        if self.job_active and self.lifecycle._print_state() != "paused":
            raise gcmd.error("openace: %s is refused while a print is running" % name)
        if self.operation is not None:
            raise gcmd.error("openace: %s is in progress; wait for it to finish" % self.operation)
        load = self.store.loaded.get(head.id)
        if load.state == "loaded" and load.destination is not None and not load.destination.is_direct:
            raise gcmd.error("openace: head %s holds ACE filament from %s; use OPENACE_UNLOAD HEAD=%s first"
                             % (head.id, load.destination, head.id))
        present = None
        if self.printer_actions is not None:
            try:
                present = self.printer_actions.read_presence(head.id)
            except Exception:
                present = None
        if present is False:
            raise gcmd.error("openace: head %s reads no filament at its sensor; push it in first" % head.id)
        if present is not True:
            # RB-28 (Q3): only the head's sensor can say a hand load happened; never "on your word".
            raise gcmd.error(self._say("openace: head %s's filament sensor cannot be read; check it, "
                                       "then try again" % head.id))
        d = Destination(head.id)
        identity = self.store.identities.get(head.id) or FilamentIdentity()
        if self.store.loaded.commit_load(head.id, HeadLoad.loaded(d, identity, Evidence.TOOLHEAD_SENSOR)) is False:
            raise gcmd.error("openace: head %s holds filament, but the record could not be saved" % head.id)
        gcmd.respond_info("openace: %s recorded loaded by hand (sensor reads filament)" % head.id)

    JOG_MAX_MM = 50
    JOG_ACE_RETRACT_MAX_MM = 10     # an ACE holds its end of the filament; the buffer takes only so much
    JOG_SPEED_MM_S = 3.0

    def cmd_JOG(self, gcmd):
        """OPENACE_JOG HEAD=<h> MM=<signed> [SPEED=<mm/s>]: a short extrude or retract on the mounted head.

        For clearing a head by hand (a declogger, a look at what comes out), idle or while a print is
        paused. On a head holding ACE filament the unit's feed assist is on for the move, because an
        idle ACE 2 holds the filament and the extruder cannot pull against it; whatever assist state
        was found is left as it was. The parser's E position is put back afterwards, so a paused print
        resumes where it stopped. Heat is the caller's: Klipper itself refuses a cold extrude.
        """
        name = "OPENACE_JOG"
        head_id = gcmd.get("HEAD", None)
        head = self.store.topology.heads.get(head_id) if head_id else None
        if head is None:
            raise gcmd.error("openace: %s needs HEAD=<head>; configured heads are %s"
                             % (name, ", ".join(sorted(self.store.topology.heads))))
        mm = gcmd.get_float("MM")
        speed = gcmd.get_float("SPEED", self.JOG_SPEED_MM_S, above=0., maxval=10.)
        if mm == 0 or abs(mm) > self.JOG_MAX_MM:
            raise gcmd.error("openace: %s moves up to %d mm at a time, not %g" % (name, self.JOG_MAX_MM, mm))
        self._reconcile_print_state()
        if self.job_active and self.lifecycle._print_state() != "paused":
            raise gcmd.error("openace: %s is refused while a print is running; pause it first" % name)
        if self.operation is not None:
            raise gcmd.error("openace: %s is in progress; wait for it to finish" % self.operation)
        if self.heater.active_head() != head.id:
            raise gcmd.error("openace: head %s is not the mounted, active head, so the move would drive "
                             "another extruder" % head.id)
        load = self.store.loaded.get(head.id)
        d = load.destination
        ace_fed = d is not None and not d.is_direct and load.state != "empty"
        if ace_fed and mm < -self.JOG_ACE_RETRACT_MAX_MM:
            raise gcmd.error("openace: head %s holds ACE filament; retract at most %d mm at a time here, "
                             "or use OPENACE_UNLOAD HEAD=%s to take it out"
                             % (head.id, self.JOG_ACE_RETRACT_MAX_MM, head.id))
        # MM is filament, whatever flow override (M221) the print had in force.
        factor = 1.0
        try:
            status = self.printer.lookup_object("gcode_move").get_status(self.reactor.monotonic())
            factor = float(status.get("extrude_factor", 1.0)) or 1.0
        except Exception:
            factor = 1.0
        run = self.gcode.run_script_from_command

        def move():
            # The restore runs even when the move raises (a cold head, a shutdown race): a paused
            # print must never be left in relative E or with a moved E origin (WM+ review).
            run("SAVE_GCODE_STATE NAME=openace_jog")
            try:
                run("M83\nG1 E%.3f F%d\nM400" % (mm / factor, int(round(speed * 60))))
            finally:
                run("RESTORE_GCODE_STATE NAME=openace_jog")
        if mm > 0 and self.coordinator is not None:
            # Pushing filament forward undoes a tip an interrupted unload had shaped.
            getattr(self.coordinator, "_tip_shaped", {}).pop(head.id, None)
        self.operation = "jog %s" % head.id
        try:
            if ace_fed and mm > 0 and self.coordinator is not None:
                why = self.coordinator.run_with_assist(d, move)
                if why:
                    raise gcmd.error("openace: %s on %s: %s" % (name, head.id, why))
            else:
                move()
        finally:
            self.operation = None
        gcmd.respond_info(self._say("openace: head %s: %s %g mm%s" % (
            head.id, "extruded" if mm > 0 else "retracted", abs(mm),
            " with the ACE feeding" if ace_fed and mm > 0 else "")))

    def cmd_UNLOADED_DIRECT(self, gcmd):
        """The other half of OPENACE_LOAD_DIRECT: a person pulled the filament out of a hand-fed head.

        openACE cannot unload hand-fed filament; whoever did (the operator, or the printer's own unload
        procedure driven from the screen) reports it here. The head sensor decides: clear records the
        head empty; filament still at the sensor is refused, because the report would be wrong.
        """
        name = "OPENACE_UNLOADED_DIRECT"
        head = self._direct_head(gcmd, name)
        self._reconcile_print_state()
        if self.job_active and self.lifecycle._print_state() != "paused":
            raise gcmd.error("openace: %s is refused while a print is running" % name)
        if self.operation is not None:
            raise gcmd.error("openace: %s is in progress; wait for it to finish" % self.operation)
        load = self.store.loaded.get(head.id)
        if load.state == "loaded" and load.destination is not None and not load.destination.is_direct:
            raise gcmd.error("openace: head %s holds ACE filament from %s; use OPENACE_UNLOAD HEAD=%s"
                             % (head.id, load.destination, head.id))
        present = None
        if self.printer_actions is not None:
            try:
                present = self.printer_actions.read_presence(head.id)
            except Exception:
                present = None
        if present is True:
            raise gcmd.error("openace: head %s still reads filament at its sensor; pull it clear first" % head.id)
        if present is not False:
            raise gcmd.error(self._say("openace: head %s's filament sensor cannot be read; check it, "
                                       "then try again" % head.id))
        if self.store.loaded.set(head.id, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR)) is False:
            raise gcmd.error("openace: head %s is empty, but the record could not be saved" % head.id)
        gcmd.respond_info("openace: %s recorded empty (sensor reads clear)" % head.id)

    def cmd_LOAD_DIRECT(self, gcmd):
        """Bring a directly-fed head to where a person can push filament into it, and record the result.

        Why this exists (operator, 2026-09-24): openACE takes over T<n> and maps it to a VIRTUAL tool,
        so the screen's own load button -- which selects with a tool command first -- now selects the
        wrong head. A head with a spool sitting on top of it is a first-class destination in every other
        respect, and it needs a first-class way to be loaded.

        Two steps, because a person has to do the middle one:

          OPENACE_LOAD_DIRECT HEAD=h1            select the head, park it, heat it, and wait
          ... push the filament in by hand ...
          OPENACE_LOAD_DIRECT HEAD=h1 DONE=1     prime it, record the load, and let the head cool

        TEMP= overrides the filament's own temperature. PRIME= is how much to push through on DONE;
        without it, the printer target's grip-to-nozzle distance (80 mm on the ZR-Ultra; 0 on a target
        that declares none). PRIME=0 extrudes nothing.
        """
        name = "OPENACE_LOAD_DIRECT"
        if gcmd.get("GRIPPED", None) is not None:
            # PRELOAD-01: the coordinator's any-state check owns the unit-record refusal, in labels.
            return self._load_gripped(gcmd, self._direct_head(gcmd, name, check_record=False))
        head = self._direct_head(gcmd, name)
        self._reconcile_print_state()
        if self.job_active and self.lifecycle._print_state() != "paused":
            raise gcmd.error("openace: %s is refused while a print is running" % name)
        if self.operation is not None:
            raise gcmd.error("openace: %s is in progress; wait for it to finish" % self.operation)
        printer_actions = self.printer_actions
        if printer_actions is None:
            raise gcmd.error("openace: this printer target cannot move; %s needs one that can" % name)

        identity = self.store.identities.get(head.id)
        temp = gcmd.get_float("TEMP", None)
        if temp is None:
            temp = float(getattr(identity, "nozzle_temp", 0) or 0)
        done = bool(gcmd.get_int("DONE", 0))
        # Without PRIME=, prime the target's grip-to-nozzle distance, so a hand load ends with filament
        # visibly at the nozzle (live 2026-09-27: 20 mm on the ZR-Ultra showed nothing; ~80 mm did).
        prime = gcmd.get_float("PRIME", float(getattr(printer_actions, "DIRECT_PRIME_MM", 0) or 0))

        if not done:
            if temp <= 0:
                raise gcmd.error("openace: no temperature for head %s: set one with OPENACE_SET_FILAMENT "
                                 "HEAD=%s ... TEMP=<c>, or pass TEMP= to %s" % (head.id, head.id, name))
            self.operation = "%s %s" % (name.lower(), head.id)
            try:
                result = self.routing.prepare_direct(head.id, temp)
                if not result.ok:
                    raise gcmd.error("openace: %s preparation failed at %s: %s" %
                                     (head.id, result.stage, result.reason))
            finally:
                self.operation = None
            gcmd.respond_info("openace: %s is parked and at %.0fC. Push the filament in until it "
                              "grips, then run: OPENACE_LOAD_DIRECT HEAD=%s DONE=1" % (head.id, temp, head.id))
            return

        # DONE: believe the sensor when there is one, and never invent evidence when there is not.
        caps = printer_actions.capabilities().heads.get(head.id)
        sensor = self.coordinator.printer.snapshot().sensors.get(head.id) if self.coordinator else None
        if caps is not None and caps.toolhead_sensor and sensor is not True:
            raise gcmd.error("openace: head %s still reports no filament (sensor says %s); push it in "
                             "further, or check the sensor" % (head.id, sensor))
        self.operation = "%s %s" % (name.lower(), head.id)
        try:
            step_max = int(getattr(sys.modules.get(type(printer_actions).__module__), "MAX_EXTRUDE_STEP_MM", 10) or 10)
            result = self.routing.complete_direct(head.id, max(0, int(round(prime))), step_max)
            if not result.loaded:
                raise gcmd.error("openace: manual load of %s did not complete: %s" % (head.id, result.reason))
            primed, prime_error = result.primed_mm, result.reason
        finally:
            self.operation = None
        self.heater.idle_standby(gcmd, None, head.id, False)
        if prime_error:
            gcmd.respond_info("openace: %s is loaded, but priming stopped after %dmm of %dmm: %s. Set what is "
                              "in it with OPENACE_SET_FILAMENT HEAD=%s"
                              % (head.id, primed, int(round(prime)), prime_error, head.id))
            return
        gcmd.respond_info("openace: %s is loaded%s. Set what is in it with OPENACE_SET_FILAMENT HEAD=%s"
                          % (head.id, (" and primed %dmm" % primed) if primed > 0 else "", head.id))

    def _load_gripped(self, gcmd, head):
        """PRELOAD-01: OPENACE_LOAD_DIRECT HEAD= GRIPPED=<mm> [TEMP=] [ID=] [ORIGIN=preload].

        The screen detected filament inserted into an empty hand-fed head and gripped it cold,
        `GRIPPED` mm past the sensor. One blocking call mounts and parks the head, heats it, pushes the
        rest of the way, purges and wipes at the purge position, records the load and lets the heater
        go to standby. Refused in a print, paused included: a hand-fed head's paused reload is the
        print's own filament change (AUD-05 D2; the hand-fed M600 belongs to the screen, 2026-11-27)."""
        name = "OPENACE_LOAD_DIRECT"
        if gcmd.get("DONE", None) is not None or gcmd.get("PRIME", None) is not None:
            raise gcmd.error("openace: GRIPPED cannot be combined with DONE or PRIME")
        origin = gcmd.get("ORIGIN", None)
        if origin is not None and origin != "preload":
            raise gcmd.error("openace: ORIGIN=%s is not known; the one accepted value is preload" % origin)
        gripped = gcmd.get_float("GRIPPED")
        temp = gcmd.get_float("TEMP", 0.0)
        self._reconcile_print_state()
        if self.job_active:
            if self.lifecycle._print_state() == "paused":
                raise gcmd.error(self._say("openace: a print is paused; head %s is loaded through the print's "
                                           "filament change, not here" % head.id))
            raise gcmd.error(self._say("openace: head %s cannot be loaded while a print is running" % head.id))
        if self.operation is not None:
            raise gcmd.error("openace: openACE is busy with another operation; try again when it finishes")
        if self.printer_actions is None or self.routing is None:
            raise gcmd.error("openace: this printer target cannot move; %s needs one that can" % name)
        op_id = self._operation_id(gcmd)
        self.operation = "openace_load_direct %s" % head.id
        self.progress.begin("load_direct", head=head.id, op_id=op_id, origin=origin)
        coordinator = self.coordinator
        outcome = None
        try:
            outcome = self.routing.load_gripped(head.id, gripped, temp)
        except Exception as exc:
            self._progress_result(False, exc)
            raise
        finally:
            self.operation = None
            # Every ending past the checks lets the heater go: a failure, a stop and an exception
            # alike (success takes the idle policy below). A refusal during the checks heated
            # nothing and touches nothing.
            if (outcome is None or not outcome.ok) and getattr(coordinator, "preload_opened", False):
                self.heater.failed_standby(gcmd, head.id, False)
        self._progress_result(outcome.ok, None if outcome.ok else outcome.reason)
        if not outcome.ok:
            if (self.progress.operation or {}).get("result") == "stopped":
                raise gcmd.error(self._say("openace: loading head %s was stopped" % head.id))
            logging.info("openace: preload of %s failed at %s: %s", head.id, outcome.stage, outcome.reason)
            raise gcmd.error(self._say("openace: %s" % outcome.reason))
        self.heater.idle_standby(gcmd, None, head.id, False)
        self.state_revision += 1
        if outcome.reason:
            gcmd.respond_info(self._say("openace: head %s is loaded (%s)" % (head.id, outcome.reason)))

    def cmd_CHECKPOINT(self, gcmd):
        """Consume a fault that arrived asynchronously, here rather than at the next command openACE
        happens to own.

        A fault cannot land between two non-yielding statements, so the only gaps that matter are after
        something that YIELDS and before something physical. openACE puts checkpoints on the commands it
        owns, but a vendor macro can yield on commands it does not -- the ZR-Ultra's start macro waits
        for its probe temperature with TEMPERATURE_WAIT, so on 2026-09-23 a fault sat latched through a
        full home and bed mesh before the tool change consumed it. Nothing unsafe happened, but the
        machine did three and a half minutes of work it did not need to.

        A target puts this immediately before anything physical it cannot otherwise prove is covered.
        It is a no-op when nothing is latched."""
        self._checkpoint(gcmd)

    def cmd_COUNTERS(self, gcmd):
        """OPENACE_COUNTERS [RESET=1] (REL-04 F6): status reads and builds per object, lane_data requests,
        hot-plug scans and each unit's replies, since boot or the last RESET=1. Read-only."""
        return self.cost_report.cmd_COUNTERS(gcmd)

    def cmd_FEED_INFO(self, gcmd):
        """OPENACE_FEED_INFO [UNIT=<id>]: read-only; report the ACE's per-slot feed counters now.

        A diagnostic for the load-verification work: polled during an assist, it shows whether the
        counters grow through one assist session. It commands no motion. The read runs in reactor steps,
        never blocking the reactor, and gives up after 2 s."""
        unit_id = gcmd.get("UNIT", None) or next(iter(sorted(self.units)), None)
        runtime = self.units.get(unit_id) if unit_id else None
        driver = getattr(runtime, "driver", None) if runtime is not None else None
        if driver is None or not driver.snapshot().connected:
            gcmd.respond_info(self._relabel("openace: FEED_INFO: unit %s is not connected" % unit_id))
            return
        got = {}
        driver.read_feed_counters(lambda rows, error: got.update(rows=rows, error=error, done=True))
        deadline = self.reactor.monotonic() + 2.0
        while not got.get("done") and self.reactor.monotonic() < deadline:
            self.reactor.pause(self.reactor.monotonic() + 0.02)
        if not got.get("done"):
            gcmd.respond_info(self._relabel("openace: FEED_INFO: %s did not answer within 2 s" % unit_id))
            return
        if got.get("rows") is None:
            gcmd.respond_info(self._relabel("openace: FEED_INFO: %s: %s" % (unit_id, got.get("error"))))
            return
        parts = []
        for index, row in enumerate(got["rows"]):
            if isinstance(row, dict):
                parts.append("slot %d steps=%s length=%s decoder=%s" % (
                    index, row.get("steps"), row.get("length"), row.get("decoder")))
        line = "openace: FEED_INFO %s t=%.2f: %s" % (unit_id, self.reactor.monotonic(), "; ".join(parts))
        logging.info(line)
        gcmd.respond_info(line)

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
                 "job: %s%s" % (st["job"]["source"], " ACTIVE" if self.job_active else "")]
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
            # Labels, never ids ("filament A2:", owner rule); clear filament by name (COLOR-01).
            lines.append("filament %s: %s %s %dC" % (self._relabel(k), i["material"] or "-",
                                                     "clear" if i.get("transparent") else (i["color"] or "-"),
                                                     i["nozzle_temp"]))
        for h, l in sorted(st["loaded"].items()):
            lines.append("loaded %s: %s %s (%s)" % (h, l["state"], l["destination"] or "", l["evidence"]))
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
                "what they belong to. Let every stop be confirmed first (try the load or unload again)."
                % "; ".join(["head %s %s" % (h, r) for h, r in sorted(busy["heads"].items())]
                            + ["unit %s %s" % (u, r) for u, r in sorted(busy["units"].items())]))
        was_corrupt = self.persistence == "corrupt"
        was_incompatible = self.persistence == "incompatible"
        previous_settings = {"units": self.store.effective_registrations(),
                             "sources": self.store.effective_source_settings()}
        try:
            _cfg, _heads, configured_units = parse_config(
                self._main_options, self._head_options, self.store.registration_overrides)
            fresh = StateStore(build_topology(self._head_cfgs, configured_units), self.config.max_virtual_tools,
                               registration_overrides=self.store.registration_overrides,
                               source_overrides=self.store.source_overrides)
            fresh.load_document(None)  # Validate override membership before deleting saved authority.
        except (ConfigError, PersistenceError) as exc:
            raise gcmd.error("openace: reset would leave incomplete config overrides; remove them first: %s" % exc)
        revision = self.store.config_revision + 1
        try:
            self._persist_candidate(fresh.to_literal(), revision)
        except Exception as e:
            raise gcmd.error("openace: reset failed, so nothing was changed: %s. The in-memory "
                             "configuration is unchanged; the state file's contents are unknown" % e)
        fresh.config_revision = revision
        self.store, self.editor.store = fresh, fresh
        self._activate_unit_settings(previous_settings, {
            "units": fresh.effective_registrations(), "sources": fresh.effective_source_settings()})
        self._hand_loaded_known = hand_loaded_heads(self.store)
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
            if head is None or self.store.topology.feed(head.id) != "unit":
                return prev(gcmd)                          # not a head openACE feeds: the vendor handles it
            if self.coordinator is None or self.routing is None:
                raise gcmd.error("openace: %s on ACE-fed head %s needs the ACE driver (not loaded); "
                                 "check the unit's connection, then try again" % (name, head.id))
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
            raise gcmd.error(self._say("openace: %s on %s needs a confirmed load; load it first, or "
                                       "try again once its filament sensor reads it" % (name, head.id)))
        self.operation = "purge %s" % head.id
        try:
            why = self.coordinator.run_with_assist(load.destination, lambda: prev(gcmd))
        finally:
            self.operation = None
        if why:
            raise gcmd.error(self._say("openace: %s on head %s: %s" % (
                name, head.id, _with_next_step(why, "Press Resume to try again."
                if self.job_active and self.lifecycle._print_state() == "printing" else "Try again."))))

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
            fault = OpenACEFault(ROUTING_UNKNOWN, "T%d is unassigned; run OPENACE_MAP_TOOL" % tool)
            fault.tool = tool
            self._refuse(gcmd, fault)
            return None
        return d

    def _select(self, gcmd, tool, stream=False):
        self._reconcile_print_state()
        previous = getattr(self, "_selection_pause_evidence", None)
        if self.job_active and not self._resume_is_paused() and not getattr(self, "_resuming", False):
            self._selection_pause_evidence = self._capture_pause_evidence()
            destination = resolve(tool, self._job_map, self.store.default_map)
            evidence = self._selection_pause_evidence
            previous_load = self.store.loaded.get(destination.head) if destination is not None else None
            changes_destination = (destination is not None and (
                tool != self._current_tool or self._active_head() != destination.head
                or (previous_load.destination is not None and previous_load.destination != destination)))
            # A new frozen map can reuse T0 for a different physical source/head.
            # The unchanged virtual number does not make its loading heat the old
            # print target. Retain this command's declared goal before any action.
            if changes_destination and evidence["intent"] is not None:
                identity = self.store.identities.get(destination.head if destination.is_direct else
                                                     "%s:%d" % (destination.unit, destination.slot))
                requested = selection_temperature(identity, self.expectations.exps.get(tool))
                if requested > 0:
                    extruder = self.store.topology.heads[destination.head].extruder
                    evidence["intent"]["selection_heaters"] = {extruder: requested}
        target = resolve(tool, self._job_map, self.store.default_map)
        op_id = self._operation_id(gcmd)
        # PERF-01: a same-tool T<n> with nothing to do begins no progress record (no UI churn). The coordinator
        # decides the no-op itself, after its own checks (review M1); this only decides the progress record, afresh
        # on every attempt (review M2: a hold and Resume can change what the first check saw).
        progress = {"begun": False}
        origin = self.__dict__.pop("_next_select_origin", None)

        def begin_progress(target):
            if progress["begun"]:
                return
            noop = False
            if target is not None and self.routing is not None and self.operation is None:
                try:
                    noop = bool(self.routing.same_tool_noop(tool, target))
                except Exception:
                    logging.exception("openace: the same-tool check failed; taking the full selection")
            if not noop:
                progress["begun"] = True
                self.progress.begin("select", head=getattr(target, "head", None), source=source_key(target),
                                    tool=tool, op_id=op_id, origin=origin)
        try:
            while True:
                begin_progress(resolve(tool, self._job_map, self.store.default_map))
                try:
                    ok = self._select_impl(gcmd, tool, stream)
                except self.SelectionInterrupted as exc:
                    # RB-14: inside a hold-policy start macro, hold here (the operation stays open)
                    # and run the same attempt again on Resume. Raises when the hold is left by a stop.
                    if not self._hold_eligible(exc):
                        raise
                    self._hold_in_place(gcmd, exc, tool=tool, destination=target)
                    continue
                except self.printer.command_error:
                    # Path C during the retry: the print was stopped from outside, the running
                    # attempt was aborted and no longer pauses (the job ended). Stand down quietly.
                    hold = self._hold
                    if (hold is not None and not self.printer.is_shutdown()
                            and (hold.stand_down or self._hold_outside_stop())):
                        self._hold_stand_down(gcmd)
                    raise
                if self._hold is not None and self._hold_after_retry(gcmd, ok, tool, target):
                    continue                       # a fault during the successful retry: held again
                break
        except Exception as exc:
            if self._hold is not None:
                self._hold_abandon()              # review blocker 1: never leave a stale hold behind
            if progress["begun"]:
                self._progress_result(False, exc)
            raise
        else:
            if progress["begun"]:
                self._progress_result(bool(ok))
            return ok
        finally:
            self._selection_pause_evidence = previous

    def _select_impl(self, gcmd, tool, stream=False):
        """The single routing authority (R1): resolve here, then hand the coordinator a destination.

        For a T command from the print stream (`stream=True`) inside a print, EVERY recoverable
        failure -- a pre-check refusal, a failed outcome or an exception out of the coordinator --
        goes through the pause path: an error out of a T command ends the
        print, which is unrecoverable (operator rule). Operator commands (OPENACE_SELECT, RESUME)
        keep raising their explicit errors."""
        self._reconcile_print_state()
        in_job = self.job_active
        started_in_job = in_job and stream          # pre-check refusals pause only for stream T commands
        # From the print file itself (or a file line RESUME is replaying), as opposed to a T command a
        # person or a screen sent while the print is paused: only the former says what the print needs.
        from_file = bool(started_in_job and self.command_from_file())
        d = None
        try:
            if self._checkpoint(gcmd):     # C4: a fault latched before this selection began
                return False
            d = self._resolve_or_error(gcmd, tool)
            if d is None:
                return False       # refused and paused by the refusal primitive
            if self.coordinator is None or self.routing is None:
                fault = OpenACEFault(UNIT_COMMUNICATION, "no ACE driver loaded; T%d resolves to %s" % (tool, d),
                                     head=d.head, unit=d.unit, slot=d.slot)
                fault.tool = tool
                self._refuse(gcmd, fault)
                return False
            if self.operation is not None:
                # A reconnect pumps the reactor, so another greenlet's T<n> can arrive in the middle of one
                # (D1, ruling 2). Selecting into a unit whose link is being rebuilt -- and whose outstanding
                # stop has not been confirmed yet -- is exactly what the reconnect is holding the line for.
                fault = OpenACEFault(MOTION_UNRESOLVED, "%s is in progress; wait for it to finish" % self.operation,
                                     retry=RETRY_AFTER_RECOVERY, head=d.head, unit=d.unit, slot=d.slot)
                fault.tool = tool
                self._refuse(gcmd, fault)
                return False
            blocked = self._unit_blocked(d)
            if blocked:
                fault = OpenACEFault(UNIT_COMMUNICATION, blocked, head=d.head, unit=d.unit, slot=d.slot)
                fault.tool = tool
                self._refuse(gcmd, fault)
                return False
        except Exception as exc:
            if self.printer.is_shutdown() or isinstance(exc, self.printer.command_error):
                raise
            logging.exception("openace: selecting T%d failed inside preflight", tool)
            if started_in_job and self._pause_print_after_failure(gcmd, tool, d, "internal", "%s: %s" % (type(exc).__name__, exc), from_file=from_file):
                return False
            raise
        previous_head = self._active_head()
        self.operation = "select T%d" % tool
        try:
            outcome = self.routing.select(tool, d)      # PERF-01: the coordinator decides a no-op after validate
        except Exception as exc:
            logging.exception("openace: selecting T%d raised", tool)
            if self.printer.is_shutdown():
                raise
            if isinstance(exc, self.printer.command_error):
                # openACE's own control-flow interruptions unwind as they are. Any other command error
                # here is a printer macro failing part-way through the change (live 2026-11-27: one
                # ended the print): inside a print that pauses like every other failed change, and
                # RESUME retries it.
                own = (self.SelectionInterrupted, self.ResumeInterrupted, self.PauseInterrupted,
                       self.FilamentActionInterrupted)
                if isinstance(exc, own) or not in_job:
                    raise
                if self._pause_print_after_failure(gcmd, tool, d, "printer", str(exc), from_file=from_file):
                    return False
                raise
            if in_job and self._pause_print_after_failure(gcmd, tool, d, "internal", "%s: %s" % (type(exc).__name__, exc), from_file=from_file):
                return False
            raise
        finally:
            self.operation = None
        if not outcome.ok:
            # A failed swap inside a print pauses whoever asked for it (the stream or the operator).
            stopped = bool(self.__dict__.pop("_stopped_by_operator", False))
            if stopped and getattr(self.coordinator, "operator_stop", True) is False:
                # A stop had been waiting for the pull-back, and the pull-back then failed by itself:
                # the coordinator withdrew the stop wording; report the fault as a fault.
                stopped = False
            if stopped:
                # The person pressed Stop: the swap did not fail, it was stopped. No fault wording, no
                # "fix the cause" (owner on hardware, 2026-11-28: Stop during a swap printed four
                # rollback-assist errors and "selecting T2 failed at unload").
                paused_by_person = self.__dict__.get("_stop_intent") == "pause"
                if in_job and self._pause_print_after_failure(
                        gcmd, tool, d, "stopped",
                        self.PAUSED_IN_CHANGE_TEXT if paused_by_person else self.STOPPED_TEXT,
                        operator_stop="pause" if paused_by_person else True, from_file=from_file):
                    return False
            elif in_job and self._pause_print_after_failure(gcmd, tool, d, outcome.stage, outcome.reason, from_file=from_file):
                return False
            message = self._say("openace: %s failed at %s: %s" % (self._change_words(tool, d), outcome.stage, outcome.reason))
            self._reconcile_print_state()
            self.heater.failed_standby(gcmd, d.head, in_job)
            if stopped and not in_job:
                logging.info("%s", message)            # where it stopped, for the log
                raise gcmd.error("openace: %s" % self._stopped_text({"head": d.head, "kind": "select"}))
            logging.info("%s", message)                # the stage, for the log
            # Plain words (owner rule 7): what failed and why, and the next press; no command names.
            raise gcmd.error(self._say("openace: %s failed (at %s): %s" % (
                self._change_words(tool, d), outcome.stage,
                _with_next_step(outcome.reason, "Press Resume to try again." if in_job and from_file else "Try again."))))
        self._current_tool = tool
        # C4: the selection yielded on the unit, so a fault may have landed during it. Consume it BEFORE
        # reporting success, because the caller's next statement is the one that heats and purges.
        if self._checkpoint(gcmd):
            return False
        if getattr(outcome, "stage", None) != ALREADY_LOADED:
            self.heater.idle_standby(gcmd, previous_head, d.head, in_job)   # PERF-01: never cool a head nobody changed
        if not self.job_active:
            self.retire_warnings()             # a load that works settles what failed before it
        if outcome.reason:
            logging.info("openace: T%d -> %s (%s)", tool, d, outcome.reason)   # e.g. the purge note
        gcmd.respond_info(self._say("openace: head %s selected (hand-fed)" % d.head if d.is_direct else
                                    "openace: %s:%d loaded into head %s" % (d.unit, d.slot, d.head)))
        return True

    def _change_words(self, tool, d=None):
        """What a filament change is, in the words a person uses (owner, 2026-11-29: "All user facing
        messages should use B1"): "loading ace1:0 into h3", which _say/_relabel turn into "loading B1
        into Head 4". Never the tool number, unless nothing resolves."""
        if d is None and tool is not None:
            try:
                d = resolve(int(tool), self._job_map, self.store.default_map)
            except Exception:
                d = None
        if d is None:
            return "loading T%s" % tool
        if d.is_direct:
            return "loading %s (hand-fed)" % d.head
        return "loading %s:%d into %s" % (d.unit, d.slot, d.head)

    def _pause_print_after_failure(self, gcmd, tool, d, stage, reason, operator_stop=False, from_file=False):
        """A failed swap inside a print PAUSES the print instead of erroring it out (operator,
        2026-09-20), so the operator can fix things and run RESUME (which redoes the swap first) --
        then RESUME. Returns False when the print is no longer active or Klipper is shut down, in which
        case the caller raises as before."""
        self._reconcile_print_state()
        if not self.job_active or self.printer.is_shutdown():
            return False
        message = "openace: %s failed at %s: %s" % (self._change_words(tool, d), stage, reason)
        if operator_stop == "pause":
            message = "openace: paused while %s" % self._change_words(tool, d)
        elif operator_stop:
            message = "openace: stopped while %s" % self._change_words(tool, d)
        message = self._say(message)
        if self.coordinator is not None and (operator_stop or getattr(self.coordinator, "paused", None) is None):
            try:
                self.coordinator.record_pause(tool, d, stage, reason)
            except Exception as exc:
                logging.warning("openace: could not record the pause: %s", exc)
        record = self.resume_transaction.retain(tool, getattr(self.coordinator, "paused", None))
        if record is not None and from_file:
            # The print asked for this tool and did not get it, so this is the tool Resume must
            # establish (a selection typed by a person while paused does not change that). A record made a moment earlier by an asynchronous pause (a stop landing in
            # tip shaping) holds the tool that was still printing, and `retain` keeps the first value
            # it was given: on hardware, 2026-11-28, a stopped change to T2 was resumed by
            # re-selecting T1, which would have printed on in the wrong filament.
            record.required_tool = tool
            record.required_derived = False
        fault = OpenACEFault(INTERNAL_ERROR if stage == "internal" else SELECTION_FAILED,
                             message, retry=RETRY_AFTER_RECOVERY,
                             head=d.head if d is not None else None,
                             unit=d.unit if d is not None else None,
                             slot=d.slot if d is not None else None)
        fault.tool = tool
        if stage == "internal":
            self._fault_sequence += 1
            self.resume_transaction.note_fault(fault, self._current_session(fault.unit))
            if record.internal_error_id is None:
                record.internal_error_id = "job-%d:error-%d" % (record.generation, self._fault_sequence)
            record.internal_resolved = False
        boundary = self._start_boundary
        if boundary is not None and (boundary.get("kind") != "guard" or self.command_from_file()):
            # Inside a vendor start macro a pause here would not stop the macro's remaining lines
            # (live 2026-09-22: START_PRINT heated and purged a cold, wrong extruder after T0 was
            # refused and the print died). Unwind the macro instead; its wrapper pauses.
            exc = self.SelectionInterrupted("%s" % message)
            exc.tool, exc.stage, exc.detail = tool, stage, reason
            exc.fault = fault
            raise exc
        pause_scope = self.resume_transaction.capture_command_scope()
        paused = self._verified_pause(gcmd)
        if self.resume_transaction.command_scope_is_retired(pause_scope):
            self.resume_transaction.retire_command(pause_scope)
            return True
        if not paused:
            # Codex review 2026-09-20: a PAUSE that did not take must not be reported as a pause --
            # the stream would go on printing after a failed swap. Fall through to the error path.
            gcmd.respond_raw("!! %s. The print could NOT be paused; erroring out instead." % message)
            return False
        # The record's `unit_lost` is from when the pause was taken; say "disconnected" only for this
        # tool's own pause and only while that unit is still down (review of 8ae1469).
        record = (getattr(self.coordinator, "paused", None) or {}) if self.coordinator else {}
        lost = record.get("unit_lost") if record.get("tool") == tool else None
        if lost:
            try:
                lost = None if self.coordinator.units[lost].snapshot().connected else lost
            except Exception:
                lost = None
        if operator_stop:
            gcmd.respond_info("%s." % message if operator_stop == "pause" else "%s; the print is paused." % message)
        elif lost:
            # The cause is the link, and the screen's notice says so; the console says the same thing
            # instead of how the swap failed (owner, 2026-11-28: a raw fault line sat in the top bar).
            gcmd.respond_raw("!! openace: %s disconnected during the filament change to T%d. Print paused: "
                             "plug it back in, then press Resume."
                             % (unit_title(getattr(self.store, "unit_letters", None), lost), tool))
        else:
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
        # Even a second fault merged into the same latch is new work. Object identity alone
        # cannot detect escalation that arrived while recovery was yielding.
        self._fault_sequence += 1
        self.resume_transaction.note_fault(fault, current)
        if self._pending_fault is not None:
            kept = self._pending_fault["fault"]
            if _STRICTER.get(fault.retry, 0) > _STRICTER.get(kept.retry, 0):
                logging.warning("openace: a later fault raises the recovery requirement from %s to %s: %s",
                                kept.retry, fault.retry, fault.describe())
                kept.retry = fault.retry
                # The old instruction belonged to the WEAKER fault. Keeping "reconnect, then RESUME"
                # after escalating to unresolved motion also suppressed describe()'s stricter default,
                # so the operator was told to do the lesser thing (Codex, 2026-09-23).
                kept.recovery = getattr(fault, "recovery", None)
            return False
        self._pending_fault = {"fault": fault, "generation": self._job_generation, "session": current}
        self._retain_pause_evidence(self.resume_transaction.pending)
        logging.warning("openace: latched an asynchronous fault: %s. The stream is suspended; the next "
                        "checkpoint will act on it.", fault.describe())
        self.native_suspension.request(self._say(fault.describe()))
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
            unit = getattr(ev, "source", None)
            if any(l.destination is not None and l.destination.unit == unit
                   for l in self.store.loaded.all().values() if l.destination is not None):
                return True
            return any(u == unit for u, _s in self._operation_sources())
        unit, slot = getattr(ev, "source", None), (getattr(ev, "data", None) or {}).get("slot")
        if unit is None or slot is None:
            return True                     # cannot place it: do not silently ignore a fault
        for load in self.store.loaded.all().values():
            d = load.destination
            if d is not None and d.unit == unit and d.slot == slot:
                return True                 # the head is loaded from this source
        if (unit, slot) in self._operation_sources():
            return True                     # the change in flight is using it
        logging.info("openace: %s on %s:%s does not concern the running print; not pausing",
                     ev.kind, unit, slot)
        return False

    def _operation_sources(self):
        """Every (unit, slot) an operation in flight is using.

        `reservations.all()` is a resource-key -> op-id mapping, NOT objects: reading `.unit`/`.slot`
        off its values silently matched nothing, so an in-flight destination was never recognised
        (Codex, 2026-09-23). The coordinator tracks the real pairs per operation."""
        return set(self.coordinator.operation_sources())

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
        # Inside the vendor's PAUSE macro, unwinding would abandon the park half-done and leave the head
        # over the print (Codex, 2026-09-24). The pause itself is already holding the stream, so there is
        # nothing to gain: let the park finish and keep the latch for the resume path.
        #
        # The test is the PARK being in flight, NOT `is_paused`. Latching sets `is_paused` itself, so a
        # broader guard here silently disabled every later checkpoint -- which is exactly what it did
        # when first written, and three tests caught it.
        if "PAUSE" in self._macros_in_script():
            return False
        # Cleared only once the refusal has converted it into resumable state. If the refusal RAISES
        # through the operator path -- someone typing OPENACE_CHECKPOINT at the console -- no record is
        # made and the latch would simply be gone, so it is put back (Codex, 2026-09-24).
        replay_before = self._interrupted_start
        self._pending_fault = None
        try:
            return self._refuse(gcmd, fault)
        except Exception:
            if self._pending_fault is None and self._interrupted_start is replay_before:
                self._pending_fault = pending
            raise

    # ------------------------------------------------------------------ the refusal primitive (phase 1)

    def _protected_macros(self):
        """Vendor macros the target declared as ones an openACE refusal can occur inside, and whose
        remaining body must not run after one. These are the macros we wrap with a boundary."""
        return (set(getattr(self.adapter, "VENDOR_START_MACROS", ()) or ())
                | set(getattr(self.adapter, "VENDOR_HEATER_MACROS", ()) or ()))

    def command_from_file(self):
        """True while the command being handled came from the print file (or is a file command being
        replayed by RESUME), as opposed to one a person typed."""
        return bool(self._cmd_from_sd() or self.resume_transaction.replaying_file_command())

    def _cmd_from_sd(self):
        """Did this command come out of the file being printed? Klipper answers it: virtual_sdcard sets
        the flag around each dispatched line and exposes `is_cmd_from_sd()` (upstream's own sdcard_loop
        uses it the same way). It stays true through nested macro expansion, and the gcode mutex stops a
        console command being mistaken for file input. No object, or no accessor: treat as operator
        input, because a target without virtual_sdcard must never silently get pause semantics."""
        if self._hold_lend:
            return False            # RB-14: a command lent during a start-up hold is a person's, not the file's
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
                # Upper-case: that is how g-code names every command, and how the declared and
                # guarded sets are kept. A lower-case [gcode_macro my_change] must match MY_CHANGE
                # (independent review, 2026-11-28: it did not, and the print ended).
                running.add((name.split(" ", 1)[1] if " " in name else name).upper())
        return running

    def console_line(self, text):
        """A line the coordinator wants a person to read on the console, with labels, never ids."""
        try:
            self.gcode.respond_info(self._say(text))
        except Exception:
            logging.exception("openace: a console line could not be shown")

    def _slot_words(self, unit_id, slot):
        """"ACE A slot 2" for a log line (TIP-02 §6 step 1); the id form for an unlettered unit."""
        return slot_words(getattr(self.store, "unit_letters", None), unit_id, slot)

    def _say(self, text):
        """Console text a person reads: slot labels and head NUMBERS, not internal ids (owner,
        2026-11-28: the top bar showed "ace0:0: connection lost"). `ace0:0` becomes "A1", `h1` "Head 2"."""
        try:
            return user_text(text, self.store.topology.units, self.store.topology.heads,
                             self.store.unit_letters)
        except Exception:
            return str(text)

    def _relabel(self, text):
        """A command's answer as a person reads it: unit ids become their labels (`ace0` "ACE A",
        `ace0:1` "A2"). Head ids, command arguments and config section names are left as typed."""
        try:
            # Heads too: "B1 -> h3" read on the console is "B1 -> Head 4" (owner: 1-based, no ids).
            return user_text(text, self.store.topology.units, self.store.topology.heads,
                             self.store.unit_letters)
        except Exception:
            return str(text)

    # Only where the hint ends its clause ("...; run OPENACE_RECOVER", "...rerun OPENACE_RECOVER."):
    # "run OPENACE_RECOVER and confirm it is empty" or one with arguments reads wrong rewritten.
    _RECOVER_HINT = re.compile(r"\b(?:re)?run OPENACE_RECOVER(?=\s*(?:$|[;.,)]))")

    def _resume_words(self, text):
        """Resume-path console text as a person reads it: labels, not ids, and no command to type
        where pressing Resume does the same thing (its preparation runs the recovery itself)."""
        return self._RECOVER_HINT.sub("press Resume to try again", self._relabel(text))

    def _refuse(self, gcmd, fault):
        """Turn an openACE fault into the right g-code outcome. THE single place that decides.

        Returns True when the print was paused and the caller should return normally, and raises
        otherwise. Never call this with an exception openACE did not construct: a thermal fault, an MCU
        shutdown or a vendor macro's error must propagate untouched, and wrapping one here to obtain
        pause semantics would trade a lost print for a damaged machine."""
        interruption = self.resume_transaction.interruption(fault)
        if interruption is not None:
            raise interruption
        from_file = self._cmd_from_sd() or self.resume_transaction.replaying_file_command()
        d = decide(from_file, self._start_boundary is not None,
                   self._macros_in_script(), self._protected_macros() | self._guarded_macros)
        message = self._say(fault.describe())
        if d.outcome == RAISE:
            raise gcmd.error("openace: %s" % message)
        if d.outcome == UNWIND:
            exc = self.SelectionInterrupted(message)
            exc.fault = fault
            exc.tool = getattr(fault, "tool", None)
            # What faulted, for a boundary that abandons the macro and has RESUME retry this command.
            exc.command, exc.raw = gcmd.get_command(), gcmd.get_raw_command_parameters()
            raise exc
        if d.outcome == UNWIND_UNPROTECTED:
            # Deliberate, and the one place openACE overrides "pause, never cancel" (see refusal.py).
            logging.error("openace: %s -- %s. Pausing and unwinding; the print may end. Declare the "
                          "macro in the target's VENDOR_START_MACROS to make this recoverable.",
                          message, d.why)
            self._verified_pause(gcmd)
            exc = self.SelectionInterrupted(
                "%s. This happened inside %s, which the target did not declare, so its remaining body "
                "could not be allowed to run." % (message, ", ".join(d.unprotected)))
            exc.fault = fault
            raise exc
        self.resume_transaction.retain()
        pause_scope = self.resume_transaction.capture_command_scope()
        paused = self._verified_pause(gcmd)
        if self.resume_transaction.command_scope_is_retired(pause_scope):
            self.resume_transaction.retire_command(pause_scope)
            return True
        if not paused:
            gcmd.respond_raw("!! openace: %s. The print could NOT be paused; erroring out instead." % message)
            raise gcmd.error("openace: %s" % message)
        # PAUSE_AND_RETURN is only safe for a command whose omission is harmless, and a command out of
        # the FILE is never that: virtual_sdcard has already consumed the line, so returning normally
        # drops it. A tool change would be skipped, a heat would never happen, and RESUME would carry on
        # past both (Codex, 2026-09-23). So the command records itself for replay before returning.
        self._record_for_replay(gcmd, fault)
        gcmd.respond_raw("!! openace: %s. Print paused: fix the cause, run RESUME." % message)
        return True

    def _record_for_replay(self, gcmd, fault, macro=None, raw=None):
        """Remember the command a pause swallowed, so RESUME can re-issue it.

        The structured fault is kept, not just its rendered text: the retry policy is what decides
        whether RESUME may replay at all, and a record carrying only a message cannot enforce
        RETRY_NEVER."""
        # A checkpoint's latched fault already owns its sequence. A new synchronous refusal is a
        # separate fact even when earlier work still owns the replay; never lose its stricter policy.
        if not self.resume_transaction.has_recorded_fault(fault):
            self._fault_sequence += 1
            self.resume_transaction.note_fault(fault, fault.session)
        if self._interrupted_start is not None:
            return                                   # an earlier interruption already owns the replay
        name = macro or gcmd.get_command()
        params = raw if raw is not None else gcmd.get_raw_command_parameters()
        tool = getattr(fault, "tool", None)
        if tool is None and re.fullmatch(r"T[0-9]+", name):
            tool = int(name[1:])
        selects = None
        if name == "OPENACE_SELECT":
            # The file's own way of asking for a tool: the command says which one, whatever the
            # fault that stopped it was about.
            asked = re.search(r"(?:^|\s)TOOL=([0-9]+)(?:\s|$)", str(params or ""), re.I)
            selects = int(asked.group(1)) if asked else tool
            # The command names its own tool: that is what the print asked for (review 2026-11-29: a fault
            # latched at this checkpoint could carry another tool and RESUME would select that one).
            tool = selects if selects is not None else tool
        if tool is None and (self.heater.is_heat_command(name) or name == "OPENACE_CHECKPOINT"):
            # The addressed heater may be another alias/head; it is not a selection.
            # Retain the print's tool before an operator unload can clear current_tool.
            tool = self._resume_tool()
        if tool is None and name in self._protected_macros():
            param = getattr(self.adapter, "INITIAL_TOOL_PARAM", None)
            value = gcmd.get(param, None) if param is not None else None
            if value is not None and str(value).isdigit():
                tool = int(value)
        self._interrupted_start = {"macro": name, "raw": params, "job": self._job_identity(),
                                   "tool": tool, "reason": fault.describe(),
                                   "fault": fault, "retry": fault.retry}
        record = self.resume_transaction.retain(tool, replay=self._interrupted_start)
        if re.fullmatch(r"T[0-9]+", name):
            # An asynchronous pause can capture the last good tool while this file selection
            # is still yielding. The consumed T command owns the next print's tool intent;
            # keeping the previous tool here would undo its replay before releasing the file.
            record.required_tool = int(name[1:])
            record.required_derived = False
        elif selects is not None:
            record.required_tool = selects          # the same intent, spelled OPENACE_SELECT TOOL=n
            record.required_derived = False
        elif name in getattr(self.adapter, "VENDOR_START_MACROS", ()):
            # A restartable START owns its declared initial selection as well. Replaying it
            # must not subsequently restore the tool captured from the previous job.
            record.required_tool = tool
            record.required_derived = False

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
        # TEMPERATURE_WAIT is Klipper's, but openACE now consumes a latched fault around it, so a
        # refusal can unwind from inside a macro that merely waits for heat. The scan has to say so
        # (Codex, 2026-09-24).
        owned = {"M104", "M109", "TEMPERATURE_WAIT"}
        owned |= set(getattr(self.adapter, "VENDOR_HEATER_MACROS", ()) or ())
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
        unsafe, unclassified = self._macros_reaching_owned_commands()
        unsafe = sorted(set(unsafe) - self._guarded_macros)
        unclassified = sorted(set(unclassified) - self._guarded_macros)
        if self._guarded_macros:
            logging.info("openace: %d macro(s) that can reach an openACE command are guarded: a filament "
                         "fault inside one during a print pauses the print (%s)",
                         len(self._guarded_macros), ", ".join(sorted(self._guarded_macros)))
        if unsafe:
            logging.warning(
                "openace: %d macro(s) reach a command openACE owns and could not be guarded. If one of "
                "these can run from a running file, a refusal inside it will end the print instead of "
                "pausing it: %s", len(unsafe), ", ".join(unsafe))
        if unclassified:
            logging.warning("openace: %d macro(s) build a command name dynamically (e.g. T{INITIAL_TOOL}) "
                            "and could not be guarded; if one can reach an openACE command from a "
                            "running file, a refusal inside it will end the print: %s",
                            len(unclassified), ", ".join(unclassified))

    def _macros_reaching_owned_commands(self):
        """(reaching, dynamic): macros that are not openACE's own and not declared by the target, from
        which an openACE-owned command can be reached, and those whose command names are computed."""
        sources = self._macro_sources()
        if not sources:
            return [], []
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
        # openACE's OWN macros are excluded. It invokes them itself, inside an operation that already
        # holds the boundary, so they are not a route by which a print reaches an unrecoverable refusal.
        # Including them made the real warning 19 names long on live hardware, which is the length at
        # which a warning stops being read (2026-09-23).
        ours = {str(n).upper() for n in self._openace_registered}
        ours |= {str(n).upper() for n in getattr(self, "_macro_facades", {})}
        ours |= {str(n).upper() for n in (getattr(self, "target", None).macros.values()
                                          if getattr(self, "target", None) else ())}
        ours |= {m for m in sources if m.startswith("_OPENACE")}
        protected = {str(n).upper() for n in self._protected_macros()} | ours
        return sorted(reaching - protected), sorted(dynamic - protected - reaching)

    # Commands openACE or Klipper's own pause/resume already wrap; a second boundary adds nothing, and
    # a person issues them, so a fault inside one is an ordinary error with the print left paused.
    GUARD_EXEMPT = ("PAUSE", "RESUME", "CANCEL_PRINT", "M24", "M25", "SDCARD_PRINT_FILE")

    def _install_guard_boundaries(self):
        """Wrap every macro from which an openACE command can be reached, so that a filament fault
        inside one during a print pauses the print instead of ending it (owner, 2026-11-28: every
        reasonably addressable way a print can be lost; docs/design/2026-11-28-no-lost-prints.md).

        No declaration is needed. The fault unwinds the macro, whose remaining lines are abandoned;
        the print is paused; the command that faulted is what RESUME retries before the file's next
        line. A macro whose remainder must not be abandoned is declared by the target as a start
        macro and is replayed whole instead."""
        reaching, dynamic = self._macros_reaching_owned_commands()
        exempt = {str(n).upper() for n in self.GUARD_EXEMPT}
        exempt |= {str(n).upper() for n in self.lifecycle._native_aliases("pause")}
        exempt |= {str(n).upper() for n in self.lifecycle._native_aliases("resume")}
        for name in sorted(set(reaching) | set(dynamic)):
            if name in exempt or name in self._guarded_macros:
                continue
            if re.fullmatch(r"T[0-9]+", name) or self.heater.is_heat_command(name):
                continue   # a redefined T<n> / M104 / M109: openACE's own handler records itself
            prev = self.gcode.register_command(name, None)
            if prev is None:
                continue                                  # defined in the config but not a command
            self.gcode.register_command(name, self._make_start_macro_wrapper(name, prev, kind="guard"),
                                        desc="openACE-guarded %s (a filament fault inside it pauses the print)" % name)
            self._guarded_macros.add(name)

    def _verified_pause(self, gcmd):
        """Pause the print stream and confirm it. The PAUSE macro runs the vendor's park and saves the
        vendor's resume state; Klipper's NATIVE handler (`pause_resume.cmd_PAUSE`) suspends the
        virtual_sdcard, saves PAUSE_STATE and sets `is_paused`, so a later RESUME works. Both are run;
        Native capture always precedes vendor parking, including ordinary failed swaps: saving after a
        park would make native RESUME return to the parked position. `is_paused` confirms it when the object exists -- unless the file is still
        being read, which a stale flag cannot hide; a raise with no way to confirm counts as not paused."""
        pr = self.printer.lookup_object("pause_resume", None)
        vsd = self.printer.lookup_object("virtual_sdcard", None)
        def stream_running():
            # The file is being read and no pause is pending. A pause requested from inside the file
            # only sets `must_pause_work` (the reader stops after the current line), so that counts as
            # stopping, not running.
            active = getattr(vsd, "is_active", None)
            return bool(active is not None and active() and not getattr(vsd, "must_pause_work", False))
        def paused_now():
            if pr is not None:
                # Live 2026-09-23: `is_paused` stayed true after the vendor's resume while the print ran
                # on. The flag alone is not proof; a file still being read means the print is NOT paused.
                return bool(getattr(pr, "is_paused", False)) and not stream_running()
            # No pause_resume object (not universal in Klipper): the print's own state is the evidence,
            # never the fact that a PAUSE macro returned.
            return self.lifecycle._print_state() == "paused"
        record = self.resume_transaction.retain() if self.job_active else None
        self._retain_pause_evidence(record)
        if record is not None and record.pause_in_progress:
            return paused_now()
        scope = (self._job_generation, self._job_identity(), self.job_active)
        def owns_pause():
            return (not self.printer.is_shutdown()
                    and scope == (self._job_generation, self._job_identity(), self.job_active)
                    and (record is None or self.resume_transaction.pending is record))
        def native():
            if pr is not None:
                try:
                    pr.cmd_PAUSE(gcmd)
                except Exception as exc:
                    logging.warning("openace: native pause raised: %s", exc)
                    if self.printer_actions.is_safety_exception(exc):
                        raise
        def macro():
            if record is not None and record.vendor_pause_attempted:
                return False
            # Live 2026-09-23: a latched fault suspended the stream, then the refusal that consumed it
            # ran PAUSE while the vendor's PAUSE was already executing, and Klipper's re-entry guard
            # rejected it -- so the vendor park never finished. Asking first is cheap; the native pause
            # below is what actually holds the print either way.
            if "PAUSE" in self._macros_in_script():
                if record is not None:
                    record.vendor_pause_attempted = True
                    if record.resume_states is None:
                        record.resume_state_error = "vendor PAUSE is still executing; its original restore state is not established"
                logging.info("openace: PAUSE is already running; not calling it again")
                return False
            if record is not None:
                record.vendor_pause_attempted = True
            try:
                line = "PAUSE"
                if gcmd.get_command() == "PAUSE":
                    raw = gcmd.get_raw_command_parameters()
                    if raw:
                        line += " " + raw
                self.gcode.run_script_from_command(line)
            except Exception as exc:
                if isinstance(exc, self.PauseInterrupted) and getattr(exc, "attempt", None) is record:
                    logging.info("openace: obsolete vendor PAUSE unwound: %s", exc)
                    return False
                logging.warning("openace: PAUSE after a failed swap raised: %s", exc)
                if record is not None and owns_pause():
                    record.resume_state_error = "vendor PAUSE failed; original restore state is not established: %s" % exc
                    if self.coordinator is not None:
                        try:
                            self.coordinator.hold_external_printer_motion(
                                "pause-hold:%d" % record.generation, record.resume_state_error)
                        except Exception as cleanup:
                            logging.exception("openace: retaining vendor PAUSE motion hold failed")
                            # Retaining evidence must not replace the original native
                            # safety error with a bookkeeping failure. Conversely, a
                            # new safety error takes precedence over an ordinary fault.
                            if self.printer_actions.is_safety_exception(exc):
                                raise exc from cleanup
                            if self.printer_actions.is_safety_exception(cleanup):
                                raise cleanup from exc
                            raise
                if self.printer_actions.is_safety_exception(exc):
                    raise
                return False
            return True
        stale = pr is not None and (getattr(pr, "is_paused", False) or getattr(pr, "pause_command_sent", False))
        if stale and stream_running():
            # Either flag left set while the file is still being read breaks the next pause. A stale
            # `is_paused` makes Klipper's PAUSE answer "Print already paused" and do nothing; a stale
            # `pause_command_sent` makes it mark the print paused WITHOUT stopping the reader. Either way
            # the print carries on while openACE believes it stopped it. CLEAR_PAUSE resets both.
            logging.warning("openace: Klipper's pause state was left set while the print was running; "
                            "clearing it before pausing")
            try:
                pr.cmd_CLEAR_PAUSE(gcmd)
            except Exception as exc:
                logging.warning("openace: CLEAR_PAUSE raised: %s", exc)
                if self.printer_actions.is_safety_exception(exc):
                    raise
                pr.is_paused = False
                pr.pause_command_sent = False
        if not owns_pause():
            return False
        if record is not None:
            record.pause_in_progress = True
        parked = False
        outer_pause_boundary = self.resume_transaction.pause_boundary
        self.resume_transaction.pause_boundary = record
        try:
            owns_native = getattr(self.printer_actions, "pause_macro_owns_native", None)
            vendor_native = (pr is not None and owns_native is not None and owns_native()
                             and (record is None or record.interruption_state_error is None))
            if not vendor_native:
                native()
            if not owns_pause():
                return False
            if record is None or record.interruption_state_error is None:
                try:
                    parked = macro()
                finally:
                    # The macro was trusted to pause natively; if it did not, hold the print anyway.
                    if vendor_native and owns_pause() and not paused_now():
                        native()
            else:
                logging.error("openace: reader paused without vendor parking because original pause evidence is unavailable: %s",
                              record.interruption_state_error)
            return owns_pause() and paused_now()
        finally:
            self.resume_transaction.pause_boundary = outer_pause_boundary
            if record is not None:
                record.pause_in_progress = False
                if (self.resume_transaction.pending is record and self.job_active
                        and record.generation == self._job_generation
                        and record.job_identity == self._job_identity() and paused_now()
                        and record.resume_states is None and parked):
                    capture = getattr(self.printer_actions, "capture_resume_state", None)
                    if capture is not None:
                        try:
                            saved = capture()
                            if record.interruption_state is not None:
                                saved = self.printer_actions.bind_interrupt_state(saved, record.interruption_state)
                        except Exception as exc:
                            if owns_pause():
                                record.resume_state_error = "original pause state capture failed: %s" % exc
                            logging.exception("openace: original pause state capture failed")
                        else:
                            if (self.resume_transaction.pending is record and self.job_active
                                    and record.generation == self._job_generation
                                    and record.job_identity == self._job_identity()):
                                record.resume_states = saved

    # ----------------------------------------------------------------- vendor start-macro boundary
    def _job_identity(self):
        job = self.job if isinstance(getattr(self, "job", None), dict) else {}
        return (job.get("file"), job.get("config_revision"), job.get("source"))

    def _capture_pause_evidence(self):
        scope = (self._job_generation, self._job_identity())
        try:
            state = self.printer_actions.capture_interrupt_state()
            intent = self.printer_actions.capture_print_intent()
            return {"scope": scope, "state": state, "intent": intent, "error": None}
        except Exception as exc:
            logging.exception("openace: original pause evidence capture failed")
            return {"scope": scope, "state": None, "intent": None,
                    "error": "%s: %s" % (type(exc).__name__, exc)}

    def _retain_pause_evidence(self, record):
        if (record is None or record.resume_states is not None or record.interruption_state is not None
                or record.interruption_state_error is not None):
            return
        evidence = getattr(self, "_selection_pause_evidence", None)
        if evidence is None or evidence["scope"] != (self._job_generation, self._job_identity()):
            evidence = self._capture_pause_evidence()
        record.interruption_state = evidence["state"]
        record.print_intent = evidence["intent"]
        record.interruption_state_error = evidence["error"]

    def _make_start_macro_wrapper(self, name, prev, kind="start"):
        """The boundary around a vendor start macro (e.g. START_PRINT). A SelectionInterrupted raised
        by a T command inside it has already unwound the macro's remaining lines; here the interruption
        is recorded for RESUME, the print is paused (native first) and the command RETURNS normally so
        virtual_sdcard sees no error. Any other error propagates untouched. Returns "ok",
        "interrupted" or raises when the print could not be paused."""
        def handler(gcmd):
            outer = self._start_boundary
            entry_macros = self._macros_in_script()
            ctx = {"name": name, "raw": gcmd.get_raw_command_parameters(), "job": self._job_identity(),
                   "kind": kind, "outer": outer}
            self._start_boundary = ctx
            try:
                # C4: entry, before the vendor macro moves anything. A checkpoint that PAUSED (rather
                # than unwinding) returns True, and the macro must then not run at all.
                # At ENTRY the macro's own `in_script` is still false, so the decision is a plain
                # pause rather than an unwind -- and the macro has not run. `_refuse` records the
                # command it swallowed, which here IS this macro with its own parameters, so RESUME
                # replays start-up instead of carrying on past the skipped line (Codex, 2026-09-23).
                if kind != "guard" and self._checkpoint(gcmd):
                    return
                prev(gcmd)
                if kind == "start" and outer is None and self._hold_policy(name) == "hold":
                    if self._exit_checkpoint_after_hold_macro(gcmd, name):
                        return
                elif kind != "guard" and self._checkpoint(gcmd):   # C4: exit, before startup is declared complete
                    return
            except self.SelectionInterrupted as exc:
                if not isinstance(getattr(exc, 'fault', None), OpenACEFault):
                    raise  # a class name alone does not declare a recoverable interruption
                if outer is not None or (kind == "heater" and entry_macros - self._protected_macros()):
                    # NESTED boundary (Codex, 2026-09-23). Protected macro A called protected macro B;
                    # catching here would pause the print and return normally, and A's remaining body --
                    # the heating and the purge -- would then run anyway. That is the very defect the
                    # boundary exists to prevent, reached one level further in. Only the OUTERMOST
                    # boundary converts an interruption into a pause; an inner one re-raises so the
                    # whole nest unwinds.
                    if kind in ("start", "heater") and getattr(exc, "declared", None) is None:
                        # A declared start macro inside a guarded one: the outer boundary must still
                        # replay THIS macro whole, not just retry the command that faulted.
                        exc.declared = (name, ctx["raw"])
                    raise
                if getattr(exc, 'scope_retired', False) is True:
                    # A yielding heater call lost its admitted job/record. Unwind the old
                    # macro's entire nest without attaching its replay or pause to a new job.
                    admitted = getattr(exc, 'admitted_scope', None)
                    if self.resume_transaction.command_scope_is_retired(admitted):
                        return
                    raise  # invalid retirement evidence retains native error handling
                stood_down = isinstance(exc, self.HoldStoodDown)
                if stood_down and self._print_terminal():
                    # RB-14 path C: the print was stopped from outside during the hold. Nothing to
                    # pause and nothing to replay; any G-code here could be dropped by a quick stop.
                    gcmd.respond_info("openace: the print was stopped during the start-up hold")
                    return
                hold_stop = stood_down or getattr(exc, "hold_release", None) == "stop"
                fault = exc.fault
                replay_name, replay_raw = name, ctx["raw"]
                if kind == "guard":
                    # Abandon this macro; RESUME retries the command that faulted (or replays a
                    # declared macro that was running inside it), then the file continues.
                    if entry_macros - (self._protected_macros() | self._guarded_macros):
                        # A macro with no boundary of its own was already running when this one was
                        # called (for example a helper openACE itself invoked). Returning normally
                        # here would let ITS remaining lines run after a failed swap; let the unwind
                        # carry on up instead (independent review, 2026-11-28).
                        raise
                    declared = getattr(exc, "declared", None)
                    tool = getattr(exc, "tool", None)
                    command = str(getattr(exc, "command", None) or "").upper()
                    replayable = bool(re.fullmatch(r"T[0-9]+", command)) or command == "OPENACE_CHECKPOINT" \
                        or (bool(command) and self.heater.is_heat_command(command))
                    if declared is not None:
                        replay_name, replay_raw = declared
                    elif replayable:
                        replay_name, replay_raw = command, getattr(exc, "raw", "") or ""
                    elif tool is not None:
                        # Any other way of selecting (OPENACE_SELECT TOOL=n, a vendor load macro): what
                        # RESUME redoes is the selection itself.
                        replay_name, replay_raw = "T%d" % tool, ""
                    else:
                        raise  # nothing RESUME knows how to redo: the old outcome, never a silent skip
                self._record_for_replay(gcmd, fault, macro=replay_name, raw=replay_raw)
                record = self._interrupted_start
                self.resume_transaction.retain(record["tool"], replay=record)
                pause_scope = self.resume_transaction.capture_command_scope()
                if hold_stop:
                    # RB-14 path B: the stock quick stop. Native pause only, no vendor park; the
                    # replay is still recorded in case the stop does not end the print (R2-5).
                    paused = self._native_pause_only(gcmd)
                else:
                    paused = self._verified_pause(gcmd)
                # Vendor parking can yield. A retired START must neither clear a
                # replacement replay nor report its old pause result against that job.
                if self.resume_transaction.command_scope_is_retired(pause_scope):
                    return
                if not paused:
                    self._interrupted_start = None
                    raise gcmd.error("%s. The print could NOT be paused; erroring out instead." % exc)
                if hold_stop:
                    gcmd.respond_info("openace: stopped at start-up; %s did not continue" % name)
                elif getattr(exc, "hold_release", None) == "cancel":
                    gcmd.respond_info("openace: start-up hold cancelled; %s did not continue" % name)
                elif kind == "guard":
                    gcmd.respond_raw("!! %s. %s was interrupted there and its remaining lines did not run. "
                                     "Fix the cause and RESUME: %s is retried and the print continues."
                                     % (exc, name, replay_name))
                elif kind == "heater":
                    gcmd.respond_raw("!! %s. %s was interrupted; fix the cause and RESUME to finish the heat wait."
                                     % (exc, name))
                else:
                    gcmd.respond_raw("!! %s. %s was interrupted there: its remaining start-up (heating, purge) "
                                     "did not run. Fix the cause and RESUME: %s will be re-run from the start."
                                     % (exc, name, name))
                return
            finally:
                self._start_boundary = outer
                if outer is None and kind == "start":
                    self._hold_unwinding = False
            if kind == "guard":
                return        # a guard owns no replay record: nothing to mark complete
            if kind == "heater":
                self.heater.record_completed_macro_heat(name)
            record = self._interrupted_start
            if record is not None and record["macro"] == name and record["job"] == self._job_identity():
                self._interrupted_start = None                # the replay completed
        if kind == "heater":
            # RB-14 catch point 2: a routed heat/wait nested in a held start macro is re-run whole
            # on Resume ("heat/wait is repeatable readiness") instead of replaying the start macro.
            return lambda gcmd: self.run_holdable(gcmd, lambda: handler(gcmd))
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
        captured = self.resume_transaction.pending
        generation = self._job_generation
        identity = self._job_identity()
        def owns_replay():
            return (self.job_active and self._job_generation == generation
                    and self._job_identity() == identity
                    and self.resume_transaction.pending is captured)
        if record["job"] != self._job_identity():
            gcmd.respond_raw("!! openace: interrupted work belongs to another job; establish its mapping before RESUME")
            return False
        # The record carries the structured fault's retry policy, so RETRY_NEVER can actually be
        # enforced rather than inferred from a rendered message (Codex, 2026-09-23).
        if record.get("retry") == RETRY_NEVER:
            gcmd.respond_raw("!! openace: %s. This cannot be retried; cancel the print." % record["reason"])
            return False
        heat_replay = self.heater.is_heat_command(record["macro"])
        if record.get("replayed") and record.get("refresh_done") and not heat_replay:
            return True  # a failed handoff does not owe another purge or coordinate refresh
        # Heat/wait is repeatable readiness, not once-only extrusion evidence.
        # A correction after completed heat may have changed the target again.
        if record["macro"] not in self._protected_macros() or heat_replay:
            # A plain consumed file command has a different completion contract from an entire
            # startup macro. Returning from its handler does not clear a macro boundary record.
            # T commands provide an explicit outcome; native heat/wait commands fail by raising.
            name = record["macro"]
            is_tool = re.fullmatch(r"T[0-9]+", name) is not None
            if not is_tool and not heat_replay and name != "OPENACE_CHECKPOINT":
                if record.get("tool") is not None:
                    # Any other way the file asked for a tool (OPENACE_SELECT TOOL=n, a vendor load
                    # macro): what RESUME redoes is that tool's selection, as the guard boundary
                    # already records it.
                    name, is_tool = "T%d" % int(record["tool"]), True
                    if captured is not None:
                        captured.required_tool = int(record["tool"])
                        captured.required_derived = False
                else:
                    # Not a filament change openACE can redo, and nothing to select. Refusing here
                    # answered every RESUME with the same line for ever; say it once and let the
                    # print continue with the next line of the file (the tool the print needs is
                    # still checked, and re-selected if necessary, before the printer resumes).
                    gcmd.respond_info("openace: %s from the print file did not run before the pause and "
                                      "openACE cannot run it again; the print continues with the next "
                                      "line of the file" % name)
                    self._interrupted_start = None
                    return True
            if record.get("replayed") and not heat_replay:
                return True
            sequence = self._fault_sequence
            replay_targets = {}
            self._interrupted_start = None  # a repeated refusal must be able to record new work
            try:
                if is_tool:
                    ok = self._select(gcmd, int(name[1:]), stream=True)
                else:
                    wait_intent = captured.print_intent if name == "TEMPERATURE_WAIT" and captured is not None else None
                    if name == "TEMPERATURE_WAIT" and wait_intent is None:
                        raise ValueError("original temperature-wait intent is unavailable; the print stays paused")
                    with self.heater.collect_replay_targets(wait_intent=wait_intent) as replay_targets:
                        self.gcode.run_script_from_command("%s %s" % (name, record["raw"]))
                    ok = self._pending_fault is None and self._interrupted_start is None
            except Exception as exc:
                if owns_replay() and self._interrupted_start is None:
                    self._interrupted_start = record
                if self.printer.is_shutdown() or isinstance(exc, self.printer.command_error):
                    raise
                gcmd.respond_raw("!! openace: %s replay failed: %s; the print stays paused" % (name, exc))
                return False
            if not owns_replay():
                return False
            if not ok or self._fault_sequence != sequence:
                if self._interrupted_start is None:
                    self._interrupted_start = record
                return False
            if captured is not None and captured.print_intent is not None and replay_targets:
                captured.print_intent["heaters"].update(replay_targets)
                for extruder in replay_targets:
                    captured.print_intent.get("selection_heaters", {}).pop(extruder, None)
            self._interrupted_start = dict(record, replayed=True, refresh_done=True)
            return True
        if not getattr(self.adapter, "START_MACRO_RESTARTABLE", False):
            gcmd.respond_raw("!! openace: %s was interrupted at T%s (%s) and cannot be repeated on this "
                             "printer; cancel and restart the print" % (record["macro"], record["tool"], record["reason"]))
            return False
        if not record.get("replayed"):
            gcmd.respond_info("openace: re-running %s %s after the interrupted start-up" % (record["macro"], record["raw"]))
            try:
                # The macro's owner decides what a re-run may skip (homing, a mesh still loaded):
                # openACE only says that this is one (docs/design/2026-11-28-no-lost-prints.md).
                params = str(record["raw"]).split(";", 1)[0].rstrip()   # a file line may end in a comment
                if "OPENACE_REPLAY=" not in params.upper():
                    params = (params + " OPENACE_REPLAY=1").strip()
                self.gcode.run_script_from_command("%s %s" % (record["macro"], params))
            except Exception as exc:
                if self.printer.is_shutdown() or isinstance(exc, self.printer.command_error):
                    raise
                gcmd.respond_raw("!! openace: %s failed while being re-run: %s; the print stays paused" % (record["macro"], exc))
                return False
            if not owns_replay():
                return False
            if self._interrupted_start is not None:          # the replay was interrupted again; it re-paused
                return False
            if captured is not None:
                # The completed START establishes its actual tool, including a target-side
                # default not supplied in the file. Bind it before the yielding state refresh.
                # A refresh-only retry must keep this intent despite later repair selections.
                captured.required_tool = self._resume_tool()
                captured.required_derived = False
        else:
            self._interrupted_start = None                   # only the state refresh is still owed
        after = getattr(self.printer_actions, "after_start_replay", None)
        if after is not None:
            try:
                after()
                if not owns_replay():
                    return False
                capture = getattr(self.printer_actions, "capture_resume_state", None)
                saved = capture() if capture is not None else None
                if not owns_replay():
                    return False
                if captured is not None and saved is not None:
                    # The declared successful START replay is the one permitted
                    # replacement of original pause coordinates. Recovery is not.
                    captured.resume_states = saved
                    captured.print_intent = self.printer_actions.capture_print_intent()
                    captured.interruption_state_error = None
                    captured.resume_state_error = None
            except Exception as exc:
                # The start-up completed but the resume state is stale: keep the record so this RESUME
                # does not continue and the next one retries the refresh (the replay itself is done).
                if owns_replay():
                    self._interrupted_start = dict(record, replayed=True)
                if self.printer.is_shutdown() or isinstance(exc, self.printer.command_error):
                    raise
                gcmd.respond_raw("!! openace: could not refresh the resume state after %s: %s; the print stays paused"
                                 % (record["macro"], exc))
                return False
        if not owns_replay():
            return False
        self._interrupted_start = dict(record, replayed=True, refresh_done=True)
        return True

    # ----------------------------------------------------------------- RB-14 start-up hold
    # docs/design/2026-12-02-startup-swap-hold.md. A filament failure inside a hold-policy start
    # macro holds in place: the print shows paused, nothing moves, the steppers stay locked, and
    # Resume runs the same attempt again so the macro continues from where it was.
    HOLD_TICK_S = 0.25
    HOLD_QUICK_STOP_IDLE_S = 5.0       # R2-1: wait this long for idle_timeout to leave Printing
    HOLD_QUICK_STOP_CAP_S = 30.0       # R2-4: then heaters off, and keep waiting for the line
    HOLD_BACKSTOP_S = 30.0             # path B backstop: heaters off if nothing turned them off
    HOLD_HEAT_BAND_C = 2.0
    TERMINAL_PRINT_STATES = ("cancelled", "error", "complete", "standby")

    def _hold_policy(self, macro):
        policy = getattr(self.adapter, "START_MACRO_FAULT_POLICY", None) or {}
        return str(policy.get(str(macro).upper(), "") or "").lower()

    def _hold_eligible(self, exc):
        """May this interruption be held in place instead of unwinding the start macro?"""
        if isinstance(exc, self.HoldStoodDown) or getattr(exc, "hold_release", None) or self._hold_lend:
            return False
        if not isinstance(getattr(exc, "fault", None), OpenACEFault) or getattr(exc, "scope_retired", False):
            return False
        if self._hold is not None:
            return True                       # a retry inside a hold: the hold decides what follows
        if not self.job_active or self.printer.is_shutdown() or getattr(self.printer, "quick_stop_flag", False):
            return False
        boundary = self._start_boundary
        if boundary is None or boundary.get("kind") != "start" or boundary.get("outer") is not None:
            return False
        if self._hold_policy(boundary.get("name")) != "hold" or not self._cmd_from_sd():
            return False
        if self._macros_in_script() - (self._protected_macros() | self._guarded_macros):
            return False                      # an unprotected macro would continue after a return
        return True

    def _hold_outside_stop(self):
        """Path C evidence: the print was stopped by something that did not go through the hold."""
        return self._print_terminal() or bool(getattr(self.printer, "quick_stop_flag", False))

    def _hold_abandon(self):
        """An exception other than a hold release is leaving the held command. Drop the hold so no
        wrapper, suspension hook or later failure acts on it; the exception keeps today's meaning."""
        hold = self._hold
        self._hold = None
        self._hold_unwinding = False
        if hold is not None:
            hold.end()
            # The hold's display and the native suspension go as one unit, as on every other exit;
            # the print no longer reads paused because of a hold that no longer exists.
            try:
                self._hold_clear_flags(printing=True)
            except Exception:
                logging.exception("openace: clearing the start-up hold's pause flags failed")
            self._hold_finish_own_op(hold, "failed", "start-up hold ended by an error")
            logging.warning("openace: start-up hold abandoned by an error")
        self.state_revision += 1

    def _print_terminal(self):
        try:
            if self.lifecycle._print_state() in self.TERMINAL_PRINT_STATES:
                return True
        except Exception:
            pass
        vsd = self.printer.lookup_object("virtual_sdcard", None)
        return vsd is not None and hasattr(vsd, "current_file") and vsd.current_file is None

    def _hold_pump(self):
        bridge = getattr(self, "bridge", None)
        if bridge is not None:
            bridge.pump()
        else:
            self.reactor.pause(self.reactor.monotonic() + self.HOLD_TICK_S)

    def _hold_status(self, eventtime=None):
        """Status must always be JSON and must never raise (a bad value shuts Klipper down)."""
        try:
            hold = self._hold
            if hold is None:
                return None
            return hold.status(self.reactor.monotonic() if eventtime is None else eventtime)
        except Exception:
            logging.exception("openace: start-up hold status unavailable")
            return None

    def _hold_labels(self, destination):
        if destination is None:
            return None, None
        head = self._say(destination.head)
        source = None if destination.is_direct else self._slot_label(destination)
        return head, source

    def _hold_show_paused(self):
        pr = self.printer.lookup_object("pause_resume", None)
        if pr is not None:
            pr.is_paused = True
        ps = self.printer.lookup_object("print_stats", None)
        if ps is not None and hasattr(ps, "note_pause"):
            ps.note_pause()

    def _hold_clear_flags(self, printing):
        """R2-3: the native suspension is one unit. Clear all of it plus is_paused, and cancel the
        ticket. A fault still pending is consumed by the retry's first checkpoint."""
        pr = self.printer.lookup_object("pause_resume", None)
        if pr is not None:
            pr.is_paused = False
            pr.pause_command_sent = False
            if hasattr(pr, "sd_paused"):
                pr.sd_paused = False
        vsd = self.printer.lookup_object("virtual_sdcard", None)
        if vsd is not None and hasattr(vsd, "must_pause_work"):
            vsd.must_pause_work = False
        self.native_suspension.cancel()
        if printing:
            ps = self.printer.lookup_object("print_stats", None)
            if ps is not None and hasattr(ps, "note_start") and self.lifecycle._print_state() == "paused":
                ps.note_start()

    def _hold_mark_progress(self, held):
        if self.progress.running():
            self.progress.operation["held"] = bool(held)

    def _hold_in_place(self, gcmd, exc, tool=None, destination=None):
        """Hold until Resume (returns: the caller runs the attempt again) or a stop (raises)."""
        from openace.binding.hold import RESUME, StartHold
        hold = self._hold
        now = self.reactor.monotonic()
        if hold is not None and (hold.stand_down or self._hold_outside_stop()):
            self._hold_stand_down(gcmd)
        if hold is not None and hold.stopping():
            self._hold_exit(gcmd, exc)
        if hold is None:
            self._hold_install_wrappers()
            own_op = not self.progress.running()
            if own_op:
                # A heat/wait hold: no selection operation is open, so the hold opens its own.
                self.progress.begin("hold", tool=tool, head=getattr(destination, "head", None),
                                    source=source_key(destination) if destination is not None else None)
            head, source = self._hold_labels(destination)
            boundary = self._start_boundary or {}
            # Read when the hold starts: SET_IDLE_TIMEOUT can change it at runtime.
            nozzle_timeout = self._hold_nozzle_timeout()
            logging.info("openace: start-up hold: nozzle heaters go off after %.0f s; the bed stays hot",
                         nozzle_timeout)
            hold = StartHold(self.progress.operation["id"], now, boundary.get("name") or "START_PRINT",
                             tool, head, source, self._say(str(exc)), nozzle_timeout)
            hold.own_op = own_op
            self._hold = hold
        else:
            hold.rehold(self._say(str(exc)), now)
        hold.exc = exc
        self._hold_mark_progress(True)
        self._hold_show_paused()
        if getattr(exc, "stage", None) == "stopped":
            # A person's Pause (UX-07) or Stop of the running change: not a fault (spec 3.3).
            gcmd.respond_info("openace: paused during a filament change at start-up. Press Resume to finish "
                              "the change and continue.")
        else:
            gcmd.respond_raw("!! %s. Print paused at start-up: the printer stays homed and the bed stays "
                             "hot. Fix the cause and press Resume to try again." % self._say(str(exc)))
        self.state_revision += 1
        while True:
            self._hold_pump()
            if self.printer.is_shutdown():
                self._hold_end()
                raise self.printer.command_error("openace: Klipper shut down during the start-up hold")
            if hold.lending:
                continue                       # N2: a release is acted on once the lent command returns
            if hold.stand_down or self._print_terminal() or getattr(self.printer, "quick_stop_flag", False):
                self._hold_stand_down(gcmd)
            if hold.stopping():
                self._hold_exit(gcmd, exc)
            if hold.release == RESUME:
                if self._hold_resume(gcmd):
                    return
                continue
            if hold.nozzle_due(self.reactor.monotonic()):
                self._hold_nozzles_off()

    def _hold_after_retry(self, gcmd, ok, tool=None, destination=None):
        """The attempt ran again and returned. A stop requested during it wins (S5); an outside stop
        stands the hold down; a fault reported during it (one that only asked for a suspension, such
        as a feed-assist fault) holds again. True when the caller must run the attempt again."""
        hold = self._hold
        if hold.stand_down or self._hold_outside_stop():
            self._hold_stand_down(gcmd)
        if hold.stopping():
            self._hold_exit(gcmd, hold.exc)
        if ok and hold.retry_faults:
            reason = hold.retry_faults[-1]
            hold.retry_faults = []
            fault = OpenACEFault(SELECTION_FAILED, reason, retry=RETRY_AFTER_RECOVERY)
            fault.tool = tool
            exc = self.SelectionInterrupted(self._say("openace: %s" % reason))
            exc.fault, exc.tool, exc.stage, exc.detail = fault, tool, "assist", reason
            self._hold_in_place(gcmd, exc, tool=tool, destination=destination)
            return True
        if ok:
            if self.error_scope == "filament":
                self.last_error = None
            self.resume_transaction.clear()     # the deferred formal PAUSE sees it is not its record
            self.retire_warnings()
            gcmd.respond_info("openace: start-up continues")
        self._hold_mark_progress(False)
        self._hold_end()
        return False

    def _hold_end(self):
        hold = self._hold
        self._hold = None
        if hold is not None:
            hold.end()
            self._hold_finish_own_op(hold, "complete")
        self.state_revision += 1

    def _hold_finish_own_op(self, hold, result, message=""):
        if getattr(hold, "own_op", False) and self.progress.running() \
                and self.progress.operation.get("id") == hold.op_id:
            self.progress.finish(result, message)

    def run_holdable(self, gcmd, run):
        """Run an openACE heat/wait unit; inside a held start macro, hold on a filament failure
        and run the unit again on Resume (spec 3.2 row 2)."""
        while True:
            try:
                result = run()
            except self.SelectionInterrupted as exc:
                if not self._hold_eligible(exc):
                    if self._hold is not None and getattr(self._hold, "own_op", False) \
                            and getattr(exc, "hold_release", None) is None \
                            and not isinstance(exc, self.HoldStoodDown):
                        self._hold_abandon()
                    raise
                tool = getattr(exc, "tool", None)
                if tool is None:
                    tool = self._resume_tool()
                destination = None
                if tool is not None:
                    try:
                        destination = resolve(int(tool), self._job_map, self.store.default_map)
                    except Exception:
                        destination = None
                self._hold_in_place(gcmd, exc, tool=tool, destination=destination)
                continue
            except Exception:
                if self._hold is not None and getattr(self._hold, "own_op", False):
                    self._hold_abandon()
                raise
            hold = self._hold
            if hold is not None and getattr(hold, "own_op", False):
                if self._hold_after_retry(gcmd, True, hold.tool, None):
                    continue
            return result

    def _hold_exit(self, gcmd, exc):
        """Path A (cancel) or B (stop): hand the original interruption to the start boundary."""
        hold = self._hold
        hold.begin_stop()
        exc.hold_release = hold.release
        self._hold_clear_flags(printing=False)
        self._hold_unwinding = True
        self._hold_finish_own_op(hold, "stopped", "stopped at start-up")
        self._hold = None
        hold.end()
        self.state_revision += 1
        raise exc

    def _hold_stand_down(self, gcmd):
        """Path C: stopped from outside. No G-code at all; heaters off through the heater API."""
        hold = self._hold
        hold.begin_stop()
        self._hold_heaters_off(include_bed=True)
        self._hold_clear_flags(printing=False)
        if self.operation:
            self.abort_operation("the print was stopped")
        self._hold_finish_own_op(hold, "stopped", "the print was stopped")
        self._hold = None
        hold.end()
        self.state_revision += 1
        exc = self.HoldStoodDown("openace: the print was stopped during the start-up hold")
        exc.fault = getattr(hold.exc, "fault", None)
        exc.tool = getattr(hold.exc, "tool", None)
        raise exc

    def _hold_request(self, action, op_id=None, reason=None):
        """A release from any entry. A stop while the attempt is running stops that operation."""
        hold = self._hold
        if hold is None:
            return False, "nothing is held"
        ok, why = hold.request(action, op_id)
        if ok and action in ("cancel", "stop") and hold.state == "retrying" and self.operation:
            self.abort_operation(reason or "stopped at start-up")
        if ok:
            self.state_revision += 1
        return ok, why

    def _hold_resume(self, gcmd):
        """Recovery, heat, flags, then the retry. False (still holding) when it cannot go on."""
        hold = self._hold
        hold.begin_resume()
        self.state_revision += 1
        try:
            ready = self._hold_recover(gcmd) and not hold.stopping() and self._hold_heat_back(gcmd)
        except Exception as exc:
            # Review blocker 1: an error here must not end the print. Only a shutdown propagates;
            # anything else is reported and the start-up stays held for the next press.
            if self.printer.is_shutdown():
                raise
            logging.exception("openace: start-up hold recovery failed")
            gcmd.respond_raw(self._resume_words("!! openace: recovery failed: %s; still paused at start-up" % exc))
            ready = False
        if hold.stopping() or hold.stand_down or self._hold_outside_stop():
            return False                         # the loop leaves through the stop path
        if not ready:
            hold.state, hold.release = "holding", None
            self.state_revision += 1
            return False
        self._hold_clear_flags(printing=True)
        hold.begin_retry()
        self._hold_mark_progress(False)
        self._hold_watch_retry(hold)
        self.state_revision += 1
        return True

    def _hold_watch_retry(self, hold):
        """Path C while the retry moves: an outside stop stops the running operation at once, so no
        motion continues after it; the hold then stands down when the attempt returns."""
        def watch(eventtime):
            if self._hold is not hold or hold.state != "retrying":
                return self.reactor.NEVER
            try:
                if self._hold_outside_stop():
                    hold.stand_down = True
                    if self.operation:
                        self.abort_operation("the print was stopped")
                    return self.reactor.NEVER
            except Exception:
                logging.exception("openace: start-up retry watch failed")
                return self.reactor.NEVER
            return eventtime + self.HOLD_TICK_S
        self.reactor.register_timer(watch, self.reactor.monotonic() + self.HOLD_TICK_S)

    def _hold_recover(self, gcmd):
        """The filament half of `_prepare_resume`: units back, obligations and the head settled, and
        the faults this recovery resolved settled too (R2-7), so one Resume press is enough."""
        coordinator = self.coordinator
        if coordinator is None or self.routing is None:
            return True
        hold = self._hold
        captured_fault = self._pending_fault
        fault_sequence = self._fault_sequence
        generation = self._job_generation
        captured_record = self.resume_transaction.pending
        dependent = self._resume_units()
        unavailable = sorted(uid for uid in dependent if uid not in self.units or self.units[uid].driver is None)
        if unavailable:
            gcmd.respond_raw(self._resume_words("!! openace: required unit %s has no current driver; restore "
                                                "its connection, then press Resume" % ", ".join(unavailable)))
            return False
        deadline = self.reactor.monotonic() + self.runtime.REOPEN_DEADLINE_S
        while any(getattr(rt, "_auto_reopen_pending", False) for uid, rt in self.units.items()
                  if uid in dependent) and self.reactor.monotonic() < deadline:
            self._hold_pump()
            if hold.stopping() or self.printer.is_shutdown() or self._hold_outside_stop():
                return False
        down = [uid for uid, rt in sorted(self.units.items())
                if uid in dependent and rt.driver is not None and not rt.driver.snapshot().connected]
        for uid in down:
            self._reconnect_units(gcmd, uid)
            if hold.stopping():
                return False
        still = [uid for uid in down if not self.units[uid].driver.snapshot().connected]
        if still:
            gcmd.respond_raw(self._resume_words("!! openace: unit %s is still disconnected; check its USB "
                                                "cable and press Resume again" % ", ".join(still)))
            return False
        self.routing.refresh()
        destination = None
        if hold.tool is not None:
            destination = resolve(int(hold.tool), self._job_map, self.store.default_map)
        report = coordinator.recover(destination.head if destination is not None else None)
        self._report_recovery(gcmd, report.applied)
        if not report.ok:
            gcmd.respond_raw(self._resume_words("!! openace: recovery incomplete; still paused at start-up: %s"
                                                % "; ".join(report.waiting)))
            return False
        if (self._job_generation != generation or self._fault_sequence != fault_sequence
                or not self.job_active or self.resume_transaction.pending is not captured_record):
            # A fault merged or escalated while recovery yielded: this recovery did not cover it.
            gcmd.respond_raw("!! openace: a new fault arrived during recovery; still paused at start-up. "
                             "Press Resume again.")
            return False
        record = self.resume_transaction.pending
        if record is not None:
            nonretryable = [entry for entry in record.faults
                            if not entry.resolved and entry.retry == RETRY_NEVER]
            if nonretryable:
                gcmd.respond_raw(self._resume_words("!! openace: %s. No automatic retry is permitted"
                                                    % nonretryable[0].reason))
                return False
        if captured_fault is not None and self._pending_fault is captured_fault:
            if captured_fault["fault"].retry == RETRY_NEVER:
                gcmd.respond_raw(self._resume_words("!! openace: %s. No automatic retry is permitted"
                                                    % captured_fault["fault"].describe()))
                return False
            self._pending_fault = None
        self.resume_transaction.acknowledge(self._fault_sequence)
        if getattr(coordinator, "paused", None):
            coordinator.resume()                 # the retry is ours now
        return True

    # ---- heat (owner 2026-12-02: the bed stays hot for the whole hold; nozzles follow idle_timeout)
    def _hold_nozzle_timeout(self):
        idle = self.printer.lookup_object("idle_timeout", None)
        try:
            value = float(getattr(idle, "idle_timeout", None))
            if math.isfinite(value) and value > 0:
                return value
        except (TypeError, ValueError):
            pass
        return float(getattr(self.adapter, "HOLD_NOZZLE_TIMEOUT_FALLBACK_S", 600.0))

    def _hold_extruders(self):
        names = []
        for head in sorted(self.store.topology.heads.values(), key=lambda h: h.id):
            if head.extruder and head.extruder not in names:
                names.append(head.extruder)
        return names

    def _hold_heater(self, name):
        try:
            obj = self.printer.lookup_object(name, None)
            if obj is not None and hasattr(obj, "get_heater"):
                return obj.get_heater()
            heaters = self.printer.lookup_object("heaters", None)
            return heaters.lookup_heater(name) if heaters is not None else None
        except Exception:
            return None

    def _hold_set_target(self, name, target):
        heater = self._hold_heater(name)
        heaters = self.printer.lookup_object("heaters", None)
        if heater is None or heaters is None:
            return False
        heaters.set_temperature(heater, float(target), False)
        return True

    def _hold_heater_status(self, name):
        heater = self._hold_heater(name)
        if heater is None:
            return None
        return heater.get_status(self.reactor.monotonic())

    def _hold_nozzles_off(self):
        lowered = {}
        for name in self._hold_extruders():
            status = self._hold_heater_status(name)
            if status is None:
                continue
            lowered[name] = float(status.get("target") or 0.0)
            if lowered[name] > 0:
                try:
                    self._hold_heater_off(name)
                except Exception:
                    logging.exception("openace: start-up hold could not turn %s off", name)
        self._hold.note_nozzles_off(self.reactor.monotonic(), lowered)
        self.gcode.respond_info("openace: still paused at start-up; nozzle heaters turned off after %.0f s "
                                "(the bed stays hot). Resume heats them back first." % self._hold.nozzle_timeout)
        self.state_revision += 1

    def _hold_heat_back(self, gcmd):
        hold = self._hold
        current = {}
        for name in hold.lowered:
            status = self._hold_heater_status(name)
            current[name] = float((status or {}).get("target") or 0.0)
        plan = hold.restore_plan(current)
        if not plan:
            hold.heat_restored()
            return True
        gcmd.respond_info(self._say("openace: heating %s back before trying again" % ", ".join(sorted(plan))))
        for name, target in plan.items():
            self._hold_set_target(name, target)
        while True:
            if self.printer.is_shutdown() or hold.stopping() or self._hold_outside_stop():
                return False
            done = True
            for name, target in plan.items():
                status = self._hold_heater_status(name) or {}
                if abs(float(status.get("temperature") or 0.0) - target) > self.HOLD_HEAT_BAND_C:
                    done = False
            if done:
                hold.heat_restored()
                return True
            self._hold_pump()

    def _hold_heater_off(self, name):
        """Turn one heater off with `heater.set_temp(0.)`, as Klipper's TURN_OFF_HEATERS does: safe
        from a reactor timer, unlike `set_temperature`, which registers a toolhead lookahead callback
        that can flush outside the G-code mutex holder (review 6)."""
        heater = self._hold_heater(name)
        if heater is None:
            return False
        heater.set_temp(0.0)
        return True

    def _hold_heaters_off(self, include_bed=False):
        names = list(self._hold_extruders())
        if include_bed:
            names.append("heater_bed")
        for name in names:
            try:
                status = self._hold_heater_status(name)
                if status is not None and float(status.get("target") or 0.0) > 0:
                    self._hold_heater_off(name)
            except Exception:
                logging.exception("openace: could not turn %s off after a start-up stop", name)

    # ---- the start macro's exit checkpoint (a latched fault after the macro finished)
    def _exit_checkpoint_after_hold_macro(self, gcmd, name):
        """The macro has finished, so nothing in it remains to run or hold. A fault latched in its
        last instants is the ordinary between-lines case: the checkpoint pauses and records the
        print's tool, so Resume re-selects it and the file continues. Recording the macro itself
        would make Resume re-run it whole (homing, meshing): the thing RB-14 removes."""
        if self._pending_fault is None or not self._cmd_from_sd():
            return self._checkpoint(gcmd)
        tool = self._resume_tool()
        if tool is None:
            return self._checkpoint(gcmd)
        line = "T%d" % int(tool)
        return self._checkpoint(self.gcode.create_gcode_command(line, line, {}))

    def _native_pause_only(self, gcmd):
        """Path B: Klipper's own pause (suspend the reader, save PAUSE_STATE), no vendor park."""
        pr = self.printer.lookup_object("pause_resume", None)
        if pr is None:
            return self.lifecycle._print_state() == "paused"
        try:
            pr.cmd_PAUSE(gcmd)
        except Exception as exc:
            logging.warning("openace: native pause after a start-up stop raised: %s", exc)
            if self.printer_actions.is_safety_exception(exc):
                raise
        return bool(getattr(pr, "is_paused", False))

    # ---- release entries
    def _webhook_hold(self, web_request):
        """`openace/hold {"id", "action": "resume"|"cancel"|"run"}`. Runs on the reactor; never raises."""
        try:
            hold = self._hold
            action = (web_request.get_str("action", "") or "").lower()
            op_id = web_request.get_str("id", None)
            if hold is None:
                web_request.send({"accepted": False, "reason": "nothing is held at start-up"})
                return
            if not op_id:
                web_request.send({"accepted": False, "reason": "id is required: the held operation's id"})
                return
            if action == "run":
                web_request.send(self._hold_lend_command(hold, op_id, web_request.get_str("command", ""),
                                                         web_request.get("params", None) or {}))
                return
            if action not in ("resume", "cancel"):
                web_request.send({"accepted": False, "reason": "action must be resume, cancel or run"})
                return
            ok, why = self._hold_request(action, op_id)
            web_request.send({"accepted": bool(ok), "reason": why})
        except Exception as exc:
            logging.exception("openace: openace/hold failed")
            try:
                web_request.send({"accepted": False, "reason": "%s: %s" % (type(exc).__name__, exc)})
            except Exception:
                pass

    def _hold_lend_command(self, hold, op_id, command, params):
        """Run one allowlisted command for a person while held (section 3.8). It runs while the hold
        owns the G-code line; openACE's own from-file view and the start boundary are masked."""
        from openace.binding.hold import HOLDING, lend_line
        if op_id is not None and op_id != hold.op_id:
            return {"accepted": False, "reason": "hold %s is not the one held" % op_id}
        if hold.state != HOLDING or hold.lending or hold.release is not None:
            return {"accepted": False, "reason": "the start-up hold is busy; try again"}
        if getattr(self.printer, "quick_stop_flag", False):
            return {"accepted": False, "reason": "the printer is stopping"}
        try:
            line = lend_line(command, params)
        except ValueError as exc:
            return {"accepted": False, "reason": str(exc)}
        saved = self._start_boundary
        hold.lending = True
        self._hold_lend = True
        self._start_boundary = None
        try:
            self.gcode.run_script_from_command(line)
            return {"accepted": True, "reason": ""}
        except self.printer.command_error as exc:
            return {"accepted": True, "reason": "", "error": str(exc)}
        finally:
            self._start_boundary = saved
            self._hold_lend = False
            hold.lending = False

    def _hold_install_wrappers(self):
        """Wrap the endpoints a front end's Resume, Pause and Stop arrive through (section 3.5). They
        fall through to the original whenever nothing is held, and on any openACE error (S4)."""
        webhooks = self.printer.lookup_object("webhooks", None)
        table = getattr(webhooks, "_endpoints", None)
        if not isinstance(table, dict):
            if not getattr(self, "_hold_wrap_warned", False):
                self._hold_wrap_warned = True
                logging.warning("openace: webhooks endpoint table unavailable; start-up hold releases only "
                                "through openace/hold and openace/abort")
            return
        for path, decide in (("pause_resume/resume", self._hold_decide_resume),
                             ("pause_resume/pause", self._hold_decide_pause),
                             ("pause_resume/cancel", self._hold_decide_cancel),
                             ("gcode/script", self._hold_decide_script),
                             ("quick_stop", self._hold_decide_quick_stop)):
            original = table.get(path)
            if original is None or getattr(original, "_openace_hold", False):
                continue
            table[path] = self._hold_wrapper(path, original, decide)

    def _hold_wrapper(self, path, original, decide):
        def handler(web_request):
            try:
                handled = decide(web_request, original)
            except Exception:
                logging.exception("openace: start-up hold check on %s failed; passing it through", path)
                handled = False
            if handled:
                return None
            return original(web_request)
        handler._openace_hold = True
        handler._openace_original = original
        return handler

    def _hold_decide_resume(self, web_request, original):
        if self._hold is None:
            return False
        self._hold_request("resume")
        return True

    def _hold_decide_pause(self, web_request, original):
        hold = self._hold
        if hold is None:
            return False
        if hold.state == "retrying":
            self.stop_operation(hold.op_id, "paused from a front end", "pause")
            return True
        self.gcode.respond_info("openace: already paused (held at start-up)")
        return True

    def _hold_decide_cancel(self, web_request, original):
        if self._hold is None:
            return False
        self._hold_request("cancel", reason="cancelled at start-up")
        return False                           # CANCEL_PRINT still queues and runs after the boundary

    def _hold_resume_commands(self):
        """A screen's own resume commands: any the user listed (`hold_resume_commands:`), then every
        macro a screen marked with `variable_openace_hold_resume: True`, collected at ready (REL-02).
        Like the screen's RESUME macro they assume a PAUSE ran, so during a hold they release it
        instead of running (spec W11)."""
        config = getattr(self, "config", None)
        listed = tuple(getattr(config, "hold_resume_commands", ()) or ())
        marked = tuple(n for n in getattr(self, "_marked_hold_resume", ()) if n not in listed)
        return listed + marked

    def _hold_decide_script(self, web_request, original):
        if self._hold is None:
            return False
        from openace.binding.hold import CANCEL, RESUME, script_release
        kind = script_release(web_request.get_str("script", ""), self._hold_resume_commands())
        if kind == RESUME:
            self._hold_request("resume")
            return True
        if kind == CANCEL:
            self._hold_request("cancel", reason="cancelled at start-up")
        return False

    def _hold_decide_quick_stop(self, web_request, original):
        """Path B (R2-1, R2-4): release as a stop, and call the stock quick stop only once the line
        is free and idle_timeout has left Printing, so its flag does not drop the cancel macro."""
        if self._hold is None and not self._hold_unwinding:
            return False
        if self._hold is not None:
            self._hold_request("stop", reason="stopped from the screen")
        start = self.reactor.monotonic()
        state = {"capped": False, "free_at": None}

        def fire(eventtime):
            try:
                mutex = getattr(self.gcode, "get_mutex", None)
                busy = (self._hold is not None or self._hold_unwinding
                        or (mutex is not None and mutex().test()))
                if busy:
                    state["free_at"] = None            # the line was taken again: wait afresh (review 11)
                    if not state["capped"] and eventtime - start >= self.HOLD_QUICK_STOP_CAP_S:
                        state["capped"] = True
                        self._hold_heaters_off(include_bed=True)
                        hold = self._hold
                        if hold is not None and hold.state != "retrying":
                            hold.stand_down = True
                    return eventtime + 0.1
                if state["free_at"] is None:
                    state["free_at"] = eventtime
                idle = self.printer.lookup_object("idle_timeout", None)
                if (idle is not None and idle.get_status(eventtime).get("state") == "Printing"
                        and eventtime - state["free_at"] < self.HOLD_QUICK_STOP_IDLE_S):
                    return eventtime + 0.1
                original(web_request)
                self.reactor.register_timer(self._hold_backstop, eventtime + self.HOLD_BACKSTOP_S)
            except Exception:
                logging.exception("openace: deferred quick stop failed")
            return self.reactor.NEVER
        self.reactor.register_timer(fire, self.reactor.monotonic())
        return True

    def _hold_backstop(self, eventtime):
        try:
            if self._print_terminal():
                self._hold_heaters_off(include_bed=True)
        except Exception:
            logging.exception("openace: start-up stop heater backstop failed")
        return self.reactor.NEVER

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
            webhooks.register_endpoint("openace/hold", self._webhook_hold)
        except Exception as e:
            self.abort_endpoint = None
            logging.warning("openace: could not register the abort endpoint: %s", e)
            return
        self.abort_endpoint = "openace/abort"

    def _webhook_abort(self, web_request):
        """Runs on the reactor, holds no G-code mutex. Sets the flag the operation checks (R28)."""
        reason = web_request.get_str("reason", None) or "abort requested through openace/abort"
        op_id = web_request.get_str("id", None)
        try:
            hold = self._hold
            if hold is not None and (op_id is None or op_id == hold.op_id):
                # RB-14: a print Pause is a no-op while held (releasing as cancel would replay and
                # re-home); any other abort is a cancel of the hold (path A).
                if web_request.get_str("intent", None) == "pause":
                    if hold.state == "retrying":
                        # The retry is moving and the print reads printing: a Pause stops it with
                        # the pause wording, and the hold holds again (review 3).
                        answer = self.stop_operation(hold.op_id, reason, "pause")
                        web_request.send({"aborting": answer["accepted"], "reason": answer["reason"] or reason,
                                          "deferred": bool(answer.get("deferred", False))})
                        return
                    web_request.send({"aborting": False, "reason": "already paused at start-up",
                                      "deferred": False})
                    return
                ok, why = self._hold_request("cancel", op_id, reason)
                web_request.send({"aborting": bool(ok), "reason": why or reason, "deferred": False})
                return
        except Exception:
            logging.exception("openace: start-up hold abort handling failed; ordinary abort follows")
        if op_id is not None:
            answer = self.stop_operation(op_id, reason, web_request.get_str("intent", None))
            web_request.send({"aborting": answer["accepted"], "reason": answer["reason"] or reason,
                              "deferred": bool(answer.get("deferred", False))})
            return
        # `finish_unload` (optional): a print's Stop that lets a running pull-back finish first.
        finish_unload = web_request.get("finish_unload", False) in (True, 1, "true", "1")
        requested = self.abort_operation(reason, finish_unload=finish_unload)
        web_request.send({"aborting": bool(requested), "reason": reason,
                          "deferred": bool(requested) and self.stop_deferred()})

    def _slot_label(self, destination):
        """A slot as a person reads it: the unit's letter and the 1-based slot number ("A2"). The unit
        is always named, so the text stays unambiguous when a second unit is attached."""
        return slot_label(getattr(self.store, "unit_letters", None), destination.unit, destination.slot)

    def note_spool_spent(self, head, destination):
        """The ACE slot feeding a printing head ran out: say so and keep printing. The pause comes
        when the tail reaches the head's sensor (`_runout_after_pause`)."""
        self.gcode.respond_info(
            "openace: the spool in %s ran out; printing continues on what is left in the tube and "
            "pauses for a new spool when it reaches %s" % (self._slot_label(destination), self._head_label(head)))

    def _assist_fault(self, reason, unit=None):
        """`unit`: the unit the fault is on, when it is one -- its assist is switched off with the
        print's own; a live operation's assist on a healthy unit is left to that operation."""
        if self._background_stopped:
            return
        state = self.lifecycle._print_state()
        if not self.job_active and state in ("printing", "paused"):
            # First observation of an unannounced print is a new scope, not a
            # replacement that should discard THIS fault. This transition is
            # yield-free; do not run the general yielding reconciliation in a
            # unit callback. The explicit map remains required before RESUME.
            self._mark_unestablished(state, detail="filament fault while observing the print")
        # The shared callback also reports selection, internal and unit faults. Preserve its
        # actual origin instead of relabelling every failure as a buffer-assist problem.
        self.last_error = reason
        self.error_scope = "filament"
        already_pausing = state == "paused" or "PAUSE" in self._macros_in_script()
        if self.job_active:
            pause = getattr(self.coordinator, "paused", None)
            if pause:
                record = self.resume_transaction.retain(pause.get("tool"), pause)
            else:
                tool, derived = self._derived_resume_tool()
                record = self.resume_transaction.retain(tool, derived=derived)
            if not already_pausing:
                self._retain_pause_evidence(record)
            self.native_suspension.request(reason)
        else:
            return
        scope = (self._job_generation, self._job_identity(), id(record))
        if getattr(self, "_assist_pause_pending", None) == scope:
            if unit is not None:
                self._assist_pause_units.add(unit)   # the pending pause switches this one off too
            return
        if already_pausing:
            return                        # already paused: the fault is recorded, not re-announced
        self._assist_pause_pending = scope
        self._assist_pause_units = faulted = set([unit]) if unit is not None else set()
        def owns_job():
            return (self.job_active and not self._background_stopped and not self.printer.is_shutdown()
                    and scope[:2] == (self._job_generation, self._job_identity())
                    and self.resume_transaction.pending is record)
        def pause(eventtime):
            if not owns_job():
                if getattr(self, "_assist_pause_pending", None) == scope:
                    self._assist_pause_pending = None
                return self.reactor.NEVER
            # A reactor callback must never wait for a running G-code command. Native suspension
            # above already stops further file dispatch; serialize formal park only once free.
            get_mutex = getattr(self.gcode, "get_mutex", None)
            if get_mutex is None:
                logging.error("openace: G-code mutex API unavailable; native suspension retained, run RESUME")
                self._assist_pause_pending = None
                return self.reactor.NEVER
            rearming = False
            try:
                mutex = get_mutex()
                if mutex.test():
                    rearming = True
                    return eventtime + 0.1
                with mutex:
                    self._reconcile_print_state()
                    if owns_job():
                        self._pause_print_for_fault(reason, owns_job, units=tuple(sorted(faulted)))
            except Exception as exc:
                logging.exception("openace: deferred formal PAUSE failed")
                if self.printer_actions.is_safety_exception(exc):
                    raise  # preserve genuine native safety handling, not a filament classification
                if owns_job():
                    # The reader's native suspension is already requested. Do not raise an ordinary
                    # implementation error out of its reactor callback or retry physical parking.
                    # Retain D4 and uncertain printer motion for serialized RECOVER/RESUME instead.
                    message = "formal PAUSE failed (%s: %s), while handling: %s" % (
                        type(exc).__name__, exc, reason)
                    self._fault_sequence += 1
                    fault = OpenACEFault(INTERNAL_ERROR, message, retry=RETRY_AFTER_RECOVERY)
                    self.resume_transaction.note_fault(fault, None)
                    if record.internal_error_id is None:
                        record.internal_error_id = "job-%d:error-%d" % (record.generation, self._fault_sequence)
                    record.internal_resolved = False
                    self.last_error = message
                    self.error_scope = "filament"
                    if self.coordinator is not None:
                        try:
                            self.coordinator.hold_external_printer_motion(
                                "pause-actor:%d:%d" % (record.generation, self._fault_sequence), message)
                        except Exception as cleanup:
                            logging.exception("openace: retaining deferred-PAUSE motion hold failed")
                            if self.printer_actions.is_safety_exception(cleanup):
                                raise cleanup from exc
                            record.resume_state_error = "deferred-PAUSE hold failed: %s" % cleanup
            finally:
                # Cleared only AFTER the pause handling: a failed assist-off on a
                # disconnected unit inside that handling must not schedule another pause.
                if not rearming and getattr(self, "_assist_pause_pending", None) == scope:
                    self._assist_pause_pending = None
            return self.reactor.NEVER
        def begin(eventtime):
            next_wake = pause(eventtime)
            if next_wake != self.reactor.NEVER:
                self.reactor.register_timer(pause, next_wake)
        self.printer.get_reactor().register_async_callback(begin)

    def pause_print(self, gcmd, origin):
        """Capture an external pause before its native suspend, park or cooling."""
        self._reconcile_print_state()
        # Captured now, while the head still holds what the print is on: a person may empty it while
        # paused, and Resume must still know what to load.
        tool, derived = self._derived_resume_tool()
        record = self.resume_transaction.retain(tool, derived=derived)
        self._retain_pause_evidence(record)
        self.native_suspension.request("pause requested through " + origin)
        paused = self._pause_print_for_fault("pause requested through " + origin, gcmd=gcmd)
        if paused:
            self._runout_after_pause()
        return paused

    def _runout_after_pause(self):
        """A pause with the printing head's sensor clear while openACE has an ACE filament recorded in
        it is a spool that ran out (the printer's own runout switch is what paused). Clear the tail
        and leave the print paused for the operator to replace the spool; RESUME reloads."""
        coordinator = self.coordinator
        if coordinator is None or self.printer_actions is None or getattr(coordinator, "paused", None):
            return
        head = self._active_head()
        if head is None:
            return
        load = self.store.loaded.get(head)
        if load.state != "loaded" or load.destination is None or load.destination.is_direct:
            return
        try:
            if self.printer_actions.read_presence(head) is not False:
                return
        except Exception:
            return
        source = load.destination
        tool = self._print_tool if self._print_tool is not None else self._tool_for_destination(source)
        self.operation = "runout %s" % head
        self.progress.begin("runout", head=head, source=source_key(source), tool=tool)
        try:
            outcome = coordinator.purge_runout_tail(head)
        except Exception as exc:
            logging.exception("openace: runout tail purge raised")
            outcome = None
            self._progress_result(False, exc)
        finally:
            self.operation = None
        detail = "" if outcome is None or outcome.ok else " (%s)" % outcome.reason
        # Owner, 2026-11-27: a replacement already in the slot is loaded and the print continues, with
        # no wait for RESUME. The pause below still stands if that load fails.
        presence = self._publication_presence()
        refilled = outcome is not None and outcome.ok and presence.get(source_key(source)) is True
        # Endless spool (owner, 2026-11-27): the slot is still empty, but another slot on this head
        # holds the same maker, material and colour. The print's map moves to it and the print continues.
        other = None
        if outcome is not None and outcome.ok and not refilled:
            key = same_filament_source(source_key(source), self.store.topology.wiring, self.identity_view(), presence)
            if key:
                unit_id, index = key.split(":")
                other = Destination(head, unit_id, int(index))
                base = self._job_map if self._job_map is not None else JobMap({}, self.store.default_map.assigned())
                self._job_map = base.with_substitution(source, other)
                self.state_revision += 1
        if other is not None:
            # The substitute can be on another unit: name it (review 2026-11-28).
            what = "continuing on %s, which holds the same filament" % self._slot_label(other)
        elif refilled:
            what = "loading the new spool and continuing"
        else:
            what = "replace it, then RESUME"
        reason = "the spool in %s ran out%s; %s" % (self._slot_label(source), detail, what)
        refilled = (refilled or other is not None) and tool is not None   # never continue without knowing what to load
        coordinator.paused = {"tool": tool, "destination": str(other or source), "stage": "runout", "reason": reason,
                              "head": head, "from_tool": tool, "job": getattr(coordinator, "job_key", None)}
        self.last_error = reason
        if self.progress.running():
            self.progress.finish("paused", self._say(reason))
        self.gcode.respond_info("openace: " + reason)
        if refilled:
            scope = (self._job_generation, self._job_identity())
            def resume(eventtime):
                try:
                    if (self.job_active and not self.printer.is_shutdown()
                            and scope == (self._job_generation, self._job_identity())
                            and (getattr(self.coordinator, "paused", None) or {}).get("stage") == "runout"):
                        self._next_select_origin = "runout_auto_load"
                        if self.coordinator is not None:
                            # Not a person's press: it never releases a replaced unit's held stop.
                            self.coordinator.automatic_press = True
                        self.gcode.run_script("RESUME")
                except Exception as exc:        # the print stays paused; the reason is already on screen
                    logging.warning("openace: automatic continuation after the runout did not finish: %s", exc)
                finally:
                    self.__dict__.pop("_next_select_origin", None)
                    if self.coordinator is not None:
                        self.coordinator.automatic_press = False
                return self.reactor.NEVER
            self.reactor.register_timer(resume, self.reactor.monotonic() + 1.0)

    def _pause_print_for_fault(self, reason, owns_job=None, gcmd=None, units=()):
        """An asynchronous filament fault (spool lost, assist error, link lost) pauses the print
        through the same verified path a failed swap uses, with the feed assist
        switched off while nothing pulls; the RESUME wrapper restores it.

        Switched off: the print's own assist (no live operation owns it) and every assist on the
        faulting `units`. Never a live operation's assist on a healthy unit: a person's unload on
        the paused print keeps its pull-back assist (TEST-01)."""
        if owns_job is None:
            scope = (self._job_generation, self._job_identity())
            owns_job = lambda: (self.job_active and not self.printer.is_shutdown()
                               and scope == (self._job_generation, self._job_identity()))
        if not owns_job():
            return
        try:
            if self.coordinator is not None:
                owner_ids = set(self.coordinator.pause_assist_ids())
                for unit in units:
                    owner_ids |= self.coordinator.pause_assist_ids(unit)
                self.coordinator.stop_buffers("print paused: " + reason, owner_ids=owner_ids)
        except Exception as exc:
            logging.warning("openace: assist-off for the pause raised: %s", exc)
            if self.printer_actions.is_safety_exception(exc):
                raise
        # Confirming buffer stops yields. A cancelled or replaced job must not receive
        # the old callback's native pause, vendor park or coordinate capture afterwards.
        if not owns_job():
            return
        if gcmd is None:
            gcmd = self.gcode.create_gcode_command("PAUSE", "PAUSE", {})
        paused = self._verified_pause(gcmd)
        if not paused:
            logging.error("openace: the print could not be paused after: %s", reason)
        return paused

    @property
    def operation(self):
        return self.__dict__.get("_operation")

    @operation.setter
    def operation(self, value):
        """A stop belongs to the operation it stopped (review of a3aa381: the mark outlived a stopped
        jog and worded a later, real unload failure as "The filament change was stopped"). Any
        operation that BEGINS starts without it."""
        if value and not self.__dict__.get("_operation"):
            self.__dict__.pop("_stopped_by_operator", None)
            self.__dict__.pop("_stop_intent", None)
            try:
                self.coordinator.operator_stop = False
            except AttributeError:
                pass
        self.__dict__["_operation"] = value

    def _quiet_requested_stop(self):
        """A requested stop unwinds the macros it interrupted by raising through them, and Klipper
        prints the message of that exception as an error ("!! ...") once per nested macro: four
        "!! openace: stopped" lines for one press (hardware, 2026-11-28). The person asked for the
        stop; it is not an error and the pause line that follows says what happened. Drop exactly
        that message from Klipper's error printing; every other error is printed as before."""
        original = getattr(self.gcode, "_respond_error", None)
        if original is None or getattr(original, "_openace_quiet", False):
            return

        def respond_error(msg, *args, **kwargs):
            if str(msg).strip() == "openace: stopped":
                logging.info("openace: stop unwound a macro")
                return
            return original(msg, *args, **kwargs)
        respond_error._openace_quiet = True
        try:
            self.gcode._respond_error = respond_error
        except Exception:
            logging.exception("openace: could not quiet the stop message")

    def _report_recovery(self, gcmd, lines):
        """What recovery did, as a person reads it: head numbers and slot labels, and none of the
        bookkeeping (released reservations, confirmed stops), which goes to the log."""
        for line in lines:
            if line.startswith(("released reservations of", "confirmed all slots stopped")):
                logging.info("openace: %s", line)
                continue
            gcmd.respond_info("openace: %s" % self._relabel(line))

    def stop_deferred(self):
        """Whether a requested stop is waiting for the running change's tip (UX-07) or pull-back to finish."""
        try:
            return bool(self.coordinator.stop_deferred())
        except AttributeError:
            return False

    def abort_operation(self, reason, finish_unload=False):
        """Stop an in-flight tool change. Every abort path comes here (R3-amended, R28-amended).

        Asks the operation to abort at its next settle AND cancels anything already in flight, so this
        works whether or not an operation is currently waiting.

        `finish_unload` (owner, 2026-11-29): a person's Stop or Pause that lets a filament change
        finish pulling the old filament back before it stops. Only that is held; the coordinator
        decides (`request_stop`), and a second request while one is held stops at once.
        """
        if self.coordinator is None:
            return False
        if self.operation:
            # Every caller is somebody's request (a screen's Stop, CANCEL_PRINT, the abort endpoint
            # with or without an operation id), so the operation that ends because of it was stopped,
            # not failed. Read once by that operation; cleared when the next one starts.
            self._stopped_by_operator = True
            self._stopped_progress = self.progress.operation["id"] if self.progress.running() else None
            try:
                # so the pause it records is worded as a stop (or as a pause, see stop_operation)
                self.coordinator.operator_stop = self.__dict__.get("_stop_intent") or True
            except AttributeError:
                pass
        # Raise the flag and invalidate queued motion; do NOT run the abort here. The operation aborts
        # itself at its next check, which is the only place that knows where it had got to. Aborting on
        # this thread would also clear the flag before the operation ever saw it -- and then the action
        # after the one in flight would run anyway (R37/R38).
        if finish_unload:
            self.coordinator.request_stop(reason, finish_unload=True)
        else:
            self.coordinator.request_abort(reason)
        # A screen says "Stopping after the pull-back" from this; absent unless a stop is held.
        self.progress.stopping(self.stop_deferred())
        if not self.coordinator.has_active_operations():
            self.coordinator.stop_buffers(reason)
        return bool(self.operation) or self.coordinator.has_aborting_operations()

    STOPPED_TEXT = "The filament change was stopped. Press Resume to continue the print."
    PAUSED_IN_CHANGE_TEXT = ("Paused during a filament change. Press Resume to finish the change and "
                             "continue the print.")

    def stop_operation(self, op_id, reason="stopped by the operator", intent=None):
        """Stop the running operation, but only the one the caller means (contract v1: a delayed tap
        must not stop a successor). Does not go through the G-code stream, so it reaches an operation
        that holds the G-code mutex. Returns {"accepted", "reason"}; the outcome arrives as
        `openace_progress.operation.result == "stopped"`."""
        current = self.progress.operation if self.progress.running() else None
        if current is None:
            return {"accepted": False, "reason": "no openACE operation is running"}
        if not op_id or current["id"] != op_id:
            return {"accepted": False, "reason": "operation %s is not the one running" % (op_id or "(none)")}
        self._stop_requested = current["id"]
        # intent "pause": the person pressed Pause while a filament change was running (owner,
        # 2026-11-28: "pause during filament change should pause as soon as reasonably possible as
        # long as it doesn't leave things in a broken state"). Same stop, worded as a pause.
        # 2026-11-29: both intents also let a running pull-back finish first ("pause": "finishing a
        # pullback is acceptable"; "stop": "same, finish"). "stop" is worded as the plain stop. No
        # intent is the immediate stop, and so is a second request while one is being held.
        self._stop_intent = "pause" if intent == "pause" else None
        self.abort_operation(reason, finish_unload=intent in ("pause", "stop"))
        return {"accepted": True, "reason": "", "deferred": self.stop_deferred()}

    def _unit_blocked(self, destination):
        if destination.is_direct:
            return ""
        unit = self.units.get(destination.unit)
        if unit is None:
            return "openace: unit %s is not configured" % destination.unit
        if unit.status != "ready":
            return "openace: unit %s is %s: %s" % (destination.unit, unit.status,
                                                   unit.error or "not connected")
        return ""

    def cmd_SELECT(self, gcmd):
        self._select(gcmd, gcmd.get_int("TOOL"))

    # ----------------------------------------------------------------- tip profiles (TIP-01)
    def _tip_editor(self):
        from openace.binding.tip_commands import TipProfileEditor
        from openace.model.persistence import to_document

        def persist(state):
            candidate = self.store.tip_profiles_candidate(state)
            self._persist_candidate(repr(to_document(candidate)), self.store.config_revision)
            self.store.apply_tip_profiles(candidate)

        def read_only():
            if self.persistence != "ok":
                return self.editor.read_only_reason or NO_PERSISTENCE
            return self.editor.read_only_reason or ""
        return TipProfileEditor(self.tip_book, persist, read_only)

    def head_label(self, head_id):
        """"Head 2" for `h1` (user text: numbers, never ids); the id itself for a head the topology does not know."""
        return self._head_label(head_id)

    def _head_label(self, head_id):
        head = self.store.topology.heads.get(head_id)
        return "Head %d" % (head.extruder_index + 1) if head is not None and head.extruder_index is not None \
            else str(head_id)

    def _tip_limits(self, heads=None):
        """head -> HeadLimits, or the note saying why that head is not checked."""
        out = {}
        limits_of = getattr(self.printer_actions, "tip_limits", None)
        for head in sorted(heads if heads is not None else self.store.topology.heads):
            if limits_of is None:
                out[head] = "not checked for %s: openACE has not started its printer link" % self._head_label(head)
                continue
            limits, problem = limits_of(head)
            out[head] = limits if limits is not None else "not checked for %s: %s" % (self._head_label(head), problem)
        return out

    def _tip_where(self, kind, key):
        if kind == "slot":
            unit, _sep, slot = key.rpartition(":")
            return slot_label(self.store.unit_letters, unit, int(slot)) if slot.isdigit() else key
        if kind == "head":
            return self._head_label(key)
        return key

    def _tip_busy(self, name):
        """Why profile `name` may not change now: it is running, or a print's swap is under way on a
        head that would use it."""
        coordinator = self.coordinator
        running = coordinator.tip_running() if coordinator is not None else None
        if running and running[1] == name:
            return "tip profile %s is being used on %s right now; try again when it has finished" % (
                name, self._head_label(running[0]))
        if self.job_active and coordinator is not None:
            for head in sorted(self.store.topology.heads):
                if not coordinator.operation_manager.head_in_flight(head):
                    continue
                load = self.store.loaded.get(head)
                d = load.destination
                slot_key = "%s:%d" % (d.unit, d.slot) if d is not None and not d.is_direct else None
                material = load.identity.material if load.identity else ""
                try:
                    chosen = self.tip_book.select(slot_key, head, material, 0).profile.name
                except ValueError:
                    continue
                if chosen == name:
                    return ("tip profile %s is in use by the filament change on %s; try again when it has "
                            "finished" % (name, self._head_label(head)))
        return ""

    def cmd_TIP_PROFILE_SET(self, gcmd):
        name = gcmd.get("NAME", "")
        temp = gcmd.get_float("TEMP", None)
        result = self._tip_editor().set_profile(name, gcmd.get("MOVES", None), gcmd.get("FROM", None), temp,
                                                self._tip_limits(), busy=self._tip_busy(name))
        self._apply(gcmd, result)

    def cmd_TIP_PROFILE_DELETE(self, gcmd):
        name = gcmd.get("NAME", "")
        self._apply(gcmd, self._tip_editor().delete_profile(name, self._tip_where, busy=self._tip_busy(name)))

    def cmd_TIP_PROFILE_GET(self, gcmd):
        ok, text = self._tip_editor().get(gcmd.get("NAME", None), self._tip_where)
        if not ok:
            raise gcmd.error("openace: %s" % text)
        gcmd.respond_raw(text)

    def cmd_TIP_SELECT(self, gcmd):
        from openace.binding.tip_commands import material_select_key
        profile = gcmd.get("PROFILE", "")
        material, unit, head = gcmd.get("MATERIAL", None), gcmd.get("UNIT", None), gcmd.get("HEAD", None)
        if sum(x is not None for x in (material, unit, head)) != 1:
            raise gcmd.error("openace: choose a tip profile for one MATERIAL=, SLOT= or HEAD=")
        if material is not None:
            key = material_select_key(material)
            if not key:
                raise gcmd.error("openace: MATERIAL= is empty")
            result = self._tip_editor().select("material", key, profile, key, self._tip_limits())
        elif unit is not None:
            slot = gcmd.get_int("SLOT", None, minval=0)
            if slot is None or unit not in self.store.topology.units:
                raise gcmd.error("openace: SLOT= must name an ACE slot, for example SLOT=A2")
            key = "%s:%d" % (unit, slot)
            heads = [h for h in self.store.topology.heads
                     if self.store.topology.head_for_slot(unit, slot) == h]
            result = self._tip_editor().select("slot", key, profile, self._tip_where("slot", key),
                                               self._tip_limits(heads))
        else:
            head_id = self._parse_head(head)
            if head_id is None:
                raise gcmd.error("openace: HEAD= must name a head, for example HEAD=3")
            result = self._tip_editor().select("head", head_id, profile, self._head_label(head_id),
                                               self._tip_limits([head_id]))
        self._apply(gcmd, result)

    def _parse_head(self, text):
        """A head as a person types it: its id ("h2"), its number ("3") or its label ("Head 3")."""
        import re
        text = str(text or "").strip()
        if text in self.store.topology.heads:
            return text
        match = re.match(r"(?i)^(?:head\s*)?(\d+)$", text)
        if match:
            number = int(match.group(1))
            for head_id, head in self.store.topology.heads.items():
                if head.extruder_index is not None and head.extruder_index + 1 == number:
                    return head_id
        return None

    def cmd_TIP_CHECKPOINT(self, gcmd):
        """Sent between the moves of a tip-shaping segment. A stop reaches openACE through the API at
        once, but the segment's moves are already in the G-code script; this is where the script ends
        when a stop is pending for the running tip shape. Raised as an openACE stop, never a fault."""
        pending = getattr(self.coordinator, "tip_stop_pending", None)
        why = pending() if pending is not None else ""
        if why:
            exc = self.FilamentActionInterrupted("openace: stopped")
            exc.fault = OpenACEFault(SELECTION_FAILED, "stopped", retry=RETRY_AFTER_RECOVERY)
            raise exc

    # Cross-package coexistence (TIP-01 section 2.6): an older screen tip-shaping macro still calls these
    # two hooks. openACE shapes its own tips now, so they are inert: they say so, arm nothing and never
    # raise. They stay for at least one release, until the screen's guarded release is out.
    COEXISTENCE_REPLY = "openACE shapes its own tips; ignored"

    def cmd_ROLLBACK_ASSIST_ON(self, gcmd):
        gcmd.respond_info("openace: %s" % self.COEXISTENCE_REPLY)

    def cmd_ROLLBACK_ASSIST_OFF(self, gcmd):
        gcmd.respond_info("openace: %s" % self.COEXISTENCE_REPLY)

    def _resume_is_paused(self):
        pr = self.printer.lookup_object("pause_resume", None)
        vsd = self.printer.lookup_object("virtual_sdcard", None)
        active = getattr(vsd, "is_active", None)
        if active is not None and active() and not getattr(vsd, "must_pause_work", False):
            return False
        return bool(getattr(pr, "is_paused", False)) or self.lifecycle._print_state() == "paused"

    def establish_resume_pause(self, gcmd):
        """Finish a native-only suspension under the command mutex, never in its callback."""
        record = self.resume_transaction.pending
        if (record is None or record.generation != self._job_generation
                or record.job_identity != self._job_identity() or not self.native_suspension.confirmed()):
            return False
        self._pause_print_for_fault("formalising the retained filament-fault suspension")
        return self._resume_is_paused()

    def _resume_print_heat(self, destination):
        """The print's own target for this head's nozzle, as captured at the pause (the slicer's
        temperature, or 0 where the file had turned the head off); None when nothing was captured."""
        record = self.resume_transaction.pending
        intent = record.print_intent if record is not None else None
        if not intent or destination.head not in self.store.topology.heads:
            return None
        heater = self.store.topology.heads[destination.head].extruder
        goal = intent.get("selection_heaters", {}).get(heater, intent.get("heaters", {}).get(heater))
        return goal if isinstance(goal, (int, float)) and not isinstance(goal, bool) else None

    def _resume_print_turned_off(self, destination):
        """True only when a captured 0 is the PRINT's own choice for this head: the head was the
        active, printing head at the pause (the required tool is the last good one) and no tool change
        was in flight. A failed change to another head captures that head's idle 0, which says nothing
        about what the print wants there (review round 2, 2026-11-30)."""
        if self._resume_print_heat(destination) != 0:
            return False
        record = self.resume_transaction.pending
        if record is None or record.required_tool is None or record.required_tool != record.last_good_tool:
            return False
        pause = record.pause or {}
        if pause.get("from_tool") is not None and pause.get("from_tool") != record.required_tool:
            return False
        if record.replay is not None and record.replay.get("tool") is not None:
            return False
        return True

    def _resume_heat_goal(self, destination, tool):
        """The temperature a resume heats this head to when it finds it off and the print did not turn
        it off, first known of: the print's captured target, the last printing temperature this print
        set for the head (what it actually used), the slicer's for the tool, the slot record's
        filament temperature. Anything below the head's min_extrude_temp is not a print temperature
        and is skipped. None when nothing is known."""
        floor = self.heater.min_extrude_temp(destination.head)
        key = destination.head if destination.is_direct else "%s:%d" % (destination.unit, destination.slot)
        expectation = self.expectations.exps.get(tool) if tool is not None else None
        candidates = (self._resume_print_heat(destination),
                      self.heater.last_print_target(destination.head),
                      getattr(expectation, "temp", None),
                      getattr(self.store.identities.get(key), "nozzle_temp", None))
        for value in candidates:
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) \
                    and value > 0 and value >= floor:
                return float(value)
        return None

    def _resume_destination_problems(self, gcmd, destination):
        """One readiness policy for replay and terminal release. A head the print itself had turned
        off (see `_resume_print_turned_off`) has no temperature to be ready at: the file's next heat
        command heats it, and Klipper's min_extrude_temp still guards any extrusion before that."""
        if self._resume_print_turned_off(destination):
            return self.coordinator.resume_destination_problems(destination, check_thermal=False)
        return self.coordinator.resume_destination_problems(destination)

    def _resume_identify_active_head(self, gcmd):
        """A print with no tool target is handed to the printer's resume on what its active head
        holds. At a hub head holding filament openACE did not load, that filament is identified first
        (RB-28 P1; review of AUD-05 batch 2). Returns None when there is nothing to identify, True when
        identified (the record names its slot), False when the print stays paused with the notice."""
        coordinator = self.coordinator
        head = self._active_head()
        if coordinator is None or head is None or not coordinator.needs_identify(head):
            return None
        found, why = coordinator.identify_occupant(head)
        if found:
            return True
        text = self._say(why)
        coordinator.paused = {"tool": None, "destination": None, "stage": "identify", "reason": text,
                              "head": head, "from_tool": None,
                              "job": getattr(coordinator, "job_key", None)}
        self.state_revision += 1
        gcmd.respond_raw("!! openace: " + text)
        return False

    def _resume_select(self, gcmd, tool):
        """Ordinary and replay preparation select the same way."""
        return self._select(gcmd, int(tool), stream=True)

    def _resume_validate_tool(self, gcmd):
        record = self.resume_transaction.pending
        tool = record.required_tool if record is not None else self._resume_tool()
        if tool is None and record is not None:
            # A completed declared startup macro may have established the tool when its fault
            # occurred before the T command; or the active head says what the print is on.
            tool = self._resume_tool()
            record.required_tool = tool
            record.required_derived = False
        if tool is None:
            # Nothing says which filament this print is on: no selection of its own and no record of
            # what its head holds. If the head reads filament, the printer's own resume continues the
            # print (no tool is guessed). If it reads empty the print stays paused (review
            # 2026-11-29: it resumed printing with nothing in the head), and the next press goes on
            # once filament is there.
            if self._active_head_reads_empty():
                head = self._active_head()
                text = self._relabel("%s has no filament. Load it, then press Resume." % head)
                if self.coordinator is not None:
                    # The screen's notice, resumable: the next press goes on once the head holds filament.
                    self.coordinator.paused = {"tool": None, "destination": None, "stage": "head_empty",
                                               "reason": text, "head": head, "from_tool": None,
                                               "job": getattr(self.coordinator, "job_key", None)}
                    self.state_revision += 1
                gcmd.respond_raw("!! openace: " + text)
                return False
            unmounted = self._active_head_unmounted()
            if unmounted:
                # The printer's resume would print with no head on the carriage (review of AUD-05 D2).
                text = self._relabel("%s is not on the carriage. Pick it up, then press Resume." % unmounted)
                if self.coordinator is not None:
                    self.coordinator.paused = {"tool": None, "destination": None, "stage": "select_head",
                                               "reason": text, "head": unmounted, "from_tool": None,
                                               "job": getattr(self.coordinator, "job_key", None)}
                    self.state_revision += 1
                gcmd.respond_raw("!! openace: " + text)
                return False
            return True
        d = resolve(int(tool), self._job_map, self.store.default_map)
        if d is None or self.coordinator is None:
            gcmd.respond_raw("!! openace: the filament this print is on has no head to feed; "
                             "check the tool setup, then press Resume.")
            return False
        problems = self._resume_destination_problems(gcmd, d)
        if (problems and not self._resume_print_turned_off(d)
                and not self.coordinator.resume_destination_problems(d, check_thermal=False)):
            # Temperature is the only problem. A nozzle short of its print temperature is not a reason
            # to refuse: wait for it (bounded, announced), then judge again. Only a physical problem
            # keeps the print paused.
            heat = self._resume_settle_heat(gcmd, d, tool)
            if heat:
                self._resume_attention(gcmd, d, tool, "heat", heat)
                return False
            problems = self._resume_destination_problems(gcmd, d)
        if problems:
            gcmd.respond_raw(self._resume_words("!! openace: %s is not ready to resume: %s"
                                                % (d, "; ".join(problems))))
            return False
        return True

    # How long the resume waits for a nozzle that is heating but not yet at its print temperature.
    # The printer's own RESUME waits to a wider window than ready_band_c (the October WM+ RESUME
    # uses +/-2.5 C), so a nozzle a degree or two short at its M24 is normal: wait, never refuse.
    RESUME_HEAT_TIMEOUT_S = 120.0

    def _resume_settle_heat(self, gcmd, d, tool):
        """"" once the head is within ready_band_c of its target, else the plain reason the print stays
        paused. While it heats this waits with the native heater wait (`wait_for_physical_heater`),
        bounded by RESUME_HEAT_TIMEOUT_S, and says so on the console and the screen. A head found off
        (and not turned off by the print) is heated to `_resume_heat_goal` first. A new fault or an
        unreadable reading is left to the callers' own checks; a person's Stop ends the wait."""
        actions = self.printer_actions
        head = self._relabel(d.head)
        def reading():
            current, target = actions.snapshot().temps.get(d.head, (None, None))
            readable = all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                           for v in (current, target))
            return readable, current, target
        readable, current, target = reading()
        if not readable:
            return ""
        if abs(current - target) <= float(self.config.ready_band_c) and target > 0:
            return ""
        heating = target <= 0
        if heating:
            goal = self._resume_heat_goal(d, tool)
            if goal is None:
                return ("%s is off and no print temperature is known for it. Set the nozzle "
                        "temperature of its filament, then press Resume." % head)
            target = goal
            waiting = "Heating %s to %.0f °C" % (head, goal)
        else:
            waiting = "Waiting for %s to reach %.0f °C" % (head, target)
        gcmd.respond_info("openace: " + waiting)
        op_id = self.progress.begin("resume", head=d.head, source=source_key(d), tool=tool)
        self.progress.plan(["heat"])
        self.progress.phase("heat")
        self.progress.operation["message"] = waiting
        self._publish_now()
        sequence = self._fault_sequence
        deadline = self.reactor.monotonic() + float(self.RESUME_HEAT_TIMEOUT_S)
        def stopped():
            return (self.__dict__.get("_stop_requested") == op_id
                    or bool(self.coordinator is not None and self.coordinator.abort_reason()))
        def stop():
            # Not the RESUME command checkpoint (heater.await_requested_heat): that one CONSUMES a new
            # fault and raises it out of RESUME as a command error. Here a fault only ends the wait;
            # the transaction's own fault checks then keep the print paused.
            return (self._pending_fault is not None or self._fault_sequence != sequence
                    or self.printer.is_shutdown() or stopped() or self.reactor.monotonic() >= deadline)
        try:
            if heating:
                result = actions.set_temp(d.head, target, "%s:heat" % op_id)
                if not getattr(result, "ok", False):
                    text = ("%s could not be heated (%s). Press Resume to try again."
                            % (head, getattr(result, "reason", "") or "the heater refused"))
                    self.progress.finish("paused", text)
                    return self._resume_words(text)
            actions.wait_for_physical_heater(self.store.topology.heads[d.head].extruder, stop)
        except BaseException:
            self.progress.finish("failed", "the wait for %s's temperature was interrupted" % head)
            raise
        if stopped():
            self.__dict__.pop("_stop_requested", None)
            self.__dict__.pop("_stop_intent", None)
            text = "Resume stopped. Press Resume to continue."
            self.progress.finish("stopped", text)
            return text
        readable, current, target = reading()
        if (not readable or self._pending_fault is not None or self._fault_sequence != sequence
                or self.printer.is_shutdown()):
            self.progress.finish("paused", "the resume was interrupted")
            return ""
        if target > 0 and abs(current - target) <= float(self.config.ready_band_c):
            self.progress.finish("complete")
            return ""
        text = (("%s's heater went off while the resume waited for it. Press Resume to try again." % head)
                if target <= 0 else
                ("%s did not reach %.0f °C (it is at %.0f °C). Press Resume to try again."
                 % (head, target, current)))
        self.progress.finish("paused", text)
        return text

    def _publish_now(self):
        refresh = getattr(self, "_publish", None)
        if refresh is not None:
            try:
                refresh()
            except Exception:
                logging.exception("openace: publishing the resume heat wait failed")

    def _resume_attention(self, gcmd, d, tool, stage, text):
        """The print stays paused with a plain message on the console and the screen; the next
        Resume press tries again."""
        if self.coordinator is not None:
            self.coordinator.paused = {"tool": tool, "destination": str(d), "stage": stage,
                                       "reason": text, "head": d.head, "from_tool": None,
                                       "job": getattr(self.coordinator, "job_key", None)}
            self.state_revision += 1
        gcmd.respond_raw("!! openace: " + text)

    def _resume_handoff_intent(self, record, head):
        """The captured intent the printer's resume restores, except that a captured 0 the print did
        not choose for the required head (a failed change to it, see `_resume_print_turned_off`) is
        replaced by `_resume_heat_goal`: the printer's resume must not turn that head off again."""
        intent = record.print_intent
        if record.required_tool is None:
            return intent
        d = resolve(record.required_tool, self._job_map, self.store.default_map)
        if d is None or d.head != head or self._resume_print_heat(d) != 0 or self._resume_print_turned_off(d):
            return intent
        goal = self._resume_heat_goal(d, record.required_tool)
        if goal is None:
            return intent
        heater = self.store.topology.heads[head].extruder
        adjusted = dict(intent)
        adjusted["heaters"] = dict(intent.get("heaters", {}), **{heater: goal})
        if heater in intent.get("selection_heaters", {}):
            adjusted["selection_heaters"] = dict(intent["selection_heaters"], **{heater: goal})
        return adjusted

    def _resume_prepare_handoff(self, gcmd):
        record = self.resume_transaction.pending
        if record is None:
            return False
        if record.required_tool is None:
            # No tool of openACE's to establish (see `_resume_validate_tool`): the print continues
            # on the head the printer has selected, which openACE has not changed.
            head = self._active_head()
        else:
            d = resolve(record.required_tool, self._job_map, self.store.default_map)
            if d is None:
                return False
            head = d.head
        prepare = getattr(self.printer_actions, "prepare_resume_handoff", None)
        if prepare is not None and head is not None:
            if record.print_intent is not None:
                prepare(head, self._resume_handoff_intent(record, head))
            else:
                prepare(head)
        capture = getattr(self.printer_actions, "capture_resume_state", None)
        if record.resume_states is None and capture is not None:
            record.resume_states = capture()
        return_state = getattr(self.printer_actions, "prepare_return_state", None)
        if return_state is not None and record.resume_states is not None and head is not None:
            try:
                record.resume_states = return_state(record.resume_states, head)
            except Exception as exc:
                record.resume_state_error = "%s: %s" % (type(exc).__name__, exc)
                logging.exception("openace: preparing RESUME coordinate metadata failed")
                if self.printer_actions.is_safety_exception(exc):
                    raise
                gcmd.respond_raw("!! openace: original return coordinates could not be prepared; "
                                 "the print stays paused: %s" % exc)
                return False
        return True

    def _resume_hold_handoff(self, gcmd, reason):
        """Contain a partially executed vendor handoff before the reader can dispatch another line."""
        record = self.resume_transaction.pending
        if record is None or record.generation != self._job_generation or not self.job_active:
            return
        record.handoff_hold = True
        self.native_suspension.request(reason)  # first: no wait on a printer or device barrier
        cleanup_errors = []
        if self.coordinator is not None:
            try:
                self.coordinator.hold_external_printer_motion(
                    "resume-hold:%d:%d" % (record.generation, self._fault_sequence), reason)
            except Exception as exc:
                cleanup_errors.append(("printer hold", exc))
                logging.exception("openace: retaining printer hold after a failed RESUME raised")
            try:
                self.coordinator.stop_buffers("RESUME handoff failed: " + reason)
            except Exception as exc:
                cleanup_errors.append(("assist stop", exc))
                logging.exception("openace: stopping assist after a failed RESUME raised")
        if record.generation != self._job_generation or self.resume_transaction.pending is not record:
            if cleanup_errors:
                errors = [exc for _stage, exc in cleanup_errors]
                raise next((exc for exc in errors if self.printer_actions.is_safety_exception(exc)), errors[0])
            return
        pr = self.printer.lookup_object("pause_resume", None)
        record.resume_state_error = "original resume metadata restoration has not been established"
        try:
            if pr is not None and not self.printer.is_shutdown():
                pr.cmd_PAUSE(gcmd)  # native only; never park again from this failure
            restore = getattr(self.printer_actions, "restore_resume_state", None)
            if restore is not None and record.resume_states is not None:
                restore(record.resume_states)
                record.resume_state_error = None
            else:
                gcmd.respond_raw("!! openace: original resume metadata is unavailable; the print stays paused")
        except Exception as exc:
            cleanup_errors.append(("native pause/resume metadata", exc))
            record.resume_state_error = "%s: %s" % (type(exc).__name__, exc)
            logging.exception("openace: restoring the original RESUME metadata failed")
            try:
                gcmd.respond_raw("!! openace: original resume state could not be restored; operator recovery is required")
            except Exception as reporting_error:
                cleanup_errors.append(("handoff error publication", reporting_error))
                logging.exception("openace: reporting failed RESUME containment failed")
        if cleanup_errors:
            record.handoff_cleanup_error = "; ".join("%s: %s: %s" % (stage, type(exc).__name__, exc)
                                                     for stage, exc in cleanup_errors)
            errors = [exc for _stage, exc in cleanup_errors]
            raise next((exc for exc in errors if self.printer_actions.is_safety_exception(exc)), errors[0])

    def _resume_units(self):
        """Units in the frozen job, shared routes, or outstanding recovery work.

        A configured but unmapped/disconnected box is not a reason to strand this print. An
        outstanding stop is different: it remains dependent work even outside the job map.
        """
        mapping = self._job_map.assigned() if self._job_map is not None else self.store.default_map.assigned()
        required = {d.unit for d in mapping.values() if d.unit is not None}
        # Virtual aliases cannot remove a physical branch from a shared merger. A disconnected
        # branch on a reachable head remains a dependency even when no job tool names it.
        reachable_heads = {d.head for d in mapping.values()}
        required.update(d.unit for d in self.store.topology.destinations()
                        if d.head in reachable_heads and d.unit is not None)
        required.update(unit for unit, _slot in self._operation_sources())
        if self._pending_fault is not None and self._pending_fault["fault"].unit is not None:
            required.add(self._pending_fault["fault"].unit)
        record = self.resume_transaction.pending
        if record is not None:
            required.update(entry.unit for entry in record.faults
                            if not entry.resolved and entry.unit is not None)
        for unit_id, rt in self.units.items():
            if rt.driver is not None and rt.driver.stop_obligations():
                required.add(unit_id)
        if self.coordinator is not None:
            required.update(unit for unit, obligations in self.coordinator.stop_pending.items() if obligations)
        return required

    def _prepare_resume(self, gcmd):
        """Everything a print needs from openACE before it may continue after a pause, in order:
        a dropped unit comes back; stop/assist obligations and the RELEVANT head are reconciled
        (unrelated heads' questions stay visible but do not block); the tool the print is on is
        re-selected, which reloads an emptied head and restarts the feed assist. Returns False (with
        the reason reported and the retry kept) when the print must stay paused. Unclassified
        Klipper command errors and shutdowns propagate; they are not filament recovery evidence."""
        coordinator = self.coordinator
        if coordinator is None or self.routing is None:
            return True                                   # nothing of ours to prepare
        captured_fault = self._pending_fault
        fault_sequence = self._fault_sequence
        generation = self._job_generation
        captured_record = self.resume_transaction.pending
        try:
            self._reconcile_print_state()
            dependent_units = self._resume_units()
            unavailable = sorted(uid for uid in dependent_units
                                 if uid not in self.units or self.units[uid].driver is None)
            if unavailable:
                gcmd.respond_raw(self._resume_words(
                    "!! openace: required unit %s has no current driver; restore its connection before RESUME" %
                    ", ".join(unavailable)))
                return False
            # An automatic reopen may be underway: a unit can read connected
            # while its identification and driver handoff are still pending. Give every pending
            # reopen its deadline before judging the link or starting another.
            deadline = self.reactor.monotonic() + self.runtime.REOPEN_DEADLINE_S
            while any(getattr(rt, "_auto_reopen_pending", False) for uid, rt in self.units.items()
                      if uid in dependent_units) \
                    and self.reactor.monotonic() < deadline:
                self.bridge.pump()
            down = [uid for uid, rt in sorted(self.units.items())
                    if uid in dependent_units and rt.driver is not None and not rt.driver.snapshot().connected]
            if down:
                for uid in down:
                    self._reconnect_units(gcmd, uid)
                still = [uid for uid in down if not self.units[uid].driver.snapshot().connected]
                if still:
                    gcmd.respond_raw(self._resume_words(
                        "!! openace: unit %s is still disconnected; check its USB cable and resume again"
                        % ", ".join(still)))
                    return False
            self.routing.refresh()
            paused = getattr(coordinator, "paused", None)
            tool = self._resume_required_tool
            if tool is None:
                tool = paused["tool"] if paused else self._resume_tool()
            d = resolve(int(tool), self._job_map, self.store.default_map) if tool is not None else None
            report = coordinator.recover(d.head if d is not None else None)
            self._report_recovery(gcmd, report.applied)
            if not report.ok:
                gcmd.respond_raw(self._resume_words("!! openace: recovery incomplete; the print stays paused: %s" % "; ".join(report.waiting)))
                return False
            if (self._job_generation != generation or self._fault_sequence != fault_sequence
                    or not self.job_active or self.resume_transaction.pending is not captured_record):
                gcmd.respond_raw("!! openace: the job or fault changed during recovery; the print stays paused")
                return False
            record = self.resume_transaction.pending
            replay = record.replay if record is not None else None
            refreshes_original = bool(
                replay is not None and replay.get("job") == self._job_identity()
                and replay.get("macro") in getattr(self.adapter, "VENDOR_START_MACROS", ())
                and getattr(self.adapter, "START_MACRO_RESTARTABLE", False)
                and callable(getattr(self.printer_actions, "after_start_replay", None))
                and not replay.get("refresh_done") and replay.get("retry") != RETRY_NEVER)
            if record is not None:
                if record.interruption_state_error is not None and not refreshes_original:
                    gcmd.respond_raw(self._resume_words("!! openace: original interruption state is unavailable: %s; the print stays paused" %
                                     record.interruption_state_error))
                    return False
                nonretryable = [entry for entry in record.faults
                                if not entry.resolved and entry.retry == RETRY_NEVER]
                if nonretryable:
                    gcmd.respond_raw(self._resume_words("!! openace: %s. No automatic retry is permitted" % nonretryable[0].reason))
                    return False
            if record is not None and record.resume_state_error is not None and not refreshes_original:
                # A motion barrier establishes stopped motion, not the original print position.
                # Restore only metadata, never MOVE; failure remains a separate blocking fact.
                restore = getattr(self.printer_actions, "restore_resume_state", None)
                if restore is None or record.resume_states is None:
                    gcmd.respond_raw("!! openace: original resume metadata is unavailable; the print stays paused")
                    return False
                try:
                    restore(record.resume_states)
                except Exception as exc:
                    record.resume_state_error = "%s: %s" % (type(exc).__name__, exc)
                    if self.printer.is_shutdown() or isinstance(exc, self.printer.command_error):
                        raise
                    gcmd.respond_raw(self._resume_words("!! openace: original resume metadata could not be restored: %s; the print stays paused" % exc))
                    return False
                record.resume_state_error = None
            if (self._job_generation != generation or self._fault_sequence != fault_sequence
                    or not self.job_active or self.resume_transaction.pending is not captured_record):
                gcmd.respond_raw("!! openace: a new job or fault arrived during recovery; the print stays paused")
                return False
            if record is not None:
                record.handoff_hold = False
                if record.internal_error_id is not None and not record.internal_resolved:
                    # Refusal audit 2026-11-28 (rule: nothing may kill a print). This used to allow ONE
                    # RESUME after an internal error and then answer every later one with "Repair the
                    # implementation", which is a lost print. Every RESUME is the operator's decision,
                    # and the selection it runs has its own checks: if the error repeats, the print
                    # simply pauses again and can be resumed again.
                    if d is None:
                        gcmd.respond_raw("!! openace: the internal-error retry has no established destination; the print stays paused")
                        return False
                    record.internal_retry_used = True
            if captured_fault is not None:
                if captured_fault["fault"].retry == RETRY_NEVER:
                    gcmd.respond_raw(self._resume_words("!! openace: %s. No automatic retry is permitted" %
                                     captured_fault["fault"].describe()))
                    return False
                if self._pending_fault is captured_fault:
                    self._pending_fault = None
            if paused:
                coordinator.resume()                      # the retry is ours now
            if self._interrupted_start is not None:
                # The start macro never finished: re-run it (it selects the tool itself) instead of a
                # bare re-select that would skip the rest of the start-up.
                self._resuming = True
                try:
                    # Correct the filament before replaying a consumed heater command.
                    # Selection may use loading heat; doing it after M109/TEMPERATURE_WAIT
                    # would overwrite the completed file target before continuation.
                    replay = self._interrupted_start
                    if self.heater.is_heat_command(replay["macro"]) and d is not None:
                        if coordinator.resume_destination_problems(d, check_thermal=False):
                            if not self._resume_select(gcmd, tool):
                                return False
                            if (self._job_generation != generation or self._fault_sequence != fault_sequence
                                    or not self.job_active or self.resume_transaction.pending is not captured_record):
                                return False
                    if not self._replay_interrupted_start(gcmd):
                        return False
                    if (self._job_generation != generation or self._fault_sequence != fault_sequence
                            or not self.job_active or self.resume_transaction.pending is not captured_record):
                        return False
                    record = self.resume_transaction.pending
                    if record is not None and record.required_tool is None:
                        record.required_tool = self._resume_tool()
                        record.required_derived = False
                    required = record.required_tool if record is not None else tool
                    destination = resolve(int(required), self._job_map, self.store.default_map) if required is not None else None
                    problems = self._resume_destination_problems(gcmd, destination) if destination is not None else []
                    if (self._job_generation != generation or self._fault_sequence != fault_sequence
                            or not self.job_active or self.resume_transaction.pending is not captured_record):
                        return False
                    if destination is not None and problems:
                        if self.heater.is_heat_command(replay["macro"]):
                            # WM's wait window can be wider than final print readiness.
                            # Do not mistake a warm-up delta for missing filament and
                            # reselect at loading heat after completing the file's M109.
                            if not coordinator.resume_destination_problems(destination, check_thermal=False):
                                if not self.heater.await_requested_heat(gcmd, destination.head):
                                    return False
                                if (self._job_generation != generation or self._fault_sequence != fault_sequence
                                        or not self.job_active or self.resume_transaction.pending is not captured_record):
                                    return False
                                problems = self._resume_destination_problems(gcmd, destination)
                            if problems:
                                gcmd.respond_raw(self._resume_words("!! openace: required tool is not ready after the heat replay: %s; "
                                                 "the print stays paused" % "; ".join(problems)))
                                return False
                        else:
                            # Startup replay does not substitute for fresh source proof.
                            return self._resume_select(gcmd, required)
                    return True
                finally:
                    self._resuming = False
            if tool is None:
                identified = self._resume_identify_active_head(gcmd)
                if identified is False:
                    return False
                if identified:
                    tool, derived = self._derived_resume_tool()
                    if record is not None and tool is not None:
                        record.required_tool, record.required_derived = tool, derived
                        self._resume_required_tool = tool
            if tool is None:
                return True
            gcmd.respond_info("openace: %s before resuming" % self._say(self._change_words(tool)))
            self._resuming = True
            try:
                ok = self._resume_select(gcmd, tool)
            finally:
                self._resuming = False
            if not ok:
                gcmd.respond_info("openace: %s did not finish; the print stays paused" % self._say(self._change_words(tool)))   # the failure itself is the attention row; a second raw error only lingers in the stock banner
                return False
            return True
        except Exception as exc:
            if self.printer.is_shutdown() or isinstance(exc, self.printer.command_error):
                raise
            logging.exception("openace: resume preparation failed")
            gcmd.respond_raw(self._resume_words("!! openace: resume preparation failed (%s: %s); the print stays paused" % (type(exc).__name__, exc)))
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
        held = self.store.loaded.get(head).destination
        self.progress.begin("unload", head=head, source=source_key(held), op_id=self._operation_id(gcmd))
        try:
            outcome = self.routing.unload(head, to_unit)
        except Exception as exc:
            self._progress_result(False, exc)
            raise
        finally:
            self.operation = None
        stopped = (not outcome.ok and self.__dict__.get("_stopped_by_operator")
                   and getattr(self.coordinator, "operator_stop", False))
        self._progress_result(outcome.ok, None if outcome.ok else outcome.reason)
        if not outcome.ok:
            self.heater.failed_standby(gcmd, head, False)
            if stopped and not self.job_active:
                raise gcmd.error("openace: %s" % self._stopped_text({"head": head, "kind": "unload"}))
            logging.info("openace: unloading %s failed at %s: %s", head, outcome.stage, outcome.reason)
            raise gcmd.error(self._say("openace: head %s could not be unloaded: %s" % (
                head, _with_next_step(outcome.reason, "Try again."))))   # a person's own Unload: pressing it again retries
        gcmd.respond_info(self._relabel("openace: %s unloaded%s" % (head, (" (%s)" % outcome.reason) if outcome.reason else "")))

    def cmd_RECOVER(self, gcmd):
        """Reconcile loaded state against evidence, and resolve unconfirmed stops (R26).

        Deliberately allowed while a stop is unresolved: resolving one is what this command is FOR, and
        refusing it there would leave the operator with no way forward. It moves nothing and asks
        nothing: heads settle by their sensors (RB-28 P0).
        """
        if self.coordinator is None or self.routing is None:
            raise gcmd.error("openace: no ACE driver loaded; there is nothing to reconcile against")
        unknown = set(gcmd.get_command_parameters()) - {"HEAD", "UNIT", "CLEAR_PAUSE"}
        if unknown:
            # RB-28: openACE never asks what is in a head, so there is nothing to confirm, forget or
            # declare empty here; the old parameters are refused rather than silently ignored.
            raise gcmd.error("openace: recovery takes HEAD=, UNIT= and CLEAR_PAUSE=1 only (not %s)"
                             % ", ".join(sorted(unknown)))
        if gcmd.get_int("CLEAR_PAUSE", 0):
            paused = getattr(self.coordinator, "paused", None) if self.coordinator is not None else None
            if paused:
                self.coordinator.resume()
                gcmd.respond_info("openace: pause cleared without retry (was: %s during %s)" % (paused["reason"], paused["stage"]))
            else:
                gcmd.respond_info("openace: not paused")
            return
        self._reconnect_units(gcmd, gcmd.get("UNIT", None))
        head = gcmd.get("HEAD", None)
        report = self.routing.recover(head)
        self._report_recovery(gcmd, report.applied)
        if not report.ok:
            raise gcmd.error(self._say("openace: recovery incomplete: %s" % "; ".join(report.waiting)))
        self.state_revision += 1
        gcmd.respond_info("openace: recovery complete")

    def cmd_UNIT_RETRACT(self, gcmd):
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
        # RB-32: evidence only. The ACE's encoder and motor counts can disagree either way (RB-34: reverse
        # under-reads to ~0.92 and over-reads to ~1.3 measured), so a shortfall is not a verdict. RB-34: both
        # counts are reported, and which one is credited (the smaller).
        gcmd.respond_info("openace: %s pull-back commanded %d mm, observed %g mm; stop confirmed%s"
                          % (slot_label(self.store.unit_letters, unit, slot), mm, result["actual_mm"],
                             _counts_words(result)))

    def cmd_UNIT_FEED(self, gcmd):
        """The counterpart of OPENACE_UNIT_RETRACT: the ACE alone pushes a slot forward, including a
        slot it reads as empty -- the way to push the last of a spool out of the unit's gears, to hear
        whether a slot's feeder turns, or to measure a route (H0). One tracked move: openACE waits for it,
        confirms its stop and reports what the unit measured (hardware 2026-12-07: the untracked feed was
        stopped as unexpected motion within a second and still reported as accepted)."""
        self._reconcile_print_state()
        if self.job_active and self.lifecycle._print_state() != "paused":
            raise gcmd.error("openace: ACE-only feed refused while a print is running (pause it first)")
        if self.operation is not None:
            raise gcmd.error("openace: %s is in progress" % self.operation)
        if self.coordinator is None or self.routing is None:
            raise gcmd.error("openace: runtime not ready")
        if set(gcmd.get_command_parameters()) - {"UNIT", "SLOT", "MM", "CONFIRM"}:
            raise gcmd.error("openace: expected UNIT SLOT MM CONFIRM only")
        if gcmd.get("CONFIRM", None) != "1":
            raise gcmd.error("openace: CONFIRM=1 is required")
        unit_id = gcmd.get("UNIT")
        slot = gcmd.get_int("SLOT", minval=0)
        mm = gcmd.get_int("MM", minval=1, maxval=300)
        self.operation = "ACE-only feed"
        try:
            self.routing.refresh()
            result = self.coordinator.ace_feed(unit_id, slot, mm, confirm=True)
        finally:
            self.operation = None
        label = slot_label(self.store.unit_letters, unit_id, slot)
        if not result["ok"]:
            raise gcmd.error(self._say("openace: %s feed: %s" % (label, result["reason"])))
        early = (": it stopped early, %g mm short of the command" % (mm - result["actual_mm"])
                 if result.get("stopped_early") else "")
        # RB-34: this is the route-measuring tool (H0): both counts, and which is credited (the smaller)
        gcmd.respond_info("openace: %s feed commanded %d mm, observed %g mm; stop confirmed%s%s"
                          % (label, mm, result["actual_mm"], early, _counts_words(result)))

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

    def _reconnect_units(self, gcmd, only=None):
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
        if gcmd is None:
            gcmd = SimpleNamespace(respond_info=lambda msg: logging.info(msg))
        if only is not None and only not in self.units:
            raise gcmd.error("openace: no unit %r is configured" % only)
        names = [uid for uid in sorted(self.units) if only is None or uid == only]
        connected = dict((uid, bool(self.units[uid].driver
                                    and self.units[uid].driver.snapshot().connected))
                         for uid in sorted(self.units))
        if self.coordinator is not None:
            # Preserve old-driver stop obligations before a recovery reconnect replaces it.
            self.coordinator.preserve_unit_stop_obligations(*names)
        targets = [uid for uid in names if not connected[uid]]
        if not targets:
            return
        # Endpoints the units that ARE connected already hold. A reopen must not adopt one of them: a
        # port that moved while the cable was out belongs to whoever resolved it first (R9).
        claimed = dict((self.units[uid].candidate.device, uid) for uid in sorted(self.units)
                       if connected[uid] and self.units[uid].candidate is not None)
        # Restored, not cleared, on the way out: a recovery that reconnected a unit hands `operation`
        # back as it found it.
        previous = self.operation
        self.operation = "reconnecting %s" % ", ".join(targets)
        try:
            for unit_id in targets:
                runtime = self.units[unit_id]
                done = {}
                started = runtime.reopen(
                    lambda ok, reason, uid=unit_id, box=done, expected=runtime: (
                        box.update(ok=ok, reason=reason), self._unit_ready(uid, ok, reason, expected))[0],
                    claimed=claimed)
                if not started:
                    gcmd.respond_info(self._relabel("openace: unit %s was not reopened: %s"
                                                    % (unit_id, done.get("reason", ""))))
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
                              "abandoned and the unit stays disconnected; check its connection, then "
                              "try again." % (unit_id, self.runtime.REOPEN_DEADLINE_S))
                    runtime.abandon_reopen(reason)
                    gcmd.respond_info("openace: %s" % reason)
                    continue
                if done.get("ok"):
                    # Never a loaded-state restoration (ruling 1): the link is back, and what is in the
                    # slots or at the heads is still unknown until the rest of recovery proves it.
                    claimed[runtime.candidate.device] = unit_id
                    gcmd.respond_info(self._relabel("openace: unit %s reopened and re-identified (%s)"
                                                    % (unit_id, runtime.record.describe())))
                else:
                    gcmd.respond_info(self._relabel("openace: unit %s could not be reopened: %s"
                                                    % (unit_id, done.get("reason", ""))))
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
    # Device-reported events that mean a running print can no longer be trusted to continue. A slot
    # simply appearing or going is NOT here: an inactive slot changing must never disturb a print.
    _LATCHING_EVENT_KINDS = (EventKind.CONNECTION_LOST, EventKind.MOTION_FAULT, EventKind.ACTION_FAILED)
    # Unit events that can change a lane_data row (REL-03). A row (`project_lane_data`) is built from
    # the tool map, the topology, unit names, the loaded registry and `identity_view()`; of those only
    # `identity_view()` reads the device, through each slot snapshot's `identity`. A driver changes what
    # a slot reports only with the slot itself (inserted, removed, its presence word changed) or with
    # its connection. Motion, assist, sensor, heater and selection events change no row; a load
    # result reaches lane_data through `_persist_loaded`, which publishes on every record change.
    _PUBLISH_EVENT_KINDS = frozenset((EventKind.SLOT_INSERTED, EventKind.SLOT_REMOVED,
                                      EventKind.SLOT_PRESENCE_CHANGED, EventKind.CONNECTION_LOST,
                                      EventKind.CONNECTION_RESTORED))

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
                self._register(name, self.cmd_SET_COLOR, "Set a lane's filament colour (AFC form: LANE=openace_tool_<n> COLOR=RRGGBB, or RRGGBB00 for clear filament)")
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
            raise gcmd.error("openace: COLOR is required (RRGGBB, or RRGGBB00 for clear filament, without the hash: "
                             "Klipper drops everything after a #)")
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
        watched = self.__dict__.setdefault("_publication_watched", weakref.WeakSet())
        if driver in watched:
            return
        def current():
            runtime = self.units.get(driver.unit_id)
            return runtime is not None and runtime.driver is driver
        def on_event(ev, host=self):
            if not current():
                return
            # C4: a fault the DEVICE reports asynchronously, while a print is running, is latched for the
            # next checkpoint. Nothing raises here: this is a driver thread, not the macro's greenlet.
            if host.job_active and ev.kind in host._LATCHING_EVENT_KINDS and host._fault_concerns_print(ev):
                host.reactor.register_async_callback(
                    lambda et, ev=ev: host._latch_fault(host._fault_for_event(ev), getattr(ev, "session", None))
                    if current() else None)
            if ev.kind in host._PUBLISH_EVENT_KINDS:
                # A reconnect is a moment to check Moonraker again; the rest only follow row changes.
                verify = ev.kind == EventKind.CONNECTION_RESTORED
                host.reactor.register_async_callback(
                    lambda et, verify=verify: host._publish(verify=verify) if current() else None)
            else:
                # The screen shows slot motion and assist state: any unit event still refreshes it,
                # as it did when every event republished.
                host.reactor.register_async_callback(lambda et: host._invalidate_ui() if current() else None)
        try:
            driver.subscribe(on_event)
            watched.add(driver)
        except Exception:
            logging.exception("openace: could not watch unit events for publication")

    def _publication_presence(self):
        """{"<unit>:<slot>": present, or None while the unit is not connected}. REL-04 F1: the same
        dict until a unit snapshot changes; callers read it and never change it."""
        return self._unit_views().presence(self.units)

    def identity_view(self):
        """Configured identities, plus each slot's own where none is configured. REL-04 F1: the same
        dict until a unit snapshot or an identity changes; callers read it and never change it."""
        return self._unit_views().identity_view(self.units, self.store.identities)

    def _unit_views(self):
        views = self.__dict__.get("_unit_views_cache")
        if views is None:
            views = self._unit_views_cache = UnitViews()
        return views

    RETIRED_WARNINGS_KEPT = 8

    def _note_output(self, msg):
        """Every console line passes here; openACE's own error lines are remembered until resolved.
        The same text raised again is live again, so it leaves the retired list (screen review, 2026-11-28)."""
        try:
            for line in str(msg).splitlines():
                if not line.startswith("!! openace:"):
                    continue
                text = line[3:].strip()
                if text in self._warnings_retired:
                    self._warnings_retired.remove(text)
                    self.ui_status.invalidate()
                if text not in self._warnings_open:
                    self._warnings_open.append(text)
                    del self._warnings_open[:-32]
        except Exception:
            pass                               # never let a console line take anything down

    def retire_warnings(self):
        """What openACE complained about has been resolved (the print resumed, the job ended, or the
        selection succeeded): its console errors are stale. Owner, 2026-11-28: the screen's top bar
        still read "selecting T2 failed at unload" ten minutes after that swap had succeeded."""
        if not self._warnings_open:
            return
        for text in self._warnings_open:
            if text not in self._warnings_retired:
                self._warnings_retired.append(text)
        del self._warnings_retired[:-self.RETIRED_WARNINGS_KEPT]
        self._warnings_open = []
        ui = getattr(self, "ui_status", None)
        if ui is not None:
            ui.invalidate()

    # The screen status is rebuilt at most this often: while something is happening, and while idle.
    # Compute audit 2026-11-28: rebuilding it four times a second for every reader was the largest
    # single openACE cost on the idle controller; idle changes that matter call `_publish`, which
    # makes the next read rebuild at once.
    UI_INTERVAL_ACTIVE_S = 0.25
    UI_INTERVAL_IDLE_S = 1.0

    def _ui_interval(self):
        if self.operation is not None or self.job_active:
            return self.UI_INTERVAL_ACTIVE_S
        try:
            if self._print_state() in ("printing", "paused"):
                return self.UI_INTERVAL_ACTIVE_S
        except Exception:
            return self.UI_INTERVAL_ACTIVE_S
        return self.UI_INTERVAL_IDLE_S

    def _invalidate_ui(self):
        ui = getattr(self, "ui_status", None)
        if ui is not None:
            ui.invalidate()

    def _publish(self, verify=True):
        """Republish lane_data. `verify=False` is for the automatic, frequent triggers (unit events,
        loaded-record changes, discovery): they skip the request when Moonraker already confirmed the
        same rows. Everything else -- startup, a unit coming up, a reconnect, any command -- sends, so
        the publisher's GET finds and repairs rows changed behind openACE's back (REL-03)."""
        self._invalidate_ui()
        return self.publication.publish(verify=verify)


def load_config(config):
    return OpenACE(config)


def _counts_words(result):
    """RB-34 (L3): ' (encoder X mm, motor Y mm...)' when the unit reported both counts, else ''."""
    encoder, motor = result.get("decoder_mm"), result.get("motor_mm")
    if encoder is None or motor is None:
        return ""
    words = " (encoder %g mm, motor %g mm" % (encoder, motor)
    if abs(float(encoder) - float(motor)) >= 1:
        words += "; the smaller is credited"
    return words + ")"
