# CONSULT 现场咨询协议

CONSULT 是 Copilot 在任意工程阶段提供的一次认知咨询。它解决**问题**，不是审批节点，
不改变执行主体，不产生授权。

接口兼容基线（历史字段适配）：ChatGPT 自定义指令 V6.0 / ZCode 全局规范 V11.1.0。当前触发、
免调与工程状态以用户级 `AGENTS.md` 当前规则与 ChatGPT 当前自定义指令为准；Copilot 不为有效请求另设风险门槛或人工审批，
也不监控 ZCode、不注册 Hook、不做后台巡检。

## 1. 定位

- **不是门禁**：不存在「先 CONSULT 才能继续」的规则；发起不阻断其他授权内工程工作，也不免除已触发的任务义务。
- **不自动触发 FINAL REVIEW**：咨询结束后按 ZCode 自身的验证结果继续推进；只有出现新的
  重大风险或明确的独立审查需求时，才考虑另行发起 REVIEW。CONSULT 与 FINAL REVIEW 是两项
  独立能力，不建立强制关联。
- **不是决策**：Copilot 给判断与建议，ZCode 核实后自行决定采纳、部分采纳或拒绝；重大不采纳
  需要在交付说明里写理由。
- **不是证据**：Copilot 没有工具，它读到的是 ZCode 提供的材料。Copilot 说「已读代码」
  不代表代码真的被读过；CONSULT 结论不能当作测试、构建或真机运行证据。
- **不是终点**：CONSULT 不产生任务状态，不登记 Finding 台账，不阻断其他授权内工程工作，也不免除已触发的任务义务。
- **CHALLENGE 是工作方式**：需要技术挑战时（隐含假设、证据缺口、边界条件、副作用、反向
  论证、更简单的替代），在 `--question` 中明确要求即可。它复用同一次 CONSULT、同一个
  `challenges` 字段，不新增调用类型、审批阶段或门禁。
- **调用成本不等于对外传输授权**：材料只限任务必需且不超出任务数据边界（不含凭据、无关隐私、
  其他项目资料）；超出边界须另行取得用户授权。用户或合同限制外发、要求零写入时不发起调用，
  改为本地分析，并按允许的回报通道说明未发送原因。

## 2. 何时发起

触发、免调与工程状态以用户级全局 `AGENTS.md` 当前规则为唯一权威；本文件只列入口与非触发边界，不另设门槛，不扩大/缩小强制项。Copilot 不监控 ZCode、不注册 Hook、不做后台巡检；有效请求不另设风险或人工审批门槛。

### 2.1 强制 CONSULT（五类独立）

任一满足即须真实发起，不设认知收益门槛：

1. **首次真实工程 PARTIAL**：首次确认即发起并绑定事件，判定只看工程状态与验收条件，**不看来源**（自主调查、测试、REVIEW、CONSULT、用户反馈均可）；REVIEW / 产品验收**自身范围**的 PARTIAL 不构成真实工程 PARTIAL；其中指出的真实工程缺口由 ZCode 按全局 §4.1–§4.3 独立判定，仅首次实际进入工程 PARTIAL 时绑定事件；直接 BLOCKED 不虚构 PARTIAL，其他四类强制触发独立判断，已产生的义务不因后续状态变化消失。原因明确、易修或**既往**咨询均不免；不等材料齐/批准/不推迟；不受普通去重规则拦截，既往结论不能替代；仅此事件强制一次（不等于全任务只咨询一次）。`--partial-event` 绑定、唯一性、失败重试与对账协议见 SKILL.md §2、§3.5。
2. **复杂根因；架构设计/重大技术取舍；重大技术风险或实质性技术判断分歧；用户明确要求独立技术咨询**。完整判据、反例与重大风险处置以全局规则为准。

### 2.2 按需与不触发

**按需咨询**：五类外，仅当存在未解决具体认知问题且独立咨询可能改变下一步行动或减少返工时发起；普通任务不要求先咨询。现场证据可直接解决则本地处理；ChatGPT 自主建议与一般工程授权不等于用户明确要求。

