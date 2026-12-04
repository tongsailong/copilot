# Copilot 通用模型推理（model-inference/v1）

本文件定义 Copilot 对经过授权的外部业务系统开放的**通用、无状态、非交互式**模型调用
能力。它与工程认知（CONSULT / PLAN / REVIEW）并列，不共享任务生命周期、提示词或输出
契约；二者只共享底层本机 CPA 传输与已注册模型。

## 1 边界

- 一次请求、一次响应；不创建 Copilot 任务，不写任务状态，不派生认知义务。
- 零工具、单轮、`store=false`、`stream=false`；不执行代码、不访问网络、不写业务库。
- 只使用既有本机 CPA 出口与已注册模型；不新增 Provider、账户或密钥，不修改 Provider
  配置。
- 调用方负责数据分类与隐私治理。Copilot 只校验 `data_classification` 已声明且合法，
  **不声称对输入内容做语义隐私识别**。
- 只记录元数据与摘要；不记录原始 `instructions`、`input`、`output`。

## 2 CLI

```bash
# stdin（推荐：请求体不进入命令行参数）
copilot_dispatch.py model infer --input - < request.json

# 文件
copilot_dispatch.py model infer --input-file request.json
```

- stdout：恰好一个 JSON 响应对象（单行、UTF-8、键排序），失败时同样输出完整响应。
- stderr：人类可读的一行诊断；不含原始输入/输出。
- 不要求 `--state`，不读写任何任务状态。
- 退出码：

| 退出码 | 状态 |
| --- | --- |
| 0 | `success` / `duplicate`（回放与否都是 0：都不产生新调用） |
| 2 | `invalid_request` / `caller_not_authorized` |
| 3 | `timeout` / `model_unavailable` / `failed` |
| 4 | `identity_mismatch` / `identity_unverified` |
| 5 | `output_invalid` |
| 6 | `fallback_used`（有可用输出，但不是主模型） |
| 7 | `in_flight` / `unknown_outcome`（本次未发起新调用，需调用方显式决定） |
| 130 | `cancelled` |

## 3 请求协议

```json
{
  "protocol_version": "model-inference/v1",
  "request_id": "growth-2026-12-02-0001",
  "caller": "app-growth-engine",
  "task_type": "growth_insight",
  "requested_model": "gpt-6.2-sol",
  "instructions": "你是增长分析解释器。只根据 input 中的聚合数据解释，不得改写数值。",
  "input": {"facts": [], "computed": [], "question": "..."},
  "output_schema": {
    "type": "object",
    "required": ["title", "problem", "recommended_actions"],
    "properties": {
      "title": {"type": "string", "minLength": 1},
      "problem": {"type": "string", "minLength": 1},
      "recommended_actions": {"type": "array", "items": {"type": "string"}}
    },
    "additionalProperties": false
  },
  "data_classification": "internal",
  "require_exact_model": true,
  "timeout": 120
}
```

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `protocol_version` | 是 | 固定 `model-inference/v1`；未知版本拒绝。 |
| `request_id` | 是 | 调用方生成，8–128 位；同一 `caller` 内用于幂等冲突检测。 |
| `caller` | 是 | 3–64 位小写标识；必须在本机允许列表内。 |
| `task_type` | 是 | 2–64 位任务类型标识，仅用于审计与调用方自分类。 |
| `requested_model` | 否 | 默认 `gpt-6.2-sol`；只接受已注册模型。 |
| `instructions` | 是 | 调用方系统级要求，≤32,000 字符。 |
| `input` | 是 | 字符串、对象或数组；序列化后 ≤200,000 字符。 |
| `output_schema` | 否 | 调用方 JSON Schema；≤64 KB，拒绝任何 `$ref`。 |
| `data_classification` | 是 | `public` / `internal` / `confidential` / `restricted`。 |
| `require_exact_model` | 否 | 默认 `true`；`false` 才允许一次显式 fallback。 |
| `timeout` | 否 | 1–600 秒，默认 120。 |
| `allow_retry` | 否 | 默认 `false`。同一 `request_id` 上一次结果不可证明（超时、中断、上游失败）时，只有显式 `true` 才允许再发一次真实请求；不参与幂等摘要。 |

请求整体 ≤512 KB；未知字段、缺失字段、类型错误一律 `invalid_request`，不静默忽略。

### 3.1 幂等语义

