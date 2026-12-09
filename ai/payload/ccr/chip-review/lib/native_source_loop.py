"""Live source bookkeeping around the normal OpenCode primary agent.

No prompts, sessions, dispatch or model resumption. Changed state is retained;
unchanged polls do not grow logs. Errors stop supervision without releasing
claims or pretending that the original full review was accepted.
"""
import copy
import math
from pathlib import Path
import threading

import native_delivery as delivery
import staged_occupancy as occupancy


class SourceLoop:
    def __init__(self,coordinator,output,*,interval=5,kind='source'):
        if kind not in ('source','facet','review'):raise ValueError('Original source/facet/review loop kind required')
        if type(interval) not in (int,float) or not math.isfinite(interval) or not .01<=interval<=30:
            raise ValueError('Source loop interval must be finite, between .01 and 30 seconds')
        self.coordinator=coordinator;self.output=Path(output).resolve();self.interval=interval
        self.kind=kind
        self.done=threading.Event();self.lock=threading.RLock();self.thread=None
        self.last=None;self.error=None;self.sequence=0;self.status='not_started'
        self.gate_waits=0

    def _retain(self,result):
        supervisor=self.coordinator.supervisor
        state=occupancy.transaction(supervisor.binding,'status')['state']
        # The hook can change occupancy after tick; log identities and flags
        # from this same ledger snapshot, not stale coordinator projections.
        assessments=copy.deepcopy(result['assessments'])
        if any('claim_active_now' in row for row in assessments.values()):
            active=occupancy.replay(supervisor.binding,state)['active']
            for invocation,row in assessments.items():
                tracked=result['owners'].get(invocation)
                if tracked is None or tracked.get('owner')!=row.get('owner') or not tracked.get('claim_id'):
                    raise ValueError('Loop assessment lacks original tracked owner/claim')
                claim=active.get(tracked['owner'])
                row['claim_active_now']=bool(claim and claim['claim_id']==tracked['claim_id'])
                row['owner_active_phase']=claim['slot'] if claim else None
        compact={'owners':{key:{name:row.get(name) for name in ('owner','session','claim_id','phase','status')}
            for key,row in result['owners'].items()},
            'assessments':{key:{name:row.get(name) for name in ('owner','status','claim_retained','reason',
                'claim_active_now','owner_active_phase')}
                for key,row in assessments.items()},'occupancy_fingerprint':state['fingerprint']}
        with self.lock:
            if self.last==compact:return
            if self.sequence>=occupancy.event_limit(supervisor.binding)*4:
                raise ValueError('Source loop changed-state budget exceeded; retain claims')
            delivery.publish(self.output/f'change-{self.sequence:06}.json',{
                'format':f'ccr-native-{self.kind}-loop-change/v1','sequence':self.sequence,**compact,
                'model_dispatched':False,'whole_staged_loop_accepted':False})
            self.last=compact;self.sequence+=1

    def _run(self):
        try:
            while not self.done.is_set():
                try:self._retain(self.coordinator.tick())
                except occupancy.OccupancyBusy:
                    # Verify the owned process is still live before waiting.
                    # Do not retry drift/evidence errors or expire occupancy.
                    self.coordinator.supervisor.host.client_environment()
                    with self.lock:self.gate_waits+=1
                self.done.wait(self.interval)
        except Exception as error:
            with self.lock:self.error={'type':type(error).__name__,'reason':str(error)[:1000]}
            self.done.set()
        finally:
            with self.lock:self.status='failed' if self.error else 'stopped'
            delivery.publish(self.output/'terminal.json',self.snapshot())

    def start(self):
        with self.lock:
            if self.thread is not None or self.output.exists():raise ValueError('Source loop must start once in a fresh directory')
            supervisor=self.coordinator.supervisor
            if not self.output.is_relative_to(supervisor.host.work/'output'):
                raise ValueError('Source loop output outside original review')
            supervisor.host.client_environment()
            self.output.mkdir(mode=0o700);self.status='running'
            self.thread=threading.Thread(target=self._run,name=f'ccr-{self.kind}-bookkeeping',daemon=False)
            self.thread.start()
        return self

    def snapshot(self):
        with self.lock:
            return {'format':f'ccr-native-{self.kind}-loop/v1','status':self.status,'error':copy.deepcopy(self.error),
                'changes':self.sequence,'state':copy.deepcopy(self.last),'model_dispatched':False,
                'transient_gate_waits':self.gate_waits,
                'whole_staged_loop_accepted':False,'technical_accepted':False}

    def stop(self):
        if self.thread is None:raise ValueError('Source loop has not started')
        self.done.set();self.thread.join(timeout=60)
        if self.thread.is_alive():raise ValueError('Source bookkeeping still live; do not declare it stopped or accepted')
        return self.snapshot()
