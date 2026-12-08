"""Finite feed probes and observed rollback for the selection coordinator.

A timeout is an unsuccessful probe, not a located obstruction. Parent owns topology,
reservations, the overall deadline and which source to try next. No telemetry polling.
"""
import copy
import logging
import math

from .wording import retry_words
from ..interfaces.types import AssistUse, EventKind, FailureClass, slot_presence_refusal
from ..model.lane_data import identity_key
from .edge_feed import MotionProgress, UNREADABLE_SETTLE_S
from .typed_failure import (OutcomeClass as C, TELEMETRY_CAUSES, TypedFailure, classes_of, shortfall,
                            slot_presence_failure)
from .operations import Commit
from .unit_caps import assist_probe_travel, assist_required_while_loading, measures_travel
from .observations import move_counts


# How often a running feed slice asks the unit whether the filament is still moving.
STALL_POLL_S=1.0
# The watched travel replaces the stop-time count only when it is clearly more (the two are read at
# different moments, so they never agree to the millimetre).
WATCHED_TRAVEL_MARGIN_MM=20.0


class AdaptiveSwapMixin:
    def _adaptive_freeze(self, d):
        unit = self.units[d.unit]
        return {'session': unit.snapshot().session, 'unit_identity': self._unit_identity(unit),
                'printer_session': self.printer.snapshot().session,
                'identity': self.identities.get(identity_key(d)),
                'configuration_revision': getattr(self, 'configuration_revision', 0), 'driver': unit}

    def _adaptive_guard(self, d, op, frozen, clear=False, settle=False, require_park=True, reread=False):
        """'' or a TypedFailure (track 1, I3): callers decide on its classes, never its text.

        `reread` (I5, review F8): only where nothing of this source is moving -- before a probe's first
        command, or after its confirmed stop -- an unreadable inlet gets ONE re-read after a bounded
        settle, and the whole guard runs again across that wait. Motion never continues on None."""
        why = self._closed(op)    # I4: a finished operation issues nothing, not even a barrier
        if why:
            return why
        if settle:
            barrier = getattr(self.printer, 'settle_motion', None)
            if barrier is None:
                self.operation_manager.ensure(op).hold_motion(
                    op+':adaptive:barrier', 'no printer motion barrier')
                return TypedFailure({C.TARGET_ACTION_FAILED}, 'no printer motion barrier')
            try:
                ok, why = barrier()
            except Exception as exc:
                ok, why = False, str(exc)
            if not ok:
                self.operation_manager.ensure(op).hold_motion(op+':adaptive:barrier', why)
                return TypedFailure({C.TARGET_ACTION_FAILED}, 'printer motion barrier unconfirmed: '+why)
            why = self._closed(op)    # the barrier pumps the reactor: a callback abort may have run
            if why:
                return why
        if self._aborting(op):
            return TypedFailure({C.OPERATOR_ABORT}, 'aborted: '+self._aborting(op))
        unit = self.units.get(d.unit)
        if unit is None or unit is not frozen.get('driver', unit):
            return TypedFailure({C.SESSION_OR_DEVICE_CHANGED}, 'source driver changed')
        us, ps = unit.snapshot(), self.printer.snapshot()
        if (not us.connected or us.session != frozen['session'] or us.fault
                or self._unit_identity(unit) != frozen['unit_identity']):
            return TypedFailure({C.SESSION_OR_DEVICE_CHANGED} | ({C.DEVICE_ERROR} if us.fault else set()),
                                'source disconnected or session/identity/fault changed')
        if (self.topology.head_for_slot(d.unit, d.slot) != d.head
                or self.identities.get(identity_key(d)) != frozen['identity']
                or getattr(self, 'configuration_revision', 0) != frozen.get('configuration_revision', 0)):
            return TypedFailure({C.SESSION_OR_DEVICE_CHANGED}, 'source wiring/configuration/filament identity changed')
        why = self._unit_stop_refusal(d.unit)
        if why:
            return TypedFailure({C.STOP_UNCONFIRMED}, why)
        why = slot_presence_failure(d.unit, d.slot, us.slots)
        if why:
            return why
        if ps.session != frozen['printer_session'] or ps.active_head != d.head or not ps.mounted.get(d.head,False):
            return TypedFailure({C.SESSION_OR_DEVICE_CHANGED}, 'head session or mounted state changed')
        park = getattr(self.printer, 'at_park', None)
        # A head openACE itself moved to an alternate feed position is where it should be: the feed and
        # its pull-back run there (live 2026-11-27: every pull-back at the right-side position was
        # refused with "head not verified at purge position", leaving 1.7 m out).
        if getattr(self, '_feed_at', {}).get(d.head, 0):
            require_park = False
        if require_park and (park is None or not park(d.head)[0]):
            return TypedFailure({C.TARGET_ACTION_FAILED}, 'head not verified at purge position')
        caps = self.printer.capabilities().heads[d.head]
        if not caps.toolhead_sensor:
            return TypedFailure({C.INTERNAL_ERROR}, 'qualified inlet sensor required')
        present = self._presence(d.head,caps)
        if present is None and reread:
            self._settle(self._arm(lambda _e: False, UNREADABLE_SETTLE_S, op+':adaptive:inlet_reread'))
            return self._adaptive_guard(d, op, frozen, clear=clear, settle=settle, require_park=require_park)
        if present is None or (clear and present is not False):
            return TypedFailure({C.SENSOR_UNREADABLE if present is None else C.INSPECT}, 'inlet unavailable or not clear')
        return ''

    def _adaptive_event(self, ev, driver=None):
        watch = getattr(self, '_adaptive_watch', None)
        if not watch or not watch['active']:
            return
        if driver is not None and (watch['unit'] is not driver or self.units.get(driver.unit_id) is not driver):
            return
        if (ev.source=='printer' and ev.session==watch['printer_session'] and ev.seq>watch['printer_seq']
                and ev.kind==EventKind.SENSOR_CHANGED and ev.data.get('head')==watch['d'].head
                and ev.data.get('present') is True):
            watch['arrived']=True
            self._adaptive_stop_now(watch,'inlet arrival')
        elif (ev.source==watch['d'].unit and ev.session==watch['session'] and
              (ev.kind==EventKind.CONNECTION_LOST or
               (ev.kind==EventKind.MOTION_FAULT and ev.op_id==watch['sub']))):
            watch['failure']=str(ev.data.get('reason',ev.kind))
            self._adaptive_stop_now(watch,'source fault')

    def _adaptive_stop_now(self, watch, reason):
        if not watch['active'] or watch['stopped']:
            return
        watch['stopped']=True
        watch['stop_reason']=reason
        watch['owner'].edge_stop_issued=True
        try:
            watch['unit'].cancel_pending(watch['owner'].owner_id)
            ticket = self.motion_executor.begin_stop(
                watch['unit'], watch['d'].slot, watch['sub']+':urgent-stop',
                timeout_s=self.config.stop_confirm_s)
            self._edge_stops = getattr(self, '_edge_stops', {})
            self._edge_stops[watch['owner'].owner_id] = ticket
            if not ticket.accepted:
                self._mark_stop_pending(watch['d'].unit, watch['op'], watch['d'].slot)
        except Exception:
            self._mark_stop_pending(watch['d'].unit, watch['op'], watch['d'].slot)

    def _adaptive_observation(self,d,sub,frozen,assist,requested=None):
        """(travel_mm, why, record) for move `sub`: the unit's own verdict on THIS move's travel. The
        unit checked the reading's integrity; the direction is the only thing asked here, because the
        adaptive flow's arithmetic depends on it."""
        travel,why,observation=self._measured_travel(d.unit,frozen['session'],sub)
        record=self._observation_record(observation)
        if why:
            return None,why,record
        if (assist and travel<0) or (not assist and travel>0):
            return None,'wrong telemetry direction',record
        return travel,'',record

    def _adaptive_counts(self, d, sub, frozen):
        """RB-34: the MoveCounts (lo, hi, decoder, motor, decoder_usable) of move `sub`, or None."""
        return move_counts(self._observation(d.unit, frozen['session'], sub))

    @staticmethod
    def _counts_fields(counts, travel):
        """RB-34 result fields of one measured move: `actual_mm` the smaller usable count (lo), `high_mm` the
        larger (hi), the raw encoder and motor magnitudes (None when not reported), and whether the encoder
        count was usable (False: no filament evidence)."""
        if counts is None:
            value = abs(float(travel))
            return dict(actual_mm=value, high_mm=value, decoder_mm=value, motor_mm=None, decoder_usable=True)
        return dict(actual_mm=counts.lo, high_mm=counts.hi,
                    decoder_mm=abs(counts.decoder) if counts.decoder is not None else None,
                    motor_mm=counts.motor, decoder_usable=counts.decoder_usable)

    def _adaptive_assist_probe(self,d,op,index,time_s=20,frozen=None,require_park=True,**_ignored):
        """Operator's probe: the ACE's own auto-advance (feed assist). It pushes until the filament
        meets resistance and then holds -- no grinding -- so one host-timed slice, a confirmed stop and
        the slice's encoder travel tell arrival (inlet edge), contact (no travel) or free progress."""
        sub='%s:adaptive:%s:probe:start' % (op,index)
        result={'arrived':False,'contact':False,'travel_mm':None,'reason':'','sub':sub,'telemetry':None}
        if (isinstance(time_s,bool) or not isinstance(time_s,(int,float)) or not math.isfinite(time_s)
                or not 0<time_s<=240):
            result['reason']='probe host deadline must be finite in (0,240] seconds'
            return result
        frozen=frozen or self._adaptive_freeze(d)
        unit=self.units[d.unit]
        why=self._adaptive_guard(d,op,frozen,clear=True,settle=True,require_park=require_park,reread=True)
        if not why and (not self._buffer_mode(unit) or not assist_required_while_loading(unit)):
            why='ACE2 buffer assist required'
        if not why:
            why=self._buffer_preflight(d)
        if not why and not assist_probe_travel(unit):
            why='assist probe travel is not qualified; use finite-feed probing'
        if not why and d.head in self.buffer_owners:
            why='previous assist owner remains'
        if why:
            result['reason']=why
            return result
        ps,us=self.printer.snapshot(),unit.snapshot()
        started=self.clock.now()
        owner=self.buffer_owners.create(
            owner_id=self._op('buffer'),abort_scope=op,head=d.head,unit=d.unit,slot=d.slot,
            session=us.session,state='starting',reason='',destination=d,
            mode='buffer',direction='feed',regulation='buffer regulated; no distance bound')
        owner_operation=self.operation_manager.ensure(owner.owner_id,None,'assist')
        owner_operation.track_slot(d.unit,d.slot)
        parent_operation=self.operation_manager.handle(op)
        if parent_operation is not None:
            parent_operation.track_slot(d.unit,d.slot)
        sub=owner.owner_id+':start'
        result['sub']=sub
        watch=dict(active=True,stopped=False,arrived=False,failure='',unit=unit,d=d,owner=owner,op=op,sub=sub,
                   printer_session=ps.session,printer_seq=ps.seq,session=us.session)
        self._adaptive_watch=watch
        if not getattr(self,'_adaptive_printer_subscribed',False):
            self.printer.subscribe(self._adaptive_event)
            self._adaptive_printer_subscribed=True
        subscriptions=getattr(self,'_adaptive_subscriptions',None)
        if subscriptions is None:
            subscriptions=self._adaptive_subscriptions={}
        if subscriptions.get(d.unit) is not unit:
            unit.subscribe(lambda ev,driver=unit:self._adaptive_event(ev,driver))
            subscriptions[d.unit]=unit
        inlet=self._arm(lambda e:e.source=='printer' and e.session==ps.session and e.seq>ps.seq
                        and e.kind==EventKind.SENSOR_CHANGED and e.data.get('head')==d.head
                        and e.data.get('present') is True,time_s,op)
        ack=self._arm(lambda e:e.source==d.unit and e.session==us.session and e.seq>us.seq and e.op_id==sub
                      and e.kind in (EventKind.ASSIST_READY,EventKind.MOTION_FAULT),time_s,op)
        def expire():
            if getattr(self,'_adaptive_watch',None) is watch:
                self._adaptive_stop_now(watch,'host deadline')
        self.clock.schedule(started+time_s,expire)
        acknowledged=False
        stopped=False
        stalled=False
        stall_s=float(getattr(self.config,'feed_stall_s',0) or 0)
        progress=dict(reading=None,since=started,next=started+STALL_POLL_S,moved=False,travel=0.0,restarts=0)
        try:
            why=self._adaptive_guard(d,op,frozen,clear=True,require_park=require_park)
            if why or watch['stopped']:
                watch['failure']=why or 'stop requested before assist submission'
            else:
                reply=unit.assist(d.slot,True,sub,purpose=AssistUse.UNLOADED_PROBE)
                if not reply.ok:
                    watch['failure']='assist rejected: '+reply.reason
                if ack.result=='event' and ack.event.kind==EventKind.ASSIST_READY:
                    acknowledged=True
                while not watch['stopped'] and not watch['failure']:
                    why=self._adaptive_guard(d,op,frozen,require_park=require_park)
                    if why:
                        watch['failure']=why
                        break
                    if ack.result=='event':
                        if ack.event.kind==EventKind.MOTION_FAULT:
                            watch['failure']=str(ack.event.data.get('reason','assist fault'))
                            break
                        acknowledged=True
                        owner.state='enabled'
                    if self.clock.now()>=started+time_s:
                        expire()
                        break
                    # Owner (2026-11-27): do not sit out the slice against a stopped filament. Once
                    # the unit's own reading has moved and then held still for `feed_stall_s`, the
                    # slice ends and counts as contact.
                    now=self.clock.now()
                    if stall_s and acknowledged and now>=progress['next']:
                        progress['next']=now+STALL_POLL_S
                        def seen(reading,progress=progress):
                            if reading is None:
                                return
                            previous=progress['reading']
                            if reading!=previous:
                                # Travel seen while the slice ran: every rise counts, and a fall is
                                # the unit restarting its counter, after which the new count counts.
                                if previous is not None:
                                    progress['travel']+=(reading-previous) if reading>previous else max(0.0,reading)
                                    progress['restarts']+=reading<previous
                                progress.update(reading=reading,since=self.clock.now(),moved=previous is not None or progress['moved'])
                        unit.feed_progress(d.slot,seen)
                    if (stall_s and progress['reading'] is not None
                            and now-progress['since']>=stall_s):
                        stalled=True
                        self._adaptive_stop_now(watch,'no progress')
                        break
                    self.config.pump()
        except Exception as exc:
            watch['failure']='assist probe exception: '+str(exc)
        finally:
            self._adaptive_stop_now(watch,'exit')
            watch['active']=False
            if ack.result=='event' and ack.event.kind==EventKind.ASSIST_READY:
                acknowledged=True
            inlet.cancel();ack.cancel()
            try:
                stopped=self._stop_buffer(d.head)
            except Exception as exc:
                watch['failure']='assist stop exception: '+str(exc)
                self._mark_stop_pending(d.unit, op, d.slot)
                self.operation_manager.add_unresolved(op,d.unit)
            finally:
                self._adaptive_watch=None
        result['arrived']=watch['arrived']
        why=(watch['failure'] or ('' if stopped else 'assist stop unconfirmed')
             or self._adaptive_guard(d,op,frozen,require_park=require_park,reread=True))   # stop confirmed
        if not why:
            # The fresh post-stop reading decides arrival (live 2026-09-28: a tip that reached the
            # switch point triggered the inlet event, then relaxed off it once assist stopped; failing
            # on that disagreement paused a print). The inlet was verified clear before this probe, so a
            # present reading is a fresh edge even if its event was missed, and a clear reading after
            # an event means "not there yet": the load loop probes again, within its own budgets. Only
            # an unreadable sensor is a failure -- there is then no evidence either way.
            reading=self._presence(d.head,self.printer.capabilities().heads[d.head])
            if reading is None:
                why='inlet reading unavailable after the assist stop'
            elif bool(reading)!=watch['arrived']:
                result['inlet_disagreement']={'event':watch['arrived'],'reading':bool(reading)}
                watch['arrived']=bool(reading)
                result['arrived']=watch['arrived']
        if not why and not acknowledged:
            why='assist start ACK unavailable'
        if not why:
            travel,why,record=self._adaptive_observation(d,sub,frozen,True)
            # The stop-time count is only what the unit counted since it last restarted its counter
            # (live 2026-11-28: a feed of about 1.4 m was reported as 5 mm, and the pull-back and
            # arrival arithmetic ran on that). What was watched going by during the slice is a floor.
            watched=float(progress['travel'])
            if not why and travel is not None and watched>float(travel)+WATCHED_TRAVEL_MARGIN_MM:
                logging.info('openace: %s feed slice: stop-time travel %.0f mm, watched %.0f mm (%d counter '
                             'restart(s)); using the watched travel',d,float(travel),watched,progress['restarts'])
                result['stop_travel_mm']=float(travel)
                travel=watched
            result.update(travel_mm=travel,telemetry=record)
            if travel is not None:
                # RB-34 (M4): an assist slice is decoder-only (with the watched floor): lo = hi
                result.update(high_mm=abs(float(travel)),decoder_usable=True)
        result['reason']=why
        if not why and not result['arrived']:
            travel=result.get('travel_mm')
            # Assist holds against resistance instead of grinding: a slice with (almost) no encoder
            # travel is contact with whatever is in the path.
            result['contact']=travel is not None and (travel < 5.0 or stalled)
        if stalled:
            result['stalled']=True
        return result

    def _adaptive_probe(self,d,op,index,time_s=20,frozen=None,command_limit=None,require_park=True):
        unit=self.units[d.unit]
        if (getattr(self.config,'adaptive_probe_mode','assist')=='assist'
                and assist_probe_travel(unit)):
            return self._adaptive_assist_probe(d,op,index,time_s=time_s,frozen=frozen,
                                               require_park=require_park)
        sub='%s:adaptive:%s:probe:start' % (op,index)
        result={'arrived':False,'contact':False,'travel_mm':None,
                'reason':'','sub':sub,'telemetry':None,'classes':[]}
        if (isinstance(time_s,bool) or not isinstance(time_s,(int,float)) or not math.isfinite(time_s)
                or not 0<time_s<=240):
            result['reason']=TypedFailure({C.INTERNAL_ERROR},'probe host deadline must be finite in (0,240] seconds')
            result['classes']=sorted(result['reason'].classes)
            return result
        frozen=frozen or self._adaptive_freeze(d)
        why=self._adaptive_guard(d,op,frozen,clear=True,settle=True,require_park=require_park,reread=True)
        if not why and not measures_travel(unit):
            why=TypedFailure({C.INTERNAL_ERROR},'motion telemetry unavailable')
        if why:
            result['reason']=why
            result['classes']=sorted(classes_of(why))
            return result
        operation=self.operation_manager.handle(op)
        if operation is not None:
            operation.track_slot(d.unit,d.slot)
        feed=self._edge_feed(d,sub,total_override=50,tail_override=0,
                       timeout_override=time_s,command_limit=command_limit,operation=operation)
        result['attempts']=[attempt.status() for attempt in feed.attempts]
        result['command_count']=len(feed.attempts)
        result['arrived']=feed.ok
        result['contact']=feed.contact
        result['travel_mm']=feed.travel_mm            # RB-34: the smaller count (lo)
        result['high_mm']=feed.travel_high_mm         # the larger (hi): far ends of a forward move
        if feed.attempts:
            result['telemetry']=feed.attempts[-1].telemetry
        # Track 1 (I3): typed, never the text. A probe whose last command measured no progress has met
        # something: that is contact, handled by the flow (retreat first), never an abort. A spent
        # command limit/budget after moves that did progress, or an envelope fed without arrival, is a
        # shortfall: its travel is credited and the flow decides within its own budgets. Anything else
        # (session, stop, telemetry, sensor, fault) ends the load.
        classes=feed.classes
        result['classes']=sorted(classes)
        if not feed.ok and shortfall(classes):
            if feed.contact or C.NO_PROGRESS in classes:
                result['contact']=True
        elif not feed.ok:
            result['reason']=feed.reason
            result['travel_mm']=None
            result['high_mm']=None
        return result

    def ace_retract(self, unit_id, slot, mm, confirm=False):
        """Operator-authorized ACE-only recovery move, independent of toolhead inlet state."""
        from .reservations import unit_keys
        from ..model.topology import Destination
        result = dict(ok=False, reason="", actual_mm=None, commanded_mm=mm)
        def refuse(why):
            result["reason"] = why
            return result
        if confirm is not True:
            return refuse("CONFIRM=1 is required")
        unit = self.units.get(unit_id)
        if unit is None or not self._whole(slot) or not 0 <= slot < unit.capabilities().slots:
            return refuse("unknown unit or invalid slot")
        cap = int(unit.capabilities().max_feed_mm or 0) or 1500
        if not self._whole(mm) or not 1 <= mm <= cap:
            return refuse("MM must be an integer in 1..%d" % cap)
        if self.operation_manager.has_workflows():
            return refuse("an operation is in progress")
        snap = unit.snapshot()
        why = self._unit_stop_refusal(unit_id)
        if why or self._aborting():
            return refuse(why or "abort/recovery pending")
        if not snap.connected or snap.fault or not snap.slots[slot].known_idle:
            return refuse("unit disconnected, faulted or slot not idle; stop assist/recover first")
        why = slot_presence_refusal(unit_id, slot, snap.slots)
        if why or not measures_travel(unit):
            return refuse(why or "attributable motion telemetry is required")
        prefix = "unit:%s" % unit_id
        keys = unit_keys(unit_id, slot, unit.capabilities())
        if any(k == prefix or k == prefix + ":slot:%d" % slot
               or (not unit.capabilities().concurrent_slots and k.startswith(prefix + ":"))
               for k in self.operation_manager.reservation_keys()):
            return refuse("unit/slot is reserved; stop assist or recover first")
        op = self._op("ace-retract")
        head = self.topology.head_for_slot(unit_id, slot)
        operation = self.operation_manager.open(op, head, "ace-retract", keys)
        if operation is None:
            return refuse("unit/slot is reserved")
        d = Destination(head or "", unit_id, slot)
        operation.track_slot(unit_id, slot)
        # Any movement of this source invalidates a loaded record; no inlet or mounted-head
        # prerequisite is imposed on a command intended to free a jam at the hub. RB-28 (R-f): the
        # moved slot is the source in play when the head's record names it; otherwise the occupant's
        # record stands and the moved slot is out of rest (parked, position unknown), so its next use
        # localizes it.
        if head is not None:
            if self.loaded.get(head).destination == d:
                self.loaded.mark_uncertain(head, d, moved=True)
                self._head_tool.pop(head, None)
            else:
                self.loaded.set_parked(d, None)
        # Maintenance MM authorizes commanded travel, not an encoder-distance target.
        # A short or zero reading must not turn a supervised pull into extra motion.
        progress = MotionProgress(mm, mm, command_budget=mm, command_limit=1)
        deadline = self.clock.now() + self.config.retract_timeout_s
        frozen = {"session": snap.session, "unit_identity": self._unit_identity(unit)}
        result["attempts"] = []
        try:
            while not progress.done:
                amount = progress.next_mm()
                if not amount:
                    # RB-32: the one command is spent. A short pull-back that moved is progress, reported
                    # as evidence (no shortfall verdict: the counts can disagree either way, RB-34); only a move
                    # without progress fails -- under min(5 mm, 10 %), or a zero reading under 5 mm.
                    if progress.observed > 0 and not progress.no_progress:
                        break
                    result["reason"] = TypedFailure(
                        frozenset((C.NO_PROGRESS,)),
                        "%s pull-back: no progress: observed %g of commanded %g mm (%s; possible causes: %s)"
                        % (self._label(d), progress.observed, progress.commanded, progress.counts_text(),
                           TELEMETRY_CAUSES))
                    break
                after = unit.snapshot()
                why = slot_presence_refusal(unit_id, slot, after.slots)
                if (not after.connected or after.session != snap.session or after.fault
                        or self._unit_identity(unit) != frozen["unit_identity"] or self._aborting(op)
                        or self._closed(op) or why or self._unit_stop_refusal(unit_id)):
                    result["reason"] = (why or self._closed(op)
                                        or "unit/session changed, stop pending or operation aborted")
                    break
                left = deadline - self.clock.now()
                if left <= 0:
                    result["reason"] = "ACE retract absolute deadline expired"
                    break
                sub = op + ":retract" + ("" if progress.commands == 1 else ":catchup:%d" % progress.commands)
                completed = False
                try:
                    motion = self._motion(unit, slot, sub,
                        lambda token: unit.retract(slot, amount, left, token), left)
                    completed = motion.ok
                    if not completed:
                        result["reason"] = "ACE retract failed: " + str(motion.reason)
                finally:
                    stopped = self._adaptive_stop_completed(
                        unit, slot, sub + ":stop", op, snap.session, completed, result)
                if not stopped:
                    result["reason"] = result["reason"] or ("the unit did not confirm the pull-back stopped; %s" % retry_words(self))
                after = unit.snapshot()
                if (not after.connected or after.session != snap.session or after.fault
                        or self._unit_identity(unit) != frozen["unit_identity"] or self._aborting(op)):
                    result["reason"] = result["reason"] or "unit/session changed or operation aborted"
                if result["reason"]:
                    break
                decoded, why, record = self._adaptive_observation(d, sub, frozen, False, amount)
                result["telemetry"] = record
                result["reason"] = why
                result["attempts"].append(dict(requested_mm=amount, telemetry=record))
                if why:
                    break
                counts = self._adaptive_counts(d, sub, frozen)
                fields = self._counts_fields(counts, decoded)
                progress.record(amount, fields["actual_mm"], fields["high_mm"], fields["decoder_mm"],
                                fields["motor_mm"])
                result.update(actual_mm=progress.observed, high_mm=progress.observed_high,
                              decoder_mm=progress.decoder_sum, motor_mm=progress.motor_sum)
            result["total_commanded_mm"] = progress.commanded
            if result["reason"]:
                self.abort(op, result["reason"], head)
                return result
            operation.finish(Commit())
            result["ok"] = True
            return result
        except Exception as exc:
            result["reason"] = "ACE retract failed: " + str(exc)
            self.abort(op, result["reason"], head)
            return result

    ACE_FEED_MAX_MM = 300
    ACE_FEED_SHORT_MM = 10.0       # a feed observed more than this short of its command stopped early

    def ace_feed(self, unit_id, slot, mm, confirm=False):
        """Operator-authorized ACE-only forward move (OPENACE_UNIT_FEED), also on a slot that reads empty: ONE
        command, registered with the unit as this operation's own motion (so its status samples are expected,
        never "motion after a stop"), waited for, its stop confirmed and its travel measured. Hardware
        2026-12-07: the untracked feed was stopped as unexpected motion and moved 7-27 of 300 mm."""
        from .reservations import unit_keys
        from ..model.topology import Destination
        result = dict(ok=False, reason="", actual_mm=None, commanded_mm=mm, stopped_early=False)
        def refuse(why):
            result["reason"] = why
            return result
        if confirm is not True:
            return refuse("CONFIRM=1 is required")
        unit = self.units.get(unit_id)
        if unit is None or not self._whole(slot) or not 0 <= slot < unit.capabilities().slots:
            return refuse("unknown unit or invalid slot")
        if not self._whole(mm) or not 1 <= mm <= self.ACE_FEED_MAX_MM:
            return refuse("MM must be an integer in 1..%d" % self.ACE_FEED_MAX_MM)
        if not unit.capabilities().feeds_unflagged:
            return refuse("unit %s cannot feed a slot regardless of its filament flag" % unit_id)
        if self.operation_manager.has_workflows():
            return refuse("an operation is in progress")
        snap = unit.snapshot()
        why = self._unit_stop_refusal(unit_id)
        if why or self._aborting():
            return refuse(why or "abort/recovery pending")
        if not snap.connected or snap.fault or not snap.slots[slot].known_idle:
            return refuse("unit disconnected, faulted or slot not idle; stop assist/recover first")
        if not measures_travel(unit):
            return refuse("attributable motion telemetry is required")
        prefix = "unit:%s" % unit_id
        keys = unit_keys(unit_id, slot, unit.capabilities())
        if any(k == prefix or k == prefix + ":slot:%d" % slot
               or (not unit.capabilities().concurrent_slots and k.startswith(prefix + ":"))
               for k in self.operation_manager.reservation_keys()):
            return refuse("unit/slot is reserved; stop assist or recover first")
        op = self._op("ace-feed")
        head = self.topology.head_for_slot(unit_id, slot)
        operation = self.operation_manager.open(op, head, "ace-feed", keys)
        if operation is None:
            return refuse("unit/slot is reserved")
        d = Destination(head or "", unit_id, slot)
        operation.track_slot(unit_id, slot)
        timeout = float(self.config.retract_timeout_s)
        sub = op + ":feed"
        try:
            # The slot moves forward: a loaded record is uncertain, a parked one is no longer where it says
            # (found again at its next use: the hub-jam rule never trusts a stale behind-the-hub record).
            # Inside the try, so a failure here still ends the operation (code review).
            if head is not None:
                if self.loaded.get(head).destination == d:
                    self.loaded.mark_uncertain(head, d, moved=True)
                    self._head_tool.pop(head, None)
                else:
                    self.loaded.set_parked(d, None)
            completed = False
            try:
                motion = self._motion(unit, slot, sub, lambda token: unit.feed_regardless(slot, mm, timeout, token), timeout)
                completed = motion.ok
                if not completed:
                    result["reason"] = "ACE feed did not complete: " + str(motion.reason)
            finally:
                stopped = self._adaptive_stop_completed(unit, slot, sub + ":stop", op, snap.session, completed,
                                                        result)
            if not stopped:
                result["reason"] = result["reason"] or ("the unit did not confirm the feed stopped; %s"
                                                        % retry_words(self))
            if not result["reason"]:
                travel, why, seen = self._measured_travel(unit_id, snap.session, sub)
                result["telemetry"] = self._observation_record(seen)
                if why:
                    result["reason"] = "the feed's travel was not measured: %s" % why
                elif travel < 0:
                    result["reason"] = "wrong telemetry direction for a feed (%g mm)" % travel
                else:
                    # RB-34: actual_mm is the smaller usable count (what is proven to have gone out); both
                    # counts are reported. `stopped_early`: the smaller count is short of the command.
                    result.update(self._counts_fields(move_counts(seen), travel))
                    result["stopped_early"] = result["actual_mm"] < float(mm) - self.ACE_FEED_SHORT_MM
            if result["reason"]:
                self.abort(op, result["reason"], head)
                return result
            operation.finish(Commit())
            result["ok"] = True
            return result
        except Exception as exc:
            result["reason"] = "ACE feed failed: " + str(exc)
            self.abort(op, result["reason"], head)
            return result

    def _adaptive_stop_completed(self, unit, slot, sub, op, session, completed, result):
        """One extra guarded confirmation window for an already-completed finite move.

        Driver MOTION_DONE is delivered only after GET_FEED_INFO finishes.  Idle is eligibility
        for retry, never stop evidence. A retry neither resubmits the move nor discards any
        other slot's or operation's stop obligation.
        """
        result["stop_attempts"] = 1
        if self._confirmed_stop(unit, slot, sub):
            return True
        snap = unit.snapshot()
        obligations = unit.stop_obligations()
        if (not completed or self._aborting(op) or not snap.connected
                or snap.session != session or snap.fault
                or not snap.slots[slot].known_idle
                or any(s != slot for s in obligations)
                or self.operation_manager.unit_pending(unit.unit_id, excluding_scope=op)):
            return False
        result["stop_attempts"] = 2
        if not self._confirmed_stop(unit, slot, sub + ":retry"):
            return False
        after = unit.snapshot()
        if (not after.connected or after.session != session or after.fault
                or self._aborting(op)):
            return False
        # The retry confirms only this slot. Preserve any concurrent driver-side obligations.
        return not self._unit_stop_refusal(unit.unit_id)

    def _adaptive_backoff(self, d, op, index, mm, frozen=None, require_clear=True,
                          rollback=False, timeout_s=None, allow_endpoint=False,
                          command_budget=None, command_limit=None):
        maximum = self.units[d.unit].capabilities().max_feed_mm if rollback else 50
        if rollback and self._whole(mm) and self._whole(maximum) and mm > maximum >= 1:
            # A pull-back longer than one command may carry (live 2026-11-27: a 1.5 m approach plus the
            # hub spring) is issued as consecutive commands, not refused.
            total = dict(actual_mm=0.0, high_mm=0.0, decoder_mm=0.0, motor_mm=0.0, decoder_usable=True,
                         reason="", endpoint=False, attempts=[], commanded_mm=0, command_count=0)
            left = mm
            while left > 0 and not total["reason"]:
                limit = None if command_limit is None else command_limit - total["command_count"]
                if limit is not None and limit <= 0:
                    total["reason"] = TypedFailure({C.BUDGET_EXHAUSTED}, "attempt budget exhausted while pulling the filament back")
                    break
                part = self._adaptive_backoff(d, op, "%s:part%d" % (index, total["command_count"]), min(left, maximum),
                                              frozen=frozen, require_clear=require_clear, rollback=True,
                                              timeout_s=timeout_s, allow_endpoint=allow_endpoint,
                                              command_budget=command_budget, command_limit=limit)
                total["attempts"] += part.get("attempts", [])
                total["commanded_mm"] += part.get("commanded_mm", 0) or 0
                total["command_count"] += part.get("command_count", 1) or 1
                for key in ("sub", "telemetry", "stop_attempts"):
                    if key in part:
                        total[key] = part[key]
                total["endpoint"] = bool(part.get("endpoint"))
                if part.get("reason") or part.get("actual_mm") is None:
                    total["reason"] = part.get("reason") or TypedFailure({C.INSPECT}, "no measured reverse travel")
                    break
                total["actual_mm"] += part["actual_mm"]
                _add_counts(total, part)
                if total["endpoint"]:
                    break
                left -= min(left, maximum)
            total["classes"] = sorted(classes_of(total["reason"]))
            return total
        if not self._whole(mm) or not 1 <= mm <= maximum:
            return dict(actual_mm=None, classes=[C.INTERNAL_ERROR],
                        reason=TypedFailure({C.INTERNAL_ERROR}, "backoff MM must be an integer in 1..%d" % maximum))
        frozen = frozen or self._adaptive_freeze(d)
        progress = MotionProgress(mm, mm, command_budget, command_limit)
        deadline = self.clock.now() + (self.config.retract_timeout_s if timeout_s is None else timeout_s)
        result = dict(actual_mm=0.0, high_mm=0.0, decoder_mm=0.0, motor_mm=0.0, decoder_usable=True,
                      reason="", endpoint=False, attempts=[])
        while not progress.done:
            amount = progress.next_mm()
            if not amount:
                result["reason"] = progress.refusal("%s retract" % self._label(d))
                break
            part = index if progress.commands == 1 else "%s:catchup:%d" % (index, progress.commands)
            move = self._adaptive_backoff_once(d, op, part, amount, frozen, require_clear,
                rollback, deadline - self.clock.now())
            result["attempts"].append(dict(move, requested_mm=amount))
            for key in ("sub", "telemetry", "stop_attempts"):
                if key in move:
                    result[key] = move[key]
            if move["reason"]:
                result["reason"] = move["reason"]
                break
            # RB-34: progress by the smaller count; a torn encoder count on a reverse is no progress (lo 0)
            progress.record(amount, move["actual_mm"], move.get("high_mm"), move.get("decoder_mm"),
                            move.get("motor_mm"))
            result.update(actual_mm=progress.observed, high_mm=progress.observed_high,
                          decoder_mm=progress.decoder_sum, motor_mm=progress.motor_sum,
                          decoder_usable=result["decoder_usable"] and move.get("decoder_usable", True) is not False)
        result.update(commanded_mm=progress.commanded, command_count=progress.commands,
                      classes=sorted(classes_of(result["reason"])))
        return result

    def _adaptive_backoff_once(self,d,op,index,mm,frozen=None,require_clear=True,
                          rollback=False, timeout_s=None, allow_endpoint=False):
        sub='%s:adaptive:%s:backoff' % (op,index)
        result={'actual_mm':None,'high_mm':None,'decoder_mm':None,'motor_mm':None,'decoder_usable':None,
                'reason':'','sub':sub,'telemetry':None,'endpoint':False}
        maximum=self.units[d.unit].capabilities().max_feed_mm if rollback else 50
        if not self._whole(mm) or not 1<=mm<=maximum:
            result['reason']=TypedFailure({C.INTERNAL_ERROR},'backoff MM must be an integer in 1..%d' % maximum)
            return result
        frozen=frozen or self._adaptive_freeze(d)
        why=self._adaptive_guard(d,op,frozen,clear=require_clear,settle=True)
        if why:
            result['reason']=why
            return result
        unit=self.units[d.unit]
        if not measures_travel(unit):
            result['reason']=TypedFailure({C.INTERNAL_ERROR},'backoff requires motion telemetry')
            return result
        operation=self.operation_manager.handle(op)
        if operation is not None:
            operation.track_slot(d.unit,d.slot)
        snap=unit.snapshot()
        timeout_s=min(self.config.retract_timeout_s, timeout_s) if timeout_s is not None else self.config.retract_timeout_s
        if timeout_s <= 0:
            result["reason"]=TypedFailure({C.DEADLINE_EXPIRED},"rollback deadline exhausted")
            return result
        waiter=self._arm(lambda e:e.source==d.unit and e.session==snap.session and e.op_id==sub
                         and e.kind in (EventKind.MOTION_DONE,EventKind.MOTION_FAULT),
                         timeout_s,op)
        issued=False
        completed=False
        try:
            why=self._adaptive_guard(d,op,frozen,clear=require_clear)
            if not why:
                issued=True
                reply=unit.retract(d.slot,mm,timeout_s,sub)
                if not reply.ok:
                    why=TypedFailure({C.NOT_SUBMITTED},'backoff rejected: '+reply.reason)
                else:
                    while waiter.result is None:
                        why=self._adaptive_guard(d,op,frozen,clear=require_clear)
                        if why:
                            why=why.amended(why, C.POSSIBLY_EXECUTED)   # the reverse may still run
                            break
                        self.config.pump()
                    if not why and (waiter.result!='event' or waiter.event.kind!=EventKind.MOTION_DONE):
                        kind=(waiter.event.data.get('failure_class') if waiter.result=='event'
                              and waiter.event.kind==EventKind.MOTION_FAULT else FailureClass.POSSIBLY_EXECUTED)
                        why=TypedFailure({C.NOT_SUBMITTED if kind==FailureClass.NOT_SUBMITTED
                                          else C.DEVICE_ERROR if kind is None else C.POSSIBLY_EXECUTED},
                                         'backoff motion did not complete')
                    completed=not why
        except Exception as exc:
            why=TypedFailure({C.INTERNAL_ERROR}|({C.POSSIBLY_EXECUTED} if issued else set()),
                             'backoff exception: '+str(exc))
        finally:
            waiter.cancel()
            # I4: an abort that finished this operation confirmed its own stops on this slot; a
            # finished operation issues nothing more, not even another stop.
            if issued and not self._closed(op):
                try:
                    if why:
                        unit.cancel_pending(op)
                    # The finite rollback has already completed.  Reuse the coordinator's shared
                    # stop path, whose driver-side guard confirms an already-idle unit from fresh
                    # post-command samples.  The former adaptive-only waiter expected another
                    # motion transition and rejected the real ACE 2's guarded idle confirmation.
                    if not self._adaptive_stop_completed(unit,d.slot,sub+':stop',op,
                                                         snap.session,completed,result):
                        # Track 1: an earlier reason must never mask the unconfirmed stop (00 §5
                        # order: the stop leads; the original cause stays in the message).
                        why=TypedFailure(classes_of(why)|{C.STOP_UNCONFIRMED},
                                         'backoff stop unconfirmed' + ('; '+why if why else ''))
                except Exception as exc:
                    self._mark_stop_pending(d.unit, op, d.slot)
                    why=TypedFailure(classes_of(why)|{C.STOP_UNCONFIRMED,C.INTERNAL_ERROR},
                                     'backoff stop exception: '+str(exc) + ('; '+why if why else ''))
        why=why or self._adaptive_guard(d,op,frozen,clear=require_clear)
        if not why:
            decoded,why,record=self._adaptive_observation(d,sub,frozen,False,mm)
            result['telemetry']=record
            if why:
                why=TypedFailure({C.INSPECT},why)
            else:
                # RB-34: actual_mm the smaller usable count (lo), high_mm the larger (hi), both raw counts
                result.update(self._counts_fields(self._adaptive_counts(d,sub,frozen),decoded))
                if hasattr(self,'_note_reverse') and result['decoder_mm'] is not None:
                    motor=result['motor_mm'] if result['motor_mm'] is not None else result['decoder_mm']
                    self._note_reverse(d,mm,result['decoder_mm'],motor)   # RB-25C rev 10: the slot's ratio
        result['reason']=why
        return result


def _add_counts(total, part):
    """RB-34: sum one part's hi, encoder and motor into an aggregate (a missing count makes the sum None)."""
    total["high_mm"] = (total.get("high_mm") or 0.0) + float(
        part.get("high_mm") if part.get("high_mm") is not None else part.get("actual_mm") or 0.0)
    for key in ("decoder_mm", "motor_mm"):
        value = part.get(key)
        total[key] = None if total.get(key) is None or value is None else total[key] + float(value)
    total["decoder_usable"] = bool(total.get("decoder_usable", True)) and part.get("decoder_usable", True) is not False
