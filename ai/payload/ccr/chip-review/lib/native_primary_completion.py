"""Observe native primary completion and audit its actual report tool result.

Never resume a model, inject a notification or generate a substitute report.
An idle CLI or released child claim is not primary completion.
"""
import json
from pathlib import Path
import shlex

import staged_receipt as receipts


def observe(parent, session, work, active):
    info = parent.get('info', {})
    if (info.get('id') != session or info.get('parentID') is not None
            or info.get('directory') != str(work) or not isinstance(parent.get('messages'), list)):
        raise ValueError('Original primary export required')
    messages = parent['messages']
    last_message = messages[-1] if messages else {}
    last = last_message.get('info', {})
    timing = last.get('time', {})
    ended = (session not in active and last.get('role') == 'assistant'
             and isinstance(timing.get('completed'), (int, float))
             and timing['completed'] >= timing.get('created', float('inf'))
             and (last.get('finish') == 'stop' or bool(last.get('error'))))
    return {'ended': ended, 'failed': bool(ended and last.get('error')),
            'terminal_message': last.get('id') if ended else None,
            'terminal_time': timing.get('completed') if ended else None,
            'pending_native_notice': last.get('role') == 'user' and any(
                p.get('type') == 'text' and p.get('synthetic') is True for p in last_message.get('parts', [])),
            'synthetic_notifications': sum(p.get('synthetic') is True
                for m in messages if m.get('info', {}).get('role') == 'user'
                for p in m.get('parts', []) if p.get('type') == 'text')}


def report_calls(parent, stage_command):
    """Only completed calls to the exact bound stage entry can prove authorship."""
    calls = []
    for message in parent['messages']:
        if message.get('info', {}).get('role') != 'assistant':
            continue
        for part in message.get('parts', []):
            state = part.get('state', {})
            if part.get('type') != 'tool' or part.get('tool') != 'bash' or state.get('status') != 'completed':
                continue
            try:
                argv = shlex.split(state.get('input', {}).get('command', ''))
            except ValueError:
                continue
            if argv != [str(stage_command), '--action', 'report']:
                continue
            try:
                result = json.loads(state.get('output', ''))
            except (TypeError, ValueError):
                continue
            if (isinstance(result, dict) and result.get('format') == 'chip-review-stage-bridge-response/v1'
                    and result.get('action') == 'report' and result.get('status') == 'recorded'):
                calls.append({'message': message['info']['id'], 'part': part['id'],
                              'time': state.get('time', {}), 'response': result})
    return calls


def verify_report(parent, binding, stage_command):
    """Recompute sealed evidence; never accept existence or CLI exit zero alone."""
    from native_report_gate import collect
    import staged_bridge as bridge
    calls = report_calls(parent, stage_command)
    if not calls:
        return None
    call = calls[-1]
    response = call['response']
    destination = Path(response.get('html', '')).absolute().parent
    root = Path(binding['reports'])
    if destination.parent != root or not destination.name.startswith('report-'):
        raise ValueError('Primary report outside original bound report directory')
    receipts.directory(destination)
    authority = bridge.review.load_json(Path(binding['authority']))
    recomputed = bridge.recompute_report(binding,authority)
    if response.get('manifest_fingerprint') != recomputed['validation']['manifest_fingerprint']:
        raise ValueError('Primary report manifest differs from original')
    for key, name in (('selection', 'selection.json'), ('merged', 'findings.json'),
                      ('validation', 'validation.json'), ('history', 'stage-history.json')):
        path = receipts.ordinary(destination/name)
        if bridge.review.load_json(path) != recomputed[key]:
            raise ValueError('Primary report retained data differs from independent recomputation: '+name)
    html = receipts.ordinary(destination/'report.html')
    if html.read_text() != recomputed['html']:
        raise ValueError('Primary HTML differs from independently recomputed report')
    return {'html': str(html), 'html_sha256': bridge.delivery.digest(html),
            'native_tool_message': call['message'], 'native_tool_part': call['part'],
            'completion_counts': recomputed['validation']['completion']['counts'],
            'matrix_status': recomputed['validation'].get('traceability', {}).get('status'),
            'model_resumed_by_harness': False, 'report_generated_by_harness': False}
