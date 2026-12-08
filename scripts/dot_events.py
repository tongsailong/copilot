#!/usr/bin/env python3
"""Dot 活动事件账本（本地过程证据，不等于 Dot 页面 Activity）。

区分三类事实，禁止互相冒充：

* **本地活动事件**（本模块，`.dot/activity-events.jsonl`）：Copilot/ZCode 真实
  发生的协作动作，带 `responsibility_id` / `source_task_id` / `event_id` / 时间 /
  类型 / 结果 / 证据引用；
* **Dot 页面 Activity**（`dot_observer`）：外部长期 Agent 侧可见的条目，只有读取
  到页面内容时才有证据；
* **责任生命周期**（`dot_registry`）：持久化责任账本。

事件按稳定业务键去重：同一任务、同一责任、同一事件对象只保留一条，崩溃重入与
重复调度不会制造第二条“已执行”。事件记录“已经发生”，计划与草稿不得写成事件。

本模块只做追加式落盘与只读查询；不联网、不操作浏览器、不调用模型、不改任务状态。
"""

from __future__ import annotations

import os

import dot_store as STORE

SCHEMA = "copilot-dot-activity-event/v1"

# C5 要求覆盖的活动类型。新增类型必须同时更新本常量与文档，避免自由字符串。
ACTIVITY_TYPES = (
    "HANDOFF_RECEIVED",
    "RESPONSIBILITY_CREATED",
    "RESPONSIBILITY_UPDATED",
    "POST_PASS_REVIEW_REQUESTED",
    "POST_PASS_REVIEW_ACKNOWLEDGED",
    "POST_PASS_REVIEW_STARTED",
    "REVIEW_STARTED",
    "GUIDANCE_ISSUED",
    "ZCODE_EXECUTION_STARTED",
    "ZCODE_EXECUTION_REPORTED",
    "COPILOT_REVIEW_COMPLETED",
    "DELIVERY_STARTED",
    "DELIVERY_COMPLETED",
    "BLOCKED",
    "USER_DECISION_RECEIVED",
)

# 只有这些事件表示“外部已确认”，其余都只表示本地动作。
EXTERNAL_CONFIRMED = ("HANDOFF_RECEIVED",)

# 阶段语义：事件名本身只说明“发生了什么”，阶段说明“属于哪一层工作”。
# 时间差不是阶段证据，因此阶段必须显式落盘，且只允许下列固定映射。
STAGE_BY_TYPE = {
    "HANDOFF_RECEIVED": "handoff",
    "RESPONSIBILITY_CREATED": "responsibility",
    "RESPONSIBILITY_UPDATED": "responsibility",
    "POST_PASS_REVIEW_REQUESTED": "review",
    "POST_PASS_REVIEW_ACKNOWLEDGED": "review",
    "POST_PASS_REVIEW_STARTED": "review",
    "REVIEW_STARTED": "review",
    "COPILOT_REVIEW_COMPLETED": "review",
    "GUIDANCE_ISSUED": "review",
    "ZCODE_EXECUTION_STARTED": "engineering",
    "ZCODE_EXECUTION_REPORTED": "engineering",
    "DELIVERY_STARTED": "delivery",
    "DELIVERY_COMPLETED": "delivery",
    "BLOCKED": "block",
    "USER_DECISION_RECEIVED": "decision",
}


def events_path(root: str | None = None) -> str:
    """root 是 Dot 存储根（`.copilot-tasks/.dot`），与 registry/bridge 一致。"""
    return os.path.join(root or STORE.dot_root(), "activity-events.jsonl")


def _normalize_refs(values) -> list[str]:
    out: list[str] = []
    for value in values or []:
        for part in str(value).split(","):
            part = part.strip()
            if part and part not in out:
                out.append(part)
    return out


def event_key(event_type: str, task_id: str, responsibility_id: str,
              *, key: str = "", result: str = "", detail: str = "") -> str:
    """稳定业务键：同类型、同任务、同责任、同对象只算一次。"""
    return STORE.sha256_text(STORE.canonical_json({
        "type": event_type,
        "task_id": task_id,
        "responsibility_id": responsibility_id,
        "key": str(key or ""),
        "result": str(result or ""),
        "detail": str(detail or ""),
    }))


