"""Supervisor-only native invocation binding and failed occupancy release.

No dispatch, automatic retry, review receipt, or technical acceptance. The host
adapter must serialize dispatch/capture/release and forbid direct child resume.
Typed retained terminal traces are evidence of that invocation, not proof that
another writer has not subsequently resumed it.
"""
import chip_review as review
import native_failure_custody as custody
import staged_occupancy as occupancy
from pathlib import Path
import copy


def verify_retained(binding,state,directory):
    """Recheck failed release content after host shutdown, without releasing.

    Verifies original invocation/claim and terminal evidence against the event
    prefix. Does not authenticate the historical live API or current liveness.
    """
    occupancy.replay(binding,state)
    record=custody.verify(directory,binding['manifest_sha256'])
    fingerprint=review.fingerprint(record)
    positions=[i for i,row in enumerate(state['events'])
               if row['event'].get('action')=='fail-release'
               and row['event'].get('failure_fingerprint')==fingerprint]
    if len(positions)!=1:raise ValueError('Failure custody requires one original failed release event')
    index=positions[0];event=state['events'][index]['event']
    prefix=copy.deepcopy(state);prefix['events']=prefix['events'][:index]
    prefix['fingerprint']=review.fingerprint({k:v for k,v in prefix.items() if k!='fingerprint'})
    replay=occupancy.replay(binding,prefix)
    native=replay['native_invocations'].get(event['claim_id'])
    active=replay['active'].get(event['task_id'])
    if (native is None or active is None or active['claim_id']!=event['claim_id']
            or native['task_id']!=record['task_id'] or event['task_id']!=record['task_id']
            or native['slot']!=event['slot'] or active['slot']!=event['slot']
            or native['invocation']!=record['invocation'] or native['parent_id']!=record['parent_id']
            or native['child_id']!=record['closure']['child_id']):
        raise ValueError('Retained failure differs from original active native claim')
    return {'format':'ccr-native-failed-release-verification/v1','task_id':record['task_id'],
            'slot':event['slot'],'failure_fingerprint':fingerprint,'retained_content_verified':True,
            'current_process_liveness_verified':False,'historical_api_authenticity_proven':False,
            'technical_accepted':False,'review_receipt_created':False,'whole_staged_loop_accepted':False}


def audit_retained(binding,state,paths):
    import native_event_coverage as coverage
    replay=occupancy.replay(binding,state)
    events=[event for event in replay['failed'].values() if event['action']=='fail-release']
    indexed,errors=coverage.index(events,'failure_fingerprint','native failure')
    expected=set(indexed);verified=[];seen=set()
    for path in paths:
        try:
            path=Path(path)
            if path.name!='failure.json':raise ValueError('Original failure.json custody record required')
            result=verify_retained(binding,state,path.parent)
            fingerprint=coverage.match(indexed,'failure_fingerprint',result)
            if fingerprint in seen:raise ValueError('Duplicate native failure supplied')
            seen.add(fingerprint);verified.append(result)
        except (ValueError,OSError,KeyError,TypeError,review.ReviewError) as error:
            errors.append({'path':str(path),'error':str(error)})
    missing=sorted(expected-seen)
    return {'format':'ccr-native-failed-release-audit/v1','native_failure_event_count':len(events),
            'verified_count':len(verified),'verified':verified,'missing_failure_fingerprints':missing,'errors':errors,
            'all_native_failures_verified':not missing and not errors and seen==expected,
            'technical_accepted':False,'whole_staged_loop_accepted':False}


