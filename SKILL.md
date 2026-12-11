---
name: copilot
description: "Copilot v11.2.1（SOL 直接协作）。①在任意工程阶段发起 SOL 现场 CONSULT（问题本质、根因、方案取舍、明确下一步）；②在宣告工程 PASS/BLOCKED 前发起 FINAL REVIEW（绑定最终候选身份与完成条件，只出 CONTINUE/PASS/BLOCKED）。用户明确要求「问 SOL」「找 Copilot 咨询」「让 SOL 终审」时加载；ZCode 遇到根因不明、连续失败、重大技术分歧、实质风险或强制条件缺口时也可主动加载并发起 CONSULT。普通编码、修复、单步问答、UI 改动、只是提到 Copilot/SOL 不加载。Copilot 不接管任务、不登记 Task、不做工程执行。"
when_to_use: >
  ①明确要求向 SOL/Copilot 咨询现场问题（「问一下 SOL」「让 Copilot 看看这个根因」「SOL
  觉得该走哪条路」）→ 加载，走 CONSULT；②明确要求在宣告 PASS/BLOCKED 前做 FINAL REVIEW /
  最终独立裁定 → 加载，走 REVIEW；③ZCode 自己遇到无法确定的根因、连续失败、两个以上方案
  需要权衡、架构级变化、实质风险或强制条件缺口 → 主动加载并发起 CONSULT（不需要用户批准，
  咨询不是审批）；④普通开发、修 bug、写测试、单步问答、设计与文案改动、只是提及
  Copilot/Dot/SOL 或复述历史 → 不加载。是否 PARTIAL、规模大小、是否跨会话都不构成强制加载
  条件；任务生命周期归 ZCode 与用户，Copilot 不做任务登记与进度管理。
---

# copilot：SOL 直接协作（v11.2.1）

Copilot 是 ZCode 内的一条**独立认知通道**，只做两件事：

1. **CONSULT** — 工程过程中随时可以发起的一次现场咨询：给出问题本质、根因判断、当前方案的
   问题、可选路线与优先级、风险取舍、明确的下一步执行建议。
2. **FINAL REVIEW** — 在宣告工程 PASS 或 BLOCKED 之前，对**最终候选**做的一次独立裁定：
   只允许 `CONTINUE` / `PASS` / `BLOCKED`。

除这两件事以外，Copilot 没有职责。它**不**登记任务、**不**维护状态机、**不**拆解计划、
**不**管理进度、**不**执行工程、**不**替代技术决策、**不**替代用户授权、**不**发外部消息、
**不**启动浏览器、**不**持久保存聊天记录。

## 1. 角色与边界

| 角色 | 决定什么 | Copilot 与之的关系 |
|---|---|---|
| 用户 | 目标、优先级、重大取舍、**全部操作授权** | 授权只来自用户；Copilot 的 PASS 不产生任何授权 |
| ChatGPT（用户侧） | 产品方向、业务规则、目标与完成条件、产品验收 | Copilot 不重新定义目标，也不能改写完成条件 |
| ZCode 主代理 | 工程执行与技术决策：调查、定位根因、方案、实现、构建、测试、验证、交付 | Copilot 只提供认知输入；**采纳与否由 ZCode 判断** |
| Copilot + SOL | 认知顾问与最终工程裁定者 | 独立判断候选与证据是否匹配；裁定对 ZCode 是最终工程结论 |

授权口径：**操作授权只来自用户**。ChatGPT 负责把产品目标、完成条件与「用户已确认的授权范围」
表达清楚并传达给 ZCode；它不自行授予权限，Copilot 也不得把任何模型判断解释成授权。三方对
授权来源的表述必须一致：用户给权限，ChatGPT 给目标与条件，ZCode 在授权内执行。

三条硬边界，任何时候都不放宽：

- **不做执行**：Copilot 没有工具、不读文件、不跑命令、不改代码。它对工程现场的全部认知都来自
  ZCode 提供的材料。
