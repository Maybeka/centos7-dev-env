"""Execution diagnostics only: no technical ledger repair or acceptance."""
from collections import Counter
from html import escape
import hashlib
import json
import math
from pathlib import Path
import re

FORMAT = 'chip-review-staged-execution-diagnostic/v1'


def safe_text(value):
    return re.sub(r'\bsk-[A-Za-z0-9_-]+', '[凭据已隐藏]', str(value))


def summarize(manifest, run, audit):
    tasks = manifest['tasks']
    ids = [task['id'] for task in tasks]
    if len(ids) != len(set(ids)) or not ids:
        raise ValueError('Need nonempty unique original tasks')
    if audit.get('original_task_ids', ids) != ids:
        raise ValueError('Diagnostic original task scope differs')
    native = audit.get('native_export_audit', {})
    calls_verified = 'task_call_audit' in native
    receipts_verified = 'retained_receipts' in audit
    calls = native.get('task_call_audit', {})
    called = calls.get('called_agents', [])
    known = {'ccr-' + task_id: task_id for task_id in ids}
    if len(called) != len(set(called)) or any(name not in known for name in called):
        raise ValueError('Unknown or duplicate called original owner')
    called_ids = {known[name] for name in called}
    fresh = {}
    for row in audit.get('fresh_read_delivery', []):
        if row['task_id'] not in ids or row['task_id'] in fresh or type(row.get('whole_task_delivered')) is not bool:
            raise ValueError('Invalid fresh original delivery row')
        fresh[row['task_id']] = row['whole_task_delivered']
    selected = {}
    seen = set()
    for row in audit.get('retained_receipts', []):
        owner, slot = row['task_id'], row['slot']
        if owner not in ids or (owner, slot) in seen:
            raise ValueError('Unknown or duplicate original receipt')
        seen.add((owner, slot))
        if slot == 'source': rank = 0
        elif slot == 'corrected': rank = 15
        elif re.fullmatch(r'followup-(0[1-9]|1[0-4])', slot): rank = int(slot[-2:])
        else: raise ValueError('Invalid receipt slot')
        if row.get('status') not in ('recorded', 'failed'):
            raise ValueError('Invalid receipt status')
        if rank > selected.get(owner, (-1, None))[0]: selected[owner] = (rank, row)
    owners = []
    for task in tasks:
        owner = task['id']
        row = selected.get(owner, (None, None))[1]
        status = ('invalid_receipt' if row and row['status'] == 'failed' else
                  'declared_completed' if row and row.get('completion_status') == 'completed' else
                  'declared_failed' if row and row.get('completion_status') == 'failed' else
                  'unverified_receipt' if row or not receipts_verified else 'not_sealed')
        owners.append({'task_id': owner, 'file_count': len(task['files']), 'called': owner in called_ids if calls_verified else None,
                       'latest_receipt_status': status, 'latest_slot': row['slot'] if row else None,
                       'fresh_whole_task_delivered': fresh.get(owner),
                       'receipt_errors': row.get('errors', []) if row else [],
                       'receipt_fingerprint': row.get('fingerprint') if row else None,
                       'result_sha256': row.get('result_sha256') if row else None})
    seconds = run.get('seconds')
    if seconds is not None and (type(seconds) not in (float, int) or not math.isfinite(seconds) or seconds < 0):
        raise ValueError('Invalid process elapsed time')
    return {'format': FORMAT, 'manifest_fingerprint': manifest['fingerprint'],
            'repository': manifest.get('repository'), 'snapshot_id': manifest.get('snapshot', {}).get('snapshot_id'),
            'scenario': manifest.get('scenario'),
            'original_tasks': len(tasks), 'original_unique_files': len({name for task in tasks for name in task['files']}),
            'called_owners': len(called_ids) if calls_verified else None,
            'not_called_owners': len(ids) - len(called_ids) if calls_verified else None,
            'fresh_whole_task_delivery_count': sum(fresh.values()) if 'fresh_read_delivery' in audit else None,
            'latest_receipt_counts': dict(Counter(row['latest_receipt_status'] for row in owners)),
            'process': {key: run.get(key) for key in ('status', 'exit_code', 'seconds', 'model_process_started')},
            'verified_successful_compiler_calls': native.get('compiler_call_audit', {}).get('verified_successful_calls'),
            'remaining_active_claims': len(audit.get('occupancy', {}).get('active', [])) if 'occupancy' in audit else None,
            'audit_errors': audit.get('errors', []), 'phase_errors': audit.get('phase_audit', {}).get('errors', []),
            'owners': owners, 'technical_results_accepted_by_this_diagnostic': False,
            'prepared_capture_inputs': audit.get('prepared_capture_inputs', []),
            'completion_ledger_generated_by_this_diagnostic': False,
            'traceability_matrix_generated_by_this_diagnostic': False,
            'whole_staged_loop_accepted': False, 'human_technical_accepted': False, 'linux_platform_accepted': False,
            'policy': 'Persisted execution evidence summary, not a technical review, model comprehension proof, repaired result, live-process proof, signature or acceptance.'}


