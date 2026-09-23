"""Decide whether openACE owns T<n> (spec section 2 'Ownership of T<n>'), and which commands it registers.

Two independent decisions live here, and conflating them was a real bug:

  * `decide_ownership` answers "does openACE take over T<n>?". It inspects every command name openACE
    would replace or register before any registration changes, and refuses if any of them is held by a
    handler that is neither the recognised vendor tool macro nor openACE's own. Forced mode still
    preserves the vendor handlers and still refuses on a private-name collision.
  * `decide_command_registration` answers "which of these command names may openACE register?", one name
    at a time. Declining to own T<n> must not make openACE register an interop command somebody else
    already owns, and declining that command must not stop openACE loading.
"""
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

VENDOR_PREFIX = "_OPENACE_VENDOR_T"

# Origins a caller reports for an already-registered command name.
ORIGIN_VENDOR = "vendor_macro"   # a gcode_macro object of that name exists (the vendor's T<h>)
ORIGIN_OPENACE = "openace"       # registered by a previous openACE session in this klippy process
ORIGIN_OTHER = "other"           # anything else: another extra, another add-on, an unknown macro


@dataclass
class VendorMacro:
    name: str
    source: str


@dataclass
class Ownership:
    own: bool
    reason: str
    vendor_handlers: Dict[int, str] = field(default_factory=dict)
    conflicts: List[str] = field(default_factory=list)


@dataclass
class VendorContract:
    """How a printer target's own tool commands are recognised and preserved: DATA the adapter supplies,
    so the general ownership rules know no printer by name.

    `signature_needles`: the physical tool commands T0..T<heads-1> are gcode_macros whose body contains
    one of these strings (empty when the tool commands are native handlers instead).
    `tool_commands_are_native`: T0..T<heads-1> are registered commands with NO gcode_macro section; the
    printer is then recognised from the command registry: every `registry_marker` registered and at
    least one command starting with `macro_prefix`.
    `alias_body`: the whole normalised body of a vendor alias macro above the head count, as a regex
    whose group 1 is the tool index it must switch to; `alias_description` names that form (with one
    %d) in the refusal for anything else at those names.
    `takeover_block`: why AUTOMATIC takeover is refused even on a recognised printer (an explicit
    own_tool_commands: true still wins), or None.
    A contract with neither needles nor a native fingerprint recognises nothing.
    """
    label: str
    signature_needles: tuple = ()
    tool_commands_are_native: bool = False
    registry_markers: tuple = ()
    macro_prefix: Optional[str] = None
    alias_body: Optional["re.Pattern"] = None
    alias_description: Optional[str] = None
    takeover_block: Optional[str] = None


def normalise_macro_body(source):
    """The macro body with comments and blank lines removed, for whole-body comparison.

    Klipper G-code treats `;` and `#` as comment introducers, so both a full-line comment and a trailing
    one are dropped; what remains is the commands the macro actually runs.
    """
    lines = []
    for raw in (source or "").splitlines():
        line = re.split(r"[;#]", raw, maxsplit=1)[0].strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def recognize_vendor(contract: VendorContract, macros: Dict[str, VendorMacro], head_count: int,
                     registered: Mapping[str, str] = None) -> Tuple[bool, str]:
    """Is this the printer the adapter says it is? `registered` is the command registry, needed where the
    vendor tool commands are native handlers rather than macros."""
    registered = registered or {}
    if contract.tool_commands_are_native:
        return _recognize_native(contract, macros, head_count, registered)
    needles = tuple(contract.signature_needles)
    if not needles:
        return False, "the %s adapter declares no vendor fingerprint, so the printer cannot be recognised" % contract.label
    for h in range(head_count):
        m = macros.get("T%d" % h)
        if m is None:
            return False, "no vendor macro T%d found" % h
        if not any(n in m.source for n in needles):
            return False, "T%d does not look like a %s vendor macro (expected one of %s)" % (h, contract.label, needles)
    return True, "recognized %d %s macros" % (head_count, contract.label)


