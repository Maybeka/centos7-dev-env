"""Recompute original-scope staged outputs and compare actual report files.

Independent orchestration replay, using the same deterministic validators and
renderer. This is not an independent technical reviewer or native-call audit.
"""
from pathlib import Path
import hashlib
import json
import re

import chip_review as review
import staged_bridge as bridge
import staged_receipt as receipts
import staged_retention as retention

MAX_ARTIFACT=64*1024*1024
ARTIFACTS={'selection':'selection.json','findings':'findings.json',
           'validation':'validation.json','stage_history':'stage-history.json','html':'report.html'}


def recompute(binding):
    manifest,authority,_=bridge.check(binding)
    rows=receipts.inventory(binding['receipts'],manifest)
    selected=[];missing=[]
    # Deliberately do not call select or recompute_report: replay final choice
    # from verified original stage receipts, never from mutable final paths.
    for owner in binding['receipts']['slots']:
        owned=[row for row in rows if row['task_id']==owner]
        if not owned:
            missing.append(owner);continue
        def rank(row):
            slot=row['slot']
            return 15 if slot=='corrected' else 0 if slot=='source' else int(slot[-2:])
        chosen=max(owned,key=rank)
        selected.append({'task_id':owner,'slot':chosen['slot'],'result':chosen['snapshot_path'],
                         'result_sha256':chosen['result_sha256'],'receipt_fingerprint':chosen['fingerprint'],
                         'receipt_status':chosen['status'],'delivery':chosen.get('delivery')})
    selection={'format':'chip-review-stage-selection/v1','manifest_fingerprint':manifest['fingerprint'],
               'selected':selected,'missing_task_ids':missing,'receipts_retained':len(rows),
               'policy':'Latest sealed attempt including failed/invalid wins; missing remains missing. No technical/native-loop acceptance.'}
    if any(row['receipt_status']=='failed' for row in selected):
        raise review.ReviewError('Latest selected receipt failed; retain originals without fallback or fabricated result')
    paths=[Path(row['result']) for row in selected]
    proofs=[review.load_json(Path(row['delivery']['proof'])) for row in selected
            if isinstance(row.get('delivery'),dict) and row['delivery'].get('proof')]
    merged=review.collect_findings(paths,manifest,proofs,True)
    from native_report_gate import collect
    native_gate=collect(binding)
    validation=review.validate_findings(manifest,merged['findings'],bridge.evidence_documents(binding),
        task_results=merged['task_results'],authority=authority,read_proofs=proofs,require_read_proof=True,native_gate=native_gate)
    if native_gate is not None:validation['native_completion_gate']=native_gate
    history=receipts.stage_history(binding['receipts'],manifest,selection)
    html=review.html_report(validation)
    if html.count('</main>')!=1:raise ValueError('Unexpected report layout')
    html=html.replace('</main>',retention.history_html(history)+'</main>')
    return {'selection':selection,'findings':merged,'validation':validation,
            'stage_history':history,'html':html}


def compare(binding,response):
    """Read only actual fixed artifacts; never publish or repair the report."""
    expected=recompute(binding)
    result={'format':'chip-review-staged-report-comparison/v1',
            'manifest_fingerprint':expected['selection']['manifest_fingerprint'],
            'selected_count':len(expected['selection']['selected']),
            'missing_task_ids':expected['selection']['missing_task_ids'],
            'completion':expected['validation']['completion'],
            'artifacts':{},'errors':[],'report_matches':False,
            'whole_staged_loop_accepted':False,'technical_accepted':False,'model_started':False}
    if response is None:
        result['errors'].append('no_actual_report_response');return result
    if (not isinstance(response,dict) or response.get('format')!='chip-review-stage-bridge-response/v1' or
        response.get('action')!='report' or response.get('status')!='recorded' or
        response.get('manifest_fingerprint')!=result['manifest_fingerprint']):
        raise ValueError('Need actual original-bound report response')
    report_root=Path(binding['reports'])
    directory=None
    for key,filename in ARTIFACTS.items():
        value=response.get(key)
        if not isinstance(value,str):raise ValueError('Missing actual report artifact path: '+key)
        path=Path(value)
        if (not path.is_absolute() or path.resolve()!=path or path.name!=filename or
            path.parent.parent!=report_root or not re.fullmatch(r'report-[0-9a-f]{32}',path.parent.name)):
            raise ValueError('Report artifact outside original fixed publication: '+key)
        if directory is None:directory=path.parent
        if path.parent!=directory:raise ValueError('Report artifacts belong to different publications')
        receipts.directory(path.parent)
        with receipts.ordinary(path).open('rb') as stream:raw=stream.read(MAX_ARTIFACT+1)
        if len(raw)>MAX_ARTIFACT:raise ValueError('Report artifact exceeds bound; no truncation')
        try:actual=raw.decode('utf-8') if key=='html' else json.loads(raw)
        except (ValueError,UnicodeDecodeError):
            actual=None
        matches=actual==expected[key]
        result['artifacts'][key]={'path':str(path),'sha256':hashlib.sha256(raw).hexdigest(),'matches':matches}
        if not matches:result['errors'].append('actual_artifact_differs_from_original_replay:'+key)
    for key,value in (('completion_counts',expected['validation']['completion']['counts']),
                      ('machine_accepted',len(expected['validation']['accepted'])),
                      ('machine_rejected',len(expected['validation']['rejected'])),
                      ('matrix_status',expected['validation'].get('traceability',{}).get('status'))):
        if response.get(key)!=value:result['errors'].append('report_response_count_differs:'+key)
    result['report_matches']=not result['errors']
    return result
