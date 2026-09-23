"""ACE (V1) FilamentUnit driver: the same interface, the same state machine, a different identity story.

Only two things differ from ACE 2, and both are about identity rather than motion:

  * V1 has no `discover_device`/UID command, so the ONLY stable identifier is the USB serial number the
    port exposes. A V1 unit on a port with no serial number cannot be re-identified after a re-plug, so
    openACE refuses to bind it rather than trusting a device path (`design.md:44`).
  * `get_info` carries the model and firmware, which are recorded for the acceptance matrix but are not
    an identity: two identical units report the same strings.

Request-id handling lives in the transport for both generations: V1's codec refuses an id whose payload
CRC collides with the frame-start marker, and the transport reallocates. Encoding never mutates an id.

**ACE V1 hardware is not available.** Everything below is exercised against a simulated device only, and
every V1 row in `docs/testing/phase3-acceptance.md` stays pending until a unit exists to test on.
"""
from typing import Callable

from .ace2 import Ace2Config, Ace2Driver, OpenReport, UnitIdentity
from .status import normalize_v1


class Ace1Config(Ace2Config):
    pass


class Ace1Driver(Ace2Driver):
    supports_motion_telemetry = False
    requires_buffer_assist = False
    # V1 has no hardware evidence for ACE2's lost-early-stop setup race, so it gets the common
    # two-sample quiet confirmation but never the ACE2-only delayed duplicate stop.
    delayed_stop_guard = False
    supports_rollback_assist = False
    def __init__(self, *args, **kwargs):
        Ace2Driver.__init__(self, *args, **kwargs)
        # V1 replies carry a subset of the fields V2 does, and an omitted field must stay unknown
        # rather than defaulting to a reassuring value (R10).
        self._normalize = normalize_v1

    def _identify(self, on_done: Callable[[OpenReport], None]) -> None:
        if not self._usb_serial and not self._location_bound:
            self._finish_open(on_done, OpenReport(
                False, "unit %s: ACE (V1) exposes no firmware UID, and this port reports no USB serial "
                       "number, so the unit cannot be re-identified after a reconnect. Bind it with "
                       "usb_serial: in [openace_unit %s], or with usb_path: if binding the PORT is "
                       "what you want." % (self.unit_id, self.unit_id)))
            return

        def after_status(result):
            if not result.ok:
                self._finish_open(on_done, OpenReport(
                    False, "status read failed: %s" % (result.error or result.response.msg)))
                return
            self._apply_status(result.response.result)
            self._finish_open(on_done, OpenReport(True, "", self.identity))

        def after_info(result):
            if not result.ok:
                self._finish_open(on_done, OpenReport(False, "get_info failed: %s" % result.error))
                return
            info = self._mapping(result, "get_info", on_done)
            if info is None:
                return
            identity = UnitIdentity((0, 0, 0), str(info.get("firmware", "")),
                                    str(info.get("boot_version", "")), self._usb_serial)
            if not self._accept_identity(identity, on_done):
                return
            self._request("get_status", {}, after_status, on_done)

        self._request("get_info", {}, after_info, on_done)
