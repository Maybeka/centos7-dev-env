"""Admit one native structural correction; preserve its failed source history.

Requires independent handoff, receipt, per-call terminal/writer and fresh owned
inactivity. Machine completion is not semantic or whole-project acceptance.
"""
import copy
import json
from pathlib import Path

import chip_review as review
import native_correction_handoff as handoff
import native_delivery as delivery
import native_failure_custody as custody
import native_failure_release as registration
from native_background_lifecycle import bind
import read_proof
import staged_occupancy as occupancy
import staged_receipt as receipts
import staged_writer_audit as writers
import staged_retention


def retention(previous_raw,current):
    """Preserve recoverable items even when the original envelope was invalid."""
    try:previous=json.loads(previous_raw)
    except ValueError:
        return {'status':'unparseable_original_retained','structured_content_continuity_verified':False}
    if not isinstance(previous,dict):
        if previous:raise ValueError('Non-object original content needs explicit recovery, not silent format replacement')
        return {'status':'empty_non_object_original_retained','structured_content_continuity_verified':False}
    if any(previous.get(category) for category in (*staged_retention.CATEGORIES,'stage_changes')):
        audit=staged_retention.audit(previous,current)
        return {'status':'checked','audit':audit,'structured_content_continuity_verified':True}
    return {'status':'no_original_cumulative_items','structured_content_continuity_verified':True}


def evaluate(binding,rb,state,owner,claim_id,parent_path,child_path):
    native_binding=rb['delivery']
    if (binding.get('native_server')!=native_binding.get('native_server') or
        binding.get('manifest_sha256')!=native_binding['tasks_sha256'] or binding['slots']!=rb['slots']):
        raise ValueError('Original corrected receipt/manifest/server binding required')
    manifest_raw=custody.read(native_binding['tasks'])
    if custody.digest(manifest_raw)!=binding['manifest_sha256']:raise ValueError('Original corrected manifest changed')
    manifest=json.loads(manifest_raw);replay=occupancy.replay(binding,state)
    active=replay['active'].get(owner);native=replay['native_invocations'].get(claim_id)
    transition=next((event for event in replay['correction_handoffs'].values() if event['claim_id']==claim_id),None)
    if (active is None or active['claim_id']!=claim_id or active['slot']!='corrected' or native is None
        or native['slot']!='corrected' or native['task_id']!=owner or transition is None):
        raise ValueError('Original active corrected native handoff required')
    source=replay['native_invocations'][transition['source_claim_id']]
    if native['child_id']!=source['child_id'] or native['parent_id']!=source['parent_id']:
        raise ValueError('Corrected invocation changed original parent/child')
    evidence=Path(native_binding['work'])/'output/source-correction-evidence'/owner/'correction-evidence.json'
    verified=handoff.verify_retained(binding,rb,state,evidence)
    rows=receipts.inventory(rb,manifest)
    candidates=[row for row in rows if row['task_id']==owner and row['slot']=='corrected']
    if len(candidates)!=1:raise ValueError('Exactly one original corrected receipt required')
    receipt=candidates[0]
    if receipt['status']!='recorded' or receipt.get('completion_status')!='completed' or receipt['session_id']!=source['child_id']:
        raise ValueError('Corrected receipt must be independently recorded completed in original session')
    ordered=receipts.owner_order([row for row in rows if row['task_id']==owner],rb['slots'][owner])
    if (len(ordered)<2 or ordered[0]['slot']!='source' or ordered[0]['status']!='failed'
        or ordered[0]['fingerprint']!=transition['receipt_fingerprint'] or ordered[1]!=receipt):
        raise ValueError('Correction cannot replace or discard its original failed source')
    retained_content=retention(receipts.bounded_result(ordered[0]['snapshot_path']),
        json.loads(receipts.bounded_result(receipt['snapshot_path'])))
    raws=[custody.read(path) for path in (parent_path,child_path)]
    parent,child=[json.loads(raw) for raw in raws]
    if registration.observed_event(owner,'corrected',claim_id,native['invocation'],parent,child)!=native:
        raise ValueError('Corrected raw dispatch differs from original native binding')
    for document in (parent,child):
        info=document['info']
        if info.get('directory',info.get('location',{}).get('directory'))!=native_binding['work']:
            raise ValueError('Corrected native export work namespace differs')
    lifecycle=bind(parent,[child],list(binding['slots']));closure=lifecycle['closures'].get(native['invocation'])
    if (lifecycle['parent_id']!=native['parent_id'] or closure is None or closure['child_id']!=source['child_id']
        or closure['agent']!='ccr-'+owner or closure['terminal_state']!='completed'):
        raise ValueError('Corrected receipt lacks original completed native invocation')
    proof=read_proof.build_proof(manifest,owner,[child_path])
    if not proof['whole_task_delivered'] or proof['owner_sessions']!=[source['child_id']]:
        raise ValueError('Corrected session lost original whole source delivery')
    messages=read_proof.native_messages(child)
    writer=writers.audit([{'messages':messages}],[{'task_id':owner,'session_id':source['child_id'],
        'path':receipt['attempt_path'],'sha256':receipt['result_sha256']}])
    if not writer['visible_structured_writer_controls_passed']:raise ValueError('Corrected result has no exact original native writer')
    deadline=closure['terminal_time'] if closure.get('native_format')=='v1' else closure['idle_time']
    target=str(Path(receipt['attempt_path']).resolve())
    for message in messages:
        for part in message['parts']:
            if part.get('type')!='tool' or part.get('tool') not in ('write','edit') or str(Path(part['state']['input'].get('filePath','')).resolve())!=target:continue
            timing=part['state']['time']
            if not closure['start']<=timing['start']<=timing['end']<=deadline:
                raise ValueError('Corrected writer outside its original invocation')
    if type(receipt.get('created_ns')) is not int or receipt['created_ns']<closure['effective_end']*1000000:
        raise ValueError('Corrected receipt predates native closure')
    return {'format':'ccr-native-corrected-success-admission/v1','task_id':owner,'claim_id':claim_id,
        'manifest_sha256':binding['manifest_sha256'],'receipt_fingerprint':receipt['fingerprint'],
        'source_receipt_fingerprint':transition['receipt_fingerprint'],'handoff_verification':verified,
        'native_invocation':native,'terminal':closure,'fresh_read_proof_fingerprint':proof['fingerprint'],
        'exports':{str(Path(path).absolute()):custody.digest(raw) for path,raw in zip((parent_path,child_path),raws)},
        'writer_audit':writer,'source_content_retention':retained_content,
        'machine_completion_verified':True,'source_history_preserved':True,
        'technical_accepted':False,'whole_staged_loop_accepted':False}


