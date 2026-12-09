"""Offline original full-scope trace preparation for native V1 review.

Creates no native sessions, model requests or review completions. Other
scenarios remain on the ordinary CCR workflow; no implicit scope conversion.
"""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import sys

import native_preparation_base as base
import native_trace_preparation as trace
import native_gate_bootstrap as bootstrap
import native_gate_config
import native_configured_provider
import native_sdk_seed
import source_phase_contract


def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def primary_instruction(run):
    return (
        '你是本次 CCR 原生审查的主 agent。用户在当前会话明确提出技术审查后才执行，'
        '离线准备或打开界面本身不是审查委托。先加载 chip-review Skill；其普通流程不能替代下面的原完整绑定。'
        f'冻结 manifest：{run["tasks"]}；完整 authority：{run["authority"]}；'
        f'唯一 primary 阶段入口：{run["staged_bridge"]}；源码边界：{run["snapshot"]["root"]}。'
        f'原阶段路径索引：{run["staged_path_index"]}；所有子 agent 的 task/source/result 已固定。'
        '不要重新 prepare、改规则/快照/清单、缩小文件集合，或把全部源码放进主会话。'
        '分页遍历 chip-review dispatch 的原 pending owner，保持原 ledger/cursor，读取每个 owner 的完整 task detail。'
        '逐步用原生 task 的 subagent_type=ccr-task-NNN 派发；同 owner 续查使用实际返回的 task_id，不能拿 owner 名作会话 ID。'
        '本 V1 宿主启用原生后台子 agent；工具 schema 提供 background 时使用 background=true，以便监督器观察尚未结束的 owner。'
        '派发前通过唯一阶段入口 claim source，保留实际 claim_id；最多三个活动占用。'
        '子 agent 完整读取本 owner 的全部文件，截断须在同会话继续，只写明确指定的阶段结果。'
        '首次 source 派发先读取该 owner 阶段路径文件中的 source_contract，'
        '将冻结约定的 dispatch_prompt 原样作为原生 task 的 prompt；可补充有出处的业务上下文，'
        '不要自行摘写规则、发明结果 schema 或把可选材料不足改写为整个阶段必须 failed。'
        'source 只完成静态审查，缺少可选运行/覆盖材料时限制相关主张，不追加全矩阵完成前提。'
        '后台监督器负责同服务导出、完整读取/回执核验与成功或失败收尾。'
        '不要自行调用 seal/release、写回执/账本、重建宿主或用普通 collect/report 绕过它；task/background 返回不是审查完成。'
        '后台 source 返回后，用原阶段入口 --action await-stage --task OWNER --slot source --claim-id ORIGINAL_CLAIM_ID。'
        'pending 时对同一 claim 继续等待，不重复派发。machine_completed 后按原账本继续余下任务或出具本次约定范围的报告。'
        '用 status 查询选定结果和证明，必要时用 occupancy-status 查询占用。'
        'requires_explicit_recovery 表示需要处理的原失败，历史 claim_retained 与当前 claim_active_now 不同。'
        '不能把技术失败、超时或完整读取不足当作结构纠正；未提供原生恢复操作时保留并请求人工方向，不自行伪造 corrected claim。'
        '源码已独立准入后，按实际源码关联及全 backlog 用 trace-plan 分配条目×方面，'
        '给对应原 owner 完整条目字段而非 index-only 摘要，再通过固定阶段入口 claim 下一 followup，使用原实际 session 和固定 plan。'
        '同 owner 累计结果保留前次内容；空局部页、重复无进展或 released claim 都不等于全局完成。'
        '后台收尾下一阶段后再决定新的委托，不能自动过期占用或绕过三并发限制。'
        '缺少完成当前静态审查必须的输入/权限/工具时才按实际 pending/failed；'
        '可选运行材料不足仅限制对应主张，不能一概改成整个 source failed。'
        '只能按已提供的窄恢复操作处理，不反复换命令探测。'
        '最终仅通过原阶段入口 report 输出当前选定输入和 native-admission 门禁核验的 HTML，'
        '中文解释，允许英文术语与代码；明确源文件/方面/矩阵未审查项，机器一致性不等于人工技术批准。'
        '审查委托：'+json.dumps(run['commissioning'],ensure_ascii=False))


