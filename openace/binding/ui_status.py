"""`openace_ui`: the compact, event-driven status a touchscreen subscribes to.

Contract: docs/contracts/wmplus-status-v1/README.md. This object changes only when something a screen
draws changes -- no timestamps, counters or diagnostics -- so a subscriber receives the initial state
and then deltas, and nothing needs to poll the full `openace` status (measured 2026-11-27: building
that status for every reader saturated the printer's controller).

`build_ui` is pure: plain inputs in, a JSON-safe dict out, so the fixtures in the contract directory
are exactly what this code produces.
"""
import re
from typing import Dict, Iterable, Optional

from ..model.loaded import Evidence, FilamentIdentity, HeadLoad
from ..model.topology import Destination

SCHEMA = 1

_OPERATION = (
    (re.compile(r"^select T(\d+)$"), "select"),
    (re.compile(r"^unload (\S+)$"), "unload"),
    (re.compile(r"^(?:openace_)?load_direct (\S+)$"), "load_direct"),
    (re.compile(r"^purge (\S+)$"), "load_direct"),
)

# Stage of a paused change -> the stable code a screen branches on. Never parse `message`.
ATTENTION_CODES = {
    "feed": "feed_failed", "capture": "feed_failed", "assist": "feed_failed", "finish_load": "feed_failed",
    "unload": "unload_stuck", "runout": "runout", "tangle": "tangle", "slot_empty": "slot_empty", "printer": "printer_error", "internal": "operation_failed", "attribution": "unknown_filament", "heat": "heater_not_ready",
    "park": "toolhead_not_ready", "select_head": "toolhead_not_ready", "persist": "storage_failed",
}


def user_text(text, unit_ids, head_ids) -> str:
    """Internal ids in a message a person will read, reworded with the numbers they use (owner,
    2026-11-27: "favor 1-based index for communications"): `h1<-ace0:1` -> "Head 2 from ace0 slot 2",
    `ace0:1` -> "ace0 slot 2", `slots [0, 1]` -> "slots 1, 2", `h1` -> "Head 2". Structured fields and
    commands keep their real ids; a `SLOT=1` inside the text is a command argument and is left alone."""
    text = str(text or "")
    heads = {h: i + 1 for i, h in enumerate(sorted(head_ids))}
    units = "|".join(re.escape(u) for u in sorted(unit_ids, key=len, reverse=True))
    names = "|".join(re.escape(h) for h in sorted(heads, key=len, reverse=True))
    if units:
        if names:
            text = re.sub(r"\b(%s)<-(%s):(\d+)\b" % (names, units),
                          lambda m: "Head %d from %s slot %d" % (heads[m.group(1)], m.group(2), int(m.group(3)) + 1), text)
        text = re.sub(r"\bslot (%s):(\d+)\b" % units, lambda m: "%s slot %d" % (m.group(1), int(m.group(2)) + 1), text)
        text = re.sub(r"\b(%s):(\d+)\b" % units, lambda m: "%s slot %d" % (m.group(1), int(m.group(2)) + 1), text)
    text = re.sub(r"\bslots \[([\d, ]+)\]",
                  lambda m: "slot%s %s" % ("s" if "," in m.group(1) else "",
                                           ", ".join(str(int(n) + 1) for n in m.group(1).split(",") if n.strip())), text)
    if names:
        text = re.sub(r"(?<![=\w])(?:head )?(%s)(?![\w=<])" % names, lambda m: "Head %d" % heads[m.group(1)], text)
    return text


def same_filament_source(source: str, wiring, identities, presence) -> Optional[str]:
    """Another slot feeding the same head that holds the same filament as `source` -- same maker,
    material and colour -- and reads present: the one endless spool continues on (owner, 2026-11-27).
    None when there is none, or when `source` has no maker/material/colour to compare."""
    def signature(key):
        ident = identities.get(key)
        if ident is None:
            return None
        parts = tuple(str(getattr(ident, f, "") or "").strip().lower() for f in ("vendor", "material", "color"))
        return parts if all(parts) else None
    wanted = signature(source)
    if wanted is None or ":" not in source:
        return None
    unit_id, slot = source.split(":")
    head = wiring.get((unit_id, int(slot)))
    for (unit, index), fed in sorted(wiring.items()):
        key = "%s:%d" % (unit, index)
        if fed == head and key != source and presence.get(key) is True and signature(key) == wanted:
            return key
    return None


