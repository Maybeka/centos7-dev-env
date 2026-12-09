"""Frozen native preparation primitives, Python >=3.12; no model execution."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import shlex
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import chip_review as review
import review_snapshot as snapshots
import opencode_compat


def dump(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def path_rules(paths: list[Path], suffix: str = "") -> dict:
    rules = {"*": "deny"}
    for path in paths:
        absolute = path.resolve().as_posix() + suffix
        # Native read/edit use worktree-relative paths; global worktree is '/'.
        # Absolute form retained for hosts that match absolute patterns.
        rules[absolute] = "allow"
        rules[absolute.lstrip("/")] = "allow"
    return rules


def model_budget(context_tokens=500000, output_tokens=64000):
    if type(context_tokens) is not int or not 32768 <= context_tokens <= 1000000:
        raise ValueError('context tokens must be an integer in [32768, 1000000]')
    if type(output_tokens) is not int or not 1024 <= output_tokens <= 384000 or output_tokens >= context_tokens:
        raise ValueError('output tokens must be an integer in [1024, 384000] and smaller than context')
    return {'context_tokens':context_tokens,'output_tokens':output_tokens,
            'policy':'Per-request generation includes reasoning and tool/text output; not a dollar cap, comprehension or successful completion guarantee.',
            'request_limit_wire_verified':False}


def prepare(tasks: Path, results: list[Path], output: Path, model: str, focus_task: str | None = None, read_proofs: list[Path] | None = None, authority: Path | None = None, mcp_server: Path | None = None, filelist_root_env: list[str] | None = None, filelist_prefix_env: list[str] | None = None, context_tokens=500000, output_tokens=64000, provider_config=None) -> dict:
    budget = model_budget(context_tokens, output_tokens)
    skill = ROOT / 'skills/chip-review'
    if not (skill/'SKILL.md').is_file():raise ValueError('Bundled runtime Skill missing; install the complete CCR runtime')
    if not model.startswith("deepseek/") and provider_config is None:
        raise ValueError("This official-DeepSeek benchmark requires a deepseek/ model")
    if output.exists():
        raise ValueError("output must be new; never reuse or erase a prior attempt")
    if mcp_server is not None and (not mcp_server.is_absolute() or not mcp_server.is_file() or not os.access(mcp_server,os.X_OK)):
        raise ValueError('MCP server must be an approved executable absolute path')
    from owner_evidence import root_environment,prefix_environment,project_environment
    roots=root_environment(filelist_root_env or [])
    prefixes=filelist_prefix_env or []
    prefix_environment(prefixes)
    if (roots or prefixes) and mcp_server is None:raise ValueError('filelist environment requires --mcp-server')
    manifest = review.load_json(tasks)
    snapshots.verify(manifest["snapshot"])
    project_environment(manifest['snapshot']['root'],roots,prefixes)
    inventory = None
    if authority is not None:
        from traceability import verify_inventory
        inventory = review.load_json(authority)
        verify_inventory(manifest,inventory)
    elif manifest['scenario']=='traceability':
        raise ValueError('traceability native test requires --authority; an empty matrix is not acceptance')
    envelopes = [review.load_json(path) for path in results]
    proof_values = [review.load_json(path) for path in read_proofs or []]
    ledger = review.completion_ledger(manifest, envelopes, proof_values)
    if ledger["invalid_results"] or ledger["counts"]["invalid"]:
        raise ValueError("invalid/stale/duplicate resume inputs")
    remaining = ledger["remaining_task_ids"]
    original_remaining = list(remaining)
    if focus_task is not None:
        if results or focus_task not in remaining:
            raise ValueError("focused stress requires no carried results and one original pending task")
        remaining = [focus_task]
    if not remaining:
        raise ValueError("no remaining tasks; do not start an unnecessary model review")
    if any(not re.fullmatch(r"task-[0-9]+", task["id"]) for task in manifest["tasks"]):
        raise ValueError("unsupported task ID")
    output.mkdir(parents=True)
    work = output / "work"
    input_dir = work / "input"
    result_dir = work / "output"
    input_dir.mkdir(parents=True)
    result_dir.mkdir()
    fixed_tasks = input_dir / "tasks.json"
    shutil.copyfile(tasks, fixed_tasks)
    fixed_tasks.chmod(0o444)
    carried = []
    completed_results = []
    hashes = {str(fixed_tasks): hashlib.sha256(fixed_tasks.read_bytes()).hexdigest()}
    for resource in sorted(skill.rglob('*')):
        if resource.is_symlink():raise ValueError('Bundled Skill resource links unsupported')
        if resource.is_file() and resource.suffix in ('.md','.py'):
            hashes[str(resource.resolve())]=hashlib.sha256(resource.read_bytes()).hexdigest()
    fixed_authority = None
    if authority is not None:
        fixed_authority = input_dir/'authority.json'
        shutil.copyfile(authority,fixed_authority)
        fixed_authority.chmod(0o444)
        hashes[str(fixed_authority)] = hashlib.sha256(fixed_authority.read_bytes()).hexdigest()
    for proof in proof_values:
        for reference in proof['exports']:
            hashes[reference['path']] = reference['sha256']
    for path in read_proofs or []:
        hashes[str(path.resolve())] = hashlib.sha256(path.read_bytes()).hexdigest()
    for original, envelope in zip(results, envelopes):
        target = input_dir / (envelope["task_id"] + ".json")
        shutil.copyfile(original, target)
        target.chmod(0o444)
        carried.append(target)
        if envelope["status"] == "completed":
            completed_results.append(target)
        hashes[str(target)] = hashlib.sha256(target.read_bytes()).hexdigest()
    source = Path(manifest["snapshot"]["root"])
    skill = ROOT / "skills/chip-review"
    # This top-level commissioning is not inside task fingerprints. Preserve
    # exact manifest values rather than asking children to guess user intent.
    commissioning = {"scenario": manifest["scenario"], "background": manifest.get("background", ""),
                     "review_brief": manifest.get("review_brief")}
    agents = {}
    owner_dispatch={}
    task_permissions = {"*": "deny"}
    bridges={}
    for task in manifest["tasks"]:
        if task["id"] not in remaining:
            continue
        name = "ccr-" + task["id"]
        target = result_dir / (task["id"] + ".json")
        from task_dispatch import build_dispatch
        detail=input_dir/(task['id']+'-dispatch.json')
        dump(detail,build_dispatch(manifest,ledger,review.fingerprint,task_id=task['id'],original_manifest=str(fixed_tasks)))
        detail.chmod(0o444)
        hashes[str(detail)]=hashlib.sha256(detail.read_bytes()).hexdigest()
        owner_dispatch[task['id']]=str(detail)
        task_permissions[name] = "allow"
        read = path_rules([source, skill], "/*")
        if fixed_authority:
            read.update({k:v for k,v in path_rules([fixed_authority]).items() if k!='*'})
        read.update(path_rules([target]))
        read.update({k:v for k,v in path_rules([detail]).items() if k!='*'})
        read["*"] = "deny"
        agents[name] = {
            "description": "Resume only " + task["id"] + "; return a bound chip-review-task-result/v2 envelope with file_coverage",
            "mode": "subagent", "model": model,
            "prompt": f"使用 chip-review 规则进行审查。仅负责以下冻结任务；必要上下文限同一 snapshot，不能读取其他 owner 的结果。完整读取分配文件，工具截断则在同一会话继续。长行截断不能用行 offset 补全，请调用 chip-review source --tasks {fixed_tasks} --task {task['id']} --path 分配的相对路径，按返回的 next_offset 继续 --offset 直到 null。字符 cursor 不是行号，分页不得拆审查所有权。必须返回 file_coverage 对全部分配路径的映射，每项 status complete/incomplete 和原始 target_sha256 对应 source_sha256；未完整文件须说明 reason，此时 task 只能 failed，不能假称 completed。不能编造 compiler/运行证据。只写指定结果信封，说明用中文，英文技术术语与代码原文可保留。不要生成总报告。任务与绑定：\n" + json.dumps({"manifest_fingerprint": manifest["fingerprint"], "task": task, "snapshot_root": str(source), "result_path": str(target)}, ensure_ascii=False),
            "permission": {"read": read, "edit": path_rules([target]),
                           "external_directory": {"*": "deny", **{str(p.resolve()) + "/*": "allow" for p in (source, skill)}},
                           "task": "deny", "bash": {"*":"deny", f"chip-review source --tasks {fixed_tasks} --task {task['id']} --path *":"allow", "*--output*":"deny"}, "skill": {"*": "deny", "chip-review": "allow"}},
        }
        agents[name]["prompt"] += "\n原始 manifest 的审查委托（不是新任务或已确认未来计划）：\n" + json.dumps(commissioning,ensure_ascii=False)
        agents[name]['prompt'] += f'\n完整任务详情由测试入口预先冻结在 {detail}，可以读取；主 agent 临时导出的其他结果不是权威任务输入。'
        agents[name]['prompt'] += (
            ' 详情中的 result_template 仅提供原绑定和全部文件哈希，不是审查结果；'
            '按实际审查填写 reviewer、findings 和 file_coverage，不能直接提交草稿或重算/猜测 source_sha256。'
            '文件查看/定位使用原生 read、glob、grep；shell 是窄白名单，仅允许给定 source/authority/compiler 入口。'
            '不需要 ls、echo、shell重定向或自行探测 shell 权限来完成审查；'
            '权限拒绝不是技术证据，不反复换同义命令绕过。确有必要但工具不可用时记录具体限制。')
        if mcp_server:
            directory=(result_dir/'evidence'/task['id']).resolve()
            directory.mkdir(parents=True)
            bridge=(work/'bin'/('ccr-evidence-'+task['id'])).resolve()
            bridge.parent.mkdir(exist_ok=True)
            binding={'tasks':str(fixed_tasks),'tasks_sha256':hashes[str(fixed_tasks)],'task_id':task['id'],
                     'task_fingerprint':task['fingerprint'],'output':str(directory),'server':str(mcp_server),'root_environment':roots,'prefix_environment':prefixes}
            bridge.write_text('#!'+sys.executable+'\nimport sys\nsys.path.insert(0,'+repr(str(ROOT/'lib'))+')\nfrom owner_evidence import main\nsys.exit(main('+repr(binding)+'))\n',encoding='utf-8')
            bridge.chmod(0o555)
            hashes[str(bridge)]=hashlib.sha256(bridge.read_bytes()).hexdigest()
            bridges[task['id']]=str(bridge)
            agents[name]['permission']['read'].update({k:v for k,v in path_rules([directory],'/*').items() if k!='*'})
            agents[name]['permission']['bash'][str(bridge)+' *']='allow'
            agents[name]['prompt'] += (f' 当技术结论需要 compiler-backed evidence 时，调用 {bridge} --filelist 相对文件清单（或重复 --file 相对源码）取得实际工具证据；不要求无关审查也调用。'
                '这条桥固定原始 manifest/server/本 owner 输出目录，不能覆盖参数。读取返回 artifact，使用实际 evidence_id 和 result_pointer。工具成功不等于编译无诊断；缺依赖/超时须报告，不能编造。')
        if fixed_authority:
            agents[name]['prompt'] += (f'\n追溯权威 inventory：{fixed_authority}；fingerprint：{inventory["fingerprint"]}。'
                '读取 traceability-workflow.md 并读取所有权威条目（截断须续读），返回 traceability_observations；逐条必要方面记录本任务的实际关联或 unverified，不能省略条目后说完成，不能把同名文件当实现或编造执行通过。跨 task 的证据仍以有效源码 owner 完成为前提。')
            authority_command=f'chip-review authority --tasks {fixed_tasks} --inventory {fixed_authority} --page'
            agents[name]['permission']['bash'][authority_command+'*']='allow'
            # Last matching permission still rejects output mutation.
            agents[name]['permission']['bash'].pop('*--output*',None)
            agents[name]['permission']['bash']['*--output*']='deny'
            agents[name]['prompt'] += f' 大清单通过 {authority_command} --limit 20 读取，随后按实际 next_offset 加 --offset 与 --expect-inventory {inventory["fingerprint"]}，直到 null；分页不等于审查完成。'
    permissions = {
        "*": "deny", "skill": {"*": "deny", "chip-review": "allow"},
        "read": path_rules([source, skill, input_dir, result_dir], "/*"),
        "edit": path_rules([result_dir], "/*"),
        "external_directory": {"*": "deny", **{str(p.resolve()) + "/*": "allow" for p in (source, skill, ROOT / "bin")}},
        "bash": {"*": "deny", **{"chip-review " + cmd + " *": "allow" for cmd in ("status", "dispatch", "collect", "validate", "report")}, "chip-review --help": "allow"},
        "task": task_permissions, "glob": "allow", "grep": "allow",
    }
    directory_reads = path_rules([work, source, skill, input_dir, result_dir])
    if fixed_authority:
        permissions['bash'][f'chip-review authority --tasks {fixed_tasks} --inventory {fixed_authority} --page*']='allow'
    permissions["read"].update({k: v for k, v in directory_reads.items() if k != "*"})
    permissions["bash"]["chip-review --help*"] = "allow"
    # Credential files remain denied even if accidentally captured in a snapshot.
    permissions["read"].update({"*.env": "deny", "*.env.*": "deny"})
    for agent in agents.values():
        agent["permission"]["read"].update({"*.env": "deny", "*.env.*": "deny"})
    config = {"$schema": "https://opencode.ai/config.json", "model": model, "small_model": model,
              "skills": {"paths": [str(ROOT / "skills")]}, "permission": permissions, "agent": agents,
              "provider": {"deepseek": {"options": {"apiKey": "{env:DEEPSEEK_API_KEY}"},
                                        "models": {model.split("/", 1)[1]: {"limit": {"context": budget['context_tokens'], "output": budget['output_tokens']}}}}}}
    if provider_config is not None:
        import copy
        provider=copy.deepcopy(provider_config)
        if provider.get('options',{}).get('apiKey')!='{env:CCR_FULL_PROVIDER_KEY}':
            raise ValueError('Configured provider requires isolated environment credential reference')
        pid,mid=model.split('/',1)
        provider['models'][mid]['limit']={'context':budget['context_tokens'],'output':budget['output_tokens']}
        config['provider']={pid:provider}
    dump(output / "opencode.json", config)
    hashes[str(output / 'opencode.json')] = hashlib.sha256((output / 'opencode.json').read_bytes()).hexdigest()
    dump(output / "initial-ledger.json", ledger)
    result_paths = completed_results + [result_dir / (name + ".json") for name in remaining]
    prompt = f"请使用 chip-review Skill，在全新的会话中接续这次审查，不运行 prepare、不修改原始 manifest/快照/已完成结果，也不重新审查已完成任务。manifest：{fixed_tasks}。先用 status 重算账本（以下已有结果逐份传 --result）：{json.dumps(list(map(str, carried)), ensure_ascii=False)}。仅处理 remaining_task_ids，按对应 ccr-task-NNN 子 agent 委托，主 agent 逐步调度最多三个同时活动；已完成 task 不再启动。读取分配文件被截断时继续读取直至完整，不拆 task。只写 output 下结果，缺证据不能编造。结构拒绝只向对应 owner 做一次针对性修正。最终主 agent 实际执行 collect --tasks（对以下每个结果重复 --findings）、validate、report：{json.dumps(list(map(str, result_paths)), ensure_ascii=False)}。依次生成 {result_dir / 'findings.json'}、{result_dir / 'validation.json'}、{result_dir / 'report.html'}，说明和 HTML 用中文，允许英文术语/代码。说明完成度和未核实项，不能仅用文字声称完成。"
    if focus_task is not None:
        prompt = f"这是原始全项目 manifest 上的单任务真实上下文压力测试，不是全项目验收。使用 chip-review Skill。原始 manifest：{fixed_tasks}。先 status，但本次明确仅委托 ccr-{focus_task}，完整审查该原始任务，不能拆文件或缩小范围。其余任务保持 missing，不启动、不伪造完成结果，不运行 prepare。owner 使用完整冻结文件，读取截断时继续；长行截断或上下文不足不能假称完整。没有编译/运行证据则明确限制。owner 只写 {result_paths[0]}。随后主 agent 执行 collect --tasks {fixed_tasks} --findings {result_paths[0]} --output {result_dir / 'findings.json'}，validate 和 report（先用 help 确认参数），输出 {result_dir / 'validation.json'} 和 {result_dir / 'report.html'}。partial 是预期，不得把其余任务变 completed；若 owner 无法完成应保留真实失败说明。中文说明与 HTML，允许英文术语和代码。"
    if read_proofs:
        prompt += " 已完成结果的独立读取证明：" + json.dumps([str(path.resolve()) for path in read_proofs],ensure_ascii=False) + "；每次 status/dispatch/collect/validate 同时重复传 --read-proof，不能因缺少证明重新审查已验证 owner。"
    prompt += " 原始 manifest 审查委托：" + json.dumps(commissioning,ensure_ascii=False) + "。遵循其方向与交互口径，不能把未知计划当用户承诺。"
    prompt += ' 各 owner 的只读完整任务详情：'+json.dumps(owner_dispatch,ensure_ascii=False)+'；委托时使用这些路径，不让 owner 读取主 agent 临时生成的输出。'
    if fixed_authority:
        prompt += (f' 权威 inventory：{fixed_authority}，fingerprint：{inventory["fingerprint"]}；'
                   f'每次 validate 都传 --authority {fixed_authority}，不得删条目或重写库存。检查完整矩阵与未审查方面；代码 ledger complete 不等于矩阵完整，更不等于覆盖实现或运行通过。')
    if mcp_server:
        prompt += ' owner 可以按技术需要调用绑定的 compiler bridge。所有实际 evidence 位于 output/evidence/task-NNN；每次 validate 重复 --evidence 指向实际生成的 JSON，不得把工具 success 当零错误，也不得伪造调用。'
    prompt += " 测试入口会在结束后从原生会话导出重新执行读取关卡，另存 gated-ledger/gated-validation/gated-report；你的原始结果与报告保留不改。送达完整不代表理解或上下文同时保留。"
    (output / "prompt.txt").write_text(prompt, encoding="utf-8")
    hashes[str(output / 'prompt.txt')] = hashlib.sha256((output / 'prompt.txt').read_bytes()).hexdigest()
    plan = {"format": "chip-review-opencode-resume-test/v1", "model": model,
            "original_requested_model": "V4-Flash", "documented_model_version": "V4.1-Flash" if model == "deepseek/deepseek-flash" else "unverified",
            "scope": "fresh-process ledger resume/control; not technical quality or Linux acceptance",
            "tasks": str(fixed_tasks), "work": str(work), "carried_results": list(map(str, carried)),
            "carried_read_proofs": [str(path.resolve()) for path in read_proofs or []],
            "result_paths": list(map(str, result_paths)), "remaining_task_ids": remaining,
            "protected_input_hashes": hashes, "snapshot": manifest["snapshot"], "status": "prepared"}
    plan["commissioning"] = commissioning
    plan['model_budget'] = budget
    plan['owner_dispatch']=owner_dispatch
    if mcp_server:plan.update(mcp_server=str(mcp_server),compiler_bridges=bridges,filelist_root_environment=roots,filelist_prefix_environment=prefixes)
    if fixed_authority:
        plan.update(authority=str(fixed_authority),authority_fingerprint=inventory['fingerprint'],authority_counts=inventory['counts'])
    if focus_task is not None:
        plan.update({"focus_task": focus_task, "original_remaining_task_ids": original_remaining,
                     "scope": "one original whole-task source/context stress; all other original tasks remain missing; not whole-project or quality acceptance"})
    dump(output / "test-run.json", plan)
    return plan


def execution_environment(output: Path, plan: dict) -> dict:
    output=Path(output).resolve()
    budget = plan.get('model_budget')
    if not isinstance(budget, dict):
        raise ValueError('Legacy prepared run lacks explicit model budget; preserve it and prepare a new run')
    checked = model_budget(budget.get('context_tokens'), budget.get('output_tokens'))
    config_path = output / 'opencode.json'
    if config_path.is_symlink() or hashlib.sha256(config_path.read_bytes()).hexdigest() != plan['protected_input_hashes'].get(str(config_path)):
        raise ValueError('Prepared isolated OpenCode configuration changed')
    config = review.load_json(config_path)
    pid,mid=plan['model'].split('/',1)
    limits = config.get('providers',config.get('provider',{}))[pid]['models'][mid]['limit']
    if limits != {'context':checked['context_tokens'],'output':checked['output_tokens']}:
        raise ValueError('Prepared model limits differ from recorded budget')
    # Reject changed inputs before starting OpenCode, not just in the final audit.
    # This is a point-in-time check, not OS isolation or a concurrent-write lock.
    for name, expected in plan['protected_input_hashes'].items():
        path = Path(name)
        if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError('Protected prepared input changed: ' + name)
    snapshots.verify(plan['snapshot'])
    env = os.environ.copy()
    env.pop('OPENCODE_CONFIG_CONTENT',None)
    for kind in ("data", "config", "cache", "state"):
        env["XDG_" + kind.upper() + "_HOME"] = str(output / ("xdg-" + kind))
    env.update({"OPENCODE_CONFIG": str(output / "opencode.json"), "CCR_PYTHON": sys.executable,
                "OPENCODE_CONFIG_DIR":str(output/'config-dir'),
                "CCR_ENV_FILE": str(output / "absent.env"), "PATH": str(ROOT / "bin") + os.pathsep + env["PATH"]})
    env['OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX'] = str(checked['output_tokens'])
    env['PWD'] = str(plan['work'])
    if plan.get('configured_provider_source'):
        from native_configured_provider import selected
        selected(plan['configured_provider_source'],plan['model'],env)
    return env


def attach_native_delivery(output: Path, plan: dict, executable: Path) -> dict:
    """Grant only a bound export/proof bridge to the primary, no model calls."""
    if plan.get('status')!='prepared' or (output/'events.jsonl').exists() or plan.get('native_delivery_bridge'):
        raise ValueError('Attach delivery only once to a fresh unexecuted preparation')
    execution_environment(output,plan)
    if not executable.is_absolute():
        raise ValueError('Approved native-delivery executable must be absolute')
    executable = executable.resolve()
    if not executable.is_file() or not os.access(executable,os.X_OK):
        raise ValueError('Approved native-delivery OpenCode executable missing')
    work = Path(plan['work'])
    bridge = (work/'bin/ccr-native-delivery').resolve()
    directory = (work/'output/native-delivery').resolve()
    if bridge.exists() or directory.exists():
        raise ValueError('Prior native-delivery artifacts retained; use a new preparation')
    bridge.parent.mkdir(exist_ok=True)
    directory.mkdir()
    config = review.load_json(output/'opencode.json')
    config['permission']['bash'][str(bridge)+' *']='allow'
    config['permission']['external_directory'][str(bridge.parent)+'/*']='allow'
    dump(output/'opencode.json',config)
    manifest = review.load_json(Path(plan['tasks']))
    binding = {'tasks':plan['tasks'],'tasks_sha256':hashlib.sha256(Path(plan['tasks']).read_bytes()).hexdigest(),
               'output':str(directory),'work':str(work),'opencode':str(executable),
               'opencode_sha256':hashlib.sha256(executable.read_bytes()).hexdigest(),
               'config_sha256':hashlib.sha256((output/'opencode.json').read_bytes()).hexdigest(),
               'environment':{'XDG_'+kind.upper()+'_HOME':str(output/('xdg-'+kind)) for kind in ('config','data','cache','state')},
               'task_fingerprints':{t['id']:t['fingerprint'] for t in manifest['tasks'] if t['id'] in plan['remaining_task_ids']},
               'runtime_sha256':{str(ROOT/'lib'/name):hashlib.sha256((ROOT/'lib'/name).read_bytes()).hexdigest() for name in ('native_delivery.py','read_proof.py','opencode_compat.py','native_server_route.py')}}
    binding['environment']['OPENCODE_CONFIG']=str(output/'opencode.json')
    binding['environment']['OPENCODE_CONFIG_DIR']=str(output/'config-dir')
    bridge.write_text('#!'+sys.executable+'\nimport sys\nsys.path.insert(0,'+repr(str(ROOT/'lib'))+')\nfrom native_delivery import main\nsys.exit(main('+repr(binding)+'))\n',encoding='utf-8')
    bridge.chmod(0o555)
    with (output/'prompt.txt').open('a',encoding='utf-8') as stream:
        stream.write(f' 每个实际 owner 返回后，使用受限桥 {bridge} --task 原始task-ID --session 实际返回会话ID，'
                     '在同一隔离环境导出并取得原生 read-proof。桥不调用模型、不能指定输出目录或改变 owner_agent。'
                     '送达不完整/导出失败保持未完成，不编造句柄、关闭门槛或无限重试；保留原失败。'
                     '在 status/dispatch/trace-dispatch/collect/validate 中重复传实际选定 --read-proof；'
                     '桥的完整送达也不是技术审查或模型存活证明。主 agent 不改原导出/证明，不将其塞入 owner 技术输入。')
    for path in [bridge,output/'opencode.json',output/'prompt.txt',*[Path(name) for name in binding['runtime_sha256']]]:
        plan['protected_input_hashes'][str(path)]=hashlib.sha256(path.read_bytes()).hexdigest()
    plan.update(native_delivery_bridge=str(bridge),native_delivery_binding=binding,
                native_delivery_policy='Optional in-loop native export access, not proof of model use or complete staged scheduling.')
    dump(output/'test-run.json',plan)
    return plan



