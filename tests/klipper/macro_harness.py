"""Render and DISPATCH Klipper `[gcode_macro]` bodies from config files, through jinja2 (fix round 4).

Klipper renders a macro's template with its own jinja2 environment (`{% %}` blocks, `{ }` variables,
the `do` extension), a `printer` status object that answers both `printer.toolhead.extruder` and
`printer['gcode_macro X'].var`, `params` (the command's KEY=VALUE parameters, keys upper-cased), the
macro's own `variable_*` options as names, and `action_raise_error(msg)`, which raises. The rendered
text is then run line by line under the G-code mutex, and a line that names another macro renders THAT
macro at its own dispatch time -- which is exactly why a caller's Jinja cannot read a variable a
sub-macro sets. This harness reproduces those rules so a test can render the template's macros
(`config/openace-zr_ultra.cfg`) together with the vendor's captured `_TIP_SHAPE_MOVES`
(`tests/klipper/fixtures/zr_ultra_vendor_macros.cfg`) and assert the moves that come out.

Native commands the openACE macros use are modelled for their MODAL effect: G90/G91, M82/M83, M220,
M221, G92, G0/G1 (recorded with the factors in force), M400, SAVE_GCODE_STATE / RESTORE_GCODE_STATE.
Anything else that is not a macro raises, so a typo in a macro body is a failing test, not a no-op.
"""
import ast
import copy
import shlex
import configparser

import jinja2

_NATIVE = ("G90", "G91", "M82", "M83", "M220", "M221", "G92", "G0", "G1", "M400",
           "SAVE_GCODE_STATE", "RESTORE_GCODE_STATE", "SET_GCODE_VARIABLE", "RESPOND", "M109",
           # homing (2026-09-27): recorded only; no modal state is modelled for them
           "G28", "_WMP_HOME_Z_BOTTOM")


class MacroError(Exception):
    """What `action_raise_error` raises (Klipper: `printer.command_error`)."""


