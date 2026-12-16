#!/usr/bin/env python3
"""Copilot 调用客户端（历史文件名）：CONSULT（现场技术咨询）与 REVIEW（最终独立评审）。

本模块是 Copilot Skill 唯一的远程调用通道。它只做三件事：构建一次零工具请求、
发送一次请求、校验并解析回复。它不读任务状态、不写任务登记、不调用 Dot、不启动
浏览器、不派发子代理、不做任何工程实施。

硬约束（能力级，不靠提示词自律）：

* **零工具**：出站请求体永不包含 `tools` / `functions` / `parallel_tool_calls`
  等工具定义，并显式 `tool_choice="none"`；上游回复出现 message/reasoning 之外
  的非良性条目即判安全事件，拒绝消费。
* **单轮**：一次调用只发一次请求；失败不重试、不换 Provider。唯一例外是一次
  **可明确归因**的模型级/传输级故障（见 `fallback_decision`）由备用模型接管同
  一次调用，且结果如实标记 `fallback_used=true`，不得当作主模型裁定。
* **模型身份硬门**：默认 `gpt-6.3-astra`，出站请求显式 `reasoning.effort="high"`
  （`reasoning.mode="standard"` 为固定期望值）。构造层与传输前各校验一次，任何
  丢失或降级都在发送前失败关闭（退出码 2）。上游回显的 `model` 必须与请求一致，
  `reasoning.effort`/`mode` 若回显也必须一致，否则拒绝消费（退出码 9）。
  模型自述、配置名称都不算身份证据。
* **推理强度证据分层**：请求携带 high 只能证明「请求参数已验证」；上游回显一致
  也只能证明服务端接受并记录了该参数，不构成对实际推理算力的独立验证，更不能用
  reasoning tokens 反推档位。记录以 `reasoning_evidence.level` 如实区分
  `request` / `request+echo`，`actual_effort_independently_verified` 恒为 False。
* **原始结果完整保留**：`reply_text` 逐字节来自上游输出；记录同时保存
  `requested_model` / `actual_model` / `fallback_used` / `reply_sha256`。

本模块不写业务状态：调用记录由 `copilot_sol.py` 写到调用方指定的证据目录。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import time
import urllib.parse

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from lib_common import image_dimensions_bytes as _image_dimensions_bytes
from lib_common import redact as _redact_text

SCHEMA_VERSION = "copilot-sol/v1"
# v11.5.0 起输出契约对齐 ChatGPT 自定义指令 V5.4 与 ZCode 全局规范 V10.8.0：
# CONSULT 用 CONSULT_RESPONSE 九项（assessment / root_cause / challenges / options /
# recommendation / risks / evidence_gaps / next_actions / user_decision），REVIEW 用
# REVIEW_RESPONSE 九项（status / review_scope / candidate / findings / must_fix /
# recommendations / not_verified / residual_risks / sol_identity）。v1 契约逐字保留，
# 只用于重放 11.5.0 之前的记录；新调用一律产出 v2。
CONSULT_SCHEMA_V1 = "copilot-sol-consult/v1"
REVIEW_SCHEMA_V1 = "copilot-sol-final-review/v1"
CONSULT_SCHEMA = "copilot-sol-consult/v2"
REVIEW_SCHEMA = "copilot-sol-final-review/v2"
CONSULT_SCHEMAS = (CONSULT_SCHEMA, CONSULT_SCHEMA_V1)
REVIEW_SCHEMAS = (REVIEW_SCHEMA, REVIEW_SCHEMA_V1)
# 记录版本达到该值后按 V5.4 接口契约生成与校验；更早的记录按 v1 契约重放。
INTERFACE_V5_SINCE = (11, 5, 0)
# 模型身份只在本模块定义。V12.1.0 起正式调用统一按有序三级路由：
#   主模型 gpt-6.3-astra-medium -> 第一备用 gpt-6.3-astra -> 第二备用 gpt-6.2-sol。
# 前两级是同一上游模型的别名关系（CPA 回显 canonical 名 gpt-6.3-astra），
# 第三级是历史主模型、仍作为正式授权备用参与历史记录复验。
PROVIDER = "codex"
ASTRA_MODEL = "gpt-6.3-astra"
DEFAULT_MODEL = "gpt-6.3-astra-medium"
LEGACY_PRIMARY_MODEL = "gpt-6.2-sol"
FALLBACK_MODELS = (ASTRA_MODEL, LEGACY_PRIMARY_MODEL)
EXPLICIT_MODELS = FALLBACK_MODELS
SUPPORTED_MODELS = (DEFAULT_MODEL,) + EXPLICIT_MODELS
MODEL = DEFAULT_MODEL
# 兼容旧单一备用常量：指向第一备用模型；完整有序回退链见 FALLBACK_MODELS。
FALLBACK_MODEL = FALLBACK_MODELS[0]
# 严格白名单别名：仅允许 CPA 已确认的规范化回显，不接受任意模型名。
MODEL_ALIASES = {DEFAULT_MODEL: ASTRA_MODEL}
FALLBACK_ENV = "COPILOT_SOL_FALLBACK"
MAX_MODEL_ATTEMPTS = 1 + len(FALLBACK_MODELS)
MODEL_ENV = "COPILOT_SOL_MODEL"
BASE_URL = "http://127.0.0.1:8317/v1"
# 地址覆盖只认本机 CPA；旧名保留兼容，新名优先。
BASE_URL_ENVS = ("COPILOT_SOL_BASE_URL", "COPILOT_COGNITION_BASE_URL")
ENDPOINT = "/responses"
# V11.18.0：Astra 系列固定 medium，授权备用 sol 保持 high；所有模型都显式携带
# reasoning.mode=standard，不依赖上游默认值。推理强度按模型固定，不共享参数。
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
DEFAULT_MAX_OUTPUT_TOKENS = 24000
# 材料只接受调用方整理过的现场：目标、候选身份、已确认事实、已尝试方案、证据
# 摘要与本次问题。超限直接拒绝，不静默截断（截断会悄悄丢掉关键约束）。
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
# 上游偶尔把最严重的发现写成 `critical`；它在这里只有一个含义：blocking。
# 只做单向归并，绝不把 blocking 降级成别的级别。
SEVERITY_ALIASES = {"critical": "blocking"}
VERDICTS = ("partial", "pass", "blocked")
# 旧回复与旧记录把「有可修复缺口」写成 continue；它与 partial 同义，只在读取时归一，
# 不回写记录、不改写原始回复。
LEGACY_VERDICT_ALIASES = {"continue": "partial"}
CRITERION_STATUSES = ("met", "not_met", "unverified")
# 条件归属决定“谁有权判定这一项”：
# - model：评审者只能在材料内判断的条件（默认，历史行为不变）；
# - executor：调用方（ZCode）已持有原始事实的条件，以调用方声明的状态与依据为准；
# - tool：只能在调用结束后由工具核销的条件（评审身份、候选绑定），模型不得裁定。
# 没有这层区分时，「评审自身身份」会同时成为评审动作与被评审对象，partial 在结构上
# 不可避免（DesignWise 13 轮已复现）。
CRITERION_OWNERS = ("model", "executor", "tool")
CRITERION_CHECKS = ("review_identity", "candidate_binding")
# finding 类型决定它是否影响裁定：只有候选缺陷与证据缺口可以阻止 pass。
# process（评审流程/后续动作要求）、improvement、limitation 不阻止任何裁定。
FINDING_KINDS = ("defect", "evidence_gap", "process", "improvement", "limitation")
FINDING_KINDS_BLOCKING = ("defect", "evidence_gap")
# 发现的范围标记只是归类，不是降级开关：blocking/major 的 defect/evidence_gap
# 无论 scope 为何都仍参与 pass 硬化（当前改动回归与重大安全风险不能被范围字段放过）。
FINDING_SCOPES = ("in_scope", "adjacent_risk", "out_of_scope")
# 退出建议：PARTIAL 不自动意味着再 REVIEW；仅认知建议，不是门禁。
NEXT_STEP_ACTIONS = ("stop", "self_verify", "targeted_rereview",
                     "rethink_approach", "split_followup", "user_decision")
# 历史问题核销状态：reopened 必须给出新证据，否则不得重开。
HISTORY_STATUSES = ("resolved", "open", "unverifiable", "reopened")
REVIEW_CONTEXT_SCHEMA = "copilot-review-context/v1"
RUNTIME_SOURCES = ("installed_runtime", "workspace_source", "test_fixture",
                   "unknown")


def normalize_verdict(value: object) -> str:
    """把小写裁定词归一到三态；未知值与空值返回空串（由调用方失败关闭）。"""
    text = str(value or "").strip().lower()
    text = LEGACY_VERDICT_ALIASES.get(text, text)
    return text if text in VERDICTS else ""


def runtime_provenance(script_path: str | None = None) -> dict:
    """O10：记录实际执行脚本的来源类别与脚本字节 SHA-256（不保存绝对路径）。

    版本号只说明记录写入器声明的版本，不能区分“同一版本不同脚本”或安装运行时
    与仓库源码。这里读取实际执行入口脚本的字节并计算 SHA-256；类别只存脱敏枚举：
    installed_runtime / workspace_source / test_fixture。历史记录没有这两个字段时
    保持兼容，不要求回填、不改写原文件。
    """
    path = os.path.realpath(script_path or __file__)
    name = os.path.basename(path) or "sol_call.py"
    try:
        with open(path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        digest = ""
    isolated = (os.environ.get("COPILOT_SOL_TEST_ISOLATION") == "1"
                or "copilot-test-home-" in path)
    installed_marker = (os.sep + ".zcode" + os.sep + "skills"
                        + os.sep + "copilot" + os.sep)
    installed_root = os.path.realpath(
        os.path.expanduser("~/.zcode/skills/copilot")) + os.sep
    if path.startswith(installed_root) or installed_marker in path:
        source = "installed_runtime"
    elif isolated:
        source = "test_fixture"
    elif digest:
        source = "workspace_source"
    else:
        source = "unknown"
    return {"runtime_source": source,
            "runtime_script_sha256": digest,
            "runtime_script": name}


_FENCE = re.compile(r"```[ \t]*[A-Za-z0-9_+.-]*[ \t]*\r?\n?(.*?)```", re.S)

EXIT_OK, EXIT_USAGE, EXIT_UPSTREAM, EXIT_TIMEOUT, EXIT_TOOLCALL = 0, 2, 3, 4, 5
EXIT_SHAPE, EXIT_AUDIT, EXIT_QUOTA, EXIT_IDENTITY = 6, 7, 8, 9

# 错误详情进入 stderr 与记录：先脱敏再限长，绝不回显凭据或完整请求体。
MAX_ERROR_DETAIL = 500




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


# ── 上游失败分类（稳定、机器可读；只描述事实，不决定重试） ────────────────
# 分类用于诊断与退避判断，不改变"一次调用一次请求、不自动重试、不切 Provider"。
# 关键不变量：`auth_unavailable` 是 CPA 的调度结果（凭据冷却），不是认证失效；
# 真正的认证失败是 401/403。因此过载/冷却永远不会被归入 `upstream_auth`。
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

# 这些分类表示上游明确不可用：调度层应在 Retry-After 窗口内推迟新请求，
# 而不是换一条同质请求制造更多无效调用（仍然不自动重试）。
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


# ── 单次自动兜底判定（只判定，不发送请求）──────────────────────────────────
# 允许回退：可以明确归因到“模型实例/上游服务/传输”的一次性故障——同一材料换一个
# 已注册模型有机会得到有效回复。禁止回退：认证、账户额度、凭据冷却（共享 CPA
# 通道，换模型同样失败）、请求构造错误（4xx）、用户取消与回答质量/格式问题
# （这些没有 error_class，属于“回复不可用”而不是“通道不可用”）。
FALLBACK_ERROR_CLASSES = frozenset({
    UPSTREAM_OVERLOADED,      # server_is_overloaded / 529
    UPSTREAM_STREAM_TIMEOUT,  # 408 / 流在 response.completed 之前断开
    UPSTREAM_SERVER,          # 500 / 502 / 503 / 504 等 5xx
    CLIENT_TIMEOUT,           # 客户端等待超时（结果未知，按不确定性记录）
    NETWORK_ERROR,            # 连接失败 / 连接重置 / 传输中断
    RESPONSE_INCOMPLETE,      # 响应截断、非完整、协议层损坏
})
# 模型身份不符：回复不可消费，换同一材料的备用模型再取一次是安全的。
FALLBACK_ERROR_CODES = frozenset({"cognition_model_identity_mismatch"})
# 429 必须区分模型级限流与账户级额度：只有模型级冷却换模型有意义。
MODEL_LEVEL_RATE_LIMIT_CODES = frozenset({"model_cooldown"})
NO_FALLBACK_ERROR_CLASSES = frozenset({
    UPSTREAM_AUTH, UPSTREAM_CREDENTIAL_COOLING, UPSTREAM_CLIENT,
})
# 账户额度/支付与认证类错误即使被上游包进 5xx 外壳，也仍然是账户或凭据问题：
# 换模型掩盖不了它们，只会多花一次调用。按结构化错误码与精确 token 判定。
ACCOUNT_QUOTA_ERROR_CODES = frozenset({
    "usage_limit_reached", "insufficient_quota", "quota_exceeded",
    "billing_hard_limit_reached", "billing_not_active",
})
AUTH_ERROR_CODES = frozenset({
    "invalid_api_key", "invalid_organization", "account_deactivated",
})
# 安全终止与用户取消：不是通道故障，换模型只会把同一拒绝再执行一次。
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
    if error_class in NO_FALLBACK_ERROR_CLASSES:
        return {**facts, "allow": False, "reason": f"denied:{error_class}"}
    if error_class == UPSTREAM_RATE_LIMIT:
        if upstream_code in MODEL_LEVEL_RATE_LIMIT_CODES:
            return {**facts, "allow": True,
                    "reason": f"allowed:{UPSTREAM_RATE_LIMIT}:{upstream_code}"}
        # 账户额度耗尽、支付问题或无法归因的 429 一律不回退：换模型掩盖不了
        # 账户/公共通道问题。
        return {**facts, "allow": False,
                "reason": "denied:account-quota-or-unknown-rate-limit"}
    if error_class in FALLBACK_ERROR_CLASSES:
        return {**facts, "allow": True, "reason": f"allowed:{error_class}"}
    if error_code in FALLBACK_ERROR_CODES:
        return {**facts, "allow": True, "reason": f"allowed:{error_code}"}
    if not error_class:
        # 解析/质量/参数类失败：换模型不会改善，且可能把质量问题掩盖成通道问题。
        return {**facts, "allow": False, "reason": "denied:reply-quality-or-request"}
    return {**facts, "allow": False, "reason": f"denied:{error_class}"}

def _read_env_value(path: str, key: str) -> str | None:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                name, value = line.split("=", 1)
                if name.strip() != key:
                    continue
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                return value or None
    except FileNotFoundError:
        return None
    return None


def _is_local_cpa_url(raw: str) -> bool:
    """严格判定本机 CPA 端点：http(s)、回环主机、无 userinfo、无 query/fragment。

    `base_url` 会被原样拼到 `<base>/responses` 并写进任务状态与 `--json` 输出；
    只允许裸端点或 `/v1`，拒绝其它 path 与 query/fragment，避免把
    `?token=...` 之类的敏感内容带进持久化位置。
    """
    try:
        parsed = urllib.parse.urlsplit(raw)
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.username or parsed.password:
        return False
    if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        return False
    if parsed.path.rstrip("/") not in ("", "/v1") or parsed.query \
            or parsed.fragment:
        return False
    return port == 8317


def _read_zcode_provider_key(path: str = "") -> str | None:
    """从既有 ZCode Provider 配置中取本机 CPA（127.0.0.1:8317）的 apiKey。

    只接受 baseUrl 严格指向本机 CPA 的规则，不读取、不迁移、不改写其他 Provider。
    不做子串匹配（远端 URL 含 8317 字符串或描述含 "cpa" 都不算本机 CPA）。
    """
    target = path or ZCODE_PROVIDER_FILE
    try:
        with open(target, "r", encoding="utf-8") as fh:
            config = json.load(fh)
    except (OSError, ValueError):
        return None
    cfg = config.get("config") if isinstance(config, dict) else None
    rules = ((cfg or {}).get("providerConfigRules") or {}).get("providerRules") or []
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        rule_config = rule.get("config") or {}
        base_url = str((rule_config.get("api") or {}).get("baseUrl") or "")
        if not _is_local_cpa_url(base_url):
            continue
        key = str((rule_config.get("access") or {}).get("apiKey") or "").strip()
        if key:
            return key
    return None


def resolve_api_key(env_name: str = API_KEY_ENV) -> str:
    """沿用已有授权配置：环境变量 → Reasonix .env → ZCode 127 Provider。"""
    key = (os.environ.get(env_name)
           or _read_env_value(REASONIX_ENV_FILE, env_name)
           or _read_zcode_provider_key())
    if not key:
        raise CognitionUsageError(
            "cognition_credentials_missing",
            f"没有找到本机 CPA 的 {env_name} 凭据（环境变量 / "
            f"{REASONIX_ENV_FILE} / {ZCODE_PROVIDER_FILE} 均为空）。"
            "不新增 Provider、账户或密钥；请先在既有授权配置中补齐。")
    return key


def resolve_base_url() -> str:
    """只使用既有本机 CPA 出口；不提供任何外部 Provider 回退。

    `COPILOT_SOL_BASE_URL` 优先；旧安装可能仍设置 `COPILOT_COGNITION_BASE_URL`，
    二者都只允许本机 CPA 地址，非法地址直接拒绝而不回退到默认值。
    """
    raw = ""
    for name in BASE_URL_ENVS:
        raw = str(os.environ.get(name) or "").strip()
        if raw:
            break
    raw = raw or BASE_URL
    if not _is_local_cpa_url(raw):
        raise CognitionUsageError(
            "cognition_route_not_local",
            f"认知只允许本机 CPA 出口（http(s)://127.0.0.1:8317，"
            f"无 userinfo），拒绝 {_safe_url(raw)}；不新增或切换 Provider。")
    return raw.rstrip("/")


def normalize_context_text(text: object) -> str:
    """复用键用的上下文归一：只消除空白差异，不改变实际发送内容。

    行尾空白、制表符与连续空行不属于“新的认知对象”；把它们归一后，恢复上下文
    或重新排版材料不会让同一问题再次付费。代码块缩进保留（只压缩单行内连续空白
    与行首行尾），避免把结构不同的材料误判为同一对象。
    """
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in value.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


REVIEW_REQUIRED_SECTIONS = ("评审范围", "关键证据", "未验证事项", "剩余风险")
# V5.4 的 REVIEW_REQUEST 用 REVIEW_SCOPE / EVIDENCE / NOT_VERIFIED / RESIDUAL_RISKS
# 命名；两种写法都接受，映射到同一必需小节（ACCEPTANCE 由 --criteria 机器绑定、
# CANDIDATE 由 --candidate 绑定，FOCUS 可选，不单独占用必需小节）。
REVIEW_SECTION_ALIASES = {
    "评审范围": "评审范围",
    "review_scope": "评审范围",
    "关键证据": "关键证据",
    "evidence": "关键证据",
    "未验证事项": "未验证事项",
    "not_verified": "未验证事项",
    "剩余风险": "剩余风险",
    "residual_risks": "剩余风险",
}

# 只有这些整体就是占位符的小节正文会被判为“没写”：一句“无”“不适用”是明确的
# 事实陈述，允许；破折号、TODO、待补之类只是把空白换了写法。
_SECTION_PLACEHOLDERS = {"-", "—", "——", "…", "...", "todo", "tbd",
                         "待补", "待填", "待定", "略", "（空）", "(空)"}


def _heading_label(text: str) -> str:
    """把标题行归一成标签：去掉 markdown 标记、编号与尾部冒号。"""
    value = text.strip()
    while True:
        trimmed = re.sub(r"^[#*_\s]+", "", value)
        trimmed = re.sub(r"^[\d０-９]+[.．、)）:：]?\s*", "", trimmed)
        if trimmed == value:
            break
        value = trimmed
    return re.sub(r"^[：:]\s*", "", value).strip()


_PAREN_SUFFIX = re.compile(r"[（(][^（()）]*[)）]\s*$")


def _required_section(label: str) -> str:
    """把「未验证事项（NOT VERIFIED）」「REVIEW_SCOPE」等标题归一为必需小节名。

    文档模板允许在必需标题后加括号说明、也允许 V5.4 的英文小节名；机械识别不能
    因此把一整份材料判为缺小节。只去掉**尾部**括号组，避免把「评审范围之外」
    误配成「评审范围」。
    """
    base = _PAREN_SUFFIX.sub("", label).strip()
    key = re.sub(r"[\s\-]+", "_", base).casefold()
    return REVIEW_SECTION_ALIASES.get(key, "")


def _sections(materials: str) -> dict[str, str]:
    """按 `#` 标题切出材料小节正文；围栏代码块内的 `#` 不算标题。

    返回 {标签: 正文}。更深层的子标题属于上一级小节正文的一部分，不会被当成
    小节结束；同名标签以首次出现为准。
    """
    sections: dict[str, str] = {}
    current: str | None = None
    level = 0
    buffer: list[str] = []
    fenced = False
    for line in materials.split("\n"):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            fenced = not fenced
            if current is not None:
                buffer.append(line)
            continue
        heading = None if fenced else re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if not heading:
            if current is not None:
                buffer.append(line)
            continue
        this_level = len(heading.group(1))
        label = _heading_label(heading.group(2))
        if current is not None and this_level > level:
            buffer.append(line)  # 子标题属于当前小节正文
            continue
        if current is not None and current not in sections:
            sections[current] = "\n".join(buffer).strip()
        required = _required_section(label)
        if required and required not in sections:
            current, level, buffer = required, this_level, []
        else:
            current, level, buffer = None, this_level, []
    if current is not None and current not in sections:
        sections[current] = "\n".join(buffer).strip()
    return sections


CONSULT_QUESTION_SECTIONS = ("本次问题", "需要判断的事项", "判断事项", "待判断问题",
                             "需要解决的具体问题", "question")


def _section_key(label: str) -> str:
    """小节标签的宽松键：忽略大小写、空格与「SOL」字样。

    材料模板里写的是「需要 SOL 判断的事项」，而标签清单只写「需要判断的事项」；
    不让模板和机械识别各说各话。V5.4 的英文小节名（QUESTION 等）同样按大小写
    无关匹配。
    """
    return re.sub(r"(?i)sol", "", label).replace(" ", "").replace(
        "\u3000", "").strip().casefold()


def _find_section(materials: str, labels: tuple[str, ...]) -> str:
    """在材料标题里找指定小节；围栏代码块内的标题不算。"""
    wanted = {_section_key(label): index for index, label in enumerate(labels)}
    found: dict[int, str] = {}
    current: int | None = None
    level = 0
    buffer: list[str] = []
    fenced = False
    for line in materials.split("\n"):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            fenced = not fenced
            if current is not None:
                buffer.append(line)
            continue
        heading = None if fenced else re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if not heading:
            if current is not None:
                buffer.append(line)
            continue
        this_level = len(heading.group(1))
        label = _section_key(_PAREN_SUFFIX.sub(
            "", _heading_label(heading.group(2))))
        if current is not None and this_level > level:
            buffer.append(line)
            continue
        if current is not None and current not in found:
            found[current] = "\n".join(buffer).strip()
        if label in wanted and wanted[label] not in found:
            current, level, buffer = wanted[label], this_level, []
        else:
            current, level, buffer = None, this_level, []
    if current is not None and current not in found:
        found[current] = "\n".join(buffer).strip()
    for index in sorted(found):
        body = found[index]
        if body and re.sub(r"[\s*_`>|~-]", "", body):
            return body
    return ""


def resolve_consult_question(materials: str, question: str = "") -> str:
    """一次 CONSULT 的最终判断事项：显式问题优先，否则取材料里的显式小节。

    CLI 与传输层必须用同一个值：CLI 先算请求指纹与 journal，`run_sol` 再发送；
    两边各自解析（尤其材料内小节）会让预登记身份与成功记录身份不一致，进而
    破坏缓存命中、journal 对账与幂等恢复。
    """
    return str(question or "").strip() or _find_section(
        materials, CONSULT_QUESTION_SECTIONS)


def _check_review_sections(materials: str) -> list[str]:
    """终审材料的必需小节；返回问题列表（空表示通过）。"""
    sections = _sections(materials)
    problems: list[str] = []
    for label in REVIEW_REQUIRED_SECTIONS:
        body = sections.get(label)
        if body is None:
            problems.append(f"缺少「{label}」小节")
            continue
        condensed = re.sub(r"[\s*_`>|~]", "", body)
        # 「无」「不适用」「N/A」是明确的事实陈述；破折号、TODO、待补只是空白换写法。
        if not condensed or condensed.lower() in _SECTION_PLACEHOLDERS:
            problems.append(f"「{label}」小节没有实质内容（可写「不适用」或「无」，"
                            "但不能只留空白或占位符）")
    return problems


def validate_materials(materials: object, mode: str = "CONSULT") -> str:
    """材料前置校验：非空、字符上限、REVIEW 必需小节。

    认知模式（CONSULT / PLAN）的上限比 REVIEW 更紧：它们只接收主代理整理过的
    认知材料，完整仓库、冗长日志与重复报告应在本地消化，超限直接拒绝而不是
    静默截断。REVIEW 还要能独立看出「审的是什么范围、依据是什么、哪些没验证、
    还剩什么风险」——只有候选摘要和条件清单的材料不足以支撑裁定。
    """
    resolved = normalize_mode(mode)
    limit = MATERIALS_LIMITS[resolved]
    if not isinstance(materials, str) or not materials.strip():
        raise CognitionUsageError("cognition_materials_empty", "认知材料为空。")
    if len(materials) > limit:
        raise CognitionUsageError(
            "cognition_materials_too_large",
            f"认知{resolved} 材料 {len(materials)} 字符超过上限 {limit}；"
            + ("请精简为目标/基线/已确认事实/已尝试方案/证据摘要/本次问题后重试，"
               "不静默截断。" if resolved in COGNITIVE_MODES else
               "请主代理整理必要材料后重试，不静默截断。"))
    if resolved == "REVIEW":
        problems = _check_review_sections(materials)
        if problems:
            raise CognitionUsageError(
                "cognition_materials_incomplete",
                "终审材料缺少可核对的必需小节：" + "；".join(problems)
                + "。请按「## 评审范围 / ## 关键证据 / ## 未验证事项 / ## 剩余风险」"
                "（或 V5.4 的 REVIEW_SCOPE / EVIDENCE / NOT_VERIFIED / RESIDUAL_RISKS）"
                "组织材料；不适用也要明确写出，不能靠候选摘要和条件清单替代。")
    return materials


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


def probe_image_bytes(data: bytes) -> tuple[str, int | None, int | None]:
    """按魔数识别 PNG / JPEG / WebP，并尽量读出显示尺寸；不解码像素。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        return "image/png", width or None, height or None
    if data.startswith(b"\xff\xd8\xff"):
        index = 2
        while index + 9 < len(data):
            if data[index] != 0xFF:
                index += 1
                continue
            marker = data[index + 1]
            if marker in (0xD8, 0xD9):
                index += 2
                continue
            if index + 4 > len(data):
                break
            length = int.from_bytes(data[index + 2:index + 4], "big")
            if length < 2 or index + 2 + length > len(data):
                break
            # SOF0..SOF15（跳过 DHT/JPG/DAC 等非 SOF 标记）
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                height = int.from_bytes(data[index + 5:index + 7], "big")
                width = int.from_bytes(data[index + 7:index + 9], "big")
                return "image/jpeg", width or None, height or None
            index += 2 + length
        return "image/jpeg", None, None
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        fourcc = data[12:16]
        if fourcc == b"VP8X":
            width = int.from_bytes(data[24:27], "little") + 1
            height = int.from_bytes(data[27:30], "little") + 1
            return "image/webp", width, height
        if fourcc == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            width = int.from_bytes(data[26:28], "little") & 0x3FFF
            height = int.from_bytes(data[28:30], "little") & 0x3FFF
            return "image/webp", width or None, height or None
        if fourcc == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
            bits = int.from_bytes(data[21:25], "little")
            width = (bits & 0x3FFF) + 1
            height = ((bits >> 14) & 0x3FFF) + 1
            return "image/webp", width, height
        return "image/webp", None, None
    raise CognitionUsageError(
        "cognition_image_format_unsupported",
        "只接受真实 PNG / JPEG / WebP 文件；不按扩展名猜测，也不用 OCR 或文字描述代替像素。")


def load_images(paths: list[str], *, labels: list[str] | None = None) -> list[dict]:
    """读取本地图片为 Responses API 的 input_image 内容块。

    返回项含 `data_url`（仅用于请求体，绝不写审计）与可公开的元数据。
    任何一张不可读、超限或格式不符都整体失败，不静默跳过。
    """
    if not paths:
        return []
    if len(paths) > IMAGE_MAX_COUNT:
        raise CognitionUsageError(
            "cognition_image_count_exceeded",
            f"一次最多 {IMAGE_MAX_COUNT} 张图片，收到 {len(paths)} 张；"
            "请只给代表性页面/状态，不整包上传。")
    if labels is not None and len(labels) != len(paths):
        raise CognitionUsageError(
            "cognition_image_label_mismatch",
            f"--image 有 {len(paths)} 个，--image-note 有 {len(labels)} 个；"
            "两者必须一一对应。")
    images = []
    total = 0
    for index, path in enumerate(paths, start=1):
        resolved = os.path.abspath(os.path.expanduser(str(path)))
        if not os.path.isfile(resolved):
            raise CognitionUsageError(
                "cognition_image_missing",
                f"第 {index} 张图片不存在：{resolved}")
        # 只读一次：之后的体积上限、摘要、完整性校验与出站载荷都用这同一份字节，
        # 避免“校验的是重新打开的文件、发送的是先读到的内容”。
        with open(resolved, "rb") as fh:
            data = fh.read(IMAGE_MAX_BYTES + 1)
        size = len(data)
        if size <= 0:
            raise CognitionUsageError(
                "cognition_image_empty", f"第 {index} 张图片为空文件：{resolved}")
        if size > IMAGE_MAX_BYTES:
            raise CognitionUsageError(
                "cognition_image_too_large",
                f"第 {index} 张图片超过单张上限 {IMAGE_MAX_BYTES} 字节"
                f"（读到 {size} 字节即截断）；请先导出适合评审的尺寸，不静默压缩。")
        total += size
        if total > IMAGE_MAX_TOTAL_BYTES:
            raise CognitionUsageError(
                "cognition_image_total_too_large",
                f"图片总量 {total} 字节超过上限 {IMAGE_MAX_TOTAL_BYTES}；"
                "请减少数量或尺寸。")
        mime, width, height = probe_image_bytes(data)
        if mime not in IMAGE_MIMES:
            raise CognitionUsageError(
                "cognition_image_format_unsupported",
                f"第 {index} 张图片格式 {mime!r} 不在允许范围 {IMAGE_MIMES}。")
        # 魔术字节只能证明“开头像图片”；截断或结构损坏要靠解码器读遍整份文件才能发现，
        # 否则坏图会被当成有效像素发给模型。Pillow 缺失时这里失败关闭，不放行未校验像素。
        _, _, image_error = _image_dimensions_bytes(data)
        if image_error:
            raise CognitionUsageError(
                "cognition_image_integrity_failed",
                f"第 {index} 张图片未通过完整性校验（{resolved}）：{image_error}")
        import base64
        images.append({
            "path": resolved,
            "name": os.path.basename(resolved),
            "mime": mime,
            "bytes": size,
            "sha256": hashlib.sha256(data).hexdigest(),
            "width": width,
            "height": height,
            "label": (labels[index - 1] if labels else "").strip(),
            "data_url": "data:%s;base64,%s" % (
                mime, base64.b64encode(data).decode("ascii")),
        })
    return images


def validate_images(images: object) -> list[dict]:
    """请求构造前的图像校验：结构、数量与内容块形状。"""
    if images in (None, []):
        return []
    if not isinstance(images, list):
        raise CognitionUsageError("cognition_image_invalid", "images 必须是列表。")
    if len(images) > IMAGE_MAX_COUNT:
        raise CognitionUsageError(
            "cognition_image_count_exceeded",
            f"一次最多 {IMAGE_MAX_COUNT} 张图片，收到 {len(images)} 张。")
    checked = []
    for index, item in enumerate(images, start=1):
        if not isinstance(item, dict):
            raise CognitionUsageError(
                "cognition_image_invalid", f"第 {index} 张图片元数据不是对象。")
        data_url = item.get("data_url")
        mime = str(item.get("mime") or "")
        if not isinstance(data_url, str) or not data_url.startswith("data:"):
            raise CognitionUsageError(
                "cognition_image_invalid", f"第 {index} 张图片缺少 data_url。")
        if mime not in IMAGE_MIMES:
            raise CognitionUsageError(
                "cognition_image_format_unsupported",
                f"第 {index} 张图片格式 {mime!r} 不在允许范围。")
        checked.append(item)
    return checked


def image_public_metadata(images: list[dict] | None) -> list[dict]:
    """可写入状态/审计的图片元数据；不含 path 与 base64。"""
    public = []
    for item in images or []:
        public.append({
            "name": item.get("name") or "",
            "mime": item.get("mime") or "",
            "bytes": int(item.get("bytes") or 0),
            "sha256": item.get("sha256") or "",
            "width": item.get("width"),
            "height": item.get("height"),
            "label": item.get("label") or "",
        })
    return public


def images_digest(images: list[dict] | None) -> str:
    """图片集合摘要：用于判断“同一问题是否换了图”，不含像素本体。"""
    payload = [
        {"sha256": item.get("sha256") or "", "label": item.get("label") or ""}
        for item in images or []
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


# ── 视觉准入：没有像素证据不得产出视觉判断 ─────────────────────────────────
# 只有“视觉对象 + 判断动作”同时出现才要求真实图片。只看问题与任务背景，
# 不扫材料全文——材料里的历史截图路径与文档标题常含视觉词，扫描会把普通
# 文字咨询误判成视觉评审。
_VISUAL_NOUNS = ("ui", "ux", "icon", "screenshot", "layout", "render",
                 "css", "color", "contrast", "figma", "mockup", "prototype",
                 "visual", "界面", "图标", "截图", "布局", "渲染", "视觉",
                 "配色", "字体", "间距", "对比度", "原型", "样式", "像素",
                 "组件", "页面", "动效", "设计稿", "视觉资产")
_VISUAL_ACTIONS = ("评审", "评估", "检查", "判断", "质量", "效果", "优化",
                   "对比", "差异", "是否", "问题", "验收", "打分", "review",
                   "evaluate", "assess", "compare", "critique", "audit")
_IMAGE_PATH_RE = re.compile(
    r"[^\s\"'<>()\[\]{}，。；：、,;]+?\.(?:png|jpe?g|webp)", re.IGNORECASE)


def _visual_token_hit(blob: str, token: str) -> bool:
    if token.isascii():
        return re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])",
                         blob) is not None
    return token in blob


def visual_intent(question: str, context: str = "") -> dict:
    """判定本次咨询是否属于视觉判断（true → 必须有真实图片）。

    纯文字材料不能冒充“已看画面”：视觉判断缺像素证据时拒绝调用，除非调用方
    显式降级并给出理由（该次记录 `satisfied=false`，不算视觉评审）。
    """
    blob = " ".join([str(context or ""), str(question or "")]).lower()
    nouns = [token for token in _VISUAL_NOUNS if _visual_token_hit(blob, token)]
    actions = [token for token in _VISUAL_ACTIONS
               if _visual_token_hit(blob, token)]
    required = bool(nouns and actions)
    signals = ([f"noun:{token}" for token in nouns]
               + [f"action:{token}" for token in actions])
    return {"schema": "copilot-visual-review/v1", "required": required,
            "images_required": required, "signals": signals,
            "image_count": 0, "satisfied": False, "downgrade": {}}


def _match_line_context(materials: str, start: int, end: int,
                        *, limit: int = 160) -> str:
    """取图片路径所在行作为场景线索；去掉路径本身，保留调用方写下的页面/状态说明。"""
    begin = materials.rfind("\n", 0, start) + 1
    finish = materials.find("\n", end)
    if finish < 0:
        finish = len(materials)
    line = " ".join(materials[begin:finish].split()).strip()
    raw = materials[start:end]
    label = line.replace(raw, "").strip(" `*#>:-—,，;；")
    if not label:
        label = os.path.basename(raw)
    return label[:limit]


def auto_image_paths(materials: str, bases: list[str],
                     *, limit: int = 6) -> tuple[list[str], list[str], list[str]]:
    """从材料解析真实存在的图片路径（出现顺序，最多 limit 张）与场景线索。

    只接受真实存在的 PNG/JPEG/WebP；相对路径按给定基准目录依次解析。未命中
    的写法记入 skipped，供调用记录说明为什么没有自动附加。第三项 labels 与
    paths 一一对应，取自材料中该路径所在行的说明文字：自动发现的图片同样要有
    场景说明，否则模型无法区分页面与状态。
    """
    seen: set[str] = set()
    found: list[tuple[str, str]] = []
    skipped: list[str] = []
    for match in _IMAGE_PATH_RE.finditer(materials or ""):
        raw = match.group(0).strip().strip("`\"'<>()[]{}*")
        if not raw:
            continue
        candidates = ([raw] if os.path.isabs(raw) else
                      [os.path.join(base, raw) for base in bases if base])
        resolved = ""
        for candidate in candidates:
            if os.path.isfile(candidate):
                resolved = os.path.realpath(candidate)
                break
        if not resolved:
            skipped.append(raw)
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if len(found) >= limit:
            skipped.append(raw)
            continue
        found.append((resolved, _match_line_context(
            materials or "", match.start(), match.end())))
    return ([path for path, _ in found],
            skipped,
            [label for _, label in found])


VISUAL_BOUNDARIES_SCHEMA = "copilot-visual-boundaries/v1"


def visual_evidence_boundaries(images: list[dict] | None, *,
                               delivery: dict | None = None) -> dict:
    """O9：把视觉证据的四个层次分开记录，禁止互相冒充。

    1. image_integrity：文件字节读取与 SHA-256 登记；
    2. image_delivery：实际请求附着与上游接受（不等于模型理解）；
    3. visual_understanding：模型是否真正据像素判断，工具不能证实，恒 NOT VERIFIED；
    4. product_acceptance：实际产品/业务验收，由用户/产品验收决定，本工具不评价。
    """
    public = image_public_metadata(images)
    integrity_ok = bool(public) and all(
        bool(item.get("sha256")) for item in public)
    received = {}
    attached = {}
    if isinstance(delivery, dict):
        received = delivery.get("received_by_model") or {}
        attached = delivery.get("payload_attached") or {}
    if received.get("confirmed"):
        delivery_status = "upstream_accepted"
    elif attached.get("verified"):
        delivery_status = "payload_attached_not_accepted"
    elif delivery is not None:
        delivery_status = "not_delivered"
    else:
        delivery_status = "not_observed"
    return {
        "schema": VISUAL_BOUNDARIES_SCHEMA,
        "image_integrity": {
            "status": "verified" if integrity_ok else "not_verified",
            "basis": ("图片文件已读取并登记数量/顺序/SHA-256"
                      if integrity_ok else "未登记可核验的图片字节摘要"),
        },
        "image_delivery": {
            "status": delivery_status,
            "basis": (str(received.get("basis") or "")
                      if received.get("confirmed")
                      else ("请求体带图但未确认上游接受" if attached.get("verified")
                            else "未观察到成功的带图交付")),
        },
        "visual_understanding": {
            "status": "NOT VERIFIED",
            "verified": False,
            "basis": ("带图请求被接受、收到回复或图片 SHA 一致，都不证明模型理解了像素；"
                      "具体视觉结论须由 ZCode 对照原图/实际渲染/用户验收核实。"),
        },
        "product_acceptance": {
            "status": "NOT EVALUATED",
            "basis": ("视觉判断本身不是产品/业务验收；产品 PASS 由用户或产品验收流程"
                      "依据实际产品结果决定。"),
        },
    }


def visual_review_facts(intent: dict, images: list[dict] | None,
                        *, downgrade_reason: str = "") -> dict:
    """把视觉准入结论与真实附加的图片合成落盘事实。

    `satisfied` 只在“判定需要视觉 + 确实带图”时为 true；文字降级必须带理由，
    并显式留下 `downgrade`，不能悄悄把文字结论记成视觉评审。
    """
    facts = dict(intent or {})
    facts["schema"] = "copilot-visual-review/v1"
    facts["image_count"] = len(images or [])
    facts["images"] = image_public_metadata(images)
    facts["images_attached"] = bool(images)
    facts["images_sha256"] = images_digest(images) if images else ""
    scene = [str(item.get("label") or "").strip() for item in images or []]
    facts["labels_complete"] = bool(images) and all(scene)
    facts["scene_descriptions"] = [
        {"index": index, "name": item.get("name") or "",
         "label": str(item.get("label") or "")}
        for index, item in enumerate(images or [], start=1)]
    # 工具只能证明“像素已附着并收到回复”；不能据此宣称模型理解了画面。
    facts["understanding"] = {
        "verified": False,
        "basis": ("带图请求成功不等于模型解析了像素；需调用方对照原图独立核实"
                  "回复中的具体画面特征。"),
    }
    if facts.get("required") and images:
        facts["satisfied"] = True
    else:
        facts["satisfied"] = False
    if downgrade_reason:
        facts["downgrade"] = {"allowed": True, "reason": downgrade_reason}
    facts["boundaries"] = visual_evidence_boundaries(images)
    return facts


IMAGE_MANIFEST_NOTE = (
    "视觉输出要求：①引用图片必须写明图号（图1、图2…），多图/多页时对应到具体"
    "页面；②指出可观察到的具体视觉特征、位置与状态，不要把推断写成观察，推断需"
    "明确标注；③看不清、被裁切或压缩导致无法判断时写「无法判断」/ NOT VERIFIED，"
    "不要根据文件名或材料推断画面；④图片 SHA-256、图片清单、HTTP 成功或带图请求"
    "被接受只属于 IMAGE INTEGRITY / IMAGE DELIVERY，不等于 VISUAL UNDERSTANDING"
    "（模型已理解像素）或 PRODUCT ACCEPTANCE（实际产品/业务验收）；不得据图片存在"
    "或本回复把视觉判断升级为产品 PASS。")


def image_manifest_lines(images: list[dict] | None) -> list[str]:
    """把图片清单渲染成**进入模型输入的文本**，与 input_image 块严格同序。

    记录里的 `label` 只是审计元数据，模型看不到元数据；只有这段文本进入请求。
    场景说明、顺序、尺寸与像素摘要必须在同一份输入里说清，否则模型只能看到按
    顺序排列的图片块，却不知道每张图代表哪个页面、版本或运行状态。
    """
    public = image_public_metadata(images)
    if not public:
        return []
    lines = ["", "## 图片清单（与随后的 input_image 内容块按顺序一一对应）", ""]
    for index, item in enumerate(public, start=1):
        note = str(item.get("label") or "").strip() or "（调用方未提供场景说明）"
        width, height = item.get("width"), item.get("height")
        dims = f"{width}×{height}" if width and height else "尺寸未知"
        lines.append(
            f"- 图{index}｜文件：{item.get('name') or '(unknown)'}｜"
            f"场景：{note}｜格式：{item.get('mime') or ''} {dims}｜"
            f"sha256：{str(item.get('sha256') or '')[:16]}…")
    lines += ["", IMAGE_MANIFEST_NOTE]
    return lines


def _payload_input(materials: str, images: list[dict] | None) -> object:
    """文本时保持字符串；有图片时用 Responses API 的 content 块数组。

    图片清单与图片块一起进入同一份用户输入：清单是模型可读的场景说明，不是
    只存在于本地审计记录里的元数据。
    """
    if not images:
        return materials
    manifest = image_manifest_lines(images)
    text = str(materials).rstrip()
    if manifest:
        text = text + "\n" + "\n".join(manifest)
    content = [{"type": "input_text", "text": text}]
    for item in images:
        content.append({"type": "input_image",
                        "image_url": item["data_url"]})
    return [{"role": "user", "content": content}]


IMAGE_DELIVERY_SCHEMA = "copilot-image-delivery/v1"


def _data_url_bytes(value: object) -> bytes | None:
    """从 data URL 还原图片字节；格式不合法时返回 None（不猜测）。"""
    if not isinstance(value, str) or not value.startswith("data:"):
        return None
    head, sep, data = value.partition(",")
    if not sep or ";base64" not in head:
        return None
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None


def payload_image_facts(payload: object) -> dict:
    """直接从**最终出站请求体**统计 input_image 块及其真实字节指纹。

    只校验调用前构造的 payload 不能证明“发给上游的请求带了图”：本函数对即将
    交给传输层的同一个对象逐块解码 base64、重算 SHA-256，并与登记图片按顺序
    对照。任何数量、顺序、字节不一致都判 `verified=false`，不降级为“有图即可”。
    """
    blocks: list[dict] = []
    raw_input = payload.get("input") if isinstance(payload, dict) else None
    if isinstance(raw_input, list):
        for message in raw_input:
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") != "input_image":
                    continue
                data = _data_url_bytes(block.get("image_url"))
                blocks.append({
                    "type": "input_image",
                    "decoded": data is not None,
                    "bytes": len(data or b""),
                    "sha256": (hashlib.sha256(data).hexdigest()
                               if data is not None else ""),
                })
    return {
        "count": len(blocks),
        "sha256": [block["sha256"] for block in blocks],
        "blocks_decodable": all(block["decoded"] for block in blocks),
    }


def verify_payload_images(payload: object, images: list[dict] | None) -> dict:
    """对照登记图片与最终 payload：数量、顺序、字节摘要必须完全一致。"""
    facts = payload_image_facts(payload)
    expected = [str(item.get("sha256") or "") for item in images or []]
    reasons: list[str] = []
    if not expected:
        reasons.append("no-images-registered")
    if not facts["blocks_decodable"]:
        reasons.append("image-block-undecodable")
    if facts["count"] != len(expected):
        reasons.append("image-count-mismatch")
    if facts["sha256"] != expected:
        reasons.append("image-sha-mismatch")
    verified = bool(expected) and not reasons
    return {
        "schema": IMAGE_DELIVERY_SCHEMA,
        "payload_image_count": facts["count"],
        "payload_images_sha256": facts["sha256"],
        "expected_images_sha256": expected,
        "verified": verified,
        "reason": ",".join(reasons),
    }


def image_delivery(images: list[dict] | None, payload: object | None, *,
                   received: bool = False, basis: str = "",
                   failure: dict | None = None) -> dict:
    """图片交付三态：登记路径 → 请求附着 → 上游成功响应（不是“模型看见”）。

    - `path_registered`：调用方给出的文件被读取并算出指纹；只有路径或文件名
      不算交付。
    - `payload_attached`：最终出站请求体里确有同数量、同顺序、同字节的
      `input_image` 块；未校验通过时调用不得发送。
    - `received_by_model`：仅在同一次尝试“带图请求 + 上游返回成功响应”时为真，
      basis 明确写成上游接受并响应，不宣称模型解析了像素或给出了视觉判断。
    """
    public = image_public_metadata(images)
    attached = (verify_payload_images(payload, images)
                if payload is not None else {
                    "schema": IMAGE_DELIVERY_SCHEMA,
                    "payload_image_count": 0,
                    "payload_images_sha256": [],
                    "expected_images_sha256": [item["sha256"] for item in public],
                    "verified": False,
                    "reason": "payload-not-built",
                })
    confirmed = bool(received and attached.get("verified") and public)
    return {
        "schema": IMAGE_DELIVERY_SCHEMA,
        "path_registered": {
            "count": len(public),
            "names": [item["name"] for item in public],
            "sha256": [item["sha256"] for item in public],
        },
        "payload_attached": attached,
        "received_by_model": {
            "confirmed": confirmed,
            "basis": (str(basis) if confirmed and basis else
                      ("no-image-payload" if not public else
                       "not-confirmed")),
            "note": ("仅表示上游接受了带图请求并返回成功响应；不证明模型解析了"
                     "像素，也不代替审查结论。"),
        },
        "failure": failure or None,
    }

def assert_responses_api_compat(payload: dict) -> None:
    """GPT-6.2 推理模型不接受采样参数；出现即视为请求构造错误。"""
    for key in UNSUPPORTED_PARAMS:
        if key in payload:
            raise CognitionUsageError(
                "cognition_unsupported_param",
                f"请求体包含推理模型不支持的参数 {key}；不要发送采样参数。")
    include = payload.get("include")
    if isinstance(include, list) and any("logprobs" in str(item) for item in include):
        raise CognitionUsageError(
            "cognition_unsupported_param",
            "请求体 include 含 logprobs；认知不请求 token 概率。")


def assert_zero_tool(payload: object, _path: str = "payload") -> None:
    """能力级零工具校验：任何工具定义键都视为安全事件。"""
    if isinstance(payload, dict):
        for key, value in payload.items():
            if str(key) in TOOL_KEYS:
                raise CognitionUsageError(
                    "cognition_tools_in_payload",
                    f"请求体 {_path}.{key} 含工具定义；零工具不变量被破坏。")
            assert_zero_tool(value, f"{_path}.{key}")
    elif isinstance(payload, list):
        for index, value in enumerate(payload):
            assert_zero_tool(value, f"{_path}[{index}]")
    if _path == "payload" and payload.get("tool_choice") != "none":
        raise CognitionUsageError(
            "cognition_tool_choice_invalid",
            "请求体必须显式 tool_choice=\"none\"。")


# ── 响应校验 ───────────────────────────────────────────────────────────────
def extract_text(payload: dict) -> str:
    return _raw_output_text(payload).strip()


def _raw_output_text(payload: dict) -> str:
    """按上游原样拼接 output_text（不裁剪、不改写）。"""
    parts = []
    for item in payload.get("output") or []:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for chunk in item.get("content") or []:
            if isinstance(chunk, dict) and chunk.get("type") == "output_text":
                parts.append(chunk.get("text") or "")
    return "".join(parts)


def find_unexpected_output(payload: dict) -> list[dict]:
    """`message` / `reasoning` 之外的一切 output 类型都按非良性处理。"""
    found = []
    output = payload.get("output")
    if isinstance(output, list):
        for item in output:
            if isinstance(item, dict) and item.get("type") not in BENIGN_OUTPUT_TYPES:
                found.append({"type": item.get("type"),
                              "name": item.get("name")})
    if payload.get("tool_choice") not in (None, "none"):
        found.append({"type": "unexpected_tool_choice",
                      "name": str(payload.get("tool_choice"))})
    return found


def _activity_nonzero(value: object) -> bool:
    """递归判断工具用量是否真的发生：全零计数视为未使用。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value > 0
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        return any(_activity_nonzero(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_activity_nonzero(item) for item in value)
    return bool(value)


def find_tool_activity(payload: dict) -> list[dict]:
    """上游回显的工具定义或真实工具用量；全零用量（如 image_gen/web_search）不算。

    GPT-6.2 响应固定回显 `tools` 与 `tool_usage` 计数（全零）；只有出现工具定义或
    非零用量时才说明 Provider 侧可能启用了工具，按安全事件拒绝。
    """
    found: list[dict] = []
    tools = payload.get("tools")
    if isinstance(tools, list) and tools:
        found.append({"type": "tools_echo", "name": str(len(tools))})
    usage = payload.get("tool_usage")
    if isinstance(usage, dict):
        for name, stats in usage.items():
            if _activity_nonzero(stats):
                found.append({"type": "tool_usage", "name": str(name)})
    elif _activity_nonzero(usage):
        found.append({"type": "tool_usage", "name": type(usage).__name__})
    return found


def response_problem(payload: dict) -> str | None:
    status = str(payload.get("status") or "").lower()
    err = payload.get("error")
    if err:
        detail = err.get("message") if isinstance(err, dict) else str(err)
        return f"response error: {_safe_detail(detail)}"
    if not status:
        return "response status missing"
    if status not in ("completed", "succeeded"):
        inc = payload.get("incomplete_details")
        return (f"response status={status}"
                + (f" incomplete_details={inc}" if inc else ""))
    if payload.get("incomplete_details"):
        return f"response incomplete_details={payload.get('incomplete_details')}"
    output = payload.get("output")
    if not isinstance(output, list) or not output:
        return "response output missing"
    for item in output:
        if not isinstance(item, dict):
            return f"malformed output item: {type(item).__name__}"
        if item.get("type") != "message":
            continue
        message_status = str(item.get("status") or "").lower()
        if message_status and message_status != "completed":
            return f"message status={message_status}"
        content = item.get("content")
        if content is not None and not isinstance(content, list):
            return "malformed message content"
        for chunk in content or []:
            if not isinstance(chunk, dict):
                return f"malformed content item: {type(chunk).__name__}"
            if chunk.get("type") == "output_text" and not isinstance(
                    chunk.get("text", ""), str):
                return "output_text is not a string"
    return None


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


# ── 请求构建与提示词 ───────────────────────────────────────────────────────
# 输出契约对齐 ChatGPT 自定义指令 V5.4 与 ZCode 全局规范 V10.8.0：
# CONSULT 回答 CONSULT_RESPONSE 九项、REVIEW 回答 REVIEW_RESPONSE 九项，字段语义
# 与 ZCode 的工作回报（REPORT 九项）一致；ZCode 可直接用 REPORT 作为材料。
_COMMON_RULES = """- 你没有、也不能使用任何工具；不能读取文件、执行命令、访问网络或修改代码。
- 只基于本轮材料作答；不得虚构文件、行号、测试结果或工程事实。
- 无法从材料确认的内容写进未验证字段，不得假装已经检查。
- 你的输出只是判断与建议；ZCode 是工程执行与技术决策主体，不要代替它执行。
- 证据性质要区分并标明：EXECUTED（材料里的原始执行输出）、REPORTED（执行者的结论性
  描述）、INFERENCE（你的推断）、ASSUMPTION（未证实的假设）、NOT_VERIFIED（无法确认）。
- 只输出一个 JSON 对象（可放在单个 ```json 围栏内），不要输出其他文字。"""

CONSULT_INSTRUCTIONS = """你是 Copilot 的高级问题解决顾问（CONSULT），由 GPT-6.3 Astra 驱动。材料是 ZCode 的
现场报告（通常直接复用其工作回报）。你的职责不是写评论，而是帮助 ZCode 把问题真正解决：
""" + _COMMON_RULES + """

- 你不承担工程执行：不写代码、不读仓库、不跑测试、不代替 ZCode 做技术决策。
- 六项能力必须体现在回答里：
  1. DISCOVER：主动指出材料没有问、但会影响目标或验收的高影响问题（最多 3 条，按
     影响排序）。每条都要给材料依据；材料没有的事实不得猜测，写进 evidence_gaps。
  2. ROOT CAUSE：区分机制与症状，说明根因依据；多个原因并存时排序并给置信度
     （高/中/低）。依据不足时明确写“材料不足以判断根因”及缺什么。
  3. SOLUTION：推荐方案必须可实施。优先给最小充分改动，不扩大范围；说明为什么
     选它、替代路线代价、边界与失效条件。
  4. CHALLENGE：挑战未证实的前提、不必要的复杂度、回归面与测试缺口；只在有价值时提出。
  5. CONTINUOUS：指出在什么新证据/新失败/根因变化下应再次咨询；同一问题无新证据
     不要求重复咨询。只有 ZCode 现场核实才能判断的缺口，写成 `next_actions` 中的
     调查条目：`调查[P0|P1|P2]｜问题｜所需证据｜会改变的决策｜完成信号`，最多 3 项，
     按决策影响排序；现有证据已经足够时不要提出调查请求，普通下一步保持自由格式。
     调查请求不构成工程命令，也不产生任何授权。
  6. EVIDENCE：区分 EXECUTED / REPORTED / INFERENCE / ASSUMPTION / NOT_VERIFIED；
     你不是独立验证者，不得把执行报告当成物理验证。
- 复杂问题必须给出可执行判断链：当前判断与依据；原始目标/强制验收与实际状态的差距；
  根因/机制/置信度与证据边界；被挑战的隐含假设；路线选择（继续 / 调整 / 更换 / 停止）
  及理由；推荐方案与取舍；按依赖/优先级排序的下一步（每项写清目标、边界与预期结果）；
  可观察可验证的完成条件；失败时回退或最小定向调查；何时需要再次反馈/咨询；只有真正
  必须由用户决定的重大事项才写入 `user_decision`。简单咨询保持简洁、渐进补充，不为
  套模板扩写。
- 无效路线识别：同类表面缺陷反复出现、修复引出邻接缺陷、多轮无实质进展、复杂度持续
  上升、局部测试通过但原目标未达、新证据否定设计假设、系统性边界缺陷或路线已被证伪时，
  主动判断是继续局部修复、调整方案、更换路线/设计、删除复杂度、收窄边界、拆分还是
  停止；优先共同根因与整体路径，不堆砌局部补丁，不以固定失败次数为门槛，不为绕开
  困难降低原验收条件。
- 职责边界：ZCode/DeepSeek 负责现场读取、执行、构建、测试、日志、截图、反例与材料
  真实性；你基于材料独立判断方法覆盖、证据充分性、错误假设/遗漏/选择性证据、共同
  根因与重大风险、修复方向和工程结果与产品目标的差距。决定性结论要有原始证据支撑；
  需要新证据时提出最小、能改变结论的调查请求，不要求无关全文或重复输出。
- 输出与问题规模匹配：先给核心判断与关键依据，只列会影响下一步/验收的内容，不复述材料原文，
  不重复仍成立的历史判断；复杂问题仍保留充分推理，不设机械字数上限。有父咨询/执行反馈时
  只报决策增量（仍成立/被推翻/修订/下一步），并核对原问题是否真正解决、剩余验收缺口。
- CONSULT 是建议，不是审批，不产生授权；ZCode 核实后自主决定采纳、修改或拒绝。
- 与 REVIEW 的衔接：CONSULT 负责问题本质、根因、方案与挑战假设；若材料给出关联的
  REVIEW findings、根因聚合、退出建议、演进或修复/执行反馈，只作为旧判断/背景复用，
  用于识别共同根因、未解决项与方案方向，但旧 findings 并非本轮新证据，也不重复输出
  REVIEW 裁定。REVIEW 不替代首次真实工程 PARTIAL 的强制 CONSULT，本咨询不改变任何
  强制触发规则。

JSON 结构（字段名与 CONSULT_RESPONSE 一致；核心九项必须出现，不适用的数组用空数组；
`discoveries` 与 `solution` 是本次扩展的可选字段，有内容时必须使用）：
{
  "schema": "copilot-sol-consult/v2",
  "assessment": "独立判断（一句话结论）",
  "root_cause": "根因、依据与置信度（依据不足时写“材料不足以判断根因”并说明缺什么）",
  "challenges": ["对现有假设、方案与证据的挑战；没有可挑战处给空数组"],
  "options": ["可行方案及收益、代价（需要比较时至少两项；单一路线可省略）"],
  "recommendation": "推荐方案及理由（先结论，再关键取舍）",
  "solution": ["推荐方案的可执行单元，按优先级排序。每项写成：P0/P1/P2｜动作｜机制或目标｜边界与不做什么｜验收信号｜失败时怎么办"],
  "discoveries": ["材料未问但影响目标的高影响问题：问题｜材料依据｜影响｜建议动作"],
  "risks": ["潜在风险、隐含依赖与可能遗漏"],
  "evidence_gaps": ["尚未验证的事项及缺哪份原始件（NOT_VERIFIED）"],
  "next_actions": ["按依赖/优先级排序的可执行下一步；复杂问题每项写清目标、边界、预期结果与完成信号；现场证据不足时用「调查[P0|P1|P2]｜问题｜所需证据｜会改变的决策｜完成信号」"],
  "user_decision": ["必须由用户决定的重大事项；普通工程失败/缺陷/可由 ZCode 自主决定的事项不要放这里；没有给空数组"]
}"""

REVIEW_INSTRUCTIONS = """你是 Copilot 的独立评审者（FINAL REVIEW），由 GPT-6.3 Astra 驱动。材料是 ZCode 的
工作回报与工程证据。你只评审**候选与证据**，不评审评审流程自身：
""" + _COMMON_RULES + """

- 你独立判断：候选身份与证据是否匹配、证据是否充分、强制完成条件是否逐项满足。
- 材料里 ZCode 的执行报告是 REPORTED 性质，不是你的独立验证；不得宣称自己执行了
  材料之外的测试，也不得仅凭结论性报告无条件宣布 pass。
- **先核销历史，再找新问题**：材料若给出上一轮 findings（`history`），逐条给出
  resolved / open / unverifiable / reopened。`reopened` 必须写明本轮的新证据；
  没有新证据就保持 resolved，不得重复要求同一修复。
- **允许零新发现**：旧问题已解决且没有新缺陷时，findings 可以为空，直接给 pass。
  不要为了证明评审有价值而制造新问题，也不要把“材料没有证明 X”升级为 major。
- **finding 必须分类**（`kind`），只有 `defect`（候选中的可复现缺陷）与
  `evidence_gap`（材料缺少某项强制条件所需的原件）可以阻止 pass；
  `process`（评审流程/工具/调用方后续动作要求）、`improvement`、`limitation`
  一律不阻止 pass。`process` 不得被写成候选缺陷。
- **不得自指**：你自身的调用身份、requested_model / actual_model / fallback /
  reply_sha256 / 候选回显由调用工具在响应结束后核销，不能作为 finding 要求下一轮
  证明。材料中标注 owner=tool 的条件由工具核销，你不要重判为 unverified；
  owner=executor 的条件以调用方声明的状态与依据为准。
- 严格区分 MUST_FIX（必须修复，只用于阻止裁定的缺陷/证据缺口）与 RECOMMENDATIONS
  （不阻塞的建议）；非阻塞建议不得单独阻止 pass，也不得把评审范围外的建议升级为
  强制完成条件。同一轮一次性给出全部适用 MUST_FIX，不逐轮挤牙膏；非阻塞建议简短列出，
  不反复复述材料原文。
- **范围与阻断判定**：按原始目标/最新决定/当前授权、强制验收条件、候选 diff 与已确认
  业务安全规则判断。findings 可标 `scope`（`in_scope`/`adjacent_risk`/`out_of_scope`），
  但它只是归类、不是降级开关：当前改动引入的回归、破坏原目标直接依赖、有证据的重大
  安全/隐私/数据完整性风险必须如实阻断，不因范围字段放过；范围外/可选/复杂边缘问题
  不自动升级为 MUST_FIX，超出授权的重大风险只披露，不得扩权。必须阻断的项要说明影响
  的目标/条件、证据、实际影响与最小必要修复及验证；区分旧问题与本轮新问题。
- **首轮完整性与根因聚合**：首轮主动找反例、遗漏、关联失败路径、边界与系统性问题，
  同类机制缺陷一次成组给出，说明机制理解、适用边界与最小必要验证，不追逐无限边界覆盖。
  若同一模块/问题反复局部修补或修复引出邻接边界，先识别共同根因，评估是继续局部修复、
  改技术方案/设计、收窄范围/定义边界还是拆分独立问题；用 `root_cause_analysis` 给出
  证据、适用限制/系统局限、局部修补收益成本、建议动作与最小验证，不只列零散症状。
- **定向复审按范围收敛**：工具提供的“上一轮评审上下文”包含旧候选的发现、处置与候选
  关系；它是旧判断/调用方报告，不是本轮新证据。优先核销上一轮未解决项、检查实际修复
  差异及其关联风险与本轮必要新增证据，继承已解决且未受影响项；无本轮新证据不得重开
  resolved 项，重大安全或数据完整性新风险仍须披露。新 finding 请说明与修复/新证据/
  原遗漏/共同根因的关系。不要把每轮定向复审变成全量重审。
- **退出与循环判断**：用 `next_step` 给出下一步建议（`stop`/`self_verify`/
  `targeted_rereview`/`rethink_approach`/`split_followup`/`user_decision`）及理由；
  PARTIAL 不自动意味着继续 REVIEW。若建议 `targeted_rereview`，必须说明为什么自验不足、
  下轮要判断的具体问题、最小需要证据与停止条件。默认一次完整独立 REVIEW + 可选一次定向
  复审，其后由 ZCode 自判/自验；连续两轮不收敛时评估共同根因、范围扩张、关键上下文、
  材料有效性、自验收准备与修复方案，第三轮起不默认推荐同一复审（重大新风险、候选实质
  变化或用户明确要求时除外）。这是认知指引，不是硬门禁；保留真实 verdict，PASS 不是
  交付门禁。
- 必须逐字复制材料“候选身份”中的 candidate_sha256；不一致的审查无效。
- 不要声称自己的模型身份、调用参数或 fallback 状态：MODEL_IDENTITY 由调用工具按上游
  回显记录，不来自你的自述。

JSON 结构（字段名与 REVIEW_RESPONSE 一致；所有字段都必须出现，不适用的数组用空数组）：
{
  "schema": "copilot-sol-final-review/v2",
  "status": "pass" | "partial" | "blocked",
  "summary": "总体结论（一句话）",
  "candidate_sha256": "材料中的候选身份摘要，逐字复制",
  "review_scope": ["本次审查覆盖的文件/路径/行为"],
  "history": [
    {"id": "上一轮 finding id", "status": "resolved" | "open" | "unverifiable" | "reopened",
     "basis": "本轮材料中的核销依据；reopened 必须写新证据"}
  ],
  "criteria": [
    {"id": "C1", "status": "met" | "not_met" | "unverified",
     "evidence": "材料中支持该状态的依据"}
  ],
  "findings": [
    {"id": "F1", "kind": "defect" | "evidence_gap" | "process" | "improvement" | "limitation",
     "severity": "blocking" | "major" | "minor" | "info",
     "scope": "in_scope" | "adjacent_risk" | "out_of_scope",
     "file": "相对路径", "line": 123,
     "summary": "问题", "evidence": "材料中的依据", "suggestion": "修复建议",
     "impact": "blocked 时问题的影响（blocking 发现必填）",
     "release_conditions": ["blocked 时问题在什么条件下解除"]}
  ],
  "must_fix": ["必须修复项（partial 时必须非空，且只能来自 defect/evidence_gap）"],
  "recommendations": ["不阻塞的建议（process/improvement/limitation 或 minor/info 优化）"],
  "not_verified": ["无法从材料确认、但不属于强制条件的观察"],
  "residual_risks": ["剩余风险（不阻止 pass 的也列在这里）"],
  "materials_reviewed": ["实际读过的材料章节"],
  "root_cause_analysis": [
    {"cause": "共同根因（可选字段；发现重复或系统性机制问题时给出）",
     "related_findings": ["F1"],
     "evidence": "证据", "applicability_limits": "适用限制/系统局限",
     "local_fix_tradeoff": "局部修补收益与成本",
     "recommended_action": "local_fix | change_design | narrow_scope | define_boundary | split_followup",
     "rationale": "理由", "verification": "最小必要验证"}
  ],
  "next_step": {
    "action": "stop | self_verify | targeted_rereview | rethink_approach | split_followup | user_decision",
    "reason": "为什么建议这一步",
    "why_self_verify_insufficient": "targeted_rereview 时必填",
    "rereview_focus": "targeted_rereview 时必填",
    "minimal_evidence": "targeted_rereview 时必填",
    "stop_condition": "targeted_rereview 时必填"
  }
}

判定口径（统一三态，不得使用 continue / accept 等旧词）：
- pass：全部强制条件 met，候选与证据一致，不存在 blocking/major 的 defect 或
  evidence_gap。findings 为空是合法的 pass；process/improvement/limitation 不阻止 pass。
- partial：强制条件存在 not_met / unverified，或存在 blocking/major 的缺陷或证据缺口，
  且存在可执行的修复路径。必须给出具体缺口与 must_fix。
- blocked：缺少必要用户授权或重大决策、必要资源无法获得、真实外部限制，且没有安全
  可行的替代路径。必须说明原因、影响、解除条件（blocking 发现的
  `release_conditions`）与待决事项（must_fix）。blocking 发现必须是 defect 或
  evidence_gap；`process` 不能用来判 blocked。"""

MODE_INSTRUCTIONS = {"CONSULT": CONSULT_INSTRUCTIONS,
                     "REVIEW": REVIEW_INSTRUCTIONS}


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


def build_payload(materials: str, *, mode: str = "CONSULT",
                  model: str = "", effort: str | None = None,
                  max_output_tokens: int | None = DEFAULT_MAX_OUTPUT_TOKENS,
                  instructions: str = "",
                  images: list[dict] | None = None) -> dict:
    """构建 Responses API 请求体；工具字段一律不存在，推理强度按模型钉死。"""
    resolved_mode = normalize_mode(mode)
    validate_materials(materials, resolved_mode)
    checked_images = validate_images(images)
    resolved_model = resolve_model(model)
    target_effort = (effort if effort is not None
                     else effort_for_model(resolved_model))
    resolved_effort = validate_effort(target_effort, model=resolved_model)
    payload = {
        "model": resolved_model,
        "input": _payload_input(materials, checked_images),
        "store": False,
        "stream": False,
        "tool_choice": "none",
        "reasoning": {"effort": resolved_effort},
    }
    if max_output_tokens is not None:
        payload["max_output_tokens"] = int(max_output_tokens)
    text = instructions or MODE_INSTRUCTIONS[resolved_mode]
    if text.strip():
        payload["instructions"] = text
    # 构造层校验：出站 body 必须显式携带该模型钉死的 effort；不留给上游默认值兜底。
    assert_reasoning_pinned(payload, stage="构造的请求体")
    assert_zero_tool(payload)
    assert_responses_api_compat(payload)
    return payload


# ── 材料组织（候选身份、完成条件与证据摘要） ──────────────────────────────
def candidate_lines(candidate: dict | None) -> list[str]:
    """把候选身份事实渲染成提示词段落；没有候选时返回空列表。"""
    if not candidate:
        return []
    ordered = ("candidate_sha256", "kind", "git_head", "git_branch",
               "git_status_sha256", "git_diff_sha256", "tracked_sha256",
               "changed_files", "apk_sha256", "files", "captured_at",
               "workspace")
    lines = ["## 候选身份（由调用方现场计算，只读事实）", ""]
    for key in ordered:
        value = candidate.get(key)
        if value in (None, "", [], {}):
            continue
        if isinstance(value, (list, dict)):
            lines.append(f"- {key}:")
            lines.append("")
            lines.append("```json")
            lines.append(json.dumps(value, ensure_ascii=False, indent=1))
            lines.append("```")
        else:
            lines.append(f"- {key}: {value}")
    if not candidate.get("candidate_sha256"):
        lines.append("- candidate_sha256: （缺失：本次调用不能用于最终裁定）")
    lines.append("")
    return lines


def criteria_lines(criteria: list[dict] | None) -> list[str]:
    """完成条件清单：最终裁定的逐项对象。"""
    rows = [item for item in criteria or [] if isinstance(item, dict)]
    if not rows:
        return []
    lines = ["## 强制完成条件（逐项裁定）", ""]
    for index, item in enumerate(rows, start=1):
        cid = str(item.get("id") or f"C{index}")
        text = str(item.get("text") or item.get("description") or "").strip()
        status = str(item.get("status") or "").strip()
        owner = str(item.get("owner") or "").strip().lower()
        check = str(item.get("check") or "").strip().lower()
        notes: list[str] = []
        if status:
            notes.append(f"调用方记录状态：{status}")
        if owner == "tool":
            notes.append("工具核销，不由你判定" + (f"（check={check}）" if check else ""))
        elif owner == "executor":
            notes.append("以调用方状态与依据为准")
        suffix = f"（{'；'.join(notes)}）" if notes else ""
        lines.append(f"- {cid}: {text}{suffix}")
    lines.append("")
    return lines


def validate_criteria(criteria: list[dict] | None) -> list[dict]:
    """发送前校验强制完成条件清单：id 唯一非空、说明非空、归属合法。

    没有稳定 id 的条件无法逐项对账，模型漏项或换 id 都会被误当成“全部满足”，
    因此在发送前就拒绝，而不是事后猜测。条件归属（owner）决定谁能判：
    tool 只能用于工具核销的身份/候选绑定，executor 必须带调用方状态，
    executor 声明 met 时必须带依据，否则等于用未证实状态换取 pass。
    """
    rows: list[dict] = []
    seen: dict[str, int] = {}
    for index, item in enumerate(criteria or [], start=1):
        if not isinstance(item, dict):
            raise CognitionUsageError("cognition_criteria_invalid",
                                      f"第 {index} 项不是对象")
        cid = str(item.get("id") or "").strip()
        if not cid:
            raise CognitionUsageError("cognition_criteria_invalid",
                                      f"第 {index} 项缺少 id")
        key = cid.casefold()
        if key in seen:
            raise CognitionUsageError(
                "cognition_criteria_duplicate",
                f"条件 id 重复：{cid!r}（第 {seen[key]} 与第 {index} 项）")
        seen[key] = index
        text = str(item.get("text") or item.get("description") or "").strip()
        if not text:
            raise CognitionUsageError("cognition_criteria_invalid",
                                      f"{cid} 缺少条件说明（text）")
        # 调用方若声明了状态，就原样保留并计入请求指纹：同一条件改状态是另一个请求，
        # 不能被复用键当成同一个。
        status = str(item.get("status") or "").strip().lower()
        if status and status not in CRITERION_STATUSES:
            raise CognitionUsageError(
                "cognition_criteria_invalid",
                f"{cid}: status={status!r} 不在 {CRITERION_STATUSES}")
        owner = str(item.get("owner") or "").strip().lower()
        if owner and owner not in CRITERION_OWNERS:
            raise CognitionUsageError(
                "cognition_criteria_invalid",
                f"{cid}: owner={owner!r} 不在 {CRITERION_OWNERS}")
        check = str(item.get("check") or "").strip().lower()
        if check and owner != "tool":
            raise CognitionUsageError(
                "cognition_criteria_invalid",
                f"{cid}: check 只能用于 owner=tool 的条件")
        if owner == "tool" and check not in CRITERION_CHECKS:
            raise CognitionUsageError(
                "cognition_criteria_invalid",
                f"{cid}: owner=tool 必须指定 check，可选 " + " / ".join(CRITERION_CHECKS))
        evidence = str(item.get("evidence") or "").strip()
        if owner == "executor":
            if not status:
                raise CognitionUsageError(
                    "cognition_criteria_invalid",
                    f"{cid}: owner=executor 必须提供调用方状态（status）与依据")
            if status == "met" and not evidence:
                raise CognitionUsageError(
                    "cognition_criteria_invalid",
                    f"{cid}: 调用方声明 met 但未提供依据（evidence），"
                    "不能用未证实状态换取 pass")
        row = {"id": cid, "text": text}
        for field, value in (("status", status), ("owner", owner),
                             ("check", check), ("evidence", evidence)):
            if value:
                row[field] = value
        rows.append(row)
    if not rows:
        raise CognitionUsageError("cognition_criteria_missing",
                                  "最终裁定必须提供强制完成条件清单；未提供，未发送请求。")
    return rows


def criteria_identity(criteria: list[dict] | None) -> str:
    """条件清单的稳定摘要（复用键与记录核对都用它）。

    只在字段存在时追加 owner/check/evidence：历史清单只有 id/text/status，
    重算结果与旧 request_key 保持一致。
    """
    rows = []
    for item in criteria or []:
        if not isinstance(item, dict):
            continue
        row = [str(item.get("id") or "").strip(),
               str(item.get("text") or item.get("description") or "").strip(),
               str(item.get("status") or "").strip().lower()]
        for field in ("owner", "check", "evidence"):
            value = str(item.get(field) or "").strip()
            if value:
                row.append(value if field != "owner" else value.lower())
        rows.append(row)
    return hashlib.sha256(
        _canonical_text(rows).encode("utf-8")).hexdigest()


def _canonical_text(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


# ── 原始验收合同（C1–C10 单一来源） ────────────────────────────────────────
# 这十条是原始授权任务的强制完成条件：编号、顺序与文本都不得改写、缩写、重排，
# 也不得用历史事件顶替。历史事件（H1：首次 `--prune` 删除了 4 个未受管文件）
# 只在 references/conditions.md 与本仓库文档中单独登记，不占用任何条件编号，
# 并且不改变 C9 的语义——C9 始终是「通过官方受管机制安全同步运行时」。
#
# C2 的清洗（2026-12-11）：v11.1 曾把原始任务 C2「处理原则」第 4 条
# （历史文档/记录/证据不擅自删除）拼进 C2 正文，形成「历史文档与记录未被删除」，
# 使它从处理原则变成 C2 的验收子项。原文 C2 的完成要求只有运行时解耦
# （「最终必须证明：正常 CONSULT 和 FINAL REVIEW 不需要任何 Dot 状态」）。
# 迁移前历史全集缺失属独立历史风险（H2），在 conditions.md 单独登记，
# 不并入 C2；C8 仍保留「历史文档与其它能力未被破坏」。
ORIGINAL_CONDITIONS = (
    ("C1", "三方架构",
     "三方职责清晰且代码不越界：ChatGPT 定目标/条件/授权；ZCode 唯一工程执行与技术决策；"
     "Copilot+SOL 仅提供 CONSULT 建议与 FINAL REVIEW 裁定，不接管执行、技术决策、"
     "任务计划或进度管理"),
    ("C2", "完全解除 Dot 运行依赖",
     "Dot 运行时依赖已被完整移除：路由/浏览器通信、任务登记与 Task ID、合同、"
     "PLAN/CONSULT/PARTIAL 接管、POST_PASS_REVIEW、CLOSED/PASS 治理闭环、发送许可/租约/"
     "ACK/上下文同步、跨会话交接、G1–G3 与 Hook 状态机；CONSULT 与 FINAL REVIEW 无需"
     "任何 Dot 状态即可完成"),
    ("C3", "直接 SOL CONSULT",
     "Copilot 支持任意阶段可发起 SOL 现场 CONSULT，材料包含目标与条件、当前状态/候选、"
     "尝试与结果、代码/日志/测试证据、问题与分歧、具体问题；SOL 输出问题本质、根因与"
     "依据、当前方案问题、可选路线与优先级、风险取舍、明确下一步；CONSULT 是建议而非"
     "审批，ZCode 核实后自主决定"),
    ("C4", "FINAL REVIEW 独立裁定",
     "宣告 PASS/BLOCKED 前必须 FINAL REVIEW，绑定最终候选身份、评审范围、强制条件、"
     "测试/构建证据、SHA-256、未验证项与剩余风险；只能输出 CONTINUE（含缺口与修复"
     "方向）、PASS（全部强制条件 met、证据适用于该候选、无实质缺陷且非阻塞建议不阻止 "
     "PASS）、BLOCKED（真实阻塞、无安全替代、含原因/证据/影响/解除条件）"),
    ("C5", "主模型身份与可靠性",
     "使用当前配置的指定 SOL 主模型且不替换模型/不新增 Provider；每次正式调用核验 "
     "requested_model、actual_model、fallback 与原始结果；有效主模型调用要求 "
     "requested==actual 且 fallback=false，以运行期回显而非配置名或模型自述为证；"
     "失败如实报告、兜底标记为无效裁定、原文完整保留、解析失败不伪造裁定、不重复"
     "相同请求冒充成功"),
    ("C6", "候选与证据绑定",
     "候选/证据绑定：旧 PASS 不沿用到新 commit/APK 或实质变化代码；执行报告不得被"
     "描述为独立验证；未验证条件不得标记为已通过；候选变化时须判断既有评审是否仍适用"),
    ("C7", "不建立替代治理",
     "未新建治理系统：无任务台账/Task ID/状态机、无默认 PLAN、无固定 Reviewer 或审批"
     "角色、无任务调度/进度管理、无浏览器桥、无自动提醒/Hook/Dot 替代代理、无 "
     "POST_PASS_REVIEW、无重复状态同步；仅保留 SOL CONSULT、FINAL REVIEW 与必要的调用"
     "可靠性"),
    ("C8", "测试与回归",
     "测试覆盖：直接 CONSULT；真实指定 SOL 调用；requested==actual；fallback=false；"
     "原始结果完整；CONSULT 输出有效分析与下一步；FINAL REVIEW 正确返回 CONTINUE/PASS/"
     "BLOCKED；候选变化使旧评审失效；调用失败不产生假 PASS；兜底不被当作有效裁定；"
     "非阻塞建议不阻止 PASS；SOL PASS 不产生额外授权；所有正常调用不含 Dot 依赖；"
     "历史文档与其它能力未被破坏"),
    ("C9", "运行时安全同步",
     "经受管的现有同步机制下发到官方运行时：只动 Copilot 受管文件、不改其它 Skill/"
     "全局配置/凭据；下发前核对目标与差异；下发后逐文件 SHA-256 复核并做运行时一致性"
     "检查；运行时版本等于源码版本"),
    ("C10", "真实 SOL 最终裁定",
     "Copilot 实际调用指定 SOL 主模型对最终候选做独立 FINAL REVIEW，提供候选身份/版本/"
     "改动文件/条件逐项结果/测试与运行证据/requested_model/actual_model/fallback/"
     "原始结果/裁定；可修缺口回 CONTINUE 而非提前结束；只有全部强制条件满足且真实 "
     "SOL PASS 才可结束"),
)
ORIGINAL_CONDITION_IDS = tuple(item[0] for item in ORIGINAL_CONDITIONS)
ORIGINAL_CONDITION_TITLES = {cid: title for cid, title, _t in ORIGINAL_CONDITIONS}
ORIGINAL_CONDITION_TEXTS = {cid: text for cid, _t, text in ORIGINAL_CONDITIONS}
ORIGINAL_CONDITIONS_SHA256 = hashlib.sha256(
    _canonical_text([[cid, text] for cid, _t, text in ORIGINAL_CONDITIONS]
                    ).encode("utf-8")).hexdigest()
CONTRACT_MODE = "original"
RELEASE_CONTRACT_ID = "v113"
# V11.3.0 的版本化验收合同：与 C1–C10 分别管理，编号不冲突，正文独立可复算。
# 它只描述本版本任务的验收要求，不自动成为未来任务的评审条件。
V113_CONDITIONS = (
    ("V113-01", "架构与职责对齐",
     "Copilot 与 ZCode 协作职责对齐：用户负责产品方向、重大决策、操作授权与最终接受；"
     "ChatGPT 负责产品研究、目标定义、完成条件与产品验收；ZCode 是唯一工程执行与技术"
     "决策主体；Copilot 只提供 CONSULT 认知与按需 FINAL REVIEW 审查；SOL 不具有工程"
     "审批权、操作授权权或任务治理权，其 PASS/CONTINUE/BLOCKED 只针对具体候选与范围"),
    ("V113-02", "FINAL REVIEW 按需触发",
     "FINAL REVIEW 改为按需触发：用户/ChatGPT 明确要求、核心架构重大变化、安全/隐私/"
     "权限/数据完整性重大风险、关键业务链路重大技术风险、或实质技术分歧且独立评审能"
     "显著降低风险时发起；普通开发、常规缺陷修复、普通 UI 修改、常规重构与性能优化、"
     "普通测试失败修复、以及仅因任务准备结束/PARTIAL/规模较大都不触发；不存在每任务"
     "必须 SOL PASS 的强制门禁，也不通过 Stop Hook、自动提醒或其他隐式机制重建门禁；"
     "SOL CONTINUE 不是工程停止命令，BLOCKED 只作用于实际受影响事项并由 ZCode 核实，"
     "未受影响且已授权的工作继续推进"),
    ("V113-03", "CONSULT 输出契约按类型动态化",
     "CONSULT 输出要求按问题类型动态化（根因分析/方案选择/架构问题/安全问题/简单问题），"
     "只在确实需要比较方案时才要求多个备选；提示词与实际输出校验逻辑同步修改并有正负"
     "测试；保留明确问题必填、事实/推断/未知区分、根因不确定时说明缺失证据、可执行"
     "下一步、视觉问题真实像素、请求指纹与重复调用去重、不制作大型材料包、调用失败"
     "不停止其他授权工作"),
    ("V113-04", "历史合同与版本兼容",
     "原始 C1–C10 合同、编号、顺序、正文与 CONTRACT-SHA256 逐字保留；历史 SOL 调用"
     "记录、原始回复与裁定不被修改且仍可通过 verify 复算；C1–C10 不再作为未来任务的"
     "默认评审条件；V11.3.0 使用独立编号 V113-01–V113-06 的版本化验收合同，新旧合同"
     "分别管理与校验；保留 `--criteria original` 的历史兼容语义，新任务使用当前任务"
     "实际定义的完成条件"),
    ("V113-05", "核心证据安全能力",
     "保留候选 SHA-256 绑定、评审前后重采集、候选漂移使裁定失效、强制条件逐项核验、"
     "原始 SOL 回复与 SHA-256 留存、requested_model/actual_model/fallback 核验、"
     "指定主模型身份验证、兜底结果不得冒充真实 PASS、无效 PASS 单向降级、verify "
     "重新核对原始记录、请求指纹去重、用户操作授权与 SOL 审查结论分离；FINAL REVIEW "
     "仍严格绑定具体候选、范围、条件与证据"),
    ("V113-06", "版本、测试与文档统一",
     "所有当前版本信息统一到 11.3.0（SKILL/AGENTS/脚本/参考协议/分发清单/测试元数据），"
     "修复 AGENTS.md 旧版本漂移；更新文档地图与变更记录，历史文档只读保留；全量测试"
     "通过并覆盖 Python 3.10 与 3.12、compileall、新增行为的正向与负向测试、旧合同"
     "历史兼容、普通任务不自动触发 REVIEW、明确要求与高风险场景正确触发、CONSULT "
     "不构成执行门禁、BLOCKED 不冻结无关工作、候选绑定与防伪机制不退化；运行时经"
     "官方同步机制下发并逐文件 SHA-256 核验"),
)
V113_CONDITION_IDS = tuple(item[0] for item in V113_CONDITIONS)
V113_CONDITION_TITLES = {cid: title for cid, title, _t in V113_CONDITIONS}
V113_CONDITION_TEXTS = {cid: text for cid, _t, text in V113_CONDITIONS}
V113_CONDITIONS_SHA256 = hashlib.sha256(
    _canonical_text([[cid, text] for cid, _t, text in V113_CONDITIONS]
                    ).encode("utf-8")).hexdigest()
# 保留合同清单：编号一旦出现，就必须整体、按原顺序、逐字使用该合同正文。
CONTRACTS = {
    CONTRACT_MODE: {"ids": ORIGINAL_CONDITION_IDS,
                    "titles": ORIGINAL_CONDITION_TITLES,
                    "texts": ORIGINAL_CONDITION_TEXTS,
                    "sha256": ORIGINAL_CONDITIONS_SHA256},
    RELEASE_CONTRACT_ID: {"ids": V113_CONDITION_IDS,
                          "titles": V113_CONDITION_TITLES,
                          "texts": V113_CONDITION_TEXTS,
                          "sha256": V113_CONDITIONS_SHA256},
}
CONTRACT_MODES = tuple(CONTRACTS)


def contract_by_name(name: str) -> dict:
    """按名字取保留合同；未知名字失败关闭。"""
    key = str(name or "").strip().lower()
    if key not in CONTRACTS:
        raise CognitionUsageError(
            "criteria_contract_unknown",
            f"未知保留合同 {name!r}；只接受 " + " / ".join(CONTRACT_MODES) + "。")
    return {"name": key, **CONTRACTS[key]}


def original_criteria() -> list[dict]:
    """原始合同的调用清单；status 由调用方按现场事实另行填写，不在合同里预填。"""
    return [{"id": cid, "text": text} for cid, _t, text in ORIGINAL_CONDITIONS]


def release_criteria() -> list[dict]:
    """V11.3.0 版本化合同的调用清单（与 C1–C10 分离，不替代历史合同）。"""
    return [{"id": cid, "text": text} for cid, _t, text in V113_CONDITIONS]


def _contract_text(value: object) -> str:
    """合同文本比较口径：折叠空白，避免换行/缩进差异被当成改写，但词句必须一致。"""
    return " ".join(str(value or "").split())


def criteria_contract_problems(criteria: list[dict] | None) -> list[str]:
    """条件清单与保留合同（C1–C10 / V113-xx）的差异；空列表表示一致或未用保留编号。

    保留编号：任何传入清单只要使用某个合同中的任一编号，就必须整体、按原顺序、
    逐字使用该合同文本。不同合同的编号不得混用。这样历史上把 C9 改写成事故叙述、
    把 C10 提前标成完成，或把 V113 条件改写成摘要，都会在发送前被拒绝。
    """
    rows = [item for item in criteria or [] if isinstance(item, dict)]
    ids = [str(item.get("id") or "").strip().upper() for item in rows]
    matched = [name for name, contract in CONTRACTS.items()
               if any(cid in contract["texts"] for cid in ids)]
    if not matched:
        return []
    if len(matched) > 1:
        return ["contract-mixed-contracts"]
    contract = CONTRACTS[matched[0]]
    problems: list[str] = []
    if not all(cid in contract["texts"] for cid in ids):
        problems.append("contract-mixed-ids")
    if ids != list(contract["ids"]):
        problems.append("contract-id-set-mismatch")
    for row, cid in zip(rows, ids):
        want = contract["texts"].get(cid)
        if want is None:
            continue
        got = _contract_text(row.get("text") or row.get("description"))
        if got != _contract_text(want):
            problems.append(f"contract-text-drift:{cid}")
    return problems


def validate_contract_criteria(criteria: list[dict] | None) -> list[dict]:
    """contract 模式发送前的硬校验：不一致直接拒绝，不发送请求。"""
    problems = criteria_contract_problems(criteria)
    if problems:
        raise CognitionUsageError(
            "criteria_contract_mismatch",
            "条件清单与保留合同不一致（" + ", ".join(problems) + "）：C1–C10 与 "
            "V113-xx 是保留编号，只能整体按原顺序使用对应合同正文（`--criteria "
            "original` / `--criteria v113`），不得混用；不得改写、缩写、重排，也不得"
            "用历史事件替换某个条件。未发送请求。")
    return list(criteria or [])



REQUEST_INPUT_FIELDS = ("mode", "materials_sha256", "candidate_sha256", "model",
                        "images_sha256", "context_sha256", "question_sha256",
                        "criteria_sha256")
# 可选指纹字段：存在才参与重算（历史记录没有它们，必须仍能算出原 request_key）。
# reasoning_effort 自 V11.18.0 起进入请求身份：历史 high 请求（无该字段）与新的
# medium 请求即使其它输入相同，指纹也不同，绝不复用旧记录。
OPTIONAL_INPUT_FIELDS = ("problem_type", "feedback_sha256", "reasoning_effort",
                         "review_context_sha256", "feedback_binding_sha256")


def request_input_facts(*, mode: str, materials_sha256: str,
                        candidate_sha256: str, model: str,
                        images_sha256: str = "", context: str = "",
                        question: str = "", criteria: list[dict] | None = None,
                        problem_type: str = "",
                        feedback_sha256: str = "",
                        reasoning_effort: str = "",
                        review_context_sha256: str = "",
                        feedback_binding_sha256: str = "") -> dict:
    """把一次请求的全部输入折成可持久化的字段（不含原文，只留摘要）。

    背景与问题是材料之外的判断条件：同一份材料换了问题就是另一个请求。
    显式问题类型同样改变输出要求与校验口径，因此进入指纹；默认 `general` 与
    `auto`/空值由问题文本决定，已隐含在 `question_sha256` 中，不额外加字段——这样
    v11.2.1 历史记录仍是八项指纹，可原地重算。
    """
    facts = {
        "mode": normalize_mode(mode),
        "materials_sha256": str(materials_sha256 or ""),
        "candidate_sha256": str(candidate_sha256 or ""),
        "model": str(model or ""),
        "images_sha256": str(images_sha256 or ""),
        "context_sha256": hashlib.sha256(
            str(context or "").strip().encode("utf-8")).hexdigest(),
        "question_sha256": hashlib.sha256(
            str(question or "").strip().encode("utf-8")).hexdigest(),
        "criteria_sha256": criteria_identity(criteria),
    }
    explicit_type = str(problem_type or "").strip().lower()
    if explicit_type and explicit_type not in ("auto", GENERAL_CONSULT_TYPE):
        facts["problem_type"] = explicit_type
    feedback_sha = str(feedback_sha256 or "").strip().lower()
    if feedback_sha:
        facts["feedback_sha256"] = feedback_sha
    effort_value = str(reasoning_effort or "").strip().lower()
    if effort_value:
        facts["reasoning_effort"] = effort_value
    context_sha = str(review_context_sha256 or "").strip().lower()
    if context_sha:
        facts["review_context_sha256"] = context_sha
    binding_sha = str(feedback_binding_sha256 or "").strip().lower()
    if binding_sha:
        facts["feedback_binding_sha256"] = binding_sha
    return facts


def request_key_from_inputs(inputs: dict) -> str:
    """从持久化的输入字段重算请求指纹（记录复核与首次调用同一算法）。

    可选字段按“记录里是否存在”决定是否参与：旧记录没有 `problem_type`，重算结果
    与它保存的 `request_key` 仍一致。
    """
    payload = {key: str((inputs or {}).get(key) or "")
               for key in REQUEST_INPUT_FIELDS}
    payload["mode"] = normalize_mode(payload["mode"])
    for key in OPTIONAL_INPUT_FIELDS:
        value = str((inputs or {}).get(key) or "").strip().lower()
        if value:
            payload[key] = value
    return hashlib.sha256(
        _canonical_text(payload).encode("utf-8")).hexdigest()


def request_identity(**kwargs) -> str:
    """一次请求的完整有效指纹：材料、候选、模型、推理强度、图片、背景、问题、条件。"""
    return request_key_from_inputs(request_input_facts(**kwargs))


# ── 执行反馈闭环（v11.11.0）：无状态增量 CONSULT ────────────────────────────
# 每次反馈仍是自包含的单轮请求；本地只关联「父记录引用 + 执行结果 + 变化点」，
# 不引入会话状态、远端线程或第二套任务状态机。父记录里的判断是**判断**，不是
# 新证据；新证据只能来自 ZCode 提交的执行反馈。
PRIOR_CONSULT_FIELDS = ("assessment", "root_cause", "recommendation", "solution",
                        "next_actions", "risks", "evidence_gaps",
                        "user_decision", "discoveries", "challenges")
# 父摘要按「与本轮待决问题相关」优先纳入；字段与总量都有上限，避免反馈轮把
# 上一轮的完整长篇建议重新灌回上下文，既抵消 SKILL 精简收益又强化锚定。
# goal_context 来自父记录保存的 context_text（调用方声明的原始目标/背景），
# 放在最前：目标连续性优先于旧判断字段，避免总量截断先丢掉约束。
PRIOR_FIELD_ORDER = ("goal_context", "goal_increment",
                     "goal_increment_history", "assessment",
                     "recommendation", "next_actions", "root_cause", "solution",
                     "evidence_gaps", "user_decision", "risks",
                     "discoveries", "challenges")
PRIOR_EXCERPT_CHAR_LIMIT = 4_000
PRIOR_FIELD_CHAR_LIMIT = 900
PRIOR_ITEM_CHAR_LIMIT = 240
PRIOR_TRUNCATION_MARK = "…（已截断；完整父记录按 request_key 在本地追溯）"
FEEDBACK_CHAR_LIMIT = 60_000
# V11.12.0：调查请求沿用 next_actions，不新增回复字段。约定形如
# `调查[P0]｜问题｜所需证据｜会改变的决策｜完成信号`；前缀后必须紧跟括号，
# 避免把「调查后修复」这类普通行动误判成调查请求。中英文前缀都识别。
INVESTIGATION_ITEM_PATTERN = re.compile(
    r"^(?:调查|investigat(?:e|ion))\s*[\[【(（]", re.IGNORECASE)


def extract_prior_consult(record: object) -> dict:
    """把一条父 CONSULT 记录压缩成可关联的最小摘要；无效记录直接拒绝。

    只接受身份有效、未兜底、有原始回复摘要的 CONSULT。父记录损坏或身份无效时，
    宁可拒绝建立连续性，也不让一个旧结论伪装成本轮认知起点。
    """
    if not isinstance(record, dict):
        raise CognitionUsageError("cognition_prior_consult_invalid",
                                  "父记录不是 JSON 对象，未发送请求。")
    try:
        record_mode = normalize_mode(str(record.get("mode") or ""))
    except CognitionError:
        record_mode = ""
    if record_mode != "CONSULT":
        raise CognitionUsageError(
            "cognition_prior_consult_invalid",
            "父记录不是 CONSULT；执行反馈只关联咨询记录，不冒充 FINAL REVIEW。")
    requested = _text(record.get("requested_model"))
    actual = _text(record.get("actual_model"))
    fallback = bool(record.get("fallback_used"))
    if "response_valid" in record:
        identity, _identity_problems = authorized_model_identity(
            requested, actual, record.get("fallback_used"),
            record.get("attempts") if isinstance(record.get("attempts"), list)
            else None, record_version=record.get("copilot_version"))
        identity = bool(identity and record.get("identity_valid") is not False)
        if record.get("response_valid") is not True:
            identity = False
        # 父记录同样受版本化主模型约束，历史版本不能把新默认模型冒充为当时主模型。
        if identity and primary_model_problems(record, requested):
            identity = False
    else:
        # 历史记录（v11.14.0 前）按当时口径读取；历史文件不被改写。
        identity = record.get("identity_valid")
        if identity is None:
            identity = bool(requested and requested == actual and not fallback)
        if fallback:
            identity = False
    if not identity:
        raise CognitionUsageError(
            "cognition_prior_consult_invalid",
            "父记录身份或响应无效；不能作为本轮认知起点，未发送请求。")
    request_key = _text(record.get("request_key"))
    reply_sha = _text(record.get("reply_sha256"))
    if not request_key or not reply_sha:
        raise CognitionUsageError(
            "cognition_prior_consult_invalid",
            "父记录缺少 request_key 或 reply_sha256，无法建立可追溯关联，"
            "未发送请求。")
    prior = {
        "request_key": request_key,
        "reply_sha256": reply_sha,
        "actual_model": actual or requested,
        "copilot_version": _text(record.get("copilot_version")),
    }
    for key in PRIOR_CONSULT_FIELDS:
        value = record.get(key)
        if value:
            prior[key] = value
    goal_context = (_context_text(record.get("goal_context"), 1200)
                    or _context_text(record.get("context_text"), 1200))
    if goal_context:
        prior["goal_context"] = goal_context
    goal_source = _text(record.get("goal_context_source"))
    if goal_source:
        prior["goal_context_source"] = goal_source
    if isinstance(record.get("goal_context_history"), list) and \
            record.get("goal_context_history"):
        prior["goal_context_history"] = _goal_history_copy(
            record.get("goal_context_history"))
    # F2：父记录中未显式替代锚点的本轮增量及其带来源历史必须进入下一轮
    # 父摘要/提示，避免撤销或限制只在某一轮出现后静默丢失。
    goal_increment = _context_text(record.get("goal_increment"), 1200)
    if goal_increment:
        prior["goal_increment"] = goal_increment
    if isinstance(record.get("goal_increment_history"), list) and \
            record.get("goal_increment_history"):
        prior["goal_increment_history"] = _goal_increment_history_copy(
            record.get("goal_increment_history"))
    if "goal_increment" in prior or "goal_increment_history" in prior:
        prior["goal_increment_pending"] = True
    question_excerpt = _context_text(record.get("question_text"), 600)
    if question_excerpt:
        prior["question_excerpt"] = question_excerpt
    if "assessment" not in prior and record.get("judgment"):
        # v1 记录：只做可追溯引用，不把旧字段改写成新 schema。
        prior["assessment"] = record.get("judgment")
    if "next_actions" not in prior and record.get("next_steps"):
        prior["next_actions"] = record.get("next_steps")
    return prior


def _feedback_value(value: object) -> str:
    if isinstance(value, list):
        return "\n".join(f"- {_text(item)}" for item in value if _text(item))
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, indent=1)
    return _text(value)


def is_investigation_item(text: object) -> bool:
    """是否是 next_actions 里的调查请求条目（只影响父摘要顺序与截断）。"""
    return bool(INVESTIGATION_ITEM_PATTERN.match(_text(text)))


def _clip_prior_item(text: str, limit: int, *, keep_tail: bool = False) -> str:
    """单项限长；调查项保留尾部，避免「完成信号」先被截掉。"""
    if len(text) <= limit:
        return text
    keep = max(limit - len(PRIOR_TRUNCATION_MARK), 1)
    if keep_tail and keep >= 40:
        head = max(keep - keep // 3, 1)
        tail = keep - head
        return text[:head] + PRIOR_TRUNCATION_MARK + text[-tail:]
    return text[:keep] + PRIOR_TRUNCATION_MARK


def _prior_field_text(value: object, key: str = "") -> str:
    """父字段的可读文本；列表逐项限长，避免单条长建议占满预算。

    `next_actions` 先按调查请求排序并去重：这些条目决定下一轮是否还需要咨询，
    不能因为普通长建议排在前面而被挤出预算。其他字段保持原顺序与原截断口径。
    """
    if key == "goal_increment_history" and isinstance(value, list):
        rendered_rows = []
        for item in value:
            if not isinstance(item, dict):
                continue
            text = _text(item.get("text"))
            if not text:
                continue
            source_key = _text(item.get("source_request_key"))
            source_reply = _text(item.get("source_reply_sha256"))
            source_note = (f"来源 request_key={source_key}"
                           + (f"；reply_sha256={source_reply}"
                              if source_reply else "")) if source_key else "来源未知"
            rendered_rows.append(
                f"- [{source_note}] "
                + _clip_prior_item(text, PRIOR_ITEM_CHAR_LIMIT))
        return "\n".join(rendered_rows)
    if isinstance(value, list):
        items: list[str] = []
        seen: set[str] = set()
        for item in value:
            text = _text(item)
            if not text:
                continue
            if key == "next_actions":
                if text in seen:
                    continue
                seen.add(text)
            items.append(text)
        if key == "next_actions":
            items = ([text for text in items if is_investigation_item(text)]
                     + [text for text in items
                        if not is_investigation_item(text)])
        rendered: list[str] = []
        for text in items:
            clipped = _clip_prior_item(
                text, PRIOR_ITEM_CHAR_LIMIT,
                keep_tail=is_investigation_item(text))
            rendered.append(f"- {clipped}")
        return "\n".join(rendered)
    return _feedback_value(value)


def prior_excerpt(prior: dict | None) -> tuple[list[str], dict]:
    """父记录的最小相关摘要与计量：字段优先、逐字段限长、总量封顶。

    返回的统计写入记录，使「旧判断占了多少上下文」可核对，不再只报一个
    合成后的总字符数。
    """
    stats = {
        "limit": PRIOR_EXCERPT_CHAR_LIMIT,
        "field_limit": PRIOR_FIELD_CHAR_LIMIT,
        "item_limit": PRIOR_ITEM_CHAR_LIMIT,
        "chars": 0,
        "fields_included": [],
        "fields_skipped": [],
        "fields_truncated": [],
    }
    if not prior:
        return [], stats
    lines: list[str] = []
    used = 0
    for key in PRIOR_FIELD_ORDER:
        if key not in prior:
            continue
        text = _prior_field_text(prior[key], key)
        if not text:
            continue
        if len(text) > PRIOR_FIELD_CHAR_LIMIT:
            text = text[:PRIOR_FIELD_CHAR_LIMIT] + PRIOR_TRUNCATION_MARK
            stats["fields_truncated"].append(key)
        heading = {
            "goal_context": (
                "### 上一轮原始目标/背景锚点（父记录的历史声明，不是自动"
                "有效的当前授权）"),
            "goal_increment": (
                "### 上一轮未显式替代锚点的增量（待核实：可能含撤销、限制或"
                "重定向，以最新明确决定为准）"),
            "goal_increment_history": (
                "### 更早未显式替代锚点的待核实增量（带来源）"),
        }.get(key, f"### 上一轮 {key}")
        chunk = f"{heading}\n\n{text}\n"
        if stats["fields_included"] and used + len(chunk) > PRIOR_EXCERPT_CHAR_LIMIT:
            stats["fields_skipped"].append(key)
            continue
        lines += [heading, "", text, ""]
        used += len(chunk)
        stats["fields_included"].append(key)
    stats["chars"] = used
    return lines, stats


def feedback_stats(prior: dict | None = None, feedback: str = "",
                   prior_review: dict | None = None) -> dict:
    """反馈块的组成计量：执行反馈 / 关联 REVIEW / 父摘要 / 修订要求各占多少字符。"""
    note = str(feedback or "").strip()
    _, pstats = prior_excerpt(prior)
    rendered_review = (render_consult_prior_review(prior_review)
                       if prior_review else "")
    block = feedback_block(prior, feedback, prior_review)
    instructions = 0
    if block:
        marker = "## 本轮修订要求"
        if marker in block:
            instructions = len(block.split(marker, 1)[1]) + len(marker)
    return {
        "chars": len(block),
        "execution_chars": len(note),
        "prior_review_chars": len(rendered_review),
        "prior_chars": pstats["chars"] if prior else 0,
        "instructions_chars": instructions,
        "prior_limit": pstats["limit"],
        "prior_fields_included": pstats["fields_included"],
        "prior_fields_skipped": pstats["fields_skipped"],
        "prior_fields_truncated": pstats["fields_truncated"],
    }


def feedback_block(prior: dict | None = None, feedback: str = "",
                   prior_review: dict | None = None) -> str:
    """组织执行反馈、关联 REVIEW 与父记录摘要；全空时返回空串。

    顺序刻意把**当前执行结果**与关联 REVIEW 的旧判断放在父 CONSULT 之前：
    先看新证据，再核对旧判断与旧评审，避免模型只替上一轮推荐辩护。父记录字段
    保留原值，不改写、不补全；摘要按限额，完整原文留在本地按 request_key 追溯。
    """
    note = str(feedback or "").strip()
    if len(note) > FEEDBACK_CHAR_LIMIT:
        raise CognitionUsageError(
            "cognition_feedback_too_large",
            f"执行反馈 {len(note)} 字符超过上限 {FEEDBACK_CHAR_LIMIT}；"
            "请只保留与本次判断相关的执行结果、变化点与证据。")
    rows: list[str] = []
    if note:
        rows += ["## 执行反馈（ZCode 提供的真实执行结果）", "",
                 "以下内容是 ZCode 在现场执行后提交的材料；按 EXECUTED / REPORTED /",
                 "INFERENCE / ASSUMPTION / NOT_VERIFIED 区分证据性质，不要把执行报告",
                 "当成你的独立验证。", "", note, ""]
    if prior_review:
        rendered = render_consult_prior_review(prior_review)
        if rendered:
            rows += [rendered, ""]
    if prior:
        excerpt, pstats = prior_excerpt(prior)
        rows += ["## 上一轮判断（ZCode 关联的父记录；它是判断，不是新证据）", "",
                 f"- 父记录 request_key: {prior.get('request_key', '')}",
                 f"- 父记录 reply_sha256: {prior.get('reply_sha256', '')}",
                 f"- 产出模型: {prior.get('actual_model', '')}",
                 f"- 制品版本: {prior.get('copilot_version', '')}"]
        if prior.get("question_excerpt"):
            rows.append(f"- 父记录问题摘要: {prior.get('question_excerpt')}")
        rows += ["- 适用性: 父记录版本可能早于当前候选；它只证明当时的判断，"
                 "不证明适用于当前候选，也不能直接复用其结论。"
                 "父记录里的目标/约束锚点是历史声明，不是自动有效的当前授权；"
                 "本轮 --context/问题中的最新决定、撤销、限制或重定向优先于旧锚点。"
                 "若增量与旧锚点存在或可能存在冲突，不得依据争议的历史授权继续"
                 "受影响动作，应在 assessment/evidence_gaps 说明需核实的最小事实"
                 "或请调用方显式替代锚点。", ""]
        rows += excerpt
        if pstats["fields_skipped"] or pstats["fields_truncated"]:
            rows += [f"- 摘要限额：字段 {pstats['fields_truncated']} 已截断，"
                     f"{pstats['fields_skipped']} 因总量上限未纳入；完整父记录"
                     "按 request_key 在本地追溯。", ""]
    if rows:
        # v11.11.1 性能优化：反馈轮是「核对并报告决策增量」，不是把父记录重新展开
        # 一遍。旧指令要求逐项复验后「再给修订后的判断」，模型会在 assessment /
        # challenges / root_cause / recommendation / solution / next_actions 六处
        # 重复同一方案（真实 T3 对照：next_actions +362、solution +230、challenges
        # +166 字符，占全部增量 73.4%）。字段语义与 schema 不变，只约束表达。
        rows += ["## 本轮修订要求", "",
                 "- 父记录是待核对的判断，不是待重写的正文：内部逐项核对，对外只报"
                 "**决策增量**。",
                 "- `assessment` 写当前结论与状态变化；`challenges` 只列被新证据推翻、"
                 "实质修订或置信度显著变化的判断（每条带依据），仍成立的旧判断合并成"
                 "一句，不重复论证。",
                 "- `root_cause` 只写仍开放问题的机制与决定性证据；已解决且无变化时写"
                 "一句「沿用父记录」。",
                 "- `solution` 只给现在需要执行的完整单元，已完成的不重写；"
                 "`next_actions` 只写尚未执行的动作与必要的反馈触发条件，不重复已完成"
                 "的验证；父记录中尚未执行的动作（含仍开放的验收与边界验证）仍要列入。",
                 "- `risks` / `evidence_gaps` 只保留影响当前决策或验收的不确定性；已关闭"
                 "或与父记录相同的项不再列出；`discoveries` 只写本轮真正新增的发现。",
                 "- 调查请求处置：用「父记录 request_key + 该记录内局部编号」识别调查项，"
                 "优先级不参与身份；在 `next_actions` 说明 ADOPTED / MODIFIED / REJECTED、"
                 "实际证据与是否解决（ADOPTED 不等于已解决）；未解决或部分解决的继续保留，"
                 "已解决的不再重提。",
                 "- 证据适用性：每项新证据写明对应的文件版本 / 测试环境 / 运行条件；"
                 "失效证据标注失效原因。曾经存在不等于现在仍然有效，不得默认沿用。",
                 "- 父摘要可能截断普通行动：它是有限预算下的展示，不是完整待办清单；需要时"
                 "按 request_key 读取完整父记录，不把摘要里没出现当作已完成。",
                 "- 只对仍开放、影响当前决策的判断写 falsifier；新证据与旧判断冲突时以"
                 "新证据为准并说明依据。",
                 "- 反馈不足时写进 `evidence_gaps`，不要补全故事；篇幅与增量规模匹配，"
                 "不要为「逐项确认」扩写。",
                 "- 执行反馈闭环：逐项核对 ZCode 实际执行了什么、哪些建议被调整或拒绝"
                 "及理由、实际结果、原预期是否成立、新增证据、原问题是否真正解决、"
                 "剩余验收缺口与本轮需要的新判断。明确区分 ADOPTED / MODIFIED / "
                 "REJECTED；ADOPTED 不等于已解决，命令成功不等于目标达成，测试通过"
                 "不等于产品目标达成，GPT 建议不等于现场事实。",
                 "- 目标连续性：开始判断前先以本轮材料和父记录锚点核对原始目标、强制"
                 "验收条件、最新决定与授权边界；局部问题解决后回到原始目标检查剩余"
                 "验收缺口，不把已完成项重新列为待办；原始目标/约束在材料与父记录中"
                 "都缺失时写入 evidence_gaps，不得自行假设。父记录锚点只是历史声明，"
                 "最新明确决定、撤销、限制或重定向优先；冲突无法消解时停止依赖争议"
                 "授权并写入 evidence_gaps/next_actions 要求最小核实，同时在回复中保留"
                 "仍影响当前决策的待核实增量及其来源。在回复中保留仍影响当前决策的"
                 "未完成项、已失败路线与已排除假设（可在 challenges/risks/"
                 "evidence_gaps/solution/next_actions 中简要注明来源与依据），供下一轮"
                 "继承；不要把已解决项重新列为待办。",
                 "- 无效路线识别与路线连续性：父记录中已失败或已排除的路线，没有新证据不得重复推荐；"
                 "新证据推翻旧判断或设计假设时明确标注「已推翻/需改路线」，停止沿用旧"
                 "方案。若同类表面缺陷反复出现、修复引出邻接缺陷、多轮无实质进展、"
                 "复杂度持续上升、局部验证通过但目标未达、或系统性边界缺陷暴露，"
                 "先判断共同根因并考虑改设计/换路线/收窄边界/拆分/停止，不继续无依据"
                 "的局部补丁；不以固定失败次数为门槛，也不为绕开困难降低原验收条件。",
                 "- 证据与分工：ZCode/DeepSeek 负责现场读取、执行、构建、测试、日志、"
                 "截图、反例与材料真实性；你独立判断方法覆盖、证据充分性、隐含假设、"
                 "遗漏与选择性证据、共同根因/重大风险、修复方向、工程结果与产品目标"
                 "的差距。决定性结论必须基于材料中的原始证据；需要新证据时给出最小、"
                 "可改变结论的调查请求（`调查[P0|P1|P2]｜问题｜所需证据｜会改变的"
                 "决策｜完成信号`），不要要求无关全文或重复输出。",
                 "- 用户介入门槛：仅真正需要用户新增授权、改变产品方向/业务规则、重大"
                 "取舍、仅用户可提供的资源/凭据或真人动作时写入 `user_decision`；普通"
                 "失败、缺陷、待补证据或可由 ZCode 自主决定的技术事项不要求用户介入。"
                 "当无需再咨询即可执行时，给出简洁明确的下一步与停止条件，不制造重复"
                 "咨询。", ""]
    return "\n".join(rows)


def feedback_digest(prior: dict | None = None, feedback: str = "",
                    prior_review: dict | None = None) -> str:
    """反馈材料的稳定摘要（请求身份与 journal 对账用同一口径）。"""
    block = feedback_block(prior, feedback, prior_review)
    return hashlib.sha256(block.encode("utf-8")).hexdigest() if block else ""


CONSULT_FEEDBACK_BINDING_SCHEMA = "copilot-consult-feedback-binding/v1"
GOAL_HISTORY_LIMIT = 5
GOAL_INCREMENT_HISTORY_LIMIT = 5
GOAL_CONTEXT_SOURCES = ("current_context", "inherited_from_prior",
                        "explicit_replace")
GOAL_HISTORY_SOURCES = (*GOAL_CONTEXT_SOURCES, "prior")
GOAL_SOURCE_REF_KEYS = ("prior_request_key", "prior_reply_sha256",
                        "prior_goal_context_sha256")
GOAL_INCREMENT_HISTORY_KEYS = ("text", "sha256", "source_request_key",
                               "source_reply_sha256")


def _sha256_text(value: object) -> str:
    text = str(value or "").strip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""


def _sha256_json(value: object) -> str:
    """规范化 JSON 摘要：用于可从落盘组件确定性重算的绑定关系。"""
    return hashlib.sha256(
        _canonical_text(value).encode("utf-8")).hexdigest()


def _goal_history_copy(entries: object) -> list[dict]:
    """规范化有界目标替代历史；文本与摘要必须来自同一份保留内容。"""
    rows: list[dict] = []
    for item in entries if isinstance(entries, list) else []:
        if not isinstance(item, dict):
            continue
        row: dict = {}
        for key in ("source", "superseded_by"):
            value = item.get(key)
            if value not in (None, ""):
                row[key] = str(value).strip()
        raw_text = item.get("text")
        if raw_text not in (None, ""):
            text = _context_text(raw_text, 1200)
            if text:
                row["text"] = text
                row["sha256"] = _sha256_text(text)
        if row.get("text"):
            rows.append(row)
    return rows[-GOAL_HISTORY_LIMIT:]


def _goal_source_ref_copy(value: object) -> dict:
    """规范化目标来源引用；只保留三个可追溯字段，空值表示无来源引用。"""
    if not isinstance(value, dict):
        return {}
    row: dict = {}
    for key in GOAL_SOURCE_REF_KEYS:
        text = str(value.get(key) or "").strip()
        if text:
            row[key] = text
    return row


def _goal_increment_history_copy(entries: object) -> list[dict]:
    """规范化未显式替代锚点的待核实增量历史（带每轮来源）。"""
    rows: list[dict] = []
    for item in entries if isinstance(entries, list) else []:
        if not isinstance(item, dict):
            continue
        text = _context_text(item.get("text"), 1200)
        if not text:
            continue
        source_key = str(item.get("source_request_key") or "").strip()
        source_reply = str(item.get("source_reply_sha256") or "").strip()
        row = {"text": text, "sha256": _sha256_text(text)}
        if source_key:
            row["source_request_key"] = source_key
        if source_reply:
            row["source_reply_sha256"] = source_reply
        rows.append(row)
    # 相同来源+文本只保留最近一次出现；保持时间顺序并保留最近若干轮。
    deduped: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        key = (row.get("source_request_key", ""),
               row.get("source_reply_sha256", ""), row.get("sha256", ""))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    return deduped[-GOAL_INCREMENT_HISTORY_LIMIT:]


def resolve_goal_context(context: str = "", prior_consult: dict | None = None,
                         goal_replace: str = "") -> dict:
    """分离稳定目标/约束锚点、继承来源与当前增量背景。

    首轮从有来源的 --context 建立锚点；有父记录时默认继承已核验锚点，把非空
    --context 当作本轮增量而非覆盖；只有显式 --goal-replace 才替代有效锚点，
    并把旧锚点保留为有来源的历史记录。未显式替代的非空增量持续携带到下一轮
    （带来源），提示其为待核实增量而非自动有效的新授权。无自由文本关键词
    推断，不新建任务库。
    """
    context_text = str(context or "").strip()
    replace_text = str(goal_replace or "").strip()
    prior = prior_consult if isinstance(prior_consult, dict) else None
    if replace_text:
        history: list[dict] = []
        if prior is not None:
            old_history = _goal_history_copy(prior.get("goal_context_history"))
            history.extend(old_history)
            old_anchor = str(prior.get("goal_context") or "").strip()
            if old_anchor and old_anchor != replace_text:
                history.append({
                    "source": str(prior.get("goal_context_source") or "prior"),
                    "text": old_anchor,
                    "sha256": _sha256_text(old_anchor),
                    "superseded_by": "explicit_replace",
                })
        # 保持时间顺序：最近被替代的旧锚点在最后；同一内容只保留最近一次。
        deduped_map: dict[tuple[str, str], dict] = {}
        for row in history:
            key = (str(row.get("source") or ""), str(row.get("sha256") or ""))
            deduped_map.pop(key, None)
            deduped_map[key] = row
        history = list(deduped_map.values())[-GOAL_HISTORY_LIMIT:]
        increment = (context_text
                     if context_text and context_text != replace_text else "")
        return {
            "goal_context": replace_text,
            "goal_context_source": "explicit_replace",
            "goal_replace_text": replace_text,
            "goal_increment": increment,
            "goal_increment_history": [],
            "goal_increment_pending": bool(increment),
            "goal_context_history": history,
            "goal_context_source_ref": {},
        }
    if prior is not None:
        inherited = str(prior.get("goal_context") or "").strip()
        if inherited:
            increment = (context_text
                         if context_text and context_text != inherited else "")
            increment_history = _goal_increment_history_copy(
                prior.get("goal_increment_history"))
            prior_increment = _context_text(prior.get("goal_increment"), 1200)
            if prior_increment:
                increment_history.append({
                    "text": prior_increment,
                    "sha256": _sha256_text(prior_increment),
                    "source_request_key": str(
                        prior.get("request_key") or ""),
                    "source_reply_sha256": str(
                        prior.get("reply_sha256") or ""),
                })
                increment_history = _goal_increment_history_copy(
                    increment_history)
            return {
                "goal_context": inherited,
                "goal_context_source": "inherited_from_prior",
                "goal_increment": increment,
                "goal_increment_history": increment_history,
                "goal_increment_pending": bool(
                    increment or increment_history),
                "goal_context_history": _goal_history_copy(
                    prior.get("goal_context_history")),
                "goal_context_source_ref": {
                    "prior_request_key": str(prior.get("request_key") or ""),
                    "prior_reply_sha256": str(
                        prior.get("reply_sha256") or ""),
                    "prior_goal_context_sha256": _sha256_text(inherited),
                },
            }
    if context_text:
        return {
            "goal_context": context_text,
            "goal_context_source": "current_context",
            "goal_increment": "",
            "goal_increment_history": [],
            "goal_increment_pending": False,
            "goal_context_history": [],
            "goal_context_source_ref": {},
        }
    return {}


def build_feedback_binding(prior_consult: dict | None, feedback: str,
                           prior_review: dict | None, context: str,
                           goal_context: dict) -> dict:
    """构建可重算的反馈/目标/投影组件摘要，并纳入请求指纹与记录核验。

    V12 r2：除父摘要整体哈希与投影摘要外，直接绑定本次实际使用的父 CONSULT
    request_key/reply_sha256、规范化来源引用、目标替代历史与待核实增量历史；
    生成、预登记、传输与 verify 都从同一规范表示计算，不能靠两个可变副本互证。
    """
    fb_text = str(feedback or "").strip()
    goal = goal_context if isinstance(goal_context, dict) else {}
    goal_anchor = str(goal.get("goal_context") or "").strip()
    goal_increment = str(goal.get("goal_increment") or "").strip()
    prior = prior_consult if isinstance(prior_consult, dict) else None
    ref_norm = _goal_source_ref_copy(goal.get("goal_context_source_ref"))
    history_norm = _goal_history_copy(goal.get("goal_context_history"))
    inc_history_norm = _goal_increment_history_copy(
        goal.get("goal_increment_history"))
    prior_goal_context = (_context_text(prior.get("goal_context"), 1200)
                          if prior is not None else "")
    prior_goal_increment = (_context_text(prior.get("goal_increment"), 1200)
                            if prior is not None else "")
    binding = {
        "schema": CONSULT_FEEDBACK_BINDING_SCHEMA,
        "has_execution_feedback": bool(fb_text),
        "feedback_text_sha256": _sha256_text(fb_text),
        "has_prior_consult": prior is not None,
        "prior_consult_sha256": (
            hashlib.sha256(_canonical_text(prior).encode("utf-8"))
            .hexdigest() if prior is not None else ""),
        "prior_request_key": str((prior or {}).get("request_key") or ""),
        "prior_reply_sha256": str((prior or {}).get("reply_sha256") or ""),
        "prior_goal_context_sha256": _sha256_text(prior_goal_context),
        "prior_goal_context_source": (
            str((prior or {}).get("goal_context_source") or "prior")
            if prior_goal_context else ""),
        "prior_goal_increment_sha256": _sha256_text(prior_goal_increment),
        "has_prior_review": prior_review is not None,
        "prior_review_sha256": (
            consult_prior_review_digest(prior_review)
            if prior_review is not None else ""),
        "goal_context_source": str(goal.get("goal_context_source") or ""),
        "goal_context_sha256": _sha256_text(goal_anchor),
        "goal_increment_sha256": _sha256_text(goal_increment),
        "goal_increment_pending": bool(
            goal_increment or inc_history_norm),
        "goal_context_source_ref_sha256": _sha256_json(ref_norm),
        "goal_context_history_sha256": _sha256_json(history_norm),
        "goal_increment_history_sha256": _sha256_json(inc_history_norm),
        "context_sha256": _sha256_text(context),
        "feedback_block_sha256": feedback_digest(
            prior, feedback, prior_review),
    }
    binding["sha256"] = hashlib.sha256(
        _canonical_text(binding).encode("utf-8")).hexdigest()
    return binding


def feedback_binding_digest(binding: dict) -> str:
    payload = {key: value for key, value in (binding or {}).items()
               if key != "sha256"}
    return hashlib.sha256(
        _canonical_text(payload).encode("utf-8")).hexdigest()


def _context_text(value: object, limit: int = 600) -> str:
    """把上下文里的字符串/数组压成有界文本；不改变原文证据。"""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        text = "；".join(str(item).strip() for item in value
                         if str(item).strip())
    else:
        text = str(value).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _compact_finding(item: dict) -> dict:
    row = {
        "id": str(item.get("id") or "").upper(),
        "kind": str(item.get("kind") or "defect").lower(),
        "severity": str(item.get("severity") or "").lower(),
    }
    for key in ("scope", "file", "line", "summary", "evidence", "impact",
                "suggestion"):
        value = item.get(key)
        if value not in (None, ""):
            row[key] = _context_text(value, 500 if key == "evidence" else 300)
    conditions = item.get("release_conditions")
    if conditions:
        row["release_conditions"] = [
            _context_text(value, 240) for value in conditions
            if _context_text(value, 240)]
    return row


def trusted_review_fields(record: dict) -> dict:
    """仅从已通过核验的原始回复重放 REVIEW 规范结果。

    投影、反馈与来源引用统一读取这份规范结果，而不是再次读取记录里可能被
    改写或未参与对账的别名/副本。调用方须先确认 record_problem(record) 为空。
    """
    if not isinstance(record, dict):
        raise CognitionUsageError(
            "cognition_prior_review_invalid", "REVIEW 记录必须是 JSON 对象")
    text = record.get("reply_text")
    if not isinstance(text, str) or not text.strip():
        raise CognitionUsageError(
            "cognition_prior_review_invalid", "REVIEW 记录缺少可重放的原始回复")
    requested_rows = [item for item in record.get("criteria_requested") or []
                      if isinstance(item, dict)] or None
    try:
        reparsed = parse_review_output(text, expected_criteria=requested_rows)
    except CognitionError as exc:
        raise CognitionUsageError(
            "cognition_prior_review_invalid",
            "REVIEW 原始回复无法重放："
            + str(getattr(exc, "code", "") or exc)) from None
    v2 = "must_fix" in reparsed
    clone = lambda value: json.loads(json.dumps(value, ensure_ascii=False))
    return {
        "verdict": reparsed["verdict"],
        "verdict_original": reparsed["verdict_original"],
        "summary": reparsed["summary"],
        "scope": list(reparsed["scope"]),
        "findings": clone(reparsed["findings"]),
        "history": clone(reparsed.get("history") or []),
        "must_fix": clone(reparsed.get("must_fix")
                          if v2 else reparsed["next_actions"]),
        "not_verified": clone(reparsed.get("not_verified")
                              if v2 else reparsed["unverified"]),
        "residual_risks": clone(reparsed["residual_risks"]),
        "recommendations": clone(
            (reparsed.get("recommendations") or []) if v2 else []),
        "root_cause_analysis": clone(
            reparsed.get("root_cause_analysis") or []),
        "next_step": clone(reparsed.get("next_step") or {}),
        "materials_reviewed": clone(reparsed.get("materials_reviewed") or []),
    }


def extract_prior_review(record: dict) -> dict:
    """把上一轮有效 REVIEW 记录压成最小上下文；无效记录拒绝作为上下文。"""
    if not isinstance(record, dict):
        raise CognitionUsageError("cognition_prior_review_invalid",
                                  "上一轮 REVIEW 记录必须是 JSON 对象")
    if str(record.get("mode") or "").strip().upper() != "REVIEW":
        raise CognitionUsageError("cognition_prior_review_invalid",
                                  "指定记录不是 FINAL REVIEW")
    problems = record_problem(record)
    if problems:
        raise CognitionUsageError(
            "cognition_prior_review_invalid",
            "上一轮 REVIEW 记录未通过核验：" + ", ".join(problems))
    trusted = trusted_review_fields(record)
    verdict = trusted["verdict"]
    if not verdict:
        raise CognitionUsageError("cognition_prior_review_invalid",
                                  "上一轮 REVIEW 记录缺少合法裁定")
    findings = [_compact_finding(item) for item in trusted["findings"]
                if isinstance(item, dict)]
    history = [{"id": str(item.get("id") or "").upper(),
                "status": str(item.get("status") or "").lower(),
                "basis": _context_text(item.get("basis"), 300)}
               for item in trusted["history"] if isinstance(item, dict)]
    root_causes = []
    for item in trusted["root_cause_analysis"]:
        if not isinstance(item, dict):
            continue
        root_causes.append({
            key: _context_text(item.get(key), 400)
            for key in ("cause", "related_findings", "evidence",
                        "applicability_limits", "systemic_limitations",
                        "local_fix_tradeoff", "recommended_action",
                        "rationale", "verification")
            if item.get(key) not in (None, "")
        })
    next_step = trusted["next_step"]
    if isinstance(next_step, dict):
        next_step = {key: _context_text(value, 300)
                     for key, value in next_step.items()
                     if value not in (None, "")}
    else:
        next_step = {}
    return {
        "request_key": str(record.get("request_key") or ""),
        "reply_sha256": str(record.get("reply_sha256") or ""),
        "candidate_sha256": str(record.get("candidate_sha256") or ""),
        "materials_sha256": str(record.get("materials_sha256") or ""),
        "verdict": verdict,
        "verdict_original": str(trusted["verdict_original"] or verdict),
        "copilot_version": str(record.get("copilot_version") or ""),
        "actual_model": str(record.get("actual_model") or ""),
        "fallback_used": bool(record.get("fallback_used")),
        "ruling_valid": bool(record.get("ruling_valid")),
        "summary": _context_text(trusted["summary"], 500),
        "scope": [_context_text(item, 300) for item in trusted["scope"]
                  if _context_text(item, 300)],
        "findings": findings,
        "must_fix": [_context_text(item, 300)
                     for item in trusted["must_fix"]][:20],
        "not_verified": [_context_text(item, 300)
                         for item in trusted["not_verified"]][:12],
        "residual_risks": [_context_text(item, 300)
                           for item in trusted["residual_risks"]][:12],
        "recommendations": [_context_text(item, 300)
                            for item in trusted["recommendations"]][:20],
        "history": history,
        "root_cause_analysis": root_causes,
        "next_step": next_step,
        "review_context": (record.get("review_context")
                           if isinstance(record.get("review_context"), dict)
                           else {}),
    }

def normalize_review_dispositions(value: object,
                                  prior: dict) -> list[dict]:
    """校验调用方提供的上一轮 Finding 处置；不接受无依据的 resolved。"""
    if value is None:
        return []
    if isinstance(value, dict):
        value = value.get("findings")
    if not isinstance(value, list):
        raise CognitionUsageError(
            "cognition_finding_disposition_invalid",
            "--finding-disposition 必须是数组或含 findings 数组的对象")
    known = {str(item.get("id") or "").upper()
             for item in prior.get("findings") or [] if isinstance(item, dict)}
    known |= {str(item.get("id") or "").upper()
              for item in prior.get("history") or [] if isinstance(item, dict)}
    rows: list[dict] = []
    seen: set[str] = set()

    def _raw_text(value: object) -> str:
        if isinstance(value, (list, tuple)):
            return "；".join(str(v).strip() for v in value
                             if str(v).strip())
        return str(value if value is not None else "").strip()

    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"处置第 {index} 项不是对象")
        fid = _text(item.get("id")).upper()
        if not fid:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"处置第 {index} 项缺少 Finding id")
        if fid in seen:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"处置中 Finding {fid} 重复")
        if fid not in known:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"处置引用了上一轮不存在的 Finding {fid}")
        seen.add(fid)
        truncated_fields: list[str] = []
        original_lengths: dict[str, int] = {}

        def _clip(key: str, raw: object, limit: int) -> str:
            raw_text = _raw_text(raw)
            clipped = _context_text(raw, limit)
            if len(raw_text) > limit:
                if key not in truncated_fields:
                    truncated_fields.append(key)
                original_lengths[key] = len(raw_text)
            return clipped

        status = _text(item.get("status")).lower()
        if status not in HISTORY_STATUSES:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} 处置状态未知：{status or '(missing)'}")
        evidence = _clip("evidence", item.get("evidence"), 600)
        if not evidence:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} 处置缺少证据（evidence）")
        new_evidence = _clip("new_evidence", item.get("new_evidence"), 600)
        if status in ("open", "reopened") and not new_evidence:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"未解决 Finding {fid} 缺少新增证据（new_evidence）")
        row = {"id": fid, "status": status, "evidence": evidence}
        if new_evidence:
            row["new_evidence"] = new_evidence
        decision = _text(item.get("decision")).upper()
        if "decision" in item and decision not in ("ADOPTED", "MODIFIED",
                                                   "REJECTED"):
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} decision 必须是 ADOPTED/MODIFIED/REJECTED")
        if decision:
            row["decision"] = decision
        reason = _clip("reason", item.get("reason"), 400)
        if reason:
            row["reason"] = reason
        if decision == "REJECTED" and not reason:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} 拒绝建议必须保留理由")
        change = _clip("change_evidence", item.get("change_evidence"), 500)
        if change:
            row["change_evidence"] = change
        verify_status = _text(item.get("verification_status")).lower()
        if verify_status and verify_status not in (
                "passed", "failed", "not_verified", "not_run"):
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} verification_status 未知：{verify_status}")
        verify_evidence = _clip("verification_evidence", item.get("verification_evidence"), 500)
        if verify_status:
            row["verification_status"] = verify_status
        if verify_evidence:
            row["verification_evidence"] = verify_evidence
        if verify_status == "passed" and not verify_evidence:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} 声明验证通过必须提供 verification_evidence")
        problem_resolved = _text(item.get("problem_resolved")).lower()
        if problem_resolved and problem_resolved not in (
                "resolved", "partially_resolved", "not_resolved", "not_verified"):
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} problem_resolved 未知：{problem_resolved}")
        if problem_resolved:
            row["problem_resolved"] = problem_resolved
        if problem_resolved == "resolved" and (
                verify_status != "passed" or not verify_evidence):
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} problem_resolved=resolved 需要实际验证通过")
        for key in ("decision_change", "changes_judgment"):
            text = _clip(key, item.get(key), 300)
            if text:
                row[key] = text
        if truncated_fields:
            row["truncated_fields"] = truncated_fields
            row["original_lengths"] = original_lengths
        rows.append(row)
    return rows


def review_context_digest(context: dict) -> str:
    payload = {key: value for key, value in (context or {}).items()
               if key != "sha256"}
    return hashlib.sha256(
        _canonical_text(payload).encode("utf-8")).hexdigest()


def build_review_context(prior_record: dict, dispositions: object = None,
                         *, current_candidate_sha: str = "") -> dict:
    """构建可注入 REVIEW 的最小增量上下文；返回带 sha256 的对象。

    只保存上一轮判断的压缩摘要、调用方处置、候选关系与轮次链；不做独立验证，
    不替换当前材料。缺处置只标注不阻断。
    """
    prior = extract_prior_review(prior_record)
    prior_context = prior.get("review_context") or {}
    prior_round = prior_context.get("round")
    round_no = (prior_round + 1
                if isinstance(prior_round, int) and prior_round >= 1 else 2)
    chain = list(prior_context.get("history_chain") or [])
    chain = [item for item in chain if isinstance(item, dict)]
    chain.append({
        "round": round_no - 1,
        "request_key": prior["request_key"],
        "verdict": prior["verdict"],
        "candidate_sha256": prior["candidate_sha256"],
        "materials_sha256": prior["materials_sha256"],
        "finding_ids": [item["id"] for item in prior["findings"]],
    })
    chain = chain[-4:]
    rows = normalize_review_dispositions(dispositions, prior)
    by_id = {item["id"]: item for item in rows}
    unresolved: list[str] = []
    for item in prior["findings"]:
        if (item.get("kind") in FINDING_KINDS_BLOCKING
                and item.get("severity") in ("blocking", "major")):
            unresolved.append(item["id"])
    for item in prior["history"]:
        if item.get("status") in ("open", "reopened", "unverifiable"):
            if item["id"] not in unresolved:
                unresolved.append(item["id"])
    missing = [fid for fid in unresolved if fid not in by_id]
    current = str(current_candidate_sha or "").strip()
    if not current or not prior["candidate_sha256"]:
        relation = "unknown"
    elif current == prior["candidate_sha256"]:
        relation = "same_candidate"
    else:
        relation = "new_candidate"
    payload = {
        "schema": REVIEW_CONTEXT_SCHEMA,
        "round": round_no,
        "prior": prior,
        "current_candidate_sha256": current,
        "candidate_relation": relation,
        "dispositions": rows,
        "unresolved_prior_findings": unresolved,
        "missing_dispositions": missing,
        "history_chain": chain,
    }
    payload["sha256"] = review_context_digest(payload)
    return payload


def validate_review_context(context: dict, candidate_sha: str) -> str:
    """校验工具构建的增量上下文身份；返回其 SHA-256。"""
    if not isinstance(context, dict) or \
            context.get("schema") != REVIEW_CONTEXT_SCHEMA:
        raise CognitionUsageError(
            "cognition_review_context_invalid",
            "review_context 必须是工具生成的 copilot-review-context/v1 对象")
    stored = str(context.get("sha256") or "")
    computed = review_context_digest(context)
    if not stored or stored != computed:
        raise CognitionUsageError(
            "cognition_review_context_invalid",
            "review_context 摘要缺失或不匹配（被修改或结构不完整）")
    expected = str(candidate_sha or "").strip()
    current = str(context.get("current_candidate_sha256") or "").strip()
    if current != expected:
        raise CognitionUsageError(
            "cognition_review_context_candidate_mismatch",
            f"review_context 的当前候选 {current!r} 与请求候选 {expected!r} 不一致")
    return stored


def _render_cycle_guidance(round_no: int) -> list[str]:
    rows = [
        "- 默认路径：一次完整独立 REVIEW + 可选一次定向复审；其后由 ZCode 自判/自验，"
        "PARTIAL 不自动意味着继续 REVIEW。",
    ]
    if round_no >= 3:
        rows.append(
            "- 已是第 %d 轮：先评估共同根因、范围扩张、关键上下文缺失、材料有效性、"
            "修复方案与自验收准备；第三轮起不默认再推荐同一复审，只有重大新风险、"
            "候选实质变化或用户明确要求时才建议继续，并说明价值与停止条件。" % round_no)
    elif round_no == 2:
        rows.append(
            "- 这是定向复审：优先核销上一轮未解决 finding、检查实际修复差异与新增必要证据，"
            "并检查修复是否引入回归；已解决且未受影响的项直接继承，不无证据重开。")
    return rows


def render_review_context(context: dict) -> str:
    """把增量上下文渲染成确定性 Markdown（有总量上限，避免重新灌入全文）。"""
    if not isinstance(context, dict) or \
            context.get("schema") != REVIEW_CONTEXT_SCHEMA:
        return ""
    prior = context.get("prior") or {}
    lines = [
        "## 上一轮评审上下文（工具生成）",
        "",
        f"- 当前轮次：{context.get('round')}",
        "- 适用性声明：上一轮判断不是本轮新证据；旧候选的结论不能直接当作当前候选的"
        "事实；本轮以当前材料为准，不假设未提供的 diff。",
        f"- 上一轮来源：request_key={prior.get('request_key')}；"
        f"reply_sha256={prior.get('reply_sha256')}；"
        f"version={prior.get('copilot_version') or '(未知)'}；"
        f"model={prior.get('actual_model') or '(未知)'}；"
        f"fallback_used={prior.get('fallback_used')}；verdict={prior.get('verdict')}。",
        f"- 候选关系：{context.get('candidate_relation')}；上一轮候选="
        f"{prior.get('candidate_sha256') or '(缺失)'}；当前候选="
        f"{context.get('current_candidate_sha256') or '(未提供)'}。",
    ]
    lines += _render_cycle_guidance(int(context.get("round") or 1))
    earlier = [item for item in context.get("history_chain") or []
               if isinstance(item, dict)][:-1]
    if earlier:
        lines += ["", "### 更早轮次摘要（只用于识别重复根因与演进）"]
        for item in earlier:
            lines.append(
                f"- 第 {item.get('round')} 轮：verdict={item.get('verdict')}；"
                f"request_key={item.get('request_key')}；"
                f"findings={', '.join(item.get('finding_ids') or []) or '无'}；"
                f"candidate={item.get('candidate_sha256')}")
    lines += ["", "### 上一轮发现与退出建议"]
    if prior.get("summary"):
        lines.append(f"- 摘要：{prior.get('summary')}")
    findings = prior.get("findings") or []
    if not findings:
        lines.append("- findings：无")
    for item in findings:
        loc = ""
        if item.get("file"):
            loc = f" @ {item.get('file')}" + (
                f":{item.get('line')}" if item.get("line") else "")
        lines.append(
            f"- {item.get('id')} [{item.get('severity')}/{item.get('kind')}"
            + (f"/{item.get('scope')}" if item.get("scope") else "")
            + f"]{loc}: {item.get('summary')}")
        if item.get("evidence"):
            lines.append(f"  - 依据：{item.get('evidence')}")
        if item.get("impact"):
            lines.append(f"  - 影响：{item.get('impact')}")
        if item.get("suggestion"):
            lines.append(f"  - 建议：{item.get('suggestion')}")
        if item.get("release_conditions"):
            lines.append("  - 解除条件：" + "；".join(
                item.get("release_conditions") or []))
    if prior.get("must_fix"):
        lines.append("- must_fix：" + "；".join(prior.get("must_fix") or []))
    for item in prior.get("root_cause_analysis") or []:
        lines.append(
            "- 上轮根因聚合："
            + "；".join(f"{key}={value}" for key, value in item.items()))
    if prior.get("next_step"):
        lines.append(
            "- 上轮 next_step："
            + "；".join(f"{key}={value}"
                       for key, value in prior.get("next_step").items()))
    if prior.get("residual_risks"):
        lines.append("- 上轮剩余风险：" + "；".join(
            prior.get("residual_risks") or []))
    if prior.get("not_verified"):
        lines.append("- 上轮未验证：" + "；".join(
            prior.get("not_verified") or []))
    dispositions = context.get("dispositions") or []
    lines += ["", "### 调用方处置（REPORTED，不是你的独立验证）"]
    if not dispositions:
        lines.append("- 未提供处置记录。")
    for item in dispositions:
        lines.append(
            f"- {item.get('id')}: status={item.get('status')}；"
            f"evidence={item.get('evidence')}"
            + (f"；new_evidence={item['new_evidence']}"
               if item.get("new_evidence") else "")
            + (f"；decision={item['decision']}"
               if item.get("decision") else "")
            + (f"；reason={item['reason']}" if item.get("reason") else "")
            + (f"；change_evidence={item['change_evidence']}"
               if item.get("change_evidence") else "")
            + (f"；verification_status={item['verification_status']}"
               if item.get("verification_status") else "")
            + (f"；verification_evidence={item['verification_evidence']}"
               if item.get("verification_evidence") else "")
            + (f"；problem_resolved={item['problem_resolved']}"
               if item.get("problem_resolved") else ""))
    if context.get("unresolved_prior_findings"):
        lines.append("- 上轮未解决项（需逐条核销）："
                     + ", ".join(context["unresolved_prior_findings"]))
    if context.get("missing_dispositions"):
        lines.append("- 缺少处置的未解决项："
                     + ", ".join(context["missing_dispositions"])
                     + "（不得仅因缺处置就无证据重开；按当前材料判断）")
    lines += [
        "- 新 finding 请在 summary/evidence 中说明它与上一轮项、修复差异、新证据、"
        "原遗漏或共同根因的关系；不得无新证据重开已 resolved 项。",
        "",
    ]
    return "\n".join(lines)


CONSULT_PRIOR_REVIEW_SCHEMA = "copilot-consult-prior-review/v2"
LEGACY_CONSULT_PRIOR_REVIEW_SCHEMAS = (
    "copilot-consult-prior-review/v1",
)
CONSULT_PRIOR_REVIEW_PROJECTION_SCHEMA = (
    "copilot-consult-prior-review-projection/v1")


def consult_prior_review_digest(context: dict) -> str:
    """关联 REVIEW 参考上下文的稳定摘要（不含 sha256 字段本身）。"""
    payload = {key: value for key, value in (context or {}).items()
               if key != "sha256"}
    return hashlib.sha256(
        _canonical_text(payload).encode("utf-8")).hexdigest()


def _review_projection_select(items: object, *, limit: int,
                              priority, render_item,
                              id_fn=None, critical_fn=None):
    """有界选择：先保留关键/未决项，再按稳定原序截断，返回条目与计量。"""
    rows = list(items) if isinstance(items, list) else []
    indexed = list(enumerate(rows))
    ordered = sorted(indexed, key=lambda pair: (priority(pair[1], pair[0]),
                                                pair[0]))
    chosen = ordered[:limit]
    chosen.sort(key=lambda pair: pair[0])
    rendered = []
    truncated_count = 0
    truncated_ids: list[str] = []
    for index, item in chosen:
        value, was_truncated = render_item(item)
        rendered.append(value)
        if was_truncated:
            truncated_count += 1
            if id_fn is not None:
                label = id_fn(item, index)
                if label:
                    truncated_ids.append(label)
    kept_indices = {index for index, _ in chosen}
    omitted = [(index, item) for index, item in indexed
               if index not in kept_indices]
    critical_omitted: list[str] = []
    if critical_fn is not None:
        for index, item in omitted:
            if critical_fn(item, index):
                label = id_fn(item, index) if id_fn is not None else str(index)
                critical_omitted.append(str(label))
    stat = {
        "original_count": len(rows),
        "kept_count": len(rendered),
        "omitted_count": len(omitted),
        "truncated_item_count": truncated_count,
        "complete": not omitted and truncated_count == 0,
    }
    if critical_omitted:
        stat["critical_omitted_ids"] = critical_omitted
        stat["critical_omitted_count"] = len(critical_omitted)
    if truncated_ids:
        stat["truncated_item_ids"] = truncated_ids
    if omit_sample := [str(id_fn(item, index)) if id_fn is not None else str(index)
                        for index, item in omitted[:20]]:
        stat["omitted_sample_ids"] = omit_sample
    return rendered, stat


def build_consult_prior_review(prior_record: dict,
                               *, current_candidate_sha: str = "") -> dict:
    """把一条有效 REVIEW 记录压成 CONSULT 可复用的参考材料。

    复用是单向的：REVIEW -> CONSULT 的参考输入。投影只从经过原文重放和版本
    归一化的规范结果生成，不再读取可能未参与对账的原始别名；有界选择优先保留
    阻断/重大未决项及其证据与关联，并记录/渲染字段级省略与截断披露。它是旧
    判断、不是新证据，也不是父 CONSULT，不替代本轮独立判断。
    """
    prior = extract_prior_review(prior_record)
    if (not prior.get("ruling_valid") or not prior.get("request_key")
            or not prior.get("reply_sha256")):
        raise CognitionUsageError(
            "cognition_consult_prior_review_invalid",
            "参考 REVIEW 记录缺少有效裁定/身份或回复摘要，不能作为 CONSULT "
            "参考材料，未发送请求。")
    trusted = trusted_review_fields(prior_record)
    source_key = prior["request_key"]
    source_reply = prior["reply_sha256"]

    prior_candidate = str(prior.get("candidate_sha256") or "").strip()
    current = str(current_candidate_sha or "").strip()
    relation = _candidate_relation(current, prior_candidate)

    # 规范 findings 与关键未决标识（供各字段优先保留和关联披露）。
    full_findings = trusted["findings"]
    full_history = trusted["history"]
    unresolved_ids: list[str] = []
    for item in full_findings:
        if (item.get("kind") in FINDING_KINDS_BLOCKING
                and item.get("severity") in ("blocking", "major")):
            fid = str(item.get("id") or "").upper()
            if fid and fid not in unresolved_ids:
                unresolved_ids.append(fid)
    for item in full_history:
        if str(item.get("status") or "").lower() in (
                "open", "reopened", "unverifiable"):
            fid = str(item.get("id") or "").upper()
            if fid and fid not in unresolved_ids:
                unresolved_ids.append(fid)
    critical_finding_ids = {
        str(item.get("id") or "").upper() for item in full_findings
        if item.get("kind") in FINDING_KINDS_BLOCKING
        and item.get("severity") in ("blocking", "major")}

    def _finding_truncated(item: dict) -> bool:
        if not isinstance(item, dict):
            return False
        limits = {"summary": 300, "file": 300, "impact": 300,
                  "suggestion": 300, "evidence": 500}
        for key, cap in limits.items():
            if len(str(item.get(key) or "").strip()) > cap:
                return True
        for cond in item.get("release_conditions") or []:
            if len(str(cond or "").strip()) > 240:
                return True
        return False

    def _severity_rank(item: object) -> int:
        sev = str((item or {}).get("severity") or "").lower() if isinstance(
            item, dict) else ""
        order = ("blocking", "major", "minor", "info")
        return order.index(sev) if sev in order else len(order)

    def _finding_priority(item, index):
        if not isinstance(item, dict):
            return (2, 9, index)
        critical = (item.get("kind") in FINDING_KINDS_BLOCKING
                    and item.get("severity") in ("blocking", "major"))
        return (0 if critical else 1, _severity_rank(item), index)

    def _finding_id(item, index):
        return str((item or {}).get("id") or "").upper() if isinstance(
            item, dict) else ""

    def _finding_render(item):
        if not isinstance(item, dict):
            return "", False
        return _compact_finding(item), _finding_truncated(item)

    findings, findings_stat = _review_projection_select(
        full_findings, limit=30, priority=_finding_priority,
        render_item=_finding_render, id_fn=_finding_id,
        critical_fn=lambda item, index: isinstance(item, dict) and (
            (item.get("kind") in FINDING_KINDS_BLOCKING
             and item.get("severity") in ("blocking", "major"))
            or str(item.get("id") or "").upper() in unresolved_ids))

    def _history_priority(item, index):
        status = str((item or {}).get("status") or "").lower() if isinstance(
            item, dict) else ""
        return (0 if status in ("open", "reopened", "unverifiable")
                else 1, index)

    def _history_render(item):
        if not isinstance(item, dict):
            return "", False
        raw_basis = str(item.get("basis") or "").strip()
        return ({"id": str(item.get("id") or "").upper(),
                 "status": str(item.get("status") or "").lower(),
                 "basis": _context_text(item.get("basis"), 300)},
                len(raw_basis) > 300)

    def _history_id(item, index):
        return str((item or {}).get("id") or "").upper()

    history, history_stat = _review_projection_select(
        full_history, limit=30, priority=_history_priority,
        render_item=_history_render, id_fn=_history_id,
        critical_fn=lambda item, index: isinstance(item, dict) and (
            str(item.get("status") or "").lower() in (
                "open", "reopened", "unverifiable")))

    def _root_priority(item, index):
        if not isinstance(item, dict):
            return (1, index)
        related = {str(ref).upper()
                   for ref in (item.get("related_findings") or [])}
        return (0 if related & critical_finding_ids else 1, index)

    def _root_render(item):
        if not isinstance(item, dict):
            return {}, False
        clipped = {}
        truncated = False
        for key in ("cause", "related_findings", "evidence",
                    "applicability_limits", "systemic_limitations",
                    "local_fix_tradeoff", "recommended_action",
                    "rationale", "verification"):
            value = item.get(key)
            if value in (None, ""):
                continue
            limit = 1200 if key in ("cause", "evidence") else 900
            text = _context_text(value, limit)
            clipped[key] = text
            if len(str(value).strip() if not isinstance(value, (list, tuple))
                   else "；".join(str(x).strip() for x in value)) > limit:
                truncated = True
        return clipped, truncated

    def _root_id(item, index):
        return f"rca:{index + 1}"

    root_causes, root_stat = _review_projection_select(
        trusted["root_cause_analysis"], limit=10,
        priority=_root_priority, render_item=_root_render,
        id_fn=_root_id,
        critical_fn=lambda item, index: (
            isinstance(item, dict) and bool(
                {str(ref).upper()
                 for ref in (item.get("related_findings") or [])}
                & critical_finding_ids)))

    # F5：summary 与 next_step 从已核验的原文归一化结果直接进入同一套
    # "展示值 + 截断计量"流水线，不再先在上游裁掉再声称完整。
    summary_raw = trusted.get("summary")
    summary_state: dict = {}

    def _summary_render(item):
        raw_text = str(item or "").strip()
        clipped = _context_text(item, 500)
        summary_state["original_length"] = len(raw_text)
        summary_state["kept_length"] = len(clipped)
        return clipped, len(raw_text) > 500

    summary_rows, summary_stat = _review_projection_select(
        [summary_raw] if str(summary_raw or "").strip() else [],
        limit=1, priority=lambda item, index: (0, index),
        render_item=_summary_render,
        id_fn=lambda item, index: "summary")
    if summary_state:
        summary_stat["original_length"] = summary_state.get("original_length", 0)
        summary_stat["kept_length"] = summary_state.get("kept_length", 0)

    next_step_raw = trusted.get("next_step")
    next_step_state: dict = {}

    def _next_step_render(item):
        if not isinstance(item, dict):
            return {}, False
        clipped: dict = {}
        truncated_fields: list[str] = []
        original_lengths: dict[str, int] = {}
        for key, value in item.items():
            if value in (None, ""):
                continue
            raw_text = (str(value).strip() if not isinstance(
                value, (list, tuple)) else _feedback_value(value))
            if not raw_text:
                continue
            limit = 300
            clipped_key = str(key)
            clipped[clipped_key] = _context_text(value, limit)
            if len(raw_text) > limit:
                truncated_fields.append(clipped_key)
                original_lengths[clipped_key] = len(raw_text)
        if truncated_fields:
            next_step_state["truncated_fields"] = truncated_fields
            next_step_state["original_lengths"] = original_lengths
        return clipped, bool(truncated_fields)

    next_step_rows, next_step_stat = _review_projection_select(
        [next_step_raw] if isinstance(next_step_raw, dict) and next_step_raw
        else [], limit=1, priority=lambda item, index: (0, index),
        render_item=_next_step_render,
        id_fn=lambda item, index: "next_step")
    if next_step_state.get("truncated_fields"):
        next_step_stat["truncated_fields"] = list(
            next_step_state["truncated_fields"])
    if next_step_state.get("original_lengths"):
        next_step_stat["original_lengths"] = dict(
            next_step_state["original_lengths"])

    prior_ctx = prior.get("review_context") or {}
    dispositions_raw: list[dict] = []
    for item in prior_ctx.get("dispositions") or []:
        if not isinstance(item, dict):
            continue
        raw_row: dict = {}
        for key, value in item.items():
            if value in (None, ""):
                continue
            raw_row[key] = value if isinstance(value, str) else value
        if raw_row:
            dispositions_raw.append(raw_row)

    def _disp_priority(item, index):
        fid = str((item or {}).get("id") or "").upper()
        status = str((item or {}).get("status") or "").lower()
        return (0 if fid in unresolved_ids or status in (
            "open", "reopened", "unverifiable") else 1, index)

    disp_truncated_fields: dict[str, list[str]] = {}
    disp_original_lengths: dict[str, dict[str, int]] = {}

    def _disp_render(item):
        if not isinstance(item, dict):
            return {}, False
        clipped: dict = {}
        upstream_truncated = item.get("truncated_fields")
        truncated_fields = ([str(key) for key in upstream_truncated
                             if str(key)] if isinstance(
                                 upstream_truncated, list) else [])
        upstream_lengths = item.get("original_lengths")
        original_lengths = ({
            str(key): int(value) for key, value in upstream_lengths.items()
            if str(key) and isinstance(value, int) and value >= 0}
            if isinstance(upstream_lengths, dict) else {})
        for key, value in item.items():
            if key in ("truncated_fields", "original_lengths"):
                continue
            if value in (None, ""):
                continue
            if isinstance(value, str):
                raw_text = value.strip()
                clipped_value = _context_text(value, 400)
                clipped[key] = clipped_value
            elif isinstance(value, (list, tuple)):
                raw_text = _feedback_value(value)
                clipped_value = _context_text(raw_text, 400)
                clipped[key] = clipped_value
            else:
                raw_text = str(value)
                clipped_value = value
                clipped[key] = value
            if len(raw_text) > 400:
                if key not in truncated_fields:
                    truncated_fields.append(str(key))
                # 首次裁剪的原长度优先保留，不被后续二次裁剪覆盖。
                if str(key) not in original_lengths:
                    original_lengths[str(key)] = len(raw_text)
        if truncated_fields:
            label = (str(item.get("id") or "").upper() or "disposition")
            disp_truncated_fields[label] = truncated_fields
            if original_lengths:
                disp_original_lengths[label] = original_lengths
        return clipped, bool(truncated_fields)

    def _disp_id(item, index):
        return str((item or {}).get("id") or "").upper()

    dispositions, disp_stat = _review_projection_select(
        dispositions_raw, limit=20, priority=_disp_priority,
        render_item=_disp_render, id_fn=_disp_id,
        critical_fn=lambda item, index: (
            str((item or {}).get("id") or "").upper() in unresolved_ids or
            str((item or {}).get("status") or "").lower() in (
                "open", "reopened", "unverifiable")))
    if disp_truncated_fields:
        disp_stat["truncated_fields_by_id"] = {
            key: value for key, value in disp_truncated_fields.items()}
    if disp_original_lengths:
        disp_stat["original_lengths_by_id"] = {
            key: value for key, value in disp_original_lengths.items()}

    def _text_list_select(values, limit, id_prefix):
        def _render(value):
            raw = str(value).strip()
            return _context_text(value, 300), len(raw) > 300
        def _id(value, index):
            return f"{id_prefix}:{index + 1}"
        return _review_projection_select(
            values, limit=limit, priority=lambda item, index: (0, index),
            render_item=_render, id_fn=_id)

    scope_rows, scope_stat = _review_projection_select(
        trusted["scope"], limit=12, priority=lambda item, index: (0, index),
        render_item=lambda item: (_context_text(item, 300),
                                  len(str(item).strip()) > 300),
        id_fn=lambda item, index: f"scope:{index + 1}")
    must_fix, must_fix_stat = _text_list_select(
        trusted["must_fix"], 20, "must_fix")
    recommendations, rec_stat = _text_list_select(
        trusted["recommendations"], 12, "recommendations")
    not_verified, nv_stat = _text_list_select(
        trusted["not_verified"], 12, "not_verified")
    residual_risks, rr_stat = _text_list_select(
        trusted["residual_risks"], 12, "residual_risks")

    chain_raw: list[dict] = []
    for item in prior_ctx.get("history_chain") or []:
        if not isinstance(item, dict):
            continue
        row = {}
        for key in ("round", "request_key", "verdict", "candidate_sha256",
                    "materials_sha256", "finding_ids"):
            if item.get(key) not in (None, ""):
                row[key] = item.get(key)
        if row:
            chain_raw.append(row)

    def _chain_render(item):
        if not isinstance(item, dict):
            return {}, False
        row = {}
        truncated = False
        for key in ("round", "request_key", "verdict", "candidate_sha256",
                    "materials_sha256", "finding_ids"):
            value = item.get(key)
            if value in (None, ""):
                continue
            if isinstance(value, list):
                row[key] = [_context_text(v, 200) for v in value[:50]]
                if len(value) > 50 or any(len(str(v)) > 200 for v in value):
                    truncated = True
            elif isinstance(value, str):
                row[key] = _context_text(value, 300)
                if len(value) > 300:
                    truncated = True
            else:
                row[key] = value
        return row, truncated

    # 轮次链保留最近的若干轮（时间顺序不可丢）；披露省略的较旧轮次。
    chain_kept = chain_raw[-4:]
    chain = []
    chain_truncated = 0
    for item in chain_kept:
        row, was_truncated = _chain_render(item)
        chain.append(row)
        if was_truncated:
            chain_truncated += 1
    chain_stat = {
        "original_count": len(chain_raw),
        "kept_count": len(chain),
        "omitted_count": len(chain_raw) - len(chain),
        "truncated_item_count": chain_truncated,
        "complete": len(chain_raw) == len(chain) and chain_truncated == 0,
    }
    if chain_raw[:-4]:
        chain_stat["omitted_sample_ids"] = [
            f"round:{item.get('round', '?')}" for item in chain_raw[:-4][:20]]

    projection_fields = {
        "summary": summary_stat,
        "next_step": next_step_stat,
        "review_scope": scope_stat,
        "findings": findings_stat,
        "history": history_stat,
        "root_cause_analysis": root_stat,
        "must_fix": must_fix_stat,
        "recommendations": rec_stat,
        "not_verified": nv_stat,
        "residual_risks": rr_stat,
        "dispositions": disp_stat,
        "history_chain": chain_stat,
    }
    # “未记录处置”只表示来源记录里确实没有该未决项的处置；被投影上限省略的
    # 已有处置属于截断披露，不能混同为未处置。
    disposed_ids = {str(item.get("id") or "").upper()
                    for item in dispositions_raw if isinstance(item, dict)}
    missing_dispositions = [fid for fid in unresolved_ids
                            if fid not in disposed_ids]
    for stat in projection_fields.values():
        stat["source_locator"] = (
            f"request_key={source_key}; reply_sha256={source_reply}")
    projection = {
        "schema": CONSULT_PRIOR_REVIEW_PROJECTION_SCHEMA,
        "source_request_key": source_key,
        "source_reply_sha256": source_reply,
        "fields": projection_fields,
        "complete": all(stat.get("complete") for stat in
                        projection_fields.values()),
        "has_omissions": any(stat.get("omitted_count", 0)
                             for stat in projection_fields.values()),
        "has_truncations": any(stat.get("truncated_item_count", 0)
                               for stat in projection_fields.values()),
        "unresolved_finding_ids": unresolved_ids,
        "missing_dispositions": missing_dispositions,
        "note": ("有界投影：先保留阻断/重大未决项及其关联，再按稳定原序截断；"
                 "未显示项详见字段计数与来源定位，不代表不存在或已解决。"),
    }
    payload = {
        "schema": CONSULT_PRIOR_REVIEW_SCHEMA,
        "source": {
            "request_key": source_key,
            "reply_sha256": source_reply,
            "copilot_version": prior["copilot_version"],
            "actual_model": prior["actual_model"],
            "fallback_used": prior["fallback_used"],
            "verdict": prior["verdict"],
            "candidate_sha256": prior["candidate_sha256"],
            "materials_sha256": prior["materials_sha256"],
        },
        "current_candidate_sha256": current,
        "candidate_relation": relation,
        "summary": summary_rows[0] if summary_rows else "",
        "review_scope": scope_rows,
        "findings": findings,
        "history": history,
        "root_cause_analysis": root_causes,
        "next_step": next_step_rows[0] if next_step_rows else {},
        "must_fix": must_fix,
        "recommendations": recommendations,
        "not_verified": not_verified,
        "residual_risks": residual_risks,
        "dispositions": dispositions,
        "history_chain": chain,
        "projection": projection,
    }
    payload["sha256"] = consult_prior_review_digest(payload)
    return payload


def _candidate_relation(current: str, prior: str) -> str:
    if not current or not prior:
        return "unknown"
    if current == prior:
        return "same_candidate"
    return "new_candidate"


def validate_consult_prior_review(context: dict,
                                  current_candidate_sha: str = "",
                                  *, require_current: bool = True) -> str:
    """校验工具构建的 CONSULT 关联 REVIEW 上下文；返回其 SHA-256。"""
    if not isinstance(context, dict):
        raise CognitionUsageError(
            "cognition_consult_prior_review_invalid",
            "consult_prior_review 必须是工具生成的参考对象")
    schema = context.get("schema")
    if schema in LEGACY_CONSULT_PRIOR_REVIEW_SCHEMAS:
        if require_current:
            raise CognitionUsageError(
                "cognition_consult_prior_review_invalid",
                "新请求必须使用当前契约的 copilot-consult-prior-review/v2 投影")
    elif schema != CONSULT_PRIOR_REVIEW_SCHEMA:
        raise CognitionUsageError(
            "cognition_consult_prior_review_invalid",
            "consult_prior_review 必须是工具生成的 "
            "copilot-consult-prior-review/v2 对象")
    required_keys = (
        "source", "current_candidate_sha256", "candidate_relation",
        "summary", "review_scope", "findings", "history",
        "root_cause_analysis", "next_step", "must_fix", "recommendations",
        "not_verified", "residual_risks", "dispositions", "history_chain",
        "sha256")
    for key in required_keys:
        if key not in context:
            raise CognitionUsageError(
                "cognition_consult_prior_review_invalid",
                f"consult_prior_review 缺少必要字段：{key}")
    if schema == CONSULT_PRIOR_REVIEW_SCHEMA:
        projection = context.get("projection")
        if not isinstance(projection, dict) or projection.get("schema") != \
                CONSULT_PRIOR_REVIEW_PROJECTION_SCHEMA:
            raise CognitionUsageError(
                "cognition_consult_prior_review_invalid",
                "consult_prior_review 缺少当前契约的投影完整性元数据")
        fields = projection.get("fields")
        if not isinstance(fields, dict) or any(
                name not in fields for name in (
                    "summary", "next_step", "review_scope", "findings",
                    "history", "root_cause_analysis", "must_fix",
                    "recommendations", "not_verified", "residual_risks",
                    "dispositions", "history_chain")):
            raise CognitionUsageError(
                "cognition_consult_prior_review_invalid",
                "consult_prior_review 的字段级投影计量不完整")
    source = context.get("source")
    if not isinstance(source, dict) or not str(
            source.get("request_key") or "") or not str(
            source.get("reply_sha256") or ""):
        raise CognitionUsageError(
            "cognition_consult_prior_review_invalid",
            "consult_prior_review 缺少可追溯的来源 request_key/reply_sha256")
    if schema == CONSULT_PRIOR_REVIEW_SCHEMA:
        projection = context.get("projection")
        if (str(projection.get("source_request_key") or "")
                != str(source.get("request_key") or "")
                or str(projection.get("source_reply_sha256") or "")
                != str(source.get("reply_sha256") or "")):
            raise CognitionUsageError(
                "cognition_consult_prior_review_invalid",
                "consult_prior_review 的投影来源定位与 source 不一致")
    stored = str(context.get("sha256") or "")
    computed = consult_prior_review_digest(context)
    if not stored or stored != computed:
        raise CognitionUsageError(
            "cognition_consult_prior_review_invalid",
            "consult_prior_review 摘要缺失或不匹配（被修改或结构不完整）")
    expected_relation = _candidate_relation(
        str(context.get("current_candidate_sha256") or "").strip(),
        str(source.get("candidate_sha256") or "").strip())
    if str(context.get("candidate_relation") or "") != expected_relation:
        raise CognitionUsageError(
            "cognition_consult_prior_review_invalid",
            "consult_prior_review 的 candidate_relation 与来源/当前候选不一致")
    expected = str(current_candidate_sha or "").strip()
    current = str(context.get("current_candidate_sha256") or "").strip()
    if current != expected:
        raise CognitionUsageError(
            "cognition_consult_prior_review_candidate_mismatch",
            f"consult_prior_review 的当前候选 {current!r} 与请求候选 "
            f"{expected!r} 不一致")
    return stored


def render_consult_prior_review(context: dict) -> str:
    """把关联 REVIEW 的参考材料渲染成确定性 Markdown（有界，旧判断声明）。"""
    if not isinstance(context, dict) or context.get("schema") not in (
            CONSULT_PRIOR_REVIEW_SCHEMA, *LEGACY_CONSULT_PRIOR_REVIEW_SCHEMAS):
        return ""
    source = context.get("source") or {}
    lines = [
        "## 关联的上一轮 REVIEW 判断（工具生成的参考材料；旧判断不是本轮新证据）",
        "",
        f"- 来源：request_key={source.get('request_key')}；"
        f"reply_sha256={source.get('reply_sha256')}；"
        f"version={source.get('copilot_version') or '(未知)'}；"
        f"model={source.get('actual_model') or '(未知)'}；"
        f"fallback_used={source.get('fallback_used')}；"
        f"verdict={source.get('verdict')}。",
        f"- 来源候选/材料：candidate={source.get('candidate_sha256') or '(缺失)'}；"
        f"materials={source.get('materials_sha256') or '(缺失)'}。",
        f"- 候选关系：{context.get('candidate_relation')}；当前候选="
        f"{context.get('current_candidate_sha256') or '(未提供)'}。",
        "- 边界声明：这是 REVIEW 的旧判断，只供定位根因、未解决项、既有处置与"
        "下一步；它不是父 CONSULT，不是本轮新证据，不替代本轮独立判断，也不豁免"
        "首次真实工程 PARTIAL 的强制 CONSULT。当前材料与它冲突时以当前材料为准。",
    ]
    if context.get("summary"):
        lines.append(f"- REVIEW 摘要：{context.get('summary')}")
    if context.get("review_scope"):
        lines.append("- 评审范围：" + "；".join(context.get("review_scope") or []))
    findings = context.get("findings") or []
    if findings:
        lines += ["", "### REVIEW findings（含类型/严重度/范围）"]
        for item in findings:
            if not isinstance(item, dict):
                continue
            loc = ""
            if item.get("file"):
                loc = f" @ {item.get('file')}" + (
                    f":{item.get('line')}" if item.get("line") else "")
            lines.append(
                f"- {item.get('id')} [{item.get('severity')}/{item.get('kind')}"
                + (f"/{item.get('scope')}" if item.get("scope") else "")
                + f"]{loc}: {item.get('summary')}")
            if item.get("evidence"):
                lines.append(f"  - 依据：{item.get('evidence')}")
            if item.get("impact"):
                lines.append(f"  - 影响：{item.get('impact')}")
            if item.get("suggestion"):
                lines.append(f"  - 建议：{item.get('suggestion')}")
            if item.get("release_conditions"):
                lines.append("  - 解除条件：" + "；".join(
                    item.get("release_conditions") or []))
    history = context.get("history") or []
    if history:
        lines += ["", "### REVIEW 历史 finding 核销"]
        for item in history:
            if isinstance(item, dict):
                lines.append(
                    f"- {item.get('id')}: {item.get('status')}"
                    + (f"；依据：{item.get('basis')}"
                       if item.get("basis") else ""))
    root_causes = context.get("root_cause_analysis") or []
    if root_causes:
        lines += ["", "### REVIEW 根因聚合（root_cause_analysis）"]
        for item in root_causes:
            if not isinstance(item, dict):
                continue
            lines.append(
                "；".join(f"{key}={value}" for key, value in item.items()))
    next_step = context.get("next_step")
    if isinstance(next_step, dict) and next_step:
        lines += ["", "### REVIEW 退出建议（next_step）"]
        lines.append("；".join(
            f"{key}={value}" for key, value in next_step.items()))
    for label, key in (("must_fix", "must_fix"),
                       ("不阻塞建议", "recommendations"),
                       ("未验证", "not_verified"),
                       ("剩余风险", "residual_risks")):
        values = context.get(key) or []
        if values:
            lines.append(f"- {label}：" + "；".join(values))
    dispositions = context.get("dispositions") or []
    if dispositions:
        lines += ["", "### 已记录的 Finding 处置（REPORTED，不是你的验证）"]
        for item in dispositions:
            if isinstance(item, dict):
                lines.append(
                    f"- {item.get('id')}: "
                    + "；".join(f"{key}={value}"
                               for key, value in item.items()
                               if key != "id"))
    projection = context.get("projection")
    if isinstance(projection, dict):
        missing = projection.get("missing_dispositions") or []
        if missing:
            lines.append(
                "- 未记录处置的未决项：" + ", ".join(str(x) for x in missing)
                + "（不得推断为已解决；按当前材料与来源记录核实）")
        fields = projection.get("fields") if isinstance(
            projection.get("fields"), dict) else {}
        disclosures = []
        for name, stat in fields.items():
            if not isinstance(stat, dict) or not isinstance(stat, dict):
                continue
            if stat.get("complete"):
                continue
            part = (f"- {name}：原始 {stat.get('original_count', 0)} 项，"
                    f"保留 {stat.get('kept_count', 0)} 项，"
                    f"省略 {stat.get('omitted_count', 0)} 项")
            if stat.get("truncated_item_count"):
                part += f"，单项截断 {stat.get('truncated_item_count')} 项"
            if isinstance(stat.get("original_length"), int) and isinstance(
                    stat.get("kept_length"), int):
                part += (f"，截断前长度 {stat.get('original_length')}，"
                         f"保留长度 {stat.get('kept_length')}")
            if stat.get("critical_omitted_ids"):
                part += ("；关键未决项被省略："
                         + ", ".join(str(x) for x in
                                     stat.get("critical_omitted_ids")))
            if stat.get("omitted_sample_ids"):
                part += ("；省略样例："
                         + ", ".join(str(x) for x in
                                     stat.get("omitted_sample_ids")[:10]))
            if stat.get("truncated_item_ids"):
                part += ("；截断项："
                         + ", ".join(str(x) for x in
                                     stat.get("truncated_item_ids")))
            if stat.get("truncated_fields"):
                part += ("；受影响字段："
                         + ", ".join(str(x) for x in
                                     stat.get("truncated_fields")))
            if isinstance(stat.get("truncated_fields_by_id"), dict) and \
                    stat.get("truncated_fields_by_id"):
                part += ("；受影响项字段："
                         + "；".join(
                             f"{item_id}=" + ",".join(str(field) for field in fields)
                             for item_id, fields in
                             stat["truncated_fields_by_id"].items()))
            if isinstance(stat.get("original_lengths_by_id"), dict) and \
                    stat.get("original_lengths_by_id"):
                part += ("；截断前长度："
                         + "；".join(
                             f"{item_id}=" + ",".join(
                                 f"{field}:{length}" for field, length
                                 in lengths.items())
                             for item_id, lengths in
                             stat["original_lengths_by_id"].items()))
            if not stat.get("truncated_fields_by_id") and isinstance(
                    stat.get("original_lengths"), dict) and \
                    stat.get("original_lengths"):
                part += ("；截断前长度："
                         + ",".join(
                             f"{field}:{length}" for field, length in
                             stat["original_lengths"].items()))
            if stat.get("source_locator"):
                part += f"；来源定位：{stat.get('source_locator')}"
            part += "；最小补取：按来源定位核对完整原文后再判断"
            disclosures.append(part)
        if disclosures:
            lines += ["", "### 投影完整性披露（有界投影）", *disclosures,
                      "", "- 未显示的条目不得视为不存在或已解决；完整来源按 "
                      "request_key/reply_sha256 在本地追溯或作为最小补证依据。"]
    chain = context.get("history_chain") or []
    if chain:
        lines += ["", "### REVIEW 轮次链（只用于识别重复根因与演进）"]
        for item in chain:
            if isinstance(item, dict):
                lines.append(
                    f"- 第 {item.get('round')} 轮：verdict={item.get('verdict')}；"
                    f"request_key={item.get('request_key')}；"
                    f"findings={', '.join(item.get('finding_ids') or []) or '无'}；"
                    f"candidate={item.get('candidate_sha256')}")
    lines.append("")
    return "\n".join(lines)

def build_prompt(materials: str, *, mode: str = "CONSULT",
                 question: str = "", candidate: dict | None = None,
                 criteria: list[dict] | None = None,
                 context: str = "", problem_type: str = "",
                 needs_comparison: bool | None = None,
                 feedback: str = "",
                 review_context: dict | None = None,
                 goal_context: str = "",
                 goal_context_source: str = "",
                 goal_context_history: list | None = None,
                 goal_increment: str = "",
                 goal_increment_history: list | None = None,
                 goal_increment_pending: bool = False) -> str:
    """拼装一次完整上下文：背景 + 候选 + 上一轮评审上下文 + 材料 + 反馈 + 问题。"""
    resolved = normalize_mode(mode)
    lines = [f"# Copilot {resolved} 材料", ""]
    if str(context or "").strip():
        lines += ["## 任务背景（调用方声明）", "", str(context).strip(), ""]
    if goal_context and goal_context_source in (
            "explicit_replace", "inherited_from_prior"):
        if goal_context_source == "explicit_replace":
            lines += [
                "## 本轮显式替代后的目标/约束锚点"
                "（来源：调用方显式替代 --goal-replace）", "",
                str(goal_context).strip(), ""]
        else:
            # F2：父锚点只是历史声明，不能自动等同于当前有效授权；本轮/后续
            # 增量中的最新决定、撤销、限制或重定向优先，冲突时停止依赖争议
            # 授权并要求最小核实；未显式替代的增量持续带入下一轮。
            lines += [
                "## 父记录声明的目标/约束锚点"
                "（历史声明，不是自动有效的当前授权；"
                "来源：从父 CONSULT 记录继承）", "",
                str(goal_context).strip(), ""]
            latest_context = str(context or "").strip()
            context_differs = bool(
                latest_context and latest_context != str(goal_context).strip())
            pending_history = [
                row for row in (goal_increment_history or [])
                if isinstance(row, dict) and row.get("text")
            ] if isinstance(goal_increment_history, list) else []
            pending_note = bool(
                str(goal_increment or "").strip() or pending_history
                or goal_increment_pending)
            if context_differs or pending_note:
                lines += [
                    "以上锚点来自历史记录，不是自动仍然有效的当前授权；普通、"
                    "无冲突的局部增量不自动替代原始目标、剩余验收条件、已失败路线"
                    "或已排除假设。若本轮任务背景、问题或以下待核实增量包含最新"
                    "决定、撤销、限制或重定向，以最新明确决定为准；存在或可能"
                    "存在冲突而无法从材料消解时，停止依赖有争议的历史授权，并在"
                    "evidence_gaps/next_actions 写明需核实的最小事实或要求调用方"
                    "用 --goal-replace 显式替代锚点。", ""]
            else:
                lines += [
                    "该锚点是历史声明，不是自动仍然有效的当前授权；如当前材料"
                    "或问题表明最新决定、撤销、限制或冲突，以最新明确决定为准，"
                    "冲突未消解时停止依赖争议授权并在 evidence_gaps/next_actions"
                    "写明需核实的最小事实。", ""]
            if str(goal_increment or "").strip():
                lines += [
                    "- 本轮非空增量（未显式替代锚点；如含撤销/限制/重定向，"
                    "须按最新决定处理并核实）："
                    + str(goal_increment).strip(), ""]
            for row in pending_history:
                source_key = str(row.get("source_request_key") or "")
                source_reply = str(row.get("source_reply_sha256") or "")
                source_note = (f"来源 request_key={source_key}"
                               + (f"；reply_sha256={source_reply}"
                                  if source_reply else "")) if source_key else "来源未知"
                lines += [
                    f"- 更早未显式替代的待核实增量（{source_note}）："
                    f"{row.get('text')}", ""]
        for old in (goal_context_history or []) if isinstance(
                goal_context_history, list) else []:
            if isinstance(old, dict) and old.get("text"):
                lines += [f"- 已被替代的旧锚点（来源历史，不再生效）："
                          f"{old.get('text')}", ""]
    lines += candidate_lines(candidate)
    if resolved == "REVIEW":
        lines += criteria_lines(criteria)
        rendered_context = render_review_context(review_context) \
            if review_context else ""
        if rendered_context:
            lines += [rendered_context, ""]
        lines += [
            "## 主代理提交的最终候选材料",
            "",
            "以下内容由 ZCode 整理，属于执行报告与证据摘要，不是你的独立验证。",
            "",
            str(materials).strip(),
            "",
            "## 裁定要求",
            "",
            "逐项对照强制完成条件给出 met/not_met/unverified；`criteria` 必须与上方条件"
            "清单逐一对应（不增、不减、不重复），每项都要写依据。标注 owner=tool 的条件"
            "由工具核销，按材料给出的工具事实采信；owner=executor 的条件以调用方状态为准；"
            "其余条件由你判断。判断候选身份与证据是否一致；非阻塞建议不得单独阻止 pass。",
            "",
            "**先核销历史，再找新问题**：材料若给出上一轮 findings，用 `history` 逐条给出"
            " resolved / open / unverifiable / reopened；reopened 必须写明本轮新证据，"
            "没有新证据不得重开。旧问题已解决且没有新缺陷时，允许零新发现直接 pass。",
            "",
            "**finding 必须分类**：只有 `kind=defect` 或 `kind=evidence_gap` 的"
            " blocking/major 发现会影响裁定；`process` / `improvement` / `limitation`"
            " 不阻止 pass。评审自身身份、fallback、reply_sha256 与候选回显由工具核销，"
            "不要写成要求下一轮证明的 finding。",
            "",
            "**一次评审给全**：请在本次回复里一次性给出裁定、全部发现与全部下一步，"
            "覆盖目标关键不变量、代表性失败路径、相互作用与最小必要验证，不要把握有的"
            "问题留到下一轮“逐步发现”；不要求无界追边角。只有材料本身缺少可供独立核验的"
            "原始件时，才把它写进 `not_verified` 或 `evidence_gap` 并明确指出缺什么，"
            "不得据此推断“已验证”，也不得据此虚构 blocking 之外的新证据。",
            "",
            "**范围、根因与退出**：区分必修缺陷、证据缺口、邻接风险、范围外问题与可选建议；"
            "范围外/可选不自动成为 MUST_FIX，但当前改动回归、原目标直接依赖破坏和有证据的"
            "重大安全/隐私/数据风险仍须阻断。同一机制重复或局部修复引出邻接边界时，用"
            "`root_cause_analysis` 聚合共同根因并评估改方案/收窄边界/拆分。用 `next_step`"
            "给出退出建议；PARTIAL 不自动意味着再 REVIEW；默认一次完整 REVIEW + 可选一次"
            "定向复审后由 ZCode 自验，第三轮起不默认推荐同一复审（重大新风险/候选实质变化/"
            "用户明确要求除外）。这是认知指引，不是硬门禁。",
            "",
            REVIEW_OUTPUT_CONTRACT,
            "",
        ]
        return "\n".join(lines)
    resolved_type = resolve_consult_problem_type(problem_type, question, context)
    compare = (_current_needs_comparison(resolved_type)
               if needs_comparison is None else bool(needs_comparison))
    if resolved_type == GENERAL_CONSULT_TYPE:
        type_note = ("通用咨询：按问题的实际情况组织回答——简单问题直接给结论与"
                     "下一步，复杂问题按需补充根因、证据与风险。")
    else:
        type_note = f"按「{CONSULT_PROBLEM_LABELS[resolved_type]}」的必要字段作答。"
    lines += [
        "## 本次需要判断的事项",
        "",
        str(question or "").strip()
        or "(未指定：请围绕材料给出本次最需要判断的事项)",
        "",
        f"问题类型：{CONSULT_PROBLEM_LABELS[resolved_type]}（{resolved_type}）。"
        + type_note + "只有确实需要比较时才给多条路线，不要为了格式编造备选方案。",
        "",
        "## 主代理整理的现场材料",
        "",
        str(materials).strip(),
        "",
    ]
    if str(feedback or "").strip():
        lines += [str(feedback).strip(), ""]
    lines += [
        "## 输出要求",
        "",
        "材料未覆盖的关键事实写进 `evidence_gaps`，不要假设。给出针对本次问题的判断、"
        "依据与明确的下一步；复杂问题额外给出决定性依据、优先验证项，以及什么结果会推翻"
        "本轮判断（falsifier）。有推荐方案时用 `solution` 给出可执行单元"
        "（优先级/动作/机制/边界/验收信号/失败处理）；材料未问但影响目标的问题写进"
        "`discoveries`。如果存在只有现场核实才能判断的缺口，用 `next_actions` 写"
        "`调查[P0|P1|P2]｜问题｜所需证据｜会改变的决策｜完成信号`（最多 3 项，按决策影响"
        "排序）；现有证据已足够时不要制造调查请求。你的输出是认知输入，由 ZCode 决定是否"
        "采纳以及如何实现。",
        "",
        consult_output_contract(resolved_type, needs_comparison=compare),
        "",
    ]
    return "\n".join(lines)


# ── CONSULT 输出契约：通用模式 + 按需显式类型 ───────────────────────────────
# 默认是 `general`：不按关键词猜测问题分类，也不由关键词推导“要不要比较”。模型
# 按实际问题组织回答，简单问题直接给结论与下一步，复杂问题按需补充根因/证据/风险；
# 只有确实需要比较时才要求多条路线。固定字段集只用于调用方显式指定的类型，以及
# v11.3.0 及更早记录的历史重放（strict/typed 口径逐字不变）。
GENERAL_CONSULT_TYPE = "general"
LEGACY_CONSULT_TYPE = "legacy"
CONSULT_PROBLEM_TYPES = (GENERAL_CONSULT_TYPE, "root_cause", "option_choice",
                         "architecture", "security", "simple")
# 记录版本达到该值后按“灵活契约”生成与校验；更早的记录按 v11.3.0 口径重放。
CONSULT_FLEXIBLE_SINCE = (11, 3, 1)
CONSULT_PROBLEM_LABELS = {
    GENERAL_CONSULT_TYPE: "通用咨询",
    "root_cause": "根因分析",
    "option_choice": "方案选择",
    "architecture": "架构问题",
    "security": "安全问题",
    "simple": "简单问题",
    LEGACY_CONSULT_TYPE: "通用（历史契约）",
}
# 当前契约：general 只要结论与下一步；架构不再强制备选/取舍（需要时才给多条路线）。
CONSULT_TYPE_FIELDS = {
    GENERAL_CONSULT_TYPE: ("judgment", "next_steps"),
    "root_cause": ("judgment", "essence", "root_cause", "root_cause_evidence",
                   "next_steps"),
    "option_choice": ("judgment", "essence", "alternatives", "tradeoffs",
                      "next_steps"),
    "architecture": ("judgment", "essence", "approach_problems", "risks",
                     "next_steps"),
    "security": ("judgment", "essence", "risks", "next_steps"),
    "simple": ("judgment", "next_steps"),
    LEGACY_CONSULT_TYPE: ("judgment", "essence", "root_cause",
                          "root_cause_evidence", "approach_problems",
                          "alternatives", "tradeoffs", "risks", "next_steps"),
}
# v11.3.0 类型化架构契约（历史重放）：要求比较路线时额外要求备选与取舍。
CONSULT_V113_ARCH_FIELDS = ("judgment", "essence", "approach_problems",
                            "alternatives", "tradeoffs", "risks", "next_steps")
CONSULT_LIST_MINIMUM = {"alternatives": 2, "tradeoffs": 1, "risks": 1,
                        "next_steps": 1}
# 以下比较意图判定只用于 **v11.3.0 历史记录重放**：当时的类型化契约会用关键词
# 决定架构问题是否强制备选。当前调用不再使用它（见 `_current_needs_comparison`），
# 新记录也不依赖它；保留是为了让旧记录按当时的规则逐字复验。
CONSULT_COMPARISON_FIELDS = ("alternatives", "tradeoffs")
CONSULT_COMPARISON_MARKERS = ("选哪个", "选哪一个", "挑哪个", "哪条", "哪个方案",
                              "哪个更好", "哪种更好", "优劣", "利弊",
                              "二选一", "择一", "备选", "候选方案",
                              "方案对比", "优先级排序", "各有什么",
                              "有何不同", "有何区别", "有什么不同",
                              "有什么区别")
CONSULT_COMPARISON_PATTERNS = (
    # 单个方案标签只是“提到了某个方案”，不构成比较请求；要有两个标签且被比较
    # 结构连起来才算（“方案甲与方案乙”“方案 A/B”），避免“既定的方案 A 能否上线”
    # 被误判成要求比较。
    re.compile(r"方案\s*[aab甲乙丙丁12一二三四][^，。；！？,.;!?]{0,16}?"
               r"(?:与|和|跟|、|vs\.?|对比|比较|还是|/)\s*方案?\s*"
               r"[aab甲乙丙丁12一二三四]"),
    re.compile(r"(?:与|和|跟)\s*[^，。；！？,.;!?]{1,24}?"
               r"(?:的)?\s*(?:差异|区别|不同|优劣|利弊)"),
    re.compile(
        r"(?:比较|对比|权衡|取舍)(?:一下|下|两|这|那|几|多|二者|两者|"
        r"方案|路线|实现|设计|做法|选项|选择)"),
    re.compile(r"(?:如何|怎么|怎样)(?:选择|选|取舍)"),
    re.compile(r"(?:哪个|哪种|哪条|哪套)(?:更|最|好|稳|优|合适|值得|可行)"),
    re.compile(r"(?:二者|两者)(?:比较|对比|优劣|利弊|取舍|差异)"),
)
CONSULT_COMPARISON_REQUESTS = ("请比较", "请对比", "帮我比较", "帮我对比",
                               "需要比较", "需要对比", "要求比较", "要求对比",
                               "需比较", "需对比", "要比较", "要对比",
                               "比较一下", "对比一下")
CONSULT_COMPARISON_NEGATIONS = ("不需要比较", "无需比较", "无须比较", "不用比较",
                                "不必比较", "不做比较", "不作比较", "不搞比较",
                                "不要比较", "不要对比", "别比较", "别对比",
                                "无需对比", "无须对比", "不做对比", "不作对比",
                                "不要求比较", "不涉及比较", "不涉及方案比较",
                                "不涉及比较方案", "不做方案比较", "不作方案比较",
                                "单一路线", "只给一条", "只用一条", "不用选",
                                "不需要选", "无需选择", "不必选择", "不比较",
                                "不对比")
CONSULT_COMPARISON_REQUEST_NEGATIONS = ("不", "没", "别", "勿", "禁止", "无需",
                                        "无须", "不需要", "不用", "不必", "不要",
                                        "不再", "别再")
CONSULT_COMPARISON_VERBS = ("比较", "对比", "权衡", "取舍")
# 需要“推荐路线或优先级”的类型：方案选择与架构取舍必须给出推荐顺序；
# legacy 保留 v11.2.1 的原有要求，历史记录重放口径不变。
CONSULT_NEEDS_PRIORITY = ("option_choice", "architecture", LEGACY_CONSULT_TYPE)
CONSULT_INSUFFICIENT_MARKERS = ("材料不足", "不足以判断", "无法判断", "不能判断",
                                "无法确定", "不能确定", "证据不足")
# 「无法判断」类是对判断本身的否定，是硬声明；「材料不足 / 证据不足」常被用作局部保留
# （「A 证据不足，所以选 B」），只在整句没有给出结论时才视为“判断不了”。硬声明优先，
# 避免把已给出结论的答复误杀——CONSULT 是建议，不是要凑格式。
CONSULT_INSUFFICIENCY_HARD = ("不足以判断", "无法判断", "不能判断", "无法确定", "不能确定")
CONSULT_INSUFFICIENCY_SOFT = ("材料不足", "证据不足")
CONSULT_INSUFFICIENCY_NEGATIONS = ("并非", "不是", "不存在", "不构成", "没有")
CONSULT_INSUFFICIENCY_CONCLUSION_HINTS = ("因此", "所以", "据此", "结论", "建议",
                                          "推荐", "可以采用", "可行", "应当", "需要")
CONSULT_SENTENCE_SPLIT = re.compile(r"[。；;！!？?\n]+")
CONSULT_CLAUSE_SPLIT = re.compile(r"[。；;，,！!？?\n]+")
CONSULT_FIELD_DOCS = {
    "judgment": "本次核心判断（一句话结论）",
    "essence": "问题本质、现状与关键矛盾",
    "root_cause": "根因判断（依据不足时写“材料不足以判断根因”）",
    "root_cause_evidence": "支持根因判断的具体事实/证据",
    "approach_problems": "当前做法/方案的具体问题（为什么不够）",
    "goal_understanding": "对目标与完成条件的理解",
    "strategy": "推荐方向与适用条件",
    "alternatives": "可选路线及其与推荐方案的差别（比较方案时才需要两项以上）",
    "tradeoffs": "关键取舍：选择什么、放弃什么、代价是什么",
    "risks": "主要风险、隐含依赖与可能遗漏",
    "priority": "优先级与下一步重点",
    "next_steps": "明确的下一步执行指令（可执行、可验证）",
    "investigation": "建议优先核实的调查方向",
    "assumptions": "结论依赖但尚未证实的假设",
    "challenges": "对当前方案/隐含前提的挑战",
    "decisions": "需要 ZCode 或用户决定的事项",
    "verify": "如何验证本轮结论",
    "reconsult": "出现哪些新事实时应重新咨询",
    "unverified": "无法从材料确认的项（含根因依据不足时缺什么）",
}

# ── V5.4 接口契约（v11.5.0 起）：CONSULT_RESPONSE 九项 ──────────────────────
# 字段名与 ChatGPT 自定义指令 V5.4 的 CONSULT_RESPONSE 一致，语义与 ZCode REPORT
# 一致。v1 的 judgment/strategy/alternatives/next_steps 等旧字段仍可解析，但只用于
# 重放 11.5.0 之前的记录。
CONSULT_V5_FIELDS = ("assessment", "root_cause", "challenges", "options",
                     "recommendation", "solution", "discoveries", "risks",
                     "evidence_gaps", "next_actions", "user_decision")
CONSULT_V5_TEXT_FIELDS = ("assessment", "root_cause", "recommendation")
CONSULT_V5_LIST_FIELDS = ("challenges", "options", "solution", "discoveries",
                          "risks", "evidence_gaps", "next_actions",
                          "user_decision")
CONSULT_V5_FIELD_DOCS = {
    "assessment": "独立判断（一句话结论）",
    "root_cause": "根因、依据与置信度（依据不足时写“材料不足以判断根因”并说明缺什么）",
    "challenges": "对现有假设、方案与证据的挑战",
    "options": "可行方案及收益、代价（需要比较时至少两项）",
    "recommendation": "推荐方案及理由",
    "solution": ("推荐方案的可执行单元（P0/P1/P2｜动作｜机制或目标｜边界｜验收信号｜"
                 "失败处理）；有推荐方案时应给出"),
    "discoveries": ("材料未问但影响目标的高影响问题（问题｜依据｜影响｜建议动作）；"
                    "最多 3 条，材料没有的事实不得猜测"),
    "risks": "潜在风险、隐含依赖与可能遗漏",
    "evidence_gaps": "尚未验证的事项及缺哪份原始件（NOT_VERIFIED）",
    "next_actions": "建议 ZCode 采取的可执行、可验证的下一步",
    "user_decision": "必须由用户决定的重大事项",
}
# 各类型的必填项：通用/简单只要判断与下一步；根因、方案选择、架构、安全在此之上
# 追加各自必要字段。不要求九项全部非空——没有内容就留空，不得编造。
CONSULT_V5_REQUIRED = {
    GENERAL_CONSULT_TYPE: ("assessment", "next_actions"),
    "root_cause": ("assessment", "root_cause", "next_actions"),
    "option_choice": ("assessment", "options", "recommendation", "next_actions"),
    "architecture": ("assessment", "recommendation", "risks", "next_actions"),
    "security": ("assessment", "risks", "next_actions"),
    "simple": ("assessment", "next_actions"),
}
CONSULT_V5_LIST_MINIMUM = {"options": 1, "next_actions": 1, "risks": 1}


def resolve_consult_problem_type(problem_type: str = "", question: str = "",
                                 context: str = "") -> str:
    """解析问题类型：显式值优先，未指定或 `auto` 时用通用模式，未知值发送前拒绝。

    不再按关键词猜测类型：默认 `general` 让模型按实际问题组织回答；只有调用方
    显式指定时才进入对应类型的固定字段契约。未使用的 `question`/`context` 参数
    保留以兼容既有调用点。
    """
    del question, context  # 通用模式不依据问题文本做机械分类
    value = str(problem_type or "").strip().lower()
    if not value or value == "auto":
        return GENERAL_CONSULT_TYPE
    if value not in CONSULT_PROBLEM_TYPES:
        raise CognitionUsageError(
            "cognition_problem_type_invalid",
            f"未知 CONSULT 问题类型 {problem_type!r}；只接受 auto / general 或 "
            + " / ".join(t for t in CONSULT_PROBLEM_TYPES
                         if t != GENERAL_CONSULT_TYPE) + "。未发送请求。")
    return value


def _current_needs_comparison(problem_type: str) -> bool:
    """当前契约下是否需要比较：只有显式 `option_choice` 以比较为前提。

    其余类型（含默认 general 与显式 architecture）不再由关键词推导比较意图；
    模型业务上确需比较时可以自行给出多条路线，但工具不强制、也不因“没比较”拒绝。
    """
    return problem_type == "option_choice"


def _comparison_requested_after_negation(text: str) -> bool:
    """否定片段之外是否仍留有比较动词（连续否定不叠加成请求）。

    先把每个否定片段（否定词到本句结束）抹掉，再看剩余文本里是否还有比较动词：
    “不需要比较代价，但需比较稳定性” → True；“不要比较代价，也不要比较稳定性” → False。
    """
    masked = _strip_negated_clauses(text)
    return any(verb in masked for verb in CONSULT_COMPARISON_VERBS)


def _has_unnegated_request(text: str) -> bool:
    """明确请求是否未被否定吞掉（“不要比较/不需要比较”里的“要比较”不算请求）。"""
    negated = []
    for neg in CONSULT_COMPARISON_NEGATIONS:
        start = 0
        while True:
            index = text.find(neg, start)
            if index < 0:
                break
            negated.append((index, index + len(neg)))
            start = index + 1

    def swallowed(position: int) -> bool:
        if any(start <= position < end for start, end in negated):
            return True
        prefix = text[max(0, position - 4):position]
        return any(prefix.endswith(neg)
                   for neg in CONSULT_COMPARISON_REQUEST_NEGATIONS)

    for term in CONSULT_COMPARISON_REQUESTS:
        start = 0
        while True:
            index = text.find(term, start)
            if index < 0:
                break
            if not swallowed(index):
                return True
            start = index + 1
    return False


def _strip_negated_clauses(text: str) -> str:
    """抹掉否定片段（否定词到本句结束），避免其中的裸词再触发判定。"""
    cleaned = text
    for term in CONSULT_COMPARISON_NEGATIONS:
        start = 0
        while True:
            index = cleaned.find(term, start)
            if index < 0:
                break
            stop = index + len(term)
            limit = min(len(cleaned), stop + 8)
            while stop < limit and cleaned[stop] not in "，。；！？,.;!?":
                stop += 1
            cleaned = cleaned[:index] + "\u3000" + cleaned[stop:]
            start = index + 1
    return cleaned


def consult_needs_comparison(question: str, context: str = "") -> bool:
    """问题是否要求比较多个路线（提示词与校验共用同一判定）。

    只有问题确实要求比较时才强制两个以上备选；否则架构类问题可以给出单一路线
    与理由。判定按作用域解析，避免三类误判：

    1. 当前问题里的明确请求优先（“请比较 A 和 B”），背景中的历史否定不压过它；
    2. 否定只在其所在文本内生效；若否定之后又出现比较动词（只排除一个比较维度），
       仍视为要求比较；被否定词紧邻吞掉的“要比较/需比较”不算请求（“不要比较”）；
    3. 裸词（“分别”“二者”）不单独构成要求；背景里的普通提及（“上轮比较过”）
       只有出现“请比较/需要对比”这类明确请求时才算。

    该判定只依赖问题与背景，二者都已进入请求指纹；新记录的原文摘要另行保存，
    `record_problem` 据此重算，避免只采信记录里的派生字段。
    """
    asked = re.sub(r"\s+", "", str(question or "")).casefold()
    background = re.sub(r"\s+", "", str(context or "")).casefold()
    if _has_unnegated_request(asked):
        return True
    # 否定片段内的裸词（“不要选哪个”）不构成请求；但否定之后又要求比较某个
    # 维度时仍然算（由下面的“否定后动词”判定接管）。
    masked_asked = _strip_negated_clauses(asked)
    if any(marker in masked_asked for marker in CONSULT_COMPARISON_MARKERS):
        return True
    if any(pattern.search(masked_asked) for pattern in CONSULT_COMPARISON_PATTERNS):
        return True
    if any(term in asked for term in CONSULT_COMPARISON_NEGATIONS):
        return _comparison_requested_after_negation(asked)
    # 背景只在出现明确请求时才算数；历史否定会压掉背景自己的提及，但不影响
    # 上面已经判定为“问题要求比较”的情况。
    if _has_unnegated_request(_strip_negated_clauses(background)):
        return True
    if any(term in background for term in CONSULT_COMPARISON_NEGATIONS):
        return False
    return False


def consult_required_fields(problem_type: str,
                            needs_comparison: bool = True, *,
                            legacy_style: bool = False) -> tuple[str, ...]:
    """按类型取必填字段；`legacy_style` 仅用于 v11.3.0 记录重放。

    当前契约里架构问题不再强制备选/取舍——需要比较时模型可自行给多条路线，工具
    只在给了备选时要求至少两项。历史重放按 v11.3.0 的架构字段表（要求比较时含
    备选与取舍）逐字还原。
    """
    resolved = (problem_type if problem_type in CONSULT_TYPE_FIELDS
                else LEGACY_CONSULT_TYPE)
    if legacy_style and resolved == "architecture":
        fields = CONSULT_V113_ARCH_FIELDS
        if not needs_comparison:
            return tuple(key for key in fields
                         if key not in CONSULT_COMPARISON_FIELDS)
        return fields
    return CONSULT_TYPE_FIELDS[resolved]


def _needs_comparison_for(problem_type: str, question: str = "",
                          context: str = "", needs_comparison=None) -> bool:
    """**仅用于 v11.3.0 历史重放**：显式值优先；未指定时按问题文本判定。

    当前契约改用 `_current_needs_comparison`，不要再把它用于新调用。
    """
    if needs_comparison is not None:
        return bool(needs_comparison)
    if problem_type in ("option_choice", LEGACY_CONSULT_TYPE):
        # 方案选择与历史契约本身就以比较为前提，不能靠问题措辞放宽。
        return True
    return consult_needs_comparison(question, context)


def consult_output_contract(problem_type: str = "", needs_comparison=None,
                            question: str = "", context: str = "") -> str:
    """按问题类型生成 V5.4 输出契约：列出本类型必填项，其余字段可留空。"""
    resolved = (problem_type if problem_type in CONSULT_V5_REQUIRED
                else GENERAL_CONSULT_TYPE)
    if needs_comparison is None:
        compare = resolved == "option_choice"
    else:
        compare = bool(needs_comparison)
    required = CONSULT_V5_REQUIRED[resolved]
    optional = [key for key in CONSULT_V5_FIELDS if key not in required]
    label = CONSULT_PROBLEM_LABELS[resolved]
    lines = [
        f"## 输出契约（CONSULT_RESPONSE / {label}）",
        "",
        "只输出**单个 JSON 对象**（可放在一个 ```json 围栏内），不要附加任何叙述；"
        "字段名与 CONSULT_RESPONSE 核心九项一致（`solution` / `discoveries` 是本次"
        "扩展的可选字段：有推荐方案或主动发现时必须使用，没有则省略或给空数组）。",
        "",
        "- `schema`: 固定为 `copilot-sol-consult/v2`",
        "",
        "**本类型必填字段**：",
        "",
    ]
    lines += [f"- `{key}`：{CONSULT_V5_FIELD_DOCS[key]}" for key in required]
    lines += ["", "**可选字段（可省略或给空数组；不要为凑格式编造内容）**：", ""]
    lines += [f"- `{key}`：{CONSULT_V5_FIELD_DOCS[key]}" for key in optional]
    if resolved == "option_choice" or compare:
        lines += ["", "**本类型以比较为前提**：`options` 至少两项，并给出推荐方案与理由。"]
    else:
        lines += ["", "**只有确实需要比较时才给多条路线**：单一路线可行时直接给"
                      "推荐方案，`options` 可省略；若给出备选，必须至少两项，"
                      "不要为满足格式虚构备选。"]
    lines += [
        "",
        "硬性要求：",
        "- 判断要区分事实（材料中已采集/已核对）、执行报告（REPORTED）、推断（INFERENCE）"
        "与未知（NOT_VERIFIED）；未知项写进 `evidence_gaps`。",
        "- 简单问题直接给 `assessment` 与 `next_actions` 即可；复杂问题按需补充根因、"
        "方案、风险与证据缺口，不为满足格式编造内容。有推荐方案时，用 `solution` 给出"
        "按优先级排序的可执行单元（动作/机制/边界/验收信号/失败处理）。",
        "- 材料没有问、但会影响目标或验收的高影响问题写进 `discoveries`（最多 3 条，"
        "每条带材料依据）；没有就省略，不要为显示主动性编造问题。",
        "- 回答篇幅与问题规模匹配：不要为填满九项扩写，也不要复述材料原文；"
        "结论先行，依据只写支撑判断所必需的部分。",
        "- 根因无法判断时写“材料不足以判断根因”，并在 `evidence_gaps` 说明缺什么证据；"
        "不要编造根因，也不要留空。",
        "- `next_actions` 必须可执行、可验证；需要用户授权或决策的事项写进 `user_decision`。",
        "",
        "缺少本类型必填字段的回复会被拒绝消费（原文仍会进失败记录）。",
    ]
    return "\n".join(lines)

REVIEW_OUTPUT_CONTRACT = """## 输出契约（REVIEW_RESPONSE）

只输出**单个 JSON 对象**（可放在一个 ```json 围栏内），不要附加任何叙述。字段名与
REVIEW_RESPONSE 九项一致：

- `schema`: 固定为 `copilot-sol-final-review/v2`
- `candidate_sha256`（必填）：**逐字复制**上方候选身份中的 `candidate_sha256`（即 CANDIDATE）
- `status`（必填）：`pass` / `partial` / `blocked` 之一
- `summary`：裁定理由摘要
- `review_scope`（字符串数组）：实际审查的范围（REVIEW_SCOPE）
- `history`（对象数组，可选）：上一轮 finding 的核销结果
  `{"id": "F1", "status": "resolved|open|unverifiable|reopened", "basis": "本轮依据"}`；
  `reopened` 必须在 `basis` 写明本轮新证据，没有新证据不得重开
- `criteria`（对象数组，必填）：**与上方条件清单逐项对应**，
  `{"id": "C1", "status": "met|not_met|unverified", "evidence": "依据"}`
- `findings`（对象数组）：`{"id": "F1", "kind": "defect|evidence_gap|process|improvement|limitation", "severity": "blocking|major|minor|info", "scope": "in_scope|adjacent_risk|out_of_scope", "file": "...", "line": 0, "summary": "...", "evidence": "...", "suggestion": "...", "impact": "blocking 时的影响", "release_conditions": ["解除条件"]}`；
  只有 `defect` / `evidence_gap` 的 blocking/major 会影响裁定，`process` /
  `improvement` / `limitation` 不阻止 pass；`scope` 只是归类，不降低 blocking/major
  缺陷或证据缺口的阻断效力
- `root_cause_analysis`（对象数组，可选）：同机制重复/系统性问题的共同根因聚合，
  `{"cause": "...", "related_findings": ["F1"], "evidence": "...", "applicability_limits": "...", "local_fix_tradeoff": "...", "recommended_action": "local_fix|change_design|narrow_scope|define_boundary|split_followup", "rationale": "...", "verification": "..."}`；
  引用 finding 必须存在
- `next_step`（对象，可选）：下一步建议 `{"action": "stop|self_verify|targeted_rereview|rethink_approach|split_followup|user_decision", "reason": "..."}`；
  `targeted_rereview` 时还须给 `why_self_verify_insufficient`、`rereview_focus`、
  `minimal_evidence`、`stop_condition`；PARTIAL 不自动意味着继续 REVIEW
- `must_fix`（字符串数组，MUST_FIX）：`partial` 时**必须**给出可执行修复方向；`blocked` 时必须列出需要用户决定或提供的事项
- `recommendations`（字符串数组）：不阻塞的建议（minor/info 级优化）
- `not_verified`（字符串数组，NOT_VERIFIED）：无法验证的事项
- `residual_risks`（字符串数组，RESIDUAL_RISKS）：剩余风险
- `materials_reviewed`（字符串数组）：实际阅读的材料项

硬性要求：`criteria` 不得漏项、重复或出现清单外的 id，**每项都要写依据**；
`summary` 与 `review_scope` 必须非空；`partial` 必须有 `must_fix`（包括由 pass 降级而来的
partial）；`blocked` 必须有 `kind` 为 defect/evidence_gap 的 blocking 发现，且同时写明
摘要、材料依据、`impact`（影响）与 `release_conditions`（缺任一项即拒绝消费）。
`MODEL_IDENTITY` 由调用工具按上游回显记录（requested_model / actual_model / fallback /
reply_sha256），不要自己声称模型身份；也不要要求下一轮“核销本轮评审身份”。
不把评审范围外的建议升级为 MUST_FIX；非阻塞建议写进 `recommendations`。
判定口径：所有强制完成条件 met、证据适用于该候选、无 blocking/major 的 defect 或
evidence_gap 才可 `pass`；`minor`/`info`、`process`/`improvement`/`limitation` 与
`recommendations` 不阻止 pass；存在可行修复路径时用 `partial`；只有缺少授权/决策、
必要资源不可得或真实外部限制且无安全替代时才 `blocked`。
**状态词只用 PASS / PARTIAL / BLOCKED**，`continue`、`accept` 等旧词不再被接受为独立状态。

能力边界（先说明再裁定）：你是零工具、单轮评审者，不能执行命令、读取仓库、重算
哈希或复算 HTTP 信封。材料给出的候选身份、逐文件 SHA-256、测试输出与调用记录是
你的全部依据。凡是必须由执行者现场复算才能确认的结论，写进 `not_verified` 并说明需要
哪一份原始件；不得把“材料声称”（REPORTED）写成“已独立验证”。`severity` 只接受
`blocking|major|minor|info`（`critical` 按 blocking 处理）。

一次给全：同一份材料的全部发现、全部 `must_fix` 与全部 `not_verified` 必须在
本次回复内一次性给出，不得分批保留；覆盖关键不变量、代表性失败路径与必要验证，
但不要求无界追边界。工具提供的上一轮上下文只用于核销与识别重复根因，旧判断不是
本轮新证据；已 resolved 项无本轮新证据不得重开。"""


def prompt_digest(prompt: str) -> str:
    """完整提示词的摘要（审计与去重用）。"""
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


# ── 输出解析（严格 JSON，允许单个围栏；不做叙述猜测） ──────────────────────
def _agenda_normalize_placeholder() -> None:  # pragma: no cover - 占位
    pass


CONSULT_TEXT_FIELDS = ("judgment", "essence", "root_cause", "root_cause_evidence",
                       "approach_problems", "strategy", "goal_understanding")
CONSULT_LIST_FIELDS = ("alternatives", "tradeoffs", "risks", "priority",
                       "next_steps", "investigation", "assumptions",
                       "challenges", "decisions", "verify", "reconsult",
                       "unverified")


def normalize_consult(data: dict, problem_type: str = LEGACY_CONSULT_TYPE,
                      needs_comparison: bool = True, *,
                      legacy_style: bool = False) -> dict:
    """校验并归一化 CONSULT 输出（v2 为主，v1 仅用于历史记录重放）。

    新调用（`copilot-sol-consult/v2`）按 V5.4 的 CONSULT_RESPONSE 九项校验：
    `assessment` 与 `next_actions` 必填，其余按问题类型追加必要字段，不适用的字段
    可以为空，但不得为凑格式编造内容。

    `copilot-sol-consult/v1` 是 11.5.0 之前的契约，逐字保留用于重放旧记录：
    通用咨询只要结论与下一步，根因分析要根因与依据，方案选择才要求多个备选与取舍；
    `legacy_style=True` 对应 v11.3.0 记录，按当时的字段表还原。
    """
    schema = data.get("schema")
    if schema == CONSULT_SCHEMA:
        return _normalize_consult_v2(data, problem_type)
    if schema == CONSULT_SCHEMA_V1:
        return _normalize_consult_v1(data, problem_type, needs_comparison,
                                     legacy_style=legacy_style)
    raise CognitionResponseError("cognition_schema_mismatch",
                                 f"schema={schema!r}")


def _normalize_consult_v2(data: dict, problem_type: str = "") -> dict:
    """V5.4 CONSULT_RESPONSE 九项：只强制本类型必要字段，其余可空。"""
    resolved = (problem_type if problem_type in CONSULT_V5_REQUIRED
                else GENERAL_CONSULT_TYPE)
    result: dict = {}
    for key in CONSULT_V5_TEXT_FIELDS:
        value = data.get(key)
        if value is None:
            result[key] = ""
        elif isinstance(value, str):
            result[key] = value.strip()
        else:
            raise CognitionResponseError(
                "cognition_consult_field_invalid", f"{key} 必须是字符串")
    for key in CONSULT_V5_LIST_FIELDS:
        result[key] = _string_list(data.get(key), key)
    required = CONSULT_V5_REQUIRED[resolved]
    missing: list[str] = []
    for key in required:
        if key in CONSULT_V5_LIST_FIELDS:
            minimum = 2 if key == "options" else 1
            if len(result[key]) < minimum:
                suffix = f"（至少 {minimum} 项）" if minimum > 1 else ""
                missing.append(f"{key}{suffix}")
        elif not result[key]:
            missing.append(key)
    if missing:
        raise CognitionResponseError(
            "cognition_consult_incomplete",
            f"CONSULT（{CONSULT_PROBLEM_LABELS[resolved]}）缺少必填项："
            + "、".join(missing)
            + "。只要求本类型必要字段；其余字段可留空，但不得为凑格式编造内容。")
    # 一旦给出备选就必须是真正的比较：单项备选既不是比较，也无法核对取舍。
    if result["options"] and len(result["options"]) < 2:
        raise CognitionResponseError(
            "cognition_consult_incomplete",
            "options 只有一项：要么给出至少两项可比较的路线，要么省略备选"
            "直接给单项推荐。")
    # “判断不了”应当说明缺什么，但自由文本关键词不足以可靠判定“是否已经回答主问题”：
    # 否定、引用与局部保留的作用域都不等于句界（两次真实 CONSULT 都指出硬拒会误杀）。
    # 因此这里只做**诊断提示**，不拒收；C5 的落实靠契约文本与 ZCode 消费时核对。
    insufficient = [key for key in ("assessment", "root_cause")
                    if _claims_insufficiency(result[key])]
    result["quality_hints"] = (["evidence-gaps-absent"] if insufficient
                               and not result["evidence_gaps"] else [])
    return result


def _claims_insufficiency(text: str) -> bool:
    """诊断：一段回答是否在说“我判断不了”。

    只用于 `quality_hints`，**不触发拒收**——自由文本关键词无法可靠区分“已回答主问题的
    局部保留”与“未回答”，硬拒会误杀（真实 CONSULT 已复现）。硬声明（无法判断 / 不能
    确定…）直接成立，但排除否定用法；软说法（材料不足 / 证据不足）只在所在整句没有任何
    结论指示时成立。
    """
    body = str(text or "")
    if not body.strip():
        return False
    for sentence in CONSULT_SENTENCE_SPLIT.split(body):
        for marker in CONSULT_INSUFFICIENT_MARKERS:
            if marker not in sentence:
                continue
            for clause in CONSULT_CLAUSE_SPLIT.split(sentence):
                if marker not in clause:
                    continue
                head = clause.split(marker, 1)[0]
                if any(neg in head for neg in CONSULT_INSUFFICIENCY_NEGATIONS):
                    continue
                if marker in CONSULT_INSUFFICIENCY_HARD:
                    return True
                if any(hint in sentence
                       for hint in CONSULT_INSUFFICIENCY_CONCLUSION_HINTS):
                    continue
                return True
    return False


def _normalize_consult_v1(data: dict, problem_type: str = LEGACY_CONSULT_TYPE,
                          needs_comparison: bool = True, *,
                          legacy_style: bool = False) -> dict:
    """11.5.0 之前的 CONSULT 契约：仅用于重放历史记录，规则逐字保留。"""
    resolved = str(problem_type or LEGACY_CONSULT_TYPE).strip().lower()
    if resolved not in CONSULT_TYPE_FIELDS:
        raise CognitionUsageError(
            "cognition_problem_type_invalid",
            f"未知 CONSULT 问题类型 {problem_type!r}；只接受 "
            + " / ".join(CONSULT_PROBLEM_TYPES) + f"（或 {LEGACY_CONSULT_TYPE} 重放"
            "历史记录）。")
    result: dict = {}
    for key in CONSULT_TEXT_FIELDS:
        value = data.get(key)
        if value is None:
            result[key] = ""
        elif isinstance(value, str):
            result[key] = value.strip()
        else:
            raise CognitionResponseError(
                "cognition_consult_field_invalid", f"{key} 必须是字符串")
    for key in CONSULT_LIST_FIELDS:
        result[key] = _string_list(data.get(key), key)
    required = consult_required_fields(resolved, needs_comparison,
                                       legacy_style=legacy_style)
    missing: list[str] = []
    for key in required:
        minimum = CONSULT_LIST_MINIMUM.get(key, 1)
        if key in CONSULT_LIST_FIELDS:
            if len(result[key]) < minimum:
                suffix = f"（至少 {minimum} 项）" if minimum > 1 else ""
                missing.append(f"{key}{suffix}")
        elif not result[key]:
            missing.append(key)
    if missing:
        raise CognitionResponseError(
            "cognition_consult_incomplete",
            f"CONSULT（{CONSULT_PROBLEM_LABELS[resolved]}）缺少必填项："
            + "、".join(missing)
            + "。只要求本类型必要字段；其余字段可留空，但不得为凑格式编造内容。")
    # 一旦给出备选就必须是真正的比较：单项备选既不是比较，也无法核对取舍。
    # 历史重放保持当时口径：仅有要求比较的架构分支才强制两项。
    enforce_two = not (legacy_style and not needs_comparison)
    if result["alternatives"] and len(result["alternatives"]) < 2 and enforce_two:
        raise CognitionResponseError(
            "cognition_consult_incomplete",
            "alternatives 只有一项：要么给出至少两项可比较的路线，要么省略备选"
            "直接给单项推荐。")
    if resolved in CONSULT_NEEDS_PRIORITY and not (result["strategy"]
                                                   or result["priority"]):
        raise CognitionResponseError(
            "cognition_consult_incomplete",
            "strategy 与 priority 都为空：方案选择/架构问题必须指出推荐路线，"
            "或给出可选路线的优先级排序依据。")
    if resolved == "root_cause" and any(
            marker in result["root_cause"]
            for marker in CONSULT_INSUFFICIENT_MARKERS) and not result["unverified"]:
        raise CognitionResponseError(
            "cognition_consult_incomplete",
            "root_cause 声明无法判断，但 unverified 为空：必须写明缺什么证据或"
            "材料，否则无法判断本身没有依据。")
    return result


def parse_consult_output(text: str, problem_type: str = LEGACY_CONSULT_TYPE,
                         needs_comparison: bool = True, *,
                         legacy_style: bool = False) -> dict:
    cleaned = str(text or "").lstrip("\ufeff").strip()
    if not cleaned:
        raise CognitionResponseError("cognition_output_empty", "输出为空")
    return normalize_consult(_parse_json_text(cleaned, CONSULT_SCHEMAS),
                             problem_type=problem_type,
                             needs_comparison=needs_comparison,
                             legacy_style=legacy_style)


def _criteria_normalize(value: object) -> list[dict]:
    """完成条件逐项结果：严格结构，未知状态拒绝消费。"""
    if value is None:
        return []
    if not isinstance(value, list):
        raise CognitionResponseError("cognition_criteria_invalid",
                                     "criteria 必须是对象数组")
    rows: list[dict] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise CognitionResponseError("cognition_criteria_invalid",
                                         f"第 {index} 项不是对象")
        cid = _text(item.get("id"))
        if not cid:
            raise CognitionResponseError("cognition_criteria_invalid",
                                         f"第 {index} 项缺少 id")
        status = _text(item.get("status")).lower()
        if status not in CRITERION_STATUSES:
            raise CognitionResponseError(
                "cognition_criteria_invalid",
                f"{cid}: status={status!r} 不在 {CRITERION_STATUSES}")
        rows.append({"id": cid, "status": status,
                     "evidence": _text(item.get("evidence"))})
    return rows


def _history_normalize(value: object) -> list[dict]:
    """历史问题核销：resolved / open / unverifiable / reopened。

    `reopened` 必须给出本轮新证据（basis）；没有依据的重开会在下一轮把已修复问题
    再次变成 MUST_FIX，正是评审循环的直接来源。
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise CognitionResponseError("cognition_history_invalid",
                                     "history 必须是对象数组")
    rows: list[dict] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise CognitionResponseError("cognition_history_invalid",
                                         f"history 第 {index} 项不是对象")
        hid = _text(item.get("id"))
        if not hid:
            raise CognitionResponseError("cognition_history_invalid",
                                         f"history 第 {index} 项缺少 id")
        status = _text(item.get("status")).lower()
        if status not in HISTORY_STATUSES:
            raise CognitionResponseError(
                "cognition_history_invalid",
                f"{hid}: status={status!r} 不在 {HISTORY_STATUSES}")
        basis = _text(item.get("basis"))
        if status == "reopened" and not basis:
            raise CognitionResponseError(
                "cognition_history_invalid",
                f"{hid}: reopened 必须在 basis 写明本轮新证据；没有新证据不得重开。")
        rows.append({"id": hid, "status": status, "basis": basis})
    return rows


def _criteria_problems(rows: list[dict], expected_ids: list[str] | None,
                       *, evidence_exempt_ids: set[str] | None = None) -> list[str]:
    """条件对账：漏项/重复/未知 id/空依据都会让“全部 met”变得不可信。

    工具核销与调用方状态类条件的依据来自工具/调用方，不由模型提供，因此对它们
    豁免“无依据”检查；漏项、重复与清单外 id 仍然照常拒绝。
    """
    problems: list[str] = []
    exempt = {str(item).casefold() for item in evidence_exempt_ids or ()}
    seen: set[str] = set()
    for row in rows:
        key = str(row.get("id") or "").casefold()
        if key in seen:
            problems.append(f"criterion-duplicated:{row.get('id')}")
        seen.add(key)
        if key not in exempt and not _text(row.get("evidence")):
            problems.append(f"criterion-without-evidence:{row.get('id')}")
    expected = [str(item).strip() for item in expected_ids or [] if str(item).strip()]
    if expected:
        expected_keys = {item.casefold(): item for item in expected}
        for row in rows:
            if str(row.get("id") or "").casefold() not in expected_keys:
                problems.append(f"criterion-unknown:{row.get('id')}")
        for want in expected:
            if want.casefold() not in seen:
                problems.append(f"criterion-missing:{want}")
    if not rows:
        problems.append("criteria-empty")
    return problems


def apply_criteria_ownership(result: dict, requested: list[dict] | None, *,
                             identity_valid: bool | None = None,
                             candidate_echo_ok: bool | None = None,
                             candidate_drift: bool = False,
                             fallback_used: bool | None = None) -> dict:
    """按条件归属覆盖模型自报状态，使评审时不可得的条件由有权方裁定。

    - `tool`：评审身份/候选绑定只能由工具在调用期核销。身份有效且无漂移记 met，
      候选回显不一致或调用期间漂移记 not_met，其余记 unverified。模型状态保留在
      `model_status`，但不再参与裁定。
    - `executor`：调用方持有原始事实，以调用方状态与依据为准；模型状态仅留痕。
    - `model`（默认）：保留模型判断，行为与历史一致。

    条件问题清单在覆盖后重算：工具/调用方补上的依据参与“无依据”检查，模型漏项、
    重复与清单外 id 仍照常拒绝。
    """
    rows = [item for item in requested or [] if isinstance(item, dict)]
    by_id = {str(item.get("id") or "").casefold(): item for item in rows}
    reconciled: list[dict] = []
    for row in result.get("criteria") or []:
        if not isinstance(row, dict):
            continue
        source = by_id.get(str(row.get("id") or "").casefold(), {})
        owner = str(source.get("owner") or "model").strip().lower()
        check = str(source.get("check") or "").strip().lower()
        new = dict(row)
        new["owner"] = owner
        if owner == "executor":
            declared = str(source.get("status") or "").strip().lower()
            new["model_status"] = row.get("status")
            new["status"] = (declared if declared in CRITERION_STATUSES
                             else "unverified")
            # 调用方事实不能由模型补写：模型行里的 evidence 可能是它编造的依据。
            # 只有调用方原始依据可以充当 executor 证据；模型依据另存留痕，不参与
            # 裁定，避免「执行者声明 met + 模型代写依据」造出可追溯性假象。
            model_evidence = str(row.get("evidence") or "").strip()
            if model_evidence:
                new["model_evidence"] = model_evidence
            if source.get("evidence"):
                new["evidence"] = str(source["evidence"])
            else:
                new["evidence"] = ""
            # 防御性收紧：即使条件清单绕过了发送前校验，调用方声明 met 却没有
            # 原始依据时也不能算 met（不能拿未证实状态换取 pass）。
            if new["status"] == "met" and not new["evidence"]:
                new["status"] = "unverified"
        elif owner == "tool":
            new["model_status"] = row.get("status")
            if check:
                new["check"] = check
            if check == "review_identity":
                ok = bool(identity_valid) and not candidate_drift
                new["status"] = "met" if ok else "unverified"
                if not ok:
                    # 保留旧文案，历史记录重放逐项比对不因新语义漂移。
                    evidence_text = (
                        "tool-attested: 主模型身份无效、发生兜底或调用期间现场漂移")
                elif fallback_used:
                    evidence_text = (
                        "tool-attested: authorized fallback model identity verified")
                else:
                    evidence_text = (
                        "tool-attested: requested_model==actual_model, fallback=false")
                new["evidence"] = evidence_text
            elif check == "candidate_binding":
                ok = bool(candidate_echo_ok) and not candidate_drift
                new["status"] = "met" if ok else "not_met"
                new["evidence"] = (
                    "tool-attested: 回复候选回显与请求候选一致"
                    if ok else
                    "tool-attested: 候选回显不符或调用期间候选漂移")
            else:
                new["status"] = "unverified"
                new["evidence"] = "tool-attested: 未实现的检查项"
        reconciled.append(new)
    result["criteria"] = reconciled
    result["criteria_problems"] = _criteria_problems(
        reconciled, [str(item.get("id") or "") for item in rows],
        evidence_exempt_ids={str(item.get("id") or "").casefold()
                             for item in rows
                             if str(item.get("owner") or "").lower()
                             in ("tool", "executor")})
    return result


def normalize_review(data: dict, *, expected_ids: list[str] | None = None,
                     expected_criteria: list[dict] | None = None) -> dict:
    """校验并归一化 FINAL REVIEW 输出，并对 pass 做确定性 fail-closed 收窄。

    - 状态只能是 partial / pass / blocked（旧 CONTINUE 读取时归一为 partial）；
    - `criteria` 必须与请求条件逐项对应：不得漏项、重复或出现未知 id，每项要有依据；
    - pass 额外要求：全部 met、没有 blocking/major；
    - PARTIAL 必须给出 MUST_FIX；BLOCKED 必须有 blocking 发现（缺说明即拒绝消费）；
    - 不满足时把 pass 降级为 partial（`verdict_adjusted` 留痕），绝不反过来升格；
    - minor/info 建议与 recommendations 不阻止 pass（非阻塞建议不是缺陷）。

    v2（`copilot-sol-final-review/v2`）按 V5.4 的 REVIEW_RESPONSE 九项读取：
    `status` / `review_scope` / `candidate_sha256` / `findings` / `must_fix` /
    `recommendations` / `not_verified` / `residual_risks`；`sol_identity` 由调用工具
    按上游回显记录，不在模型回复里。v1 字段名（verdict / scope / next_actions /
    unverified）逐字保留，只用于重放 11.5.0 之前的记录。
    """
    schema = data.get("schema")
    if schema == REVIEW_SCHEMA:
        contract = "v2"
    elif schema == REVIEW_SCHEMA_V1:
        contract = "v1"
    else:
        raise CognitionResponseError("cognition_schema_mismatch",
                                     f"schema={schema!r}")
    raw_verdict = _text(data.get("status") if contract == "v2"
                        else data.get("verdict")).lower()
    if contract == "v2" and not raw_verdict:
        # 容忍模型沿用旧字段名：内容仍是同一个裁定，不因键名差异丢弃原文。
        raw_verdict = _text(data.get("verdict")).lower()
    verdict = normalize_verdict(raw_verdict)
    if not verdict:
        raise CognitionResponseError(
            "cognition_verdict_invalid",
            repr(data.get("status") if contract == "v2" else data.get("verdict")))
    # 原始裁词单独留痕：降级后 verdict 变成 partial，报告仍需如实展示“模型原本
    # 说了什么”和“为什么无效”，否则人读报告可能把降级结果误当模型结论。
    verdict_original = raw_verdict
    findings_raw = data.get("findings")
    if findings_raw is None:
        findings_raw = []
    if not isinstance(findings_raw, list) or any(
            not isinstance(item, dict) for item in findings_raw):
        raise CognitionResponseError("cognition_findings_invalid",
                                     "findings 必须是对象数组")
    findings: list[dict] = []
    used_ids: set[str] = set()
    for index, item in enumerate(findings_raw, start=1):
        raw_id = item.get("id")
        if raw_id is not None and not isinstance(raw_id, str):
            raise CognitionResponseError("cognition_finding_field_invalid",
                                         f"第 {index} 项 id 必须是字符串")
        severity = _text(item.get("severity")).lower()
        severity = SEVERITY_ALIASES.get(severity, severity)
        if severity not in SEVERITIES:
            raise CognitionResponseError("cognition_severity_invalid",
                                         f"{item.get('id') or index}: {severity!r}")
        # 历史回复没有 kind：按 defect 读取，保持当时的判定口径（major 一律阻止 pass）。
        # 新回复可用 kind 区分候选缺陷、证据缺口与流程要求。
        kind = _text(item.get("kind")).lower() or "defect"
        if kind not in FINDING_KINDS:
            raise CognitionResponseError(
                "cognition_finding_kind_invalid",
                f"{item.get('id') or index}: kind={kind!r} 不在 {FINDING_KINDS}")
        scope_value = item.get("scope")
        scope_label = ""
        if scope_value not in (None, ""):
            scope_label = _text(scope_value).lower()
            if scope_label not in FINDING_SCOPES:
                raise CognitionResponseError(
                    "cognition_finding_scope_invalid",
                    f"{item.get('id') or index}: scope={scope_label!r} "
                    f"不在 {FINDING_SCOPES}")
        finding_id = _text(raw_id).upper() or f"F{index}"
        if finding_id in used_ids:
            suffix = 1
            candidate = f"F{index}"
            while candidate in used_ids:
                suffix += 1
                candidate = f"F{index}-{suffix}"
            finding_id = candidate
        used_ids.add(finding_id)
        finding_row = {
            "id": finding_id,
            "kind": kind,
            "severity": severity,
            "file": _optional_string(item, "file", finding_id),
            "line": _line(item.get("line")),
            "summary": _optional_string(item, "summary", finding_id),
            "evidence": _optional_string(item, "evidence", finding_id),
            "impact": _optional_string(item, "impact", finding_id),
            "suggestion": _optional_string(item, "suggestion", finding_id),
            "release_conditions": _string_list(
                item.get("release_conditions"), "release_conditions"),
        }
        if scope_label:
            finding_row["scope"] = scope_label
        findings.append(finding_row)
    findings.sort(key=lambda item: SEVERITIES.index(item["severity"]))
    criteria = _criteria_normalize(data.get("criteria"))
    history = _history_normalize(data.get("history"))
    # MUST_FIX 与 next_actions 是同一件事：v2 用 V5.4 名字，v1 用旧名字；
    # 记录里两个键都保留，报告与下游都读得到。
    if contract == "v2":
        def _alias_list(primary: str, alias: str, name: str) -> list[str]:
            has_primary = data.get(primary) is not None
            has_alias = data.get(alias) is not None
            primary_rows = (_string_list(data.get(primary), name)
                            if has_primary else [])
            alias_rows = (_string_list(data.get(alias), name)
                          if has_alias else [])
            if has_primary and has_alias and primary_rows != alias_rows:
                raise CognitionResponseError(
                    "cognition_review_alias_conflict",
                    f"{primary} 与别名 {alias} 同时存在且内容不一致")
            return primary_rows if has_primary else alias_rows

        scope = _alias_list("review_scope", "scope", "review_scope")
        next_actions = _alias_list("must_fix", "next_actions", "must_fix")
        not_verified = _alias_list("not_verified", "unverified", "not_verified")
        recommendations = _string_list(data.get("recommendations"),
                                       "recommendations")
    else:
        scope = data.get("scope")
        next_actions = _string_list(data.get("next_actions"), "next_actions")
        not_verified = data.get("unverified")
        recommendations = None

    # 条件对账：漏项/重复/未知 id/空依据都会让“全部 met”变得不可信。
    expected_rows = [item for item in expected_criteria or []
                     if isinstance(item, dict)]
    if expected_rows:
        expected_ids = [str(item.get("id") or "") for item in expected_rows
                        if item.get("id")] or expected_ids
    non_model = {str(item.get("id") or "").casefold(): item
                 for item in expected_rows
                 if str(item.get("owner") or "").lower() in ("tool", "executor")}
    criteria_problems = _criteria_problems(
        criteria, expected_ids, evidence_exempt_ids=set(non_model))

    if verdict == "blocked":
        blocking = [item for item in findings
                    if item["severity"] == "blocking"
                    and item["kind"] in FINDING_KINDS_BLOCKING
                    and item["summary"] and item["evidence"] and item["impact"]
                    and item["release_conditions"]]
        if not blocking:
            raise CognitionResponseError(
                "cognition_review_incomplete",
                "BLOCKED 必须给出 kind=defect/evidence_gap 的 blocking 发现，并同时写明"
                "问题摘要、材料依据、影响与解除条件（release_conditions）；"
                "process 类要求不能用来判 blocked，缺任一项即拒绝消费。")
        if not next_actions:
            raise CognitionResponseError(
                "cognition_review_incomplete",
                "BLOCKED 没有列出需要用户决定或提供的事项（must_fix 为空）。")
    if not _text(data.get("summary")):
        raise CognitionResponseError(
            "cognition_review_incomplete",
            "summary 为空：裁定必须给出一句话结论。")
    if not _string_list(scope, "review_scope"):
        raise CognitionResponseError(
            "cognition_review_incomplete",
            "review_scope 为空：终审必须写明实际审查的范围（改了哪些文件/路径）。")

    adjusted: list[str] = []
    # 只有候选缺陷与证据缺口能阻止 pass；process（评审流程/后续动作要求）、
    # improvement、limitation 不参与硬化，从机制上消除“评审自身身份未核销”
    # 这类自指条件造成的永久 partial。
    hardened = [item["id"] for item in findings
                if item["severity"] in ("blocking", "major")
                and item["kind"] in FINDING_KINDS_BLOCKING]

    def _verdict_status(row: dict) -> str:
        """裁定用的条件状态：工具/调用方拥有的条件不采信模型自报。"""
        source = non_model.get(str(row.get("id") or "").casefold())
        if source is None:
            return str(row.get("status") or "")
        if str(source.get("owner") or "").lower() == "tool":
            # 工具核销：身份或候选绑定失败会使 ruling_valid=false，不靠 verdict 表达。
            return "met"
        declared = str(source.get("status") or "").strip().lower()
        return declared if declared in CRITERION_STATUSES else "unverified"

    if verdict == "pass":
        if criteria_problems:
            verdict = "partial"
            adjusted.append("pass_with_criteria_problems")
        elif any(_verdict_status(item) != "met" for item in criteria):
            verdict = "partial"
            adjusted.append("pass_with_unmet_or_unverified_criteria")
        if hardened:
            verdict = "partial"
            adjusted.append("pass_with_blocking_or_major")
    # 降级发生在上面，因此“partial 必须给下一步”要在降级之后判：被降级的 pass
    # 同样是 partial，不能借原有条件状态绕过 MUST_FIX 要求。
    if verdict == "partial" and not next_actions:
        raise CognitionResponseError(
            "cognition_review_incomplete",
            "PARTIAL 没有给出可执行下一步（must_fix 为空）。")
    result = {
        "verdict": verdict,
        "verdict_original": verdict_original,
        "summary": _text(data.get("summary")),
        "scope": _string_list(scope, "review_scope"),
        "criteria": criteria,
        "criteria_problems": criteria_problems,
        "history": history,
        "findings": findings,
        "unverified": _string_list(not_verified, "not_verified"),
        "residual_risks": _string_list(data.get("residual_risks"),
                                       "residual_risks"),
        "next_actions": next_actions,
        "materials_reviewed": _string_list(data.get("materials_reviewed"),
                                           "materials_reviewed"),
        "candidate_sha256_echo": _text(data.get("candidate_sha256")),
        "verdict_adjusted": adjusted,
    }
    if contract == "v2":
        # V5.4 字段名同时保留，报告与产品验收可直接读取；语义与旧键相同。
        result["must_fix"] = list(next_actions)
        result["not_verified"] = list(result["unverified"])
        result["recommendations"] = list(recommendations or [])
    # 可选扩展字段：仅当回复提供时才输出，旧记录与旧回复的字面结构不变。
    if data.get("root_cause_analysis") is not None:
        result["root_cause_analysis"] = _normalize_root_causes(
            data.get("root_cause_analysis"), used_ids)
    if data.get("next_step") is not None:
        result["next_step"] = _normalize_next_step(data.get("next_step"))
    return result


def _normalize_root_causes(value: object,
                           finding_ids: set[str]) -> list[dict]:
    if not isinstance(value, list):
        raise CognitionResponseError(
            "cognition_root_cause_invalid",
            "root_cause_analysis 必须是对象数组")
    rows: list[dict] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise CognitionResponseError(
                "cognition_root_cause_invalid",
                f"root_cause_analysis 第 {index} 项不是对象")
        cause = _context_text(item.get("cause"), 1200)
        if not cause:
            raise CognitionResponseError(
                "cognition_root_cause_invalid",
                f"root_cause_analysis 第 {index} 项缺少 cause")
        raw_related = item.get("related_findings")
        if isinstance(raw_related, str):
            raw_related = [raw_related]
        if not isinstance(raw_related, list):
            raise CognitionResponseError(
                "cognition_root_cause_invalid",
                f"root_cause_analysis 第 {index} 项 related_findings 必须是数组")
        related = []
        for ref in raw_related:
            fid = _text(ref).upper()
            if not fid or fid not in finding_ids:
                raise CognitionResponseError(
                    "cognition_root_cause_invalid",
                    f"root_cause_analysis 引用了不存在的 finding：{ref!r}")
            if fid not in related:
                related.append(fid)
        if not related:
            raise CognitionResponseError(
                "cognition_root_cause_invalid",
                f"root_cause_analysis 第 {index} 项 related_findings 不能为空")
        evidence = _context_text(item.get("evidence"), 1200)
        if not evidence:
            raise CognitionResponseError(
                "cognition_root_cause_invalid",
                f"root_cause_analysis 第 {index} 项缺少 evidence")
        row = {"cause": cause, "related_findings": related,
               "evidence": evidence}
        for key in ("applicability_limits", "systemic_limitations",
                    "local_fix_tradeoff", "recommended_action",
                    "rationale", "verification"):
            text = _context_text(item.get(key), 900)
            if text:
                row[key] = text
        rows.append(row)
    return rows


def _normalize_next_step(value: object) -> dict:
    if not isinstance(value, dict):
        raise CognitionResponseError(
            "cognition_next_step_invalid", "next_step 必须是对象")
    action = _text(value.get("action")).lower()
    if action not in NEXT_STEP_ACTIONS:
        raise CognitionResponseError(
            "cognition_next_step_invalid",
            f"next_step.action={action!r} 不在 {NEXT_STEP_ACTIONS}")
    reason = _context_text(value.get("reason"), 900)
    if not reason:
        raise CognitionResponseError(
            "cognition_next_step_invalid", "next_step 缺少 reason")
    row = {"action": action, "reason": reason}
    for key in ("why_self_verify_insufficient", "rereview_focus",
                "minimal_evidence", "stop_condition"):
        text = _context_text(value.get(key), 900)
        if text:
            row[key] = text
    if action == "targeted_rereview":
        missing = [key for key in ("why_self_verify_insufficient",
                                   "rereview_focus", "minimal_evidence",
                                   "stop_condition") if not row.get(key)]
        if missing:
            raise CognitionResponseError(
                "cognition_next_step_invalid",
                "next_step.action=targeted_rereview 必须说明：" + ", ".join(missing))
    return row


def parse_review_output(text: str,
                        expected_ids: list[str] | None = None,
                        *, expected_criteria: list[dict] | None = None) -> dict:
    cleaned = str(text or "").lstrip("\ufeff").strip()
    if not cleaned:
        raise CognitionResponseError("cognition_output_empty", "输出为空")
    return normalize_review(_parse_json_text(cleaned, REVIEW_SCHEMAS),
                            expected_ids=expected_ids,
                            expected_criteria=expected_criteria)

def _no_duplicates(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"duplicate key {key!r}")
        seen[key] = value
    return seen


def _loads(text: str) -> dict:
    try:
        value = json.loads(text, object_pairs_hook=_no_duplicates)
    except ValueError as exc:
        raise CognitionResponseError("cognition_output_unparseable", str(exc)) from None
    if not isinstance(value, dict):
        raise CognitionResponseError("cognition_output_not_object",
                               f"top level is {type(value).__name__}")
    return value


def _balanced_objects(text: str) -> list[str]:
    """提取文本中所有顶层平衡的花括号对象（字符串内括号不计）。"""
    out: list[str] = []
    depth = 0
    start = -1
    in_string = False
    escape = False
    for index, char in enumerate(text):
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}":
            if depth:
                depth -= 1
                if depth == 0 and start >= 0:
                    out.append(text[start:index + 1])
                    start = -1
    return out


def _parse_json_text(cleaned: str, schema=REVIEW_SCHEMAS) -> dict:
    """解析回复 JSON；`schema` 可给单个契约名或契约名元组（含历史契约）。"""
    wanted = (schema,) if isinstance(schema, str) else tuple(schema)
    try:
        return _loads(cleaned)
    except CognitionResponseError as direct:
        if direct.code == "cognition_output_not_object":
            raise
        first_error = direct
    fences = list(_FENCE.finditer(cleaned))
    if len(fences) == 1:
        outside = _FENCE.sub("", cleaned).strip()
        if not outside:
            return _loads(fences[0].group(1).strip())
    # 容忍模型在 JSON 前后写少量说明：只接受恰好一个带本契约 schema 的对象。
    candidates = []
    for blob in _balanced_objects(cleaned):
        try:
            value = _loads(blob)
        except CognitionResponseError:
            continue
        if value.get("schema") in wanted:
            candidates.append(value)
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        raise CognitionResponseError("cognition_output_ambiguous",
                               f"{len(candidates)} 个符合契约的对象")
    raise CognitionResponseError("cognition_output_unparseable", first_error.detail)


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _line(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _string_list(value: object, name: str) -> list[str]:
    """严格字符串数组：非数组或含非字符串元素一律拒绝，不静默丢弃。"""
    if value is None:
        return []
    if not isinstance(value, list):
        raise CognitionResponseError(f"cognition_{name}_invalid",
                               f"{name} 必须是字符串数组")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise CognitionResponseError(
                f"cognition_{name}_invalid",
                f"{name} 含非字符串元素：{type(item).__name__}")
        if item.strip():
            out.append(item.strip())
    return out


def _optional_string(item: dict, key: str, finding_id: str) -> str:
    value = item.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise CognitionResponseError(
            "cognition_finding_field_invalid",
            f"{finding_id}: {key} 必须是字符串")
    return value.strip()


def _network():
    """惰性导入网络栈：只有真正发请求时才付出 urllib/ssl/email 的导入成本。

    `urllib.request` 会连带 `ssl`、`http.client`、`email`（实测约 40–45 ms）。
    生命周期命令（`start`/`drive`/`record`/`closure` 等）和 Stop/SessionStart
    钩子每次都要启动进程，但绝大多数不调用认知；把这些导入放在请求路径内，
    只读/回填命令少付一次网络栈开销，而认知调用本身的行为与异常语义不变。
    """
    import http.client
    import socket
    import urllib.error
    import urllib.request
    return http.client, socket, urllib.error, urllib.request


_NO_REDIRECT: type | None = None


def _no_redirect_class():
    """3xx 一律失败的 opener handler；类按需构建，避免模块级导入网络栈。"""
    global _NO_REDIRECT
    if _NO_REDIRECT is None:
        _, _, _, request_module = _network()

        class _NoRedirect(request_module.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        _NO_REDIRECT = _NoRedirect
    return _NO_REDIRECT


def __getattr__(name: str):
    # `_NoRedirect` 对外仍是可取的模块属性（历史测试与外部调用直接构造它），
    # 只是延迟到首次访问时才真正导入 urllib.request。
    if name == "_NoRedirect":
        return _no_redirect_class()
    raise AttributeError(name)


def _read_response_body(stream) -> tuple[bytes, str]:
    """分块读取响应体；中断时返回已收到的字节与错误说明。

    响应读到一半中断时，已收到的字节仍要带出去：否则一次“部分回复”在失败记录里
    只剩错误码，无法核对上游究竟返回了什么。
    """
    http_client, _, _, _ = _network()
    chunks: list[bytes] = []
    try:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            chunks.append(chunk)
    except (http_client.HTTPException, OSError) as exc:
        # http.client 在长度不足时把已读到的字节放在 `.partial` 里；不取出来，
        # “部分回复”就只剩一个异常名。
        partial = getattr(exc, "partial", b"") or b""
        if isinstance(partial, bytes) and partial:
            chunks.append(partial)
        return b"".join(chunks), f"{type(exc).__name__}: {exc}"
    return b"".join(chunks), ""


def _post_once(url: str, key: str, body: dict, timeout: float) -> dict:
    # 普通单测默认禁止真实网络：测试进程显式设置隔离标记后，任何未被 mock 的
    # transport 都会在建立连接前失败；真实集成测试必须显式解除，且本地测试
    # HTTP 服务器（非 CPA 8317 端口）也需单独显式许可。
    if os.environ.get("COPILOT_SOL_TEST_ISOLATION") == "1":
        allowed = os.environ.get("COPILOT_SOL_ALLOW_REAL_NETWORK") == "1"
        if not allowed and os.environ.get("COPILOT_SOL_ALLOW_LOCAL_TEST_HTTP") == "1":
            parsed = urllib.parse.urlsplit(str(url or ""))
            try:
                port = parsed.port
            except ValueError:
                port = None
            allowed = bool(parsed.hostname in ("127.0.0.1", "localhost", "::1")
                           and port is not None and port != 8317)
        if not allowed:
            raise CognitionUpstreamError(
                "cognition_test_network_blocked",
                "普通单元测试默认隔离真实网络与 CPA 凭据：未 mock 的发送在"
                "建立连接前被拒绝；真实集成测试须显式设置 "
                "COPILOT_SOL_ALLOW_REAL_NETWORK=1。",
                error_class=NETWORK_ERROR)
    http_client, socket, urllib_error, urllib_request = _network()
    # 与 `_attempt` 计算 request_sha256 的渲染完全一致（sort_keys），
    # 保证摘要绑定的是实际发出的字节。
    data = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
    request = urllib_request.Request(
        url, data=data, method="POST",
        headers={"Authorization": "Bearer " + key,
                 "Content-Type": "application/json"})
    # 显式空 ProxyHandler：本机 CPA 请求不经过环境代理，避免凭据转发到第三方。
    opener = urllib_request.build_opener(
        urllib_request.ProxyHandler({}), _no_redirect_class())
    try:
        with opener.open(request, timeout=timeout) as response:
            raw, read_error = _read_response_body(response)
            status = response.status
            headers = getattr(response, "headers", None)
            if read_error:
                partial = CognitionUpstreamError(
                    "cognition_transport_error",
                    _safe_detail(f"响应读取中断：{read_error}"),
                    error_class=NETWORK_ERROR, response_received=True)
                partial.reply_text = raw.decode("utf-8", errors="replace")
                partial.reply_sha256 = hashlib.sha256(
                    partial.reply_text.encode("utf-8")).hexdigest()
                partial.reply_source = "http_body"
                raise partial
    except urllib_error.HTTPError as exc:
        try:
            raw = exc.read()
        except (OSError, http_client.HTTPException):
            raw = b""
        payload = None
        try:
            payload = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            pass
        error_headers = getattr(exc, "headers", None)
        request_id = (_header_lookup(error_headers, "X-Request-Id")
                      or _header_lookup(error_headers, "OpenAI-Request-Id"))
        trace_id = _header_lookup(error_headers, "X-Cpa-Trace-Id")
        retry_raw: dict = {}
        retry_after = _retry_after_seconds(error_headers, payload, retry_raw)
        retry_after_raw = str(retry_raw.get("retry_after_raw") or "")
        upstream_code = _payload_error_code(payload)
        quota = _quota_signal(exc.code, payload)
        if quota:
            raise CognitionQuotaError(
                "cognition_quota",
                f"上游限流/冷却（HTTP {exc.code}，code={quota['code']}"
                + (f"，Retry-After={retry_after}s" if retry_after else "")
                + "）；未自动重试、未切换 Provider。",
                http_status=int(exc.code), retry_after=retry_after,
                retry_after_raw=retry_after_raw,
                upstream_code=upstream_code or str(quota["code"]),
                error_class=UPSTREAM_RATE_LIMIT, request_id=request_id,
                trace_id=trace_id, response_received=True) from None
        error_class = classify_upstream_failure(exc.code, payload)
        error_cls = _UPSTREAM_ERROR_CLASSES[error_class]
        raise error_cls(
            ERROR_CLASS_CODE[error_class],
            _upstream_failure_detail(exc.code, upstream_code, retry_after,
                                     payload, error_class),
            http_status=int(exc.code), retry_after=retry_after,
            retry_after_raw=retry_after_raw,
            upstream_code=upstream_code, error_class=error_class,
            request_id=request_id, trace_id=trace_id,
            response_received=True) from None
    except (socket.timeout, TimeoutError):
        raise CognitionTimeoutError(
            "cognition_timeout",
            f"请求在 {timeout:g}s 内未完成；结果未知，未自动重试。",
            error_class=CLIENT_TIMEOUT) from None
    except urllib_error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (socket.timeout, TimeoutError)):
            raise CognitionTimeoutError(
                "cognition_timeout",
                f"请求在 {timeout:g}s 内未完成；结果未知，未自动重试。",
                error_class=CLIENT_TIMEOUT) from None
        raise CognitionUpstreamError("cognition_transport_error",
                               _safe_detail(reason),
                               error_class=NETWORK_ERROR) from None
    except (http_client.HTTPException, OSError) as exc:
        # 响应读到一半中断、连接重置、Content-Length 不足等：请求已发出，
        # 结果未知。显式映射为 CognitionError，确保进入失败审计与状态登记。
        raise CognitionUpstreamError(
            "cognition_transport_error",
            _safe_detail(f"{type(exc).__name__}: {exc}"),
            error_class=NETWORK_ERROR) from None
    response_text = raw.decode("utf-8", errors="replace")

    def _unparseable(exc_cls: type, code: str, detail: str) -> None:
        """响应体不是预期的 JSON 对象：原文仍要带出，不能只留一个解析错误。"""
        failure = exc_cls(code, detail, error_class=RESPONSE_INCOMPLETE,
                          response_received=True)
        failure.reply_text = response_text
        failure.reply_sha256 = hashlib.sha256(
            response_text.encode("utf-8")).hexdigest()
        failure.reply_source = "http_body"
        raise failure from None

    try:
        payload = json.loads(response_text)
    except ValueError as exc:
        _unparseable(CognitionResponseError, "cognition_response_json_invalid",
                     str(exc))
    if not isinstance(payload, dict):
        _unparseable(CognitionResponseError, "cognition_response_not_object",
                     type(payload).__name__)
    payload["_http_status"] = status
    # 只保留追踪标识：请求 ID 用于取证，不回显任何响应头或凭据。
    try:
        request_id = (headers.get("X-Request-Id")
                      or headers.get("OpenAI-Request-Id") or "") if headers else ""
        trace_id = (headers.get("X-Cpa-Trace-Id") or "") if headers else ""
    except (AttributeError, TypeError):
        request_id = trace_id = ""
    payload["_request_id"] = str(request_id or "")
    payload["_trace_id"] = str(trace_id or "")
    return payload


def post_responses(url: str, key: str, body: dict, timeout: float) -> dict:
    """底层 Responses API 传输（认知与通用推理共用）。

    只做 HTTP 发送与响应解析，不包含认知模式、提示词、身份或 fallback 语义；
    通用推理层（model_inference.py）通过这个公开入口复用同一条已授权通道。
    """
    return _post_once(url, key, body, timeout)


def _usage_summary(usage: object) -> dict | None:
    """保留顶层数值用量与 reasoning tokens，去掉冗长的 per-item attribution。"""
    if not isinstance(usage, dict):
        return None
    summary = {key: value for key, value in usage.items()
               if isinstance(value, (int, float)) and not isinstance(value, bool)}
    details = usage.get("output_tokens_details")
    if isinstance(details, dict) and isinstance(details.get("reasoning_tokens"), int):
        summary["reasoning_tokens"] = details["reasoning_tokens"]
    return summary

# ── 一次调用（含一次可归因兜底） ───────────────────────────────────────────
def _attempt_facts(exc: object, model: str, *, attempt_index: int | None = None,
                   fallback_tier: int | None = None,
                   reasoning_effort: str = "",
                   fallback_reason: str = "",
                   fallback_decision_facts: dict | None = None) -> dict:
    """单次尝试的事实快照：失败也要带出已收到的原文与身份回显。

    兜底接管时前一次尝试的回复必须留在最终记录里，否则「首轮拿到过什么」只有
    错误码可查，无法核对它是否本来就能解析。原文/摘要只在该次尝试确实收到回复时
    才写入，不伪造空证据。
    """
    facts = {
        "model": model,
        "ok": False,
        "error": str(getattr(exc, "code", "") or ""),
        "error_class": str(getattr(exc, "error_class", "") or ""),
        "http_status": getattr(exc, "http_status", None),
        "upstream_code": str(getattr(exc, "upstream_code", "") or ""),
        "detail": _safe_detail(getattr(exc, "detail", "")),
        "request_attempted": bool(getattr(exc, "request_attempted", False)),
        "send_observed": str(getattr(exc, "send_observed", "") or ""),
        "model_resolved": str(getattr(exc, "model_resolved", "") or ""),
        "response_id": str(getattr(exc, "response_id", "") or ""),
        "reply_source": str(getattr(exc, "reply_source", "") or ""),
    }
    if attempt_index is not None:
        facts["attempt_index"] = int(attempt_index)
    if fallback_tier is not None:
        facts["fallback_tier"] = int(fallback_tier)
    if reasoning_effort:
        facts["reasoning_effort"] = str(reasoning_effort)
    if fallback_reason:
        facts["fallback_reason"] = str(fallback_reason)
    if isinstance(fallback_decision_facts, dict):
        facts["fallback_decision"] = dict(fallback_decision_facts)
    latency_ms = getattr(exc, "latency_ms", None)
    if isinstance(latency_ms, int) and latency_ms >= 0:
        facts["latency_ms"] = latency_ms
    reasoning_config = getattr(exc, "reasoning_config", None)
    if isinstance(reasoning_config, dict):
        facts["reasoning_config"] = reasoning_config
    reply_text = getattr(exc, "reply_text", "")
    if isinstance(reply_text, str) and reply_text:
        facts["reply_text"] = reply_text
        facts["reply_sha256"] = str(
            getattr(exc, "reply_sha256", "")
            or hashlib.sha256(reply_text.encode("utf-8")).hexdigest())
        facts["reply_chars"] = len(reply_text)
    return facts


def _attempt(model: str, prompt: str, *, mode: str, images: list[dict] | None,
             timeout: float, transport, api_key: str | None,
             base_url: str | None, instructions: str,
             max_output_tokens: int | None, effort: str,
             expected_criteria: list[dict] | None = None,
             problem_type: str = "",
             needs_comparison: bool | None = None,
             journal_hook=None) -> dict:
    """发送一次请求并校验回复；任何异常都显式抛出，不静默降级。

    `journal_hook` 在发送前与收到原始回复后（解析/校验之前）各被调用一次。
    发送阶段的回调失败会**中止发送**：调用方无法证明“请求状态已可靠落盘”时，
    不能把请求交给传输层。答复后的回调失败仍只记录，不掩盖已发生的远程结果。
    """
    def _emit(**event) -> None:
        if journal_hook is None:
            return
        try:
            journal_hook(event)
        except Exception:  # noqa: BLE001 - 记录失败不掩盖已发生的远程结果
            if str(event.get("phase") or "") == "send":
                # 发送前登记没落盘：调用方无法证明“未发送”已持久化，
                # 不得进入传输。标记异常后重抛，由 CLI 按 I/O 失败退出。
                raise
        return
    resolved_mode = normalize_mode(mode)
    payload = build_payload(
        prompt, mode=resolved_mode, model=model, effort=effort,
        max_output_tokens=max_output_tokens, instructions=instructions,
        images=images)
    if images:
        attached = verify_payload_images(payload, images)
        if not attached["verified"]:
            raise CognitionUsageError(
                "cognition_image_payload_mismatch",
                f"最终请求体中的图片与登记图片不一致（{attached['reason']}）："
                "不得以文字请求冒充视觉评审。")
    delivery = image_delivery(images, payload)
    resolved_effort = str(payload["reasoning"]["effort"])
    # 适配层之后的最后一道校验：交给传输层的 body 必须仍显式携带模型钉死的 effort。
    assert_reasoning_pinned(payload, stage="交给传输层的最终请求体")
    base = (base_url or resolve_base_url()).rstrip("/")
    if not _is_local_cpa_url(base):
        raise CognitionUsageError(
            "cognition_route_not_local",
            f"Copilot 调用只允许本机 CPA 出口（http(s)://127.0.0.1:8317，"
            f"无 userinfo），拒绝 {_safe_url(base)}；未解析凭据、未发送请求。")
    url = base + ENDPOINT
    key = api_key if api_key is not None else resolve_api_key()
    # 只序列化一次：同一份字节用于计算 request_sha256、提取 serialized_effort
    # 和实际发送，避免“记录的 body”与“发出的 body”来自两次不同渲染。
    body_text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    body_sha = hashlib.sha256(body_text.encode("utf-8")).hexdigest()
    serialized = json.loads(body_text)
    serialized_reasoning = (serialized.get("reasoning")
                            if isinstance(serialized.get("reasoning"), dict)
                            else {})
    serialized_effort = str(serialized_reasoning.get("effort") or "")
    reasoning_config = {
        "schema": "copilot-reasoning-config/v1",
        # 与 validate_effort 同口径归一（大小写/空白不构成另一个档位），
        # 但仍逐值比对：任何偏离模型钉死档位的取值都会在下面失败关闭。
        "configured_effort": str(effort or "").strip().lower(),
        "resolved_effort": resolved_effort,
        "serialized_effort": serialized_effort,
        "requested_mode": REASONING_MODE,
        "serialized_mode": serialized_reasoning.get("mode"),
        "endpoint": ENDPOINT,
        "request_sha256": body_sha,
        "echo_state": "not_received",
        "anomalies": [],
    }
    if reasoning_config["configured_effort"] != resolved_effort:
        reasoning_config["anomalies"].append("configured-not-resolved")
    if serialized_effort != resolved_effort:
        reasoning_config["anomalies"].append("resolved-not-serialized")
    if (serialized_reasoning.get("mode") not in (None, REASONING_MODE)):
        reasoning_config["anomalies"].append("serialized-mode-not-standard")
    if reasoning_config["anomalies"]:
        raise CognitionUsageError(
            "cognition_reasoning_serialization_mismatch",
            "最终序列化请求体的 reasoning 与配置不一致："
            + ", ".join(reasoning_config["anomalies"]) + "；未发送请求。")
    started = time.monotonic()
    public_images = image_public_metadata(images)
    transport_entered = False
    try:
        # 发送前把“即将进入传输”的事实交出去：调用方据此把请求指纹与状态落盘，
        # 客户端中断后能区分“确认未进入传输”与“已进入传输但结果未知”；进入
        # 传输本身不证明请求已经写出。
        try:
            _emit(phase="send", model=model, request_sha256=body_sha,
                  mode=resolved_mode)
        except Exception as exc:
            # 发送前登记未能可靠落盘：此刻不能进入传输，否则“无法证明请求
            # 尚未发送”。标记事实供 CLI 区分（不是 CognitionError，不触发
            # 兜底重试），磁盘 journal 保持上一版登记。
            try:
                exc.journal_persist_failed = True
                exc.request_attempted = False
                exc.send_observed = "not_attempted"
            except Exception:
                pass
            raise
        transport_entered = True
        response = (transport or _post_once)(url, key, payload, timeout)
        if isinstance(response, dict):
            response.setdefault("_request_attempted", True)
            response.setdefault("_send_observed", "response_received")
    except CognitionError as exc:
        exc.image_delivery = image_delivery(
            images, payload, failure={"code": str(getattr(exc, "code", "") or "")})
        exc.request_attempted = transport_entered
        exc.send_observed = ("response_received"
                             if getattr(exc, "response_received", False)
                             else ("unknown" if transport_entered
                                   else "not_attempted"))
        exc.reasoning_config = dict(
            reasoning_config, echo_state=(
                "matched" if getattr(exc, "response_received", False)
                and getattr(exc, "reasoning_echo_matched", False)
                else ("mismatch" if getattr(exc, "reasoning_echo_present", False)
                      else ("not_received" if not getattr(
                          exc, "response_received", False) else "missing"))))
        try:
            exc.latency_ms = int((time.monotonic() - started) * 1000)
        except Exception:  # noqa: BLE001 - 诊断字段不掩盖原始异常
            pass
        _emit(phase="attempt_failed", model=model,
              request_attempted=transport_entered,
              send_observed=exc.send_observed,
              response_received=bool(getattr(exc, "response_received", False)),
              error=str(getattr(exc, "code", "") or ""),
              reply_text=str(getattr(exc, "reply_text", "") or ""),
              reply_sha256=str(getattr(exc, "reply_sha256", "") or ""),
              response_id=str(getattr(exc, "response_id", "") or ""))
        raise
    elapsed_ms = int((time.monotonic() - started) * 1000)
    status = response.pop("_http_status", 0)
    request_attempted = bool(response.pop("_request_attempted", True))
    send_observed = str(response.pop("_send_observed", "response_received"))
    request_id = str(response.pop("_request_id", "") or "")
    trace_id = str(response.pop("_trace_id", "") or "")
    quota = _quota_signal(int(status or 0), response)
    if quota:
        raise CognitionQuotaError(
            "cognition_quota",
            f"HTTP 200 携带限流/冷却（code={quota['code']}）；未自动重试。",
            http_status=int(status or 0), error_class=UPSTREAM_RATE_LIMIT,
            upstream_code=str(quota["code"]), request_id=request_id,
            trace_id=trace_id, response_received=True)
    try:
        unexpected = find_unexpected_output(response)
        problem = response_problem(response)
        # 即使回复不完整，也要先把已收到的原文取出来：失败记录必须能对账，
        # 不能因为“状态不完整”就把证据一起丢掉。
        try:
            raw_text = _raw_output_text(response)
        except (AttributeError, TypeError, ValueError, KeyError):
            raw_text = ""
    except (AttributeError, TypeError, ValueError, KeyError) as exc:
        failure = CognitionResponseError(
            "cognition_malformed_response", str(exc),
            http_status=int(status or 0), error_class=RESPONSE_INCOMPLETE,
            response_received=True)
        try:
            failure.reply_text = json.dumps(response, ensure_ascii=False,
                                            sort_keys=True, default=str)
        except (TypeError, ValueError):
            failure.reply_text = ""
        failure.reply_sha256 = hashlib.sha256(
            failure.reply_text.encode("utf-8")).hexdigest()
        failure.reply_source = "response_envelope"
        failure.request_attempted = transport_entered
        failure.send_observed = "response_received"
        _emit(phase="raw", model=model, reply_text=failure.reply_text,
              reply_sha256=failure.reply_sha256,
              response_id=str(getattr(failure, "response_id", "") or ""),
              model_resolved=str(getattr(failure, "model_resolved", "") or ""),
              http_status=int(status or 0), reply_source="response_envelope")
        raise failure from None
    # 原文摘要按**收到的字节**计算，不先裁剪：strip 后再哈希会让“原文完整性”
    # 变成“裁剪后文本的完整性”，无法与上游答复对账。
    raw_sha = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    text = raw_text.strip()
    model_resolved = response.get("model")
    allowed_echoes = allowed_response_models(model)
    identity_ok = (isinstance(model_resolved, str)
                   and model_resolved.strip() in allowed_echoes)
    usage_raw = (response.get("usage")
                 if isinstance(response.get("usage"), dict) else None)
    usage = _usage_summary(usage_raw)
    reasoning_resolved = (response.get("reasoning")
                          if isinstance(response.get("reasoning"), dict) else {})
    echoed_effort = _text(reasoning_resolved.get("effort")).lower()
    echoed_mode = _text(reasoning_resolved.get("mode")).lower()
    echo_present = bool(echoed_effort and echoed_mode)
    # 回显一致只是“请求参数被服务端接受并记录”，不是对实际算力的独立验证；
    # 缺失回显时如实记为 request 层，不冒充上游已验证。
    reasoning_verified = bool(echo_present
                              and echoed_effort == resolved_effort
                              and echoed_mode == REASONING_MODE)
    echo_facts = reasoning_evidence(
        request_sha256=body_sha, requested_effort=resolved_effort,
        echo=(reasoning_resolved if echo_present else None),
        echo_matched=reasoning_verified)
    reasoning_config["echo_state"] = (
        "matched" if reasoning_verified
        else ("mismatch" if echo_present else "missing"))
    if echo_present and not reasoning_verified:
        reasoning_config["anomalies"].append("echo-mismatch")
    unexpected.extend(find_tool_activity(response))
    result_id = str(response.get("id") or "")
    # 原始回复先在解析/裁定校验之前落盘：即使随后身份或结构校验失败、或调用方
    # 进程中断，已经收到的原文也不会丢。
    _emit(phase="raw", model=model, reply_text=raw_text,
          reply_sha256=raw_sha,
          response_id=result_id,
          model_resolved=(model_resolved
                          if isinstance(model_resolved, str) else ""),
          http_status=int(status or 0), reply_source="upstream_text",
          reasoning=reasoning_resolved, usage=(usage_raw or {}),
          request_id=request_id, trace_id=trace_id, latency_ms=elapsed_ms)

    def _reject(exc: CognitionError) -> None:
        """失败也要把已收到的原文、身份与发送事实带上，供失败记录保全。

        响应已收到之后的拒绝（身份、推理回显、结构、解析）都属于“请求确实发出
        并拿到了回复”：这些事实必须写进异常，否则失败记录无法还原现场。
        """
        exc.reply_text = raw_text
        exc.reply_sha256 = raw_sha
        exc.reply_source = "upstream_text"
        exc.response_id = result_id
        exc.model_resolved = (model_resolved
                              if isinstance(model_resolved, str) else "")
        exc.request_attempted = transport_entered
        exc.send_observed = "response_received"
        # 走到 _reject 时回复已经完整收到：这是“已发送且已响应”的拒绝，
        # 不能因为结果失败就记成 response_received=false（那会把 responded
        # 误判成 send_unknown，丢失可对账的传输事实）。
        exc.response_received = True
        exc.reasoning_echo_present = echo_present
        exc.reasoning_echo_matched = reasoning_verified
        exc.reasoning_config = dict(reasoning_config)
        try:
            exc.latency_ms = elapsed_ms
        except Exception:  # noqa: BLE001 - 诊断字段不掩盖原始异常
            pass
        if not getattr(exc, "image_delivery", None):
            exc.image_delivery = image_delivery(
                images, payload, failure={"code": str(exc.code)})
        raise exc

    if unexpected:
        _reject(CognitionToolCallError(
            "cognition_unexpected_output_item",
            f"上游返回非良性条目 {unexpected}；已拒绝处理且未执行。"))
    if not identity_ok:
        _reject(CognitionIdentityError(
            "cognition_model_identity_mismatch",
            f"请求模型 {model!r}（允许回显 {', '.join(allowed_echoes)}），"
            f"上游回显 {_safe_detail(model_resolved, 200)!r}；该回复不得被消费。"))
    # 回显缺失不拒绝消费：如实落 `reasoning_evidence.level="request"`，只证明
    # “请求携带钉死档位”，从不冒充上游实际算力已验证。回显存在但不一致才拒绝。
    if echo_present and echoed_effort != resolved_effort:
        _reject(CognitionReasoningError(
            "cognition_reasoning_effort_mismatch",
            f"请求 reasoning.effort={resolved_effort!r}，上游回显 "
            f"{echoed_effort!r}；推理强度被覆盖，该回复不得被消费。"))
    if echo_present and echoed_mode != REASONING_MODE:
        _reject(CognitionReasoningError(
            "cognition_reasoning_mode_mismatch",
            f"请求 reasoning.mode={REASONING_MODE!r}（默认 standard），上游回显 "
            f"{echoed_mode!r}；该回复不得被消费。"))
    if problem:
        _reject(CognitionResponseError(
            "cognition_response_incomplete", problem,
            http_status=int(status or 0),
            error_class=RESPONSE_INCOMPLETE,
            request_id=request_id, trace_id=trace_id,
            response_received=True))
    text_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    try:
        if resolved_mode == "REVIEW":
            parsed = parse_review_output(
                text, expected_criteria=expected_criteria)
        else:
            resolved_type = problem_type or GENERAL_CONSULT_TYPE
            parsed = parse_consult_output(
                text, problem_type=resolved_type,
                needs_comparison=(_current_needs_comparison(resolved_type)
                                  if needs_comparison is None
                                  else needs_comparison))
    except CognitionError as exc:
        _reject(exc)
        raise  # pragma: no cover - _reject 必定抛出
    final_delivery = image_delivery(
        images, payload,
        received=(request_attempted
                  and send_observed == "response_received"
                  and 200 <= int(status or 0) < 300),
        basis=(f"上游接受带图请求并返回成功响应（HTTP {status or 0}"
               f"，response_id={'present' if result_id else 'absent'}）"))
    result = {
        "schema": (REVIEW_SCHEMA if resolved_mode == "REVIEW"
                   else CONSULT_SCHEMA),
        "request_attempted": request_attempted,
        "send_observed": send_observed,
        "mode": resolved_mode,
        "provider": PROVIDER,
        "model": model,
        "model_key": model_key(model),
        "model_resolved": model_resolved,
        "model_alias": MODEL_ALIASES.get(model, ""),
        "reasoning_effort": resolved_effort,
        "reasoning_mode": REASONING_MODE,
        "reasoning_resolved": reasoning_resolved,
        "reasoning_verified": reasoning_verified,
        "zero_tool": True,
        "attempts_count": 1,
        "request_id": request_id,
        "trace_id": trace_id,
        "response_id": result_id,
        "materials_sha256": hashlib.sha256(
            prompt.encode("utf-8")).hexdigest(),
        "prompt_sha256": hashlib.sha256(
            prompt.encode("utf-8")).hexdigest(),
        "images": public_images,
        "image_count": len(public_images),
        "images_sha256": images_digest(images),
        "input_type": "content_blocks" if public_images else "text",
        "image_delivery": final_delivery,
        # 视觉理解是独立事实：带图请求被接受、收到回复都不能证明模型真的看了像素。
        # 这里只记录工具能证明的上限；是否理解需调用方对照原图独立核实。
        "visual_understanding": ({
            "schema": "copilot-visual-understanding/v1",
            "model_reply_present": bool(raw_text),
            "understanding_verified": False,
            "basis": ("上游接受带图请求并返回回复；模型是否基于像素作答需调用方"
                      "对照原图独立核实，本字段不冒充已验证。"),
        } if public_images else {}),
        "visual_evidence_boundaries": (
            visual_evidence_boundaries(images, delivery=final_delivery)
            if public_images else {}),
        "request_sha256": body_sha,
        "reply_text": raw_text,
        "reply_sha256": raw_sha,
        "reply_source": "upstream_text",
        "reply_normalized_sha256": text_sha,
        "reply_chars": len(raw_text),
        # 推理强度证据分层：request（请求参数已验证）/ request+echo（回显一致）。
        "reasoning_evidence": echo_facts,
        # 三个值来自同一份最终序列化字节：configured（调用方）→ resolved
        # （payload）→ serialized（实际 body）；异常直接拒绝发送。
        "reasoning_config": reasoning_config,
        "usage": usage,
        "usage_available": usage_raw is not None,
        "latency_ms": elapsed_ms,
        "completed_at": _now_iso(),
    }
    result.update(parsed)
    return result


def run_sol(materials: str, *, mode: str = "CONSULT", question: str = "",
            candidate: dict | None = None,
            criteria: list[dict] | None = None, context: str = "",
            model: str = "", effort: str | None = None,
            max_output_tokens: int | None = DEFAULT_MAX_OUTPUT_TOKENS,
            timeout: float = DEFAULT_TIMEOUT, transport=None,
            api_key: str | None = None, base_url: str | None = None,
            instructions: str = "", images: list[dict] | None = None,
            problem_type: str = "", journal_hook=None,
            prior_consult: dict | None = None, feedback: str = "",
            review_context: dict | None = None,
            consult_prior_review: dict | None = None,
            goal_replace: str = "") -> dict:
    """发起一次 Copilot 调用（CONSULT 或 REVIEW）；任何异常都显式失败。

    REVIEW 额外要求候选身份、逐项对账的条件清单与**指定主模型**：没有
    `candidate.candidate_sha256` 的最终裁定没有对象；条件清单不合法直接拒绝发送；
    显式选择兜底模型（`gpt-6.2-sol`）不能产生有效裁定；模型回复必须逐字回显候选
    摘要，否则视为审查了别的候选。

    `prior_consult` / `feedback` 是 CONSULT 的可选执行反馈：父 CONSULT 摘要与
    ZCode 的真实执行结果。它们进入请求身份并按无状态增量上下文发送，不建立会话
    状态；父记录无效时 `extract_prior_consult` 已在调用前拒绝。

    `journal_hook` 是可选回调：在真正发送前与收到原始回复后（解析/校验之前）各被
    调用一次，供调用方先把请求状态与原始响应落盘，避免客户端中断后盲重发。
    """
    resolved_mode = normalize_mode(mode)
    # 材料本身先校验：空材料/超限在发送前就拒绝，不能靠拼装后的提示词长度兜底。
    validate_materials(materials, resolved_mode)
    requested = resolve_model(model)
    # 正式调用一律只认指定主模型：显式换模型不是“另一种意见”，而是另一个模型的
    # 结果，不能冒充 Copilot 的判断或裁定。备用模型只允许由兜底路径接管同一次调用。
    if requested != DEFAULT_MODEL:
        raise CognitionUsageError(
            "cognition_model_not_primary",
            f"正式 Copilot 调用必须使用指定主模型 {DEFAULT_MODEL}；本次请求是 "
            f"{requested!r}，未发送。")
    resolved_problem_type = ""
    needs_comparison: bool | None = None
    feedback_sha = ""
    feedback_text = ""
    goal_context: dict = {}
    feedback_binding: dict | None = None
    if resolved_mode == "CONSULT":
        # 判断事项要说清楚：没有明确问题就给出“建议”，等于让模型自己挑题目，
        # 结论无从核对。问题可以来自 --question，也可以是材料里的显式小节。
        question = resolve_consult_question(materials, question)
        if not question:
            raise CognitionUsageError(
                "cognition_question_missing",
                "CONSULT 缺判断事项：用 --question 写明本次要判断什么，或在材料里"
                "加一个「## 本次问题」小节。未发送请求。")
        # 问题类型决定提示词与校验口径：未指定时用通用模式（不按关键词分类）。
        resolved_problem_type = resolve_consult_problem_type(
            problem_type, question, context)
        needs_comparison = _current_needs_comparison(resolved_problem_type)
        prior_review_sha = ""
        if consult_prior_review is not None:
            prior_review_sha = validate_consult_prior_review(
                consult_prior_review,
                str((candidate or {}).get("candidate_sha256") or ""))
        feedback_text = feedback_block(
            prior_consult, feedback, consult_prior_review)
        feedback_sha = feedback_digest(
            prior_consult, feedback, consult_prior_review)
        goal_context = resolve_goal_context(
            context, prior_consult, goal_replace)
        if (prior_consult or str(feedback or "").strip()
                or consult_prior_review is not None
                or str(goal_replace or "").strip()):
            feedback_binding = build_feedback_binding(
                prior_consult, feedback, consult_prior_review, context,
                goal_context)
    elif (prior_consult or str(feedback or "").strip()
          or consult_prior_review is not None
          or str(goal_replace or "").strip()):
        raise CognitionUsageError(
            "cognition_feedback_not_consult",
            "执行反馈/父咨询/关联 REVIEW 上下文/目标替代只用于 CONSULT；"
            "FINAL REVIEW 不接受这些参数，未发送请求。")
    review_context_sha = ""
    expected_criteria: list[str] = []
    if resolved_mode == "REVIEW":
        expected = str((candidate or {}).get("candidate_sha256") or "").strip()
        if not expected:
            raise CognitionUsageError(
                "cognition_candidate_missing",
                "最终裁定必须绑定候选身份（candidate_sha256）；未提供候选，未发送请求。")
        if review_context is not None:
            review_context_sha = validate_review_context(
                review_context, expected)
        criteria = validate_criteria(criteria)
        expected_criteria = list(criteria)
    elif review_context is not None:
        raise CognitionUsageError(
            "cognition_review_context_not_review",
            "上一轮评审上下文只用于 FINAL REVIEW；未发送请求。")
    prompt = build_prompt(materials, mode=resolved_mode, question=question,
                          candidate=candidate, criteria=criteria,
                          context=context, problem_type=resolved_problem_type,
                          needs_comparison=needs_comparison,
                          feedback=feedback_text,
                          review_context=review_context,
                          goal_context=str(goal_context.get("goal_context") or ""),
                          goal_context_source=str(
                              goal_context.get("goal_context_source") or ""),
                          goal_context_history=goal_context.get(
                              "goal_context_history"),
                          goal_increment=str(
                              goal_context.get("goal_increment") or ""),
                          goal_increment_history=goal_context.get(
                              "goal_increment_history"),
                          goal_increment_pending=bool(
                              goal_context.get("goal_increment_pending")))
    attempts: list[dict] = []
    fallback_chain = fallback_models(requested)
    model_attempts = [requested, *fallback_chain]
    primary_effort = validate_effort(
        effort if effort is not None else effort_for_model(requested),
        model=requested)
    call_started = time.monotonic()
    result = None
    success_index = 0
    last_reason = ""
    for attempt_index, attempt_model in enumerate(model_attempts):
        attempt_effort = (primary_effort if attempt_index == 0
                          else effort_for_model(attempt_model))
        try:
            result = _attempt(attempt_model, prompt, mode=resolved_mode,
                              images=images, timeout=timeout,
                              transport=transport, api_key=api_key,
                              base_url=base_url, instructions=instructions,
                              max_output_tokens=max_output_tokens,
                              effort=attempt_effort,
                              expected_criteria=expected_criteria,
                              problem_type=resolved_problem_type,
                              needs_comparison=needs_comparison,
                              journal_hook=journal_hook)
        except CognitionError as exc:
            decision = fallback_decision(exc)
            reason = str(decision.get("reason") or "")
            facts = _attempt_facts(
                exc, attempt_model, attempt_index=attempt_index + 1,
                fallback_tier=attempt_index, reasoning_effort=attempt_effort,
                fallback_reason=last_reason,
                fallback_decision_facts={"allow": bool(decision.get("allow")),
                                         "reason": reason})
            attempts.append(facts)
            has_next = attempt_index + 1 < len(model_attempts)
            if not has_next or not decision.get("allow"):
                exc.attempts = attempts
                exc.fallback_allowed = bool(attempt_index > 0)
                exc.fallback_reason = reason
                exc.fallback_tier = attempt_index
                raise
            last_reason = reason
            continue
        success_index = attempt_index
        break
    fallback_used = success_index > 0
    result["fallback_used"] = fallback_used
    result["fallback_reason"] = last_reason if fallback_used else ""
    result["fallback_tier"] = success_index
    result["fallback_model"] = result["model"] if fallback_used else ""
    result["materials_sha256"] = hashlib.sha256(
        materials.encode("utf-8")).hexdigest()
    attempts.append({
        "attempt_index": success_index + 1,
        "fallback_tier": success_index,
        "model": result["model"],
        "model_alias": str(result.get("model_alias") or ""),
        "ok": True,
        "response_id": result["response_id"],
        "latency_ms": result["latency_ms"],
        "request_attempted": result["request_attempted"],
        "send_observed": result["send_observed"],
        "model_resolved": str(result.get("model_resolved") or ""),
        "reply_sha256": str(result.get("reply_sha256") or ""),
        "reply_source": str(result.get("reply_source") or ""),
        "reply_chars": len(str(result.get("reply_text") or "")),
        "reasoning_effort": str(result.get("reasoning_effort") or ""),
        "fallback_reason": str(result.get("fallback_reason") or ""),
        "reasoning_config": result.get("reasoning_config"),
    })
    result["requested_model"] = requested
    result["requested_effort"] = effort_for_model(requested)
    result["actual_model"] = str(result.get("model_resolved") or "")
    result["model_attempt_order"] = [str(item.get("model") or "")
                                    for item in attempts]
    result["configured_fallback_models"] = list(fallback_chain)
    result["ok"] = True
    result["attempts"] = attempts
    result["attempts_count"] = len(attempts)
    result["total_latency_ms"] = int((time.monotonic() - call_started) * 1000)
    result["schema_version"] = SCHEMA_VERSION
    result["prompt_sha256"] = prompt_digest(prompt)
    if resolved_mode == "CONSULT":
        # 本次按哪个问题类型校验/提示词，写进记录：verify 重放原文时用同一类型。
        # `needs_comparison` 同理——它决定架构类是否要求备选；旧记录没有该字段，
        # 重放时按 True（严格）处理，历史口径不变。
        result["problem_type"] = resolved_problem_type
        result["needs_comparison"] = bool(needs_comparison)
        # 保存判定依据原文（不在指纹输入内，指纹仍按原字段重算）：verify 用它与
        # question/context 摘要交叉核对后重算比较意图，而不是只采信派生布尔值。
        result["question_text"] = question
        result["context_text"] = str(context or "")
        # V12.0.0：稳定目标/有效约束与当前增量分离；有父记录时默认继承经核验
        # 锚点，普通 --context 只作本轮增量，只有显式 --goal-replace 才替代并
        # 把旧锚点保留为有来源历史，避免局部背景静默覆盖原授权边界。
        if goal_context:
            goal_anchor = str(goal_context.get("goal_context") or "")
            result["goal_context"] = goal_anchor
            result["goal_context_source"] = str(
                goal_context.get("goal_context_source") or "")
            result["goal_context_sha256"] = _sha256_text(goal_anchor)
            increment = str(goal_context.get("goal_increment") or "")
            if increment:
                result["goal_increment"] = increment
                result["goal_increment_sha256"] = _sha256_text(increment)
            increment_history = _goal_increment_history_copy(
                goal_context.get("goal_increment_history"))
            if increment_history:
                result["goal_increment_history"] = increment_history
            result["goal_increment_pending"] = bool(
                increment or increment_history)
            if goal_context.get("goal_context_history"):
                result["goal_context_history"] = _goal_history_copy(
                    goal_context.get("goal_context_history"))
            if goal_context.get("goal_context_source_ref"):
                result["goal_context_source_ref"] = _goal_source_ref_copy(
                    goal_context.get("goal_context_source_ref"))
            if goal_context.get("goal_replace_text"):
                result["goal_replace_text"] = str(
                    goal_context.get("goal_replace_text") or "")
    if resolved_mode == "REVIEW":
        expected = str((candidate or {}).get("candidate_sha256") or "").strip()
        echo = str(result.get("candidate_sha256_echo") or "").strip()
        if echo != expected:
            # 回显不符说明它审的是别的候选；已收到的原文仍要保全，供失败记录对账。
            exc = CognitionResponseError(
                "cognition_candidate_binding_mismatch",
                f"请求候选 {expected!r}，回复回显 {echo!r}；该裁定不得被消费。")
            exc.reply_text = str(result.get("reply_text") or "")
            exc.reply_sha256 = str(result.get("reply_sha256") or "")
            exc.response_id = str(result.get("response_id") or "")
            exc.model_resolved = str(result.get("model_resolved") or "")
            # 异常在 attempts 组装之后抛出：必须把逐尝试事实一起带走，否则失败
            # 记录既看不到已收到的原文，也无法据尝试列表推导兜底状态。
            exc.attempts = attempts
            exc.fallback_allowed = bool(result.get("fallback_used"))
            exc.fallback_reason = str(result.get("fallback_reason") or "")
            raise exc
        result["candidate"] = candidate
        result["candidate_sha256"] = expected
        # 保存原请求清单：事后复核要以“当时的条件”重放原文，而不是只比存储字段。
        # owner/check/evidence 一并保存：工具核销与调用方状态必须能按原请求重算。
        result["criteria_requested"] = [
            {key: item[key] for key in
             ("id", "text", "status", "owner", "check", "evidence")
             if item.get(key)}
            for item in criteria or []]
        if review_context is not None:
            result["review_context"] = review_context
    elif candidate:
        result["candidate"] = candidate
        result["candidate_sha256"] = str(
            candidate.get("candidate_sha256") or "")
    # 身份比较两边都按同一口径裁剪：`_attempt` 已 strip 后接受回显，这里不能因为
    # 尾随空白的差异把同一次调用判成“身份不符”，也不能反过来放宽。V11.14.0 起
    # 授权备用模型（fallback）也是正式认知来源；身份核实通过即可消费，但仍如实
    # 保留 requested/actual/fallback_used，绝不冒充主模型。
    identity_valid, _identity_problems = authorized_model_identity(
        result.get("requested_model"), result.get("actual_model"),
        result.get("fallback_used"), attempts)
    response_valid = bool(
        result.get("ok") and _text(result.get("reply_text"))
        and str(result.get("reply_sha256") or "")
        and identity_valid)
    result["identity_valid"] = identity_valid
    result["response_valid"] = response_valid
    if resolved_mode == "REVIEW":
        # 候选回显在上面的分支已核对；身份也就绪。工具核销类条件在这里按工具事实
        # 落定，调用方状态类条件以调用方为准，模型自报状态只留痕。
        apply_criteria_ownership(
            result, criteria, identity_valid=identity_valid,
            candidate_echo_ok=True, candidate_drift=False,
            fallback_used=bool(result.get("fallback_used")))
    # 中性身份块：新记录统一写 `model_identity`，不再把任何模型的结果称作 SOL 角色；
    # 历史记录里的 `SOL_IDENTITY` 概念按旧名继续可读（见 record_problem）。
    result["model_identity"] = {
        "requested_model": _text(result.get("requested_model")),
        "actual_model": _text(result.get("actual_model")),
        "fallback_used": bool(result.get("fallback_used")),
        "identity_valid": identity_valid,
        "response_valid": response_valid,
        "reply_sha256": str(result.get("reply_sha256") or ""),
    }
    binding_problems = list(result.get("criteria_problems") or [])
    if _text(result.get("requested_model")) != DEFAULT_MODEL:
        binding_problems.append("model-not-primary")
    result["binding_problems"] = binding_problems
    # 只有 REVIEW 产生“裁定”；CONSULT 是建议，没有裁定有效性可言。
    result["ruling_valid"] = bool(
        resolved_mode == "REVIEW" and identity_valid and response_valid
        and result.get("verdict") in VERDICTS
        and not binding_problems)
    # 保存输入摘要并据此算请求指纹：事后复核能从记录本身重算，而不是只能采信
    # 记录里写着的 request_key。
    if resolved_mode == "CONSULT" and (
            prior_consult or str(feedback or "").strip()
            or consult_prior_review is not None
            or str(goal_replace or "").strip()):
        # 反馈关联只留可核对的摘要与组件绑定：父记录/关联 REVIEW 身份、反馈摘要、
        # 目标锚点来源。父记录正文与执行反馈原文已经进入本次请求，关联 REVIEW 的
        # 规范投影单独保存；组件摘要纳入请求身份，事后可从保存部分组成重算核对。
        result["feedback"] = {
            "sha256": feedback_sha,
            **feedback_stats(prior_consult, feedback, consult_prior_review),
            "feedback_text_sha256": _sha256_text(feedback),
            "prior_request_key": str((prior_consult or {}).get("request_key") or ""),
            "prior_reply_sha256": str(
                (prior_consult or {}).get("reply_sha256") or ""),
            "prior_model": str((prior_consult or {}).get("actual_model") or ""),
            "has_execution_feedback": bool(str(feedback or "").strip()),
            "has_prior_consult": prior_consult is not None,
            "has_prior_review": consult_prior_review is not None,
            "prior_review_request_key": str(
                ((consult_prior_review or {}).get("source") or {})
                .get("request_key") or ""),
            "prior_review_sha256": prior_review_sha,
            "binding_sha256": str(
                (feedback_binding or {}).get("sha256") or ""),
        }
        if consult_prior_review is not None:
            result["consult_prior_review"] = consult_prior_review
        if feedback_binding is not None:
            result["feedback_binding"] = feedback_binding
    result["request_inputs"] = request_input_facts(
        mode=resolved_mode,
        materials_sha256=result["materials_sha256"],
        candidate_sha256=str(result.get("candidate_sha256") or ""),
        model=requested,
        images_sha256=str(result.get("images_sha256") or ""),
        context=context, question=question, criteria=criteria,
        # 只有显式指定类型才进入指纹：auto 由问题文本确定，已隐含在问题摘要里；
        # 历史记录没有该字段，指纹仍需按原八项重算。执行反馈同理：只有提供时才
        # 进入指纹，历史记录与普通 CONSULT 保持原指纹。
        problem_type=problem_type, feedback_sha256=feedback_sha,
        reasoning_effort=effort_for_model(requested),
        review_context_sha256=review_context_sha,
        feedback_binding_sha256=str(
            (feedback_binding or {}).get("sha256") or ""))
    result["request_key"] = request_key_from_inputs(result["request_inputs"])
    result.update(runtime_provenance())
    return result


def run_consult(materials: str, **kwargs) -> dict:
    """一次 Copilot CONSULT（工程现场技术咨询）。"""
    return run_sol(materials, mode="CONSULT", **kwargs)


def run_review(materials: str, **kwargs) -> dict:
    """一次 Copilot FINAL REVIEW（最终独立评审）。"""
    return run_sol(materials, mode="REVIEW", **kwargs)


# ── 记录核验（不发送请求；只读判定） ───────────────────────────────────────
RECORD_FIELDS = ("schema_version", "mode", "requested_model", "actual_model",
                 "fallback_used", "reply_sha256", "reply_text")


def _version_tuple(value: str) -> tuple[int, ...]:
    """把 "11.3.0" 解析成 (11, 3, 0)；无法解析时返回空元组。"""
    parts = re.findall(r"\d+", str(value or ""))
    return tuple(int(part) for part in parts[:3])


# 主模型切换点：记录按自身 `copilot_version` 选择“当时的主模型”，历史记录不因
# 默认模型升级而被判成非主模型；版本缺失时口径未知，三种已登记主模型都接受。
# 只做读取兼容，不产生新的有效裁定，也不放宽身份/兜底检查。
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

def _record_is_typed(record: dict) -> bool:
    """记录是否属于类型化契约（v11.3.0 起）。

    不能只看 ``problem_type``：新记录被截断时该字段也会丢。版本 ≥ 11.3.0 或请求
    指纹里带类型，都说明它本应带可核对原文；真正的历史记录（11.2.x）没有这些
    字段，仍按存储值重放。
    """
    if _version_tuple(record.get("copilot_version"))[:2] >= (11, 3):
        return True
    if record.get("problem_type"):
        return True
    inputs = record.get("request_inputs")
    return isinstance(inputs, dict) and bool(inputs.get("problem_type"))


def consult_result_validity(record: object) -> dict:
    """无副作用的 CONSULT 正式可消费性判定（身份/响应/备用授权/适用绑定）。

    终端、Markdown、复用与首次 PARTIAL 绑定使用同一判定；fallback_used 只是
    发生事实，只有通过授权主/备用身份与版本契约核验的结果才能声称授权备用
    成功接管。历史记录按当时契约读取，新记录缺少身份/响应字段按未知无效处理。
    """
    result = {
        "valid": False,
        "reasons": [],
        "problems": [],
        "authorized_fallback_success": False,
    }
    if not isinstance(record, dict):
        result["reasons"] = ["记录不是对象"]
        result["problems"] = ["record-not-object"]
        return result
    problems: list[str] = []
    reasons: list[str] = []
    mode = str(record.get("mode") or "").strip().upper()
    if mode and mode != "CONSULT":
        problems.append(f"mode-not-consult:{mode}")
        reasons.append("模式不是 CONSULT")
    if record.get("ok") is False:
        problems.append("call-failed")
        reasons.append("调用失败")
    version = _version_tuple(record.get("copilot_version"))
    requested = _text(record.get("requested_model"))
    actual = _text(record.get("actual_model"))
    fallback_value = record.get("fallback_used")
    new_contract = (
        (version and version >= (11, 14, 0))
        or ("response_valid" in record and not version))
    attempts = record.get("attempts") if isinstance(
        record.get("attempts"), list) else None
    authorized = False
    if new_contract:
        if "identity_valid" not in record:
            problems.append("identity-validity-missing")
            reasons.append("身份有效性缺失")
        elif record.get("identity_valid") is not True:
            problems.append("identity-invalid")
            reasons.append("模型身份不符")
        if "response_valid" not in record:
            problems.append("response-validity-missing")
            reasons.append("响应有效性缺失")
        elif record.get("response_valid") is not True:
            problems.append("response-invalid")
            reasons.append("响应无效")
        authorized, identity_problems = authorized_model_identity(
            requested, actual, fallback_value, attempts,
            record_version=record.get("copilot_version"))
        if not authorized:
            problems.extend(identity_problems or ["identity-not-authorized"])
            reasons.append("模型身份或授权备用校验失败")
        if fallback_value is True and not (
                authorized
                and record.get("identity_valid") is True
                and record.get("response_valid") is True):
            problems.append("fallback-not-authorized")
            reasons.append("未授权备用接管")
        identity_ok = bool(authorized and record.get("identity_valid") is True)
        response_ok = record.get("response_valid") is True
    else:
        # 历史记录（response_valid 引入前）：只接受主模型直接结果，fallback
        # 必须显式为 false；旧版缺字段时按当时条款读取。
        fallback_forbidden = fallback_value is not False
        if fallback_forbidden:
            problems.append("legacy-fallback-not-allowed")
            reasons.append("历史契约不允许备用接管")
        if not requested or not actual or requested != actual:
            problems.append("model-identity-mismatch")
            reasons.append("模型身份不符")
        if "identity_valid" in record and record.get("identity_valid") is not True:
            problems.append("identity-invalid")
            reasons.append("模型身份不符")
        if "response_valid" in record and record.get("response_valid") is not True:
            problems.append("response-invalid")
            reasons.append("响应无效")
        if record.get("fallback_used") is True:
            if "授权备用" not in "".join(reasons):
                problems.append("fallback-not-authorized")
                reasons.append("未授权备用接管")
        identity_ok = bool(not fallback_forbidden and requested
                           and requested == actual
                           and record.get("identity_valid") is not False)
        response_ok = record.get("response_valid") is not False
    binding = [str(item) for item in record.get("binding_problems") or []
               if str(item)]
    if binding:
        problems.extend(f"binding:{item}" for item in binding)
        reasons.append("绑定问题:" + ",".join(binding[:3]))
    if record.get("candidate_drift"):
        problems.append("candidate-drift")
        reasons.append("候选漂移")
    # F1（V12 定向复审）：正式可消费性只接受完整、可重放的完成记录，不再为
    # 最小测试对象保留宽松路径。缺少请求身份/回复摘要/原文本身就是无效完成
    # 记录；无论是否已有身份问题，都统一重放正式记录核验，防止被篡改的派生
    # 结果或缺失字段在终端/Markdown/复用/首次 PARTIAL 成功状态中被当作有效建议。
    if not isinstance(record.get("request_key"), str) or not \
            str(record.get("request_key") or "").strip():
        if "request-key-missing" not in problems:
            problems.append("request-key-missing")
            reasons.append("缺少请求身份 request_key")
    if not isinstance(record.get("reply_sha256"), str) or not \
            str(record.get("reply_sha256") or "").strip():
        if "reply-sha256-missing" not in problems:
            problems.append("reply-sha256-missing")
            reasons.append("缺少回复摘要 reply_sha256")
    reply_text_value = record.get("reply_text")
    if not isinstance(reply_text_value, str) or not reply_text_value.strip():
        if "reply-text-missing" not in problems:
            problems.append("reply-text-missing")
            reasons.append("缺少原始回复 reply_text")
    try:
        record_problems = record_problem(record)
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        record_problems = [f"record-verification-error:{type(exc).__name__}"]
    if record_problems:
        for item in record_problems:
            if item not in problems:
                problems.append(item)
        reasons.append("记录核验未通过：" + ",".join(record_problems[:3]))
    valid = bool(identity_ok and response_ok and not problems)
    if not valid and not reasons:
        reasons.append("未通过有效性校验")
    result.update({
        "valid": valid,
        "reasons": reasons,
        "problems": problems,
        "authorized_fallback_success": bool(
            valid and fallback_value is True and authorized
            and record.get("identity_valid") is True
            and record.get("response_valid") is True),
    })
    return result


def record_problem(record: dict, *, candidate: dict | None = None,
                   materials: str | None = None) -> list[str]:
    """检查一条调用记录能否作为有效 Copilot 结果；返回问题列表（空表示有效）。

    只做确定性核对：模型身份、fallback、原始结果完整性、候选与材料是否仍与记录
    一致。它不重新判断工程质量，也不把记录升级成通过。
    """
    problems: list[str] = []
    if not isinstance(record, dict):
        return ["record-not-object"]
    mode = str(record.get("mode") or "").strip().upper()
    if mode not in CALL_MODES:
        problems.append(f"mode-invalid:{mode or '(missing)'}")
    # V11.14.0 新记录显式带 response_valid；它也是新旧有效性口径的版本标记。
    # 历史记录（版本 < 11.14.0 或没有 response_valid）继续按当时的口径复核，
    # 不改写原文件。
    record_version = _version_tuple(record.get("copilot_version"))
    new_validity = ("response_valid" in record
                    and (not record_version
                         or record_version >= (11, 14, 0)))
    if (mode in CALL_MODES and record_version >= (11, 14, 0)
            and "response_valid" not in record):
        problems.append("response-validity-missing")
    requested = str(record.get("requested_model") or "").strip()
    actual = str(record.get("actual_model") or "").strip()
    attempts_value = record.get("attempts")
    attempts_rows = attempts_value if isinstance(attempts_value, list) else None
    identity_authorized = False
    if "fallback_used" not in record:
        problems.append("fallback-flag-missing")
        fallback_value = None
    else:
        fallback_value = record.get("fallback_used")
        if not isinstance(fallback_value, bool):
            problems.append("fallback-flag-invalid")
    if new_validity:
        if not requested or not actual:
            problems.append("model-identity-missing")
        elif isinstance(fallback_value, bool):
            identity_authorized, identity_problems = authorized_model_identity(
                requested, actual, fallback_value, attempts_rows,
                record_version=record.get("copilot_version"))
            problems.extend(identity_problems)
    else:
        if not requested or not actual:
            problems.append("model-identity-missing")
        elif requested != actual:
            problems.append(f"model-identity-mismatch:{requested}!={actual}")
        # 旧口径：fallback 必须是显式布尔 false。
        if "fallback_used" in record and record.get("fallback_used") is not False:
            problems.append("fallback-used:not-a-primary-model-result")
        identity_authorized = bool(
            requested and requested == actual
            and record.get("fallback_used") is False)
    problems.extend(primary_model_problems(record, requested))
    # O10：运行来源（可选；历史记录没有该字段仍可复核；有该字段则必须合法）。
    if "runtime_source" in record or "runtime_script_sha256" in record:
        runtime_source = str(record.get("runtime_source") or "")
        runtime_sha = str(record.get("runtime_script_sha256") or "")
        if runtime_source not in RUNTIME_SOURCES:
            problems.append(f"runtime-source-invalid:{runtime_source or '(missing)'}")
        if not re.fullmatch(r"[0-9a-f]{64}", runtime_sha):
            problems.append("runtime-script-sha256-invalid")
        if "runtime_script" in record:
            script_name = str(record.get("runtime_script") or "")
            if not script_name or os.path.basename(script_name) != script_name:
                problems.append("runtime-script-name-invalid")
    # 新记录带中性 `model_identity`；它可以被核对但不能自说自话。历史记录的
    # `sol_identity` 只按旧名读取，不因字段名变化被判无效。
    identity = record.get("model_identity")
    if identity is not None:
        if not isinstance(identity, dict):
            problems.append("model-identity-field-invalid")
        else:
            for key in ("requested_model", "actual_model", "fallback_used",
                        "identity_valid", "response_valid", "reply_sha256"):
                if key in identity and identity[key] != record.get(key):
                    problems.append(f"model-identity-field-mismatch:{key}")
    legacy_identity = record.get("sol_identity")
    if legacy_identity is not None and not isinstance(legacy_identity, dict):
        problems.append("legacy-sol-identity-invalid")
    # 推理强度/模式也必须能从记录本身复核。两种可接受形态：
    # ① 新记录带 `reasoning_evidence.level="request"`：出站请求显式 high 且绑定
    #    request_sha256，上游未回显——只能声称“请求参数已验证”；
    # ② 有上游回显：effort/mode 必须与固定参数一致。
    # 旧记录既无 evidence 也无回显时仍按原口径拒绝，历史有效性不变。
    effort_model = actual or requested
    expected_effort = (record_expected_effort(record, effort_model)
                       if effort_model else LEGACY_REASONING_EFFORT)
    if expected_effort and str(record.get("reasoning_effort") or "") != expected_effort:
        problems.append("reasoning-effort-mismatch")
    reason_echo = record.get("reasoning_resolved")
    echo_effort = (_text(reason_echo.get("effort")).lower()
                   if isinstance(reason_echo, dict) else "")
    evidence = record.get("reasoning_evidence")
    evidence_level = (str(evidence.get("level") or "")
                      if isinstance(evidence, dict) else "")
    if isinstance(evidence, dict):
        # 不得把回显（或 reasoning tokens）升级成“上游实际算力已独立验证”。
        if evidence.get("actual_effort_independently_verified") is not False:
            problems.append("reasoning-independent-claim-invalid")
        if expected_effort and str(evidence.get("requested_effort") or "") != expected_effort:
            problems.append("reasoning-evidence-effort-mismatch")
        request_sha = str(evidence.get("request_sha256") or "")
        if not request_sha:
            problems.append("reasoning-evidence-unbound")
        elif request_sha != str(record.get("request_sha256") or ""):
            problems.append("reasoning-evidence-not-bound-to-request")
    # 新记录的请求身份必须带 reasoning_effort（历史记录没有该字段，原指纹不变）；
    # 带该字段时必须与该版本/请求模型应有的档位一致，避免伪造或错配。
    stored_inputs = record.get("request_inputs")
    if isinstance(stored_inputs, dict):
        input_effort = str(stored_inputs.get("reasoning_effort") or "").strip().lower()
        input_model = str(stored_inputs.get("model") or requested or "").strip()
        if input_effort:
            try:
                input_expected = record_expected_effort(record, input_model)
            except CognitionUsageError:
                input_expected = ""
            if input_expected and input_effort != input_expected:
                problems.append("request-input-reasoning-effort-mismatch")
        elif record_version >= EFFORT_CHANGE_VERSION:
            problems.append("request-input-reasoning-effort-missing")
    if echo_effort:
        if expected_effort and echo_effort != expected_effort:
            problems.append("reasoning-echo-effort-mismatch")
        if _text(reason_echo.get("mode")).lower() != REASONING_MODE:
            problems.append("reasoning-echo-mode-mismatch")
        if isinstance(evidence, dict) and evidence_level != "request+echo":
            problems.append("reasoning-evidence-level-mismatch")
    elif isinstance(evidence, dict) and evidence_level == "request":
        # 显式声明的“仅请求参数已验证”可以消费；这不是上游验证。
        pass
    else:
        problems.append("reasoning-echo-missing")
    reply_text = record.get("reply_text")
    raw_digest = ""
    if not isinstance(reply_text, str) or not reply_text.strip():
        problems.append("raw-reply-missing")
    else:
        raw_digest = hashlib.sha256(reply_text.encode("utf-8")).hexdigest()
        if raw_digest != str(record.get("reply_sha256") or ""):
            problems.append("raw-reply-digest-mismatch")
    if mode == "REVIEW":
        # 旧记录把 PARTIAL 写成 continue：读取时归一，不回写记录、不改写原文，
        # 因此历史记录仍可照常复核。
        verdict = normalize_verdict(record.get("verdict"))
        if not verdict:
            problems.append(
                "verdict-invalid:"
                f"{str(record.get('verdict') or '').strip().lower() or '(missing)'}")
        if not record.get("candidate_sha256"):
            problems.append("candidate-missing")
        if str(record.get("candidate_sha256_echo") or "") != \
                str(record.get("candidate_sha256") or ""):
            problems.append("candidate-echo-mismatch")
        # 原请求条件清单是回放的唯一依据：没有它就无法证明“当时的条件”与存储
        # 结论一致，这样的记录不能标记为可复核。
        requested_rows = [item for item in record.get("criteria_requested") or []
                          if isinstance(item, dict)]
        requested_ids = [str(item.get("id") or "") for item in requested_rows
                         if item.get("id")]
        if not requested_rows or not requested_ids:
            problems.append("criteria-request-missing")
        stored_problems = [str(item) for item in record.get("criteria_problems") or []]
        problems.extend(f"criteria:{item}" for item in stored_problems)
        # 输入指纹必须能在记录内部重算，并与存储字段交叉一致；条件摘要要覆盖
        # 存下来的原请求清单，而不是任意一份清单。
        inputs = record.get("request_inputs")
        if not isinstance(inputs, dict) or not inputs:
            problems.append("request-fingerprint-missing")
        else:
            if request_key_from_inputs(inputs) != str(record.get("request_key") or ""):
                problems.append("request-key-not-recomputed")
            for key, value in (("mode", mode),
                               ("materials_sha256", record.get("materials_sha256")),
                               ("candidate_sha256", record.get("candidate_sha256")),
                               ("model", record.get("requested_model")),
                               ("images_sha256", record.get("images_sha256"))):
                got = str(inputs.get(key) or "")
                want = str(value or "")
                if key == "mode":
                    got, want = normalize_mode(got), normalize_mode(want)
                if got != want:
                    problems.append(f"request-input-mismatch:{key}")
            if requested_rows and str(inputs.get("criteria_sha256") or "") != \
                    criteria_identity(requested_rows):
                problems.append("criteria-request-not-fingerprinted")
        # 可选增量上下文：有则必须结构/摘要/候选匹配，并与请求指纹一致；
        # 历史记录没有该字段时不做任何要求。
        stored_context = record.get("review_context")
        input_context_sha = (str(inputs.get("review_context_sha256") or "")
                             if isinstance(inputs, dict) else "")
        if stored_context is not None or input_context_sha:
            if not isinstance(stored_context, dict) or \
                    stored_context.get("schema") != REVIEW_CONTEXT_SCHEMA:
                problems.append("review-context-invalid")
            else:
                stored_sha = str(stored_context.get("sha256") or "")
                if not stored_sha or stored_sha != review_context_digest(
                        stored_context):
                    problems.append("review-context-digest-mismatch")
                if str(stored_context.get("current_candidate_sha256") or "") \
                        != str(record.get("candidate_sha256") or ""):
                    problems.append("review-context-candidate-mismatch")
                if not input_context_sha or input_context_sha != stored_sha:
                    problems.append("review-context-not-fingerprinted")
        replayed_problems: list[str] | None = None
        # 存储的裁定必须来自存储的原文，而且必须是对**原请求条件清单**的回复：
        # 用记录里的 criteria_requested 重放；重放得到的绑定问题还要和记录逐条
        # 对账，不能直接采信记录里写的 criteria_problems。
        if raw_digest:
            identity_ok_early = bool(identity_authorized)
            try:
                reparsed = parse_review_output(
                    reply_text, expected_criteria=requested_rows or None)
            except CognitionError as exc:
                problems.append(
                    f"reply-not-parseable:{str(getattr(exc, 'code', '') or exc)}")
                reparsed = None
            if reparsed is not None:
                parsed_echo = str(reparsed.get("candidate_sha256_echo") or "")
                # 条件归属必须在重放阶段按同一规则重新落定，否则“记录里工具核销
                # 为 met”无法从原文与工具事实复算出来。
                apply_criteria_ownership(
                    reparsed, requested_rows,
                    identity_valid=identity_ok_early,
                    candidate_echo_ok=(parsed_echo
                                       == str(record.get("candidate_sha256") or "")),
                    candidate_drift=bool(record.get("candidate_drift")),
                    fallback_used=(bool(record.get("fallback_used"))
                                   if new_validity else None))
                if reparsed["verdict"] != verdict:
                    problems.append("verdict-not-derived-from-reply")
                recorded_rows = [item for item in record.get("criteria") or []
                                 if isinstance(item, dict)]
                # 新记录保存了归属与模型自报状态；历史记录只有 id/status/evidence，
                # 按旧三元组逐字比较。
                extended = any("owner" in item for item in recorded_rows)
                if extended:
                    recorded = [(str(item.get("id") or ""),
                                 str(item.get("status") or ""),
                                 str(item.get("evidence") or ""),
                                 str(item.get("owner") or ""),
                                 str(item.get("check") or ""),
                                 str(item.get("model_status") or ""))
                                for item in recorded_rows]
                    replayed = [(row["id"], row["status"], row["evidence"],
                                 row.get("owner", ""), row.get("check", ""),
                                 row.get("model_status", ""))
                                for row in reparsed["criteria"]]
                else:
                    recorded = [(str(item.get("id") or ""),
                                 str(item.get("status") or ""),
                                 str(item.get("evidence") or ""))
                                for item in recorded_rows]
                    replayed = [(row["id"], row["status"], row["evidence"])
                                for row in reparsed["criteria"]]
                if recorded != replayed:
                    # 只比 id 不够：同一 id 被改写状态或依据，就等于改写了结论。
                    problems.append("criteria-not-derived-from-reply")
                if "history" in record and [
                        (str(item.get("id") or ""),
                         str(item.get("status") or ""),
                         str(item.get("basis") or ""))
                        for item in record.get("history") or []
                        if isinstance(item, dict)] != [
                        (item["id"], item["status"], item["basis"])
                        for item in reparsed.get("history") or []]:
                    problems.append("history-not-derived-from-reply")
                for optional_key, problem_code in (
                        ("root_cause_analysis",
                         "root-cause-not-derived-from-reply"),
                        ("next_step", "next-step-not-derived-from-reply")):
                    if optional_key in record and record.get(optional_key) != \
                            reparsed.get(optional_key):
                        problems.append(problem_code)
                # 记录里的主要结果字段必须来自原文；否则篡改摘要/findings/建议后
                # 仍能通过核验并进入后续复用（CONSULT 参考、终端消费）。
                # 现行契约要求字段存在；只有明确早于字段引入版本的旧记录才允许
                # 对应字段缺省。字段别名不得以未参与对账的副本覆盖已核验字段。
                recorded_version = _version_tuple(
                    record.get("copilot_version"))
                legacy_v1_schema = (
                    str(record.get("schema") or "")
                    == "copilot-sol-final-review/v1")
                trust_version = (recorded_version
                                 if recorded_version else (12, 0, 0))
                if "review_scope" in record:
                    alias_scope = record.get("review_scope")
                    if not isinstance(alias_scope, list) or alias_scope != \
                            reparsed.get("scope"):
                        problems.append("review-scope-alias-conflict")

                def _comparable_findings(items, *, recorded_side):
                    # 旧版本记录没有当时尚未引入的派生字段（kind 自 v11.10.0、
                    # scope 自 v11.19.0）；重放会补齐默认值。仅在记录版本明确
                    # 早于引入版本（或 v1 合同）时对重放侧做兼容投影；新版本
                    # 记录仍要求逐键一致，避免篡改。
                    if recorded_side or not isinstance(items, list):
                        return items
                    out = []
                    for item in items:
                        if not isinstance(item, dict):
                            out.append(item)
                            continue
                        projected = dict(item)
                        if "kind" in projected and (
                                legacy_v1_schema or (
                                    recorded_version
                                    and recorded_version < (11, 10))):
                            projected.pop("kind", None)
                        if "scope" in projected and (
                                legacy_v1_schema or (
                                    recorded_version
                                    and recorded_version < (11, 19))):
                            projected.pop("scope", None)
                        out.append(projected)
                    return out

                reparsed_v2 = "must_fix" in reparsed
                if reparsed_v2:
                    required_fields = [
                        "summary", "scope", "findings", "history", "must_fix",
                        "next_actions", "not_verified", "unverified",
                        "recommendations", "residual_risks",
                        "materials_reviewed"]
                    if trust_version < (11, 12):
                        required_fields.remove("history")
                else:
                    required_fields = [
                        "summary", "scope", "findings", "next_actions",
                        "unverified", "residual_risks", "materials_reviewed"]
                for field_name in required_fields:
                    if field_name not in record:
                        problems.append(
                            f"review-field-missing:{field_name}")
                optional_replay_fields = []
                for optional_name in ("root_cause_analysis", "next_step"):
                    if optional_name in reparsed and trust_version >= (11, 19):
                        optional_replay_fields.append(optional_name)
                for field_name in optional_replay_fields:
                    if field_name not in record:
                        problems.append(
                            f"review-field-missing:{field_name}")
                replay_fields = list(dict.fromkeys([
                    "summary", "scope", "findings", "history", "must_fix",
                    "next_actions", "not_verified", "unverified",
                    "recommendations", "residual_risks", "materials_reviewed",
                    "root_cause_analysis", "next_step",
                    *optional_replay_fields]))
                for field_name in replay_fields:
                    if field_name not in record or field_name not in reparsed:
                        continue
                    recorded_value = record.get(field_name)
                    replayed_value = reparsed.get(field_name)
                    if field_name == "findings":
                        recorded_value = _comparable_findings(
                            recorded_value, recorded_side=True)
                        replayed_value = _comparable_findings(
                            replayed_value, recorded_side=False)
                    if recorded_value != replayed_value:
                        code = {
                            "summary": "summary-not-derived-from-reply",
                            "scope": "review-scope-not-derived-from-reply",
                            "findings": "findings-not-derived-from-reply",
                            "history": "history-not-derived-from-reply",
                            "must_fix": "must-fix-not-derived-from-reply",
                            "next_actions": "must-fix-not-derived-from-reply",
                            "not_verified": "not-verified-not-derived-from-reply",
                            "unverified": "not-verified-not-derived-from-reply",
                            "recommendations":
                                "recommendations-not-derived-from-reply",
                            "residual_risks":
                                "residual-risks-not-derived-from-reply",
                            "materials_reviewed":
                                "materials-reviewed-not-derived-from-reply",
                            "root_cause_analysis":
                                "root-cause-not-derived-from-reply",
                            "next_step":
                                "next-step-not-derived-from-reply",
                        }[field_name]
                        if code not in problems:
                            problems.append(code)
                replayed_problems = [str(item)
                                     for item in reparsed["criteria_problems"]]
                if replayed_problems != stored_problems:
                    problems.append("criteria-problems-not-recomputed")
                # 回显必须是**原文里的**候选摘要，而不只是两个记录字段彼此相等。
                parsed_echo = str(reparsed.get("candidate_sha256_echo") or "")
                if parsed_echo != str(record.get("candidate_sha256") or ""):
                    problems.append("candidate-echo-not-from-reply")
                # 记录里的条件行必须覆盖原请求清单，不能被删减后仍算“逐项对应”。
                if requested_ids:
                    recorded_ids = {str(item.get("id") or "").casefold()
                                    for item in record.get("criteria") or []}
                    want_ids = {item.casefold() for item in requested_ids}
                    if recorded_ids != want_ids:
                        problems.append("criteria-not-matching-request")
        # 调用期间现场漂移：远程调用返回后现场已变，说明这份裁定审的是过去的候选，
        # 不能作为当前候选的终态。
        if record.get("candidate_drift"):
            problems.append("candidate-drift-during-call")
        freeze = record.get("candidate_freeze")
        if freeze is not None:
            if not isinstance(freeze, dict):
                problems.append("candidate-freeze-invalid")
            else:
                if str(freeze.get("candidate_sha256") or "") != \
                        str(record.get("candidate_sha256") or ""):
                    problems.append("candidate-freeze-sha-mismatch")
                end_sha = str(freeze.get("end_candidate_sha256") or "")
                if (freeze.get("start_verified") is not True
                        or freeze.get("end_verified") is not True
                        or end_sha != str(record.get("candidate_sha256") or "")
                        or freeze.get("drift")):
                    problems.append("candidate-freeze-not-verified")
        # 绑定有效性与 review 时的计算走同一条规则重算：身份、主模型、重放出的
        # 条件问题、裁定词与调用期间漂移全部纳入，避免“记录里写着 valid”与
        # “按当前字段重算无效”两种口径并存。
        recomputed_identity = bool(identity_authorized)
        recomputed_binding = list(
            replayed_problems if replayed_problems is not None
            else stored_problems)
        recomputed_binding.extend(primary_model_problems(record, requested))
        freeze_block = record.get("candidate_freeze")
        freeze_ok = True
        if isinstance(freeze_block, dict):
            freeze_ok = bool(
                freeze_block.get("start_verified") is True
                and freeze_block.get("end_verified") is True
                and str(freeze_block.get("candidate_sha256") or "")
                == str(record.get("candidate_sha256") or "")
                and str(freeze_block.get("end_candidate_sha256") or "")
                == str(record.get("candidate_sha256") or "")
                and not freeze_block.get("drift"))
        recomputed_ruling = bool(
            recomputed_identity
            and (not new_validity or record.get("response_valid") is True)
            and freeze_ok
            and verdict in VERDICTS
            and not recomputed_binding
            and not record.get("candidate_drift"))
        if not new_validity:
            if "identity_valid" not in record:
                problems.append("identity-flag-missing")
            elif bool(record.get("identity_valid")) != recomputed_identity:
                problems.append("identity-flag-not-recomputed")
        if "ruling_valid" not in record:
            problems.append("ruling-flag-missing")
        elif bool(record.get("ruling_valid")) != recomputed_ruling:
            problems.append("ruling-flag-not-recomputed")
    elif raw_digest:
        # CONSULT 是建议，没有 ruling；但记录里展示的结论必须能从原文重放出来，
        # 否则“记录说推荐了 X”无法证明是 Copilot 说的。
        # 重放必须用记录里声明的问题类型：v11.2.1 记录没有该字段，按 legacy
        # 严格九项重放；v11.3.0 类型化记录按当时的比较意图重放；11.3.1 起的记录
        # 按灵活契约重放（不再用关键词推导比较）。声明了类型但指纹里也有类型时
        # 两者必须一致，否则记录被改过。
        record_type = str(record.get("problem_type") or "").strip().lower()
        if record_type and record_type not in CONSULT_PROBLEM_TYPES:
            problems.append(f"problem-type-invalid:{record_type}")
            record_type = LEGACY_CONSULT_TYPE
        current_contract = (_version_tuple(record.get("copilot_version"))
                            >= CONSULT_FLEXIBLE_SINCE)
        legacy_style = not current_contract
        stored_inputs = record.get("request_inputs")
        stored_type = ""
        if isinstance(stored_inputs, dict):
            stored_type = str(stored_inputs.get("problem_type") or "").strip().lower()
        if stored_type and stored_type != record_type:
            problems.append("problem-type-mismatch")
        # 比较意图必须能从记录保存的原请求重算，而不是只采信 needs_comparison。
        # 当前契约按类型确定性重算（只有 option_choice 以比较为前提）；v11.3.0 及
        # 更早记录仍用当时的文本判定重放，原文先与请求指纹摘要核对；旧记录没有
        # 原文时退回存储值（缺字段按严格口径），保持历史兼容。
        stored_needs = bool(record.get("needs_comparison", True))
        needs_comparison = stored_needs
        question_text = record.get("question_text")
        context_text = record.get("context_text")
        if isinstance(question_text, str) and isinstance(context_text, str):
            stored_inputs = (stored_inputs
                             if isinstance(stored_inputs, dict) else {})
            question_ok = hashlib.sha256(
                question_text.encode("utf-8")).hexdigest() == str(
                    stored_inputs.get("question_sha256") or "")
            context_ok = hashlib.sha256(
                context_text.encode("utf-8")).hexdigest() == str(
                    stored_inputs.get("context_sha256") or "")
            if not (question_ok and context_ok):
                problems.append("request-text-mismatch")
            else:
                if current_contract:
                    recomputed_needs = _current_needs_comparison(
                        record_type or GENERAL_CONSULT_TYPE)
                else:
                    recomputed_needs = _needs_comparison_for(
                        record_type or LEGACY_CONSULT_TYPE,
                        question_text, context_text, None)
                if recomputed_needs != stored_needs:
                    problems.append("comparison-intent-mismatch")
                needs_comparison = recomputed_needs
        elif _record_is_typed(record):
            # 新记录必须带可核对原文；声明了类型（或版本已进入类型化契约）却没有
            # 原文是记录被截断/篡改，不再静默退回存储值；只有真正的旧记录才走兼容分支。
            problems.append("request-text-missing")
        if isinstance(stored_inputs, dict) and stored_inputs:
            if request_key_from_inputs(stored_inputs) != str(
                    record.get("request_key") or ""):
                problems.append("request-key-not-recomputed")
            for input_key, input_value in (
                    ("mode", mode),
                    ("materials_sha256", record.get("materials_sha256")),
                    ("candidate_sha256", record.get("candidate_sha256")),
                    ("model", record.get("requested_model")),
                    ("images_sha256", record.get("images_sha256"))):
                got = str(stored_inputs.get(input_key) or "")
                want = str(input_value or "")
                if input_key == "mode":
                    got, want = normalize_mode(got), normalize_mode(want)
                if got != want:
                    problems.append(f"request-input-mismatch:{input_key}")
            if isinstance(question_text, str) and str(
                    stored_inputs.get("question_sha256") or "") != hashlib.sha256(
                    question_text.strip().encode("utf-8")).hexdigest():
                problems.append("request-input-mismatch:question_sha256")
            if isinstance(context_text, str) and str(
                    stored_inputs.get("context_sha256") or "") != hashlib.sha256(
                    context_text.strip().encode("utf-8")).hexdigest():
                problems.append("request-input-mismatch:context_sha256")
        elif record.get("request_key"):
            problems.append("request-fingerprint-missing")
        prior_review_block = record.get("consult_prior_review")
        fb_meta = record.get("feedback")
        fb_meta_invalid = fb_meta is not None and not isinstance(fb_meta, dict)
        if fb_meta_invalid:
            problems.append("feedback-meta-invalid")
        fb_meta_dict = fb_meta if isinstance(fb_meta, dict) else {}
        if not isinstance(stored_inputs, dict):
            stored_inputs = {}
        all_pr_schemas = (CONSULT_PRIOR_REVIEW_SCHEMA,
                          *LEGACY_CONSULT_PRIOR_REVIEW_SCHEMAS)
        stored_pr_sha = ""
        if prior_review_block is not None:
            if not isinstance(prior_review_block, dict) or \
                    prior_review_block.get("schema") not in all_pr_schemas:
                problems.append("consult-prior-review-invalid")
            else:
                stored_pr_sha = str(
                    prior_review_block.get("sha256") or "")
                if not stored_pr_sha or stored_pr_sha != \
                        consult_prior_review_digest(prior_review_block):
                    problems.append("consult-prior-review-digest-mismatch")
                if str(prior_review_block.get("current_candidate_sha256")
                       or "") != str(record.get("candidate_sha256") or ""):
                    problems.append("consult-prior-review-candidate-mismatch")
                try:
                    validate_consult_prior_review(
                        prior_review_block,
                        str(record.get("candidate_sha256") or ""),
                        require_current=(
                            prior_review_block.get("schema")
                            == CONSULT_PRIOR_REVIEW_SCHEMA))
                except CognitionUsageError as exc:
                    if exc.code == "cognition_consult_prior_review_candidate_mismatch":
                        if "consult-prior-review-candidate-mismatch" not in problems:
                            problems.append("consult-prior-review-candidate-mismatch")
                    elif "consult-prior-review-digest-mismatch" not in problems:
                        problems.append("consult-prior-review-invalid")
                if not isinstance(fb_meta, dict):
                    problems.append("consult-prior-review-not-recorded")
                else:
                    if str(fb_meta.get("prior_review_sha256") or "") != \
                            stored_pr_sha:
                        problems.append("consult-prior-review-not-recorded")
                    if fb_meta.get("has_prior_review") is not True:
                        problems.append("consult-prior-review-not-recorded")
                    if str(fb_meta.get("prior_review_request_key") or "") != \
                            str((prior_review_block.get("source") or {})
                                .get("request_key") or ""):
                        problems.append("consult-prior-review-not-recorded")
                    if str(stored_inputs.get("feedback_sha256") or "") != \
                            str(fb_meta.get("sha256") or ""):
                        problems.append("consult-prior-review-not-fingerprinted")
        if isinstance(fb_meta, dict) and \
                fb_meta.get("has_prior_review") is True and \
                prior_review_block is None:
            problems.append("consult-prior-review-missing")
        if isinstance(fb_meta, dict) and prior_review_block is None and \
                fb_meta.get("has_prior_review") not in (None, False):
            if "consult-prior-review-missing" not in problems:
                problems.append("consult-prior-review-missing")
        if isinstance(fb_meta, dict):
            if str(stored_inputs.get("feedback_sha256") or "") != \
                    str(fb_meta.get("sha256") or ""):
                if "consult-prior-review-not-fingerprinted" not in problems:
                    problems.append("feedback-not-fingerprinted")

        # F2/F3：目标锚点来源、待核实增量、目标替代历史与可重算反馈组件绑定。
        # 新契约（带 feedback_binding_sha256/feedback_binding）必须闭合；历史无
        # 新增字段记录按原版本只做已有来源一致性核对，不追溯要求无法重算字段。
        binding_block = record.get("feedback_binding")
        input_binding_sha = str(
            stored_inputs.get("feedback_binding_sha256") or "")
        has_binding_contract = bool(
            "feedback_binding_sha256" in stored_inputs
            or binding_block is not None)
        if (isinstance(prior_review_block, dict)
                and prior_review_block.get("schema")
                == CONSULT_PRIOR_REVIEW_SCHEMA
                and not has_binding_contract):
            problems.append("feedback-binding-missing")
        if bool(input_binding_sha) != (binding_block is not None):
            problems.append("feedback-binding-presence-mismatch")
        context_norm = (context_text.strip()
                        if isinstance(context_text, str) else "")
        goal_text = str(record.get("goal_context") or "").strip()
        goal_source = str(record.get("goal_context_source") or "")
        goal_inc = str(record.get("goal_increment") or "").strip()
        goal_ref_raw = record.get("goal_context_source_ref")
        goal_ref_norm = _goal_source_ref_copy(goal_ref_raw)
        goal_history_raw = record.get("goal_context_history")
        goal_history_norm = _goal_history_copy(goal_history_raw)
        goal_increment_history_raw = record.get("goal_increment_history")
        goal_increment_history_norm = _goal_increment_history_copy(
            goal_increment_history_raw)
        goal_pending_flag = bool(record.get("goal_increment_pending", False))
        if goal_ref_raw is not None and not isinstance(goal_ref_raw, dict):
            if "goal-context-source-mismatch" not in problems:
                problems.append("goal-context-source-mismatch")
        if goal_history_raw is not None and not isinstance(
                goal_history_raw, list):
            problems.append("goal-history-invalid")
        elif isinstance(goal_history_raw, list):
            for entry in goal_history_raw:
                if not isinstance(entry, dict):
                    problems.append("goal-history-invalid")
                    break
                entry_text = str(entry.get("text") or "").strip()
                if not entry_text:
                    problems.append("goal-history-invalid")
                    break
                if str(entry.get("sha256") or "") != _sha256_text(entry_text):
                    problems.append("goal-history-digest-mismatch")
                    break
                if str(entry.get("source") or "") not in GOAL_HISTORY_SOURCES:
                    problems.append("goal-history-source-invalid")
                    break
                if str(entry.get("superseded_by") or "") != "explicit_replace":
                    problems.append("goal-history-superseded-invalid")
                    break
        if goal_increment_history_raw is not None and not isinstance(
                goal_increment_history_raw, list):
            problems.append("goal-increment-history-invalid")
        elif isinstance(goal_increment_history_raw, list):
            for entry in goal_increment_history_raw:
                if not isinstance(entry, dict):
                    problems.append("goal-increment-history-invalid")
                    break
                entry_text = str(entry.get("text") or "").strip()
                if not entry_text or str(entry.get("sha256") or "") != \
                        _sha256_text(entry_text):
                    problems.append("goal-increment-history-invalid")
                    break
                if not str(entry.get("source_request_key") or "").strip() or \
                        not str(entry.get("source_reply_sha256") or "").strip():
                    problems.append("goal-increment-history-source-invalid")
                    break
        expected_pending = bool(goal_inc or goal_increment_history_norm)
        if ("goal_increment_pending" in record or has_binding_contract) and \
                goal_pending_flag != expected_pending:
            problems.append("goal-increment-pending-mismatch")
        if goal_text:
            if has_binding_contract:
                if str(record.get("goal_context_sha256") or "") != \
                        _sha256_text(goal_text):
                    problems.append("goal-context-digest-mismatch")
            if goal_source == "current_context":
                if not isinstance(context_text, str) or \
                        goal_text != context_norm:
                    problems.append("goal-context-source-mismatch")
                if goal_inc:
                    problems.append("goal-increment-mismatch")
                if goal_ref_norm or goal_ref_raw not in (None, {}):
                    problems.append("goal-context-source-mismatch")
                if goal_history_norm:
                    problems.append("goal-history-unexpected")
                if goal_increment_history_norm:
                    problems.append("goal-increment-history-unexpected")
                if has_binding_contract and str(
                        record.get("goal_increment_sha256") or "") != "":
                    problems.append("goal-increment-digest-mismatch")
            elif goal_source == "explicit_replace":
                if str(record.get("goal_replace_text") or "").strip() != \
                        goal_text:
                    problems.append("goal-context-source-mismatch")
                if goal_ref_norm or goal_ref_raw not in (None, {}):
                    problems.append("goal-context-source-mismatch")
                expected_inc = (
                    context_norm
                    if context_norm and context_norm != goal_text else "")
                if goal_inc != expected_inc:
                    problems.append("goal-increment-mismatch")
                if goal_increment_history_norm:
                    problems.append("goal-increment-history-unexpected")
                if has_binding_contract:
                    if str(record.get("goal_increment_sha256") or "") != \
                            _sha256_text(goal_inc):
                        problems.append("goal-increment-digest-mismatch")
            elif goal_source == "inherited_from_prior":
                ref = record.get("goal_context_source_ref")
                if not isinstance(ref, dict):
                    problems.append("goal-context-source-mismatch")
                else:
                    if any(not str(ref.get(key) or "").strip()
                           for key in GOAL_SOURCE_REF_KEYS):
                        problems.append("goal-context-source-mismatch")
                    extra_ref_keys = set(ref.keys()) - set(GOAL_SOURCE_REF_KEYS)
                    if extra_ref_keys:
                        problems.append("goal-context-source-mismatch")
                    prior_key = str(
                        fb_meta_dict.get("prior_request_key") or "")
                    prior_reply = str(
                        fb_meta_dict.get("prior_reply_sha256") or "")
                    if not prior_key or not prior_reply:
                        problems.append("goal-context-source-mismatch")
                    if str(ref.get("prior_request_key") or "") != prior_key:
                        problems.append("goal-context-source-mismatch")
                    if str(ref.get("prior_reply_sha256") or "") != prior_reply:
                        problems.append("goal-context-source-mismatch")
                    if str(ref.get("prior_goal_context_sha256") or "") != \
                            _sha256_text(goal_text):
                        problems.append("goal-context-source-mismatch")
                    if has_binding_contract and isinstance(
                            binding_block, dict):
                        if str(binding_block.get("prior_request_key") or "") \
                                != str(ref.get("prior_request_key") or ""):
                            problems.append("feedback-binding-component-mismatch")
                        if str(binding_block.get("prior_reply_sha256") or "") \
                                != str(ref.get("prior_reply_sha256") or ""):
                            problems.append("feedback-binding-component-mismatch")
                        if not binding_block.get("has_prior_consult"):
                            problems.append("goal-context-source-mismatch")
                expected_inc = (
                    context_norm
                    if context_norm and context_norm != goal_text else "")
                if goal_inc != expected_inc:
                    problems.append("goal-increment-mismatch")
                if has_binding_contract:
                    if str(record.get("goal_increment_sha256") or "") != \
                            _sha256_text(goal_inc):
                        problems.append("goal-increment-digest-mismatch")
            else:
                problems.append("goal-context-source-mismatch")
        else:
            if (goal_source or goal_inc or record.get("goal_context_sha256")
                    or goal_ref_raw not in (None, {})
                    or record.get("goal_context_history")
                    or record.get("goal_increment_history")
                    or goal_pending_flag):
                problems.append("goal-context-source-mismatch")
        if binding_block is not None and isinstance(binding_block, dict) and \
                binding_block.get("schema") == CONSULT_FEEDBACK_BINDING_SCHEMA:
            # 目标替代与增量历史语义：不仅核对两处可同步修改的副本，还要求
            # 来源、存在性与替代标识符合生成规则。
            prior_anchor_sha = str(
                binding_block.get("prior_goal_context_sha256") or "")
            prior_anchor_source = str(
                binding_block.get("prior_goal_context_source") or "")
            prior_increment_sha = str(
                binding_block.get("prior_goal_increment_sha256") or "")
            prior_key_b = str(
                binding_block.get("prior_request_key") or "")
            prior_reply_b = str(
                binding_block.get("prior_reply_sha256") or "")
            if goal_source == "inherited_from_prior":
                if not binding_block.get("has_prior_consult"):
                    problems.append("goal-context-source-mismatch")
                if prior_anchor_sha and prior_anchor_sha != \
                        _sha256_text(goal_text):
                    problems.append("goal-context-source-mismatch")
                if prior_increment_sha:
                    matched = any(
                        str(entry.get("sha256") or "") == prior_increment_sha
                        and str(entry.get("source_request_key") or "")
                        == prior_key_b
                        and str(entry.get("source_reply_sha256") or "")
                        == prior_reply_b
                        for entry in goal_increment_history_norm)
                    if not matched:
                        problems.append("goal-increment-history-invalid")
            elif goal_source == "explicit_replace":
                if binding_block.get("has_prior_consult"):
                    if prior_anchor_sha and prior_anchor_sha != \
                            _sha256_text(goal_text):
                        matched = any(
                            str(entry.get("sha256") or "") == prior_anchor_sha
                            and str(entry.get("source") or "")
                            == prior_anchor_source
                            and str(entry.get("superseded_by") or "")
                            == "explicit_replace"
                            for entry in goal_history_norm)
                        if not matched:
                            problems.append("goal-history-invalid")
                elif goal_history_norm:
                    problems.append("goal-history-invalid")
        if binding_block is not None:
            if not isinstance(binding_block, dict) or binding_block.get(
                    "schema") != CONSULT_FEEDBACK_BINDING_SCHEMA:
                problems.append("feedback-binding-invalid")
            else:
                bsha = str(binding_block.get("sha256") or "")
                if not bsha or bsha != feedback_binding_digest(binding_block):
                    problems.append("feedback-binding-digest-mismatch")
                if not input_binding_sha or input_binding_sha != bsha:
                    problems.append("feedback-binding-not-fingerprinted")
                if not isinstance(fb_meta, dict):
                    problems.append("feedback-binding-not-recorded")
                else:
                    if str(fb_meta.get("binding_sha256") or "") != bsha:
                        problems.append("feedback-binding-not-recorded")
                    if bool(binding_block.get("has_execution_feedback")) != \
                            bool(fb_meta.get("has_execution_feedback")):
                        problems.append("feedback-binding-component-mismatch")
                    if str(binding_block.get("feedback_text_sha256") or "") \
                            != str(fb_meta.get("feedback_text_sha256") or ""):
                        problems.append("feedback-binding-component-mismatch")
                    if bool(binding_block.get("has_prior_consult")) != \
                            bool(fb_meta.get("has_prior_consult")):
                        problems.append("feedback-binding-component-mismatch")
                    if binding_block.get("has_prior_consult"):
                        if not str(binding_block.get("prior_consult_sha256") or ""):
                            problems.append("feedback-binding-component-mismatch")
                        if not str(binding_block.get("prior_request_key") or "") \
                                or not str(binding_block.get("prior_reply_sha256") or ""):
                            problems.append("feedback-binding-component-mismatch")
                        if str(binding_block.get("prior_request_key") or "") \
                                != str(fb_meta.get("prior_request_key") or ""):
                            problems.append("feedback-binding-component-mismatch")
                        if str(binding_block.get("prior_reply_sha256") or "") \
                                != str(fb_meta.get("prior_reply_sha256") or ""):
                            problems.append("feedback-binding-component-mismatch")
                    else:
                        if str(binding_block.get("prior_consult_sha256") or ""):
                            problems.append("feedback-binding-component-mismatch")
                        if str(binding_block.get("prior_request_key") or "") \
                                or str(binding_block.get("prior_reply_sha256") or ""):
                            problems.append("feedback-binding-component-mismatch")
                        if str(fb_meta.get("prior_request_key") or "") or \
                                str(fb_meta.get("prior_reply_sha256") or ""):
                            problems.append("feedback-binding-component-mismatch")
                    if bool(binding_block.get("has_prior_review")) != \
                            (prior_review_block is not None):
                        problems.append("feedback-binding-component-mismatch")
                    if bool(fb_meta.get("has_prior_review")) != \
                            (prior_review_block is not None):
                        problems.append("feedback-binding-component-mismatch")
                    if binding_block.get("has_prior_review"):
                        if str(binding_block.get("prior_review_sha256") or "") \
                                != stored_pr_sha:
                            problems.append("feedback-binding-component-mismatch")
                    elif str(binding_block.get("prior_review_sha256") or ""):
                        problems.append("feedback-binding-component-mismatch")
                    if str(binding_block.get("goal_context_source") or "") \
                            != goal_source:
                        problems.append("feedback-binding-component-mismatch")
                    if str(binding_block.get("goal_context_sha256") or "") \
                            != _sha256_text(goal_text):
                        problems.append("feedback-binding-component-mismatch")
                    if str(binding_block.get("goal_increment_sha256") or "") \
                            != _sha256_text(goal_inc):
                        problems.append("feedback-binding-component-mismatch")
                    if str(binding_block.get("goal_context_source_ref_sha256")
                           or "") != _sha256_json(goal_ref_norm):
                        problems.append("feedback-binding-component-mismatch")
                    if str(binding_block.get("goal_context_history_sha256")
                           or "") != _sha256_json(goal_history_norm):
                        problems.append("feedback-binding-component-mismatch")
                    if str(binding_block.get(
                            "goal_increment_history_sha256") or "") != \
                            _sha256_json(goal_increment_history_norm):
                        problems.append("feedback-binding-component-mismatch")
                    if bool(binding_block.get("goal_increment_pending")) != \
                            expected_pending:
                        problems.append("feedback-binding-component-mismatch")
                    if str(binding_block.get("context_sha256") or "") != \
                            _sha256_text(context_text):
                        problems.append("feedback-binding-component-mismatch")
                    if str(binding_block.get("feedback_block_sha256") or "") \
                            != str(fb_meta.get("sha256") or ""):
                        problems.append("feedback-binding-component-mismatch")
                    if str(stored_inputs.get("feedback_sha256") or "") != \
                            str(fb_meta.get("sha256") or ""):
                        problems.append("feedback-binding-component-mismatch")
        try:
            reparsed_consult = parse_consult_output(
                reply_text,
                problem_type=record_type or LEGACY_CONSULT_TYPE,
                needs_comparison=needs_comparison,
                legacy_style=legacy_style)
        except CognitionError as exc:
            problems.append(
                f"reply-not-parseable:{str(getattr(exc, 'code', '') or exc)}")
        else:
            # 按原文实际使用的契约比对存储字段：v2 记录比 assessment 九项，v1
            # 记录比旧字段（含 11.2.1 的严格九项与 11.3.x 类型化契约）。
            if "assessment" in reparsed_consult:
                text_fields = CONSULT_V5_TEXT_FIELDS
                list_fields = CONSULT_V5_LIST_FIELDS
            else:
                text_fields = CONSULT_TEXT_FIELDS
                list_fields = CONSULT_LIST_FIELDS
            for key in text_fields:
                if str(record.get(key) or "") != reparsed_consult[key]:
                    problems.append("consult-not-derived-from-reply")
                    break
            else:
                for key in list_fields:
                    stored = record.get(key)
                    if stored is None:
                        continue
                    if [str(item) for item in stored] != reparsed_consult[key]:
                        problems.append("consult-not-derived-from-reply")
                        break
    if new_validity:
        if "identity_valid" not in record:
            problems.append("identity-flag-missing")
        elif not isinstance(record.get("identity_valid"), bool):
            problems.append("identity-flag-invalid")
        elif record.get("identity_valid") != identity_authorized:
            problems.append("identity-flag-not-recomputed")
        response_flag = record.get("response_valid")
        if not isinstance(response_flag, bool):
            problems.append("response-flag-invalid")
        elif response_flag is not True:
            problems.append("response-flag-not-valid")
        if response_flag is True and (
                not raw_digest
                or raw_digest != str(record.get("reply_sha256") or "")):
            problems.append("response-not-backed-by-raw")
    if candidate is not None:
        expected = str(record.get("candidate_sha256") or "")
        current = str(candidate.get("candidate_sha256") or "")
        if expected != current:
            problems.append("candidate-changed")
    if materials is not None:
        if str(record.get("materials_sha256") or "") != \
                hashlib.sha256(materials.encode("utf-8")).hexdigest():
            problems.append("materials-changed")
    return problems

def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _audit(path: str, record: dict) -> None:
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False,
                                sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as exc:
        raise CognitionAuditError("cognition_audit_write_failed",
                            f"无法写入审计日志 {path}：{exc}") from None


def _audit_safe(path: str, record: dict) -> str | None:
    """审计写入失败不掩盖已经发生的远程结果；返回错误码供调用方记录。"""
    try:
        _audit(path, record)
    except CognitionAuditError as exc:
        return exc.code
    return None

