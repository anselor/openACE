"""A fake of the Klipper (klippy) object surface openACE uses.

Deliberately literal: the dispatch, parameter parsing and registration semantics are ported from
klippy/gcode.py so that a test which passes here means something about the printer. In particular

  * `register_command` wraps every NON-traditional command in `_get_extended_params`, exactly as upstream
    does, so a handler returned by `register_command(name, None)` re-parses the COMMAND LINE it is given.
    A wrapper that rebuilds a command must therefore rebuild the line, not only the parameter dict.
  * two upstream forms of `_get_extended_params` exist; `set_extended_parser()` selects which one the fake
    dispatch uses, and the round-trip tests run under both. The exact Klipper revisions these ports
    reproduce (refs, commit SHAs and file blob hashes) are recorded in tests/klipper/extended_params.py;
    the dispatch, registration and GCodeCommand ports below come from the same two files.
  * `save_variables` mirrors klippy/extras/save_variables.py: literal `VALUE`, lower-case `VARIABLE`,
    truncate-and-rewrite of the whole file, and a re-read afterwards, so a write failure raises.
  * `print_stats` exposes state ONLY through `get_status`; it emits no events (klippy/extras/print_stats.py
    contains no `send_event` call), which is why openACE reconciles by polling and at wrapper entry.
"""
import ast
import configparser
import heapq
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from tests.klipper.extended_params import MalformedCommand, parse_extended_params_v012, parse_extended_params_v013

_SENTINEL = object()


class FakeConfigError(Exception):
    pass


class FakeCommandError(Exception):
    pass


# ---------------------------------------------------------------- extended parameter parsing
# Both upstream forms live in tests/klipper/extended_params.py as literal ports; the fake dispatch
# adapts them to a gcmd the way `GCodeDispatch._get_extended_params` does.
def _extended_v012(gcmd):
    try:
        return parse_extended_params_v012(gcmd.get_commandline())
    except MalformedCommand as e:
        raise FakeCommandError(str(e))


def _extended_v013(gcmd):
    try:
        return parse_extended_params_v013(gcmd.get_raw_command_parameters())
    except MalformedCommand as e:
        raise FakeCommandError(str(e))


EXTENDED_PARSERS = {"v0.12": _extended_v012, "v0.13": _extended_v013}


class FakeConfig:
    def __init__(self, printer, section_name, values, all_sections):
        self._printer = printer
        self._name = section_name
        self._values = dict(values)
        self._all = all_sections

    def get_printer(self):
        return self._printer

    def get_name(self):
        return self._name

    def error(self, msg):
        return FakeConfigError(msg)

    def _raw(self, key, default):
        if key in self._values:
            # Klipper records every option read (configfile.py:41-42); check_unused_options() below
            # refuses a config with an option nobody read, as klippy does at start.
            getattr(self._printer, "config_access", set()).add((self._name.lower(), key.lower()))
            return self._values[key]
        if default is _SENTINEL:
            raise FakeConfigError("Option '%s' in section '%s' must be specified" % (key, self._name))
        return default

    def get(self, key, default=_SENTINEL):
        return self._raw(key, default)

    def getint(self, key, default=_SENTINEL, minval=None, maxval=None):
        v = self._raw(key, default)
        return v if v is default else int(v)

    def getfloat(self, key, default=_SENTINEL, minval=None, maxval=None):
        v = self._raw(key, default)
        return v if v is default else float(v)

    def getboolean(self, key, default=_SENTINEL):
        v = self._raw(key, default)
        if isinstance(v, bool):
            return v
        return str(v).strip().lower() in ("1", "true", "yes", "on")

    def getchoice(self, key, choices, default=_SENTINEL):
        v = self._raw(key, default)
        if v not in choices:
            raise FakeConfigError("Choice '%s' for option '%s' in section '%s' is not a valid choice"
                                  % (v, key, self._name))
        return choices[v] if isinstance(choices, dict) else v

    def get_prefix_sections(self, prefix):
        return [FakeConfig(self._printer, n, v, self._all) for n, v in self._all.items() if n.startswith(prefix)]

    def get_prefix_options(self, prefix):
        """Every option of this section that starts with `prefix` (configfile.py:122-124)."""
        return [o for o in self._values if o.startswith(prefix)]

    def getsection(self, name):
        return FakeConfig(self._printer, name, self._all.get(name, {}), self._all)


class FakeGCodeCommand:
    def __init__(self, command, params, gcode, commandline=""):
        self._command = command
        self._params = dict(params)
        self._gcode = gcode
        self._commandline = commandline or command

    def get_command(self):
        return self._command

    def get_commandline(self):
        return self._commandline

    def get_raw_command_parameters(self):
        """Ported from klippy/gcode.py GCodeCommand.get_raw_command_parameters."""
        command = self._command
        origline = self._commandline
        param_start = len(command)
        param_end = len(origline)
        if origline[:param_start].upper() != command:
            param_start += origline.upper().find(command)
            end = origline.rfind('*')
            if end >= 0 and origline[end + 1:].isdigit():
                param_end = end
        if origline[param_start:param_start + 1].isspace():
            param_start += 1
        return origline[param_start:param_end]

    def get(self, name, default=_SENTINEL, parser=str, minval=None, maxval=None):
        value = self._params.get(name)
        if value is None:
            if default is _SENTINEL:
                raise self.error("Error on '%s': missing %s" % (self._commandline, name))
            return default
        try:
            value = parser(value)
        except Exception:
            raise self.error("Error on '%s': unable to parse %s" % (self._commandline, value))
        if minval is not None and value < minval:
            raise self.error("Error on '%s': %s must have minimum of %s" % (self._commandline, name, minval))
        if maxval is not None and value > maxval:
            raise self.error("Error on '%s': %s must have maximum of %s" % (self._commandline, name, maxval))
        return value

    def get_int(self, name, default=_SENTINEL, minval=None, maxval=None):
        return self.get(name, default, parser=int, minval=minval, maxval=maxval)

    def get_float(self, name, default=_SENTINEL, minval=None, maxval=None, above=None, below=None):
        value = self.get(name, default, parser=float, minval=minval, maxval=maxval)
        if above is not None and value <= above:
            raise self.error("Error on '%s': %s must be above %s" % (self._commandline, name, above))
        if below is not None and value >= below:
            raise self.error("Error on '%s': %s must be below %s" % (self._commandline, name, below))
        return value

    def get_command_parameters(self):
        return self._params

    def respond_info(self, msg, log=True):
        self._gcode.responses.append(msg)

    def respond_raw(self, msg):
        self._gcode.responses.append(msg)

    def error(self, msg):
        return FakeCommandError(msg)


