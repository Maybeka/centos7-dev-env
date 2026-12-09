"""Preserve new-session facet delivery separately from same-session receipts.

A delivery capsule never creates an admission or releases occupancy. Original
source receipts/proofs are provenance, not this child's reading evidence.
"""
import hashlib
import json
from pathlib import Path
import time

import chip_review as review
import native_continuation_facet_claim as facet
import native_continuation_facet_dispatch as dispatch
import native_continuation_facet_input as inputs
import native_continuation_plan as plans
import native_delivery as delivery
import native_failure_release as registration
import native_failure_custody as custody
from native_background_lifecycle import bind
import read_proof
import review_snapshot
import staged_admission
import staged_bridge as bridge
import staged_occupancy as occupancy
import staged_receipt as receipts
import staged_retention
import staged_writer_audit as writers
from staged_call_audit import finite

FORMAT='ccr-continuation-facet-delivery/v1'
CONTEXT_FORMAT='ccr-continuation-facet-delivery/v2'
FILES=('input.json','result.json','parent.json','child.json','read-proof.json')


def profile(original):
    if not facet.delivery_enabled(original):raise ValueError('New explicit facet delivery profile required; no old-profile promotion')
    return facet.descriptor(original)


def active_claim(original,state,owner,claim_id):
    profile(original);bound=bridge.occupancy_binding(original);replay=occupancy.replay(bound,state)
    active=replay['active'].get(owner);native=replay['native_invocations'].get(claim_id)
    authorization=replay['dispatch_authorizations'].get(claim_id)
    if (active is None or active['claim_id']!=claim_id or active['slot']!='followup-01'
            or native is None or authorization is None or native['task_id']!=owner
            or native['slot']!=active['slot'] or owner in replay['failed']):
        raise ValueError('Original active and bound first-facet child required')
    dispatch.verify_binding(original,active,authorization,native['child_id'])
    return active,native


