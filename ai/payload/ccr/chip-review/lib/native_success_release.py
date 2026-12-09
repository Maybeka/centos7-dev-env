"""Independent source-success admission, not finding quality acceptance.

Require pinned alive host, recomputed receipt/full read proof, typed terminal
trace and exact visible writer replay. Never manufacture a review result.
"""
import json
from pathlib import Path

import chip_review as review
import native_delivery as delivery
import native_failure_custody as custody
from native_background_lifecycle import bind
import read_proof
import staged_occupancy as occupancy
import staged_receipt as receipts
import staged_writer_audit as writers
import native_event_coverage as coverage


def _evaluator(binding,receipt_binding,owner,claim_id,parent_path,child_path,*,review_failed=False,structural_correction=False,historical_source=False):
    """Content recomputation only; no current process liveness assertion."""
    if review_failed and structural_correction:raise ValueError('Review failure is not structural correction')
    if historical_source and not structural_correction:raise ValueError('Historical source mode is only for retained structural prerequisites')
    delivery_binding=receipt_binding['delivery']
    if (binding.get('native_server')!=delivery_binding.get('native_server') or
        binding.get('manifest_sha256')!=delivery_binding['tasks_sha256'] or
        binding['slots']!=receipt_binding['slots']):
        raise ValueError('Success content audit requires original manifest and receipt bindings')
    def evaluate(state):
        manifest_raw=custody.read(delivery_binding['tasks'])
        if custody.digest(manifest_raw)!=binding['manifest_sha256']:
            raise ValueError('Original admission manifest changed')
        manifest=json.loads(manifest_raw)
        replay=occupancy.replay(binding,state)
        active=replay['active'].get(owner);native=replay['native_invocations'].get(claim_id)
        if (active is None or active['slot']!='source' or active['claim_id']!=claim_id or
            native is None or native['task_id']!=owner or native['slot']!='source'):
            raise ValueError('Successful admission needs matching active native source claim')
        candidates=[row for row in receipts.inventory(receipt_binding,manifest) if row['task_id']==owner and row['slot']=='source']
        if len(candidates)!=1:raise ValueError('Exactly one verified original source receipt required')
        receipt=candidates[0]
        expected='failed' if review_failed else 'completed'
        structural_errors=None
        if structural_correction:
            import staged_admission
            if receipt['session_id']!=native['child_id'] or receipt['status']!='failed':
                raise ValueError('Structural correction requires a failed original source envelope receipt')
            if not historical_source and any(row['task_id']==owner and row['slot']!='source' for row in receipts.inventory(receipt_binding,manifest)):
                raise ValueError('Source correction cannot discard later original owner stages')
            structural_errors=staged_admission.structural_errors(manifest,owner,receipts.bounded_result(receipt['snapshot_path']))
            if not structural_errors:raise ValueError('No independently observable structural error')
        elif receipt['status']!='recorded' or receipt.get('completion_status')!=expected or receipt['session_id']!=native['child_id']:
            raise ValueError('Receipt review status differs from bound native owner operation: '+expected)
        raws=[custody.read(path) for path in (parent_path,child_path)]
        parent,child=[json.loads(raw) for raw in raws]
        lifecycle=bind(parent,[child],list(binding['slots']))
        closure=lifecycle['closures'].get(native['invocation'])
        if (lifecycle['parent_id']!=native['parent_id'] or closure is None or
            closure['child_id']!=native['child_id'] or closure['terminal_state']!='completed'):
            raise ValueError('Successful admission lacks bound native completed/succeeded terminal evidence')
        proof=read_proof.build_proof(manifest,owner,[child_path])
        if (not review_failed and not proof['whole_task_delivered']) or proof['owner_sessions']!=[native['child_id']]:
            raise ValueError('Fresh native child export lacks complete original source delivery')
        writer=writers.audit([{'messages':read_proof.native_messages(child)}],
            [{'task_id':owner,'session_id':native['child_id'],'path':receipt['attempt_path'],'sha256':receipt['result_sha256']}])
        if not writer['visible_structured_writer_controls_passed']:
            raise ValueError('Original result bytes lack exact visible native owner writer replay')
        target=str(Path(receipt['attempt_path']).resolve())
        writer_deadline=closure['terminal_time'] if closure.get('native_format')=='v1' else closure['idle_time']
        for message in read_proof.native_messages(child):
            for part in message['parts']:
                if part.get('type')!='tool' or part.get('tool') not in ('write','edit') or str(Path(part['state']['input'].get('filePath','')).resolve())!=target:continue
                timing=part['state']['time']
                if not closure['start']<=timing['start']<=timing['end']<=writer_deadline:
                    raise ValueError('Original result write outside this native invocation')
        if type(receipt.get('created_ns')) is not int or receipt['created_ns']<closure['effective_end']*1000000:
            raise ValueError('Receipt sealed before native invocation terminal evidence')
        return {'format':('ccr-native-source-structural-correction-evidence/v1' if structural_correction else
                         'ccr-native-source-review-failure/v1' if review_failed else 'ccr-native-source-success-admission/v1'),'task_id':owner,'claim_id':claim_id,
            'manifest_sha256':binding['manifest_sha256'],'receipt_fingerprint':receipt['fingerprint'],
            'native_invocation':native,'terminal':closure,
            'exports':{str(Path(path).absolute()):custody.digest(raw) for path,raw in zip((parent_path,child_path),raws)},
            'fresh_read_proof_fingerprint':proof['fingerprint'],'writer_audit':writer,
            'machine_completion_verified':not review_failed and not structural_correction,'technical_accepted':False,'whole_staged_loop_accepted':False,
            **({'structural_errors':structural_errors,'original_result_sha256':receipt['result_sha256'],
                'same_session_required':native['child_id'],'dispatch_authorized':False,
                'occupancy_release_authorized':False,'correction_started':False} if structural_correction else {}),
            **({'review_status':'failed','source_delivery_verified':proof['whole_task_delivered']} if review_failed else {})}
    return evaluate


