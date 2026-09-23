"""Supervised, two-source commanded-clearance experiment; never writes calibration."""
from dataclasses import dataclass, field, replace
import copy
import math

from .qualify import Trial, QualifyOutcome, _Halt
from .edge_feed import edge_feed
from .reservations import unit_keys
from ..model.topology import Destination
from ..model.lane_data import identity_key
from ..interfaces.types import EventKind, slot_presence_refusal

MEASURE_STAGES = ('measure_begin', 'measure_reference', 'measure_retract', 'measure_probe',
                  'measure_withdraw', 'measure_confirm_withdraw', 'measure_advance', 'measure_result')
MAX_PROBES = 20
MAX_B_TRAVEL = 4000


@dataclass
class MeasureTrial(Trial):
    sources: list = field(default_factory=list)
    source_freeze: list = field(default_factory=list)
    routing_revision: int = 0
    reference_limit: int = 0
    probe_mode: str = "assist"
    probe_time_s: float = 20.0
    assist_time_used_s: float = 0.0
    assist_observation: dict = field(default_factory=dict)
    probe_limit: int = 0
    probe_credit_initial: int = 0                 # withdrawal credit = valid, attributed decoder travel
    probe_credit_remaining: float = 0
    probe_debit_commanded: int = 0
    probe_reverse_observed: list = field(default_factory=list)
    probe_segments: list = field(default_factory=list)
    telemetry_generations: dict = field(default_factory=dict)
    granularity: int = 5
    margin: int = 0
    coordinate: int = 0
    withdrawn: bool = True
    referenced: bool = False
    reference_confirmed: bool = False
    probes: int = 0
    observations: list = field(default_factory=list)
    probe_arrived: object = None
    candidate: object = None
    reference_evidence: dict = field(default_factory=dict)

    @property
    def open(self):
        return self.state not in ('closed', 'aborted')


