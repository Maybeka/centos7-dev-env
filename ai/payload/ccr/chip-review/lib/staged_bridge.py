"""Primary-only bounded receipt/status/report operations; no model requests."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import sys
import uuid

import chip_review as review
import native_delivery as delivery
import staged_receipt as receipts
import staged_occupancy as occupancy
import staged_admission as admission
import review_snapshot


def occupancy_binding(binding):
    value={'occupancy':binding['occupancy'], 'slots':binding['receipts']['slots'],
           'bridge_fingerprint':review.fingerprint(binding)}
    if binding['receipts']['delivery'].get('native_server') is not None:
        value['native_server']=binding['receipts']['delivery']['native_server']
        value['manifest_sha256']=binding['receipts']['delivery']['tasks_sha256']
    if binding.get('dispatch_gate_required'):
        value['dispatch_gate_required']=True
    if binding.get('continuation_source') is not None:
        value['continuation_source_required']=True
    if binding.get('continuation_facet') is not None:
        value['continuation_facet_required']=True
    if 'continuation_facet_dispatch_enabled' in binding:
        from native_continuation_facet_claim import dispatch_enabled
        if dispatch_enabled(binding):value['continuation_facet_dispatch_required']=True
    if 'continuation_facet_commit_enabled' in binding:
        from native_continuation_facet_claim import commit_enabled
        if commit_enabled(binding):value['continuation_facet_commit_required']=True
    return value


def check(binding,*,environment=None):
    manifest = delivery.check(binding['receipts']['delivery'],environment=environment)
    receipts.layout(binding['receipts'],manifest)
    authority = receipts.ordinary(binding['authority'])
    if delivery.digest(authority)!=binding['authority_sha256']:
        raise ValueError('Original full authority changed')
    inventory = review.load_json(authority)
    from traceability import verify_inventory
    verify_inventory(manifest,inventory)
    reports = receipts.directory(binding['reports'])
    work = Path(binding['receipts']['delivery']['work'])
    if not reports.is_relative_to(work/'output') or reports.is_relative_to(Path(manifest['snapshot']['root']).resolve()):
        raise ValueError('Report directory outside bound review output or inside snapshot')
    if Path(binding['occupancy']) != work/'output/stage-occupancy':
        raise ValueError('Occupancy must use the original fixed stage-occupancy directory')
    occupancy.transaction(occupancy_binding(binding),'status')
    return manifest,inventory,reports


def evidence_documents(binding):
    work = Path(binding['receipts']['delivery']['work'])
    root = work/'output/evidence'
    documents = {}
    if not root.exists():
        return documents
    receipts.directory(root)
    for path in sorted(root.glob('task-*/*.json')):
        path = receipts.ordinary(path)
        doc = review.load_json(path)
        if (not isinstance(doc,dict) or doc.get('format')!='chip-review-mcp-evidence/v2' or
            doc.get('manifest_fingerprint')!=review.load_json(Path(binding['receipts']['delivery']['tasks']))['fingerprint'] or
            doc.get('evidence_id')!=review.fingerprint({k:v for k,v in doc.items() if k!='evidence_id'})):
            raise ValueError('Compiler evidence not bound to original manifest/content')
        if doc['evidence_id'] in documents:
            raise ValueError('Duplicate compiler evidence ID; do not choose one silently')
        documents[doc['evidence_id']] = doc
    return documents


def recompute_report(binding,authority):
    """One report path for publication and independent primary/full audits."""
    if any(binding.get(key) is not None for key in ('continuation_report','continuation_source','continuation_facet')):
        from native_continuation_report import recompute
        return recompute(binding,authority)
    from native_report_gate import collect
    return receipts.recompute_report(binding['receipts'],authority,evidence_documents(binding),native_gate=collect(binding))


def fixed_plan(binding,path):
    if path is None:
        raise ValueError('Facet claim requires an actual fixed planning file')
    path=Path(path)
    work=Path(binding['receipts']['delivery']['work'])
    if not path.is_absolute() or path.resolve()!=path or path.parent!=work/'output/planning':
        raise ValueError('Plan must be an original file in the fixed planning directory')
    raw=receipts.bounded_result(path)
    return path,json.loads(raw),hashlib.sha256(raw).hexdigest()


def occupancy_view(bound,owner=None):
    """Compact validated ledger snapshot, not process liveness or completion."""
    result=occupancy.transaction(bound,'status')
    replay=occupancy.replay(bound,result['state'])
    rows=[]
    for task,event in sorted(result['active'].items()):
        context=event.get('context',{})
        rows.append({'task_id':task,'slot':event['slot'],'claim_id':event['claim_id'],
                     'context_fingerprint':context.get('fingerprint'),
                     'session_id':context.get('admission',{}).get('session_id')})
    return {'state_fingerprint':result['state']['fingerprint'],'capacity':occupancy.CAPACITY,
            'active_owner_count':len(rows),'available_capacity':occupancy.CAPACITY-len(rows),
            'active_claims':rows,'owner_claim':next((row for row in rows if row['task_id']==owner),None),
            'failed_owner_count':len(replay['failed']),
            'failed_owners':[{'task_id':task,'slot':event['slot'],
                             'failure_fingerprint':event['failure_fingerprint'],'review_status':'incomplete'}
                            for task,event in sorted(replay['failed'].items())],
            'process_liveness_verified':False,'native_return_audited':False,
            'completion_declared':False,'automatic_release':False}


def run(binding,action,owner=None,slot=None,session=None,claim_id=None,plan=None,observe_seconds=None,
        offset=None,limit=None,expect_queue=None):
    if action=='continuation-queue':
        if any(value is not None for value in (slot,session,claim_id,plan,observe_seconds)):
            raise ValueError('Source continuation queue only accepts task and paging arguments')
        from native_continuation_source import descriptor
        from native_continuation_queue import build
        path,digest=descriptor(binding)
        value=build(path,digest,owner=owner,offset=0 if offset is None else offset,
            limit=20 if limit is None else limit,expect_queue=expect_queue)
        return {'format':'chip-review-stage-bridge-response/v1','action':action,'status':'recorded',
            'queue':value,'model_started':False,'technical_accepted':False}
    if any(value is not None for value in (offset,limit,expect_queue)):
        raise ValueError('Continuation queue paging requires --action continuation-queue')
    if action=='await-stage':
        if slot not in ('source','followup-01') or session is not None or plan is not None:
            raise ValueError('Primary stage wait requires original source or first facet and no session/plan override')
        from native_stage_wait import wait
        value=wait(binding,owner,claim_id,slot=slot,seconds=30 if observe_seconds is None else observe_seconds)
        return {'format':'chip-review-stage-bridge-response/v1','action':action,'status':'recorded','stage':value,
            'model_started':False,'technical_accepted':False}
    if observe_seconds is not None:raise ValueError('Observation window is only valid for await-stage')
    if binding.get('continuation_facet') is not None:
        if action not in ('status','occupancy-status','report','claim'):
            raise ValueError('Facet continuation claim-only profile cannot seal, release or complete a review')
        if action=='claim' and (slot!='followup-01' or session is not None or plan is None):
            raise ValueError('First inherited facet needs an explicit plan and a future NEW session, never historical SID')
    if binding.get('continuation_report') is not None and action not in ('status','occupancy-status','report'):
        raise ValueError('Continuation report profile cannot dispatch, seal or release; new-session review integration pending')
    if binding.get('continuation_source') is not None and slot is not None and slot!='source':
        raise ValueError('Source-only continuation cannot restore historical facet/correction sessions')
    manifest,authority,reports = check(binding)
    bound = occupancy_binding(binding)
    if plan is not None and action!='claim':
        raise ValueError('Only a facet claim can supply a fixed plan')
    if action=='occupancy-status':
        if slot is not None or session is not None or claim_id is not None or (owner is not None and owner not in binding['receipts']['slots']):
            raise ValueError('Occupancy status needs only an optional original owner')
        return {'format':'chip-review-stage-bridge-response/v1','action':action,'status':'recorded',
                'manifest_fingerprint':manifest['fingerprint'],'occupancy':occupancy_view(bound,owner),
                'model_started':False,'technical_accepted':False}
    if action=='claim':
        if owner not in binding['receipts']['slots'] or slot not in binding['receipts']['slots'][owner] or claim_id is not None:
            raise ValueError('Need original source/followup/correction owner')
        if slot=='source' and (session is not None or plan is not None):
            raise ValueError('Initial source claim does not restore a session or use a facet plan')
        if slot=='corrected' and plan is not None:
            raise ValueError('Structural correction is not a new facet plan')
        def before_claim(_binding,_action,state,*_args):
            active=occupancy.replay(bound,state)['active']
            if owner in active or len(active)>=occupancy.CAPACITY:
                raise ValueError('Owner already active or shared capacity exceeded')
            if slot=='source':
                if any(row['task_id']==owner for row in receipts.inventory(binding['receipts'],manifest)):
                    raise ValueError('Source already sealed; do not restart owner')
                return None
            if slot=='corrected':
                result=admission.correction(binding['receipts'],owner,session)
                context={'format':'chip-review-stage-claim-context/v1','admission':result}
                context['fingerprint']=review.fingerprint(context)
                return context
            path,document,digest=fixed_plan(binding,plan)
            from native_report_gate import facet_context
            with review_snapshot.verification_scope(manifest['snapshot']):
                gate=facet_context(binding,state,owner,slot)
                result=admission.facet(binding['receipts'],authority,document,owner,slot,session,evidence_documents(binding),native_gate=gate)
                if delivery.digest(receipts.ordinary(path))!=digest:
                    raise ValueError('Plan changed during admission')
            context={'format':'chip-review-stage-claim-context/v1','admission':result,
                     'plan_path':str(path),'plan_sha256':digest}
            context['fingerprint']=review.fingerprint(context)
            return context
        if binding.get('continuation_facet') is not None:
            from native_continuation_facet_claim import claim
            result=claim(binding,owner,plan)
        elif binding.get('continuation_source') is not None:
            from native_continuation_source import claim
            result=claim(binding,owner)
        else:
            result = occupancy.transaction(bound,'claim',owner=owner,slot=slot,guard=before_claim)
        context=result['active'][owner].get('context')
        admission_path=None
        if context:
            admission_path=reports/('admission-'+context['admission']['fingerprint']+'.json')
            if admission_path.exists():
                receipts.ordinary(admission_path)
                if review.load_json(admission_path)!=context['admission']:
                    raise ValueError('Existing admission artifact changed; claim remains active')
            else:
                delivery.publish(admission_path,context['admission'])
        response={'format':'chip-review-stage-bridge-response/v1','action':'claim','status':'recorded',
                'task_id':owner,'slot':slot,'claim_id':result['new_claim_id'],
                'admission':str(admission_path) if admission_path else None,
                'active_owner_count':len(result['active']),'model_started':False,'technical_accepted':False}
        if binding.get('continuation_facet_context_enabled') is True:
            from native_continuation_facet_input import projection
            response['handoff_input']=projection(binding,result['state'],owner,result['new_claim_id'])
        return response
    if action=='release':
        if owner is None or slot is None or claim_id is None or session is not None:
            raise ValueError('release needs original owner/slot/claim-id, not a new session')
        rows = [row for row in receipts.inventory(binding['receipts'],manifest)
                if row['task_id']==owner and row['slot']==slot]
        if len(rows)!=1:
            raise ValueError('release requires exactly one verified sealed original attempt')
        def before_release(*args):
            current = [row for row in receipts.inventory(binding['receipts'],manifest)
                       if row['task_id']==owner and row['slot']==slot]
            if current!=rows:
                raise ValueError('Sealed release receipt changed while acquiring lock')
        result = occupancy.transaction(bound,'release',owner=owner,slot=slot,token=claim_id,
                    receipt_fingerprint=rows[0]['fingerprint'],guard=before_release)
        return {'format':'chip-review-stage-bridge-response/v1','action':'release','status':'recorded',
                'task_id':owner,'slot':slot,'active_owner_count':len(result['active']),
                'model_started':False,'technical_accepted':False,'native_return_audited':False}
    if action=='seal':
        if owner is None or slot is None or session is None or claim_id is None:
            raise ValueError('seal needs explicit bound owner/slot/actual session/claim-id')
        saved = []
        def before_seal(_binding,_action,state,*_args):
            active = occupancy.replay(bound,state)['active'].get(owner)
            if active is None or active['slot']!=slot or active['claim_id']!=claim_id:
                raise ValueError('seal requires matching active original owner/slot/claim')
            if slot=='corrected':
                context=active.get('context')
                if context is None:
                    raise ValueError('Correction seal has no persisted admission context')
                fresh=admission.correction(binding['receipts'],owner,session)
                expected=context['admission']
                if bound.get('native_server') and expected.get('correction_evidence_fingerprint'):
                    import native_correction_handoff
                    path=Path(binding['receipts']['delivery']['work'])/'output/source-correction-evidence'/owner/'correction-evidence.json'
                    verified=native_correction_handoff.verify_retained(bound,binding['receipts'],state,path)
                    evidence_fingerprint=review.load_json(receipts.ordinary(path))['fingerprint']
                    if not verified['retained_content_verified'] or evidence_fingerprint!=expected['correction_evidence_fingerprint']:
                        raise ValueError('Original native correction evidence changed before seal')
                    fresh.update(original_whole_read_established=True,native_return_and_writer_audited=True,
                        correction_evidence_fingerprint=evidence_fingerprint,
                        source_read_basis='independently_recomputed_native_correction_evidence/v2')
                    fresh['fingerprint']=review.fingerprint({k:v for k,v in fresh.items() if k!='fingerprint'})
                if fresh!=context['admission']:
                    raise ValueError('Structural correction admission changed before seal')
            if slot.startswith('followup-'):
                context=active.get('context')
                if context is None:
                    raise ValueError('Facet seal has no persisted admission context')
                path,document,digest=fixed_plan(binding,context['plan_path'])
                if digest!=context['plan_sha256']:
                    raise ValueError('Claimed plan changed before seal')
                from native_report_gate import facet_context
                with review_snapshot.verification_scope(manifest['snapshot']):
                    gate=facet_context(binding,state,owner,slot,claim_id)
                    fresh=admission.facet(binding['receipts'],authority,document,owner,slot,session,evidence_documents(binding),native_gate=gate)
                for name in ('task_id','slot','session_id','source_receipt_fingerprint','selected_receipt_fingerprint',
                             'plan_fingerprint','assigned_pending_work_ids'):
                    if fresh[name]!=context['admission'][name]:
                        raise ValueError('Facet admission changed before seal: '+name)
                if delivery.digest(receipts.ordinary(path))!=context['plan_sha256']:
                    raise ValueError('Claimed plan changed during seal-time admission')
        # Validate before slow export, then revalidate the same claim and
        # admission under occupancy lock immediately around final commit.
        occupancy.transaction(bound,'status',guard=before_seal)
        def finalize(commit):
            def guarded(*args):
                before_seal(*args)
                saved.append(commit())
            occupancy.transaction(bound,'status',guard=guarded)
            return saved[0]
        continuation=None
        if slot.startswith('followup-') and bound.get('native_server'):
            continuation={'bridge_binding':binding,'state':occupancy.transaction(bound,'status')['state'],'claim_id':claim_id}
        receipt = receipts.seal(binding['receipts'],owner,slot,session,finalize=finalize,continuation=continuation)
        return {'format':'chip-review-stage-bridge-response/v1','action':'seal',
                'status':receipt['status'],'task_id':owner,'slot':slot,
                'receipt':str(Path(receipt['snapshot_path']).parent/'receipt.json'),
                'retained_result':receipt['snapshot_path'],
                'read_proof':receipt.get('delivery',{}).get('proof'),
                'completion_status':receipt.get('completion_status'),'errors':receipt['errors'],
                'model_started':False,'technical_accepted':False}
    if action not in {'status','report'} or slot is not None or session is not None or claim_id is not None or (action=='report' and owner is not None):
        raise ValueError('Action arguments are not a plain status/report request')
    selection = receipts.select(binding['receipts'],manifest)
    if any(binding.get(key) is not None for key in ('continuation_report','continuation_source','continuation_facet')) and action=='status':
        from native_continuation_report import inputs
        _,selection,_,_,_=inputs(binding)
    if owner is not None and owner not in binding['receipts']['slots']:
        raise ValueError('Unknown original owner')
    if action=='status':
        # Return only a small pointer, or the one requested owner. Do not dump
        # all source/result contents into the model or let callers choose paths.
        path = reports/('selection-'+review.fingerprint(selection)+'.json')
        if path.exists():
            receipts.ordinary(path)
            if review.load_json(path)!=selection:
                raise ValueError('Existing fixed selection artifact changed')
        else:
            delivery.publish(path,selection)
        return {'format':'chip-review-stage-bridge-response/v1','action':'status','status':'recorded',
                **({'continuation_report_only':True,'dispatch_authorized':False,
                    'owner_source_origin':selection['source_origins'].get(owner)}
                   if binding.get('continuation_report') is not None else {}),
                'manifest_fingerprint':manifest['fingerprint'],'selection':str(path),
                'selected_count':len(selection['selected']),'missing_count':len(selection['missing_task_ids']),
                'receipts_retained':selection['receipts_retained'],
                'occupancy':occupancy_view(bound,owner),
                'owner':next((row for row in selection['selected'] if row['task_id']==owner),None) if owner else None,
                'model_started':False,'technical_accepted':False}
    report = recompute_report(binding,authority)
    destination = reports/('report-'+uuid.uuid4().hex)
    destination.mkdir()
    for name,value in (('selection.json',report['selection']),('findings.json',report['merged']),
                       ('validation.json',report['validation']),('stage-history.json',report['history'])):
        delivery.publish(destination/name,value)
    with (destination/'report.html').open('x',encoding='utf-8') as stream:
        stream.write(report['html'])
    (destination/'report.html').chmod(0o444)
    return {'format':'chip-review-stage-bridge-response/v1','action':'report','status':'recorded',
            **({'continuation_report_only':True,'dispatch_authorized':False}
               if binding.get('continuation_report') is not None else {}),
            'manifest_fingerprint':manifest['fingerprint'],'selection':str(destination/'selection.json'),
            'findings':str(destination/'findings.json'),'validation':str(destination/'validation.json'),
            'stage_history':str(destination/'stage-history.json'),
            'html':str(destination/'report.html'),'completion_counts':report['validation']['completion']['counts'],
            'matrix_status':report['validation'].get('traceability',{}).get('status'),
            'machine_accepted':len(report['validation']['accepted']),
            'machine_rejected':len(report['validation']['rejected']),
            'model_started':False,'technical_accepted':False}


def main(binding,argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--action',required=True,choices=('claim','seal','release','status','occupancy-status','report','await-stage','continuation-queue'))
    parser.add_argument('--task',choices=sorted(binding['receipts']['slots']))
    parser.add_argument('--slot',choices=('source',*[f'followup-{i:02}' for i in range(1,15)],'corrected'))
    parser.add_argument('--session')
    parser.add_argument('--claim-id')
    parser.add_argument('--plan')
    parser.add_argument('--observe-seconds',type=float)
    parser.add_argument('--offset',type=int)
    parser.add_argument('--limit',type=int)
    parser.add_argument('--expect-queue')
    args = parser.parse_args(argv)
    try:
        value = run(binding,args.action,args.task,args.slot,args.session,args.claim_id,args.plan,args.observe_seconds,
                    args.offset,args.limit,args.expect_queue)
        print(json.dumps(value,ensure_ascii=False))
        return 0 if value['status']=='recorded' else 2
    except admission.FacetNoProgress as error:
        print(json.dumps(error.response,ensure_ascii=False));return 3
    except (ValueError,OSError,review.ReviewError) as error:
        print('stage bridge: '+str(error),file=sys.stderr)
        return 2
