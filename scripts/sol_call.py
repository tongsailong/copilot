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
* **模型身份硬门**：默认主模型 `gpt-6.3-astra-medium`（`reasoning.effort="medium"`），
  授权备用依次为 `gpt-6.3-astra`（`medium`）与 `gpt-6.2-sol`（`high`）；
  `reasoning.mode="standard"` 固定。构造层与传输前各校验一次，任何丢失或降级都在
  发送前失败关闭（退出码 2）。上游回显的 `model` 接受请求模型及严格白名单别名，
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
import inspect
import json
import math
import os
import re
import time
import urllib.parse

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from lib_common import image_dimensions_bytes as _image_dimensions_bytes
from lib_common import redact as _redact_text


# V13.0.0 facade: moved responsibilities remain importable from sol_call.
from copilot_common import (MAX_ERROR_DETAIL, _FENCE, _canonical_text, _context_text, _line, _no_duplicates, _optional_string, _sha256_json, _sha256_text, _string_list, _text, normalize_request_text)
from copilot_policy import (ACCOUNT_QUOTA_ERROR_CODES, API_KEY_ENV, ASTRA_MODEL, AUTH_ERROR_CODES, BASE_URL, BASE_URL_ENVS, BENIGN_OUTPUT_TYPES, CALL_MODES, CLIENT_TIMEOUT, COGNITIVE_MODES, CONSULT_MAX_MATERIALS_CHARS, CONSULT_SCHEMA, CONSULT_SCHEMAS, CONSULT_SCHEMA_V1, CONSULT_WARN_MATERIALS_CHARS, CRITERION_CHECKS, CRITERION_OWNERS, CRITERION_STATUSES, CognitionAuditError, CognitionAuthError, CognitionCredentialCoolingError, CognitionError, CognitionIdentityError, CognitionOverloadedError, CognitionQuotaError, CognitionReasoningError, CognitionResponseError, CognitionStreamTimeoutError, CognitionTimeoutError, CognitionToolCallError, CognitionUpstreamClientError, CognitionUpstreamError, CognitionUsageError, DEFAULT_MAX_OUTPUT_TOKENS, DEFAULT_MODEL, DEFAULT_TIMEOUT, DEFAULT_TOTAL_TIMEOUT, MIN_ATTEMPT_BUDGET, EFFORT_CHANGE_VERSION, ENDPOINT, ERROR_CLASS_CODE, ERROR_CLASS_LABEL, EXIT_AUDIT, EXIT_IDENTITY, EXIT_OK, EXIT_QUOTA, EXIT_SHAPE, EXIT_TIMEOUT, EXIT_TOOLCALL, EXIT_UPSTREAM, EXIT_USAGE, EXPLICIT_MODELS, FALLBACK_ENV, FALLBACK_ERROR_CLASSES, FALLBACK_ERROR_CODES, FALLBACK_MODEL, FALLBACK_MODELS, FALLBACK_REASONING_EFFORT, FINDING_KINDS, FINDING_KINDS_BLOCKING, FINDING_SCOPES, HISTORY_STATUSES, IMAGE_MAX_BYTES, IMAGE_MAX_COUNT, IMAGE_MAX_TOTAL_BYTES, IMAGE_MIMES, INTERFACE_V5_SINCE, LEGACY_MODE_ALIASES, LEGACY_PRIMARY_MODEL, LEGACY_REASONING_EFFORT, LEGACY_VERDICT_ALIASES, MATERIALS_LIMITS, MATERIALS_WARN, MAX_MATERIALS_CHARS, MAX_MODEL_ATTEMPTS, MODEL, MODEL_ALIASES, MODEL_ENV, MODEL_LEVEL_RATE_LIMIT_CODES, MODEL_REASONING_EFFORTS, NETWORK_ERROR, NEXT_STEP_ACTIONS, NO_FALLBACK_ERROR_CLASSES, PRIMARY_MODEL_HISTORY, PROVIDER, REASONING_EFFORT, REASONING_MODE, REASONIX_ENV_FILE, RESPONSE_INCOMPLETE, REVIEW_CONTEXT_SCHEMA, REVIEW_SCHEMA, REVIEW_SCHEMAS, REVIEW_SCHEMA_V1, SCHEMA_VERSION, SEVERITIES, SEVERITY_ALIASES, SUPPORTED_MODELS, TERMINAL_REFUSAL_ERROR_CODES, TOOL_KEYS, UNSUPPORTED_PARAMS, UPSTREAM_AUTH, UPSTREAM_CLIENT, UPSTREAM_CREDENTIAL_COOLING, UPSTREAM_OVERLOADED, UPSTREAM_RATE_LIMIT, UPSTREAM_RETRYABLE_CLASSES, UPSTREAM_SERVER, UPSTREAM_STREAM_TIMEOUT, VERDICTS, WARN_MATERIALS_CHARS, ZCODE_PROVIDER_FILE, _UPSTREAM_ERROR_CLASSES, _header_lookup, _parse_retry_after_date, _payload_error_code, _payload_error_message, _quota_signal, _retry_after_seconds, _route_version, _safe_detail, _safe_url, _upstream_failure_detail, _version_tuple, allowed_response_models, assert_reasoning_pinned, authorized_fallback_models, authorized_model_identity, classify_upstream_failure, effort_for_model, fallback_decision, fallback_enabled, fallback_model, fallback_models, model_key, normalize_mode, normalize_verdict, primary_model_for_version, primary_model_identity, primary_model_problems, reasoning_evidence, record_expected_effort, resolve_model, validate_effort)
from copilot_provenance import (RUNTIME_SOURCES, runtime_provenance as _runtime_provenance, runtime_snapshot_matches)
from copilot_inputs import (CONSULT_QUESTION_SECTIONS, CONTRACTS, CONTRACT_MODE, CONTRACT_MODES, ORIGINAL_CONDITIONS, ORIGINAL_CONDITIONS_SHA256, ORIGINAL_CONDITION_IDS, ORIGINAL_CONDITION_TEXTS, ORIGINAL_CONDITION_TITLES, RELEASE_CONTRACT_ID, REVIEW_REQUIRED_SECTIONS, REVIEW_SECTION_ALIASES, V113_CONDITIONS, V113_CONDITIONS_SHA256, V113_CONDITION_IDS, V113_CONDITION_TEXTS, V113_CONDITION_TITLES, _PAREN_SUFFIX, _SECTION_PLACEHOLDERS, _check_review_sections, _contract_text, _find_section, _heading_label, _required_section, _section_key, _sections, apply_criteria_ownership, candidate_lines, contract_by_name, criteria_contract_problems, criteria_identity, criteria_lines, normalize_context_text, original_criteria, release_criteria, resolve_consult_question, validate_contract_criteria, validate_criteria, validate_materials)
from copilot_visual import (IMAGE_DELIVERY_SCHEMA, IMAGE_MANIFEST_NOTE, VISUAL_BOUNDARIES_SCHEMA, _IMAGE_PATH_RE, _VISUAL_ACTIONS, _VISUAL_NOUNS, _data_url_bytes, _match_line_context, _payload_input, _visual_token_hit, auto_image_paths, image_delivery, image_manifest_lines, image_public_metadata, images_digest, payload_image_facts, probe_image_bytes, validate_images, verify_payload_images, visual_evidence_boundaries, visual_intent, visual_review_facts)
from copilot_outputs import (CONSULT_CLAUSE_SPLIT, CONSULT_COMPARISON_FIELDS, CONSULT_COMPARISON_MARKERS, CONSULT_COMPARISON_NEGATIONS, CONSULT_COMPARISON_PATTERNS, CONSULT_COMPARISON_REQUESTS, CONSULT_COMPARISON_REQUEST_NEGATIONS, CONSULT_COMPARISON_VERBS, CONSULT_FIELD_DOCS, CONSULT_FLEXIBLE_SINCE, CONSULT_INSUFFICIENCY_CONCLUSION_HINTS, CONSULT_INSUFFICIENCY_HARD, CONSULT_INSUFFICIENCY_NEGATIONS, CONSULT_INSUFFICIENCY_SOFT, CONSULT_INSUFFICIENT_MARKERS, CONSULT_LIST_FIELDS, CONSULT_LIST_MINIMUM, CONSULT_NEEDS_PRIORITY, CONSULT_PROBLEM_LABELS, CONSULT_PROBLEM_TYPES, CONSULT_SENTENCE_SPLIT, CONSULT_TEXT_FIELDS, CONSULT_TYPE_FIELDS, CONSULT_V113_ARCH_FIELDS, CONSULT_V5_FIELDS, CONSULT_V5_FIELD_DOCS, CONSULT_V5_LIST_FIELDS, CONSULT_V5_LIST_MINIMUM, CONSULT_V5_REQUIRED, CONSULT_V5_TEXT_FIELDS, GENERAL_CONSULT_TYPE, LEGACY_CONSULT_TYPE, REVIEW_OUTPUT_CONTRACT, _agenda_normalize_placeholder, _balanced_objects, _claims_insufficiency, _comparison_requested_after_negation, _criteria_normalize, _criteria_problems, _current_needs_comparison, _has_unnegated_request, _history_normalize, _loads, _needs_comparison_for, _normalize_consult_v1, _normalize_consult_v2, _normalize_next_step, _normalize_root_causes, _parse_json_text, _strip_negated_clauses, consult_needs_comparison, consult_output_contract, consult_required_fields, normalize_consult, normalize_review, parse_consult_output, parse_review_output, resolve_consult_problem_type)
from copilot_prompts import (CONSULT_INSTRUCTIONS, MODE_INSTRUCTIONS, REVIEW_INSTRUCTIONS, _COMMON_RULES, build_prompt, prompt_digest)
from copilot_payload import (_activity_nonzero, _raw_output_text, assert_responses_api_compat, assert_zero_tool, build_payload, extract_text, find_tool_activity, find_unexpected_output, response_problem)
from copilot_request import (CONSULT_FEEDBACK_BINDING_SCHEMA, FEEDBACK_CHAR_LIMIT, GOAL_CONTEXT_SOURCES, GOAL_HISTORY_LIMIT, GOAL_HISTORY_SOURCES, GOAL_INCREMENT_HISTORY_KEYS, GOAL_INCREMENT_HISTORY_LIMIT, GOAL_SOURCE_REF_KEYS, INVESTIGATION_ITEM_PATTERN, OPTIONAL_INPUT_FIELDS, PRIOR_CONSULT_FIELDS, PRIOR_EXCERPT_CHAR_LIMIT, PRIOR_FIELD_CHAR_LIMIT, PRIOR_FIELD_ORDER, PRIOR_ITEM_CHAR_LIMIT, PRIOR_TRUNCATION_MARK, REQUEST_INPUT_FIELDS, _clip_prior_item, _goal_history_copy, _goal_increment_history_copy, _goal_source_ref_copy, _prior_field_text, build_feedback_binding, feedback_binding_digest, feedback_block, feedback_digest, feedback_stats, is_investigation_item, prior_excerpt, request_identity, request_input_facts, request_key_from_inputs, resolve_goal_context)
from copilot_review_context import (CONSULT_PRIOR_REVIEW_PROJECTION_SCHEMA, CONSULT_PRIOR_REVIEW_SCHEMA, LEGACY_CONSULT_PRIOR_REVIEW_SCHEMAS, _candidate_relation, _compact_finding, _feedback_value, _render_cycle_guidance, _review_projection_select, build_consult_prior_review, build_review_context, consult_prior_review_digest, extract_prior_review, normalize_review_dispositions, render_consult_prior_review, render_review_context, review_context_digest, trusted_review_fields, validate_consult_prior_review, validate_review_context)
from copilot_verification import (CONSULT_USE_PURPOSES, FAILURE_USE_PURPOSES, RECORD_FIELDS, REVIEW_USE_PURPOSES, USE_PURPOSES, _record_is_typed, consult_result_validity, decide_record_use, extract_prior_consult, failure_evidence_problems, record_problem, verify_failure_record, verify_record)


