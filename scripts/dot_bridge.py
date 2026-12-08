#!/usr/bin/env python3
"""Chrome Dot Bridge：文件交接请求/结果、状态机、单次发送许可与长回复校验。

Copilot 不直接调用浏览器。它只生成不可变请求信封；ZCode 主 Agent 在显式
`profile + tabId` 下执行，并写回结果信封。状态机：

    PREPARED → SENT → WAITING → RECEIVED → RECORDED → DISPOSED
    异常：SEND_UNKNOWN / FAILED / NEEDS_USER / PAUSED

防重发是硬约束：

* 点击前必须原子消耗 `single_send_permit`；消耗后任何路径都不得回到可发送状态；
* SEND_UNKNOWN 只允许在原会话按 marker + 规范化载荷摘要对账，永不自动重发；
* 同一 `intent_hash` 未终结时不得用新 request_id 绕过；
* 结果迟到可推进状态，但不能把状态回退。
"""

from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timedelta

import dot_store as STORE
from dot_store import (
    DotConflict,
    DotError,
    DotNeedsUser,
    append_jsonl,
    canonical_json,
    classify_error,
    dot_root,
    ensure_dir,
    load_json,
    new_request_id,
    normalize_message,
    now_iso,
    parse_iso,
    scan_sensitive,
    sha256_file,
    sha256_text,
    write_json_atomic,
)

REQUEST_SCHEMA = "copilot-dot-request/v1"
RESULT_SCHEMA = "copilot-dot-result/v1"
REQUEST_KINDS = ("CONSULT", "ASSIGN", "UPDATE", "STATUS",
                 "GUIDANCE", "POST_PASS_REVIEW")
REQUEST_STATES = (
    "PREPARED", "SENT", "WAITING", "RECEIVED", "RECORDED", "DISPOSED",
    "SEND_UNKNOWN", "FAILED", "NEEDS_USER", "PAUSED",
)
FINAL_STATES = ("DISPOSED",)
_ACTIVE_FOR_INTENT = ("PREPARED", "SENT", "WAITING", "RECEIVED", "RECORDED",
                      "SEND_UNKNOWN", "NEEDS_USER", "PAUSED")
_TRANSITIONS = {
    "PREPARED": {"SENT", "SEND_UNKNOWN", "FAILED", "NEEDS_USER", "PAUSED"},
    "SENT": {"WAITING", "RECEIVED", "SEND_UNKNOWN", "FAILED", "NEEDS_USER",
             "PAUSED"},
    "WAITING": {"RECEIVED", "FAILED", "NEEDS_USER", "PAUSED"},
    "SEND_UNKNOWN": {"WAITING", "FAILED", "NEEDS_USER", "PAUSED"},
    "RECEIVED": {"RECORDED", "PAUSED"},
    "RECORDED": {"DISPOSED"},
    "NEEDS_USER": {"PAUSED", "DISPOSED"},
    "FAILED": {"DISPOSED", "PAUSED"},
    "PAUSED": {"NEEDS_USER", "DISPOSED"},
    "DISPOSED": set(),
}
_ERROR_CLASSES = ("QUOTA", "COMPETITION", "POLICY", "PLATFORM", "AUTH",
                  "UNKNOWN")
_DISPOSITIONS = ("accepted", "rejected", "tracking", "continue")


def requests_dir(root: str | None = None) -> str:
    return os.path.join(root or dot_root(), "bridge", "requests")


def results_dir(root: str | None = None) -> str:
    return os.path.join(root or dot_root(), "bridge", "results")


def request_path(root: str | None, request_id: str) -> str:
    return os.path.join(requests_dir(root), f"{request_id}.json")


def load_request(root: str | None, request_id: str) -> dict:
    return load_json(request_path(root, request_id), None, required=True)


def save_request(root: str | None, request: dict) -> str:
    request["updated_at"] = now_iso()
    return write_json_atomic(request_path(root, request.get("request_id")),
                             request)


