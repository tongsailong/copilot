# AGENTS.md — Copilot 源码仓库规则

本文件只约束本仓库。用户级全局 `AGENTS.md` 的授权边界与安全规则优先；本文件只补充项目定位、
角色、模型路由、验证与交付纪律。详细协议以 `SKILL.md`、`references/` 与 `docs/` 为准。

## 1. 项目定位

Copilot 是由有序三级正式模型路由驱动（默认主模型 `gpt-6.3-astra-medium`，两级授权备用）的
**现场高级技术顾问与独立评审者**，运行于 ZCode 内，只提供
三项能力：

1. **CONSULT**：任意工程阶段的一次独立技术咨询（问题本质、根因、方案取舍、下一步）。
2. **CHALLENGE**：技术挑战，是 CONSULT 的一种工作方式（隐含假设、证据缺口、边界条件、副作用、
   更简单的替代），复用同一次调用与 `challenges` 字段，不是新增调用、审批阶段或门禁。
3. **REVIEW（FINAL REVIEW）**：按需独立评审（可选，不是普通任务默认门禁），只有
   `PASS` / `PARTIAL` / `BLOCKED` 三态，发起时绑定最终候选身份与完成条件。

它不登记任务、不维护状态机、不做计划与进度管理、不执行工程、不做技术决策、不替代用户授权、
不发外部消息、不启动浏览器、不保存聊天记录。Copilot 不拥有第二套治理系统。