def runtime_provenance(script_path: str | None = None) -> dict:
    """入口默认指向本模块（sol_call.py）；调用方显式传 CLI 入口时保留该入口 SHA。"""
    return _runtime_provenance(script_path or os.path.abspath(__file__))

# V13.0.0 compatibility boundary: preserve module-level monkeypatch points.
from copilot_visual import load_images as _visual_load_images
from copilot_visual import probe_image_bytes as _visual_probe_image_bytes

def load_images(paths: list[str], *, labels: list[str] | None = None) -> list[dict]:
    return _visual_load_images(paths, labels=labels,
                               integrity_check=_image_dimensions_bytes)

def probe_image_bytes(data: bytes) -> tuple[str, int | None, int | None]:
    return _visual_probe_image_bytes(data)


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

def _read_response_body(stream, deadline: float | None = None) -> tuple[bytes, str]:
    """分块读取响应体；中断时返回已收到的字节与错误说明。

    响应读到一半中断时，已收到的字节仍要带出去：否则一次“部分回复”在失败记录里
    只剩错误码，无法核对上游究竟返回了什么。传入 deadline（monotonic 时间）时，
    每块读取前检查剩余预算并尽力收紧底层 socket 超时；超出即返回明确的预算错误，
    不把慢速滴流当成正常完成。
    """
    http_client, _, _, _ = _network()
    chunks: list[bytes] = []

    def _arm() -> str:
        if deadline is None:
            return ""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "WaitBudgetExceeded: total wait budget exhausted"
        try:
            raw = getattr(getattr(getattr(stream, "fp", None), "raw", None),
                          "_sock", None)
            if raw is not None and hasattr(raw, "settimeout"):
                raw.settimeout(max(0.01, remaining))
        except (AttributeError, OSError, ValueError):
            pass
        return ""

    try:
        while True:
            budget_error = _arm()
            if budget_error:
                return b"".join(chunks), budget_error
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
        if deadline is not None and deadline - time.monotonic() <= 0:
            return b"".join(chunks), "WaitBudgetExceeded: total wait budget exhausted"
        return b"".join(chunks), f"{type(exc).__name__}: {exc}"
    return b"".join(chunks), ""

