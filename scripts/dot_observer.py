#!/usr/bin/env python3
"""Dot Activity 观察器：追加式观察、候选匹配、变化分类、通知与断点。

Activity 项没有稳定 DOM id，摘要也会原地变化。因此：

* 日期 + 标题只作匹配提示，摘要不作唯一身份；
* 不据模糊匹配自动关联、关闭或推进责任；
* 观察只追加，A→B→A 记为 `reverted` 新版本，不被全局哈希吞掉；
* 同步结果文件必须带身份与 request_id，失败不推进断点。

本模块只读写信封与 JSONL，不访问浏览器、不调用模型。
"""

from __future__ import annotations

import os
import re

import dot_registry as REG
from dot_store import (
    DotError,
    append_jsonl,
    dot_root,
    ensure_dir,
    id_from,
    load_json,
    new_request_id,
    now_iso,
    read_jsonl,
    scan_inbound,
    sha256_text,
    write_json_atomic,
)

OBSERVATION_SCHEMA = "copilot-dot-observation/v1"
ACTIVITY_REQUEST_SCHEMA = "copilot-dot-activity-request/v1"
ACTIVITY_RESULT_SCHEMA = "copilot-dot-activity-result/v1"
CHECKPOINT_SCHEMA = "copilot-dot-sync-checkpoint/v1"
NOTIFICATION_LEVELS = ("INFO", "PROGRESS", "ACTION_REQUIRED",
                       "DECISION_REQUIRED", "CRITICAL")
_CHANGE_TYPES = ("new", "title_changed", "summary_changed", "status_changed",
                 "reverted", "unchanged", "unknown")
_CN_RUN = re.compile(r"[\u4e00-\u9fff]+")
_WORD = re.compile(r"[A-Za-z0-9_]{2,}")


def observations_path(root: str | None = None) -> str:
    return os.path.join(root or dot_root(), "observations.jsonl")


def notifications_path(root: str | None = None) -> str:
    return os.path.join(root or dot_root(), "notifications.jsonl")


def notifications_index_path(root: str | None = None) -> str:
    return os.path.join(root or dot_root(), "notifications-index.json")


def checkpoint_path(root: str | None = None) -> str:
    return os.path.join(root or dot_root(), "activity", "checkpoint.json")


def requests_dir(root: str | None = None) -> str:
    return os.path.join(root or dot_root(), "activity", "requests")


def results_dir(root: str | None = None) -> str:
    return os.path.join(root or dot_root(), "activity", "results")


def _checkpoint(root: str | None) -> dict:
    return load_json(checkpoint_path(root), {
        "schema": CHECKPOINT_SCHEMA,
        "cursor": None,
        "last_result_id": None,
        "processed_results": [],
        "updated_at": None,
    })


def _save_checkpoint(root: str | None, data: dict) -> str:
    data["schema"] = CHECKPOINT_SCHEMA
    data["updated_at"] = now_iso()
    processed = list(data.get("processed_results") or [])
    data["processed_results"] = processed[-500:]
    return write_json_atomic(checkpoint_path(root), data)


def _tokens(text: str) -> set[str]:
    source = str(text or "")
    tokens = {word.lower() for word in _WORD.findall(source)}
    for run in _CN_RUN.findall(source):
        if len(run) == 1:
            tokens.add(run)
        for index in range(len(run) - 1):
            tokens.add(run[index:index + 2])
    return tokens


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).strip()


def _observed_state(text: str) -> str:
    value = str(text or "")
    if re.search(r"取消|已取消|cancel", value, re.I):
        return "CANCELLED"
    if re.search(r"完成|已完成|done|completed|结束", value, re.I):
        return "COMPLETED"
    if re.search(r"暂停|paused|挂起", value, re.I):
        return "PAUSED"
    if re.search(r"等待|waiting|待", value, re.I):
        return "WAITING"
    if re.search(r"更新|待反馈|update", value, re.I):
        return "UPDATE_READY"
    if re.search(r"进行|跟进|跟踪|active|running|研究中", value, re.I):
        return "ACTIVE"
    if re.search(r"提议|proposed|计划", value, re.I):
        return "PROPOSED"
    return "UNKNOWN"


