---
name: copilot
description: "Copilot v14.0.0。高级问题解决顾问/按需独立评审：CONSULT 五类强制（首次真实工程 PARTIAL、复杂根因、架构/重大技术取舍、重大技术风险/实质性重大方案分歧、用户明确要求），不设认知收益门槛，既往结论不能替代；建议与评审不构成审批。REVIEW 区分范围/阻断、聚合根因、注入上轮上下文并给退出建议；CONSULT 可最小复用有效 REVIEW；普通开发、Bug 修复、UI、常规重构、性能优化、测试失败修复不因任务规模、复杂度或关键词触发。"
when_to_use: >
  ①用户明确要求「问 Copilot」「找 Copilot 咨询」「让 Copilot 挑战方案」「让 Copilot 终审」，或 ChatGPT 在用户明确委托及授权范围内转达该要求 → 加载并执行；②五类强制 CONSULT（首次真实工程 PARTIAL、复杂根因、架构设计/重大技术取舍、重大技术风险或实质性技术判断分歧、用户明确要求独立技术咨询）任一满足时发起；③用户明确要求独立评审（含 ChatGPT 在明确委托及授权范围内转达）须执行，其余由 ZCode 按审查价值按需发起；④未命中强制项、无明确要求且无按需价值时，普通开发、根因明确的 Bug 修复、常规 UI/布局/交互、常规重构、明确路径的性能优化、根因明确的测试失败修复不加载；不因规模/复杂度/关键词/阶段触发，仅提及或复述历史也不加载；ChatGPT 自主建议不构成用户明确要求。触发与免调以全局 AGENTS.md 为准。
---

# copilot：高级问题解决顾问与按需独立评审（v14.0.0）

**GPT 负责想清楚，ZCode 负责做好，Copilot 负责让两者形成高效闭环。**

Copilot 是由有序三级正式模型路由驱动的高级技术顾问（默认主模型 `gpt-6.3-astra-medium`，
授权备用 `gpt-6.3-astra` / `gpt-6.2-sol`；不写死提示词身份，实际模型与回退以调用工具记录的
上游回显为准）：在 ZCode 内提供独立认知——问题理解、
根因、方案与取舍、技术挑战、风险判断、证据分析——以及按需的独立评审。六项能力：
**DISCOVER**（材料范围内主动指出高影响问题，最多 3 条）、**ROOT CAUSE**（机制与症状分开，
依据与置信度）、**SOLUTION**（P0/P1/P2 可执行方案：动作｜机制｜边界｜验收信号｜失败处理）、
**CHALLENGE**（挑战未证实前提、多余复杂度、边界与回归面）、**CONTINUOUS**（有新证据才再问）、
**EVIDENCE**（区分 EXECUTED / REPORTED / INFERENCE / ASSUMPTION / NOT_VERIFIED）。

它**不**执行工程、**不**接管任务、**不**做技术决策、**不**审批、**不**产生授权、**不**登记任务
或维护状态机、**不**发外部消息、**不**保存聊天记录。详细协议见 `references/`，本文件只保留
定位、触发、反馈方法、证据与授权底线、最短命令入口。

## 1. 职责与硬边界

| 角色 | 决定什么 |
|---|---|
| 用户 | **产品方向**、目标、优先级、重大取舍、**全部操作授权**、最终业务接受 |
| ChatGPT | 在用户确定的产品方向内定义目标、业务规则、边界与可观察的完成条件；按实际证据做产品验收；不规定技术实现，不冒充执行或独立验证 |
| ZCode | **唯一工程执行**者与技术决策主体：调查、方案、实现、测试、修复、验证、交付；按用户级 AGENTS.md 当前规则发起五类强制 CONSULT 并核验调用身份 |
| Copilot | 独立认知与按需评审；建议是否采纳由 ZCode 判断；不承担工程与治理 |

接口沿用三条链的历史兼容基线（ChatGPT V6.0 / ZCode V11.1.0）；当前规则以用户级 `AGENTS.md` 与 ChatGPT 当前自定义指令为准，不把历史基线当现行规则；不新增消息 ID、Schema、任务对象或状态机：

- ChatGPT → ZCode：GOAL / PRODUCT RULES / BOUNDARIES / ACCEPTANCE（非强制模板）。
- ZCode → ChatGPT：工作回报（复杂任务参考九项：STATUS / TASK / RESULT / CANDIDATE /
  CHANGES / VERIFICATION / AUTHORIZED_ACTIONS / REMAINING / NEXT_STEP）→ ChatGPT 产品验收
  （参考七项：STATUS / TASK / CANDIDATE / ACCEPTANCE_RESULTS / EVIDENCE_ASSESSMENT /
  REMAINING / DECISION；Copilot 不实现产品验收）。
- ZCode ↔ Copilot：CONSULT_REQUEST 六段 / REVIEW_REQUEST 五段 → CONSULT_RESPONSE 九项 /
  REVIEW_RESPONSE 九项。`next_actions` 与 ChatGPT `NEXT_ACTIONS` 同义；`MODEL_IDENTITY`
  由工具按上游回显生成，不采信模型自述（历史 `SOL_IDENTITY` 仍可读）。

三条硬边界：**不做执行**（零工具、单轮，认知全部来自调用方材料）；**不做决策**（CONSULT 是
建议，不采纳无需批准，重大不采纳说明理由）；**不做治理**（无台账、无任务 ID、无阶段门禁、
无自动提醒、无第二套状态）。

结果状态只有三态：`PASS` / `PARTIAL` / `BLOCKED`，按范围隔离。Copilot `PASS` 不等于 ZCode 工程 `PASS`，也不等于 ChatGPT 产品验收 `PASS`；`CLOSED` 只作为记录关闭/归档字段。
历史 `CONTINUE` 只在读取时归一为 `partial`，原始记录不改写。

## 2. 加载与触发

触发、免调与工程状态以用户级全局 `AGENTS.md` 当前规则为唯一权威；本节仅入口提要，不另设门槛或扩大/缩小强制项；不监控/注册 Hook、不巡检或另设审批。

