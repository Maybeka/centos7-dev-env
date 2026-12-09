"""Read-only primary wait for a commissioned source or cross-run facet claim.

Observation windows do not expire work. No prompts, capture, commits, release,
report generation or service calls; successful events require independent replay.
"""
import math
import json
from pathlib import Path
import time

import native_continuation_facet_claim as facets
import native_continuation_facet_commit as commits
import native_continuation_facet_delivery as capsules
import native_continuation_facet_contribution as contributions
import chip_review as review
import staged_receipt as receipts
import staged_bridge as bridge
import staged_occupancy as occupancy


def published_json(path):
    path=receipts.ordinary(path)
    # The publisher closes the file before making it read-only. A concurrent
    # write to a different claim must not expose partial JSON to this waiter.
    if path.stat().st_mode & 0o222:
        return {}
    return json.loads(receipts.bounded_result(path))


def supported(original,slot):
    if slot=='followup-01':
        return facets.commit_enabled(original)
    return (slot=='source' and bool(original['receipts']['delivery'].get('native_server'))
        and all(original.get(f'continuation_{mode}') is None for mode in ('facet','report')))


def source_admission(original,bound,state,event):
    from native_success_release import verify_admission

    output=Path(original['receipts']['delivery']['work'])/'output/primary-connection/supervisor'
    paths=sorted(output.glob('success-*/admission.json'))
    if len(paths)>occupancy.event_limit(bound):
        raise ValueError('Too many source admissions')
    matches=[path for path in paths if published_json(path).get('fingerprint')
             ==event['admission_fingerprint']]
    if len(matches)!=1:
        raise ValueError('Expected one retained admission for the original source claim')
    path=matches[0]
    return path,verify_admission(bound,original['receipts'],state,path)


def source_recovery(original,owner,claim_id,invocation):
    if invocation is None:
        return False
    loop=Path(original['receipts']['delivery']['work'])/'output/primary-connection/supervisor/loop'
    latest=sorted(loop.glob('change-*.json'))
    if not latest:
        return False
    recorded=published_json(latest[-1])
    if not recorded:
        return False
    if recorded.get('format')!='ccr-native-review-loop-change/v1':
        raise ValueError('Expected original review loop change record')
    key=invocation['invocation']
    tracked=recorded['owners'].get(key,{})
    assessment=recorded['assessments'].get(key,{})
    return (tracked.get('owner')==owner and tracked.get('claim_id')==claim_id
            and tracked.get('phase')=='source' and tracked.get('session')==invocation['child_id']
            and assessment.get('owner')==owner and assessment.get('status')=='requires_explicit_recovery')


