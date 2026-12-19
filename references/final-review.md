# FINAL REVIEW 最终裁定契约（可选能力）

FINAL REVIEW 是**按需发起**的独立工程审查，不是普通工程任务的默认门禁。普通任务由 ZCode
自主实施、测试和验证，向 ChatGPT 提交工作回报并由其产品验收即可完成；不要求 Copilot CONSULT
或 FINAL REVIEW，CONSULT 也不自动触发 REVIEW。

接口兼容基线（历史字段适配）：ChatGPT 自定义指令 V6.0 / ZCode 全局规范 V11.1.0。当前规则
以用户级 `AGENTS.md` 与 ChatGPT 当前自定义指令为准；本文件只按接口字段适配，不保存其副本，
也不据其推断授权。

发起条件分两类，不等同：**用户明确要求**独立审查时按该任务要求发起（包括 ChatGPT 明确转达
的用户决定；ChatGPT 自身的技术建议不自动构成用户要求）；该要求只约束当前任务，只要求发起
评审，不等于要求取得 `PASS`，也不构成「每个任务必须 Copilot PASS」的默认规则。否则由 ZCode
按实际风险与审查价值判断是否值得发起——核心架构重构、安全/隐私/权限重大变化、重要数据迁移/
删除、支付/广告链路重大变更、重大稳定性兼容性风险等信号是**需要核实的风险线索**，只用于
评估审查价值，线索本身不构成发起理由，不命中也不强制；达到重大程度会提高发起价值，但
**不自动构成强制**。ZCode 与 ChatGPT 对关键技术风险存在实质分歧**且**独立审查能显著降低该
决策风险时，才把分歧作为发起理由；只有分歧、审查不能降险时不发起。任务收尾、PARTIAL、
规模较大本身都不触发；也不得因任务完成后自动 REVIEW、因 CONSULT 完成后自动 REVIEW、为取得
Copilot PASS 而 REVIEW、为补全治理流程而 REVIEW；**未命中用户明确要求或有效转达时**，普通开发、
常规缺陷修复、普通 UI/文案改动、常规重构与性能优化、普通测试失败修复不构成发起理由，属于
ZCode 自主实施与验证的范围；命中用户明确要求或有效转达时，即使属于上述任务也须执行；
也不通过 Stop Hook、自动提醒或其他隐式机制重建门禁。CONSULT 与 FINAL REVIEW 独立判断，
CONSULT 不自动升级 REVIEW。未发起 REVIEW 不豁免工程验证、证据采集与剩余风险披露。

一旦发起，它审查的是**一个确定候选**与**一组确定条件**是否匹配；裁定只对本次审查的候选、
范围与条件有效。

**只审最终稳定候选。** 不审中间候选，不为每次修改重发 REVIEW。REVIEW 发现问题时，ZCode
一次性整理全部适用 Finding、集中修复并自行完成针对性验证；非阻塞建议按价值采纳、拒绝或
延期，不因它们延长评审循环。不因普通修复自动发起第二次 REVIEW；只有原 REVIEW 的关键判断
因新证据失效，或出现重大安全、数据完整性风险需要独立确认时，才发起针对性复核。不得为追求
形式 `PASS` 扩大修改范围；候选变化本身不自动等于必须再次 REVIEW（失效规则见 §5）。
**PASS 后默认停止**：Minor/Improvement 原则上只记录为可选、不自动纳入当前任务；只有用户
明确要求、出现重大新风险或已通过的最终稳定候选发生实质性变化（全局 §4.4）才重开；普通候选修改后按实际风险重判适用范围与验证范围，不自动重开。

请求与回复按保留的兼容结构组织（历史 V5.4；11.5.0 起，`copilot-sol-final-review/v2`）：

| REVIEW_REQUEST | 绑定方式 | REVIEW_RESPONSE | 约束 |
|---|---|---|---|
| CANDIDATE | `--candidate` / `--file` / `--apk` | `CANDIDATE` | 逐字回显 `candidate_sha256`，不一致即无效 |
| REVIEW_SCOPE | 材料「评审范围 / REVIEW_SCOPE」小节 | `REVIEW_SCOPE` | 非空，实际审查范围 |
| ACCEPTANCE | `--criteria`（C1..Cn 或 `original`/`v113`） | `criteria` 逐项 | 1:1 对应，每项有依据 |
| EVIDENCE | 材料「关键证据 / EVIDENCE」小节 | `FINDINGS`（severity/依据/影响/解除条件） | 不得宣称材料外的独立验证 |
| FOCUS | 材料正文与 `NOT_VERIFIED` / 剩余风险 | `NOT_VERIFIED` / `RESIDUAL_RISKS` | 未验证≠通过 |

回复还必须给出 `STATUS`（`pass` / `partial` / `blocked`）、`MUST_FIX`（必须修复项）、
`RECOMMENDATIONS`（不阻塞建议）与 `MODEL_IDENTITY`。后两项有明确边界：`MUST_FIX` 必须可执行，
`partial`（含由 pass 降级）时不得为空；`RECOMMENDATIONS` 与 `minor`/`info` 建议**不得单独阻止
PASS**，评审范围外的建议也不得升级为强制条件；`NOT_VERIFIED` 项不得写成已通过。
`MODEL_IDENTITY` 由调用工具按上游回显记录（`requested_model` / `actual_model` /
`fallback_used` / `reply_sha256`），模型自述不构成身份证据；历史记录的 `SOL_IDENTITY`
按旧名继续读取。旧记录里的
`verdict` / `scope` / `next_actions` / `unverified` 逐字保留，只在重放 11.5.0 之前的记录时使用。