def list_events(root: str | None = None, *, task_id: str = "",
                responsibility_id: str = "", event_type: str = "",
                limit: int = 0) -> list[dict]:
    rows = STORE.read_jsonl(events_path(root))
    out = []
    for row in rows:
        if task_id and str(row.get("source_task_id") or "") != task_id:
            continue
        if responsibility_id and str(row.get("responsibility_id") or "") != \
                responsibility_id:
            continue
        if event_type and str(row.get("event_type") or "") != event_type:
            continue
        out.append(row)
    if limit and len(out) > limit:
        out = out[-limit:]
    return out


def append_event(root: str | None, event_type: str, *, task_id: str,
                 responsibility_id: str = "", result: str = "",
                 detail: str = "", evidence_refs=None, key: str = "",
                 actor: str = "copilot", stage: str = "") -> dict:
    """追加一条活动事件；同一稳定键已存在时返回既有记录（幂等）。

    只允许记录**已发生**的动作：调用方必须先完成动作再登记，不能把计划、
    草稿或“发送成功”当作“Dot 已确认”。
    """
    if event_type not in ACTIVITY_TYPES:
        raise STORE.DotError(f"未知活动类型：{event_type}")
    expected_stage = STAGE_BY_TYPE.get(event_type, "")
    if stage and expected_stage and stage != expected_stage:
        raise STORE.DotError(
            f"事件 {event_type} 属于阶段 {expected_stage}，不接受 {stage}")
    if not str(task_id or "").strip():
        raise STORE.DotError("活动事件必须带 source_task_id")
    path = events_path(root)
    STORE.ensure_dir(os.path.dirname(path))
    identity = event_key(event_type, task_id, responsibility_id, key=key,
                         result=result, detail=detail)
    stable_key = str(key or "")
    with STORE._Guard(path + ".lock"):
        rows = STORE.read_jsonl(path)
        for row in rows:
            if row.get("event_id") == identity:
                return {"created": False, "event": row,
                        "reason": "duplicate_event_key"}
        if stable_key:
            # 稳定业务键去重：同一事实（同类型/同任务/同对象）只记一次，
            # 状态演化（PREPARED→SENT→RECEIVED）不产生新的同类事件。
            for row in rows:
                if (str(row.get("key") or "") == stable_key
                        and row.get("event_type") == event_type
                        and row.get("source_task_id") == task_id):
                    return {"created": False, "event": row,
                            "reason": "duplicate_event_key"}
        row = {
            "schema": SCHEMA,
            "event_id": identity,
            "event_type": event_type,
            "stage": STAGE_BY_TYPE.get(event_type, ""),
            "external": event_type in EXTERNAL_CONFIRMED,
            "source_task_id": task_id,
            "responsibility_id": responsibility_id,
            "key": stable_key,
            "result": str(result or ""),
            "detail": str(detail or ""),
            "evidence_refs": _normalize_refs(evidence_refs),
            "actor": str(actor or "copilot"),
            "at": STORE.now_iso(),
        }
        STORE.append_jsonl(path, row)
    return {"created": True, "event": row}


def timeline(root: str | None = None, *, task_id: str,
             limit: int = 200) -> list[dict]:
    return list_events(root, task_id=task_id, limit=limit)


def summary(root: str | None = None, *, task_id: str) -> dict:
    rows = timeline(root, task_id=task_id)
    counts: dict[str, int] = {}
    for row in rows:
        name = str(row.get("event_type") or "")
        counts[name] = counts.get(name, 0) + 1
    return {
        "schema": "copilot-dot-activity-summary/v1",
        "task_id": task_id,
        "count": len(rows),
        "counts": counts,
        "first_at": rows[0].get("at") if rows else None,
        "last_at": rows[-1].get("at") if rows else None,
    }
