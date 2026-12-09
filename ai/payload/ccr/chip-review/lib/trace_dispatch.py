"""Recomputed bounded authority/facet backlog, not LLM scheduling or completion."""
from __future__ import annotations
import copy
import json
from traceability import canonical_hash, TraceError
from trace_assignment import work_id, verify_plan

PAGE_BYTES = 48 * 1024


def build_trace_dispatch(manifest, inventory, results, validate, evidence=None,
                         read_proofs=None, require_read_proof=False,
                         offset=0, limit=20, expect_state=None, index_only=False, plan=None, owner=None):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
        raise TraceError('offset 为非负整数；limit 为 1 至 200')
    if type(index_only) is not bool:
        raise TraceError('index_only 必须为布尔值')
    if offset and expect_state is None:
        raise TraceError('续页必须绑定 --expect-state；不能复用变化队列的 offset')
    if not isinstance(manifest, dict) or manifest.get('format') != 'chip-review-tasks/v2' or manifest.get('scenario') != 'traceability':
        raise TraceError('trace-dispatch 需要原始 traceability manifest')
    if not isinstance(inventory, dict) or inventory.get('format') != 'chip-review-authority-inventory/v1':
        raise TraceError('trace-dispatch 需要完整原始 authority 库存，不接受页投影')
    if owner is not None:
        if not isinstance(owner, str) or owner not in {task['id'] for task in manifest['tasks']}:
            raise TraceError('--task 必须是原始源码 owner，不能使用方面 work_id 或新 task')
        if plan is None:
            raise TraceError('--task 视图需要有效 --plan；不能按名称猜 owner')
    evidence, read_proofs = evidence or {}, read_proofs or []
    # No editable validation/aggregate is accepted. The ordinary verifier owns
    # snapshot, authority, result, read-proof and compiler evidence acceptance.
    validation = validate(manifest, [], evidence, results, inventory, read_proofs, require_read_proof)
    ledger, matrix = validation['completion'], validation['traceability']
    if ledger['invalid_results'] or ledger['counts']['invalid']:
        raise TraceError('选定信封/读取证明有无效输入；先明确每 task 的有效最终尝试')
    assignments = {}
    if plan is not None:
        verify_plan(manifest, inventory, plan, validate)
        assignments = {entry['work_id']: entry for entry in plan['assignments']}
    state = canonical_hash({'manifest_fingerprint': manifest['fingerprint'],
                            'inventory_fingerprint': inventory['fingerprint'],
                            'results': results, 'evidence': evidence, 'read_proofs': read_proofs,
                            'completion': ledger, 'matrix': matrix,
                            **({'plan_fingerprint': plan['fingerprint']} if plan is not None else {}),
                            **({'owner_id': owner} if owner is not None else {})})
    if expect_state is not None and expect_state != state:
        raise TraceError('追溯状态已改变；重新从首页遍历，不能续用旧任务/清单/结果队列')
    originals = {(group['kind'], item['id']): (group, item, index)
                 for index, (group, item) in enumerate((group, item) for group in inventory['lists'] for item in group['items'])}
    queue, total_facets, pending_facets, reviewed_unverified = [], 0, 0, 0
    for row in matrix['rows']:
        required = list(row['required_facets'])
        if matrix['policy']['require_execution']:
            required.append('execution')
        required = list(dict.fromkeys(required))
        total_facets += len(required)
        reviewed_unverified += sum(field not in row['unreviewed_facets'] and row['facets'][field]['state'] == 'unverified' for field in required)
        todo = [field for field in required if field in row['unreviewed_facets']]
        if not todo:
            continue
        group, item, authority_index = originals[(row['kind'], row['id'])]
        pending_facets += len(todo)
        nodes = [{'facet': field,
                  'work_id': work_id(manifest, inventory, row['kind'], row['id'], field),
                  'action': 'resolve_linked_testcase_execution' if field == 'execution' and row['kind'] == 'feature' else 'review_with_original_source_owner'}
                 for field in todo]
        for node in nodes:
            if plan is not None:
                assignment = assignments.get(node['work_id'])
                node['assignment'] = copy.deepcopy(assignment) if assignment else None
        prior_owners = sorted({claim['task_id'] for facet in row['facets'].values() for claim in facet['contributions'] if 'task_id' in claim})
        queue.append({'kind': row['kind'], 'id': row['id'], 'authority_path': group['path'],
                      'authority_sha256': group['sha256'], 'authority_index': authority_index,
                      **({'source_row': item['row'], 'title_cell': item['title_cell']} if index_only else {'item': copy.deepcopy(item)}),
                      'pending': nodes, 'prior_observation_task_ids': prior_owners,
                      'linked_testcase_ids': list(row['testcase_ids']),
                      'owner_policy': 'No owner inferred from name similarity; resolve through original task dispatch and source evidence. No code file/task is split.'})
    global_queue = queue
    if owner is not None:
        queue = []
        for entry in global_queue:
            nodes = [node for node in entry['pending'] if (node.get('assignment') or {}).get('task_id') == owner]
            if nodes:
                queue.append({**entry, 'pending': nodes})
    if offset > len(queue):
        raise TraceError('offset 超过当前待审条目数；重新取得首页')
    value = {'format': 'chip-review-trace-dispatch/v1', 'manifest_fingerprint': manifest['fingerprint'],
             'snapshot_id': manifest['snapshot']['snapshot_id'], 'inventory_fingerprint': inventory['fingerprint'],
             'state_fingerprint': state, 'completion_counts': copy.deepcopy(ledger['counts']),
             'remaining_code_task_count': len(ledger['remaining_task_ids']), 'matrix_status': matrix['status'],
             'authority_counts': copy.deepcopy(inventory['counts']), 'required_facet_count': total_facets,
             'pending_facet_count': pending_facets, 'reviewed_but_unverified_facet_count': reviewed_unverified,
             'rejected_observation_count': len(matrix['rejected_observations']),
             'pending_item_count': len(queue), 'offset': offset, 'requested_limit': limit,
             **({'plan_fingerprint': plan['fingerprint'],
                 'assigned_pending_facet_count': sum(node['work_id'] in assignments for item in global_queue for node in item['pending']),
                 'unassigned_pending_facet_count': sum(node['work_id'] not in assignments for item in global_queue for node in item['pending'])} if plan is not None else {}),
             'view': 'index-only-not-review-input' if index_only else 'complete-pending-items',
             'returned_count': 0, 'next_offset': None, 'byte_budget': PAGE_BYTES,
             'items': [], 'fingerprint': '0' * 64,
             'policy': 'recomputed work backlog only; paging/assignment is not completed review. A valid Unverified observation can be reviewed yet unresolved. No LLM starts or owner guesses.'}
    if owner is not None:
        task = next(task for task in manifest['tasks'] if task['id'] == owner)
        value.update(owner_id=owner, owner_task_fingerprint=task['fingerprint'],
                     owner_pending_facet_count=sum(len(item['pending']) for item in queue),
                     owner_pending_item_count=len(queue), global_pending_item_count=len(global_queue),
                     owner_policy='Only assigned pending facets are projected; complete original items retained. Original source files/task remain whole; global counts and all unassigned work remain pending.')
    def size():
        return len((json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    for entry in queue[offset:offset + limit]:
        value['items'].append(entry)
        value['returned_count'] = len(value['items'])
        end = offset + len(value['items'])
        value['next_offset'] = end if end < len(queue) else None
        if size() > PAGE_BYTES:
            value['items'].pop()
            if not value['items']:
                raise TraceError('单个条目与全部原字段超过页预算；不截断字段、拆条目或删范围')
            value['returned_count'] = len(value['items'])
            value['next_offset'] = offset + len(value['items'])
            break
    if size() > PAGE_BYTES:
        raise TraceError('公共元数据超过页预算；拒绝截断')
    value.pop('fingerprint')
    value['fingerprint'] = canonical_hash(value)
    return value
