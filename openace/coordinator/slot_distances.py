"""Per-slot hub and head distances, learned by discovery (RB-25, docs/design/2026-11-29-slot-distances.md).

What openACE knows about each slot, measured from the slot's resting position (where the ACE leaves the
filament after its own load), per (unit, slot, head) route:

  * `hub_mm`  -- travel from rest to just short of the shared hub (the stall point minus the margin).
    Chained hubs mean a slot meets each partner at a different point, so the SMALLEST measurement (the
    one furthest from the head) is kept: withdrawing to it clears every merge the slot shares. It never
    grows from openACE's own measurements; a correction (the incoming filament still blocked) lowers it.
  * `head_mm` -- travel from rest to the head's filament sensor. A longer first-attempt load from rest
    or near-rest replaces it (the tube got longer); a shorter one only when the load started from a
    clean ACE rest (the slot's flag went empty -> present: the ACE loaded a fresh spool).

Where openACE leaves a slot out of rest is a filament record (`LoadedRegistry.parked`), never a cache:
no record means at rest. Learning never blocks: a failed save skips the learning, not the swap.

Scope: routes on units that measure travel and have no configured `[openace_path] path_clear_mm` (a
configured distance is the operator's word and keeps today's recipe; a unit without per-move telemetry
cannot learn and keeps its configured recipe).
"""
import hashlib
import logging
import math

from ..model.loaded import Evidence, HeadLoad
from ..model.persistence import DISTANCE_MAX_MM, DISTANCE_MIN_MM
from ..model.topology import Destination
from .observations import move_counts
from .pair_bounds import REST_BOUND_STEP_SHARE, REVERSE_RESOLUTION_MM, is_pair_stop, move_bounds
from .unit_caps import measures_travel
from .wording import job_retry_words, retry_words

REST_AT_MM = 10.0          # RB-36: a near-rest far end within this is at rest (as EXACT, and hub_check.AT_REST_MM)

REST = "rest"
EXACT = "exact"
BOUNDED = "bounded"  # between a measured lower and upper bound (an interrupted staging)
CLEAR = "clear"      # localized behind the hub, distance unknown
UNKNOWN = "unknown"
IN_HEAD = "head"
STAGED = "staged"    # (start records only) staged at the hub by this swap
# How the slot came to be at rest, for `head_mm` learning (owner decision 2026-11-30 point 2).
CLEAN = "clean"      # the ACE loaded it (slot flag empty -> present since openACE last moved it)
NEAR = "near"        # no record: at rest by the ACE's own state, or after openACE's approximate withdrawal
# Below this a withdrawal is commanded in full (the counts' disagreement is within their resolution). RB-34:
# the ACE's encoder and motor counts can disagree in either direction (reverse under-reads to about 0.92 and
# over-reads to about 1.3 measured, A4 2026-12-08); the far end and progress are credited by the smaller count, the
# eject side by the larger.
REST_FULL_BELOW_MM = 200.0
# A staged incoming filament's chunk, and the confirming chunk of a stall.
STAGE_CHUNK_MM = 50
STAGE_CONFIRM_MM = 25
# Extra tolerance on top of margin + hub spring for "blocked at the hub" (spec section 2, S4).
HUB_BLOCK_SLACK_MM = 25
# RB-27 (review X1): an earlier attempt's exact arrival counts only when the final arrival agrees.
ARRIVAL_AGREEMENT_MM = 25
# A staging records its position (a bound) at least every this many mm, before the motion it bounds.
STAGE_RECORD_SPAN_MM = 200
# A bounded position is narrow enough to pull home only when its bounds are this close.
BOUNDED_SPAN_MAX_MM = 250
# RB-25C (docs/design/2026-12-07-rb25-unknown-routes-converge.md): the shipped margin added to the retract that
# was proven to clear the hub (owner 2026-12-07: "measured retracts until the hub clears").
CLEAR_MARGIN_MM = 25
# Steps past a plan, on a bound measured from REST, stop at this share of it: only the feeder's grip lies
# behind rest, so the worst measured reverse under-read (0.92) must not carry a slot past it (rev 6 delta).
# (REST_BOUND_STEP_SHARE, 0.92, lives in pair_bounds: U is computed there, §3.4.4 rev 11b)