当前基线 **v14.0.0**（v14.0.0：认知效率与调用性能定点优化——保留 v13 架构与全部协作/模型/Schema/授权不变量；每次正式调用新增总等待预算 `--total-timeout`（默认 510s，覆盖主模型与最多两级备用，单次尝试 timeout 受剩余预算约束，预算不足不再发起下一级；不默认跳过同域 Astra、不自动重试；成功/失败记录写 `wait_budget`/`budget_exhausted`）；提示词与输出契约去重、反馈块压缩并优先未决证据缺口/用户决定/挑战、目标锚点不重复展开、定向 REVIEW 中已报 resolved 的旧 finding 仅保留摘要；REVIEW 预检新增不阻断的 `sufficiency_guidance` 材料充分性提示；`task_metrics.py --copilot-usage` 支持当前工作区记录源、CPA 有界窗口、失败/回退成本与逻辑输入重复分析归因（逻辑指纹绝不作为缓存/授权/request_key）；历史记录按版本兼容。此前 v13.0.0：架构重构与认知效率优化——`scripts/sol_call.py`/`copilot_sol.py` 按职责拆分为 `copilot_common/policy/inputs/visual/outputs/prompts/payload/request/review_context/verification/provenance` 与 `copilot_cli_common/journal/partial/render/preflight/records` 模块，`sol_call.py` 保留唯一网络与凭据入口及兼容 facade；`context/question` 首尾空白在 CLI/传输层统一规范化并统一进入指纹与记录重放；缓存复用/正式输出/父记录继承/partial/verify 共用 `verify_record` 与 `decide_record_use`；父 CONSULT/REVIEW 继承必须完整原文重放核验；回退派生字段与尝试链按版本严格闭合；提示词模型中性并去除重复输出模板、最新反馈前置；记录新增全分发模块 `runtime_modules` 清单摘要与调用期间稳定性校验；历史记录按版本兼容，原有三级模型路由、协作机制、CLI、零工具、候选冻结、防重复调用、中断恢复、视觉与合法历史证据能力保持。此前 v12.1.0：有序三级模型路由——所有正式调用默认主模型 `gpt-6.3-astra-medium`（`reasoning.effort=medium`），第一备用 `gpt-6.3-astra`（`medium`），第二备用 `gpt-6.2-sol`（`high`），仅可归因模型级/传输级故障时按序回退、每级一次、成功即停；CPA 确认 `gpt-6.3-astra-medium` 为 `gpt-6.3-astra` 严格白名单别名；两级备用均正式授权且成功核实后有效；新增回退层级/模型/尝试顺序记录与失败完整尝试；请求指纹按初始请求模型/effort，历史记录按版本兼容；业务 PARTIAL/证据不足等有效结果与非回退错误不触发回退，回退不绕过身份/参数/候选绑定；V12.0.0 协作机制与触发规则不变。v12.0.0：现场问题解决与持续认知协作——`consult --prior-review <有效 REVIEW 记录>` 由工具构建 `copilot-consult-prior-review/v2` 有界参考投影（候选关系/findings/根因聚合/退出建议/处置/轮次链，逐字段投影计量与关键省略/截断披露，来源定位校验）并通过 `feedback_binding` 纳入请求指纹与 `verify`，保留类型边界与首次真实工程 PARTIAL 强制 CONSULT；CONSULT 多轮反馈增加原始目标/问题锚点提取（`goal_context` 优先保留；普通 `--context` 仅作本轮增量，`--goal-replace` 才显式替代锚点并保存 source/increment/history 与绑定摘要）、执行闭环/目标连续性/无效路线识别/DeepSeek 执行与 GPT 独立判断分工/用户介入门槛提示，简单咨询保持简洁；终端摘要与 Markdown 补齐 REVIEW `next_step`/`root_cause_analysis`/`must_fix` 与 CONSULT `solution`/`evidence_gaps`/`user_decision`/`discoveries` 等关键指导，统一 CONSULT 有效性口径（缺身份/响应有效标志、未授权 fallback 不展示/不复用），无效结果只留原始诊断；`verify` 对 REVIEW 记录 summary/findings/must_fix 等字段从原文完整重放对账（含必填字段缺失、别名冲突、根因/退出建议）；评审修复轮后 CONSULT 正式可消费性要求完整请求身份/原文/摘要并统一重放，继承锚点明确为历史声明且最新决定优先，`feedback_binding` 直接绑定父身份与目标历史摘要，投影披露 summary/next_step/处置首次裁剪的原始长度与受影响条目；对齐 ZCode 全局规范 V16.0.0 的持续协作与三态/用户介入边界；模型路由、Astra medium/Sol high 备用、Provider、推理参数、零工具、视觉、身份/候选校验与历史兼容不变。v11.19.0：评审收敛与根因决策能力——REVIEW 增加可选 `scope`（仅归类，不降低 blocking/major defect/evidence_gap 的阻断效力）、`root_cause_analysis`（同机制重复根因聚合与方案动作）与 `next_step`（退出建议；`targeted_rereview` 须给自验不足/焦点/最小证据/停止条件），默认一次完整 REVIEW + 可选一次定向复审后自验、第三轮起不默认推荐同一复审（仅认知指引，无硬门禁）；`review` 新增 `--prior-review`/`--finding-disposition`，由工具构建并注入上一轮最小增量上下文（区分旧/新候选与判断/新证据、处置、轮次链），摘要以可选 `review_context_sha256` 进入请求指纹，记录 `review_context` 可 `verify`；旧记录/无参数调用兼容，CONSULT 可复用 REVIEW findings/演进但不替代强制触发；模型路由、推理强度、Provider、超时/重试/兜底、零工具、视觉与身份/候选校验不变。v11.18.0：推理强度与效率收敛——主模型 `gpt-6.3-astra` 正式调用统一 `reasoning.effort=medium`，授权备用 `gpt-6.2-sol` 保持 `high`，均显式 `mode=standard`；请求指纹纳入 `reasoning_effort`，V11.18.0 前的历史 `high` 记录按原版本继续可验证、不被 medium 请求复用；REVIEW/定向复审与 CONSULT 输出提示词补充一次性给全、只报决策增量与范围收敛；失败尝试/total latency 与 journal 推理强度字段补齐；Provider、模型路由、超时、重试次数与兜底策略、轨道边界不变。v11.17.3：评审修复——CONSULT 并非门禁表述限定为不阻断其他授权内工程工作且不免除已触发义务；final-review PASS 后重开补候选实质变化（全局 §4.4）；候选绑定说明统一为缺 candidate_sha256 或条件清单不合法/重复拒绝发送，空清单不能 PASS。v11.17.2：评审修复——CONSULT 表述改为不阻断其他授权内工程工作、不免除已触发任务义务；`--problem-type` 帮助说明默认 `auto` 视为 `general` 且不按文本分类。v11.17.1：三轮评审修复——仓库活动去重摘要明确接受身份/响应/绑定有效且含授权备用成功接管的 CONSULT 父记录，首次 PARTIAL 示例改为工程缺口独立核实依据；协议、引擎、字段、模型路由不变。v11.17.0：评审修复——REVIEW 缺口判定与全局直接 BLOCKED 分流、REVIEW 开头去除强制 CONSULT 自动升级暗示、仓库去重摘要引用全局强制例外，并保持授权备用/无效结果核验。v11.16.0：对齐用户级全局 AGENTS.md V15.1.0——触发与状态以全局为唯一权威，CONSULT 改为五类独立强制触发且不设认知收益门槛，REVIEW 仅最终稳定候选并沿用授权备用/无效结果核验。以下为承接基线说明：三方协作接口 ChatGPT V6.0 / ZCode V11.1.0 + Astra 高级问题解决顾问
与按需独立评审 + O9–O12 视觉证据与使用效能度量整改（四层视觉边界与图号/可观察特征输出规则、
`runtime_source`/`runtime_script_sha256` 实际执行脚本来源、`tools/task_metrics.py --copilot-usage`
只读分层统计与 CPA 端点对账、Finding disposition 可选结构化价值证据链）+ 认知调用治理与工程可靠性 O1–O8：①授权主模型与授权备用模型均为正式认知
来源，记录区分 `requested_model`/`actual_model`/`fallback_used`/`identity_valid`/
`response_valid`/`ruling_valid`，fallback 成功且核实通过为有效结果、不冒充 Astra 也不自动
重调主模型；历史记录按版本/字段兼容旧口径。②preflight 离线自足性：候选/材料 SHA、证据
路径与 SHA、真实测试执行记录、明确且可改变决策的评审问题、候选差分/事件时间线、上一轮
Finding 处置/新增证据/决策变化与同候选 PASS 重复评审阻断。③PASS 后默认停止，Minor/
Improvement 仅记录可选，仅用户明确要求、重大新风险或候选实质变化（全局 §4.4）重开。④调用记录与失败记录排他创建
（`O_EXCL`），自动命名冲突递增后缀、显式同名拒绝覆盖。⑤REVIEW 调用前 journal 冻结候选
`candidate_freeze`，返回后复核，漂移保持 `ruling_valid=false`。⑥首次 PARTIAL 事件拒绝
未来/倒填时间，区分 `engineering`/`evidence_gap`（后者不得绑定），可追溯 session/来源消息，
`corrections` 保留原值与修改时间/理由。⑦普通单测默认隔离真实网络/CPA 凭据/HOME，未 mock
发送在连接前失败，真实集成测试须显式放行。⑧`verify --journal` 只读对账中断 journal，
保留 `UNKNOWN`、不改写原文件、自动重发 0 次。以下为 v11.13.0 及承接的既有基线说明：v11.13.0 与按需独立评审 + 六项能力 + 按需触发 +
统一三态 + 执行反馈闭环 + 调用日志 + 候选身份加固 + 认知效率与轮次收敛 + 现场视觉证据直达。
v11.13.0 只补现场视觉感知的最小缺口（模型、
Provider、推理强度、零工具、schema 与既有请求身份不变）：①图片清单（图号、文件名、场景
说明、格式/尺寸、SHA-256 前缀）与实际 `input_image` 块一起进入模型输入，场景说明不再只
存在于本地审计记录；②CONSULT 与 FINAL REVIEW 共用同一视觉准入：`--visual` 显式声明、
`--image-auto` 按材料路径自动发现、视觉问题缺图必须 `--allow-text-visual --reason` 降级，
两种模式记录同构 `visual_review`（required / satisfied / labels_complete / scene_descriptions
/ understanding）；③视觉判断要求每张图有场景说明（`cognition_image_scene_required`），自动
发现的图片取材料中该路径所在行的说明；④记录新增 `visual_understanding`：带图请求被上游
接受、收到回复都不等于模型理解了像素，`understanding_verified` 恒为 false，需调用方对照原图
独立核实。v11.12.0 做认知效率与轮次收敛的最小改动（字段、schema、CLI 标志、
Provider 与模型路由不变）：①CONSULT 以最小上下文启动，首次真实 PARTIAL 立即发起，不为咨询
重建材料包，首次输出尽量一次覆盖目标矛盾、规则冲突、假设、根因、风险、必修与非阻塞建议、
决定性证据缺口、优先方案与定向调查；②调查请求复用 `next_actions`
（`调查[P0|P1|P2]｜问题｜所需证据｜会改变的决策｜完成信号`，最多 3 项，按决策影响排序），
父摘要确定性前置这些条目并在截断时保留其尾部；③新增调用前五问与允许/禁止触发清单，额外
调用的变化点写入 `--question`（记录保存 `question_text`），不新增 CLI 标志或调用类型；
④REVIEW 只审最终稳定候选，Finding 集中修复，仅原关键判断失效或出现重大新风险才复核；
⑤Journal、schema、身份、fallback、推理强度与退出码契约不变。
v11.11.6 只做持久化与并发安全的最小修复（字段、schema、CLI 契约与模型路由不变）：①journal
只有 `lstat` 报 `ENOENT` 才算不存在，损坏/截断/不可读/非普通文件/未知 schema 或 status/
`request_key` 或事件身份不符/`completed` 但记录缺失一律失败关闭（退出 9，`--force` 也不
放行，不删除、不覆盖该文件），不再被当作“没有记录”而自动重发；②同一 `request_key` 用 per-request `flock`（`.lock` 只增不删、非阻塞）
串行化“检查 → 发送 → 终态提交”，拿不到锁退出 9、不等待；③journal 落盘改为唯一临时文件 +
文件 fsync + `os.replace` + 目录 fsync（仅容忍该文件系统不支持的 `EINVAL`/`ENOTSUP`/
`EOPNOTSUPP`/`EBADF`），失败退出 7；旧 journal 改为**复制**留档，主路径不消失；④发送阶段的
journal 持久化失败不再被吞掉：标记 `journal_persist_failed` / `request_attempted=false` /
`send_observed="not_attempted"` 后上抛，传输层零调用；替换前失败磁盘保持 `prepared`，替换后目录 fsync 失败时磁盘可能是
`in_flight`（保守方向，同样阻止自动重发），诊断如实报告真实状态；已发生的结果不因本地
记录失败被改写。核心不变量：无法证明请求尚未发送，就绝不能
自动重发。v11.11.5 修复 v11.11.4 的两项 P1 不一致：①用户可见的 journal 状态标签不再暗示未知的发送
事实——`in_flight` / `response_lost` 只表示“已进入传输、没有可核对原文、发送结果未知”，
`not_sent` 明确表示未进入传输；②CLI 文件读取与持久化异常统一遵守退出码契约——非 UTF-8
输入解码错误为 2，文件不存在/权限不足/输出目录不可写/journal 与记录写入失败为 7，且持久化
失败不伪造成功记录、不把已进入传输的调用记成未发送、不自动重发。机制、schema、Provider
与模型路由不变；`send_unknown` 保守语义按用户决定保持。
v11.11.4 修复 v11.11.2 候选的四项机制缺陷，并加固推理强度取证：首次 PARTIAL 绑定改为
用户级全局唯一（与 `--out` 无关，文件锁串行化，成功绑定后 `--force` 也不放行，事件身份冻结、
只有确认未发送的失败可按原身份重试）；状态转换改为正式枚举整串匹配（拒绝多段链、未知状态、
零宽/Unicode 伪装）；记录区分“已尝试 / 已发送 / 已响应 / 成功”（`transport_entered`、
`response_received`、`consult_journal_status`、`consult_state`）；进入传输但无法证明请求已
写出时记 `send_unknown`，不冒充“已发送”；参数与事件校验统一退出码 2；
每次调用并记 `configured_effort` / `resolved_effort` / `serialized_effort` 与上游回显状态。
字段、schema、Provider 与模型路由不变。
v11.11.2 修正「REVIEW / 产品验收的 PARTIAL」的来源歧义：评审自身范围的 PARTIAL 不自动
改变工程状态，但其中经 ZCode 核实确认的真实工程缺口（含「缺失证据本身就是验收条件」）属于
首次工程 PARTIAL，必须触发一次 CONSULT。新增 `--partial-event`，把 `task_id`、`event_time`
（含时区）、`trigger_source`、`finding_id`、`evidence`、`status_transition` 与本次真实调用的
`request_key`、模型身份、fallback、`consult_result` 写在同一份记录里；带事件时不复用历史
缓存，禁止事后倒算；同一任务只强制一次。字段、schema、Provider 与模型路由不变。
v11.11.1 是反馈轮输出优化：由「逐项复述父记录 + 再给完整修订判断」改为「内部核对、对外只报
决策增量」——`challenges` 只列被新证据推翻、实质修订或置信度显著变化的判断，仍成立的合并一句；
`root_cause` 只写仍开放问题；`solution` 只给现在要执行的单元，`next_actions` 只写尚未执行的
动作；只对仍开放的判断写 falsifier。字段、schema、请求身份与安全机制不变。依据是真实 T3 对照：
11.11.0 输出比 11.10.0 多 38.7%，其中 `next_actions` +362、`solution` +230、`challenges` +166
字符，占全部字段增量 73.4%，同一 P1 方案在 recommendation/solution/next_actions 重复出现。
v11.11.0 是架构层重构：Copilot 明确为「证据输入 → 可判断输出 → 执行结果驱动的修订」认知
适配层，而不是流程编排器。新增无状态增量反馈：CONSULT 可带 `--prior-consult`（父记录只取
身份有效、未兜底的最小摘要）与 `--feedback`（ZCode 的真实执行结果），反馈块先于上一轮判断
发送、旧结论标注为「判断，不是新证据」；反馈摘要进入请求指纹与 journal 对账，记录只留引用
与摘要，不建会话状态。父摘要按字段与总量限额（单字段 900 / 单项 240 / 总量 4,000 字符），
截断与跳过写入记录计量，并显式提示父记录版本可能早于当前候选、不得直接复用其结论。
同版修复三处请求一致性缺陷：显式 `--problem-type` 现在真正进入提示词（此前只写记录）、CLI 与
传输层统一问题解析入口使预登记 `request_key` 与成功记录一致、`owner=executor` 条件不再把模型
文本当作执行者依据（`met` 无调用方依据降为 `unverified`，模型原文只存 `model_evidence`）。
SKILL.md 从约 30K 字符瘦身为定位/触发/反馈/证据授权底线/命令入口的调度层，细节留在
`references/`。此前 v11.10.0 针对 13 轮真实 REVIEW 记录的结构性循环做能力与协议治理：
CONSULT 增加向后兼容的
可选 `solution`（P0/P1/P2 可执行方案单元）与 `discoveries`（有界主动发现）；finding 按
`defect` / `evidence_gap` / `process` / `improvement` / `limitation` 分类，只有前两类能阻止
PASS；条件归属 `owner=model|tool|executor`，评审自身身份与候选绑定由工具核销，`executor`
条件以调用方状态与依据为准；问题生命周期 `history`（resolved/open/unverifiable/reopened），
`reopened` 必须带本轮新证据，已解决问题不得无新证据重提；REVIEW 允许零 finding，不再为
追求 PASS 重复整轮评审。此前 v11.9.1 是一次规则纠偏：首次真实工程 PARTIAL 的定义与强制
CONSULT 不再被既往结论替代；语义去重与机器请求指纹分离；REVIEW 去除「重大风险即应当发起」
的隐式门禁，风险线索只作审查价值评估；成本授权与对外传输授权分离；修正 v113 / 自定义条件、
preflight 缺省条件、journal 路径与三态历史词的文档漂移。上述各版均不改 Provider、模型路由、
依赖、Schema 或脚本契约：V12.1.0 起默认主认知模型为 `gpt-6.3-astra-medium`
（`medium`），第一备用 `gpt-6.3-astra`（`medium`），第二备用 `gpt-6.2-sol`（`high`）；两级备用均
为正式授权模型，只在可明确归因的模型级/传输级故障时按序回退，每级最多一次、成功即停、不循环，
不再是独立协作角色。Provider、Responses API、`reasoning.effort` 按模型钉死（V11.18.0 前 Astra
主模型历史 `high` 记录按原版本复核）、`mode=standard`、零工具单轮和全部按需触发策略保持不变。新记录使用中性 `MODEL_IDENTITY`，
历史 `SOL_IDENTITY`、`copilot-sol-*` schema、`sol_call.py` / `copilot_sol.py`、`COPILOT_SOL_*`
环境变量与 `.copilot-sol/` 目录名是**保留的底层兼容接口**，不改名、不迁移；历史调用记录与旧
Schema 按原文继续可读、可复验（主模型检查按记录的
`copilot_version` 选择当时主模型）。此前 v11.9.0 只做角色与协作接口对齐；v11.8.0 把主认知模型
从 `gpt-6.2-sol` 切换为 `gpt-6.3-astra`。v11.7.0 在 v11.6.0 基础上把 Copilot 触发从「工程任务
驱动」收敛为「实质性认知价值驱动」：Skill 元数据的 `description` 前 250 字符（ZCode 技能清单
实际可见窗口）前置正向触发与反向排除；CONSULT 只在用户/ChatGPT 明确要求、存在实质性技术不
确定性、多个重大方案需要独立比较、合理排查后仍无法解决或存在重大风险时发起，首次进入
PARTIAL 按全局规则强制一次且不受普通去重拦截；FINAL REVIEW 独立按需，不因任务完成、规模
较大、进入 PARTIAL、CONSULT 完成、争取 Copilot PASS 或补全治理流程而发起；普通开发、根因明确
的修复、UI/布局/交互、常规重构、有明确路径的性能优化与根因明确的测试修复不因规模、复杂度
或关键词触发。CONSULT 与 FINAL REVIEW 独立判断，不建立自动升级关系。没有新增 Hook、路由或
评分系统：仓库内不存在代码层自动触发（兼容 Hook 入口恒 `exit 0`），触发链是 Skill 元数据 +
全局/项目规则 + ZCode 自身判断。此前 v11.6.0 对齐 ChatGPT 自定义指令 V5.4 / ZCode
全局规范 V10.8.0：PARTIAL 强制 CONSULT 的检测与触发由 ZCode 负责，Copilot 不为有效请求增加
自己的风险门槛或人工审批；CONSULT 与 FINAL REVIEW 两条正式路径的出站请求都显式携带
`reasoning.effort=high`（构造层与传输前各校验一次，不允许经适配层丢失或静默降级）；推理强度
证据分层记录为 `reasoning_evidence`（`request` / `request+echo`），上游回显一致也只证明服务端
接受该参数，不冒充上游实际推理算力的独立验证，缺失回显时如实记 `request` 层；CONSULT 增加
「证据不足应写 `evidence_gaps`」（缺失只记 `quality_hints` 诊断提示，不拒收，避免关键词误杀）
与「篇幅与问题规模匹配」的契约要求。v11.5.1 完成接口字段与
职责同步：CONSULT 回复走 `copilot-sol-consult/v2` 九项（`assessment` / `root_cause` /
`challenges` / `options` / `recommendation` / `risks` / `evidence_gaps` / `next_actions` /
`user_decision`），REVIEW 回复走 `copilot-sol-final-review/v2` 九项（`status` / `review_scope` /
`candidate` / `findings` / `must_fix` / `recommendations` / `not_verified` / `residual_risks` /
`MODEL_IDENTITY`；历史键名 `SOL_IDENTITY` 仍可读），材料直接复用 ZCode 九项 REPORT 与 CONSULT_REQUEST 六段 / REVIEW_REQUEST 五段；
PRODUCT ACCEPTANCE 七项（`STATUS` / `TASK` / `CANDIDATE` / `ACCEPTANCE_RESULTS` /
`EVIDENCE_ASSESSMENT` / `REMAINING` / `DECISION`）由 ChatGPT 负责，Copilot 不实现产品验收；
`MODEL_IDENTITY` 由工具侧记录（`requested_model` / `actual_model` / `fallback_used` /
`reply_sha256`），模型自述不是身份证据；历史记录的 `SOL_IDENTITY` 按旧名继续读取；任务书条件（V5.4 ACCEPTANCE 的 `C1..Cn`）按任务书解析，
只有显式 `--criteria original|v113` 才逐字校验历史合同正文。`copilot-sol-consult/v1` 与
`copilot-sol-final-review/v1` 回复及历史记录逐字保留，`verify` 按回复实际 schema 重放。
最小充分与风险驱动同样约束 Copilot：评审范围按风险、不重跑仍有效测试、不扩大范围，
`MUST_FIX` 与 `RECOMMENDATIONS` 严格区分，非阻塞建议不阻止 PASS，`NOT_VERIFIED` 不得写成通过。
CONSULT 仍默认通用咨询（不按关键词分类、不强制备选与比较），调用可靠性由
`.copilot-sol/journal/` 的发送前登记与原文优先落盘保证；细节分别见 `SKILL.md` §1.1/§3/§4/§8 与
`references/{consult,final-review,runtime}.md`。此前 v11.4.2 在 v11.4.1 的暂存区 gate 上补齐未被摘要覆盖的边界：`core.fileMode=false`
下无法由物理执行位证明的暂存模式变化（已有路径以 HEAD 同路径模式为基准、新增文件以
`100644` 为基准，其他暂存模式失败关闭）；子模块指针与内容一致性（父 HEAD gitlink / index
gitlink / 子模块 HEAD 三路，以及子模块内部 `git status --ignore-submodules=none` 的暂存/
未暂存/未跟踪改动、隐藏标志、嵌套 gitlink 递归核验；未初始化、缺失、`ignore=all`/`dirty`/
`untracked` 隐藏的脏工作区一律失败关闭，干净的稀疏检出放行）；隐藏标志下与 index 不一致的
跟踪文件；非删除条目取不到 stage-0 时失败关闭。v11.4.2 的评审缺陷修复轮再补齐三处：
`core.symlinks=false` 的 `120000` 占位只有在 HEAD 同路径也是 `120000` 时才放行（新增路径与
类型变更失败关闭）；`EACCES`/`ENOTDIR`/`ELOOP` 等不可读路径不再当成稀疏缺失（只有 `ENOENT`
放行）；`review` 返回后重跑完整 `index_worktree_mixed`，调用窗口内的暂存/子模块/隐藏标志
混合态报 `candidate-index-mixed-during-call` 并使 `ruling_valid=false`；`preflight` 与
`review` 的 `--criteria` 缺省与 `--image` 口径统一，同一候选同一材料算出同一 `request_key`。
v11.4.1 只修候选绑定边界：`--apk`/`--file` 相对路径按候选
基准目录解析、非 Git 目录允许 APK-only 绑定、暂存内容未被摘要覆盖的状态（两侧都变的
`MM`/`AM`/`AD`/`MD`/`RM`/`TM`/`UU`/`DU`，以及隐藏标志下的单侧不一致）在
`review`/`preflight` 失败关闭、符号链接按目标串入摘要；身份 Schema
`copilot-candidate/v1` 与历史 `verify` 不变，被忽略产物仍只按显式绑定进入身份。
v10.3.0 及更早的 Dot 协作/治理层已整体退役：
`dot_*`、`bridge_*`、`governance`、`cognition_*`、`review_policy`、`task_index`、
`context_engine`、`prompt_recall`、`native_*`、`agent_policy`、`host_records` 等模块与其测试
已删除；历史记录、`docs/` 与 `references/history.md` 只读保留，不改写、不迁移。

