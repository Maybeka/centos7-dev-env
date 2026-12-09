# Traceability：权威条目与证据链

## 主 agent 工作流

1. 从用户意图和现有文档选定权威 Feature/Testcase 清单及版本；只有存在会改变结论的歧义才询问。不要把所有同名文档当作权威版本。full 用于选定边界的全量关联，diff 用于变更影响，默认是 diff。当前/外部材料用 `--artifact` 捕获。
2. `prepare --scenario traceability --trace-scope full`（Git 指定 `--repo . --to HEAD`，SVN 使用 `svn-chip-review . --to r120`）。读取 snapshot 和完整 task inventory，保留整文件分配及默认最多三个并发 child。
3. 保存读取配置并执行 `chip-review authority --tasks tasks.json --spec authority-spec.json --output authority.json`。清单读自冻结快照，输出有 inventory fingerprint 和完整条目；有歧义或超限会失败，不截断后声称完整。
4. 读取 [方面待办与分配计划](trace-dispatch.md)，用 `trace-dispatch --index-only` 重算未审方面，并用 `authority --page` 取得实际条目的完整原文。按实际源码边界将方面交给原源码 owner，以 `trace-plan` 保存一份选定的分工计划；分配不代表关联成立或任务完成。给 child 相关完整条目及 fingerprint，不将全部源码和超大清单塞入一个上下文。跨 task 关联要等待源码所属任务完成；无法安排的方面保留待办和未完成说明，不由主 agent 自编有效观察消除缺口。并发派发前读取 [协作式 owner 占用](trace-coordinate.md)，让所有派发者共用同一本地协调目录：先 claim，实际 owner 返回/停止后才 release；不能靠改目录或删锁绕过限制。CLI 不启动或监控 LLM、不自动过期占用，也未接入会话续接；主 agent 仍负责实际至多三并发，大清单真实模型上下文验收仍待完成。
5. task 信封内提供观察。`collect --tasks ... --findings task-001.json --output findings.json` 保留原信封。`validate --tasks tasks.json --findings findings.json --authority authority.json --output validation.json` 校验并合并；compiler 观察还需要 `--evidence`。最后 `report --validation validation.json --output report.html`。仅返回 findings 不能证明追溯工作完成。

## 读取配置

大清单用已生成库存的受控页，而不是把整个 JSON 塞入 prompt：

```sh
chip-review authority --tasks tasks.json --inventory authority.json --page --limit 20
chip-review authority --tasks tasks.json --inventory authority.json --page --offset 20 --limit 20 --expect-inventory INVENTORY_FINGERPRINT
```

示例 offset 20 要替换为上一页实际 next_offset，直到 null；offset 是条目计数，不是源码行号。首/续页都重读同一冻结清单验证库存。每页最多 48 KiB，可减少实际返回条目数；不要自行 offset+=limit。完整 item 保留原始列，index 为跨所有清单的顺序；续页强制绑定原 inventory fingerprint。单条过大明确失败，不删字段/条目后宣称完整。分页只是输入投影，不能传给 validate --authority 替换原库存，也不算完成任何审查方面。

主 agent 仍需根据职责安排条目×必要方面的审查批次，保留已完成观察与未处理项；不要求每个子 agent 同时保留全部清单。分批不改变源码整文件 owner；相关实现证据等待原 owner 完成。分页解决单次输出体积，不保证模型总上下文/理解，也不自动解决大型矩阵调度或技术质量。

0.4.28 用 `trace-dispatch --plan assignment-plan.json --task task-NNN` 交付该原 owner 的完整相关条目和实际待审方面，按实际游标逐页读；不加 --index-only。先做源码审查、再交付追溯批次时保留原会话/结果/证明，不把每个方面变成新源码任务。局部待办为零不能关闭完整矩阵；全局未分配工作仍保留。详见上述分工参考；工具不替主 agent 创建或续接模型会话。

```json
{
  "format":"chip-review-authority-spec/v1",
  "lists":[
    {"kind":"feature","path":"docs/features.xlsx","sheet":"Features","id_column":"ID","title_column":"Title","version":"当前需求版"},
    {"kind":"testcase","path":"docs/testcases.csv","id_column":"ID","title_column":"Title"}
  ],
  "require_execution":false,
  "expected_run_configuration":"smoke"
}
```

CSV/Markdown 使用 UTF-8；Markdown 多表明确 `table_index`（从 1 开始）；XLSX 多 sheet 明确 sheet，header_row 指实际文件行。默认 ID/描述列为 ID/Title。字面文本保留前导零；数字 ID 只有显式 `id_policy: raw_numeric` 才读取原始数字，不猜展示格式。公式 ID/描述拒绝，其他公式缓存只作背景，不作执行/达成证据。隐藏行也读取，重复 ID/表头、缺列、合并权威列、危险文件和超限失败。旧 XLS/PDF/加密工作簿需有来源说明的整理版。

默认 `required_facets` 是 feature 的 implementation/testcase/regression/checker/coverage 和 testcase 的 implementation/regression/checker/coverage。若委托确实不含某方面，可在 spec 配置这两类的非空数组，均须含 implementation；不能为了消除未确认项而自行降低要求。库存指纹绑定配置与原始内容，不能删行后重新哈希蒙混通过。

### 原始层次清单没有 ID 时

