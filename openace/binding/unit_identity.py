"""The single boundary between device tag evidence and application filament identity."""
from dataclasses import replace
from typing import Optional

from ..domain.identity import FilamentIdentity
from ..interfaces.types import SpoolTag


def identity_from_tag(tag: Optional[SpoolTag]) -> Optional[FilamentIdentity]:
    """Translate only fields the device supplied; never invent temperatures or provenance."""
    # The current ACE status exposes an "identified" bit and descriptive fields, but no stable tag id.
    # Treating those fields alone as an application identity would silently create inventory on every
    # boot and change the pre-step-1 public status. A tag becomes identity evidence only when the unit
    # supplies the stable id that lets it be correlated across samples.
    if tag is None or not tag.tag_id:
        return None
    return FilamentIdentity(material=tag.material, color=tag.color, name=tag.sku,
                            spool_id=int(tag.tag_id) if tag.tag_id.isdigit() else None,
                            source="rfid")


class IdentityOverlayUnit:
    """FilamentUnit view with configured identity overlaid on raw device snapshots."""
    def __init__(self, driver, identities):
        self.driver = driver
        self.identities = identities
        self.unit_id = driver.unit_id

    def __getattr__(self, name):
        return getattr(self.driver, name)

    def snapshot(self):
        """The driver's snapshot with identities overlaid. REL-04 F1: reused while the driver hands back
        the same snapshot object and this unit's configured identities are the same (compared with
        `==`, so an identity written into the mapping in place is seen as well as a replaced mapping)."""
        snap = self.driver.snapshot()
        identities = self.identities() if callable(self.identities) else self.identities
        configured = tuple(identities.get("%s:%d" % (self.unit_id, slot.index)) for slot in snap.slots)
        cached = self.__dict__.get("_cache")
        if cached is not None and cached[0] is snap and cached[1] == configured:
            return cached[2]
        slots = []
        for slot, mine in zip(snap.slots, configured):
            identity = mine if mine is not None else identity_from_tag(slot.tag)
            slots.append(replace(slot, identity=identity, has_identity=identity is not None))
        result = replace(snap, slots=tuple(slots))
        self.__dict__["_cache"] = (snap, configured, result)
        return result


def overlay_unit(driver, identities):
    """The only factory for a unit handed to the coordinator or identity publication."""
    if isinstance(driver, IdentityOverlayUnit):
        return driver
    return IdentityOverlayUnit(driver, identities)
