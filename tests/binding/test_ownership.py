from tests.klipper.loader import load_extra
from openace.binding.ownership import (ORIGIN_OPENACE, ORIGIN_OTHER, ORIGIN_VENDOR, VendorMacro,
                                       auto_takeover_block, decide_ownership, find_conflicts,
                                       names_openace_would_take, normalise_macro_body, recognize_vendor,
                                       unrecognised_alias_macros)

# The two contracts are the ADAPTERS' data (separation batch A): the general rules know no printer by name.
ZRC = load_extra("openace_adapter_zr_ultra").load_adapter().vendor_contract()
U1C = load_extra("openace_adapter_u1").load_adapter().vendor_contract()


ZR = {"T%d" % i: VendorMacro("T%d" % i, "{%% set t = printer.save_variables.variables.box_modify_t%d %%}\n_CHANGE_TOOL T={t}" % i) for i in range(4)}
VENDOR_REG = {"T%d" % i: ORIGIN_VENDOR for i in range(4)}

# A U1 as Moonraker actually reports it (docs/research/target-environments.md, probed 2026-09-16):
# T0..T3 are NATIVE registered handlers with no gcode_macro section; T4..T31 are alias macros.
U1_ALIASES = {"T%d" % n: VendorMacro("T%d" % n, "SWITCH_OF_EXTENDED_EXTRUDER INDEX=%d" % n) for n in range(4, 32)}
U1_REG = dict({"T%d" % i: ORIGIN_OTHER for i in range(4)},
              **{"T%d" % n: ORIGIN_VENDOR for n in range(4, 32)})
U1_REG.update({"SDCARD_PRINT_FILE_WITH_PARAMETERS": ORIGIN_OTHER,
               "SM_PRINT_EXTRUDER_PREHEAT": ORIGIN_VENDOR,
               "SM_PRINT_PREEXTRUDE": ORIGIN_VENDOR})


def test_recognizes_zr_by_macro_body():
    assert recognize_vendor(ZRC, ZR, 4) == (True, "recognized 4 ZR-Ultra _CHANGE_TOOL macros")
    ok, why = recognize_vendor(ZRC, {"T0": VendorMacro("T0", "G28")}, 4)
    assert not ok and "T0" in why


def test_recognizes_u1_by_its_command_registry():
    """The U1's T0..T3 have no macro body to read, so the fingerprint is the registry itself."""
    ok, why = recognize_vendor(U1C, U1_ALIASES, 4, U1_REG)
    assert ok and "command registry" in why and "native T0..T3" in why
    without_vendor_start = {k: v for k, v in U1_REG.items() if k != "SDCARD_PRINT_FILE_WITH_PARAMETERS"}
    ok, why = recognize_vendor(U1C, U1_ALIASES, 4, without_vendor_start)
    assert not ok and "SDCARD_PRINT_FILE_WITH_PARAMETERS" in why
    without_sm = {k: v for k, v in U1_REG.items() if not k.startswith("SM_PRINT_")}
    assert recognize_vendor(U1C, U1_ALIASES, 4, without_sm)[0] is False
    no_t2 = {k: v for k, v in U1_REG.items() if k != "T2"}
    ok, why = recognize_vendor(U1C, U1_ALIASES, 4, no_t2)
    assert not ok and "T2 is not a registered command" in why
    as_macro = dict(U1_ALIASES); as_macro["T0"] = VendorMacro("T0", "anything")
    ok, why = recognize_vendor(U1C, as_macro, 4, U1_REG)
    assert not ok and "native handlers" in why


def test_auto_never_takes_over_the_u1():
    """Recognising the printer is not the same as understanding its tool commands."""
    o = decide_ownership("auto", False, U1C, U1_ALIASES, 4, 32, U1_REG)
    assert not o.own and "unverified provenance" in o.reason and "command registry" in o.reason
    assert auto_takeover_block(ZRC) is None


def test_forced_takeover_on_the_u1_preserves_every_replaced_handler():
    o = decide_ownership("true", False, U1C, U1_ALIASES, 4, 32, U1_REG)
    assert o.own and "forced" in o.reason
    assert o.vendor_handlers == {n: "_OPENACE_VENDOR_T%d" % n for n in range(32)}   # natives AND aliases


