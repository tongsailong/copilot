#!/usr/bin/env python3
"""Copilot copilot_policy module (V13.0.0 refactor)."""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import os
import re
import urllib.parse
from lib_common import redact as _redact_text
from copilot_common import MAX_ERROR_DETAIL, _text

SCHEMA_VERSION = "copilot-sol/v1"
CONSULT_SCHEMA_V1 = "copilot-sol-consult/v1"
REVIEW_SCHEMA_V1 = "copilot-sol-final-review/v1"
CONSULT_SCHEMA = "copilot-sol-consult/v2"
REVIEW_SCHEMA = "copilot-sol-final-review/v2"
CONSULT_SCHEMAS = (CONSULT_SCHEMA, CONSULT_SCHEMA_V1)
REVIEW_SCHEMAS = (REVIEW_SCHEMA, REVIEW_SCHEMA_V1)
INTERFACE_V5_SINCE = (11, 5, 0)
PROVIDER = "codex"
ASTRA_MODEL = "gpt-6.3-astra"
DEFAULT_MODEL = "gpt-6.3-astra-medium"
LEGACY_PRIMARY_MODEL = "gpt-6.2-sol"
FALLBACK_MODELS = (ASTRA_MODEL, LEGACY_PRIMARY_MODEL)
EXPLICIT_MODELS = FALLBACK_MODELS
SUPPORTED_MODELS = (DEFAULT_MODEL,) + EXPLICIT_MODELS
MODEL = DEFAULT_MODEL
FALLBACK_MODEL = FALLBACK_MODELS[0]
MODEL_ALIASES = {DEFAULT_MODEL: ASTRA_MODEL}
FALLBACK_ENV = "COPILOT_SOL_FALLBACK"
MAX_MODEL_ATTEMPTS = 1 + len(FALLBACK_MODELS)
MODEL_ENV = "COPILOT_SOL_MODEL"
BASE_URL = "http://127.0.0.1:8317/v1"
BASE_URL_ENVS = ("COPILOT_SOL_BASE_URL", "COPILOT_COGNITION_BASE_URL")
ENDPOINT = "/responses"
REASONING_EFFORT = "medium"
FALLBACK_REASONING_EFFORT = "high"
LEGACY_REASONING_EFFORT = "high"
MODEL_REASONING_EFFORTS = {
    DEFAULT_MODEL: REASONING_EFFORT,
    ASTRA_MODEL: REASONING_EFFORT,
    LEGACY_PRIMARY_MODEL: FALLBACK_REASONING_EFFORT,
}
EFFORT_CHANGE_VERSION = (11, 18, 0)
REASONING_MODE = "standard"
CALL_MODES = ("CONSULT", "REVIEW")
COGNITIVE_MODES = ("CONSULT",)
LEGACY_MODE_ALIASES = {"THINK": "CONSULT", "PLAN": "CONSULT"}
API_KEY_ENV = "CUSTOM_127_API_KEY"
ZCODE_PROVIDER_FILE = os.path.expanduser("~/.zcode/v2/provider_config.json")
REASONIX_ENV_FILE = os.path.expanduser("~/.reasonix/.env")
DEFAULT_TIMEOUT = 300.0
# V14：逻辑调用端到端等待预算（秒）。单次尝试仍受 DEFAULT_TIMEOUT 约束；
# 每次尝试 timeout 取「单次上限」与「预算剩余」的较小值。510s 保留 V13 已知
# 约 484s 的「主模型超时 → 第一备用成功」挽救链，不宣称是已证最优默认。
DEFAULT_TOTAL_TIMEOUT = 510.0
MIN_ATTEMPT_BUDGET = 1.0
DEFAULT_MAX_OUTPUT_TOKENS = 24000
MAX_MATERIALS_CHARS = 400_000
WARN_MATERIALS_CHARS = 200_000
CONSULT_MAX_MATERIALS_CHARS = 160_000
CONSULT_WARN_MATERIALS_CHARS = 90_000
MATERIALS_LIMITS = {"CONSULT": CONSULT_MAX_MATERIALS_CHARS,
                    "REVIEW": MAX_MATERIALS_CHARS}
MATERIALS_WARN = {"CONSULT": CONSULT_WARN_MATERIALS_CHARS,
                  "REVIEW": WARN_MATERIALS_CHARS}
IMAGE_MAX_COUNT = 6
IMAGE_MAX_BYTES = 8 * 1024 * 1024
IMAGE_MAX_TOTAL_BYTES = 24 * 1024 * 1024
IMAGE_MIMES = ("image/png", "image/jpeg", "image/webp")
BENIGN_OUTPUT_TYPES = {"message", "reasoning"}
TOOL_KEYS = ("tools", "functions", "parallel_tool_calls", "tool_resources",
             "tool_config")
UNSUPPORTED_PARAMS = ("temperature", "top_p", "top_logprobs", "logprobs",
                      "frequency_penalty", "presence_penalty")
SEVERITIES = ("blocking", "major", "minor", "info")
SEVERITY_ALIASES = {"critical": "blocking"}
VERDICTS = ("partial", "pass", "blocked")
LEGACY_VERDICT_ALIASES = {"continue": "partial"}
CRITERION_STATUSES = ("met", "not_met", "unverified")
CRITERION_OWNERS = ("model", "executor", "tool")
CRITERION_CHECKS = ("review_identity", "candidate_binding")
FINDING_KINDS = ("defect", "evidence_gap", "process", "improvement", "limitation")
FINDING_KINDS_BLOCKING = ("defect", "evidence_gap")
FINDING_SCOPES = ("in_scope", "adjacent_risk", "out_of_scope")
NEXT_STEP_ACTIONS = ("stop", "self_verify", "targeted_rereview",
                     "rethink_approach", "split_followup", "user_decision")
HISTORY_STATUSES = ("resolved", "open", "unverifiable", "reopened")
REVIEW_CONTEXT_SCHEMA = "copilot-review-context/v1"
def normalize_verdict(value: object) -> str:
    """把小写裁定词归一到三态；未知值与空值返回空串（由调用方失败关闭）。"""
    text = str(value or "").strip().lower()
    text = LEGACY_VERDICT_ALIASES.get(text, text)
    return text if text in VERDICTS else ""
EXIT_OK, EXIT_USAGE, EXIT_UPSTREAM, EXIT_TIMEOUT, EXIT_TOOLCALL = 0, 2, 3, 4, 5
EXIT_SHAPE, EXIT_AUDIT, EXIT_QUOTA, EXIT_IDENTITY = 6, 7, 8, 9
def _safe_detail(value: object, limit: int = MAX_ERROR_DETAIL) -> str:
    """脱敏并限长错误详情；用于上游正文、异常文本与非受控字段。"""
    text = _redact_text(str(value or ""))
    if len(text) > limit:
        text = text[:limit] + "…(truncated)"
    return text
