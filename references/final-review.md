# FINAL REVIEW 最终裁定契约

FINAL REVIEW 是 ZCode 宣告工程终态前的唯一独立裁定。它审查的是**一个确定候选**与**一组
确定条件**是否匹配；裁定只对本次审查的候选、范围与条件有效。

## 1. 前置条件（缺一不可）

| 项 | 硬要求 | 违反后果 |
|---|---|---|
| 模式 | `review` | — |
| 候选身份 | `candidate.candidate_sha256` 非空 | 拒绝发送（`cognition_candidate_missing`） |
| 完成条件 | 至少一条，逐条编号，不重复 | 拒绝发送（`cognition_criteria_missing` / `_invalid` / `_duplicate`） |
| 条件契约 | `--criteria original`，或自定义文件里保留编号 `C1`–`C10` 的正文与原始合同逐字一致 | 退出码 2（`criteria_contract_mismatch`） |
| 模型 | **指定主模型**（`gpt-6.2-sol`） | 发送前拒绝（`cognition_model_not_primary`；CONSULT 同样适用） |
| 候选现场 | 传入的候选 JSON 必须与 `workspace` 现场重采集一致 | 拒绝发送（`candidate-changed`，退出码 9） |
| 材料小节 | 必须含「评审范围 / 关键证据 / 未验证事项 / 剩余风险」四个标题且有实质内容 | 拒绝发送（`cognition_materials_incomplete`，退出码 2） |
| 调用期间现场 | 裁定返回后再次重采集；发生变化即该裁定对当前候选无效 | 记录保留、`ruling_valid=false`、退出码 9（`candidate-drift-during-call`） |
| 工具 | 零工具、单轮、`effort=high`、`mode=standard` | 回显缺失或不符即拒绝消费 |

显式请求 `gpt-6.2-astra` 做正式调用（CONSULT 或 REVIEW）不会发出请求：备用模型的结果永远不是
有效裁定，也不冒充 SOL 的判断。
兜底路径只用于**已发起的主模型调用**发生可归因故障时的单次接续，且结果标 `fallback_used=true`、
`ruling_valid=false`。

## 2. 材料必须包含

```markdown
## 候选身份
- candidate_sha256: <64 hex>
- 分支 / HEAD / Tree / 工作区是否脏
- 改动文件清单（路径 + 每个文件 sha256）
- APK / 产物 SHA-256（若有）

## 评审范围
- 覆盖路径：...
- 明确不在范围内：...

## 强制完成条件逐项结果
- C1 <条件> — met — 证据：<命令/输出/文件>
- C2 <条件> — not_met — 原因：...
- C3 <条件> — unverified — 未验证原因：...

## 关键证据
- 测试：`<命令>` → N passed / M failed（时间、环境）
- 构建：`<命令>` → 产物 + SHA-256
- 运行/真机：设备、版本、日志摘要
- CI：run id / 结论

## 未验证事项（NOT VERIFIED）
- ...

## 剩余风险
- <已知缺陷、环境限制、未覆盖路径>
```

上面四个小节（评审范围 / 关键证据 / 未验证事项 / 剩余风险）是**发送前硬性准入**：缺标题、
标题空着、或只用破折号/「TODO」「待补」顶替都会被拒绝（`cognition_materials_incomplete`，
退出码 2）。确实没有内容时写「无」或「不适用」——这是明确的事实陈述，允许通过。围栏代码块里
出现的同名标题不算小节（那是正文）；更深一层的子标题属于上一级小节正文。

`--criteria original` 直接用 `references/conditions.md` 的 C1–C10（机器唯一来源为
`scripts/sol_call.py` 的 `ORIGINAL_CONDITIONS`，`criteria --json` 可复算 `CONTRACT-SHA256`）。
自定义文件格式（三选一）：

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
逐行格式默认状态为 `unverified`——未声明即未验证，工具不做有利推定。逐行里使用 `C1`–`C10`
保留编号时正文必须与原始合同逐字一致（空白折叠后比较），否则发送前退出 2；自有编号请用 `A1`…。
`critical` 严重级别按 `blocking` 处理。

### 2.1 一次性评审：preflight 自检 + 一次给全 + 能力边界

