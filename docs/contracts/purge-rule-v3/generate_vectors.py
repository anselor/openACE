"""Generate docs/contracts/purge-rule-v3/vectors.json (schema v4 of the rule: Orca's colour heuristic,
materials compared by base type (PURGE-04), clear filament (COLOR-01): Orca's alpha 0 is RRGGBB00 and
flushes as white). purge-rule-v1 and purge-rule-v2 (schema v3) are kept unchanged as history.

A separate implementation of openace/domain/purge_rule.py, not an import of it, so the fixture checks the
code rather than repeating it.

Port of OrcaSlicer src/libslic3r/FlushVolCalc.cpp (FlushVolCalculator::calc_flush_vol /
calc_flush_vol_rgb, formula path only) and src/slic3r/Utils/ColorSpaceConvert.cpp RGB2HSV,
at OrcaSlicer commit 45a1499. Computed in IEEE double; Orca computes in float32."""
import json, math, struct, sys

MIN_FLUSH_VOL = 0        # ZR-Ultra target default (lead default)
MAX_FLUSH_VOL = 20000    # Orca g_max_flush_volume
MATERIAL_MM3 = 150       # openACE addition (lead default)
MIN_PRIME = 15           # openACE addition (lead default)

def rgb2hsv(r, g, b):
    cmax = max(r, g, b); cmin = min(r, g, b); d = cmax - cmin
    if abs(d) < 0.001: h = 0.0
    elif cmax == r: h = 60.0 * math.fmod((g - b) / d, 6.0)
    elif cmax == g: h = 60.0 * ((b - r) / d + 2)
    else: h = 60.0 * ((r - g) / d + 4)
    s = 0.0 if abs(cmax) < 0.001 else d / cmax
    return h, s, cmax

def delta_hs(h1, s1, v1, h2, s2, v2):
    a, b = math.radians(h1), math.radians(h2)
    dx = math.cos(a) * s1 * v1 - math.cos(b) * s2 * v2
    dy = math.sin(a) * s1 * v1 - math.sin(b) * s2 * v2
    return min(1.2, math.sqrt(dx * dx + dy * dy))

def lum(r, g, b): return r * 0.3 + g * 0.59 + b * 0.11

def flush_rgb(src, dst):
    """calc_flush_vol_rgb, formula path: returns (int volume, details)."""
    sr, sg, sb = (c / 255.0 for c in src); dr, dg, db = (c / 255.0 for c in dst)
    fh, fs, fv = rgb2hsv(sr, sg, sb); th, ts, tv = rgb2hsv(dr, dg, db)
    hs = delta_hs(fh, fs, fv, th, ts, tv)
    fl, tl = lum(sr, sg, sb), lum(dr, dg, db)
    if tl >= fl:
        lf = (tl - fl) ** 0.7 * 560.0
    else:
        lf = (fl - tl) * 80.0
        hs = min(0.67 * tv + 0.33 * fv, hs)
    hf = 230.0 * hs
    tri = math.sqrt(hf * hf + lf * lf - 2 * hf * lf * math.cos(math.radians(120.0)))
    vol = max(tri, 60.0)
    return int(round(vol, 4)), {"hs_flush": round(hf, 4), "lumi_flush": round(lf, 4), "raw": round(vol, 4)}

def calc_flush_vol(src, dst):
    v, det = flush_rgb(src, dst)
    return min(int(v + MIN_FLUSH_VOL), MAX_FLUSH_VOL), det

HEX = set("0123456789ABCDEF")

def canonical(h):
    """Wire colour -> 'RRGGBB' or 'RRGGBB00' (clear; any other alpha dropped), upper case; None if bad."""
    if not isinstance(h, str) or len(h) not in (6, 8): return None
    h = h.upper()
    if not set(h) <= HEX: return None
    return h if h[6:] == "00" else h[:6]

def rgb(c):
    """Orca calc_flush_vol: transparent (alpha 0) is treated as white."""
    if len(c) == 8: return (255, 255, 255)
    return tuple(int(c[i:i+2], 16) for i in (0, 2, 4))

def colours(f):
    """Canonical strings; None = unknown (absent, unparseable, or any bad additional colour)."""
    if f is None or f.get("color") is None: return None
    cs = [canonical(c) for c in [f["color"]] + list(f.get("additional_colors") or [])]
    return None if any(c is None for c in cs) else cs

def mat(f):
    """PURGE-04 base type: upper case, split on whitespace and '+', first word; empty/Unknown = None."""
    m = None if f is None else f.get("material")
    if not isinstance(m, str): return None
    words = m.upper().replace("+", " ").split()
    return None if not words or words[0] == "UNKNOWN" else words[0]