def _recognize_native(contract, macros, head_count, registered):
    missing = [name for name in contract.registry_markers if name not in registered]
    if missing:
        return False, "no %s command is registered, so this does not look like a %s" % (", ".join(missing), contract.label)
    prefix = contract.macro_prefix
    if prefix and not any(name.startswith(prefix) for name in registered):
        return False, "no %s* macros are registered, so this does not look like a %s" % (prefix, contract.label)
    if not contract.registry_markers and not prefix:
        return False, "the %s adapter declares no registry fingerprint, so the printer cannot be recognised" % contract.label
    for h in range(head_count):
        name = "T%d" % h
        if name not in registered:
            return False, "%s is not a registered command" % name
        if name in macros:
            return False, ("%s is a gcode_macro; the %s's tool commands are native handlers, so this "
                           "printer does not match the %s fingerprint" % (name, contract.label, contract.label))
    return True, ("recognized a %s by its command registry (%s plus %s* macros, native T0..T%d)"
                  % (contract.label, ", ".join(contract.registry_markers), prefix, head_count - 1))


def auto_takeover_block(contract: VendorContract) -> Optional[str]:
    """Why automatic takeover is refused even on a recognised printer: the target's own statement
    (e.g. tool handlers of unverified provenance), never a printer name known here."""
    return contract.takeover_block


def unrecognised_alias_macros(contract: VendorContract, macros: Dict[str, VendorMacro], head_count: int,
                              max_tools: int) -> List[str]:
    """Alias macros above the head count that taking over T<n> would replace but openACE cannot identify.

    A target whose contract declares an `alias_body` (the whole normalised body, index in group 1 equal
    to the tool number) has that exact form recognised and preserved. Anything else at those names
    belongs to somebody else.
    """
    out = []  # type: List[str]
    for n in range(head_count, max_tools):
        macro = macros.get("T%d" % n)
        if macro is None:
            continue
        if contract.alias_body is not None:
            body = normalise_macro_body(macro.source)
            m = contract.alias_body.fullmatch(body)
            if m is not None and int(m.group(1)) == n:
                continue
            form = (contract.alias_description or "the vendor alias form") % n if contract.alias_description \
                and "%d" in contract.alias_description else (contract.alias_description or "the vendor alias form")
            out.append("T%d (body is not exactly %s)" % (n, form))
        else:
            out.append("T%d (an unrecognised gcode_macro)" % n)
    return out


def preserved_tool_indices(registered: Mapping[str, str], macros: Mapping[str, VendorMacro],
                           max_tools: int) -> List[int]:
    """Every n whose `T<n>` openACE would move aside, and therefore every private name it would create."""
    return [n for n in range(max_tools) if ("T%d" % n) in registered or ("T%d" % n) in macros]


def names_openace_would_take(head_count: int, max_tools: int, registered: Mapping[str, str] = None,
                             macros: Mapping[str, VendorMacro] = None) -> List[str]:
    """Names taking over T<n> would replace or register: the public `T<n>` aliases, and the private
    `_OPENACE_VENDOR_T<n>` DESTINATION for every handler that would be preserved - which on a U1-shaped
    registry is all 32, not just the heads. Interop command names (AFC's) are NOT here: whether openACE
    registers those is `decide_command_registration`'s decision, one name at a time."""
    return (["T%d" % n for n in range(max_tools)]
            + [VENDOR_PREFIX + str(n)
               for n in preserved_tool_indices(registered or {}, macros or {}, max_tools)])


