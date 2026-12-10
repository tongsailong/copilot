#!/usr/bin/env python3
"""Dot 会话发现、工作区绑定与连接核验（v10.2）。

v10.1 之前，Dot 身份只能由人手工 `configure` 写入 `config.json`：即使浏览器里
已经有可用的 Dot 标签，Python 侧也无从枚举、无从选择、无从验证。多工作区场景
下，新工作区（例如 designwise）会一直停在“身份为空”，而 `attach` 仍报告
`attached=true`——把“没有连接”报成“已连接”。

本模块补上一条确定性链路：

    发现（只读枚举标签 URL 身份）
      → 绑定（显式确认 + 唯一匹配 + 冲突拒绝）
      → 任务归属（可选 bindings/<task_id>.json）
      → 核验（真实往返证据 + 标签观测 + 冲突复查）

安全边界：

* 身份只从 URL `chatgpt.com/dots/<dot_id>~<chat_id>` 解析；标题、标签顺序、
  标签 id 都不是身份来源，也不从观测结果里“学到”新身份。
* 发现只读；绑定必须显式 `confirm=True`（CLI `--confirm`），不会因为“只有
  一个会话”就自动占用。
* 其他工作区或其他任务正在使用的标签一律拒绝绑定，没有强制覆盖参数。
* 本模块不操作浏览器、不联网、不调用模型，只读写 `.copilot-tasks/.dot/`；
  唯一的例外是整机会话锁（`lock_root()`，系统临时目录下的短 TTL 文件），
  因为浏览器与 Dot 会话都是整机共享的，跨工作区互斥不可能只靠各自目录判断。
"""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
from datetime import datetime, timedelta

import dot_bridge as BRIDGE
import dot_link as LINK
import dot_progress as PROGRESS
import dot_store as STORE

SESSIONS_SCHEMA = "copilot-dot-sessions/v1"
BINDING_SCHEMA = "copilot-dot-binding/v1"
SESSION_LOCK_SCHEMA = "copilot-dot-session-lock/v1"
SESSION_LOCK_ENV = "COPILOT_DOT_LOCK_ROOT"
SESSION_LOCK_TTL_S = 120.0

# 仍在途的请求状态：这些请求占用标签，不允许被另一任务/工作区接管。
ACTIVE_REQUEST_STATES = ("PREPARED", "SENT", "WAITING", "RECEIVED",
                         "RECORDED", "SEND_UNKNOWN", "NEEDS_USER", "PAUSED")
# 可用于证明“真实消息往返”的发送证明级别；`claimed` 只是自报。
SENT_PROOF_LEVELS = ("strict", "equivalence", "rendered")


def _norm_identity(dot_id, chat_id) -> tuple[str, str]:
    return (str(dot_id or "").strip().lower(),
            str(chat_id or "").strip().lower())


def _config_identity(config: dict) -> tuple[str, str]:
    return _norm_identity(config.get("dot_id"), config.get("chat_id"))


def _request_identity(request: dict) -> tuple[str, str]:
    identity = request.get("dot_identity") or {}
    return _norm_identity(identity.get("dot_id"), identity.get("chat_id"))


def _safe_name(value: str) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "").strip())
    return text.strip("._")[:120] or "unnamed"


def binding_path(root: str, task_id: str) -> str:
    return os.path.join(root, "bindings", f"{_safe_name(task_id)}.json")


def load_binding(root: str, task_id: str) -> dict | None:
    path = binding_path(root, task_id)
    data = STORE.load_optional_json(path)
    return data if isinstance(data, dict) else None


def save_binding(root: str, binding: dict) -> str:
    binding["schema"] = BINDING_SCHEMA
    binding["updated_at"] = STORE.now_iso()
    return STORE.write_json_atomic(
        binding_path(root, binding.get("task_id") or ""), binding)


