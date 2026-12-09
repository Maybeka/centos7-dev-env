"""Recompute whole-file delivery from native OpenCode exports, not owner prose.

Consistency evidence only: exports are not authenticated signatures, and reading
all characters does not prove comprehension or simultaneous context retention.
"""
from __future__ import annotations

import hashlib
import copy
import json
from pathlib import Path
import shlex
import re

from review_snapshot import canonical_hash, verify, SnapshotError
from source_representation import representation, RepresentationError

MAX_EXPORT = 128 * 1024 * 1024


class ReadProofError(ValueError):
    pass


def native_path(path, location):
    """Resolve V2 tool paths only against retained native Location metadata.

    Missing relative-path context must never fall back to the verifier's cwd.
    Leading ~ needs an actor HOME which this export does not bind.
    """
    if not isinstance(path,str) or not path or '\x00' in path or path.startswith('~'):
        return None
    target=Path(path)
    if not target.is_absolute():
        directory=location.get('directory') if isinstance(location,dict) else None
        if not isinstance(directory,str) or not directory or '\x00' in directory or not Path(directory).is_absolute():
            return None
        target=Path(directory)/target
    try:return str(target.resolve())
    except (ValueError,OSError,RuntimeError):return None


def native_messages(value):
    """Project V2 native events in memory; retain raw export bytes for hashing.

    Only completed, exact model-visible text counts. Structured tool output alone
    is deliberately insufficient. Unknown/mixed formats fail closed.
    """
    rows = value['messages']
    if not any('type' in row for row in rows if isinstance(row, dict)):
        return rows  # V1 checked by read_export below.
    info = value.get('info', {})
    if not isinstance(info, dict) or not isinstance(info.get('id'), str):
        raise ReadProofError('V2 原生导出缺少会话 ID')
    result = []
    for row in rows:
        if not isinstance(row, dict) or 'info' in row or 'parts' in row or not isinstance(row.get('type'),str):
            raise ReadProofError('拒绝混合或无效的原生会话格式')
        if row['type'] != 'assistant':
            continue
        if not isinstance(row.get('agent'), str) or not isinstance(row.get('content'), list):
            raise ReadProofError('V2 assistant 缺少 owner/content')
        parts = []
        for item in row['content']:
            if not isinstance(item, dict):
                raise ReadProofError('V2 content 结构无效')
            if item.get('type') != 'tool':
                continue
            state = item.get('state')
            if not isinstance(state,dict) or not isinstance(state.get('input'),dict):
                raise ReadProofError('V2 tool state/input 结构无效')
            projected = copy.deepcopy(state)
            timing = item.get('time',{})
            if isinstance(timing,dict):
                projected['time'] = {'start':timing.get('created'),'end':timing.get('completed')}
            name = item.get('name')
            content = state.get('content', [])
            # A single text part is the actual body. Never join arbitrary parts
            # (e.g. a clipped body plus a truncation notice) into a valid proof.
            body = content[0].get('text') if isinstance(content,list) and len(content)==1 and isinstance(content[0],dict) and content[0].get('type')=='text' else None
            if name == 'read':
                path = state['input'].get('path')
                projected['input']['filePath'] = native_path(path,info.get('location'))
                projected['metadata'] = {}  # Never accept V1 display injected into V2.
                if isinstance(body,str) and isinstance(path,str):
                    if body == f'Read file {path}, 0 lines':
                        projected['metadata'] = {'display':{'type':'file','lineStart':1,'lineEnd':0,'text':''}}
                    match = re.fullmatch(r'Read file (.+), lines (\d+)-(\d+)\n(.*)',body,re.DOTALL)
                    if match and match[1] == path:
                        start, end = int(match[2]), int(match[3])
                        lines = match[4].split('\n')
                        if end-start+1 == len(lines) and all(line.startswith(f'{start+i}: ') for i,line in enumerate(lines)):
                            projected['metadata'] = {'display':{'type':'file','lineStart':start,'lineEnd':end,
                                'text':'\n'.join(line[len(f'{start+i}: '):] for i,line in enumerate(lines))}}
            elif name == 'shell':
                name = 'bash'  # Existing strict argv/page/hash verification.
                metadata = state.get('metadata',{})
                if isinstance(body,str) and isinstance(metadata,dict) and type(metadata.get('exit')) is int and metadata.get('status')=='completed' and not metadata.get('truncated') and not metadata.get('timeout') and not state['input'].get('background'):
                    projected['output'] = body
                else:
                    projected['output'] = ''
            elif name == 'subagent':
                name = 'task'
                projected['input']['subagent_type'] = state['input'].get('agent')
                if 'sessionID' in state['input']:
                    projected['input']['task_id'] = state['input']['sessionID']
                projected['output'] = body or ''
            elif name in {'write','edit'}:
                projected['input']['filePath'] = native_path(state['input'].get('path'),info.get('location'))
            parts.append({'type':'tool','tool':name,'state':projected,'id':item.get('id'),
                          'messageID':row.get('id'),'sessionID':info['id']})
        result.append({'info':{'agent':row['agent'],'sessionID':info['id'],'tokens':row.get('tokens'),
                              'id':row.get('id'),'role':'assistant'},'parts':parts})
    return result