def _post_once(url: str, key: str, body: dict, timeout: float, *,
               deadline: float | None = None) -> dict:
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
    effective_timeout = timeout
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CognitionTimeoutError(
                "cognition_total_wait_budget_exhausted",
                "总等待预算已耗尽；请求未发送。",
                error_class=CLIENT_TIMEOUT)
        effective_timeout = min(timeout, max(0.01, remaining))
    try:
        with opener.open(request, timeout=effective_timeout) as response:
            raw, read_error = _read_response_body(response, deadline=deadline)
            status = response.status
            headers = getattr(response, "headers", None)
            if read_error:
                if read_error.startswith("WaitBudgetExceeded"):
                    budget_error = CognitionTimeoutError(
                        "cognition_total_wait_budget_exhausted",
                        "响应读取超过总等待预算；已保留已收到的部分响应。",
                        error_class=CLIENT_TIMEOUT, response_received=True)
                    if raw:
                        budget_error.reply_text = raw.decode(
                            "utf-8", errors="replace")
                        budget_error.reply_sha256 = hashlib.sha256(
                            budget_error.reply_text.encode("utf-8")).hexdigest()
                        budget_error.reply_source = "http_body"
                    raise budget_error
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
             journal_hook=None, deadline: float | None = None) -> dict:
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
        if transport is None:
            # 默认传输通道接收绝对 deadline：每次 socket 操作/分块读取都受
            # min(单次 timeout, 预算剩余) 约束；被测试/调用方替换的旧四参
            # `_post_once` 仍按原签名调用，不破坏兼容接口。
            try:
                params = inspect.signature(_post_once).parameters.values()
            except (TypeError, ValueError):
                params = ()
            has_deadline = any(
                item.name == "deadline"
                or item.kind == inspect.Parameter.VAR_KEYWORD
                for item in params)
            if has_deadline:
                response = _post_once(url, key, payload, timeout,
                                      deadline=deadline)
            else:
                response = _post_once(url, key, payload, timeout)
        else:
            response = transport(url, key, payload, timeout)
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