class MeasureMixin:
    def qualify(self, stage, *args, **kwargs):
        t = self.current_trial()
        if isinstance(t, MeasureTrial) and stage not in ('stop', 'abort', 'resolve'):
            return self._refused(stage, t, 'measurement accepts measure_* stages or stop/abort/resolve only')
        return super().qualify(stage, *args, **kwargs)

    def measure(self, stage, unit=None, slot=None, probe_unit=None, probe_slot=None,
                trial=None, mm=None, confirm=False, result=None, ace_limit=1000,
                probe_limit=None, granularity=5, margin=None, reference_limit=None,
                mode=None, probe_time_s=None):
        if stage == 'measure_begin':
            return self._measure_begin(unit, slot, probe_unit, probe_slot, confirm,
                                       ace_limit, probe_limit, granularity, margin, reference_limit)
        t = self.current_trial()
        if not isinstance(t, MeasureTrial) or trial != t.id or not self._whole(trial):
            return QualifyOutcome(False, stage, 'TRIAL must name the open measurement',
                                  'measure', trial, self._state_name())
        if stage not in MEASURE_STAGES:
            return self._refused(stage, t, 'unknown measurement stage')
        if t.state in ('stopped', 'aborted', 'cleaned'):
            return self._refused(stage, t, 'measurement stopped or complete; resolve/abort/recover')
        if stage != 'measure_withdraw' and not confirm:
            return self._refused(stage, t, 'CONFIRM=1 required')
        why = self._move_guard(t)
        if why:
            return self._run_stage(t, stage, lambda t, op: self._measure_raise(why))
        # Validation before stage admission does not consume budgets or perform motion.
        if stage == 'measure_reference':
            if t.referenced:
                return self._refused(stage, t, 'reference cannot be reset within a trial')
        if stage in ('measure_retract', 'measure_advance'):
            if not t.referenced or not t.withdrawn:
                return self._refused(stage, t, 'reference and confirmed B withdrawal required')
            if not self._whole(mm) or not 1 <= mm <= 50:
                return self._refused(stage, t, 'MM must be in 1..50')
            if self._measure_a_used(t) + mm > t.ace_limit:
                return self._refused(stage, t, 'absolute ACE_LIMIT exhausted; advances never replenish it')
            if stage == 'measure_advance':
                low, high = self._measure_bracket(t)
                if low is None or high is None or not low < t.coordinate - mm < high or t.coordinate - mm <= 0:
                    return self._refused(stage, t, 'advance must lie strictly inside an observed bracket above reference')
        if stage == 'measure_retract':
            low, high = self._measure_bracket(t)
            if low is not None and high is not None and not low < t.coordinate + mm < high:
                return self._refused(stage, t, 'refinement must lie strictly inside the observed bracket')
        if stage == 'measure_probe':
            mode = 'assist' if mode is None else mode
            if mode not in ('feed', 'assist'):
                return self._refused(stage, t, 'MODE must be assist or feed')
            if mode == 'feed' and probe_time_s is not None:
                return self._refused(stage, t, 'feed does not accept PROBE_TIME_S')
            seconds = 20.0 if probe_time_s is None else probe_time_s
            if mode == 'assist' and (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                                    or not math.isfinite(seconds) or not 1 <= seconds <= 60):
                return self._refused(stage, t, 'PROBE_TIME_S must be finite in 1..60')
            d = t.sources[1]
            probe_driver = self.units[d.unit]
            if not getattr(probe_driver, 'supports_motion_telemetry', False):
                return self._run_stage(t, stage, lambda t, op: self._measure_raise('probe telemetry unsupported; no motion permitted'))
            if not t.referenced or not t.withdrawn or not t.reference_confirmed:
                return self._refused(stage, t, 'reference compliance and confirmed B withdrawal required')
            if mode == 'feed':
                charge = t.probe_limit
            else:
                if not self._buffer_mode(probe_driver) or not getattr(probe_driver, 'requires_buffer_assist', False):
                    return self._refused(stage,t,'ACE 2 buffer-mode support required')
                # QUALIFY_ASSIST_ARRIVAL is accepted and ignored (operator 2026-09-22): the assisted
                # probe is part of a supervised trial already; no token or exemption gates it.
                if t.assist_time_used_s + seconds > 60:
                    return self._refused(stage,t,'cumulative assist time budget exhausted')
                charge = int(math.ceil(100 * seconds))
            if t.probes >= MAX_PROBES or self._measure_used(t, 'b_feed') + charge > MAX_B_TRAVEL:
                return self._refused(stage, t, 'frozen probe count/feed budget exhausted')
            t.probe_mode, t.probe_time_s = mode, seconds
        if stage == 'measure_withdraw':
            if t.withdrawn or t.probe_arrived is None:
                return self._refused(stage, t, 'a completed probe must precede withdrawal')
            if not self._whole(mm) or not 1 <= mm <= 200:
                return self._refused(stage, t, 'MM must be in 1..200')
            if mm > self._measure_credit(t):
                return self._refused(stage, t, 'MM exceeds remaining observed probe withdrawal credit')
            if self._measure_used(t, 'b_withdraw') + mm > MAX_B_TRAVEL:
                return self._refused(stage, t, 'frozen B withdrawal budget exhausted')
        if stage == 'measure_confirm_withdraw':
            if t.state != 'measure_withdrawing' or result not in ('arrived', 'blocked', 'indeterminate'):
                return self._refused(stage, t, 'withdraw first; RESULT=arrived|blocked|indeterminate required')
            if (result == 'arrived') != bool(t.probe_arrived) and (result == 'arrived' or t.probe_arrived):
                return self._refused(stage, t, 'actual inlet arrival cannot be invented or relabelled')
        if stage == 'measure_result' and (not t.withdrawn or not any(o['result'] == 'arrived' for o in t.observations)):
            return self._refused(stage, t, 'confirmed withdrawal and observed arrival required')
        return self._run_stage(t, stage, self._measure_body, stage, mm, result)

    @staticmethod
    def _measure_raise(why):
        raise _Halt(why, False)

    def _measure_begin(self, unit, slot, probe_unit, probe_slot, confirm, limit, probe_limit, granularity, margin, reference_limit=None):
        refuse = lambda why: QualifyOutcome(False, 'measure_begin', why, 'measure', None, self._state_name())
        if not confirm:
            return refuse('CONFIRM=1 attests B withdrawn and operator supervision')
        if self.current_trial() or self._head_for_op:
            return refuse('trial or operation already holds resources')
        if reference_limit is None:
            reference_limit = self.config.feed_to_sensor_mm
        for value, lo, hi, name in ((limit, 1, 1000, 'ACE_LIMIT'),
                                    (reference_limit, 1, self.config.feed_to_sensor_mm, 'REFERENCE_LIMIT'),
                                    (probe_limit, 1, self.config.feed_to_sensor_mm, 'PROBE_LIMIT'),
                                    (granularity, 1, 50, 'GRANULARITY'), (margin, 1, 200, 'MARGIN')):
            if not self._whole(value) or not lo <= value <= hi:
                return refuse('%s must be an integer in %d..%d' % (name, lo, hi))
        if (unit, slot) == (probe_unit, probe_slot):
            return refuse('A and B must be distinct sources')
        why = self._unit_stop_refusal(unit, probe_unit) if unit in self.units and probe_unit in self.units else ''
        if why:
            return refuse(why)
        sources, frozen, keys = [], [], ['printer:motion']
        for uid, sid in ((unit, slot), (probe_unit, probe_slot)):
            if uid not in self.units or not self._whole(sid):
                return refuse('configured UNIT and integer SLOT required for both sources')
            head = self.topology.head_for_slot(uid, sid)
            if head is None or (sources and sources[0].head != head):
                return refuse('both sources must be wired to the same head')
            d = Destination(head, uid, sid)
            driver = self.units[uid]
            snap = driver.snapshot()
            if not snap.connected or self.stop_pending.get(uid):
                return refuse('unit %s disconnected or unresolved stop' % uid)
            obligation = getattr(driver, 'has_stop_obligation', None)
            if obligation and obligation():
                return refuse('unit %s has a driver stop obligation' % uid)
            why = slot_presence_refusal(uid, sid, snap.slots)
            if why:
                return refuse(why)
            if any(not s.known_idle for s in snap.slots):
                return refuse('unit %s has non-idle or unknown motion' % uid)
            speed = getattr(getattr(driver, 'config', None), 'feed_speed', None)
            if speed is None:
                return refuse('the unit reports no feed speed')
            ident = self.identities.get(identity_key(d))
            if ident is None:
                return refuse('configured filament identity required for both sources')
            sources.append(d)
            frozen.append((snap.session, self._unit_identity(driver), ident.material, ident.nozzle_temp, speed))
            keys += unit_keys(uid, sid, driver.capabilities()) + ['unit:%s:slot:%d' % (uid, sid)]
        head = sources[0].head
        keys.append('head:' + head)
        if self.buffer_owners or self.loaded.get(head).state != 'unknown':
            return refuse('no assist ownership and unknown head required')
        caps = self.printer.capabilities().heads[head]
        if not caps.toolhead_sensor or self._presence(head, caps) is not False:
            return refuse('qualified fresh clear inlet required; clear alone is not the reference')
        n = next(self._qualify_ids)
        f = frozen[0]
        t = MeasureTrial(n, 'qualify#%d' % n, sources[0], f[0], f[1], f[2], f[3],
                         int(caps.capture_mm), int(caps.capture_step_mm), probe_limit,
                         sources=sources, source_freeze=frozen, ace_limit=limit,
                         reference_limit=reference_limit, probe_limit=probe_limit, granularity=granularity, margin=margin)
        t.routing_revision = getattr(self, 'configuration_revision', 0)
        t.printer_session = self.printer.snapshot().session
        if not self.reservations.acquire(keys, t.op):
            return refuse('measurement resources busy (both sources reserved atomically)')
        self._trial = t
        self.loaded.mark_unknown(head)
        return self._run_stage(t, 'measure_begin', self._measure_body, 'measure_begin', None, None)

    def _measure_body(self, t, op, stage, mm, result):
        why = self.revalidate(t, op, False)
        if why:
            raise _Halt(why, False)
        if stage == 'measure_begin':
            t.state = 'measure_ready'
            t.note = 'B withdrawal attested; fresh A inlet edge still required; no filament moved'
            return
        quiet = self._quiet_sensor(t.head, op)
        if quiet:
            raise _Halt(quiet, False)
        try:
            if stage == 'measure_reference':
                self._measure_clear(t)
                reached = self._measure_edge(t, op, 0, 'a_reference')
                if not reached:
                    raise _Halt('reference feed did not reach inlet; datum not established', True)
                self._measure_reverse_edge(t, op)
                t.referenced = True
                t.state = 'measure_referenced'
                t.reference_evidence = {'op_id': op, 'post_stop_clear': True,
                                        'uncertainty': 'operator must confirm repeatable stop overshoot covered by MARGIN'}
                t.note = 'post-stop reference observed; next confirmed A move attests physical compliance and margin'
            elif stage in ('measure_retract', 'measure_advance'):
                self._measure_clear(t)
                self._measure_move(t, op, 0, mm, stage == 'measure_advance', 'a_travel')
                self._measure_clear(t)
                t.coordinate += -mm if stage == 'measure_advance' else mm
                t.reference_confirmed = True
                t.state = 'measure_positioned'
                t.note = 'A commanded coordinate %d mm; not physical odometry' % t.coordinate
            elif stage == 'measure_probe':
                self._measure_clear(t)
                t.probes += 1
                t.probe_credit_initial = 0
                t.probe_credit_remaining = 0
                t.probe_debit_commanded = 0
                t.probe_segments = []
                t.probe_reverse_observed = []
                t.withdrawn = False
                t.probe_arrived = (self._measure_assist(t, op) if t.probe_mode == 'assist'
                                   else self._measure_edge(t, op, 1, 'b_feed'))
                t.state = 'measure_probed'
                t.note = 'fresh B inlet arrival' if t.probe_arrived else 'unsuccessful probe; obstruction location not established'
            elif stage == 'measure_withdraw':
                self._measure_move(t, op, 1, mm, False, 'b_withdraw')
                t.state = 'measure_withdrawing'
                t.note = 'B withdrawal commanded; operator must establish merger clearance; inlet=%r' % self._measure_inlet(t)
            elif stage == 'measure_confirm_withdraw':
                self._measure_clear(t)
                obs = {'q_mm': t.coordinate, 'result': result, 'probe': t.probes,
                       'operator_withdrawal_confirmed': True}
                t.observations.append(obs)
                low, high = self._measure_bracket(t)
                if low is not None and high is not None and low >= high:
                    raise _Halt('contradictory observed boundaries; bracket invalid', False)
                t.withdrawn = True
                t.probe_arrived = None
                t.state = 'measure_positioned'
                t.note = 'operator confirmed B clear; observation ' + result
            elif stage == 'measure_result':
                self._measure_clear(t)
                high = min(o['q_mm'] for o in t.observations if o['result'] == 'arrived')
                t.candidate = {'path_clear_mm': high + t.margin, 'commanded_upper_mm': high,
                               'margin_mm': t.margin, 'qualified': False,
                               'meaning': 'commanded-clearance candidate; validate by supervised unload'}
                t.state = 'cleaned'
                t.note = 'candidate only; no configuration or head-state writes; resolve/recover assesses filament'
        finally:
            note = self._restore_quieted(op)
            if note:
                raise _Halt('sensor restore failed: ' + note, False)

    def _measure_inlet(self, t):
        caps = self.printer.capabilities().heads[t.head]
        return self._presence(t.head, caps) if caps.toolhead_sensor else None

    def _measure_clear(self, t):
        if self._measure_inlet(t) is not False:
            raise _Halt('fresh qualified inlet must remain clear; position uncertain', True)

    def _measure_move(self, t, op, index, mm, forward, kind):
        d = t.sources[index]
        unit = self.units[d.unit]
        sub = op + ':source%d' % index
        self._track_slot(op, d.unit, d.slot)
        why = self.revalidate(t, op, False)
        if why:
            raise _Halt(why, False)
        entry = t.attempt(sub, 'ace', mm, kind)
        if kind == 'b_withdraw':
            self._measure_telemetry_before(t, entry, unit, d.slot)
            # Debit BEFORE submission and never refund a submitted/uncertain move.
            self._measure_credit(t, -mm)
            t.probe_debit_commanded += mm
            entry['withdrawal_debit_mm'] = mm
        issued = {}
        def issue(s):
            issued['called'] = True
            r = (unit.feed if forward else unit.retract)(d.slot, mm, self.config.retract_timeout_s, s)
            issued['ok'] = r.ok
            return r
        if index == 0:
            ps, us = self.printer.snapshot(), unit.snapshot()
            w = self._arm(lambda e: (e.source == 'printer' and e.session == ps.session and e.seq > ps.seq
                                    and e.kind == EventKind.SENSOR_CHANGED and e.data.get('head') == t.head
                                    and e.data.get('present') is True)
                          or (e.source == d.unit and e.session == us.session and e.op_id == sub
                              and e.kind in (EventKind.MOTION_DONE, EventKind.MOTION_FAULT)),
                          self.config.retract_timeout_s, op)
            try:
                if self._aborting(op):
                    raise _Halt('aborted before A submission', False)
                reply = issue(sub)
                if not reply.ok:
                    t.drop(entry)
                    raise _Halt('A move refused: ' + reply.reason, False)
                self._settle(w)
                ok = w.result == 'event' and w.event.kind == EventKind.MOTION_DONE
                self.last_motion_reason = w.event.kind if w.event else str(w.result)
            finally:
                w.cancel()
        else:
            ok = self._motion(unit, d.slot, sub, issue, self.config.retract_timeout_s)
        if not ok:
            if self._nothing_submitted(issued) and entry in t.attempted:
                if kind == 'b_withdraw':
                    self._measure_credit(t, mm)
                    t.probe_debit_commanded -= mm
                t.drop(entry)
            raise _Halt('bounded source motion failed: ' + str(self.last_motion_reason), True)
        if not self._confirmed_stop(unit, d.slot, sub + ':stop'):
            raise _Halt('source stop unconfirmed', True)
        t.settle(entry)
        why = self._measure_live_guard(t)
        if why:
            raise _Halt(why, True)
        self._measure_telemetry(entry, unit, d.slot)
        if kind == 'b_withdraw':
            record = self._measure_validate_telemetry(t, entry, unit, d.slot, forward=False)
            observed = abs(record['decoder_mm'])
            charge = max(mm, observed + 3)
            self._measure_credit(t, -(charge - mm))
            entry['withdrawal_debit_mm'] = charge
            t.probe_reverse_observed.append({'op_id': sub, 'decoder_mm': record['decoder_mm'],
                                             'charged_mm': charge, 'commanded_mm': mm})
            if self._measure_credit(t) < 0:
                raise _Halt('observed reverse exceeds remaining probe withdrawal allowance; no corrective move', True)

    @staticmethod
    def _measure_credit(t, delta=0):
        """One debit policy: the remaining withdrawal credit, debited before submission."""
        value = t.probe_credit_remaining + delta
        if delta:
            t.probe_credit_remaining = value
        return value

    @staticmethod
    def _measure_telemetry(entry, unit, slot):
        report = getattr(unit, 'slot_report', None)
        if report:
            try:
                row = report()[slot]
                entry['telemetry_slot'] = row.get('index')
                entry['telemetry'] = copy.deepcopy(row.get('telemetry'))
            except (IndexError, KeyError, TypeError, AttributeError):
                entry['telemetry'] = None

    def _measure_telemetry_before(self, t, entry, unit, slot):
        entry['telemetry_requested_after'] = self.clock.now()
        entry['telemetry_previous_generation'] = t.telemetry_generations.get((unit.unit_id, slot), -1)
        report = getattr(unit, 'slot_report', None)
        if report:
            try:
                # The driver generation is unit-global, not per-slot; a new B feed
                # must also be newer than A's most recently captured generation.
                for row in report():
                    generation = row.get('telemetry', {}).get('generation')
                    if isinstance(generation, int) and not isinstance(generation, bool):
                        entry['telemetry_previous_generation'] = max(entry['telemetry_previous_generation'], generation)
            except (IndexError, KeyError, TypeError, AttributeError):
                pass

    def _measure_validate_telemetry(self, t, entry, unit, slot, forward, assist=False):
        record = entry.get('telemetry')
        def invalid(why):
            raise _Halt('invalid probe telemetry: ' + why, True)
        if not isinstance(record, dict):
            invalid('missing per-move observation')
        identity = getattr(getattr(unit, 'identity', None), 'uid', None)
        if (entry.get('telemetry_slot') != slot or record.get('unit') != unit.unit_id
                or record.get('session') != unit.snapshot().session or record.get('op_id') != entry['id']
                or identity is None or record.get('identity') != list(identity)):
            invalid('slot/unit/operation/session/identity attribution mismatch')
        generation = record.get('generation')
        if (not isinstance(generation, int) or isinstance(generation, bool)
                or generation <= entry['telemetry_previous_generation']):
            invalid('stale or reused generation')
        if (record.get('valid') is not True or record.get('stale') is not False
                or record.get('attribution_failed') or record.get('padded')
                or record.get('completion') not in (EventKind.MOTION_DONE, EventKind.MOTION_STOPPED)
                or record.get('kind') != ('assisting' if assist else ('feeding' if forward else 'rollback'))
                or record.get('direction') != ('feed' if forward else 'rollback')
                or isinstance(record.get('requested_mm'), bool)
                or record.get('requested_mm') != (None if assist else entry['mm'])):
            invalid('not a valid, attributable completed bounded directional move')
        fields = ('decoder_mm', 'motor_length_mm', 'motor_steps', 'start_written_at',
                  'read_requested_at', 'received_at')
        if any(isinstance(record.get(k), bool) or not isinstance(record.get(k), (int, float))
               or not math.isfinite(record[k]) for k in fields):
            invalid('nonfinite or missing siblings/timestamps')
        if record.get('start_handle') is None:
            invalid('write handle unavailable')
        if not (entry['telemetry_requested_after'] <= record['start_written_at']
                <= record['read_requested_at'] <= record['received_at'] <= self.clock.now()):
            invalid('write/read attribution not ordered within this move')
        flags = record.get('fields_valid')
        if not isinstance(flags, dict) or any(flags.get(k) is not True for k in ('steps', 'length', 'decoder')):
            invalid('wire siblings not all valid')
        # Operator rule: any movement counts; this envelope only rejects garbage (torn) reads.
        envelope = ((record['read_requested_at'] - record['start_written_at']) * 100 + 50 if assist
                    else entry['mm'] * 2 + 50)
        if (abs(record['decoder_mm']) > envelope or abs(record['motor_length_mm']) > envelope
                or abs(record['motor_steps']) > envelope * 12.34855 + 6):
            invalid('outside commanded envelope')
        # ACE 2 V1.1.31 reports motor length and steps as unsigned
        # magnitudes in both directions.  Only the filament decoder carries
        # the rollback sign (for example: length 4, steps 51, decoder -3).
        # Use that signed observation for direction while still rejecting
        # malformed negative motor magnitudes.
        if (record['motor_length_mm'] < 0 or record['motor_steps'] < 0
                or (forward and record['decoder_mm'] < 0)
                or (not forward and record['decoder_mm'] > 0)):
            invalid('wrong encoder direction')
        if assist and abs(record['decoder_mm']) > t.probe_limit:
            invalid('assist exceeded post-stop PROBE_LIMIT observation cap')
        t.telemetry_generations[(unit.unit_id, slot)] = generation
        return record

    def _measure_assist_event(self, event):
        watch = getattr(self, '_measure_assist_watch', None)
        if not watch or not watch['active']:
            return
        if (event.source == 'printer' and event.session == watch['printer_session']
                and event.seq > watch['printer_seq'] and event.kind == EventKind.SENSOR_CHANGED
                and event.data.get('head') == watch['head'] and event.data.get('present') is True):
            watch['arrival'] = True
            self._measure_assist_immediate_stop(watch, 'inlet_arrival')
        elif (event.source == watch['unit'].unit_id and event.session == watch['unit_session']
              and (event.kind == EventKind.CONNECTION_LOST or
                   (event.kind == EventKind.MOTION_FAULT and event.op_id == watch['sub']))):
            watch['failure'] = str(event.data.get('reason', event.kind))
            self._measure_assist_immediate_stop(watch, 'fault')

    def _measure_assist_immediate_stop(self, watch, reason):
        if not watch['active'] or watch['stopped']:
            return
        watch['stopped'] = True
        watch['stop_reason'] = reason
        watch['stop_requested_at'] = self.clock.now()
        watch['owner']['edge_stop'] = True
        try:
            result = watch['unit'].stop(watch['slot'], watch['sub'] + ':immediate-stop')
            if not result.ok:
                self.stop_pending[watch['unit'].unit_id] = True
        except Exception:
            self.stop_pending[watch['unit'].unit_id] = True

    def _measure_assist(self, t, op):
        d = t.sources[1]
        unit = self.units[d.unit]
        why = self.revalidate(t, op, False)
        if why:
            raise _Halt(why, False)
        self._measure_clear(t)
        if t.head in self.buffer_owners:
            raise _Halt('assist owner already exists', False)
        snap, ps = unit.snapshot(), self.printer.snapshot()
        owner = dict(id=op+':assist', head=d.head, unit=d.unit, slot=d.slot, session=snap.session,
                     state='starting', reason='', destination=d, qualification=True, parent=op,
                     mode='buffer', direction='feed', regulation='buffer; no physical distance bound')
        sub = owner['id'] + ':start'
        t.assist_observation = {'op_id':sub, 'outcome':'indeterminate', 'acknowledged':False,
                                'host_time_limit_s':t.probe_time_s, 'confirmed_off':False,
                                'stop_reason':'not attempted'}
        entry = t.attempt(sub, 'ace', int(math.ceil(100*t.probe_time_s)), 'b_feed')
        entry['mode'] = 'assist'
        entry['host_time_limit_s'] = t.probe_time_s
        self._measure_telemetry_before(t, entry, unit, d.slot)
        t.assist_time_used_s += t.probe_time_s
        self.buffer_owners[d.head] = owner
        self._track_slot(op, d.unit, d.slot)
        start = self.clock.now()
        watch = dict(unit=unit, slot=d.slot, head=d.head, owner=owner, sub=sub,
                     unit_session=snap.session, printer_session=ps.session, printer_seq=ps.seq,
                     active=True, stopped=False, arrival=False, failure='', stop_reason='')
        self._measure_assist_watch = watch
        if not getattr(self, '_measure_assist_printer_subscribed', False):
            self.printer.subscribe(self._measure_assist_event)
            self._measure_assist_printer_subscribed = True
        # Subscribe once per driver lifetime, including a replaced/reconnected driver.
        subscribed = getattr(self, '_measure_assist_units', None)
        if subscribed is None:
            subscribed = self._measure_assist_units = {}
        if subscribed.get(d.unit) is not unit:
            def unit_event(event, driver=unit):
                current = getattr(self, '_measure_assist_watch', None)
                if current and current['unit'] is driver and self.units.get(driver.unit_id) is driver:
                    self._measure_assist_event(event)
            unit.subscribe(unit_event)
            subscribed[d.unit] = unit
        inlet_waiter = self._arm(lambda e: e.source == 'printer' and e.session == ps.session
                                 and e.seq > ps.seq and e.kind == EventKind.SENSOR_CHANGED
                                 and e.data.get('head') == d.head and e.data.get('present') is True,
                                 t.probe_time_s, op)
        waiter = self._arm(lambda e: e.source == d.unit and e.session == snap.session
                           and e.seq > snap.seq and e.op_id == sub
                           and e.kind in (EventKind.ASSIST_READY, EventKind.MOTION_FAULT),
                           t.probe_time_s, op)
        def deadline():
            if getattr(self, '_measure_assist_watch', None) is watch:
                self._measure_assist_immediate_stop(watch, 'host_deadline')
        self.clock.schedule(start+t.probe_time_s, deadline)
        acknowledged = False
        try:
            self._measure_clear(t)
            why = (self._aborting(op) or self._measure_live_guard(t)
                   or self._unit_stop_refusal(*(source.unit for source in t.sources)))
            if watch['stopped'] or watch['arrival'] or why:
                raise _Halt('assist not submitted after stop/guard change: '+str(why or watch['stop_reason']),False)
            reply = unit.assist(d.slot, True, sub)
            if not reply.ok:
                watch['failure'] = 'assist rejected: ' + reply.reason
            if waiter.result == 'event' and waiter.event.kind == EventKind.ASSIST_READY:
                acknowledged = True
                owner['state'] = 'enabled'
            while not watch['stopped'] and not watch['failure']:
                why = (self._aborting(op) or self._measure_live_guard(t)
                       or self._unit_stop_refusal(*(source.unit for source in t.sources)))
                if why:
                    watch['failure'] = str(why)
                    break
                if waiter.result == 'event':
                    if waiter.event.kind == EventKind.MOTION_FAULT:
                        watch['failure'] = str(waiter.event.data.get('reason', 'assist fault'))
                        break
                    acknowledged = True
                    owner['state'] = 'enabled'
                if self.clock.now() >= start+t.probe_time_s:
                    deadline()
                    break
                self.config.pump()
        except Exception as exc:
            t.assist_observation['reason'] = 'assist stage raised: '+str(exc)
            raise
        finally:
            self._measure_assist_immediate_stop(watch, 'exit')
            watch['active'] = False
            waiter.cancel()
            inlet_waiter.cancel()
            stopped = False
            try:
                stopped = self._stop_buffer(d.head)
            finally:
                self._measure_assist_watch = None
                t.assist_observation.update(acknowledged=acknowledged,
                    stop_requested_after_s=watch.get('stop_requested_at',self.clock.now())-start,
                    stop_reason=watch['stop_reason'], confirmed_off=stopped)
        if not stopped:
            raise _Halt('assist stop unconfirmed; reservations retained', True)
        t.settle(entry)
        self._measure_telemetry(entry,unit,d.slot)
        t.assist_observation['telemetry'] = copy.deepcopy(entry.get('telemetry'))
        why = (watch['failure'] or self._aborting(op) or self._measure_live_guard(t)
               or self._unit_stop_refusal(*(source.unit for source in t.sources)))
        if why:
            raise _Halt(str(why), True)
        reading = self._measure_inlet(t)
        if reading is None or bool(reading) != bool(watch['arrival']):
            raise _Halt('inlet observation unavailable or inconsistent after assist stop',True)
        arrived = watch['arrival'] and reading is True
        t.assist_observation['outcome'] = 'inlet_arrival' if arrived else 'no_inlet_arrival'
        if not acknowledged:
            raise _Halt('assist start acknowledgement unavailable; diagnostic observation only, zero credit',False)
        record = self._measure_validate_telemetry(t, entry,unit,d.slot,forward=True,assist=True)
        credit = math.floor(max(0,record['decoder_mm']-3))
        if credit<=0:
            raise _Halt('probe source not advancing at the ACE; obstruction location not established',False)
        t.probe_credit_initial = credit               # valid, attributed decoder telemetry IS the evidence
        t.probe_credit_remaining = credit
        t.assist_observation['withdrawal_policy'] = 'attributed telemetry'
        t.probe_segments.append({'op_id':sub, 'credit_mm':credit, 'telemetry':copy.deepcopy(record)})
        return arrived

    def _measure_edge(self, t, op, index, kind):
        # A shallow coordinator view supplies private bounded feed settings without mutating the
        # live coordinator/config while its waits yield to reactor callbacks.
        why = self.revalidate(t, op, False)
        if why:
            raise _Halt(why, False)
        view = copy.copy(self)
        envelope = t.reference_limit if index == 0 else t.probe_limit
        view.config = replace(self.config, feed_to_sensor_mm=envelope,
                              feed_retry_mm=min(self.config.feed_retry_mm, envelope // 2))
        d = t.sources[index]
        self._track_slot(op, d.unit, d.slot)
        def done(entry):
            why = (self._aborting(op) or self._measure_live_guard(t)
                   or self._unit_stop_refusal(*(source.unit for source in t.sources)))
            if why:
                raise _Halt(why, True)
            t.settle(entry)
            self._measure_telemetry(entry, self.units[d.unit], d.slot)
            if index == 1:
                record = self._measure_validate_telemetry(t, entry, self.units[d.unit], d.slot, forward=True)
                credit = math.floor(max(0, record['decoder_mm'] - 3))
                if credit <= 0 or record.get('classification') != 'motion_observed':
                    raise _Halt('probe source not advancing at the ACE; obstruction/location not established', True)
                t.probe_credit_initial += credit
                t.probe_credit_remaining += credit
                t.probe_segments.append({'op_id': entry['id'], 'credit_mm': credit, 'telemetry': copy.deepcopy(record)})
        def attempt(sub, mm):
            why = (self._aborting(op) or self._measure_live_guard(t)
                   or self._unit_stop_refusal(*(source.unit for source in t.sources)))
            if why:
                raise _Halt(why, False)
            entry = t.attempt(sub, 'ace', mm, kind)
            if index == 1:
                self._measure_telemetry_before(t, entry, self.units[d.unit], d.slot)
            return entry
        r = edge_feed(view, d, op, on_attempt=attempt,
                      on_done=done, on_rejected=t.drop)
        self.edge_feed_status = view.edge_feed_status
        why = self._measure_live_guard(t)
        if why:
            raise _Halt(why, True)
        if r.ok:
            return True
        if r.reason == 'edge feed ended before the inlet sensor saw filament; distance budget exhausted':
            return False
        raise _Halt(r.reason, True)

    def _measure_reverse_edge(self, t, op):
        why = self.revalidate(t, op, False)
        if why:
            raise _Halt(why, True)
        d = t.sources[0]
        u = self.units[d.unit]
        sub = op + ':reference_reverse'
        p, us = self.printer.snapshot(), u.snapshot()
        w = self._arm(lambda e: (e.source == 'printer' and e.session == p.session and e.seq > p.seq
                                and e.kind == EventKind.SENSOR_CHANGED and e.data.get('head') == t.head
                                and e.data.get('present') is False)
                      or (e.source == d.unit and e.session == us.session and e.op_id == sub
                          and e.kind in (EventKind.MOTION_DONE, EventKind.MOTION_FAULT)),
                      self.config.retract_timeout_s, op)
        entry = t.attempt(sub, 'ace', t.reference_limit, 'a_reference')
        self._track_slot(op, d.unit, d.slot)
        try:
            r = u.retract(d.slot, t.reference_limit, self.config.retract_timeout_s, sub)
            if not r.ok:
                t.drop(entry)
                raise _Halt('reference reverse refused: ' + r.reason, False)
            self._settle(w)
            edge = w.result == 'event' and w.event.kind == EventKind.SENSOR_CHANGED
            if not self._confirmed_stop(u, d.slot, sub + ':stop'):
                raise _Halt('reference reverse stop unconfirmed', True)
            if not edge or self._measure_inlet(t) is not False:
                raise _Halt('fresh reference clear edge not established', True)
            why = self._measure_live_guard(t)
            if why:
                raise _Halt(why, True)
            t.settle(entry)
            self._measure_telemetry(entry, u, d.slot)
        finally:
            w.cancel()

    @staticmethod
    def _measure_a_used(t):
        return sum(a['mm'] for a in t.attempted if a['kind'] == 'a_travel')

    @staticmethod
    def _measure_used(t, kind):
        return sum(a['mm'] for a in t.attempted if a['kind'] == kind)

    @staticmethod
    def _measure_bracket(t):
        lows = [o['q_mm'] for o in t.observations if o['result'] == 'blocked']
        highs = [o['q_mm'] for o in t.observations if o['result'] == 'arrived']
        return max(lows) if lows else None, min(highs) if highs else None

    def _measure_source_trial(self, t, index):
        f = t.source_freeze[index]
        return replace(t, destination=t.sources[index], unit_session=f[0], unit_identity=f[1],
                       material=f[2], nozzle_temp=f[3])

    def _measure_live_guard(self, t):
        guard = getattr(self, 'qualification_guard', None)
        why = guard() if guard else ''
        if why:
            return why
        if getattr(self, 'configuration_revision', 0) != t.routing_revision:
            return 'routing/configuration changed during measurement'
        for d, f in zip(t.sources, t.source_freeze):
            u = self.units.get(d.unit)
            if u is None:
                return 'source removed during measurement'
            snap = u.snapshot()
            if not snap.connected or snap.session != f[0] or snap.fault or self._unit_identity(u) != f[1]:
                return 'source session/identity/fault changed during measurement'
            why = slot_presence_refusal(d.unit, d.slot, snap.slots)
            if why:
                return why
            if self.topology.head_for_slot(d.unit, d.slot) != t.head:
                return 'source wiring changed during measurement'
            ident = self.identities.get(identity_key(d))
            if ident is None or (ident.material, ident.nozzle_temp) != (f[2], f[3]):
                return 'source filament identity changed during measurement'
            speed = getattr(getattr(u, 'config', None), 'feed_speed', None)
            if speed != f[4]:
                return 'source feed speed changed during measurement'
        ps = self.printer.snapshot()
        if ps.session != t.printer_session:
            return 'printer session changed during measurement'
        mounted = getattr(self.printer, 'mounted', None)
        if ps.active_head != t.head or not (mounted(t.head) if mounted else ps.mounted.get(t.head, False)):
            return 'mounted head changed during measurement'
        park = getattr(self.printer, 'at_park', None)
        if park is None or not park(t.head)[0]:
            return 'park position unavailable or changed during measurement'
        if not self.printer.capabilities().heads[t.head].toolhead_sensor:
            return 'inlet qualification lost during measurement'
        return ''

    def _settle(self, waiter):
        t = self.current_trial()
        # Safety-stop and recovery waits are exempt: invalid source state must never prevent stop.
        if not isinstance(t, MeasureTrial) or not t.owns(waiter.op_id) or 'stop' in waiter.op_id:
            return super()._settle(waiter)
        while waiter.result is None:
            if self._aborting(waiter.op_id) or self._measure_live_guard(t):
                waiter.cancel()
                break
            self.config.pump()
        return waiter

    def _move_guard(self, t):
        if not isinstance(t, MeasureTrial):
            return super()._move_guard(t)
        why = self._unit_stop_refusal(*(d.unit for d in t.sources))
        if why:
            return why
        for i in range(2):
            why = super()._move_guard(self._measure_source_trial(t, i))
            if why:
                return why
        return ''

    def revalidate(self, t, op, need_temp):
        if not isinstance(t, MeasureTrial):
            return super().revalidate(t, op, need_temp)
        if getattr(self, 'configuration_revision', 0) != t.routing_revision:
            return 'routing/configuration revision changed since measurement entry'
        for i in range(2):
            why = super().revalidate(self._measure_source_trial(t, i), op, False)
            if why:
                return why
            d, f = t.sources[i], t.source_freeze[i]
            driver = self.units[d.unit]
            speed = getattr(getattr(driver, 'config', None), 'feed_speed', None)
            if speed != f[4]:
                return 'feed speed changed'
        why = self._unit_stop_refusal(*(d.unit for d in t.sources))
        if why:
            return why
        for d, f in zip(t.sources, t.source_freeze):
            u = self.units[d.unit]
            if not u.snapshot().connected or u.snapshot().session != f[0] or self._unit_identity(u) != f[1]:
                return 'source connection/session changed while settling'
        return self._measure_live_guard(t)

    def _ace_stop(self, t, op, notes):
        if not isinstance(t, MeasureTrial):
            return super()._ace_stop(t, op, notes)
        # Send BOTH emergency stops before yielding for either source's confirmation.
        for i, d in enumerate(t.sources):
            u = self.units.get(d.unit)
            self._track_slot(op, d.unit, d.slot)
            if u is not None:
                try:
                    u.stop(d.slot, op + ':immediate:%d' % i)
                except Exception:
                    self.stop_pending[d.unit] = True
        for i in range(2):
            super()._ace_stop(self._measure_source_trial(t, i), op + ':source%d' % i, notes)

    def _trial_motion_uncertain(self, t):
        why = super()._trial_motion_uncertain(t)
        if isinstance(t, MeasureTrial):
            obligations = self._unit_stop_refusal(*(d.unit for d in t.sources))
            if why or obligations:
                t.candidate = None
            return why or obligations
        return why

    def _assess_guard(self, t):
        if isinstance(t, MeasureTrial):
            why = self._unit_stop_refusal(*(d.unit for d in t.sources))
            if why:
                t.candidate = None
                return why
        return super()._assess_guard(t)

    def _halt(self, t, op, stage, reason, ace_stop):
        if isinstance(t, MeasureTrial):
            t.candidate = None
            t.probe_credit_remaining = 0
        return super()._halt(t, op, stage, reason, ace_stop)

    def qualify_stop(self, trial_id):
        t = self.current_trial()
        if isinstance(t, MeasureTrial) and trial_id == t.id:
            return self._measure_escape(t, False)
        return super().qualify_stop(trial_id)

    def qualify_abort(self, trial_id):
        t = self.current_trial()
        if isinstance(t, MeasureTrial) and trial_id == t.id:
            return self._measure_escape(t, True)
        return super().qualify_abort(trial_id)

    def _measure_escape(self, t, abort):
        stage = 'abort' if abort else 'stop'
        op = t.next_op(stage)
        notes = self._escape(t, op, True)
        t.state = 'aborted' if abort else 'stopped'
        t.candidate = None
        t.note = 'measurement %s; reservations held until recovery%s' % (t.state, '; '.join(notes))
        return QualifyOutcome(not notes, stage, t.note, op, t.id, t.state)

    @staticmethod
    def _next_stages(t):
        if isinstance(t, MeasureTrial):
            if t.state == 'aborted':
                return ('OPENACE_RECOVER',)
            if t.state == 'stopped':
                return ('stop', 'abort')
            return ('resolve CONFIRM=1 RESULT=clear|filament', 'abort') if t.state == 'cleaned' else ('measure_*', 'stop', 'abort')
        from .qualify import QualifyMixin
        return QualifyMixin._next_stages(t)

    def qualification_status(self):
        out = super().qualification_status()
        t = self._trial
        if isinstance(t, MeasureTrial):
            low, high = self._measure_bracket(t)
            valid = (t.state not in ('stopped', 'aborted') and not t.uncertain
                     and not any(self.stop_pending.get(d.unit) or
                                 getattr(self.units[d.unit], 'stop_obligations', lambda: ())()
                                 for d in t.sources))
            midpoint = (low + high) // 2 if valid and low is not None and high is not None and high - low > t.granularity else None
            out.update(mode='measure', probe_unit=t.sources[1].unit, probe_slot=t.sources[1].slot,
                       coordinate_mm=t.coordinate, routing_revision=t.routing_revision, reference=t.reference_evidence, withdrawn=t.withdrawn,
                       observations=list(t.observations), candidate=t.candidate, bracket_valid=valid,
                       bracket={'low_mm': low, 'high_mm': high, 'suggested_q_mm': midpoint},
                       budgets={'a_remaining_mm': t.ace_limit-self._measure_a_used(t),
                                'b_feed_remaining_mm': MAX_B_TRAVEL-self._measure_used(t, 'b_feed'),
                                'b_withdraw_remaining_mm': MAX_B_TRAVEL-self._measure_used(t, 'b_withdraw'),
                                'probes_remaining': MAX_PROBES-t.probes,
                                'per_probe_mm': t.probe_limit, 'margin_mm': t.margin,
                                'reference_envelope_mm': t.reference_limit,
                                'reference_attempted_mm': self._measure_used(t, 'a_reference'),
                                'reference_forward_attempted_mm': sum(a['mm'] for a in t.attempted
                                    if a['kind'] == 'a_reference' and not a['id'].endswith(':reference_reverse')),
                                'reference_reverse_attempted_mm': sum(a['mm'] for a in t.attempted
                                    if a['kind'] == 'a_reference' and a['id'].endswith(':reference_reverse'))},
                       assist_probe={'mode':t.probe_mode,'time_limit_s':t.probe_time_s,
                                     'cumulative_time_s':t.assist_time_used_s,
                                     'observation':t.assist_observation},
                       probe_withdrawal={'initial_credit_mm': t.probe_credit_initial,
                                         'remaining_credit_mm': t.probe_credit_remaining,
                                         'commanded_debit_mm': t.probe_debit_commanded,
                                         'segments': t.probe_segments, 'reverse_observations': t.probe_reverse_observed})
        return copy.deepcopy(out)