## 1. 前置条件（发起时缺一不可）

| 项 | 硬要求 | 违反后果 |
|---|---|---|
| 模式 | `review` | — |
| 候选身份 | `candidate.candidate_sha256` 非空 | 拒绝发送（`cognition_candidate_missing`） |
| 完成条件 | 条件清单可为空（不附加合同校验）或逐条编号、不重复；只有显式选择 `original`/`v113` 才逐字核对历史合同 | 条件不合法拒绝发送（`cognition_criteria_invalid` / `_duplicate`）；显式合同漂移退出码 2 |
| 条件契约 | 任务书条件文件（历史 V5.4 ACCEPTANCE 的 C1..Cn 可直接使用）；`--criteria v113`（历史 V11.3.0 合同，只用于历史任务复验）或 `--criteria original`（历史合同，仅历史复验）；只有显式选择 `original`/`v113` 时正文才与对应合同逐字一致且不得混用 | 显式合同漂移退出码 2（`criteria_contract_mismatch`）；自定义文件按任务书解析 |
| 模型 | **指定主模型**（`gpt-6.3-astra`） | 发送前拒绝（`cognition_model_not_primary`；CONSULT 同样适用） |
| 候选现场 | 传入的候选 JSON 必须与 `workspace` 现场重采集一致 | 拒绝发送（`candidate-changed`，退出码 9） |
| 材料小节 | 必须含「评审范围 / 关键证据 / 未验证事项 / 剩余风险」四个标题且有实质内容 | 拒绝发送（`cognition_materials_incomplete`，退出码 2） |
| 候选冻结（调用窗口） | 发送前在 journal 写入 `candidate_freeze`（schema `copilot-candidate-freeze/v1`、`frozen_at`、`candidate_sha256`、`workspace`）；返回后再次重采集并重跑完整 `index_worktree_mixed`（子模块递归与隐藏标志），记录 `start_verified`/`end_verified`/`drift`/`end_candidate_sha256` | 摘要漂移或门禁非空即该裁定对当前候选无效：记录保留、`ruling_valid=false`、退出码 9（`candidate-drift-during-call` / `candidate-index-mixed-during-call`）；不新增监控或自动中断 |
| 工具 | 零工具、单轮；出站显式 `effort` 按模型钉死（主模型 `medium`、授权备用 `high`）、`mode=standard`（构造层与传输前各校验一次，不依赖默认值、不允许经适配层丢失） | 构造/传输前缺失或降级即拒绝发送（`cognition_reasoning_missing` / `_effort_lost` / `_mode_invalid`）；上游回显存在但不符即拒绝消费（`_effort_mismatch` / `_mode_mismatch`）；无回显不拒绝，记录层降为 `reasoning_evidence.level="request"` |

显式请求备用模型 `gpt-6.2-sol` 做正式调用（CONSULT 或 REVIEW）不会发出请求
（`cognition_model_not_primary`）；但在**已发起的主模型调用**发生可明确归因的模型级/传输级
故障时，`gpt-6.2-sol` 作为正式授权的备用模型可单次接管（`fallback_used=true`、
`actual_model=gpt-6.2-sol`）。只要上游身份、原始响应与候选绑定核实通过，记录为
`identity_valid=true`、`response_valid=true`、`ruling_valid=true`，结果可用于决策，不因
fallback 自动无效、不冒充 Astra，亦不得因此默认重调主模型。真正无效仅限：实际模型身份
无法核实或未授权、请求/响应关联错误、原始响应损坏或不完整、候选绑定不一致、必要条件不满足、
上游失败无有效响应。

REVIEW 与 CONSULT 共用调用日志：发送前登记、原文先落盘；同一请求上一次调用未收敛时拒绝自动
重发（退出码 9），确认无有效结果后用 `--force --reason "..."` 重试并留档旧日志。状态机见
`references/runtime.md` §7.1。

## 2. 材料：直接用手上的工作回报

FINAL REVIEW 不要求另做大型材料包。ZCode 的正常工程回报已经包含候选身份、测试结果、未验证
事项与剩余风险时，把这份回报整段放进 `--materials` 即可；**不为评审重跑测试、不重新采集已有
证据、不重写材料生成器**。只有评审范围确实需要的原件（关键日志、diff、失败原文）才补进去。

必须满足的是**结构**而不是篇幅：材料里要有「评审范围 / 关键证据 / 未验证事项 / 剩余风险」
四个标题，且每节有实质内容（确实没有就写「无」或「不适用」）。候选身份由 `--candidate`
机器绑定——`candidate_sha256` 非空且与现场一致即可，材料里是否重复粘贴完整 JSON 不影响准入，
但写明分支 / HEAD / 工作区状态与逐项条件结果有助于评审者核对。

最小形态（把真实回报里的段落搬进来，不另造格式）：

```markdown
## 评审范围
- 覆盖：<路径 / 行为>
- 不在范围：<未改动部分>

## 关键证据
- 测试：`<命令>` → N OK（时间、环境）——直接引用已跑结果，不重跑
- 定向：`<命令>` → N OK
- 候选：由 --candidate 传入，与现场重采集一致

## 未验证事项（NOT VERIFIED）
- <或「无」>

## 剩余风险
- <已知限制 / 未覆盖路径，或「无」>
```

规则：

