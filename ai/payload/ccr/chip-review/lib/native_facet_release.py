"""Native facet receipt success custody, never semantic/full-loop acceptance."""
import copy
import json
from pathlib import Path

import chip_review as review
import native_delivery as delivery
import native_failure_custody as custody
import native_failure_release as registration
from native_background_lifecycle import bind
import read_proof
import review_snapshot
import staged_bridge as bridge
import staged_occupancy as occupancy
import staged_receipt as receipts
import staged_writer_audit as writers
from trace_assignment import verify_plan


def evaluate(original,state,owner,claim_id,parent_path,child_path):
    bound=bridge.occupancy_binding(original);rb=original['receipts'];native_binding=rb['delivery']
    raw=custody.read(native_binding['tasks'])
    if custody.digest(raw)!=bound['manifest_sha256']:raise ValueError('Original facet manifest changed')
    manifest=json.loads(raw);replay=occupancy.replay(bound,state)
    active=replay['active'].get(owner);native=replay['native_invocations'].get(claim_id)
    if (active is None or active['claim_id']!=claim_id or not active['slot'].startswith('followup-')
        or native is None or native['slot']!=active['slot'] or native['task_id']!=owner):
        raise ValueError('Original active native facet claim required')
    context=active['context'];expected=context['admission'];slot=active['slot']
    path,plan,digest=bridge.fixed_plan(original,context['plan_path'])
    if digest!=context['plan_sha256']:raise ValueError('Claimed facet plan changed')
    authority_raw=custody.read(original['authority'])
    if custody.digest(authority_raw)!=original['authority_sha256']:raise ValueError('Original facet authority changed')
    authority=json.loads(authority_raw)
    from traceability import verify_inventory
    verify_inventory(manifest,authority)
    verified=verify_plan(manifest,authority,plan,review.validate_findings)
    assigned={item['work_id'] for item in verified['assignments'] if item['task_id']==owner}
    if (verified['fingerprint']!=expected['plan_fingerprint'] or verified['required_work_count']!=expected['required_work_count']
        or not expected['assigned_pending_work_ids'] or not set(expected['assigned_pending_work_ids'])<=assigned
        or expected['session_id']!=native['child_id']):
        raise ValueError('Facet claim differs from original full plan/authority/session')
    rows=receipts.owner_order([row for row in receipts.inventory(rb,manifest) if row['task_id']==owner],rb['slots'][owner])
    indexes=[i for i,row in enumerate(rows) if row['slot']==slot]
    if len(indexes)!=1 or indexes[0]==0:raise ValueError('Exactly one facet receipt and predecessor required')
    index=indexes[0];receipt=rows[index];previous=rows[index-1]
    if (receipt['status']!='recorded' or receipt.get('completion_status')!='completed'
        or receipt['session_id']!=native['child_id'] or previous['fingerprint']!=expected['selected_receipt_fingerprint']
        or receipt.get('previous_receipt_fingerprint')!=previous['fingerprint']):
        raise ValueError('Facet receipt differs from exact original completed predecessor/session')
    predecessor=[item for item in replay['native_admissions'].values()
        if item['task_id']==owner and item['receipt_fingerprint']==previous['fingerprint']]
    if len(predecessor)!=1:raise ValueError('Facet needs one exact original predecessor native admission')
    candidates=[]
    for candidate in (Path(native_binding['work'])/'output').rglob('admission.json'):
        document=json.loads(receipts.bounded_result(receipts.ordinary(candidate)))
        if document.get('fingerprint')==predecessor[0]['admission_fingerprint']:candidates.append(candidate)
    if len(candidates)!=1:raise ValueError('Original predecessor native admission artifact missing/duplicate')
    import native_success_release
    predecessor_audit=native_success_release.verify_admission(bound,rb,state,candidates[0])
    raws=[custody.read(p) for p in (parent_path,child_path)];parent,child=[json.loads(value) for value in raws]
    if registration.observed_event(owner,slot,claim_id,native['invocation'],parent,child)!=native:
        raise ValueError('Facet original native dispatch differs')
    for document in (parent,child):
        info=document['info']
        if info.get('directory',info.get('location',{}).get('directory'))!=native_binding['work']:
            raise ValueError('Facet native export namespace differs')
    lifecycle=bind(parent,[child],list(bound['slots']));closure=lifecycle['closures'].get(native['invocation'])
    if closure is None or closure['child_id']!=native['child_id'] or closure['terminal_state']!='completed':
        raise ValueError('Facet lacks bound completed native terminal evidence')
    proof=read_proof.build_proof(manifest,owner,[child_path])
    if not proof['whole_task_delivered'] or proof['owner_sessions']!=[native['child_id']]:
        raise ValueError('Facet lost original full source delivery')
    messages=read_proof.native_messages(child)
    writer=writers.audit([{'messages':messages}],[{'task_id':owner,'session_id':native['child_id'],
        'path':receipt['attempt_path'],'sha256':receipt['result_sha256']}])
    if not writer['visible_structured_writer_controls_passed']:raise ValueError('Facet lacks exact original native writer')
    deadline=closure['terminal_time'] if closure.get('native_format')=='v1' else closure['idle_time']
    target=str(Path(receipt['attempt_path']).resolve())
    for message in messages:
        for part in message['parts']:
            if part.get('type')!='tool' or part.get('tool') not in ('write','edit') or str(Path(part['state']['input'].get('filePath','')).resolve())!=target:continue
            timing=part['state']['time']
            if not closure['start']<=timing['start']<=timing['end']<=deadline:
                raise ValueError('Facet native writer outside original invocation')
    if type(receipt.get('created_ns')) is not int or receipt['created_ns']<closure['effective_end']*1000000:
        raise ValueError('Facet receipt predates native closure')
    return {'format':'ccr-native-facet-success-admission/v1','bridge_binding':original,'task_id':owner,'slot':slot,
        'claim_id':claim_id,'manifest_sha256':bound['manifest_sha256'],'claim_context':context,
        'receipt_fingerprint':receipt['fingerprint'],'predecessor_verification':predecessor_audit,
        'native_invocation':native,'terminal':closure,'writer_audit':writer,
        'fresh_read_proof_fingerprint':proof['fingerprint'],
        'exports':{str(Path(p).absolute()):custody.digest(value) for p,value in zip((parent_path,child_path),raws)},
        'machine_completion_verified':True,'technical_accepted':False,'facet_work_completion_established':False,
        'whole_staged_loop_accepted':False}


