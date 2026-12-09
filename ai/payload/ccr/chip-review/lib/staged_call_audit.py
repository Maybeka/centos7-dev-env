"""Audit actual native task spans and session continuity, not model prose.

This is one part of stage auditing. Claims, receipts, result writer attribution
and cumulative technical observations require separate checks. No model calls.
"""
from __future__ import annotations
import math
import re


def sessions(state):
    output=state.get('output','')
    result=set(re.findall(r'<task id="(ses_[A-Za-z0-9]+)"',output if isinstance(output,str) else ''))
    metadata=state.get('metadata',{})
    value=metadata.get('sessionId') if isinstance(metadata,dict) else None
    if isinstance(value,str) and re.fullmatch(r'ses_[A-Za-z0-9]+',value):
        result.add(value)
    value=metadata.get('sessionID') if isinstance(metadata,dict) else None
    if isinstance(value,str) and re.fullmatch(r'ses_[A-Za-z0-9]+',value):
        result.add(value)
    return result


def finite(value):
    return type(value) in (int,float) and math.isfinite(value)


def audit(document,original_owner_ids,*,native_parent=None,native_children=None):
    if (not isinstance(original_owner_ids,list) or not original_owner_ids or
        any(not isinstance(owner,str) or not re.fullmatch(r'task-[0-9]+',owner) for owner in original_owner_ids) or
        len(original_owner_ids)!=len(set(original_owner_ids))):
        raise ValueError('Need nonempty unique original source-owner IDs, not facet work IDs')
    if not isinstance(document,dict) or not isinstance(document.get('messages'),list):
        raise ValueError('Need actual parent native export messages')
    lifecycle=None
    if native_parent is not None:
        import read_proof
        from native_background_lifecycle import bind
        if (not isinstance(native_parent,dict) or
            document.get('info',{}).get('id')!=native_parent.get('info',{}).get('id') or
            document['messages']!=read_proof.native_messages(native_parent)):
            raise ValueError('Normalized parent does not match retained native parent')
        lifecycle=bind(native_parent,native_children if native_children is not None else [],original_owner_ids)
    errors,unfinished,points,calls=[],[],[],[]
    background_indices=set()
    verified_background_ends={}
    owners={owner:[] for owner in original_owner_ids}
    for message in document['messages']:
        if not isinstance(message,dict) or not isinstance(message.get('parts',[]),list):
            raise ValueError('Malformed native message/parts')
        for part in message.get('parts',[]):
            if not isinstance(part,dict):
                raise ValueError('Malformed native part')
            if part.get('type')!='tool' or part.get('tool')!='task':
                continue
            state=part.get('state')
            if not isinstance(state,dict) or not isinstance(state.get('input'),dict):
                errors.append('malformed_task_state')
                continue
            index=len(calls)
            calls.append(state)
            if 'output' in state and not isinstance(state['output'],str):
                errors.append(f'call-{index}:malformed_native_output')
            name=state['input'].get('subagent_type')
            owner=name.removeprefix('ccr-') if isinstance(name,str) and name.startswith('ccr-') else None
            if owner not in owners:
                errors.append(f'call-{index}:foreign_or_missing_original_owner')
            else:
                owners[owner].append((index,state))
            timing=state.get('time',{})
            if not isinstance(timing,dict):
                timing={}
            start,end=timing.get('start'),timing.get('end')
            dispatch_end=end
            metadata=state.get('metadata',{})
            background=(state['input'].get('background') is True or
                state.get('status')=='completed' and isinstance(metadata,dict) and metadata.get('status')=='running')
            if background:
                key=str(message.get('info',{}).get('id'))+'/'+str(part.get('id'))
                closure=lifecycle['closures'].get(key) if lifecycle is not None else None
                if (closure is not None and closure['start']==start and closure['dispatch_end']==dispatch_end and
                    closure['child_id'] in sessions(state) and closure['agent']==name):
                    end=closure['effective_end']
                    verified_background_ends[index]=end
                    if closure['terminal_state']!='completed':
                        errors.append(f'call-{index}:background_child_terminal_'+closure['terminal_state'])
                else:
                    background_indices.add(index)
                    end=None
                    errors.append(f'call-{index}:background_completion_not_verified')
            if not finite(start) or dispatch_end is not None and (not finite(dispatch_end) or dispatch_end<=start):
                errors.append(f'call-{index}:invalid_native_time')
            else:
                points.append((start,1))
                if end is not None:
                    points.append((end,-1))
            if end is None or state.get('status')!='completed':
                unfinished.append({'index':index,'owner':owner,'status':state.get('status'),
                                   'sessions':sorted(sessions(state))})
            if len(sessions(state))!=1:
                errors.append(f'call-{index}:missing_or_conflicting_actual_session')
    active=maximum=0
    for _,delta in sorted(points):
        active+=delta
        maximum=max(maximum,active)
    if maximum>3:
        errors.append('more_than_three_actual_task_spans_including_open_calls')
    rows=[]
    for owner,values in owners.items():
        # Check native chronological spans, not whatever order a caller used
        # when iterating a map or producing a model-authored summary.
        values.sort(key=lambda pair:pair[1].get('time',{}).get('start') if isinstance(pair[1].get('time'),dict) and finite(pair[1]['time'].get('start')) else float('inf'))
        if len(values)>16:
            errors.append(owner+':more_than_sixteen_calls')
        actual=None
        previous_end=None
        for position,(index,state) in enumerate(values):
            identifiers=sessions(state)
            received=next(iter(identifiers)) if len(identifiers)==1 else None
            requested=state['input'].get('task_id')
            timing=state.get('time',{}) if isinstance(state.get('time'),dict) else {}
            if position==0:
                actual=received
                if requested:
                    errors.append(owner+':first_source_call_is_not_new_original_session')
            elif not actual or requested!=actual or received!=actual:
                errors.append(f'{owner}:call-{index}:not_same_actual_original_session')
            if position and (not finite(previous_end) or not finite(timing.get('start')) or timing['start']<previous_end):
                errors.append(f'{owner}:call-{index}:overlapping_or_unreturned_previous_owner_call')
            previous_end=None if index in background_indices else verified_background_ends.get(index,timing.get('end'))
        rows.append({'task_id':owner,'calls':len(values),'actual_original_session':actual,
                     'source_call_present':bool(values),'followup_or_correction_calls':max(0,len(values)-1)})
    missing=[row['task_id'] for row in rows if not row['source_call_present']]
    return {'format':'chip-review-native-owner-call-audit/v1','original_owner_count':len(original_owner_ids),
            'actual_task_calls':len(calls),'owners':rows,'missing_source_owners':missing,
            'unverified_background_dispatches':len(background_indices),
            'verified_background_completions':len(verified_background_ends),'background_lifecycle':lifecycle,
            'verified_background_call_ends':{key:value['effective_end'] for key,value in (lifecycle['closures'].items() if lifecycle else [])},
            'maximum_task_span_overlap_including_open':maximum,'unfinished_at_export':unfinished,
            'errors':errors,'session_and_span_controls_passed':not errors and not unfinished,
            'all_original_source_owners_called':not missing,
            'all_owner_call_controls_passed':not errors and not unfinished and not missing,
            'whole_staged_loop_accepted':False,'model_started':False,
            'policy':'Actual native task spans/session continuity only; not claim-held capacity, receipt/writer/phase/technical/platform acceptance. Persisted running is not current process liveness.'}
