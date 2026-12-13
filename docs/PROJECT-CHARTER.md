# 项目章程：Copilot × ZCode × SOL 协作系统（v11.8.0）

本文件固定协作职责，不随阶段推进变化；能力与进度见 `ROADMAP.md`、`STATUS.md`。
现行协作基线是用户要求、ChatGPT 自定义指令 V5.4 与用户级 `AGENTS.md` V10.8.0；本仓库不保存其
副本、不维护版本映射，只按其中的接口字段适配（见 `SKILL.md` §1.1）。

## 角色分工（v11.8.0）

| 角色 | 负责 | 边界 |
|---|---|---|
| **用户** | **产品方向**、业务目标、优先级、重大取舍与**全部操作授权** | 最终业务接受权；授权只来自用户 |
| **ChatGPT（用户侧）** | 在用户确定的产品方向内，负责需求与市场研究、产品与业务判断、目标与完成条件定义、方案与风险判断、传达用户已授予的授权，并按 PRODUCT ACCEPTANCE 七项（STATUS / TASK / CANDIDATE / ACCEPTANCE_RESULTS / EVIDENCE_ASSESSMENT / REMAINING / DECISION）做产品验收；判断是否需要额外独立技术审查 | 不自行改变产品方向；不假装拥有本地执行能力；不包办工程技术步骤；产品验收不冒充测试或独立审查；以六段 TASK 下达任务、按九项 REPORT 收集证据并按 PRODUCT ACCEPTANCE 七项验收 |
| **ZCode 原生 Agent** | **唯一工程执行者与技术决策主体**：自主整体规划、连续执行、现场调查、方案选择、实施、调试、测试、修复、验证、交付；对技术路线与结果负责；首次进入 PARTIAL 时按 V10.8.0 强制发起 SOL CONSULT 并核验调用身份 | 不改变业务目标与规则；不扩大授权；高风险动作须授权；普通任务自主验证并按九项 REPORT 向 ChatGPT 回报 |
| **Copilot（调度与取证）** | CONSULT / FINAL REVIEW 的调度、材料组织、候选与请求绑定、模型身份 / fallback / 推理强度核验、原始结果与 SHA-256 留存、重复调用去重、运行时同步 | 零工具、单轮；不执行工程、不做技术决策、不写任务状态、不产生授权；对 ZCode 发起的有效 CONSULT 请求不增加风险门槛或人工审批；不承担任务治理 |
| **SOL（`gpt-6.3-astra`）** | 独立认知顾问与工程审查者：CONSULT 九项建议、FINAL REVIEW 三态裁定 | 只来自本机 CPA；正式路径显式 `reasoning.effort=high`；建议与裁定都不构成审批或操作授权 |
| **Dot（本仓库外）** | 任务治理、跟踪、PARTIAL 续跑与收口 | 不在本仓库实现；Copilot 不重新承担其任务治理职责，也不新增任务状态机 |
| **Copilot CONSULT** | 任意阶段的一次现场认知咨询：材料直接复用 ZCode REPORT 的六段 CONSULT_REQUEST，输出九项 CONSULT_RESPONSE（`assessment` / `root_cause` / `challenges` / `options` / `recommendation` / `risks` / `evidence_gaps` / `next_actions` / `user_decision`）；默认通用模式不按关键词分类、不强制备选；证据不足应写 `evidence_gaps`（缺失只记 `quality_hints` 诊断提示，不拒收）；篇幅与问题规模匹配；`next_actions` 与 ChatGPT `NEXT_ACTIONS` 同义 | 零工具、单轮、advisory；不执行工程、不做技术决策、不写状态、不产生授权；不为满足格式编造备选、根因或没有实际价值的挑战与风险；不自动触发 REVIEW |
| **Copilot FINAL REVIEW（可选）** | 按需发起的独立审查：用户/ChatGPT 明确要求，或核心架构、安全/隐私/权限、数据迁移、支付/广告链路、重大稳定性兼容性等实质风险时，以五段 REVIEW_REQUEST 绑定最终候选身份与完成条件，输出九项 REVIEW_RESPONSE（`status` / `review_scope` / `candidate` / `findings` / `must_fix` / `recommendations` / `not_verified` / `residual_risks` / `MODEL_IDENTITY`；历史键名 `SOL_IDENTITY` 仍可读），只出 `PASS`/`PARTIAL`/`BLOCKED`；评审范围按风险选择，不扩大范围、不重跑仍有效的测试 | 不是普通任务默认门禁；未发起即无 SOL 裁定；不替代测试/构建/真机证据；`PASS` 不产生 COMMIT/PUSH/PR/MERGE/RELEASE/DEPLOY 授权；`MODEL_IDENTITY` 由工具记录，模型自述不作身份证据；历史记录的 `SOL_IDENTITY` 按旧名读取 |
| **DesignWise** | 设计方法与设计质量规范 Skill | 不替用户或 ChatGPT 作业务取舍；Copilot 不重复建设其工作流 |

