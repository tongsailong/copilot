---
name: copilot
description: "Copilot v9.18.1 轻量协作治理：任务承接、合同与完成条件、状态与证据登记、用户输入落地（inbox/`input`）、PARTIAL 强制续跑与调度领取、认知咨询（默认 gpt-6.2-sol，Astra 可显式选择；SOL 发生可明确归因的模型级/传输级故障时由 Astra 单次接管同一次调用，认证/额度/请求构造/质量问题不回退；high，零工具单轮）。Copilot 只做治理，不实施工程、不替代技术决策；ZCode 原生 Agent 是唯一执行与技术决策主体，子代理按需。用户批准、授权与阻断解除必须经 `input --consume` 落到原任务（`U<n>` 输入事件 → decision + 对应 block 解除），钩子只记录不推断授权；Stop 在有待处置输入时强制先处置。PARTIAL 是连续执行状态而不是终点：只要仍有原始授权内的可执行工作，就必须派生、领取并继续；阻塞按工作项成立，单项缺授权不冻结整个任务。drive 把工作项领取落盘（短租约、按父会话归属）避免并发重复，回填/阻塞自动释放，并发下不重复派发同一工作项；drive 把下一步写入状态（`next_step`），SessionStart 与 UserPromptSubmit 只读提示未闭合任务。认知材料自动附只读现场事实（git 基线/改动/证据 SHA/有限召回），区分事实、声明与推断。认知仅 advisory：按 T0–T3 认知等级与用户原始意图决定窗口——T0（显式简单类型且无信号/无高影响范围）0 调用（评审优化任务含 T0 强制真实 SOL，兜底不算）；T1 只在启动 CONSULT；T2/T3 在启动 A、调查后 B、收口前 E 自动真实执行，重大事件追加 C；默认 risk=medium 不构成信号，docs/mechanical 不掩盖真实治理意图，意图缺失或无法分类时至少 T1；认知策略分两个作用域：命令行 --cognition / 环境变量只影响当次调用（不写任务级策略、不影响后续窗口），任务级策略只由 start 与 cognition-policy 持久化（默认 auto，每条命令最多执行 1 条义务），纯记录命令不隐式付费；认知采纳只是可选审计记录、不阻止收口；强制主模型义务未兑现时收口失败关闭，off 不静默；REVIEW 仅在用户明确要求时执行。G4 已退役。"
when_to_use: >
  需要把多步骤工程任务纳入可追踪治理时：合同/完成条件需要固定、证据与审计需要绑定、
  长任务需要 PARTIAL 持续推进与上下文恢复、存在真实认知价值信号（架构取舍、多方案
  比较、重大风险）时按需做一次认知咨询、用户明确要求认知判断或独立复核（REVIEW）、
  或只读查看历史调用与台账。简单、单步、低风险任务直接由 ZCode 原生完成，不进入本 Skill。
---

# copilot：轻量协作治理（v9.18.1）

Copilot 是运行在 ZCode 内的**协作治理层**，不是决策模型，也不是执行体。它负责把任务变成可
追踪的合同、状态、证据与收口条件，并在任务没有真正完成时继续推进。
任务必须通过 `start` / `drive` 进入状态机；没有状态的自由文本"阶段报告"不构成本 Skill 的任务。

- **用户**：业务目标、优先级、关键取舍与授权。
- **ChatGPT（用户侧）**：唯一权威治理基线——需求理解、产品与业务判断、目标定义、产品层
  方案、角色分工、授权原则与最终验收；原文只在 ChatGPT 设置维护，本 Skill 不保存其副本、
  不维护版本映射或对齐表。
- **ZCode 原生 Agent（主代理）**：唯一的工程执行与技术决策主体——调查、规划、实现、调试、
  测试、验证，自主选择技术路线，不需要任何远程模型批准。**默认由主代理直接执行**，不为了
  体现协作而强制调用子代理。
- **内置子代理（按需）**：`Explore` 只做独立只读调查；`general-purpose` 只承担边界清晰、
  可独立交付且并行收益明显的工作。二者都由主代理拆分、控制范围并集成结果。
- **认知（默认认知引擎与用户要求的独立复核）**：经既有本机 CPA `127` 通道调用
  `gpt-6.2-sol`（`reasoning.effort=high`，`standard` 模式），**零工具、单轮**地阅读主代理
  一次性提交的精炼材料；`gpt-6.2-astra` 可经 `COPILOT_COGNITION_MODEL` 显式选择，也是
  默认模型发生**可明确归因**的模型级/传输级故障时**唯一**的单次兜底目标（同一材料、
  同一问题、同一推理等级，最多两次尝试）。认证、凭据冷却、账户额度、请求构造 4xx 与
  回答质量问题不回退；不重试主模型、不找第三个模型、不切 Provider、不写默认模型。
  **CONSULT** 是默认认知入口：理解目标与隐含需求、判断问题本质与关键矛盾、比较路线与
  取舍、提示风险与遗漏、给出调查方向与再咨询条件；**PLAN** 在调查之后给出方案比较、
  优先级与阶段目标；**REVIEW** 只在用户明确要求时输出结构化 findings。
  三者都是 advisory，不执行工程、不做技术决策、不读写台账、不调度子代理，也不做机械式
  逐行审查。THINK 保留为只读别名（v8.4–v8.5 旧名称），读取时归一为 CONSULT。
- **Copilot（本 Skill）**：任务承接、合同与完成条件、状态机、证据桥接、审计、PARTIAL 推进、
  收口门禁。**不做工程实施，不替代技术决策，不设置无意义的审批门。**
- ~~**G4 只读复核**~~：**已正式退役**（v8.0.0）。G4 不再作为活动质量门禁，不再要求宿主
  只读 Agent、Profile 来源检查、权限快照准入或独立取证。历史 G4 记录只读保留，用于审计与
  追溯，不参与新任务的准入、派生或收口；不得把历史 G4 BLOCKED 改写成 PASS。
- **DesignWise**：设计方法与设计质量规范；具体设计执行仍由 ZCode 完成，Copilot 不另建流程。

**原生 Reviewer 与 G4 复核均已退役。** v8 起认知是唯一远程通道：
`copilot_dispatch.py cognition-consult` / `cognition-plan` 是默认认知入口（按生命周期与任务性质建议），
`copilot_dispatch.py cognition-review` 只在用户明确要求时做一次独立复核。认知结论是
**advisory**，不构成收口门禁，也不证明宿主只读权限。
`native_agent.py review`、`review-context`、`capability`、review attempt 与
`copilot-native-review/*` 信封已删除。历史 `call_gpt.py`、`review_ledger.py`、
`reply_protocol.py` 实现存档在 `legacy/`，历史调用记录、G4 记录、REVIEW 裁决、任务台账、
证据与 SHA-256 仍可通过 `copilot_dispatch.py legacy-status` 只读查看。

## 何时使用

进入本 Skill 的信号：

1. 任务需要固定合同与完成条件，并在多轮之间保持状态（长任务、跨会话续跑）。
2. 需要证据登记、SHA-256 完整性、审计留痕与可追溯收口。
3. 任务处于 PARTIAL（还有工作要做），需要本地派生下一步而不是等待外部判断。
4. 任务有实质认知价值（架构/方案取舍、多模块、重大风险、重规划史，或原始意图本身
   涉及治理/规则/协作）时按 T1–T3 在启动、调查后与收口前自动执行认知窗口；只有
   显式简单类型且无信号、无高影响范围的 T0 保持 0 调用（`review-admission` 给出
   等级、窗口与依据）；**明确的评审优化任务例外：无论等级（含 T0）都强制一次真实
   主模型的 CONSULT，兜底降级不算**。
5. 复杂问题存在多条技术路线、跨模块调用链或疑难故障，需要一次独立认知视角。
6. 重大新证据（原方案失败、风险升级、任务重开）出现，需要一次定向再咨询。
7. 用户明确要求认知判断，或明确要求正式独立复核（REVIEW）。
8. 用户要求只读查看历史 SOL 调用、REVIEW 台账或旧任务状态。

不适用：单步查询、单文件小改、纯问答、简单命令确认——直接由 ZCode 完成，不建立任务状态；
若任务已进入状态机，这类工作对应 T0（不调用认知）。

## 核心循环

```
start（合同 + 完成条件 + 风险 + 任务类型 + 后端 + 原始意图；同 task_id 拒绝重复建任务）
  → 分级 T0–T3（用户原始意图是第一输入；文件类型/默认风险值不能单独决定不调用）
  → 评审优化任务（T0–T3 均可）：强制一次真实主模型 CONSULT，兜底降级如实标记、不核销
  → [T1/T2/T3，启动] cognition-consult A（understanding：目标理解/问题/风险/调查方向；自动执行）
  → plan（ZCode 本地计划）或 PARTIAL 自动派生工作项
  → [T2/T3，调查后] cognition-plan B（方案比较/优先级/阶段目标；自动执行）
  → drive（本地求值：PASS 收口 / BLOCKED 停下 / 打印工作单）
  → ZCode 执行（主代理或原生子代理）
  → ingest / record / criterion（回填真实结果；`--file/--text/--capture-cmd` 内联登记证据，
    一次调用完成“登记 + 引用”，不必先单独 `evidence --add`）
  → [重大事件] cognition-consult C 动态追加；主代理自主采纳/调整/否决
  → [T2/T3，最终工程验证完成后、收口前] cognition-consult E（综合判断）→ ZCode 最终验收 → 收口
  → [仅用户明确要求] cognition-review 一次（REVIEW 独立复核）
  → 用户回合（批准/授权/解除阻塞）→ input --consume（落到原任务）→ drive 继续
```

**用户回合必须落地到状态**：Stop / UserPromptSubmit 钩子把用户原文写入任务目录
`.user-inputs.jsonl`（`U<n>`，只记录、不解释、不推断授权）；主代理用
`input --consume <U> --block-id <B> --reason ...` 把其中真实授权写成 decision 并解除**对应**
阻塞，或 `--dismiss` 说明为何不构成任务事实。`drive` 在存在可处置输入时返回续跑码 10，
Stop 守卫优先要求处置输入而不是继续 drive。

`cognition-consult` / `cognition-plan` / `cognition-review` 是显式模型调用入口；**生命周期命令**
（`start` / `plan` / `record` / `rerun` / `criterion` / `unblock` / `reopen` / `closure` / `drive`）
按任务的有效策略（默认 `auto`）顺带执行**至多 1 条** recommended 调度义务（1 次请求，失败只
记录、不阻断）。**纯记录命令**（`judgment` / `evidence` / `report` / `accept` / `decide` /
`block` / `finding` / `contract`）只物化义务并给命令，**绝不隐式付费**：写日志不产生费用，
只有命令行显式 `--cognition auto` 才执行。**策略分两个作用域**：命令行 `--cognition` /
`COPILOT_COGNITION` 只决定**本次调用**（覆盖记入 `policy_overrides`，不写任务级策略与快照，
后续 A/B/C/E 仍按任务策略调度）；任务级策略由 `start --cognition`（默认 `auto`）或
`cognition-policy --policy … --reason …` 持久化，对整条任务（含 `drive`）有效。求值顺序：
命令行显式 > 环境变量 > 任务级策略 > 历史周期快照 > 命令默认。读命令与 `unittest`
进程永不自动调用。所有命令其余工作只读写任务
状态与本地证据/派发文件；其中 `evidence --capture-cmd` 会执行调用方给出的本地命令，
`handoff` 会做只读 Git 查询。每次认知调用最多两次请求（默认模型一次 + 可归因故障时
Astra 接管一次），不自动重试、不自动二审；CONSULT / PLAN 失败只记录并降级，不阻断工程推进。
失败保留原始 HTTP 状态、上游错误码与
`Retry-After`（秒数 + 原始文本）并归入十类 `error_class`；上游过载/流中断/凭据冷却期 503 会写
`model_backoff` 退避窗口（服务端 Retry-After 是最短等待、原样遵守不被本地上限缩短；到期自动失效、
成功即清、不是门禁），窗口内调度只登记 deferral、手动调用直接拒绝，确认上游恢复后可加
`--ignore-backoff`（仍只发一次）。完整命令矩阵见 `references/workflow.md`；
阶段机与驱动语义见 `references/runtime.md`。

## 模式

CONSULT / PLAN / REVIEW 都是 **认知调用**；工作项计划由 ZCode 本地决定，不经过认知。
没有审批节点，认知调用也不是决策入口。