- 已有证据直接引用（命令 + 结果 + 时间），只有证据不适用于最终候选时才重取（§6）。
- 复用旧证据必须说明它跑在哪个候选上、为什么仍然有效；「与上次相同」不算说明。
- 材料只放评审范围内必要的原件，不堆整个仓库、无关日志或历史材料。
- 条件清单由 `--criteria` 绑定，材料里不必抄全文，但要逐项给出 met / not_met / unverified。
- 四个必需小节缺失或空着 → `cognition_materials_incomplete`（退出码 2），与材料长短无关。
  围栏代码块里的同名标题不算小节；更深一层的子标题属于上一级小节正文。

条件来源按任务选择：新任务用其自身任务书定义的完成条件（自定义文件，历史 V5.4 ACCEPTANCE 的
`C1..Cn` 直接可用），或历史 V11.3.0 的版本化合同 `--criteria v113`（V113-01–V113-06，机器来源
为 `V113_CONDITIONS`，`criteria --contract v113 --json` 可复算；只用于历史任务复验）；
`--criteria original` 保留历史兼容语义，直接用 `references/conditions.md` 的 C1–C10（机器唯一
来源为 `ORIGINAL_CONDITIONS`，`criteria --json` 可复算 `CONTRACT-SHA256`），仅供历史任务复验，
**不作为未来任务默认条件**。自定义文件格式（三选一）：

```json
[{"id": "C1", "text": "...", "status": "met"}]
```
```json
{"criteria": [{"id": "C1", "text": "...", "status": "met"}]}
```
```text
C1: ...
C2: ...
```
逐行格式默认状态为 `unverified`——未声明即未验证，工具不做有利推定。
**编号规则**：自定义文件的编号由任务书定义（历史 V5.4 的 C1、C2…均可），文本不套用历史合同；
只有显式 `--criteria original` / `--criteria v113` 才逐字校验 C1–C10 / V113-xx 正文，并禁止
两份合同混用（发送前退出 2）。`critical` 严重级别按 `blocking` 处理。

### 2.1 一次性评审：preflight 自检 + 一次给全 + 能力边界

发送前先跑本地自检（不联网、不读凭据、不写文件）：

```bash
python3 scripts/copilot_sol.py preflight --materials review.md \
    --candidate .copilot-sol/candidate.json --criteria criteria.json
```

`--criteria` 用当前任务实际使用的条件来源（任务书条件文件）；`v113` / `original` 只用于历史
任务复验。`review` 与 `preflight` 的 `--criteria` 缺省口径一致：不传时不附加任何合同条件
（`criteria.mode=none`、`count=0`），`request_key` 相同；只有显式传合同或条件文件才参与
条件对账与合同校验。

V11.14.0 起 preflight 额外做**离线自足性检查**（均可本地发现、阻断 `ready=true`，避免带入
付费 REVIEW）：

- **候选/材料 SHA 绑定**：材料中显式声明的 `candidate_sha256` 必须与 live candidate 一致；
  同时输出 `materials_sha256` 与可复算 `request_key`。
- **关键原始证据路径与身份**：`Evidence-Path:` / `证据路径:` / `原始证据路径:` 标注的文件
  必须存在；带 `| sha256=<64hex>` 时实际磁盘 SHA-256 必须一致；检查结果写入
  `facts.evidence_paths`。
- **测试结果是真实执行记录**：出现「测试通过 / tests passed」等声称但材料中没有原始执行
  记录（如 `Ran N tests OK`、`N passed`、`exit_code=0`）时阻断 `tests:`，不能只写结论。
- **REVIEW 问题明确且能改变决策**：材料需有 `## 评审问题` / `## 本次问题` /
  `Review-Focus:` 或等价小节，且问题指向是否/能否/改变判断等可改变决策的事项；缺失或空泛
  时阻断。
- **候选差分与事件时间线**：facts 记录 `candidate_diff`（git HEAD/branch/dirty/changed_files）；
  材料中显式 `事件时间:` / `event_time:` 必须为带时区的 ISO 8601 且不得晚于当前时间
  （5 分钟容差），异常阻断，结果写入 `event_timeline`。
- **材料充分性建议（V14.0.0，非阻断）**：preflight 输出 `facts.sufficiency_guidance`
  （schema `copilot-preflight-guidance/v1`，`advisory_only=true`）：逐条检查条件 id 是否在材料
  中出现、是否覆盖变更/范围、原始测试执行、失败/未验证事项、授权/范围、历史/处置等小节、
  长行重复率、证据路径是否声明 sha256。这些只写入 `warnings` 供发送前补料，不加入 `problems`、
  不改变 `ready`、请求指纹或发送资格，也不替代模型的独立评审。
