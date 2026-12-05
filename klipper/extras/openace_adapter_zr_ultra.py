"""Wondermaker ZR-Ultra adapter, phase-2 subset (identification, vendor entry points, heater primitive)."""


class RenamedHeaterPrimitive:
    """The physical heater command a vendor `[gcode_macro M104] rename_existing: ...` preserved.

    klippy/extras/gcode_macro.py re-registers the PREVIOUS handler under `rename_existing` at
    klippy:connect, so the rename target is upstream `extruder.cmd_M104`/`cmd_M109` itself: it takes
    `S` (float, default 0.) and `T` (int, the physical extruder index) and calls
    heaters.set_temperature(heater, temp, wait). Calling it applies no vendor tool mapping.

    On the ZR-Ultra the targets are `M99104` and `M99109` (macros.cfg lines 693 and 664, re-probed
    2026-09-16; see docs/research/target-environments.md). The vendor M104/M109 bodies map `T` through
    `save_variables.box_modify_t<T>` before heating, which is precisely the second mapping openACE must
    not trigger. The names are read from `configfile` settings at runtime, never hard-coded.
    """

    def __init__(self, gcode, set_name, wait_name):
        self.gcode = gcode
        self.set_name = set_name
        self.wait_name = wait_name

    def describe(self):
        return "preserved vendor handlers %s / %s" % (self.set_name, self.wait_name)

    def heat_physical(self, head_index, temp, wait):
        name = self.wait_name if wait else self.set_name
        self.gcode.run_script_from_command("%s S%.1f T%d" % (name, float(temp), int(head_index)))

    def heat_physical_checked(self, head_index, temp, wait, waiter):
        if not wait or not temp:
            self.heat_physical(head_index, temp, wait)
            return True
        self.heat_physical(head_index, temp, False)
        name = "extruder" if int(head_index) == 0 else "extruder%d" % int(head_index)
        return waiter(name)