| 模式 | 作用 | 是否阻塞任务 | 入口 |
|---|---|---|---|
| 本地分析 | 主代理自行比较方案、识别风险；需要留痕时写 `judgment` | 否 | 主代理直接分析 |
| 工作项计划 | ZCode 的技术计划登记为工作项与依赖，供驱动与派发使用 | 否 | `plan` |
| 正式复核 | 正式复核结论登记；**仅在用户明确授权时进行** | 否（不是普通开发前置门） | `authorize-review` → `formal-review` |
| 认知 CONSULT | 默认认知入口：目标理解、问题本质、路线取舍、风险、调查方向、再咨询条件 | 否 | `cognition-consult` |
| 认知 PLAN | 调查后的方案比较、优先级、阶段目标与验收关注点 | 否 | `cognition-plan` |
| 认知 REVIEW | 用户明确要求的一次独立审查；意见进入 Finding 台账供主代理核实 | 否 | `cognition-review` |

- **计划由 ZCode 决定**：计划内容、拆分粒度、依赖与执行顺序都是 ZCode 的技术决策；Copilot
  只负责记录与校验（例如拒绝依赖环），不批准也不否决，也不交给认知生成工程步骤。
- **认知结论只提供参考输入**：CONSULT / PLAN / REVIEW 都不接管工程执行、技术选型、收口判断或
  写操作；材料由主代理一次性整理，结论由主代理核实后决定采纳、调整或否决，并用
  `cognition-accept --call-id ... --status accepted|modified|rejected` 登记事实（v9.1 起可附
  `--decision` / `--rationale` / `--delta` / `--evidence-ref E1,E3` / `--source-ref`）。
  不恢复 DECIDE，不设硬性调用次数上限，也不因等待认知停止已有工作。
- **正式 REVIEW 不是门禁**：普通开发不需要正式 REVIEW，也不需要等待任何模型裁决。用户明确
  要求后，授权在同一任务合同内持续有效；范围或风险实质变化时重新确认。没有用户授权时不得
  伪造正式 REVIEW，也不得用自检冒充。
- **正式 REVIEW 一次登记、后续修订**：结论只登记一次；证据编号/引用/文字口径的非实质
  修订用 `formal-review --amend <review_id> --reason ...` 追加 amendment，不生成新的 PASS。
  amendment 要求目标摘要未变；证据实质变化时拒绝 amendment，必须用
  `--supersedes <review_id>` 登记新结论并说明旧结论为何失效。原始记录、授权快照与结论不被
  覆盖。
- **认知与正式 REVIEW 不同**：认知是建议性独立审查（advisory），不构成门禁；formal review
  是用户明确要求时的治理记录。二者都不证明宿主权限，也不互相替代。G4 已退役，不再有
  原生只读复核门禁。

## Agent 调度（v6.9.0）

**主代理直接执行是默认策略。** 子代理只解决“独立上下文、真实并行、独立交付物”三类问题，
不用来体现协作，也不设调用比例、默认 Token 预算或强制审批。

### 先判断要不要派发

依次回答五个问题；任一答案不支持调用，就由主代理直接完成：

1. 是否需要独立上下文？（跨模块调用链、改动前风险调查、需要不受主代理当前假设影响）
2. 是否能够真正并行？（子代理工作与主代理当前工作可同时进行）
3. 是否有明确、独立的交付物？（不是“帮我看看”，而是可验收的结果/补丁/报告）
4. 是否能减少主代理总工作时间？（并行收益 > 上下文准备 + 集成成本）
5. 是否值得多一次模型调用与结果核对？

通常 **0–2 个**子代理是合理起点；只有存在真实独立工作才增加并行数量。可用
`copilot_dispatch.py agent-policy --json` 记录判断依据（只读建议，不是门禁）。判定顺序是
先否决、后选择：子代理不可用或写入范围冲突 → 主代理；只读调查 → `Explore`（**不交给全工具
代理**）；独立交付物需并发且有收益 → `general-purpose`；其余 → 主代理。以下任务
**默认不派发**：简单修改、单模块开发、连续调试、局部测试与修复、构建与最终集成、方案已
明确实施、以及不值得建立独立上下文的任务。

### Explore（只读调查）

适用：跨模块代码调查、复杂调用链追踪、多个独立方向的只读研究、改动前风险调查、需要独立
上下文的代码检查。

派发时必须提供：

- 调查目标与需要回答的问题；
- 文件范围或起始路径；
- **必要的项目背景与规则**——内置 `Explore` 的 `injectAgentsMd=false`，**不会自动注入
  AGENTS.md**，主代理必须把相关约束写进 prompt；
- **历史决策/约束**——用 `knowledge_handoff.py build --target subagent` 生成交接块并放入
  prompt；路径不能替代正文，子 Agent 不会自动读 Memory/Vault；
- 预期证据：真实文件路径、行号、命令输出或代码片段。

`Explore` 只调查、不修改工程文件；它的宿主工具集包含 `Bash`（可写/可执行），所以**不是
只读沙箱**；需要证明只读权限的结论不能依靠它。

### general-purpose（独立交付）

仅在同时满足以下条件时使用：工作范围明确、文件边界明确、完成条件明确、与主代理正在修改
的文件没有不可控冲突、并行收益明显高于上下文与集成成本。`general-purpose` 拥有完整工具
（`tools=["*"]`）并继承 MCP，**不能当作只读复核者**。主代理负责拆分工作、控制授权范围、
检查文件冲突、集成成果与最终测试验收；内置子代理不能再创建自己的子代理。

### 子代理失败与降级

- **主代理继续**：子代理不可用（`UNKNOWN_AGENT_TYPE`、Profile 未加载、权限不足、超时）时，
  主代理继续完成可独立完成的工作；普通任务不得因 Agent Profile 加载失败而 BLOCKED。
- **不机械重派**：同一失败派发不原样重复；先分析错误码（类型不存在、权限不满足、范围冲突），
  改用主代理、`Explore` 或调整任务边界。同一缺口已有 `pending`/`running` 工作项时不再创建
  相同子代理任务。
- **PARTIAL 继续**：子代理返回 PARTIAL 只表示该工作项未完成；主代理分析剩余工作并继续，
  必要时派生 `AUTO-REPLAN`，不得把局部失败当作任务终点。
- **结果绑定**：子代理结果必须带来源（`agentId`/`childSessionId`/`profileSnapshot`）、
  任务范围和原始证据；执行信封由 `native_agent.py` 从宿主记录生成，不接受自报身份。

## PARTIAL 强制续跑（硬约束）

PARTIAL 表示**仍有未完成但可继续的工作**，是连续执行状态，不是任务终点，也不是停止理由。
PASS 才表示目标达成、证据充分、可以结束；BLOCKED 只在剩余工作**真的**缺少授权、用户决策、
必要资源或受外部限制时成立。

### 续跑判定

每次求值都会给出 `continuation`（`phase` / `required` / `action` / `executable` /
`derivable` / `unattributed_criteria` / `blocked_items` / `dependency_blocked` /
`next_command` / `reason`）：

| phase / 局面 | action | required | 含义 |
|---|---|---|---|
| 有任何可领取工作项 | `execute` | true | 输出工作单继续执行 |
| 无工作项但可派生 | `derive` | true | 先派生再执行，不得结束回合 |
| PASS（门禁已过） | `close` | true | 收口是下一步，不是等待用户 |
| CLOSED | `none` | false | 已收口 |
| 所有剩余工作真实阻塞 | `wait` | false | 退出码 11，等待外部条件 |

必须在下述事件后重新判定并继续：工作项完成/失败、发现新问题、测试失败、进入 PARTIAL、
产出阶段报告、上下文恢复、某项被标记 BLOCKED、子代理返回阶段结果。

- **报告是进度记录，不是终点**：`report` / `record` / `rerun` / `criterion` / `block` /
  `unblock` 结束时都会输出续跑判定；仍有可执行工作时返回 `EXIT_CONTINUE=10`，不得据此
  结束回合。`drive` 只在 `continuation.required=false` 时才以等待（11）退出。
- **工作项派生**：未闭合条件 → `AUTO-C<n>`；停摆/失败工作项 → `AUTO-R-<id>`；未闭合
  finding → `AUTO-FIX-<F>`；已修复未验证 → `AUTO-VERIFY-<F>`；无缺口时 → `AUTO-NEXT`。
  G4 退役后不再派生 `AUTO-G4*`。同一缺口已有 `pending`/`running` 工作项时不再派生第二条。
- **无进展保护**：同一缺口重复尝试仍不闭合时派生 `AUTO-REPLAN`，要求分析根因并选择**实质
  不同的替代路线**；替代路线仍在执行时不再派生同路径的下一次尝试，替代路线已结束而缺口
  仍未闭合时派生新的 `AUTO-REPLAN`（说明上一路线为何未闭合），不留给通用 `AUTO-NEXT`
  静默续跑。`progress_digest` 没有变化时应调整方案而不是机械重复。
- **授权按动作判断**：缺 commit 授权只阻塞 commit，缺 push 授权只阻塞 push，缺部署/生产
  数据/付费授权只阻塞对应动作；代码调查、已授权修改、测试与修复继续。不得把单项授权缺口
  扩大成整任务 BLOCKED。用户补充授权后用 `unblock` 精确解除对应阻塞并立即恢复该项；
  用户原话已在 inbox 时用 `unblock --from-input U<n>`，授权引用直接取自该事件。
- **用户回合不是终点**：用户说“批准/同意/继续/按方案 A 执行”后，必须经 `input --consume`
  写入 decision 并解除对应阻塞，再 `drive` 继续；只口头复述或只写 report 不算承接。
  一条输入只解除它真正覆盖的阻塞，其余阻塞、工作项与合同范围不变；无法判断是否覆盖时
  先列候选阻塞，不猜授权。
- **禁止**因下列原因停止或宣布 BLOCKED：人为轮次上限、Token 预算、内部费用阈值、等待
  远程模型、重复评审、内部状态流转、子 Agent 返回 PARTIAL、首次方案失败、普通测试失败、
  可自行补齐的证据不足。
- 只有确实缺少授权、用户决策、必要资源或存在真实外部限制（服务商限流/配额、网络、安全
  边界）时才用 `block`，并写明原因、所需条件与责任方；一项阻塞不影响其它可执行工作。

### 机械衔接层（Stop 守卫 / 恢复注入 / 自动召回）

`EXIT_CONTINUE=10` 只是退出码，模型仍可能写完报告就结束回合。`scripts/copilot_stop_guard.py`
把本地续跑判定接到宿主钩子上：只读状态、不调用模型、不改任务状态，异常一律 exit 0（Stop 为
fail-closed exit 2），**零模型调用、不派生第二个执行体系**。

- **任务位置是硬条件**：只有 `<workspace>/.copilot-tasks/<task>/state.json` 会被钩子扫描；
  放在别处时 CLI 仍可手工推进，但没有自动续跑与恢复。
- **Stop**：仍有 `continuation.required=true` 且绑定本会话的任务时以 exit 2 让宿主续跑；
  CLOSED、真实 BLOCKED、剩余工作全部项级阻塞时放行。归属按会话绑定（`session.json`），
  不按“多久没更新”过期；旧任务需在本会话跑一次会写状态的命令才会绑定。若绑定任务存在
  未处置且可处置的用户输入（`U<n>`），Stop 先把输入列出来并要求 `input --consume|--dismiss`，
  处置完成后才恢复常规续跑提示——不靠模型“记得”处理用户批准。
- **SessionStart**（`startup|resume|compact`）：`resume`/`compact` 且绑定本会话时注入只读
  快照（阶段、未闭合条件、续接命令）与本会话已召回结论；`startup` 只给未闭合任务的只读
  指针，不注入正文、不自动绑定、不强制续跑。全部只读，异常静默 exit 0。
- **UserPromptSubmit**：工程任务首轮做确定性双源召回（项目 Memory ≤3 条 + Vault ≤2 条、
  总长 ≤1,400 字符，带 `path:line` 与核验时间）；闲聊/短指令/斜杠命令不触发，同会话按主题
  哈希去重，失败或零命中只记事件。
- **收口后 Capture**：本会话任务进入 CLOSED/真实 BLOCKED 时要求一次 Capture 评估
  （`capture-ack --status done|skipped|failed --reason ...`），只要求判断与落盘，不改状态。
- **单回合上限**：宿主硬编码每回合最多 3 次 Stop 续跑（`xmc=3`，无配置、不可读取剩余次数）。
  一次拦截 = 一个最小可验证工作单元；结束前必须落盘并把未完成项留作 `pending`/`blocked`；
  禁止为规避上限改状态。跨回合用同一 `--state` 续接（见 `references/runtime.md` §7）。
  用户明确要求且场景适合时可用宿主原生 `/goal`（headless `--target`）跨回合承载同一目标，
  但只能由用户发起，验收仍以 Copilot 状态与 G1–G3 为准。
