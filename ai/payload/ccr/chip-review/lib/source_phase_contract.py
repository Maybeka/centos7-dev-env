"""Frozen source-stage instructions; not review results or an admission gate."""
import copy
from pathlib import Path

from task_dispatch import result_template
from run_artifacts import canonical_hash


POLICY = {
    'required': ['review_all_assigned_files', 'independent_whole_file_read_proof',
                 'original_scenario_evidence_thresholds'],
    'fail_when': ['assigned_input_unreadable_or_incomplete',
                  'unable_to_complete_assigned_static_review'],
    'not_automatic_failure': ['optional_runtime_or_coverage_artifact_missing',
                              'deferred_authority_facet_not_reviewed',
                              'unnecessary_probe_denied', 'no_confirmed_finding'],
    'missing_evidence': 'restrict_or_withhold_claim; never invent a passing result',
    'matrix_completion': False,
}

QUERY_POLICY = {
    'purpose': 'resolve_a_specific_question_affecting_an_assigned_file_conclusion',
    'scope': 'direct_reference_first; expand_only_with_a_new_source_basis',
    'no_new_information': 'close_the_hypothesis_with_an_explicit_limit',
    'truncated_result': 'narrow_the_query_or_read_the_located_range',
    'absence': 'not_found_is_not_proof_of_unused_or_missing',
    'tools': 'native_read_glob_grep; only_explicitly_allowed_shell_entries',
    'global_query_count_limit': None,
}

HANDOFF_POLICY = {
    'owner_deliverable': 'bound_result_path',
    'owner_terminal_action': 'end_native_turn_after_review_and_final_write',
    'admission_actor': 'supervisor_after_native_terminal',
    'owner_waits_for_admission': False,
}


def build(manifest, task, dispatch, result, contract_path, schema):
    """Copy original task identity/coverage, without altering rules or ownership."""
    paths = [Path(p) for p in (dispatch, result, contract_path, schema)]
    if any(not p.is_absolute() for p in paths):
        raise ValueError('Absolute prepared contract/input/result/schema paths required')
    if task not in manifest['tasks']:
        raise ValueError('Source contract requires an original whole task')
    owner = task['id']
    value = {
        'format': 'ccr-source-phase-contract/v1', 'phase': 'source',
        'manifest_fingerprint': manifest['fingerprint'], 'task_id': owner,
        'task_fingerprint': task['fingerprint'],
        'snapshot_id': manifest['snapshot']['snapshot_id'],
        'snapshot_root': manifest['snapshot']['root'],
        'original_dispatch': str(paths[0]), 'result_path': str(paths[1]),
        'schema_reference': str(paths[3]),
        'files': list(task['files']), 'completion_policy': copy.deepcopy(POLICY),
        'query_policy': copy.deepcopy(QUERY_POLICY),
        'handoff_policy': copy.deepcopy(HANDOFF_POLICY),
        'result_template': result_template(manifest, task),
        'review_completed': False, 'model_adherence_verified': False,
    }
    value['dispatch_prompt'] = (
        f'执行原 {owner} 的 source 阶段。先完整读取冻结的源码阶段交付约定 {paths[2]} '
        f'及其中指向的原 task detail {paths[0]}，不重写 task.rules、文件集合、证据门槛或信封 schema。'
        f'审查全部原分配文件，仅将实际阶段信封写到 {paths[1]}。'
        '源码阶段只完成静态源码审查和可定位的关联线索；全量 Feature/Testcase 方面另行明确分配，'
        '不能把矩阵完成或全部运行/覆盖材料齐备追加为本阶段的交付前提。'
        '可选运行材料不足且不妨碍静态审查时，在 reason 记录具体限制，相关主张保持 Unverified；'
        '这不自动使整个 source failed，也不允许确认无证据的缺陷/执行/覆盖结论。'
        '真正无法完整读取或完成当前静态审查仍须 failed，并准确保留不完整覆盖和原因。'
        '对每个补查先确定当前文件中的具体问题及答案如何改变结论；优先直接引用和局部范围。'
        '已有结果被截断就缩小查询或读命中片段；无新信息时记下已查边界与限制，'
        '不因同一问题换全局模式或追寻所有调用者而推迟交付。必要补查和真实 MCP 取证仍允许。'
        '使用原生 read/glob/grep；不调用未授权 shell 搜索或重定向，'
        'glob 查文件名、grep 查内容，未找到不等于不存在或未使用。'
        '审完全部分配文件且当前候选已确认或明确留作未核实时，提交真实结果并结束本阶段；'
        '不能把完整送达当作理解，不能强迫零发现，不能直接提交 failed/incomplete 的 result_template 草稿。'
        '从草稿复制全部原路径和哈希；finding 字段及 evidence 对象列表形状按 schema_reference，'
        '不另造必填 impact/confidence 或顶层 limitations 来替代规范字段。'
        '不要生成总报告、回执、账本或后续阶段结果。'
        '完成审查并写好最终信封后，用简短文字结束本轮原生子任务；'
        '独立准入只在原生子任务结束后由监督器执行，不等待它的回执再结束。'
        '不要自行调用属于主 agent/监督器的 status、validate、seal、release 或 report 入口。')
    value['fingerprint'] = canonical_hash(value)
    return value