def _all_observations(root: str | None, dot_id: str) -> list[dict]:
    return [row for row in read_jsonl(observations_path(root))
            if (row.get("dot_identity") or {}).get("dot_id") in ("", dot_id)]


def _last_titles(root: str | None, dot_id: str) -> dict[str, str]:
    titles: dict[str, str] = {}
    for row in _all_observations(root, dot_id):
        title = _norm(row.get("activity_title"))
        for match in row.get("candidate_matches") or []:
            if match.get("match") == "exact" and match.get("responsibility_id"):
                titles[match["responsibility_id"]] = title
    return titles


def _match_candidates(root: str | None, dot_id: str, title: str,
                      summary: str, status: str) -> list[dict]:
    registry = REG.load(root)
    text = f"{title}\n{summary}\n{status}"
    text_tokens = _tokens(text)
    title_norm = _norm(title)
    last_titles = _last_titles(root, dot_id)
    matches: list[dict] = []
    for item in registry.get("responsibilities", []):
        if item.get("state") in REG.TERMINAL_STATES:
            continue
        if item.get("dot_id") and dot_id and item["dot_id"] != dot_id:
            continue
        rid = item.get("responsibility_id")
        objective = str(item.get("objective") or "")
        objective_norm = _norm(objective)
        exact = bool(title_norm) and (
            last_titles.get(rid) == title_norm
            or objective_norm == title_norm
            or (objective_norm and objective_norm in _norm(text)))
        objective_tokens = _tokens(objective + "\n" + "\n".join(
            str(part) for part in (item.get("scope") or [])))
        overlap = text_tokens & objective_tokens
        score = len(overlap) / max(1, len(objective_tokens))
        if exact or score >= 0.34:
            matches.append({
                "responsibility_id": rid,
                "match": "exact" if exact else "candidate",
                "score": round(score, 3),
                "reason": ("标题/目标精确匹配" if exact
                           else f"关键词重叠 {len(overlap)}/{len(objective_tokens)}"),
            })
    matches.sort(key=lambda item: (item["match"] != "exact",
                                   -item["score"], item["responsibility_id"]))
    return matches[:5]


def _level_for(change_type: str, title: str, summary: str, status: str,
               inbound_flags: list[str]) -> str:
    text = f"{title}\n{summary}\n{status}"
    if inbound_flags:
        return "CRITICAL"
    if re.search(r"失败|错误|阻塞|无法|严重|failure|error|blocked|critical",
                 text, re.I):
        return "CRITICAL"
    if re.search(r"需要|请确认|请决定|待决策|授权|decision|confirm|approval",
                 text, re.I):
        return "DECISION_REQUIRED"
    if change_type == "title_changed":
        return "ACTION_REQUIRED"
    if re.search(r"完成|已完成|done|completed|结束", status, re.I):
        return "ACTION_REQUIRED"
    if change_type in ("summary_changed", "status_changed", "reverted",
                       "new"):
        return "PROGRESS"
    return "INFO"


def _notify(root: str | None, *, level: str, event_type: str,
            observation: dict, summary: str = "") -> dict | None:
    index = load_json(notifications_index_path(root), {
        "schema": "copilot-dot-notification-index/v1",
        "fingerprints": {},
    })
    fingerprints = index.setdefault("fingerprints", {})
    rid = ""
    matches = observation.get("candidate_matches") or []
    if matches:
        rid = matches[0].get("responsibility_id") or ""
    key = sha256_text("|".join((
        level, rid, event_type, observation.get("content_hash") or "",
    )))
    if key in fingerprints:
        return None
    entry = {
        "schema": "copilot-dot-notification/v1",
        "notification_id": id_from("NTF", observation.get("observation_id"),
                                  key, width=12),
        "at": now_iso(),
        "level": level,
        "event_type": event_type,
        "responsibility_id": rid,
        "observation_id": observation.get("observation_id"),
        "summary": str(summary or "")[:500],
        "source_reference": observation.get("source_reference") or "",
        "content_hash": observation.get("content_hash") or "",
        "dedupe_key": key,
    }
    fingerprints[key] = entry["notification_id"]
    if len(fingerprints) > 1000:
        # 有界环：按插入顺序保留最近 1000 条。
        for old in list(fingerprints)[:-1000]:
            fingerprints.pop(old, None)
    append_jsonl(notifications_path(root), entry)
    write_json_atomic(notifications_index_path(root), index)
    return entry


