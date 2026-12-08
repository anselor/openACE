"""PURGE-02: the one purge resolver (§B), its temperatures (§C) and the measured push (§A).

Printer-neutral: the printer's own numbers (the minimum prime, `min_flush_vol`, its heater limit, the
measured `sensor_to_nozzle_mm`) arrive through the configuration and the printer's capabilities.
"""
import logging
import math
from dataclasses import dataclass
from typing import Mapping, Optional

from ..domain.purge_rule import is_clear, material_base, normalise_colour, purge_rule


@dataclass(frozen=True)
class PurgePlan:
    mm3: float          # the whole computed purge, at `t_high`
    t_high: float       # capture, push and purge run here
    t_new: float        # the new filament's own temperature; a step-down when below `t_high`
    rule: str           # what decided the volume, for the load log
    from_text: str = ""  # RB-35: the outgoing slot's label ("A2", "the hand-fed filament"; "" when not known)
    to_text: str = ""    # RB-35: the incoming slot's label


def _same_filament(a, b) -> bool:
    """Base material type (PURGE-04: "PLA Matte" is PLA) and colour (normalised) both known and equal."""
    ma, mb = material_base(a.get("material")), material_base(b.get("material"))
    ca, cb = normalise_colour(a.get("color")), normalise_colour(b.get("color"))
    return ma is not None and ma == mb and ca is not None and ca == cb


