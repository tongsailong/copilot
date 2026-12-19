# 运行时实现

本文件描述 `scripts/` 的实际行为：传输契约、身份核验、兜底判定、退出码、记录结构。
它是实现说明，不是新的规则来源；规则见 `SKILL.md`。

接口兼容基线（历史字段适配）：ChatGPT 自定义指令 V6.0 / ZCode 全局规范 V11.1.0。当前规则以
用户级 `AGENTS.md` 与 ChatGPT 当前自定义指令为准；本仓库只按其接口字段适配，不保存其副本，
也不据其推断授权。

## 1. 文件与职责

V13.0.0 按职责拆分模块，**`sol_call.py` 仍是唯一网络客户端与凭据访问入口**，并保留历史
公开符号作为兼容 facade；模块顶层依赖保持无加载期环（公共 → 领域模块 → 传输/CLI）。
唯一函数级反向依赖是 `copilot_review_context.extract_prior_review` 在调用时延迟导入
`copilot_verification.decide_record_use`：`copilot_verification` 顶层需要本模块的纯投影/摘要
函数，延迟导入避免加载期循环，同时让父记录继承在调用时复用统一消费裁决。

| 文件 | 职责 | 依赖 |
|---|---|---|
| `scripts/sol_call.py` | 唯一网络/凭据入口、传输与 attempt 编排、`run_sol` 身份/候选/冻结核验；兼容 facade 重导出既有符号 | 标准库 + `lib_common` + `copilot_*` 模块 |
| `scripts/copilot_sol.py` | 唯一命令行入口：`consult` / `review` / `preflight` / `criteria` / `evidence` / `verify` / `doctor`；保留各自业务差异（partial、候选冻结、视觉、条件） | 上述模块 + `candidate_identity` |
| `scripts/copilot_common.py` | 规范文本 `normalize_request_text`、安全摘要/脱敏/通用工具 | 标准库 |
| `scripts/copilot_policy.py` | 版本化模型注册、三级路由/回退判定/推理强度、错误层次、身份授权与回退派生字段校验 | 标准库 + `lib_common` + `copilot_common` |
| `scripts/copilot_provenance.py` | 运行来源快照、全分发模块清单与摘要、漂移比较 | 标准库 |
| `scripts/copilot_inputs.py` | 材料/条件/候选小节、criteria 与合同、请求输入事实 | 标准库 + `lib_common` |
| `scripts/copilot_visual.py` | 图片校验/视觉准入/manifest 与视觉边界 | 标准库 + `lib_common` |
| `scripts/copilot_outputs.py` | CONSULT/REVIEW 输出契约、解析、归一化、重放、裁定硬化 | 标准库 |
| `scripts/copilot_prompts.py` | 模型中性提示词、输出要求与 `build_prompt` | 领域模块 |
| `scripts/copilot_payload.py` | Responses API/零工具/响应提取与异常输出检查 | 标准库 |
| `scripts/copilot_request.py` | 请求指纹、目标锚点、反馈绑定与摘要 | 领域模块 |
| `scripts/copilot_review_context.py` | REVIEW 增量上下文、Finding 处置、CONSULT 关联 REVIEW 投影 | 领域模块 |
| `scripts/copilot_verification.py` | 统一核验 `verify_record` / 消费裁决 `decide_record_use`、`record_problem`、`extract_prior_consult` | 领域模块 |
| `scripts/copilot_cli_common.py` | CLI 版本、异常类型、文本/JSON 读取与边界常量 | 标准库 |
| `scripts/copilot_journal.py` | 调用日志约定、锁、严格读取、归档与中断恢复 | 标准库 + 领域模块 |
| `scripts/copilot_partial.py` | 首次工程 PARTIAL 事件校验与绑定登记区 | 标准库 + 领域模块 |
| `scripts/copilot_render.py` | Markdown/终端摘要、复用/父记录查找（统一经 `decide_record_use`） | 领域模块 |
| `scripts/copilot_preflight.py` | preflight 离线自足性与材料清单 | 领域模块 + `candidate_identity` |
| `scripts/copilot_records.py` | 记录/失败记录排他写入与来源补齐/markdown 落盘 | 领域模块 |
| `scripts/candidate_identity.py` | 候选身份摘要（Git 树/状态/文件/APK），确定性、可复算 | 仅标准库 |
| `scripts/lib_common.py` | 脱敏与摘要工具 | 仅标准库 |
| `scripts/copilot_stop_guard.py` | 兼容入口：旧版全局 Hook 配置可能仍指向它，行为已退场（只读 stdin 到 EOF、exit 0、无输出）；当前用户级配置不再注册任何 Copilot Hook | 仅标准库 |

宿主输入契约：若旧版配置仍把 Hook 事件 JSON 写入 stdin，入口读到 EOF 即返回，不等待用户
输入。当前用户级 `~/.zcode/cli/config.json` 的 `hooks.events` 为空，Copilot 不注册 Hook、
不注入内容；若用户将来重新启用 Hook，需要在本地配置中自行注册（注册不在 Copilot 分发范围内）。

没有任何依赖指向 Dot、桥、治理引擎、任务状态机：这些模块已删除，测试用例
`test_distributed_files_are_only_sol_layer` 与 `test_cli_has_no_dot_dependency` 会阻止它们回归。

## 2. 传输契约

```text
Provider  : codex（固定）
Base URL  : http://127.0.0.1:8317/v1（本机 CPA；非该地址直接拒绝）
Endpoint  : POST /responses（OpenAI Responses API）
模型      : 有序三级正式模型路由（V12.1.0，所有 CONSULT / CHALLENGE / REVIEW 正式路径统一）：
             0 默认主模型：gpt-6.3-astra-medium
             1 第一备用  ：gpt-6.3-astra
             2 第二备用  ：gpt-6.2-sol
             备用均为正式授权模型，仅当前一级发生可归因故障时按序接管（每级最多一次，
             成功即停）；显式请求任一备用模型做正式调用会在发送前被拒绝；
             成功接管且核实通过的结果有效，不冒充主模型。
             CPA 已确认 gpt-6.3-astra-medium 是 gpt-6.3-astra 的别名（payload override 固定
             effort=medium），上游回显允许本名或 canonical gpt-6.3-astra；
             严格白名单 MODEL_ALIASES 之外的回显仍判身份不符。
推理      : reasoning.effort 按模型钉死：gpt-6.3-astra-medium = "medium"，
             gpt-6.3-astra = "medium"，gpt-6.2-sol = "high"
            （出站请求显式携带；构造层、最终序列化层、传输前各校验一次）
            reasoning.mode = "standard"（固定期望值，不可降级；未显式序列化时记录为 null，
            不把默认值冒充为已发送字段）
工具      : 不发送 tools/functions；tool_choice = "none"
采样参数  : 禁止 temperature / top_p / logprobs / 惩罚项等
请求数    : 1 次（+ 至多 2 级备用各 1 次，共最多 3 次尝试；仅可归因故障触发）
超时      : 单次尝试默认 300 s（socket 读超时）；V14.0.0 起每次正式调用另有总等待预算
             --total-timeout（默认 510 s，可由 CLI 显式传入；必须为正有限数，否则发送前拒绝）。
             每次尝试的 timeout 受剩余预算约束；默认传输的流读取尝试按 deadline 限制 socket
             超时并在每次读取前检查剩余预算；预算不足不再发起下一级。该约束是尽力执行的
             客户端等待控制，不宣称绝对硬墙钟上限，结果/记录以 wait_budget 与实际总耗时可核对。
输出上限  : 默认 24000 tokens
凭据      : CUSTOM_127_API_KEY 环境变量，或 ~/.zcode/v2/provider_config.json；
            ~/.reasonix/.env 只作为本地 CPA 地址下的补充来源
```