# ── 整机会话锁（跨工作区互斥）──────────────────────────────────────────────
def lock_root() -> str:
    """会话锁目录；`COPILOT_DOT_LOCK_ROOT` 可覆盖（测试与隔离验证用）。"""
    override = os.environ.get(SESSION_LOCK_ENV, "").strip()
    base = override or os.path.join(tempfile.gettempdir(),
                                    "copilot-dot-session-locks")
    return os.path.abspath(os.path.expanduser(base))


def lock_path(identity: tuple[str, str], profile: str) -> str:
    """按会话身份 + profile 分键；标签 id 与工作区都不参与（它们是定位器）。"""
    dot_id, chat_id = _norm_identity(*identity)
    digest = hashlib.sha256(
        f"{dot_id}|{chat_id}|{str(profile or '').strip()}".encode("utf-8")
    ).hexdigest()[:16]
    return os.path.join(lock_root(), f"{digest}.lock")


def request_identity(request: dict) -> tuple[str, str]:
    """公开的请求身份读取（CLI 层需要，不在外部调用私有函数）。"""
    return _request_identity(request)


def read_session_lock(identity: tuple[str, str], profile: str, *,
                      now: datetime | None = None) -> dict:
    """只读查看会话锁：held 只按锁自己的 `expires_at` 判断。"""
    path = lock_path(identity, profile)
    data = STORE.load_optional_json(path)
    if not isinstance(data, dict) or not data:
        return {"held": False, "path": path}
    now = now or datetime.now().astimezone()
    try:
        expires = STORE.parse_iso(data.get("expires_at"))
    except STORE.DotError:
        return {"held": False, "corrupt": True, "path": path, "lock": data}
    fresh = expires > now
    return {
        "held": bool(fresh),
        "expired": not fresh,
        "path": path,
        "workspace": str(data.get("workspace") or ""),
        "task_id": str(data.get("task_id") or ""),
        "request_id": str(data.get("request_id") or ""),
        "holder": str(data.get("holder") or ""),
        "purpose": str(data.get("purpose") or ""),
        "write_in_flight": bool(data.get("write_in_flight")),
        "heartbeat_at": str(data.get("heartbeat_at") or ""),
        "expires_at": str(data.get("expires_at") or ""),
        "lock": data,
    }


