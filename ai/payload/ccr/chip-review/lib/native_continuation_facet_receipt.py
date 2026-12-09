"""Explicit cross-run facet receipts; no synthetic local source phase.

The current admission is never an input to its own predecessor validation.
Only a fresh commit-enabled profile may use this format. Receipt validation is
not a successful event, current process observation or semantic approval.
"""
import hashlib
import json
from pathlib import Path

import chip_review as review
import native_continuation_baseline as baseline
import native_continuation_facet_claim as facets
import native_continuation_facet_contribution as contributions
import native_continuation_facet_delivery as capsules
import native_delivery as delivery
import review_snapshot
import staged_receipt as receipts

FORMAT='chip-review-cross-attempt-facet-receipt/v1'


def publish(path,value):
    if len((json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode())>receipts.MAX_RESULT:
        raise ValueError('Cross-attempt artifact exceeds 8 MiB; no truncation or publication')
    delivery.publish(path,value)


def material(path,expected_sha256):
    """Rebuild only the immutable predecessor and actual captured invocation."""
    path=receipts.ordinary(Path(path).absolute())
    spec=review.load_json(receipts.ordinary(path.parent/'input.json'));original=spec['bridge_binding']
    if not facets.commit_enabled(original):raise ValueError('Old delivery/context profiles cannot commit a receipt')
    current,current_sha=facets.descriptor(original)
    checked=capsules.verify_current(path,expected_sha256);cap=review.load_json(path)
    if (cap['format']!=capsules.CONTEXT_FORMAT or checked['status']!='captured'
            or checked['handoff_context_delivery_established'] is not True):
        raise ValueError('Complete original v2 source/context delivery required for commit')
    owner=cap['task_id'];token=cap['claim_id'];state=spec['state']
    active,native=capsules.active_claim(original,state,owner,token)
    for slot,name in original['receipts']['slots'][owner].items():
        if slot!='followup-01' and (Path(name).exists() or Path(name).is_symlink()):
            raise ValueError('Another original owner attempt blocks first cross-attempt facet success')
    manifest=review.load_json(receipts.ordinary(original['receipts']['delivery']['tasks']))
    authority=review.load_json(receipts.ordinary(original['authority']))
    context=active['context'];handoff=review.load_json(receipts.ordinary(context['handoff_path']))
    assignment=review.load_json(receipts.ordinary(context['plan_path']))
    fixed=original['continuation_facet'];plan=review.load_json(receipts.ordinary(fixed['plan']))
    with review_snapshot.readonly_decision_scope(manifest['snapshot']):
        prior=baseline.recompute(plan,plan['original_inputs']['tasks'],plan['original_inputs']['authority'])
        proofs=[p for p in prior['read_proofs'] if p.get('task_id')!=owner]
        proofs.append(review.load_json(receipts.ordinary(path.parent/'read-proof.json')))
        result=review.load_json(receipts.ordinary(path.parent/'result.json'))
        projected=contributions.project(manifest,authority,assignment,handoff,result,prior,proofs,prior['evidence_documents'])
    if (projected['status']!='ready' or projected['errors'] or not projected['assigned_pending_work_ids']
            or projected['remaining_assigned_work_ids']
            or set(projected['newly_reviewed_work_ids'])!=set(projected['assigned_pending_work_ids'])
            or any(projected[key] is not False for key in ('report_publishable','review_admitted','claim_released','technical_accepted'))):
        raise ValueError('Only a complete evidence-valid assigned batch may prepare cross-run success')
    run=review.load_json(current)
    retained={**run['protected_input_hashes'],str(current):current_sha,str(path):expected_sha256,
        **{v['path']:v['sha256'] for v in cap['files'].values()},
        cap['dispatch_input_contract']['path']:cap['dispatch_input_contract']['sha256'],
        context['handoff_path']:context['handoff_sha256'],context['plan_path']:context['plan_sha256'],
        fixed['plan']:fixed['plan_sha256'],spec['attempt_path']:cap['result_sha256']}
    authorization=Path(original['receipts']['delivery']['work'])/'output/facet-dispatch-preconditions'/token/'authorization-input.json'
    retained[str(authorization)]=delivery.digest(receipts.ordinary(authorization))
    for name,digest in retained.items():
        if delivery.digest(receipts.ordinary(name))!=digest:raise ValueError('Original commit input changed during content replay')
    return {'original':original,'state':state,'active':active,'native':native,'manifest':manifest,
        'capsule':cap,'capsule_path':str(path),'capsule_sha256':expected_sha256,
        'projection':projected,'retained_files_sha256':retained}


def receipt_directory(value):
    cap=value['capsule'];original=value['original']
    return Path(original['receipts']['output'])/(cap['task_id']+'-followup-01-'+cap['claim_id'])


def document(value,created_ns):
    cap=value['capsule'];original=value['original'];owner=cap['task_id'];token=cap['claim_id']
    source=Path(value['capsule_path']).parent;destination=receipt_directory(value)
    captured=review.load_json(receipts.ordinary(source/'input.json'))['captured_ns']
    if type(created_ns) is not int or created_ns<captured:raise ValueError('Receipt cannot predate actual native delivery capture')
    proof=cap['files']['read-proof.json'];child=cap['files']['child.json']
    delivered={'format':'ccr-cross-attempt-facet-delivery/v1','task_id':owner,'session_id':value['native']['child_id'],
        'model_started':False,'status':'delivered','whole_task_delivered':True,
        'proof':str(destination/'read-proof.json'),'proof_sha256':proof['sha256'],
        'session_export':child['path'],'session_export_sha256':child['sha256']}
    task=next(t for t in value['manifest']['tasks'] if t['id']==owner)
    row={'format':FORMAT,'task_id':owner,'slot':'followup-01','claim_id':token,
        'manifest_fingerprint':value['manifest']['fingerprint'],'task_fingerprint':task['fingerprint'],
        'attempt_path':original['receipts']['slots'][owner]['followup-01'],
        'snapshot_path':str(destination/'result.json'),'result_sha256':cap['result_sha256'],
        'session_id':value['native']['child_id'],'created_ns':created_ns,'model_started':False,
        'status':'recorded','completion_status':'completed','errors':[],'delivery':delivered,
        'previous_receipt_fingerprint':cap['historical_result']['receipt_fingerprint'],
        'cross_attempt_predecessor':cap['historical_result'],'cumulative_audit':value['projection']['retention'],
        'delivery_capsule':value['capsule_path'],'delivery_capsule_sha256':value['capsule_sha256'],
        'contribution_fingerprint':value['projection']['fingerprint'],
        'assigned_pending_work_ids':value['projection']['assigned_pending_work_ids'],
        'local_source_receipt_fabricated':False,'technical_accepted':False}
    row['fingerprint']=review.fingerprint(row)
    return row


def verify(binding,path,manifest=None,*,compare_live=True):
    path=receipts.ordinary(Path(path).absolute());row=review.load_json(path)
    if row.get('format')!=FORMAT:raise ValueError('Original cross-attempt facet receipt required')
    value=material(row['delivery_capsule'],row['delivery_capsule_sha256'])
    return _verify_from_material(binding,path,value,manifest,compare_live=compare_live)


def _verify_from_material(binding,path,value,manifest=None,*,compare_live=True):
    path=receipts.ordinary(Path(path).absolute());row=review.load_json(path)
    if (value['original']['receipts']!=binding or binding.get('cross_attempt_facets_enabled') is not True
            or manifest is not None and manifest!=value['manifest']
            or path!=receipt_directory(value)/'receipt.json' or document(value,row['created_ns'])!=row):
        raise ValueError('Cross-attempt receipt differs from original delivery/content replay')
    for name,digest in (('result.json',row['result_sha256']),('read-proof.json',row['delivery']['proof_sha256'])):
        if delivery.digest(receipts.ordinary(path.parent/name))!=digest:raise ValueError('Retained cross-attempt receipt bytes changed')
    if review.load_json(receipts.ordinary(path.parent/'attempt.json'))!=row['delivery']:
        raise ValueError('Original cross-attempt delivery descriptor changed')
    if compare_live and delivery.digest(receipts.ordinary(row['attempt_path']))!=row['result_sha256']:
        raise ValueError('Original native facet result changed')
    return row