**强制 CONSULT（五类独立，不设认知收益门槛；完整判据与反例见全局规则）**：任一满足即须真实发起——首次真实工程 PARTIAL；复杂根因；架构设计/重大技术取舍；重大技术风险或实质性技术判断分歧；用户明确要求独立技术咨询。首次事件确认即发起并绑定，判定只看工程状态/验收条件，**不看来源**（自主调查/测试/REVIEW/CONSULT/用户反馈均可）；REVIEW / 产品验收**自身范围**的 PARTIAL 不构成真实工程 PARTIAL；其中指出的真实工程缺口由 ZCode 按全局 §4.1–§4.3 独立判定，仅首次实际进入工程 PARTIAL 时绑定事件；直接 BLOCKED 不虚构 PARTIAL，其他四类强制触发独立判断，已产生的义务不因后续状态变化消失；原因明确、易修或**既往**咨询均不免；不等材料齐/批准/不推迟；不受普通去重规则拦截，既往结论不能替代；仅此事件强制一次（不等于全任务只咨询一次），记录见 §3.5。重大风险先停危险动作、授权内控险，其余安全授权工作继续；咨询不恢复授权。

**按需咨询**：五类外，仅当存在未解决具体认知问题，且独立咨询可能改变下一步行动或减少返工时发起（是否存在实质性认知缺口，以及独立咨询是否可能改变当前决策或行动）；现场证据可解则本地处理；ChatGPT 自主建议/一般工程授权不等于用户明确要求。

**不加载（仅限未命中五类强制、无用户明确要求且无按需价值时）**：普通开发、普通 Bug 修复、根因明确的 Bug 修复、常规 UI、布局和交互调整、常规重构、有明确排查路径的性能优化、根因已经明确的测试失败；不得仅仅因为任务规模较大、仅仅因为任务比较复杂、仅仅因为命中某个工程关键词或仅仅因为进入某个任务阶段而触发；只是提及 Copilot/SOL 或复述历史也不加载；低风险文案/常规小修/纯事实查询（直接用工具查）不需要 CONSULT。命中强制项、用户明确要求或有效转达时，即使属于上述任务也按相应入口执行，不由负例拦截。

**REVIEW 与去重**：用户明确要求独立评审（含 ChatGPT 在明确委托及授权范围内转达）须执行；其余 ZCode 按独立审查价值决定，非默认门禁。CONSULT 不自动触发 FINAL REVIEW，也不自动升级 REVIEW；CONSULT 与 FINAL REVIEW 独立判断。按需追加时同一问题、同一证据、同一阻塞状态不重复 CONSULT；**新的实质性证据**、根因变化或新关键阻塞才重问；强制义务按全局 §4.3 独立记录触发事实，既往调用不抵首次 PARTIAL 或新用户明确要求，同一已履行事件不重复、同一持续风险未变化不重发；未决传输、绑定唯一性、有效缓存与外发授权仍按协议处理。语义重复由 ZCode 判断：排版、段序、字段名变化不构成新证据；请求指纹只决定请求身份与缓存匹配。`--force --reason "..."` 才能绕过有效缓存，理由写入记录。CONSULT 完成后不自动 REVIEW，任务完成后也不自动 REVIEW。PARTIAL 不是终态，也不是工程停止命令。遇到真实 BLOCKED 时先核实该阻塞实际影响的事项与范围，**只暂停受影响事项**，其余授权内工作继续；CONSULT 失败或不可外传只记录原因、不伪造成功，不阻断其他授权工作。

## 3. CONSULT

### 3.1 材料：最小上下文即可启动

**首次真实 PARTIAL 立即 CONSULT，不等材料准备完毕。** 只要已有原始目标、当前主要问题、
必须遵守的约束、已知事实或证据、已尝试方案及结果（如有）以及希望判断的核心问题，就足够
发起；缺失信息标 `NOT_VERIFIED`，不阻止先行分析。首次 CONSULT 应尽量一次完成：理解目标与
关键矛盾、识别规则冲突、挑战重要假设、分析根因与反例、判断风险、区分必修与非阻塞建议、
识别决定性证据缺口、给优先方案与定向调查请求，并说明什么情况下才值得再次 CONSULT。同一
主题不拆成多次相近咨询。

**禁止为 CONSULT 专门重建材料包**：不重扫全仓、不重建任务档案、不重复截图、不重复跑已有
有效测试、不重排已有日志或报告、不为固定格式重复生成文件；REVIEW 的四小节准入不适用于
CONSULT。已有工作回报整段复用，只定向补真正影响判断的最少内容。六段兼容结构（TASK /
QUESTION / CONTEXT / CURRENT_HYPOTHESIS / CONSTRAINTS / EXPECTED_OUTPUT）只是可选参考，
不是强制模板。后续咨询只写增量证据与状态变化。

**判断事项必填**：`--question`，或材料里「本次问题 / 需要判断的事项 / 需要解决的具体问题 /
QUESTION」小节。都没有则拒绝发送（`cognition_question_missing`，退出码 2）。CLI 与传输层
对问题解析使用同一入口（材料小节也参与），因此预登记请求指纹与成功记录一致。

### 3.2 执行反馈闭环与多轮目标连续性（V12.0.0）

Copilot 的认知是**无状态增量**，不建会话、不存第二份状态机。ZCode 执行后应把真实结果回传，
让判断可被证伪并修订：

```bash
python3 scripts/copilot_sol.py consult --materials now.md --question "上一轮判断还成立吗？" \
    --prior-consult .copilot-sol/consult-*.json --feedback .copilot-sol/exec-result.md
```

- `--goal-replace <文本>`：仅当需要显式替换长期目标锚点时使用；普通 `--context` 只作为本轮增量，
  不会覆盖父记录继承的目标锚点（缺失来源/增量的绑定同样校验）。
