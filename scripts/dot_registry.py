#!/usr/bin/env python3
"""Dot 长期责任注册表（本地镜像，不是 Dot 原生状态的权威来源）。

九个生命周期状态：
PROPOSED / ASSIGNED / ACTIVE / WAITING / UPDATE_READY / PAUSED / COMPLETED /
CANCELLED / UNKNOWN。

三层状态严格分开：

* `observed_status`：最近一次页面观察的解读（带 observation_id）；
* `mirrored_status`：Copilot 本地期望/镜像；
* `dot_state`：Dot 原生可见声明，默认 UNKNOWN，只有带引用证据才能改。

本模块不自动关闭责任、不根据模糊匹配改生命周期、不参与 G1–G3。
"""

from __future__ import annotations

import os
from datetime import datetime

from dot_store import (
    DotConflict,
    DotError,
    canonical_json,
    ensure_dir,
    id_from,
    is_due,
    load_json,
    now_iso,
    dot_root,
    write_json_atomic,
)

SCHEMA = "copilot-dot-registry/v2"
LEGACY_SCHEMA = "copilot-dot-registry/v1"
RESPONSIBILITY_STATES = (
    "PROPOSED", "ASSIGNED", "ACTIVE", "WAITING", "UPDATE_READY",
    "PAUSED", "COMPLETED", "CANCELLED", "UNKNOWN",
)
TERMINAL_STATES = ("COMPLETED", "CANCELLED")
_UNSET = object()


def registry_path(root: str | None = None) -> str:
    return os.path.join(root or dot_root(), "registry-v2.json")


def legacy_path(root: str | None = None) -> str:
    return os.path.join(root or dot_root(), "registry.json")


def _empty_registry() -> dict:
    return {
        "schema": SCHEMA,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "imported_from": "",
        "dot_identity": {},
        "next_seq": 1,
        "responsibilities": [],
        "history": [],
    }


def _normalize_scope(scope) -> list[str]:
    if scope is None:
        return []
    if isinstance(scope, str):
        scope = [part.strip() for part in scope.split(",")]
    return [str(item).strip() for item in scope if str(item).strip()]


def _scope_key(scope) -> str:
    return canonical_json(sorted(_normalize_scope(scope)))


def _find(registry: dict, responsibility_id: str) -> dict | None:
    for item in registry.get("responsibilities", []):
        if item.get("responsibility_id") == responsibility_id:
            return item
    return None


def _require(registry: dict, responsibility_id: str) -> dict:
    item = _find(registry, responsibility_id)
    if item is None:
        raise DotError(f"责任不存在：{responsibility_id}")
    return item


def _log(registry: dict, responsibility: dict | None, op: str, *, by: str,
         note: str = "", before: str = "", after: str = "") -> None:
    entry = {
        "at": now_iso(),
        "op": op,
        "by": by,
        "note": note,
        "before": before,
        "after": after,
    }
    if responsibility is not None:
        entry["responsibility_id"] = responsibility.get("responsibility_id")
        responsibility.setdefault("history", []).append(entry)
    registry.setdefault("history", []).append(entry)


def _touch(registry: dict, responsibility: dict) -> None:
    responsibility["updated_at"] = now_iso()
    responsibility["revision"] = int(responsibility.get("revision") or 0) + 1
    registry["updated_at"] = now_iso()


def _map_legacy_state(value: str) -> str:
    text = str(value or "").strip().lower()
    mapping = {
        "active": "ACTIVE", "assigned": "ASSIGNED", "proposed": "PROPOSED",
        "waiting": "WAITING", "update_ready": "UPDATE_READY",
        "paused": "PAUSED", "completed": "COMPLETED", "closed": "COMPLETED",
        "cancelled": "CANCELLED", "canceled": "CANCELLED",
        "unknown": "UNKNOWN",
    }
    return mapping.get(text, "UNKNOWN")


