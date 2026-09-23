"""Finite feed probes and observed rollback for the selection coordinator.

A timeout is an unsuccessful probe, not a located obstruction. Parent owns topology,
reservations, the overall deadline and which source to try next. No telemetry polling.
"""
import copy
import math

from ..interfaces.types import EventKind, slot_presence_refusal
from ..model.lane_data import identity_key
from .edge_feed import edge_feed, MotionProgress


class AdaptiveSwapMixin:
    def _adaptive_freeze(self, d):
        unit = self.units[d.unit]
        return {'session': unit.snapshot().session, 'unit_identity': self._unit_identity(unit),
                'printer_session': self.printer.snapshot().session,
                'identity': self.identities.get(identity_key(d)),
                'configuration_revision': getattr(self, 'configuration_revision', 0), 'driver': unit}

    def _adaptive_guard(self, d, op, frozen, clear=False, settle=False, require_park=True):
        if settle:
            barrier = getattr(self.printer, 'settle_motion', None)
            if barrier is None:
                self._raise_motion_hold(op, op+':adaptive:barrier', 'no printer motion barrier')
                return 'no printer motion barrier'
            try:
                ok, why = barrier()
            except Exception as exc:
                ok, why = False, str(exc)
            if not ok:
                self._raise_motion_hold(op, op+':adaptive:barrier', why)
                return 'printer motion barrier unconfirmed: '+why
        if self._aborting(op):
            return 'aborted: '+self._aborting(op)
        unit = self.units.get(d.unit)
        if unit is None or unit is not frozen.get('driver', unit):
            return 'source driver changed'
        us, ps = unit.snapshot(), self.printer.snapshot()
        if (not us.connected or us.session != frozen['session'] or us.fault
                or self._unit_identity(unit) != frozen['unit_identity']):
            return 'source disconnected or session/identity/fault changed'
        if (self.topology.head_for_slot(d.unit, d.slot) != d.head
                or self.identities.get(identity_key(d)) != frozen['identity']
                or getattr(self, 'configuration_revision', 0) != frozen.get('configuration_revision', 0)):
            return 'source wiring/configuration/filament identity changed'
        why = self._unit_stop_refusal(d.unit) or slot_presence_refusal(d.unit, d.slot, us.slots)
        if why:
            return why
        if ps.session != frozen['printer_session'] or ps.active_head != d.head or not ps.mounted.get(d.head,False):
            return 'head session or mounted state changed'
        park = getattr(self.printer, 'at_park', None)
        if require_park and (park is None or not park(d.head)[0]):
            return 'head not verified at purge position'
        caps = self.printer.capabilities().heads[d.head]
        if not caps.toolhead_sensor:
            return 'qualified inlet sensor required'
        present = self._presence(d.head,caps)
        if present is None or (clear and present is not False):
            return 'inlet unavailable or not clear'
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
        watch['owner']['edge_stop']=True
        try:
            cancel=getattr(watch['unit'],'cancel_pending',None)
            if cancel:
                cancel(watch['op'])
            reply=watch['unit'].stop(watch['d'].slot,watch['sub']+':urgent-stop')
            if not reply.ok:
                self.stop_pending[watch['d'].unit]=True
        except Exception:
            self.stop_pending[watch['d'].unit]=True

    def _adaptive_generation(self, unit):
        report=getattr(unit,'slot_report',None)
        if not report:
            return -1
        try:
            values=[r.get('telemetry',{}).get('generation') for r in report()]
            return max([-1]+[x for x in values if isinstance(x,int) and not isinstance(x,bool)])
        except (AttributeError,TypeError):
            return -1

    def _adaptive_observation(self,d,sub,frozen,before,started,assist,requested=None):
        unit=self.units[d.unit]
        try:
            row=unit.slot_report()[d.slot]
            record=copy.deepcopy(row.get('telemetry'))
            if row.get('index')!=d.slot or not isinstance(record,dict):
                return None,'telemetry slot unavailable',record
        except (AttributeError,IndexError,KeyError,TypeError):
            return None,'telemetry unavailable',None
        uid=getattr(getattr(unit,'identity',None),'uid',None)
        gen=record.get('generation')
        if (record.get('unit')!=d.unit or record.get('op_id')!=sub or record.get('session')!=frozen['session']
                or uid is None or record.get('identity')!=list(uid)
                or not isinstance(gen,int) or isinstance(gen,bool) or gen<=before):
            return None,'telemetry operation/session/identity/generation mismatch',record
        if (record.get('valid') is not True or record.get('stale') is not False
                or record.get('attribution_failed') or record.get('padded')
                or record.get('completion') not in (EventKind.MOTION_DONE,EventKind.MOTION_STOPPED)
                or record.get('kind')!=('assisting' if assist else 'rollback')
                or record.get('direction')!=('feed' if assist else 'rollback')
                or record.get('requested_mm')!=(None if assist else requested)):
            return None,'invalid completed directional telemetry',record
        keys=('decoder_mm','motor_length_mm','motor_steps','start_written_at','read_requested_at','received_at')
        if any(isinstance(record.get(k),bool) or not isinstance(record.get(k),(int,float))
               or not math.isfinite(record[k]) for k in keys):
            return None,'invalid telemetry siblings/timestamps',record
        if (record.get('start_handle') is None or not started<=record['start_written_at']<=record['read_requested_at']
                <=record['received_at']<=self.clock.now()):
            return None,'telemetry write/read attribution unavailable',record
        fields=record.get('fields_valid')
        if not isinstance(fields,dict) or any(fields.get(k) is not True for k in ('steps','length','decoder')):
            return None,'invalid wire telemetry fields',record
        dec,motor,steps=record['decoder_mm'],record['motor_length_mm'],record['motor_steps']
        # Live: a 900 mm rollback read decoder 906 / motor 896; the encoder can read a few percent
        # over the command on long moves, so the plausibility limit allows 5 % + 3 mm.
        # Operator rule: any movement counts. This limit only rejects garbage reads (torn values
        # such as 80883), never a real shortfall or overshoot.
        limit=(record['read_requested_at']-record['start_written_at'])*100+50 if assist else requested*2+50
        if abs(dec)>limit or abs(motor)>limit or abs(steps)>limit*12.34855+6:
            return None,'telemetry outside plausible motion envelope',record
        # Live ACE 2 (V1.1.31) reports motor length/steps as magnitudes on a reverse move and signs
        # only the decoder (e.g. requested 5: motor 4, steps 51, decoder -3). Direction is judged
        # from the decoder; motor/steps remain nonnegative magnitudes in both directions.
        if motor<0 or steps<0 or (assist and dec<0) or (not assist and dec>0):
            return None,'wrong telemetry direction',record
        return dec,'',record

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
        why=self._adaptive_guard(d,op,frozen,clear=True,settle=True,require_park=require_park)
        if not why and (not self._buffer_mode(unit) or not getattr(unit,'requires_buffer_assist',False)):
            why='ACE2 buffer assist required'
        if not why:
            why=self._buffer_preflight(d)
        if not why and not getattr(unit,'supports_motion_telemetry',False):
            why='motion telemetry unavailable'
        if not why and d.head in self.buffer_owners:
            why='previous assist owner remains'
        if why:
            result['reason']=why
            return result
        ps,us=self.printer.snapshot(),unit.snapshot()
        started=self.clock.now()
        before=self._adaptive_generation(unit)
        owner=dict(id=sub.rsplit(':',1)[0],parent=op,head=d.head,unit=d.unit,slot=d.slot,session=us.session,
                   state='starting',reason='',destination=d,qualification=False,mode='buffer',direction='feed',
                   regulation='buffer regulated; no distance bound')
        self.buffer_owners[d.head]=owner
        self._track_slot(op,d.unit,d.slot)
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
        try:
            why=self._adaptive_guard(d,op,frozen,clear=True,require_park=require_park)
            if why or watch['stopped']:
                watch['failure']=why or 'stop requested before assist submission'
            else:
                reply=unit.assist(d.slot,True,sub)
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
                        owner['state']='enabled'
                    if self.clock.now()>=started+time_s:
                        expire()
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
                self.stop_pending[d.unit]=True
                self._unresolved.setdefault(op,set()).add(d.unit)
            finally:
                self._adaptive_watch=None
        result['arrived']=watch['arrived']
        why=watch['failure'] or ('' if stopped else 'assist stop unconfirmed') or self._adaptive_guard(d,op,frozen,require_park=require_park)
        if not why:
            reading=self._presence(d.head,self.printer.capabilities().heads[d.head])
            if reading is None or bool(reading)!=watch['arrived']:
                why='inlet event and fresh post-stop observation disagree'
        if not why and not acknowledged:
            why='assist start ACK unavailable'
        if not why:
            travel,why,record=self._adaptive_observation(d,sub,frozen,before,started,True)
            result.update(travel_mm=travel,telemetry=record)
        result['reason']=why
        if not why and not result['arrived']:
            travel=result.get('travel_mm')
            # Assist holds against resistance instead of grinding: a slice with (almost) no encoder
            # travel is contact with whatever is in the path.
            result['contact']=travel is not None and travel < 5.0
        return result

    def _adaptive_probe(self,d,op,index,time_s=20,frozen=None,command_limit=None):
        if getattr(self.config,'adaptive_probe_mode','assist')=='assist':
            return self._adaptive_assist_probe(d,op,index,time_s=time_s,frozen=frozen)
        sub='%s:adaptive:%s:probe:start' % (op,index)
        result={'arrived':False,'contact':False,'travel_mm':None,
                'reason':'','sub':sub,'telemetry':None}
        if (isinstance(time_s,bool) or not isinstance(time_s,(int,float)) or not math.isfinite(time_s)
                or not 0<time_s<=240):
            result['reason']='probe host deadline must be finite in (0,240] seconds'
            return result
        frozen=frozen or self._adaptive_freeze(d)
        unit=self.units[d.unit]
        why=self._adaptive_guard(d,op,frozen,clear=True,settle=True)
        if not why and not getattr(unit,'supports_motion_telemetry',False):
            why='motion telemetry unavailable'
        if why:
            result['reason']=why
            return result
        self._track_slot(op,d.unit,d.slot)
        feed=edge_feed(self,d,sub,total_override=50,tail_override=0,
                       timeout_override=time_s,command_limit=command_limit)
        result['attempts']=feed.attempts
        result['command_count']=len(feed.attempts)
        result['arrived']=feed.ok
        result['contact']=feed.contact
        result['travel_mm']=feed.travel_mm
        if feed.attempts:
            result['telemetry']=feed.attempts[-1].get('telemetry')
        # A probe that stops making progress (no-progress stop or its catch-up budget) has met
        # something: that is contact, handled by the flow (retreat first), never an abort.
        if not feed.ok and not feed.contact and ('no-progress' in feed.reason or 'catch-up budget' in feed.reason):
            result['contact']=True
        elif not feed.ok and not feed.contact and 'distance budget exhausted' not in feed.reason:
            result['reason']=feed.reason
            result['travel_mm']=None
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
        cap = int(getattr(unit.capabilities(), "max_feed_mm", 0) or 0) or 1500
        if not self._whole(mm) or not 1 <= mm <= cap:
            return refuse("MM must be an integer in 1..%d" % cap)
        if self._head_for_op or self.current_trial() is not None:
            return refuse("an operation or qualification trial is in progress")
        snap = unit.snapshot()
        why = self._unit_stop_refusal(unit_id)
        if why or self._aborting():
            return refuse(why or "abort/recovery pending")
        if not snap.connected or snap.fault or not snap.slots[slot].known_idle:
            return refuse("unit disconnected, faulted or slot not idle; stop assist/recover first")
        why = slot_presence_refusal(unit_id, slot, snap.slots)
        if why or not getattr(unit, "supports_motion_telemetry", False):
            return refuse(why or "attributable motion telemetry is required")
        prefix = "unit:%s" % unit_id
        keys = unit_keys(unit_id, slot, unit.capabilities())
        if any(k == prefix or k == prefix + ":slot:%d" % slot
               or (not unit.capabilities().concurrent_slots and k.startswith(prefix + ":"))
               for k in self.reservations.all()):
            return refuse("unit/slot is reserved; stop assist or recover first")
        op = self._op("ace-retract")
        if not self.reservations.acquire(keys, op):
            return refuse("unit/slot is reserved")
        head = self.topology.head_for_slot(unit_id, slot)
        d = Destination(head or "", unit_id, slot)
        self._begin_op(op, head)
        self._track_slot(op, unit_id, slot)
        # Any movement of this source invalidates a loaded record; no inlet or mounted-head
        # prerequisite is imposed on a command intended to free a jam at the hub.
        if head is not None:
            self.loaded.mark_unknown(head)
            self._head_tool.pop(head, None)
        progress = MotionProgress(mm, mm)
        deadline = self.clock.now() + self.config.retract_timeout_s
        frozen = {"session": snap.session, "unit_identity": self._unit_identity(unit)}
        result["attempts"] = []
        try:
            while not progress.done:
                amount = progress.next_mm()
                if not amount:
                    result["reason"] = progress.refusal("%s:%d retract" % (unit_id, slot))
                    break
                after = unit.snapshot()
                why = slot_presence_refusal(unit_id, slot, after.slots)
                if (not after.connected or after.session != snap.session or after.fault
                        or self._unit_identity(unit) != frozen["unit_identity"] or self._aborting(op)
                        or why or self._unit_stop_refusal(unit_id)):
                    result["reason"] = why or "unit/session changed, stop pending or operation aborted"
                    break
                left = deadline - self.clock.now()
                if left <= 0:
                    result["reason"] = "ACE retract absolute deadline expired"
                    break
                sub = op + ":retract" + ("" if progress.commands == 1 else ":catchup:%d" % progress.commands)
                before, started = self._adaptive_generation(unit), self.clock.now()
                completed = False
                try:
                    completed = self._motion(unit, slot, sub,
                        lambda token: unit.retract(slot, amount, left, token), left)
                    if not completed:
                        result["reason"] = "ACE retract failed: " + str(self.last_motion_reason)
                finally:
                    stopped = self._adaptive_stop_completed(
                        unit, slot, sub + ":stop", op, snap.session, completed, result)
                if not stopped:
                    result["reason"] = result["reason"] or "ACE retract stop unconfirmed; run OPENACE_RECOVER"
                after = unit.snapshot()
                if (not after.connected or after.session != snap.session or after.fault
                        or self._unit_identity(unit) != frozen["unit_identity"] or self._aborting(op)):
                    result["reason"] = result["reason"] or "unit/session changed or operation aborted"
                if result["reason"]:
                    break
                decoded, why, record = self._adaptive_observation(
                    d, sub, frozen, before, started, False, amount)
                result["telemetry"] = record
                result["reason"] = why
                result["attempts"].append(dict(requested_mm=amount, telemetry=record))
                if why:
                    break
                progress.record(amount, abs(decoded))
                result["actual_mm"] = progress.observed
            result["total_commanded_mm"] = progress.commanded
            if result["reason"]:
                self.abort(op, result["reason"], head)
                return result
            self.reservations.release(op)
            self._end_op(op)
            result["ok"] = True
            return result
        except Exception as exc:
            result["reason"] = "ACE retract failed: " + str(exc)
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
        obligations = getattr(unit, "stop_obligations", lambda: ())()
        if (not completed or self._aborting(op) or not snap.connected
                or snap.session != session or snap.fault
                or not snap.slots[slot].known_idle
                or any(s != slot for s in obligations)
                or any(unit.unit_id in units for units in self._unresolved.values())):
            return False
        result["stop_attempts"] = 2
        if not self._confirmed_stop(unit, slot, sub + ":retry"):
            return False
        after = unit.snapshot()
        if (not after.connected or after.session != session or after.fault
                or self._aborting(op)):
            return False
        self._reconcile_stop_pending(unit.unit_id)
        # The retry confirms only this slot. Preserve any concurrent driver-side obligations.
        return not self._unit_stop_refusal(unit.unit_id)

    def _adaptive_backoff(self, d, op, index, mm, frozen=None, require_clear=True,
                          rollback=False, timeout_s=None, allow_endpoint=False,
                          command_budget=None, command_limit=None):
        maximum = self.units[d.unit].capabilities().max_feed_mm if rollback else 50
        if not self._whole(mm) or not 1 <= mm <= maximum:
            return dict(actual_mm=None, reason="backoff MM must be an integer in 1..%d" % maximum)
        frozen = frozen or self._adaptive_freeze(d)
        progress = MotionProgress(mm, mm, command_budget, command_limit)
        deadline = self.clock.now() + (self.config.retract_timeout_s if timeout_s is None else timeout_s)
        result = dict(actual_mm=0.0, reason="", endpoint=False, attempts=[])
        while not progress.done:
            amount = progress.next_mm()
            if not amount:
                result["reason"] = progress.refusal("%s:%d retract" % (d.unit, d.slot))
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
            progress.record(amount, move["actual_mm"])
            result["actual_mm"] = progress.observed
        result.update(commanded_mm=progress.commanded, command_count=progress.commands)
        return result

    def _adaptive_backoff_once(self,d,op,index,mm,frozen=None,require_clear=True,
                          rollback=False, timeout_s=None, allow_endpoint=False):
        sub='%s:adaptive:%s:backoff' % (op,index)
        result={'actual_mm':None,'reason':'','sub':sub,'telemetry':None,'endpoint':False}
        maximum=self.units[d.unit].capabilities().max_feed_mm if rollback else 50
        if not self._whole(mm) or not 1<=mm<=maximum:
            result['reason']='backoff MM must be an integer in 1..%d' % maximum
            return result
        frozen=frozen or self._adaptive_freeze(d)
        why=self._adaptive_guard(d,op,frozen,clear=require_clear,settle=True)
        if why:
            result['reason']=why
            return result
        unit=self.units[d.unit]
        if not getattr(unit,'supports_motion_telemetry',False):
            result['reason']='backoff requires motion telemetry'
            return result
        before=self._adaptive_generation(unit)
        started=self.clock.now()
        self._track_slot(op,d.unit,d.slot)
        snap=unit.snapshot()
        timeout_s=min(self.config.retract_timeout_s, timeout_s) if timeout_s is not None else self.config.retract_timeout_s
        if timeout_s <= 0:
            result["reason"]="rollback deadline exhausted"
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
                    why='backoff rejected: '+reply.reason
                else:
                    while waiter.result is None:
                        why=self._adaptive_guard(d,op,frozen,clear=require_clear)
                        if why:
                            break
                        self.config.pump()
                    if not why and (waiter.result!='event' or waiter.event.kind!=EventKind.MOTION_DONE):
                        why='backoff motion did not complete'
                    completed=not why
        except Exception as exc:
            why='backoff exception: '+str(exc)
        finally:
            waiter.cancel()
            if issued:
                try:
                    cancel=getattr(unit,'cancel_pending',None)
                    if why and cancel:
                        cancel(op)
                    # The finite rollback has already completed.  Reuse the coordinator's shared
                    # stop path, whose driver-side guard confirms an already-idle unit from fresh
                    # post-command samples.  The former adaptive-only waiter expected another
                    # motion transition and rejected the real ACE 2's guarded idle confirmation.
                    if not self._adaptive_stop_completed(unit,d.slot,sub+':stop',op,
                                                         snap.session,completed,result):
                        why=why or 'backoff stop unconfirmed'
                except Exception as exc:
                    self.stop_pending[d.unit]=True
                    why=why or 'backoff stop exception: '+str(exc)
        why=why or self._adaptive_guard(d,op,frozen,clear=require_clear)
        if not why:
            decoded,why,record=self._adaptive_observation(d,sub,frozen,before,started,False,mm)
            result['telemetry']=record
            if not why:
                actual=abs(decoded)
                result['actual_mm']=actual
        result['reason']=why
        return result