def read_export(path):
    with Path(path).open('rb') as stream:
        data = stream.read(MAX_EXPORT + 1)
    if len(data) > MAX_EXPORT:
        raise ReadProofError('原生会话导出超过 128 MiB，拒绝截断')
    try:
        value = json.loads(data)
    except ValueError as error:
        raise ReadProofError('原生会话导出不是完整 JSON') from error
    if not isinstance(value, dict) or not isinstance(value.get('messages'), list):
        raise ReadProofError('需要 OpenCode 原生会话导出 messages')
    value = dict(value, messages=native_messages(value))
    for message in value['messages']:
        if not isinstance(message,dict) or not isinstance(message.get('info',{}),dict) or not isinstance(message.get('parts',[]),list) or any(not isinstance(part,dict) for part in message.get('parts',[])):
            raise ReadProofError('原生会话 messages/parts 结构无效')
        for part in message.get('parts',[]):
            if part.get('type')=='tool' and (not isinstance(part.get('state',{}),dict) or not isinstance(part.get('state',{}).get('input',{}),dict)):
                raise ReadProofError('原生 tool state/input 结构无效')
    return data, value


def covered(spans, end):
    cursor = 0
    for start, stop in sorted(spans):
        if start > cursor:
            break
        cursor = max(cursor, stop)
    return cursor >= end