def acquire_session_lock(identity: tuple[str, str], profile: str, *,
                         workspace: str, holder: str, task_id: str = "",
                         request_id: str = "", purpose: str = "",
                         ttl_s: float = SESSION_LOCK_TTL_S,
                         write: bool = True,
                         break_stale_write: bool = False,
                         old_executor_confirmed_stopped: bool = False,
                         now: datetime | None = None) -> dict:
    """获取/续租整机会话锁：跨工作区互斥必须在发送前一刻成立（v10.2）。

    工作区内的在途请求与浏览器租约只对本工作区可见；另一个工作区在同一会话
    里准备发送时看不见它们。这里按会话身份 + profile 在整机共享的临时目录放
    一把短 TTL 锁，语义与浏览器租约一致：别人持有即冲突；写锁过期也要人工确认
    旧执行者已停止才能接管，不自动抢占，也不按标签 id 加锁（标签只是定位器）。
    """
    identity = _norm_identity(*identity)
    if not identity[0] or not identity[1]:
        raise STORE.DotError("会话锁需要完整的 dot_id 与 chat_id")
    if not str(holder or "").strip():
        raise STORE.DotError("会话锁必须带 holder token")
    path = lock_path(identity, profile)
    now = now or datetime.now().astimezone()
    current = STORE.load_optional_json(path)
    if not isinstance(current, dict):
        current = {}
    preempted_write = False
    if current:
        try:
            expires = STORE.parse_iso(current.get("expires_at"))
            heartbeat = STORE.parse_iso(current.get("heartbeat_at")
                                        or current.get("acquired_at"))
        except STORE.DotError:
            expires, heartbeat = now, now
        fresh = expires > now
        try:
            stored_ttl = float(current.get("ttl_s") or ttl_s)
        except (TypeError, ValueError):
            stored_ttl = float(ttl_s)
        # 心跳新鲜度只按原锁自己的 TTL 判断，调用方不能替别人续命或判死。
        heartbeat_fresh = heartbeat + timedelta(seconds=stored_ttl) > now
        if current.get("holder") != holder:
            who = (f"{current.get('workspace') or '?'}"
                   + (f"（task {current.get('task_id')}）"
                      if current.get("task_id") else "")
                   + (f"[{current.get('request_id')}]"
                      if current.get("request_id") else ""))
            if current.get("write_in_flight"):
                if fresh and heartbeat_fresh:
                    raise STORE.DotConflict(
                        f"会话正被 {who} 以发送写锁占用，到期 "
                        f"{current.get('expires_at')}；等其上一条请求处置后再发送")
                if not break_stale_write:
                    raise STORE.DotNeedsUser(
                        "发送写锁心跳已过期，但旧执行者可能仍在操作浏览器；"
                        "先核实其已停止，再用 break_stale_write 人工接管")
                if not old_executor_confirmed_stopped:
                    raise STORE.DotNeedsUser(
                        "break_stale_write 需要人工确认旧执行者及其排队动作"
                        "已停止；未确认前不得抢占会话")
                preempted_write = True
            elif fresh:
                raise STORE.DotConflict(
                    f"会话正被 {who} 持有（到期 {current.get('expires_at')}）；"
                    "等其释放或过期后再发送")
    same_holder = bool(current and current.get("holder") == holder)
    lock = {
        "schema": SESSION_LOCK_SCHEMA,
        "dot_id": identity[0],
        "chat_id": identity[1],
        "profile": str(profile or ""),
        "workspace": os.path.abspath(workspace),
        "task_id": task_id,
        "request_id": request_id,
        "holder": holder,
        "pid": os.getpid(),
        "purpose": purpose,
        "acquired_at": ((current.get("acquired_at") if same_holder else
                         now.isoformat(timespec="seconds"))
                        or now.isoformat(timespec="seconds")),
        "heartbeat_at": now.isoformat(timespec="seconds"),
        "expires_at": (now + timedelta(seconds=float(ttl_s))).isoformat(
            timespec="seconds"),
        "ttl_s": float(ttl_s),
        "write_in_flight": bool(write),
        "preempted_from": (str(current.get("holder") or "")
                           if current and not same_holder else ""),
        "preempted_stale_write": preempted_write,
    }
    STORE.ensure_dir(os.path.dirname(path))
    STORE.write_json_atomic(path, lock)
    return lock


def release_session_lock(identity: tuple[str, str], profile: str, *,
                         holder: str) -> dict:
    """释放会话锁；持有者不匹配一律拒绝（不替别人解锁）。"""
    path = lock_path(identity, profile)
    current = STORE.load_optional_json(path)
    if not isinstance(current, dict) or not current:
        return {"released": False, "reason": "no_lock", "path": path}
    if current.get("holder") != holder:
        raise STORE.DotConflict(
            f"会话锁持有者是 {current.get('holder') or '?'}，拒绝由 {holder} 释放")
    released = dict(current)
    released["released_at"] = STORE.now_iso()
    released["state"] = "released"
    STORE.write_json_atomic(path, released)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    return {"released": True, "lock": released, "path": path}


# ── 占用判定 ────────────────────────────────────────────────────────────────
def _workspace_of(root: str) -> str:
    """`.copilot-tasks/.dot` → 工作区根目录。"""
    return os.path.dirname(os.path.dirname(os.path.abspath(root)))


