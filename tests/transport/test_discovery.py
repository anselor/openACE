"""Discovery and binding resolution against a fixture filesystem tree.

The tree is shaped like a real Linux /sys and /dev, so the production sysfs walk runs unchanged; only
its root differs.
"""
import os

import pytest

from openace.protocol.v1 import V1Framing
from openace.protocol.v2 import V2Framing
from openace.transport.discovery import (AmbiguousBinding, BindingNotFound, PortCandidate, discover,
                                         read_usb_ids, resolve_binding)


def add_tty(root, name, vid, pid, serial=None, levels=1, by_id=None, by_path=None):
    """Build a realistic sysfs shape: a device tree under /sys/devices plus the class symlink.

    `levels=1` is the CDC-ACM case (`/sys/class/tty/ttyACM0/device` IS the USB device directory);
    `levels=2` is a USB-serial bridge, where `device` is the interface and the ids live one above it.
    """
    usb_dir = os.path.join(root, "sys/devices/usb1", name + "-dev")
    ids_at = usb_dir
    target = usb_dir
    if levels > 1:
        target = os.path.join(usb_dir, name + "-if0")
        os.makedirs(target)
    os.makedirs(ids_at, exist_ok=True)
    class_dir = os.path.join(root, "sys/class/tty", name)
    os.makedirs(class_dir)
    os.symlink(target, os.path.join(class_dir, "device"))
    with open(os.path.join(ids_at, "idVendor"), "w") as handle:
        handle.write(vid + "\n")
    with open(os.path.join(ids_at, "idProduct"), "w") as handle:
        handle.write(pid + "\n")
    if serial:
        with open(os.path.join(ids_at, "serial"), "w") as handle:
            handle.write(serial + "\n")
    os.makedirs(os.path.join(root, "dev"), exist_ok=True)
    with open(os.path.join(root, "dev", name), "w") as handle:
        handle.write("")
    for kind, link in (("by-id", by_id), ("by-path", by_path)):
        if not link:
            continue
        directory = os.path.join(root, "dev/serial", kind)
        os.makedirs(directory, exist_ok=True)
        os.symlink(os.path.join("..", "..", name), os.path.join(directory, link))


def test_the_sysfs_walk_finds_ids_one_and_two_levels_up(tmp_path):
    root = str(tmp_path)
    add_tty(root, "ttyACM0", "1a86", "55d3", levels=1)       # CDC-ACM shape
    add_tty(root, "ttyUSB0", "28e9", "018a", levels=2)       # USB-serial bridge shape
    assert read_usb_ids("ttyACM0", root)[:2] == ("1a86", "55d3")
    assert read_usb_ids("ttyUSB0", root)[:2] == ("28e9", "018a")
    assert read_usb_ids("ttyS0", root) == (None, None, None)


def test_discover_tags_each_port_with_its_generation(tmp_path):
    root = str(tmp_path)
    add_tty(root, "ttyACM0", "1a86", "55d3", serial="ACE2SERIAL1",
            by_id="usb-AnyCubic_ACE_2_ACE2SERIAL1-if00", by_path="pci-0000:00:14.0-usb-0:3:1.0")
    add_tty(root, "ttyUSB0", "28e9", "018a", levels=2, by_path="pci-0000:00:14.0-usb-0:4:1.0")
    add_tty(root, "ttyS0", "8086", "0001")                   # not an ACE: ignored
    found = {c.device.rsplit("/", 1)[-1]: c for c in discover([V1Framing, V2Framing], root)}
    assert set(found) == {"ttyACM0", "ttyUSB0"}
    assert found["ttyACM0"].generation == "ace2"
    assert found["ttyACM0"].serial_number == "ACE2SERIAL1"
    assert found["ttyACM0"].by_id.endswith("usb-AnyCubic_ACE_2_ACE2SERIAL1-if00")
    assert found["ttyUSB0"].generation == "ace"
    assert found["ttyUSB0"].serial_number is None            # no serial file, no by-id link


def test_a_usb_serial_binding_matches_exactly_one_device(tmp_path):
    root = str(tmp_path)
    add_tty(root, "ttyACM0", "1a86", "55d3", serial="AAA")
    add_tty(root, "ttyACM1", "1a86", "55d3", serial="BBB")
    candidates = discover([V2Framing], root)
    assert resolve_binding("ace0", "usb_serial:BBB", candidates).serial_number == "BBB"
    with pytest.raises(BindingNotFound):
        resolve_binding("ace0", "usb_serial:CCC", candidates)


def test_a_serial_binding_is_never_satisfied_by_a_port_with_no_serial(tmp_path):
    """Falling back to 'the only device attached' is exactly the guess `design.md:44` forbids."""
    root = str(tmp_path)
    add_tty(root, "ttyACM0", "1a86", "55d3")                 # no serial exposed
    with pytest.raises(BindingNotFound) as excinfo:
        resolve_binding("ace0", "usb_serial:AAA", discover([V2Framing], root))
    assert "ace0" in str(excinfo.value)


def test_two_devices_on_one_path_pattern_are_refused_not_guessed():
    same = [PortCandidate("/dev/ttyACM0", "1a86", "55d3", "ace2", by_path="/dev/serial/by-path/p"),
            PortCandidate("/dev/ttyACM1", "1a86", "55d3", "ace2", by_path="/dev/serial/by-path/p")]
    with pytest.raises(AmbiguousBinding) as excinfo:
        resolve_binding("ace0", "usb_path:p", same)
    assert "refuses an ambiguous binding" in str(excinfo.value)