def rule(old, new):
    o, n = colours(old), colours(new)
    mo, mn = mat(old), mat(new)
    if o is not None and n is not None and mo is not None and mo == mn and sorted(o) == sorted(n):
        return {"case": "identical", "colour_mm3": 0, "material_mm3": 0, "purge_mm3": MIN_PRIME}
    oc = [rgb(c) for c in o] if o is not None else [(0, 0, 0)]          # unknown old: black
    nc = [rgb(c) for c in n] if n is not None else [(255, 255, 255)]    # unknown new: white
    best, det, pair = -1, None, None
    for a in oc:
        for b in nc:
            v, d = calc_flush_vol(a, b)
            if v > best: best, det, pair = v, d, (a, b)
    m = 0 if (mo is not None and mo == mn) else MATERIAL_MM3
    total = max(best + m, MIN_PRIME)
    return {"case": "formula", "old_colour_used": "%02X%02X%02X" % pair[0],
            "new_colour_used": "%02X%02X%02X" % pair[1], "formula": det,
            "colour_mm3": best, "material_mm3": m, "purge_mm3": total}

# float32 cross-check: how close is the pre-truncation value to an integer boundary?
def f32(x): return struct.unpack("f", struct.pack("f", x))[0]

def f(material, color, extra=None):
    d = {"material": material, "color": color}
    if extra is not None: d["additional_colors"] = extra
    return d

cases = [
 ("identical filament: minimum prime only", f("PLA","1A1A1A"), f("PLA","1A1A1A")),
 ("identical, material case and spaces ignored, lower-case hex", f(" pla ","1a1a1a"), f("PLA","1A1A1A")),
 ("same colour, different material: formula floor 60 + 150", f("PLA","FFFFFF"), f("PETG","FFFFFF")),
 ("nearly same colour: formula floor 60", f("PLA","808080"), f("PLA","818080")),
 ("black to white", f("PLA","000000"), f("PLA","FFFFFF")),
 ("white to black", f("PLA","FFFFFF"), f("PLA","000000")),
 ("red to blue", f("PLA","FF0000"), f("PLA","0000FF")),
 ("blue to yellow (hue distance capped at 1.2)", f("PLA","0000FF"), f("PLA","FFFF00")),
 ("yellow to blue (darker: hs capped by 0.67 V_new + 0.33 V_old)", f("PLA","FFFF00"), f("PLA","0000FF")),
 ("red to green", f("PLA","FF0000"), f("PLA","00FF00")),
 ("grey to white", f("PLA","808080"), f("PLA","FFFFFF")),
 ("orange to light grey", f("PETG","FF8000"), f("PETG","C0C0C0")),
 ("black to white, material change", f("PLA","000000"), f("PETG","FFFFFF")),
 ("old colour unknown: treated as black", f("PLA",None), f("PLA","FFFFFF")),
 ("old colour unparseable ('#' is not wire format): treated as black", f("PLA","#FFFFFF"), f("PLA","FFFFFF")),
 ("new colour unknown: treated as white", f("PLA","0000FF"), f("PLA",None)),
 ("new colour unparseable: treated as white", f("PLA","000000"), f("PLA","GGGGGG")),
 ("old material unknown", f(None,"FFFFFF"), f("PLA","FFFFFF")),
 ("new material unknown", f("PLA","FFFFFF"), f(None,"FFFFFF")),
 ("nothing known about old (mixed / unknown residue)", None, f("PLA","FFFFFF")),
 ("nothing known about old, new red", None, f("PLA","FF0000")),
 ("additional_colors [] counts as one colour: identical", f("PLA","1A1A1A",[]), f("PLA","1A1A1A")),
 ("unparseable additional colour makes the colour unknown", f("PLA","000000"), f("PLA","000000",["12345"])),
 ("multi-colour new: worst pair counts", f("PLA","000000"), f("PLA","000000",["FFFFFF"])),
 ("multi-colour old: worst pair counts", f("PLA","FFFFFF",["000000"]), f("PLA","FFFFFF")),
 ("multi-colour, same set in another order: identical", f("PLA","FF0000",["0000FF"]), f("PLA","0000FF",["FF0000"])),
 ("multi-colour both dark", f("PLA","000000",["101010"]), f("PLA","000000",["202020"])),
 # v2 (PURGE-04): materials compare by base type.
 ("base type: PLA Matte to PLA, same colour: identical", f("PLA Matte","000000"), f("PLA","000000")),
 ("base type: PLA+ to PLA Silk, black to white: no material term", f("PLA+","000000"), f("PLA Silk","FFFFFF")),
 ("base type: PLA to PETG still a material change", f("PLA","000000"), f("PETG","000000")),
 ("base type: PLA-S is not PLA", f("PLA-S","000000"), f("PLA","000000")),
 ("base type: PLA-CF is not PLA", f("PLA-CF","000000"), f("PLA","000000")),
 ("base type: Unknown is no material", f("Unknown","000000"), f("Unknown","000000")),
 # v4 (COLOR-01): clear filament, Orca's alpha 0, flushes as white; identical compares the colour strings.
 ("clear to clear: identical", f("PLA","FFFFFF00"), f("PLA","FFFFFF00")),
 ("clear, lower-case hex: identical", f("PLA","ffffff00"), f("PLA","FFFFFF00")),
 ("white to clear: not identical, white to white formula", f("PLA","FFFFFF"), f("PLA","FFFFFF00")),
 ("clear to white: not identical, white to white formula", f("PLA","FFFFFF00"), f("PLA","FFFFFF")),
 ("black to clear = black to white", f("PLA","000000"), f("PLA","FFFFFF00")),
 ("clear to black = white to black", f("PLA","FFFFFF00"), f("PLA","000000")),
 ("tinted clear (red, alpha 0) to black: flushed as white", f("PLA","FF000000"), f("PLA","000000")),
 ("black to tinted clear (green, alpha 0): flushed as white", f("PLA","000000"), f("PLA","00FF0000")),
 ("clear with a different material adds the material term", f("PETG","FFFFFF00"), f("PLA","FFFFFF00")),
 ("nothing known about old, new clear", None, f("PLA","FFFFFF00")),
 ("partial alpha is not clear: red 80 to red is identical", f("PLA","FF000080"), f("PLA","FF0000")),
]
out = []
for name, old, new in cases:
    e = rule(old, new)
    e["purge_mm"] = round(e["purge_mm3"] / 2.405, 2)
    out.append({"name": name, "old": old, "new": new, "expect": e})
    raw = e.get("formula", {}).get("raw")
    if raw is not None and 1e-9 < abs(raw - round(raw)) < 0.005:
        print("WARNING near integer boundary:", name, raw, file=sys.stderr)
