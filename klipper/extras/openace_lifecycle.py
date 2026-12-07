# klipper/extras/openace_lifecycle.py
"""Print-job lifecycle, extracted from `openace.py`.

Start-command wrappers, M23/M24 staging, CANCEL_PRINT, the continuous `print_stats` poll, the
unestablished-job guard, `OPENACE_JOB_MAP` / `OPENACE_JOB_CLEAR` and the expectation
command. No behaviour changes: every method below is the phase-2 body with `self.<state>` rewritten to
`self.host.<state>`.

Dependency shape: this collaborator owns no state. `host` is the `OpenACE` instance; all job state stays
there, so a test that reads `obj._job_map` or writes `obj._staged` still addresses the live value.
`_mark_unestablished`, `_reconcile_print_state` and `_require_established` are called back THROUGH the
host, because they are the three the rest of the extra (and its tests) replace or call by name.

LifecycleHost contract (everything this module touches):
    printer, reactor, gcode, adapter, store, config, expectations, operation, persistence
    job, job_active, last_error, declined_commands
    _job_map, _job_depth, _start_in_progress, _staged, _job_established, _pending_temp, _poll_timer
    _openace_registered, _register(name, func, desc), _registered_origins(), _publish()
    _mark_unestablished(state, detail=None), _reconcile_print_state(), _require_established(gcmd)
"""
import logging
import os
import re

from openace.binding.gcode_params import ParamError, serialize_extended_params, strip_openace_tokens
from openace.binding.start_parsers import (ParseError, parse_openace_map, parse_orca_filaments,
                                           parse_orca_flush_header)
from openace.binding.messages import summarise_problems
from openace.interfaces.faults import OpenACEFault, ROUTING_UNKNOWN, RETRY_AFTER_FIX
from openace.model.maps import JobMap, MapError

TERMINAL = ("complete", "cancelled", "error", "standby")
START_GRACE_S = 180.0   # a new start may sit in standby this long before openACE treats it as never started
BUSY = ("printing", "paused")


class _StagedJob:
    """A validated but not yet activated job.

    `pairs` and `config_revision` are kept so an M23-staged job can be RE-resolved at M24 time: the
    configuration can change between selecting a file and starting it, and a stale destination must never
    be used. `file` is the path virtual_sdcard reported after the selection succeeded, so a different file
    started later cannot inherit this stage.
    """

    def __init__(self, job_map, job, pairs=None, file=None, config_revision=None):
        self.job_map = job_map
        self.job = job
        self.pairs = pairs
        self.file = file
        self.config_revision = config_revision
        # Set when re-validation refused this stage. A blocked stage is NOT discarded: dropping it would
        # turn a refused M24 into an ordinary start on the next attempt, which is the silent fallback the
        # refusal exists to prevent. It keeps refusing until the configuration is corrected, a new file is
        # selected, or the job context is deliberately cleared.
        self.blocked_reason = None


