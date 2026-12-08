"""RB-34: one move's two ACE counts, combined into the unit contract's travel (pure; no I/O).

The ACE reports a filament-encoder count (signed, + toward the head) and a motor count (length, a magnitude,
with a step count as its cross-check). They can disagree in either direction: reverse under-reads to about
0.92 and over-reads to about 1.3 have been measured (A4, 2026-12-08), and forward readings from one start
have varied by about 150 mm. Neither is "the" travel, so the observation carries both:

  * `travel_mm`: signed in the move's direction, its magnitude the SMALLER usable count (`lo`), the credit
    for progress, hub clearance and far-out ends;
  * `high_mm`: the LARGER usable count (`hi`), for near-rest ends and eject bounds only.

A finite count past the torn-read limit (`2 x requested + 50`) is unusable and is reported, never credited.
An unusable decoder leaves `lo` = 0 (the motor is unsigned and blind to slip, so it never stands in for the
filament) and the motor only in `hi`. On a move the ACE reported done (MOTION_DONE), `hi` is at least the
commanded length, which covers a joint restart of both counters. Assist slices and capture moves are
decoder-only (the extruder or a buffer can move filament the motor did not): `lo = hi = |decoder|`.
"""
import math

STEPS_PER_MM = 12.34855
MOTOR_STEPS_TOLERANCE_MM = 2.0
MOTOR_STEPS_TOLERANCE_SHARE = 0.05


def _finite(value):
    return (not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value))


def torn_limit(requested):
    """The per-count torn-read limit: a garbage detector, never a travel band."""
    return float(requested) * 2 + 50


def combine_counts(decoder, motor_length=None, motor_steps=None, requested=None, done=False, decoder_only=False):
    """Plain dict: travel_mm, high_mm, decoder_mm, motor_mm, unusable_counts, motor_counts_disagree, usable.

    `usable` is False only when no count can be credited at all (the observation is then rejected).
    `decoder` is signed; `motor_length` and `motor_steps` are magnitudes (None when the unit has no motor
    count). `requested` None (an assist slice) skips the torn limit and is decoder-only."""
    unusable = []
    limit = torn_limit(requested) if _finite(requested) else None
    dec = float(decoder) if _finite(decoder) else None
    if dec is not None and limit is not None and abs(dec) > limit:
        unusable.append("decoder")
        dec = None
    motor = None
    disagree = False
    length = float(motor_length) if _finite(motor_length) else None
    steps = float(motor_steps) / STEPS_PER_MM if _finite(motor_steps) else None
    if length is not None and limit is not None and abs(length) > limit:
        unusable.append("motor_length")
        length = None
    if steps is not None and limit is not None and abs(steps) > limit + 6 / STEPS_PER_MM:
        unusable.append("motor_steps")
        steps = None
    if length is not None and steps is not None:
        gap = abs(abs(length) - abs(steps))
        if gap > max(MOTOR_STEPS_TOLERANCE_MM, MOTOR_STEPS_TOLERANCE_SHARE * max(abs(length), abs(steps))):
            disagree = True
            motor = max(abs(length), abs(steps))      # the motor only raises hi and caps lo: the larger is safe
        else:
            motor = abs(length)
    elif length is not None:
        motor = abs(length)
    elif steps is not None:
        motor = abs(steps)
    if decoder_only or requested is None:
        if dec is None:
            return dict(travel_mm=None, high_mm=None, decoder_mm=None, motor_mm=motor,
                        unusable_counts=unusable, motor_counts_disagree=disagree, usable=False)
        return dict(travel_mm=dec, high_mm=abs(dec), decoder_mm=dec, motor_mm=motor,
                    unusable_counts=unusable, motor_counts_disagree=disagree, usable=True)
    if dec is None and motor is None:
        return dict(travel_mm=None, high_mm=None, decoder_mm=None, motor_mm=None,
                    unusable_counts=unusable, motor_counts_disagree=disagree, usable=False)
    if dec is None:
        lo, hi = 0.0, motor
    elif motor is None:
        lo = hi = abs(dec)
    else:
        lo, hi = min(abs(dec), motor), max(abs(dec), motor)
    if done and _finite(requested):
        hi = max(hi, abs(float(requested)))
    # The sign is the decoder's own (the core and the driver judge direction from it); a torn decoder is 0.
    travel = 0.0 if dec is None else math.copysign(lo, dec)
    return dict(travel_mm=travel, high_mm=hi, decoder_mm=dec, motor_mm=motor,
                unusable_counts=unusable, motor_counts_disagree=disagree, usable=True)
