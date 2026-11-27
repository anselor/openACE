"""Status normalisation, against the pinned upstream fixture and against malformed input (R10, R23)."""
from dataclasses import replace
import struct
import json
import os

import pytest

from openace.drivers.status import UNKNOWN, normalize_v1, normalize_v2
from openace.interfaces.types import EventKind
from openace.model.topology import Destination
from openace.protocol.v2 import Cmd, V2Framing, pb_uint32
from tests.drivers.test_ace2_driver import rig as driver_rig
from tests.protocol.test_v2 import response_frame

FIXTURE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "fixtures", "v1", "aceresearch_get_status.json")


def upstream_result():
    with open(FIXTURE) as handle:
        document = json.load(handle)
    assert document["provenance"]["commit"] == "d7145cf57ede717a8d92506ea8acc05371e99e26"
    return document["response"]["result"]


def test_the_pinned_v1_reply_carries_no_per_slot_motion_field():
    """The premise of the V1 normaliser, checked against the fixture rather than asserted in prose."""
    result = upstream_result()
    assert set(result["slots"][0]) == {"index", "status", "sku", "type", "color", "rfid"}
    assert "slot_status" not in result["slots"][0]
    assert result["status"] == "ready"


def test_v1_resolves_motion_from_the_unit_status():
    result = upstream_result()
    status = normalize_v1(result)
    assert status.busy is False
    assert all(slot.known_idle for slot in status.slots)          # the unit says it is ready
    assert all(slot.present for slot in status.slots)             # slot "ready" = filament present
    assert status.slot(0).motion_word == "unit:ready"

    busy = dict(result, status="busy")
    assert all(slot.motion == UNKNOWN for slot in normalize_v1(busy).slots)
    assert not any(slot.known_idle for slot in normalize_v1(busy).slots)

    silent = dict(result)
    silent.pop("status")
    assert normalize_v1(silent).busy is None
    assert all(slot.motion == UNKNOWN for slot in normalize_v1(silent).slots)


def test_v1_honours_a_slot_status_when_a_unit_does_report_one():
    result = dict(upstream_result())
    result["slots"] = [dict(result["slots"][0], slot_status="feeding")]
    status = normalize_v1(result)
    assert status.slot(0).moving and not status.slot(0).known_idle
    assert status.slot(1).motion == UNKNOWN                       # not described at all


def test_v2_reports_padded_and_unrecognised_slots_as_unknown():
    status = normalize_v2({"status": "ready",
                           "slots": [{"index": 0, "slot_status": "ready", "status": "ready", "filament_state": 2, "filament_word": "identified"},
                                     {"index": 1, "slot_status": "upgrading", "status": "empty", "filament_state": 0, "filament_word": "empty"},
                                     {"index": 2, "slot_status": "who knows", "status": "wat"}]})
    assert status.slot(0).known_idle and status.slot(0).present is True
    assert status.slot(1).motion == UNKNOWN and status.slot(1).present is False
    assert status.slot(2).motion == UNKNOWN and status.slot(2).present is None
    assert status.slot(3).motion == UNKNOWN and status.slot(3).motion_word == "absent"


@pytest.mark.parametrize("bad", [None, "", 5, [], {"slots": "nope"}, {"slots": [1, 2]},
                                 {"slots": [{"index": "x", "status": "ready"}]},
                                 {"status": 7, "slots": [{"index": 0, "slot_status": 9}]}])
@pytest.mark.parametrize("normalise", [normalize_v1, normalize_v2])
def test_malformed_input_becomes_unknown_and_never_raises(normalise, bad):
    """These run inside a reactor callback on a device's reply: an exception would unwind the transport."""
    status = normalise(bad)
    assert len(status.slots) == 4
    assert all(slot.motion == UNKNOWN for slot in status.slots)
    assert all(not slot.known_idle for slot in status.slots)




CASES = [(0, False, False, "empty"), (1, True, False, "unknown"),
         (2, True, True, "identified"), (3, True, False, "identifying"),
         (7, None, False, None), ("missing", False, False, "empty"),
         ("padded", None, False, None), ("wrong_wire", None, False, None),
         ("duplicate", None, False, None)]


def decoded(state):
    sub = pb_uint32(1, 0)
    if type(state) is int:
        sub += pb_uint32(2, state)
    elif state == "wrong_wire":
        sub += b'\x15' + struct.pack('<f', 1.0)
    elif state == "duplicate":
        sub += pb_uint32(2, 1) + pb_uint32(2, 0)
    payload = pb_uint32(3, 25) if state == "padded" else b'\x4a' + bytes([len(sub)]) + sub
    frame = response_frame(1, Cmd.GET_STATUS, payload)
    return V2Framing().decode(bytearray(frame))[0].result


def with_slot(rig, entry):
    original = rig['unit'].snapshot
    rig['unit'].snapshot = lambda: replace(original(), slots=[entry] + original().slots[1:])