def import_legacy(root: str | None = None) -> dict:
    """把 v1 registry 只读迁移到 v2；不修改、不删除 v1 文件。

    v1 的 `observed_state`（例如 DENIED_TERMINAL）来自任务证据，不冒充 Activity
    观察；保留在 `legacy` 字段，`observed_status` 仍为 UNKNOWN。
    """
    root = root or dot_root()
    target = registry_path(root)
    existing = load_json(target, None)
    if existing:
        return {"imported": False, "reason": "v2_exists"}
    legacy = load_json(legacy_path(root), None)
    if not legacy:
        return {"imported": False, "reason": "v1_missing"}
    if legacy.get("schema") != LEGACY_SCHEMA:
        raise DotError(f"未知旧注册表 schema：{legacy.get('schema')}")
    registry = _empty_registry()
    registry["imported_from"] = legacy_path(root)
    registry["imported_at"] = now_iso()
    dot = legacy.get("dot") or {}
    registry["dot_identity"] = {
        "display_name": dot.get("name") or "",
        "dot_id": dot.get("dot_id") or "",
        "chat_id": dot.get("chat_id") or "",
        "verified_at": legacy.get("updated_at") or "",
        "verification": "legacy-v1-import",
    }
    for raw in legacy.get("responsibilities", []):
        state = _map_legacy_state(raw.get("state"))
        rid = id_from("DR", raw.get("id") or raw.get("title") or "",
                      width=6)
        # 避免 id 冲突：v1 通常只有少量责任，冲突时加序号。
        seq = 1
        candidate = rid
        while _find(registry, candidate):
            seq += 1
            candidate = f"{rid}-{seq}"
        responsibility = {
            "responsibility_id": candidate,
            "dot_id": dot.get("dot_id") or "",
            "dot_chat_id": dot.get("chat_id") or "",
            "objective": raw.get("title") or raw.get("objective") or "",
            "scope": _normalize_scope(raw.get("subject", {}).keys()
                                      if isinstance(raw.get("subject"), dict)
                                      else []),
            "allowed_sources": ["dot-native", "user-provided-facts"],
            "expected_deliverables": [],
            "cadence": {"mode": "manual"},
            "triggers": [],
            "notification_rules": {"surface": "activity"},
            "decision_gates": [],
            "state": state,
            "mirrored_status": state,
            "observed_status": "UNKNOWN",
            "dot_state": "UNKNOWN",
            "last_sync_at": None,
            "last_activity_at": None,
            "next_review_at": raw.get("next_review_at"),
            "unresolved_items": list(raw.get("open_questions_for_user") or []),
            "evidence_refs": [],
            "close_reason": raw.get("close_reason") or "",
            "paused_from": "",
            "observations": [],
            "legacy": raw,
            "revision": 1,
            "created_at": legacy.get("updated_at") or now_iso(),
            "updated_at": now_iso(),
            "history": [{
                "at": now_iso(),
                "op": "import_v1",
                "by": "copilot",
                "note": "从 copilot-dot-registry/v1 只读迁移；原文件未修改",
                "before": raw.get("state") or "",
                "after": state,
            }],
        }
        registry["responsibilities"].append(responsibility)
        registry["history"].append({
            "at": now_iso(), "op": "import_v1", "by": "copilot",
            "responsibility_id": candidate,
            "note": "from v1", "before": raw.get("state") or "",
            "after": state,
        })
    write_json_atomic(target, registry)
    return {"imported": True, "responsibilities": len(
        registry["responsibilities"]), "path": target}


def load(root: str | None = None, *, create: bool = False) -> dict:
    root = root or dot_root()
    path = registry_path(root)
    data = load_json(path, None)
    if not data:
        if not create:
            return _empty_registry()
        import_legacy(root)
        data = load_json(path, None)
        if not data:
            data = _empty_registry()
            write_json_atomic(path, data)
    if data.get("schema") != SCHEMA:
        raise DotError(f"注册表 schema 不匹配：{data.get('schema')}")
    return data


def save(root: str | None, registry: dict) -> str:
    root = root or dot_root()
    registry["schema"] = SCHEMA
    registry["updated_at"] = now_iso()
    return write_json_atomic(registry_path(root), registry)


def list_responsibilities(root: str | None = None, *, state: str = "",
                          include_terminal: bool = True) -> list[dict]:
    registry = load(root)
    items = list(registry.get("responsibilities", []))
    if state:
        items = [item for item in items if item.get("state") == state]
    if not include_terminal:
        items = [item for item in items
                 if item.get("state") not in TERMINAL_STATES]
    return items


def show(root: str | None, responsibility_id: str) -> dict:
    return _require(load(root), responsibility_id)


def find_by_task(root: str | None = None, task_id: str = "") -> dict | None:
    """按原始 Copilot Task ID 找责任；同一任务只应有一个长期责任。"""
    task_id = str(task_id or "").strip()
    if not task_id:
        return None
    for item in load(root).get("responsibilities", []):
        ref = item.get("task_ref") or {}
        if str(ref.get("source_task_id") or "") == task_id:
            return item
    return None