- **不做决策**：CONSULT 是建议，不是审批；ZCode 核实后自行决定采纳与否，重大不采纳需说明理由。
- **不做治理**：没有任务台账、没有任务 ID、没有默认计划、没有 Reviewer 角色、没有阶段门禁、
  没有自动提醒、没有浏览器桥、没有第二套状态。唯一的持久化产物是一次调用的证据记录。

## 2. 什么时候加载、什么时候不加载

加载：用户明确要求「问 SOL / 找 Copilot 咨询 / 让 SOL 独立看一遍 / 做 FINAL REVIEW」；
或 ZCode 在工程中遇到自己无法确定的问题（见 §3.1），需要一次独立认知输入。后者由 ZCode
自行判断并发起，**不需要用户批准，也不需要 ChatGPT 中转**——CONSULT 是问题解决机制，不是审批。

不加载：普通编码与修复、写测试、单步问答、纯分析、UI/文案/资源改动、只是提到 Copilot 或
SOL、只是复述历史。规模大、跨会话、处于 PARTIAL 状态都**不是**加载理由——这些由 ZCode 自己
推进，需要认知时再按需咨询。收到建议后自行核实、自主决定实现方式，然后继续工作，不等待
Copilot「批准」下一步。

## 3. CONSULT：现场咨询

### 3.1 何时值得发起

- 根因不明或连续失败，自己无法确定下一步。
- 存在重大技术分歧，或两个以上方案需要权衡。
- 架构、核心接口、数据模型、状态机、关键基础设施将发生实质变化。
- 发现安全、权限、数据完整性或实质风险。
- 强制完成条件存在缺口，现有方案无法明确解决。
- 需要独立挑战一个重要假设。

普通机械操作、低风险文案调整、常规小修不需要 CONSULT。

### 3.2 必须提供的现场

材料直接来自**正常工作回报**：当前任务说明、已执行的命令与输出、报错原文、测试结果、
必要代码片段、当前候选与改动范围。不要为了咨询专门生成大型证据包，也不要每轮重写完整
历史；信息不足时只补真正影响判断的最少内容。

缺任何一项都会让结论失真，材料里要显式写清：

1. **原始目标与完成条件**（用户原话或合同条款，逐条列编号）。
2. **当前状态与候选身份**：分支、HEAD、工作区是否脏、哪些文件改了。
3. **已经做过的尝试与实际结果**：命令、输出、报错原文、失败次数。
4. **证据**：代码片段、日志、测试结果、构建产物、真机截图说明。
5. **当前问题、约束与风险**：卡在哪、不能做什么、时间/环境限制。
6. **需要 SOL 判断的具体事项**：一次问清楚，不要一句「你看看」。

判断事项是**必填**：用 `--question`，或在材料里写「本次问题 / 需要判断的事项 / 需要 SOL 判断的
事项」小节。两者都没有时直接拒绝发送（`cognition_question_missing`，退出码 2）——没有明确题目
的咨询，结论无法核对。

### 3.3 SOL 必须回答的内容

问题本质 → 根因判断（附证据推理）→ 当前方案的问题 → 可选路线与推荐优先级 → 风险与取舍 →
**建议的下一步**（ZCode 核实后自主决定；确需用户授权的事项单列）。

这六项在输出契约里是硬字段：`judgment`、`essence`、`root_cause` + `root_cause_evidence`、
`approach_problems`、`alternatives`（至少两项）、`tradeoffs`、`risks`、`next_steps` 缺任一项，
或 `strategy` 与 `priority` 都为空时，工具直接拒绝消费该回复（原文仍进失败记录）。根因确实无法判断时写「材料不足以判断根因」并说明
缺什么，但不能留空；只给泛泛建议、不给下一步也算不合格。

