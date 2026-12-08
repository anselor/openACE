"""Installation-geometry defaults, defined ONCE.

Phase 2 (2026-09-23). These numbers previously appeared three times each: as a `CoordinatorConfig`
field default, as an `OpenACEConfig` field default, and again as the fallback in `parse_config`. In
production the coordinator's copy is always overwritten field-by-field from the parsed config, so the
duplication caused no live bug -- but three literals that must agree, kept in step by hand, is exactly
the kind of thing that silently drifts and then only shows up on hardware.

This module is in `interfaces` because both the coordinator and the binding may import it without
either depending on the other.

Every value here was originally a literal in the coordinator, and none of them enters the learned-
clearance fingerprint: changing one does not invalidate a measured route.
"""

#: The hub merger's spring travel that a retreating filament must clear.
HUB_SPRING_MM = 30

#: Unknown-position recovery: each source's identifying withdrawal. Must exceed HUB_SPRING_MM.
PRECLEAR_MM = 50

#: The normal full rollback of a departing filament.
RETRACT_MM = 900

#: RB-25: a staged incoming filament is backed off this far from where it stalled at the hub; a slot
#: withdrawn behind the hub stops this far short of it.
HUB_MARGIN_MM = 50

#: RB-25: when an incoming filament is still blocked at the hub, the occupant is pulled back this much
#: further before each retry (a short learned hub distance correcting itself).
HUB_BACKOFF_STEP_MM = 25

#: RB-26: stalls of two slots of one head this close together (short of the head, or past the hub)
#: point at the tube they share after the hub.
SHARED_STALL_BAND_MM = 30

#: RB-25: a withdrawal to rest commands this share of the distance. The ACE's encoder and motor counts can
#: disagree either way (RB-34: reverse under-reads to ~0.92 and over-reads to ~1.3 measured, A4 2026-12-08);
#: a measured withdrawal runs until its reading reaches the target, so a share at or below the worst
#: under-read ends at or slightly short of rest, never past it, and an over-read ends it shorter still. It is
#: also the margin `f` on far-out ends after a reverse (RB-34 §2.5): it covers a combined error up to 1/f.
REST_WITHDRAW_FRACTION = 0.90

#: RB-25: the longest single ACE reverse command of a measured withdrawal; longer ones go in steps.
WITHDRAW_STEP_MM = 300

#: One extruder reverse step with rollback assist, bounded by the target's retract contract (1..40).
ASSISTED_REVERSE_STEP_MM = 25

#: The most a sensor-guided feed may command. Must exceed FEED_RETRY_MM.
FEED_TO_SENSOR_MM = 1200

#: How far a feed retry advances before checking again.
FEED_RETRY_MM = 200

#: The travel budget for an adaptive swap.
ADAPTIVE_TRAVEL_MM = 6000

#: Speed of the first leg of a load over a remembered route, mm/s. 0 disables the fast leg.
FAST_LOAD_SPEED = 100

#: The fraction of a remembered arrival distance that fast leg covers.
FAST_LOAD_FRACTION = 0.85

#: How close a heater must be to its target before openACE treats it as ready, in degrees.
TEMP_TOLERANCE = 10

#: Default bounded extruder step used during inlet-to-nip capture.
CAPTURE_STEP_DEFAULT_MM = 5
