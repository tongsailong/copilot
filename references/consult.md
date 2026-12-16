# CONSULT 现场咨询协议

CONSULT 是 Copilot 在任意工程阶段提供的一次认知咨询。它解决**问题**，不是审批节点，
不改变执行主体，不产生授权。

接口基线：ChatGPT 自定义指令 V6.0 / ZCode 全局规范 V11.1.0。V11.1.0 起「首次确认真实工程
PARTIAL 必须发起 CONSULT」由 ZCode 负责检测与触发；Copilot 不为有效请求另设风险门槛或人工
审批，也不监控 ZCode、不注册 Hook、不做后台巡检。

## 1. 定位

- **不是门禁**：不存在「先 CONSULT 才能继续」的规则；发起与不发起都不影响工程推进。
- **不自动触发 FINAL REVIEW**：咨询结束后按 ZCode 自身的验证结果继续推进；只有出现新的
  重大风险或明确的独立审查需求时，才考虑另行发起 REVIEW。CONSULT 与 FINAL REVIEW 是两项
  独立能力，不建立强制关联。
- **不是决策**：Copilot 给判断与建议，ZCode 核实后自行决定采纳、部分采纳或拒绝；重大不采纳
  需要在交付说明里写理由。
- **不是证据**：Copilot 没有工具，它读到的是 ZCode 提供的材料。Copilot 说「已读代码」
  不代表代码真的被读过；CONSULT 结论不能当作测试、构建或真机运行证据。
- **不是终点**：CONSULT 不产生任务状态，不登记 Finding 台账，不影响任何完成条件。
- **CHALLENGE 是工作方式**：需要技术挑战时（隐含假设、证据缺口、边界条件、副作用、反向
  论证、更简单的替代），在 `--question` 中明确要求即可。它复用同一次 CONSULT、同一个
  `challenges` 字段，不新增调用类型、审批阶段或门禁。
- **调用成本不等于对外传输授权**：材料只限任务必需且不超出任务数据边界（不含凭据、无关隐私、
  其他项目资料）；超出边界须另行取得用户授权。用户或合同限制外发、要求零写入时不发起调用，
  改为本地分析，并按允许的回报通道说明未发送原因。

## 2. 何时发起（按需）

咨询本身是可选的问题解决手段，普通任务不要求先咨询再继续。判断标准只有一条：
**是否存在实质性认知缺口，以及独立咨询是否可能改变当前决策或行动。**

正向条件（满足任一）：

| 条件 | 例子 |
|---|---|
| 用户或 ChatGPT 明确要求 | 「问一下 Copilot」「让 Copilot 看看这个根因」 |
| **首次确认真实工程 PARTIAL**（首次进入 PARTIAL） | ZCode 首次确认当前任务存在实际未满足的工程完成条件或实质工程缺口时，按 ZCode 全局协作规则强制执行一次；判定只看工程状态与验收条件，**不看来源**（自主调查、测试、REVIEW、CONSULT、用户反馈均可）。不受普通去重规则拦截，**既往咨询结论不能替代**，同一任务只强制一次。进度汇报、尚未运行的计划内验证、尚未得出结论、任务阶段，以及 REVIEW / 产品验收**自身范围**的 PARTIAL（材料不全、过程受阻、要求补充材料）不构成该触发；但其中指出的真实工程缺口一经 ZCode 确认即属于该触发。发起时用 `--partial-event` 把事件与本次真实调用的 `request_key` 绑定，不得事后倒算；同一 `task_id` 仅一次成功绑定，且该唯一性由用户级登记区保证、与 `--out` 无关（换目录不能绕过；并发调用后者退出 9）。首次登记冻结事件身份 `event_sha256`，改 `finding_id` / `evidence` / `event_time` 等字段不能当作同一事件重试；只有确认未发送（`transport_entered=false`）的失败才可 `--force --reason` 按原身份重试，并与原失败记录并存；发送结果未定的尝试须先按 journal 对账（见 SKILL.md §3.5） |
| 实质性技术不确定性 | 影响关键决策、验收或风险判断，现有证据无法收敛 |
| 多个重大技术方案需要比较 | 两个方案各有重大代价，需要独立判断 |
| 合理排查后仍无法解决 | 同一测试连挂 3 次，改了三处仍未定位；构建/部署反复失败且原因不清 |
| 重大安全、隐私、权限或数据完整性风险 | 不可逆操作、权限边界变化、数据迁移/删除 |