def test_a_binding_only_matches_its_own_generation(tmp_path):
    root = str(tmp_path)
    add_tty(root, "ttyACM0", "1a86", "55d3", serial="AAA")
    candidates = discover([V1Framing, V2Framing], root)
    assert resolve_binding("ace0", "usb_serial:AAA", candidates, generation="ace2") is not None
    with pytest.raises(BindingNotFound):
        resolve_binding("ace0", "usb_serial:AAA", candidates, generation="ace")


def test_the_only_attached_device_still_does_not_satisfy_a_different_binding(tmp_path):
    """Discovery order is never a fallback -- not even when there is exactly one candidate."""
    root = str(tmp_path)
    add_tty(root, "ttyACM0", "1a86", "55d3", serial="AAA", by_path="pci-0000:00:14.0-usb-0:3:1.0")
    candidates = discover([V2Framing], root)
    assert len(candidates) == 1
    with pytest.raises(BindingNotFound):
        resolve_binding("ace0", "usb_serial:BBB", candidates)
    with pytest.raises(BindingNotFound):
        resolve_binding("ace0", "usb_path:pci-0000:00:14.0-usb-0:9:1.0", candidates)


def test_a_path_binding_is_the_approved_fallback_for_a_unit_with_no_serial(tmp_path):
    """It binds a PLACE, not a device: that is its documented limitation, not a bug."""
    root = str(tmp_path)
    add_tty(root, "ttyACM0", "1a86", "55d3", by_path="pci-0000:00:14.0-usb-0:3:1.0")
    candidates = discover([V2Framing], root)
    assert candidates[0].serial_number is None
    bound = resolve_binding("ace0", "usb_path:pci-0000:00:14.0-usb-0:3:1.0", candidates)
    assert bound.device.endswith("ttyACM0")


# ----------------------------------------------------------------------------- REL-04 F4

def add_virtual_tty(root, name):
    """A virtual console or pty: a class entry with no `device` link."""
    os.makedirs(os.path.join(root, "sys/class/tty", name))


def _reference_discover(framings, root):
    """`discover()` as it was before REL-04: every tty walked, no `device` check."""
    import openace.transport.discovery as d
    original = os.path.lexists
    try:
        d.os.path.lexists = lambda path: True
        return d.discover(framings, root)
    finally:
        d.os.path.lexists = original


def test_virtual_ttys_are_skipped_with_the_same_candidates_as_before(tmp_path, monkeypatch):
    import openace.transport.discovery as d
    root = str(tmp_path)
    add_tty(root, "ttyACM0", "1a86", "55d3", serial="A", by_path="p-3")
    add_tty(root, "ttyUSB0", "28e9", "018a", levels=2)
    for n in range(20):
        add_virtual_tty(root, "tty%d" % n)
    walked = []
    real = d.read_usb_ids
    monkeypatch.setattr(d, "read_usb_ids", lambda name, r: (walked.append(name), real(name, r))[1])
    found = discover([V1Framing, V2Framing], root)
    assert sorted(walked) == ["ttyACM0", "ttyUSB0"]                       # no virtual tty is walked
    monkeypatch.setattr(d, "read_usb_ids", real)
    assert found == _reference_discover([V1Framing, V2Framing], root)


def test_the_inventory_fingerprint_moves_on_a_replug_and_on_udev_links_and_not_otherwise(tmp_path):
    import shutil
    from openace.transport.discovery import inventory_fingerprint
    root = str(tmp_path)
    add_tty(root, "ttyACM0", "1a86", "55d3", serial="A")
    add_virtual_tty(root, "tty1")
    first = inventory_fingerprint(root)
    assert inventory_fingerprint(root) == first                           # nothing changed
    add_virtual_tty(root, "tty2")                                         # a virtual tty: not inventory
    assert inventory_fingerprint(root) == first
    # A quick re-plug into the same port: the kernel makes a new class node (new inode).
    class_dir = os.path.join(root, "sys/class/tty", "ttyACM0")
    os.rename(class_dir, class_dir + ".old")
    os.makedirs(class_dir)
    os.symlink(os.path.join(root, "sys/devices/usb1/ttyACM0-dev"), os.path.join(class_dir, "device"))
    shutil.rmtree(class_dir + ".old")
    replugged = inventory_fingerprint(root)
    assert replugged != first and [n for n, _ in replugged[0]] == ["ttyACM0"]
    by_path = os.path.join(root, "dev/serial/by-path")
    os.makedirs(by_path)
    os.symlink("../../ttyACM0", os.path.join(by_path, "p-3"))             # udev makes the by-path link
    linked = inventory_fingerprint(root)
    assert linked != replugged
    by_id = os.path.join(root, "dev/serial/by-id")
    os.makedirs(by_id)
    os.symlink("../../ttyACM0", os.path.join(by_id, "usb-ACE_A-if00"))     # and the by-id link
    both = inventory_fingerprint(root)
    assert both != linked
    os.remove(os.path.join(by_path, "p-3"))                               # a link disappears
    assert inventory_fingerprint(root) != both
    assert inventory_fingerprint(root) == inventory_fingerprint(root)
