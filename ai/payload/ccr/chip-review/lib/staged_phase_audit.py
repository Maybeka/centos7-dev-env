"""Content-level native claim/task/seal/release ordering checks.

Caller must independently verify receipts and obtain the original parent and
owner exports. This does not authenticate files or accept technical findings.
No execution switch is enabled here.
"""
from pathlib import Path
import copy
import json
import shlex

import staged_call_audit as calls
import staged_occupancy as occupancy
import staged_writer_audit as writers


def audit(binding, state, parent, owner_exports, verified_receipts, bridge,
          primary_agent='build', *, native_parent=None, native_children=None):
    occupancy.replay(binding, state)
    owner_ids=list(binding['slots'])
    call_check=calls.audit(parent, owner_ids,native_parent=native_parent,native_children=native_children)
    errors=list(call_check['errors']);diagnostics=[]
    bridge=str(Path(bridge))
    if not Path(bridge).is_absolute():
        raise ValueError('Need original absolute bridge executable')
    actions=[]; native_calls=[]; mutations={}
    for message in parent['messages']:
        info=message.get('info',{})
        for part in message.get('parts',[]):
            if part.get('type')!='tool':continue
            tool=part.get('tool'); tool_state=part.get('state',{})
            if tool=='task':
                if (not isinstance(info,dict) or info.get('role')!='assistant' or info.get('agent')!=primary_agent or
                    not part.get('id') or part.get('messageID')!=info.get('id') or
                    part.get('sessionID')!=info.get('sessionID')):
                    errors.append('task_call_missing_primary_native_identity')
                observed=copy.deepcopy(tool_state)
                metadata=tool_state.get('metadata',{})
                if tool_state.get('input',{}).get('background') is True or (tool_state.get('status')=='completed' and isinstance(metadata,dict) and metadata.get('status')=='running'):
                    key=str(info.get('id'))+'/'+str(part.get('id'))
                    observed.setdefault('time',{})['end']=call_check['verified_background_call_ends'].get(key)
                native_calls.append(observed)
                continue
            if tool!='bash':continue
            command=tool_state.get('input',{}).get('command')
            if not isinstance(command,str):continue
            try:tokens=shlex.split(command)
            except ValueError:
                errors.append('unparseable_parent_command');continue
            if not tokens or tokens[0]!=bridge:continue
            if command==bridge+' --help':
                time=tool_state.get('time',{})
                # Only the exact successful, non-mutating help command is a
                # diagnostic, never a stage action or an acceptance bypass.
                identity=(isinstance(info,dict) and info.get('role')=='assistant' and info.get('agent')==primary_agent and
                    bool(part.get('id')) and part.get('messageID')==info.get('id') and
                    part.get('sessionID')==info.get('sessionID'))
                complete=(tool_state.get('status')=='completed' and isinstance(time,dict) and
                    calls.finite(time.get('start')) and calls.finite(time.get('end')) and time['end']>=time['start'] and
                    type(tool_state.get('metadata',{}).get('exit')) is int and tool_state['metadata']['exit']==0)
                diagnostics.append({'kind':'exact_read_only_help','part_id':part.get('id'),
                    'native_identity_and_completion_verified':bool(identity and complete),
                    'technical_accepted':False})
                if not identity or not complete:errors.append('bridge_help_missing_successful_primary_native_identity_or_time')
                continue
            args={}; malformed=False
            for index in range(1,len(tokens),2):
                if index+1>=len(tokens) or tokens[index] in args:
                    malformed=True;break
                args[tokens[index]]=tokens[index+1]
            if malformed or any(key not in {'--action','--task','--slot','--session','--claim-id','--plan'} for key in args):
                errors.append('bridge_command_not_exactly_parseable');continue
            action=args.get('--action')
            if action not in {'claim','seal','release'}:continue
            time=tool_state.get('time',{})
            if (not isinstance(info,dict) or info.get('role')!='assistant' or info.get('agent')!=primary_agent or
                not part.get('id') or part.get('messageID')!=info.get('id') or
                part.get('sessionID')!=info.get('sessionID') or tool_state.get('status')!='completed' or
                not isinstance(time,dict) or not calls.finite(time.get('start')) or not calls.finite(time.get('end')) or
                time['end']<time['start']):
                errors.append('bridge_call_missing_completed_primary_identity_or_time');continue
            try:response=json.loads(tool_state.get('output',''))
            except (ValueError,TypeError):
                errors.append('bridge_output_not_exact_json');continue
            if (not isinstance(response,dict) or response.get('format')!='chip-review-stage-bridge-response/v1' or
                response.get('action')!=action or response.get('task_id')!=args.get('--task') or
                response.get('slot')!=args.get('--slot') or
                action in {'claim','release'} and response.get('status')!='recorded'):
                errors.append('bridge_response_not_bound_to_command');continue
            actions.append({'args':args,'response':response,'time':time,'part_id':part['id']})
    receipt_map={}
    for receipt in verified_receipts:
        key=(receipt['task_id'],receipt['slot'])
        if key in receipt_map:raise ValueError('Duplicate verified original stage receipt')
        if receipt['attempt_path']!=binding['slots'].get(key[0],{}).get(key[1]):
            raise ValueError('Verified receipt differs from fixed original attempt')
        receipt_map[key]=receipt
    # Actual write/edit spans are checked against the associated actual task
    # interval, not merely against the owner string in its result envelope.
    for document in owner_exports:
        for message in document.get('messages',[]):
            for part in message.get('parts',[]):
                if part.get('type')=='tool' and part.get('tool') in {'write','edit'}:
                    key=(part.get('sessionID'),part.get('id'))
                    if key in mutations and mutations[key]!=part:
                        errors.append('conflicting_native_writer_parts')
                    mutations[key]=part
    claims=[row['event'] for row in state['events'] if row['event']['action']=='claim']
    releases={(row['event']['task_id'],row['event']['slot']):row['event']
              for row in state['events'] if row['event']['action']=='release'}
    used_actions=set(); used_calls=set(); rows=[]
    for claim in claims:
        owner,slot,token=claim['task_id'],claim['slot'],claim['claim_id']
        key=(owner,slot); row_errors=[]
        def find(action):
            matches=[(i,item) for i,item in enumerate(actions)
                     if item['args'].get('--action')==action and item['args'].get('--task')==owner and
                     item['args'].get('--slot')==slot and
                     (item['response'].get('claim_id')==token if action=='claim'
                      else item['args'].get('--claim-id')==token)]
            if len(matches)!=1:
                row_errors.append('missing_or_duplicate_native_'+action);return None
            index,item=matches[0];used_actions.add(index);return item
        claimed=find('claim')
        preceding=sum(1 for previous in rows if previous['task_id']==owner)
        owned=sorted([(i,item) for i,item in enumerate(native_calls)
                      if item.get('input',{}).get('subagent_type')=='ccr-'+owner],
                     key=lambda pair:pair[1].get('time',{}).get('start') if calls.finite(pair[1].get('time',{}).get('start')) else float('inf'))
        task=owned[preceding] if preceding<len(owned) else None
        if task is None:
            row_errors.append('claimed_stage_has_no_actual_task_call')
        else:
            index,task_state=task;used_calls.add(index)
            time=task_state.get('time',{});session_ids=calls.sessions(task_state)
            session=next(iter(session_ids)) if len(session_ids)==1 else None
            if claimed and (not calls.finite(time.get('start')) or claimed['time']['end']>time['start']):
                row_errors.append('task_started_before_claim_returned')
            context=claim.get('context',{}).get('admission',{})
            if slot!='source' and context.get('session_id')!=session:
                row_errors.append('native_session_differs_from_claim_admission')
            receipt=receipt_map.get(key)
            if receipt:
                sealed=find('seal')
                if (task_state.get('status')!='completed' or not calls.finite(time.get('end')) or
                    sealed and time['end']>sealed['time']['start']):
                    row_errors.append('seal_before_actual_task_return')
                if session!=receipt['session_id'] or sealed and sealed['args'].get('--session')!=session:
                    row_errors.append('receipt_or_seal_not_original_actual_session')
                if sealed and (sealed['response'].get('receipt')!=str(Path(receipt['snapshot_path']).parent/'receipt.json') or
                               sealed['response'].get('retained_result')!=receipt['snapshot_path'] or
                               sealed['response'].get('status')!=receipt['status']):
                    row_errors.append('seal_output_differs_from_verified_receipt')
                attempt={'task_id':owner,'session_id':receipt['session_id'],'path':receipt['attempt_path'],
                         'sha256':receipt['result_sha256']}
                writer=writers.audit(owner_exports,[attempt])
                if not writer['visible_structured_writer_controls_passed']:
                    row_errors.append('native_writer_replay_failed')
                for part_id in writer['attempts'][0]['native_part_ids']:
                    mutation=mutations.get((receipt['session_id'],part_id),{})
                    mt=mutation.get('state',{}).get('time',{})
                    if (not calls.finite(time.get('start')) or not calls.finite(time.get('end')) or
                        not calls.finite(mt.get('start')) or not calls.finite(mt.get('end')) or
                        mt['start']<time['start'] or mt['end']>time['end']):
                        row_errors.append('result_mutation_outside_actual_task_span')
                if key in releases:
                    released=find('release')
                    if released and (not sealed or sealed['time']['end']>released['time']['start']):
                        row_errors.append('release_before_native_seal_return')
                    if releases[key]['receipt_fingerprint']!=receipt['fingerprint']:
                        row_errors.append('release_not_bound_to_verified_receipt')
            else:
                row_errors.append('stage_without_verified_receipt')
                if key in releases:row_errors.append('release_without_verified_receipt')
        rows.append({'task_id':owner,'slot':slot,'claim_id':token,'errors':row_errors})
    if len(used_calls)!=len(native_calls):errors.append('native_task_without_original_stage_claim')
    if len(used_actions)!=len(actions):errors.append('native_bridge_action_without_matching_occupancy_event')
    if any(key not in {(row['task_id'],row['slot']) for row in rows} for key in receipt_map):
        errors.append('verified_receipt_without_original_stage_claim')
    return {'format':'chip-review-native-stage-phase-audit/v1','call_audit':call_check,
            'stages':rows,'errors':errors,'diagnostics':diagnostics,
            'visible_phase_controls_passed':not errors and all(not row['errors'] for row in rows) and bool(rows),
            'all_original_owners_called':call_check['all_original_source_owners_called'],
            'whole_staged_loop_accepted':False,'model_started':False,
            'policy':'Visible native ordering only; caller must verify receipt bytes, proof selection and final report. Not filesystem authentication or technical acceptance.'}
