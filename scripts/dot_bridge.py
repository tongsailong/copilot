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

两层授权（v9.28.1，C2）：**业务授权**（用户已批准这件事，记在信封
`business_authorization`，绑定原始 task_id/范围/来源）与**传输发送许可**
（`single_send_permit`，绑定 dot_id/chat_id/tab_id/profile/操作/有效期/消费
状态）。两层互不替代：有许可没业务授权拒绝发送；有业务授权没许可同样拒绝。

传输保证级别：**at-most-once**（点击前消耗许可，绝不自动重发），不是
exactly-once。因此“已消费许可”不能推断“已送达”，“会话里没找到”也不能
证明“没送达”（可能迟到）。任何重发都必须显式记录风险接受。

发送/接收的摘要口径分级：`sha256` 是规范化严格摘要；`sha256_equivalent`
（见 `dot_store.message_equivalence_key`）只用于证明“会话里那条消息就是本
信封”，要求随结果提供会话原文，由本地重算，不接受调用方自报摘要；
`rendered_sha256` 再折叠 Markdown 渲染差异（见 `dot_store.render_message`），
因为 GUI 会话回读的是渲染后文本，标题、粗体、表格的标记必然消失。三级都
要求真实会话原文，`claimed`（只自报摘要）对 POST_PASS_REVIEW 一律拒绝。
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
    equivalent_sha256,
    load_json,
    message_equivalence_key,
    new_request_id,
    normalize_message,
    now_iso,
    parse_iso,
    render_hazards,
    rendered_sha256,
    scan_sensitive,
    sha256_file,
    sha256_text,
    write_json_atomic,
)

REQUEST_SCHEMA = "copilot-dot-request/v1"
RESULT_SCHEMA = "copilot-dot-result/v1"
BUSINESS_AUTH_SCHEMA = "copilot-dot-business-authorization/v1"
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
    "PREPARED": {"SENT", "SEND_UNKNOWN", "FAILED", "NEEDS_USER", "PAUSED",
                 "DISPOSED"},
    "SENT": {"WAITING", "RECEIVED", "SEND_UNKNOWN", "FAILED", "NEEDS_USER",
             "PAUSED"},
    "WAITING": {"RECEIVED", "FAILED", "NEEDS_USER", "PAUSED"},
    "SEND_UNKNOWN": {"WAITING", "SENT", "RECEIVED", "FAILED", "NEEDS_USER",
                     "PAUSED"},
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

# 业务授权的确定性识别口径：只认用户侧决定/输入文本里明确出现的复核语义。
# 这是“用户已经批准过”的机器可复核记录，不是模型推断，也不等于发送许可。
BUSINESS_SCOPE_PATTERNS = {
    "POST_PASS_REVIEW": re.compile(
        r"POST[_ -]?PASS[_ -]?REVIEW|PASS\s*后\s*(?:审查|复核|评审)|"
        r"Post-Pass|Dot\s*(?:完成|执行|负责|进行)\s*(?:一次)?\s*(?:最终)?\s*"
        r"(?:复盘|复核|审查|评审)|(?:交接|交办|指派)\s*(?:给|由)?\s*Dot\s*"
        r"(?:完成|执行|进行|做)?\s*(?:最终)?\s*(?:复盘|复核|审查)", re.I),
}
_AUTH_DECISION_SOURCES = ("user",)
_CAPTURE_KINDS = ("dom-innertext",)
_CAPTURE_BACKFILL = ("dom-innertext-backfill",)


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


def _business_authorization_required(kind: str) -> bool:
    return kind == "POST_PASS_REVIEW"


def normalize_business_authorization(authorization: dict | None, *,
                                     task_id: str, scope: str,
                                     required: bool) -> dict:
    """规范化业务授权记录；不接受空记录冒充“已授权”。

    必填字段是来源与依据：`source`（user-decision / user-message /
    task-contract）、`quote`（原文片段）、`decision_id` 或 `authorized_at`。
    """
    if not authorization:
        return {
            "schema": BUSINESS_AUTH_SCHEMA,
            "required": bool(required),
            "present": False,
            "task_id": task_id,
            "scope": scope,
            "state": "missing",
            "reason": "缺少用户业务授权记录",
        }
    source = str(authorization.get("source") or "").strip()
    quote = str(authorization.get("quote") or "").strip()
    decision_id = str(authorization.get("decision_id") or "").strip()
    if not source or not quote:
        raise DotError("业务授权记录必须带 source 与 quote（用户原文依据）")
    if not decision_id and not str(authorization.get("authorized_at") or ""):
        raise DotError("业务授权记录必须带 decision_id 或 authorized_at")
    expires_at = str(authorization.get("expires_at") or "").strip() or None
    if expires_at:
        parse_iso(expires_at)
    # 授权必须绑定原始任务：显式给出其他 task_id 时原样保留，让状态复核判为
    # task_id_mismatch 并拒绝发送，绝不静默改绑到当前信封。
    supplied_task_id = str(authorization.get("task_id") or "").strip()
    return {
        "schema": BUSINESS_AUTH_SCHEMA,
        "required": bool(required),
        "present": True,
        "task_id": supplied_task_id or task_id,
        "scope": scope,
        "source": source,
        "decision_id": decision_id,
        "quote": quote,
        "authorized_at": str(authorization.get("authorized_at") or "") or None,
        "expires_at": expires_at,
        "revoked_at": None,
        "state": "active",
        "recorded_at": now_iso(),
        "recorded_by": str(authorization.get("recorded_by") or "copilot"),
    }


def business_authorization_status(request: dict) -> dict:
    """复核信封记录的业务授权现在的有效性（本地确定性，无模型）。"""
    record = request.get("business_authorization") or {}
    if not record:
        return {"valid": False, "present": False, "reason": "missing"}
    if not record.get("present"):
        return {"valid": False, "present": False,
                "reason": record.get("reason") or "missing"}
    if record.get("revoked_at"):
        return {"valid": False, "present": True, "reason": "revoked",
                "record": record}
    if str(record.get("task_id") or "") != str(request.get("task_id") or ""):
        return {"valid": False, "present": True, "reason": "task_id_mismatch",
                "record": record}
    try:
        expires_at = str(record.get("expires_at") or "")
        if expires_at and parse_iso(expires_at) <= datetime.now().astimezone():
            return {"valid": False, "present": True, "reason": "expired",
                    "record": record}
    except DotError:
        return {"valid": False, "present": True, "reason": "bad_expiry",
                "record": record}
    return {"valid": True, "present": True, "reason": "ok", "record": record}


def _permit_status(request: dict) -> dict:
    permit = request.get("single_send_permit") or {}
    state = str(permit.get("state") or "missing")
    expired = False
    try:
        expires_at = str(permit.get("expires_at") or "")
        expired = bool(expires_at) and parse_iso(expires_at) <= \
            datetime.now().astimezone()
    except DotError:
        expired = True
    return {"state": state, "expired": expired,
            "permit_id": str(permit.get("permit_id") or ""),
            "consumed_at": permit.get("consumed_at")}


def send_ready(request: dict) -> bool:
    """现在是否真的还能执行一次发送：PREPARED + 授权 + 许可未消费未过期。

    `outbound.send_allowed` 只表示“信封获准发送”，不含许可状态。许可已消费
    （点击后崩溃/断连）时信封可能仍是 PREPARED，但绝不能再报告可发送，
    否则调用方会按“待发送”再次操作——这正是 a6 的失败模式（C4/C6）。
    """
    if str(request.get("state") or "") != "PREPARED":
        return False
    if not (request.get("outbound") or {}).get("send_allowed"):
        return False
    permit = _permit_status(request)
    if _permit_target_problems(request):
        return False
    return permit["state"] == "unused" and not permit["expired"]


def _target_identity(request: dict) -> dict:
    identity = request.get("dot_identity") or {}
    browser = request.get("browser") or {}
    return {
        "dot_id": str(identity.get("dot_id") or ""),
        "chat_id": str(identity.get("chat_id") or ""),
        "profile": str(browser.get("profile") or ""),
        "tab_id": str(browser.get("tab_id") or ""),
    }


