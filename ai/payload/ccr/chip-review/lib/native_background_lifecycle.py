"""Bind V2 background dispatches to native completion notifications and idle.

Pure trace controls, not model comprehension, receipt acceptance or live-process
evidence. Never infer completion from tool-return time or session's last idle.
"""
import hashlib
import json
from pathlib import Path
import re

from staged_call_audit import finite


def bind(parent, children, owners):
    if not isinstance(parent,dict) or not isinstance(parent.get('info'),dict) or not isinstance(children,list):
        raise ValueError('Native parent/child export objects required')
    parent_id=parent.get('info',{}).get('id')
    if not isinstance(parent_id,str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',parent_id):
        raise ValueError('Native parent session ID required')
    if not isinstance(owners,list) or not owners or len(owners)!=len(set(owners)):
        raise ValueError('Original unique owner IDs required')
    if any(not isinstance(x,str) or not re.fullmatch(r'task-[0-9]+',x) for x in owners):
        raise ValueError('Invalid original owner ID')
    child_map={}
    for child in children:
        if not isinstance(child,dict) or not isinstance(child.get('info'),dict) or not isinstance(child.get('messages'),list):
            raise ValueError('Malformed native child export')
        sid=child.get('info',{}).get('id')
        if not isinstance(sid,str) or sid in child_map:
            raise ValueError('Missing/duplicate native child ID')
        child_map[sid]=child
    notifications={}; calls=[]; seen=set()
    messages=parent.get('messages')
    if not isinstance(messages,list):raise ValueError('Native parent messages required')
    if any(isinstance(message,dict) and 'info' in message for message in messages):
        import native_v1_lifecycle
        return native_v1_lifecycle.bind(parent,children,owners)
    for message in messages:
        if not isinstance(message,dict):raise ValueError('Malformed native message')
        mid=message.get('id')
        if not isinstance(mid,str) or mid in seen:raise ValueError('Missing/duplicate native message ID')
        seen.add(mid)
        metadata=message.get('metadata',{})
        if message.get('type')=='synthetic' and isinstance(metadata,dict) and metadata.get('source')=='subagent':
            notifications.setdefault(metadata.get('childID'),[]).append(message)
        if message.get('type')!='assistant':continue
        for part in message.get('content',[]):
            if part.get('type')!='tool' or part.get('name')!='subagent':continue
            state=part.get('state',{}); inp=state.get('input',{}); meta=state.get('metadata',{})
            if not isinstance(inp,dict) or not isinstance(meta,dict):raise ValueError('Malformed native subagent input/metadata')
            if inp.get('background') is not True and not (state.get('status')=='completed' and meta.get('status')=='running'):continue
            pid=part.get('id'); key=mid+'/'+str(pid)
            if not isinstance(pid,str) or any(row['key']==key for row in calls):
                raise ValueError('Missing/duplicate native tool ID')
            timing=part.get('time',{})
            calls.append({'key':key,'child_id':meta.get('sessionID'),'agent':inp.get('agent'),
                'requested_session':inp.get('sessionID'),'start':timing.get('created'),
                'dispatch_end':timing.get('completed'),'status':state.get('status')})
    closures={};errors=[]; used_notifications=set();used_idle=set()
    for call in calls:
        key=call['key']; sid=call['child_id']; agent=call['agent']; start=call['start']; end=call['dispatch_end']
        fail=lambda reason:errors.append({'call':key,'reason':reason})
        if (agent not in {'ccr-'+x for x in owners} or not isinstance(sid,str) or
            not finite(start) or not finite(end) or end<=start or call['status']!='completed'):
            fail('malformed_or_unfinished_dispatch');continue
        if call['requested_session'] and call['requested_session']!=sid:
            fail('requested_and_returned_child_session_mismatch');continue
        child=child_map.get(sid)
        if child is None or child.get('info',{}).get('parentID')!=parent_id or child['info'].get('agent')!=agent:
            fail('missing_child_or_parent_owner_mismatch');continue
        subsequent=[x['start'] for x in calls if x['child_id']==sid and finite(x['start']) and x['start']>start]
        boundary=min(subsequent) if subsequent else float('inf')
        matching=[x for x in notifications.get(sid,[]) if finite(x.get('time',{}).get('created')) and
            start<x['time']['created']<=boundary]
        if len(matching)!=1:
            fail('missing_or_ambiguous_completion_notification');continue
        notice=matching[0]; meta=notice['metadata']; terminal=meta.get('state'); at=notice['time']['created']
        outcomes={'completed':'succeeded','error':'failed','cancelled':'interrupted'}
        if meta.get('agent')!=agent or terminal not in outcomes or notice['id'] in used_notifications:
            fail('invalid_or_reused_completion_notification');continue
        idle=[x for x in child.get('messages',[]) if x.get('type')=='idle' and
            finite(x.get('time',{}).get('created')) and start<x['time']['created']<=at]
        if len(idle)!=1 or idle[0].get('outcome')!=outcomes[terminal]:
            fail('missing_ambiguous_or_conflicting_child_idle');continue
        mark=idle[0]; idle_key=(sid,mark.get('id'))
        if not isinstance(mark.get('id'),str) or idle_key in used_idle:
            fail('invalid_or_reused_child_idle');continue
        used_notifications.add(notice['id']);used_idle.add(idle_key)
        closures[key]={'child_id':sid,'agent':agent,'start':start,'dispatch_end':end,
            'idle_id':mark['id'],'idle_time':mark['time']['created'],'notification_id':notice['id'],
            'effective_end':max(end,at),'terminal_state':terminal,'technical_accepted':False}
    return {'format':'ccr-native-background-lifecycle/v1','parent_id':parent_id,'background_calls':len(calls),
        'closures':closures,'errors':errors,'all_background_calls_bound':bool(calls) and not errors,
        'whole_staged_loop_accepted':False,'technical_accepted':False,
        'policy':'Native typed notifications plus per-call child idle, not final session idle or assistant prose.'}


def from_exports(parent_path, child_paths, owners):
    documents=[];hashes={}
    for name in [parent_path,*child_paths]:
        path=Path(name).resolve()
        with path.open('rb') as stream:raw=stream.read(128*1024*1024+1)
        if len(raw)>128*1024*1024:raise ValueError('Native export too large; no truncation')
        documents.append(json.loads(raw));hashes[str(path)]=hashlib.sha256(raw).hexdigest()
    result=bind(documents[0],documents[1:],owners)
    result['native_export_sha256']=hashes
    return result
