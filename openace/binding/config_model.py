"""Klipper-free view of [openace] configuration. openace.py fills the dicts from config sections."""
import math
from dataclasses import dataclass
from typing import Dict, List, Optional
from urllib.parse import urlsplit

from ..model.topology import Head, Topology, Unit

# Printer adapters are DISCOVERED by openace.py (a sibling `openace_adapter_<name>.py`), never listed
# here: adding a printer target must not touch the general layer.
# `parse_config(..., adapters=...)` receives the discovered names; None skips the check (callers that
# have no file system view, such as unit tests of the model itself).


CAPTURE_STEP_MAX_MM = 10


from ..interfaces import defaults as D
from ..interfaces.defaults import CAPTURE_STEP_DEFAULT_MM


class ConfigError(Exception):
    pass


# Every option openACE reads, per section type. The installer imports these (REL-02) to warn about
# options this version does not use; openace.py reads them and sweeps everything else.
MAIN_KEYS = ("printer_adapter", "max_virtual_tools", "own_tool_commands", "stock_temp_policy",
             "temp_tolerance", "inventory_publication", "moonraker_url", "ready_band_c", "standby_temp",
             "job_poll_interval", "sensor_fallback_hz", "allow_unsupported_adapter",
             "shutdown_stop_deadline", "change_tool_macro", "park_macro", "home_macro",
             "purge_macro", "wipe_macro", "mount_hall", "mount_hall_band", "feed_retry_mm",
             "adaptive_timeout_s", "adaptive_probe_s", "adaptive_attempts", "adaptive_corrections",
             "adaptive_backoff_mm", "adaptive_clearance_mm", "adaptive_travel_mm",
             "load_attempts", "load_verify_fraction", "unload_attempts",
             "hub_spring_mm", "preclear_mm", "retract_mm", "hub_margin_mm", "hub_backoff_step_mm",
             "shared_stall_band_mm", "withdraw_step_mm", "rest_withdraw_fraction", "runout_purge_mm",
             "tip_identify_push_mm", "tip_identify_moved_mm", "tip_identify_step_mm",
             "assisted_reverse_step_mm", "fast_load_speed", "fast_load_fraction", "feed_to_sensor_mm",
             "hold_resume_commands")
HEAD_KEYS = ("extruder", "feed", "toolhead_sensor", "nozzle", "dock_sensor", "capture_mm",
             "capture_step_mm", "extruder_index", "sensor_to_nozzle_mm", "purge_multiplier")
UNIT_KEYS = ("generation", "usb_serial", "usb_path", "slots", "assist_mode",
             "stop_survives_disconnect", "feed_speed", "retract_speed", "max_feed_mm")
PATH_KEYS = ("path_clear_mm", "unload_mode", "feeder_hold_mm", "feeder_to_inlet_mm")
SECTION_KEYS = {"openace": MAIN_KEYS, "openace_head": HEAD_KEYS, "openace_unit": UNIT_KEYS,
                "openace_path": PATH_KEYS}