def _permit_target(*, dot_id: str, chat_id: str, profile: str,
                   tab_id, task_id: str, kind: str) -> dict:
    """许可签发时冻结的目标绑定（C2/C3）：消费时逐项复核，防止错目标/被改绑。"""
    return {"dot_id": str(dot_id or ""), "chat_id": str(chat_id or ""),
            "profile": str(profile or ""), "tab_id": str(tab_id or ""),
            "task_id": str(task_id or ""), "kind": str(kind or "")}


def _permit_target_problems(request: dict) -> list[str]:
    """许可目标与信封当前目标不一致时返回差异（空表示一致）。"""
    permit = request.get("single_send_permit") or {}
    recorded = permit.get("target")
    if not isinstance(recorded, dict):
        # 历史信封（v9.28.0 及以前）没有目标绑定：不因此拒绝，但明确不证明绑定。
        return []
    current = _permit_target(
        dot_id=(request.get("dot_identity") or {}).get("dot_id") or "",
        chat_id=(request.get("dot_identity") or {}).get("chat_id") or "",
        profile=(request.get("browser") or {}).get("profile") or "",
        tab_id=(request.get("browser") or {}).get("tab_id") or "",
        task_id=str(request.get("task_id") or ""),
        kind=str(request.get("kind") or ""))
    return [f"{key} 不符（许可 {recorded.get(key)!r}）"
            for key in ("dot_id", "chat_id", "profile", "tab_id", "task_id",
                        "kind")
            if str(recorded.get(key) or "") != current[key]]


def derive_business_authorization(state: dict, *,
                                  scope: str = "POST_PASS_REVIEW") -> dict:
    """从任务现场的用户决定/输入里确定性识别业务授权（C2）。

    只读任务状态，不调用模型、不推断：只认 `source=user` 且原文命中复核
    语义的决定，返回可追溯到 decision_id 的记录；识别不到就明确返回缺失，
    由调用方走“需要用户授权”，而不是用其他授权替代。
    """
    pattern = BUSINESS_SCOPE_PATTERNS.get(scope)
    if pattern is None:
        return {"present": False, "reason": f"unknown_scope:{scope}"}
    hits = []
    intent = state.get("intent")
    intent_text = str(intent.get("text") if isinstance(intent, dict)
                      else intent or "")
    match = pattern.search(intent_text)
    if match:
        hits.append({
            "source": "user-intent",
            "decision_id": "INTENT",
            "quote": _quote_around(intent_text, match),
            "authorized_at": str(state.get("created") or "") or None,
            "matched": match.group(0),
        })
    for row in state.get("decisions") or []:
        if str(row.get("source") or "") not in _AUTH_DECISION_SOURCES:
            continue
        text = str(row.get("text") or row.get("authorization_quote") or "")
        match = pattern.search(text)
        if not match:
            continue
        hits.append({
            "source": "user-decision",
            "decision_id": str(row.get("decision_id") or ""),
            "quote": _quote_around(text, match),
            "authorized_at": str(row.get("at") or "") or None,
            "matched": match.group(0),
        })
    for row in state.get("user_inputs") or []:
        if str(row.get("consumed_by") or row.get("decision_id") or "") == "":
            continue
        text = str(row.get("text") or "")
        match = pattern.search(text)
        if match:
            hits.append({
                "source": "user-message",
                "decision_id": str(row.get("decision_id") or
                                   row.get("input_id") or ""),
                "quote": _quote_around(text, match),
                "authorized_at": str(row.get("at") or "") or None,
                "matched": match.group(0),
            })
    if not hits:
        return {"present": False, "reason": "no_user_authorization_found",
                "scope": scope}
    latest = hits[-1]
    return {"present": True, "scope": scope, "task_id":
            str(state.get("task_id") or ""), **latest,
            "candidates": len(hits)}