- **上一轮 Findings 与补证复审**：`--prior-review <record.json>` 核验上轮记录本身、列出
  上一轮 blocking/major 且 kind 为 `defect`/`evidence_gap` 的 Finding；材料或
  `--finding-disposition <json>` 必须逐条说明处置（resolved/open/unverifiable/reopened）
  与证据；`open`/`reopened` 必须有新增证据；存在未解决 Finding 时材料需说明本次新增证据与
  希望改变的判断/决策。材料字节与上一轮完全相同应复用旧记录、阻断重复付费；同一候选已有
  有效 PASS 时默认阻断，只有 `--force --reason "..."` 说明用户明确要求或重大新风险时才重开。
  **V11.19.0 起 `review` 也接受同一对参数**：工具校验 prior 记录有效性、处置字段与引用，
  构建压缩的 `copilot-review-context/v1`（上一轮身份/verdict/findings/must_fix/根因/next_step/
  剩余风险、调用方处置、旧新候选关系、轮次与最多 4 条演进链）并注入提示词；旧判断标注为
  “不是新证据”，旧候选结论不当作当前候选事实；上下文摘要进入可选请求指纹
  `review_context_sha256`，记录保存 `review_context` 并由 `verify` 核验摘要与候选。不传参数
  时请求身份与旧版本一致；缺处置只标注，不伪造验证；`--finding-disposition` 不能脱离
  `--prior-review` 使用。V14.0.0 起渲染上一轮 finding 时，仅当调用方处置同时给出 `status=resolved`、
  `verification_status=passed` 且带 `verification_evidence` 时，才只保留摘要并指向处置中的
  修复/验证证据，不再重复展开旧 evidence/impact/suggestion；仅口头/未验证的 resolved、未解决项
  或其他状态都保留完整依据，无本轮新证据不得重开 resolved 的约束不变。
  **O12 可选价值证据链**：对重大 Finding/重要决策/实际工程变化，可在 disposition 条目中复用
  可选字段 `evidence`（原始证据）、`decision`（`ADOPTED`/`MODIFIED`/`REJECTED`）、`reason`、`change_evidence`、
  `verification_status`（`passed`/`failed`/`not_verified`/`not_run`）、`verification_evidence`、
  `problem_resolved`（`resolved`/`partially_resolved`/`not_resolved`/`not_verified`）。
  `REJECTED` 必须给理由；声明 `verification_status=passed` 必须带验证证据；结构化条目标记
  `resolved` 必须有 `ADOPTED/MODIFIED` 的变化证据与实际验证通过（`ADOPTED` 不等于修复成功）；
  普通低风险/旧格式处置保持兼容，不新增价值管理系统。`facts.value_trace` 记录已提供的结构化
  结果，仍区分工程结果/认知产出/产品业务结果，无基线不计算 ROI。

原有检查仍保留：候选 JSON 是否等于现场（stale 即拒）、四个必需小节、条件契约、
`request_inputs` 能否复算 `request_key`；`facts.capability_boundary` 与 `evidence_missing`
继续列出缺少的原始件提示。`ready=false` 时先在本地补材料，不靠付费调用代替自检。

评审提示词要求**同一份材料的全部 `findings`、全部 `next_actions`、全部 `unverified` 一次给出**，
不得分批保留。零工具、单轮评审者不能执行命令、读取仓库、重算 SHA-256 或复算 HTTP 信封，
因此：凡是必须现场复算才能确认的结论写进 `unverified` 并指出缺哪份原始件；材料里的声称不等于
独立验证。这不是免责声明，而是材料准备清单——缺什么在材料里补什么。

发现只有**实质变化**（触及已审行为、依赖、配置、安全、强制条件）才需要增量复审；纯注释、
日志、无关测试名不触发重新评审。定向复审材料聚焦上一轮未解决项、实际修复差异、关联风险
与必要新增证据；范围外问题仅在重大安全或数据完整性风险时提出，不重新展开已解决且无新
证据的问题。

**V11.19.0 范围/根因/退出协议（最小可选字段，旧回复兼容）**：
- `scope`（finding 可选）：`in_scope|adjacent_risk|out_of_scope`，只用于归类；阻断仍按
  block/major 的 `defect`/`evidence_gap`，out_of_scope 不会降低当前改动回归、原目标直接依赖
  破坏或有证据重大安全/隐私/数据风险的阻断效力；范围外/可选不自动 MUST_FIX。
- `root_cause_analysis`（顶层可选数组）：同机制重复或局部修复引出邻接边界时聚合共同根因：
  `cause`、`related_findings`（必须引用本次 findings）、`evidence` 必填，可选适用限制、系统
  局限、局部修补收益成本、`recommended_action`（局部修复/改设计/收窄边界/定义边界/拆分）、
  理由与最小验证。引用不存在或缺少依据拒绝消费（`cognition_root_cause_invalid`）。
- `next_step`（顶层可选对象）：`action` 取 `stop|self_verify|targeted_rereview|rethink_approach|
  split_followup|user_decision`，`reason` 必填；`targeted_rereview` 必须说明
  `why_self_verify_insufficient`、`rereview_focus`、`minimal_evidence`、`stop_condition`
  （`cognition_next_step_invalid`）。PARTIAL 不自动导出再 REVIEW；真实 verdict 保持不变。
- 循环指引（仅认知指引，无硬门禁/阻断器）：默认一次完整独立 REVIEW + 按实际新增风险定向复审，
  不设机械轮次上限；自验可解决优先自验；普通修复引起的候选变化不自动重开完整 REVIEW，按实际
  影响验证；仅用户明确要求、重大新风险或触及未审关键行为/依赖/假设的实质变化按需复审，不为
  取得 GPT PASS 反复改动/调用。多轮不收敛先评估共同根因、范围扩张、上下文、材料有效性、修复
  方案与自验收准备，不降标准。工具只传递轮次/演进链，不拦截调用、不自动调度或重试。

### 2.2 视觉评审与 CONSULT 同一准入

REVIEW 涉及界面/画面判断时与 CONSULT 走同一套准入（`admit_visual`），不另立规则：

- 每张图都必须带场景说明（`--image-note`，`cognition_image_scene_required`）；`--image-auto`
  从材料中的真实图片路径自动发现，并以该路径所在行文字作为场景说明。
