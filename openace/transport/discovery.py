"""USB discovery and the configured-binding resolution that refuses ambiguity.

The sysfs VID:PID walk is adapted from multiACE `multiace/klipper/extras/ace_protocol.py:_read_usb_ids`
(GPL-3.0), itself from DuckACE (utkabobr) / ACEResearch (printers-for-people). openACE changes:

  * the walk takes a filesystem root, so tests exercise the real code against a fixture tree;
  * multiACE derives a unit index from the SORT ORDER of discovered paths. openACE never does, in any
    circumstance: discovery order is not a fallback, not a tie-break and not a last resort. A unit is
    bound by the explicit `usb_serial:`/`usb_path:` value in `[openace_unit <id>]`, and a binding that
    matches two candidates or none is REFUSED.

**Three different things can be called "identity" here, and they are not interchangeable:**

  1. *Physical ACE identity* -- which actual machine this is. Only the firmware can answer that (ACE 2's
     `discover_device` UID), and whether that UID is stable per unit across re-plugs and firmware
     updates is UNVERIFIED; `assign_device_id` writing an id is not proof that the UID identifies the
     unit. The hardware step in the plan's task 5 is what settles it.
  2. *USB adapter identity* -- what a USB serial number actually names. On a unit reached through a
     modified cable or a USB-serial bridge, the serial number belongs to the BRIDGE. Swap the cable and
     the "same" unit has a new identity; move the cable to another ACE and a different unit inherits the
     old one. A `usb_serial:` binding is therefore only as good as the evidence that the serial belongs
     to the ACE itself, which is recorded per unit in the acceptance matrix.
  3. *Configured port location* -- `usb_path:`, the approved fallback for a unit that exposes no serial
     number at all. It binds a unit to a PLACE, not to a device: re-cabling to another port breaks it,
     and a different ACE plugged into that port satisfies it. That limitation is the reason it is a
     fallback, and it is reported in status rather than hidden.

This module reads the filesystem and nothing else: no serial port is opened here.
"""
import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

MAX_SYSFS_LEVELS = 8


class DiscoveryError(Exception):
    pass


class BindingNotFound(DiscoveryError):
    pass


class AmbiguousBinding(DiscoveryError):
    pass


@dataclass(frozen=True)
class PortCandidate:
    """One tty that matched a generation's VID:PID."""
    device: str                       # /dev/ttyACM0
    vid: str                          # lower-case hex, no 0x
    pid: str
    generation: str                   # Framing.NAME, e.g. "ace2"
    by_id: Optional[str] = None       # /dev/serial/by-id/... (carries the USB serial when exposed)
    by_path: Optional[str] = None     # /dev/serial/by-path/...
    serial_number: Optional[str] = None   # may belong to a USB-serial BRIDGE rather than to the ACE

    def describe(self) -> str:
        return "%s (%s:%s, %s)" % (self.device, self.vid, self.pid,
                                   self.by_id or self.by_path or "no stable link")


def read_usb_ids(tty_name: str, root: str = "/") -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """(vid, pid, serial) for a tty by walking sysfs ancestors, or (None, None, None).

    A CDC-ACM device (`ttyACM*`) carries idVendor one level above `/sys/class/tty/<n>/device`; a
    USB-serial adapter (`ttyUSB*`, CH340/FTDI/CP210x) two. The walk is bounded at MAX_SYSFS_LEVELS
    instead of assuming either shape.
    """
    # `/sys/class/tty/<n>/device` is a SYMLINK into the device tree; the ancestors that carry
    # idVendor/idProduct are its parents there, not in the class tree, so resolve it first.
    path = os.path.realpath(os.path.join(root, "sys/class/tty", tty_name, "device"))
    for _ in range(MAX_SYSFS_LEVELS):
        vid = _read_first_line(os.path.join(path, "idVendor"))
        pid = _read_first_line(os.path.join(path, "idProduct"))
        if vid and pid:
            return vid.lower(), pid.lower(), _read_first_line(os.path.join(path, "serial"))
        parent = os.path.dirname(path.rstrip("/"))
        if not parent or parent == path:
            break
        path = parent
    return None, None, None


def _read_first_line(path: str) -> Optional[str]:
    try:
        with open(path, "r") as handle:
            return handle.readline().strip() or None
    except (IOError, OSError):
        return None


def _link_map(root: str, kind: str) -> Dict[str, str]:
    """{resolved /dev/tty*: /dev/serial/<kind>/<name>} for every link under that directory."""
    out = {}  # type: Dict[str, str]
    directory = os.path.join(root, "dev/serial", kind)
    try:
        names = sorted(os.listdir(directory))
    except (IOError, OSError):
        return out
    for name in names:
        link = os.path.join(directory, name)
        try:
            target = os.path.realpath(link)
        except OSError:
            continue
        out.setdefault(target, "/dev/serial/%s/%s" % (kind, name))
    return out


