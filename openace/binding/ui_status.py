"""`openace_ui`: the compact, event-driven status a touchscreen subscribes to.

Contract: docs/contracts/openace-status-v1/README.md. This object changes only when something a screen
draws changes -- no timestamps, counters or diagnostics -- so a subscriber receives the initial state
and then deltas, and nothing needs to poll the full `openace` status (measured 2026-11-27: building
that status for every reader saturated the printer's controller).

`build_ui` is pure: plain inputs in, a JSON-safe dict out, so the fixtures in the contract directory
are exactly what this code produces.
"""
import logging
import re
from typing import Dict, Iterable, Optional

from ..model.labels import (assign_unit_letters, relabel_units, slot_label, source_label,
                            unit_title)
from ..domain.purge_rule import is_clear, opaque_part
from ..model.loaded import Evidence, FilamentIdentity, HeadLoad, last_through_status
from ..model.topology import Destination
from .section_reuse import reuse_equal_sections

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
    "unload": "unload_stuck", "runout": "runout", "tangle": "tangle", "slot_empty": "slot_empty", "printer": "printer_error", "internal": "operation_failed", "identify": "unknown_filament", "heat": "heater_not_ready",
    "hand_loaded": "hand_loaded", "retained": "unload_stuck", "sensor_unreadable": "unload_stuck", "held": "unload_stuck",
    "park": "toolhead_not_ready", "select_head": "toolhead_not_ready", "persist": "storage_failed",
    "head_empty": "head_empty",
}


FEATURES = ("jog", "unit_remove_unmap", "feed_unit", "job_resuming", "labels", "adopt_unit",
            "slot_position", "tip_profiles", "step_message", "preload")


def slot_position(parked, unit_id, slot) -> str:
    """Where openACE left a slot's filament (RB-25): "rest" (no record: where the ACE leaves it),
    "hub" (pulled back only to just behind the shared hub, measured) or "unknown" (moved by openACE,
    end not measured). JSON text only."""
    records = [r for r in (parked or {}).values()
               if isinstance(r, dict) and r.get("unit") == unit_id and r.get("slot") == slot]
    if not records:
        return "rest"
    if any(r.get("out_mm") is None and r.get("clear") for r in records):
        return "hub"                    # localized: waiting behind the hub, distance unknown
    if any(r.get("out_mm") is None or not r.get("exact") for r in records):
        return "unknown"
    return "hub" if any(float(r.get("out_mm") or 0.0) > 10.0 for r in records) else "rest"

def _with_next_step(text, job_active) -> str:
    """`text` ending with one next step worded for the context: "press Resume" inside a print, "try again"
    outside one (RB-25C §3.0.4)."""
    body = str(text or "").strip().rstrip(".").rstrip()
    lowered = body.lower()
    for ending in ("press resume to try again", "press resume", "try again"):
        if lowered.endswith(ending):
            body = body[:len(body) - len(ending)].rstrip()
            break
    else:
        body = body + ". Then" if body else "Then"
    return "%s %s." % (body, "press Resume" if job_active else "try again")


def user_text(text, unit_ids, head_ids, unit_letters=None) -> str:
    """Internal ids in a message a person will read, reworded with the labels and numbers they use
    (owner, 2026-11-27: "favor 1-based index for communications"; 2026-11-28: units are letters and
    slots are "A1, A2, B1, B2"): `h1<-ace0:1` -> "Head 2 from A2", `ace0:1` -> "A2", `ace0` ->
    "ACE A", `slots [0, 1]` -> "slots 1, 2", `h1` -> "Head 2". Structured fields and commands keep
    their real ids; a `SLOT=1` inside the text is a command argument and is left alone.

    `unit_letters` is the store's unit id -> letter mapping. A unit without a letter (or a caller
    that passes none) keeps the plain "ace0 slot 2" wording."""
    text = str(text or "")
    letters = dict(unit_letters or {})
    heads = {h: i + 1 for i, h in enumerate(sorted(head_ids))}
    units = "|".join(re.escape(u) for u in sorted(unit_ids, key=len, reverse=True))
    names = "|".join(re.escape(h) for h in sorted(heads, key=len, reverse=True))
    if units:
        if names:
            text = re.sub(r"\b(%s)<-(%s):(\d+)\b" % (names, units),
                          lambda m: "Head %d from %s" % (heads[m.group(1)],
                                                         slot_label(letters, m.group(2), int(m.group(3)))), text)
        text = relabel_units(text, letters)
        text = re.sub(r"\bslot (%s):(\d+)\b" % units, lambda m: "%s slot %d" % (m.group(1), int(m.group(2)) + 1), text)
        text = re.sub(r"\b(%s):(\d+)\b" % units, lambda m: "%s slot %d" % (m.group(1), int(m.group(2)) + 1), text)
    text = re.sub(r"\bslots \[([\d, ]+)\]",
                  lambda m: "slot%s %s" % ("s" if "," in m.group(1) else "",
                                           ", ".join(str(int(n) + 1) for n in m.group(1).split(",") if n.strip())), text)
    if names:
        # (a command argument, a config section `[openace_head h1]` and a path keep the id, as relabel_units does)
        text = re.sub(r"(?<![=\w/])(?<!openace_head )(?:head )?(%s)(?![\w=<])" % names,
                      lambda m: "Head %d" % heads[m.group(1)], text)
    return text