- `--prior-consult`：上一条有效 CONSULT 记录（授权模型身份与响应有效，**包含授权备用模型
  成功接管且 `fallback_used=true` 的记录**（`identity_valid=true` / `response_valid=true` /
  `ruling_valid=true`），有 `request_key` 与 `reply_sha256`）。工具压缩为最小摘要并绑定本次请求，不复制父记录；父摘要按字段与总量限额
  （单字段 900 / 总量 4,000 字符，截断写入记录），并提示父版本可能早于当前候选、不得直接复用。
  摘要包含 `assessment`/`root_cause`/`recommendation`/`solution`/`next_actions`/`risks`/
  `evidence_gaps`/`user_decision`/`discoveries`/`challenges`，并从父记录保存的 `context_text` /
  `question_text` 提取有来源的目标/问题锚点（`goal_context` 优先保留，避免总量截断先丢约束）；
  记录保存 `goal_context_source`（`inherited_from_prior`/`current_context`/`explicit_replace`）、
  `goal_increment`、待续增量与 `goal_context_history`，并进入 `feedback_binding` 摘要绑定；继承锚点
  仅是历史声明而非自动有效的当前授权，本轮明确撤销/收紧/重定目标等最新决定优先，无法消解的冲突
  不得继续依赖争议授权并须最小核实；未明确归类的增量作为有来源待核实信息保留到下一轮，只有
  `--goal-replace` 才替代锚点并把旧锚点转入历史。`feedback_binding` 直接绑定父 `request_key`/
  `reply_sha256`、目标来源引用及有界增量/替代历史摘要，`verify` 校验存在性、来源与语义。
  REVIEW 记录或无效记录在发送前拒绝（`cognition_prior_consult_invalid`）。
- `--prior-review`（CONSULT 专用）：把一条**有效 FINAL REVIEW 记录**压成最小参考材料注入本次
  CONSULT（`copilot-consult-prior-review/v2`：来源身份/verdict/候选与材料摘要/候选关系/
  summary/review_scope/findings 含 scope/root_cause_analysis/next_step/must_fix/
  recommendations/未验证/剩余风险/已有处置/轮次链，并带逐字段 `projection` 计量
  （original/kept/omitted/truncated/critical_omitted_ids/来源定位）与完整性披露；关键未决项优先保留，
  被省略条目明确不是“不存在/已解决”）。它与 `review` 的 `--prior-review`
  同名但类型不同：CONSULT 输出仍只有建议、不产生裁定；REVIEW 记录仍是评审而非父 CONSULT。
  投影保存进记录 `consult_prior_review`，并通过 `feedback_binding`（绑定投影来源定位/摘要、父记录、
  目标锚点/增量与反馈块）进入请求指纹；`verify` 校验投影字段完整性、来源定位、候选关系、摘要与
  指纹绑定，旧 v1 投影只读兼容（新调用需 v2）；旧记录无此字段时行为与指纹不变。投影计量从可信
  归一化原文或未裁剪字段取得：`summary`/`next_step` 超限即使列表完整也标出截断与原始/保留长度；
  处置正文保留首次裁剪的 `truncated_fields`/`original_lengths` 元数据并在提示词披露受影响条目与
  截断前长度（元数据不进入处置正文，后续裁剪不覆盖首次原始长度）。边界声明：旧 REVIEW 判断不是新证据、不是父
  CONSULT、不替代本轮独立判断，不豁免首次真实工程 PARTIAL 强制 CONSULT。
- `--feedback`：ZCode 的真实执行结果、变化点与新证据。按 EXECUTED / REPORTED / INFERENCE /
  ASSUMPTION / NOT_VERIFIED 标注证据性质，不把执行报告当独立验证。
- 反馈块先于上一轮判断发送；上一轮结论被明确标注为「判断，不是新证据」。模型内部逐项核对
  旧判断，对外只报**决策增量**：`challenges` 只列被新证据推翻、实质修订或置信度显著变化的
  判断（带依据），仍成立的合并成一句；`root_cause` 只写仍开放问题；`solution` 只给现在要
  执行的单元，`next_actions` 只写尚未执行的动作（父记录中未执行的动作与仍开放的验收、边界
  验证仍要列入）；只对仍开放的判断写 **falsifier**；证据不足
  写 `evidence_gaps`，不补全故事。不把父记录重新展开成全文。
- 反馈材料参与请求指纹与 journal 对账（`feedback.sha256`），记录只留引用与摘要，不复制原文。
- 反馈必须围绕执行闭环：已执行什么、调整/拒绝了什么及理由、实际结果、原预期是否成立、新增
  证据、原问题是否真正解决、剩余验收缺口、需要的新判断。`ADOPTED` 不等于已解决；命令成功
  不等于目标达成；测试通过不等于产品目标达成；GPT 建议不等于现场事实。父记录目标/约束被
  截断或缺失时要求写入 `evidence_gaps`，不得自行假设；局部问题解决后回到原始目标核对剩余
  验收缺口，不重复已完成项；已失败路线无新证据不重复推荐。
- 适用节奏：首次判断 → ZCode 执行 → 反馈 → 修订 → 再执行。没有新结果时不重复反馈；
  同一问题同一证据不重复付费。不设机械咨询次数上限，也不为减少调用压制必要咨询。

### 3.3 调查请求与调用收敛

**调查请求（复用 `next_actions`，不新增字段）**：只有现场核实才能判断的缺口，写成
`调查[P0|P1|P2]｜问题｜所需证据｜会改变的决策｜完成信号`，最多 3 项，按决策影响排序；
普通下一步保持自由格式。现有证据已足够时不得制造调查请求。工具在父摘要中确定性地把这些
条目排到 `next_actions` 前部并保留每条尾部（完成信号），不因普通长建议被挤出预算。ZCode
对每项自主记录 `ADOPTED` / `MODIFIED` / `REJECTED` 与实际证据；调查项身份是「父记录
`request_key` + 该记录内局部编号」，优先级不参与身份，`ADOPTED` 不等于已解决。调查请求不
构成工程命令，也不产生授权。未解决或部分解决的请求在后续反馈中继续保留，已解决的不得无
新证据重提。

**非强制追加调用前必须自问五件事**（任一不能明确回答，就复用已有判断）；五类强制 CONSULT 与新用户明确要求不以此门槛拒绝，按全局 §4.3 记录触发事实即可：
1. 当前问题是否与上一轮相同？
2. 是否仍在解决同一个决策？
3. 是否出现实质性新证据？
4. 原有判断是否已经足够？
5. 新调用是否可能改变决策或解决问题？

**不自动触发新调用**：普通代码或文案/资源修改、新增或通过/失败的测试结果、候选 SHA 变化、
阶段变化、单纯报告 PARTIAL、按原方案继续修复、同一问题换一种说法。**允许按需追加 CONSULT** 的
情形：发现此前未识别的实质新根因；新证据推翻原关键判断；出现新的重大技术、安全或数据完整性
风险；关键业务规则存在无法自行解决的冲突；原方案失效并出现实质技术决策分歧。强制义务不要求
额外认知收益或新证据；同一已履行事件不重复，同一持续风险/证据未变化不重发；正常复杂任务
以 1–2 次真实调用为目标（不是硬上限）；为凑次数压制必要咨询同样不允许。