class ZrUltraAdapter:
    NAME = "zr_ultra"
    VENDOR_START_COMMANDS = ["SDCARD_PRINT_FILE"]
    # The vendor start macro the sliced file calls: it selects the initial tool and then heats and
    # purges regardless of that selection's outcome, so openACE wraps it as a BOUNDARY (2026-09-22): a
    # refused selection inside it unwinds the rest of the macro and pauses the print. START_PRINT is a
    # from-scratch sequence (home, mesh, select, heat, purge), so RESUME may re-run it whole.
    VENDOR_START_MACROS = ("START_PRINT",)
    # Heat-and-wait only: replay resumes the interrupted command, not startup.
    VENDOR_HEATER_MACROS = ("M109", "M190")
    # M190 changes only the bed target; do not capture correction/loading heat
    # on other heaters as new sliced intent when its replay succeeds.
    VENDOR_HEATER_TARGETS = {"M190": ("heater_bed",)}
    # The parameter START_PRINT carries the print's first tool in. The job preflight scans the file for
    # it; a target whose start macro names it differently declares that here (X3, 2026-09-23).
    INITIAL_TOOL_PARAM = "INITIAL_TOOL"
    START_MACRO_RESTARTABLE = True
    # RB-14 (owner 2026-11-28: "We should not unlock motors as soon as there's any minor pause"): a
    # filament failure inside START_PRINT holds in place and Resume retries it, instead of replaying
    # the whole macro (homing, meshing). docs/design/2026-12-02-startup-swap-hold.md.
    START_MACRO_FAULT_POLICY = {"START_PRINT": "hold"}

    def head_sensor_default(self, head_index):
        return "filament_switch_sensor filament%d" % head_index

    def dock_sensor_default(self, head_index):
        """The ZR-Ultra's dock state, which selection uses as completion evidence (phase 3, R3)."""
        return "filament_switch_sensor docked%d" % head_index

    def head_problems(self, head_cfgs):
        """Batch C: the ZR-Ultra's physical heater primitive is upstream `M104/M109 T=<n>`, and upstream
        resolves n to the extruder NAMED `extruder`/`extruder<n>`. A declared extruder_index that
        differs from the name would therefore heat a different head than it selects, so on this
        target the index must agree with the name (or be left to the derivation)."""
        from openace.model.topology import derived_extruder_index
        problems = []
        for cfg in head_cfgs:
            derived = derived_extruder_index(cfg.extruder)
            declared = getattr(cfg, "extruder_index", None)
            if derived is None:
                problems.append("[openace_head %s] extruder %r: the ZR-Ultra heater primitive (M104 T=<n>) heats "
                                "extruder<n> by NAME, so this target needs extruder/extruderN names" % (cfg.id, cfg.extruder))
            elif declared is not None and int(declared) != derived:
                problems.append("[openace_head %s] extruder_index %d disagrees with extruder %r (index %d): the "
                                "ZR-Ultra heater primitive heats extruder<n> by name, so heat would go to another head"
                                % (cfg.id, int(declared), cfg.extruder, derived))
        return problems

    def vendor_contract(self):
        """The ZR-Ultra's T0..T3 are gcode_macros whose body runs the vendor's `_CHANGE_TOOL`; there are
        no vendor alias macros above the heads, and nothing blocks automatic takeover."""
        from openace.binding.ownership import VendorContract
        return VendorContract(label="ZR-Ultra _CHANGE_TOOL", signature_needles=("_CHANGE_TOOL",))

    def vendor_filament_commands(self):
        """The ZR-Ultra screen's and Fluidd's per-head filament buttons: `T=<physical extruder index>`,
        defaulting to 0 as the vendor macros do (macros.cfg `params.T|default(0)`)."""
        from openace.binding.target import FilamentCommand
        return [FilamentCommand("LOAD_FILAMENT", "load"), FilamentCommand("UNLOAD_FILAMENT", "unload"),
                FilamentCommand("RETRACT_FILAMENT", "retract"), FilamentCommand("EXTRUDE_FILAMENT", "purge")]

    def target_defaults(self):
        """Everything about THIS machine that the general layer must not assume (separation batch A,
        2026-09-21). Entry points that exist on the ZR-Ultra (audited 2026-09-18): `WIPE_NOZZLE` is the
        vendor's, `_CHANGE_TOOL` the vendor's tool change, the `_OPENACE_ZRU_*` macros ship in
        config/openace-zr_ultra.cfg. `PARK_CURRENT_TOOL` is deliberately not the park: it UNLOCKS the
        tool into its dock (D5). Mount evidence: the `custom_hall` object whose Raw the vendor's own
        `_check_hall_sensor` accepts within 3450..6000 (D3)."""
        from openace.binding.target import TargetDefaults
        return TargetDefaults(
            macros={"change_tool": "_CHANGE_TOOL", "park": "_OPENACE_ZRU_PARK", "purge": "_OPENACE_ZRU_PURGE",
                    "home": "_OPENACE_ZRU_HOME",
                    "wipe": "WIPE_NOZZLE"},
            mount_hall="custom_hall", mount_hall_band=(3450.0, 6000.0),
            dock_sensor=self.dock_sensor_default,
            # PURGE-02 (lead defaults, 2026-12-05): every load purges at least 15 mm^3; no cutter, so
            # Orca's min_flush_vol is 0 (the measured push fills the nozzle).
            # Default purge_multiplier from the owner's FastPurge calibration (2026-12-05, Head 4): black
            # to clear PLA ran clean after 5-6 lines of 24.4 mm^3 plus the ~30 mm^3 already purged, so
            # ~176 mm^3; x1.2 margin / 560 (the rule's black-to-white, same material) = 0.38.
            purge_minimum_mm3=15.0, min_flush_vol_mm3=0.0, purge_multiplier=0.38)

    def make_printer(self, host, **kwargs):
        """The motion half lives in openace_printer_zr_ultra.py; this keeps `printer_adapter: zr_ultra`
        the single name an operator configures.

        Cached in `sys.modules`: `_start_units` calls this once per boot
        today, but loading it fresh each call would leave two unrelated `ZrUltraPrinter` classes
        with distinct `HOOK_MARKER` identity semantics if it were ever called twice.
        """
        import importlib.util
        import os
        import sys
        name = "openace_printer_zr_ultra"
        module = sys.modules.get(name)
        if module is None:
            path = os.path.join(os.path.dirname(os.path.realpath(__file__)), name + ".py")
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            sys.modules[name] = module
        return module.make_printer(host, **kwargs)

    def vendor_macro_names(self, head_count, max_tools):
        """Every T<n> openACE might replace. The ZR-Ultra only defines T0..T3, but an alias macro above
        the head count would still be clobbered by a takeover, so ownership gets to see it."""
        return ["T%d" % n for n in range(max(head_count, max_tools))]

    def heater_primitive(self, printer, gcode, settings):
        """Return (primitive, reason).

        A registered `rename_existing` target is not on its own proof that it is the physical primitive:
        another add-on can have renamed or re-wrapped the chain, and calling it blind could re-enter a
        mapping macro. So the target is verified to BE upstream `extruder.cmd_M104`/`cmd_M109` before it is
        used; any other chain leaves heater routing unavailable. There is no synthesised fallback, because
        an unverified substitute would be a motion-adjacent guess.
        """
        extruder = printer.lookup_object("extruder", None)
        if extruder is None:
            return None, "no 'extruder' object is configured, so there is no upstream heater handler to verify"
        commands = gcode.get_status(0.0).get("commands", {})
        names = {}
        for alias, method in (("m104", "cmd_M104"), ("m109", "cmd_M109")):
            section = settings.get("gcode_macro %s" % alias)
            if section is None:
                return None, ("no [gcode_macro %s] is configured, so no preserved physical handler exists"
                              % alias.upper())
            target = (section.get("rename_existing") or "").strip().upper()
            if not target:
                return None, ("[gcode_macro %s] has no rename_existing target, so the physical handler was "
                              "replaced, not preserved" % alias.upper())
            if target not in commands:
                return None, ("[gcode_macro %s] names rename_existing: %s, but no such command is registered"
                              % (alias.upper(), target))
            if not self._is_upstream_handler(gcode, target, extruder, method):
                return None, ("rename target %s is not the upstream extruder handler (%s.%s); openACE will "
                              "not call an unverified command chain"
                              % (target, type(extruder).__name__, method))
            names[alias] = target
        return (RenamedHeaterPrimitive(gcode, names["m104"], names["m109"]),
                "verified %s / %s as the upstream extruder handlers" % (names["m104"], names["m109"]))

    @staticmethod
    def _is_upstream_handler(gcode, name, extruder, method_name):
        """Is the handler registered for `name` upstream's bound `extruder.<method_name>`?

        `register_command(name, None)` is the only way to SEE a registered handler, so the command is
        removed and put straight back in `finally`. That round-trip is identity-preserving here because a
        `rename_existing` target is always the same kind as its alias (gcode_macro enforces that), and
        `M104`/`M109` are traditional G-code, which `register_command` does not wrap in
        `_get_extended_params`.

        Bound methods compare unequal under `is` on every fresh lookup, so this compares the two halves:
        the instance (`__self__`) and the underlying function (`__func__`).
        """
        handler = gcode.register_command(name, None)
        try:
            if handler is None:
                return False
            return (getattr(handler, "__self__", None) is extruder
                    and getattr(handler, "__func__", None) is getattr(type(extruder), method_name, None))
        finally:
            if handler is not None:
                gcode.register_command(name, handler, desc="Renamed builtin of '%s'" % name)


def load_adapter():
    return ZrUltraAdapter()