def _record_item(root: str | None, *, dot_id: str, chat_id: str,
                 observed_at: str, item: dict, source_reference: str,
                 result_id: str, request_id: str,
                 screenshot: str = "") -> dict:
    title = str(item.get("title") or "").strip()
    summary = str(item.get("summary") or "").strip()
    status = str(item.get("status") or "").strip()
    if not title:
        raise DotError("Activity 项缺少 title")
    source = str(item.get("source_reference") or source_reference or
                 "activity-panel").strip()
    observed_at = str(observed_at or now_iso())
    day = observed_at[:10]
    content = "\n".join((_norm(title), _norm(summary), _norm(status)))
    content_hash = sha256_text(content)
    match_key = sha256_text(f"{day}|{_norm(title)}")[:16]
    observations = _all_observations(root, dot_id)
    previous = None
    for row in reversed(observations):
        if row.get("match_key") == match_key:
            previous = row
            break
    change_type = "new"
    candidates = _match_candidates(root, dot_id, title, summary, status)
    if previous is None:
        # 标题变了就没有同 match_key 的历史行；只有唯一精确候选责任、且它
        # 上一条观察标题确实不同，才判 title_changed 并继承该链 match_key。
        exact = [match for match in candidates if match.get("match") == "exact"]
        if len(exact) == 1:
            rid = exact[0]["responsibility_id"]
            chain = [row for row in observations
                     if any(match.get("responsibility_id") == rid
                            and match.get("match") == "exact"
                            for match in (row.get("candidate_matches") or []))]
            if chain and _norm(chain[-1].get("activity_title")) != _norm(title):
                previous = chain[-1]
                change_type = "title_changed"
                match_key = previous.get("match_key") or match_key
    if previous:
        if previous.get("content_hash") == content_hash:
            return {
                "skipped": True,
                "reason": "duplicate",
                "previous_observation": previous.get("observation_id"),
            }
        if change_type != "title_changed":
            previous_title = _norm(previous.get("activity_title"))
            previous_status = _norm(previous.get("activity_status"))
            if previous_title != _norm(title):
                change_type = "title_changed"
            elif previous_status != _norm(status):
                change_type = "status_changed"
            else:
                earlier_hashes = {
                    row.get("content_hash") for row in observations
                    if row.get("match_key") == match_key
                    and row.get("observation_id")
                    != previous.get("observation_id")
                }
                change_type = ("reverted" if content_hash in earlier_hashes
                               else "summary_changed")
    inbound_flags = scan_inbound(f"{title}\n{summary}\n{status}")
    observation_id = id_from(
        "OBS", dot_id, observed_at, content_hash, match_key, width=16)
    observation = {
        "observation_id": observation_id,
        "dot_identity": {"dot_id": dot_id, "chat_id": chat_id},
        "observed_at": observed_at,
        "activity_title": title,
        "activity_summary": summary,
        "activity_status": status,
        "source_reference": source,
        "content_hash": content_hash,
        "candidate_matches": candidates,
        "confidence": ("observed" if source not in ("", "activity-panel")
                       else ("candidate" if candidates else "unknown")),
        "previous_observation": (previous or {}).get("observation_id"),
        "change_type": change_type,
        # 以下为审计附加字段，不是 12 字段身份的一部分。
        "match_key": match_key,
        "request_id": request_id,
        "result_id": result_id,
        "screenshot": screenshot,
        "inbound_flags": inbound_flags,
        "untrusted": True,
    }
    append_jsonl(observations_path(root), observation)
    # 只有唯一精确候选才写责任观察层；模糊匹配不改责任。
    exact = [match for match in candidates if match.get("match") == "exact"]
    if len(exact) == 1:
        state = _observed_state(status)
        if state != "UNKNOWN":
            REG.set_observation(
                root, exact[0]["responsibility_id"],
                observed_status=state, observation_id=observation_id,
                observed_at=observed_at,
            )
    level = _level_for(change_type, title, summary, status, inbound_flags)
    notification = _notify(
        root, level=level, event_type=change_type, observation=observation,
        summary=f"{title}｜{status}｜{summary}"[:500])
    return {
        "observation": observation,
        "notification": notification,
        "skipped": False,
    }


