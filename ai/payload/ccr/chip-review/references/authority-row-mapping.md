# 原始层次清单的显式导入（0.4.19）

此引用随 Skill 单独安装，主 agent 在使用逐行映射前读取；手工命令以 CCR 发布目录为工作目录。

适用于没有独立 ID、带章节行、重复标题或不同表头的 Feature/Testcase 清单。它不是自动语义识别器：主 agent 或操作者检查原文后声明每行身份，CLI 验证完整性、实际单元格、上下文和快照绑定。所有源码审查及必要方面仍须实际完成。

## 如何使用

优先使用已有唯一 ID 的规范表。若原始材料不符合规范，不要求用户先补齐整张 ID 表，也不自动删除章节或空白行。依据原文提出 `row_mapping`；只有权威版本、条目身份或范围存在影响结论的歧义时才询问用户。没有原生 ID 时显式声明 `source_locator`，报告会标为内部源位置标识。

下面是结构示例，**不是 Caliptra 材料、人工标签或已经完成的审查**。假设 `docs/plan.csv` 原文为：

```csv
Name,Description
环境行为,
场景甲,按配置建立验证资源
场景甲,复位后恢复检查状态
```

保存读取配置 `authority-spec.json`：

```json
{
  "format": "chip-review-authority-spec/v1",
  "lists": [{
    "kind": "feature",
    "path": "docs/plan.csv",
    "id_policy": "source_locator",
    "row_mapping": [
      {"row": 1, "role": "header", "reason": "原始列名"},
      {"row": 2, "role": "context", "reason": "环境行为章节"},
      {"row": 3, "role": "item", "title_cell": "line:3/column:2", "parent_rows": [2], "reason": "资源建立要求"},
      {"row": 4, "role": "item", "title_cell": "line:4/column:2", "parent_rows": [2], "reason": "复位恢复要求，与同名条目独立"}
    ]
  }]
}
```

Git 手工准备：

```text
chip-review prepare --repo . --to HEAD --scenario traceability --trace-scope full --output .chip-review/mapped/tasks.json
```

SVN 手工准备（只用 SVN，不导出 Git）：

```text
svn-chip-review . --to r120 --scenario traceability --trace-scope full --output .chip-review/mapped/tasks.json
```

两者后续操作相同：

```text
chip-review authority --tasks .chip-review/mapped/tasks.json --spec authority-spec.json --output .chip-review/mapped/authority.json
chip-review authority --tasks .chip-review/mapped/tasks.json --inventory .chip-review/mapped/authority.json
chip-review authority --tasks .chip-review/mapped/tasks.json --inventory .chip-review/mapped/authority.json --page --limit 20
```

将实际 `next_offset` 和库存 fingerprint 用于续页；不要固定递增 20。接着实际审查任务，按原始 ID 返回观察，再 `collect`、`validate --authority` 和 `report`。导入、分页或只有报告不能创建完成记录。外部/未版本化清单仍须在 prepare 时用 `--artifact` 捕获；映射配置和原始内容均绑定库存 fingerprint。

## 定位与完整性规则

- XLSX 必须选择实际 `sheet`，位置使用原始 `B3` 等单元格地址。CSV 的 row 是该记录起始物理行，引用形如 `line:3/column:2`；字段内换行不改变起始行。Markdown row 使用原始文件行，分隔行不是数据记录，多表仍显式选择 `table_index`。
- `row_mapping` 必须覆盖该选定表的**所有非空行**，包括表头、章节、备注、隐藏行和有公式但缓存为空的行。纯格式空行不充当条目。不支持 `exclude`；不能只列成功读取的行。
- 每行声明 `item`、`context` 或 `header` 并给出理由。context/header 原始字段保留在库存去向账本；item 的所有原始字段保留在条目中。不能为了减少未确认项把实际要求伪装成背景，工具的完整性检查不证明身份分类正确。
- 每个 item 的 `title_cell` 必须是本行非空文本字面值。声明 `text`/`raw_numeric` 时还要提供本行 `id_cell`，且 ID/标题为不同单元格；ID 必须唯一。数值 ID 只读取原始数值，不猜格式。公式 ID/标题、合并 ID/标题拒绝。
- `source_locator` 不指定 id_cell，不自动填列或去重。标识哈希绑定原始文件 SHA-256、路径、sheet/table 和行位置；它不是业务 ID，也不保证跨内容版本稳定。更换内容或选择后重新生成库存，不能混用旧观察或运行 ID。
- `parent_rows` 显式引用前序 context/item 行，可保留多层源上下文。不得循环、引用未来行/表头/不存在行；最多 32 个直接父行、256 个完整祖先，超限拒绝，不截断。没有自动“继承上一章节”行为。父条目仅是原始语境，不等于已证明实现关联或 Testcase 链接。
- 默认同一行产生一个条目。0.4.21 支持显式 `parts`（见下文），不自动按换行/分号拆成可执行 Testcase；不可把一个复合规划行的执行状态当成全部子用例通过。
- 原始行去向及章节证据在 HTML 默认折叠。`unreferenced_context_rows` 暴露未关联到条目的背景/章节：必要时确认其是否独立要求。它们不是已审查条目；报告明示分类完整性不等于业务正确。

