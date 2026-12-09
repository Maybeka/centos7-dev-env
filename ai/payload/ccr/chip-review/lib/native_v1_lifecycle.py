"""Bind original V1 task calls to per-invocation completed native records.

No invented V2 idle events. Background completion requires a native synthetic
user notification; live inactivity remains a separate owned-host observation.
"""
import re
from staged_call_audit import finite


def bind(parent,children,owners):
    root=parent['info']['id'];allowed={'ccr-'+owner for owner in owners}
    if not isinstance(parent['info'].get('directory'),str) or not parent['info']['directory']:
        raise ValueError('Original V1 working directory required')
    child_map={child['info']['id']:child for child in children}
    if len(child_map)!=len(children):raise ValueError('Duplicate V1 child export')
    calls=[];notices={};message_ids=set();part_ids=set()
    for message in parent['messages']:
        if not isinstance(message,dict) or not isinstance(message.get('info'),dict) or not isinstance(message.get('parts'),list) or 'type' in message:
            raise ValueError('Malformed/mixed V1 parent messages')
        info=message['info'];mid=info.get('id')
        if not isinstance(mid,str) or mid in message_ids or info.get('sessionID')!=root:
            raise ValueError('Original unique V1 parent message identity required')
        message_ids.add(mid)
        for part in message['parts']:
            if not isinstance(part,dict):raise ValueError('Malformed V1 native part')
            if (not isinstance(part.get('id'),str) or part['id'] in part_ids or part.get('sessionID')!=root or part.get('messageID')!=mid):
                raise ValueError('Original unique V1 part/session/message identity required')
            part_ids.add(part['id'])
            if info.get('role')=='user' and part.get('type')=='text' and part.get('synthetic') is True:
                text=part.get('text')
                match=re.fullmatch(r'<task id="(ses_[A-Za-z0-9]+)" state="(completed|error)">\n[\s\S]*\n</task>',text) if isinstance(text,str) else None
                if match:notices.setdefault(match[1],[]).append({'id':part.get('id'),'message_id':mid,
                    'at':info.get('time',{}).get('created'),'terminal':match[2]})
            if info.get('role')!='assistant' or part.get('type')!='tool' or part.get('tool')!='task':continue
            state=part.get('state',{});inp=state.get('input',{});meta=state.get('metadata',{});timing=state.get('time',{})
            if not all(isinstance(x,dict) for x in (state,inp,meta,timing)):raise ValueError('Malformed V1 task state')
            calls.append({'key':mid+'/'+str(part.get('id')),'part_id':part.get('id'),
                'child_id':meta.get('sessionId'),'agent':inp.get('subagent_type'),'parent_metadata':meta.get('parentSessionId'),
                'requested_session':inp.get('task_id'),'background':inp.get('background') is True or meta.get('background') is True,
                'start':timing.get('start'),'dispatch_end':timing.get('end'),'status':state.get('status'),
                'dispatch_error':state.get('error')})
    closures={};errors=[];used_notices=set();used_terminals=set();seen_calls=set()
    for call in calls:
        key=call['key'];sid=call['child_id'];agent=call['agent'];start=call['start'];end=call['dispatch_end']
        def fail(reason):errors.append({'call':key,'reason':reason})
        if (key in seen_calls or not isinstance(call['part_id'],str) or agent not in allowed or not isinstance(sid,str)
            or call['parent_metadata']!=root or call['status'] not in ('completed','error')
            or call['status']=='error' and (call['background'] or not isinstance(call['dispatch_error'],str) or not call['dispatch_error'])
            or not finite(start) or not finite(end) or end<=start):
            fail('malformed_or_unfinished_v1_dispatch');continue
        seen_calls.add(key)
        if call['requested_session'] is not None and call['requested_session']!=sid:
            fail('requested_and_returned_v1_child_differ');continue
        child=child_map.get(sid)
        if (child is None or child['info'].get('parentID')!=root or child['info'].get('agent')!=agent
            or child['info'].get('directory')!=parent['info'].get('directory')):
            fail('missing_v1_child_or_owner_namespace');continue
        later=[c['start'] for c in calls if c['child_id']==sid and finite(c['start']) and c['start']>start]
        boundary=min(later) if later else float('inf')
        if boundary<=end:
            fail('next_v1_same_session_call_before_return');continue
        notice=None;terminal_state='error' if call['status']=='error' else 'completed';deadline=min(end,boundary)
        cancellation_without_notice=False
        if call['background']:
            candidates=[n for n in notices.get(sid,[]) if finite(n['at']) and start<n['at']<boundary]
            if len(candidates)>1:
                fail('missing_or_ambiguous_v1_synthetic_notification');continue
            if not candidates:
                # V1 BackgroundJob cancellation may omit the synthetic notice.
                # Only an actual completed MessageAbortedError in this call's
                # interval can close that path; silence/prose/ACK cannot.
                cancellation_without_notice=True;deadline=boundary
            else:
                notice=candidates[0];terminal_state=notice['terminal'];deadline=notice['at']
                if not isinstance(notice['id'],str) or notice['id'] in used_notices:
                    fail('invalid_or_reused_v1_notification');continue
        terminals=[];terminal_parts={};child_ids=set()
        for message in child['messages']:
            if not isinstance(message,dict) or not isinstance(message.get('info'),dict) or not isinstance(message.get('parts'),list) or 'type' in message:
                raise ValueError('Malformed/mixed V1 child messages')
            info=message['info'];mid=info.get('id')
            if not isinstance(mid,str) or mid in child_ids or info.get('sessionID')!=sid:
                raise ValueError('Original V1 child message identity required')
            child_ids.add(mid)
            created=info.get('time',{}).get('created');completed=info.get('time',{}).get('completed')
            if info.get('role')=='assistant' and finite(created) and finite(completed) and start<=created<=completed<=deadline:
                if info.get('agent',info.get('mode'))!=agent:raise ValueError('V1 child caller changed during invocation')
                terminals.append(info)
                terminal_parts[mid]=message['parts']
        if not terminals:
            fail('v1_child_terminal_assistant_missing');continue
        terminal=max(terminals,key=lambda info:info['time']['completed']);marker=(sid,terminal['id'])
        native_error=terminal.get('error')
        cancelled=(isinstance(native_error,dict) and native_error.get('name')=='MessageAbortedError'
            and isinstance(native_error.get('data'),dict) and isinstance(native_error['data'].get('message'),str)
            and bool(native_error['data']['message']))
        if cancellation_without_notice:
            if not cancelled:
                fail('v1_missing_notification_without_native_cancellation');continue
            terminal_state='cancelled'
        elif terminal_state=='error' and cancelled:terminal_state='cancelled'
        if (marker in used_terminals or terminal_state=='completed' and
            (terminal.get('error') or terminal.get('finish')!='stop')):
            fail('v1_terminal_failed_incomplete_or_reused');continue
        if terminal_state=='error':
            error=terminal.get('error')
            typed_error=isinstance(error,dict) and isinstance(error.get('name'),str) and isinstance(error.get('data'),dict)
            failed_tool=any(isinstance(p,dict) and p.get('type')=='tool' and isinstance(p.get('state'),dict)
                and p['state'].get('status')=='error' and isinstance(p['state'].get('error'),str) and p['state']['error']
                for p in terminal_parts[terminal['id']])
            if not typed_error and not failed_tool:
                fail('v1_error_notification_without_child_failure');continue
        # A fast child may notify while the task tool's after hook is still
        # running. Its terminal must precede the notice; task return need not.
        used_terminals.add(marker)
        if notice:used_notices.add(notice['id'])
        closures[key]={'child_id':sid,'agent':agent,'start':start,'dispatch_end':end,
            'terminal_id':terminal['id'],'terminal_time':terminal['time']['completed'],
            'notification_id':notice['id'] if notice else None,
            'effective_end':max(end,terminal['time']['completed'] if cancellation_without_notice else deadline),
            'terminal_state':terminal_state,'native_format':'v1',
            'terminal_evidence_kind':'native_v1_completed_aborted_assistant' if cancellation_without_notice else
                'native_v1_assistant_and_synthetic_notice' if notice else 'native_v1_foreground_return',
            'technical_accepted':False}
    return {'format':'ccr-native-background-lifecycle/v1','native_format':'v1','parent_id':root,
        'background_calls':sum(c['background'] for c in calls),'native_task_calls':len(calls),'closures':closures,'errors':errors,
        'all_background_calls_bound':bool(calls) and not errors,'whole_staged_loop_accepted':False,'technical_accepted':False,
        'policy':'Original V1 per-call records; no V2 idle fabrication. Live inactivity is separately required.'}
