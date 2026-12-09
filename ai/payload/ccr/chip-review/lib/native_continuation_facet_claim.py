"""Internal first-facet occupancy with historical provenance.

No local source receipt or native success is fabricated to satisfy the normal
same-session prerequisite. Old profiles are claim-only; explicitly prepared
dispatch profiles have a separate claim format. Sealing remains off in both.
"""
from pathlib import Path
import uuid

import chip_review as review
import native_continuation_facet as handoff
import native_continuation_report as reports
import native_delivery as delivery
import staged_bridge as bridge
import staged_occupancy as occupancy
import staged_receipt as receipts
import native_facet_history as facet_history

FORMAT='ccr-continuation-facet-claim/v1'
DISPATCH_FORMAT='ccr-continuation-facet-dispatch-claim/v1'


def dispatch_enabled(binding):
    value=binding.get('continuation_facet_dispatch_enabled')
    if 'continuation_facet_dispatch_enabled' in binding and value is not True:
        raise ValueError('Facet dispatch profile must be explicitly fixed true or absent')
    if value is True and binding.get('continuation_facet') is None:
        raise ValueError('Facet dispatch cannot exist without its original facet profile')
    return value is True


def delivery_enabled(binding):
    value=binding.get('continuation_facet_delivery_enabled')
    if 'continuation_facet_delivery_enabled' in binding and (value is not True or not dispatch_enabled(binding)):
        raise ValueError('Facet delivery requires an explicitly fixed fresh dispatch profile')
    return value is True


def context_enabled(binding):
    value=binding.get('continuation_facet_context_enabled')
    if 'continuation_facet_context_enabled' in binding and (value is not True or not delivery_enabled(binding)):
        raise ValueError('Facet context delivery requires a fresh explicit delivery profile')
    return value is True


def commit_enabled(binding):
    value=binding.get('continuation_facet_commit_enabled')
    if 'continuation_facet_commit_enabled' in binding and (value is not True or not context_enabled(binding)
            or binding.get('receipts',{}).get('cross_attempt_facets_enabled') is not True):
        raise ValueError('Facet commit requires a fresh explicit context and cross-attempt receipt profile')
    return value is True


TECHNICAL=('format','original_manifest_fingerprint','inventory_fingerprint','snapshot_id','snapshot_root',
    'current','original_owner_count','original_file_assignments','authority_item_count','required_facet_work_count',
    'task','background','review_brief','assignment_plan_fingerprint','assigned_pending_work',
    'assigned_pending_work_count','authority_items','historical_result','previous_result','result_template',
    'requested_session','new_native_session_required','fresh_whole_owner_read_required',
    'historical_read_proof_is_fresh','requires_dispatch_time_reaudit','requires_historical_loop_progress_check',
    'execution_supported','claim_created','dispatch_authorized','model_started',
    'technical_association_accepted','full_continuation_implemented','policy')


def technical(value):
    if (not isinstance(value,dict) or value.get('format')!=handoff.FORMAT
            or value.get('fingerprint')!=review.fingerprint({k:v for k,v in value.items() if k!='fingerprint'})):
        raise ValueError('Exact canonical handoff content required')
    return {key:value[key] for key in TECHNICAL}


def descriptor(binding):
    profile=reports.context(binding)
    if (binding.get('continuation_facet')!=profile or binding.get('dispatch_gate_required') is not True
            or binding.get('continuation_source') is not None or binding.get('continuation_report') is not None):
        raise ValueError('Independent fixed facet continuation profile required; no promotion')
    native=binding['receipts']['delivery'];path=receipts.ordinary(Path(native['work']).parent/'commissioned-run.json')
    run=review.load_json(path)
    if not isinstance(run,dict):raise ValueError('Original commissioned facet descriptor object required')
    mode=run.get('continuation_facet_profile',{});enabled=dispatch_enabled(binding);capture=delivery_enabled(binding)
    context=context_enabled(binding);commit=commit_enabled(binding)
    if (run.get('staged_bridge_binding')!=binding or not native.get('native_server')
            or not isinstance(mode,dict) or mode.get('claim_only') is not (not enabled)
            or enabled and (mode.get('dispatch_protocol_enabled') is not True
                or mode.get('receipt_admission_enabled') is not commit)
            or not enabled and mode.get('dispatch_protocol_enabled') is not None
            or capture and mode.get('delivery_enabled') is not True
            or not capture and mode.get('delivery_enabled') is not None
            or context and mode.get('context_delivery_enabled') is not True
            or not context and mode.get('context_delivery_enabled') is not None
            or commit and mode.get('commit_enabled') is not True
            or not commit and (mode.get('commit_enabled') is not None
                or binding.get('receipts',{}).get('cross_attempt_facets_enabled') is not None)
            or mode.get('dispatch_authorized') is not False
            or any(run.get(key) is not None for key in ('continuation_source_profile','continuation_report_profile',
                'continuation_reservation_profile'))):
        raise ValueError('Original commissioned claim-only facet descriptor required')
    return path,delivery.digest(path)


