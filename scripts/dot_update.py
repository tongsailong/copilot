#!/usr/bin/env python3
"""Engineering Outcome → Dot UPDATE。

只允许反馈 ZCode 已验证的事实；七类验证状态彼此不可替代：

modified / built / tested / device_verified / committed / pushed / released

投递状态只允许逐级推进：

SENT → RECEIVED → ACKNOWLEDGED → CONTEXT_UPDATED

消息发送成功不等于 Dot 记忆更新。`CONTEXT_UPDATED` 必须另有独立可复读的
原生持久变化；只有 Dot 自述时停在 `ACKNOWLEDGED`。
"""

from __future__ import annotations

import os

import dot_bridge as BRIDGE
from dot_store import (
    DotConflict,
    DotError,
    dot_root,
    ensure_dir,
    load_json,
    new_update_id,
    now_iso,
    normalize_message,
    sha256_text,
    write_json_atomic,
)

SCHEMA = "copilot-dot-update/v1"
VERIFICATION_KINDS = ("modified", "built", "tested", "device_verified",
                      "committed", "pushed", "released")
DELIVERY_STATES = ("DRAFT", "SENT", "RECEIVED", "ACKNOWLEDGED",
                   "CONTEXT_UPDATED")
_DELIVERY_ORDER = {name: index for index, name in enumerate(DELIVERY_STATES)}
_KIND_LABEL = {
    "modified": "已修改",
    "built": "已构建",
    "tested": "已测试",
    "device_verified": "已真机验证",
    "committed": "已提交",
    "pushed": "已推送",
    "released": "已发布",
}


def updates_dir(root: str | None = None) -> str:
    return os.path.join(root or dot_root(), "updates")


def update_path(root: str | None, update_id: str) -> str:
    return os.path.join(updates_dir(root), f"{update_id}.json")


def _normalize_facts(facts, *, project: str, version: str) -> list[dict]:
    if not isinstance(facts, list) or not facts:
        raise DotError("UPDATE 至少需要一条已验证事实")
    normalized = []
    for index, raw in enumerate(facts):
        if not isinstance(raw, dict):
            raise DotError(f"fact[{index}] 必须是对象")
        kind = str(raw.get("kind") or "").strip()
        if kind not in VERIFICATION_KINDS:
            raise DotError(f"fact[{index}] 未知验证类型：{kind}")
        statement = str(raw.get("statement") or "").strip()
        if not statement:
            raise DotError(f"fact[{index}] 缺少 statement")
        evidence = [str(item).strip() for item in
                    (raw.get("evidence_refs") or []) if str(item).strip()]
        if not evidence:
            raise DotError(f"fact[{index}] 缺少证据引用；未验证事实不得反馈")
        fact_project = str(raw.get("project") or project)
        fact_version = str(raw.get("version") or version)
        if fact_project != project or fact_version != version:
            raise DotError(
                f"fact[{index}] 的项目/版本与 UPDATE 不一致；"
                "不同版本事实不得混在同一条更新里")
        normalized.append({
            "kind": kind,
            "label": _KIND_LABEL[kind],
            "statement": statement,
            "evidence_refs": evidence,
            "project": fact_project,
            "version": fact_version,
        })
    return normalized


def _bullet(items) -> str:
    values = [str(item).strip() for item in (items or []) if str(item).strip()]
    if not values:
        return "- 无"
    return "\n".join(f"- {item}" for item in values)


