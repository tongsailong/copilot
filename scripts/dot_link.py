#!/usr/bin/env python3
"""Dot 会话重绑（v10.1）：把「会话身份」与「标签定位」分开。

浏览器桥断开、标签页被关掉或换到别的标签后，Dot 会话本身没变，变的是承载它的
标签 id。v10.0 之前 config.json 的 tab_id 是静态手工值：旧标签关闭后必须人工改绑，
在途请求的合法回执也会因为 tab_id 不一致被 `wrong_tab` 拒收。

本模块提供两个入口，共用一条确定性恢复链：

* `reconnect`：会话级。主 Agent 用浏览器只读拿到标签列表，这里按 URL 路径
  `chatgpt.com/dots/<dot_id>~<chat_id>` 唯一匹配后改写真 `config.tab_id`；
  0 个匹配或 >1 个匹配只报告，不猜测、不改写。
* `rebind_request`：请求级。把在途请求的标签定位器换成同一会话的新标签；
  不改状态、不改发送许可、不重发、不改 dot/chat 身份，只追加审计记录。

安全边界：

* 身份只从 URL 解析，且必须与 config/请求信封里的 dot_id、chat_id 完全相等；
  标签 id 只当定位器，永远不从观测结果里“学到”新身份。
* 重绑只写本地治理元数据（`.copilot-tasks/.dot/`），不碰浏览器、不联网、不调用模型。
* 请求重绑后，`dot_bridge._identity_ok` 仍要求回执的 dot/chat 与信封一致，并允许
  使用“已经过 URL 身份核验”的历史标签读取回执：会话身份与请求绑定两层都保留。
"""
from __future__ import annotations

import os
import re

import dot_bridge as BRIDGE
import dot_progress as PROGRESS
import dot_store as STORE

DOT_HOSTS = ("chatgpt.com", "chat.openai.com")
_DOT_PATH = re.compile(r"^/dots/([0-9a-f]{16,128})~([0-9a-f]{16,128})/?$")

# 允许换标签重绑的在途状态：消息已经发出（或可能已发出），回执还没最终落账。
REBIND_STATES = ("PREPARED", "SENT", "WAITING", "SEND_UNKNOWN")
LINK_SCHEMA = "copilot-dot-link/v1"


def parse_dot_url(url: str) -> dict:
    """从 Dot 会话 URL 解析身份；无法确定时返回空 dict（不猜）。"""
    raw = str(url or "").strip()
    if not raw:
        return {}
    match = re.match(r"^https?://([^/]+)(/[^?#]*)?", raw)
    if not match:
        return {}
    host = match.group(1).split("@")[-1].split(":")[0].lower()
    if host not in DOT_HOSTS:
        return {}
    path = match.group(2) or ""
    found = _DOT_PATH.match(path)
    if not found:
        return {}
    return {"dot_id": found.group(1).lower(), "chat_id": found.group(2).lower()}


def normalize_tabs(payload) -> list[dict]:
    """把主 Agent 观测到的标签列表收敛成 [{tab_id, url}]；坏行直接丢弃。"""
    if isinstance(payload, dict):
        rows = payload.get("tabs") if "tabs" in payload else [payload]
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = []
    out: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        tab_id = str(row.get("tab_id") or row.get("id") or "").strip()
        url = str(row.get("url") or "").strip()
        if tab_id and url:
            out.append({"tab_id": tab_id, "url": url,
                        "title": str(row.get("title") or "")})
    return out


def _identity_of(config: dict) -> tuple[str, str]:
    return (str(config.get("dot_id") or "").strip().lower(),
            str(config.get("chat_id") or "").strip().lower())


def _match_tabs(tabs: list[dict], dot_id: str,
                chat_id: str) -> tuple[list[dict], list[dict]]:
    """返回 (匹配本会话的标签, 属于其他 Dot 会话的标签)。"""
    matched: list[dict] = []
    others: list[dict] = []
    for tab in tabs:
        identity = parse_dot_url(tab.get("url") or "")
        if not identity:
            continue
        if identity["dot_id"] == dot_id and identity["chat_id"] == chat_id:
            matched.append(dict(tab, identity=identity))
        else:
            others.append(dict(tab, identity=identity))
    return matched, others


def _append_link_history(config: dict, record: dict, *, limit: int = 20) -> None:
    history = config.get("link_history")
    if not isinstance(history, list):
        history = []
    history.append(record)
    config["link_history"] = history[-limit:]


