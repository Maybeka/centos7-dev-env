"""Prospective cross-run facet content gate; no receipt, release or permission.

The bound entry replays original delivery and predecessor evidence. The pure
projection is internal: its arguments are not an alternative public trust gate.
Machine-valid Unverified observations count as reviewed, never as implemented.
"""
import copy
from pathlib import Path

import chip_review as review
import native_continuation_facet_delivery as capsules
import native_continuation_report as reports
import native_delivery as delivery
import review_snapshot
import staged_receipt as receipts
import staged_retention
from trace_assignment import verify_plan, work_id


def pending(manifest,authority,matrix):
    return {work_id(manifest,authority,row['kind'],row['id'],facet)
            for row in matrix['rows'] for facet in row['unreviewed_facets']}


def facet_keys(document):
    result=set()
    for row in document.get('traceability_observations',[]):
        if not isinstance(row,dict) or not isinstance(row.get('facets'),dict):
            raise ValueError('Original facet observations must have structured facets')
        for name in row['facets']:
            result.add((row.get('item_kind'),row.get('item_id'),name))
    return result


def project(manifest,authority,plan,handoff,current,baseline,proofs,evidence):
    """Revalidate all content; never narrow the original manifest or inventory."""
    owner=handoff['task']['id'];previous=handoff['previous_result']
    task=next(row for row in manifest['tasks'] if row['id']==owner)
    if (handoff['original_manifest_fingerprint']!=manifest['fingerprint']
            or handoff['inventory_fingerprint']!=authority['fingerprint'] or handoff['task']!=task
            or current.get('task_id')!=owner):
        raise ValueError('Contribution must retain the original owner/manifest/authority')
    retained=staged_retention.audit(previous,current)
    verified=verify_plan(manifest,authority,plan,review.validate_findings)
    assignments=[row for row in verified['assignments'] if row['task_id']==owner
                 and row['work_id'] in {item['work_id'] for item in handoff['assigned_pending_work']}]
    if (verified['fingerprint']!=handoff['assignment_plan_fingerprint']
            or assignments!=handoff['assigned_pending_work'] or not assignments):
        raise ValueError('Original nonempty assigned pending facets must match the verified plan')
    selected=[row for row in baseline['merged']['task_results'] if row['task_id']==owner]
    if len(selected)!=1 or {k:v for k,v in selected[0].items() if k!='result_file'}!=previous:
        raise ValueError('One exact independently selected historical owner result required')
    allowed={row['work_id'] for row in assignments}
    before=baseline['validation']['traceability'];before_pending=pending(manifest,authority,before)
    if not allowed<=before_pending:raise ValueError('Claimed work is no longer pending in the original predecessor')
    introduced=facet_keys(current)-facet_keys(previous)
    unauthorized={work_id(manifest,authority,*key) for key in introduced}-allowed
    completed={row['task_id'] for row in baseline['validation']['completion']['tasks'] if row['status']=='completed'}
    if owner not in completed:raise ValueError('Inherited owner must independently qualify as completed source')
    # Drop no original task/authority; only prospective result selection changes.
    # Unqualified historical owners cannot acquire completion from raw envelopes.
    results=[copy.deepcopy(row) for row in baseline['merged']['task_results']
             if row['task_id']!=owner and row['task_id'] in completed]
    results.append(copy.deepcopy(current))
    findings=[{**item,'task_id':row['task_id']} for row in results for item in row['findings']]
    validation=review.validate_findings(manifest,findings,evidence,task_results=results,
        authority=authority,read_proofs=proofs,require_read_proof=True)
    after=validation['traceability'];after_pending=pending(manifest,authority,after)
    errors=[]
    own=next(row for row in validation['completion']['tasks'] if row['task_id']==owner)
    if own['status']!='completed':errors.append({'code':'whole_owner_result_invalid','details':own})
    if unauthorized:errors.append({'code':'new_facet_outside_assignment','work_ids':sorted(unauthorized)})
    for category in ('findings','forward_risks','assumptions','questions'):
        rejected=validation.get('rejected',[]) if category=='findings' else validation.get(category,{}).get('rejected',[])
        own_rejected=[row for row in rejected if row.get('finding',row.get('observation',{})).get('task_id')==owner]
        if own_rejected:errors.append({'code':'rejected_'+category,'details':own_rejected})
    rejected=[row for row in after['rejected_observations']
              if row.get('result_index')==len(results)]
    if rejected:errors.append({'code':'rejected_traceability_observations','details':rejected})
    newly_reviewed=allowed-after_pending
    remaining=allowed & after_pending
    status='invalid' if errors else 'ready' if not remaining else 'partial' if newly_reviewed else 'needs_direction'
    value={'format':'ccr-continuation-facet-contribution/v1','task_id':owner,'status':status,
        'manifest_fingerprint':manifest['fingerprint'],'inventory_fingerprint':authority['fingerprint'],
        'assignment_plan_fingerprint':verified['fingerprint'],
        'current_result_fingerprint':review.fingerprint(current),'retention':retained,'errors':errors,
        'assigned_pending_work_ids':sorted(allowed),'newly_reviewed_work_ids':sorted(newly_reviewed),
        'remaining_assigned_work_ids':sorted(remaining),'global_pending_work_ids':sorted(after_pending),
        'global_pending_work_count':len(after_pending),'matrix':after,
        'prospective_validation':validation,'predecessor_only':True,'report_publishable':False,
        'review_admitted':False,'claim_released':False,'technical_accepted':False,
        'implemented_or_execution_pass_inferred_from_reviewed':False}
    value['fingerprint']=review.fingerprint(value)
    return value