- `--visual` 显式声明视觉评审：没有真实图片就拒绝发送（`cognition_visual_images_required`）；
  确实只能纯文字时用 `--allow-text-visual --reason` 降级。
- 图片清单（图号、文件名、场景说明、格式/尺寸、sha256 前缀）与 `input_image` 块一起进入模型
  输入，`verify_payload_images` 在发送前逐块核对数量/顺序/SHA-256。
- 记录写入 `visual_review`（`required` / `image_count` / `satisfied` / `labels_complete` /
  `scene_descriptions` / `signals` / `downgrade_reason` / `boundaries`）；降级或缺图时
  `satisfied=false`，评审不得在视觉层面给出 PASS。`visual_understanding.understanding_verified`
  恒为 false，带图请求成功不证明模型理解了像素；`visual_evidence_boundaries` 分开记录图片
  完整性、交付、视觉理解（恒 NOT VERIFIED）与产品验收（恒 NOT EVALUATED，不由模型给出）。
- 视觉 Finding 必须写明具体图号和可观察特征/位置/状态，区分观察与推断；多图/多页对应到
  具体页面；无法判断项写 `NOT VERIFIED`。图片 SHA、HTTP 200 或 `received_by_model` 不能代替
  视觉理解；重要视觉结论由 ZCode 对照原图/实际渲染/用户验收核实，不得直接写成产品 PASS。

## 3. 候选回显绑定

请求里写明：回复 JSON 必须包含 `candidate_sha256` 字段并**逐字**回显请求中的值。
回显不一致直接判定该裁定无效（`cognition_candidate_binding_mismatch`），退出码非零；已收到的
原文仍保全，并写一条 `ok=false`、无 `verdict` 的失败记录供对账。这是防止「审了旧候选却报
新候选 PASS」的机械闸门。

## 4. 三种裁定（PASS / PARTIAL / BLOCKED）

**评审只对候选缺陷与证据缺口负责。** finding 必须分类：

| `kind` | 含义 | 是否阻止 PASS |
|---|---|---|
| `defect` | 候选中的可复现缺陷/错误行为（给文件/行号或可复现依据） | `blocking`/`major` 阻止 |
| `evidence_gap` | 材料缺少某项强制条件所需原件，无法确认（指出缺哪份） | `blocking`/`major` 阻止 |
| `process` | 评审流程、工具或调用方后续动作要求（如「响应后核销评审身份」） | 不阻止 |
| `improvement` | 不阻塞的优化 | 不阻止 |
| `limitation` | 范围内已知限制/剩余风险 | 不阻止 |

历史回复没有 `kind` 时按 `defect` 读取，旧口径不变。`process` 不得写成候选缺陷，也不得用来
判 BLOCKED；`must_fix` 只能来自 `defect` / `evidence_gap`。

### PARTIAL

存在以下任一情况，且存在可行修复路径：

- 强制完成条件未全部达成（`not_met` / `unverified`），且该条件由模型或调用方负责。
- 关键证据缺失、不可追溯，或不适用于该候选。
- 存在 `blocking` / `major` 的 `defect` 或 `evidence_gap`，或未解决的重大风险。

必须写明：缺口逐条、原因、**可执行的修复方向**（`must_fix` 为空会被拒绝消费，
`cognition_review_incomplete`；记录同时保留旧键 `next_actions`）。PARTIAL 不是终态：ZCode
**集中修复**所有可解决缺口并重新验证；候选变化、缺陷修复或旧证据失效都**不自动等于必须再次
REVIEW**。是否重新取得裁定，按任务是否仍要求最终裁定、问题是否实质影响受审范围、是否有新的
审查价值判断（§6），不为取得 PASS 循环评审。

评审 `PARTIAL` 是**评审范围**的状态，不自动把正式工程任务置为 `PARTIAL`；其中 `defect`，
或 `evidence_gap` 里「缺失证据本身就是当前任务强制验收条件」的那部分，所指的真实工程缺口
由 ZCode 按全局 §4.1–§4.3 独立确认与判定：仅首次实际进入工程 `PARTIAL` 时绑定首次 `PARTIAL`
事件并发起对应强制 CONSULT；直接 `BLOCKED` 不虚构 `PARTIAL`，其他四类强制触发独立判断；
已产生的义务不因后续状态变化消失。仅为补齐评审材料而要求补充原件、且不属于任务强制验收条件的
`evidence_gap` 不在此列。问题来源是 REVIEW 不构成豁免，也不能以等待下一轮 REVIEW 代替。

### PASS

必须**同时**满足：

1. 全部强制完成条件达成（`owner=tool` 的条件由工具核销，`owner=executor` 以调用方状态为准）。
2. 候选与验收证据一致（证据跑在该候选上）。
3. 证据充分、可追溯、可复现。
4. 不存在 `blocking` / `major` 的 `defect` 或 `evidence_gap`。
5. 模型身份、响应与候选绑定有效：`identity_valid=true`、`response_valid=true` 且
   `ruling_valid=true`；授权备用模型 fallback 成功接管并核实通过同样有效，字段如实保留
   `requested_model`/`actual_model`/`fallback_used`，不冒充 Astra。

`findings` 为空是合法的 PASS：旧问题已解决且没有新缺陷时，不要求制造新发现。
不构成阻塞的 `process` / `improvement` / `limitation`、`minor` / `info` / `RECOMMENDATIONS`
不得单独阻止 PASS。`NOT_VERIFIED` 不等于通过：强制条件里的 `unverified`（非工具/调用方所有）
会把 `pass` 降级为 `partial`。