发送前先跑本地自检（不联网、不读凭据、不写文件）：

```bash
python3 scripts/copilot_sol.py preflight --materials review.md \
    --candidate .copilot-sol/candidate.json --criteria original
```

它检查：候选 JSON 是否仍等于现场（stale 即拒）、四个必需小节、条件契约、`request_inputs`
能否复算 `request_key`；同时列出材料已内联的原始件（`candidate_sha256`、`reply_sha256`、
`requested_model`/`actual_model`、`fallback`、`request_key`、测试原始输出、解除条件）与评审者
能力边界。`ready=false` 时补材料，不靠付费调用代替自检。

评审提示词要求**同一份材料的全部 `findings`、全部 `next_actions`、全部 `unverified` 一次给出**，
不得分批保留。零工具、单轮评审者不能执行命令、读取仓库、重算 SHA-256 或复算 HTTP 信封，
因此：凡是必须现场复算才能确认的结论写进 `unverified` 并指出缺哪份原始件；材料里的声称不等于
独立验证。这不是免责声明，而是材料准备清单——缺什么在材料里补什么。

发现只有**实质变化**（触及已审行为、依赖、配置、安全、强制条件）才需要增量复审；纯注释、
日志、无关测试名不触发重新评审。

## 3. 候选回显绑定

请求里写明：回复 JSON 必须包含 `candidate_sha256` 字段并**逐字**回显请求中的值。
回显不一致直接判定该裁定无效（`cognition_candidate_binding_mismatch`），记录不写入，
退出码非零。这是防止「审了旧候选却报新候选 PASS」的机械闸门。

## 4. 三种裁定

### CONTINUE

存在以下任一情况，且存在可行修复路径：

- 强制完成条件未全部达成（`not_met` / `unverified`）。
- 关键证据缺失、不可追溯，或不适用于该候选。
- 存在实质缺陷，或未解决的重大风险。

必须写明：缺口逐条、原因、**可执行的修复方向**（`next_actions` 为空会被拒绝消费，
`cognition_review_incomplete`）。CONTINUE 不是终态：ZCode 修复后候选会变化，需按第 6 节重新提交。

### PASS

必须**同时**满足：

1. 全部强制完成条件达成。
2. 候选与验收证据一致（证据跑在该候选上）。
3. 证据充分、可追溯、可复现。
4. 不存在实质未解决缺陷。
5. 模型身份、fallback 状态与原始结果有效。

不构成阻塞的建议（`minor` / `info`）不得单独阻止 PASS；记录为建议即可。

### BLOCKED

仅在以下情况成立：

- 缺少必要用户授权或重大决策。
- 必要资源无法获得。
- 存在真实外部限制。
- 没有安全、可行的替代路径。

必须写明：阻塞原因、影响与已尝试方案，并给出一条 `blocking` finding，同时带 `summary`、
`evidence`、`impact`（影响）与 `release_conditions`（解除条件），并用 `next_actions` 列出需要
用户决定或提供的事项；缺任一项即拒绝消费（`cognition_review_incomplete`）。技术困难、测试失败、
方案不成熟**不构成** BLOCKED——那是 CONTINUE。

任何裁定（不只是 BLOCKED）都必须给出非空 `summary`（一句话结论）与非空 `scope`（实际审查的
文件/路径），否则拒绝消费——没有范围声明的「通过」无法核对审的是哪一部分。

## 5. 确定性硬化与有效性

工具对解析结果做单向收紧（只降级、不升级）：

```text
verdict == pass 且 条件清单为空              → continue（pass_with_criteria_problems）
verdict == pass 且 条件有漏项/重复/未知/无依据 → continue（pass_with_criteria_problems）
verdict == pass 且 任一条件 != met            → continue（pass_with_unmet_or_unverified_criteria）
verdict == pass 且 有 blocking/major 发现     → continue（pass_with_blocking_or_major）
```

条件对账是 1:1 的：请求里的每个 id 都必须在回复里出现且只出现一次，每项都要有 `evidence`；
清单外的 id 视为伪造条件。`criteria_problems` 与 `binding_problems` 都会进记录。

