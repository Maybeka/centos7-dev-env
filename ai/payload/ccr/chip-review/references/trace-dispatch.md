# 条目 × 审查方面待办与分配计划（0.4.22）

需要 Python >=3.12。此入口从原始 manifest、完整 authority 库存、选定最终 task 信封、原生 read-proof 和 compiler evidence 重算矩阵，不接受可编辑的 validation/聚合摘要作为完成依据。它是有界工作清单，不自动启动 LLM、不按文件名猜 owner、不拆分源码文件；大型项目真实调度/质量仍需验证。

## 人工测试

先按系统指南准备 Git 或 SVN 全量 traceability manifest，并导入选定权威清单。Git 使用 `chip-review prepare --repo . --to HEAD --scenario traceability --trace-scope full`；SVN 使用 `svn-chip-review . --to r120 --scenario traceability --trace-scope full`，均指定自己的输出路径。后续两者使用相同命令：

```text
chip-review trace-dispatch --tasks tasks.json --authority authority.json --index-only --limit 20
chip-review trace-dispatch --tasks tasks.json --authority authority.json --index-only --offset ACTUAL_NEXT_OFFSET --expect-state FIRST_STATE_FINGERPRINT --limit 20
```

使用实际 next_offset，不固定 offset+=20；offset 是待审条目数，不是方面数、源码行或权威原行。默认完整 item 模式保留原始字段/章节和全部待审方面，输出不超过 48 KiB；单条目太大明确失败，不删除字段或切开源码来通过。继续使用完整原 authority 文件做 validate，不将页投影当库存。

上述 `--index-only` 专用于主 agent 的紧凑调度索引，仅包含身份/源行、全部待审方面和 `authority_index`，**不包含完整 item**。完整 item 模式应省略该选项；此时适用上一段完整字段/超限拒绝规则。对实际审查条目用 `chip-review authority --tasks tasks.json --inventory authority.json --page --offset AUTHORITY_INDEX --limit 1 --expect-inventory INVENTORY_FINGERPRINT` 取得完整原文。authority_index 属于冻结库存，不能用待办队列的 offset 代替；索引本身不是审查输入或交付证明，不能用它绕过大条目限制。

已有结果时，每一页都重复相同的最终输入：

```text
chip-review trace-dispatch --tasks tasks.json --authority authority.json --result task-001.json --read-proof task-001-read-proof.json --evidence compiler-evidence.json
```

`--result`、`--read-proof`、`--evidence` 可重复。修正结果后从首页开始；旧 state_fingerprint 不能续读变化队列。新 manifest 的默认读取证明门槛仍生效，缺证明的 completed、重复/过期信封均拒绝。failed 任务的方面不被标成完成；被拒绝的观察仍显示计数并保持待办。

## LLM 如何使用

主 agent 同时查看原始 `dispatch` 源码 owner 和 `trace-dispatch` 方面待办。每个 work_id 绑定 manifest/inventory/条目身份/方面；它不是 source task ID，也不能代替原 task 信封指纹。根据原文和实际代码边界，将相关方面交给原源码 owner；prior_observation_task_ids 仅来自既有有效观察，不认证归属或完整审查。不要为每个方面新建重复源码 owner，也不要把所有代码/条目塞入一个上下文。

已完成源码 owner 可能仍缺追溯观察，不能因源码 completed 就删除方面待办。需要继续原 owner 的技术工作并保留原信封、证据和实际会话导出，明确选定最终尝试；不要同时提交重复 task 结果。需要并发派发时，读取并使用 [协作式 owner 占用](trace-coordinate.md)：同一实际本地目录内先 claim 再启动原 owner，确认返回或停止后才 release。它不自动续接/监控会话；主 agent 仍负责实际最多三并发。

Unverified 可以是已审查但材料不足，不等于未审查；有效此类观察从 pending 去除，并计入 reviewed_but_unverified_facet_count，不因名字存在就升级为实现，不无休止重试。Feature 执行待办采用 resolve_linked_testcase_execution：需要有效 Testcase 链接及其独立执行证据，不能直接宣称 Feature 通过。

## 真正的完成边界

pending_facet_count 为零也不证明实现/执行正确、质量通过或全部代码任务完成。另查 completion_counts、remaining_code_task_count、rejected_observation_count、matrix_status 和独立语义复核。清单遍历、分配或 work_id 出现都不能创建完成记录。

## 显式分配计划

主 agent 先读取完整条目和相关源码，再编写分配配置。例如下面的占位值必须替换为原待办和原 manifest 中的实际身份、路径，不能照抄：

```json
{
  "format": "chip-review-trace-assignment-spec/v1",
  "assignments": [{
    "work_id": "实际方面的 work_id",
    "task_id": "实际原源码 owner ID",
    "source_paths": ["该 owner 的实际冻结目标路径"],
    "reason": "说明为什么交给这个源码 owner；关联仍需审查证据确认。"
  }]
}
```