def find_conflicts(registered: Mapping[str, str], head_count: int, max_tools: int,
                   macros: Mapping[str, VendorMacro] = None) -> List[str]:
    """Names openACE would replace or register that are held by something else. `registered` maps an
    existing command name to one of ORIGIN_VENDOR / ORIGIN_OPENACE / ORIGIN_OTHER.

    `T0..T<head_count-1>` are the printer's own tool commands whatever their origin - a gcode_macro on the
    ZR-Ultra, a native handler registered by a vendor module on the U1 - so they are preserved, not
    refused; whether they look right at all is `recognize_vendor`'s decision. A public alias ABOVE the head
    count backed by a gcode_macro is judged by `unrecognised_alias_macros`, which can identify the vendor
    forms.

    A PRIVATE name is different: `_OPENACE_VENDOR_T<n>` is where openACE puts the handler it is preserving,
    so anything already sitting there would be destroyed by the very act of preserving. Origin buys no
    exemption at those names - a vendor macro called `_OPENACE_VENDOR_T7` is just as fatal as anyone
    else's handler - and only openACE's own earlier registration is safe to replace.
    """
    vendor_tools = set("T%d" % h for h in range(head_count))
    conflicts = []  # type: List[str]
    for name in names_openace_would_take(head_count, max_tools, registered, macros):
        origin = registered.get(name)
        if origin is None or origin == ORIGIN_OPENACE:
            continue
        if name.startswith(VENDOR_PREFIX):
            conflicts.append("%s (held by %s; that is where openACE would preserve the original handler)"
                             % (name, origin))
            continue
        if name in vendor_tools:
            continue                          # the vendor's own tool command, preserved on purpose
        if origin == ORIGIN_VENDOR:
            continue                          # a macro alias: unrecognised_alias_macros decides
        conflicts.append("%s (held by %s)" % (name, origin))
    return conflicts


def decide_command_registration(candidates: Iterable[str], registered: Mapping[str, str],
                                blocked: Mapping[str, str] = None) -> Tuple[List[str], Dict[str, str]]:
    """Split `candidates` into the names openACE may register and the ones it must leave alone.

    A name is declined when another handler already holds it (anything but openACE's own earlier
    registration), or when `blocked` gives a reason for it — e.g. an AFC name while an `AFC` object
    exists, where the command belongs to AFC whether or not it is registered yet. Returns
    (to_register, {name: reason}); the reasons are shown in status so a decline is visible, not silent.
    """
    blocked = blocked or {}
    to_register = []  # type: List[str]
    declined = {}     # type: Dict[str, str]
    for name in candidates:
        if name in blocked:
            declined[name] = blocked[name]
            continue
        origin = registered.get(name)
        if origin is not None and origin != ORIGIN_OPENACE:
            declined[name] = "already registered by %s; openACE will not replace it" % origin
            continue
        to_register.append(name)
    return to_register, declined


def decide_ownership(mode: str, afc_present: bool, contract: VendorContract, macros: Dict[str, VendorMacro],
                     head_count: int, max_tools: int, registered: Mapping[str, str] = None) -> Ownership:
    registered = registered or {}
    recognized, why = recognize_vendor(contract, macros, head_count, registered)
    # EVERY name openACE would replace is preserved, not just the ones backed by a macro: on the U1 the
    # tool commands are native handlers and T4..T31 are alias macros, and all 32 must survive a takeover.
    handlers = {n: VENDOR_PREFIX + str(n) for n in range(max_tools)
                if "T%d" % n in registered or "T%d" % n in macros}
    if mode == "false":
        return Ownership(False, "own_tool_commands: false")
    conflicts = find_conflicts(registered, head_count, max_tools, macros)
    if conflicts:
        return Ownership(False, "declined: these commands are already registered by something else and openACE "
                                "would overwrite them: %s" % ", ".join(conflicts), conflicts=conflicts)
    unknown = unrecognised_alias_macros(contract, macros, head_count, max_tools)
    if unknown:
        return Ownership(False, "declined: openACE would replace tool aliases it cannot identify: %s"
                                % ", ".join(unknown), conflicts=unknown)
    if mode == "true":
        return Ownership(True, "forced by own_tool_commands: true (%s)" % why, handlers)
    if afc_present:
        return Ownership(False, "declined: an AFC object is present; use OPENACE_SELECT or set own_tool_commands explicitly")
    if not recognized:
        return Ownership(False, "declined: %s; set own_tool_commands: true to force" % why)
    blocked = auto_takeover_block(contract)
    if blocked:
        return Ownership(False, "%s (%s)" % (blocked, why))
    return Ownership(True, why, handlers)