@dataclass
class OpenACEConfig:
    printer_adapter: str
    max_virtual_tools: int = 32
    # `auto` (default): take over T<n> when the vendor's tool commands are recognised and nothing else
    # owns the names (a target may decline automatic takeover); `true` forces, `false` opts out.
    own_tool_commands: str = "auto"
    stock_temp_policy: str = "standard"
    temp_tolerance: int = D.TEMP_TOLERANCE
    inventory_publication: str = "auto"
    moonraker_url: str = "http://127.0.0.1:7125"
    feed_retry_mm: int = D.FEED_RETRY_MM
    adaptive_timeout_s: float = 1800.0
    adaptive_probe_s: float = 30.0
    adaptive_attempts: int = 300
    adaptive_corrections: int = 30
    adaptive_backoff_mm: int = 20
    adaptive_clearance_mm: int = 3000
    adaptive_travel_mm: int = D.ADAPTIVE_TRAVEL_MM
    load_attempts: int = 5
    load_verify_fraction: float = 0.3
    unload_attempts: int = 5
    standby_temp: float = 0.0
    ready_band_c: float = 2.0
    job_poll_interval: float = 2.0
    # DEPRECATED and ignored (operator 2026-09-22): both were development-time gates. Behaviour is
    # decided by live checks (macros registered, sensors present, units connected, slots occupied).
    # They are still parsed so an existing configuration boots; a warning names them once.
    sensor_fallback_hz: float = 0.0
    # How long a shutdown waits, in reactor steps, for its stops to reach the wire (R39).
    shutdown_stop_deadline: float = 1.0
    # Installation geometry and operating policy: how the ACE hub is
    # fitted to THIS machine and how far/fast the coordinator moves filament. Defaults are the values
    # that were literals in the coordinator; none of them enters the learned-clearance fingerprint.
    hub_spring_mm: int = D.HUB_SPRING_MM            # the hub merger's spring travel a retreating filament must clear
    preclear_mm: int = D.PRECLEAR_MM              # unknown-position recovery: each source's identifying withdrawal (> hub_spring_mm)
    retract_mm: int = D.RETRACT_MM              # the normal full rollback of a departing filament
    hub_margin_mm: int = D.HUB_MARGIN_MM        # RB-25: back-off from a hub stall / stop short of the hub
    hub_backoff_step_mm: int = D.HUB_BACKOFF_STEP_MM  # RB-25: occupant step when the incoming one is still blocked
    shared_stall_band_mm: int = D.SHARED_STALL_BAND_MM  # RB-26: two slots' stalls this close: the shared tube
    withdraw_step_mm: int = D.WITHDRAW_STEP_MM  # RB-25: longest single reverse command of a measured withdrawal
    rest_withdraw_fraction: float = D.REST_WITHDRAW_FRACTION  # RB-25: share of a to-rest withdrawal commanded
    runout_purge_mm: int = 100                  # extruded at the purge position after a spool runs out, to clear the tail
    # RB-28 P1 (identify filament openACE did not load): a slow measured push and pull of this length
    # per route, in steps of `tip_identify_step_mm`; a direction "stalled" under `tip_identify_moved_mm`.
    # Starting values; hardware check HW1 sets them (the push stays >= the threshold + 10 mm).
    tip_identify_push_mm: int = 20
    tip_identify_moved_mm: int = 5
    tip_identify_step_mm: int = 5
    assisted_reverse_step_mm: int = D.ASSISTED_REVERSE_STEP_MM # one extruder reverse step with rollback assist (bounded by the target's retract contract)
    fast_load_speed: int = D.FAST_LOAD_SPEED         # mm/s for the first leg of a load over a remembered route (0 = off)
    fast_load_fraction: float = D.FAST_LOAD_FRACTION   # that leg covers this fraction of the remembered arrival distance
    feed_to_sensor_mm: int = D.FEED_TO_SENSOR_MM      # the most a sensor-guided feed may command (> feed_retry_mm)
    # Macro names the printer adapter calls. None =
    # UNSET: the printer adapter's `target_defaults()` supplies the machine's own entry points
    # (openace/binding/target.py); an operator whose vendor spells a macro differently corrects it here.
    # No printer's names are defaults of the general model.
    change_tool_macro: Optional[str] = None
    park_macro: Optional[str] = None
    purge_macro: Optional[str] = None
    home_macro: Optional[str] = None
    wipe_macro: Optional[str] = None
    # Mount evidence: the object whose `Raw` says a tool is gripped and the
    # inclusive band accepted. None = unset, the target's default applies.
    mount_hall: Optional[str] = None
    mount_hall_band: Optional[tuple] = None
    # RB-14 / REL-02: extra commands a screen sends to resume a start-up hold, comma separated. Empty by
    # default: a screen marks its own resume macro with `variable_openace_hold_resume: True` instead,
    # and openACE names no screen's commands. A user may still list one here.
    hold_resume_commands: tuple = ()


