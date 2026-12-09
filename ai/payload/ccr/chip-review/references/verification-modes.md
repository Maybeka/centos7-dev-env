# 验证环境全量审查模式

仅在审查员能读取 manifest 的 `snapshot.root` 中任务源码时使用这些模式。`--background-file` 可选：它补充仓库中没有的项目事实，不是要求用户先准备完整背景的门槛。

## 可选背景材料

先从 checkout、filelist、配置和已有文档获取事实；以下材料只在它们影响当前结论且无法由仓库确定时索取。

`verification_architecture` 可能需要：BT/IT/ST 的名称与顶层、预期复用边界、DUT interface/adapter 边界、允许的固定层次或共享服务、目标配置方式。若 DUT 可由 parameter/config 改变资源实例数，只有在判断可演进性时才需要受支持配置矩阵及各变体的 test/checker/coverage/回归入口。

`verification_full_scan` 优先从仓库确认：选定环境、主 filelist、仿真顶层、构建/回归入口、主要 test/env/agent 或 Python fixture。框架版本、reset/时钟约束和 Feature/Testcase 制品按需查证，不要求用户先准备完整背景。

`verification_performance` 应说明：仿真器和版本、测试/seed、设计规模、耗时/内存/队列水位基线、profile 或日志位置、允许的 debug/recording 策略。

没有这些事实时，继续报告可由源码局部确认的问题。当前不能确认的运行时或性能达成写 `Unverified`；复用/演进可以根据当前事实记录带触发条件的 `forward_risks`，不等待未来环境存在。不要要求用户一次性填完所有材料。

## Architecture：BT / IT / ST 可复用性

只在源码和至少一个拓扑制品共同证明时报告 high/critical。`topology` 可为架构图、层级展开、实例/配置清单或受控设计说明。

- 组件若被声明为跨层级复用，检查它是否依赖 `uvm_top`、固定 DUT 绝对路径、固定实例名、硬编码端口/通道数、固定时钟/复位名。项目背景明确允许的局部绑定不是缺陷。
- 检查 agent 的 active/passive、实例数、virtual interface、adapter 和 protocol 选择是否经集中配置传入；仅当 `config_db` scope、key、类型或 get 失败可定位时报告。
- 当 channel、lane、port、core 或 MIMO 维度由 parameter/config 定义时，检查 agent/interface/sequence/checker/reference model/scoreboard/coverage/testcase 是否由同一配置派生。重点寻找按 1/2/4/8 等规模复制的 class、连接和 testcase，硬编码资源索引/实例名，以及规模变化后不闭合的循环、数组、transaction ID、coverage cross 和日志标签。
- 只在背景中的资源规模矩阵与源码共同表明某个受支持规模需要手工复制或会遗漏连接/检查时报告。固定规格的 legacy wrapper、明确只支持的规模或专用性能优化，不应被报告为可演进性缺陷。
- 检查声明为可替换或需要 override 的 component/object 是否用 `type_id::create` 建立；直接 `new` 并不自动构成缺陷。
- 检查 test/virtual sequence 是否穿透抽象边界直接操纵 driver、monitor 或 DUT 私有层次；检查 stimulus、采集、预测和比较是否被无理由混在同一组件。
- 检查 reset、drain、后台 thread 的所有权在组合环境时是否明确。确认已有跨层级缺陷需要对应证据；当前只有 BT 时，可定位责任耦合和可能变化的边界，作为风险而非确认缺陷。

### 前瞻观察与最小交互

先读当前 Feature/Testcase、方案与配置，识别当前支持目标和职责边界。适配能力不限于资源数：层级绑定、协议/格式、参考模型契约、配置来源、测试组合等均可能相关；只分析项目事实提示的变化轴，不要求无关通用化。只有当前材料缺失不会自动阻止审查，也不构成“必须支持未来所有版本”的理由。

`forward_risks` 明确当前事实、条件性的变化触发、受影响边界、低代价建议和 snapshot 证据。至少一条 `source` 证据必须匹配风险所标的 `path` 和 `line`；其他文件、方案或日志可补充，但不能替代这个锚点。未知计划放在 `assumptions`。若一个答案会改变建议，可在非静默模式放入 `questions`，说明 `decision_impact`。已经给出的方向无需再次确认。用户明确专用或固定规格时，保留其合理局部绑定，不以抽象层数量或 factory 使用率衡量质量。每个建议要能解释当前或明确触发条件下的收益，避免预建未来 framework。

区分「快照已证明的行为」和「该行为违反当前要求」。先核实实际入口及当前责任；例如，块级配置未启用某能力，不等于生产入口未启用，也不等于块级环境承诺启用。若问题的答案决定该项是否构成缺陷，答复前不要同时把同一结论计入 `findings`。保留已经证实的局部事实；有具体触发和影响的放入 `forward_risks`，未证实的入口或职责放入 `assumptions`。如果存在不依赖该答案的当前缺陷，只报告这部分及其实际生效范围。

