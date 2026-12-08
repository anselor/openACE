"""RB-25C rev 10 (docs/design/2026-12-07-rb25-unknown-routes-converge.md §3.4.1-§3.4.4): the bounds of the swap
pair, the alternation in which an incoming slot B probes toward the head's sensor and an occupant is stepped back
from it until B passes.

  * B is bounded by its own pair start. Its reverse travel is read by two counts, the decoder and the motor; B
    retreats to its start by the larger (never behind it under either truth) and must then be at least
    `hub_margin_mm + hub_spring_mm` behind this round's contact by the smaller, before the occupant moves.
  * The ACE slot-empty flag of either slot stops the pair.
  * The occupant's steps are clipped at its expected clear point E (below it a fixed contact is the merge
    contact), judged past it over a 200 mm window, and never take it past its bound U; with no U it takes no
    steps past its plan withdrawal.
  * Reverse commands are sized from the highest decoder/motor ratio seen for the slot (§3.4.1, S-a).

Nothing here is printer-specific: a target's dev-time route values come through optional printer hooks
(`expected_clear_mm`, `route_mm`, `interim_occupant_bound_mm`) and are used only where nothing is measured.
"""
import logging
import math

from ..model.topology import Destination
from .typed_failure import OutcomeClass as C, TypedFailure
from .wording import job_retry_words

NO_PROGRESS_WINDOW_MM = 200.0     # shipped: occupant withdrawal past E over which a fixed contact stops the pair
FEEDER_GRIP_MARGIN_MM = 100.0     # shipped: the feeder's grip behind rest (§3.4.4)
REVERSE_RESOLUTION_MM = 5.0       # no reverse command under this; P_lo within it of 0 is not a stop
FIRST_REVERSE_MM = 50.0           # the first reverse of a slot with no ratio seen
UNSEEN_RATIO = 1.3                # ... is sized for a ratio up to this (code review S2: A4 read 1.25)
NO_PROGRESS_COMMANDS = 2          # consecutive reverse commands reading under 5 mm stop (owner: 2 no-progress tries)
SIZING_HEADROOM = 1.1             # the main chunk leaves this much for a ratio that rises between commands
RATIO_REPORT_BAND = 0.10          # a reverse decoder/motor ratio outside 1 +- this is reported (evidence only)
RATIO_REPORT_MIN_MM = 50.0        # ... on a command of at least this length
CREEP_SLACK_MM = 25.0             # HUB_BLOCK_SLACK_MM: a contact this far nearer B's start is creep
OUT_BACKOFF_MM = 150.0            # §3.0.2 S-b: an `in_transit_out` slot's back-off from its localized contact
MAX_SIZED_COMMANDS = 8            # one sized reverse: main chunk and top-ups
# Steps past a plan, on a bound measured from REST, stop at this share of it: only the feeder's grip lies behind it
REST_BOUND_STEP_SHARE = 0.92
START_REST, START_CLEAR = "rest", "clear"   # slot_distances' position kinds (B's pair start, §3.4.1 rev 11b)


def reverse_command_mm(remainder, r_max, main=True):
    """One reverse command (commanded length, which tracks the motor) toward a target `remainder` mm away by
    the larger count: the first of a slot with no ratio seen is at most 50 mm / 1.3; the main chunk is the
    remainder / (1.1 x r_max); top-ups the remainder / r_max. 0 under the 5 mm resolution."""
    if remainder is None or not math.isfinite(remainder) or remainder < REVERSE_RESOLUTION_MM:
        return 0
    if r_max is None:
        mm = min(remainder, FIRST_REVERSE_MM) / UNSEEN_RATIO
    elif main:
        mm = remainder / (SIZING_HEADROOM * r_max)
    else:
        mm = remainder / r_max
    mm = int(math.floor(mm))
    if mm < REVERSE_RESOLUTION_MM:
        # a remainder of 5 mm or more is closed with the smallest command, when that overshoots by under 5 mm
        ratio = r_max if r_max is not None else UNSEEN_RATIO
        return int(REVERSE_RESOLUTION_MM) if REVERSE_RESOLUTION_MM * ratio - remainder < REVERSE_RESOLUTION_MM else 0
    return mm


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def reverse_counts(move, commanded):
    """(decoder, motor) magnitudes of one reverse command's raw reading, for the ratio table and the evidence
    (RB-34: read from the result's `decoder_mm` / `motor_mm`, never from `actual_mm`, which is the credited
    smaller count). The motor is the decoder's when the unit reports no motor count; (None, None) when the
    decoder was unusable or nothing was measured."""
    if not isinstance(move, dict):
        return None, None
    decoder = move.get("decoder_mm") if "decoder_mm" in move else move.get("actual_mm")
    if move.get("decoder_usable") is False or not _finite(decoder):
        return None, None
    decoder = abs(float(decoder))
    motor = move.get("motor_mm")
    return decoder, (abs(float(motor)) if _finite(motor) else decoder)


