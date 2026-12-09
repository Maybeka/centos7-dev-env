"""Internal new-attempt source reservation; not enabled by preparation/CLI.

A reservation is not model dispatch permission, live-process proof or review
completion. Normal report-only commissioned profiles cannot opt in implicitly.
"""
from pathlib import Path

import chip_review as review
import native_continuation_queue as queue
import native_delivery as delivery
import staged_bridge as bridge
import staged_occupancy as occupancy
import staged_receipt as receipts

PROFILE={'format':'ccr-continuation-reservation-only/v1','model_dispatch_enabled':False}


def reserve(current,expected_sha256,owner,expected_queue):
    """Reserve only a freshly audited pending source under a ledger CAS.

    No production preparer currently emits the required explicit profile.
    The slow original-snapshot/history audit runs outside the occupancy lock.
    A current-state change between audit and commit refuses, never refreshes
    the expected token on the caller's behalf. Future model authorization must
    independently re-audit all prerequisites; this event cannot supply it.
    """
    path=receipts.ordinary(Path(current).absolute())
    if path.resolve()!=path or path.name!='commissioned-run.json' or delivery.digest(path)!=expected_sha256:
        raise ValueError('Exact canonical commissioned descriptor required for reservation')
    run=review.load_json(path)
    profile=run.get('continuation_reservation_profile')
    if (profile!=PROFILE or not isinstance(profile,dict) or profile.get('model_dispatch_enabled') is not False):
        raise ValueError('Explicit reservation-only profile required; normal report-only profiles cannot claim')
    original=run['staged_bridge_binding'];bound=bridge.occupancy_binding(original)
    if (original.get('continuation_report') is None or not bound.get('native_server')
            or bound.get('dispatch_gate_required') is not True
            or Path(bound['occupancy'])!=path.parent/'work/output/stage-occupancy'
            or owner not in bound['slots']):
        raise ValueError('Reservation needs the complete original new-attempt native namespace and owner')
    # Full report/queue re-audit is deliberately outside the short ledger lock.
    projected=queue.build(path,expected_sha256,owner=owner,expect_queue=expected_queue)
    if (projected.get('format')!='ccr-continuation-owner-projection/v1'
            or projected.get('queue_fingerprint')!=expected_queue
            or projected.get('owner',{}).get('task_id')!=owner
            or projected['owner'].get('state')!='pending_source'
            or projected['owner'].get('source_candidate') is not True
            or projected.get('dispatch_authorized') is not False):
        raise ValueError('Only the exact current pending source can be reserved')
    state_fingerprint=projected['current_occupancy_fingerprint']
    task=projected['task']
    admission={'format':'ccr-continuation-source-reservation/v1','task_id':owner,'slot':'source',
        'manifest_fingerprint':projected['original_manifest_fingerprint'],'task_fingerprint':task['fingerprint'],
        'snapshot_id':projected['snapshot_id'],'queue_fingerprint':expected_queue,
        'commissioned_run':str(path),'commissioned_run_sha256':expected_sha256,
        'prior_occupancy_fingerprint':state_fingerprint,'dispatch_authorized':False,
        'model_started':False,'new_read_proof_established':False,'technical_accepted':False}
    admission['fingerprint']=review.fingerprint(admission)
    context={'format':'chip-review-stage-claim-context/v1','admission':admission}
    context['fingerprint']=review.fingerprint(context)
    def guarded(_binding,_action,state,*_args):
        if delivery.digest(path)!=expected_sha256 or state['fingerprint']!=state_fingerprint:
            raise ValueError('Current descriptor or ledger changed; re-audit queue before reservation')
        replay=occupancy.replay(bound,state)
        if (owner in replay['active'] or owner in replay['failed']
                or replay['used'].get(owner) or len(replay['active'])>=occupancy.CAPACITY):
            raise ValueError('Owner already used/blocked or shared capacity exhausted; no retry/reset')
        return context
    result=occupancy.transaction(bound,'claim',owner=owner,slot='source',guard=guarded)
    return {'format':'ccr-continuation-source-reservation-response/v1','task_id':owner,
        'claim_id':result['new_claim_id'],'state_fingerprint':result['state']['fingerprint'],
        'queue_fingerprint':expected_queue,'admission':admission,'claim_created':True,
        'active_owner_count':len(result['active']),'dispatch_authorized':False,
        'model_started':False,'read_proof_created':False,'full_continuation_implemented':False,
        'technical_accepted':False}