**不加载/不触发（仅限未命中五类强制、无用户明确要求且无按需价值时）**：普通开发、普通 Bug 修复、根因明确的 Bug 修复、常规 UI、布局和交互调整、常规重构、有明确排查路径的性能优化、根因已经明确的测试失败；不得仅仅因为任务规模较大、仅仅因为任务比较复杂、仅仅因为命中某个工程关键词或仅仅因为进入某个任务阶段而触发；只是提及 Copilot/SOL 或复述历史也不触发。低风险文案、常规小修、纯事实查询（直接用工具查）也不需要 CONSULT。命中强制项、用户明确要求或有效转达时，即使属于上述任务也按相应入口执行，不由负例拦截。

**去重与失败**：按需追加时，同一问题、同一证据、同一阻塞状态不重复咨询；出现新的实质性证据、根因变化或新的关键阻塞才允许重新发起。强制义务按全局 §4.3 独立记录触发事实，既往调用不抵首次 PARTIAL 或新用户明确要求，同一已履行事件不重复、同一持续风险/证据未变化不重发；未决传输、绑定唯一性、有效缓存与外发授权仍按协议处理。语义重复由 ZCode 判断：排版、段序、字段名或非实质措辞变化不构成新证据（请求指纹见 §6，只决定请求身份与缓存匹配）。强制情形不受普通去重规则拦截，但仍须满足 journal、身份、材料与外发授权检查。CONSULT 不自动触发 FINAL REVIEW。调用失败或模型身份无法核验时如实记录，不伪造成功，继续其他已授权工作。

## 3. 材料：最小上下文即可启动

**材料不为「完整」而准备，只为「能判断」而准备。** 首次真实 PARTIAL 出现时，只要已有原始
目标、当前主要问题、不可违反的约束、已知事实或证据、已尝试方案及结果（如有）以及希望判断
的核心问题，就应立即发起，缺失信息标 `NOT_VERIFIED`。一次 CONSULT 应尽量集中完成：目标与
关键矛盾、规则冲突、重要假设、根因与反例、风险、必修与非阻塞建议、决定性证据缺口、优先
方案与定向调查请求，以及什么情况下才值得再次咨询。

**禁止为 CONSULT 重建材料包**：不重扫全仓、不重建任务档案、不重复截图、不重复跑已有有效
测试、不重排日志或报告、不为固定格式重复生成文件；REVIEW 的四小节准入不适用于 CONSULT。
已有工作回报整段复用，只定向补真正影响判断的最少内容。后续咨询只写增量证据与状态变化。

六段结构（历史 V5.4 的 CONSULT_REQUEST；V6.0 下不是强制报告模板）仅作可选参考：ZCode 的
工作回报已覆盖大部分内容，与问题无关的段可以省略，缺失的关键事实标 `NOT_VERIFIED`，不为
凑段编造。

| 段 | 内容 | 可复用的 REPORT |
|---|---|---|
| TASK | 任务与当前迭代：目标、完成条件编号（可只写原始目标） | TASK / RESULT |
| QUESTION | 需要 Copilot 判断的具体问题 | 必填（`--question` 或材料小节） |
| CONTEXT | 现场状态、候选身份（如有）、已尝试方案及结果、关键代码/日志/测试证据 | CANDIDATE / CHANGES / VERIFICATION |
| CURRENT_HYPOTHESIS | ZCode 当前根因判断或方案倾向及依据 | RESULT / REMAINING |
| CONSTRAINTS | 授权、范围、接口与不可违反的边界 | SCOPE 与「不授权」部分 |
| EXPECTED_OUTPUT | 希望得到的判断、方案比较或下一步 | NEXT_STEP |

```markdown
## 原始目标与完成条件（TASK）
- 目标：<用户原话>
- C1 <条件>：当前状态 met / not_met / unverified
- 授权范围：允许 / 禁止的动作

## 当前状态与候选身份（CONTEXT）
- 分支 / HEAD / 工作区是否脏
- candidate_sha256：<evidence 命令输出>
- 本轮改动：<文件 → 做了什么>

## 已尝试与结果（CONTEXT）
1. `<命令>` → <输出摘要/报错原文>（失败）
2. `<命令>` → <结果>（部分成功）

## 证据（CONTEXT）
- 代码片段（含路径与行号）
- 日志片段（含时间戳）
- 测试：`<命令>`，结果 N passed / M failed
- 构建/运行/真机：产物、SHA-256、设备型号

## 当前假设（CURRENT_HYPOTHESIS）
- 我认为根因是 …，依据是 …；尚不确定的是 …

## 问题、约束与风险（CONSTRAINTS）
- 卡点：<一句话>
- 约束：<不能改的东西、时间/环境限制>
- 已知风险：<>

## 需要 Copilot 判断的事项（QUESTION / EXPECTED_OUTPUT）
1. <具体问题一>
2. <具体问题二>
```

