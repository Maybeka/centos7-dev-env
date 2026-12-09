"""Retain source-correction prerequisites, not a dispatch or release gateway.

Malformed output must still have whole source delivery, original visible writer
and a typed native terminal. Holds the source claim; no new/resumed child here.
"""
from pathlib import Path
import copy
import json
import native_failure_custody as custody
import native_delivery as delivery
import native_success_release as success
import staged_occupancy as occupancy
import staged_receipt as receipts
import chip_review as review


def prepare(binding,receipt_binding,host,parent_path,child_path,destination,*,owner,claim_id):
    if not binding.get('native_server') or binding['native_server']!=host.binding:
        raise ValueError('Correction evidence requires original pinned alive host')
    destination=Path(destination).absolute()
    receipts.directory(destination.parent)
    if destination!=host.work/'output/source-correction-evidence'/owner:
        raise ValueError('Correction evidence must use one fixed original-owner output directory')
    evaluate=success._evaluator(binding,receipt_binding,owner,claim_id,parent_path,child_path,structural_correction=True)
    results=[]
    def guarded(_binding,_action,state,*_args):
        delivery.check(receipt_binding['delivery'],environment=host.client_environment())
        before=evaluate(state);native=before['native_invocation']
        observed=host.require_child_inactive(native['parent_id'],owner,native['child_id'])
        if observed!={'parent_id':native['parent_id'],'owner_id':owner,'child_id':native['child_id'],
                      'inactive_observed':True,'technical_accepted':False}:
            raise ValueError('Fresh inactive observation differs from original correction source')
        delivery.check(receipt_binding['delivery'],environment=host.client_environment())
        after=evaluate(state)
        if before!=after:raise ValueError('Correction evidence changed during native observation')
        after.update(format='ccr-native-source-structural-correction-evidence/v2',
                     occupancy_prefix_event_count=len(state['events']),occupancy_prefix_fingerprint=state['fingerprint'])
        after['fingerprint']=review.fingerprint(after)
        destination.mkdir(mode=0o700)  # Fixed path; never overwrite or repeat.
        path=destination/'correction-evidence.json';delivery.publish(path,after)
        results.append({'evidence':str(path),'fingerprint':after['fingerprint'],
                        'dispatch_authorized':False,'source_claim_retained':True,'technical_accepted':False})
    occupancy.transaction(binding,'status',guard=guarded)
    return results[0]


def verify_retained(binding,receipt_binding,state,path):
    """Recompute the recorded prerequisites; never authorize dispatch/release.

    V2 binds the exact original occupancy prefix. Legacy V1 is supported only
    while its original source claim is still active in the supplied state.
    Neither format authenticates historical live API observations.
    """
    occupancy.replay(binding,state)
    path=receipts.ordinary(Path(path))
    record=json.loads(receipts.bounded_result(path))
    if (not isinstance(record,dict) or record.get('format') not in {
            'ccr-native-source-structural-correction-evidence/v1',
            'ccr-native-source-structural-correction-evidence/v2'} or
            record.get('fingerprint')!=review.fingerprint({k:v for k,v in record.items() if k!='fingerprint'})):
        raise ValueError('Invalid correction evidence content fingerprint')
    owner=record.get('task_id');work=Path(receipt_binding['delivery']['work'])
    if owner not in binding['slots'] or path!=work/'output/source-correction-evidence'/owner/'correction-evidence.json':
        raise ValueError('Correction evidence outside original fixed owner output')
    prefix=copy.deepcopy(state)
    if record['format'].endswith('/v2'):
        count=record.get('occupancy_prefix_event_count')
        if type(count) is not int or not 0<count<=len(state['events']):
            raise ValueError('Invalid original correction occupancy prefix length')
        prefix['events']=prefix['events'][:count]
        prefix['fingerprint']=review.fingerprint({k:v for k,v in prefix.items() if k!='fingerprint'})
        if prefix['fingerprint']!=record.get('occupancy_prefix_fingerprint'):
            raise ValueError('Original correction occupancy prefix changed')
    replay=occupancy.replay(binding,prefix)
    native=replay['native_invocations'].get(record.get('claim_id'))
    if native is None or native['task_id']!=owner:raise ValueError('Original correction source invocation missing')
    exports=record.get('exports')
    if not isinstance(exports,dict) or len(exports)!=2:raise ValueError('Two original correction exports required')
    identities={}
    for name,expected in exports.items():
        raw=custody.read(name)
        if custody.digest(raw)!=expected:raise ValueError('Retained correction native export changed')
        document=json.loads(raw)
        if not isinstance(document,dict) or not isinstance(document.get('info'),dict):
            raise ValueError('Original correction export object identity required')
        session=document['info'].get('id')
        if session not in (native['parent_id'],native['child_id']) or session in identities:
            raise ValueError('Retained correction export identity changed')
        identities[session]=name
    computed=success._evaluator(binding,receipt_binding,owner,record['claim_id'],
        identities[native['parent_id']],identities[native['child_id']],structural_correction=True,
        historical_source=record['format'].endswith('/v2'))(prefix)
    if record['format'].endswith('/v2'):
        computed.update(format=record['format'],occupancy_prefix_event_count=len(prefix['events']),
                        occupancy_prefix_fingerprint=prefix['fingerprint'])
    computed['fingerprint']=review.fingerprint(computed)
    if computed!=record:raise ValueError('Correction evidence differs from independent content recomputation')
    return {'format':'ccr-native-correction-evidence-verification/v1','task_id':owner,
            'evidence_fingerprint':record['fingerprint'],'retained_content_verified':True,
            'original_claim_prefix_verified':record['format'].endswith('/v2'),
            'dispatch_authorized':False,'occupancy_release_authorized':False,'correction_started':False,
            'historical_api_authenticity_proven':False,'current_process_liveness_verified':False,
            'technical_accepted':False,'whole_staged_loop_accepted':False}