分发文件只有：`SKILL.md`、`scripts/{sol_call,copilot_sol,candidate_identity,lib_common,copilot_stop_guard,copilot_common,copilot_policy,copilot_provenance,copilot_inputs,copilot_visual,copilot_outputs,copilot_prompts,copilot_payload,copilot_request,copilot_review_context,copilot_verification,copilot_cli_common,copilot_journal,copilot_partial,copilot_render,copilot_preflight,copilot_records}.py`、
`references/{consult,final-review,evidence,runtime,design-review,history,conditions}.md`（共 30 个：22 个脚本 + SKILL.md + 7 个参考文档）。
原始验收合同 C1–C10、V11.3.0 版本化合同 V113-01–V113-06 与 H1 事件登记见
`references/conditions.md`。C1–C10 是 **v11 任务的历史验收合同**，编号/顺序/正文不可改写，
由 `scripts/sol_call.py` 的 `ORIGINAL_CONDITIONS` 与漂移测试保证；其中「宣告 PASS/BLOCKED 前
必须 FINAL REVIEW」只描述当时任务的验收要求，不再是当前默认调用策略（当前策略见
`SKILL.md`）。V113 合同由 `V113_CONDITIONS` 单独管理、编号不冲突，只约束 v11.3.0 任务，不自动
成为未来任务的评审条件；`--criteria original` / `--criteria v113` 分别调用两份合同。

