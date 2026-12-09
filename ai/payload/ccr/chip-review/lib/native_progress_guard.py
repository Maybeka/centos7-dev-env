"""Evidence-based interruption decisions, not job cancellation or slot release.

Native API adapter must supply captured exports/proofs. Token usage, assistant
prose and changed timestamps never reset the evidence-progress timer.
"""
import copy
import math
import re

import read_proof
from native_background_lifecycle import bind
from native_failure_release import observed_event


def finite(value):return type(value) in (int,float) and math.isfinite(value)


def merged(spans):
    result=[]
    for start,end in sorted(spans):
        if end<=start:continue
        if result and start<=result[-1][1]:result[-1][1]=max(result[-1][1],end)
        else:result.append([start,end])
    return result


class ProgressGuard:
    def __init__(self,manifest,parent_id,*,stall_seconds=None,owner_seconds=None):
        if not re.fullmatch(r'ses_[A-Za-z0-9]+',parent_id):raise ValueError('Actual parent ID required')
        if any(x is not None and (not finite(x) or x<=0) for x in (stall_seconds,owner_seconds)):
            raise ValueError('Elapsed limits must be None or finite positive seconds')
        self.manifest=manifest;self.parent_id=parent_id
        self.owners=[task['id'] for task in manifest['tasks']]
        if not self.owners or len(self.owners)!=len(set(self.owners)):raise ValueError('Original unique owners required')
        self.stall=stall_seconds;self.maximum=owner_seconds;self.epochs={};self.coverage={};self.last_time=None

    def register(self,owner,session,key,now,*,native_parent,native_child,phase='source'):
        if not isinstance(phase,str) or phase not in ('source','corrected') and not re.fullmatch(r'followup-(0[1-9]|1[0-4])',phase):
            raise ValueError('Original source/corrected/facet phase required')
        if owner not in self.owners or not re.fullmatch(r'ses_[A-Za-z0-9]+',session) or not isinstance(key,str) or '/' not in key:
            raise ValueError('Original owner and actual native session/call identity required')
        if not finite(now) or self.last_time is not None and now<self.last_time:raise ValueError('Monotonic guard time required')
        if (native_parent.get('info',{}).get('id')!=self.parent_id or
            native_child.get('info',{}).get('id')!=session or
            native_child['info'].get('parentID')!=self.parent_id or native_child['info'].get('agent')!='ccr-'+owner):
            raise ValueError('Native invocation belongs to another parent/owner')
        # Share raw V1/V2 dispatch identity validation with retained failure
        # custody. This only derives evidence; it never writes occupancy.
        observed_event(owner,phase,'identity_check_only',key,native_parent,native_child)
        active=[row for row in self.epochs.values() if row['state'] in ('running','source_delivered','interrupt_requested')]
        if key in self.epochs or any(row['owner']==owner for row in active) or len(active)>=3:
            raise ValueError('Duplicate owner/call or more than three active native jobs')
        prior=[row for row in self.epochs.values() if row['owner']==owner]
        if len(prior)>=16 or prior and any(row['session']!=session for row in prior):
            raise ValueError('Owner call budget or actual session continuity violated')
        self.epochs[key]={'owner':owner,'session':session,'phase':phase,'started':now,'last_progress':now,'state':'running',
            'progress_policy':'verified_source_read' if phase=='source' else
                'hard_deadline_only' if self.maximum is not None else 'native_lifecycle_only'}
        self.last_time=now

    def observe(self,now,*,native_parent,native_children,proofs=(),host_alive):
        if not finite(now) or self.last_time is not None and now<self.last_time:raise ValueError('Monotonic guard time required')
        if type(host_alive) is not bool:raise ValueError('Actual owned process handle observation required')
        if native_parent.get('info',{}).get('id')!=self.parent_id:raise ValueError('Wrong native parent')
        lifecycle=bind(native_parent,native_children,self.owners)
        epochs=copy.deepcopy(self.epochs);coverage=copy.deepcopy(self.coverage);actions=[]
        for key,closure in lifecycle['closures'].items():
            if key not in epochs:continue
            row=epochs[key]
            if closure['child_id']!=row['session'] or closure['agent']!='ccr-'+row['owner']:
                raise ValueError('Verified completion does not match registered invocation')
            row.update(state='native_terminal_verified',terminal=closure['terminal_state'])
        for proof in proofs:
            verified=read_proof.verify_proof(self.manifest,proof)
            active=[row for row in epochs.values() if row['owner']==verified['task_id'] and row['state']=='running'
                    and row['phase']=='source']
            if not active or verified['errors']:continue
            row=active[0]
            if verified['owner_sessions']!=[row['session']]:raise ValueError('Progress proof belongs to another native session')
            changed=False
            for item in verified['files']:
                for unit in ('character_ranges','line_ranges'):
                    label=(row['owner'],item['path'],unit)
                    previous=coverage.get(label,[])
                    combined=merged(previous+item[unit])
                    if sum(b-a for a,b in combined)>sum(b-a for a,b in previous):changed=True
                    coverage[label]=combined
            if changed:row['last_progress']=now
            if verified['whole_task_delivered']:row['state']='source_delivered'
        for key,row in epochs.items():
            if row['state'] not in ('running','source_delivered'):continue
            reason=('owned_host_lost' if not host_alive else
                'owner_deadline' if self.maximum is not None and now-row['started']>=self.maximum else
                'no_new_verified_read_evidence' if self.stall is not None and row['phase']=='source'
                    and row['state']=='running' and now-row['last_progress']>=self.stall else None)
            if reason:
                row.update(state='interrupt_requested',failure_reason=reason)
                actions.append({'action':'request_interrupt','owner':row['owner'],'session':row['session'],
                    'invocation':key,'reason':reason,'slot_release_authorized':False})
        self.epochs=epochs;self.coverage=coverage;self.last_time=now
        return {'actions':actions,'epochs':copy.deepcopy(epochs),'whole_staged_loop_accepted':False,
            'policy':'Interruption intent only; require native terminal verification and separate failure/receipt validation before slot release.'}
