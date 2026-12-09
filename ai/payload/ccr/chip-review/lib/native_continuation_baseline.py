"""Rebuild immutable predecessor content for future post-release replay.

Never audits the proposed current admission to prove itself. The predecessor
plan and original native/receipt/proof/technical chain are independently replayed.
No claim, successful event, receipt or permission is created by this module.
"""
from pathlib import Path

import chip_review as review
import native_continuation_history as ancestry
import native_continuation_plan as plans
import native_continuation_report as reports
import native_delivery as delivery
import native_report_gate as gates
import review_snapshot
import staged_bridge as bridge
import staged_occupancy as occupancy
import staged_receipt as receipts


def recompute(plan,tasks,authority):
    tasks=receipts.ordinary(Path(tasks).absolute());authority=receipts.ordinary(Path(authority).absolute())
    if (tasks.resolve()!=tasks or authority.resolve()!=authority
            or plan['original_inputs']!={'tasks':str(tasks),'authority':str(authority)}):
        raise ValueError('Exact immutable predecessor input paths required')
    with ancestry.audit_scope():
        plans.verify(plan,tasks,authority)
        manifest=review.load_json(tasks);inventory=review.load_json(authority)
        run=review.load_json(receipts.ordinary(plan['predecessor']));original=run['staged_bridge_binding']
        rb=original['receipts'];native=rb['delivery'];bound=bridge.occupancy_binding(original)
        state_path=receipts.ordinary(Path(bound['occupancy'])/occupancy.STATE)
        state_raw=state_path.read_bytes();state=review.load_json(state_path)
        with review_snapshot.readonly_decision_scope(manifest['snapshot']):
            if any(original.get(key) is not None for key in ('continuation_report','continuation_source','continuation_facet')):
                same,selection,_history,evidence,gate=reports.inputs(original)
                if same!=manifest:raise ValueError('Predecessor baseline changed original manifest')
            else:
                paths=sorted((Path(native['work'])/'output').rglob('admission.json'))
                if len(paths)>occupancy.event_limit(bound):raise ValueError('Too many predecessor admissions; no truncation')
                gate=gates.recompute(bound,rb,state,paths)
                selection=receipts.select(rb,manifest);evidence=bridge.evidence_documents(original)
            if gate['status']!='verified':raise ValueError('Original predecessor native outcome audit incomplete')
            candidates=[row for row in selection['selected'] if row['receipt_status']=='recorded'
                and row['result']==gate['allowed_source_results'].get(row['task_id'])
                and row['task_id'] not in gate['active_owner_ids']+gate['failed_owner_ids']]
            proofs=[review.load_json(receipts.ordinary(row['delivery']['proof'])) for row in candidates]
            merged=review.collect_findings([Path(row['result']) for row in candidates],manifest,proofs,True)
            validation=review.validate_findings(manifest,merged['findings'],evidence,
                task_results=merged['task_results'],authority=inventory,read_proofs=proofs,
                require_read_proof=True,native_gate=gate)
            validation['native_completion_gate']=gate
            scope=plans.partition(manifest,inventory,validation,selection)
            if (review.fingerprint(validation)!=plan['predecessor_validation_fingerprint']
                    or scope!=plan['scope']):
                raise ValueError('Original full predecessor validation/partition differs from frozen plan')
        if receipts.ordinary(state_path).read_bytes()!=state_raw:
            raise ValueError('Predecessor state changed during baseline replay')
        ancestry.check_inputs(plan)
        value={'format':'ccr-immutable-predecessor-baseline/v1','predecessor':plan['predecessor'],
            'predecessor_sha256':plan['predecessor_sha256'],'plan_fingerprint':plan['fingerprint'],
            'manifest_fingerprint':manifest['fingerprint'],'inventory_fingerprint':inventory['fingerprint'],
            'selection':selection,'merged':merged,'read_proofs':proofs,'validation':validation,
            'scope':scope,'evidence_documents':evidence,'predecessor_only':True,'report_publishable':False,
            'current_claim_audited':False,'current_admission_audited':False,
            'review_admitted':False,'claim_released':False,'technical_accepted':False}
        value['fingerprint']=review.fingerprint(value)
    return value
