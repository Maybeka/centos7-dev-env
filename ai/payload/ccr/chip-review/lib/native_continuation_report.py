"""Fixed-stage cross-attempt report inputs; never creates review completions.

The report profile does not authorize source/facet dispatch or claim release.
Historical proofs remain attached to their original paths and native identity.
"""
from pathlib import Path
import copy

import chip_review as review
import native_continuation_gate as gate
import native_continuation_plan as plans
import native_delivery as delivery
import staged_receipt as receipts
import review_snapshot
import native_continuation_history as ancestry


def context(binding):
    """Exactly one fixed continuation profile; source-only is not facet authority."""
    keys=[key for key in ('continuation_report','continuation_source','continuation_facet') if binding.get(key) is not None]
    if len(keys)!=1:raise ValueError('Exactly one original continuation profile required')
    key=keys[0];value=binding[key]
    expected='ccr-'+key.replace('_','-')+'-profile/v1'
    if not isinstance(value,dict) or set(value)!={'format','plan','plan_sha256'} or value['format']!=expected:
        raise ValueError('Original fixed continuation profile required')
    return value


def select_sources(manifest,current,previous,lineage):
    """Pure selection composition; inputs must be independently audited first."""
    owners=[row['id'] for row in manifest['tasks']]
    if (len(owners)!=len(set(owners)) or any(s['manifest_fingerprint']!=manifest['fingerprint']
            for s in (current,previous))):raise ValueError('Original full source scope required')
    def index(selection):
        selected=selection['selected'];values={r['task_id']:r for r in selected}
        if len(selected)!=len(values) or not set(values)<=set(owners):raise ValueError('Duplicate or foreign source owner')
        if selection['missing_task_ids']!=[owner for owner in owners if owner not in values]:
            raise ValueError('Selection narrowed original missing-owner scope')
        return values
    new=index(current);old=index(previous);historical={}
    for inherited in lineage['historical_source_results']:
        owner=inherited['task_id'];row=old.get(owner)
        if owner in historical or owner in new or row is None or row['receipt_status']!='recorded':
            raise ValueError('Historical/new source owner collision or missing retained receipt')
        if any(row[k]!=inherited[k] for k in ('slot','result','result_sha256','receipt_fingerprint')):
            raise ValueError('Historical result differs from original selected receipt')
        proof=row['delivery']
        if (proof['session_id']!=inherited['historical_session_id'] or proof['proof']!=inherited['read_proof']
                or proof['proof_sha256']!=inherited['read_proof_sha256']):
            raise ValueError('Historical original-session proof changed')
        historical[owner]=row
    chosen={**historical,**new}
    return {'format':'chip-review-cross-attempt-selection/v1','manifest_fingerprint':manifest['fingerprint'],
        'selected':[copy.deepcopy(chosen[owner]) for owner in owners if owner in chosen],
        'missing_task_ids':[owner for owner in owners if owner not in chosen],
        'receipts_retained':current['receipts_retained'],
        'historical_receipts_retained':previous['receipts_retained'],
        'source_origins':{owner:('historical' if owner in historical else 'current') for owner in owners if owner in chosen},
        'policy':'Latest current attempt wins; eligible history remains original evidence, never a new receipt or fresh read proof.'}


def inputs(binding,*,predecessor_context=None):
    with ancestry.audit_scope():
        return _inputs(binding,predecessor_context=predecessor_context)


def _inputs(binding,*,predecessor_context=None):
    """Require a fixed copied plan and the exact new commissioned bridge."""
    import staged_bridge as bridge
    profile=context(binding);native=binding['receipts']['delivery']
    work=Path(native['work']);path=receipts.ordinary(Path(profile['plan']))
    if (path!=work/'input/continuation-plan.json' or delivery.digest(path)!=profile['plan_sha256']):
        raise ValueError('Original fixed continuation report profile required')
    plan=review.load_json(path);current=receipts.ordinary(work.parent/'commissioned-run.json')
    current_raw=delivery.digest(current);commissioned=review.load_json(current)
    if commissioned['staged_bridge_binding']!=binding:raise ValueError('Current report bridge differs from commissioned inputs')
    original_tasks=Path(plan['original_inputs']['tasks']);original_authority=Path(plan['original_inputs']['authority'])
    options={} if predecessor_context is None else {'predecessor_context':predecessor_context}
    audited=gate.build(plan,original_tasks,original_authority,current,current_raw,**options)
    manifest=review.load_json(Path(native['tasks']))
    previous=review.load_json(Path(plan['predecessor']))['staged_bridge_binding']
    if any(previous.get(key) is not None for key in ('continuation_report','continuation_source','continuation_facet')):
        prior_manifest,old_selection,old_history,old_evidence,_=inputs(previous)
        if prior_manifest!=manifest:raise ValueError('Ancestor report changed original manifest')
    else:
        old_selection=receipts.select(previous['receipts'],manifest)
        old_history=receipts.stage_history(previous['receipts'],manifest,old_selection)
        old_evidence=bridge.evidence_documents(previous)
    current_selection=receipts.select(binding['receipts'],manifest)
    selected=select_sources(manifest,current_selection,old_selection,audited['continuation'])
    history=receipts.stage_history(binding['receipts'],manifest,current_selection)
    history.pop('fingerprint')
    history['continuation']={'predecessor':plan['predecessor'],'plan_fingerprint':plan['fingerprint'],
        'historical_stage_history':old_history,
        'cross_attempt_content_retention':audited['continuation'].get('cross_attempt_content_retention',[]),
        'historical_session_reused_as_new':False,'whole_continuation_accepted':False}
    history['selection_fingerprint']=review.fingerprint(selected)
    history['fingerprint']=review.fingerprint(history)
    evidence=old_evidence
    for identity,document in bridge.evidence_documents(binding).items():
        if identity in evidence and evidence[identity]!=document:raise ValueError('Conflicting historical/current compiler evidence')
        evidence[identity]=document
    # Recheck retained bindings after input assembly; never silently rebaseline.
    plans.verify(plan,original_tasks,original_authority)
    if delivery.digest(current)!=current_raw:raise ValueError('Current commissioned inputs changed during report audit')
    return manifest,selected,history,evidence,audited


def recompute(binding,authority,*,predecessor_context=None):
    native=binding['receipts']['delivery'];tasks=receipts.ordinary(Path(native['tasks']))
    if delivery.digest(tasks)!=native['tasks_sha256']:raise ValueError('Original continuation manifest bytes required')
    frozen=review.load_json(tasks)
    # One read-only decision, not a persistent cache. No decision is returned
    # until the exit full hash check has succeeded. All other snapshots and
    # source/receipt/native evidence retain their independent verification.
    with review_snapshot.readonly_decision_scope(frozen['snapshot']),ancestry.audit_scope():
        options={} if predecessor_context is None else {'predecessor_context':predecessor_context}
        manifest,selection,history,evidence,audited=inputs(binding,**options)
        if manifest!=frozen:raise ValueError('Continuation report changed the original manifest')
        result=receipts.report_from_selection(binding['receipts'],manifest,selection,history,authority,evidence,
            native_gate=audited,**({'internal_predecessor':True} if predecessor_context is not None else {}))
    if delivery.digest(tasks)!=native['tasks_sha256']:raise ValueError('Continuation manifest changed during audit')
    return result