def _history(request: dict, *, before: str, after: str, by: str,
             note: str = "", evidence: str = "") -> None:
    request.setdefault("history", []).append({
        "at": now_iso(),
        "from": before,
        "to": after,
        "by": by,
        "note": note,
        "evidence": evidence,
    })


def _assert_transition(request: dict, target: str, *, via_result: bool = False):
    current = request.get("state")
    if current == target:
        return
    if target not in _TRANSITIONS.get(current, set()):
        raise DotConflict(f"不允许的 Bridge 迁移：{current} → {target}")
    if target == "SENT":
        permit = request.get("single_send_permit") or {}
        if permit.get("state") != "consumed":
            raise DotConflict("发送前必须消耗单次发送许可；结果不能直接声明 SENT")
        if not (request.get("outbound") or {}).get("send_allowed"):
            raise DotConflict("请求未获发送授权，不能进入 SENT")


def _foreground_policy_valid(policy: str) -> bool:
    return policy in ("foreground-authorized", "background-authorized",
                      "background-draft-only")


def _authorization_record(root: str | None, *, responsibility_id: str,
                          dot_id: str, chat_id: str, payload_sha: str) -> dict:
    policy = load_json(os.path.join(root or dot_root(), "dispatch",
                                    "policy.json"),
                       {"schema": "copilot-dot-dispatch-policy/v1"})
    now = datetime.now().astimezone()
    for item in policy.get("background_authorizations") or []:
        if item.get("revoked_at"):
            continue
        if item.get("responsibility_id") != responsibility_id:
            continue
        if item.get("dot_id") != dot_id or item.get("chat_id") != chat_id:
            continue
        if item.get("payload_sha256") != payload_sha:
            continue
        try:
            if parse_iso(item.get("expires_at")) <= now:
                continue
        except DotError:
            continue
        return item
    return {}