def release(binding, receipt_binding, host, parent_path, child_path, destination, *, owner, claim_id,review_failed=False):
    delivery_binding=receipt_binding['delivery']
    if not binding.get('native_server') or binding['native_server']!=host.binding:
        raise ValueError('Success admission requires original pinned alive host')
    evaluate=_evaluator(binding,receipt_binding,owner,claim_id,parent_path,child_path,review_failed=review_failed)
    destination=Path(destination).absolute()
    receipts.directory(destination.parent)
    if not destination.is_relative_to(host.work/'output'):
        raise ValueError('Success admission must stay in owned review output')
    result=[]
    def guarded(_binding,_action,state,*_args):
        delivery.check(delivery_binding,environment=host.client_environment())
        before=evaluate(state)
        native=before['native_invocation']
        observed=host.require_child_inactive(native['parent_id'],owner,native['child_id'])
        if observed!={'parent_id':native['parent_id'],'owner_id':owner,'child_id':native['child_id'],
                      'inactive_observed':True,'technical_accepted':False}:
            raise ValueError('Fresh inactive observation differs from original successful child')
        delivery.check(delivery_binding,environment=host.client_environment())
        after=evaluate(state)
        if before!=after:raise ValueError('Success evidence changed during fresh native inactivity observation')
        after['fingerprint']=review.fingerprint(after)
        destination.mkdir(mode=0o700)
        filename='review-failure.json' if review_failed else 'admission.json'
        delivery.publish(destination/filename,after)
        updated=occupancy.append(binding,state,{'action':'review-failure-release' if review_failed else 'success-release','task_id':owner,'slot':'source',
            'claim_id':claim_id,'receipt_fingerprint':after['receipt_fingerprint'],
            ('failure_fingerprint' if review_failed else 'admission_fingerprint'):after['fingerprint']})
        result.append({'task_id':owner,('failure_custody' if review_failed else 'admission'):str(destination/filename),
            'machine_completion_verified':not review_failed,'technical_accepted':False,'whole_staged_loop_accepted':False,
            **({'review_status':'failed','failed_owner_quarantined':True} if review_failed else {})})
        return updated
    occupancy.transaction(binding,'transition',guard=guarded)
    return result[0]


