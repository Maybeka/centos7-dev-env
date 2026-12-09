# 追溯审查的协作式 owner 占用（0.4.23）

Python >=3.12，POSIX 本地文件系统。此功能辅助主 agent 防止重复派发与控制占用数量，不创建、续接、停止或监控 OpenCode 会话，也不是审查完成账本。实际子 agent 必须由主 agent 启动；完成仍通过原 task 结果、原生 read-proof、证据和 `validate` 确认。

## 人工测试与主 agent 使用

先按 [方面分工说明](trace-dispatch.md) 准备 Git 或 SVN 的原始 traceability manifest、完整 authority 和显式分工计划。后续两种版本管理工具使用同样的操作。下面路径和身份须替换为实际值；协调目录单独保存，不放进冻结源码。

```text
chip-review trace-coordinate --tasks tasks.json --authority authority.json --plan assignment-plan.json --coord-dir /actual/local/review/coord --action init
chip-review trace-coordinate --tasks tasks.json --authority authority.json --plan assignment-plan.json --coord-dir /actual/local/review/coord --action claim --task task-NNN --reason '准备将选定方面交给原源码 owner。'
chip-review trace-coordinate --tasks tasks.json --authority authority.json --plan assignment-plan.json --coord-dir /actual/local/review/coord --action status
```

取得 claim 后再启动对应原 owner，保留返回的 `new_claim_id`。原源码仍待审的 owner 即使暂时没有已分配方面，也可取得纯源码占用，不能为消除这个缺口而虚构条目关联。源码已完成的 owner 则必须有已分配的未审方面才能续查。同一 owner 的源码和所有已分配待审方面共用一个占用，不为每个方面重复启动源码审查。`code_review_pending_at_claim` 是占用时的账本状态，不是当前完成证明。索引和占用输出不是完整条目输入：仍按 authority_index 分页取完整原文，并读取原 task 的规则、完整文件、必要依赖。已完成源码 owner 但仍缺方面的续查也必须继续原身份，不能虚构读取或会话续接。

同一协调目录最多三个活动 owner；重复 owner、第四个占用、另一份未选定计划、无效最终信封/证明、源码已完成且无待审方面会失败。不能为了绕过限制创建另一目录。每个主 agent 必须使用同一个实际本地路径；不同目录、复制出来的账本、不同机器或不遵守协议的派发不会互相协调。不要在 SMB/NFS 等文件系统上宣称已经验证锁和原子保存语义。

每次操作重新核验原 manifest、库存、计划和选定结果。已有最终结果时，重复传入同样的 `--result`、`--read-proof`、`--evidence`（均可重复）；默认 manifest 读取证明门槛不变。已有效审查但 Unverified 的方面不再派发，不能将其升级为已实现，也不无休止重试。

## 返回、失败和重启

确认实际 child 已返回或停止后，显式释放原 claim：

```text
chip-review trace-coordinate --tasks tasks.json --authority authority.json --plan assignment-plan.json --coord-dir /actual/local/review/coord --action release --claim-id ACTUAL_CLAIM_ID --reason '原 owner 已返回；结果将独立校验，释放不代表完成。'
```

失败或取消也需要真实停止后释放并说明原因。`release` 只解除占用，不提交信封、生成读取证明或改变矩阵。之后 `status`/`trace-dispatch` 仍以实际最终输入重算完成与待办。旧 claim_id 不能释放同一 owner 的新尝试。

主 agent 重启先查同一协调目录和宿主原生会话。占用记录不证明进程存活或已停止，因此不自动过期、抢占或清理。无法确认 child 状态时停止该 owner 的重派，询问宿主/用户如何处理；不要删除锁、状态文件或重建目录。实际 OpenCode 会话 ID 和续接机制尚未接入此协调器，不声称已实现真实崩溃恢复。

锁等待默认五秒，可用 `--lock-timeout` 设置 >0 且 <=60 秒。超时明确失败，不能转到新目录规避。写入失败后状态可能已提交；先查原目录，不因 CLI 错误或观察超时就重启 child。事件文件完整替换并执行文件/目录 fsync，但未进行断电/文件系统故障注入验收。

## 变更计划与审计

全部实际 child 停止并释放后，用新计划显式 `--action select`。活动 owner 存在时拒绝换计划。新 manifest 或库存应使用新的审查运行目录，而不是覆盖原事件账本。

协调目录包含 `trace-coordinate.json` 和稳定锁文件，禁止 symlink/hardlink 与冻结源码路径。事件链保留历史计划、占用和释放；初始化非空目录、丢失锁文件、格式/绑定/容量/历史不一致均拒绝，不静默重置。上限是 2000 事件/10 MiB，达到时明确停止，当前不自动归档或压缩历史。哈希不是签名，理由和停止声明也不是认证证据；有权改写完整历史的恶意行为者不在此控制的保障范围。

## 固定真实材料控制

在项目/发布包根目录运行：

```text
python3.12 tests/run_caliptra_trace_coordinate.py --tasks /path/to/full/tasks.json --authority /path/to/full/authority.json --plan /path/to/assignment-plan.json --output-dir /path/to/new-control
```

该脚本位于项目/发布包，不随独立 Skill 文件夹复制；普通安装后使用上述 CLI。脚本保留固定 Caliptra 全量范围，启动两个真实 CLI 进程竞争同一原 owner，检查仅一个成功，随后显式释放控制占用并确认完成任务仍为 0。它不启动模型、不创建人工标签，不是 OpenCode 子 agent 并发、语义质量或 Linux 生产验收；输出目录必须全新，失败记录保留。