def source_key(d: Optional[Destination]) -> Optional[str]:
    """The one spelling of a source: `ace0:1` for an ACE slot, `external:h0` for a hand-fed head."""
    if d is None:
        return None
    return "external:%s" % d.head if d.is_direct else "%s:%d" % (d.unit, d.slot)


def _filament(ident: Optional[FilamentIdentity]) -> dict:
    if ident is None:
        return {"material": "", "color": "", "name": "", "vendor": "", "temp": 0}
    return {"material": ident.material or "", "color": ident.color or "",
            "name": ident.display_name() or "", "vendor": ident.vendor or "",
            "temp": int(ident.nozzle_temp or 0)}


def _busy(operation: Optional[str], tools: Dict[int, Destination]) -> Optional[dict]:
    if not operation:
        return None
    for pattern, kind in _OPERATION:
        match = pattern.match(operation)
        if not match:
            continue
        if kind == "select":
            tool = int(match.group(1))
            d = tools.get(tool)
            return {"kind": kind, "head": d.head if d else None, "source": source_key(d), "tool": tool}
        return {"kind": kind, "head": match.group(1), "source": None, "tool": None}
    return {"kind": "other", "head": None, "source": None, "tool": None}


def _head(head_id: str, feed: str, load: HeadLoad, sensor: Optional[bool],
          identities: Dict[str, FilamentIdentity]) -> dict:
    ident = load.identity
    if load.state == "loaded":
        state = "loaded"
    elif load.state == "empty":
        state = "empty"
    elif load.moving and load.destination is not None:
        state = "in_transit"
    else:
        state = "unknown"
    source = source_key(load.destination) if state in ("loaded", "in_transit") else None
    if ident is None and source is not None:
        key = head_id if load.destination.is_direct else "%s:%d" % (load.destination.unit, load.destination.slot)
        ident = identities.get(key)
    # What the backend will accept for this head now. `in_transit` never enables an action that needs
    # empty or loaded; a corrective unload is the one thing offered.
    ace_source = load.destination is not None and not load.destination.is_direct
    # A loaded record whose head sensor reads clear is not unloadable as recorded; openACE settles
    # that itself at the next operation. Whether the record is "verified" this session is NOT part of
    # the answer: openACE corroborates a remembered load against the sensor when the unload starts.
    can = (["unload"] if ace_source and (state == "in_transit" or (state == "loaded" and sensor is not False))
           else [])
    row = {"id": head_id, "feed": feed, "state": state, "source": source, "sensor": sensor, "can": can}
    row.update(_filament(ident if source is not None else None))
    return row