def _safe_url(raw: object) -> str:
    """只保留 scheme/host/port；丢弃 userinfo、路径、查询参数与片段。"""
    try:
        parsed = urllib.parse.urlsplit(str(raw or ""))
        port = f":{parsed.port}" if parsed.port else ""
    except ValueError:
        return "<invalid-url>"
    return f"{parsed.scheme}://{parsed.hostname or ''}{port}"
class CognitionError(Exception):
    """认知调用错误基类；`exit_code` 是调用方应返回的进程退出码。

    除错误码与详情外，错误对象还携带可机器判读的上游事实：HTTP 状态、上游错误码、
    Retry-After、请求/追踪 ID 与稳定分类 `error_class`。这些字段只用于诊断与退避
    判断，不改变"单次请求、不自动重试、不切换 Provider"的语义，也不构成成功证据。
    """

    exit_code = EXIT_UPSTREAM

    def __init__(self, code: str, detail: str = "", *,
                 http_status: int | None = None,
                 retry_after: int | None = None,
                 retry_after_raw: str = "",
                 upstream_code: str = "",
                 error_class: str = "",
                 request_id: str = "",
                 trace_id: str = "",
                 response_received: bool = False):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail
        self.http_status = http_status
        self.retry_after = retry_after
        # 原始 Retry-After 文本（可能是 HTTP-date）：数值化后仍保留原值供审计。
        self.retry_after_raw = str(retry_after_raw or "")
        self.upstream_code = str(upstream_code or "")
        self.error_class = str(error_class or "")
        self.request_id = str(request_id or "")
        self.trace_id = str(trace_id or "")
        # 收到过 HTTP 响应（哪怕是错误响应）时发送事实是确定的；只有客户端
        # 超时/网络异常才保持 unknown。urllib 无法证明字节是否出站，但可以证明
        # 是否读到了响应。
        self.response_received = bool(response_received)
        self.request_attempted = False
        self.send_observed = ("response_received" if self.response_received
                              else "not_attempted")
class CognitionUsageError(CognitionError):
    exit_code = EXIT_USAGE
class CognitionUpstreamError(CognitionError):
    exit_code = EXIT_UPSTREAM
class CognitionTimeoutError(CognitionError):
    exit_code = EXIT_TIMEOUT
class CognitionToolCallError(CognitionError):
    exit_code = EXIT_TOOLCALL
class CognitionResponseError(CognitionError):
    exit_code = EXIT_SHAPE
class CognitionAuditError(CognitionError):
    exit_code = EXIT_AUDIT
class CognitionQuotaError(CognitionError):
    exit_code = EXIT_QUOTA
class CognitionIdentityError(CognitionError):
    exit_code = EXIT_IDENTITY
class CognitionReasoningError(CognitionError):
    """上游回显的推理强度/模式与请求不一致：Provider 覆盖参数，拒绝消费。"""

    exit_code = EXIT_IDENTITY
UPSTREAM_OVERLOADED = "upstream_overloaded"
UPSTREAM_STREAM_TIMEOUT = "upstream_stream_timeout"
UPSTREAM_CREDENTIAL_COOLING = "upstream_credential_cooling"
UPSTREAM_AUTH = "upstream_auth"
UPSTREAM_RATE_LIMIT = "upstream_rate_limit"
UPSTREAM_SERVER = "upstream_server_error"
UPSTREAM_CLIENT = "upstream_client_error"
CLIENT_TIMEOUT = "client_timeout"
NETWORK_ERROR = "network_error"
RESPONSE_INCOMPLETE = "response_incomplete"
ERROR_CLASS_CODE = {
    UPSTREAM_OVERLOADED: "cognition_upstream_overloaded",
    UPSTREAM_STREAM_TIMEOUT: "cognition_upstream_stream_timeout",
    UPSTREAM_CREDENTIAL_COOLING: "cognition_upstream_credential_cooling",
    UPSTREAM_AUTH: "cognition_upstream_auth",
    UPSTREAM_RATE_LIMIT: "cognition_quota",
    UPSTREAM_SERVER: "cognition_upstream_server_error",
    UPSTREAM_CLIENT: "cognition_upstream_client_error",
}
ERROR_CLASS_LABEL = {
    UPSTREAM_OVERLOADED: "上游模型容量过载",
    UPSTREAM_STREAM_TIMEOUT: "上游流在完成前断开",
    UPSTREAM_CREDENTIAL_COOLING: "CPA 凭据冷却窗口内本地拒绝",
    UPSTREAM_AUTH: "上游认证失败",
    UPSTREAM_RATE_LIMIT: "上游限流/配额",
    UPSTREAM_SERVER: "上游 5xx 错误",
    UPSTREAM_CLIENT: "上游拒绝请求本身（4xx）",
    CLIENT_TIMEOUT: "客户端等待超时",
    NETWORK_ERROR: "网络/传输错误",
    RESPONSE_INCOMPLETE: "响应不完整或不可消费",
}
UPSTREAM_RETRYABLE_CLASSES = frozenset({
    UPSTREAM_OVERLOADED, UPSTREAM_CREDENTIAL_COOLING, UPSTREAM_SERVER,
})
class CognitionOverloadedError(CognitionUpstreamError):
    """上游容量过载（`server_is_overloaded` / 529 / 503 过载）。"""
class CognitionStreamTimeoutError(CognitionUpstreamError):
    """上游流在 `response.completed` 之前断开（HTTP 408 / `request_timeout`）。"""
class CognitionCredentialCoolingError(CognitionUpstreamError):
    """CPA 凭据冷却导致的本地 503（`auth_unavailable`）。

    这是调度结果而不是认证失效：不得据此轮换凭据、更换 Provider 或判定账号
    认证不可用；只按上游 Retry-After 推迟下一次请求。
    """
class CognitionAuthError(CognitionUpstreamError):
    """上游认证失败（401/403）；需人工核实，不自动重试、不切换 Provider。"""
class CognitionUpstreamClientError(CognitionUpstreamError):
    """上游拒绝了请求本身（4xx，非认证/限流）；请求构造需要检查。"""