**PASS 后默认停止**：有效 PASS 后不为完美继续修改；Minor/Improvement 原则记录为可选、
不自动纳入当前任务；Blocking/Major 按实际风险处理。只有用户明确要求复核、出现重大新风险，
或已通过的最终稳定候选发生实质性变化（全局 §4.4）才重开；普通候选修改后重新判断原 PASS
适用范围，按实际风险决定需要重验的部分，不自动完整复评。

### BLOCKED

仅在以下情况成立：

- 缺少必要用户授权或重大决策。
- 必要资源无法获得。
- 存在真实外部限制。
- 没有安全、可行的替代路径。

必须写明：阻塞原因、影响与已尝试方案，并给出一条 `kind=defect|evidence_gap` 的 `blocking`
finding，同时带 `summary`、`evidence`、`impact`（影响）与 `release_conditions`（解除条件），
并用 `must_fix` 列出需要用户决定或提供的事项；缺任一项即拒绝消费
（`cognition_review_incomplete`）。技术困难、测试失败、方案不成熟**不构成** BLOCKED——那是
PARTIAL；流程未完成也不能判 BLOCKED。

任何裁定（不只是 BLOCKED）都必须给出非空 `summary`（一句话结论）与非空 `review_scope`
（实际审查的文件/路径），否则拒绝消费——没有范围声明的「通过」无法核对审的是哪一部分。

## 5. 确定性硬化与有效性

工具对解析结果做单向收紧（只降级、不升级）：

```text
verdict == pass 且 条件清单为空              → partial（pass_with_criteria_problems）
verdict == pass 且 条件有漏项/重复/未知/无依据 → partial（pass_with_criteria_problems）
verdict == pass 且 任一模型/调用方条件 != met → partial（pass_with_unmet_or_unverified_criteria）
verdict == pass 且 有 blocking/major 的 defect/evidence_gap → partial（pass_with_blocking_or_major）
```

条件对账是 1:1 的：请求里的每个 id 都必须在回复里出现且只出现一次；模型负责的条件要有
`evidence`，工具/调用方负责的条件由工具/调用方提供依据。清单外的 id 视为伪造条件。
`criteria_problems` 与 `binding_problems` 都会进记录。

**条件归属（`owner`）**：

| owner | 谁能判 | 工具行为 |
|---|---|---|
| 缺省 / `model` | 评审模型按材料判断 | 保留模型状态；无依据会降级 PASS |
| `tool` + `check` | 工具在调用结束后核销 | `review_identity`：授权模型身份与响应有效（含授权 fallback 成功且核实通过）且无漂移 → met，否则 unverified；`candidate_binding`：候选回显一致且无漂移 → met，否则 not_met。模型状态存 `model_status`，不参与裁定 |
| `executor` | 调用方（ZCode） | 以调用方 `status` 与 `evidence` 为准；声明 met 必须带依据，否则发送前拒绝 |

`owner=tool` 用于「评审自身身份」「候选绑定」这类评审时不可得、只能由调用工具核销的条件；
把它们交给模型判定会形成自指循环（每轮都以「本轮尚未核销」结束，下一轮又以同样理由开始）。
`owner=executor` 用于调用方已持有原始事实的条件（如任务边界决定的效果证据），模型不得用
`unverified` 覆盖调用方已声明的 `not_met` 或 `met`。没有归属时行为与历史一致。

**历史问题核销（`history`）**：回复可给 `[{"id","status","basis"}]`，`status` 只接受
`resolved` / `open` / `unverifiable` / `reopened`。`reopened` 必须在 `basis` 写本轮新证据，
否则整条回复拒绝消费（`cognition_history_invalid`）。已 `resolved` 且无新证据的问题不得重新
列为 finding；`history` 只记录生命周期，不替代 `criteria` 的逐项状态。

记录字段：

| 字段 | 含义 |
|---|---|
| `requested_model` / `actual_model` / `fallback_used` | 如实保留请求模型、上游实际回显模型与是否授权 fallback，不因有效性判定而改写或冒充 |
| `identity_valid` | 授权模型身份核实通过：主模型 `requested==actual` 且未 fallback；或授权 fallback（请求 Astra、实际 Sol、尝试记录可证）。不再因 `fallback_used=true` 自动为 false |
| `response_valid` | 响应有效：上游成功、原始回复非空、`reply_sha256` 与原文一致且身份有效；V11.14.0 记录显式保存，历史记录按旧口径兼容 |
| `binding_problems` | 条件问题 + `model-not-primary`、`candidate-drift-during-call`、冻结核验失败等绑定问题 |
| `ruling_valid` | `mode == REVIEW` 且 `identity_valid` 且 `response_valid` 且 `verdict` 合法 且 `binding_problems` 为空 且无候选漂移/冻结失败 |
| `candidate_freeze` | 调用前冻结记录与返回后核对：`schema`/`frozen_at`/`candidate_sha256`/`workspace`/`start_verified`/`post_call_checked_at`/`end_candidate_sha256`/`end_verified`/`drift` |
| `verdict_adjusted` | 被工具降级的项（空表示未降级） |
| `verdict_original` | 模型原始回复的裁词（降级后仍保留，供人读报告如实标注） |
| `request_key` | 复用指纹：模式 + 材料 + 候选 + 模型 + 图片 + 现场/问题 + 条件 |
| `criteria` | 每项 `id` / `text` / `status` / `evidence`；`owner=tool` 行另存 `model_status`（模型自报，不参与裁定） |
| `criteria_requested` | 发送时请求的条件清单（含 `owner` / `check` / `evidence`），`verify` 用它重放 |
| `history` | 问题生命周期 `[{"id","status","basis"}]`，缺失视为空 |
| `candidate_drift` | 调用窗口内候选变化（含 `reason`），有值即 `ruling_valid=false` |
| `visual_review` | 视觉准入事实：`required` / `image_count` / `satisfied` / `labels_complete` / `scene_descriptions` / `understanding`（`verified` 恒 false） |

