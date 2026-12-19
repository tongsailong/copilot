# DECISIONS

> **术语与模型状态（v9.14.0，2026-11-28）**：本文件保留历史原文。SOL 术语与 `sol_*` 文件名、
> `sol-*` 命令名、`sol_calls`/`sol_reuses`/`sol_schedule` 状态键已统一为“认知 / cognition”；
> v9.10.0 曾移除 `gpt-6.2-sol` 与 `--model`、只保留 `gpt-6.2-astra`，v9.14.0 经一次真实
> 诊断调用验证后用 `gpt-6.2-sol` 恢复为默认模型，`gpt-6.2-astra` 保留为显式可选
> （`COPILOT_COGNITION_MODEL`），仍没有 `--model` 开关与自动回退。历史段落里的旧名
> 只作事实与审计记录，不代表当前角色、模型、命令或默认配置。

已确认 = 当前执行依据；建议 = 尚未采纳，需要用户授权；待决 = 需要业务或授权决定。
本文件不把建议或规划写成既成事实。

## v14.0.0 新增决策（2026-12-19，认知效率与调用性能重构）

1. **保留 v13 架构，只做有证据的定点优化。** 不重写协作系统、不新增摘要模型/向量检索/状态
   系统/依赖；所有模型路由、三级回退顺序、Schema 解析、候选冻结、历史兼容和授权边界不变。
2. **总等待预算是有界客户端控制，不是平台硬保证。** 每次正式调用默认 510s；单次尝试
   min(300s, 剩余预算)，剩余不足 1s 不发起下一级；默认传输按 deadline 收紧连接/读取。保留
   同域 Astra 尝试，不默认跳过、不自动重试；成功/失败记录 `wait_budget`/`budget_exhausted`，
   `within_budget` 仅为观测；失败记录继续严格校验 attempts 链。
3. **单一规则源与未决优先的上下文。** 输出契约只展开一次；反馈块只压缩重复要求，不丢决策
   增量/证据适用性/目标与路线连续性/用户介入门槛；`PRIOR_FIELD_ORDER` 让
   `evidence_gaps/user_decision/challenges` 先于一般 `next_actions` 和长根因/方案（REVIEW F1
   修复）；目标锚点不重复展开；定向 REVIEW 仅压缩调用方已验证通过（resolved+passed+证据）
   的旧 finding 详情，未决和未验证项保留完整依据。
4. **REVIEW 材料充分性提示只建议不阻断。** `sufficiency_guidance` 写入 preflight facts/warnings，
   不改变 `problems`、`ready`、请求指纹或发送资格；模型独立发现与阻断效力保持。
5. **统计归因保留证据边界。** `task_metrics.py --copilot-usage` 不把未配置来源当零调用，CPA
   无窗口不扫全时期；失败/回退成本与端到端等待并列；逻辑输入指纹仅用于分析，绝不作为
   缓存、授权、`request_key` 或去重身份；旧记录缺关键输入摘要时不并入精确重复组。
6. **首次 PARTIAL 强制 CONSULT 的补做只如实补救，不追溯改写。** REVIEW F1 确认时未发起
   `--partial-event` 绑定 CONSULT 是流程遗漏；先修复不能免除义务。补做必须保留原
   `event_time`，由工具记录实际 `event_received_at` 与延迟秒数，不复写历史材料或原 REVIEW
   记录；材料/报告与实际代码不一致须显式披露。

## v13.0.0 新增决策（2026-12-16，核心架构重构与认知效率优化）

1. **按职责拆分并保留唯一入口。** `sol_call.py` 仍是唯一网络与凭据访问入口及兼容 facade，
   纯逻辑拆为 `copilot_policy`（模型注册/三级路由/回退/历史版本）、`copilot_inputs`（输入与
   条件）、`copilot_visual`、`copilot_outputs`（输出契约/解析/重放）、`copilot_prompts`、
   `copilot_request`、`copilot_review_context`（目标/反馈/评审增量投影）、
   `copilot_verification`（统一核验/消费裁决/来源核验）、`copilot_provenance` 及公共模块；
   `copilot_sol.py` 保留 CLI 编排，日志/partial/渲染/preflight/记录 I/O 拆到独立模块。
   不引入框架、依赖或新治理流程。
2. **统一请求文本与指纹。** `context`/`question` 首尾空白在 CLI 与 `run_sol` 统一按
   `normalize_request_text` 规范化（不改写内部内容），指纹、提示词与记录同用规范文本；
   V13.0.0+ 记录要求存储文本与请求摘要严格逐字一致，历史记录保留 strip 兼容。
3. **统一记录核验与消费。** `verify_record` 产出结构/重放/绑定/路由/消费事实，
   `decide_record_use(record, purpose)` 按正式输出、缓存复用、父记录继承、partial 与 verify
   统一裁决；缓存复用按模式分别为 `consult_cache`/`review_cache`，与正式输出、
   `extract_prior_consult`/`extract_prior_review`、preflight、CLI verify、journal 对账与
   partial 恢复均走同一路径。CONSULT 拒绝时保留完整记录核验问题（含
   `candidate-changed`/`materials-changed`/`candidate-drift`）并合并自身有效性问题与理由，
   不丢失现场漂移诊断。父 CONSULT/REVIEW 继承前必须完成完整原文重放与身份/路由/绑定核验。
   成功结果核验与合法失败证据核验分流：成功链要求唯一且终止的成功行，失败证据由
   `failure_route_problems`/`failure_evidence_problems` 按零成功失败链、失败决定与理由、
   终态拒收后成功响应行、错误字段、派生回退字段与现场漂移单独核验，仅 `failure_audit`/
   `verify_failure_record` 审计证据完整性；失败记录对全部正式输出、缓存、父继承、partial 与
   `verify` 消费用途仍拒绝，`verify` CLI 审计失败证据仍输出 `valid=false` 并退出 9。
4. **回退派生字段闭合校验。** V12.1.0+（及缺失版本但带新形态字段的记录）校验
   `fallback_tier`/`fallback_model`/`attempts_count`/`model_attempt_order`/
   `configured_fallback_models`/`requested_effort`（V13+）/尝试行字段类型与顺序、成功行唯一性、
   唯一成功必须为最后一行与 effort 闭合；失败行的 `fallback_decision` 是否允许及理由由共享
   派生函数 `fallback_decision_outcome`（错误类/错误码/上游限流码）重新计算并逐行核对，
   越权允许、拒绝理由不符或成功行非终止都拒绝。零成功链不在成功策略中虚构成功索引，交由
   失败证据策略核验。历史记录按版本兼容。
5. **提示词与上下文效率。** 提示词移除写死的模型身份，身份/回退由工具记录上游回显决定；
   删除与输出契约重复的 JSON 模板和重复段落；CONSULT 最新执行反馈先于长材料发送，强调最新事实、
   关键证据、被证伪假设与未解决缺口；输出契约与既有测试语义保留。
6. **运行时来源覆盖完整模块。** `runtime_provenance` 记录 22 个分发脚本的逐文件 SHA、
   `runtime_modules_sha256`、manifest schema 与入口脚本哈希（旧字段语义保留），核对已加载
   项目模块来源目录一致（`runtime_module_origins_ok`，不记录绝对路径，仅覆盖已加载且模块名
   属于分发脚本的模块，不宣称磁盘未加载模块或全部模块已加载），调用开始快照、
   结束复核稳定性；V13.0.0+ 记录要求清单恰含全部 22 个分发脚本、schema/入口/来源字段齐全、
   入口 `runtime_script` 必须属于 `runtime_modules` 清单且入口 SHA 与清单一致，`snapshot`
   稳定性复核同样拒绝清单外入口或摘要不符，失败/中断记录保留调用时来源证据，历史记录按
   版本兼容。
7. **r2 定向复审修复轮。** 命名合同 REVIEW 的 `criteria_mode` 由 CLI 显式传入
   `_review_locked` 并落盘 `criteria_contract`，v113 与自定义条件均有隔离成功返回与 journal
   终态回归；失败证据核验与正式消费分流、运行时入口归属/摘要与复核 fail-closed 均按上述
   第 3、4、6 条落地并覆盖回归测试。
8. **PARTIAL CONSULT 失败复盘与输出契约消歧。** 首次 PARTIAL CONSULT 把 `root_cause`
   返回为数组被严格解析拒绝，根因是旧输出契约未显式区分标量文本字段与字符串数组字段，
   且 ROOT CAUSE 指令“多个原因并存时排序”未要求合并到同一字符串；解析器严格拒绝本身正确。
   最小修复为：输出契约新增“字段类型”硬性要求（`assessment`/`root_cause`/`recommendation`
   必须是单个字符串，其余八个字段必须是字符串数组），ROOT CAUSE 指令明确多个原因写入同一
   `root_cause` 字符串、不得拆数组，解析器保持严格校验并增强 `cognition_consult_field_invalid`
   诊断；正式运行时补证咨询进一步指出可选字段标题仍笼统允许空数组覆盖标量字段，遂补充明确
   “无内容时可省略；仅字符串数组字段可给空数组，标量字段提供时必须是单个字符串”，解析器仍
   拒绝空数组；历史解析口径与失败记录保持不变，不放宽可信性要求。

## v12.1.0 新增决策（2026-12-16，默认模型切换与有序三级故障回退）

1. **正式调用统一有序三级模型路由。** 所有 CONSULT / CHALLENGE / REVIEW 及其他正式 GPT 调用
   路径默认主模型 `gpt-6.3-astra-medium`（`reasoning.effort=medium`）→ 第一备用
   `gpt-6.3-astra`（`medium`）→ 第二备用 `gpt-6.2-sol`（`high`），复用既有模型配置、故障分类、
   超时与尝试结构；仅当前一级发生可归因的模型级/传输级故障时调用下一级，每级最多一次，任一
   级成功且通过有效性校验后立即停止，不循环、不重复重试、不无意义等待。依据：用户任务书明确
   指定该三级顺序与约束；本机 CPA `/v1/models` 与配置核实三者可用，`gpt-6.3-astra-medium`
   是 CPA 提供的完整模型 ID，配置中为 `gpt-6.3-astra` 的 alias 且 payload override 固定
   `reasoning.effort=medium`。不修改 CPA/OAuth/账号池/全局模型路由。
2. **严格别名白名单与身份核验。** `MODEL_ALIASES = {gpt-6.3-astra-medium: gpt-6.3-astra}`；
   请求主模型时只接受本名或 canonical `gpt-6.3-astra` 回显，其他回显仍判身份不符并触发合规
   回退。授权回退记录要求请求为主模型、实际模型属于对应级授权链、attempts 恰有一个成功行且
   回显一致、存在主模型失败行、尝试序列恰好覆盖到成功级；V12.1.0+ fallback 记录缺 attempts
   判无效。回退不绕过身份/参数/候选绑定/候选冻结等安全约束；CPA 已知 `gpt-6.3-astra-medium`
   与 `gpt-6.3-astra` 共用同一上游模型与故障域，`gpt-6.2-sol` 为不同上游模型但共用本机
   CPA/OAuth 账号池，这些共享故障域如实披露、不视为完全独立容灾。
3. **两级备用均为正式授权来源，正常业务结果不触发回退。** 备用成功接管且身份/响应/候选绑定
   核实通过时结果有效，不要求重调主模型；业务判断 PARTIAL、评审不通过、证据不足等正常有效
   回复不是故障，不触发回退；认证、凭据冷却、请求构造 4xx、额度/支付、无法归因 429、解析/
   质量问题等不可回退错误保留原失败。
4. **记录、指纹与历史兼容。** 成功与失败记录保留初始请求模型、实际回显模型、请求/实际推理
   强度、`attempt_index`、`fallback_tier`、`fallback_reason`、`fallback_decision`、
   `model_attempt_order`、`attempts_count` 与两级备用配置；请求指纹仍以初始 `requested_model`
   与主请求 effort 生成，新旧模型请求不复用；版本化历史路由：>=12.1.0 以
   `gpt-6.3-astra-medium` 为主模型并允许两级备用，11.8.0–12.0.x 以 `gpt-6.3-astra` 为主模型
   且只允许 `gpt-6.2-sol` 备用，<11.8.0 以 `gpt-6.2-sol` 为主模型；旧记录按原版本继续
   `verify`，不改写历史。
5. **保留 V12.0.0 协作机制。** CONSULT/REVIEW 触发规则、CHALLENGE、角色权责、证据要求、
   候选绑定与历史接口名（`copilot-sol-*`、`sol_call.py`、`COPILOT_SOL_*`、`.copilot-sol/`）
   保持不变；最小充分，不做无关重构。

## v12.0.0 新增决策（2026-12-16，现场问题解决与持续认知协作）

1. **REVIEW→CONSULT 单向只读投影。** 新增 `consult --prior-review <有效 REVIEW 记录>`，
   构建 `copilot-consult-prior-review/v2` 有界参考对象并保留在记录中（逐字段投影计量/关键项优先/
   省略截断披露/来源定位校验，经 `feedback_binding` 进入请求指纹）；旧 v1 只读兼容；复用既有 REVIEW 有效性、
   候选与原文重放核验，不重写全文；旧 REVIEW 是旧判断、不是新证据、不是父 CONSULT，不替代
   本轮独立判断、不豁免首次真实工程 PARTIAL 强制 CONSULT；REVIEW 仍拒绝 `--prior-consult`，
   CONSULT 不产生第二裁定、不新增第三调用模式。
2. **多轮目标连续性与执行反馈闭环。** 父摘要新增目标/问题锚点（`goal_context` 优先，来源
   `context_text`/`question_text`）、`user_decision`/`discoveries`/`challenges`；普通 `--context`
   为本轮增量，显式 `--goal-replace` 才替代锚点，保存 source/increment/history 与 `feedback_binding`；
   不递归拼历史、不建会话服务。反馈要求逐项核对执行结果/调整拒绝理由/预期是否成立/新证据/原问题是否解决/
   剩余验收缺口/新判断；明确 ADOPTED≠已解决、命令成功≠目标达成、测试通过≠产品目标达成；
   不设机械调用次数上限。
3. **问题解决与路线重判提示。** CONSULT 提示词要求复杂问题给出目标与实际差距、根因/置信度/
   证据边界、假设挑战、继续/调整/更换/停止路线选择、带目标边界预期结果的下一步、完成信号、
   失败回退、再反馈条件与必要用户决定；明确 DeepSeek/ZCode 执行验证与 GPT 独立判断分工；
   简单咨询保持简洁；无效路线识别基于证据而非固定失败次数门槛，不降低验收。
4. **认知结果完整消费与无效门禁。** 终端/Markdown 补齐 REVIEW `next_step`/根因聚合/`must_fix`
   与 CONSULT 方案/证据缺口/用户决定/主动发现等；统一 CONSULT 有效性判定（缺身份/响应有效
   标志、未授权 fallback 不展示/不复用），无效结果只保留原始诊断；REVIEW 结果字段从原文完整
   重放核验（缺失字段/别名冲突拒绝），防改写记录后通过 verify。评审修复轮补齐：显示/消费
   同一有效性口径、反馈与投影绑定防替换、别名冲突与删字段重放、有界投影关键项与省略披露。
   定向复审 r2 修复轮进一步收敛：① 现行正式可消费 CONSULT 必须齐备 `request_key`/
   `reply_sha256`/非空字符串 `reply_text` 并统一走 `record_problem` 重放，移除最小夹具豁免
   （合法授权备用与旧版记录按完整原文/版本兼容）；② 继承锚点仅为历史声明，本轮明确撤销/
   收紧/重定目标优先，未消解冲突不得继续依赖争议授权并须最小核实，普通增量以待核验来源携带
   至下一轮，`--goal-replace` 才替代并保留旧锚点历史；③ `feedback_binding` 直接绑定父
   `request_key`/`reply_sha256`、目标来源引用与目标/增量/替代历史摘要，校验存在性、来源语义
   与错误类型；④ 投影从可信原文计量 `summary`/`next_step` 原始/保留长度，处置保留首次裁剪
   `truncated_fields`/`original_lengths` 并在提示词/渲染披露受影响条目与截断前长度，元数据
   不进入正文且不覆盖首次原始长度。
5. **宿主协作规则配套。** 全局 `~/.zcode/AGENTS.md` 升级 V16.0.0：补全 ZCode/DeepSeek/GPT
   职责、主动消费与反馈、多轮目标连续性、PASS 停止/PARTIAL 继续/BLOCKED 最小用户介入、无效
   路线重判与 REVIEW 收敛边界；授权、安全、证据与强制 CONSULT 底线不变。
6. **不新增治理层。** 无任务库、状态机、后台守护、Hook、自动执行、自动 REVIEW 或机械轮次
   门禁；模型路由、Astra medium / Sol high 备用、Provider、超时/重试/兜底、零工具与历史记录
   兼容不变。

## v11.19.0 新增决策（2026-12-16，评审收敛与根因决策能力）

1. **范围分类不降低阻断强度。** findings 可选 `scope` 只用于区分范围内外/邻接风险；当前改动
   回归、原目标直接依赖破坏、有证据的重大安全/隐私/数据风险仍按 blocking/major 的 defect 或
   evidence_gap 阻断。范围外/可选建议不自动成为 MUST_FIX；不新增评分体系或审批门禁。
2. **重复缺陷聚合共同根因。** 可选 `root_cause_analysis` 要求引用本次 findings 与证据，记录
   适用限制、局部修补收益成本与方案动作（局部修复/改设计/收窄边界/定义边界/拆分）；是否改
   方案仍由 ZCode/用户决定，不自动触发 CONSULT 或改状态。
3. **工具注入增量上下文而非只改提示词。** `review --prior-review --finding-disposition` 由
   工具校验上一轮记录与处置、抽取压缩上下文（旧判断不是新证据、旧新候选区分、轮次链）并注入
   提示词；`review_context_sha256` 作为可选指纹字段，旧记录与无参数请求指纹不变；`verify`
   核验摘要与候选绑定。缺处置只标注，不阻断调用。
4. **PARTIAL 不自动导出再 REVIEW。** 可选 `next_step` 给退出建议；建议 `targeted_rereview`
   须说明自验为何不足、下轮焦点、最小证据与停止条件。默认一次完整 REVIEW + 可选一次定向复审
   后自验；第三轮起不默认推荐同一复审（重大新风险/候选实质变化/用户明确要求除外），仅认知
   指引，不新增硬轮次门禁、自动调用或重试。
5. **CONSULT 与 REVIEW 衔接。** CONSULT 可复用历史 REVIEW findings、演进与执行反馈识别共同
   根因和方案方向，但不输出第二个裁定、不替代首次真实工程 PARTIAL 强制 CONSULT，不改变任何
   强制触发规则与状态分类。模型路由、推理强度、Provider、超时/重试/兜底、零工具与视觉机制
   保持不变。

## v11.18.0 新增决策（2026-12-16，Astra medium 统一与复盘效率收敛）

1. **推理强度按模型钉死，不做自动路由。** 主模型 `gpt-6.3-astra` 所有正式调用统一
   `reasoning.effort=medium`；授权备用 `gpt-6.2-sol` 保持 `high`。两者均显式
   `reasoning.mode=standard`，构造层与传输前按模型校验，上游回显存在但不一致即拒绝消费；
   不自动升档到 high/xhigh/max，不依赖上游默认值。Provider、Responses API、模型身份、
   零工具单轮、备用模型与故障兜底策略不变。
2. **请求身份与历史记录兼容。** `reasoning_effort` 进入 `request_inputs` 与 `request_key`；
   V11.18.0 前的记录按 `copilot_version` 仍以 `high` 校验并保留原文，不被新的 medium 请求
   复用；模型身份、回显与 `actual_effort_independently_verified=False` 的边界不变。
3. **效率收敛落在提示词与可观测性。** REVIEW 一次给全全部适用 MUST_FIX，定向复审只核销
   未解决项、检查修复差异与关联风险及必要新增证据，范围外只报重大安全/数据完整性风险；
   CONSULT 输出与增量反馈只报核心判断/关键依据/决策增量，不设机械字数上限。记录补充失败
   尝试与总耗时、journal `reasoning_effort` 及失败 `reasoning_config`，便于区分调用耗时、
   重试/兜底与同一请求的重复处理；不新增常驻服务、独立数据库或治理层。
4. **不做无证据重构。** V15.1.0 耗时复盘显示约 99% 墙钟在模型/工具串行循环，Copilot 调用
   约 27%；超时 300 s 制造失败的证据不足，重试/兜底次数与强制 CONSULT/REVIEW 机制不动。

## v11.12.0 新增决策（2026-12-14，认知效率与轮次收敛）

1. **CONSULT 以最小上下文启动。** 首次真实 PARTIAL 出现时，只要已有原始目标、当前主要问题、
   约束、已知事实/证据、已尝试方案（如有）与核心问题就立即发起；缺失信息标 `NOT_VERIFIED`。
   不为咨询重建材料包：不重扫全仓、不重建任务档案、不重复截图、不重复跑已有有效测试、不重排
   日志或报告、不为固定格式重复生成文件；REVIEW 的四小节材料准入不适用于 CONSULT。
2. **调查请求复用 `next_actions`，不新增回复字段、schema 或 CLI 标志。** 约定
   `调查[P0|P1|P2]｜问题｜所需证据｜会改变的决策｜完成信号`，最多 3 项，按决策影响排序；
   普通下一步保持自由格式。父摘要对 `next_actions` 去重并把调查项确定性前置，单项超限时保留
   尾部（完成信号）；该处理只影响摘要呈现，不改变记录原文与 `request_key`。
   ZCode 逐项记录 `ADOPTED` / `MODIFIED` / `REJECTED` 与实际证据；调查请求不是工程命令，
   也不产生授权。未解决项在后续反馈中保留，已解决项不得无新证据重提。
3. **追加调用前必须自问五件事**：同一问题？同一决策？实质新证据？原判断已足够？新调用可能
   改变决策？普通代码/文案/资源修改、测试结果、候选 SHA 变化、阶段变化、单纯 PARTIAL、
   按原方案继续修复、换一种说法都不触发新调用。允许追加的只有：新根因、新证据推翻关键判断、
   新的重大技术/安全/数据完整性风险、无法自行解决的关键业务规则冲突、原方案失效且存在实质
   技术分歧。1–2 次真实调用是效率目标，不是硬上限，也不得为凑次数压制必要咨询。
4. **额外调用理由写入 `--question`。** 记录已保存 `question_text`，无需新增审计字段；理由写
   「新问题、相比上一轮新增什么、为何历史不足、希望改变什么决策、为何不能自主解决」，证据
   与处置写 `--feedback`。
5. **REVIEW 只审最终稳定候选。** 不审中间候选、不为每次修改重发；Finding 一次性集中修复，
   非阻塞建议按价值处置；只有原关键判断因新证据失效或出现重大新风险需独立确认时才针对性
   复核；不为形式 PASS 扩大范围。
6. **兼容与安全不变量保持不变。** 回复 schema、`request_key`、Journal、模型身份与 fallback、
   推理强度（high/standard）、退出码契约、Provider 与模型路由均未改动；旧记录仍可 `verify`
   重放。效率指标的不可核实基线标 `NOT_VERIFIED`，不以 token 数代替实际耗时。

## v11.11.6 新增决策（2026-12-14，journal 持久化与并发安全最小修复）

1. **“不存在”只能由 `lstat` 的 `ENOENT` 证明。** 存在但不可读、截断、非法 JSON、非对象、
   未知 schema、缺失或未知 status、`request_key`/事件身份不符、`completed` 但记录缺失，
   一律按损坏失败关闭（退出 9，`--force --reason` 也不放行），打印 `call-indeterminate`
   与具体 reason；不删除、不覆盖、不自动归档、不绕过去“修好”它。历史 journal 缺字段不因此
   被拒，只有字段存在且不符才拒绝。合法未决状态（prepared/in_flight/response_lost/
   indeterminate）仍保留原有的显式 `--force --reason` 重试通道。
2. **同键调用串行化，不等待、不并发发送。** per-request `flock`（`.lock` 只增不删、非阻塞）
   覆盖检查 → 发送 → 终态提交；拿不到锁退出 9。锁顺序固定为“首次 PARTIAL 绑定锁 →
   journal 锁”，不形成环。保护范围限于同一 `--out` 同一 `request_key`。
3. **关键状态必须在进入传输前可靠落盘。** 唯一临时文件（`mkstemp`）+ 文件 fsync +
   `os.replace` + 目录 fsync；目录 fsync 只容忍该文件系统不支持的
   `EINVAL`/`ENOTSUP`/`EOPNOTSUPP`/`EBADF`，其余错误与文件级失败同样退出 7。若失败发生在
   `os.replace` 之后，磁盘上可能已是 `in_flight`：诊断如实报告磁盘真实状态，并说明
   `prepared` 与 `in_flight` 都阻止自动重发，不谎称“保持 prepared”。
   旧 journal 改为**复制**留档（`<stem>.<UTC 时间戳>.json`），主路径全程不消失，
   消除“归档后、新写前”的空窗。
4. **发送阶段持久化失败阻止发送，不伪造发送事实。** `_emit(phase="send")` 异常不再被吞：
   标记 `journal_persist_failed=True`、`request_attempted=False`、
   `send_observed="not_attempted"` 后上抛，传输层零调用。磁盘状态按失败位置区分：替换前失败
   留下 `prepared`；替换后目录 fsync 失败留下 `in_flight`（保守方向——we 未进入传输却记成
   可能已进入，两者都阻止自动重发）。选择保守状态而不是回滚重写：回滚本身是第二
   write，可能以同样方式失败并制造新的不确定性。诊断实测报告真实状态，不谎称 prepared。
   `raw`/`attempt_failed` 阶段记录失败仍只吞掉（远程结果已发生）。
5. **核心不变量：无法证明请求尚未发送，就绝不能自动重发。** 状态枚举、`send_unknown`
   保守语义、F2/F6/F8/F9 机制、Provider/模型路由与 `reasoning.effort=high` 均不变；
   v11.11.5 披露的三项残余风险（损坏即不存在、固定 `.tmp` 互抢、无 fsync）在本轮关闭。

## v11.11.5 新增决策（2026-12-14，传输状态表述与 I/O 错误契约）

1. **进入传输不等于请求已写出。** 人读标签只陈述已核实事实：`in_flight` /
   `response_lost` 记“发送结果未知”，`not_sent` 记“未进入传输”，`responded`
   只在确实收到回复时使用；不据传输标记推断上游已收件，不把无响应写成“已发出”。
2. **CLI 文件系统错误统一退出码 7，输入解码错误仍为 2。** 非 UTF-8 材料、文件缺失/
   权限不足/读取失败、输出目录不可创建、journal 与记录写入失败均走 7；绑定登记、
   未决状态等既有专用码不变。转换在各调用点显式进行，不在 `main` 泛捕 `OSError`。
3. **持久化失败不产生成功证据、不触发自动重发。** 记录写不进去时返回 7，journal
   保持真实传输状态（`in_flight` / `response_lost`），既不改写成 `failed_before_send`，
   也不把请求标成 `completed`；未收敛状态继续阻止同键自动重发。
4. **已知残余风险（本轮只披露，未扩大修复范围）。** journal 损坏或不可读时被当作
   “无 journal”，顺序重试可能重发；固定 `.tmp` 文件名在并发同 key 写入时可能互抢；
   journal 写入无 fsync。后续如需收紧，须单独评估并授权。

## v11.11.4 新增决策（2026-12-14，V11.11.2 机制缺陷修复与 effort 取证）

1. **首次 PARTIAL 绑定以用户级登记区为唯一权威。** `--out` 只决定记录位置，不决定绑定唯一性；
   同一 `task_id` 在登记 scope 内只能成功绑定一次。查重、预留、发送、终态提交由不删除的
   `flock` 锁串行化，同任务并发后者退出 9。事件身份在首次登记时冻结，改 `finding_id` /
   `evidence` / `event_time` 即冲突（退出码 2）；只有 journal 证明未发送的失败可按原身份
   `--force --reason` 重试，成功终态后 `--force` 也不放行。未决尝试须先对账，不能接管。
   当前 `--out` 的旧成功记录仍作为兼容证据被发现；旧失败记录没有本次登记区的 journal，
   无法证明未发送，按未决失败关闭。
2. **状态转换按正式枚举整串校验。** 唯一合法转换是 `in_progress → PARTIAL`（`->` 等义）；
   拒绝未知状态、多段链、大小写变体、附加文本、零宽字符、Unicode 格式/双向控制字符与
   连字符伪装。校验不再依赖 substring 或宽松正则。
3. **咨询阶段语义分层。** `consult_attempted` 保持“已尝试发起”的原义；新增
   `transport_entered`、`response_received`、`consult_journal_status` 记录传输事实，并由
   `consult_state` 派生 `succeeded` / `responded` / `failed_before_send` / `send_unknown` /
   `unknown`。进入传输层不等于请求已写出（连接建立前失败也记 `transport_entered=true`），
   无响应统一记 `send_unknown`，不得表述为“已发送”。身份不符等已收到回复的拒绝记
   `responded`，不得当成功。
4. **退出码一致。** 参数/用法/事件校验失败统一 2，不再出现字符串 `SystemExit` 落成 1；
   绑定登记损坏或发送结果未定统一 9。
5. **effort 三值同源。** `configured_effort` → `resolved_effort` → `serialized_effort` 均在
   记录中并列，异常在发送前拒绝；`echo_state` 单独记录上游回显。默认与兜底路径都显式 high，
   不以模型目录默认值或省略参数冒充“已证明 High”。
6. **按 FINAL REVIEW 反馈修正（MODIFIED）。** 评审指出“进入传输”不等于“请求已写出”；
   实测传输标记在调用传输函数前置位，连接建立前失败也会落成 `transport_entered=true`。
   据此把该分支从 `sent_no_result` 改为 `send_unknown`（发送状态不明、禁止盲目重试），
   并补充连接阶段失败、事件时间篡改、journal 崩溃窗口对账与 REVIEW/反馈路径的传输边界
   测试。同时把失败重试从“读登记布尔值”收紧为“重读 journal 且必须为 prepared/not_sent”，
   并把没有 journal 的旧失败记录改为未决失败关闭，避免崩溃窗口或旧记录被 `--force` 当成
   未发送而重复付费。评审的其余五项为材料证据缺口，不是代码缺陷；已在补充材料中提供实现
   原文与原始测试输出。

## v11.11.2 新增决策（2026-12-13，首次工程 PARTIAL 来源与事件绑定）

1. **REVIEW / 产品验收的 PARTIAL 是范围状态，不是工程状态。** 评审材料不全、评审过程受阻或
   要求补充材料，不自动把正式工程任务置为 `PARTIAL`，也不单独触发 CONSULT。但其中指出的
   真实工程缺口（含「缺失证据本身就是当前任务验收条件」）一经 ZCode 核实确认，就属于工程
   `PARTIAL`，必须触发一次首次工程 PARTIAL CONSULT。问题来源不决定是否触发。
2. **事件与真实调用显式绑定。** 新增 `--partial-event`：校验 `task_id`、`event_time`（必须带
   时区）、`trigger_source`（zcode/review/test/consult/user/other）、`finding_id`、
   `evidence`、`status_transition`（`<原状态> → PARTIAL`），并把事件与本次真实调用的
   `request_key`、`actual_model`、`fallback_used`、`consult_result` 写入同一份记录；失败记录
   同样保留。带事件时不复用历史缓存，禁止把事件之前或无关的调用倒算成首次 PARTIAL 的咨询。
3. **同一任务只强制一次。** 已进入 `PARTIAL` 后出现新缺口不重复触发首次强制调用；新问题是
   否另行 CONSULT 按既有按需规则判断。历史记录与 REVIEW 原文不改写。

## v11.11.1 新增决策（2026-12-13，反馈轮输出性能优化）

1. **反馈轮只报决策增量，不重新展开父记录。** 真实 T3 对照显示 11.11.0 输出比 11.10.0 多
   38.7%，增量集中在 `next_actions`（+362）、`solution`（+230）、`challenges`（+166）字符，
   占全部字段增量 73.4%；同一 P1 方案在 `recommendation` / `solution` / `next_actions` 重复，
   已通过的 P0 又在 `challenges` 与 `root_cause` 重新论证。改为：`challenges` 只列被新证据
   推翻、实质修订或置信度显著变化的判断（带依据），仍成立的合并一句；`root_cause` 只写仍
   开放问题；`solution` 只给现在要执行的单元，`next_actions` 只写尚未执行的动作；只对仍开放
   的判断写 falsifier。依据：本轮真实 CONSULT（`gpt-6.3-astra`，身份有效、无兜底）的独立
   判断与字段统计。

2. **schema、请求身份与安全机制不变。** 字段名、`copilot-sol-consult/v2`、父摘要限额、反馈
   摘要进入 `request_key` 与 journal、身份/fallback/usage 核验、候选绑定与三态裁定都不改；
   本次只改 `feedback_block` 的修订指令及其文档，向后兼容历史记录。压缩过程中曾漏掉「父记录
   中尚未执行的 P0 边界验证」动作，实测确认后补入「未执行动作（含仍开放的验收与边界验证）
   仍要列入 `next_actions`」；这是保留执行链完整性，不是重新展开父记录。

3. **延迟与质量必须分开证明。** 延迟不做分阶段伪造：非流式单请求只记录完整往返；本地
   import/build 约 60 ms，相对 43–55 s 可忽略。质量用冻结的语义验收表判定，不按关键词出现
   次数评分；输出下降但延迟方向混杂时只宣布减少生成量，不宣布提速。没有达到门槛就停止，
   不为数字牺牲认知质量。

## v11.11.0 新增决策（2026-12-13，GPT 驱动型认知架构重构）

1. **Copilot 的架构中心是认知闭环，不是调用流程。** 采取无状态增量路线：一次 CONSULT 仍是
   独立请求，但可携带父记录摘要与 ZCode 的真实执行结果（`--prior-consult` / `--feedback`），
   让判断可被证伪并修订。不建会话、不存第二套状态机、不新增任务对象；父记录只取身份有效、
   未兜底且有原始摘要的最小字段。依据：本轮真实 CONSULT 指出当前最大缺口是「第一次写出结论
   之后，没有执行结果驱动的修订」。

2. **安全与可审计的确定性能力全部保留。** 身份回显、fallback 标记、journal 先于解析、候选
   绑定与漂移门禁、请求指纹、原文与 SHA-256 落盘、授权与传输边界、verify 重放都不改；模型
   不能决定授权或绕过安全检查。

3. **请求身份必须端到端一致。** 修复显式 `--problem-type` 未进入提示词、CLI 与传输层问题
   解析分叉导致 `request_key` 不一致、`owner=executor` 条件采信模型文本三处缺陷；执行者声明
   `met` 必须带调用方依据，否则降为 `unverified`，模型原文只留 `model_evidence`。

4. **SKILL.md 只保留调度层。** 定位、触发、反馈方法、证据与授权底线、最短命令入口留在
   SKILL；协议细节与判定表留在 `references/`，同一规则只保留一处权威定义，减少规则重复与
   上下文占用。

5. **父摘要必须限额，版本适用性显式标注。** 真实反馈轮显示父摘要 7,921 字符 > 执行反馈
   1,755 字符，会把上一轮完整长篇建议重新灌回上下文并强化锚定。按字段/单项/总量三级限额
   （900 / 240 / 4,000 字符），截断与跳过写入记录计量，提示词显式标注完整父记录可按
   `request_key` 本地追溯、父版本可能早于当前候选且不得直接复用其结论。依据：本轮第二次
   真实 CONSULT 的主动发现 1（跨版本适用性）与 2（父摘要重新膨胀）。

## v11.10.0 新增决策（2026-12-13，高级问题解决能力与评审循环治理）

1. **Copilot 的核心职责从「发现问题的评审者」修正为「高级问题解决顾问」。** CONSULT 回复新增
   向后兼容的可选字段 `solution`（按 P0/P1/P2 排序的可执行方案单元：动作｜机制或目标｜边界与
   不做什么｜验收信号｜失败时怎么办）与 `discoveries`（材料范围内、未问但影响目标的最多 3 条
   主动发现）。两者都是可选，缺失不影响解析与历史重放。依据：13 轮原始评审记录显示 Astra 的
   建议以问题清单为主，`next_actions` 未承载机制与验收信号。

2. **finding 按性质分类，只有工程缺陷与证据缺口能阻止 PASS。** `kind ∈ {defect, evidence_gap,
   process, improvement, limitation}`；`process` / `improvement` / `limitation` 为
   blocking/major 时不再降级 PASS，只进 `recommendations`。缺省 `kind` 按 `defect` 处理以保持
   历史兼容。依据：13 轮中大量阻塞来自评审流程自身（「本轮未核销身份」「材料未附某证明」），
   不属于被审候选的工程缺陷，却每轮强制 PARTIAL。

3. **条件归属（`owner` / `check`）让工具核销无法由零工具评审判定的条件。** `owner=tool` 用于
   `review_identity` 与 `candidate_binding`：由工具按身份有效性与候选回显/漂移核销，模型自报
   存 `model_status` 不参与裁定；`owner=executor` 以调用方状态与依据为准，声明 `met` 必须带
   依据。缺省 `owner=model` 保持历史行为。依据：终轮「全部条件 met 但被自指 major 发现阻塞」
   的根因是条件清单包含评审自身身份与本轮材料完整性，模型永远无法在自身调用内证明。

4. **引入问题生命周期 `history`，已解决问题不得无新证据重提。** `resolved` / `open` /
   `unverifiable` / `reopened`；`reopened` 必须在 `basis` 写本轮新证据，否则整条回复拒绝消费
   （`cognition_history_invalid`）。CONSULT 与 REVIEW 都不再要求为追求 PASS 重复整轮评审；
   同一候选同一问题只在材料实质变化时重问。依据：13 轮中已修复项被再次列为 finding 的比例
   显著，重复项本身延长了循环。

5. **REVIEW 职责收窄，保持可选。** REVIEW 只对候选的工程缺陷与证据缺口负责；`pass` 允许零
   finding；`partial` 必须有可执行 `must_fix`；`blocked` 必须有 `kind=defect|evidence_gap` 的
   blocking 发现。评审流程、文档完备性与建议优化不再构成阻塞。依据：V11.1.0 §5 与任务
   PRODUCT RULES「不做主工作、不做门禁、不为 PASS 循环」。

6. **不改接口与路由。** Provider、`gpt-6.3-astra` 主模型、`gpt-6.2-sol` 单次兜底、Schema 名
   （`copilot-sol-consult/v2` / `copilot-sol-final-review/v2`）、脚本名、CLI 参数、环境变量与目录
   名全部不变；新增字段均为可选，旧记录按原规则重放。依据：任务 BOUNDARIES 与既有兼容契约。

## v11.9.1 新增决策（2026-12-13，触发语义与 REVIEW 去门禁）

1. **首次真实工程 PARTIAL 以「ZCode 首次确认当前任务存在实际未满足的工程完成条件或实质缺口」
   为准。** 单纯进度汇报、尚未运行的计划内验证、尚未得出结论、任务阶段、REVIEW/产品验收的
   PARTIAL 都不构成触发；既往咨询结论不能替代本次强制 CONSULT。依据：V11.1.0 §1/§6 与任务
   PRODUCT RULES 明确禁止用历史结论绕过。

2. **语义重复与机器请求指纹分离。** `request_key` 只决定请求身份与缓存匹配，不证明语义上
   确有新问题；排版、段序、字段名与非实质措辞变化不算新证据。首次 PARTIAL 强制 CONSULT
   只豁免普通语义去重与有效缓存复用，不豁免 journal、模型身份、材料完整性与外发授权检查。
   依据：V11.1.0 §5 与 `references/runtime.md` §7.1。

3. **FINAL REVIEW 去除隐式门禁。** 用户明确要求（含 ChatGPT 转达的用户决定）必须执行；
   其余由 ZCode 按实际风险与审查价值判断。风险线索只用于评估，达到重大程度也不自动构成强制。
   候选变化、缺陷修复或旧证据失效不自动要求重新评审；是否复审按任务是否仍需要裁定判断。
   依据：V11.1.0 §5 与任务 PRODUCT RULES「风险线索不自动构成强制 REVIEW」。

4. **调用成本授权与对外传输授权分离。** 模型调用属任务运行成本，不等于允许把任意内容发给
   上游；只提交任务必需且不超出任务数据边界的材料，超出边界须另行取得用户授权；限制外发或
   零写入时不发起调用，改为本地分析。依据：V11.1.0 §3「模型调用」。

5. **修正文档漂移，不改脚本契约。** `v113` 明确为历史 V11.3.0 合同；自定义 `C1..Cn` 按任务书
   解析；`preflight` 缺省 `--criteria` 只做无条件自检，正式 `review` 必须有条件清单；journal
   文件名取 `request_key` 前 32 位；当前状态词只保留三态，旧词仅按历史读取。Provider、模型
   路由、Schema、`sol_call.py` / `copilot_sol.py`、环境变量与目录名不变。依据：现场代码与
   测试为准，任务 BOUNDARIES 明确禁止接口重命名与无关升级。

## v11.9.0 新增决策（2026-12-13，Astra 现场高级技术顾问与独立评审能力统一）

1. **Copilot 的定位收敛为「GPT-6.3 Astra 驱动的现场高级技术顾问与独立评审者」。** 三项能力：
   CONSULT、CHALLENGE、REVIEW。依据：ChatGPT 自定义指令 V6.0 / ZCode 全局规范 V11.0.0；
   旧文中「SOL 认知顾问」「SOL 裁定者」的独立角色定位与 V6.0 冲突。

2. **SOL 不再是独立协作角色。** 界面与角色表述统一为 Copilot；`gpt-6.2-sol` 只保留为可明确
   归因故障时的内部单次兜底。历史 `SOL_IDENTITY`、`copilot-sol-*` schema、`sol_call.py` /
   `copilot_sol.py`、`COPILOT_SOL_*` 与 `.copilot-sol/` 是保留的底层兼容接口，不改名、不迁移，
   历史记录与旧 Schema 按原文可读、可复验。

3. **CHALLENGE 是 CONSULT 的工作方式，不是新能力层。** 复用同一次调用与 `challenges` 字段，
   不新增调用类型、审批阶段、门禁或自动 REVIEW。依据：V6.0 把技术挑战定义为咨询中的一种
   工作方式；新增独立阶段会重新引入用户明确要求移除的治理负担。

4. **协作接口基线升级为 ChatGPT V6.0 / ZCode V11.0.0。** TASK 四项（GOAL / PRODUCT RULES /
   BOUNDARIES / ACCEPTANCE）、工作回报与 PRODUCT ACCEPTANCE 七项改为按需/参考结构，不再是
   强制模板；历史 V5.3/V5.4 的六段 TASK、九项 REPORT、七项 PRODUCT ACCEPTANCE 按原名继续
   可读。CONSULT_REQUEST 六段与 REVIEW_REQUEST 五段作为保留的兼容材料结构继续使用。

5. **触发与三态逻辑不变。** CONSULT 与 REVIEW 独立判断、都不是默认门禁；首次进入 PARTIAL
   按 V11.0.0 强制 CONSULT 一次且不受普通去重拦截；模型主/兜底、身份核验、推理强度、
   候选绑定、裁定硬化、Schema 与命令接口逐字保留。依据：本次只做角色与接口对齐，
   明确不授权模型配置变更与无关功能升级。

## v11.8.0 新增决策（2026-12-12，主认知模型切换）

1. **正式主模型统一为 `gpt-6.3-astra`。** `DEFAULT_MODEL`、CONSULT、首次 PARTIAL 强制
   CONSULT 与 FINAL REVIEW 全部走该模型；`gpt-6.2-sol` 不再作为正式模型。依据：用户明确
   要求全部正式认知调用统一使用 GPT-6.3 Astra，且真实上游调用已验证可用。

2. **`gpt-6.2-sol` 只保留为唯一单次故障兜底。** 仅当已发起的主模型调用发生可明确归因的
   模型级/传输级故障时接管一次，结果必须标记 `fallback_used=true`，永不构成有效裁定；不新增
   第三模型、Provider 或路由层。

3. **模型身份字段中性化。** 新记录与报告写 `model_identity` / `MODEL_IDENTITY`；历史
   `sol_identity` / `SOL_IDENTITY` 按旧名继续读取，不因字段更名被判无效。

4. **历史主模型按记录版本判定。** `copilot_version >= 11.8.0` 的记录以 `gpt-6.3-astra` 为
   主模型，更早记录以 `gpt-6.2-sol` 为主模型，版本缺失时两种已登记主模型都接受。该兼容只
   影响读取与复验，不放宽身份、fallback、候选绑定或有效裁定检查。

5. **推理与触发策略不变。** Provider `codex`、Responses API、`reasoning.effort=high`、
   `mode=standard`、零工具单轮、CLI 子命令与 `COPILOT_SOL_*` 环境变量保持；V11.7.0 按需
   触发与首次 PARTIAL 强制 CONSULT 规则逐字保留。

## v11.7.0 新增决策（2026-12-12，按需触发机制优化）

1. **触发判据统一为「是否存在实质性认知缺口，以及独立咨询是否可能改变当前决策或行动」。**
   不再按任务类型、代码规模、复杂度或工程关键词推导是否调用 SOL。依据：任务要求的核心决策是
   从「工程任务驱动触发」转为「实质性认知价值驱动」，任何评分或关键词路由都会把「复杂但路径
   明确」的任务误判为需要咨询。

2. **首次进入 PARTIAL 的强制 CONSULT 是唯一强制例外。** 按 ZCode 全局规范 V10.8.0 执行一次，
   不受普通去重规则拦截；其余 PARTIAL 不构成新的触发理由。依据：全局规则明确保留该强制触发，
   本次按需优化不得删除或弱化。

3. **CONSULT 与 FINAL REVIEW 独立判断，不建立默认自动升级关系。** 任务完成、规模较大、进入
   PARTIAL、CONSULT 完成、争取 SOL PASS 或补全治理流程都不构成 REVIEW 发起理由。依据：REVIEW
   是可选独立审查，不是工程审批或交付门禁。

4. **触发描述按 ZCode 技能清单的真实可见窗口设计。** 清单只展示 `description - when_to_use`
   合并后的前 250 字符（UTF-16）；正负触发规则必须前置到该窗口内，不能只写在正文或
   `when_to_use` 尾部。依据：v11.6.0 description 的前 250 字符只有能力清单，负向排除全部落在
   窗口外，是本次误触发的主要根因。

5. **不新增代码层触发器。** 仓库内不存在自动触发代码：兼容 Hook 入口 `copilot_stop_guard.py`
   恒 `exit 0`，`hooks.events` 为空，`copilot_sol.py` 只在显式子命令下调用模型。本次不新增
   Hook、路由、评分或后台监听，触发链保持「Skill 元数据 + 全局/项目规则 + ZCode 判断」。
   依据：C7 最小架构与用户授权边界。

## v11.6.0 新增决策（2026-12-12，协作能力与 SOL 高推理配置）

1. **接口基线升级到 ChatGPT V5.4 与 ZCode V10.8.0，字段集与 Schema 不变。** 两个回复 Schema
   （`copilot-sol-consult/v2` / `copilot-sol-final-review/v2`）保持不动，历史记录逐字保留并按原
   Schema 重放。依据：V5.4/V10.8.0 的差异在职责边界与推理强度纪律，而不是接口字段。

2. **PARTIAL 强制 CONSULT 的责任归 ZCode。** ZCode 检测「首次进入 PARTIAL」并主动发起 CONSULT；
   Copilot 对有效请求不增加自己的风险门槛或人工审批，也不监控宿主、不注册 Hook、不在后台巡检。
   Dot 的任务治理留在仓库外，Copilot 不重新承担、也不新增任务状态机。

3. **`reasoning.effort="high"` 在两条正式路径上显式携带，并双层校验。** CONSULT 与 FINAL REVIEW
   的构造出的请求体在交给传输层前都必须含显式 `effort=high`；`build_payload` 层与传输前各校验
   一次（`assert_reasoning_pinned`），适配层不得丢失或静默降级。`mode="standard"` 为固定期望值。
   不发送未知 `mode` 到上游请求体（避免 400），只在回显侧核对。依据：C3 要求覆盖构造、适配、
   出站三层，不能只靠文档或模型默认值。

4. **推理强度证据分层：请求参数已验证 ≠ 上游实际算力已独立验证。** 记录新增
   `reasoning_evidence`：`level="request"` 表示出站 body 显式 high 并由 `request_sha256` 绑定；
   `level="request+echo"` 表示上游还回显 effort/mode 且一致。回显只证明服务端接受该参数，
   reasoning tokens 也不单独证明档位，故 `actual_effort_independently_verified` 恒为 `False`；
   自报 `True` 判 `reasoning-independent-claim-invalid`。依据：C4 要求区分身份/强度核验并如实
   标注证据上限。

5. **回显缺失不再拒绝消费，改为降层记录。** 旧行为（无回显即 `reasoning-echo-missing` 失败）
   会使无法回显的合法调用丢失结果；新行为消费结果并记录 `level="request"`，回显存在但不符仍
   拒绝（`_effort_mismatch` / `_mode_mismatch`）。旧记录仍按原语义重放。依据：C4「请求参数已
   验证」必须能独立成立。

6. **CONSULT 质量纪律**：`assessment`/`root_cause` 声明「无法判断/证据不足」而 `evidence_gaps`
   为空时，只记诊断提示 `quality_hints=["evidence-gaps-absent"]`，**不拒收**。两次真实 CONSULT
   都指出自由文本关键词无法可靠区分否定、带结论的局部保留与真正的未回答，硬拒会误杀；缺口是否
   列全由 ZCode 消费时核对（建议补表驱动回归覆盖「同一句用于判断根因 / 建议下一步」）。
   契约文本要求篇幅与问题规模匹配、结论先行、不复述材料。去重键不纳入推理配置——effort 与
   mode 是硬不变量，改变它们本就应被拒绝发送；命中复用仍须通过 `record_problem`（异常档位/
   自报独立验证的记录不复用，有回归测试）。依据：C5/C7 与两轮真实 CONSULT 建议。

## v11.5.1 新增决策（2026-12-11，三方协作接口 V5.3 / ZCode V10.5.0）

1. **接口基线升级到 ChatGPT V5.3 与 ZCode V10.5.0，字段集不变。** TASK 六段、REPORT 九项、
   CONSULT_REQUEST 六段 / CONSULT_RESPONSE 九项、REVIEW_REQUEST 五段 / REVIEW_RESPONSE 九项
   与 V5.3 逐项一致；`copilot-sol-consult/v2` 与 `copilot-sol-final-review/v2` 两个 Schema
   保持不动，历史 v1/v2 记录逐字保留并按原 schema 重放。不新增全局 Schema、message_id 或
   第二套状态机。依据：V5.3 的接口字段与 V5.0 相同，差异在职责表述与产品验收结构。

2. **PRODUCT ACCEPTANCE 七项明确由 ChatGPT 负责。** 结构为 `STATUS` / `TASK` / `CANDIDATE` /
   `ACCEPTANCE_RESULTS` / `EVIDENCE_ASSESSMENT` / `REMAINING` / `DECISION`，结果仍只有
   `PASS` / `PARTIAL` / `BLOCKED`。Copilot 不实现产品验收、不冒充当验收方，只提供 CONSULT
   建议与按需 FINAL REVIEW。依据：ZCode V10.5.0 §6 与 ChatGPT V5.3 的三方分工。

3. **ZCode 角色表述统一为「唯一工程执行者与技术决策主体」**，明确自主整体规划、连续执行、
   修复与一次性交付；ChatGPT 负责研究与目标/条件定义、方案与风险判断、传达用户已授予的授权；
   用户保留产品方向、重大取舍、全部操作授权与最终业务接受。Copilot 仍只有 CONSULT 与按需
   FINAL REVIEW 两项能力。

4. **最小充分与风险驱动落到 Copilot 行为。** 评审范围按实际风险选择，不为形式完整扩大范围、
   不要求重跑仍有效的测试或另做材料包；`MUST_FIX` 与 `RECOMMENDATIONS` 严格区分，非阻塞建议
   不得阻止 PASS；`NOT_VERIFIED` 不得写成已通过；CONSULT 不制造没有实际价值的挑战、风险或
   备选；咨询建议不改变原始目标、业务规则与授权。

5. **`next_actions` 与 ChatGPT `NEXT_ACTIONS` 保持语义一致。** 均为可执行、可验证的下一步；
   需要用户授权或决策的事项仍写入 `user_decision`。`SOL_IDENTITY` 继续由工具按真实上游回显
   生成，模型自述不作身份证据。

6. **不再宣称全局 Copilot Hook 已注册。** 用户级 `~/.zcode/cli/config.json` 的 `hooks.events`
   已为空，当前没有 `Stop` / `SessionStart` / `UserPromptSubmit` 注册；Copilot 不新增 Hook、
   不恢复自动治理、不修改该配置。`copilot_stop_guard.py` 只作为旧版配置可能指向的兼容空操作
   入口保留。依据：2026-12-11 只读核实的实际配置与 ChatGPT V5.3 / ZCode V10.5.0 的职责边界。

## v11.5.0 新增决策（2026-12-11，三方协作接口 V5.0）

1. **CONSULT 回复契约升级为 `copilot-sol-consult/v2`（V5.0 九项）。** 字段为 `assessment` /
   `root_cause` / `challenges` / `options` / `recommendation` / `risks` / `evidence_gaps` /
   `next_actions` / `user_decision`。默认 `general` 只强制 `assessment` + `next_actions`；
   显式类型（`root_cause` / `option_choice` / `architecture` / `security` / `simple`）在同一
   九项里追加各自必填子集，`option_choice` 是唯一以比较为前提的类型，`options` 一旦给出至少
   两项。依据：ChatGPT 自定义指令 V5.0 的 CONSULT_RESPONSE 定义，以及 ZCode 全局规范
   V10.4.0 §5 对「问题本质/根因/备选/风险/下一步/用户决定」的要求。

2. **REVIEW 回复契约升级为 `copilot-sol-final-review/v2`（V5.0 九项）。** 字段为 `status` /
   `review_scope` / `candidate` / `findings` / `must_fix` / `recommendations` /
   `not_verified` / `residual_risks` / `SOL_IDENTITY`。`must_fix`（必须修复）与
   `recommendations`（不阻塞建议）分开：`partial`（含由 `pass` 降级）必须有 `must_fix`，
   `recommendations` 与 `minor`/`info` 不得单独阻止 `PASS`；`not_verified` 不得写成已通过。
   记录保留旧键别名（`must_fix`=`next_actions`、`not_verified`=`unverified`、
   `review_scope`=`scope`），裁定硬化逻辑不变。依据：V5.0 的 REVIEW_RESPONSE，以及
   V10.4.0 §5 对 MUST_FIX / RECOMMENDATIONS 分层的硬约束。

3. **`SOL_IDENTITY` 由工具侧记录，不由模型自述。** 它由记录里的 `requested_model` /
   `actual_model` / `fallback_used` / `reply_sha256` 四项组成；模型在 JSON 里自报的身份不构成
   证据。有效主模型裁定仍要求 `requested_model == actual_model` 且 `fallback_used == false`，
   SOL 调用机制、模型注册表与兜底策略一行未改。

4. **材料直接复用 ZCode 工作回报。** CONSULT_REQUEST 六段（TASK / QUESTION / CONTEXT /
   CURRENT_HYPOTHESIS / CONSTRAINTS / EXPECTED_OUTPUT）与 REVIEW_REQUEST 五段（CANDIDATE /
   REVIEW_SCOPE / ACCEPTANCE / EVIDENCE / FOCUS）都不要求另做材料包：REPORT 九项与已有证据
   直接搬入。材料小节标题同时接受 V5.0 命名与既有中文命名（`REVIEW_SCOPE` 等别名）。

5. **任务书自定义条件不再套历史合同。** V5.0 ACCEPTANCE 的 `C1..Cn` 按任务书解析，不触发
   `criteria_contract_mismatch`；只有显式 `--criteria original` / `--criteria v113` 才逐字
   校验 C1–C10 / V113 正文。历史合同正文、编号与 `CONTRACT-SHA256` 一律不变。依据：保留编号
   规则原本只约束历史合同复验，V5.0 的 `C1..Cn` 是任务书自身编号，二者不同源。

6. **旧 schema 与历史记录逐字保留，`verify` 按回复实际 schema 重放。** v1 回复（含无
   `schema` 的历史原文）仍按当时字段集解析；重放比较的字段集由原文推断，不把 v1 原文当缺项。
   不迁移、不改写任何历史记录。

## v11.3.1 新增决策（2026-12-11）

1. **CONSULT 默认回到通用咨询。** 默认 `problem_type=general`，工具不再按关键词给问题
   分类，也不再由关键词推导「要不要比较」；只强制 `judgment`（结论）与 `next_steps`
   （下一步），复杂问题由模型按需补充根因、依据、风险与方案。显式 `--problem-type`
   （`root_cause` / `option_choice` / `architecture` / `security` / `simple`）仍按各自最小
   字段集校验；`option_choice` 是唯一以比较为前提的类型，其余类型不强制备选。依据：用户
   2026-12-11 任务书 P0——机械关键词分类与格式税会诱导编造内容，且与「简单问题直接给结论」
   冲突。v11.3.0 的机械分类实现退役，其记录按 `copilot_version` 重放。

2. **历史 CONSULT 记录按版本重放，不迁移、不改写。** v11.2.1 记录仍按严格九项契约；
   v11.3.0 记录按当时的类型化契约（含关键词比较判定）；11.3.1 起按通用契约。比较意图只在
   历史重放中保留，不再影响新调用；`problem_type` 只在显式非 `general` 时进入
   `request_inputs`，旧八项指纹逐字节可复算。依据：任务书「历史 CONSULT 记录保持兼容」。

3. **调用日志（journal）作为调用可靠性的事实源。** 每次 `consult` / `review` 在
   `<out>/journal/` 写一份日志：发送前登记请求指纹、`request_inputs`、材料/候选摘要与模型；
   发送时转 `in_flight`；**原文先落盘再解析**；记录写盘后才转 `completed`。解析失败转
   `invalid` 但保留原文；发出后无原文转 `response_lost`；无法判定转 `indeterminate`。
   同一 `request_key` 上次未收敛（或 `completed` 但记录文件缺失）时拒绝自动重发（退出码 9），
   `--force --reason` 才重试并把旧日志按时间戳留档。日志原子写入，不含 API Key / Authorization
   等凭据。依据：任务书 P1 的真实事故——上游 HTTP 200 且产生用量后客户端未落原文又重发同一
   请求；「HTTP 200 / 有 usage / 已发送」都不等于有效结论。

4. **FINAL REVIEW 直接使用正常工作回报。** 不要求另做大型材料包、不为评审重跑已完成的测试
   或重新采集已有证据；材料只需「评审范围 / 关键证据 / 未验证事项 / 剩余风险」四节有实质
   内容，候选身份由 `--candidate` 机器绑定。CONTINUE 后集中修复、重新提交一次候选，不逐条
   重跑完整 REVIEW。证据分层与候选绑定不因此放宽。依据：任务书 P2。

5. **版本 11.3.1。** 本次修正 v11.3.0 引入的机械分类与格式税，并补调用可靠性；不改变
   C1–C10、V113 合同正文，不改变 Provider、模型路由、兜底策略与分发范围（仍 13 个文件），
   不做 V11.4.0 大版本升级。依据：任务书版本口径「代码行为变化才做最小必要调整」。

## v11.3.0 新增决策（2026-12-11）

1. **FINAL REVIEW 不再是普通任务的强制完成条件。** 改为按需发起的可选独立审查：用户或
   ChatGPT 明确要求，或核心架构重构、安全/隐私/权限重大变化、重要数据迁移/删除、
   支付/广告链路重大变更、重大稳定性兼容性风险、ZCode 与 ChatGPT 关键技术分歧、独立审查
   能显著降低重大决策风险时可以考虑。即使高风险任务也不自动产生审批门禁；需要强制独立
   审查时由用户或 ChatGPT 在任务中明确要求。依据：用户 2026-12-11 任务书
   「取消强制 FINAL REVIEW」与「普通任务默认不调用」两节。

2. **CONSULT 与 FINAL REVIEW 解耦。** 任务过程中发起过 CONSULT 不意味着最终必须 REVIEW；
   不要求为证明咨询有效而重复评审。ZCode 自行核实建议并验证实施结果，只有出现新的重大
   风险或明确独立审查需求时才考虑 REVIEW。依据：任务书第三节第 3 条。

3. **三种完成状态分层。** ZCode 工程完成（`IMPLEMENTATION COMPLETE` / `TEST PASS` /
   `PARTIAL` / `BLOCKED`）、SOL 独立评审（仅真实 REVIEW 时 `PASS` / `CONTINUE` / `BLOCKED`）、
   ChatGPT 产品验收（`ACCEPT` / `CONTINUE` / `BLOCKED`）互不冒充。普通任务不要求先取得
   SOL PASS；产品验收通过也不代表 RELEASE/PUSH/MERGE/DEPLOY 授权。依据：任务书第六节。

4. **C1–C10 保留为历史验收合同，不充当当前调用策略。** `references/conditions.md` 的合同
   正文、编号、顺序与 `CONTRACT-SHA256` 逐字不变（历史评审记录依赖它们），只在文件顶部
   明确「宣告 PASS/BLOCKED 前必须 FINAL REVIEW」属于 v11 任务当时的验收要求，自 v11.3.0 起当前策略以
   `SKILL.md` §4 与 `references/final-review.md` 为准。依据：项目规则「C1–C10 编号/顺序/
   正文不可改写」与任务书「保持 v11.2.1 历史版本和原有 Commit 不变、不覆盖历史评审记录」。

5. **能力不因取消门禁而削弱。** 真实 CONSULT、真实 FINAL REVIEW、主模型身份核验、
   fallback 检测、原始回复保全、候选身份绑定、证据真实性校验、PASS/CONTINUE/BLOCKED
   裁定硬化、请求复用与重复调用保护全部保留；只改变调用策略。依据：任务书第七节 C。

6. **CONSULT 输出契约按问题类型动态化。** 固定六项 + ≥2 备选改为按问题类型取最小必要集合
   （`root_cause` / `option_choice` / `architecture` / `security` / `simple`），类型由
   `--question` / `--context` 的确定性关键词自动分类（`--problem-type` 可显式指定），
   `normalize_consult` 机械校验本类型必填字段，缺少即 `cognition_consult_incomplete`；
   只有 `option_choice` / `architecture` 才要求多个备选与推荐顺序，且明确禁止为满足格式
   编造方案、根因、风险或依据。历史记录（无 `problem_type`）按 `legacy` 严格六项契约重放，
   指纹字段 `problem_type` 只在显式指定时进入 `request_inputs`，保证旧记录仍能复算
   `request_key`。依据：任务书 §2.3 与 V113-03。（**已被 v11.3.1 取代**：默认通用模式，
   关键词分类退役，见上节第 1–2 条；本节保留为当时决策记录。）

7. **V11.3.0 使用独立编号的版本化验收合同。** 新增 `V113-01`–`V113-06`（机器来源
   `V113_CONDITIONS`，`V113-CONTRACT-SHA256` 独立），与 C1–C10 分别管理：`--criteria original`
   保留历史兼容语义，`--criteria v113` 用于本版本任务；两份合同不得混用（`contract-mixed-contracts`），
   任一保留编号都要求整套按原顺序逐字使用。依据：任务书 §2.4 与 V113-04。

8. **版本 11.3.0。** 本次是协作架构对齐与能力细化（按需 REVIEW、CONSULT 契约动态化、
   版本化合同），不构成 Copilot 主能力模型重构，按次版本递增；未改 Provider、模型路由、
   兜底策略、原始合同正文或分发范围（仍 13 个文件），未修改用户级全局 `AGENTS.md`。

## v11.2.0 新增决策（2026-12-11）

1. **同步入口不保留任何写清单外文件的能力。** `sync_runtime.py` 的字节码预编译已整体移除：
   删除 `--precompile`、`precompile_bytecode` 与 `compileall` 依赖，`--apply` 只写 13 个受管
   文件。依据：C9 原文「只动 Copilot 受管文件」，以及 SOL CONSULT 指出的「显式开关只说明
   风险可选，不说明正式路径已避开风险」。代价是运行时命令每次可能多一次编译（`-B` 不写
   `.pyc`）；正确性与 C9 边界优先。

2. **重复评审只提示，不设门禁。** `review-duplicate` 只扫描当前 `--out` 内候选与条件合同
   均匹配、完整性与裁决有效性检查均通过的记录，命中时打印提示并优先复用；不退出 2、不
   改变发送资格。依据：C7 禁止替代治理，SOL CONSULT 指出拒发会让本地历史记录事实上控制
   新请求。流程规则仍要求：同一候选同一合同不重复完整评审，实质变化才用 `--force --reason`
   做定向复核，且不覆盖旧记录。

3. **主动 CONSULT 的边界。** ZCode 在根因不明、连续失败、重大技术分歧、实质风险或强制条件
   缺口时可直接加载并发起 CONSULT，不需要用户逐次批准、不等待、不把建议当审批；采纳、
   继续、测试与修复的决定权仍在 ZCode。主动 CONSULT 不扩大授权、不发送无关敏感材料，
   CONSULT 输出不替代用户授权。依据：C1/C3/C7 与 SOL CONSULT。

4. **历史保留以「可直接访问的副本 + 独立快照对账」为准。** 6 份退役 Dot 协议文档归档到
   `docs/archive/retired-dot/`（含索引与 SHA-256），逐字节等于 `HEAD c49b2377`，不参与分发；
   不采用「Git 可取回即算保留」。`.copilot-tasks/` 用 v10.3 生成的独立只读索引
   （`updated_at=2026-12-10T18:38:58+08:00`）作迁移前快照：115 个索引内任务目录全部存在、
   `state.json` 字节大小 115/115 相符；一级目录共 121 个，其余 6 个为两个 Dot 基础设施目录
   与 4 个快照后新建任务目录（无 `state.json`），计数口径以逐项枚举为准；mtime 只作补充
   信号，**不作为保留证据**。`backups/` 用自带 `SHA256SUMS.before` 自校验；HEAD 文档点名的
   14 个具体历史路径全部存在。`.audit/`、`reports/` 没有独立迁移前内容清单，只证明迁移窗口
   未改写与点名路径存在，内容完整性标 NOT VERIFIED，独立登记为 H2。
   依据：原始任务 C2「处理原则」第 4 条与 SOL CONSULT；**不作为 C2 的验收子项**（见第 9 条）。

5. **正常工作回报就是材料。** CONSULT/FINAL REVIEW 材料由现有工作回报、测试输出、候选身份
   与必要原始记录组成，不重建巨型证据包、不做逐轮全量历史重建；只在影响判断的缺口上补
   最小证据。依据：任务的四条效率规则与奥卡姆精简。

6. **BLOCKED 即时止损。** 解除条件明确依赖用户决定时，立即停止该事项的重复咨询、完整评审与
   材料生成，报告原因、证据、影响、解除条件与待决事项；不受影响的其他授权内工作继续。
   技术困难、测试失败、方案不成熟不是 BLOCKED。

7. **版本 11.2.0。** 行为与分发内容变更（同步入口、去重语义、Skill 定位、退役文档归档）按
   项目规则升次版本；未改 Provider、模型路由、兜底策略、条件正文或分发范围（仍 13 个文件）。

8. **无效裁定的显示以有效性为先。** 人读报告与 CLI 主结论先看 `ruling_valid`：无效时标题为
   「无有效裁定（原因）」，正文把 `verdict` 标注为「原始回复裁词（无效，不作为裁定）」；
   `verdict_original` 单独留痕，`reply_text`/`reply_sha256` 与原始摘要不变。CLI 次级输出
   同样受限：无效记录只打印 `original_summary（无效，不作为结论）`，且不打印正式
   `SOL PASS 仅为…` 提示；报告页脚改为「本记录无有效裁定…不产生任何操作授权」。依据：C4
   要求三态硬化不能被展示层抵消（第三轮 F4），以及第四轮 F5 指出的次级摘要措辞残留。

## v11.2.1 合同纠偏（2026-12-11）

9. **条件映射回归原始任务。** v11.1 把原始任务 C2 的「处理原则」第 4 条（历史文档/记录/证据
   不擅自删除）拼进 C2 正文，形成「历史文档与记录未被删除」，使一条行为约束变成了 C2 的
   验收子项；第八轮 FINAL REVIEW 据此把 C2 判为 unverified 并给出 blocking。原始任务 C2 的
   完成要求只有运行时解耦（「最终必须证明：正常 CONSULT 和 FINAL REVIEW 不需要任何 Dot
   状态」）。本轮恢复 C2 标题与正文，把迁移前历史全集缺口独立登记为 H2（NOT VERIFIED，
   不改写 H1），并在 `references/conditions.md` §2 明确 C10 的两层含义：**执行完成**（真实
   主模型 + 候选绑定 + 字段完整 + 原文封存 + `verify` 复算）与**任务终态门**（C1–C9 全 met
   且真实 PASS）不是同一件事，不得互相替代。依据：原始任务原文（本地原始件
   `original-v11-task-2026-12-10.md`，sha256 `94f2e1cf…`，仓外证据，不入库）与用户 2026-12-11
   任务书第三节授权；`CONTRACT-SHA256` 更新为
   `1c64ffacf812774805c949c6471776a6398793878cd052d808b08d5d9ef9edf7`。

10. **文档与代码合同同一份。** 新增漂移测试直接解析 `references/conditions.md` 的 `### Cn`
    小节，逐条与 `ORIGINAL_CONDITIONS` 比较，并核对 `CONTRACT-SHA256` 行可复算；C2 另加
    「不得再含历史/未删除字样」回归断言，防止同一漂移再次发生。依据：合同单一来源要求。

11. **版本 11.2.1（补丁）。** 合同正文修正 + 文档/测试；分发范围仍 13 个文件，未改 Provider、
    模型路由、兜底策略或运行时同步机制。

## v11.1.0 新增决策（2026-12-10）

1. **原始 C1–C10 是单一契约来源，编号/顺序/正文不可改写。** 机器来源为
   `scripts/sol_call.py` 的 `ORIGINAL_CONDITIONS`，文档镜像为 `references/conditions.md`，
   摘要 `CONTRACT-SHA256` 可由 `criteria --json` 复算；保留编号出现在自定义条件文件里时
   正文必须逐字一致，否则发送前退出 2。合同变更须用户明确授权并同步更新来源、文档、摘要与
   漂移测试；SOL 建议或自动化流程不得自行升级、放宽或重编号条件。依据：2026-12-10 任务
   C12，以及「不得把 C9 改写成历史事件」的纠正。

2. **H1 单独登记为历史事件，不占用也不改写 C9。** 首次 `--prune` 删除 4 个未受管文件的
   事实、恢复与残余风险记在 `references/conditions.md` §3；ZCode 不宣布其「已消除/已豁免」，
   是否影响终审由第二阶段真实 SOL 判断。依据：任务 C14 与用户对 C9 的纠正。

3. **评审一次给全，能力边界显式披露。** 评审提示词要求同一份材料一次给出全部 findings /
   next_actions / unverified；零工具单轮评审者不能执行命令、读仓库、重算哈希或复算 HTTP
   信封，材料声称不等于独立验证。发送前用离线的 `preflight` 自检候选、小节、条件与请求指纹。
   依据：任务 C11。

4. **重问必须说明变化点。** `--force` 必须带 `--reason`，缺理由发送前退出 2；理由写入记录
   `force_reason`。依据：任务 C13 的去重与效率要求。

5. **同步工具对未受管文件等价于只读。** `apply_tree` 写入前后对每个未受管文件做字节快照，
   任何变化即中止；`--prune` 仍要求旧清单逐文件 SHA-256 核验，本任务不使用 `--prune`。
   依据：任务 C15 与 H1 的机制教训。

6. **版本 11.1.0。** 新增 `preflight` / `criteria` 两个子命令、合同执行、同步不变量属于功能
   变更，按项目规则升次版本；未改 Provider、模型路由、兜底策略或分发边界。

## v11.0.0 当前基线（2026-12-10）

以下条目是当前执行依据；文件更早的条目只作为历史决策记录。

1. **Copilot 只保留两条能力：CONSULT 与 FINAL REVIEW。** 不重建任务台账、状态机、默认计划、
   Reviewer 固定角色、阶段门禁、自动提醒/钩子、浏览器桥、POST_PASS_REVIEW、双状态同步或交接。
   依据：用户 2026-12-10 任务合同 C1/C2/C7；顶层协作模型只有用户、ChatGPT、ZCode、Copilot+SOL。

2. **Dot 层整体退役，历史只读保留。** 33 个 `dot_*`/`bridge_*`/`governance`/`cognition_*`/
   `review_policy`/`task_index`/`context_engine`/`prompt_recall`/`native_*`/`agent_policy`/
   `host_records` 等脚本删除，`cognition_call.py` 改名迁移为 `sol_call.py`（1 个），对应旧测试
   一并删除；`docs/`、`references/history.md`、历史任务数据不改写、
   不迁移、不作为当前授权或状态依据。

3. **全局 Hook 配置不改，入口退化为空操作。** `~/.zcode/cli/config.json` 在本任务授权范围外，
   `scripts/copilot_stop_guard.py` 保留为只读 stdin、exit 0、无输出的兼容入口；不注入提示、
   不阻断会话。彻底移除需用户自行修改全局配置。

4. **模型身份以运行期回显为准，兜底不算有效裁定，正式调用只认指定主模型。** 默认
   `gpt-6.2-sol`；`gpt-6.2-astra` 仅作唯一单次兜底目标（可归因的模型级/传输级故障，最多
   两次请求，同 Provider、零工具、`effort=high`），不能显式选择；CONSULT 与 REVIEW 显式
   请求 Astra 都在发送前拒绝（`cognition_model_not_primary`，并进入 `binding_problems`）；
   `identity_valid` 与 `ruling_valid` 分开记录，`fallback_used=true` 的记录不得作为最终裁定。

5. **REVIEW 必须绑定候选、条件逐项对账、逐字回显。** 缺 `candidate_sha256` 或条件清单直接
   拒绝发送；发送前在候选的 `workspace` 上重采集一次，传入候选与现场不一致即拒绝（退出码 9），
   旧候选无法复用；**裁定返回后再次重采集并重跑完整 `index_worktree_mixed`，调用期间现场变化
   或出现摘要未覆盖的混合态即 `candidate-drift` / `candidate-index-mixed`，记录保留但
   `ruling_valid=false`、退出码 9**；回复必须与请求条件 1:1（漏项/重复/清单外/无依据都让
   `pass` 降级为 `continue`），并保存 `criteria_requested` 供事后重放；回显不一致即作废；
   `pass` 在条件为空/任一非 `met`/存在 `blocking`/`major` 时单向降级；`minor`/`info` 不阻止
   PASS；任何裁定都要有非空 `summary` 与 `scope`；CONTINUE（含降级而来）必须给
   `next_actions`，BLOCKED 必须有带 `summary`/`evidence`/`impact`/`release_conditions` 的
   `blocking` 发现并给 `next_actions`。

6. **失败不产生裁定，但保留原文。** 失败记录 `ok=false`、不含 `verdict`；已收到的原始回复、
   `reply_sha256`、`response_id` 与 `request_key` 一并保存，**每一次尝试**（含被兜底接管的失败
   尝试）都带自己的 `reply_sha256`/`reply_chars`/`model_resolved`；不得据失败或兜底结果声称
   PASS/BLOCKED；CONSULT 的兜底结果同样以退出码 9 返回并在报告中标明。

7. **复用只认完整请求指纹。** `request_key` = 模式 + 材料 + 候选 + 模型 + 图片 + `context` +
   `question` + 条件清单指纹；任何一项变化都必须重新提问，不能拿旧裁定顶替新问题。

8. **`verify` 同时核对记录与现场。** 按记录里的候选重新采集（Git 工作区、APK、显式证据文件），
   报告 `live:candidate-*` 差异；用 `criteria_requested` 重放记录原文核对 `verdict` 与每行
   `criteria` 是否确实由该原文推出、回显是否出现在原文里、条件行是否覆盖原请求，并按同一规则
   重算 `identity_valid`/`ruling_valid`，手工改记录会被判无效。

9. **视觉判断必须有真实像素。** 问题/背景同时含视觉对象与判断动作时，`consult` 无图即拒绝
   （`cognition_visual_images_required`，退出码 2）；`--image-auto` 只附加材料中真实存在的图片；
   显式降级必须 `--allow-text-visual --reason`，记录 `visual_review.satisfied=false`。同一份
   图片字节同时用于完整性校验与出站 `input_image`（逐块解码比对 SHA-256）。

10. **PASS 不产生操作授权。** COMMIT/PUSH/PR/MERGE/RELEASE/DEPLOY 仍需用户分别授权，
   SOL 裁定与历史授权都不得被扩展解释。

11. **终审材料有发送前硬准入。** REVIEW 材料必须含「评审范围 / 关键证据 / 未验证事项 /
   剩余风险」四个标题且有实质内容（「无」「不适用」允许；破折号、TODO、待补不放行；
   围栏代码块内的同名标题不算），缺失即 `cognition_materials_incomplete`（退出码 2）。
    依据：v11 终审 F1；没有范围与未验证声明的「通过」无法核对。

12. **请求指纹与记录校验只有一条路径。** 记录保存 `request_inputs`（模式、材料、候选、模型、
   图片、现场、问题、条件的八项摘要），`request_key` 必须能由它重算；`review`/复用/`verify`
   共用 `record_problem`，缺指纹、键不可重算、任一输入项不符都判无效。CONSULT 记录带原文时
   重放 `parse_consult_output` 并逐字段比对，结论不是由原文推出的记录不得复用。依据：F2。

13. **传输失败也保全原文并标注来源。** HTTP 响应体截断时按已收到字节保存，响应信封可读但
   结构不符时保存信封序列化，两者都带 `request_attempted`/`send_observed`，`reply_source` 区分
   `upstream_text`/`http_body`/`response_envelope`；CONSULT 同样要求 `identity_valid` 才以 0
   退出。依据：F3。

14. **候选指纹包含文件模式。** Git 候选的逐文件摘要纳入文件类型与权限位（`f:0755`、`l:`），
   `covers` 写明 `worktree-mode`；只改可执行位也算候选变化。依据：F4。

15. **CONSULT 必须有明确题目与路线优先级。** `--question` 或材料小节（本次问题 / 需要判断的
   事项 / 需要 SOL 判断的事项 / 判断事项 / 待判断问题）二选一，缺失即拒绝发送；输出
   `strategy` 与 `priority` 至少一项非空，推荐方向与优先级必须可执行。依据：F5。

## 已确认

1. **唯一源码是 `<repo>`。**
   运行时 `~/.zcode/skills/copilot` 是构建产物，只允许由
   `scripts-sync/sync_runtime.py` 单向下发；禁止双向维护，禁止把运行时当第二开发工作区。
   阶段九起旧 Reviewer 全局 Profile（`agents/reviewer.md` → `~/.zcode/agents/reviewer.md`）
   已退役；v6.6.1 起工作区唯一只读权限载体是 `.zcode/agents/independent-readonly.md`
   （通用只读，不定义 Reviewer 角色）。依据：迁移前运行时目录不是 Git 仓库，也没有
   独立源码；DesignWise 已验证同一模式。

2. **分发范围固定为** `SKILL.md`、`scripts/**/*.py`、`references/**/*.md`。
   `tests/`、`docs/`、`manifests/`、`scripts-sync/`、`README.md`、`AGENTS.md` 与工作区
   Profile 属于源码仓库的开发/项目管理内容，不进入运行时。

3. **每次同步只覆盖 Skill。** 阶段九起不再分发 Reviewer 全局 Profile；`--check` 只比较
   Skill 受管理文件，漂移返回 1。

4. **默认只检查、不写入。** `--apply` 才写入；`--prune` 必须与 `--apply` 同时显式使用，
   且**必须**用 `--prune-from OLD.sha256` 指定旧版本受管清单。删除范围只限「旧清单内有、
   按清单 SHA-256 核验一致」的退役文件；未受管、已修改、状态目录与凭据一律保留
   （v11 终审 F6 后收紧，取代早期「删除全部 extra」的行为）。

5. **写入必须原子且可验证。** 同目录临时文件 + `os.replace`，复制源文件权限；
   写后重新计算 SHA-256，缺失或不同不为 0 视为失败。

6. **拒绝符号链接与越界路径。** 源码和目标中的符号链接、目标相对路径 `..`/绝对路径、
   源码与目标互为祖先/后代，全部失败关闭（退出码 2），不使用软链接替代副本。

7. **敏感内容不进入源码仓库或分发物。** `.env*`、`*.pem`/`*.key` 等凭据、
   `.audit/` 真实审计日志、临时状态、`__pycache__` 均由同步工具跳过；`.audit/`
   即使出现在运行时也不会被 `--prune` 删除。

8. **运行时 `tests/` 不参与分发，也不在首次同步中删除。** 源码 `tests/` 是权威测试集；
   运行时残留测试仅作历史副本，后续是否清理需单独授权。

9. **测试的宿主路径固定。** 宿主级 ChatGPT 参考文档在 `~/.zcode/references/`，
   Skill 安装目录在 `~/.zcode/skills/`；测试不再从自身文件位置推断宿主目录，
   因此在源码仓库和已安装副本中都能运行。

10. **既有协议决定不变。** `execution_backend` 默认 `legacy`，native 为显式 opt-in；
    高风险 G4 保持 fail-closed；普通原生 Reviewer PASS 不等于 G4；不引入 Pi。

11. **Reviewer 模型跟随主代理，不单独钉死 Provider。** Reviewer Profile 使用
    `model: inherit`，Provider/模型/推理级别继承自主代理当前会话；不得再写死官方
    DeepSeek 直连模型。依据：2026-11-03 新进程真实调用验证——Reviewer 经 CPA
    `new-provider/deepseek-flash-high` 走与主代理相同的上游；独立 Agent/会话、
    只读工具与复核契约不变。Executor 同样按主代理路由执行；模型继承不改变
    Agent 身份、上下文与职责边界。

12. **本地 Git 基线。** 仓库在 `main` 分支建立首个可回溯提交，仅纳入源码、测试、
    文档、同步工具与项目规则；不配置远端，不 push、不发布。凭据、`.audit/`、
    数据库、运行时状态、备份与临时文件由 `.gitignore` 排除；后续提交只暂存明确路径。
    依据：2026-11-03 仓库正式化任务授权（本地 init + 初始提交，禁止 push）。

13. **[历史预算方案，已被第 16 条取代] REVIEW 预算改为「默认预算 + 弹性追加额度」。**
     ⚠ **状态注（2026-11-09）**：本条记录的默认 2/3 轮、+2/+3 追加额度与「额度用尽即停止」
     已由第 16 条取代，只作历史决策与当时依据保留，不再是现行停止条件；`remediation` 作为
     追加类型标签、subject / 台账 / 审计日志绑定等非预算约束继续适用。下文原文不改写。

    默认仍为普通 2 轮 / 高风险 3 轮；
    默认用尽后，若存在新增实质证据/整改进展/新风险证据，可在普通 +2、高风险 +3 的
    追加额度内继续**定向复核**，必须携带新增/变化证据并写明追加理由；额度用尽即停止，
    按 PARTIAL/BLOCKED 汇报。`security` 是普通预算全部用尽后的独立安全例外，额度与准入
    见第 14 条。`remediation` 不再是每台账一次的名额，只是追加类型标签；所有角色仍绑定原
    subject / 台账 / 审计日志，不能靠新建 subject、换台账或换日志扩容。
    依据：2026-11-03 万年历广告对齐任务 `rili-ad-alignment-20261103`——2/2 轮后仍有
     未闭合项，旧 `remediation` 名额已用，最终 Diff 失去定向复核出口；本机制保留受控出口，
     同时用「必须新增证据 + 追加额度硬顶」防止无限续轮。
     不变：G1–G4 fail-closed、独立 Reviewer、高风险证据/身份/授权要求、SOL 模型与 CPA 路由。

14. **[历史预算方案，已被第 16 条取代] Security REVIEW 改为有上限的独立安全例外。**
     ⚠ **状态注（2026-11-09）**：本条记录的普通 1 / 高风险 2 独立额度、合计 5 / 8 轮上限与
     「额度用尽即停止」已由第 16 条取代；`security` 现为可随时使用的本轮依据标签，不再需要
     等普通预算用尽。内容哈希去重、新证据准入、subject / 台账 / 审计绑定等非预算约束继续
     适用。下文原文不改写。

     普通预算（默认 + 普通追加）全部用尽后，
    才允许 `--extra-round-basis security`；独立额度为普通 1 轮 / 高风险 2 轮，不与普通额度
    互相占用，也不能提前切换到该通道。自动 REVIEW 合计上限为普通 5 轮（2 + 2 + 1）、
    高风险 8 轮（3 + 3 + 2）；这些是上限而非必须用完的配额。准入同时要求：确有新的实质
    安全风险；至少一条此前未用于任何一轮 REVIEW（普通或 Security）的新增有效证据；用
    `--extra-round-reason` 写明具体风险、对应未闭合项与新增证据。Security 与普通追加共用
    内容哈希去重，换文件名 / 路径、改措辞、重新打包同一内容都不算新证据；理由文字不能
    替代新证据。额度用尽即停止自动调用，按 PARTIAL/BLOCKED 汇报并请求用户针对该任务、
    具体风险与追加范围**明确授权**；自由文本、自声明 CLI 参数、新建 subject 或换台账均
    不构成授权。历史 Security 轮次计入现有额度（不清零），历史裁决不追溯撤销。`--budget`
    分别报告 `ordinary_*` / `security_*` 与 `next_action`；审计记录
    `review_risk / review_security_* / review_new_evidence`（含 SHA-256）。依据：2026-11-04
    安全审计证明旧规则下 `security` 可无限重复调用、且绕过证据去重（只用非空理由即可）。
    不变：普通默认预算与普通追加额度、G1–G4 fail-closed、Reviewer 独立性与身份验证、
    SOL 模型（`gpt-6.1-sol` + `reasoning.effort=high`）与 CPA 路由。

15. **[原则继续有效；`call_gpt.py` 相关机制已退役] 截断证据不得直接用于 REVIEW；代码状态必须机器绑定。** 采集器按预算保留头尾时，
    条目元数据会写「- 截断：省略 N 字符」；`call_gpt.py` 解析并在自检表列出，且本轮
    **新提交**的截断条目在 REVIEW 前失败关闭（未发请求、未计轮次），需重新采集或用
    `--accept-evidence-truncation <理由>` 显式放行并随轮次/审计留痕。已入账轮次的截断
    条目继续沿用并标注，不永久锁死后续复核（避免一次历史截断把任务卡死）。同时新增
    `bridge_evidence.py --attest REPO[::标签]`：由 git 机器生成 HEAD、工作区状态、
    逐文件 sha256 与 `diff --stat HEAD`，非 git 工作区失败关闭。依据：2026-11-04 某买量投放项目
    任务 `某买量投放任务-20261104`——R2 E21 正文被截断 6214 字符后送审，SOL 据此
    给出无法闭合的缺证裁决；4/4 轮都在追问「被审代码是哪一份」，执行方只能用文字自述。
    ⚠ **部分替代注（2026-11-09）**：真正的现行规则是「截断证据失败关闭 + 代码状态机器绑定」，
    这部分继续有效；G1–G4、Reviewer 独立性、证据 SHA 与审计绑定不变，该闸门只拦「明知不完整
    仍送审」，不降低任何验收标准。本条原文中的「不变：默认/追加/Security 预算与停止条件」已被
    第 16 条取代，不再作为现行停止条件。

16. **取消固定 REVIEW 轮次上限；用量与费用只记录、不阻断（取代第 13、14 条）。**
    2026-11-08 起复核不再有「普通 2 / 高风险 3、追加 +2/+3、Security +1/+2」这类停止门：
    历史数字保留在 `--budget` 输出里只作观察，`allowed` 恒为 true、`limits_enforced=false`。
    是否继续只由「本轮有新增/变化证据」+「确有未闭合实质问题」决定；第 2 轮起仍必须用
    `--extra-round-reason` 说明。内容哈希去重、subject/台账/审计日志绑定、换日志拒绝、
    并发锁全部保留；`security` 只是本轮依据标签，可随时使用，但仍需具体安全风险说明与
    此前未用于 REVIEW 的新增证据。请求数与累计 Token 照实记录（`budget.usage` / 审计），
    不再作为 native/legacy 的默认阈值，也不再阻止 drive 或 call_gpt；只有用户在 `start`
    显式给出 `max_requests` / `max_total_tokens` 才按显式运营上限执行。8 轮检查点与
    `--rounds-limit` 同样降为观察信号。依据：2026-11-08 用户要求解除过保守预算——
    固定轮次与 Token 阈值会在正常决策过程中打断任务。不变：G1–G4 fail-closed、Reviewer
    独立性与只读边界、证据完整性闸门、模型身份校验、SOL 模型与 CPA 零工具路由。

17. **输出预算默认不设人为上限；截断在同一任务/证据/轮次内自适应恢复。**
    2026-11-08 起 `call_gpt.py` / `copilot_auto.py` 默认不发送 `max_output_tokens`
    （不再有 8192 之类的固定值，也不把任何新数字变成天花板），由服务商/模型使用真实上限；
    只有调用方显式 `--max-output-tokens` 才发送，`--max-output-tokens-ceiling` 是可选上界。
    响应 `status=incomplete` + `reason=max_output_tokens` 时按「非裁决」处理：不写 `--out`、
    不入台账、不写状态、不推进轮次，保留失败请求审计（`usage` / `usage_available` /
    `max_output_tokens_sent` / `response_id`）与证据包指纹；按观测 `output_tokens` 约翻倍并对齐
    4096 整数倍升档，用同一任务、同一证据、同一 REVIEW 轮次重发，重发前另记一条带
    `retry_of` / `retry_reason` 的 `call_requested`。**升档默认不限次**：只有显式
    `--max-output-retries` 才构成运营限制，显式 `--max-output-tokens-ceiling` 是另一上界。
    预算无法继续提高或上游显式拒绝 `max_output_tokens` 时，不重发相同失败请求，而是生成
    `copilot-segmentation-plan/v1`（`--segmentation-plan`）：按证据条目切分、逐段写文件并记录
    SHA-256 与条目清单，声明 `same_failed_request_must_not_be_resent`；
    `call_gpt.py` 以 `transition=segmentation_required` 失败关闭，`drive` 返回
    `status=segmentation_required`，由主代理分段处理证据后重新进入 REVIEW，仍不产生裁决、
    不消耗正式轮次。截断响应同样要通过模型身份校验。服务商限制、认证失败、网络错误分别处理。
    不变：零工具、身份硬门、审计先行、pending 与恢复、证据完整性。

18. **PARTIAL 自动推进：本地派生工作项 + 真实执行桥接，循环到 PASS 或真实 BLOCKED。**
    2026-11-08 起 `copilot_auto.py drive` 在最近一轮 `verdict=partial` 且没有可执行安排时，
    按未闭合条件与回复原文本地派生一个 `origin=partial-without-plan` 工作项并进入 `EXECUTE`
    （0 请求、不消耗轮次、不需要用户传话或逐轮授权）。派生动作绑定 `source_round_id`，
    携带 `goal / constraints / expected_evidence / completion_criteria / authorization /
    return_contract / executed_by / directive_complete` 作为 `work_order`，明确「超出原授权
    必须 BLOCKED」。同一轮一旦已有执行结果、复核、报告或已完成派工，就不再派生，必须把
    新材料交回 SOL 判断。循环持续到 PASS 收口或真实 BLOCKED（需用户决策/授权/资源/不安全）；
    轮次数字、检查点、累计费用都不停止。「六维无进展」也不再直接停机：streak ≥2 或同一工作项
    连续失败 ≥3 次时，驱动汇总失败、未解决事项与新增证据，要求 SOL 分析原方案失效原因、
    给出替代路径、下一步动作、完成条件/证据与授权边界，执行后再次 REVIEW；诊断材料无新信息时
    才返回 `wait_user / no_progress_no_new_information`，REVIEW 恢复分析仍须显式 `--auto-review`。
    只有不存在安全可执行替代方案、缺少用户决策/授权/资源或外部硬限制时才 BLOCKED，并须有
    具体原因与证据；不得机械重复同一失败方案、伪造进展或降低验收标准。
    SOL 保持零工具、不承担执行；ZCode 主代理是唯一工程执行主体。依据：2026-11-08 用户要求
    解除 PARTIAL 后的人工中转与无进展即停。不变：G1–G4、独立复核、授权边界、PASS 语义
    （SOL PASS 仍需本地四门与 native 复核完成度）。

19. **[历史实现，`task_spend_from_audit` 已随 v6 退役] 未知用量单列，不与已知用量混算。**
    `copilot_dispatch.task_spend_from_audit` 按审计逐条分类：成功且有 `usage` 计真实 Token；
    成功但无 `usage`、已送达/可能送达的失败（HTTP 响应、超时、连接中断）无 `usage` 时计入
    `unknown_usage_calls`；能确认未送达的传输失败只计 `not_delivered_calls`；失败但返回部分
    `usage` 时记录已知 Token 并保留失败状态。同一响应按 `call_id + 升档序号 + response_id`
    去重，重试不重复累计；`budget.usage` 从审计跨轮次重建，已知总量只累计真实 `usage`，
    未知不当作 0，也不伪造 Token/费用。依据：2026-11-08 真实 REVIEW 中 408 无 usage 却
    `unknown_usage_calls=0`。

20. **[历史口径，基线已升级到 v5.4.0] 文档口径统一到 ChatGPT 自定义指令 v5.3.2（2026-11-09）。**
    `SKILL.md`、`references/role.md`、项目 `AGENTS.md`、`docs/PROJECT-CHARTER.md` 的现行角色与
    协作语义以 v5.3.2 为准：六角色（用户 / ChatGPT 用户侧 / Copilot / SOL / ZCode 原生 Agent /
    DesignWise）不混同；SOL 只承担高级工程判断、技术方案取舍、风险分析与工程结果判断，需求理解、
    产品与业务判断及产品层方案归用户与用户侧 ChatGPT；不因人为默认轮次、请求数、累计 Token 或
    内部费用阈值提前停止；PARTIAL 不是默认终点；正式 REVIEW（隔离证据三态裁决）、PLAN / CONSULT
    运行时 verdict、原生独立复核与 G4 是不同机制，互不替代。v5.2.0 及更早的对齐文件只作历史；
    `~/.zcode/references/chatgpt-v5.3.2-alignment.md` 是**对齐摘要，不是原文**，也不是权限来源。
    第 16–19 条的预算、输出、自动推进与用量规则是该基线的本地落点。本条记录当时范围：只改文档，
    不改脚本、状态机、预算实现、模型路由与 G1–G4；其中「Python 内的旧预算 help / 注释 / 生成提示
    文本仍未修改」已由同日第 21 条取代（其余边界以第 21 条为准）。依据：2026-11-09 用户任务授权与
    一次真实 SOL PLAN 调用（`6eae8e768f390bbb`）。**本条记录 v5.3.2 基线批次；现行基线已由第 22 条
    升级为 v5.3.3。**

21. **运行时提示文本与独立复核轮次改为「证据驱动、无固定上限」（2026-11-09）。**
    调查确认「独立复核最多 2 轮」只存在于 `SKILL.md` 说明文字，代码侧（`copilot_dispatch.py`、
    `call_gpt.py`、`copilot_auto.py`、原生子代理链路）没有任何按次数的强制、拒绝或停止分支，
    `budget_status.allowed` 恒为 true、`limits_enforced=false`；它实际是文档级验收链停止门，
    可能让已整改且有新证据的任务在第 2 轮后无法再组织复核。据此：`SKILL.md` 改为**无固定次数
    上限**，每次追加必须携带与该问题相关的新增/变化证据；同一问题、同一组证据、改措辞或换文件名
    不构成再次复核理由；没有新证据时停止重复复核，但不停止已授权的整改、调查与取证。
    `review_ledger.py`、`call_gpt.py`、`copilot_dispatch.py` 的 help / docstring / `render_ledger`
    注入文本统一为「轮次与历史额度数字只用于审计观察，不是继续或停止条件」，不再向 SOL 暗示
    额度用尽须等待授权；`RISK_MAX_ROUNDS` / `EXTRA_ROUND_ALLOWANCE` /
    `SECURITY_EXTRA_ALLOWANCE` 仅保留为历史参考值，`--budget` 输出注明「不构成停止条件」。
    不变：G1–G4 与 G4 高风险 fail-closed（`native_review_missing`）、原生独立复核的只读与
    独立性要求、正式 REVIEW 授权门、证据去重与「无新增证据拒绝重复复核」、模型路由。
    SOL 的 CONSULT/PLAN 判断仍不是原生独立复核，也不是授权。依据：2026-11-09 用户任务授权
    与一次真实 SOL CONSULT（本轮决策与工作项）。机制改动已本地提交 `a5c56f2`
    （`fix(copilot): make review continuation evidence-driven`），未 push。

22. **文档现行口径升级到 ChatGPT 自定义指令 v5.3.3（2026-11-09）。**
    `SKILL.md`、`references/role.md`、项目 `AGENTS.md`、`docs/PROJECT-CHARTER.md` 与
    `docs/STATUS.md` 的现行协作基线引用由 v5.3.2 更新为 v5.3.3，历史版本记录保留。v5.3.3 与
    v5.3.2 的协作语义一致，主要消除歧义：ZCode 原生 Agent 是工程执行主体；Copilot 是运行于
    ZCode 内的协作治理机制；SOL 是 Copilot 按判据调用的大模型决策通道，不是独立执行 Agent；
    DesignWise 是运行于 ZCode 内的设计方法与质量规范 Skill；ChatGPT 负责产品与业务判断、
    产品层方案规划、任务交接与结果验收。默认闭环为「ChatGPT 定义目标 → ZCode 原生 Agent 承接
    工程任务 → Copilot 治理与推进（按需调用 SOL 决策）→ ZCode 原生 Agent 执行与验证 → 证据回传
    → 验收」，简单任务不强制经过 Copilot、SOL 或正式 REVIEW。
    `~/.zcode/references/chatgpt-v5.3.3-alignment.md` 是对齐摘要，不是原文，也不是权限来源。
    不变：自动推进、PARTIAL 修复、SOL 调用判据、正式 REVIEW 授权门、原生独立复核、G1–G4、
    模型路由与费用口径。依据：2026-11-09 用户任务授权。

23. **实战复盘（2026-11-10）：保留 fail-fast 与现有复核保真设计，只补齐失败后的恢复指引。**
    近两周 144 次真实 SOL 调用（126 成功 / 18 失败）中，失败均可归为外部原因或已修复缺陷：
    10 × 429 配额/冷却（2026-10-25 20:58 十路并发，账号 5 小时窗口耗尽）、4 × 输出截断
    （2026-11-08 起改为同轮升档恢复）、1 × TLS 握手 EOF、1 × 上游 408（`stream closed`）、
    2 × 客户端 300s 读超时。16 份真实 REVIEW 台账未发现证据截断、跨任务串线或裁决错配；
    唯一 UNPARSED 是 2026-10-28 的旧解析器缺陷，已于 2026-11-08 修复。
    据此**不改**三处：① 保留「HTTP 错误响应与结果未知不自动重试」的 fail-fast 策略
    （429/500/503 各只发一次有测试锁定；重试会重复计费，且 429 不证明额度已恢复）；
    ② 不上调 `--timeout` 默认值——它是 `urlopen(timeout=)` 的 socket 读超时，不是总时长上限，
    实测同一 call_id 成功耗时可达 530,471 ms，两次 300s 失败都是 300s 内无数据（2026-11-06
    重发后 15s 成功），上调只会延长故障发现时间；③ 不改台账逐轮携带历史证据的设计（单轮注入
    增长是保真代价，调整需产品侧决定）。
    **只改一处**：`copilot_auto.py` 的 `NEXT_STEPS["failed"]` 由「按退出码处理，不自动重发」
    改为写明可执行动作——有 pending 先按 `pending_call` 恢复、退出码 8 等配额、3/4 且无 pending
    时可显式再次 drive、7 不得重试、9 须先修正 CPA 路由再由人工决定是否重新发起；同时把失败
    `reason` 的「未写入任务状态」改为「本轮未入账：轮次与工作项未变（调用前指纹已落盘）」，因为
    `stamp_progress` 在调用前确实写过状态。依据：2026-11-08 19:07 自动闭环第 3 轮因上游 408
    返回 `failed`，实际恢复动作是 19:09 重新 drive、19:10 收口，原文案未覆盖该动作，执行方
    容易把可恢复失败误判为终止。不变：状态机、四门、证据协议、重试语义与模型路由。

24. **自评审 R1–R4（2026-11-10）：只修「会让判断失真或让状态走错」的缺陷，不新增架构层。**
    依据：以稳定基线 Copilot 对自身源码组织正式 REVIEW（17 条证据包），SOL 首轮裁决
    PARTIAL，提出 R1–R4；随后逐条在源码复现、修复、加回归测试（实测基线 728 → 781：
    R1–R3 后 779，R4 增补 2 项复核文件校验用例后 781；均为 `unittest discover` 口径，
    此前记录的 747 重复计入了 `test_sync_runtime.py` 19 项）。采用的最小
    修复：
    ① **裁决语法**去否定词黑名单，改为「独立、唯一、精确三态词」文法（允许首尾标点/强调
    修饰，附叙述或多裁决行一律无裁决），避免「裁决：PASS（…）」「未达到 PASS 标准」被记成
    PASS；
    ② **四门轮次**取最近一次带判断的已验证轮，最新判断非 pass 时旧 PASS 已被覆盖（新增
    `latest_judgment_not_pass`），`pass_pending` 与 `closure_check` 同源，消除「最新 PARTIAL
    仍拿旧 PASS 收口」；
    ③ **恢复 CAS 基线**取磁盘原文摘要（`disk-raw`），与 `_check_expect` 同源，旧状态不再因
    `load_state` 补默认键被误判为「外部修改」；审计同时记录 `loaded_state_sha256` 区分两种
    指纹，真实外部写入仍被拒绝；
    ④ **原生复核来源**以宿主 `metadata.outputFile` 为唯一真值（按严格 JSON 解析；仅兼容整段
    输出被包在单个 ```json 围栏里的形式，围栏外有叙述或多围栏一律拒绝；必须与 metadata
    同目录），信封与输出必须绑定 `task_id/work_item_id/execution_result_sha256`，调用方副本
    不能再改写裁决；`files_inspected` 必须对应真实工具调用（文件名与所在目录名需出现在同一
    命令段，或出现完整路径）；
    ⑤ **回填门禁**先于 `_apply_manifest`：`REVIEW_PENDING/QUOTA_WAIT/BLOCKED/...` 整轮拒绝且
    不写盘；
    ⑥ **上下文预算**保护段 6000、单条条件 800、条目永不省略，条件段整体超限时失败关闭并给
    恢复动作；最低档把已终态工作项压成 `id(status)` 汇总而不抛错；工作项标题/预期证据也设上限；
    ⑦ 其余真实性修正：HTTP 200 携带配额体走配额通道（退出 8、不重发）、`--segmentation-plan`
    与输入/审计的路径别名保护、`include` 只接受 JSON 布尔、自动追加理由只陈述事实（是否新增由
    台账按内容哈希判定）、本地子进程超时转可读错误不重试；
    ⑧ **已收口回填**：`CLOSED` 任务提交 `--result-file`/`--native-result` 整轮拒绝（exit 2、
    「未写入任何状态」），不再静默忽略后返回成功；
    ⑨ **恢复窗口**：先取磁盘原文基线再重载状态，`load → 基线` 之间的外部写入被读入而非被
    覆盖；基线后的写入仍由 CAS 拒绝；
    ⑩ **复核文件冒领**：`files_inspected` 要求完整路径，或文件名与父目录名出现在**同一命令段**
    （Bash 按 `;`/`|`/换行拆段）；复合命令拼凑与跨目录同名均拒绝，相对路径合法读取不误拒。
    ⑪ **SKILL.md 体积**：贴近 100,000 字节上限本身是可用性风险（超限由加载器静默截断头部），
    因此只做「删重复复述」的最小精简（99,487 → 98,051 字节，余量 1,949；其中 +21 字节为后续
    裁决文案对齐），不删触发条件、任务规则
    与安全约束；只读命令矩阵等细节由 `references/agent-bridge.md` 承载，SKILL.md 保留规则类别与
    失败关闭语义。其中 99,487 是本轮工作区的中间态字节数（精简前快照），不是 Git 基线：
    `git show HEAD:SKILL.md` 为 95,002 字节、`HEAD~2` 为 98,426 字节，回看差异需以工作区 diff 为准。
    **不变**：状态机九段阶段、G1–G4 语义（G4 仍 fail-closed）、证据登记与绑定协议、模型路由、
    复盘结论（不上调 timeout、不改 fail-fast、不改台账携带历史证据）。**未做**：不做架构重写、
    不新增层、不改 Provider/模型/凭据、不提交不推送。

25. **Reviewer 加固（2026-11-10）：只读命令拒绝引号外 shell 元字符，JSON 形态复核报告解析失败
    一律拒绝。** 依据：以稳定基线 Copilot 对本轮 Reviewer 加固成果组织正式 REVIEW（台账
    `copilot-native-reviewer-upgrade-v1`、call `fe1b0abdac569fc0`），SOL 裁决 PARTIAL 并指出
    F1/F2/F3；F1/F2 已在源码复现、修复并加回归测试。最小修复：
    ① **F1 只读命令**（`native_bridge.py`）：`shlex` 解析后未引用通配符仍是字面参数，执行时由
    shell 展开，`uniq /tmp/sample-*` 会变成「输入 + 输出」并覆盖文件。现拒绝引号外的一切 shell
    元字符（含 `* ? [ { } & > < \` $`、换行与 `"`），保留引号内字面量与 `;`/`|` 组合的合规只读
    命令；另拒绝长选项唯一前缀缩写、短选项聚簇、`find` 的 `--` 后谓词与小写 `git -c` 注入。
    前缀缩写保护按命令家族登记（当前 `git grep`、`sort`），未登记家族由 argv 重解析兜底，
    不宣称已覆盖全部命令，此残余风险已记录。
    `/dev/null` 重定向**只在 token 边界**消费（`>` 前必须是段首或空白，`2>` 的 `2` 前亦然），
    紧贴参数的写法（`sort -k2>/dev/null -o out in`，shell 里 `2` 属于 `-k2`）直接拒绝：早期
    版本在引号解析前用正则整体替换 `2>/dev/null`，会把校验用文本改成 `sort -k -o out in`，
    使真实 argv 的 `-o` 被当成 `-k` 的参数值跳过（校验 argv ≠ 实际 argv）。现不再改写命令文本。
    `2>` 前的空白还必须是**未转义**的：`cat /tmp/input\ 2>/dev/null` 里空格被反斜杠转义，
    shell 词法上 `2` 属于普通参数 `/tmp/input 2`，删掉它同样会让校验 argv ≠ 实际 argv；连续
    反斜杠数为奇数即视为转义，此时只消费重定向本体、保留 `2`（`a\\ 2>` 是裸空格，仍按 fd 处理）。
    token 边界只认 **Shell 空白（空格与制表符）**：Python `str.isspace()` 还把 U+00A0、U+000B
    等算作空白，但 bash 把它们当词内字符（`input<NBSP>2>/dev/null` 的 `2` 属于参数）；边界
    判定、转义判定与分段裁剪统一用 `_SHELL_SPACE`，非 Shell 空白紧贴重定向按「紧贴参数」拒绝。
    ② **F2 结构化复核报告**（`copilot_dispatch.py`）：截断 JSON 若用任意合法转义写 schema
    （如 `copilot-native-rev\u0069ew/v1`）就匹配不到明文标识，会被降级成 legacy 文本并跳过原始
    verdict 一致性检查。现按**声明 + 格式边界**两层判断：
    声明层——`_declares_native_schema` 先把 `\\uXXXX` 全部解码再匹配 schema 字段与标识，任意转义
    写法（值或字段名）都能识别，schema 键名允许引号内首尾空白；解析成功后按**全部**同名（忽略
    大小写与首尾空白）schema 键判定，**逐值校验**：任一含标识的字符串必须精确等于该标识，任一
    非字符串值含标识即拒绝，判定与键序无关（早期版本用「最后一个 native 值」覆盖，`…/v1 extra`
    可被后面的合法声明掩盖）。嵌套 schema 与带后缀的标识同样拒绝。解析后没有保留任何 native
    声明时（如 schema 字段自报其它值、正文声明与解析结果不一致）再用声明层兜底拒绝，不靠结构
    位置降级为 legacy。
    **重复键一律拒绝**：登记前用 `object_pairs_hook` 保留原始键值对，任意层级出现重复键即失败
    关闭且状态不变。`json.loads` 会把同名键折成最后一个值，`{"schema": "…/v1 extra",
    "schema": "…/v1"}` 折叠后非法声明被静默隐藏，`{"verdict": "blocked", "verdict": "pass"}`
    更能直接改写原始结论；检查不限于 native 报告，legacy JSON 同样适用。
    格式层——整份报告是纯 JSON（`{`/`[` 开头），或**单个代码围栏**包裹的报告本体（围栏前只有
    空白、围栏信息串不限、收尾围栏同字符且不短于开头、之后只允许空白）；声明了 native schema
    的报告在截断、缺收尾、多围栏、围栏前后夹散文时解析失败一律拒绝登记、状态不变。完整围栏内的
    合法 native JSON 照常解析并按原始 verdict 登记，与宿主输出「整段是一个围栏」的方向一致
    （`native_agent` 只认 ```，这里对围栏字符与信息串更宽松；宿主输出解析本身未改）；解析前剥离
    BOM。围栏前后还有别的文字时不算整份报告：只有完全没有 schema 声明才按 legacy 文本（不带声明
    的多围栏普通评审文本仍可登记）。
    ③ **裁决契约文案**与实现对齐：`review_ledger.parse_verdict` 要求全篇**恰好一行**裁决行，
    重复同一裁决也返回 None；用 tab 缩进的行同样按缩进代码排除（与 SKILL 文案一致）。
    `call_gpt.REVIEW_OUTPUT_CONTRACT` 与 `SKILL.md` 原写「多个不同裁决值」才按无裁决，现统一为
    「只能有一行（重复也算违约）」，不放松解析器。
    **第二轮正式 REVIEW**（同台账 call `d5eceae51f98ae65`）裁决 **BLOCKED**：指出上述重定向预处理
    与 schema 顺序依赖两处代码缺陷（已按本条修复并加回归），以及 F3 真实 Reviewer 链路缺证——后者
    需用户授权最小必要条件或调整完成条件，不由执行方自行降级。
    **第三轮正式 REVIEW**（call 见台账第 3 轮）裁决 **PARTIAL**：F1 方向正确但要求补齐完整扫描实现
    与边界矩阵；F2 指出**完全同名重复键折叠**仍可掩盖非法声明（已按本条「重复键一律拒绝」修复）；
    F3 主体绑定成立，仍要求离线补取原始记录（PLAN 审计、Reviewer 完整调用、宿主原始输出、生成与
    接纳命令及退出码）；最终同步/基线在最新指纹上需重跑。真实链路按用户授权执行：PLAN 1 次、
    Executor 1 个、Reviewer 生效 1 份信封（前 3 次运行被 fail-closed 拒绝，未登记）。
    **第四轮正式 REVIEW**（同台账第 4 轮）裁决 **PARTIAL**：F1 指出转义空白边界仍会删除普通 argv
    字符（已按本条「空白必须未转义」修复并加 argv 保真回归）；PLAN 审计摘要与回复文件摘要不一致
    经离线查明为 `.strip()` 与 `--out` 追加 LF 的口径差异（4,722 字节文件去掉尾部 LF 后摘要
    等于审计值，未改历史记录）；rollout 第 16 次调用截断、信封重生成/`cmp`/`ingest` 缺确切命令，
    已按未截断原文与独立退出码补齐；最终 `--check` 原始输出与测试进程/包装命令退出码分开记录。
    **第五轮正式 REVIEW**（同台账第 5 轮）裁决 **PARTIAL**：仅剩一项——`str.isspace()` 把 U+00A0、
    U+000B 等非 Shell 空白当作 token 边界，仍会删除普通参数字符 `2`。已按本条「token 边界只认
    Shell 空白」修复（边界、转义与分段裁剪统一 `_SHELL_SPACE`），并补 U+00A0/U+000B 的允许与
    拒绝用例；其余来源、过程、测试与同步补证项经该轮裁决为闭合。
    **第六轮正式 REVIEW**（同台账第 6 轮）裁决 **PASS**：「R5-LEX 已闭合，无剩余阻塞发现」。
    非阻塞限制保持：命令校验是事后检测而非执行前沙箱、`changed_files` 仍是 Reviewer 自报、
    NUL 的传输与运行行为未经矩阵验证；该裁决不等于 G4 满足，也不等于任务 CLOSED。
    **不变**：G4 仍 fail-closed、证据登记与绑定协议、Reviewer 只读 Profile、状态机与模型路由。
    **F3**（真实 Reviewer 链路复核信封）需要真实 native dispatch 的绑定才算数，本轮授权不含
    该调用，因此保留为已声明缺口，G4 不宣称满足。

26. **自评审（2026-11-11）：只修「会让判断失真或让状态倒退」的四处缺陷，不新增架构层。**
    依据：以 `d60be34` 为基线，经真实 Copilot 入口（台账 `copilot-skill-self-review-20261111`、
    subject `copilot-skill-self-review-20261111`）组织正式 REVIEW。第 1 轮裁决 PARTIAL，指出
    F1–F4；第 2 轮裁决 PARTIAL，F2/F3/F4 闭合，F1 仍有绝对/相对混淆与 `./` 误拒。四处缺陷均已
    用同一组探针在冻结基线与现行工作树上复现/对照，修复后 811 tests OK。最小修复：
    ① **F1 路径绑定**（`native_agent.py`）：旧实现按「文件名 + 父目录名 + 后缀」匹配参数，
    声明 `/repo-a/docs/report.md` 时 `cat /docs/report.md`、`cat /foreign/repo-a/docs/report.md`
    都能冒领，而 `cat ./docs/report.md` 反被误拒。现按路径组件边界匹配并保留绝对/相对属性：
    绝对声明要求绝对读取的组件完全相同；相对声明允许绝对或相对读取以它结尾；读取是相对路径时
    允许以声明结尾，也可以是以声明结尾的直接相对形式（父目录同名）；`.` 去掉后不改变指向，
    `..` 无法在无工作目录时核实、一律不算命中；目录插层、不同绝对根、`.bak`、路径被拆成两个
    参数都不命中（只读白名单本身拒绝 `&&`，`;` 分段不跨段拼接）。
    ② **F2 状态 CAS**（`copilot_dispatch.py`）：旧格式状态没有 `save_seq`，而 `save_state` 只在
    显式传 `expect` 时才比较交换，旧快照（含已关闭任务）可静默覆盖他人刚写入的证据/工作项/收口。
    现 `save_state` 对**已存在**的状态默认以调用方快照的 `save_seq` 为基线（缺省按 0），只有
    新建路径允许无基线写入；内容完全相同的保存不推进 `save_seq`；`start` 以「状态文件不存在」
    为初始化前提，并发创建后到者失败。
    ③ **F3 截断升档**（`call_gpt.py`）：升档判定拿「上次增长后的基线」比较，固定上限附近的
    1000→999→1000 抖动会被反复当成进展并无限升档。现改按**历史最高输出**比较并留 10% 抖动
    余量，连续两次在更高预算下仍未突破最高值即判静默截断/固定上限，转分段计划；真实增长
    （`usage.output_tokens` 或字符数）仍正常升档。
    ④ **F4 `--timeout` 可表示性**（`call_gpt.py`）：`1e300` 是有限正数，但超出本机
    `socket.settimeout` 可表示范围，旧实现会在建立 pending/写审计之后抛异常。现在出站前用
    socket 探测该值，NaN、非正数与不可表示值统一以退出码 2 拒绝，不留 pending、不写审计。
    ⑤ **附带收口**：审计追加在上一行缺换行时先补 `\n`（避免两条记录粘连成非法 JSON）；
    `copilot_auto.py` 在 `loop_step(persist=True)` 后重读状态再保存（避免用旧快照覆盖四门记录）；
    证据脱敏按**白名单**放行计数键（`input/output/total/cached/reasoning/prompt/completion/
    max_output` 等）的数值与布尔/空值——遮蔽计数不防泄露，还会让 `max_output_tokens = None`
    被遮成 `<redacted:4>`、复核无法判断升档逻辑；敏感键的 `lambda` 赋值按**语句边界**只遮蔽
    函数体内的引号字面量、保留函数体代码，不把同一行后续敏感赋值当成函数体吞掉。
    **不变**：G1–G4 fail-closed、证据登记与绑定协议、Reviewer 只读 Profile、状态机与模型路由；
    不新增门禁、Agent 层或默认预算上限。
    **第 3 轮正式 REVIEW**（同台账第 3 轮）裁决 **PARTIAL**：F1 残余（绝对/相对混淆、`./` 误拒）
    与「历史最高输出」非阻塞项判为闭合，F2/F3/F4 未被破坏；新指出 **F5**——脱敏按 `lambda`
    前缀与任意 `*_tokens` 后缀整体豁免，会把 `api_key = lambda: "<真实凭据>"` 与
    `access_tokens = 12345678901234567890` 原样带出。
    **第 4 轮正式 REVIEW**（同台账第 4 轮）裁决 **PARTIAL**：统计白名单方向获认可，F5 仍有三项：
    F5-A lambda 分支用 `lambda\b[^\n]*` 吞掉整行，同一行后续敏感赋值不再进入遮蔽
    （`…; auth_tokens = 987654321` 泄露）；F5-B 幂等豁免按「前缀 `<redacted:` + 后缀 `>`」
    判断，`"<redacted:12>夹带凭据>"` 被整体放行；F5-C 提交的探针与结果被证据桥再次脱敏，
    `NO_LEAK` 与布尔值不可核对。已修：lambda 处理改为**语句边界**扫描（引号外 `;`/换行/注释，
    括号内换行不截断），只遮蔽函数体内字面量，关键字本身不吞后续语句；幂等豁免只接受完整
    `^<redacted:\d+>$`；探针改为不重印敏感赋值的「fixture + shape + 真实输出 + 实时布尔」表示，
    命令与退出码随证据提交（814 tests OK）。
    ⑥ **F5-C 的管线根因（同轮自查，非探针表示问题）**：脱敏是**有损**的，证据桥把它作用到
    源码与测试证据上（注释里的示例写法、测试夹具里的合成串），改写后却不声明——复核会把包内
    代码当成磁盘上的代码，据此得出的结论没有依据。只改探针表示并不修好管线。现 `Item` 记录
    `redacted_lines`（按条目正文行号，连续行压缩为区间），条目头显式披露哪些行与原文件不一致，
    并写入 `--manifest`；未改写的条目不出现披露行。同时把**白名单统计键的代码引用**放行
    （`max_output_tokens_sent: output_budget`）：变量名不是凭据，遮蔽它只会让预算/截断链路在
    证据里变成 `<redacted:N>`；非白名单键（`access_tokens = observed_budget`）仍照常遮蔽。
    披露按行号给出，前提是脱敏**不改变行数**：因此语句边界扫描在行尾遇到未闭合引号即收手
    （Python 普通字符串不能跨行；JSON 里转义过的 `\"` 不能让后续语句被当成函数体），字面量
    遮蔽保留原有换行个数。JSON 里被转义过的值（`"stdout": "api_key = \"…\""`）此前
    `q2` 看不到 `\"`、整条赋值被跳过 → 凭据原样带出，现补一条转义引号取值的分支；标记连同
    转义收尾引号一起放行，使报告在证据桥二次脱敏后保持幂等（817 tests OK）。
    **第 5 轮正式 REVIEW**（同台账第 5 轮，18 条新证据、合并后 305,292 字符 prompt）裁决
    **PARTIAL**，四项：F5-A 注释撇号/三引号/跨行表达式仍让语句边界提前收手；F5-E 嵌套转义引号
    取到第一个 `\"` 即止、尾段带出；F5-D 裁剪后仍按裁剪前行列坐标却不说明；F5-F `tests` 条目
    为空（dash 无 `pipefail` 且只收 stdout）、无 SKILL.md diff、探针命令与退出码未随包。整改：
    语句边界与字面量遮蔽重写为三引号/注释/括号感知、普通字符串不得跨行、`_mask_literals_in`
    统一处理（行尾未闭合引号、`#` 区段内成对字面量），转义取值改贪婪取本行最后一处配对；
    披露行明确「采集正文行号」/「裁剪前」并写入 `--manifest.redacted_lines_coordinate`；
    `collect_cmd` 同时收 stderr；证据命令显式捕获退出码（820 tests OK；18 行差分探针现行
    工作树 0 泄露、基线 11 行泄露；披露探针头/中/尾三处强制裁剪 `covers_all_three=true`）。
    **第 6 轮正式 REVIEW**（同台账第 6 轮，22 条新证据、合并后 388,269 字符 prompt）裁决
    **PARTIAL**：F5-D 闭合；F5-A/E/F 部分闭合，三项新发现——F1 显式续行（`lambda: \` 换行）
    在续行处截断语句、下一行字面量漏遮；F2 探针报告经证据桥二次脱敏后不再是合法 JSON
    （`\"` 被当成定界符，结束转义引号连带吞掉，后续行的键与判定布尔被改写）；F3 实际命令
    未入包、SKILL.md diff 左侧是更早的运行时副本而非上一轮版本。整改：
    `_statement_end` 跨过 `\`+换行续行、普通字符串行尾未闭合即在本行结束语句（阻断跨行连带
    遮蔽）；`redact` 在整份文本可被同一套标准序列化参数逐字节还原时按 JSON 结构处理（值逐项
    脱敏、凭据键标量整体遮蔽、白名单统计键数值放行、键与结构保留），结果须仍可解析且行数
    不变，否则回退文本路径；`collect_cmd` 正文首行写入实际执行的命令。824 tests OK；21 行
    探针现行 0 泄露且报告可解析/字段完整、基线 14 行泄露且报告不可解析；上一轮 SKILL.md
    快照按编辑链逆替换重建为 `2c045054…`（与 E70 指纹一致），diff 两端可复核。仍未提交、
    未推送。
    **第 7 轮正式 REVIEW**（同台账第 7 轮，23 条新证据、合并后 460,991 字符 prompt）裁决
    **PARTIAL**：F1（显式续行）、F3（实际命令入包、上一轮 SKILL 快照绑定 `2c045054…`）与
    指定标量回归闭合；F2 仅纯文件入口闭合——`--cmd` 正文是「命令 + 报告 + 退出码」混合文本，
    整份 JSON 判定不成立，回退词法路径后报告仍被改坏。整改：`redact` 在整份判定失败后，于
    正文中定位行首 `{`/`[` 起的可解析 JSON 文档（前 32 个候选、取最长），对该文档按结构脱敏，
    包装行按文本路径处理，行数不变否则回退（`_redact_embedded_json`）；新增 `--cmd` 混合正文
    回归，端到端脚本同时覆盖 `--file` 与 `--cmd` 两个入口（825 tests OK；现行入口
    `parsed/rows=21/fields_intact/all_good` 全真，基线 `rows=0/all_good=false`）。仍未提交、
    未推送。
    **第 8 轮正式 REVIEW**（同台账第 8 轮，17 条新证据、合并后 130 条／473,115 字符 prompt）
    裁决 **PARTIAL**：最小 `--cmd` 入包链路、基线对照、纯文件入口、命令与退出行可追溯均闭合；
    新发现损坏点在**最终合并包**——130 条、473k 字符的合并文本经发送前最后一道 `redact(prompt)`
    后，报告再次不可解析、检测键被替换（`"<redacted:6>": false` 这类重复键）。根因：
    `_redact_embedded_json` 原实现「取最长块 + 对左右递归」，每次递归 `depth + 1`，同一份
    文本里第 8 个块之后撞上 `_depth < 8` 退回词法路径——靠后的条目正好落在那里。整改：改为
    **逐块扫描**（块互为兄弟，间隙各自从同一层脱敏），单块不可逐字节还原时只让该块退词法
    路径（新增 `_redact_lexical`），不连累同文本其它块。新增 24 块回归与非规范块混合回归
    （第 9 轮补齐逐项保真比较后 827 tests OK）；按真实链路复现第 8 轮合并文本后执行发送前脱敏：现行树
    `newly_broken=0`、报告块保持可解析/字段完整、行数稳定、幂等，修复前快照与基线
    `d60be34` 均 `newly_broken=1`。仍未提交、未推送。
    **第 9 轮正式 REVIEW**（同台账第 9 轮，16 条新证据、合并后 144 条／542,988 字符 prompt）
    裁决 **PARTIAL**：最终合并包上的新增结构损坏闭合（现行 `newly_broken=0`，修复前快照与
    基线均 `newly_broken=1`）；未闭合的是**逐项保真比较**——此前只校验 21 行与 `ok` 全真，
    没有逐行比对全部字段的存在性/类型/值，也没有比较报告块自身行数。整改：合并包检查器改为
    快照—比较（行身份 `case` 顺序、每行全部字段的存在性/类型/值、报告级检测键、报告块物理
    行数），并保留总行数不变与幂等检查；复现文本 `merged_chars=473422` 与台账记录一致。
    827 tests OK；同一输入上现行树 21 行逐项一致、块行数 302→302，修复前快照与基线脱敏后
    报告块直接不可解析。仍未提交、未推送。
    **第 10 轮正式 REVIEW**（同台账第 10 轮，10 条新证据、合并后 154 条／569,986 字符 prompt）
    裁决 **PASS**：逐项保真比较闭合——同一合并输入（`merged_chars=473422`）上 21 行身份、
    231 个字段（存在性/类型/值）、4 个检测键逐项一致，报告块 302→302 行，总行数稳定、幂等；
    对照组（修复前快照、基线 `d60be34`）脱敏后报告不可解析，判据有区分力。裁决原文：未闭合的
    关键项无，下一步 STOP。非阻塞限制：结论只覆盖该指定合并输入与命令锚点；历史坏报告不自愈；
    检查器未提交覆盖任意字段变异/报告增删的完整测试集。仍未提交、未推送。
    **第 11 轮（独立只读复核后的整改）**：ZCode 原生 Reviewer 在独立上下文复核同一批改动，
    报 1 blocking + 3 major + 1 minor，均经现场探针复核成立并已修：(1) **blocking（本轮引入的
    回归）** 结构化路径只处理值、不处理键名，`{"sk-…": "v"}` 原样出站，而基线纯词法会遮蔽
    ——新增 `_mask_json_key`，凭据形态键名按 `_TOKEN_PATTERNS` 遮蔽；(2) **major** `_JSON_STYLES`
    缺 `json.dumps` 默认分隔符（`, ` / `: `），审计 JSONL 与临时脚本打印的行退词法后检测键再被
    改坏，补 `ensure_ascii` 真/假两套无缩进风格；(3) **major** 第 8 轮两个新回归用例无区分力
    （全部退词法时仍全绿），改为逐字符断言掩码形态，并新增键名/默认分隔符/嵌套容器三条用例，
    以「把 `redact` 换成 `_redact_lexical` 后必须失败」验证判别力；(4) **major** 凭据键下的
    嵌套容器（`{"api_key": {"v": …}}`）两条路径都不遮蔽，改为凭据键下逐叶子遮蔽、容器与行数
    保留；(5) 结构化路径的值脱敏改为「引号不配平时按首尾引号整体遮蔽」——解析把 `\"` 还原成
    真引号后边界信息已丢失，否则会在第一个内部引号
    处收手。另修正两处口径：`SKILL.md` 与 `_redact_json_document` 不再声称「宁可退回词法也不
    交付改坏的证据」（非规范排版退词法后结构本就不保证），并说明受保护的标准序列化风格范围；
    第 8 轮 473,115 与台账 473,422 的差异统一按「复现时重复来源累积差异」解释。
    **第 11 轮正式 REVIEW（PARTIAL，call `e41c37cc091e37b7`）**：上述整改闭合；未闭合项只有
    `R11-NESTED-LEAF-EVIDENCE`——探针只打印顶层键与统计键，无法排除「整棵容器子树被换成一个
    标记」，属证据不足而非实现缺陷。**第 12 轮正式 REVIEW（PASS，call `05cc0517d0d9baaa`）**：
    补 `nested_assert.py` 逐条断言（12/12 通过：容器类型、数组长度、三个叶子标记、统计值、
    行数、幂等），基线同输入解析阶段即失败；裁决原文「未闭合关键项：无；下一步：STOP」。
    另修证据可核性：`secret_free: true` 这类检测结果字段曾被当作凭据键下的标量遮掉（布尔不可能承载凭据），两条路径都放行布尔与空值。831 tests OK；
    三向对照（现行 / 修复前快照 / 基线 `d60be34`）仍为 `all_ok` 真、假、假。仍未提交、未推送。
    **第 13 轮（词法路径嵌套容器缺口闭合）**：`{"api_key": {"v": …}}` 在非规范排版时两条路径
    都不遮蔽——已确认端到端可达（`--cmd` 输出经 `_redact_with_lines` 退词法，以及
    `call_gpt.py` 出站前 `redact(prompt)` 与审计脱敏），因此按「可修复即修」处理而非仅记录边界。
    整改：词法路径新增原地容器扫描器（只替换容器内的字符串/数字叶子，括号、键名、
    布尔/空值、注释与**行数**保留）；`_ASSIGN` 裸值在 `}`/`]`/`,` 等结构符号处截断并把尾部
    结构原样追加（旧行为在基线同样丢失结构且非幂等）；分隔符允许冒号后换行；
    `//`、`/* */` 注释里的括号不再被当作结构符号（`https://` 除外）；统计键数值与结构化路径
    同口径放行；`_ASSIGN`/`_LAMBDA_HEAD`/`_CONTAINER_HEAD` 加词界前置断言，16K 长串由 44s 降到
    0.007s（基线 13s）。
    **独立只读复核后的第二轮整改**（同一轮复核，非 G4；复核方给出 PARTIAL 的 1 major + 4 minor，
    逐条经真实执行复现后确认成立）：① 键与行首容器块之间夹注释或空行
    （`api_key:  # 说明\n{…}`、`api_key: /* c */\n{…}`）时块被当独立 JSON 文档、凭据原样出站——
    改为按行回看（剥行尾/行内注释，最多 8 行）并在容器头与开括号之间跳过空白与注释；
    ② YAML flow / JSON5 的裸标量（`api_key: {v: hunter2secret}`）曾被当代码放行——容器内
    无代码关键字时按数据形态遮蔽，含 `for`/`if`/`in`/`lambda` 等关键字时整体按代码处理；
    ③ 未闭合 `/*` 曾吞到文本末尾、`1024//2` 被当行注释——未闭合不认作注释段，`//` 只在
    行首/空白/分隔符之后算注释（操作数之后视为除号），注释正文改按成对字面量遮蔽；
    ④ 裸值遮蔽改按「核心长度 + 尾部结构原样追加」，`{password: hunter2, token: xyz}` 不再丢逗号
    与闭括号；⑤ `--cmd` 披露文案改为「代码容器内的裸标识符与括号内调用实参不遮蔽」。
    **第二批独立只读复核整改**（同一轮复核的第二次送审，仍非 G4；复核方给出 PARTIAL 的
    F-01…F-12，逐条经真实执行复现后修复）：
    ⑥ 块前回看窗口只有 8 行：`api_key:` 后隔 9 行以上空行、多行块注释（中间行既非空行也非
    注释起始）、或超过词法容器间隔上限（65536 字符）时，块被判成独立 JSON 文档而漏遮——
    改为逐段剥离尾部空白/行注释/块注释再判键头（窗口 4096 段，耗尽 fail-closed），且行首块
    按「凭据键之下」直接走结构化路径（`_redact_json_document(secret=True)`，不可还原时用
    原地容器扫描），不再依赖词法容器的间隔上限；
    ⑦ 行尾未闭合 `/*`（`api_key: /* 说明` 后换行接容器）不认作键头注释，且 `_container_gap_end`
    把闭包后的 `+2` 用在「跳到行尾」分支上会吞掉下一个字符——两处都按行注释口径修正；
    ⑧ `// … # …` 先按 `#` 截断会读不到键头——行尾注释取 `#`/`//` 中最早的位置；
    ⑨ 值位上的冒号被当键名：`{v: hunter2:x}` 只遮后半段——容器扫描新增 `expect_key`，
    仅开括号/逗号之后才可能是键名；
    ⑩ 裸标量里的 `#` 被当行注释起点，吞掉同一行后续键值——`#` 只在行首/空白/分隔符之后
    算注释（`abc#def` 是同一个标量）；
    ⑪ 凭据键下的 URL 整体保留（主机、路径、userinfo 都可见）——按数据标量遮蔽，只保留
    `://` 结构；URL 的 `//` 仍不被当注释；
    ⑫ STATUS 计数滞后（843→847）与披露文案口径一并修正。
    边界（记入残余风险）：容器含代码关键字或字面量在括号内时按代码处理、不遮蔽
    （`re.compile(r"…")`、`[t for t in …]`、`{"api_key": {"v": parse("…")}}`；这类内容是代码，
    遮掉会让证据不可复核）；凭据键下无键值的裸标识符集合（`tokens = {a, b}`）也按数据遮蔽
    （宁可多遮）；注释里未加引号的裸词不遮蔽；键的同一行已有完整值时，其后独立行首的 JSON
    块按独立文档处理（普通报告不会被整块遮掉）；双层转义形态
    `{\"api_key\": {\"v\": …}}` 不触发容器扫描（记号规则与 `_ASSIGN` 仍生效）；不保证整体仍可解析。
    847 tests OK（第一批整改后 846，第二批再补 1 项）；变异矩阵 12 条用例逐条都有变异能变红
    （恒等容器扫描 10/12、裸标量放行 4/12、块前回看退化为纯空白 2/12、`//` 全当注释 1/12、
    `#` 全当注释 1/12、未闭合 `/*` 1/12、结构化忽略凭据位 2/12、值位冒号当键 1/12、
    丢弃尾部结构 1/12、恒等+旧口径 12/12，`never-red: none`；此前「8 条全红」来自路径缺失下
    全部 `_FailedTest` 的计数，已作废）；
    三向探针 38 例现行全部通过（无泄漏、行数稳定、幂等、结构保留），基线 `d60be34` 35 例不合格，
    仅 `code_comprehension`/`call_arg_literal`/`inline_value_then_report` 与基线同为通过
    （前两者是已记边界，后者是刻意保留的边界）。`--cmd` 端到端 8 例全部无残留、行数稳定。
    SKILL.md 同步该口径，`--cmd` 披露文案改为「凭据形态片段与凭据键下的容器叶子被遮蔽」。
    **第 13 轮正式 REVIEW 后的定向整改**（同一轮复核的第三次送审，仍非 G4；裁决 PARTIAL，
    三项 findings 逐条经真实执行复现后修复）：
    ⑬ F1 标记放行不完整：容器扫描遇到 `<redacted:` 就原样追加到下一个 `>`，伪标记
    （`<redacted:SYN-MARK-13>`、`<redacted:13>载荷`）连同秘密原样出站（`v` 不是敏感键，
    后续赋值规则补不上）——改为 `_is_redacted_marker` 严格判定，只放行完整数字标记，
    伪标记按数据标量遮蔽（长度、行数与幂等保持）；
    ⑭ F2 字面量内键头越界：证据包里的测试源码片段把键头写在字符串字面量内部
    （`('{"api_key": { // }\\n …'`），容器扫描不认字面量边界、`//` 又只认真实换行（样例里是
    转义的两个字符），于是越过字面量扫到远处真正的闭括号，把后续条目连元数据（采集行段、
    大小、行数、sha256）整段吞进遮蔽区间——新增 `_enclosing_string`，键头落在同一行闭合
    字面量内时只在字面量内容里递归脱敏（`redact(inner, depth+1)`，深度 8 后整段遮蔽），
    `depth` 贯穿 `_redact_lexical`/`_mask_sensitive_containers`；字面量内容因此按普通文本
    再脱敏（键名也可能被遮），作用范围不越出字面量；
    ⑮ F3 缺真实入口证据：8 例「`--cmd` 端到端」此前是脚本内构造「$ 命令＋输出」再调
    `_redact_with_lines`，不能与真实采集区分——改为写 8 份合成夹具、真实执行
    `bridge_evidence.py --cmd`（桥退出码 0，8/8 条入包），解析生成包逐例核对无残留、行数、条目
    元数据、退出码与披露行；出站 `redact(pack)` 与包内文本逐字节相同；同时纠正「等长标记」
    措辞（实际是记录原值长度的 `<redacted:N>`，不是替换串与原值等长）。
    边界（补充）：字面量内容里出现代码容器时会退化为整段/逐叶子遮蔽，证据可读性下降但不越界；
    纯字符串值若不带凭据键上下文（如测试断言里的第二个实参）仍不遮蔽，属既有边界。
    849 tests OK（第三批再补 2 项）；变异矩阵 14 条用例逐条可红（恢复前缀放行只红伪标记用例、
    关掉字面量边界只红越界用例，`never-red: none`）；三向探针 42 例现行全通过、基线 38 例不合格。

27. **最小化收尾与脱敏子系统冻结（2026-11-11 收尾轮）。** 第 14 轮定向正式 REVIEW
    （台账 `copilot-skill-self-review-20261111`、call `afe4804c9680db6b`、`gpt-6.1-sol`
    默认路由、`model_identity_ok=true`、`remediation` 依据）只裁决第 13 轮遗留的 F1/F2/F3，
    裁决 **PASS**，非阻塞观察 2 条不构成继续复核理由；第 1–12 轮结论不改写，正式 REVIEW
    不等于 G4（本轮无 native dispatch，G4 不适用）。最终代码 849 tests OK；运行时
    `--check` 缺失 0 / 不同 0 / Reviewer same，14 个分发文件 SHA-256 与源码一致，基线更新为
    15 个文件；全新 headless 进程实测 Skill 工具加载成功且正文与新引用（`references/review-ledger.md`）
    一致。据此冻结：① 不再扩展脱敏器理论边界（JSON5/YAML/伪标记/超长间隔等合成形态只记边界）；
    ② 不再为单个新增测试重开正式 REVIEW；③ 不再每轮重发全部历史证据（台账协议的历史重放
    成本记入已知限制，不擅自改协议）；④ 不再做低价值测试扩充；⑤ 不重复建设已有复核机制。
    只有真实安全漏洞、证据损坏、实际运行故障或明确新需求才重新立项。

28. **SOL 决策通道退役（2026-11-12，v6.0.0）。** 活动执行路径不再包含 `gpt-6.1-sol` 调用、
    SOL 作为 CONSULT/PLAN/REVIEW 强制决策节点的机制、等待 SOL 返回的状态门禁，以及仅为该通道
    服务的自动调度/重试/配额代码。`call_gpt.py`、`review_ledger.py`、`reply_protocol.py`
    移入仓库 `legacy/`，不再分发。**不得用其他远程大模型替代 SOL 承担强制决策职责。**
    第 13、16、22–27 条中涉及 SOL 调用、预算与远程 REVIEW 裁决的内容只作历史记录，不再是
    现行执行依据；模型继承（第 11 条）、native 为 opt-in（第 10 条）、G4 fail-closed 继续有效。
    补充（2026-11-12 复核后）：第 15、17–21 条只在「截断证据/代码机器绑定」「PARTIAL 不走
    人肉中转」这些原则上继续有效，其中依赖 SOL 通道、远程预算、`call_gpt.py` 与
    `task_spend_from_audit` 的具体机制已随本条退役；PARTIAL 持续推进由第 30 条以本地派生
    承接，文档现行基线以用户级 `AGENTS.md` 与 ChatGPT 自定义指令 v5.4.0 为准（第 20 条的
    v5.3.2 只作历史）。
    依据：用户 2026-11-12 任务要求与 ChatGPT 自定义指令 v5.4.0 角色边界。

29. **本地治理引擎（`scripts/governance.py`）是唯一状态权威。** schema
    `copilot-governance/v1`、`version=1`；纯本地计算，不导入网络客户端、不调用模型、
    不派发 Agent。状态写入为临时文件 + `fsync` + `os.replace`，`fcntl.flock` 串行化写者，
    `save_seq` 做 CAS。v1/v2 历史状态不被驱动，只能 `legacy-status` 只读查看。
    依据：需要可测试、可离线验证的治理层，且不能把 ZCode 的决策搬到脚本里。

30. **状态机收敛为 RUNNING / PARTIAL / PASS / BLOCKED / CLOSED，PARTIAL 必须持续推进。**
    PARTIAL 不是终点：`drive` 本地派生 `AUTO-C<n>` / `AUTO-R-<id>` / `AUTO-G4` /
    `AUTO-REPLAN` / `AUTO-NEXT` 并继续。禁止以人为轮次、Token、内部费用、等待远程模型、
    重复评审、内部状态流转、子 Agent PARTIAL、首次方案失败或普通测试失败作为停止理由。
    `MAX_DRIVE_STEPS=32` 只是防死循环的本地保护：超限返回内部错误（退出码 12）并保留状态，
    不是 BLOCKED/PASS。只有缺授权、缺用户决策、缺资源或真实外部限制才允许 `block`。
    依据：用户要求“PARTIAL 不是任务结束状态”，且不能出现隐藏的审批门。

31. **CONSULT / PLAN / REVIEW 重新定位为本地工作模式。** CONSULT 由主代理本地分析，
    结论只作审计；PLAN 由 ZCode 决定，Copilot 只登记与校验（拒绝依赖环、计划漂移）；
    正式 REVIEW 仅在用户明确授权（`authorize-review --authorized-by user`）时登记，授权在
    同一任务合同内持续，不构成普通开发前置门禁，也不能替代 G4。没有授权时不得伪造正式
    REVIEW，也不得用自检冒充。依据：v5.4.0 的角色边界与“简单任务不强制经过正式 REVIEW”。

32. **Native Bridge v2 与 G4 宿主记录重核。** 信封为 `copilot-native-dispatch/v2`、
    `copilot-native-result/v2`、`copilot-native-review/v2`；v1 信封显式退役。派发绑定
    task / contract / plan / iteration，工作项 id 与幂等键确定性派生。`g4_eligible` 由
    `native_agent.py` 按宿主 metadata/rollout 计算，Reviewer 不能自述；`ingest` 回填 G4
    复核前重新读取宿主记录核对（Profile、Agent/Child Session、outputFile、工具调用计数、
    只读命令），任何不符都拒绝。G4 还要求 `verdict=pass`、无 blocking、`unverified`/
    `changed_files` 为空、目标摘要等于当前 `final_evidence_digest`。依据：保留高风险门禁的
    可信度，同时不把“模型自述”当证据。

33. **历史材料只读保留，退役不等于删除。** 历史审计 JSONL、REVIEW 台账、任务状态、证据与
    SHA-256 原路径保留；v5 SOL 角色/协议文档加历史横幅；`legacy/` 保存旧实现与 853 项历史
    回归测试。不得为了让检索结果里不再出现 SOL 而删除历史证据。依据：用户明确要求保留历史
    可读性与版本可追溯性。

34. **运行时分发范围更新。** 分发 `SKILL.md`、`scripts/**/*.py`、`references/**/*.md`；
    `legacy/`、`tests/`、`docs/`、`manifests/`、`scripts-sync/`、`README.md`、`AGENTS.md`
    与工作区 Profile 不进入运行时。退役脚本不进入分发清单。依据：第 2 条分发边界在 v6
    的延续；阶段九起旧 Reviewer 全局 Profile 不再分发。

35. **v6.1 复核收敛与自主推进优化（2026-11-13）。** 基于最近两个真实任务（某广告平台 6 轮、
    honor 7 次 G4 尝试）的复盘，确认主要浪费不是 Reviewer 判断质量，而是复核机制本身：
    只读白名单过窄导致 Reviewer 自己作废自己（`sed -n`/`for` 循环被判越界）、要求自报命令与
    文件并逐字比对、每条复核都重新读全部证据、合同修订在 BLOCKED 下被拒导致阻塞往返、
    已终结工作项无法在修复后重新验证。v6.1 的处理：

    - **只读策略按“实际写风险”放宽**：新增 `sed -n`、只读 awk、`echo/printf/jq/file/xxd/
      strings/tree/du/test/date`、`unzip -l`、`zipinfo`、`aapt/aapt2 dump`、`apksigner verify`、
      `javap` 与单层字面量 `for` 循环；`sed -i`/`w`/`e`、awk `>`/`|`/`system(`、`date -s`、
      `tree -o`、`unzip -d`、`aapt2 link`、`apksigner sign` 仍然失败关闭。
    - **命令与文件由宿主记录派生**：`native_agent.py` 从 rollout 取实际 Bash 命令与读取路径，
      Reviewer 不再需要手工复述；自报与实际不一致只记录 `declared_files_unverified`，不再
      让整轮复核作废。实际命令仍逐条只读校验，G4 仍要求实际访问证据文件。
    - **增量复核**：首次完整复核 PASS 且记录带覆盖快照后，`--based-on` 只复核基线之后
      新增/变更的证据；条件、合同或其他工作项变化一律拒绝增量，要求完整复核。收口时
      `governance` 重算覆盖，fail-closed。
    - **修复后重验**：新增 `rerun` 把已终结工作项重开为 `pending`，旧结果保留在
      `rerun_history`；不再需要新建语义重复的工作项绕过 `work_item_terminal`。
    - **合同源漂移改为非阻断提醒**：`start`/`contract --amend` 记录源文件路径与摘要，
      文件被改动时只在 `status`/`evaluate.warnings` 提示，不改变阶段与门禁；BLOCKED 下
      允许修订合同（阻塞不因此解除）。
    - **复核输出容错**：宿主输出允许单个 ```json 围栏（多对象/多围栏仍拒绝）；`--input`
      改为可选交叉核对，结论只以宿主 `outputFile` 为准。
    - **独立复核后的加固**：只读检查补齐 GNU 选项缩写与附值绕过（`sed -ni`/`--in-pl`/
      `--fil=`、awk `--fil=`/`-p`/`-o`/`-d`/`system<TAB>(`、`date -sX`/位置参数、
      `xxd` 第二位置参数、`file -C`）；`date -I[FMT]`/`--iso-8601[=FMT]` 的可选参数只能
      紧贴，绝不消费下一个 token（否则 `date -I 010100002020` 会跳过位置参数）；awk 管道
      检测覆盖 gawk 的 `|& getline`，print 参数里的 `||` 与 `>=` 按逻辑/比较运算放行；
      覆盖快照纳入证据归档状态，避免“归档证据 + 工作项变化”以空清单通过增量复核；ingest
      重新解析宿主 `outputFile`，信封与原文的 verdict/findings/unverified/changed_files
      不一致即拒绝（`host_*_changed`）。

    依据：用户要求 Copilot 成为“保证大目标不偏航”的轻量机制，而不是反复评审、反复修复、
    频繁打断的流程管理器；同时明确不得降低安全门禁、不得为减少轮次掩盖缺陷。上述改动只
    减少重复劳动与无效作废，未放宽 G1–G4、证据完整性、宿主记录或 fail-closed 语义。

36. **v6.2 实战复盘收敛（2026-11-13）。** 基于 5 个真实任务（v6.1 自升级、某应用、
    某广告变现项目（ECPM）、某插屏广告项目、某投放链路 激励）的只读台账复盘，只修有证据的问题：

    - **只读复核策略的真实盲区**：`_is_readonly_prefix` 按整段字符串匹配，绝对路径
      可执行文件（`/media/.../build-tools/36.0.0/aapt2 dump ...`）被误拒——改为对
      `aapt`/`aapt2`/`apksigner`/`dexdump`/`javap` 归一化第一个 token，并要求 realpath
      不在被复核工作区内（工作区根取当前目录最近的 `.git` 祖先；只比 cwd 时，Reviewer
      在仓库子目录取证会让仓库根的同名二进制通过）。相对路径可执行文件与通用命令绝对
      路径继续拒绝：第一版按任意 basename 归一化会让 `/tmp/evil/cat`、`./cat` 冒充白
      名单命令（只读性无法证明）。
      `unzip` 只允许 `-l/-v/-t/-Z`，无法检查 APK 内 dex/资源——允许 `-p`/`-c`（只写
      stdout）；拒绝 `-P`/`-I`/`-O`（取值选项跨实现/版本行为不一致，模式扫描看到的
      argv 可能不等于实际执行）、非 zipinfo 模式的 `-T`（改写归档时间戳）与 `-d`；
      `-x`（排除列表在下个选项处结束）与 `unzip -Z -T`（只格式化日期）予以允许。
      工作区包含判定用 `commonpath`，并同时检查未解析符号链接的字面路径（工作区内链接
      指向外部时 realpath 在工作区外，但链接由被复核内容控制）。
      未加引号的通配符一律拒绝，导致 honor 第 2/3 轮 G4 被自己作废——改为只对没有输出
      位置参数、也没有写/执行选项的只读族放行；`file -C`、`rg --pre`、`git grep --textconv`
      可被以 `-` 开头的文件名注入，故 `file`/`rg`/`git grep`/`unzip` 与
      `sort -o`/`uniq`/`xxd`/`sed`/`awk`/`find` 仍要求加引号。写变体继续失败关闭。
    - **G4 诊断**：`native_review_stale` 只输出“复核 A12 不可用”，无法判断是条件、工作项
      还是证据变化导致过期——用复核记录里的覆盖快照与当前状态比对，列出新增/变更/移除项；
      合同指纹不一致单独说明需要完整复核。判定逻辑不变，只改原因文案。
    - **迭代生命周期**：`begin_iteration` 不结束上一轮、`close_task` 不结束当前迭代，审计里
      出现已 CLOSED 任务仍带 RUNNING 迭代。改为开新轮时把上一轮标 `ENDED`，收口时标 `CLOSED`；
      `reopen` 另开一条新迭代承接后续工作，保持已收口迭代为 `CLOSED`（不改写历史）。
    - **证据卫生提醒**：重复登记同一文件、不同 id 内容相同、临时目录证据、`evidence/`
      下未登记文件在 `closure-check` 给出非阻断提醒；`evidence --add` 幂等时明确说“未新增”。
      提醒不进入四门原因，避免为了整洁而阻断真实任务。
    - **只读交付清单**：新增 `handoff`，用 `git --no-optional-locks status/rev-list` 汇总
      已暂存、未暂存与未跟踪文件分类，并列出任务阶段与证据统计。不做文件管理、不自动提交、
      不删除、不改写 `.gitignore`；清单不构成提交授权。

    依据：用户要求只修已证实的高价值问题，保持 Copilot 轻量，不放宽高风险门禁，也不以
    版本号为目标。第一轮独立只读复核发现路径归一化过宽（同名二进制冒充）、通配符展开可
    注入 `-C`/`--textconv`、`unzip -P` 误判等 6 类问题；第二轮发现工作区只比 cwd、
    `unzip -T`/`-I`/`-O`、对 `-x` 过度拒绝、`--capture-cmd` 恢复提示不可行；第三轮抽查
    确认修复生效，并修 `commonpath` 根边界、符号链接字面路径、`unzip -Z -T` 误拒与
    capture 用例断言目标，均已补测试。
    真实验证：7 份有效复核信封（152 条命令）+ 1 份被拒的无效尝试（32 条）重放 0 拒绝，
    活动 166 + 历史 853 测试通过；未在真实 GUI 会话中验证运行时加载，未重跑完整 G4 链路。

37. **v6.3 Reviewer 多轮评审根因收敛（2026-11-14）。** 基于 10 个真实任务（某广告策略项目 7 轮
    复核 0 份入库、某广告项目 7 次 G4 尝试、某复核专项 4 次正式 REVIEW、gromore/腾讯/某投放链路/
    usb-debug/某性能优化项目/splash）的台账与复核信封复盘。结论：返工主要来自机制，不是
    Reviewer 判断质量；不降低标准、不设硬轮次上限、不放宽 G1–G4。处理：

    - **只读策略补真实缺口**：加入真实复核用过但被误拒的只读命令（`git rev-list`、
      `git cat-file`、`paste` 等）与一组只读 git/文本检查工具；同时补齐危险长选项缩写拒绝
      （`--output`/`--ext-diff`/`--textconv`/`--open-files-in-pager`/`--filters`），
      保证放宽放行面不引入写/执行路径。`--text` 精确放行、`--textc` 仍拒绝。
      顶层 `&&` 与 `;`/`|` 同等处理（两侧各自过只读校验；裸 `&`、`||` 仍拒绝）；
      通配符含 `/` 时对 `sed`/`awk`/`find` 放行（展开结果仍带 `/`，不会变成 `-` 开头的
      选项，写操作另有 `sed -i`/`awk print >`/`find -delete` 参数校验），`uniq`/`sort -o`/
      `xxd` 仍要求引号。
    - **解析与证据覆盖**：围栏 JSON 容忍真实变体（大小写、无换行、CRLF、前后说明），
      仍拒绝多对象；`cd <dir>;`、`cd <dir> &&` 与 `git -C <dir>` 后的相对路径解析到
      实际目录，修复“读到了却判 `review_file_not_inspected`”的假阴性，而不是放宽
      “必须访问证据”的要求。
    - **finding 一次说清**：可选 `id`/`root_cause`/`category`/`related`/`reproduce`/`status`
      进入复核记录；同轮重复 ID 或完全相同四元组拒绝，强制按根因合并。Reviewer Profile
      明确首轮一次看全、后续只复用 ID 验证变化、已关闭问题无新证据不重报、PASS 即停、
      每轮新会话。
    - **减少无效轮次**：新增 `preflight-commands`（派发前静态校验命令清单，失败 exit=2）
      与 `review-context`（绑定值/证据/漂移/上轮 findings/建议 scope）。它们只减少“本来
      可以避免的作废”，不改变 ingest 的最终校验。
    - **可观测性**：ingest 写 `native_result_ingested`/`native_review_ingested` 审计事件；
      被拒信封（含生成阶段，如输出漏绑定字段或命令被拒）落 `review-attempts.jsonl`（只记
      错误码与绑定值，带 `work_item_id`/`execution_result_sha256` 归因）；`closure-check`
      提示执行证据漂移；新增 `review-metrics` 输出有效轮次、首轮 finding、重复 finding、
      无效信封、重复命令/文件、证据包字符数与首轮到 PASS 耗时，正式 REVIEW/G4/原生复核
      分别计数。

    依据：用户要求“减少无效评审而不是减少必要评审；减少重复劳动而不是减少缺陷发现”。
    真实回放：11 份复核信封的 298 条唯一命令在 v6.2/v6.3 均 0 拒绝；宿主保留的 1 份真实
    Reviewer rollout（120 条唯一 Bash 命令）在 v6.2 下 1 条被拒，v6.3 下 0 拒绝。活动
    192 + 历史 853 测试通过。真实 e2e（`/tmp/v63-e2e`，risk=high）走通 dispatch→execution→
    4 轮真实复核→G4→ingest→CLOSED，第 4 轮 18 次真实工具调用全部通过只读复查；过程中
    复现并修复了“生成阶段被拒未入 attempts”的观测缺口，并在 Reviewer Profile 明确未加引号的
    `$`（`$?`/`$VAR`）与解释器单行命令会被拒。未验证：GUI 新会话运行时加载（本会话
    `profileSnapshot` 仍是启动期缓存版本）、生产高风险任务重跑。

38. **v6.4 质量保障精简（2026-11-14）。** 基于《测试体系与独立复核机制过度设计专项审计
    报告》的真实任务证据，只处理三项已证实的 P1 问题，不增加质量保障层、不删除历史测试、
    不降低 G1–G4：

    - **BLOCKED 受控写入**：BLOCKED 只阻止收口和改变范围/授权的动作。允许 `record`、
      `rerun`、`evidence --add`、`criterion`、`report`、`judgment`、额外 `block`，以及
      已授权的 `authorize-review` / `formal-review`（含 amendment）；这些写入不解除阻塞、
      不改变合同/授权，`close` 仍拒绝未解除的阻塞。`plan`、`decide`、`evidence --drop`
      继续拒绝；`contract --amend` 保持独立语义。依据：某性能优化项目 4 次、某广告项目 4 次
      `unblock → 登记 → block` 循环，均非安全需要。
    - **复核顺序与 PASS 收口**：最终 G4 复核必须在完成条件核销、证据登记完整、目标摘要
      稳定之后进行；`AUTO-G4` 工作单要求先读 `review-context` 的 warnings/scope_reason。
      PASS 后 minor/info 记录为 findings/residual_risks，不修改已通过证据重开完整复核；
      后续实质变化仍必须重新判断原 PASS 是否覆盖新快照，G4 继续绑定 `final_evidence_digest`。
      依据：某广告策略项目 在 PASS 后为 minor/info 修改证据并再次完整复核（13 条重复命令）；
      v6.3 e2e 第 1 轮因条件未核销而 stale。
    - **正式 REVIEW amendment**：正式 REVIEW 结论只登记一次；非实质修订用
      `--amend <review_id> --reason` 追加，目标摘要变化时拒绝，必须用
      `--supersedes <review_id>` 登记新结论；原记录、授权快照与 verdict 不被覆盖。
      `review-metrics` 分别统计 `formal_reviews_total`、`formal_review_amendments_total`、
      `superseded_formal_reviews_total`、`active_formal_reviews_total`。依据：某复核专项
      4 次 pass，v2/v3 只改证据引用/口径，结论未变。

    不变：G1–G4 fail-closed、Reviewer 独立性/只读、宿主记录重核、证据 SHA 与目标摘要绑定、
    正式 REVIEW 用户授权、无远程决策节点、无人工轮次/Token/费用停止条件。活动测试新增
    `tests/test_v64_convergence.py`；历史测试仅在共享库/发布需要时运行，不删除。

39. **G4 复核快照绑定完整性（2026-11-14，v6.4 补强）。** 原实现的 `target_sha256` 由
    `native_agent.py review` 在生成信封时按当前状态计算，`_gate_review` 只比较复核记录的
    target 与当前摘要；宿主记录虽然校验了 Agent/Child Session、工具调用与输出原文，却没有
    把 Reviewer 会话开始时间、prompt 与派发时的内容快照绑定。因此在状态变化后，旧 Reviewer
    输出理论上可以被重新封装成新 target 的“有效”结论。处理：

    - **派发前 attempt**：`review-context --create-attempt` 在条件全部核销、执行证据无漂移
      时创建不可变 `review_attempt`，冻结 task/contract/plan/dispatch/work item/execution、
      `final_evidence_digest`、条件摘要与文件证据内容摘要；返回 `review_attempt_id` 供写入
      Reviewer prompt。未核销/漂移/无需重审时拒绝创建。
    - **信封绑定**：`review --attempt <id>` 要求 attempt 属于本任务、未消费、绑定与当前执行
      一致、目标仍是当前摘要；宿主 `metadata.createdAt` 不早于 attempt 且 `prompt` 包含
      attempt id。旧会话不能冒充新 attempt，旧 attempt 不能套到新派发。
    - **ingest 一次性消费**：`copilot_auto.py ingest` 重新核对 metadata/rollout 与 attempt，
      在同一份状态写入中把 attempt 消费给该 `result_sha256` 并记录 Reviewer 会话；被拒的
      attempt 不消费，修正后可重试，已消费的 attempt 不能重放另一份结果。
    - **G4 收口**：要求 attempt 存在、已消费、会话一致、`target = attempt 快照 = 当前
      final_evidence_digest`，并重新核对 attempt 冻结的文件证据内容；任何不一致 fail-closed。
    - **不改边界**：不增加新的质量层、不降低 G1–G4、不放宽 Reviewer 只读/独立性；不改变
      正式 REVIEW 的 opt-in 语义。活动测试新增 `tests/test_snapshot_binding.py` 覆盖 S0
      PASS、S0→S1 代码/证据/合同变化、会话不匹配、attempt 重放、旧输出重封装、复核期间
      文件漂移、新快照新建 attempt、失败重试与幂等回填。

    残余边界：宿主 metadata/rollout 与状态文件不是密码学签名；能改写本机文件的人仍可伪造。
    attempt 冻结登记证据文件，不覆盖未登记为证据的任意工作区代码；后者仍需 G2 重读与流程
    约束发现。

40. **G2 完整代码范围与真实宿主 Session 绑定（2026-11-14，v6.4 最终安全验收）。**
    审计确认 v6.4 的 attempt 只冻结已登记证据，`final_evidence_digest` 不包含未登记源码；
    真实宿主 metadata 已提供 `createdAt`/`prompt`/`workspaceRoot`，但此前未把
    `workspaceRoot` 与 attempt 代码根绑定。处理：

    - 新增 `scripts/code_scope.py`：由宿主用 `git status --porcelain=v1 -z` 生成代码范围
      快照，覆盖 tracked 修改、untracked、删除、重命名，逐文件记录路径/状态/SHA-256；
      `.gitignore` 排除构建输出，治理临时目录/缓存额外排除，已登记证据由证据快照单独绑定。
    - `review-context --create-attempt --workspace <repo>` 把代码快照写入不可变 attempt；
      高风险任务在非 git 工作区拒绝创建；workspace 还必须与任务证据所属 git 仓库一致。
      `--base <任务开始 commit>` 可把已提交的任务代码纳入范围；默认比较工作区与 HEAD。
      `review --attempt` 与 ingest/G4 都重算代码快照，任何未登记源码、未跟踪文件、删除/
      重命名变化按 `native_review_code_scope_drift` 失败关闭；G2 使用与 G4 相同的合格
      复核/attempt，并检查其代码快照。attempt 不能绑定 rerun 前的旧 execution：execution
      必须是该工作项最近一次结果，且 summary/result 与当前 action.result 一致。
    - 宿主 metadata 的 `workspaceRoot` 必须等于 attempt 代码根；`prompt` 必须包含
      attempt id；`createdAt` 必须晚于 attempt。真实 ZCode Reviewer 探针已验证这些字段
      存在，并走通 attempt→Reviewer→review 信封→ingest→G4/closure。
    - 增量复核只在代码范围未变化时可用；源码变化必须完整复核，避免“只复核新证据”掩盖
      未审查的代码变更。
    - 判别测试覆盖：已登记源码、未登记源码、新增、删除、重命名、build 输出、Reviewer
      期间源码变化、新快照重新派发、旧会话/工作区不匹配、attempt 重放与旧输出重封装。

    边界：这是宿主生成的快照一致性证明，不是对 Reviewer 每个字节读取行为的密码学证明；
    Reviewer 的实际读取仍由 rollout 的 Read/Bash 记录与 `files_inspected` 体现。宿主记录
    与状态文件仍可被有本机写权限的人伪造；`code_scope` 排除已登记证据，未登记的业务
    配置/构建产物是否属于源码由 `.gitignore` 与任务范围决定。符号链接只哈希链接目标文本，
    不跟随哈希仓库外目标内容；非 UTF-8 路径按 Python 解码结果处理；任务若把改动提交到
    多个 commit，调用方需用 `--base` 指定任务开始 commit，否则只能覆盖工作区相对 HEAD 的
    变更。

41. **G4 影子取证与工作区只读 Profile（2026-11-15，阶段四，未正式切换）。**
    新取证器先以影子模式接入，正式 G4 放行仍由旧路径计算：

    - `copilot_auto._ingest_review` 在正式 attempt 消费前调用 `g4_shadow.build`；影子只写
      `state.g4_attestations`，不写 consume marker、不改变 `native_reviews`/`g4_eligible`/
      退出码。影子失败保留 `error.code/detail`，不伪装为成功，也不能阻断或放宽旧 G4。
    - 影子记录与复核在同一次状态写入中落盘；按确定性 `shadow_id` 幂等去重。正式 attempt
      消费仍只由现有 ingest 完成，影子不提前消费、不重复消费。影子在正式 G4 宿主复核
      之前运行，expected_target 取当前 `final_evidence_digest(state)`，不复用 attempt
      自身摘要；任何取证异常由 shadow 顶层兜底成失败记录，`g4_attestations` 类型损坏
      修复为新列表并记 history `g4_shadow_field_repaired`，不得反向阻断正式复核。
    - 工作区级 `.zcode/agents/reviewer.md` 是新的只读 Profile：tools 精确
      `Read/Grep/Glob`，disallowed 含 `Write/Edit/Bash` 与 Agent/Task，无 MCP、无
      bypass、`injectAgentsMd=false`。它不进入 `scripts-sync` 分发范围；旧
      `agents/reviewer.md` 在正式切换前保留，不能被删除或覆盖。
    - `g4_attest` 独立重算 `code_scope` 的规范化 digest；`kind=other` 必须是
      `git submodule status` 列出的已检出 submodule（含 `.git`），否则拒绝。增量复核在
      影子层额外要求基线记录可用（PASS、g4_eligible、attempt 已消费、coverage 非空）。
    - 真实 ZCode 会话已验证新 Profile 由宿主加载；影子用 SQLite `part`/`tool_usage` 取证，
      在子会话 rollout 已被清理时仍可给出 eligible=true。旧正式 G4 依赖 rollout 派生工具
      调用，子会话 rollout 常被清理，因此当前无法用真实会话产出旧 G4 `eligible=true`；
      这是影子记录出现 `new_looser` 的唯一已解释原因，不是新门禁放宽。
    - **Bash 白名单退役条件**：只有在正式 G4 切换到新取证器、工作区 Profile 成为唯一
      Reviewer Profile、且旧 `agents/reviewer.md` 不再被派发后，才可删除
      `native_bridge` 的 Reviewer Bash 白名单与 `native_agent` 的 Bash 工具许可。
      阶段九已满足条件并执行删除（见第 46 条）。
    - **未解决**：执行信封没有 `exit_code` 字段，命令退出码未绑定；历史已入账 review
      不回填影子（幂等早退在取证之前，避免对已消费 attempt 重新取证）；旧/新 Profile
      输出契约（是否允许 JSON 外短前言）需在正式切换时统一。
42. **真实测试执行证据与正式切换前置条件（2026-11-15，阶段五，未切换）。**
    退出码只来自 ZCode 宿主 SQLite：`tool_usage.exit_code/status/started_at/
    completed_at/trace_id/turn_id` 与 `part` 同 `callID` 的 `state.input.command`。
    新增 `scripts/test_execution.py`：

    - execution 信封可选 `test_commands` / `test_artifacts` / `code_scope_sha256`；
      `build_execution` 采集工作区快照，`validate_execution_result` 校验 artifact 属于本次
      证据且摘要合法。测试命令必须逐字匹配 executor child session 的 Bash 记录，命令
      `completed` 且 `exit_code=0` 才 `verified`；非 0 为 `failed`，缺 DB/字段为
      `unverified`。产物必须在 execution evidence 与 attempt evidence_snapshot 中 SHA
      一致，且 execution 与 attempt 的 code_scope 必须相等。
    - execution 信封持久化 `executor_metadata_path`；取证器核对 metadata 的
      agentId/childSessionId/parentSessionId/status、metadataFile 路径一致、
      profileId/profileSnapshot 一致且非 reviewer、metadata 工作区与 attempt 一致
      （metadataFile 指向他处、profile 不符、工作区不符为 failed；metadataFile 或
      工作区字段缺失为 unverified），核对宿主 `session` 行的 parent/task_type/trace，并要求调用时间
      落在 metadata 会话窗口内、早于 attempt。这是同源自洽校验，可发现替换/错配/越界，
      但不能证明会话确属本任务；正式接入前需把 Executor prompt 与任务/attempt 绑定。
    - 新 G4 影子在 `test_execution` 非 `verified` 时判不合格；不能用模型自述的“测试通过”
      替代退出码或产物。`verified` 只证明“某条匹配命令在该会话 completed 且 exit 0、
      声明的产物三方 SHA 一致”，不证明测试充分性或产物由该命令生成。测试执行到
      execution 信封生成之间的代码变化无宿主时间戳可证，只作为明确 limitation。
    - 增量基线重放读取持久化 attestation、attempt、target/code_scope/verdict/session/
      coverage，并重算当前变化集；变化证据必须逐条列入 manifest（允许超集、禁止未知
      id），无任何变化时拒绝增量（`incremental_without_change`），代码/其他工作项/
      条件有变化即拒绝；被复核工作项自身的 action 变化按 `native_bridge` 规则放行。
      基线 attestation 必须带 `target_source=state`，用信封自报 target 的记录不能当
      增量基线；该字段随影子摘要持久化，旧记录（无字段）需重新完整复核一次生成新基线。
      基线 attempt 必须已被正式消费：未消费时影子 attestation 不得补发信任，直接拒绝
      并要求完整复核；因此正式 G4 rollout 不可用期间不会产生新的正式增量链。
    - `code_scope.snapshot_digest` 是唯一快照摘要实现；`capture_code_snapshot` 与
      `g4_attest` 共用。`kind=other` 必须是 submodule status 中的已检出目录。
    - 影子差异记录 old/new verdict、reason、agreement、difference_category、
      evidence_summary、old_reason_source、old_host_reproducible；旧 G4 仅因
      rollout 缺失、或旧 Reviewer 宿主 metadata 已不可复查而拒绝的样本归为
      `incomparable`，不误判为 new_looser。
    - **正式切换前置**：正式 G4 工具调用来源必须脱离短期 rollout；新 Profile 必须成为
      唯一 Reviewer 派发 Profile；test_execution、attestation、增量重放接入正式 ingest；
      旧/新输出契约统一。切换需单独授权，清单见 `docs/G4-SWITCH-CHECKLIST.md`。


43. **宿主持久化取证、Executor 绑定与测试证据分层（2026-11-15，阶段六，未切换）。**
    - Reviewer 最终输出以宿主 `message/part` 为持久来源：取最后一条非空 assistant
      消息并按 part 顺序拼接 text；真实会话与 `outputFile` 字节一致。outputFile 存在
      时两者必须一致，缺失时回退 DB 并标注 `output_source=db.message.part`，都没有则
      `host_output_missing` 失败关闭。rollout 只在存在时作辅助核对；缺失时
      `build_review` 用 DB 模型/调用生成信封，但追加 `review_rollout_missing` 使旧 G4
      保持不合格（不修改正式放行逻辑）。
    - Executor 新鲜绑定：主代理在启动执行方前创建 `execution_bindings`（task/work_item/
      dispatch/workspace/预期命令/nonce/created_at）；execution 信封携带 binding；
      bridge 校验存在/未消费/任务/工作项/命令/工作区；ingest 一次性消费到 result_sha；
      `test_execution` 要求 prompt 逐字含 nonce、session 晚于 binding、binding 消费给
      本结果；高风险任务生成执行信封时强制要求 binding。旧 completed 会话不能冒充
      本轮执行方（影子/新 G4 取证；正式 ingest/G4 收口尚未接入，见第 43 条末段）。
    - 测试证据四级：`command_execution_verified`、`expected_test_verified`（命令来自
      binding 的预先声明）、`test_result_verified`（JUnit XML 的 tests/failures/errors/
      skipped；要求 testcase 与 passed>0，失败子元素即使无属性也算失败）、
      `artifact_integrity_verified`（execution/attempt/当前文件三方 SHA）。
      `layers_required` 逐层记录；只要求任务实际声明的层级；`verified` 不等于测试质量
      或产物由命令生成。
    - `code_scope` 递归记录 submodule HEAD 与脏工作区内容（tracked/untracked/删除/
      重命名/嵌套），纳入摘要；status 非零、嵌套读取失败、未初始化、真实路径越界时
      快照不可用（fail-closed）。摘要公式扩展
      会使阶段五及更早快照失效，需重新取证。
    - 正式切换前置更新：新 G4 输出/模型/调用已不依赖 rollout；仍缺正式接入、旧
      Reviewer/Pash 白名单退役、目标版本 T4 与真实生产演练。切换需单独授权。


44. **候选 G4 闭环、原始输出持久化与统一解析（2026-11-15，阶段七，未切换）。**
    - 候选链在现有 ingest 内闭环：shadow attested + 新 G4 eligible + TE verified +
      binding 消费给该 execution + attempt 未被其他结果消费 + 原始输出 SHA 一致，
      才写 `candidate_consumed_by_result_sha256`；候选字段与正式 `g4_eligible`/正式
      消费隔离，正式放行逻辑不变。重复 ingest 按结果 SHA 幂等；不同结果复用同一
      attempt/binding 被拒绝。
    - Reviewer 原始输出以字节保存到 `<task_dir>/review-outputs/<sha>.txt`（原子写、
      回读校验、纳入治理排除），attestation 记录路径/SHA/字节/来源；`verify_stored`
      可在宿主 Session 被清理后仅凭持久化文件复核，不重读 DB/metadata。
    - 输出解析统一为 `review-json/v2`：整段 JSON 或唯一围栏且围栏外仅空白；多围栏、
      围栏外叙述、重复键、非对象 fail-closed；不做文案修正。旧“叙述容忍”是明确
      版本边界，不再保留两套规则。
    - `code_scope` 递归未声明 submodule 的嵌套 Git 仓库（`.git` 目录或文件），记录
      HEAD 与脏工作区并纳入摘要；submodule/嵌套仓库内部也扫描被 `.gitignore` 忽略的
      仓库；深度/数量超限或越界一律 fail-closed（不静默截断）。
    - 候选与宿主原文的比对对象是**原始信封字段**（verdict 仅小写，其余 canonical
      JSON），不是 `validate_review_result` 重建后的结构；否则 findings 补键与
      verdict 小写会把合法复核误判为不一致。
    - 原子性：复核路径候选标记/attestation/正式消费同一次原子 `save_state`；执行路径
      证据/工作项回填/`native_results`/binding 消费也合并为一次保存。故障注入验证
      保存失败不产生部分消费。T4 隔离矩阵覆盖 20 个场景，真实 ZCode e2e 通过（早于
      最终候选比对修复，切换验收需重跑）。
    - **正式切换仍待授权**：候选 eligibility 不等于正式 G4 PASS；正式链替换、旧
      Profile/Bash 白名单退役与 binding/TE 接入正式收口需用户单独批准。


45. **合同冻结测试要求与切换准入演练（2026-11-15，阶段八，未切换）。**
    - 测试要求属于合同：`start_state`/`amend_contract` 的 `test_policy` 进入
      `contract_sha256` 指纹；binding 从合同派生命令与 require 层，调用方只能加严。
      合同要求的测试命令、结构化报告与产物在执行前确定，执行后不可由 Executor、
      Reviewer 或调用方关闭；篡改 binding 降低要求会被 bridge 拒绝。
    - 合同显式不要求测试时，`test_execution` 返回 `not_applicable`；影子/候选只在
      当前合同有 captured 策略且 required=false、binding 的 `contract_sha256`
      等于当前合同、策略/报告/产物与当前合同一致时接受，避免把无测试任务判成
      “已验证”，也避免为普通任务强加测试。amend 后旧 binding 的 N/A 失效。
    - E2E 暴露的 `_gate_criteria` 合同指纹漏带 `test_policy` 已修复：带策略任务
      不会因四门重算而误判合同漂移，也不会误派生空工作项。
    - 测试产物除三方 SHA 外还要求 mtime 晚于本轮测试命令启动：旧报告即使
      SHA 未变也判 `test_artifact_stale`，避免用历史结果冒充本轮测试。
    - 最终源码真实 E2E（干净状态、中性 prompt、无手工改状态）覆盖 binding →
      执行 → attempt → 原生只读 Reviewer → attestation → 影子/候选 → 消费 →
      closure；F1 修复在真实 findings 上生效。真实模型均输出小写 `pass`，大写
      归一化仍由真实 bridge 归一化的定向用例覆盖。
    - 复核后加固：CLI 可写 `test_policy`；影子层与候选共用
      `contract_no_test_binding` 接受合同 N/A；bridge 逐项比对策略/报告/产物；
      合同策略存在时 normal 也要求 binding；TE 要求合同路径在 workspace 内；
      `verify_stored` 对新记录比对 findings id/severity（旧记录缺摘要时只核对
      raw 并记 limitation）。
    - **正式切换仍待授权**：本阶段只形成准入结论；不改正式 G4 放行逻辑，不删旧
      Reviewer/Bash 白名单，不同步运行时。


57. **v7.0.0：退役原生多轮 Reviewer，恢复 SOL 零工具单轮复核（2026-11-17，用户决策）。**
    **历史条目**：本条记录 v7.0.0 状态；当前有效的是文件后部同编号的 v8.4.0 条目。
    依据：用户《Copilot Reviewer 退役与 SOL 零工具单轮复核恢复》任务书；本机既有 CPA
    `127` 通道与 `gpt-6.1-sol` 路由实测可用（`/v1/models` 返回该 ID）；`legacy/call_gpt.py`
    的零工具与身份校验实现；v6.12.0 工作区与测试基线。
    - **唯一普通复核通道**：`scripts/sol_review.py` + `copilot_dispatch.py sol-review`。
      复用既有本机 CPA `127` 出口与 `gpt-6.1-sol`（`reasoning.effort=high`），不新增
      Provider、账户、密钥或付费方案；凭据按环境变量 → `~/.reasonix/.env` → ZCode
      `provider_config.json` 的既有链读取，只用于请求，不回显、不写日志。
    - **零工具是能力级约束**：请求体不包含 `tools`/`functions`/`parallel_tool_calls` 等
      工具定义，显式 `tool_choice="none"`；上游只要返回 `message`/`reasoning` 之外的
      output 条目即按安全事件拒绝（退出码 5），不代执行。
    - **单轮**：一次调用只发一次 HTTP 请求；同一材料摘要再次调用直接复用已有结论；再次
      复核必须 `--force --trigger <user-request|scope-changed|new-risk|materials-omitted>
      --reason ...`。超时、429、网络、截断、格式、模型身份不符都如实记录后退出，不自动
      重试、不换 Provider、不派原生 Reviewer 顶替，也不阻断主代理继续开发。
    - **输出消费**：`copilot-sol-review/v1`（verdict + findings + unverified）；
      PASS 与 blocking/major/未验证项冲突时降级 PARTIAL；findings 以 `advisory` 进入
      Finding 台账，主代理修复并定向验证，误报可用 `finding --status dropped --note`
      驳回；G4 的 `authoritative` findings 仍不可被执行方驳回。
    - **Reviewer 退役**：`create_review_attempt`、`native_agent.py review`、
      `review-context` 与原生复核 ingest 对 `risk!=high` 返回 `native_review_retired`；
      `review-admission` 改为 SOL 建议（not_needed/optional/recommended）；普通任务的
      `review_stops`/多轮回调不再参与。G4 链路（attempt/attest/shadow/test_execution）保留。
    - **G4 边界不变**：SOL 没有工具、不能核验宿主权限，不能替代 G4；高风险 G4 仍要求内置
      精确只读载体，当前宿主没有，继续 BLOCKED。`sol_reviews` 与 `native_reviews` 严格分开，
      SOL 记录不会产生 `g4_eligible`。
    - **未放宽**：G1–G4、fail-closed、证据/代码范围绑定、PWW 接受、授权与安全边界不变；
      SOL 结论只是建议，工程执行与技术决策仍由 ZCode 主代理承担。

58. **v8.0.0：正式退役 G4 原生只读复核，统一由 SOL 承接独立审查（2026-11-17，用户决策）。**
    依据：用户《Copilot G4 正式退役与 SOL 零工具复核统一》任务书；v7.0.0 基线
    （`873112d`）与宿主 ZCode 3.18.2 始终没有内置精确只读载体；G4 的宿主兼容、权限派发与
    独立取证维护成本持续高于收益。
    - **G4 退役**：删除 `g4_attest.py`、`g4_shadow.py`、`test_execution.py`、
      `review_output.py`，以及 `native_agent.py` 的 `review` / `review-context` /
      `capability` 子命令、`native_bridge` 的复核信封校验与 `copilot_auto` 的复核 ingest。
      不再产生 `g4_eligible`、G4 PASS、G4 BLOCKED、`AUTO-G4*` 或 `host_capability_missing`。
    - **门禁收敛为 G1–G3**：G1 工作项终态；G2 合同/条件/证据 + Finding 台账（对所有风险
      等级生效）；G3 无停摆。原 G4 的“未闭合 blocking/major 阻断收口”职责保留在 G2；G4
      不再有独立门禁。不得把历史 G4 BLOCKED 改写为 PASS，也不得因历史记录阻止新任务。
    - **高风险不再绑定 native**：`risk=high` 可用 `legacy` 或 `native`；合同 `test_policy`
      仍必须在 start/amend 时声明（通用工程约束：执行前确定测试命令）。
    - **SOL 承接**：安全/权限逻辑、数据迁移与完整性、归因/关键数据链路、复杂核心业务、
      重大架构调整、用户明确要求时，建议执行一次 SOL 零工具单轮复核。SOL 保持 advisory、
      零工具、单轮、不自动二审、不自动切换 Provider；失败如实记录，不阻断普通任务推进；
      用户明确要求必须完成的独立复核失败时如实报告。SOL 不证明宿主文件读取或权限。
    - **历史只读**：`native_reviews` / `review_attempts` / `g4_attestations` 与历史
      `authority=authoritative` 字段原样保留，只用于审计追溯与台账保护级别；不做批量改写。
    - **未放宽**：G1–G3、fail-closed、证据完整性、PWW 接受、授权与安全边界不变。G4 退役
      不取消生产数据、凭据、权限、部署等独立授权约束。

59. **v8.0.1：SOL 安全与效率加固，不改变门禁与授权边界（2026-11-17，主代理自主工程）。**
    依据：真实 SOL 零工具单轮复核（`SR7680218d6f76e7c458b37374`，verdict=partial，
    0 blocking / 4 major / 6 minor / 1 info）与逐项代码核实。
    - **凭据安全**：远程错误详情先脱敏后限长；最终 `base_url` 在解析凭据与发送前无条件
      校验本机 CPA 出口（显式参数不能绕过）；本机请求禁用环境代理并拒绝重定向。
    - **付费可靠性**：远程成功后先写可恢复结果再登记状态；审计/原始输出失败只告警，不再
      把成功结果误报为失败；同材料再次调用直接恢复；`sol-review` 以任务级锁互斥，避免并发
      重复请求。恢复机制只避免重复付费，不改变“一次复核一次请求”的语义。
    - **台账边界**：同一 `review_sha` 重复合并完全幂等；advisory 复核不能把已解决的
      authoritative finding 单方面提级为不可驳回阻断，提级单独登记为可驳回的 advisory
      条目。历史 authoritative 记录保持不变。
    - **效率**：dry-run 与真实调用共用材料校验；非 dry-run 不重复构建 payload。
    - **未放宽**：G1–G3、fail-closed、证据完整性、PWW 接受、单轮与零工具不变量、授权与
      安全边界均不变；本版不新增远程调用、Provider 或强制 REVIEW 节点。

60. **v8.1.0：SOL 升级 GPT-6.2、固定 high 推理强度、恢复建议性 CONSULT / PLAN（2026-11-18，用户任务授权）。**
    依据：用户《Copilot SOL 升级至 GPT-6.2 SOL，恢复按需认知辅助能力》任务书；本机 CPA
    `127.0.0.1:8317` 的 `/v1/models` 列表与真实最小探针（HTTP 200，回显
    `model=gpt-6.2-sol`、`reasoning={effort:"high", mode:"standard"}`，请求 ID 与 usage
    可取得）。官方文档 URL 在本机不可达（WebFetch 403、DeepSeek Fetch 404），因此兼容性以
    真实接口行为与请求/响应字段核实，不据不可达文档推测。
    - **模型身份**：活动模块统一 `MODEL="gpt-6.2-sol"`；不再使用 `gpt-6.1-sol`、别名或
      静默回退；上游 `model` 回显必须与请求完全一致。
    - **推理强度**：`PINNED_EFFORTS=("high",)`，`validate_effort` 只接受 high（缺失与
      low/medium/xhigh/max 一律拒绝）；CONSULT / PLAN / REVIEW 统一 `reasoning.effort=high`，
      `reasoning.mode=standard`（不显式发送 mode，按模型默认）。上游回显 effort/mode
      不一致时按参数覆盖事件拒绝消费；回显缺失记录 `reasoning_verified=false`，不推测成功。
    - **Responses API 兼容**：不发送 `temperature`/`top_p`/`top_logprobs`/`logprobs`，
      不请求 logprobs include；保持单请求 `store=false`、不使用 `previous_response_id`。
      响应回显非空 `tools`/`tool_usage` 视为安全事件。
    - **恢复 CONSULT / PLAN 为可选认知辅助**：新增 `sol-advisory --mode CONSULT|PLAN`，
      零工具、单轮、advisory；记录写入 `sol_advisories`、原始输出 `sol-advisories/`、审计
      `sol-advisory-audit.jsonl`；不进入 Finding 台账、不影响 G1–G3、不阻断任务、不自动
      派生工作项。DECIDE 不恢复，SOL 不接受强制调用或决策职责。
    - **可追溯性**：审计与任务记录新增 `request_id`、`trace_id`（CPA X-Cpa-Trace-Id）、
      `response_id`、`reasoning_resolved` 与 `reasoning_verified`。
    - **不变**：ZCode 主代理仍是唯一工程执行与技术决策主体；零工具、单轮、不自动重试/换
      Provider/二审；G1–G3、证据完整性、PWW 接受、正式 REVIEW 授权规则与安全边界不变。

61. **v8.2.0：SOL 与 G1–G3 融合，单一判断入口、单一记录流（2026-11-18，用户任务授权）。**
    依据：用户《Copilot SOL 与 G1–G3 深度融合及治理效率优化》任务书；现场核实 HEAD
    `802a875`（`origin/main` 一致、工作区干净、运行时 20 文件一致），按源码审计确认
    REVIEW / CONSULT / PLAN 已有共享的 `_run_sol_channel` 与 `run_sol`，但记录、审计、锁、
    提示词与登记函数仍按模式复制，且 SOL 从未收到合同正文（误读不存在的 `contract["text"]`）。
    - **融合方式**：不新增治理层、不恢复 G4。三模式共用 `build_prompt`（目标、合同正文与
      边界、完成条件、工作项、证据登记摘要）、`_run_sol_channel` → `run_sol` →
      `record_sol_call`；差异只在提示词尾部、原始输出目录与结果字段。
    - **单一记录流**：`sol_calls` 是唯一权威来源（`call_id` / `mode` / `prompt_version` /
      `evidence_digest`）；历史 `sol_reviews` / `sol_advisories` 只读兼容，按 ID 去重合并，
      不迁移、不改写。审计统一 `sol-audit.jsonl`，互斥统一 `.sol.lock`，ID 统一 `SC`。
      历史四套登记函数保留为薄封装，避免破坏既有调用方。
    - **不并入报告/证据**：SOL 结论是建议而非既成事实，若写入 `reports` 或 `evidence`
      会让模型文本被当作完成证据引用，破坏 G2 的证据语义；因此只统一调用记录与审计事件
      （`sol_call_completed` / `sol_call_failed`），REVIEW findings 仍经 Finding 台账由
      主代理核实后推进，CONSULT/PLAN 不进入台账。
    - **确定性优先**：`review-admission` 先算本地 G1–G3 与台账；门禁仍有缺口时
      `recommended_action=not_needed`（先修机械缺口，SOL 不提供本地事实），门禁全绿后才按
      风险给出 `optional` / `recommended`。`decision` 保留风险策略原义以兼容旧输出。
    - **复用键与失效**：`PROMPT_VERSION`、模型与推理强度、目标、合同正文/边界、条件描述、
      证据集合摘要、材料（辅助分析另加模式与问题）。条件状态变化不失效；合同、证据、提示词
      版本或材料变化即失效。由此 v8.1 旧结论在升级后不会被误复用（证据与提示词口径已变）。
    - **不变**：G1–G3 语义、fail-closed、证据绑定与 PWW 接受、SOL advisory 与零工具单轮、
      不自动重试、ZCode 唯一工程执行与技术决策主体、正式 REVIEW 授权规则。
    - **性能**：确定性命令墙钟无实质回归（同口径中位数 123–147ms，基线 119–128ms，进程启动
      占主导）；SOL 单次调用提示词从 3,982 增至 5,230 字符（自动注入合同/工作项/证据，
      约 +300 tokens），换算为换取主代理少准备同类材料与门禁事实，调用次数不变。
    - **未验证**：本轮未发起真实 GPT-6.2 调用（请求构造与响应管线仅新增上下文字段，复用
      2026-11-18 的真实调用证据）；融合后一次真实 REVIEW/CONSULT 的端到端耗时未复测。

62. **v8.3.0：SOL 触发策略改为确定性复杂度 + 覆盖判断（2026-11-18，用户任务授权）。**
    依据：用户《Copilot SOL 主动介入策略优化升级》任务书；现场核对 v8.2.0 源码实测确认
    “多模块/高风险任务在整个开发期 `recommended_action` 恒为 `not_needed`，`drive` 无任何
    SOL 提示”，即 SOL 的触发只依赖风险标签与门禁全绿，缺少复杂度与覆盖判断。
    - **复杂度只用品格事实**：新增 `review_policy.task_complexity`，信号为 `risk-high`、
      `declared-trigger`、`multi-module`、`multi-action`、`interdependent`、
      `replan-history`、`reopened`。不引入第二个 LLM、不引入评分模型；只统计计划内工作项，
      治理派生的 `AUTO-*` 与历史 `g4-review` 项不计入。
    - **分级与动作**：0 信号 `low`（SOL 0 调用，PASS 也不因阶段调用）；1 个 `medium`；
      ≥2 个 `high`。中高复杂任务在“已形成初步理解”（有计划或证据）后建议一次 `PLAN`
      （无计划）或 `CONSULT`（有计划）；没有现场上下文时先调查，不做无上下文调用。
    - **覆盖与追加**：以合同指纹判定覆盖；只有升级型信号（`risk-high` /
      `replan-history` / `reopened`）新出现或合同修订才允许追加一次，并要求
      `--force --trigger new-risk|scope-changed --reason`。结构变化（证据目录、工作项增减）
      不算新对象。调用记录新增 `risk` / `complexity` / `complexity_signals` 快照，追加判断
      只比较快照（旧记录缺快照时按已覆盖处理，升级不重复付费）。
    - **未采纳**：(a) 把代码快照或计划 sha 放进复用键——代码每轮都在变、计划常增量登记，
      会诱发“每次改动再问一遍”，与“减少重复调用”冲突；范围变化由合同指纹与升级信号表达。
      (b) 用复杂度决定是否收口或派生工作项——那会把 advisory 变成门禁。
    - **展示位置**：`review-admission`（文本与 JSON：`advice` / `complexity` /
      `recommended_mode` / `recommended_phase`）、`evaluate` 的 `sol` 字段、`drive` 工作单前
      与 `status` 的下一步。不写状态、不改变阶段、不影响 G1–G3。
    - **收口顺序**：`drive` 命中 PASS 会立即收口，因此收口前的 REVIEW 建议只在 PASS 之前
      的 `status` / `review-admission` 中给出；`drive` 在 PASS 步不再打印无法执行的复核提示。
    - **不变**：SOL advisory、零工具、单轮、不自动重试；G1–G3 与 fail-closed；G4 不存在；
      ZCode 唯一工程执行与技术决策主体；正式 REVIEW 授权规则。
    - **未验证**：本轮未发起真实 GPT-6.2 调用（触发策略是本地确定性判断，真实调用链未改）；
      建议触发后的一次真实 CONSULT 端到端耗时未复测。

68. **v9.3.0 治理一致性与续跑绑定加固；证据链与若干 P2 明确延后（2026-11-21，用户维护任务）。**
    依据：用户《Copilot 全面评审与自主优化升级》；现场 `HEAD=0e5f5b1`，工作区改动未提交。
    - **治理绕过**：合同修订以“净未核销条件减少”判定破坏性（PWW 接受条件独立、不计入），
      改写措辞只留审计痕迹；`test_policy.required` 由真变假同属破坏性。授权通过
      `--authorized-by user` 显式登记，拒绝时状态零写入。理由：旧实现里删掉一条未完成条件
      或把条件写弱即可让 G2 变绿，是治理层可利用的捷径。
    - **条件-包装项**：条件 met 时自动撤销其空包装项，回退时重开。理由：“条件已完成但永远
      差一条 AUTO-C”会让任务结构上无法 PASS，也诱发为了过门禁而伪造结果。
    - **重开契约**：重开记录进展基线（证据数/终态工作项/条件状态），无新进展时 `evaluate`
      返回 PARTIAL、`close` 拒绝。理由：旧 PASS 是“当时证据”的结论，重开意味着证据前提受
      质疑，直接复用违反 fail-closed。
    - **Hooks**：绑定只在成功且非只读命令后发生；`.git` 为任务根边界；损坏/未绑定任务不
      注入；守卫异常 fail-closed。理由：绑定是“本会话负责该任务”的凭证，失败命令或只读
      查询绑定会把 Stop 拦截转嫁给错误的会话。
    - **P1 干净 checkout**：`knowledge_handoff` 改为惰性导入，缺失时只在显式使用
      `--knowledge-file` 时报错。理由：该扩展按用户指令保持未跟踪，硬导入使仓库 HEAD 无法
      运行；不修改、不提交该文件本身。**2026-11-21 更新**：用户在《仓库未提交文件全面盘点
      与规范收口》中解除该限制，扩展经核定属正式功能（README/SKILL/references 均有文档、
      `--knowledge-file` 已集成、17 项测试）并随 `c799a5c` 纳入 Git 与分发基线；惰性导入
      作为“文件缺失”兜底保留，提示文案改为“缺少 scripts/knowledge_handoff.py”。
    - **延后项（P2，经核实非默认链路的数据完整性缺陷）**：
      (a) `native` 信封的 `execution_binding` 可缺席——这是已文档化的旧信封兼容，默认后端为
      `legacy`，且条件证据仍由 G2 重读校验摘要；(b) 执行者/模型身份来自信封自报——影响审计
      元数据可信度，不影响证据文件校验；(c) 脱敏覆盖广度——SOL 路径已用 `lib_common.redact`，
      更宽模式需单独设计，避免误伤正常材料；(d) `wait` 退出码 11 与 `drive` 的语义分工、
      task 级阻塞在仍有可执行工作时的判定、`_tracked_actions` 的 AUTO-G4 前缀过滤、legacy
      后端 G2 未强制 `test_policy`、`canonical_json`/sha256 去重重构。
    - **不变量**：G1–G3、PARTIAL 续跑、SOL-first advisory 与零工具单轮、G4 退役、授权边界。
    - **未验证**：宿主真实 `compact` 与 GUI 新会话未单独复现；性能仅同量级对比，未做严格 A/B。

69. **v9.3.0 收尾核查：测试数量口径、耗时口径与授权真实性（2026-11-21，用户维护任务）。**
    依据：用户《Copilot v9.3.0 收尾核查与证据完善》，要求不以总结代替核查、不伪造 A/B。
    - **测试数量（684 → 706/708）**：同一发现口径（`unittest discover -s tests -p 'test_*.py'`）
      逐条比对测试 id：+18 `test_v93_hardening.*`、+5 `test_stop_guard.*`、−1 被替换的
      `test_corrupt_state_fails_open_with_hint`，净 +22；本轮又 +2 条 CLI 级用例（破坏性修订
      授权说明、reopen 来源标注端到端）。没有
      参数化/发现规则变化，历史基线未改。被替换的那条断言“损坏任务 fail-open 并提示”与
      v9.3 的“绑定任务损坏也 fail-closed”相冲突，已由两条更精确的用例取代。
    - **耗时口径**：51.6 s（v9.2.0）与 71.4 s（v9.3.0 交付）不可直接比较——前者没有保留原始
      日志，且字节码缓存/机器负载不同。受控对比用同构导出树（都无 `__pycache__`、同机顺序
      执行）：v9.2.0 684 项 71.6/73.7 s，v9.3.0 706 项 74.8/76.7 s，+22 项 ≈ +3.1 s
      （≈145 ms/项），未见单项或公共初始化变慢；预编译字节码的真实仓库 708 项 52.0 s。
      性能结论按“新增测试的线性成本”记录，不宣称严格 A/B。
    - **延迟口径**：延迟差异来自字节码缓存状态，不是代码。源码刚改过时 `status` P50 237 ms
      （每次运行重编译改动过的模块）；`compileall` 后源码树 133 ms、运行时目录 130–142 ms，
      与 v9.2.0 的 137.3 ms 同量级。Stop/SessionStart ≈ 75–81 ms。
    - **授权真实性（限制 + 最小修复）**：`authorized_by` 在 `contract --amend`、`reopen`、
      `authorize-review` 三处都是调用方自报声明，架构内没有可验证的用户凭证；这是如实记录
      的限制，不引入复杂认证。最小修复：破坏性修订在 `authorized_by=user` 之外必须写明
      `--authorization-note`（用户原话/要求），历史记录 `authorization_source=caller-declared`、
      说明、新增/删除未核销条数，使事后审计能核对“用户要求了什么”，而不是只看一个 `user`
      字样；`reopen_history` 同样标注来源。接受条件仍不参与删除计数（`_normalize_criteria`
      不接受调用方注入 `acceptance`），`criterion` 命令也拒绝改写接受条件。
    - **评审结构（如实）**：v9.3 的评审是主 Agent 按八个维度亲读代码 + 实测的合并评审
      （`evidence/review-findings.md`），另有 1 个 `Explore` 只读子代理做证据链专项；不存在
      五份独立子代理评审记录，不能按“五路独立评审”表述。本轮按维度逐条把结论对回最终源码
      与测试，未重跑评审。
    - **不变量**：G1–G3 语义、证据不可静默替换、PARTIAL 续跑、G4 退役、授权边界不变。证据
      文件一经登记不可覆盖，修订后的交付报告以新证据 id 登记，旧记录归档保留。
    - **交付（2026-11-21，用户明确授权 commit / 普通快进 push / 运行时同步）**：源码以提交
      `cf29439`（父 `0e5f5b1`，21 个文件 +1169/−110）交付，普通快进推送 `origin/main`，本地
      HEAD / `origin/main` / 远端 `refs/heads/main` 三方一致、ahead/behind 0/0；未 force
      push / rebase / reset / clean。交付前活动套件 **708 项 OK**（52.0 s），`legacy/tests`
      853 项 99F+47E+32S=146 与基线名单 `diff` 为空；运行时 `--apply` 写入 0、`--check`
      缺失 0/不同 0、`--baseline` 21 项、`--verify-baseline` 通过、`__version__=9.3.0`，
      Stop / SessionStart 钩子配置未改。受保护未跟踪文件保持原样、未纳入提交。

70. **仓库版本管理收口：正式资产入 Git、任务运行数据留本地（2026-11-21，用户维护任务）。**
    依据：用户《Copilot 仓库未提交文件全面盘点与规范收口》，要求正式资产全部受 Git 管理、
    临时运行数据留在本地、不得为了 clean 删除文件或笼统加忽略。
    - **纳入 Git**：`scripts/knowledge_handoff.py`、`tests/test_knowledge_handoff.py`（`c799a5c`）。
      判据：README 目录树、SKILL.md、`references/workflow.md` 均有文档；`--knowledge-file`
      已集成进 `sol-*`；17 项测试覆盖校验/CLI/dispatch 组合；运行时本已在分发范围内
      （同步脚本按文件系统扫描，与 Git 跟踪无关）。基线由 21 增至 22 项。
    - **本地忽略**：`.copilot-tasks/` 加入项目 `.gitignore`，磁盘文件全部保留。理由：任务
      状态、合同、证据、SOL 原始输出与会话绑定是运行时数据，含会话 ID 与模型原文；且同目录
      `state.json` 原本已被既有忽略规则覆盖，其余文件未覆盖，属口径不一致。`.git/info/exclude`
      的本机条目（`task-v612-g4-final4/`、`reports/junit.xml`）不改。
    - **内容归属**：不整体提交任务目录；长期结论写入 `docs/DECISIONS.md`/`docs/STATUS.md`，
      原始证据按本地路径可追溯（`evidence/inventory.md` 有逐文件清单）。
    - **不变量**：不删除/覆盖任何原有文件；不用忽略规则隐藏源码、测试或未完成工作；不改历史
      提交、不 amend、不使用 `git add -A`/`git add .`。

71. **架构轻量化：认知解耦、风险适配门禁与单一验收事实源（2026-11-25，用户维护任务）。**
    依据：用户《Copilot Skill v9.10.0 架构轻量化与执行效率优化》；版本维持 v9.10.0，不机械
    升版。目标是让 Copilot 回到“轻量协作治理层”，而不是第二套执行/审批体系。
    - **认知采纳不是收口门禁**：`close_task`、`closure --close`、`drive` 的 PASS 路径都不再
      检查 `closure_acceptance_pending()`；该函数降级为只读提示，收口记录
      `closure.cognition_acceptance.required=false` 并留下当时未采纳的调用 id 供审计。
      `cognition-accept` 保留为可选采纳记录（accepted/modified/rejected），不登记、甚至
      rejected 都不影响收口。理由：认知是 advisory，采纳与否属于主代理判断，不能成为
      工程验收的前置条件。PWW 质量报告的**用户接受**仍是 G2 的一部分，未削弱。
    - **D 里程碑退休**：`cognition_advice` 不再生成 D 义务；A（启动理解）/B（调查后规划）/
      C（升级型事件）/E（收口综合判断）保留，触发只看真实信号（影响面 × 真实产物 × 自评
      不确定性）。普通进度、证据追加、工作项增减都不打开新窗口；历史状态里的 D 义务在收口
      时按 `closure-covered`/`superseded` 只读结算，不计漏调。
    - **复杂度 / 风险 / 任务类型解耦**：`task_complexity` 新增 `plan-kind` 信号；
      `risk=medium`（默认值）、`standard` 类型、工作项数量都不再构成信号；`plan_admission`
      去掉“工作项 ≥2 即需规划”；`cognition_schedule.task_stats` 的 `closure_eligible` 与收口
      覆盖率分母同样只按“复杂度中/高 + 实质进展”判定（不沿用“非简单类别”），与 E 窗口触发
      逐字一致，避免义务已建而分母为 0 的聚合失真。
      `task_stats` 的启动覆盖率分母由“非简单任务”改为“复杂度 medium/high”，避免把普通
      standard 任务算成“应调未执行”的假漏调；`not_registered` 同样只针对本应拥有启动窗口
      的任务。
    - **G1–G3 风险适配**：`_gate_findings` 中 `blocking` 在任何风险下都阻断，`major` 只在
      `risk=high` 阻断，非高风险时作为 `advisory` 提醒进入 warnings 而不影响 `passed`。
      普通任务不因缺少 Reviewer、历史 G4 或认知意见而无法收口；正式 REVIEW 仍只在用户明确
      要求时登记。
    - **单一验收事实源**：`final_acceptance(deep=False|True)` + `_acceptance_facts` +
      `_acceptance_fingerprint` 取代 `verification_gates` 与分散的 readiness/check 扫描；
      `closure_readiness`（廉价）与 `closure_check`/`close_task`（深检）共用同一份事实与同一
      cache，`quality_summary` 按状态版本记忆。`_acceptance_facts` 不读证据文件、不跑代码
      范围；只有廉价事实通过后深检才做文件型校验。`final_acceptance` 的 cache 键含
      `(task_id, save_seq)`，跨命令不复用，避免旧结论套到新状态。
    - **状态读取去重**：`_cognition_schedule_step` 返回本次调度后的内存状态；`drive`、
      `closure --close` 与回填命令不再二次 `load_state`。真执行了认知调用时记录由子进程落盘，
      内存副本过期，仍显式重读。
    - **drive 步数上限语义**：达到 `MAX_DRIVE_STEPS` 时按 `progress_digest` 判定——有进展
      返回 `EXIT_EXECUTE` 让下一轮继续，无进展才 `EXIT_ERROR`。固定步数只是单进程工作量
      边界，不是任务完成上限。
    - **文档**：`SKILL.md` 76,926 → 65,865 B（−14.4%），生命周期/信号/D 退役/采纳非门禁
      只保留一处权威表述；`references/runtime.md`、`workflow.md`、`review.md`、
      `docs/PROJECT-CHARTER.md` 同步语义（含 Goal 模式约束原文保留，既有测试词元不变）。
    - **实测（同场景 A/B，基线 worktree `b2156df` vs 当前工作区，各 3 轮取中位数）**：
      `record` 状态读取 3 → 2 次、`closure --close` 4 → 3 次；`closure` 中位 34.4 → 31.9 ms、
      `record` 33.9 → 30.9 ms；`status`/`closure-check` 在噪声内；`cognition-schedule` 因
      统一准入多算一次廉价事实而 +3 ms 量级。质量结论真实计算次数与基线相同（closure 3 次），
      无重复付费回归。不宣称加速比；`state.json` 序列化与 fsync 仍是收口路径的主要成本。
    - **不变量**：PARTIAL 续跑与项级阻塞、Stop/SessionStart/UserPromptSubmit 钩子、Context
      Engine 召回、Astra 单模型（`gpt-6.2-astra`）零工具单轮、G4 退役、PWW、授权边界与
      “不新增模型调用”不变。
    - **未验证**：GUI 新会话的真实 Astra 调用与 Provider 级退避隔离未在本轮重测（未改通道）；
      真实宿主 Stop 续跑未重跑（钩子未改）。

### 认知策略作用域分离（v9.13.1，2026-11-26）

- **决定**：认知策略分两个作用域，且不能互相写回。**任务级**策略活在
  `state["cognition_policy"]`，只能由 `start --cognition` 与 `cognition-policy` 写入；
  **命令级**策略来自 `--cognition` / `COPILOT_COGNITION`，只决定当次调用，差异只进
  `policy_overrides` 审计环。求值顺序：命令行显式 > 环境变量 > 任务级策略 > 历史周期快照 >
  命令默认。
- **依据（缺陷）**：v9.13.0 里 `note_policy()` 把任意命令的有效策略写进
  `policy_snapshots[<cycle>]`，`_task_policy()` 又从那里回读——一次
  `evidence --cognition off` 会静默整条任务后续的 A/B/C/E。受控复现：`/tmp` 工作区下一条
  命令直接继承 `off`；真实样本 `copilot-v9.13-autonomy-2026-11-26` 的 E 窗口因此记
  `not-executed`。
- **理由**：命令级开关是“这一次别花钱”的操作意图，不是政策变更；让一次随手覆盖改变整条
  任务策略，等于让最便宜的入口拥有最贵的权力，且事后无法从记录里分辨“用户关掉了任务认知”
  与“某条命令当时不想付钱”。分离后快照与 `policy_at_open` 只表达政策事实，漏调口径也
  因此诚实：任务级 `off` 不误报漏调，任务级 `auto` 的一次性 `off` 也不豁免漏调。
- **任务级入口**：`cognition-policy --policy <off|advise|auto> --reason <原因>` 必填原因，
  写 `previous`、操作者、时间与历史事件 `cognition_policy_set`，收口后拒绝；省略 `--policy`
  严格只读（不迁移历史任务、不补义务、不改 `state.json`）。
- **兼容**：不追溯改写旧快照、旧调用记录与旧 `not-executed`；无 `cognition_policy` 的历史
  任务只读回退到周期快照（`origin=legacy-snapshot`）；`sol_*` 状态键仍只读兼容。
- **验证**：`tests/test_v913_policy_scope.py` 19 项 + 14 个受影响套件 445 项全绿；真实宿主
  两次任务（`e2e-v913-ce` 4 次真实 Astra 调用含 C 与 E、`e2e-v913-off` 0 次调用）均
  CLOSED/PASS；三份历史任务 `state.json` 只读前后哈希不变。详见 `docs/STATUS.md`。
- **交付前补测（2026-11-26）**：全量活动测试 `tests/` 1 134 项全绿（102.7 s）；v9.13.1 运行时
  下发后已由真实新会话完成加载与策略恢复验收（宿主实际注入上下文即 v9.13.1，详见
  `docs/STATUS.md`「新会话加载与策略恢复验收」）。
- **未验证**：`legacy/tests` 历史回归未跑（只验证 v5 历史契约）；业务项目侧未参与（本版本只改
  Copilot 自身）。

### 认知默认模型回切 SOL（v9.14.0，2026-11-28）

- **决定**：Copilot 默认认知模型由 `gpt-6.2-astra` 改为 `gpt-6.2-sol`；`gpt-6.2-astra` 保留为
  **显式可选**（`COPILOT_COGNITION_MODEL=gpt-6.2-astra` 或显式 `model` 参数），不是回退目标。
  唯一模型常量仍是 `scripts/cognition_call.py` 的 `DEFAULT_MODEL` / `SUPPORTED_MODELS`；
  认知窗口、调度、零工具单轮、`reasoning.effort="high"`、G1–G3 与授权边界全部不变。
- **依据（一次真实调用）**：2026-11-28 以现有认知入口（`build_payload` + `_post_once`，注册表
  在本进程内临时放宽）发出一次 `gpt-6.2-sol` 请求：HTTP 200、上游 `model` 回显
  `gpt-6.2-sol`、`reasoning.effort=high`/`mode=standard` 回显一致、`status=completed`、
  输出仅 `message` 条目（零工具）、回复 `SOL_CALL_OK`、2.08 s / 95 tokens、无重试无回退，
  CPA trace `20261128100929-06382ea5e66fe2f7-01a21fea-2a31-7bec-8a00-54d3d5648e2c`。
  这推翻 2026-11-25 的 502 `server_is_overloaded` 单点结论：当时是阶段容量问题，不是永久不可用。
- **不构成回退**：显式选择只在解析阶段生效（显式参数 > `COPILOT_COGNITION_MODEL` > 默认）；
  上游失败仍只如实记录并降级，不换模型、不换 Provider、不重试；注册表外模型名拒绝发送。
  默认 SOL 与显式 Astra 的复用键不同（`codex:<model>`），互不复用结论。
- **与 v9.10.0 的关系**：v9.10.0「SOL 退役」指命令名与状态键收敛，不是模型能力永久淘汰；
  本次回切只换默认值与显式选择通道，不恢复 `sol-*` 命令、`--model` 开关或 `sol_*` 写路径。
- **未验证**：真实宿主会话内生命周期命令（`start`/`drive` 的 A/B/E 自动调用）全部走默认 SOL
  尚未做端到端复测；本次只做了一次诊断调用与非推理配置核对（见 `docs/STATUS.md`）。

### SOL 主导 + Astra 单次故障兜底（v9.15.0，2026-11-28）

- **决定**：默认认知模型仍是 `gpt-6.2-sol`；`gpt-6.2-astra` 新增第二个身份——
  默认模型发生**可明确归因**的模型级/传输级故障时，唯一允许的**单次**自动兜底目标。
  一次认知调用最多两次请求（默认模型一次 + Astra 接管一次），同一认知对象、同一 `codex`
  Provider、同一材料/问题/推理等级/零工具约束，不写默认模型、不换 Provider、不产生第三次尝试。
- **允许回退的故障**：连接失败、网络错误、连接重置、客户端超时、HTTP 408、
  500/502/503/504、上游过载（`server_is_overloaded`）、模型级 429（仅
  `upstream_code=model_cooldown`）、响应截断/不完整、协议损坏/无法解析、
  模型身份或推理强度回显不符。
- **禁止回退的故障**：HTTP 400/请求构造错误、401/403/认证失败、凭据冷却、账户额度/付费问题、
  注册表外模型名、用户取消、安全拒答、回答质量不符（无 `error_class` 的失败一律拒绝，
  标注 `denied:reply-quality-or-request`），以及显式选择 Astra 后的自身失败（不反向回退 SOL）。
- **为何不做更大范围兜底**：无法归因的失败（尤其没有结构化 `error_class` 的）既可能是
  请求构造问题也可能是内容拒答，切换模型既可能掩盖真实缺陷又会重复付费；因此按
  fail-closed 只承认可归因类别。`COPILOT_COGNITION_FALLBACK=off` 可整体关闭兜底。
- **可观测性**：成功与失败记录都带 `requested_model` / `actual_model` / `fallback_used` /
  `fallback_reason` / `primary_error` / `fallback_error` / `attempt_count` / `attempt_trail`
  （白名单投影：模型、状态、错误类别、HTTP 码、重试等待、响应 id、延迟、用量、回复摘要），
  两次尝试各自的 trace 都保留；`fallback_denied` 区分 `unavailable:disabled` /
  `unavailable:explicit-model` 与真实拒绝原因，不用“被拒”冒充“未尝试”。
- **退避隔离**：退避窗口仍按 `provider:model`（错误类别）隔离；一次兜底调用里 SOL 失败 +
  Astra 成功时，SOL 的窗口照样登记，避免每个任务都先打一次已知故障的默认模型；Astra 成功后
  只清 Astra 自己的窗口。复用键按实际产出模型隔离，`model` 恒为实际模型。
- **不改变边界**：默认模型、Provider、注册表、G1–G3、状态机、A 与 B/C/E 窗口调度、
  零工具单轮、`cognition-accept` 的 advisory 性质都不变；兜底只是同一次调用内的传输层重试
  （有且仅有一次、仅换模型不换 Provider），不构成第二认知通道。
- **验证**：真实默认路径 SOL/PLAN/REVIEW 与隔离故障注入的结果记录在 `docs/STATUS.md`；
  未做真实故障注入（不故意破坏 Provider/账户配置），该部分按隔离测试证明链路。

### 未跟踪文件用内容身份 + SessionStart 四级验证（v9.16.0 补正，2026-11-29）

- **决定（A）**：现场摘要里未跟踪文件的身份是**实际内容 sha256**，不是 `size + mtime_ns`。
  清单用 `git ls-files --others --exclude-standard` 逐个展开（`status --untracked-files=normal`
  会把新目录折叠成一行，目录内文件漏采），按路径排序消费预算（单文件 1 MB / 合计 8 MB /
  最多 50 个），保证同一现场可复现。跳过与不完整必须分开：`sensitive`/`large`/`dir`/
  `special`/`symlink` 是策略跳过（只记路径与原因，未比较内容，也不把 size/mtime 塞进身份）；
  `unreadable`/`changed`/`budget`/超上限/清单失败是**不完整**，现场块写“现场采集不完整”、
  `status` 降 `partial`，不得读作“文件未变”。不跟随符号链接；`fstat`/`lstat` 只用于读中
  一致性复核；正文与凭据不进文本。
- **理由**：同尺寸同时间改写用元数据看不见，会让旧认知结论被错误复用（“现场没变”是假的）；
  而把跳过项也算成“已比较”，同样是假事实。区分“策略跳过”和“采集不完整”，才能既允许
  敏感/超大文件存在，又不把未知说成未变。
- **决定（B）**：SessionStart 验证按四级分开记录——单测 / Hook 独立执行 / 宿主真实触发 /
  宿主实际接收上下文，前两级不得用于宣称后两级。宿主持久化 `part`（含 `compaction` 事件）
  与本机同参数重放逐字节比对，是“宿主触发且接收”的可复核证据。`resume` 无法用现有宿主 API
  触发（fork 不产生 SessionStart，`OpenSession` 会切换用户 UI），如实记录为未触发，不用
  compact 的证据代替。
- **决定（C）**：现场块的证据核对条目数上限（`SITE_MAX_EVIDENCE=20`）必须**显式披露**：
  `_evidence_check` 的 `total` 在进入循环前按登记集合算出，超出时输出“其余 N 条证据未核对
  （超出 20 条上限）”。原实现把 `total` 放在循环内累加，`break` 后 `evidence_omitted` 恒为 0，
  出现“采集状态：完整”却只核对前 20 条的自相矛盾；收口快照因此看不到 E21+ 的核对结果。
  上限本身不变（避免材料无界增长），改的是不得把未核对说成完整。
- **验证**：`tests/test_context_engine.py` 73 OK（新增 12 项未跟踪内容身份 + 1 项上限披露）、
  `test_stop_guard` 83 OK、活动全量 1237 OK；宿主证据在 `docs/STATUS.md`「验收缺口补正」与
  任务证据 `host-sessionstart/B-level*`。
- **未验证**：真实 `resume` 事件；宿主 part 不保存 `source` 字符串，真实 hook 配置未开日志，
  因此 source 值无法从产物反推。

### 模型调用写前意图记录（v9.22.x 可靠性专项，2026-12-04）

- **决定**：`model_inference.infer` 在真正 `poster()` 之前、**同一幂等键的锁内**先持久化
  发送意图：先 `prepared`（`phases.call_sent=false`，可证明尚未发送）→ 再 `dispatched`
  （`call_sent=true`，已发送或可能已发送），两条都落盘成功才进入 `poster()`。恢复逻辑复用既有
  `_read_previous(sent_only=True)` 与 `unknown_outcome`/`in_flight`/`duplicate` 定义，不新增状态：
  末条 `dispatched` 无终态默认 `unknown_outcome`（exit 7，不静默重发），仅显式 `allow_retry=true`
  才新发一次；仅 `prepared` 被 `sent_only` 跳过、视为“可证明未发送”；终态按既有回放规则处理，
  有本机回放缓存时直接回放（不重复计费、不丢结果）。审计文件存在但不可读时抛内部 `AuditReadError`
  →`error.code=audit_unreadable`（保护性停止，**不**把“读不到”当“没发过”）；仅 `FileNotFoundError`
  或路径中间分量 ENOTDIR（确无历史）才按全新请求。审计不可写（意图无法落盘）或请求锁
  无法建立时**不发送**：`error.code=audit_write_failed|lock_unavailable`、`status=failed`、
  `retryable=true`；`idempotency_degraded` 字段保留只为兼容既有消费者，新调用恒为 `false`。
  已真实发送的调用，终态审计在释放请求锁之前落盘（否则并发 `allow_retry` 可能读到 `dispatched`
  再发一次）。
- **理由**：原实现在 `_invoke` 返回后才写终态审计，SIGKILL 落在“上游已受理、本地未落账”之间时
  磁盘无任何记录，恢复会把同一幂等键当全新请求重发并可能二次计费。写前意图把一个“不可证明”
  的窗口缩小为“可证明未发送（prepared）/ 已发送或可能已发送（dispatched）”的二值事实。
- **边界（如实披露，不冒充绝对 exactly-once）**：传输签名 `post_responses(url, key, body, timeout)`
  固定、不透传幂等键/header，CPA/上游不支持真正幂等。本机制只保证“不静默重发、未知结果默认不
  重发”；`dispatched` 落盘与真正发送之间仍有极窄“落盘但未发出”窗口，会保守按 unknown 处理
  （可能多耗一次显式 `allow_retry`，但不会重复计费）。
- **验证**：真实 `SIGKILL`（发送后 6s）+ 本机 CPA `usage_events` 对账——杀后磁盘留
  `prepared`+`dispatched`（无终态）、重放 `unknown_outcome`、CPA 0 新行；并发同键 `in_flight`、
  CPA 仅 1 次调用；`tests/test_model_inference.py` 43 OK（新增 4 项崩溃/不可读/回放）。

### R1 有据 failed 作为合法验证终态（v9.22.x，2026-12-04）

- **决定**：`advice_verification` 中 `status=failed` 且 **`--outcome` 与验证证据齐全**时，
  不再算作“未闭环缺口”，不拦收口；但它**绝不改判 `passed`**——它进入
  `closure_verification_digest`，并在收口摘要 `cognition_acceptance.advice_verification_failed`
  （含 `advice_failed_items`）显式列出。残缺 `failed`（缺 `--outcome` 或缺验证证据）仍是缺口；
  `pending`、`legacy_unknown`、`partial` 的拦截语义不变。
- **理由**：原实现把所有 `failed` 与 `pending` 一样当未闭环而一律拦收口，导致“已验证确实失败
  并如实记录结果”的任务也无法合法收口；另一方面若把 `failed` 当 `partial`/`passed` 无条件放行，
  就会把验证失败伪装成通过。区分“有据失败（合法终态，须披露）”与“残缺失败（未闭环）”同时满足
  两者：既不放宽到冒充通过，也不把已记录的失败结果当未验证无限阻住收口。
- **验证**：真实旧收口入口 `copilot_dispatch.py closure --close` 双向验证——`pending` 拦收口
  （exit 2、列出 `ADV-…`）、有据 `failed` 放行（`advice_verification_failed=1`、`gaps=0`、
  `advice_failed_items` 含 `outcome`）；`tests/test_v919_advice_ledger.py` 26 OK（新增残缺 failed
  仍为缺口的回归）；E78 的“19 条未验证阻断收口”保护未降低。

### 持续推进与 PASS 收口（v9.26.0，2026-12-07）

- **单一事实源**：推进循环不复制任务阶段、完成条件与证据，统一从 `state.json` 与
  `governance.evaluate` 读取；`progress/<task_id>.json` 只记录轮次、建议、下一步任务与
  交付计划。理由：两套状态必然漂移，且收口门禁只能信任治理状态。
- **幂等优先于去重表**：`round_key = sha256(task_id, gap_id, materials_digest, stage)`
  是业务身份，请求 id 与 bridge `dedupe_key` 都派生自它；终态请求同样占用去重键。
  `materials_digest` 参与身份是真实 Dot 复核提出的补正：迭代未递增但证据现场已变化的
  合法新轮次不能被旧键静默抑制；认领后崩溃沿用已写入行的键，身份稳定性不受影响。
  理由：崩溃窗口里“请求已建、loop 未记账”只能靠业务键对账，随机 id 会重复付费外发。
- **建议必须本地校验**：Dot 的 10 章节缺一即拒绝；采纳/修改要证据 id 或现场说明；Dot
  给出的命令永不执行，授权动作只标注。理由：Dot 是外部不可信输入，不能成为执行或授权来源。
- **PASS 不是终点**：首次 PASS 自动进入 `POST_PASS_REVIEW`；必须修复项未裁定或 confirmed
  时 `drive` 返回 `EXIT_EXECUTE`；交付计划生成后才允许 G1–G3 收口。理由：工程 PASS 只
  证明合同条件满足，不证明目标完整、无遗漏或可安全交付。
- **Git 只生成指令**：`commit/push` 在计划中恒为 `NOT_AUTHORIZED` 且 `executed=false`；
  分支清理只处理本任务创建且已证明合并的分支。理由：用户授权边界不因计划生成而扩大。
- **审查与材料绑定**：`POST_PASS_REVIEW` 回复只对创建请求时的 `materials_digest` 负责。
  材料变化后 `drive` 作废旧请求绑定（清 `request_id`、`must_fix`、`optional`、
  `delivery_plan`）并新建请求，`progress-post-pass` 拒绝把旧回复解析到新材料。理由：
  真实复核出现“只标过期但保留 `request_id`”，下一步只能反复解析旧回复，既走不出过期
  状态，也可能让旧结论覆盖新证据；作废绑定是唯一既 fail-closed 又能继续的路径。
- **证据要冻结点**：活文件（`progress/<task>.json`、`bridge/requests/*.json`）随推进
  变化，直接登记会在下一轮触发 `evidence_tampered`（G2 失败关闭）。要引用这类现场时
  先复制到任务 `evidence/` 再登记；内容变化后重登新 id 并重新核销条件，不改写旧引用。
- **审查产物不参与材料绑定**：`POST_PASS_REVIEW` 自己的请求/回复记录标记为
  `review_artifact`，照常受 G2 校验并留档，但不进入 `materials_digest` /
  `progress_digest`，也不出现在下一次请求的材料清单。理由：审查证据是自指产物，若参与
  绑定，“登记这次审查的证据”会立刻把同一次审查判成材料过期，交付计划永远无法生成；
  真实复盘已复现该死循环（登记 E31–E33 后 `progress-delivery` 冲突）。排除只针对显式
  标记的审查记录，普通证据仍会让旧审查失效。

### Dot 长期协作（v9.25.0，2026-12-07）

- **定位**：Dot 是外部长期 Agent，不是第二个执行者。Copilot 负责责任、观察、调度决策与
  证据；ZCode 主 Agent 负责 Chrome 操作与工程执行；SOL 仍是唯一正式评审。Dot 输出一律
  不可信（只标注 `inbound_flags`，不执行命令、不改授权、不代替用户决策）。
- **文件交接而非内嵌浏览器**：`dot_control.py` 不联网、不启动浏览器、不调用模型；请求/
  结果信封经 `bridge/` 落盘，主 Agent 在显式 `profile` + `tabId` 上执行。理由：现有
  Copilot 运行时没有浏览器，强耦合会把治理层变成浏览器插件，且无法在无 GUI 环境测试。
- **单次发送许可与不重发**：`bridge-permit` 在点击前消耗，并发下恰好一个赢家；失败不复位；
  `PAUSED` 不能回 `PREPARED`；`SEND_UNKNOWN` 只做只读对账且 `resent=False`。`intent_hash`
  只包含规范化正文（不含随机 marker/request_id），否则换 ID 即可绕过去重。
- **写租约人工接管**：键 `profile + tabId`，flock 只保护短临界区；`write_in_flight` 心跳
  新鲜一律冲突；心跳过期也要显式 `break_stale_write`，且心跳新鲜度按租约自身 TTL 计算，
  不接受调用方用更短 TTL 把别人的活动写判成过期。残留风险如实声明：浏览器不认租约，
  接管前须人工核实旧执行者已停止。
- **三层状态分离**：`observed_status`（界面） / `mirrored_status`（证据一致镜像） /
  `dot_state`（Dot 明确自述，默认 UNKNOWN 且必须带 reference）禁止互相写回；候选匹配
  不推进责任，只有唯一精确候选才写观察层。
- **验证口径**：单测与 CLI 并发使用真实子进程；真实 GUI 验收不可由 mock 替代；断连与
  SEND_UNKNOWN 只用本地故障注入，绝不产生重复业务消息。
- **未采纳**：后台自动发送（AUTO 只出建议，后台授权需责任 + 身份 + 载荷 SHA + 到期）、
  把 Dot 当正式评审、用 Dot 自述充当上下文更新证据。

## 建议（未采纳）

> 以下为 v5 时期记录，保留原文；其中涉及 `call_gpt.py`、SOL 预算或远程 REVIEW 的建议
> 已随第 28 条失去前提，只作历史，不再构成后续建议。


- 每次源码修改通过测试后，按任务授权在本地 Git 提交可回溯版本；未获 commit 授权的
  任务不提交。
- 在同步前增加“工作区必须干净/已记录基线”的检查，减少把未审 diff 直接下发。
- 为仓库增加离线 CI（仅运行测试，不依赖真实模型与网络）。
- 观察运行时 `tests/` 一段时间后，在明确授权下清理或归档。
- 上调 `call_gpt.py` / `copilot_auto.py` 的 `--timeout` 默认值（300s → 600s）。实测该值是
  socket 读超时而非总时长上限（同 call_id 成功耗时可达 530,471 ms），两次 300s 失败均为
  连接无数据、重发即成功；上调只延长故障发现时间，不提高成功率（第 23 条）。
- 为 429 并发突发增加全局串行/排队闸门。2026-10-25 的 10 次失败源于账号 5 小时窗口额度
  耗尽（`resets_in_seconds≈15008`），不是并发本身；加闸门是用高频维护成本换低收益。
- 压缩复核台账逐轮携带的历史证据（如只带上一轮新增）。会削弱「SOL 能看到全部已提交证据」
  的保真度，成本与质量权衡归产品侧，不在工程侧自行决定。

## 待决

> 以下为 v5 时期记录；SOL/Native Bridge C4 相关事项已随第 28 条退役，不再待决。

- **[当前] 首次迁移越界删除是否接受（v11 C9 偏差，2026-12-10）**：v11 首次下发用
  `--apply --prune` 时，旧实现把运行时里 4 个**未受管**文件一并删除（`hm.txt`、
  `docs/CONTEXT-ENGINE.md`、`docs/DECISIONS.md`、`scripts/.copilot-tasks/.dot/session.json`）。
  4 项已从备份逐字节还原并核对 SHA-256，但「曾经删除过受管范围外文件」是不可改写的历史执行
  事实，不能由后续收紧 `--prune`（现要求 `--prune-from` 且只删已核验旧受管文件）或补证抵消。
  C9 的「只改受管文件」按当前状态成立、按历史执行不成立。**用户 2026-12-10 决定：保持待决，
  交由 SOL 终审判断该未决事项对 PASS 的影响**；ZCode 不自行判 C9 满足，也不伪装历史越界未发生。


- **[历史] Phase 3.6 真实 SOL 端到端调用（Native Bridge C4）**：2026-11-08 在用户授权下完成
  4 次真实 SOL 调用，局部验证了字段省略、截断识别与一次升档恢复；完整 C4 未验证。v6 已退役
  SOL 通道（第 28 条），本项不再是待决事项，只作历史记录。
- **Git 远程与后续提交策略**：`origin` 已配置为 `https://github.com/tongsailong/copilot.git`
  并用于普通快进推送（第 27 条收尾轮）；何时提交后续变更、是否要求分支保护，仍需用户决定。
  第 12 条的「不配置远端」指首次基线提交时的约束，其后推送由用户逐次授权，两者不冲突。
  2026-11-12 的 v6.0.0 变更在完成时为**未提交、未推送**（用户当时明确要求）；同日后续用户已明确
  授权提交与普通快进推送，本条关于「何时提交」的待决部分已解决，推送目标为 `origin/main`。
- **运行时残留测试与历史备份的长期保留策略**。
- **Phase 4 剩余范围**：Reviewer 自动派发与可信复核记录升级仍需单独授权与实现。
  (v6) PARTIAL 推进已由第 30 条以本地派生实现；SOL 自动重判/收口已退役，不再属于剩余范围。

46. **正式 G4 切换与旧 Reviewer 体系退役（2026-11-15，阶段九）。**
    用户明确授权把正式 G4 切换到阶段七/八验证过的候选链，并退役旧 Reviewer 专属机制。
    已确认：

    - `copilot_auto._ingest_review` 不再从信封自述或旧宿主复核取正式资格；`risk=high`
      且 `g4_shadow` 状态 `attested`、`new_g4_eligible=true` 时才写
      `g4_eligible=true`/`g4_source="candidate"`，并在同一状态写入中消费 attempt。
    - `governance._review_trust_problems` 只接受 `g4_source="candidate"` 且
      `candidate_g4.eligible=true` 的记录；旧 G4 记录不参与新放行。
    - 旧全局 Reviewer Profile（源码 `agents/reviewer.md` 与运行时
      `~/.zcode/agents/reviewer.md`）已删除；工作区 `.zcode/agents/reviewer.md`
      （Read/Grep/Glob，无 Bash）是唯一 Reviewer Profile。
    - `native_bridge` 的 Reviewer Bash 白名单、`native_agent` 的 rollout 强依赖/旧会话与
      宿主记录重复校验入口、重复证据计算、`preflight-commands` 一并删除；Reviewer 的
      身份、工具调用与原始输出只从宿主 metadata + SQLite 取证，由 `g4_attest` 独立核验。
    - `sync_runtime.py` 不再分发 Reviewer；基线清单只覆盖 Skill。
    - 高风险任务必须在 `start_state`/`amend_contract` 显式声明 `test_policy`；
      `create_execution_binding` 拒绝没有 captured 合同策略的高风险任务，避免调用方
      自选测试命令形成正式 G4。
    - G1–G4 标准、fail-closed、attempt 绑定、原始输出持久化、一次性消费、合同
      `test_policy` 与四层测试证据均不降低；历史 attestation、旧台账与审计只读保留。
    - 回退使用普通 revert，不删除已消费 marker/新 attestation；不使用 force push。
      依据：用户阶段九授权；阶段八切换准入 PASS；旧机制与新链重复且旧链依赖 rollout。

47. **复核方权限证据与 Profile 身份解耦（2026-11-15，v6.6.0）。**
    用户要求把独立复核原生化，删除 Copilot 专用 Reviewer Profile。调查确认 ZCode
    3.18.2 的 Agent 工具没有派发期 `tools` 参数，宿主只在 Agent Profile frontmatter 上
    强制 `tools`/`disallowedTools`；内置 `general-purpose` 为 `*`、`Explore` 与官方插件
    Agent 都含 `Bash`。因此本次只完成“判定口径去标识化”，Profile 文件保留。已确认：

    - 只读边界唯一依据是宿主 `profileSnapshot` 派生的有效策略：`tools` 精确等于
      `Read/Grep/Glob`、`disallowedTools` 含 `Write/Edit/Bash`、无 skills/MCP、
      `permissionMode` 缺省/空（项目级快照通常不含该字段）或 `default`/`plan`。
      Profile 名称、来源、路径只作记录事实。
    - `g4_attest` 不再强制 `source=project`、工作区 `.zcode/agents` 路径或用户目录；
      CLI 的 `--allowed-profile-source`/`--allow-user-profile` 一并移除。Profile 文件
      仍须存在且正文等于快照 `systemPrompt`，缺失即 `profile_path_missing`（fail-closed）。
    - 复核信封新增 `reviewer.profile`（由 metadata 快照派生）；`native_bridge` 缺失或
      非只读 → `reviewer_profile_invalid` / `reviewer_profile_not_readonly`。
      `governance` 与 `test_execution` 同步改为策略判定；执行信封必须携带
      `executor.profile`（缺失 → `executor_profile_invalid`），等价只读策略 →
      `executor_profile_readonly`。
    - 工作区只读 Profile **保留**：在宿主支持按派发指定工具前，它是唯一可被宿主验证的
      只读载体。删除它会让 G4 无法成立，不属于该轮授权内的“移除”。重新评估的触发条件：
      ZCode 支持派发期工具白名单，或内置只读 Agent。v6.6.1 已按用户授权把它通用化为
      `independent-readonly.md`（见第 48 条）。
    - 历史记录：旧复核记录没有 `reviewer.profile`，收口/增量基线检查会按
      `native_review_profile_invalid` 处理；需要增量复核前先做一次完整复核。
    - 依据：用户 2026-11-15 授权与边界（原生接口无法可靠限制时不得仅凭 Prompt 声明
      只读、不得删除现有 Profile、保留 G4 fail-closed）；真实 E2E `task-e2e-v66` 以
      `independent-readonly` Profile 完成候选 G4 与自动收口。

48. **通用只读权限 Profile 取代 Reviewer 专用 Profile（2026-11-15，v6.6.1）。**
    用户确认接受一个最小化的通用只读 Profile，因为 ZCode 3.18.2 仍不支持派发期工具
    白名单。已确认：

    - `.zcode/agents/reviewer.md` 删除，新建 `.zcode/agents/independent-readonly.md`；
      权限保持 `tools: [Read, Grep, Glob]`、`disallowedTools` 含 `Write/Edit/Bash` 与
      Agent/Task/WebFetch 等、`permissionMode: default`、`injectAgentsMd: false`。
    - Profile 只保留通用只读行为约束（只读、不扩范围、给事实/位置/证据、证据不足要说明），
      删除 Reviewer 身份、复核流程、输出契约与生命周期；`review-json/v2` 的格式要求改由
      主 Agent 的派发 prompt 提供。
    - 同一个 `independent-readonly` 子代理既可用于普通只读调查，也可用于独立复核；是否
      派生子代理、派几个、是否复核由 ZCode 主 Agent 自主决定，Copilot 不设固定轮次。
    - G4 继续只验证宿主实际生效的工具权限与 Session/attempt/证据/输出绑定，不依赖固定
      Profile 名称或路径（v6.6 已实现，本轮不重写）。旧复核记录的业务语义（`reviewer`
      字段、findings、verdict、正式 REVIEW）保留。
    - 项目级 Profile 由工作区加载，`sync_runtime.py` 不分发；旧全局
      `~/.zcode/agents/reviewer.md` 不恢复。

49. **PWW 自动接入、用户接受与原始结论分离（2026-11-15，v6.7.0）。**
    用户要求解决 PWW 依赖执行 Agent 手动登记、接受后无端到端验证、收口丢失原始质量
    结论三个问题。已确认：

    - **机器可读契约**：verify 报告固定输出 `<!-- copilot-verify-result/v1 -->` 与 JSON
      块（`report_id`、`generated_at`、原始 verdict、warnings、residual_risks、unverified、
      `acceptance_required`、`acceptance_status`、`checks`、`subject`）。Copilot 只认
      该结构（纯 JSON 无标记也拒绝）；缺字段、PWW 带未验证项或 blocking/major、报告自报
      accepted、PWW/PASS 的 `checks` 不全 true、合同条件未核销都 fail-closed，不从正文
      关键词推断。缺 `generated_at` 或重新验收未产生新报告时间时拒绝接入。
    - **自动登记**：`report --verify-report` 接入报告；PWW 自动创建一个用户接受完成条件
      （`acceptance` 元数据），绑定 `report_sha256`、W/R 集合、`subject` 摘要与当前
      合同/条件摘要。同一报告重复接入按内容摘要幂等；新报告替代旧报告时旧接受不继承。
    - **G2 强制与用户边界**：G2 独立检查最新生效质量报告与接受绑定；未接受
      （`pww_acceptance_pending`）、部分接受（`pww_acceptance_partial`）、目标/合同/
      条件/警告变化（`pww_acceptance_stale`）、最新结论非 PASS
      （`quality_verdict_not_pass`）均拒绝收口。只有 `accept --by user --quote` 能登记
      接受；执行方、子代理、verify、Copilot 不得代接受，`decide`/`criterion` 不能替代。
      部分接受保持 pending，剩余 W/R 必须继续确认。
    - **原始结论分离**：`closure.verdict` 对已接受 PWW 写 `pass_with_warnings`，
      `closure.quality` 保留 `raw_verdict`/`report_id`/接受范围/时间；历史收口无质量
      报告时 `quality.verdict=unrecorded`，不伪造接受。`quality` 命令与 `closure-check`
      均展示该字段，禁止只凭 `closure.verdict` 判断质量结论。
    - **失效与一致性**：任务 `reopen` 后旧 PWW 接受立即失效（`pww_reverify_required`），
      需重新验收并再次取得用户接受；G2 还核对接受记录、`acceptance_history`、接受证据与
      条件状态一致，报告内容摘要/质量报告集合被手工改写（`quality_report_tampered` /
      `quality_report_state_inconsistent`）时 fail-closed。
    - **限制（诚实披露）**：CLI 无法从进程层证明接受来自用户；`accept` 以
      `--by user` + 用户原话 + 绑定摘要记录为 `origin=user-declared`，审计可查。伪造
      属于授权越界，不是 Copilot 可机械阻止的能力；宿主/执行方仍须按 verify §4.1
      只登记用户明确表达。状态文件仍按本地可信输入处理：直接改写 state 可伪造任何
      记录（与现有证据/条件同一边界），G2 只检测结构与绑定不一致，不提供防篡改证明。
      报告 `subject` 不核对当前工作区；新 PASS 报告按最新结论替代旧结论。高风险任务
      接受会改变条件状态与最终证据摘要，须在最终 G4 之前完成接受登记。
    - **不改变**：G1–G4 标准、正式 REVIEW 授权规则、状态机与执行后端默认值；不引入
      外部模型、专用 Reviewer、额外数据库或审批层。
    - **规则同步**：`~/.zcode/AGENTS.md` 第 85 行原“`decide`/`report` + 必要时
      `contract --amend`”的旧手工路径已最小改为本机制（自动登记 + `accept`），备份
      `AGENTS.md.bak-20261115-pre-pww-automation`。
    - 依据：用户 2026-11-15 任务书（PWW 自动识别/登记、用户接受真实性、原始结论保留、
      端到端闭环与严格边界）。

50. **质量报告替代关系与代码范围绑定（2026-11-16，v6.7.1）。**
    专项评估确认 v6.7.0 存在两处实质缺陷：新 PASS 可无条件替代旧 PWW（绕过用户接受），
    质量报告未绑定实际代码范围（代码变化后仍可收口）。已确认：

    - **显式替代**：报告新增 `supersedes_report_id`、`resolved_warning_ids`、
      `resolved_residual_risk_ids`；存在生效报告时必须明确指向它，目标必须是当前报告。
      未知字段拒绝，不再静默丢弃替代字段。
    - **覆盖与继承**：旧报告未解决 W/R 必须在新报告中继续列出（继承，PWW 重新接受），
      或在 `subject_digest` 与警告来源完全一致时声明解决。PASS 不能携带未解决项；
      部分覆盖、错误目标、subject 不一致均拒绝。未解决项沿替代链持久化，FAIL/PARTIAL
      不能把旧未解决项“洗掉”；旧接受记录保留但不继承。已由用户接受的 W/R 视为已解决，
      不要求新报告继承；新报告出现的新 W/R 仍需重新接受。
    - **代码快照**：代码类报告（声明 `commit`/`files`/`diff_sha256`/`code_scope_sha256`）
      必须用 `code_scope_capture.py` 在 verify 时捕获 `commit`、`dirty`、
      `code_scope_sha256` 与变更文件；`files_paths` 是可直接写入 `subject.files` 的字符串
      数组，重命名同时含新旧路径。接入时以 `--workspace` 重算并比对，G2 收口前再次
      重算，HEAD/变更集/声明范围漂移一律拒绝。纯文档报告不要求快照。已登记证据文件
      **不**从代码快照排除：证据位于工作区内且发生变更时同样必须声明，避免用
      `evidence --add --file` 把已修改源文件从快照中隐藏。
    - **接受条件范围**：只有 PWW 创建用户接受条件；FAIL/PARTIAL/BLOCKED 不创建，
      其未解决项仍沿替代链保留。`derive_work` 只在最新报告为 PWW 且绑定当前时派生
      `AUTO-ACCEPT`，否则派生 `AUTO-QUALITY`。空操作 `contract --amend` 保留原接受
      记录，不重置条件。
    - **G2**：新增替代链/覆盖完整性/代码范围/接受记录一致性检查（
      `pww_supersede_*`、`pww_superseded_unresolved`、`quality_code_scope_*`），
      并重算被替代报告摘要（`pww_supersede_target_tampered`）与报告结构
      （`quality_report_state_invalid`）；PASS 绑定变化报 `quality_binding_stale`。
      G4 代码快照只排除未跟踪证据产物，已跟踪源文件即使登记为证据也进入快照；
      执行信封与 review attempt 共用 `safe_path_excludes`，执行信封固化
      `code_scope_excluded_paths` 供 attempt 复用；旧信封回退到双候选快照。排除集只接受
      治理路径或已登记且存在的证据；未被快照排除的工作区内 `--output` 直接拒绝，报告
      文件必须放在任务目录或工作区外；G1–G4 标准与高风险 G4 绑定不变。
    - **历史兼容**：v6.7.0 报告无替代/代码快照字段时按旧载荷重算摘要；**v6.7.0 报告缺少
      `generated_at` 时旧载荷不写入空串**（当时没有该字段）；绑定摘要同时接受“旧口径
      （无 subject_digest）”与“过渡口径（含 subject_digest）”，避免历史 PWW 因升级被
      误判 stale；旧接受记录没有 `acceptance_history` 时，仅在 `ingest_version` 缺失的
      历史报告上回退到“接受记录 + 条件 + 证据”一致性校验。新报告一律使用 v6.7.1 契约。
      warning/residual 项内的未知字段同样拒绝，不静默丢弃。
    - **生成时机边界**：`subject.code_scope_sha256` 是 verify 报告生成时声明的代码摘要，
      已进入 `report_sha256`；Copilot 在接入时重算当前工作区，生成后/接入前代码变化会
      因摘要不一致被拒绝，G2 收口前再重算检测后续漂移。Copilot 保存的 `code_scope` 明确
      标注 `capture_source=copilot-ingest-recompute`、`captured_at`，只是接入时重算快照，
      **不冒充生成时快照**；生成与接入之间“改动后又完全还原”无法在无可信宿主事件时
      区分，属已披露限制，不用伪造时间证明掩盖。
    - **工作区身份**：任务工作区优先取 `start --workspace`；未显式绑定时从 native
      execution binding、合同来源、已登记证据所属 git 仓库、任务目录唯一派生。接入时
      对 `--workspace` 做 expanduser/abspath/realpath 并归一到 git root，必须与任务绑定
      一致；无法唯一确认或指向另一个仓库时 `quality_code_scope_workspace_unbound` /
      `_mismatch` 失败关闭。`binding_sha256` 对 v6.7.1 报告额外绑定 `report_id` 与
      `workspace`，工作区变化使旧接受失效。纯文档报告不要求工作区。
    - **真实历史验证**：2026-11-16 对 `/tmp` 中 9 个真实 v6.7.0 状态做隔离复制后验证：
      已接受的 PWW/PASS 任务 `closure_check` 通过；FAIL 任务保持 `quality_verdict_not_pass`；
      已失效 PWW 任务保持 stale/reverify；旧绑定摘要匹配；旧状态不会被伪造成已接受。
      另在副本上完成“v6.7.0 已接受 PWW → reopen → v6.7.1 报告替代 → 用户接受 →
      CLOSED/pass_with_warnings”升级链路。复制件不进入仓库，原始历史文件未修改。
    - **信任边界**：用户接受仍是 user-declared 记录，不是密码学身份认证；代码快照证明
      接入/收口时与报告一致，不证明报告生成时刻（无可信时钟）。报告来源真实性仍由
      verify/执行方负责。
    - 依据：用户 2026-11-16 专项评估与 v6.7.1 修复任务书。

51. **独立复核效率与收敛（2026-11-16，v6.8.0）。**
    **历史条目**：其中 G4 / Reviewer 停止与重入口径已随 v8.0.0 退役；当前执行依据见
    第 58 条与第 57 条（v8.4.0）。
    真实任务暴露出复核重复启动、修复后无条件重跑完整复核、同一 finding 跨轮重复、
    minor/info 重开、派发失败/上下文恢复重复派发等问题。已确认：

    - **风险准入**：`review-admission` 在本地判断是否需要独立复核。`risk=high` 恒需 G4；
      普通风险默认 `not_required`，只有声明 `security`/`permissions`/`core-logic`/
      `data-integrity`/`architecture`/`global-execution`/`production`/`release` 等实质
      触发因素才建议派发。文案、格式、纯文档、注释与确定性测试可覆盖的局部修改不派
      Reviewer；不因文件多、步骤多或代码量大机械触发。ZCode 仍可对复杂非高风险任务
      自主选择一次只读复核，但准入判断必须留下依据。
    - **一次完整复核 + 停止**：PASS 回填写入 `review_stops`（目标摘要、代码范围、
      findings 计数）。同一目标/代码范围的再次 attempt 直接 `review_not_needed`；上轮
      PASS 后只有文档/格式文件变化时 `review_not_needed_docs_only`；不为 minor/info
      或“Reviewer 还能提建议”重开任务。代码、目标或证据实质变化后才允许重入，并必须
      声明 `blocking-fix`/`major-fix`/`code-changed`/`scope-expanded`/
      `evidence-changed`/`risk-changed`/`security-fix`/`concurrency-fix` 之一与原因，
      记录到 `review_admissions`；增量复核（代码范围未变）不受重入触发限制，但覆盖与
      基线信任仍 fail-closed。
    - **Finding 稳定身份与生命周期**：复核 findings 合并进 `finding_ledger`，稳定 ID
      为 `F1..Fn`；显式 id、归一化 `root_cause`、同文件+摘要相似度共同识别同一问题，
      换表述/换编号不产生重复条目。状态 `open → fixed → verified → closed`；`fixed`
      仅表示已改，`verified` 才表示修复被定向验证；`fixed`/`verified` 必须有证据，
      `closed` 只能从 `verified` 进入。已验证/已关闭问题无新证据再次出现只记
      `rereported`，有新证据才 `regressed`。未闭合 blocking/major 阻断高风险 G4 与
      普通风险 G2；minor/info 不阻断、不派生复核。
    - **定向复验取代默认重跑**：`open`/`regressed` finding 派生 `AUTO-FIX-<F>`，
      `fixed` 未验证派生 `AUTO-VERIFY-<F>`：只运行对应定向测试/检查、登记证据并
      `finding --status verified`，不重新派发完整 Reviewer。只有变更范围实质扩大、
      原结论依赖的代码变化、跨关键路径的新问题或高风险修复改变整体结论时，才重新完整
      复核。G1–G4、fail-closed、attempt/宿主绑定、证据与 PWW 接受规则未放宽。
    - **调度幂等与失败恢复**：同一工作项/执行结果/目标/代码范围/scope/证据清单的未消费
      attempt 直接复用；`derive_work` 对同一缺口已有 `pending`/`running` 工作项时不再
      派生 `-R2`/`-R3`；派发失败、超时或上下文中断时，未消费 attempt 可继续使用，
      已消费 attempt 不能重放；不为普通瞬时错误无限重试，也不伪造 PASS。
    - **度量**：`review-metrics` 新增完整/增量复核次数、准入与停止次数、Finding 台账、
      `rereported_findings`、`incremental_new_blocking/major`、`no_information_reviews`、
      首次完整复核耗时、总复核耗时；正式 REVIEW、原生复核与 G4 仍分别计数。
    - **信任边界**：准入/停止判断基于本任务的真实状态与代码快照，不依赖 Reviewer 自述；
      文档级变化识别按扩展名，不能证明改动语义；定向测试证据仍由 ZCode 负责真实性，
      Copilot 只做登记与门禁重算。
    - 依据：用户 2026-11-16《Copilot 独立复核效率专项优化与源码改造》任务书。
    - **独立复核后修正（2026-11-16）**：首轮独立只读复核发现两处阻断与四处实质问题，
      已修复。`dropped` 只允许 minor/info；blocking/major 只能修复后 `verified` 或由新的
      独立复核 `resolved`，执行方不能用一句 note 清掉门禁。参考性复核
      （`g4_eligible=false`）只能新增/重复报告 finding，不能把已有问题改成
      `verified`；若把已关闭的 minor/info 提级为 blocking/major，则允许标为
      `regressed` 重新阻断（不是清除）。生命周期推进只来自正式 G4（且 candidate
      可用）或带证据的 `finding` 命令。准入与重入共享 trigger 词汇（`security` 与
      `security-fix` 双向可用），
      同一目标/代码范围仍允许用 `--trigger` 显式重入；停止标记只在对应复核仍 PASS、目标
      一致、高风险 G4/candidate 可用时生效，失效 PASS 不再阻止恢复。高风险 G4 的 tracked
      文档变化仍需重新 G4（代码范围绑定），`.csv` 不再按纯文档处理。`review-admission`
      支持 `--workspace/--base/--record`，可实际比较代码范围并给普通风险复核留痕；
      `verify` 的 finding 证据改为重读文件并校验摘要。首轮复核另指出 ID 冲突、相似度比较
      不对称、AUTO-FIX 重复派生与 candidate 异常半成品，均已修复并由新增测试覆盖。
    - **第二轮定向复核后修正（2026-11-16）**：再次修复三条实质问题：已按 minor 关闭
      （`dropped/verified/closed`）的 finding 后续被提级为 major/blocking 时，用
      `resolved_severity` 重新阻断并（正式复核）标记 `regressed`，不能因旧状态跳过门禁；
      目标摘要变化时保留“曾有 PASS”的 stop 信号，重入仍必须声明 trigger，只有目标未变
      但复核失效（证据漂移/candidate 不可用）才移除 stop；`review-admission --workspace`
      与 execution/attempt 使用同一证据排除集，避免同一快照因排除口径不同被误判为变化。
      `root_cause_aliases` 参与匹配，准入记录补充 `reentry_allowed`/`reentry_code`/`base`。

52. **Agent 调度以主代理为默认，内置子代理按需；G4 只读能力不因便利性放宽（2026-11-16，v6.9.0）。**
    依据：用户《Copilot Agent 调度与原生子代理机制优化专项》任务书；ZCode 3.18.2 宿主源码、
    真实 `metadata.json`/SQLite 记录与 486 个原生子代理历史会话。已确认：

    - **默认主代理执行**：简单修改、单模块开发、连续调试、局部测试修复、构建与最终集成、
      方案已明确实施，以及不值得独立上下文的任务都由主代理直接完成；不为了体现协作强制
      调用子代理，不设调用比例、默认 Token 预算或强制审批。
    - **按需子代理**：`Explore` 只做独立只读调查（跨模块/调用链/改动前风险/独立上下文检查），
      派发时必须提供调查目标、文件范围、项目背景与预期证据；它不注入 AGENTS.md，主代理必须
      显式提供相关约束。`general-purpose` 只承担范围/文件边界/完成条件明确、与主代理无不可控
      写入冲突、并行收益明显的独立交付物；它拥有完整工具与 MCP，不能当作只读复核者。
      通常 0–2 个是合理起点，不是配额；内置子代理不能再创建子代理。
    - **调度建议的否决顺序**：`agent-policy` 只是只读建议，判定顺序为“子代理不可用 →
      主代理；写入冲突 → 主代理；`research_only` → `Explore`（只读调查绝不交给全工具
      general-purpose）；独立交付物需并发且有收益才建议 general-purpose；其余 → 主代理”。
      先否决再选择，避免只读调查被派给可写代理。
    - **内置能力基线（ZCode 3.18.2）**：`Explore` 工具集为
      `Bash,Glob,Grep,Read,WebFetch,WebSearch,TodoWrite`、`injectAgentsMd=false`；
      `general-purpose` 为 `tools=["*"]` 并继承 MCP。宿主 `Agent` 参数没有按派发覆盖工具的
      入口，也没有 OS 级只读沙箱；子代理**completed** 的 `Bash` 记录为 `read_only=0`
      （失败调用可能为 `NULL`）。宿主写工具集合为 `Write/Edit/ApplyPatch/Bash`，执行类
      `js*` 与代理类 `Agent/Task` 同样能改文件；Profile 级写能力用“已知只读工具集”反向
      判定，**未知工具一律按可能写入处理**，不靠手工维护写工具清单。
    - **G4 不放宽**：高风险 G4 仍要求宿主有效策略精确为 `Read/Grep/Glob`、显式禁用
      `Write/Edit/Bash`、无 skills/MCP；内置 `Explore`（含 Bash）与 `general-purpose`（全工具）
      都不合格。新增 `native_agent.py capability --metadata ...` 只读诊断实际权限与 G4 资格
      （`g4.executor`/`precheck_only`/`codes`/`remedy`）与子会话 `host_evidence`：先确认
      会话存在于宿主 `session` 表（否则 `session_not_found`，不与“0 次调用”混同），再按
      工具名或 `read_only=0` 统计写能力调用，未知未分类调用单独告警。它不派发、不写状态；
      `g4.executor` 只是策略预检，Profile 文件/正文一致性、会话与 prompt 绑定、工具调用与
      原始输出仍由 `g4_attest` 核验，不代表 G4 已通过。没有可证明
      的只读能力载体时保持 fail-closed，并如实报告为宿主/治理能力缺口，不伪造 PASS，不把
      general-purpose 当 Reviewer，也不新建自定义只读子代理补位。
    - **Profile 发现根因**：宿主在会话/进程 bootstrap 时扫描 `~/.zcode/agents`（user）与
      `<会话工作目录>/.zcode/agents`（project，含 additionalDirectories 命名空间），后加载
      覆盖前者；Profile 变更不会热更新到已启动会话；Desktop 的
      `subagentsReadRuntimeConfig` 返回 `built-in-fallback` 时只有内置 Agent；未知
      `subagent_type` 返回 `UNKNOWN_AGENT_TYPE`，不会静默回退。历史 `profile_tools_not_exact`
      来自实际派发的 Profile 不精确（旧 user `reviewer` 含 Bash 153 次、`Explore` 153 次、
      `general-purpose` 109 次真实快照），是正确拒绝，不是名称匹配 bug。判定始终只看有效
      工具策略，名称/来源/路径只作记录事实。
    - **失败与持续推进**：子代理不可用、派发失败或返回 PARTIAL 时主代理继续可独立完成的
      工作；不原样重复同一失败派发；同一缺口已有 `pending`/`running` 工作项时不复制任务；
      连续失败派生 `AUTO-REPLAN` 换实质不同的路线。普通任务不因 Agent Profile 加载失败而
      BLOCKED；G4 能力缺口与业务源码缺陷分开报告。
    - **保留**：任务合同、状态管理、证据与 SHA、G1–G4、PARTIAL 推进、上下文恢复与最终收口；
      不新增自定义子代理、不修改 Provider/模型路由/账户、不新增 MCP、不引入外部 Reviewer。

53. **复核按风险三级准入；工具请求不等于实际执行（2026-11-16，v6.10.0）。**
    **历史条目**：“`risk=high` 恒为 required（G4）”与“G1–G4 门禁”已被 v8.0.0 取代；
    当前门禁为 G1–G3，独立复核由 SOL advisory 承担，见第 58 条。
    - **三级策略**：`risk=low`（文档/文案/样式/简单修复/小范围既有模式改动）与
      `risk=medium`（普通开发/多页面 UI/常规重构；历史 `normal` 等价）默认
      `not_required`，由主代理完成实现、自检与测试；只有声明实质触发因素
      （`security`/`permissions`/`core-logic`/`data-integrity`/`architecture`/
      `global-execution`/`production`/`release`）且独立视角确有收益时，才派一次定向
      只读复核。`risk=high` 恒为 `required`（G4），G1–G4 门禁不降低。正式 REVIEW 仍
      只在用户明确授权时登记，不因风险等级推定授权。
    - **不建评分体系**：复用风险标签与既有触发因素，不新增评分模型、决策 Agent、
      逐层审批或固定复核轮次；低/中风险无触发因素时直接执行，不建立复核计划。
    - **请求 ≠ 执行**：宿主 `tool_usage` 分为 `completed`、`denied_not_executed`、
      `executed_failed`、`execution_unknown`。只有错误类型为策略/权限/工具缺失、诊断列
      （`duration_ms`/`output_bytes`）存在且为零、无退出码时，才认定“拒绝且未执行”；
      诊断列缺失按 `execution_unknown` fail-closed。
    - **拒绝不失效**：被拒绝且未执行的 `Bash`/`Write`/`Edit` 请求不计入 G4 白名单违规、
      不触发只读/副作用检查、不消耗有效 attempt，原会话继续用 `Read/Grep/Glob`；一次
      拒绝不触发重新派发。实际执行写/执行工具仍不符合 G4；`running`/`cancelled`/证据
      缺失一律 fail-closed；同一工具反复被拒绝记录 `repeated_denied_calls`，停止无效
      重试，必要时终止会话并新建只读复核。
    - **G4 权限不变**：仍是 `Read/Grep/Glob` + 禁用 `Write/Edit/Bash`；不新建沙箱、不修改
      宿主安全策略、不扩大子代理写入权限。`host_records.tool_execution_state()` 为
      `g4_attest`、`native_agent review` 与 `capability` 的唯一判定入口。

54. **效率与性能专项：一次命令一次快照，同步后预编译字节码（2026-11-16，v6.11.0）。**
    - **问题证据（升级前实测，400 文件 / 60 变更的基准工作区）**：单条命令约 200ms，
      其中约 130ms 是源码重编译——文档命令统一用 `python3 -B`，`-B` 禁止写 `.pyc`，
      但没有有效 `.pyc` 时每次都要重新编译 `governance.py`（80ms/231KB）等模块。
      `closure-check` 对同一工作区做 **2** 次完整代码快照（各约 60ms），
      `drive` 到 PASS 的路径最多 4 次；`derive_work` 对每个 PWW 接受条件各做 1 次；
      每次快照 4 个 git 子进程（`rev-parse` ×2、`status`、`submodule status`，各约
      13ms），`_task_workspace_info` 还会对每个证据路径各跑一次 `git_root`。
    - **决策**：只做“同一次命令内复用只读结果”的优化，不改任何判定规则、门禁、
      证据绑定或漂移语义。
      - `code_scope.capture_code_snapshot(..., cache=None)`：`cache` 为单次命令的
        复用容器，键为 `(workspace, 排除集, base)`；命中返回深拷贝，避免调用方
        改写污染；`code_scope_problems` 同样接收 `cache`。
      - `governance.closure_check/_evaluate_core/evaluate/render_status/derive_work/
        close_task/quality_summary/_gate_quality/_gate_code_scope/_gate_criteria/
        _gate_review/review_attempt_problems/_review_trust_problems/
        _eligible_review/_incremental_review_problems` 增加可选 `cache`；
        `drive`、`status`、`closure-check` 命令入口创建并复用一份。
        **库调用与测试默认 `cache=None`**：漂移检测、篡改检测仍逐次重算，
        不继承任何旧快照。
      - `_gate_criteria` 重读证据文件时按 `(path, mtime_ns, size)` 去重，
        同一文件被多条条件引用只算一次（文件在进程内被改写会重新计算）。
      - `capture_code_snapshot` 合并 `rev-parse --show-toplevel HEAD`（失败才分开
        重试，空仓库行为不变）；`code_scope.git_root()` 按起始目录缓存成功结果
        （不缓存“非仓库”）。
      - **否决**“无 `.gitmodules` 就跳过 `git submodule status`”：实测该调用在 index
        含 gitlink 而缺 `.gitmodules` 时以 128 失败，原行为是快照不可用（fail-closed）。
        跳过会把未初始化/未声明的 gitlink 目录静默移出代码范围，为省一次子进程降低
        强度不值得。保留无条件调用并加回归测试。
      - `sync_runtime.py --apply` 同步后对运行时 `scripts/*.py` 执行
        `compileall`（构建产物，`__pycache__`/`.pyc` 本就不在分发集合内，不影响
        `--check` 一致性）。`-B` 允许**读取**已有 `.pyc`，因此命令启动不再编译。
    - **不采纳**：去掉文档里的 `-B`。`-B` 让每次执行都从源码编译，是当前唯一的
      “绝不使用过期字节码”保证；预编译 + Python 自带的 mtime/size 校验已足够，
      无需靠关闭 `-B` 换取速度。
    - **实测（同一基准，重复 3 次取最小值，最终代码）**：`status` 204→96ms、
      `closure-check` 211→98ms、`review-metrics` 215→94ms、`handoff` 227→103ms、
      `review-admission` 275→159ms、`drive`（已接入 PASS 报告）311→166ms、
      `quality` 301→166ms、`report --verify-report` 540→282ms（含
      `code_scope_capture.py` 子进程）；运行时 CLI 单命令 253ms→115ms（有/无预编译
      字节码）。活动测试 799 条 63.0s（升级前 786 条 78.5s）、legacy 853 条 98.3s
      （升级前 93.7s）、T4 34/34 场景通过。没有远程模型调用、没有新增依赖、
      没有状态字段变化。

55. **G4 只读能力按宿主“有效会话状态”准入；plan 模式注入 Bash（2026-11-17，v6.12.0）。**
    依据：ZCode 3.18.2 宿主源码、532 个原生子代理 metadata、`db.sqlite` 真实记录与本轮
    一次只读子代理实测。
    - **现场结论（不是沿用历史结论）**：工作区 Profile `.zcode/agents/independent-readonly.md`
      在当前会话真实加载：宿主 `profileSnapshot` 记录 `tools=[Read,Grep,Glob]`、
      `disallowedTools` 含 `Write/Edit/Bash`；44 个 `independent-readonly` 子会话的真实
      `tool_usage` 只出现 `Read/Grep/Glob`（`read_only=1`）；普通模式请求 `Bash` 返回
      `tool_not_found`（工具未注册），不是“请求但未执行”。因此 G4 只读载体可用，本轮
      实测 `capability` 输出 `g4.executor=true`。
    - **新发现：plan 模式会放宽有效工具策略**。父会话 `planEnabled=true` 时子会话继承
      plan 模式；一个 `independent-readonly` 子会话在 `planEnabled=true` 下真实执行了
      `git status --short`（`status=completed, read_only=0, side_effect_scope` 非只读），
      而同一 Profile 在 `yolo`/`build`（非 plan）下 `Bash` 不可用。因此“精确
      `Read/Grep/Glob`”不能只看 `profileSnapshot`：宿主给子代理注入的 `Bash` 不在
      Profile 里，却真实可执行。
    - **决策**：G4 准入增加子会话运行模式校验，只看宿主记录、不看 Profile 名称/路径：
      `host_records.session_execution_state()` 读取 `session_entry(runtime/execution_state)`；
      `planEnabled=false` 才继续。`planEnabled=true`、记录缺失、字段缺失/非布尔分别给出
      `host_session_plan_mode` / `host_session_state_missing` /
      `host_session_state_unknown`，`g4_attest`、`native_agent review` 与 `capability`
      一律 fail-closed；`agent-policy --g4-required --plan-mode` 直接返回“不可派发”。
    - **能力探测可复验**：`capability` 每次重新探测宿主版本（`app.asar package.json`，
      读不到时 `source=unavailable`，不缓存旧结论），并输出 `session_execution`；宿主升级或
      Profile/会话模式变化后重跑即可得到新结论。
    - **不重复无效派发**：最近一次 `g4_attestations`/`native_reviews` 的拒绝码属于
      `review_policy.CAPABILITY_REJECTION_CODES` 时，`derive_work` 派生
      `AUTO-G4-CAPABILITY`（先诊断/修正 Profile 或会话模式，仍不可修复时如实 block），
      而不是再派一个相同的只读会话；只看最近一次，环境修复后不会长期阻断。
    - **未放宽**：G1–G4、`fail-closed`、attempt/宿主记录/证据绑定、工具白名单、PWW 接受
      规则均不变；新增校验只会让原先“Profile 只读但 plan 模式可写”的场景失败关闭。
      不新增自定义子代理、不修改宿主安全策略、不扩大子代理写入权限。

56. **G4 载体架构合规：只接受 ZCode 内置子代理；当前宿主无精确只读载体 → G4 BLOCKED（2026-11-17，用户复核）。**
    **历史条目**：G4 已于 v8.0.0 正式退役，本条不再作为当前准入、派生或收口依据；
    历史记录只读保留。
    依据：用户《Copilot v6.12.0 G4 最终合规核验》要求；ZCode 3.18.2 宿主源码
    `rCi`/`aTe`/`brc`/`x3n` 与真实 metadata/DB；本机 `.zcode/agents/independent-readonly.md`。
    - **身份结论**：宿主加载器 `rCi` 把 `~/.zcode/agents` 标为 `source:"user"`、
      `<会话工作目录>/.zcode/agents` 标为 `source:"project"`；内置注册表 `aTe` 只有
      `general-purpose`（`tools=["*"]`）与 `Explore`
      （`tools=[Bash,Glob,Grep,Read,WebFetch,WebSearch,TodoWrite]`），二者
      `source:"built-in"`。`independent-readonly` 的真实快照为 `source:"project"`、
      `path=<repo>/.zcode/agents/independent-readonly.md`，是
      **项目级自定义 Agent 定义**，不是内置 Agent，也不只是内置 Agent 的权限配置。
    - **原生隔离能力结论**：`Agent` 工具参数只有 `description/prompt/subagent_type/
      run_in_background`，没有派发期 `tools`/`allowedTools`；子代理工具集来自 Profile
      `tools`（经父会话 `toolDisallowlist` 与 Profile `disallowedTools` 过滤）。会话级
      `--disallowedTools`/`permission.disallowedTools` 是**会话范围**，会同时限制主代理，
      不能作为只读复核的按派发隔离。宿主没有内置精确只读 Agent。
    - **RespondToCoordinator**：宿主给所有子代理无条件注入
      `RespondToCoordinator`（`agent.message.respond`、`sideEffectScope="session"`，
      只向父运行时队列发消息，不能读写文件或执行命令）；`x3n` 即使 Profile 禁用也会重新
      加入。按“工具集字面精确等于 Read/Grep/Glob”的口径，任何子代理都无法满足字面精确；
      按“无额外文件/命令能力”的口径不影响只读性。不得擅自把它加入白名单。
    - **决策**：正式 G4 载体必须是 `source="built-in"` 的内置子代理；项目/用户/插件
      Profile 即使工具集精确也只给出 `profile_source_not_builtin`，`capability`
      `g4.executor=false`、`architecture_compliant=false`，`native_agent review`
      （attempt 或 `risk=high`）与 `g4_attest` 直接拒绝。当前宿主没有内置精确只读载体，
      因此正式 G4 结论是 **BLOCKED**（`host_capability_missing`），不得用自定义 Agent
      或放宽权限制造 PASS。
    - **保留**：`.zcode/agents/independent-readonly.md` 作为通用只读排查辅助保留，不再
      作为 G4 载体；v6.12.0 的 plan 模式校验、execution_state 准入、能力探测与能力缺口
      派生继续有效。v6.12.0 的真实 G4 E2E 仅作为“技术只读链验证”，不作为合规 G4 证据；
      收口快照按本决策重新判定为不符合原定架构。
    - **后续条件**：宿主提供内置精确只读 Agent（或派发期工具白名单）后，重新运行
      `capability` 与真实 G4 E2E；在此之前 G4 保持 fail-closed / BLOCKED。

63. **SOL 收敛为默认认知引擎 THINK；REVIEW 仅在用户明确要求时执行（2026-11-18，v8.4.0，用户方案 A）。**
    **当前有效**（与文件前部同编号的 v7.0.0 历史条目区分）。
    依据：用户《Copilot SOL 默认认知引擎升级｜方案 A 落地》；本仓库 v8.3.0 现场。
    - **职责**：SOL 负责高价值认知（目标本质、根因、策略、取舍、风险、优先级、验证信号、
      再咨询条件）；ZCode 主代理是唯一工程执行与技术决策主体；Copilot 只做轻量治理与
      持续推进。SOL 不承担仓库扫描、工具操作、代码修改、测试、日志整理或台账维护。
    - **模式收敛**：`SOL_MODES=("THINK","REVIEW")`；CONSULT / PLAN 并入 THINK，
      `normalize_mode` 只做历史别名归一。`sol-advisory` 命令移除，新入口 `sol-think`。
      历史 `sol_reviews` / `sol_advisories` 只读兼容，认知记录按 THINK 计入覆盖。
    - **触发**：沿用确定性复杂度（0/1/≥2 信号 → low/medium/high）与合同覆盖判断；
      简单任务 0 调用；中高复杂任务形成初步理解后一次；只有升级型信号（`risk-high` /
      `replan-history` / `reopened`）或合同修订才追加。`sol_advice.action` 收敛为
      `none` / `reuse` / `think` / `review`。
    - **REVIEW 去自动派生**：高风险与收口阶段不再自动建议 REVIEW；唯一自动建议入口是
      `review-admission --review-request`（用户明确要求），正式 REVIEW 授权规则不变。
    - **输入预算**：THINK 材料上限 120,000 字符（提示 60,000）；REVIEW 保持 400,000。
      THINK 提示词要求目标/基线/已确认事实/已尝试方案/证据摘要/本次问题，不接收完整仓库
      或冗长日志。
    - **输出结构**：`copilot-sol-think/v1`：`judgment` / `essence` / `strategy`（字符串），
      `tradeoffs` / `risks` / `priority` / `verify` / `reconsult` / `unverified`（字符串
      数组）；类型不符或判断为空时拒绝消费。
    - **降级**：THINK 失败只登记 `sol_calls(status=failed)` 并输出
      `copilot-sol-think-degraded/v1`（退出码 0），主代理继续；REVIEW 失败仍返回真实非零
      退出码，不伪造结论。零工具、单轮、`gpt-6.2-sol` + `high`、CPA `127` 出口不变。
    - **未放宽**：G1–G3、fail-closed、授权边界、Provider / 模型 / 凭据配置均不变；
      G4 不恢复；不新增自定义子 Agent；不强制 Reviewer；SOL 仍不构成收口门禁。

64. **v8.4.0 全面评审加固：只修确认缺陷，不扩治理面（2026-11-18，现场评审）。**
    依据：用户《Copilot Skill 全面评审与架构效能优化》；本仓库 HEAD `2035755`、运行时与
    两个未跟踪知识交接文件的现场状态。
    - **SOL 成本保护**：pending 恢复按 subject 摘要匹配并单独保存 `subject_sha256`；建议命令
      的 `second_round`/`trigger` 与 `single_round_decision` 准入一致，合同修订不再给出会被
      拒绝的命令。
    - **状态完整性**：工作项 id 全任务唯一；`origin=g4-review` 历史动作不参与门禁/派生；
      reopen 使所有活动质量报告失效，普通 PASS 也必须重新验收。
    - **执行证据**：execution binding 必须证明 nonce 在本次 Executor prompt 中且会话创建时间
      晚于绑定；合同测试层在 ingest 时实际校验，合同 report/artifacts 必须是工作区内、存在
      且已登记的文件证据。
    - **manifest 口径**：source baseline 只记录 Git 跟踪文件，未跟踪本地文件不进入提交树；
      `--verify-baseline` 是可重复的只读校验。
    - **不变量**：不改变 Provider/模型/凭据、G1–G3、授权边界；不恢复 G4、不强制 Reviewer、
      不新增自定义子 Agent；未跟踪知识交接文件保持原样，不删除、不纳入本轮提交。

65. **PARTIAL 是连续执行状态；阻塞按工作项成立；阶段报告不是终点（2026-11-19，v8.5.0，用户专项评审）。**
    依据：用户《Copilot Skill 专项评审与升级：彻底解决 PARTIAL 提前停止问题》；复盘任务
    `ad-opt-sdk-2026-11-19`（`.copilot-tasks/ad-opt-sdk-2026-11-19/` 只有自由文本报告，
    无 state/contract/plan，未调用 `start`/`drive`；报告以“需要用户决策”收束）。
    - **根因三层**：规则层缺少强制入口与“报告后必须再求值”；机制层任何未解除 block 都会
      让 `ready_actions` 返回空并短路为 BLOCKED，`block` 无工作项范围，`report` 恒返回 0；
      执行层把 Copilot 当命名约定，未建状态、未 drive。
    - **语义修正**：PARTIAL = 仍有未完成但可继续的工作，是连续执行状态；PASS = 目标达成、
      证据充分；BLOCKED 只在剩余工作真的缺少授权/决策/资源/外部条件时成立。
    - **continuation 判定**：`evaluate` 附带 `required/action(execute|derive|close|wait|none)/
      executable/derivable/blocked_items/dependency_blocked/next_command/reason`；
      `record`/`rerun`/`criterion`/`report`/`block`/`unblock` 以 `EXIT_CONTINUE=10` 提示
      仍有下一步；`drive` 仅在 `required=false` 时以 11 等待。
    - **按工作项阻塞**：`block --work-item A2 [--criterion C2]` 只冻结 A2 与下游依赖，
      其余工作继续；`--scope task` 仅用于目标/资源整体不可推进；整体 BLOCKED 需要“全部
      剩余工作受阻且无可推进的未闭合条件”。`unblock` 把冻结项恢复为 pending。
    - **派生收敛**：被卡住的条件不派生 `AUTO-C<n>`；替代路线（`AUTO-REPLAN`）执行中不再
      派生同路径的下一次尝试（最多 3 次）；替代路线已结束而缺口仍在时派生新的
      `AUTO-REPLAN`，要求说明上一路线为何未闭合，不用通用 `AUTO-NEXT` 兜底。
    - **不变量**：G1–G3 与 fail-closed 不变；G4 不存在、不恢复；不新增自定义子 Agent、
      不强制 Reviewer、不设人为轮次/Token/复核数量停止条件；ZCode 仍是唯一执行与技术决策
      主体；`start`/`drive` 是任务进入状态机的唯一入口。

66. **SOL 恢复为按生命周期的默认认知引擎：CONSULT / PLAN 独立，REVIEW 仅用户明确要求（2026-11-20，v9.0.0，用户专项）。**
    依据：用户《Copilot SOL-first 默认认知引擎专项升级》；本仓库 HEAD `d3990c5`、
    运行时 v8.5.0 的现场状态。
    - **定位**：SOL 负责目标理解、问题本质、路线与取舍、风险与调查方向；ZCode 主代理仍是
      唯一工程执行与技术决策主体，可采纳/修改/否决，不机械服从也不因 SOL 跳过现场调查。
    - **模式与别名**：`SOL_MODES=("CONSULT","PLAN","REVIEW")`，`COGNITIVE_MODES` 为前两者；
      `THINK` 只作读取别名归一为 CONSULT，不再作为独立模式暴露。CONSULT/PLAN 与 REVIEW
      共享单轮零工具管线、`sol_calls` 记录与审计，不进入 Finding 台账、不影响 G1–G3。
    - **生命周期 A–E**：起点 CONSULT（understanding）→ 调查后 PLAN（planning）→ 新证据/
      方案失败/范围或风险变化的动态 CONSULT（development）→ 高复杂阶段复盘（stage）→
      收口前综合判断（closure）。`start/contract --task-kind` 声明 16 类任务；简单/机械类型
      （trivial/mechanical/docs/format）0 调用，未声明按 `standard`（非简单）处理，默认走
      起点 CONSULT。没有硬性调用次数或 Token 上限；同一认知对象无新信息时复用，
      重复调用需 `--force --trigger --reason` 说明决策价值。
    - **采纳记录**：`sol-accept --call-id ... --status accepted|modified|rejected` 记录主代理
      结论，是事实记录，不改变阶段、不改变 G1–G3、不构成授权。
    - **统计**：`review-metrics` 的 `sol_cognitive` 输出覆盖率、CONSULT/PLAN/REVIEW 计数、
      失败数、重复率、采纳分布、usage 与 latency；缺失标记 `unavailable`，不估算、不虚增。
    - **失败语义**：CONSULT/PLAN 失败只登记真实原因并降级（退出码 0），不阻断工程推进；
      REVIEW 失败返回真实非零退出码，只有用户明确要求完成独立复核时才按 BLOCKED 报告。
    - **不变量**：零工具、单轮、`gpt-6.2-sol` + `effort=high` + `mode=standard`、CPA `127`
      出口、模型/强度回显校验；不换 Provider/账户/付费方案；G1–G3 fail-closed；G4 不存在、
      不恢复；不新增自定义子 Agent；不强制 Reviewer；敏感凭据不进入材料。

67. **SOL 采纳记录升级为可追溯的 v2 结构，证据关联只做提示不做门禁（2026-11-20，v9.1.0，用户维护任务）。**
    依据：用户《Copilot 增量维护：完善 SOL 采纳记录与证据关联》；现场 HEAD `971e330`，
    v9.0.0 的 `sol-accept` 只写 status/note/reason。
    - **问题**：实际任务中 SOL 建议、实际决策与采纳状态都齐全，但采纳记录没有直接关联
      E1/E2 证据，事后无法从采纳记录追溯到工程证据。
    - **结构**：新增 `copilot-sol-acceptance/v2`，字段 `decision`（ZCode 实际做法）、
      `rationale`（缺省回落 `reason`）、`delta`（modified 与原建议差异）、`evidence_refs`、
      `source_refs`、`evidence_note`、`advice_ref`（call_id/mode/stage/判断摘要/回复路径与
      摘要）。原建议不复制正文；旧字段与旧 CLI 参数保持兼容。
    - **证据口径**：登记时逐条解析 `linked` / `unresolved` / `archived`，汇总状态由逐条
      结果派生；未登记与已归档引用只作待核引用，不自动补登记、不进入正式证据链，也不改变
      `record`/`criterion`/`finding` 对已登记证据的要求。`source_refs` 仅定位，不称已核验。
    - **非阻断**：缺实际决策/理由/modified 差异、暂无证据、引用未登记或归档只产生 warnings
      与中文提示；登记成功、退出码 0，不改变任务阶段、完成条件或 G1–G3。E 编号格式错误
      属于输入错误，直接拒绝。
    - **重复登记与历史**：以最近一次为准，旧字段不隐式继承；每次登记的完整快照写入
      `history.sol_call_acceptance`（只增不改），`first_registered_at` 保留最初时间，
      `registration_count` 只计 v2 次数。旧记录只读可读、不计入质量分母、不迁移、不重写。
    - **统计**：`sol_cognitive.acceptance_quality` 分开报告 `complete_rate`（决策+理由+
      modified 差异）与 `evidence_link_rate`（至少一条 linked E），另列 source-only、无
      证据、待核、归档与排除的旧版记录数；零分母为 null。原 `acceptance` 四态与 `adopted`
      口径不变。指标只用于观察机制质量，不是验证率、KPI 或门禁。
    - **不变量**：SOL-first 生命周期、零工具、单轮、advisory、G1–G3、PARTIAL 续跑与授权
      边界不变；不新增模型调用、不新增审批门。

71. **项目上下文与长期记忆衔接：新增只读 Context Engine，四层信息一条数据流（2026-11-21，v9.4.0，用户专项任务）。**
    依据：用户《Copilot 项目上下文与长期记忆能力升级》，要求复用原生 Memory、Knowledge
    Manager 与 Task Memory，不重复建设、不新增模型调用、不改变授权与写入规则。
    - **现场事实**：`knowledge_handoff.py` 只做交接块校验与渲染，没有项目识别、召回或装配；
      SessionStart 快照只含 Copilot 状态，不含项目身份/工程基线/记忆可用性；实测 `Explore`
      与 `general-purpose` 的 system prompt 均无 Memory 段落与 `MEMORY.md` 索引，
      `injectAgentsMd=false`——子 Agent 不继承任何项目记忆。
    - **架构**：新增 `scripts/context_engine.py`，`resolve`（Git 根 + `sha256[:16]` 精确定位
      原生 Memory，缺 `absent`/不可读 `unreadable`）→ `recall`（knowledge-manager 白名单
      有界检索，零命中/失败/预算截断可区分，文件集摘要 + TTL 缓存，台账写任务目录）→
      `pack`（self 12k / sol 8k / subagent 5k 字符，按固定顺序分级裁剪）→ 交接或恢复；
      收尾 `capture` 生成带任务与证据溯源、去重前置、住所待判定的候选草稿。
    - **可信度**：命中带核验时间/`source_commit`；无核验标「视为未核实」，来源提交与当前
      HEAD 不一致标「基线漂移」；冲突统一「以现场为准 + 写明卡路径、差异与核验时间」。
    - **接线**：SessionStart(resume|compact) 追加项目现场/Memory 可用性/召回与交接命令
      （只读、失败省略、总长受既有上限约束）；`status` 人工输出加提示，JSON 契约不变。
    - **边界**：零模型调用、无网络、不建记忆库、不做语义检索；不写 Vault/原生 Memory；
      正式写入仍走 `candidate_write.py`/`vault_write.py` 与既有授权；G1–G3、PARTIAL 续跑、
      SOL-first advisory、G4 退役状态不变。
    - **取舍**：未自动在 `start` 阶段强制召回（会变成新的门禁与隐含成本）；未接管宿主
      `project_memory_extract`（职责在宿主）；未把 `knowledge_handoff` 并入新模块（保持
      交接块校验单一职责）。

72. **v9.5.0 持续推进：把“派生”变成可观察的调度事实，阻塞与恢复按项成立（2026-11-21，用户专项任务）。**
    依据：用户《Copilot 任务持续推进能力》专项，要求 PARTIAL 后必须真正调度、单项阻塞
    不冻结整任务、新授权能恢复、上下文中断后恢复执行而不是只给摘要；不得新增门禁、
    模型调用或付费资源。
    - **现场事实**：v9.4.0 的 `derive` 只返回动作列表，状态里没有领取/执行事实；
      `continuation` 在只剩单项阻塞或外部会话可执行项时会回退 `AUTO-NEXT`；
      `block --scope task` 无前置检查；`unblock` 不记录解除来源；SessionStart 只在绑定
      会话且 `continuation.required` 时输出快照。
    - **决定一：领取是调度事实，不是完成证明。** 引入 `state["claims"]`（owner/TTL/
      handoff_count），`ready_actions` 与 `derive_work` 尊重其它 owner 的领取，
      `continuation` 返回 `wait` 而不是空转派生；领取在记录、核销、阻塞、放弃后释放，
      过期自动失效。领取不改变 G1–G3，也不能替代 `record`/`rerun` 证据。
    - **决定二：阻塞按工作项成立，任务级阻塞须显式强制。** `block` 必须指明工作项或
      `--scope task`；任务级且仍有可执行项时无 `--force` 拒绝；强制时记录
      `ready_at_creation`/`forced_scope` 供审计。`unblock --by user --quote` 记录
      解除来源，`caller-declared` 只表示调用方声明，不构成凭证。
    - **决定三：恢复提示只读、不劫持。** SessionStart 对 startup/未绑定会话给指针而非
      完整状态，`UserPromptSubmit` 每轮提醒打开任务与授权判断规则；两者都不写状态、
      不自动绑定会话、不消费 Stop 次数，异常 exit 0。是否安装到用户级配置属全局变更，
      需用户单独授权，不由版本升级自动执行。
    - **决定四：`target_criteria` 不进入计划指纹。** 条件归属在计划 SHA 计算前剥离、
      动作创建后回填，保证 native dispatch 绑定的计划摘要不变，同时让派生项与合同条件
      一一对应。
    - **边界**：未引入自动派发子代理、后台守护或模型调用；`xmc=3` 的宿主续跑上限不变；
      G1–G3、SOL-first advisory、G4 退役状态不变；真实跨会话并发与真实宿主钩子注入
      仍属未验证项（见 `docs/STATUS.md`）。

73. **v9.5.0 宿主集成：钩子生效条件与工作单归属按真实现场修正（2026-11-21，用户专项验收）。**
    依据：用户《Copilot v9.5.0 宿主集成与自主持续推进闭环验收》，授权备份后修改
    `~/.zcode/cli/config.json` 安装 `UserPromptSubmit`，并用真实 ZCode 会话验证 A–E 场景；
    CLI 单元测试与直调钩子不算宿主验收。
    - **决定一：SessionStart matcher 必须包含 `startup`。** 宿主只在全新会话发
      `source=startup`，`resume|compact` 匹配器会让“新会话发现未闭合任务”这条路径永远
      触发不到钩子；`startup` 仍只给只读指针，不注入任务正文、不自动绑定、不强制续跑，
      因此不构成对旧任务的会话劫持。
    - **决定二：`<workspace>/.copilot-tasks/<task>/state.json` 是钩子可发现性的硬条件。**
      Stop / SessionStart / UserPromptSubmit 只扫描该目录且向上止于 Git 根；状态文件放在
      别处时 CLI 仍可手工推进，但不会自动续跑或恢复。`start` 对目录外路径给出提示，
      `references/workflow.md` 与 `SKILL.md` 同步写明，不再只当作“建议路径”。
    - **决定三：工作单的条件提示取本工作项真实归属。** `work_order` 原先把条件提示固定成
      `C1`；`target_criteria` 已能声明归属后必须优先使用它（`AUTO-C<n>` 次之，其余回退
      第一条未闭合条件并标明占位），多条件工作项追加“还对应 Cx、Cy”提示；否则代理会把
      A2 的证据记到 C1 上，形成错误但“通过”的核销。
    - **决定四：`handoff_count` 跨过期租约累计。** 中断/崩溃后由另一会话接管仍记为第 2 次
      交办，保留“反复失败”的提示意义；释放（record/block/drop）后重新领取仍从 1 计数，
      因为那已是新的执行意图。
    - **边界**：不新增后台守护、不改变 `xmc=3`、不改 Provider/模型路由；钩子安装属全局
      配置变更，只在用户明确授权下执行并保留带时间戳备份；真实宿主验收证据见
      `docs/STATUS.md` 同名章节。

74. **v9.6.0 SOL 生命周期主动调度：义务化 + 有界执行（2026-11-21，用户任务）。**
    依据：用户《Copilot SOL 生命周期主动调度机制升级》，要求 SOL 从“默认认知引擎 +
    调用建议”变为“默认认知引擎 + 生命周期主动调度”，并明确禁止只加提示文案或统计字段
    而不改变真实调度行为。
    - **根因（现场证据）**：旧实现里 `sol_advice` 只是纯打印；建议命令带 `<状态>` 等占位符
      而 `sol-consult` 实际要求 `--materials` / `--question`，因此建议无法原样执行；
      “应调未调”没有任何持久事实；`plan_required` 只看工作项数量，单工作项但有实质取舍的
      任务永远不触发 PLAN；动态 CONSULT 只比较三个粗粒度信号码；里程碑复盘只在 `risk=high`
      时建议；`drive` 的 PASS 分支直接 `close_task`，收口 CONSULT 在结构上不可达。真实任务
      统计中 6 个有 4 个 `sol_calls=0`。
    - **义务化**：新增 `scripts/sol_schedule.py`（纯策略/投影：无网络、无 I/O、无门禁），把
      A–E 五个认知窗口物化为义务并持久化在 `state.sol_schedule`；义务记录 family / mode /
      stage / event / instance / `contract_sha256` / `level` / `status` / `window`。义务 key
      含实例与合同指纹（同一窗口不重复创建），复用 key 只含认知对象（同材料同问题直接
      `reuse` 并满足义务，不重复付费）。
    - **有界执行而非提示**：`copilot_dispatch._sol_schedule_step` 在 15 个生命周期写命令
      （`start`/`plan`/`record`/`rerun`/`criterion`/`judgment`/`evidence`/`report`/`accept`/
      `decide`/`block`/`unblock`/`contract`/`reopen`/`finding`）与 `drive` 的调度步、
      `closure --close`、`sol-schedule --execute` 内真实消费到期义务，
      每条命令最多 1 个义务 / 1 次请求；`--sol auto|advise|off`（默认 `auto`），
      `COPILOT_SOL_AUTO` 可强制离线/在线，测试进程默认不执行。只读命令（`next`/`status`/
      `sol-schedule`/`sol-stats`/`closure-check`）只物化展示，不写 state、不发请求。理由：
      义务化 + 有界消费把“该调用”变成可观测的状态事实，同时避免一次命令内串行烧多次调用。
    - **PLAN 准入单一口径**：`plan_admission()` 成为 `sol_advice` 与统计的共同入口，并按
      方案类任务类型、声明触发因素、中高复杂、≥2 工作项判定；单工作项 + 实质取舍可触发，
      简单单动作不触发。理由：旧口径把“工作项少”当成“没有规划价值”，与实际取舍无关。
    - **六类事件 + 快照**：动态 CONSULT 由 `material-evidence-change`、`decision-point`、
      `risk-escalation`、`replan-history`、`scope-changed`、`reopened` 触发；`record_sol_call`
      持久化 `sol_event_snapshot` 与 `closure_key`，事件只与“上次判断时的事实”比较，普通
      证据登记、测试失败重试、重复日志不触发。快照读真实 `state.decisions`
      （`add_decision` 分配稳定 `D<n>`），否则 `decision-point` 永不可达。
    - **里程碑与收口**：D 窗口扩到 medium/high，且 D / E 都是 `recommended`（medium 也
      包括）：`due_obligations()` 只取 recommended，标 optional 会让这两类窗口结构性不可
      自动执行；历史 `optional` 义务在收口按 `skipped` + `skip_by=not-required` 计合理跳过，
      `missed` 只统计确实应执行而未执行的窗口；E 已满足时的 D 窗口记
      `skip_by=closure-covered`（收口判断覆盖里程碑复盘），避免“最后一批进展刚打开 D
      就收口”产生系统性假漏调。收口顺序固定为 最终工程验证（PASS）→ E 窗口
      CONSULT → `close_task`，`drive` 走 `prefer_family="E"`，`closure.sol_entry` 记录入口，
      未执行时把 open 窗口写入 `closure.sol_schedule.at_close`。理由：收口综合判断必须在
      门禁通过之后、关闭之前，否则永远不可达或变成事后补记。
    - **窗口、漏调与修订**：更晚窗口真的满足后才把更早未满足窗口记为 `superseded`，`due`/
      `claimed` 落在已关闭窗口上才派生 `missed`（刚创建、只提示、预算耗尽都不算漏调）；
      合同修订把旧合同 open 义务记为 `skipped` + `skip_by=contract-amended`，不进入新合同
      分母、也不改写为漏调。同一 family + event 只保留一个未执行窗口：连续进展反复打开
      里程碑窗口时，新建即把更早未执行的同一窗口记 `skipped` + `skip_by=superseded-by-newer`
      并关闭（历史堆积的打开窗口在下次同步时同样收敛），`in_flight` 不被取代——否则一次
      连续进展会堆出多条打开窗口，收口时被误算成多条漏调。
    - **失败、并发与统计**：失败按真实原因登记（配额/网络/超时/截断/模型身份），`max_attempts=3`
      后置 `failed`，不冻结工作项、不改阶段、退出码 0；SOL 通道 `.sol-review.lock` 独占，
      拿不到锁回退为本轮不执行。`sol-stats` 给出显式分母（当前合同适用窗口）、执行/失败/复用/
      合理跳过/应调未执行与原因、阶段与事件分布、采纳与 tokens/延迟；只有真实请求成功才计
      “执行”，打印命令、预检与模拟响应都不算，分母为 0 输出 `not_registered`。
    - **不变量**：SOL 仍零工具 advisory，不读仓库、不写代码、不做技术决策；G1–G3 语义、
      PARTIAL 续跑、ZCode 唯一执行主体、G4 退役、REVIEW 仅用户明确要求、授权与数据边界
      全部不变；覆盖率不构成门禁，低覆盖不改变阶段。

75. **v9.6.1 收口 CONSULT 时序：最终工程验证完成才执行 E（2026-11-21，用户任务）。**
    依据：用户《Copilot v9.6.0 — SOL 收口时序精准修复》。要求 SOL 必须在真正完成最终工程
    验证之后、ZCode 最终验收与 G1–G3 收口之前拿到完整准确的最终材料；不得以工作项耗尽、
    G1–G3 通过或阶段报告冒充验证完成。
    - **根因（现场证据）**：`review_policy.sol_advice` 的 E 分支只看 `all_done`（工作项是否
      耗尽），`copilot_dispatch._sol_schedule_step` 又固定传 `gates_passed=False`，没有任何
      入口读“合同要求测试是否跑过、最终证据是否登记、条件是否核销”。因此最后一个工作项
      一 `record done`，E 就可能在下一条生命周期命令里立刻执行：SOL 收到的是缺测试、缺证据、
      甚至条件未核销的收口材料。`close_task` 只校验 G1–G3，同样不含合同 `test_policy`。
    - **统一准入**：`governance.closure_readiness(state)` 成为 E 与收口的唯一口径，先查便宜
      事实（`actions_not_terminal` / `criteria_not_satisfied` / `final_evidence_missing` /
      `required_tests_missing` / `reopened_without_progress` / `findings_open`），全部通过才
      算确定性门禁 `verification_gates`（G1 工作项、G2 条件/证据/台账、G3 无停摆）。质量报告
      的**用户接受**刻意排除：它是 ZCode 验收之后由用户完成的一步，不能把 SOL 挡在它后面。
    - **验证摘要与去重/失效**：`closure_verification_digest()` 只取验证事实（合同指纹、
      条件状态与引用证据摘要、终态工作项、带 `capture_cmd` 的采集证据、质量报告摘要）的
      `sha256[:16]`，作为 E 义务的 instance 与调用记录的 `final_verification_digest`。
      义务 instance 与当前摘要不符时拒绝付费（“旧摘要的判断不能覆盖新结果”）；同一摘要再次
      到达判 `reuse`，不重复付费；重跑测试或新增/修订证据导致摘要变化，旧 E 结论自动失效，
      需要新一轮最终验证后重新派生 E。
    - **入口一致（任何入口都不能绕过）**：`drive` 在缺口时打印缺口并返回 `EXIT_EXECUTE`，
      不执行 E、不收口；`closure --close` 在缺口时直接失败（退出码 1）；手动
      `sol-consult --stage closure` 在锁外预检、锁内复核两处拒绝；`close_task` 对“合同要求
      测试但无任何验证证据”拒绝收口；`record`/`criterion`/`evidence` 等回填命令只更新义务。
      `evaluate.continuation` 在缺口时给出 `action="verify"` 与具体阻塞原因，`status` 显示
      “最终验证：未完成（摘要 …）”与缺口列表。
    - **测试证据可核对**：`register_evidence` 此前从不写 `capture_cmd`（死字段），
      `evidence --capture-cmd` 采集的命令无法进入判定；现在真实登记。合同声明命令按词元
      顺序匹配（允许 `-B` 等运行器参数插入），自述“测试已通过”的普通报告不算执行痕迹。
    - **测试与真实验证**：新增 19 项定向用例（`tests/test_sol_scheduling.py`
      `ClosureAdmissionTests`）覆盖 11 类场景；真实夹具任务 `task-72bcc554e6f6c3a7` 走
      `start → plan → record ×2 → criterion ×2`（`--sol advise`）后 `closure --close`
      被拒（无测试证据）、`drive` 返回 10 且零调用，登记 `capture_cmd` 证据后同一条命令
      自动执行真实收口 CONSULT `SCf8876646268d06f1fba60bfd`（stage=closure，
      `final_verification_digest=40424cfef8a47317` 与 E 义务 instance 一致，27.0 s，
      3,045 tokens，zero_tool=true），随后才 `task_closed`（同一 `sol_call_completed` 之后）。
    - **不变量**：五阶段调度架构、G1–G3 语义、PARTIAL 续跑、SOL 零工具 advisory（E 不是
      门禁、不需要 SOL PASS 才能收口）、REVIEW 仅用户明确要求、G4 退役、Provider/模型/账户与
      授权边界全部不变；不做 G1–G3 全绿才执行 E 的反向要求（E 本身位于收口之前）。


76. **v9.6.1 收口记录对齐：材料口径参与验证摘要，E 与 G1–G3 顺序按真实事件核实（2026-11-21，用户授权 reopen）。**
    依据：用户《Copilot v9.6.1 — 最终收口记录对齐与验收》。要求原任务经授权 reopen 后，
    把收口后发现的合同正文材料缺陷、验证证据、SOL 收口材料与 G1–G3 顺序对齐到同一份最终
    代码，并留下可追溯证据链；不得用文字报告替代真实执行顺序。
    - **合同正文材料缺陷（真实缺陷，已修）**：`sol_schedule.build_materials` 读
      `contract["body"]`——该键在状态里从不存在（正文存放在 `contract["done_criteria_text"]`，
      与 `sol_review.build_prompt` 同源），所以每份义务材料都印 `合同正文摘要：None`。改为
      `_contract_body()` 读 `done_criteria_text`（保留 `body` 兼容回退），正文缺失时显式写
      “（未登记）”。该缺陷由本任务自己的收口 CONSULT 在 risks 中指出，属于“SOL 意见 → ZCode
      核实 → 修复”的正常链路。
    - **材料口径参与摘要（本轮新发现的口径缺口）**：修复只改材料生成代码时，验证事实未变，
      `final_verification_digest` 不变，旧 E 结论会被 `reuse` 覆盖到新材料上——这正是
      “代码改了就想当然认为摘要会变”的陷阱。现在 `MATERIALS_SCHEMA` 升到
      `copilot-sol-schedule-materials/v2`（材料内也自报口径），并由
      `closure_verification_digest()` 纳入摘要输入（惰性导入，避免层间循环）。因此材料口径
      变化会自动打开新的收口判断窗口，旧结论不再覆盖新结果；同一材料仍不重复付费。
    - **E 与 G1–G3 的真实顺序（按审计事实，不按文字）**：原任务历史为
      `evidence_registered E7 21:02:30` → `action_recorded A3 21:02:32`（工作项全部终态，
      收口义务 SO3 同一秒创建）→ `sol_call_completed SC23ca16ca0cc2c88642e82a16 21:03:15`
      → `task_closed 21:03:15`。即 I0 是“最终工程验证 → SOL 收口 CONSULT → 收口”，E 从未
      等待 G1–G3 全绿，收口也不会在 E 之前发生；但该迭代**没有 ZCode 验收记录**就收了口
      （I1 同理：E `SCa76afbf…` 21:23:24 与 `task_closed` 同一秒）。这正是本轮补的缺口：
      方向对，验收这一步在自动路径上缺失。
    - **重开后的记录对齐**：`reopen --authorized-by user` 保留全部历史调用、证据、工作项与
      收口记录（`closure.reopen_history` 记 `authorization_source=caller-declared`），两次重开
      分别开启 iteration `I1`、`I2`；`iteration` 参与验证摘要，所以旧摘要
      `df4d97f58ca0b794`（及 I1 的 `3ec6a26e2d1fc61a`）自动失效，且
      `reopened_without_progress` 要求重开后的新进展（新证据/新工作项结果/条件重核销），
      旧 PASS 不能被直接复用。
    - **ZCode 验收的顺序缺口（真实路径暴露，已修）**：I1 里 E 执行后 `drive` 直接
      `close_task`，随后登记验收被 `_assert_open` 拒绝（“任务已收口（CLOSED），不能登记
      SOL 采纳结论”），说明自动路径结构性地跳过了“ZCode 独立验收”。新增
      `governance.closure_acceptance_pending()`：当前最终验证摘要的收口 CONSULT 若无
      `accepted/modified/rejected` 记录，则 `close_task` 拒绝收口、`continuation` 给
      `action="accept"`、`drive` 停在 `EXIT_EXECUTE`、`closure --close` 停在
      `EXIT_CONTINUE` 并打印 `sol-accept` 命令。裁决不构成批准权：三种结论都放行，
      SOL 仍不是门禁，验收也不替代用户对质量报告的接受。
    - **最终真实链路（I2，调度器产生）**：`reopen`（21:29:00）→ 最终代码验证证据
      E10（`discover -s tests`，849 OK，21:32:47）/ E11（legacy 853 项 146 F/E，与基线同，
      21:33:53）→ `drive --sol auto` 执行真实收口 CONSULT `SC2fd44c691e57a5804eb4532e`
      （mode=CONSULT、stage=closure、completed、gpt-6.2-sol、effort=high、zero_tool=true、
      `materials_sha256=0fead3a9f3c8d7d3…`、`final_verification_digest=9a2989de52710787`
      与义务 SO9 instance 一致、33,780 ms、5,218 tokens）→ 停在等待验收 → `sol-accept
      --status accepted`（逐条核实摘要绑定、legacy 非全绿、合同正文未登记）→ `drive` 完成
      G1–G3 收口（21:35:08，iteration=I2，verdict=pass）。顺序 = 最终验证 → E → ZCode 验收
      → G1–G3，可从 `history`（`sol_call_completed` → `sol_call_acceptance` →
      `task_closed`）复算。
    - **不变量**：五阶段调度架构、G1–G3 语义、PARTIAL 续跑、SOL 零工具 advisory（E 不是门禁、
      不需要 SOL PASS）、REVIEW 仅用户明确要求、G4 退役、Provider/模型/账户与授权边界不变；
      本轮未提交、未推送、未发布。

77. **公开发布准备：MIT、文档脱敏与完整历史审计（2026-11-21，用户任务与授权）。**
    用户确认公开仓库采用 **MIT**，版权主体写 GitHub 账号名 `tongsailong`
    （不写法定姓名、不写企业归属、不做任何推断）。已确认：

    - **脱敏口径**：保留 `docs/STATUS.md`、`docs/DECISIONS.md`、`references/history.md` 的
      工程记录与结论，只替换四类内容——个人署名与邮箱、本机绝对路径、内部宿主入口、
      跨项目业务名（改为“某广告变现项目”“某买量投放项目”等通用描述）。共替换 62 处，
      二次运行 0 处（幂等）。原始内容可由提交 `2981a3f` 完整恢复，不做历史改写。
    - **代码内本机默认路径不改**：`context_engine.DEFAULT_VAULT_ROOT` 与
      `knowledge_handoff.ALLOWED_ROOTS` 属功能默认值，改动会改变运行行为且当前无对应测试，
      本轮只在 `README.md` / `SECURITY.md` 中说明“作者本机默认值”，并提示用 `--vault-root`
      指定自己的目录。若要改成可配置，作为独立任务加测试后再改。
    - **审计结论（公开前）**：`git rev-list --objects --all` 可达 1,118 个 blob 与当前工作树
      全量扫描，未发现真实凭据、私钥、Token、数据库连接串或带口令 URL；
      `assign-secret-long` 命中全部是显式假夹具（`{literal-secret-…}`、`<redacted:…>`、
      明显序列值）；仓库只有 `main` 一个分支，无标签、无 Actions、无 Release、单协作者；
      运行时依赖仅标准库（可选 `Pillow` 用于图片证据完整性；`PyYAML` 仅 `legacy/tests`），
      无第三方代码与版权声明需要随附。
    - **不变量**：不改写 Git 历史、不 force push、不为公开降低既有安全保护；
      `legacy/tests` 的 146 项已知失败/错误在公开文档中如实说明，不作为“全绿”宣称。
    - 第 76 条末尾的“本轮未提交、未推送、未发布”是该轮事实；其代码与文档已由提交
      `2981a3f` 提交并普通快进推送到 `origin/main`。
    - **可见性变更已执行（2026-11-21）**：公开前 8 项条件核对通过后，用受支持的
      `gh repo edit --visibility public` 改为公开（`visibility=PUBLIC`、`licenseInfo=MIT`），
      未绕过 GitHub 的确认步骤。公开后启用 secret scanning 与 push protection，未降低任何保护；
      fork 保持允许（用户已接受“公开后无法收回已 clone/fork 的副本”）。未登录取证：
      raw 文件 200、匿名 clone 成功且 HEAD 与推送 SHA 一致、`--check` 与基线复核不受影响。

78. **开源维护专项：blob 统计复算、匿名 Clone 证据与 GitHub Actions CI（2026-11-21，用户任务与授权）。**
    - **blob 统计复算**：第 77 条记录的「1,118 个可达 blob」在当前对象库不可复现。2026-11-21
      以 `git rev-list --objects <ref>` 取对象 ID，再用 `git cat-file --batch-check` 按
      `%(objecttype)` 过滤并去重：`refs/heads/main`（= 全部公开 refs，单分支、无标签）可达唯一
      **blob = 823**；总对象 1,204（823 blob + 314 tree + 67 commit）；本地对象库另有 5 个不可达
      blob。逐提交检查 67 个提交：可达对象数 1,156–1,204、blob 数 776–823，**没有任何提交等于
      1,118**。另一数字 `+1133/−101` 是 v8.5.0 提交 `00bc903` 的 diffstat，从未表示 blob 数。
      结论：公开口径统一为 **823**，并固定范围（单分支）、命令与观测时间。匿名完整克隆复算
      同样得到 823，可交叉复现。
    - **匿名 Clone 口径**：STATUS 原先记录 `HEAD = f001e0b`，而真实远端 tip 已是 `9f3d561`。
      重新取证条件：公共 HTTPS、隔离 `HOME`、`GIT_CONFIG_NOSYSTEM=1`、`GIT_CONFIG_GLOBAL=/dev/null`、
      `credential.helper` 置空、`GIT_TERMINAL_PROMPT=0`、`GIT_ASKPASS=/bin/true`，未传入任何
      token 环境变量。因本机到 `github.com` 的 pack 传输不稳定（`info/refs` 200，pack 阶段
      curl 28 超时），使用本机代理 `127.0.0.1:7897` **仅做传输**（代理无认证、不引入身份）。
      浅克隆与完整克隆均成功：HEAD `9f3d561`、默认分支 `main`、67 commit、96 个跟踪文件、
      823 可达 blob，README/LICENSE/`scripts/governance.py` 可读，`ls-remote` 与 HEAD 一致。
    - **自引用限制**：Git 提交无法包含自身 SHA。沿用既有发布惯例：代码提交 → 文档提交 →
      发布记录提交；发布记录写「上一发布 tip 的已核验 SHA」并显式标注该记录提交晚于它，
      不通过 amend/rebase/force push 制造同一提交内的自洽。
    - **GitHub Actions CI**：新增 `.github/workflows/ci.yml`：`push` / `pull_request` → `main`；
      Python 3.10 / 3.12；编译检查、活动套件（本地基线 849 项）与 `--verify-baseline`。
      安全边界：`permissions: contents: read`、`persist-credentials: false`、不使用
      `pull_request_target`、不引用 Secrets、不调用 SOL、不访问本机运行时/知识库、不做运行时
      同步或发布；Action 固定完整 commit SHA（checkout v7.0.1、setup-python v7.1.0）并保留
      可读注释。`legacy/tests` 的 146 项已知失败不纳入门禁，也不宣称全绿。
    - **真实 CI 结果与随之修复的测试缺陷**：首次运行 `44914580721`（提交 `8a87a2e`）在 3.10 /
      3.12 各失败 3 个用例：子模块 worktree 内 `git commit` 退出 128。根因不是 CI 配置，而是
      测试依赖宿主全局 `user.name/user.email`——子模块仓库的 config 不继承源仓库身份，托管
      runner 又没有全局身份，本机有全局配置故被掩盖。修复保持在测试侧（`run()` 注入
      `GIT_AUTHOR_*` / `GIT_COMMITTER_*` 环境变量），不放宽断言、也不给 runner 预置身份去
      掩盖该依赖。第二次运行 `44915220688`（提交 `829ac42`）**success**：3.10.22 / 3.12.16
      各 `Ran 849 tests` / `OK (skipped=1)`，编译检查与 baseline 校验通过。结论：CI 状态以
      其自身运行结果为准，本地通过不能替代；本轮不据此宣称 `legacy/tests` 全绿。
    - **邮箱隐私（外部阻塞，未完成）**：`gh` token 无 `user` scope（`/user/emails` 404），
      GitHub API 不提供「Keep my email addresses private」与「Block command line pushes」；
      本机 Chrome 无 github.com 登录态，设置页不可读。因此 noreply 地址无法按要求从 GitHub
      读取，未拼接、未猜测。解除条件：用户在 **Settings → Emails** 开启两项并提供页面显示的
      实际地址；在此之前不宣称邮箱隐私已生效，也不改写已公开的历史提交元数据。
    - **不变量**：不改写历史、不 force push、不 amend；不修改 v9.6.1 运行逻辑、SOL 五阶段、
      G1–G3、Provider/模型路由与既有安全保护。

79. **收口、main 分支保护与 v9.6.1 正式发布（2026-11-21，用户明确授权）。**
    - **邮箱隐私改为已决**：用户明确决定「接受现有 Git 提交邮箱公开，不再要求更换 noreply
      邮箱」，并授权修改原 CI 专项中与该要求相关的完成条件。据此用
      `contract --amend --authorized-by user --authorization-note <用户原话>` 把 C4 修订为
      「按用户决定处理」，用 `unblock --by user --quote …` 解除对应阻塞，登记用户决定与原因
      （证据 E18），任务 `open-source-ci-20261121` 以 14/14 条件、20/20 工作项终态与 G1–G3
      通过收口为 CLOSED / PASS。原阻塞原因、失败尝试与全部证据保留；未把 noreply 配置写成
      已完成，也未删除条件制造 PASS。已公开的历史提交元数据保持原样。
    - **分支保护选型**：采用官方 Repository Ruleset（比经典 Branch Protection 更易读回、
      支持 `bypass_actors` 显式化），`main-protection`（id `27797379`）作用于
      `~DEFAULT_BRANCH`，规则为 `deletion` + `non_fast_forward` + `pull_request`
      （0 个必需审批、无 Code Owners、无最后推送审批、无强制讨论解决）+ `required_status_checks`
      （`Python 3.10` / `Python 3.12`，非 strict）。Check 名称取自真实 check-run
      （`app=github-actions`），不猜测。`bypass_actors=[]`、`current_user_can_bypass=never`，
      维护者同样不能绕过；不启用 Merge Queue、不新增自定义 Reviewer、不要求人工审批。
    - **单人开发流程**：feature branch → PR → CI → 合并。0 审批意味着维护者不需要自审，也不会
      因无第二人而无法合并；main 不再接受直接推送。紧急路径是临时修改/停用 Ruleset（可审计的
      设置变更），不作为日常绕过手段。
    - **发布口径**：Annotated Tag `v9.6.1`（对象 `bf3eaa90…`）指向 CI 已通过（`44915400161`）
      的提交 `c5a3e1c`；Release 为正式 Published，非 draft、非 prerelease、无二进制附件
      （本轮未构建产物，不添加未验证附件）。Release Notes 只写真实能力、真实测试结果与已知
      限制，不声明未经验证的跨平台兼容性。
    - **不变量**：不 force push、不改写历史、不删除既有 Release、不扩大工程范围；不修改
      SOL 调度、G1–G3、Provider/模型路由、ZCode 宿主程序与既有安全设置（Secret Scanning /
      Push Protection 保持启用）。

80. **v9.7.0 SOL 主动认知与实战决策闭环（2026-11-23，用户任务）。**
    - **复盘结论（可复核）**：按 11/22–11/23 的 40 个任务、68 次 SOL 调用逐条核对，问题不在
      “SOL 推理差”，而在四个确定性缺陷：① 材料不含上次判断、采纳与未处理议程，同一问题在
      不同窗口被重复付费（68 次里 34 次采纳未回填）；② 收口判断之后仍会推荐 B 规划/D 里程碑，
      7 次非收口调用发生在同一任务的收口调用之后；③ `blockage-change` 产生 17 条义务却没有
      事件身份与专属问题，且阻塞解除也触发；④ 采纳结果只在 `sol-stats` 内部计数，`status`
      看不到，判断容易沉睡在台账里。高风险/架构任务“义务仍 due 却 0 调用”这一项因状态未记录
      当时的自动策略，未单独归因于调度缺陷。
    - **决策**：只在既有 `review_policy` / `sol_schedule` / `sol_review` / `governance` /
      `context_engine` 上做最小改造，不新建认知 Agent、不扩模型或工具权限、不恢复评审门禁。
    - **议程**：SOL 输出契约新增可选 `agenda`（固定 7 类、单条一句话、最多 6 条），
      `normalize_agenda()` 负责类型归一、去重与限长；Copilot 只读展示，不派生工作项、不进
      计划 SHA、不影响 G1–G3。议程缺失保持旧契约兼容。
    - **连续性**：材料口径升为 `copilot-sol-schedule-materials/v3`，注入“上次判断与采纳”
      （最近三次）与“未处理议程”；`build_prompt` 注入同样的只读事实段；差异行增加新增决策与
      未解除阻塞变化。材料口径参与收口验证摘要，旧 E 结论按既有规则失效而不是被复用。
    - **收口顺序**：同一收口周期（合同指纹 + 重开次数）已有收口判断后，`sol_advice` 不再推荐
      B/D；`_advance_windows` 把被收口覆盖的 B/D 义务记为 `skipped/closure-covered`，不记漏调。
      升级型事件（重规划、风险升级、合同修订、重开）仍可打开 C 窗口。
    - **事件质量**：`blockage-change` 只由“新增 / 实质变化 / 重新生效的未解除阻塞”触发，单纯
      解除不触发；`repeated-work-failure` 保持每失败阶段一次；两者补专属问题模板。普通测试
      失败、常规进展仍不触发。
    - **采纳与观测**：`evaluate` 增加 `sol_pending_acceptance`，`status` 给出 `sol-accept`
      入口（只提示、不阻断）；`sol-stats` schema 升为 `copilot-sol-stats/v2`，新增 `agenda`、
      `pending_acceptance`、`post_closure_calls`，并在 notes 中声明它们不是价值证明。
      `capture` 草稿增加“SOL 认知与采纳”段与溯源，注明任务内事实不直接入库。
    - **不变量**：G1–G3、`closure_readiness` 收口准入、E 前 `sol-accept`、PARTIAL 续跑、
      SOL advisory、REVIEW 仅用户明确要求、G4 退役、零工具单轮、Provider/模型/凭据与授权
      边界全部不变；本轮未获推送、发布或系统配置修改授权。

81. **v9.7.1 认知记录闭环：历史采纳回填、义务终态处置与议程观察口径（2026-11-24，用户任务）。**
    - **P1 基线（单一窗口，不与其它时段混合）**：以 2026-11-23T23:33:59 的全量扫描为基线——
      48 个含认知调用的任务目录中 46 个（按目录计）有已完成 CONSULT/PLAN 调用，共 104 次，
      其中 `pending` 44 条（`accepted` 40 / `modified` 20）。回填后同一口径为 109 次调用、
      `accepted` 43 / `modified` 20 / `pending` 46，差额**逐条对账**：+5 次调用（本次补记历史
      复核的 2 条收口 CONSULT、2 条新收口判断、本任务 1 条启动 CONSULT）；`accepted` +3 =
      2 条新调用被采纳 + 1 条基线内已完成的调用在 23:42:05 才登记采纳；`pending` 44 − 1
      （该次登记）+ 3（2 条历史复核 + 本任务 1 条）= 46。任务数在“目录名去重 46 / 按
      `task_id` 去重 48”之间有 2 条差异（同一 `task_id` 出现在不同日期的目录），**如实保留为
      未解决的口径差异，不调整分母、不合并目录**。
    - **P1 证据门槛**：可回填的唯一依据是任务内**可归属的工程事实**——`sol-accept` 记录的
      decision/delta、计划与工作项的实际执行结果、证据摘要、条件核销；调用时间之后没有对应
      工程事实、或该事实无法与该次建议建立行为对应的，一律不回填为已决状态，记 `pending` +
      原因码（`no-attribution` / `superseded-within-cycle` / `later-cycle-superseded` /
      `insufficient-record`）。**代码已修改、测试通过、任务最终 PASS 都不构成“建议被采纳”**：
      回填前后 `accepted`/`modified` 计数不变（新增的回填一律落在 `pending`），本轮不产生任何
      推断性采纳。
    - **P1 执行结果**：已收口的 38 条历史调用全部登记为 `pending`/`historical-review` + 原因码
      （`no-attribution` 34、`superseded-within-cycle` 3、`later-cycle-superseded` 1）；未收口的
      8 条（rili 5、本任务 1、step-content-growth 1、另一条同向）保持原状，走常规 `sol-accept`
      通道，不用历史通道写未收口任务。重复执行两次均为 38 条重复、0 条新增判决、0 条覆盖，
      幂等成立。`--historical` 只对已收口任务开放；`pending` 必须带原因；已决结论不得被降级。
    - **P3 时间线还原（只读，不改历史状态）**：`interstitial-stability-2026-11-23`、
      `commit-push-2026-11-23`、`zcode-memory-loop-2026-11-22` 三个任务各有 2 条 due 义务
      （A 启动、E 收口），`attempts=0`、无 `failure`、无 `deferrals`、无任何 CONSULT/PLAN 调用。
      可由时间戳直接证明的只有机制事实：E 窗口在 3 s / 5 s / 45 s 内被同一命令物化并关闭
      （`same-command-close`），A 窗口跨多条命令保持 `due` 23–44 分钟
      （`kept-due-across-commands`）。**原因无法确定**：状态里没有当时的调度策略快照，也没有
      失败或延迟痕迹，无法区分“策略关闭”“未按建议执行”“调度未发生”；任务内没有任何认知
      调用，也不构成“已有判断覆盖”或“义务被替代”。因此三条的处置记为
      `not-executed`，理由写明“窗口关闭时仍未执行 + 当时调度策略 unknown”，**不按当前
      `--sol auto` 配置倒推历史时点**。
    - **P3 机制（最小实现）**：① 每个义务带 `cycle`（`1 + closure.reopen_history` 长度）；
      ② 每个周期首次同步时写 `policy_snapshots[cycle]`（策略、是否允许自动执行、首次观察
      时间），缺失即 `unknown`，永不回填；③ 窗口关闭时一次性写终态处置
      `disposition` = `completed` / `covered` / `skipped` / `failed` / `not-executed` /
      `unsettled` + 可复核理由，**只写一次、不覆盖**；④ 调度锁等待失败写 `deferrals` /
      `last_deferral_reason` 并保持 `due`，不再静默清除；⑤ `_advance_windows` 的窗口前沿按
      周期隔离，上一周期的满足不覆盖本周期的义务。历史义务的处置用**只读派生**（存储优先、
      缺失则按状态推导），不回写 217 条历史状态：派生结果为 89 `completed` / 95 `skipped` /
      28 `not-executed`（扫描时点 212 条终态、5 条仍开放；本任务其后自身产生的义务不计入
      该快照）。
    - **P3 口径核对**：已收口任务中**打开的 due 窗口为 0 条**；28 条历史 `due` 行
      （`window=closed`、`closed_reason=task-closed`）全部带终态处置（`not-executed` +
      `unknown`）；仍打开的 due 窗口全部位于未收口任务。`due` 与“窗口已关闭”在记录上可以
      共存，判断依据是窗口是否关闭以及是否有终态处置，不是状态字面值。
    - **P3 边界**：处置是观察事实，不是完成证明、不是门禁；`due` 不等于必须调用，
      `covered`/`skipped` 只表示该窗口不需要独立调用且带可查理由；正常收口不因存在
      `not-executed` 而受阻（`closure_readiness` 口径未变）；重开产生的义务进入新周期，前后
      周期严格分离——**迟到的旧周期事件不抵扣新周期 due**（结算只作用于被结算的义务，统计按
      周期归属），新旧周期使用同一义务键时也一样，两个反例都有定向测试覆盖；`closure-covered`、收口后调用计数与合法 reopen 语义保持不变。
      `sol-stats` / `sol-schedule summary` 只新增 `cycle` / `dispositions` / `by_cycle` /
      `deferrals` 观察值，`total` / `pending` / `missed` 与覆盖率分母口径不变。
    - **P2 议程观察口径（只读，不实现状态机）**：`agenda` 的只读语义不变——不派生工作项、
      不进计划 SHA、不改 G1–G3、不增强制调用。下一阶段的观察只对**真实任务**做，判定材料是
      任务状态里已经存在的事实：`agenda` 原文、工作项与计划变化、证据与条件、`sol-accept`
      的 decision/delta、后续真实运行结果。观察维度固定五类：① 改变了决策（有工作项/计划/
      验收方式随之改变）；② 补充了验证项（新增证据或条件）；③ 已被既有覆盖（与任务内已有
      判断或事实重复）；④ 被合理忽略（与目标无关、证据不足或代价不合理）；⑤ 被证伪（工程
      事实与议程相反）。样本不足时只记录、不下结论；**不以议程条数、被采纳条数或 SOL 调用
      次数作为成功标准**；只有反复观察到某类议程长期无价值时才另提调整，不预先实现完整
      议程状态机。
    - **实跑发现的缺陷与修复（本任务自身现场）**：`_advance_windows` 用“最早已满足窗口”
      （`min()`）判断前沿，而同周期的启动 CONSULT（A）几乎总是先满足，于是“收口判断覆盖
      B/D 窗口”（`closure-covered`）在真实任务里**永不触发**——本任务收口命令里就实际多跑
      了一次 PLAN 调用（`SC41468606…`）。修法不改通用前沿语义：同周期只要存在已满足的 E
      窗口，B/D 打开窗口一律记 `skipped/closure-covered`，并由
      `test_closure_coverage_does_not_depend_on_earlier_satisfied_window` 固定该行为。
      该缺陷属 v9.6/v9.7.0 既有实现，v9.7.0 文档中“被覆盖窗口按 `skipped/closure-covered`
      结算”的说法在 A 已满足时并不成立，本版一并纠正。
    - **不变量**：不新增 Agent、Provider、模型或工具权限；不恢复 G4、G1–G3 不变；不增加强制
      Reviewer；SOL 保持 advisory；本轮不提交、不推送、不发布，也未做生产或系统配置变更。

82. **开发效能与自主交付闭环专项：指令面分层、SOL 处置时点保真与只读效能观测（2026-11-24，用户任务）。**
    - **指令注入面分层（已确认）**：`SKILL.md` 只保留当前规则与跨版本不变量，v9.7.1 及更早的
      逐版本变更迁入 `references/history.md`（按需读取）；`AGENTS.md` §1 同样只保留当前架构，
      不再逐版本累积。依据：Skill 注入受宿主 100,000 字节上限约束，超限静默截断头部，历史条目
      只增不减会挤占当前规则；历史正文不删除，只改变住所。实测：`SKILL.md` 91,045 → 73,097
      字节（余量 8,955 → 26,903）、`AGENTS.md` 23,973 → 15,221；`history.md` 39,592 → 57,769。
      口径：以上只是文件字节——`SKILL.md` 正文在调用 Skill 时载入（常驻的只有 description）、
      `AGENTS.md` 会话启动注入，两者时机不同，字节下降**不等于**注入字符、Token 消耗或开发
      效率的实测改善；后三者无同构任务对照，保持未测量。真实宿主实测见 `docs/STATUS.md`。
      文档契约测试同步改为“SKILL 保留指针 + history 保留正文”。本决定不改变任何门禁、状态机、
      钩子逻辑或分发范围。
    - **SOL 义务终态处置必须描述窗口打开时的策略（缺陷修复）**：此前用“周期最新策略”标注
      “当时调度策略”，在周期内改过策略时与事实不符（真实案例：`adfree-retire-2026-11-24`
      在 `advise` 下打开，收口时被标成 auto）。现于义务创建时写入 `policy_at_open`，并保留
      每周期 `policy_snapshots[*].history`（上限 50 条，超出丢最旧、不参与调度判定）；历史义务
      按快照历史只读回推，无可证明快照记 `unknown`，绝不用当前配置倒推；已存处置从不覆盖，
      周期内后改的策略只作为附加事实写出。处置仍是观察事实，不是门禁。
    - **只读效能观测（已确认）**：新增 `scripts/efficiency_report.py`
      （`copilot-efficiency-report/v1`），只读任务台账、召回事件 JSONL 与可选宿主
      `db.sqlite`（`mode=ro`），输出指标强制标注 `measured` / `proxy` / `unavailable`；
      不写文件、不调用模型、不联网、不改任务状态、不参与阶段或 G1–G3。凡是事实源没有的
      （催促次数、提前停止、重复测试、压缩次数）保持 `unavailable`，不估算、不补零。
    - **保留的边界（不做）**：普通 capture 证据不绑定代码快照，代码变更后不会自动失效——
      只有质量/verify 报告绑定 `code_scope`；这是既有设计边界，本轮不为此新增门禁或快照层。
      也不因“证件更多”增设 Reviewer、强制复核、新 Hook、新阶段或新的自动提交行为。
    - **不变量**：G1–G3、`closure_readiness` 收口准入、PARTIAL 续跑、SOL advisory 与零工具
      单轮、REVIEW 仅用户明确要求、Provider/模型/凭据与授权边界全部不变；本轮无 commit /
      push / PR / Tag / Release，未修改其他项目代码、生产数据或系统配置。

83. **Astra 默认认知引擎迁移与调用效率优化（2026-11-25，用户任务）。**
    - **模型迁移（已确认）**：所有认知入口的默认模型统一为 `gpt-6.2-astra`（Provider
      `codex`、`reasoning.effort=high`、`mode=standard`、Responses API、零工具、单轮）。
      `gpt-6.2-sol` 只保留为**显式兼容**（`sol-consult --model gpt-6.2-sol`），禁止自动回退、
      禁止失败后切换、禁止把历史 SOL 结论当作 Astra 的新响应。模型 ID 仍只存在于
      `scripts/sol_review.py`（`DEFAULT_MODEL` / `LEGACY_MODEL` / `SUPPORTED_MODELS` /
      `resolve_model` / `model_key`），`governance.py` 与 dispatch 不持有模型常量。历史 SOL
      记录、审计与历史文档只读保留，不做批量改写。
    - **模型身份入账**：`sol_calls` 成功/失败记录、`sol-audit.jsonl`、请求摘要与复用键都带
      `provider` 与 `model_key`（`codex:<model>`）；复用判定要求同模型，历史记录缺模型归属时
      一律不可复用。
    - **退避按模型隔离（已确认）**：窗口改为 `state["model_backoff"]`
      （`copilot-model-backoff/v2`），键为 `provider + model + error_class`；`Retry-After`
      逐模型独立遵守，成功只清本模型。旧 `state["sol_backoff"]` 单例只读兼容（v9.8 调用方
      语义不变），但不继承给 Astra：SOL 过载不冻结 Astra，Astra 过载也不阻塞显式 SOL 调用。
      这是“模型容量错误不得升级为 Provider 全局不可用”的最小实现，未新增 Provider、未改 CPA。
    - **调用语义分离（缺陷修复）**：纯登记/报告/合同命令（`plan` / `record` / `rerun` /
      `criterion` / `judgment` / `evidence` / `report` / `accept` / `decide` / `block` /
      `unblock` / `finding` / `reopen` / `contract`）默认策略从 `auto` 改为 `advise`，并且
      自动执行只认命令行显式 `--cognition auto` / `--sol auto`：环境变量或默认值只能影响
      建议展示。修的是 `judgment` 在无 `--sol` 时默认发起真实 CONSULT 的事故路径。
      `start` / `closure` / `drive` 保持默认 `auto`，必要调用频率不降低。
    - **复用与指标（已确认）**：复用键包含 `task_id` + `prompt_version` + 模型 + 归一化上下文
      + 模式/阶段/问题；命中登记 `state["sol_reuses"]`（上限 200），`sol-stats` 增加
      `by_model`（请求数、完成/失败、输入/输出/reasoning/总 Token、p50/p95、重复调用）与
      `reuse`（命中数与按模型），都是观测值，不是门禁，也不证明结论质量。
    - **响应完整性**：`incomplete` / `max_output_tokens` / 空文本仍一律记为失败，不重试、
      不伪造成功；`DEFAULT_MAX_OUTPUT_TOKENS=24000` 与 300 s 超时保持不变（历史截断修复不回退）。
    - **边界与不变量**：不修改 CPA 配置、OAuth 凭据、Provider 或模型路由，不新增服务、不重启
      CPA；G1–G3、`closure_readiness`、PARTIAL 续跑、REVIEW 仅用户明确要求、G4 退役、
      Provider/凭据与授权边界全部不变。本轮只做源码、测试与运行时同步，未 commit / push /
      Tag / Release。

84. **认知自动调度与调用率优化（2026-11-25，v9.11.0 工作区，用户任务）。**
    - **根因（已确认）**：Astra 早已配置为默认模型，但“会不会被调用”由三个互相独立的
      闸门串起来——复杂度判定按 `task_kind` 短名单、策略默认 `advise`、执行只在命令行显式
      `auto` 时成立。三者任一为否就不会发请求，于是“配好了”与“真的调用”长期脱节：历史 41
      份策略快照里 `off` 23 份、`advise` 2 份、`auto` 16 份，318 条义务只对应 144 次完成调用，
      大量义务收口时仍是 `due`。会话里那次全局 `AGENTS.md` 架构评审根本没进状态机（无任务
      目录、无复杂度判定、无义务），所以零调用不是“判断错了”，而是“结构上没有入口”。
    - **复杂度按内容判定（已确认）**：`review_policy.task_complexity` 新增
      `high-impact-scope` 信号——目标/完成条件/边界文字命中治理、规则、架构、协作、门禁类
      短语（或跨 ≥2 组词元）即升级为 medium，**与 `task_kind` 解耦**。`docs` / `mechanical`
      不再因文件类型被静默跳过；纯文档错别字类任务仍保持 low、零调用。
    - **策略随任务生效（已确认）**：优先级为命令行显式 `--cognition` > 环境变量
      `COPILOT_COGNITION` > 任务策略快照（按周期回退）> 命令默认。`start` 写入的快照对整条
      任务持续有效，`--cognition auto` 不再是每条命令的人工开关；`start --cognition off`
      让整条任务（含 `drive`）保持离线。`COPILOT_COGNITION_AUTO` 只放开执行闸门，不改变
      策略级别。
    - **调度点边界（已确认）**：生命周期命令（`start` / `plan` / `record` / `rerun` /
      `criterion` / `unblock` / `reopen` / `closure` / `drive`）按有效策略执行至多 1 条义务；
      纯记录命令（`judgment` / `evidence` / `report` / `accept` / `decide` / `block` /
      `finding` / `contract`）只物化窗口、打印命令，不隐式付费。这既避免了登记命令的
      意外花费（v9.9 事故路径），也避免把“登记”当成调度点导致义务长期 `due`。
    - **可观测性（已确认）**：义务记录 `opened_by`（哪条生命周期命令开的窗口），
      `cognition-stats` 输出 `lifecycle`（triggered / invoked / succeeded / failed /
      failed_before_request / skipped / missed / deferred，含 `skip_reasons` 与
      `missed_by_origin`），`--workspace` 跨任务聚合。这是“为什么没调用”的确定性答案，
      不参与覆盖率分母、不是门禁、也不证明结论质量。
    - **窗口关闭必须落盘（缺陷修复）**：`_advance_windows` 以前在内存里关闭窗口却不返回
      变更，`sync()` 于是在 `changes` 为空时不保存，漏调事实随内存副本一起丢失。现在关闭动作
      返回变更串并计入 `changes`，调用方按变更落盘的语义才成立。
    - **边界与不变量**：认知仍是 advisory——不改变阶段、G1–G3、技术方案或授权；同模型同上下文
      同问题仍复用；失败只登记并降级；无每工作项强制调用、无人工次数上限、无重试与模型切换；
      D 阶段、G4、强制 Reviewer 不恢复；Provider/凭据/CPA 与全局 `AGENTS.md` 未改动。交付
      （2026-11-26，用户明确授权）：`bb18416` + 测试稳定性修复 `8cc9d16` → PR #18 → squash
      `01b1b9c`；CI 3.10/3.12 通过；运行时 27 个受管理文件 SHA-256 一致；未建 Tag / Release。

85. **认知分级与自动执行（2026-11-26，v9.12.0 工作区，用户任务）。**
    - **判定依据改为原始意图优先（已确认）**：新增 `start --intent` / `--intent-file` 与
      `intent --text|--file`，把用户原始需求（`intent_text` + `intent_sha256` +
      `intent_source=explicit`）持久化到任务状态，默认拒绝覆盖（`--replace` 才重写并留
      history）。`task_complexity` 的信号文本顺序为 **原始意图 → 目标 → 合同/完成条件 →
      边界**，文件类型、工作项数量与默认 `risk=medium` 都不能单独把任务判成 T0。
    - **T0–T3 等级（已确认）**：T0＝显式简单类型 ＋ 无信号 ＋ 无高影响范围（0 调用）；
      T1＝其余无信号任务，含意图缺失或性质无法可靠分类的默认落点（仅 A）；T2＝存在信号
      的普通任务（A/B/E）；T3＝高影响范围（`high-impact-scope`）、高影响任务类型（治理/
      架构/数据基础设施/产品设计/发布）或高影响触发因素（安全/权限/数据完整性/生产等）
      （A/B/E）。等级只用于决定窗口与归因，不是风险等级、不是门禁；C 仍由可归因事件
      触发，D 保持退役。
    - **窗口与自动执行（已确认）**：`TIER_WINDOWS` 固定 T0 无 / T1 `A` / T2/T3 `A,B,E`；
      E 仍要求 `closure_readiness` 就绪且任务有实质进展。生命周期命令在有效策略为 `auto`
      时自动消费至多 1 条到期义务并发出真实请求（`dispatch=auto-obligation`），不再只打印
      命令；纯登记命令仍不隐式付费。调用记录新增 `tier` / `dispatch` /
      `cognition_family`，义务新增 `tier`，使“建议了但没调用”与“自动执行了”可区分。
    - **材料按阶段组织（已确认）**：`build_materials` 升级为 materials v4：所有阶段含
      `## 用户原始任务意图`、目标与授权边界；B 追加调查事实与候选方案；C 追加新增事实与
      决策问题；E 追加最终成果、完成情况、验证证据与未解决问题。材料由 ZCode 的现场事实
      构成，不把仓库文件或日志整段倾倒给模型。
    - **统计口径重建（已确认）**：`cognition-stats` 输出 `expected` / `triggered` /
      `invoked` / `succeeded` / `failed` / `reused` / `deferred` / `skipped` / `missed`，
      并区分 `auto_invoked` / `manual_invoked`，成功率与漏调率用显式分母
      （`success_rate`/`missed_rate`，分母 0 记 null）；另给等级（T0–T3）、窗口（A/B/C/E，
      `by_window`）、模式（CONSULT/PLAN/REVIEW，`by_mode`，含请求/成功/失败/tokens/延迟
      分位，THINK 归并 CONSULT）与任务类型覆盖（`totals.task_kind_tasks`）分布、
      采纳（accepted/modified/rejected/unrecorded）与 tokens/延迟。`invoked`
      只认带 `call_id` 的真实请求；覆盖率是质量观测，不进入 G1–G3，也不构成收口门禁。
    - **兼容与不变量**：旧任务的 `sol_*` 字段与历史义务只读兼容；策略优先级（命令行显式 >
      `COPILOT_COGNITION` > 任务快照 > 命令默认）、复用键、失败降级、退避窗口、G1–G3、
      `closure_readiness`、PARTIAL 续跑、REVIEW 仅用户明确要求、G4 退役均不变。未新增
      Provider、模型、Agent 或 Reviewer 体系，未改 CPA/凭据/模型路由与全局 `AGENTS.md`。
    - **交付（2026-11-26，用户明确授权）**：提交 `513c091`（17 文件，+1548/−176）→ PR #20 →
      squash 合并 `109119f`；CI Python 3.10 / 3.12 各 1100 项 OK；运行时 27 个受管理文件
      SHA-256 一致（`--check` 0/0，`--verify-baseline` 通过）；真实 ZCode GUI 验收 PASS
      （T3 任务 A/B/E 三次 `auto-obligation`，T0 任务 0 义务 0 调用）。未建 Tag / Release。

86. **自主执行闭环与生命周期可靠性（2026-11-26，v9.13.0 工作区，用户任务）。**
    - **用户回合必须成为状态事实（已确认）**：新增 `copilot_inbox.py` 与任务目录
      `.user-inputs.jsonl`（`copilot-user-input/v1`，`U<n>`、300s 去重、512KB/40 条压缩），
      Stop 与 UserPromptSubmit 只记录绑定会话的用户原文，**不解释、不推断授权**。处置入口
      是 `copilot_dispatch.py input`：`--consume U --block-id B --reason` 写 decision
      （`input_id` / `block_ids` / `authorization_quote`）并只解除指定阻塞，`--dismiss`
      记录不构成任务事实的原因；`unblock --from-input` 是同一语义的捷径。一条输入只解除
      它真正覆盖的阻塞，不改变合同范围；无法判断时不猜授权，只列候选并退出 2。
    - **不重复建任务（已确认）**：`start` 在 `<workspace>/.copilot-tasks/*/state.json` 中
      查到同 `task_id` 时拒绝创建并指向已有状态（`find_task_state`），避免用户回合被当作
      新任务重开。
    - **BLOCKED 下的决议登记（已确认）**：`decide` 与 `input --consume` 允许在 BLOCKED 下
      写入（`add_decision(allow_blocked=True)`），但只记录事实，不自动解除任何阻塞；解除
      仍须 `unblock`。这修掉了“用户已批准但没有合法落点”的死锁，同时保持最小授权边界。
    - **控制流必须真的接通（已确认）**：`drive` 在 BLOCKED 且存在可处置输入时返回
      `EXIT_CONTINUE=10` 并打印处置命令；Stop 在绑定任务存在可处置输入时以 exit 2 输出
      `[COPILOT 用户输入待处置]`，处置完成后才恢复常规续跑。实现落在钩子与 CLI 控制流上，
      不是提示词约定。
    - **领取归属统一（已确认）**：`effective_owner` / `claim_owner` 统一以父会话为 owner，
      `touch_session` 忽略 `sess_subagent_*`；`drive`、`next`、`unblock`、`input` 共用同一
      owner，修掉“同一工作项对本会话隐藏 1800s”的假停顿。子代理仍可执行任务，但不改写
      任务归属。
    - **下一步持久化（已确认）**：`persist_next_step` 把续跑判定写入 `state.next_step`
      （`copilot-next-step/v1`：phase/action/required/reason/next_command/executable/
      derivable/pending_inputs/owner/session/at），只在实际变化时落盘，CLOSED 不写；跨回合、
      xmc=3、进程重启与新会话都由同一事实恢复，不重新猜测对话上下文。
    - **义务终态可审计（已确认）**：窗口关闭时仍 due 的义务写 `disposition=not-executed` +
      `missed=true` + `disposition_basis=window-closed` + `finished_at`，并补
      `responsible`（默认 `zcode`）与 `resolution_condition`；合法终态为 completed / covered
      / user-waived / external-block / superseded-by-newer / contract-amended / failed。
      新增只读 `cognition-audit`（字段 + `dangling`/`missed`/`missing_audit` 汇总）与
      `cognition-skip`（waiver 必须 `--by user --quote`）；`PASS`、G1–G3、
      `cognition-accept` 都不改写义务终态。`_policy_suffix` 不再把 `off` 渲染成
      “允许自动执行”。
    - **漏调口径只看窗口打开时的策略（已确认，真实宿主 E2E 暴露）**：`missed=true` 只在
      窗口打开时策略允许自动执行（`auto`）时写入。全程 `--cognition off` 的任务里，窗口
      关闭仍如实落 `not-executed` + `finished_at` + `disposition_basis`（写明“策略为 off，
      义务未被要求执行，不计漏调”），但 `missed=false`：调用方主动关闭认知不是 agent 漏做，
      计入 `missed_rate` 与收口报告会变成错误指控。这些窗口仍出现在收口提醒
      （`cognition_schedule_warnings`）与 `cognition-audit` 里，不会被静默遗忘——
      “是否执行”与“是否漏调”是两个事实。
    - **不变量（已确认）**：ZCode 主代理仍是唯一工程执行与技术决策主体；认知仍为 advisory，
      A/B/C/E 保留、D 退役；G1–G3 与 `closure_readiness` fail-closed；G4 永久退役；不新增
      Reviewer、审批链、Provider、模型或常驻服务；失败不冻结工程；未新增人工轮次/Token 上限。
      交付（提交/PR/发布）仍须用户单独授权。

87. **现场认知：确定性工程现场事实 + 方案挑战（2026-11-29，v9.16.0 工作区，用户任务）。**
    - **问题（已核实）**：认知此前只收到任务状态、合同文字与主代理手写材料。主代理对现场的
      描述属于**声明**，无法证伪；证据登记里的 `sha256` 从不复核；认知无法判断“改了哪些文件、
      工作树是否变化、证据是否仍指向同一份文件、历史经验是否相关”，只能顺着叙述走。用户要求
      “主动理解工程现场、发现遗漏、挑战方案、分析证据、区分事实与推断”，这些都需要真实现场
      输入。
    - **方案（已确认）**：在 Context Engine 增加 `site`（`copilot-site-digest/v1`）——只读、
      零模型调用、有界装配：Git 基线、改动清单（≤12 项）、工作树**内容摘要**（HEAD + diff +
      状态行 + 未跟踪文件大小/mtime 的 sha256 前 16 位）、文件型证据 sha256 复核状态、
      有限历史召回（≤3 条）。认知材料（自动 A/B/C/E 与手动 CONSULT/PLAN/REVIEW）在原始意图后
      插入该块；`--site off` 可关闭，未绑定工作区/采集失败都只降级不阻断。
    - **确定性是复用前提（已确认，工程约束）**：文本不含时间戳、不含账本计数、条件性说明写成
      静态口径；`.copilot-tasks/` 内 Copilot 自身产物（`state.json`、`cognition-*` 原始输出、
      `context/`、`metadata.json`、`pending-*`）从改动清单排除。否则每次采集都“不同”，
      `review_subject_sha256` 永不命中，认知会重复付费；这不是美观问题，而是费用与一致性问题。
      `digest=sha256(text)[:16]` 进入调用记录（`site_digest`/`site_status`/`site_chars`），
      可复核“认知当时看到的现场”。
    - **口径分离（已确认）**：提示词 `cognition-prompt-v7` 明确三类信息——`## 工程现场事实`
      是采集事实；主代理材料是**声明**；SOL 的推断必须写入 `assumptions`/`unverified`/
      `challenges`，不得当作已核实证据。不得把模型推断包装成测试证据，也不得自动 PASS。
    - **方案挑战（已确认）**：新增可选输出 `challenges`（未验证前提、更简单替代、边界条件、
      回归面、测试缺口、过度设计），阶段重点同步要求“只在确有价值时挑战”。它只作 advisory：
      不进入 Finding 台账、不影响 G1–G3、不派生工作项、不是每任务必跑的门禁。
    - **上下文连续性（已确认）**：SessionStart 只读简报附最近一次已完成 CONSULT/PLAN 判断
      （截断）与 ≤2 条议程，标注可能过时、须按现场核对；不写状态、不产生 PASS。
    - **不新增调度系统（已确认）**：T0–T3、A/B/C/E、默认 SOL + Astra 单次兜底、复用/退避、
      零工具单轮、G1–G3 全部沿用现有实现；现场块只是材料内容，不改变窗口判定、调用次数或
      门禁。无新增 Provider、账户、常驻后台进程或轮询。
    - **证据边界**：现场采集只输出摘要/状态，不回显证据正文与敏感文件内容；凭据类路径跳过；
      召回失败记为 `failed` 并降级，不当成零命中。交付（提交/PR/发布）仍须用户单独授权。

88. **评审优化任务强制真实 SOL 认知（2026-11-30，v9.17.0 功能分支，用户任务）。**
    - **问题（已核实）**：现有调度按 T0–T3 决定窗口，认知为 advisory；用户明确要求“评审优化”
      的任务可能被显式简单类型判成 T0 而保持 0 调用，或恰好触发 A 窗口但请求发生兜底、由
      Astra 答复。前者把“用户要的正是评审”当成普通简单任务，后者把降级结论当成真实 SOL
      评审，两者都与用户意图不符，且在记录上无法区分。
    - **方案（已确认）**：在既有调度器上加一条强制入口，不新建第二个认知调度器——
      `review_policy.review_optimization(state)` 确定性识别评审优化意图；命中时
      `task_complexity` 在 `windows` 中强制加入 `"A"`（T0 也加入），`cognition_advice` 不再
      走 T0 的 0 调用早退，A 建议带 `review_optimization_required` / `require_primary_model`，
      义务与调用记录沿用 `cognition_schedule` / `cognition_calls` 既有字段。
    - **识别口径（已确认；2026-11-30 补正为只读原始意图）**：只看 `start --intent` /
      `intent --text|--file` 登记的原话，**不读 `--goal`、合同、文档正文或模型自述**——初版
      把 `--goal` 也算进来，实际把“实现/介绍/更新评审优化机制”的任务当成评审请求（P1-B）。
      判定三步：① 机制名（`评审优化`/`审查优化`/`优化评审`/`评审改进`/`认知能力升级`/
      `治理能力升级`/`review-opt`/`review optimization` 等）先中性化；② 命中执行性短语
      （`评审并优化`/`评审后优化`/`审查并优化`/`review and optimize` 等）；③ 否则要求
      “评审动作（评审|审查|审阅|审核|检视|检查|review）+ 评审对象或请求语气”，且动作词
      前 2 字（英文 14 字符）不是 `实现/修复/开发/设计/介绍/讨论/更新/如何/怎么` 这类元动词、
      动作词后不是 `流程/机制/规则/策略/能力/文档` 这类名词复合词。不使用关键词计数阈值。
      `source` 取 `explicit-on`/`explicit-off`/`intent-executional`/`intent-request`/`none`；
      `start --review-opt` 强制、`--no-review-opt` 关闭；显式优先于文本识别。
    - **义务升级（已确认；P1-C）**：强制是**单向升级**。`cognition_schedule._refresh`/`sync`
      把既有义务（已打开、已关闭、已满足但仍缺主模型身份证明的）就地升级为
      `require_primary_model=true`，记 `upgraded_at`/`upgrade_reason`；普通刷新永不降级，
      重复刷新幂等，同一窗口不新建第二个付费对象。已关闭窗口若既有答复不能证明主模型身份，
      按事实重新打开（`reopen_history`/`reopen_count` 留档、`cycle` 递增），不另建义务；
      `failed`/`closed` 义务不得被核销成 `satisfied`。
    - **模型真实性（已确认）**：满足口径 = 已完成、`requested_model == actual_model`、
      `fallback_used` 为假；不写死模型名（显式 Astra 的主模型即 Astra）。`call_is_primary`
      与 `cognition_call.reuse_identity_problem` 保持同一严格口径（缺 `actual_model` 的历史
      记录按未命中）。Astra 兜底成功记录 `degraded` / `primary_model_confirmed=false` /
      `review_optimization_degraded=true`，义务结算 `failed`（`source=degraded-fallback`）；
      失败同样不核销。复用只在 `reuse_primary_ok=true`（同任务、同认知对象、真实主模型答复）
      时满足义务；兜底结论不跨请求复用、不跨任务共享。
    - **自然语言入口与 Stop 边界（已确认；真实 GUI 两轮实测后收敛）**：UserPromptSubmit
      对当轮原话跑同一套确定性识别，命中即注入提示命令并写
      `.copilot-tasks/.review-opt-pending/<session>.json`；Stop 在该标记仍在、且本会话没有
      已核销的 `require_primary_model` 义务时 exit 2 机械提醒**至多 3 次**，用尽后放行但保留
      标记供审计。提醒文本不留“可直接结束回合”的等价出口（首轮实测因此被自我豁免），也不写
      “需单独授权”（第二、三轮实测因此拒绝建立任务与真实调用）；改为写明“识别口径是确定性
      的、只读原话；已配置 Provider 内的正常调用属任务运行成本”。**用户明确取消/停止时立即
      清除标记并放行**——机械提醒不得盖过用户控制权，也不得用重复阻断迫使授权。会话隔离：
      标记按会话路径写入、Stop 只读本会话；**已核销即清除**要对已收口任务同样成立（真实 GUI
      实测暴露：原实现只扫会话绑定行，任务 CLOSED 后不进 `rows`，核销后仍被提醒），现同时
      扫描 `.copilot-tasks/*/state.json` 与会话记录。钩子不建任务、不写任务状态、不调用模型、
      异常放行。
    - **仍是 advisory（已确认）**：评审优化结论不进入 Finding 台账、不改 G1–G3、不派生
      `authorize-review`、不形成正式裁决；正式 REVIEW 的准入（`review-admission
      --review-request`）、fail-closed 契约、证据与授权要求完全不变。普通任务的 T0–T3 判定、
      C/E 窗口、G1–G3 与 PARTIAL 续跑语义不变。
    - **可观测（已确认）**：`task_complexity` / `plan_admission` / `cognition_advice` /
      `task_stats` 输出 `review_optimization` 与 `cognition_forced`；`start` 打印识别来源；
      `cognition-stats` 的启动分母按 `tier != "T0" or review_optimization.hit` 计算。
    - **不新增系统（已确认）**：无第二个调度器、无重复 Context Engine、无新 Provider/模型/
      常驻服务；模型名常量仍只在 `cognition_call.py`，`governance.py` 不导入网络客户端。
    - **证据边界**：本决策由任务 `v917-review-opt-hardening-2026-11-30` 的合同、测试
      (`tests/test_review_opt_forcing.py` 36 项、`tests/test_stop_guard.py` 104 项）与真实 GUI
      单次验证（调用 `SC698b4a9e10001048664f4fb6`：`requested_model = actual_model =
      gpt-6.2-sol`、`fallback_used=false`、`attempt_count=1`，义务 `SO1`
      `status=satisfied`/`source=executed`）支撑；真实调用记录以 `cognition_calls` 的
      `requested_model`/`actual_model`/`fallback_used` 为准，不以自报模型名为证据。功能分支的
      提交与快进推送由用户在本任务内授权；PR、合并 main、Tag/Release 仍须单独授权。

89. **强制义务收口 fail-closed、off 可见性与证据采集加固（2026-12-01，v9.18.0 任务）。**
    - **问题 D1（已核实）**：v9.17.0 只把 `require_primary_model` 义务落到调度器，收口路径
      不检查它。真实任务 `lele-honor-gdt-interstitial-review-2026-11-30` 的 SO1 在
      `closure --close` 时由 due 直接写成 `not-executed`，任务 PASS；`designwise-review-opt-
      2026-11-30` 的 SO3/E 同样以 `not-executed`+`missed` 收口。强制要求只体现在提示词与
      统计里，控制流没有接通。
    - **方案（已确认）**：`close_task` 在收口同步之后、写入 closure 之前调用
      `forced_cognition_gaps`；缺口存在即 `GovernanceError` 并打印补做/放弃命令，
      `closure --close` 非零退出、`drive` PASS 路径返回 10。检查在同步之后，因此收口同步
      补建/重开的义务同样阻断。不改变 G1–G3、不改变 `closure_readiness`、不新增门禁维度。
    - **合法终态（已确认）**：新增 `PRIMARY_SKIP_SOURCES = (user-waived, external-block,
      superseded-by-newer, contract-amended)`；这些 `skipped` 不算缺口，且 `_reopen_for_primary`
      与 sync 重开路径都排除它们——否则收口同步会把用户放弃改写成“未执行/漏调”。
    - **问题 D2（已核实）**：E 窗口在收口时被静默关闭；`--cognition off` 下尤其明显（多个
      auto 策略任务收口时 E 仍 due，例 `lele-tencent-monetization-audit-2026-11-30` 的 SO3
      由 `criterion` 打开、由 `closure --cognition off` 关闭）。**方案**：off 分支打印未执行
      义务数量并单独提示强制义务不因 off 免除；收口后打印 `cognition_schedule_warnings`。
    - **问题 D3（已核实）**：处置依据用当前任务策略倒推关闭时的有效策略，`off` 关闭被写成
      “策略 off”与事实来源不符。**方案**：`close_task` 接收 `command_policy`/`command_source`，
      `_stamp_disposition` 记录“本次关闭命令的有效策略为 off（来源）”。
    - **问题 D4（已核实）**：`register_evidence` 把 `capture_cmd` 静默截断到 500 字符；
      长命令（如 60 个测试模块）与合同命令无法词元匹配，收口报 `required_tests_missing`
      却看不出原因。**方案**：完整保存（`CAPTURE_CMD_MAX=4000`），超限显式报错
      “不会被静默截断”；匹配与 SHA-256/`evidence_tampered` 语义不变。
    - **问题 D5 / D7（已核实）**：评审后产物继续变化时，旧收口结论仍被当作覆盖当前交付物；
      更深一层是「义务已核销 = 答复覆盖当前版本」这个前提不成立。D5 最初只做提醒，本轮
      B 窗口真实 PLAN 调用（`SC31c1d6b0443f7a51ce42fc5e`）给出反例：强制义务保持 satisfied、
      只让最终验证摘要失效，两个收口入口仍会写入 CLOSED。**方案**：新增只读
      `stale_closure_cognition`（保留为普通任务的提示）与 `forced_primary_task`；`close_task`
      在缺口检查之后，若摘要不一致且当前合同存在强制主模型义务则失败关闭，打印
      `--stage closure --force` 重做命令或经用户授权的放弃命令。账本/无关文件不改变摘要，
      因此不会误触发；不新增复审轮次，不改变 G1–G3。
    - **问题 D9（本轮实测）**：该补救命令是手动 `--stage closure` 调用，但没有 `--materials`
      会被 CLI 拒绝，提示可执行而实际不可执行。**方案**：手动调用给了 `--stage` 时材料由状态
      确定性生成（与调度义务同一模板，收口窗口带完整最终验证准入），无 `--stage` 的手动调用
      仍要求 `--materials`；不产生义务、不写调度。
    - **证据**：`tests/test_v918_closure_forced_cognition.py`（29 项，覆盖缺口识别、合法终态、
      收口拒绝/放行、drive 退出码、off 可见性、capture_cmd 边界与匹配、摘要时效与强制任务
      失败关闭、补救命令可执行性、手动阶段材料）；全量 `1358` 项 OK；legacy `853` 项失败集合
      与 HEAD `6c8159c` 逐条相同（均为 `references/role.md` 已移除等历史契约）。真实主模型
      调用与收口证据见任务 `copilot-retro-review-opt-2026-12-01`。

90. **收口后采纳提示可执行（2026-12-02，v9.18.1 最小修复）。**
    - **问题（真实验收发现）**：`closure --close` 在 `close_task` 写入 CLOSED **之后**才打印
      「可选：`cognition-accept --call-id …`」，而该命令随后照抄必然失败——`_assert_open`
      拒绝一切 CLOSED 写入（实测 EXIT=2）。同类缺陷（v9.18.0 D9）的教训是「打印出命令」与
      「命令跑得通」必须分别验证；`drive` 的 PASS 路径、`status` 的待回填提示同属一个提示面。
    - **方案（已确认）**：新增只读 `cognition_accept_command(state, call_id)`，按当前状态决定
      是否带 `--historical`（已 CLOSED 走 v9.1 既有历史回填通道，未收口用普通登记）。`closure`
      与 `drive` PASS 的一切采纳提示都移到收口**成功之后**，命令由该函数生成；收口被拒绝
      （强制义务缺口、摘要失效等）时不打印任何收口后提示。`status` 原本只在 RUNNING/
      PARTIAL/PASS 提示，保持不变——不在 CLOSED 上给出死命令。
    - **不变量**：采纳仍是 advisory，不新增门禁、不改变收口准入；历史回填不改变 verdict、
      G1–G3、条件与 `closure_verification_digest`；强制主模型义务、摘要绑定、模型身份核验、
      fallback 隔离语义全部不变。
    - **证据**：`tests/test_v9181_post_closure_accept.py`（7 项：命令按状态选择、收口后提示可
      执行且普通登记确实失败、回填不改结论/摘要、拒绝路径不打印、`drive` PASS 一致）。

91. **可靠性加固、真实能力评测与长期运行（2026-12-03，v9.21.0 工作区，用户任务）。**
    - **决定（A｜幂等与未知结果）**：幂等键是 `caller + request_id + 规范化请求摘要`
      （`allow_retry` 是控制开关，不进摘要）。同键已完成 → `duplicate` 并从本机 0600
      结果缓存回放原输出；同键正在执行 → `in_flight`；上一次记录不能证明完成 →
      `unknown_outcome`，默认不重发，只有显式 `allow_retry=true` 才允许一次新的真实请求。
      **理由**：重复标记不等于没有第二次调用；超时/中断既可能是未发出，也可能是已受理。
      本地状态只能更准确地标记未知，不能凭空消除未知；把未知当失败自动重试会重复付费。
    - **决定（B｜caller 信任边界）**：白名单仍可来自环境变量或 0600 同属主文件，但
      响应/审计写 `caller_trust=declared` 与来源；文档明确它不是身份认证。**理由**：
      同机同用户可改环境变量，虚构“更强鉴权”比如实标注更危险；不新增 Provider/账户/密钥。
    - **决定（C｜义务与证据一致性）**：重开义务另记 `reopened_at` 供 Stop 判断“本轮
      重开之后是否被主模型答复”，`opened_at` 原始语义不变；`cognition-audit` 只读列出
      `calls_without_audit`（状态有调用、审计日志写失败），不补写、不改终态；G2 把工作项
      与执行结果引用的证据纳入复核，回填后归档/改动/摘要过期即失败关闭。**理由**：迟到
      结果、审计写失败与证据漂移会让状态、审计、报告分别看似正确却互相矛盾。
    - **决定（D｜能力评测）**：只读 `capability_eval.py` 复用既有任务状态/审计/证据，
      16 例冻结样本 + 五维指标（measured/proxy/unavailable 显式标注）+ 历史基线；判据由
      `metrics_version` 冻结，基线只在同 `case_ids` + 同版本时可比；缺测单列不记零；
      自报 PASS 与独立复核分开报告。**理由**：可重复回放不等于增益可归因；通过改判据、
      降低标准或剔除失败来“提升”结果，等于伪造结论。
    - **决定（E｜召回与沉淀）**：命中带 `freshness`（过期状态/基线漂移/超过 180 天未核验）
      与原因，项目记忆引用不存在的仓库路径记“可能过期”；结果带 `quality` 计数与
      `precedence`（历史不覆盖现场与用户最新决定）；`capture` 增加沉淀质量检查与
      `durable_ready`/`draft_only`。**理由**：按新旧排序不足以识别过期，历史线索必须
      保留冲突依据而不是被当作当前事实；草稿不等于入库批准。
    - **不变量**：不新增第二套状态/证据/调用/记忆体系；G1–G3、状态机、认知窗口与
      强制主模型义务、Provider/模型路由、正式 REVIEW 准入、advisory 性质均不变。
    - **证据**：活动全量 `1475` OK（E4）；legacy `853`（99 失败 + 47 错误 + 32 跳过）失败集合
      与 HEAD `8680d6a` 的临时 worktree `SET-IDENTICAL`；`sync_runtime --check` 0/0、
      `--verify-baseline` 通过（31 个分发文件）；评测首份报告
      `docs/capability-eval/report-2026-12-03.md`；真实宿主新会话已验证任务指针与
      跨会话同任务续读，compact/中断续跑由宿主注入 `<copilot-session-recovery>` 实测（E18）。
    - **收口（2026-12-03T23:29:12+08:00）**：任务 `copilot-next-stage-upgrade-2026-12-03`
      CLOSED，G1–G3 PASS、C1–C7 `met`、摘要 `7d6e2bc301345798`；四次认知调用均为
      `gpt-6.2-sol` 真实答复（`requested==actual`、无兜底）。**交付结论 PARTIAL**：三条线
      均有实质交付，但原会话 resume、上游已受理未落账窗口、评测归因与独立复核未验证；
      治理收口 PASS 不等于工程收益已证实。
    - **未验证**：原会话 “Stop→resume” 与「上游已受理、本地未落账即中断」窗口未能在授权内
      触发（宿主无 API），如实记为未验证，不用新会话或 compact 代证；评测的独立复核覆盖率
      为 0，增益归因、交付缺陷与目标偏差均未验证。

92. **建议与验证分离：采纳不等于通过（2026-12-04，v9.22.0 工作区，用户任务 R1）。**
    - **决定**：逐条建议的处置（accepted / partially_accepted / rejected / deferred）与
      验证结论（`pending` / `passed` / `failed` / `partial`）是两件事。ACCEPTED 默认
      `pending`；`passed/partial/failed` 必须有验证证据，`failed/partial` 必须写结果，
      `partial` 另需说明未覆盖部分。收口准入：启用 `advice_verification` 的任务上，
      已采纳/部分采纳仍 `pending`、`failed`、缺字段或非法状态一律失败关闭；`partial`
      的覆盖说明与未覆盖部分进入摘要。验证状态与证据绑定参与
      `closure_verification_digest`，状态改变会使旧收口认知失效。
    - **理由**：历史盲审发现“采纳”被当成“已验证”、失败被收口折叠；只加字段不加门禁等于
      换个地方隐藏问题。保留 `partial` 是因为真实验收常只覆盖部分项，禁止它只会诱发
      虚报 `passed`；代价是必须写清未覆盖部分并留在摘要里。
    - **兼容**：历史任务没有 `advice_verification` 标记时按 `legacy_unknown` 只读展示，
      不追溯改判、不重算旧摘要。
    - **证据**：`tests/test_v919_advice_ledger.py`（25 项，含摘要随验证状态变化、
      缺口失败关闭、legacy 不判缺口）；`scripts/governance.py` 的
      `advice_verification_gaps`/`advice_digest_rows` 与收口准入。

93. **Finding 来源只记录可证事实，不推断历史（2026-12-04，v9.22.0 工作区，R2）。**
    - **决定**：`copilot-finding-ledger/v1` 增加六类来源（`user`/`zcode`/`copilot_sol`/
      `tool`/`external`/`unknown`），发现者（`discovered_by`）、登记者（`recorded_by`）与
      修复者（`fixed_by`/`fixed_by_source`）三分离。来源只补不覆：首次可证来源保留，
      后续复核只追加 `source_history`。旧条目没有来源时读作 `unknown`，只有显式
      `finding --source` 才升级。
    - **理由**：用历史上下文或修复者倒推“谁发现的”是编造证据；`unknown` 是可接受的事实，
      伪造来源会污染归因统计。三分离让“谁发现、谁登记、谁修”不再被合并成一个字段。
    - **证据**：`tests/test_v922_finding_source.py`（8 项）；`review_policy.py` 的
      `normalize_finding_source`/`finding_attribution`/`declare_finding_source` 与
      `ledger_summary` 的分组视图。

94. **评测基线逐文件可复核，聚合数字不可作为完整性证据（2026-12-04，v9.22.0，R3）。**
    - **决定**：新增 `copilot-capability-baseline/v2`（规则 `2026-12-04.1`），逐案例逐文件
      记录相对路径、sha256、字节数、角色/范围与版本，并绑定 Git commit 与 tree；
      `--verify-baseline-v2` 区分 unchanged / evolved / modified / missing / added，
      漂移返回 3。v1 聚合基线只读保留、不改写；历史差异（`baseline.json` 175/4 与报告
      173/6）逐项归因到 `SKILL.md` 与 `references/history.md` 的修改，无法重建的历史
      基线如实记为不可重建，不补造。
    - **理由**：聚合计数无法证明样本与文件未被替换；“总数对得上”也可能是不同文件的巧合。
      逐文件摘要 + Git 身份才使基线可独立复核。`evolved` 区分“生命周期推进但内容未变”，
      避免把正常状态变化误判为样本漂移。
    - **证据**：`tests/test_v922_baseline_v2.py`；`docs/capability-eval/baseline-v2.json`
      （16 例/364 文件，`--verify-baseline-v2` PASS）与 `baseline-v2-notes.md`。
    - **补充（同日口径修正，规则版本不变）**：删除的文件记 `missing`——判据是“基线登记过
      sha256、当前读不到内容”，而不是“路径还在 now_files 里”，否则已删除的证据会被记成
      `modified`。`scope=external` 的文件不受本仓库控制（如 `/tmp` 被系统清理），其缺失
      单列在 `external.missing` 并如实报出，不计入 corpus 身份失败；但外部文件的**内容
      变化仍按 `modified` 失败关闭**，工作区内文件的 `missing/modified/added` 口径不放松。
      当前核对为 `unchanged=362 / missing=2（均为外部 /tmp 证据）`。

95. **UserPromptSubmit 只求值本会话任务，用无计数披露替代跨任务计数（2026-12-04，v9.23.0，O2）。**
    - **决定**：`copilot_stop_guard.py` 的 `user-prompt` 钩子先按 `session.json` 绑定过滤，
      只读本会话任务的状态；存在其它会话/未绑定任务时注入一行**无计数**披露
      （“另有任务归属其它会话或未绑定会话…”）。本会话没有绑定任务时退回全量路径，
      未绑定候选选择、歧义退出码与 `.user-inputs.jsonl` 记录语义保持不变。
    - **理由**：全量 `collect` 每回合解析工作区所有任务（当前 78 任务 / 8.01 MB，
      进程内 105.6 ms），而本回合只需判断本会话任务；别的任务的状态与本次判断无关。
      原实现顺带统计全部任务并给出“N 个未闭合任务”，但该计数不是治理契约的一部分——
      它既不是门禁，也不参与任何判决。用目录数或跨任务计数替代它会把“非契约的数字”
      变成看起来精确的事实，因此改为无计数披露。
    - **证据**：实测 218.3 → 130.5 ms p50（−40.2%，n=21 交替；同状态 8.01 MB/78 任务；
      早期 215.2 → 120.0 ms 为同一量级的首轮测量）；生产入口差分回放（三场景 + 无绑定
      正例）证明退出码、用户输入登记与 `save_seq` 与 v9.22.0 逐项相同；`status --json`
      与 `closure-check` 在同一状态下逐字节不变；`tests/test_stop_guard.py` 的
      「本会话任务抑制外部细节」「未绑定单任务记录输入」与损坏绑定计数用例通过。
      测量口径（含字节码缓存控制）与回放记录见任务目录。
    - **边界**：不做跨会话并发接管；需要全局视图时用 `status --json` 显式查询。
      已知诊断差异（评审确认不构成能力缺口）：本会话有绑定任务时，不再重复播报**其它
      会话**任务 `state.json` 的读取异常——这类任务在 v9.22.0 的 Stop 路径就按会话过滤、
      从未参与强制判定，SessionStart 也显式排除其它会话异常；告警仍在该任务所属会话
      恢复时（无绑定 → 全量指针）与 `status` 中保留。归属无法证明（绑定文件损坏）的
      任务仍 fail-closed 提示。

96. **独立复核分三态，已收口会话不再回退全量扫描（2026-12-06，v9.24.0）。**
    - **三态复核（评测口径）**：`capability_eval` 的 `recheck` 归一为
      `verified`/`plausible`/`failed` 并分别计数，`plausible` 不并入通过或失败，只有
      `verified` 计入通过；覆盖率 = 三态可识别的案例 / 清单全部案例，无法识别的
      `recheck` 单列 `success_recheck_invalid` 且不计入分子（避免拼写错误抬高覆盖率）。
      理由是旧口径把
      `verdict != pass` 一律记为失败、把自报 PASS 当作成功率来源，二者都会失真。
      历史 `cases.json`/`baseline*.json` 不改写；`metrics_version` 升到 `2026-12-06.1`
      后与旧基线不可比，结果只作新的事实记录，不输出“提升”。
    - **已收口会话收件箱隔离（行为 + 性能）**：`copilot_stop_guard.collect` 在会话模式下
      统计“已确认属于本会话且 `closure.closed`”的任务数；当本会话有绑定任务、全部已收口
      且无损坏绑定时，`user-prompt` 不再回退全量扫描。修复前该场景会走“工作区唯一未绑定
      候选”的记录路径，把本会话的用户原话写进**无关任务**的 `.user-inputs.jsonl`；该路径
      原本只适用于“没有绑定任务的会话”，有绑定（即使已收口）时归属不可证明，按不猜处理。
      无绑定任务、读取失败、禁用、守卫关闭与损坏绑定仍走全量回退，恢复发现与异常
      可见性不变；此时 `has_binding` 为真，`_record_prompt` 不把用户原话写给未绑定候选
      （否则同一误归属会换个触发条件复现）。归属读取先于“守卫关闭/缺失 state.json”的
      跳过：这两类任务不产出行，但绑定事实仍成立；若先跳过，`has_binding` 会漏掉它们，
      回退后仍可写入未绑定候选（第二轮复核发现的残余路径）。
    - **证据**：沙箱对照（同构 2 任务：已收口绑定任务 + 未绑定阻塞任务）由
      `repro-inbox-attribution.py` 在 `main@253a7df` worktree 与当前源码上重跑：before
      写入 `t-open/.user-inputs.jsonl`、after 无写入（输出 `evidence-inbox-attribution.out`，
      VERDICT PASS）；同一方法对 guard-off 与 missing-state 两场景复现，before 均写入、
      after 均不写（`repro-inbox-residual.py` → `repro-inbox-residual.out`）；同一 `.copilot-tasks` 现场（86 个条目 / 82 个任务目录）
      UserPromptSubmit p50 两次独立取样 227.5 → 114.0、213.5 → 104.6 ms
      （−113.5 / −108.8 ms，n=9 交替），open-bound / slash / no-session / stop 在 ±11 ms
      噪声内；`tests/test_stop_guard.py` 新增 5 个控制流用例（已收口、绑定读取失败、
      未绑定仍记录、守卫关闭、缺失状态）与 `_scoped_scan_sufficient` 单元类。
    - **复核与整改**：两轮独立只读复核共 9 项问题（第一轮 8 项：无法识别的复核状态抬高
      覆盖率、绑定任务异常时残余归属路径、文档与产物不一致、基准脚本 prompt 声明、
      空 rows 标签、测试覆盖不足等；第二轮 8 项中 7 PASS / 1 FAIL：守卫关闭与缺失状态
      的归属计数顺序），全部修复并补测试。真实任务 A/B（最小治理闭环 start→…→closure，
      v9.23.0 worktree 与已同步运行时各 n=3 交替，两轮）两版均 PASS，任务级耗时
      +28.7 / +59.2 / +21.5 ms 属噪声。
    - **否决项**：召回/评审动词两个导入前置判断实测 0–3 ms，无可测收益，回退不合并。

97. **交付执行分别授权、BLOCKED 单次提醒、迟到回复复核（2026-12-08，v9.27.0）。**
    - **交付与工程分离**：`progress-deliver` 只写推进循环台账 `delivery`
      （schema `copilot-dot-delivery-exec/v1`），不改写 `state.json`、不回退工程 PASS。
      理由是“工程已 PASS”与“交付已执行”是两类事实；把未授权交付写成失败会回退工程结论，
      把生成指令写成已推送则是造假。`pr/merge/release/deploy/delete_branch` 各自独立授权，
      恒为 `NOT_AUTHORIZED`。
    - **commit 与 push 分别校验**：两者都要求 `--authorized-by user` + ≥8 字授权说明；
      仅 commit 只做本地提交；push 额外要求 `--repo/--branch/--scope` 且分支与已验收候选
      一致、已有可推送的已验收提交——只有 push 授权不等于允许新建提交或推送任意 HEAD。
      commit 只按 `task_confirmed` 逐路径 `git add --`，暂存区混入任务外改动即拒绝，
      暂存集合必须与指令一致（禁止 `git add .`）。
    - **候选绑定用 `closure_verification_digest`**：`progress_digest`/`materials_digest`
      含 `closure.closed`，收口后会变化，若用它绑定会让“收口后执行交付”永远判 `STALE`。
      最终验证摘要不随收口翻转，但会随条件证据/测试报告/工作项结果变化，正好覆盖“候选
      实质变化”。另记录 `git_head`/`git_branch`/`files_digest`；提交后的 `prior_commit.sha`
      作为合法 HEAD 之一，允许先 commit 后 push 两段执行。
    - **保护拒绝与未知结果**：分支保护拒绝 → `PUSH_BLOCKED` 并停止该步骤，不 `--force`、
      不建 PR；推送命令成功但 `ls-remote` 核验超时 → `PUSH_UNVERIFIED`，不重推、不声称
      已确认（与 `SEND_UNKNOWN` 同一“未知结果只对账”原则）。
    - **BLOCKED 单次提醒**：`block_key` 由未解除阻塞集合的 id/reason/needs 摘要派生；
      同一键重入返回 `blocked_unchanged`、计数不变；新增阻塞或原因/所需条件变化才再次
      打扰；解除时清空记录。通知固定为可决策简报（阻塞点/证据/已试路径/推荐/所需决定）。
    - **迟到回复**：GUIDANCE 回复绑定请求时的 `materials_digest`；材料变化后拒绝直接处置，
      须 `--confirm-stale` 连同理由登记“仍适用于当前现场”，避免把旧建议套到新现场或重启
      已解决事项；原缺口已关闭或已换缺口（相位不再 PARTIAL 或缺口族变化）时只留档
      （`parked_gap_closed`），不派发。
    - **评审后加固（SOL F1–F6，2026-12-08）**：独立评审指出“动作开关不等于可信授权、路径
      集合不等于提交内容、待核验未覆盖 push 自身结果不明、缺口开放未被检查”。相应加固：
      授权记录标注 `source=caller-declared`（主代理依据用户指令声明，不是凭据）；push 的
      `--scope` 必须包含实际分支名且不得为 `*`/`all`；commit 前要求暂存区为空（预暂存内容
      一律拒绝，读取失败也拒绝），父提交必须等于计划冻结基线，提交后核对实际变更路径集合
      与逐路径 blob/模式（冻结 `file_identities`），失败如实记录已产生的提交；
      push 只推**已验收提交 SHA** 到精确 `refs/heads/<branch>`（不用可变 `branch:branch`），
      HEAD 必须等于该提交，remote 的 fetch/push URL 必须一致且与计划一致；push 先落盘意图
      再执行，命令超时/中断同样记 `PUSH_UNVERIFIED`，重入只 `ls-remote` 对账不重推；
      分支保护拒绝保持停止，用户显式确认保护变化后才重试一次；`block_key` 通知事实改为按
      单个阻塞的稳定 key 记账（`block_notifications`），整组摘要只作兼容；迟到回复要求同一
      `gap_id` 仍开放且请求时摘要存在，否则只留档；同一请求重复登记同一决定幂等返回。
    - **第二轮评审后加固（SOL F7–F14，2026-12-08）**：远端读到与已验收提交不同的 SHA 记
      `remote_verify=mismatch`（不再写 `verified`），重入只对账、永不自动重推；同一候选重入且
      HEAD 就是上次提交时复用该提交，不重复提交；commit 授权记录绑定工作区真实路径、候选
      分支与冻结基线 HEAD。远端分歧与重复提交这两个缺口是第二轮评审按“待核验状态可被误判为
      已核验”指出的，属于真实缺陷而非措辞问题。
    - **工作区身份守卫（2026-12-08 统一升级）**：`progress-deliver` 在解析工作区后与任务
      工作区（`state.workspace` / 计划 `workspace`）做 `realpath` 比对，不一致即拒绝——调用方
      不能用 `--workspace` 把 commit/push 副作用挪到别的仓库。这是对 F1「workspace 可由调用方
      覆盖、未与计划仓库身份比较」中可机器判定部分的收口；`caller-declared` 授权模型本身仍是
      机制既定设计（主代理据用户指令声明，不是凭据），未改为密码学证明。
    - **push 交付安全加固（2026-12-08，逐条回应独立评审）**：
      1. 跨目标继承：`same_push_target=(prior_push.remote==repo and branch==branch)`；
         `reconcile_only`/`protection_blocked` 必须同目标才继承，避免把仓库 A 的
         `PUSH_UNVERIFIED`/保护拒绝抑制或冒充对仓库 B 的同 SHA 推送。
      2. 同目标重核验：同一目标已 `verified` 后重入不再信任旧标记，`reconcile_only` 不再排除
         `verified`，统一重查远端 SHA；远端被改动报 `mismatch` 而非假 `PUSHED`，并移除旧
         `elif prior_push.verified → PUSHED` 信任分支。
      3. 保护拒绝恢复：`confirm_protection_change` 且针对同一保护拒绝时绕过对账、真正重试一次
         （此前直接确认会被 `reconcile_only` 吞掉、静默不重试）。
      4. 禁夹带：`git push --no-follow-tags --recurse-submodules=no`，执行器与生成的可复制
         DELIVERY 命令一致，只推已验收提交到精确 ref。
      仍按设计保留（未改）：`caller-declared` 授权模型；真实仓禁写在操作层保证；交付台账单槽
      `delivery`；commit 侧副作用记账与响应「本次/历史」口径；required CI 归人工核验。
    - **证据（本地）**：`tests/test_dot_progress.py` 含 `DeliveryExecutionTests` **25 项**，
      用隔离 bare 仓库与 `pre-receive` 钩子实测未授权/仅 commit/commit+push/保护拒绝及粘滞/
      保护直接确认重试/候选失效/预暂存拒绝/仅 push 拒绝/缺 scope/scope 不含分支/先 commit 后
      push/推送超时后只对账/远端分歧不重推/重入不重复提交/HEAD 不等于已验收提交拒绝/工作区
      覆盖拒绝/跨目标不继承/同目标重核验/推送指令带 flag；全量 `tests` **1811 项通过**，legacy
      回归保持既有基线（853 项 99F/47E/32S，与基线计数逐项一致，legacy 不 import
      dot_progress——**无新增失败，不等于回归通过**）。真实 gpt-6.2-sol REVIEW 四轮（均
      `actual_model=gpt-6.2-sol`、`fallback=null`），真实仓库 commit/push/PR 未授权、未执行。

98. **Dot 目标推进与自动交付闭环（2026-12-08，v9.28.0）。**
    - **根因是“没有自动入口”，不是“通知写得不清楚”**：旧链路 PASS 只走普通收口、
      `state.json` 里没有 `dot_loop`，责任注册表 v2 从未被初始化，也没有本地活动账本。
      因此修复点放在入口（配置驱动的自动初始化）与责任锚点（以 Task ID upsert），
      而不是再加一条消息模板。
    - **责任台账归 Copilot，不归 Dot**：`dot_registry` 的持久记录是 Copilot 的治理数据；
      Dot 的 Activity 只是过程证据。文档与实现都不把它描述成 Dot 原生能力，避免把
      “Dot 说自己在跟进”当成责任已建立。
    - **交接必须自带完整合同**：GUIDANCE 与 POST_PASS_REVIEW 正文包含 Task ID、目标、
      完成条件、已做/未做、项目/仓库、证据索引、逐动作授权、依赖、认知义务与下一步。
      理由是历史失败模式为“只发一句 PASS”，接收方无法据此推进，也不可审计。
    - **活动账本只记录已发生事实**：`copilot-dot-activity-event/v1` 用稳定 event_key +
      文件锁幂等追加；`HANDOFF_RECEIVED` 是唯一表示“外部已确认”的类型，`SENT` 不等于
      收到，Dot 自述不等于上下文已更新（沿用 v9.25.0 的 SENT/RECEIVED/ACKNOWLEDGED/
      CONTEXT_UPDATED 分层）。
    - **Dispatcher 用现有本地文件巡检，不新增后台服务**：`progress-dispatch` 只读本地状态
      并返回 `advanced`/`needs_send`/`needs_user`，进程重启或新会话可直接再跑。理由是
      宿主没有常驻调度器，新增守护进程会与现有单次发送许可、写租约冲突。
    - **GitHub 交付按十二步逐动作授权**：`scripts/dot_delivery.py` 把 PREFLIGHT…REPORT
      拆成独立步骤，每步先查授权再查顺序；未授权只停在该步并返回缺失动作，不 `--force`、
      不直推保护分支、不跳过 required CI；CI 失败不提供 `--force` 绕过；HEAD 与已验收
      提交不符时在合并前失败；cleanup 只删本任务临时分支且要求合并已核验。
    - **交付包如实声明回传能力**：`chatgpt_return` 默认 `NOT_AVAILABLE`，并显式标注
      “Dot Activity 不是 ChatGPT 收件”。没有真实回传通道时不伪造成功，也不把文件落盘
      当作对话已送达。
    - **验证**：`tests/test_dot_v928.py` 21 项；全量 `tests` **1832 OK**；legacy 853 项
      99F/47E/32S，失败 ID 集合 sha256 与 `HEAD` 纯净树逐字节一致（legacy 不 import
      新模块，**无新增失败，不等于回归通过**）；运行时同步缺失 0 / 不同 0。真实
      commit/push/PR/合并未授权、未执行；真实 Dot 往返与真实 SOL 评审在收口阶段单独取证。

99. **交接可靠性按“两层授权 + 只读对账 + 四级发送证明”实现（2026-12-08，v9.28.1）。**
    - **业务授权与传输许可分开记录、互不替代**：`business_authorization` 证明“用户批准了
      这件业务事”（绑定原始 Task ID、来源、原文、有效期），`single_send_permit` 只证明
      “这一次点击被单独授权”。理由是两封真实信封暴露同一失败形态：业务上早已批准，
      实现却把它当成缺授权重复索取；反过来只有许可也不等于有业务授权。
    - **许可只消费一次、失败不复位**：这是 at-most-once 的锚点。系统不声明 exactly-once，
      也不把“许可已消费”或“发送函数返回”当成送达证据。
    - **PAUSED 不回 PREPARED**：恢复只有三条出口（后继信封 / 落 SEND_UNKNOWN / 显式
      supersede）。理由是把暂停状态当草稿会掩盖“点击后崩溃”，使许可与真实点击脱钩。
    - **SEND_UNKNOWN 只读对账 A/B/C，重发是显式风险决策**：`not_found` 不是“未送达”结论
      （可能迟到），唯一的重新签发入口要求用户显式接受重复风险与目标重确认。
    - **复核完成必须有引用证据**：`review_check` 要求回复引用材料内真实路径、摘要与测试
      数字；它仍是格式核对，不证明逐项理解。这是“能审查的最小充分条件”，不是形式过场。
    - **新增 `rendered` 发送证明级**：GUI 回读文本必然不含 Markdown 标记，严格/空白等价
      在 GUI 下不可满足。信封在 `prepare` 时预算 `rendered_sha256`，发送后在同一折叠口径
      下比对；只证明“渲染后字符一致”，不证明标记被传输，记录为独立等级、不冒充 `strict`。
      这条是被真实往返实测逼出来的实现漏洞，修复方式是补一级证明而不是放宽门禁。
    - **有人值守的扩展重连**：扩展桥断开时点击 huashu-chrome「重连」属人工恢复动作，可由
      用户或经当轮同意的主 Agent 执行；不在无人值守循环里自动点击，重连后仍按状态机只读
      恢复、不因重连而重发。