**无效路线与路线重判**：同类表面缺陷反复出现、修复引出邻接缺陷、多轮无实质进展、复杂度持续
上升、局部测试通过但目标未达、新证据否定设计假设、系统性边界缺陷或路线被证伪时，先核实证据
并判断是继续/局部修复/定向调查/改设计/换路线/删复杂度/收窄边界/拆分/停止或目标授权冲突/
用户决定；优先共同根因与整体路径，不堆局部补丁；不以固定失败次数为门槛，不为绕开困难降低
原验收；局部问题解决后回到原始目标。提示词要求复杂问题给出目标与实际差距、路线选择、按依赖
排序的下一步（目标/边界/预期结果）、验证完成信号、失败回退与再反馈条件；简单咨询保持简洁。

**非强制额外调用必须留下可核实理由**：把「新问题是什么、相比上一轮新增了什么、为什么历史结论
不足、希望改变什么决策、为什么不能由 ZCode 自主解决」写入 `--question`（记录保存
`question_text`）；证据与处置细节写 `--feedback`。不新增 CLI 标志或调用类型。强制义务按全局
记录触发事实，不要求虚构理由或新证据；未决传输、绑定唯一性、有效缓存与外发授权仍按协议处理。

### 3.4 回复与采纳

字段（schema `copilot-sol-consult/v2`）：`assessment`（必填结论）、`root_cause`、`challenges`、
`options`（给出即≥2）、`recommendation`、`solution`（P0/P1/P2 可执行单元）、`discoveries`
（≤3 条主动发现）、`risks`、`evidence_gaps`、`next_actions`（必填、可验证）、`user_decision`。
按问题类型只强制必要字段（通用 / 根因 / 方案选择 / 架构 / 安全）；未指定或 `auto` 一律通用，
不按关键词强制比较；未知类型发送前拒绝。缺本类型必填字段拒绝消费；篇幅与问题规模匹配。

采纳纪律：结论是 advisory，ZCode 核实后对每条重要建议记录 `ADOPTED` / `MODIFIED` /
`REJECTED` 及理由与验证结果。**GPT 建议不等于工程事实，Finding 不等于真实缺陷，ADOPTED
不等于修复成功，工程 PASS 不等于业务 PASS**；只有实际验证通过才记为已验证，拒绝建议保留
理由。普通低风险咨询不必填写繁琐价值记录；只对重大 Finding、重要决策或实际工程变化建立
必要关联（Finding/建议 → 原始证据 → ZCode 判断及理由 → 实际变化证据 → 验证结果 → 原问题
是否解决），复用 `--finding-disposition` 的可选结构化字段，不新建价值管理系统。无优化前基线
时不计算虚构节省工时或缺陷率下降比例，不以 Token/调用次数/Finding 数替代业务价值。发起后
继续干活，不等待、不阻塞；**调用失败也不构成执行门禁**，记录原因后继续
**不受影响的其他授权内工作**。视觉问题（界面/画面判断）必须带真实图片；纯文字咨询需显式
`--allow-text-visual --reason`，且不算视觉评审。

**认知结果必须完整消费（V12.0.0）**：终端摘要与 Markdown 均呈现判断、根因、方案、按优先级
的下一步、证据缺口、需要用户决定事项、主动发现、挑战、风险与选项；REVIEW 优先呈现有效裁定、
`next_step` 退出建议、阻断性 `must_fix`、根因聚合与带 scope 的 findings，再列非阻断建议。
无效结果（`ok=false` / `response_valid=false` / `identity_valid=false` / 无效裁定）只保留
原始记录与诊断标签，不作为有效建议显示、复用或进入后续判断；历史记录按版本兼容。正式可消费
的现行 CONSULT 记录必须同时具备 `request_key`、`reply_sha256` 与非空字符串 `reply_text` 并通过
`record_problem` 重放核验，缺任一项不以最小夹具豁免；合法授权备用记录经完整调用链生成同样有效。
原始回复始终可追溯，不把摘要扩写成全文。

**视觉证据（CONSULT 与 FINAL REVIEW 同一口径）**：

- 图片随请求进入模型输入：`input_text` 里先给「图片清单」（图号、文件名、场景说明、格式/
  尺寸、sha256 前缀），随后按同一顺序附 `input_image` 块。场景说明**不是本地审计字段**，
  它真实进入 GPT 输入；没有场景说明的图不得发送。
- 每张图都必须带 `--image-note`（`cognition_image_scene_required`）。`--image-auto` 自动发现
  材料中的图片路径，并以该路径所在行文字作为场景说明（`cognition_image_scene_missing` 时仍
  报错，不静默补空）。
- `--visual` 显式声明本次是视觉判断：没有真实图片就拒绝发送（`cognition_visual_images_required`）；
  确实只能纯文字时用 `--allow-text-visual --reason` 明确降级，记录里
  `visual_review.satisfied=false`，**不算视觉评审**。
- **四层边界（O9/V11.15.0）**：`IMAGE INTEGRITY`（文件字节/完整性）→ `IMAGE DELIVERY`（请求
  附着并被上游接受）→ `VISUAL UNDERSTANDING`（模型具体视觉判断）→ `PRODUCT ACCEPTANCE`
  （实际产品/业务验收）严格分开，记录 `visual_review.boundaries` 与成功带图记录的
  `visual_evidence_boundaries`；图片 SHA、HTTP 200 或 `received_by_model` 都不能代替视觉理解，
  模型视觉判断也不能直接升级为产品 PASS。
- 视觉输出必须写明具体图号和可观察特征/位置/状态，区分实际观察与模型推断；多图/多页对应到
  具体页面；看不清或被裁切/压缩导致无法判断时写「无法判断」/ `NOT VERIFIED`。模型提示词中的
  图片清单同时携带这些规则。
- 区分「已采集」「已随请求发送」「上游接受并返回回复」「模型确实理解画面」四件事：前三者
  都不自动证明第四件。记录中 `visual_understanding.understanding_verified` **恒为 false**；
  要证明视觉理解，必须让模型指出可由原图核实的具体特征（可见文本、按钮、页面状态、布局位置），
  再由 ZCode 对照原图独立核对；无独立验证证据时保留 `NOT VERIFIED`。

