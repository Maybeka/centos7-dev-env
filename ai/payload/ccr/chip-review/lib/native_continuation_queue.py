"""Recomputed cross-attempt work projections, never dispatch authorization."""
import copy
import json
from pathlib import Path

import chip_review as review
import native_continuation_report as reports
import native_delivery as delivery
import staged_receipt as receipts
from task_dispatch import INDEX_BYTES,result_template
from traceability import matrix_policy
from trace_assignment import work_id


def project(manifest,authority,report,context,*,owner=None,offset=0,limit=20,expect_queue=None):
    """Internal projection; build() authenticates every input independently."""
    if (type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=200
            or owner is not None and offset!=0 or offset>0 and expect_queue is None):
        raise ValueError('Queue needs a nonnegative offset, limit 1..200, and no owner/offset combination')
    owners=[t['id'] for t in manifest['tasks']];tasks={t['id']:t for t in manifest['tasks']}
    validation=report['validation'];ledger=validation['completion'];gate=validation['native_completion_gate']
    rows=ledger['tasks'];statuses={r['task_id']:r for r in rows}
    selected={r['task_id']:r for r in report['selection']['selected']}
    if (not owners or len(owners)!=len(tasks) or len(rows)!=len(statuses) or set(statuses)!=set(owners)
            or validation['manifest_fingerprint']!=manifest['fingerprint']
            or report['selection']['manifest_fingerprint']!=manifest['fingerprint']
            or len(selected)!=len(report['selection']['selected']) or not set(selected)<=set(owners)
            or ledger['invalid_results'] or gate['status']!='verified'):
        raise ValueError('Queue requires the complete original owner scope and independently audited report')
    active=set(gate['active_owner_ids']);failed=set(gate['failed_owner_ids'])
    if not (active|failed|set(gate['allowed_source_results']))<=set(owners) or active&failed:
        raise ValueError('Queue gate contains foreign or inconsistent owners')
    matrix=validation['traceability'];policy=matrix_policy(authority['spec'])
    identities=[(g['kind'],i['id']) for g in authority['lists'] for i in g['items']]
    matrix_rows=matrix['rows'];indexed={(r['kind'],r['id']):r for r in matrix_rows}
    if (matrix['manifest_fingerprint']!=manifest['fingerprint'] or matrix['inventory_fingerprint']!=authority['fingerprint']
            or matrix['policy']!=policy or not identities or len(identities)!=len(set(identities))
            or len(matrix_rows)!=len(indexed) or set(indexed)!=set(identities)):
        raise ValueError('Queue must retain every original authority item and required facet policy')
    required=[];pending=[]
    for kind,identity in identities:
        row=indexed[(kind,identity)];fields=policy['required_facets'][kind]+(['execution'] if policy['require_execution'] else [])
        missing=row['unreviewed_facets']
        if (row['required_facets']!=policy['required_facets'][kind] or len(missing)!=len(set(missing))
                or not set(missing)<=set(fields)):
            raise ValueError('Queue facet scope changed or duplicated')
        for field in fields:
            key=work_id(manifest,authority,kind,identity,field);required.append(key)
            if field in missing:pending.append(key)
            elif not row.get('facets',{}).get(field,{}).get('contributions'):
                raise ValueError('Reviewed facet requires accepted contributions, not a relabelled empty cell')
    classified=[]
    for task in manifest['tasks']:
        identity=task['id'];row=statuses[identity]
        if identity in active:state='await_existing_stage'
        elif identity in failed:state='requires_recovery'
        elif (row['status']=='completed' and row.get('native_completion')=='verified'
                and bool(row.get('result_file')) and identity in gate['allowed_source_results']
                and selected.get(identity,{}).get('receipt_status')=='recorded'
                and gate['allowed_source_results'].get(identity)==row.get('result_file')
                and selected.get(identity,{}).get('result')==row.get('result_file')):state='source_completed'
        elif row['status']=='missing' and identity not in selected and identity not in gate['allowed_source_results']:
            state='pending_source'
        else:state='requires_recovery'
        classified.append({'task_id':identity,'task_fingerprint':task['fingerprint'],
            'state':state,'source_candidate':state=='pending_source','dispatch_authorized':False,
            'file_count':len(task['files']),'declared_status':row['status']})
    token=review.fingerprint({'context':context,'manifest':manifest['fingerprint'],'authority':authority['fingerprint'],
        'selection':report['selection'],'completion':ledger,'gate':gate,'matrix':matrix})
    if expect_queue is not None and expect_queue!=token:
        raise ValueError('Continuation queue changed; restart pagination with its new fingerprint')
    counts={state:sum(r['state']==state for r in classified) for state in (
        'source_completed','pending_source','await_existing_stage','requires_recovery')}
    remaining=[r for r in classified if r['state']!='source_completed']
    common={'original_manifest_fingerprint':manifest['fingerprint'],'inventory_fingerprint':authority['fingerprint'],
        'snapshot_id':manifest['snapshot']['snapshot_id'],'snapshot_root':manifest['snapshot']['root'],
        'queue_fingerprint':token,'current':copy.deepcopy(context),'original_owner_count':len(owners),
        'current_occupancy_fingerprint':gate['state_fingerprint'],
        'original_file_assignments':sum(len(t['files']) for t in manifest['tasks']),
        'source_counts':counts,'authority_item_count':len(identities),'required_facet_work_count':len(required),
        'pending_facet_work_count':len(pending),'pending_facet_work_fingerprint':review.fingerprint(sorted(pending)),
        'model_started':False,'dispatch_authorized':False,'claim_created':False,'live_process_verified':False,
        'full_continuation_implemented':False,'source_completion_is_not_facet_completion':True}
    if owner is not None:
        if owner not in tasks:raise ValueError('Unknown original queue owner')
        row=next(r for r in classified if r['task_id']==owner)
        value={'format':'ccr-continuation-owner-projection/v1',**common,'owner':copy.deepcopy(row)}
        if row['state']=='pending_source':
            value.update(task=copy.deepcopy(tasks[owner]),result_template=result_template(manifest,tasks[owner]))
        else:
            value['policy']='No fresh source assignment: retain completion, await the bound invocation, or use explicit recovery.'
    else:
        if offset>len(remaining):raise ValueError('Offset outside current remaining-owner queue')
        value={'format':'ccr-continuation-queue-index/v1',**common,'offset':offset,'queue_total':len(remaining),
            'owners':copy.deepcopy(remaining[offset:offset+limit]),'next_offset':None,
            'requested_limit':limit,'index_byte_budget':INDEX_BYTES}
        while True:
            size=offset+len(value['owners']);value['next_offset']=size if size<len(remaining) else None
            value['returned_count']=len(value['owners']);value['fingerprint']='0'*64
            if len((json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode())<=INDEX_BYTES:break
            if not value['owners']:raise ValueError('Queue metadata exceeds byte budget; no silent truncation')
            value['owners'].pop()
        if offset<len(remaining) and not value['owners']:raise ValueError('Cannot return a complete queue row')
    value['fingerprint']=review.fingerprint({k:v for k,v in value.items() if k!='fingerprint'})
    return value


def build(current,expected_sha256,**options):
    """Public read-only boundary: never accepts saved validation as authority."""
    path=receipts.ordinary(Path(current).absolute())
    if path.resolve()!=path or path.name!='commissioned-run.json' or delivery.digest(path)!=expected_sha256:
        raise ValueError('Exact current canonical commissioned descriptor required')
    run=review.load_json(path);binding=run['staged_bridge_binding']
    if not any(binding.get(key) is not None for key in ('continuation_report','continuation_source','continuation_facet')):
        raise ValueError('An independently prepared continuation report profile is required')
    state=receipts.ordinary(Path(binding['occupancy'])/'stage-occupancy.json');before=state.read_bytes()
    authority=review.load_json(receipts.ordinary(Path(binding['authority'])))
    report=reports.recompute(binding,authority)
    manifest=review.load_json(Path(binding['receipts']['delivery']['tasks']))
    value=project(manifest,authority,report,{'commissioned_run':str(path),'commissioned_run_sha256':expected_sha256},**options)
    if state.read_bytes()!=before or delivery.digest(path)!=expected_sha256:
        raise ValueError('Current inputs or occupancy changed during queue audit')
    return value