每次调用在记录 `reasoning_config`（`copilot-reasoning-config/v1`）中并列三个值：
`configured_effort`（调用参数）→ `resolved_effort`（payload）→ `serialized_effort`
（实际发送字节）；三者不一致在发送前以 `cognition_reasoning_serialization_mismatch`
失败关闭。`echo_state` 另记上游回显结果（`matched` / `mismatch` / `missing`），
`anomalies` 记录不一致项；回显缺失不拒绝消费，但只按 `reasoning_evidence.level="request"`
记录。默认参数与回退尝试按目标模型显式携带对应 effort（两级 Astra 均 medium、sol high），
不依赖模型目录默认值，也不因省略参数而冒充“已证明相应档位”。

硬失败（发送前拒绝）：非本机 CPA 地址、注册表外模型、CONSULT/REVIEW 请求非主模型
（`cognition_model_not_primary`）、CONSULT 缺判断事项（`cognition_question_missing`）、
CONSULT 显式 `--problem-type` 不在受支持类型内（`cognition_problem_type_invalid`）、
REVIEW 缺候选或条件不合法、REVIEW 材料缺必需小节或小节无实质内容
（`cognition_materials_incomplete`）、REVIEW 传入候选与现场不一致（`candidate-changed`）、
材料为空或超限（`cognition_materials_empty` / `_too_large`）、视觉问题无图且未显式降级
（`cognition_visual_images_required`）、图片超限/格式不符/完整性校验失败。

CONSULT 回复按 `problem_type` 取最小必填字段集：默认 `general` 只要求 `assessment` 与
`next_actions`（v2 九项契约），显式类型在发送前校验；缺字段被拒
（`cognition_consult_incomplete`）。`assessment` / `root_cause` 声明「材料不足 / 无法判断 /
证据不足」而 `evidence_gaps` 为空时**只记诊断提示** `quality_hints=["evidence-gaps-absent"]`，
不拒收——关键词无法可靠区分否定、带结论的局部保留与真正的未回答，硬拒会误杀（真实 CONSULT 已
复现）。`legacy` 只用于按 v11.2.1 严格九项重放历史记录。原文仍进失败记录。

REVIEW 返回后还会再采一次现场，并重跑完整 `index_worktree_mixed`（含子模块三路与内部
状态、隐藏标志、`fileMode`/`symlinks` 别名与不可读路径）：摘要漂移报 `candidate-drift`，
摘要不变但门禁非空报 `candidate-index-mixed`（典型是 `submodule.<name>.ignore=all` 让父
porcelain 为空）；两种情况记录都保留但 `ruling_valid=false`、退出码 9
（`candidate-drift-during-call` / `candidate-index-mixed-during-call`）。

## 3. 上游回显核验

回复必须与请求自洽，否则拒绝消费：

| 检查 | 不符时 |
|---|---|
| `model` 等于请求模型或其严格白名单 canonical 别名（仅 `gpt-6.3-astra-medium` → `gpt-6.3-astra`） | 身份不符 → 按有序回退链尝试下一级；全部不符则失败 |
| `reasoning.effort` / `reasoning.mode` 存在时 | 必须分别等于目标模型钉死值（`gpt-6.3-astra-medium`/`gpt-6.3-astra` 为 `medium`，`gpt-6.2-sol` 为 `high`） / `standard`，否则拒绝（`cognition_reasoning_effort_mismatch` / `_mode_mismatch`） |
| 两字段缺失（上游不回显） | 不拒绝消费，但记录为 `reasoning_evidence.level="request"`：只证明请求携带对应模型档位 |
| 存在工具调用 / 非预期输出项 | 拒绝（零工具契约） |
| 文本非空且可解析 | 解析失败不编造裁定 |

**推理强度证据分层**（`reasoning_evidence`）：`level="request"` 表示
出站 body 显式携带目标模型钉死值（`gpt-6.3-astra-medium`/`gpt-6.3-astra` 为 `effort=medium`，`gpt-6.2-sol` 为 `effort=high`）并由 `request_sha256` 绑定；`level="request+echo"`
表示上游还回显了 effort/mode 且一致。回显只证明服务端接受并记录了该参数，**不是对实际
推理算力的独立验证**；reasoning tokens 也不单独证明档位。因此
`actual_effort_independently_verified` 恒为 `False`，记录自报 `True` 时
`record_problem` 判 `reasoning-independent-claim-invalid`。V11.18.0 起新记录按版本要求
`medium`（`gpt-6.2-sol` 备用 `high`）并校验 `request_inputs.reasoning_effort`；V11.18.0 前的历史 `high`
记录按原版本继续验证，既不改写也不被新请求复用。旧记录没有 `reasoning_evidence` 且无回显
时仍按 `reasoning-echo-missing` 失败关闭。

`actual_model` 取上游回显的模型名，`requested_model` 取本次初始请求的模型名。有效模型身份由
`authorized_model_identity(..., record_version=...)` 判定：未 fallback 时要求 `actual` 属于
`allowed_response_models(requested)`（本名或严格白名单 canonical 别名）且属于授权模型；
授权 fallback 时要求请求的是该版本允许回退的主模型、`actual` 属于对应级授权链（V12.1.0+
`gpt-6.3-astra-medium` 允许 `gpt-6.3-astra` 与 `gpt-6.2-sol`；11.8–12.0 `gpt-6.3-astra` 只允许
`gpt-6.2-sol`），attempts 必须恰有一个成功行且回显一致、存在主模型失败行、尝试序列恰好是
`[requested] + chain[:success+1]`；V12.1.0+ fallback 记录缺 attempts 报 `fallback-attempt-missing`。
`fallback_used=true` 不自动判身份无效。V11.14.0 另以
`response_valid` 标记上游成功、原始回复非空、`reply_sha256` 与原文一致且身份有效。

`reply_sha256` 按**收到的原始字节**计算（先不 strip）；`reply_normalized_sha256` 是 strip 后
供解析的摘要。失败时已收到的原文、摘要、`response_id` 与实际回显模型都会随异常带出，写入失败
记录；即使回复被判「不完整」，已收到的文本也照样保全，不会因为状态不完整就连证据一起丢掉。
`attempts` 里**每一次**尝试都带自己的 `model_resolved`、`reply_sha256`（收到回复时）与
`reply_chars`：首轮失败被兜底接管后，首轮收到的原文不会只剩一个错误码。

`reply_source` 标明原文从哪一层取到，便于区分「模型真的说了什么」与「传输/信封只到了哪一步」：

| 值 | 含义 |
|---|---|
| `upstream_text` | 从上游 JSON 的文本输出项取到，最完整 |
| `http_body` | HTTP 响应体已收到但截断/不可解析，原文按收到的字节保全 |
| `response_envelope` | 响应信封可读但结构不符预期，保存信封的 JSON 序列化 |

两种非 `upstream_text` 形态都带 `request_attempted=true` 与 `send_observed`，不会因为解析失败
把「发没发出去」也丢掉。

## 4. 回退策略

- 有序三级路由：`gpt-6.3-astra-medium`（`medium`）→ `gpt-6.3-astra`（`medium`）→
  `gpt-6.2-sol`（`high`）。只在 `fallback_models(requested)` 非空（即请求的是默认主模型）且
  当前一级失败可归因时才允许调用下一级；每级最多一次，任一级成功且通过全部有效性校验后立即
  停止，不循环、不再尝试后续备用。
- 允许的失败类（沿用既有分类）：上游过载 / 流超时 / 5xx / 客户端超时 / 网络错误 / 响应不完整 /
  模型身份不符；429 仅当上游码为 `model_cooldown`（模型级限流）。
- 不允许：认证失败、凭据冷却、请求构造类 4xx、账户额度/支付问题、无法归因的 429、
  解析/质量问题；业务判断 PARTIAL、评审不通过、证据不足等正常有效结果不是故障，不触发回退。
  `fallback_decision(exc)` 对每一级失败独立判定，不允许的回退会终止并保留该失败。
