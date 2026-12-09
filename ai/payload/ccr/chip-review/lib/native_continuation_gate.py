"""Read-only cross-attempt report admission, not a dispatch or host-liveness gate.

Historical source identities are retained; no synthetic new-native event,
receipt, claim release or read proof is made. Execution integration is pending.
"""
import copy
import json
from pathlib import Path

import chip_review as review
import native_continuation_plan as plans
import native_delivery as delivery
import native_report_gate as gates
import staged_bridge as bridge
import staged_occupancy as occupancy
import staged_receipt as receipts


def _compose(plan, manifest, current, selection):
    """Compose after exact-byte retention checks; build() authenticates inputs."""
    owners=[task['id'] for task in manifest['tasks']]
    if (owners!=plan['scope']['original_owner_ids'] or len(owners)!=len(set(owners))
            or manifest['fingerprint']!=plan['manifest_fingerprint']):
        raise ValueError('Cross-attempt report must retain every original owner')
    if current.get('status')!='verified' or selection['manifest_fingerprint']!=manifest['fingerprint']:
        raise ValueError('Current independent native/receipt audit required')
    selected=[row['task_id'] for row in selection['selected']]
    known=set(current['allowed_source_results'])|set(current['active_owner_ids'])|set(current['failed_owner_ids'])|set(selected)
    if len(selected)!=len(set(selected)) or not known<=set(owners):
        raise ValueError('Current history has duplicate or foreign owners')
    inherited=plan['scope']['inheritable_source_results']
    historical_ids=[row['task_id'] for row in inherited]
    if len(historical_ids)!=len(set(historical_ids)) or not set(historical_ids)<=set(owners):
        raise ValueError('Duplicate or foreign inherited owner')
    from native_continuation_retention import checks
    content_checks=checks(plan,manifest,current,selection)
    result=copy.deepcopy(current)
    lineage=[];suppressed=[]
    for row in inherited:
        owner=row['task_id']
        # Any new receipt, active/failed claim or admission takes precedence.
        # A failed/unadmitted new attempt must never fall back to old success.
        if owner in known:
            suppressed.append(owner)
            continue
        result['allowed_source_results'][owner]=row['result']
        lineage.append(copy.deepcopy(row))
    result['continuation']={
        'format':'ccr-native-cross-attempt-report-lineage/v1',
        'predecessor':plan['predecessor'],'plan_fingerprint':plan['fingerprint'],
        'historical_source_results':lineage,'superseded_historical_owner_ids':suppressed,
        'cross_attempt_content_retention':content_checks,
        'historical_sessions_are_new_read_proofs':False,
        'new_native_success_events_created':False,
        'source_completion_is_not_facet_completion':True,
        'current_process_inactivity_verified':False,
        'dispatch_authorized':False,'full_continuation_accepted':False}
    return result


def predecessor_gate(binding,state,current,selection,request):
    """Omit ONLY one matching unbound first-facet claim for internal audit.

    Actual state/fingerprint remain unchanged. The resulting purpose marker
    must never be accepted by a final renderer as ordinary completion.
    """
    if isinstance(request,dict) and set(request)=={'task_id','slot','claim_id','delivery','delivery_sha256'}:
        return delivered_predecessor_gate(binding,state,current,selection,request)
    if (binding.get('continuation_facet') is None or not isinstance(request,dict)
            or set(request)!={'task_id','slot','claim_id'} or request['slot']!='followup-01'):
        raise ValueError('Explicit first-facet predecessor context required')
    bound=bridge.occupancy_binding(binding);replay=occupancy.replay(bound,state)
    owner=request['task_id'];token=request['claim_id'];active=replay['active'].get(owner)
    if (active is None or active['slot']!=request['slot'] or active['claim_id']!=token
            or active.get('context',{}).get('admission',{}).get('format')!=(
                'ccr-continuation-facet-dispatch-claim/v1' if binding.get('continuation_facet_dispatch_enabled') is True
                else 'ccr-continuation-facet-claim/v1')
            or owner in replay['failed'] or token in replay['dispatch_authorizations']
            or token in replay['native_invocations'] or current.get('status')!='verified'
            or current.get('state_fingerprint')!=state['fingerprint']
            or current.get('active_owner_ids',[]).count(owner)!=1
            or owner in current.get('failed_owner_ids',[]) or owner in current.get('allowed_source_results',{})
            or any(row['task_id']==owner for row in selection['selected'])):
        raise ValueError('Internal predecessor view needs its exact unbound active claim and no local result/failure')
    value=copy.deepcopy(current)
    value['active_owner_ids']=[item for item in value['active_owner_ids'] if item!=owner]
    value.update(purpose='facet_predecessor_check_only',predecessor_owner=owner,
        predecessor_claim_id=token,current_facet_completion_established=False)
    return value


