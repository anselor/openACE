"""ACE2 buffer-mode ownership. Regulation is not a length bound or a disconnect guarantee."""
import logging

from .wording import retry_words
from ..interfaces.types import AssistUse, slot_presence_refusal, EventKind
from ..model.loaded import Evidence, HeadLoad
from .reservations import unit_keys
from .unit_caps import assist_required_while_loading, buffer_assist
from .assist_state import (ASSIST_DROPPED, ASSIST_ENABLED, ASSIST_STARTING, ASSIST_STOPPING,
                           ASSIST_UNCERTAIN, AssistOwners)


def assist_words(owner) -> str:
    """"the feed assist" or "the rollback assist", by the owner's direction (TIP-02 §3.4)."""
    return "the rollback assist" if getattr(owner, "direction", "feed") == "rollback" else "the feed assist"


# TIP-02 §3: the one slot word the tip-shaping clear acts on.
DROP_WORD = "assist_error"
from .operations import Commit, HoldForOperator


class BufferAssistMixin:
    def _drop_buffer_owner(self, head):
        """Remove a head's owner AND anything kept for it off the published record (Codex, 2026-09-27)."""
        owner = self.buffer_owners.pop(head, None)
        if owner is not None:
            edge = getattr(self, "_edge_stops", {}).pop(owner.owner_id, None)
            if edge is not None:
                try:
                    self.motion_executor.cancel_stop(edge)
                except Exception:
                    pass
        return owner

    def _init_buffer_assist(self):
        self._preparing_select = None
        self.buffer_owners = AssistOwners()  # includes owners whose stop is unconfirmed
        self._buffer_sessions = {}   # session reconciled by explicit assist-off/stop

    def _buffer_required(self, d):
        return not d.is_direct and assist_required_while_loading(self.units[d.unit])

    def _print_assist(self, d):
        """A print keeps this destination's feed assist on. Every unit in buffer mode: an ACE 2
        because it must (`_buffer_required`), an ACE 1 because the extruder otherwise drags the
        whole path through an idle unit (owner 2026-11-28). Loading and probing still ask
        `_buffer_required`: only a unit that holds its filament when idle needs assist to load."""
        return not d.is_direct and buffer_assist(self.units[d.unit])

    def _buffer_mode(self, unit):
        return buffer_assist(unit)

    def _on_tail(self, d) -> bool:
        """The head holds filament from `d`, its sensor reads it, and `d`'s slot reads empty: the
        spool ran out and the head is printing what is left in the tube. Nothing can or need be fed
        from the slot; the head simply carries on (live 2026-11-27: a RESUME in this state was refused
        with "slot is empty", so any pause on the tail was final)."""
        if d.is_direct:
            return False
        load = self.loaded.get(d.head)
        if load.state != "loaded" or load.destination != d:
            return False
        try:
            snap = self.units[d.unit].snapshot()
            if not snap.connected or d.slot >= len(snap.slots) or snap.slots[d.slot].present is not False:
                return False
            caps = self.printer.capabilities().heads[d.head]
            return bool(caps.toolhead_sensor and self.printer.read_presence(d.head) is True)
        except Exception:
            return False

    def _buffer_preflight(self, d):
        if not self._buffer_required(d):
            return ""
        if self._on_tail(d):
            return ""
        if not self._buffer_mode(self.units[d.unit]):
            return "ACE2 load requires assist_mode: buffer; idle ACE2 blocks extruder pulling"
        # Live facts, never a config token (operator 2026-09-22): the unit is connected and the slot
        # reports filament. Feed assist itself is a driver/firmware behaviour of the ACE 2.
        snap = self.units[d.unit].snapshot()
        if not snap.connected:
            return "unit %s is not connected" % d.unit
        return slot_presence_refusal(d.unit, d.slot, snap.slots)   # positive presence only; empty/unknown distinct

    def buffer_status(self):
        """Return an explicit JSON-safe DTO projection, never live owner state."""
        return self.buffer_owners.status()

    def assist_alerts(self):
        """Track 1 I9 (M16): one critical alert per assist owner whose stop is unconfirmed. The owner
        stays registered until a confirmed stop resolves it, so the alert clears by itself. The ACE 2
        feeds without bound when nothing pulls (2026-09-19 incident): openACE cannot stop it.

        A driver stop obligation no uncertain assist owner explains is a warning, not critical: it is
        an unconfirmed stop of a move whose kind openACE does not know (a bounded feed or retract, or
        motion nobody commanded), so the alert says only that, never that assist is running. Both kinds
        clear when a confirmed stop resolves them, and neither depends on the print state (F9)."""
        alerts = []
        for owner in self.buffer_owners.values():
            if owner.state != ASSIST_UNCERTAIN:
                continue
            if "connection lost" in str(owner.reason) or (owner.dropped is not None
                                                           and not self._unit_connected(owner.unit)):
                # The link to the unit dropped (owner, 2026-11-28, unplug test: the screen was told to
                # "unplug it now" about a unit that had just been unplugged, and Resume was marked
                # impossible). A lost link is a notice the person can act on, and Resume recovers it.
                try:
                    back = bool(self.units[owner.unit].snapshot().connected)
                except Exception:
                    back = False
                alerts.append({"severity": "warning", "kind": "link_lost", "resume": True,
                               "unit": owner.unit, "slot": owner.slot, "head": owner.head,
                               "message": ("The ACE reconnected. Press Resume to continue." if back else
                                           "The ACE is disconnected. Check its USB cable and its power, "
                                           "then press Resume once it is plugged back in.")})
                continue
            ended = self._rollback_ended(owner)
            if ended:
                # TIP-02 §3.2: a rollback assist whose slot reports an error or idle is not pushing
                # filament; the "power the unit off" text is for a feed assist that may be (2026-09-19).
                alerts.append({"severity": "warning", "kind": "rollback_assist_dropped", "resume": True,
                               "unit": owner.unit, "slot": owner.slot, "head": owner.head,
                               "message": owner.warning or (
                                   "openACE could not confirm the rollback assist on %s:%d stopped; the "
                                   "unit reports %s. Press Resume to try again."
                                   % (owner.unit, owner.slot, ended))})
                continue
            alerts.append({"severity": "critical", "kind": "assist_stop_unconfirmed",
                           "unit": owner.unit, "slot": owner.slot, "head": owner.head,
                           "message": "openACE cannot stop %s on %s:%d (%s): its stop is "
                                      "unconfirmed. Power the unit off or unplug it now, then plug it "
                                      "back in" % (assist_words(owner), owner.unit, owner.slot, owner.reason)})
        covered = {(a["unit"], a["slot"]) for a in alerts}
        for unit_id, unit in sorted(self.units.items()):
            for slot in unit.stop_obligations():
                if (unit_id, slot) in covered:
                    continue
                covered.add((unit_id, slot))
                alerts.append({"severity": "warning", "kind": "stop_unconfirmed",
                               "unit": unit_id, "slot": slot, "head": self.topology.head_for_slot(unit_id, slot),
                               "message": "openACE could not confirm %s:%d stopped; check it, then try "
                                          "again" % (unit_id, slot)})
        return alerts

    def _unit_connected(self, unit_id) -> bool:
        try:
            return bool(self.units[unit_id].snapshot().connected)
        except Exception:
            return False

    def _rollback_ended(self, owner) -> str:
        """For a rollback owner whose slot reports an error or idle, what it reports in plain words
        ("an error", "it idle"); "" otherwise (TIP-02 §3.2)."""
        if owner.direction != "rollback" or not owner.tip_shaping:
            return ""                      # review L4: the assisted reverse keeps today's path
        try:
            snap = self.units[owner.unit].snapshot()
            motion = snap.slots[owner.slot].motion if snap.connected else None
        except Exception:
            return ""
        return {"error": "an error", "idle": "it idle"}.get(motion, "")

    # ------------------------------------------------------------------ TIP-02 §3: a dropped assist
    def _drop_refusal(self, owner, word) -> str:
        """Why a tip-shaping rollback assist ended with `word` may NOT be cleared (§3.2), in plain
        words with no raw device word; "" when every precondition holds. Checked when the error
        arrives and again before the clear."""
        unit = self.units[owner.unit]
        try:
            snap = unit.snapshot()
        except Exception:
            return "the unit cannot be read"
        if not snap.connected:
            return "the unit is disconnected"
        try:
            entry = snap.slots[owner.slot]
        except (IndexError, TypeError):
            return "the slot cannot be read"
        if word != DROP_WORD or (entry.motion == "error" and entry.motion_word not in (None, DROP_WORD)):
            return "it is not an error openACE clears by itself"
        if entry.motion != "error":
            return "the slot no longer reports the error"
        if entry.present is not True:
            return "the slot reads empty" if entry.present is False else "the slot's filament flag cannot be read"
        present = self._drop_head_reading(owner.head)
        if present is not True and not self._drop_edge_seen(owner):
            return ("%s reads clear but no clear edge was seen" % owner.head if present is False
                    else "%s's sensor cannot be read" % owner.head)
        if not unit.capabilities().recovers_errors:
            return "this unit cannot clear its own errors"
        return ""

    def _drop_head_reading(self, head):
        try:
            return self.printer.read_presence(head)
        except Exception:
            return None

    def _drop_edge_seen(self, owner) -> bool:
        """A clear edge recorded during this tip shape (§2.5): the strand is free."""
        status = getattr(self, "unload_status", None) or {}
        return bool(owner.edge_stop_issued or status.get("inlet_clear_edge_phase") == "tip_shape")

    def _drop_evidence(self, owner, word) -> dict:
        """What was seen when the unit ended the assist; plain JSON values (published in status)."""
        position = getattr(self, "_extruder_position", lambda head: None)(owner.head)
        return {"word": str(word), "at": round(float(self.clock.now()), 3),
                "extruder_mm": position, "head_sensor": self._drop_head_reading(owner.head),
                "owner_state": owner.state, "edge_seen": self._drop_edge_seen(owner)}

    def _drop_warning(self, owner, outcome) -> str:
        """The warning a person reads when a dropped assist was not cleared (§3.2). The ids inside are
        relabelled where it is shown (`user_text`)."""
        present = self._drop_head_reading(owner.head)
        head = ("%s still reads filament. " % owner.head if present is True else
                "%s reads clear after its clear edge. " % owner.head
                if present is False and self._drop_edge_seen(owner) else "")
        return ("%s:%d stopped helping during tip shaping (the unit reported an error). %s %sPress Resume "
                "to try again." % (owner.unit, owner.slot, outcome, head))

    def _tip_assist_dropped(self, owner, ev) -> bool:
        """The event callback's half of §3.1: True when this fault is a tip-shaping rollback assist's
        `assist_error` that the tip-shaping thread will clear (ASSIST_DROPPED; no fault, no abort, no
        uncertain head, no hold). False sends it down the fault path, with the warning text set."""
        if not (owner.tip_shaping and owner.direction == "rollback"):
            return False
        word = str(ev.data.get("reason", ""))
        owner.dropped = self._drop_evidence(owner, word)
        status = getattr(self, "unload_status", None)
        if isinstance(status, dict):
            status["tip_assist_dropped"] = dict(owner.dropped)
        inside = self._tip_live(owner) and (owner.state == ASSIST_STOPPING or (
            owner.ready_seen and owner.state in (ASSIST_STARTING, ASSIST_ENABLED)))
        why = (self._drop_refusal(owner, word) if inside else
               "the unit reported it before the assist had started" if not owner.ready_seen else
               "the unit reported it outside the tip-shaping pulls")
        logging.info("openace: %s (%s:%d) stopped helping during tip shaping: the unit reported %s "
                     "while the owner was %s; evidence %s%s", self._slot_text(owner.unit, owner.slot),
                     owner.unit, owner.slot, word, owner.state, owner.dropped,
                     "; not clearing it: %s" % why if why else "; it is cleared after the run")
        if why:
            if self._rollback_ended(owner):
                # Review L3: only an assist the unit ended (its slot reports an error or idle) gets the
                # warning; anything else keeps today's fault path and its CRITICAL alert, unchanged.
                owner.warning = self._drop_warning(owner, "openACE did not try to clear it: %s." % why)
            return False
        if owner.state != ASSIST_STOPPING:
            owner.state = ASSIST_DROPPED          # a stop in flight decides in _complete_buffer_stop
        return True

    def _tip_live(self, owner) -> bool:
        """Tip shaping is running on this owner's head: its pulls or its disarm (§3.2 item 1)."""
        running = getattr(self, "_tip_running", None)
        return bool(running) and running[1] == owner.head

    def _drop_on_failed_stop(self, owner) -> bool:
        """§3.3: the disarm's stop did not confirm. A tip-shaping rollback owner whose slot reports
        `assist_error` (preconditions met, no clear tried yet) becomes ASSIST_DROPPED for the caller
        to clear. Otherwise False; for a rollback owner whose slot ended, the warning is set."""
        if not (owner.tip_shaping and owner.direction == "rollback"):
            return False
        if not (self._tip_live(owner) and owner.stopped_from == ASSIST_ENABLED):
            return False                   # only the tip shape's own disarm of a running assist
        try:
            entry = self.units[owner.unit].snapshot().slots[owner.slot]
            word = entry.motion_word if entry.motion == "error" else ""
        except Exception:
            word = ""
        if word and owner.dropped is None:
            owner.dropped = self._drop_evidence(owner, word)
            status = getattr(self, "unload_status", None)
            if isinstance(status, dict):
                status["tip_assist_dropped"] = dict(owner.dropped)
        if not word:
            return False
        why = ("openACE already tried to clear it once" if owner.clear_tried
               else self._drop_refusal(owner, word))
        logging.info("openace: %s (%s:%d): the stop of the tip-shaping rollback assist did not confirm; "
                     "the slot reports %s%s", self._slot_text(owner.unit, owner.slot), owner.unit,
                     owner.slot, word, "; not clearing it: %s" % why if why else "; it is cleared next")
        if why:
            owner.warning = owner.warning or self._drop_warning(
                owner, why + "." if owner.clear_tried else "openACE did not try to clear it: %s." % why)
            return False
        owner.state = ASSIST_DROPPED
        return True

    def _assist_uncertain(self, head, destination):
        """The assisting slot fed an unknown amount: the head is uncertain, and that slot is the source
        in play (RB-28 Invariant S, R-a..R-c). Saved before the next motion.

        A buffer assist pushes from behind; it never moves the filament the extruder grips. So on a head
        LOADED from that slot the record stays as history (PERSISTED: the sensor corroborates it at the
        next press), while an assist cut short during a load leaves that filament in transit."""
        if destination is None or destination.is_direct:
            return self.loaded.mark_unknown(head, interrupted=True)
        load = self.loaded.get(head)
        if load.moving and load.destination == destination:
            return None                       # the change already recorded this source in transit
        moved = not (load.state == "loaded" and load.destination == destination)
        return self.loaded.mark_uncertain(head, destination, moved=moved)

    def _buffer_fault(self, owner, reason, preserve_load=False):
        already = owner.state == ASSIST_UNCERTAIN
        stopping = owner.state == ASSIST_STOPPING
        # An owner already uncertain keeps the FIRST reason: that is the real cause ("link lost"),
        # and a later pause or cleanup must not overwrite it in the alert with its own wording.
        owner.state = ASSIST_UNCERTAIN
        if not (already and owner.reason):
            owner.reason = reason
        # The real driver reports the assist's MOTION_FAULT before CONNECTION_LOST:
        # a fault raised by a link that is already gone -- or that says so -- is the same lost link,
        # and moves nothing.
        try:
            preserve_load = (preserve_load or not self.units[owner.unit].snapshot().connected
                             or "connection" in str(reason).lower())
        except Exception:
            pass
        if preserve_load:
            # A lost LINK moves nothing (operator, 2026-09-20): the head keeps its destination as a
            # historical record for recovery to corroborate by the sensor, and its purge provenance.
            load = self.loaded.get(owner.head)
            if load.state == "loaded" and load.destination is not None:
                self.loaded.set(owner.head, HeadLoad("loaded", load.destination, load.identity, Evidence.PERSISTED))
        else:
            load = self.loaded.get(owner.head)
            held = load.state == "loaded" and load.destination == owner.destination and not load.moving
            self._assist_uncertain(owner.head, owner.destination)
            if not held:
                # Only a change cut short loses its purge provenance. A head loaded from the assisting
                # slot keeps it, as after a lost connection (AUD-05 A6): the assist pushes from behind
                # and never moves the filament the extruder grips.
                self._head_tool.pop(owner.head, None)
        operation = self.operation_manager.ensure(owner.owner_id, None, "assist")
        operation.track_slot(owner.unit, owner.slot)
        self.operation_manager.add_unresolved(owner.owner_id, owner.unit)
        self.operation_manager.ensure_lease(
            owner.owner_id, unit_keys(owner.unit, owner.slot,
                                      self.units[owner.unit].capabilities()))
        if not self.operation_manager.terminal_decided(owner.owner_id):
            operation.finish(HoldForOperator(reason, (owner.unit,)))
        if not already and not stopping and self.operation_manager.head_in_flight(owner.head):
            self.request_abort(reason)
        callback = self.config.assist_fault
        if callback is not None and not already:
            callback(reason, owner.unit)

    def _spool_spent(self, owner) -> bool:
        """The slot feeding a loaded head reports no filament: the spool's end has left the ACE and
        the rest is in the tube. That is the start of a runout, not a fault (operator, 2026-11-26:
        print until the head's sensor trips). The head keeps its record and the print keeps going;
        the tail reaching the head sensor is what pauses. Live 2026-11-27: this used to raise
        "cannot stop the feed assist ... power the unit off" and pause at once."""
        load = self.loaded.get(owner.head)
        if load.state != "loaded" or load.destination != owner.destination \
                or self.operation_manager.head_in_flight(owner.head):
            return False                 # mid-change, or not what the head holds: the fault path
        if not getattr(owner, "spent", False):
            owner.spent = True
            try:
                self.units[owner.unit].watch_spent_slot(owner.slot)
            except Exception:
                logging.exception("openace: could not start watching the spent slot")
            logging.info("openace: the spool in %s slot %d ran out; %s keeps printing until the tail "
                         "reaches its sensor", owner.unit, owner.slot + 1, owner.head)
            notice = getattr(self.config, "spool_spent", None)
            if notice is not None:
                try:
                    notice(owner.head, owner.destination)
                except Exception:
                    logging.exception("openace: spool-spent notice failed")
        return True

    def _on_buffer_event(self, ev):
        for owner in list(self.buffer_owners.values()):
            if ev.source != owner.unit or ev.session < owner.session:
                continue
            if ev.kind == EventKind.CONNECTION_LOST:
                if owner.dropped is not None and owner.tip_shaping:
                    # TIP-02 §3.2 item 2: a dropped tip-shaping assist on a unit that went away.
                    owner.warning = owner.warning or self._drop_warning(
                        owner, "openACE did not try to clear it: the unit is disconnected.")
                    self._buffer_fault(owner, owner.warning, preserve_load=True)
                    continue
                self._buffer_fault(owner, "assist connection lost; stop unconfirmed", preserve_load=True)
            elif ev.session == owner.session and ev.kind == EventKind.SLOT_REMOVED \
                    and ev.data.get("slot") == owner.slot:
                if self._spool_spent(owner):
                    continue
                self._buffer_fault(owner, "assist slot lost filament; stop unconfirmed")
            elif ev.session == owner.session and ev.kind == EventKind.ASSIST_READY \
                    and ev.op_id == owner.owner_id + ":start":
                owner.ready_seen = True
            elif ev.session == owner.session and ev.kind == EventKind.MOTION_FAULT \
                    and ev.op_id == owner.owner_id + ":start":
                if self._tip_assist_dropped(owner, ev):
                    continue
                if owner.warning:
                    self._buffer_fault(owner, owner.warning)
                    continue
                if getattr(owner, "spent", False):
                    # The assist of an emptied slot ending is expected, not a fault. (The unit refuses a
                    # new assist on a slot it reads as empty -- error code 2, live 2026-11-27 -- so there
                    # is nothing to restart.)
                    logging.info("openace: assist on %s:%d ended after its spool ran out: %s",
                                 owner.unit, owner.slot, ev.data.get("reason", ""))
                    continue
                self._buffer_fault(owner, str(ev.data.get("reason", "assist fault")))

    def _release_held_tail(self, d, op):
        """RB-31 B4. openACE stopped `d`'s spent slot before its unit let go of the tail, so the unit may
        still grip it: push it clear (one tracked feed, its stop confirmed) before this head pulls on it.
        Asked first with the side-effect-free `holds_tail`, so nothing waits when nothing is held. The
        same strand goes into the same head, so the head's record stays as it is (Invariant S does not
        apply). Returns "" to carry on, or the unconfirmed-stop text (the print pauses; Resume retries)."""
        unit = self.units[d.unit]
        try:
            if not unit.holds_tail(d.slot):
                return ""
        except Exception:
            logging.exception("openace: asking %s whether it holds a tail failed", self._label(d))
            return ""
        self._progress("step", ("free_tail", "%s:%d" % (d.unit, d.slot)))
        timeout = float(self.config.retract_timeout_s)
        session = unit.snapshot().session
        sub = op + ":release-tail"
        motion = None
        try:
            motion = self._motion(unit, d.slot, sub, lambda token: unit.release_held_tail(d.slot, timeout, token),
                                  timeout)
        finally:
            if motion is None:
                # Raised between the issue and the stop (as `ace_feed` guards): the stop is still requested.
                self._adaptive_stop_completed(unit, d.slot, sub + ":stop", op, session, False, {})
        if not motion.issued:
            logging.info("openace: freeing the end of the %s spool was %s: %s", self._label(d),
                         "aborted" if motion.reason == "aborted" else "refused", motion.reason)
            return ""
        result = {}
        if not self._adaptive_stop_completed(unit, d.slot, sub + ":stop", op, session, motion.ok, result):
            return "could not confirm %s stopped after freeing the end of its spool; %s" % (
                self._label(d), retry_words(self))
        logging.info("openace: freeing the end of the %s spool: %s", self._label(d),
                     "done" if motion.ok else "did not complete (%s)" % motion.reason)
        return ""

    def _start_buffer(self, d, op, direction="feed", tip_shaping=False, release_tail=False):
        """`release_tail`: this head extrudes next (a re-select in a print, RESUME's, a screen Extrude),
        so a tail its unit holds is pushed clear first (RB-31 B4). Never from a load or an unload."""
        if direction not in ("feed", "rollback"):
            return "assist direction must be feed or rollback"
        if direction == "feed" and not self._buffer_required(d) and not self._print_assist(d):
            return ""
        unit = self.units[d.unit]
        if not self._buffer_mode(unit):
            return "assist_mode: buffer is required"
        if direction == "rollback":
            if not unit.capabilities().assist.rollback:
                return "rollback assist is unsupported on this unit"
            # Operator (2026-09-20): rollback assist is the default unload on ACE 2; the driver's
            # stop protocol (confirmed stops, watchdogs) is the safeguard, not a config token.
        if direction == "feed":
            if self._on_tail(d):
                # Nothing to assist: the head pulls the tail itself -- unless the unit still grips it.
                return self._release_held_tail(d, op) if release_tail else ""
            why = self._buffer_preflight(d)
            if why:
                return why
        old = self.buffer_owners.get(d.head)
        if old is not None:
            if old.destination == d and old.session == unit.snapshot().session \
                    and old.state == ASSIST_ENABLED and old.direction == direction:
                return ""
            return "assist owner is unresolved; recover before starting another"
        snap = unit.snapshot()
        owner = self.buffer_owners.create(
            owner_id=self._op("buffer"), head=d.head, unit=d.unit, slot=d.slot,
            session=snap.session, state=ASSIST_STARTING, reason="", destination=d,
            abort_scope=op, mode="buffer", direction=direction,
            regulation="device buffer; no length bound or USB-loss guarantee",
            tip_shaping=bool(tip_shaping and direction == "rollback"))
        owner_operation = self.operation_manager.ensure(owner.owner_id, None, "assist")
        owner_operation.track_slot(d.unit, d.slot)
        parent_operation = self.operation_manager.handle(op)
        if parent_operation is not None:
            parent_operation.track_slot(d.unit, d.slot)
        sub = owner.owner_id + ":start"
        w = self._arm(lambda e: e.source == d.unit and e.session == snap.session and e.seq > snap.seq
                      and e.op_id == sub and e.kind in (EventKind.ASSIST_READY, EventKind.MOTION_FAULT),
                      self.config.stop_confirm_s, op)
        try:
            result = (unit.assist(d.slot, True, sub, purpose=AssistUse.REGULATED_PULL)
                      if direction == "feed" else unit.assist(
                          d.slot, True, sub, direction="rollback", purpose=AssistUse.REGULATED_PULL))
            if result.ok:
                self._settle(w)
            else:
                w.cancel()
            if result.ok and w.result == "event" and w.event.kind == EventKind.ASSIST_READY \
                    and not self._aborting(op) and owner.state == ASSIST_DROPPED:
                # TIP-02 §3: ended by the unit right after it started; the run goes unassisted and
                # the tip-shaping thread clears it after the run's barrier.
                return ""
            if result.ok and w.result == "event" and w.event.kind == EventKind.ASSIST_READY \
                    and not self._aborting(op) and owner.state != ASSIST_UNCERTAIN:
                owner.state = ASSIST_ENABLED
                return ""
        except Exception:
            self._buffer_fault(owner, "assist start raised; acceptance unknown")
            raise
        self._buffer_fault(owner, owner.warning or "assist start was not acknowledged")
        self._stop_buffer(d.head)
        return owner.warning or "assist start was not acknowledged; load refused"

    def _complete_buffer_stop(self, owner, stopped, reason):
        # Confirmation belongs to this exact owner, not whoever now occupies
        # the same head after the stop wait yielded.
        current = self.buffer_owners.get(owner.head) is owner
        if stopped:
            if current:
                self._drop_buffer_owner(owner.head)
            self.operation_manager.resolve(owner.owner_id)
            return True
        if current:
            if self._drop_on_failed_stop(owner):
                return False                   # TIP-02 §3.3: the caller clears it
            self._buffer_fault(owner, owner.warning or reason)
        else:
            # The old unit's unconfirmed stop remains real, without changing a
            # replacement head's load or assist record.
            self._mark_stop_pending(owner.unit, owner.owner_id)
        return False

    def _stop_buffer(self, head):
        owner = self.buffer_owners.get(head)
        if owner is None:
            return True
        if owner.state == ASSIST_STOPPING or owner.clearing:
            return False                   # another yielding path owns this owner's result
        owner.stopped_from = owner.state
        owner.state = ASSIST_STOPPING
        unit = self.units[owner.unit]
        edge = getattr(self, "_edge_stops", {}).pop(owner.owner_id, None)
        reason = ("the unit did not confirm %s stopped; %s" % (assist_words(owner), retry_words(self)))
        try:
            if edge is not None:
                # Confirm the existing inlet-edge ticket through the executor,
                # including its one fresh retry; never send a competing stop.
                stopped = self.motion_executor.finish_stop(
                    edge, timeout_s=self.config.stop_confirm_s).confirmed
            else:
                # Never retry queued start motion after abort, including a
                # start not written yet. Cancel its independent owner's parent.
                unit.cancel_pending(owner.owner_id)
                owner.stop_token = self._op("buffer-off")
                stopped = self._confirmed_stop(unit, owner.slot, owner.stop_token,
                                               assist=not owner.edge_stop_issued)
        except Exception as exc:
            classify = getattr(getattr(self, "printer", None), "is_safety_exception", lambda error: False)
            try:
                self._complete_buffer_stop(owner, False, "buffer assist-off raised: %s" % exc)
            except Exception as cleanup:
                if classify(exc):
                    raise exc from cleanup
                raise
            if classify(exc):
                raise
            return False
        return self._complete_buffer_stop(owner, stopped, reason)

    def assist_off(self, head):
        """Operator stop of a persistent owner; never a filament unload or state confirmation.

        Lifecycle/print checks belong to the binding. Stopping needs no heater, mounted-head or
        motion-enabled prerequisite. Existing stop evidence is retained on failure, and stopping
        one owner must not clear another operation's reservations or stop obligations.
        """
        if head not in self.topology.heads:
            return "head %s is not configured" % head
        if (self.operation_manager.has_workflows()
                or self._preparing_select is not None):
            return "an operation is in progress; use its stop/abort path"
        if head not in self.buffer_owners:
            if any(self.stop_pending.values()) or self.operation_manager.has_unresolved():
                return "a stop is still not confirmed; %s" % retry_words(self)
            return ""
        if not self._stop_buffer(head):
            return "the unit did not confirm the feed assist stopped; %s" % retry_words(self)
        return ""

    def stop_buffers(self, reason, uncertain=False, owner_ids=None, scope_check=None):
        """Stop owned assist; a failed RESUME may restrict this to its new owners.

        Recheck yielding binding scope before each owner, and never substitute a
        replacement owner for the one captured at entry. Shutdown is non-waiting.
        """
        for head, owner in list(self.buffer_owners.items()):
            if scope_check is not None and not scope_check():
                return
            if self.buffer_owners.get(head) is not owner:
                continue
            if owner_ids is not None and owner.owner_id not in owner_ids:
                continue
            if not uncertain and owner.state == ASSIST_DROPPED:
                # TIP-02 review M2: the tip-shaping thread is clearing it (or recovery will); a stop
                # sent into the slot's error never confirms, and must not settle the owner it settles.
                continue
            if not uncertain and owner.state == ASSIST_STOPPING:
                # Another yielding stop owns this exact owner's result. A lifecycle poll is not
                # failed confirmation and must not discard the verified filament source.
                continue
            if uncertain:
                # A shutdown/disconnect cannot confirm anything: the head's state is uncertain, and
                # the assisting slot is the source in play (RB-28 Invariant S).
                self._assist_uncertain(head, owner.destination)
                # The priority off must not overtake an unsent start that could turn assist back on
                # after shutdown. Cancel by the start's transport parent, not the ended selection.
                try:
                    self.units[owner.unit].cancel_pending(owner.owner_id)
                except Exception as exc:
                    reason = "%s; pending assist cancellation raised: %s" % (reason, exc)
                self._buffer_fault(owner, reason)
            elif owner.state == ASSIST_UNCERTAIN or not self.units[owner.unit].snapshot().connected:
                # Already faulted, or the link is gone: nothing to send, nothing moved; the record
                # keeps its historical destination and the stop stays unresolved.
                self._buffer_fault(owner, reason, preserve_load=True)
            elif not self._stop_buffer(head):
                if (self.buffer_owners.get(head) is not owner
                        or (scope_check is not None and not scope_check())):
                    continue
                # Live 2026-09-20: a completed print marked its loaded head unknown here for no
                # reason. Assist-off confirmed leaves the filament exactly where it was; only an
                # unconfirmed stop makes the record uncertain -- keeping its source (RB-28).
                self._assist_uncertain(head, owner.destination)

    def unowned_assist_ids(self):
        """Assist owners that belong to no live operation: the print's own feed assist (a load hands
        its owner to the print when it completes), or one an ended or recovery-held operation left
        behind. An owner whose creating operation is still running -- a load or unload a person
        started while the print is paused, or a RESUME's re-selection -- or that a running selection
        has borrowed is that operation's to stop, never anyone else's."""
        live = self.operation_manager.live_owner_for_scope
        return {owner.owner_id for owner in self.buffer_owners.values()
                if not any(scope is not None and live(scope) is not None
                           for scope in (owner.abort_scope, owner.borrowed_by))}

    def pause_assist_ids(self, unit=None):
        """What a print pause switches off: the assist no live operation owns, plus, when the pause
        comes from a fault on `unit`, every owner on that unit. A live operation's owner on a healthy
        unit is left to that operation. An owner already uncertain is left out: nothing can be sent to
        it, and it keeps its stop obligation for recovery."""
        ids = self.unowned_assist_ids()
        if unit is not None:
            ids |= {owner.owner_id for owner in self.buffer_owners.values() if owner.unit == unit}
        return {owner.owner_id for owner in self.buffer_owners.values()
                if owner.owner_id in ids and owner.state != ASSIST_UNCERTAIN}

    def _cleanup_unhanded_assist(self, op_id):
        """A failed completed workflow may still own an assist awaiting handoff.

        Stop only that creating scope's owners. A newer owner on the same head
        is not its cleanup, and a completed workflow record is never recreated.
        """
        owner_ids = {owner.owner_id for owner in self.buffer_owners.values()
                     if owner.abort_scope == op_id}
        self.stop_buffers("workflow assist handoff did not complete", owner_ids=owner_ids)

    def hold_assist_cleanup(self, owner_ids, reason, scope_check=None):
        """Retain exact owners if binding cleanup raises before confirming them."""
        for owner in list(self.buffer_owners.values()):
            if scope_check is not None and not scope_check():
                return
            if self.buffer_owners.get(owner.head) is owner and owner.owner_id in owner_ids:
                self._buffer_fault(owner, reason)

    def run_with_assist(self, d, fn):
        """Run a vendor macro that pulls filament from the ACE (EXTRUDE_FILAMENT) inside a guarded
        printer operation with the feed assist on. Returns "" or the reason the head is now
        uncertain: an existing owner must be the enabled FEED owner of this
        destination in the unit's current connected session; the head, printer motion and (when the
        assist is started here) unit resources are reserved for the run; queued motion is settled
        even when the macro raised, and a missing or failed barrier is a motion obligation the
        operation keeps (reservations held, `recover` re-runs the barrier); the assist started here is
        always stopped again, its failure reported; an unsettled end or an unconfirmed assist-off
        marks the head unknown."""
        from .reservations import unit_keys
        if self.stop_pending.get(d.unit):
            return "unit %s has not confirmed that it stopped; %s" % (d.unit, retry_words(self))
        unit = self.units[d.unit]
        snap = unit.snapshot()
        if not snap.connected:
            return "unit %s is not connected" % d.unit
        owner = self.buffer_owners.get(d.head)
        if owner is not None and not (owner.state == ASSIST_ENABLED and owner.destination == d
                                      and owner.session == snap.session
                                      and owner.direction == "feed"):
            logging.info("openace: assist owner on %s is %s (%s, %s)", d.head, owner.state, owner.direction,
                         owner.destination)
            return "the feed assist on head %s is still busy; %s" % (d.head, retry_words(self))
        started = owner is None
        op = self._op("purge")
        keys = ["head:%s" % d.head, "printer:motion"]
        if started:
            keys += unit_keys(d.unit, d.slot, unit.capabilities())
        else:
            leased = [k for k in unit_keys(d.unit, d.slot, unit.capabilities())
                      if self.operation_manager.holder(k) not in (None, owner.owner_id)]
            if leased:
                return "resources busy: %s" % leased
        operation = self.operation_manager.open(op, d.head, "purge", keys)
        if operation is None:
            busy = [k for k in keys if self.operation_manager.holder(k) not in (None, op)]
            return "resources busy: %s" % busy
        problems = []
        settled = True                                   # nothing has moved until the vendor macro runs
        operation.begin_printer(self._printer_operation_horizon())
        try:
            if started:
                # RB-31: a held tail is pushed clear before the extrude; its own words, not the assist's.
                why = self._release_held_tail(d, op) if self._on_tail(d) else ""
                if why:
                    problems.append(why)
                    return "; ".join(problems)
                why = self._start_buffer(d, op)
                if why:
                    problems.append("feed assist could not be started: %s" % why)
                    return "; ".join(problems)
            settled = False                              # the macro owes a barrier from here on
            try:
                fn()
            except Exception as exc:                     # the macro's own error is still reported
                problems.append("the vendor macro failed: %s" % exc)
            settle = getattr(self.printer, "settle_motion", None)
            if settle is None:
                why = "this printer adapter cannot settle motion"
            else:
                try:
                    settled, why = settle()
                except Exception as exc:
                    settled, why = False, "the motion barrier raised: %s" % exc
            if not settled:
                problems.append("motion did not settle after the purge: %s" % why)
                operation.hold_motion(op + ":settle", why)
            if started and not self._stop_buffer(d.head):
                problems.append("feed assist could not be confirmed off after the purge")
            if not settled or (started and d.head in self.buffer_owners):
                self._assist_uncertain(d.head, d)
            return "; ".join(problems)
        finally:
            # The outer exit path, reached by an exception too (Codex: an assist start that raised
            # AFTER the unit accepted it left the slot assisting): an assist this operation started
            # and has not confirmed off is stopped here, and the head is unknown if that fails.
            if started and d.head in self.buffer_owners:
                if not self._stop_buffer(d.head):
                    self._assist_uncertain(d.head, d)
            if settled and not (started and d.head in self.buffer_owners):
                operation.finish(Commit())
            else:
                unresolved = (d.unit,) if started and d.head in self.buffer_owners else ()
                operation.finish(HoldForOperator("purge cleanup requires recovery", unresolved,
                                                 "" if settled else why))

    def _reconcile_buffer_unit(self, unit_id):
        unit = self.units[unit_id]
        if not self._buffer_mode(unit):
            return True
        snap = unit.snapshot()
        if self._buffer_sessions.get(unit_id) == snap.session and not self.stop_pending.get(unit_id):
            return True
        if not snap.connected:
            return False
        # No owner is allowed to survive a session boundary unnoticed, even if a full buffer is idle.
        results = [self._confirmed_stop(unit, slot, self._op("buffer-reconcile"), assist=True)
                   for slot in range(unit.capabilities().slots)]
        if all(results):
            self._buffer_sessions[unit_id] = snap.session
            return True
        key = self._op("buffer-reconcile")
        operation = self.operation_manager.open(
            key, None, "buffer-reconcile", unit_keys(unit_id, 0, unit.capabilities()))
        if operation is None:
            operation = self.operation_manager.ensure(key, None, "buffer-reconcile")
        operation.finish(HoldForOperator("buffer assist reconciliation failed", (unit_id,)))
        return False

    def _prepare_buffer_selection(self, d, needs_change, op, keys):
        owners = {o.owner_id for o in self.buffer_owners.values()}
        if any(self.operation_manager.holder(k) not in (None, op) and
               self.operation_manager.holder(k) not in owners for k in keys):
            return "resources busy"
        for head, owner in list(self.buffer_owners.items()):
            if owner.state != ASSIST_ENABLED:
                return "the unit did not confirm the feed assist stopped; %s" % retry_words(self)
            if owner.destination == d and not needs_change and owner.state == ASSIST_ENABLED:
                continue  # retain lease through every potentially yielding preparation below
            elif not self._stop_buffer(head):
                return "could not confirm previous head assist stopped"
        if self._buffer_required(d) and not self.buffer_owners.get(d.head):
            if not self._reconcile_buffer_unit(d.unit):
                return "the feed assist could not be set up; %s" % retry_words(self)
        if self._aborting(op):
            return "selection preparation (cancelled): " + self._aborting(op)
        owner = self.buffer_owners.get(d.head)
        if owner is not None:
            # Atomic borrow: no yielding until the caller acquires the operation keys. The selection
            # owns the assist until `_lease_buffer` hands it back, so a pause poll leaves it alone.
            self.operation_manager.borrow_lease(owner.owner_id)
            owner.borrowed_by = op
        return ""

    def _lease_buffer(self, head):
        owner = self.buffer_owners.get(head)
        if owner is not None:
            unit = self.units[owner.unit]
            self.operation_manager.restore_lease(
                owner.owner_id, unit_keys(owner.unit, owner.slot, unit.capabilities()))
            self.buffer_owners.handoff(head)