def wait(original,owner,claim_id,*,slot='followup-01',seconds=30):
    if (type(seconds) not in (int,float) or not math.isfinite(seconds) or not 0<=seconds<=30):
        raise ValueError('Observation window must be finite, between 0 and 30 seconds; never a review deadline')
    if not supported(original,slot):
        raise ValueError('Primary wait requires a commissioned source or fresh cross-attempt commit profile')
    if slot!='source':
        facets.descriptor(original)
    elif original.get('continuation_source') is not None:
        from native_continuation_source import descriptor
        descriptor(original)
    manifest,_,_=bridge.check(original)
    if owner not in original['receipts']['slots'] or not isinstance(claim_id,str) or not claim_id:
        raise ValueError('Original owner and exact original claim required')
    bound=bridge.occupancy_binding(original);deadline=time.monotonic()+seconds;inspected=False
    while True:
        state=occupancy.transaction(bound,'status')['state'];replay=occupancy.replay(bound,state)
        claims=[r['event'] for r in state['events'] if r['event'].get('action')=='claim'
            and r['event'].get('claim_id')==claim_id]
        if len(claims)!=1 or claims[0]['task_id']!=owner or claims[0]['slot']!=slot:
            raise ValueError('Wait must match one original claim and stage, never a historical or foreign claim')
        admission=replay['native_admissions'].get(claim_id)
        failed=replay['failed'].get(owner)
        active=replay['active'].get(owner)
        response={'format':'ccr-native-stage-wait/v1','task_id':owner,'slot':slot,'claim_id':claim_id,
            'manifest_fingerprint':manifest['fingerprint'],'original_owner_count':len(manifest['tasks']),
            'original_file_assignments':sum(len(task['files']) for task in manifest['tasks']),
            'claim_active_now':bool(active and active['claim_id']==claim_id),
            'owner_active_phase':active['slot'] if active else None,'state_fingerprint':state['fingerprint'],
            'observation_window_elapsed':False,'stage_machine_completed':False,'report_generated':False,
            'model_started':False,'claim_released_by_wait':False,'review_cancelled':False,
            'technical_accepted':False,'whole_review_completed':False,'full_continuation_accepted':False}
        if admission is not None:
            if slot=='source':
                path,checked=source_admission(original,bound,state,admission)
            else:
                path=Path(original['receipts']['delivery']['work'])/'output/continuation-facet-admissions'/claim_id/'admission.json'
                checked=commits.verify_admission(bound,original['receipts'],state,path)
            if (checked.get('task_id')!=owner or (slot!='source' and checked.get('slot')!=slot)
                    or checked.get('admission_fingerprint')!=admission['admission_fingerprint']
                    or checked.get('retained_content_verified') is not True or active and active['claim_id']==claim_id):
                raise ValueError('Stage wait requires exact independent native success verification')
            latest=occupancy.transaction(bound,'status')['state']
            current=occupancy.replay(bound,latest)['active'].get(owner)
            if latest['events'][:len(state['events'])]!=state['events']:
                raise ValueError('Original ledger prefix changed during wait verification')
            return {**response,'stage_status':'machine_completed','stage_machine_completed':True,
                'claim_active_now':bool(current and current['claim_id']==claim_id),
                'owner_active_phase':current['slot'] if current else None,'state_fingerprint':latest['fingerprint'],
                'verified_against_state_fingerprint':state['fingerprint'],'admission':str(path),
                'admission_fingerprint':checked['admission_fingerprint'],'retained_content_verified':True}
        if failed and failed['claim_id']==claim_id:
            return {**response,'stage_status':'requires_explicit_recovery','reason':'native_failure_event_retained'}
        if not active or active['claim_id']!=claim_id:
            raise ValueError('Original claim has neither matching activity nor verified native outcome')
        if slot=='source' and source_recovery(original,owner,claim_id,replay.get('native_invocations',{}).get(claim_id)):
            latest=occupancy.transaction(bound,'status')['state']
            if latest['events']!=state['events']:
                continue
            return {**response,'stage_status':'requires_explicit_recovery','reason':'source_receipt_not_admitted'}
        if slot!='source':
            path=Path(original['receipts']['delivery']['work'])/'output/continuation-facet-deliveries'/claim_id/'delivery.json'
        if slot!='source' and not inspected and path.exists():
            pinned=[]
            def pin(_binding,_action,latest,*_args):
                if latest['events'][:len(state['events'])]!=state['events']:
                    raise ValueError('Original ledger prefix changed before capsule pin')
                if claim_id in occupancy.replay(bound,latest)['native_admissions']:return
                # The publisher holds this same lock through final metadata.
                # Pin bounded bytes here; slow replay must remain outside.
                if path.exists():
                    import hashlib
                    pinned.append(hashlib.sha256(receipts.bounded_result(receipts.ordinary(path))).hexdigest())
            occupancy.transaction(bound,'status',guard=pin)
            if not pinned:continue
            path=receipts.ordinary(path)
            if review.load_json(receipts.ordinary(path.parent/'input.json'))['bridge_binding']!=original:
                raise ValueError('Wait capsule belongs to another original bridge')
            checked=capsules.verify_current(path,pinned[0])
            if checked['task_id']!=owner or checked['claim_id']!=claim_id:
                raise ValueError('Wait capsule differs from original owner/claim')
            try:
                projected=contributions.evaluate(path,pinned[0]) if checked['status']=='captured' else None
            except (ValueError,OSError,KeyError,TypeError,review.ReviewError):
                latest=occupancy.transaction(bound,'status')['state']
                if claim_id in occupancy.replay(bound,latest)['native_admissions']:continue
                raise
            latest=occupancy.transaction(bound,'status')['state']
            if latest['events'][:len(state['events'])]!=state['events']:
                raise ValueError('Original ledger prefix changed during delivery inspection')
            now=occupancy.replay(bound,latest)
            if claim_id in now['native_admissions']:continue
            if projected is None or projected['status']!='ready':
                current=now['active'].get(owner)
                return {**response,'stage_status':'requires_explicit_recovery',
                    'state_fingerprint':latest['fingerprint'],
                    'claim_active_now':bool(current and current['claim_id']==claim_id),
                    'owner_active_phase':current['slot'] if current else None,
                    'reason':'delivery_or_contribution_not_ready',
                    'contribution_status':projected['status'] if projected is not None else 'delivery_failed'}
            inspected=True
        if time.monotonic()>=deadline:
            return {**response,'stage_status':'pending','observation_window_elapsed':True,
                'reason':'stage_not_yet_machine_admitted','repeat_same_claim':True}
        time.sleep(min(.25,max(0,deadline-time.monotonic())))