三条不可放宽的事实：

- **Copilot 没有工具**：它对工程现场的全部认知来自调用方整理的材料。
- **CONSULT 是建议**：ZCode 可在工程中主动发起（不需要用户批准），核实后自行决定采纳与否；
  重大不采纳需说明理由。CONSULT 不自动触发 FINAL REVIEW。
- **没有调用就没有 Copilot 裁定**：FINAL REVIEW 是可选能力，普通任务由 ZCode 自主验证并由
  ChatGPT 产品验收即可完成；实际发起裁定时的 PASS 只是工程质量判断，不产生
  COMMIT / PUSH / PR / MERGE / RELEASE / DEPLOY 授权。

## 2. 角色职责

| 角色 | 职责 | 关键限制 |
|---|---|---|
| 用户 | **产品方向**、目标、优先级、重大取舍、**全部操作授权**、最终业务接受 | 授权只来自用户；PASS 不带来新授权 |
| ChatGPT（用户侧） | 在用户确定的产品方向内，负责产品与市场研究、目标/业务规则/完成条件定义、方案与风险判断、传达用户已授予的授权，并按 PRODUCT ACCEPTANCE 七项（参考结构，非强制模板）做产品验收 | Copilot 不重新定义目标、不改写条件；不自行改变产品方向；不冒充工程执行者 |
| ZCode 主代理 | **唯一工程执行者与技术决策主体**：自主整体规划、连续执行、调查、方案、实现、构建、测试、修复、验证、交付；任务首次进入 PARTIAL 时按全局规则强制发起一次 Copilot CONSULT | 不擅自改变产品目标、业务规则或授权范围；普通任务自主验证并整理工作回报 |
| 内置 `Explore` | 独立只读调查 | 含 `Bash`，不是只读沙箱；不注入 AGENTS.md，必须给范围与背景 |
| 内置 `general-purpose` | 边界清晰的独立交付物 | `tools=["*"]` 并继承 MCP；不能当只读复核者 |
| Copilot（默认 `gpt-6.3-astra-medium`，两级授权备用） | 按需 CONSULT（含 CHALLENGE）与可选 FINAL REVIEW 的现场高级技术顾问/独立评审者 | 零工具、单轮；不执行工程、不接管技术决策、不产生授权、不是审批节点 |

