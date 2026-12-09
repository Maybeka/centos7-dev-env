"""Original-scope full-report CONTENT gate, not an execution adapter.

Never dispatches, resumes a model or releases occupancy. A caller must ALSO
establish fresh primary/native terminal observations before ending a live run.
Unverified implementation is not unreviewed work; technical/human/Linux
acceptance remains independent of this deterministic completion assessment.
"""
from pathlib import Path

import native_primary_completion as primary
import native_report_gate
import staged_bridge as bridge
import staged_receipt as receipts
from traceability import matrix_policy


def assess_original_workload(manifest, inventory, validation):
    """Pure assessment only; caller-provided aggregates are NOT authenticated."""
    owners = [task['id'] for task in manifest['tasks']]
    if not owners or len(owners) != len(set(owners)):
        raise ValueError('Original nonempty unique owner scope required')
    if manifest.get('scenario') != 'traceability':
        raise ValueError('Full traceability workload required')
    if validation.get('manifest_fingerprint') != manifest['fingerprint']:
        raise ValueError('Validation belongs to another original manifest')
    policy = matrix_policy(inventory['spec'])
    identities = [(group['kind'], item['id']) for group in inventory['lists'] for item in group['items']]
    if not identities or len(identities) != len(set(identities)):
        raise ValueError('Original nonempty unique authority scope required')
    matrix = validation['traceability']
    if (matrix.get('manifest_fingerprint') != manifest['fingerprint']
            or matrix.get('inventory_fingerprint') != inventory['fingerprint']):
        raise ValueError('Matrix differs from original manifest/inventory')
    errors = []
    ledger = validation['completion']
    tasks = ledger['tasks']
    actual_ids = [row['task_id'] for row in tasks]
    if len(actual_ids) != len(set(actual_ids)) or set(actual_ids) != set(owners):
        errors.append('source_owner_scope_differs')
    completed = sum(row.get('status') == 'completed' and row.get('native_completion') == 'verified' for row in tasks)
    expected_counts = {'completed':len(owners),'missing':0,'failed':0,'skipped':0,'invalid':0}
    counts = ledger.get('counts', {})
    if (completed != len(owners) or counts != expected_counts
            or not isinstance(counts, dict) or any(type(value) is not int for value in counts.values())
            or ledger.get('status') != 'complete' or ledger.get('remaining_task_ids') != []
            or ledger.get('invalid_results') != []):
        errors.append('source_work_incomplete_or_invalid')
    gate = validation.get('native_completion_gate', {})
    if (gate.get('status') != 'verified' or set(gate.get('allowed_source_results', {})) != set(owners)
            or gate.get('active_owner_ids') != [] or gate.get('failed_owner_ids') != []):
        errors.append('native_admission_incomplete_or_active')
    if validation.get('rejected') != []:
        errors.append('rejected_findings_remain')
    rows = matrix['rows']
    actual_identities = [(row['kind'], row['id']) for row in rows]
    if len(actual_identities) != len(set(actual_identities)) or set(actual_identities) != set(identities):
        errors.append('authority_item_scope_differs')
    original_context_audit = [{'kind':group['kind'], 'path':group['path'], 'context':group['context']}
        for group in inventory['lists'] if 'row_dispositions' in group.get('context', {})]
    if matrix.get('authority_row_audit', []) != original_context_audit:
        errors.append('authority_original_context_audit_differs')
    by_identity = {(row['kind'], row['id']):row for row in rows}
    required_work = 0
    reviewed_work = 0
    reviewed_unverified = 0
    for identity in identities:
        fields = policy['required_facets'][identity[0]] + (['execution'] if policy['require_execution'] else [])
        required_work += len(fields)
        row = by_identity.get(identity)
        if row is None:
            continue
        if (row.get('required_facets') != policy['required_facets'][identity[0]]
                or row.get('reviewed') is not True or row.get('unreviewed_facets') != []):
            errors.append('authority_item_not_fully_reviewed')
        for field in fields:
            facet = row.get('facets', {}).get(field, {})
            contributions = facet.get('contributions')
            if (field not in row.get('unreviewed_facets', [])
                    and isinstance(contributions, list) and contributions):
                reviewed_work += 1
                reviewed_unverified += facet.get('state') == 'unverified'
    if reviewed_work != required_work:
        errors.append('authority_facet_work_incomplete')
    if (matrix.get('status') != 'complete' or matrix.get('scan_scope') != 'full'
            or matrix.get('policy') != policy or matrix.get('unreviewed_items') != []
            or matrix.get('rejected_observations') != []):
        errors.append('matrix_incomplete_or_rejected')
    return {'format':'ccr-full-original-workload-assessment/v1',
            'original_owner_count':len(owners), 'verified_completed_owner_count':completed,
            'original_authority_item_count':len(identities), 'required_work_count':required_work,
            'reviewed_work_count':reviewed_work, 'reviewed_unverified_work_count':reviewed_unverified,
            'errors':list(dict.fromkeys(errors)), 'workload_complete':not errors,
            'input_authenticity_verified':False, 'technical_accepted':False,
            'human_quality_accepted':False, 'linux_host_accepted':False}


def verify_full_report_contents(parent, binding, stage_command, *, environment):
    """Original inputs + actual primary report + independent recomputation.

    No native service is started or queried here. A returned complete content
    gate does not establish fresh process inactivity or authorize shutdown.
    """
    if not isinstance(environment, dict):
        raise ValueError('Explicit original isolated environment required')
    expected_command = Path(binding['receipts']['delivery']['work'])/'bin/ccr-stage'
    if str(stage_command) != str(expected_command):
        raise ValueError('Original fixed primary stage entry required')
    manifest, inventory, _ = bridge.check(binding, environment=environment)
    report = primary.verify_report(parent, binding, stage_command)
    if report is None:
        return {'format':'ccr-native-full-report-content-verification/v1',
                'report_content_verified':False, 'workload_complete':False,
                'errors':['no_actual_original_primary_report'],
                'fresh_native_terminal_observation_required':True,
                'full_live_run_accepted':False, 'model_requests_sent':0}
    recomputed = bridge.recompute_report(binding,inventory)
    # Compare again to the freshly recomputed content, not editable summary
    # counts or a report file's mere existence. Never repair old publications.
    directory = Path(report['html']).parent
    for key, name in (('selection','selection.json'),('merged','findings.json'),
                      ('validation','validation.json'),('history','stage-history.json')):
        if bridge.review.load_json(receipts.ordinary(directory/name)) != recomputed[key]:
            raise ValueError('Full report changed during content verification: '+name)
    if receipts.ordinary(directory/'report.html').read_text() != recomputed['html']:
        raise ValueError('Full HTML changed during content verification')
    assessment = assess_original_workload(manifest, inventory, recomputed['validation'])
    return {'format':'ccr-native-full-report-content-verification/v1',
            'report_content_verified':True, 'report':report, 'assessment':assessment,
            'workload_complete':assessment['workload_complete'], 'errors':assessment['errors'],
            'fresh_native_terminal_observation_required':True,
            'full_live_run_accepted':False, 'model_requests_sent':0}
