"""RB-28 P1: identify filament openACE did not load, at a head with two or more ACE routes.

Owner (2026-11-30, Q1/Q9): on each slot of that head, a slow measured push, then a pull back. The slot
whose filament is in the head does not move either way (held at the cold nozzle or by the extruder); the
others do. Exactly one -> that is the occupant, recorded in transit, and the change carries on unloading
it. Anything else -> an alert that says what each slot did; nothing else moves, and the next press runs
the identification again.

Two independent tests per route (owner note, revision 9.1): the pull runs whatever the push did, so a
bystander wedged at the hub by the occupant (stalled forward, moved back) is detected and its retreat
clears that hub. The pull is `max(forward, push - p1_net_back)`, so however many presses rerun this, a
slot ends at most one push length behind where it started (`p1_net_back` lives in the parked record and
is dropped by the slot's next forward move).
"""
from typing import Dict, List, Optional, Tuple

from ..model.loaded import HeadLoad
from ..model.topology import Destination
from .operations import Abort, Commit
from .reservations import unit_keys
from .unit_caps import accepts_speed, measures_travel
from .wording import job_retry_words, retry_words

MOVED, STALLED, PARTIAL = "moved", "stalled", "partial"


class HeadIdentifyMixin:
    def _ace_routes(self, head: str) -> List[Destination]:
        return [Destination(head, unit, slot)
                for (unit, slot), fed in sorted(self.topology.wiring.items()) if fed == head]

    def _needs_identify(self, head: str, load: HeadLoad, caps) -> bool:
        """Sourceless filament at a head with two or more ACE routes (R-j, R-l)."""
        return bool(caps.toolhead_sensor and load.state == "unknown" and load.destination is None
                    and len(self._ace_routes(head)) >= 2 and self._presence(head, caps) is True)

    def needs_identify(self, head: str) -> bool:
        """Public form of `_needs_identify` for the binding's resume (AUD-05 review): sourceless
        filament at a head with two or more ACE routes, its sensor reading present."""
        caps = self.printer.capabilities().heads.get(head)
        return bool(caps is not None and self._needs_identify(head, self.loaded.get(head), caps))

    def identify_occupant(self, head: str) -> Tuple[bool, str]:
        """Run P1 on `head`. (True, "") with the occupant recorded in transit; (False, text) otherwise,
        `text` the alert (or why it could not run). Runs as its own operation, before any heat."""
        op = self._op("identify")
        routes = self._ace_routes(head)
        keys = ["head:%s" % head]
        for d in routes:
            unit = self.units.get(d.unit)
            if unit is not None:
                keys += unit_keys(d.unit, d.slot, unit.capabilities())
        keys = list(dict.fromkeys(keys))
        operation = self.operation_manager.open(op, head, "identify", keys)
        if operation is None:
            return False, "the slots of head %s are in use by another operation" % head
        self.identify_status = {"head": head, "state": "identifying", "routes": {}}
        try:
            results = {}  # type: Dict[Destination, dict]
            for d in routes:
                if self._closed(op) or self._aborting(op):
                    break
                results[d] = self._p1_route(d, op)
                self.identify_status["routes"][str(d)] = dict(results[d])
            if self._closed(op) or self._aborting(op):
                why = self._closed(op) or self._aborting(op) or "stopped"
                operation.finish(Abort(why))
                return False, why
            occupant = self._p1_verdict(results)
            if occupant is None:
                text = self._p1_alert(head, results)
                self.identify_status.update(state="unidentified", alert=text)
                operation.finish(Abort(text))
                return False, text
            ident = self.identities.get("%s:%d" % (occupant.unit, occupant.slot))
            self.loaded.forget_last_through(head)      # PURGE-02: openACE did not load it
            if self.loaded.mark_in_transit(head, occupant, ident) is False:
                operation.finish(Abort("persist"))
                return False, ("could not record the filament in head %s on disk; fix persistence "
                               "(save_variables) and retry" % head)
            self.identify_status.update(state="identified", occupant=str(occupant))
            operation.finish(Commit())
            return True, ""
        except Exception as original:
            critical = self.operation_manager.cleanup_exception(
                op, original, lambda: self.abort(op, "internal error while identifying the filament", head),
                "identification")
            if critical is not None:
                raise critical from original
            raise

    # ----- one route -----------------------------------------------------------------------------
    def _p1_route(self, d: Destination, op: str) -> dict:
        unit = self.units.get(d.unit)
        if unit is None:
            return {"result": "gone"}
        snap = unit.snapshot()
        if not snap.connected:
            return {"result": "disconnected"}
        if d.slot >= len(snap.slots) or snap.slots[d.slot].present is not True:
            return {"result": "empty"}
        if not measures_travel(unit):
            return {"result": "unmeasured"}
        push = int(self.config.tip_identify_push_mm)
        record = self.loaded.parked(d)
        hub, _head_mm = self._distances(d)
        if record is not None and record.get("out_mm") is not None and hub is not None \
                and float(record["out_mm"]) <= float(hub) - push - float(self.config.hub_margin_mm):
            # An RB-25 staged slot parked behind its hub merge: it cannot be the occupant.
            return {"result": "staged", "push": MOVED, "pull": MOVED, "forward_mm": 0.0, "back_mm": 0.0}
        net_back = float((record or {}).get("p1_net_back") or 0.0)
        forward, why = self._p1_moves(unit, d, op, "push", push)
        if why:
            return {"result": "unmeasured", "reason": why}
        pull_len = max(forward, push - net_back)
        back, why = self._p1_moves(unit, d, op, "pull", pull_len) if pull_len > 0 else (0.0, "")
        if why:
            return {"result": "unmeasured", "reason": why, "forward_mm": forward}
        moved_mm = float(self.config.tip_identify_moved_mm)
        result = {"push": self._p1_class(forward, push, moved_mm),
                  "pull": MOVED if pull_len <= 0 else self._p1_class(back, pull_len, moved_mm),
                  "forward_mm": round(forward, 1), "back_mm": round(back, 1)}
        result["result"] = "measured"
        self._p1_record(d, record, forward, back, net_back)
        return result

    @staticmethod
    def _p1_class(travel, asked, moved_mm):
        if travel >= asked - moved_mm:
            return MOVED
        if travel < moved_mm:
            return STALLED
        return PARTIAL

    def _p1_moves(self, unit, d, op, direction, length) -> Tuple[float, str]:
        """Measured steps of `tip_identify_step_mm`, slow, stopping at a stall (a step that delivers
        under half its command). Returns (travel_mm, why-not-measured)."""
        step = int(self.config.tip_identify_step_mm)
        speeds = unit.capabilities().speeds
        speed = int(speeds.min_mm_s) if accepts_speed(unit) and speeds is not None else None
        done, commanded, index = 0.0, 0.0, 0
        while commanded < length - 0.5:
            mm = max(1, int(round(min(step, length - commanded))))
            commanded += mm
            sub = "%s:%s:%s:%d:%d" % (op, direction, d.unit, d.slot, index)
            index += 1
            timeout = self.config.feed_timeout_s
            if direction == "push":
                issue = (lambda s, mm=mm: unit.feed(d.slot, mm, timeout, s, speed_mm_s=speed)) if speed else \
                    (lambda s, mm=mm: unit.feed(d.slot, mm, timeout, s))
            else:
                issue = (lambda s, mm=mm: unit.retract(d.slot, mm, timeout, s, speed_mm_s=speed)) if speed else \
                    (lambda s, mm=mm: unit.retract(d.slot, mm, timeout, s))
            self.operation_manager.handle(op).track_slot(d.unit, d.slot)
            result = self._motion(unit, d.slot, sub, issue, timeout + 1)
            if not result.ok and not result.issued:
                return done, "the unit refused the move: %s" % result.reason
            obs = result.observation
            if obs is None or not obs.measured:
                return done, "the unit did not measure the move"
            travel = abs(float(obs.travel_mm))
            done += travel
            if not result.ok or travel < mm / 2.0:
                break
        return done, ""

    def _p1_record(self, d, record, forward, back, net_back):
        """Where the slot is now: its record moves by the net travel; `p1_net_back` grows by how far
        this run left it behind where it started (never below 0)."""
        new_net = max(0.0, net_back + back - forward)
        net = forward - back
        if record is None and abs(net) < 0.5 and not new_net:
            return
        out = record.get("out_mm") if record is not None else 0.0
        exact = bool(record.get("exact")) if record is not None else True
        if out is None:
            self.loaded.set_parked(d, None, p1_net_back=new_net)
            return
        self.loaded.set_parked(d, max(0.0, float(out) + net), exact=exact,
                               low_mm=(record or {}).get("low_mm"), p1_net_back=new_net)

    # ----- verdict ---------------------------------------------------------------------------------
    @staticmethod
    def _p1_verdict(results) -> Optional[Destination]:
        occupants = [d for d, r in results.items()
                     if r.get("result") == "measured" and r["push"] == STALLED and r["pull"] == STALLED]
        if len(occupants) != 1:
            return None
        for d, r in results.items():
            if d == occupants[0]:
                continue
            if r.get("result") == "staged":
                continue
            if r.get("result") != "measured" or r["pull"] != MOVED or r["push"] == PARTIAL:
                return None
        return occupants[0]

    def _p1_alert(self, head, results) -> str:
        parts = []
        for d, r in results.items():
            label = self._label(d)
            kind = r.get("result")
            if kind == "disconnected":
                parts.append("%s's ACE is disconnected" % label)
            elif kind == "gone":
                parts.append("%s's ACE is not attached" % label)
            elif kind == "empty":
                parts.append("%s reads empty" % label)
            elif kind == "unmeasured":
                parts.append("%s could not measure its moves" % label)
            elif kind == "staged":
                parts.append("%s is parked behind its hub" % label)
            elif r["push"] == MOVED and r["pull"] == MOVED:
                parts.append("%s moved freely" % label)
            elif r["push"] == STALLED and r["pull"] == STALLED:
                parts.append("%s would not move either way" % label)
            elif r["push"] == STALLED and r["pull"] == MOVED:
                parts.append("%s was blocked going forward and moved back" % label)
            else:
                parts.append("%s moved %s mm forward and %s mm back" % (label, r.get("forward_mm"),
                                                                       r.get("back_mm")))
        return ("head %s has filament openACE did not load and could not match to a spool: %s. Remove "
                "the filament from head %s, or check those spools, then %s"
                % (head, ", ".join(parts), head, job_retry_words(self)))
