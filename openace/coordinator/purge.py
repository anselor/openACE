"""PURGE-02: the one purge resolver (§B), its temperatures (§C) and the measured push (§A).

Printer-neutral: the printer's own numbers (the minimum prime, `min_flush_vol`, its heater limit, the
measured `sensor_to_nozzle_mm`) arrive through the configuration and the printer's capabilities.
"""
import logging
import math
from dataclasses import dataclass
from typing import Optional

from ..domain.purge_rule import is_clear, material_base, normalise_colour, purge_rule


@dataclass(frozen=True)
class PurgePlan:
    mm3: float          # the whole computed purge, at `t_high`
    t_high: float       # capture, push and purge run here
    t_new: float        # the new filament's own temperature; a step-down when below `t_high`
    rule: str           # what decided the volume, for the load log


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

    def resolve_purge(self, head: str, identity, in_print: bool, tool=None, t_new: float = 0.0) -> PurgePlan:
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
                before = (old or {}).get("material") or "unknown"
                after = new["material"] or "unknown"
                clear = is_clear((old or {}).get("color")) or is_clear(new["color"])
                words = "colour formula, %s%s" % ("clear, " if clear else "",
                                                   "same %s" % after if found["material_mm3"] == 0
                                                   else "%s to %s" % (before, after))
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
        return PurgePlan(mm3, t_high, t_new, words)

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
        text = "openace: head %s: purge %.0f mm3, %s" % (head, plan.mm3, plan.rule)
        logging.info("%s", text)
        self._say_console(text)