_UPSTREAM_ERROR_CLASSES = {
    UPSTREAM_OVERLOADED: CognitionOverloadedError,
    UPSTREAM_STREAM_TIMEOUT: CognitionStreamTimeoutError,
    UPSTREAM_CREDENTIAL_COOLING: CognitionCredentialCoolingError,
    UPSTREAM_AUTH: CognitionAuthError,
    UPSTREAM_RATE_LIMIT: CognitionQuotaError,
    UPSTREAM_SERVER: CognitionUpstreamError,
    UPSTREAM_CLIENT: CognitionUpstreamClientError,
}
FALLBACK_ERROR_CLASSES = frozenset({
    UPSTREAM_OVERLOADED,      # server_is_overloaded / 529
    UPSTREAM_STREAM_TIMEOUT,  # 408 / 流在 response.completed 之前断开
    UPSTREAM_SERVER,          # 500 / 502 / 503 / 504 等 5xx
    CLIENT_TIMEOUT,           # 客户端等待超时（结果未知，按不确定性记录）
    NETWORK_ERROR,            # 连接失败 / 连接重置 / 传输中断
    RESPONSE_INCOMPLETE,      # 响应截断、非完整、协议层损坏
})
FALLBACK_ERROR_CODES = frozenset({"cognition_model_identity_mismatch"})
MODEL_LEVEL_RATE_LIMIT_CODES = frozenset({"model_cooldown"})
NO_FALLBACK_ERROR_CLASSES = frozenset({
    UPSTREAM_AUTH, UPSTREAM_CREDENTIAL_COOLING, UPSTREAM_CLIENT,
})
ACCOUNT_QUOTA_ERROR_CODES = frozenset({
    "usage_limit_reached", "insufficient_quota", "quota_exceeded",
    "billing_hard_limit_reached", "billing_not_active",
})
AUTH_ERROR_CODES = frozenset({
    "invalid_api_key", "invalid_organization", "account_deactivated",
})
TERMINAL_REFUSAL_ERROR_CODES = frozenset({
    "content_policy_violation", "content_filter", "moderation_blocked",
    "safety_blocked", "user_canceled", "cancelled_by_user",
    "request_canceled",
})
def fallback_enabled() -> bool:
    """兜底开关（运维例外用）：`COPILOT_SOL_FALLBACK=off` 关闭。"""
    value = str(os.environ.get(FALLBACK_ENV) or "").strip().lower()
    return value not in ("off", "0", "false", "no")
def allowed_response_models(model: str) -> tuple[str, ...]:
    """某次请求允许上游回显的模型名集合（本名 + 严格白名单别名 canonical 名）。"""
    name = str(model or "").strip()
    if not name:
        return ()
    values = [name]
    canonical = MODEL_ALIASES.get(name)
    if canonical and canonical not in values:
        values.append(canonical)
    return tuple(values)
def fallback_models(requested: str = "") -> tuple[str, ...]:
    """本次请求在合格故障发生时按顺序接管的备用模型；不可回退时返回空元组。

    只有“实际请求的是默认模型且兜底未关闭”才成立：显式选择备用模型
    （`COPILOT_SOL_MODEL`）时不再反向回退，避免绕圈。每级最多一次、顺序固定。
    """
    if not fallback_enabled():
        return ()
    if resolve_model(requested) != DEFAULT_MODEL:
        return ()
    return tuple(FALLBACK_MODELS)
def fallback_model(requested: str = "") -> str:
    """第一备用模型（兼容旧调用）；完整有序链由 `fallback_models()` 返回。"""
    chain = fallback_models(requested)
    return chain[0] if chain else ""
def fallback_decision_outcome(error_class: object, error_code: object,
                              upstream_code: object) -> tuple[bool, str]:
    """由失败事实唯一推导是否允许回退及稳定原因（单一策略来源）。

    调用路径与记录重放都调用本函数，保证“当时为什么回退”不能靠改写记录里的
    决策字段或原因蒙混过关；rule 只依赖失败分类/错误码/上游码。
    """
    cls = str(error_class or "")
    code = str(error_code or "")
    upstream = str(upstream_code or "")
    if cls in NO_FALLBACK_ERROR_CLASSES:
        return False, f"denied:{cls}"
    if cls == UPSTREAM_RATE_LIMIT:
        if upstream in MODEL_LEVEL_RATE_LIMIT_CODES:
            return True, f"allowed:{UPSTREAM_RATE_LIMIT}:{upstream}"
        # 账户额度耗尽、支付问题或无法归因的 429 一律不回退：换模型掩盖不了
        # 账户/公共通道问题。
        return False, "denied:account-quota-or-unknown-rate-limit"
    if cls in FALLBACK_ERROR_CLASSES:
        return True, f"allowed:{cls}"
    if code in FALLBACK_ERROR_CODES:
        return True, f"allowed:{code}"
    if not cls:
        # 解析/质量/参数类失败：换模型不会改善，且可能把质量问题掩盖成通道问题。
        return False, "denied:reply-quality-or-request"
    return False, f"denied:{cls}"


def fallback_decision(exc: object) -> dict:
    """一次失败是否允许换模型重试一次；返回事实与理由，不产生授权。

    `reason` 是稳定的机器可读原因（`allowed:*` / `denied:*`），直接进入调用记录，
    供审计判断“这次为什么没有回退”，而不是只能看到一句自然语言。
    """
    error_class = str(getattr(exc, "error_class", "") or "")
    error_code = str(getattr(exc, "code", "") or "")
    upstream_code = str(getattr(exc, "upstream_code", "") or "")
    facts = {"error_class": error_class, "error_code": error_code,
             "upstream_code": upstream_code, "http_status":
             getattr(exc, "http_status", None)}
    if not isinstance(exc, CognitionError):
        return {**facts, "allow": False, "reason": "denied:not-a-cognition-error"}
    allow, reason = fallback_decision_outcome(
        error_class, error_code, upstream_code)
    return {**facts, "allow": bool(allow), "reason": reason}
