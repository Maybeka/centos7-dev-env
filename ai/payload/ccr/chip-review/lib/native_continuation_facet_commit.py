"""Supervisor-only first cross-run facet commit, with independent replay.

Slow evidence/API operations are outside the occupancy lock. Partial output is
retained and blocks completion; no old profile promotion or implicit retry.
"""
import copy
from pathlib import Path
import time

import chip_review as review
import native_continuation_facet_claim as facets
import native_continuation_facet_receipt as cross
import native_delivery as delivery
import staged_bridge as bridge
import staged_occupancy as occupancy
import staged_receipt as receipts

FORMAT='ccr-native-cross-attempt-facet-success-admission/v1'


def admission_path(value):
    return Path(value['original']['receipts']['delivery']['work'])/'output/continuation-facet-admissions'/value['capsule']['claim_id']/'admission.json'


def observation(value):
    native=value['native']
    return {'parent_id':native['parent_id'],'owner_id':value['capsule']['task_id'],'child_id':native['child_id'],
        'inactive_observed':True,'technical_accepted':False}


def document(value,receipt,receipt_sha256):
    cap=value['capsule'];root=cross.receipt_directory(value)
    files={**value['retained_files_sha256'],str(root/'receipt.json'):receipt_sha256,
        str(root/'result.json'):receipt['result_sha256'],str(root/'read-proof.json'):receipt['delivery']['proof_sha256']}
    # Canonical publisher JSON for this exact stored delivery descriptor.
    import hashlib,json
    files[str(root/'attempt.json')]=hashlib.sha256((json.dumps(receipt['delivery'],ensure_ascii=False,indent=2)+'\n').encode()).hexdigest()
    result={'format':FORMAT,'bridge_binding':value['original'],'task_id':cap['task_id'],'slot':'followup-01',
        'claim_id':cap['claim_id'],'created_ns':receipt['created_ns'],
        'manifest_sha256':value['original']['receipts']['delivery']['tasks_sha256'],
        'receipt_path':str(root/'receipt.json'),'receipt_sha256':receipt_sha256,'receipt_fingerprint':receipt['fingerprint'],
        'delivery_capsule':value['capsule_path'],'delivery_capsule_sha256':value['capsule_sha256'],
        'capture_state_fingerprint':value['state']['fingerprint'],'native_invocation':value['native'],
        'contribution_fingerprint':value['projection']['fingerprint'],
        'assigned_pending_work_ids':value['projection']['assigned_pending_work_ids'],
        'inactivity_observation':observation(value),'retained_files_sha256':files,
        'exports':{cap['files'][name]['path']:cap['files'][name]['sha256'] for name in ('parent.json','child.json')},
        'machine_completion_verified':True,'local_source_receipt_fabricated':False,
        'technical_accepted':False,'facet_work_completion_established':False,'whole_staged_loop_accepted':False}
    result['fingerprint']=review.fingerprint(result)
    return result


def commit(original,host,path,expected_sha256,*,owner,claim_id):
    if not facets.commit_enabled(original):raise ValueError('Old profiles cannot commit cross-attempt facets')
    value=cross.material(path,expected_sha256);cap=value['capsule'];bound=bridge.occupancy_binding(original)
    if (value['original']!=original or cap['task_id']!=owner or cap['claim_id']!=claim_id
            or bound['native_server']!=host.binding or host.work!=Path(original['receipts']['delivery']['work'])):
        raise ValueError('Original live host, full binding and exact claim required')
    root=receipts.layout(original['receipts'],value['manifest']);destination=cross.receipt_directory(value)
    if destination.parent!=root or destination.exists() or destination.is_symlink():
        raise ValueError('New fixed cross-attempt receipt destination required; retain partials')
    staging_root=host.work/'output/facet-commit-staging'
    if not staging_root.exists():staging_root.mkdir(mode=0o700)
    receipts.directory(staging_root);staging=staging_root/claim_id;staging.mkdir(mode=0o700)
    row=cross.document(value,time.time_ns())
    for name in ('result.json','read-proof.json'):
        raw=receipts.bounded_result(Path(path).parent/name)
        with (staging/name).open('xb') as stream:stream.write(raw)
        (staging/name).chmod(0o444)
    cross.publish(staging/'attempt.json',row['delivery']);cross.publish(staging/'receipt.json',row)
    record=document(value,row,delivery.digest(staging/'receipt.json'))
    target=admission_path(value)
    if not target.parent.parent.exists():target.parent.parent.mkdir(mode=0o700)
    receipts.directory(target.parent.parent);target.parent.mkdir(mode=0o700)
    if host.require_child_inactive(value['native']['parent_id'],owner,value['native']['child_id'])!=observation(value):
        raise ValueError('Original native child is still active or changed; retain staging and claim')
    # Re-audit immutable evidence AFTER the fresh live observation, never while locked.
    if cross.material(path,expected_sha256)!=value:raise ValueError('Cross-attempt evidence changed during native observation')
    host.client_environment()
    small={str(path):expected_sha256,**{v['path']:v['sha256'] for v in cap['files'].values()},
        cap['dispatch_input_contract']['path']:cap['dispatch_input_contract']['sha256'],
        str(staging/'receipt.json'):record['receipt_sha256'],
        str(staging/'result.json'):row['result_sha256'],str(staging/'read-proof.json'):row['delivery']['proof_sha256'],
        str(staging/'attempt.json'):record['retained_files_sha256'][str(destination/'attempt.json')]}
    descriptor,descriptor_sha=facets.descriptor(original);small[str(descriptor)]=descriptor_sha
    context=value['active']['context']
    small.update({context['handoff_path']:context['handoff_sha256'],context['plan_path']:context['plan_sha256'],
        row['attempt_path']:row['result_sha256']})
    for name in (original['continuation_facet']['plan'],
            str(host.work/'output/facet-dispatch-preconditions'/claim_id/'authorization-input.json')):
        small[name]=value['retained_files_sha256'][name]
    replay=occupancy.replay(bound,value['state']);authorization=replay['dispatch_authorizations'][claim_id]
    def guarded(_binding,_action,latest,*_args):
        now=occupancy.replay(bound,latest)
        if (now['active'].get(owner)!=value['active'] or now['native_invocations'].get(claim_id)!=value['native']
                or now['dispatch_authorizations'].get(claim_id)!=authorization or owner in now['failed']
                or claim_id in now['native_admissions'] or destination.exists() or destination.is_symlink() or target.exists()):
            raise ValueError('Original facet claim/commit changed; no duplicate or implicit recovery')
        if any(delivery.digest(receipts.ordinary(name))!=digest for name,digest in small.items()):
            raise ValueError('Original fixed commit bytes changed before short CAS')
        if any((Path(name).exists() or Path(name).is_symlink())
                for slot,name in original['receipts']['slots'][owner].items() if slot!='followup-01'):
            raise ValueError('Another original owner attempt appeared before commit')
        event={'action':'success-release','task_id':owner,'slot':'followup-01','claim_id':claim_id,
            'receipt_fingerprint':row['fingerprint'],'admission_fingerprint':record['fingerprint']}
        updated=occupancy.append(bound,latest,event)
        staging.rename(destination)
        cross.publish(target,record)
        return updated
    occupancy.transaction(bound,'transition',guard=guarded)
    return {'task_id':owner,'slot':'followup-01','receipt':str(destination/'receipt.json'),
        'admission':str(target),'receipt_fingerprint':row['fingerprint'],'admission_fingerprint':record['fingerprint'],
        'machine_completion_verified':True,'claim_released':True,'technical_accepted':False,
        'facet_work_completion_established':False,'whole_staged_loop_accepted':False}