class FakeGCode:
    args_r = re.compile('([A-Z_]+|[A-Z*])')

    def __init__(self, printer, extended_parser="v0.12"):
        self.mutex_held = 0
        self.external_queue = []   # type: List[str]
        self._printer = printer
        self._handlers = {}     # type: Dict[str, Callable]
        self._mux = {}          # type: Dict[str, Tuple[str, Dict[Any, Callable]]]
        self.help = {}          # type: Dict[str, str]
        self.responses = []     # type: List[str]
        self._parse_extended = EXTENDED_PARSERS[extended_parser]

    def set_extended_parser(self, name):
        self._parse_extended = EXTENDED_PARSERS[name]

    @staticmethod
    def is_traditional_gcode(cmd):
        try:
            cmd = cmd.upper().split()[0]
            float(cmd[1:])
            return cmd[0].isupper() and cmd[1].isdigit()
        except Exception:
            return False

    def _get_extended_params(self, gcmd):
        gcmd._params.clear()
        gcmd._params.update(self._parse_extended(gcmd))
        return gcmd

    def register_command(self, cmd, func, when_not_ready=False, desc=None):
        if func is None:
            old = self._handlers.pop(cmd, None)
            self.help.pop(cmd, None)
            return old
        if cmd in self._handlers:
            raise FakeConfigError("gcode command %s already registered" % (cmd,))
        if not self.is_traditional_gcode(cmd):
            if (cmd.upper() != cmd or not cmd.replace('_', 'A').isalnum()
                    or cmd[0].isdigit() or cmd[1:2].isdigit()):
                raise FakeConfigError("Can't register '%s' as it is an invalid name" % (cmd,))
            origfunc = func
            func = lambda gcmd: origfunc(self._get_extended_params(gcmd))   # noqa: E731 - mirrors upstream
        self._handlers[cmd] = func
        if desc is not None:
            self.help[cmd] = desc
        return None

    def register_mux_command(self, cmd, key, value, func, desc=None):
        """Ported from klippy/gcode.py GCodeDispatch.register_mux_command: one command, dispatched on
        the value of `key` (`SET_FILAMENT_SENSOR SENSOR=`, `UPDATE_DELAYED_GCODE ID=`)."""
        prev = self._mux.get(cmd)
        if prev is None:
            self.register_command(cmd, lambda gcmd: self._cmd_mux(cmd, gcmd), desc=desc)
            self._mux[cmd] = prev = (key, {})
        prev_key, prev_values = prev
        if prev_key != key:
            raise FakeConfigError("mux command %s %s %s may have only one key (%s)" % (cmd, key, value, prev_key))
        if value in prev_values:
            raise FakeConfigError("mux command %s %s %s already registered (%s)" % (cmd, key, value, prev_values))
        prev_values[value] = func

    def _cmd_mux(self, command, gcmd):
        key, values = self._mux[command]
        key_param = gcmd.get(key, None) if None in values else gcmd.get(key)
        if key_param not in values:
            raise gcmd.error("The value '%s' is not valid for %s" % (key_param, key))
        values[key_param](gcmd)

    def registered_commands(self):
        return sorted(self._handlers)

    def get_status(self, eventtime):
        """Upstream publishes the registration table here; openACE reads it for the conflict scan."""
        return {"commands": {cmd: ({"help": self.help[cmd]} if cmd in self.help else {})
                             for cmd in self._handlers}}

    def create_gcode_command(self, command, commandline, params):
        return FakeGCodeCommand(command, params, self, commandline)

    def _make_command(self, line):
        """Ported from klippy/gcode.py GCodeDispatch._process_commands."""
        line = origline = line.strip()
        cpos = line.find(';')
        if cpos >= 0:
            line = line[:cpos]
        parts = self.args_r.split(line.upper())
        if ''.join(parts[:2]) == 'N':
            cmd = ''.join(parts[3:5]).strip()
        else:
            cmd = ''.join(parts[:3]).strip()
        params = {parts[i]: parts[i + 1].strip() for i in range(1, len(parts), 2)}
        return FakeGCodeCommand(cmd, params, self, origline)

    def run(self, cmdline):
        if not self.mutex_held:
            with self.get_mutex():
                return self._run_command(cmdline)
        return self._run_command(cmdline)

    def get_mutex(self):
        gcode = self
        class Mutex:
            def test(self): return bool(gcode.mutex_held)
            def __enter__(self):
                assert not self.test(), 'attempt to wait on a held fake G-code mutex'
                gcode.mutex_held += 1
            def __exit__(self, *args):
                gcode.mutex_held -= 1
                if not gcode.mutex_held:
                    gcode._drain_external()
        return Mutex()

    def _run_command(self, cmdline):
        gcmd = self._make_command(cmdline)
        handler = self._handlers.get(gcmd.get_command())
        if handler is None:
            raise FakeCommandError('Unknown command:"%s"' % gcmd.get_command())
        return handler(gcmd)

    def run_script_from_command(self, script):
        """Upstream runs the script under the G-code mutex the calling command already holds.

        The mutex is modelled here because it decides whether an abort can reach a running tool change:
        a command submitted from outside (a console, Moonraker) QUEUES behind it, exactly as an M109
        wait blocks the console in stock Klipper. `submit_external` is that outside path.
        """
        self.mutex_held += 1
        try:
            for line in script.split("\n"):
                if line.strip():
                    self.run(line)
        finally:
            self.mutex_held -= 1
            if not self.mutex_held:
                self._drain_external()

    def run_script(self, script):
        """External mutex-taking path: model waiting by queueing until the held script returns."""
        for line in script.split("\n"):
            if line.strip():
                self.submit_external(line)

    def submit_external(self, cmdline):
        """A command arriving from outside the current script: it waits for the mutex (R28)."""
        if self.mutex_held:
            self.external_queue.append(cmdline)
            return None
        return self.run(cmdline)

    def _drain_external(self):
        while self.external_queue and not self.mutex_held:
            self.run(self.external_queue.pop(0))

    def respond_info(self, msg, log=True):
        self.responses.append(msg)


