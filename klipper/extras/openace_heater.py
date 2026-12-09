# klipper/extras/openace_heater.py
"""M104/M109 routing, extracted from `openace.py`.

Dependency shape: no state of its own. `host` is the `OpenACE` instance; the guard
(`host._require_established`) and the job map are read through it on every command, so a test that
replaces one of those on the instance still sees its replacement called.

HeaterHost contract (everything this module touches):
    printer, gcode, reactor, adapter, store, config.stock_temp_policy, ownership
    heater_routing, heater_routing_reason, heater_primitive, _pending_temp, _current_tool, _job_map
    _require_established(gcmd)

Phase-3 note: nothing here learns about motion. Routing still resolves a logical tool exactly once and
calls the adapter's PHYSICAL heater primitive, so the vendor's own `box_modify_t<n>` mapping is never
applied a second time (phase-2 Global Constraint 12).
"""
import logging
import math
from contextlib import contextmanager

from openace.coordinator.temp_policy import route_temp_command
from openace.interfaces.faults import OpenACEFault, ROUTING_UNKNOWN, INTERNAL_ERROR, RETRY_NEVER, RETRY_AFTER_RECOVERY

# Said in status whenever heater routing is unavailable, so nobody has to infer what "unavailable" means.
UNROUTED_NOTE = ("vendor M104/M109 untouched; T<n> on those commands keeps the vendor's physical-head "
                 "meaning; logical tool aliases are not temperature-routed")


