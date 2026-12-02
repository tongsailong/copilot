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
| 0 | `success` |
| 2 | `invalid_request` / `caller_not_authorized` |
| 3 | `timeout` / `model_unavailable` / `failed` |
| 4 | `identity_mismatch` / `identity_unverified` |
| 5 | `output_invalid` |
| 6 | `fallback_used`（有可用输出，但不是主模型） |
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

请求整体 ≤512 KB；未知字段、缺失字段、类型错误一律 `invalid_request`，不静默忽略。

### 3.1 幂等语义

- 同一 `caller` + `request_id` + 相同规范化请求摘要：允许再次调用，响应
  `duplicate_request=true`；不缓存、不回放旧输出（避免持久化原始输出）。
- 同一 `caller` + `request_id` + 不同请求摘要：`invalid_request`，错误码
  `request_id_conflict`，不发送请求。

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
  "log_written": true,
  "log_error": ""
}
```

- `output`：有 `output_schema` 时为解析后的 JSON 值；无 schema 时为模型原始文本。
  校验失败时 `output=null`，避免调用方消费无效结果。
- `request_digest` / `response_digest`：SHA-256，可用于调用方复核输入未被篡改、
  输出与摘要一致。失败且无输出时 `response_digest=""`。
- `phases` 明确区分“请求被接受”“调用已发出”“模型已返回”“输出已校验”“最终成功”。
- `error`：失败时为 `{code, message, retryable, http_status?, upstream_request_id?, trace_id?}`；
  `message` 已脱敏、截断，不回显输入/输出。

## 5 状态语义

| 状态 | 含义 |
| --- | --- |
| `success` | 请求模型产出通过校验的输出。 |
| `fallback_used` | 显式允许 fallback，备用模型产出通过校验的输出；不是主模型成功。 |
| `identity_mismatch` | 上游回显模型与请求模型不一致；回复被拒绝。 |
| `identity_unverified` | 上游没有可信 `model` 元数据；回复被拒绝。 |
| `model_unavailable` | 上游不可用、认证/额度/路由/网络故障。 |
| `timeout` | 客户端超时；结果未知，未重试。 |
| `cancelled` | 调用被中断；结果未知，未重试。 |
| `output_invalid` | 输出不是合法 JSON，或不符合 `output_schema`，或超过大小限制。 |
| `invalid_request` | 协议/字段/Schema/幂等冲突错误；未发送请求。 |
| `caller_not_authorized` | 调用方不在本机允许列表；未发送请求。 |
| `failed` | 其它本地/上游失败（如非良性输出条目、并发上限）。 |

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
- 调用方允许列表：`COPILOT_MODEL_INFERENCE_CALLERS`（逗号分隔）；未设置时只允许
  `copilot-internal`。外部系统接入前必须由运维显式加入。
- **允许列表不是身份认证**：`caller` 由调用方声明并原样记录，允许列表只是本机部署期的
  防误用护栏；同一 OS 用户可设置该环境变量，因此它不能替代操作系统/容器级隔离、独立
  服务账户或网关鉴权。需要强身份时，应在 Copilot 之外收紧可执行入口。
- 调用记录：默认 `~/.zcode/skills/copilot/.audit/model-inference.jsonl`，可用
  `COPILOT_MODEL_INFERENCE_AUDIT` 或 `--audit-log` 覆盖；文件权限 0600，目录 0700。
  记录字段：`invocation_id`、`request_id`、`caller`、`task_type`、`provider`、
  `requested_model`、`actual_model`、`identity_verified`、`fallback_used`、
  `request_digest`、`response_digest`、`status`、`duration_ms`、`token_usage`、
  `invoked_at`、`error_code`、`data_classification`、`phases`、`duplicate_request`。
  不含原始输入/输出/指令。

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

## 10 兼容策略

- `protocol_version` 是唯一版本入口；不兼容变更提升主版本，不复用 v1 名称。
- 新增可选响应字段属于向后兼容；调用方应忽略未知字段、只依赖本文列出的字段。
- `output_schema` 的校验子集扩展属于向后兼容；收紧已有语义需提升协议版本。
- 本能力不改变 CONSULT / PLAN / REVIEW 的生命周期、认知义务、证据或 G1–G3 语义。