记录字段：

| 字段 | 含义 |
|---|---|
| `identity_valid` | `requested_model == actual_model` 且 `fallback_used=false` |
| `binding_problems` | 条件问题 + `model-not-primary` 等绑定问题 |
| `ruling_valid` | `mode == REVIEW` 且 `identity_valid` 且 `verdict` 合法 且 `binding_problems` 为空 |
| `verdict_adjusted` | 被工具降级的项（空表示未降级） |
| `verdict_original` | 模型原始回复的裁词（降级后仍保留，供人读报告如实标注） |
| `request_key` | 复用指纹：模式 + 材料 + 候选 + 模型 + 图片 + 现场/问题 + 条件 |

**展示以有效性为先**：Markdown 报告与 CLI 主结论先看 `ruling_valid`。无效时标题为
`# SOL FINAL REVIEW — 无有效裁定（原因）`，正文把 `verdict` 标成「原始回复裁词：X（无效，
不作为裁定）」，并保留原始摘要与 `reply_text`；不会出现无有效限定的 `FINAL REVIEW — PASS`。
CLI 次级输出同样受限：`summary` 改标为 `original_summary（无效，不作为结论）`，不再打印
正式的 `SOL PASS 仅为…` 提示，页脚明确「本记录无有效裁定…不产生任何操作授权」。

`ruling_valid == false` 的记录**不能**被用作最终裁定；`verify` 命令以此为准（退出码 9），并会
重新解析记录里的 `reply_text`：用记录保存的原请求条件清单（`criteria_requested`）重放，核对
`verdict` 与每一行 `criteria`（id/status/evidence）是否真由该原文推出、`candidate_sha256_echo`
是否真的出现在原文里、存储的条件行是否覆盖原请求清单，并按与 `review` 相同的规则重算
`identity_valid` / `ruling_valid` 与 `binding_problems`（记录里自说「有效」不作数）。REVIEW 记录
里没有候选时报 `record:no-candidate`，不会静默跳过现场核验（CONSULT 的候选是可选的，缺失属
正常形态）；记录带 `candidate_drift` 时报 `candidate-drift-during-call`。

降级发生在硬化阶段，因此 **CONTINUE 的 `next_actions` 要求对降级结果同样生效**：一个因条件或
finding 被降级的 `pass` 如果没有 `next_actions`，整条回复被拒绝消费，而不是变成「无下一步的
continue」。

## 6. 候选变化后的有效性

| 变化 | 是否可复用旧评审 |
|---|---|
| 注释、日志、纯文档、无关测试名 | 可复用（写明判断依据） |
| 触及已审行为、依赖版本、构建配置、运行参数 | 需重新评审受影响路径 |
| 触及架构、安全、权限、数据模型、强制条件 | 必须重新评审 |
| APK/产物被重新构建 | 必须重新评审（`apk_sha256` 变化） |
| 新增提交但未触及上述内容 | 记录新的 `git_head`，复用仍有效的证据 |

**旧 PASS 不会自动延伸到新候选。** 复用必须显式说明「哪些证据仍然有效、为什么」，不能只写
「与上次相同」。`verify --record <记录> --workspace .` 会重新采集（Git 工作区、APK 与显式证据
文件全部重算）并给出 `candidate-changed`，此时不得声称已有 PASS。

非 Git 候选必须用 `--file` 显式绑定证据文件；Git 仓库采集失败（HEAD 未出生、仓库损坏）直接
报错，**不会**降级成另一种候选形态——静默降级会让「审的是哪个候选」失真。

## 7. 常见反例

| 反例 | 为什么无效 |
|---|---|
| 「测试都过了，所以 PASS」 | 测试结果不是独立验证；还需条件逐项对照与候选绑定 |
| 「SOL 说没问题」但记录 `ruling_valid=false` | 身份或 fallback 无效，裁定不可消费 |
| 用执行报告顶替评审 | 执行报告是 ZCode 自述，不是独立判断 |
| 候选改了但沿用旧裁定 | 旧裁定只对旧候选有效 |
| 有 `unverified` 条件仍判 PASS | 未验证≠通过，工具会硬化为 CONTINUE |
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