class FakeWebRequest:
    """Contract model of `klippy/webhooks.py:WebRequest`."""

    def __init__(self, method, params=None):
        self._method = method
        self._params = dict(params or {})
        self.response = None

    def get_method(self):
        return self._method

    def get(self, name, default=None):
        return self._params.get(name, default)

    def get_str(self, name, default=None):
        value = self._params.get(name, default)
        return None if value is None else str(value)

    def send(self, data):
        self.response = data


class FakeWebhooks:
    """Contract model of `klippy/webhooks.py:WebHooks.register_endpoint`.

    The property openACE depends on: an endpoint callback is invoked from the reactor and does NOT take
    the G-code mutex, which is what makes it usable as an abort path while a tool change holds that
    mutex. `pause_resume` registers `pause_resume/cancel` the same way.
    """

    def __init__(self, printer):
        self.printer = printer
        self._endpoints = {}

    def register_endpoint(self, path, callback):
        if path in self._endpoints:
            raise FakeCommandError("Webhooks endpoint %s already registered" % path)
        self._endpoints[path] = callback

    def endpoints(self):
        return sorted(self._endpoints)

    def call(self, path, params=None):
        """Stand in for Moonraker calling the endpoint. Never touches the G-code mutex."""
        request = FakeWebRequest(path, params)
        self._endpoints[path](request)
        return request.response


class FakeReactor:
    NEVER = 9999999999999999.0

    def __init__(self):
        self._now = 100.0
        self._timers = []   # type: List[Tuple[float, int, Any]]
        self._n = 0
        self._async = []    # type: List[Callable]

    def monotonic(self):
        return self._now

    def register_timer(self, callback, waketime=NEVER):
        self._n += 1
        timer = {"cb": callback, "wake": waketime, "id": self._n,
                 "running": False, "registered": True}
        heapq.heappush(self._timers, (waketime, self._n, timer))
        return timer

    def update_timer(self, timer, waketime):
        # Upstream ignores updates to a callback that is currently running. The callback's RETURN
        # VALUE owns its next wake time; modelling that distinction catches timer resurrection races.
        if timer["running"] or not timer["registered"]:
            return
        timer["wake"] = waketime
        self._n += 1
        heapq.heappush(self._timers, (waketime, self._n, timer))

    def unregister_timer(self, timer):
        timer["wake"] = self.NEVER
        timer["registered"] = False

    def register_async_callback(self, callback, waketime=NEVER):
        self._async.append(callback)

    def pause(self, waketime):
        target = max(waketime, self._now)
        while self._async:
            self._async.pop(0)(self._now)
        while self._timers and self._timers[0][0] <= target:
            wake, _, timer = heapq.heappop(self._timers)
            if timer["wake"] != wake:
                continue                                      # superseded by update_timer/unregister_timer
            self._now = wake
            timer["wake"] = self.NEVER
            timer["running"] = True
            try:
                nxt = timer["cb"](wake)
            finally:
                timer["running"] = False
            while self._async:
                self._async.pop(0)(self._now)
            if timer["registered"] and nxt is not None and nxt != self.NEVER:
                # This assignment models SelectReactor._check_timers, not update_timer (which would
                # correctly reject a still-running timer).
                timer["wake"] = nxt
                self._n += 1
                heapq.heappush(self._timers, (nxt, self._n, timer))
            else:
                timer["wake"] = self.NEVER
        self._now = target
        while self._async:
            self._async.pop(0)(self._now)
        return self._now                                  # upstream reactor.pause returns the new eventtime

    def advance(self, seconds):
        self.pause(self._now + seconds)


class FakeSaveVariables:
    """Mirrors klippy/extras/save_variables.py, including its non-atomic rewrite of the whole file."""

    def __init__(self, path):
        self.path = str(path)
        self.allVariables = {}   # type: Dict[str, Any]
        self.fail_next = None    # set to a message to make the NEXT write raise, as a full disk would

    def load(self):
        cp = configparser.ConfigParser()
        cp.read(self.path)
        if cp.has_section("Variables"):
            self.allVariables = {k: ast.literal_eval(v) for k, v in cp.items("Variables")}

    def get_status(self, eventtime):
        return {'variables': self.allVariables}

    def cmd_SAVE_VARIABLE(self, gcmd):
        varname = gcmd.get("VARIABLE")
        if varname.lower() != varname:
            raise gcmd.error("VARIABLE must not contain upper case")
        value = gcmd.get("VALUE")
        try:
            value = ast.literal_eval(value)
        except ValueError:
            raise gcmd.error("Unable to parse '%s' as a literal" % (value,))
        newvars = dict(self.allVariables)
        newvars[varname] = value
        cp = configparser.ConfigParser()
        cp.add_section("Variables")
        for k, v in sorted(newvars.items()):
            cp.set("Variables", k, repr(v))
        try:
            if self.fail_next:
                reason, self.fail_next = self.fail_next, None     # one-shot, so a retry can succeed
                raise IOError(reason)
            with open(self.path, "w") as f:
                cp.write(f)
        except Exception as e:
            raise gcmd.error("Unable to save variable: %s" % e)
        self.load()