def evaluate(path,expected_sha256):
    """Original captured v2 only; no live API/model, ledger writes or admission."""
    from native_host import runtime_inventory
    runtime_root=Path(__file__).resolve().parent
    runtime=runtime_inventory(runtime_root)
    path=receipts.ordinary(Path(path).absolute())
    checked=capsules.verify_current(path,expected_sha256)
    cap=review.load_json(path)
    if (cap['format']!=capsules.CONTEXT_FORMAT or checked['status']!='captured'
            or checked['handoff_context_delivery_established'] is not True):
        raise ValueError('Complete original v2 context/source delivery required before contribution checking')
    spec=review.load_json(receipts.ordinary(path.parent/'input.json'));original=spec['bridge_binding']
    state_path=receipts.ordinary(Path(original['occupancy'])/'stage-occupancy.json');state_bytes=state_path.read_bytes()
    authority_path=receipts.ordinary(original['authority'])
    if delivery.digest(authority_path)!=original['authority_sha256']:raise ValueError('Original full authority bytes changed')
    authority=review.load_json(authority_path);owner=cap['task_id'];claim=cap['claim_id']
    active,_=capsules.active_claim(original,review.load_json(state_path),owner,claim)
    handoff=review.load_json(receipts.ordinary(active['context']['handoff_path']))
    plan=review.load_json(receipts.ordinary(active['context']['plan_path']))
    manifest=review.load_json(receipts.ordinary(original['receipts']['delivery']['tasks']))
    protected={str(path):expected_sha256,str(state_path):delivery.digest(state_path),
        str(authority_path):original['authority_sha256'],
        original['receipts']['delivery']['tasks']:original['receipts']['delivery']['tasks_sha256'],
        active['context']['handoff_path']:active['context']['handoff_sha256'],
        active['context']['plan_path']:active['context']['plan_sha256'],
        **{row['path']:row['sha256'] for row in cap['files'].values()},
        cap['dispatch_input_contract']['path']:cap['dispatch_input_contract']['sha256'],
        spec['attempt_path']:cap['result_sha256']}
    def unchanged():
        if any(delivery.digest(receipts.ordinary(name))!=digest for name,digest in protected.items()):
            raise ValueError('Original contribution input bytes changed; no implicit rebaseline')
    unchanged()
    with review_snapshot.readonly_decision_scope(manifest['snapshot']):
        checked_manifest,selection,history,evidence,audited=reports.inputs(original,predecessor_context={
            'task_id':owner,'slot':active['slot'],'claim_id':claim,
            'delivery':str(path),'delivery_sha256':expected_sha256})
        if checked_manifest!=manifest:raise ValueError('Original contribution manifest changed during audit')
        baseline=receipts.report_from_selection(original['receipts'],manifest,selection,history,authority,evidence,
            native_gate=audited,internal_predecessor=True)
        if baseline.get('report_publishable') is not False:raise ValueError('Original internal predecessor audit required')
        proofs=[p for p in baseline['read_proofs'] if p.get('task_id')!=owner]
        proofs.append(review.load_json(receipts.ordinary(path.parent/'read-proof.json')))
        current=review.load_json(receipts.ordinary(path.parent/'result.json'))
        value=project(manifest,authority,plan,handoff,current,baseline,proofs,evidence)
    unchanged()
    if (receipts.ordinary(state_path).read_bytes()!=state_bytes or delivery.digest(path)!=expected_sha256
            or delivery.digest(receipts.ordinary(authority_path))!=original['authority_sha256']):
        raise ValueError('Contribution inputs/occupancy changed during audit; recheck, never rebaseline')
    if runtime_inventory(runtime_root)!=runtime:raise ValueError('Contribution evaluator runtime changed during audit')
    value.update(delivery=str(path),delivery_sha256=expected_sha256,delivery_fingerprint=cap['fingerprint'])
    value.update(evaluator_version=review.TOOL_VERSION,evaluator_runtime_sha256=runtime)
    value['fingerprint']=review.fingerprint({k:v for k,v in value.items() if k!='fingerprint'})
    return value
