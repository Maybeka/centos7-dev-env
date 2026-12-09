"""Atomic source -> one corrected occupancy; no model dispatch or success.

Recompute V2 structural prerequisites and same-session admission under the
original ledger lock. Source history/receipt remain failed, never fallback to
accepted source. The corrected slot remains occupied until explicit handling.
"""
import json
import copy
from pathlib import Path
import uuid

import chip_review as review
import native_correction_evidence as evidence
import native_delivery as delivery
import staged_admission as admission
import staged_occupancy as occupancy
import staged_receipt as receipts


def handoff(binding,receipt_binding,host,path,*,owner,source_claim_id):
    if binding.get('native_server')!=host.binding:raise ValueError('Original correction handoff host required')
    path=receipts.ordinary(Path(path));record=json.loads(receipts.bounded_result(path));results=[]
    if record.get('format')!='ccr-native-source-structural-correction-evidence/v2':
        raise ValueError('Correction handoff requires original prefix-bound V2 evidence')
    def guard(_binding,_action,state,*_args):
        delivery.check(receipt_binding['delivery'],environment=host.client_environment())
        replay=occupancy.replay(binding,state);active=replay['active'].get(owner)
        native=replay['native_invocations'].get(source_claim_id)
        if (active is None or active['slot']!='source' or active['claim_id']!=source_claim_id
            or native is None or replay['used'][owner]!={'source'}
            or record.get('task_id')!=owner or record.get('claim_id')!=source_claim_id):
            raise ValueError('Original active source must remain available for one handoff')
        verified=evidence.verify_retained(binding,receipt_binding,state,path)
        if verified['evidence_fingerprint']!=record['fingerprint']:
            raise ValueError('Original correction evidence changed before handoff lock')
        value=admission.correction(receipt_binding,owner,native['child_id'],environment=host.client_environment())
        if (value['structural_errors']!=record['structural_errors']
            or value['selected_receipt_fingerprint']!=record['receipt_fingerprint']
            or value['previous_result_sha256']!=record['original_result_sha256']):
            raise ValueError('Original structural admission differs from retained evidence')
        # Malformed JSON deliberately has no normal receipt delivery capture.
        # The independently recomputed V2 evidence, not the failed envelope,
        # supplies whole-read/native-writer/terminal prerequisites here.
        value.update(original_whole_read_established=True,native_return_and_writer_audited=True,
            correction_evidence_fingerprint=verified['evidence_fingerprint'],
            source_read_basis='independently_recomputed_native_correction_evidence/v2')
        value['fingerprint']=review.fingerprint({k:v for k,v in value.items() if k!='fingerprint'})
        expected={'parent_id':native['parent_id'],'owner_id':owner,'child_id':native['child_id'],
            'inactive_observed':True,'technical_accepted':False}
        if host.require_child_inactive(native['parent_id'],owner,native['child_id'])!=expected:
            raise ValueError('Correction source still active or inactive identity differs')
        delivery.check(receipt_binding['delivery'],environment=host.client_environment())
        if verified!=evidence.verify_retained(binding,receipt_binding,state,path):
            raise ValueError('Correction evidence changed during live observation')
        context={'format':'chip-review-stage-claim-context/v1','admission':value}
        context['fingerprint']=review.fingerprint(context)
        event={'action':'correction-handoff','task_id':owner,'slot':'corrected','claim_id':uuid.uuid4().hex,
            'source_claim_id':source_claim_id,'receipt_fingerprint':record['receipt_fingerprint'],
            'evidence_fingerprint':verified['evidence_fingerprint'],'context':context}
        updated=occupancy.append(binding,state,event)
        results.append({'format':'ccr-native-correction-handoff/v1','event':event,
            'source_history_preserved':True,'occupancy_count_unchanged':True,'same_session_required':native['child_id'],
            'dispatch_authorized':False,'model_started':False,'machine_completion_verified':False,
            'technical_accepted':False,'whole_staged_loop_accepted':False})
        return updated
    occupancy.transaction(binding,'transition',guard=guard)
    return results[0]


def verify_retained(binding,receipt_binding,state,path):
    """Recompute the historical handoff, not current liveness or dispatch."""
    replay=occupancy.replay(binding,state)
    record=json.loads(receipts.bounded_result(path))
    if record.get('format')!='ccr-native-source-structural-correction-evidence/v2':
        raise ValueError('Prefix-bound V2 correction evidence required')
    event=replay['correction_handoffs'].get(record.get('claim_id'))
    if event is None or event['task_id']!=record.get('task_id'):raise ValueError('Original handoff event missing')
    indices=[i for i,row in enumerate(state['events']) if row['event']==event]
    if len(indices)!=1:raise ValueError('Exactly one original correction handoff required')
    prefix=copy.deepcopy(state);prefix['events']=prefix['events'][:indices[0]]
    prefix['fingerprint']=review.fingerprint({k:v for k,v in prefix.items() if k!='fingerprint'})
    before=occupancy.replay(binding,prefix)
    verified=evidence.verify_retained(binding,receipt_binding,prefix,path)
    native=before['native_invocations'][record['claim_id']];owner=record['task_id']
    manifest=review.load_json(Path(receipt_binding['delivery']['tasks']))
    rows=[row for row in receipts.inventory(receipt_binding,manifest) if row['task_id']==owner and row['slot']=='source']
    if len(rows)!=1 or rows[0]['status']!='failed' or rows[0]['session_id']!=native['child_id']:
        raise ValueError('Original failed source receipt differs from handoff')
    source=rows[0];errors=admission.structural_errors(manifest,owner,receipts.bounded_result(source['snapshot_path']))
    value={'format':'chip-review-stage-correction-admission/v1','task_id':owner,'slot':'corrected',
        'session_id':native['child_id'],'manifest_fingerprint':manifest['fingerprint'],
        'selected_receipt_fingerprint':source['fingerprint'],'previous_result_sha256':source['result_sha256'],
        'structural_errors':errors,'model_started':False,'native_return_and_writer_audited':True,
        'technical_revision_accepted':False,'original_whole_read_established':True,
        'correction_evidence_fingerprint':verified['evidence_fingerprint'],
        'source_read_basis':'independently_recomputed_native_correction_evidence/v2'}
    value['fingerprint']=review.fingerprint(value)
    expected={'format':'chip-review-stage-claim-context/v1','admission':value}
    expected['fingerprint']=review.fingerprint(expected)
    if (event['context']!=expected or event['receipt_fingerprint']!=source['fingerprint']
        or event['evidence_fingerprint']!=verified['evidence_fingerprint']):
        raise ValueError('Handoff context differs from independent original-source recomputation')
    after=occupancy.append(binding,prefix,event)
    if len(before['active'])!=len(occupancy.replay(binding,after)['active']):raise ValueError('Correction handoff occupancy count changed')
    return {'format':'ccr-native-correction-handoff-verification/v1','task_id':owner,
        'retained_content_verified':True,'source_prefix_fingerprint':prefix['fingerprint'],
        'handoff_event_fingerprint':state['events'][indices[0]]['fingerprint'],
        'occupancy_count_unchanged':True,'dispatch_authorized':False,'correction_started':False,
        'current_process_liveness_verified':False,'historical_api_authenticity_proven':False,
        'machine_completion_verified':False,'technical_accepted':False,'whole_staged_loop_accepted':False}
