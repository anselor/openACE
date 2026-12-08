"""Hub stall check (RB-26, docs/design/2026-12-02-hub-stall-check.md).

Owner 2026-11-29: "If feeding gets an interruption in the vicinity of the shared hub, try feeding each of
the other slots forward and pull back in sequence" -- after "first you need to pull back A1 or it'll
still be jammed against A2" -- and "if multiple slots hit an obstruction without reaching the head in the
vicinity of the same distance then there's likely an obstruction in the tube".

When a load stalls short of the head, at or past the slot's learned hub, and the retry pull-back has
taken it back behind that hub, each other slot of the head is probed forward, one at a time, with the
localization chunks (`_probe_forward`): one that reaches the head's sensor shows the tube after the hub is
open (and, if it was the filament left in the path, it is taken home or unloaded normally); one that
stalls goes back what it was fed. Stalls of different slots at about the same place, on a reference both
slots have learned (distance short of the head, else past the hub), name the shared tube.

Every position is an RB-25 record: a probed slot's bound is saved before each stretch it moves, so a stop
or a link loss leaves it on record and the next press takes it back (hub-jam rule). Texts use ids ("head
h1", "ace0:1" through `_label`); the binding relabels them.
"""
import logging
import math

from ..model.topology import Destination
from .reservations import unit_keys
from .slot_distances import (BOUNDED, BOUNDED_SPAN_MAX_MM, CLEAR, EXACT, HUB_BLOCK_SLACK_MM, REST,
                             STAGE_CHUNK_MM, STAGE_RECORD_SPAN_MM)
from .wording import job_retry_words, retry_words

# A probe that ends this close to where the slot started counts as back at rest.
AT_REST_MM = 10.0


FORWARD_ROW_KEYS = ("fast_leg", "probe", "nudge")
REVERSE_ROW_KEYS = ("overfeed_retract", "backoff")


def part_counts(part, key):
    """RB-34: (lo, hi) of one feed-record part: `key` ("travel_mm" or "actual_mm") is the credited smaller count,
    `high_mm` the larger (= lo when absent). (None, None) when it measured nothing."""
    value = _finite(part.get(key)) if isinstance(part, dict) else None
    if value is None:
        return None, None
    lo = max(0.0, float(value)) if key == "travel_mm" else abs(float(value))
    high = _finite(part.get("high_mm"))
    return lo, (max(lo, abs(high)) if high is not None else lo)


def row_sums(rows):
    """RB-34: (forward lo, forward hi, reverse lo, reverse hi) summed over feed records."""
    fwd_lo = fwd_hi = rev_lo = rev_hi = 0.0
    for row in rows:
        for key in FORWARD_ROW_KEYS:
            lo, hi = part_counts(row.get(key), "travel_mm")
            if lo is not None:
                fwd_lo, fwd_hi = fwd_lo + lo, fwd_hi + hi
        for key in REVERSE_ROW_KEYS:
            lo, hi = part_counts(row.get(key), "actual_mm")
            if lo is not None:
                rev_lo, rev_hi = rev_lo + lo, rev_hi + hi
    return fwd_lo, fwd_hi, rev_lo, rev_hi


def tip_walk(rows):
    """(farthest by the far walk, where the near walk ends) of a feed's filament tip, in mm from where the attempt
    started, by the unit's own counts: every forward advances it, every pull-back the feed made itself (a re-push's
    back-off, an overfeed retract) takes it back. RB-34 (#55): the far walk advances by each forward's larger
    count and takes back each reverse's smaller (hub-side uses); the near walk advances by the smaller and takes
    back the larger (net_near). (None, None) when nothing was measured. The plain sum of the
    forwards counts a re-push's second run over the same stretch twice (d5febe0: a stall at ~200 mm was
    reported as 290)."""
    tip_hi = tip_lo = far_hi = far_lo = 0.0
    seen = False
    for row in rows:
        for key in FORWARD_ROW_KEYS:
            lo, hi = part_counts(row.get(key), "travel_mm")
            if lo is not None:
                tip_hi += hi
                tip_lo += lo
                far_hi, far_lo, seen = max(far_hi, tip_hi), max(far_lo, tip_lo), True
        for key in REVERSE_ROW_KEYS:
            lo, hi = part_counts(row.get(key), "actual_mm")
            if lo is not None:
                tip_hi = max(0.0, tip_hi - lo)
                tip_lo = max(0.0, tip_lo - hi)
    return (far_hi, tip_lo) if seen else (None, None)