@dataclass
class HeadConfig:
    id: str
    extruder: str
    toolhead_sensor: Optional[str] = None
    nozzle: float = 0.4
    dock_sensor: Optional[str] = None      # ZR-Ultra `docked<n>`: selection evidence (R3)
    # Capture: inlet switch to gear nip plus margin, operator-measured, whole
    # millimetres; 0 = unset, and a sensor-guided load on this head is refused by name. The step is the
    # largest COMMANDED relative displacement between the ACE and the extruder, 1..10.
    capture_mm: int = 0
    capture_step_mm: int = CAPTURE_STEP_DEFAULT_MM
    # Separation batch C: the physical extruder index the printer target names this head by; None =
    # derived from the extruder name (AFC convention). Explicit indices must be a permutation of
    # 0..heads-1: tool-command takeover scans T0..T<heads-1>, and a sparse or duplicate index would
    # inherit that assumption silently.
    extruder_index: Optional[int] = None
    # PURGE-02: the measured length from the head sensor's trigger to first plastic, 10..150; None =
    # not measured, and a load pushes the purge macro's `load_mm` instead.
    sensor_to_nozzle_mm: Optional[int] = None
    # PURGE-02 (owner, 2026-12-05): scales openACE's own computed purge on this head (outside a print,
    # or a print change the slicer's table does not cover); never the slicer's table purge. 0.01..10.
    # None = not set here; the printer target's default applies.
    purge_multiplier: Optional[float] = None


@dataclass
class UnitConfig:
    id: str
    generation: str
    usb_serial: Optional[str] = None
    usb_path: Optional[str] = None
    slots: int = 4
    assist_mode: str = "disabled"
    stop_survives_disconnect: bool = False
    feed_speed: int = 50
    retract_speed: int = 50
    max_feed_mm: int = 1500


def _boolean(section, key, value):
    text = str(value).strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    raise ConfigError("[%s] %s: %r is not a boolean" % (section, key, value))


def _band(section, key, value):
    """`lo, hi` as two finite numbers with lo <= hi."""
    parts = [p.strip() for p in str(value).split(",")]
    try:
        if len(parts) != 2:
            raise ValueError(value)
        lo, hi = float(parts[0]), float(parts[1])
    except ValueError:
        raise ConfigError("[%s] %s: %r is not 'low, high'" % (section, key, value))
    if not (lo == lo and hi == hi and abs(lo) != float("inf") and abs(hi) != float("inf")):
        raise ConfigError("[%s] %s: %r must be two finite numbers" % (section, key, value))
    if lo > hi:
        raise ConfigError("[%s] %s: low %s exceeds high %s" % (section, key, lo, hi))
    return (lo, hi)


# The printer target's extruder retract helper accepts 1..40 whole mm (openace_printer_base MAX_RETRACT_MM);
# an assisted reverse step beyond it would fail only after rollback assist had started.
MAX_TARGET_RETRACT_MM = 40


def _fraction(section, key, value, low, high):
    try:
        number = float(value)
        if not math.isfinite(number) or not low <= number <= high:
            raise ValueError(value)
    except (TypeError, ValueError):
        raise ConfigError("[%s] %s must be a finite number in %g..%g" % (section, key, low, high))
    return number


def _whole_mm(section, key, value, low, high):
    """A whole number of millimetres in `low..high`, refused by name otherwise. `Ace2Driver._move()`
    sends `int(length_mm)`, so a fraction here would silently command a different distance."""
    text = str(value).strip()
    try:
        number = int(text)
    except ValueError:
        raise ConfigError("[%s] %s: %r is not a whole number of millimetres" % (section, key, value))
    if not low <= number <= high:
        raise ConfigError("[%s] %s must be %d..%d mm, not %d" % (section, key, low, high, number))
    return number


def _choice(section, key, value, allowed):
    if value not in allowed:
        raise ConfigError("[%s] %s: %r is not one of %s" % (section, key, value, "|".join(allowed)))
    return value


def _adaptive_budget(key, value, low, high, integer=False):
    """Independent bounded budgets; no implicit ratio or truncation of counts."""
    try:
        if isinstance(value, bool):
            raise ValueError("boolean")
        number = int(str(value).strip()) if integer else float(value)
        if not low <= number <= high or not math.isfinite(number):
            raise ValueError("outside range")
    except (TypeError, ValueError, OverflowError):
        kind = "whole number" if integer else "finite number"
        raise ConfigError("[openace] %s must be a %s in %s..%s" % (key, kind, low, high))
    return number


