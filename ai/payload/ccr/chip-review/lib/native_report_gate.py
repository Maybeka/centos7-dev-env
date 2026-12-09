"""Report-side native admission gate; never accepts machine flags on trust."""
import copy
from html import escape
import json
from pathlib import Path

import chip_review as review
import native_success_release as success
import native_failure_release as failure
import staged_occupancy as occupancy
import staged_receipt as receipts


def collect(bridge_binding,*,state=None):
    from staged_bridge import occupancy_binding
    receipt_binding=bridge_binding['receipts']
    if not receipt_binding['delivery'].get('native_server'):return None
    bound=occupancy_binding(bridge_binding)
    if state is None:state=occupancy.transaction(bound,'status')['state']
    root=receipts.directory(Path(receipt_binding['delivery']['work'])/'output')
    paths=sorted(root.rglob('admission.json'))
    if len(paths)>occupancy.event_limit(bound):raise ValueError('Too many native admission artifacts; no truncation')
    return recompute(bound,receipt_binding,state,paths)


def facet_context(bridge_binding,state,owner,slot,claim_id=None):
    """Historical predecessor gate inside an existing claim/seal lock.

    Does not release or complete the current facet. Only its exact matching
    active claim may be omitted from this internal predecessor check.
    Final report collection always retains all active/failure blockers.
    """
    from staged_bridge import occupancy_binding
    bound=occupancy_binding(bridge_binding);replay=occupancy.replay(bound,state)
    active=replay['active'].get(owner)
    if active is not None and (active['slot']!=slot or active['claim_id']!=claim_id):
        raise ValueError('Facet predecessor context requires matching active claim')
    if active is None and claim_id is not None:raise ValueError('Missing original active facet claim')
    if owner in replay['failed']:raise ValueError('Failed owner cannot authorize facet continuation')
    gate=collect(bridge_binding,state=state)
    if gate is None:return None
    gate=copy.deepcopy(gate)
    gate['active_owner_ids']=[task for task in gate['active_owner_ids'] if task!=owner]
    gate['purpose']='facet_predecessor_check_only'
    gate['predecessor_owner']=owner
    gate['current_facet_completion_established']=False
    return gate


def recompute(bound,receipt_binding,state,paths):
    audited=success.audit_admissions(bound,receipt_binding,state,paths)
    root=receipts.directory(Path(receipt_binding['delivery']['work'])/'output')
    failures=sorted(root.rglob('review-failure.json'))
    if len(failures)>occupancy.event_limit(bound):raise ValueError('Too many review failure artifacts; no truncation')
    failure_audit=success.audit_review_failures(bound,receipt_binding,state,failures)
    native_failures=sorted(root.rglob('failure.json'))
    if len(native_failures)>occupancy.event_limit(bound):raise ValueError('Too many native failure artifacts; no truncation')
    native_failure_audit=failure.audit_retained(bound,state,native_failures)
    replay=occupancy.replay(bound,state)
    manifest=review.load_json(Path(receipt_binding['delivery']['tasks']))
    rows=receipts.inventory(receipt_binding,manifest)
    allowed={}
    verified=(audited['all_success_admissions_verified'] and failure_audit['all_review_failures_verified']
              and native_failure_audit['all_native_failures_verified'])
    if verified:
        verified_fingerprints={item['admission_fingerprint'] for item in audited['verified']}
        for event in replay['native_admissions'].values():
            if event['admission_fingerprint'] not in verified_fingerprints:continue
            receipt=next(row for row in rows if row['fingerprint']==event['receipt_fingerprint'])
            allowed[event['task_id']]=receipt['snapshot_path']
    return {'format':'ccr-native-report-gate/v1','status':'verified' if verified else 'incomplete',
            'state_fingerprint':state['fingerprint'],'audit':audited,'review_failure_audit':failure_audit,
            'native_failure_audit':native_failure_audit,'allowed_source_results':allowed,
            'failed_owner_ids':sorted(replay['failed']),'active_owner_ids':sorted(replay['active']),
            'technical_accepted':False,'whole_staged_loop_accepted':False}


