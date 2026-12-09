"""Explicit frozen owner planning; never completion or semantic evidence."""
from __future__ import annotations
from traceability import canonical_hash, matrix_policy, TraceError, MAX_ROWS, MAX_TEXT


def work_id(manifest, inventory, kind, identity, facet):
    return canonical_hash({'manifest': manifest['fingerprint'], 'inventory': inventory['fingerprint'],
                           'kind': kind, 'id': identity, 'facet': facet})


def make_plan(manifest, inventory, spec, validate):
    if not isinstance(manifest, dict) or manifest.get('format') != 'chip-review-tasks/v2' or manifest.get('scenario') != 'traceability':
        raise TraceError('trace-plan 需要原始 traceability manifest')
    if not isinstance(inventory, dict) or inventory.get('format') != 'chip-review-authority-inventory/v1':
        raise TraceError('trace-plan 需要完整 authority 库存')
    validate(manifest, [], {}, [], inventory)
    if not isinstance(spec, dict) or set(spec) != {'format', 'assignments'} or spec['format'] != 'chip-review-trace-assignment-spec/v1':
        raise TraceError('分配配置需要 chip-review-trace-assignment-spec/v1 和 assignments')
    declarations = spec['assignments']
    if not isinstance(declarations, list) or not declarations or len(declarations) > MAX_ROWS:
        raise TraceError('assignments 必须非空且未超限')
    policy = matrix_policy(inventory['spec'])
    known = {}
    for group in inventory['lists']:
        for item in group['items']:
            for facet in policy['required_facets'][group['kind']] + (['execution'] if policy['require_execution'] else []):
                identity = work_id(manifest, inventory, group['kind'], item['id'], facet)
                known[identity] = {'item_kind': group['kind'], 'item_id': item['id'], 'facet': facet}
    tasks = {task['id']: task for task in manifest['tasks']}
    assigned, seen = [], set()
    for entry in declarations:
        if not isinstance(entry, dict) or set(entry) != {'work_id', 'task_id', 'source_paths', 'reason'}:
            raise TraceError('每个分配须明确 work_id/task_id/source_paths/reason，不接受隐式 owner 或额外字段')
        identity, owner = entry['work_id'], entry['task_id']
        if not isinstance(identity, str) or identity not in known or identity in seen:
            raise TraceError('work_id 不属于原库存必要方面或重复分配；先修正计划')
        if not isinstance(owner, str) or owner not in tasks:
            raise TraceError('task_id 必须为原始源码 owner，不能新建子任务身份')
        reason = entry['reason']
        if not isinstance(reason, str) or not reason.strip() or len(reason) > MAX_TEXT:
            raise TraceError('每个分配须解释实际源码边界依据；不能仅用名称匹配')
        paths = entry['source_paths']
        if not isinstance(paths, list) or not paths or len(paths) > MAX_ROWS or any(not isinstance(path, str) for path in paths) or len(paths) != len(set(paths)):
            raise TraceError('source_paths 须为非空、不重复的原始路径数组')
        task = tasks[owner]
        own = {path.split(' -> ')[-1] for path in task['files']}
        if any(path not in own or path not in task['target_sha256'] for path in paths):
            raise TraceError('分配依据须来自该原 owner 的冻结目标文件，不能跨 owner、使用删除文件或 live checkout')
        seen.add(identity)
        assigned.append({**entry, **known[identity], 'task_fingerprint': task['fingerprint'],
                         'source_sha256': {path: task['target_sha256'][path] for path in paths}})
    value = {'format': 'chip-review-trace-assignment-plan/v1', 'manifest_fingerprint': manifest['fingerprint'],
             'inventory_fingerprint': inventory['fingerprint'], 'snapshot_id': manifest['snapshot']['snapshot_id'],
             'spec': spec, 'assignments': assigned, 'required_work_count': len(known),
             'assigned_work_count': len(assigned), 'unassigned_work_count': len(known) - len(assigned),
             'policy': 'explicit planning only; source membership does not prove technical association, delivery, execution or completed review. No LLM/session/lock is created.'}
    value['fingerprint'] = canonical_hash(value)
    return value


def verify_plan(manifest, inventory, plan, validate):
    if not isinstance(plan, dict) or plan.get('format') != 'chip-review-trace-assignment-plan/v1' or plan.get('fingerprint') != canonical_hash({key: value for key, value in plan.items() if key != 'fingerprint'}):
        raise TraceError('分配计划格式/指纹不匹配')
    if make_plan(manifest, inventory, plan.get('spec'), validate) != plan:
        raise TraceError('分配计划与冻结 task/authority/源码重新核验不一致')
    return plan