def tab_claims(root: str, tab_id: str, *, identity: tuple[str, str],
               workspace: str | None = None) -> list[dict]:
    """列出某个标签上的本地占用事实（只读）。

    只有**活动占用**（在途请求、未释放租约）才 `blocking=True`。工作区
    `config.json` 的静态绑定只是“休息中的归属”：本机只有一个 Dot 会话时，
    多个工作区本来就要共用它，静态绑定若据为己有会让其他工作区永远绑不上。
    身份不一致的占用视为“标签已被复用”，只报告 `stale=True`、不阻止重新绑定。
    """
    root = os.path.abspath(root)
    workspace = workspace or _workspace_of(root)
    tab = str(tab_id or "").strip()
    rows: list[dict] = []
    config = PROGRESS.load_config(root)
    cfg_identity = _config_identity(config)
    if str(config.get("tab_id") or "") == tab:
        same = cfg_identity == identity
        rows.append({
            "source": "config",
            "workspace": workspace,
            "task_id": "",
            "identity": {"dot_id": cfg_identity[0], "chat_id": cfg_identity[1]},
            "blocking": False,
            "bound": bool(cfg_identity[0] and cfg_identity[1] and same),
            "stale": bool(cfg_identity[0] and cfg_identity[1] and not same),
        })
    for request in BRIDGE.list_requests(root, limit=1000):
        browser = request.get("browser") or {}
        if str(browser.get("tab_id") or "") != tab:
            continue
        state = str(request.get("state") or "")
        req_identity = _request_identity(request)
        same = req_identity == identity
        active = state in ACTIVE_REQUEST_STATES
        rows.append({
            "source": "request",
            "workspace": workspace,
            "task_id": str(request.get("task_id") or ""),
            "request_id": str(request.get("request_id") or ""),
            "state": state,
            "identity": {"dot_id": req_identity[0],
                         "chat_id": req_identity[1]},
            "blocking": bool(active and same),
            "stale": bool(active and not same),
        })
    for lease in STORE.list_leases(root):
        if str(lease.get("tab_id") or "") != tab:
            continue
        rows.append({
            "source": "lease",
            "workspace": workspace,
            "task_id": "",
            "holder": str(lease.get("holder") or ""),
            "write_in_flight": bool(lease.get("write_in_flight")),
            "blocking": bool(lease.get("held")),
            "stale": bool(lease.get("expired")),
        })
    return rows


# ── 发现 ────────────────────────────────────────────────────────────────────
def discover(root: str | None = None, *, tabs, peers=None,
             workspace: str | None = None) -> dict:
    """只读枚举观测到的 Dot 会话：身份、标签、占用与可绑定状态。"""
    root = os.path.abspath(root or STORE.dot_root())
    workspace = workspace or _workspace_of(root)
    rows = LINK.normalize_tabs(tabs)
    groups: dict[tuple[str, str], dict] = {}
    ignored = 0
    for tab in rows:
        identity = LINK.parse_dot_url(tab.get("url") or "")
        if not identity:
            ignored += 1
            continue
        key = (identity["dot_id"], identity["chat_id"])
        group = groups.setdefault(key, {
            "dot_id": key[0],
            "chat_id": key[1],
            "dot_id_short": key[0][-8:],
            "chat_id_short": key[1][-8:],
            "tabs": [],
        })
        group["tabs"].append({"tab_id": str(tab["tab_id"]),
                              "url": str(tab.get("url") or ""),
                              "title": str(tab.get("title") or "")})
    config = PROGRESS.load_config(root)
    cfg_identity = _config_identity(config)
    cfg_tab = str(config.get("tab_id") or "")
    peer_roots = [os.path.abspath(item) for item in (peers or []) if item]
    sessions = []
    for key in sorted(groups):
        group = groups[key]
        identity = (key[0], key[1])
        claims: list[dict] = []
        for tab in group["tabs"]:
            claims.extend(tab_claims(root, tab["tab_id"], identity=identity,
                                     workspace=workspace))
            for peer in peer_roots:
                claims.extend(tab_claims(peer, tab["tab_id"],
                                         identity=identity,
                                         workspace=_workspace_of(peer)))
        blocking = [item for item in claims if item.get("blocking")]
        foreign = [item for item in blocking
                   if item.get("workspace") != workspace]
        bound_elsewhere = sorted({item["workspace"] for item in claims
                                  if item.get("bound")
                                  and item.get("workspace") != workspace})
        own_requests = [item for item in blocking
                        if item.get("source") == "request"
                        and item.get("workspace") == workspace]
        bound_here = bool(cfg_identity[0] and cfg_identity[1]
                          and cfg_identity == identity)
        tab_ids = [tab["tab_id"] for tab in group["tabs"]]
        if len(tab_ids) > 1:
            status = "ambiguous"
        elif foreign:
            status = "in_use_peer"
        elif own_requests:
            status = "in_use_task"
        elif bound_here:
            status = "bound_here"
        else:
            status = "available"
        group.update({
            "tabs": group["tabs"],
            "tab_ids": tab_ids,
            "bound_here": bound_here,
            "bound_elsewhere": bound_elsewhere,
            "current_tab_id": cfg_tab if bound_here else "",
            "claims": claims,
            "status": status,
        })
        sessions.append(group)
    return {
        "schema": SESSIONS_SCHEMA,
        "workspace": workspace,
        "observed_tabs": len(rows),
        "ignored_tabs": ignored,
        "dot_sessions": len(sessions),
        "sessions": sessions,
        "peers": [_workspace_of(item) for item in peer_roots],
        "note": "发现只读：身份只取自标签 URL；绑定必须显式 --confirm，"
                "空结果不猜、不自动占用。",
    }