def _optional_name(section, key, value):
    """An omitted option is None (the target default applies); an explicit blank is an error."""
    if value is None:
        return None
    if not str(value).strip():
        raise ConfigError("[%s] %s must name a macro or object; leave it out to use the printer adapter's "
                          "default" % (section, key))
    return str(value).strip()


def _command_names(section, key, value):
    """A comma-separated list of G-code command names, upper-cased; empty entries are dropped."""
    names = []
    for part in str(value or "").split(","):
        name = part.strip()
        if not name:
            continue
        if not all(c.isalnum() or c == "_" for c in name):
            raise ConfigError("[%s] %s: %r is not a G-code command name" % (section, key, name))
        names.append(name.upper())
    return tuple(names)


def parse_config(main: Dict[str, str], heads: Dict[str, Dict[str, str]], units: Dict[str, Dict[str, str]],
                 adapters=None):
    if "printer_adapter" not in main:
        raise ConfigError("[openace] printer_adapter is required%s"
                          % (" (%s)" % "|".join(sorted(adapters)) if adapters else ""))
    adapter = str(main["printer_adapter"]).strip()
    if adapters is not None and adapter not in adapters:
        raise ConfigError("[openace] printer_adapter: %r has no adapter module openace_adapter_%s.py "
                          "(discovered: %s)" % (adapter, adapter, ", ".join(sorted(adapters)) or "none"))
    cfg = OpenACEConfig(
        printer_adapter=adapter,
        max_virtual_tools=int(main.get("max_virtual_tools", 32)),
        own_tool_commands=_choice("openace", "own_tool_commands", main.get("own_tool_commands", "auto"),
                                  ("auto", "true", "false")),
        stock_temp_policy=_choice("openace", "stock_temp_policy", main.get("stock_temp_policy", "standard"),
                                  ("standard", "defer_same_head")),
        temp_tolerance=int(main.get("temp_tolerance", D.TEMP_TOLERANCE)),
        inventory_publication=_choice("openace", "inventory_publication", main.get("inventory_publication", "auto"),
                                      ("auto", "off")),
        moonraker_url=main.get("moonraker_url", "http://127.0.0.1:7125"),
        feed_retry_mm=_whole_mm("openace", "feed_retry_mm", main.get("feed_retry_mm", D.FEED_RETRY_MM), 0, 1199),
        adaptive_timeout_s=_adaptive_budget("adaptive_timeout_s", main.get("adaptive_timeout_s", 1800), 60, 7200),
        adaptive_probe_s=_adaptive_budget("adaptive_probe_s", main.get("adaptive_probe_s", 30), 1, 60),
        adaptive_attempts=_adaptive_budget("adaptive_attempts", main.get("adaptive_attempts", 300), 10, 1000, True),
        adaptive_corrections=_adaptive_budget("adaptive_corrections", main.get("adaptive_corrections", 30), 1, 100, True),
        adaptive_backoff_mm=_adaptive_budget("adaptive_backoff_mm", main.get("adaptive_backoff_mm", 20), 5, 50, True),
        adaptive_clearance_mm=_adaptive_budget("adaptive_clearance_mm", main.get("adaptive_clearance_mm", 3000), 100, 10000, True),
        adaptive_travel_mm=_adaptive_budget("adaptive_travel_mm", main.get("adaptive_travel_mm", D.ADAPTIVE_TRAVEL_MM), 100, 20000, True),
        load_attempts=_adaptive_budget("load_attempts", main.get("load_attempts", 5), 1, 20, True),
        load_verify_fraction=_fraction("openace", "load_verify_fraction",
                                       main.get("load_verify_fraction", 0.3), 0.0, 1.0),
        unload_attempts=_adaptive_budget("unload_attempts", main.get("unload_attempts", 5), 1, 20, True),
        standby_temp=float(main.get("standby_temp", 0.0)),
        ready_band_c=float(main.get("ready_band_c", 2.0)),
        job_poll_interval=float(main.get("job_poll_interval", 2.0)),
        sensor_fallback_hz=float(main.get("sensor_fallback_hz", 0.0)),
        shutdown_stop_deadline=float(main.get("shutdown_stop_deadline", 1.0)),
        change_tool_macro=_optional_name("openace", "change_tool_macro", main.get("change_tool_macro")),
        park_macro=_optional_name("openace", "park_macro", main.get("park_macro")),
        purge_macro=_optional_name("openace", "purge_macro", main.get("purge_macro")),
        home_macro=_optional_name("openace", "home_macro", main.get("home_macro")),
        wipe_macro=_optional_name("openace", "wipe_macro", main.get("wipe_macro")),
        mount_hall=_optional_name("openace", "mount_hall", main.get("mount_hall")),
        mount_hall_band=(None if main.get("mount_hall_band") is None
                         else _band("openace", "mount_hall_band", main.get("mount_hall_band"))),
        hub_spring_mm=_whole_mm("openace", "hub_spring_mm", main.get("hub_spring_mm", D.HUB_SPRING_MM), 0, 200),
        preclear_mm=_whole_mm("openace", "preclear_mm", main.get("preclear_mm", D.PRECLEAR_MM), 10, 500),
        retract_mm=_whole_mm("openace", "retract_mm", main.get("retract_mm", D.RETRACT_MM), 50, 3000),
        hub_margin_mm=_whole_mm("openace", "hub_margin_mm", main.get("hub_margin_mm", D.HUB_MARGIN_MM), 20, 300),
        hub_backoff_step_mm=_whole_mm("openace", "hub_backoff_step_mm",
                                      main.get("hub_backoff_step_mm", D.HUB_BACKOFF_STEP_MM), 5, 100),
        shared_stall_band_mm=_whole_mm("openace", "shared_stall_band_mm",
                                       main.get("shared_stall_band_mm", D.SHARED_STALL_BAND_MM), 1, 300),
        withdraw_step_mm=_whole_mm("openace", "withdraw_step_mm",
                                   main.get("withdraw_step_mm", D.WITHDRAW_STEP_MM), 50, 300),
        rest_withdraw_fraction=_fraction("openace", "rest_withdraw_fraction",
                                         main.get("rest_withdraw_fraction", D.REST_WITHDRAW_FRACTION), 0.8, 1.0),
        runout_purge_mm=_whole_mm("openace", "runout_purge_mm", main.get("runout_purge_mm", 100), 0, 300),
        tip_identify_push_mm=_whole_mm("openace", "tip_identify_push_mm", main.get("tip_identify_push_mm", 20), 10, 100),
        tip_identify_moved_mm=_whole_mm("openace", "tip_identify_moved_mm", main.get("tip_identify_moved_mm", 5), 1, 50),
        tip_identify_step_mm=_whole_mm("openace", "tip_identify_step_mm", main.get("tip_identify_step_mm", 5), 1, 20),
        assisted_reverse_step_mm=_whole_mm("openace", "assisted_reverse_step_mm",
                                           main.get("assisted_reverse_step_mm", D.ASSISTED_REVERSE_STEP_MM), 1, MAX_TARGET_RETRACT_MM),
        fast_load_speed=_whole_mm("openace", "fast_load_speed", main.get("fast_load_speed", D.FAST_LOAD_SPEED), 0, 200),
        fast_load_fraction=_fraction("openace", "fast_load_fraction", main.get("fast_load_fraction", D.FAST_LOAD_FRACTION), 0.1, 0.95),
        feed_to_sensor_mm=_whole_mm("openace", "feed_to_sensor_mm", main.get("feed_to_sensor_mm", D.FEED_TO_SENSOR_MM), 100, 5000),
        hold_resume_commands=_command_names("openace", "hold_resume_commands", main.get("hold_resume_commands")),
    )
    if cfg.preclear_mm <= cfg.hub_spring_mm:
        raise ConfigError("[openace] preclear_mm (%d) must exceed hub_spring_mm (%d): a withdrawal shorter than "
                          "the hub's spring travel proves nothing" % (cfg.preclear_mm, cfg.hub_spring_mm))
    if cfg.feed_retry_mm >= cfg.feed_to_sensor_mm:
        raise ConfigError("[openace] feed_retry_mm (%d) must be below feed_to_sensor_mm (%d)"
                          % (cfg.feed_retry_mm, cfg.feed_to_sensor_mm))
    if not math.isfinite(cfg.standby_temp) or cfg.standby_temp < 0:
        raise ConfigError("[openace] standby_temp must be finite and nonnegative")
    if cfg.tip_identify_push_mm < cfg.tip_identify_moved_mm + 10:
        raise ConfigError("[openace] tip_identify_push_mm (%d) must be at least tip_identify_moved_mm (%d) + 10"
                          % (cfg.tip_identify_push_mm, cfg.tip_identify_moved_mm))
    if not 1 <= cfg.max_virtual_tools <= 256:
        raise ConfigError("[openace] max_virtual_tools must be 1..256")
    if not 2.0 <= cfg.job_poll_interval <= 60.0:
        raise ConfigError("[openace] job_poll_interval must be 2..60 seconds")
    if urlsplit(cfg.moonraker_url).scheme not in ("http", "https"):
        raise ConfigError("[openace] moonraker_url must be an http:// or https:// URL")
    if not heads:
        raise ConfigError("at least one [openace_head <id>] section is required")
    head_cfgs = []  # type: List[HeadConfig]
    for hid, v in heads.items():
        if "extruder" not in v:
            raise ConfigError("[openace_head %s] extruder is required" % hid)
        section = "openace_head %s" % hid
        if v.get("feed") is not None:
            # 2026-09-24: a head is ACE-fed when a slot is wired to it and external when none is, so
            # there is nothing left for this to declare -- and when it disagreed with the wiring the head
            # simply had no destination and nothing said why. Wire it instead: OPENACE_WIRE, at runtime.
            raise ConfigError("[%s] feed no longer exists: a head is ACE-fed when a slot is wired to it "
                              "(OPENACE_WIRE) and external when none is. Remove the option." % section)
        if not v.get("toolhead_sensor"):
            # RB-28 (owner, Q3): a head without a filament sensor is not supported. openACE never asks
            # a person what is in a head, and without a sensor nothing else can say.
            raise ConfigError("[%s] toolhead_sensor is required: openACE needs a filament sensor on "
                              "every head" % section)
        head_cfgs.append(HeadConfig(hid, v["extruder"],
                                    v.get("toolhead_sensor") or None, float(v.get("nozzle", 0.4)),
                                    v.get("dock_sensor") or None,
                                    _whole_mm(section, "capture_mm", v.get("capture_mm", 0), 0, 10 ** 6),
                                    _whole_mm(section, "capture_step_mm",
                                              v.get("capture_step_mm", CAPTURE_STEP_DEFAULT_MM),
                                              1, CAPTURE_STEP_MAX_MM),
                                    (None if v.get("extruder_index") is None
                                     else _whole_mm(section, "extruder_index", v.get("extruder_index"), 0, 15)),
                                    (None if v.get("sensor_to_nozzle_mm") is None
                                     else _whole_mm(section, "sensor_to_nozzle_mm",
                                                    v.get("sensor_to_nozzle_mm"), 10, 150)),
                                    (None if v.get("purge_multiplier") is None
                                     else _fraction(section, "purge_multiplier", v.get("purge_multiplier"),
                                                    0.01, 10.0))))
    _check_physical_indices(head_cfgs)
    unit_cfgs = []  # type: List[UnitConfig]
    for uid, v in units.items():
        gen = _choice("openace_unit %s" % uid, "generation", v.get("generation", "ace2"), ("ace", "ace2"))
        if not v.get("usb_serial") and not v.get("usb_path"):
            raise ConfigError("[openace_unit %s] usb_serial or usb_path is required" % uid)
        unit_cfgs.append(UnitConfig(
            uid, gen, v.get("usb_serial") or None, v.get("usb_path") or None, int(v.get("slots", 4)),
            # Buffer (feed) assist is how an ACE 2 loads at all, and on an ACE 1 it keeps the buffer fed
            # while a print pulls (owner 2026-11-28; the stock firmware and nearly every other ACE 1
            # driver run it). The default for both generations; an explicit value always wins.
            _choice("openace_unit %s" % uid, "assist_mode", v.get("assist_mode", "buffer"),
                    ("disabled", "device_bounded", "buffer")),
            _boolean("openace_unit %s" % uid, "stop_survives_disconnect",
                     v.get("stop_survives_disconnect", "false")),
            int(v.get("feed_speed", 50)), int(v.get("retract_speed", 50)),
            int(v.get("max_feed_mm", 1500))))
    by_id = {u.id: u for u in unit_cfgs}
    for unit in unit_cfgs:
        if unit.assist_mode == "buffer" and unit.stop_survives_disconnect:
            raise ConfigError("buffer regulation does not establish stop_survives_disconnect")
    return cfg, head_cfgs, unit_cfgs