- **Goal 模式（可选，仅用户发起）**：它**不是默认机制**——普通任务继续用 `drive` + Stop
  守卫；只在多阶段、预计远超 3 次续跑、目标清晰可验证且权限客户端已确认可用时由用户启用。
  **只能由用户发起**，Copilot 与主代理不得自行 `/goal` / `--target`，也不得把既有任务改造成
  goal 目标。**Goal 与 Plan 互斥**，不为启用 goal 强制切换会话模式。
  **objective 对齐合同目标**：不得扩大、缩小或改写完成条件，目标变化走 `contract --amend`。**验收仍以 Copilot
  为准**：goal 自报完成、校验器结论或 target 状态都不能当作工程 PASS，也不能据此收口。
  缺少权限客户端时如实报告并停下，**不得用 `--mode yolo` 绕过审批**；不调用未公开的内部
  预算/目标接口。异常先 `/goal pause`；不引入**常驻**后台服务、不递归启动 ZCode、不改宿主。
- **紧急退出**：`COPILOT_STOP_GUARD=0`、`.copilot-tasks/.stop-guard-off`、任务目录
  `.stop-guard-off`、`stop_guard=false`，或 `disable --state <state> --reason "<原因>"`
  （用户明确要求停止时由主代理执行，`enable` 恢复）。

安装（`install --workspace <repo> --apply` 或 `install --user --apply`）同时写入 Stop /
SessionStart / UserPromptSubmit 三个钩子，卸载一次性移除；用户级 `--user` 改写
`~/.zcode/cli/config.json` 前自动备份且只动这三条命令。细节见 `references/runtime.md` §4/§7。

### 条件归属（block 的第二个作用）

阻塞一个工作项时，`--criterion` 声明它承载哪些完成条件；派生工作项 `AUTO-C<n>` 天然承载
`C<n>`，计划期也可以在工作项上写 `target_criteria: ["C1"]`，`block` 会自动归属。若被阻塞项
既无显式 `--criterion` 也无自动归属，未闭合条件会一直悬空并每轮派生一条执行不了的
`AUTO-C<n>`，任务永远到不了真实 BLOCKED：此时求值会把条件列进 `unattributed_criteria`，
`continuation.reason` 与 `block` 输出都会给出补齐归属的具体命令。

## 状态机

| 阶段 | 含义 | 驱动行为 |
|---|---|---|
| RUNNING | 存在可领取工作项 | 输出工作单，退出码 10 |
| PARTIAL | 条件未闭合 / 停摆 / 门禁缺口，但仍有可执行或可派生工作 | 本地派生后继续 |
| PASS | 完成条件与 G1–G3 全部通过 | 收口为 CLOSED |
| BLOCKED | 所有剩余工作真实阻塞（任务级显式阻塞，或项级阻塞覆盖全部剩余工作） | 退出码 11，等待外部条件 |
| CLOSED | 已收口 | 退出码 0；继续需用户授权 `reopen` |

**阻塞作用范围**：`block --work-item A2 [--criterion C2]` 只冻结 A2（及其下游依赖），其余
工作项照常可领取；`block --scope task` 才冻结整个任务，仅在目标/资源整体不可推进时使用。
任务只有在"全部剩余工作项直接阻塞或因依赖无法开始，且没有被卡住的未闭合条件"时才进入
BLOCKED；还有可推进的条件时先派生 `AUTO-C<n>`。

v6 状态内不再有 `pending_call`、`quota`、`round_seq`、`budget`、`pass_pending` 等远程判定
字段。旧 v1/v2 状态不会被 v6 驱动，只能用 `legacy-status` 只读查看。

### BLOCKED 下的受控写入

BLOCKED 表示**不能正常收口或继续受阻动作**，不表示无法记录真实进展。允许在阻塞期间登记：

- 已完成的执行结果（`record`）、修复后重验（`rerun`）；
- 已存在的真实证据（`evidence --add`）、完成条件核销（`criterion`）；
- 报告、判断、额外阻塞（`report` / `judgment` / `block`）；
- 用户已明确授权的正式 REVIEW 结论及后续 amendment（`authorize-review` / `formal-review`）。

这些登记**不会解除阻塞**，也不改变合同、授权或验收条件；`closure --close` 仍拒绝未解除的
阻塞，G1–G3 仍按原规则重算。可能扩大范围或具破坏性的操作继续拒绝：`plan`、
`evidence --drop`。用户在阻塞期间的明确决议用 `decide` 或 `input --consume` 登记
（`add_decision(allow_blocked=True)`），它们只记录事实、不自动解除任何阻塞；解除仍须
`unblock`（可带 `--from-input`）逐条说明条件已满足。允许多个真实阻塞并存；存在多条未解除
阻塞时，`unblock` 必须用 `--block-id` 逐条解除，不能用一条理由把不同阻塞一起清除；被项级
阻塞冻结的工作项在解除后自动回到 `pending`，立即重新进入可执行
（`continuation.action=execute`）。合同修订走单独的
`contract --amend`：BLOCKED 下允许，但会更新合同指纹并使旧正式 REVIEW 授权失效，
不属于上述普通写入白名单。

## 证据与审计

- **先登记，后引用**：`evidence --add` 登记文件/内联文本/命令采集，记录 SHA-256、大小、
  路径与任务归属；`record` / `criterion` 只能引用本任务已登记且未归档的证据。核销条件时
  更省的做法是内联登记：`criterion --id C1 --status met --text/--file/--capture-cmd …`
  一次完成登记与引用（`record` 同样支持），默认优先这种写法。
- **Recall 证据**：`Recall: hit` 把同轮实际 Read 的卡路径登记为文件证据；`zero-hit` 把
  有界检索命令/输出登记为 `--capture-cmd`；`skipped` 在 report/note 写明原因。回执文字
  本身不是召回证据。
- **文件型证据会重读校验**：G2 收口前重新计算文件摘要；文件被改动（`evidence_tampered`）、
  丢失（`evidence_file_missing`）或摘要不符都会失败关闭。历史证据不得被静默替换。
- **命令采集走 `bridge_evidence.py`**：`evidence --capture-cmd` 复用既有脱敏、截断标记与
  清单机制，输出保存到任务状态目录的 `evidence/` 下再登记。
- **审计只增不改**：工作项、条件、判断、报告、决策、阻塞、复核都写入 `history`；收口后任何
  修改都会失败，需用户授权 `reopen --authorized-by user`（保留 `reopen_history` 与旧
  closure 快照）。
- **历史只读**：旧审计 JSONL、旧 REVIEW 台账、旧任务状态通过 `legacy-status` 展示，不重放、
  不续跑、不改写。
- **证据卫生提醒**：`closure-check` 对重复登记同一文件、内容完全相同、临时目录证据、
  `evidence/` 下未登记文件，以及“执行信封引用的证据摘要已被更新或归档”给出**非阻断**提醒；
  不改变门禁，由 ZCode 判断补 note、归档、重新回填执行结果或保留。
- **收口交付清单（只读）**：`handoff --state ... [--json]` 汇总任务阶段、证据统计与工作区
  未提交/未跟踪文件的分类（治理记录、任务证据、验收产物、未分类）。它只读 git 状态，
  **不提交、不删除、不改写 `.gitignore`**；已提交内容与忽略项不在清单里，也不会被自动处理。
- **执行信封审计事件**：执行信封回填写入 `native_result_ingested` 历史事件；被拒执行信封
  追加到任务目录 `review-attempts.jsonl`（只记错误码与绑定值，不记正文），供复盘统计
  “无效信封”而不必依赖终端输出。
- **认知调用记录（单一权威流）**：`cognition-consult`、`cognition-plan` 与 `cognition-review` 的成功与失败
  记录统一写入状态 `cognition_calls`（字段含 `call_id` / `mode` / `stage` / `question` /
  `prompt_version` / `evidence_digest` / `materials_sha256` / `progress_digest` /
  `complexity_signals` / usage / 延迟 / `acceptance`）；原始输出存入
  `cognition-consult/<call_id>.raw.txt`、`cognition-plans/<call_id>.raw.txt` 或
  `cognition-reviews/<call_id>.raw.txt`；审计统一写 `cognition-audit.jsonl`（三模式共用，只记脱敏元数据：
  材料/请求/回复摘要、模型、推理强度回显、请求/追踪 ID、usage、耗时、错误码），不记正文与
  凭据。状态 `calls` 计数是台账记录，不等价 HTTP 请求数；`request_attempted` 表示进入 transport，
  `response_received` 表示收到 HTTP 响应，异常时 `send_observed=unknown`，不推断字节已出站；
  历史缺失字段明确单列。三模式共用同一把 `.cognition.lock`。采纳结论由 `cognition-accept` 回填，属于主代理的事实判断，
  不是用户授权，也不改变门禁；记录含 `decision`/`rationale`/`delta`/`evidence_resolution` /
  `advice_ref`，可选 `work_item_refs` 与解析状态仅供交叉追踪，不表示因果或完成证明，不作为门禁；
  缺项只给非阻断提示。
  历史任务状态里的 `sol_reviews` / `sol_advisories` 继续
  **只读兼容**：`--list`、`review-metrics`、`review-admission` 与单轮复用都会合并读取，
  历史 CONSULT / PLAN / THINK 记录按 CONSULT 计入覆盖，不迁移、不改写、不重复计数。
- **认知与门禁共用上下文**：提示词自动注入任务目标、完整合同正文、完成条件、工作项状态与
  证据登记摘要（ID/摘要/大小/支持的条件/归档标记），主代理只需提供本次增量的材料与问题。
  单轮复用键包含提示词版本、模型与推理强度、目标、合同正文与边界、条件描述、证据集合摘要
  与材料；合同、证据或提示词版本变化即失效，不会复用过期判断。

## 三道门与收口

收口 `closure --close` 必须 G1–G3 全部通过，否则失败关闭（G4 已退役，不再参与收口）：

- **G1 工作项终态**：所有工作项为 `done` 或 `dropped`；`dropped` 必须写明放弃原因。
- **G2 合同、条件与台账**：合同指纹与当前目标/正文/条件一致；完成条件已确认且无漂移；每条
  `met` 都有本任务已登记证据，且文件摘要重新核对一致；Finding 台账中 `open` / `regressed` /
  已修复未验证（`fixed`）的 `blocking` 在任何风险等级都阻断收口，`major` 只在 `risk=high`
  时阻断（普通任务按提醒列出），minor/info 不阻断。
- **G3 无停摆**：没有 `running` / `failed` / `blocked` 遗留，也没有依赖不可满足的待办。

三道门是**基础事实检查**，对低/中/高风险任务同样适用，但不等于要求普通任务额外执行高风险
流程：不强制派发复核、不要求认知采纳、不要求 `test_policy`（合同未声明时）、不要求 PWW
质量报告。G1–G3 通过也不等于最终验证完成——合同要求测试时，缺失执行证据由
`closure_readiness` / `closure --close` 单独阻断（见 `references/runtime.md` §6）。评审优化
任务另有一条独立准入：`require_primary_model` 义务未由真实主模型答复时收口失败关闭（见
「强制义务与收口时序」）。

历史 G4 记录（`native_reviews` / `review_attempts` / `g4_attestations`）只读保留：不产生
新门禁、不影响 PASS，也不得因为存在历史 BLOCKED 记录而阻止新任务收口。认知复核是建议，
即使未执行或失败也不阻断普通任务收口。

## PWW 质量结论与用户接受

verify 的结构化质量报告（`copilot-verify-result/v1`）走报告接入路径时自动治理：

- `report --verify-report <报告文件> [--workspace <repo>]` 解析并校验机器可读结论；PWW 自动创建
  用户接受完成条件，绑定报告内容摘要、`W1..Wn` / `R1..Rn`、目标快照、代码快照（如声明）与
  当前合同/条件。重复接入同一报告是幂等，不重复登记条件；FAIL/PARTIAL/BLOCKED 不创建接受
  条件，其未解决项仍沿替代链保留。
- **报告替代**：存在生效报告时，新报告必须用 `supersedes_report_id` 指向它，并显式处理旧报告
  全部未解决 W/R：继承到新报告（新 PWW 的 W/R）或用 `resolved_warning_ids` /
  `resolved_residual_risk_ids` 声明解决。解决声明仅在 `subject` 与警告来源报告完全一致时
  生效；PASS 不能继承未解决警告；PASS/PWW 未覆盖旧 W/R 时整次替代被拒绝，
  FAIL/PARTIAL/BLOCKED 则自动继承旧未解决项。旧接受记录保留但不会
  继承，新 PWW 重新进入 pending；旧报告已由用户接受的 W/R 视为已解决，不要求新报告继承。
