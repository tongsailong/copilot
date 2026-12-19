# 项目章程：Copilot × ZCode 协作系统（v14.0.0）

本文件固定协作职责，不随阶段推进变化；能力与进度见 `ROADMAP.md`、`STATUS.md`。
现行协作基线是用户要求、ChatGPT 当前自定义指令与用户级 `AGENTS.md` 当前正式规则（接口字段沿用
ChatGPT V6.0 / ZCode V11.1.0 兼容基线）；本仓库不保存其副本、不维护版本映射，只按其中的接口字段适配（见 `SKILL.md` §1）。

## 角色分工（v14.0.0）

| 角色 | 负责 | 边界 |
|---|---|---|
| **用户** | **产品方向**、业务目标、优先级、重大取舍与**全部操作授权** | 最终业务接受权；授权只来自用户 |
| **ChatGPT（用户侧）** | 在用户确定的产品方向内，负责需求与市场研究、产品与业务判断、目标与完成条件定义、方案与风险判断、传达用户已授予的授权，并按 PRODUCT ACCEPTANCE 七项（STATUS / TASK / CANDIDATE / ACCEPTANCE_RESULTS / EVIDENCE_ASSESSMENT / REMAINING / DECISION，参考结构）做产品验收；判断是否需要额外独立技术审查 | 不自行改变产品方向；不假装拥有本地执行能力；不包办工程技术步骤；产品验收不冒充测试或独立审查；GOAL / PRODUCT RULES / BOUNDARIES / ACCEPTANCE 四项按需使用，不强制固定模板 |
| **ZCode 主代理** | **唯一工程执行者与技术决策主体**：自主整体规划、连续执行、现场调查、方案选择、实施、调试、测试、修复、验证、交付；对技术路线与结果负责；按用户级 AGENTS.md 当前规则发起五类强制 CONSULT（不设认知收益门槛）并核验调用身份 | 不改变业务目标与规则；不扩大授权；高风险动作须授权；普通任务自主验证并整理工作回报 |
| **Copilot（默认 `gpt-6.3-astra-medium`，两级授权备用）** | 高级问题解决顾问与按需独立评审者：CONSULT（主动发现、根因、可执行方案、CHALLENGE）与可选 FINAL REVIEW；材料组织、候选与请求绑定、模型身份 / fallback / 推理强度核验、原始结果与 SHA-256 留存、重复调用去重由实现层完成 | 零工具、单轮；不执行工程、不接管技术决策、不写任务状态、不产生授权；不是审批节点；对 ZCode 发起的有效 CONSULT 请求不增加风险门槛或人工审批；不承担任务治理 |

**能力，不是角色**：

| 能力 | 用途 | 边界 |
|---|---|---|
| **CONSULT** | 任意阶段的一次独立技术咨询：材料复用 ZCode 的工作回报，输出九项 CONSULT_RESPONSE（`assessment` / `root_cause` / `challenges` / `options` / `recommendation` / `risks` / `evidence_gaps` / `next_actions` / `user_decision`）与可选 `solution` / `discoveries`；V12.0.0 可用 `--prior-review` 最小复用有效 REVIEW（旧判断非新证据、不替代本轮独立判断），并通过 `--prior-consult`/`--feedback` 保持多轮目标连续与执行反馈闭环；默认通用模式不按关键词分类、不强制备选；证据不足应写 `evidence_gaps`；篇幅与问题规模匹配 | 零工具、单轮、建议性；不执行工程、不接管技术决策、不写状态、不产生授权；不自动触发 REVIEW |
| **CHALLENGE** | 技术挑战：挑战隐含假设、指出证据缺口与边界条件、反向论证、比较更简单的替代 | 是 CONSULT 的工作方式，复用同一次调用与 `challenges` 字段；不新增调用类型、审批阶段或门禁 |
| **FINAL REVIEW（可选）** | 按需独立评审：用户明确要求（含 ChatGPT 在用户明确委托及授权范围内转达的用户决定）时执行；其余由 ZCode 按实际风险与审查价值按需发起，风险线索不自动构成强制。以五段 REVIEW_REQUEST 绑定最终候选身份与完成条件，输出九项 REVIEW_RESPONSE（`status` / `review_scope` / `candidate` / `findings` / `must_fix` / `recommendations` / `not_verified` / `residual_risks` / `MODEL_IDENTITY`；历史键名 `SOL_IDENTITY` 仍可读，V11.19.0 另有可选 `findings[].scope`、`root_cause_analysis` 与 `next_step`），只出 `PASS`/`PARTIAL`/`BLOCKED` | 不是普通任务默认门禁；未发起即无 Copilot 裁定；不替代测试/构建/真机证据；`PASS` 不产生 COMMIT/PUSH/PR/MERGE/RELEASE/DEPLOY 授权；`MODEL_IDENTITY` 由工具记录，模型自述不作身份证据；范围字段不降低重大缺陷/证据缺口阻断效力，退出建议仅为认知指引 |