class Lifecycle:
    def __init__(self, host):
        self.host = host
        # Assist owners this pause has already announced switching off: only the log line is latched,
        # the stop itself is re-evaluated on every paused poll (see `_reconcile_print_state`).
        self._pause_assist_logged = set()

    # ----------------------------------------------------------------- print lifecycle
    # Copied verbatim from the plan (docs/superpowers/plans/2026-09-16-openace-phase2-binding.md, the
    # "print lifecycle" section printed under Task 10, lines ~5703-5788: `_default_job` through
    # `_clear_job`) per this task's execution-order ruling, because `_job_active`, `_on_disconnect` and the
    # editing commands above already call into it. The cited range in the brief (5710-5774) stops mid-body
    # of `_arm_poll` and before `_clear_job`, which `_reconcile_print_state` itself calls; the copy here
    # was extended to the end of `_clear_job` so the block is self-contained. Task 10 treats all of this as
    # already present and adds only the command wrappers, M23/M24 staging and OPENACE_JOB_MAP's staging
    # counterparts.
    def _default_job(self):
        return {"source": "default", "file": None, "config_revision": 0, "pairs": [], "active": False,
                "state": "none", "restored_from": "none"}

    def _print_state(self):
        ps = self.host.printer.lookup_object("print_stats", None)
        if ps is None:
            return None
        return ps.get_status(self.host.reactor.monotonic()).get("state")

    def _print_stats_filename(self):
        ps = self.host.printer.lookup_object("print_stats", None)
        if ps is None:
            return None
        return ps.get_status(self.host.reactor.monotonic()).get("filename")

    def _normalize_print_file(self, filename):
        """Normalize a filename so `print_stats`'s (always the relative name a print was started with)
        and a job's `file` (which can be an absolute virtual_sdcard path, e.g. one staged through M23) can
        be compared: strip a virtual_sdcard directory prefix when one is known, strip leading slashes, and
        normalize path separators so the same file compares equal however each side spelled it."""
        if not filename:
            return None
        text = str(filename).replace("\\", "/")
        vsd = self.host.printer.lookup_object("virtual_sdcard", None)
        root = getattr(vsd, "sdcard_dirname", None) if vsd is not None else None
        # Case-insensitive: Klipper opens a print file whatever the case it was asked for in, so the
        # name it then reports can differ in case from the one the job was established with. Treating
        # that as another print dropped the print's tool (review 2026-11-29).
        text = text.lower()
        if root:
            root = str(root).replace("\\", "/").rstrip("/").lower() + "/"
            if text.startswith(root):
                text = text[len(root):]
        text = text.lstrip("/")
        return os.path.normpath(text) if text else None

    def _same_print_file(self, a, b):
        return self._normalize_print_file(a) == self._normalize_print_file(b)

    def _reconcile_print_state(self):
        """print_stats emits no events, so every wrapper entry and every poll re-reads the state.

        Never during a start transaction: between the depth-0 wrapper activating the new job and the
        underlying command actually starting the print, print_stats still reports the PREVIOUS job's
        terminal state. Reconciling there - from an inner wrapper, or from a poll tick landing in a
        reactor yield - would clear the job that was just installed.
        """
        if self.host._start_in_progress:
            return
        state = self._print_state()
        if self.host.job_active:
            if state in BUSY:
                self.host._job_seen_busy = True
            if state == "paused":
                # Nothing pulls while the print is paused (vendor runout pause, the screen, a swap
                # failure): the print's unbounded feed assist goes off; the RESUME wrapper restores it.
                # Only the assist no live operation owns: a load or unload a person starts while paused
                # owns its own assist (and switches it off itself when it finishes), and this poll can
                # land in any of its yields -- stopping it there refused the person's unload
                # (TEST-01). Re-evaluated on every paused poll, so an assist an operation leaves on
                # when it ends goes off at the next poll instead of feeding without bound.
                coordinator = self.host.coordinator
                pause_ids = getattr(coordinator, "pause_assist_ids", None)
                if pause_ids is not None \
                        and not getattr(self.host, "_resuming", False) \
                        and not self.host.resume_transaction.running:
                    owner_ids = pause_ids()
                    if owner_ids:
                        if not owner_ids <= self._pause_assist_logged:
                            logging.info("openace: print paused: switching off feed assist %s",
                                         ", ".join(sorted(owner_ids)))
                            self._pause_assist_logged |= owner_ids
                        try:
                            coordinator.stop_buffers("print paused", owner_ids=owner_ids)
                        except Exception as exc:
                            logging.warning("openace: assist-off for the pause raised: %s", exc)
            else:
                # Any state but paused ends the pause these log lines belonged to.
                self._pause_assist_logged = set()
            if state == "standby" and not getattr(self.host, "_job_seen_busy", True):
                # Live 2026-09-20 (ZR-Ultra, Moonraker print/start): the wrapper activated the job and
                # returned while the vendor's start still had print_stats in standby; a reconcile 50 ms
                # later took that for "the print ended" and cleared the map, so the first T0 of the
                # running print was refused. Standby BEFORE the print was ever seen running means "not
                # started yet", not "ended" -- within a bounded grace, after which a start that never
                # ran is cleared as before.
                started_at = getattr(self.host, "_job_activated_at", None)
                grace = float(getattr(self.host.config, "start_grace_s", START_GRACE_S))
                if started_at is not None and self.host.reactor.monotonic() - started_at < grace:
                    return
                self._clear_job("print never started within %.0fs" % grace)
                return
            if state in TERMINAL:
                self._clear_job("print %s" % state)
                return
            if state in BUSY and self.host._job_established:
                # A different print started through a path openACE did not wrap (no poll tick has run
                # since, or the start bypassed every wrapper entirely) inherits the previous job's map.
                # Compare the file print_stats is actually running against the established job's file
                # BEFORE any routing decision, and fail closed on a mismatch exactly like an unannounced
                # resume: this job's map was never validated against what is printing now.
                current = self._print_stats_filename()
                established = self.host.job.get("file")
                automatic = (established is None
                             and self.host.job.get("restored_from") == "default_map")
                # An automatic default-map job that never learned its file has no map to inherit:
                # marking it again would only retire its own continuation (AUD-05 A5).
                if current is not None and not automatic and not self._same_print_file(current, established):
                    self.host._mark_unestablished(
                        state, detail="job was established for %r; printer is now printing %r"
                                      % (established, current))
            return
        if state in BUSY:
            # A print is running that no openACE start wrapper established: a vendor power-loss resume
            # (the U1 configures `power_loss_check: True`), a resume after a Klipper restart, or a start
            # path openACE does not wrap. The job map from before the restart is gone, and guessing is
            # how the wrong filament ends up in the wrong head. Fail closed instead.
            self.host._mark_unestablished(state)

    def _poll_print_state(self, eventtime):
        """Runs continuously from klippy:ready until shutdown or disconnect, whether or not a job is
        active: a print that resumed without openACE has to be noticed too, and no event announces it.
        Nothing else disarms this timer - in particular `_clear_job` does not, because a cleared job is
        exactly the state in which the next unannounced print must still be seen.

        C3 (2026-09-23): `_reconcile_print_state` yields, and a shutdown landing inside that yield cannot
        disarm this timer by setting it to NEVER -- Klipper's reactor ignores an update for the timer it is
        currently running, and the value returned here would re-arm it regardless. The stop flag is
        therefore checked on entry AND after the yield, and NEVER is returned rather than a next wake."""
        if self.host._poll_stopped:
            return self.host.reactor.NEVER
        self.host._reconcile_print_state()
        if self.host._poll_stopped:                # stopped while reconciliation was yielding
            return self.host.reactor.NEVER
        restore = getattr(self.host, "restore_dryers_after_print", None)
        if restore is not None:
            try:
                restore()                           # a dryer lowered for a print that no longer feeds
            except Exception:
                logging.exception("openace: restoring a lowered dryer failed")
        derate = getattr(self.host, "derate_dryers_for_print", None)
        if derate is not None:
            try:
                derate()                            # a print that started already loaded is capped too
            except Exception:
                logging.exception("openace: lowering a dryer for the print failed")
        return eventtime + self.host.config.job_poll_interval

    def _mark_unestablished(self, print_state, detail=None):
        """A print is running that no openACE start established a map for (a resume after a restart,
        a start path openACE does not wrap, a different file than the established job's).

        AUD-05 A5: it prints on the CURRENT default map, at once, with nothing to type. The previous
        print's map is never inherited and its continuation is retired; `OPENACE_JOB_MAP` may still
        replace this default with an explicit map while the print runs (`restored_from` "default_map")."""
        self.host.resume_transaction.begin_unestablished_job()
        if self.host.job_active:
            self.host.forget_print_tool()              # a different print took over: not its tool
        staged = self._frozen_default_job(self._print_file())
        self.host._staged = None
        self.host._job_map = staged.job_map
        self.host.job = dict(staged.job, state="established", restored_from="default_map")
        self.host.job_active = True
        self.host._job_established = True
        self.host._sync_routing()
        reason = ("openace: a print is %s but no openACE start established a job map; it uses the "
                  "current default map" % print_state)
        if detail:
            reason += " (%s)" % detail
        logging.warning(reason)

    def _require_established(self, gcmd):
        """Refuse a routed operation whose mapping nobody established.

        Reconciles synchronously first, for the same reason `_job_active` does: a resume that began since
        the last poll tick is exactly the case this guard exists for, and waiting up to `job_poll_interval`
        to notice it would leave a window where routed motion is allowed on a map openACE never validated.

        Returns True when the refusal paused the print and the caller must return rather than continue.
        C1 (2026-09-23): this guard is reached from a routed M104/M109, which arrives from the print
        stream, so raising here ended the print. The reasoning was right and the mechanism was wrong --
        refusing is correct, refusing by raising was not. The fault now goes through the one refusal
        primitive, which decides between raising, pausing and unwinding from where it actually is.
        """
        self.host._reconcile_print_state()
        if self.host.job_active and not self.host._job_established:
            return self.host._refuse(gcmd, OpenACEFault(
                ROUTING_UNKNOWN,
                "job mapping not established after restart/resume, so this tool cannot be routed",
                retry=RETRY_AFTER_FIX,
                recovery="Run OPENACE_JOB_MAP MAP=... or OPENACE_JOB_MAP DEFAULT=1, then RESUME"))
        return False

    def _stop_lifecycle_poll(self, reason):
        """Disarm the lifecycle poll. Only the lifecycle owns this timer; publication must not touch it.

        The flag is what actually stops it (C3): setting the timer to NEVER is ignored by the reactor when
        the callback is running, so the flag is set FIRST and the callback honours it after its own yield."""
        self.host._poll_stopped = True
        if self.host._poll_timer is not None:
            self.host.reactor.update_timer(self.host._poll_timer, self.host.reactor.NEVER)
        logging.info("openace: lifecycle polling stopped (%s)", reason)

    def _arm_poll(self):
        """Start the continuous poll. Called once at klippy:ready; only shutdown or disconnect stops it."""
        if self.host._poll_timer is None:
            return
        self.host._poll_stopped = False
        self.host.reactor.update_timer(self.host._poll_timer, self.host.reactor.monotonic() + self.host.config.job_poll_interval)

    def _clear_job(self, reason):
        """Reset the job context. The ONE place every clear path converges on (finished/failed poll,
        CANCEL_PRINT, a failed start, OPENACE_JOB_CLEAR, and `_activate`'s `reset=True` branch), so it is
        also the one place that pushes the clear into routing (R27): `sync_job()` bumps the routing
        revision and resets `Coordinator._head_tool`, so a sliced tool id from the job that just ended
        cannot stamp its purge provenance onto the next one."""
        # C2 (2026-09-23): the assist-off below YIELDS (it waits on the unit), so nothing destructive may
        # happen before it. Previously `_job_map`, `job_active` and `_job_established` were cleared first
        # and the rest afterwards, so a job activated during the wait came back to a torn state: active,
        # but with this teardown's empty metadata written over it. Order is now: take the closing token,
        # which blocks activation for the duration; yield; re-check we still own the teardown; only then
        # mutate. No lock is held across the yield -- the token is a refusal, not a wait.
        if self.host._job_closing is not None:
            logging.info("openace: job clear (%s) skipped; a teardown is already in flight", reason)
            return
        token = object()
        self.host._job_closing = token
        generation = self.host._job_generation
        try:
            was_active = bool(getattr(self.host, "job_active", False))
            if was_active:
                # ACE 2 feed assist is unbounded when nothing pulls the filament: never leave it running
                # once the print that needed it has ended (live incident, 2026-09-19).
                try:
                    self.host.coordinator.stop_buffers("print ended (%s)" % reason)
                except Exception as exc:
                    logging.warning("openace: assist-off at job clear failed: %s", exc)
                if self.host._job_closing is not token or self.host._job_generation != generation:
                    logging.warning("openace: job clear (%s) abandoned after assist-off; another job took "
                                    "over during the wait and its state was left untouched", reason)
                    return
            self._clear_job_state(reason)
        finally:
            if self.host._job_closing is token:
                self.host._job_closing = None

    def _clear_job_state(self, reason):
        """The destructive half of `_clear_job`, run only once the teardown is known to still be ours.
        Nothing here yields, so it cannot be interleaved with an activation."""
        if self.host.job_active:
            # What the print that is ending selected says nothing about the next print. A tool a
            # person loads between prints is kept: it is the latest selection, not another job's.
            self.host.forget_print_tool()
        self.host._job_map = None
        self.host.job_active = False
        self.host._job_established = True
        self.host._pending_fault = None      # C4: a latch belongs to the job that was running
        self.host.retire_warnings()          # and so do its console errors
        self.host.resume_transaction.clear()
        self.host.native_suspension.cancel()
        # A fault from the job that just ended must not keep being reported at the job that follows.
        # Live 2026-09-23: a print that recovered from a pause and then COMPLETED still showed "the ACE
        # stopped responding", which is exactly the kind of stale message that teaches an operator to
        # stop reading them. Clearing on a clean end only: a reset for a FAILED start keeps the reason.
        if reason in ("print complete", "print cancelled", "CANCEL_PRINT", "new start"):
            self.host.last_error = None
        self.host.job = self._default_job()
        self.host.job["config_revision"] = self.host.store.config_revision
        self.host._interrupted_start = None            # a start interrupted in the job that just ended
        self.host.expectations.clear()
        self.host._pending_temp = {}
        self.host._staged = None
        logging.info("openace: job context reset (%s)", reason)
        self.host._sync_routing()

    def _resolve_pairs(self, gcmd, pairs, what="OPENACE_MAP"):
        try:
            return JobMap.from_pairs(pairs, self.host.store.default_map, max_sliced=self.host.config.max_virtual_tools)
        except (ParseError, MapError) as e:
            raise gcmd.error("openace: %s rejected: %s" % (what, e))

    def _frozen_default_job(self, filename):
        """An ordinary start freezes the CURRENT default map, so edits are refused for the whole print and
        the print uses the snapshot it started with."""
        pairs = [[t, t] for t in sorted(self.host.store.default_map.assigned())]
        job_map = JobMap.from_pairs(pairs, self.host.store.default_map, max_sliced=self.host.config.max_virtual_tools)
        return _StagedJob(job_map, {"source": "default_frozen", "file": filename,
                                    "config_revision": self.host.store.config_revision, "pairs": pairs,
                                    "active": True},
                          pairs=None, file=filename, config_revision=self.host.store.config_revision)

    def _stage(self, gcmd, map_text, filename):
        """Parse and validate into a staged job. Raises before anything in the live state is touched."""
        if map_text is None:
            return self._frozen_default_job(filename)
        try:
            pairs = parse_openace_map(map_text)
        except ParseError as e:
            raise gcmd.error("openace: OPENACE_MAP rejected: %s" % e)
        job_map = self._resolve_pairs(gcmd, pairs)
        return self._override_job(job_map, pairs, filename)

    def _override_job(self, job_map, pairs, file):
        """Build a `_StagedJob` for an already-resolved override map. Shared by `_stage`, `cmd_JOB_MAP`
        and `_staged_for` so the "override" job-dict shape is written in exactly one place."""
        return _StagedJob(job_map, {"source": "override", "file": file,
                                    "config_revision": self.host.store.config_revision, "pairs": pairs,
                                    "active": True},
                          pairs=pairs, file=file, config_revision=self.host.store.config_revision)

    # ----------------------------------------------------------------- job-submission preflight (2026-09-22)
    TOOL_SCAN_CHUNK = 1024 * 1024      # read granularity; the whole file is scanned
    TOOL_SCAN_SECONDS = 3.0            # ... but never delay a print start by more than this

    def _job_file_path(self, filename):
        """The sliced file on disk, when it can be found without touching the SD state."""
        vsd = self.host.printer.lookup_object("virtual_sdcard", None)
        root = getattr(vsd, "sdcard_dirname", None)
        for candidate in ([filename] if filename and os.path.isabs(filename) else []) + \
                ([os.path.join(root, filename.lstrip("/"))] if filename and root else []):
            if candidate and os.path.isfile(candidate):
                return candidate
        return None

    def _scan_file_tools(self, path):
        """Every sliced tool the file references: its start line's initial tool, and every `T<n>`.

        The WHOLE file is scanned, not a prefix (operator, 2026-09-23: "it would be better if we could
        pre-check that all tools and slots are loaded and ready before printing"). Slicers do not declare
        their tools in a header -- the profile arrays near the top describe every CONFIGURED filament,
        not the ones this plate uses -- so the T commands themselves are the only honest source, and they
        are spread through the file.

        Reading stops at a wall-clock budget rather than a byte count, because what matters is not
        delaying a print start, and a fast disk should not be punished for a big file. `complete` says
        whether the whole file was actually read; the preflight reports that rather than implying a
        check it did not finish. Nothing here executes a macro or moves the SD position.
        """
        tools, complete = set(), False
        adapter = self.host.adapter
        macros = [str(n) for n in (getattr(adapter, "VENDOR_START_MACROS", ()) or ())]
        param = str(getattr(adapter, "INITIAL_TOOL_PARAM", "INITIAL_TOOL"))
        # X3 (2026-09-23): the start macro's NAME and its initial-tool PARAMETER are the target's, not
        # the general model's. Hardcoding them meant a printer whose start macro is named differently
        # lost this coverage SILENTLY -- no error, just a weaker preflight.
        start_patterns = [re.compile(r"^\s*%s\b[^\n]*?\b%s=(\d+)" % (re.escape(m), re.escape(param)),
                                     re.M | re.I) for m in macros]
        tool_pattern = re.compile(r"^\s*T(\d+)\b", re.M)
        deadline = self.host.reactor.monotonic() + self.TOOL_SCAN_SECONDS
        try:
            with open(path, "rb") as fh:
                carry = ""
                while True:
                    chunk = fh.read(self.TOOL_SCAN_CHUNK)
                    if not chunk:
                        complete = True
                        break
                    text = carry + chunk.decode("utf-8", "replace")
                    # Keep the last partial line so a command split across a chunk boundary is not lost.
                    cut = text.rfind("\n") + 1
                    carry, text = text[cut:], text[:cut] if cut else text
                    for m in tool_pattern.finditer(text):
                        tools.add(int(m.group(1)))
                    for pattern in start_patterns:
                        for m in pattern.finditer(text):
                            tools.add(int(m.group(1)))
                    if self.host.reactor.monotonic() > deadline:
                        logging.info("openace: job preflight: stopped scanning %s after %.1fs; tools "
                                     "referenced later in the file were not checked",
                                     path, self.TOOL_SCAN_SECONDS)
                        break
                if carry:
                    for m in tool_pattern.finditer(carry + "\n"):
                        tools.add(int(m.group(1)))
        except OSError as exc:
            logging.info("openace: job preflight: could not read %s: %s", path, exc)
            return tools, False
        return tools, complete

    def _preflight_job(self, gcmd, staged, filename):
        """Refuse a print start whose mapped tools could not be selected, BEFORE the vendor start runs
        (live 2026-09-22: a refused T0 inside START_PRINT could not be paused and the print died).
        Non-moving, action-specific checks per destination; every problem is listed in one message.
        The tools checked are the explicit map pairs plus what the file's first megabyte references;
        what could not be checked is said so."""
        coordinator = self.host.coordinator
        if coordinator is None or staged is None or staged.job_map is None:
            return
        # Edits replace the store's immutable maps/identities. Submission must see
        # a correction immediately, without a SELECT or RECOVER in between.
        if self.host.routing is not None:
            self.host.routing.refresh()
        tools = set(int(s) for s, _v in (staged.pairs or []))
        path = self._job_file_path(filename)
        complete = False
        if path is not None:
            found, complete = self._scan_file_tools(path)
            tools |= found
        problems = []
        checked = []
        if self.host.operation is not None:
            problems.append("%s is in progress; wait for it to finish" % self.host.operation)
        for tool in sorted(tools):
            d = staged.job_map.resolve(tool)
            if d is None:
                problems.append("T%d is unassigned" % tool)
                continue
            checked.append(tool)
            blocked = self.host._unit_blocked(d)
            if blocked:
                problems.append("T%d -> %s: %s" % (tool, d, blocked.replace("openace: ", "")))
                continue
            # Temperature from the destination's filament identity. The proposed job's slicer
            # expectations are not known at submission (they arrive with the print), and the previous
            # job's must not be used, so an identity without a temperature is a problem to fix first.
            ident = self.host.store.identities.get(d.head if d.is_direct else "%s:%d" % (d.unit, d.slot))
            temp = float(ident.nozzle_temp) if ident is not None and ident.nozzle_temp else 0.0
            try:
                for p in coordinator.preflight_destination(d, temp):
                    problems.append("T%d -> %s: %s" % (tool, d, p))
            except Exception as exc:
                problems.append("T%d -> %s: preflight raised %s" % (tool, d, exc))
        if problems:
            raise gcmd.error(summarise_problems("the print cannot start", problems))
        note = ("tools %s checked" % ", ".join("T%d" % t for t in checked)) if checked else "no tools could be checked"
        if path is None:
            note += "; the file could not be read, so only the map's own tools were checked"
        elif not complete:
            note += "; the file was too large to finish scanning in %.0fs, so tools first used " \
                    "later in it were not checked" % self.TOOL_SCAN_SECONDS
        gcmd.respond_info("openace: start preflight: %s" % note)

    def _selected_file(self):
        vsd = self.host.printer.lookup_object("virtual_sdcard", None)
        return vsd.get_status(self.host.reactor.monotonic()).get("file_path") if vsd is not None else None

    def _print_file(self):
        """The filename status should carry: `print_stats`'s, falling back to `virtual_sdcard`'s selection
        when `print_stats` has none (e.g. a file only just selected, or a stub in the harness)."""
        ps = self.host.printer.lookup_object("print_stats", None)
        if ps is not None:
            filename = ps.get_status(self.host.reactor.monotonic()).get("filename")
            if filename:
                return filename
        return self._selected_file()

    def _refuse_if_busy(self, gcmd):
        if not self.host.job_active:
            return
        state = self._print_state()                       # read once: lookup_object + get_status each call
        if state in BUSY:
            raise gcmd.error("openace: a job is already active (printer reports %s); openACE will not replace "
                             "the active job map. Cancel the print or run OPENACE_JOB_CLEAR FORCE=1 when idle."
                             % state)

    def _activate(self, staged, reset=True):
        """Install a staged job as the live one. `staged` must be a fully-resolved job (never an M23
        selection stub, which carries `job_map=None`/`job=None`) -- `_staged_for` always replaces a
        selection stub with a real staged job before this is called.

        `reset=False` is for `OPENACE_JOB_MAP`: it establishes a map for a print that is ALREADY running,
        so it skips only the parts of `_clear_job`'s "new start" reset that belong to that running print
        -- the slicer expectations and pending temperatures. `self.host._staged` (a leftover M23 selection
        stage) is always dropped either way: a stage sitting next to an established job is never valid.
        """
        assert staged.job_map is not None and staged.job is not None, \
            "openace: _activate() requires a fully-staged job, not a selection stage"
        # C2: a teardown in flight is yielding on assist-off and will mutate shared job state when it
        # resumes. Starting a job underneath it is what produced the torn state, so it is refused rather
        # than waited on -- the caller (M24, or a start) can retry once the previous print has let go.
        if self.host._job_closing is not None:
            raise self.host.gcode.error("openace: the previous job is still shutting down feed assist; "
                                        "retry in a moment")
        adoption = self.host.resume_transaction.adoption_context() if not reset else None
        if reset:
            self._clear_job("new start")           # syncs routing itself (R27); see _clear_job
        else:
            self.host._staged = None
            self.host._sync_routing()              # OPENACE_JOB_MAP on a running print: same seam (R27)
        self.host._job_map = staged.job_map
        self.host.job = dict(staged.job)
        self.host.job.setdefault("state", "established")
        self.host.job.setdefault("restored_from", "none")
        self.host.job_active = True
        self.host._job_established = True
        # `reset=False` (OPENACE_JOB_MAP) establishes a map for a print already running: it has been
        # seen busy by definition. A new start has not, until print_stats says so.
        self.host._job_seen_busy = not reset
        self.host._job_activated_at = self.host.reactor.monotonic()
        self.host._job_generation += 1          # C2: lets a teardown notice it no longer owns the job
        self.host.resume_transaction.adopt_job(adoption)
        self._purge_matrix_from_file()

    def _purge_matrix_from_file(self):
        """Operator (2026-09-20): a print that declares no PURGE_VOLUMES still carries Orca's
        `flush_volumes_matrix` in its gcode header. Read it (from the file's tail, where the settings
        block lives), with the print's filaments (PURGE-02: the coordinator finds the head's last
        filament among them). PURGE-03: one block per extruder, values as written; a matrix that
        cannot be used posts one console line and the print goes on with openACE's colour rule."""
        holder = getattr(self.host, "expectations", None)
        exps = getattr(holder, "exps", holder)          # SlicerExpectations wraps the ExpectationSet
        if exps is None or not hasattr(exps, "set_flush_table"):
            logging.info("openace: purge matrix: no expectation set to fill")
            return
        if getattr(exps, "_purge", None) is not None:
            logging.info("openace: purge matrix already declared for this job; header not read")
            return
        path = None
        try:
            path = self._selected_file()
        except Exception:
            path = None
        if not path or not os.path.isfile(path):
            # virtual_sdcard may not report its path yet at activation (live 2026-09-20): fall back
            # to the job's filename under virtual_sdcard's gcode directory.
            name = (self.host.job or {}).get("file") if isinstance(getattr(self.host, "job", None), dict) else None
            vsd = self.host.printer.lookup_object("virtual_sdcard", None)
            root = getattr(vsd, "sdcard_dirname", None)
            if name and root:
                candidate = os.path.join(root, name.lstrip("/"))
                if os.path.isfile(candidate):
                    path = candidate
        if not path or not os.path.isfile(path):
            logging.info("openace: purge matrix: no readable print file (%r)", path)
            return
        try:
            size = os.path.getsize(path)
            with open(path, "rb") as fh:
                fh.seek(max(0, size - 512 * 1024))
                text = fh.read().decode("utf-8", "replace")
        except OSError as exc:
            logging.warning("openace: could not read %s for its flush matrix: %s", path, exc)
            return
        try:
            table, why = parse_orca_flush_header(text)
        except Exception as exc:                        # never halt a print over its header
            logging.exception("openace: purge matrix: header parse failed")
            table, why = None, "unexpected header (%s)" % exc
        filaments = parse_orca_filaments(text)
        # PURGE-02: the table and the print's filaments belong to this job's expectations, so a later
        # job never inherits them; the table is read by the head's filament (coordinator).
        exps.set_flush_table(table)
        if filaments is not None:
            exps.set_print_filaments(filaments)
        if table is None:
            name = os.path.basename(path)
            if why is None:
                logging.info("openace: purge matrix: %s has no flush_volumes_matrix; loads use the "
                             "colour/material rule", name)
                return
            note = ("openACE: this print's purge table could not be read (%s); tool changes use "
                    "openACE's colour rule." % why)
            logging.warning("openace: purge matrix: %s: %s", name, why)
            gcode = getattr(self.host, "gcode", None)
            if gcode is not None:
                try:
                    gcode.respond_info(note)
                except Exception:
                    logging.exception("openace: purge matrix: console note failed")
            return
        logging.info("openace: purge matrix: %d block(s) of %dx%d read from %s; extruders %s; tools %s; "
                     "filaments %s", len(table.blocks), table.filaments, table.filaments,
                     os.path.basename(path), list(table.extruder_of), list(table.tool_of), filaments)

    def _install_lifecycle_hooks(self):
        """Wrap every start command, M23, M24 and CANCEL_PRINT, then arm the continuous
        print-state poll. Called once from `_on_ready`."""
        self._install_pause_entries()
        for name in self.host.adapter.VENDOR_START_COMMANDS:
            prev = self.host.gcode.register_command(name, None)
            if prev is None:
                logging.info("openace: %s is not registered; no start wrapper installed for it", name)
                continue
            self.host.gcode.register_command(name, self._make_start_wrapper(name, prev),
                                        desc="openACE-wrapped %s" % name)
        prev_m23 = self.host.gcode.register_command("M23", None)
        if prev_m23 is not None:
            self.host.gcode.register_command("M23", self._make_m23_wrapper(prev_m23), desc="openACE-wrapped M23")
        prev_m24 = self.host.gcode.register_command("M24", None)
        if prev_m24 is not None:
            self.host.gcode.register_command("M24", self._make_m24_wrapper(prev_m24), desc="openACE-wrapped M24")
        prev_resume = self.host.gcode.register_command("RESUME", None)
        self._resume_registered = prev_resume is not None
        if prev_resume is not None:
            def resume(gcmd, _prev=prev_resume):
                # Operator (2026-09-20): the touchscreen's resume must work after ANY openACE pause.
                # In order: bring a disconnected unit back, resolve its obligations and reconcile the
                # heads, reload the active head if the filament is gone, redo a pending swap, and only
                # then run the vendor's RESUME. Anything that fails leaves the print paused with a
                # message; nothing here ends the print.
                host = self.host
                return host.resume_transaction.run(gcmd, _prev)
            self.host.gcode.register_command("RESUME", resume, desc="openACE-wrapped RESUME")
        for name in self._native_aliases("resume"):
            previous = self.host.gcode.register_command(name, None)
            if previous is not None:
                def release(gcmd, _prev=previous):
                    # An old vendor handoff cannot recreate a cancelled job
                    # from print_stats that has not caught up with cleanup.
                    if self.host.resume_transaction.running:
                        if self.host.resume_transaction.native_release_allowed(gcmd):
                            return _prev(gcmd)
                        return None
                    self._reconcile_print_state()
                    if self.host.job_active:
                        # Sent by a person or a front end: the same transaction RESUME runs.
                        return self.host.resume_transaction.request(gcmd, _prev)
                    if self.host.resume_transaction.native_release_allowed(gcmd):
                        return _prev(gcmd)
                self.host.gcode.register_command(name, release, desc="openACE-guarded native resume")
        prev_cancel = self.host.gcode.register_command("CANCEL_PRINT", None)
        if prev_cancel is not None:
            def cancel(gcmd, _prev=prev_cancel):
                # Reconciles at entry like every other wrapper, then holds the same transaction
                # suppression a start does across the vendor handler: a real CANCEL_PRINT macro (Fluidd's,
                # typically) does retracts and filament handling that yield to the reactor while
                # print_stats still reports printing/paused, and a poll tick landing in that window must
                # not fabricate an `unestablished` job out from under a cancel still in progress. The job
                # is cleared only after the vendor handler returns (or raises), in the same `finally` that
                # releases the suppression -- a cancel always drops the job, success or not.
                #
                # `_job_depth` is bracketed too, exactly symmetric with the start wrapper: only the
                # OUTERMOST wrapper (depth 0) owns `_start_in_progress` and clears the job. If the vendor
                # CANCEL_PRINT handler itself issues a wrapped start command (a cancel macro that
                # re-selects and restarts), or a start wrapper's vendor handler issues a nested
                # CANCEL_PRINT, the inner wrapper sees depth > 0 and passes straight through instead of
                # releasing the outer transaction's suppression or clearing the job the outer wrapper owns.
                depth = self.host._job_depth
                if depth == 0:
                    self.host._reconcile_print_state()
                    self.host._start_in_progress = True
                    # A cancel must reach the hardware, not just the bookkeeping: stop whatever tool
                    # change is in flight before the vendor macro starts its own retracts (R3-amended).
                    self.host.abort_operation("CANCEL_PRINT")
                self.host._job_depth += 1
                try:
                    return _prev(gcmd)
                finally:
                    self.host._job_depth -= 1
                    if depth == 0:
                        self.host._start_in_progress = False
                        self._clear_job("CANCEL_PRINT")
            self.host.gcode.register_command("CANCEL_PRINT", cancel, desc="openACE-wrapped CANCEL_PRINT")
        if self.host._poll_timer is None:
            self.host._poll_timer = self.host.reactor.register_timer(self._poll_print_state, self.host.reactor.NEVER)
        self._arm_poll()

    def _make_start_wrapper(self, name, prev):
        def handler(gcmd):
            depth = self.host._job_depth
            if depth == 0:
                # Reconcile ONCE, before anything is staged, then suppress reconciliation for the whole
                # transaction (inner wrappers and poll ticks alike) until the outermost wrapper returns.
                self.host._reconcile_print_state()
            self.host._job_depth += 1
            try:
                if depth > 0:
                    return prev(gcmd)                   # a nested wrapper never re-stages the job
                self.host._start_in_progress = True
                self._refuse_if_busy(gcmd)
                params = dict(gcmd.get_command_parameters())
                map_text = params.pop("OPENACE_MAP", None)
                for k in [k for k in params if k.startswith("OPENACE_")]:
                    params.pop(k)
                staged = self._stage(gcmd, map_text, params.get("FILENAME"))
                self._preflight_job(gcmd, staged, params.get("FILENAME"))
                try:
                    line = serialize_extended_params(name, params)
                except ParamError as e:
                    raise gcmd.error("openace: cannot forward %s: %s" % (name, e))
                self._activate(staged)
                try:
                    return prev(self.host.gcode.create_gcode_command(name, line, params))
                except Exception:
                    self._clear_job("start failed")
                    raise
            finally:
                self.host._job_depth -= 1
                if depth == 0:
                    self.host._start_in_progress = False
                    self._note_start_state()
        return handler

    def _note_start_state(self):
        """At the end of a start transaction: if the underlying start already reports the print
        running, the job has been seen busy and a later standby is a real end."""
        try:
            if self.host.job_active and self._print_state() in BUSY:
                self.host._job_seen_busy = True
        except Exception:
            pass

    def _make_m23_wrapper(self, prev):
        def handler(gcmd):
            self.host._reconcile_print_state()
            if self.host._job_depth > 0:
                return prev(gcmd)
            self._refuse_if_busy(gcmd)
            raw = gcmd.get_raw_command_parameters()
            remainder, tokens = strip_openace_tokens(raw)
            map_text = tokens.get("OPENACE_MAP")
            # Validate the proposed map BEFORE forwarding: a rejected map must not change the selected file.
            pairs = None
            if map_text is not None:
                try:
                    pairs = parse_openace_map(map_text)
                except ParseError as e:
                    raise gcmd.error("openace: OPENACE_MAP rejected: %s" % e)
                self._resolve_pairs(gcmd, pairs)
            # M23's filename IS the raw remainder (virtual_sdcard.cmd_M23), so it is forwarded byte-for-byte.
            line = "M23" + ((" " + remainder) if remainder else "")
            result = prev(self.host.gcode.create_gcode_command("M23", line, {}))
            # Only a SUCCESSFUL selection produces a stage, and it is bound to the file the printer
            # actually selected, not to the text we were handed.
            selected = self._selected_file()
            self.host._staged = _StagedJob(None, None, pairs=pairs, file=selected,
                                      config_revision=self.host.store.config_revision)
            return result
        return handler

    def _make_m24_wrapper(self, prev):
        def handler(gcmd):
            if self.host.resume_transaction.running:
                if self.host.resume_transaction.native_release_allowed(gcmd):
                    return prev(gcmd)
                return None
            self.host._reconcile_print_state()
            if (self.host._job_depth > 0 and not self.host.resume_transaction.running
                    and self.host.resume_transaction.pending is None):
                return prev(gcmd)                        # deliberate new-start dispatch
            if self.host.job_active or self.host.resume_transaction.running:
                # Not the transaction's own release (handled above): a person or a front end sent
                # M24 on an active job. It runs the same transaction RESUME runs.
                return self.host.resume_transaction.request(
                    gcmd, prev, getattr(self, "_resume_registered", True))
            selected = self._selected_file()
            if selected is None:
                return prev(gcmd)
            self.host._start_in_progress = True
            self.host._job_depth += 1                          # M24-as-start is a start: the depth counter
            try:                                           # should agree with the other start wrappers
                stage_before = self.host._staged
                staged = self._staged_for(gcmd, selected)
                try:
                    self._preflight_job(gcmd, staged, selected)
                except Exception:
                    self.host._staged = stage_before          # a refused M24 keeps the M23 stage for the retry
                    raise
                self._activate(staged)
                try:
                    return prev(gcmd)
                except Exception:
                    self._clear_job("start failed")
                    raise
            finally:
                self.host._job_depth -= 1
                self.host._start_in_progress = False
                self._note_start_state()
        return handler

    def _native_aliases(self, command):
        """Klipper's config declares the renamed handler; never guess vendor names."""
        configfile = self.host.printer.lookup_object("configfile", None)
        settings = configfile.get_status(self.host.reactor.monotonic()).get("settings", {}) if configfile else {}
        alias = settings.get("gcode_macro " + command, {}).get("rename_existing")
        if alias and str(alias).strip().upper() != command.upper():
            return (str(alias).strip().upper(),)
        return ()

    def _install_pause_entries(self):
        for name in ("PAUSE", "M25") + self._native_aliases("pause"):
            previous = self.host.gcode.register_command(name, None)
            if previous is None:
                continue
            def pause(gcmd, _prev=previous, _name=name):
                if self.host.resume_transaction.pause_dispatch_current():
                    return _prev(gcmd)
                self._reconcile_print_state()
                if not self.host.job_active:
                    return _prev(gcmd)
                return self.host.pause_print(gcmd, _name)
            self.host.gcode.register_command(name, pause, desc="openACE-owned print pause")

    def _staged_for(self, gcmd, selected):
        """Turn an M23 stage into a job for THIS start, or fall back to an ordinary start.

        Two things can have changed since the file was selected: the selection itself (another M23, or a
        different path), and the configuration the map resolved against. A stage for a different file is
        discarded with a warning; a stage whose map no longer resolves refuses the start outright, because
        silently printing with the previous destinations is the failure this guards against.
        """
        staged = self.host._staged
        if staged is None:
            return self._frozen_default_job(selected)
        if staged.file != selected:
            logging.warning("openace: discarding the job staged for %r; %r is selected now",
                            staged.file, selected)
            gcmd.respond_info("openace: the staged map was for %r but %r is selected; starting with the "
                              "current default map" % (staged.file, selected))
            self.host._staged = None
            return self._frozen_default_job(selected)
        if staged.pairs is None:
            self.host._staged = None
            return self._frozen_default_job(selected)
        if staged.config_revision != self.host.store.config_revision:
            logging.info("openace: re-resolving the staged map against configuration revision %d (staged at %d)",
                         self.host.store.config_revision, staged.config_revision)
        try:
            job_map = self._resolve_pairs(gcmd, staged.pairs, what="the map staged by M23")
        except Exception as e:
            # Keep the stage and remember why. Every further M24 refuses the same way until the map
            # resolves again or the stage is replaced or cleared deliberately.
            staged.blocked_reason = str(e)
            raise
        staged.blocked_reason = None
        self.host._staged = None
        return self._override_job(job_map, staged.pairs, selected)

    def cmd_JOB_MAP(self, gcmd):
        """Establish a job map for a print openACE did not start.

        Its whole scope is the `unestablished` state: a print observed running with no map behind it. It
        is not a way to set a map before starting (use OPENACE_MAP on the start command) and not a way to
        change one mid-print (a job map is frozen for the print's duration), so it refuses when the
        printer is idle and when the job is already established.
        """
        params = gcmd.get_command_parameters()
        has_map = "MAP" in params
        has_default = "DEFAULT" in params
        if has_default and str(params["DEFAULT"]).strip() != "1":
            raise gcmd.error("openace: DEFAULT takes only the literal value 1 (DEFAULT=1); got %r"
                             % params["DEFAULT"])
        if has_map == has_default:
            raise gcmd.error("openace: give exactly one of MAP=\"[[sliced,virtual],...]\" or DEFAULT=1")
        self.host._reconcile_print_state()
        if not self.host.job_active:
            raise gcmd.error("openace: no active print to establish a map for; a start command's "
                             "OPENACE_MAP sets the map for a print openACE starts")
        if self.host._job_established and self.host.job.get("restored_from") != "default_map":
            raise gcmd.error("openace: this job's map is already established and is frozen for the print's "
                             "duration; use OPENACE_JOB_CLEAR after the print if you need to change it")
        # This establishes a map for a print that is ALREADY RUNNING (the whole point of `unestablished`);
        # it must not disturb the running print's slicer expectations or pending-temperature state, so it
        # activates with reset=False rather than going through the "new start" reset `_activate` normally
        # opens with.
        filename = self._print_file()
        if has_default:
            staged = self._frozen_default_job(filename)
        else:
            try:
                pairs = parse_openace_map(gcmd.get("MAP"))
            except ParseError as e:
                raise gcmd.error("openace: MAP rejected: %s" % e)
            job_map = self._resolve_pairs(gcmd, pairs, what="MAP")
            staged = self._override_job(job_map, pairs, filename)
        self._activate(staged, reset=False)
        self.host.job["state"] = "established"
        self.host.job["restored_from"] = "OPENACE_JOB_MAP"
        self.host.last_error = None
        gcmd.respond_info("openace: job map established from %s" % ("the current default map" if has_default
                                                                    else "the supplied map"))

    def cmd_JOB_CLEAR(self, gcmd):
        """Drop the established job map. FORCE=1 only overrides "job active but the printer is idle" (e.g.
        an unestablished job noticed after the print already finished) -- it never overrides a printer that
        is currently printing/paused, because that would discard the only record of what was validated
        while routed motion could still be relying on it (rule 11)."""
        self.host._reconcile_print_state()
        if self.host.job_active:
            state = self._print_state()
            printing = state in BUSY
            if not gcmd.get_int("FORCE", 0) or printing:
                raise gcmd.error("openace: a job map is active%s; finish or cancel the print, or repeat with "
                                 "FORCE=1 once the printer reports it is not printing"
                                 % (" and the printer reports %s" % state if printing else ""))
        self._clear_job("OPENACE_JOB_CLEAR")
        gcmd.respond_info("openace: job map cleared")