def claim(binding,owner,assignment):
    current,digest=descriptor(binding)
    plan,_,plan_sha=bridge.fixed_plan(binding,assignment)
    # Full original lineage/snapshot/authority/result/assignment audit outside
    # the short occupancy CAS lock; no caller-supplied saved audit is trusted.
    projected=handoff.build(current,digest,plan,plan_sha,owner)
    if (projected.get('format')!=handoff.FORMAT or projected.get('execution_supported') is not False
            or projected.get('requested_session') is not None
            or projected.get('fresh_whole_owner_read_required') is not True
            or projected.get('new_native_session_required') is not True
            or projected.get('task',{}).get('id')!=owner or not projected.get('assigned_pending_work')):
        raise ValueError('Original unexecuted new-session handoff required')
    work=Path(binding['receipts']['delivery']['work']);root=work/'output/facet-continuation-preconditions'
    if not root.exists():root.mkdir(mode=0o700)
    receipts.directory(root);destination=root/((owner+'-' if delivery_enabled(binding) else '')+uuid.uuid4().hex);destination.mkdir(mode=0o700)
    document=destination/'handoff.json';delivery.publish(document,projected)
    document_sha=delivery.digest(document)
    enabled=dispatch_enabled(binding)
    admission={'format':DISPATCH_FORMAT if enabled else FORMAT,'task_id':owner,'slot':'followup-01','session_id':None,
        'manifest_fingerprint':projected['original_manifest_fingerprint'],
        'task_fingerprint':projected['task']['fingerprint'],'snapshot_id':projected['snapshot_id'],
        'inventory_fingerprint':projected['inventory_fingerprint'],
        'plan_fingerprint':projected['assignment_plan_fingerprint'],
        'assigned_pending_work_ids':[row['work_id'] for row in projected['assigned_pending_work']],
        'historical_result':projected['historical_result'],'handoff_fingerprint':projected['fingerprint'],
        'queue_fingerprint':projected['queue_fingerprint'],
        'prior_occupancy_fingerprint':projected['current_occupancy_fingerprint'],
        'commissioned_run':str(current),'commissioned_run_sha256':digest,
        'continuation_profile':reports.context(binding),'claim_only':not enabled,
        'new_native_session_required':True,'fresh_whole_owner_read_required':True,
        'new_read_proof_established':False,'dispatch_authorized':False,'model_started':False,
        'technical_accepted':False}
    admission['fingerprint']=review.fingerprint(admission)
    context={'format':'chip-review-stage-claim-context/v1','admission':admission,
        'plan_path':str(plan),'plan_sha256':plan_sha,'handoff_path':str(document),'handoff_sha256':document_sha}
    context['fingerprint']=review.fingerprint(context)
    bound=bridge.occupancy_binding(binding)
    def guarded(_binding,_action,state,*_args):
        if (delivery.digest(receipts.ordinary(current))!=digest
                or delivery.digest(receipts.ordinary(plan))!=plan_sha
                or delivery.digest(receipts.ordinary(document))!=document_sha
                or state['fingerprint']!=projected['current_occupancy_fingerprint']):
            raise ValueError('Facet descriptor/plan/handoff or occupancy changed; audit again')
        replay=occupancy.replay(bound,state)
        if owner in replay['active'] or owner in replay['failed'] or replay['used'].get(owner):
            raise ValueError('Inherited owner already used/active/failed; no implicit recovery')
        return context
    result=occupancy.transaction(bound,'claim',owner=owner,slot='followup-01',guard=guarded)
    if context_enabled(binding):
        from native_continuation_facet_input import projection
        projection(binding,result['state'],owner,result['new_claim_id'],create=True)
    return result