def enforce(ledger,gate):
    ledger=copy.deepcopy(ledger)
    allowed=gate.get('allowed_source_results',{}) if gate.get('status')=='verified' else {}
    for row in ledger['tasks']:
        reason=None
        if row['task_id'] in gate.get('failed_owner_ids',[]):
            reason='任务已有阶段失败隔离记录；不能回退到旧的源码完成回执计作审查完成。'
        elif row['task_id'] in gate.get('active_owner_ids',[]):
            reason='任务尚有阶段占用；旧的源码完成回执不能代表当前全部审查工作已完成。'
        elif row['task_id'] not in allowed or allowed[row['task_id']]!=row.get('result_file'):
            reason='回执及读取证明已核验，但缺少与本次选定结果一致的原生成功准入；不能计作审查完成。'
        if row['status']=='completed' and reason is not None:
            row.setdefault('declared_status','completed')
            row.update(status='invalid',native_completion='unverified',reason=reason)
        elif row['status']=='completed':row['native_completion']='verified'
        if row['task_id'] in gate.get('failed_owner_ids',[]):row['native_failure_quarantined']=True
    ledger['counts']={status:sum(row['status']==status for row in ledger['tasks']) for status in ('completed','missing','failed','skipped','invalid')}
    complete=bool(ledger['tasks']) and ledger['counts']['completed']==len(ledger['tasks']) and not ledger['invalid_results']
    ledger['status']='complete' if complete else 'no_tasks' if not ledger['tasks'] else 'partial' if ledger['counts']['completed'] else 'incomplete'
    ledger['remaining_task_ids']=[row['task_id'] for row in ledger['tasks'] if row['status']!='completed']
    return ledger


def html(gate):
    audit=gate['audit'];status=('无成功事件可核验' if not audit['native_success_event_count'] else '保留证据核验通过') if gate['status']=='verified' else '证据不足或核验失败'
    summary=(f'成功事件 {audit["native_success_event_count"]}；核验通过 {audit["verified_count"]}；'
             f'缺失 {len(audit["missing_admission_fingerprints"])}；错误 {len(audit["errors"])}；'
             f'失败隔离任务 {len(gate["failed_owner_ids"])}；活动占用任务 {len(gate["active_owner_ids"])}')
    details=escape(json.dumps(gate,ensure_ascii=False,indent=2))
    failure=gate.get('review_failure_audit',{})
    failure_summary=(f'审查失败证据：事件 {failure.get("review_failure_event_count",0)}；核验通过 {failure.get("verified_count",0)}；'
                     f'缺失 {len(failure.get("missing_failure_fingerprints",[]))}；错误 {len(failure.get("errors",[]))}')
    native_failure=gate.get('native_failure_audit',{})
    native_summary=(f'原生中断／失败证据：事件 {native_failure.get("native_failure_event_count",0)}；'
                    f'核验通过 {native_failure.get("verified_count",0)}；'
                    f'缺失 {len(native_failure.get("missing_failure_fingerprints",[]))}；错误 {len(native_failure.get("errors",[]))}')
    corrections=[]
    for item in audit.get('verified',[]):
        retention=item.get('source_content_retention')
        if retention is None:continue
        wording=('原结果可解析，累计内容连续性核验通过；修订理由仍未获技术批准。'
            if retention['structured_content_continuity_verified'] else
            '原结果无法建立结构化连续性；仅保留原文，内容连续性未验证。')
        corrections.append('<p>'+escape(item['task_id'])+'：'+escape(wording)+'</p>')
    lineage=''
    if gate.get('continuation'):
        history=gate['continuation']
        lineage=('<h3>跨轮继承来源</h3><p>以下源码结果来自前轮独立核验，不是新会话的读取或原生成功事件。'
            '源码完成不代表追溯方面完成；本次进程终态与完整续审尚须另外核验。</p>'
            f'<p>使用历史源码结果 {len(history["historical_source_results"])}；'
            f'被本轮尝试取代 {len(history["superseded_historical_owner_ids"])}。</p>'
            f'<p>跨轮结果替换内容核验 {len(history.get("cross_attempt_content_retention",[]))} 项；'
            '显式修订仅建立内容连续性，不等于技术批准。</p>'
            '<details><summary>查看前轮来源与原始会话标识</summary><pre>'
            +escape(json.dumps(history,ensure_ascii=False,indent=2))+'</pre></details>')
    return (f'<section><h2>原生完成准入：{escape(status)}</h2><p>{escape(summary)}</p>'
            f'<p>{escape(failure_summary)}</p>'
            f'<p>{escape(native_summary)}</p>'
            '<p>回执完成度与原生准入分别核验。零成功事件不等于审查完成；保留内容核验不证明模型结论正确、历史 API 身份或当前进程状态。</p>'
            '<p>当前原生成功门禁覆盖源码阶段及一次原生结构纠正；后续方面审查、整体审查流程和技术结论不能据此宣称通过。</p>'
            +''.join(corrections)+lineage+
            f'<details><summary>原生准入核验依据</summary><pre>{details}</pre></details></section>')
