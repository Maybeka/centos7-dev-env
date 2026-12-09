"""Cooperative local owner claims, never LLM sessions or completed reviews.

All dispatchers must use the same local coordination directory. Persisted claims
do not expire: a dead main process does not establish that its children stopped.
"""
from __future__ import annotations
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time
import uuid

from trace_assignment import verify_plan, work_id
from traceability import canonical_hash, TraceError

MAX_BYTES = 10 * 1024 * 1024
MAX_EVENTS = 2000
CAPACITY = 3
STATE = 'trace-coordinate.json'
LOCK = '.ccr-trace-coordinate.lock'


def checked_reason(reason):
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 16384:
        raise TraceError('claim/release 必须提供非空 reason（最多 16384 字符）')
    return reason


def replay(state, manifest, inventory, validation):
    expected = {'format', 'manifest_fingerprint', 'inventory_fingerprint', 'snapshot_id',
                'max_active_owners', 'events', 'fingerprint'}
    if (not isinstance(state, dict) or set(state) != expected or
        state['format'] != 'chip-review-trace-coordinate/v1' or
        state['fingerprint'] != canonical_hash({k: v for k, v in state.items() if k != 'fingerprint'}) or
        state['manifest_fingerprint'] != manifest['fingerprint'] or
        state['inventory_fingerprint'] != inventory['fingerprint'] or
        state['snapshot_id'] != manifest['snapshot']['snapshot_id'] or
        type(state['max_active_owners']) is not int or state['max_active_owners'] != CAPACITY):
        raise TraceError('协调账本与原 manifest/库存/并发策略不匹配，拒绝重建或覆盖')
    events = state['events']
    if not isinstance(events, list) or not events or len(events) > MAX_EVENTS:
        raise TraceError('协调事件为空或超限；保留账本，不静默截断')
    active, seen, plan, previous = {}, set(), None, None
    for index, row in enumerate(events):
        if (not isinstance(row, dict) or set(row) != {'sequence', 'previous', 'event', 'fingerprint'} or
            type(row['sequence']) is not int or row['sequence'] != index or row['previous'] != previous or
            row['fingerprint'] != canonical_hash({k: v for k, v in row.items() if k != 'fingerprint'})):
            raise TraceError('协调事件链不一致，拒绝继续派发')
        event = row['event']
        if not isinstance(event, dict):
            raise TraceError('协调事件格式无效')
        action = event.get('action')
        if action == 'select':
            if set(event) != {'action', 'plan'} or active:
                raise TraceError('存在活动 owner 时不能切换分工计划')
            # Reuse this command's fresh original-input validation, not a stored
            # validation document; every historical plan is reconstructed too.
            plan = verify_plan(manifest, inventory, event['plan'], lambda *args: validation)
        elif action == 'claim':
            if (plan is None or set(event) != {'action', 'claim_id', 'task_id', 'task_fingerprint', 'work_ids', 'code_review_pending', 'plan_fingerprint', 'reason'} or
                not isinstance(event['claim_id'], str) or not re.fullmatch(r'[0-9a-f]{32}', event['claim_id']) or
                event['claim_id'] in seen or not isinstance(event['task_id'], str) or event['task_id'] in active or len(active) >= CAPACITY or
                event['plan_fingerprint'] != plan['fingerprint']):
                raise TraceError('重复/超并发/过期 owner 占用事件')
            checked_reason(event['reason'])
            owners = {task['id']: task for task in manifest['tasks']}
            if (event['task_id'] not in owners or event['task_fingerprint'] != owners[event['task_id']]['fingerprint'] or
                type(event['code_review_pending']) is not bool):
                raise TraceError('占用须绑定原源码 owner；code_review_pending 是派发时状态，不是完成证明')
            allowed = {entry['work_id'] for entry in plan['assignments'] if entry['task_id'] == event['task_id']}
            ids = event['work_ids']
            if (not isinstance(ids, list) or (not ids and not event['code_review_pending']) or any(not isinstance(identity, str) for identity in ids) or
                len(ids) != len(set(ids)) or not set(ids).issubset(allowed)):
                raise TraceError('owner 占用不属于当时选定的原分配计划')
            seen.add(event['claim_id'])
            active[event['task_id']] = event
        elif action == 'release':
            if plan is None or set(event) != {'action', 'claim_id', 'reason'}:
                raise TraceError('释放事件格式无效')
            checked_reason(event['reason'])
            matches = [task for task, claim in active.items() if claim['claim_id'] == event['claim_id']]
            if len(matches) != 1:
                raise TraceError('claim_id 已释放或不属于活动 owner；拒绝释放新尝试')
            del active[matches[0]]
        else:
            raise TraceError('未知协调事件')
        previous = row['fingerprint']
    if plan is None:
        raise TraceError('缺少原分配计划')
    return plan, active