11.5.0 起的新记录另存历史 V5.4 字段别名：`must_fix`（= `next_actions`）、
`not_verified`（= `unverified`）、`recommendations`、`review_scope`（= `scope`）；
`MODEL_IDENTITY` 保留 `requested_model` / `actual_model` / `fallback_used` / `reply_sha256`
及 `identity_valid` / `response_valid`；任何身份或响应字段缺失/矛盾都不是有效裁定；授权
fallback 成功且核实通过是有效裁定（`ruling_valid=true`），不是冒充主模型也不是失败。
历史记录的 `SOL_IDENTITY` 按旧名与旧版本口径继续读取。

**重放规则**：`verify` 用记录里的 `criteria_requested` 重新解析 `reply_text`，再按与 `review`
相同的归属规则重算 `criteria`、`history` 与裁定。11.10.0 之前没有 `owner` 的记录按三项
（`id`/`status`/`evidence`）对账，不因新增字段改变历史 `request_key` 或 `criteria` 指纹；
带 `owner` 的记录按六项（另含 `owner`/`check`/`evidence`）对账。`history` 必须能由原文推出，
否则报 `history-not-derived-from-reply`。

**展示以有效性为先**：Markdown 报告与 CLI 主结论先看 `ruling_valid`。无效时标题为
`# FINAL REVIEW — 无有效裁定（原因）`，正文把 `verdict` 标成「原始回复裁词：X（无效，
不作为裁定）」，并保留原始摘要与 `reply_text`；不会出现无有效限定的 `FINAL REVIEW — PASS`。
CLI 次级输出同样受限：`summary` 改标为 `original_summary（无效，不作为结论）`，不再打印
正式的 `Copilot PASS 仅为…` 提示，页脚明确「本记录无有效裁定…不产生任何操作授权」。

`ruling_valid == false` 的记录**不能**被用作最终裁定；`verify` 命令以此为准（退出码 9），并会
重新解析记录里的 `reply_text`：用记录保存的原请求条件清单（`criteria_requested`）重放，核对
`verdict` 与每一行 `criteria`（id/status/evidence）是否真由该原文推出、`candidate_sha256_echo`
是否真的出现在原文里、存储的条件行是否覆盖原请求清单，并按与 `review` 相同的规则重算
`identity_valid` / `ruling_valid` 与 `binding_problems`（记录里自说「有效」不作数）。REVIEW 记录
里没有候选时报 `record:no-candidate`，不会静默跳过现场核验（CONSULT 的候选是可选的，缺失属
正常形态）；记录带 `candidate_drift` 时报 `candidate-drift-during-call`，
`candidate_drift.reason == "index-worktree-mixed"` 时报 `candidate-index-mixed-during-call`；
`candidate_freeze.end_verified=false` 或 freeze 核验失败同样判无效。中断遗留的 journal 用
`verify --journal <path>` 只读对账（见 `references/runtime.md`）：不改写原 journal、保留
UNKNOWN、自动重发 0 次。

降级发生在硬化阶段，因此 **PARTIAL 的 `next_actions` 要求对降级结果同样生效**：一个因条件或
finding 被降级的 `pass` 如果没有 `next_actions`，整条回复被拒绝消费，而不是变成「无下一步的
partial」。

## 5.1 V12.0.0：结果消费、重放完整性与向 CONSULT 的参考复用

- 终端摘要与 Markdown 完整呈现关键退出信息：有效裁定与 `next_step`（action/reason 及
  targeted_rereview 的自验不足/焦点/最小证据/停止条件）、根因聚合 `root_cause_analysis`、
  阻断性 `must_fix`、带 `scope` 的 findings、非阻断建议、未验证与剩余风险；`next_step` 不再
  被 findings 列表淹没。原始回复仍完整保留，摘要不扩写成全文。
- 无效裁定（`ruling_valid=false`）仍保留原始内容供诊断，但标题/字段明确标注「无效，不作为
  结论/建议」，不得进入后续建议消费或作为 CONSULT 参考复用。
- `verify` 除既有 criteria/history/root_cause_analysis/next_step/scope 重放外，对记录中存在
  的 `summary`/`scope`/`findings`/`must_fix`/`recommendations`/`not_verified`/
  `residual_risks`/`materials_reviewed` 与原文重放结果逐项对账，防止改写记录字段后仍通过核验；
  必填字段被删除、别名互相冲突、结果字段非从原文派生均拒绝；历史记录缺失的字段不做要求。
- 有效 REVIEW 记录可通过 `consult --prior-review` 作为 CONSULT 的最小参考材料复用（见
  `references/consult.md` §4.1）：投影为 `copilot-consult-prior-review/v2` 有界对象，保留旧候选/
  范围/根因聚合/退出建议/处置/轮次链，并披露逐字段省略/截断与关键未决项，来源定位绑定；
  复用只读单向（REVIEW → CONSULT），旧判断不是新证据、不是父 CONSULT，不替代本轮独立判断，
  不豁免首次真实工程 PARTIAL 强制 CONSULT，也不产生第二个裁定。REVIEW 仍拒绝
  `--prior-consult` 与 CONSULT 关联投影。