命令行：

```bash
python3 scripts/copilot_sol.py consult \
    --materials site.md \
    --question "根因是 A 还是 B？下一步先做什么？" \
    --candidate .copilot-sol/candidate.json \
    --context "原始目标：..." \
    --out .copilot-sol
```

`--materials` 可重复，按顺序拼进材料；`-` 表示从 stdin 读取。空材料直接拒绝（退出码 2），
不会用模板拼出来的提示词冒充「有材料」。

**判断事项必填**：`--question` 与材料小节二选一。材料里的小节名认「本次问题 / 需要判断的事项 /
需要 Copilot 判断的事项 / 需要解决的具体问题 / 判断事项 / 待判断问题 / QUESTION」，编号、
空格与「SOL」字样不影响识别（旧材料兼容）。两者都没有时命令以 `cognition_question_missing`
（退出码 2）拒绝发送
——没有明确题目的咨询，结论无从核对。

### 视觉问题必须有真实像素

问题或 `--context` 里同时出现视觉对象（界面、截图、布局、配色…）与判断动作（评审、是否、对比…）
时，`consult` 在**发送前**要求至少一张图片：

```bash
# 直接给图
python3 scripts/copilot_sol.py consult --materials m.md \
    --image shot.png --image-note "首页" --question "评审这个界面是否合格？"

# 让工具从材料中的真实图片路径自动附加（最多 6 张）
python3 scripts/copilot_sol.py consult --materials m.md --image-auto \
    --question "评审这个界面是否合格？"

# 确需文字咨询：显式降级并给理由（记录 visual_review.satisfied=false）
python3 scripts/copilot_sol.py consult --materials m.md \
    --allow-text-visual --reason "只有文字材料，先问论证链" \
    --question "评审这个界面的方向是否成立？"
```

没有图片、又没有显式降级时，命令以 `cognition_visual_images_required`（退出码 2）拒绝调用，
不产生任何记录。`--reason` 单独出现不生效，必须与 `--allow-text-visual` 同时给。

`--visual` 可显式声明本次是视觉判断，即使问题文本没被自动识别也按视觉口径要求图片。每张
附带的图片都必须有场景说明（`--image-note`，`cognition_image_scene_required`）；`--image-auto`
自动发现的图片以材料中该路径所在行文字作为场景说明。

**场景说明真正进入模型输入**：图片存在时 `input_text` 末尾追加「图片清单」（图号、文件名、
场景说明、格式/尺寸、sha256 前缀），随后按同一顺序附 `input_image` 块。清单不是本地审计字段，
模型能看到它并据此区分页面与状态；提示词要求：引用图片必须写明图号，多图/多页对应到具体
页面，指出可观察特征/位置/状态，区分观察与推断，看不清或被裁切/压缩无法判断时写「无法判断」
/ `NOT VERIFIED`，不得按文件名推断画面。

**视觉证据四层边界（O9/V11.15.0）**：记录 `visual_review.boundaries`（准入时）与成功带图
记录的 `visual_evidence_boundaries` 分开标记：

1. `image_integrity`：文件字节已读取并登记 SHA-256；
2. `image_delivery`：请求体附着图片且上游接受（不等于模型理解）；
3. `visual_understanding`：模型具体视觉判断，工具不能证实，恒为 `NOT VERIFIED` /
   `understanding_verified=false`；
4. `product_acceptance`：实际产品/业务验收，本工具不评价（`NOT EVALUATED`），模型视觉判断
   不得直接升级为产品 PASS。

**成功调用不等于视觉理解**：记录里 `visual_understanding` 只说明「上游接受带图请求并返回回复」，
`understanding_verified` 恒为 false。要证明模型真读了像素，必须让模型指出可由原图核实的具体
特征（可见文本、按钮、页面状态、布局位置），再由调用方对照原图/实际渲染/用户验收独立核对；
无独立验证证据时保留 `NOT VERIFIED`，不能用图片 SHA、HTTP 200 或 `received_by_model` 代替。

### 执行反馈增量（可选，11.11.0）

