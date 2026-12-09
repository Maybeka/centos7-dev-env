"""Read-only cross-run facet handoff, not a claim or dispatch permission.

Historical content is provenance only. A later execution integration must bind
a new native child, fresh whole-owner delivery and cumulative result admission;
this module deliberately cannot replace the existing same-session facet gate.
"""
import copy
import hashlib
import json
from pathlib import Path

import chip_review as review
import native_continuation_queue as queue
import native_continuation_report as reports
import native_delivery as delivery
import review_snapshot
import staged_receipt as receipts
from task_dispatch import result_template
from trace_assignment import verify_plan, work_id

FORMAT='ccr-continuation-facet-handoff/v1'
CONTENT=('findings','forward_risks','assumptions','questions','traceability_observations','stage_changes')


def project(manifest,authority,report,context,plan,owner,previous):
    """Pure projection after independent audit; never treats a draft as review."""
    projected=queue.project(manifest,authority,report,context,owner=owner)
    if projected['owner']['state']!='source_completed':
        raise ValueError('Facet handoff requires an independently completed, inactive owner')
    if report['selection'].get('source_origins',{}).get(owner)!='historical':
        raise ValueError('Only inherited owners need a new-session handoff; current owners retain the same-session gate')
    selected=next(row for row in report['selection']['selected'] if row['task_id']==owner)
    lineage=report['validation']['native_completion_gate'].get('continuation',{})
    historical=[row for row in lineage.get('historical_source_results',[]) if row['task_id']==owner]
    if len(historical)!=1 or any(selected.get(key)!=historical[0].get(key) for key in (
            'slot','result','result_sha256','receipt_fingerprint')):
        raise ValueError('One exact inherited original receipt required')
    proof=selected['delivery'];origin=historical[0]
    if (proof['session_id']!=origin['historical_session_id'] or proof['proof']!=origin['read_proof']
            or proof['proof_sha256']!=origin['read_proof_sha256']):
        raise ValueError('Historical session/proof provenance changed')
    task=next(row for row in manifest['tasks'] if row['id']==owner)
    if any(previous.get(k)!=v for k,v in {'format':'chip-review-task-result/v2',
            'manifest_fingerprint':manifest['fingerprint'],'task_id':owner,
            'task_fingerprint':task['fingerprint'],'status':'completed'}.items()):
        raise ValueError('Original selected completed envelope required')
    verified=verify_plan(manifest,authority,plan,review.validate_findings)
    matrix=report['validation']['traceability']
    pending={work_id(manifest,authority,row['kind'],row['id'],facet)
             for row in matrix['rows'] for facet in row['unreviewed_facets']}
    assigned=[row for row in verified['assignments'] if row['task_id']==owner and row['work_id'] in pending]
    if not assigned:raise ValueError('No explicitly assigned pending facet work for this original owner')
    items={(group['kind'],item['id']):item for group in authority['lists'] for item in group['items']}
    seen=set();full_items=[]
    for row in assigned:
        identity=(row['item_kind'],row['item_id'])
        if identity not in seen:
            full_items.append({'kind':identity[0],'item':copy.deepcopy(items[identity])});seen.add(identity)
    draft=result_template(manifest,task)
    for category in CONTENT:
        value=previous.get(category,[])
        if not isinstance(value,list) or any(not isinstance(row,dict) for row in value):
            raise ValueError('Historical cumulative content must remain structured and complete')
        draft[category]=copy.deepcopy(value)
    draft['reason']='尚未在新会话完成方面审查；历史内容只是待保留原文，不是本轮成功或读取证明。'
    common={key:copy.deepcopy(projected[key]) for key in (
        'original_manifest_fingerprint','inventory_fingerprint','snapshot_id','snapshot_root',
        'queue_fingerprint','current','current_occupancy_fingerprint','original_owner_count',
        'original_file_assignments','authority_item_count','required_facet_work_count','pending_facet_work_count')}
    value={'format':FORMAT,**common,'task':copy.deepcopy(task),'background':manifest.get('background',''),
        'review_brief':copy.deepcopy(manifest.get('review_brief')),'assignment_plan_fingerprint':verified['fingerprint'],
        'assigned_pending_work':copy.deepcopy(assigned),'assigned_pending_work_count':len(assigned),
        'global_unassigned_pending_work_count':len(pending-{r['work_id'] for r in verified['assignments']}),
        'authority_items':full_items,'historical_result':copy.deepcopy(origin),
        'previous_result':copy.deepcopy(previous),'result_template':draft,
        'requested_session':None,'new_native_session_required':True,'fresh_whole_owner_read_required':True,
        'historical_read_proof_is_fresh':False,'requires_dispatch_time_reaudit':True,
        'requires_historical_loop_progress_check':True,'execution_supported':False,
        'claim_created':False,'dispatch_authorized':False,'model_started':False,
        'technical_association_accepted':False,'full_continuation_implemented':False,
        'policy':'只读交接，不是阶段准入。保留历史全部观察；修改或撤回需显式逐项说明。'
            '新会话必须重新完整读取原 owner 文件，历史 SID/证明不可冒充本轮；'
            '未接入新会话 claim/dispatch/receipt 门禁前不得据此启动方面子任务。'}
    value['fingerprint']=review.fingerprint(value)
    return value