## 6. 候选变化后的有效性

复用对象是**仍然适用的证据**，不是旧裁定。旧裁定（含旧 PASS）不会自动延伸到新候选；是否
需要重新取得裁定，取决于当前任务是否要求该裁定（按需评审，不是每任务门禁）。一旦任务要求
裁定，证据失效的判断按下表：

| 变化 | 证据是否可以复用 |
|---|---|
| 注释、日志、纯文档、无关测试名 | 可复用（写明判断依据） |
| 触及已审行为、依赖版本、构建配置、运行参数 | 受影响路径的证据需重取 |
| 触及架构、安全、权限、数据模型、强制条件 | 旧裁定不能沿用，必须重取受影响证据；是否重新发起评审按本文件“PARTIAL”与“PASS 后默认停止”条件判断 |
| APK/产物被重新构建 | 旧裁定不能沿用（`apk_sha256` 变化），证据需重取；是否重新发起评审按本文件“PARTIAL”与“PASS 后默认停止”条件判断 |
| 新增提交但未触及上述内容 | 记录新的 `git_head`，复用仍有效的证据 |

**旧 PASS 不会自动延伸到新候选。** 复用必须显式说明「哪些证据仍然有效、为什么」，不能只写
「与上次相同」。`verify --record <记录> --workspace .` 会重新采集（Git 工作区、APK 与显式证据
文件全部重算）并给出 `candidate-changed`，此时不得声称已有 PASS。

非 Git 候选必须用 `--file` 或 `--apk` 显式绑定证据文件（只给 APK 也是有效绑定）；Git 仓库
采集失败（HEAD 未出生、仓库损坏）直接报错，**不会**降级成另一种候选形态——静默降级会让
「审的是哪个候选」失真。暂存内容未被候选摘要覆盖时，`review` 在发送前直接拒绝（退出码 9），
先统一暂存区再重新采集：两侧都变的 `MM` / `AM` / `AD` / `MD` / `RM` / `TM` 与冲突
`UU` / `DU`；单侧暂存（`M ` / `A ` / `R ` / `T `）但工作区内容或模式与 index 不一致
（通常由 `assume-unchanged` / `skip-worktree` 隐藏）；`core.fileMode=false` 下无法由
物理执行位证明的暂存模式变化（已有路径以 HEAD 模式为基准、新增文件以 `100644` 为基准）；
隐藏标志下与 index 不一致的跟踪文件；子模块指针或内部状态不一致（未暂存指针移动、
`submodule.<name>.ignore=all`/`dirty`/`untracked` 隐藏的脏工作区、暂存/未暂存修改、
未跟踪非忽略文件、未初始化/缺失、不可证明的嵌套 gitlink）。干净的稀疏检出与纯删除、
忽略文件不影响裁定准入。

## 7. 常见反例

| 反例 | 为什么无效 |
|---|---|
| 「测试都过了，所以 PASS」 | 测试结果不是独立验证；还需条件逐项对照与候选绑定 |
| 「Copilot 说没问题」但记录 `ruling_valid=false` | 身份、响应或绑定无效，裁定不可消费 |
| 用执行报告顶替评审 | 执行报告是 ZCode 自述，不是独立判断 |
| 候选改了但沿用旧裁定 | 旧裁定只对旧候选有效 |
| 有 `unverified` 条件仍判 PASS | 未验证≠通过，工具会硬化为 PARTIAL |
| 把流程 / 优化 / 限制类建议当作阻塞 | 只有 `defect` / `evidence_gap` 能阻止 PASS；其余进 `recommendations` |
| 已 `resolved` 的问题在没有新证据时重新列为 finding | 重新打开必须有 `basis`（本轮新证据），否则不是新问题 |
| 由模型判定「本轮评审自身身份」或「候选是否绑定」 | 这两类条件应由工具核销（`owner=tool`），交给模型必然自指 |
| 把失败记录当结论 | 失败记录 `ok=false` 且无 `verdict` |
| 认为 PASS 附带提交授权 | PASS 是工程质量判断，不产生任何操作授权 |

## 8. 收口后的报告口径

向用户报告 FINAL REVIEW 结果时必须同时给出：

- `requested_model` / `actual_model` / `fallback_used`（三者必须自洽）。
- 候选身份：`candidate_sha256`、HEAD / Tree、APK SHA-256（若有）。
- 裁定原文关键段（缺口或通过理由）。
- 原始记录的路径与 `reply_sha256`（可复核）。
- 未验证事项与剩余风险。
- 明确声明：PASS 不包含 COMMIT / PUSH / PR / MERGE / RELEASE / DEPLOY 授权。

## 9. 未发起 REVIEW 时

没有发起 FINAL REVIEW 就没有 Copilot 裁定。ZCode 如实报告自身工程完成状态（`PASS` /
`PARTIAL` / `BLOCKED`），由 ChatGPT 依据原始目标、完成条件与证据进行产品验收；不得把工程自评
写成 Copilot PASS/BLOCKED，也不得为了形式补一次评审。旧版本记录里的 `IMPLEMENTATION COMPLETE`
与 `TEST PASS` 按当时的完成声明读取，不改写原始内容，也不作为当前三态之外的新状态。