def _number(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return None
    return float(value)


class PurgeMixin:
    def _slicer_change(self) -> bool:
        """A slicer tool change in a running print (its RESUME included), not a load while paused."""
        active = self.config.print_active
        return bool(active is not None and active())

    def _heater_max(self, head) -> Optional[float]:
        limits = getattr(self.printer, "tip_limits", None)
        if limits is not None:
            try:
                found, _why = limits(head)
                if found is not None and _number(found.max_temp) is not None:
                    return float(found.max_temp)
            except Exception:
                pass
        return _number(self.config.max_temp)

    def resolve_purge(self, head: str, identity, in_print: bool, tool=None, t_new: float = 0.0,
                      outgoing=None, incoming=None, outgoing_identity=None) -> PurgePlan:
        """§B: the purge for loading `identity` into `head`, from the filament last through it. In a print:
        the same filament again is the minimum prime (PURGE-03 D1); else the slicer's own purge, its
        table entry as written, from the head's filament to the filament sliced `tool` selects, in that
        filament's extruder block; otherwise openACE's colour/material rule x openACE's purge
        multiplier. Never below the minimum prime."""
        old = self.loaded.last_through(head)
        new = {"material": getattr(identity, "material", None) or None,
               "color": normalise_colour(getattr(identity, "color", None)), "additional_colors": []}
        minimum = float(self.config.purge_minimum_mm3)
        volume, words, multiplier, why = None, "", 1.0, None
        if in_print and old is not None and tool is not None:
            if _same_filament(old, new):
                # PURGE-03 D1: the same filament again; Orca's diagonal is 0.
                volume, words = 0.0, "same filament"
            else:
                volume, why = self._slicer_entry(old, tool)
                if volume is not None:
                    words = "print flush table"
        if volume is None:
            # openACE's own purge, scaled by openACE's multiplier (never the slicer's).
            found = purge_rule(old, new, self.config.min_flush_vol_mm3, minimum)
            volume = float(found["purge_mm3"])
            if found["case"] == "identical":
                words = "same filament"
            else:
                clear = is_clear((old or {}).get("color")) or is_clear(new["color"])
                words = "colour formula, %s%s" % ("clear, " if clear else "",
                                                   _change_words(old, new, identity, outgoing_identity,
                                                                 found["material_mm3"] == 0))
            if why:
                words += " (%s)" % why
            multiplier = self._openace_multiplier(head)
        if multiplier != 1.0:
            words += " x%g" % multiplier
        mm3 = max(float(volume) * multiplier, minimum)
        t_new = float(t_new or 0.0)
        t_old = _number((old or {}).get("nozzle_temp"))
        t_high = max(t_old, t_new) if t_old is not None else t_new
        cap = self._heater_max(head)
        if cap is not None:
            t_high = max(min(t_high, cap - 5), t_new)
        if t_old is None and t_new:
            words += "; last temperature unknown, purging at %.0f" % t_new
        return PurgePlan(mm3, t_high, t_new, words, self._purge_side(outgoing), self._purge_side(incoming))

    def _purge_side(self, destination) -> str:
        """RB-35: a slot's label for the purge line ("" when not known)."""
        if destination is None:
            return ""
        if getattr(destination, "is_direct", False) or getattr(destination, "unit", None) is None:
            return "the hand-fed filament"
        try:
            return self._label(destination)
        except Exception:
            return ""

    def _slicer_entry(self, old: dict, tool: int):
        """PURGE-03: (mm3, None) from the print's table, as written: the block of the extruder Orca gave
        the filament sliced `tool` selects, rows = every print filament like the head's (largest
        counts). (None, why) when the table has no such entry."""
        exps = self.expectations
        table = exps.flush_table
        if table is None:
            return None, None
        found, why = table.destination(tool)
        if found is None:
            return None, why
        filament, block = found
        filaments = exps.print_filaments
        if len(filaments) != table.filaments:
            return None, "the print's filament list does not match its purge table"
        entries = [table.entry(block, i, filament) for i, f in enumerate(filaments) if _same_filament(old, f)]
        entries = [e for e in entries if e is not None]
        if not entries:
            return None, None
        return max(entries), None

    def _openace_multiplier(self, head: str) -> float:
        scale = self.config.purge_multiplier
        if scale is None:
            return 1.0
        try:
            factor = float(scale(head))
        except Exception:
            return 1.0
        return factor if math.isfinite(factor) and factor > 0 else 1.0

    def _push_mm(self, head: str, caps, past_sensor_mm: Optional[float] = None) -> Optional[float]:
        """§A: the measured length to push past the capture, or None for the purge macro's `load_mm`
        (not measured: the printer says so once per head; or under 1 mm, logged). The capture's commanded
        travel is what the head already holds past its sensor; the ACE's overrun past the trip is not
        measured, so the push errs long, never short. `past_sensor_mm` (PRELOAD-01: the screen's grip)
        replaces the capture when given."""
        measured = caps.sensor_to_nozzle_mm
        if not measured:
            return None
        past = caps.capture_mm if past_sensor_mm is None else past_sensor_mm
        push = float(measured) - float(past or 0)
        if push < 1:
            logging.info("openace: head %s: push %.0f mm is under 1 mm; using the purge macro's load_mm",
                         head, push)
            return None
        return push

    def _purge_log(self, head: str, plan: PurgePlan) -> None:
        """RB-35 §1: the resolved plan, at DEBUG only (never the console: a plan is not a purge)."""
        logging.debug("openace: head %s: purge plan %.0f mm3, %s", head, plan.mm3, plan.rule)

    def _purge_planned(self, plan: PurgePlan) -> str:
        sides = ("%s to %s, " % (plan.from_text, plan.to_text)) if plan.from_text and plan.to_text else ""
        return "planned %.0f mm3: %s%s" % (plan.mm3, sides, plan.rule)

    def _purge_done(self, head: str, plan: PurgePlan, result) -> None:
        """RB-35 §2: after `printer.finish_load` returned, one console line for the purge it reports, or none
        (a failure during the push, nothing past it, nothing reported on a failure)."""
        data = getattr(result, "data", None) or {}
        data = data if isinstance(data, Mapping) else {}
        extrusion = data.get("extrusion")
        extrusion = extrusion if isinstance(extrusion, Mapping) else {}
        step = data.get("step_down")
        extruded = _finite_or_none(extrusion.get("extruded_mm"))
        pushed = _finite_or_none(extrusion.get("pushed_mm"))
        staged = "pushed_mm" in extrusion
        planned = self._purge_planned(plan)
        prime = ""
        if isinstance(step, Mapping) and step.get("done") is False:
            prime = "; the last prime did not finish at %.0f C (%s)" % (
                float(step.get("target") or 0.0), step.get("reason") or "no reason given")
        if getattr(result, "ok", False):
            if extruded is None:
                if prime:
                    text = "purged at the purge position (%s)%s: amount unknown; the next heat-up sets its " \
                           "temperature" % (planned, prime)
                else:
                    text = "purged at the purge position (%s; the purge macro does not report what it extruded)" \
                           % planned
            elif not staged:
                text = "purged %.1f mm of filament including the load push at the purge position (%s)%s" % (
                    extruded, planned, prime)
            else:
                text = "purged %.1f mm of filament at the purge position (%s)%s" % (
                    max(0.0, extruded - (pushed or 0.0)), planned, prime)
            if prime and extruded is not None:
                text += "; the next heat-up sets its temperature"
        else:
            if extruded is None:
                return
            if not staged:
                if extruded <= 0:
                    return
                text = "the purge stopped after %.1f mm of filament including the load push (%s)" % (
                    extruded, planned)
            else:
                if not pushed or pushed <= 0 or extruded <= pushed:
                    return             # RB-35 blocker 1: a failure during the push is not a purge
                text = "purge stopped after %.1f mm of filament (%s)" % (extruded - pushed, planned)
        line = "openace: head %s: %s" % (head, text)
        logging.info("%s", line)
        self._say_console(line)

    def _tail_purge_said(self, head, source, pushed, why, reason="") -> str:
        """RB-35 §3: a tail purge's line, with labels ("" when nothing was pushed)."""
        if not pushed:
            return ""
        whose = ("%s's filament" % self._label(source)) if source is not None and not \
            getattr(source, "is_direct", False) and getattr(source, "unit", None) is not None else "the head's filament"
        if reason:
            text = "%s purge stopped after %d mm of %s (%s)" % (why, pushed, whose, reason)
        else:
            text = "purged %d mm of %s at the purge position (%s)" % (pushed, whose, why)
        line = "openace: head %s: %s" % (head, text)
        logging.info("%s", line)
        self._say_console(line)
        return text


def _finite_or_none(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _colour_label(identity, colour):
    """RB-35 §5: a colour as a person names it: the identity's colour name, else its filament name, else the hex."""
    for name in (getattr(identity, "color_name", None), getattr(identity, "name", None)):
        if isinstance(name, str) and name.strip():
            return name.strip()
    if isinstance(colour, str) and colour:
        return colour if colour.startswith("#") else "#" + colour
    return "unknown colour"


def _change_words(old, new, identity, out_ident, same_base):
    """RB-35 §5: what changed, from the rule's own `old` (last_through) to the identity being loaded."""
    to_colour = _colour_label(identity, new.get("color"))
    after = new.get("material") or "unknown material"
    if old is None:
        return "last filament unknown, %s (%s)" % (material_base(new.get("material")) or after, to_colour)
    from_hex = old.get("color")
    if out_ident is not None and normalise_colour(getattr(out_ident, "color", None)) == from_hex and from_hex:
        from_colour = _colour_label(out_ident, from_hex)
    else:
        from_colour = _colour_label(None, from_hex)
    colours = "colour change: %s to %s" % (from_colour, to_colour)
    differ = normalise_colour(from_hex) != normalise_colour(new.get("color"))
    if same_base:
        base = material_base(new.get("material")) or after
        return "same material (%s)%s" % (base, (", " + colours) if differ else "")
    before = old.get("material") or "unknown material"
    return "%s to %s%s" % (before, after, (", " + colours) if differ else "")