def discover(framings: Sequence, root: str = "/") -> List[PortCandidate]:
    """Every tty whose VID:PID matches one of the given Framing classes' USB_IDS.

    `extra_usb_ids` on a Framing (a list of (vid, pid)) is honoured, so a unit behind an unusual
    USB-serial bridge can be admitted from configuration without a code change.
    """
    wanted = {}  # type: Dict[Tuple[str, str], str]
    for framing in framings:
        for vid, pid in tuple(framing.USB_IDS) + tuple(getattr(framing, "extra_usb_ids", ()) or ()):
            wanted[(vid.lower(), pid.lower())] = framing.NAME
    by_id = _link_map(root, "by-id")
    by_path = _link_map(root, "by-path")
    out = []  # type: List[PortCandidate]
    tty_root = os.path.join(root, "sys/class/tty")
    try:
        names = sorted(os.listdir(tty_root))
    except (IOError, OSError):
        return out
    for name in names:
        # A tty with no `device` link (a virtual console, a pty) has no USB ancestor, so
        # `read_usb_ids` would return (None, None, None) for it after a realpath and up to 16 failed
        # opens. One lexists skips it with the same result (REL-04 F4).
        if not os.path.lexists(os.path.join(tty_root, name, "device")):
            continue
        vid, pid, serial = read_usb_ids(name, root)
        if vid is None or (vid, pid) not in wanted:
            continue
        device = os.path.join(root, "dev", name) if root != "/" else "/dev/" + name
        device = os.path.normpath(device)
        link_id = by_id.get(device)
        out.append(PortCandidate(device, vid, pid, wanted[(vid, pid)], link_id,
                                 by_path.get(device),
                                 serial or (_serial_from_by_id(link_id) if link_id else None)))
    return out


def _inodes(directory: str, only_with_device: bool = False) -> Tuple[Tuple[str, int], ...]:
    try:
        names = sorted(os.listdir(directory))
    except (IOError, OSError):
        return ()
    out = []
    for name in names:
        path = os.path.join(directory, name)
        if only_with_device and not os.path.lexists(os.path.join(path, "device")):
            continue
        try:
            out.append((name, os.lstat(path).st_ino))
        except OSError:
            continue
    return tuple(out)


def inventory_fingerprint(root: str = "/") -> Tuple[Tuple[Tuple[str, int], ...], ...]:
    """What `discover()` reads, cheaply: changes whenever a walk could find something different.

    REL-04 F4. It covers every tty with a `device` link, as (name, inode of its sysfs class entry) -- a
    re-enumerated device, a quick re-plug into the same port included, gets a new sysfs node and so a
    new inode -- and every `/dev/serial/by-id` and `/dev/serial/by-path` entry with its inode. The udev
    links matter: a walk made after the kernel node appeared but before udev made the links records a
    candidate with no `by_path`, and a `usb_path:` unit matches only on `by_path`.

    Take it immediately BEFORE the walk it is stored with: a change during the walk then differs from
    the stored value, and the next check walks again."""
    return (_inodes(os.path.join(root, "sys/class/tty"), only_with_device=True),
            _inodes(os.path.join(root, "dev/serial", "by-id")),
            _inodes(os.path.join(root, "dev/serial", "by-path")))


def _serial_from_by_id(link: str) -> Optional[str]:
    """udev builds by-id names as <subsystem>-<vendor>_<model>_<serial>-if00[-port0]."""
    base = link.rsplit("/", 1)[-1]
    for suffix in ("-if00-port0", "-if00", "-port0"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    parts = base.split("_")
    return parts[-1] if len(parts) > 1 else None


def parse_binding(binding: str) -> Tuple[str, str]:
    """'usb_serial:5A2B' -> ('usb_serial', '5A2B'). The shape `Unit.binding` already guarantees."""
    kind, _, value = binding.partition(":")
    if kind not in ("usb_serial", "usb_path") or not value:
        raise DiscoveryError("unit binding %r must be usb_serial:<sn> or usb_path:<port>" % binding)
    return kind, value


def resolve_binding(unit_id: str, binding: str, candidates: Sequence[PortCandidate],
                    generation: Optional[str] = None) -> PortCandidate:
    """The one candidate a configured binding names, or a refusal.

    Fail closed (spec section 6, "Fail closed on identity"): no candidate and more than one candidate
    are both errors, and a `usb_serial:` binding is NEVER satisfied by a port that exposes no serial
    number. "It is the only ACE attached" is not an argument, and neither is discovery order: guessing
    here is how a spool gets fed into the wrong head after a USB re-enumeration.
    """
    kind, value = parse_binding(binding)
    pool = [c for c in candidates if generation is None or c.generation == generation]
    if kind == "usb_serial":
        matches = [c for c in pool if c.serial_number is not None and c.serial_number == value]
        wanted = "USB serial %r" % value
    else:
        matches = [c for c in pool if _path_matches(c, value)]
        wanted = "USB path %r" % value
    if not matches:
        seen = ", ".join(c.describe() for c in pool) or "no matching device is attached"
        raise BindingNotFound("unit %s: no attached device matches %s (%s)" % (unit_id, wanted, seen))
    if len(matches) > 1:
        raise AmbiguousBinding(
            "unit %s: %s matches %d attached devices (%s); openACE refuses an ambiguous binding rather "
            "than guessing -- bind the unit by its USB serial number"
            % (unit_id, wanted, len(matches), ", ".join(c.describe() for c in matches)))
    return matches[0]


def _path_matches(candidate: PortCandidate, value: str) -> bool:
    if candidate.by_path and candidate.by_path.rsplit("/", 1)[-1] == value:
        return True
    return candidate.by_path == value or candidate.device == value
