"""Generation-specific status normalisers (R10, R23).

A status field openACE did not understand is **unknown**, and unknown is never idle. That distinction is
the whole point of this module: "the slot is not reported as moving" and "the slot is reported as not
moving" look identical in a dict lookup with a default, and only the second may confirm a stop.

**The two generations report motion differently, and the evidence says so.**

  * **V2** -- `openace/protocol/v2.py:_decode_status`, ported in phase 1 from
    `multiace@c4365cb:multiace/klipper/extras/ace_protocol_v2.py`, decodes a per-slot `slot_status` from
    `SLOT_STATES` plus a filament state from `FILAMENT_STATES`, and pads slots the device did not
    describe. openACE change: a padded slot is `unknown`, not `empty`/`ready`, because "the device did
    not report this slot" is not an observation about it.
  * **V1 carries no per-slot motion field at all.** The pinned ACEResearch emulator
    (`emulator/main.py:process_frame`, commit `d7145cf57ede717a8d92506ea8acc05371e99e26`, copied into
    `tests/fixtures/v1/aceresearch_get_status.json`) answers with slots of exactly
    `{index, status, sku, type, color, rfid}` -- `status` is the FILAMENT state, and there is no
    `slot_status`. multiACE reads V1 the same way. So V1 motion is resolved from the UNIT-level
    `status`: `ready` means nothing on the unit is moving, and each slot is therefore known idle;
    `busy` means something is moving but not which slot, so a slot's own motion stays unknown; anything
    else is unknown. That is the V1 equivalent R23 asks for, and it is an inference the device's own
    words support, not a guess about a field that is missing.

V2 presence comes only from its numeric filament enumeration: 0 is empty, 1 is present
but unidentified (observed with a non-RFID spool on ACE 2 firmware V1.1.31), 2 is identified,
and 3 is identifying. V1 retains its existing word-based interpretation. Firmware identification
is independent of an operator-configured material identity.

Nothing here raises. These functions run inside a reactor callback on a device's reply, so a malformed
document has to become `unknown` rather than an exception that unwinds the transport.
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..interfaces.types import SpoolTag

UNKNOWN = "unknown"

# Motion, normalised. `unknown` is a first-class value and is NOT idle.
IDLE = "idle"
FEEDING = "feeding"
RETRACTING = "retracting"
ASSISTING = "assisting"
ERROR = "error"

# The per-slot vocabulary V2 decodes into, mapped to the normalised motion above.
_MOTION = {
    "ready": IDLE,
    "feeding": FEEDING,
    "rollback": RETRACTING,
    "assisting": ASSISTING,
    "rollback_assisting": ASSISTING,
    "preloading": FEEDING,
    # Deliberately NOT idle: a unit busy upgrading its firmware is not a unit that has stopped.
    "upgrading": UNKNOWN,
    "feed_error": ERROR,
    "rollback_error": ERROR,
    "assist_error": ERROR,
    "preload_error": ERROR,
    "stuck_error": ERROR,
    "tangled_error": ERROR,
    "motor_error": ERROR,
}
MOVING = (FEEDING, RETRACTING, ASSISTING)

# V1 filament vocabulary; V2 uses its numeric enumeration.
_PRESENT = {"empty": False, "ready": True, "identified": True, "identifying": True}


@dataclass(frozen=True)
class SlotStatus:
    index: int
    present: Optional[bool]          # None = the device did not say
    motion: str                      # idle | feeding | retracting | assisting | error | unknown
    motion_word: str                 # the motion word, not the filament enumeration
    firmware_identified: bool = False
    filament_state: Optional[int] = None
    filament_word: Optional[str] = None
    tag: Optional[SpoolTag] = None

    @property
    def known_idle(self) -> bool:
        """The device REPORTED not moving. Absence of a report is not this."""
        return self.motion == IDLE

    @property
    def moving(self) -> bool:
        return self.motion in MOVING


@dataclass(frozen=True)
class UnitStatus:
    slots: List[SlotStatus] = field(default_factory=list)
    busy: Optional[bool] = None      # None = unknown
    raw: Dict[str, Any] = field(default_factory=dict)

    def slot(self, index: int) -> SlotStatus:
        for entry in self.slots:
            if entry.index == index:
                return entry
        return SlotStatus(index, None, UNKNOWN, "absent")


def _unit_busy(result: Dict[str, Any]) -> Optional[bool]:
    status = result.get("status")
    if status == "busy":
        return True
    if status == "ready":
        return False
    return None


def _present_from(filament: Any) -> Optional[bool]:
    if not isinstance(filament, str):
        return None
    return _PRESENT.get(filament)          # an unrecognised word is "not stated", not "empty"


def _entry_for(entries: Any, index: int) -> Optional[Dict[str, Any]]:
    if not isinstance(entries, list):
        return None
    for candidate in entries:
        if not isinstance(candidate, dict):
            continue
        try:
            if int(candidate.get("index", -1)) == index:
                return candidate
        except (TypeError, ValueError):
            continue                        # a slot whose index is not a number describes no slot
    return None


def _tag(entry: Dict[str, Any], identified: bool) -> Optional[SpoolTag]:
    if not identified:
        return None
    def text(name):
        value = entry.get(name)
        return value if isinstance(value, str) else ""
    raw_id = entry.get("rfid")
    tag_id = raw_id if isinstance(raw_id, str) else ""
    color_value = entry.get("color")
    color = text("color")
    if isinstance(color_value, list) and len(color_value) >= 3 \
            and all(type(v) is int and 0 <= v <= 255 for v in color_value[:3]):
        color = "#%02X%02X%02X" % tuple(color_value[:3])
    detail = dict((k, entry[k]) for k in ("rfid", "sku", "type", "color")
                  if k in entry and isinstance(entry[k], (str, int, float, bool, type(None))))
    return SpoolTag(tag_id, text("sku"), text("type"), color, detail)


def normalize_v2(result: Any, slots: int = 4) -> UnitStatus:
    """ACE 2 `get_status`, already decoded into the V1 vocabulary by `openace/protocol/v2.py`."""
    if not isinstance(result, dict):
        return UnitStatus([SlotStatus(i, None, UNKNOWN, "malformed") for i in range(slots)])
    entries = result.get("slots")
    out = []  # type: List[SlotStatus]
    for index in range(slots):
        entry = _entry_for(entries, index)
        if entry is None:
            out.append(SlotStatus(index, None, UNKNOWN, "absent"))
            continue
        raw_state = entry.get("slot_status")
        motion = _MOTION.get(raw_state, UNKNOWN) if isinstance(raw_state, str) else UNKNOWN
        state = entry.get("filament_state")
        if type(state) is not int or entry.get("padded"):
            state = None
        word = entry.get("filament_word")
        word = word if isinstance(word, str) else None
        present = {0: False, 1: True, 2: True, 3: True}.get(state)
        identified = state == 2
        out.append(SlotStatus(index, present, motion, str(raw_state), identified,
                              state, word, _tag(entry, identified)))
    return UnitStatus(out, _unit_busy(result), result)


def normalize_v1(result: Any, slots: int = 4) -> UnitStatus:
    """ACE (V1) `get_status`: per-slot filament state, and motion only at the unit level.

    See the module docstring for the evidence. `slot_status` is honoured when a unit does report one --
    a firmware openACE has not seen may -- but its absence is the normal case and is not a fault.
    """
    if not isinstance(result, dict):
        return UnitStatus([SlotStatus(i, None, UNKNOWN, "malformed") for i in range(slots)])
    busy = _unit_busy(result)
    entries = result.get("slots")
    out = []  # type: List[SlotStatus]
    for index in range(slots):
        entry = _entry_for(entries, index)
        if entry is None:
            out.append(SlotStatus(index, None, UNKNOWN, "absent"))
            continue
        filament = entry.get("status")
        raw_state = entry.get("slot_status")
        if isinstance(raw_state, str):
            motion = _MOTION.get(raw_state, UNKNOWN)
            described = str(raw_state)
        elif busy is False:
            # The unit says it is ready, so nothing on it is moving -- including this slot.
            motion, described = IDLE, "unit:ready"
        elif busy is True:
            # Something is moving; the unit does not say which slot, so this one stays unknown.
            motion, described = UNKNOWN, "unit:busy"
        else:
            motion, described = UNKNOWN, "absent"
        identified = filament in ("ready", "identified")
        out.append(SlotStatus(index, _present_from(filament), motion, described,
                              identified, None,
                              filament if isinstance(filament, str) else None, _tag(entry, identified)))
    return UnitStatus(out, busy, result)


NORMALIZERS = {"ace2": normalize_v2, "ace": normalize_v1}