class FakePrintStats:
    """klippy/extras/print_stats.py: state is readable only through get_status; no events are emitted."""

    def __init__(self):
        self.state = "standby"
        self.filename = ""

    def set_current_file(self, filename):
        self.filename = filename
        self.state = "standby"

    def note_start(self):
        self.state = "printing"

    def note_pause(self):
        self.state = "paused"

    def note_complete(self):
        self.state = "complete"

    def note_cancel(self):
        self.state = "cancelled"

    def note_error(self, message=""):
        self.state = "error"

    def get_status(self, eventtime):
        return {"state": self.state, "filename": self.filename}


class FakeVirtualSD:
    """klippy/extras/virtual_sdcard.py: `self.sdcard_dirname = os.path.normpath(os.path.expanduser(
    config.get('path')))` at __init__, and `file_path` in `get_status` is the absolute path under that
    root. `sdcard_dirname` is None when no `[virtual_sdcard] path:` was configured (most fixtures), which
    reproduces the harness's own earlier untested shape; passing one lets tests exercise openACE's
    root-prefix-stripping normalization the way a real printer would."""

    def __init__(self, sdcard_dirname=None):
        self.file_path = None
        self.sdcard_dirname = sdcard_dirname
        self.cmd_from_sd = False
        self.work_timer = None
        self.must_pause_work = False

    def is_active(self):
        return self.work_timer is not None

    def do_pause(self):
        if self.work_timer is not None:
            self.must_pause_work = True

    def do_resume(self):
        self.must_pause_work = False
        self.work_timer = object()

    def is_cmd_from_sd(self):
        return self.cmd_from_sd

    def run_sd_line(self, gcode, line):
        """Upstream keeps this true for the entire run_script call, including nested macros."""
        self.cmd_from_sd = True
        if self.work_timer is None:
            self.work_timer = object()
        try:
            return gcode.run_script_from_command(line)
        finally:
            self.cmd_from_sd = False
            if self.must_pause_work:
                self.work_timer = None

    def select(self, path):
        # Mirrors upstream's `os.path.join(self.sdcard_dirname, filename)`: a bare relative name becomes
        # absolute under the configured root; a caller-supplied absolute path is used as given.
        if self.sdcard_dirname and not os.path.isabs(path):
            self.file_path = os.path.join(self.sdcard_dirname, path)
        else:
            self.file_path = path

    def get_status(self, eventtime):
        return {"file_path": self.file_path, "is_active": self.file_path is not None}


PID_SETTLE_DELTA = 1.0          # klippy/extras/heaters.py


class FakeHeater:
    """One heater's target and current temperature, with upstream's `check_busy` settle rule."""

    def __init__(self, name, ambient=25.0, owner=None):
        self.name = name
        self.min_temp, self.max_temp = 0.0, 300.0  # configured heater range for contract tests
        self.current = float(ambient)
        self.target = 0.0
        self.owner = owner          # set for heaters created by FakeHeaters, so time can pass

    def set_temp(self, temp):
        self.target = float(temp)

    def check_busy(self):
        # Upstream ControlPID.check_busy also tests the temperature slope; this model omits that term,
        # which only makes it settle sooner, never later.
        return abs(self.target - self.current) > PID_SETTLE_DELTA

    def get_status(self, eventtime):
        """Upstream `Heater.get_status` publishes exactly these two keys (plus power).

        The ramp is applied lazily from the reactor clock here, so a NON-blocking `M104` followed by
        polling behaves like a real heater. Without that, temperature only moved inside `M109`'s wait
        loop, and a caller that heats without waiting -- which is what parallel heating is -- would
        watch a heater that never warms up.
        """
        if self.owner is not None:
            self.owner.advance_to(eventtime)
        return {"temperature": self.current, "target": self.target, "power": 0.0}