def prepare(root: str | None = None, *, kind: str, dot_id: str, chat_id: str,
            display_name: str = "", profile: str = "google-chrome",
            tab_id: int | str = "", message: str,
            responsibility_id: str = "", task_id: str = "",
            policy: str = "foreground-authorized", foreground: bool = True,
            priority: str = "decision", timeout_s: float = 180,
            stability_window_s: float = 30, min_reads: int = 3,
            min_reply_chars: int = 0, request_id: str = "",
            update_id: str = "", refs=None, sections=None,
            end_marker: str = "", background_authorization_id: str = "",
            dedupe_key: str = "") -> dict:
    """创建不可变请求信封；不触碰浏览器，不做任何发送。"""
    root = root or dot_root()
    if kind not in REQUEST_KINDS:
        raise DotError(f"未知请求类型：{kind}")
    if not dot_id or not chat_id:
        raise DotError("请求必须显式指定 dot_id 与 chat_id")
    if not str(tab_id).strip():
        raise DotError("请求必须显式指定受控 tab_id")
    if not _foreground_policy_valid(policy):
        raise DotError(f"未知外发策略：{policy}")
    body = normalize_message(message)
    if not body:
        raise DotError("消息不能为空")
    findings = scan_sensitive(body)
    if findings:
        kinds = sorted({item["kind"] for item in findings})
        raise DotError("出站消息命中敏感模式，拒绝创建请求："
                       + ", ".join(kinds))
    request_id = request_id or new_request_id()
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{5,80}$", request_id):
        raise DotError("request_id 格式不合法")
    path = request_path(root, request_id)
    dedupe_key = str(dedupe_key or "").strip()
    if dedupe_key:
        # 业务键对账优先于 request_id 冲突：崩溃后重入必须复用既有请求，
        # 终态请求同样占位，不能被新 request_id 绕过（F1）。
        for existing in list_requests(root):
            if existing.get("dedupe_key") == dedupe_key:
                return {
                    "created": False,
                    "reason": "dedupe_key_already_used",
                    "request": existing,
                    "path": request_path(root, existing.get("request_id")),
                    "note": "同一业务键已有请求（含终态）；不得重复创建或外发",
                }
    if os.path.exists(path):
        raise DotConflict(f"request_id 已存在：{request_id}")
    marker = f"[COPILOT-REQ:{request_id}]"
    if marker in body:
        raise DotError("消息正文不得预先包含 marker")
    text = f"{marker}\n{body}"
    payload_sha = sha256_text(normalize_message(text))
    send_allowed = False
    authorization_id = ""
    if policy == "foreground-authorized":
        send_allowed = bool(foreground)
    elif policy == "background-authorized":
        authorization = _authorization_record(
            root, responsibility_id=responsibility_id, dot_id=dot_id,
            chat_id=chat_id, payload_sha=payload_sha)
        if authorization:
            send_allowed = True
            authorization_id = authorization.get("authorization_id") or ""
        elif background_authorization_id:
            # 显式给出 id 仍必须能在策略中复核，防止调用方自证。
            authorization = _authorization_record(
                root, responsibility_id=responsibility_id, dot_id=dot_id,
                chat_id=chat_id, payload_sha=payload_sha)
            if not authorization:
                send_allowed = False
    intent_hash = sha256_text(canonical_json({
        "kind": kind,
        "responsibility_id": responsibility_id,
        "dot_id": dot_id,
        "chat_id": chat_id,
        # 意图摘要只用正文，不含随机 request_id/marker；否则新 request_id
        # 就能绕过“同一意图未终结”检查。
        "body_sha256": sha256_text(normalize_message(body)),
        "update_id": update_id,
    }))
    for existing in list_requests(root):
        if existing.get("intent_hash") != intent_hash:
            continue
        if existing.get("state") in _ACTIVE_FOR_INTENT:
            return {
                "created": False,
                "reason": "intent_already_pending",
                "request": existing,
                "path": request_path(root, existing.get("request_id")),
                "note": "同一意图已有未终结请求；不得用新 request_id 绕过",
            }
    request = {
        "schema": REQUEST_SCHEMA,
        "request_id": request_id,
        "kind": kind,
        "responsibility_id": responsibility_id,
        "task_id": task_id,
        "update_id": update_id,
        "dot_identity": {"dot_id": dot_id, "chat_id": chat_id,
                         "display_name": display_name},
        "browser": {"profile": profile, "tab_id": tab_id},
        "message": {
            "text": text,
            "body": body,
            "marker": marker,
            "sha256": payload_sha,
            "normalized_sha256": payload_sha,
            "min_reply_chars": int(min_reply_chars),
        },
        "await": {
            "mode": "reply",
            "timeout_s": float(timeout_s),
            "stability_window_s": float(stability_window_s),
            "min_reads": int(min_reads),
        },
        "sections_expected": [str(item) for item in (sections or [])
                              if str(item).strip()],
        "end_marker": str(end_marker or ""),
        "outbound": {
            "policy": policy,
            "sensitive_scan": "passed",
            "send_allowed": send_allowed,
            "background_authorization_id": authorization_id,
            "refs": list(refs or []),
        },
        "intent_hash": intent_hash,
        "dedupe_key": dedupe_key,
        "single_send_permit": {
            "state": "unused",
            "permit_id": "PERMIT-" + uuid.uuid4().hex[:12],
            "consumed_at": None,
            "consumed_by": None,
        },
        "state": "PREPARED",
        "result_ids": [],
        "reply": {},
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "history": [{
            "at": now_iso(), "from": None, "to": "PREPARED",
            "by": "copilot", "note": "请求信封创建；未触碰浏览器",
            "evidence": "",
        }],
    }
    ensure_dir(requests_dir(root))
    write_json_atomic(path, request)
    STORE.queue_add(root, kind="bridge", ref=request_id,
                    priority=priority if send_allowed else "consult",
                    profile=profile, tab_id=tab_id,
                    note="可发送" if send_allowed else "仅草稿，禁止发送")
    return {"created": True, "request": request, "path": path,
            "send_allowed": send_allowed}


