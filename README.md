# Copilot — Astra 现场技术顾问与按需独立评审（ZCode Skill）

**On-site CONSULT / CHALLENGE & on-demand FINAL REVIEW for ZCode, powered by GPT-6.3 Astra**

[![CI](https://github.com/tongsailong/copilot/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/tongsailong/copilot/actions/workflows/ci.yml)

Copilot 是运行在 ZCode 内的 **GPT-6.3 Astra 现场高级技术顾问与独立评审者**，只提供三项能力：

1. **CONSULT** — 任意工程阶段的一次独立技术咨询：问题本质、根因判断、当前方案的问题、可选路线与
   优先级、风险取舍、明确的下一步执行建议。
2. **CHALLENGE** — 技术挑战，是 CONSULT 的工作方式：挑战隐含假设、指出证据缺口与边界条件、
   反向论证、比较更简单的替代。复用同一次调用与 `challenges` 字段，不是新增调用或审批阶段。
3. **FINAL REVIEW（可选）** — 按需发起的独立评审，绑定最终候选身份与完成条件，只输出
   `PASS` / `PARTIAL` / `BLOCKED`。它不是普通任务的默认门禁：普通任务由 ZCode 自主实施、
   测试和验证，向 ChatGPT 提交工作回报并由其产品验收；CONSULT 不自动触发 REVIEW。

它**不**登记任务、**不**维护状态机、**不**做计划与进度管理、**不**执行工程、**不**接管技术决策、
**不**替代用户授权、**不**发外部消息、**不**启动浏览器、**不**保存聊天记录。

ZCode 遇到根因不明、连续失败、重大技术分歧、实质风险或强制条件缺口时，可以**主动**发起
CONSULT——不需要用户批准，咨询不是审批；收到建议后自行核实、自主决定实现方式并继续推进。

## 角色与边界

| 角色 | 职责 | 边界 |
|---|---|---|
| **用户** | **产品方向**、目标、优先级、重大取舍、**全部操作授权**、最终业务接受 | Copilot 的 PASS 不产生任何授权 |
| **ChatGPT（用户侧）** | 在用户确定的产品方向内，负责产品与市场研究、目标/业务规则/完成条件定义、方案与风险判断、传达用户已授予的授权，并按 PRODUCT ACCEPTANCE 七项做产品验收 | Copilot 不重新定义目标、不改写条件；不自行改变产品方向；不冒充工程执行者 |
| **ZCode 主代理** | **唯一工程执行者与技术决策主体**：自主整体规划、连续执行、调查、方案、实现、构建、测试、修复、验证、交付；首次确认真实工程 PARTIAL 时按全局规则强制发起一次 Copilot CONSULT（既往结论不能替代） | 不擅自改变产品目标或授权范围；普通任务自主验证并整理工作回报 |
| **Copilot（默认 `gpt-6.3-astra-medium`，两级授权备用）** | 按需 CONSULT（含 CHALLENGE）建议与可选 FINAL REVIEW 独立评审 | 零工具、单轮；不执行、不接管技术决策、不治理；未发起即无裁定 |

三条不可混淆的边界：

1. **Copilot 没有工具**。它对现场的全部认知来自调用方整理的材料；说「已读代码」不等于读过。
2. **CONSULT 不是审批**。ZCode 核实后自行决定采纳与否；不等待、不阻塞。
3. **PASS 只是工程质量判断**。COMMIT / PUSH / PR / MERGE / RELEASE / DEPLOY 仍需用户分别授权。

## 快速开始

```bash
# 0) 配置自检（不联网、不回显凭据）
python3 ~/.zcode/skills/copilot/scripts/copilot_sol.py doctor

# 1) 候选身份（Git 树/状态/改动文件/APK）
python3 ~/.zcode/skills/copilot/scripts/copilot_sol.py evidence \
  --workspace . --apk build/app.apk --out .copilot-sol/candidate.json

# 2) 现场咨询
python3 ~/.zcode/skills/copilot/scripts/copilot_sol.py consult \
  --materials site.md --question "根因是 A 还是 B？下一步先做什么？" \
  --candidate .copilot-sol/candidate.json --out .copilot-sol

# 3) 最终裁定（可选；需要独立审查时发起，必须带候选身份与完成条件）
python3 ~/.zcode/skills/copilot/scripts/copilot_sol.py review \
  --materials review.md --candidate .copilot-sol/candidate.json \
  --criteria criteria.json --out .copilot-sol

# 4) 核验记录（身份 / fallback / 原文摘要 / 现场候选是否仍一致）
python3 ~/.zcode/skills/copilot/scripts/copilot_sol.py verify \
  --record .copilot-sol/review-*.json
```

协议细节：`references/consult.md`、`references/final-review.md`、`references/evidence.md`、
`references/runtime.md`；设计咨询见 `references/design-review.md`。

## 运行环境

- **Python 3.10+**（开发与验证环境 3.12；CI 矩阵 **3.10 / 3.12**）。**仅用标准库**，无第三方依赖。
- **Copilot 通道（可选）**：本机 OpenAI 兼容端点 `http://127.0.0.1:8317/v1`（Responses API）。
  V12.1.0 起所有正式调用路径统一为有序三级模型路由：默认主模型 `gpt-6.3-astra-medium`
  （`reasoning.effort=medium`），第一备用 `gpt-6.3-astra`（`medium`），第二备用 `gpt-6.2-sol`
  （`high`）。仅当前一级发生可明确归因的模型级/传输级故障时才调用下一级，每级最多一次；
  两级备用都是正式授权来源（不可作为正式调用的显式请求模型），成功接管且核实通过的结果有效。
  CPA 已确认 `gpt-6.3-astra-medium` 是 `gpt-6.3-astra` 的别名，上游可能回显 canonical 名；
  只接受严格白名单别名。`gpt-6.3-astra-medium` 与 `gpt-6.3-astra` 共用同一上游模型与故障域，
  `gpt-6.2-sol` 是不同上游模型但仍共用本机 CPA/OAuth 账号池。凭据来自 `CUSTOM_127_API_KEY`
  或 `~/.zcode/v2/provider_config.json`。非本机地址一律拒绝。没有该环境时 `doctor` 会如实报告，
  `consult` / `review` 明确失败而不会伪造结论。

## 安装与同步

本仓库是**唯一源码**；`~/.zcode/skills/copilot` 是构建产物，只允许从本仓库单向下发。

```bash
git clone https://github.com/tongsailong/copilot.git
cd copilot
python3 -B scripts-sync/sync_runtime.py --check             # 查看与现有运行时的差异
python3 -B scripts-sync/sync_runtime.py --apply             # 单向写入
# 清理退役文件时才用：必须给出旧版本受管清单，只删已核验的旧受管文件
python3 -B scripts-sync/sync_runtime.py --apply --prune --prune-from OLD.sha256
python3 -B scripts-sync/sync_runtime.py --check             # 期望：缺失 0、不同 0
```

默认 `--apply` **只写受管文件**：不删除运行时多出的文件，也不写 `__pycache__` 等构建产物，
同步的写入范围可以逐文件核对。

分发范围：`SKILL.md`、`scripts/**/*.py`、`references/**/*.md`。`tests/`、`legacy/`、`docs/`、
`manifests/`、`scripts-sync/`、`README.md`、`AGENTS.md` 不分发。同步原子替换并写后复核 SHA-256，
源工作区脏或版本低于运行时默认拒绝（`--allow-dirty` / `--allow-downgrade` 显式覆盖）。

新开的 ZCode 会话才会加载新版本（Skill 元数据在会话启动时缓存）。

**Hook 兼容**：旧版全局 Hook 配置可能仍指向 `scripts/copilot_stop_guard.py`。v11 起该文件是
严格无副作用的空操作（只读 stdin、exit 0、不输出），不会阻断会话也不会注入任何内容。要彻底
移除，需要用户自行修改 `~/.zcode/cli/config.json`（Copilot 不修改全局配置）。

## 持续集成（CI）

`.github/workflows/ci.yml` 在 **push 到 `main`** 与 **指向 `main` 的 Pull Request** 上运行，
矩阵为 Python **3.10 / 3.12**，每个 Job 依次执行：

```bash
python3 -m compileall -q scripts scripts-sync tests
python3 -B -m unittest discover -s tests -p 'test_*.py'
python3 -B scripts-sync/sync_runtime.py --verify-baseline
```

CI 的安全边界（外部 PR 的代码视为不可信）：普通 `pull_request` 事件、`permissions: contents: read`、
`persist-credentials: false`、不引用 Secrets、不调用 Copilot、不访问本机 Provider、只做只读检查、
Action 固定到完整 commit SHA。

## 安全边界

- **授权**：commit、push、发布、部署、付费、生产数据与 Provider/安全策略修改都须用户明确授权；
  Copilot 命令本身不构成授权，Copilot 的 PASS 也不构成授权。
- **不伪造**：模型身份以运行期回显与正式校验为准（主模型直接成功要求未 fallback 且回显为请求
  模型或其严格白名单 canonical 别名；授权备用成功接管须请求为主模型、实际为对应级授权备用
  模型、尝试序列齐全且身份、响应、候选绑定等校验全部通过）；解析失败、截断、身份不符一律
  显式失败，失败记录 `ok=false` 且**不含 verdict**。授权备用成功结果有效并标注实际身份与
  回退层级，不冒充主模型。
- **不沿用旧结论**：REVIEW 绑定 `candidate_sha256` 并要求模型逐字回显；`verify` 按记录里的候选
  重新采集现场（含 APK 与显式证据文件）并报 `candidate-changed` / `materials-changed`，同时
  重新解析原文核对 `verdict` / `criteria` 确实来自该原文。
- **不存凭据**：仓库与分发物中不含 API Key、凭据、真实调用记录（`.copilot-sol/` 被 Git 忽略）。
- **不删除历史**：`references/history.md`、`docs/` 保留历史原文，只读、不改写、不迁移。

## 已知限制

- **只提供能力，不做治理**：没有任务台账、没有状态机、没有计划器、没有门禁、没有自动提醒、没有
  浏览器桥。需要任务管理时用 ZCode 自身与用户约定，Copilot 不提供。
- **Copilot 零工具**：材料是它认知的上限。材料不完整时结论会失真，需补材料重问。
- **授权兜底可用且如实标注**：可归因的模型级/传输级故障按
  `gpt-6.3-astra-medium` → `gpt-6.3-astra` → `gpt-6.2-sol` 有序回退，每级最多一次，成功即停。
  成功接管且身份、响应、候选绑定等全项校验通过时结果有效，记录 `fallback_used=true`、
  `fallback_tier`、`fallback_model`、`actual_model`、`model_attempt_order` 与逐次 attempts；
  不冒充主模型、不自动重调主模型；未授权、越序、缺尝试证据或校验失败才无效。业务判断
  PARTIAL、评审不通过、证据不足等正常有效回复不触发回退。正式调用（CONSULT / REVIEW）显式
  指定备用模型会在发送前被拒绝（`cognition_model_not_primary`）。
  `COPILOT_SOL_FALLBACK=off` 可整体关闭兜底。
- **平台**：面向 POSIX；Windows 原生环境未验证。
- **`legacy/`**：v5 历史实现与历史测试，只作追溯，不参与分发与门禁。

## 目录

```text
copilot/
├── SKILL.md                     # Skill 入口与规则（分发）
├── scripts/                     # 运行时脚本（分发，22 个）
│   ├── sol_call.py              # 唯一网络与凭据入口 + 兼容 facade（传输、身份、回退编排）
│   ├── copilot_sol.py           # CLI：consult / review / evidence / verify / doctor
│   ├── copilot_*.py             # 路由/输入/视觉/输出/提示词/请求/核验/投影/日志/渲染等模块
│   ├── candidate_identity.py    # copilot-candidate/v1 候选摘要
│   ├── lib_common.py            # 脱敏与摘要
│   └── copilot_stop_guard.py    # 全局 Hook 兼容入口（空操作）
├── references/                  # 协议与实现参考（分发）
│   ├── consult.md               # CONSULT 协议
│   ├── final-review.md          # FINAL REVIEW 契约与三裁定
│   ├── evidence.md              # 候选身份、证据分层、独立取证
│   ├── runtime.md               # 传输、退出码、记录结构
│   ├── design-review.md         # 设计审美咨询（可选通道）
│   └── history.md               # 版本沿革（只读历史）
├── tests/                       # 当前测试套件
├── docs/                        # 决策、状态、路线图、历史专项文档
├── manifests/                   # 源码 SHA-256 基线
├── scripts-sync/                # 源码 → 运行时同步工具
└── legacy/                      # v5 历史实现与历史测试（不分发）
```

## 开发

```bash
python3 -m compileall -q scripts
python3 -B -m unittest discover -s tests -p 'test_*.py'
python3 -B scripts-sync/sync_runtime.py --baseline          # 分发源码变化后重建基线
python3 -B scripts-sync/sync_runtime.py --verify-baseline   # 只读校验
python3 -B scripts-sync/sync_runtime.py --apply     # 下发
python3 -B scripts-sync/sync_runtime.py --check     # 复查：缺失 0、不同 0
```

新增行为需要有对应测试；不为通过而放宽断言或删除测试。提交只暂存明确路径。详见
`CONTRIBUTING.md`、`AGENTS.md` 与 `docs/DECISIONS.md`。

## 版本演进

| 版本 | 要点 |
|---|---|
| **v14.0.0** | **认知效率与调用性能重构**：保留 v13 单一职责模块与全部协作/模型/Schema/授权不变量；正式调用增加总等待预算 `--total-timeout`（默认 510s，覆盖主模型与两级备用、单次尝试 timeout 受剩余预算约束、预算不足不发起下一级，记录 `wait_budget`/`budget_exhausted`；不默认跳过同域 Astra、不自动重试）；提示词/输出契约去重、反馈块压缩与未决字段优先、目标锚点去重；定向 REVIEW 仅压缩调用方已报 resolved 且有实际验证证据的旧 finding 详情；REVIEW `preflight` 新增非阻断 `sufficiency_guidance` 材料充分性提示；`task_metrics.py --copilot-usage` 默认当前工作区记录源、有界 CPA 窗口、失败/回退成本与逻辑输入重复归因（分析指纹不作缓存/授权/request_key）；历史与模型配置兼容 |
| **v13.0.0** | **核心架构重构与认知效率优化**：`sol_call.py` / `copilot_sol.py` 按职责拆分为单一职责模块并保持 `sol_call.py` 唯一网络/凭据入口与兼容 facade；统一请求文本规范化、请求指纹、记录核验与结果消费 API（缓存复用、正式输出、父记录继承、partial、verify 同源）；父 CONSULT/REVIEW 继承补全原文重放核验；回退派生字段与尝试链按版本闭合校验；提示词去身份写死与重复模板、最新执行反馈前置；运行时来源记录覆盖全分发模块清单、入口归属/摘要约束与调用期间稳定性校验；合法失败证据单独审计但永不作为正式结论消费；保留三级模型路由、协作机制、CLI、零工具、候选冻结、防重复调用、中断恢复、视觉与历史兼容 |
| **v12.1.0** | **默认模型切换与有序三级故障回退**：正式调用路径统一默认主模型 `gpt-6.3-astra-medium`（`reasoning.effort=medium`）→ 第一备用 `gpt-6.3-astra`（`medium`）→ 第二备用 `gpt-6.2-sol`（`high`），复用既有故障分类/超时/重试策略，每级最多一次、成功即停、不循环；CPA 确认 `gpt-6.3-astra-medium` 为 `gpt-6.3-astra` 别名，严格白名单 canonical 回显核验，其他不一致仍拒绝；两级备用为正式授权模型，成功且核实通过的结果有效，不自动重调主模型；业务 PARTIAL/证据不足等有效结果与非回退错误不触发回退，回退不绕过身份/参数/候选绑定；记录新增 `fallback_tier`/`fallback_model`/`requested_effort`/`model_attempt_order`/逐次 efforts 与决策原因，失败记录保留完整尝试路径；请求指纹按初始请求模型与 effort 生成，新旧模型请求不复用；历史记录按版本主模型（>=12.1.0 新默认，11.8–12.0 `gpt-6.3-astra`，<11.8 `gpt-6.2-sol`）与授权链继续验证；V12.0.0 协作机制、触发规则与证据要求不变 |
| **v12.0.0** | **现场问题解决与持续认知协作**：`consult --prior-review` 最小复用有效 REVIEW（候选关系/findings/根因聚合/退出建议/处置/轮次链，`v2` 有界投影与省略披露、`feedback_binding` 指纹绑定、`verify`，保留类型边界与首次 PARTIAL 强制 CONSULT）；多轮目标锚点/增量/`--goal-replace` 与执行反馈闭环、路线重判、执行与独立判断分工；统一 CONSULT 有效性与展示/复用口径；终端/Markdown 补齐关键认知指导并只对无效结果标诊断；`verify` 从原文完整重放 REVIEW 字段并拒绝缺失/别名冲突；对齐全局规范 V16.0.0；模型路由、推理强度、Provider、零工具、视觉与历史兼容不变 |
| **v11.19.0** | **评审收敛与根因决策**：REVIEW 可选 `scope`（仅归类，不降低 blocking/major defect/evidence_gap 的阻断效力）、`root_cause_analysis`（同机制重复根因聚合、方案动作与最小验证）、`next_step`（退出建议；`targeted_rereview` 须说明自验不足/焦点/最小证据/停止条件）；默认一次完整 REVIEW + 可选一次定向复审后自验，第三轮起不默认推荐同一复审（仅认知指引，无硬门禁）；`review --prior-review --finding-disposition` 由工具校验并注入上一轮最小增量上下文（旧判断非新证据、旧/新候选区分、轮次链），`review_context_sha256` 进入可选请求指纹、`review_context` 可 `verify`；无参数/旧记录兼容，CONSULT 可复用 REVIEW findings 但不替代强制触发。模型路由、推理强度、Provider、超时/重试/兜底、零工具、视觉与身份/候选校验不变 |
| **v11.18.0** | **推理强度统一 medium 与效率收敛**：主模型 `gpt-6.3-astra` 全部正式调用路径统一 `reasoning.effort=medium`，授权备用 `gpt-6.2-sol` 保持 `high`，均显式 `mode=standard`、构造/传输前校验、上游回显一致性核验；请求指纹纳入 `reasoning_effort`，匹配记录按版本区分新旧，V11.18.0 前历史 `high` 记录继续可 `verify` 且不会被 medium 请求复用；REVIEW 一次给全/定向复审范围收敛、CONSULT 输出与增量反馈提示词收敛；记录补充失败尝试与总耗时、journal 推理强度与失败思考配置。Provider、模型路由、超时、重试/兜底策略、证据/候选/视觉/授权边界不变 |
| **v11.17.3** | **评审修复**：CONSULT 非门禁表述限定为不阻断其他授权内工程工作且不免除已触发义务；final-review PASS 后重开补候选实质变化（全局 §4.4）；候选绑定说明统一为缺 candidate_sha256 或条件清单不合法/重复拒绝发送、空清单不能 PASS；协议、引擎、字段、模型路由不变 |
| **v11.17.2** | **评审修复**：CONSULT 明确不阻断其他授权内工程工作、不免除已触发任务义务；`--problem-type` 帮助说明默认 `auto` 视为 `general` 且不按文本分类；协议、引擎、字段、模型路由不变 |
| **v11.17.1** | **评审修复**：仓库活动反馈摘要明确 `--prior-consult` 接受身份、响应及绑定校验有效（含授权备用成功接管）的 CONSULT 记录；首次 PARTIAL 示例改为独立核实的工程缺口与授权内推进依据，区分 task_id/session_id。协议、模型路由、Schema 与脚本契约不变 |
| **v11.17.0** | **评审一致性修复**：REVIEW 来源的真实工程缺口统一由 ZCode 按全局 §4.1–§4.3 独立判定，仅首次实际进入工程 PARTIAL 才绑定事件，直接 BLOCKED 不虚构 PARTIAL；移除 REVIEW 开头强制 CONSULT 自动升级暗示；仓库去重摘要明确首次 PARTIAL/新用户要求例外。协议、模型路由、Schema 与脚本契约不变 |
| **v11.11.0** | **GPT 驱动型认知架构重构**：把 Copilot 收敛为「证据输入 → 可判断输出 → 执行结果驱动修订」的认知适配层，而不是流程编排器。①CONSULT 新增无状态增量反馈：`--prior-consult` 只取身份有效、未兜底父记录的最小摘要，`--feedback` 承载 ZCode 真实执行结果；反馈块先于旧判断发送、旧结论标注为「判断，不是新证据」，回复须逐项说明仍成立/被推翻、修订判断、falsifier 与 `evidence_gaps`，反馈摘要进入 `request_key` 与 journal 对账。②修复三处请求一致性缺陷：显式 `--problem-type` 真正进入提示词；CLI 与传输层共用问题解析入口，预登记 `request_key` 与成功记录一致；`owner=executor` 条件不再把模型文本当执行者依据（无调用方依据的 `met` 降为 `unverified`，模型原文只存 `model_evidence`）。③`SKILL.md` 从约 30K 字符瘦身为定位/触发/反馈/证据授权底线/命令入口的调度层，细节留在 `references/`。Provider、模型路由、Schema 名、候选绑定与历史记录重放不变 |
| **v11.10.0** | **高级问题解决能力与评审循环治理**：针对 13 轮真实 REVIEW 记录的结构性循环。①CONSULT 增加向后兼容的可选 `solution`（P0/P1/P2 可执行方案单元：动作｜机制｜边界｜验收信号｜失败处理）与 `discoveries`（材料范围内未问但影响目标的最多 3 条主动发现），让顾问产出方案而不只是问题清单。②finding 分类 `defect` / `evidence_gap` / `process` / `improvement` / `limitation`：只有前两类能阻止 PASS，流程、优化、限制类建议进 `recommendations`；缺省按 `defect` 保持历史兼容。③条件归属 `owner=model|tool|executor`：`review_identity` 与 `candidate_binding` 由工具核销（模型自报存 `model_status` 不参与裁定），`executor` 条件以调用方状态与依据为准——消除「模型无法在自身调用内证明自身身份」的自指循环。④问题生命周期 `history`（resolved/open/unverifiable/reopened），`reopened` 必须带本轮新证据，已解决问题不得无新证据重提，不再为 PASS 重复整轮评审。⑤REVIEW 允许零 finding，`partial` 必须有可执行 `must_fix`，`blocked` 必须有 defect/evidence_gap 的 blocking 发现。Provider、主/兜底模型、Schema 名、脚本与 CLI、环境变量、历史记录重放全部不变 |
| **v11.9.1** | **规则纠偏**：对齐 ChatGPT V6.0 / ZCode V11.1.0。①首次真实工程 PARTIAL 以「ZCode 首次确认实际未满足的工程完成条件或实质缺口」为准，既往咨询结论不能替代，进度汇报、未运行的计划内验证、未得出结论与 REVIEW/产品验收 PARTIAL 不构成触发；强制 CONSULT 只豁免普通语义去重与有效缓存，不免除 journal、身份、材料与外发授权检查。②语义重复与机器请求指纹分离：指纹只决定请求身份与缓存匹配，排版/段序/字段名变化不算新证据。③REVIEW 去掉「确认重大风险即应当发起」的隐式门禁：用户明确要求必须执行，其余由 ZCode 按实际风险与审查价值判断；候选变化/修复不自动要求重审。④成本授权与对外传输授权分离，只有任务必需且不超数据边界的材料可发送。⑤修正 v113/自定义条件、`preflight` 缺省条件、journal 文件名与三态历史词的文档漂移。Provider、模型路由、Schema、脚本契约、候选绑定与历史记录不变 |
| **v11.9.0** | **Astra 现场高级技术顾问与独立评审能力统一**：对齐 ChatGPT 自定义指令 V6.0 / ZCode 全局规范 V11.0.0。①角色收敛——Copilot 是 `gpt-6.3-astra` 驱动的现场高级技术顾问与独立评审者，`gpt-6.2-sol` 不再是独立协作角色，仅作可归因故障时的内部单次兜底；SOL 只作为历史记录、`copilot-sol-*` schema、`sol_call.py` / `copilot_sol.py`、`COPILOT_SOL_*` 环境变量与 `.copilot-sol/` 目录名保留。②能力明确为 CONSULT / CHALLENGE / REVIEW：CHALLENGE 是 CONSULT 的工作方式，复用同一次调用与 `challenges` 字段，不新增调用类型、审批阶段或门禁。③触发规则前移到 Skill `description` 前 250 字符；CONSULT 与 REVIEW 独立判断、都非默认门禁，首次 PARTIAL 强制 CONSULT 一次。④TASK 四项、工作回报、产品验收七项改为按需/参考结构，历史 V5.3/V5.4 六段 TASK、九项 REPORT、七项 PRODUCT ACCEPTANCE 按原名继续可读。Provider、模型路由、Schema、脚本契约、候选绑定、裁定硬化与历史记录不变 |
| **v11.8.0** | **主认知模型切换为 GPT-6.3 Astra**：默认模型 `gpt-6.3-astra`，`gpt-6.2-sol` 退为唯一单次故障兜底；Provider 保持 `codex`、Responses API、`reasoning.effort=high`、`mode=standard`、零工具单轮不变。新记录统一写中性 `MODEL_IDENTITY`，不再把 Astra 的结果称为 SOL 结果；历史 `SOL_IDENTITY`、历史调用记录与旧 Schema 按原文可读、可复验，主模型检查按 `copilot_version` 选择当时主模型。CLI 与 `COPILOT_SOL_*` 环境变量保持兼容；按需触发策略、首次 PARTIAL 强制 CONSULT 规则不变 |
| **v11.7.0** | **按需触发机制优化**：SOL 触发从「工程任务驱动」收敛为「实质性认知价值驱动」。①CONSULT 只在用户/ChatGPT 明确要求、实质性技术不确定性、多个重大方案需要独立比较、合理排查后仍无法解决或重大风险时发起；首次进入 PARTIAL 按全局协作规则强制一次且不受普通去重拦截；普通 Bug 修复、常规 UI/布局/交互、常规重构、有明确路径的性能优化、根因明确的测试修复不得因规模、复杂度或关键词触发。②FINAL REVIEW 独立按需，不因任务完成、规模、PARTIAL、CONSULT 完成、争取 SOL PASS 或补全治理流程而发起，CONSULT 不自动升级 REVIEW。③Skill `description` 前 250 字符（ZCode 技能清单实际可见窗口）前置正负触发规则。未新增 Hook、路由或评分系统；模型路由、候选绑定、裁定硬化、Schema 与历史记录不变 |
| **v11.6.0** | **协作能力与 SOL 高推理配置**：对齐 ChatGPT 自定义指令 V5.4 / ZCode V10.8.0。①角色分工明确——PARTIAL 强制 CONSULT 由 ZCode 检测与触发，Copilot 对有效请求不另设风险门槛或人工审批、不监控 ZCode、不注册 Hook；Dot 任务治理留在仓库外，Copilot 只做 CONSULT 调度与取证。②CONSULT 与 FINAL REVIEW 两条正式路径出站请求都**显式携带** `reasoning.effort="high"`（构造层与传输前各校验一次，不允许经适配层丢失或静默降级），`mode="standard"` 不变。③推理强度证据分层 `reasoning_evidence`：`request`（请求参数已验证，绑定 `request_sha256`）与 `request+echo`（上游回显一致）；回显与 reasoning tokens 都不构成对上游实际算力的独立验证，`actual_effort_independently_verified` 恒为 `False`，回显缺失不再拒收而如实降层记录。④CONSULT 证据不足应写 `evidence_gaps`（缺失只记诊断提示 `quality_hints`，不拒收），答复篇幅与问题规模匹配。模型路由、候选绑定、裁定硬化、Schema 与历史记录不变 |
| **v11.5.1** | **三方协作接口 V5.3 / ZCode V10.5.0 同步**：TASK 六段、REPORT 九项、CONSULT_REQUEST 六段 / CONSULT_RESPONSE 九项、REVIEW_REQUEST 五段 / REVIEW_RESPONSE 九项与 V5.3 逐项对齐，Schema 与历史记录不变；明确 PRODUCT ACCEPTANCE 七项（STATUS / TASK / CANDIDATE / ACCEPTANCE_RESULTS / EVIDENCE_ASSESSMENT / REMAINING / DECISION）由 ChatGPT 负责；ZCode 统一为「唯一工程执行者与技术决策主体」并强调自主整体规划、连续执行、修复与一次性交付；最小充分与风险驱动落地（评审范围按风险、不重跑仍有效测试、`MUST_FIX`/`RECOMMENDATIONS` 严格区分、非阻塞建议不阻止 PASS、不制造无实际价值的挑战与风险）；`next_actions` 与 ChatGPT `NEXT_ACTIONS` 语义一致；Global Hook 仅保留兼容空操作入口，不新增 Hook、不恢复自动治理 |
| **v11.5.0** | **三方协作接口 V5.0 适配**：按 ChatGPT 自定义指令 V5.0 / ZCode 全局规范 V10.4.0 调整三条接口——①CONSULT 回复改用 `copilot-sol-consult/v2` 九项（`assessment` / `root_cause` / `challenges` / `options` / `recommendation` / `risks` / `evidence_gaps` / `next_actions` / `user_decision`），默认 `general` 只强制 `assessment` + `next_actions`，显式类型才追加各自最小字段，`options` 一旦给出至少两项；②FINAL REVIEW 回复改用 `copilot-sol-final-review/v2` 九项（`status` / `review_scope` / `candidate` / `findings` / `must_fix` / `recommendations` / `not_verified` / `residual_risks` / `SOL_IDENTITY`），`must_fix` 与 `recommendations` 分离，`SOL_IDENTITY` 由工具按上游回显记录；③材料与条件直接复用 ZCode 九项 REPORT 与 CONSULT_REQUEST 六段 / REVIEW_REQUEST 五段，V5.0 ACCEPTANCE 的 `C1..Cn` 按任务书解析，只有显式 `--criteria original|v113` 才逐字校验历史合同正文。v1 schema、历史记录与裁定硬化逻辑逐字保留，`verify` 按回复实际 schema 重放；SOL 调用机制、身份核验与 `fallback` 判据不变 |
| **v11.4.2** | **候选身份边界补齐**：`core.fileMode=false` 时暂存模式只能以 HEAD 同路径模式（已有路径）或 `100644`（新增文件）为基准，其他暂存模式（如 `--chmod=+x` 写入的 `100755`）在 `review`/`preflight` 失败关闭——否则同一工作区会为不同提交内容产生同一 `candidate_sha256`；子模块改为「指针 + 内部状态」核对：父 HEAD gitlink / index gitlink / 子模块 HEAD 三路必须一致，并直接在子模块仓库内检查暂存/未暂存修改、未跟踪非忽略文件、隐藏标志与嵌套 gitlink（深度上限 4），任何 `submodule.<name>.ignore=all`/`dirty`/`untracked` 隐藏的脏工作区、未初始化、缺失或不可证明的嵌套指针都拒绝，干净且内部一致的子模块与正常稀疏检出放行；隐藏标志下与 index 不一致的跟踪文件（主仓库与子模块）同样失败关闭；非删除条目取不到 stage-0 时失败关闭（`D ` 保持放行）。评审缺陷修复轮再补：`core.symlinks=false` 的 `120000` 占位只在 HEAD 同路径也是 `120000` 时放行（新增路径、类型变更失败关闭）；`EACCES`/`ENOTDIR`/`ELOOP` 等不可读路径不再当成稀疏缺失（只有 `ENOENT` 放行）；`review` 返回后重跑完整 `index_worktree_mixed`，调用窗口内的混合态报 `candidate-index-mixed-during-call`；`preflight` 与 `review` 的 `--criteria` 缺省、`--image` 口径统一。`copilot-candidate/v1` Schema、历史 `verify`、C1–C10/V113 合同不变 |
| **v11.4.1** | **候选身份可靠性加固**：`--apk` / `--file` 的相对路径改以候选基准目录解析（Git 仓库根、非 Git 给定工作区目录），不再回退进程当前目录而静默绑错同名文件；绝对路径与历史记录保持原样；非 Git 目录允许 `--apk` 单独绑定（APK 内容进入 `candidate_sha256`），`--file` 与 `--apk` 都为空仍失败关闭；暂存区内容既不是 HEAD 也不是工作区（`git status` 的 `MM` 一类）时，`review` 与 `preflight` 在发送前失败关闭，避免评审内容与提交内容之间出现未被摘要绑定的第三份内容；`ACCEPT` 明确只属于已退役的 ChatGPT 产品验收记录，SOL 解析器只接受三态与 `continue`→`partial` 别名。`copilot-candidate/v1` Schema、历史 `verify` 与 C1–C10/V113 合同不变；被忽略产物仍只在显式 `--apk` 时进入身份 |
| **v11.4.0** | **统一三态**：ZCode 工程结果、SOL 独立评审、ChatGPT 产品验收统一使用 `PASS` / `PARTIAL` / `BLOCKED`；SOL 的 `CONTINUE` 改称 `PARTIAL`、产品验收的 `ACCEPT` 改称 `PASS`；新提示词、新输出与新记录只产生三态，旧回复与旧记录在读取时归一（`verdict_original` 保留原文裁词，记录与原文不改写，历史记录仍可 `verify`）；保留三层范围隔离：SOL PASS ≠ 工程 PASS ≠ 产品验收 PASS，SOL BLOCKED 由 ZCode 核实实际阻塞与替代路径。历史合同 C1–C10 与 V113 正文逐字保留、摘要不变 |
| **v11.3.1** | **轻量化与调用可靠性**：CONSULT 默认改回**通用咨询**——不再按关键词给问题分类、不再由关键词推导比较意图、不强制备选（只有 `option_choice` 以比较为前提），工具只强制 `judgment` + `next_steps`，显式类型保留各自最小字段集；新增调用日志（`.copilot-sol/journal/`）：发送前登记请求指纹/候选/材料/模型，原文优先落盘，区分 `prepared`/`in_flight`/`completed`/`invalid`/`response_lost`/`not_sent`/`indeterminate`，未收敛的同键调用不自动重发（退出码 9，`--force --reason` 才重试并留档旧日志）；FINAL REVIEW 直接使用正常工作回报、不重跑已有测试、不做大材料包；重复规则去重。C1–C10 与 V113 合同、历史记录不变 |
| **v11.3.0** | **协作架构对齐与按需独立评审**：FINAL REVIEW 不再是普通任务强制完成条件，改为用户/ChatGPT 明确要求或重大风险时按需发起；CONSULT 与 FINAL REVIEW 解耦；三种完成状态分层（ZCode 工程完成 / SOL 独立评审 / ChatGPT 产品验收）；CONSULT 输出契约按问题类型（根因/方案选择/架构/安全/简单）动态要求，校验逻辑与提示词同步修改；保留真实调用、主模型身份核验、fallback 检测、原文保全、候选绑定、证据校验与裁定硬化。C1–C10 作为历史验收合同逐字保留（`CONTRACT-SHA256` 不变），V11.3.0 使用独立编号的版本化合同 `V113-01`–`V113-06`，新旧合同分别管理、不得混用；`--criteria original` 保留历史兼容语义 |
| **v11.2.1** | **合同纠偏**：按原始任务恢复 C2 正文（只承载 Dot 运行时解耦，去掉 v11.1 误并入的「历史文档与记录未被删除」），迁移前历史全集缺口独立登记为 H2（NOT VERIFIED，不改写 H1）；`references/conditions.md` §2 明确 C10 的执行完成与任务终态门是两件事；新增文档/代码合同漂移测试（解析 `### Cn` 逐条比对并复算 `CONTRACT-SHA256`）；`CONTRACT-SHA256` 更新为 `1c64ffac…`。分发范围仍 13 个文件 |
| **v11.2.0** | **自主推进与同步边界**：ZCode 可主动发起 CONSULT（不需要用户批准）；正常工作回报直接作为材料、PARTIAL 持续咨询修复；同一候选同一合同不重复完整 REVIEW（`review-duplicate` 提示并优先复用，不阻断发送；`--force --reason` 仅用于实质增量）；BLOCKED 即时止损；同步入口彻底移除字节码预编译，默认同步只写 13 个受管文件（C9 写入范围逐文件可核对） |
| **v11.1.0** | **合同与评审可靠性**：原始 C1–C10 成为单一来源（`ORIGINAL_CONDITIONS` + `CONTRACT-SHA256`，保留编号禁止改写，自定义条件漂移即拒）、`preflight` 离线自检（候选/小节/条件/指纹/原始件披露）、`criteria` 合同查询、一次性评审与零工具能力边界写入提示词、`--force` 必须给理由、同步工具新增「未受管文件写前后不变」硬不变量；含 H1 历史事件登记与 NOT VERIFIED 项。分发文件 12 → 13 |
| v11.0.0 | **去 Dot 化**：删除 Dot 通信桥、任务登记/状态机、PARTIAL 派生与续跑、POST_PASS_REVIEW、G1–G3、认知调度义务、发送许可/租约、跨会话交接、上下文引擎与提示召回；只保留 SOL CONSULT 与 FINAL REVIEW。新增候选身份摘要与逐字回显绑定、条件逐项对账、裁定单向硬化、主模型专用裁定、失败不产生裁定（保留原文）、`verify` 现场重采集与原文对账。分发文件 40+ → 12 |
| v10.3.0 | Dot 主导收口、浏览器单实例与捕获目录（历史） |
| v10.2.0 | Dot 会话绑定与整机发送互斥（历史） |
| v10.1.0 | Dot 连接恢复与任务索引、SKILL 减半（历史） |
| v10.0.0 | 轻量 Dot 通信层（历史） |
| v9.x | 治理引擎、认知生命周期、评审优化强制主模型（历史） |

历史沿革全文见 `references/history.md`；当前现场见 `docs/STATUS.md`，长期决策见 `docs/DECISIONS.md`。

## 许可证

[MIT](LICENSE) © 2026 tongsailong