**模型与角色分离**：Copilot 是协作角色与能力入口；V12.1.0 起所有正式调用统一为有序三级
模型路由：默认主模型 `gpt-6.3-astra-medium`（`reasoning.effort=medium`），第一备用
`gpt-6.3-astra`（`medium`），第二备用 `gpt-6.2-sol`（`high`）。两级备用均为正式授权模型，
只在可明确归因的模型级/传输级故障时按序回退、每级最多一次、成功即停，不再是独立协作角色。
`copilot-sol-*` schema、`sol_call.py` / `copilot_sol.py`、`COPILOT_SOL_*` 环境变量与
`.copilot-sol/` 目录名是保留的底层兼容接口，不改名、不迁移。V13.0.0 按职责拆分模块、
统一请求规范化/记录核验/模型路由与运行时来源证据，提示词改为模型中性；V14.0.0 仅做认知效率
与调用性能定点优化（总等待预算但不默认跳过同域 Astra、提示词/契约去重、跨轮上下文增量与
未决字段优先、REVIEW 预检建议与已解决项紧凑渲染、统计归因修正），不改变三级路由、角色职责、
协作触发、证据可信度与授权边界。

**DesignWise（外部 Skill）**：设计方法与设计质量规范归 DesignWise；Copilot 只通过
`references/design-review.md` 提供可选咨询通道，不重复建设其工作流，也不替用户或 ChatGPT
作业务取舍。

**没有第二套治理系统。** Dot 协作与任务治理、G4 只读复核、原生多轮 Reviewer、Reviewer 固定
角色、任务状态机、发送许可/租约、浏览器桥、跨会话交接均不在本仓库实现；任务由 ZCode 自主
推进，Copilot 只做独立认知与工程评审。历史记录只读保留，不得把历史状态改写成当前事实，也不得
据历史记录推断当前授权。

**边界原则**：Copilot 不做任务管理。任务由 ZCode 自主推进，目标与完成条件由用户与 ChatGPT
定义；Copilot 只在需要认知时被调用；FINAL REVIEW 只在用户明确要求（含 ChatGPT 在明确委托及
授权范围内转达）或 ZCode 判断存在实质审查价值时按需发起，ChatGPT 自主建议不构成用户要求；
不是每个任务的例行终态门。三方都遵循最小充分与风险驱动：不做过度设计、不重复
已有效的测试与材料、不为形式完整扩大评审范围；普通任务由 ZCode 连续执行并一次性交付，由
ChatGPT 做产品验收。

**触发原则**：CONSULT、免调与工程状态以用户级 `AGENTS.md` 当前规则为唯一权威，本仓库不另设
门槛或扩大/缩小强制项。强制 CONSULT 五类独立（首次真实工程 PARTIAL、复杂根因、架构设计/重大
技术取舍、重大技术风险或实质性技术判断分歧、用户明确要求独立技术咨询），任一满足即须真实
发起，不设认知收益门槛；首次真实工程 PARTIAL 确认即绑定事件，来源不限、既往咨询结论不能
替代、原因明确或易修不免；进度汇报、尚未运行的计划内验证、尚未得出结论以及 REVIEW/产品验收
自身范围的 PARTIAL 不构成真实工程 PARTIAL；其中指出的真实工程缺口由 ZCode 按全局 §4.1–§4.3 独立判定，仅首次实际进入工程 PARTIAL 时绑定事件，直接 BLOCKED 不虚构 PARTIAL，其他四类强制触发独立判断，已产生的义务不因后续状态变化消失。
五类之外按需咨询看实质认知缺口与决策影响；普通开发、根因明确的修复、UI 调整、常规重构、
有明确路径的性能优化与根因明确的测试修复由 ZCode 自主处理，不因任务规模、复杂度或关键词
触发。上述免调仅在未命中五类强制项且无用户明确要求时适用；命中时普通任务也须执行。CONSULT
与 FINAL REVIEW 独立判断，不建立自动升级关系；两者都不是工程审批或交付门禁。

## 固定原则