def release(binding,rb,host,parent_path,child_path,destination,*,owner,claim_id):
    if not binding.get('native_server') or binding['native_server']!=host.binding:
        raise ValueError('Original alive corrected host required')
    destination=Path(destination).absolute();receipts.directory(destination.parent)
    if not destination.is_relative_to(host.work/'output'):raise ValueError('Corrected admission outside original output')
    result=[]
    def guarded(_binding,_action,state,*_args):
        delivery.check(rb['delivery'],environment=host.client_environment())
        before=evaluate(binding,rb,state,owner,claim_id,parent_path,child_path);native=before['native_invocation']
        expected={'parent_id':native['parent_id'],'owner_id':owner,'child_id':native['child_id'],
            'inactive_observed':True,'technical_accepted':False}
        if host.require_child_inactive(native['parent_id'],owner,native['child_id'])!=expected:
            raise ValueError('Corrected native child still active or changed')
        delivery.check(rb['delivery'],environment=host.client_environment())
        if evaluate(binding,rb,state,owner,claim_id,parent_path,child_path)!=before:
            raise ValueError('Corrected evidence changed during native observation')
        before['fingerprint']=review.fingerprint(before);destination.mkdir(mode=0o700)
        path=destination/'admission.json';delivery.publish(path,before)
        updated=occupancy.append(binding,state,{'action':'success-release','task_id':owner,'slot':'corrected','claim_id':claim_id,
            'receipt_fingerprint':before['receipt_fingerprint'],'admission_fingerprint':before['fingerprint']})
        result.append({'task_id':owner,'admission':str(path),'source_history_preserved':True,'machine_completion_verified':True,
            'technical_accepted':False,'whole_staged_loop_accepted':False})
        return updated
    occupancy.transaction(binding,'transition',guard=guarded)
    return result[0]


def verify_admission(binding,rb,state,path):
    path=receipts.ordinary(Path(path));record=json.loads(receipts.bounded_result(path))
    if (not isinstance(record,dict) or path.name!='admission.json' or not path.is_absolute() or not path.is_relative_to(Path(rb['delivery']['work'])/'output')
        or record.get('format')!='ccr-native-corrected-success-admission/v1'
        or record.get('fingerprint')!=review.fingerprint({key:value for key,value in record.items() if key!='fingerprint'})):
        raise ValueError('Original corrected admission content required')
    positions=[i for i,row in enumerate(state['events']) if row['event'].get('action')=='success-release'
        and row['event'].get('claim_id')==record.get('claim_id')]
    if len(positions)!=1:raise ValueError('Exactly one original corrected success event required')
    index=positions[0];event=state['events'][index]['event']
    if (event['slot']!='corrected' or event['task_id']!=record['task_id'] or event['admission_fingerprint']!=record['fingerprint']
        or event['receipt_fingerprint']!=record['receipt_fingerprint']):raise ValueError('Corrected success event differs')
    prefix=copy.deepcopy(state);prefix['events']=prefix['events'][:index]
    prefix['fingerprint']=review.fingerprint({key:value for key,value in prefix.items() if key!='fingerprint'})
    native=occupancy.replay(binding,prefix)['native_invocations'][record['claim_id']]
    identities={}
    for name,expected in record['exports'].items():
        raw=custody.read(name)
        if custody.digest(raw)!=expected:raise ValueError('Corrected retained native export changed')
        sid=json.loads(raw)['info']['id']
        if sid not in (native['parent_id'],native['child_id']) or sid in identities:raise ValueError('Corrected export identity changed')
        identities[sid]=name
    computed=evaluate(binding,rb,prefix,event['task_id'],event['claim_id'],identities[native['parent_id']],identities[native['child_id']])
    computed['fingerprint']=review.fingerprint(computed)
    if computed!=record:raise ValueError('Corrected admission differs from independent content replay')
    return {'format':'ccr-native-corrected-success-verification/v1','task_id':event['task_id'],
        'admission_fingerprint':record['fingerprint'],'retained_content_verified':True,
        'source_content_retention':computed['source_content_retention'],'source_history_preserved':True,
        'current_process_liveness_verified':False,'historical_api_authenticity_proven':False,
        'technical_accepted':False,'whole_staged_loop_accepted':False}