- **代码范围**：声明了 `commit` / `files` / `diff_sha256` / `code_scope_sha256` 的报告必须在
  verify 时先运行 `code_scope_capture.py --workspace <repo> --state <state> --exclude <报告文件>`，把 `commit`、`code_scope_sha256` 与 `files_paths`
  （字符串路径数组，重命名含新旧路径）写入 `subject.files`；`dirty` 可选，给出时必须一致。
  `diff_sha256` 若给出必须与 `code_scope_sha256` 相同；报告文件放任务目录或工作区外。
  `subject.code_scope_sha256` 是报告生成时声明的摘要并进入 `report_sha256`；接入时用
  `--workspace` 重算，代码在生成后/接入前变化即拒绝。Copilot 保存的是接入时重算快照，
  只证明接入/收口时一致，不证明报告生成时刻。
- **工作区身份**：任务工作区优先由 `start --workspace` 绑定，否则由 native execution
  binding、合同来源、任务证据所属仓库、任务目录唯一派生；`report --workspace` 必须与
  任务绑定一致，无法确认或指向其他仓库时 `quality_code_scope_workspace_unbound` /
  `_mismatch` 失败关闭。G2 收口前重算快照，HEAD、tracked/untracked/新增/删除/重命名或
  声明范围不一致即拒绝；质量报告快照不排除已登记证据。纯文档
  报告不要求代码快照或工作区；提供 `--workspace` 时必须声明代码字段。
- **G2 强制**：未接受、只接受部分警告、接受绑定失效（目标/合同/条件/警告/代码变化）、
  报告替代关系不合法或最新质量结论不是 PASS/PWW 时，`closure --close` 一律拒绝。接受检查
  与条件列表相互独立，合同修订删除条件也不能绕过。
- **只有用户能接受**：`accept --by user --accept <W/R id> --quote <用户原话>`；执行方、子代理、
  verify 与 Copilot 不得代替用户接受，`criterion` 命令也不能直接核销接受条件。只接受部分
  警告时保持 pending。Copilot 记录的是 user-declared 接受；CLI 无法从进程层证明来源，
  伪造属于授权越界（见 `docs/DECISIONS.md` 第 49 条）。
- **重开与失效**：任务重开后旧 PWW 接受立即失效，必须重新验收并再次取得用户接受；
  目标/合同/条件/警告/代码变化、报告被替代或接受记录与证据/条件不一致时同样拒绝收口。
- **原始结论保留**：接受 PWW 后收口记录为 `closure.verdict=pass_with_warnings` 与
  `closure.quality`；原始 `PASS_WITH_WARNINGS` 不改写为 PASS。`quality --state ...` 查询
  当前报告、替代关系、未解决项与接受状态；下游不得只看 `closure.verdict`。
- **边界**：必需测试/证据缺失、完成条件未核销、blocking/major、存在未验证项或交付无法验证时
  拒绝 PWW；FAIL/PARTIAL/BLOCKED 报告不会被接受机制提升。高风险任务建议在最终验收前完成
  接受登记（接受会改变条件状态与最终证据摘要）。


**`--risk high` 不再绑定 `--backend native`**：G4 退役后高风险任务可用任一后端启动，
收口只需 G1–G3；原生后端是可选执行路径，不是高风险前提。

## 原生执行与认知复核

原生信封链路只承担**执行**：`execution_backend=native` 时才生成原生派发：

- `drive` 生成 `copilot-native-dispatch/v2`（绑定 task / contract / plan / iteration），工作项
  带稳定 `dispatch_id` 与 `idempotency_key`。
- 执行方用 `native_agent.py execution` 生成 `copilot-native-result/v2`，绑定计划与执行方身份。
- 执行信封由 `native_agent.py execution` 从宿主 metadata/rollout/DB 生成，绑定计划、
  执行方身份与证据 SHA-256；`copilot_auto.py ingest` 校验后回填。
- **认知与独立复核都走认知**：`copilot_dispatch.py cognition-consult` / `cognition-plan`（默认认知）与
  `cognition-review`（REVIEW，用户明确要求）都是零工具、单轮、advisory；不再有 review attempt、
  宿主只读能力探测或 `copilot-native-review/*` 信封。CONSULT 提交目标、现场事实、已尝试方案
  与本次问题；PLAN 提交调查形成的候选方案与约束；REVIEW 提交完整 diff、关键源码、数据与
  权限逻辑、测试结果、已知问题与高风险区域，一次提交。
- **历史兼容**：v7 及更早的状态里可能保留 `native_reviews` / `review_attempts` /
  `g4_attestations`。它们只读保留用于审计，不再被任何门禁、派生或 ingest 逻辑消费；
  不得手工改写历史记录，也不得把历史 G4 BLOCKED 当成当前任务状态。
- **高风险任务必须显式声明 `test_policy`**：`start`/`contract --amend` 与
  `bind-execution` 都会拒绝没有 captured 策略的高风险任务；合同策略进入合同指纹，
  `required=false` 才允许测试层 N/A，调用方只能加严，不能删除或放宽合同要求。

## 认知策略（v9.12：T0–T3 分级）

**认知是默认认知引擎，但不是按阶段机械运行的流程。** ZCode 主代理是唯一工程执行与技术决策
主体：认知给出目标理解、问题判断、路线比较、取舍、风险与优先级，主代理自主采纳、调整或
否决，并按现场事实实施与验证。认知不调查、不读仓库、不跑测试、不写代码、不维护台账。

### 认知等级 T0–T3 与原始意图

`start --intent`（或 `--intent-file`）登记**用户原始任务意图**；它是分级的**第一输入**，
合同摘要与目标只作补充。已有任务可用 `intent --text/--file` 补录，默认不可覆盖，确需
更正必须显式 `--replace`（旧值指纹进历史）。意图缺失、合同无法可靠分类时**至少 T1**，
不能因为“没写类型”或“默认 `risk=medium`”直接归入 T0。

| 等级 | 判定（确定性） | 窗口 |
|---|---|---|
| T0 | 显式简单类型（trivial/mechanical/docs/format）＋ 无认知价值信号 ＋ 无高影响范围 | 无（0 调用） |
| T1 | 非显式机械任务，且没有中/高价值信号；含原始意图缺失、性质无法可靠分类 | A |
| T2 | 有多方案/复杂度/重要技术决策信号（含 `risk=high`、声明触发、多模块、依赖、重规划、重开） | A、B、E |
| T3 | 高影响范围（用户原始意图/目标/合同命中治理/规则/架构/协作/门禁类文字）、治理/架构/数据/产品方向任务类型，或声明的触发因素属于高影响类别 | A、B、E |

- 类型、文件后缀、工作项数量、默认风险值与单个关键词都**不能单独决定不调用**；
  `docs` / `mechanical` 任务只要用户原始意图或合同涉及规则/架构/协作，就按 T3 处理。
- 等级不是门禁：用户明确要求 CONSULT/PLAN/REVIEW 时按用户要求执行；等级只决定默认
  生命周期窗口，避免“全部任务都升级成 T2/T3”的另一种噪声。
- 等级与依据通过 `start`、`review-admission`、`cognition-schedule`、`cognition-stats`
  输出；义务保存打开时的等级快照，后续等级变化不回写旧义务。

### 评审优化任务：强制一次真实主模型认知（v9.17）

**用户明确要求“评审优化”时，认知要求与普通任务不同：他要的正是独立评审并据此优化。**
这类任务无论认知等级（T0–T3）都至少要有一次由**请求的主模型**真实答复的 CONSULT；
在默认部署下主模型就是 `gpt-6.2-sol`。它仍是 advisory：不进入 Finding 台账、不改变
G1–G3、不形成正式裁决，也不替代正式 REVIEW。

- **识别（确定性、可复核、只读用户原始意图）**：只看 `start --intent` / `intent
  --text|--file` 登记的原话，**不读 `--goal`、合同、文档正文或模型自述**。判定分三步：
  ① 机制名（`评审优化`、`审查优化`、`优化评审`、`评审改进`、`认知能力升级`、`治理能力升级`、
  `review-opt`、`review optimization` 等）先从中性化，避免“实现/修复/介绍/讨论/更新该机制”
  被当成请求；② 原话含执行性短语（`评审并优化`、`评审后优化`、`审查并优化`、
  `review and optimize` 等）直接命中；③ 否则要求“评审动作 + 评审对象或请求语气”同时出现
  （`评审|审查|审阅|审核|检视|检查|review` 后 32 字符内出现代码/实现/方案/架构/机制/边界等
  对象，或带 `请/帮我/一次/轻量/全面` 等请求语气），且动作词前 2 字（英文 14 字符）内不是
  `实现/修复/开发/设计/介绍/讨论/更新/如何/怎么` 这类元动词、动作词后不是
  `流程/机制/规则/策略/能力/文档` 这类名词复合词。不使用关键词计数阈值。
  `source` 取 `explicit-on`/`explicit-off`/`intent-executional`/`intent-request`/`none`；
  显式 `--review-opt` 强制、`--no-review-opt` 关闭识别；检测结果显示在 `start`、
  `review-admission`、`cognition-schedule`、`cognition-stats` 的 `review_optimization`。
- **自然语言入口（v9.17）**：强制义务只在 Copilot 任务内由调度器落地，主代理若只做一次
  临时自查就不会有义务可核销。因此 UserPromptSubmit 钩子对当轮用户原话做同一套确定性
  识别（复用 `review_policy.review_optimization`，因此与 `start`/`plan` 同一口径），命中
  即注入 `<copilot-review-opt>` 入口提示（建任务命令、真实主模型认知、只作 advisory、
  治理元数据不碰工程文件），并写一份待核销标记
  `.copilot-tasks/.review-opt-pending/<session>.json`。**控制流真的接通**：Stop 在该标记
  仍在、且本会话没有已核销 `require_primary_model` 义务时退出 2 机械提醒**至多 3 次**
  （每次未核销都阻断；用尽后放行但保留标记，已核销即清除），不靠提示词自觉。提醒文本不含
  “可直接结束回合”的等价出口，并写明确定性识别口径是权威、该次调用属机制自身任务成本、
  只写 Git 忽略的治理元数据。**用户控制权优先**：原话是明确的取消/停止（去掉取消词后
  残余 ≤4 字符）时立即清除标记并放行，未核销义务按既有状态留档，不用重复阻断迫使授权。
  钩子不建任务、不写任务状态、不调用模型，异常一律放行当轮；识别口径不因钩子而改变。
- **强制口径**：符合条件的任务强制打开 A 窗口（T0 原本 0 调用也打开），义务带
  `require_primary_model=true`；只有 `requested_model == actual_model`、`fallback_used`
  为假且已完成的调用才算满足。**Astra 兜底成功也如实记为降级**（`degraded`、
  `primary_model_confirmed=false`、`review_optimization_degraded`），义务结算为
  `failed`（`source=degraded-fallback`），不冒充真实 SOL 评审；失败同样不核销。
- **中途识别与升级**：任务开始后才登记原始意图时，下一次调度评估按同一规则打开义务；
  既有的普通义务（已打开、已关闭、已满足但仍缺主模型身份证明）由 `_refresh`/`sync` 就地
  升级为 `require_primary_model=true`（记 `upgraded_at`/`upgrade_reason`），普通刷新永不
  降级、重复刷新幂等、同一窗口不建第二个义务；已关闭窗口若既有答复不能证明主模型身份，
  按事实重新打开（`reopen_history`/`reopen_count` 留档、`cycle` 递增）；`failed`/`closed`
  义务不得被核销成 `satisfied`。主代理应在下一次重大决定前补这次真实认知，而不是等到收口。
- **同任务复用**：同一认知对象、同一真实主模型答复可以复用（`reuse_primary_ok`）；
  兜底降级结论不可复用、不跨任务共享。默认模型之外显式选择 Astra 时，主模型即 Astra，
  不存在反向兜底，其自身答复同样满足。
- **自动派发不被 `advise` 静默降级（v9.17.1）**：`--cognition advise`（任务级或命令级）
  只约束普通义务——普通义务仍只打印命令、不自动付费。`require_primary_model` 义务是
  评审优化任务成立的条件本身，生命周期命令（`start`/`plan`/`record`/`criterion`/…）在
  `advise` 下仍优先选中它并自动执行、按真实主模型身份核销；显式 `--cognition off` 与
  用户明确取消才阻止。回放：主代理常以 `advise` 保守避免自动付费，结果强制义务只能被
  手工执行、`dispatch` 记成 `manual-obligation`，与“自动派发”目标相悖。
