"""Literal claimed handoff paging and native model-visible delivery replay.

No task creation, dispatch authorization, receipt admission or model requests.
The original full handoff is delivered, never a shortened replacement task.
"""
import hashlib
import json
from pathlib import Path
import shlex

import chip_review as review
import native_continuation_facet_claim as facet
import native_continuation_facet_dispatch as dispatch
import native_delivery as delivery
import read_proof
import staged_bridge as bridge
import staged_occupancy as occupancy
import staged_receipt as receipts

FORMAT='ccr-continuation-facet-input-page/v1'
MAX_CHARS=2048
MAX_BYTES=8192
OPTIONS={'--current','--current-sha256','--task','--claim-id','--offset','--limit','--expect-input'}


def content(original,state,owner,claim_id):
    if not facet.context_enabled(original):raise ValueError('Explicit new context-delivery profile required')
    current,digest=facet.descriptor(original);replay=occupancy.replay(bridge.occupancy_binding(original),state)
    active=replay['active'].get(owner)
    if (active is None or active['claim_id']!=claim_id or active['slot']!='followup-01' or owner in replay['failed']):
        raise ValueError('Exact retained original first-facet claim required')
    dispatch._protected(original,active)
    context=active['context'];admission=context['admission'];path=receipts.ordinary(context['handoff_path'])
    raw=receipts.bounded_result(path)
    if delivery.digest(path)!=context['handoff_sha256']:raise ValueError('Original claimed handoff bytes changed')
    document=json.loads(raw);facet.technical(document)
    if (document['task']['id']!=owner or document['task']['fingerprint']!=admission['task_fingerprint']
            or document['fingerprint']!=admission['handoff_fingerprint']):
        raise ValueError('Claimed handoff differs from its exact task/admission')
    identity={'format':'ccr-continuation-facet-input-identity/v1','task_id':owner,'claim_id':claim_id,
        'manifest_fingerprint':admission['manifest_fingerprint'],'task_fingerprint':admission['task_fingerprint'],
        'current_sha256':digest,'handoff_sha256':context['handoff_sha256'],
        'handoff_fingerprint':admission['handoff_fingerprint']}
    return active,current,identity,raw.decode('utf-8')