# ── 绑定 ────────────────────────────────────────────────────────────────────
def _pick_session(sessions: list[dict], *, tab_id: str, select: str) -> dict:
    tab = str(tab_id or "").strip()
    choice = str(select or "").strip()
    if tab:
        matched = [item for item in sessions if tab in item["tab_ids"]]
        if not matched:
            raise STORE.DotError(
                f"标签 {tab} 不是可解析的 Dot 会话（URL 必须形如 "
                "chatgpt.com/dots/<dot_id>~<chat_id>）；不按标题或顺序猜测")
        if len(matched) > 1:
            raise STORE.DotConflict(
                f"标签 {tab} 出现在多个会话记录中，拒绝选择")
        return matched[0]
    if choice:
        for item in sessions:
            if choice in (item["dot_id"], item["chat_id"],
                          f"{item['dot_id']}~{item['chat_id']}"):
                return item
        try:
            index = int(choice)
        except ValueError:
            raise STORE.DotError(
                "无法识别的 --select：用 dot_id、chat_id、"
                "`<dot_id>~<chat_id>` 或 1 起的序号")
        if index < 1 or index > len(sessions):
            raise STORE.DotError(f"--select 序号越界：1..{len(sessions)}")
        return sessions[index - 1]
    if len(sessions) == 1 and len(sessions[0]["tab_ids"]) == 1:
        return sessions[0]
    raise STORE.DotError(
        "存在多个候选会话：必须用 --tab-id 或 --select 显式指定，"
        "脚本不替调用方挑选")


