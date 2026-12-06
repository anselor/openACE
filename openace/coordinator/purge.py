"""PURGE-02: the one purge resolver (§B), its temperatures (§C) and the measured push (§A).

Printer-neutral: the printer's own numbers (the minimum prime, `min_flush_vol`, its heater limit, the
measured `sensor_to_nozzle_mm`) arrive through the configuration and the printer's capabilities.
"""
import logging
import math
from dataclasses import dataclass
from typing import Optional

from ..domain.purge_rule import normalise_colour, purge_rule


@dataclass(frozen=True)
class PurgePlan:
    mm3: float          # the whole computed purge, at `t_high`
    t_high: float       # capture, push and purge run here
    t_new: float        # the new filament's own temperature; a step-down when below `t_high`
    rule: str           # what decided the volume, for the load log


def _same_filament(a, b) -> bool:
    """Material (case-insensitive) and colour (normalised) both known and equal."""
    ma, mb = (str(x.get("material") or "").strip().lower() for x in (a, b))
    ca, cb = normalise_colour(a.get("color")), normalise_colour(b.get("color"))
    return bool(ma) and ma == mb and ca is not None and ca == cb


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

    def resolve_purge(self, head: str, identity, in_print: bool, tool=None, t_new: float = 0.0) -> PurgePlan:
        """§B: the purge for loading `identity` into `head`, from the filament last through it. In a print:
        the slicer's own purge (its table from the head's filament to `tool` x its flush multiplier) when
        the file has that entry; otherwise openACE's colour/material rule x openACE's purge multiplier.
        Never below the minimum prime."""
        old = self.loaded.last_through(head)
        new = {"material": getattr(identity, "material", None) or None,
               "color": normalise_colour(getattr(identity, "color", None)), "additional_colors": []}
        minimum = float(self.config.purge_minimum_mm3)
        volume, words, multiplier = None, "", 1.0
        if in_print and old is not None and tool is not None:
            # The slicer's own purge, as the file computes it: its table x its flush multiplier.
            exps = self.expectations
            entries = [exps.purge_volume(i, tool) for i, f in enumerate(exps.print_filaments)
                       if _same_filament(old, f)]
            entries = [e for e in entries if e is not None]
            if entries:
                try:
                    index = self.topology.heads[head].extruder_index
                except Exception:
                    index = 0
                volume, words = max(entries), "print flush table"
                multiplier = exps.flush_multiplier(index)
        if volume is None:
            # openACE's own purge, scaled by openACE's multiplier (never the slicer's).
            found = purge_rule(old, new, self.config.min_flush_vol_mm3, minimum)
            volume = float(found["purge_mm3"])
            if found["case"] == "identical":
                words = "same filament"
            else:
                before = (old or {}).get("material") or "unknown"
                after = new["material"] or "unknown"
                words = "colour formula, %s" % ("same %s" % after if found["material_mm3"] == 0
                                                 else "%s to %s" % (before, after))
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
        return PurgePlan(mm3, t_high, t_new, words)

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
        text = "openace: head %s: purge %.0f mm3, %s" % (head, plan.mm3, plan.rule)
        logging.info("%s", text)
        self._say_console(text)
