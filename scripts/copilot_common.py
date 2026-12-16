#!/usr/bin/env python3
"""Copilot copilot_common module (V13.0.0 refactor)."""
from __future__ import annotations

import hashlib
import json
import re

_FENCE = re.compile(r"```[ \t]*[A-Za-z0-9_+.-]*[ \t]*\r?\n?(.*?)```", re.S)
MAX_ERROR_DETAIL = 500
def _canonical_text(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
def _sha256_text(value: object) -> str:
    text = str(value or "").strip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""
def _sha256_json(value: object) -> str:
    """规范化 JSON 摘要：用于可从落盘组件确定性重算的绑定关系。"""
    return hashlib.sha256(
        _canonical_text(value).encode("utf-8")).hexdigest()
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
def _no_duplicates(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"duplicate key {key!r}")
        seen[key] = value
    return seen
def normalize_request_text(value: object) -> str:
    """请求文本的唯一规范化口径：只去除首尾空白，不折叠内部换行/空格。

    请求指纹、提示词、持久化 question_text/context_text 与历史重放统一使用同一
    规范文本；不采用会改写内部内容的 normalize_context_text。
    """
    return str(value or "").strip()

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