判断需要被真实执行结果检验。ZCode 执行后可以用同一条 CONSULT 路径把结果回传，不需要另建
会话或第二套状态：

```bash
python3 scripts/copilot_sol.py consult \
    --materials now.md --question "上一轮判断还成立吗？" \
    --prior-consult .copilot-sol/consult-*.json \
    --feedback exec-result.md --out .copilot-sol
```

- `--prior-consult`：父 CONSULT 记录。接受 `mode=CONSULT`、授权模型身份与响应有效且带
  `request_key` / `reply_sha256` 的记录；**授权备用模型 fallback 成功接管且核实通过的记录
  （`fallback_used=true`、`actual_model=gpt-6.2-sol`、`identity_valid=true`、
  `response_valid=true`）同样有效**，可进入父摘要与执行反馈修订。历史无 `response_valid`
  的旧记录按旧口径复核；REVIEW 记录或真正无效记录在发送前拒绝
  （`cognition_prior_consult_invalid`）。工具压缩为最小摘要（`assessment` /
  `root_cause` / `recommendation` / `solution` / `next_actions` / `risks` / `evidence_gaps`），
  不复制原文。
- **父摘要限额**：V14.0.0 起优先纳入 `assessment → recommendation → evidence_gaps →
  user_decision → challenges → next_actions → root_cause → solution → risks → discoveries`
  （`goal_*` 锚点/增量由目标连续性机制单独处理），确保未决缺口、用户决定与已证伪假设
  不被长根因/方案挤出；单字段 900 字符、单项 240 字符、总量 4,000 字符封顶；
  截断/跳过字段在记录计量与提示词里显式标注，完整父记录仍按 `request_key` 本地追溯。父记录
  版本可能早于当前候选，提示词固定提示「只证明当时判断，不证明适用于当前候选」。
  `next_actions` 去掉重复项，`调查[...]` 条目确定性排到前部，并在超限截断时保留条目尾部
  （完成信号），避免未解决调查请求被普通长建议挤出预算。
- `--feedback`：ZCode 的真实执行结果、变化点与新证据，按 EXECUTED / REPORTED / INFERENCE /
  ASSUMPTION / NOT_VERIFIED 标注；上限 60,000 字符，超限拒绝发送。
- 组成顺序是「执行反馈 → 上一轮判断」，上一轮结论明确标注为「判断，不是新证据」；回复要求
  内部逐项核对旧判断、对外只报**决策增量**：`challenges` 只列被新证据推翻、实质修订或置信度
  显著变化的判断（带依据），仍成立的合并成一句；`root_cause` 只写仍开放问题；`solution` 只给
  现在要执行的单元，`next_actions` 只写尚未执行的动作（父记录中未执行的动作与仍开放的验收、
  边界验证仍要列入）；只对仍开放的判断写 falsifier；证据不足
  写 `evidence_gaps`。不把父记录重新展开成全文。
V14.0.0 起反馈块修订要求压缩为单一简洁清单（保留仍成立/被推翻/决策增量、已完成不重写、
未执行动作保留、falsifier、证据适用性、路线/目标连续性、无效路线与用户介入门槛等全部约束），
且当执行反馈已包含目标锚点全文时提示词不再重复展开锚点；`build_prompt` 的 CONSULT/REVIEW
输出契约只展开一次，提示词与契约中的重复散文要求去掉，字段类型/schema/解析不变。
- 反馈摘要（`feedback.sha256`）进入 `request_key` 与 journal 对账；记录另存 `feedback`
  元数据（父记录 `request_key`/`reply_sha256`、反馈文件引用、反馈原文 SHA-256），不复制原文。
- FINAL REVIEW 不接受反馈参数（`cognition_feedback_not_consult`）：评审对象是确定候选与
  条件，不是可迭代的认知线程。

## 4. 合格答复的判据（CONSULT_RESPONSE 核心九项 + 方案/发现扩展 + 按需类型）