- **边界**：正式 REVIEW 的准入（`review-admission --review-request`）、fail-closed
  契约、证据与授权要求**完全不变**；评审优化触发不自动派生 REVIEW、不自动登记
  `authorize-review`，也不影响 T0–T3 对普通任务的既有判定。

### 强制义务与收口时序（v9.18）

**`require_primary_model` 义务未兑现时不得写入 CLOSED/PASS。** 收口（`closure --close` 与
`drive` 的 PASS 路径）在执行收口同步之后、写入 closure 之前检查强制义务缺口：本任务当前
合同下 `require_primary_model=true` 且既不是真实主模型答复、也不是合法放弃/外部阻塞终态的
义务（`due`/`claimed`/`in_flight`/`failed`/`not-executed`，以及由非终态来源跳过）都算缺口，
失败关闭并打印可执行补救命令（`cognition-consult|plan --obligation SOx` 或经用户授权的
`cognition-skip`）。检查在同步之后，因此**收口时补建的义务同样阻断**，不能用“同步补建 +
立即关闭”绕过强制要求。

- **合法终态不被改写**：`user-waived`（用户明确放弃）、`external-block`、
  `superseded-by-newer`、`contract-amended` 四种来源的 `skipped` 不是缺口，收口同步与后续
  普通刷新都不会把它们重新打开或改写成“未执行/漏调”。
- **普通义务不是门禁**：非强制义务未执行只产生收口后的提醒（`cognition_schedule_warnings`），
  不阻止收口；强制义务才失败关闭。
- **`--cognition off` 不再静默**：命令级 `off` 只影响本次命令，不删除义务；调度在该命令下
  会打印未执行的义务数量，其中强制主模型义务会单独提示“不因 off 免除”，收口后再打印未执行
  提醒。收口同步把**本次关闭命令的有效策略与来源**写进处置依据，不用当前任务策略倒推。
- **收口结论时效**：收口阶段认知记录绑定的最终验证摘要与当前摘要不一致时（例如之后又采集了
  验收证据），`closure`/`drive` 打印“旧收口判断不覆盖当前交付物”的提醒。**评审优化任务
  （当前合同存在 `require_primary_model` 义务）上这一条失败关闭**：强制答复“已核销”只说明
  当时有一次合格答复，摘要已变说明它不覆盖当前版本，收口拒绝并给出 `--stage closure
  --force` 的重做命令或经用户授权的放弃命令；普通任务仍只提示不阻断（认知不是门禁）。
  账本或无关文件的变化不改变摘要，因此不会误触发。需要重新判断时必须再发真实调用，不得用
  旧结论冒充复审。该重做命令可直接执行：手动调用给了 `--stage`（`understanding`/`planning`/
  `development`/`stage`/`closure`）时材料由状态确定性生成（收口窗口包含完整最终验证准入），
  不必先手写材料；未给 `--stage` 的手动调用仍需要 `--materials`。
- **`capture_cmd` 不静默截断**：完整保存（上限 4000 字符）；超限直接报错并说明不会被静默
  截断，请缩短为可核对命令。合同必要测试匹配仍是命令词元子序列匹配，证据 SHA-256 与
  `evidence_tampered` 失败关闭语义不变。

### 任务类型（不是调用开关）

`start --task-kind <kind>` 声明任务性质；未声明时按 `standard` 处理。**类型不是调用开关**，
只是“自评不确定性”的一个输入，也不是工作量估算或门禁：

- 简单/机械类型（`trivial` / `mechanical` / `docs` / `format`）：只有同时没有信号、没有
  高影响范围才是 T0；否则按真实信号进入 T1–T3；
- 方案类类型（`architecture` / `refactor` / `research` / `multi-option` / `release` /
  `performance` / `product-design` / `data-infra` / `governance`）：显式声明本身构成
  `plan-kind` 信号（存在多方案取舍），按 T2/T3 处理；
- 其余类型（`standard` / `feature` / `bugfix`）：默认没有中/高信号时按 T1 给一次启动
  判断；是否升级到 T2/T3 由下面的真实信号与高影响范围决定。

### 生命周期（默认调用，不是门禁）

| 阶段 | 默认行为 | 入口 |
|---|---|---|
| A 任务启动 | T1/T2/T3 在启动时执行一次 CONSULT：目标与隐含需求、问题本质、关键矛盾、初步策略、主要风险、调查方向 | `cognition-consult --stage understanding` |
| B 调查之后 | T2/T3 在形成现场事实且 `plan_admission.required` 时执行一次 PLAN：方案比较、取舍、优先级、阶段目标。工作项数量本身不是理由 | `cognition-plan --stage planning` |
| C 执行期动态 | 出现六类可归因事件之一时追加 CONSULT：实质证据变化（finding 复现、条件回退）、决策点（新登记决策）、风险升级、重规划、合同实质修订（scope-changed）、任务重开；普通证据追加、备注变化、常规步骤推进不触发 | `cognition-consult --stage development --force --trigger ...` |
| D 阶段复盘 | **已退役**：普通里程碑不再自动派生义务；需要阶段性判断时由主代理按价值手动发起 | — |
| E 收口判断 | T2/T3 且有实质进展的任务在最终工程验证完成后（工作项终态、条件核销、证据与合同必要测试齐备）、G1–G3 收口之前执行一次综合判断：目标达成、重要遗漏与剩余风险；工程验收仍由 ZCode 完成 | `cognition-consult --stage closure` |

- **自动执行是真实请求**：生命周期命令（`start`/`plan`/`record`/`rerun`/`criterion`/
  `unblock`/`reopen`/`closure`/`drive`）在有效策略为 `auto` 时消费至多 1 条义务并发出
  真实请求；只打印命令/建议不算调用，`cognition-stats` 的 `invoked` 只认带 `call_id`
  的义务。
- **没有硬性调用次数或 Token 上限**：重大新证据、实质策略变化、方案失败、新风险都可以
  追加；但每次必须有明确问题与预期决策价值（`--force --trigger --reason` 是决策价值声明，
  不是次数配额）。同一材料/同一合同没有新信息时复用已有结论，不重复付费。
- **CONSULT 与 PLAN 独立覆盖**：同一合同内分别判断，不互相替代；合同实质修订后旧结论
  不再覆盖当前合同，先重新 CONSULT 理解，再按需 PLAN。
- **REVIEW 只在用户明确要求时执行**：不由阶段、风险或调用次数自动派生；用户明确要求后，
  授权在同一任务合同内持续有效，范围或风险实质变化时重新确认。
- 任务处于任务级 BLOCKED 或已收口（CLOSED）时不建议新的认知调用；项级阻塞只冻结对应
  工作项，其余工作与认知照常推进；认知失败只记录，不冻结工程。

### 复杂度与建议（确定性，只读）

`review-admission` / `evaluate` / `drive` / `status` 输出四个层次，全部只读、不写状态、
不是门禁：

- `intent`：原始意图是否已登记（`available` / `goal_fallback` / `chars` / `sha256`）；
- `complexity`：`tier`（T0–T3）＋ `tier_reason` ＋ `windows` ＋ 命中的 `signals` 与
  `level`（`low` / `medium` / `high`，仅作信号计数的兼容视图）；
- `advice.action`：`none` / `reuse` / `consult` / `plan` / `review`，附建议模式、阶段与命令；
- `recommended_action`：`not_needed` / `optional` / `recommended` 兼容视图。

| 信号 | 含义 |
|---|---|
| `risk-high` | 任务风险为 high（不可逆/生产/安全影响） |
| `plan-kind` | 显式声明为方案类任务类型（架构/重构/研究/多方案/发布/性能/产品设计/数据基础设施/治理） |
| `declared-trigger` | 准入时声明了 security / permissions / core-logic / data-integrity / architecture / global-execution / production / release |
| `high-impact-scope` | 目标/意图/合同文字涉及治理、架构、协作规则等高影响范围（与文件类型无关，`docs` 也适用） |
| `multi-module` | 已登记证据跨越 ≥2 个模块目录 |
| `multi-action` | 计划内工作项 ≥4 |
| `interdependent` | 计划内工作项依赖边 ≥2 |
| `replan-history` | 出现过 `AUTO-REPLAN`（方案失败后重规划） |
| `reopened` | 任务曾重开 |
| `user-request` | 用户明确要求认知判断或独立复核（`--user-request`） |

等级按固定顺序判定（细节见 `references/runtime.md` §5）：

- 简单类型 ＋ `low` ＋ 无高影响范围 → **T0**（0 调用）；
- `low` 但非简单类型，或其他未触发升级的任务 → **T1**（A）；
- 高影响范围、高影响任务类型（治理/架构/数据基础设施/产品设计/发布）、高影响触发因素
  → **T3**（A/B/E）；
- 其余 → **T2**（A/B/E）。信号取 `intent` → 目标 → 合同/边界/条件，文件类型、工作项
  数量与默认 `risk=medium` 都不能单独把任务判为 T0。

- 已覆盖且没有升级型新信号 → `reuse`：直接复用已有认知结论；
- 只有升级型信号（`risk-high` / `replan-history` / `reopened`）新出现，或合同被修订
  （合同指纹变化＝新范围），才允许追加；证据目录增加、工作项增减等结构变化不算新的认知对象。
- 收口前建议通过 `status` / `review-admission` / `evaluate` 获得；`drive` 命中 PASS 时按
  固定顺序推进：最终验证 → 收口 CONSULT（如建议）→ G1–G3 收口。`cognition-accept` 只是
  可选的采纳审计记录，**不登记采纳不影响收口**。验证有缺口时 `drive` 直接返回
  `EXIT_EXECUTE`，不执行认知、不收口。
- T2/T3 的 A/B/E 窗口在有效策略为 `auto` 时由生命周期命令自动执行真实请求；`advise`
  只打印建议（评审优化的 `require_primary_model` 强制义务例外：仍自动执行），`off` 完全静默。
  等级与窗口都不是门禁，不影响阶段、G1–G3 或工程决策。

### 生命周期主动调度（义务化，不是门禁）

建议只有落成“义务”并真的被执行，才算认知参与了任务：调度层把每次判断物化为义务
（`copilot-cognition-obligation/v1`，`family` A 启动 / B 规划 / C 事件 / E 收口 ＋ `event` ＋
`instance` ＋ 合同指纹 ＋ `recommended|optional`），写入 `state.cognition_schedule`。D 阶段
（普通里程碑复盘）已退役，普通进度推进不生成任何窗口。

- **有界执行**：每条命令最多 1 条义务、1 次请求；`drive` 在 RUNNING 阶段消费一次，PASS
  分支的 E 窗口单独一次。不循环、不重试，失败只记录。
- **策略**（模型无关）：`--cognition auto|advise|off`（或 `COPILOT_COGNITION`）。
  优先级为**命令行显式 > 环境变量 > 任务级策略 > 历史周期快照 > 命令默认**。生命周期命令是
  调度点；纯记录命令只在命令行显式 `auto` 时付费；读命令与 `unittest` 进程永不自动调用。

#### 策略的两个作用域（v9.13.1）

| 作用域 | 载体 | 谁能写 | 影响范围 |
|---|---|---|---|
| 命令级 | `--cognition` / `COPILOT_COGNITION` | 任何命令的一次调用 | 仅当次命令是否执行义务；覆盖写入 `policy_overrides`（环 20 条） |
| 任务级 | `state["cognition_policy"]` | 只有 `start --cognition` 与 `cognition-policy` | 该任务后续所有生命周期命令（含 `drive`、收口 E） |

- **单次 `--cognition off` 不改变任务级策略**：不写快照、不写 `policy_at_open`、不影响后续
  A/B/C/E。v9.13.0 的真实缺陷是一次 `evidence --cognition off` 把 `off` 写进周期快照，整条
  任务后续认知全部静默。
- **要关掉整条任务**：`cognition-policy --state <state> --policy off --reason "<原因>"`
  （必填原因；记录操作者/时间/原值/原因并写历史；收口后拒绝）。省略 `--policy` 为**只读**
  查看，不迁移、不补字段。
- **漏调口径按任务级策略**：任务级 `off` 下窗口关闭记 `not-executed` + `missed=false` +
  责任方/解除条件/处置依据；任务级 `auto` 下的一次性命令级 `off` 不豁免漏调。
- **结算**：成功 `source=executed`＋`call_id`；同一认知对象已有有效结论时 `source=reuse`
  （不重复付费）；失败 `status=failed`＋真实原因，工程继续；合同修订后旧义务记
  `skipped/contract-amended`，不进入新分母。
