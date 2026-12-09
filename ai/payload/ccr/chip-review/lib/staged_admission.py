"""Candidate deterministic facet admission, not a native dispatch operation.

Recompute from the original manifest, full authority and exact receipt snapshots.
No guessed session, fallback result, model request or semantic approval.
"""
from pathlib import Path
import json
import re

import chip_review as review
import native_delivery as delivery
import staged_receipt as receipts
from trace_assignment import verify_plan, work_id


class FacetNoProgress(ValueError):
    """Retain unfinished work, ask for direction rather than repeat empty review."""
    def __init__(self,owner,work_ids,pending_count,previous_receipt):
        super().__init__('同一方面没有新增已接受证据；请调整分工或补充信息，不自动重复空审查。')
        self.response={'format':'chip-review-facet-loop-decision/v1','status':'needs_direction',
            'task_id':owner,'reason':str(self),'blocked_repeat_work_ids':sorted(work_ids),
            'global_pending_work_count':pending_count,'previous_receipt_fingerprint':previous_receipt,
            'model_started':False,'completion_declared':False,'technical_accepted':False}


def structural_errors(manifest,owner,raw):
    """Classify only observable syntax/envelope errors, never read/tool failure."""
    try:
        document=json.loads(raw)
    except (ValueError,UnicodeDecodeError):
        return [{'code':'json_syntax','field':'$','reason':'原信封不是可解析的 JSON；仅允许一次语法修正。'}]
    if not isinstance(document,dict):
        return [{'code':'object_required','field':'$','reason':'任务信封必须是对象。'}]
    if document.get('status') in ('failed','skipped'):
        raise ValueError('Declared technical failure/skipped is not structural correction work')
    task=next(task for task in manifest['tasks'] if task['id']==owner)
    errors=[]
    expected={'format':'chip-review-task-result/v2','task_id':owner,
              'manifest_fingerprint':manifest['fingerprint'],'task_fingerprint':task['fingerprint']}
    for field,value in expected.items():
        if document.get(field)!=value:
            errors.append({'code':'envelope_binding','field':field,'reason':'信封字段不匹配原固定任务。'})
    if not isinstance(document.get('reviewer'),str) or not document['reviewer'].strip():
        errors.append({'code':'reviewer_required','field':'reviewer','reason':'缺少非空审查身份声明。'})
    if document.get('status')!='completed':
        errors.append({'code':'status_shape','field':'status','reason':'状态不是允许的 completed 声明；不代表审查实际完成。'})
    for category in ('findings','forward_risks','assumptions','questions','traceability_observations','stage_changes'):
        value=document.get(category,[] if category!='findings' else None)
        if not isinstance(value,list) or any(not isinstance(item,dict) for item in value):
            errors.append({'code':'object_array','field':category,'reason':'观察/修订字段必须是对象数组。'})
    coverage=document.get('file_coverage')
    expected_paths={path.split(' -> ')[-1] for path in task['files']}
    if not isinstance(coverage,dict) or set(coverage)!=expected_paths:
        errors.append({'code':'coverage_shape','field':'file_coverage','reason':'覆盖声明必须包含原任务全部且仅全部文件。'})
    else:
        for path,item in coverage.items():
            if isinstance(item,dict) and item.get('status')=='incomplete':
                raise ValueError('Incomplete source review is not structural correction work')
            if (not isinstance(item,dict) or item.get('status')!='complete' or
                item.get('source_sha256')!=task['target_sha256'].get(path)):
                errors.append({'code':'coverage_entry','field':'file_coverage.'+path,'reason':'覆盖字段形状/原文件哈希不匹配。'})
    if isinstance(document.get('findings'),list):
        for index,item in enumerate(document['findings']):
            if isinstance(item,dict) and (not isinstance(item.get('path'),str) or item.get('path') not in expected_paths or item.get('task_id',owner)!=owner):
                errors.append({'code':'finding_binding','field':f'findings[{index}]','reason':'候选位置或任务身份越过原 owner 边界。'})
            if isinstance(item,dict) and (type(item.get('line')) is not int or item['line']<1):
                errors.append({'code':'finding_line_shape','field':f'findings[{index}].line','reason':'候选行号必须是正整数。'})
    return errors