**模型独立 ≠ Agent 独立。** 独立性由独立上下文与独立取证保证，不由模型名或 Profile 名保证。

## 3. 模型路由规则

- **唯一的远程调用入口是 Copilot**：只有 `scripts/sol_call.py`（历史文件名，保留不改）可以导入
  网络客户端、读取本机 CPA 凭据与模型名。其他脚本不得导入网络客户端或读取凭据。
- **有序三级模型路由（V12.1.0）**：默认主模型 `gpt-6.3-astra-medium`；第一备用
  `gpt-6.3-astra`；第二备用 `gpt-6.2-sol`。仅当前一级发生**可明确归因**的模型级/传输级故障时
  才按顺序调用下一级，每级最多一次，任一级成功且通过身份/响应/候选绑定核实后立即停止；
  业务判断 PARTIAL、评审不通过、证据不足等正常有效结果不得触发回退。注册表外模型名一律拒绝发送。
- **正式调用只接受指定主模型**：CONSULT 与 FINAL REVIEW 显式请求任一备用模型都会在
  发送前被拒绝（`cognition_model_not_primary`，同时进入 `binding_problems`）；备用模型只能由
  回退路径接管同一次调用。两级备用均为正式授权模型，成功接管且全部有效性校验通过时产生有效
  裁定/结果，不要求重新调用主模型，不冒充主模型。