def append(state, event):
    if len(state['events']) >= MAX_EVENTS:
        raise TraceError('协调事件达到上限；保留记录并显式处理，不自动清空')
    row = {'sequence': len(state['events']),
           'previous': state['events'][-1]['fingerprint'] if state['events'] else None, 'event': event}
    row['fingerprint'] = canonical_hash(row)
    state['events'].append(row)
    state['fingerprint'] = canonical_hash({k: v for k, v in state.items() if k != 'fingerprint'})


def regular(path):
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode) or path.is_symlink() or path.stat().st_nlink != 1:
        raise TraceError('协调文件必须为普通非链接文件')


def store(directory, state):
    raw = (json.dumps(state, ensure_ascii=False, indent=2) + '\n').encode()
    if len(raw) > MAX_BYTES:
        raise TraceError('协调账本超过 10 MiB；不截断或丢失历史')
    target = directory / STATE
    if target.exists() or target.is_symlink():
        regular(target)
    fd, name = tempfile.mkstemp(prefix='.ccr-coordinate-new-', dir=directory)
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        parent_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
    finally:
        if temporary.exists():
            temporary.unlink()


def coordinate(directory, action, manifest, inventory, plan, validate, *, task_id=None,
               claim_id=None, reason=None, results=None, evidence=None, read_proofs=None,
               require_read_proof=False, lock_timeout=5.0):
    if action not in {'init', 'status', 'select', 'claim', 'release'}:
        raise TraceError('未知协调操作')
    if (action == 'claim' and (not isinstance(task_id, str) or claim_id is not None) or
        action == 'release' and (task_id is not None or not isinstance(claim_id, str)) or
        action not in {'claim', 'release'} and (task_id is not None or claim_id is not None or reason is not None)):
        raise TraceError('task/claim-id/reason 与协调操作不匹配')
    if action in {'claim', 'release'}:
        checked_reason(reason)
    if not isinstance(manifest, dict) or not isinstance(manifest.get('snapshot'), dict) or not isinstance(manifest['snapshot'].get('root'), str):
        raise TraceError('协调操作需要原始快照 manifest')
    if isinstance(lock_timeout, bool) or not isinstance(lock_timeout, (int, float)) or not 0 < lock_timeout <= 60:
        raise TraceError('lock-timeout 必须大于零且不超过 60 秒')
    directory = Path(directory).absolute()
    if any(part.is_symlink() for part in [directory, *directory.parents]):
        raise TraceError('协调目录及父目录不能是链接；使用同一个实际本地路径')
    if directory.resolve().is_relative_to(Path(manifest['snapshot']['root']).resolve()):
        raise TraceError('协调目录不能写入冻结源码')
    if action == 'init':
        directory.mkdir(parents=True, exist_ok=True)
    elif not directory.is_dir():
        raise TraceError('协调目录尚未初始化；不自动重建丢失的占用账本')
    lock_path = directory / LOCK
    if action != 'init' and not lock_path.exists():
        raise TraceError('协调锁文件丢失；拒绝创建另一把锁')
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        regular(lock_path)
        deadline = time.monotonic() + lock_timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TraceError('协调锁等待超时；不绕过锁、重建目录或抢占 owner')
                time.sleep(min(0.05, max(0, deadline-time.monotonic())))
        if os.fstat(fd).st_ino != lock_path.stat().st_ino:
            raise TraceError('协调锁文件被替换；停止派发')
        validation = validate(manifest, [], evidence or {}, results or [], inventory,
                              read_proofs or [], require_read_proof)
        if validation['completion']['invalid_results'] or validation['completion']['counts']['invalid']:
            raise TraceError('选定最终信封/读取证明无效；不能据此派发')
        verify_plan(manifest, inventory, plan, lambda *args: validation)
        target = directory / STATE
        if action == 'init':
            if any(path.name != LOCK for path in directory.iterdir()):
                raise TraceError('初始化目录非空；不覆盖原账本或用户文件')
            state = {'format': 'chip-review-trace-coordinate/v1', 'manifest_fingerprint': manifest['fingerprint'],
                     'inventory_fingerprint': inventory['fingerprint'], 'snapshot_id': manifest['snapshot']['snapshot_id'],
                     'max_active_owners': CAPACITY, 'events': []}
            append(state, {'action': 'select', 'plan': plan})
        else:
            regular(target)
            with target.open('rb') as stream:
                raw = stream.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise TraceError('协调账本超过 10 MiB')
            try:
                state = json.loads(raw)
            except ValueError as error:
                raise TraceError('协调账本不是完整 JSON；拒绝重置') from error
        selected, active = replay(state, manifest, inventory, validation)
        new_claim = None
        if action == 'select':
            if active:
                raise TraceError('仍有活动 owner；确认它们停止并显式释放后才能换计划')
            append(state, {'action': 'select', 'plan': plan})
        elif selected['fingerprint'] != plan['fingerprint']:
            raise TraceError('另一份计划已选定；不能绕过同一目录的分工控制')
        if action == 'claim':
            if task_id in active:
                raise TraceError('原 owner 已占用；不重复启动，也不自动抢占')
            if len(active) >= CAPACITY:
                raise TraceError('已有三个活动 owner；等待实际任务返回并释放，不扩大并发')
            pending = {work_id(manifest, inventory, row['kind'], row['id'], facet)
                       for row in validation['traceability']['rows'] for facet in row['unreviewed_facets']}
            owner = next((task for task in manifest['tasks'] if task['id'] == task_id), None)
            if owner is None:
                raise TraceError('未知原源码 owner；不能添加投影或新的任务身份')
            code_pending = next(row for row in validation['completion']['tasks'] if row['task_id'] == task_id)['status'] != 'completed'
            ids = [entry['work_id'] for entry in plan['assignments'] if entry['task_id'] == task_id and entry['work_id'] in pending]
            if not ids and not code_pending:
                raise TraceError('该原 owner 的源码已完成且没有已分配的未审方面；不能重复派发已审工作')
            new_claim = {'action': 'claim', 'claim_id': uuid.uuid4().hex, 'task_id': task_id,
                         'task_fingerprint': owner['fingerprint'], 'code_review_pending': code_pending,
                         'work_ids': ids, 'plan_fingerprint': plan['fingerprint'], 'reason': reason}
            append(state, new_claim)
        elif action == 'release':
            append(state, {'action': 'release', 'claim_id': claim_id, 'reason': reason})
        selected, active = replay(state, manifest, inventory, validation)
        if action != 'status':
            store(directory, state)
        return {'format': 'chip-review-trace-coordinate-status/v1', 'coord_dir': str(directory),
                'manifest_fingerprint': manifest['fingerprint'], 'inventory_fingerprint': inventory['fingerprint'],
                'plan_fingerprint': selected['fingerprint'], 'coordinate_fingerprint': state['fingerprint'],
                'action': action, 'new_claim_id': new_claim['claim_id'] if new_claim else None,
                'max_active_owners': CAPACITY, 'active_owner_count': len(active), 'event_count': len(state['events']),
                'active_owners': [{'task_id': task, 'claim_id': value['claim_id'], 'work_count': len(value['work_ids']),
                                   'code_review_pending_at_claim': value['code_review_pending']}
                                  for task, value in sorted(active.items())],
                'completion_counts': validation['completion']['counts'],
                'policy': 'Cooperative local dispatch claims only. All dispatchers must share this directory; separate directories do not coordinate. No child/session starts, no expiry, no completed review or execution proof.'}
    finally:
        os.close(fd)