### 3.5 首次工程 PARTIAL 事件记录

首次工程 `PARTIAL` 的强制咨询必须与该事件显式绑定，不靠时间接近推断。发起时用
`--partial-event` 指向事件 JSON（建议 `.copilot-sol/partial-event.json`）：

```json
{
  "task_id": "task-example-001", "session_id": "sess_example",
  "event_time": "2026-12-13T21:38:08+08:00",
  "trigger_source": "review", "finding_id": "REVIEW-2/F10-F13",
  "evidence": "ZCode 独立核验：已交付的安全条款与活动 Skill 不一致，既有达成结论被证伪；核对依据为原文 diff 与复核记录；授权内仍可修复文档后再验证",
  "status_transition": "in_progress → PARTIAL", "consult_attempted": true
}
```

工具校验必填字段、`event_time` 带时区且不得晚于实际当前时间（超过 5 分钟容差即拒绝，禁止
倒填/未来时间）、`status_transition` 必须**整串**等于唯一合法转换 `in_progress → PARTIAL`
（`->` 与 `→` 等义；拒绝未知来源状态、`PARTIAL → PARTIAL`、多段状态链、大小写变体与行尾
附加文本，以及零宽字符、Unicode 格式/双向控制字符、Unicode 连字符等伪装），并拒绝
`consult_attempted=false` 的事件绑定（发起调用本身即一次真实尝试）。

可追溯与更正字段：
- `partial_kind`：`engineering`（默认，首次真实工程 PARTIAL）或 `evidence_gap`。材料缺口、
  评审过程受阻等 `evidence_gap` **不是**首次真实工程 PARTIAL，工具直接拒绝绑定；不得把
  材料缺口冒充工程 PARTIAL。
- `session_id` / `source_message_id` / `source_message`：可选真实来源标识，写入记录
  `source_trace` 并以实际接收时间 `event_received_at` 计算确认到接收的秒数，便于按原始
  Finding / session / 事件 / 请求重建「首次确认 → 事件生成 → CONSULT 发起」顺序；不得用
  非真实来源字段冒充证据。
- `corrections`：事件发布后的更正审计数组（每项含带时区 `corrected_at`、`field`、`reason`、
  `previous`、`current`）；原值与更正历史同时保留，不覆盖原始事件身份，不改变已冻结的
  `event_sha256`。

同一 `task_id` 的首次绑定在**用户级登记区**内全局唯一，与 `--out` 无关（`COPILOT_PARTIAL_SCOPE`
可覆盖，仅用于测试/隔离验证）：换输出目录不能绕过；并发调用由不删除的文件锁串行化，后到者
以退出码 9 停止且不发送；已有成功绑定（`ok` / `invalid_identity`）时 `--force` 也不放行。
首次登记冻结事件身份 `event_sha256`（含时间与箭头的归一化），之后换 `finding_id` /
`evidence` / `event_time` 等任一字段都按身份冲突（退出码 2）拒绝，不能当作同一事件的重试。
只有**能证明未发送**（`transport_entered=false`）的失败才允许 `--force --reason` 按原事件
重试，新记录与原失败记录并存；进入传输后结果不明（`response_lost` / `indeterminate`）的尝试
保持未决，须先按 journal 对账，不能凭 `--force` 接管（退出码 9）。修复前写入当前 `--out` 的历史
成功记录仍作为既有绑定被发现，升级后不会二次绑定；历史失败记录缺少本次登记区的 journal
证据，按未决失败关闭，不凭 `--force` 重发。

记录事实：事件与本次调用的 `request_key`、`actual_model`、`fallback_used`、
`consult_result` 及传输/阶段事实写在同一份记录里，失败记录同样保留；`consult_attempted`
只声明“本次已尝试发起”，不能证明请求已发出或模型已收到；
`transport_entered` / `response_received` / `consult_journal_status` 记录传输事实，
`consult_state` 由它们派生（`succeeded` / `responded` / `failed_before_send` /
`send_unknown` / `unknown`）。进入传输层不等于请求已写出，无响应一律记 `send_unknown`，
不得表述为“已发送”；身份不符等“已收到回复但拒绝消费”记为 `responded`，不是成功。
所有参数/事件校验失败统一退出码 2。事件字段与失败原因取自真实执行记录，不补造；后续新缺口
按需判断。

## 4. FINAL REVIEW（可选）

**不是普通工程任务的默认完成条件。** 未命中用户明确要求或有效转达时，普通任务由 ZCode 自主实施、
测试、验证并提交工作回报，由 ChatGPT 产品验收即可；命中用户明确要求或有效转达时须执行，其余仅由
ZCode 按实际独立审查价值决定是否发起；命中强制 CONSULT 本身不构成 REVIEW 条件。
REVIEW 的 PASS / PARTIAL / BLOCKED 只是独立评审意见，也是评审范围的状态；它不自动改变正式工程
任务状态。REVIEW / 产品验收指出的真实工程缺口由 ZCode 按全局 §4.1–§4.3 独立判定：仅首次实际进入
工程 PARTIAL 时绑定首次 PARTIAL 事件；直接 BLOCKED 不虚构 PARTIAL；其他四类强制触发独立判断；
已产生的义务不因后续状态变化消失，不因来源是 REVIEW 而豁免。

发起条件分两类，**不等同**：

**A. 用户明确要求独立技术评审（含 ChatGPT 在用户明确委托及授权范围内转达）**——必须执行；只约束当前任务，不等于要求取得 PASS。

**B. ZCode 按风险自行判断是否值得发起**——下列是**需要核实的风险线索**，只用于评估审查价值，
不命中也不强制：

- 核心架构重构，或核心接口、数据模型、状态机重大变化；
- 安全、隐私、权限机制重大变化；
- 重要数据迁移、删除或完整性改造；
- 支付、广告收益或关键业务链路重大变更；
- 重大稳定性与兼容性风险；
- ZCode 与 ChatGPT 对关键技术风险存在实质分歧，**两项同时成立**才构成理由（只有分歧、审查并不能降险时不发起）。

风险线索达到重大程度会提高审查价值，但**不自动构成强制**，是否发起**由 ZCode** 判断；
不用 Hook、自动提醒或裁定状态重建门禁。任务完成后不自动 REVIEW；不为取得 Copilot PASS 而 REVIEW，不为补全治理流程而 REVIEW；任务收尾、PARTIAL、规模较大都不自动触发；普通开发、
常规缺陷修复、普通 UI/文案改动、常规重构与性能优化、普通测试失败修复**不构成发起理由**。