1. 用户确定产品方向、业务目标、优先级与关键取舍；ChatGPT 侧在用户方向内负责需求研究、
   产品层方案、目标与完成条件定义；ZCode 负责工程实现与技术决策。
2. CONSULT 是问题解决机制，不是审批：发起后继续推进，不等待、不阻塞，可按去重与增量规则再次发起；
   CONSULT 不自动触发 FINAL REVIEW。CHALLENGE 只是 CONSULT 的提问方式。
3. FINAL REVIEW 是可选能力，不是普通任务默认门禁；发起时只对实际审查的候选、范围与条件
   有效，候选实质变化后旧 PASS 不沿用；候选变化不自动要求重新评审，是否复审按任务是否仍
   需要裁定与审查价值判断；没有发起就没有 Copilot 裁定。
4. 模型身份以运行期回显与正式校验为准：主模型与两级授权备用（`gpt-6.3-astra`、`gpt-6.2-sol`）
   均可为正式认知来源；CPA 已确认 `gpt-6.3-astra-medium` 是 `gpt-6.3-astra` 的别名，只接受
   严格白名单 canonical 回显，其他不一致仍拒绝。授权备用成功接管且身份、响应、候选绑定、
   尝试序列等全项校验通过时结果有效，记录及实际身份/层级/尝试顺序如实标注、不冒充主模型、
   不自动无效；`fallback_used=true` 本身不证明成功或失败。回退只由可归因模型级/传输级故障
   触发，业务 PARTIAL、评审不通过、证据不足等有效回复不触发，且不绕过任何安全约束。不得用
   模型自述、配置名或旧记录冒充主模型调用。
5. 推理强度按模型钉死：`gpt-6.3-astra-medium` 与 `gpt-6.3-astra` 为 `reasoning.effort=medium`，
   `gpt-6.2-sol` 保持 `high`，均显式 `mode=standard`，CONSULT、CHALLENGE、REVIEW 全部正式路径
   一致：出站请求显式携带并在构造层、传输前各校验一次；不自动升档、降档或依赖默认值。证据分层
   记录为 `request`（请求参数已验证）或 `request+echo`（上游回显一致），回显与 reasoning
   tokens 都不构成对上游实际算力的独立验证，`actual_effort_independently_verified` 恒为 False。
   V11.18.0 前的历史 `high` 记录保留原文并按版本继续可验证，不被 medium 请求复用。
6. 证据分层独立：代码事实、构建产物、自动化测试、真实运行、独立判断、执行报告互不替代；
   执行报告不得被描述成独立验证。
7. 源码仓库是唯一真源；运行时目录只由 `scripts-sync/sync_runtime.py` 单向下发。
8. 真实外部调用、提交、推送、发布、部署均需明确授权；不设人为轮次 / Token / 费用阈值作为
   停止条件，但 Copilot 调用属任务运行成本，需遵守服务商门禁。**模型调用成本授权不等于对外
   传输授权**：只提交任务必需、且不超出任务数据边界的材料；超出边界须另行取得用户授权。
9. 历史审计、裁决、证据与 SHA-256 只增不改；退役材料明确标注为历史，不因清理名称而删除。

## 统一三态

任务结果状态只有 `PASS` / `PARTIAL` / `BLOCKED` 三种，三层共用同一套词但按范围隔离。

| 状态层 | 允许结论 | 说明 |
|---|---|---|
| **ZCode 工程结果** | `PASS` / `PARTIAL` / `BLOCKED` | 工程自评，不冒充独立评审；工程 PASS 不等于产品验收 PASS |
| **Copilot 独立评审** | `PASS` / `PARTIAL` / `BLOCKED` | 仅真实发起 FINAL REVIEW 时产生；未调用不得虚构；Copilot PASS 不等于工程 PASS |
| **ChatGPT 产品验收** | `PASS` / `PARTIAL` / `BLOCKED` | 普通任务无需先取得 Copilot PASS；验收 PASS 不等于交付授权 |

历史记录里的 `CONTINUE` 读作 `PARTIAL`、`ACCEPT` 读作 `PASS`；原始记录不改写。`ACCEPT` 只出现
在已退役的 ChatGPT 产品验收记录里，是历史产品验收词，不是 Copilot 裁定词：Copilot 解析器只
接受三态与 `continue` → `partial` 别名，`accept` 会被拒绝消费。`CLOSED` 只作为
任务记录关闭/归档字段，不是结果状态；`POST_PASS_REVIEW` 是复盘动作，不是状态。