class FakeHeaters:
    """A contract MODEL of `PrinterHeaters.set_temperature` (klippy/extras/heaters.py), not a reproduction.

    Reproduced exactly, because openACE's behaviour depends on it:
      * `set_temperature(heater, temp, wait)` sets the target and waits only `if wait and temp` - so an
        `S0` shutdown never blocks, even from M109;
      * `_wait_for_temperature` loops `while not printer.is_shutdown() and heater.check_busy()`, calling
        `reactor.pause(eventtime + 1.)` each turn - so a shutdown cancels a pending wait;
      * `check_busy` settles at `abs(target - current) <= PID_SETTLE_DELTA` (1 degree C), in both
        directions, so cooling waits exactly as heating does.
    Simplified: heaters are keyed by name rather than by heater object, temperature ramps linearly at
    `ramp_c_per_s` as the fake clock advances, the PID slope term is omitted, and the upstream
    `toolhead.register_lookahead_callback` and `debugoutput` early-out are not modelled.
    """

    def __init__(self, printer, ramp_c_per_s=50.0):
        self.printer = printer
        self.reactor = printer.get_reactor()
        self.ramp_c_per_s = float(ramp_c_per_s)
        self.heaters = {}   # type: Dict[str, FakeHeater]
        self.calls = []     # type: List[Tuple[str, float, bool]]
        self.waits = []     # type: List[Tuple[str, float, bool]]
        self.on_tick = None  # called after each simulated second; a test can trip a shutdown here
        self._last = self.reactor.monotonic()

    def heater(self, name):
        if name not in self.heaters:
            self.heaters[name] = FakeHeater(name, owner=self)
        return self.heaters[name]

    def lookup_heater(self, name):
        return self.heaters[name]

    def advance_to(self, eventtime):
        """Ramp every heater forward to `eventtime`. Idempotent: time only moves one way."""
        elapsed = max(0.0, float(eventtime) - self._last)
        if elapsed <= 0:
            return
        self._last = float(eventtime)
        self._advance_temperatures(elapsed)

    def set_temperature(self, heater_name, temp, wait=False):
        if isinstance(heater_name, FakeHeater):
            heater_name = heater_name.name
        self.calls.append((heater_name, float(temp), bool(wait)))
        heater = self.heater(heater_name)
        heater.set_temp(temp)
        if wait and temp:
            self._wait_for_temperature(heater)

    def _wait_for_temperature(self, heater):
        self.advance_to(self.reactor.monotonic())
        start = self.reactor.monotonic()
        eventtime = start
        while not self.printer.is_shutdown() and heater.check_busy():
            eventtime = self.reactor.pause(eventtime + 1.0)
            self.advance_to(eventtime)
            if self.on_tick is not None:
                self.on_tick(self)
        self.waits.append((heater.name, self.reactor.monotonic() - start, heater.check_busy()))

    def _advance_temperatures(self, dt):
        for heater in self.heaters.values():
            delta = heater.target - heater.current
            step = min(abs(delta), self.ramp_c_per_s * dt)
            heater.current += step if delta > 0 else -step


class FakeFilamentSwitchSensor:
    """Contract model of `filament_switch_sensor` (klippy/extras/filament_switch_sensor.py).

    Reproduced because openACE's behaviour depends on it: presence is published as
    `runout_helper.filament_present`, no printer EVENT is sent when it changes, and the only notification
    is `runout_helper.note_filament_present(...)`, which the sensor's button handler calls. openACE
    chains that callable rather than sampling, so `set()` here goes through it exactly as a real pin
    transition would.

    `note_filament_present` is called with the presence as its LAST positional argument, matching both
    upstream signatures (`(is_filament_present)` and the current `(eventtime, is_filament_present)`).
    """

    class _Helper:
        def __init__(self, present):
            self.filament_present = present
            self.sensor_enabled = True        # upstream RunoutHelper.sensor_enabled (SET_FILAMENT_SENSOR)
            self.notes = []

        def note_filament_present(self, *args):
            # Upstream runs this from the button handler whether or not the sensor is `enabled`; only
            # the runout/insert G-code it schedules is gated on `sensor_enabled`.
            present = args[-1]
            self.filament_present = present
            self.notes.append(present)

    class _SilentHelper:
        """A vendor fork with no notification callback at all: openACE must fall back to sampling."""

        def __init__(self, present):
            self.filament_present = present
            self.sensor_enabled = True

    def __init__(self, present=False, notify=True):
        self.runout_helper = self._Helper(present) if notify else self._SilentHelper(present)
        self.enable_calls = []   # type: List[int]   # every SET_FILAMENT_SENSOR ENABLE= this sensor saw

    def attach(self, printer, name):
        """Upstream RunoutHelper registers `SET_FILAMENT_SENSOR SENSOR=<short name>` as a mux command."""
        short = name.split(" ", 1)[1] if " " in name else name
        printer.lookup_object("gcode").register_mux_command("SET_FILAMENT_SENSOR", "SENSOR", short,
                                                            self.cmd_SET_FILAMENT_SENSOR)

    def cmd_SET_FILAMENT_SENSOR(self, gcmd):
        enable = gcmd.get_int("ENABLE", 1)
        self.enable_calls.append(enable)
        self.runout_helper.sensor_enabled = bool(enable)

    def set(self, present, eventtime=0.0):
        """Drive a pin transition the way the button handler does (or just set it, on a silent fork)."""
        note = getattr(self.runout_helper, "note_filament_present", None)
        if note is None:
            self.runout_helper.filament_present = present
            return
        note(eventtime, present)

    def get_status(self, eventtime):
        return {"filament_detected": self.runout_helper.filament_present,
                "enabled": self.runout_helper.sensor_enabled}


class FakeDelayedGcode:
    """Contract model of `delayed_gcode` (klippy/extras/delayed_gcode.py): `UPDATE_DELAYED_GCODE ID=<name>
    DURATION=<s>` is a mux command; DURATION=0 parks the timer, which is how a scheduled `delayed_pause<n>`
    is cancelled. The object is NOT in Moonraker's object list (no get_status), so openACE finds it with
    `printer.lookup_object`."""

    def __init__(self, duration=0.0):
        self.duration = float(duration)      # 0.0 = not scheduled
        self.updates = []   # type: List[float]

    def attach(self, printer, name):
        short = name.split(" ", 1)[1] if " " in name else name
        printer.lookup_object("gcode").register_mux_command("UPDATE_DELAYED_GCODE", "ID", short,
                                                            self.cmd_UPDATE_DELAYED_GCODE)

    def cmd_UPDATE_DELAYED_GCODE(self, gcmd):
        self.duration = gcmd.get_float("DURATION", minval=0.0)
        self.updates.append(self.duration)


class FakeHall:
    """The ZR-Ultra's `custom_hall` object: its status publishes `Raw` (plus `Raw_smooth`), which the vendor's
    `_check_hall_sensor` reads to decide whether a tool is gripped (band 3450..6000, endpoints accepted)."""

    def __init__(self, raw=4000):
        self.raw = raw

    def get_status(self, eventtime):
        return {"Raw": self.raw, "Raw_smooth": self.raw, "last_toolhead_position": [0, 0, 0]}