- **窗口**：只有已持久化事实能关闭（收口、更晚窗口已满足、合同修订、复用）。关闭时仍
  `due`/`claimed` 即漏调（派生，不写死；关闭动作本身计入 `changes`，不会因未落盘而消失）。
  终态处置写 `disposition` 与**打开窗口时**的策略快照
  （`policy_at_open`，历史按周期快照回推，不可证明记 `unknown`），条件成立但未调度只累加
  `deferrals` 并保持 `due`。`cycle` = 1 + 重开次数，窗口比较不跨周期。
- **观测**：`cognition-stats` 输出显式分母（按等级窗口：T0 无、T1 仅启动、T2/T3 启动/
  PLAN/收口，收口还要求有实质进展；事件每次一个窗口），指标为 `expected` / `triggered` /
  `invoked` / `succeeded` / `failed` / `reused` / `deferred` / `skipped` / `missed` 并区分
  `auto_invoked` / `manual_invoked`，并给显式分母的成功率（`success_rate` =
  succeeded/invoked）与漏调率（`missed_rate` = missed/expected，分母 0 记 null）；
  另给等级/窗口分布（`by_window`）、模式分布
  （`by_mode`：CONSULT/PLAN/REVIEW 的请求、成功/失败、tokens 与延迟分位）、任务类型覆盖
  （`totals.task_kind_tasks`）、采纳与 tokens/延迟。
  `lifecycle` 把义务翻译成 `triggered / invoked / succeeded / failed / skipped / missed /
  deferred`，跳过按 `skip_by`、漏调按**打开窗口的命令**（`opened_by`，如 `start` /
  `record` / `drive`）归因；采纳与覆盖率**不改变阶段、G1–G3 或收口结论**。
- **采纳记录**：`cognition-accept --status accepted|modified|rejected` 是可选的审计事实，
  不是收口门禁；不因代码已改、测试通过或任务 PASS 推断采纳。

#### 义务终态与审计（v9.13.0）

每条义务都必须可被单独审计，而不是“任务 PASS 了所以义务消失了”：

- **可识别**：`obligation_id` ＋ `family`/`event`/`stage`/`cycle` ＋ `status`（`due` /
  `claimed` / `satisfied` / `failed` / `skipped` / `deferred`）＋ 打开者（`opened_by`）＋
  窗口开合时间 ＋ `disposition`（`completed` / `covered` / `failed` / `skipped` /
  `not-executed` / `unsettled`）＋ 原因 ＋ 责任方（`responsible`，默认 `zcode`）＋
  解除/闭合条件（`resolution_condition`）＋ 关联 `call_id` 或 `work_item`。
- **合法终态只有四类**：已完成（`completed`/`covered`）、被新计划或新合同取代
  （`skipped/superseded-by-newer`、`contract-amended`）、用户明确批准放弃
  （`cognition-skip --kind waiver --by user --quote ...` → `skipped/user-waived`）、
  真实外部阻塞（`skipped/external-block`）。窗口关闭仍 `due` 即 `not-executed`：这是
  **可审计的未执行事实**，不等于“已解决”，也不阻断收口。只有窗口打开时策略允许自动
  执行（`auto`）才同时写 `missed=true`；窗口打开时已是 `off`（显式关闭自动认知）时仍
  如实记录终态与依据，但 `missed=false`——调用方主动关认知不是 agent 漏做，这些窗口
  仍会出现在收口提醒与 `cognition-audit` 里。
- **审计入口**：`cognition-audit --state S [--obligation-id O…] [--json]` 只读列出每条义务的
  上述字段与 `disposition_basis`，并汇总 `total/open/dangling/missed/missing_audit`；
  `closure-check` 同时打印未执行/漏调摘要（非阻断提醒）。
- **不自动消解**：任务 PASS、G1–G3 通过、工作项关闭都不改写义务终态；`cognition-skip`
  只登记处置事实与授权原文，不把它记成 `satisfied`，也不影响阶段、门禁或收口。
- **失败不是终态**：`status=failed` 保留真实错误与 `call_id`，义务仍可被后续有界调度
  重试（同一认知对象不重复付费）；上游恢复后重试仍最多两次请求（默认模型 + 至多一次兜底）。

完整义务/窗口/周期/统计口径见 `references/runtime.md` §5。

### CONSULT / PLAN 输入与输出

- **入口**：`copilot_dispatch.py cognition-consult --state S --materials M.md --stage
  understanding --question "本次真正需要判断的事项"`；`cognition-plan` 用法相同。
  `--dry-run` 只校验请求，`--list` 只读查看。没有明确问题时不调用认知。
- **输入（主代理整理）**：目标、工程基线、已确认事实、关键问题与约束、已尝试方案及结果、
  必要证据摘要。不要提交完整仓库、冗长日志、重复报告或敏感凭据；材料上限 120,000 字符
  （提示阈值 60,000），超限拒绝而不是静默截断。
- **输出契约 `copilot-cognition-consult/v2`**：`judgment` / `goal_understanding` / `essence` /
  `strategy` 为字符串，`alternatives` / `tradeoffs` / `risks` / `priority` / `investigation` /
  `phase_goals` / `assumptions` / `omissions` / `decisions` / `verify` / `reconsult` /
  `unverified` 为字符串数组；字段类型不符或没有判断内容时拒绝消费。可选 `agenda`（1–6 条
  一句话提示）只作认知提示，不派生工作项、不影响 G1–G3。
- **重新咨询条件**：原方案连续失败、出现新的关键风险、目标/范围/约束实质变化、材料重大
  遗漏或超出当前判断力。普通测试失败本身不构成再咨询。
- **治理边界**：结论写入 `cognition_calls`（`mode=CONSULT|PLAN`），不进入 Finding 台账、
  不改变完成条件、不影响 G1–G3；是否采纳、如何实施由 ZCode 主代理决定，并用
  `cognition-accept` 登记（可选记录）。
- **模型与推理强度**：默认 `gpt-6.2-sol` + `reasoning.effort="high"`（`standard`），不按
  角色降级、不静默降级；上游回显的 `model` / `reasoning.effort` / `reasoning.mode` 不一致
  时拒绝消费（退出码 9）。`gpt-6.2-astra` 可显式选择（`COPILOT_COGNITION_MODEL=gpt-6.2-astra`
  或显式参数），也是默认模型遇到**可归因**模型级/传输级故障时的单次兜底目标：
  允许的故障（上游过载、流中断/408、5xx、客户端超时、网络错误、响应不完整、模型身份
  不符、模型级 429）→ Astra 接管同一次调用；禁止的故障（401/403 认证、凭据冷却、账户
  额度/支付、请求构造 4xx、安全终止/用户取消、回答质量问题）→ 不回退：账户、认证与
  终止类结构化错误码即使被包进 5xx 外壳也先按禁止类归类，不靠状态码猜测。兜底结果如实
  标记 `requested_model`
  / `actual_model` / `fallback_used` / `fallback_reason` / `primary_error` /
  `attempt_count` 并保留两次 trace；显式选择 Astra 时不存在反向回退，
  `COPILOT_COGNITION_FALLBACK=off` 可关闭兜底。

字段级契约、议程结构与材料模板见 `references/review.md`。

### 单轮原则（硬约束）

- **一次调用最多一次认知请求，外加至多一次兜底接管**。同一认知对象（合同＋材料＋问题＋
  阶段＋提示词版本）再次调用直接复用已有结论，不重复付费。CONSULT、PLAN、REVIEW
  各自独立判定，不互相复用。
- **不自动二审**：修复后由主代理核实、修复并做受影响的定向测试；不因 Minor/Info 新建
  第二轮，不与认知反复辩论，不把 PASS 当“再跑一轮”的理由。
- 再次调用必须用 `--force --trigger <原因类型> --reason ...`，并换新材料或新阶段。
- **失败收敛**：429、超时、网络错误、截断、响应格式异常、模型身份不符都记录真实原因；
  符合兜底条件时由 Astra 接管一次，否则不自动重试、不切换 Provider、不派原生 Reviewer
  顶替。CONSULT / PLAN 失败只记录并返回“可继续”，主代理按已有信息继续推进；
  REVIEW 失败如实报告，不伪造 PASS。

### 设计审美咨询（可选，v9.8.0 多模态）

设计类任务需要独立审美或设计认知意见时，用现有 CONSULT/PLAN/REVIEW 通道提交材料。
**是否发起由调用方按价值自行判断，用户不必点名；普通工程任务与局部调整不触发，跳过是正常结果。**
两种模式不能混：认知咨询（可无图）只讨论论证链、母题与取舍，认知没看画面，不得评价像素；
视觉咨询（必须有图）才评构图与完成度。

```bash
python3 -B scripts/copilot_dispatch.py cognition-consult --state S --materials M.md \
  --question "这一版的视觉重心与构图是否成立" \
  --image shots/p1-default.png --image-note "P1 待读默认 1.0，1000x2000"
```

- 视觉咨询必须提交**当前版本真实像素**；`--image` 可重复，最多 6 张，单张 ≤ 8 MB、合计 ≤ 24 MB，
  PNG/JPEG/WebP；`--image-note` 与图片顺序一一对应。图片作为 `input_image` 内容块进入同一请求，
  仍然是零工具、单轮。认知咨询只交文字材料并写明"无图"。
- 审计与状态只存 `sha256/尺寸/说明`，不存 base64 与绝对路径；`images_sha256` 参与请求指纹，
  换图即新材料，不复用旧的文本结论。
- **禁止**用 OCR、文字描述、源码分析代替图片；看不清就写无法判断。无真实产物时不发起视觉结论，
  如实标注"未做视觉评审"。
- 结论仅为证据输入：不进 G1–G3、不改完成条件、不阻塞工程动作；采用/修改/拒绝由主代理决定，
  用 `cognition-accept` 登记。可同时问缺陷、值得保留与创造性选项（替代母题/构图），建议是候选，
  不替代真实生图。
- 细则见 `references/design-review.md`；设计判据与素材规范由调用方设计技能提供，Copilot 不复述；
  单个项目的色板/风格/材质/布局不自动成为其他项目的默认审美。

### 审查材料（REVIEW 专用）

用户明确要求独立复核时，材料必须包含：任务目标与完成条件、相关项目规则/关键决策、完整
变更 Diff、必要的关键文件内容、关键调用链与数据流、已执行测试及结果、尚未解决的问题、
需要重点关注的风险。不得只给简短摘要让认知猜测。`cognition-review` 自动注入合同/完成条件/
目标，并把材料拼成一次完整上下文；超过 400,000 字符直接拒绝（提示主代理整理），不静默截断。

### 知识交接（Memory / Vault → 认知/ 子 Agent）

主 Agent 实际 Read 过的 Memory/Vault 卡片，用
`python3 -B scripts/knowledge_handoff.py build --input handoff.json --output handoff.md`
生成交接块；`read` 必须附卡片正文摘录，脚本会校验摘录确实出现在卡片中；
`index-only`/`unverified` 必须如实标注，不得写成已确认。`read` 表示「主代理声明已读 +
脚本核对摘录来源」，不证明宿主同轮工具调用；需要时用可选 `read_evidence` 记录会话/
工具证据，由 Copilot 另行登记。只交接与当前任务直接相关的 1–5 条，不把整库或完整
Memory 注入。

- `cognition-consult` / `cognition-plan` / `cognition-review` 支持 `--knowledge-file handoff.json`，校验通过后
  把交接块追加到 materials；不要再手工粘贴同一块。
- 派发原生子 Agent 时，用 `--target subagent` 生成同一块并放入 prompt；子 Agent 不自动
  继承 Memory/AGENTS，路径不能替代正文。
- 涉及既往经验或已确认决策时，材料附卡片路径、核验时间与必要摘录；认知零工具，不能
  假设它会自行读卡。

REVIEW 输出契约：总体结论 `verdict=pass|partial|blocked`；`findings` 按
`blocking/major/minor/info` 分级，每项带文件、位置、材料依据与建议；`unverified` 列出无法
从材料确认的事项。PASS 与 blocking/major 或未验证项冲突时自动降级为 PARTIAL 并记录
`verdict_adjusted`。

### 项目上下文入口（Context Engine，v9.4.0）

四层信息（原生 Memory / Vault / Task Memory / 工程现场）的确定性衔接统一走
`scripts/context_engine.py`，只读、零模型调用：

- `resolve`：按 Git 根与 `sha256[:16]` 精确定位项目记忆目录（同名不同路径不串库），
  输出分支/HEAD/工作区、Memory 索引统计与规则文件是否存在；缺失为 `absent`，不可读为
  `unreadable`，两者都不是零命中。
- `recall`：只在 knowledge-manager 正式白名单与当前项目 Memory 内检索（关键词必填，
  `|`/`,` 分隔），跳过 `01-Inbox`/`03-Daily-Reviews`；默认 40 行 / 24 MB / 5 s 预算，
  `zero_hit`、`failed`、`budget_exhausted` 严格区分；结果带 `path:line:snippet`、核验时间、
  `source_commit`；按（项目、关键词、scope、预算、文件集摘要）短期缓存，文件变化即失效。
