#!/usr/bin/env python3
"""Dot Dispatcher：OFF / EXPLICIT / AUTO 决策与发送授权边界。

AUTO 只决定“是否值得调用 Dot”，**不构成后台发送授权**。默认后台只能生成
草稿；后台发送必须另有绑定责任、目标、载荷摘要与有效期的显式授权记录。

正式评审（architecture/code/formal review）一律拒绝 Dot：SOL 主模型仍是
唯一正式评审者。本模块只写调度记录，不触碰浏览器、不调用模型。
"""

from __future__ import annotations

import os
import re
import uuid
from datetime import datetime

from dot_store import (
    DotError,
    append_jsonl,
    dot_root,
    ensure_dir,
    load_json,
    now_iso,
    parse_iso,
    scan_sensitive,
    write_json_atomic,
)

POLICY_SCHEMA = "copilot-dot-dispatch-policy/v1"
RECORD_SCHEMA = "copilot-dot-dispatch-record/v1"
MODES = ("OFF", "EXPLICIT", "AUTO")
FORMAL_REVIEW_PURPOSES = ("formal-review", "architecture-review",
                          "code-review", "review", "sol-review")
_POSITIVE = {
    "long_term_research": r"长期研究|长期跟踪|持续研究|长期目标",
    "cross_project": r"跨项目|多个项目|经验关联|跨仓库",
    "complex_product": r"产品问题|产品分析|用户体验|增长研究|体验研究",
    "competitor": r"竞品|市场趋势|公开市场|行业趋势",
    "unresolved": r"长期未解决|未解决问题|遗留问题|长期未决",
    "complex_failure": r"复杂故障|疑难|补充分析|难排查",
    "evidence_challenge": r"独立认知|认知挑战|挑战方案|补充意见",
    "delivery_link": r"交付结果|目标关联|长期目标关联|复盘",
}
_NEGATIVE = {
    "mechanical": r"机械任务|简单修改|纯执行|无脑|只改一行",
    "local_fact": r"本地事实|读取文件|查看路径|版本号是多少|查一下代码",
    "sufficient_evidence": r"证据充足|已经确认|无需外部|已有结论",
    "pure_code": r"纯代码|编译|构建|跑测试|执行构建",
    "duplicate": r"重复任务|已经问过|同样的问题",
}
_SENSITIVE_HINTS = ("敏感", "密钥", "密码", "token", "cookie", "凭据")


def policy_path(root: str | None = None) -> str:
    return os.path.join(root or dot_root(), "dispatch", "policy.json")


def records_dir(root: str | None = None) -> str:
    return os.path.join(root or dot_root(), "dispatch", "records")


def records_log(root: str | None = None) -> str:
    return os.path.join(root or dot_root(), "dispatch", "records.jsonl")


def load_policy(root: str | None = None) -> dict:
    data = load_json(policy_path(root), {
        "schema": POLICY_SCHEMA,
        "mode": "AUTO",
        "updated_at": None,
        "background_authorizations": [],
        "history": [],
    })
    data.setdefault("background_authorizations", [])
    data.setdefault("history", [])
    return data


def save_policy(root: str | None, policy: dict) -> str:
    policy["schema"] = POLICY_SCHEMA
    policy["updated_at"] = now_iso()
    return write_json_atomic(policy_path(root), policy)


def set_mode(root: str | None, mode: str, *, by: str = "user",
             reason: str = "") -> dict:
    mode = str(mode or "").upper()
    if mode not in MODES:
        raise DotError(f"未知调度模式：{mode}")
    policy = load_policy(root)
    if policy.get("mode") != mode:
        policy["history"].append({
            "at": now_iso(), "op": "set_mode", "by": by,
            "before": policy.get("mode"), "after": mode, "reason": reason,
        })
        policy["mode"] = mode
        save_policy(root, policy)
    return {"mode": mode, "policy": policy}


def _scan_text(text: str) -> list[dict]:
    return scan_sensitive(str(text or ""))


def _signals(text: str) -> dict:
    found = {}
    for name, pattern in _POSITIVE.items():
        if re.search(pattern, text, re.I):
            found[name] = True
    for name, pattern in _NEGATIVE.items():
        if re.search(pattern, text, re.I):
            found[name] = True
    return found