class FakeGCodeMove:
    """Contract model of `gcode_move` (klippy/extras/gcode_move.py) for the MODAL state openACE's macro
    bracket depends on: absolute/relative extrusion (M82/M83), the speed and extrude factors (M220, M221),
    and SAVE_GCODE_STATE / RESTORE_GCODE_STATE, which upstream keeps in `saved_states` keyed by NAME and
    never deletes. `M221` lives on the primary extruder upstream (kinematics/extruder.py) and writes
    `gcode_move.extrude_factor`; it is registered here for the same effect. G0/G1 are recorded with the
    factors in force so a test can assert what the extruder was actually commanded. M400 is toolhead's.
    """

    def __init__(self, printer):
        self.printer = printer
        self.absolute_coord = True
        self.absolute_extrude = True
        self.speed_factor = 1.0 / 60.0
        self.extrude_factor = 1.0
        self.saved_states = {}   # type: Dict[str, Dict[str, Any]]
        self.moves = []          # type: List[Dict[str, Any]]
        self.log = []            # type: List[str]   # every command, in dispatch order
        # Upstream `gcode_position`: the G-code frame the caller commands in. X/Y/Z follow G0/G1 (absolute
        # or relative per G90/G91); E is not modelled here (`moves` carries the commanded E).
        self.gcode_position = [0.0, 0.0, 0.0, 0.0]
        self.base_position = [0.0, 0.0, 0.0, 0.0]
        self.homing_position = [0.0, 0.0, 0.0, 0.0]
        # The E axis as upstream keeps it: `e_last` is last_position[3] (toolhead E), `e_base`
        # base_position[3]. G-code E = (e_last - e_base) / extrude_factor; RESTORE_GCODE_STATE keeps the
        # G-code E position by shifting the base (upstream's e_diff), which is what an M82 print needs.
        self.e_last = 0.0
        self.e_base = 0.0
        gcode = printer.lookup_object("gcode")
        for cmd, func in (("G90", self.cmd_G90), ("G91", self.cmd_G91), ("M82", self.cmd_M82),
                          ("M83", self.cmd_M83), ("M220", self.cmd_M220), ("M221", self.cmd_M221),
                          ("G92", self.cmd_G92), ("G0", self.cmd_G1), ("G1", self.cmd_G1),
                          ("M400", self.cmd_M400), ("SAVE_GCODE_STATE", self.cmd_SAVE_GCODE_STATE),
                          ("RESTORE_GCODE_STATE", self.cmd_RESTORE_GCODE_STATE)):
            gcode.register_command(cmd, func)

    def get_status(self, eventtime=None):
        return {"speed_factor": self.speed_factor * 60.0, "extrude_factor": self.extrude_factor,
                "absolute_coordinates": self.absolute_coord, "absolute_extrude": self.absolute_extrude,
                "gcode_position": tuple(self.gcode_position),
                "e_gcode": round((self.e_last - self.e_base) / self.extrude_factor, 6),
                "position": tuple(self.gcode_position[i] + self.base_position[i] for i in range(4))}

    def _note(self, gcmd):
        self.log.append(gcmd.get_commandline())

    def cmd_G90(self, gcmd):
        self._note(gcmd)
        self.absolute_coord = True

    def cmd_G91(self, gcmd):
        self._note(gcmd)
        self.absolute_coord = False

    def cmd_M82(self, gcmd):
        self._note(gcmd)
        self.absolute_extrude = True

    def cmd_M83(self, gcmd):
        self._note(gcmd)
        self.absolute_extrude = False

    def cmd_M220(self, gcmd):
        self._note(gcmd)
        self.speed_factor = gcmd.get_float('S', 100.) / (60. * 100.)

    def cmd_M221(self, gcmd):
        self._note(gcmd)
        self.extrude_factor = gcmd.get_float('S', 100., minval=0.) / 100.

    def cmd_G92(self, gcmd):
        self._note(gcmd)
        e = gcmd.get_float("E", None)
        if e is not None:
            self.e_base = self.e_last - e * self.extrude_factor

    def cmd_G1(self, gcmd):
        self._note(gcmd)
        move = {k: float(v) for k, v in gcmd.get_command_parameters().items() if k in "XYZEF"}
        move.update({"absolute_extrude": self.absolute_extrude, "absolute_coord": self.absolute_coord,
                     "speed_factor": self.speed_factor * 60.0, "extrude_factor": self.extrude_factor})
        self.moves.append(move)
        if "E" in move:
            if self.absolute_extrude:
                self.e_last = move["E"] * self.extrude_factor + self.e_base
            else:
                self.e_last += move["E"] * self.extrude_factor
        for index, axis in enumerate("XYZ"):
            if axis in move:
                self.gcode_position[index] = move[axis] if self.absolute_coord else self.gcode_position[index] + move[axis]

    def cmd_M400(self, gcmd):
        self._note(gcmd)
        self.printer.lookup_object("toolhead").wait_moves()

    def cmd_SAVE_GCODE_STATE(self, gcmd):
        self._note(gcmd)
        name = gcmd.get('NAME', 'default')
        self.saved_states[name] = {"absolute_coord": self.absolute_coord,
                                   "absolute_extrude": self.absolute_extrude,
                                   "speed_factor": self.speed_factor, "extrude_factor": self.extrude_factor,
                                   "base_position": list(self.base_position),
                                   "homing_position": list(self.homing_position),
                                   "last_position": tuple(self.gcode_position[i] + self.base_position[i]
                                                          for i in range(4)),
                                   "e_last": self.e_last, "e_base": self.e_base}

    def cmd_RESTORE_GCODE_STATE(self, gcmd):
        self._note(gcmd)
        name = gcmd.get('NAME', 'default')
        state = self.saved_states.get(name)
        if state is None:
            raise gcmd.error("Unknown g-code state: %s" % (name,))
        self.absolute_coord = state["absolute_coord"]
        self.absolute_extrude = state["absolute_extrude"]
        self.speed_factor = state["speed_factor"]
        self.extrude_factor = state["extrude_factor"]
        self.base_position = list(state.get("base_position", self.base_position))
        self.homing_position = list(state.get("homing_position", self.homing_position))
        if "e_last" in state:
            self.e_base = state["e_base"] + (self.e_last - state["e_last"])
        if gcmd.get_int('MOVE', 0):
            self.gcode_position[:3] = [state["last_position"][i] - self.base_position[i] for i in range(3)]


