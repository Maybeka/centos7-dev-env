"""Internal source-only new-session continuation, never report-profile promotion.

Preparation and claims are not permission to spend on a model. Fresh source
authorization still requires the actual root tool context at the native hook.
Historical facet/session migration and the interactive launcher remain closed.
"""
from pathlib import Path

import chip_review as review
import native_continuation_queue as queue
import native_continuation_report as reports
import native_delivery as delivery
import staged_bridge as bridge
import staged_occupancy as occupancy
import staged_receipt as receipts

FORMAT='ccr-continuation-source-claim/v1'


def descriptor(binding):
    profile=reports.context(binding)
    if (binding.get('continuation_source')!=profile or binding.get('continuation_report') is not None
            or binding.get('dispatch_gate_required') is not True):
        raise ValueError('Separate source-only continuation binding required')
    native=binding['receipts']['delivery']
    path=receipts.ordinary(Path(native['work']).parent/'commissioned-run.json')
    run=review.load_json(path)
    if (run['staged_bridge_binding']!=binding or not run.get('continuation_source_profile')
            or run.get('continuation_report_profile') or run.get('continuation_reservation_profile')
            or not native.get('native_server')):
        raise ValueError('Original commissioned source-only profile required; no promotion')
    return path,delivery.digest(path)


def claim(binding,owner):
    """Slow independent history/queue audit outside the short claim CAS lock."""
    path,digest=descriptor(binding)
    projected=queue.build(path,digest,owner=owner)
    row=projected['owner']
    if (row['task_id']!=owner or row['state']!='pending_source' or row['source_candidate'] is not True
            or projected['dispatch_authorized'] is not False):
        raise ValueError('Only a freshly audited pending source may start in this new attempt')
    admission={'format':FORMAT,'task_id':owner,'slot':'source',
        'manifest_fingerprint':projected['original_manifest_fingerprint'],
        'task_fingerprint':projected['task']['fingerprint'],'snapshot_id':projected['snapshot_id'],
        'queue_fingerprint':projected['queue_fingerprint'],
        'prior_occupancy_fingerprint':projected['current_occupancy_fingerprint'],
        'commissioned_run':str(path),'commissioned_run_sha256':digest,
        'continuation_profile':reports.context(binding),'dispatch_authorized':False,
        'historical_session_reused':False,'model_started':False,'technical_accepted':False}
    admission['fingerprint']=review.fingerprint(admission)
    context={'format':'chip-review-stage-claim-context/v1','admission':admission}
    context['fingerprint']=review.fingerprint(context)
    bound=bridge.occupancy_binding(binding)
    def guarded(_binding,_action,state,*_args):
        if delivery.digest(path)!=digest or state['fingerprint']!=projected['current_occupancy_fingerprint']:
            raise ValueError('Descriptor or queue state changed during source claim; audit again')
        replay=occupancy.replay(bound,state)
        if owner in replay['active'] or owner in replay['failed'] or replay['used'].get(owner):
            raise ValueError('No restart or implicit recovery of an existing source owner')
        return context
    return occupancy.transaction(bound,'claim',owner=owner,slot='source',guard=guarded)


def authorize(binding,parent,agent,invocation,*,requested_session=None,primary_agent='build'):
    """Re-audit source claim plus original lineage before authorizing a NEW SID."""
    import native_dispatch_gate as dispatch
    if requested_session is not None:raise ValueError('Source continuation must create a new child session')
    path,digest=descriptor(binding);bound=bridge.occupancy_binding(binding)
    if not isinstance(agent,str) or not agent.startswith('ccr-task-'):
        raise ValueError('Original source owner required')
    owner=agent[4:]
    state=occupancy.transaction(bound,'status')['state']
    active=occupancy.replay(bound,state)['active'].get(owner)
    admission=(active or {}).get('context',{}).get('admission',{})
    if (active is None or active['slot']!='source' or admission.get('format')!=FORMAT
            or admission.get('commissioned_run')!=str(path) or admission.get('commissioned_run_sha256')!=digest
            or admission.get('continuation_profile')!=reports.context(binding)):
        raise ValueError('Original audited continuation source claim required')
    projected=queue.build(path,digest,owner=owner)
    row=projected['owner']
    if (row['state']!='await_existing_stage' or row['task_id']!=owner
            or admission['manifest_fingerprint']!=projected['original_manifest_fingerprint']
            or admission['task_fingerprint']!=row['task_fingerprint']
            or admission['snapshot_id']!=projected['snapshot_id']):
        raise ValueError('Fresh source claim no longer matches independently audited lineage')
    # Dispatch rechecks this exact admission under its lock. Other owners may
    # progress during the expensive audit; that does not change this claim.
    if delivery.digest(path)!=digest:raise ValueError('Current source descriptor changed during dispatch audit')
    return dispatch.authorize(bound,parent,agent,invocation,requested_session=None,
        primary_agent=primary_agent,continuation_source_admission=admission)