def render(summary):
    def e(value): return escape(safe_text(value if value is not None else '未核验'))
    labels = {'invalid_receipt': ('无效回执', 'bad'), 'declared_failed': ('声明失败', 'warn'),
              'declared_completed': ('声明完成（非技术接纳）', 'info'),
              'unverified_receipt': ('回执未核验', 'warn'), 'not_sealed': ('未封存', 'muted')}
    rows = []
    for owner in summary['owners']:
        label, style = labels[owner['latest_receipt_status']]
        delivered = {True: '完整送达', False: '不完整送达', None: '未核验'}[owner['fresh_whole_task_delivered']]
        details = json.dumps({key: owner[key] for key in ('latest_slot', 'receipt_errors', 'receipt_fingerprint', 'result_sha256')}, ensure_ascii=False, indent=2)
        called = {True: '已调用', False: '未调用', None: '未核验'}[owner['called']]
        rows.append(f'<tr><td>{e(owner["task_id"])}</td><td>{owner["file_count"]}</td><td>{called}</td><td><span class="tag {style}">{e(label)}</span></td><td>{e(delivered)}</td><td><details><summary>证据索引</summary><pre>{e(details)}</pre></details></td></tr>')
    errors = json.dumps({'audit_errors': summary['audit_errors'], 'phase_errors': summary['phase_errors']}, ensure_ascii=False, indent=2)
    captures=''
    if summary.get('prepared_capture_inputs'):
        index=json.dumps(summary['prepared_capture_inputs'],ensure_ascii=False,indent=2)
        captures=f'<section><h2>独立捕获制品</h2><p>捕获已结束或留下原始输入不代表封存、任务完成或技术接纳。中断制品不自动删除、续用或升级状态。</p><details><summary>展开捕获状态与原始制品索引</summary><pre>{e(index)}</pre></details></section>'
    process = summary['process']
    cards = ''.join(f'<div class="card"><strong>{e(value)}</strong><span>{e(label)}</span></div>' for label, value in
                    [('原任务', summary['original_tasks']), ('原文件', summary['original_unique_files']),
                     ('已调用 owner', summary['called_owners']), ('完整送达任务', summary['fresh_whole_task_delivery_count']),
                     ('未调用 owner', summary['not_called_owners']), ('有效 compiler 调用', summary['verified_successful_compiler_calls'])])
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>CCR 审查执行诊断</title>
<style>body{{margin:0;background:#f4f6fa;color:#18263b;font:15px/1.6 system-ui,sans-serif}}main{{max-width:1200px;margin:auto;padding:32px}}h1{{margin-bottom:8px}}.notice{{background:#fff0dd;border-left:5px solid #c75b00;padding:18px;border-radius:8px}}.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin:24px 0}}.card{{background:white;border:1px solid #dce3ec;border-radius:12px;padding:16px}}.card strong{{display:block;font-size:28px}}.card span{{color:#54647c}}section{{background:white;border-radius:12px;padding:20px;margin:18px 0;border:1px solid #dce3ec}}.table{{overflow:auto}}table{{width:100%;border-collapse:collapse;white-space:nowrap}}td,th{{padding:10px;text-align:left;border-bottom:1px solid #e4e9f1}}.tag{{padding:3px 8px;border-radius:6px}}.bad{{background:#fee2e2;color:#a51c30}}.warn{{background:#fff0ce;color:#865700}}.info{{background:#e0edff;color:#2455a4}}.muted{{background:#e9edf2;color:#526174}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;max-width:650px;font-size:12px}}details summary{{cursor:pointer}}code{{overflow-wrap:anywhere}}dl{{display:grid;grid-template-columns:140px 1fr;gap:6px}}dd{{margin:0;overflow-wrap:anywhere}}footer{{color:#61718a}}</style>
<main><h1>CCR 审查执行诊断</h1><p>原始范围不变 · 执行证据与技术结论分开</p><div class="notice"><strong>不是技术审查报告，不构成完整审查通过。</strong><br>源码完成声明、输入送达与 compiler 调用不等于发现正确；本报告不接纳候选、不生成完成账本或追溯矩阵、不回退失败尝试。占用记录不能证明进程仍存活。</div><div class="cards">{cards}</div>
<section><h2>本次运行</h2><dl><dt>项目路径</dt><dd>{e(summary['repository'])}</dd><dt>模式</dt><dd>{e(summary['scenario'])}</dd><dt>快照</dt><dd>{e(summary['snapshot_id'])}</dd><dt>进程状态</dt><dd>{e(process['status'])} / exit={e(process['exit_code'])}</dd><dt>模型进程耗时</dt><dd>{e(process['seconds'])} 秒</dd><dt>残留占用</dt><dd>{e(summary['remaining_active_claims'])}（不自动释放）</dd><dt>清单矩阵</dt><dd>本诊断不生成或核验矩阵，参见独立审计</dd></dl></section>
<section><h2>全部原任务的执行记录</h2><p>声明完成以蓝色显示，不使用“已接纳发现”或“审查通过”标签。</p><div class="table"><table><thead><tr><th>任务</th><th>文件数</th><th>调用</th><th>最新回执</th><th>最终送达检查</th><th>证据</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div></section>
{captures}<section><h2>审计错误</h2><details><summary>展开失败原因与阶段错误</summary><pre>{e(errors)}</pre></details></section><footer>仅汇总持久化执行记录。哈希证明制品一致性，不认证身份；不等于人工技术质量或 Linux 平台验收。</footer></main></html>'''


def publish(root, destination):
    """Exclusive new auxiliary output; never modify the input run or audit."""
    root, destination = Path(root).resolve(), Path(destination)
    run_path = root / 'test-run.json'
    run = json.loads(run_path.read_text())
    if run.get('status') not in ('exited', 'timeout', 'launch_failed'):
        raise ValueError('Need persisted terminal model process')
    task_path = Path(run['tasks'])
    raw_tasks = task_path.read_bytes()
    if hashlib.sha256(raw_tasks).hexdigest() != run['protected_input_hashes'].get(str(task_path)):
        raise ValueError('Original manifest bytes changed')
    manifest = json.loads(raw_tasks)
    audit_path = root / 'staged-execution-audit.json'
    audit = json.loads(audit_path.read_text()) if audit_path.exists() else {}
    summary = summarize(manifest, run, audit)
    summary['input_artifacts_sha256'] = {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (run_path, task_path, audit_path, root / 'staged-execution-failure.json') if path.exists()}
    html = render(summary)
    if destination.resolve() != destination.absolute():
        raise ValueError('Diagnostic destination must not traverse symlinks')
    if destination.resolve() == root or root in destination.resolve().parents and destination.resolve() != root / 'execution-diagnostic':
        raise ValueError('Use dedicated execution-diagnostic or a new external directory')
    destination.mkdir(parents=True, exist_ok=False)
    with (destination / 'diagnostic.json').open('x', encoding='utf-8') as stream:
        json.dump(summary, stream, ensure_ascii=False, indent=2); stream.write('\n')
    with (destination / 'report.html').open('x', encoding='utf-8') as stream: stream.write(html)
    return {'path': str(destination / 'report.html'), 'technical_results_accepted': False,
            'whole_staged_loop_accepted': False}