def _description(name, unit_id) -> str:
    """A unit's custom name is an added description shown after its letter ("ACE A - left"); none is
    "" (owner, 2026-11-29: the editor showed "ace0"). A name equal to the internal id is not one."""
    text = str(name or "").strip()
    return "" if text in ("", str(unit_id)) else text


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
    """COLOR-01: `color` is "" or "#RRGGBB"; `transparent` says clear filament (false when unknown)."""
    if ident is None:
        return {"material": "", "color": "", "transparent": False, "name": "", "vendor": "", "temp": 0}
    return {"material": ident.material or "", "color": opaque_part(ident.color or ""),
            "transparent": is_clear(ident.color), "name": ident.display_name() or "",
            "vendor": ident.vendor or "", "temp": int(ident.nozzle_temp or 0)}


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
    if ace_source and state == "in_transit":
        # Since 2026-11-29 (RB-21) a load on an interrupted head is safe: the same slot is fed on, any
        # other slot of the head first has the interrupted one brought back and withdrawn clear of the
        # hub. Owner: B1 into Head 4 after a failed load; the screen offered no way to retry.
        can = ["load", "unload"]
    row = {"id": head_id, "feed": feed, "state": state, "source": source, "sensor": sensor, "can": can}
    row.update(_filament(ident if source is not None else None))
    return row


