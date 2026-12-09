"""New-session facet protocol dispatch, never receipt admission or release.

Only freshly prepared, explicitly fixed dispatch profiles are eligible. Old
claim-only descriptors are not migrated. This is cooperative bookkeeping, not
same-UID security, process-inactivity proof or paid-test authorization.
"""
from pathlib import Path
import re

import chip_review as review
import native_continuation_facet_claim as facet
import native_delivery as delivery
import staged_bridge as bridge
import staged_occupancy as occupancy
import staged_receipt as receipts

FORMAT='ccr-continuation-facet-dispatch-evidence/v1'


def _audit(value,active):
    admission=active['context']['admission']
    loop=value.get('historical_loop_decision',{}) if isinstance(value,dict) else {}
    if (not isinstance(value,dict) or value.get('format')!='ccr-continuation-facet-dispatch-preconditions/v1'
            or value.get('fingerprint')!=review.fingerprint({k:v for k,v in value.items() if k!='fingerprint'})
            or value.get('task_id')!=active['task_id'] or value.get('slot')!=active['slot']
            or value.get('claim_id')!=active['claim_id']
            or value.get('admission_fingerprint')!=admission['fingerprint']
            or value.get('assigned_pending_work_ids')!=admission['assigned_pending_work_ids']
            or value.get('historical_native_session_collection_complete') is not True
            or value.get('historical_loop_progress_check_complete') is not True
            or value.get('predecessor_only') is not True or value.get('report_publishable') is not False
            or value.get('requested_session') is not None or value.get('new_native_session_required') is not True
            or value.get('fresh_whole_owner_read_required') is not True
            or any(value.get(key) is not False for key in ('dispatch_authorized','model_started',
                'full_continuation_implemented','technical_accepted'))
            or not isinstance(loop,dict) or loop.get('status')!='ready'
            or loop.get('task_id')!=active['task_id']
            or loop.get('assigned_pending_work_ids')!=admission['assigned_pending_work_ids']
            or loop.get('blocked_repeat_work_ids')!=[] or loop.get('requires_explicit_replan') is not False
            or loop.get('historical_loop_progress_check_complete') is not True
            or loop.get('dispatch_authorized') is not False
            or loop.get('fingerprint')!=review.fingerprint({k:v for k,v in loop.items() if k!='fingerprint'})):
        raise ValueError('Fresh complete ready new-session facet preconditions required')
    forbidden=value.get('forbidden_historical_session_ids');own=value.get('owner_historical_session_ids')
    if (not isinstance(forbidden,list) or not isinstance(own,list)
            or any(not isinstance(sid,str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',sid) for sid in forbidden+own)
            or forbidden!=sorted(set(forbidden)) or own!=sorted(set(own)) or not set(own)<=set(forbidden)
            or admission['historical_result']['historical_session_id'] not in own):
        raise ValueError('Complete original historical native child exclusion set required')
    return forbidden


def _protected(binding,active):
    current,digest=facet.descriptor(binding);context=active['context'];admission=context['admission']
    if (admission.get('format')!=facet.DISPATCH_FORMAT or admission.get('claim_only') is not False
            or admission.get('commissioned_run')!=str(current) or admission.get('commissioned_run_sha256')!=digest
            or delivery.digest(receipts.ordinary(context['plan_path']))!=context['plan_sha256']
            or delivery.digest(receipts.ordinary(context['handoff_path']))!=context['handoff_sha256']):
        raise ValueError('Original commissioned dispatch claim or protected inputs changed')


def authorize(original,parent,agent,invocation,*,requested_session,primary_agent='build'):
    if not facet.dispatch_enabled(original):raise ValueError('Old claim-only profile cannot authorize dispatch')
    facet.descriptor(original);binding=bridge.occupancy_binding(original)
    work=Path(original['receipts']['delivery']['work'])
    if (requested_session is not None or not isinstance(agent,str) or not re.fullmatch(r'ccr-task-[0-9]+',agent)
            or not isinstance(parent,dict) or parent.get('parentID') is not None
            or parent.get('agent')!=primary_agent or parent.get('location',{}).get('directory')!=str(work)
            or not isinstance(parent.get('id'),str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',parent['id'])
            or not isinstance(invocation,str) or not re.fullmatch(r'[^/\s]+/[^/\s]+',invocation)):
        raise ValueError('Actual original primary and new-session facet invocation required')
    owner=agent[4:];state=occupancy.transaction(binding,'status')['state']
    replay=occupancy.replay(binding,state);active=replay['active'].get(owner)
    if (active is None or active['slot']!='followup-01' or owner in replay['failed']
            or active['claim_id'] in replay['dispatch_authorizations'] or active['claim_id'] in replay['native_invocations']):
        raise ValueError('One unbound and unauthorized original first-facet claim required')
    # Slow full snapshot, lineage, authority, assignment and no-progress checks
    # finish outside the short occupancy lock. No saved caller audit is used.
    fresh=facet.audit_claim(original,owner,active['claim_id']);forbidden=_audit(fresh,active)
    contract=None
    if facet.context_enabled(original):
        from native_continuation_facet_input import contract_info
        contract=contract_info(original,active)
        if fresh.get('dispatch_input_contract')!=contract:raise ValueError('Fresh audit lost the frozen dispatch contract')
    event={'action':'authorize-dispatch','task_id':owner,'slot':active['slot'],'claim_id':active['claim_id'],
        'parent_id':parent['id'],'invocation':invocation,
        'continuation_admission_fingerprint':active['context']['admission']['fingerprint'],
        'facet_precondition_fingerprint':fresh['fingerprint'],'forbidden_historical_session_ids':forbidden}
    def guarded(_binding,_action,latest,*_args):
        now=occupancy.replay(binding,latest)
        if (now['active'].get(owner)!=active or owner in now['failed']
                or active['claim_id'] in now['dispatch_authorizations'] or active['claim_id'] in now['native_invocations']):
            raise ValueError('Original facet claim changed during dispatch audit')
        _protected(original,active)
        if contract is not None and contract_info(original,active)!=contract:
            raise ValueError('Frozen dispatch contract changed during authorization audit')
        updated=occupancy.append(binding,latest,event)
        root=work/'output/facet-dispatch-preconditions'
        if not root.exists():root.mkdir(mode=0o700)
        receipts.directory(root);destination=root/active['claim_id'];destination.mkdir(mode=0o700)
        evidence={'format':FORMAT,'native_authorization':event,'bridge_fingerprint':binding['bridge_fingerprint'],
            'preconditions':fresh,'original_claim':active,'model_started':False,'technical_accepted':False,
            'receipt_admission_enabled':False}
        evidence['fingerprint']=review.fingerprint(evidence)
        delivery.publish(destination/'authorization-input.json',evidence)
        return updated
    occupancy.transaction(binding,'transition',guard=guarded)
    return {'dispatch_authorized':True,'task_id':owner,'slot':active['slot'],'claim_id':active['claim_id'],
        'requested_session':None,'new_native_session_required':True,'model_started':False,
        'technical_accepted':False,'whole_staged_loop_accepted':False,'receipt_admission_enabled':False}


def verify_binding(original,active,authorization,child_id):
    """After-hook consumes only its original saved audit plus ledger event."""
    if not facet.dispatch_enabled(original):raise ValueError('Old claim-only profile cannot bind a child')
    _protected(original,active);binding=bridge.occupancy_binding(original)
    work=Path(original['receipts']['delivery']['work'])
    root=receipts.directory(work/'output/facet-dispatch-preconditions')
    directory=receipts.directory(root/active['claim_id'])
    value=review.load_json(receipts.ordinary(directory/'authorization-input.json'))
    if (not isinstance(value,dict) or value.get('format')!=FORMAT
            or value.get('fingerprint')!=review.fingerprint({k:v for k,v in value.items() if k!='fingerprint'})
            or value.get('bridge_fingerprint')!=binding['bridge_fingerprint']
            or value.get('native_authorization')!=authorization or value.get('original_claim')!=active
            or value.get('model_started') is not False or value.get('technical_accepted') is not False
            or value.get('receipt_admission_enabled') is not False):
        raise ValueError('Original facet dispatch evidence differs from the native authorization')
    forbidden=_audit(value['preconditions'],active)
    if facet.context_enabled(original):
        from native_continuation_facet_input import contract_info
        if value['preconditions'].get('dispatch_input_contract')!=contract_info(original,active):
            raise ValueError('Original authorized frozen dispatch contract changed')
    if (authorization.get('facet_precondition_fingerprint')!=value['preconditions']['fingerprint']
            or authorization.get('forbidden_historical_session_ids')!=forbidden
            or not isinstance(child_id,str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',child_id)
            or child_id in forbidden):
        raise ValueError('Actual facet child must be new and match its original precondition evidence')