- `pack`：装配项目身份、工程基线、任务合同与完成条件、历史线索、可信度提示与验收要求；
  `self` 12,000 / `认知` 8,000 / `subagent` 5,000 字符，超限按固定顺序裁剪并标 `trimmed`。
  子 Agent 不继承 Memory/AGENTS 注入，派发前用 `--target subagent` 生成并放进 prompt；
  已有交接块用 `--handoff-file` 组合。
- `capture`：读任务状态与证据，生成带任务/证据溯源、去重前置、住所待判定的候选草稿到任务
  目录，并打印 `candidate_write.py` 命令；工具本身不写 Vault 与原生 Memory。

接线：UserPromptSubmit 对工程任务首轮自动召回（Memory 3 + Vault 2 条、≤1,400 字符、
会话内去重与 60 s 冷却，失败不阻断）；SessionStart(startup|resume|compact) 快照/指针追加
项目现场/Memory 可用性与上述命令，resume/compact 重放已召回摘要；Stop 在任务收口或真实
阻塞后要求一次 Capture 评估并写幂等回执（`capture-ack`），不改任务状态。历史线索与现场
冲突时以现场为准，并在报告中写出卡路径、差异与核验时间。详见 `docs/CONTEXT-ENGINE.md`。

### 只读效能观测（`scripts/efficiency_report.py`）

任务收口后或排查“为什么慢/为什么反复”时，用现有台账与宿主记录做只读聚合，不新增埋点、
不调用模型、不写任何文件：

```bash
python3 -B scripts/efficiency_report.py --workspace <ws> [--workspace <ws2>] \
  --host-db ~/.zcode/cli/db/db.sqlite --recall-events ~/.zcode/copilot-runs/context-recall/events.jsonl \
  --days 7 --json
```

- 覆盖：指令文件字节（`SKILL.md` 正文在调用 Skill 时载入、`AGENTS.md` 会话启动注入，附
  100,000 字节余量；都是字节数，不是逐轮 Token）、任务台账（时长
  p50/p95、条件达成、工作项重跑、证据丢弃/复用、认知调用与 Token/延迟/采纳、未闭合义务、
  未解除阻塞）、召回事件（注入/零命中/预算耗尽/失败/字符数/耗时）、可选宿主库聚合（轮次、
  模型请求、工具调用与错误、Token 与缓存命中、上下文超限）。
- 每个指标带 `basis`：`measured` 是台账/DB 直接计数，`proxy` 是近似口径（如复用率、
  未超 24h 的未收口任务、工具耗时 P95 近似），`unavailable` 表示当前事实源没有该数据——
  不猜、不补零。催促次数、提前停止、重复测试、压缩次数目前为 `unavailable`。
- 观测结果只用于判断，不参与阶段、G1–G3 或收口判定；不得把报告里的近似值当门禁证据。

### 输出消费与 Finding 台账

- 认知结论是**建议**，不是任务 PASS。认知记录统一在 `cognition_calls`（历史
  `sol_reviews` / `sol_advisories` 只读兼容），与历史 `native_reviews` 分开；任何认知记录
  都不会产生 `g4_eligible`，也不改变门禁集合。
- 认知 findings 以 `advisory` 身份进入 Finding 台账：主代理逐条核实后，修复并登记
  `fixed`/`verified`；确认是误报的，可用 `finding --status dropped --note <反证>` 驳回
  （仅 advisory 的 blocking/major 允许）。v7 及更早的 authoritative 记录仍只能修复并
  定向验证。
- 未闭合的 `blocking` 阻断 G2（任何风险等级）；`major` 只在 `risk=high` 时阻断，普通任务
  按提醒呈现；minor/info 不阻断、不派发新复核。
- 原始输出保存在任务目录 `cognition-consult/`、`cognition-plans/` 或 `cognition-reviews/`，审计
  `cognition-audit.jsonl` 只记脱敏元数据（材料/请求/回复摘要、模型、usage、耗时、失败原因），
  不记正文与凭据。

### Finding 台账与定向复验

- 每条实质 finding 进入 `finding_ledger`，使用稳定 `F1..Fn`；同一根因换一种表述仍映射到
  同一 ID（显式 `id` / `root_cause` / 文件+摘要相似度），已关闭问题没有新证据只记为
  重复报告，不重复登记为新问题。
- 生命周期 `open → fixed → verified → closed`；`fixed` 只表示已改，`verified` 才表示修复
  被定向验证。`copilot_dispatch.py finding --state … --list` 查看；
  `finding --state … --id F1 --status fixed --evidence E1` 登记修复；
  `--status verified --evidence E2` 登记定向测试/检查结果。`fixed`/`verified` 必须有证据，
  `closed` 只能从 `verified` 进入。
- 未闭合 `blocking` 阻断 G2；`major` 仅 `risk=high` 阻断（普通任务按提醒）；minor/info 不
  阻断、不派生复核。已修复未验证的 finding
  派生 `AUTO-VERIFY-<F>`：只跑对应定向测试并登记证据，**不**重新派发完整复核；仍复现时
  标记 `regressed` 继续修复。
- **不重报、不重复复核**：已关闭问题无新证据不得重报。只有变更范围实质扩大、原结论依赖的
  代码变化、跨关键路径的新问题或风险判断失效时，才按重入触发再调用一次认知；同一材料摘要
  直接复用已有结论。

收敛顺序：**充分自检 → 稳定最终执行结果与证据 → 按生命周期做一次收口 CONSULT（如建议）→
集中修复 → 定向验证 → 收口**。认知不是收口前提：主代理判断材料是否具备、意见是否有增量价值。
目标 1–2 轮收敛是性能目标，不是硬上限；不得为减少轮次而漏报或降低标准。

### 效率指标

`copilot_dispatch.py review-metrics --state …` 输出认知复核计数与 verdict/finding 分布、
复核准入、停止标记、Finding 台账与无效信封计数；历史 G4 数据只作为计数并标记
`g4.retired`，不参与活动判断。

## 授权与安全（不可放宽）

- Copilot 的命令不是授权：commit / push / 发布 / 部署 / 付费 / 生产数据 / Provider 或安全
  策略修改仍须用户明确授权。
- 不修改 Provider、模型、路由、CPA 配置；不新增付费通道；活动脚本不读取 Provider
  配置或凭据内容（v5 的凭据解析链已随认知移入 `legacy/`）。
- 不删除历史审计与证据；不为了让搜索结果里不再出现认知而删除历史材料。
- 工作单只描述要做什么与期望证据，不越过用户原始授权边界。

## 失败与恢复

- `drive` 退出码：`0` 已收口（PASS 收口或已 CLOSED）/ `10` 有待执行工作单 /
  `11` 等待用户（BLOCKED）/ `12` 本地内部错误（状态不一致、信封被拒、派生上限），
  需检查状态而不是当作任务失败。
- 回填被拒时按错误码定位：计划漂移、摘要不符、证据篡改、宿主记录变化都必须先修正再重试，
  不得绕过校验。
- 子代理派发失败时先读错误：`UNKNOWN_AGENT_TYPE`（类型未发现）→ 确认工作区、会话启动时机
  与可用类型，不要原样重试；执行信封被拒时按错误码定位（`executor_identity_missing`、
  `result_sha_mismatch`、`evidence_sha_mismatch`、`dispatch_mismatch`）→ 修正元数据或证据后
  重新生成信封，不复用旧输出。普通任务在这些失败后由主代理继续。
- 上下文中断时保留：原始目标与完成条件、当前阶段、已完成工作、未解决问题、证据与验证结果、
  明确的下一步；恢复后从真实现场继续，不把历史计划当作当前事实。
- 不重复已证无效的做法；同一问题不重复检索；没有新证据时不重复评审。

### 跨回合续接（同一任务）

跨回合（用满自动续跑、用户新开会话、进程重启）继续同一任务时：

1. **复用同一 `--state`**：不新建任务、不改 `task_id`，续接点就是原 `state.json`。
2. **先核实再动手**：`status --json` 看阶段、`continuation`、ready/stalled、门禁缺口；
   核对 Git 工作区实际改动、证据文件与摘要、未闭合条件、未完成工作项及其阻塞原因。
3. **不重做已完成工作**：`done` 的项、已登记且摘要未变的证据直接复用；只继续真正未完成的
   部分。证据不覆盖、不改写，需要新证据就新增。
4. **保持原授权范围**：续接不继承新的授权，也不扩大范围；原任务内已给的授权继续有效。
5. **仍在 PARTIAL 就继续**：按派生规则执行并回填，不因"换了回合"另建重复任务，也不把
   上一回合的进展当成已完成而未登记。
6. **真实 BLOCKED 才停**：列出每条阻塞的 `reason`/`needs` 与解除条件；条件满足后
   `unblock` 并立即恢复。

## 模块路由（按需读取）

**读取 references 前先确认需要哪一节；不要预读全部。**

| 场景 | 必读文件 |
|---|---|
| 命令矩阵、证据登记、收口操作、只读交付清单、只读效能观测、历史只读 | `references/workflow.md` |
| 阶段机、`drive`/`ingest`、PARTIAL 派生、退出码 | `references/runtime.md` |
| 认知 CONSULT/PLAN/REVIEW、单轮调用、正式 REVIEW、缺陷分级、台账与历史 G4 记录 | `references/review.md` |
| 设计审美咨询（真实截图输入、采纳登记、与设计技能接口） | `references/design-review.md` |
| 原生 Bridge v2 执行信封、错误码 | `references/agent-bridge.md` |
| Agent 调度与内置 Explore/general-purpose 能力基线 | `copilot_dispatch.py agent-policy`；`references/agent-bridge.md` |
| 项目上下文（resolve/recall/pack/capture）、四层信息与验收映射 | `docs/CONTEXT-ENGINE.md` |
| 历史 REVIEW 台账与旧审计（只读） | `references/review-ledger.md` |
| 版本沿革、G4 退役与认知升级记录 | `references/history.md` |


## 版本

当前 **v9.18.1（收口后采纳提示可执行、强制义务收口 fail-closed、证据采集加固）**：
`require_primary_model` 义务未由真实主模型答复时，`closure --close` 与 `drive` 的 PASS 路径
都失败关闭——检查发生在收口同步之后，因此收口时补建的义务同样阻断；`user-waived` /
`external-block` / `superseded-by-newer` / `contract-amended` 四种合法终态不算缺口，也不会被
收口同步或普通刷新重新打开。命令级 `--cognition off` 不再静默：调度打印未执行义务数量并
单独提示强制义务不因 `off` 免除，收口后打印未执行提醒；处置依据记录**本次关闭命令**的有效
策略与来源，不用任务策略倒推。收口阶段认知绑定的最终验证摘要变化后打印“旧判断不覆盖当前
交付物”的提醒（不阻断，重判必须再发真实调用）。`capture_cmd` 完整保存（上限 4000 字符），
超限显式报错而不是静默截断到 500 字符导致 `required_tests_missing`；`evidence_tampered`
补救文案明确“恢复原内容或登记新证据并重新核销”。识别、T0–T3、A–C–E 窗口、默认模型与
单次兜底、G1–G3 语义均不变。

v9.18.1 修收口后采纳提示：采纳命令只在**当前状态可执行**时给出——任务已 CLOSED 时必须走
`--historical` 历史回填（普通登记会被拒绝），未收口时用普通登记；提示只在收口成功
（或 `drive` PASS）之后打印，收口被拒绝时不打印，采纳仍是 advisory。