11.5.0 起，新调用按保留的 CONSULT_RESPONSE 九项校验（`copilot-sol-consult/v2`；历史字段与
V5.4 一致）：
`assessment` / `root_cause` / `challenges` / `options` / `recommendation` / `risks` /
`evidence_gaps` / `next_actions` / `user_decision`。`assessment` / `root_cause` /
`recommendation` 必须是单个字符串（多个根因合并写入同一字符串，按优先级编号或分号表达），
`challenges` / `options` / `solution` / `discoveries` / `risks` / `evidence_gaps` /
`next_actions` / `user_decision` 必须是字符串数组；可选字段无内容时可省略，仅字符串数组字段
可给空数组，标量字段提供时必须是单个字符串；类型不符（含标量字段给数组）拒绝消费，不放宽
解析严格性。
11.10.0 起增加两个**向后兼容的可选字段**
（不改变 schema 名与必填规则，旧回复仍可解析、旧记录仍可重放）：
`solution`（按优先级排序的可执行方案单元）与 `discoveries`（主动发现）。默认是**通用咨询**
（`problem_type=general`）：工具不按关键词给问题分类，也不由关键词推导「要不要比较」；
模型按实际问题组织回答，工具只强制本类型必要字段。

**方案单元与主动发现的要求**（这是“顾问”与“问题清单”的分界）：

- `recommendation` 只给推荐方向与理由；`solution` 给可执行内容。每个单元写成
  `P0/P1/P2｜动作｜机制或目标｜边界与不做什么｜验收信号｜失败时怎么办`。P0 = 不解决不能继续，
  P1 = 本轮应做，P2 = 可后置。优先最小充分改动，不借机扩大范围。
- `discoveries` 只写材料范围内能支撑、且材料没有问但会影响目标/验收/风险的问题，最多 3 条，
  每条带依据与建议动作。不得猜测未提供的代码、运行结果或用户意图，也不得把「材料没写」
  本身当成问题；没有就省略。
- 这两项都是可选：没有方案或没有值得主动提出的问题就留空，不为显示主动性编造内容。

`assessment`（独立判断）与 `next_actions`（下一步）是所有类型的必填项；缺少即拒绝消费
（`cognition_consult_incomplete`），原文仍进失败记录。只有调用方**显式指定类型**时才追加
该类型的必要字段（下表是与代码 `CONSULT_V5_REQUIRED` 同源的权威定义；`SKILL.md` §3.4 只作
摘要）：

| 类型 | 必填字段 | 说明 |
|---|---|---|
| `general`（默认） | `assessment`、`next_actions` | 通用咨询；其余字段按需 |
| `root_cause` 根因分析 | `assessment`、`root_cause`、`next_actions` | 根因无法判断时写「材料不足以判断根因」，且 `evidence_gaps` 必须说明缺什么证据 |
| `option_choice` 方案选择 | `assessment`、`options`（≥2）、`recommendation`、`next_actions` | 唯一以比较为前提的类型 |
| `architecture` 架构问题 | `assessment`、`recommendation`、`risks`、`next_actions` | 不强制备选：单一路线就是合格答复 |
| `security` 安全问题 | `assessment`、`risks`、`next_actions` | 风险、影响范围与缓解措施 |
| `simple` 简单问题 | `assessment`、`next_actions` | 直接结论与明确下一步，不要求备选 |

通用要求（所有类型）：

- 结论区分事实（EXECUTED / 材料中已核对）、执行报告（REPORTED）、推断（INFERENCE）、假设
  （ASSUMPTION）与未知（NOT_VERIFIED）；无法确认的写进 `evidence_gaps`。
- **证据不足应写 `evidence_gaps`**：`assessment` 或 `root_cause` 真的声明「材料不足 / 无法判断 /
  证据不足」却把 `evidence_gaps` 留空时，记录 `quality_hints=["evidence-gaps-absent"]` 作为
  **诊断提示**，不拒收——说「判断不了」而不说缺什么，缺口由 ZCode 在消费时核对补问。不硬拒的
  原因：自由文本关键词无法可靠区分否定用法、带结论的局部保留与真正的未回答，硬拒会误杀。
- **CONSULT 与 REVIEW 衔接（V11.19.0）**：CONSULT 负责问题本质、根因、方案与挑战假设；
  材料若带历史 REVIEW findings、演进或执行反馈，可复用它们识别重复根因、收敛方案方向与
  调查请求，但旧 findings 是判断而非新证据，不重复输出 REVIEW 裁定/第二 verdict。REVIEW
  也不替代首次真实工程 PARTIAL 的强制 CONSULT；本衔接不新增调用类型、不改变任何强制触发
  规则或状态分类。系统性 REVIEW 发现既可经 `--prior-consult`/`--feedback` 进入下一次
  CONSULT，也可由 ZCode 读记录核查。