def _quote_around(text: str, match, *, width: int = 120) -> str:
    start = max(0, match.start() - width // 2)
    end = min(len(text), match.end() + width // 2)
    return text[start:end].replace("\n", " ").strip()


def section_plain(heading: str) -> str:
    """章节标题的渲染态（去掉 Markdown 前缀），与 verify_reply 口径一致。"""
    return str(heading).lstrip("#").strip()


REPLY_CONTRACT_HEADING = "回复要求（机器校验）"


def _reply_contract_block(sections, end_marker: str = "",
                          request_marker: str = "") -> str:
    """把“回复结构要求”显式写进外发正文。

    `sections_expected` 是 verify_reply 实际强制的回复结构；如果请求正文没有
    要求 Dot 使用这些标题，Dot 会用自己的标题组织回复，导致有效回复被章节门禁
    拒收（BRIDGE-SECTIONS-SEMANTICS）。此块让“请求正文 / 回复要求 / 回复校验”
    使用同一份契约，且明确区分：上文是请求方报告内容，本节是回复结构要求。

    `request_marker`（`[COPILOT-REQ:<request_id>]`）是请求信封里本来就唯一的
    标识：要求 Dot 在回复首行原样回显它，verify_reply 才能从回复内容独立推导
    “这条回复属于哪次请求”，不再只依赖调用方的 `marker_match` 断言（F6）。
    复用既有唯一标记，不引入新的标识协议。
    """
    lines = ["", "---", "## " + REPLY_CONTRACT_HEADING, "",
             "上文是请求方的报告内容；本节才是本条回复必须满足的结构要求。", ""]
    marker = str(request_marker or "").strip()
    if marker:
        lines.append("回复第一行请原样输出本次请求标识（用于请求/回复绑定核验）：")
        lines.append(marker)
        lines.append("引用历史材料时不要原样复述其他请求的标识或结束标记"
                     "（会命中串台保护而被拒收）。")
        lines.append("")
    for heading in sections:
        lines.append("## " + section_plain(heading))
    if sections:
        lines.append("")
        lines.append("以上标题请逐字使用，不要改用其他标题。")
    marker = str(end_marker or "").strip()
    if marker:
        lines.append("")
        lines.append("回复最后单独一行输出结束标记：" + marker)
    lines.append("")
    return "\n".join(lines)


def _contract_in_message(text: str, sections, end_marker: str = "",
                         request_marker: str = "") -> bool:
    """外发正文是否已含同一份机器校验要求块。

    只认显式要求块，不认正文里恰好同名的标题：请求正文自身就是一份报告，
    报告小标题命中章节名不等于已经向 Dot 声明回复结构（否则 Dot 看不到要求，
    有效回复仍会被 verify_reply 拒收）。精确块文本比较同时保证重复 prepare
    不会叠加第二份要求。
    """
    block = _reply_contract_block(sections, end_marker, request_marker).strip()
    return bool(block) and block in text


def _strip_reply_contract(text: str) -> str:
    """去掉正文末尾的机器校验要求块（历史信封只保存了追加后的正文）。

    契约块含旧请求标识；后续信封必须用原始正文重新生成自己的契约，否则会把
    旧请求的绑定标记带进新请求。
    """
    raw = str(text or "")
    for needle in ("---\n## " + REPLY_CONTRACT_HEADING,
                   "## " + REPLY_CONTRACT_HEADING):
        idx = raw.find(needle)
        if idx >= 0:
            return raw[:idx].rstrip()
    return raw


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
            dedupe_key: str = "", business_authorization: dict | None = None,
            permit_ttl_s: float = 0, supersedes: str = "") -> dict:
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
                if supersedes and existing.get("request_id") == supersedes:
                    continue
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
    # 正文里出现请求标识不构成绑定风险：外发首行始终是本请求的唯一标识，
    # 回复验收按内容推导（必须回显本请求标识，且不得含其他请求的绑定标记），
    # 被引用进材料的历史回复标识只会让回复被拒收而不是被误收（F6）。仅登记
    # 供审计，不回显、不阻断（材料里引用旧回复是正常现象）。
    body_markers = sorted(set(re.findall(r"\[COPILOT-REQ:[^\]\s]+\]",
                                         _strip_reply_contract(body))))
    original_body = body
    section_list = [str(item).strip() for item in (sections or [])
                    if str(item).strip()]
    reply_contract = {"sections": section_list,
                      "end_marker": str(end_marker or "").strip(),
                      # 每个请求都期待回复：请求标识回显是回复身份绑定的
                      # 独立凭据，写进契约后 verify_reply 可从回复内容推导。
                      "request_marker": marker,
                      "request_marker_echo": True,
                      "body_markers": body_markers,
                      "appended_to_message": False,
                      # 正文是否自带同一份机器校验要求块（不是“正文里恰好提到
                      # 同名标题”）：False 表示由 prepare 追加，出站正文因此变化。
                      "message_shared_sections": True}
    if not _contract_in_message(
            body, section_list, str(end_marker or ""), marker):
        # 请求正文没有声明回复结构：把契约写进外发正文，避免 Dot 用别的标题
        # 组织回复后被 verify_reply 拒收。这是发送前的一致性修复，不放松门禁。
        body = body.rstrip() + "\n" + _reply_contract_block(
            section_list, str(end_marker or ""), marker)
        reply_contract["appended_to_message"] = True
        reply_contract["message_shared_sections"] = False
    findings = scan_sensitive(body)
    if findings:
        kinds = sorted({item["kind"] for item in findings})
        raise DotError("出站消息命中敏感模式，拒绝创建请求："
                       + ", ".join(kinds))
    text = f"{marker}\n{body}"
    lines = body.split("\n")
    while lines and not lines[0].strip():
        # 前导空行会让“正文自带标识”落到第二行；外发第一行必须是标识，
        # 否则按钮上的首行绑定会失效（REVIEW F9）。
        lines.pop(0)
    if lines and lines[0].strip() == marker:
        # 调用方正文第一行**恰好**是本请求标识：不再重复前置一行（v10.0）。
        # 只接受精确相等，`[COPILOT-REQ:...] 附言` 这类前缀仍按正文处理并补规范首行
        # （REVIEW F9）；标识本身由本函数生成，调用方不能借他用标识伪造。
        text = "\n".join(lines)
    if not _contract_in_message(
            text, section_list, str(end_marker or ""), marker):
        # 发送前拦截不完整契约：正文没有声明 verify_reply 会强制的章节/结束标记/
        # 请求标识回显，有效回复会被误拒（BRIDGE-SECTIONS-SEMANTICS）。
        raise DotError(
            "回复契约不完整：外发正文未包含机器校验要求块"
            "（章节：" + "、".join(section_plain(item) for item in section_list)
            + "；结束标记：" + (str(end_marker or "").strip() or "无")
            + "；请求标识：" + marker
            + "）；请由 --section/--end-marker 自动写入")
    payload_sha = sha256_text(normalize_message(text))
    auth_required = _business_authorization_required(kind)
    business = normalize_business_authorization(
        business_authorization, task_id=task_id, scope=kind,
        required=auth_required)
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
    auth_block = ""
    if not business.get("present") and auth_required:
        send_allowed = False
        auth_block = "missing_business_authorization"
    elif business.get("present") and str(business.get("task_id") or "") != \
            str(task_id or ""):
        send_allowed = False
        auth_block = "business_authorization_task_mismatch"
    intent_hash = sha256_text(canonical_json({
        "kind": kind,
        "responsibility_id": responsibility_id,
        "dot_id": dot_id,
        "chat_id": chat_id,
        # 意图摘要只用正文，不含随机 request_id/marker；否则新 request_id
        # 就能绕过“同一意图未终结”检查。用追加契约块之前的正文：新契约块
        # 含请求标识，若并入摘要就会让每次 prepare 都变成不同意图（F6 回归）。
        "body_sha256": sha256_text(normalize_message(original_body)),
        "update_id": update_id,
    }))
    for existing in list_requests(root):
        if existing.get("intent_hash") != intent_hash:
            continue
        if supersedes and existing.get("request_id") == supersedes:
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
            # 追加契约块之前的正文：后续信封（prepare_successor）必须复用原始
            # 正文，否则会把旧请求的契约块连同旧请求标识一起带进新请求。
            "body_original": original_body,
            "marker": marker,
            "sha256": payload_sha,
            "normalized_sha256": payload_sha,
            "sha256_equivalent": equivalent_sha256(text),
            "rendered_sha256": rendered_sha256(text),
            "rendered_differs": (rendered_sha256(text)
                                 != equivalent_sha256(text)),
            # 只披露、不改写：渲染会吃掉的字面强调标记在发送前列出，避免
            # “投影匹配”掩盖 Dot 实际看到的字符变少（v10.0 REVIEW F3）。
            "render_hazards": render_hazards(text),
            "min_reply_chars": int(min_reply_chars),
        },
        "await": {
            "mode": "reply",
            "timeout_s": float(timeout_s),
            "stability_window_s": float(stability_window_s),
            "min_reads": int(min_reads),
        },
        "sections_expected": section_list,
        "reply_contract": reply_contract,
        "end_marker": str(end_marker or ""),
        "request_marker": marker,
        "outbound": {
            "policy": policy,
            "sensitive_scan": "passed",
            "send_allowed": send_allowed,
            "background_authorization_id": authorization_id,
            "authorization_block": auth_block,
            "refs": list(refs or []),
        },
        "business_authorization": business,
        "intent_hash": intent_hash,
        "dedupe_key": dedupe_key,
        "single_send_permit": {
            "state": "unused",
            "permit_id": "PERMIT-" + uuid.uuid4().hex[:12],
            "issued_at": now_iso(),
            "expires_at": ((datetime.now().astimezone()
                            + timedelta(seconds=float(permit_ttl_s))).isoformat(
                                timespec="seconds")
                           if float(permit_ttl_s or 0) > 0 else None),
            "target": _permit_target(dot_id=dot_id, chat_id=chat_id,
                                     profile=profile, tab_id=tab_id,
                                     task_id=task_id, kind=kind),
            "consumed_at": None,
            "consumed_by": None,
            "consumed_from_state": None,
        },
        "permit_history": [],
        "permit_reissues": [],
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


def authorize(root: str | None = None, request_id: str = "",
              business_authorization: dict | None = None) -> dict:
    """给既有 PREPARED 信封补登用户业务授权（仍不发消息、不消耗许可）。

    只用于“请求先创建、用户随后批准”的路径：许可未消耗时才能补登；补登后
    仍须显式 `enable_foreground`/`consume_permit` 才能发送。
    """
    root = root or dot_root()
    request = load_request(root, request_id)
    if request.get("state") != "PREPARED":
        raise DotConflict(
            f"只有 PREPARED 可补登业务授权，当前 {request.get('state')}")
    if (request.get("single_send_permit") or {}).get("state") == "consumed":
        raise DotConflict("发送许可已消耗，不能再补登业务授权")
    record = normalize_business_authorization(
        business_authorization, task_id=str(request.get("task_id") or ""),
        scope=str(request.get("kind") or ""),
        required=_business_authorization_required(
            str(request.get("kind") or "")))
    if not record.get("present"):
        raise DotError("补登的业务授权缺少用户原文依据（source/quote）")
    request["business_authorization"] = record
    _history(request, before="PREPARED", after="PREPARED", by="copilot",
             note="补登用户业务授权；仍未发送、未消耗许可",
             evidence=str(record.get("decision_id") or record.get("source")))
    save_request(root, request)
    return {"request": request,
            "business_authorization": business_authorization_status(request)}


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
    """点击前原子消耗单次发送许可；此后请求永不再可发送。

    两层授权分别校验（C2）：业务授权必须仍然有效；许可必须未消费、未过期。
    任何一项不满足都拒绝，且不消耗许可。
    """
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
        target_problems = _permit_target_problems(request)
        if target_problems:
            raise DotConflict(
                "发送许可绑定的目标与信封不一致，拒绝消耗（"
                + "；".join(target_problems) + "）")
        auth_record = request.get("business_authorization") or {}
        if auth_record.get("required") or auth_record.get("present"):
            auth = business_authorization_status(request)
            if not auth["valid"]:
                raise DotNeedsUser(
                    "业务授权无效或缺失（%s），拒绝发送；这需要用户授权，不是"
                    "传输许可问题" % auth.get("reason"))
        permit = request.setdefault("single_send_permit", {})
        if permit.get("state") == "consumed":
            raise DotConflict(
                "单次发送许可已被消耗；只能对账，不能再次发送")
        if _permit_status(request)["expired"]:
            raise DotConflict(
                "发送许可已过期；不得继续使用（需按恢复流程重新签发许可）")
        permit["state"] = "consumed"
        permit["consumed_at"] = now_iso()
        permit["consumed_by"] = holder
        permit["consumed_from_state"] = "PREPARED"
        request["write_in_flight"] = True
        request["execution_holder"] = holder
        _history(request, before="PREPARED", after="PREPARED", by="agent",
                 note="单次发送许可已消耗；点击前持久化",
                 evidence=str(permit.get("permit_id") or ""))
        save_request(root, request)
        return request


