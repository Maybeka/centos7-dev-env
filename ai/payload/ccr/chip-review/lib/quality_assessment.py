"""Human adjudication of fixed review outputs; never invent ground truth.

Retrospective candidate adjudication can measure candidate precision, not recall
or acceptance of a multi-mode benchmark without independent pre-run labels.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from review_snapshot import canonical_hash, verify, SnapshotError


class QualityError(ValueError):
    pass


CATEGORIES = ('findings','forward_risks','assumptions','questions','traceability_rows')


def template(manifest, validation):
    if not isinstance(manifest,dict) or not isinstance(validation,dict):
        raise QualityError('任务及校验结果必须是完整 JSON 对象')
    if manifest.get('format')!='chip-review-tasks/v2' or manifest.get('fingerprint')!=canonical_hash({k:v for k,v in manifest.items() if k!='fingerprint'}):
        raise QualityError('需要完整原始任务 manifest 及正确指纹')
    verify(manifest['snapshot'])
    if validation.get('format')!='chip-review-validation/v1' or validation.get('manifest_fingerprint')!=manifest['fingerprint']:
        raise QualityError('候选校验结果与任务不一致')
    candidates = []
    for category in ('findings','forward_risks','assumptions','questions'):
        groups = validation if category=='findings' else validation.get(category,{'accepted':[],'rejected':[]})
        for machine_status in ('accepted','rejected'):
            for entry in groups.get(machine_status,[]):
                item = entry['finding' if category=='findings' else 'observation']
                identity = {'category':category,'machine_status':machine_status,'entry':entry}
                candidates.append({'id':canonical_hash(identity), **identity})
    for index,row in enumerate(validation.get('traceability',{}).get('rows',[]),1):
        identity = {'category':'traceability_rows','machine_status':'reported','entry':{'index':index,'observation':row}}
        candidates.append({'id':canonical_hash(identity),**identity})
    if len(candidates)>10000 or len({row['id'] for row in candidates})!=len(candidates):
        raise QualityError('候选超过上限或身份重复，不能截断/合并')
    value = {'format':'chip-review-human-adjudication/v1','manifest_fingerprint':manifest['fingerprint'],
             'validation_fingerprint':canonical_hash(validation),'snapshot_id':manifest['snapshot']['snapshot_id'],
             'repository':manifest['repository'],'revision':manifest['resolved_target'],'scenario':manifest['scenario'],
             'reviewer':'','source_note':'','provenance_kind':'human_statement',
             'candidates':candidates,
             'judgments':[{'candidate_id':row['id'],'judgment':'pending','evidence':'unverified','duplicate_of':None,'reason':''} for row in candidates],
             'scope':'retrospective candidate adjudication; not independent ground truth for recall',
             'identity_caveat':'reviewer/source are supplied statements, not authenticated human identity'}
    value['template_fingerprint'] = canonical_hash({k:v for k,v in value.items() if k not in {'reviewer','source_note','provenance_kind','judgments'}})
    return value


def assess(manifest, validation, labels):
    expected = template(manifest,validation)
    editable = {'reviewer','source_note','provenance_kind','judgments'}
    if not isinstance(labels,dict) or {k:v for k,v in labels.items() if k not in editable}!={k:v for k,v in expected.items() if k not in editable}:
        raise QualityError('人工复核模板/候选/版本已改变，请从原结果重新生成')
    if labels.get('provenance_kind') not in {'human_statement','synthetic_fixture'}:
        raise QualityError('不支持的标注来源；agent 不能替人工填写标签')
    rows = labels.get('judgments')
    if not isinstance(rows,list) or len(rows)!=len(expected['candidates']) or any(not isinstance(row,dict) for row in rows):
        raise QualityError('每个候选必须保留一条人工判断，不能删项')
    ids = {row['id']:row for row in expected['candidates']}
    selected = {}
    for row in rows:
        identity = row.get('candidate_id')
        if not isinstance(identity,str) or identity not in ids or identity in selected:
            raise QualityError('未知或重复候选判断')
        if row.get('judgment') not in {'pending','supported','unsupported','uncertain','duplicate'} or row.get('evidence') not in {'correct','incorrect','unverified'}:
            raise QualityError('判断/证据状态不支持')
        if row['judgment']!='pending' and (not isinstance(row.get('reason'),str) or not row['reason'].strip()):
            raise QualityError('已复核候选必须说明人工判断依据')
        if row['judgment']=='pending' and row['evidence']!='unverified':
            raise QualityError('未复核不能声明证据正确或错误')
        if row['judgment']!='duplicate' and row.get('duplicate_of') is not None:
            raise QualityError('非重复判断不能绑定另一候选')
        selected[identity] = row
    changed = any(row['judgment']!='pending' for row in rows)
    if changed and any(not isinstance(labels.get(field),str) or not labels[field].strip() for field in ('reviewer','source_note')):
        raise QualityError('人工或合成复核须记录复核人及来源说明')
    for identity,row in selected.items():
        if row['judgment']=='duplicate':
            target = row.get('duplicate_of')
            if not isinstance(target,str) or target not in selected or target==identity or selected[target]['judgment']!='supported' or ids[target]['category']!=ids[identity]['category']:
                raise QualityError('重复项须引用同类别已支持的另一候选，不能成环或引用未确认项')
    metrics = {}
    for category in CATEGORIES:
        accepted = [selected[key] for key,item in ids.items() if item['category']==category and item['machine_status'] in {'accepted','reported'}]
        counts = {kind:sum(row['judgment']==kind for row in accepted) for kind in ('pending','supported','unsupported','uncertain','duplicate')}
        evidence = {kind:sum(row['evidence']==kind for row in accepted) for kind in ('correct','incorrect','unverified')}
        known = counts['supported']+counts['unsupported']+counts['duplicate']
        checked_evidence = evidence['correct']+evidence['incorrect']
        metrics[category] = {'assessed_output_count':len(accepted),'judgments':counts,'evidence':evidence,
                             'supported_fraction_among_decided':counts['supported']/known if known else None,
                             'evidence_correct_fraction_among_checked':evidence['correct']/checked_evidence if checked_evidence else None,
                             'provisional':bool(counts['pending'] or counts['uncertain'] or evidence['unverified']),
                             'human_supported_machine_rejected':sum(selected[key]['judgment']=='supported' for key,item in ids.items() if item['category']==category and item['machine_status']=='rejected')}
    pending = sum(row['judgment']=='pending' for row in rows)
    uncertain = sum(row['judgment']=='uncertain' for row in rows)
    result = {'format':'chip-review-quality-assessment/v1','manifest_fingerprint':manifest['fingerprint'],
              'validation_fingerprint':canonical_hash(validation),'labels_fingerprint':canonical_hash(labels),
              'reviewer':labels.get('reviewer'),'source_note':labels.get('source_note'),'provenance_kind':labels['provenance_kind'] if changed else 'unlabeled',
              'status':'awaiting_human' if pending==len(rows) or not rows else 'partially_labeled' if pending or uncertain else 'labeled',
              'candidate_count':len(rows),'pending':pending,'uncertain':uncertain,'category_metrics':metrics,
              'task_completion':copy.deepcopy(validation.get('completion',{})),
              'recall':None,'quality_acceptance':'not_proven',
              'limitations':['候选事后复核不能测量未被模型发现的问题；recall 未知。','正常对照、修复前后版本与阈值须在基准执行前独立固定。','未完成任务不作为已审查正常样本；分类指标不混算前瞻风险和确认缺陷。','人工来源是提交者声明，不认证身份；合成标签不是人工验收。','结构/读取关卡与人工语义复核分开，多模式/生产平台验收不能由此报告替代。']}
    result['fingerprint'] = canonical_hash(result)
    return result


def workbench(manifest, validation):
    labels = template(manifest,validation)
    root = Path(manifest['snapshot']['root']).resolve()
    previews = {}
    omissions = {}
    for row in labels['candidates']:
        item = row['entry'].get('finding',row['entry'].get('observation',{}))
        name, line = item.get('path'),item.get('line')
        if not isinstance(name,str) or type(line) is not int or line<1:
            continue
        source = root/name
        entry=manifest['snapshot']['files'].get(name)
        if entry is None or source.is_symlink() or not source.resolve().is_relative_to(root) or not source.is_file():
            omissions[row['id']]='候选路径不属于可预览的固定快照文件；保留原候选，需人工核对原始路径与证据。'
            continue
        raw=source.read_bytes()
        if len(raw)!=entry['size'] or hashlib.sha256(raw).hexdigest()!=entry['sha256']:
            raise SnapshotError('人工复核源码片段与固定快照不一致：'+name)
        try:
            lines=raw.decode('utf-8').splitlines()
        except UnicodeDecodeError:
            omissions[row['id']]='该固定文件不是 UTF-8 文本；不生成源码片段。请使用适当工具人工查看原文件，不能据此判定候选正确或错误。'
            continue
        if line>len(lines):
            omissions[row['id']]='候选行号超出固定文件范围；不生成可能误导的源码片段，保留原候选供人工核对。'
            continue
        start = max(0,line-4)
        snippet = '\n'.join(f'{index+1}: {text}' for index,text in enumerate(lines[start:line+3],start))
        previews[row['id']] = {'path':str(source),'snippet':snippet[:4000], 'preview_only':True,'sha256':entry['sha256']}
    data = json.dumps({'labels':labels,'previews':previews,'preview_omissions':omissions},ensure_ascii=False).replace('<','\\u003c').replace('&','\\u0026').replace('\u2028','\\u2028').replace('\u2029','\\u2029')
    return '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>CCR 人工质量复核</title>
<style>body{font:16px/1.65 system-ui;background:#f3f6fb;color:#24334b;max-width:1100px;margin:auto;padding:28px}header,article{background:white;border:1px solid #dae3f0;border-radius:14px;padding:22px;margin:18px 0}h1{margin:0}h2{font-size:20px}small{color:#52657f}label{display:block;margin:10px 0}select,input,textarea,button{font:inherit;padding:9px;border:1px solid #c3cfe0;border-radius:7px;max-width:100%;box-sizing:border-box}textarea{width:100%;min-height:80px}input{width:100%}button{background:#244bb8;color:white;cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f6f8fc;padding:15px}code{overflow-wrap:anywhere}.warning{color:#9b4c12}#counter{font-weight:600}</style>
<header><h1>CCR 人工质量复核</h1><p class="warning">这里没有预填“正确”标签。结构 accepted 不等于技术正确；请独立阅读固定源码和证据后判断。候选事后复核不能测量漏报，recall 仍未知。</p><p id="binding"></p><label>复核人（本人填写）<input id="reviewer"></label><label>复核来源说明（例如实际查阅的文档与运行制品）<textarea id="source"></textarea></label><p id="counter"></p><button id="download">导出人工判断 JSON</button><small> 只在本机生成下载文件，无网络发送。下载后使用 quality_review.py assess 检查；它不认证复核人身份。</small></header><main id="cards"></main>
<script>const input=PAYLOAD;const labels=input.labels;
const add=(tag,text,parent)=>{const e=document.createElement(tag);e.textContent=text;parent.appendChild(e);return e};
const display={findings:'确认缺陷候选',forward_risks:'前瞻风险',assumptions:'未确认假设',questions:'交互问题',traceability_rows:'Feature/Testcase 逐项矩阵'};
const names={pending:'未复核',supported:'有依据／必要',unsupported:'不成立／不必要',uncertain:'信息不足，无法确定',duplicate:'重复候选'};
const evidenceNames={unverified:'证据尚未核对',correct:'证据与推理确实相符',incorrect:'证据错误／不能支持推理'};
document.getElementById('binding').textContent=`项目：${labels.repository}；版本：${labels.revision}；模式：${labels.scenario}；快照：${labels.snapshot_id}`;
function count(){document.getElementById('counter').textContent=`候选 ${labels.judgments.length} 条；尚未复核 ${labels.judgments.filter(x=>x.judgment==='pending').length} 条。分类结果不会混算前瞻风险和缺陷。`};
labels.candidates.forEach((candidate,index)=>{const judgment=labels.judgments[index];const item=candidate.entry.finding||candidate.entry.observation;const card=add('article','',document.getElementById('cards'));add('small',`${display[candidate.category]} · 机器 ${candidate.machine_status} · ${candidate.id}`,card);add('h2',item.title||item.statement||item.question||'候选观察',card);
const details=add('details','',card);add('summary','原始候选与机器校验原因（默认折叠）',details);add('pre',JSON.stringify(candidate.entry,null,2),details);
if(input.previews[candidate.id]){const p=input.previews[candidate.id];const source=add('details','',card);add('summary','固定源码片段（不是完整文件）',source);add('code',p.path,source);add('pre',p.snippet,source);add('p','片段可能截断；请在上述固定路径查看完整文件及相关构建/配置材料，不使用其他版本源码。',source)};
if(input.preview_omissions[candidate.id]){add('p',input.preview_omissions[candidate.id],card)};
[['judgment','人工语义判断',names],['evidence','人工证据判断',evidenceNames]].forEach(([field,title,choices])=>{const label=add('label',title,card);const select=add('select','',label);Object.entries(choices).forEach(([value,name])=>{const o=add('option',name,select);o.value=value});select.value=judgment[field];select.onchange=()=>{judgment[field]=select.value;count()}});
const dup=add('label','重复时填写被重复候选的完整 ID（否则留空）',card);const ref=add('input','',dup);ref.oninput=()=>{judgment.duplicate_of=ref.value.trim()||null};const reason=add('label','人工依据与限制（非未复核状态必填）',card);const note=add('textarea','',reason);note.oninput=()=>judgment.reason=note.value;
});count();document.getElementById('download').onclick=()=>{labels.reviewer=document.getElementById('reviewer').value.trim();labels.source_note=document.getElementById('source').value.trim();if(labels.judgments.some(x=>x.judgment!=='pending')&&(!labels.reviewer||!labels.source_note)){alert('请填写实际复核人和来源说明。');return};const url=URL.createObjectURL(new Blob([JSON.stringify(labels,null,2)+'\\n'],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='human-adjudication.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)};
</script></html>'''.replace('PAYLOAD',data)