- **篇幅与问题规模匹配**（V11.1.0，V11.18.0 补充增量输出要求）：不为填满九项扩写，也不复述
  材料原文；先给核心判断与关键依据，只列会影响下一步或验收的内容。有父咨询或执行反馈时
  只报决策增量（仍成立 / 被推翻 / 修订 / 下一步），不重复仍成立的历史判断；复杂问题仍保留
  充分推理，不设机械字数上限。简单问题的合格答复可以很短。
- **不强制备选**：只在确实需要比较方案时才给多条路线；单一路线可行时直接给推荐结论。
  一旦给出 `options` 就至少两项——单项「备选」既不是比较，也无法核对取舍。
  **不得为满足格式编造方案、根因、风险或依据**。
- `next_actions` 必须可执行、可验证，语义与 ChatGPT 的 `NEXT_ACTIONS` 一致；技术取舍由 ZCode
  决定，需用户授权的事项写进 `user_decision`。建议不得改变产品目标、业务规则、完成条件或授权范围。
  没有实际价值的挑战、风险与备选不写，不为形式完整制造内容。
- **定向调查请求（复用 `next_actions`，不新增字段）**：只有现场核实才能判断的缺口，写成
  `调查[P0|P1|P2]｜问题｜所需证据｜会改变的决策｜完成信号`，最多 3 项，按决策影响排序；
  普通下一步保持自由格式。现有证据已足够时不得制造调查请求。这些条目在父摘要中确定性排到
  `next_actions` 前部并保留完成信号尾部；调查项身份是「父记录 `request_key` + 该记录内局部
  编号」，优先级不参与身份，`ADOPTED` 不等于已解决。ZCode 逐项记录 `ADOPTED` / `MODIFIED` /
  `REJECTED` 与实际证据，未解决项在后续反馈中继续保留，已解决项不得无新证据重提。
- **父摘要不是完整待办清单**：普通行动在字段超限时可能被带标记地截断，调查项优先保留；
  需要时按 `request_key` 读取完整父记录。摘要中未出现不等于已完成。
- **采纳留痕**：ZCode 核实后对每条重要建议记录 `ADOPTED` / `MODIFIED` / `REJECTED` 及理由
  与验证结果；GPT 建议不等于工程事实，`ADOPTED` 不等于修复成功，只有实际验证通过才记为已
  验证，拒绝建议保留理由；普通低风险咨询不需繁琐记录，只对重大发现/重要决策/实际工程变化
  保留建议→证据→判断→变化证据→验证结果→问题是否解决的关联；CONSULT 是建议不是审批，也不自动触发 FINAL REVIEW。
- 视觉问题仍必须有真实像素（§3「视觉问题必须有真实像素」），文字材料不得冒充「已看画面」。
- 历史重放只用于复验，不影响新调用：v11.2.1 记录按严格九项契约；v11.3.0 记录按当时的类型化
  契约（含关键词比较判定）；11.3.1 起的记录按通用契约；11.5.0 起按九项契约（历史 V5.4 字段一致）。
  `copilot-sol-consult/v1` 回复仍按原规则解析，v1 字段名（`judgment` / `next_steps` /
  `unverified` 等）只在重放旧记录时出现。记录里的 `problem_type` / `needs_comparison` 与
  原文摘要绑定，`verify` 会从原请求重算；实现细节见 `references/runtime.md`。

## 4.1 V12.0.0：目标连续性、执行反馈与 REVIEW→CONSULT 复用

- **多轮目标连续性**：`--prior-consult` 摘要除既有字段外，也保留 `user_decision` /
  `discoveries` / `challenges`，并从父记录保存的 `context_text` / `question_text` 提取有来源的
  `goal_context` / `question_excerpt`。`goal_context` 在摘要预算中优先保留；普通 `--context`
  只作为本轮增量（不覆盖稳定锚点），只有显式 `--goal-replace` 才替代锚点；记录保存
  `goal_context_source`（`inherited_from_prior`/`current_context`/`explicit_replace`）、
  `goal_increment`、`goal_context_history` 与来源引用，并进入 `feedback_binding` 摘要绑定。
  锚点只代表父轮/调用方声明，不天然等于当前有效授权或验收条件：本轮明确撤销、收紧约束或重定
  目标等最新决定优先；旧锚点与本轮冲突且未消解时，不得继续依赖争议授权，应停止相关动作并请求
  最小核实，缺失信息写入 `evidence_gaps`。未明确归类的本轮增量作为有来源待核实信息保留到下一轮
  （`goal_increment_pending`），不与旧锚点同时宣称有效；`--goal-replace` 显式替代时旧锚点进入
  `goal_context_history` 并清空待续增量历史。`feedback_binding` 直接纳入父 `request_key`/
  `reply_sha256`、目标来源引用、目标历史与增量/替代历史摘要，`verify` 检查引用存在性、来源与历史
  语义；错误类型的反馈/投影/来源对象返回结构问题而非异常。不递归拼接完整历史，不建立会话状态
  或第二任务库。