def build_ui(session: str, config_revision: int, store, operation: Optional[str], job_active: bool,
             paused: Optional[dict], connected: Dict[str, bool], presence: Dict[str, Optional[bool]],
             sensors: Dict[str, Optional[bool]], identities: Dict[str, FilamentIdentity],
             dryer_units: Iterable[str] = (), alerts: Iterable[dict] = (),
             job_tools: Optional[Dict[int, Destination]] = None, editor_revision: int = 0,
             spent: Iterable[str] = (), resuming: Optional[str] = None,
             tip_slots: Optional[Dict[str, str]] = None, tip_heads: Optional[Dict[str, str]] = None,
             unit_states: Optional[Dict[str, tuple]] = None) -> dict:
    """Everything except `revision`, which the publisher owns. `tip_slots` / `tip_heads`: the tip
    profile chosen for a slot ("ace0:1") or a hand-fed head (TIP-01); rows say null when none is.
    `unit_states`: unit id -> (unidentified, error already in labels or None), unit-is-its-UID."""
    topo = store.topology
    # Every unit shown has a letter. The store owns and saves them; the fallback only covers a store
    # that carries none, and gives the same sorted-id answer the store would.
    letters = assign_unit_letters(getattr(store, "unit_letters", None), topo.units)
    tools = dict(store.default_map.assigned())
    loads = store.loaded.all()
    hand = {h for h, l in loads.items()
            if l.state == "loaded" and l.destination is not None and l.destination.is_direct}
    dryers = set(dryer_units)
    parked_records = getattr(store.loaded, "parked_records", None)
    parked = parked_records() if parked_records is not None else {}

    units = []
    for unit in sorted(topo.units.values(), key=lambda u: u.id):
        up = bool(connected.get(unit.id))
        slots = []
        for index in range(unit.slots):
            key = "%s:%d" % (unit.id, index)
            row = {"index": index, "label": slot_label(letters, unit.id, index),
                   "present": presence.get(key) if up else None,
                   "head": topo.wiring.get((unit.id, index)),
                   "position": slot_position(parked, unit.id, index),
                   "tip_profile": (tip_slots or {}).get(key)}
            # A slot that reads empty holds nothing, so it shows nothing: the last filament's details
            # stay on record only as the default when editing (owner, 2026-11-27: showing them "would
            # be kind of a lie"). They are shown again when the slot has filament.
            row.update(_filament(None if row["present"] is False else identities.get(key)))
            slots.append(row)
        unidentified, error = (unit_states or {}).get(unit.id, (False, None))
        units.append({"id": unit.id, "label": letters[unit.id],
                      "name": _description(store.unit_names.get(unit.id), unit.id),
                      "connected": up, "dryer": unit.id in dryers,
                      # Unit-is-its-UID: offer Remove when it cannot tell which ACE is it; and why a
                      # unit is not connected, in labels (null when there is nothing to say).
                      "unidentified": bool(unidentified), "error": error or None, "slots": slots})

    heads = [_head(h.id, topo.feed(h.id), loads.get(h.id, HeadLoad.unknown()), sensors.get(h.id), identities)
             for h in sorted(topo.heads.values(), key=lambda h: h.id)]
    for row in heads:
        # "A2" for a head fed from a unit slot; null for a hand-fed head or one with no source.
        row["source_label"] = source_label(letters, row["source"])
        row["tip_profile"] = (tip_heads or {}).get(row["id"])
        row["last_through"] = last_through_status(store.loaded.last_through(row["id"]))   # PURGE-02 §D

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
        lost = paused.get("unit_lost")
        if lost:
            # The swap stopped because the unit's link dropped. That is the whole story for a person.
            attention["code"] = "unit_disconnected"
            # Resume can only act once the unit is back (owner, 2026-11-28: "The resume button should
            # be disabled or hidden until the ace is plugged back in").
            # A unit removed while paused is not something to wait for.
            back = connected.get(lost, True) is not False
            attention["resume"] = back
            attention["detail"] = attention["message"]
            who = unit_title(letters, lost) if lost in letters else "The ACE"
            attention["message"] = ("%s reconnected. Press Resume to continue." % who if back else
                                    "%s is disconnected. Check its USB cable and its power, then "
                                    "press Resume once it is plugged back in." % who)
    else:
        for alert in alerts:
            if alert.get("kind") == "link_lost":
                # A dropped link to the unit: a resumable notice naming the head it feeds.
                attention = {"code": "unit_disconnected", "head": alert.get("head"),
                             "source": "%s:%s" % (alert.get("unit"), alert.get("slot")), "tool": None,
                             "message": str(alert.get("message") or ""),
                             "resume": bool(connected.get(alert.get("unit")))}   # only once it is back
                continue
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
                                 "message": ("head %s still reads filament from %s, but that slot "
                                             "reads empty: pull the loose strand out of the head and "
                                             "re-insert the spool into the slot"
                                             % (row["id"], slot_label(letters, unit_id, int(slot)))),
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
                where = "Slot %s (%s)" % (slot_label(letters, unit_id, int(slot)), what)
                other = None if refilled else same_filament_source(source, topo.wiring, identities, presence)
                if refilled:
                    text = "%s ran out and has a new spool. Printing continues, then loads the new spool." % where
                elif other:
                    text = ("%s ran out. Printing continues, then loads %s, which holds the same "
                            "filament." % (where, source_label(letters, other)))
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
                             "message": "%s %s not connected" % (
                                 ", ".join(unit_title(letters, u) for u in down),
                                 "is" if len(down) == 1 else "are"), "resume": False}

    if attention is not None:
        detail = user_text(attention["message"], topo.units, topo.heads, letters)
        source = attention.get("source")
        if attention["code"] == "feed_failed" and source and ":" in source and not source.startswith("external:"):
            # What to do comes first; the measurement detail follows (WM+ review, 2026-11-27: the
            # action was below the fold behind encoder diagnostics).
            unit_id, slot = source.split(":")
            name = (identities.get(source).name if identities.get(source) else "") or ""
            where = "Slot %s" % slot_label(letters, unit_id, int(slot))
            attention["detail"] = detail
            # Where it stopped decides what to check (owner, 2026-11-29: B1 reached Head 4 at ~1.5 m and
            # the screen said to push the filament into the slot). The plain message names the slot,
            # the head and the distance; no tool numbers, no command names.
            import re as _re
            stopped = _re.search(r"stopped about (\d+) mm", str(attention.get("detail") or ""))
            head_no = (sorted(topo.heads).index(attention["head"]) + 1
                       if attention.get("head") in topo.heads else None)
            to_head = " into Head %d" % head_no if head_no else ""
            label = slot_label(letters, unit_id, int(slot))
            if stopped:
                detail = ("%s%s could not be loaded%s: it stopped about %s mm out. Check %s's tube and "
                          "spool, then press Resume." % (label, " (%s)" % name if name else "", to_head,
                                                         stopped.group(1), label))
            else:
                detail = ("%s%s is not feeding. Check that the filament end is pushed fully into the slot "
                          "and the spool turns freely, then press Resume."
                          % (where, " (%s)" % name if name else ""))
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
                slot_text = " from %s" % slot_label(letters, unit_id, int(slot))
            attention["detail"] = detail
            # Keyed on the pause stage the coordinator chose from the failure's class, never the text.
            if stage in ("sensor_unreadable", "held"):
                # RB-28 P5's alert; UNLOAD-01's held pause (the evidence, nothing pushed forward)
                detail = detail if detail.endswith(".") else detail + "."
            elif stage == "retained":
                # RB-28 P2's alert: openACE pulled it back and purged; what is left is physical.
                alert, _sep, evidence = detail.partition(" (what openACE saw: ")
                attention["detail"] = evidence.rstrip(")") if evidence else detail
                detail = alert if alert.endswith(".") else alert + "."
            elif sensors.get(attention["head"]) is False:
                # Hardware 2026-12-07: the head's sensor reads clear, so the filament is NOT at the head; the
                # failure's own evidence (already in labels) is the message, with the next step for the context.
                detail = _with_next_step(detail, job_active)
            else:
                detail = ("%s could not unload the filament%s: it is still at the head. Check that its spool "
                          "can turn and take the filament back, then %s." % (
                              where, slot_text, "press Resume" if job_active else "try again"))
            if not job_active:
                # Outside a print there is no print to resume: the next press of Unload is the way on, and the
                # words say so too (code review N4: the held, unreadable and retained alerts said "press Resume").
                attention["resume"] = False
                detail = _with_next_step(detail, False)
        attention["message"] = detail
        if paused and paused.get("resume_reason"):
            # AUD-05 D4: a resume that failed after taking the pause keeps the pause's stage and code;
            # what stopped THIS resume is the message.
            attention["message"] = user_text(str(paused["resume_reason"]), topo.units, topo.heads, letters)
        # `detail` is openACE's own account of what failed, for a log or a "more" view. It is never
        # needed to act and is not for the main message (owner, 2026-11-28: "excessive internal
        # details"). Always present, empty when there is nothing beyond the message.
        attention["detail"] = user_text(str(attention.get("detail") or ""), topo.units, topo.heads, letters)
    job = {"active": bool(job_active),
           "paused_tool": paused.get("tool") if paused and job_active else None,
           # An accepted RESUME that has not finished: "filament" while openACE retries or re-selects,
           # "printer" while the printer's own resume heats and returns; null otherwise.
           "resuming": resuming if job_active else None}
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
        # What this build can do that an older one could not; a screen shows a control only when its
        # name is here. Absent key or absent name = not supported.
        "features": list(FEATURES),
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

    #: Optional callable giving the interval to use right now (seconds); MIN_INTERVAL_S otherwise.
    interval = None
    #: Optional REL-04 F6 counters (`cost_counters.CostCounters`) and the object name to count under:
    #: `status_reads.<name>` on every read, `status_builds.<name>` on every build.
    counters = None
    counter_name = None
    #: A failing build is logged at most this often (seconds).
    FAILURE_LOG_S = 60.0
    _failed_logged_at = None
    #: REL-04 F2a: hand back each unchanged top-level section of a rebuilt content as the object
    #: already served (`section_reuse`), on the content exactly as `source()` returned it.
    reuse_sections = False

    def _count(self, what):
        if self.counters is not None and self.counter_name:
            self.counters.add("%s.%s" % (what, self.counter_name))

    def invalidate(self):
        """Something changed: the next read rebuilds, whatever the interval."""
        self._at = None

    def get_status(self, eventtime=None):
        self._count("status_reads")
        now = self._clock()
        wait = self.MIN_INTERVAL_S
        if self.interval is not None:
            try:
                wait = float(self.interval())
            except Exception:
                wait = self.MIN_INTERVAL_S
        if self._at is not None and 0 <= now - self._at < wait:
            return self._status
        self._at = now
        self._count("status_builds")
        try:
            content = self._source()
        except Exception:
            # Never let a status read take the host down -- but never fail silently either: the
            # served content is now frozen. Logged at most once a minute.
            if self._failed_logged_at is None or not 0 <= now - self._failed_logged_at < self.FAILURE_LOG_S:
                self._failed_logged_at = now
                logging.exception("openace: %s could not be rebuilt; serving the previous content",
                                  self.counter_name or "a status object")
            return self._status
        if content != self._content:
            self._content = content
            self._revision += 1
            if self.reuse_sections:
                status, reused = reuse_equal_sections(content, self._status)
                if reused and self.counters is not None:
                    self.counters.add("sections_reused", reused)
            else:
                status = dict(content)
            status["revision"] = self._revision
            self._status = status
        return self._status