def verify_admission(bound,rb,state,path):
    occupancy.replay(bound,state)
    path=receipts.ordinary(Path(path));record=review.load_json(path)
    if (record.get('format')!=FORMAT or record.get('fingerprint')!=review.fingerprint({k:v for k,v in record.items() if k!='fingerprint'})
            or record.get('bridge_binding',{}).get('receipts')!=rb
            or bridge.occupancy_binding(record['bridge_binding'])!=bound):
        raise ValueError('Original bound cross-attempt facet admission required')
    events=[i for i,row in enumerate(state['events']) if row['event'].get('action')=='success-release'
        and row['event'].get('claim_id')==record['claim_id']]
    if len(events)!=1:raise ValueError('Exactly one original facet commit event required')
    index=events[0];event=state['events'][index]['event']
    if any(event.get(k)!=record.get(k) for k in ('task_id','slot','claim_id','receipt_fingerprint')) or event.get('admission_fingerprint')!=record['fingerprint']:
        raise ValueError('Original cross-attempt event/receipt/admission differs')
    value=cross.material(record['delivery_capsule'],record['delivery_capsule_sha256'])
    prefix=copy.deepcopy(state);prefix['events']=prefix['events'][:index]
    prefix['fingerprint']=review.fingerprint({k:v for k,v in prefix.items() if k!='fingerprint'})
    before=occupancy.replay(bound,prefix)
    if (path!=admission_path(value) or before['active'].get(record['task_id'])!=value['active']
            or before['native_invocations'].get(record['claim_id'])!=value['native']
            or prefix['events'][:len(value['state']['events'])]!=value['state']['events']):
        raise ValueError('Cross-attempt commit lacks its original active/native prefix')
    row=cross._verify_from_material(rb,Path(record['receipt_path']),value)
    if (delivery.digest(receipts.ordinary(record['receipt_path']))!=record['receipt_sha256']
            or document(value,row,record['receipt_sha256'])!=record):
        raise ValueError('Cross-attempt success differs from independent predecessor/content replay')
    for name,digest in record['retained_files_sha256'].items():
        if delivery.digest(receipts.ordinary(name))!=digest:raise ValueError('Retained cross-attempt commit input changed')
    return {'format':'ccr-native-facet-success-verification/v1','cross_attempt':True,
        'task_id':record['task_id'],'slot':record['slot'],'receipt_fingerprint':row['fingerprint'],
        'admission_fingerprint':record['fingerprint'],'assigned_pending_work_ids':record['assigned_pending_work_ids'],
        'retained_content_verified':True,'current_process_liveness_verified':False,
        'historical_api_authenticity_proven':False,'technical_accepted':False,
        'facet_work_completion_established':False,'whole_staged_loop_accepted':False}


def verify_current(path,expected_sha256):
    path=receipts.ordinary(Path(path).absolute())
    if path.resolve()!=path or delivery.digest(path)!=expected_sha256:
        raise ValueError('Exact original canonical admission bytes required')
    record=review.load_json(path);original=record['bridge_binding'];bound=bridge.occupancy_binding(original)
    state_path=receipts.ordinary(Path(bound['occupancy'])/occupancy.STATE);before=state_path.read_bytes()
    state=review.load_json(state_path)
    verified=verify_admission(bound,original['receipts'],state,path)
    if receipts.ordinary(state_path).read_bytes()!=before or delivery.digest(receipts.ordinary(path))!=expected_sha256:
        raise ValueError('Admission or observed ledger changed during independent replay')
    return {**verified,'format':'ccr-cross-attempt-facet-commit-verification/v1',
        'claim_released':True,'state_fingerprint':state['fingerprint'],
        'full_continuation_accepted':False,'whole_review_completed':False}