- 回退尝试使用**同一材料、同一问题、零工具**，每级按目标模型钉死值携带 effort
  （`gpt-6.3-astra-medium`/`gpt-6.3-astra`=`medium`，`gpt-6.2-sol`=`high`）；不换 Provider、
  不改写默认模型配置，不绕过身份/参数/候选绑定/候选冻结等安全约束。
- 两级备用模型成功接管且身份/响应/候选绑定核实通过时，记录 `fallback_used=true`、
  `fallback_tier`（1=第一备用、2=第二备用）、`fallback_model`、`actual_model`、
  `requested_effort`、`model_attempt_order` 与逐次 `attempts`（含 `attempt_index`、
  `fallback_tier`、`model`、`reasoning_effort`、`fallback_reason`、`fallback_decision`），
  `identity_valid=true`、`response_valid=true`、`ruling_valid=true`，是有效结果：CONSULT 退出 0、
  REVIEW 可有效裁定，可用于 context / feedback / prior-consult 与 ZCode 采纳/修改/拒绝；
  不得因 fallback 默认重调主模型，也不冒充主模型。
- **总等待预算（V14.0.0）**：`run_sol` 在调用开始时计算 `deadline = start + total_timeout`
  （默认 `DEFAULT_TOTAL_TIMEOUT=510.0`；`--total-timeout` 可传）。每个 attempt 使用
  `min(300s, remaining)` 作为 timeout；剩余预算小于 `MIN_ATTEMPT_BUDGET=1.0s` 时不再
  发送下一级。默认传输 `_post_once` 把 deadline 传入 `_read_response_body`，逐块检查剩余
  预算并把 socket timeout 收紧到剩余值；预算耗尽时以 `cognition_total_wait_budget_exhausted`
  失败并保留已收到的部分原文（如有）。不改变故障分类与回退顺序，不默认跳过同域 Astra；
  成功记录写 `total_latency_ms` 与 `wait_budget`（schema `copilot-wait-budget/v1`，含
  total/elapsed/remaining/per_attempt_timeout/min_attempt_budget/budget_exhausted/attempted/
  within_budget/enforcement），失败记录写 `budget_exhausted` 与 `wait_budget`；失败链与
  `verify_failure_record` 继续严格校验。`within_budget` 只是观测值，不冒充平台级硬保证。
- 全部失败时按最后/最外层失败记录 `ok=false`、`attempts`、`attempts_count`、
  `model_attempt_order`、`fallback_tier`、`fallback_model` 与各次原因，无 `verdict`、无虚假成功。
  真正无效仅限未授权/越序/缺尝试证据的回退、身份无法核实、关联错误、响应损坏/不完整、
  候选不一致、必要 REVIEW 条件不满足或上游失败无有效响应。
  `COPILOT_SOL_FALLBACK=off` 可整体关闭回退。

## 5. 退出码