def test_an_unrecognised_alias_macro_refuses_takeover():
    macros = dict(U1_ALIASES)
    macros["T7"] = VendorMacro("T7", "G28 ; somebody's own macro")
    expected = ["T7 (body is not exactly SWITCH_OF_EXTENDED_EXTRUDER INDEX=7)"]
    assert unrecognised_alias_macros(U1C, macros, 4, 32) == expected
    for mode in ("auto", "true"):
        o = decide_ownership(mode, False, U1C, macros, 4, 32, U1_REG)
        assert not o.own and o.conflicts == expected
    # A mismatched index is just as wrong as a different command.
    macros["T7"] = VendorMacro("T7", "SWITCH_OF_EXTENDED_EXTRUDER INDEX=9")
    assert unrecognised_alias_macros(U1C, macros, 4, 32) == expected


def test_alias_recognition_is_a_whole_body_match():
    """A body that switches the extruder AND does something else is not a plain alias: openACE would be
    discarding that something else."""
    macros = dict(U1_ALIASES)
    macros["T7"] = VendorMacro("T7", "M118 changing to 7\nSWITCH_OF_EXTENDED_EXTRUDER INDEX=7\nM118 done")
    assert unrecognised_alias_macros(U1C, macros, 4, 32) == \
        ["T7 (body is not exactly SWITCH_OF_EXTENDED_EXTRUDER INDEX=7)"]
    assert not decide_ownership("true", False, U1C, macros, 4, 32, U1_REG).own
    # Comments and blank lines around the one real command are still a plain alias.
    macros["T7"] = VendorMacro("T7", "; select head 7\n\n  SWITCH_OF_EXTENDED_EXTRUDER INDEX=7   ; go\n\n")
    assert unrecognised_alias_macros(U1C, macros, 4, 32) == []
    assert decide_ownership("true", False, U1C, macros, 4, 32, U1_REG).own
    assert normalise_macro_body("; a\n\nG28 ; trailing\n# b\n") == "G28"


def test_an_alias_macro_on_an_adapter_with_no_known_alias_form_refuses():
    macros = dict(ZR); macros["T5"] = VendorMacro("T5", "G28")
    reg = dict(VENDOR_REG); reg["T5"] = ORIGIN_VENDOR
    o = decide_ownership("auto", False, ZRC, macros, 4, 32, reg)
    assert not o.own and o.conflicts == ["T5 (an unrecognised gcode_macro)"]


def test_auto_declines_with_afc_or_unknown_macros():
    o = decide_ownership("auto", True, ZRC, ZR, 4, 32, VENDOR_REG)
    assert not o.own and "AFC" in o.reason
    o = decide_ownership("auto", False, ZRC, {}, 4, 32, {})
    assert not o.own and "T0" in o.reason
    o = decide_ownership("auto", False, ZRC, ZR, 4, 32, VENDOR_REG)
    assert o.own and o.vendor_handlers == {i: "_OPENACE_VENDOR_T%d" % i for i in range(4)}


def test_forced_modes_preserve_vendor_handlers():
    assert not decide_ownership("false", False, ZRC, ZR, 4, 32, VENDOR_REG).own
    o = decide_ownership("true", True, ZRC, ZR, 4, 32, VENDOR_REG)
    assert o.own and "forced" in o.reason
    assert o.vendor_handlers == {i: "_OPENACE_VENDOR_T%d" % i for i in range(4)}   # forced still preserves


def test_alias_T_held_by_another_add_on_is_refused():
    reg = dict(VENDOR_REG); reg["T9"] = ORIGIN_OTHER
    o = decide_ownership("auto", False, ZRC, ZR, 4, 32, reg)
    assert not o.own and o.conflicts == ["T9 (held by other)"] and "T9" in o.reason
    assert not decide_ownership("true", False, ZRC, ZR, 4, 32, reg).own   # forced does not clobber either


def test_private_name_collision_is_refused_in_every_mode():
    reg = dict(VENDOR_REG); reg["_OPENACE_VENDOR_T2"] = ORIGIN_OTHER
    for mode in ("auto", "true"):
        o = decide_ownership(mode, False, ZRC, ZR, 4, 32, reg)
        assert not o.own and len(o.conflicts) == 1
        assert o.conflicts[0].startswith("_OPENACE_VENDOR_T2 (held by other")