def reevaluate_send_authorization(root: str | None,
                                  request_id: str) -> dict:
    """后台发送前复核授权：只允许 PREPARED 且许可未消耗时打开 send_allowed。

    授权必须已在 dispatch 策略中按 责任 + dot/chat + 载荷摘要 + 有效期 登记。
    本函数只做复核与落盘，不发消息、不消耗许可。
    """
    root = root or dot_root()
    request = load_request(root, request_id)
    if request.get("state") != "PREPARED":
        raise DotConflict(
            f"只有 PREPARED 可复核发送授权，当前 {request.get('state')}")
    permit = (request.get("single_send_permit") or {}).get("state")
    if permit == "consumed":
        raise DotConflict("发送许可已消耗，不得再打开发送授权")
    outbound = request.setdefault("outbound", {})
    if outbound.get("policy") != "background-authorized":
        raise DotError("只有 background-authorized 请求需要此复核")
    authorization = _authorization_record(
        root,
        responsibility_id=request.get("responsibility_id") or "",
        dot_id=(request.get("dot_identity") or {}).get("dot_id") or "",
        chat_id=(request.get("dot_identity") or {}).get("chat_id") or "",
        payload_sha=(request.get("message") or {}).get("sha256") or "")
    if not authorization:
        outbound["send_allowed"] = False
        save_request(root, request)
        return {"authorized": False, "request": request,
                "reason": "授权记录不匹配或已过期/撤销"}
    outbound["send_allowed"] = True
    outbound["background_authorization_id"] = (
        authorization.get("authorization_id") or "")
    _history(request, before="PREPARED", after="PREPARED", by="copilot",
             note="后台发送授权复核通过；仍未发送",
             evidence=authorization.get("authorization_id") or "")
    save_request(root, request)
    return {"authorized": True, "request": request,
            "authorization": authorization}


def enable_foreground(root: str | None = None, request_id: str = "",
                      note: str = "") -> dict:
    """把既有草稿标记为“前台可发送”；仍不发消息、不消耗许可。

    只允许 `foreground-authorized` 且许可未消耗的 PREPARED 请求。后台策略不能
    用本函数升级为可发送（必须走 dispatch 的责任级授权复核）。
    """
    root = root or dot_root()
    request = load_request(root, request_id)
    if request.get("state") != "PREPARED":
        raise DotConflict(
            f"只有 PREPARED 可开启前台发送，当前 {request.get('state')}")
    permit = (request.get("single_send_permit") or {}).get("state")
    if permit == "consumed":
        raise DotConflict("发送许可已消耗，不得再打开发送授权")
    outbound = request.setdefault("outbound", {})
    if outbound.get("policy") != "foreground-authorized":
        raise DotError("只有 foreground-authorized 请求可开启前台发送")
    outbound["send_allowed"] = True
    _history(request, before="PREPARED", after="PREPARED", by="copilot",
             note=note or "前台会话：主代理开启发送（仍未发送、未消耗许可）")
    save_request(root, request)
    return request


def consume_permit(root: str | None, request_id: str, holder: str) -> dict:
    """点击前原子消耗单次发送许可；此后请求永不再可发送。"""
    root = root or dot_root()
    if not str(holder or "").strip():
        raise DotError("消耗发送许可必须带执行者 token")
    path = request_path(root, request_id)
    guard = path + ".guard"
    if STORE.fcntl is None:  # pragma: no cover
        raise DotConflict("缺少 fcntl，无法安全消耗发送许可")
    with STORE._Guard(guard):
        request = load_request(root, request_id)
        if request.get("state") != "PREPARED":
            raise DotConflict(f"只有 PREPARED 可消耗许可，当前 {request.get('state')}")
        if not (request.get("outbound") or {}).get("send_allowed"):
            raise DotConflict("请求未获发送授权，拒绝消耗发送许可")
        permit = request.setdefault("single_send_permit", {})
        if permit.get("state") == "consumed":
            raise DotConflict(
                "单次发送许可已被消耗；只能对账，不能再次发送")
        permit["state"] = "consumed"
        permit["consumed_at"] = now_iso()
        permit["consumed_by"] = holder
        request["write_in_flight"] = True
        request["execution_holder"] = holder
        _history(request, before="PREPARED", after="PREPARED", by="agent",
                 note="单次发送许可已消耗；点击前持久化", evidence="")
        save_request(root, request)
        return request