def make_activity_request(root: str | None = None, *, dot_id: str,
                          chat_id: str, display_name: str = "",
                          profile: str = "google-chrome",
                          tab_id: int | str = "",
                          responsibility_ids=None, reason: str = "due",
                          priority: str = "activity",
                          explicit_refresh: bool = False) -> dict:
    """生成 Activity 读取请求；没有 ACTIVE/到期责任时不创建。"""
    root = root or dot_root()
    if not dot_id or not chat_id:
        raise DotError("Activity 请求必须显式指定 dot_id 与 chat_id")
    if not str(tab_id).strip():
        raise DotError("Activity 请求必须显式指定受控 tab_id")
    targets: list[dict] = []
    if responsibility_ids:
        for rid in responsibility_ids:
            item = REG.show(root, rid)
            if item.get("state") in REG.TERMINAL_STATES:
                continue
            targets.append(item)
    else:
        targets = REG.due_responsibilities(root, explicit_refresh=explicit_refresh)
    if not targets:
        return {
            "created": False,
            "reason": ("no_active_review_due" if not explicit_refresh
                       else "no_refreshable_responsibility"),
            "note": "没有到期的 ACTIVE 责任；不轮询、不新建无意义请求",
        }
    request_id = new_request_id().replace("DRQ-", "AR-")
    request = {
        "schema": ACTIVITY_REQUEST_SCHEMA,
        "request_id": request_id,
        "kind": "ACTIVITY",
        "dot_identity": {"dot_id": dot_id, "chat_id": chat_id,
                         "display_name": display_name},
        "browser": {"profile": profile, "tab_id": tab_id},
        "responsibility_ids": [item.get("responsibility_id")
                               for item in targets],
        "reason": reason,
        "priority": priority,
        "read_only": True,
        "created_at": now_iso(),
        "state": "PREPARED",
        "required_fields": [
            "observation_id", "dot_identity", "observed_at",
            "activity_title", "activity_summary", "activity_status",
            "source_reference", "content_hash", "candidate_matches",
            "confidence", "previous_observation", "change_type",
        ],
        "instructions": [
            "显式使用给定 profile 与 tabId，发送前后核对 dot_id/chat_id",
            "只读 Activity，不发送消息、不操作 Dot 的定时任务",
            "每个活动至少记录标题/摘要/状态/来源；没有稳定引用时写 activity-panel",
            "不要根据标题或摘要猜测同一责任；候选匹配由 Copilot 计算",
            "结果文件必须带 request_id、observed_dot_id/chat_id、tab_id",
        ],
    }
    target = os.path.join(requests_dir(root), f"{request_id}.json")
    ensure_dir(requests_dir(root))
    if os.path.exists(target):
        raise DotError(f"Activity 请求已存在：{request_id}")
    write_json_atomic(target, request)
    # 延迟导入避免循环依赖。
    import dot_store as STORE
    STORE.queue_add(root, kind="activity", ref=request_id, priority=priority,
                    profile=profile, tab_id=tab_id,
                    note="Activity 只读同步")
    return {"created": True, "request": request, "path": target}


def load_activity_request(root: str | None, request_id: str) -> dict:
    path = os.path.join(requests_dir(root), f"{request_id}.json")
    request = load_json(path, None, required=True)
    return request