绑定五段：CANDIDATE（`--candidate`/`--file`/`--apk`，缺候选拒绝发送）、REVIEW_SCOPE（材料
「评审范围」）、ACCEPTANCE（`--criteria`，任务书 C1..Cn 或显式历史合同）、EVIDENCE（「关键
证据」）、FOCUS（希望重点挑战的假设或风险）。材料四个小节（评审范围/关键证据/未验证事项/
剩余风险）是发送前硬性准入；确实没有内容写「无」或「不适用」。模型必须逐字回显
`candidate_sha256`。条件可带 `owner=tool|executor`：工具核销的身份/候选绑定与调用方声明的
执行者条件不由模型重判。

**视觉评审与 CONSULT 同一准入**：REVIEW 涉及界面/画面判断时同样要真实图片（`--image --image-note`、
`--image-auto` 或显式 `--visual`），准入、场景说明与降级规则见 §3.4「视觉证据」；缺图、缺场景
说明或降级为纯文字时，评审记录 `visual_review.satisfied=false`，不得据此给出视觉层面的 PASS，
也不得把「上游接受图片并返回回复」写成模型已理解画面；模型视觉发现必须是可由 ZCode 对照原图/
实际渲染/用户验收核实的可观察特征，无法核实项保留 `NOT VERIFIED`，不得直接写成产品业务 PASS。


**只审最终稳定候选。** 不审中间候选，不为每次修改重发 REVIEW。REVIEW 发现问题时，ZCode
一次性整理全部适用 Finding、集中修复并自行完成针对性验证；非阻塞建议按价值采纳/拒绝/延期。
不因普通修复自动发起第二次 REVIEW；只有原 REVIEW 的关键判断因新证据失效，或出现重大安全、
数据完整性风险需要独立确认时，才发起针对性复核。不得为追求形式 PASS 扩大修改范围。
定向复审只针对上一轮未解决项、实际修复差异、关联风险与必要新增证据；范围外问题仅在重大
安全或数据完整性风险时提出，不重新展开已解决且无新证据的问题。

**V11.19.0 评审收敛与根因决策**：首轮主动覆盖关键不变量、代表性失败路径与最小验证，同机制
缺陷成组；finding 可标 `scope`（`in_scope|adjacent_risk|out_of_scope`），但它只是归类，不是
阻断开关——当前改动回归、原目标直接依赖破坏与有证据的重大安全/隐私/数据风险仍阻断，范围外
/可选不自动 MUST_FIX；系统性/重复缺陷用可选 `root_cause_analysis` 聚合共同根因、证据、适用
限制与方案动作（局部修复/改设计/收窄边界/拆分）；可选 `next_step` 给退出建议
（`stop|self_verify|targeted_rereview|rethink_approach|split_followup|user_decision`），
建议 `targeted_rereview` 时须说明自验为何不足、下轮焦点、最小证据与停止条件。默认一次完整
独立 REVIEW + 按实际新增风险定向复审，不设机械轮次上限；自验可解决优先自验；普通修复引起
的候选变化不自动重开完整 REVIEW，按实际影响验证；仅用户明确要求、重大新风险或触及未审关键
行为/依赖/关键假设的实质变化按需复审，不为取得 GPT PASS 反复改动/调用。多轮不收敛先查共同
根因/范围/上下文/材料/方案，不降标准。这是认知指引，不是硬门禁；PARTIAL 不自动导出再
REVIEW，真实 verdict 保留，PASS 不是交付门禁。
`review --prior-review <record> --finding-disposition <json>` 由工具抽取上一轮最小增量上下文
（旧候选身份/verdict/未解决 findings/处置/轮次链）注入提示词并纳入可选请求指纹
`review_context_sha256`；旧判断不是新证据，旧候选结论不当作当前候选事实。无此参数时行为与
旧版本一致。CONSULT 可复用 REVIEW findings/演进与执行反馈识别共同根因，但不替代首次 PARTIAL
强制 CONSULT，也不输出第二个裁定。**V12.0.0** 起此衔接有可直接引用的命令入口：
`consult --prior-review <有效 REVIEW 记录>` 由工具抽取最小参考投影（含候选关系、findings/
根因聚合/`next_step`/处置/轮次链）并注入提示词，无需重写全文材料；旧判断仍不是本轮新证据，
类型与证据边界保持不变。REVIEW 终端/Markdown 也完整呈现 `next_step`、`root_cause_analysis`、
`must_fix` 与非阻断建议；无效裁定不以正常建议展示。

裁定九项（schema `copilot-sol-final-review/v2`）：`status`（`pass` / `partial` / `blocked`）；
`review_scope`；`history`（resolved/open/unverifiable/reopened，reopened 须带新证据）；
`candidate`；`criteria`；`findings`（`kind`=`defect|evidence_gap|process|improvement|limitation`，
`severity`=`blocking|major|minor|info`，可选 `scope`）；可选 `root_cause_analysis` 与
`next_step`；`must_fix`；`recommendations`；`not_verified`；
`residual_risks`；`MODEL_IDENTITY`。只有 `defect` / `evidence_gap` 的 blocking/major 会把 PASS
降为 PARTIAL 或支持 BLOCKED；`process` / `improvement` / `limitation`、minor/info 与
`recommendations` 不阻止 PASS。PARTIAL 必须有可执行 `must_fix`。工具单向硬化（只降不升）：
条件漏项/重复/清单外/无依据、任一模型或调用方条件非 met、存在 blocking/major 的 defect 或
evidence gap → partial；`owner=tool` 条件由工具核销，模型自报存 `model_status` 不参与裁定；
`owner=executor` 声明 met 必须带调用方依据，模型文本不能冒充执行者依据。身份与响应有效性
按 V11.14.0 语义区分：`requested_model` / `actual_model` / `fallback_used` 如实保留；
**授权备用模型**（第一级 `gpt-6.3-astra`、第二级 `gpt-6.2-sol`）成功接管
（`fallback_used=true`、`actual_model` 为首级/次级授权备用回显、`fallback_tier` 与
`model_attempt_order` 可核对）、且上游身份、原始响应与候选绑定核实通过时，
`identity_valid=true` / `response_valid=true` / `ruling_valid=true`，是有效裁定
（不冒充主模型）；只有实际模型身份无法核实、不属于授权配置、越序/缺证据的回退、
请求响应关联错误、原始响应损坏/不完整、候选绑定不一致、必要条件不满足或上游失败无有效响应
时才算无效。真正无效时 `ruling_valid=false`，不得当作有效裁定。旧候选 PASS 不沿用；候选变化
**不自动等于必须再次 REVIEW**，按触及行为、依赖、配置与强制条件判断验证范围。PASS 不产生
任何交付授权。

