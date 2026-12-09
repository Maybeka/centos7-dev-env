"""Preserve original-owner attempts and their actual native read proofs.

No model requests. These are local content-consistency receipts, not signatures,
technical review acceptance, native call/claim auditing or an OS sandbox.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
import uuid

import chip_review as review
import native_delivery as delivery
import read_proof
import staged_retention

MAX_RESULT = 8 * 1024 * 1024


def ordinary(path):
    path = Path(path)
    if any(parent.is_symlink() for parent in (path,*path.parents)):
        raise ValueError('Receipt path/parents must not be symlinks')
    mode = path.lstat()
    if not stat.S_ISREG(mode.st_mode) or mode.st_nlink != 1:
        raise ValueError('Receipt/input must be a regular single-link file')
    return path


def directory(path):
    path = Path(path)
    if not path.is_absolute() or path.resolve()!=path or not path.is_dir() or any(
            part.is_symlink() for part in (path,*path.parents)):
        raise ValueError('Bound receipt directory must be an existing resolved non-link directory')
    return path


def bounded_result(path):
    with ordinary(path).open('rb') as stream:
        value = stream.read(MAX_RESULT+1)
    if len(value)>MAX_RESULT:
        raise ValueError('Owner result exceeds 8 MiB; retain original without truncation')
    return value


def layout(binding,manifest):
    root = directory(binding['output'])
    work = directory(binding['delivery']['work'])
    if root.is_relative_to(Path(manifest['snapshot']['root']).resolve()) or not root.is_relative_to(work/'output'):
        raise ValueError('Receipt directory must be outside frozen source and inside bound work output')
    owners = {task['id']:task['fingerprint'] for task in manifest['tasks']}
    if set(binding['slots'])!=set(binding['delivery']['task_fingerprints']):
        raise ValueError('Receipt slots must cover exactly the bound original owners')
    all_paths = set()
    for owner,slots in binding['slots'].items():
        expected = ['source',*[f'followup-{i:02}' for i in range(1,15)],'corrected']
        if list(slots)!=expected or owners.get(owner)!=binding['delivery']['task_fingerprints'].get(owner):
            raise ValueError('Receipt stage slots/owner fingerprints differ from original scope')
        paths = [Path(value) for value in slots.values()]
        if len(set(paths))!=16 or any(not path.is_absolute() or path.resolve()!=path or
                not path.is_relative_to(work/'output/attempts') for path in paths):
            raise ValueError('Attempt paths must be unique and fixed inside original work attempts')
        if all_paths.intersection(paths):
            raise ValueError('Different original owners cannot share attempt paths')
        all_paths.update(paths)
        for path in paths:
            if any(parent.is_symlink() for parent in (path,*path.parents)):
                raise ValueError('Owner attempts cannot contain runtime links')
    return root


def verify_receipt(binding,path,manifest=None,*,compare_live=True):
    manifest = manifest or review.load_json(Path(binding['delivery']['tasks']))
    if delivery.digest(binding['delivery']['tasks'])!=binding['delivery']['tasks_sha256']:
        raise ValueError('Original manifest changed')
    root = layout(binding,manifest)
    path = ordinary(path)
    if path.name!='receipt.json' or path.parent.parent!=root:
        raise ValueError('Receipt is outside fixed receipt directory')
    receipt = review.load_json(path)
    if isinstance(receipt,dict) and receipt.get('format')=='chip-review-cross-attempt-facet-receipt/v1':
        from native_continuation_facet_receipt import verify
        return verify(binding,path,manifest,compare_live=compare_live)
    if (not isinstance(receipt,dict) or receipt.get('format')!='chip-review-stage-receipt/v1' or
        receipt.get('fingerprint')!=review.fingerprint({k:v for k,v in receipt.items() if k!='fingerprint'})):
        raise ValueError('Receipt format/content fingerprint mismatch')
    owner,slot = receipt.get('task_id'),receipt.get('slot')
    if (owner not in binding['slots'] or slot not in binding['slots'][owner] or
        receipt.get('manifest_fingerprint')!=manifest['fingerprint'] or
        receipt.get('task_fingerprint')!=binding['delivery']['task_fingerprints'][owner] or
        receipt.get('attempt_path')!=binding['slots'][owner][slot] or
        receipt.get('snapshot_path')!=str(path.parent/'result.json') or
        not re.fullmatch(r'ses_[A-Za-z0-9]+',receipt.get('session_id','')) or
        receipt.get('model_started') is not False):
        raise ValueError('Receipt original owner/stage/session binding mismatch')
    ordinary(receipt['snapshot_path'])
    if receipt.get('status') not in {'recorded','failed'} or not isinstance(receipt.get('errors'),list):
        raise ValueError('Receipt status/error declaration invalid')
    if delivery.digest(receipt['snapshot_path'])!=receipt.get('result_sha256'):
        raise ValueError('Retained owner attempt changed')
    if compare_live and delivery.digest(ordinary(receipt['attempt_path']))!=receipt['result_sha256']:
        raise ValueError('Original owner attempt overwritten after receipt')
    if 'capture_input' in receipt:
        index=receipt['capture_input']
        if not isinstance(index,dict) or set(index)!={'input.json','result.json','capture.json'}:
            raise ValueError('Prepared capture index differs')
        parent=None
        for name,item in index.items():
            if not isinstance(item,dict) or set(item)!={'path','sha256'}:
                raise ValueError('Prepared capture index invalid')
            artifact=ordinary(item['path'])
            if artifact.name!=name or delivery.digest(artifact)!=item['sha256']:
                raise ValueError('Prepared capture artifact changed')
            if parent is not None and artifact.parent!=parent:
                raise ValueError('Prepared capture artifacts have different directories')
            parent=artifact.parent
        descriptor,raw,captured,computed=capture_input(binding,manifest,parent)
        if (computed!=index or descriptor.get('task_id')!=owner or descriptor.get('slot')!=slot or
            descriptor.get('session_id')!=receipt['session_id'] or
            descriptor.get('task_fingerprint')!=receipt['task_fingerprint'] or
            descriptor.get('source_path')!=receipt['attempt_path'] or
            hashlib.sha256(raw).hexdigest()!=receipt['result_sha256'] or
            'delivery' in receipt and captured.get('result')!=receipt['delivery']):
            raise ValueError('Prepared capture does not match original sealed stage')
    result = receipt.get('delivery')
    proofs = []
    if result is not None:
        if (not isinstance(result,dict) or result.get('task_id')!=owner or
            result.get('session_id')!=receipt['session_id'] or result.get('model_started') is not False):
            raise ValueError('Receipt delivery owner/session mismatch')
        if 'proof' in result:
            proof_path = ordinary(result['proof'])
            export_path = ordinary(result['session_export'])
            delivery_root = directory(binding['delivery']['output'])
            if proof_path.parent.parent!=delivery_root or export_path.parent!=proof_path.parent:
                raise ValueError('Receipt proof/export outside fixed delivery directory')
            if delivery.digest(proof_path)!=result['proof_sha256'] or delivery.digest(export_path)!=result['session_export_sha256']:
                raise ValueError('Receipt proof/export changed')
            if review.load_json(ordinary(proof_path.parent/'attempt.json'))!=result:
                raise ValueError('Receipt delivery differs from retained native capture attempt')
            proof = read_proof.build_proof(manifest,owner,[export_path])
            if proof!=review.load_json(proof_path) or proof['owner_sessions']!=[receipt['session_id']]:
                raise ValueError('Receipt proof is not recomputed from this actual owner export')
            if proof['whole_task_delivered']!=result.get('whole_task_delivered'):
                raise ValueError('Receipt delivery status differs from actual raw source evidence')
            proofs = [proof]
    if receipt['status']=='recorded':
        document = review.load_json(Path(receipt['snapshot_path']))
        if (not isinstance(document,dict) or document.get('format')!='chip-review-task-result/v2' or
            document.get('task_id')!=owner or receipt['errors']):
            raise ValueError('Recorded receipt is not a bound valid original-owner v2 envelope')
        ledger = review.completion_ledger(manifest,[document],proofs,True)
        own = next(row for row in ledger['tasks'] if row['task_id']==owner)
        if own['status']=='invalid' or ledger['invalid_results'] or own['status']!=receipt.get('completion_status'):
            raise ValueError('Recorded receipt differs from recomputed independent completion')
    return receipt


def owner_order(rows,slots):
    """Order verified captured receipts by original predecessor, not slot names.

    Legacy receipts retain their original terminal-correction interpretation.
    This helper grants no dispatch, correction acceptance or occupancy release.
    Callers must verify each receipt/capture before trusting these pointers.
    """
    if not rows:return []
    by_slot={row['slot']:row for row in rows}
    if len(by_slot)!=len(rows):raise ValueError('Duplicate sealed owner stage')
    if not all('capture_input' in row for row in rows):
        return [by_slot[slot] for slot in slots if slot in by_slot]
    by_fp={row['fingerprint']:row for row in rows}
    if len(by_fp)!=len(rows):raise ValueError('Repeated receipt fingerprint')
    successor={}
    for row in rows:
        bound_input=row['capture_input']['input.json']
        raw=bounded_result(bound_input['path'])
        if hashlib.sha256(raw).hexdigest()!=bound_input['sha256']:
            raise ValueError('Captured receipt predecessor descriptor changed')
        descriptor=json.loads(raw)
        if not isinstance(descriptor,dict):raise ValueError('Captured receipt predecessor descriptor invalid')
        previous=descriptor.get('previous_receipt_fingerprint')
        if previous is not None and (not isinstance(previous,str) or not re.fullmatch(r'[0-9a-f]{64}',previous)):
            raise ValueError('Captured receipt predecessor fingerprint invalid')
        if previous is not None and previous not in by_fp:
            raise ValueError('Captured receipt predecessor is outside original owner history')
        if previous in successor:
            raise ValueError('Captured receipt history branches; cannot select one attempt')
        successor[previous]=row
    result=[];previous=None;seen=set();followup=0
    while previous in successor:
        row=successor[previous]
        if row['fingerprint'] in seen:raise ValueError('Captured receipt predecessor cycle')
        if not result and row['slot']!='source':raise ValueError('Captured receipt source must be first')
        if result and row['slot']=='source':raise ValueError('Captured receipt source repeated')
        if row['slot'].startswith('followup-'):
            followup+=1
            if row['slot']!=f'followup-{followup:02}':
                raise ValueError('Captured follow-up order must be contiguous')
        seen.add(row['fingerprint']);result.append(row);previous=row['fingerprint']
    if len(result)!=len(rows):raise ValueError('Captured receipt history disconnected or cyclic')
    return result


def inventory(binding,manifest,*,compare_live=True):
    root = layout(binding,manifest)
    values = []
    for child in sorted(root.iterdir()):
        if child.name=='.seal.lock':
            ordinary(child)
            continue
        directory(child)
        values.append(verify_receipt(binding,child/'receipt.json',manifest,compare_live=compare_live))
    # Independently recompute continuity rather than trusting the receipt's
    # declared audit. A failed newest attempt stays failed and selectable.
    for owner,slots in binding['slots'].items():
        rows = owner_order([row for row in values if row['task_id']==owner],slots)
        cross=[row for row in rows if row.get('format')=='chip-review-cross-attempt-facet-receipt/v1']
        if cross:
            if len(rows)!=1 or cross[0]['slot']!='followup-01' or binding.get('cross_attempt_facets_enabled') is not True:
                raise ValueError('First cross-attempt receipt cannot fabricate/mix local source or later phases')
            continue
        previous = None
        for row in rows:
            slot=row['slot']
            if 'capture_input' in row:
                descriptor=review.load_json(Path(row['capture_input']['input.json']['path']))
                if descriptor.get('previous_receipt_fingerprint')!=(previous['fingerprint'] if previous else None):
                    raise ValueError('Prepared capture predecessor differs from actual prior stage')
            needs_audit = slot.startswith('followup-') or (slot=='corrected' and previous and
                          previous['status']=='recorded' and previous.get('completion_status')=='completed')
            if row['status']=='recorded' and needs_audit:
                if previous is None or row.get('previous_receipt_fingerprint')!=previous['fingerprint']:
                    raise ValueError('Cumulative receipt predecessor differs from actual prior stage')
                computed = staged_retention.audit(review.load_json(Path(previous['snapshot_path'])),
                                                  review.load_json(Path(row['snapshot_path'])))
                if row.get('cumulative_audit')!=computed:
                    raise ValueError('Cumulative receipt differs from independently recomputed retention')
            previous = row
    return values


def select(binding,manifest=None):
    """Latest recorded slot wins even if invalid/failed; never fall back."""
    manifest = manifest or review.load_json(Path(binding['delivery']['tasks']))
    receipts = inventory(binding,manifest)
    selected,missing = [],[]
    for owner,slots in binding['slots'].items():
        recorded = {row['slot']:row for row in receipts if row['task_id']==owner}
        if len(recorded)!=sum(row['task_id']==owner for row in receipts):
            raise ValueError('Duplicate sealed owner stage; selection cannot guess final attempt')
        if not recorded:
            missing.append(owner)
            continue
        cross_first=(binding.get('cross_attempt_facets_enabled') is True and len(recorded)==1
            and recorded.get('followup-01',{}).get('format')=='chip-review-cross-attempt-facet-receipt/v1')
        if 'source' not in recorded and not cross_first:
            raise ValueError('Follow-up/correction cannot replace a missing source phase')
        indexes = [i for i in range(1,15) if f'followup-{i:02}' in recorded]
        if indexes!=list(range(1,len(indexes)+1)):
            raise ValueError('Follow-up slots must be contiguous; cannot hide a skipped attempt')
        latest = owner_order(list(recorded.values()),slots)[-1]['slot']
        chosen = recorded[latest]
        selected.append({'task_id':owner,'slot':latest,'result':chosen['snapshot_path'],
                         'result_sha256':chosen['result_sha256'],'receipt_fingerprint':chosen['fingerprint'],
                         'receipt_status':chosen['status'],'delivery':chosen.get('delivery')})
    return {'format':'chip-review-stage-selection/v1','manifest_fingerprint':manifest['fingerprint'],
            'selected':selected,'missing_task_ids':missing,'receipts_retained':len(receipts),
            'policy':'Latest sealed attempt including failed/invalid wins; missing remains missing. No technical/native-loop acceptance.'}


def stage_history(binding, manifest, selection):
    rows = inventory(binding,manifest)
    stages,transitions = [],[]
    for owner,slots in binding['slots'].items():
        previous = None
        for row in owner_order([value for value in rows if value['task_id']==owner],slots):
            slot=row['slot']
            stages.append({key:row[key] for key in ('task_id','slot','snapshot_path','result_sha256','fingerprint')})
            if previous:
                transition = {'task_id':owner,'slot':slot,'previous_slot':previous['slot'],
                              'receipt_fingerprint':row['fingerprint'],
                              'previous_receipt_fingerprint':previous['fingerprint'],
                              'audit_status':'not_established','changes':[],'technical_revision_accepted':False}
                if row.get('cumulative_audit'):
                    old = review.load_json(Path(previous['snapshot_path']))
                    new = review.load_json(Path(row['snapshot_path']))
                    computed = staged_retention.audit(old,new)
                    if computed!=row['cumulative_audit']:
                        raise ValueError('Stage history differs from actual cumulative audit')
                    transition['audit_status']='checked'
                    for change in computed['explicit_changes']:
                        category=change['category']
                        transition['changes'].append({'declaration':change,
                            'previous_item':next(item for item in old[category] if review.fingerprint(item)==change['previous_fingerprint']),
                            'replacement_item':next((item for item in new.get(category,[]) if review.fingerprint(item)==change['replacement_fingerprint']),None)})
                transitions.append(transition)
            previous=row
    history = {'format':'chip-review-stage-history/v1','manifest_fingerprint':manifest['fingerprint'],
               'selection_fingerprint':review.fingerprint(selection),'stages':stages,'transitions':transitions,
               'technical_revision_accepted':False,'native_return_and_writer_audited':False}
    history['fingerprint']=review.fingerprint(history)
    return history


def recompute_report(binding,authority=None,evidence=None,*,native_gate=None,internal_predecessor=False):
    """Use exact retained result paths and their selected original proofs.

    A later export belongs to a separate final read audit, not this report's
    input binding. Malformed latest attempts raise: never substitute old valid
    results or fabricated failed envelopes to manufacture a green comparison.
    """
    predecessor=bool(native_gate and native_gate.get('purpose')=='facet_predecessor_check_only')
    if predecessor and not internal_predecessor:
        raise review.ReviewError('前置准入视图不是最终报告；必须使用完整当前占用账本')
    manifest = review.load_json(Path(binding['delivery']['tasks']))
    selection = select(binding,manifest)
    history = stage_history(binding,manifest,selection)
    return report_from_selection(binding,manifest,selection,history,authority,evidence,
        native_gate=native_gate,internal_predecessor=internal_predecessor)


def report_from_selection(binding,manifest,selection,history,authority=None,evidence=None,*,native_gate=None,internal_predecessor=False):
    """Internal renderer for independently audited selections, not a CLI trust boundary.

    Cross-attempt adapters must authenticate every historical path and original
    proof before invoking this shared ordinary technical validation pipeline.
    """
    predecessor=bool(native_gate and native_gate.get('purpose')=='facet_predecessor_check_only')
    if predecessor and not internal_predecessor:
        raise review.ReviewError('前置准入视图不是最终报告；必须使用完整当前占用账本')
    if any(row['receipt_status']=='failed' for row in selection['selected']):
        raise review.ReviewError('Latest selected receipt failed; preserve attempts, do not generate a green report from its completed declaration')
    paths = [Path(row['result']) for row in selection['selected']]
    proofs = [review.load_json(Path(row['delivery']['proof'])) for row in selection['selected']
              if isinstance(row.get('delivery'),dict) and row['delivery'].get('proof')]
    if manifest.get('scenario')=='traceability' and authority is None:
        raise ValueError('Original full authority required for selected trace report')
    if authority is not None:
        from traceability import verify_inventory
        verify_inventory(manifest,authority)
    merged = review.collect_findings(paths,manifest,proofs,True)
    if binding['delivery'].get('native_server') and native_gate is None:
        native_gate={'format':'ccr-native-report-gate/v1','status':'incomplete','allowed_source_results':{},
                     'failed_owner_ids':[],'active_owner_ids':[],
                     'audit':{'native_success_event_count':0,'verified_count':0,'missing_admission_fingerprints':[],
                              'errors':[{'error':'未提供原生占用账本和准入核验上下文'}]},
                     'technical_accepted':False,'whole_staged_loop_accepted':False}
    validation = review.validate_findings(manifest,merged['findings'],evidence or {},
        task_results=merged['task_results'],authority=authority,read_proofs=proofs,require_read_proof=True,native_gate=native_gate)
    if native_gate is not None:validation['native_completion_gate']=native_gate
    if predecessor:
        return {'selection':selection,'read_proofs':proofs,'merged':merged,'validation':validation,
                'history':history,'html':None,'report_publishable':False,
                'policy':'Internal predecessor content only; current facet completion not established.'}
    rendered = review.html_report(validation)
    if rendered.count('</main>')!=1:
        raise ValueError('Cannot attach stage history to expected report layout')
    rendered = rendered.replace('</main>',staged_retention.history_html(history)+'</main>')
    return {'selection':selection,'read_proofs':proofs,'merged':merged,'validation':validation,
            'history':history,'html':rendered,
            'policy':'Exact selected result/proof consistency, separate from final fresh-export delivery and native stage/claim/quality audit.'}


def seal_lock(root):
    """Acquire the original short commit lock; never extend its deadline."""
    lock = root/'.seal.lock'
    fd = os.open(lock,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        ordinary(lock)
        deadline = time.monotonic()+5
        while True:
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:
                if time.monotonic()>=deadline:
                    raise ValueError('Receipt lock timed out; do not bypass or reset')
                time.sleep(0.05)
        if os.fstat(fd).st_ino!=lock.stat().st_ino:
            raise ValueError('Receipt lock replaced')
        return fd
    except BaseException:
        os.close(fd);raise


def predecessor(binding,manifest,owner,slot,session,*,continuation=None):
    previous = [row for row in inventory(binding,manifest) if row['task_id']==owner]
    if any(row['slot']==slot for row in previous):
        raise ValueError('Stage already sealed; preserve it, do not retry/overwrite')
    if slot=='source':return None
    selected = next((row for row in select(binding,manifest)['selected'] if row['task_id']==owner),None)
    if not selected:
        raise ValueError('Previous stage missing/already corrected; cannot silently proceed')
    if selected['slot']=='corrected':
        if continuation is None:
            raise ValueError('Previous stage missing/already corrected; cannot silently proceed')
        from native_recovery_predecessor import verify
        verify(continuation,binding,manifest,owner,slot,session,selected)
    previous_row = next(row for row in previous if row['slot']==selected['slot'])
    if slot!='corrected' and (selected['receipt_status']!='recorded' or previous_row.get('completion_status')!='completed'):
        raise ValueError('Cannot continue facet review from a failed/invalid source attempt')
    if any(row['session_id']!=session for row in previous):
        raise ValueError('Continuation must use the original actual owner session')
    followups = [row for row in previous if row['slot'].startswith('followup-')]
    if slot!='corrected' and slot!=f'followup-{len(followups)+1:02}':
        raise ValueError('Use the next contiguous original-owner follow-up slot')
    return previous_row


def capture_input_root(binding,manifest,*,create=False):
    root=layout(binding,manifest).parent/'stage-capture-inputs'
    if create:root.mkdir(exist_ok=True)
    return directory(root)


def prepare_capture(binding,owner,slot,session,*,continuation=None):
    """Preserve original bytes before export; export holds neither shared lock."""
    if not isinstance(session,str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',session):
        raise ValueError('Need actual native session ID')
    manifest=delivery.check(binding['delivery']);root=layout(binding,manifest)
    if owner not in binding['slots'] or slot not in binding['slots'][owner]:
        raise ValueError('Need original owner and an explicitly bound stage slot')
    fd=seal_lock(root)
    try:
        previous=predecessor(binding,manifest,owner,slot,session,continuation=continuation)
        source=Path(binding['slots'][owner][slot]);raw=bounded_result(source)
        private=capture_input_root(binding,manifest,create=True)/('capture-'+uuid.uuid4().hex);private.mkdir()
        snapshot=private/'result.json'
        with snapshot.open('xb') as stream:stream.write(raw)
        snapshot.chmod(0o444)
        descriptor={'format':'chip-review-stage-capture-input/v1','task_id':owner,'slot':slot,'session_id':session,
            'manifest_fingerprint':manifest['fingerprint'],'task_fingerprint':binding['delivery']['task_fingerprints'][owner],
            'source_path':str(source),'result_sha256':hashlib.sha256(raw).hexdigest(),
            'previous_receipt_fingerprint':previous['fingerprint'] if previous else None,
            'model_started':False,'technical_accepted':False}
        delivery.publish(private/'input.json',descriptor)
    finally:os.close(fd)
    captured={'result':None,'error':None,'model_started':False,'technical_accepted':False}
    try:
        document=json.loads(raw)
        if (isinstance(document,dict) and document.get('format')=='chip-review-task-result/v2' and
            document.get('task_id')==owner and document.get('manifest_fingerprint')==manifest['fingerprint'] and
            document.get('task_fingerprint')==descriptor['task_fingerprint']):
            if previous and (slot.startswith('followup-') or
                previous['status']=='recorded' and previous.get('completion_status')=='completed'):
                # Preserve the existing refusal-before-export property. This
                # check is repeated against the current predecessor at commit.
                staged_retention.audit(review.load_json(Path(previous['snapshot_path'])),document)
            captured['result']=delivery.capture(binding['delivery'],owner,session)
    except (ValueError,OSError,review.ReviewError) as error:
        captured['error']=str(error)
    delivery.publish(private/'capture.json',captured)
    return private


def capture_input(binding,manifest,path):
    path=directory(path)
    if path.parent!=capture_input_root(binding,manifest) or not re.fullmatch(r'capture-[0-9a-f]{32}',path.name):
        raise ValueError('Prepared capture outside fixed original directory')
    descriptor=review.load_json(ordinary(path/'input.json'))
    raw=bounded_result(path/'result.json')
    captured=review.load_json(ordinary(path/'capture.json'))
    if (not isinstance(descriptor,dict) or not isinstance(captured,dict) or
        descriptor.get('format')!='chip-review-stage-capture-input/v1' or
        descriptor.get('manifest_fingerprint')!=manifest['fingerprint'] or
        descriptor.get('result_sha256')!=hashlib.sha256(raw).hexdigest() or
        descriptor.get('model_started') is not False or descriptor.get('technical_accepted') is not False or
        captured.get('model_started') is not False or captured.get('technical_accepted') is not False):
        raise ValueError('Prepared capture descriptor/input changed')
    index={name:{'path':str(path/name),'sha256':delivery.digest(ordinary(path/name))}
           for name in ('input.json','result.json','capture.json')}
    return descriptor,raw,captured,index


def capture_inventory(binding,manifest,verified_receipts=None):
    """Read-only auxiliary evidence index, never a completion declaration."""
    root=layout(binding,manifest).parent/'stage-capture-inputs'
    if not root.exists():return []
    directory(root)
    linked={Path(row['capture_input']['input.json']['path']).parent for row in verified_receipts or []
            if 'capture_input' in row}
    rows=[]
    for path in sorted(root.iterdir()):
        directory(path)
        if not re.fullmatch(r'capture-[0-9a-f]{32}',path.name):
            raise ValueError('Unknown prepared capture directory; retain without bypass')
        artifacts={}
        for file in sorted(path.iterdir()):
            ordinary(file)
            if file.name not in {'input.json','result.json','capture.json'}:
                raise ValueError('Unknown prepared capture artifact; retain without bypass')
            artifacts[file.name]={'path':str(file),'sha256':delivery.digest(file),'bytes':file.stat().st_size}
        descriptor=review.load_json(path/'input.json') if 'input.json' in artifacts else {}
        if descriptor:
            owner,slot=descriptor.get('task_id'),descriptor.get('slot')
            if (descriptor.get('format')!='chip-review-stage-capture-input/v1' or
                descriptor.get('manifest_fingerprint')!=manifest['fingerprint'] or
                owner not in binding['slots'] or slot not in binding['slots'][owner] or
                descriptor.get('task_fingerprint')!=binding['delivery']['task_fingerprints'][owner] or
                descriptor.get('source_path')!=binding['slots'][owner][slot] or
                'result.json' not in artifacts or artifacts['result.json']['sha256']!=descriptor.get('result_sha256')):
                raise ValueError('Prepared capture index is not bound to original input')
        if 'capture.json' in artifacts:
            captured=review.load_json(path/'capture.json')
            if not descriptor or captured.get('model_started') is not False or captured.get('technical_accepted') is not False:
                raise ValueError('Prepared capture output declaration invalid')
        rows.append({'task_id':descriptor.get('task_id'),'slot':descriptor.get('slot'),
            'status':'capture_finished' if 'capture.json' in artifacts else 'capture_unfinished',
            'linked_verified_receipt':path in linked if verified_receipts is not None else None,
            'artifacts':artifacts,'technical_accepted':False,'completion_declared':False})
    return rows


def seal(binding,owner,slot,session,*,finalize=None,continuation=None):
    prepared=prepare_capture(binding,owner,slot,session,continuation=continuation)
    commit=lambda:_commit_seal(binding,owner,slot,session,prepared,continuation=continuation)
    return finalize(commit) if finalize is not None else commit()


def _commit_seal(binding,owner,slot,session,prepared,*,continuation=None):
    if not isinstance(session,str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',session):
        raise ValueError('Need actual native session ID')
    manifest = delivery.check(binding['delivery'])
    root = layout(binding,manifest)
    if owner not in binding['slots'] or slot not in binding['slots'][owner]:
        raise ValueError('Need original owner and an explicitly bound stage slot')
    fd = seal_lock(root)
    try:
        previous_row=predecessor(binding,manifest,owner,slot,session,continuation=continuation)
        descriptor,raw,captured,index=capture_input(binding,manifest,prepared)
        source = Path(binding['slots'][owner][slot])
        if (descriptor.get('task_id')!=owner or descriptor.get('slot')!=slot or descriptor.get('session_id')!=session or
            descriptor.get('task_fingerprint')!=binding['delivery']['task_fingerprints'][owner] or
            descriptor.get('source_path')!=str(source) or
            descriptor.get('previous_receipt_fingerprint')!=(previous_row['fingerprint'] if previous_row else None) or
            bounded_result(source)!=raw):
            raise ValueError('Prepared stage owner/session/predecessor/input changed before commit; retain capture')
        saved_dir = root/(owner+'-'+slot+'-'+uuid.uuid4().hex)
        saved_dir.mkdir()
        snapshot = saved_dir/'result.json'
        with snapshot.open('xb') as stream:
            stream.write(raw)
        snapshot.chmod(0o444)
        receipt = {'format':'chip-review-stage-receipt/v1','task_id':owner,'slot':slot,
                   'manifest_fingerprint':manifest['fingerprint'],
                   'task_fingerprint':binding['delivery']['task_fingerprints'][owner],
                   'attempt_path':str(source),'snapshot_path':str(snapshot),
                   'result_sha256':hashlib.sha256(raw).hexdigest(),'session_id':session,
                   'created_ns':time.time_ns(),'model_started':False,'status':'failed','errors':[],
                   'capture_input':index}
        try:
            document = json.loads(raw)
            if (not isinstance(document,dict) or document.get('format')!='chip-review-task-result/v2' or
                document.get('task_id')!=owner or document.get('manifest_fingerprint')!=manifest['fingerprint'] or
                document.get('task_fingerprint')!=binding['delivery']['task_fingerprints'][owner]):
                raise ValueError('Attempt envelope not bound to original v2 owner')
            if previous_row and (slot.startswith('followup-') or
                previous_row['status']=='recorded' and previous_row.get('completion_status')=='completed'):
                receipt['previous_receipt_fingerprint'] = previous_row['fingerprint']
                receipt['cumulative_audit'] = staged_retention.audit(
                    review.load_json(Path(previous_row['snapshot_path'])),document)
            if captured['error'] is not None:raise ValueError(captured['error'])
            result = captured['result']
            if not isinstance(result,dict) or result.get('task_id')!=owner or result.get('session_id')!=session:
                raise ValueError('Prepared native capture owner/session mismatch')
            receipt['delivery'] = result
            proofs = [review.load_json(Path(result['proof']))] if result.get('proof') else []
            ledger = review.completion_ledger(manifest,[document],proofs,True)
            own = next(row for row in ledger['tasks'] if row['task_id']==owner)
            receipt['completion_status'] = own['status']
            if own['status']=='invalid' or ledger['invalid_results']:
                raise ValueError('Owner attempt failed independent envelope/read gate: '+own['reason'])
            if delivery.digest(ordinary(source))!=receipt['result_sha256']:
                raise ValueError('Owner attempt changed during receipt capture')
            delivery.check(binding['delivery'])
            receipt['status'] = 'recorded'
        except (ValueError,OSError,review.ReviewError) as error:
            receipt['errors'].append(str(error))
        receipt['fingerprint'] = review.fingerprint(receipt)
        delivery.publish(saved_dir/'receipt.json',receipt)
        return receipt
    finally:
        os.close(fd)


def main(binding,argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task',required=True,choices=sorted(binding['slots']))
    parser.add_argument('--slot',required=True,choices=['source',*[f'followup-{i:02}' for i in range(1,15)],'corrected'])
    parser.add_argument('--session',required=True)
    args = parser.parse_args(argv)
    try:
        receipt = seal(binding,args.task,args.slot,args.session)
        print(json.dumps({'task_id':receipt['task_id'],'slot':receipt['slot'],'status':receipt['status'],
                          'receipt':str(Path(receipt['snapshot_path']).parent/'receipt.json'),
                          'retained_result':receipt['snapshot_path'],'read_proof':receipt.get('delivery',{}).get('proof'),
                          'errors':receipt['errors'],'model_started':False},ensure_ascii=False))
        return 0 if receipt['status']=='recorded' else 2
    except (ValueError,OSError,review.ReviewError) as error:
        print('stage receipt: '+str(error),file=__import__('sys').stderr)
        return 2