def _finalize_runtime(runtime_start: dict) -> dict:
    """在调用结束时复核调用开始捕获的运行时快照是否保持不变。"""
    out = dict(runtime_start)
    runtime_end = runtime_provenance()
    out["runtime_modules_stable"] = bool(
        runtime_snapshot_matches(runtime_start)
        and out.get("runtime_modules_sha256")
        == runtime_end.get("runtime_modules_sha256"))
    return out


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
            goal_replace: str = "",
            total_timeout: float | None = DEFAULT_TOTAL_TIMEOUT,
            runtime_snapshot: dict | None = None) -> dict:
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
    runtime_start = (dict(runtime_snapshot)
                     if isinstance(runtime_snapshot, dict)
                     else runtime_provenance())
    runtime_start.pop("runtime_modules_stable", None)
    canonical_context = normalize_request_text(context)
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
        question = normalize_request_text(
            resolve_consult_question(materials, question))
        if not question:
            raise CognitionUsageError(
                "cognition_question_missing",
                "CONSULT 缺判断事项：用 --question 写明本次要判断什么，或在材料里"
                "加一个「## 本次问题」小节。未发送请求。")
        # 问题类型决定提示词与校验口径：未指定时用通用模式（不按关键词分类）。
        resolved_problem_type = resolve_consult_problem_type(
            problem_type, question, canonical_context)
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
            canonical_context, prior_consult, goal_replace)
        if (prior_consult or str(feedback or "").strip()
                or consult_prior_review is not None
                or str(goal_replace or "").strip()):
            feedback_binding = build_feedback_binding(
                prior_consult, feedback, consult_prior_review,
                canonical_context, goal_context)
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
    total_budget = (DEFAULT_TOTAL_TIMEOUT if total_timeout is None
                    else total_timeout)
    try:
        total_budget = float(total_budget)
    except (TypeError, ValueError):
        raise CognitionUsageError(
            "cognition_total_timeout_invalid",
            f"总等待预算必须是正数秒，收到 {total_timeout!r}；未发送请求。") from None
    if not math.isfinite(total_budget) or total_budget <= 0:
        raise CognitionUsageError(
            "cognition_total_timeout_invalid",
            f"总等待预算必须是有限正数秒，收到 {total_timeout!r}；未发送请求。")
    prompt = build_prompt(materials, mode=resolved_mode, question=question,
                          candidate=candidate, criteria=criteria,
                          context=canonical_context,
                          problem_type=resolved_problem_type,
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
    deadline = call_started + total_budget
    result = None
    success_index = 0
    last_reason = ""
    last_exception: CognitionError | None = None
    attempt_timeout_used = timeout
    for attempt_index, attempt_model in enumerate(model_attempts):
        remaining = deadline - time.monotonic()
        if attempt_index > 0 and remaining < MIN_ATTEMPT_BUDGET:
            # 剩余预算不足以进行一次有意义的尝试：不发送下一次请求，如实
            # 保留上一个失败尝试与预算耗尽事实。此分支在上一轮
            # remaining_after>=MIN 但进入下一轮前恰好越过阈值时触发，
            # 必须补齐与下方失败终止路径相同的记录/核验元数据。
            exc = last_exception
            if exc is None:
                exc = CognitionTimeoutError(
                    "cognition_total_wait_budget_exhausted",
                    "总等待预算已耗尽；未发送请求。",
                    error_class=CLIENT_TIMEOUT)
            remaining_ms = max(0, int(remaining * 1000))
            exc.attempts = attempts
            exc.fallback_allowed = bool(attempt_index > 0)
            exc.fallback_reason = last_reason
            exc.fallback_tier = attempt_index
            exc.configured_fallback_models = list(fallback_chain)
            exc.requested_effort = effort_for_model(requested)
            exc.runtime_provenance = _finalize_runtime(runtime_start)
            exc.budget_exhausted = True
            note = (f"；总等待预算 {total_budget:g}s 已耗尽"
                    f"（剩余 {remaining_ms / 1000:g}s，低于最低有效尝试 "
                    f"{MIN_ATTEMPT_BUDGET:g}s），未发起下一层备用尝试")
            if isinstance(getattr(exc, "detail", None), str) and note not in exc.detail:
                exc.detail = str(exc.detail) + note
            exc.wait_budget = {
                "schema": "copilot-wait-budget/v1",
                "total_ms": int(total_budget * 1000),
                "elapsed_ms": int((time.monotonic() - call_started) * 1000),
                "remaining_ms": remaining_ms,
                "per_attempt_timeout_ms": int(timeout * 1000),
                "min_attempt_budget_ms": int(MIN_ATTEMPT_BUDGET * 1000),
                "budget_exhausted": True,
                "attempted": len(attempts),
                "enforcement": "per_attempt_timeout_capped_by_deadline",
            }
            raise exc
        attempt_timeout = (min(timeout, max(0.001, remaining))
                           if attempt_index > 0 or remaining < timeout else timeout)
        attempt_timeout_used = attempt_timeout
        attempt_effort = (primary_effort if attempt_index == 0
                          else effort_for_model(attempt_model))
        try:
            result = _attempt(attempt_model, prompt, mode=resolved_mode,
                              images=images, timeout=attempt_timeout,
                              transport=transport, api_key=api_key,
                              base_url=base_url, instructions=instructions,
                              max_output_tokens=max_output_tokens,
                              effort=attempt_effort,
                              expected_criteria=expected_criteria,
                              problem_type=resolved_problem_type,
                              needs_comparison=needs_comparison,
                              journal_hook=journal_hook, deadline=deadline)
        except CognitionError as exc:
            last_exception = exc
            decision = fallback_decision(exc)
            reason = str(decision.get("reason") or "")
            facts = _attempt_facts(
                exc, attempt_model, attempt_index=attempt_index + 1,
                fallback_tier=attempt_index, reasoning_effort=attempt_effort,
                fallback_reason=last_reason,
                fallback_decision_facts={"allow": bool(decision.get("allow")),
                                         "reason": reason})
            facts["attempt_timeout_ms"] = int(attempt_timeout * 1000)
            facts["budget_remaining_ms_before"] = int(max(0, remaining) * 1000)
            attempts.append(facts)
            has_next = attempt_index + 1 < len(model_attempts)
            remaining_after = deadline - time.monotonic()
            budget_exhausted = bool(
                has_next and decision.get("allow")
                and remaining_after < MIN_ATTEMPT_BUDGET)
            if not has_next or not decision.get("allow") or budget_exhausted:
                exc.attempts = attempts
                exc.fallback_allowed = bool(attempt_index > 0)
                exc.fallback_reason = reason
                exc.fallback_tier = attempt_index
                exc.configured_fallback_models = list(fallback_chain)
                exc.requested_effort = effort_for_model(requested)
                exc.runtime_provenance = _finalize_runtime(runtime_start)
                exc.budget_exhausted = bool(budget_exhausted)
                exc.wait_budget = {
                    "schema": "copilot-wait-budget/v1",
                    "total_ms": int(total_budget * 1000),
                    "elapsed_ms": int((time.monotonic() - call_started) * 1000),
                    "remaining_ms": max(0, int(remaining_after * 1000)),
                    "per_attempt_timeout_ms": int(timeout * 1000),
                    "min_attempt_budget_ms": int(MIN_ATTEMPT_BUDGET * 1000),
                    "budget_exhausted": bool(budget_exhausted),
                    "attempted": len(attempts),
                    "enforcement": "per_attempt_timeout_capped_by_deadline",
                }
                if budget_exhausted:
                    note = (f"；总等待预算 {total_budget:g}s 已耗尽"
                            f"（剩余 {max(0, remaining_after):g}s，低于最低有效尝试 "
                            f"{MIN_ATTEMPT_BUDGET:g}s），未发起下一层备用尝试")
                    if isinstance(getattr(exc, "detail", None), str) and note not in exc.detail:
                        exc.detail = str(exc.detail) + note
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
        "attempt_timeout_ms": int(attempt_timeout_used * 1000),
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
    elapsed_wait_ms = int((time.monotonic() - call_started) * 1000)
    result["total_latency_ms"] = elapsed_wait_ms
    result["wait_budget"] = {
        "schema": "copilot-wait-budget/v1",
        "total_ms": int(total_budget * 1000),
        "elapsed_ms": elapsed_wait_ms,
        "remaining_ms": max(0, int((deadline - time.monotonic()) * 1000)),
        "per_attempt_timeout_ms": int(timeout * 1000),
        "min_attempt_budget_ms": int(MIN_ATTEMPT_BUDGET * 1000),
        "budget_exhausted": False,
        "attempted": len(attempts),
        "within_budget": elapsed_wait_ms <= int(total_budget * 1000),
        "enforcement": "per_attempt_timeout_capped_by_deadline; stream_reads_check_deadline",
    }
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
        result["context_text"] = canonical_context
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
            exc.fallback_tier = int(result.get("fallback_tier") or 0)
            exc.configured_fallback_models = list(fallback_chain)
            exc.requested_effort = effort_for_model(requested)
            exc.runtime_provenance = _finalize_runtime(runtime_start)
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
        context=canonical_context, question=question, criteria=criteria,
        # 只有显式指定类型才进入指纹：auto 由问题文本确定，已隐含在问题摘要里；
        # 历史记录没有该字段，指纹仍需按原八项重算。执行反馈同理：只有提供时才
        # 进入指纹，历史记录与普通 CONSULT 保持原指纹。
        problem_type=problem_type, feedback_sha256=feedback_sha,
        reasoning_effort=effort_for_model(requested),
        review_context_sha256=review_context_sha,
        feedback_binding_sha256=str(
            (feedback_binding or {}).get("sha256") or ""))
    result["request_key"] = request_key_from_inputs(result["request_inputs"])
    result.update(_finalize_runtime(runtime_start))
    return result

def run_consult(materials: str, **kwargs) -> dict:
    """一次 Copilot CONSULT（工程现场技术咨询）。"""
    return run_sol(materials, mode="CONSULT", **kwargs)

def run_review(materials: str, **kwargs) -> dict:
    """一次 Copilot FINAL REVIEW（最终独立评审）。"""
    return run_sol(materials, mode="REVIEW", **kwargs)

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