**PASS 后默认停止（V11.14.0）**：Blocking/Major 按实际风险处理；Minor/Improvement 原则上
记录为可选、不自动纳入当前任务；得到有效 PASS 后默认停止，不为追求完美继续修改。只有用户
明确要求复核、出现重大新风险或候选实质变化（全局 §4.4），才重开评审；普通候选变化后重新判断原 PASS 的
适用范围与需重验部分。

未发起 REVIEW 时，ZCode 只能报告自身的工程结果状态 `PASS`、`PARTIAL` 或 `BLOCKED`；不得把
工程自评写成 Copilot 裁定，也不得虚构 Copilot 评审。

## 5. 模型身份与调用纪律

- **有序三级模型路由（V12.1.0）**：默认主模型 `gpt-6.3-astra-medium`（`reasoning.effort=medium`）；
  第一备用 `gpt-6.3-astra`（`medium`）；第二备用 `gpt-6.2-sol`（`high`）。前一级发生可明确
  归因的模型级/传输级故障时才按顺序调用下一级，每级最多一次，任一级成功且通过身份/响应/绑定
  核实即停止；业务判断为 PARTIAL、评审不通过、证据不足等有效回复不是故障，不触发回退。
  两级备用都是正式授权来源，成功接管且核实通过时结果有效（不因 `fallback_used=true` 自动无效、
  不冒充主模型，字段与尝试序列如实透明），不得因此默认重调主模型。CPA 已确认
  `gpt-6.3-astra-medium` 是 `gpt-6.3-astra` 的别名，上游可能回显 canonical 名
  `gpt-6.3-astra`；只接受严格白名单别名，其他不一致仍拒绝。`copilot-sol-*`、脚本名、
  `COPILOT_SOL_*` 与 `.copilot-sol/` 是保留的兼容接口。
- **调用成本授权 ≠ 对外传输授权**：材料只限任务必需且不超出数据边界（不含凭据、无关隐私、
  其他项目资料）；**超出边界须另行取得**用户授权。要求零外发/零写入时不发起受限调用，改为
  本地分析，并如实记录未发送原因。
- 每次正式调用核验 `requested_model` / `actual_model` / `fallback_used` / `fallback_tier` /
  `model_attempt_order` / `identity_valid` / `response_valid` / `ruling_valid` 与原始结果，依据
  上游回显而非配置名或自述：主模型直接成功要求未 fallback 且回显为请求模型或其严格白名单
  canonical 别名；授权 fallback 成功要求请求为主模型、实际为对应级授权备用模型且尝试记录
  可证主模型/前序备用失败与当前备用成功；未授权模型、越序/无尝试证据的回退、身份无法核实、
  响应损坏或关联错误即无效。推理强度按模型钉死：`gpt-6.3-astra-medium` 与 `gpt-6.3-astra`
  使用 `medium`，`gpt-6.2-sol` 保持 `high`；均显式 `mode=standard`，不自动升档或依赖默认值。
  记录区分 `request` / `request+echo`，回显不等于上游算力验证；V11.18.0 前的历史 `high`
  记录保留原样并可继续 `verify`，新旧请求指纹不同、不复用。
- 原始回复全文与 `sha256` 必须落盘；journal 先于解析（`in_flight`/`response_lost` 时退出码 9，
  不自动重发）。失败如实记录 `ok=false`、无 verdict，保留已收原文与逐次尝试。
- journal 只有“确实不存在”才允许新调用：损坏/截断/不可读/归属不明/`completed` 但记录缺失
  一律失败关闭（退出码 9，`--force` 也不放行，不删除、不覆盖该文件），诊断原因一并打印；
  发送前状态未可靠持久化（文件/目录 fsync 失败）则退出 7、不进入网络；同一 `request_key`
  用 `flock` 串行化，拿不到锁退出 9、不等待。
- **V14.0.0 效率与调用性能**：保留 v13 架构与全部不变量，只做定点优化——总等待预算
  `--total-timeout`（默认 510s）与 `wait_budget`；提示词/输出契约去重、反馈块未决字段优先与
  锚点去重、定向 REVIEW 已验证 resolved 才压缩；`preflight` 非阻断 `sufficiency_guidance`；
  统计来源/CPA 窗口/失败回退/逻辑重复归因修正。细节与限制见 `references/runtime.md`、
  `references/consult.md`、`references/final-review.md`。
- **V13.0.0 架构与统一核验**：调用/核验/提示词/路由/投影按职责拆为 `scripts/copilot_*.py` 模块，
  `sol_call.py` 仍是唯一网络与凭据入口并保留兼容符号；`context/question` 首尾空白在 CLI 与
  传输层统一规范化后进入指纹与记录；缓存复用、正式输出、父记录继承、partial 绑定与 `verify`
  统一经 `verify_record` / `decide_record_use` 判定；回退派生字段与尝试链按版本闭合校验，
  失败证据单独审计但永不作正式结论消费；提示词模型中性、消除重复输出模板；记录带
  `runtime_modules` 全分发模块清单摘要、入口归属/摘要约束与调用期间稳定性标记（历史记录
  按版本兼容）。
- 不新增/切换 Provider，不改路由与凭据，不伪造调用或裁定。实现细节见 `references/runtime.md`。

## 6. 候选与证据失效