**视觉问题必须有真实像素**：问题与背景同时出现视觉对象与判断动作时，`consult` 在发送前要求至少
一张图片。可以用 `--image` 指定截图，或用 `--image-auto` 从材料中的真实图片路径自动附加；确需
纯文字咨询时显式加 `--allow-text-visual --reason "..."`，该记录写 `visual_review.satisfied=false`
并留下降级理由，不算视觉评审。文字材料不能冒充「已看画面」。

### 3.4 纪律

- CONSULT **不是审批**：发起后 ZCode 继续干活，不等待、不阻塞。
- 可以反复发起、次数不限，但**同一问题同一材料不重复付费**：材料实质变化（新证据、新候选、
  新尝试结果）才有必要再问。复用以完整请求指纹为准。确需重问必须 `--force --reason "..."`：
  CLI 在发送前检查理由（缺理由直接退出 2，不落记录、不联网），理由写入记录 `force_reason`。
- 结论是 advisory。采纳后自行做定向验证；采纳与不采纳都是 ZCode 的决定。

### 3.5 持续推进：PARTIAL 不是停止条件

- 遇到问题先自主分析和尝试；只在真正卡住时才发起 CONSULT。
- 收到建议后自行核实并落地：能实施就实施并测试；不可行就带上新结果、新报错继续 CONSULT。
  不设固定咨询次数，不因一次建议没解决问题就停下或把控制权交回用户。
- 同一问题只有在材料实质变化（新证据、新尝试结果、新候选）时才重问；复用以完整请求指纹为准。
- 咨询结束后立即继续工程推进，不等待「批准」；只有真实阻塞（§4.7）才升级用户。

详细协议（材料清单、问答模板、常见退化情形）见 `references/consult.md`。

## 4. FINAL REVIEW：最终裁定

### 4.1 触发条件

只有当 ZCode 准备**宣告工程 PASS 或 BLOCKED**时，才发起 FINAL REVIEW。它是工程终态前的
唯一独立裁定，不是每个阶段的例行检查点，也不能用来替代测试、构建或真机验证。

### 4.2 必须绑定

| 项 | 要求 |
|---|---|
| 候选身份 | `candidate_sha256`（由 `evidence` 命令确定性计算）；REVIEW 缺候选直接拒绝发送 |
| 评审范围 | 改了哪些文件、哪些路径不在范围内 |
| 强制完成条件 | `--criteria original`（原始合同 C1–C10，唯一合法来源）或自定义条件文件；**回复必须与清单逐项对应** |
| 关键证据 | 测试命令与结果、构建产物、运行日志、Commit SHA / Tree / APK SHA-256 |
| 未验证事项 | 显式列出 NOT VERIFIED |
| 剩余风险 | 已知缺陷、环境限制、未覆盖路径 |

模型回复必须**逐字回显** `candidate_sha256`，否则视为审查了别的候选，该裁定作废。

材料里的「评审范围 / 关键证据 / 未验证事项 / 剩余风险」四个标题是**发送前硬性准入**：缺标题或
小节没有实质内容（破折号、TODO、待补）直接拒绝（`cognition_materials_incomplete`，退出码 2）；
确实没有内容时写「无」或「不适用」。

条件契约：`C1`–`C10` 是**保留编号**，编号、顺序与文本不得改写、缩写、重排，也不得用历史
事件（例如 H1：首次 `--prune` 删除 4 个未受管文件）替换某个条件。`--criteria original` 直接使用
`scripts/sol_call.py` 里的唯一来源；自定义条件文件若使用保留编号，文本必须与原始合同逐字一致，
否则发送前退出 2（`criteria_contract_mismatch`）。合同摘要 `contract_sha256` 会写入记录
`criteria_contract`，并可用 `criteria` 命令复算。完整合同与 H1 登记见 `references/conditions.md`。

候选形态：Git 工作区绑定 HEAD/tree/status 指纹与逐文件 SHA-256；非 Git 目录**必须**用
`--file` 显式绑定证据文件（否则拒绝），不会悄悄降级成空身份。Git 采集一律以**仓库根**为基准
（从子目录发起也一样），`covers` 字段写明摘要覆盖面：工作区内容（含未跟踪文件）、暂存区状态
字母与 HEAD 跟踪树；不含暂存区 blob 内容。

