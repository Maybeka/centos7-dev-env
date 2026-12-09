"""Candidate source/facet shared occupancy state machine.

Pure cooperative bookkeeping: no process starts, automatic expiry, receipt
verification or proof that a native task returned. The eventual bound bridge
must verify those independently before accepting release. Not a paid-run gate.
"""
from __future__ import annotations
import copy
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile
import time
import uuid

import chip_review as review

CAPACITY = 3
SLOTS = ('source', *(f'followup-{i:02}' for i in range(1, 15)), 'corrected')
MAX_EVENTS = 2000
MAX_BYTES = 10 * 1024 * 1024
STATE = 'stage-occupancy.json'
LOCK = '.stage-occupancy.lock'


class OccupancyBusy(ValueError):
    """Transient lock observation failure, never permission to expire a claim."""


def event_limit(binding):
    """Four protocol events per original owner/slot; retain legacy floor.

    Derived from frozen scope, not current model activity or a user-requested
    reset. Byte ceiling, three shared occupancies and sixteen slots stay fixed.
    """
    return max(MAX_EVENTS,len(binding['slots'])*len(SLOTS)*4)


def identity(binding):
    """Include fixed output paths so a different directory cannot reuse state."""
    return review.fingerprint(binding)


def commit_profile(binding):
    if not isinstance(binding,dict):raise ValueError('Original occupancy binding object required')
    if 'continuation_facet_commit_required' in binding and (
            binding['continuation_facet_commit_required'] is not True
            or binding.get('continuation_facet_dispatch_required') is not True
            or binding.get('continuation_facet_required') is not True):
        raise ValueError('Facet commit requires a newly bound dispatch profile')
    return binding.get('continuation_facet_commit_required') is True


def initialize(binding):
    commit_profile(binding)
    if not isinstance(binding, dict) or not binding.get('slots'):
        raise ValueError('Need nonempty original-owner binding')
    if any(tuple(slots) != SLOTS for slots in binding['slots'].values()):
        raise ValueError('Need exactly sixteen ordered original-owner slots')
    if binding.get('continuation_source_required') and binding.get('continuation_facet_required'):
        raise ValueError('Only one continuation execution profile allowed')
    if 'continuation_facet_dispatch_required' in binding and (
            binding['continuation_facet_dispatch_required'] is not True
            or binding.get('continuation_facet_required') is not True):
        raise ValueError('Facet dispatch requires its explicitly fixed facet profile')
    state = {'format': 'chip-review-stage-occupancy/v1',
             'binding_fingerprint': identity(binding), 'capacity': CAPACITY,
             'events': []}
    state['fingerprint'] = review.fingerprint(state)
    return state