def move_bounds(move):
    """(lo, hi) of one result: `actual_mm` the credited smaller count, `high_mm` the larger (RB-34); hi = lo when
    the result carries no `high_mm`. (None, None) when nothing was measured."""
    if not isinstance(move, dict) or not _finite(move.get("actual_mm")):
        return None, None
    lo = abs(float(move["actual_mm"]))
    high = move.get("high_mm")
    return lo, (max(lo, abs(float(high))) if _finite(high) else lo)


def _mm_text(value):
    return "unusable" if not _finite(value) else "%g mm" % round(abs(float(value)), 1)


def pair_stop(kind, text):
    """A stop of the pair (refused idle, a pause in a print): the load does not retry it."""
    return TypedFailure({C.INSPECT}, text, {"pair_stop": kind})


def is_pair_stop(reason) -> bool:
    return bool((getattr(reason, "detail", None) or {}).get("pair_stop"))


class PairBoundsMixin:
    # ----- reverse readings ---------------------------------------------------------------------------------
    _reverse_command_mm = staticmethod(reverse_command_mm)

    def _ratio_key(self, d):
        try:
            session = self.units[d.unit].snapshot().session
        except Exception:
            session = None
        return (d.unit, d.slot), session

    def _r_max(self, d):
        """The highest reverse decoder/motor ratio (or its inverse, whichever is above 1) seen for `d` in this
        unit session; None when none was seen."""
        key, session = self._ratio_key(d)
        seen = self.__dict__.get("_reverse_ratio", {}).get(key)
        return seen[1] if seen is not None and seen[0] == session else None

    def _note_reverse(self, d, commanded, decoder, motor):
        """After every reverse command: the slot's highest ratio, and an anomaly for the pair's evidence."""
        if d is None or decoder is None or motor is None or decoder <= 0 or motor <= 0:
            return
        if commanded is not None and float(commanded) < REVERSE_RESOLUTION_MM:
            return
        ratio = decoder / motor
        high = max(ratio, 1.0 / ratio)
        key, session = self._ratio_key(d)
        table = self.__dict__.setdefault("_reverse_ratio", {})
        seen = table.get(key)
        if seen is None or seen[0] != session or high > seen[1]:
            table[key] = (session, high)
        pb = self.__dict__.get("_pair")
        if (pb is not None and d in (pb.get("_b"), pb.get("_occ")) and max(decoder, motor) >= RATIO_REPORT_MIN_MM
                and abs(ratio - 1.0) > RATIO_REPORT_BAND and str(d) not in pb["_reported"]):
            pb["_reported"].add(str(d))
            pb["anomalies"].append({"slot": self._label(d), "source": str(d), "decoder_mm": round(decoder, 1),
                                    "motor_mm": round(motor, 1), "ratio": round(ratio, 3)})
            # the log line is the observation's own (`ObservationMixin._note_counts`, RB-34 §4)

    def _slot_reads_empty(self, d) -> bool:
        try:
            snap = self.units[d.unit].snapshot()
            return d.slot < len(snap.slots) and snap.slots[d.slot].present is False
        except Exception:
            return False

    def _sized_reverse(self, d, op, tag, remaining, account, watch=(), require_clear=True, timeout_s=None,
                       frozen=None, rows=None, row_key="backoff"):
        """Reverse `d` toward a target: `remaining()` is what is left by its own count; each command is sized by
        `reverse_command_mm`; `account(lo, hi, commanded)` books it (RB-34: the smaller and the larger count). The slot-empty flag of `d` and of
        every slot in `watch` is read before each command. Returns '' or the reason (slot-empty: `pair_stop`)."""
        frozen = frozen or self._adaptive_freeze(d)
        main = True
        idle = 0
        recent = []                   # (encoder, motor) of each command, quoted by a no-progress stop (M3)
        for index in range(MAX_SIZED_COMMANDS):
            r = self._r_max(d)
            mm = reverse_command_mm(remaining(), r, main=main)
            if r is not None:
                main = False
            if not mm:
                return ""
            maximum = int(self.units[d.unit].capabilities().max_feed_mm or 0) or mm
            mm = min(mm, maximum)
            for slot in (d,) + tuple(watch):
                if self._slot_reads_empty(slot):
                    return self._pair_slot_empty(slot)
            move = self._adaptive_backoff_once(d, op, "%s:%d" % (tag, index), mm, frozen, require_clear=require_clear,
                                               rollback=True, timeout_s=timeout_s)
            decoder, motor = reverse_counts(move, mm)
            lo, hi = move_bounds(move)
            if rows is not None:
                # RB-34: one meaning of `actual_mm` everywhere (the credited smaller count); the raw counts beside it
                rows.append({"source": str(d), row_key: {"actual_mm": lo, "high_mm": hi, "decoder_mm": decoder,
                                                         "motor_mm": move.get("motor_mm") if isinstance(move, dict)
                                                         else None, "commanded_mm": mm,
                                                         "reason": str(move.get("reason") or "")}})
            if move.get("reason"):
                if self._slot_reads_empty(d):
                    return self._pair_slot_empty(d)
                return move["reason"]
            if lo is None:
                return TypedFailure({C.INSPECT}, "%s's pull-back has no measured travel" % self._label(d))
            account(lo, hi, mm)
            # owner rule: a short move is progress; stop after 2 in a row with none (the filament, by the
            # smaller count: a slipping gear turns the motor and moves nothing; a torn encoder count credits 0)
            # (MotionProgress's rule: under min(5 mm, a tenth of the command) is no progress)
            idle = idle + 1 if lo < min(REVERSE_RESOLUTION_MM, 0.1 * mm) else 0
            recent.append((decoder, move.get("motor_mm")))
            if idle >= NO_PROGRESS_COMMANDS:
                seen = recent[-idle:]
                quoted = "; ".join("encoder %s, motor %s" % (_mm_text(dec), _mm_text(mot)) for dec, mot in seen)
                return pair_stop("slip", "%s did not move back: %d pull-backs in a row measured under %d mm by the "
                                 "smaller count (%s)" % (self._label(d), idle, int(REVERSE_RESOLUTION_MM), quoted))
        return ""

    # ----- E and U (§3.4.4) ---------------------------------------------------------------------------------
    def _target_hook(self, name, *args):
        hook = getattr(self.printer, name, None)
        if hook is None:
            return None
        try:
            value = hook(*args)
        except Exception:
            logging.exception("openace: the printer target's %s failed", name)
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            return None
        return float(value)

    def _head_slots(self, head):
        return [Destination(h, u, s) for (u, s), h in sorted(self.topology.wiring.items())
                if h == head and self._rb25(Destination(h, u, s))]

    def _expected_clear(self, occupant):
        """(E, where it came from): how far `occupant` must be withdrawn from the head's sensor before a fixed
        contact stops meaning "not clear yet". The larger of its own `clear_mm` and the head's value: measured
        (head_mm - hub_mm + margin of any slot; the other slots' `clear_mm`) first, the target's shipped value
        only for a head with nothing measured. (None, None) when nothing is known."""
        margin = float(self.config.hub_margin_mm)
        own = self._routes(occupant)[0]
        terms = []
        for other in self._head_slots(occupant.head):
            hub, head = self._distances(other)
            if hub is not None and head is not None:
                # RB-34 (N2): E is far-side (how far a withdrawal must go to clear): the route's larger count
                terms.append(float(self._head_hi(other)) - float(hub) + margin)
            if other != occupant:
                clear = self._routes(other)[0]
                if clear is not None:
                    terms.append(float(clear))
        head_value, source = (max(terms), "measured") if terms else (None, None)
        if head_value is None and own is None:
            head_value = self._target_hook("expected_clear_mm", occupant.head)
            source = "target" if head_value is not None else None
        if own is not None and (head_value is None or float(own) >= head_value):
            return int(own), "own"
        if head_value is None:
            return None, None
        return int(round(head_value)), source

    def _rest_anchored_bound(self, d, own=None):
        """(U, source) from the sources that say where `d`'s rest is (§3.4.4 rev 11b, B1): this load's run from REST
        x 0.92 (`own` = (bound, from_rest) of its current load), its measured `head_mm`, the target's shipped route,
        each of the last two less the feeder's grip. The MAX of those known: each alone is a safe bound. All are
        distances from the head's sensor, the basis of W. (None, None) when none is known."""
        terms = []
        if own is not None and own[0] is not None and own[1]:
            terms.append((float(own[0]) * REST_BOUND_STEP_SHARE, "rest_run"))
        _hub, head = self._distances(d)
        if head is not None:
            terms.append((float(head) - FEEDER_GRIP_MARGIN_MM, "head_mm"))
        route = self._target_hook("route_mm", d.head, self._label(d))
        if route is not None:
            terms.append((route - FEEDER_GRIP_MARGIN_MM, "route"))
        if not terms:
            return None, None
        return max(terms, key=lambda t: t[0])

    def _slot_bound(self, d, own=None):
        """(U, source): the rest-anchored bound (§3.4.4 sources 1-3); only when none is known, the largest
        start-anchored value (a run from a non-REST start, `start_back_mm`, `reach_mm`: what `own` holds, else the
        route's reach); else the target's interim bound. (None, None) when nothing is known."""
        u, source = self._rest_anchored_bound(d, own)
        if u is not None:
            return u, source
        start = own[0] if own is not None and own[0] is not None and not own[1] else self._routes(d)[1]
        if start is not None:
            return float(start), "start"
        interim = self._target_hook("interim_occupant_bound_mm", d.head)
        if interim is not None:
            return interim, "interim"
        return None, None

    def _occupant_bound(self, occupant, recipe):
        """(U, where it came from): the furthest `occupant` may be withdrawn from the head's sensor by the larger
        reverse count (§3.4.4 rev 11b). Its current load's own bound is the one frozen with the plan (the head record
        may name the incoming slot by now)."""
        own = (recipe or {}).get("rb25c_own")
        if own is None:
            own = self._retract_bound(occupant)
        return self._slot_bound(occupant, own)

    def _pair_floor(self, b):
        """F (§3.4.1 rev 11b, S1/S2): how far B may go behind its pair start by the larger count, only so far as the
        80 mm clearance needs. min(80, U_B - back_hi) for a parked CLEAR start with its count from the sensor and
        a rest-anchored U_B, where `back_hi` is the start record's larger count (RB-34 N8: `back_hi_mm`); a record
        with only `back_mm` puts it on the larger count by B's highest reverse ratio (this session's, which
        includes this pair's own retreats: F is set when first needed, after one); 0 for anything else (REST
        already lies past U_B, a localization point made its own 80 mm back-off, an unknown or in-transit start,
        or no ratio measured to scale by)."""
        start = getattr(self, "_rb25c_start", None)
        if start is None or start[0] != b or start[1] != START_CLEAR or not start[2]:
            return 0.0
        u_b, _source = self._rest_anchored_bound(b)
        if u_b is None:
            return 0.0
        back_hi = start[3] if len(start) > 3 and start[3] is not None else None
        if back_hi is None:
            ratio = self._r_max(b)
            if ratio is None:
                return 0.0
            back_hi = float(start[2]) * ratio
        clearance = float(self.config.hub_margin_mm) + float(self.config.hub_spring_mm)
        return max(0.0, min(clearance, u_b - float(back_hi)))

    # ----- the pair -----------------------------------------------------------------------------------------
    def _pair_begin(self, b, occupant, recipe, status, context, op=None, frozen=None):
        e, e_source = self._expected_clear(occupant)
        u, u_source = self._occupant_bound(occupant, recipe)
        w = float(recipe.get("clearance_observed_mm", 0.0) or 0.0)
        # never below what was credited (a plan step that credited a 0 mm observation to the larger count must not
        # understate it against U). RB-34 (N8): the withdrawal's real larger-count sum when one was booked; the
        # credited count by the slot's highest ratio only when none exists (a one-count unit)
        high = recipe.get("clearance_high_mm")
        high = float(high) if _finite(high) else None
        if recipe.get("rb25c_w_max") is None:
            recipe["rb25c_w_max"] = max(high, w) if high is not None else w * (self._r_max(occupant) or 1.0)
        else:
            recipe["rb25c_w_max"] = max(float(recipe["rb25c_w_max"]), w, high or 0.0)
        f = None                     # B's floor: set when first needed, from B's measured ratio (§3.4.1, S2)
        pb = {"incoming": str(b), "occupant": str(occupant), "context": context, "e": e, "e_source": e_source,
              "u": u, "u_source": u_source, "f": f, "rounds": [], "anomalies": [], "stop": None, "reference": None,
              "forward": 0.0, "forward_hi": 0.0, "rev_max": 0.0, "rev_min": 0.0, "w_start": w}
        status["pair"] = pb
        # the coordinator's live handle; `status["pair"]` is the JSON part of it (`_pair_publish`)
        self.__dict__["_pair"] = dict(pb, _b=b, _occ=occupant, _reported=set(), _status=pb, _recipe=recipe, _op=op,
                                      _frozen=frozen, _rows=status.setdefault("attempts", []))
        live = self.__dict__["_pair"]
        live["anomalies"] = pb["anomalies"]
        below = "; U is below E" if (u is not None and e is not None and u < e) else ""
        logging.info("openace: swap pair %s into %s past %s: E %s (%s), U %s (%s)%s", self._label(b), b.head,
                     self._label(occupant), e, e_source, None if u is None else int(round(u)), u_source, below)
        return live

    @staticmethod
    def _pair_p(pb):
        """(P_lo, P_hi): B from its pair start, near (forward's smaller count less the reverse's larger) and far
        (forward's larger less the reverse's smaller) (RB-34 §3.1)."""
        return pb["forward"] - pb["rev_max"], pb.get("forward_hi", pb["forward"]) - pb["rev_min"]

    def _pair_publish(self, pb):
        status = pb["_status"]
        for key in ("forward", "forward_hi", "rev_max", "rev_min", "reference", "stop"):
            status[key] = pb[key]

    def _pair_slot_empty(self, d):
        pb = self.__dict__.get("_pair")
        if pb is not None:
            pb["empty"] = d
        return pair_stop("slot_empty", "%s's slot in %s reads empty" % (self._label(d), d.unit))

    def _pair_forward(self, pb, travel, high=None):
        """B's forward travel: `travel` the smaller count (`forward`), `high` the larger (`forward_hi`; = travel when
        the reading has one count)."""
        if pb is not None and isinstance(travel, (int, float)) and math.isfinite(travel):
            lo = max(0.0, float(travel))
            pb["forward"] += lo
            pb["forward_hi"] = pb.get("forward_hi", 0.0) + (max(lo, float(high)) if _finite(high) else lo)
            self._pair_publish(pb)

    def _pair_reverse_account(self, pb):
        def account(lo, hi, _commanded):
            pb["rev_max"] += hi
            pb["rev_min"] += lo
            pb["_actual"] = pb.get("_actual", 0.0) + lo
            pb["_actual_hi"] = pb.get("_actual_hi", 0.0) + hi
            self._pair_publish(pb)
        return account

    def _pair_retreat(self, pb, op, timeout_s, frozen, rows, request=None, contact=True):
        """After a contact: B back to its pair start by the larger count (or to `request` mm behind the contact,
        topped up toward the start until it is clear of the contact by the smaller count), then the checks of
        §3.4.1. Returns ((the retreat's smaller count, its larger count), '' or the stop) (RB-34 H2)."""
        b, occ = pb["_b"], pb["_occ"]
        c_lo, c_hi = self._pair_p(pb)
        row = {"c_lo": round(c_lo, 1), "c_hi": round(c_hi, 1), "w": round(float(
            pb["_recipe"].get("clearance_observed_mm", 0.0) or 0.0), 1), "occupant_moved": False}
        if not contact:
            row["overfeed"] = True             # ran past its expected arrival: no contact, nothing to judge
        pb["_status"]["rounds"].append(row)
        pb["_actual"] = 0.0
        pb["_actual_hi"] = 0.0
        account = self._pair_reverse_account(pb)
        floor = 0.0 if request is None else max(0.0, c_lo - float(request))
        why = self._sized_reverse(b, op, "pair:retreat:%d" % len(pb["_status"]["rounds"]),
                                  lambda: self._pair_p(pb)[0] - floor, account, watch=(occ,), timeout_s=timeout_s,
                                  frozen=frozen, rows=rows)
        clearance = float(self.config.hub_margin_mm) + float(self.config.hub_spring_mm)
        if not why and floor > 0 and c_hi - self._pair_p(pb)[1] < clearance:
            why = self._sized_reverse(b, op, "pair:retreat:%d:start" % len(pb["_status"]["rounds"]),
                                      lambda: self._pair_p(pb)[0], account, watch=(occ,), timeout_s=timeout_s,
                                      frozen=frozen, rows=rows)
        if not why and pb.get("f") is None and c_hi - self._pair_p(pb)[1] < clearance - REVERSE_RESOLUTION_MM:
            # first needed: fixed now for the rest of the pair, after a retreat that measured B's own ratio
            pb["f"] = pb["_status"]["f"] = self._pair_floor(b)
            logging.info("openace: %s may go %.0f mm behind its pair start (its floor)", self._label(b), pb["f"])
        f = float(pb.get("f") or 0.0)
        if not why and f > 0 and c_hi - self._pair_p(pb)[1] < clearance - REVERSE_RESOLUTION_MM:
            # rev 11b (§3.4.1): behind the pair start, by the larger count never past -F, only until it is 80 mm
            # behind this contact by the smaller count (aimed 5 mm beyond: no command under the 5 mm resolution)
            why = self._sized_reverse(b, op, "pair:retreat:%d:floor" % len(pb["_status"]["rounds"]),
                                      lambda: min(self._pair_p(pb)[0] + f,
                                                  clearance + REVERSE_RESOLUTION_MM - (c_hi - self._pair_p(pb)[1])),
                                      account, watch=(occ,), timeout_s=timeout_s, frozen=frozen, rows=rows)
        p_lo, p_hi = self._pair_p(pb)
        if p_lo < -REVERSE_RESOLUTION_MM:
            self._pair_no_learning(b)
        row.update(p_lo=round(p_lo, 1), p_hi=round(p_hi, 1), clearance_min=round(c_hi - p_hi, 1))
        # RB-34 L8: each value as a near-side / far-side pair (§3.1), not "the smaller count"
        logging.info("openace: %s met resistance %.0f mm from its pair start (%.0f on the far side); back to "
                     "%.0f mm (%.0f on the far side), %.0f mm behind the contact on the far side", self._label(b),
                     c_lo, c_hi, p_lo, p_hi, c_hi - p_hi)
        # the contact is booked before the checks, so every stop quotes it (rev 11, R-d)
        contacts = pb.setdefault("_contacts", [])
        previous = contacts[-1] if contacts else None
        if contact:
            contacts.append(c_lo)
        if why:
            return (pb["_actual"], pb["_actual_hi"]), self._pair_stop_or(why, pb)
        if p_lo < -f - REVERSE_RESOLUTION_MM:
            return (pb["_actual"], pb["_actual_hi"]), self._pair_end(pb, "anomaly")
        # (within the command resolution: a retreat that ends under 5 mm short of the start cannot send the rest, as
        # P_lo up to 5 mm past it is not a stop; the 80 mm keeps 30 mm beyond `merge - hub_margin_mm`)
        if c_hi - p_hi < clearance - REVERSE_RESOLUTION_MM - 1e-6:
            return (pb["_actual"], pb["_actual_hi"]), self._pair_end(pb, "clearance")
        if not contact:
            return (pb["_actual"], pb["_actual_hi"]), ""
        if previous is not None and c_lo < previous - CREEP_SLACK_MM:
            return (pb["_actual"], pb["_actual_hi"]), self._pair_end(pb, "creep")
        return (pb["_actual"], pb["_actual_hi"]), ""

    def _pair_no_learning(self, b):
        """S5 (§3.4.1 rev 11b): B went behind its pair start, so this load's start is no longer the one it began
        from: no `head_mm` from it, and its run is start-anchored (never source 1 of U)."""
        for name in ("_rb25_attempt", "_rb25_pending_head", "_rb27_first_exact", "_rb27_arrival"):
            value = getattr(self, name, None)
            if value is not None and value[0] == b:
                setattr(self, name, None)
        start = getattr(self, "_rb25c_start", None)
        if start is not None and start[0] == b and start[1] == START_REST:
            self._rb25c_start = (b, START_CLEAR, None)

    def _pair_stop_or(self, why, pb):
        if is_pair_stop(why) and pb.get("stop"):
            return why                                       # already ended, with its text
        if is_pair_stop(why):
            return self._pair_end(pb, (why.detail or {}).get("pair_stop"))
        return why

    def _pair_step(self, pb, op, mm, timeout_s, frozen, rows, budget):
        """One occupant step of up to `mm` past its plan withdrawal (§3.4.3), clipped at E below it, judged over
        the window past it, never past U. `budget(commanded)` charges the adaptive caps ('' or why). Returns ''
        or the stop."""
        b, occ, recipe = pb["_b"], pb["_occ"], pb["_recipe"]
        if pb["u"] is None:
            return self._pair_end(pb, "no_bound")
        w = float(recipe.get("clearance_observed_mm", 0.0) or 0.0)
        e = pb["e"]
        c_lo = (pb.get("_contacts") or [0.0])[-1]
        if e is not None and w >= e - REVERSE_RESOLUTION_MM:
            ref = pb["reference"]
            if ref is None or c_lo >= ref[0] + CREEP_SLACK_MM:
                ref = pb["reference"] = [round(c_lo, 1), round(w, 1)]
                self._pair_publish(pb)
            limit = ref[1] + NO_PROGRESS_WINDOW_MM
            if w >= limit - REVERSE_RESOLUTION_MM:
                return self._pair_end(pb, "no_progress")
            goal = min(w + mm, limit)
        else:
            goal = w + mm if e is None else min(w + mm, float(e))
        if pb["u"] - float(recipe["rb25c_w_max"]) < REVERSE_RESOLUTION_MM:
            return self._pair_end(pb, "bound")

        def remaining():
            now = float(recipe.get("clearance_observed_mm", 0.0) or 0.0)
            return min(goal - now, pb["u"] - float(recipe["rb25c_w_max"]))

        def account(lo, hi, commanded):
            # RB-34: the clearance (far side: clear_mm, start_back_mm, E) by the smaller count; U by the larger
            recipe["clearance_observed_mm"] = float(recipe.get("clearance_observed_mm", 0.0) or 0.0) + lo
            recipe["clearance_high_mm"] = float(recipe.get("clearance_high_mm", 0.0) or 0.0) + hi
            recipe["rb25c_w_max"] = float(recipe["rb25c_w_max"]) + hi
            self.adaptive_status["rollback_mm"] = recipe["clearance_observed_mm"]

        if reverse_command_mm(remaining(), self._r_max(occ)) or reverse_command_mm(remaining(), self._r_max(occ),
                                                                                    main=False):
            why = budget(remaining())
            if why:
                return why
        if pb["_status"]["rounds"]:
            pb["_status"]["rounds"][-1]["occupant_moved"] = True
        why = self._sized_reverse(occ, op, "pair:step:%d" % len(pb["_status"]["rounds"]), remaining, account,
                                  watch=(b,), timeout_s=timeout_s, frozen=frozen, rows=rows, row_key="clearance")
        if why:
            return self._pair_stop_or(why, pb)
        return ""

    def _pair_home(self, pb):
        """B back to its pair start, by the larger count (§3.4.3, §12), on any way out of the pair. '' or why."""
        if pb.get("_homing") or self._pair_p(pb)[0] <= REVERSE_RESOLUTION_MM:
            return ""
        pb["_homing"] = True
        return self._sized_reverse(pb["_b"], pb["_op"], "pair:home", lambda: self._pair_p(pb)[0],
                                   self._pair_reverse_account(pb), watch=(pb["_occ"],), frozen=pb["_frozen"],
                                   rows=pb["_rows"])

    def _pair_end(self, pb, kind):
        if kind != "slot_empty":
            # §3.4.3: whatever stops the pair, B goes back to its pair start first (a hub short retreat may have
            # left it nearer its contact); a slot reading empty stops every command
            why = self._pair_home(pb)
            if why and is_pair_stop(why) and (why.detail or {}).get("pair_stop") == "slot_empty":
                kind = "slot_empty"
        pb["stop"] = kind
        self._pair_publish(pb)
        self._pair_record_b(pb)
        text = self._pair_stop_text(pb, kind)
        logging.info("openace: swap pair stopped (%s): %s", kind, text)
        self.__dict__["_pair_refusal"] = text
        return pair_stop(kind, text)

    def _pair_record_b(self, pb):
        """B ended behind its pair start (rev 11b F): its parked record is written from where it is, so the next pair
        starts from there (§3.4.1 "Where B ends")."""
        b = pb["_b"]
        # RB-34 (#29): how far behind its start B is at least (net far: the reverse's smaller count less the
        # forward's larger), and at most (net near) for the record's larger count
        below = pb["rev_min"] - pb.get("forward_hi", pb["forward"])
        below_hi = pb["rev_max"] - pb["forward"]
        start = getattr(self, "_rb25c_start", None)
        if below <= REVERSE_RESOLUTION_MM or start is None or start[0] != b or start[1] != START_CLEAR or not start[2]:
            return
        pb["_b_back"] = float(start[2]) + below
        start_hi = start[3] if len(start) > 3 and start[3] is not None else float(start[2])
        try:
            self.loaded.set_parked(b, None, False, clear=True, back_mm=pb["_b_back"],
                                   back_hi_mm=max(pb["_b_back"], float(start_hi) + below_hi))
        except Exception:
            logging.exception("openace: the position of %s could not be recorded", b)

    # ----- the evidence (§3.0.3) ----------------------------------------------------------------------------
    def _pair_stop_text(self, pb, kind):
        b, occ, recipe = pb["_b"], pb["_occ"], pb["_recipe"]
        head = b.head
        bl, ol = self._label(b), self._label(occ)
        contacts = [float(c) for c in pb.get("_contacts") or []]
        w = float(recipe.get("clearance_observed_mm", 0.0) or 0.0)
        verb = "unloaded" if pb["context"] == "unload" else "loaded"
        if contacts:
            lo, hi = int(round(max(0.0, min(contacts)))), int(round(max(0.0, max(contacts))))
            where = ("about %d mm" % lo) if hi - lo < 5 else ("about %d-%d mm" % (lo, hi))
            times = "once" if len(contacts) == 1 else "%d times" % len(contacts)
            met = "%s met resistance %s at %s from where it started" % (bl, times, where)
            path = "something in %s's path %s from where it started" % (bl, where)
        else:
            met = "%s did not get past %s" % (bl, ol)
            path = "something in %s's path" % bl
        tube = "%s's filament still in the shared tube" % ol
        e = pb["e"]
        ref = pb["reference"]
        past_e = kind == "no_progress" and ref is not None
        if past_e:
            first = ("%s, and that point did not move while %s was pulled back from %d to %d mm from head %s's sensor, "
                     "past where it should have cleared the hub" % (met, ol, int(round(ref[1])), int(round(w)), head))
            causes = [path, tube]
            check = "Check %s's tube up to where it joins the hub" % bl
        else:
            if kind == "bound":
                pulled = ("%s was pulled back %d mm from head %s's sensor, as far as openACE pulls it back"
                          % (ol, int(round(w)), head))
                if pb["u"] is not None and e is not None and pb["u"] < e:
                    # §3.4.5: U below E is named, never widened
                    if pb.get("e_source") == "own":
                        pulled += "; %s itself needed about %d mm last time" % (ol, int(e))
                    else:
                        pulled += ("; the other slots on head %s %s about %d mm to clear the hub"
                                   % (head, "are expected to need" if pb.get("e_source") == "target" else "needed",
                                      int(e)))
            elif kind == "no_bound":
                pulled = ("%s was pulled back %d mm from head %s's sensor; how far its route goes back is not known, "
                          "so openACE does not pull it back further" % (ol, int(round(w)), head))
            else:
                pulled = "%s was pulled back %d mm from head %s's sensor" % (ol, int(round(w)), head)
            first = "%s, while %s" % (met, pulled)
            causes = [tube, path]
            check = "Check where %s and %s join the hub" % (ol, bl)
        lines = ["head %s could not be %s. %s." % (head, verb, first),
                 "Possible causes: %s." % "; ".join(causes)]
        if kind == "clearance":
            lines.append("%s could not be pulled back far enough from where it met resistance without going behind "
                         "where it started." % bl)
        elif kind == "creep":
            lines.append("Where %s met resistance came nearer to where it started each time." % bl)
        elif kind == "slip":
            lines.append("A pull-back did not move the filament twice in a row.")
        elif kind == "anomaly":
            lines.append("%s's pull-back went further than it was asked to." % bl)
        empty = pb.get("empty")
        if empty is not None:
            lines.append("%s's slot in %s now reads empty." % (self._label(empty), empty.unit))
        for anomaly in pb["anomalies"]:
            ratio = float(anomaly["ratio"])
            pct = int(round(abs(ratio - 1.0) * 100))
            lines.append("%s's ACE counted about %d %% %s travel back than its motor did." %
                         (anomaly["slot"], pct, "more" if ratio > 1 else "less"))
        lines.append("%s, then %s" % (check, job_retry_words(self)))
        return " ".join(lines)

    def _is_idle_refusal(self, why) -> bool:
        """An idle refusal leaves no pause behind (owner: stop wording outside a print): the §3.0.1 guard and the
        pair's stops (§3.4.1-§3.4.3)."""
        if not why or self._in_print():
            return False
        return (why == self.__dict__.get("_guard_refusal") or why == self.__dict__.get("_pair_refusal")
                or is_pair_stop(why))