def clear_write(root: str | None, request_id: str, holder: str,
                note: str = "") -> dict:
    """结束在途写标记。

    许可已消费时，“写操作结束”不等于“发送结果已登记”：v9.28.1 起拒绝
    只清标记就把信封留在 PREPARED（这正是 a6 进入“已消费许可 + 无结果”的
    路径）。必须先用 `bridge-ingest` 登记 SENT/SEND_UNKNOWN，或
    `bridge-reconcile` 对账。
    """
    root = root or dot_root()
    request = load_request(root, request_id)
    if request.get("execution_holder") not in (None, "", holder):
        raise DotConflict("只有当前执行者可结束在途写操作")
    permit_state = (request.get("single_send_permit") or {}).get("state")
    if permit_state == "consumed" and request.get("state") == "PREPARED":
        raise DotConflict(
            "发送许可已消费但未登记发送结果：必须先 bridge-ingest 登记 "
            "SENT/SEND_UNKNOWN，或用 bridge-reconcile 只读对账；不能只结束"
            "写操作")
    request["write_in_flight"] = False
    _history(request, before=request.get("state"), after=request.get("state"),
             by="agent", note=note or "写操作结束", evidence="")
    save_request(root, request)
    return request


def _result_copy_path(root: str | None, request_id: str,
                      result_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", result_id)
    return os.path.join(results_dir(root), f"{request_id}.{safe}.json")


def allowed_tab_ids(request: dict) -> set[str]:
    """信封允许的回执标签：当前标签 + 经 URL 会话身份核验过的历史标签。

    换标签重绑（v10.1）只改定位器：`dot_link.rebind_request` 在改写前先按 URL
    `/dots/<dot_id>~<chat_id>` 核验新标签确实是同一会话，并把该事实写进
    `rebind_history.identity_verified`。这里只接受带该核验标记的标签；未经验证的
    标签仍按 `wrong_tab` 拒绝——会话身份与请求绑定两层校验都不放宽。
    """
    browser = request.get("browser") or {}
    allowed = {str(browser.get("tab_id") or "")} - {""}
    for row in request.get("rebind_history") or []:
        if not isinstance(row, dict) or not row.get("identity_verified"):
            continue
        for key in ("from_tab_id", "to_tab_id"):
            value = str(row.get(key) or "")
            if value:
                allowed.add(value)
    return allowed


def _identity_ok(request: dict, result: dict) -> None:
    expected = request.get("dot_identity") or {}
    if (str(result.get("observed_dot_id") or "") != expected.get("dot_id")
            or str(result.get("observed_chat_id") or "") !=
            expected.get("chat_id")):
        raise DotError("结果身份与请求不匹配（wrong_dot/wrong_chat），拒绝 ingest")
    browser = request.get("browser") or {}
    if str(result.get("tab_id") or "") not in allowed_tab_ids(request):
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


def _observed_text(payload: dict, base_dir: str) -> tuple[str, str]:
    """读取结果里的会话原文；返回 (文本, 来源)。不接受只有摘要没有原文。"""
    text = str(payload.get("text") or "")
    if text.strip():
        return text, "inline"
    raw = str(payload.get("text_path") or "")
    if raw:
        path = raw if os.path.isabs(raw) else os.path.join(base_dir, raw)
        if not os.path.exists(path):
            raise DotError(f"会话原文不存在：{path}")
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read(), path
    return "", ""


def prove_sent_message(request: dict, result: dict, base_dir: str) -> dict:
    """证明“会话里那条消息就是本信封”，返回证据等级。

    * `strict`：结果附带的会话原文经规范化后与信封摘要一致；
    * `equivalence`：原文与信封在“折叠全部空白”口径下一致（跨渲染结构差异）；
    * `rendered`：原文与信封在“折叠 Markdown 渲染差异后再折叠空白”口径下一致
      （GUI 会话必然如此：标题/粗体/表格的标记不会出现在回读文本里）；
    * `claimed`：没有原文，只有调用方自报的摘要且与信封严格相等（弱证据）。
    """
    payload = result.get("message") or {}
    if not payload.get("seen_self"):
        raise DotError("发送结果未证明本方消息已出现在会话中")
    expected = request.get("message") or {}
    expected_sha = str(expected.get("sha256") or "")
    expected_eq = str(expected.get("sha256_equivalent") or "")
    claimed = str(payload.get("sha256") or "")
    text, source = _observed_text(payload, base_dir)
    if text:
        normalized = sha256_text(normalize_message(text))
        if normalized == expected_sha:
            return {"level": "strict", "sha256": normalized,
                    "source": source}
        equivalent = sha256_text(message_equivalence_key(text))
        if expected_eq and equivalent == expected_eq:
            return {"level": "equivalence", "sha256": normalized,
                    "equivalent_sha256": equivalent, "source": source}
        expected_rendered = str(expected.get("rendered_sha256") or "") \
            or rendered_sha256(str(expected.get("text") or ""))
        if expected_rendered == rendered_sha256(text):
            return {"level": "rendered", "sha256": normalized,
                    "rendered_sha256": expected_rendered,
                    "source": source}
        raise DotError(
            "发送结果的会话原文与请求不一致（message_mismatch）；不能登记 SENT")
    if claimed and claimed == expected_sha:
        return {"level": "claimed", "sha256": claimed, "source": "claimed"}
    raise DotError(
        "发送结果既没有会话原文，摘要也与请求不一致；无法证明同一条消息")


def foreign_binding_markers(root: str | None = None,
                            request_id: str = "") -> list[str]:
    """属于其他请求的绑定标记（请求标识 + 唯一结束标记）。

    回复里出现别的请求的标记，说明它是迟到/串台/复用的回执，不能推进本请求
    的接收状态（F6）。这些标记来自磁盘上的请求信封，不是调用方声明。

    两类标记按不同规则处理（v10.0，REVIEW F2）：

    * **请求标识**按构造唯一（`[COPILOT-REQ:<id>]`），只要不属于本请求就是外来
      标记——它不能被“共享”豁免，否则真正的串台会被放过；
    * **结束标记**可能是任务级 ACK 这类被多个请求共享的字符串。只有“唯一属于
      另一个请求”的结束标记才算外来；共享结束标记既不是串台证据，也不是归属
      凭证，归属仍只由本请求自己的独立证据（首行请求标识、回复原文摘要）决定。

    同名冲突（某请求的结束标记正好等于另一请求的请求标识）按请求标识处理：
    身份标记优先判定为外来。
    """
    own: set[str] = set()
    foreign_ids: set[str] = set()
    end_counts: dict[str, int] = {}
    for other in list_requests(root):
        other_id = str(other.get("request_id") or "")
        marker = (str(other.get("request_marker") or "") or
                  (f"[COPILOT-REQ:{other_id}]" if other_id else ""))
        end = str(other.get("end_marker") or "").strip()
        if other_id == request_id:
            if marker:
                own.add(marker)
            if end:
                own.add(end)
            continue
        if marker:
            foreign_ids.add(marker)
        if end:
            end_counts[end] = end_counts.get(end, 0) + 1
    foreign_ends = {marker for marker, count in end_counts.items()
                    if count == 1 and marker not in own}
    return sorted((foreign_ids | foreign_ends) - own)


def _first_line_marker(text: str, marker: str) -> bool:
    """回复第一行（跳过空行）是否以本请求标识开头。

    只认第一行，避免“正文引用了请求原文里的标识”被当成回显（F1）。允许
    Markdown 装饰（加粗、引用、标题、列表符号）包住标识——那是排版，不是
    位置变化；标识本身的唯一性仍由请求信封保证。
    """
    if not marker:
        return False
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        normalized = stripped.strip("*_`>#-• \t")
        return normalized.startswith(str(marker))
    return False


def verify_reply(reply: dict, base_dir: str, *, await_spec: dict,
                 message: dict, sections_expected=None,
                 end_marker: str = "", require_capture: bool = False,
                 request_marker: str = "",
                 require_request_marker: bool = False,
                 foreign_markers=None) -> dict:
    """校验长回复：文件/SHA/长度/稳定性/停止控件/截断/重复/章节/身份绑定。

    `capture=dom-innertext-backfill` 表示“事后从页面补录”：允许缺少多次稳定
    读取，但必须带 `captured_at`，且调用方还要提供截图证据（见 ingest）。

    身份绑定（F6）：调用方的 `marker_match` 只是“抓取的是紧邻消息”的观测声明，
    不能单独证明回复属于本请求。这里再从**回复内容**推导：请求标识回显
    （`[COPILOT-REQ:<request_id>]`，新请求由契约强制）、结束标记、以及是否
    混入其他请求的绑定标记；旧请求（无 `request_marker_echo`）保持原口径。
    """
    problems: list[str] = []
    capture = str(reply.get("capture") or "")
    backfill = capture in _CAPTURE_BACKFILL
    if require_capture and capture not in _CAPTURE_KINDS + _CAPTURE_BACKFILL:
        problems.append("回复未声明原始抓取方式（capture=dom-innertext）")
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
    if backfill:
        if not str(reply.get("captured_at") or "").strip():
            problems.append("补录回复缺少 captured_at")
    else:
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
    caller_marker_match = bool(reply.get("marker_match"))
    if not caller_marker_match:
        problems.append("回复未绑定本次请求 marker")
    marker = str(request_marker or "")
    first_line_marker = _first_line_marker(text, marker)
    binding = {
        "caller_marker_match": caller_marker_match,
        "request_marker": marker,
        # 审计字段：回复文本任意位置出现本请求标识（可能只是引用请求正文）。
        "request_marker_echoed": bool(marker) and marker in text,
        # 绑定字段：标识必须出现在回复第一行（F1：仅正文引用不构成回显）。
        "request_marker_first_line": first_line_marker,
        "end_marker": str(end_marker or ""),
        "end_marker_present": bool(end_marker) and str(end_marker) in text,
        "require_request_marker": bool(require_request_marker),
        "foreign_markers": sorted({str(item) for item in (foreign_markers or [])
                                   if item and str(item) in text}),
    }
    if require_request_marker:
        if not binding["request_marker"]:
            problems.append("请求信封缺少唯一请求标识，无法独立核验回复归属")
        elif not binding["request_marker_first_line"]:
            if binding["request_marker_echoed"]:
                problems.append(
                    "回复只在正文引用了本次请求标识，未在第一行回显："
                    f"{binding['request_marker']}")
            else:
                problems.append(
                    f"回复未在第一行回显本次请求标识：{binding['request_marker']}")
    if binding["foreign_markers"]:
        problems.append("回复包含其他请求的绑定标记："
                        + "、".join(binding["foreign_markers"]))
    if binding["request_marker_first_line"]:
        binding["level"] = "request-marker"
    elif binding["request_marker_echoed"]:
        binding["level"] = "request-marker-body"
    elif binding["end_marker_present"]:
        binding["level"] = "end-marker"
    else:
        binding["level"] = "caller-only"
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
        "capture": capture or "unspecified",
        "verification_level": "backfill" if backfill else "strict",
        "binding": binding,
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
        proof = prove_sent_message(request, result, base_dir)
        if (request.get("kind") == "POST_PASS_REVIEW"
                and proof["level"] == "claimed"):
            raise DotError(
                "POST_PASS_REVIEW 的 SENT 必须附会话原文（text/text_path），"
                "只有自报摘要不足以证明发送")
        request["sent_proof"] = {"level": proof["level"],
                                 "sha256": proof.get("sha256") or "",
                                 "rendered_sha256": proof.get("rendered_sha256") or "",
                                 "source": str(proof.get("source") or ""),
                                 "at": now_iso()}
        if before == "SEND_UNKNOWN":
            request["recovered_from_send_unknown"] = {
                "at": now_iso(), "evidence": str(
                    (result.get("evidence") or {}).get("screenshot") or ""),
                "level": proof["level"]}
    if target == "RECEIVED":
        reply = result.get("reply") or {}
        expected_sections = [str(item)
                             for item in (request.get("sections_expected") or [])]
        expected_end = str(request.get("end_marker") or "")
        # 结果不得覆盖请求契约：旧实现允许 result.sections_expected/end_marker
        # 覆盖请求信封，调用方据此可以绕过章节/结束标记门禁（F6）。
        declared_sections = result.get("sections_expected")
        if declared_sections and [str(item) for item in declared_sections] != (
                expected_sections):
            raise DotError(
                "结果声明的回复章节与请求信封不一致；不得用结果覆盖请求契约")
        declared_end = str(result.get("end_marker") or "")
        if declared_end and declared_end != expected_end:
            raise DotError(
                "结果声明的结束标记与请求信封不一致；不得用结果覆盖请求契约")
        request_marker = str(request.get("request_marker")
                             or f"[COPILOT-REQ:{request_id}]")
        require_echo = bool((request.get("reply_contract") or {}).get(
            "request_marker_echo"))
        verification = verify_reply(
            reply, base_dir, await_spec=request.get("await") or {},
            message=request.get("message") or {},
            sections_expected=expected_sections,
            end_marker=expected_end,
            require_capture=(request.get("kind") == "POST_PASS_REVIEW"),
            request_marker=request_marker,
            require_request_marker=require_echo,
            foreign_markers=foreign_binding_markers(root, request_id))
        if not verification["ok"]:
            raise DotError("回复不完整或无法证实，拒绝 RECEIVED："
                           + "；".join(verification["problems"]))
        backfill = verification["verification_level"] == "backfill"
        if backfill and not str(
                (result.get("evidence") or {}).get("screenshot") or "").strip():
            raise DotError("补录回复必须保留页面截图证据（evidence.screenshot）")
        request["reply"] = {
            "path": verification["path"],
            "sha256": verification["sha256"],
            "length": verification["length"],
            "verified_at": now_iso(),
            "stability": reply.get("stability") or {},
            "capture": verification["capture"],
            "verification_level": verification["verification_level"],
            # 身份绑定由回复内容独立推导（F6）：不再只记录调用方断言。
            "binding": verification["binding"],
            "recovered": bool(before in ("SEND_UNKNOWN", "SENT")),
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
              note: str = "", observed_text_path: str = "",
              reply: dict | None = None, reply_path: str = "",
              business_authorization: dict | None = None) -> dict:
    """SEND_UNKNOWN / 已消费许可的只读对账：永不重发（C4）。

    * `conversation_found`：唯一命中且已提交 + 原文摘要证明 → 登记 SENT；
      附带回执时继续校验并推进 RECEIVED；
    * `not_found`：只能转 NEEDS_USER，并标记需要“重发风险接受”才能重新
      签发许可（查无消息不等于未送达，可能迟到）；
    * `ambiguous`：保持原状态，只记录一次对账尝试。
    """
    root = root or dot_root()
    path = request_path(root, request_id)
    with STORE._Guard(path + ".guard"):
        request = load_request(root, request_id)
        state = request.get("state")
        if state not in ("SEND_UNKNOWN", "PREPARED"):
            raise DotConflict(f"当前状态 {state} 不需要对账")
        permit = _permit_status(request)
        if permit["state"] != "consumed":
            raise DotError("未消耗发送许可，没有待对账的点击")
        before = state
        if verdict == "conversation_found":
            if not (unique and submitted):
                raise DotError("对账证据不足：必须唯一、已提交")
            proof = {"level": "claimed", "sha256": message_sha256,
                     "source": "claimed"}
            if observed_text_path:
                if not os.path.exists(observed_text_path):
                    raise DotError(f"会话原文不存在：{observed_text_path}")
                with open(observed_text_path, "r", encoding="utf-8") as handle:
                    text = handle.read()
                expected = request.get("message") or {}
                normalized = sha256_text(normalize_message(text))
                if normalized == str(expected.get("sha256") or ""):
                    proof = {"level": "strict", "sha256": normalized,
                             "source": observed_text_path}
                elif sha256_text(message_equivalence_key(text)) == str(
                        expected.get("sha256_equivalent") or ""):
                    proof = {"level": "equivalence", "sha256": normalized,
                             "source": observed_text_path}
                elif rendered_sha256(text) == (
                        str(expected.get("rendered_sha256") or "")
                        or rendered_sha256(str(expected.get("text") or ""))):
                    proof = {"level": "rendered", "sha256": normalized,
                             "rendered_sha256": rendered_sha256(text),
                             "source": observed_text_path}
                else:
                    raise DotError(
                        "对账原文与信封内容不一致（message_mismatch）；"
                        "不能登记为同一交接")
            else:
                if str(request.get("kind") or "") == "POST_PASS_REVIEW":
                    raise DotError(
                        "POST_PASS 对账必须提供真实会话原文"
                        "（observed_text_path）；自报摘要（claimed）不能证明"
                        "会话里那条就是本交接，也不足以支持复核完成")
                if not message_sha256:
                    raise DotError(
                        "对账必须提供 observed_text_path 或 message_sha256")
                if message_sha256 != str(
                        (request.get("message") or {}).get("sha256") or ""):
                    raise DotError("对账摘要与信封不一致")
            verification = None
            if reply or reply_path:
                reply_obj = reply or load_json(reply_path, None, required=True)
                base_dir = (os.path.dirname(os.path.abspath(reply_path))
                            if reply_path else results_dir(root))
                verification = verify_reply(
                    reply_obj, base_dir, await_spec=request.get("await") or {},
                    message=request.get("message") or {},
                    sections_expected=(request.get("sections_expected") or []),
                    end_marker=str(request.get("end_marker") or ""),
                    require_capture=(request.get("kind") == "POST_PASS_REVIEW"),
                    request_marker=str(request.get("request_marker")
                                       or f"[COPILOT-REQ:{request_id}]"),
                    require_request_marker=bool(
                        (request.get("reply_contract") or {}).get(
                            "request_marker_echo")),
                    foreign_markers=foreign_binding_markers(root, request_id))
                if not verification["ok"]:
                    raise DotError("对账回执不完整，不能推进 RECEIVED："
                                   + "；".join(verification["problems"]))
            request["sent_proof"] = {"level": proof["level"],
                                     "sha256": proof.get("sha256") or "",
                                     "rendered_sha256": proof.get("rendered_sha256") or "",
                                     "source": proof.get("source") or "",
                                     "at": now_iso(), "via": "reconcile"}
            request["reconcile"] = {
                "verdict": verdict, "at": now_iso(),
                "message_sha256": proof.get("sha256") or message_sha256,
                "proof_level": proof["level"],
                "evidence": evidence_path, "note": note,
            }
            hops = []
            if before == "PREPARED":
                request["state"] = "SENT"
                _history(request, before="PREPARED", after="SENT", by="agent",
                         note=f"只读对账确认已发送（{proof['level']}）；不重发",
                         evidence=evidence_path)
                hops.append("SENT")
            if verification is not None:
                request["state"] = "RECEIVED"
                request["reply"] = {
                    "path": verification["path"],
                    "sha256": verification["sha256"],
                    "length": verification["length"],
                    "verified_at": now_iso(),
                    "capture": verification["capture"],
                    "verification_level": verification["verification_level"],
                    "binding": verification["binding"],
                    "recovered": True,
                    "problems": [],
                }
                _history(request, before=hops[-1] if hops else before,
                         after="RECEIVED", by="agent",
                         note="对账时补齐有效回执", evidence=verification["path"])
                hops.append("RECEIVED")
            elif request["state"] != "WAITING":
                request["state"] = "WAITING"
                _history(request, before=hops[-1] if hops else before,
                         after="WAITING", by="agent",
                         note="确认已发送，等待回执；不重发",
                         evidence=evidence_path)
                hops.append("WAITING")
            request["write_in_flight"] = False
            save_request(root, request)
            return {"state": request["state"], "request": request,
                    "resent": False, "hops": hops,
                    "proof_level": proof["level"]}
        if verdict == "ambiguous":
            attempts = list(request.get("reconcile_attempts") or [])
            attempts.append({"at": now_iso(), "verdict": verdict,
                             "unique": bool(unique), "submitted": bool(submitted),
                             "note": note, "evidence": evidence_path})
            request["reconcile_attempts"] = attempts[-20:]
            _history(request, before=before, after=before, by="agent",
                     note="对账无法确认送达；保持原状态，不重发",
                     evidence=evidence_path)
            save_request(root, request)
            return {"state": before, "request": request, "resent": False,
                    "reason": "unconfirmed"}
        # not_found：查无消息不证明未送达（可能迟到），只交人工决定是否重发。
        request["state"] = "NEEDS_USER"
        request["reconcile"] = {
            "verdict": verdict, "at": now_iso(),
            "message_sha256": message_sha256, "evidence": evidence_path,
            "note": note, "unique_search": bool(unique),
            "requires_redelivery_decision": True,
        }
        _history(request, before=before, after="NEEDS_USER", by="agent",
                 note="对账未找到本方消息；不重发，交用户/主代理决定是否接受"
                      "重复风险",
                 evidence=evidence_path)
        save_request(root, request)
        return {"state": "NEEDS_USER", "request": request, "resent": False,
                "requires_redelivery_decision": True}


def _queue_mark(root: str | None, ref: str, status: str, note: str = "") -> None:
    """把队列项与信封状态对齐；队列只是投递提示，不是状态事实来源。"""
    queue_file = STORE.queue_path(root or dot_root())
    try:
        queue = load_json(queue_file, None)
    except DotError:
        return
    if not queue:
        return
    changed = False
    for item in queue.get("items") or []:
        if item.get("ref") != ref or item.get("status") not in ("pending",):
            continue
        item["status"] = status
        item["note"] = note or item.get("note") or ""
        item["updated_at"] = now_iso()
        changed = True
    if changed:
        write_json_atomic(queue_file, queue)


def reissue_permit(root: str | None = None, *, request_id: str, reason: str,
                   accepted_redelivery_risk: bool = False,
                   target_reconfirmed: bool = False, holder: str = "",
                   permit_ttl_s: float = 0) -> dict:
    """情况 B 的唯一恢复入口：重新签发单次许可，恢复同一逻辑交接。

    前置条件全部满足才签发：许可已消费、对账结论为未找到、调用方显式接受
    重复风险、目标会话已重新确认、业务授权仍有效。旧许可进 `permit_history`，
    新许可是 `unused`；不新建信封、不新建责任。
    """
    root = root or dot_root()
    path = request_path(root, request_id)
    with STORE._Guard(path + ".guard"):
        request = load_request(root, request_id)
        if request.get("state") not in ("NEEDS_USER", "SEND_UNKNOWN"):
            raise DotConflict(
                f"只有 NEEDS_USER/SEND_UNKNOWN 可重新签发许可，当前 "
                f"{request.get('state')}")
        permit = request.get("single_send_permit") or {}
        if permit.get("state") != "consumed":
            raise DotError("没有已消费的许可可重新签发")
        reconcile_info = request.get("reconcile") or {}
        if reconcile_info.get("verdict") != "not_found" and not \
                accepted_redelivery_risk:
            raise DotNeedsUser(
                "对账尚未给出“未找到”结论；查无消息不等于未送达（可能迟到）。"
                "确需重发须显式接受重复风险")
        if not accepted_redelivery_risk:
            raise DotNeedsUser(
                "重新签发发送许可等于接受重复消息风险；必须显式 "
                "--accept-redelivery-risk 并说明理由")
        if len(str(reason or "").strip()) < 10:
            raise DotError("重新签发许可必须给出至少 10 字的理由")
        if not target_reconfirmed:
            raise DotNeedsUser(
                "目标会话可能已变化；必须重新确认 dot_id/chat_id/tab_id/"
                "profile 并显式 --target-reconfirmed")
        auth = business_authorization_status(request)
        if _business_authorization_required(
                str(request.get("kind") or "")) and not auth["valid"]:
            raise DotNeedsUser(
                f"业务授权无效（{auth.get('reason')}），不能重新签发许可")
        history = list(request.get("permit_history") or [])
        history.append({**permit, "voided_at": now_iso(),
                        "void_reason": "reissue", "reissued_by": holder})
        request["permit_history"] = history[-20:]
        request["single_send_permit"] = {
            "state": "unused",
            "permit_id": "PERMIT-" + uuid.uuid4().hex[:12],
            "issued_at": now_iso(),
            "target": _permit_target(
                dot_id=(request.get("dot_identity") or {}).get("dot_id") or "",
                chat_id=(request.get("dot_identity") or {}).get("chat_id")
                or "",
                profile=(request.get("browser") or {}).get("profile") or "",
                tab_id=(request.get("browser") or {}).get("tab_id") or "",
                task_id=str(request.get("task_id") or ""),
                kind=str(request.get("kind") or "")),
            "expires_at": ((datetime.now().astimezone()
                            + timedelta(seconds=float(permit_ttl_s))).isoformat(
                                timespec="seconds")
                           if float(permit_ttl_s or 0) > 0 else None),
            "consumed_at": None,
            "consumed_by": None,
            "consumed_from_state": None,
            "reissued_from": str(permit.get("permit_id") or ""),
        }
        reissues = list(request.get("permit_reissues") or [])
        reissues.append({"at": now_iso(), "by": holder, "reason": reason,
                         "accepted_redelivery_risk": True,
                         "target": _target_identity(request),
                         "reconcile_verdict": reconcile_info.get("verdict")})
        request["permit_reissues"] = reissues[-20:]
        before = request.get("state")
        request["state"] = "PREPARED"
        request["write_in_flight"] = False
        request["execution_holder"] = ""
        _history(request, before=before, after="PREPARED", by="copilot",
                 note="重新签发单次许可（接受重复风险）：" + reason,
                 evidence=str(reconcile_info.get("evidence") or ""))
        save_request(root, request)
        STORE.queue_add(root, kind="bridge", ref=request_id,
                        priority="decision",
                        profile=str((request.get("browser") or {})
                                    .get("profile") or ""),
                        tab_id=(request.get("browser") or {}).get("tab_id") or "",
                        note="重新签发的单次许可：可发送")
        return {"request": request, "state": "PREPARED",
                "permit_id": request["single_send_permit"]["permit_id"],
                "resent": False,
                "note": "许可已重新签发；实际发送仍需前台执行并再次消耗许可"}


def supersede(root: str | None = None, *, request_id: str, reason: str,
              by_request_id: str = "") -> dict:
    """把“未发送、不再使用”的信封显式关闭，避免滞留 PAUSED（C3）。"""
    root = root or dot_root()
    request = load_request(root, request_id)
    if request.get("state") == "DISPOSED":
        return {"changed": False, "request": request, "reason": "already_disposed"}
    if request.get("state") not in ("PREPARED", "PAUSED", "NEEDS_USER",
                                    "FAILED"):
        raise DotConflict(
            f"当前状态 {request.get('state')} 不能 supersede")
    if (request.get("single_send_permit") or {}).get("state") == "consumed":
        raise DotConflict(
            "发送许可已消费的信封不能 supersede：必须先对账确认是否已送达")
    if len(str(reason or "").strip()) < 6:
        raise DotError("supersede 必须给出理由")
    if by_request_id:
        if by_request_id == request_id:
            raise DotError("不能由自己 supersede 自己")
        load_request(root, by_request_id)  # 目标必须存在
    before = request.get("state")
    request["state"] = "DISPOSED"
    request["disposed"] = {
        "at": now_iso(), "disposition": "superseded", "note": reason,
        "superseded_by": by_request_id or None,
    }
    _history(request, before=before, after="DISPOSED", by="copilot",
             note="已关闭为 superseded：" + reason,
             evidence=by_request_id)
    save_request(root, request)
    _queue_mark(root, request_id, "superseded", reason)
    return {"changed": True, "request": request}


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


def pause(root: str | None = None, *, request_id: str, note: str = "",
          reason_code: str = "") -> dict:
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
    request["pause_reason"] = reason_code or ""
    request["state"] = "PAUSED"
    _history(request, before=before, after="PAUSED", by="copilot", note=note,
             evidence=reason_code)
    save_request(root, request)
    return {"changed": True, "request": request}


def resume(root: str | None = None, *, request_id: str, note: str = "",
           target_reconfirmed: bool = False,
           no_send_evidence: bool = False) -> dict:
    """恢复暂停；PAUSED 永不回到可发送状态（AGENTS.md 不变量）。

    * 许可已消费 → `SEND_UNKNOWN`（只能对账）；
    * 许可未消费且原状态是 PREPARED → **拒绝**：要恢复这次逻辑交接必须用
      `prepare_successor` 新建一封带新许可的后续信封，旧信封关闭为
      superseded（保留历史，不重复责任）；
    * 其余非发送状态 → 回到原状态。
    """
    root = root or dot_root()
    request = load_request(root, request_id)
    if request.get("state") != "PAUSED":
        raise DotConflict(f"只有 PAUSED 可恢复，当前 {request.get('state')}")
    target = request.get("paused_from") or "NEEDS_USER"
    permit = _permit_status(request)
    basis = {"at": now_iso(), "note": note,
             "permit_id": permit.get("permit_id"),
             "permit_state": permit.get("state")}
    if permit["state"] == "consumed":
        target = "SEND_UNKNOWN"
        basis["reason"] = "permit_consumed"
    elif target == "PREPARED":
        raise DotConflict(
            "PAUSED 不可直接回到 PREPARED（会重新打开发送）；恢复未发送的"
            "交接请用 bridge-succeed 新建带新许可的后续信封")
    if target not in ("SENT", "WAITING", "RECEIVED",
                      "SEND_UNKNOWN", "NEEDS_USER", "FAILED"):
        target = "NEEDS_USER"
    request["resume_basis"] = basis
    request["state"] = target
    _history(request, before="PAUSED", after=target, by="copilot",
             note=note or "恢复暂停", evidence=target)
    save_request(root, request)
    return {"request": request, "state": target, "basis": basis}


def prepare_successor(root: str | None = None, *, request_id: str,
                      reason: str, no_send_evidence: bool = False,
                      target_reconfirmed: bool = False,
                      business_authorization: dict | None = None,
                      profile: str = "", tab_id: int | str = "",
                      holder: str = "") -> dict:
    """为“暂停且从未发送”的交接创建后续信封（C3 的唯一安全恢复路径）。

    保留原信封与历史（关闭为 superseded），同一 dedupe_key/intent 只能有一个
    活跃信封；后续信封拿到**新的**未消费许可。前置条件：许可未消费、没有任何
    发送结果或回执、已确认目标会话中没有本方消息、目标已重新确认、业务授权
    仍有效（或本次显式补充）。
    """
    root = root or dot_root()
    old = load_request(root, request_id)
    if old.get("state") != "PAUSED":
        raise DotConflict(f"只有 PAUSED 可创建后续信封，当前 {old.get('state')}")
    if (old.get("single_send_permit") or {}).get("state") == "consumed":
        raise DotConflict(
            "许可已消费的暂停信封不能创建后续信封：必须先对账确认是否已送达")
    if old.get("result_ids") or old.get("reply") or old.get("sent_proof"):
        raise DotConflict(
            "该信封已有发送/回执记录，不能当作“未发送”重建；请按对账流程处理")
    if not no_send_evidence:
        raise DotNeedsUser(
            "创建后续信封前必须确认目标会话中没有本方消息（--no-send-evidence）")
    if not target_reconfirmed:
        raise DotNeedsUser(
            "创建后续信封前必须重新确认 dot_id/chat_id/tab_id/profile"
            "（--target-reconfirmed）")
    if len(str(reason or "").strip()) < 10:
        raise DotError("创建后续信封必须给出至少 10 字的理由")
    auth_record = old.get("business_authorization") or {}
    if business_authorization:
        auth_record = normalize_business_authorization(
            business_authorization, task_id=str(old.get("task_id") or ""),
            scope=str(old.get("kind") or ""),
            required=bool(auth_record.get("required")))
    auth = {"valid": False, "reason": "missing"}
    if auth_record.get("present") or auth_record.get("required"):
        probe = dict(old)
        probe["business_authorization"] = auth_record
        auth = business_authorization_status(probe)
        if not auth["valid"]:
            raise DotNeedsUser(
                f"业务授权无效（{auth.get('reason')}），不能重建交接")
    identity = _target_identity(old)
    identity["profile"] = str(profile or identity["profile"])
    identity["tab_id"] = str(tab_id or identity["tab_id"])
    outbound = old.get("outbound") or {}
    prepared = prepare(
        root, kind=str(old.get("kind") or "CONSULT"),
        dot_id=identity["dot_id"], chat_id=identity["chat_id"],
        display_name=str((old.get("dot_identity") or {}).get("display_name")
                         or ""),
        profile=identity["profile"], tab_id=identity["tab_id"],
        message=_strip_reply_contract(
            str((old.get("message") or {}).get("body_original")
                or (old.get("message") or {}).get("body") or "")),
        responsibility_id=str(old.get("responsibility_id") or ""),
        task_id=str(old.get("task_id") or ""),
        policy=str(outbound.get("policy") or "foreground-authorized"),
        foreground=bool(outbound.get("send_allowed")),
        timeout_s=float((old.get("await") or {}).get("timeout_s") or 180),
        stability_window_s=float(
            (old.get("await") or {}).get("stability_window_s") or 30),
        min_reads=int((old.get("await") or {}).get("min_reads") or 3),
        min_reply_chars=int((old.get("message") or {}).get("min_reply_chars")
                            or 0),
        update_id=str(old.get("update_id") or ""),
        refs=list(outbound.get("refs") or []),
        sections=list(old.get("sections_expected") or []),
        end_marker=str(old.get("end_marker") or ""),
        dedupe_key=str(old.get("dedupe_key") or ""),
        business_authorization=auth_record if auth.get("valid") else None,
        permit_ttl_s=0, supersedes=request_id)
    new_request = prepared["request"]
    new_request["supersedes"] = request_id
    new_request["recovery_reason"] = reason
    new_request["recovered_by"] = holder
    save_request(root, new_request)
    old["state"] = "DISPOSED"
    old["disposed"] = {"at": now_iso(), "disposition": "superseded",
                       "note": reason, "superseded_by":
                           str(new_request.get("request_id") or "")}
    _history(old, before="PAUSED", after="DISPOSED", by="copilot",
             note="由后续信封承接：" + reason,
             evidence=str(new_request.get("request_id") or ""))
    save_request(root, old)
    _queue_mark(root, request_id, "superseded", reason)
    return {"created": True, "request": new_request, "superseded": request_id,
            "permit_id": (new_request.get("single_send_permit") or {})
            .get("permit_id")}


def scan_recovery(request: dict) -> dict:
    """只读分类一封请求的可恢复性（C7）；不写文件、不发消息、不调用模型。

    分类只决定“下一步该走哪个显式命令”，不代表恢复已经发生。任何分类都不
    允许自动重发：已消费许可只能对账或按显式风险接受重新签发。
    """
    state = str(request.get("state") or "")
    permit = _permit_status(request)
    auth = business_authorization_status(request)
    auth_required = bool((request.get("business_authorization") or {}).get("required"))
    outbound = request.get("outbound") or {}
    has_evidence = bool(request.get("result_ids") or request.get("sent_proof")
                        or request.get("reply"))
    row = {
        "request_id": str(request.get("request_id") or ""),
        "kind": str(request.get("kind") or ""),
        "state": state,
        "permit_state": permit["state"],
        "permit_expired": permit["expired"],
        "permit_id": permit["permit_id"],
        "business_authorization": {
            "required": auth_required, "valid": auth["valid"],
            "reason": auth.get("reason")},
        "send_allowed": bool(outbound.get("send_allowed")),
        "has_send_evidence": has_evidence,
        "classification": "unknown",
        "recoverable": False,
        "requires": [],
        "command": "",
        "note": "",
    }
    rid = row["request_id"]

    def mark(name: str, *, recoverable: bool = False, requires=None,
             command: str = "", note: str = "") -> dict:
        row.update({"classification": name, "recoverable": recoverable,
                    "requires": list(requires or []), "command": command,
                    "note": note})
        return row

    if state in FINAL_STATES:
        return mark("terminal", note="已终结，不需要恢复")
    if permit["state"] == "consumed" and not has_evidence:
        # 已点击但无任何结果/回执：结果未知，只能对账。
        if state == "PREPARED":
            return mark(
                "send_outcome_unknown", recoverable=False,
                requires=["登记 SENT/SEND_UNKNOWN 或只读对账"],
                command=(f"dot_control.py bridge-reconcile --id {rid} "
                         "--verdict conversation_found|not_found|ambiguous "
                         "--observed-text <会话原文文件>"),
                note="许可已消费但没有结果：既不能当作未发送，也不能自动重发")
        if state == "PAUSED":
            return mark(
                "paused_needs_reconciliation", recoverable=False,
                requires=["先恢复为 SEND_UNKNOWN，再只读对账"],
                command=(f"dot_control.py bridge-resume --id {rid} --note "
                         "\"许可已消费：恢复为 SEND_UNKNOWN 以便对账\""),
                note="已消费许可的暂停信封不可重建；恢复后只能对账")
    if state == "SEND_UNKNOWN":
        return mark(
            "send_unknown", recoverable=False,
            requires=["原会话按 marker + 原文/摘要对账"],
            command=(f"dot_control.py bridge-reconcile --id {rid} "
                     "--verdict conversation_found|not_found|ambiguous "
                     "--observed-text <会话原文文件>"),
            note="SEND_UNKNOWN 永不自动重发；查无消息不等于未送达")
    if state == "PAUSED":
        if permit["state"] != "consumed" and not has_evidence:
            return mark(
                "paused_resumable", recoverable=True,
                requires=["确认未发送（--no-send-evidence）",
                          "重新确认目标（--target-reconfirmed）",
                          "业务授权仍有效", "理由 ≥10 字"],
                command=(f"dot_control.py bridge-succeed --id {rid} --reason "
                         "\"<确认未发送的原因>\" --no-send-evidence "
                         "--target-reconfirmed"),
                note="许可未消费的暂停交接由后续信封承接（新许可），"
                     "旧信封关闭为 superseded")
        return mark(
            "paused_not_recoverable", recoverable=False,
            requires=["核对发送/回执证据"],
            note="暂停信封已有发送证据或状态不明：按对账流程处理")
    if state == "PREPARED":
        if not auth["valid"] and auth_required:
            return mark(
                "needs_business_authorization", recoverable=False,
                requires=["用户原文授权"],
                command=(f"dot_control.py progress-business-auth --state "
                         "<state.json> 或 bridge-authorize-business"),
                note="没有用户业务授权不能发送")
        if not outbound.get("send_allowed"):
            return mark(
                "needs_foreground", recoverable=False,
                requires=["前台会话显式开启发送"],
                command=(f"dot_control.py bridge-permit --id {rid} "
                         "--holder <session-token>"),
                note="草稿状态：需要前台授权后才能消耗发送许可")
        return mark(
            "dispatchable", recoverable=True, requires=["单次发送许可"],
            command=(f"dot_control.py bridge-permit --id {rid} "
                     "--holder <session-token>"),
            note="可以按单次许可发送；发送许可消耗后永不重发")
    if state in ("SENT", "WAITING"):
        return mark("awaiting_reply", recoverable=False,
                    requires=["等待 Dot 回复或超时后登记结果"],
                    note="已发送，只能等待或登记结果；不得重发")
    if state in ("RECEIVED", "RECORDED"):
        return mark("reply_available", recoverable=False,
                    requires=["本地解析与处置"],
                    note="回执已收到，等待本地解析")
    if state == "NEEDS_USER":
        return mark("needs_user", recoverable=False,
                    requires=["用户决定"], note="需要用户决策，不自动推进")
    if state == "FAILED":
        if permit["state"] == "consumed":
            return mark(
                "failed_after_click", recoverable=False,
                requires=["核对是否实际送达"],
                command=(f"dot_control.py bridge-pause --id {rid} && "
                         f"dot_control.py bridge-resume --id {rid}"),
                note="点击后的失败可能已送达：恢复后进入 SEND_UNKNOWN，"
                     "只能对账")
        return mark("failed_not_sent", recoverable=False,
                    requires=["核对原因后按新结论处理"],
                    note="未点击的失败不产生重复风险，但仍不自动重发")
    return mark("unknown", note=f"未识别的状态：{state}")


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
