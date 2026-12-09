# Candidate finding JSON schema

Every task returns this envelope (copy the exact fingerprints from the manifest):

```json
{
  "format": "chip-review-task-result/v2",
  "manifest_fingerprint": "<manifest fingerprint>",
  "task_id": "task-001",
  "task_fingerprint": "<assigned task fingerprint>",
  "reviewer": "主 agent 或子 agent 标识",
  "status": "completed",
  "findings": [],
  "file_coverage": {
    "<exact assigned path>": {"status": "complete", "source_sha256": "<original target_sha256>"}
  }
}
```

`completed` with an empty array means the task was reviewed without findings.
New v2 envelopes require file_coverage; omitting it is invalid. Older v1 envelopes remain readable with unreported coverage and must not be described as native-read verified. The shown key is a placeholder: include every real assigned path, not this example.
`failed` and `skipped` require a nonempty `reason` and empty `findings`; they do
not count as completed and cannot return prospective observations. Each task must have one final result. Collect with
`--tasks` to retain envelopes and compute the completion ledger. `validate`
recomputes this ledger rather than trusting an editable summary. `status`
returns `remaining_task_ids` for continuation after the main agent restarts.

Legacy bare arrays and objects containing only `findings` remain readable but
cannot prove review completion. Inside an envelope, use these finding fields:

New reviews also return `file_coverage`, a mapping of every exact assigned path to `{"status":"complete","source_sha256":"<original task target_sha256>"}`. An unread/partly read file uses `status: incomplete` with a nonempty `reason`; the task must then be `failed`, not `completed`, and confirmed findings remain empty. The validator rejects a supplied map with missing/extra paths, stale hashes or incomplete entries paired with completed. Existing envelopes without this map stay readable as unreported legacy coverage; a completion record is not evidence that those files were read. This map is an owner statement, not authenticated native tool trace or semantic correctness proof.

```json
{
  "findings": [
    {
      "path": "tb/counter_env.sv",
      "line": 81,
      "severity": "high",
      "title": "监视器事务未接入计分板检查链路。",
      "description": "监视器采集的事务没有连接到计分板，因此该检查路径不会比较设计输出。",
      "evidence": [
        {
          "kind": "source",
          "path": "tb/counter_env.sv",
          "line": 81,
          "detail": "连接阶段缺少监视器到计分板分析端口的连接。"
        }
      ],
      "quick_solution": {
        "priority": "立即处理",
        "summary": "将事务连接补入计分板的分析入口，保留现有组件边界。",
        "steps": ["在连接阶段建立监视器到计分板的分析端口连接。", "确认连接只在环境完成构建后执行。"],
        "benefit": "当前测试即可恢复输出检查链路，并降低后续组合环境遗漏连接的风险。",
        "validation": "运行现有冒烟测试，并注入一处预期失配以确认计分板能够报错。"
      }
    }
  ]
}
```

`severity` 的结构化取值为 `critical`、`high`、`medium`、`low`；HTML 和 Markdown 报告会将其显示为中文。

## 结构拒绝与有限修正

`evidence` 始终是对象列表，即使只有一条也是 `[{...}]`，不能写成单个对象。`validate` 返回成功退出码只表示检查已执行；必须检查实际 `rejected`、完成账本及追溯拒绝观察，不能将生成 HTML 当成候选通过。

仅字段形状、遗漏字段或已有真实证据引用的错误，可将原校验原因交给同一原 owner，最多进行一次聚焦修正。原结果保持不变，修正写入新的尝试路径，后续 collect/validate 只显式选择最终一份，不能把两个同 task 信封一起提交。主 agent 不代写技术结论、不新增证据、不删除被拒绝候选来得到绿色。已有占用时确认原调用返回后串行续接；若已释放则先重新取得同一 owner 占用，不能无占用续查。

缺少真实读取证明、运行制品、性能数据或未来计划不是可自动补齐的格式错误；保持相应门槛和未核实状态。修正预算用尽仍有拒绝，就保留失败和原因，不无限重试。一次结构修正不是重新开展技术审查，也不意味着候选语义已经人工认可。

`title` 是每个 finding 的必填项，用一句简短中文概括问题。`title`、`description` 和 `evidence.detail` 均应以中文说明为主；协议/API 名称、文件路径、类/端口/宏/信号标识符、命令和代码原文可以保留英文。校验器要求这些字段含有中文解释，但不会因为包含拉丁字母而拒绝。

`quick_solution` 可选，但当存在不依赖未来规划即可处理的修复时应提供。它含有 `priority`（`立即处理`、`需要决策` 或 `等待验证`）、`summary`、非空 `steps`、`benefit`、`validation` 和可选的 `assumption`。这些字段以中文说明为主，允许英文术语或代码原文；报告将它们汇总为默认折叠的“快速解决建议”。

Useful evidence kinds are:

- `source`: source or diff location;
- `compiler`: pyslang MCP diagnostic, hierarchy, symbol, or project-summary result;
- `topology`: BT/IT/ST architecture, instance hierarchy, or controlled configuration artifact;
- `profile`: reproducible performance profile, runtime statistic, memory/queue watermark, or benchmark log;
- `test_or_log`: test, assertion, coverage, simulation, regression, lint, CDC/RDC, formal, or sign-off artifact;
- `ticket`: stated DTS/defect behavior or acceptance criterion.

The selected scenario decides which kinds can satisfy a high-severity evidence gate. `verification_architecture` requires both `source` and `topology`; `verification_performance` requires both `source` and `profile`. Include a concrete `path`, `line`, tool response identifier, or artifact reference in every evidence object; a bare statement that a tool was called is not evidence.