def create(root: str | None = None, *, dot_id: str = "",
           dot_chat_id: str = "", objective: str, scope=None,
           allowed_sources=None, expected_deliverables=None, cadence=None,
           triggers=None, notification_rules=None, decision_gates=None,
           responsibility_id: str = "", state: str = "PROPOSED",
           next_review_at: str | None = None, evidence_refs=None,
           task_ref=None, by: str = "zcode", note: str = "") -> dict:
    if not str(objective or "").strip():
        raise DotError("responsibility objective 不能为空")
    if state not in RESPONSIBILITY_STATES:
        raise DotError(f"未知责任状态：{state}")
    if state in TERMINAL_STATES and not note:
        raise DotError("直接创建终态责任必须给 --note 说明")
    root = root or dot_root()
    ensure_dir(root)
    registry = load(root, create=True)
    if dot_id:
        identity = registry.setdefault("dot_identity", {})
        if not identity.get("dot_id"):
            identity.update({"dot_id": dot_id, "chat_id": dot_chat_id,
                             "verified_at": now_iso(),
                             "verification": "task-auto-link"})
    scope_list = _normalize_scope(scope)
    task_ref = dict(task_ref or {})
    source_task_id = str(task_ref.get("source_task_id") or "").strip()
    if source_task_id:
        for item in registry.get("responsibilities", []):
            if str((item.get("task_ref") or {}).get("source_task_id") or "") \
                    == source_task_id:
                return {"created": False, "responsibility": item,
                        "reason": "task_already_linked"}
    if responsibility_id:
        if _find(registry, responsibility_id) is not None:
            raise DotConflict(f"责任 id 已存在：{responsibility_id}")
        rid = responsibility_id
    else:
        rid = ""
    if not rid:
        # 以任务为锚点时用确定性 id，重复创建（崩溃重入）不产生第二条责任。
        if source_task_id:
            rid = id_from("DRT", source_task_id, width=8)
            if _find(registry, rid) is not None:
                raise DotConflict(f"责任 id 已存在：{rid}")
        # 幂等：同一 dot + 目标 + 范围且未终结时返回既有责任。
        for item in ([] if rid else registry.get("responsibilities", [])):
            if item.get("state") in TERMINAL_STATES:
                continue
            if (item.get("dot_id") == dot_id
                    and item.get("objective") == objective
                    and _scope_key(item.get("scope")) == _scope_key(scope_list)):
                return {"created": False, "responsibility": item,
                        "reason": "idempotent_match"}
        if not rid:
            seq = int(registry.get("next_seq") or 1)
            while _find(registry, f"DR-{seq:03d}"):
                seq += 1
            rid = f"DR-{seq:03d}"
            registry["next_seq"] = seq + 1
    item = {
        "responsibility_id": rid,
        "dot_id": dot_id,
        "dot_chat_id": dot_chat_id,
        "objective": objective,
        "scope": scope_list,
        "allowed_sources": list(allowed_sources or []),
        "expected_deliverables": list(expected_deliverables or []),
        "cadence": cadence or {"mode": "manual", "interval_s": 3600},
        "triggers": list(triggers or []),
        "notification_rules": notification_rules or {"surface": "activity"},
        "decision_gates": list(decision_gates or []),
        "state": state,
        "mirrored_status": state,
        "observed_status": "UNKNOWN",
        "dot_state": "UNKNOWN",
        "last_sync_at": None,
        "last_activity_at": None,
        "next_review_at": next_review_at,
        "unresolved_items": [],
        "evidence_refs": list(evidence_refs or []),
        "close_reason": "",
        "paused_from": "",
        "observations": [],
        "task_ref": task_ref,
        "revision": 1,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "history": [],
    }
    registry.setdefault("responsibilities", []).append(item)
    _log(registry, item, "create", by=by, note=note, before="", after=state)
    save(root, registry)
    return {"created": True, "responsibility": item}