class Status(dict):
    """A status dict that answers attribute access too, recursively, like Klipper's `printer` wrapper.
    A missing name raises AttributeError, which jinja2 turns into Undefined so `|default()` applies."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name)

    def __getitem__(self, key):
        value = dict.__getitem__(self, key)
        return Status(value) if isinstance(value, dict) and not isinstance(value, Status) else value


def load_macros(*paths):
    """Load explicitly supplied config files with Klipper's comment preprocessing.

    Port of PrinterConfig._parse_config / _build_config_wrapper, verified read-only against
    ZR-Ultra /home/t13dp/klipper/klippy/configfile.py on 2026-09-18 (revision unknown):
    SHA256 46233d7a6ceed06cc3ae6b011cd67c37d79f7001f9afe5fd767edf3438584d0b.
    Same rule in upstream v0.12.0, commit 0d67d9c45d2dc39f8b4be7d1bb54b94b2698a2b6:
    https://github.com/Klipper3d/klipper/blob/0d67d9c45d2dc39f8b4be7d1bb54b94b2698a2b6/klippy/configfile.py

    Every line is truncated at its first literal '#', even inside quotes/Jinja comments.
    Then RawConfigParser handles inline ';' (and '#') at line start or after whitespace;
    a semicolon immediately after a quote is NOT a config comment. Neither layer understands
    Jinja or backslash escaping. Hex escapes survive until Jinja decodes them later.
    Includes/autosave are outside this macro-only harness; callers supply each fixture path.
    """
    macros = {}
    for path in paths:
        cp = configparser.RawConfigParser(strict=False, inline_comment_prefixes=(";", "#"))
        with open(path) as f:
            # Match the target's manual hash pass BEFORE ConfigParser/Jinja, not after rendering.
            lines = []
            for line in f.read().split("\n"):
                pos = line.find("#")
                if pos >= 0:
                    line = line[:pos]
                lines.append(line)
            cp.read_string("\n".join(lines), source=str(path))
        for section in cp.sections():
            if not section.startswith("gcode_macro "):
                continue
            values = dict(cp.items(section))
            variables = {k[len("variable_"):]: ast.literal_eval(v) for k, v in values.items()
                         if k.startswith("variable_")}
            macros[section.split(" ", 1)[1]] = {"gcode": values.get("gcode", ""), "variables": variables}
    return macros


class MacroHarness:
    def __init__(self, macros, printer):
        self.macros = copy.deepcopy(macros)
        self.printer = printer                   # a plain dict the test mutates; wrapped on render
        for name, macro in self.macros.items():
            self.printer["gcode_macro " + name] = macro["variables"]
        self.env = jinja2.Environment("{%", "%}", "{", "}", extensions=["jinja2.ext.do"])
        self.lines = []                          # every dispatched line, macro calls included, in order
        self.moves = []                          # G0/G1 with the modal factors in force
        self.absolute_coord = True
        self.absolute_extrude = True
        self.speed_factor = 1.0
        self.extrude_factor = 1.0
        self.saved_states = {}

    # ------------------------------------------------------------------ state
    def state(self):
        return {"absolute_coordinates": self.absolute_coord, "absolute_extrude": self.absolute_extrude,
                "speed_factor": self.speed_factor, "extrude_factor": self.extrude_factor}

    def e_moves(self):
        return [m["E"] for m in self.moves if "E" in m]

    # ------------------------------------------------------------------ dispatch
    def run(self, line):
        """Dispatch one command line: a macro renders (then its lines run here), a native runs."""
        text = line.split(";", 1)[0].strip()
        if not text or text.startswith("#"):
            return
        self.lines.append(text)
        # Extended parameters use Klipper's POSIX quoting; traditional G-code keeps S/T tokens.
        parts = shlex.split(text)
        cmd = parts[0].upper()
        if cmd in self.macros:
            params = {}
            for token in parts[1:]:
                key, _, value = token.partition("=")
                params[key.upper()] = value
            self._run_macro(cmd, params, " ".join(parts[1:]))
            return
        if cmd not in _NATIVE:
            raise MacroError("Unknown command:\"%s\"" % cmd)
        getattr(self, "_cmd_" + cmd)(parts[1:])

    def script(self, text):
        for line in text.split("\n"):
            self.run(line)

    def _run_macro(self, name, params, rawparams):
        macro = self.macros[name]
        context = dict(macro["variables"])
        context.update(printer=Status(self.printer), params=params, rawparams=rawparams,
                       action_raise_error=_raise, action_respond_info=lambda msg: "")
        rendered = self.env.from_string(macro["gcode"]).render(context)   # whole body FIRST (Klipper)
        self.script(rendered)

    # ------------------------------------------------------------------ natives
    @staticmethod
    def _params(args):
        out = {}
        for token in args:
            key, _, value = token.partition("=")
            if value:
                out[key.upper()] = value
            elif token:
                out[token[0].upper()] = token[1:]
        return out

    def _cmd_SET_GCODE_VARIABLE(self, args):
        p = self._params(args)
        self.macros[p["MACRO"]]["variables"][p["VARIABLE"]] = ast.literal_eval(p["VALUE"])

    def _cmd_RESPOND(self, args):
        pass

    def _cmd_M109(self, args):
        # Instantaneous thermal contract model. Adapter integration separately verifies real waits,
        # physical routing and cancellation through the fake Klipper heater primitive.
        p = self._params(args)
        head = self.printer["toolhead"]["extruder"]
        self.printer[head]["temperature"] = self.printer[head]["target"] = float(p["S"])

    def _cmd_G90(self, args):
        self.absolute_coord = True

    def _cmd_G91(self, args):
        self.absolute_coord = False

    def _cmd_M82(self, args):
        self.absolute_extrude = True

    def _cmd_M83(self, args):
        self.absolute_extrude = False

    def _cmd_M220(self, args):
        self.speed_factor = float(self._params(args).get("S", 100.0)) / 100.0

    def _cmd_M221(self, args):
        self.extrude_factor = float(self._params(args).get("S", 100.0)) / 100.0

    def _cmd_G92(self, args):
        pass

    def _cmd_G1(self, args):
        move = {k: float(v) for k, v in self._params(args).items() if k in "XYZEF"}
        move.update(self.state())
        self.moves.append(move)

    _cmd_G0 = _cmd_G1

    def _cmd_M400(self, args):
        pass

    def _cmd_G28(self, args):
        pass

    def _cmd__WMP_HOME_Z_BOTTOM(self, args):
        pass

    def _cmd_SAVE_GCODE_STATE(self, args):
        self.saved_states[self._params(args).get("NAME", "default")] = self.state()

    def _cmd_RESTORE_GCODE_STATE(self, args):
        name = self._params(args).get("NAME", "default")
        if name not in self.saved_states:
            raise MacroError("Unknown g-code state: %s" % name)
        state = self.saved_states[name]
        self.absolute_coord = state["absolute_coordinates"]
        self.absolute_extrude = state["absolute_extrude"]
        self.speed_factor = state["speed_factor"]
        self.extrude_factor = state["extrude_factor"]


def _raise(msg):
    raise MacroError(str(msg))


def default_printer(extruder="extruder", temperature=210.0, homed="xyz", min_extrude_temp=175,
                    max_extrude_only_distance=1000):
    """A ZR-Ultra-shaped status dict: the active extruder hot, homed, with the audited limits."""
    return {"toolhead": {"extruder": extruder, "homed_axes": homed},
            "save_variables": {"variables": {}},
            "configfile": {"settings": {extruder: {"max_temp": 320, "min_extrude_temp": min_extrude_temp,
                                                   "max_extrude_only_distance": max_extrude_only_distance}}},
            extruder: {"temperature": temperature, "target": temperature},
            # both exist on every ZR-Ultra; idle unless a test says otherwise
            "print_stats": {"state": "standby"},
            # upstream gcode_move status: the machine `position` and the G-code `gcode_position`
            "gcode_move": {"position": {"x": 0.0, "y": 0.0, "z": 0.0},
                           "gcode_position": {"x": 0.0, "y": 0.0, "z": 0.0}},
            "pause_resume": {"is_paused": False}}