def build_proof(manifest, task_id, exports, owner_agent=None):
    if not isinstance(manifest, dict) or manifest.get('format') != 'chip-review-tasks/v2' or manifest.get('fingerprint') != canonical_hash({k:v for k,v in manifest.items() if k!='fingerprint'}):
        raise ReadProofError('读取证明需要完整原始 v2 manifest 及正确指纹')
    tasks = [task for task in manifest['tasks'] if task['id']==task_id]
    if len(tasks) != 1:
        raise ReadProofError('读取证明 task 不存在或重复')
    task = tasks[0]
    if task['fingerprint'] != canonical_hash({k:v for k,v in task.items() if k!='fingerprint'}):
        raise ReadProofError('读取证明 task 指纹不一致')
    try:
        verify(manifest['snapshot'])
        snapshot = manifest['snapshot']
        if (snapshot['repository'],snapshot['vcs'],snapshot['revision']) != (manifest['repository'],manifest['vcs'],manifest['resolved_target']):
            raise ReadProofError('读取证明 snapshot 项目/版本与 manifest 不一致')
    except (SnapshotError, OSError) as error:
        raise ReadProofError(str(error)) from error
    owner_agent = owner_agent or 'ccr-'+task_id
    if not isinstance(owner_agent, str) or not owner_agent:
        raise ReadProofError('需要明确原生 owner agent 标识')
    paths = [Path(path).resolve() for path in exports]
    if not paths or len(paths)!=len(set(paths)):
        raise ReadProofError('需要一份或多份不重复的原生 owner 会话导出')
    root = Path(manifest['snapshot']['root']).resolve()
    contents, representations = {}, {}
    for name in task['files']:
        source = root/name
        if not isinstance(name,str) or Path(name).is_absolute() or '..' in Path(name).parts or source.is_symlink() or not source.resolve().is_relative_to(root):
            raise ReadProofError('读取证明文件必须位于冻结目录内且不是运行时链接')
        raw = source.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=task['target_sha256'].get(name):
            raise ReadProofError('任务源码哈希与冻结内容不一致')
        try:
            contents[name], representations[name] = representation(name, raw)
        except RepresentationError as error:
            raise ReadProofError(str(error)) from error
    spans = {name:[] for name in contents}
    line_spans = {name:[] for name in contents}
    export_refs, sessions, compactions, errors, failed_source_attempts = [], [], [], [], []
    owner_messages = 0
    for path in paths:
        raw, document = read_export(path)
        export_refs.append({'path':str(path),'sha256':hashlib.sha256(raw).hexdigest()})
        for message in document['messages']:
            info = message.get('info', {})
            if info.get('agent') != owner_agent:
                continue
            for part in message.get('parts', []):
                if part.get('type')=='compaction':
                    compactions.append({'auto':part.get('auto'),'overflow':part.get('overflow'),
                                        'owner_agent':owner_agent,'session_id':info.get('sessionID')})
            owner_messages += 1
            if info.get('sessionID') and info['sessionID'] not in sessions:
                sessions.append(info['sessionID'])
            for part in message.get('parts', []):
                if part.get('type') != 'tool' or part.get('state',{}).get('status') != 'completed':
                    continue
                state = part['state']
                inp = state.get('input', {})
                if part.get('tool')=='read':
                    try:
                        relative = Path(inp['filePath']).resolve().relative_to(root).as_posix()
                        if relative not in contents:
                            continue
                        if representations[relative]['kind'] != 'utf8-text/v1':
                            continue  # A native binary read is not a document projection.
                        display = state.get('metadata',{}).get('display',{})
                        start, stop = display.get('lineStart'), display.get('lineEnd')
                        lines = contents[relative].splitlines()
                        native_text = display.get('text', '')
                        expected_lines = lines[start-1:stop] if type(start) is int and type(stop) is int else []
                        # OpenCode joins displayed lines without adding a final
                        # terminator. splitlines() loses a final empty line in
                        # that representation. Match the exact line join too;
                        # never trim arbitrary whitespace or accept counts alone.
                        exact_lines = isinstance(native_text, str) and (native_text == '\n'.join(expected_lines) or native_text.splitlines() == expected_lines)
                        if display.get('type')=='file' and type(start) is int and type(stop) is int and 1 <= start <= stop+1 <= len(lines)+1 and exact_lines:
                            line_spans[relative].append((start-1,stop))
                    except (KeyError, ValueError, TypeError, AttributeError):
                        continue
                if part.get('tool')=='bash':
                    try:
                        argv = shlex.split(inp.get('command',''))
                        if argv[:2] != ['chip-review','source']:
                            continue
                        options = argv[2:]
                        if len(options)%2 or any(options[i] not in {'--tasks','--task','--path','--offset','--limit'} for i in range(0,len(options),2)):
                            raise ReadProofError('source 证明必须来自不含复合命令的只读调用')
                        pairs = dict(zip(options[::2], options[1::2]))
                        if len(pairs)!=len(options)//2 or not pairs.get('--tasks') or pairs['--task'] != task_id:
                            raise ReadProofError('source 命令 task 不匹配')
                        name = pairs['--path']
                        exit_code = state.get('metadata',{}).get('exit')
                        if type(exit_code) is int and exit_code != 0:
                            # A tool invocation may finish while its CLI fails.
                            # Retain the failure, but it contributes no delivery
                            # and does not poison independently valid later reads.
                            failed_source_attempts.append({'path':name,'exit_code':exit_code,
                                'owner_agent':owner_agent,'session_id':info.get('sessionID')})
                            continue
                        # An explicitly rejected out-of-owner query is a failed
                        # attempt, not a successful foreign delivery page. Keep
                        # task/command checks above, and still reject successful
                        # or unknown-status foreign pages below. Never grant
                        # coverage for a nonzero invocation.
                        if name not in contents:
                            raise ReadProofError('source 页不属于分配文件')
                        page = json.loads(state.get('output',''))
                        if name not in contents or page.get('format') not in {'chip-review-source-page/v1','chip-review-source-page/v2','chip-review-source-page/v3'}:
                            raise ReadProofError('source 页不属于分配文件或格式不支持')
                        if representations[name]['kind'] != 'utf8-text/v1':
                            contract = task.get('input_representations',{}).get(name)
                            contract_status = 'declared' if contract is not None else 'legacy_manifest_requires_reprepare'
                            if page.get('format') != 'chip-review-source-page/v3' or page.get('representation') != representations[name] or page.get('input_contract') != contract_status or contract is not None and contract != representations[name] or state.get('metadata',{}).get('exit') != 0:
                                raise ReadProofError('文档 source 页需实际成功调用、完整表示绑定及 v3 格式')
                        elif page.get('format') == 'chip-review-source-page/v3':
                            raise ReadProofError('文本不能伪装成文档投影')
                        if page.get('fingerprint') != canonical_hash({k:v for k,v in page.items() if k!='fingerprint'}) or page.get('manifest_fingerprint') != manifest['fingerprint'] or page.get('task_fingerprint') != task['fingerprint'] or page.get('task_id') != task_id or page.get('path') != name or page.get('snapshot_id') != manifest['snapshot']['snapshot_id'] or page.get('source_sha256') != task['target_sha256'][name]:
                            raise ReadProofError('source 页绑定/内容指纹不一致')
                        cursor = int(pairs.get('--offset','0'))
                        if type(page.get('offset')) is not int or cursor!=page['offset'] or not 0 <= cursor <= len(contents[name]):
                            raise ReadProofError('source cursor 不一致')
                        for segment in page['segments']:
                            text = segment if page['format'].endswith(('/v2','/v3')) else segment['text']
                            if not isinstance(text,str) or not text or text != contents[name][cursor:cursor+len(text)]:
                                raise ReadProofError('source 段原文不一致')
                            if isinstance(segment,dict) and (segment['start']!=cursor or segment['end']!=cursor+len(text)):
                                raise ReadProofError('source 段位置不一致')
                            cursor += len(text)
                        if cursor != page['end'] or cursor>len(contents[name]):
                            raise ReadProofError('source 页范围不一致')
                        spans[name].append((page['offset'],cursor))
                    except (KeyError, ValueError, TypeError, AttributeError) as error:
                        errors.append(str(error))
    document_mode = any(view['kind'] != 'utf8-text/v1' for view in representations.values())
    rows = [{'path':name,'source_sha256':task['target_sha256'][name],
             'character_ranges':[list(span) for span in spans[name]], 'line_ranges':[list(span) for span in line_spans[name]],
             'complete_delivery': bool(owner_messages) and representations[name]['complete_interpretation_input'] and (representations[name]['kind']=='utf8-text/v1' or task.get('input_representations',{}).get(name)==representations[name]) and (bool(spans[name]) and covered(spans[name],len(text)) or bool(line_spans[name]) and covered(line_spans[name],len(text.splitlines()))),
             **({'representation':representations[name], 'projection_delivery':bool(owner_messages) and bool(spans[name]) and covered(spans[name],len(text)),
                 'input_contract_verified':task.get('input_representations',{}).get(name)==representations[name]} if representations[name]['kind'] != 'utf8-text/v1' else {})} for name,text in contents.items()]
    value = {'format':'chip-review-read-proof/v2' if document_mode else 'chip-review-read-proof/v1','manifest_fingerprint':manifest['fingerprint'],
             'task_id':task_id,'task_fingerprint':task['fingerprint'],'snapshot_id':manifest['snapshot']['snapshot_id'],
             'owner_agent':owner_agent,'owner_sessions':sessions,'exports':export_refs,'files':rows,
             'observed_compactions':compactions,'errors':errors,
             'failed_source_attempts':failed_source_attempts,
             'whole_task_delivered':all(row['complete_delivery'] for row in rows) and bool(rows) and not errors,
             'policy':'native-export consistency and complete delivery only; not authenticated identity, comprehension or simultaneous retention'}
    value['fingerprint'] = canonical_hash(value)
    return value