## 当前验收边界

固定 Caliptra 原始主表实际保留 153 非空行，探索性提议 138 item、14 context、1 header；章节 165/167 没有子条目，未猜测其要求。完整分页保留所有 ID 和顺序，矩阵仍为 138 Unverified、0 已实现/通过。原始计划身份和权威范围尚未人工确认；例程不会创建人工标签。

复现需要对固定 commit 准备 traceability full manifest，然后运行：

```text
python3.12 tests/run_caliptra_mapped_authority.py --tasks /path/to/tasks.json --output-dir /path/to/new-output
python3.12 -m unittest discover -s tests -p test_authority_mapping.py
```

本例程仅验证真实原文导入、完整页和部分报告，不执行 LLM。全量清单×代码方面调度、真实 Testcase 身份确认、业务判断质量和目标 Linux 实机仍独立待验收。0.4.20 已支持 XLSX source v3/read-proof v2（见 [分页说明](source-pages.md)），但未知二进制部件仍阻止完整解释；不得移除文件或部件绕过。

## 一行多个条目（0.4.21）

仅在原文和用户意图支持独立身份时声明，不由 CLI 猜拆分。若名字可能为顶层、测试类、别名或注释，先检查原文与代码，必要时询问；未确认的探索性身份不能当成已批准 Testcase。

单个 item 行改用非空 `parts` 数组，每个提供 `title_cell` 和独立理由，可指定 `title_span: [start,end]`。可保留一个实际条目并将其他原文声明为非条目，也可产生多个独立条目；这仍需身份依据，不能为提高完成率随意分类。位置是**原始完整单元格字面值的 Unicode 字符**，start 包含、end 不包含；不先 strip，不按字节计数。省略 span 表示完整单元格。下例仅为结构向量，假设 B2 字面值恰为 `场景甲\n场景乙;注释`：

```json
{
  "row": 2, "role": "item", "reason": "同一行的两个规划场景；保留非条目说明",
  "parts": [
    {"title_cell": "B2", "title_span": [0, 3], "reason": "第一个规划场景"},
    {"title_cell": "B2", "title_span": [4, 7], "reason": "第二个规划场景"}
  ],
  "nonitem_spans": [{"cell": "B2", "span": [7, 10], "reason": "分隔符与原始说明"}]
}
```

不能混用行级 title_cell/id_cell 与 parts。parent_rows 仍在行级，完整祖先和原始行字段进入每个子条目。text/raw_numeric 策略下子条目还提供 id_cell；文本 ID 可用 id_span，数值 ID 不切片；ID/标题来自不同单元格。source_locator 标识额外绑定实际 title 选择，不绑定 parts 数组序号，因此调换子条目排列不改变其内部标识。

标题及 ID 的已选择单元格必须覆盖所有非空白文字：任何剩余分隔符、顶层名或注释由 `nonitem_spans` 声明原始 cell/span/reason，原文仍保留在审计中。重叠、越界、布尔/空 span、剩余未声明文字、公式或合并身份单元格、重复 ID、超限等拒绝，不自动忽略分隔符。该规则检查源选择完整性，**不证明非条目分类合理**；不能为了降低未确认项把真实用例标为注释。

每个子条目独立进入分页和矩阵并保留 source_selection/part_reason。HTML 默认折叠源选择、拆分和非条目原文。执行制品按具体 Testcase ID 匹配；一个子条目通过不会推广到同一源行的其他条目。role_counts 是原始行数，mapped_item_count 才是拆分后的总条目数。

真实 Caliptra 结构控制：`python3.12 tests/run_caliptra_parts_authority.py --tasks /path/to/full/tasks.json --output-dir /path/to/new-output`。保留全部 138 Feature 提议，原始 D3 两个名字仅为探索性选择，test_top 可能只是顶层，不断言是独立用例；所有 140 条均 Unverified、执行通过为 0。这不创建模型审查或人工标签。