反向排除（不得仅凭这些自动触发）：普通 Bug 修复；常规 UI、布局和交互调整；常规重构；
有明确排查路径的性能优化；根因已经明确的测试失败；仅仅因为任务规模较大；仅仅因为任务
比较复杂；仅仅因为命中某个工程关键词；仅仅因为进入某个任务阶段；只是提到 Copilot/SOL
或复述历史。这些工作由 ZCode 自主实施与验证。

低风险文案、常规小修、纯事实查询（直接用工具查）也不需要 CONSULT。

重复咨询：同一问题、同一证据、同一阻塞状态不重复咨询；出现新的实质性证据、根因变化或新的
关键阻塞时才允许重新发起。语义重复由 ZCode 判断：排版、段序、字段名或非实质措辞变化不构成
新证据（请求指纹见 §6，只决定请求身份与缓存匹配）。调用失败或模型身份无法核验时如实记录，
不伪造成功，继续其他已授权工作。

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
- **父摘要限额**：按 `assessment → recommendation → next_actions → root_cause → solution →
  risks → evidence_gaps` 优先纳入，单字段 900 字符、单项 240 字符、总量 4,000 字符封顶；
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
- 反馈摘要（`feedback.sha256`）进入 `request_key` 与 journal 对账；记录另存 `feedback`
  元数据（父记录 `request_key`/`reply_sha256`、反馈文件引用、反馈原文 SHA-256），不复制原文。
- FINAL REVIEW 不接受反馈参数（`cognition_feedback_not_consult`）：评审对象是确定候选与
  条件，不是可迭代的认知线程。

## 4. 合格答复的判据（CONSULT_RESPONSE 核心九项 + 方案/发现扩展 + 按需类型）

11.5.0 起，新调用按保留的 CONSULT_RESPONSE 九项校验（`copilot-sol-consult/v2`；历史字段与
V5.4 一致）：
`assessment` / `root_cause` / `challenges` / `options` / `recommendation` / `risks` /
`evidence_gaps` / `next_actions` / `user_decision`。11.10.0 起增加两个**向后兼容的可选字段**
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
- **篇幅与问题规模匹配**（V11.1.0）：不为填满九项扩写，也不复述材料原文；结论先行，依据只写
  支撑判断所必需的部分。简单问题的合格答复可以很短。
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

## 5. 退化情形

| 现象 | 处理 |
|---|---|
| 答复只复述材料，没给下一步 | 补一句「请给出可执行的下一步与验证方法」再问一次 |
| 答复要求读文件/跑命令 | 说明 Copilot 零工具，把材料补上 |
| 答复明显基于错误前提 | 指出前提错误、补证据，重新提问 |
| 两次同类提问结论矛盾 | 先核对两次材料的差异；以材料更完整、时间更近的一次为准，并在报告中说明，不自动再问 |
| 调用失败（超时/5xx/认证） | 如实记录；先核对 journal 与已保全原文，确认没有有效结果且确有必要时才显式重试，不自动重发；不把失败当结论 |

## 6. 复用与收敛

**追加调用前必须自问五件事**（任一不能明确回答，就复用已有判断）：当前问题是否与上一轮
相同；是否仍在解决同一个决策；是否出现实质性新证据；原有判断是否已经足够；新调用是否可能
改变决策或解决问题。

**不自动触发新调用**：普通代码或文案/资源修改、新增或通过/失败的测试结果、候选 SHA 变化、
阶段变化、单纯报告 PARTIAL、按原方案继续修复、同一问题换一种说法。**允许追加 CONSULT**：
发现此前未识别的实质新根因；新证据推翻原关键判断；出现新的重大技术、安全或数据完整性风险；
关键业务规则存在无法自行解决的冲突；原方案失效并出现实质技术决策分歧。正常复杂任务以
1–2 次真实调用为目标（不是硬上限），为凑次数压制必要咨询同样不允许。

**额外调用必须留下可核实理由**：把「新问题是什么、相比上一轮新增了什么、为什么历史结论
不足、希望改变什么决策、为什么不能由 ZCode 自主解决」写入 `--question`（记录保存
`question_text`）；证据与处置细节写 `--feedback`。不新增 CLI 标志或调用类型。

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