def delivered_predecessor_gate(binding,state,current,selection,request):
    """Only captured v2 gives a bound-claim *internal* predecessor view.

    No original rule for unbound claims is relaxed. Final reporting still
    collects the real active ledger and cannot consume this purpose marker.
    """
    import native_continuation_facet_delivery as capsules
    import native_continuation_facet_claim as facets
    if (not facets.context_enabled(binding) or request['slot']!='followup-01'
            or binding.get('continuation_facet') is None):
        raise ValueError('Original context-enabled delivered first-facet claim required')
    owner=request['task_id'];token=request['claim_id'];bound=bridge.occupancy_binding(binding)
    replay=occupancy.replay(bound,state);active=replay['active'].get(owner)
    native=replay['native_invocations'].get(token)
    if (active is None or active['task_id']!=owner or active['slot']!=request['slot'] or active['claim_id']!=token
            or native is None or native['task_id']!=owner or native['slot']!=active['slot']
            or token not in replay['dispatch_authorizations'] or token in replay['native_admissions']
            or owner in replay['failed'] or current.get('status')!='verified'
            or current.get('state_fingerprint')!=state['fingerprint']
            or current.get('active_owner_ids',[]).count(owner)!=1
            or owner in current.get('failed_owner_ids',[]) or owner in current.get('allowed_source_results',{})
            or any(row['task_id']==owner for row in selection['selected'])):
        raise ValueError('Delivered predecessor needs exact active native claim without local success/failure')
    path=receipts.ordinary(Path(request['delivery']).absolute())
    if path!=Path(binding['receipts']['delivery']['work'])/'output/continuation-facet-deliveries'/token/'delivery.json':
        raise ValueError('Delivered predecessor cannot borrow another claim capsule')
    checked=capsules.verify_current(path,request['delivery_sha256']);cap=review.load_json(path)
    spec=review.load_json(receipts.ordinary(path.parent/'input.json'))
    if (cap['format']!=capsules.CONTEXT_FORMAT or checked['status']!='captured'
            or checked['handoff_context_delivery_established'] is not True
            or checked['task_id']!=owner or checked['claim_id']!=token
            or cap['native_invocation']!=native or spec['bridge_binding']!=binding):
        raise ValueError('Original complete v2 bound delivery required for predecessor contribution view')
    target=Path(binding['receipts']['slots'][owner][active['slot']])
    for slot,name in binding['receipts']['slots'][owner].items():
        if slot!=active['slot'] and (Path(name).exists() or Path(name).is_symlink()):
            raise ValueError('Another owner attempt blocks the internal delivered predecessor')
    if delivery.digest(receipts.ordinary(target))!=cap['result_sha256']:
        raise ValueError('Original delivered owner result changed')
    value=copy.deepcopy(current)
    value['active_owner_ids']=[item for item in value['active_owner_ids'] if item!=owner]
    value.update(purpose='facet_predecessor_check_only',predecessor_owner=owner,
        predecessor_claim_id=token,current_facet_completion_established=False,
        contribution_predecessor_only=True,validated_delivery_sha256=request['delivery_sha256'])
    return value


def build(plan, tasks, authority, current_predecessor, current_sha256,*,predecessor_context=None):
    """Independently re-audit both isolated histories without visiting services.

    Requires a newly commissioned runtime, but does not create it. A report
    may use returned allowed source paths with original read proofs, never
    fabricate fresh proofs. Normal technical validation remains mandatory.
    """
    plans.verify(plan,tasks,authority)
    path=receipts.ordinary(Path(current_predecessor).absolute())
    if (path.resolve()!=path or path.name!='commissioned-run.json'
            or delivery.digest(path)!=current_sha256):
        raise ValueError('Explicit current commissioned descriptor bytes required')
    run=review.load_json(path);binding=run['staged_bridge_binding']
    rb=binding['receipts'];native=rb['delivery'];host=native['native_server']
    old=plan['historical_native_binding'];work=Path(native['work'])
    previous=Path(old['work']);old_namespace=Path(plan['predecessor']).parent;namespace=path.parent
    if (not work.is_absolute() or work.resolve()!=work or work!=namespace/'work' or not host.get('server_id')
            or host['server_id']==old['server_id'] or work.is_relative_to(old_namespace)
            or previous.is_relative_to(work) or namespace.is_relative_to(old_namespace)
            or old_namespace.is_relative_to(namespace)):
        raise ValueError('New attempt requires an independent namespace and native identity')
    for value in [*native['environment'].values(),host['authentication_file']]:
        isolated=Path(value)
        if not isolated.is_absolute() or isolated.resolve()!=isolated or not isolated.is_relative_to(namespace):
            raise ValueError('Current configuration, data and authentication must remain in its own namespace')
    environment=dict(native['environment'])
    environment['CCR_NATIVE_AUTH_FILE']=host['authentication_file']
    manifest=delivery.check(native,environment=environment)
    if (native['tasks_sha256']!=delivery.digest(tasks)
            or binding['authority_sha256']!=delivery.digest(authority)
            or review.load_json(Path(binding['authority']))!=review.load_json(Path(authority))):
        raise ValueError('New attempt changed original manifest or authority bytes')
    plans.destination(plan,tasks,namespace)
    receipts.layout(rb,manifest)
    bound=bridge.occupancy_binding(binding)
    if Path(bound['occupancy'])!=work/'output/stage-occupancy':
        raise ValueError('Current occupancy must remain in the new attempt')
    statepath=receipts.ordinary(Path(bound['occupancy'])/occupancy.STATE)
    before=statepath.read_bytes();state=json.loads(before);occupancy.replay(bound,state)
    paths=sorted((work/'output').rglob('admission.json'))
    if len(paths)>occupancy.event_limit(bound):raise ValueError('Too many admissions; no truncation')
    current=gates.recompute(bound,rb,state,paths)
    selection=receipts.select(rb,manifest)
    if predecessor_context is not None:
        current=predecessor_gate(binding,state,current,selection,predecessor_context)
    result=_compose(plan,manifest,current,selection)
    # Bind the current audit without making its historical entries look local.
    result['continuation'].update(current_commissioned_run=str(path),
        current_commissioned_run_sha256=current_sha256,
        current_server_id=host['server_id'],current_work=str(work))
    if before!=statepath.read_bytes() or delivery.digest(path)!=current_sha256:
        raise ValueError('Current attempt changed during report audit')
    plans.verify(plan,tasks,authority)
    return result