def decide(root: str | None = None, *, task_id: str, task_kind: str = "",
           risk: str = "medium", complexity: str = "",
           purpose: str = "consult", text: str = "",
           foreground: bool = True, explicit_request: bool = False,
           responsibility_id: str = "", context_refs=None,
           mode: str = "") -> dict:
    root = root or dot_root()
    policy = load_policy(root)
    selected = str(mode or policy.get("mode") or "AUTO").upper()
    if selected not in MODES:
        raise DotError(f"未知调度模式：{selected}")
    findings = _scan_text(text)
    signals = _signals(text)
    decision = "skip"
    reason = ""
    status = "skipped"
    outbound_policy = "foreground-authorized" if foreground else \
        "background-draft-only"
    send_allowed = bool(foreground)
    positives = [name for name in _POSITIVE if signals.get(name)]
    negatives = [name for name in _NEGATIVE if signals.get(name)]
    if selected == "OFF":
        reason = "mode_off"
    elif purpose in FORMAL_REVIEW_PURPOSES:
        decision = "deny"
        status = "denied"
        send_allowed = False
        reason = "sol_required：正式评审只能由 SOL 主模型完成"
    elif findings:
        decision = "deny"
        status = "denied"
        send_allowed = False
        reason = "sensitive_blocked：" + ",".join(
            sorted({item["kind"] for item in findings}))
    elif any(hint.lower() in str(text).lower() for hint in _SENSITIVE_HINTS):
        decision = "deny"
        status = "denied"
        send_allowed = False
        reason = "sensitive_hint"
    elif selected == "EXPLICIT" and not explicit_request:
        reason = "explicit_only"
    elif negatives and not explicit_request:
        reason = "low_value：" + ",".join(negatives)
    elif selected == "AUTO" and not positives and not explicit_request:
        reason = "no_positive_signal"
    else:
        decision = "call"
        status = "recommended" if send_allowed else "draft_only"
        reason = ("explicit_request" if explicit_request
                  else "signals：" + ",".join(positives))
    if decision == "call" and not send_allowed:
        reason += "；后台仅生成草稿，发送需责任+载荷+有效期显式授权"
    record = {
        "schema": RECORD_SCHEMA,
        "record_id": "DSP-" + uuid.uuid4().hex[:12],
        "at": now_iso(),
        "dispatch_decision": decision,
        "decision_reason": reason,
        "responsibility_id": responsibility_id,
        "task_id": task_id,
        "selected_mode": selected,
        "task_kind": task_kind,
        "risk": risk,
        "complexity": complexity,
        "purpose": purpose,
        "context_refs": list(context_refs or []),
        "signals": positives,
        "negative_signals": negatives,
        "outbound_policy": outbound_policy if decision == "call" else "none",
        "send_allowed": bool(send_allowed and decision == "call"),
        "request_id": "",
        "dispatch_status": status,
        "sensitive_findings": sorted({item["kind"] for item in findings}),
        "foreground": bool(foreground),
        "explicit_request": bool(explicit_request),
    }
    ensure_dir(records_dir(root))
    write_json_atomic(os.path.join(records_dir(root),
                                   record["record_id"] + ".json"), record)
    append_jsonl(records_log(root), {
        "at": record["at"], "record_id": record["record_id"],
        "event": "decide", "decision": decision, "status": status,
        "reason": reason, "task_id": task_id,
        "responsibility_id": responsibility_id,
    })
    return record


def attach_request(root: str | None, record_id: str, request_id: str) -> dict:
    root = root or dot_root()
    path = os.path.join(records_dir(root), f"{record_id}.json")
    record = load_json(path, None, required=True)
    record["request_id"] = request_id
    record["attached_at"] = now_iso()
    record["dispatch_status"] = ("prepared" if record.get("send_allowed")
                                 else "draft_prepared")
    write_json_atomic(path, record)
    append_jsonl(records_log(root), {
        "at": now_iso(), "record_id": record_id, "event": "attach_request",
        "request_id": request_id, "status": record["dispatch_status"],
    })
    return record


def show_record(root: str | None, record_id: str) -> dict:
    path = os.path.join(records_dir(root), f"{record_id}.json")
    return load_json(path, None, required=True)


def list_records(root: str | None = None, *, limit: int = 100) -> list[dict]:
    directory = records_dir(root)
    if not os.path.isdir(directory):
        return []
    rows = []
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".json"):
            continue
        try:
            rows.append(load_json(os.path.join(directory, name), {}))
        except DotError:
            continue
    rows.sort(key=lambda item: item.get("at") or "")
    return rows[-max(1, int(limit)):]


def authorize_background(root: str | None = None, *, responsibility_id: str,
                         dot_id: str, chat_id: str, payload_sha256: str,
                         expires_at: str, by: str = "user",
                         note: str = "") -> dict:
    """登记后台发送授权：必须绑定责任、目标、载荷摘要与有效期。"""
    if not responsibility_id or not dot_id or not chat_id or not payload_sha256:
        raise DotError("后台发送授权必须绑定责任、dot、chat 与载荷摘要")
    if not expires_at:
        raise DotError("后台发送授权必须给 expires_at")
    parse_iso(expires_at)
    policy = load_policy(root)
    authorization = {
        "authorization_id": "AUTH-" + uuid.uuid4().hex[:12],
        "responsibility_id": responsibility_id,
        "dot_id": dot_id,
        "chat_id": chat_id,
        "payload_sha256": payload_sha256,
        "expires_at": expires_at,
        "by": by,
        "note": note,
        "created_at": now_iso(),
    }
    policy["background_authorizations"].append(authorization)
    save_policy(root, policy)
    return authorization


def revoke_background(root: str | None, authorization_id: str, *,
                      by: str = "user", reason: str = "") -> dict:
    policy = load_policy(root)
    for item in policy.get("background_authorizations") or []:
        if item.get("authorization_id") == authorization_id:
            if item.get("revoked_at"):
                return {"revoked": False, "item": item,
                        "reason": "already_revoked"}
            item["revoked_at"] = now_iso()
            item["revoked_by"] = by
            item["revoke_reason"] = reason
            save_policy(root, policy)
            return {"revoked": True, "item": item}
    raise DotError(f"授权不存在：{authorization_id}")


def check_background_authorization(root: str | None, *, responsibility_id: str,
                                   dot_id: str, chat_id: str,
                                   payload_sha256: str) -> dict:
    policy = load_policy(root)
    now = datetime.now().astimezone()
    for item in policy.get("background_authorizations") or []:
        if item.get("revoked_at"):
            continue
        if item.get("responsibility_id") != responsibility_id:
            continue
        if item.get("dot_id") != dot_id or item.get("chat_id") != chat_id:
            continue
        if item.get("payload_sha256") != payload_sha256:
            continue
        try:
            if parse_iso(item.get("expires_at")) <= now:
                continue
        except DotError:
            continue
        return {"authorized": True, "authorization": item}
    return {"authorized": False}