def bind(root: str | None = None, *, tabs, tab_id: str = "", select: str = "",
         confirm: bool = False, task_id: str = "", profile: str = "",
         note: str = "", peers=None, rebind: bool = False,
         workspace: str | None = None) -> dict:
    """把当前工作区（可选某个任务）显式绑定到一个已观测的 Dot 会话。"""
    root = os.path.abspath(root or STORE.dot_root())
    workspace = workspace or _workspace_of(root)
    found = discover(root, tabs=tabs, peers=peers, workspace=workspace)
    session = _pick_session(found["sessions"], tab_id=tab_id, select=select)
    identity = (session["dot_id"], session["chat_id"])
    target_tab = str(tab_id or "").strip()
    if not target_tab:
        if len(session["tab_ids"]) != 1:
            raise STORE.DotConflict(
                "同一会话出现在多个标签里：必须用 --tab-id 指定要保持的标签")
        target_tab = session["tab_ids"][0]
    claims = tab_claims(root, target_tab, identity=identity,
                        workspace=workspace)
    for peer in [os.path.abspath(item) for item in (peers or []) if item]:
        claims.extend(tab_claims(peer, target_tab, identity=identity,
                                 workspace=_workspace_of(peer)))
    blocking = [item for item in claims if item.get("blocking")]
    foreign = [item for item in blocking
               if item.get("workspace") != workspace]
    own_other_task = [item for item in blocking
                      if item.get("source") == "request"
                      and item.get("workspace") == workspace
                      and str(item.get("task_id") or "")
                      and str(item.get("task_id") or "") != str(task_id or "")]
    leases = [item for item in blocking
              if item.get("source") == "lease"
              and item.get("workspace") == workspace]
    config = PROGRESS.load_config(root)
    current = _config_identity(config)
    previous_tab = str(config.get("tab_id") or "")
    bound_elsewhere = sorted({item["workspace"] for item in claims
                              if item.get("bound")
                              and item.get("workspace") != workspace})
    base = {
        "schema": "copilot-dot-bind/v1",
        "workspace": workspace,
        "task_id": task_id,
        "session": {"dot_id": identity[0], "chat_id": identity[1]},
        "tab_id": target_tab,
        "observed_tabs": found["observed_tabs"],
        "bound_elsewhere": bound_elsewhere,
        "previous": {"dot_id": current[0], "chat_id": current[1],
                     "tab_id": previous_tab},
        "claims": claims,
    }
    if not confirm:
        raise STORE.DotError(
            "绑定是显式动作：核对会话身份与标签后加 --confirm 才会写入")
    if foreign:
        raise STORE.DotConflict(
            "该标签正被其他工作区使用（在途请求/租约）："
            + ", ".join(sorted({item["workspace"] for item in foreign}))
            + "；等其上一条请求处置后再绑定，不并发接管")
    if own_other_task:
        raise STORE.DotConflict(
            "该标签正被本工作区的其他任务使用："
            + ", ".join(sorted({item["task_id"] for item in own_other_task}))
            + "；请等该任务结束或改用其他标签")
    if leases:
        raise STORE.DotConflict(
            "该标签仍有未释放的浏览器租约（holder="
            + ", ".join(sorted({item.get("holder") or "?" for item in leases}))
            + "）；先释放租约再绑定")
    if current[0] and current[1] and current != identity and not rebind:
        raise STORE.DotConflict(
            "当前工作区已绑定另一个 Dot 会话；切换身份需要显式 --rebind")
    existing_task = load_binding(root, task_id) if task_id else None
    if existing_task:
        old = _norm_identity(existing_task.get("dot_id"),
                            existing_task.get("chat_id"))
        if old != identity and not rebind:
            raise STORE.DotConflict(
                f"任务 {task_id} 已绑定另一个 Dot 会话；换绑需要显式 --rebind")
    if existing_task and _norm_identity(existing_task.get("dot_id"),
                                        existing_task.get("chat_id")) == identity \
            and str(existing_task.get("tab_id") or "") == target_tab:
        return dict(base, ok=True, status="already-bound", applied=False,
                    detail="工作区与任务都已绑定该会话与该标签")
    config["dot_id"] = identity[0]
    config["chat_id"] = identity[1]
    if profile:
        config["profile"] = profile
    config.setdefault("profile", "google-chrome")
    config["tab_id"] = target_tab
    config["auto_loop"] = bool(config.get("auto_loop", True))
    config["auto_send"] = bool(config.get("auto_send", False))
    config["identity_source"] = "observed-tab-url"
    config["bound_at"] = STORE.now_iso()
    config["bound_url"] = str(session["tabs"][0].get("url") or "")
    config["note"] = note or str(config.get("note") or "")
    if current != identity and current[0]:
        config["display_name"] = ""
    history = config.get("link_history")
    if not isinstance(history, list):
        history = []
    history.append({
        "at": config["bound_at"],
        "from_tab_id": previous_tab,
        "to_tab_id": target_tab,
        "url": config["bound_url"],
        "identity": {"dot_id": identity[0], "chat_id": identity[1]},
        "previous_identity": {"dot_id": current[0], "chat_id": current[1]},
        "reason": note or "explicit-bind",
        "source": "observed-tab-url",
    })
    config["link_history"] = history[-20:]
    PROGRESS.save_config(root, config)
    result = dict(base, status="bound", applied=True,
                  detail="工作区已按观测标签的 URL 身份绑定该 Dot 会话")
    if bound_elsewhere:
        result["detail"] += (
            "；该会话同时被 " + "、".join(bound_elsewhere)
            + " 静态绑定：共用会话，发送仍受单次许可与在途请求互斥约束")
    if task_id:
        save_binding(root, {
            "task_id": task_id,
            "workspace": workspace,
            "dot_id": identity[0],
            "chat_id": identity[1],
            "profile": str(config.get("profile") or "google-chrome"),
            "tab_id": target_tab,
            "bound_at": STORE.now_iso(),
            "source": "observed-tab-url",
            "url": config["bound_url"],
            "note": note or "",
        })
        result["task_binding"] = binding_path(root, task_id)
    return result