上一版 **v9.17.0（评审优化强制真实 SOL 认知）**：新增一条核心行为规则——**用户明确的
评审优化任务，无论认知等级（T0–T3）都强制一次由请求主模型真实答复的 CONSULT**。
识别是确定性的，且**只读用户原始意图**（`start --intent` / `intent --text|--file`），
不读目标、合同、文档正文或模型自述：机制名（`评审优化`/`review-opt`/`认知能力升级` 等）
先中性化，只有在“实现/修复/介绍/讨论/更新该机制”之外出现评审动作语义（`评审|审查|审阅|
审核|检视|检查|review` + 评审对象或请求语气，或 `评审并优化`/`review and optimize` 这类
执行性短语）才命中，`source` 取 `explicit-on`/`explicit-off`/`intent-executional`/
`intent-request`/`none`，不使用关键词计数阈值；`--review-opt` / `--no-review-opt` 可显式
覆盖，普通“优化启动速度”“实现评审优化功能”“介绍评审优化能力”不会被误判。命中后强制
打开 A 窗口（T0 也打开），义务带 `require_primary_model=true`：只有
`requested_model == actual_model`、`fallback_used=false` 的已完成调用才算满足；
`gpt-6.2-astra` 兜底成功也如实标记降级（`degraded`、`primary_model_confirmed=false`、
`review_optimization_degraded`），义务结算为 `failed`（`source=degraded-fallback`），
**兜底结论不能冒充真实 SOL 评审、也不核销义务**；失败与普通调用一样不核销。复用只在
同任务、同一认知对象且既有结论是真实主模型答复时成立（`reuse_primary_ok`），兜底结论
不跨请求复用、不跨任务共享。**强制是单向升级**：既有义务（已打开、已关闭、已满足但仍缺
主模型身份证明的）由调度器 `_refresh`/`sync` 就地升级为 `require_primary_model=true` 并记
`upgraded_at`/`upgrade_reason`，普通刷新永不降级、重复刷新幂等、同一窗口不新建第二个义务；
已关闭窗口若既有答复不能证明主模型身份，按事实重新打开（`reopen_history`/`reopen_count`
留档、`cycle` 递增），`failed`/`closed` 义务不得被核销成 `satisfied`。识别不做语义推断，
也不改变普通任务的
T0–T3 判定；评审优化确认仍是 advisory，不进入 Finding 台账、不改 G1–G3、不派生
`authorize-review`，正式 REVIEW 的准入与 fail-closed 契约完全不变。中途才登记评审优化
意图时，下一次调度评估即按同一规则打开义务，主代理应在下一次重大决定前补这次真实认知。

上一版 **v9.16.0（现场认知：确定性工程现场事实 + 方案挑战）**：认知不再只收到任务状态与主代理
声明，还自动获得一块**只读、确定性、有界**的工程现场事实（`copilot-site-digest/v1`，由
`context_engine.py site` 采集）：Git 基线（HEAD/branch）、改动清单（有界、截断标记）、工作树
**内容摘要**（`git diff HEAD` + 未跟踪文件**内容** sha256，用于判断工作是否变化；同尺寸或
mtime 不变的改写同样会改变摘要）、
文件型证据摘要复核（`consistent`/`drift`/`missing`/`too-large`/`unreadable`/`archived`/
`sensitive-skip`，只读 sha 不读正文）与有限历史召回（Native Memory / Vault 正式区，最多 3 条，
失败不阻塞）。未跟踪文件按策略跳过敏感/过大/目录/符号链接/非普通文件，读取失败、读取中变化、
超预算或超 50 项时明确标“现场采集不完整”并降级为 `partial`，不得读作“文件未变”。采集零模型调用、零写入，凭据类文件不读、任务账本（`state.json`、`SC*.raw.txt`、
审计日志等 Copilot 自身产物）不计入现场摘要；文本不含时间戳与计数，同一现场逐字节相同，
因此复用键（`review_subject_sha256`）仍然有效，不会因为现场块引入重复付费。现场块口径明确区分
**采集事实**、主代理**声明**与 SOL **推断**：推断必须写入 `assumptions` / `unverified` /
`challenges`，不得当作已核实证据。认知输出新增可选 `challenges`（未验证前提、更简单替代、
边界条件、回归面、测试缺口、过度设计），只作 advisory、不是门禁、不派生工作项；阶段重点与
`cognition-prompt-v7` 同步要求“只在确有价值时挑战”。SessionStart 只读简报补充**最近一次
已完成 CONSULT/PLAN 判断**（截断）与最多 2 条认知议程，并标注可能已过时、须按现场核对。
T0–T3 / A–C–E 窗口、默认 `gpt-6.2-sol` + Astra 单次兜底、零工具单轮、复用/退避与 G1–G3
语义全部不变；手动 `cognition-consult`/`cognition-plan`/`cognition-review` 默认也带现场块
（`--site off` 关闭；本任务没有绑定工作区时自动降级为“无法采集现场”）。

上一版 **v9.15.0（SOL 主导认知 + Astra 单次兜底）**：默认模型仍是 `gpt-6.2-sol`；这一次请求
发生可明确归因的模型级/传输级故障（上游过载、流中断/408、5xx、客户端超时、网络错误、
响应不完整或模型身份不符、模型级 429）时，`gpt-6.2-astra` 接管**同一次**认知调用（同一
材料、问题、模式、`reasoning.effort="high"`、零工具），结果标记 `requested_model` /
`actual_model` / `fallback_used` / `fallback_reason` / `primary_error` / `fallback_error` /
`attempt_count` 并保留两次 trace 与用量。认证（401/403）、凭据冷却、账户额度、请求构造
4xx、回答质量问题一律不回退；最多两次尝试，不重试主模型、不找第三个模型、不切 Provider、
不写默认模型；显式选择 Astra 时不反向回退，退避窗口仍按 `provider + model + error_class`
隔离（主模型失败窗口在兜底成功时也登记），复用只认实际产出模型且**兜底结论不复用**
（保留审计/追踪/采纳/统计，下一次请求仍先试主模型，缺 `actual_model` 的旧记录按未命中）；
T0–T3 / A–E 调度、
零工具单轮与 G1–G3 语义不变。收口问题模板补强为“目标/条件逐条满足/改动与目标一致/证据
支持/假 PASS 风险/下一次验证”。

上一版 **v9.14.0（默认认知模型回切 SOL）**：一次真实诊断调用验证 `gpt-6.2-sol` 可用
（HTTP 200、上游模型回显一致、`effort=high`、零工具、`SOL_CALL_OK`）后，默认认知模型由
`gpt-6.2-astra` 回切为 `gpt-6.2-sol`；Astra 保留为显式可选（`COPILOT_COGNITION_MODEL`）。
认知窗口、调度策略、零工具单轮与 G1–G3 语义不变。

上一版 **v9.13.1（认知策略作用域分离）**：命令级 `--cognition` 只影响当次调用，任务级策略
只能经 `start` / `cognition-policy` 持久化，单次 `off` 不再静默后续 C/E 窗口。

上一版 **v9.13.0（自主执行闭环与生命周期可靠性）**：用户回合成为可跟踪事实——Stop 与
UserPromptSubmit 把原文写入任务目录 `.user-inputs.jsonl`（`U<n>`，只记录不推断授权），
`input --consume <U> --block-id <B>` 把真实授权落成 decision 并解除**对应**阻塞，
`--dismiss` 记录不构成任务事实的原因；`unblock --from-input` 直接以该事件原文作为授权引用；
`start` 对同 `task_id` 拒绝建立重复任务。`drive` 在存在可处置输入时返回续跑码 10，Stop 守卫
优先要求处置输入（`[COPILOT 用户输入待处置]`）而不是直接续跑。工作项领取按**父会话归属**
（`effective_owner`，子代理会话不参与绑定）统一，避免会话错位导致同一工作项被隐藏或重复
派发；`drive` 把下一步写入 `state.next_step`（`copilot-next-step/v1`），跨回合与 xmc=3 上限后
可由状态恢复，而不是依赖对话上下文。认知义务补齐终态审计：`finished_at`、`responsible`、
`resolution_condition`、`disposition_basis` 与 `not-executed → missed` 事实，新增只读
`cognition-audit` 与 `cognition-skip`（用户放弃／外部阻塞／被新计划取代），`_policy_suffix`
不再把 `off` 渲染成“允许自动执行”；`drive` 收口路径补传认知策略。G1–G3、认知 advisory、
G4 退役与授权边界不变。

v9.12.0（认知分级与自动执行）：认知调度改为 **T0–T3 分级**，等级由**用户原始
意图**、目标、合同文字与状态事实确定性判定，文件类型、工作项数量与默认 `risk=medium`
不能单独把任务降为 T0；`docs`/`mechanical` 若内容涉及治理/架构/协作规则仍升级。窗口固定为
T0 无、T1 `A`、T2/T3 `A/B/E`，C 仍由事件触发。`start --intent` / `intent --text|--file`
登记原始意图（`intent_sha256`，默认不可覆盖），材料按阶段组织（A 原始意图与边界、B 调查
事实与候选方案、C 新增事实与决策问题、E 最终结果与剩余风险）。`auto` 策略下生命周期命令
**自动发出真实请求**，每条命令至多 1 条义务，调用记录带 `tier` / `dispatch` /
`cognition_family`，`cognition-stats` 重建为 expected / triggered / invoked / succeeded /
failed / reused / deferred / skipped / missed ＋ auto/manual ＋ 等级/窗口/覆盖/采纳维度。
义务、复用、失败、退避与门禁语义不变。

v9.11.0（认知自动调度与调用率优化）：复杂度按**合同内容**判定——新增
`high-impact-scope` 信号（治理/规则/架构/协作/门禁类文字），与任务类型解耦，`docs` /
`mechanical` 任务不会因为文件类型被静默跳过；策略**随任务生效**（命令行显式 > 环境变量 >
任务策略 > 命令默认，`start` 记录的默认 `auto` 对后续命令持续有效，任务级 `off` 对 `drive`
也生效）；调度点收敛为生命周期命令，纯记录命令不隐式付费；义务记录 `opened_by`，
`cognition-stats` 输出 `lifecycle` 生命周期口径（含跳过原因与漏调归因）。窗口关闭动作计入
`changes` 并落盘，漏调事实不会随内存副本丢失。

v9.10.0（认知命名收敛与 SOL 退役）：命令与文件统一为 `cognition-*`（`cognition-consult` /
`cognition-plan` / `cognition-review` / `cognition-accept` / `cognition-schedule` /
`cognition-stats`），旧 `sol-*` 命令与 `--sol` 别名已移除（解析阶段即拒绝，不保留跳转表）；
状态里的 `sol_calls` / `sol_reviews` / `sol_advisories` / `sol_backoff` / `sol_schedule`
只读兼容：不迁移、不回写。v9.10.0–v9.13.1 期间认知通道只有 `gpt-6.2-astra`
（`reasoning.effort="high"`、`standard`、零工具单轮），没有 `--model` 开关，也没有失败回退；
v9.14.0 起默认回切 `gpt-6.2-sol`，Astra 作为显式可选保留（v9.15.0 起同时是唯一单次兜底
目标），退避窗口仍按 `provider + model + error_class` 隔离，成功只清本模型。`evaluate` 的
认知建议键为 `cognition`，知识交接用 `--target cognition`（旧 `sol` 归一）。

v9.9.0（Astra 默认引擎：模型身份入账）与 v9.8.0（多模态设计认知：`--image`/`--image-note`、
有图/无图两种咨询模式）的细节见 `references/history.md`；命令级口径见
`references/workflow.md`。

**近期版本**：v9.18.1（收口后采纳提示可执行）、v9.18.0（强制义务收口 fail-closed、off 可见性与 capture_cmd 加固）、v9.17.0（评审优化强制真实 SOL 认知）、v9.16.0（现场认知：确定性工程现场事实 + 方案挑战）、v9.15.0（SOL 主导认知 + Astra 单次兜底）、v9.14.0（默认认知模型回切 SOL，Astra 显式可选）、v9.13.1（认知策略作用域分离）、v9.13.0（自主执行闭环与生命周期可靠性）、v9.12.0（认知分级与自动执行）、
v9.11.0（认知自动调度与调用率优化）、
v9.10.0（认知命名收敛与 SOL 退役）、
v9.9.0（Astra 默认认知引擎）、v9.7.1（认知记录与义务处置的终态闭环）、v9.7.0（认知主动调度与可选议程）、
v9.6.2（统计口径修正与认知锁等待有界）、v9.6.1（最终验证完成才执行收口 CONSULT）、
v9.5.0（调度领取与阻塞边界）等条目的完整变更记录已迁入 `references/history.md`；
本文件只保留当前规则与跨版本不变量，不重复历史正文。

**跨版本不变量**：评审优化任务强制一次真实主模型 CONSULT（兜底降级不算、不冒充 SOL）与 G1–G3 收口 fail-closed、`closure_readiness` 收口准入、PARTIAL 强制续跑、认知 advisory（CONSULT / PLAN / REVIEW 都不是门禁）、REVIEW 仅用户明确要求、G4 原生只读复核
已正式退役、零工具单轮与默认模型 `gpt-6.2-sol`（`gpt-6.2-astra` 可显式选择，也是唯一单次兜底目标，最多两次尝试）+ `reasoning.effort="high"`、
Provider/模型/凭据与授权边界全部不变。

历史版本（v9.7.1 及更早，含 v9.4.0 上下文引擎、v9.3.0 治理加固、v9.0.0 认知生命周期、
v8.x G4 退役与认知单轮复核、v6.x 治理收敛与 v5.x 退役说明）见 `references/history.md`。