审查加规划时，先给出当前证据支持的两种做法、各自何时值得，以及未决定前可采用的小步处理；只在需要用户取舍时提问。不要仅把「尚未决定」改写成同一个是非题，也不要让用户补齐本次判断不需要的未来细节。

这些结果在 task 信封中提供，字段见 [finding-schema.md](finding-schema.md)。问题答复用 `decisions` 记录，未确认假设不能由 agent 自行升级为用户已确认；答复不自动改变确认缺陷、应用补丁或证明未来场景。

## Full scan：验证环境静态完整性

核心场景是**选定的块级验证、集成验证或独立子系统验证**。全量指该环境范围内的跨文件静态审查，不是把全芯片的独立验证环境合并成一次扫描。一个集成环境依赖多个 bench 或组件时，可以按共同入口作为一个范围；多个互相独立的环境，默认分别建 manifest。

先从仿真顶层、filelist、构建及回归入口确定应逐文件审查的环境代码，再用重复的 `--include` 固定范围。目标和边界已经明确就直接执行；如果无法判断用户指哪个环境，只问这一个问题，不回退为整仓扫描。已选环境的公共组件按实际职责纳入；DUT RTL、其他环境及外部共享依赖默认只按需查证，不计入本次完成率。派发前核对 inventory：已证实的旧路径写“项目入口引用失效”；本应审查却被过滤的文件写“审查范围遗漏”。生成或外部输入尚未取得时，只说明无法验证哪一项，不默认要求用户补件。随后按关联文件和预算分组，不将整套源码放入一个上下文，也不把静态检查误作动态验证。

- UVM 中检查 build/connect/run phase、objection、config_db、factory、TLM；其他框架中检查等价的 setup/teardown、fixture、协程/线程退出、配置加载和接口绑定。仅报告会改变调用或连接结果的错误，不报告风格偏好。
- 检查 in-flight transaction、drain/reset、超时和后台任务的清理是否有可达路径；动态死锁仍须日志或测试证据。
- 检查 monitor、reference model、checker/scoreboard、TLM 或等价消息队列的生产/消费链路。
- 检查随机化/输入生成失败是否被忽略，transaction/data 的 copy/compare 是否与对象生命周期匹配，队列/FIFO 是否能在 reset 或 test 结束时清理。
- 检查 Feature、Testcase、coverage、assertion 和回归制品是否能建立链接。源码只能说明 Implemented/Partial；运行达成必须有 `test_or_log`。

## Performance：容量与运行时

性能模式先看 profile，再回到源码解释原因。没有 `profile` 的 high/critical finding 将被验证器拒绝。

- 在 profile 标示的热路径中检查无界 queue/FIFO、每 transaction 全量扫描或嵌套匹配、重复 clone/copy/compare、重复字符串格式化和无级别限制的日志。
- 检查高频路径的对象分配、config/resource 查找、transaction recording、无限制 fork、轮询和无法退出的后台任务。
- 检查是否存在队列水位、耗时、内存或 backpressure 的可观测指标；不要把一次性初始化、小规模 testcase 或背景允许的 debug 流量当成性能缺陷。
- 报告必须同时给出热点 profile/log 的位置和导致风险的源码位置，说明测试负载、规模和受影响指标；不能从静态复杂度直接声称“仿真必然很慢”。

## Traceability：Feature List / Testcase List

读取 [traceability-workflow.md](traceability-workflow.md) 的权威清单、task 观察及运行制品协议。默认 diff 仅用于变更影响，完整清单需要 `--trace-scope full`。使用 authority 绑定清单并在 validate 时传 `--authority`，不要只在 prose 中写矩阵。

- `Implemented` 默认指委托要求的静态链路全部有有效关联，不表示运行通过；`require_execution` 为 true 时还必须有匹配版本/配置的 passed 制品。
- `Partial` 表示已有部分有效关联或空桩，必须逐方面说明缺口。
- `Missing` 只有 full、任务完整及全部选定文件的必要否定检索覆盖才能成立；局部未找到不能推导全局缺失。
- `Unverified` 包括没有证据、冲突、版本不符或范围不全；未审查方面单独列出，不把未填写当作已检查。
- 区分静态 testcase、回归入口、checker/coverage 关联与实际运行、有效失配检测、coverage 达成。机器校验只约束关联与原始记录，不替代技术判断。

## Evidence kinds

- `source`: 目标快照中的源码、filelist 或配置行。
- `compiler`: `chip-review evidence` 生成、并经 `evidence_id` 关联的 pyslang MCP 结果。
- `topology`: BT/IT/ST 架构图、层级/实例清单、受控配置说明。
- `profile`: 可重放测试的性能统计、仿真 profile、峰值内存或队列水位。
- `test_or_log`: 测试、断言、coverage、仿真、回归、lint、CDC/RDC、formal 或 sign-off 制品。
- `ticket`: 问题单描述、验收条件或状态。