def effort_for_model(model: str = "") -> str:
    """模型固定的推理强度：Astra 系列（含主模型别名）为 medium，sol 保持 high。"""
    name = str(model or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    if name not in MODEL_REASONING_EFFORTS:
        raise CognitionUsageError(
            "cognition_model_unsupported",
            f"模型 {name!r} 不在支持列表（{', '.join(SUPPORTED_MODELS)}）；"
            "未发送请求。")
    return MODEL_REASONING_EFFORTS[name]
def validate_effort(effort: str, *, model: str = "") -> str:
    """按模型钉死推理强度：拒绝缺失、升档 high/xhigh/max 与降档 low。"""
    name = str(model or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    expected = effort_for_model(name)
    value = str(effort or "").strip().lower()
    if not value:
        raise CognitionUsageError(
            "cognition_effort_missing",
            f"未指定推理强度；模型 {name} 固定使用 {expected}，"
            "不允许缺失时依赖上游默认值。")
    if value == expected:
        return value
    raise CognitionUsageError(
        "cognition_effort_not_pinned",
        f"推理强度 {effort!r} 被拒绝：模型 {name} 固定 {expected}，"
        "不允许自动升档到 high/xhigh/max、降档到 low 或依赖默认值。")
def assert_reasoning_pinned(payload: dict, *, stage: str = "请求体") -> None:
    """出站请求必须显式携带该模型钉死的 effort：不依赖默认值，也不允许中途丢失。

    这是「实际调用构造 → Provider 适配 → 最终出站请求」三层里的硬校验：
    `build_payload` 在构造后调用一次，`_attempt` 在交给传输层之前再调用一次，
    任何适配/改写导致 `reasoning` 缺失或被改成其它档位都会在此失败关闭。
    `reasoning.mode` 若出现只能是 standard；本工具不把 effort 与 mode 混为一谈。
    """
    payload_model = (str(payload.get("model") or "").strip()
                     if isinstance(payload, dict) else "") or DEFAULT_MODEL
    expected = effort_for_model(payload_model)
    reasoning = payload.get("reasoning") if isinstance(payload, dict) else None
    if not isinstance(reasoning, dict):
        raise CognitionUsageError(
            "cognition_reasoning_missing",
            f"{stage} 缺少 reasoning 对象：正式 Copilot 调用必须显式携带 "
            f"effort={expected}，不依赖模型默认值。")
    effort = str(reasoning.get("effort") or "").strip().lower()
    if effort != expected:
        raise CognitionUsageError(
            "cognition_reasoning_effort_lost",
            f"{stage} 的 reasoning.effort={effort!r}：模型 {payload_model} 必须是 "
            f"{expected!r}，不允许依赖默认值、自动升档/降档或经适配层丢失。")
    if "mode" in reasoning and \
            str(reasoning.get("mode") or "").strip().lower() != REASONING_MODE:
        raise CognitionUsageError(
            "cognition_reasoning_mode_invalid",
            f"{stage} 的 reasoning.mode={reasoning.get('mode')!r}：只允许 "
            f"{REASONING_MODE!r}。")
def reasoning_evidence(*, request_sha256: str,
                       requested_effort: str = REASONING_EFFORT,
                       echo: dict | None = None,
                       echo_matched: bool = False) -> dict:
    """推理强度的证据分层：**请求参数已验证 ≠ 上游实际算力已独立验证**。

    - `level="request"`：出站请求显式携带模型钉死的 effort（主模型 medium /
      授权备用 high），并由 `request_sha256` 绑定到实际发送的 body。这只能证明
      「请求指定了该档位」。
    - `level="request+echo"`：上游回复额外回显了 `reasoning.effort/mode` 且与请求
      一致。回显只证明服务端接受并记录了该参数，仍不构成对实际推理算力的独立验证。

    因此 `actual_effort_independently_verified` 恒为 False；reasoning token 数量
    也不作为档位证据。上游缺失回显时按 `request` 记录，不得冒充上游已验证。
    """
    present = (isinstance(echo, dict)
               and bool(_text(echo.get("effort")).strip()))
    return {
        "level": "request+echo" if (present and echo_matched) else "request",
        "requested_effort": str(requested_effort or ""),
        "requested_mode": REASONING_MODE,
        "request_sha256": str(request_sha256 or ""),
        "upstream_echo": ({
            "effort": _text(echo.get("effort")).lower(),
            "mode": _text(echo.get("mode")).lower(),
        } if present else None),
        "upstream_echo_matched": bool(present and echo_matched),
        "actual_effort_independently_verified": False,
    }
def _quota_signal(status: int, payload: object) -> dict | None:
    code = ""
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            code = str(err.get("code") or err.get("type") or "")
        else:
            code = str(payload.get("code") or "")
    if status == 429 or code in ("usage_limit_reached", "model_cooldown"):
        return {"status": status, "code": code or "unknown"}
    return None
def _header_lookup(headers, name: str) -> str:
    """大小写不敏感地读取单个响应头；只返回值，不记录整组头。"""
    if headers is None:
        return ""
    try:
        value = headers.get(name)
        if value:
            return str(value).strip()
    except (AttributeError, TypeError):
        pass
    try:
        items = headers.items()
    except (AttributeError, TypeError):
        return ""
    target = name.lower()
    for key, value in items:
        if str(key).lower() == target and value:
            return str(value).strip()
    return ""
def _parse_retry_after_date(value: str) -> int | None:
    """RFC 7231 HTTP-date → 距现在的秒数（≥1）。

    时区缺失按 UTC 解释（HTTP-date 规定为 GMT）；已过去的时间或无法解析的值返回
    None，由本地退避策略兜底——不把过去时间当成"立即重试"，也不猜时区。
    """
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        delta = (parsed - datetime.now(timezone.utc)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return None
    if delta <= 0:
        return None
    return max(1, int(round(delta)))
def _retry_after_seconds(headers, payload: object,
                         raw_out: dict | None = None) -> int | None:
    """提取 Retry-After（秒），优先响应头，其次错误体里的 headers。

    支持三种形式：数值秒、`retry-after-ms`（毫秒）、RFC 7231 HTTP-date（换算为
    剩余秒数）。HTTP-date 已过期或取值无法解析时返回 None —— 由本地退避策略兜底，
    不猜测、不把过去时间当作"可以立刻重试"。

    `raw_out` 只用于保留原始头部值供审计追溯，不参与判定。
    """
    sources = [headers]
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            sources.append(err.get("headers"))
        sources.append(payload.get("headers"))
    seconds = None
    for source in sources:
        if source is None:
            continue
        try:
            items = list(source.items())
        except (AttributeError, TypeError):
            continue
        for key, value in items:
            key = str(key).lower()
            if key not in ("retry-after", "retry-after-ms"):
                continue
            text = str(value).strip()
            if raw_out is not None and key == "retry-after" and text \
                    and not raw_out.get("retry_after_raw"):
                raw_out["retry_after_raw"] = text
            try:
                number = float(text)
            except (TypeError, ValueError):
                if key == "retry-after":
                    dated = _parse_retry_after_date(text)
                    if dated is not None:
                        return dated
                continue
            if number <= 0:
                continue
            if key == "retry-after":
                return max(1, int(round(number)))
            if seconds is None:
                seconds = max(1, int(round(number / 1000.0)))
    return seconds
def _payload_error_message(payload: object) -> str:
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or "")
        if err:
            return str(err)
        return str(payload.get("message") or "")
    return ""
def _payload_error_code(payload: object) -> str:
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            return str(err.get("code") or "")
        return str(payload.get("code") or "")
    return ""
def classify_upstream_failure(status: int, payload: object) -> str:
    """把一次上游 HTTP 错误映射成稳定分类；只描述事实，不决定重试。

    顺序很重要：`auth_unavailable` 先于 5xx 判定，避免 CPA 冷却被当成认证失效；
    账户额度/认证/安全终止类结构化错误码先于 5xx 判定，避免被包在 502 里的账户或
    终止语义触发换模型；408/`request_timeout` 先于过载判定，保留"流在完成前断开"的语义。
    """
    code = _payload_error_code(payload).lower()
    message = (_payload_error_message(payload)
               + " " + (str((payload or {}).get("error") or "")
                        if isinstance(payload, dict) else "")).lower()
    text = f"{code} {message}"
    status = int(status or 0)
    if status == 429 or code in ("usage_limit_reached", "model_cooldown"):
        return UPSTREAM_RATE_LIMIT
    if "auth_unavailable" in text or "no auth available" in text:
        # 凭据冷却 / 调度结果：不是认证失效，不得据此轮换凭据或换 Provider。
        return UPSTREAM_CREDENTIAL_COOLING
    if code in ACCOUNT_QUOTA_ERROR_CODES or any(
            token in text for token in ACCOUNT_QUOTA_ERROR_CODES):
        # 被 5xx 外壳包裹的账户额度/支付错误仍是账户问题，不得换模型。
        return UPSTREAM_RATE_LIMIT
    if code in AUTH_ERROR_CODES or any(
            token in text for token in AUTH_ERROR_CODES):
        # 同理：包在 5xx 里的凭据/账户失效不是瞬时容量问题。
        return UPSTREAM_AUTH
    if code in TERMINAL_REFUSAL_ERROR_CODES or any(
            token in text for token in TERMINAL_REFUSAL_ERROR_CODES):
        # 安全终止/用户取消：请求本身被拒，换模型只会重复同一拒绝。
        return UPSTREAM_CLIENT
    if status == 408 or code == "request_timeout" \
            or "stream disconnected before completion" in text \
            or "stream closed before response.completed" in text:
        return UPSTREAM_STREAM_TIMEOUT
    if "server_is_overloaded" in text or "overloaded" in text or status == 529:
        return UPSTREAM_OVERLOADED
    if status in (401, 403):
        return UPSTREAM_AUTH
    if status in (400, 404, 405, 409, 422):
        return UPSTREAM_CLIENT
    return UPSTREAM_SERVER
def _upstream_failure_detail(status: int, upstream_code: str,
                             retry_after: int | None, payload: object,
                             error_class: str) -> str:
    """构造脱敏、限长的失败说明；保留诊断所需的原始状态与上游错误码。"""
    parts = [f"HTTP {status}",
             f"upstream_code={upstream_code or 'unknown'}",
             f"class={error_class}"]
    if retry_after:
        parts.append(f"Retry-After={retry_after}s")
    message = _payload_error_message(payload)
    if message:
        parts.append("upstream_message=" + _safe_detail(message, 160))
    hint = {
        UPSTREAM_OVERLOADED: "上游瞬时容量不足，不是本地认证或配置故障",
        UPSTREAM_STREAM_TIMEOUT: "上游流在 response.completed 之前断开，本次无有效回复",
        UPSTREAM_CREDENTIAL_COOLING: "CPA 凭据冷却窗口内的本地拒绝，不是认证失效，不轮换凭据",
        UPSTREAM_AUTH: "上游认证失败，需人工核实凭据",
        UPSTREAM_RATE_LIMIT: "上游限流/配额，按 Retry-After 等待",
        UPSTREAM_SERVER: "上游 5xx 错误",
        UPSTREAM_CLIENT: "上游拒绝请求本身，需检查请求构造",
    }.get(error_class, "上游错误")
    return f"{hint}（{'；'.join(parts)}）；未自动重试、未切换 Provider。"
def normalize_mode(mode: str) -> str:
    """归一大写并校验模式；未知模式失败关闭。历史 PLAN/THINK 归一到 CONSULT。

    新流程只产生 CONSULT 与 REVIEW 两种模式：CONSULT 是 ZCode 在工程任意阶段主动
    发起的现场咨询；REVIEW 是任务结束前的最终独立裁定。
    """
    value = str(mode or "").strip().upper()
    if value in CALL_MODES:
        return value
    if value in LEGACY_MODE_ALIASES:
        return LEGACY_MODE_ALIASES[value]
    raise CognitionUsageError(
        "cognition_mode_invalid",
        f"未知模式 {mode!r}；只接受 " + " / ".join(CALL_MODES) + "。")
def resolve_model(model: str = "") -> str:
    """模型解析：显式参数 > `COPILOT_SOL_MODEL` > 默认主模型；拒绝注册表外模型。

    默认主模型是 `gpt-6.3-astra-medium`。显式通道只为兼容旧环境变量/CLI 保留：
    解析出备用模型后仍会在正式调用入口被拒绝（不是另一种意见）。主模型发生可
    归因故障时由调用层按 `FALLBACK_MODELS` 顺序接管**同一次**调用：先
    `gpt-6.3-astra`，再 `gpt-6.2-sol`；不写默认值、不切换 Provider；每级最多
    一次，显式选择备用模型时不存在反向回退。
    """
    value = str(model or "").strip()
    if not value:
        value = str(os.environ.get(MODEL_ENV, "") or "").strip()
    if not value:
        value = DEFAULT_MODEL
    if value not in SUPPORTED_MODELS:
        raise CognitionUsageError(
            "cognition_model_unsupported",
            f"模型 {value!r} 不在支持列表（{', '.join(SUPPORTED_MODELS)}）；"
            f"默认模型是 {DEFAULT_MODEL}，未发送请求。")
    return value
def model_key(model: str = "", provider: str = "") -> str:
    """统计/隔离键：`provider:model`。"""
    return f"{str(provider or PROVIDER).strip()}:{resolve_model(model)}"
def primary_model_identity() -> str:
    """规范主模型标识：部署的默认主模型（经注册表校验）。"""
    return resolve_model(DEFAULT_MODEL)
def _version_tuple(value: str) -> tuple[int, ...]:
    """把 "11.3.0" 解析成 (11, 3, 0)；无法解析时返回空元组。"""
    parts = re.findall(r"\d+", str(value or ""))
    return tuple(int(part) for part in parts[:3])
PRIMARY_MODEL_HISTORY = (
    ((12, 1, 0), DEFAULT_MODEL),
    ((11, 8, 0), ASTRA_MODEL),
)
def record_expected_effort(record: dict, model: str) -> str:
    """按记录版本与模型判定应有的推理强度；历史记录保持 high 不改写。

    V11.18.0 起 Astra 系列（含主模型别名）为 medium、授权备用 sol 保持 high；
    更早记录（以及没有版本且请求指纹未含 reasoning_effort 的旧记录）主/备均为
    high。未知/未授权模型返回空串，由模型身份与主模型检查报错。
    """
    parsed = _version_tuple(record.get("copilot_version"))
    if parsed and parsed < EFFORT_CHANGE_VERSION:
        return LEGACY_REASONING_EFFORT
    inputs = record.get("request_inputs")
    new_style = (parsed >= EFFORT_CHANGE_VERSION) if parsed else (
        isinstance(inputs, dict)
        and bool(str(inputs.get("reasoning_effort") or "").strip()))
    if not new_style:
        return LEGACY_REASONING_EFFORT
    try:
        return effort_for_model(model)
    except CognitionUsageError:
        return ""
def primary_model_for_version(value: object) -> str:
    """记录生成时的主模型；版本缺失或不可解析时返回空串（历史口径未知）。"""
    parsed = _version_tuple(str(value or ""))
    if not parsed:
        return ""
    for since, model in PRIMARY_MODEL_HISTORY:
        if parsed >= since:
            return model
    return LEGACY_PRIMARY_MODEL
def primary_model_problems(record: dict, requested: str) -> list[str]:
    """主模型检查：按记录版本判定，版本缺失时接受已登记主模型。"""
    if not requested:
        return []
    expected = primary_model_for_version(record.get("copilot_version"))
    known_primary = {DEFAULT_MODEL, ASTRA_MODEL, LEGACY_PRIMARY_MODEL}
    if expected:
        return [] if requested == expected else ["model-not-primary"]
    return [] if requested in known_primary else ["model-not-primary"]
def _route_version(value: object) -> tuple[int, ...]:
    if isinstance(value, tuple):
        return value
    return _version_tuple(str(value or ""))
def authorized_fallback_models(requested: str,
                               record_version: object = "") -> tuple[str, ...]:
    """该请求在记录版本下允许的有序备用链（不含主模型）；不适用返回空元组。"""
    req = _text(requested)
    parsed = _route_version(record_version)
    if req == DEFAULT_MODEL:
        if parsed and parsed < (12, 1, 0):
            return ()
        return tuple(FALLBACK_MODELS)
    if req == ASTRA_MODEL:
        if parsed and parsed >= (12, 1, 0):
            return ()
        return (LEGACY_PRIMARY_MODEL,)
    return ()
def _strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def route_derived_problems(record: dict, requested: str, actual: str,
                           fallback_used: object,
                           attempts_rows: list | None) -> list[str]:
    """校验 V12.1+ 回退尝试链与全部派生字段的一致性。

    派生事实只能从尝试序列与版本化路由规则重建：行序号/层级/模型序列/成功位置/
    推理强度/回退原因/最终模型与 tier，以及 attempts_count、model_attempt_order、
    configured_fallback_models、fallback_model、fallback_tier、fallback_used。
    严格区分 int 与 bool；历史版本（<12.1.0）不要求这些新字段。
    """
    version = _route_version(record.get("copilot_version"))
    if version and version < (12, 1, 0):
        return []
    row_values = attempts_rows if isinstance(attempts_rows, list) else None
    derived_keys = ("fallback_tier", "fallback_model", "attempts_count",
                    "model_attempt_order", "configured_fallback_models",
                    "requested_effort", "fallback_reason")
    # 缺少版本字段的旧记录不强制新派生字段；但一旦出现新字段/新尝试行结构，
    # 就按 V12.1 严格校验，避免通过删掉版本绕过派生一致性检查。
    derived_present = any(key in record for key in derived_keys)
    row_new_shape = bool(row_values) and all(
        isinstance(item, dict) for item in row_values) and any(
        "fallback_tier" in item or "attempt_index" in item
        for item in row_values if isinstance(item, dict))
    required = version >= (12, 1, 0) or (
        not version and (derived_present or row_new_shape))
    if not row_values:
        return ["attempts-missing"] if required else []
    rows = row_values
    if any(not isinstance(item, dict) for item in rows):
        return ["attempts-row-invalid"]
    problems: list[str] = []
    if required:
        for key in derived_keys:
            if key not in record:
                problems.append(f"route-field-missing:{key}")
    chain = list(authorized_fallback_models(requested, version))
    configured_value = record.get("configured_fallback_models")
    configured_ok = False
    if required or configured_value is not None:
        if (isinstance(configured_value, list)
                and all(isinstance(item, str) for item in configured_value)
                and configured_value == chain[:len(configured_value)]):
            configured_ok = True
        else:
            problems.append("configured-fallback-models-mismatch")
    chain_used = list(configured_value) if configured_ok else chain
    expected_models = [requested, *chain_used]
    success_indices = [index for index, item in enumerate(rows)
                       if item.get("ok") is True]
    if len(success_indices) != 1:
        # 成功结果核验只负责拒绝“不是唯一终态成功”的链；失败链的证据完整性
        # 由 failure_route_problems 单独核验，不能在这里虚构成功索引继续推导。
        problems.append("route-success-count-invalid")
        return problems
    success_index = success_indices[0]
    if success_index != len(rows) - 1:
        problems.append("attempt-success-not-terminal")
    previous_reason: str | None = None
    for index, row in enumerate(rows):
        if row.get("ok") is not True and row.get("ok") is not False:
            problems.append(f"attempt-ok-invalid:{index + 1}")
        if required or "attempt_index" in row:
            value = row.get("attempt_index")
            if not _strict_int(value) or value != index + 1:
                problems.append(f"attempt-index-invalid:{index + 1}")
        if required or "fallback_tier" in row:
            value = row.get("fallback_tier")
            if not _strict_int(value) or value != index:
                problems.append(f"attempt-tier-invalid:{index + 1}")
        model = _text(row.get("model"))
        if not model or index >= len(expected_models) \
                or model != expected_models[index]:
            problems.append(f"attempt-model-sequence-mismatch:{index + 1}")
        expected_effort = (effort_for_model(model)
                           if model in SUPPORTED_MODELS else "")
        row_effort = _text(row.get("reasoning_effort"))
        if required or row_effort:
            if expected_effort and row_effort != expected_effort:
                problems.append(f"attempt-effort-mismatch:{index + 1}")
        is_last = index == len(rows) - 1
        if row.get("ok") is True:
            if index != success_index:
                problems.append(f"attempt-success-position-invalid:{index + 1}")
            if _text(row.get("model_resolved")) != actual:
                problems.append("attempt-success-model-echo-mismatch")
            expected_reason = previous_reason if index > 0 else ""
            row_reason = row.get("fallback_reason")
            if required or row_reason is not None:
                if _text(row_reason) != (expected_reason or ""):
                    problems.append("attempt-fallback-reason-mismatch")
        else:
            decision = row.get("fallback_decision")
            expected_allow, expected_reason = fallback_decision_outcome(
                row.get("error_class"), row.get("error"),
                row.get("upstream_code"))
            decision_allow = (decision.get("allow")
                              if isinstance(decision, dict) else None)
            decision_reason = (_text(decision.get("reason"))
                               if isinstance(decision, dict) else "")
            if isinstance(decision, dict) and not isinstance(
                    decision_allow, bool):
                problems.append("attempt-fallback-decision-invalid")
            if not is_last and index < len(expected_models) - 1:
                if not (expected_allow and decision_allow is True):
                    problems.append(f"attempt-fallback-decision-invalid:{index + 1}")
                elif decision_reason != expected_reason:
                    problems.append(
                        f"attempt-fallback-decision-reason-mismatch:{index + 1}")
                next_reason = expected_reason if expected_allow else None
                row_reason = row.get("fallback_reason")
                if required or row_reason is not None:
                    if _text(row_reason) != (previous_reason or ""):
                        problems.append("attempt-fallback-reason-mismatch")
                previous_reason = next_reason
            else:
                # 终态失败行（已到备用链末端或拒绝继续）也必须带与失败事实一致
                # 的授权/拒绝原因，防止只伪造 allow 标志。
                if (decision_allow is not expected_allow
                        or decision_reason != expected_reason):
                    problems.append(
                        f"attempt-fallback-decision-reason-mismatch:{index + 1}")
                row_reason = row.get("fallback_reason")
                if required or row_reason is not None:
                    if _text(row_reason) != (previous_reason or ""):
                        problems.append("attempt-fallback-reason-mismatch")
        if required and row.get("ok") is False and index == success_index:
            problems.append("attempt-failure-echo-invalid")
    expected_fallback = success_index > 0
    if isinstance(fallback_used, bool) and fallback_used != expected_fallback:
        problems.append("fallback-flag-not-derived-from-attempts")
    if required or derived_present:
        tier = record.get("fallback_tier")
        if (required or tier is not None) and (
                not _strict_int(tier) or tier != success_index):
            problems.append("fallback-tier-not-derived-from-attempts")
        fallback_model_value = record.get("fallback_model")
        expected_fallback_model = (_text(rows[success_index].get("model"))
                                   if expected_fallback else "")
        if (required or fallback_model_value is not None) and (
                not isinstance(fallback_model_value, str)
                or fallback_model_value != expected_fallback_model):
            problems.append("fallback-model-not-derived-from-attempts")
        count = record.get("attempts_count")
        if (required or count is not None) and (
                not _strict_int(count) or count != len(rows)):
            problems.append("attempts-count-not-derived-from-attempts")
        order = record.get("model_attempt_order")
        expected_order = [_text(item.get("model")) for item in rows]
        if (required or order is not None) and (
                not isinstance(order, list)
                or any(not isinstance(item, str) for item in order)
                or order != expected_order):
            problems.append("model-attempt-order-not-derived-from-attempts")
        configured = record.get("configured_fallback_models")
        if "configured-fallback-models-mismatch" not in problems:
            if (required or configured is not None) and (
                    not isinstance(configured, list)
                    or any(not isinstance(item, str) for item in configured)
                    or configured != chain_used):
                problems.append("configured-fallback-models-mismatch")
        requested_effort = record.get("requested_effort")
        expected_requested_effort = record_expected_effort(record, requested)
        if (required or requested_effort is not None) and \
                expected_requested_effort and _text(requested_effort) != \
                expected_requested_effort:
            problems.append("requested-effort-mismatch")
        fallback_reason = record.get("fallback_reason")
        if required or fallback_reason is not None:
            if expected_fallback:
                success_row_reason = rows[success_index].get("fallback_reason")
                if not isinstance(fallback_reason, str) or \
                        fallback_reason != _text(success_row_reason):
                    problems.append("fallback-reason-not-derived-from-attempts")
            elif fallback_reason not in ("", None):
                problems.append("fallback-reason-not-derived-from-attempts")
    return problems


def failure_route_problems(record: dict, requested: str,
                           attempts_rows: list | None) -> list[str]:
    """校验失败记录的尝试链与派生字段（失败证据完整性，不是成功结果有效性）。

    合法失败记录不虚构成功索引，也不套用成功终止约束：
    - 失败行逐行核对模型序列、层级、推理强度、错误分类推导出的回退决定/原因；
    - 唯一允许出现的 ok=True 行只能是非最后一行之后的终态“已收到回复但在
      后置核验被拒绝”（例如候选回显不符），且必须与记录实际模型一致；
    - 记录级 fallback_used/tier/model/count/order/fallback_reason 必须由尝试
      链推导，历史版本缺少新字段时保持兼容。
    成功结果核验（route_derived_problems）与失败证据核验共用同一策略来源
    fallback_decision_outcome；失败记录永远不能作为正式结论消费。
    """
    version = _route_version(record.get("copilot_version"))
    if version and version < (12, 1, 0):
        return []
    rows_value = attempts_rows if isinstance(attempts_rows, list) else None
    derived_keys = ("fallback_tier", "fallback_model", "attempts_count",
                    "model_attempt_order", "fallback_reason")
    derived_present = any(key in record for key in derived_keys)
    row_new_shape = bool(rows_value) and all(
        isinstance(item, dict) for item in rows_value) and any(
        "fallback_tier" in item or "attempt_index" in item
        for item in rows_value if isinstance(item, dict))
    strict = version >= (12, 1, 0) or (
        not version and (derived_present or row_new_shape))
    if not rows_value:
        if rows_value is None:
            return ["attempts-missing"] if strict else []
        rows: list[dict] = []
    else:
        if any(not isinstance(item, dict) for item in rows_value):
            return ["attempts-row-invalid"]
        rows = rows_value
    problems: list[str] = []
    if strict:
        for key in derived_keys:
            if key not in record:
                problems.append(f"route-field-missing:{key}")
        if version >= (13, 0, 0):
            for key in ("configured_fallback_models", "requested_effort"):
                if key not in record:
                    problems.append(f"route-field-missing:{key}")
    chain = list(authorized_fallback_models(requested, version))
    configured_value = record.get("configured_fallback_models")
    configured_ok = False
    if configured_value is not None or version >= (13, 0, 0):
        if (isinstance(configured_value, list)
                and all(isinstance(item, str) for item in configured_value)
                and configured_value == chain[:len(configured_value)]):
            configured_ok = True
        else:
            problems.append("configured-fallback-models-mismatch")
    else:
        configured_ok = True
    chain_used = list(configured_value) if configured_ok else chain
    expected_models = [requested, *chain_used]
    previous_reason = ""
    terminal_reason = ""
    success_rows: list[int] = []
    for index, row in enumerate(rows):
        ok_value = row.get("ok")
        if not isinstance(ok_value, bool):
            problems.append(f"attempt-ok-invalid:{index + 1}")
        if strict or "attempt_index" in row:
            value = row.get("attempt_index")
            if not _strict_int(value) or value != index + 1:
                problems.append(f"attempt-index-invalid:{index + 1}")
        if strict or "fallback_tier" in row:
            value = row.get("fallback_tier")
            if not _strict_int(value) or value != index:
                problems.append(f"attempt-tier-invalid:{index + 1}")
        model = _text(row.get("model"))
        if (not model or index >= len(expected_models)
                or model != expected_models[index]):
            problems.append(f"attempt-model-sequence-mismatch:{index + 1}")
        expected_effort = (effort_for_model(model)
                           if model in SUPPORTED_MODELS else "")
        row_effort = _text(row.get("reasoning_effort"))
        if strict or row_effort:
            if expected_effort and row_effort != expected_effort:
                problems.append(f"attempt-effort-mismatch:{index + 1}")
        is_last = index == len(rows) - 1
        row_reason = row.get("fallback_reason")
        if ok_value is True:
            success_rows.append(index)
            if not is_last:
                problems.append(
                    f"failure-attempt-success-not-terminal:{index + 1}")
            if _text(row.get("model_resolved")) != _text(
                    record.get("actual_model")):
                problems.append("attempt-success-model-echo-mismatch")
            if strict or row_reason is not None:
                if _text(row_reason) != previous_reason:
                    problems.append("attempt-fallback-reason-mismatch")
            terminal_reason = previous_reason
        elif ok_value is False:
            decision = row.get("fallback_decision")
            expected_allow, expected_reason = fallback_decision_outcome(
                row.get("error_class"), row.get("error"),
                row.get("upstream_code"))
            decision_allow = (decision.get("allow")
                              if isinstance(decision, dict) else None)
            decision_reason = (_text(decision.get("reason"))
                               if isinstance(decision, dict) else "")
            if isinstance(decision, dict) and not isinstance(
                    decision_allow, bool):
                problems.append("attempt-fallback-decision-invalid")
            if decision_allow is not expected_allow or (
                    decision_reason != expected_reason and
                    not (decision is None and not strict)):
                if not isinstance(decision, dict):
                    if strict:
                        problems.append(
                            f"attempt-fallback-decision-missing:{index + 1}")
                else:
                    problems.append(
                        f"attempt-fallback-decision-reason-mismatch:{index + 1}")
            if not is_last:
                if not (expected_allow and decision_allow is True):
                    problems.append(
                        f"attempt-fallback-decision-invalid:{index + 1}")
            if strict or row_reason is not None:
                if _text(row_reason) != previous_reason:
                    problems.append("attempt-fallback-reason-mismatch")
            if is_last:
                terminal_reason = expected_reason
            elif expected_allow:
                previous_reason = expected_reason
    if len(success_rows) > 1:
        problems.append("failure-attempt-success-count-invalid")
    fallback_value = record.get("fallback_used")
    if not isinstance(fallback_value, bool):
        problems.append("fallback-flag-invalid")
    expected_fallback = any(
        _text(item.get("model")) != requested for item in rows)
    if isinstance(fallback_value, bool) and fallback_value != expected_fallback:
        problems.append("fallback-flag-not-derived-from-attempts")
    expected_tier = (len(rows) - 1) if rows else 0
    if strict or record.get("fallback_tier") is not None:
        tier = record.get("fallback_tier")
        if not _strict_int(tier) or tier != expected_tier:
            problems.append("failure-fallback-tier-not-derived-from-attempts")
    expected_fallback_model = (
        _text(rows[-1].get("model")) if (expected_fallback and rows) else "")
    fallback_model_value = record.get("fallback_model")
    if strict or fallback_model_value is not None:
        if (not isinstance(fallback_model_value, str)
                or fallback_model_value != expected_fallback_model):
            problems.append("failure-fallback-model-not-derived-from-attempts")
    count = record.get("attempts_count")
    if strict or count is not None:
        if not _strict_int(count) or count != len(rows):
            problems.append("failure-attempts-count-not-derived-from-attempts")
    order = record.get("model_attempt_order")
    expected_order = [_text(item.get("model")) for item in rows]
    if strict or order is not None:
        if (not isinstance(order, list)
                or any(not isinstance(item, str) for item in order)
                or order != expected_order):
            problems.append("failure-model-attempt-order-not-derived-from-attempts")
    requested_effort = record.get("requested_effort")
    if requested in SUPPORTED_MODELS:
        expected_requested_effort = effort_for_model(requested)
        if requested_effort is not None or version >= (13, 0, 0):
            if _text(requested_effort) != expected_requested_effort:
                problems.append("requested-effort-mismatch")
    fallback_reason = record.get("fallback_reason")
    if strict or fallback_reason is not None:
        if not isinstance(fallback_reason, str) or \
                fallback_reason != terminal_reason:
            problems.append("failure-fallback-reason-not-derived-from-attempts")
    if rows:
        actual = _text(record.get("actual_model"))
        if actual != _text(rows[-1].get("model_resolved")):
            problems.append("failure-actual-model-not-derived-from-attempts")
        if rows[-1].get("ok") is False:
            if _text(record.get("error")) != _text(rows[-1].get("error")):
                problems.append("failure-error-not-derived-from-attempts")
            if _text(record.get("error_class")) != _text(
                    rows[-1].get("error_class")):
                problems.append("failure-error-class-not-derived-from-attempts")
    return problems


def authorized_model_identity(requested: str, actual: str,
                              fallback_used: object,
                              attempts: list | None = None, *,
                              record_version: object = "") -> tuple[bool, list[str]]:
    """授权主模型/备用模型的身份判定（V12.1.0 三级路由）。

    fallback 是正常容灾路径：请求名与上游回显允许严格白名单别名（主模型
    `gpt-6.3-astra-medium` 回显 canonical `gpt-6.3-astra`）；备用接管只接受
    记录版本对应的有序备用链前缀，且尝试序列、成功行模型与回显必须一致。
    其它模型、未知 fallback 标志、越级/乱序/冒充主模型的尝试一律失败关闭。
    """
    req = _text(requested)
    act = _text(actual)
    problems: list[str] = []
    if not req or not act:
        return False, ["model-identity-missing"]
    if act not in SUPPORTED_MODELS:
        problems.append(f"model-identity-unauthorized:{act}")
    if not isinstance(fallback_used, bool):
        return False, problems + ["fallback-flag-invalid"]
    rows = [item for item in attempts or [] if isinstance(item, dict)]
    if fallback_used:
        chain = authorized_fallback_models(req, record_version)
        allowed_actual = {echo for model in chain
                          for echo in allowed_response_models(model)}
        if act not in allowed_actual:
            problems.append(f"fallback-model-mismatch:{req}->{act}")
        if rows:
            ok_rows = [item for item in rows if item.get("ok") is True]
            sequence = [_text(item.get("model")) for item in rows]
            success_model = ""
            if len(ok_rows) != 1:
                problems.append("fallback-attempt-not-verified")
            else:
                ok = ok_rows[0]
                ok_model = _text(ok.get("model"))
                ok_echo = _text(ok.get("model_resolved"))
                if (ok_model not in chain or ok_echo != act
                        or ok_echo not in allowed_response_models(ok_model)):
                    problems.append("fallback-attempt-not-verified")
                else:
                    success_model = ok_model
            if not any(_text(item.get("model")) == req
                       and item.get("ok") is False for item in rows):
                problems.append("fallback-primary-attempt-missing")
            if success_model and chain:
                expected = [req] + list(
                    chain[:chain.index(success_model) + 1])
                if sequence != expected:
                    problems.append("fallback-attempt-sequence-mismatch")
        elif _route_version(record_version) >= (12, 1, 0):
            problems.append("fallback-attempt-missing")
    else:
        if act not in allowed_response_models(req):
            problems.append(f"model-identity-mismatch:{req}!={act}")
        if rows:
            ok_rows = [item for item in rows if item.get("ok") is True]
            if ok_rows and not all(
                    _text(item.get("model")) == req
                    and _text(item.get("model_resolved")) == act
                    and act in allowed_response_models(req)
                    for item in ok_rows):
                problems.append("attempt-model-echo-mismatch")
    return not problems, problems