def update(root: str | None, responsibility_id: str, *,
           objective=_UNSET, scope=_UNSET, allowed_sources=_UNSET,
           expected_deliverables=_UNSET, cadence=_UNSET, triggers=_UNSET,
           notification_rules=_UNSET, decision_gates=_UNSET,
           next_review_at=_UNSET, unresolved_items=_UNSET,
           evidence_refs=_UNSET, task_ref=_UNSET,
           by: str = "zcode", note: str = "") -> dict:
    root = root or dot_root()
    registry = load(root)
    item = _require(registry, responsibility_id)
    if item.get("state") in TERMINAL_STATES:
        raise DotConflict("终态责任不允许修改；请新建责任")
    changes: dict = {}
    mapping = {
        "objective": objective, "scope": scope,
        "allowed_sources": allowed_sources,
        "expected_deliverables": expected_deliverables,
        "cadence": cadence, "triggers": triggers,
        "notification_rules": notification_rules,
        "decision_gates": decision_gates,
        "next_review_at": next_review_at,
        "unresolved_items": unresolved_items,
        "evidence_refs": evidence_refs,
        "task_ref": task_ref,
    }
    for key, value in mapping.items():
        if value is _UNSET:
            continue
        if key in ("scope", "allowed_sources", "expected_deliverables",
                   "triggers", "decision_gates", "unresolved_items",
                   "evidence_refs"):
            value = _normalize_scope(value) if key == "scope" else list(
                value or [])
        if canonical_json(item.get(key)) == canonical_json(value):
            continue
        changes[key] = value
    if not changes:
        return {"updated": False, "responsibility": item,
                "reason": "no_change"}
    before_values = {key: item.get(key) for key in changes}
    for key, value in changes.items():
        item[key] = value
    _log(registry, item, "update", by=by, note=note,
         before=canonical_json(before_values),
         after=canonical_json(changes))
    _touch(registry, item)
    save(root, registry)
    return {"updated": True, "responsibility": item, "changes": changes}


_OP_TARGETS = {
    "assign": "ASSIGNED",
    "activate": "ACTIVE",
    "wait": "WAITING",
    "update_ready": "UPDATE_READY",
    "mark_unknown": "UNKNOWN",
}


def _assert_transition(item: dict, target: str) -> None:
    current = item.get("state")
    if current in TERMINAL_STATES:
        raise DotConflict(f"终态责任 {current} 不可迁移到 {target}")
    allowed = {
        "PROPOSED": {"ASSIGNED", "ACTIVE", "UNKNOWN", "PAUSED",
                     "COMPLETED", "CANCELLED"},
        "ASSIGNED": {"ACTIVE", "UNKNOWN", "PAUSED", "COMPLETED",
                     "CANCELLED"},
        "ACTIVE": {"WAITING", "UPDATE_READY", "UNKNOWN", "PAUSED",
                   "COMPLETED", "CANCELLED"},
        "WAITING": {"ACTIVE", "UPDATE_READY", "UNKNOWN", "PAUSED",
                    "COMPLETED", "CANCELLED"},
        "UPDATE_READY": {"ACTIVE", "WAITING", "UNKNOWN", "PAUSED",
                         "COMPLETED", "CANCELLED"},
        "PAUSED": {"ACTIVE", "ASSIGNED", "WAITING", "UPDATE_READY",
                   "UNKNOWN", "COMPLETED", "CANCELLED"},
        "UNKNOWN": {"ASSIGNED", "ACTIVE", "WAITING", "UPDATE_READY",
                    "PAUSED", "COMPLETED", "CANCELLED"},
    }
    if target != current and target not in allowed.get(current, set()):
        raise DotConflict(f"不允许的责任迁移：{current} → {target}")


def transition(root: str | None, responsibility_id: str, op: str, *,
               by: str = "zcode", note: str = "",
               close_reason: str = "",
               next_review_at: str | None = None) -> dict:
    root = root or dot_root()
    registry = load(root)
    item = _require(registry, responsibility_id)
    current = item.get("state")
    if op in _OP_TARGETS:
        target = _OP_TARGETS[op]
    elif op == "pause":
        if current == "PAUSED":
            return {"changed": False, "responsibility": item,
                    "reason": "already_paused"}
        target = "PAUSED"
    elif op == "resume":
        if current != "PAUSED":
            raise DotConflict(f"只有 PAUSED 可恢复，当前 {current}")
        target = item.get("paused_from") or "ACTIVE"
    elif op in ("complete", "cancel"):
        target = "COMPLETED" if op == "complete" else "CANCELLED"
        if not close_reason:
            raise DotError(f"{op} 必须给 close_reason")
    else:
        raise DotError(f"未知责任操作：{op}")
    if target == current:
        if op == "pause":
            return {"changed": False, "responsibility": item,
                    "reason": "already_paused"}
        return {"changed": False, "responsibility": item,
                "reason": "already_in_state"}
    _assert_transition(item, target)
    if op == "pause":
        item["paused_from"] = current
    if op in ("complete", "cancel"):
        item["close_reason"] = close_reason
        item["next_review_at"] = None
    elif next_review_at is not None:
        item["next_review_at"] = next_review_at
    item["state"] = target
    item["mirrored_status"] = target
    _log(registry, item, op, by=by, note=note, before=current, after=target)
    _touch(registry, item)
    save(root, registry)
    return {"changed": True, "responsibility": item}