def reconnect(root: str | None = None, *, tabs, reason: str = "",
              apply: bool = True) -> dict:
    """按观测到的标签列表重绑 config.tab_id；只做确定性动作。"""
    root = root or STORE.dot_root()
    config = PROGRESS.load_config(root)
    dot_id, chat_id = _identity_of(config)
    rows = normalize_tabs(tabs)
    base = {
        "schema": LINK_SCHEMA,
        "target": "session",
        "observed_tabs": len(rows),
        "dot_id": dot_id,
        "chat_id": chat_id,
        "current_tab_id": str(config.get("tab_id") or ""),
        "applied": False,
    }
    if not dot_id or not chat_id:
        return dict(base, status="identity_missing",
                    detail="config.json 缺少 dot_id/chat_id：先 configure 登记身份，"
                           "不能从标签列表推断身份")
    matched, others = _match_tabs(rows, dot_id, chat_id)
    base["other_sessions"] = [
        {"tab_id": item["tab_id"], "dot_id": item["identity"]["dot_id"],
         "chat_id": item["identity"]["chat_id"]} for item in others]
    if not matched:
        return dict(base, status="not_found",
                    detail="没有标签的 URL 会话身份与本 Dot 一致；不猜测、不改写")
    if len({item["tab_id"] for item in matched}) > 1:
        return dict(base, status="ambiguous",
                    candidates=[{"tab_id": item["tab_id"], "url": item["url"]}
                                for item in matched],
                    detail="同一 Dot 会话出现在多个标签里；请显式指定要保持的标签，"
                           "脚本不替调用方挑")
    tab = matched[0]
    new_tab = str(tab["tab_id"])
    base["matched_tab_id"] = new_tab
    if new_tab == str(config.get("tab_id") or ""):
        return dict(base, status="unchanged",
                    detail="config.tab_id 与该会话的当前标签一致")
    if not apply:
        return dict(base, status="would_rebind",
                    detail="dry-run：唯一匹配，可安全改写 config.tab_id")
    previous = str(config.get("tab_id") or "")
    config["tab_id"] = new_tab
    config["rebound_at"] = STORE.now_iso()
    _append_link_history(config, {
        "at": STORE.now_iso(),
        "from_tab_id": previous,
        "to_tab_id": new_tab,
        "url": tab.get("url") or "",
        "identity": {"dot_id": dot_id, "chat_id": chat_id},
        "reason": reason or "auto-reconnect",
        "source": "observed-tabs",
    })
    PROGRESS.save_config(root, config)
    return dict(base, status="rebound", applied=True, previous_tab_id=previous,
                detail="config.tab_id 已按 URL 会话身份重绑（身份未变）")


def plan_tabs(root: str | None = None, *, tabs) -> dict:
    """浏览器动作前的确定性计划（v10.3，C11）：复用 > 重绑 > 新开（仅当不存在）。

    只回答“该用哪个标签、什么条件下才允许新建”，不操作浏览器、不改任何状态。
    新建是最后手段，且只在**同一个 Dot 会话在浏览器里完全不存在**时给出。
    """
    root = root or STORE.dot_root()
    config = PROGRESS.load_config(root)
    dot_id, chat_id = _identity_of(config)
    rows = normalize_tabs(tabs)
    bound_tab = str(config.get("tab_id") or "")
    base = {
        "schema": "copilot-dot-tab-plan/v1",
        "dot_id": dot_id,
        "chat_id": chat_id,
        "profile": str(config.get("profile") or ""),
        "bound_tab_id": bound_tab,
        "observed_tabs": len(rows),
        "dot_tabs": [],
    }
    if not dot_id or not chat_id:
        return dict(base, action="discover", tab_id="",
                    reason="config.json 缺少 Dot 身份：先只读列标签并显式 bind-session",
                    instruction=("mcp__huashu-chrome__tabs action=list → "
                                 "dot_control.py discover --tabs-file <f> → "
                                 "dot_control.py bind-session --tab-id <tab> --confirm；"
                                 "不要为了“先打开”而新建标签"))
    matched, others = _match_tabs(rows, dot_id, chat_id)
    base["dot_tabs"] = [{"tab_id": item["tab_id"], "url": item["url"]}
                        for item in matched]
    base["other_sessions"] = [
        {"tab_id": item["tab_id"],
         "dot_id": item["identity"]["dot_id"],
         "chat_id": item["identity"]["chat_id"]} for item in others]
    if not matched:
        return dict(base, action="create", tab_id="",
                    reason="浏览器中不存在该 Dot 会话标签：允许新建恰好一个",
                    instruction=("按原会话 URL "
                                 f"https://chatgpt.com/dots/{dot_id}~{chat_id} "
                                 "新建恰好一个标签并 bind-session --confirm；"
                                 "之后所有操作都显式带该 tabId"))
    unique = sorted({item["tab_id"] for item in matched})
    if len(unique) > 1:
        return dict(base, action="ambiguous", tab_id="",
                    reason="同一 Dot 会话出现在多个标签里：不替调用方挑，也不新建",
                    instruction=("人工选定一个标签保留，其余按安全规则关闭；"
                                 "选定后 bind-session --confirm"))
    tab = matched[0]
    tab_id = str(tab["tab_id"])
    if tab_id == bound_tab:
        return dict(base, action="reuse", tab_id=tab_id,
                    reason="已绑定标签仍在浏览器中：直接复用",
                    instruction=(f"本次所有浏览器操作都显式带 tabId={tab_id}；"
                                 "不要调用 tabs new，也不要省略 tabId"))
    return dict(base, action="rebind", tab_id=tab_id,
                reason="该会话标签存在但 config.tab_id 指向旧标签",
                instruction=("先 dot_control.py reconnect --tabs-json <列表> "
                             "改绑，再用新 tabId 操作；不新建标签"))