class FakeExtruder:
    """Contract model of `PrinterExtruder` (klippy/kinematics/extruder.py) for M104/M109 only.

    Upstream `cmd_M104` reads `S` (float, default 0.) and `T` (int, optional, minval 0), resolves `T` to
    'extruder'/'extruder<N>', silently returns when that extruder is missing and the target is <= 0, raises
    'Extruder not configured' otherwise, and calls `heaters.set_temperature(heater, temp, wait)`.
    `cmd_M109` is `cmd_M104(gcmd, wait=True)`. Only the object named 'extruder' registers the commands.
    """

    def __init__(self, printer, name):
        self.printer = printer
        self.name = name

    def get_name(self):
        return self.name

    @property
    def max_e_velocity(self):
        """Upstream stores max_extrude_only_velocity here (default: max_velocity x 4 nozzle^2 / filament
        area; 80 mm/s stands in for a 0.4 mm nozzle at 300 mm/s)."""
        settings = self.printer.lookup_object("configfile").get_status(0)["settings"]
        return float(settings.get(self.name, {}).get("max_extrude_only_velocity", 80.0))

    def get_heater(self):
        return self.printer.lookup_object("heaters").heater(self.name)

    def get_status(self, eventtime):
        status = dict(self.get_heater().get_status(eventtime))
        settings = self.printer.lookup_object("configfile").get_status(eventtime)["settings"]
        minimum = float(settings.get(self.name, {}).get("min_extrude_temp", 170))
        status["can_extrude"] = status["temperature"] >= minimum
        return status

    def cmd_M104(self, gcmd, wait=False):
        temp = gcmd.get_float('S', 0.)
        index = gcmd.get_int('T', None, minval=0)
        if index is not None:
            section = 'extruder' if not index else 'extruder%d' % (index,)
            extruder = self.printer.lookup_object(section, None)
            if extruder is None:
                if temp <= 0.:
                    return
                raise gcmd.error("Extruder not configured")
        else:
            extruder = self.printer.lookup_object('toolhead').get_extruder()
        self.printer.lookup_object("heaters").set_temperature(extruder.get_name(), temp, wait)

    def cmd_M109(self, gcmd):
        self.cmd_M104(gcmd, wait=True)


class FakeToolhead:
    def __init__(self, printer, extruder_name="extruder"):
        self.waits = 0
        self.printer = printer
        self._extruder_name = extruder_name
        self.homed_axes = "xyz"
        self.axis_minimum = (-20., 0., 0.)
        self.axis_maximum = (300., 300., 400.)

    def get_status(self, eventtime):
        return {"homed_axes": self.homed_axes, "extruder": self._extruder_name,
                "axis_minimum": self.axis_minimum, "axis_maximum": self.axis_maximum}

    def get_extruder(self):
        return self.printer.lookup_object(self._extruder_name)

    def set_extruder(self, name):
        self._extruder_name = name

    def wait_moves(self):
        """Upstream `toolhead.wait_moves()` (klippy/toolhead.py:488; present on the target, probed
        2026-09-16). It returns once the queued moves have been executed, which is why openACE waits on
        it before calling an action done: a macro returns as soon as its moves are QUEUED."""
        self.waits += 1

    def get_last_move_time(self):
        return self.printer.get_reactor().monotonic()

    def register_lookahead_callback(self, cb):
        cb(self.get_last_move_time())


class FakeConfigFile:
    def __init__(self, sections):
        self._settings = {name.lower(): dict(values) for name, values in sections.items()}

    def get_status(self, eventtime):
        return {"settings": self._settings}


class FakeGCodeMacro:
    """Mirrors Klipper: a gcode_macro object exposes no source text; the body lives in configfile settings."""

    on_call = None

    def __init__(self, name, source="", variables=None):
        self.name = name
        self.source = source
        self.variables = dict(variables or {})   # upstream: `variable_<name>:` options, literal-evaluated
        self.calls = []   # type: List[Dict[str, str]]

    def get_status(self, eventtime=None):
        return dict(self.variables)

    in_script = False

    def cmd(self, gcmd):
        if self.in_script:
            raise gcmd.error("Macro %s called recursively" % self.name)   # upstream gcode_macro.py guard
        self.in_script = True
        try:
            if self.on_call is not None:
                self.on_call(gcmd)
            self.calls.append(dict(gcmd.get_command_parameters()))
        finally:
            self.in_script = False


def check_unused_options(printer, sections):
    """Klipper's start-up check (configfile.py:294-313): every section must be a loaded object or have
    had an option read, and every option must have been read. `sections` maps section name -> options.
    Raises FakeConfigError with Klipper's own wording."""
    access = getattr(printer, "config_access", set())
    valid = {s for s, _o in access}
    for name, options in sections.items():
        section = name.lower()
        if section not in valid and section not in printer.objects:
            raise FakeConfigError("Section '%s' is not a valid config section" % section)
        for option in options:
            if (section, option.lower()) not in access:
                raise FakeConfigError("Option '%s' is not valid in section '%s'" % (option.lower(), section))