def set_observation(root: str | None, responsibility_id: str, *,
                    observed_status: str, observation_id: str,
                    observed_at: str | None = None,
                    dot_state: str | None = None,
                    dot_state_reference: str = "") -> dict:
    """写入观察层；不改变生命周期状态，不自动关闭。"""
    if observed_status not in RESPONSIBILITY_STATES:
        raise DotError(f"未知观察状态：{observed_status}")
    root = root or dot_root()
    registry = load(root)
    item = _require(registry, responsibility_id)
    if not observation_id:
        raise DotError("观察必须带 observation_id")
    history = item.setdefault("observations", [])
    for entry in history:
        if entry.get("observation_id") == observation_id:
            return {"updated": False, "responsibility": item,
                    "reason": "duplicate_observation"}
    at = observed_at or now_iso()
    history.append({
        "observation_id": observation_id,
        "status": observed_status,
        "observed_at": at,
    })
    item["observed_status"] = observed_status
    item["last_observed_at"] = at
    item["last_activity_at"] = at
    item["last_sync_at"] = now_iso()
    item["updated_at"] = now_iso()
    if dot_state:
        if dot_state not in RESPONSIBILITY_STATES:
            raise DotError(f"未知 dot_state：{dot_state}")
        if not dot_state_reference:
            raise DotError("改 dot_state 必须带 dot_state_reference")
        item["dot_state"] = dot_state
        item["dot_state_reference"] = dot_state_reference
    # 观察层记录不写生命周期 history，但仍要审计。
    registry.setdefault("history", []).append({
        "at": now_iso(), "op": "observe", "by": "observer",
        "responsibility_id": responsibility_id,
        "note": f"{observed_status} @ {observation_id}",
        "before": "", "after": observed_status,
    })
    registry["updated_at"] = now_iso()
    save(root, registry)
    return {"updated": True, "responsibility": item}


def reconcile(root: str | None = None) -> dict:
    """只读比较三层状态；输出漂移，不改生命周期。"""
    registry = load(root)
    drifts = []
    due = []
    now = datetime.now().astimezone()
    for item in registry.get("responsibilities", []):
        observed = item.get("observed_status") or "UNKNOWN"
        mirrored = item.get("mirrored_status") or item.get("state")
        if observed != "UNKNOWN" and observed != mirrored:
            drifts.append({
                "responsibility_id": item.get("responsibility_id"),
                "state": item.get("state"),
                "observed_status": observed,
                "mirrored_status": mirrored,
                "observed_at": item.get("last_observed_at"),
                "note": "以观察到的事实提示复核；不自动改状态",
            })
        if item.get("state") in TERMINAL_STATES:
            continue
        if item.get("next_review_at") and is_due(item.get("next_review_at"),
                                                 now):
            due.append({
                "responsibility_id": item.get("responsibility_id"),
                "state": item.get("state"),
                "next_review_at": item.get("next_review_at"),
            })
    return {
        "schema": "copilot-dot-reconcile/v1",
        "checked_at": now_iso(),
        "drifts": drifts,
        "due": due,
        "count": len(registry.get("responsibilities", [])),
        "note": "drift 只提示复核；不关闭责任、不派生任务、不参与 G1–G3",
    }


def due_responsibilities(root: str | None = None, *, now: datetime | None = None,
                         explicit_refresh: bool = False) -> list[dict]:
    """定期 Activity 只针对到期 ACTIVE；WAITING/UPDATE_READY 仅显式刷新。"""
    registry = load(root)
    now = now or datetime.now().astimezone()
    result = []
    for item in registry.get("responsibilities", []):
        state = item.get("state")
        if explicit_refresh:
            if state not in ("ACTIVE", "WAITING", "UPDATE_READY"):
                continue
        elif state != "ACTIVE":
            continue
        review_at = item.get("next_review_at")
        if review_at and not is_due(review_at, now):
            continue
        result.append(item)
    return result


def set_next_review(root: str | None, responsibility_id: str, value: str | None,
                    *, by: str = "zcode", note: str = "") -> dict:
    return update(root, responsibility_id, next_review_at=value, by=by,
                  note=note)


