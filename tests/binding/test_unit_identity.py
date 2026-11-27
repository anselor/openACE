from openace.binding.unit_identity import identity_from_tag, overlay_unit
from openace.interfaces.types import SpoolTag, SlotSnapshot, UnitSnapshot
from openace.model.loaded import FilamentIdentity


class Driver:
    unit_id = "ace0"
    def __init__(self, tag=None):
        self.tag = tag
    def snapshot(self):
        return UnitSnapshot("ace0", 3, 1, True,
                            [SlotSnapshot(0, True, False, "idle", None,
                                          firmware_identified=self.tag is not None, tag=self.tag)], None)
    def feed(self, *args):
        return "delegated"


def test_configured_identity_is_live_and_wins_over_device_tag():
    tag = SpoolTag("42", "Device PLA", "PLA", "#112233")
    configured = FilamentIdentity("PETG", "#AABBCC", 240, 70)
    identities = {"ace0:0": configured}
    unit = overlay_unit(Driver(tag), lambda: identities)
    assert unit.snapshot().slots[0].identity is configured
    replacement = FilamentIdentity("ASA", "#000000", 250, 100)
    identities = {"ace0:0": replacement}
    assert unit.snapshot().slots[0].identity is replacement
    assert unit.feed(0, 1, 1, "op") == "delegated"


def test_tag_only_slot_is_translated_without_inventing_temperatures():
    tag = SpoolTag("42", "Device PLA", "PLA", "#112233")
    identity = overlay_unit(Driver(tag), {}).snapshot().slots[0].identity
    assert identity == FilamentIdentity("PLA", "#112233", 0, 0, name="Device PLA",
                                        spool_id=42, source="rfid")
    assert identity_from_tag(None) is None
    assert overlay_unit(Driver(), {}).snapshot().slots[0].identity is None


def test_overlay_factory_is_idempotent_for_an_existing_overlay():
    unit = overlay_unit(Driver(), {})
    assert overlay_unit(unit, {}) is unit
