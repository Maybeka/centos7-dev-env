# LazyVim AI 模块

将本目录的 `lua/` 内容合入测试用 LazyVim 配置。设置 `CENTOS7_AI_URL`、`CENTOS7_AI_MODEL` 和必要的 `CENTOS7_AI_API_KEY` 后重启 Neovim。URL 使用服务根地址，默认请求路径为 `/v1/chat/completions`。服务采用其他路径时可设置 `CENTOS7_AI_CHAT_PATH`。凭据从环境读取。

| 键位 | 用法 |
|---|---|
| `<leader>ae` | 解释选区或光标附近代码 |
| `<leader>ad` | 解释光标所在行的 LSP 诊断并建议修复 |
| `<leader>af` | 在可视模式对选区发起内联修复 |
| `<leader>ar` | 从当前行诊断发起单行修复，在预览中按 Enter 应用或按 q 丢弃 |
| `<leader>ac` | 取消进行中的单行修复 |

模块固定 CodeCompanion 和 Plenary 提交。离线部署需要将两个插件一并放入配置的插件目录。此目录为开发中的配置，验收后再并入发布构建。

本机使用固定版本 CodeCompanion、真实 SlangServer 和 DeepSeek 对合成 SystemVerilog 测试了单行诊断修复。预览未修改原文，确认后 LSP 错误清除，一次 undo 恢复原文与诊断。此项以 headless Neovim 执行，实际 LazyVim 键位和 CentOS 打包仍需验收。

## CentOS 7.9 离线安装

需要先安装 CentOS 7 LazyVim 基础包。用发行文件旁的 SHA-256 校验压缩包，解压后执行下面的命令。安装器需要可写的 LazyVim profile。已有版本时，关闭该 profile 的 Neovim 会话后，在安装命令中加 `--upgrade`。升级会保留上一版目录，并打印备份路径。修改过加载器的 profile 需要先核对兼容性。

```sh
sha256sum -c centos7-neovim-ai-v0.1.7.tar.gz.sha256
tar -xzf centos7-neovim-ai-v0.1.7.tar.gz
bash centos7-neovim-ai/install.sh /path/to/centos7-lazyvim
```

离线包已经包含固定版本的 CodeCompanion、Plenary 和适配后的 CCR。启动仍使用基础包的 LazyVim 启动器。运行模型功能时，需要能访问配置的 HTTP API。

## CCR 静态审查

在 SVN 工作副本中用 `:CCRReview BASE WORKING` 审查本地改动，也可指定两个数字版本。Git 工作树可用 `:CCRReview HEAD^ HEAD`。当前入口是 SystemVerilog RTL 变更审查。设置 `CENTOS7_AI_COMPILER_INPUTS` 为 JSON 数组，列出目标快照内相对工程根的源文件、头文件、filelist 和实际 SlangServer 配置。它应与工程实际编译输入一致。默认使用基础包的 SlangServer 和 Python 3.12，也可用 `CENTOS7_AI_SLANG_SERVER` 和 `CENTOS7_AI_PYTHON` 定位其他构建。

```sh
export CENTOS7_AI_COMPILER_INPUTS='["rtl/top.sv","rtl/defs.svh","compile.f",".slang/server.json"]'
```

审查使用后台进程，编辑器可继续操作。完成后用 `:copen` 从 quickfix 跳到冻结源码，用 `:CCRReport` 打开 HTML。用 `:CCRCancel` 停止本地执行器及其 SlangServer 等子进程，在同一 SVN 或 Git 工程中用 `:CCRResume` 继续最近的冻结任务，重启 Neovim 后亦可恢复。恢复前会重新核对版本、文件、材料及编译配置。有变化时重新从 `:AISkills` 发起审查。每次审查的快照、原始模型请求、证据与报告保存在 Neovim state 目录下的 `ccr/`。可根据工程留存要求清理完成的运行目录。

CentOS 7.9 隔离验收使用了真实 LazyVim、SlangServer 和 VM 内回环测试端点，单行诊断修复、预览、应用、撤销、CCR 校验、quickfix 与 HTML 通过。真实 DeepSeek 调用此前已在本机对应入口验收。

聊天默认先显示提示供检查，使用聊天缓冲区的提交快捷键发送。发行打包给固定的 CodeCompanion 提交附带一处取消回调修复，避免用户主动取消后出现错误或迟到文本。

## 统一 Skill 入口

执行 `:AISkills` 并选择 CCR，再选择场景。SVN 变更场景默认 BASE → WORKING，Git 默认 HEAD^ → HEAD。全量场景只输入目标版本。按提示输入审查路径、背景文件及证据制品。可以复用原版 CCR 委托 JSON，其中的审查视角、结论标准和互动模式会进入冻结清单。未提供委托文件时，从菜单选择互动模式。多个路径以 `|` 分隔。追溯场景还可提供 CCR 权威清单选择配置 JSON。

新增 Skill 时调用 `require("centos7_ai_skills").register({ id = "...", label = "...", run = function() ... end })`。选择器只显示已注册的 Skill。各 Skill 的输入和结果由自身处理。

## CCR 场景覆盖

八个场景共享 rc.48 的任务冻结、读取证明、结果校验和 HTML 报告。验证环境全扫需要至少一个指定范围。CLI 可用 `--prepare-only` 只冻结任务。

| 场景 | 入口与场景验收 |
|---|---|
| rtl | 基线和目标，RTL 静态语义、源码及编译证据，复核现有端到端链路 |
| verification | 基线和目标，验证环境变更及真实构建、测试或日志证据 |
| verification_architecture | 单一目标与选定范围，按验证层次核对配置、工厂和架构证据 |
| verification_full_scan | 单一目标与明确环境，依据项目仿真、构建或回归入口核对范围 |
| verification_performance | 单一目标与适用性能资料，区分测量和静态风险 |
| project_full_scan | 单一目标，可指定范围，按原版分组和输入表示处理多语言及文档 |
| traceability | 选择全量或变更范围，绑定 Feature/Testcase 权威输入，验证矩阵逐行覆盖 |
| ticket | 变更范围、缺陷单、验收标准与相应回归证据 |

汇报阶段有三种互动模式。静默执行不接受模型问题，关键缺口提问保留可能改变结论的问题，审查加规划同时允许前瞻风险，并在建议中比较可行方案和取舍。模型在子任务结束时提出有效问题且还有子任务待做时，CCR 会保存进度并暂停。用 `:CCRQuestions` 查看和录入回答，再用 `:CCRResume` 继续。也可以暂不回答，直接恢复。已记录的答复会提供给后续子任务，并由 CCR 绑定到最终报告。最后一个子任务提出的问题可在报告生成后回答。

CCR 执行器直连配置的模型 API。变更审查会查询改动行中的 SystemVerilog 标识符，全量审查会查询指定编译输入内的 SystemVerilog 文件。两种范围均使用基础包里的 SlangServer 和冻结源码，只接受能绑定到该快照编译输入的定义位置。追溯提供权威清单选择配置后，报告包含 CCR 校验的逐项矩阵。若矩阵覆盖不足，结果状态为 partial。


本机真实 DeepSeek 验收覆盖合成 SVN 工程的八个场景，所有结果通过 rc.48 校验。RTL 变更检出低有效复位的极性反转，追溯绑定 CSV 权威清单并完成矩阵。CentOS 7.9 隔离验收通过实际 LazyVim 的 `:AISkills`，在合成 Git 工程上跑通了八个场景。模型使用本地端点，SlangServer 使用真实构建，各场景都有被校验接受的定义证据和对应 HTML 报告。