def _distance(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    value = int(round(value))
    return value if DISTANCE_MIN_MM <= value <= DISTANCE_MAX_MM else None


def _rest_extra(back, back_hi, start, start_hi):
    """A near-rest record's extras: `from_hi_mm` and `back_hi_mm` only when above their smaller counterparts."""
    extra = {"back_mm": back, "from_mm": start}
    if start_hi > start:
        extra["from_hi_mm"] = start_hi
    if back_hi > back:
        extra["back_hi_mm"] = back_hi
    return extra


class SlotDistanceMixin:
    # ----- commanded share of a withdrawal ----------------------------------------------------------
    def _fraction(self) -> float:
        try:
            value = float(getattr(self.config, "rest_withdraw_fraction", 0.90))
        except (TypeError, ValueError):
            value = 0.90
        return min(1.0, max(0.5, value))

    def _rest_command_mm(self, physical_mm) -> int:
        """The reverse to COMMAND for `physical_mm` of real withdrawal. The ACE's encoder and motor counts can
        disagree in either direction (RB-34: reverse under-reads to about 0.92 and over-reads to about 1.3
        measured, A4 2026-12-08); a measured withdrawal runs until its smaller count reaches the target, so a
        long one asks for
        `rest_withdraw_fraction` of it: it ends at or short of where it aims for any under-read up to
        1 - fraction, never past it. 0 when there is nothing to do."""
        mm = float(physical_mm)
        if mm <= 0:
            return 0
        if mm >= REST_FULL_BELOW_MM:
            mm = math.floor(mm * self._fraction())
        return max(1, int(math.ceil(mm)))

    def _to_rest_mm(self, head_mm) -> int:
        """From the head's sensor (or a start `head_mm` from rest) back to rest; never 0."""
        return max(1, self._rest_command_mm(float(head_mm)))

    # ----- scope, identity --------------------------------------------------------------------------
    def _rb25(self, d) -> bool:
        if d is None or getattr(d, "is_direct", True):
            return False
        unit = self.units.get(d.unit)
        if unit is None or not measures_travel(unit):
            return False
        return "%s:%d" % (d.unit, d.slot) not in self.config.path_clear_mm

    def _slot_fingerprint(self, d) -> str:
        """The route's geometry: which slot feeds which head, that head and unit as configured, the
        physical unit behind the binding, and the slot's declared feeder geometry. Not other slots'
        wiring, capture settings, unload modes, speeds or budgets (they never move the hub or the head)."""
        key = "%s:%d" % (d.unit, d.slot)
        settings = (self.config.source_settings or {}).get(key, {}) or {}
        geometry = sorted((name, value) for name, value in settings.items()
                          if name in ("feeder_hold_mm", "feeder_to_inlet_mm"))
        unit = self.units.get(d.unit)
        # RB-34 rev 3d (§6): the fingerprint describes the route's geometry only; the counting rule is the record's
        # own `"counts": 2` marker (persistence.validated_slot_distance), so a pre-RB-34 clear_mm is read again
        value = ("slot-distances-v1", (d.unit, int(d.slot), d.head), repr(self.topology.heads.get(d.head)),
                 repr(self.topology.units.get(d.unit)), self._unit_identity(unit) if unit is not None else "",
                 tuple(geometry))
        return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()

    def _label(self, d) -> str:
        describe = getattr(self.config, "source_label", None)
        if describe is not None:
            try:
                return str(describe(d))
            except Exception:
                pass
        if d.unit is None:
            return "the hand-fed filament"
        return "%s:%d" % (d.unit, d.slot)

    # ----- distances (a cache) ----------------------------------------------------------------------
    def _distances(self, d):
        """(hub_mm, head_mm), each None when not learned (or the route's geometry changed)."""
        reader = getattr(self.config, "read_slot_distances", None)
        if reader is None or not self._rb25(d):
            return None, None
        try:
            hub, head = reader(d, self._slot_fingerprint(d))
        except Exception:
            logging.exception("openace: reading the learned distances of %s failed", d)
            return None, None
        hub, head = _distance(hub), _distance(head)
        if hub is not None and head is not None and hub >= head:
            hub = None
        return hub, head

    def _head_hi(self, d):
        """RB-34 (N2): the route to the head's sensor by the larger ACE count (`head_hi_mm`), for far-side uses only;
        `head_mm` (the smaller count) when no larger was learned; None when no head distance is known."""
        _hub, head = self._distances(d)
        if head is None:
            return None
        reader = getattr(self.config, "read_slot_head_hi", None)
        high = None
        if reader is not None:
            try:
                high = _distance(reader(d, self._slot_fingerprint(d)))
            except Exception:
                logging.exception("openace: reading the learned head distance of %s failed", d)
        return max(int(head), int(high)) if high is not None else int(head)

    def _write_distances(self, d, hub, head, note, head_hi=None) -> bool:
        saver = getattr(self.config, "save_slot_distances", None)
        if saver is None:
            return False
        try:
            if head_hi is not None and head is not None and _distance(head_hi) is not None:
                # RB-34: the route by the larger count travels with the distances (kept when not given)
                saver(d, self._slot_fingerprint(d), hub, head, head_hi_mm=max(int(head), _distance(head_hi)))
            else:
                saver(d, self._slot_fingerprint(d), hub, head)
        except Exception as exc:
            # Learning never blocks (owner): the swap goes on, the distance is learned another time.
            logging.warning("openace: %s: %s not saved (%s); learning skipped", self._label(d), note, exc)
            return False
        logging.info("openace: %s: %s", self._label(d), note)
        learned = self.__dict__.setdefault("distance_log", [])
        learned.append({"source": "%s:%d" % (d.unit, d.slot), "head": d.head, "hub_mm": hub,
                        "head_mm": head, "note": note})
        del learned[:-20]
        return True

    # ----- RB-25C: clear_mm and reach_mm (a cache, same fingerprint) ------------------------------------
    def _routes(self, d):
        """(clear_mm, reach_mm), each None when not learned (or the route's geometry changed)."""
        reader = getattr(self.config, "read_slot_routes", None)
        if reader is None or not self._rb25(d):
            return None, None
        try:
            clear, reach = reader(d, self._slot_fingerprint(d))
        except Exception:
            logging.exception("openace: reading the learned routes of %s failed", d)
            return None, None
        return _distance(clear), _distance(reach)

    def _write_routes(self, d, clear, reach, note) -> bool:
        saver = getattr(self.config, "save_slot_routes", None)
        if saver is None or not self._rb25(d):
            return False
        try:
            saver(d, self._slot_fingerprint(d), _distance(clear), _distance(reach))
        except Exception as exc:
            logging.warning("openace: %s: %s not saved (%s); learning skipped", self._label(d), note, exc)
            return False
        logging.info("openace: %s: %s", self._label(d), note)
        learned = self.__dict__.setdefault("distance_log", [])
        learned.append({"source": "%s:%d" % (d.unit, d.slot), "head": d.head, "clear_mm": _distance(clear),
                        "reach_mm": _distance(reach), "note": note})
        del learned[:-20]
        return True

    def _retract_bound(self, a):
        """RB-25C §3.4: how far back (ACE reverse count from the head's sensor) `a` may be retracted without
        going behind where its current load started: (bound_mm, from_rest) or (None, False) when nothing
        is known (then today's behaviour). `from_rest`: the bound is a run that started at rest, where only
        the feeder's grip lies behind it (steps past the plan then stop at REST_BOUND_STEP_SHARE of it)."""
        try:
            load = self.loaded.get(a.head)
        except KeyError:
            load = None
        run = sb = None
        if load is not None and load.destination == a and load.state == "loaded":
            run, sb = getattr(load, "run_mm", None), getattr(load, "start_back_mm", None)
        reach = self._routes(a)[1]
        values = [float(v) for v in (run, sb, reach) if v]
        if not values:
            return None, False
        bound = max(values)
        from_rest = run is not None and sb is None and bound <= float(run)
        return bound, from_rest

    def _learn_hub(self, d, measured, correction=False) -> bool:
        """Keep the measurement furthest from the head (the smallest)."""
        if not self._rb25(d):
            return False
        new = _distance(measured)
        hub, head = self._distances(d)
        if new is None or (head is not None and new >= head):
            logging.info("openace: %s: hub measurement %.0f mm ignored (outside the head distance)",
                         self._label(d), float(measured))
            return False
        if hub is not None and new >= hub:
            return False
        if hub is None:
            note = "hub %d mm" % new
        else:
            note = "hub %s %d -> %d mm" % ("corrected" if correction else "lowered", hub, new)
        if head is not None:
            note += ", head %d mm" % head
        return self._write_distances(d, new, head, note)

    def _learn_head(self, d, measured, rest, info=None, measured_hi=None) -> bool:
        """`rest`: CLEAN or NEAR (how the load started). A shorter measurement replaces `head_mm` only
        from a clean ACE rest. A longer one from a NEAR rest that openACE's own withdrawal made (`info`
        = (reported back, from)) grows it only by more than that withdrawal's under-read could explain
        (1 - rest_withdraw_fraction of it); smaller apparent growth only confirms (review 2026-11-30:
        a 0.92 under-read grew head_mm ~37 mm per Unload/Load cycle).

        RB-34 (N2, F1): `measured` is the run's smaller count (`head_mm` is the smaller); `measured_hi` its larger.
        `head_hi_mm` is learned only under these same gates (a confirmation included) and only grows."""
        if not self._rb25(d):
            return False
        new = _distance(measured)
        if new is None:
            return False
        new_hi = _distance(measured_hi) if measured_hi is not None else None
        hub, head = self._distances(d)
        stored_hi = self._head_hi(d) if head is not None else None
        if head is not None:
            if abs(new - head) < 1:
                learned_hi = self._head_hi_learned(d)
                if new_hi is not None and (new_hi > (stored_hi or head) or not learned_hi):
                    return self._write_distances(d, hub, head, "head %d mm, by the larger count %d mm"
                                                 % (head, new_hi), head_hi=new_hi)
                return False
            if new < head and rest != CLEAN:
                return False
            if new > head and rest != CLEAN and info is not None:
                explained = (1.0 - self._fraction()) * float(info[0])
                if new - head <= explained:
                    logging.info("openace: %s: load measured %d mm against a head distance of %d mm; "
                                 "within the last withdrawal's reading error, kept", self._label(d), new, head)
                    return False
        if hub is not None and hub >= new:
            hub = None              # the tube changed: the hub is learned again on the next swap
        note = ("head %d mm" % new) if head is None else ("head %d -> %d mm" % (head, new))
        if hub is not None:
            note = "hub %d mm, %s" % (hub, note)
        high = max([v for v in (new, new_hi, stored_hi) if v is not None])
        if high > new:
            note += " (%d mm by the larger count)" % high
        # RB-33 L1: written whenever a larger count is known, equal included, so "learned equal" is told from none
        known_hi = new_hi is not None or self._head_hi_learned(d)
        return self._write_distances(d, hub, new, note, head_hi=high if known_hi else None)

    # ----- positions (filament records) -------------------------------------------------------------
    def _position(self, d):
        """(kind, out_mm): (IN_HEAD, None) when a head record names the slot; (REST, 0.0) with no
        parked record (or a clean-rest one); (EXACT, out) measured; (BOUNDED, upper) between bounds;
        (UNKNOWN, None) when openACE moved it and could not tell where it ended."""
        try:
            load = self.loaded.get(d.head)
        except KeyError:
            load = None
        if load is not None and load.destination == d and (load.state == "loaded" or load.moving):
            return IN_HEAD, None
        record = self.loaded.parked(d)
        if record is None or record.get("clean") or (record.get("exact") and record.get("out_mm") == 0.0):
            return REST, 0.0
        out = record.get("out_mm")
        if out is None:
            return (CLEAR if record.get("clear") else UNKNOWN), None
        if not record.get("exact"):
            return BOUNDED, float(out)
        return EXACT, float(out)

    def _bounds(self, d):
        record = self.loaded.parked(d) or {}
        return float(record.get("low_mm") or 0.0), float(record.get("out_mm") or 0.0)

    def _rest_info(self, d):
        """(reported back, from) of the withdrawal that brought a slot home, when openACE did."""
        record = self.loaded.parked(d) or {}
        if record.get("back_mm") is None or record.get("from_mm") is None:
            return None
        # (back by the smaller count, from, commanded, back by the larger count: RB-34)
        return (float(record["back_mm"]), float(record["from_mm"]),
                float(record["cmd_mm"]) if record.get("cmd_mm") is not None else None,
                float(record.get("back_hi_mm") or record["back_mm"]))

    def _rest_kind(self, d):
        kind, _out = self._position(d)
        if kind != REST:
            return None
        record = self.loaded.parked(d)
        return CLEAN if record is not None and record.get("clean") else NEAR

    def _set_parked(self, d, out_mm, exact=False, **extra) -> bool:
        """Record a position. False only when the save was refused (the record stands in memory)."""
        try:
            answer = self.loaded.set_parked(d, out_mm, exact, **extra)
        except Exception:
            logging.exception("openace: the position of %s could not be recorded", d)
            return False
        if answer is False:
            logging.warning("openace: the position of %s could not be saved", self._label(d))
        return answer is not False

    def _withdrawal_origin(self, a, head_mm, recipe) -> float:
        """RB-33 `origin_near`: where the departing slot's withdrawal started, as a LOWER bound from rest: its head
        distance (`head_mm`, the smaller count) plus what the capture fed past the sensor, less every reverse the
        tip shaping and the extruder took since (most of it while the tip was still past the sensor, so the tip
        is at least this far out). The eject side reads it."""
        try:
            capture = float(self.printer.capabilities().heads[a.head].capture_mm or 0)
        except Exception:
            capture = 0.0
        before = recipe.get("reverse_before_mm")
        if before is None:
            before = self._reverse_before_clearance(recipe)
        return max(0.0, float(head_mm) + capture - float(before))

    def _withdrawal_origin_far(self, a, recipe=None):
        """RB-33 `origin_far`: where the departing slot's withdrawal started, as an UPPER bound: the head's sensor
        reads clear when the withdrawal starts, so the tip is at most at the sensor, `head_hi_mm` (the route by the
        larger count) from rest; with no larger count learned, `head_mm / f`. None when no head distance is known.
        The hub side reads it."""
        _hub, head = self._distances(a)
        if head is None:
            return None
        high = None
        reader = getattr(self.config, "read_slot_head_hi", None)
        if reader is not None:
            try:
                high = _distance(reader(a, self._slot_fingerprint(a)))
            except Exception:
                high = None
        base = float(max(int(head), int(high))) if high is not None else float(head) / self._fraction()
        # RB-33 rev 2c (ruling c): ACE-counted reverse since the sensor last cleared moved the tip back from it
        credited = 0.0
        if recipe and recipe.get("clear_since"):
            try:
                credited = max(0.0, float(recipe.get("post_clear_lo") or 0.0))
            except (TypeError, ValueError):
                credited = 0.0
        return max(0.0, base - self._fraction() * credited)

    def _head_hi_learned(self, d) -> bool:
        """Whether a `head_hi_mm` is stored for `d` (equal to `head_mm` included)."""
        reader = getattr(self.config, "read_slot_head_hi", None)
        if reader is None:
            return False
        try:
            return _distance(reader(d, self._slot_fingerprint(d))) is not None
        except Exception:
            return False

    def _tip_net(self, recipe):
        """RB-33 (B2): the tip shaping's net pull of this filament, as the unload recorded it: set by the shape itself
        (`tip_shaping`), or restored on a retry of a shaped tip (from its memory, else its frozen profile; code
        review L2: never the profile's for a tip that was not shaped). None when not known."""
        if not recipe:
            return None
        value = recipe.get("tip_net_mm")
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) and value >= 0 else None

    def _near_back(self, back_lo, back_hi=None) -> float:
        """RB-34 §3.1: what a reverse took off a near-rest end: its larger count, and never less than the smaller
        count / f (a one-count reading's own error)."""
        lo = float(back_lo)
        hi = float(back_hi) if back_hi is not None else lo
        return max(hi, lo / self._fraction())

    def _set_parked_from_reverse(self, d, from_mm, reported_back_mm, back_hi=None, from_lo=None) -> bool:
        """A position reached by a reverse the ACE measured (RB-34 #35): the slot is somewhere between
        `from_hi - back_lo` (the record: the start's far end less the reverse's smaller count, safe for every hub
        check) and `from_lo - max(back_hi, back_lo / f)` (its nearest-rest estimate, all a pull-home withdraws).
        `from_mm` is the start's far end; `from_lo` its near end (= from_mm when exact)."""
        start_lo = float(from_mm) if from_lo is None else float(from_lo)
        upper = max(0.0, float(from_mm) - float(reported_back_mm))
        lower = max(0.0, start_lo - self._near_back(reported_back_mm, back_hi))
        return self._set_parked(d, upper, exact=True, approx=True, low_mm=min(lower, upper))

    def _save_parked(self, d, out_mm, exact=False, **extra) -> bool:
        """Record a position and require that it reached the disk (True from the owner): the record
        that must exist BEFORE extra motion (staging). Nothing that could save it counts as not saved."""
        try:
            return self.loaded.set_parked(d, out_mm, exact, **extra) is True
        except Exception:
            logging.exception("openace: the position of %s could not be recorded", d)
            return False

    def _clear_parked(self, d) -> bool:
        try:
            answer = self.loaded.clear_parked(d)
        except Exception:
            logging.exception("openace: the position of %s could not be cleared", d)
            return False
        return answer is not False

    def note_slot_inserted(self, unit_id, slot) -> None:
        """A new spool: this session's measured route of the slot no longer applies either. The slot's flag went empty -> present: the ACE loaded a spool, so the slot is at a clean rest
        (owner decision 2026-11-30 point 1). Its parked records become a saved clean-rest mark."""
        hints = self.__dict__.setdefault("_route_hint", {})
        for (u, s), head in sorted(self.topology.wiring.items()):
            if u == unit_id and s == int(slot):
                d = Destination(head, u, s)
                hints.pop(d, None)
                if self._rb25(d):
                    self._set_parked(d, 0.0, exact=True, clean=True)
                else:
                    self._clear_parked(d)

    def _consume_clean_rest(self, d) -> None:
        record = self.loaded.parked(d)
        if record is not None and record.get("clean"):
            self._clear_parked(d)

    # ----- the withdrawal plan of a departing slot -----------------------------------------------------
    def _plan_withdrawal(self, recipe, a, purpose):
        """Freeze how far `a` is withdrawn, BEFORE anything moves (spec S0). `purpose` "swap": to just
        behind the hub when both distances are known; "rest": home to rest (explicit Unload). Never 0 mm: unknown distances fall back to the normal rollback."""
        hub, head = self._distances(a)
        margin = int(self.config.hub_margin_mm)
        clear = self._routes(a)[0]
        if purpose == "swap" and hub is not None and head is not None:
            # RB-34 (#39): the hub plan must clear the hub: the route by the larger count
            mm, plan = max(1, self._head_hi(a) - hub + margin), "hub"
        elif clear is not None and (purpose == "swap" or head is None or hub is None):
            # RB-34 rev 3d (B4): with the hub unknown an Unload keeps the proven clearance (a "rest" plan would be
            # judged behind the hub against no hub at all); owner rule: Unload parks behind the hub
            # RB-25C: retracted by the count that was proven to clear the hub (plus its margin); an Unload
            # with no head distance parks it there too (owner decision 2026-12-07).
            mm, plan = clear, "clear"
        elif head is not None:
            mm, plan = self._to_rest_mm(head), "rest"
        else:
            settings = (self.config.source_settings or {}).get("%s:%d" % (a.unit, a.slot), {}) or {}
            declared = settings.get("feeder_to_inlet_mm")
            if purpose == "rest" and isinstance(declared, (int, float)) and not isinstance(declared, bool) \
                    and declared >= DISTANCE_MIN_MM:
                # A declared route is a head distance in all but name: home by it.
                head = int(declared)
                mm, plan = self._to_rest_mm(head), "rest"
            else:
                hint = self._route_hint_for(a)
                if purpose == "rest" and hint is not None and hint[1] - hint[0] <= 2 * margin \
                        and hint[0] >= DISTANCE_MIN_MM:
                    # RB-27: nothing saved, but this session's load measured the route: home by its
                    # lower side (short of rest, never past it).
                    head = int(hint[0])
                    mm, plan = self._to_rest_mm(head), "rest"
                else:
                    mm, plan = self._fallback_plan(a)
        recipe.update(path_clear_mm=int(mm), clearance_known=plan not in ("fallback", "expected"), stepped=True,
                      to_rest=plan == "rest",
                      rb25={"plan": plan, "hub_mm": hub, "head_mm": head, "purpose": purpose,
                            "head_hi_mm": self._head_hi(a) if (plan == "hub" and head is not None) else head})
        # §3.4 / rev 11b: the departing slot's own load bound, frozen with the plan (the head record names the incoming
        # slot once the load begins); U is computed from it and the rest-anchored sources (pair_bounds)
        recipe["rb25c_own"] = self._retract_bound(a)
        return recipe

    def _rb25c_cap(self, recipe):
        """The occupant's bound U (§3.4.4 rev 11b), for the plan withdrawal and for the steps past it: one number,
        a distance from the head's sensor (the inlet clear), which is where the withdrawal's count starts. (None,
        None) with no U, or for a to-rest plan (bounded by rest)."""
        if not recipe:
            return None, None
        cap = recipe.get("rb25c_cap")
        if cap is not None:
            return cap, recipe.get("rb25c_step_cap")
        if (recipe.get("rb25") or {}).get("plan") == "rest" or recipe.get("source") is None:
            return None, None
        u, _source = self._occupant_bound(recipe["source"], recipe)
        if u is None:
            return None, None
        recipe["rb25c_cap"] = recipe["rb25c_step_cap"] = max(1.0, float(u))
        return recipe["rb25c_cap"], recipe["rb25c_step_cap"]

    def _route_hint_for(self, d):
        """This session's measured route of `d` (lo, hi), while the route's geometry is unchanged
        (review X5: a rewire or a replaced unit drops it, as a spool insert does)."""
        hint = self.__dict__.get("_route_hint", {}).get(d)
        if hint is None or len(hint) < 3 or hint[2] != self._slot_fingerprint(d):
            return None
        return hint[0], hint[1]

    def _fallback_floor(self, d):
        """With nothing known about `d`'s own route, how far a withdrawal from the head's sensor must go
        to clear the hub, from what the head's other slots measured (review X2: a 900 mm rollback on a
        1549 mm route took ~26 slow corrections): the stretch they share from the hub to the head
        (head_mm - hub_mm) plus the margin, never below retract_mm. That stretch is part of every
        slot's route, so it can never pull `d` past its own rest -- unlike another slot's whole route,
        which may be longer than `d`'s. The SHORTEST such stretch is used (chained hubs differ).
        RB-34 (N7): the stretch is far-side (it must clear the hub), so it is the other slots' route by the larger
        count; it is then capped by `d`'s own `head_mm` (the smaller count) when known, as a withdrawal longer than
        `d`'s own proven route could pull `d` out of its unit."""
        return self._fallback_plan(d)[0]

    def _fallback_stretches(self, d):
        """The head's other slots' shared stretch from the hub to the head, by their larger count (or their own
        `clear_mm`, already the retract that clears, with margin)."""
        shared = []
        for (unit, slot), head in sorted(self.topology.wiring.items()):
            other = Destination(head, unit, slot)
            if head != d.head or other == d or not self._rb25(other):
                continue
            hub, head_mm = self._distances(other)
            if hub is not None and head_mm is not None:
                shared.append(float(self._head_hi(other) - hub) + float(self.config.hub_margin_mm))
            else:
                clear = self._routes(other)[0]
                if clear is not None:
                    shared.append(float(clear))          # RB-25C: already the retract that clears, with margin
        return shared

    def _fallback_plan(self, d):
        """(mm, plan) of `d`'s withdrawal when its own route is unknown (RB-34 rev 3c §6.1): the head's other slots'
        shared stretch (plan "fallback"); else the target's shipped expected clear point E for the head (plan
        "expected": unproven, as "fallback" is, until a passage at the commit); else `retract_mm` ("fallback").
        Never below `retract_mm`; capped by `d`'s own `head_mm` when known (N7)."""
        floor = int(self.config.retract_mm)
        shared = self._fallback_stretches(d)
        if shared:
            value, plan = max(floor, int(math.ceil(min(shared)))), "fallback"
        else:
            expected = self._target_hook("expected_clear_mm", d.head)
            anchored = getattr(self, "_rest_anchored_bound", None)
            if not isinstance(expected, (int, float)) or isinstance(expected, bool) or not math.isfinite(expected) \
                    or expected <= 0 or anchored is None or anchored(d)[0] is None:
                # RB-34 rev 3e: E only with a rest-anchored U of the slot's own (its route, head distance or run),
                # which then stops it on the larger count (§6.3); an interim or start-anchored U is no proof of
                # where this slot's rest is (code build: E 1500 under an interim U 1700 took a 1711 mm route out)
                return floor, "fallback"
            value, plan = max(floor, int(math.ceil(float(expected)))), "expected"
        own = self._distances(d)[1]
        return (min(value, int(own)) if own is not None else value), plan

    def _longest_other_route(self, d):
        """The longest head distance among the other slots of `d`'s head (an arrival bound only). RB-34 (#91): a cap
        that must not cut a real arrival short (the head's sensor stops the feed): each route by its larger count."""
        routes = [self._head_hi(Destination(h, u, s)) for (u, s), h in self.topology.wiring.items()
                  if h == d.head and Destination(h, u, s) != d and self._rb25(Destination(h, u, s))]
        routes = [r for r in routes if r is not None]
        return max(routes) if routes else None

    def _reverse_before_clearance(self, recipe) -> float:
        """What the unload already reversed before its clearance withdrawal (spec section 3): the
        tip-shaping macro's net pull and the extruder reverse to the inlet clear."""
        attempts = (getattr(self, "unload_status", None) or {}).get("attempts", [])
        ext = sum(float(a.get("mm", 0) or 0) for a in attempts
                  if a.get("motor") == "ext" and a.get("outcome") in ("done", "stopped"))
        return max(0.0, float(self._tip_net(recipe) or 0.0) + ext)

    def _record_withdrawal(self, recipe) -> None:
        """After the departing slot's withdrawal completed: where it is now."""
        rb = recipe.get("rb25") if recipe else None
        if not rb or recipe.get("withdrawal_recorded"):
            return
        a = recipe["source"]
        withdrawn = float(recipe.get("clearance_observed_mm", 0.0) or 0.0)
        # RB-34: the same withdrawal by the larger count (near-rest ends and eject bounds)
        withdrawn_hi = max(withdrawn, float(recipe.get("clearance_high_mm") or withdrawn))
        recipe["withdrawal_recorded"] = True
        if rb["plan"] == "hub":
            # From a reverse measurement: the real position is nearer rest than this (approx). A head
            # distance learned from a range's lower side may be short by that range's width (review X3):
            # the upper estimate is widened by it (this session; after a restart it is not known).
            # RB-34 (#36-#37): far end from the route's larger count less the clearance's smaller count; near end
            # from the route's smaller count less the clearance's larger count
            # RB-33: the far end from origin_far (at most the sensor), less the smaller count x f (RB-34 §3.1); the
            # near end from origin_near (a lower bound), less max(larger, smaller / f)
            origin = self._withdrawal_origin(a, rb["head_mm"], recipe)
            origin_hi = self._withdrawal_origin_far(a, recipe)
            origin_hi = max(origin, origin_hi if origin_hi is not None else origin)
            error = float(self.__dict__.get("_head_error", {}).get(a, 0.0))
            upper = max(0.0, origin_hi + error - withdrawn * self._fraction())
            lower = max(0.0, origin - self._near_back(withdrawn, withdrawn_hi))
            self._set_parked(a, upper, exact=True, approx=True, low_mm=min(lower, upper))
        elif rb["plan"] == "clear":
            # RB-25C: behind the hub by the count proven to clear it; how far it came back is kept (it bounds
            # the next load's start: `start_back_mm`).
            self._set_parked(a, None, clear=True, back_mm=withdrawn if withdrawn > 0 else None,
                             # a swap's passage proves it at the commit; a withdrawal stopped by U first is not proven
                             # (RB-34 rev 3e S2)
                             unproven=rb.get("purpose") != "swap" or bool(recipe.get("rb25c_bound_hit")),
                             back_hi_mm=withdrawn_hi if withdrawn > 0 else None)
        elif rb["plan"] == "rest":
            # Near rest (approximate: never shrinks head_mm); what it took is kept to judge the next load.
            # RB-34 L5: the far origin too, so the rest record's far end is from_hi - back x f (`_rest_upper`)
            # RB-33: from_mm the near origin (lower bound), from_hi_mm the far one (at most the sensor)
            origin = self._withdrawal_origin(a, rb["head_mm"], recipe)
            far = self._withdrawal_origin_far(a, recipe)
            origin_hi = max(origin, far if far is not None else origin)
            self._set_parked(a, 0.0, exact=True, back_mm=withdrawn, cmd_mm=recipe.get("path_clear_mm"),
                             from_mm=origin, from_hi_mm=origin_hi, back_hi_mm=withdrawn_hi)
        else:
            # Position unknown; it came back `withdrawn` from the sensor (bounds a later localization).
            self._set_parked(a, None, back_mm=withdrawn if withdrawn > 0 else None,
                             back_hi_mm=withdrawn_hi if withdrawn > 0 else None)

    # ----- staging the incoming slot (spec S2) ------------------------------------------------------
    def _plan_stage(self, recipe, b, sources):
        """Whether to learn B's hub this swap: B's hub unknown, B at rest or measured, a shared head,
        and somewhere to keep what it learns."""
        if recipe is None or not recipe.get("rb25") or not self._rb25(b) or len(sources) < 2:
            return None
        if getattr(self.config, "save_slot_distances", None) is None:
            return None                  # nothing could keep what staging learns: no extra motion
        hub, head = self._distances(b)
        if hub is not None:
            return None
        kind, out = self._position(b)
        if kind not in (REST, EXACT):
            return None
        if kind == EXACT and (self.loaded.parked(b) or {}).get("approx"):
            return None                  # a reverse reading is no base for a hub distance (review N4)
        start = float(out or 0.0)
        bound = (float(head) if head is not None else float(self.config.adaptive_arrival_cap_mm)) - start
        if bound < STAGE_CHUNK_MM:
            return None
        return {"target": b, "start_out": start, "bound": bound, "from_rest": kind == REST}

    def _stage_incoming(self, recipe, op) -> str:
        """Advance B until it stalls against A in the shared tube, back it off `hub_margin_mm` plus the
        hub spring and save `hub_mm[B]`. Returns '' or the reason to stop (a session change, an abort, an
        unconfirmed stop). A held stop ends the staging within one chunk; B's pull-back finishes first.
        B's position is on disk before every stretch it moves (a bound at most
        `STAGE_RECORD_SPAN_MM` wide), so an interruption at any point leaves a narrow, safe record."""
        stage = recipe.get("stage")
        if not stage or self.stop_deferred():
            return ""
        b = stage["target"]
        # Invariant (review N1): the plan is made again here from the LIVE record. Anything that moved
        # B since the selection froze its recipe (taking it back from the hub) changed where it starts.
        stage = self._plan_stage(recipe, b, self._selection_adaptive_sources or [b, b])
        recipe["stage"] = stage
        if not stage:
            self.stage_status = {"state": "staging", "source": str(b), "chunks": [],
                                 "result": "skipped: start not known"}
            return ""
        start, bound = stage["start_out"], stage["bound"]
        status = {"state": "staging", "source": str(b), "chunks": [], "result": None}
        self.stage_status = status
        recorded = [start]           # the upper bound on disk
        # How uncertain the start is: a rest openACE's own withdrawal made is only as good as that
        # withdrawal's reading (up to 1 - fraction of it, either way).
        info = self._rest_info(b) if start <= 0 else None
        error = (1.0 - self._fraction()) * info[0] if info else 0.0

        def record_ahead(position, mm):
            if position + mm <= recorded[0] - error:
                return True
            upper = min(start + bound, position + max(mm, STAGE_RECORD_SPAN_MM)) + error
            if not self._save_parked(b, upper, exact=False, low_mm=max(0.0, position - error)):
                return False
            recorded[0] = upper
            return True
        if not record_ahead(start, STAGE_CHUNK_MM):
            status["result"] = "skipped: position could not be saved"
            if start <= 0:
                self._clear_parked(b)
            else:
                self._set_parked(b, start, exact=True)
            return ""                              # learning never blocks
        frozen = self._adaptive_freeze(b)
        frozen_map = {(b.unit, b.slot): frozen}
        deadline = (getattr(self, "_selection_adaptive_deadline", None)
                    or self.clock.now() + self.config.adaptive_timeout_s)
        forward = forward_hi = 0.0     # RB-34 (#40): the smaller and the larger count of what B was fed
        stalled = arrived = confirming = held = False
        index = 0
        why = ""
        from .typed_failure import OutcomeClass as C, shortfall
        while forward_hi < bound:
            why = self._adaptive_check([b], frozen_map, op, deadline)
            if why:
                break
            if self.stop_deferred():
                held = True
                break
            mm = int(min(STAGE_CONFIRM_MM if confirming else STAGE_CHUNK_MM, max(1.0, bound - forward_hi)))
            if not record_ahead(start + forward, mm + (forward_hi - forward)):
                why = "the staging position could not be saved"
                break
            index += 1
            feed = self._edge_feed(b, "%s:stage:%d" % (op, index), total_override=mm, tail_override=0,
                                   timeout_override=max(30.0, mm / 10.0), command_limit=1,
                                   operation=self.operation_manager.handle(op))
            travel = float(feed.travel_mm or 0.0)
            high = getattr(feed, "travel_high_mm", None)
            high = max(travel, float(high)) if isinstance(high, (int, float)) and math.isfinite(high) else travel
            forward += max(0.0, travel)
            forward_hi += max(0.0, high)
            classes = feed.classes
            status["chunks"].append({"mm": mm, "travel_mm": travel, "high_mm": high, "arrived": bool(feed.ok),
                                     "classes": sorted(classes)})
            if feed.ok:
                arrived = True
                break
            if not shortfall(classes):
                why = feed.reason or "the staging feed failed"
                break
            # RB-34 (N4): a chunk with no encoder evidence is a shortfall to retry, never contact
            no_progress = getattr(feed, "decoder_usable", True) is not False and (
                feed.contact or C.NO_PROGRESS in classes or travel < 0.5 * mm)
            if no_progress and confirming:
                stalled = True
                break
            confirming = no_progress
        point = start + forward              # near end (the forward's smaller count)
        point_hi = start + forward_hi        # far end (its larger count)
        status.update(forward_mm=forward, forward_hi_mm=forward_hi, stall_mm=point if stalled else None)

        def at_point():
            # RB-34 (#41): measured forward, as a range when the counts disagree
            if point_hi - point > 0.5:
                self._set_parked(b, point_hi, exact=False, low_mm=point)
            else:
                self._set_parked(b, point, exact=True)
        if why:
            # Measured forward: where B is (it may be in the hub; the next action takes it back first).
            at_point()
            status["result"] = "failed"
            return why
        margin, spring = float(self.config.hub_margin_mm), float(self.config.hub_spring_mm)
        if stalled and forward >= max(float(self.config.preclear_mm), 20.0):
            back = self._stage_withdraw(b, op, "margin", margin + spring, frozen)
            status["result"] = "hub"
            if back is None:
                status["result"] = "hub (back-off failed)"
                at_point()
                return "%s could not be backed off the hub after staging; inspect the hub" % self._label(b)
            back, back_hi = back
            # Where it ends, as a range: its start may be off by the start's own uncertainty either way
            # (a near rest openACE's withdrawal made), and the back-off is a reverse reading (RB-34 #42: far end
            # by the forward's larger and the back-off's smaller count; near end the other way).
            self._set_parked(b, max(0.0, point_hi + error - back), exact=True, approx=True,
                             low_mm=max(0.0, min(point_hi + error - back,
                                                 point - error - self._near_back(back, back_hi))))
            # From a near rest openACE's own withdrawal made, the start may lie past rest by up to that
            # withdrawal's reading error: the stall measured from it overstates; the smaller is kept.
            self._learn_hub(b, point - margin - error)
            return ""
        if arrived:
            # A was not in the shared tube. From rest that is B's whole route to the head.
            if stage["from_rest"]:
                self._learn_head(b, point, self._rest_kind(b) or NEAR, measured_hi=point_hi)
            back = self._stage_withdraw(b, op, "arrived", self._rest_command_mm(forward), frozen)
            status["result"] = "arrived"
            if back is None:
                at_point()
                return "%s could not be pulled back after reaching the head while staging" % self._label(b)
            self._set_parked_from_reverse(b, point_hi, back[0], back[1], from_lo=point)
            return ""
        # An early stall (not the hub), the bound, or a held stop: B goes back where it was.
        status["result"] = "held stop" if held else ("early stall" if stalled else "bound")
        back = self._stage_withdraw(b, op, "return", self._rest_command_mm(forward), frozen) if forward >= 1 \
            else (0.0, 0.0)
        if back is None:
            at_point()
            return "%s could not be pulled back after staging; inspect its tube" % self._label(b)
        left = max(0.0, point_hi - back[0])
        if start <= 0 and left <= 10.0:
            self._clear_parked(b)
        else:
            self._set_parked_from_reverse(b, point_hi, back[0], back[1], from_lo=point)
        return ""

    def _stage_withdraw(self, b, op, tag, mm, frozen):
        """A measured withdrawal of B: (lo, hi), the smaller and the larger count (RB-34 #45), or None when it
        failed."""
        mm = int(math.ceil(mm))
        if mm < 1:
            return 0.0, 0.0
        back = self._adaptive_backoff(b, op, "stage:%s" % tag, mm, frozen=frozen, rollback=True,
                                      require_clear=False)
        actual = back.get("actual_mm")
        if back.get("reason") or not isinstance(actual, (int, float)) or not math.isfinite(actual):
            return None
        high = back.get("high_mm")
        hi = max(float(actual), float(high)) if isinstance(high, (int, float)) and math.isfinite(high) \
            else float(actual)
        return float(actual), hi

    # ----- the hub-jam rule for parked slots ---------------------------------------------------------
    def _near_end_of_rest(self, record) -> float:
        """RB-33 rev 2d: the near end of a near-rest record (all that is surely still out):
        from_mm - max(back_hi_mm, back_mm / f)."""
        start = record.get("from_mm")
        back = record.get("back_mm")
        if start is None or back is None:
            return 0.0
        return max(0.0, float(start) - self._near_back(float(back), record.get("back_hi_mm")))

    def _take_home_cap(self, d, record, near_end):
        """RB-33 rev 2d: (the most a take-home pull may command by the smaller count, the bound on its larger count):
        the record's near end; and, when the record carries how far the slot was withdrawn from the sensor
        (`back_hi_mm`), U on the larger count less that."""
        bound_hi = None
        withdrawn_hi = record.get("back_hi_mm")
        if withdrawn_hi is not None and hasattr(self, "_slot_bound"):
            u, _source = self._slot_bound(d)
            if u is not None:
                bound_hi = max(0.0, float(u) - float(withdrawn_hi))
        cap = max(0.0, float(near_end))
        if bound_hi is not None:
            cap = min(cap, bound_hi / max(1.0, self._r_max(d) or 1.0)) if hasattr(self, "_r_max") else min(cap, bound_hi)
        return cap, bound_hi

    def _rest_upper(self, d) -> float:
        """How far out a near-rest slot may still be: a withdrawal home of `from_mm` (upper `from_hi_mm`)
        read as `back_mm` was commanded `rest_withdraw_fraction` of the way, so at most
        from - back x f is left out (any read up to 1 / f). 0 for any other rest (no record, the ACE's own).
        RB-34 (#46): `back_mm` is the withdrawal's smaller count, so the far end stands under an encoder over-read."""
        record = self.loaded.parked(d) or {}
        back = record.get("back_mm")
        start = record.get("from_hi_mm", record.get("from_mm"))
        if record.get("out_mm") != 0.0 or back is None or start is None:
            return 0.0
        return max(0.0, float(start) - float(back) * self._fraction())

    def _behind_hub(self, d, kind, out) -> bool:
        """Whether a parked slot is certainly clear of the shared hub."""
        hub, _head = self._distances(d)
        if kind == REST:
            # rb26-review (int-2): a near-rest record may leave up to (1 - f / read) of a long feed out,
            # past a short hub.
            return hub is None or self._rest_upper(d) <= float(hub)
        if kind == EXACT:
            return out <= 10.0 or (hub is not None and out <= hub)
        if kind == BOUNDED:
            return hub is not None and out <= hub
        return kind == CLEAR

    def _pulled_home_in_way(self, d) -> bool:
        """RB-36 (iii) conditions 1-5: `d`'s near-rest record was left by a withdrawal home (`pulled_home`), its hub is
        unknown, its head has another RB-25 slot, a park distance is known, and its far end is past REST_AT_MM."""
        record = self.loaded.parked(d) or {}
        if not record.get("pulled_home") or self._distances(d)[0] is not None:
            return False
        if not self._head_has_other_rb25(d) or self._take_home_park_mm(d) is None:
            return False
        return self._rest_upper(d) > REST_AT_MM

    def _head_has_other_rb25(self, d) -> bool:
        """RB-36 B1 (i): whether `d`'s head has another RB-25 slot (a single-slot head has nothing to meet)."""
        return any(head == d.head and Destination(head, unit, slot) != d and self._rb25(Destination(head, unit, slot))
                   for (unit, slot), head in self.topology.wiring.items())

    def _take_home_park_mm(self, d):
        """RB-36 (iii) condition 4, L2: how far to withdraw `d` from its head's sensor to put it behind the merge.
        Its own `clear_mm` first; else the shortest of its siblings' shared stretches: `head_hi - hub + margin` as is
        (the larger count already), or a sibling's `clear_mm / f` (learned on that slot's smaller count). None when
        nothing is known."""
        own = self._routes(d)[0]
        if own is not None:
            return float(own)
        margin, f = float(self.config.hub_margin_mm), self._fraction()
        shared = []
        for (unit, slot), head in sorted(self.topology.wiring.items()):
            other = Destination(head, unit, slot)
            if head != d.head or other == d or not self._rb25(other):
                continue
            hub, head_mm = self._distances(other)
            if hub is not None and head_mm is not None:
                shared.append(float(self._head_hi(other)) - float(hub) + margin)
            else:
                clear = self._routes(other)[0]
                if clear is not None:
                    shared.append(float(clear) / f)
        return min(shared) if shared else None

    def _parked_in_the_way(self, d, selection=True):
        """Every parked slot of `d.head` -- the requested one included -- that may reach the shared hub:
        a measured position past its hub (or with no hub learned), a bound that is, or a position not
        known at all (localized first: owner decision N10). The requested slot of unknown position is
        localized only when another slot's filament is in the head: nothing else is there to meet."""
        out = []
        try:
            load = self.loaded.get(d.head)
        except KeyError:
            load = None
        # Another slot's filament in the head (loaded, or on record as moving): the only thing a slot of
        # unknown position could meet in the hub on its way. Without one, the requested slot's own load
        # finds it at the sensor.
        occupied = (load is not None and load.destination is not None and load.destination != d
                    and not load.destination.is_direct and (load.state == "loaded" or load.moving))
        for (unit, slot), head in sorted(self.topology.wiring.items()):
            other = Destination(head, unit, slot)
            if head != d.head or not self._rb25(other):
                continue
            kind, mm = self._position(other)
            if kind == UNKNOWN and (other != d or occupied):
                out.append((other, kind, mm))
            elif kind == REST and self._pulled_home_in_way(other):
                # (review L1: only a selection takes it back; an Unload leaves it for the next selection)
                # RB-36 (iii) condition 6: not the slot being loaded (its own load finds it at the sensor), and
                # only with no other slot's filament in the head (its localize then runs on an empty head)
                if selection and other != d and not occupied:
                    out.append((other, kind, mm))
            elif kind in (EXACT, BOUNDED, REST) and not self._behind_hub(other, kind, mm):
                out.append((other, kind, mm))
        return out

    def _pull_back_counts(self, d, op, physical_mm, tag, full=False, bound_hi=None):
        """`_pull_back` with both counts: (lo, hi, reason). RB-34 (#47): hi = lo when nothing larger was counted.
        `bound_hi` (rev 3d §6.4): it also stops when the larger count's sum reaches that bound."""
        self.__dict__.pop("_pull_back_hi", None)
        extra = {"bound_hi": bound_hi} if bound_hi is not None else {}
        lo, why = (self._pull_back(d, op, physical_mm, tag, full=True, **extra) if full
                   else self._pull_back(d, op, physical_mm, tag, **extra))
        hi = self.__dict__.pop("_pull_back_hi", None)
        return lo, (max(float(lo), float(hi)) if hi is not None else lo), why

    def _pull_back(self, d, op, physical_mm, tag, full=False, bound_hi=None):
        """Withdraw `d` about `physical_mm` (measured, stepped). (measured_mm, reason): RB-34 (#47) the loop runs by
        the smaller count; the larger is summed for near-rest ends (`_pull_back_counts`). Toward rest the command is
        `rest_withdraw_fraction` of it (never past rest); `full`: behind the hub, where going further is the safe
        direction, all of it by the ACE's count (review round 4, R4)."""
        command = int(math.ceil(physical_mm)) if full else self._rest_command_mm(physical_mm)
        frozen = self._adaptive_freeze(d)
        step_cap = int(self.config.withdraw_step_mm)
        total, total_hi, index = 0.0, 0.0, 0
        while total < command - 10.0:
            index += 1
            mm = int(min(step_cap, math.ceil(command - total)))
            if bound_hi is not None:
                # RB-34 rev 3e (S1): each command sized so the larger count cannot pass the bound (the slot's highest
                # reverse ratio seen; 50 / 1.3 for the first with none seen)
                from .pair_bounds import reverse_command_mm
                sized = reverse_command_mm(float(bound_hi) - total_hi, self._r_max(d), main=False)
                if not sized:
                    logging.info("openace: %s: pull-back stopped at its bound %.0f mm by the larger count (%.0f by "
                                 "the smaller)", self._label(d), float(bound_hi), total)
                    break
                mm = min(mm, int(sized))
            back = self._adaptive_backoff(d, op, "%s:%d" % (tag, index), mm, frozen=frozen, rollback=True,
                                          require_clear=False)
            actual = back.get("actual_mm")
            if isinstance(actual, (int, float)) and math.isfinite(actual):
                total += float(actual)
                high = back.get("high_mm")
                total_hi += max(float(actual), float(high)) if isinstance(high, (int, float)) \
                    and math.isfinite(high) else float(actual)
            self.__dict__["_pull_back_hi"] = total_hi
            if back.get("reason") or not actual:
                # The slot flag reading empty is a stop, never "home" (owner: slot-empty is a stop).
                return total, back.get("reason") or "no measured travel"
        return total, ""

    def _pull_home(self, d, op, kind, out_mm, behind_hub_only=False) -> str:
        """Take a parked slot back. EXACT: home to rest (or, `behind_hub_only`, to just behind its hub).
        BOUNDED: only when the bounds are narrow enough to be safe: the lower bound is withdrawn (so it
        never passes rest by more than the reading error; RB-34: the near end takes max(the larger count, the smaller /
        f)), which leaves it at most the bounds' width
        out. A slot that cannot be taken back safely is left where it is and
        the action pauses in plain words; nothing is ever pulled blind."""
        hub, _head = self._distances(d)
        margin = float(self.config.hub_margin_mm)
        if kind == REST:
            # A near-rest slot whose upper leftover may be past its hub: back just far enough that even an
            # over-read (real >= reading x f) leaves the upper end at the hub, by the ACE's count.
            upper = self._rest_upper(d)
            if hub is None:
                if not self._pulled_home_in_way(d):
                    return ""
                # RB-36 (iii): find it, once per slot per action; in a selection the localize parks it behind the hub
                # (`_home_from_sensor`). Still in the way after that: left as it is, and the evidence text names it.
                done = self.__dict__.setdefault("_localized_this_action", set())
                if d in done:
                    return ""
                done.add(d)
                previous = self.__dict__.get("_rb36_take_back")
                self.__dict__["_rb36_take_back"] = d           # (its park may use the siblings' stretch)
                try:
                    return self._localize(d, op, 0.0, None)
                finally:
                    self.__dict__["_rb36_take_back"] = previous
            if upper <= float(hub):
                return ""
            record = dict(self.loaded.parked(d) or {})
            # RB-33 rev 2d: never more than the record's near end (all that is surely out), nor past U on the larger
            # count; a cap that cannot bring the far end behind the hub localizes instead of pulling blind
            want = (upper - float(hub)) / self._fraction()
            cap, bound_hi = self._take_home_cap(d, record, self._near_end_of_rest(record))
            if cap < want:
                if cap < 1.0:
                    return self._localize(d, op, 0.0, None)
                total, total_hi, why = self._pull_back_counts(d, op, cap, "home", full=True, bound_hi=bound_hi)
                if why:
                    return self._pull_back_failed(d, total, why)
                return self._localize(d, op, 0.0, None)
            total, total_hi, why = self._pull_back_counts(d, op, want, "home", full=True, bound_hi=bound_hi)
            back = float(record.get("back_mm") or 0.0) + total
            back_hi = float(record.get("back_hi_mm") or record.get("back_mm") or 0.0) + total_hi
            extra = {"from_hi_mm": record["from_hi_mm"]} if record.get("from_hi_mm") is not None else {}
            self._set_parked(d, 0.0, exact=True, back_mm=back, from_mm=float(record.get("from_mm") or 0.0),
                             back_hi_mm=back_hi, **extra)
            return self._pull_back_failed(d, total, why) if why else ""
        if kind == EXACT:
            record = self.loaded.parked(d) or {}
            upper = out_mm
            lower = float(record["low_mm"]) if record.get("approx") and record.get("low_mm") is not None else out_mm
            if upper - lower > BOUNDED_SPAN_MAX_MM:
                # A reverse-reading range too wide to pull back on (its low end may say "rest" while
                # the filament is metres out): find it, as a wide BOUNDED record is (review 2026-12-02).
                return self._localize(d, op, lower, upper)
            if behind_hub_only and hub is not None and upper > hub:
                # Its upper estimate goes behind the hub; the range moves with it (a reverse reading:
                # the low end by what the reading may have under-counted).
                target = upper - (hub - margin)
                if target <= 10.0:
                    return ""
                # RB-33 rev 2d: capped at the near end (and U on the larger count when known)
                cap, bound_hi = self._take_home_cap(d, record, lower)
                capped = cap < target
                target = min(target, cap)
                if target < 1.0:
                    return self._localize(d, op, lower, upper)
                total, total_hi, why = self._pull_back_counts(d, op, target, "home", full=True, bound_hi=bound_hi)
                upper, lower = max(0.0, upper - total), max(0.0, lower - self._near_back(total, total_hi))
                self._set_parked(d, upper, exact=True, approx=True, low_mm=min(lower, upper))
                if why:
                    return self._pull_back_failed(d, total, why)
                if capped and upper > hub:
                    return self._localize(d, op, lower, upper)     # still maybe past the hub: find it, never blind
                return ""
            # Home: its nearest-rest estimate only, so it never passes rest by more than a reading error.
            if lower <= 10.0:
                self._set_parked(d, 0.0, exact=True, back_mm=0.0, from_mm=0.0)
                return ""
            total, total_hi, why = self._pull_back_counts(d, op, lower, "home")
            if why:
                upper, lower = max(0.0, upper - total), max(0.0, lower - self._near_back(total, total_hi))
                self._set_parked(d, upper, exact=True, approx=True, low_mm=min(lower, upper))
                return self._pull_back_failed(d, total, why)
            self._set_parked(d, 0.0, exact=True, back_mm=total, from_mm=lower, from_hi_mm=upper, back_hi_mm=total_hi)
            return ""
        if kind == UNKNOWN:
            return self._localize(d, op, 0.0, None)
        low, high = self._bounds(d)
        if high - low > BOUNDED_SPAN_MAX_MM:
            # Too wide to pull back safely: find it (owner decision N10, never "by hand").
            return self._localize(d, op, low, high)
        withdraw = low
        full = False
        if behind_hub_only and hub is not None and high - (hub - margin) < withdraw:
            withdraw, full = max(0.0, high - (hub - margin)), True
        withdraw = min(withdraw, max(0.0, low))          # RB-33 rev 2d: never past the near end
        if withdraw > 0:
            total, total_hi, why = self._pull_back_counts(d, op, withdraw, "home", full=full)
            if why:
                # RB-34 L4: an eject-side end takes the near-side rule (larger count, never under smaller / f)
                self._set_parked(d, max(0.0, high - total), exact=False,
                                 low_mm=max(0.0, low - self._near_back(total, total_hi)))
                return self._pull_back_failed(d, total, why)
            # RB-34 (#47): far end less the smaller count; near end less max(larger, smaller / f)
            low, high = max(0.0, low - self._near_back(total, total_hi)), max(0.0, high - total)
        if high <= BOUNDED_SPAN_MAX_MM and not (hub is not None and high > hub):
            self._clear_parked(d)                       # near rest
        else:
            self._set_parked(d, high, exact=False, low_mm=low)
        return ""

    def _localize_budget(self, d, low, high):
        """How far a localization may feed `d`, so that it never passes where it might already have
        been nor its head's sensor: the bound's width; with no bound, the withdrawal that left it
        unknown (it came back at least that far from the sensor), else `retract_mm` (the only
        withdrawal that writes an unknown position); never past its hub point (+ margin + spring) or
        its head distance when those are known."""
        hub, head_mm = self._distances(d)
        margin, spring = float(self.config.hub_margin_mm), float(self.config.hub_spring_mm)
        if high is not None:
            budget = float(high - low)
        else:
            record = self.loaded.parked(d) or {}
            back = record.get("back_mm")
            budget = float(back) if back else float(self.config.retract_mm)
        if hub is not None:
            budget = min(budget, float(hub) + margin + spring + HUB_BLOCK_SLACK_MM)
        elif head_mm is not None:
            budget = min(budget, float(head_mm))
        return max(0.0, budget)

    def _probe_forward(self, d, op, budget, frozen, before_chunk=None, status=None, tag="locate", deadline=None):
        """The localization's forward probe (RB-25 N10, reused by RB-28 P3 and the RB-26 hub check): `d`
        fed in measured chunks of 50 mm, one command each, a stall confirmed by a further 25 mm chunk,
        the selection's checks (session, identity, wiring, abort, deadline) and a held stop between
        chunks, never further than `budget`. `before_chunk(position_fed, position_fed_lo)` is called before each chunk
        with how far the probe will have fed after it (by the larger count, then the smaller); False stops the
        probe (a record that could not
        be saved). Returns {forward, arrived, stalled, held, why}."""
        frozen_map = {(d.unit, d.slot): frozen}
        if deadline is None:
            deadline = (getattr(self, "_selection_adaptive_deadline", None)
                        or self.clock.now() + self.config.adaptive_timeout_s)
        chunks = status.setdefault("chunks", []) if status is not None else []
        forward = forward_hi = 0.0     # RB-34: the smaller and the larger count of what was fed
        stalled = arrived = confirming = held = False
        why = ""
        index = 0
        while forward < budget:
            why = self._adaptive_check([d], frozen_map, op, deadline)
            if why:
                break
            if self.stop_deferred():
                held = True
                break
            mm = int(min(STAGE_CONFIRM_MM if confirming else STAGE_CHUNK_MM, max(1.0, budget - forward)))
            if mm < 5:
                break
            # RB-34: the far position (the larger count) and the near one (the smaller)
            if before_chunk is not None and not before_chunk(forward_hi + mm, forward + mm):
                why = "the position could not be saved"
                break
            index += 1
            travel, reached, no_progress, failure, high = (self._probe_chunk(d, op, index, mm) if tag == "locate"
                                                           else self._probe_chunk(d, op, index, mm, tag=tag))
            forward += max(0.0, travel)
            forward_hi += max(0.0, travel, high)
            chunks.append({"mm": mm, "travel_mm": round(float(travel), 1),
                           "high_mm": round(float(max(travel, high)), 1),
                           "arrived": reached})
            if reached:
                arrived = True
                break
            if failure:
                why = failure
                break
            if no_progress and confirming:
                stalled = True
                break
            confirming = no_progress
        return {"forward": forward, "forward_hi": forward_hi, "arrived": arrived, "stalled": stalled, "held": held,
                "why": why}

    def _home_from_sensor(self, d, op) -> str:
        """RB-34 F1: `d` is AT its head's sensor, a known head distance from rest: its position is exact. It goes home
        directly by `head_mm` (the route's smaller count, so it ends at or short of rest; no span test, no
        localization), and the rest record keeps where it started as `from_mm` = `head_mm`, `from_hi_mm` =
        `head_hi_mm`."""
        _hub, head = self._distances(d)
        head = float(head)
        head_hi = float(self._head_hi(d) or head)
        self._set_parked(d, head, exact=True)
        clear = self._routes(d)[0] if self.__dict__.get("_park_behind_hub") and self._rb25(d) else None
        if clear is None and self.__dict__.get("_park_behind_hub") and self.__dict__.get("_rb36_take_back") == d:
            # RB-36 (iii), L2: a pulled-home record taken back with no clear_mm of its own parks by its siblings'
            # shared stretch (recorded unproven, as plan "clear" is)
            clear = self._take_home_park_mm(d)
        if clear is not None:
            # RB-33 rev 2e (ruling d on N1): a selection's hub-jam check found it at the sensor: it parks behind the
            # hub by the clearance that was proven, stopped by U on the larger count, recorded as plan "clear" does
            # (unproven until a passage). Going home would leave a near-rest record whose far end (~(1 - f^2) x
            # route) is past a hub near rest, so every later action would localize it again.
            bound = self._slot_bound(d)[0] if hasattr(self, "_slot_bound") else None
            total, total_hi, why = self._pull_back_counts(d, op, float(clear), "park", full=True, bound_hi=bound)
            if why:
                upper = max(0.0, head_hi - total)
                lower = max(0.0, head - self._near_back(total, total_hi))
                self._set_parked(d, upper, exact=True, approx=True, low_mm=min(lower, upper))
                return self._pull_back_failed(d, total, why)
            self._set_parked(d, None, clear=True, unproven=True, back_mm=total if total > 0 else None,
                             back_hi_mm=total_hi if total > 0 else None)
            return ""
        total, total_hi, why = self._pull_back_counts(d, op, head, "home")
        if why:
            upper = max(0.0, head_hi - total)
            lower = max(0.0, head - self._near_back(total, total_hi))
            self._set_parked(d, upper, exact=True, approx=True, low_mm=min(lower, upper))
            return self._pull_back_failed(d, total, why)
        self._set_parked(d, 0.0, exact=True, back_mm=total, from_mm=head, from_hi_mm=head_hi, back_hi_mm=total_hi,
                         pulled_home=True)          # RB-36: its far end may be in the shared tube while the hub is unknown
        return ""

    def _localize(self, d, op, low, high, home=False) -> str:
        """Find a slot whose position is unknown or too widely bounded (owner decision N10): feed it
        forward in measured 50 mm chunks (S2 mechanics: one command per chunk, a stall confirmed by a
        further chunk, the same checks between chunks), never further than `_localize_budget`.

          * contact: backed off margin + spring. When the contact is where its hub should be (given its
            bound), it stood at its hub point and is recorded behind the hub from there; otherwise at
            the measured point (a bound), or, with no bound, `clear` (it met something: behind it);
          * the head's sensor trips (only possible with the head empty): with a head distance known it
            is there exactly and goes home; with none it goes back the normal rollback from the sensor,
            as any withdrawal of unknown length, and the action carries on;
          * the budget with no contact: what was fed comes back, and nothing was in the way (`clear`).
        A held stop, a failure or anything else keeps the record it had (never `clear` without
        evidence). A held stop ends the probe at the end of its current chunk (owner decision 3: the
        incoming feed ends within one chunk); what was fed comes back first. Returns '' or a reason."""
        frozen = self._adaptive_freeze(d)
        budget = self._localize_budget(d, low, high)
        caps = self.printer.capabilities().heads[d.head]
        head_clear = self._presence(d.head, caps) is False
        if head_clear:
            # Nothing else is in the head: the sensor itself stops the probe, and with nothing for it to
            # meet a probe that stops short proves nothing (review round 4): it may run to the sensor.
            budget = max(budget, float(self.config.adaptive_arrival_cap_mm))
        hub, head_mm = self._distances(d)
        margin, spring = float(self.config.hub_margin_mm), float(self.config.hub_spring_mm)
        before = self.loaded.parked(d)
        status = {"state": "localizing", "source": str(d), "chunks": [], "result": None, "budget_mm": budget}
        self.localize_status = status

        def restore():
            if before is None:
                self._clear_parked(d)
            else:
                extra = {k: before[k] for k in ("low_mm", "approx", "back_mm", "from_mm", "from_hi_mm", "cmd_mm", "clear", "clean",
                                                "unproven", "back_hi_mm", "pulled_home")      # RB-36 R1
                         if k in before}
                self._set_parked(d, before.get("out_mm"), before.get("exact", False), **extra)

        def record(position_fed, position_fed_lo=None):
            if high is None:
                return True
            lo_fed = position_fed if position_fed_lo is None else position_fed_lo
            return self._set_parked(d, high + position_fed, exact=False, low_mm=low + lo_fed)
        probe = self._probe_forward(d, op, budget, frozen, before_chunk=record, status=status)
        forward, arrived, stalled, held, why = (probe["forward"], probe["arrived"], probe["stalled"],
                                                probe["held"], probe["why"])
        forward_hi = float(probe.get("forward_hi", forward))
        status["forward_mm"] = forward
        if why:
            record(forward_hi, forward)
            status["result"] = "failed"
            logging.info("openace: localizing %s stopped: %s", d, why)
            return self._pull_back_failed(d, forward, why, finding=True)
        if arrived:
            status["result"] = "head"
            if head_mm is not None:
                return self._home_from_sensor(d, op)
            stranded = self._stranded_sibling(d)
            if stranded is not None and not getattr(self, "_rb25_may_replan", False):
                # RB-25C §3.0.2: `d` reached the sensor while the head's record names another slot in transit:
                # `d` is the filament in the shared tube (two strands cannot share it past the hub). The
                # stranded slot backs off first by what its load fed (hub-jam rule), then `d` is withdrawn
                # from the sensor; it is never put back where it was.
                return self._withdraw_found_in_tube(d, stranded, op, forward)
            if not getattr(self, "_rb25_may_replan", False):
                # Nothing can re-plan here (an Unload, the strand probe): it goes back exactly what it was
                # fed, into the range it came from, and that record stands. Where a re-plan is possible it
                # is taken even from a bounded start (int-2 review: backed out by its forward it stayed near
                # the head and the next load met "inlet sensor already triggered").
                back = self._stage_withdraw(d, op, "locate:return", self._rest_command_mm(forward), frozen)
                if back is None:
                    self._set_parked(d, None)
                    return self._pull_back_failed(d, 0.0, "the pull-back did not move", finding=True)
                restore()
                return ""
            # At the sensor, of unknown route length: the head's record names it, so the request is planned
            # again as a change FROM it -- the adaptive swap, whose learning path takes it back as far as
            # the incoming filament needs (no blind withdrawal of a guessed length; no second press).
            # Persist before motion: the head's record names it first (checked), only then is its parked
            # record dropped (rb26-review F3).
            ident = self.identities.get("%s:%d" % (d.unit, d.slot))
            if self.loaded.mark_in_transit(d.head, d, ident, outgoing=True) is False:
                return ("%s was found at head %s's sensor, but that could not be recorded on disk; fix "
                        "persistence (save_variables), then %s"
                        % (self._label(d), d.head, job_retry_words(self)))
            self._clear_parked(d)
            self._rb25_replan = True
            return ""
        if stalled:
            status["result"] = "contact"
            # RB-25C rev 10: backed off until it is `hub_margin_mm + hub_spring_mm` behind the contact by the
            # smaller reverse count (the pair's clearance rule, §3.4.1)
            counts = {"max": 0.0, "min": 0.0}

            def account(lo, hi, _commanded):
                counts["max"] += hi
                counts["min"] += lo
            # by the larger count never further back than it was fed, except that the hub-jam back-off of rev 7
            # (`hub_margin_mm + hub_spring_mm`) is always made: a contact that came within 80 mm of the start still
            # leaves the slot clear of the hub before anything else moves (code review N2, kept as rev 7 did)
            limit = max(margin + spring, forward)
            why = self._sized_reverse(d, op, "locate:backoff",
                                      lambda: min(margin + spring - counts["min"] + REVERSE_RESOLUTION_MM,
                                                  limit - counts["max"]),
                                      account, require_clear=False, frozen=frozen)
            # RB-34 (#30): the back-off's smaller count (far ends) and its larger (near ends)
            back = None if why or counts["max"] <= 0 else counts["min"]
            back_hi = counts["max"]
            if back is None:
                record(forward_hi, forward)
                return self._pull_back_failed(d, 0.0, "the back-off did not move", finding=True)
            point = (float(hub) + margin) if hub is not None else None
            lower = low + forward if high is not None else forward
            upper = (high + forward_hi) if high is not None else None
            # With no bound (an unknown record) the start is not known, so a contact is never taken for
            # the hub (review round 4, R1: a snag 300 mm out was recorded as the hub point and then
            # "brought home" ~950 mm, out of its unit). It met something and is behind that: `clear`.
            # Likewise a bound wider than that tolerance cannot tell the hub from a snag short of it.
            tolerance = margin + spring + HUB_BLOCK_SLACK_MM
            at_hub = point is not None and high is not None and (upper - lower) <= 2 * tolerance and \
                lower - tolerance <= point and (
                upper is None or point <= upper + margin + spring + HUB_BLOCK_SLACK_MM)
            if at_hub:
                # It stood at its hub point; now behind it by the back-off (a reverse reading).
                self._set_parked_from_reverse(d, point, back, back_hi)
            elif upper is not None and (upper - lower) <= 2 * tolerance:
                # RB-34 (#32): the far end less the smaller count x f; the near end less max(larger, smaller / f)
                self._set_parked(d, max(0.0, upper - back * self._fraction()), exact=False,
                                 low_mm=max(0.0, lower - self._near_back(back, back_hi)))
            elif head_clear and not (hub is not None and upper is not None
                                     and upper - back * self._fraction() <= float(hub)):
                # rb26-review: with the head empty there was nothing of another slot's to meet at the hub, so
                # the contact may be a blockage PAST the hub: never `clear` (behind the hub) without that
                # evidence. Unknown: `_clear_path_for` moves nothing else on this head while it stands.
                self._set_parked(d, None)
            else:
                # Another slot's filament is in the head: the contact is that filament at the merge, and
                # the back-off (margin + spring) leaves it behind the hub.
                self._set_parked(d, None, clear=True)
            if home:
                kind, mm = self._position(d)
                if kind == EXACT:
                    return self._pull_home(d, op, EXACT, mm)
            return ""
        # The budget, or a held stop: what was fed comes back.
        status["result"] = "held stop" if held else "bound"
        back = self._stage_withdraw(d, op, "locate:return", self._rest_command_mm(forward), frozen) \
            if forward >= 1 else (0.0, 0.0)
        if back is None:
            record(forward_hi, forward)
            return self._pull_back_failed(d, 0.0, "the pull-back did not move", finding=True)
        if held or head_clear:
            # A stop: no evidence either way. A clear head: nothing was there to meet, so running out
            # of budget says nothing about the hub. The record it had stands.
            restore()
        else:
            self._set_parked(d, None, clear=True)
        return ""

    def _plain_chunk(self, d, op, sub, mm):
        """ONE measured forward command of `mm` with a confirmed stop: (lo, '', hi, decoder usable) of the measured
        travel (RB-34), or (None, reason, None, False). Used where the head's sensor cannot speak for this slot."""
        unit = self.units[d.unit]
        session = unit.snapshot().session
        timeout = max(10.0, mm / 10.0)
        self.operation_manager.handle(op).track_slot(d.unit, d.slot)
        motion = self._motion(unit, d.slot, sub, lambda s: unit.feed(d.slot, int(mm), timeout, s), timeout + 1)
        if not motion.ok:
            self._confirmed_stop(unit, d.slot, sub + ":stop")
            return None, str(motion.reason or "the feed did not complete"), None, False
        if not self._confirmed_stop(unit, d.slot, sub + ":stop"):
            return None, "the unit's stop was not confirmed", None, False
        travel, why, seen = self._measured_travel(d.unit, session, sub)
        if why or travel is None:
            return None, why or "no measured travel", None, False
        counts = move_counts(seen)
        high = counts.hi if counts is not None else abs(float(travel))
        usable = counts.decoder_usable if counts is not None else True
        return max(0.0, float(travel)), "", max(0.0, float(travel), high), usable

    def _probe_chunk(self, d, op, index, mm, tag="locate"):
        """One measured forward chunk of a localization: (travel, reached the sensor, contact, failure, travel by
        the larger count). With the head's sensor clear it is an edge feed (an arrival stops it); with another
        filament in the head the sensor cannot speak for this slot, so it is one plain measured command. A chunk
        that delivers under half of what it asked for is contact (creeping into the hub). RB-34 (N4): only a
        chunk whose encoder count was usable can be contact; one without that evidence is a shortfall."""
        from .typed_failure import OutcomeClass as C, shortfall
        caps = self.printer.capabilities().heads[d.head]
        sub = "%s:%s:%d" % (op, tag, index)
        if self._presence(d.head, caps) is False:
            feed = self._edge_feed(d, sub, total_override=mm, tail_override=0,
                                   timeout_override=max(30.0, mm / 10.0), command_limit=1,
                                   operation=self.operation_manager.handle(op))
            travel = float(feed.travel_mm or 0.0)
            high = getattr(feed, "travel_high_mm", None)
            high = max(travel, float(high)) if isinstance(high, (int, float)) and math.isfinite(high) else travel
            if feed.ok:
                return travel, True, False, "", high
            if not shortfall(feed.classes):
                return travel, False, False, feed.reason or "the feed failed", high
            if getattr(feed, "decoder_usable", True) is False:
                return travel, False, False, "", high
            return (travel, False, bool(feed.contact or C.NO_PROGRESS in feed.classes or travel < 0.5 * mm), "",
                    high)
        travel, why, high, usable = self._plain_chunk(d, op, sub, mm)
        if why:
            return 0.0, False, False, why, 0.0
        return travel, False, bool(usable and travel < 0.5 * mm), "", high

    def _pull_back_failed(self, d, total, why, finding=False) -> str:
        """Plain words for a pull-back that stopped: the slot, how far it came, and the physical reason
        (never operation ids or internal text; the raw reason goes to the log)."""
        logging.info("openace: pulling %s back stopped after %.0f mm: %s", d, total, why)
        unit = self.units.get(d.unit)
        empty = False
        try:
            snap = unit.snapshot() if unit is not None else None
            empty = snap is not None and d.slot < len(snap.slots) and snap.slots[d.slot].present is False
            gone = snap is None or not snap.connected
        except Exception:
            gone = True
        cause = ("its slot reads empty: the filament has left the unit" if empty else
                 "the unit is not connected" if gone else "it did not keep moving back")
        if finding:
            cause = cause.replace("did not keep moving back", "did not move")
            return ("openACE could not find where %s is in its tube (%s); check it, then %s"
                    % (self._label(d), cause, job_retry_words(self)))
        return ("%s could not be pulled back from the hub (it came back %.0f mm; %s); check it, then %s"
                % (self._label(d), total, cause, job_retry_words(self)))

    def _clear_path_for(self, head, op, home=False, requested=None) -> str:
        """Before anything moves at `head`: every parked slot that may reach the shared hub goes back
        first (hub-jam rule: whatever could meet the moving filament in the hub is clear of it). RB-33 rev 2e: in a
        selection (`home` False) a slot found at the head's sensor parks behind the hub by its `clear_mm`."""
        previous = self.__dict__.get("_park_behind_hub")
        self.__dict__["_park_behind_hub"] = not home
        self.__dict__["_localized_this_action"] = set()       # RB-36: one localize per slot per action
        try:
            return self._clear_path_for_impl(head, op, home, requested)
        finally:
            self.__dict__["_park_behind_hub"] = previous

    def _clear_path_for_impl(self, head, op, home=False, requested=None) -> str:
        for other, kind, mm in self._parked_in_the_way(requested or Destination(head, None, None), selection=not home):
            if self.stop_deferred() or getattr(self, "_rb25_replan", False):
                return ""                # a held stop / a slot found at the head: nothing more here
            if kind == REST and (self.loaded.parked(other) or {}).get("pulled_home"):
                # int-23: its record says 0 mm out; its far end is what may be in the hub
                logging.info("openace: %s was taken home and may still be up to %.0f mm out; taking it back before "
                             "anything else moves", self._label(other), self._rest_upper(other))
            else:
                logging.info("openace: %s is parked %s; taking it back before anything else moves",
                             self._label(other), "%.0f mm out" % mm if mm is not None else "at an unknown point")
            why = self._pull_home(other, op, kind, mm, behind_hub_only=not home)
            if why:
                return why
            if self.stop_deferred() or getattr(self, "_rb25_replan", False):
                return ""
            status = getattr(self, "localize_status", None) or {}
            if (other != requested and status.get("source") == str(other) and status.get("result") == "contact"
                    and self._position(other)[0] == UNKNOWN):
                # rb26-review (hub-jam rule): its localization met resistance with the head empty, so it may
                # be past the hub, and nothing proves otherwise; no other slot of this head moves. What was
                # seen, in plain words.
                return ("%s may still be in head %s's tube past the hub (probing it forward met resistance "
                        "about %.0f mm on, with head %s empty); nothing else on head %s moves until it is clear. "
                        "Check %s's tube, then %s"
                        % (self._label(other), head, float(status.get("forward_mm") or 0.0), head, head,
                           self._label(other), job_retry_words(self)))
        if self.stop_deferred() or getattr(self, "_rb25_replan", False):
            return ""
        # RB-25C §3.0.1: no slot of this head moves while a sibling is not proven clear of its hub.
        for other, kind, mm in self._not_proven_clear(head, skip=requested):
            why = self._guard_text(head, other, kind, mm)
            self.__dict__["_guard_refusal"] = why
            return why
        return ""

    # ----- RB-25C Part 1: a slot found in the shared tube; siblings not proven clear (§3.0) ---------------
    def _stranded_sibling(self, d):
        """The slot the head's record names in transit, when it is not `d` (an interrupted change)."""
        try:
            load = self.loaded.get(d.head)
        except KeyError:
            return None
        if load is None or not load.moving or load.destination is None or load.destination == d \
                or load.destination.is_direct:
            return None
        return load.destination

    def _withdraw_found_in_tube(self, d, stranded, op, forward) -> str:
        """§3.0.2 steps 1-2. Returns '' or the reason to stop."""
        load = self.loaded.get(d.head)
        fed = getattr(load, "fed_mm", None)
        back_off = min(float(fed or 0.0), float(self.config.hub_margin_mm) + float(self.config.hub_spring_mm)
                       + HUB_BLOCK_SLACK_MM)
        if fed is None:
            # Rev 9/10 (B1, S-b): no count says where the stranded slot is (an interrupted unload, or a crash before
            # its load counted anything). It is localized while `d` still fills the shared tube, so it can only meet
            # `d` at or behind its own merge, and backed off from there before `d` moves.
            why = self._localize_outgoing(stranded, d, op)
            if why:
                self.__dict__["_pair_refusal"] = why
                return why
            back_off = 0.0
        if back_off >= 1:
            # by the larger reverse count, so it never goes behind where its load started (rev 10, §3.4.1 sizing)
            counts = {"max": 0.0, "min": 0.0}

            def account(lo, hi, _commanded):
                counts["max"] += hi
                counts["min"] += lo
            why = self._sized_reverse(stranded, op, "stranded:backoff", lambda: back_off - counts["max"], account,
                                      require_clear=False)
            if why or counts["max"] <= 0:
                return self._pull_back_failed(stranded, counts["min"], why or "the back-off did not move")
            # RB-34 (#34): what is still fed is a near-side quantity: less max(larger, smaller / f)
            self.loaded.set_fed(d.head, stranded, max(0.0, float(fed) - self._near_back(counts["min"], counts["max"])))
        mm, bound = self._found_withdrawal_mm(d)
        total, total_hi, why = self._pull_back_counts(d, op, mm, "found", full=True, bound_hi=bound)
        self._set_parked(d, None, back_mm=total if total > 0 else None, back_hi_mm=total_hi if total > 0 else None)
        if why:
            return self._pull_back_failed(d, total, why)
        # (head, slot, back by the smaller count, the stranded slot, back by the larger count: RB-34 N8)
        self.__dict__["_found_in_tube"] = (d.head, d, total, stranded, total_hi)
        logging.info("openace: %s was found at head %s's sensor while %s is stranded: pulled back %.0f mm from "
                     "the sensor after %s backed off %.0f mm", self._label(d), d.head, self._label(stranded),
                     total, self._label(stranded), back_off)
        return ""

    def _localize_outgoing(self, y, x, op) -> str:
        """§3.0.2 (rev 9 B1, rev 10 S-b): `y`, on the head's record with no count of where it is, is fed toward
        the head in bounded chunks while `x` is at the head's sensor; it can only meet `x` at or behind its own
        merge. From that contact it backs off 150 mm by the larger reverse count where there is room (with its
        `hub_mm` known the merge is a known point and the back-off stays ahead of rest; with it unknown, never
        behind where the localization began), and must end at least `hub_margin_mm + hub_spring_mm` behind the
        contact by the smaller count. Otherwise `x` is not withdrawn and this stops with the evidence."""
        from .pair_bounds import OUT_BACKOFF_MM
        frozen = self._adaptive_freeze(y)
        hub, _head = self._distances(y)
        margin, spring = float(self.config.hub_margin_mm), float(self.config.hub_spring_mm)
        need = margin + spring
        budget = self._localize_budget(y, 0.0, None)
        status = {"state": "localizing", "source": str(y), "chunks": [], "result": None, "budget_mm": budget,
                  "while_at_sensor": str(x)}
        self.localize_status = status
        empty = []

        def before_chunk(_position, _position_lo=None):
            if self._slot_reads_empty(y):
                empty.append(y)
                return False
            return True
        probe = self._probe_forward(y, op, budget, frozen, before_chunk=before_chunk, status=status, tag="outlocate")
        forward = float(probe["forward"])
        status["forward_mm"] = forward
        counts = {"max": 0.0, "min": 0.0}

        def account(lo, hi, _commanded):
            counts["max"] += hi
            counts["min"] += lo
        if empty or (probe["why"] and self._slot_reads_empty(y)):
            status["result"] = "slot empty"
            return self._outgoing_text(y, x, forward, "empty")
        if probe["why"] or probe["held"] or not probe["stalled"]:
            status["result"] = "failed" if probe["why"] else "held stop" if probe["held"] else "bound"
            if forward >= REVERSE_RESOLUTION_MM:
                # what it fed comes back (never further than that: its start is not known)
                self._sized_reverse(y, op, "outlocate:return", lambda: forward - counts["max"], account,
                                    require_clear=False, frozen=frozen)
            if probe["held"]:
                return ""
            return self._outgoing_text(y, x, forward, "budget", str(probe["why"] or ""))
        status["result"] = "contact"
        room = min(OUT_BACKOFF_MM, float(hub) + margin) if hub is not None else min(OUT_BACKOFF_MM, forward)
        why = self._sized_reverse(y, op, "outlocate:backoff", lambda: room - counts["max"], account,
                                  require_clear=False, frozen=frozen)
        status["backoff_max_mm"], status["backoff_min_mm"] = round(counts["max"], 1), round(counts["min"], 1)
        logging.info("openace: %s met resistance %.0f mm toward head %s with %s at its sensor; backed off %.0f mm "
                     "(%.0f by the smaller count)", self._label(y), forward, y.head, self._label(x), counts["max"],
                     counts["min"])
        if why:
            return why if not self._slot_reads_empty(y) else self._outgoing_text(y, x, forward, "empty")
        if counts["min"] < need - 1e-6:
            return self._outgoing_text(y, x, forward, "at_merge")
        return ""

    def _outgoing_text(self, y, x, forward, kind, why=""):
        from .pair_bounds import pair_stop
        head = y.head
        yl, xl = self._label(y), self._label(x)
        if kind == "empty":
            seen = "%s's slot in %s reads empty" % (yl, y.unit)
            causes = "%s's filament has left its unit" % yl
            check = "Check %s's spool" % yl
        elif kind == "at_merge":
            seen = ("%s met resistance about %d mm after it started moving toward head %s, while %s is at head %s's "
                    "sensor, and could not be pulled back clear of that point" % (yl, round(forward), head, xl, head))
            causes = "%s's tip already at the hub with %s's filament in the shared tube; something in %s's tube" % (
                yl, xl, yl)
            check = "Check where %s and %s join the hub" % (xl, yl)
        else:
            seen = ("%s was fed %d mm toward head %s while %s is at head %s's sensor and met nothing" %
                    (yl, round(forward), head, xl, head))
            causes = "%s's filament not in its tube; head %s's filament sensor not reading" % (yl, head)
            check = "Check %s's tube" % yl
            if why:
                logging.info("openace: localizing %s stopped: %s", y, why)
        text = ("head %s could not be unloaded: %s. %s was not moved. Possible causes: %s. %s, then %s"
                % (head, seen, xl, causes, check, job_retry_words(self)))
        return pair_stop("localize", text)

    def _bound_reached_text(self, target, occupied, done) -> str:
        """§3.4: the occupant is back as far as where its load started and the incoming slot still meets it."""
        head = target.head
        return ("%s could not get past %s at the shared hub: %s was pulled back %.0f mm from head %s's sensor "
                "(as far as openACE pulls it back) and %s still met resistance. Possible causes: something in "
                "%s's tube; %s's filament still in the shared tube. Check where %s and %s join the hub, then %s"
                % (self._label(target), self._label(occupied), self._label(occupied), done, head,
                   self._label(target), self._label(target), self._label(occupied), self._label(occupied),
                   self._label(target), job_retry_words(self)))

    def _rb25c_fed_now(self, d) -> None:
        """§3.0.2 step 0: after each forward command of a load, how far it has fed is on the head's record
        (a lower bound), so an interruption at any point leaves it."""
        try:
            load = self.loaded.get(d.head)
        except (KeyError, AttributeError):
            return
        if load is not None and load.moving and load.destination == d and load.evidence == Evidence.IN_TRANSIT:
            self._record_stranded_fed(d.head)

    def _record_stranded_fed(self, head) -> None:
        """An interrupted load of an in-transit slot: how far it moved its filament forward from where this
        attempt started, as a lower bound (reverse readings at the most they can have been)."""
        try:
            load = self.loaded.get(head)
            d = load.destination if load is not None and load.moving else None
            if d is None or d.is_direct or not self._rb25(d) or load.evidence != Evidence.IN_TRANSIT:
                return                            # an outgoing record keeps the count its load left
            from .hub_check import row_sums
            # RB-34 (#50): a lower bound is near-side: the forward's smaller count less max(the reverse's larger,
            # its smaller / f)
            forward, _forward_hi, back, back_hi = row_sums(self._feed_rows(d))
            if forward > 0:                       # nothing fed: the record stands as it was
                self.loaded.set_fed(head, d, max(0.0, forward - self._near_back(back, back_hi)))
        except Exception:
            logging.exception("openace: how far the interrupted load fed could not be recorded")

    def _reseat_through_pair(self, head, stranded, found, op) -> str:
        """§3.0.2 step 3: `stranded` is brought to the head's sensor as the incoming slot of a swap pair whose
        occupant is the slot found in the shared tube. Its arrival is passage evidence: the occupant is
        behind the merge (CLEAR, with how far it came back from the sensor)."""
        x, total = found[1], float(found[2])
        total_hi = float(found[4]) if len(found) > 4 and found[4] is not None else None
        recipe = {"source": x, "clearance_observed_mm": total, "clearance_known": False, "path_clear_mm": int(total),
                  "stepped": True, "rb25": {"plan": "fallback", "hub_mm": None, "head_mm": None, "purpose": "swap"}}
        reach = self._routes(x)[1]
        if reach is not None:
            # its own run started inside the tube: only the route's reach bounds it (rev 6 delta 2)
            recipe["rb25c_cap"] = recipe["rb25c_step_cap"] = float(reach)
        # rev 10: by the larger count. RB-34 (N8, #80): the found withdrawal's real larger-count sum; the smaller count
        # by the slot's highest ratio only when no larger was counted (a one-count unit)
        recipe["rb25c_w_max"] = max(total, total_hi) if total_hi is not None else total * (self._r_max(x) or 1.0)
        recipe["clearance_high_mm"] = max(total, total_hi) if total_hi is not None else total
        self.__dict__["_pair_recipe"] = recipe
        self._rb25c_start = self._rb25c_forward = None
        self._pair_context = "unload"
        try:
            why = self._adaptive_arrive(stranded, x, recipe, [stranded, x], op)
        finally:
            self._pair_context = None
        if why:
            return why if is_pair_stop(why) else str(why)
        self._rb25c_start = self._rb25c_forward = None
        self._rb25c_after_commit(stranded)               # x's clear_mm from this passage; x CLEAR
        self.__dict__["_found_in_tube"] = None
        return ""

    def _found_withdrawal_mm(self, d):
        """(mm, bound): how far a slot found at the head's sensor is withdrawn (the swap's plan for it: its `clear_mm`,
        else the fallback) and the bound on the LARGER count that stops it (RB-34 rev 3d §6.4, B2): the slot's U
        (`_slot_bound`). With no U, a proven route (`reach_mm`, else `head_mm`) caps it by the smaller count,
        commanded as `_rest_command_mm` of it (rev 3e: at or short of rest whichever way the counts err); with no
        bound of any kind, `retract_mm` only (the slot is then recorded at an unknown point)."""
        clear, reach = self._routes(d)
        mm = float(clear) if clear is not None else float(self._fallback_plan(d)[0])
        bound, _source = self._slot_bound(d) if hasattr(self, "_slot_bound") else (None, None)
        if bound is not None:
            return mm, float(bound)
        proven = reach if reach is not None else self._distances(d)[1]
        if proven is not None:
            return min(mm, float(self._rest_command_mm(float(proven)))), None
        return float(self.config.retract_mm), None

    def _found_in_tube_for(self, head):
        found = self.__dict__.get("_found_in_tube")
        return found if found is not None and found[0] == head else None

    def _unproven(self, d) -> bool:
        record = self.loaded.parked(d) or {}
        return bool(record.get("clear") and record.get("unproven"))

    def _not_proven_clear(self, head, skip=None, unproven=False):
        """Siblings on `head` whose record does not show them clear of the shared hub (§3.0.1): UNKNOWN; with
        `unproven`, also a parking by its learned clearance that nothing has passed since (evidence only)."""
        out = []
        found = self._found_in_tube_for(head)
        for (unit, slot), fed in sorted(self.topology.wiring.items()):
            other = Destination(fed, unit, slot)
            if fed != head or other == skip or not self._rb25(other):
                continue
            if found is not None and found[1] == other:
                continue                          # §3.0.2: the pairing that follows proves it (or reports it)
            kind, mm = self._position(other)
            if kind == UNKNOWN or (unproven and kind == CLEAR and self._unproven(other)):
                # (a measured position past the hub is taken back by `_pull_home` before this runs; only a
                # position nobody knows stops the head)
                out.append((other, kind, mm))
        return out

    def _sibling_evidence(self, head, moving=None):
        """[(slot, plain words)] for every sibling of `head` that is not proven clear of the hub (§3.0.3)."""
        parts = []
        found = self._found_in_tube_for(head)
        if found is not None and found[1] != moving:
            parts.append((found[1], "%s was found in the shared tube and pulled back %.0f mm from head %s's sensor, "
                                    "which does not show it is clear of the hub"
                          % (self._label(found[1]), found[2], head)))
        for other, kind, mm in self._not_proven_clear(head, skip=moving, unproven=True):
            record = self.loaded.parked(other) or {}
            back = record.get("back_mm")
            if kind == CLEAR:
                words = ("%s was parked %.0f mm back from head %s's sensor by its learned hub clearance, and "
                         "nothing has passed the hub since to show it clear" % (self._label(other), float(back or 0.0),
                                                                                 head))
            elif kind == UNKNOWN and back:
                words = ("%s was last pulled back %.0f mm from head %s's sensor, which does not show it is clear "
                         "of the shared hub" % (self._label(other), float(back), head))
            elif kind == UNKNOWN:
                words = "where %s's filament is in head %s's tube is not known" % (self._label(other), head)
            else:
                words = "%s's filament may still reach the shared hub (%.0f mm out)" % (self._label(other), float(mm or 0.0))
            parts.append((other, words))
        # RB-36 (i): every near-rest sibling an openACE withdrawal left whose far end may be past its hub (words only;
        # `_not_proven_clear` alone decides when the head stops)
        for (unit, slot), fed in sorted(self.topology.wiring.items()):
            other = Destination(fed, unit, slot)
            if fed != head or other == moving or not self._rb25(other) or any(o == other for o, _w in parts):
                continue
            record = self.loaded.parked(other) or {}
            if self._position(other)[0] != REST or record.get("back_mm") is None:
                continue
            hub, _head = self._distances(other)
            if record.get("from_mm") is not None and self._rest_upper(other) <= (REST_AT_MM if hub is None
                                                                                  else float(hub)):
                continue
            parts.append((other, self._near_rest_words(other)))
        return parts

    def _near_rest_words(self, d) -> str:
        """RB-36 (i): the evidence words of a near-rest record that may reach the hub (labels; no diagnosis)."""
        record = self.loaded.parked(d) or {}
        if record.get("from_mm") is None:
            return "%s was taken home and how far out it still is is not known" % self._label(d)
        hub, _head = self._distances(d)
        upper = int(round(self._rest_upper(d)))
        if hub is None:
            return "%s was taken home and may still be up to %d mm out; the merge distance is not known" % (
                self._label(d), upper)
        return "%s was taken home and may still be up to %d mm out, past its merge at %d mm" % (
            self._label(d), upper, int(hub))

    def _resistance_text(self, head, moving, measured):
        """§3.0.3: `moving` met resistance (`measured`: what it did, in plain words); every sibling that may
        be the cause is named with what its record says, and the causes are listed without choosing one.
        None when no sibling is in doubt (the caller's own text stands)."""
        others = self._sibling_evidence(head, moving)
        if not others:
            return None
        names = [self._label(o) for o, _w in others]
        causes = ["%s's filament still in the shared tube" % n for n in names]
        causes.append("something in %s's tube" % self._label(moving))
        return ("%s %s. %s. Possible causes: %s. Check where %s join the hub, then %s"
                % (self._label(moving), measured, "; ".join(w for _o, w in others), "; ".join(causes),
                   " and ".join(names + [self._label(moving)]), job_retry_words(self)))

    def _guard_text(self, head, other, kind, mm):
        status = getattr(self, "localize_status", None) or {}
        fed = float(status.get("forward_mm") or 0.0) if status.get("source") == str(other) else 0.0
        record = self.loaded.parked(other) or {}
        back = record.get("back_mm")
        last = (" (it was last pulled back %.0f mm from head %s's sensor)" % (float(back), head)) if back else ""
        if kind == UNKNOWN:
            seen = ("openACE fed it %.0f mm toward head %s and it neither met anything nor reached the sensor%s"
                    % (fed, head, last)) if fed else "its position is not known%s" % last
        else:
            seen = "it is %.0f mm out, past where the hub may be" % float(mm or 0.0)
        return ("%s may still be in head %s's shared tube: %s. Nothing else on head %s moves until it is found. "
                "Possible causes: %s's filament in the shared tube; head %s's filament sensor not reading. Check "
                "%s's tube and head %s's sensor, then %s"
                % (self._label(other), head, seen, head, self._label(other), head, self._label(other), head,
                   job_retry_words(self)))

    def _pull_home_head(self, head, op, skip=None) -> str:
        """Explicit Unload: every slot of the head waiting at the hub goes home too (owner decision
        2026-11-30 point 4: openACE remembers it, and an Unload leaves nothing out of rest)."""
        for (unit, slot), fed in sorted(self.topology.wiring.items()):
            other = Destination(fed, unit, slot)
            if fed != head or not self._rb25(other):
                continue
            kind, mm = self._position(other)
            if kind == CLEAR:
                _hub, head_mm = self._distances(other)
                if head_mm is None or other == skip:
                    continue                 # behind the hub, distance unknown: harmless where it is
                # Localize it at the (now empty) head's sensor, a known distance, then bring it home.
                why = self._localize(other, op, 0.0, None, home=True)
                if why:
                    return why
                kind, mm = self._position(other)
                if kind == REST:
                    self.__dict__.setdefault("_brought_home", []).append(other)
                continue
            if kind == UNKNOWN and (other == skip or self._distances(other)[1] is None):
                continue                     # found only at the sensor, which says nothing more here
            if kind in (EXACT, BOUNDED, UNKNOWN):
                why = self._pull_home(other, op, kind, mm)
                if why:
                    return why
                if self._position(other)[0] == REST:
                    self.__dict__.setdefault("_brought_home", []).append(other)
        return ""

    def _reservation_keys_for_parked(self, head):
        """The reservation keys of every parked slot of `head` that an action there may move."""
        from .reservations import unit_keys
        keys = []
        for (unit, slot), fed in sorted(self.topology.wiring.items()):
            other = Destination(fed, unit, slot)
            if fed != head or not self._rb25(other):
                continue
            kind, mm = self._position(other)
            if kind in (EXACT, BOUNDED, UNKNOWN, CLEAR) or (kind == REST and not self._behind_hub(other, kind, mm)):
                keys += unit_keys(unit, slot, self.units[unit].capabilities())
        return keys

    # ----- learning at the commit ----------------------------------------------------------------------
    def _start_load_record(self, d, attempt) -> None:
        """Called at the start of each load attempt: where it starts, as a range from rest, when that is
        known well enough to learn from (RB-25/RB-27).

          * Attempt 1 from rest (no record, a clean rest, or a to-rest withdrawal), or staged this swap
            from a true rest: exact.
          * A retry (RB-27): where the measured pull-back after the previous attempt left it -- the
            previous start plus its measured forward, less the pull-back, whose reverse reading may be
            off by up to 1 - rest_withdraw_fraction either way (`_rb27_next_start`).
        A hub-parked start never learns (its position is a reverse reading of the swap before; loads
        from it would ratchet head_mm upward swap after swap). An arrival measured by an earlier
        attempt of the same load is kept (`_rb25_pending_head`): the hardware case of 2026-11-30 (B1
        reached the sensor on attempt 1, the capture missed, attempt 2 loaded) learns from attempt 1."""
        start = getattr(self, "_rb25_start", None)
        self._rb25c_note_start(d, attempt)
        self._hub_track_attempt(d, attempt)          # RB-26: where it starts, for the hub check only
        self._rb25_attempt = None
        self._rb25_retreat = 0.0
        # Every attempt records its own arrival (review X1): an attempt that loads without one commits
        # nothing, and an earlier attempt's exact arrival only counts when the final one agrees.
        self._rb25_pending_head = None
        self._rb27_arrival = None
        if attempt == 1:
            self._rb27_first_exact = None
            if start is None or start[0] != d:
                return
            _d, kind, out, rest = start[:4]
            info = start[4] if len(start) > 4 else None
            if kind == REST and rest is not None:
                self._rb25_attempt = (d, 0.0, 0.0, rest, info)
            elif kind == STAGED and out is not None and rest is not None and info is None:
                # Staged this swap from a true rest (the ACE's own, or no record): a forward measurement
                # less one short back-off. From a rest openACE's withdrawal made, the start itself is only
                # known to that withdrawal's reading error: nothing is learned.
                self._rb25_attempt = (d, float(out), float(out), rest, info)
            return
        following = getattr(self, "_rb27_next_start", None)
        self._rb27_next_start = None
        if following is not None and following[0] == d:
            _d, lo, hi = following
            self._rb25_attempt = (d, float(lo), float(hi), NEAR, None)

    def _note_target_retreat(self, d, mm) -> None:
        attempt = getattr(self, "_rb25_attempt", None)
        if attempt is not None and attempt[0] == d and isinstance(mm, (int, float)) and math.isfinite(mm):
            self._rb25_retreat = getattr(self, "_rb25_retreat", 0.0) + max(0.0, float(mm))

    def _note_head_arrival(self, d, forward, forward_hi=None) -> None:
        """The feed of this attempt reached the head's sensor `forward` mm (net, from where it started)
        beyond its start. A feed that retreated more than a hub back-off on the way learns nothing: its
        net travel rests on reverse readings. RB-34 (#51): `forward` is the smaller count (or a (lo, hi) pair),
        `forward_hi` the larger: the arrival is a range (start's low + forward's smaller, start's high + its
        larger), exact only when that span is; the run (an eject bound, N1) is the smaller count."""
        if isinstance(forward, (tuple, list)):
            forward, forward_hi = forward[0], forward[1]
        if not isinstance(forward, (int, float)) or not math.isfinite(forward) or forward <= 0:
            return
        forward = float(forward)
        forward_hi = max(forward, float(forward_hi)) if isinstance(forward_hi, (int, float)) \
            and math.isfinite(forward_hi) else forward
        self._rb25c_forward = (d, forward)     # RB-25C: this attempt's run to the sensor (by the smaller count)
        attempt = getattr(self, "_rb25_attempt", None)
        if attempt is None or attempt[0] != d:
            return
        limit = float(self.config.hub_margin_mm) + float(self.config.hub_spring_mm) + HUB_BLOCK_SLACK_MM
        if getattr(self, "_rb25_retreat", 0.0) > limit:
            return
        _d, lo, hi, rest, info = attempt
        self._rb27_arrival = (d, lo + forward, hi + forward_hi)
        # RB-34 H3 (spec §3.2 amendment): exactness is judged on the START's uncertainty only; the gap between the
        # forward's two counts is not uncertainty about the route, so head_mm (start low + the forward's smaller
        # count) and head_hi_mm (start high + its larger) are learned each by its own count.
        if hi - lo <= 0.5 and getattr(self, "_rb27_first_exact", None) is None:
            # The first exact arrival of this load (a from-rest attempt): kept, but committed only when
            # the attempt that finally loads confirms it (review X1: a sensor glitch or a strand ahead
            # can trip the sensor early).
            self._rb27_first_exact = (d, lo + forward, rest, info, hi + forward_hi)
        self._rb25_pending_head = (d, lo + forward, hi + forward_hi, rest, info, hi - lo)

    def _log_under_read(self, d, measured, info) -> None:
        """Calibration for the hardware (`rest_withdraw_fraction`): a load after openACE's own withdrawal
        home says how far that withdrawal really went (from where it started, less where this load
        started), against what was commanded and what the ACE counted. Hardware 2026-11-30 read 102 %."""
        _hub, head = self._distances(d)
        if info is None or head is None:
            return
        back, start = info[0], info[1]
        commanded = info[2] if len(info) > 2 else None
        real = start - (float(head) - float(measured))
        if real < REST_FULL_BELOW_MM or back <= 0:
            return
        back_hi = info[3] if len(info) > 3 and info[3] is not None else back
        head_hi = self._head_hi(d)
        logging.info("openace: %s: the last withdrawal home was commanded %s, read %.0f mm by the ACE's smaller "
                     "count (%.0f by the larger) and was about %.0f mm (reverse reads %.0f %%; it ended about %.0f "
                     "mm %s rest; head distance %d mm, %d by the larger count)",
                     self._label(d), "%.0f mm" % commanded if commanded is not None else "an unknown length",
                     back, back_hi, real, 100.0 * back / real, abs(start - real),
                     "short of" if start > real else "past", int(head), int(head_hi or head))
        log = self.__dict__.setdefault("under_read_log", [])
        log.append({"source": "%s:%d" % (d.unit, d.slot), "commanded_mm": commanded, "counted_mm": back,
                    "counted_hi_mm": back_hi, "real_mm": real, "start_mm": start,
                    "measured_load_mm": float(measured), "head_mm": float(head),
                    "head_hi_mm": float(head_hi or head), "fraction": self._fraction()})
        del log[:-20]

    # ----- the head after a failed load (UX-11) ----------------------------------------------------
    def _note_pulled_home(self, d) -> None:
        """A load's pull-back of `d` completed. It stays the evidence only while nothing is fed after it:
        any forward motion appends a row to the attempt's records and spoils the mark."""
        rows = (getattr(self, "adaptive_status", None) or {}).get("attempts")
        self._ux11_pulled_home = (d, rows, len(rows)) if isinstance(rows, list) else None

    def _pulled_home(self, d) -> bool:
        mark = getattr(self, "_ux11_pulled_home", None)
        rows = (getattr(self, "adaptive_status", None) or {}).get("attempts")
        return bool(mark is not None and mark[0] == d and mark[1] is rows and isinstance(rows, list)
                    and len(rows) == mark[2])

    def _settle_failed_load(self, d, op) -> None:
        """A load that failed for good, whose last motion was a completed pull-back, with the head sensor
        reading clear and the slot's position known within a safe span: the head is empty (owner,
        2026-11-29: "Why is there confusion at all about the state?"). Nothing weaker settles it (trust
        the head sensor; RB-28): an incomplete pull-back, a feed after it, a sensor that reads filament
        or cannot be read, a closed operation, a fixed-path slot (no position record to keep), or a
        position the pull-back leaves known only as a wide range or not at all (review 2026-12-02: such
        a record read as "rest" or sent a localization the wrong way). Those keep the in-transit record,
        which the next press settles by bringing the filament to the head's sensor and back."""
        try:
            if not self._pulled_home(d) or self._closed(op) or self._aborting(op) or not self._rb25(d):
                return
            caps = self.printer.capabilities().heads[d.head]
            if not caps.toolhead_sensor or self._presence(d.head, caps) is not False:
                return
            load = self.loaded.get(d.head)
            if load is None or not load.moving or load.destination != d:
                return
            position = self._failed_load_position(d)
            if position is None:
                return
            out_mm, extra = position
            if not self._save_parked(d, out_mm, exact=True, **extra):
                return                        # the slot's position did not reach the disk: keep the record
            self.loaded.set(d.head, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
            logging.info("openace: %s: the failed load was pulled back and %s reads clear: recorded empty",
                         self._label(d), d.head)
        except Exception:
            logging.exception("openace: the head after a failed load could not be settled")
        finally:
            self._ux11_pulled_home = None

    def _failed_load_position(self, d):
        """Where the attempt's completed pull-back left `d`, from what this attempt measured: forward
        (exact) and the pull-back's reverse reading (off by up to 1 - rest_withdraw_fraction). Returns
        (out_mm, record extras) for a definite position, or None when it is not known well enough."""
        # RB-34 (#52): the forward's and the reverse's smaller and larger counts
        forward, forward_hi = self._fed_mm(), self._fed_hi_mm()
        reverse, reverse_hi = self._own_reverse_mm(d), self._own_reverse_hi_mm(d)
        attempt = getattr(self, "_rb25_attempt", None)
        if attempt is None or attempt[0] != d or forward <= 0 or reverse <= 0:
            return None                       # where it started (or what moved) is not known
        _d, lo, hi = attempt[:3]
        if hi <= 0.0:
            # From rest, and pulled back by `_rest_command_mm` (ends at or short of rest): the record a
            # withdrawal home writes, so the next load from it is judged the same way.
            return 0.0, dict(_rest_extra(reverse, reverse_hi, forward, forward_hi), pulled_home=True)   # RB-36
        f = self._fraction()
        upper = max(0.0, hi + forward_hi - reverse * f)
        lower = max(0.0, lo + forward - self._near_back(reverse, reverse_hi))
        if upper <= 0.0:
            # Even its farthest estimate is at rest: the near-rest record a withdrawal home writes, with
            # what it took, so the next load judges how well that start is known (`_rest_info`).
            # (`from_mm` the lower estimate of where it started, `from_hi_mm` the upper, as every writer)
            return 0.0, dict(_rest_extra(reverse, reverse_hi, lo + forward, hi + forward_hi), pulled_home=True)
        if upper - lower > BOUNDED_SPAN_MAX_MM:
            return None
        return upper, {"approx": True, "low_mm": min(lower, upper)}

    def _rb27_after_pull_back(self, d, forward, reverse, anchor=None) -> None:
        """RB-27: the next attempt's start after a measured pull-back, as a range from rest: this
        attempt's start, plus `forward` (measured feed, exact), less `reverse` (the ACE's reverse
        count, off by up to 1 - rest_withdraw_fraction either way: hardware 2026-11-30 read 102 %).
        `anchor`: where the pull-back started, exactly (the tip at the head's sensor, a known head
        distance): the start's own width does not carry over. RB-34 (#53): `forward`, `reverse` and `anchor` are
        numbers or (lo, hi) pairs; the low end is near-side (the forward's smaller, less max(the reverse's larger,
        its smaller / f)), the high end far-side (the forward's larger, less the reverse's smaller x f)."""
        from .hub_check import counts_pair
        self._hub_after_pull_back(d, forward, reverse, anchor)  # RB-26: any known start, not only learning ones
        attempt = getattr(self, "_rb25_attempt", None)
        self._rb27_next_start = None
        if attempt is None or attempt[0] != d or forward is None or reverse is None:
            return
        f = self._fraction()
        fwd_lo, fwd_hi = counts_pair(forward)
        rev_lo, rev_hi = counts_pair(reverse)
        _d, lo, hi = attempt[:3]
        if anchor is not None:
            a_lo, a_hi = counts_pair(anchor)
            lo, hi = a_lo - fwd_lo, a_hi - fwd_hi
        self._rb27_next_start = (d, lo + fwd_lo - self._near_back(rev_lo, rev_hi), hi + fwd_hi - rev_lo * f)

    # ----- RB-25C: run, reach and clear_mm learned at the commit ----------------------------------------------
    def _rb25c_note_start(self, d, attempt) -> None:
        """Where attempt 1 starts, when that is known to be behind its merge or at rest: the start a run may
        bound (never a start inside the shared tube: an UNKNOWN or a slot found there, rev 6 delta 2)."""
        self._rb25c_forward = None
        if attempt != 1:
            self._rb25c_start = None
            return
        start = getattr(self, "_rb25_start", None)       # where the selection found it (the head record now
        if start is None or start[0] != d:               # names it in transit)
            self._rb25c_start = None
            return
        kind, out = start[1], start[2]
        record = self.loaded.parked(d) or {}
        if kind == REST:
            self._rb25c_start = (d, REST, None)
        elif kind == CLEAR:
            back = (self.__dict__.get("_rb25c_sel_back") or {}).get(d)
            back_hi = None
            if back is None:
                back = record.get("back_mm")
                back_hi = record.get("back_hi_mm")
            # RB-34: (slot, CLEAR, back by the smaller count, back by the larger: `_pair_floor` N8)
            self._rb25c_start = (d, CLEAR, float(back) if back else None,
                                 float(back_hi) if back and back_hi is not None else None)
        elif kind in (EXACT, BOUNDED) and self._behind_hub(d, kind, out):
            self._rb25c_start = (d, kind, None)
        else:
            self._rb25c_start = None

    def _rb25c_run(self, d):
        """(run_mm, start_back_mm) of the load being committed, for its head record (§3.4). RB-34 (N1, #74): the run
        is an eject bound, so it is the forward's smaller count (`_note_head_arrival` keeps that)."""
        start = getattr(self, "_rb25c_start", None)
        forward = getattr(self, "_rb25c_forward", None)
        if start is None or start[0] != d or forward is None or forward[0] != d or not self._rb25(d):
            return None, None
        if start[1] == REST:
            return forward[1], None
        # behind a merge: `start_back_mm` 0 when the count that put it there is not known (still "behind a
        # merge", which is what the bound needs to know)
        return forward[1], float(start[2]) if start[2] is not None else 0.0

    def _rb25c_after_commit(self, d) -> None:
        """After the committed load of `d`: its route's reach, and the occupant's `clear_mm` (passage proof)."""
        start = getattr(self, "_rb25c_start", None)
        forward = getattr(self, "_rb25c_forward", None)
        self._rb25c_start = self._rb25c_forward = None
        if start is not None and start[0] == d and start[1] != REST and forward is not None and forward[0] == d:
            # RB-34 (N1, #75): the reach is an eject bound, from the run's smaller count
            clear, reach = self._routes(d)
            if reach is None or forward[1] > reach + 0.5:
                self._write_routes(d, clear, forward[1], "longest run to head %s %d mm" % (d.head, round(forward[1])))
        self._rb25c_prove_siblings(d)
        pending, self._rb25c_pending_clear = getattr(self, "_rb25c_pending_clear", None), None
        if pending is None:
            return
        occupant, withdrawn, known, raise_it = pending[:4]
        withdrawn_hi = pending[4] if len(pending) > 4 else None
        clear, reach = self._routes(occupant)
        value = int(math.ceil(withdrawn)) + (0 if known else CLEAR_MARGIN_MM)
        if raise_it and (clear is None or value > clear):
            note = ("clears the hub after %d mm from head %s (saved %d mm)" % (round(withdrawn), occupant.head, value)
                    if clear is None else "hub clearance raised %d -> %d mm" % (clear, value))
            self._write_routes(occupant, value, reach, note)
        # passage: the occupant is behind the merge
        if self._position(occupant)[0] in (UNKNOWN, CLEAR):
            self._set_parked(occupant, None, clear=True, back_mm=withdrawn if withdrawn > 0 else None,
                             back_hi_mm=withdrawn_hi if withdrawn > 0 else None)

    def _rb25c_prove_siblings(self, d) -> None:
        """`d` reached the head's sensor through the shared tube: every sibling parked unproven is behind the
        merge. One stepped back to let `d` through has its clearance raised to where it is now."""
        stepped = self.__dict__.pop("_rb25c_stepped", {}) or {}
        for (unit, slot), fed in sorted(self.topology.wiring.items()):
            other = Destination(fed, unit, slot)
            if fed != d.head or other == d or not self._rb25(other) or not self._unproven(other):
                continue
            record = self.loaded.parked(other) or {}
            back = record.get("back_mm")
            self._set_parked(other, None, clear=True, back_mm=back, back_hi_mm=record.get("back_hi_mm"))
            if other in stepped and back:
                clear, reach = self._routes(other)
                if clear is None or back > clear:
                    self._write_routes(other, int(math.ceil(back)), reach, "hub clearance raised %s -> %d mm (%s passed "
                                       "after it was stepped back)" % (clear, math.ceil(back), self._label(d)))

    def _rb25c_step_unproven(self, d, op) -> bool:
        """A load of `d` met resistance: each sibling parked unproven is stepped back one
        `hub_backoff_step_mm`, never past its bound U (§3.4.4 rev 11b: rest-anchored first, its route's reach only
        without one; with no U it is only named). True when one moved (the retry then tries again past it)."""
        moved = False
        step = float(self.config.hub_backoff_step_mm)
        for (unit, slot), fed in sorted(self.topology.wiring.items()):
            other = Destination(fed, unit, slot)
            if fed != d.head or other == d or not self._rb25(other) or not self._unproven(other):
                continue
            record = self.loaded.parked(other) or {}
            back = float(record.get("back_mm") or 0.0)
            back_hi = float(record.get("back_hi_mm") or back)
            bound, _source = self._slot_bound(other)
            # RB-34: the bound U is an eject bound: judged on the larger count
            if bound is None or back_hi + step > float(bound):
                continue
            # code review S-a: the step is sized on the larger count's room to U, so it never passes it
            total, total_hi, why = self._pull_back_counts(other, op, step, "unproven", full=True,
                                                          bound_hi=float(bound) - back_hi)
            self._set_parked(other, None, clear=True, back_mm=back + total, unproven=True,
                             back_hi_mm=back_hi + total_hi)
            if total > 0:
                self.__dict__.setdefault("_rb25c_stepped", {})[other] = back + total
                moved = True
            if why:
                break
        return moved

    def _rb25c_note_passage(self, occupant, recipe, extended=True) -> None:
        """The incoming slot reached the head's sensor through the shared tube after `occupant` was retracted
        `clearance_observed_mm` from the sensor: that retract cleared the hub (§3.1). A known clearance is
        raised only when steps past it ran (`extended`; review 2026-12-07: it crept up on every swap)."""
        if occupant is None or recipe is None or not self._rb25(occupant):
            return
        withdrawn = float(recipe.get("clearance_observed_mm", 0.0) or 0.0)
        if withdrawn <= 0:
            return
        rb = recipe.get("rb25") or {}
        if rb.get("plan") == "hub":
            return                                        # the rest-anchored pair learns its own way
        known = rb.get("plan") == "clear"
        # RB-34: clear_mm is far-side (the smaller count, `clearance_observed_mm`); the record keeps the larger too
        high = recipe.get("clearance_high_mm")
        high = max(withdrawn, float(high)) if isinstance(high, (int, float)) and math.isfinite(high) else None
        if known and not extended:
            self._rb25c_pending_clear = (occupant, withdrawn, True, False, high)
            return
        self._rb25c_pending_clear = (occupant, withdrawn, known, True, high)

    def _distances_save_success(self, d) -> None:
        """After a committed load of `d`. What is learned:

          * the final (successful) attempt's arrival, exact when it started from a known rest;
          * an exact arrival of an earlier attempt of the same load, only when the final arrival's range
            contains it (within `ARRIVAL_AGREEMENT_MM`): a sensor tripped early on attempt 1 by a glitch
            or a strand ahead must not beat the true one (review X1);
          * otherwise the final range's lower side when it is narrow (<= 2 x margin), or nothing.
        A start whose own uncertainty is wider than that (a near rest after a long reverse reading)
        learns nothing while no head distance is known yet (review X4); with one known, the growth gate
        of `_learn_head` decides."""
        pending, self._rb25_pending_head = getattr(self, "_rb25_pending_head", None), None
        first, self._rb27_first_exact = getattr(self, "_rb27_first_exact", None), None
        self._rb25_attempt = None
        margin = float(self.config.hub_margin_mm)
        if pending is not None and pending[0] == d:
            _d, lo, hi, rest, info = pending[:5]
            # RB-34 H3: the start's own uncertainty (the forward's two counts are not part of it)
            span = float(pending[5]) if len(pending) > 5 else hi - lo
            if first is not None and first[0] == d and span > 0.5 \
                    and lo - ARRIVAL_AGREEMENT_MM <= first[1] <= hi + ARRIVAL_AGREEMENT_MM:
                _d, exact, rest, info = first[:4]
                lo, hi = exact, (first[4] if len(first) > 4 else exact)
                span = 0.0              # the final arrival confirms the first, exact one
            # The route this load measured, for this session's Unload even when it cannot be saved.
            self.__dict__.setdefault("_route_hint", {})[d] = (lo, hi, self._slot_fingerprint(d))
            start_error = (1.0 - self._fraction()) * float(info[0]) if info else 0.0
            if span <= 0.5 and self._distances(d)[1] is None and start_error > 2 * margin:
                logging.info("openace: %s: route measured from a rest known only to within %.0f mm; not "
                             "learned", self._label(d), start_error)
            elif span <= 0.5:
                self._log_under_read(d, lo, info)
                self._learn_head(d, lo, rest, info, measured_hi=hi)
            elif span <= 2 * margin:
                # From a range (RB-27): its LOWER side. Too short is the safe direction for every use of
                # head_mm that can do harm -- a withdrawal home ends short of rest, never out of the unit;
                # the fast leg ends short of the sensor -- and behind-the-hub withdrawals still clear the
                # hub, which lies at least 2 x margin behind a slot's hub distance's own margin.
                if self._learn_head(d, lo, NEAR, None, measured_hi=hi):
                    self.__dict__.setdefault("_head_error", {})[d] = span
            else:
                logging.info("openace: %s: route measured only to within %.0f mm on a retry; not learned",
                             self._label(d), span)
        correction, self._rb25_pending_hub = getattr(self, "_rb25_pending_hub", None), None
        if correction is not None:
            # RB-33: (source, the measured hub (learned short), origin_near, origin_far, W by the smaller count, W by
            # the larger); the occupant's range: far end origin_far - W_lo x f, near end origin_near - max(W_hi, W_lo / f)
            source, measured, near, far, w_lo, w_hi = correction
            self._learn_hub(source, measured, correction=True)
            upper = max(0.0, float(far) - float(w_lo) * self._fraction())
            lower = max(0.0, float(near) - self._near_back(w_lo, w_hi))
            self._set_parked(source, upper, exact=True, approx=True, low_mm=min(lower, upper))
        self._rb25c_after_commit(d)
        self._clear_parked(d)

    # ----- the departing slot's unload, staging and withdrawal (spec S1-S3) -----------------------------
    def _unload_and_withdraw(self, recipe, op, retry=False) -> str:
        """Tip shaping and the inlet clear (S1); then, when B's hub is to be learned, B is staged against
        A (S2); then A's whole withdrawal (S3), all inside the unload's stop window."""
        if recipe is None or not recipe.get("stage") or recipe.get("staged"):
            return self._automatic_unload(recipe, op, retry=retry)
        recipe["defer_clearance"] = True
        try:
            why = self._automatic_unload(recipe, op, retry=retry)
        finally:
            recipe["defer_clearance"] = False
        if why:
            return why
        recipe["staged"] = True
        b = recipe["stage"]["target"]             # (the re-plan inside may drop the stage: B is still the target)
        why = self._stage_incoming(recipe, op)
        kind, out = self._position(b)
        start = getattr(self, "_rb25_start", None)
        if start is not None and start[0] == b:
            rest = start[3] if start[1] in (REST, STAGED) else None
            info = (start[4] if len(start) > 4 else None) if rest is not None else None
            self._rb25_start = (b, STAGED, out, rest, info) if kind == EXACT else (b, kind, out, None, None)
        if why:
            from .unload import UnloadFailure
            from .typed_failure import OutcomeClass as C, classes_of
            return UnloadFailure(classes_of(why) or {C.INSPECT}, "while staging %s at the hub: %s"
                                 % (self._label(b), why))
        return self._automatic_unload(recipe, op, retry=True, clearance_only=True)

    def _arrival_length(self, d):
        """How far `d` still has to travel to its head's sensor when its head distance is known."""
        _hub, head = self._distances(d)
        if head is None:
            return None
        start = getattr(self, "_rb25_start", None)
        out = (float(start[2] or 0.0) if start is not None and start[0] == d and start[1] in (EXACT, STAGED)
               else 0.0)
        return max(float(STAGE_CHUNK_MM), float(head) - out)