def _request_link_records(request: dict) -> list[dict]:
    rows = request.get("rebind_history")
    return [row for row in rows if isinstance(row, dict)] if isinstance(
        rows, list) else []


def rebind_request(root: str | None = None, *, request_id: str, tab_id: str,
                   observed_url: str, profile: str = "", reason: str = "",
                   by: str = "agent") -> dict:
    """把在途请求的标签定位器换成同一 Dot 会话的新标签（不重发、不重签）。"""
    root = root or STORE.dot_root()
    new_tab = str(tab_id or "").strip()
    if not new_tab:
        raise STORE.DotError("必须提供新的 tab_id")
    identity = parse_dot_url(observed_url)
    if not identity:
        raise STORE.DotError(
            "必须提供可解析出会话身份的标签 URL（/dots/<dot_id>~<chat_id>）；"
            "标签 id 本身不能证明是同一会话")
    path = BRIDGE.request_path(root, request_id)
    with STORE._Guard(path + ".guard"):
        request = BRIDGE.load_request(root, request_id)
        state = str(request.get("state") or "")
        if state not in REBIND_STATES:
            raise STORE.DotConflict(
                f"当前状态 {state} 不允许换标签重绑（只支持 "
                + "/".join(REBIND_STATES) + "）")
        expected = request.get("dot_identity") or {}
        if (identity["dot_id"] != str(expected.get("dot_id") or "").lower()
                or identity["chat_id"] != str(expected.get("chat_id") or "").lower()):
            raise STORE.DotError(
                "标签 URL 的会话身份与请求信封不一致（wrong_dot/wrong_chat），"
                "拒绝重绑；这不是同一个 Dot 会话")
        browser = request.setdefault("browser", {})
        current_tab = str(browser.get("tab_id") or "")
        current_profile = str(browser.get("profile") or "")
        if profile and current_profile and profile != current_profile:
            raise STORE.DotError(
                f"浏览器 profile 不一致（{profile} != {current_profile}），拒绝重绑")
        permit = request.get("single_send_permit") or {}
        permit_state = str(permit.get("state") or "")
        base = {
            "schema": LINK_SCHEMA,
            "target": "request",
            "request_id": request_id,
            "state": state,
            "permit_state": permit_state,
            "previous_tab_id": current_tab,
            "new_tab_id": new_tab,
            "identity": identity,
        }
        if new_tab == current_tab:
            return dict(base, status="unchanged",
                        detail="请求信封已绑定该标签")
        record = {
            "at": STORE.now_iso(),
            "from_tab_id": current_tab,
            "to_tab_id": new_tab,
            "url": str(observed_url),
            "identity": identity,
            "identity_verified": True,
            "state": state,
            "permit_state": permit_state,
            "reason": reason or "tab-rebound",
            "by": by,
        }
        history = request.get("rebind_history")
        if not isinstance(history, list):
            history = []
        history.append(record)
        request["rebind_history"] = history[-20:]
        browser["tab_id"] = new_tab
        tabs_seen = browser.get("tab_id_history")
        if not isinstance(tabs_seen, list):
            tabs_seen = []
        if current_tab and current_tab not in tabs_seen:
            tabs_seen.append(current_tab)
        browser["tab_id_history"] = tabs_seen[-20:]
        BRIDGE._history(request, before=state, after=state, by=by,
                        note="换标签重绑：" + (reason or "tab-rebound"),
                        evidence=str(observed_url))
        BRIDGE.save_request(root, request)
        return dict(base, status="rebound", applied=True,
                    detail="请求已改绑到同一会话的新标签；状态、许可、正文与身份均未变")