def release(original,host,parent_path,child_path,destination,*,owner,claim_id):
    bound=bridge.occupancy_binding(original);rb=original['receipts']
    if bound.get('native_server')!=host.binding:raise ValueError('Original alive facet host required')
    destination=Path(destination).absolute();receipts.directory(destination.parent)
    if not destination.is_relative_to(host.work/'output'):raise ValueError('Facet admission outside original output')
    manifest=json.loads(custody.read(rb['delivery']['tasks']));results=[]
    def guard(_binding,_action,state,*_args):
        with review_snapshot.verification_scope(manifest['snapshot']):
            delivery.check(rb['delivery'],environment=host.client_environment())
            before=evaluate(original,state,owner,claim_id,parent_path,child_path);native=before['native_invocation']
            expected={'parent_id':native['parent_id'],'owner_id':owner,'child_id':native['child_id'],
                'inactive_observed':True,'technical_accepted':False}
            if host.require_child_inactive(native['parent_id'],owner,native['child_id'])!=expected:
                raise ValueError('Facet child still active or changed')
            delivery.check(rb['delivery'],environment=host.client_environment())
            if evaluate(original,state,owner,claim_id,parent_path,child_path)!=before:
                raise ValueError('Facet evidence changed during native observation')
        before['fingerprint']=review.fingerprint(before)
        event={'action':'success-release','task_id':owner,'slot':before['slot'],'claim_id':claim_id,
            'receipt_fingerprint':before['receipt_fingerprint'],'admission_fingerprint':before['fingerprint']}
        updated=occupancy.append(bound,state,event)
        destination.mkdir(mode=0o700);path=destination/'admission.json';delivery.publish(path,before)
        results.append({'task_id':owner,'slot':before['slot'],'admission':str(path),
            'machine_completion_verified':True,'technical_accepted':False,'facet_work_completion_established':False,
            'whole_staged_loop_accepted':False})
        return updated
    occupancy.transaction(bound,'transition',guard=guard)
    return results[0]


def verify_admission(bound,rb,state,path):
    path=receipts.ordinary(Path(path));record=json.loads(receipts.bounded_result(path))
    if (path.name!='admission.json' or not path.is_relative_to(Path(rb['delivery']['work'])/'output')
        or record.get('format')!='ccr-native-facet-success-admission/v1'
        or record.get('fingerprint')!=review.fingerprint({k:v for k,v in record.items() if k!='fingerprint'})
        or record.get('bridge_binding',{}).get('receipts')!=rb
        or bridge.occupancy_binding(record['bridge_binding'])!=bound):
        raise ValueError('Original full facet admission artifact required')
    positions=[i for i,row in enumerate(state['events']) if row['event'].get('action')=='success-release'
        and row['event'].get('claim_id')==record['claim_id']]
    if len(positions)!=1:raise ValueError('One original facet success-release event required')
    index=positions[0];event=state['events'][index]['event']
    if (event['slot']!=record['slot'] or event['task_id']!=record['task_id']
        or event['admission_fingerprint']!=record['fingerprint'] or event['receipt_fingerprint']!=record['receipt_fingerprint']):
        raise ValueError('Facet success event differs from original receipt/admission')
    prefix=copy.deepcopy(state);prefix['events']=prefix['events'][:index]
    prefix['fingerprint']=review.fingerprint({k:v for k,v in prefix.items() if k!='fingerprint'})
    native=occupancy.replay(bound,prefix)['native_invocations'][record['claim_id']];exports={}
    if len(record['exports'])!=2:raise ValueError('Two original facet exports required')
    for name,digest in record['exports'].items():
        raw=custody.read(name)
        if custody.digest(raw)!=digest:raise ValueError('Retained facet export changed')
        sid=json.loads(raw)['info']['id']
        if sid not in (native['parent_id'],native['child_id']) or sid in exports:
            raise ValueError('Retained facet export identity differs')
        exports[sid]=name
    computed=evaluate(record['bridge_binding'],prefix,event['task_id'],event['claim_id'],
        exports[native['parent_id']],exports[native['child_id']])
    computed['fingerprint']=review.fingerprint(computed)
    if computed!=record:raise ValueError('Facet admission differs from independent content replay')
    return {'format':'ccr-native-facet-success-verification/v1','task_id':event['task_id'],
        'slot':record['slot'],'receipt_fingerprint':record['receipt_fingerprint'],
        'assigned_pending_work_ids':computed['claim_context']['admission']['assigned_pending_work_ids'],
        'admission_fingerprint':record['fingerprint'],'retained_content_verified':True,
        'current_process_liveness_verified':False,'historical_api_authenticity_proven':False,
        'technical_accepted':False,'facet_work_completion_established':False,'whole_staged_loop_accepted':False}