# ── 核验 ────────────────────────────────────────────────────────────────────
def round_trip(root: str, identity: tuple[str, str],
               requests=None) -> dict:
    """从本地请求台账找最近一次真实往返证据（DISPOSED + 已接受 + 有回复）。"""
    rows = requests if requests is not None else BRIDGE.list_requests(
        root, limit=1000)
    best = None
    for request in rows:
        if str(request.get("state") or "") != "DISPOSED":
            continue
        if _request_identity(request) != identity:
            continue
        reply = request.get("reply") or {}
        if not reply.get("sha256"):
            continue
        sent = request.get("sent_proof") or {}
        if str(sent.get("level") or "") not in SENT_PROOF_LEVELS:
            continue
        disposition = str((request.get("disposed") or {}).get("disposition")
                          or (request.get("recorded") or {})
                          .get("disposition") or "")
        if disposition not in ("", "accepted"):
            continue
        best = request
    if not best:
        return {"verified": False, "reason": "no_accepted_round_trip"}
    reply = best.get("reply") or {}
    return {
        "verified": True,
        "request_id": str(best.get("request_id") or ""),
        "kind": str(best.get("kind") or ""),
        "task_id": str(best.get("task_id") or ""),
        "state": str(best.get("state") or ""),
        "sent_proof": str((best.get("sent_proof") or {}).get("level") or ""),
        "reply_sha256": str(reply.get("sha256") or ""),
        "reply_length": int(reply.get("length") or 0),
        "at": str(best.get("updated_at") or best.get("created_at") or ""),
    }