- **历史记录按版本判定主模型**：`copilot_version >= 12.1.0` 以 `gpt-6.3-astra-medium` 为主模型
  （允许授权备用 `gpt-6.3-astra`、`gpt-6.2-sol`）；`11.8.0 <= version < 12.1.0` 以
  `gpt-6.3-astra` 为主模型（允许授权备用 `gpt-6.2-sol`）；更早记录以 `gpt-6.2-sol` 为主模型；
  版本缺失时三种已登记模型按兼容规则读取。回退记录须有完整尝试序列与成功行证据；该兼容只影响
  读取与复验，不放宽身份、回退或有效性检查。
- **CPA 别名与身份核验**：CPA 已确认 `gpt-6.3-astra-medium` 是 `gpt-6.3-astra` 的别名（payload
  override 固定 effort medium），上游可能回显本名或 canonical 名；只接受严格白名单
  `MODEL_ALIASES = {gpt-6.3-astra-medium: gpt-6.3-astra}`，其他回显仍为身份不符并触发合规回退。
  两级 Astra 共用同一上游模型与故障域；`gpt-6.2-sol` 为不同上游模型但共用本机 CPA/OAuth 账号池。
  上游回显 `model` / `reasoning.effort` / `reasoning.mode` 与请求/钉死值不一致即拒绝消费；
  主模型直接成功要求未 fallback 且回显属于请求模型白名单集合；授权备用成功要求请求为主模型、
  实际模型属于对应级授权链、尝试序列完整且成功行回显一致。回退不得绕过参数校验、候选绑定或
  其他安全约束。
