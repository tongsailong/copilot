#!/usr/bin/env python3
"""Copilot CLI copilot_records module (V13.0.0 split)."""
from __future__ import annotations

import hashlib
import json
import os
import sol_call as SC
from copilot_cli_common import (CliFsError, __version__, _stamp)
from copilot_render import (render_markdown)

def _cli_provenance() -> dict:
    """Default provenance resolves the CLI entry path (supports tests patching CS.__file__)."""
    import sys as _sys
    cli = _sys.modules.get("copilot_sol")
    path = getattr(cli, "__file__", None) if cli is not None else None
    return SC.runtime_provenance(os.path.abspath(path or __file__))


def write_failure(out_dir: str, *, mode: str, exc: Exception,
                  materials: str, candidate: dict | None,
                  model: str, request_key: str = "",
                  extra: dict | None = None) -> str:
    """失败也留证据：只记录事实，不写 verdict（失败不能被当成裁定）。

    如果失败发生在**收到回复之后**（身份不符、解析失败、候选回显不符），已收到的
    原文与摘要同样落盘：失败不销毁证据。
    """
    attempts = [item for item in (getattr(exc, "attempts", []) or [])
                if isinstance(item, dict)]
    # 失败记录也必须如实写出“实际打到了哪个模型、是否发生兜底”：把这两个字段写死
    # 成空 / False，会让一次兜底失败看起来像一次主模型失败。
    actual = str(getattr(exc, "model_resolved", "") or "")
    attempted_models = [str(item.get("model") or "") for item in attempts]
    fallback_used = any(attempted != model for attempted in attempted_models)
    fallback_tier = getattr(exc, "fallback_tier", None)
    if not isinstance(fallback_tier, int):
        tiers = [item.get("fallback_tier") for item in attempts
                 if isinstance(item.get("fallback_tier"), int)]
        fallback_tier = (tiers[-1] if tiers
                         else max(len(attempts) - 1, 0))
    fallback_model = (attempted_models[-1]
                      if fallback_used and attempted_models else "")
    provenance = getattr(exc, "runtime_provenance", None)
    if not isinstance(provenance, dict) or not provenance.get("runtime_modules"):
        provenance = _cli_provenance()
    configured_fallback = getattr(exc, "configured_fallback_models", None)
    if not isinstance(configured_fallback, list):
        configured_fallback = []
    requested_effort = str(getattr(exc, "requested_effort", "") or "")
    if not requested_effort:
        try:
            requested_effort = SC.effort_for_model(model)
        except SC.CognitionError:
            requested_effort = ""
    record = {
        "schema": SC.SCHEMA_VERSION,
        "mode": mode,
        "ok": False,
        "requested_model": model,
        "actual_model": actual,
        "fallback_used": fallback_used,
        "fallback_model": fallback_model,
        "fallback_tier": int(fallback_tier),
        "configured_fallback_models": [str(item) for item in configured_fallback],
        "requested_effort": requested_effort,
        "fallback_allowed": bool(getattr(exc, "fallback_allowed", False)),
        "fallback_reason": str(getattr(exc, "fallback_reason", "") or ""),
        "response_valid": False,
        "attempts": attempts,
        "attempts_count": len(attempts),
        "model_attempt_order": attempted_models,
        "error": str(getattr(exc, "code", "") or type(exc).__name__),
        "error_class": str(getattr(exc, "error_class", "") or ""),
        "budget_exhausted": bool(getattr(exc, "budget_exhausted", False)),
        "http_status": getattr(exc, "http_status", None),
        "detail": str(getattr(exc, "detail", "") or ""),
        "materials_sha256": hashlib.sha256(materials.encode("utf-8")).hexdigest(),
        "candidate_sha256": str((candidate or {}).get("candidate_sha256") or ""),
        "request_key": request_key,
        "copilot_version": __version__,
        "failed_at": _stamp(),
        **provenance,
    }
    reply_text = getattr(exc, "reply_text", "")
    if isinstance(reply_text, str) and reply_text:
        record["reply_text"] = reply_text
        record["reply_sha256"] = str(getattr(exc, "reply_sha256", "") or "")
        record["reply_chars"] = len(reply_text)
        # 失败原文可能来自上游正文、HTTP 响应体或响应信封：来源必须写明，
        # 不能把“解析失败时保存的响应体”当成模型原文。
        record["reply_source"] = str(getattr(exc, "reply_source", "") or "")
    config = getattr(exc, "reasoning_config", None)
    if isinstance(config, dict):
        record["reasoning_config"] = dict(config)
        record["reasoning_effort"] = str(
            config.get("resolved_effort") or config.get("serialized_effort") or "")
        record["reasoning_mode"] = SC.REASONING_MODE
        if getattr(exc, "request_sha256", ""):
            record["request_sha256"] = str(exc.request_sha256)
        elif config.get("request_sha256"):
            record["request_sha256"] = str(config.get("request_sha256"))
    if getattr(exc, "response_id", ""):
        record["response_id"] = str(exc.response_id)
    wait_budget = getattr(exc, "wait_budget", None)
    if isinstance(wait_budget, dict):
        record["wait_budget"] = dict(wait_budget)
    # 中性身份块与成功记录同形；失败也如实写出打到哪个模型、是否兜底。
    record["model_identity"] = {
        "requested_model": model,
        "actual_model": actual,
        "fallback_used": fallback_used,
        "identity_valid": None,
        "response_valid": False,
        "reply_sha256": str(record.get("reply_sha256") or ""),
    }
    for key, value in (extra or {}).items():
        if value is not None:
            record.setdefault(key, value)
    stem = f"{_cli_stamp()}-{mode.lower()}-failed-{record['materials_sha256'][:8]}"
    payload = json.dumps(record, ensure_ascii=False, indent=1,
                         sort_keys=True) + "\n"
    index = 0
    while True:
        candidate = stem if index == 0 else f"{stem}-{index}"
        path = os.path.join(out_dir, candidate + ".json")
        try:
            _write_exclusive(path, payload)
            return path
        except FileExistsError:
            # 并发/同秒冲突：换下一个唯一名字，绝不覆盖既有失败记录。
            index += 1
            continue
        except OSError as exc:
            raise CliFsError(f"失败记录写入失败：{path}：{exc}") from None