@pytest.mark.parametrize('state,present,rfid,word', CASES)
def test_codec_to_snapshot_to_qualification_guard(driver_rig, rig, state, present, rfid, word):
    from openace.binding.unit_identity import overlay_unit
    result = decoded(state)
    raw = result['slots'][0]
    assert raw['filament_state'] == (state if type(state) is int else 0 if state == 'missing' else None)
    assert raw['filament_word'] == word
    assert raw['padded'] is (state == 'padded')
    assert raw['filament_defaulted'] is (state == 'missing')
    driver = driver_rig().driver
    driver._apply_status(result)
    assert driver.snapshot().slots[0].identity is None
    entry = overlay_unit(driver, rig['identities']).snapshot().slots[0]
    assert entry.present is present
    assert entry.firmware_identified is rfid
    assert entry.has_identity and entry.identity == rig['identities']['ace0:0']
    assert driver.slot_report()[0]['filament_state'] == raw['filament_state']
    with_slot(rig, entry)
    outcome = rig['coord'].qualify('begin', unit='ace0', slot=0)
    if present is True:
        assert outcome.ok, outcome.reason
    else:
        assert not outcome.ok
        assert ('is empty' if present is False else 'not available') in outcome.reason
        assert rig['coord'].current_trial() is None
        assert not rig['coord'].operation_manager.reservations.held_by('qualify#1')


@pytest.mark.parametrize('state,present,rfid,word', CASES)
def test_codec_to_recovery_confirm_guard(driver_rig, rig, state, present, rfid, word):
    driver = driver_rig().driver
    driver._apply_status(decoded(state))
    with_slot(rig, driver.snapshot().slots[0])
    rig['printer'].set_sensor('h0', True)
    outcome = rig['coord'].recover(head='h0', confirm=Destination('h0', 'ace0', 0))
    if present is True:
        assert outcome.ok, outcome.questions
    else:
        assert not outcome.ok
        assert ('is empty' if present is False else 'not available') in ' '.join(outcome.questions)


@pytest.mark.parametrize('bad', [True, False, 1.0, '1', [], {}, None])
def test_normalizer_never_promotes_malformed_numbers(bad):
    slot = normalize_v2({'slots': [{'index': 0, 'filament_state': bad,
                                    'status': 'ready', 'filament_word': 'identified'}]}).slot(0)
    assert slot.present is None and not slot.firmware_identified


def test_v1_unknown_word_does_not_gain_v2_meaning():
    assert normalize_v1({'slots': [{'index': 0, 'status': 'unknown'}]}).slot(0).present is None


def test_present_unknown_present_is_not_a_removal(driver_rig, rig):
    from openace.binding.unit_identity import overlay_unit
    r = driver_rig()
    identity = rig['identities']['ace0:0']
    unit = overlay_unit(r.driver, rig['identities'])
    for state in (1, 'padded', 7, 1):
        r.driver._apply_status(decoded(state))
        assert unit.snapshot().slots[0].identity is identity
    assert not r.kinds(EventKind.SLOT_INSERTED)   # cold presence is not an insertion
    assert not r.kinds(EventKind.SLOT_REMOVED)
    r.driver._apply_status(decoded(0))
    assert len(r.kinds(EventKind.SLOT_REMOVED)) == 1
    assert r.driver.snapshot().slots[0].present is False


def test_state_one_over_real_pty(driver_rig):
    r = driver_rig()
    r.device.insert(0, material='PLA+')
    r.device.set_filament_state(0, 1)
    assert r.open().ok
    entry = r.driver.snapshot().slots[0]
    assert entry.present is True and not entry.firmware_identified
    assert not entry.has_identity and entry.filament_word == 'unknown'


def test_rfid_does_not_supply_configured_material_or_temperature(driver_rig, rig):
    driver = driver_rig().driver
    driver._apply_status(decoded(2))
    entry = driver.snapshot().slots[0]
    assert entry.firmware_identified and not entry.has_identity and entry.identity is None
    with_slot(rig, entry)
    rig['identities'].pop('ace0:0')
    outcome = rig['coord'].qualify('begin', unit='ace0', slot=0)
    assert not outcome.ok and 'temperature' in outcome.reason
    assert rig['coord'].current_trial() is None


@pytest.mark.parametrize('state', [0, 7, 'missing'])
def test_destination_presence_refused_before_unloading(driver_rig, rig, state):
    assert rig['coord'].select_tool(1).ok
    loaded = rig['loaded'].get('h0')
    driver = driver_rig().driver
    driver._apply_status(decoded(state))
    with_slot(rig, driver.snapshot().slots[0])
    rig['printer'].unload_prep = lambda *args: pytest.fail('unloaded before presence guard')
    out = rig['coord'].select_tool(0)
    assert not out.ok and out.stage == 'preflight'
    assert rig['loaded'].get('h0') == loaded


def test_destination_presence_rechecked_after_unloading(rig):
    assert rig['coord'].select_tool(1).ok
    original = rig['unit'].retract
    def retract(*args):
        result = original(*args)
        rig['unit'].remove(0)
        return result
    rig['unit'].retract = retract
    rig['unit'].feed = lambda *args: pytest.fail('fed from missing destination')
    out = rig['coord'].select_tool(0)
    assert not out.ok and out.stage == 'feed' and 'is empty' in out.reason


def test_already_loaded_head_is_not_declared_empty_from_source_absence(rig):
    assert rig['coord'].select_tool(0).ok
    original = rig['unit'].snapshot
    rig['unit'].snapshot = lambda: replace(original(), slots=[
        replace(original().slots[0], present=False)] + original().slots[1:])
    rig['unit'].feed = lambda *args: pytest.fail('unnecessary reload')
    assert rig['coord'].select_tool(0).ok
    assert rig['loaded'].get('h0').state == 'loaded'


def test_omitted_empty_default_over_real_pty(driver_rig):
    r = driver_rig()
    r.device.set_filament_state(0, None)
    assert r.open().ok
    entry = r.driver.snapshot().slots[0]
    assert entry.present is False and entry.filament_state == 0
    assert entry.filament_word == 'empty' and not entry.firmware_identified
    assert r.driver._status.raw['slots'][0]['filament_defaulted'] is True