def verify(root: str | None = None, *, tabs=None, task_id: str = "",
           peers=None, workspace: str | None = None) -> dict:
    """核验当前连接：身份、标签观测、占用冲突、任务归属、真实往返。"""
    root = os.path.abspath(root or STORE.dot_root())
    workspace = workspace or _workspace_of(root)
    config = PROGRESS.load_config(root)
    identity = _config_identity(config)
    tab_id = str(config.get("tab_id") or "")
    reasons: list[str] = []
    next_steps: list[str] = []
    result = {
        "schema": "copilot-dot-verify/v1",
        "workspace": workspace,
        "task_id": task_id,
        "identity": {"dot_id": identity[0], "chat_id": identity[1],
                     "profile": str(config.get("profile") or ""),
                     "tab_id": tab_id},
        "tab": {},
        "claims": [],
        "task_binding": {},
        "round_trip": round_trip(root, identity),
        "reasons": reasons,
        "next": next_steps,
    }
    if not (identity[0] and identity[1]):
        reasons.append("identity_missing: config.json 没有 dot_id/chat_id")
        next_steps.append(
            "dot_control.py discover --tabs-file <标签列表> 然后 "
            "dot_control.py bind-session --tab-id <标签> --confirm")
        return dict(result, status="identity-missing")
    if not tab_id:
        reasons.append("tab_missing: config.json 没有 tab_id")
        next_steps.append(
            "dot_control.py reconnect --tabs-json <标签列表> 或 "
            "dot_control.py bind-session --tab-id <标签> --confirm")
        return dict(result, status="tab-missing")
    if tabs is not None:
        rows = LINK.normalize_tabs(tabs)
        matched = [row for row in rows
                   if str(row.get("tab_id") or "") == tab_id]
        if not matched:
            reasons.append(f"tab_unobserved: 标签 {tab_id} 不在本次观测列表里")
            next_steps.append(
                "确认标签是否已关闭：dot_control.py reconnect --tabs-json "
                "<标签列表> 或 bind-session 选新标签")
            result["tab"] = {"tab_id": tab_id, "observed": False}
        else:
            observed = LINK.parse_dot_url(matched[0].get("url") or "")
            ok = (observed.get("dot_id"), observed.get("chat_id")) == identity
            result["tab"] = {"tab_id": tab_id, "observed": True,
                             "url": str(matched[0].get("url") or ""),
                             "identity_ok": ok}
            if not ok:
                reasons.append(
                    "tab_mismatch: 该标签当前的 URL 身份与 config 不一致")
                next_steps.append(
                    "该标签已被别的会话占用：dot_control.py discover 后重新绑定")
    claims = tab_claims(root, tab_id, identity=identity, workspace=workspace)
    for peer in [os.path.abspath(item) for item in (peers or []) if item]:
        claims.extend(tab_claims(peer, tab_id, identity=identity,
                                 workspace=_workspace_of(peer)))
    result["claims"] = claims
    blocking = [item for item in claims
                if item.get("blocking")
                and not (item.get("source") == "config"
                         and item.get("workspace") == workspace)]
    if blocking:
        reasons.append(
            "claim_conflict: 该标签仍有活动占用（请求/租约/其他工作区）")
        next_steps.append("等占用结束后重新 verify；不要并发接管同一标签")
    if task_id:
        binding = load_binding(root, task_id)
        if binding:
            bound = _norm_identity(binding.get("dot_id"),
                                   binding.get("chat_id"))
            result["task_binding"] = {
                "path": binding_path(root, task_id),
                "dot_id": bound[0], "chat_id": bound[1],
                "tab_id": str(binding.get("tab_id") or ""),
            }
            if bound != identity:
                reasons.append(
                    f"task_binding_mismatch: 任务 {task_id} 绑定的是另一个会话")
            elif str(binding.get("tab_id") or "") != tab_id:
                result["task_binding"]["tab_rebound"] = True
        else:
            result["task_binding"] = {"present": False}
            next_steps.append(
                f"绑定任务归属：dot_control.py bind-session --task-id {task_id} "
                "--tab-id <标签> --confirm")
    if result["round_trip"]["verified"]:
        result["round_trip"]["source"] = "local-request-ledger"
    else:
        reasons.append(
            "round_trip_unverified: 没有该会话已接受的真实往返记录")
        next_steps.append(
            "通过 bridge-open → bridge-permit → 发送 → bridge-close 完成一次"
            "真实往返；不重发历史请求")
    if reasons:
        status = "ready" if not reasons else "unverified"
        if any(item.startswith("identity_missing") for item in reasons):
            status = "identity-missing"
        elif any(item.startswith("tab_missing") for item in reasons):
            status = "tab-missing"
        elif any(item.startswith("tab_mismatch") for item in reasons):
            status = "tab-mismatch"
        elif any(item.startswith("claim_conflict") for item in reasons):
            status = "claim-conflict"
        elif any(item.startswith("task_binding_mismatch") for item in reasons):
            status = "task-binding-mismatch"
    else:
        status = "ready"
    return dict(result, status=status)