- 同一 `caller` + `request_id` + 相同规范化请求摘要：**不再发起新调用**。
  - 上次已完成且有本机回放缓存：返回 `status=duplicate`、`replayed=true`、`replay_of=`
    **产生该结果的那次发送**的 `invocation_id`（若该次是重试，则指向重试调用而非最初的
    调用），回放已校验的 `output`（缓存写入方与 `response_digest` 双侧核对）。
  - 上次已完成但回放缓存缺失或关闭（`COPILOT_MODEL_INFERENCE_REPLAY=off`）：返回
    `status=duplicate`、`replayed=false`、`error.code=duplicate_result_unavailable`、
    `output=null`；**不为补齐结果再花一次费用**。关闭回放只影响后续读写，不删除已存在的
    缓存文件。
  - 上次未完成或失败（超时、中断、上游失败、身份不符等）：返回
    `status=unknown_outcome`、`error.code=previous_outcome_unknown`，不发送请求；确认要
    重试时显式设置 `allow_retry=true`，接管记录的 `retry_of` 指向原始 `invocation_id`。
  - 另一进程正在执行同一请求（请求锁被占用）：返回 `status=in_flight`，不发送第二次请求。
- 同一 `caller` + `request_id` + 不同请求摘要：`invalid_request`，错误码
  `request_id_conflict`，不发送请求。
- 由既有记录判定的 `duplicate` / `unknown_outcome` 带 `duplicate_request=true`，且
  `phases.call_sent=false`（`duplicate` 直接回放时也如此），调用方可据此确认未产生新调用；
  `in_flight`（锁被占用，尚未读取历史）与 `audit_unreadable`（历史读不出）同样
  `phases.call_sent=false`，但 `duplicate_request=false`——它们不声称“发现了上一条记录”。
- 幂等事实源是本机审计文件**本身**：只有同一路径下的记录能证明“上一次调用发生过”。
  审计文件被轮转/删除，或换用其他 `--audit-log` 时，新文件里**没有**该 request_id 的
  记录，于是按全新请求处理并发送（这是“没有可证明历史”，不是“证明未发送”）；轮转前的
  记录与缓存留在旧路径下，不会因此被新路径读到。进程在发送后写终态前被终止属于同一路径
  内的 `dispatched` 残留，按“未知”处理，不宣称“未发生”。
  审计目录不可写、审计历史不可读（含损坏行）或请求锁无法建立时**不发送**（见 §10.1），
  因此不会留下“已计费但本地无记录”的窗口。
- 回放缓存：审计文件同目录 `model-inference-results/`（目录 0700、文件 0600），只在
  `success` / `fallback_used` 且 `COPILOT_MODEL_INFERENCE_REPLAY` 未关闭时写入，内容是
  已校验输出与摘要；不进审计 JSONL。缓存按**审计文件绝对路径**命名空间隔离：同目录下
  不同审计文件即使请求键相同也不能互相回放。

## 4 响应协议

```json
{
  "protocol_version": "model-inference/v1",
  "request_id": "growth-2026-12-02-0001",
  "invocation_id": "MI6f1c...",
  "status": "success",
  "provider": "codex",
  "requested_model": "gpt-6.2-sol",
  "actual_model": "gpt-6.2-sol",
  "identity_verified": true,
  "fallback_used": false,
  "output": {"title": "...", "problem": "...", "recommended_actions": ["..."]},
  "request_digest": "sha256(canonical normalized request)",
  "response_digest": "sha256(canonical output)",
  "duration_ms": 1234,
  "token_usage": {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
  "error": null,
  "phases": {
    "request_accepted": true,
    "call_sent": true,
    "model_returned": true,
    "output_validated": true,
    "success": true
  },
  "duplicate_request": false,
  "replayed": false,
  "replay_of": "",
  "retry_of": "",
  "origin_invocation": "MI6f1c...",
  "cache_written": true,
  "previous": null,
  "caller_trust": {
    "level": "declared",
    "authenticated": false,
    "allowlist_source": "env",
    "note": "caller 由调用方声明；允许列表只防误用，不构成身份认证"
  },
  "log_written": true,
  "log_error": ""
}
```

- `output`：有 `output_schema` 时为解析后的 JSON 值；无 schema 时为模型原始文本。
  校验失败时 `output=null`，避免调用方消费无效结果。`duplicate` 且可回放时回放首次
  已校验输出；不可回放时为 `null`。
- `request_digest` / `response_digest`：SHA-256，可用于调用方复核输入未被篡改、
  输出与摘要一致。失败且无输出时 `response_digest=""`。
- `phases` 明确区分“请求被接受”“调用已发出”“模型已返回”“输出已校验”“最终成功”；
  `duplicate` / `in_flight` / `unknown_outcome` 的 `call_sent=false`。
- `replayed` / `replay_of`：是否从本机缓存回放、回放指向**产生该结果的那次发送**的
  `invocation_id`（回放的前提是该次发送自身写了缓存）；`retry_of`：本次是接管
  哪次未知结果的重试；`origin_invocation`：该幂等键的首次调用（回放与重试都会带上）。