def render(identity,text,offset=0,limit=MAX_CHARS,expect_input=None):
    fingerprint=review.fingerprint(identity)
    if (type(offset) is not int or type(limit) is not int or not 0<=offset<=len(text)
            or not 1<=limit<=MAX_CHARS or offset and expect_input!=fingerprint
            or expect_input is not None and expect_input!=fingerprint):
        raise ValueError('Literal bounded handoff cursor and unchanged input fingerprint required')
    end=min(len(text),offset+limit)
    while True:
        value={'format':FORMAT,'input':identity,'input_fingerprint':fingerprint,
            'offset':offset,'end':end,'next_offset':end if end<len(text) else None,
            'total_characters':len(text),'segments':[text[offset:end]] if end>offset else [],
            'review_admitted':False,'dispatch_authorized':False}
        value['fingerprint']=review.fingerprint(value)
        if len((json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode())<=MAX_BYTES:return value
        if end-offset<=1:raise ValueError('Handoff identity exceeds native page budget; do not truncate metadata')
        end=offset+max(1,(end-offset)//2)


def page(original,owner,claim_id,offset=0,limit=MAX_CHARS,expect_input=None):
    bound=bridge.occupancy_binding(original);state=occupancy.transaction(bound,'status')['state']
    active,_current,identity,text=content(original,state,owner,claim_id)
    value=render(identity,text,offset,limit,expect_input)
    def unchanged(_binding,_action,latest,*_args):
        if occupancy.replay(bound,latest)['active'].get(owner)!=active:
            raise ValueError('Original handoff claim changed during paging')
        dispatch._protected(original,active)
    occupancy.transaction(bound,'status',guard=unchanged)
    return value


def page_current(current,expected_sha256,owner,claim_id,offset=0,limit=MAX_CHARS,expect_input=None):
    current=receipts.ordinary(Path(current).absolute())
    if current.resolve()!=current or delivery.digest(current)!=expected_sha256:
        raise ValueError('Exact canonical commissioned descriptor required')
    original=review.load_json(current)['staged_bridge_binding'];actual,digest=facet.descriptor(original)
    if actual!=current or digest!=expected_sha256:raise ValueError('No borrowed handoff namespace')
    value=page(original,owner,claim_id,offset,limit,expect_input)
    if delivery.digest(receipts.ordinary(current))!=expected_sha256:raise ValueError('Descriptor changed during handoff paging')
    return value


def projection(original,state,owner,claim_id,*,create=False):
    active,current,identity,_text=content(original,state,owner,claim_id)
    if not create:return read_contract(original,active)[0]
    command=['chip-review','continuation-facet-input','--current',str(current),'--current-sha256',identity['current_sha256'],
        '--task',owner,'--claim-id',claim_id]
    target=original['receipts']['slots'][owner][active['slot']]
    value={'format':'ccr-continuation-facet-dispatch-input/v1','task_id':owner,'claim_id':claim_id,
        'producer_version':review.TOOL_VERSION,
        'contract_path':str(Path(active['context']['handoff_path']).parent/'dispatch-input.json'),
        'handoff_path':active['context']['handoff_path'],'handoff_sha256':identity['handoff_sha256'],
        'input_fingerprint':review.fingerprint(identity),'command':command,'result_path':target,
        'dispatch_prompt':('这是历史源码之后的独立方面审查。先执行 '+shlex.join(command)+
            ' --offset 0 --limit 2048；按 next_offset 逐页读取，后续页追加 --expect-input '+review.fingerprint(identity)+
            '，直至 next_offset=null。必须取得完整原 task、分配方面、authority_items 和 previous_result，不能仅看索引或模板。'
            '交接中的 execution_supported/dispatch_authorized 等标志是生成时的只读诊断，不代表当前已创建原生任务的许可状态；'
            '不得据其自行升权。result_template 的 failed/incomplete 默认值不是本次结果。'
            '随后在本新会话重新完整读取原 owner 的全部分配源码；历史 SID/证明不能代替本次读取。'
            '只处理 assigned_pending_work，保留历史六类观察及全部 stage_changes，修订/撤回须逐项说明。'
            '可选运行材料缺失只限制相关结论，不猜测运行通过。首次 source_contract 不适用于本阶段。'
            '完成实际审查后按原 v2 schema 写入 '+target+'，然后结束子会话；不等待准入或调用主 agent 的封存/释放/报告。'
            '无法完成时如实记录 failed/incomplete，不以工具读取、模板或结果文件存在冒充审查完成。'),
        'dispatch_authorized':False,'review_admitted':False}
    value['fingerprint']=review.fingerprint(value)
    delivery.publish(Path(value['contract_path']),value)
    return value


def read_contract(original,active):
    """Read producer-frozen prose; never rebuild it with the auditor's version."""
    dispatch._protected(original,active);current,digest=facet.descriptor(original)
    owner=active['task_id'];token=active['claim_id'];context=active['context'];admission=context['admission']
    path=receipts.ordinary(Path(context['handoff_path']).parent/'dispatch-input.json')
    raw=receipts.bounded_result(path);value=json.loads(raw)
    identity={'format':'ccr-continuation-facet-input-identity/v1','task_id':owner,'claim_id':token,
        'manifest_fingerprint':admission['manifest_fingerprint'],'task_fingerprint':admission['task_fingerprint'],
        'current_sha256':digest,'handoff_sha256':context['handoff_sha256'],'handoff_fingerprint':admission['handoff_fingerprint']}
    expected={'format':'ccr-continuation-facet-dispatch-input/v1','task_id':owner,'claim_id':token,
        'contract_path':str(path),'handoff_path':context['handoff_path'],'handoff_sha256':context['handoff_sha256'],
        'input_fingerprint':review.fingerprint(identity),'command':['chip-review','continuation-facet-input',
            '--current',str(current),'--current-sha256',digest,'--task',owner,'--claim-id',token],
        'result_path':original['receipts']['slots'][owner][active['slot']],
        'dispatch_authorized':False,'review_admitted':False}
    if (not isinstance(value,dict) or set(value)!=set(expected)|{'producer_version','dispatch_prompt','fingerprint'}
            or any(value.get(k)!=v for k,v in expected.items())
            or not isinstance(value.get('producer_version'),str) or not value['producer_version']
            or not isinstance(value.get('dispatch_prompt'),str) or not value['dispatch_prompt']
            or value.get('fingerprint')!=review.fingerprint({k:v for k,v in value.items() if k!='fingerprint'})):
        raise ValueError('Original frozen dispatch contract differs from its claimed namespace/input')
    return value,{'path':str(path),'sha256':hashlib.sha256(raw).hexdigest(),'fingerprint':value['fingerprint']}


def contract_info(original,active):return read_contract(original,active)[1]


def proof(original,state,owner,claim_id,child):
    active,_current,identity,text=content(original,state,owner,claim_id)
    replay=occupancy.replay(bridge.occupancy_binding(original),state);native=replay['native_invocations'].get(claim_id)
    if native is None:raise ValueError('Original bound new child required for handoff delivery proof')
    sid=native['child_id'];spans=[];pages=[];failed=[];seen={}
    required={'--current':str(_current),'--current-sha256':identity['current_sha256'],
        '--task':owner,'--claim-id':claim_id}
    executable=str(Path(original['receipts']['delivery']['work'])/'bin/chip-review')
    for message in read_proof.native_messages(child):
        info=message.get('info',{})
        for part in message.get('parts',[]):
            tool=part.get('state',{});args=tool.get('input',{})
            if part.get('type')!='tool' or part.get('tool')!='bash' or tool.get('status')!='completed':continue
            argv=shlex.split(args.get('command',''))
            if len(argv)<2 or argv[0] not in ('chip-review',executable) or argv[1]!='continuation-facet-input':continue
            if (info.get('role')!='assistant' or info.get('agent')!='ccr-'+owner or info.get('sessionID')!=sid
                    or not isinstance(info.get('id'),str) or not info['id']
                    or part.get('sessionID')!=sid or part.get('messageID')!=info.get('id')
                    or not isinstance(part.get('id'),str) or not part['id']):
                raise ValueError('Handoff page lacks exact native owner/message/part identity')
            key=(sid,part['id']);signature=review.fingerprint({'info':info,'part':part})
            if key in seen:
                if seen[key]!=signature:raise ValueError('Conflicting duplicate native handoff page')
                continue
            seen[key]=signature;words=argv[2:]
            if len(words)%2 or any(words[i] not in OPTIONS for i in range(0,len(words),2)):
                raise ValueError('Only literal handoff paging arguments are delivery evidence')
            options=dict(zip(words[::2],words[1::2]))
            if len(options)!=len(words)//2:raise ValueError('Duplicate handoff command arguments')
            if any(options.get(k)!=v for k,v in required.items()):
                raise ValueError('Handoff command differs from original commissioned claim')
            metadata=tool.get('metadata',{})
            if not isinstance(metadata,dict) or metadata.get('truncated') or metadata.get('timeout'):
                raise ValueError('Truncated or timed-out handoff tool output is not literal delivery')
            exit_code=metadata.get('exit')
            if type(exit_code) is int and exit_code!=0:
                failed.append({'part_id':part['id'],'exit_code':exit_code});continue
            if type(exit_code) is not int or exit_code!=0:raise ValueError('Successful literal handoff command required')
            expected=render(identity,text,int(options.get('--offset','0')),int(options.get('--limit',str(MAX_CHARS))),options.get('--expect-input'))
            if json.loads(tool.get('output',''))!=expected:raise ValueError('Handoff page is clipped, altered or belongs to another input')
            spans.append((expected['offset'],expected['end']))
            pages.append({'part_id':part['id'],'message_id':info['id'],'offset':expected['offset'],
                'end':expected['end'],'page_fingerprint':expected['fingerprint']})
    value={'format':'ccr-continuation-facet-input-delivery-proof/v1','task_id':owner,'claim_id':claim_id,
        'dispatch_input_contract':contract_info(original,active),
        'session_id':sid,'input_fingerprint':review.fingerprint(identity),'handoff_sha256':identity['handoff_sha256'],
        'total_characters':len(text),'pages':pages,'failed_attempts':failed,
        'complete':read_proof.covered(spans,len(text)),'review_admitted':False,'comprehension_proven':False}
    value['fingerprint']=review.fingerprint(value)
    return value