```text
chip-review trace-plan --tasks tasks.json --authority authority.json --spec assignment-spec.json --output assignment-plan.json
chip-review trace-plan --tasks tasks.json --authority authority.json --plan assignment-plan.json
chip-review trace-dispatch --tasks tasks.json --authority authority.json --plan assignment-plan.json --index-only --limit 20
```

生成时重新核验冻结输入，计划绑定 manifest、完整库存、原 owner 指纹及所选源码 SHA-256。输出原子发布为只读文件，不覆盖已有路径；验证时从原配置重新构造，不接受仅重新计算指纹的伪造绑定/计数。只读权限不是防恶意篡改保证，后续核验仍不可省略。

同一个计划内，一个必要方面最多分配给一个原 owner；依据路径必须属于该 owner 的冻结目标文件。工具不能验证理由的语义，计划自身也没有跨计划锁。0.4.23 的 trace-coordinate 在共用同一本地目录时拒绝活动 owner 下换计划，但不同目录/机器不协调。主 agent 必须选定一份有效计划，不能并行使用互相冲突的计划。所有续页重复相同 `--plan`；换计划后从首页重算，不能续用旧 state_fingerprint。

`assigned_pending_facet_count` / `unassigned_pending_facet_count` 是分工统计，不是完成统计。分配不启动模型、不创建会话、不取得读取证明、不改变矩阵或代码任务状态；完成仍由原 task 的最终结果和证据核验决定。后续还需接入真实 owner 会话续接和实际派发验证，不能把计划和本地占用称为完整运行时调度器。

## 交付给原 owner 的有界视图（0.4.28）

在有效计划上用 `trace-dispatch --plan assignment-plan.json --task task-NNN`，只投影分给这个原 owner 且实际尚未审查的方面；没有计划、未知 task 或用 work_id 充当 task 都拒绝。省略 --index-only 才包含完整 item 原文，所选方面不删条目字段/章节。仍有 48 KiB 上限与实际 next_offset；单条过大明确失败。owner 视图不是新库存、task 或源文件分片，collect/validate 仍用原始完整输入。

```text
chip-review trace-dispatch --tasks tasks.json --authority authority.json --plan assignment-plan.json --task task-NNN --limit 20
chip-review trace-dispatch --tasks tasks.json --authority authority.json --plan assignment-plan.json --task task-NNN --offset ACTUAL_NEXT_OFFSET --expect-state OWNER_STATE_FINGERPRINT --limit 20
```

pending_item_count/offset/next_offset 在此视图指本 owner 的待办条目；owner_pending_item_count、owner_pending_facet_count 明示局部数量。pending_facet_count、required_facet_count、authority_counts、completion_counts、assigned_pending_facet_count、unassigned_pending_facet_count 仍为全局数量，global_pending_item_count 明示全局待办条目；局部空页不是全局完成。游标额外绑定 owner，不能跨 owner 或从全局页续读。换结果/计划后仍从首页重算。有效已审查的 Unverified 不重复派发；无证明、无效或被拒观察仍不消除待办。

分阶段审查时，主 agent 先按完整源码 owner 做代码审查，再从全局方面待办及原文建立实际分工。把每批 owner 视图交回该原 owner，保留原结果/会话与独立读取证明；能续接时使用真实 task_id，不能编造句柄。相关条目可以分批交付，但源码整文件归属与原 task 不变。不要求每个 child 阅读全部清单，也不能给无关联的方面补 unverified 来制造闭环。无可辩护归属的方面保留未分配，必要时提出影响结论的最小问题；用户不需事先填写全方面分配模板。

全局矩阵完整、源码账本完整及拒绝项检查仍是独立关卡。此视图辅助原生主 agent 执行分工，不自动安排模型或保证其遵循流程；受限测试驱动的分阶段权限/会话控制及大型真实 loop 仍待接入验收。人工 Caliptra 控制脚本支持相同 --task，报告只证明所选 owner 视图与完整全局范围并存，不声称完成了审查。

在发布包根目录，固定 Caliptra 原材料控制可用 `python3.12 tests/run_caliptra_trace_dispatch.py --tasks /path/to/full/tasks.json --authority /path/to/full/authority.json --output-dir /path/to/new-output`；可加 `--index-only --plan /path/to/assignment-plan.json` 检查分配在全部页中保留。此脚本位于发布包，不随独立 Skill 文件夹复制；安装后普通审查使用上述 CLI。控制逐页核对全部条目/必要方面，无模型或人工标签；原材料里的探索性 Testcase 身份仍未批准，不是业务基准。脚本不会覆盖已有输出。