- `previous`：触发本次 `duplicate` / `unknown_outcome` 判定的上一条审计记录摘要（不含输出）。
- `caller_trust`：`level` 固定 `declared`，`authenticated` 固定 `false`；`allowlist_source`
  为 `file` / `file-rejected` / `file-unreadable` / `env` / `default`。这是安全边界声明，
  不是认证凭证。
- `error`：失败时为 `{code, message, retryable, http_status?, upstream_request_id?, trace_id?}`；
  `message` 已脱敏、截断，不回显输入/输出。

## 5 状态语义

| 状态 | 含义 |
| --- | --- |
| `success` | 请求模型产出通过校验的输出。 |
| `fallback_used` | 显式允许 fallback，备用模型产出通过校验的输出；不是主模型成功。 |
| `duplicate` | 同一幂等键已完成；本次未发起新调用。可回放时带首次输出，否则 `output=null`。 |
| `in_flight` | 同一幂等键正由另一进程执行；本次未发起新调用。 |
| `unknown_outcome` | 同一幂等键上次结果不可证明；本次未发起新调用，需 `allow_retry=true` 才重试。 |
| `identity_mismatch` | 上游回显模型与请求模型不一致；回复被拒绝。 |
| `identity_unverified` | 上游没有可信 `model` 元数据；回复被拒绝。 |
| `model_unavailable` | 上游不可用、认证/额度/路由/网络故障。 |
| `timeout` | 客户端超时；结果未知，未重试。 |
| `cancelled` | 调用被中断；结果未知，未重试。 |
| `output_invalid` | 输出不是合法 JSON，或不符合 `output_schema`，或超过大小限制。 |
| `invalid_request` | 协议/字段/Schema/幂等冲突错误；未发送请求。 |
| `caller_not_authorized` | 调用方不在本机允许列表；未发送请求。 |
| `failed` | 其它本地/上游失败（如非良性输出条目、并发上限；审计不可写或请求锁不可用时未发送）。 |

## 6 模型身份与 fallback

- `requested_model` 来自请求（默认 `gpt-6.2-sol`）；`actual_model` 只取上游响应的
  `model` 字段，不采信模型自述。
- `identity_verified=true` 仅当 `actual_model` 非空且等于本次实际请求的模型。
- 默认 `require_exact_model=true`：绝不 fallback；主模型失败即返回真实失败状态。
- `require_exact_model=false`：仅当 `fallback_decision` 判定为可归因的模型级/传输级
  故障时，由 `gpt-6.2-astra` 接管一次；认证、账户额度、请求构造、输出质量错误不回退。
  接管成功返回 `fallback_used` 且 `actual_model=gpt-6.2-astra`；接管失败保留真实失败
  状态并置 `fallback_used=true`。
- 上游未经请求返回其它模型 → `identity_mismatch`；没有 `model` 元数据 →
  `identity_unverified`。两者都不消费输出。

## 7 输出 Schema 子集

v1 支持：

- `type`（字符串或类型数组）、`enum`、`const`；
- `properties`、`required`、`additionalProperties`（布尔或 Schema）；
- `items`（Schema 或数组）、`minItems`、`maxItems`；
- `minLength`、`maxLength`、`pattern`；
- `minimum`、`maximum`、`exclusiveMinimum`、`exclusiveMaximum`；
- `allOf`、`anyOf`、`oneOf`、`not`。

不支持：任何 `$ref`（本地或远程）、`$dynamicRef`、远程 `$schema` 解析、自定义
`format` 校验。未知关键字按 JSON Schema 惯例忽略；需要更强契约时由调用方在拿到
`output` 后自行二次校验。

## 8 数据安全与调用方责任

- 未声明 `data_classification` 直接拒绝。
- 只允许本机 CPA（`http(s)://127.0.0.1:8317`，`/v1` 可选，无 userinfo/query/fragment）。
- 不读取、不复制、不回显 Provider 密钥；凭据沿用 Copilot 既有的本机解析链。
- 提示词注入防护：`instructions` 与 `input` 分区；系统约束明确把 `input` 当作数据，
  禁止工具与外部访问；但这不是对恶意内容的语义保证，调用方仍需自行净化不可信输入。
- 本机并发槽位默认 2（`COPILOT_MODEL_INFERENCE_MAX_CONCURRENCY`，1–8），拿不到槽位
  不发请求。