def verify_proof(manifest, proof):
    if isinstance(proof, dict) and proof.get('format') == 'chip-review-request-proof/v1':
        from pathlib import Path
        from request_proof import proof as recompute
        try:
            record = Path(proof['request_path']).read_bytes()
            calculated = recompute(manifest, proof['task_id'], record)
            if calculated != proof['delivery']:
                raise ValueError("stored proof differs from the recomputed proof")
            return dict(proof, whole_task_delivered=True,
                        files=[], fingerprint=canonical_hash(proof))
        except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
            raise ReadProofError(str(error)) from error
    if not isinstance(proof,dict) or proof.get('format') not in {'chip-review-read-proof/v1','chip-review-read-proof/v2'}:
        raise ReadProofError('读取证明格式不支持')
    expected = build_proof(manifest,proof.get('task_id'),[row['path'] for row in proof.get('exports',[])],proof.get('owner_agent'))
    if proof != expected:
        raise ReadProofError('读取证明与当前捕获的原生会话内容不一致')
    return expected


def enforce(manifest, ledger, proofs, required=False):
    """Preserve declarations, but disqualify completion lacking independent delivery."""
    value = copy.deepcopy(ledger)
    required = bool(required or manifest.get('completion_policy',{}).get('require_read_proof',False))
    checked = {}
    for proof in proofs:
        verified = verify_proof(manifest,proof)
        task_id = verified['task_id']
        if task_id in checked:
            raise ReadProofError('同一 task 重复提供读取证明')
        checked[task_id] = verified
    for row in value['tasks']:
        proof = checked.get(row['task_id'])
        row['read_delivery'] = 'verified' if proof and proof['whole_task_delivered'] else 'incomplete' if proof else 'unreported'
        if row['status']=='completed' and (required or proof is not None) and (proof is None or not proof['whole_task_delivered']):
            reason = '缺少原生 owner 会话证明' if proof is None else '分配文件未全部完整送达或存在无效读取页'
            if proof and any(file.get('representation',{}).get('complete_interpretation_input') is False for file in proof['files']):
                reason = '文档存在未解释二进制部件；投影或 base64 送达不能证明已审查其含义'
            elif proof and any(file.get('input_contract_verified') is False for file in proof['files']):
                reason = '原始任务未绑定当前文档输入表示；保留旧记录并重新 prepare'
            row.update(declared_status='completed',status='invalid',reason='独立读取证明不足：' + reason)
    counts = {key:sum(row['status']==key for row in value['tasks']) for key in ('completed','missing','failed','skipped','invalid')}
    value['counts'] = counts
    value['status'] = 'complete' if value['tasks'] and counts['completed']==len(value['tasks']) and not value['invalid_results'] else 'no_tasks' if not value['tasks'] else 'partial' if counts['completed'] else 'incomplete'
    value['remaining_task_ids'] = [row['task_id'] for row in value['tasks'] if row['status']!='completed']
    value['read_proof_policy'] = 'required' if required else 'provided-proofs-checked; otherwise unverified'
    value['read_proof_fingerprints'] = {key:proof['fingerprint'] for key,proof in checked.items()}
    return value