`review` 在调用前后各重采集一次：发送前传入的候选 JSON 与现场不一致时直接拒绝发送（退出码 9）；
远程裁定返回后现场又发生变化（`candidate_drift`）时，该裁定对当前候选无效，记录保留但
`ruling_valid=false`、退出码 9。旧候选无法复用旧 PASS，调用期间被改动的候选也不能。

### 4.3 三种裁定

**CONTINUE** — 存在未满足的强制条件、关键证据不足、实质缺陷或未解决的重大风险，且存在可行
修复路径。必须给出可执行 `next_actions`（缺下一步的回复会被拒绝消费；由 `pass` 降级而来的
continue 同样要求）。**CONTINUE 不是终态**，ZCode 继续修复并在候选变化后重新提交。

**PASS** — 同时满足：全部强制完成条件达成；候选与证据一致；证据充分、可追溯、适用于该候选；
无实质未解决缺陷；模型身份与原始结果有效。**不构成阻塞的非强制建议不得单独阻止 PASS。**

**BLOCKED** — 仅当：缺少必要用户授权或重大决策；必要资源无法获得；存在真实外部限制；且没有
安全可行的替代路径。必须写明原因、影响与已尝试方案，且必须带一条 `blocking` finding，同时给出
`summary`、`evidence`、`impact`（影响）与 `release_conditions`（解除条件），并用 `next_actions`
列出需要用户决定或提供的事项；缺任一项即拒绝消费。

### 4.4 确定性硬化（防止伪造 PASS）

工具在解析回复后做单向收紧，只会把 `pass` 降级，永不升级：

- **条件必须与请求清单逐项对应**：漏项、重复、清单外 id、任一项没有依据，都会让「全部 met」
  不可信，`pass` 降级为 `continue`（问题写入 `criteria_problems` 与 `binding_problems`）。
- 没有条件清单，或任一条不是 `met` → `continue`。
- 存在 `blocking` / `major` 级别的 finding → `continue`。
- `minor` / `info` 建议不阻止 PASS。

同时记录 `identity_valid`（`requested_model == actual_model` 且 `fallback_used=false`）与
`ruling_valid`（仅 REVIEW 且身份有效、裁定合法、无绑定问题）。任一项不满足，该记录**不能**
被当作有效裁定；`verify` 会按同一规则重算这两个标志与绑定问题，记录里自说「有效」不作数。
裁定还必须给出非空 `summary` 与 `scope`（实际审查范围），缺任一项拒绝消费。
**正式调用只接受指定主模型**：CONSULT 与 REVIEW 显式请求 `gpt-6.2-astra` 都会在发送前被拒绝；
备用模型只能由兜底路径接管同一次调用。

### 4.5 授权边界

`PASS` 只是工程质量判断。COMMIT / PUSH / PR / MERGE / RELEASE / DEPLOY 仍需用户分别授权；
SOL 的 PASS 不会带来任何新权限，也不改写历史授权事实。

### 4.6 一次性评审：先自检，再一次给全

零工具评审者只有一轮、只能看材料。为了一次拿到完整结论，而不是让同一份材料反复“滴灌”出
新发现，发送前先本地自检：

```bash
python3 scripts/copilot_sol.py preflight --materials review.md \
    --candidate .copilot-sol/candidate.json --criteria original
```

`preflight` 不联网、不读凭据、不写文件，只做四类检查：候选 JSON 是否仍等于现场（stale 即拒）、
材料四个必需小节是否齐全、条件是否原始合同、请求指纹能否由 `request_inputs` 复算；同时列出
材料里已内联的原始件类型（`candidate_sha256`、`reply_sha256`、`requested_model`/
`actual_model`、`fallback`、`request_key`、测试原始输出、解除条件）以及评审者的能力边界。
`ready=false` 时先补齐材料或候选，不要用付费调用替代本地自检。