def prepare(tasks,authority,output,opencode,*,model='deepseek/deepseek-flash',user_config=None,
            server=None,roots=None,prefixes=None,context_tokens=500000,output_tokens=64000,environment=None,
            continuation_plan=None,continuation_source=False,continuation_facet=False,continuation_facet_dispatch=False,
            continuation_facet_delivery=False,continuation_facet_context=False,continuation_facet_commit=False):
    output=Path(output).resolve();opencode=Path(opencode).absolute()
    if type(continuation_source) is not bool or continuation_source and continuation_plan is None:
        raise ValueError('Explicit source-only continuation requires an original plan')
    if (type(continuation_facet) is not bool or continuation_facet and continuation_plan is None
            or continuation_source and continuation_facet):
        raise ValueError('One explicit source OR facet continuation with an original plan required')
    if type(continuation_facet_dispatch) is not bool or continuation_facet_dispatch and not continuation_facet:
        raise ValueError('Explicit facet dispatch protocol requires the original facet continuation plan')
    if type(continuation_facet_delivery) is not bool or continuation_facet_delivery and not continuation_facet_dispatch:
        raise ValueError('Explicit facet delivery requires a new original facet dispatch configuration')
    if type(continuation_facet_context) is not bool or continuation_facet_context and not continuation_facet_delivery:
        raise ValueError('Explicit handoff context delivery requires a fresh facet delivery configuration')
    if type(continuation_facet_commit) is not bool or continuation_facet_commit and not continuation_facet_context:
        raise ValueError('Explicit facet commit requires a fresh context-enabled preparation')
    continuation_mode='facet' if continuation_facet else 'source' if continuation_source else 'report'
    inherited=None
    if continuation_plan is not None:
        import native_continuation_plan as plans
        inherited=base.review.load_json(Path(continuation_plan))
        plans.verify(inherited,tasks,authority)
        output=plans.destination(inherited,tasks,output)
    working_environment=dict(os.environ if environment is None else environment)
    major=base.opencode_compat.major(opencode,working_environment.copy(),str(Path(tasks).resolve().parent))
    if major!=1:raise ValueError('Formal native preparation currently targets tested V1; no V2 fallback')
    provider=None
    if user_config is not None:provider=native_configured_provider.selected(user_config,model,working_environment.copy())
    run=trace.prepare(tasks,authority,output,opencode,model=model,server=server,roots=roots,prefixes=prefixes,
        context_tokens=context_tokens,output_tokens=output_tokens,provider_config=provider,defer_occupancy=True,native_major=major)
    original=run['staged_bridge_binding'];native=original['receipts']['delivery']
    if inherited is not None:
        import native_delivery
        copied=Path(run['work'])/'input/continuation-plan.json'
        native_delivery.publish(copied,inherited)
        original['continuation_'+continuation_mode]={
            'format':'ccr-continuation-'+continuation_mode+'-profile/v1',
            'plan':str(copied),'plan_sha256':sha(copied)}
        if continuation_facet_dispatch:original['continuation_facet_dispatch_enabled']=True
        if continuation_facet_delivery:original['continuation_facet_delivery_enabled']=True
        if continuation_facet_context:original['continuation_facet_context_enabled']=True
        if continuation_facet_commit:
            original['continuation_facet_commit_enabled']=True
            original['receipts']['cross_attempt_facets_enabled']=True
        run['protected_input_hashes'][str(copied)]=sha(copied)
        run['protected_input_hashes'].update(inherited['retained_files_sha256'])
        run['continuation_'+continuation_mode+'_profile']={
            'report_only':continuation_mode=='report','dispatch_authorized':False,
            **({'claim_only':not continuation_facet_dispatch} if continuation_facet else {}),
            **({'dispatch_protocol_enabled':True,'receipt_admission_enabled':continuation_facet_commit} if continuation_facet_dispatch else {}),
            **({'delivery_enabled':True} if continuation_facet_delivery else {}),
            **({'context_delivery_enabled':True} if continuation_facet_context else {}),
            **({'commit_enabled':True} if continuation_facet_commit else {}),
            'historical_source_count':len(inherited['scope']['inheritable_source_results']),
            'source_owner_ids_to_redo':inherited['scope']['source_owner_ids_to_redo'],
            'full_continuation_implemented':False,'model_prompt_sent':False}
    original['dispatch_gate_required']=True
    boot=output/'native-gate-bootstrap.json'
    boot_sha=bootstrap.prepare(boot,run['tasks'],{'occupancy':original['occupancy'],
        'slots':original['receipts']['slots'],'manifest_sha256':native['tasks_sha256'],'dispatch_gate_required':True,
        **({'continuation_source_required':True} if continuation_source else {}),
        **({'continuation_facet_required':True} if continuation_facet else {}),
        **({'continuation_facet_dispatch_required':True} if continuation_facet_dispatch else {}),
        **({'continuation_facet_commit_required':True} if continuation_facet_commit else {})})
    options={'python':sys.executable,'bridge':str(base.ROOT/'lib/native_dispatch_hook.py'),
        'binding':str(boot),'bindingSha256':boot_sha,'work':run['work'],'enforceToolBoundary':True}
    if continuation_source:options.update(continuationSource=True,sourceCheckTimeoutMs=180000)
    if continuation_facet_dispatch:options.update(continuationFacet=True,facetCheckTimeoutMs=180000)
    config=native_gate_config.register(base.review.load_json(output/'opencode.json'),major,base.ROOT/'plugins/ccr-native-gate',options)
    manifest=base.review.load_json(Path(run['tasks']))
    run['source_phase_contracts']={}
    for task in manifest['tasks']:
        owner=task['id']
        contract_path=Path(run['work'])/'input'/(owner+'-source-contract.json')
        contract=source_phase_contract.build(manifest,task,run['owner_dispatch'][owner],
            run['staged_attempts'][owner]['source'],contract_path,
            base.ROOT/'skills/chip-review/references/finding-schema.md')
        base.dump(contract_path,contract);contract_path.chmod(0o444)
        run['protected_input_hashes'][str(contract_path)]=sha(contract_path)
        run['source_phase_contracts'][owner]=str(contract_path)
        stage_path=Path(run['staged_path_inputs'][owner])
        stage=base.review.load_json(stage_path);stage['source_contract']=str(contract_path)
        stage_path.chmod(0o644);base.dump(stage_path,stage);stage_path.chmod(0o444)
        run['protected_input_hashes'][str(stage_path)]=sha(stage_path)
        config['agent']['ccr-'+owner]['permission']['read'].update(
            {key:value for key,value in base.path_rules([contract_path]).items() if key!='*'})
        config['agent']['ccr-'+owner]['prompt'] += (
            '\n阶段解释与收束：原 task.rules 保留，不改原 fingerprint。首次 source 阶段先完成全部分配文件的静态源码审查；'
            '逐项 Feature/Testcase 映射属于后续明确分配的 followup，不在 source 阶段追求全清单关联。'
            '周边/依赖查询应回答一个会改变当前文件结论的具体问题，不因能搜索就遍历全部工程。'
            '发现生成产物、依赖源码或运行材料不在 snapshot 时，记录缺失及结论限制；'
            '只有新的定位依据才继续查找，不能反复替换全局 glob/grep 企图证明不存在的材料。'
            '全部分配文件已经审查后，将已确认候选、前瞻风险、假设和必要问题写入当前阶段信封；'
            '没有足够依据可输出零确认发现并解释限制，不必等待所有外围问题有答案才交付。'
            '若无法实际完成分配文件审查则按 failed/incomplete 记录，不用完整读取证明代替理解，'
            '也不通过跳过文件、缩范围、猜运行通过或关闭证据门槛来提前完成。'
            f'\n首次 source 的冻结交付约定：{contract_path}。其 dispatch_prompt 为本阶段的规范派发文本；'
            '可选材料缺失不自动失败，但不能完成当前静态审查仍须失败。'
            '主 agent 临时转述不能增加全矩阵/运行通过前提或更改结果 schema；冲突时按冻结约定执行并说明冲突。')
        if continuation_facet_dispatch:
            config['agent']['ccr-'+owner]['prompt']=(
                '这是跨轮新会话派发的内部协议控制，不执行技术审查，不调用工具，不读取源码或写结果。'
                '只返回“协议会话已建立，未进行审查”。不得声称审查完成、结果准入或方面已审。')
        if continuation_facet_delivery:
            handoff_pattern=str(Path(run['work'])/'output/facet-continuation-preconditions'/(owner+'-*/handoff.json'))
            if not continuation_facet_context:
                config['agent']['ccr-'+owner]['permission']['read'].update(
                    {key:value for key,value in base.path_rules([Path(handoff_pattern)]).items() if key!='*'})
            config['agent']['ccr-'+owner]['prompt']=(
                '这是已完成历史源码后的独立方面审查交付阶段，不是首次 source，也不是全量矩阵清零。'
                '主 agent 必须提供本 owner 原领取记录的 handoff.json 路径；完整读取其中原 task、'
                'assigned_pending_work、authority_items 和 previous_result，不能把 failed/incomplete 模板当成结果。'
                '在新会话重新完整读取原 owner 的全部分配源码，历史 SID和读取证明仅作来源。'
                '只处理本次分配的待审方面；保留历史六类观察与全部 stage_changes，修改或撤回须逐项说明。'
                '缺少运行证据时记录具体限制或 Unverified，不猜测运行通过，也不等待全工程材料才交付静态审查。'
                '按原 v2 信封/schema 在本次固定 followup-01 结果路径写出，然后结束子会话。'
                '仅原首次 source 的 source_contract 不得作为本阶段交付约定。'
                '不调用主 agent 的封存、准入、释放或报告操作；写出或工具读取均不等于审查准入。')
        if continuation_facet_context:
            input_prefix='chip-review continuation-facet-input --current '+str(output/'commissioned-run.json')+' --current-sha256 *'
            config['agent']['ccr-'+owner]['permission']['bash'][input_prefix+' --task '+owner+' --claim-id *']='allow'
            config['permission']['bash'][input_prefix]='allow'
            config['agent']['ccr-'+owner]['prompt']=(
                '这是历史源码之后的方面上下文交付阶段。主 agent 提供原领取响应 handoff_input.dispatch_prompt；'
                '按其中固定 continuation-facet-input 命令分页取得完整交接内容，到 next_offset=null；'
                '不能用索引、模板、主 agent 转述、直接文件读取或历史证明替代这些实际页面。'
                '随后完整审查原 task 分配源码，仅处理 assigned_pending_work，保留历史六类观察及修订。'
                '首次 source_contract 不适用；不追求清空全局矩阵，可选运行材料缺失时限制相应结论。'
                '只写 handoff_input.result_path 的原 v2 结果并结束子会话，不等待准入或调用主 agent 操作。')
    instruction=primary_instruction(run)
    if inherited is not None and continuation_mode=='report':
        instruction=('这是跨轮历史结果报告专用配置，不是已可执行的续审。'
            '不调用模型派发审查子任务、不 claim/seal/release、不复用历史 SID。'
            f'固定阶段入口 {run["staged_bridge"]} 只支持 status/occupancy-status/report；'
            '报告会独立核验两轮原始证据并保留完整范围与未审方面。'
            '旧源码结果不是新会话的读取证明；方面续查与整体接续尚未接入。')
    elif continuation_facet_commit:
        instruction=('这是全新配置的跨轮方面上下文交付控制，启用后台首批独立提交，不是完整接续执行器。'
            '只有用户明确委托技术审查后才派发，离线准备或建立会话不是技术/付费授权。'
            '固定阶段入口领取后返回 handoff_input，把其冻结 dispatch_prompt 原样传给新 owner 的 native task。'
            '不能传入历史 SID、改写为首次 source、缩范围或追加全矩阵/运行通过的交付前提。'
            '后台监督器负责完整交付、贡献核验和唯一成功提交；主 agent 不调用 seal/release，不写回执或账本。'
            f'原生 task 返回后，用 {run["staged_bridge"]} --action await-stage --task 原owner '
            '--slot followup-01 --claim-id 本次实际claim_id --observe-seconds 30 等待独立准入。'
            '给该 bash 工具足够的技术执行超时以完成证据重放；观察窗口不是审查时限。'
            'pending 时等待同一 claim，可重复原命令，不能重复派发、取消或过期占用。'
            'requires_explicit_recovery 或命令错误时保留现场，说明原阻塞并请求必要方向，不盲目重试或改文件。'
            'machine_completed 仅表示该批机器核验，随后 status/完整队列核对原范围和剩余工作。'
            f'阶段性汇报通过 {run["staged_bridge"]} --action report 生成保留全部范围的 HTML；'
            '尚未调度/未审方面必须明确显示，不称为全项目完成。普通交互 launcher、混合/多批次仍未开放，'
            '本配置不能擅自开启下一批或未经授权的付费测试。报告中文解释，允许英文术语和代码。')
    elif continuation_facet_context:
        instruction=('这是全新配置的跨轮方面上下文交付控制，不是完整接续执行器。'
            '固定阶段入口领取后会返回 handoff_input，包含交接路径/哈希、分页命令、固定结果路径和冻结 dispatch_prompt。'
            '把 dispatch_prompt 原样作为新 owner 的 task prompt，不从账本猜路径，不改写为 source 合约。'
            '新 child 应完整取得交接页面并重新完整读取原任务文件，仅处理显式方面并累计保留历史观察。'
            '本阶段仍只生成交付胶囊，不开放结果准入/释放、普通交互 launcher 或未经授权的付费测试。')
    elif continuation_facet_delivery:
        instruction=('这是全新配置的跨轮方面交付控制，不是完整接续执行器。'
            '领取 followup-01 并经原生门禁新建子会话，向该 owner 传递原领取返回的 handoff.json 路径和固定结果路径。'
            '新 child 必须重新完整读取原任务文件并累计保留历史观察，只处理显式分配方面。'
            '本阶段只允许独立交付胶囊检查，普通 seal/release、成功准入和交互 launcher 保持关闭，'
            '保留活动 claim，不能声称完整审查通过或启动未经授权的付费测试。')
    elif continuation_facet_dispatch:
        instruction=('这是显式新配置启用的跨轮方面派发协议控制，不是完整审查执行器。'
            '只领取原完整范围中有明确分工的 followup-01，经新鲜历史/快照/分工/循环核验后新建子会话，'
            '绝不传入历史 SID。子会话仅返回协议确认，不审查/写结果。'
            'seal/release、成功准入和普通交互 launcher 保持关闭，保留活动 claim；不能据此声称审查通过。')
    elif continuation_facet:
        instruction=('这是内部跨轮方面领取配置，不是完整接续执行器。'
            '仅允许固定入口领取一个独立核验的历史已完成 owner 的 followup-01，显式提供原范围分工 plan，'
            '不传历史 session；领取记录引用旧结果/证明，不创建本轮 source 成功。'
            '模型派发、新子会话绑定、seal/release 和自动准入尚未开放，不得启动审查子任务。'
            '保留活动 claim，不自动过期、重置或伪造完成；当前报告保持未完成。')
    elif continuation_source:
        instruction=('这是独立新运行的源码接续配置，仅在用户明确委托后执行。'
            f'通过 {run["staged_bridge"]} --action continuation-queue 查看原范围内待办。'
            '分页使用返回的 next_offset 和 queue_fingerprint。队列变化后从首屏重新读取。'
            '只领取当前重新核验为 pending_source 的原 owner，必须新建子会话；'
            '不得重发已继承源码、复用历史 SID、启动方面或纠正阶段。'
            '领取和派发分别重验历史与当前范围；使用冻结 source_contract 交付约定。'
            '后台返回后用同一固定入口 await-stage，传 --task OWNER --slot source --claim-id CLAIM，等同一占用独立准入。'
            'pending 继续等同一 claim，需要恢复则报告卡点。最多三项活动占用。'
            '按委托范围完成后通过固定入口 report 生成报告，保留已继承结果、未审工作及全部方面。')
    config['agent']['build']={'mode':'primary','model':model,'prompt':instruction,
        'permission':copy.deepcopy(config['permission'])}
    (output/'prompt.txt').write_text(instruction,encoding='utf-8')
    run['protected_input_hashes'][str(output/'prompt.txt')]=sha(output/'prompt.txt')
    run['documented_model_version']='unverified'
    run['model_generation_note']={'requested_model':model,'backend_exact_version':'unverified','model_prompt_sent':False}
    base.dump(output/'opencode.json',config);native['config_sha256']=sha(output/'opencode.json')
    for target,module,value in ((run['native_delivery_bridge'],'native_delivery',native),(run['staged_bridge'],'staged_bridge',original)):
        path=Path(target);path.chmod(0o755)
        path.write_text('#!'+sys.executable+'\nimport sys\nsys.path.insert(0,'+repr(str(base.ROOT/'lib'))+
            ')\nfrom '+module+' import main\nsys.exit(main('+repr(value)+'))\n');path.chmod(0o555)
        run['protected_input_hashes'][str(path)]=sha(path)
    command=Path(run['work'])/'bin/chip-review'
    if command.exists() or command.is_symlink():raise ValueError('Existing local command retained')
    command.write_text('#!'+sys.executable+'\nimport sys\nsys.path.insert(0,'+repr(str(base.ROOT/'lib'))+
        ')\nfrom ccr_entrypoints import main\nmain('+repr(str(base.ROOT/'bin/chip-review'))+', "chip-review")\n');command.chmod(0o555)
    run['local_chip_review_command']=str(command)
    for path in [boot,output/'opencode.json',command,base.ROOT/'bin/chip-review',Path(__file__),*(base.ROOT/'plugins/ccr-native-gate').rglob('*')]:
        if path.is_file():run['protected_input_hashes'][str(path)]=sha(path)
    if user_config is not None:
        path=Path(user_config).resolve();run['configured_provider_source']=str(path);run['protected_input_hashes'][str(path)]=sha(path)
    sdk, sdk_hashes=native_sdk_seed.seed(output)
    run['native_sdk_provision']=sdk
    run['protected_input_hashes'].update(sdk_hashes)
    import native_runtime_io
    run['runtime_io']=native_runtime_io.prepare(output)
    run['protected_input_hashes'][run['runtime_io']['path']]=run['runtime_io']['sha256']
    run['native_delivery_binding']=native
    run['persistent_native_host']={'state':'pending_commission','execution_adapter_enabled':False,
        'bootstrap_path':str(boot),'bootstrap_sha256':boot_sha}
    run['native_preparation']={'format':'ccr-native-preparation/v1','native_major':major,
        'source_scope_preserved':True,'model_prompt_sent':False,'technical_accepted':False}
    base.dump(output/'test-run.json',run)
    return run


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('tasks','authority','output','opencode'):parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--model',default='deepseek/deepseek-flash');parser.add_argument('--user-config',type=Path)
    parser.add_argument('--continuation-plan',type=Path,help='explicit original-scope plan; defaults to report-only')
    parser.add_argument('--continuation-source',action='store_true',help='prepare a fresh source continuation profile for validation')
    parser.add_argument('--mcp-server',type=Path);parser.add_argument('--filelist-root-env',action='append',default=[])
    parser.add_argument('--filelist-prefix-env',action='append',default=[])
    parser.add_argument('--context-tokens',type=int,default=500000);parser.add_argument('--output-tokens',type=int,default=64000)
    args=parser.parse_args(argv)
    try:
        run=prepare(args.tasks,args.authority,args.output,args.opencode,model=args.model,user_config=args.user_config,
            server=args.mcp_server,roots=args.filelist_root_env,prefixes=args.filelist_prefix_env,
            context_tokens=args.context_tokens,output_tokens=args.output_tokens,continuation_plan=args.continuation_plan,
            continuation_source=args.continuation_source)
        print(json.dumps({'format':'ccr-native-preparation-summary/v1','prepared_run':str(Path(args.output).resolve()/'test-run.json'),
            'original_owners':len(run['original_remaining_task_ids']),'model_prompt_sent':False,
            'occupancy_initialized':False,'continuation_report_only':args.continuation_plan is not None and not args.continuation_source,
            'continuation_source_prepared':args.continuation_source,
            'full_review_accepted':False}));return 0
    except (OSError,ValueError,KeyError,TypeError) as error:
        print('CCR native prepare: '+str(error),file=sys.stderr);return 2


if __name__=='__main__':raise SystemExit(main())