def _check_physical_indices(head_cfgs):
    """Every head resolves to a physical index (declared, or derived from an extruder/extruderN name),
    the indices are unique, and together they are exactly 0..heads-1 (tool-command takeover and the
    T0..T<n-1> scan assume that; a sparse layout is refused rather than inherited silently)."""
    from ..model.topology import derived_extruder_index
    indices = {}
    for h in head_cfgs:
        index = h.extruder_index if h.extruder_index is not None else derived_extruder_index(h.extruder)
        if index is None:
            raise ConfigError("[openace_head %s] extruder %r does not follow the extruder/extruderN naming; "
                              "set extruder_index" % (h.id, h.extruder))
        if index in indices:
            raise ConfigError("[openace_head %s] extruder_index %d is already used by head %s"
                              % (h.id, index, indices[index]))
        indices[index] = h.id
    expected = set(range(len(head_cfgs)))
    if set(indices) != expected:
        raise ConfigError("the heads' physical extruder indices are %s but must be exactly 0..%d (tool "
                          "commands T0..T%d are taken over by index)"
                          % (sorted(indices), len(head_cfgs) - 1, len(head_cfgs) - 1))


def build_topology(heads: List[HeadConfig], units: List[UnitConfig]) -> Topology:
    return Topology({h.id: Head(h.id, h.extruder, h.toolhead_sensor, h.extruder_index) for h in heads},
                    {u.id: Unit(u.id, u.generation,
                                "usb_serial:%s" % u.usb_serial if u.usb_serial else "usb_path:%s" % u.usb_path,
                                u.slots) for u in units})


