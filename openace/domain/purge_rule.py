"""PURGE-02 §D: the colour/material purge rule and the one colour normalisation point.

The colour part is a port of OrcaSlicer src/libslic3r/FlushVolCalc.cpp
(FlushVolCalculator::calc_flush_vol / calc_flush_vol_rgb, formula path only) with RGB2HSV from
src/slic3r/Utils/ColorSpaceConvert.cpp, at OrcaSlicer commit 45a1499. Orca's measured lookup tables
and its x1.3 dataset factor are not ported.

COLOR-01: Orca's alpha 0 (transparent) is ported. A clear colour is the bare `RRGGBB00` and flushes as
white, as in Orca's calc_flush_vol; any other alpha byte is dropped.

The material term is openACE's own. The fixture is docs/contracts/purge-rule-v3/vectors.json (schema
v4). Printer-neutral: the printer's own numbers (`min_flush_vol`, the minimum prime) are arguments.
"""
import math
import re

MAX_FLUSH_VOL = 20000        # Orca g_max_flush_volume
MATERIAL_MM3 = 150           # openACE addition: material differs, or either is unknown
_HEX = re.compile(r"^[0-9A-F]{6}(?:[0-9A-F]{2})?$")


CLEAR_ALPHA = "00"           # Orca: alpha 0 = transparent


def _canonical(text):
    """Bare upper-case hex: `RRGGBB`, or `RRGGBB00` for clear (any other alpha byte is dropped), else
    None."""
    text = text.upper()
    if not _HEX.match(text):
        return None
    return text if text[6:] == CLEAR_ALPHA else text[:6]


def normalise_colour(value):
    """Every colour that reaches the rule passes here once: strip '#', upper-case, bare RRGGBB, or
    RRGGBB00 for clear filament (Orca's alpha 0; any other alpha byte is dropped), else None (unknown)."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.startswith("#"):
        text = text[1:]
    return _canonical(text)


def is_clear(value):
    """True when `value` is a clear (transparent) colour; False for opaque and unknown alike."""
    colour = normalise_colour(value)
    return colour is not None and len(colour) == 8


def status_colour(value):
    """A colour as status shows it ("#RRGGBB", never the clear byte), or None."""
    colour = normalise_colour(value)
    return "#" + colour[:6] if colour is not None else None


def opaque_part(value):
    """`value` without a clear byte ("#FFFFFF00" -> "#FFFFFF"); any other value unchanged, so a status
    field keeps its "" or "#RRGGBB" exactly as before."""
    if is_clear(value):
        return value.strip()[:-2]
    return value


def colour_text(value):
    """A colour as a person reads it in a reply: "clear" for clear filament, else the value itself."""
    return "clear" if is_clear(value) else value


def _rgb2hsv(r, g, b):
    cmax, cmin = max(r, g, b), min(r, g, b)
    d = cmax - cmin
    if abs(d) < 0.001:
        h = 0.0
    elif cmax == r:
        h = 60.0 * math.fmod((g - b) / d, 6.0)
    elif cmax == g:
        h = 60.0 * ((b - r) / d + 2)
    else:
        h = 60.0 * ((r - g) / d + 4)
    s = 0.0 if abs(cmax) < 0.001 else d / cmax
    return h, s, cmax


def _flush_rgb(src, dst):
    """calc_flush_vol_rgb, formula path: the whole mm^3 (before min_flush_vol)."""
    sr, sg, sb = (c / 255.0 for c in src)
    dr, dg, db = (c / 255.0 for c in dst)
    fh, fs, fv = _rgb2hsv(sr, sg, sb)
    th, ts, tv = _rgb2hsv(dr, dg, db)
    a, b = math.radians(fh), math.radians(th)
    dx = math.cos(a) * fs * fv - math.cos(b) * ts * tv
    dy = math.sin(a) * fs * fv - math.sin(b) * ts * tv
    hs = min(1.2, math.sqrt(dx * dx + dy * dy))
    fl = sr * 0.3 + sg * 0.59 + sb * 0.11
    tl = dr * 0.3 + dg * 0.59 + db * 0.11
    if tl >= fl:
        lf = (tl - fl) ** 0.7 * 560.0
    else:
        lf = (fl - tl) * 80.0
        hs = min(0.67 * tv + 0.33 * fv, hs)
    hf = 230.0 * hs
    tri = math.sqrt(hf * hf + lf * lf - 2 * hf * lf * math.cos(math.radians(120.0)))
    # Rounded to 4 places before truncation so double matches Orca's float32 on exact cases.
    return int(round(max(tri, 60.0), 4))


def _wire(colour):
    """A rule input in the wire format (bare RRGGBB or RRGGBB00, either case; '#' is not part of it)
    as its canonical string, else None."""
    if not isinstance(colour, str) or len(colour) not in (6, 8):
        return None
    return _canonical(colour)


def _rgb(colour):
    """A canonical colour as RGB; clear flushes as white (Orca calc_flush_vol)."""
    if len(colour) == 8:
        return (255, 255, 255)
    return tuple(int(colour[i:i + 2], 16) for i in (0, 2, 4))


def _colours(filament):
    """Every colour of `filament` as canonical strings, or None when any is unknown."""
    if filament is None or filament.get("color") is None:
        return None
    found = [_wire(c) for c in [filament["color"]] + list(filament.get("additional_colors") or [])]
    return None if any(c is None for c in found) else found


def material_base(material):
    """PURGE-04: the material's base type, for purge comparisons only: upper case, split on whitespace
    and '+', the first word ("PLA Matte", "PLA+", "PLA Silk" -> "PLA"; "PLA-CF" stays "PLA-CF").
    None when empty or "Unknown". Recorded and displayed materials are never changed."""
    if not isinstance(material, str):
        return None
    words = material.upper().replace("+", " ").split()
    if not words or words[0] == "UNKNOWN":
        return None
    return words[0]


def _material(filament):
    return None if filament is None else material_base(filament.get("material"))


def purge_rule(old, new, min_flush_vol=0, minimum_prime=15):
    """The purge in mm^3 from `old` (the filament last through the nozzle, None = nothing known) to
    `new`. Each is {"material", "color" (bare RRGGBB, or RRGGBB00 for clear), "additional_colors"}.
    Returns the fixture's `expect` shape (without `purge_mm`). `identical` compares the canonical
    strings, so white and clear are different filaments although both flush as white."""
    o, n = _colours(old), _colours(new)
    mo, mn = _material(old), _material(new)
    if o is not None and n is not None and mo is not None and mo == mn and sorted(o) == sorted(n):
        return {"case": "identical", "colour_mm3": 0, "material_mm3": 0, "purge_mm3": minimum_prime}
    olds = [_rgb(c) for c in o] if o is not None else [(0, 0, 0)]              # unknown old: black
    news = [_rgb(c) for c in n] if n is not None else [(255, 255, 255)]        # unknown new: white
    best, pair = -1, None
    for a in olds:
        for b in news:
            v = min(int(_flush_rgb(a, b) + min_flush_vol), MAX_FLUSH_VOL)
            if v > best:
                best, pair = v, (a, b)
    material = 0 if (mo is not None and mo == mn) else MATERIAL_MM3
    return {"case": "formula", "old_colour_used": "%02X%02X%02X" % pair[0],
            "new_colour_used": "%02X%02X%02X" % pair[1], "colour_mm3": best,
            "material_mm3": material, "purge_mm3": max(best + material, minimum_prime)}