| 码 | 含义 |
|---|---|
| 0 | 成功（REVIEW 还需 `ruling_valid=true`，否则 9） |
| 2 | 参数/用法/模型不支持/候选或条件缺失/事件身份冲突或重复绑定/需 `--force` 的绑定重试/**非 UTF-8 输入解码错误**（发送前拒绝） |
| 3 | 上游失败 |
| 4 | 超时 |
| 5 | 模型返回工具调用 |
| 6 | 响应形态/解析失败 |
| 7 | 审计/记录写入失败；**文件系统 I/O 错误**（输入文件不存在或权限不足、输出目录不可写、journal 与记录/失败记录写入失败） |
| 8 | 额度问题 |
| 9 | 身份无法核实/未授权、原文缺失或不符、响应或裁定无效、候选/材料已变化或冻结漂移、同名调用未收敛（journal 保护）、绑定登记损坏或发送结果未定（授权 fallback 成功接管不在此列） |

失败时 stderr 输出 `sol-error: <code>: <detail>`（脱敏并限长），能落盘时同时写一条
`ok=false` 记录（失败记录自身写不进去时按 7 报告，不伪造记录）。
输入解码与文件系统错误不暴露 Python traceback；写入失败不返回 0、不伪造成功记录，也不把
已进入传输的调用改写成 `failed_before_send`。持久化失败后同键请求保持未收敛，禁止自动重发。

## 6. 记录结构

```json
{
  "schema_version": "copilot-sol/v1",
  "mode": "REVIEW",
  "ok": true,
  "requested_model": "gpt-6.3-astra-medium",
  "actual_model": "gpt-6.3-astra",
  "requested_effort": "medium",
  "fallback_used": false,
  "fallback_model": "",
  "fallback_tier": 0,
  "fallback_reason": "",
  "model_attempt_order": ["gpt-6.3-astra-medium"],
  "configured_fallback_models": ["gpt-6.3-astra", "gpt-6.2-sol"],
  "identity_valid": true,
  "binding_problems": [],
  "ruling_valid": true,
  "verdict": "pass",
  "verdict_original": "pass",
  "review_scope": "scripts/sol_call.py, scripts/copilot_sol.py",
  "must_fix": [],
  "not_verified": [],
  "recommendations": [],
  "criteria": [{"id": "C1", "status": "met", "evidence": "..."}],
  "criteria_requested": [{"id": "C1", "text": "...", "status": "met"}],
  "criteria_problems": [],
  "findings": [{"id": "F1", "severity": "minor", "summary": "..."}],
  "verdict_adjusted": [],
  "reply_text": "<收到的完整原始回复>",
  "reply_sha256": "<按原始字节>",
  "reply_normalized_sha256": "<strip 后>",
  "candidate_sha256": "<sha256>",
  "candidate_sha256_echo": "<模型逐字回显>",
  "materials_sha256": "<sha256>",
  "prompt_sha256": "<sha256>",
  "request_inputs": {"mode": "REVIEW", "materials_sha256": "<sha256>",
                     "candidate_sha256": "<sha256>", "model": "gpt-6.3-astra-medium",
                     "images_sha256": "<sha256>", "context_sha256": "<sha256>",
                     "question_sha256": "<sha256>", "criteria_sha256": "<sha256>"},
  "request_key": "<完整请求指纹>",
  "reply_source": "upstream_text",
  "copilot_version": "12.1.0",
  "model_identity": {"requested_model": "gpt-6.3-astra-medium",
                     "actual_model": "gpt-6.3-astra",
                     "fallback_used": false, "identity_valid": true,
                     "response_valid": true,
                     "reply_sha256": "<sha256>"},
  "attempts": [{"attempt_index": 1, "fallback_tier": 0,
                "model": "gpt-6.3-astra-medium", "model_alias": "gpt-6.3-astra",
                "ok": true, "latency_ms": 12345,
                "request_attempted": true, "send_observed": "response_received",
                "model_resolved": "gpt-6.3-astra", "reply_sha256": "<sha256>",
                "reply_chars": 1234, "reply_source": "upstream_text",
                "reasoning_effort": "medium", "fallback_reason": "",
                "fallback_decision": {"allow": false, "reason": ""}}],
  "attempts_count": 1,
  "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
  "response_id": "...",
  "recorded_at": "2026-12-10T10:00:00+00:00"
}
```

失败记录只有 `ok=false`、错误码、错误详情、尝试列表与摘要，**没有 `verdict` / `ruling_valid`**；
若失败发生在收到回复之后，还会保留 `reply_text`、`reply_sha256`、`reply_chars`、`response_id`
与 `request_key`，供事后核对。`actual_model` 取实际回显（未知时为空），`fallback_used` 由尝试
列表推导，兜底失败不会被写成「主模型失败」。

`request_inputs` 只存指纹摘要（不存 `context`/`question` 原文），因此记录里既能重算
`request_key`，又不把原始材料再抄一遍；CONSULT 记录在**显式指定** `--problem-type`（既非
`auto` 也非默认 `general`）时额外包含 `problem_type` 一项，带执行反馈时另含
`feedback_sha256`；V11.18.0 起还含 `reasoning_effort`（主请求目标档位：Astra `medium`）；
V11.19.0 起带 `--prior-review` 的 REVIEW 还含 `review_context_sha256`（不带时该字段省略，
旧记录指纹不变），记录另存压缩的 `review_context`（`schema=copilot-review-context/v1`,
`round`, `prior`, `current_candidate_sha256`, `candidate_relation`, `dispositions`,
`unresolved_prior_findings`, `missing_dispositions`, `history_chain`, `sha256`），`verify`
校验其摘要、候选匹配与请求指纹绑定。
默认通用模式与历史记录没有该字段，旧记录的 `request_key` 逐字节可复算。发生兜底成功时，
顶层 `reasoning_effort`/`reasoning_config` 与成功 attempts 条目记录实际接管的 `gpt-6.2-sol`
（`high`），`request_inputs.reasoning_effort` 仍保留原始主请求 `medium`；两层分别校验，
不把回退结果冒充主模型请求。回退成功时顶层另记 `fallback_tier`/`fallback_model`/
`model_attempt_order`（如 `["gpt-6.3-astra-medium","gpt-6.3-astra"]` 或
`["gpt-6.3-astra-medium","gpt-6.3-astra","gpt-6.2-sol"]`），失败时也保留完整尝试列表、
`attempts_count` 与 `model_attempt_order`。
11.11.0 起 CLI 与传输层共用 `resolve_consult_question`：材料内「本次问题」小节也进入
`request_key` 与 journal，预登记身份与成功记录因此一致。小节标题尾部括注（如
「本次问题（补充说明）」）与不含括注的标题等价，只剥标题、不吞正文。

带执行反馈的 CONSULT 记录另存 `feedback` 元数据（`sha256`、父记录 `request_key` /
`reply_sha256`、反馈文件引用、反馈原文摘要；V12.0.0 起另有 `has_prior_review` /
`prior_review_request_key` / `prior_review_sha256` / `prior_review_record`），并给出发送块的
组成计量：`chars`（整块）、`execution_chars`（ZCode 执行反馈）、`prior_review_chars`
（关联 REVIEW 投影）、`prior_chars`（父摘要）、`instructions_chars`（修订要求）、
`prior_fields_included` / `prior_fields_skipped` / `prior_fields_truncated`。父摘要按
`goal_context → assessment → recommendation → next_actions → root_cause → solution →
evidence_gaps → user_decision → risks → discoveries → challenges` 优先纳入，单字段 900 字符、
单项 240 字符、总量 4,000 字符封顶，截断与跳过都写入上述计量并在提示词里显式标注「完整父
记录按 request_key 在本地追溯」；CONSULT 记录另存 `goal_context`、`goal_context_source`
（`inherited_from_prior`/`current_context`/`explicit_replace`）、`goal_increment`、
`goal_context_history`（含 superseded_by）与来源引用；普通 `--context` 仅作为本轮增量，
显式 `--goal-replace` 才替代锚点并写入替代文本引用，`record_problem`/`verify` 校验来源与增量摘要；
`feedback_binding`（`copilot-consult-feedback-binding/v1`）绑定父 `request_key`/`reply_sha256`、
父记录/REVIEW 投影来源与摘要、目标锚点与来源引用、目标历史与增量/替代历史摘要及反馈块，其
`sha256` 进入 `request_inputs.feedback_binding_sha256` 与请求指纹；`record_problem`/`verify` 核验
直接父身份、合法历史语义、来源存在性与错误类型。正式可消费的现行 CONSULT 记录必须具备
`request_key`、`reply_sha256`、非空字符串 `reply_text` 并通过 `record_problem`，没有最小记录豁免。父记录版本另以「适用性」行提示它可能早于当前
候选，不得直接复用结论。11.12.0 起 `next_actions` 去重后把
`调查[...]` 条目确定性排到前部，超限截断时保留条目尾部（完成信号），避免未解决调查请求被
普通长建议挤出预算；该排序只影响父摘要呈现，不改变记录原文或请求指纹。记录只留引用与摘要，
不复制父记录或反馈原文。
`copilot_version` 标明产出该记录的制品版本，历史记录与当前制品因此可区分。
V12.0.0 起 `consult --prior-review` 保存 `consult_prior_review`（`schema=copilot-consult-prior-review/v2`，
含 `source` / `current_candidate_sha256` / `candidate_relation` / `summary` / `review_scope` /
`findings` / `history` / `root_cause_analysis` / `next_step` / `must_fix` /
`recommendations` / `not_verified` / `residual_risks` / `dispositions` / `history_chain` /
`projection`（逐字段 original/kept/omitted/truncated/critical_omitted_ids/来源定位与整体完整性；
`summary`/`next_step` 保留原始/保留长度，处置保留首次裁剪 `truncated_fields`/`original_lengths`
且不在正文渲染元数据） / `unresolved_finding_ids` / `missing_dispositions` / `sha256`），
投影来源定位/摘要与目标/反馈块
进入 `feedback_binding` 及 `request_inputs.feedback_binding_sha256`；`verify` 校验投影字段完整性与
来源定位、摘要、当前候选一致、目标锚点/增量与请求指纹绑定；旧 v1 投影只读兼容，新记录要求 v2。

11.5.0 起解析按**回复实际 schema** 分派，记录字段随之为对应形态：

| 回复 schema | 解析 | 记录字段 |
|---|---|---|
| `copilot-sol-consult/v2` | `_normalize_consult_v2` | `assessment` / `root_cause` / `challenges` / `options` / `recommendation` / `risks` / `evidence_gaps` / `next_actions` / `user_decision` |
| `copilot-sol-final-review/v2` | `normalize_review` v2 分支 | `verdict`（= `status`）、`review_scope`、`must_fix`、`recommendations`、`not_verified`、`residual_risks` |
| `copilot-sol-consult/v1`、`copilot-sol-final-review/v1` 或无 `schema` | 旧 v1 规则 | 旧字段逐字保留（`judgment` / `next_steps` / `unverified` / `scope` / `next_actions` 等） |

`must_fix` / `not_verified` / `recommendations` / `review_scope` 是 v2 别名：v1 记录只有旧键，
`verify` 重放时按原文实际 schema 判断字段集，不会把 v1 原文当缺项。自 v11.8.0 起记录同时带中性
`model_identity` 块；报告层的 `MODEL_IDENTITY` 是对 `requested_model` / `actual_model` /
`fallback_used` / `reply_sha256` 四字段的组合展示。历史记录的 `SOL_IDENTITY` 按旧名继续读取，
不因字段名变化被判无效；主模型检查按记录的 `copilot_version` 选择当时主模型
（>=12.1.0 为 `gpt-6.3-astra-medium`，11.8–12.0 为 `gpt-6.3-astra`，更早为 `gpt-6.2-sol`；
版本缺失时三种已登记模型按兼容规则接受），授权回退链同样按版本判定，旧记录不改写并按原
版本继续可验证。

同名 `.md` 是给人看的摘要：模式、模型与身份、候选、裁定、条件表、发现、原始回复。

## 7. 复用

- 键 = `request_key` = 模式 + `materials_sha256` + `candidate_sha256` + 模型 + 图片摘要 +
  `--context` + `--question` + 条件清单指纹（含调用方声明的条件状态；同 id 改状态也算另一个
  请求）+ `feedback_sha256`（仅 CONSULT 带执行反馈时）。`context`/`question` 在 CLI 与
  `run_sol` 统一用 `normalize_request_text` 去掉首尾空白（不改内部内容）后参与指纹、提示词
  与记录存储；V13.0.0+ 记录要求原文与请求摘要逐字一致。
- 记录保存 `request_inputs`（指纹摘要；显式 `--problem-type` 时多一项 `problem_type`），
  `request_key` 必须能由它重算出来；缓存复用按模式分别使用 `consult_cache` / `review_cache`，
  与正式输出（`consult_output`/`review_output`）、父记录继承（`consult_parent`/`review_parent`）、
  partial 及 `verify` 全部经 `verify_record` / `decide_record_use` 同一裁决，不出现
  「复用放行、复核拒绝」两套口径。父 CONSULT/REVIEW 继承前必须完整重放原文并核验身份/路由/
  绑定，缺原文或原文被篡改的父记录拒绝进入摘要。
- 命中且 `decide_record_use(record, "consult_cache")` 允许、并在正式输出前再经
  `consult_output`/`review_output` 裁决允许时直接复用并打印记录路径。
- `--force` 忽略复用重新调用；材料、候选、现场、问题或条件变化都不会命中，因此无需 `--force`。

### 7.1 调用日志（journal）

每次 `consult` / `review` 在 `<out>/journal/<request_key 前 32 位>.json` 留一份调用日志
（`copilot-sol-call-journal/v1`，与记录分开存）。它解决「上游已 HTTP 200 并产生用量，但客户端
中断或解析失败，还能不能安全重发」：

- 发送前写 `prepared`：请求指纹、`request_inputs`、`materials_sha256`、`candidate_sha256`、
  `requested_model`、模式与 `problem_type`；REVIEW 另写 `candidate_freeze`
  （`copilot-candidate-freeze/v1`：`frozen_at`、`candidate_sha256`、`workspace`、`state`），
  调用返回后把起始/结束核验、漂移与最终 SHA 写入记录 `candidate_freeze`，漂移一律
  `ruling_valid=false`。
- 交给传输函数时转 `in_flight` 并计一次尝试——它只证明“已进入传输”，不证明请求已经写出
  （连接建立前的 DNS/拒绝连接同样停在这里）；**原文先落盘**再解析（`raw`：`reply_text`、
  `reply_sha256`、`response_id`、`model_resolved`、`http_status`、`reasoning`、`usage`）。
  拿到原文不等于有有效结论，状态仍是 `in_flight`。
- 只有记录成功写盘后才转 `completed` 并记 `record_path`；解析/校验失败转 `invalid` 但保留
  原文；发送前失败转 `not_sent`（明确未进入传输）；进入传输但没有拿到原文转 `response_lost`
  （发送结果未知，不表述为“已发出”）；进程被中断（Ctrl-C、宿主退出）转 `indeterminate`
  ——此时无法判定上游是否已处理，哪怕已收到半截原文也照样保留。
- 人读标签与机器状态一一对应：`prepared`=已登记、尚未进入传输；`in_flight`=已进入传输，
  但未拿到可核对原文（发送结果未知）；`response_lost`=已进入传输、没有可核对原文（发送结果
  未知）；`not_sent`=发送前失败、未进入传输；`completed`=已解析并写入记录；`invalid`=收到
  原文但被拒绝或不可解析（原文已保全）；`indeterminate`=中断且无法判定是否产生有效结果。
- 再次发起同一 `request_key` 时，上次停在 `prepared` / `in_flight` / `response_lost` /
  `indeterminate`，CLI 拒绝发送（退出码 9）并打印已有原文与状态；`--force --reason` 才重试，
  旧日志**按内容复制**为 `<stem>.<UTC 时间戳>.json` 留档（唯一临时名 + `os.replace`，
  主路径全程不消失），不删除。
- **损坏/不可读/归属不明/`completed` 但记录缺失的 journal 连 `--force` 也不放行**：这类
  状态无法证明请求尚未发送，自动或显式重发都可能重复付费；工具不删除、不覆盖、不自动归档
  该文件，只打印诊断，要求先人工核对该文件与已有记录。
- **严格读取**：只有 `lstat` 报 `ENOENT` 才算“不存在”；存在但不可读（`EACCES`/`EIO`/目录/
  符号链接/非普通文件）、非法 JSON、非对象、未知 `schema`、缺失或未知 `status`、
  `request_key` 或事件身份存在且不符、`completed` 但记录缺失——一律按**损坏**失败关闭
  （退出 9，打印 `call-indeterminate` 与具体 reason），不当作“没有记录”而自动重发。
  历史 journal 缺 `request_key`/`schema` 字段时不算不符；只有字段存在且不匹配才拒绝。
- **同键并发串行化**：每次调用先取 per-request `flock`（`<journal>.lock`，只增不删，非阻塞），
  覆盖“检查 → 发送 → 终态提交”；拿不到锁打印 `cognition_call_in_progress` 并退出 9，
  不等待、不发送。锁顺序固定为“首次 PARTIAL 绑定锁 → journal 锁”，无环。
- **原子写入与持久化**：`save()` 用 `tempfile.mkstemp` 唯一临时文件 → `flush` +
  `fsync(file)` → `os.replace` → 目录 fsync；其余 `OSError` 一律抛 `CliFsError`（退出 7）。
  目录 fsync 只容忍 `EINVAL`/`ENOTSUP`/`EOPNOTSUPP`/`EBADF`（该文件系统不支持时无法更强），
  其他错误同样阻止继续。失败会清理临时文件，不留下半截 journal，也不伪装成功。
- **发送前持久化失败阻断发送**：`_emit(phase="send")` 的持久化异常不再被吞掉；异常标记
  `journal_persist_failed=True`、`request_attempted=False`、`send_observed="not_attempted"`
  后上抛，传输层零调用，CLI 退出 7。替换前失败时磁盘 journal 保持上一版 `prepared`；替换后
  目录 fsync 失败时磁盘可能已是 `in_flight`——这是保守方向（两者都阻止自动重发），诊断按
  `_journal_disk_status()` 实测值报告，不谎称 prepared。已发出的调用不会因记录失败被改写成
  “未发送”。`raw` / `attempt_failed` 阶段的记录失败仍
  只吞掉——远程结果已发生，不能因本地记录失败掩盖。不保存 API Key、`Authorization` 或任何凭据。

### 7.1.1 只读对账与中断恢复（V11.14.0）

`verify --journal <journal.json>`（与 `--record` 互斥，均不联网、不写任何文件）读取中断遗留
journal 并按证据分类：

- 输出 `copilot-sol-journal-reconcile/v1`：`request_key`、原发送时间 `sent_at`、
  `request_sha256`、`candidate_sha256`、`materials_sha256`、`requested_model`、`status`、
  `record_path`、`record_verified`、`classification`、`auto_resend: 0`、读取前后 journal
  SHA-256 等。
- 分类：`completed` 且记录存在、通过 `record_problem` 且 request_key 匹配 → `success`；
  `invalid` / `not_sent` → `failure`；`prepared` / `in_flight` / `response_lost` /
  `indeterminate` / 损坏 / 缺失 / 读取期间 journal 变化 → `UNKNOWN`。
- 无可靠终态必须保留 `UNKNOWN`，不伪造模型响应、不覆盖或改写原 journal、不自动重发
  （自动重发次数 0）。只读性由读取前后文件 SHA-256 一致核对；`success` 返回 0，其他返回 9。

同名调用记录写入使用排他创建（`O_CREAT|O_EXCL`）：自动命名冲突递增 `-1/-2…` 后缀、显式同名
直接以 `CliFsError` 拒绝覆盖（退出 7），失败记录同样排他写入并与历史记录并存；写入后 response/
request SHA 可独立核验。

### 7.2 首次 PARTIAL 绑定登记区

`--partial-event` 的同一 `task_id` 唯一性由用户级登记区保证，与 `--out` 解耦：
`$COPILOT_PARTIAL_SCOPE`（测试/隔离验证显式覆盖）或
`$XDG_STATE_HOME/copilot-sol/partial-events`（默认 `~/.local/state/...`）；每任务一个
JSON（`copilot-partial-bindings/v1`），旁边 `.locks/<sha256(task_id)>.lock` 只增不删。
锁在“查重 → 预留 → 发送 → 终态提交”整段持有；同任务并发调用拿不到锁即退出 9，不产生
第二条绑定，也不发送请求。

- 首次登记冻结 `original_event_sha256`；后续事件身份不同直接判冲突（退出码 2）。
- 成功终态（`ok` / `invalid_identity`）后任何重复绑定（含 `--force`）退出 2。
- 未决尝试（journal `in_flight` / `response_lost` / `indeterminate`，或记录无法核对）保持
  `unresolved`，退出 9；只有 journal 证明发送前失败（`prepared` / `not_sent`）才记为可重试
  失败，`--force --reason` 在同一事件身份下追加新尝试，旧尝试与旧记录保留。
- 登记写盘为临时文件 + `os.replace` + fsync；损坏、未知 schema、`task_id` 不符一律失败
  关闭（退出码 9）。
- 当前 `--out` 中修复前的历史记录仍会被发现：成功记录阻止再绑定；失败记录缺少本次登记区
  的 journal 证据，按未决失败关闭（退出码 9），不凭 `--force` 重发。登记区是唯一性的权威，
  输出目录扫描只作旧记录兼容，不能覆盖终态。

事件记录 `partial_event` 同时写入 `transport_entered`、`response_received`、
`consult_journal_status` 与派生 `consult_state`；`consult_attempted` 保持原义“已尝试发起”，
不因传输失败被改写，也不单独证明请求已发出。身份不符等已收到回复的拒绝记 `responded`。

V11.14.0 事件追溯扩展：`event_time` 带时区且不得晚于当前实际时间（>5 分钟拒绝，禁止未来/
倒填）；`partial_kind` 仅 `engineering`（默认）可绑定，`evidence_gap` 明确拒绝（材料缺口不得
冒充首次真实工程 PARTIAL）；可选 `session_id` / `source_message_id` / `source_message` 进入
记录 `source_trace`；工具在实际接收时记录 `event_received_at` 与 `recorded_at_utc` 并计算
`event_confirmation_to_receipt_seconds`；`corrections` 数组保留原始值、修正时间（带时区）、
理由与当前值，规范化写 `corrected_at_utc`，不覆盖原值与已冻结事件身份（`event_sha256`
仅由原字段集合 + 显式来源字段 + 显式 `partial_kind` 计算，保持旧事件兼容）。

## 8. verify 的判定

`sol_call.record_problem` 只做确定性核对：模式合法、模型身份（V11.14.0 起按版本与
`response_valid` 字段选择新/旧口径：新口径要求 `fallback_used` 为布尔、授权主/备用模型身份
核实、`identity_valid` 与 `response_valid` 标记自洽且 response_valid 有原始摘要支撑；历史
<11.14.0 或无 response_valid 记录继续按旧口径要求 `fallback_used` 严格 false、
`requested==actual`）、推理强度与回显（按记录版本与模型钉死值）、请求输入 reasoning_effort、原文摘要、裁定存在性、是否主模型、逐字回显是否一致、
条件问题、`candidate_freeze` 起始/结束核验与漂移，以及**重新解析记录里的原文**核对 `verdict` 与每行 `criteria`
（id/status/evidence）是否确实由该原文推出：用 `criteria_requested`（原请求清单）重放，
要求回显出现在原文里（`candidate-echo-not-from-reply`）、条件行覆盖原请求
（`criteria-not-matching-request`），并按与 `review` 相同的规则重算 `identity_valid` 与
`ruling_valid`（`*-not-recomputed`）；记录带 `candidate_drift` 时报
`candidate-drift-during-call`，`candidate_drift.reason == "index-worktree-mixed"` 时报
`candidate-index-mixed-during-call`；新口径还会核对 `candidate_freeze` 的冻结核验与
`response_valid` 原文摘要。给出候选或材料参数时还会重新采集候选（含 APK/显式文件）并比对。`copilot_sol.py
verify` 在此之上强制现场重采集：REVIEW 记录里没有 `candidate` 时报 `record:no-candidate`，
有候选但没有 `workspace` 时报 `live:workspace-missing`，不静默跳过（CONSULT 的候选可选，
缺失属正常形态）。它**不**重新判断工程质量，也不把记录升级为通过。

REVIEW 记录还要过请求指纹关：缺 `request_inputs` 报 `request-fingerprint-missing`，
`request_key` 无法由 `request_inputs` 重算报 `request-key-not-recomputed`，任一输入项与记录
摘要不一致报 `request-input-mismatch:<key>`；`criteria_requested` 必须与请求指纹里的条件摘要
一致（`criteria-request-not-fingerprinted`）。CONSULT 记录若带原文，会重放
`parse_consult_output` 并逐字段比对，结论、本质、根因、路线、下一步等任一项不是由该原文推出即
`consult-not-derived-from-reply`；原文不可解析时报 `reply-not-parseable:<code>`。

裁定词读取时归一为三态：记录或原文里的 `continue` 按 `partial` 处理（`verdict` 字段的旧值
同理），`verdict_original` 仍保留原文裁词；归一不回写记录、不改写 `reply_text`，因此 11.4.0
之前的记录仍可原样 `verify`。`accept` 不参与归一并被拒绝（`cognition_verdict_invalid`）：
它只属于已退役的 ChatGPT 产品验收记录，不是 Copilot 裁定词。

## 9. 配置自检

```bash
python3 scripts/copilot_sol.py doctor
```

输出 `copilot-sol-doctor/v1`：provider、默认/可选/两级备用模型（`models`/`default_model`/
`default_effort`/`fallback_models`/`fallback_efforts`/`max_model_attempts`/`model_aliases`/
`primary_model_history`）、reasoning、base_url、
`credentials_present`（布尔，不输出凭据本身）、provider 配置文件是否存在、`ok`。
它不联网、不读取凭据内容、不回显任何密钥。

## 10. 材料与图片上限

| 模式 | 硬上限 | 警告阈值 |
|---|---|---|
| CONSULT | 160,000 字符 | 90,000 |
| REVIEW | 400,000 字符 | 200,000 |

空材料直接拒绝（`cognition_materials_empty`），超限同样拒绝（不静默截断，截断会悄悄丢约束）。
视觉判断问题（视觉对象 + 判断动作同时出现在 `--question`/`--context`）没有图片时拒绝发送
（`cognition_visual_images_required`，退出码 2）；`--image-auto` 只附加材料中真实存在的图片，
显式降级必须 `--allow-text-visual --reason` 并在记录里写 `visual_review.satisfied=false`。
`--visual` 对 CONSULT 与 REVIEW 同一口径；每张附带图片都必须有场景说明
（`--image-note`，`cognition_image_scene_required`），`--image-auto` 以材料中该路径所在行
文字作为场景说明。图片存在时 `_payload_input` 在 `input_text` 末尾追加「图片清单」（图号、
文件名、场景说明、格式/尺寸、sha256 前缀），再按同一顺序附 `input_image` 块——场景说明因此
真正进入模型输入，不只是本地审计字段。成功记录写 `visual_understanding`
（`understanding_verified` 恒 false）与 `visual_evidence_boundaries`（IMAGE INTEGRITY /
IMAGE DELIVERY / VISUAL UNDERSTANDING 恒 NOT VERIFIED / PRODUCT ACCEPTANCE 恒 NOT
EVALUATED），`visual_review` 也带 admission 版 `boundaries`；不把上游接受图片当作模型已理解
像素，如图看不清/被裁切时模型应写「无法判断」或 `NOT VERIFIED`。视觉输出必须写图号、可观察
特征/位置/状态，区分观察与推断，多页对应页面；模型视觉判断不直接升级为产品业务 PASS。
图片最多 6 张、单张 8 MB、合计 24 MB，仅 PNG / JPEG / WebP。除魔术字节与尺寸外，每张图还要通过 Pillow 解码校验（读遍整份文件，
捕获截断/结构损坏，`cognition_image_integrity_failed`）；Pillow 缺失时失败关闭，不放行
未校验的像素。

## 11. 下发到运行时的安全不变量

分发文件恰好 30 个：`SKILL.md` + 22 个 `scripts/*.py`（`sol_call.py`、`copilot_sol.py`、
`candidate_identity.py`、`lib_common.py`、`copilot_stop_guard.py` 与全部 `copilot_*.py` 领域/CLI
模块）+ `references/{consult,final-review,evidence,runtime,design-review,history,conditions}.md`，
清单是 `manifests/source-baseline.sha256`。模块依赖为本地文件；运行时来源证据覆盖全部 22 个
分发脚本。

- 只下发清单内文件；`--check` 以「缺失 0 / 不同 0」为准，并单独列出运行时多出的未受管文件。
- `apply_tree` 在写入前后对**每个未受管文件**做字节摘要快照，任何变化立即 `SyncError` 中止
  （`test_sync_runtime.py::test_apply_aborts_if_unmanaged_file_changes`）——这是 H1 那类越界的
  实现级防线，未受管文件对本工具等价于只读。
- 目标路径包含性由 `_safe_dest` 判定：目标根**已存在**时，待写文件的父路径解析后必须仍在
  根内（符号链接指向根的祖先也拒绝）；目标根**尚未创建**时，待写路径的现有祖先必须与根的
  现有祖先解析到同一位置。末端是符号链接一律拒绝。根内父目录符号链接到根外或根祖先的
  两种情形都有回归测试。
- `--prune` 必须带 `--prune-from OLD.sha256`，且只删除「旧清单内有 + 当前 SHA-256 与旧清单
  逐字一致」的文件；预检逐项打印 plan/keep。**v11 任务不使用 `--prune`**。
- 下发后逐文件 SHA-256 复核 + `--check` 一致性检查；运行时版本必须等于源码 `__version__`。
- 不改其它 Skill、全局配置、凭据；`.copilot-sol/`、`.copilot-tasks/`、`.audit/` 等状态目录
  永远不在分发范围内。

## 12. 测试

```bash
python3 -B -m unittest discover -s tests -p 'test_*.py'
python3 scripts-sync/sync_runtime.py --verify-baseline
python3 scripts-sync/sync_runtime.py --check
```

- `test_sol_call.py`：零工具载荷、采样参数、材料上限、终审材料必需小节、CONSULT 判断事项与
  路线优先级、按模型钉死 effort（`gpt-6.3-astra-medium`/`gpt-6.3-astra` medium、`gpt-6.2-sol` high）、模型注册表与严格别名白名单、三级回退链与失败记录字段、本机路由、裁定解析与硬化、CONSULT 解析（v2 按类型必填
  字段、默认通用模式、v1 回复按旧规则重放、无 `schema` 回复按 v1 兼容）、显式类型与未知类型
  拒绝、兜底判定、
  传输契约（身份/超时/三级尝试与成功即停/全失败不循环）、传输失败原文保全（截断与不可解析信封）、
  候选绑定、记录核验与请求指纹重算、`core.fileMode=false` 模式别名与子模块
  一致性（未暂存指针移动、`ignore=all` 隐藏的指针/脏工作区、目录缺失、未初始化、
  子模块内部暂存/未暂存/未跟踪/隐藏改动与嵌套 gitlink）。
- `test_collaboration_policy.py`：版本 13.0.0、触发矩阵与 250 字符清单窗口、V113 合同编号/摘要/漂移与 C1–C10 逐字对照、
  两份合同不得混用、自定义 `C1..Cn` 条件文件不被当历史合同校验、显式 `--criteria original`
  仍逐字校验、`--criteria v113` 与 `criteria --contract v113`、默认通用模式不做关键词
  分类、显式类型仍生效、各类型正向/负向校验、架构不强制备选、比较判定只用于历史重放、
  显式类型进入指纹而默认通用不改变旧八项指纹、v1 回复无 `schema` 时按旧规则解析、
  普通任务不自动触发 REVIEW、BLOCKED 不冻结
  无关工作、Stop guard 无隐式门禁、CONSULT 记录无 `verdict`/`ruling_valid`。
- `test_call_journal.py`：拿到原文但未写出记录时保持 `in_flight`、日志不存凭据、未收敛
  journal 阻止自动重发（退出码 9）且不覆盖已有原文、`completed` 但记录缺失同样阻止、
  严格读取矩阵（截断/非对象/未知 schema/未知 status/目录/符号链接/FIFO/归属不符）、
  首次初始化持久化与无临时残留、归档复制保留主路径、目录 fsync 失败阻断保存、
  多实例并发保存后仍为合法 JSON 且无 `.tmp.` 残留；
  `--force --reason` 重试时旧日志留档、解析失败标 `invalid` 且保留原文、`not_sent` 不阻塞。
- `test_feedback_loop.py`：问题解析（显式问题/材料小节/空）、CLI 与记录 `request_key` 一致、
  显式 `problem_type` 真正进入提示词、父记录校验（REVIEW/真正无效/缺摘要；授权 fallback 成功接受）、反馈块顺序与
  修订要求、反馈摘要稳定性、`feedback_sha256` 进入指纹与记录、REVIEW 拒绝反馈、执行者条件
  不采信模型文本、CLI 入口写入反馈关联与发送前拒绝无效父记录。
- `test_candidate_identity.py`：Git 候选稳定性、工作区/未跟踪改动、文件模式进入摘要、
  子目录采集与仓库根一致、APK、缺失文件、非 Git 目录、比对、CLI 落盘；相对路径以候选基准
  目录解析（CWD 同名文件不绑错、子目录仍按仓库根）、非 Git 仅 `--apk` 绑定与内容敏感、
  忽略产物默认不可见而显式绑定可见、暂存 blob 边界、真实 Git XY 状态矩阵
  （`MM`/`AM`/`AD`/`MD`/`RM`/`TM`/`UU`/`DU` 拒绝，单侧与未跟踪放行）、
  `assume-unchanged`/`skip-worktree` 隐藏差异的归属（内容、可执行位、gitlink）、
  子模块内部状态（脏工作区、暂存删除、未跟踪/忽略产物、隐藏标志、稀疏检出、
  嵌套 gitlink 与深度上限）、符号链接目标串绑定、CRLF 过滤器与 `core.fileMode=false`
  不误判。
- `test_sol_cli.py`：失败不产生裁定、失败记录保留回退路径与原文、缺候选被拒、未知模型被拒、
  CONSULT 身份无效退出 9、CONSULT 优先级渲染、verify 三态（含 `record:no-candidate`）、
  旧候选发送前被拒、视觉问题无图拒绝与文字降级留证、授权 fallback CONSULT 有效退出 0，未授权 fallback 退出 9、调用期间候选漂移
  判无效、图片完整性、doctor、evidence、无 Dot 依赖、分发集合恰为 Copilot 分发层。
- `test_contract_preflight.py`：原始合同编号/顺序/摘要、C9 不含历史叙述、条件漂移/缺失/多出/
  重排检测、`A{n}` 自有编号放行、空白折叠不算漂移、`critical`→`blocking`、提示词含一次性与
  能力边界、`criteria` CLI、`--force` 缺理由退出 2、`preflight` 的 ready/小节/旧候选/原件披露、
  复用命中与上下文变化、真正无效记录不复用（授权 fallback 成功可复用）。
- `test_sync_runtime.py`：分发范围、漂移检测、原子写入、未受管文件写前后不变（含篡改注入中止）、
  `--prune` 必须给旧受管清单、只删已核验的旧受管退役文件、防降级与脏源守卫、基线一致。


## 9. 测试隔离（V11.14.0）

普通单测默认不接触真实网络、真实 CPA 或本机凭据：`tests/_isolation_guard.py` 在每个测试模块
导入项目脚本前设置 `COPILOT_SOL_TEST_ISOLATION=1`、删除显式真实网络/本地 HTTP 放行变量、
清除 Provider API Key 环境变量，并把 `HOME` / `XDG_STATE_HOME` 指向临时目录（隔离本机凭据与
状态）。`sol_call._post_once` 在调用网络层前检查该守卫：未 mock 的发送一律以
`cognition_test_network_blocked` 在建立连接前失败；仅本地 loopback 非 8317 端口的测试 HTTP
服务器可通过 `_isolation_guard.allow_local_test_http()` 上下文临时放行；真实集成测试必须显式
设置 `COPILOT_SOL_ALLOW_REAL_NETWORK=1` 才解锁。不得用真实模型请求验证普通单测隔离。


## 13. 运行来源与使用效能口径（V11.15.0 / O10–O12，V13.0.0 模块清单扩展）

**O10 / V13 运行来源**：成功与失败调用记录都写 `runtime_source`（`installed_runtime` /
`workspace_source` / `test_fixture` / `unknown`）、`runtime_script_sha256`（入口脚本字节
SHA-256）、脚本 basename `runtime_script`，以及 `runtime_manifest_schema="copilot-runtime/v1"`、
`runtime_modules`（22 个分发脚本名 → SHA-256，仅文件名不保存绝对路径）、
`runtime_modules_sha256`（清单规范 JSON 的聚合摘要）、`runtime_modules_stable`（调用开始
快照与结束复核是否一致）与 `runtime_module_origins_ok`（已加载的项目分发模块来自入口脚本所在
目录）。CLI 调用开始时捕获一次快照并传入 `run_sol`，结束/最终失败也附带同一快照与稳定性结果；
`write_record` 保留调用时快照而非用写入时刻覆盖。`record_problem` 校验清单形状与聚合摘要、
`runtime_modules` 必须恰为全部 22 个分发脚本（不再只是 4 个入口/公共模块）、入口脚本哈希与
稳定性；V13.0.0+ 记录还要求 `runtime_manifest_schema="copilot-runtime/v1"`、合法
`runtime_source`/`runtime_script_sha256`/basename `runtime_script`、
`runtime_modules_stable=true` 与 `runtime_module_origins_ok=true`，缺项或不稳定失败关闭；
V13.0.0+ 另要求 `runtime_script` 属于 `runtime_modules` 清单且 `runtime_script_sha256` 与清单中
该文件名摘要一致，清单外入口或摘要不符失败关闭。调用结束复核 `runtime_snapshot_matches` 同样
要求入口在分发脚本集合与清单内且入口/清单摘要一致，不能只凭文件存在判定稳定。历史记录缺字段
仍兼容、不改写。`runtime_module_origins_ok` 只核对**已加载且模块名属于分发脚本**的 `__file__`
目录，不等于磁盘上未加载模块的完整性或全部模块已加载；来源只证实际运行的分发模块字节，不冒充
独立验证。

**统一核验/消费 API**：`verify_record` 一次计算结构/重放/绑定/路由/消费事实；
`decide_record_use(record, purpose)` 接受 `consult_output`/`consult_cache`/`consult_parent`/
`consult_partial`/`review_output`/`review_cache`/`review_parent`/`verify` 及失败证据审计
`failure_audit`，统一返回 `allowed`/`reasons`/`problems`/`facts`；`consult_result_validity`
为兼容入口。V13.0.0+ 校验请求文本原文与摘要逐字一致，历史记录按版本兼容。回退派生字段
（`fallback_tier`/`fallback_model`/`attempts_count`/`model_attempt_order`/
`configured_fallback_models` 与逐次 attempt 字段）在 V12.1+ 及缺版本新形态记录中严格闭合
校验。成功结果核验要求唯一且终止的成功行（非唯一/非终止直接拒绝，不为失败链虚构成功索引）；
合法失败证据由 `failure_evidence_problems` / `failure_route_problems` 按失败策略单独核验
（零或全部失败尝试、失败行回退决定与理由、终态拒收后保留的成功响应行、错误字段、尝试链、
派生回退字段与现场漂移），`verify_failure_record` / `failure_audit` 只证明失败记录证据完整；
失败记录对全部正式输出、缓存、父继承、partial 与 `verify` 消费用途仍拒绝，`verify` CLI 审计
失败证据时仍输出 `valid=false` 并退出 9，不把失败记录变成结论。

**O11 统一分层统计（只读）**：

```bash
python3 -B tools/task_metrics.py --copilot-usage --json \
  --records .copilot-sol --nonformal-records <validation-dir> \
  --task-map <task-map.json> --cpa-db ~/.local/opt/EasyCLIProxyAPI/usage-records/usage.db \
  --since 2026-12-12T00:00:00+08:00 --until 2026-12-16T00:00:00+08:00
```

输出 schema `copilot-call-usage/v1`，每个指标带 `object` / `denominator` / `source` / `dedup` /
`relation`：任务组、canonical 记录、调用命令、实际发送、HTTP 请求、成功响应、有效认知裁定、
非正式流量、重试/fallback、Token/耗时。口径要点：

- canonical 记录按 `request_key`（无则内容 SHA-256）折叠重复副本；记录文件数不等于有效裁定数；
- `call_commands` 只覆盖有落盘记录的命令，历史同名覆盖/孤儿命令保持不可恢复；`valid_cognitive_rulings`
  只计 `REVIEW` 且 `ruling_valid=true`、有效 verdict 的记录，CONSULT 建议与失败不是裁定；
- HTTP 重试/fallback 是额外 attempts，不新增任务/记录/裁定；fallback 成功单独列出并按
  `actual_model` 区分，绝不与主模型成功混同；
- `--nonformal-records` 与 `scope=validation/test/nonformal` 单独成层，不混入正式任务/裁定；
- **V14.0.0 归因增强**：未显式给 `--records` 时，若当前工作区存在 `.copilot-sol` 则默认读取
  并标记 `record_source_mode=default_current_workspace`；未配置任何记录时明确标注
  `records_configured=false`，`canonical_records=0` 是未加载占位而非真实零调用。CPA 对账在
  无显式 `--since/--until` 时只按已加载记录的 `completed_at` 推导 `[min, max+1s)` 有界窗口
  （`cpa_window_source=record_coverage`）；无记录则返回 `cpa-window-required`，不再全时期扫描。
  新增 `failure_and_fallback_cost`（失败尝试数与延迟、回退延迟、回退/预算耗尽记录）、
  `request_wait_ms_total`（优先总等待，缺失按 attempts 求和）与 `logical_input_duplicates`
  （按模式与输入摘要归组的分析信息）；逻辑输入指纹只用于发现重复，**绝不作为缓存、授权、
  `request_key` 或校准身份**。
- CPA 只读白名单列，按 `--cpa-model-prefix`（默认 `gpt-6`）与 `[since, until)` 过滤：
  `POST /v1/responses` 是 Copilot 传输候选，`POST /v1/chat/completions` 全部归
  `non_copilot_auxiliary_traffic`（不是 Copilot 调用或路由降级）；`related_http_traffic_total
  = responses + chat_completions`（历史 184+142=326 的关系，326 不是 Copilot 调用数）；
  以记录 `trace_id`/`request_id` 的 request UUID 关联 CPA `request_id`，区分 formal、nonformal
  与 unlinked（探针/其他/无记录流量）；CPA 失败不计成功响应；
- 该工具仅读取记录与 SQLite `mode=ro`，不修改记录/CPA、不改变调用行为。

**O12 结果追踪**：复用现有 CONSULT/REVIEW/Finding/REPORT 记录与 `preflight --finding-disposition`
可选结构化字段（见 `references/final-review.md`），不新建价值管理系统。报告区分认知产出 /
工程执行 / 产品业务结果；GPT 建议不等于工程事实，Finding 不等于真实缺陷，ADOPTED 不等于修复
成功，工程 PASS 不等于业务 PASS；无优化前基线不计算 ROI、节省工时或缺陷率下降比例，只报告
可验证的实际变化并区分因果与相关。
