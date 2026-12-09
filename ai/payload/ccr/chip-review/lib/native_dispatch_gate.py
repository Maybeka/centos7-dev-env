"""Atomic source-dispatch authorization; native hook integration still pending.

The future native adapter supplies actual tool/parent context, not model prose.
Reservations do not start a child or automatically expire after tool failure.
"""
from pathlib import Path
import re

import staged_occupancy as occupancy


def authorize(binding,parent,agent,invocation,*,requested_session=None,primary_agent='build',continuation_source_admission=None):
    if binding.get('continuation_facet_required'):
        raise ValueError('Facet continuation claim is not new-session dispatch permission')
    if not binding.get('dispatch_gate_required'):
        raise ValueError('Dispatch gate must be explicit in original fresh binding')
    if requested_session is not None:raise ValueError('Source dispatch cannot resume an existing child')
    if not isinstance(agent,str) or not re.fullmatch(r'ccr-task-[0-9]+',agent):
        raise ValueError('Original source owner agent required')
    owner=agent[4:];work=Path(binding['occupancy']).parent.parent
    if (not isinstance(parent,dict) or parent.get('parentID') is not None or
        parent.get('agent')!=primary_agent or parent.get('location',{}).get('directory')!=str(work)):
        raise ValueError('Actual root primary session in original work namespace required')
    result=[]
    def guarded(_binding,_action,state,*_args):
        active=occupancy.replay(binding,state)['active'].get(owner)
        if active is None or active['slot']!='source':raise ValueError('Original source owner must claim before dispatch')
        if active.get('context',{}).get('admission',{}).get('format')=='ccr-continuation-source-reservation/v1':
            raise ValueError('Reservation-only source claim cannot authorize model dispatch')
        admission=active.get('context',{}).get('admission',{})
        continuing=admission.get('format')=='ccr-continuation-source-claim/v1'
        if (binding.get('continuation_source_required') and not continuing
                or continuing and admission!=continuation_source_admission
                or not continuing and continuation_source_admission is not None):
            raise ValueError('Continuation source requires independently re-audited original admission')
        event={'action':'authorize-dispatch','task_id':owner,'slot':'source','claim_id':active['claim_id'],
               'parent_id':parent.get('id'),'invocation':invocation}
        if continuing:event['continuation_admission_fingerprint']=admission['fingerprint']
        updated=occupancy.append(binding,state,event)
        result.append({'task_id':owner,'claim_id':active['claim_id'],'parent_id':parent.get('id'),
                       'invocation':invocation,'dispatch_authorized':True,'model_started':False,
                       'technical_accepted':False,'whole_staged_loop_accepted':False})
        return updated
    occupancy.transaction(binding,'transition',guard=guarded)
    return result[0]