def evaluate(original,state,owner,claim_id,root):
    """Independently replay preserved literal exports and bytes, no live API."""
    active,native=active_claim(original,state,owner,claim_id)
    work=Path(original['receipts']['delivery']['work']);root=receipts.directory(root)
    if root!=work/'output/continuation-facet-deliveries'/claim_id:
        raise ValueError('Delivery capsule must use the original fixed claim directory')
    load=lambda name:review.load_json(receipts.ordinary(root/name))
    document=load('input.json');rb=original['receipts'];nb=rb['delivery']
    expected={'format':'ccr-continuation-facet-delivery-input/v1','bridge_binding':original,
        'state':state,'task_id':owner,'claim_id':claim_id,'native_invocation':native,
        'attempt_path':rb['slots'][owner][active['slot']],'captured_ns':document.get('captured_ns')}
    if document!=expected:raise ValueError('Original delivery inputs differ from binding/state/native invocation')
    raw=receipts.bounded_result(root/'result.json');digest=hashlib.sha256(raw).hexdigest()
    if receipts.bounded_result(document['attempt_path'])!=raw:
        raise ValueError('Original native result changed after private capture')
    manifest=review.load_json(receipts.ordinary(Path(nb['tasks'])))
    if delivery.digest(nb['tasks'])!=nb['tasks_sha256']:raise ValueError('Original manifest bytes changed')
    plan_path=receipts.ordinary(original['continuation_facet']['plan'])
    if delivery.digest(plan_path)!=original['continuation_facet']['plan_sha256']:
        raise ValueError('Original fixed continuation plan changed')
    plan=review.load_json(plan_path)
    plans.verify(plan,plan['original_inputs']['tasks'],plan['original_inputs']['authority'])
    parent=load('parent.json');child=load('child.json')
    if registration.observed_event(owner,active['slot'],claim_id,native['invocation'],parent,child)!=native:
        raise ValueError('Delivery exports do not match the actual original task')
    for exported in (parent,child):
        info=exported['info']
        if info.get('directory',info.get('location',{}).get('directory'))!=str(work):
            raise ValueError('Delivery export workspace differs')
    closure=bind(parent,[child],list(rb['slots']))['closures'].get(native['invocation'])
    if closure is None or closure['child_id']!=native['child_id'] or closure['terminal_state']!='completed':
        raise ValueError('Bound completed native invocation required before delivery capture')
    if type(document.get('captured_ns')) is not int or document['captured_ns']<closure['effective_end']*1000000:
        raise ValueError('Delivery capture predates the bound native closure')
    proof=read_proof.build_proof(manifest,owner,[root/'child.json'])
    errors=[]
    if proof!=load('read-proof.json'):raise ValueError('Preserved fresh proof differs from independent native replay')
    if proof['owner_sessions']!=[native['child_id']]:raise ValueError('Historical/foreign session cannot supply fresh reads')
    if not proof['whole_task_delivered']:errors.append({'code':'fresh_owner_delivery_incomplete'})
    messages=read_proof.native_messages(child)
    deadline=closure['terminal_time'] if closure.get('native_format')=='v1' else closure['idle_time']
    # This is a fresh first invocation, not a same-session continuation. Whole
    # delivery must not be assembled from an unbound later resumed turn.
    for message in messages:
        info=message.get('info',{})
        for part in message.get('parts',[]):
            if part.get('type')!='tool' or part.get('state',{}).get('status')!='completed':continue
            timing=part.get('state',{}).get('time',{})
            if (info.get('role')!='assistant' or info.get('agent')!='ccr-'+owner or info.get('sessionID')!=native['child_id']
                    or not isinstance(info.get('id'),str) or not info['id']
                    or part.get('sessionID')!=native['child_id'] or part.get('messageID')!=info.get('id')
                    or not isinstance(part.get('id'),str) or not part['id']
                    or not finite(timing.get('start')) or not finite(timing.get('end'))
                    or not closure['start']<=timing['start']<=timing['end']<=deadline):
                raise ValueError('New facet tool delivery lies outside its exact bound invocation/identity')
    writer=writers.audit([{'messages':messages}],[{'task_id':owner,'session_id':native['child_id'],
        'path':document['attempt_path'],'sha256':digest}])
    if not writer['visible_structured_writer_controls_passed']:errors.append({'code':'native_result_writer_unverified'})
    for message in messages:
        for part in message['parts']:
            target=part.get('state',{}).get('input',{}).get('filePath')
            if (part.get('type')=='tool' and part.get('tool') in ('write','edit')
                    and isinstance(target,str) and Path(target).is_absolute()
                    and Path(target).resolve()==Path(document['attempt_path']).resolve()):
                timing=part['state']['time']
                if not closure['start']<=timing['start']<=timing['end']<=deadline:
                    raise ValueError('New facet writer lies outside its bound native invocation')
    handoff_path=receipts.ordinary(active['context']['handoff_path'])
    if delivery.digest(handoff_path)!=active['context']['handoff_sha256']:raise ValueError('Original claimed handoff changed')
    handoff=review.load_json(handoff_path);old=handoff['historical_result']
    previous_raw=receipts.bounded_result(old['result'])
    if hashlib.sha256(previous_raw).hexdigest()!=old['result_sha256']:
        raise ValueError('Original historical result changed; no cumulative fallback')
    previous=json.loads(previous_raw)
    if previous!=handoff['previous_result']:raise ValueError('Claimed historical content differs from its original result')
    cumulative=None
    try:
        shape=staged_admission.structural_errors(manifest,owner,raw)
        if shape:errors.append({'code':'result_structure_invalid','details':shape})
        cumulative=staged_retention.audit(previous,json.loads(raw))
    except (ValueError,review.ReviewError) as error:
        errors.append({'code':'result_structure_or_retention_failed','reason':str(error)})
    context_proof=None
    if facet.context_enabled(original):
        expected_prompt=inputs.projection(original,state,owner,claim_id)['dispatch_prompt']
        calls=[part for message in read_proof.native_messages(parent) for part in message.get('parts',[])
            if message.get('info',{}).get('id','')+'/'+str(part.get('id'))==native['invocation']
            and part.get('type')=='tool' and part.get('tool')=='task']
        prompt=calls[0].get('state',{}).get('input',{}).get('prompt') if len(calls)==1 else None
        if not isinstance(prompt,str) or not (prompt==expected_prompt or prompt.startswith(expected_prompt+'\n')):
            raise ValueError('Actual task must forward the original frozen handoff prompt, not a rewritten source contract')
        context_proof=inputs.proof(original,state,owner,claim_id,child)
        if context_proof!=load('context-proof.json'):raise ValueError('Handoff proof differs from actual model-visible native pages')
        if not context_proof['complete']:errors.append({'code':'handoff_context_delivery_incomplete'})
    names=(*FILES,'context-proof.json') if context_proof is not None else FILES
    value={'format':CONTEXT_FORMAT if context_proof is not None else FORMAT,'task_id':owner,'slot':active['slot'],'claim_id':claim_id,
        'status':'failed' if errors else 'captured','errors':errors,
        'bridge_fingerprint':bound_fingerprint(original),'native_invocation':native,'terminal':closure,
        'files':{name:{'path':str(root/name),'sha256':delivery.digest(receipts.ordinary(root/name))} for name in names},
        'result_sha256':digest,'fresh_read_proof_fingerprint':proof['fingerprint'],
        'whole_task_delivered':proof['whole_task_delivered'],'writer_audit':writer,'cumulative_audit':cumulative,
        'historical_result':old,'assigned_pending_work_ids':active['context']['admission']['assigned_pending_work_ids'],
        'historical_read_proof_is_fresh':False,'receipt_admission_enabled':False,'claim_released':False,
        'fresh_tool_invocation_interval_verified':True,
        'handoff_context_delivery_established':bool(context_proof and context_proof['complete']),
        'technical_accepted':False,'facet_work_completion_established':False,'full_continuation_accepted':False}
    if context_proof is not None:
        value['context_delivery_proof_fingerprint']=context_proof['fingerprint']
        value['dispatch_input_contract']=inputs.contract_info(original,active)
        value['frozen_handoff_prompt_forwarded']=True
    value['fingerprint']=review.fingerprint(value)
    return value


def bound_fingerprint(original):return bridge.occupancy_binding(original)['bridge_fingerprint']


