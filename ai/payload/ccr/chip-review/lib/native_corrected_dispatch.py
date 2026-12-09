"""One same-session corrected dispatch reservation, never a model spawn.

Runs in the native before hook. Read-only fresh SDK API observations use the
original receipt/server namespace; no client-global configuration or guesses.
"""
import json
import os
from pathlib import Path
import re
import subprocess

import native_correction_handoff as handoff
import native_delivery as delivery
import native_failure_custody as custody
from native_host import private_file
from native_server_route import route
import staged_occupancy as occupancy
import staged_receipt as receipts
import opencode_compat


def _observe(rb,session,directory):
    native=rb['delivery'];url,env=route(native,os.environ)
    version=opencode_compat.major(native['opencode'],env,native['work'])
    if version==1:
        import native_v1_export
        return native_v1_export.observe(native,session,directory,env)
    commands=[('session.get',['--param','sessionID='+session]),('session.active',[])]
    values=[]
    for index,(operation,args) in enumerate(commands):
        out=directory/f'api-{index}.stdout';err=directory/f'api-{index}.stderr'
        with private_file(out) as stdout,private_file(err) as stderr:
            result=subprocess.run([native['opencode'],'api',operation,'--server',url,*args],
                cwd=native['work'],env=env,stdout=stdout,stderr=stderr,timeout=5)
        if result.returncode:raise ValueError('Corrected dispatch native API refused')
        raw=custody.read(out)
        if len(raw)>1024*1024:raise ValueError('Corrected dispatch native API response too large')
        values.append(json.loads(raw)['data'])
    return values


def authorize(binding,rb,parent,agent,invocation,*,requested_session,primary_agent='build'):
    work=Path(binding['occupancy']).parent.parent
    if (binding.get('dispatch_gate_required') is not True or not isinstance(agent,str)
        or not re.fullmatch(r'ccr-task-[0-9]+',agent) or not isinstance(parent,dict)
        or parent.get('parentID') is not None or parent.get('agent')!=primary_agent
        or parent.get('location',{}).get('directory')!=str(work)
        or not isinstance(requested_session,str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',requested_session)
        or not isinstance(invocation,str) or not re.fullmatch(r'[^/\s]+/[^/\s]+',invocation)):
        raise ValueError('Original corrected native caller/actual session required')
    owner=agent[4:];results=[]
    def guard(_binding,_action,state,*_args):
        replay=occupancy.replay(binding,state);active=replay['active'].get(owner)
        if (active is None or active['slot']!='corrected' or active['context']['admission']['session_id']!=requested_session
            or active['claim_id'] in replay['dispatch_authorizations']):
            raise ValueError('One unreserved original corrected handoff/session required')
        prior=next((item for item in replay['correction_handoffs'].values() if item['claim_id']==active['claim_id']),None)
        if prior is None:raise ValueError('Original corrected handoff missing')
        original=replay['native_invocations'][prior['source_claim_id']]
        if parent.get('id')!=original['parent_id']:raise ValueError('Corrected dispatch changed original primary')
        path=work/'output/source-correction-evidence'/owner/'correction-evidence.json'
        delivery.check(rb['delivery'])
        verified=handoff.verify_retained(binding,rb,state,path)
        root=work/'output/corrected-dispatch-preconditions'
        if not root.exists():root.mkdir(mode=0o700)
        receipts.directory(root);destination=root/active['claim_id'];destination.mkdir(mode=0o700)
        child,live=_observe(rb,requested_session,destination)
        if (not isinstance(child,dict) or child.get('id')!=requested_session or child.get('parentID')!=parent['id']
            or child.get('agent')!=agent or child.get('location',{}).get('directory')!=str(work)
            or not isinstance(live,dict) or requested_session in live):
            raise ValueError('Corrected original native child differs or is still active')
        delivery.check(rb['delivery'])
        if verified!=handoff.verify_retained(binding,rb,state,path):raise ValueError('Corrected prerequisites changed during native observation')
        event={'action':'authorize-dispatch','task_id':owner,'slot':'corrected','claim_id':active['claim_id'],
            'parent_id':parent['id'],'invocation':invocation}
        updated=occupancy.append(binding,state,event)
        delivery.publish(destination/'authorization-input.json',{'format':'ccr-native-corrected-dispatch-evidence/v1',
            'native_authorization':event,'handoff_verification':verified,'actual_child':child,
            'inactive_observed':True,'model_started':False,'technical_accepted':False})
        results.append({'dispatch_authorized':True,'task_id':owner,'slot':'corrected','claim_id':active['claim_id'],
            'requested_session':requested_session,'model_started':False,'technical_accepted':False,'whole_staged_loop_accepted':False})
        return updated
    occupancy.transaction(binding,'transition',guard=guard)
    return results[0]