def test_every_private_destination_is_preflighted_not_just_the_heads():
    """openACE preserves T0..T31 on a U1, so it would create 32 private names; all of them are checked."""
    names = names_openace_would_take(4, 32, U1_REG, U1_ALIASES)
    assert [n for n in names if n.startswith("_OPENACE_VENDOR_T")] == \
        ["_OPENACE_VENDOR_T%d" % n for n in range(32)]
    # Nothing is preserved where nothing is registered, so no private name is claimed either.
    assert [n for n in names_openace_would_take(4, 32, VENDOR_REG, ZR) if n.startswith("_OPENACE_VENDOR_T")] == \
        ["_OPENACE_VENDOR_T%d" % n for n in range(4)]


def test_a_private_name_is_a_conflict_whatever_holds_it():
    """A vendor macro at a private name is just as fatal as anyone else's handler: that is exactly where
    openACE is about to put the handler it is preserving."""
    as_macro = dict(U1_REG); as_macro["_OPENACE_VENDOR_T7"] = ORIGIN_VENDOR
    conflicts = find_conflicts(as_macro, 4, 32, U1_ALIASES)
    assert conflicts == ["_OPENACE_VENDOR_T7 (held by vendor_macro; that is where openACE would preserve "
                         "the original handler)"]
    for mode in ("auto", "true"):
        assert not decide_ownership(mode, False, U1C, U1_ALIASES, 4, 32, as_macro).own
    as_native = dict(U1_REG); as_native["_OPENACE_VENDOR_T0"] = ORIGIN_OTHER
    assert find_conflicts(as_native, 4, 32, U1_ALIASES)[0].startswith("_OPENACE_VENDOR_T0 (held by other")
    assert not decide_ownership("true", False, U1C, U1_ALIASES, 4, 32, as_native).own
    # A public vendor alias is still excused; the exemption applies only to public names.
    assert find_conflicts(U1_REG, 4, 32, U1_ALIASES) == []


def test_a_happy_hare_collision_does_not_block_T_ownership():
    """Command registration is a separate decision (see below): somebody else owning
    MMU_SLICER_TOOL_MAP says nothing about whether openACE may take T<n>."""
    reg = dict(VENDOR_REG); reg["MMU_SLICER_TOOL_MAP"] = ORIGIN_OTHER
    o = decide_ownership("auto", False, ZRC, ZR, 4, 32, reg)
    assert o.own and o.conflicts == []
    assert "MMU_SLICER_TOOL_MAP" not in find_conflicts(reg, 4, 32)


def test_openace_own_previous_registration_is_not_a_conflict():
    reg = dict(VENDOR_REG); reg["T9"] = ORIGIN_OPENACE; reg["_OPENACE_VENDOR_T0"] = ORIGIN_OPENACE
    assert find_conflicts(reg, 4, 32) == []
    assert decide_ownership("auto", False, ZRC, ZR, 4, 32, reg).own


def test_command_registration_is_decided_per_name_and_independently_of_T_ownership():
    from openace.binding.ownership import decide_command_registration
    HH_COMMANDS = ("MMU_SLICER_TOOL_MAP",)            # any foreign name will do: the rule is per name
    # Nothing holds the name: openACE registers it.
    to_register, declined = decide_command_registration(HH_COMMANDS, VENDOR_REG)
    assert to_register == list(HH_COMMANDS) and declined == {}
    # Somebody else holds it: openACE declines that ONE name and says why.
    reg = dict(VENDOR_REG); reg["MMU_SLICER_TOOL_MAP"] = ORIGIN_OTHER
    to_register, declined = decide_command_registration(HH_COMMANDS, reg)
    assert to_register == [] and "already registered by other" in declined["MMU_SLICER_TOOL_MAP"]
    # An mmu object blocks the name whether or not it is registered yet.
    to_register, declined = decide_command_registration(
        HH_COMMANDS, VENDOR_REG, blocked={"MMU_SLICER_TOOL_MAP": "an mmu object exists"})
    assert to_register == [] and declined["MMU_SLICER_TOOL_MAP"] == "an mmu object exists"
    # openACE's own earlier registration is not a conflict (re-entrant install).
    reg = dict(VENDOR_REG); reg["MMU_SLICER_TOOL_MAP"] = ORIGIN_OPENACE
    assert decide_command_registration(HH_COMMANDS, reg)[0] == list(HH_COMMANDS)
    # ... and it is decided independently of whether openACE owns T<n>.
    assert decide_ownership("auto", False, ZRC, ZR, 4, 32, reg).own