def tip_reach_near(rows):
    """RB-34 (#62): the farthest the tip got by the near walk (each forward's smaller count, each reverse's larger):
    what a feed's own pull-back was commanded on, for pull-back sizing. None when nothing was measured."""
    tip = far = 0.0
    seen = False
    for row in rows:
        for key in FORWARD_ROW_KEYS:
            lo, _hi = part_counts(row.get(key), "travel_mm")
            if lo is not None:
                tip += lo
                far, seen = max(far, tip), True
        for key in REVERSE_ROW_KEYS:
            _lo, hi = part_counts(row.get(key), "actual_mm")
            if hi is not None:
                tip = max(0.0, tip - hi)
    return far if seen else None


def counts_pair(value):
    """(lo, hi) of a travel given as a number (one count) or a (lo, hi) pair; (None, None) for None."""
    if value is None:
        return None, None
    if isinstance(value, (tuple, list)):
        lo, hi = float(value[0]), float(value[1])
        return lo, max(lo, hi)
    return float(value), float(value)


class HubCheckMixin:
    # ----- the published record -----------------------------------------------------------------------
    def _hub_check_begin(self, d) -> None:
        """A new selection into `d.head`: the check has not run for it."""
        self.hub_check_status = {"head": d.head, "source": str(d), "state": "idle", "runs": 0,
                                 "stall": None, "rows": [], "verdict": ""}
        self._hub_found, self._hub_stalls = [], []

    # ----- when it runs ---------------------------------------------------------------------------------
    def _hub_routes(self, d):
        """The head's other routes the check could move (RB-25 routes: measured travel, no configured
        path); their unit's state is judged per slot when the check runs."""
        return [Destination(head, unit, slot) for (unit, slot), head in sorted(self.topology.wiring.items())
                if head == d.head and (unit, slot) != (d.unit, d.slot)
                and self._rb25(Destination(head, unit, slot))]

    def _feed_met_resistance(self, d) -> bool:
        for row in self._feed_rows(d):
            for key in ("fast_leg", "probe", "nudge"):
                part = row.get(key)
                if isinstance(part, dict) and part.get("contact"):
                    return True
        return False

    # ----- where the stalled slot is (kept apart from RB-25/RB-27 learning) ------------------------------
    def _parked_range(self, d):
        """(low, high) of where `d` starts from rest, by its parked record, before the head's record names
        it; None when it is not known (an interrupted record, an unknown or merely `clear` position)."""
        from .slot_distances import IN_HEAD, UNKNOWN
        start = getattr(self, "_rb25_start", None)
        if start is not None and start[0] == d and start[1] in (IN_HEAD, UNKNOWN, CLEAR):
            return None
        record = self.loaded.parked(d)
        if record is None or record.get("clean"):
            return 0.0, 0.0
        out = _finite(record.get("out_mm"))
        if out is None:
            return None
        back = _finite(record.get("back_mm"))
        if out == 0.0 and back:
            # Near rest after openACE's own withdrawal home of `from_mm`, read as `back_mm`: the real
            # leftover is from - back / read, at most from - back x f for any read up to 1 / f (an over-read
            # of 1.02 was seen on hardware 2026-11-30). Without `from_mm`, the share left uncommanded.
            frm = _finite(record.get("from_hi_mm"))
            if frm is None:
                frm = _finite(record.get("from_mm"))
            # RB-34 (#56): `back_mm` is the smaller count (the far end); the uncommanded share by the larger
            if frm is not None and frm > 0:
                return 0.0, max(0.0, frm - back * self._fraction())
            back_hi = _finite(record.get("back_hi_mm")) or back
            return 0.0, (1.0 - self._fraction()) * max(back, back_hi)
        low = _finite(record.get("low_mm"))
        if record.get("exact") and not record.get("approx"):
            low = out
        elif low is None:
            low = out if record.get("exact") else 0.0
        return min(low, out), out

    def _hub_note_start(self, d) -> None:
        """Called before the head's record names the incoming slot: its start range for this load."""
        rng = self._parked_range(d) if self._rb25(d) else None
        self._hub_load_start = None if rng is None else (d, rng[0], rng[1])

    def _hub_track_attempt(self, d, attempt) -> None:
        """Each attempt's start range: the load's start on attempt 1, else where the last measured
        pull-back left it (`_hub_after_pull_back`)."""
        if attempt == 1:
            start = getattr(self, "_hub_load_start", None)
            self._hub_track = start if start is not None and start[0] == d else None
        else:
            following = getattr(self, "_hub_next", None)
            self._hub_track = following if following is not None and following[0] == d else None
        self._hub_next = None

    def _hub_after_pull_back(self, d, forward, reverse, anchor=None) -> None:
        """As RB-27's range, for any known start: plus the measured forward, less the reverse reading (off
        by up to 1 - rest_withdraw_fraction either way). `anchor`: where the pull-back started, exactly
        (the tip at the head's sensor): used instead of start + forward. RB-34 (#57): `forward`, `reverse` and
        `anchor` are numbers or (lo, hi) pairs: the low end adds the forward's smaller and takes off max(the
        reverse's larger, smaller / f); the high end adds the forward's larger and takes off the reverse's
        smaller x f."""
        track = getattr(self, "_hub_track", None)
        self._hub_next = None
        if forward is None or reverse is None:
            return
        f = self._fraction()
        fwd_lo, fwd_hi = counts_pair(forward)
        rev_lo, rev_hi = counts_pair(reverse)
        near = max(rev_hi, rev_lo / f)
        if anchor is not None:
            a_lo, a_hi = counts_pair(anchor)
            self._hub_next = (d, a_lo - near, a_hi - rev_lo * f)
            return
        if track is None or track[0] != d:
            return
        self._hub_next = (d, track[1] + fwd_lo - near, track[2] + fwd_hi - rev_lo * f)

    def _hub_stall(self, d, result):
        """Where this failed attempt stopped, as a (low, high) range from rest, when it is a stall short of
        the head near the hub that the check is for; else None. Read before the retry pull-back settles
        the attempt's feed records."""
        if result.stage != "feed" or not self._rb25(d) or not self._hub_routes(d):
            return None
        caps = self.printer.capabilities().heads[d.head]
        if not caps.toolhead_sensor or self._presence(d.head, caps) is not False:
            return None
        if not self._feed_met_resistance(d):
            return None              # a bound or a timeout is not a stall
        track = getattr(self, "_hub_track", None)
        rows = self._feed_rows(d)
        far = tip_walk(rows)[0]
        near = tip_reach_near(rows)
        if track is None or track[0] != d or far is None:
            logging.info("openace: %s stalled but where it started is not known; no hub check", d)
            return None
        # RB-34 (#58): where the stall was: its near end by the near walk's farthest point, its far end by the far
        # walk's
        stall = (max(0.0, float(track[1]) + near), max(0.0, float(track[2]) + far))
        hub, _head = self._distances(d)
        if hub is not None and stall[1] < hub:
            logging.info("openace: %s stopped about %.0f mm out, short of its hub (%d mm): its own tube; "
                         "no hub check", self._label(d), stall[1], hub)
            return None
        return stall

    def _incoming_behind_hub(self, d, stall):
        """The stalled slot's range after the retry pull-back, when it is behind its hub (the owner: pull
        A1 back first, or it is still jammed against A2); else None. With no hub learned for it: at or
        below the shortest hub learned on any route of the head, or, with none learned there, near rest
        (at most min(BOUNDED_SPAN_MAX_MM, half the stall point)); and in both cases at least margin +
        spring + slack behind where it stalled."""
        following = getattr(self, "_hub_next", None)
        if following is None or following[0] != d:
            return None
        lo, hi = max(0.0, float(following[1])), max(0.0, float(following[2]))
        hub, _head = self._distances(d)
        if hub is not None:
            limit = float(hub)
        else:
            hubs = [h for h in (self._distances(Destination(head, unit, slot))[0]
                                for (unit, slot), head in sorted(self.topology.wiring.items()) if head == d.head)
                    if h is not None]
            limit = float(min(hubs)) if hubs else min(float(BOUNDED_SPAN_MAX_MM), stall[0] / 2.0)
            limit = min(limit, stall[0] - (float(self.config.hub_margin_mm) + float(self.config.hub_spring_mm)
                                           + HUB_BLOCK_SLACK_MM))
        if hi > limit:
            logging.info("openace: %s is only known to be within %.0f mm of rest after its pull-back, not "
                         "behind its hub; no hub check", self._label(d), hi)
            return None
        return lo, hi

    # ----- the check -------------------------------------------------------------------------------------
    def _hub_check(self, d, op, stall, incoming, ident=None):
        """Probe each other slot of `d.head`. Returns (outcome, text): ("done", "") when every slot was
        probed or skipped; ("stopped", "") for a held stop (what was fed came back first); ("replan", "")
        when a slot with no head distance was found at the sensor (the head's record names it; the request
        is planned again as a change from it); ("failed", why)."""
        status = self.hub_check_status
        status.update(state="checking", runs=int(status.get("runs", 0)) + 1, stall=_range(stall), rows=[],
                      verdict="")
        self._progress("detail", "hub_check")
        stalls = []
        found = []
        for o in self._hub_routes(d):
            row = {"source": str(o)}
            status["rows"].append(row)
            why = self._closed(op) or self._aborting(op)
            if why:
                status["state"] = "stopped"
                return "failed", str(why)
            if self.stop_deferred():
                status["state"] = "stopped"
                return "stopped", ""
            skip = self._hub_skip(o)
            if skip:
                row["skipped"] = skip
                continue
            keys = self._hub_lease(op, o)
            if keys is None:
                row["skipped"] = "its unit is in use"
                continue
            was_tracked = (o.unit, o.slot) in self.operation_manager.slots(op)
            self._progress("step", ("hub_check", "%s:%d" % (o.unit, o.slot)))   # "Checking B2" (UX-11)
            outcome, why, point = self._hub_probe(d, o, op, row, incoming, ident)
            if outcome == "failed":
                status["state"] = "stopped" if (self._closed(op) or self._aborting(op)) else "failed"
                return "failed", why
            if outcome == "replan":
                status["state"] = "replan"
                return "replan", ""
            # Its moves ended with a confirmed stop: its unit is given back at once (d5febe0 review D5).
            self.operation_manager.release_lease(op, keys)
            if not was_tracked:
                self.operation_manager.untrack_slot(op, o.unit, o.slot)
            if outcome == "stopped":
                status["state"] = "stopped"
                return "stopped", ""
            if outcome == "head":
                found.append(o)
            elif point is not None:
                stalls.append((o, point))
            caps = self.printer.capabilities().heads[d.head]
            if self._presence(d.head, caps) is not False:
                status["state"] = "failed"
                return "failed", ("head %s's sensor still reads filament after %s went back during the "
                                  "hub check" % (d.head, self._label(o)))
        status["state"] = "done"
        self._hub_found = list(found)
        self._hub_stalls = list(stalls)
        if not found:
            status["verdict"] = self._shared_tube_text(d, stall, stalls)
        logging.info("openace: hub check of %s after %s stalled: %s", d.head, self._label(d), "; ".join(
            "%s %s" % (r["source"], r.get("result") or "skipped: " + r.get("skipped", "")) for r in status["rows"]))
        return "done", ""

    def _hub_skip(self, o) -> str:
        """Why `o` is not probed ('' when it may be): slot-empty is a stop; a slot that may be in the hub
        was taken back by the hub-jam rule before the selection moved anything, so one still out is not
        pushed."""
        hold = self._strand_hold(o)
        if hold != "grips":
            return "its unit is disconnected" if hold == "disconnected" else "its slot reads empty"
        kind, out = self._position(o)
        if kind not in (REST, EXACT, BOUNDED, CLEAR) or not self._behind_hub(o, kind, out):
            return "its position is not known to be behind the hub"
        return ""

    def _hub_lease(self, op, o):
        """Reserve `o`'s unit for its own moves. The keys newly taken (given back right after), or None
        when another operation holds them."""
        keys = unit_keys(o.unit, o.slot, self.units[o.unit].capabilities())
        owner = self.operation_manager.lease_owner(op)
        new = [k for k in keys if self.operation_manager.holder(k) != owner]
        if not self.operation_manager.ensure_lease(op, keys):
            return None
        return new

    def _hub_start(self, o):
        """(low, high) of where `o` starts, from rest; (None, None) when it is only known to be behind
        the hub."""
        kind, out = self._position(o)
        if kind == REST:
            return 0.0, 0.0
        if kind in (EXACT, BOUNDED):
            record = self.loaded.parked(o) or {}
            low = record.get("low_mm")
            low = float(low) if _finite(low) is not None and (record.get("approx") or kind == BOUNDED) \
                else float(out)
            return min(low, float(out)), float(out)
        return None, None

    def _hub_name_head(self, d, o, incoming) -> str:
        """`o` is at the head's sensor: before it moves again, the stalled slot's range goes on record as
        parked and the head's record names `o` (persist before motion). '' or why it could not be saved."""
        saved = self._save_parked(d, incoming[1], exact=False, low_mm=incoming[0])
        if saved and self.loaded.mark_in_transit(d.head, o, self.identities.get("%s:%d" % (o.unit, o.slot)),
                                                 outgoing=True) is not False:
            return ""
        return ("%s reached head %s during the hub check, but that could not be recorded on disk; fix "
                "persistence (save_variables), then %s" % (self._label(o), d.head,
                                                          job_retry_words(self)))

    def _hub_probe(self, d, o, op, row, incoming, ident=None):
        """Probe `o` forward. (outcome, why, stall range): outcome "head", "contact", "clear", "stopped",
        "replan" or "failed"."""
        lo, hi = self._hub_start(o)
        clean = lo == 0.0 and hi == 0.0 and bool((self.loaded.parked(o) or {}).get("clean"))
        _hub_o, head_o = self._distances(o)
        cap = float(self.config.adaptive_arrival_cap_mm)
        margin, spring = float(self.config.hub_margin_mm), float(self.config.hub_spring_mm)
        budget = cap
        if head_o is not None and lo is not None:
            # RB-34 (#96): a cap that must let it reach the sensor (else a budget stop reads as a stall): the route
            # by the larger count
            budget = min(cap, max(float(STAGE_CHUNK_MM),
                                  float(self._head_hi(o)) - lo + margin + spring + HUB_BLOCK_SLACK_MM))
        saved = {"to": None}

        def before_chunk(position_fed, _position_fed_lo=None):
            # Persist before motion: a bound covering the next stretch reaches the disk first.
            if saved["to"] is not None and position_fed <= saved["to"]:
                return True
            if lo is None:
                ok = self._save_parked(o, None)            # behind the hub, distance unknown: unknown now
                saved["to"] = budget
                return ok
            ahead = min(budget, position_fed + STAGE_RECORD_SPAN_MM - STAGE_CHUNK_MM)
            ok = self._save_parked(o, hi + ahead, exact=False, low_mm=lo)
            saved["to"] = ahead
            return ok
        frozen = self._adaptive_freeze(o)
        tag = "hub_check:%s:%d" % (o.unit, o.slot)     # sub ids unique per probed slot
        # Its own time budget (a swap's selection deadline may be nearly spent by now).
        deadline = self.clock.now() + float(self.config.adaptive_timeout_s)
        probe = self._probe_forward(o, op, budget, frozen, before_chunk=before_chunk, status=row, tag=tag,
                                    deadline=deadline)
        forward = float(probe["forward"])
        forward_hi = float(probe.get("forward_hi", forward))
        row["forward_mm"] = _mm(forward)
        if probe["why"]:
            why = str(probe["why"])
            row["result"] = "stopped"
            if why == "the position could not be saved":
                return "failed", ("could not record where %s is on disk before moving it; fix persistence "
                                  "(save_variables) and retry" % self._label(o)), None
            logging.info("openace: hub check of %s stopped: %s", o, why)
            return "failed", "the hub check of %s stopped: %s" % (self._label(o), why), None
        if probe["arrived"]:
            row["result"] = "head"
            if head_o is None and clean and self._learn_head(o, forward, "clean", None, measured_hi=forward_hi):
                # From the ACE's own rest (its flag went empty -> present): that forward IS its route.
                head_o = self._distances(o)[1]
            why = self._hub_name_head(d, o, incoming)
            if why:
                return "failed", why, None
            if head_o is not None:
                # At the sensor: exactly its head distance from rest. Home by it directly (RB-34 F1); the
                # head's record names it until it is home and the sensor reads clear.
                # RB-33 rev 2e (code review low): the hub check runs inside a selection: it parks behind the hub
                previous = self.__dict__.get("_park_behind_hub")
                self.__dict__["_park_behind_hub"] = True
                try:
                    why = self._home_from_sensor(o, op)
                finally:
                    self.__dict__["_park_behind_hub"] = previous
                if why:
                    return "failed", why, None
                caps = self.printer.capabilities().heads[d.head]
                if self._presence(d.head, caps) is not False:
                    return "failed", ("head %s's sensor still reads filament after %s was taken home during the "
                                      "hub check" % (d.head, self._label(o))), None
                if self.loaded.mark_in_transit(d.head, d, ident) is False:
                    return "failed", ("could not record the load on disk after the hub check; fix persistence "
                                      "(save_variables) and retry"), None
                self._clear_parked(d)
                return "head", "", None
            # No head distance: never a guessed withdrawal. The head's record names it and the request is
            # planned again as a change from it (RB-25 re-plan): the normal unload takes it back.
            self._clear_parked(o)
            if getattr(self, "_replan_pass", False):
                # Already planned again once in this command: the head's record names it, so the next press
                # unloads it first. A pause, never a failure without one.
                return "failed", ("%s reached head %s during the hub check and is on record there; it is "
                                  "unloaded first on the next try, then %s loads; %s"
                                  % (self._label(o), d.head, self._label(d),
                                     job_retry_words(self))), None
            self._rb25_replan = True
            logging.info("openace: %s reached head %s during the hub check; planning the load again as a change "
                         "from it", self._label(o), d.head)
            return "replan", "", None
        point = None
        if probe["held"]:
            row["result"] = "held stop"
        elif probe["stalled"]:
            row["result"] = "contact"
            if lo is not None:
                point = (lo + forward, hi + forward_hi)        # RB-34: near end by the smaller, far by the larger
                row["stall"] = _range(point)
        else:
            row["result"] = "clear"
            if head_o is not None and lo is not None and forward >= float(head_o) - lo:
                # Past where its head's sensor is, with nothing in the way and no arrival (owner 2026-10-04:
                # report what was seen and the possible causes).
                row["evidence"] = ("%s ran %d mm, past its head distance (%d mm), without the head sensor "
                                   "tripping: its route, the tube or head %s's sensor"
                                   % (self._label(o), round(forward), head_o, o.head))
        # Back what it was fed (commanded `rest_withdraw_fraction` above 200 mm: the ACE's encoder and motor counts
        # can disagree in either direction, RB-34: reverse under-reads to about 0.92 and over-reads to about 1.3
        # measured, A4 2026-12-08; the withdrawal runs by the smaller count, so a share of it ends at or short of
        # rest), then home by the nearest-rest estimate of where that left it.
        back = self._stage_withdraw(o, op, tag + ":return", self._rest_command_mm(forward), frozen) \
            if forward >= 1 else (0.0, 0.0)
        if back is None:
            return "failed", self._pull_back_failed(o, 0.0, "the pull-back did not move"), None
        back, back_hi = back
        row["back_mm"] = _mm(back)
        if lo is None:
            # It started somewhere behind the hub, distance unknown, and came back about what it was fed:
            # where it is now is not known (never "clear" again without evidence).
            self._set_parked(o, None)
        else:
            # RB-34 (#59): far end by the forward's larger less the reverse's smaller; near end by the forward's
            # smaller less max(the reverse's larger, its smaller / f)
            upper = max(0.0, hi + forward_hi - back)
            lower = min(upper, max(0.0, lo + forward - self._near_back(back, back_hi)))
            if upper <= AT_REST_MM:
                self._clear_parked(o)
            else:
                self._set_parked(o, upper, exact=True, approx=True, low_mm=lower)
                if lower > AT_REST_MM:
                    # Home by its nearest-rest estimate (never past rest); RB-25 records it near rest.
                    why = self._pull_home(o, op, EXACT, upper)
                    if why:
                        return "failed", why, None
        outcome = "stopped" if probe["held"] else ("contact" if probe["stalled"] else "clear")
        return outcome, "", point

    # ----- the verdict ---------------------------------------------------------------------------------
    def _stall_reference(self, a, ra, b, rb):
        """Both stalls on one reference the two slots have learned: ("head", range_a, range_b) as distance
        short of the head; else ("hub", ...) as distance past the hub merge; else None."""
        hub_a, head_a = self._distances(a)
        hub_b, head_b = self._distances(b)
        if head_a is not None and head_b is not None:
            # RB-34 (#98): "short of the head" widened by each route's two counts
            hi_a, hi_b = self._head_hi(a), self._head_hi(b)
            return "head", (head_a - ra[1], hi_a - ra[0]), (head_b - rb[1], hi_b - rb[0])
        if hub_a is not None and hub_b is not None:
            m = float(self.config.hub_margin_mm)
            return "hub", (ra[0] - hub_a - m, ra[1] - hub_a - m), (rb[0] - hub_b - m, rb[1] - hub_b - m)
        return None

    def _shared_tube_text(self, d, stall, stalls) -> str:
        """'' or the plain words for the stalled slot and other slots stopping at about the same place.
        A range wider than twice the band cannot say "the same place": no verdict from it."""
        band = float(self.config.shared_stall_band_mm)
        matched, where = [], None
        for o, point in stalls:
            ref = self._stall_reference(d, stall, o, point)
            if ref is None:
                continue
            kind, mine, theirs = ref
            if mine[1] - mine[0] > 2 * band or theirs[1] - theirs[0] > 2 * band:
                continue
            if max(mine[0], theirs[0]) - min(mine[1], theirs[1]) <= band:
                matched.append(o)
                if where is None:
                    mid = max(0.0, (mine[0] + mine[1]) / 2.0)
                    where = ("about %d mm short of head %s" % (round(mid), d.head) if kind == "head"
                             else "about %d mm past the hub, short of head %s" % (round(mid), d.head))
        if not matched:
            return ""
        names = [self._label(x) for x in [d] + matched]
        who = ("%s and %s both" % tuple(names) if len(names) == 2
               else "%s and %s all" % (", ".join(names[:-1]), names[-1]))
        return ("%s stopped %s without reaching it: something probably blocks the tube they share after the "
                "hub (a broken piece or a kink). Check that tube, then %s"
                % (who, where, job_retry_words(self)))

    def _hub_found_text(self) -> str:
        found = getattr(self, "_hub_found", None) or []
        if not found:
            return ""
        names = [self._label(o) for o in found]
        head = found[0].head
        return "%s reached head %s during the hub check and %s taken home" % (
            names[0] if len(names) == 1 else "%s and %s" % (", ".join(names[:-1]), names[-1]),
            head, "was" if len(names) == 1 else "were")

    def _hub_failure_text(self, d) -> str:
        """What the check saw, for the pause of a load that still did not get through."""
        status = getattr(self, "hub_check_status", None) or {}
        if not status.get("runs"):
            return ""
        if status.get("verdict"):
            return status["verdict"]
        found = self._hub_found_text()
        if found:
            return "%s, so the tube after the hub let it through; %s's own tube or where it enters the hub may " \
                   "be blocked" % (found, self._label(d))
        parts = [row["evidence"] for row in status.get("rows", []) if row.get("evidence")]
        for o, point in getattr(self, "_hub_stalls", None) or []:
            parts.append("%s stopped about %d mm from its spool" % (self._label(o), round(point[1])))
        return ("during the hub check " + "; ".join(parts)) if parts else ""


def _finite(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value) else None


def _mm(value):
    """A status number: rounded when finite, else None (a non-JSON value in status stops Klipper)."""
    value = _finite(value)
    return None if value is None else round(value, 1)


def _range(pair):
    return None if pair is None else [_mm(pair[0]), _mm(pair[1])]