- **固定参数**：本机 CPA `http://127.0.0.1:8317/v1`、`/responses`、`reasoning.effort` 按模型钉死
  （`gpt-6.3-astra-medium`=`medium`，`gpt-6.3-astra`=`medium`，`gpt-6.2-sol`=`high`；历史
  `high` 记录按版本复核）、`reasoning.mode="standard"`、零工具（无 `tools`/`functions`，
  `tool_choice="none"`）、单轮、最多三次尝试（默认一次 + 至多两级有序备用各一次）。
- **失败纪律**：不自动重试主模型、不换 Provider、不静默降级模型或推理强度、不伪造裁定；
  全部失败时如实报告各次尝试、失败原因与回退顺序，不循环、不产生虚假成功。
  授权备用成功记录 `fallback_used=true` 与实际身份/层级/尝试顺序，可用但须如实展示。
- **模型名 ≠ 上游身份**：更强的独立取证见 `references/evidence.md` §5（`model_usage`、
  rollout `providerId`/`x-cpa-trace-id`、CPA `usage_events` 三方互证）；Agent 自报不作证据。
- 不修改 Provider、模型路由与 CPA 配置；相关变更须用户单独授权。

## 4. 工程执行规则

1. 修改前核实项目身份、分支、`git status`、相关入口与既有改动；保留他人及任务外改动。
2. 只改与本任务相关的文件；不顺手重构、格式化或修复无关内容。
3. 运行测试：

   ```bash
   python3 -B -m unittest discover -s tests -p 'test_*.py'
   python3 -m compileall -q scripts
   ```

   新增行为应有对应测试；不得为通过而放宽断言或删除测试。
4. 检查实际 diff，清除调试残留、秘密和任务外内容。
5. 源码改动后必须同步并复查：

   ```bash
   python3 scripts-sync/sync_runtime.py --apply
   python3 scripts-sync/sync_runtime.py --check             # 缺失 0、不同 0
   python3 scripts-sync/sync_runtime.py --baseline          # 分发源码变化后重建基线
   python3 scripts-sync/sync_runtime.py --verify-baseline   # 只读校验，必须通过
   ```

   `--baseline` 只记录 Git 跟踪文件。**新增分发文件必须先 `git add` 明确路径再 `--baseline`**，
   否则不会被纳入基线保护，`--verify-baseline` 也会失败。顺序固定为：暂存新增文件 →
   `--baseline` → `--verify-baseline` → `--check` → 分发相关测试。
   `--prune` 只在明确要求清理运行时退役文件时使用，且**必须**用 `--prune-from OLD.sha256` 指定
   旧版本的受管清单；工具只删除「旧清单内有、按清单 SHA-256 逐字核验一致」的退役文件，
   未受管、已修改与状态目录一律保留，并在预检里逐项列出计划与保留项。
   版本号只从 `scripts/copilot_sol.py` 的 `__version__` 或 `SKILL.md` 的 `Copilot vX.Y.Z` 读取。
6. 授权口径：本工作区内的源码、配置与文档改动属任务内正常写入；在**已配置且已授权**的
   Provider/模型/账户内发起 Copilot 调用属任务运行成本，不逐次请示，仍受显式限额与服务商门禁约束。
   以下须单独授权：新增/更换 Provider、调整模型路由与兜底策略、账户/凭据操作、充值/订阅、
   读取或披露敏感凭据、COMMIT / PUSH / 发布 / 部署 / 建 PR 或 Tag，以及任何工作区外写入。
   调用记录（`.copilot-sol/`）是 Git 忽略的本地证据，写入它不构成正式知识或交付。

## 5. Copilot 使用纪律