- 调用方允许列表：优先读 `COPILOT_MODEL_INFERENCE_CALLERS_FILE` 指向的文件（必须属当前
  OS 用户、且不向组/其他用户开放，否则整份拒绝，`allowlist_source=file-rejected`）；
  否则读 `COPILOT_MODEL_INFERENCE_CALLERS`（逗号分隔）；都未设置时只允许
  `copilot-internal`。外部系统接入前必须由运维显式加入。
- **允许列表不是身份认证**：`caller` 由调用方声明并原样记录，允许列表只是本机部署期的
  防误用护栏；同一 OS 用户可设置该环境变量，因此它不能替代操作系统/容器级隔离、独立
  服务账户或网关鉴权。响应与审计里的 `caller_trust` 固定 `level=declared`、
  `authenticated=false`，不会把可伪造的声明包装成认证。需要强身份时，应在 Copilot
  之外收紧可执行入口。
- 调用记录：默认 `~/.zcode/skills/copilot/.audit/model-inference.jsonl`，可用
  `COPILOT_MODEL_INFERENCE_AUDIT` 或 `--audit-log` 覆盖；文件权限 0600，目录 0700。
  记录字段：`invocation_id`、`request_id`、`caller`、`task_type`、`provider`、
  `requested_model`、`actual_model`、`identity_verified`、`fallback_used`、
  `request_digest`、`response_digest`、`status`、`duration_ms`、`token_usage`、
  `invoked_at`、`error_code`、`data_classification`、`phases`、`duplicate_request`、
  `replayed`、`replay_of`、`retry_of`、`origin_invocation`、`allow_retry`、
  `caller_trust`。不含原始输入/输出/指令；回放缓存单独存放，不进审计。

## 9 最小接入示例

```python
import json
import subprocess

request = {
    "protocol_version": "model-inference/v1",
    "request_id": "growth-2026-12-02-0001",
    "caller": "app-growth-engine",
    "task_type": "growth_insight",
    "instructions": "只根据 input 解释，不得改写数值。",
    "input": {"facts": [], "question": "示例问题"},
    "output_schema": {
        "type": "object",
        "required": ["title"],
        "properties": {"title": {"type": "string"}},
        "additionalProperties": False,
    },
    "data_classification": "internal",
    "require_exact_model": True,
    "timeout": 120,
}
proc = subprocess.run(
    ["copilot_dispatch.py", "model", "infer", "--input", "-"],
    input=json.dumps(request), text=True, capture_output=True,
    env={"COPILOT_MODEL_INFERENCE_CALLERS": "app-growth-engine"},
)
response = json.loads(proc.stdout)  # 失败时也有完整响应
if response["status"] != "success":
    raise RuntimeError(response["error"])
if not response["identity_verified"]:
    raise RuntimeError("模型身份未验证")
print(response["output"])
```

## 10 幂等与“未发送”边界（v9.22 修正）

- 幂等只针对**可能已被上游受理**的记录：`phases.call_sent=true` 的 success / timeout /
  cancelled / unknown_outcome 等。
- 请求构造与校验类失败（例如同 `request_id` 不同内容导致的 `request_id_conflict`）
  **没有发出请求**，不构成幂等状态，也不阻塞后续合法重试；这些失败仍写入审计，
  可审计、可统计。旧版本审计行没有 `phases` 字段时按“已发送”保守处理。
- 修复原因：一次改参数的失败重试曾让该 `request_id` 永久冲突（真实事故，见任务
  记录 `host-c2-interruption.md` / `host-c2-addendum.md`）。

### 10.1 写前意图记录（v9.22.x：关闭“发出后、落账前被中断”窗口）

- 真正 `poster()` 之前，在同一**逻辑请求（`caller` + `request_id`）**的锁内先持久化
  发送意图：先写 `status=prepared`（`phases.call_sent=false`，“可证明尚未发送”），再写
  `status=dispatched`（`phases.call_sent=true`，“已发送或可能已发送”），落盘成功后才
  进入 `poster()`。进程在发送后、终态落盘前被 `SIGKILL` 时，磁盘上一定留有 `dispatched`
  行，恢复重放**不会被当成全新请求静默重发**。
- **锁域按逻辑请求而非含 digest 的缓存键**（v9.22.x）：并发锁键是
  `sha256(caller + request_id)`，回放缓存键仍是 `sha256(caller + request_id + digest)`。
  同 `request_id`、不同内容的并发请求若用含 digest 的键取锁，会各自拿到不同的锁、同时越过
  冲突检查并各发一次真实请求（对抗性反例）；按 `caller + request_id` 取锁后，先到者持锁
  发送、后到者拿不到锁返回 `in_flight` 不发送，串行重试才读到 `request_id_conflict`。
