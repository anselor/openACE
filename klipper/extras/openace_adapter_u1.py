"""Snapmaker U1 adapter, phase-2 subset.

Probed 2026-09-16 through Moonraker only (SSH is off on this unit); see
docs/research/target-environments.md. What that evidence does and does not establish shapes this file:

  * `T0`..`T3` are REGISTERED COMMANDS with no help text and no `gcode_macro` section, so there is no
    macro body to recognise and no way to tell which vendor module owns them without SSH. `T4`..`T31`
    are macros whose body is `SWITCH_OF_EXTENDED_EXTRUDER INDEX=<n>`.
  * `M104`/`M109` are not macros either, so there is no `rename_existing` target to verify.
  * The configured filament sensors are `filament_motion_sensor e0_filament`..`e3_filament` - motion, not
    presence. The vendor also exposes `filament_detect` and `filament_entangle_detect` objects whose
    behaviour is unverified, so neither is treated as a presence signal here.

Nothing here is verified on hardware beyond the command registry: installation on a U1 stays unverified.
"""


class U1Adapter:
    NAME = "u1"
    #: D3 (2026-09-23): UNSUPPORTED in the first release. The recognition layer below is real and was
    #: probed on hardware, but no U1 motion `Printer` exists, so nothing here can drive a print. openACE
    #: refuses the target by name at load rather than letting an operator discover it mid-job.
    SUPPORTED = False
    UNSUPPORTED_REASON = ("the U1 motion layer is not built: openACE can recognise this printer but "
                          "cannot drive it. Track it in the roadmap before configuring it")
    VENDOR_START_COMMANDS = ["SDCARD_PRINT_FILE", "SDCARD_PRINT_FILE_WITH_PARAMETERS"]
    VENDOR_START_MACROS = ()          # unknown until the U1's start chain is captured
    START_MACRO_RESTARTABLE = False

    def head_sensor_default(self, head_index):
        """A MOTION sensor, which is a different capability from the ZR-Ultra's switch: it reports that
        filament moved, never that filament is present. Phase 2 only records the name; the load-completion
        strategy that may use it is unresolved until the vendor behaviour is verified (phase 4)."""
        return "filament_motion_sensor e%d_filament" % head_index

    def vendor_contract(self):
        """The U1's T0..T3 are registered commands with NO gcode_macro section (docs/research/
        target-environments.md: `printer/objects/query?gcode` lists T0..T3, M104, M109,
        SDCARD_PRINT_FILE_WITH_PARAMETERS and many SM_PRINT_* with `{}`), so the printer is recognised
        from the command REGISTRY. T4..T31 are macros whose WHOLE body is one
        `SWITCH_OF_EXTENDED_EXTRUDER INDEX=<n>`; that exact form is preserved, anything else at those
        names is somebody's own macro. Automatic takeover is blocked: which vendor module owns the
        native T handlers is unknown until the printer can be inspected over SSH."""
        import re
        from openace.binding.ownership import VendorContract
        return VendorContract(
            label="U1", tool_commands_are_native=True,
            registry_markers=("SDCARD_PRINT_FILE_WITH_PARAMETERS",), macro_prefix="SM_PRINT_",
            alias_body=re.compile(r"SWITCH_OF_EXTENDED_EXTRUDER\s+INDEX\s*=\s*(\d+)", re.I),
            alias_description="SWITCH_OF_EXTENDED_EXTRUDER INDEX=%d",
            takeover_block=("declined: this printer's native T handlers are of unverified provenance (no "
                            "gcode_macro body to read); set own_tool_commands: true to take them over "
                            "deliberately"))

    def vendor_filament_commands(self):
        """None yet: the U1's screen filament commands (SM_PRINT_*) are unverified, so nothing is taken over."""
        return []

    def target_defaults(self):
        """No macros, no hall, no dock: the U1 has no verified entry points yet, so every action refuses
        by name until its target layer exists (phase 4). Nothing here is a ZR-Ultra value."""
        from openace.binding.target import TargetDefaults
        return TargetDefaults()

    def make_printer(self, host, **kwargs):
        """Placeholder until a U1 motion `Printer` implementation exists (phase 4). See the ZR-Ultra
        adapter's `make_printer` for why `None` here is a safe, load-preserving no-op."""
        return None

    def vendor_macro_names(self, head_count, max_tools):
        """Every T<n> openACE might replace, not just the physical heads: on the U1 the aliases above the
        head count are real vendor macros that a forced takeover has to preserve."""
        return ["T%d" % n for n in range(max(head_count, max_tools))]

    def heater_primitive(self, printer, gcode, settings):
        """No verified physical primitive exists on the U1.

        `M104`/`M109` are registered commands with no `gcode_macro` section, so they are either the
        upstream extruder handlers or vendor-module replacements - and which one cannot be determined
        without SSH. openACE will not route heat through a handler whose behaviour it has not established.
        """
        return None, ("M104/M109 handler provenance unverified on this printer (they are not macros, so "
                      "there is no rename_existing target to verify)")


def load_adapter():
    return U1Adapter()