评审本身要求**同一份材料的全部发现、全部 `next_actions`、全部 `unverified` 一次性给出**，
不得分批保留。评审者的能力边界（零工具：不能执行命令、读取仓库、重算 SHA-256 或复算 HTTP
信封）在提示词里显式声明：凡是必须现场复算才能确认的结论，写进 `unverified` 并指出缺哪份
原始件，不得把「材料声称」写成「已独立验证」。这条边界不是免责声明，而是材料准备清单——
缺什么就在材料里补什么，而不是让评审者猜。

### 4.7 候选冻结、去重与 BLOCKED 止损

- **CONSULT 不需要冻结候选**；FINAL REVIEW 前必须冻结最终候选。评审期间改代码，旧裁定只对
  旧候选有效，必须重新采集候选后按需增量复核。
- **同一候选、同一合同、同一范围不重复完整评审**：不通过更换材料、request_key 或报告格式
  绕过。`review` 在 `--out` 目录发现同候选同条件合同的有效记录时打印 `review-duplicate`
  提示并优先复用该结论；提示不改变发送资格（不是门禁），是否重审由调用方判断。只有实质
  新证据、新问题或候选变化才做增量复核，并用 `--force --reason "..."` 写明变化点。
- **BLOCKED 即时止损**：解除条件明确依赖用户决定时，立即停止该事项的重复咨询、完整评审和
  材料生成，直接向用户报告原因、证据、影响、解除条件与待决事项；不受影响的其他授权内工作
  继续执行。技术困难、测试失败、方案不成熟不是 BLOCKED，必须继续修。

完整契约（证据分层、判定表、失效规则、反例）见 `references/final-review.md`。

## 5. 模型身份与调用纪律

- 使用**当前已配置的指定 SOL 主模型**（默认 `gpt-6.2-sol`）。`--model` 只接受该模型：显式换
  `gpt-6.2-astra` 的正式调用在发送前拒绝（不是「另一种意见」，而是另一个模型的结果）。
  不替换模型、不新增 Provider、不改路由与凭据。
- 每次正式调用都核验四项：`requested_model`、`actual_model`、`fallback`、**原始结果**。
  有效主模型调用要求 `requested == actual` 且 `fallback == false`，依据是上游运行期回显
  （`model` / `reasoning.effort` / `reasoning.mode`），不是配置名、不是模型自述。
- 发生**可明确归因的模型级/传输级故障**时，允许由 `gpt-6.2-astra` 接管**一次**（同材料、
  同问题、同强度、零工具）。兜底结果必须标记 `fallback_used=true`，**不算有效裁定**；
  CONSULT 也一样——CLI 以退出码 9 返回，报告标题标明「兜底结果」。兜底后不换第三个模型、
  不换 Provider。
- 失败如实上报：解析失败、截断、身份不符、推理强度不一致、推理回显缺失、候选回显不符一律
  报错，**绝不编造裁定**。失败记录保留已收到的原文与 `reply_sha256`（`ok=false`、无 `verdict`），
  并如实写出 `actual_model`、`fallback_used` 与逐次尝试；**每次尝试**（含被兜底接管的失败尝试）
  都带自己的 `reply_sha256` / `reply_chars` / `model_resolved`，首轮拿到的原文不会因为进入兜底
  就只剩一个错误码。
- 原始回复全文 + `sha256` 必须落盘。`reply_sha256` 按**收到的原始字节**计算（不先 strip），
  `reply_normalized_sha256` 仅供解析比对；报告里区分「SOL 的判断」与「ZCode 的执行结果」，
  不得把执行报告描述成独立验证，也不得把别的模型的意见冒充 SOL。

实现细节（传输、退出码、记录字段、复现方式）见 `references/runtime.md`。

## 6. 候选与证据失效

