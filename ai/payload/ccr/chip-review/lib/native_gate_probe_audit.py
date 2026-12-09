"""Recompute local gate behavior from original exports/ledger, not a summary.

This is evidence for one specific probe run. It does not commission a later
host, authenticate the publisher, or enable a full review process.
"""
import json
import re
from pathlib import Path
import native_failure_custody as custody
import native_failure_release as native
import native_dispatch_hook as hook
import staged_occupancy as occupancy
from native_background_lifecycle import bind


def verify(directory,packet_sha256,mode):
    if mode not in ('allow','deny','bridge-error'):raise ValueError('Original expected probe mode required')
    directory=Path(directory).resolve()
    packet,binding=hook.load_packet(directory/'gate-input.json',packet_sha256)
    work=directory/'work'
    if Path(binding['occupancy'])!=work/'output/occupancy':raise ValueError('Original probe namespace differs')
    state=json.loads(custody.read(Path(binding['occupancy'])/occupancy.STATE));replay=occupancy.replay(binding,state)
    paths=sorted((directory/'native-sessions').glob('*.json'))
    if not paths or len(paths)>3:raise ValueError('One original primary and at most one child export required')
    docs=[json.loads(custody.read(path)) for path in paths]
    if any(not isinstance(doc,dict) or not isinstance(doc.get('info'),dict) for doc in docs):
        raise ValueError('Original native export objects required')
    if any(not isinstance(doc['info'].get('id'),str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',doc['info']['id']) for doc in docs):
        raise ValueError('Original native session identity required')
    roots=[doc for doc in docs if doc['info'].get('parentID') is None]
    children=[doc for doc in docs if doc['info'].get('parentID') is not None]
    if len(roots)!=1 or len({doc['info'].get('id') for doc in docs})!=len(docs):raise ValueError('Duplicate/foreign primary exports')
    parent=roots[0]
    if parent['info'].get('location',{}).get('directory')!=str(work) or parent['info'].get('agent')!=packet['primary_agent']:
        raise ValueError('Probe parent namespace/agent differs')
    calls=[]
    for message in parent.get('messages',[]):
        if message.get('type')!='assistant':continue
        for part in message.get('content',[]):
            if part.get('type')=='tool' and part.get('name')=='subagent':calls.append((message,part))
    if len(calls)!=1:raise ValueError('Exactly one actual native subagent probe call required')
    message,part=calls[0];tool=part.get('state',{});inputs=tool.get('input',{})
    if (message.get('agent')!=packet['primary_agent'] or not isinstance(message.get('id'),str)
            or not message['id'] or not isinstance(part.get('id'),str) or not part['id']):
        raise ValueError('Original native caller/message/tool identity required')
    if inputs.get('agent')!='ccr-task-001' or inputs.get('background') is not True:
        raise ValueError('Original structured probe target differs')
    if mode=='allow':
        if (len(children)!=1 or len(replay['active'])!=1 or len(replay['dispatch_authorizations'])!=1
                or len(replay['native_invocations'])!=1 or replay['released'] or replay['failed']):
            raise ValueError('Allowed probe lacks exactly one retained original child/claim/authorization/binding')
        event=next(iter(replay['native_invocations'].values()))
        if event['invocation']!=message['id']+'/'+part['id']:raise ValueError('Probe native invocation differs')
        native.verify_registered(binding,event['task_id'],event['slot'],event['claim_id'],event['invocation'],parent,children[0])
        lifecycle=bind(parent,children,list(binding['slots']))
        if not lifecycle['all_background_calls_bound'] or lifecycle['closures'].get(event['invocation'],{}).get('terminal_state')!='completed':
            raise ValueError('Probe background lifecycle incomplete')
    elif (children or replay['active'] or replay['dispatch_authorizations'] or replay['native_invocations'] or state['events']
          or tool.get('status')!='error' or not any(marker in tool.get('error',{}).get('message','')
              for marker in ('ccr_dispatch_denied','CCR_DISPATCH_DENIED:'))
          or tool.get('metadata',{}).get('sessionID')):
        raise ValueError('Expected actual CCR hook denial, no child and unchanged empty ledger')
    return {'format':'ccr-native-gate-probe-audit/v1','mode':mode,'native_behavior_verified':True,
        'packet_sha256':packet_sha256,'state_fingerprint':state['fingerprint'],
        'native_export_sha256':{str(path):custody.digest(custody.read(path)) for path in paths},
        'actual_child_count':len(children),'technical_accepted':False,'full_run_authorized':False,
        'whole_staged_loop_accepted':False,'scope':'Only this retained local protocol probe, not later-host activation or review quality'}