def audit_claim(binding,owner,claim_id):
    """Fresh internal dispatch prerequisites, never an authorization token.

    Final reports continue to block on this active claim. A future dispatcher
    must perform its own call here and add explicit new-session/loop gates;
    a saved return is not permission and cannot promote a claim-only profile.
    """
    current,digest=descriptor(binding);bound=bridge.occupancy_binding(binding)
    state=occupancy.transaction(bound,'status')['state'];replay=occupancy.replay(bound,state)
    active=replay['active'].get(owner)
    if (active is None or active['claim_id']!=claim_id or active['slot']!='followup-01'
            or owner in replay['failed'] or claim_id in replay['dispatch_authorizations']
            or claim_id in replay['native_invocations']):
        raise ValueError('One original unbound first-facet claim required')
    context=active['context'];admission=context['admission']
    if (admission['format']!=(DISPATCH_FORMAT if dispatch_enabled(binding) else FORMAT)
            or admission.get('commissioned_run')!=str(current)
            or admission.get('commissioned_run_sha256')!=digest
            or admission.get('continuation_profile')!=reports.context(binding)):
        raise ValueError('Original commissioned facet claim differs')
    plan,_,plan_sha=bridge.fixed_plan(binding,context['plan_path'])
    document=receipts.ordinary(Path(context['handoff_path']))
    root=Path(binding['receipts']['delivery']['work'])/'output/facet-continuation-preconditions'
    if (document.name!='handoff.json' or document.parent.parent!=root
            or delivery.digest(document)!=context['handoff_sha256'] or plan_sha!=context['plan_sha256']):
        raise ValueError('Original fixed handoff/assignment changed')
    original=review.load_json(document);original_technical=technical(original)
    if (original['fingerprint']!=admission['handoff_fingerprint']
            or any(admission.get(a)!=original.get(b) for a,b in (
                ('manifest_fingerprint','original_manifest_fingerprint'),('inventory_fingerprint','inventory_fingerprint'),
                ('snapshot_id','snapshot_id'),('queue_fingerprint','queue_fingerprint'),
                ('prior_occupancy_fingerprint','current_occupancy_fingerprint')))
            or any(admission.get(key) is not False for key in (
                'new_read_proof_established','dispatch_authorized','model_started','technical_accepted'))
            or original['task']['id']!=owner or original['task']['fingerprint']!=admission['task_fingerprint']
            or original['historical_result']!=admission['historical_result']
            or original['assignment_plan_fingerprint']!=admission['plan_fingerprint']
            or [row['work_id'] for row in original['assigned_pending_work']]!=admission['assigned_pending_work_ids']):
        raise ValueError('Original handoff technical ownership/work differs from claim')
    fresh=handoff.build(current,digest,plan,plan_sha,owner,claim_id=claim_id)
    if (fresh.get('predecessor_only') is not True or fresh.get('report_publishable') is not False
            or fresh.get('predecessor_claim_id')!=claim_id or technical(fresh)!=original_technical):
        raise ValueError('Claimed facet technical prerequisites changed; no dispatch')
    historical=facet_history.audit(binding,current,digest)
    if (historical['manifest_fingerprint']!=fresh['original_manifest_fingerprint']
            or historical['inventory_fingerprint']!=fresh['inventory_fingerprint']):
        raise ValueError('Historical facet work belongs to another manifest/inventory')
    loop=facet_history.decide(historical,owner,admission['assigned_pending_work_ids'],fresh['pending_work_ids'])
    observed=[]
    def guarded(_binding,_action,latest,*_args):
        now=occupancy.replay(bound,latest)
        if (now['active'].get(owner)!=active or owner in now['failed']
                or claim_id in now['dispatch_authorizations'] or claim_id in now['native_invocations']
                or delivery.digest(receipts.ordinary(current))!=digest
                or delivery.digest(receipts.ordinary(plan))!=plan_sha
                or delivery.digest(receipts.ordinary(document))!=context['handoff_sha256']):
            raise ValueError('Claim or protected inputs changed during facet precondition audit')
        observed.append(latest['fingerprint'])
    occupancy.transaction(bound,'status',guard=guarded)
    value={'format':'ccr-continuation-facet-dispatch-preconditions/v1','task_id':owner,
        'slot':'followup-01','claim_id':claim_id,'admission_fingerprint':admission['fingerprint'],
        'claimed_handoff_fingerprint':original['fingerprint'],'fresh_handoff_fingerprint':fresh['fingerprint'],
        'technical_payload_fingerprint':review.fingerprint(original_technical),
        'assigned_pending_work_ids':list(admission['assigned_pending_work_ids']),
        'state_fingerprint':observed[0],'requested_session':None,'new_native_session_required':True,
        'fresh_whole_owner_read_required':True,'predecessor_only':True,'report_publishable':False,
        'historical_loop_progress_check_complete':True,'historical_loop_decision':loop,'dispatch_authorized':False,
        'historical_native_session_collection_complete':historical['historical_native_session_collection_complete'],
        'forbidden_historical_session_ids':list(historical['forbidden_historical_session_ids']),
        'owner_historical_session_ids':list(historical['historical_child_ids_by_owner'][owner]),
        'model_started':False,'full_continuation_implemented':False,'technical_accepted':False}
    if context_enabled(binding):
        from native_continuation_facet_input import contract_info
        value['dispatch_input_contract']=contract_info(binding,active)
    value['fingerprint']=review.fingerprint(value)
    return value


def audit_current(current,expected_sha256,owner,claim_id):
    """Operator read-only entry; saved output is not a dispatch capability."""
    path=receipts.ordinary(Path(current).absolute())
    if path.resolve()!=path or path.name!='commissioned-run.json' or delivery.digest(path)!=expected_sha256:
        raise ValueError('Exact canonical original commissioned descriptor required')
    run=review.load_json(path)
    actual,digest=descriptor(run['staged_bridge_binding'])
    if actual!=path or digest!=expected_sha256:raise ValueError('No borrowed/copied commissioned identity')
    value=audit_claim(run['staged_bridge_binding'],owner,claim_id)
    if delivery.digest(receipts.ordinary(path))!=expected_sha256:
        raise ValueError('Original commissioned descriptor changed during precondition audit')
    return value
