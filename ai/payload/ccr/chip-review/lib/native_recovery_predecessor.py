"""Historical corrected predecessor permission for native facet receipt only.

This does not release occupancy. The bridge separately rechecks the actual
active claim around commit; ordinary legacy receipt calls remain terminal.
"""
import native_delivery as delivery
import native_report_gate as gate
import review_snapshot
import staged_bridge as bridge
import staged_occupancy as occupancy


def verify(continuation,rb,manifest,owner,slot,session,selected):
    if (not isinstance(continuation,dict) or set(continuation)!={'bridge_binding','state','claim_id'}
        or not slot.startswith('followup-') or continuation['bridge_binding'].get('receipts')!=rb):
        raise ValueError('Native corrected predecessor needs original full continuation binding')
    original=continuation['bridge_binding'];bound=bridge.occupancy_binding(original);state=continuation['state']
    replay=occupancy.replay(bound,state);active=replay['active'].get(owner)
    if (active is None or active['slot']!=slot or active['claim_id']!=continuation['claim_id']
        or active.get('context',{}).get('admission',{}).get('session_id')!=session
        or active['context']['admission'].get('selected_receipt_fingerprint')!=selected['receipt_fingerprint']):
        raise ValueError('Corrected receipt continuation differs from original active facet claim')
    with review_snapshot.verification_scope(manifest['snapshot']):
        delivery.check(rb['delivery'])
        native_gate=gate.facet_context(original,state,owner,slot,active['claim_id'])
    proofs=[item for item in native_gate['audit']['verified']
        if item.get('format')=='ccr-native-corrected-success-verification/v1' and item.get('task_id')==owner
        and item.get('source_history_preserved') is True]
    if (native_gate.get('status')!='verified' or len(proofs)!=1
        or proofs[0]['admission_fingerprint']!=active['context']['admission'].get('source_recovery_admission_fingerprint')
        or native_gate['allowed_source_results'].get(owner)!=selected['result']):
        raise ValueError('Corrected receipt predecessor lacks independent native success verification')
