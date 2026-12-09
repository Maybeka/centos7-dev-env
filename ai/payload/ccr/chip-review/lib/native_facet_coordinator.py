"""Automatic facet custody around native primary decisions; no model dispatch.

Adopt actual bound claims, supervise typed failures, seal and independently
release completed receipts. Invalid results require explicit recovery.
"""
import copy
import json
from pathlib import Path
import subprocess
import sys
import uuid

import chip_review as review
import native_delivery as delivery
import native_failure_custody as custody
import native_facet_release as admission
from native_host import private_file
import staged_bridge as bridge
import staged_occupancy as occupancy
import staged_receipt as receipts
import native_continuation_facet_claim as continuation
import native_continuation_facet_delivery as capsules
import native_continuation_facet_commit as cross_commit


class FacetCoordinator:
    def __init__(self,supervisor,original,*,kind='facet'):
        if kind not in ('facet','correction'):raise ValueError('Original facet/correction coordinator kind required')
        if (supervisor.receipt_binding!=original.get('receipts')
            or bridge.occupancy_binding(original)!=supervisor.binding):
            raise ValueError('Facet coordinator requires original full bridge/supervisor binding')
        self.supervisor=supervisor;self.original=copy.deepcopy(original);self.assessments={};self.kind=kind
        self.input=supervisor.output/(kind+'-bridge-input.json')
        delivery.publish(self.input,{'format':f'ccr-native-{kind}-coordinator-input/v1','bridge_binding':self.original})
        self.sha=custody.digest(custody.read(self.input))

    def _seal(self,row):
        host=self.supervisor.host
        host.require_child_inactive(self.supervisor.guard.parent_id,row['owner'],row['session'])
        prefix=self.supervisor.output/('facet-worker-'+uuid.uuid4().hex)
        stdout=Path(str(prefix)+'.stdout');stderr=Path(str(prefix)+'.stderr')
        with private_file(stdout) as out,private_file(stderr) as err:
            process=subprocess.run([sys.executable,str(Path(__file__).with_name('native_facet_receipt_worker.py')),
                '--input',str(self.input),'--input-sha256',self.sha,'--owner',row['owner'],'--session',row['session'],
                '--phase',row['phase'],'--claim-id',row['claim_id']],cwd=host.work,env=host.client_environment(),
                stdout=out,stderr=err,timeout=180)
        host.client_environment();raw=custody.read(stdout)
        if len(raw)>1024*1024:raise ValueError('Facet worker response exceeds bound')
        result=json.loads(raw)
        if process.returncode or result.get('status')!='recorded' or result.get('completion_status')!='completed':
            raise ValueError('Facet receipt worker refused; retain claim')

    def _commit_cross_attempt(self,row,assessment):
        """Observe/capture once, then submit through the original independent gate.

        Never manufacture a same-run source receipt. A busy capture/commit may
        already have retained create-only artifacts; it needs explicit recovery,
        not an implicit retry or overwrite.
        """
        if row['phase']!='followup-01':
            raise ValueError('Cross-attempt supervisor currently requires the original first assigned batch')
        saved=assessment.get('delivery_capsule')
        if saved is None:
            paths,_=self.supervisor._capture([self.supervisor.guard.parent_id,row['session']])
            saved=capsules.capture(self.original,self.supervisor.host,row['owner'],row['claim_id'],
                paths[self.supervisor.guard.parent_id],paths[row['session']])
            assessment['delivery_capsule']=copy.deepcopy(saved)
            assessment['delivery_capsule_sha256']=delivery.digest(receipts.ordinary(saved['delivery']))
        if saved['status']!='captured' or saved.get('whole_task_delivered') is not True:
            raise ValueError('Cross-attempt supervisor requires complete new source/context delivery')
        return cross_commit.commit(self.original,self.supervisor.host,saved['delivery'],
            assessment['delivery_capsule_sha256'],owner=row['owner'],claim_id=row['claim_id'])

    def tick(self):
        supervisor=self.supervisor
        with supervisor.lock:
            supervisor._manifest()
            if custody.digest(custody.read(self.input))!=self.sha:raise ValueError('Original facet coordinator input changed')
            state=occupancy.transaction(supervisor.binding,'status')['state'];replay=occupancy.replay(supervisor.binding,state)
            for owner,active in replay['active'].items():
                if not self.matches(active['slot']):continue
                native=replay['native_invocations'].get(active['claim_id'])
                if native is None:continue
                if native['parent_id']!=supervisor.guard.parent_id:raise ValueError('Original facet coordinator parent differs')
                if native['invocation'] not in supervisor.tracked:
                    supervisor.register(owner,native['child_id'],native['invocation'],active['claim_id'],
                        phase=active['slot'],adopt_hook_binding=True)
            observed=supervisor.poll()
            for invocation,row in list(supervisor.tracked.items()):
                if not self.matches(row.get('phase','')) or row['status']!='awaiting_review_receipt':continue
                prior=self.assessments.get(invocation)
                if prior and prior['status']!='waiting_for_gate':continue
                assessment=prior or {'owner':row['owner'],'phase':row['phase'],'status':'facet_assessment_started','claim_retained':True}
                self.assessments[invocation]=assessment
                cross_attempt=self.kind=='facet' and continuation.commit_enabled(self.original)
                try:
                    if cross_attempt:
                        result=self._commit_cross_attempt(row,assessment)
                        row.update(status='facet_machine_completed',success_admission=result)
                        assessment.update(status='facet_machine_completed',claim_retained=False,
                            admission=result,receipt=result['receipt'],cross_attempt=True)
                        continue
                    existing=[item for item in receipts.inventory(supervisor.receipt_binding,supervisor.manifest)
                        if item['task_id']==row['owner'] and item['slot']==row['phase']]
                    if len(existing)>1:raise ValueError('Duplicate original facet receipt')
                    if not existing:self._seal(row)
                    current=[item for item in receipts.inventory(supervisor.receipt_binding,supervisor.manifest)
                        if item['task_id']==row['owner'] and item['slot']==row['phase']]
                    if (len(current)!=1 or current[0]['status']!='recorded' or current[0].get('completion_status')!='completed'
                        or current[0]['session_id']!=row['session']):
                        raise ValueError('Facet receipt lacks original completed owner/session')
                    paths,_=supervisor._capture([supervisor.guard.parent_id,row['session']])
                    if self.kind=='correction':
                        import native_corrected_release
                        result=native_corrected_release.release(supervisor.binding,supervisor.receipt_binding,supervisor.host,
                            paths[supervisor.guard.parent_id],paths[row['session']],supervisor.output/('corrected-success-'+uuid.uuid4().hex),
                            owner=row['owner'],claim_id=row['claim_id'])
                    else:
                        result=admission.release(self.original,supervisor.host,paths[supervisor.guard.parent_id],paths[row['session']],
                            supervisor.output/('facet-success-'+uuid.uuid4().hex),owner=row['owner'],claim_id=row['claim_id'])
                    completed='corrected_machine_completed' if self.kind=='correction' else 'facet_machine_completed'
                    row.update(status=completed,success_admission=result)
                    assessment.update(status=completed,claim_retained=False,admission=result,receipt=current[0])
                except occupancy.OccupancyBusy:
                    supervisor.host.client_environment()
                    if cross_attempt:
                        assessment.update(status='requires_explicit_recovery',claim_retained=True,
                            reason='Cross-attempt capture/commit was busy; retained create-only artifacts require explicit recovery')
                    else:assessment.update(status='waiting_for_gate',claim_retained=True)
                except (OSError,ValueError,KeyError,TypeError,review.ReviewError,subprocess.TimeoutExpired) as error:
                    assessment.update(status='requires_explicit_recovery',reason=str(error),claim_retained=True)
            return {'format':f'ccr-native-{self.kind}-coordinator/v1','owners':copy.deepcopy(supervisor.tracked),
                'assessments':copy.deepcopy(self.assessments),'observation':observed,
                'model_dispatched':False,'whole_staged_loop_accepted':False,'technical_accepted':False}

    def matches(self,phase):
        return phase=='corrected' if self.kind=='correction' else phase.startswith('followup-')