For `kind: source`, cite the repository-relative file and actual line in the frozen target. Do not cite a patch, `changes.diff`, or a line in diff output as source evidence, even if you also cite the correct frozen source. Explain the before/after change in the description.

0.4.3 requires actual evidence for every severity. `source` must refer to a valid snapshot line; other artifact paths must exist in the prepared snapshot or be captured with `prepare --artifact`. Optional `sha256` must match that captured version. An existing file in the live checkout is not a substitute for captured evidence.

Compiler evidence is `chip-review-mcp-evidence/v2`, generated with `evidence --tasks`. Cite it using a pointer to the actual result:

```json
{"kind":"compiler","evidence_id":"<generated content hash>","result_pointer":"/diagnostics/0","detail":"该诊断定位到本次快照中的端口截断。"}
```

Missing pointers, empty results, changed content hashes, wrong manifests/snapshots, failed execution and compilation inputs outside the snapshot are rejected. A successful MCP execution may legitimately return compiler errors; inspect them separately. Hash validation is not cryptographic proof against fabrication of all input records.

## 前瞻风险、假设与问题（0.4.4）

这些是 task 信封中与 `findings` 并列的可选数组，省略时为空。每条 `id` 在本次所有 task 和三个数组之间唯一，推荐使用 `task-001-risk-001` 等前缀。只能由有效 `completed` task 提交；`collect --tasks` 保留原信封，`validate` 从信封重新提取，不信任可编辑的汇总数组。

```json
{
  "forward_risks": [{
    "id": "task-001-risk-001",
    "status": "prospective",
    "path": "tb/environment.py",
    "line": 12,
    "title": "固定绑定可能增加后续组合环境的适配成本。",
    "current_fact": "当前接口绑定在环境构建代码中直接依赖 DUT 层次。",
    "trigger": "若组件以后用于不同层级或实例组合，绑定方式才需要变化；目前没有证明该变化必需。",
    "impact": "替换绑定时可能同时影响构建代码与使用方。",
    "low_regret_action": "先将现有绑定集中到一个明确配置边界，不预建未知协议或规模的通用框架。",
    "assumption_ids": ["task-001-assumption-001"],
    "question_ids": ["task-001-question-001"],
    "evidence": [{"kind":"source", "path":"tb/environment.py", "line":12, "detail":"当前绑定依赖此处的 DUT 层次路径。"}]
  }],
  "assumptions": [{
    "id": "task-001-assumption-001",
    "status": "unconfirmed",
    "statement": "后续可能有层级复用需求，但尚未确认。",
    "basis": "当前材料仅描述现有环境，不能推断未来必须通用化。"
  }],
  "questions": [{
    "id": "task-001-question-001",
    "question": "是否已计划在组合环境中复用这部分组件？",
    "decision_impact": "决定现在保留绑定替换点，还是继续采用专用环境以避免过度设计。"
  }]
}
```

示例只是格式，不能把其路径、行号或业务假设直接复制为真实结果。风险 path/line 必须存在于所属 task 的目标快照；evidence 使用实际 source 或已捕获的 topology/ticket/profile/test_or_log。所有说明以中文为主，允许术语与代码原文为英文。`assumption_ids` / `question_ids` 可省略，但提供时须引用本次通过校验的对应观察。没有未来环境或版本不阻止风险提交；未证实计划不能标为 `confirmed` 或 `user_confirmed`。

至少一条 `source` 证据必须与风险自身的 `path/line` 一致；其他行、依赖文件或捕获材料可以补充，但不能替代当前源码锚点。

委托 `conclusion: 仅确认问题` 时拒绝 forward_risks；无委托时仅 architecture/performance 默认允许前瞻风险。`静默执行` 拒绝 questions。`direction_provided` 不禁止必要问题，但 agent 不应重复用户已回答的方向。格式校验不能判断一个问题是否业务上必要，也不证明风险技术正确。

提交前交叉核对 `findings` 和 `questions`：若 `decision_impact` 说明答案会决定某项是否为当前缺陷，则答案未确定时不要把这同一判断提交为 `finding`。可分别保留已证实的局部事实和待确认前提；已有独立证据证明的当前缺陷不因另有改进问题而降级。

同一 task 的 `findings`、`forward_risks`、`assumptions`、`questions` 若确实属于同一个主题，可填同一个可选 `topic_id`（1–64 个小写英文字母、数字、下划线或连字符，以字母或数字开头）。不要因路径、术语或位置相同就使用同一个 ID。HTML 将关联内容放在一起，但不更改记录类别、严重度、证据或校验状态；已有的 `assumption_ids` / `question_ids` 也可归入唯一引用它们的风险主题。被多个主题引用的项只独立显示一次，不据此合并不同风险。

## 用户答复记录

```sh
chip-review decisions --validation validation.json --output answers.json
# 人工编辑 answers.json，或 agent 原样记录实际用户答复（不是自填答案）
chip-review decisions --validation validation.json --answers answers.json --output validation-with-decisions.json
chip-review report --validation validation-with-decisions.json --output report.html
```

模板有 `format: chip-review-decision-input/v1`、manifest/validation 指纹和 `answers`。每条 answer 含 `question_id`、中文 `answer`、非空 `recorded_by`、中文 `source_note`。保留模板指纹；未知或重复问题、空答案被拒绝，过期指纹拒绝整个输入。输出保留全部原结论，并添加已记录答复、拒绝原因和待答问题；重复执行是替换答复集合，不自动合并旧答案。

来源是提交者声明，不是身份认证。没有答案就保持未确认；记录答案不代表完成修复、验证未来场景或授权修改。若用户决定改变审查范围/承诺，更新 brief 或材料后重新 `prepare`，不得改写旧 manifest 或 snapshot。
