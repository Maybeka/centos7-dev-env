"""Replay visible native write/exact-edit events for original result bytes.

Not filesystem authentication, exclusive-writer proof, task/claim timing or
technical acceptance. Opaque shell writes and fuzzy edits are not inferred.
The native edit preflight's exact identical-text error is a non-mutation, not
a successful writer. Its original failed part remains separately visible.
"""
from pathlib import Path
import hashlib
import re
import chip_review as review
from staged_call_audit import finite


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def audit(documents,attempts):
    if not isinstance(documents,list) or not isinstance(attempts,list) or not attempts:
        raise ValueError('Need native exports and nonempty original attempt bindings')
    targets={}
    for attempt in attempts:
        if (not isinstance(attempt,dict) or set(attempt)!={'task_id','session_id','path','sha256'} or
            not isinstance(attempt['task_id'],str) or not re.fullmatch(r'task-[0-9]+',attempt['task_id']) or
            not isinstance(attempt['session_id'],str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',attempt['session_id']) or
            not isinstance(attempt['path'],str) or not Path(attempt['path']).is_absolute() or
            not isinstance(attempt['sha256'],str) or not re.fullmatch(r'[0-9a-f]{64}',attempt['sha256'])):
            raise ValueError('Need original owner/session/absolute attempt path/exact raw hash')
        path=str(Path(attempt['path']).resolve())
        if path in targets:raise ValueError('Duplicate attempt path')
        targets[path]=attempt
    events={path:[] for path in targets};seen={};errors=[]
    for document in documents:
        if not isinstance(document,dict) or not isinstance(document.get('messages'),list):
            raise ValueError('Malformed actual native export')
        for message in document['messages']:
            if not isinstance(message,dict) or not isinstance(message.get('parts',[]),list):
                raise ValueError('Malformed native message')
            info=message.get('info',{})
            for part in message.get('parts',[]):
                if not isinstance(part,dict):raise ValueError('Malformed native part')
                if part.get('type')!='tool' or part.get('tool') not in {'write','edit'}:continue
                state=part.get('state',{});inputs=state.get('input',{}) if isinstance(state,dict) else {}
                path=inputs.get('filePath') if isinstance(inputs,dict) else None
                if not isinstance(path,str) or not Path(path).is_absolute():
                    errors.append('structured_mutation_missing_absolute_path');continue
                path=str(Path(path).resolve())
                if path not in targets:continue
                if (not isinstance(info,dict) or not isinstance(part.get('id'),str) or not part['id'] or
                    not isinstance(part.get('sessionID'),str) or
                    not isinstance(info.get('id'),str) or part.get('messageID')!=info['id']):
                    errors.append('target_mutation_missing_native_identity');continue
                key=(part.get('sessionID'),part['id'])
                identity=review.fingerprint({'part':part,'agent':info.get('agent'),'role':info.get('role'),'session':info.get('sessionID')})
                if key in seen:
                    if seen[key]!=identity:errors.append('conflicting_duplicate_native_mutation')
                    continue
                seen[key]=identity
                events[path].append((info,part))
    rows=[]
    for path,attempt in targets.items():
        own_errors=[];text=None;ids=[];non_mutating=[]
        def start(entry):
            timing=entry[1].get('state',{}).get('time',{})
            value=timing.get('start') if isinstance(timing,dict) else None
            return value if finite(value) else float('inf')
        previous_end=None
        for info,part in sorted(events[path],key=start):
            state=part['state'];timing=state.get('time',{})
            inputs=state['input'];ids.append(part['id'])
            if (info.get('role')!='assistant' or info.get('agent')!='ccr-'+attempt['task_id'] or
                info.get('sessionID')!=attempt['session_id'] or part.get('sessionID')!=attempt['session_id']):
                own_errors.append('foreign_or_missing_original_writer');continue
            if (not isinstance(timing,dict) or not finite(timing.get('start')) or not finite(timing.get('end')) or
                timing['end']<timing['start'] or previous_end is not None and timing['start']<previous_end):
                own_errors.append('invalid_or_overlapping_writer_time');continue
            previous_end=timing['end']
            if state.get('status')!='completed':
                # Pinned native edit rejects identical strings BEFORE resolving
                # or writing the path. Do not let a provable no-op poison an
                # otherwise exact successful write/edit chain. All identity,
                # timing and final-byte checks still apply, and the failed call
                # supplies NO result content or delivery evidence by itself.
                old,new=inputs.get('oldString'),inputs.get('newString')
                if (part['tool']=='edit' and state.get('status')=='error' and
                    state.get('error')=='No changes to apply: oldString and newString are identical.' and
                    isinstance(old,str) and isinstance(new,str) and old==new and
                    type(inputs.get('replaceAll',False)) is bool):
                    non_mutating.append(part['id']);continue
                own_errors.append('uncompleted_target_mutation');continue
            if part['tool']=='write':
                content=inputs.get('content')
                if not isinstance(content,str):own_errors.append('write_content_not_string');continue
                text=content
            else:
                old,new=inputs.get('oldString'),inputs.get('newString')
                replace_all=inputs.get('replaceAll',False)
                if (text is None or not isinstance(old,str) or not old or not isinstance(new,str) or
                    type(replace_all) is not bool or old not in text or not replace_all and text.count(old)!=1):
                    own_errors.append('edit_not_exactly_replayable');continue
                text=text.replace(old,new) if replace_all else text.replace(old,new,1)
        derived=digest(text) if text is not None else None
        if derived!=attempt['sha256']:own_errors.append('final_bytes_not_bound_to_native_writer')
        rows.append({**attempt,'derived_sha256':derived,'native_part_ids':ids,'errors':own_errors,
                     'visible_structured_writer_verified':not own_errors,
                     **({'non_mutating_failed_edit_part_ids':non_mutating} if non_mutating else {})})
    return {'format':'chip-review-native-writer-audit/v1','attempts':rows,'errors':errors,
            'visible_structured_writer_controls_passed':not errors and all(row['visible_structured_writer_verified'] for row in rows),
            'exclusive_filesystem_writer_proven':False,'task_claim_phase_timing_audited':False,
            'whole_staged_loop_accepted':False,'model_started':False,
            'policy':'Exact visible write/edit replay only. No opaque shell/fuzzy edit inference or technical acceptance.'}