- **反馈闭环**：执行反馈按「已执行什么、调整/拒绝了什么及理由、实际结果、原预期是否成立、
  新增证据、原问题是否真正解决、剩余验收缺口、需要的新判断」提交；反馈块先于旧判断发送，
  旧判断标为判断不是新证据。`ADOPTED` 不等于已解决；命令成功不等于目标达成；测试通过不等于
  产品目标达成；GPT 建议不等于现场事实。父记录中已完成项不再要求重做，已失败路线无新证据不
  重复推荐；局部问题解决后回到原始目标核对剩余验收缺口。无新结果、同一问题同一证据不重复
  咨询；不设机械调用次数上限。
- **无效路线识别**：同类表面缺陷反复出现、局部修复引出邻接缺陷、多轮无实质进展、复杂度持续
  增长、局部测试通过但目标未达、新证据否定设计假设、系统性边界缺陷或路线被证伪时，应基于
  证据重判继续/局部修复/定向调查/改设计/换路线/删复杂度/收窄边界/拆分/停止或用户决定；不以
  固定失败次数为门槛，不为绕开困难降低原验收条件。
- **REVIEW→CONSULT 最小复用**：`consult --prior-review <有效 REVIEW 记录>` 通过
  `build_consult_prior_review` 构建 `copilot-consult-prior-review/v2` 有界投影，复用既有
  `extract_prior_review` / `record_problem` 校验，不重写全部材料。投影保留来源身份/verdict/
  候选与材料摘要、候选关系（same/new/unknown）、review_scope、findings（含 kind/severity/
  scope/evidence/impact/suggestion/release_conditions）、history、root_cause_analysis、
  next_step、must_fix、recommendations、not_verified、residual_risks、review_context 中已有
  处置与轮次链，并带稳定 `sha256`。投影同时保存逐字段 `projection` 计量
  （`copilot-consult-prior-review-projection/v1`：original/kept/omitted/truncated、
  critical_omitted_ids/omitted_sample_ids、来源定位）与整体 complete/has_omissions/
  has_truncations、关键未决项与未记录处置项；关键未决 findings/已 reopened 轮次/未解决根因优先保留，
  通用列表省略明确披露且不被误标为关键项。提示词明确声明：它是旧判断、不是本轮新证据、不是父
  CONSULT、不替代本轮独立判断、不豁免首次真实工程 PARTIAL 的强制 CONSULT；当前材料与它冲突
  以当前材料为准。投影保存进记录 `consult_prior_review`，其来源定位与摘要、目标锚点/增量与
  反馈块共同进入 `feedback_binding` 摘要及请求指纹；`verify` 校验投影字段/完整性/来源定位、
  当前候选、目标绑定与指纹。`extract_prior_review` 的 `summary`/`next_step` 保留原始与保留长度，
  `build_consult_prior_review` 对二者单独计量并影响整体完整性；处置归一化在首次裁剪时记录
  `truncated_fields`/`original_lengths`，投影合并该元数据但只在正文外披露，不覆盖首次原始长度。
  旧 v1 投影只读兼容，新调用要求 v2。REVIEW 记录仍被 `--prior-consult` 拒绝；REVIEW 也不接受
  `consult_prior_review`，不新增第三调用模式。

## 5. 退化情形