def _write_exclusive(path: str, text: str) -> None:
    """排他创建并写入完整内容；路径已存在抛出 FileExistsError，不覆盖历史。"""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    created = True
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        created = False
    finally:
        if created:
            try:
                os.unlink(path)
            except OSError:
                pass


def unique_stem(out_dir: str, stem: str) -> str:
    """兼容查询：返回当前未被占用的自动记录名（真正写入仍用排他创建）。"""
    candidate = stem
    index = 1
    while os.path.exists(os.path.join(out_dir, candidate + ".json")):
        index += 1
        candidate = f"{stem}-{index}"
    return candidate


def _cli_stamp() -> str:
    import sys as _sys
    cli = _sys.modules.get("copilot_sol")
    fn = getattr(cli, "_stamp", None) if cli is not None else None
    return fn() if callable(fn) else _stamp()


def write_record(out_dir: str, record: dict, *, name: str = "") -> tuple[str, str]:
    mode = str(record.get("mode") or "consult").lower()
    digest = str(record.get("prompt_sha256")
                 or record.get("materials_sha256") or "")[:8]
    base_stem = name or f"{_cli_stamp()}-{mode}-{digest}"
    # 记录自报调用器版本：历史记录与当前制品的证据要能区分（例如三态夹具）。
    record.setdefault("copilot_version", __version__)
    # 调用记录已有调用开始时捕获的完整模块快照时保留它（含调用期间稳定性
    # 结果），不能用写入时刻覆盖；缺失时（历史/合成记录）补当前 CLI 来源。
    if not (isinstance(record.get("runtime_modules"), dict)
            and record.get("runtime_modules")
            and str(record.get("runtime_modules_sha256") or "")):
        record.update(_cli_provenance())
    payload = json.dumps(record, ensure_ascii=False, indent=1,
                         sort_keys=True) + "\n"
    markdown = render_markdown(record)
    index = 0
    while True:
        stem = base_stem if index == 0 else f"{base_stem}-{index}"
        json_path = os.path.join(out_dir, stem + ".json")
        md_path = os.path.join(out_dir, stem + ".md")
        try:
            _write_exclusive(json_path, payload)
        except FileExistsError:
            if name:
                # 显式同名：明确拒绝覆盖，不静默改写历史记录。
                raise CliFsError(
                    f"调用记录已存在，拒绝覆盖：{json_path}") from None
            index += 1
            continue
        except OSError as exc:
            # 记录写入失败不是成功：调用方据此返回 7，且不把 journal 标成 completed。
            raise CliFsError(f"调用记录写入失败：{json_path}：{exc}") from None
        try:
            _write_exclusive(md_path, markdown)
        except FileExistsError:
            try:
                os.unlink(json_path)
            except OSError:
                pass
            raise CliFsError(
                f"调用报告已存在，拒绝覆盖：{md_path}") from None
        except OSError as exc:
            try:
                os.unlink(json_path)
            except OSError:
                pass
            raise CliFsError(f"调用记录写入失败：{md_path}：{exc}") from None
        return json_path, md_path