def capture(original,host,owner,claim_id,parent_path,child_path):
    """Preserve first, audit outside locks, then commit without a ledger event."""
    profile(original);nb=original['receipts']['delivery'];bound=bridge.occupancy_binding(original)
    if host.binding!=nb['native_server'] or host.work!=Path(nb['work']):raise ValueError('Original owned live host required')
    state=occupancy.transaction(bound,'status')['state'];active,native=active_claim(original,state,owner,claim_id)
    root=host.work/'output/continuation-facet-deliveries'
    if not root.exists():root.mkdir(mode=0o700)
    receipts.directory(root);destination=root/claim_id;destination.mkdir(mode=0o700)
    source=receipts.ordinary(original['receipts']['slots'][owner][active['slot']])
    raw=receipts.bounded_result(source)
    input_value={'format':'ccr-continuation-facet-delivery-input/v1','bridge_binding':original,'state':state,
        'task_id':owner,'claim_id':claim_id,'native_invocation':native,'attempt_path':str(source),'captured_ns':time.time_ns()}
    delivery.publish(destination/'input.json',input_value)
    for name,content in (('result.json',raw),('parent.json',custody.read(parent_path)),
            ('child.json',custody.read(child_path))):
        path=destination/name
        with path.open('xb') as stream:stream.write(content)
        path.chmod(0o444)
    manifest=review.load_json(receipts.ordinary(nb['tasks']))
    proof=read_proof.build_proof(manifest,owner,[destination/'child.json'])
    delivery.publish(destination/'read-proof.json',proof)
    if facet.context_enabled(original):
        delivery.publish(destination/'context-proof.json',inputs.proof(original,state,owner,claim_id,
            review.load_json(receipts.ordinary(destination/'child.json'))))
    with review_snapshot.verification_scope(manifest['snapshot']):
        delivery.check(nb,environment=host.client_environment())
        value=evaluate(original,state,owner,claim_id,destination)
        expected={'parent_id':native['parent_id'],'owner_id':owner,'child_id':native['child_id'],
            'inactive_observed':True,'technical_accepted':False}
        if host.require_child_inactive(native['parent_id'],owner,native['child_id'])!=expected:
            raise ValueError('Actual delivery child is not inactive')
        delivery.check(nb,environment=host.client_environment())
        if evaluate(original,state,owner,claim_id,destination)!=value:
            raise ValueError('Delivery bytes changed during native observation')
    def commit(_binding,_action,latest,*_args):
        now=occupancy.replay(bound,latest)
        if (now['active'].get(owner)!=active or now['native_invocations'].get(claim_id)!=native
                or owner in now['failed'] or delivery.digest(source)!=hashlib.sha256(raw).hexdigest()):
            raise ValueError('Original claim/writer changed during delivery capture')
        dispatch._protected(original,active)
        if any(delivery.digest(receipts.ordinary(item['path']))!=item['sha256'] for item in value['files'].values()):
            raise ValueError('Preserved delivery bytes changed before commit')
        delivery.publish(destination/'delivery.json',value)
    occupancy.transaction(bound,'status',guard=commit)
    return {'delivery':str(destination/'delivery.json'),'status':value['status'],
        'claim_retained':True,'review_admitted':False,'whole_task_delivered':proof['whole_task_delivered']}


def verify(path):
    """Offline replay accepts failed capsules as failed, never green admission."""
    path=receipts.ordinary(Path(path).absolute())
    if path.name!='delivery.json':raise ValueError('Original delivery.json required')
    value=review.load_json(path);document=review.load_json(receipts.ordinary(path.parent/'input.json'))
    original=document['bridge_binding'];state=document['state'];bound=bridge.occupancy_binding(original)
    latest=occupancy.transaction(bound,'status')['state']
    if latest['events'][:len(state['events'])]!=state['events']:
        raise ValueError('Delivery state is not an unchanged prefix of the original ledger')
    manifest=review.load_json(receipts.ordinary(original['receipts']['delivery']['tasks']))
    with review_snapshot.readonly_decision_scope(manifest['snapshot']):
        expected=evaluate(original,state,document['task_id'],document['claim_id'],path.parent)
    if expected!=value:raise ValueError('Delivery record differs from independent native/content replay')
    return {'format':'ccr-continuation-facet-delivery-verification/v1','status':value['status'],
        'delivery_fingerprint':value['fingerprint'],'task_id':value['task_id'],'claim_id':value['claim_id'],
        'whole_task_delivered':value['whole_task_delivered'],'retained_content_verified':True,
        'fresh_tool_invocation_interval_verified':True,
        'handoff_context_delivery_established':value['handoff_context_delivery_established'],
        'review_admitted':False,'claim_released':False,'technical_accepted':False,'full_continuation_accepted':False}


def verify_current(path,expected_sha256):
    path=receipts.ordinary(Path(path).absolute())
    if path.resolve()!=path or delivery.digest(path)!=expected_sha256:
        raise ValueError('Exact canonical original delivery capsule required')
    value=verify(path)
    if delivery.digest(receipts.ordinary(path))!=expected_sha256:
        raise ValueError('Original delivery capsule changed during verification')
    return value
