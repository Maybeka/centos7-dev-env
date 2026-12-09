# OpenCode 原生宿主兼容

CCR 不依赖 OMO。OpenCode 原生 agent 完成技术审查，CCR 校验器独立核对结果与原始会话。

先在该审查的隔离 XDG/config 环境确认 `opencode --version`。不要通过 `config.get` 打印原始配置：环境变量引用可能已被展开为密钥。只记录提供商/模型标识和不含凭据的字段。

## 2.x 与 1.x 的边界

| 项目 | 2.x | 1.x |
| --- | --- | --- |
| 非交互独立运行 | `opencode run --standalone --format json --model provider/model PROMPT` | `run --pure --dir DIR` |
| 原始会话导出 | `opencode session export --standalone SESSION` | `opencode export --pure SESSION` |
| 子 agent / 命令工具 | `subagent` / `shell` | `task` / `bash` |
| 子调用参数 | `agent`、续接 `sessionID` | `subagent_type`、`task_id` |
| 文件读取参数 | `path` | `filePath` |
| 配置 | `agents`、`permissions` | `agent`、`permission` |

2.x 进程同时设置实际工作目录和同值 `PWD`；仅设置 `cwd` 时继承的 `PWD` 可能导致选错项目。原 owner 的句柄来自原生工具 metadata 的 `sessionID`，不是模型自报；JSON 事件兼容层可能在 `metadata.metadata.sessionID`，完整原生导出为直接 `metadata.sessionID`。

## 权限与隔离

上表 standalone 导出仅用于独立非持久服务路径。已有绑定私有宿主时，运行与导出都使用同一实例的 `--server URL`，不能回退到 standalone。服务认证只进入子进程环境，不打印启动日志中的密码或展开后的配置密钥；具体监督/释放边界按需阅读 [分阶段工作流](native-staged-workflow.md)。

后台 subagent 返回 running 不等于 child 结束。本机协议控制确认 standalone 主进程返回时 child 可仍未完成，常驻服务可以保留生命周期。终止核验需绑定父会话 typed synthetic 通知与 child 对应 idle outcome；模型自报、最终数据库 idle、工具返回时间均不能替代。源码监督候选已有该链路，不代表全量真实模型或 Linux 验收通过。

V2 的 `permissions` 是有序规则数组，例如 `{"action":"read","resource":"/absolute/snapshot/**","effect":"allow"}`；后匹配规则覆盖前规则。以拒绝为默认，再开放任务、冻结输入、自己的输出和需要的只读 CCR 命令。只有主 agent 可启动已分配的 owner。自定义子 agent 有自己的权限，不能假定它继承主 agent 的限制；全局规则在 agent 规则前合并。

注意 `resource` 不等于工具的 `path`：工作目录/项目内的文件使用相对当前 Location 的资源（如 `input/tasks.json`），外部文件才使用绝对资源。即使 read/write 传入绝对路径，也必须配置正确的相对资源。生成器保留两种等价路径和最后匹配的拒绝顺序；不能把 `/work/*` 翻译成全局 `*`，也不能给 external_directory 加通用相对授权。应实测内部输入、内部输出和外部冻结源码三个边界，而非只测外部文件。

逐个检查合法读取和合法子调用，同时保留越权读取、保护文件写入、禁止子调用被拒的记录。拒绝后不要使用 shell/MCP 绕过。权限是工具策略，不是容器或操作系统隔离。

使用独立 `XDG_CONFIG_HOME`、`XDG_DATA_HOME`、`XDG_CACHE_HOME`、`XDG_STATE_HOME`、`OPENCODE_CONFIG`、`OPENCODE_CONFIG_DIR`；密钥只进入子进程环境，配置文件保存环境变量引用。V2 的 `debug agents` 会连接后台服务，不能将它当成支持 `--standalone` 的私有预检；冷 `api agent.list --standalone` 可能尚未激活插件，空列表不是实际运行失败的证明。

## 原始导出与读取证明

同一审查的数据环境中将导出写到普通文件，不使用 `--sanitize` 生成读取证明：替换路径或正文后就不是精确输入。CCR 0.4.35 支持 V1 的 `messages[].info/parts` 和 V2 的 `messages[].type/agent/content`；内部解析不改写原文件，保留原始 SHA-256。

V2 `read` 必须有成功的实际工具结果、连续行号和逐行原文；截断提示、错误 owner、摘要、grep 均不补齐覆盖。V2 `shell` 的 source 证明还要求前台完成、退出码 0、无截断/超时，并核对原任务指纹、范围和源文本。无法完整导出或格式不支持时保留未完成，不静默降低关卡。

本机 2.0.26 / 用户配置 `packycode-deepseek-sale/deepseek-flash` 的两个顺序 owner 已完成小型测试；原生 read 与 source 均通过证明，权限拒绝、会话导出和 HTML 流程通过。这个第三方模型别名不证明后端是官方某版本；测试不代表全量 loop、并发、人工语义质量或两种 Linux 实机验收。手工测试详见随包 `docs/opencode2-compatibility.md`。

随后原 61-task 全量首轮因内部路径权限不匹配停止，165.374 秒、实际子调用 0；原始失败保持。0.4.36 发布入口的原生 V2 配置与路径修正及离线反向控制，不宣称真实重试通过。所选提供商测试参数见 `docs/native-staged-executor.md`；再次付费执行需要明确授权和新目录。正常入口被拒应报告部署缺口，不反复变换命令探测或绕过。