旧 PASS 不随新 Commit、新 APK 或实质改动延续。候选变化按影响判断：不触及已审行为、依赖、
配置与强制条件时可复用有效证据；触及关键行为、架构、安全或原审假设时旧裁定失效。`verify`
按记录中的候选重新采集（Git / APK / 显式文件），报告 `candidate-changed` /
`materials-changed` / `live:*` / 调用期间漂移与混合态，并重放原文核对 verdict、criteria、
身份与绑定；手工改记录会被判无效。REVIEW 调用期间冻结候选：调用前固定候选 SHA（journal
`candidate_freeze`），返回后核对并记录 `start_verified` / `end_verified` / `drift` /
`end_candidate_sha256`；期间候选漂移保留 `ruling_valid=false`，不得用漂移期间无效裁定放行，
不新增常驻监控或自动中断。中断留下的 `in_flight`/`indeterminate` journal 可用只读
`verify --journal <journal.json>` 对账：输出 request_key、原发送时间、请求/候选摘要与
`success`/`failure`/`UNKNOWN` 分类，保留 UNKNOWN、不改写原 journal、不自动重发，自动重发次数为 0。
未验证事项标 `NOT_VERIFIED`，未实现不得宣称已实现。

## 7. 命令速查

```bash
# 候选身份（Git / APK / 额外证据文件）
python3 scripts/copilot_sol.py evidence --workspace . --apk app.apk --out .copilot-sol/candidate.json

# 咨询（材料直接复用工作回报；问题必填）
python3 scripts/copilot_sol.py consult --materials report.md --question "根因为何未定位？" --out .copilot-sol
python3 scripts/copilot_sol.py consult --materials site.md --question "两个方案怎么选？" \
    --problem-type option_choice --out .copilot-sol

# 执行反馈：把真实结果与上一轮判断关联，请求修订（可附有效 REVIEW 参考）
python3 scripts/copilot_sol.py consult --materials now.md --question "上一轮判断还成立吗？" \
    --prior-consult .copilot-sol/consult-*.json --feedback exec-result.md --out .copilot-sol
python3 scripts/copilot_sol.py consult --materials now.md --question "REVIEW 后应如何重构路线？" \
    --prior-review .copilot-sol/review-*.json --out .copilot-sol

# 视觉判断：每张图必须有场景说明；--visual 声明没有图就拒绝发送
python3 scripts/copilot_sol.py consult --materials site.md --question "这个页面有什么可见问题？" \
    --image shots/home.png --image-note "首页-正常状态" --visual --out .copilot-sol
python3 scripts/copilot_sol.py review --materials review.md \
    --candidate .copilot-sol/candidate.json --criteria criteria.json \
    --image-auto --out .copilot-sol
# 确实只能纯文字：显式降级并记录原因（不算视觉评审）
python3 scripts/copilot_sol.py consult --materials site.md --question "..." \
    --visual --allow-text-visual --reason "现场无可用截图" --out .copilot-sol

# 最终裁定（可选；先跑 preflight；必须带候选；条件按任务提供）
python3 scripts/copilot_sol.py preflight --materials review.md \
    --candidate .copilot-sol/candidate.json --criteria criteria.json \
    [--prior-review .copilot-sol/review-*.json] [--finding-disposition disp.json]
python3 scripts/copilot_sol.py review --materials review.md \
    --candidate .copilot-sol/candidate.json --criteria criteria.json \
    [--prior-review .copilot-sol/review-*.json] [--finding-disposition disp.json] \
    --out .copilot-sol

# 条件 / 记录核验 / 配置自检（均不联网）
python3 scripts/copilot_sol.py criteria [--contract v113] [--file criteria.json --json]
python3 scripts/copilot_sol.py verify --record .copilot-sol/review-*.json
python3 scripts/copilot_sol.py verify --journal .copilot-sol/journal/<key>.json
python3 scripts/copilot_sol.py doctor
```

退出码：`0` 有效；`2` 参数/模型/前置校验失败；`9` 记录、身份、journal 或裁定无效。
`--criteria` 接受 `original`（历史 C1–C10）、`v113`（V11.3.0 合同）或任务书条件文件；只有
显式选择历史合同时才逐字校验正文。

## 8. 持久化

产物写入 Git 忽略的 `.copilot-sol/`：调用记录 `<name>.json/.md`（原始回复、身份回显、尝试、
耗时、摘要、`reply_source`；失败也落 `ok=false` 且无 verdict；写入用排他创建 `O_EXCL`，
自动命名冲突递增后缀、显式同名拒绝覆盖，写入失败退出 7 且不标 journal completed）；
`journal/<request_key前32位>.json`（发送前登记请求指纹、候选/材料摘要、模型、逐次尝试与
已收原文，阻止中断后盲重发；同键 `flock` 串行化、唯一临时文件 + fsync + 目录 fsync 原子落盘；
旧 journal 按内容复制留档；REVIEW 另存 `candidate_freeze`）。
成功与失败记录均带 `runtime_source`（`installed_runtime` / `workspace_source` /
`test_fixture`）与 `runtime_script_sha256`（实际执行脚本字节 SHA-256，不保存绝对路径）；
同一版本不同脚本可区分，历史记录无这两个字段仍兼容复核。
`request_inputs` 存请求摘要而不抄材料正文，可选含 `problem_type`、`feedback_sha256`、
`reasoning_effort`（V11.18.0 起纳入请求指纹，避免历史 high 请求被 medium 调用错误复用）与
`review_context_sha256`（V11.19.0，REVIEW 带 `--prior-review` 时纳入请求指纹；不带时旧指纹
不变）；REVIEW 记录可选保存 `review_context` 压缩上下文与摘要，`verify` 会核验摘要与候选绑定；
带反馈/关联 REVIEW 的 CONSULT 记录另有 `feedback`（父记录 `request_key`/`reply_sha256`、
反馈摘要、`has_prior_review`、`prior_review_sha256`、文件引用）、压缩投影
`consult_prior_review`（`copilot-consult-prior-review/v2`）与 `feedback_binding`
（`copilot-consult-feedback-binding/v1`），不复制父记录或反馈原文；
`request_inputs` 还含可选 `feedback_binding_sha256`。`verify` 核验投影字段完整性/来源定位/
候选关系/摘要、目标锚点来源与增量、反馈绑定与请求指纹；REVIEW 记录还从原文完整重放
summary/findings/must_fix/root_cause_analysis/next_step 等结果字段防改写（缺失字段/别名冲突拒绝）。历史记录逐字保留，`verify` 按实际 schema 重放。

合同与沿革：`references/conditions.md`（历史 C1–C10、V113、H1）、`references/history.md`
（只作追溯）、`docs/DECISIONS.md`（长期决策）、仓库 `docs/STATUS.md`（当前现场，仅源码仓库提供、不随运行时下发）。