- 旧 PASS 不随新 Commit、新 APK 或实质改动的代码延续。
- 候选变化后按影响判断：不触及已审行为、依赖、配置与强制条件的变化，可复用仍有效的证据；
  触及关键行为、架构、安全或原审假设的变化，必须重新评审。
- 记录里保存 `candidate_sha256`、`materials_sha256`、`prompt_sha256`、`reply_sha256` 与
  `request_key`（模式 + 材料 + 候选 + 模型 + 图片 + 现场/问题 + 条件清单的完整指纹）。复用只认
  完整指纹：任何一项变化都必须重新提问，不能拿旧裁定顶替。
- `verify` 会按记录里的候选形态重新采集（Git 工作区、APK 与显式证据文件都重新计算），给出
  `candidate-changed` / `materials-changed` / `live:*` / `candidate-drift-during-call` 等问题；
  REVIEW 记录没有候选时报 `record:no-candidate`（不静默跳过；CONSULT 的候选是可选的，缺失属正常
  形态）。它还会重新解析记录里的原文，用原请求条件清单（`criteria_requested`）重放，核对存下的
  `verdict` 与 `criteria` 每一行的状态与依据确实由该原文推出、候选回显确实出现在原文里，并按
  同一规则重算 `identity_valid` / `ruling_valid` 与 `binding_problems`——手工改记录会被判无效；
  推理强度回显同样复核。
- 未验证事项标 NOT VERIFIED；未实现不得宣称已实现。

## 7. 命令速查

```bash
# 候选身份（含 APK / 额外证据文件）
python3 scripts/candidate_identity.py --workspace . --apk app.apk --out .copilot-sol/candidate.json
# 或
python3 scripts/copilot_sol.py evidence --workspace . --apk app.apk --out .copilot-sol/candidate.json

# 现场咨询
python3 scripts/copilot_sol.py consult --materials site.md --question "根因为何未定位？" \
    --candidate .copilot-sol/candidate.json --out .copilot-sol

# 最终裁定（必须带候选与完成条件；先跑 preflight）
python3 scripts/copilot_sol.py preflight --materials review.md \
    --candidate .copilot-sol/candidate.json --criteria original
python3 scripts/copilot_sol.py review --materials review.md --candidate .copilot-sol/candidate.json \
    --criteria original --out .copilot-sol

# 查看原始合同 C1–C10 / 校验一个自定义条件文件（不联网）
python3 scripts/copilot_sol.py criteria
python3 scripts/copilot_sol.py criteria --file criteria.json --json

# 核验一条记录（模型身份 / fallback / 原文摘要 / 现场候选重采集与原文对账）
python3 scripts/copilot_sol.py verify --record .copilot-sol/review-*.json

# 配置自检（不联网、不回显凭据）
python3 scripts/copilot_sol.py doctor
```

退出码：`0` 有效；`2` 参数/模型不支持或前置校验未通过；`9` 记录或裁定无效；其余见
`references/runtime.md`。`--criteria` 接受 `original`（原始合同 C1–C10）、JSON 数组、
`{"criteria":[...]}` 或逐行 `A1: 文本`；C1–C10 为保留编号，文本必须与原始合同逐字一致。

## 8. 持久化

唯一产物是调用记录，默认写入 `.copilot-sol/`（Git 忽略）：`<name>.json` 与同名 `.md`。
记录里含完整原始回复、身份回显、尝试列表、耗时与全部摘要，并用 `reply_source` 标明原文来自
上游文本、HTTP 响应体还是响应信封；失败也会落一条 `ok=false` 记录，**且不含 `verdict`**——没有
裁定就没有裁定，不允许用失败记录冒充结论。记录里的 `request_inputs` 只存八项请求摘要（不抄
材料正文），`request_key` 必须能由它重算；`copilot_version` 标明产出记录的制品版本。

原始验收合同与 H1 事件登记见 `references/conditions.md`；历史版本沿革见
`references/history.md`（只作追溯，不是当前规则来源）；长期决策见 `docs/DECISIONS.md`，
当前现场见 `docs/STATUS.md`。