def observed_event(owner,slot,claim_id,invocation,parent,child):
    """Derive only from original captured parent/child exports, not hook flags."""
    pid = parent.get('info', {}).get('id')
    sid = child.get('info', {}).get('id')
    if (child.get('info', {}).get('parentID') != pid or
        child.get('info', {}).get('agent') != 'ccr-' + owner):
        raise ValueError('Actual native parent/owner identity required')
    v1=any(isinstance(message,dict) and 'info' in message for message in parent.get('messages',[]))
    if v1:
        parts=[part for message in parent.get('messages',[]) for part in message.get('parts',[])
            if str(message.get('info',{}).get('id'))+'/'+str(part.get('id'))==invocation
            and part.get('type')=='tool' and part.get('tool')=='task']
        agent_field='subagent_type';session_field='sessionId'
    else:
        parts = [part for message in parent.get('messages', []) for part in message.get('content', [])
                 if str(message.get('id')) + '/' + str(part.get('id')) == invocation and
                 part.get('type') == 'tool' and part.get('name') == 'subagent']
        agent_field='agent';session_field='sessionID'
    if (len(parts) != 1 or parts[0].get('state', {}).get('input', {}).get(agent_field) != 'ccr-' + owner or
        parts[0]['state'].get('metadata', {}).get(session_field) != sid or
        v1 and parts[0]['state'].get('metadata',{}).get('parentSessionId')!=pid):
        raise ValueError('Captured native dispatch differs from claimed owner/session')
    event = {'action': 'bind-native', 'task_id': owner, 'slot': slot, 'claim_id': claim_id,
             'parent_id': pid, 'child_id': sid, 'invocation': invocation}
    return event


def register(binding, owner, slot, claim_id, invocation, parent, child):
    """Associate the supervisor's active claim with a captured native dispatch."""
    event=observed_event(owner,slot,claim_id,invocation,parent,child)
    def guarded(_binding, _action, state, *_args):
        return occupancy.append(binding, state, event)
    occupancy.transaction(binding, 'transition', guard=guarded)
    return event


def verify_registered(binding,owner,slot,claim_id,invocation,parent,child):
    """Adopt a prior hook binding only after independent raw-export replay."""
    expected=observed_event(owner,slot,claim_id,invocation,parent,child)
    def guarded(_binding,_action,state,*_args):
        replay=occupancy.replay(binding,state);active=replay['active'].get(owner)
        if (active is None or active['slot']!=slot or active['claim_id']!=claim_id
                or replay['native_invocations'].get(claim_id)!=expected):
            raise ValueError('Hook binding differs from original active claim or captured native exports')
    occupancy.transaction(binding,'status',guard=guarded)
    return expected


def release(binding, directory, expected_manifest_sha256, *, owner, slot, claim_id, host):
    """Recompute custody while holding the same occupancy lock, then quarantine.

    The failed owner cannot continue or restart in this run. Other original
    owners may use the freed capacity; the failed scope stays incomplete.
    """
    result = []
    def guarded(_binding, _action, state, *_args):
        if not binding.get('native_server') or binding['native_server'] != host.binding:
            raise ValueError('Failure release requires the original pinned owned host')
        if binding.get('manifest_sha256') != expected_manifest_sha256:
            raise ValueError('Failure release manifest differs from original occupancy binding')
        record = custody.verify(directory, expected_manifest_sha256)
        replay = occupancy.replay(binding, state)
        native = replay['native_invocations'].get(claim_id)
        if (native is None or record['task_id'] != owner or native['task_id'] != owner or
            native['slot'] != slot or native['invocation'] != record['invocation'] or
            native['parent_id'] != record['parent_id'] or
            native['child_id'] != record['closure']['child_id']):
            raise ValueError('Failed custody does not match the persisted active invocation')
        observed=host.require_child_inactive(native['parent_id'],owner,native['child_id'])
        if observed != {'parent_id':native['parent_id'],'owner_id':owner,'child_id':native['child_id'],
                        'inactive_observed':True,'technical_accepted':False}:
            raise ValueError('Fresh native inactivity check did not match the persisted claim')
        # Recheck immutable evidence after the bounded native API observations.
        if custody.verify(directory,expected_manifest_sha256)!=record:
            raise ValueError('Failure custody changed during live native check')
        event = {'action': 'fail-release', 'task_id': owner, 'slot': slot,
                 'claim_id': claim_id, 'failure_fingerprint': review.fingerprint(record)}
        updated = occupancy.append(binding, state, event)
        result.append({'task_id': owner, 'slot': slot, 'failure_fingerprint': event['failure_fingerprint'],
                       'active_owner_count': len(occupancy.replay(binding, updated)['active']),
                       'review_status': 'incomplete', 'failed_owner_quarantined': True,
                       'technical_accepted': False, 'review_receipt_created': False})
        return updated
    occupancy.transaction(binding, 'transition', guard=guarded)
    return result[0]