class FakePrinter:
    def __init__(self):
        self.config_access = set()   # (section, option) pairs read through FakeConfig
        self.objects = {}     # type: Dict[str, Any]
        self._handlers = {}   # type: Dict[str, List[Callable]]
        self._reactor = FakeReactor()
        self.command_error = FakeCommandError
        self.config_error = FakeConfigError
        self._shutdown = False

    def lookup_object(self, name, default=_SENTINEL):
        if name in self.objects:
            return self.objects[name]
        if default is _SENTINEL:
            raise FakeConfigError("Unknown config object '%s'" % name)
        return default

    def lookup_objects(self, module=None):
        return [(n, o) for n, o in self.objects.items() if module is None or n.split()[0] == module]

    def load_object(self, config, name, default=_SENTINEL):
        return self.lookup_object(name, default)

    def add_object(self, name, obj):
        self.objects[name] = obj
        attach = getattr(obj, "attach", None)
        if attach is not None:                 # objects that register mux commands under their own name
            attach(self, name)

    def register_event_handler(self, event, callback):
        self._handlers.setdefault(event, []).append(callback)

    def send_event(self, event, *params):
        return [cb(*params) for cb in self._handlers.get(event, [])]

    def get_reactor(self):
        return self._reactor

    def get_start_args(self):
        return {}

    def is_shutdown(self):
        return self._shutdown

    def invoke_shutdown(self, msg=""):
        self._shutdown = True
        self.send_event("klippy:shutdown")


def make_printer(config_text, extended_parser="v0.12", extruders=("extruder",)):
    """Build a fake printer from an INI config string and return (printer, the [openace] FakeConfig).

    Creates: gcode, configfile, save_variables (when the section is present), print_stats, virtual_sdcard,
    heaters, one `FakeExtruder` per name in `extruders` with a toolhead pointing at the first, the
    upstream-shaped M104/M109 handlers on the object named 'extruder', and one `gcode_macro` object. A
    `[gcode_macro X]` with `rename_existing:` reproduces Klipper's klippy:connect behaviour: the previous
    handler for X is re-registered under the rename target and the macro takes over X.
    """
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str
    cp.read_string(config_text)
    sections = {name: dict(cp.items(name)) for name in cp.sections()}
    printer = FakePrinter()
    gcode = FakeGCode(printer, extended_parser)
    printer.add_object("gcode", gcode)
    printer.add_object("configfile", FakeConfigFile(sections))
    if "save_variables" in sections:
        sv = FakeSaveVariables(sections["save_variables"]["filename"])
        sv.load()
        printer.add_object("save_variables", sv)
        gcode.register_command("SAVE_VARIABLE", sv.cmd_SAVE_VARIABLE)
    printer.add_object("print_stats", FakePrintStats())
    vsd_path = sections.get("virtual_sdcard", {}).get("path")
    sdcard_dirname = os.path.normpath(os.path.expanduser(vsd_path)) if vsd_path else None
    printer.add_object("virtual_sdcard", FakeVirtualSD(sdcard_dirname))
    printer.add_object("heaters", FakeHeaters(printer))
    printer.add_object("webhooks", FakeWebhooks(printer))
    for name in extruders:
        printer.add_object(name, FakeExtruder(printer, name))
    printer.add_object("toolhead", FakeToolhead(printer, extruders[0] if extruders else "extruder"))
    printer.add_object("gcode_move", FakeGCodeMove(printer))
    if "extruder" in extruders:                       # upstream: only the object named 'extruder' registers
        first = printer.lookup_object("extruder")
        gcode.register_command("M104", first.cmd_M104)
        gcode.register_command("M109", first.cmd_M109)
    for name, values in sections.items():
        if not name.startswith("gcode_macro "):
            continue
        alias = name.split(" ", 1)[1]
        variables = {}
        for key, raw in values.items():
            if key.startswith("variable_"):
                try:
                    variables[key[len("variable_"):]] = ast.literal_eval(raw)
                except (ValueError, SyntaxError):
                    raise FakeConfigError("Option '%s' in section '%s' is not a valid literal" % (key, name))
        macro = FakeGCodeMacro(alias, values.get("gcode", ""), variables)
        printer.add_object(name, macro)
        rename = values.get("rename_existing")
        if rename:
            prev = gcode.register_command(alias.upper(), None)
            if prev is None:
                raise FakeConfigError("Existing command '%s' not found in gcode_macro rename" % alias)
            gcode.register_command(rename.upper(), prev, desc="Renamed builtin of '%s'" % alias)
        gcode.register_command(alias.upper(), macro.cmd)
    def set_macro_variable(gcmd):
        macro = printer.lookup_object("gcode_macro " + gcmd.get("MACRO"))
        name = gcmd.get("VARIABLE")
        if name not in macro.variables:
            raise gcmd.error("Unknown macro variable %s" % name)
        macro.variables[name] = ast.literal_eval(gcmd.get("VALUE"))
    gcode.register_command("SET_GCODE_VARIABLE", set_macro_variable)
    # Minimal unloaded-class contract for adapter-only tests. Rendered fixture tests execute the
    # captured vendor body itself (classification, variables, M109 and nested tip moves).
    tip = printer.lookup_object("gcode_macro _TIP_SHAPE_RETRACT", None)
    if tip is not None:
        def tip_contract(gcmd):
            mat = gcmd.get("MATERIAL", "").upper()
            cls = ("soft" if mat.startswith(("TPU", "TPE")) else
                   "petg" if mat.startswith(("PETG", "PCTG")) or mat == "PET" else
                   "abs" if mat.startswith(("ABS", "ASA", "HIPS")) or mat == "WOOD" else "pla")
            tip.variables["result"] = cls
        tip.on_call = tip_contract
    config = FakeConfig(printer, "openace", sections.get("openace", {}), sections)
    return printer, config
