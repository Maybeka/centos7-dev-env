"""Cross-attempt content continuity after independent native/receipt audits.

No sessions, receipts, claims or completion events are created. New sessions
must establish their own read proof; old proofs are provenance only.
"""
import hashlib
import json
from pathlib import Path
import re

import chip_review as review
import staged_receipt as receipts
import staged_retention as retention


def checks(plan,manifest,current,selection):
    """Read exact retained bytes for successful current replacements only.

    The caller must independently authenticate plan, current native admissions
    and selection. Failed/active/invalid current work is never old-success
    fallback and is not converted into a content-retention success.
    """
    old={row['task_id']:row for row in plan['scope']['inheritable_source_results']}
    selected={row['task_id']:row for row in selection['selected']}
    blocked=set(current['active_owner_ids'])|set(current['failed_owner_ids'])
    records=[]
    for task in manifest['tasks']:
        owner=task['id'];previous=old.get(owner);latest=selected.get(owner)
        if (previous is None or latest is None or owner in blocked or owner not in current['allowed_source_results']
                or latest.get('receipt_status')!='recorded'
                or current['allowed_source_results'].get(owner)!=latest.get('result')):
            continue
        capture=latest.get('delivery')
        if (not isinstance(capture,dict) or any(not isinstance(capture.get(key),str) or not capture[key]
                for key in ('session_id','proof','proof_sha256'))
                or not re.fullmatch(r'ses_[A-Za-z0-9]+',capture['session_id'])
                or capture['session_id']==previous['historical_session_id']
                or capture['proof']==previous['read_proof']
                or latest['result']==previous['result']):
            raise ValueError('Cross-attempt replacement needs its own current session, result and read proof')
        def read(row):
            path=Path(row['result'])
            if not path.is_absolute() or path.resolve()!=path:
                raise ValueError('Cross-attempt result must retain its canonical original path')
            raw=receipts.bounded_result(path)
            if hashlib.sha256(raw).hexdigest()!=row['result_sha256']:
                raise ValueError('Cross-attempt result bytes differ from audited receipt')
            document=json.loads(raw)
            if (not isinstance(document,dict) or document.get('format')!='chip-review-task-result/v2'
                    or document.get('task_id')!=owner or document.get('status')!='completed'
                    or document.get('manifest_fingerprint')!=manifest['fingerprint']
                    or document.get('task_fingerprint')!=task['fingerprint']):
                raise ValueError('Cross-attempt result differs from original completed owner/scope')
            return document
        before=read(previous);after=read(latest)
        audit=retention.audit(before,after)
        changes=[]
        for change in audit['explicit_changes']:
            category=change['category'];replacement=change['replacement_fingerprint']
            changes.append({'declaration':change,
                'previous_item':next(item for item in before[category]
                    if review.fingerprint(item)==change['previous_fingerprint']),
                'replacement_item':next((item for item in after.get(category,[])
                    if review.fingerprint(item)==replacement),None) if replacement is not None else None})
        record={'format':'ccr-cross-attempt-content-retention/v1','task_id':owner,
            'previous_slot':previous['slot'],'slot':latest['slot'],
            'historical_session_id':previous['historical_session_id'],'current_session_id':capture['session_id'],
            'previous_result':previous['result'],'previous_result_sha256':previous['result_sha256'],
            'current_result':latest['result'],'current_result_sha256':latest['result_sha256'],
            'previous_receipt_fingerprint':previous['receipt_fingerprint'],
            'current_receipt_fingerprint':latest['receipt_fingerprint'],
            'historical_read_proof':previous['read_proof'],'historical_read_proof_sha256':previous['read_proof_sha256'],
            'current_read_proof':capture['proof'],'current_read_proof_sha256':capture['proof_sha256'],
            'audit':audit,'changes':changes,'audit_status':'checked',
            'historical_proof_is_current_read_evidence':False,'technical_revision_accepted':False}
        record['fingerprint']=review.fingerprint(record);records.append(record)
    return records