def clear_write(root: str | None, request_id: str, holder: str,
                note: str = "") -> dict:
    root = root or dot_root()
    request = load_request(root, request_id)
    if request.get("execution_holder") not in (None, "", holder):
        raise DotConflict("只有当前执行者可结束在途写操作")
    request["write_in_flight"] = False
    _history(request, before=request.get("state"), after=request.get("state"),
             by="agent", note=note or "写操作结束", evidence="")
    save_request(root, request)
    return request


def _result_copy_path(root: str | None, request_id: str,
                      result_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", result_id)
    return os.path.join(results_dir(root), f"{request_id}.{safe}.json")


def _identity_ok(request: dict, result: dict) -> None:
    expected = request.get("dot_identity") or {}
    if (str(result.get("observed_dot_id") or "") != expected.get("dot_id")
            or str(result.get("observed_chat_id") or "") !=
            expected.get("chat_id")):
        raise DotError("结果身份与请求不匹配（wrong_dot/wrong_chat），拒绝 ingest")
    browser = request.get("browser") or {}
    if str(result.get("tab_id") or "") != str(browser.get("tab_id")):
        raise DotError("结果 tab_id 与请求不匹配（wrong_tab），拒绝 ingest")
    if str(result.get("profile") or browser.get("profile") or "") != str(
            browser.get("profile") or ""):
        raise DotError("结果 profile 与请求不匹配，拒绝 ingest")


def _resolve_reply_path(reply: dict, base_dir: str) -> str:
    raw = str(reply.get("text_path") or "")
    if not raw:
        raise DotError("RECEIVED 结果必须提供 reply.text_path")
    path = raw if os.path.isabs(raw) else os.path.join(base_dir, raw)
    if not os.path.exists(path):
        raise DotError(f"回复原文不存在：{path}")
    return path


def _duplicate_paragraphs(text: str) -> list[str]:
    seen: dict[str, int] = {}
    duplicates = []
    for block in re.split(r"\n\s*\n", text):
        normalized = re.sub(r"\s+", "", block)
        if len(normalized) < 12:
            continue
        seen[normalized] = seen.get(normalized, 0) + 1
        if seen[normalized] == 2:
            duplicates.append(normalized[:40])
    return duplicates


def verify_reply(reply: dict, base_dir: str, *, await_spec: dict,
                 message: dict, sections_expected=None,
                 end_marker: str = "") -> dict:
    """校验长回复：文件/SHA/长度/稳定性/停止控件/截断/重复/章节。"""
    problems: list[str] = []
    path = _resolve_reply_path(reply, base_dir)
    actual_sha = sha256_file(path)
    claimed_sha = str(reply.get("sha256") or "")
    if not claimed_sha:
        problems.append("缺少回复 SHA-256")
    elif claimed_sha != actual_sha:
        problems.append("回复 SHA-256 与文件不一致")
    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read()
    if int(reply.get("length") or -1) != len(text):
        if int(reply.get("utf16_length") or -1) != len(text.encode("utf-16-le")) // 2:
            problems.append("回复长度与文件不一致")
    stability = reply.get("stability") or {}
    if int(stability.get("reads") or 0) < int(await_spec.get("min_reads") or 3):
        problems.append("稳定性读取次数不足")
    if float(stability.get("window_s") or 0) < float(
            await_spec.get("stability_window_s") or 0):
        problems.append("稳定性时间窗不足")
    if not stability.get("stable"):
        problems.append("多次读取未稳定")
    if not stability.get("stop_control_absent"):
        problems.append("停止生成控件仍存在")
    if not stability.get("typing_absent"):
        problems.append("正在输入指示仍存在")
    if not reply.get("marker_match"):
        problems.append("回复未绑定本次请求 marker")
    min_chars = int(message.get("min_reply_chars") or 0)
    if min_chars and len(text.strip()) < min_chars:
        problems.append(f"回复长度 {len(text.strip())} < {min_chars}")
    stripped = text.rstrip()
    if not stripped:
        problems.append("回复为空")
    else:
        last = stripped[-1]
        if last in "，,、；;：:（(【[《<":
            problems.append("回复结尾停在半句")
    if end_marker and end_marker not in text:
        problems.append(f"缺少结束标记：{end_marker}")
    if _duplicate_paragraphs(text):
        problems.append("回复存在整段重复")
    for heading in sections_expected or []:
        # 请求里的章节名可能带 Markdown 标记（"## 一、…"），而 DOM 文本只保留
        # 渲染后的标题文字。两种形式都接受，但必须至少命中一种。
        raw = str(heading)
        plain = raw.lstrip("#").strip()
        if raw not in text and (not plain or plain not in text):
            problems.append(f"缺少章节：{raw}")
    return {
        "ok": not problems,
        "problems": problems,
        "sha256": actual_sha,
        "claimed_sha256": claimed_sha,
        "length": len(text),
        "text": text,
        "path": path,
    }


def ingest_result(root: str | None = None, *, result_path: str = "",
                  result: dict | None = None) -> dict:
    """吸收主 Agent 的结果信封；身份/阶段/完整性不满足时拒绝。"""
    root = root or dot_root()
    if result is None:
        if not result_path:
            raise DotError("必须提供结果文件或结果对象")
        result = load_json(result_path, None, required=True)
        base_dir = os.path.dirname(os.path.abspath(result_path))
    else:
        base_dir = results_dir(root)
    if result.get("schema") != RESULT_SCHEMA:
        raise DotError(f"结果 schema 不匹配：{result.get('schema')}")
    request_id = str(result.get("request_id") or "")
    result_id = str(result.get("result_id") or "")
    if not request_id or not result_id:
        raise DotError("结果必须带 request_id 与 result_id")
    request = load_request(root, request_id)
    _identity_ok(request, result)
    if result_id in (request.get("result_ids") or []):
        return {"accepted": False, "reason": "duplicate_result",
                "request": request, "result_id": result_id}
    target = str(result.get("state") or "").upper()
    if target not in REQUEST_STATES:
        raise DotError(f"未知结果状态：{target}")
    _assert_transition(request, target)
    before = request.get("state")
    if target == "SENT":
        claimed = str((result.get("message") or {}).get("sha256") or "")
        if claimed != (request.get("message") or {}).get("sha256"):
            raise DotError("发送结果的消息摘要与请求不一致")
        if not (result.get("message") or {}).get("seen_self"):
            raise DotError("发送结果未证明本方消息已出现在会话中")
    if target == "RECEIVED":
        reply = result.get("reply") or {}
        verification = verify_reply(
            reply, base_dir, await_spec=request.get("await") or {},
            message=request.get("message") or {},
            sections_expected=(result.get("sections_expected")
                               or request.get("sections_expected") or []),
            end_marker=str(result.get("end_marker")
                           or request.get("end_marker") or ""))
        if not verification["ok"]:
            raise DotError("回复不完整或无法证实，拒绝 RECEIVED："
                           + "；".join(verification["problems"]))
        request["reply"] = {
            "path": verification["path"],
            "sha256": verification["sha256"],
            "length": verification["length"],
            "verified_at": now_iso(),
            "stability": reply.get("stability") or {},
            "problems": [],
        }
    if target == "SEND_UNKNOWN":
        permit = (request.get("single_send_permit") or {}).get("state")
        if permit != "consumed":
            raise DotError("未消耗发送许可，不可能是 SEND_UNKNOWN")
        if not (result.get("evidence") or {}).get("screenshot"):
            raise DotError("SEND_UNKNOWN 必须保留现场截图证据")
    if target == "FAILED":
        error_text = str(result.get("error") or "")
        error_class = str(result.get("error_class") or "").upper()
        if not error_class:
            error_class = classify_error(error_text)["error_class"]
        if error_class not in _ERROR_CLASSES:
            raise DotError(f"未知错误分类：{error_class}")
        request["error_class"] = error_class
        request["error"] = error_text
        request["retryable"] = (error_class == "PLATFORM")
        if request["retryable"] and not result.get("explicit_retry"):
            request["retry_note"] = "可重试类错误仍需显式调用，不自动重试"
    if target == "NEEDS_USER" and not str(result.get("reason") or "").strip():
        raise DotError("NEEDS_USER 必须说明原因")
    request["state"] = target
    request.setdefault("result_ids", []).append(result_id)
    request["last_result_at"] = now_iso()
    request["result_summary"] = {
        "state": target,
        "result_id": result_id,
        "evidence": result.get("evidence") or {},
    }
    _history(request, before=before, after=target, by="agent",
             note=str(result.get("reason") or result.get("error") or ""),
             evidence=str((result.get("evidence") or {}).get("screenshot") or ""))
    save_request(root, request)
    ensure_dir(results_dir(root))
    copy = _result_copy_path(root, request_id, result_id)
    if not os.path.exists(copy):
        write_json_atomic(copy, result)
    if target in ("SENT", "SEND_UNKNOWN", "FAILED", "NEEDS_USER"):
        request["write_in_flight"] = False
        save_request(root, request)
    return {"accepted": True, "request": request, "result_id": result_id,
            "state": target, "before": before}


def reconcile(root: str | None = None, *, request_id: str, verdict: str,
              evidence_path: str = "", message_sha256: str = "",
              unique: bool = False, submitted: bool = False,
              note: str = "") -> dict:
    """SEND_UNKNOWN 只读对账：永不重发；只能转 WAITING 或 NEEDS_USER。"""
    root = root or dot_root()
    request = load_request(root, request_id)
    if request.get("state") not in ("SEND_UNKNOWN", "PREPARED"):
        raise DotConflict(f"当前状态 {request.get('state')} 不需要对账")
    permit = (request.get("single_send_permit") or {}).get("state")
    if permit != "consumed":
        raise DotError("未消耗发送许可，没有待对账的点击")
    if verdict == "conversation_found":
        expected = (request.get("message") or {}).get("sha256")
        if not (unique and submitted and message_sha256 == expected):
            raise DotError("对账证据不足：必须唯一、已提交且载荷摘要一致")
        before = request.get("state")
        request["state"] = "WAITING"
        request["reconcile"] = {
            "verdict": verdict,
            "at": now_iso(),
            "message_sha256": message_sha256,
            "evidence": evidence_path,
            "note": note,
        }
        _history(request, before=before, after="WAITING", by="agent",
                 note="只读对账确认已发送；不重发", evidence=evidence_path)
        save_request(root, request)
        return {"state": "WAITING", "request": request, "resent": False}
    before = request.get("state")
    request["state"] = "NEEDS_USER"
    request["reconcile"] = {
        "verdict": verdict, "at": now_iso(),
        "message_sha256": message_sha256, "evidence": evidence_path,
        "note": note,
    }
    _history(request, before=before, after="NEEDS_USER", by="agent",
             note="对账无法确认送达；交用户决定，不重发",
             evidence=evidence_path)
    save_request(root, request)
    return {"state": "NEEDS_USER", "request": request, "resent": False}


def record(root: str | None = None, *, request_id: str, disposition: str,
           note: str = "", next_review_at: str = "") -> dict:
    root = root or dot_root()
    request = load_request(root, request_id)
    if request.get("state") != "RECEIVED":
        raise DotConflict(f"只有 RECEIVED 可入账，当前 {request.get('state')}")
    if disposition not in _DISPOSITIONS:
        raise DotError(f"未知处置：{disposition}")
    if disposition == "tracking" and not next_review_at:
        raise DotError("tracking 处置必须给 next_review_at")
    before = request.get("state")
    request["state"] = "RECORDED"
    request["recorded"] = {
        "at": now_iso(), "disposition": disposition, "note": note,
        "next_review_at": next_review_at or None,
    }
    _history(request, before=before, after="RECORDED", by="copilot",
             note=f"{disposition}: {note}", evidence="")
    save_request(root, request)
    return {"request": request}


def dispose(root: str | None = None, *, request_id: str, disposition: str,
            note: str = "") -> dict:
    root = root or dot_root()
    request = load_request(root, request_id)
    if request.get("state") != "RECORDED":
        raise DotConflict(f"只有 RECORDED 可 DISPOSED，当前 {request.get('state')}")
    if disposition not in _DISPOSITIONS:
        raise DotError(f"未知处置：{disposition}")
    before = request.get("state")
    request["state"] = "DISPOSED"
    request["disposed"] = {
        "at": now_iso(), "disposition": disposition, "note": note,
    }
    _history(request, before=before, after="DISPOSED", by="copilot",
             note=f"{disposition}: {note}", evidence="")
    save_request(root, request)
    return {"request": request}


def pause(root: str | None = None, *, request_id: str, note: str = "") -> dict:
    """暂停不影响单次发送许可；恢复时不会回到可发送状态。"""
    root = root or dot_root()
    request = load_request(root, request_id)
    if request.get("state") in FINAL_STATES:
        raise DotConflict(f"终态请求 {request.get('state')} 不可暂停")
    if request.get("state") == "PAUSED":
        return {"changed": False, "request": request,
                "reason": "already_paused"}
    before = request.get("state")
    request["paused_from"] = before
    request["state"] = "PAUSED"
    _history(request, before=before, after="PAUSED", by="copilot", note=note)
    save_request(root, request)
    return {"changed": True, "request": request}


def resume(root: str | None = None, *, request_id: str, note: str = "") -> dict:
    """恢复暂停；许可一旦消耗就绝不恢复成可发送状态。"""
    root = root or dot_root()
    request = load_request(root, request_id)
    if request.get("state") != "PAUSED":
        raise DotConflict(f"只有 PAUSED 可恢复，当前 {request.get('state')}")
    target = request.get("paused_from") or "NEEDS_USER"
    permit = (request.get("single_send_permit") or {}).get("state")
    if target == "PREPARED" and permit == "consumed":
        target = "SEND_UNKNOWN"
    if target not in ("PREPARED", "SENT", "WAITING", "RECEIVED",
                      "SEND_UNKNOWN", "NEEDS_USER", "FAILED"):
        target = "NEEDS_USER"
    request["state"] = target
    _history(request, before="PAUSED", after=target, by="copilot",
             note=note or "恢复暂停")
    save_request(root, request)
    return {"request": request, "state": target}


def list_requests(root: str | None = None, *, state: str = "",
                  limit: int = 200) -> list[dict]:
    directory = requests_dir(root)
    rows = []
    if not os.path.isdir(directory):
        return rows
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".json"):
            continue
        try:
            request = load_json(os.path.join(directory, name), None)
        except DotError:
            continue
        if not request:
            continue
        if state and request.get("state") != state:
            continue
        rows.append(request)
    rows.sort(key=lambda item: item.get("created_at") or "")
    return rows[-max(1, int(limit)):]


def show(root: str | None, request_id: str) -> dict:
    return load_request(root, request_id)
