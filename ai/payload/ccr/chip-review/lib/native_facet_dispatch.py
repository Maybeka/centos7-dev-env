"""Reserve one native facet resume after fresh full predecessor admission.

No model spawn, receipt sealing or release. Failed checks retain occupancy and
any raw API observations. This cooperative gate is not same-UID authentication.
"""
from pathlib import Path
import re

import native_corrected_dispatch as observation
import native_delivery as delivery
import native_report_gate as report_gate
import review_snapshot
import staged_admission as admission
import staged_bridge as bridge
import staged_occupancy as occupancy
import staged_receipt as receipts


def authorize(binding,original,parent,agent,invocation,*,requested_session,primary_agent='build'):
    if bridge.occupancy_binding(original)!=binding:
        raise ValueError('Facet dispatch requires complete original bridge')
    work=Path(binding['occupancy']).parent.parent
    if (binding.get('dispatch_gate_required') is not True or not isinstance(agent,str)
        or not re.fullmatch(r'ccr-task-[0-9]+',agent) or not isinstance(parent,dict)
        or parent.get('parentID') is not None or parent.get('agent')!=primary_agent
        or parent.get('location',{}).get('directory')!=str(work)
        or not isinstance(requested_session,str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',requested_session)
        or not isinstance(invocation,str) or not re.fullmatch(r'[^/\s]+/[^/\s]+',invocation)):
        raise ValueError('Original facet native caller/actual session required')
    manifest,authority,_reports=bridge.check(original)
    owner=agent[4:];results=[]
    def guard(_binding,_action,state,*_args):
        replay=occupancy.replay(binding,state);active=replay['active'].get(owner)
        if (active is None or not active['slot'].startswith('followup-')
            or active['claim_id'] in replay['dispatch_authorizations']):
            raise ValueError('One unreserved original facet claim required')
        context=active.get('context',{});expected=context.get('admission',{})
        prior=[item for item in replay['native_invocations'].values() if item['task_id']==owner]
        if (expected.get('session_id')!=requested_session or not prior
            or any(item['parent_id']!=parent.get('id') or item['child_id']!=requested_session for item in prior)):
            raise ValueError('Facet dispatch changed original primary/child session')
        path,plan,digest=bridge.fixed_plan(original,context.get('plan_path'))
        if digest!=context.get('plan_sha256'):
            raise ValueError('Original claimed facet plan changed')
        root=work/'output/facet-dispatch-preconditions'
        if not root.exists():root.mkdir(mode=0o700)
        receipts.directory(root);destination=root/active['claim_id'];destination.mkdir(mode=0o700)
        with review_snapshot.verification_scope(manifest['snapshot']):
            delivery.check(original['receipts']['delivery'])
            if delivery.digest(receipts.ordinary(original['authority']))!=original['authority_sha256']:
                raise ValueError('Original facet authority changed')
            gate=report_gate.facet_context(original,state,owner,active['slot'],active['claim_id'])
            fresh=admission.facet(original['receipts'],authority,plan,owner,active['slot'],requested_session,
                bridge.evidence_documents(original),native_gate=gate)
            if fresh!=expected:
                raise ValueError('Original facet admission changed before dispatch')
            child,live=observation._observe(original['receipts'],requested_session,destination)
            if (not isinstance(child,dict) or child.get('id')!=requested_session
                or child.get('parentID')!=parent['id'] or child.get('agent')!=agent
                or child.get('location',{}).get('directory')!=str(work)
                or not isinstance(live,dict) or requested_session in live):
                raise ValueError('Original facet native child differs or is still active')
            delivery.check(original['receipts']['delivery'])
            if (delivery.digest(receipts.ordinary(path))!=digest or
                delivery.digest(receipts.ordinary(original['authority']))!=original['authority_sha256']):
                raise ValueError('Facet plan/authority changed during native observation')
            gate=report_gate.facet_context(original,state,owner,active['slot'],active['claim_id'])
            if admission.facet(original['receipts'],authority,plan,owner,active['slot'],requested_session,
                bridge.evidence_documents(original),native_gate=gate)!=expected:
                raise ValueError('Facet prerequisites changed during native observation')
        # Commit only after the final whole-snapshot check exits successfully.
        event={'action':'authorize-dispatch','task_id':owner,'slot':active['slot'],'claim_id':active['claim_id'],
            'parent_id':parent['id'],'invocation':invocation}
        updated=occupancy.append(binding,state,event)
        delivery.publish(destination/'authorization-input.json',{'format':'ccr-native-facet-dispatch-evidence/v1',
            'native_authorization':event,'bridge_fingerprint':binding['bridge_fingerprint'],
            'plan_path':str(path),'plan_sha256':digest,'admission':fresh,'actual_child':child,
            'inactive_observed':True,'model_started':False,'technical_accepted':False})
        results.append({'dispatch_authorized':True,'task_id':owner,'slot':active['slot'],'claim_id':active['claim_id'],
            'requested_session':requested_session,'model_started':False,'technical_accepted':False,
            'whole_staged_loop_accepted':False})
        return updated
    occupancy.transaction(binding,'transition',guard=guard)
    return results[0]