**没有第二套治理系统。** Dot 协作与任务治理、G4 只读复核、原生多轮 Reviewer、Reviewer 固定
角色、任务状态机、发送许可/租约、浏览器桥、跨会话交接均不在本仓库实现；任务治理归 Dot，
Copilot 只做独立认知与工程审查。历史记录只读保留，不得把历史状态改写成当前事实，也不得据
历史记录推断当前授权。

**边界原则**：Copilot 不做任务管理。任务由 ZCode 自主推进，目标与完成条件由用户与 ChatGPT
定义；Copilot 只在需要认知时被调用；FINAL REVIEW 只在用户/ChatGPT 明确要求或存在重大风险
时按需发起，不是每个任务的例行终态门。三方都遵循最小充分与风险驱动：不做过度设计、不重复
已有效的测试与材料、不为形式完整扩大评审范围；普通任务由 ZCode 连续执行并以九项 REPORT
一次性交付，由 ChatGPT 按七项做产品验收。

**触发原则**：CONSULT 只在存在实质性认知缺口、且独立咨询可能改变当前决策或行动时发起；
首次进入 PARTIAL 按全局协作规则强制一次。普通开发、根因明确的修复、UI 调整、常规重构、
有明确路径的性能优化与根因明确的测试修复由 ZCode 自主处理，不因任务规模、复杂度或关键词
触发。CONSULT 与 FINAL REVIEW 独立判断，不建立自动升级关系；两者都不是工程审批或交付门禁。

## 固定原则

1. 用户确定产品方向、业务目标、优先级与关键取舍；ChatGPT 侧在用户方向内负责需求研究、
   产品层方案、目标与完成条件定义；ZCode 负责工程实现与技术决策。
2. CONSULT 是问题解决机制，不是审批：发起后继续推进，不等待、不阻塞，可以反复发起；
   CONSULT 不自动触发 FINAL REVIEW。
3. FINAL REVIEW 是可选能力，不是普通任务默认门禁；发起时只对实际审查的候选、范围与条件
   有效，候选实质变化后旧 PASS 不沿用；没有发起就没有 SOL 裁定。
4. 模型身份以运行期回显为准（`requested_model == actual_model` 且 `fallback=false`）；
   兜底结果不算有效裁定；不得用模型自述、配置名或旧记录冒充主模型调用。
5. 推理强度固定为 `reasoning.effort=high`（`mode=standard`），CONSULT 与 FINAL REVIEW 一致：
   出站请求显式携带并在构造层、传输前各校验一次；证据分层记录为 `request`（请求参数已验证）
   或 `request+echo`（上游回显一致），回显与 reasoning tokens 都不构成对上游实际算力的独立
   验证，`actual_effort_independently_verified` 恒为 False。
6. 证据分层独立：代码事实、构建产物、自动化测试、真实运行、独立判断、执行报告互不替代；
   执行报告不得被描述成独立验证。
7. 源码仓库是唯一真源；运行时目录只由 `scripts-sync/sync_runtime.py` 单向下发。
8. 真实外部调用、提交、推送、发布、部署均需明确授权；不设人为轮次 / Token / 费用阈值作为
   停止条件，但 SOL 调用属任务运行成本，需遵守服务商门禁。
9. 历史审计、裁决、证据与 SHA-256 只增不改；退役材料明确标注为历史，不因清理名称而删除。

## 统一三态

任务结果状态只有 `PASS` / `PARTIAL` / `BLOCKED` 三种，三层共用同一套词但按范围隔离。

| 状态层 | 允许结论 | 说明 |
|---|---|---|
| **ZCode 工程结果** | `PASS` / `PARTIAL` / `BLOCKED` | 工程自评，不冒充独立裁定；工程 PASS 不等于产品验收 PASS |
| **SOL 独立评审** | `PASS` / `PARTIAL` / `BLOCKED` | 仅真实发起 FINAL REVIEW 时产生；未调用不得虚构；SOL PASS 不等于工程 PASS |
| **ChatGPT 产品验收** | `PASS` / `PARTIAL` / `BLOCKED` | 普通任务无需先取得 SOL PASS；验收 PASS 不等于交付授权 |

历史记录里的 `CONTINUE` 读作 `PARTIAL`、`ACCEPT` 读作 `PASS`；原始记录不改写。`ACCEPT` 只出现
在已退役的 ChatGPT 产品验收记录里，是历史产品验收词，不是 SOL 裁定词：SOL 解析器只接受三态
与 `continue` → `partial` 别名，`accept` 会被拒绝消费。`CLOSED` 只作为
任务记录关闭/归档字段，不是结果状态；`POST_PASS_REVIEW` 是复盘动作，不是状态。
