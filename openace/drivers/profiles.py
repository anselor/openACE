"""Declared differences between ACE protocol generations.

The runtime contains no generation switches.  A profile supplies facts and two small strategies:
identity establishment and confirmed-stop sequencing.
"""
from dataclasses import dataclass
from typing import Any, Callable, Optional, Tuple

from .status import normalize_v1, normalize_v2
from .stop_engine import DelayedDuplicateStops, QuietStops


@dataclass(frozen=True)
class UnitIdentity:
    uid: Tuple[int, int, int]
    firmware: str
    boot: str
    usb_serial: Optional[str] = None

    def key(self) -> str:
        """What this identity can be compared BY, or "none" when it can be compared by nothing.

        A location-bound unit (`usb_path:`) legitimately has neither a firmware UID nor an adapter
        serial, and "serial:" -- an empty serial with a confident prefix -- would compare equal to
        every other such unit. "none" says what is true: this identity distinguishes nothing.
        """
        if any(self.uid):
            return "uid:%08x%08x%08x" % self.uid
        return "serial:%s" % self.usb_serial if self.usb_serial else "none"


@dataclass(frozen=True)
class HumidityReading:
    """What hardware run H1 establishes about a unit's humidity reading (DRY-01 §0, T26): which message
    pairs the box temperature with the AHT20's RH (`status`: GET_STATUS fields 3/4; `env`: GET_TEMP's env
    pair), the size of one RH step in %, how many fresh readings a trend needs, and the size of one
    temperature step in C (DRY-02 §2; appended last, so positional constructors keep working; whole C,
    the conservative reading, when left out). A code constant, never a printer.cfg option."""
    source: str
    resolution_rh: float
    min_samples: int
    resolution_c: float = 1.0


@dataclass
class OpenReport:
    ok: bool
    reason: str = ""
    identity: Optional[UnitIdentity] = None


class Ace2Identity:
    def identify(self, runtime, on_done):
        def after_status(result):
            if not result.ok:
                runtime._finish_open(on_done, OpenReport(
                    False, "status read failed: %s" % (result.error or result.response.msg)))
                return
            runtime._apply_status(result.response.result)
            runtime._finish_open(on_done, OpenReport(True, "", runtime.identity))

        def after_info(result, uid):
            if not result.ok:
                runtime._finish_open(on_done, OpenReport(False, "get_info failed: %s" % result.error))
                return
            info = runtime._mapping(result, "get_info", on_done)
            if info is None:
                return
            identity = UnitIdentity(uid, str(info.get("firmware", "")),
                                    str(info.get("boot_version", "")), runtime._usb_serial)
            if runtime._accept_identity(identity, on_done):
                runtime._request("get_status", {}, after_status, on_done)

        def after_discover(result):
            if not result.ok:
                runtime._finish_open(on_done, OpenReport(
                    False, "unit %s: discover_device failed (%s); openACE will not bind a unit it cannot "
                           "identify" % (runtime.unit_id, result.error or result.response.msg)))
                return
            got = runtime._mapping(result, "discover_device", on_done)
            if got is None:
                return
            uid = runtime._uid(got, on_done)
            if uid is None:
                return
            if not any(uid) and not runtime._usb_serial and not runtime._location_bound:
                runtime._finish_open(on_done, OpenReport(
                    False, "unit %s: the device reports no firmware UID and the port exposes no USB "
                           "serial number, so its identity cannot be verified across a reconnect. Bind "
                           "it with usb_path: in [openace_unit %s] if binding the PORT is what you want."
                           % (runtime.unit_id, runtime.unit_id)))
                return
            runtime._request("get_info", {}, lambda r: after_info(r, uid), on_done)

        runtime._request("discover_device", {}, after_discover, on_done)


class Ace1Identity:
    def identify(self, runtime, on_done):
        if not runtime._usb_serial and not runtime._location_bound:
            runtime._finish_open(on_done, OpenReport(
                False, "unit %s: ACE (V1) exposes no firmware UID, and this port reports no USB serial "
                       "number, so the unit cannot be re-identified after a reconnect. Bind it with "
                       "usb_serial: in [openace_unit %s], or with usb_path: if binding the PORT is what "
                       "you want." % (runtime.unit_id, runtime.unit_id)))
            return

        def after_status(result):
            if not result.ok:
                runtime._finish_open(on_done, OpenReport(
                    False, "status read failed: %s" % (result.error or result.response.msg)))
                return
            runtime._apply_status(result.response.result)
            runtime._finish_open(on_done, OpenReport(True, "", runtime.identity))

        def after_info(result):
            if not result.ok:
                runtime._finish_open(on_done, OpenReport(False, "get_info failed: %s" % result.error))
                return
            info = runtime._mapping(result, "get_info", on_done)
            if info is None:
                return
            identity = UnitIdentity((0, 0, 0), str(info.get("firmware", "")),
                                    str(info.get("boot_version", "")), runtime._usb_serial)
            if runtime._accept_identity(identity, on_done):
                runtime._request("get_status", {}, after_status, on_done)

        runtime._request("get_info", {}, after_info, on_done)


@dataclass(frozen=True)
class AceProfile:
    model_name: str
    generation: str
    experimental: bool
    normalize: Callable
    measures_travel: bool
    assist_rollback: bool
    assist_required_while_loading: bool
    recovers_errors: bool
    rfid: bool
    dryer: bool
    counter_sampling: bool
    stop_strategy: Any
    identity: Any
    unloaded_probe_firmware: Tuple[str, ...] = ()
    dryer_limits: Optional[Tuple[int, int, int]] = None    # (min C, max C, max minutes) when controllable
    dryer_humidity: bool = False          # the unit reports its box humidity (humidity drying possible)
    # H1's outcome; None until H1 has passed, which keeps humidity drying on its time fallback (§1.4).
    humidity_reading: Optional[HumidityReading] = None
    feeds_unflagged: bool = False         # a feed on a slot read as empty is accepted (ACE 2: live 2026-11-27)


ACE2 = AceProfile("ACE 2", "ace2", False, normalize_v2, True, True, True, True, True, True, True,
                  DelayedDuplicateStops, Ace2Identity(), ("V1.1.31",), dryer_limits=(15, 65, 1440),
                  dryer_humidity=True, feeds_unflagged=True)
ACE1 = AceProfile("ACE 1", "ace", True, normalize_v1, False, False, False, False, True, True, False,
                  QuietStops, Ace1Identity())