| 现象 | 处理 |
|---|---|
| 答复只复述材料，没给下一步 | 补一句「请给出可执行的下一步与验证方法」再问一次 |
| 答复要求读文件/跑命令 | 说明 Copilot 零工具，把材料补上 |
| 答复明显基于错误前提 | 指出前提错误、补证据，重新提问 |
| 两次同类提问结论矛盾 | 先核对两次材料的差异；以材料更完整、时间更近的一次为准，并在报告中说明，不自动再问 |
| 调用失败（超时/5xx/认证） | 如实记录；先核对 journal 与已保全原文，确认没有有效结果且确有必要时才显式重试，不自动重发；不把失败当结论 |

## 6. 复用与收敛

**非强制追加调用前必须自问五件事**（任一不能明确回答，就复用已有判断）；五类强制 CONSULT 与新用户明确要求不以此门槛拒绝，按全局 §4.3 记录触发事实即可：当前问题是否与上一轮
相同；是否仍在解决同一个决策；是否出现实质性新证据；原有判断是否已经足够；新调用是否可能
改变决策或解决问题。

**不自动触发新调用**：普通代码或文案/资源修改、新增或通过/失败的测试结果、候选 SHA 变化、
阶段变化、单纯报告 PARTIAL、按原方案继续修复、同一问题换一种说法。**允许按需追加 CONSULT**：
发现此前未识别的实质新根因；新证据推翻原关键判断；出现新的重大技术、安全或数据完整性风险；
关键业务规则存在无法自行解决的冲突；原方案失效并出现实质技术决策分歧。强制义务不要求额外
认知收益或新证据；同一已履行事件不重复，同一持续风险/证据未变化不重发；正常复杂任务以
1–2 次真实调用为目标（不是硬上限），为凑次数压制必要咨询同样不允许。

**非强制额外调用必须留下可核实理由**：把「新问题是什么、相比上一轮新增了什么、为什么历史结论
不足、希望改变什么决策、为什么不能由 ZCode 自主解决」写入 `--question`（记录保存
`question_text`）；证据与处置细节写 `--feedback`。不新增 CLI 标志或调用类型。强制义务按全局
记录触发事实，不要求虚构理由或新证据；未决传输、绑定唯一性、有效缓存与外发授权仍按协议处理。

- 记录键（`request_key`）= 模式 + `materials_sha256` + `candidate_sha256` + 模型 + 图片摘要 +
  `--context` + `--question` + 条件清单指纹（显式 `--problem-type` 时另含该类型）。任一项变化
  只表示不能机械复用同一请求，**不等于语义上出现了新问题**；是否真的值得重问，按新的实质性
  证据、根因变化或新的关键阻塞判断，排版、段序与非实质措辞不算。
- 同键已有有效记录时默认复用，不重复付费。确需重问必须 `--force --reason "..."`：CLI 在发送
  前检查理由（缺理由退出 2，不落记录、不联网），理由写入记录 `force_reason`；理由要写明变化点，
  「再问一次」不算理由。
- 材料或候选变化只影响旧结论能否沿用；是否重问仍看语义上的新问题与审查价值，不因指纹变化
  自动付费。
- 授权备用模型 fallback 成功接管且身份/响应/绑定核实通过时，结果有效
  （`identity_valid=true` / `response_valid=true` / `ruling_valid=true`），可正常用于决策，
  不因 `fallback_used=true` 自动无效或退出 9，也不冒充主模型：记录与报告如实保留
  `requested_model` / `actual_model` / `fallback_used` 并注明「授权备用模型（fallback）成功
  接管」。真正无效（身份无法核实/未授权、响应损坏、请求响应关联错误等）仍退出 9。
- 每次调用在 `.copilot-sol/journal/` 留调用日志（发送前登记、原文先落盘）。上一次同键调用
  未收敛（或 `completed` 却找不到记录）时再次发送被拒绝（退出码 9）并打印已有原文；确认无
  有效结果后用 `--force --reason "..."` 重试，旧日志按内容复制留档。journal 损坏、截断、
  不可读、非普通文件或归属不符同样按未决失败关闭（退出码 9，`--force` 也不放行），不会被
  当成“没有记录”而自动重发；同键并发用 `flock` 串行化，拿不到锁退出 9；发送前持久化失败
  （文件/目录 fsync）退出 7，不进入传输。状态机、持久化与字段见 `references/runtime.md` §7.1。

## 7. 与设计咨询的关系

当材料包含真实截图、且问题涉及视觉与审美判断时，按 `references/design-review.md` 的两模式
边界处理：没有真实像素不得发起视觉结论，文字材料不得冒充「已看画面」。