0.4.19 支持显式 `row_mapping`，不自动将测试名当 Feature ID。先读原始列和章节，再给每个非空行声明 `item/context/header`、理由及 item 的本行 `title_cell`；无原生 ID 时指定 `id_policy: source_locator`，不用要求用户重写整表。每个原始字段/位置及行去向保留，内部位置标识绑定内容版本，报告不冒充业务 ID。`parent_rows` 显式引用前序 context/item 行来保留章节层次；不猜测填充或继承。详细 schema、CSV/XLSX 定位、Git/SVN 手工命令及真实 Caliptra 控制例见 [原始行映射](authority-row-mapping.md)，使用此能力前读取该说明。

没有业务 ID 本身不需要提问；只有权威版本、身份或范围存在影响结论的歧义时问最小问题。检查未关联的 context 行是否可能独立要求，不为减少未确认项把要求都标为背景。一次单元格里的多个测试名不会自动拆分为可执行 Testcase；0.4.21 可用原始行映射引用中的显式 parts/字符选择，未知顶层或别名仍需确认，每个子条目的实现与执行独立核验。结构读取成功不证明身份分类或实现正确，也不创建人工质量标签。XLSX 的 authority 行导入不替代整文件 source/read-proof：0.4.20 支持 XML/字面单元格送达，但未知二进制部件仍阻止完整解释，不能排除文件或关闭读取证明来宣称全量任务完成。

## Task 观察（与 findings 并列）

以下是结构示例，不是可直接提交的真实证据。复制 manifest/task fingerprint 和 inventory fingerprint；提供实际 ID/路径/行号：

```json
{
  "traceability_observations":[{
    "inventory_fingerprint":"<authority fingerprint>",
    "item_kind":"testcase",
    "item_id":"TC-1",
    "facets":{
      "implementation":{
        "state":"present",
        "reason":"该入口调用本条目要求的激励，并非仅有同名声明。",
        "evidence":[{"kind":"source","path":"tb/test.py","line":12,"detail":"此处传入要求的输入并等待对应输出。"}]
      },
      "checker":{"state":"unverified","reason":"当前未取得对应结果比较链路的证据。"}
    }
  }]
}
```

只能在有效 completed 信封内提交，同一 task/条目一条观察，facets 可含多个方面。其他必要方面需在该观察或其他 task 的观察里完成，不能从省略推断已查。说明用中文，允许英文术语/代码。

静态 state：present、stub（仅 implementation/testcase）、missing、unverified。present/stub 需要实际源码（或经过正式 evidence 校验的 compiler，另带实际 path/line）、关联说明及已完成的源码所属任务。只有权威清单、注释或同名路径不是实现证据。missing 需要本任务实际检索的 searched_paths。full 且全部任务完成、否定检索覆盖所有选定文件，才能归约某方面 missing。diff 的局部缺失仍 unverified；需要未变化的源码作为矩阵证据时用 full 纳入范围。

Feature 只能在同一条观察提供有证据的 `testcase: present` 时填写 `testcase_ids`。这些 ID 必须来自本库存，所指 Testcase 也必须有有效实现观察；空桩不计。Feature 执行只汇总经核验的关联，不自行声明通过，即使委托缩减了静态方面也不例外。冲突正向观察归为 unverified，不挑选有利答案。

## 执行与报告边界

execution state：passed、failed、not_run、unverified。前三项只能引用实际 runner 或受控适配器产生、已捕获的 `test_or_log` JSON，不让 LLM 自编执行结果。当前规范为：

```json
{"format":"chip-review-run-result/v1","run_revision":"<确切目标版本>","run_configuration":"smoke","testcases":[{"id":"TC-1","state":"passed"}]}
```

execution 观察要包含同样的 run_revision/run_configuration、中文 reason 及实际 evidence；结果须与 spec 的 expected_run_configuration、manifest resolved_target 和原始 case 记录一致。WORKING 还要求观察和原制品都含 run_input_sha256，等于全部选定源码 path→sha256。原始 UVM/JUnit/coverage 数据的通用适配尚未实现；未经规范转换的日志可作为 unverified 上下文，不升级为 passed。内容一致性不认证真实执行或所有外部依赖。

若用户明确选定了已捕获的规范运行 JSON，可在 spec 配置 `execution_artifacts` 路径数组和 `expected_run_configuration`。对这个执行结果让 `validate --authority` 按权威 Testcase ID 批量汇入，不让子 agent 逐例复制；仍要进行实现、回归入口、checker、coverage 的静态证据审查。采用现有 `import-run --junit` 时须一并捕获原始 XML 和可选 ID 映射供复解析；没有原始记录、版本或配置不符、或者记录互相冲突，不能宣称通过。

动态行计数可通过 `line_coverage_artifacts` 指定捕获的 `chip-review-lcov-line/v1` 运行声明和已一起捕获的 LCOV 原文；要求同一版本、配置和明确的运行时源码哈希。仅展示与已证明静态 coverage 证据完全相同路径和行号的 `DA` 计数。不从行命中推断 Feature 覆盖、checker 有效或 Testcase 通过，不把未导出的行当作零命中，不用当前版本重写制品来源。显式委托的动态制品若被拒绝，即使静态条目已审完，矩阵也只能标为 `partial`；不改写已有静态或执行结论，也不隐去拒绝原因。

Implemented 默认仅静态链，require_execution=true 才额外要求执行通过。Partial 有部分关联/空桩；Missing 要求全部必要静态方面均缺失；其他情况 Unverified。coverage present 仅为静态关联，不证明分数或有效检查能力。矩阵 complete 是必要方面均有有效审查记录、任务完整且无拒绝观察，不是所有条目实现，也不证明技术结论。报告保留全部权威条目，展示独立执行统计及默认折叠的版本/逐方面证据。