def ingest_result(root: str | None, result_path: str) -> dict:
    """校验并吸收一个 Activity 结果文件；失败不推进断点。"""
    root = root or dot_root()
    result = load_json(result_path, None, required=True)
    if result.get("schema") != ACTIVITY_RESULT_SCHEMA:
        raise DotError(f"Activity 结果 schema 不匹配：{result.get('schema')}")
    request_id = str(result.get("request_id") or "")
    result_id = str(result.get("result_id") or "")
    if not request_id or not result_id:
        raise DotError("Activity 结果必须带 request_id 与 result_id")
    request = load_activity_request(root, request_id)
    expected = request.get("dot_identity") or {}
    observed = {
        "dot_id": str(result.get("observed_dot_id") or ""),
        "chat_id": str(result.get("observed_chat_id") or ""),
    }
    if (observed["dot_id"] != expected.get("dot_id")
            or observed["chat_id"] != expected.get("chat_id")):
        raise DotError("Activity 结果身份与请求不匹配，拒绝 ingest")
    tab_id = str(result.get("tab_id") or "")
    if tab_id != str((request.get("browser") or {}).get("tab_id")):
        raise DotError("Activity 结果 tab_id 与请求不匹配，拒绝 ingest")
    checkpoint = _checkpoint(root)
    if result_id in (checkpoint.get("processed_results") or []):
        return {"accepted": False, "reason": "duplicate_result",
                "result_id": result_id}
    items = result.get("items")
    if not isinstance(items, list):
        raise DotError("Activity 结果 items 必须是数组")
    observed_at = str(result.get("observed_at") or now_iso())
    source_reference = str(result.get("source_reference") or
                           "activity-panel")
    screenshot = str(result.get("screenshot") or "")
    recorded = []
    skipped = 0
    notifications = []
    for item in items:
        if not isinstance(item, dict):
            raise DotError("Activity item 必须是对象")
        outcome = _record_item(
            root,
            dot_id=observed["dot_id"], chat_id=observed["chat_id"],
            observed_at=observed_at, item=item,
            source_reference=source_reference, result_id=result_id,
            request_id=request_id, screenshot=screenshot)
        if outcome.get("skipped"):
            skipped += 1
            continue
        recorded.append(outcome["observation"]["observation_id"])
        if outcome.get("notification"):
            notifications.append(outcome["notification"]["notification_id"])
    checkpoint["processed_results"] = list(
        checkpoint.get("processed_results") or []) + [result_id]
    checkpoint["last_result_id"] = result_id
    checkpoint["cursor"] = recorded[-1] if recorded else checkpoint.get("cursor")
    checkpoint["last_ingested_at"] = now_iso()
    checkpoint["last_observed_at"] = observed_at
    _save_checkpoint(root, checkpoint)
    try:
        request["state"] = "RECORDED"
        request["recorded_at"] = now_iso()
        write_json_atomic(
            os.path.join(requests_dir(root), f"{request_id}.json"), request)
    except OSError:
        pass
    return {
        "accepted": True,
        "request_id": request_id,
        "result_id": result_id,
        "recorded": len(recorded),
        "duplicates_skipped": skipped,
        "notifications": notifications,
        "cursor": checkpoint.get("cursor"),
    }


def list_observations(root: str | None = None, *, dot_id: str = "",
                      limit: int = 100) -> list[dict]:
    rows = read_jsonl(observations_path(root))
    if dot_id:
        rows = [row for row in rows
                if (row.get("dot_identity") or {}).get("dot_id") == dot_id]
    return rows[-max(1, int(limit)):]


def list_notifications(root: str | None = None, *, level: str = "",
                       limit: int = 100) -> list[dict]:
    rows = read_jsonl(notifications_path(root))
    if level:
        rows = [row for row in rows if row.get("level") == level]
    return rows[-max(1, int(limit)):]


def due(root: str | None = None) -> dict:
    root = root or dot_root()
    registry = REG.load(root)
    due_items = REG.due_responsibilities(root)
    checkpoint = _checkpoint(root)
    return {
        "schema": "copilot-dot-activity-due/v1",
        "checked_at": now_iso(),
        "due": [
            {
                "responsibility_id": item.get("responsibility_id"),
                "state": item.get("state"),
                "next_review_at": item.get("next_review_at"),
            }
            for item in due_items
        ],
        "due_count": len(due_items),
        "polling_required": bool(due_items),
        "checkpoint": checkpoint,
        "note": ("只在存在到期 ACTIVE 责任时生成 job；没有时不轮询"
                 if due_items else "无到期 ACTIVE 责任，不轮询"),
        "total_responsibilities": len(registry.get("responsibilities", [])),
    }


def checkpoint(root: str | None = None) -> dict:
    return _checkpoint(root)
