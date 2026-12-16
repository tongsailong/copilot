#!/usr/bin/env python3
"""Copilot copilot_payload module (V13.0.0 refactor)."""
from __future__ import annotations

from copilot_policy import BENIGN_OUTPUT_TYPES, CognitionUsageError, DEFAULT_MAX_OUTPUT_TOKENS, TOOL_KEYS, UNSUPPORTED_PARAMS, _safe_detail, assert_reasoning_pinned, effort_for_model, normalize_mode, resolve_model, validate_effort
from copilot_inputs import validate_materials
from copilot_visual import _payload_input, validate_images
from copilot_prompts import MODE_INSTRUCTIONS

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