- **CONSULT 不是审批**：发起后继续干活，不等待、不阻塞、不因等待模型停工。
- **CHALLENGE 不是新阶段**：它只是 CONSULT 的提问方式，复用同一次调用，不构成审批或门禁。
- **FINAL REVIEW 不是默认门禁**：普通任务不强制发起，CONSULT 也不自动触发；仅用户明确要求
  （含 ChatGPT 在用户明确委托及授权范围内转达）独立审查，或存在架构、安全/权限/隐私、数据迁移、
  支付/广告链路、重大稳定性兼容性等实质风险时由 ZCode 按审查价值发起；ChatGPT 自主建议不构成
  用户要求。是否强制由任务明确要求，不自行设立审批门禁。
- **不重复付费**：记录键 = 模式 + `materials_sha256` + `candidate_sha256` + 模型 + 图片集 +
  `--context` + `--question` + 条件清单指纹 + `feedback_sha256`（`request_key`）；命中按协议复用缓存。
  首次真实 PARTIAL 或新用户明确要求按全局 §4.3 独立记录触发事实（新用户要求是新的义务事实，不伪造技术新证据），
  同一已履行事件不重复；未决传输、绑定唯一性与外发授权仍按协议检查。按需追加仅在证据、根因或阻塞实质变化时重问；`--force` 需说明变化点。
- **执行反馈是同一 CONSULT 的增量输入**：`--prior-consult` 只接受身份、响应及绑定校验有效（含授权备用模型成功接管且 `fallback_used=true`）且有 `request_key`/`reply_sha256` 的 CONSULT 记录，压缩为最小摘要；`--feedback` 只写真实执行结果与变化点。反馈先于旧判断发送，旧结论标注为「判断，不是新证据」，回复须逐项说明仍成立/被推翻、修订判断与 falsifier。不建会话状态，不复制父记录原文。
- **发起 REVIEW 前必须有最终工程验证**：测试/构建/运行证据先完成，再发起裁定；REVIEW 不能替代验证。
- **候选绑定**：REVIEW 缺 `candidate_sha256` 直接拒绝发送；条件清单不合法或重复拒绝发送（条件清单可为空，但空清单不能 PASS）；回复必须逐字回显候选摘要。
- **裁定硬化**：`pass` 在条件为空、条件漏项/重复/清单外/无依据、任一模型/调用方条件非 `met`、
  或存在 `blocking`/`major` 的 `defect`/`evidence_gap` 时单向降级为 `partial`；
  `process`/`improvement`/`limitation`、`minor`/`info` 与 `recommendations` 不阻止 PASS。
  `owner=tool` 的 `review_identity` / `candidate_binding` 由工具核销，模型自报存
  `model_status` 不参与裁定；`owner=executor` 以调用方状态与依据为准。PARTIAL 必须给可执行
  `must_fix`（记录同时保留旧键 `next_actions`），BLOCKED 必须有 `kind=defect|evidence_gap`
  的带说明 `blocking` 发现。已 `resolved` 的问题无新证据（`history.basis`）不得重提。
  不得绕过或放宽该逻辑。
- **失败不等于结论**：失败落 `ok=false` 记录且无 `verdict`；已收到的原文与 `reply_sha256` 一并
  保留。不得据此声称任何裁定。
- **旧结论不沿用**：候选或材料变化后，`verify` 按记录里的候选重采集（含 APK/显式文件）并报
  `candidate-changed` / `materials-changed`；还会重新解析原文核对 `verdict`/`criteria` 来源。
  影响已审行为/依赖/配置/安全/强制条件时必须重新评审。
- 不重做治理层、任务台账、状态机、门禁或自动提醒；需要变更时先说明影响并取得授权。

## 6. 修改与交付纪律

- 只暂存明确路径，禁止 `git add .` 与 `git add -A`；提交前检查暂存 diff，确认无秘密、凭据、
  真实调用记录、临时状态或任务外改动。commit 授权不含 push。
- 不提交 `.env*`、API Key、凭据、`.copilot-sol/`、`.audit/`、运行时状态、数据库、备份或
  `__pycache__`；这些由 `.gitignore` 与同步工具排除。
- 交付时严格区分：已完成 / 未完成 / 未验证；ZCode 实际执行 / Copilot 独立判断 / 用户授权。
  不得把执行报告描述成独立验证，不得把兜底结果当主模型裁定。
- 文档职责单一：长期决策进 `docs/DECISIONS.md`，当前现场进 `docs/STATUS.md`，执行规则进本文件，
  触发与用法进 `SKILL.md`，详细协议进 `references/`。同一规则只保留一处权威定义。
- 不修改其他 Skill、全局 `AGENTS.md`、CPA Provider/模型路由/凭据，也不删除历史审计、备份或
  归属不明的内容；发现敏感信息或归属不清时先保护并报告。

## 文档导航

- 项目定位与用法：`README.md`
- 角色职责：`docs/PROJECT-CHARTER.md`
- 阶段目标：`docs/ROADMAP.md`
- 已确认 / 建议 / 待决：`docs/DECISIONS.md`
- 当前证据与未验证项：`docs/STATUS.md`
- Skill 入口与规则：`SKILL.md`
- CONSULT 协议：`references/consult.md`
- FINAL REVIEW 可选契约：`references/final-review.md`
- 原始验收合同（历史）与 H1：`references/conditions.md`
- 候选与证据：`references/evidence.md`
- 运行时实现：`references/runtime.md`
- 设计咨询：`references/design-review.md`
- 版本沿革（只读历史）：`references/history.md`