def build_message(update: dict) -> str:
    facts = update.get("facts") or []
    fact_lines = "\n".join(
        f"- [{item['kind']} · {item.get('label') or item['kind']}] "
        f"{item['statement']}（证据："
        f"{', '.join(item['evidence_refs'])}）" for item in facts)
    missing = [kind for kind in VERIFICATION_KINDS
               if kind not in {item["kind"] for item in facts}]
    missing_labels = "、".join(_KIND_LABEL[kind] for kind in missing) or "无"
    return normalize_message(f"""工程结果更新 {update['update_id']}

原始目标：{update.get('objective') or '未记录'}
工程任务：{update.get('task_id') or '未记录'}
项目与版本：{update.get('project')} @ {update.get('version')}

已验证事实（只列有证据的事实）：
{fact_lines}

未验证/未执行：{missing_labels}

已解决问题：
{_bullet(update.get('solved_items'))}

未解决问题：
{_bullet(update.get('unresolved_items'))}

用户最新决策：
{_bullet(update.get('user_decisions'))}

后续观察指标：
{_bullet(update.get('follow_up_metrics'))}

证据引用：
{_bullet(update.get('evidence_refs'))}

请更新相关长期工作上下文；修正已被上述证据否定的假设；保留历史决策及其
适用范围；更新未解决事项；识别后续研究任务；确认收到本更新内容。不要把推测
写成事实，也不要把"收到消息"当成"已完成"。

结尾必须单独一行输出：`[COPILOT-UPDATE-ACK-END:{update['update_id']}]`""")


def build(root: str | None = None, *, task_id: str, project: str,
          version: str, responsibility_id: str = "", dot_id: str,
          dot_chat_id: str, objective: str, facts, solved_items=None,
          unresolved_items=None, user_decisions=None,
          follow_up_metrics=None, evidence_refs=None,
          task_state_path: str = "", update_id: str = "") -> dict:
    root = root or dot_root()
    if not task_id:
        raise DotError("UPDATE 必须带工程任务 ID")
    if task_state_path:
        state = load_json(task_state_path, None, required=True)
        actual = state.get("task_id") or ""
        if actual and actual != task_id:
            raise DotError(f"任务状态 task_id={actual} 与 --task-id 不一致")
        if not objective:
            objective = state.get("goal") or ""
    normalized = _normalize_facts(facts, project=project, version=version)
    update_id = update_id or new_update_id()
    path = update_path(root, update_id)
    if os.path.exists(path):
        raise DotConflict(f"UPDATE 已存在：{update_id}")
    update = {
        "schema": SCHEMA,
        "update_id": update_id,
        "task_id": task_id,
        "project": project,
        "version": version,
        "responsibility_id": responsibility_id,
        "dot_identity": {"dot_id": dot_id, "chat_id": dot_chat_id},
        "objective": objective,
        "facts": normalized,
        "verified_kinds": [kind for kind in VERIFICATION_KINDS
                           if kind in {item["kind"] for item in normalized}],
        "not_verified_kinds": [kind for kind in VERIFICATION_KINDS
                               if kind not in {item["kind"]
                                               for item in normalized}],
        "solved_items": list(solved_items or []),
        "unresolved_items": list(unresolved_items or []),
        "user_decisions": list(user_decisions or []),
        "follow_up_metrics": list(follow_up_metrics or []),
        "evidence_refs": [str(item) for item in (evidence_refs or [])
                          if str(item).strip()],
        "delivery_state": "DRAFT",
        "delivery": {
            "SENT": None, "RECEIVED": None, "ACKNOWLEDGED": None,
            "CONTEXT_UPDATED": None,
        },
        "request_id": "",
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "history": [{
            "at": now_iso(), "from": None, "to": "DRAFT", "by": "copilot",
            "note": "仅含已验证事实；发送前需授权",
        }],
    }
    update["message"] = build_message(update)
    update["message_sha256"] = sha256_text(update["message"])
    ensure_dir(updates_dir(root))
    write_json_atomic(path, update)
    return {"created": True, "update": update, "path": path}


def load_update(root: str | None, update_id: str) -> dict:
    return load_json(update_path(root, update_id), None, required=True)


def save_update(root: str | None, update: dict) -> str:
    update["updated_at"] = now_iso()
    return write_json_atomic(update_path(root, update.get("update_id")),
                             update)


