"""Automatic original-source bookkeeping; never dispatches/resumes a model.

Adopts existing native bindings only, verifies lifecycle, captures original
owner bytes and admits valid receipts. Non-admissible owners retain claims.
Correction/facet decisions remain explicit and are not implemented here.
"""
import copy
import json
from pathlib import Path
import subprocess
import sys
import uuid

import native_failure_custody as custody
from native_host import private_file
import staged_occupancy as occupancy
import staged_receipt as receipts
import chip_review as review


class SourceCoordinator:
    def __init__(self,supervisor):
        if supervisor.receipt_binding is None:raise ValueError('Original source receipt binding required')
        self.supervisor=supervisor;self.assessments={}
        self.input=supervisor.output/'report-input.json'
        self.input_sha256=custody.digest(custody.read(self.input))

    def _seal(self,row):
        supervisor=self.supervisor;host=supervisor.host
        host.require_child_inactive(supervisor.guard.parent_id,row['owner'],row['session'])
        prefix=supervisor.output/('receipt-worker-'+uuid.uuid4().hex)
        stdout=Path(str(prefix)+'.stdout');stderr=Path(str(prefix)+'.stderr')
        with private_file(stdout) as out,private_file(stderr) as err:
            process=subprocess.run([sys.executable,str(Path(__file__).with_name('native_source_receipt_worker.py')),
                '--input',str(self.input),'--input-sha256',self.input_sha256,
                '--owner',row['owner'],'--session',row['session']],
                cwd=host.work,env=host.client_environment(),stdout=out,stderr=err,timeout=60)
        host.client_environment()
        raw=custody.read(stdout)
        if len(raw)>1024*1024:raise ValueError('Source receipt worker response too large')
        result=json.loads(raw)
        if process.returncode or not isinstance(result.get('receipt'),dict):
            raise ValueError('Source receipt worker refused; retain claim')
        return result['receipt']

    def tick(self):
        supervisor=self.supervisor
        with supervisor.lock:
            supervisor._manifest()
            if custody.digest(custody.read(self.input))!=self.input_sha256:
                raise ValueError('Original coordinator input changed')
            state=occupancy.transaction(supervisor.binding,'status')['state']
            replay=occupancy.replay(supervisor.binding,state)
            for owner,active in replay['active'].items():
                if active['slot']!='source':continue
                native=replay['native_invocations'].get(active['claim_id'])
                if native is None:continue  # Never manufacture a child for an unbound claim.
                if native['parent_id']!=supervisor.guard.parent_id:
                    raise ValueError('Original coordinator parent differs from native source binding')
                invocation=native['invocation']
                if invocation not in supervisor.tracked:
                    supervisor.register(owner,native['child_id'],invocation,active['claim_id'],adopt_hook_binding=True)
            observed=supervisor.poll()
            for invocation,row in list(supervisor.tracked.items()):
                if row.get('phase','source')!='source':continue
                if row['status']!='awaiting_review_receipt' or (invocation in self.assessments
                    and self.assessments[invocation]['status']!='waiting_for_gate'):continue
                # Reserve once before capture: exceptions do not cause automatic recapture/restart.
                assessment=self.assessments.get(invocation) or {'owner':row['owner'],'status':'receipt_assessment_started','claim_retained':True}
                self.assessments[invocation]=assessment
                try:
                    existing=[item for item in receipts.inventory(supervisor.receipt_binding,supervisor.manifest)
                        if item['task_id']==row['owner'] and item['slot']=='source']
                    if len(existing)>1:raise ValueError('Duplicate original source receipts')
                    receipt=existing[0] if existing else self._seal(row)
                    if receipt['session_id']!=row['session']:raise ValueError('Original source receipt session differs')
                    if receipt['status']=='recorded' and receipt.get('completion_status') in ('completed','failed'):
                        accepted=supervisor.accept_source(row['owner'],review_failed=receipt['completion_status']=='failed')
                        assessment.update(status=accepted['status'],claim_retained=False,admission=accepted,receipt=receipt)
                    else:
                        assessment.update(status='requires_explicit_recovery',receipt=receipt)
                except occupancy.OccupancyBusy:
                    supervisor.host.client_environment()
                    assessment.update(status='waiting_for_gate',claim_retained=True)
                except (OSError,ValueError,KeyError,TypeError,review.ReviewError,subprocess.TimeoutExpired) as error:
                    assessment.update(status='requires_explicit_recovery',reason=str(error))
            return {'format':'ccr-native-source-coordinator/v1','owners':copy.deepcopy(supervisor.tracked),
                'assessments':copy.deepcopy(self.assessments),'observation':observed,
                'model_dispatched':False,'whole_staged_loop_accepted':False,'technical_accepted':False}