def replay(binding, state):
    facet_commit=commit_profile(binding)
    if binding.get('continuation_source_required') and binding.get('continuation_facet_required'):
        raise ValueError('Only one continuation execution profile allowed')
    if 'continuation_facet_dispatch_required' in binding and (
            binding['continuation_facet_dispatch_required'] is not True
            or binding.get('continuation_facet_required') is not True):
        raise ValueError('Facet dispatch requires its explicitly fixed facet profile')
    if (not isinstance(state, dict) or set(state) !=
        {'format', 'binding_fingerprint', 'capacity', 'events', 'fingerprint'} or
        state['format'] != 'chip-review-stage-occupancy/v1' or
        state['binding_fingerprint'] != identity(binding) or
        type(state['capacity']) is not int or state['capacity'] != CAPACITY or
        state['fingerprint'] != review.fingerprint({k: v for k, v in state.items() if k != 'fingerprint'}) or
        not isinstance(state['events'], list) or len(state['events']) > event_limit(binding)):
        raise ValueError('Occupancy binding/content changed; do not reset')
    active, used, released, claim_ids, previous = {}, {}, {}, set(), None
    native, failed, admitted, authorized, handoffs = {}, {}, {}, {}, {}
    success_fingerprints=set();failure_fingerprints=set()
    for index, row in enumerate(state['events']):
        if (not isinstance(row, dict) or set(row) != {'sequence', 'previous', 'event', 'fingerprint'} or
            type(row['sequence']) is not int or row['sequence'] != index or row['previous'] != previous or
            row['fingerprint'] != review.fingerprint({k: v for k, v in row.items() if k != 'fingerprint'})):
            raise ValueError('Occupancy event chain changed')
        event = row['event']
        if not isinstance(event, dict):
            raise ValueError('Invalid occupancy event')
        owner, slot = event.get('task_id'), event.get('slot')
        if owner not in binding['slots'] or slot not in SLOTS:
            raise ValueError('Unknown original owner/slot')
        facet_claim=binding.get('continuation_facet_required') is True
        facet_dispatch=binding.get('continuation_facet_dispatch_required') is True
        facet_value=event.get('context',{}).get('admission',{}) if isinstance(event.get('context',{}),dict) else {}
        if not isinstance(facet_value,dict):facet_value={}
        if facet_claim:
            if slot!='followup-01' or event.get('action') not in (
                    ('claim','authorize-dispatch','bind-native','success-release') if facet_commit else
                    ('claim','authorize-dispatch','bind-native') if facet_dispatch else ('claim',)):
                raise ValueError('Facet continuation is claim-only; no source fabrication, dispatch, binding or completion')
            context=event.get('context',{}) if event.get('action')=='claim' else active.get(owner,{}).get('context',{})
            facet_value=context.get('admission',{}) if isinstance(context,dict) else {}
            if (not isinstance(facet_value,dict) or facet_value.get('format')!=(
                        'ccr-continuation-facet-dispatch-claim/v1' if facet_dispatch else 'ccr-continuation-facet-claim/v1')
                    or facet_value.get('session_id') is not None or facet_value.get('claim_only') is not (not facet_dispatch)
                    or facet_value.get('new_native_session_required') is not True
                    or facet_value.get('fresh_whole_owner_read_required') is not True
                    or not facet_value.get('assigned_pending_work_ids')
                    or not isinstance(context.get('plan_path'),str)
                    or any(not isinstance(context.get(key),str) or not re.fullmatch(r'[0-9a-f]{64}',context[key])
                           for key in ('plan_sha256','handoff_sha256'))
                    or not isinstance(context.get('handoff_path'),str)):
                raise ValueError('Facet continuation requires its explicit new-session handoff/plan context')
        elif facet_value.get('format') in ('ccr-continuation-facet-claim/v1','ccr-continuation-facet-dispatch-claim/v1'):
            raise ValueError('Facet continuation context cannot be used in a normal/source ledger')
        if binding.get('continuation_source_required') and slot!='source':
            raise ValueError('Source-only continuation cannot migrate facet or corrected stages')
        if event.get('action') == 'claim':
            if binding.get('continuation_source_required') and (slot!='source' or
                    event.get('context',{}).get('admission',{}).get('format')!='ccr-continuation-source-claim/v1'):
                raise ValueError('Source-only continuation requires its independently audited source claim')
            if (set(event) not in ({'action', 'task_id', 'slot', 'claim_id'},
                                  {'action', 'task_id', 'slot', 'claim_id', 'context'}) or
                not isinstance(event['claim_id'], str) or
                not re.fullmatch(r'[0-9a-f]{32}', event['claim_id']) or
                event['claim_id'] in claim_ids or owner in active or owner in failed or len(active) >= CAPACITY or
                slot in used.get(owner, set())):
                raise ValueError('Repeated claim/slot or shared capacity exceeded')
            if 'context' in event:
                context=event['context']
                if (not isinstance(context,dict) or context.get('format')!='chip-review-stage-claim-context/v1' or
                    context.get('fingerprint')!=review.fingerprint({k:v for k,v in context.items() if k!='fingerprint'}) or
                    not isinstance(context.get('admission'),dict) or
                    context['admission'].get('task_id')!=owner or context['admission'].get('slot')!=slot or
                    context['admission'].get('fingerprint')!=review.fingerprint({k:v for k,v in context['admission'].items() if k!='fingerprint'})):
                    raise ValueError('Claim admission context differs from original owner/slot/content')
            prior = used.get(owner, set())
            if slot == 'source' and prior:
                raise ValueError('Source must be first')
            if slot != 'source' and not facet_claim:
                if 'source' not in prior:
                    raise ValueError('Source required; corrected is terminal')
                recovered='corrected' in prior
                if recovered:
                    proof=next((item for item in admitted.values() if item['task_id']==owner and item['slot']=='corrected'),None)
                    value=event.get('context',{}).get('admission',{})
                    if (not slot.startswith('followup-') or proof is None or not binding.get('native_server')
                        or value.get('format')!='chip-review-stage-facet-admission/v1'
                        or value.get('source_recovery_admission_fingerprint')!=proof['admission_fingerprint']
                        or value.get('session_id')!=native[proof['claim_id']]['child_id']):
                        raise ValueError('Corrected is terminal without original native recovery/facet context')
                if slot.startswith('followup-'):
                    number = int(slot[-2:])
                    expected = {'source', *(f'followup-{i:02}' for i in range(1, number))}
                    if recovered:
                        expected.add('corrected')
                        previous_slot='corrected' if number==1 else f'followup-{number-1:02}'
                        if (value.get('selected_receipt_fingerprint')!=released.get((owner,previous_slot)) or
                            not any(item['task_id']==owner and item['slot']==previous_slot for item in admitted.values())):
                            raise ValueError('Recovered facet predecessor needs its exact native success admission')
                    if prior != expected:
                        raise ValueError('Follow-up slots must be contiguous')
            if facet_claim and prior:
                raise ValueError('One first-facet claim per inherited owner; no implicit restart')
            used.setdefault(owner, set()).add(slot)
            active[owner] = event
            claim_ids.add(event['claim_id'])
        elif event.get('action') == 'correction-handoff':
            context=event.get('context',{})
            if not isinstance(context,dict) or not isinstance(context.get('admission'),dict):
                raise ValueError('Correction handoff context/admission must be objects')
            admission=context['admission']
            source_token=event.get('source_claim_id');source_native=native.get(source_token)
            if (set(event)!={'action','task_id','slot','claim_id','source_claim_id','receipt_fingerprint','evidence_fingerprint','context'}
                or slot!='corrected' or owner not in active or active[owner]['slot']!='source'
                or active[owner]['claim_id']!=source_token or source_native is None or source_native['task_id']!=owner
                or used.get(owner)!={'source'} or source_token in handoffs or owner in failed
                or not isinstance(event['claim_id'],str) or not re.fullmatch(r'[0-9a-f]{32}',event['claim_id'])
                or event['claim_id'] in claim_ids
                or any(not isinstance(event[key],str) or not re.fullmatch(r'[0-9a-f]{64}',event[key]) for key in ('receipt_fingerprint','evidence_fingerprint'))
                or context.get('format')!='chip-review-stage-claim-context/v1'
                or context.get('fingerprint')!=review.fingerprint({k:v for k,v in context.items() if k!='fingerprint'})
                or admission.get('format')!='chip-review-stage-correction-admission/v1'
                or admission.get('task_id')!=owner or admission.get('slot')!='corrected'
                or admission.get('session_id')!=source_native['child_id']
                or admission.get('selected_receipt_fingerprint')!=event['receipt_fingerprint']
                or admission.get('correction_evidence_fingerprint')!=event['evidence_fingerprint']
                or admission.get('native_return_and_writer_audited') is not True
                or admission.get('original_whole_read_established') is not True or not admission.get('structural_errors')
                or admission.get('fingerprint')!=review.fingerprint({k:v for k,v in admission.items() if k!='fingerprint'})):
                raise ValueError('Correction handoff requires one original source claim, evidence and same-session admission')
            handoffs[source_token]=event
            active[owner]={'action':'claim','task_id':owner,'slot':'corrected','claim_id':event['claim_id'],'context':context}
            used[owner].add('corrected');claim_ids.add(event['claim_id'])
        elif event.get('action') == 'authorize-dispatch':
            if active.get(owner,{}).get('context',{}).get('admission',{}).get('format')=='ccr-continuation-source-reservation/v1':
                raise ValueError('Continuation source reservation is not model dispatch authority')
            admission=active.get(owner,{}).get('context',{}).get('admission',{})
            continuing=admission.get('format')=='ccr-continuation-source-claim/v1'
            if facet_dispatch:
                forbidden=event.get('forbidden_historical_session_ids')
                if (event.get('continuation_admission_fingerprint')!=admission.get('fingerprint')
                        or not isinstance(event.get('facet_precondition_fingerprint'),str)
                        or not re.fullmatch(r'[0-9a-f]{64}',event['facet_precondition_fingerprint'])
                        or not isinstance(forbidden,list)
                        or any(not isinstance(sid,str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',sid) for sid in forbidden)
                        or forbidden!=sorted(set(forbidden))):
                    raise ValueError('Facet dispatch requires original admission and fresh session exclusion audit')
            if binding.get('continuation_source_required') and not continuing:
                raise ValueError('Source continuation authorization requires its own audited claim')
            if (continuing and event.get('continuation_admission_fingerprint')!=admission.get('fingerprint')):
                raise ValueError('Source continuation authorization lost its original audited claim')
            if (set(event)!=({'action','task_id','slot','claim_id','parent_id','invocation'} |
                    ({'continuation_admission_fingerprint'} if continuing else set()) |
                    ({'continuation_admission_fingerprint','facet_precondition_fingerprint',
                      'forbidden_historical_session_ids'} if facet_dispatch else set())) or
                owner not in active or active[owner]['slot']!=slot or
                active[owner]['claim_id']!=event['claim_id'] or event['claim_id'] in authorized or
                not isinstance(event['parent_id'],str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',event['parent_id']) or
                not isinstance(event['invocation'],str) or not re.fullmatch(r'[^/\s]+/[^/\s]+',event['invocation']) or
                any(row['parent_id']!=event['parent_id'] for row in authorized.values()) or
                any(row['parent_id']==event['parent_id'] and row['invocation']==event['invocation'] for row in authorized.values())):
                raise ValueError('Dispatch authorization requires unique matching active source claim')
            if slot=='corrected' and not any(item['claim_id']==event['claim_id'] for item in handoffs.values()):
                raise ValueError('Corrected dispatch requires original atomic handoff')
            if slot.startswith('followup-') and not facet_dispatch:
                context=active[owner].get('context',{});value=context.get('admission',{})
                number=int(slot[-2:])
                predecessor=('corrected' if 'corrected' in used[owner] else 'source') if number==1 else f'followup-{number-1:02}'
                proof=next((item for item in admitted.values() if item['task_id']==owner and item['slot']==predecessor),None)
                if (proof is None or value.get('format')!='chip-review-stage-facet-admission/v1'
                    or value.get('selected_receipt_fingerprint')!=proof['receipt_fingerprint']
                    or value.get('session_id')!=native[proof['claim_id']]['child_id']
                    or event['parent_id']!=native[proof['claim_id']]['parent_id']
                    or not isinstance(context.get('plan_path'),str)
                    or not isinstance(context.get('plan_sha256'),str)
                    or not re.fullmatch(r'[0-9a-f]{64}',context['plan_sha256'])):
                    raise ValueError('Facet dispatch needs fixed plan and exact native predecessor admission')
            authorized[event['claim_id']]=event
        elif event.get('action') == 'bind-native':
            if (set(event) != {'action', 'task_id', 'slot', 'claim_id', 'parent_id', 'child_id', 'invocation'} or
                owner not in active or active[owner]['slot'] != slot or
                active[owner]['claim_id'] != event['claim_id'] or event['claim_id'] in native or
                any(not isinstance(event[key], str) or not re.fullmatch(r'ses_[A-Za-z0-9]+', event[key])
                    for key in ('parent_id', 'child_id')) or event['parent_id'] == event['child_id'] or
                not isinstance(event['invocation'], str) or not re.fullmatch(r'[^/\s]+/[^/\s]+', event['invocation'])):
                raise ValueError('Native invocation binding must match a unique active claim')
            authorization=authorized.get(event['claim_id'])
            if facet_dispatch and (authorization is None or
                    event['child_id'] in authorization['forbidden_historical_session_ids']):
                raise ValueError('New facet child cannot reuse any bound historical session')
            if (binding.get('dispatch_gate_required') and authorization is None or
                authorization is not None and (authorization['parent_id']!=event['parent_id'] or
                                                authorization['invocation']!=event['invocation'])):
                raise ValueError('Native invocation differs from original dispatch authorization')
            prior = list(native.values())
            expected_session = active[owner].get('context', {}).get('admission', {}).get('session_id')
            if (expected_session is not None and expected_session != event['child_id'] or
                any(row['parent_id'] == event['parent_id'] and row['invocation'] == event['invocation'] for row in prior) or
                any(row['task_id'] == owner and (row['child_id'] != event['child_id'] or
                    row['parent_id'] != event['parent_id']) for row in prior) or
                any(row['task_id'] != owner and row['child_id'] == event['child_id'] for row in prior)):
                raise ValueError('Native invocation duplicate or owner/session continuity changed')
            native[event['claim_id']] = event
        elif event.get('action') in ('fail-release','review-failure-release'):
            keys={'action', 'task_id', 'slot', 'claim_id', 'failure_fingerprint'}
            if event['action']=='review-failure-release':keys.add('receipt_fingerprint')
            if (set(event) != keys or
                owner not in active or active[owner]['slot'] != slot or
                active[owner]['claim_id'] != event['claim_id'] or event['claim_id'] not in native or
                not isinstance(event['failure_fingerprint'], str) or
                not re.fullmatch(r'[0-9a-f]{64}', event['failure_fingerprint']) or
                event['failure_fingerprint'] in failure_fingerprints or
                event['action']=='review-failure-release' and (slot!='source' or
                    not isinstance(event['receipt_fingerprint'],str) or not re.fullmatch(r'[0-9a-f]{64}',event['receipt_fingerprint']))):
                raise ValueError('Failed release requires matching active bound invocation and custody')
            failed[owner] = event
            failure_fingerprints.add(event['failure_fingerprint'])
            del active[owner]
        elif event.get('action') == 'success-release':
            if (set(event) != {'action', 'task_id', 'slot', 'claim_id', 'receipt_fingerprint', 'admission_fingerprint'} or
                owner not in active or active[owner]['slot'] != slot or
                active[owner]['claim_id'] != event['claim_id'] or event['claim_id'] not in native or
                slot=='corrected' and not any(item['claim_id']==event['claim_id'] for item in handoffs.values()) or
                any(not isinstance(event[key],str) or not re.fullmatch(r'[0-9a-f]{64}',event[key])
                    for key in ('receipt_fingerprint','admission_fingerprint')) or
                event['admission_fingerprint'] in success_fingerprints):
                raise ValueError('Successful native release needs active bound source claim, receipt and admission')
            released[(owner,slot)] = event['receipt_fingerprint']
            admitted[event['claim_id']] = event
            success_fingerprints.add(event['admission_fingerprint'])
            del active[owner]
        elif event.get('action') == 'release':
            if (set(event) != {'action', 'task_id', 'slot', 'claim_id', 'receipt_fingerprint'} or
                owner not in active or active[owner]['slot'] != slot or
                active[owner]['claim_id'] != event['claim_id'] or event['claim_id'] in native or event['claim_id'] in authorized or
                any(item['claim_id']==event['claim_id'] for item in handoffs.values()) or
                not isinstance(event['receipt_fingerprint'], str) or
                not re.fullmatch(r'[0-9a-f]{64}', event['receipt_fingerprint'])):
                raise ValueError('Release must match active original owner/slot and receipt')
            released[(owner, slot)] = event['receipt_fingerprint']
            del active[owner]
        else:
            raise ValueError('Unknown occupancy event')
        previous = row['fingerprint']
    return {'active': active, 'used': used, 'released': released,
            'native_invocations': native, 'failed': failed, 'native_admissions': admitted,
            'dispatch_authorizations': authorized,'correction_handoffs':handoffs}


def append(binding, state, event):
    replay(binding, state)
    if len(state['events']) >= event_limit(binding):
        raise ValueError('Occupancy history full; retain it without truncation')
    updated = copy.deepcopy(state)
    row = {'sequence': len(updated['events']),
           'previous': updated['events'][-1]['fingerprint'] if updated['events'] else None,
           'event': copy.deepcopy(event)}
    row['fingerprint'] = review.fingerprint(row)
    updated['events'].append(row)
    updated['fingerprint'] = review.fingerprint({k: v for k, v in updated.items() if k != 'fingerprint'})
    replay(binding, updated)
    return updated


def claim(binding, state, owner, slot, context=None):
    event = {'action': 'claim', 'task_id': owner, 'slot': slot, 'claim_id': uuid.uuid4().hex}
    if context is not None:event['context']=copy.deepcopy(context)
    return append(binding, state, event), event['claim_id']


def release(binding, state, owner, slot, claim_id, receipt_fingerprint):
    return append(binding, state, {'action': 'release', 'task_id': owner, 'slot': slot,
                                  'claim_id': claim_id, 'receipt_fingerprint': receipt_fingerprint})


def persist(directory, state):
    """Atomic replacement under the caller's held cooperative lock."""
    import staged_receipt as receipts
    raw = (json.dumps(state, ensure_ascii=False, indent=2) + '\n').encode()
    if len(raw) > MAX_BYTES:
        raise ValueError('Occupancy exceeds 10 MiB; do not truncate')
    target = directory / STATE
    if target.exists() or target.is_symlink():
        receipts.ordinary(target)
    fd, name = tempfile.mkstemp(prefix='.stage-occupancy-new-', dir=directory)
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        if temporary.exists():
            temporary.unlink()


def transaction(binding, action, *, owner=None, slot=None, token=None,
                receipt_fingerprint=None, guard=None, lock_timeout=5.0):
    """Operate only at the fixed binding['occupancy'] directory.

    guard, if supplied, runs while locked and must independently validate the
    owner/session/plan/receipt/native return. This low-level function alone is
    not permission to dispatch or release native tasks. No implicit init/reset.
    """
    import staged_receipt as receipts
    if action not in {'init', 'status', 'claim', 'release', 'transition'}:
        raise ValueError('Unknown occupancy transaction')
    if (action in {'init', 'status', 'transition'} and any(value is not None for value in (owner, slot, token, receipt_fingerprint)) or
        action == 'claim' and (owner is None or slot is None or token is not None or receipt_fingerprint is not None) or
        action == 'release' and any(value is None for value in (owner, slot, token, receipt_fingerprint))):
        raise ValueError('Occupancy arguments do not match action')
    if action == 'transition' and guard is None:
        raise ValueError('Supervisor transition requires an independent locked guard')
    if type(lock_timeout) not in {int, float} or not 0 < lock_timeout <= 60:
        raise ValueError('Lock timeout must be positive and at most 60 seconds')
    directory = receipts.directory(binding['occupancy'])
    lock = directory / LOCK
    if action == 'init':
        if any(directory.iterdir()):
            raise ValueError('Occupancy init requires empty fixed directory; no reset')
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    else:
        flags = os.O_RDWR | os.O_NOFOLLOW
    fd = os.open(lock, flags, 0o600)
    try:
        receipts.ordinary(lock)
        deadline = time.monotonic() + lock_timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise OccupancyBusy('Occupancy lock timeout; no bypass or expiry')
                time.sleep(min(0.05, remaining))
        if os.fstat(fd).st_ino != lock.stat().st_ino:
            raise ValueError('Occupancy lock replaced; stop')
        target = directory / STATE
        if action == 'init':
            if any(path.name != LOCK for path in directory.iterdir()):
                raise ValueError('Occupancy init raced with existing contents')
            state = initialize(binding)
        else:
            with receipts.ordinary(target).open('rb') as stream:
                raw = stream.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError('Occupancy exceeds 10 MiB; retain it')
            try:
                state = json.loads(raw)
            except ValueError as error:
                raise ValueError('Occupancy JSON invalid; no reset') from error
            replay(binding, state)
        context = guard(binding, action, copy.deepcopy(state), owner, slot, token, receipt_fingerprint) if guard is not None else None
        new_token = None
        if action == 'claim':
            state, new_token = claim(binding, state, owner, slot, context)
        elif action == 'release':
            state = release(binding, state, owner, slot, token, receipt_fingerprint)
        elif action == 'transition':
            replay(binding, context)
            if (len(context['events']) != len(state['events']) + 1 or
                context['events'][:-1] != state['events'] or
                context['events'][-1]['event'].get('action') not in {'correction-handoff','authorize-dispatch','bind-native', 'fail-release', 'review-failure-release','success-release'}):
                raise ValueError('Supervisor transition must append one native/failure event without rewriting history')
            state = context
        if action != 'status':
            persist(directory, state)
        return {'state': state, 'new_claim_id': new_token,
                'active': replay(binding, state)['active'],
                'model_started': False, 'native_loop_accepted': False}
    finally:
        os.close(fd)
