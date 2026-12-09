"""One serialized source/correction/facet observer; primary still dispatches.

No automatic handoff, plans, model requests or claim expiry. Completion remains
per-stage machine custody, not technical/full-review acceptance.
"""
import copy
import staged_occupancy as occupancy
from native_source_coordinator import SourceCoordinator
from native_facet_coordinator import FacetCoordinator


class ReviewCoordinator:
    def __init__(self,supervisor,original):
        self.supervisor=supervisor
        self.source=SourceCoordinator(supervisor)
        self.correction=FacetCoordinator(supervisor,original,kind='correction')
        self.facet=FacetCoordinator(supervisor,original)
        self.assessments={}

    def tick(self):
        with self.supervisor.lock:
            outputs=[self.source.tick(),self.correction.tick(),self.facet.tick()]
            assessments={}
            for output in outputs:
                for invocation,row in output['assessments'].items():
                    if invocation in assessments:raise ValueError('One invocation cannot be assessed as multiple phases')
                    assessments[invocation]=row
            state=occupancy.transaction(self.supervisor.binding,'status')['state']
            current=occupancy.replay(self.supervisor.binding,state)['active']
            for invocation,row in assessments.items():
                tracked=self.supervisor.tracked.get(invocation)
                if tracked is None or tracked.get('owner')!=row.get('owner') or not tracked.get('claim_id'):
                    raise ValueError('Assessment lacks original tracked owner/claim')
                active=current.get(tracked['owner'])
                row['claim_active_now']=bool(active and active['claim_id']==tracked['claim_id'])
                row['owner_active_phase']=active['slot'] if active else None
            self.assessments=copy.deepcopy(assessments)
            return {'format':'ccr-native-review-coordinator/v1','owners':copy.deepcopy(self.supervisor.tracked),
                'assessments':assessments,'observation':[output['observation'] for output in outputs],
                'current_occupancy':{'fingerprint':state['fingerprint'],'active':copy.deepcopy(current)},
                'model_dispatched':False,'technical_accepted':False,'whole_staged_loop_accepted':False}
