"""Re-audit admitted facet batches along the explicit continuation lineage.

No global run search, native service contact, model call or dispatch authority.
Empty histories are complete only after all linked admission ledgers verify.
"""
from pathlib import Path
import re

import chip_review as review
import native_continuation_history as ancestry
import native_continuation_plan as plans
import native_continuation_report as reports
import native_delivery as delivery
import native_report_gate as gates
import review_snapshot
import staged_bridge as bridge
import staged_occupancy as occupancy
import staged_receipt as receipts

FORMAT='ccr-continuation-facet-history-audit/v1'


def audit(binding,current,expected_sha256):
    current=receipts.ordinary(Path(current).absolute())
    if (current.name!='commissioned-run.json' or current.resolve()!=current
            or delivery.digest(current)!=expected_sha256
            or review.load_json(current)['staged_bridge_binding']!=binding):
        raise ValueError('Original current facet lineage descriptor required')
    profile=reports.context(binding);copied=receipts.ordinary(Path(profile['plan']))
    if delivery.digest(copied)!=profile['plan_sha256']:raise ValueError('Original copied lineage plan changed')
    root_plan=review.load_json(copied);native=binding['receipts']['delivery']
    manifest=review.load_json(receipts.ordinary(Path(native['tasks'])))
    pins=root_plan['retained_files_sha256'];observed={};contexts=[];runs=[];seen=set();admissions=set()
    native_sessions=[];session_owners={}
    def retain(path):
        path=receipts.ordinary(Path(path));digest=delivery.digest(path)
        if str(path) in observed and observed[str(path)]!=digest:raise ValueError('Lineage input changed during audit')
        observed[str(path)]=digest
        return path
    def check_plan():plans.verify(root_plan,root_plan['original_inputs']['tasks'],root_plan['original_inputs']['authority'])
    with review_snapshot.readonly_decision_scope(manifest['snapshot']),ancestry.audit_scope():
        check_plan();path=current;expected=expected_sha256
        # At most MAX_DEPTH retained predecessors plus the current run.
        for depth in range(ancestry.MAX_DEPTH+1):
            path=retain(path)
            if str(path) in seen or delivery.digest(path)!=expected:
                raise ValueError('Cyclic or changed historical descriptor; no partial loop audit')
            seen.add(str(path));node=review.load_json(path)['staged_bridge_binding'];nb=node['receipts']['delivery']
            if depth and pins.get(str(path))!=expected:raise ValueError('Ancestor descriptor is not pinned by the original plan')
            env={**nb['environment'],'CCR_NATIVE_AUTH_FILE':nb['native_server']['authentication_file']}
            if (delivery.check(nb,environment=env)!=manifest or nb['tasks_sha256']!=native['tasks_sha256']
                    or node['authority_sha256']!=binding['authority_sha256']
                    or delivery.digest(retain(node['authority']))!=binding['authority_sha256']):
                raise ValueError('Historical facet scope/authority changed')
            rb=node['receipts'];receipts.layout(rb,manifest);bound=bridge.occupancy_binding(node)
            statepath=retain(Path(bound['occupancy'])/occupancy.STATE);state=review.load_json(statepath)
            replay=occupancy.replay(bound,state);root=Path(nb['work'])/'output'
            # A bound native child is historical even if its writer failed or
            # no receipt/admission followed. Do not derive freshness from the
            # successful-facet subset, or from the selected owner's old SID.
            for claim_id,event in replay['native_invocations'].items():
                owner=event.get('task_id');child=event.get('child_id');parent=event.get('parent_id')
                if (owner not in root_plan['scope']['original_owner_ids']
                        or event.get('claim_id')!=claim_id or event.get('slot') not in occupancy.SLOTS
                        or any(not isinstance(sid,str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',sid)
                               for sid in (child,parent)) or child==parent):
                    raise ValueError('Historical native binding lacks its exact original owner/session')
                if child in session_owners and session_owners[child]!=owner:
                    raise ValueError('Historical native child is shared by different original owners')
                session_owners[child]=owner
                native_sessions.append({'task_id':owner,'slot':event['slot'],'claim_id':claim_id,
                    'child_id':child,'parent_id':parent,'invocation':event['invocation'],
                    'commissioned_run':str(path),'commissioned_run_sha256':expected,
                    'state_fingerprint':state['fingerprint']})
            paths=sorted(root.rglob('admission.json'))
            if len(paths)>occupancy.event_limit(bound):raise ValueError('Too many historical admissions; no truncation')
            checked=gates.recompute(bound,rb,state,paths)
            if checked['status']!='verified':raise ValueError('Every linked native outcome audit must verify')
            rows=receipts.inventory(rb,manifest)
            facet_events={event['admission_fingerprint']:event for event in replay['native_admissions'].values()
                          if event['slot'].startswith('followup-')}
            proofs=[proof for proof in checked['audit']['verified']
                    if proof.get('format')=='ccr-native-facet-success-verification/v1']
            if len(proofs)!=len(facet_events) or {p['admission_fingerprint'] for p in proofs}!=set(facet_events):
                raise ValueError('Every historical facet success needs its independently verified work context')
            for proof in proofs:
                fingerprint=proof['admission_fingerprint'];event=facet_events[fingerprint]
                matches=[row for row in rows if row['task_id']==event['task_id'] and row['slot']==event['slot']
                         and row['fingerprint']==event['receipt_fingerprint']]
                if (fingerprint in admissions or len(matches)!=1 or proof.get('retained_content_verified') is not True
                        or proof['task_id']!=event['task_id'] or proof['slot']!=event['slot']
                        or proof['receipt_fingerprint']!=event['receipt_fingerprint']):
                    raise ValueError('Missing, duplicate or mismatched historical facet proof')
                row=matches[0]
                if row['status']!='recorded' or row.get('completion_status')!='completed':
                    raise ValueError('Historical facet proof must match its completed receipt')
                admissions.add(fingerprint);retain(row['snapshot_path']);retain(row['delivery']['proof'])
                contexts.append({'task_id':event['task_id'],'slot':event['slot'],
                    'admission_fingerprint':fingerprint,'receipt_fingerprint':event['receipt_fingerprint'],
                    'assigned_pending_work_ids':list(proof['assigned_pending_work_ids']),
                    'commissioned_run':str(path),'commissioned_run_sha256':expected,
                    'historical_session_id':row['session_id'],'result':row['snapshot_path'],
                    'result_sha256':row['result_sha256'],'retained_content_verified':True})
            for admission in paths:retain(admission)
            if gates.recompute(bound,rb,state,paths)!=checked or sorted(root.rglob('admission.json'))!=paths:
                raise ValueError('Historical admission inputs changed during work-context collection')
            runs.append({'commissioned_run':str(path),'sha256':expected,'state_fingerprint':state['fingerprint'],
                'verified_facet_count':len(proofs)})
            if not any(node.get(key) is not None for key in ('continuation_report','continuation_source','continuation_facet')):
                break
            context=reports.context(node);link=retain(context['plan'])
            if (link!=Path(nb['work'])/'input/continuation-plan.json' or delivery.digest(link)!=context['plan_sha256']
                    or depth and pins.get(str(link))!=context['plan_sha256']):
                raise ValueError('Original pinned ancestral plan required')
            previous=review.load_json(link);path=Path(previous['predecessor']);expected=previous['predecessor_sha256']
        else:raise ValueError('Historical loop audit exceeds lineage depth; no partial result')
        check_plan()
        for name,expected in observed.items():
            if delivery.digest(receipts.ordinary(Path(name)))!=expected:raise ValueError('Retained historical input drift')
        env={**native['environment'],'CCR_NATIVE_AUTH_FILE':native['native_server']['authentication_file']}
        delivery.check(native,environment=env)
    value={'format':FORMAT,'manifest_fingerprint':manifest['fingerprint'],
        'inventory_fingerprint':root_plan['inventory_fingerprint'],'plan_fingerprint':root_plan['fingerprint'],
        'original_owner_ids':list(root_plan['scope']['original_owner_ids']),
        'required_work_ids':sorted(root_plan['scope']['inheritable_reviewed_work_ids']+root_plan['scope']['pending_work_ids']),
        'required_work_count':root_plan['scope']['required_work_count'],'runs':runs,'contexts':contexts,
        'historical_native_bindings':native_sessions,
        'forbidden_historical_session_ids':sorted(session_owners),
        'historical_child_ids_by_owner':{owner:sorted(sid for sid,who in session_owners.items() if who==owner)
            for owner in root_plan['scope']['original_owner_ids']},
        'historical_native_session_collection_complete':True,
        'retained_history_complete':True,'dispatch_authorized':False,'model_started':False,
        'technical_accepted':False,'full_continuation_implemented':False}
    value['fingerprint']=review.fingerprint(value)
    return value


def decide(history,owner,assigned,pending):
    """Same-owner batch no-progress semantics, recomputed from accepted matrix.

    One batch has progress when at least one of its originally assigned work
    IDs is no longer pending. Prose, counters, new SIDs and planning reasons
    do not constitute progress. A blocked subset requires explicit replanning.
    """
    if (history.get('format')!=FORMAT or history.get('retained_history_complete') is not True
            or history.get('fingerprint')!=review.fingerprint({k:v for k,v in history.items() if k!='fingerprint'})):
        raise ValueError('Complete independently audited facet history required')
    known=history['required_work_ids']
    if (len(known)!=len(set(known)) or len(known)!=history['required_work_count']
            or owner not in history['original_owner_ids'] or not assigned or len(assigned)!=len(set(assigned))
            or len(pending)!=len(set(pending)) or not set(assigned)<=set(pending)<=set(known)):
        raise ValueError('Exact original owner/work scope and unique pending assignments required')
    stalled=set();seen=set();count=0
    for context in history['contexts']:
        work=context['assigned_pending_work_ids'];fingerprint=context['admission_fingerprint']
        if (fingerprint in seen or not work or len(work)!=len(set(work)) or not set(work)<=set(known)
                or context['task_id'] not in history['original_owner_ids']
                or context.get('retained_content_verified') is not True):
            raise ValueError('Historical context is duplicated, missing or outside the original work scope')
        seen.add(fingerprint)
        if context['task_id']!=owner:continue
        count+=1
        if not set(work)-set(pending):stalled.update(work)
    blocked=[identity for identity in assigned if identity in stalled]
    value={'format':'ccr-cross-attempt-facet-loop-decision/v1','task_id':owner,
        'status':'ready' if not blocked else 'needs_direction' if len(blocked)==len(assigned) else 'requires_replan',
        'history_fingerprint':history['fingerprint'],'audited_run_count':len(history['runs']),
        'historical_owner_facet_count':count,'assigned_pending_work_ids':list(assigned),
        'blocked_repeat_work_ids':blocked,'remaining_assigned_pending_work_ids':[i for i in assigned if i not in stalled],
        'requires_explicit_replan':bool(blocked),'global_pending_work_count':len(pending),
        'reason':'未发现已准入历史空批次对本次分工的阻断。' if not blocked else
            '原接续链中同 owner 的已准入批次没有新增矩阵贡献；需要补证、明确方向或重分工，不能仅换会话继续。',
        'historical_loop_progress_check_complete':True,'dispatch_authorized':False,'model_started':False,
        'facet_work_completion_established':False,'full_continuation_implemented':False}
    value['fingerprint']=review.fingerprint(value)
    return value