def correction(binding,owner,session,*,environment=None):
    if owner not in binding['slots'] or not isinstance(session,str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',session):
        raise ValueError('Correction needs original owner and actual session')
    manifest=delivery.check(binding['delivery'],environment=environment)
    rows=receipts.inventory(binding,manifest)
    own=[row for row in rows if row['task_id']==owner]
    selected=next((row for row in receipts.select(binding,manifest)['selected'] if row['task_id']==owner),None)
    if (not own or selected is None or selected['slot']=='corrected' or
        any(row['slot']=='corrected' or row['session_id']!=session for row in own)):
        raise ValueError('Only one correction of the same original owner session is allowed')
    latest=next(row for row in own if row['slot']==selected['slot'])
    capture=latest.get('delivery')
    if capture is not None and (capture.get('status')!='delivered' or not capture.get('whole_task_delivered')):
        raise ValueError('Native capture/read failure cannot authorize structural correction')
    raw=receipts.bounded_result(latest['snapshot_path'])
    errors=structural_errors(manifest,owner,raw)
    if not errors:
        raise ValueError('No independently observable structural error; do not retry technical review')
    value={'format':'chip-review-stage-correction-admission/v1','task_id':owner,'slot':'corrected','session_id':session,
           'manifest_fingerprint':manifest['fingerprint'],'selected_receipt_fingerprint':latest['fingerprint'],
           'previous_result_sha256':latest['result_sha256'],'structural_errors':errors,
           'model_started':False,'native_return_and_writer_audited':False,'technical_revision_accepted':False,
           'original_whole_read_established':bool(capture and capture.get('whole_task_delivered'))}
    value['fingerprint']=review.fingerprint(value)
    return value


def facet(binding, authority, plan, owner, slot, session, evidence=None,*,native_gate=None):
    if (owner not in binding['slots'] or not isinstance(slot,str) or
        not re.fullmatch(r'followup-(0[1-9]|1[0-4])',slot) or
        not isinstance(session,str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',session)):
        raise ValueError('Facet admission needs original owner/followup slot/actual session')
    manifest=delivery.check(binding['delivery'])
    # Independent receipt/proof verification and original full scope checks.
    report=receipts.recompute_report(binding,authority,evidence,native_gate=native_gate,
        internal_predecessor=bool(native_gate and native_gate.get('purpose')=='facet_predecessor_check_only'))
    rows=receipts.inventory(binding,manifest)
    own=[row for row in rows if row['task_id']==owner]
    source=next((row for row in own if row['slot']=='source'),None)
    selected=next((row for row in report['selection']['selected'] if row['task_id']==owner),None)
    correction=next((row for row in own if row['slot']=='corrected'),None)
    recovered=None
    if source is not None and source['status']=='failed' and correction is not None:
        proofs=[item for item in (native_gate or {}).get('audit',{}).get('verified',[])
            if item.get('format')=='ccr-native-corrected-success-verification/v1' and item.get('task_id')==owner
            and item.get('source_history_preserved') is True]
        if ((native_gate or {}).get('status')=='verified' and len(proofs)==1
            and correction['status']=='recorded' and correction.get('completion_status')=='completed'):
            recovered=proofs[0]['admission_fingerprint']
    if (source is None or not (source['status']=='recorded' and source.get('completion_status')=='completed' or recovered)
        or selected is None or selected['slot']=='corrected' and not recovered or
        any(row['session_id']!=session for row in own)):
        raise ValueError('Facet admission requires completed original source and the same actual owner session')
    if any(row['slot']==slot for row in own):
        raise ValueError('Facet stage already sealed; no repeat')
    followups=[row for row in own if row['slot'].startswith('followup-')]
    if slot!=f'followup-{len(followups)+1:02}':
        raise ValueError('Facet admission requires next contiguous followup slot')
    ledger=report['validation']['completion']
    if ledger['invalid_results']:
        raise ValueError('Invalid selected owner envelope cannot authorize facet dispatch')
    own_status=next(row for row in ledger['tasks'] if row['task_id']==owner)
    if own_status['status']!='completed':
        raise ValueError('Selected latest original owner is not completed')
    verified=verify_plan(manifest,authority,plan,review.validate_findings)
    matrix=report['validation']['traceability']
    pending={work_id(manifest,authority,row['kind'],row['id'],facet)
             for row in matrix['rows'] for facet in row['unreviewed_facets']}
    assigned=[entry['work_id'] for entry in verified['assignments'] if entry['task_id']==owner]
    work=[identity for identity in assigned if identity in pending]
    if not work:
        raise ValueError('Original owner has no assigned pending facets; do not dispatch empty work')
    blocked=[]
    if selected['slot'].startswith('followup-') and native_gate is not None:
        proofs=[item for item in native_gate.get('audit',{}).get('verified',[])
            if item.get('format')=='ccr-native-facet-success-verification/v1' and item.get('task_id')==owner
            and item.get('receipt_fingerprint')==selected['receipt_fingerprint'] and item.get('slot')==selected['slot']]
        if native_gate.get('status')!='verified' or len(proofs)!=1 or not proofs[0].get('assigned_pending_work_ids'):
            raise ValueError('Previous facet needs independently verified assigned-work context')
        history=[item for item in native_gate['audit']['verified']
            if item.get('format')=='ccr-native-facet-success-verification/v1' and item.get('task_id')==owner]
        if len(history)!=len(followups):
            raise ValueError('Every original facet receipt needs one verified historical work context')
        stalled=set()
        for row in followups:
            matches=[item for item in history if item.get('slot')==row['slot']
                and item.get('receipt_fingerprint')==row['fingerprint']]
            if len(matches)!=1 or not matches[0].get('assigned_pending_work_ids'):
                raise ValueError('Historical facet receipt/work context missing or duplicated')
            prior=set(matches[0]['assigned_pending_work_ids'])
            if not prior-pending:stalled.update(prior)
        # Only accepted matrix contributions count; an API return, new prose,
        # unrelated global counters or rejected observations are not progress.
        # Include all historical facets so A -> B -> A cannot bypass the stop.
        if stalled:
            blocked=sorted(set(work)&stalled)
            work=[identity for identity in work if identity not in blocked]
            if not work:
                raise FacetNoProgress(owner,blocked,len(pending),selected['receipt_fingerprint'])
    all_assigned={entry['work_id'] for entry in verified['assignments']}
    value={'format':'chip-review-stage-facet-admission/v1','task_id':owner,'slot':slot,'session_id':session,
           'manifest_fingerprint':manifest['fingerprint'],'inventory_fingerprint':authority['fingerprint'],
           'source_receipt_fingerprint':source['fingerprint'],
           'selected_receipt_fingerprint':selected['receipt_fingerprint'],
           'selection_fingerprint':review.fingerprint(report['selection']),
           'plan_fingerprint':verified['fingerprint'],'assigned_pending_work_ids':work,
           'global_pending_work_count':len(pending),'global_unassigned_pending_work_count':len(pending-all_assigned),
           'required_work_count':verified['required_work_count'],
           **({'blocked_repeat_work_ids':blocked} if blocked else {}),
           **({'source_recovery_admission_fingerprint':recovered} if recovered else {}),
           'model_started':False,'native_return_and_writer_audited':False,'technical_association_accepted':False}
    value['fingerprint']=review.fingerprint(value)
    return value