def parse_paths(sections, units):
    """Source-local measured distance from the qualified inlet-clear edge; never infer a default."""
    result = {}
    for source, options in sections.items():
        parts = source.split(":")
        try:
            unit, slot = parts[0], int(parts[1])
            if len(parts) != 2 or unit not in units or not 0 <= slot < units[unit].slots:
                raise ValueError()
        except (ValueError, IndexError):
            raise ConfigError("[openace_path %s] must name a configured unit:slot" % source)
        key = "%s:%d" % (unit, slot)
        if key in result:
            raise ConfigError("duplicate source path %s" % key)
        if "path_clear_mm" not in options or set(options) - {"path_clear_mm", "unload_mode"}:
            raise ConfigError("[openace_path %s] requires path_clear_mm and optional unload_mode (path sensors unqualified)" % source)
        if options.get("unload_mode", "pairs") not in ("pairs", "rollback_assist"):
            raise ConfigError("[openace_path %s] unload_mode must be pairs or rollback_assist" % source)
        result[key] = _whole_mm("openace_path " + source, "path_clear_mm", options["path_clear_mm"], 1, 5000)
    return result


def parse_unload_modes(sections, units):
    """Explicit per-source choice; existing paths retain qualified paired reversal."""
    parse_paths(sections, units)
    return {"%s:%d" % (source.split(":")[0], int(source.split(":")[1])):
            options.get("unload_mode", "pairs") for source, options in sections.items()}