- 恢复语义（复用 `_read_previous(sent_only=True)` 与现有 `duplicate` /
  `in_flight` / `unknown_outcome` 定义，不新增状态）：
  - 最后一条已发送记录是 `dispatched`（非终态）：默认 `unknown_outcome`（exit 7，不重发），
    仅显式 `allow_retry=true` 才允许一次新请求；
  - 只有 `prepared`（`call_sent=false`）被 `sent_only` 跳过：视为“可证明未发送”，允许直接发送；
  - 终态记录：按既有规则回放或 `duplicate_result_unavailable`。
- **结果恢复**：若上一条是 `dispatched`（终态审计丢失），但本机已有该逻辑键的成功回放缓存，
  直接回放缓存（`status=duplicate`、`replayed=true`），既不重复计费也不丢结果。缓存必须由
  该 `dispatched` 记录自身的 `invocation_id` 写入：只匹配请求键会把同目录其他审计文件/
  其他尝试的结果认给本次发送。
- **读取失败保护**：审计文件存在但不可读（权限/IO 错误/内容不是合法 UTF-8/**含损坏行**）时抛
  内部 `AuditReadError`，按 `error.code=audit_unreadable`、`status=unknown_outcome` 保护性停止，
  **不**把“读不到”当作“没发过”而放行新请求；文件不存在或路径中间分量非目录（ENOTDIR，
  该路径不可能有任何记录）才按全新请求处理，且随后的意图落盘会 fail-closed，因此不会在
  “确无历史”时变成一次无保护发送。`phases.call_sent` 缺失或不是显式布尔 `false` 时按
  “已发送”保守处理。
- **发送前失败一律 fail-closed**（v9.22.x）：意图落盘失败（审计目录不可写）→
  `error.code=audit_write_failed`、`status=failed`，**不发送**；请求锁无法建立（缺少
  `fcntl`、锁目录不可写、`flock` 报非竞争错误）→ `error.code=lock_unavailable`、
  `status=failed`，**不发送**。只有 `flock` 明确返回“锁被占用”（`BlockingIOError`）
  才按 `in_flight` 上报。上述失败都 `retryable=true`：修复目录权限后用同一 `request_id`
  重试即可，不产生费用。
  响应里的 `idempotency_degraded` 字段保留只为兼容既有消费者，新调用恒为 `false`——
  新行为不再存在“降级仍发送”的路径。
- **并发槽位在写意图之前取得**（v9.22.x）：无可用槽位时根本不写 `prepared`/`dispatched`，
  只落一条 `call_sent=false` 的失败终态，重试不会被误判为“上次结果未知”。
- **终态在请求锁内落盘**（v9.22.x）：已真实发送的调用，其终态审计行在仍持有请求锁时写入。
  否则并发的同 `request_id` 请求可能在终态写入前读到 `dispatched`，配合 `allow_retry`
  再发一次真实调用。终态写入失败时磁盘保留 `dispatched` 作为保守依据（恢复判 unknown）。
  释放锁（`flock` unlock / close）时的 I/O 错误不会把已落盘的成功结果变成异常。
- 真实取证（2026-12-04，`SIGKILL` + 本机 CPA `usage_events` 对账）：发送后 6s `SIGKILL` →
  磁盘留 `prepared`+`dispatched`（无终态）、重放 `unknown_outcome`、CPA 无第二次计费；
  并发同键第二进程 `in_flight`、CPA 仅一次调用。
- **无法保证绝对 exactly-once**：`post_responses(url, key, body, timeout)` 传输签名固定、
  不透传幂等键/header，CPA/上游不支持真正幂等。本机制只保证“不静默重发、未知结果默认不重发”，
  `dispatched` 落盘与真正发送之间仍有极窄“落盘但未发出”的窗口（会保守按 unknown 处理，
  可能多耗一次显式 `allow_retry`，但不会重复计费）。

## 11 兼容策略

- `protocol_version` 是唯一版本入口；不兼容变更提升主版本，不复用 v1 名称。
- 新增可选响应字段属于向后兼容；调用方应忽略未知字段、只依赖本文列出的字段。
- `output_schema` 的校验子集扩展属于向后兼容；收紧已有语义需提升协议版本。
- 幂等语义在 v1 内收紧过一次：同键重复请求由“再次调用并标记重复”改为“不再调用，
  回放或明确拒绝”。既有接入方若依赖旧行为，需要改为显式 `allow_retry=true` 才能重试；
  新增状态 `duplicate` / `in_flight` / `unknown_outcome` 与退出码 7 只影响重复请求路径。
- 本能力不改变 CONSULT / PLAN / REVIEW 的生命周期、认知义务、证据或 G1–G3 语义。
