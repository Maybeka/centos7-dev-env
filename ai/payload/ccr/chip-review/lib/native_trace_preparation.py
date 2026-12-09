"""Original whole-owner staged preparation, Python >=3.12; no model calls."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import sys
from pathlib import Path

import native_preparation_base as harness


def prepare(tasks, authority, output, opencode, model='deepseek/deepseek-flash',
            server=None, roots=None, prefixes=None, context_tokens=500000,
            output_tokens=64000,provider_config=None,defer_occupancy=False,native_major=None):
    tasks, authority, output, opencode = map(Path, (tasks, authority, output, opencode))
    if not opencode.is_absolute() or not opencode.is_file() or not os.access(opencode, os.X_OK):
        raise ValueError('Approved native OpenCode executable requires an executable absolute path')
    manifest = harness.review.load_json(tasks)
    if manifest.get('scenario') != 'traceability':
        raise ValueError('Staged trace preparation requires the original traceability manifest')
    # First full source pass only. Cross-process owner/session restoration is
    # deliberately not guessed from a completed envelope or a task name.
    run = harness.prepare(tasks, [], output.resolve(), model, authority=authority,
                          mcp_server=server, filelist_root_env=roots,
                          filelist_prefix_env=prefixes, context_tokens=context_tokens,
                          output_tokens=output_tokens,provider_config=provider_config)
    output = output.resolve()
    if native_major is not None:
        if native_major not in (1,2):raise ValueError('Unsupported native configuration version')
        run['native_major']=native_major
    result_dir = Path(run['work'])/'output'
    attempts = result_dir/'attempts'
    planning = result_dir/'planning'
    attempts.mkdir()
    planning.mkdir()
    coord = result_dir/'coord'
    config = harness.review.load_json(output/'opencode.json')
    authority_command = f'chip-review authority --tasks {run["tasks"]} --inventory {run["authority"]} --page'
    attempts_by_owner = {}
    # Final path is never filled by copying a source result. Source and final
    # are distinct preserved attempts, selected explicitly after real review.
    for task in manifest['tasks']:
        owner = task['id']
        agent = config['agent']['ccr-'+owner]
        initial = attempts/(owner+'-source.json')
        corrected = attempts/(owner+'-corrected.json')
        followups = [attempts/(owner+f'-followup-{index:02}.json') for index in range(1,15)]
        final = result_dir/(owner+'.json')
        attempts_by_owner[owner] = {
            'source':str(initial), 'followups':list(map(str,followups)), 'corrected':str(corrected)}
        agent['prompt'] = agent['prompt'].split('\n追溯权威 inventory：')[0]
        agent['prompt'] = agent['prompt'].replace(
            '只写指定结果信封', '只写当前阶段明确指定的原 owner 结果信封')
        agent['prompt'] += (
            f'\n本次是源码优先的分阶段审查。首次调用完整审查全部原 task 文件，只写 {initial}，'
            f'不要写旧聚合占位路径 {final}。此阶段不要为了填矩阵遍历全部 authority，'
            '不要用未经实际审查的 Unverified 观察填满必要方面。'
            '在返回说明中报告有源码依据的职责、资源配置和与清单相关的关联线索；'
            '不能单凭名称推断业务关联。线索不是已审查的 traceability_observation。'
            '后续仅主 agent 用实际 task_id 续接本会话时，审查它明确分配的方面。'
            '续查依据必须包括原条目完整字段/章节以及原文件边界；未收到完整条目则请求主 agent 续页，'
            '不能拿 index-only 摘要当审查输入。跨 owner 依赖报告限制，不读取其他 owner 输出。'
            f'若需直接取条目，使用 {authority_command} --offset 原条目authority_index --limit 1；'
            '非零 offset 同时传库存 fingerprint 的 --expect-inventory。'
            f'每次同 owner 续查的累计 v2 信封写到主 agent 明确指定的下一个新 followup 路径，'
            f'可用路径 {json.dumps(list(map(str,followups)),ensure_ascii=False)}；保留 {initial} 和全部前次尝试，不覆盖它们。'
            '每次最终信封保留此前已完成的全部有效发现、前瞻项、观察和完整 file_coverage，'
            '不能丢失以前批次，不能把未分配方面自动标为已审查。'
            '若确需修订或撤回旧项，在累计 stage_changes 对象数组显式记录 category、'
            'previous_fingerprint（旧项完整对象SHA-256）、replacement_fingerprint（新项完整对象SHA-256，撤回为null）、'
            'reason（具体证据/理由）、count（正整数，通常1）；保留全部旧stage_changes。'
            '只改措辞或状态也须显式修订；显式修订不是人工批准。'
            f'如果主 agent 返回精确结构拒绝原因，只允许一次同会话聚焦修正，写到 {corrected}；'
            '保留先前 source/final，不删候选，不补假证据。'
            '源码读不全则 failed，不能启动新 owner 掩盖失败；运行通过不能从静态阅读推导。')
        for permission in ('read','edit'):
            # Remove legacy final target access: all revisions are separate
            # owner-bound attempts, never silent edits of one mutable final.
            agent['permission'][permission].update({k:'deny' for k in harness.path_rules(
                [final]) if k!='*'})
            agent['permission'][permission].update({k:v for k,v in harness.path_rules(
                [initial,corrected,*followups]).items() if k!='*'})
    for command in ('trace-plan','trace-dispatch','trace-coordinate'):
        config['permission']['bash'][
            f'chip-review {command} --tasks {run["tasks"]} --authority {run["authority"]} *'] = 'allow'
        config['permission']['bash'][f'chip-review {command} --help'] = 'allow'
    run['owner_attempt_paths'] = {owner:[paths['source'],*paths['followups'],paths['corrected']]
                                 for owner,paths in attempts_by_owner.items()}
    run['staged_attempts'] = attempts_by_owner
    stage_inputs = {}
    for owner,paths in attempts_by_owner.items():
        detail = Path(run['work'])/'input'/(owner+'-stage-paths.json')
        harness.dump(detail,{'format':'chip-review-stage-path-input/v1','task_id':owner,
                            'manifest_fingerprint':manifest['fingerprint'],
                            'original_dispatch':run['owner_dispatch'][owner],'attempts':paths,
                            'policy':'Fixed paths only, not a replacement task or review result.'})
        detail.chmod(0o444)
        run['protected_input_hashes'][str(detail)] = hashlib.sha256(detail.read_bytes()).hexdigest()
        stage_inputs[owner] = str(detail)
        config['agent']['ccr-'+owner]['permission']['read'].update(
            {k:v for k,v in harness.path_rules([detail]).items() if k!='*'})
    stage_index = Path(run['work'])/'input/stage-path-index.json'
    harness.dump(stage_index,{'format':'chip-review-stage-path-index/v1',
                             'manifest_fingerprint':manifest['fingerprint'],'owners':stage_inputs})
    stage_index.chmod(0o444)
    harness.dump(output/'opencode.json',config)
    run['protected_input_hashes'][str(stage_index)] = hashlib.sha256(stage_index.read_bytes()).hexdigest()
    run['staged_path_inputs'] = stage_inputs
    run['staged_path_index'] = str(stage_index)
    run['staged_planning_dir'] = str(planning)
    run['staged_coord_dir'] = str(coord)
    prompt = (
        f'使用 chip-review Skill 执行源码优先的全量追溯审查。原 manifest {run["tasks"]}，'
        f'完整 authority {run["authority"]}。保持所有原 task、文件、条目、必要方面及冻结版本。'
        '这是第一轮完整源码审查；没有预填分配计划，不能按名称猜出一张已确认关联表。'
        '先 status/dispatch 查原任务；按对应 ccr-task-NNN 逐步启动完整原任务，'
        '最多 3 个实际尚未返回的子 agent；等待至少一个返回再启动下一个。'
        '首次派发明确是源码阶段，要求写各自 source 尝试，完整文件不拆到不同 owner。'
        '保存实际 task 工具返回的会话句柄，不能编造或用 task 名代替 task_id。'
        '源码阶段返回不自动等于矩阵完成。取得原生读取证明并使用它重算账本；'
        'missing/failed/invalid 保留，缺读证据不能仅相信 completed 声明。'
        f'原 owner 的固定阶段路径索引：{stage_index}；只读取当前要调度 owner 的只读阶段路径文件，'
        '不把所有 owner 的 16 阶段路径一次塞进启动提示。索引/路径文件不是原始 manifest 的替代输入。'
        f'完整只读原 task 详情：{json.dumps(run["owner_dispatch"],ensure_ascii=False)}。'
        '根据实际源码审查关联线索和完整 authority 条目逐步规划必要方面；'
        '使用 trace-dispatch 的全局 index-only 页取得 work_id/authority_index，'
        'index-only 不能作为 owner 技术审查输入。未能定位的条目保留全局 unassigned，'
        '如确需业务信息才提问，不能编造 Feature/Testcase 身份或替用户批准关联。'
        f'将有源码边界依据的分配 spec 写到 {planning} 的新文件；'
        '格式 chip-review-trace-assignment-spec/v1，assignments 每项只含 '
        'work_id/task_id/source_paths/reason。task_id/source_paths 必须属于原 owner；'
        'reason 说明实际证据边界，不只是名称。'
        f'调用 chip-review trace-plan --tasks {run["tasks"]} --authority {run["authority"]} '
        '--spec 实际新spec --output 实际新plan。保留每次 spec/plan，不覆盖旧文件。'
        f'有有效 plan 后以固定 --coord-dir {coord} 调用 trace-coordinate init；'
        '后续改分工只在全部 claim 已实际返回并 release、active=0 时 select 新计划，'
        '不要用新 coord-dir 绕过占用。claim/release 不是已审查/已完成。'
        '每次续查先 trace-coordinate claim 原 owner；再 trace-dispatch '
        f'--tasks {run["tasks"]} --authority {run["authority"]} --plan 实际plan --task 原owner，'
        '同时传每个实际选定 --result/--read-proof/--evidence。按实际 next_offset/expect-state '
        '取得该 owner 已分配待审方面的完整条目，分页到 null；不要求它遍历全部库存。'
        '将完整条目和分配方面交给该原 owner，以 task 工具 task_id 续接此前实际会话，'
        '不能另建会话或改原源码所有权。只能在实际返回后 release 对应 claim_id；'
        '最多 3 个活动 claim，同时计算尚未返回的源码阶段调用，合计不超过 3。'
        '每个 owner 总计最多 16 次 task 调用，其中最多一次针对精确结构错误的修正；'
        '耗尽则保留待审，不启动新 owner、不无限重试。'
        '每批续查后重新捕获实际原生读取证明；不能用旧证明证明新的技术结论正确。'
        '每次续查明确指定下一个尚不存在的 followup 路径，最多 14 批，不能覆盖旧尝试。'
        '每次聚合每个 task 只选一份实际尝试：有 corrected 选 corrected，否则选序号最大的 '
        '实际 followup，否则选 source。有失败/无效新尝试不能静默回退旧 completed。'
        '只传实际存在的文件；保留所有旧尝试，主 agent 不编写、复制或修补 owner 结果。'
        '全局 trace-dispatch 的 required/pending/unassigned 计数才是全矩阵范围；'
        '某个 owner 页为空不能代表全局完成，记录 unresolved 与未审查方面。'
        f'最终实际 collect/validate（含原 --authority {run["authority"]} 和所有选定证明/工具证据）'
        f'/report 到 {result_dir}/findings.json、validation.json、report.html。'
        '中文说明，保留必要英文术语/代码；解释机器接受与人工技术接受的区别。'
        '预算耗尽时保留 partial/failed 原因，不缩小范围、不倒填 Unverified 消队列。'
        '原 manifest 审查委托：'+json.dumps(run['commissioning'],ensure_ascii=False)+
        '。按委托处理未知未来计划，不将输入线索当已确认业务事实。')
    (output/'prompt.txt').write_text(prompt,encoding='utf-8')
    for path in (output/'prompt.txt',output/'opencode.json',Path(__file__),Path(harness.__file__)):
        run['protected_input_hashes'][str(path.resolve())] = hashlib.sha256(path.read_bytes()).hexdigest()
    run.update(staged_trace_candidate={
        'format':'chip-review-source-first-native-candidate/v1',
        'phase':'offline_preparation_only', 'preassigned_plan':False,
        'execution_enabled':False, 'native_call_audit_ready':False,
        'attempt_selection_audit_ready':False, 'selected_proof_report_comparison_ready':False,
        'quality_or_platform_accepted':False, 'max_active_owners':3,
        'max_calls_per_owner':16,
        'remaining_gate':'Implement and test independent stage/session/claim/attempt/proof auditing before paid execution.'})
    run['original_remaining_task_ids'] = list(run['remaining_task_ids'])
    run['scope'] = 'Original full trace scope retained; source-first offline candidate only, no model or platform acceptance.'
    harness.dump(output/'test-run.json',run)
    # Attach last: pins the final config and prompt, not the intermediate one.
    run = harness.attach_native_delivery(output,run,opencode.resolve())
    return attach_receipt_bridge(output,run,defer_occupancy=defer_occupancy)


def attach_receipt_bridge(output,run,*,defer_occupancy=False):
    """Pin final primary-only receipt entry; execution gate remains closed."""
    if run.get('status')!='prepared' or run.get('staged_bridge') or (output/'events.jsonl').exists():
        raise ValueError('Attach stage bridge only once to fresh preparation')
    harness.execution_environment(output,run)
    work = Path(run['work'])
    bridge = work/'bin/ccr-stage'
    root = work/'output/stage-receipts'
    reports = work/'output/stage-reports'
    occupancy_dir = work/'output/stage-occupancy'
    if any(path.exists() for path in (bridge,root,reports,occupancy_dir)):
        raise ValueError('Existing stage artifacts retained')
    root.mkdir();reports.mkdir();occupancy_dir.mkdir()
    config = harness.review.load_json(output/'opencode.json')
    legacy = Path(run['native_delivery_bridge'])
    config['permission']['bash'][str(legacy)+' *'] = 'deny'
    config['permission']['bash'][str(bridge)+' *'] = 'allow'
    old_coord=f'chip-review trace-coordinate --tasks {run["tasks"]} --authority {run["authority"]} '
    config['permission']['bash'][old_coord+'*']='deny'
    config['permission']['bash'][old_coord+'--help']='allow'
    for directory in (root,reports,occupancy_dir,work/'output/native-delivery',work/'output/attempts'):
        config['permission']['edit'].update({k:'deny' for k in harness.path_rules([directory],'/*') if k!='*'})
    if run.get('native_major',2 if run['model'].split('/',1)[0]!='deepseek' else 1)==2:
        config=harness.opencode_compat.native_config(config,work)
    harness.dump(output/'opencode.json',config)
    native = copy.deepcopy(run['native_delivery_binding'])
    native['config_sha256'] = hashlib.sha256((output/'opencode.json').read_bytes()).hexdigest()
    library=(harness.ROOT/'lib').resolve()
    native['runtime_module_root']=str(library)
    for path in sorted(library.rglob('*.py')):
        if any(part.is_symlink() for part in (path,*path.parents)) or not path.is_file():
            raise ValueError('Runtime module must be an ordinary local file')
        native['runtime_sha256'][str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    slots = {owner:{'source':paths['source'],
                    **{f'followup-{index:02}':path for index,path in enumerate(paths['followups'],1)},
                    'corrected':paths['corrected']} for owner,paths in run['staged_attempts'].items()}
    binding = {'receipts':{'delivery':native,'output':str(root),'slots':slots},
               'reports':str(reports),'occupancy':str(occupancy_dir),'authority':run['authority'],
               'authority_sha256':hashlib.sha256(Path(run['authority']).read_bytes()).hexdigest()}
    from staged_bridge import occupancy_binding
    from staged_occupancy import transaction
    if not defer_occupancy:transaction(occupancy_binding(binding),'init')
    run['occupancy_initialization_deferred']=defer_occupancy
    # Re-pin disabled legacy capability too; neither stale config nor a bypass
    # of attempt preservation is made available to the main or child agents.
    legacy.chmod(0o755)
    legacy.write_text('#!'+sys.executable+'\nimport sys\nsys.path.insert(0,'+repr(str(harness.ROOT/'lib'))+')\nfrom native_delivery import main\nsys.exit(main('+repr(native)+'))\n',encoding='utf-8')
    legacy.chmod(0o555)
    bridge.write_text('#!'+sys.executable+'\nimport sys\nsys.path.insert(0,'+repr(str(harness.ROOT/'lib'))+')\nfrom staged_bridge import main\nsys.exit(main('+repr(binding)+'))\n',encoding='utf-8')
    bridge.chmod(0o555)
    prompt = (output/'prompt.txt').read_text()
    prompt = prompt.split(' 每个实际 owner 返回后，使用受限桥 ')[0]
    prompt += (f' 源码派发前先用 {bridge} --action claim --task 原owner --slot source，取得 claim_id；'
               '最多 3 个统一活动占用，不能另建账本或自动过期。'
               f'每个实际 owner 返回后用 {bridge} --action seal --task 原owner --slot 当前阶段 '
               '--session 实际返回的原会话ID --claim-id 此次实际claim_id，封存不可覆盖的原结果和该会话的原生读取证明。'
               f'封存后用 {bridge} --action release --task 原owner --slot 当前阶段 --claim-id 此次实际claim_id。'
               '未返回或没有有效封存时不能释放。原提示中的 trace-coordinate 不用于本候选派发，旧占用旁路已禁止。'
               f'专项续查前用 {bridge} --action claim --task 原owner --slot 下一followup '
               '--session 原实际会话 --plan 固定planning目录的实际计划文件；该入口核验原源码完成、原会话和已分配待审方面，'
               '将准入与计划哈希记录到同一占用事件，封存前再次核验。不能换计划或改用别的占用目录。'
               f'只有机器识别到原信封的具体结构错误时，才用 {bridge} --action claim --task 原owner '
               '--slot corrected --session 原实际会话，最多一次；不能把技术失败、读取不全或超时改称结构问题。'
               '主 agent 不改 owner 内容；将返回的原结构错误交给同一 owner 修正，仍封存/释放对应 claim。'
               '实际调用/写出审计仍待完成，候选流程禁止实际付费执行。'
               f'通过 {bridge} --action status（可 --task 原owner）取得精确选定 owner.result/owner.delivery.proof；'
               'status 的 occupancy 同时提供当前固定账本的活动 claim 与剩余容量，不证明进程存活或 task 已返回。'
               f'结果无效导致 status 拒绝时，可用 {bridge} --action occupancy-status（可 --task 原owner）'
               '只读查看活动 claim；它不选择技术结果、不修复失败、不授权释放未封存占用或重新启动 owner。'
               '未记录或封存失败保留失败，不能手写、复制或修改回执/封存结果，不能回退旧完成。'
               '每次 status/dispatch/trace-dispatch/trace-coordinate/collect/validate 使用该选择的实际结果与证明。'
               f'最终还必须实际调用 {bridge} --action report，在固定目录保存同一选择的 findings/validation/HTML；'
               '返回的报告路径为最终模型报告，不要求它位于旧 output/report.html 占位路径。'
               '此前 prompt 中的普通 collect/validate/report 可用于检查，但不得拿不同结果/证明的旧报告充当最终结果。'
               '该桥不调用模型，不生成 owner 技术观察；content consistency 不是语义、claim/concurrency 或 Linux 验收。')
    (output/'prompt.txt').write_text(prompt,encoding='utf-8')
    run['native_delivery_binding'] = native
    run['staged_bridge'] = str(bridge)
    run['staged_bridge_binding'] = binding
    run['staged_trace_candidate']['primary_receipt_entry_configured'] = True
    run['staged_trace_candidate']['actual_model_receipt_use_verified'] = False
    run['staged_trace_candidate']['facet_claim_admission_configured'] = True
    run['staged_trace_candidate']['correction_claim_admission_configured'] = True
    for path in (legacy,bridge,output/'opencode.json',output/'prompt.txt',
                 *[Path(name) for name in native['runtime_sha256']]):
        run['protected_input_hashes'][str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    harness.dump(output/'test-run.json',run)
    return run