doc = {
 "schema": "openace.purge-rule.v4",
 "source": "Port of OrcaSlicer src/libslic3r/FlushVolCalc.cpp FlushVolCalculator::calc_flush_vol / calc_flush_vol_rgb (formula path) and src/slic3r/Utils/ColorSpaceConvert.cpp RGB2HSV, OrcaSlicer commit 45a1499",
 "rule": {
  "hsv": "RGB2HSV on r,g,b/255: h in degrees (0 when max-min < 0.001; fmod keeps the sign), s = (max-min)/max (0 when max < 0.001), v = max",
  "hs_distance": "distance between (cos h * s * v, sin h * s * v) of old and new, capped at 1.2",
  "luminance": "0.3 R + 0.59 G + 0.11 B on r,g,b/255",
  "lumi_flush": "new >= old: (L_new - L_old)^0.7 * 560; else (L_old - L_new) * 80 and hs_distance = min(hs_distance, 0.67 V_new + 0.33 V_old)",
  "hs_flush": "230 * hs_distance",
  "combine": "sqrt(hs^2 + lumi^2 - 2 hs lumi cos 120 deg), floor 60, round to 4 decimal places then truncate to int, + min_flush_vol, truncate to int, clamp to max_flush_vol",
  "min_flush_vol_mm3": MIN_FLUSH_VOL, "max_flush_vol_mm3": MAX_FLUSH_VOL,
  "arithmetic": "IEEE double, with the raw value rounded to 4 decimals before truncation so that exact cases (white luminance 0.3+0.59+0.11 = 0.9999999999999999 in double, 1 in float32) give Orca's float32 result (black to white 560, not 559). Orca computes in float32; elsewhere the two can differ by 1 mm3 only within float32 error of an integer, and no vector is within 0.005 of one",
  "not_ported": "Orca first looks up measured tables (resources/flush/flush_data_*.txt) for colours near its palette, and multiplies by 1.3 for some dark-to-light cases only with a non-zero nozzle_flush_dataset; neither is ported. Alpha 0 = white is ported (clear); partial alpha is ignored, as in Orca.",
  "identical": "same known base material and the same set of known colours, compared as canonical strings (so white FFFFFF and clear FFFFFF00 differ): no formula, minimum prime only (as Orca's zero matrix diagonal)",
  "unknown_colour": "old unknown -> 000000, new unknown -> FFFFFF (worst luminance case); absent, unparseable, or any bad additional colour = unknown",
  "multi_colour": "the formula over every (old colour, new colour) pair; the largest counts; additional_colors absent or [] = one colour",
  "colour_format": "bare RRGGBB, either case, or RRGGBB00 for clear (Orca alpha 0 = transparent, flushed as white); any other alpha byte is dropped; '#' is not part of the wire format",
  "material_mm3": {"same": 0, "different_or_unknown": MATERIAL_MM3, "note": "openACE addition, not in Orca"},
  "material_compare": "base type: upper case, split on whitespace and '+', the first word ('PLA Matte', 'PLA+', 'PLA Silk' -> PLA; 'PLA-CF', 'PLA-S' stay distinct); empty or 'Unknown' is unknown (PURGE-04)",
  "minimum_prime_mm3": MIN_PRIME,
  "mm3_per_mm": 2.405,
  "purge_mm_round": {"places": 2, "mode": "half_even"},
  "old_null": "nothing known about the old filament (also WM+'s mixed / unknown residue)"},
 "vectors": out}
json.dump(doc, open(sys.argv[1], "w"), indent=2); open(sys.argv[1], "a").write("\n")
for v in out: print("%-70s %s" % (v["name"], v["expect"]["purge_mm3"]))