class HeaterRouting:
    def __init__(self, host, refuse):
        self.host = host
        self.refuse = refuse
        self._replay_targets = None
        self._wait_replay_intent = None
        self._job_heat = {}                # head -> last positive nozzle target the print set
        self._job_heat_generation = None

    def note_print_target(self, head, target, wait):
        """Remember the last PRINTING temperature this print asked of `head`: an M109 (the print waits
        for it), or an M104 at or above the head's min_extrude_temp. A slicer's idle/standby preheat
        ("M104 T1 S150") is not one. A resume that finds a head off heats it back to this."""
        host = self.host
        if head is None or not host.job_active:
            return
        try:
            value = float(target)
        except (TypeError, ValueError):
            return
        if not (value > 0 and math.isfinite(value)):
            return
        if not wait and value < self.min_extrude_temp(head):
            return
        job = self._job_key()
        if self._job_heat_generation != job:
            self._job_heat, self._job_heat_generation = {}, job
        self._job_heat[head] = value

    def last_print_target(self, head):
        """The last positive target this print set for `head`, or None."""
        if self._job_heat_generation != self._job_key():
            return None
        return self._job_heat.get(head)

    def min_extrude_temp(self, head):
        """The head's min_extrude_temp, or 0 when the printer target cannot say."""
        read = getattr(self.host.printer_actions, "min_extrude_temp", None)
        try:
            value = float(read(head)) if read is not None else 0.0
        except Exception:
            return 0.0
        return value if math.isfinite(value) else 0.0

    def _job_key(self):
        """This print, as the resume transaction's command scope identifies it."""
        scope = self.host.resume_transaction.capture_command_scope()
        return (scope.generation, scope.job_identity)

    @contextmanager
    def collect_replay_targets(self, wait_intent=None):
        """Evidence of completed heater commands in this synchronous replay only.

        Recovery's loading heat is outside this scope. The caller commits these
        targets only after the command and its post-wait checkpoint succeed and
        the job, pause record and fault sequence still match.
        """
        previous = self._replay_targets
        previous_wait = self._wait_replay_intent
        targets = {}
        self._replay_targets = targets
        self._wait_replay_intent = wait_intent
        try:
            yield targets
        finally:
            self._replay_targets = previous
            self._wait_replay_intent = previous_wait

    def _completed_replay_target(self, targets, head):
        if targets is not None and head is not None:
            extruder = self.host.store.topology.heads[head].extruder
            targets[extruder] = self.host.printer_actions.capture_print_intent()["heaters"][extruder]

    def is_heat_command(self, name):
        """Repeatable thermal readiness, including target-declared heater macros."""
        return (name in ("M104", "M109", "TEMPERATURE_WAIT")
                or name in getattr(self.host.adapter, "VENDOR_HEATER_MACROS", ()))

    def record_completed_macro_heat(self, name):
        """Commit only the physical targets this target's macro actually controls."""
        targets = self._replay_targets
        names = getattr(self.host.adapter, "VENDOR_HEATER_TARGETS", {}).get(name, ())
        if targets is None or not names:
            return
        current = self.host.printer_actions.capture_print_intent()["heaters"]
        for heater in names:
            targets[heater] = current[heater]

    def await_requested_heat(self, gcmd, head):
        """Finish thermal readiness without reselecting or changing the file target."""
        host = self.host
        waiter = getattr(host.printer_actions, "wait_for_physical_heater", None)
        if waiter is None:
            return False
        transaction = host.resume_transaction
        scope = transaction.capture_command_scope()
        current, target = host.printer_actions.snapshot().temps.get(head, (None, None))
        if (not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                    for v in (current, target)) or target <= 0):
            return False
        checkpoint = transaction.command_checkpoint(gcmd, scope)
        return waiter(host.store.topology.heads[head].extruder, checkpoint)

    def active_head(self):
        host = self.host
        th = host.printer.lookup_object("toolhead", None)
        if th is None:
            return None
        # One implementation of the lookup, shared with the printer adapter (M2).
        return host.store.topology.head_for_extruder(th.get_extruder().get_name())

    def idle_standby(self, gcmd, previous_head, destination_head, started_in_job):
        """D12: cool only the departed physical head after a successful idle selection.

        Check lifecycle both sides of the yielding selection. A print that began or ended during
        selection must not let this idle policy overwrite its slicer temperatures.
        """
        host = self.host
        host._reconcile_print_state()
        if started_in_job or host.job_active or host.printer.is_shutdown():
            return
        # Operator policy (2026-09-20): outside a print nothing needs heat once the selection is
        # done -- the departed head AND the freshly loaded head both go to standby_temp. During a
        # print the slicer owns temperatures and this policy never touches them.
        heads = []
        if previous_head is not None and previous_head != destination_head:
            heads.append(previous_head)
        if destination_head is not None:
            heads.append(destination_head)
        if not heads:
            return
        if host.heater_primitive is None:
            gcmd.respond_info("openace: selection succeeded; standby was not applied: "
                              "no verified physical heater primitive")
            return
        for name in heads:
            head = host.store.topology.heads[name]
            try:
                host.heater_primitive.heat_physical(head.extruder_index, host.config.standby_temp, False)
            except Exception as exc:
                # Selection succeeded; do not misreport its loaded-state evidence as a failed change.
                raise gcmd.error("openace: selection succeeded, but standby for %s failed: %s"
                                 % (host.head_label(name), exc))

    def failed_standby(self, gcmd, head, started_in_job):
        """D27: do not leave a failed idle swap's working head hot.

        During a print the slicer remains the sole standby-temperature authority.  This cleanup is
        best effort so a heater-routing problem cannot hide the selection and recovery reason that
        the operator actually needs.
        """
        host = self.host
        host._reconcile_print_state()
        if (started_in_job or host.job_active or head is None or host.printer.is_shutdown()):
            return
        if host.heater_primitive is None:
            gcmd.respond_info("openace: failed selection left %s temperature unchanged: "
                              "no verified physical heater primitive" % host.head_label(head))
            return
        physical = host.store.topology.heads[head]
        try:
            host.heater_primitive.heat_physical(
                physical.extruder_index, host.config.standby_temp, False)
        except Exception as exc:
            gcmd.respond_info("openace: failed selection could not apply standby to %s: %s"
                              % (host.head_label(head), exc))

    def install(self):
        """Resolve the physical heater primitive, and wrap M104/M109 only if openACE owns T<n>.

        These are two different questions, and phase 3 separated them: the coordinator heats a head
        through the primitive during a tool change whether or not openACE owns the temperature commands,
        while WRAPPING M104/M109 is only meaningful when the logical aliases are openACE's. Tying the
        primitive to ownership left a printer that can select and feed unable to heat.
        """
        host = self.host
        cf = host.printer.lookup_object("configfile", None)
        settings = cf.get_status(host.reactor.monotonic()).get("settings", {}) if cf is not None else {}
        primitive, reason = host.adapter.heater_primitive(host.printer, host.gcode, settings)
        host.heater_primitive = primitive
        # TEMPERATURE_WAIT is Klipper's own, and it YIELDS. The vendor start macro waits on it for the
        # probe temperature, so without a checkpoint here a latched fault survives the whole home and
        # mesh that follows (live 2026-09-23). The wrapper only consumes a fault; the wait itself is
        # untouched.
        prev_wait = host.gcode.register_command("TEMPERATURE_WAIT", None)
        if prev_wait is not None:
            def wait_handler(gcmd, prev=prev_wait, host=host):
                transaction = host.resume_transaction
                scope = transaction.capture_command_scope()
                def checkpoint():
                    if not transaction.command_scope_is_current(scope):
                        transaction.retire_command(scope)
                        return True
                    return transaction.checkpoint_command(gcmd)
                def prepare():
                    if checkpoint():
                        return True
                    if self._wait_replay_intent is not None:
                        restore = getattr(host.printer_actions, "restore_wait_target", None)
                        if restore is None:
                            raise ValueError("this target cannot restore the interrupted temperature wait")
                        restore(gcmd.get("SENSOR"), self._wait_replay_intent)
                        return checkpoint()
                    return False
                checked = getattr(host.printer_actions, "run_checked_temperature_wait", None)
                if checked is not None and checked(gcmd, prev, checkpoint, prepare):
                    checkpoint()
                    return None
                # Custom handlers retain their own execution. Invalid native-style
                # ranges reach their original validator before restoration heats.
                try:
                    minimum = gcmd.get_float("MINIMUM", float("-inf"))
                    maximum = gcmd.get_float("MAXIMUM", float("inf"))
                except host.printer.command_error:
                    return prev(gcmd)
                if maximum <= minimum or (minimum == float("-inf") and maximum == float("inf")):
                    return prev(gcmd)
                if prepare():
                    return None
                result = prev(gcmd)
                checkpoint()
                return result
            host.gcode.register_command("TEMPERATURE_WAIT", wait_handler,
                                        desc="TEMPERATURE_WAIT (openACE checks for filament faults around it)")

        for name in getattr(host.adapter, "VENDOR_HEATER_MACROS", ()):
            previous = host.gcode.register_command(name, None)
            if previous is not None:
                host.gcode.register_command(
                    name, host.resume_transaction.heater_macro_handler(name, previous),
                    desc="openACE-wrapped %s (recoverable heater wait)" % name)

        if not host.ownership.own:
            host.heater_routing = "unavailable"
            host.heater_routing_reason = "openACE does not own T<n>; %s" % UNROUTED_NOTE
            return
        if primitive is None:
            host.heater_routing = "unavailable"
            host.heater_routing_reason = "%s; %s" % (reason, UNROUTED_NOTE)
            logging.warning("openace: heater routing unavailable: %s", host.heater_routing_reason)
            return
        host.heater_routing_reason = reason
        host.heater_routing = "routed"
        for cmd in ("M104", "M109"):
            prev = host.gcode.register_command(cmd, None)
            if prev is None:
                continue
            host.gcode.register_command(cmd, self.make_wrapper(cmd, prev), desc="openACE-routed %s" % cmd)

    def make_wrapper(self, cmd, prev):
        host = self.host
        wait = cmd == "M109"

        def handler(gcmd):
            params = gcmd.get_command_parameters()
            replay_targets = self._replay_targets
            # A plain `M109 S220` yields exactly like a routed one, so it needs the checkpoints even
            # though openACE does not route it (Codex, 2026-09-24). ROUTING stays conditional on T=;
            # consuming a latched fault does not.
            if "T" not in params:
                if host._checkpoint(gcmd):
                    return None
                head = self.active_head()
                transaction = host.resume_transaction
                scope = transaction.capture_command_scope()
                result = prev(gcmd)                     # the vendor handler keeps its own behaviour
                if not transaction.command_scope_is_current(scope):
                    return transaction.retire_command(scope)
                if not host._checkpoint(gcmd):
                    self._completed_replay_target(replay_targets, head)
                    self.note_print_target(head, params.get("S"), wait)
                return result
            # A T-addressed M104/M109 is a routed operation, so the order matters and is: reconcile the
            # print state, apply the guard, and only THEN resolve the destination. Resolving first would
            # read `_job_map` as it was before reconciliation - the finished print's override - and
            # heat the head that job used rather than the one this command means now.
            try:
                tool = int(params["T"])
                target = float(params.get("S", 0.0))
            except ValueError:
                raise gcmd.error("openace: %s takes numeric T and S values; got T=%r S=%r"
                                 % (cmd, params.get("T"), params.get("S")))
            if host._require_established(gcmd):
                return None    # refused and paused: the print stops here, the command does not heat
            if host._checkpoint(gcmd):     # C4: a fault latched before this heat
                return None
            try:
                action = route_temp_command(tool, target, wait, host._current_tool, host._active_head(),
                                            host._job_map, host.store.default_map,
                                            host.config.stock_temp_policy)
            except ValueError as e:
                if host.job_active and host.command_from_file():
                    # Refusal audit 2026-11-28 (nothing may kill a print): a preheat for a tool the
                    # print has no filament for used to pause the print with a fault marked "never
                    # retry", and every RESUME answered "cancel the print". A heat nobody can route
                    # is skipped and said; if the print really uses that tool, its T command pauses
                    # with a message the person can act on, and RESUME works.
                    logging.warning("openace: %s T%d skipped in a print: %s", cmd, tool, e)
                    gcmd.respond_info("openace: skipped %s for T%d: no filament is assigned to that tool "
                                      "in this print" % (cmd, tool))
                    return None
                # A typed command with a wrong tool number: say so (it creates no print pause).
                fault = OpenACEFault(ROUTING_UNKNOWN, str(e), retry=RETRY_NEVER)
                return self.refuse(gcmd, fault)
            if action.kind == "passthrough":
                return prev(gcmd)
            if action.kind == "defer":
                host._pending_temp[action.head] = action.target
                gcmd.respond_info("openace: deferred %.0fC for T%d until it is selected (%s busy)"
                                  % (action.target, tool, host.head_label(action.head)))
                return None
            head = host.store.topology.heads[action.head]
            # The logical tool was resolved exactly once, here. The primitive is a PHYSICAL handler, so the
            # vendor's own tool mapping is not applied a second time.
            transaction = host.resume_transaction
            scope = transaction.capture_command_scope()
            def retired():
                return not transaction.command_scope_is_current(scope)
            def retire_command():
                # Returning is safe for a consumed standalone file line, but not for a
                # nested macro's remaining heat/purge. Only the outer start boundary may
                # consume this scope-retirement carrier; it records no fault on a new job.
                logging.info('openace: retired old %s heater command after its scope changed', cmd)
                return transaction.retire_command(scope)
            try:
                checked = getattr(host.heater_primitive, "heat_physical_checked", None)
                waiter = getattr(host.printer_actions, "wait_for_physical_heater", None)
                checkpoint = transaction.command_checkpoint(gcmd, scope)
                if checked is not None and waiter is not None:
                    completed = checked(head.extruder_index, action.target, action.wait,
                                        lambda name: waiter(name, checkpoint))
                    if not completed:
                        return None
                else:
                    host.heater_primitive.heat_physical(head.extruder_index, action.target, action.wait)
            except Exception as exc:
                # Only our physical routing implementation is contained here, not arbitrary
                # vendor handlers or native safety errors. A consumed file line needs its own
                # replay/one-retry D4 record even when no selection workflow owns this call.
                if host.printer.is_shutdown() or isinstance(exc, host.printer.command_error):
                    raise
                if retired():
                    logging.exception('openace: old routed %s implementation failed after scope retirement', cmd)
                    return retire_command()
                if not scope.from_sd or not scope.job_active:
                    raise
                logging.exception('openace: routed %s implementation failed', cmd)
                message = '%s for T%d failed internally (%s: %s)' % (cmd, tool, type(exc).__name__, exc)
                host.last_error, host.error_scope = message, 'filament'
                return self.refuse(gcmd, OpenACEFault(INTERNAL_ERROR, message,
                                                     head=action.head, retry=RETRY_AFTER_RECOVERY))
            if retired():
                return retire_command()
            # C4: heating YIELDS (M109 waits), so this is the checkpoint that matters most -- the vendor's
            # next statement after M109 is the purge. Nothing can interleave between here and it.
            if not host._checkpoint(gcmd):
                self._completed_replay_target(replay_targets, action.head)
                self.note_print_target(action.head, action.target, action.wait)
            return None
        # RB-14 catch point 2: inside a held start macro a filament failure during this heat/wait
        # holds, and Resume runs it again (docs/design/2026-12-02-startup-swap-hold.md 3.2).
        return lambda gcmd: host.run_holdable(gcmd, lambda: handler(gcmd))