def verify_admission(binding,receipt_binding,state,path,*,review_failed=False):
    """Recompute retained success after release, without a native service.

    Confirms content/ledger consistency, not historic API authenticity, current
    liveness, semantic quality, or an independently signed audit trail.
    """
    occupancy.replay(binding,state)
    path=receipts.ordinary(Path(path))
    work=Path(receipt_binding['delivery']['work'])
    filename='review-failure.json' if review_failed else 'admission.json'
    event_action='review-failure-release' if review_failed else 'success-release'
    record_format='ccr-native-source-review-failure/v1' if review_failed else 'ccr-native-source-success-admission/v1'
    fingerprint_key='failure_fingerprint' if review_failed else 'admission_fingerprint'
    if path.name!=filename or not path.is_absolute() or not path.is_relative_to(work/'output'):
        raise ValueError('Admission artifact outside original output')
    record=json.loads(receipts.bounded_result(path))
    if not review_failed and isinstance(record,dict) and record.get('format')=='ccr-native-cross-attempt-facet-success-admission/v1':
        import native_continuation_facet_commit
        return native_continuation_facet_commit.verify_admission(binding,receipt_binding,state,path)
    if not review_failed and isinstance(record,dict) and record.get('format')=='ccr-native-facet-success-admission/v1':
        import native_facet_release
        return native_facet_release.verify_admission(binding,receipt_binding,state,path)
    if not review_failed and isinstance(record,dict) and record.get('format')=='ccr-native-corrected-success-admission/v1':
        import native_corrected_release
        return native_corrected_release.verify_admission(binding,receipt_binding,state,path)
    if (not isinstance(record,dict) or record.get('format')!=record_format or
        record.get('fingerprint')!=review.fingerprint({k:v for k,v in record.items() if k!='fingerprint'})):
        raise ValueError('Invalid retained admission content fingerprint')
    positions=[i for i,row in enumerate(state['events']) if row['event'].get('action')==event_action and
               row['event'].get('claim_id')==record.get('claim_id')]
    if len(positions)!=1:raise ValueError('Admission requires one original success-release event')
    index=positions[0];event=state['events'][index]['event']
    if (event['task_id']!=record.get('task_id') or event[fingerprint_key]!=record['fingerprint'] or
        event['receipt_fingerprint']!=record.get('receipt_fingerprint')):
        raise ValueError('Admission differs from original released owner/receipt')
    prefix={**state,'events':state['events'][:index]}
    prefix['fingerprint']=review.fingerprint({k:v for k,v in prefix.items() if k!='fingerprint'})
    replay=occupancy.replay(binding,prefix)
    native=replay['native_invocations'].get(event['claim_id'])
    if native is None:raise ValueError('Original success event lacks invocation binding')
    exports=record.get('exports')
    if not isinstance(exports,dict) or len(exports)!=2:raise ValueError('Two original native exports required')
    identities={}
    for name,expected in exports.items():
        raw=custody.read(name)
        if custody.digest(raw)!=expected:raise ValueError('Retained admission native export changed')
        session=json.loads(raw).get('info',{}).get('id')
        if session not in (native['parent_id'],native['child_id']) or session in identities:
            raise ValueError('Retained native export identity differs from original invocation')
        identities[session]=name
    computed=_evaluator(binding,receipt_binding,event['task_id'],event['claim_id'],
        identities[native['parent_id']],identities[native['child_id']],review_failed=review_failed)(prefix)
    computed['fingerprint']=review.fingerprint(computed)
    if computed!=record:raise ValueError('Retained admission differs from independent content recomputation')
    return {'format':'ccr-native-review-failure-verification/v1' if review_failed else 'ccr-native-success-admission-verification/v1','task_id':event['task_id'],
            fingerprint_key:record['fingerprint'],'retained_content_verified':True,
            'current_process_liveness_verified':False,'historical_api_authenticity_proven':False,
            'technical_accepted':False,'whole_staged_loop_accepted':False}


def audit_review_failures(binding,receipt_binding,state,paths):
    replay=occupancy.replay(binding,state)
    events=[event for event in replay['failed'].values() if event['action']=='review-failure-release']
    indexed,errors=coverage.index(events,'failure_fingerprint','review failure')
    expected=set(indexed);verified=[];seen=set()
    for path in paths:
        try:
            result=verify_admission(binding,receipt_binding,state,path,review_failed=True)
            fingerprint=coverage.match(indexed,'failure_fingerprint',result)
            if fingerprint in seen:raise ValueError('Duplicate review failure supplied')
            seen.add(fingerprint);verified.append(result)
        except (ValueError,OSError,KeyError,TypeError,review.ReviewError) as error:
            errors.append({'path':str(path),'error':str(error)})
    missing=sorted(expected-seen)
    return {'format':'ccr-native-review-failure-audit/v1','review_failure_event_count':len(events),
            'verified_count':len(verified),'verified':verified,'missing_failure_fingerprints':missing,'errors':errors,
            'all_review_failures_verified':not missing and not errors and seen==expected,
            'technical_accepted':False,'whole_staged_loop_accepted':False}


def audit_admissions(binding,receipt_binding,state,paths):
    """Exact native-success event coverage for downstream report validation."""
    replay=occupancy.replay(binding,state)
    events=list(replay['native_admissions'].values())
    indexed,errors=coverage.index(events,'admission_fingerprint','native admission')
    expected=set(indexed);verified=[];seen=set()
    for path in paths:
        try:
            result=verify_admission(binding,receipt_binding,state,path)
            fingerprint=coverage.match(indexed,'admission_fingerprint',result)
            if fingerprint in seen:raise ValueError('Duplicate admission supplied; do not count twice')
            seen.add(fingerprint);verified.append(result)
        except (ValueError,OSError,KeyError,TypeError,review.ReviewError) as error:
            errors.append({'path':str(path),'error':str(error)})
    missing=sorted(expected-seen)
    return {'format':'ccr-native-success-admission-audit/v1','original_owner_count':len(binding['slots']),
            'native_success_event_count':len(events),'verified_count':len(verified),
            'verified':verified,'missing_admission_fingerprints':missing,'errors':errors,
            'all_success_admissions_verified':not missing and not errors and seen==expected,
            'technical_accepted':False,'whole_staged_loop_accepted':False}