def set_delivery(root: str | None = None, *, update_id: str, state: str,
                 request_id: str = "", evidence: str = "", note: str = "",
                 quoted_facts=None, independent_observation=None,
                 by: str = "copilot") -> dict:
    state = str(state or "").upper()
    if state not in DELIVERY_STATES:
        raise DotError(f"未知投递状态：{state}")
    update = load_update(root, update_id)
    current = update.get("delivery_state") or "DRAFT"
    if _DELIVERY_ORDER[state] != _DELIVERY_ORDER[current] + 1:
        raise DotConflict(f"投递状态只能逐级推进：{current} → {state}")
    if state == "SENT":
        if not request_id:
            raise DotError("SENT 必须绑定 Bridge request_id")
        update["request_id"] = request_id
    if state == "RECEIVED":
        if not evidence:
            raise DotError("RECEIVED 必须给回复证据（回复文件或证据引用）")
    if state == "ACKNOWLEDGED":
        quotes = [str(item).strip() for item in (quoted_facts or [])
                  if str(item).strip()]
        if len(quotes) < 3:
            raise DotError("ACKNOWLEDGED 必须引述至少三项关键事实")
        if not note:
            raise DotError("ACKNOWLEDGED 必须说明确认内容")
    if state == "CONTEXT_UPDATED":
        observation = independent_observation or {}
        if not (observation.get("reference")
                and observation.get("description")):
            raise DotError(
                "CONTEXT_UPDATED 必须有独立可复读的原生持久变化证据；"
                "Dot 的自述只能证明 ACKNOWLEDGED")
    before = current
    update["delivery_state"] = state
    update.setdefault("delivery", {})[state] = {
        "at": now_iso(),
        "by": by,
        "request_id": request_id or update.get("request_id") or "",
        "evidence": evidence,
        "note": note,
        "quoted_facts": list(quoted_facts or []),
        "independent_observation": independent_observation or None,
    }
    update.setdefault("history", []).append({
        "at": now_iso(), "from": before, "to": state, "by": by,
        "note": note,
    })
    save_update(root, update)
    return {"update": update, "state": state}


def sync_from_bridge(root: str | None = None, *, update_id: str) -> dict:
    """把 Bridge 已证明的 SENT/RECEIVED 同步到 UPDATE；不推断 ACK。"""
    update = load_update(root, update_id)
    request_id = update.get("request_id")
    if not request_id:
        matches = [item for item in BRIDGE.list_requests(root)
                   if item.get("update_id") == update_id
                   and item.get("state") not in ("DISPOSED",)]
        if len(matches) == 1:
            request_id = matches[0].get("request_id")
            update["request_id"] = request_id
            save_update(root, update)
        else:
            return {"updated": False,
                    "reason": ("no_request" if not matches
                               else "ambiguous_request")}
    request = BRIDGE.load_request(root, request_id)
    request_state = request.get("state")
    current = update.get("delivery_state") or "DRAFT"
    changed = []
    if request_state in ("SENT", "WAITING", "RECEIVED", "RECORDED",
                         "DISPOSED") and current == "DRAFT":
        set_delivery(root, update_id=update_id, state="SENT",
                     request_id=request_id, by="bridge-sync",
                     note=f"Bridge 状态 {request_state}")
        current = "SENT"
        changed.append("SENT")
    if request_state in ("RECEIVED", "RECORDED", "DISPOSED") and current == "SENT":
        reply = request.get("reply") or {}
        set_delivery(root, update_id=update_id, state="RECEIVED",
                     evidence=reply.get("path") or reply.get("sha256") or "",
                     by="bridge-sync",
                     note="Bridge 观察到针对本请求的完整回复")
        current = "RECEIVED"
        changed.append("RECEIVED")
    return {
        "updated": bool(changed),
        "delivery_state": current,
        "changed": changed,
        "note": ("ACKNOWLEDGED/CONTEXT_UPDATED 仍需独立证据，不自动推进"
                 if current in ("SENT", "RECEIVED") else ""),
    }


def list_updates(root: str | None = None, *, limit: int = 100) -> list[dict]:
    directory = updates_dir(root)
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
    rows.sort(key=lambda item: item.get("created_at") or "")
    return rows[-max(1, int(limit)):]


def show(root: str | None, update_id: str) -> dict:
    return load_update(root, update_id)