# 责任状态映射：任务阶段 → 长期责任状态。CLOSED 由调用方按“交付是否完成”决定
# 是 COMPLETED 还是 WAITING（缺授权），不在映射里猜测。
TASK_PHASE_STATES = {
    "RUNNING": "ACTIVE",
    "PARTIAL": "ACTIVE",
    "PASS": "UPDATE_READY",
    "BLOCKED": "WAITING",
}

_TRANSITION_OPS = {
    "ASSIGNED": "assign",
    "ACTIVE": "activate",
    "WAITING": "wait",
    "UPDATE_READY": "update_ready",
    "UNKNOWN": "mark_unknown",
}


def upsert_task(root: str | None = None, *, task_id: str, objective: str,
                state: str, task_ref=None, scope=None,
                expected_deliverables=None, evidence_refs=None,
                unresolved_items=None, close_reason: str = "",
                dot_id: str = "", dot_chat_id: str = "",
                by: str = "copilot", note: str = "") -> dict:
    """按原始 Task ID 自动创建/更新长期责任（幂等，跨会话可恢复）。

    * 同一 `source_task_id` 只对应一条责任；重复调用只更新现有记录。
    * 终态责任（COMPLETED/CANCELLED）不改写：新增工作必须走 continuation task，
      不得重写历史 CLOSED/PASS。
    * 生命周期状态走既有状态机；映射不允许的迁移不强行改写，返回真实原因。
    """
    task_id = str(task_id or "").strip()
    if not task_id:
        raise DotError("责任必须绑定 source_task_id")
    state = str(state or "ACTIVE").upper()
    if state not in RESPONSIBILITY_STATES:
        raise DotError(f"未知责任状态：{state}")
    task_ref = dict(task_ref or {})
    task_ref["source_task_id"] = task_id
    task_ref.setdefault("updated_at", now_iso())
    existing = find_by_task(root, task_id)
    if existing is None:
        created = create(
            root, objective=objective or task_ref.get("goal") or task_id,
            scope=scope, state=state, task_ref=task_ref,
            expected_deliverables=expected_deliverables,
            evidence_refs=evidence_refs, dot_id=dot_id,
            dot_chat_id=dot_chat_id, by=by, note=note or "task auto-link")
        return {"created": bool(created.get("created")),
                "updated": False,
                "responsibility": created.get("responsibility"),
                "reason": created.get("reason") or "created",
                "state": state}
    if existing.get("state") in TERMINAL_STATES:
        return {"created": False, "updated": False, "terminal": True,
                "responsibility": existing,
                "reason": "terminal_responsibility_not_rewritten"}
    updated = update(
        root, existing["responsibility_id"], objective=objective,
        scope=scope, expected_deliverables=expected_deliverables,
        evidence_refs=evidence_refs, unresolved_items=unresolved_items,
        task_ref=task_ref, by=by, note=note)
    current = str(existing.get("state") or "UNKNOWN")
    transitioned = False
    reason = ""
    if current != state:
        try:
            if state == "COMPLETED":
                transition(root, existing["responsibility_id"], "complete",
                           by=by, note=note,
                           close_reason=close_reason or "task closed")
            elif state == "CANCELLED":
                transition(root, existing["responsibility_id"], "cancel",
                           by=by, note=note,
                           close_reason=close_reason or "task cancelled")
            elif state in _TRANSITION_OPS:
                transition(root, existing["responsibility_id"],
                           _TRANSITION_OPS[state], by=by, note=note)
            else:
                raise DotConflict(f"没有到 {state} 的生命周期操作")
            transitioned = True
        except DotConflict as exc:
            reason = str(exc)
    return {"created": False,
            "updated": bool(updated.get("updated")) or transitioned,
            "terminal": False,
            "transitioned": transitioned,
            "transition_error": reason,
            "responsibility": show(root, existing["responsibility_id"]),
            "reason": "updated" if (updated.get("updated") or transitioned)
                      else (reason or "no_change")}


def status(root: str | None = None) -> dict:
    registry = load(root)
    counts: dict[str, int] = {}
    for item in registry.get("responsibilities", []):
        state = item.get("state") or "UNKNOWN"
        counts[state] = counts.get(state, 0) + 1
    return {
        "schema": "copilot-dot-registry-status/v1",
        "path": registry_path(root),
        "dot_identity": registry.get("dot_identity"),
        "counts": counts,
        "next_seq": registry.get("next_seq"),
        "updated_at": registry.get("updated_at"),
    }