def build_ui(session: str, config_revision: int, store, operation: Optional[str], job_active: bool,
             paused: Optional[dict], connected: Dict[str, bool], presence: Dict[str, Optional[bool]],
             sensors: Dict[str, Optional[bool]], identities: Dict[str, FilamentIdentity],
             dryer_units: Iterable[str] = (), alerts: Iterable[dict] = (),
             job_tools: Optional[Dict[int, Destination]] = None, editor_revision: int = 0,
             spent: Iterable[str] = ()) -> dict:
    """Everything except `revision`, which the publisher owns."""
    topo = store.topology
    tools = dict(store.default_map.assigned())
    loads = store.loaded.all()
    hand = {h for h, l in loads.items()
            if l.state == "loaded" and l.destination is not None and l.destination.is_direct}
    dryers = set(dryer_units)

    units = []
    for unit in sorted(topo.units.values(), key=lambda u: u.id):
        up = bool(connected.get(unit.id))
        slots = []
        for index in range(unit.slots):
            key = "%s:%d" % (unit.id, index)
            row = {"index": index, "present": presence.get(key) if up else None,
                   "head": topo.wiring.get((unit.id, index))}
            # A slot that reads empty holds nothing, so it shows nothing: the last filament's details
            # stay on record only as the default when editing (owner, 2026-11-27: showing them "would
            # be kind of a lie"). They are shown again when the slot has filament.
            row.update(_filament(None if row["present"] is False else identities.get(key)))
            slots.append(row)
        units.append({"id": unit.id, "name": store.unit_names.get(unit.id, unit.id),
                      "connected": up, "dryer": unit.id in dryers, "slots": slots})

    heads = [_head(h.id, topo.feed(h.id), loads.get(h.id, HeadLoad.unknown()), sensors.get(h.id), identities)
             for h in sorted(topo.heads.values(), key=lambda h: h.id)]

    tool_rows = {}
    for tool, d in sorted(tools.items()):
        row = {"head": d.head, "source": source_key(d)}
        blocked = None
        if not d.is_direct:
            if d.head in hand:
                blocked = "head_hand_loaded"
            elif not connected.get(d.unit):
                blocked = "unit_disconnected"
            elif presence.get("%s:%d" % (d.unit, d.slot)) is False:
                blocked = "slot_empty"
        if blocked:
            row["blocked"] = blocked           # omitted when the route is usable
        tool_rows[str(tool)] = row

    # During a print a selection resolves through the job's map, which can differ from the
    # configured one; a pause names the source the PRINT was using (WM+ review, 2026-11-27).
    active = dict(job_tools) if job_active and job_tools is not None else tools
    attention = None
    if paused:
        stage = str(paused.get("stage") or "")
        tool = paused.get("tool")
        d = active.get(tool) if isinstance(tool, int) else None
        attention = {"code": ATTENTION_CODES.get(stage, "operation_failed"),
                     "head": paused.get("head"), "source": source_key(d), "tool": tool,
                     "message": str(paused.get("reason") or ""), "resume": True}
    else:
        for alert in alerts:
            attention = {"code": "stop_unconfirmed" if alert.get("kind") != "runaway" else "assist_runaway",
                         "head": None, "source": "%s:%s" % (alert.get("unit"), alert.get("slot")),
                         "tool": None, "message": str(alert.get("message") or ""), "resume": False}
            if alert.get("severity") == "critical":
                break
        if attention is not None and attention["code"] == "stop_unconfirmed" \
                and not any(a.get("severity") == "critical" for a in alerts):
            attention = None                   # a stop still being confirmed is not an operator problem
        if attention is None:
            # A standing physical condition, published whoever started the operation that found it:
            # the strand at a head is no longer gripped by its ACE slot.
            for row in heads:
                source = row["source"]
                if row["state"] == "in_transit" and row["sensor"] is True and source and ":" in source \
                        and not source.startswith("external:") and presence.get(source) is False \
                        and connected.get(source.split(":")[0]):
                    unit_id, slot = source.split(":")
                    attention = {"code": "slot_empty", "head": row["id"], "source": source, "tool": None,
                                 "message": ("head %s still reads filament from %s slot %d, but that slot "
                                             "reads empty: pull the loose strand out of the head and "
                                             "re-insert the spool into the slot"
                                             % (row["id"], unit_id, int(slot) + 1)),
                                 "resume": False}
                    break
        if attention is None and job_active:
            # The spool feeding a printing head has run out at the ACE; the rest is in the tube. Not a
            # pause: it says what will happen when the tail reaches the head (owner, 2026-11-27).
            # `next` names that action: "pause" for a new spool, or "load" when a replacement is
            # already in the slot and will be loaded without waiting for RESUME.
            ran_out = set(spent)
            for row in heads:
                source = row["source"]
                if row["state"] != "loaded" or not source or source.startswith("external:") \
                        or not connected.get(source.split(":")[0]):
                    continue
                refilled = presence.get(source) is True
                if not (presence.get(source) is False or (source in ran_out and refilled)):
                    continue
                unit_id, slot = source.split(":")
                what = row.get("name") or row.get("material") or "filament"
                where = "Slot %d (%s)" % (int(slot) + 1, what)
                other = None if refilled else same_filament_source(source, topo.wiring, identities, presence)
                if refilled:
                    text = "%s ran out and has a new spool. Printing continues, then loads the new spool." % where
                elif other:
                    text = ("%s ran out. Printing continues, then loads slot %d, which holds the same "
                            "filament." % (where, int(other.split(":")[1]) + 1))
                else:
                    text = "%s ran out. Printing continues, then pauses for a new spool." % where
                attention = {"code": "runout_pending", "head": row["id"], "source": source, "tool": None,
                             "message": text, "resume": False, "next": "load" if (refilled or other) else "pause"}
                if other:
                    attention["next_source"] = other       # the slot the print continues on
                break
        if attention is None:
            down = [u["id"] for u in units if not u["connected"]]
            if down:
                attention = {"code": "unit_disconnected", "head": None, "source": None, "tool": None,
                             "message": "ACE unit %s is not connected" % ", ".join(down), "resume": False}

    if attention is not None:
        detail = user_text(attention["message"], topo.units, topo.heads)
        source = attention.get("source")
        if attention["code"] == "feed_failed" and source and ":" in source and not source.startswith("external:"):
            # What to do comes first; the measurement detail follows (WM+ review, 2026-11-27: the
            # action was below the fold behind encoder diagnostics).
            unit_id, slot = source.split(":")
            name = (identities.get(source).name if identities.get(source) else "") or ""
            where = "Slot %d" % (int(slot) + 1)
            if len(topo.units) > 1:
                where = "%s slot %d" % (store.unit_names.get(unit_id, unit_id), int(slot) + 1)
            detail = ("%s%s is not feeding. Check that the filament end is pushed fully into the slot "
                      "and the spool turns freely, then press Resume. Details: %s"
                      % (where, " (%s)" % name if name else "", detail))
        if attention["code"] == "unload_stuck" and attention.get("head"):
            # Same rule for an unload that did not clear the head: say it plainly, name the slot the
            # filament belongs to (the outgoing one, not the one being loaded), then the detail
            # (owner, 2026-11-27: the raw reason "was nonsensical").
            held = next((row for row in heads if row["id"] == attention["head"]), None)
            out = held["source"] if held and held["source"] and not held["source"].startswith("external:") else None
            number = sorted(topo.heads).index(attention["head"]) + 1 if attention["head"] in topo.heads else None
            where = "Head %d" % number if number else "The head"
            slot_text = ""
            if out:
                unit_id, slot = out.split(":")
                slot_text = " from slot %d" % (int(slot) + 1) if len(topo.units) <= 1 else \
                    " from %s slot %d" % (store.unit_names.get(unit_id, unit_id), int(slot) + 1)
            detail = ("%s could not unload the filament%s: it is still at the head. Check that its spool can "
                      "turn and take the filament back, pull it back by hand if needed, then press Resume. "
                      "Details: %s" % (where, slot_text, detail))
        attention["message"] = detail
    job = {"active": bool(job_active),
           "paused_tool": paused.get("tool") if paused and job_active else None}
    if job_active and job_tools is not None:
        # The ACTIVE print's map, frozen at print start; it can differ from the configured `tools`.
        job["tools"] = {str(t): {"head": d.head, "source": source_key(d)} for t, d in sorted(job_tools.items())}
    return {
        "schema": SCHEMA,
        "session": str(session),
        "config_revision": int(config_revision),
        # Moves when anything an editor shows changes (filament identities, unit names, discovery
        # candidates, wiring, the configured map). An open editor re-reads its lookup when it moves.
        "editor_revision": int(editor_revision),
        "busy": _busy(operation, active),
        "job": job,
        "units": units,
        "heads": heads,
        "tools": tool_rows,
        "attention": attention,
    }


class UiPublication:
    """The Klipper object `openace_ui`. `source()` returns `build_ui(...)`; the revision moves only when
    that content changes, and the same dict object is returned while it does not."""

    MIN_INTERVAL_S = 0.25

    def __init__(self, source, clock):
        self._source, self._clock = source, clock
        self._content, self._status = None, {"schema": SCHEMA, "revision": 0}
        self._revision, self._at = 0, None

    def get_status(self, eventtime=None):
        now = self._clock()
        if self._at is not None and 0 <= now - self._at < self.MIN_INTERVAL_S:
            return self._status
        self._at = now
        try:
            content = self._source()
        except Exception:
            return self._status                # never let a status read take the host down
        if content != self._content:
            self._content = content
            self._revision += 1
            status = dict(content)
            status["revision"] = self._revision
            self._status = status
        return self._status