def build(current,expected_sha256,assignment,assignment_sha256,owner,*,claim_id=None):
    path=receipts.ordinary(Path(current).absolute());assignment=receipts.ordinary(Path(assignment).absolute())
    if (path.resolve()!=path or path.name!='commissioned-run.json' or delivery.digest(path)!=expected_sha256
            or assignment.resolve()!=assignment or delivery.digest(assignment)!=assignment_sha256):
        raise ValueError('Exact canonical commissioned descriptor and assignment bytes required')
    run=review.load_json(path);binding=run['staged_bridge_binding'];reports.context(binding)
    state=receipts.ordinary(Path(binding['occupancy'])/'stage-occupancy.json');before=state.read_bytes()
    native=binding['receipts']['delivery'];tasks=receipts.ordinary(Path(native['tasks']))
    if delivery.digest(tasks)!=native['tasks_sha256']:raise ValueError('Original task bytes required')
    manifest=review.load_json(tasks);authority=review.load_json(receipts.ordinary(Path(binding['authority'])))
    with review_snapshot.readonly_decision_scope(manifest['snapshot']):
        options={} if claim_id is None else {'predecessor_context':{
            'task_id':owner,'slot':'followup-01','claim_id':claim_id}}
        report=reports.recompute(binding,authority,**options)
        if claim_id is not None and (report.get('report_publishable') is not False or report.get('html') is not None
                or report['validation']['native_completion_gate'].get('purpose')!='facet_predecessor_check_only'):
            raise ValueError('Internal predecessor handoff must not use a publishable final report')
        selected=[row for row in report['selection']['selected'] if row['task_id']==owner]
        if len(selected)!=1:raise ValueError('One independently selected owner result required')
        previous_path=receipts.ordinary(Path(selected[0]['result']))
        raw=receipts.bounded_result(previous_path)
        if hashlib.sha256(raw).hexdigest()!=selected[0]['result_sha256']:
            raise ValueError('Selected historical result bytes changed')
        previous=json.loads(raw)
        value=project(manifest,authority,report,{'commissioned_run':str(path),
            'commissioned_run_sha256':expected_sha256},review.load_json(assignment),owner,previous)
        if claim_id is not None:
            value.update(predecessor_only=True,predecessor_claim_id=claim_id,report_publishable=False)
            value['pending_work_ids']=sorted(work_id(manifest,authority,row['kind'],row['id'],facet)
                for row in report['validation']['traceability']['rows'] for facet in row['unreviewed_facets'])
            if len(value['pending_work_ids'])!=value['pending_facet_work_count']:
                raise ValueError('Full pending facet scope changed during predecessor handoff')
            value['fingerprint']=review.fingerprint({k:v for k,v in value.items() if k!='fingerprint'})
    # Recheck paths as well as bytes AFTER snapshot exit verification. An
    # identical-content symlink/hardlink replacement is not a safe input.
    if (receipts.ordinary(state).read_bytes()!=before or delivery.digest(receipts.ordinary(path))!=expected_sha256
            or delivery.digest(receipts.ordinary(assignment))!=assignment_sha256
            or delivery.digest(receipts.ordinary(previous_path))!=selected[0]['result_sha256']
            or delivery.digest(receipts.ordinary(tasks))!=native['tasks_sha256']
            or delivery.digest(receipts.ordinary(Path(binding['authority'])))!=binding['authority_sha256']):
        raise ValueError('Facet handoff inputs or occupancy changed during audit')
    return value
