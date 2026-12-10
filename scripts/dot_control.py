#!/usr/bin/env python3
"""Dot 协作层命令行入口。

只做本地治理与文件交接：不访问浏览器、不联网、不调用模型。浏览器动作由
ZCode 主 Agent 按请求信封执行，再把结果信封交回 ingest。

退出码：0 成功；2 参数/业务错误；3 需要人工处理；4 并发/幂等冲突。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

import dot_bridge as BRIDGE
import dot_delivery as DELIVERY
import dot_dispatch as DISPATCH
import dot_events as EVENTS
import dot_link as LINK
import dot_observer as OBS
import dot_progress as PROGRESS
import dot_registry as REG
import dot_session as SESSION
import dot_store as STORE
import dot_update as UPDATE


def _emit(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False))


def _split(value):
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        return [item for item in value]
    return [part.strip() for part in str(value).split(",") if part.strip()]


def _load_text(args, *, message: str = "", message_file: str = "") -> str:
    text = getattr(args, message, "") or ""
    path = getattr(args, message_file, "") or ""
    if path:
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
    return text


def _parse_facts(args) -> list[dict]:
    facts = []
    for raw in args.fact or []:
        parts = str(raw).split("|")
        if len(parts) < 3:
            raise STORE.DotError(
                "--fact 格式必须是 kind|statement|evidence1,evidence2")
        kind = parts[0].strip()
        evidence = [item.strip() for item in parts[-1].split(",")
                    if item.strip()]
        statement = "|".join(parts[1:-1]).strip()
        facts.append({"kind": kind, "statement": statement,
                      "evidence_refs": evidence})
    if args.facts_file:
        with open(args.facts_file, "r", encoding="utf-8") as handle:
            loaded = json.load(handle)
        if not isinstance(loaded, list):
            raise STORE.DotError("--facts-file 必须是 JSON 数组")
        facts.extend(loaded)
    return facts


# ── registry ────────────────────────────────────────────────────────────────
def cmd_registry_init(args):
    return REG.import_legacy(args.root)


def cmd_registry_create(args):
    cadence = None
    if args.cadence_mode:
        cadence = {"mode": args.cadence_mode}
        if args.interval_s:
            cadence["interval_s"] = int(args.interval_s)
    return REG.create(
        args.root, dot_id=args.dot_id or "", dot_chat_id=args.chat_id or "",
        objective=args.objective, scope=args.scope,
        allowed_sources=args.allowed_source,
        expected_deliverables=args.deliverable,
        cadence=cadence, triggers=args.trigger,
        decision_gates=args.decision_gate,
        responsibility_id=args.id or "", state=args.state,
        next_review_at=args.next_review_at, evidence_refs=args.evidence_ref,
        by=args.by, note=args.note)


def cmd_registry_list(args):
    return {
        "responsibilities": REG.list_responsibilities(
            args.root, state=args.state,
            include_terminal=not args.active_only),
    }


def cmd_registry_show(args):
    return REG.show(args.root, args.id)


def cmd_registry_update(args):
    kwargs = {"by": args.by, "note": args.note}
    for key, value in (
            ("objective", args.objective), ("scope", _split(args.scope)),
            ("allowed_sources", args.allowed_source),
            ("expected_deliverables", args.deliverable),
            ("triggers", args.trigger),
            ("decision_gates", args.decision_gate),
            ("unresolved_items", args.unresolved_item),
            ("evidence_refs", args.evidence_ref)):
        if value is not None:
            kwargs[key] = value
    if args.next_review_at is not None:
        value = None if args.next_review_at.lower() in ("", "none", "clear") \
            else args.next_review_at
        kwargs["next_review_at"] = value
    if args.cadence_mode:
        cadence = {"mode": args.cadence_mode}
        if args.interval_s:
            cadence["interval_s"] = int(args.interval_s)
        kwargs["cadence"] = cadence
    return REG.update(args.root, args.id, **kwargs)


def cmd_registry_transition(args):
    return REG.transition(
        args.root, args.id, args.op, by=args.by, note=args.note,
        close_reason=args.close_reason or "",
        next_review_at=args.next_review_at)


def cmd_registry_reconcile(args):
    return REG.reconcile(args.root)


def cmd_registry_status(args):
    return REG.status(args.root)


# ── observer ────────────────────────────────────────────────────────────────
def cmd_observe_due(args):
    return OBS.due(args.root)


def cmd_observe_request(args):
    return OBS.make_activity_request(
        args.root, dot_id=args.dot_id, chat_id=args.chat_id,
        display_name=args.display_name or "", profile=args.profile,
        tab_id=args.tab_id, responsibility_ids=args.responsibility,
        reason=args.reason, priority=args.priority,
        explicit_refresh=args.explicit_refresh)


def cmd_observe_ingest(args):
    return OBS.ingest_result(args.root, args.result_file)


def cmd_observe_list(args):
    return {"observations": OBS.list_observations(
        args.root, dot_id=args.dot_id or "", limit=args.limit)}


def cmd_observe_notifications(args):
    return {"notifications": OBS.list_notifications(
        args.root, level=args.level or "", limit=args.limit)}


def cmd_observe_checkpoint(args):
    return OBS.checkpoint(args.root)


# ── bridge ──────────────────────────────────────────────────────────────────
def cmd_bridge_prepare(args):
    message = _load_text(args, message="message", message_file="message_file")
    policy = args.policy or ("background-draft-only" if args.background
                             else "foreground-authorized")
    return BRIDGE.prepare(
        args.root, kind=args.kind, dot_id=args.dot_id, chat_id=args.chat_id,
        display_name=args.display_name or "", profile=args.profile,
        tab_id=args.tab_id, message=message,
        responsibility_id=args.responsibility or "",
        task_id=args.task_id or "", policy=policy,
        foreground=not args.background, priority=args.priority,
        timeout_s=args.timeout, stability_window_s=args.stability_window,
        min_reads=args.min_reads, min_reply_chars=args.min_reply_chars,
        request_id=args.request_id or "", update_id=args.update_id or "",
        refs=args.ref or [], sections=args.section or [],
        end_marker=args.end_marker or "",
        dedupe_key=getattr(args, "dedupe_key", "") or "",
        permit_ttl_s=float(getattr(args, "permit_ttl", 0) or 0),
        business_authorization=(
            {"source": args.business_source, "quote": args.business_quote,
             "decision_id": args.business_decision_id or ""}
            if getattr(args, "business_quote", "") else None))


def cmd_bridge_authorize(args):
    return BRIDGE.reevaluate_send_authorization(args.root, args.id)


def cmd_bridge_show(args):
    return BRIDGE.show(args.root, args.id)


ATTENTION_STATES = ("SEND_UNKNOWN", "NEEDS_USER", "FAILED", "PAUSED", "WAITING")
FINAL_BRIDGE_STATES = ("DISPOSED",)


def _compact_request(request: dict) -> dict:
    """请求摘要：默认不打印正文（v10.0 把 bridge-list 默认输出从 319KB 收到
    几 KB）。需要全文时用 `bridge-list --full` 或 `bridge-show`。"""
    permit = request.get("single_send_permit") or {}
    reply = request.get("reply") or {}
    sent = request.get("sent_proof") or {}
    disposed = request.get("disposed") or {}
    recorded = request.get("recorded") or {}
    return {
        "request_id": str(request.get("request_id") or ""),
        "kind": str(request.get("kind") or ""),
        "state": str(request.get("state") or ""),
        "task_id": str(request.get("task_id") or ""),
        "created_at": str(request.get("created_at") or ""),
        "updated_at": str(request.get("updated_at") or ""),
        "permit": str(permit.get("state") or ""),
        "sent_proof": str(sent.get("level") or ""),
        # 完整摘要：截断摘要容易被误当作完整性核对依据（v10.0 REVIEW F11）。
        "reply_sha256": str(reply.get("sha256") or ""),
        "reply_length": int(reply.get("length") or 0),
        "disposition": str(disposed.get("disposition")
                           or recorded.get("disposition") or ""),
    }


def cmd_bridge_list(args):
    requests = BRIDGE.list_requests(args.root, state=args.state or "",
                                     limit=args.limit)
    if getattr(args, "full", False):
        return {"count": len(requests), "requests": requests}
    return {"count": len(requests),
            "requests": [_compact_request(item) for item in requests]}


SESSION_CACHE = "session.json"


def _observed_tabs(args) -> list[dict]:
    """读主 Agent 观测到的标签列表：`--tabs-file` 或 `--tabs-json`。"""
    payload = None
    path = str(getattr(args, "tabs_file", "") or "")
    inline = str(getattr(args, "tabs_json", "") or "")
    if inline:
        try:
            payload = json.loads(inline)
        except json.JSONDecodeError as exc:
            raise STORE.DotError(f"--tabs-json 不是合法 JSON：{exc}") from exc
    elif path:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except OSError as exc:
            raise STORE.DotError(f"--tabs-file 读取失败：{exc}") from exc
        except json.JSONDecodeError as exc:
            raise STORE.DotError(f"--tabs-file 不是合法 JSON：{exc}") from exc
    else:
        raise STORE.DotError("reconnect 需要 --tabs-file 或 --tabs-json"
                             "（主 Agent 只读观测到的标签列表）")
    return LINK.normalize_tabs(payload)


def cmd_reconnect(args):
    """会话级自动重连：按 URL 会话身份唯一匹配后改写 config.tab_id。"""
    return LINK.reconnect(args.root, tabs=_observed_tabs(args),
                          reason=args.reason or "", apply=not args.dry_run)


def cmd_bridge_rebind(args):
    """请求级换标签重绑：在途请求换定位器，不重发、不重签许可。"""
    return LINK.rebind_request(
        args.root, request_id=args.id, tab_id=args.tab_id,
        observed_url=args.observed_url, profile=args.profile or "",
        reason=args.reason or "", by=args.by or "agent")


def cmd_attach(args):
    """一次调用给出连接所需的全部本地事实（v10.0）。

    只读 config.json / 请求目录 / 可选的任务状态文件：不操作浏览器、不联网、
    不调用模型、不扫描 Git / Memory / Vault、不物化认知义务。身份**每次**都
    从 config.json 重新读取——热缓存只记“上次连接了什么”，绝不是身份凭证。
    缓存缺失或损坏都不影响连接，只是 `warm=false`。
    """
    started = time.perf_counter()
    root = args.root
    link: dict = {}
    if getattr(args, "tabs_file", "") or getattr(args, "tabs_json", ""):
        # 自动重连与本地预检合并成一次调用（v10.1）：主 Agent 只读给出标签列表，
        # 这里只做确定性重绑；没给标签时行为与 v10.0 完全一致。
        try:
            link = LINK.reconnect(root, tabs=_observed_tabs(args),
                                  reason="attach")
        except STORE.DotError as exc:
            link = {"status": "error", "detail": str(exc)}
    cache_path = os.path.join(root, SESSION_CACHE)
    identity = PROGRESS.config_identity(root)
    cached = {}
    cache_state = "absent"
    if os.path.exists(cache_path):
        try:
            loaded = STORE.load_json(cache_path, {})
            cached = loaded if isinstance(loaded, dict) else {}
            cache_state = "ok" if cached else "empty"
        except STORE.DotError:
            cache_state = "corrupt"
            cached = {}
    current = {key: str(identity.get(key) or "")
               for key in ("dot_id", "chat_id", "profile", "tab_id")}
    previous = {key: str(cached.get(key) or "") for key in current}
    identity_changed = bool(cached) and any(
        previous[key] and previous[key] != current[key] for key in current)
    requests = BRIDGE.list_requests(root, limit=args.limit)
    summary = [_compact_request(item) for item in requests]
    # 活动统计在截断之前算：`active_count` 是本地请求目录的事实，不是采样数
    # （v10.0 REVIEW F8）。
    active = [row for row in summary]
    active = [row for row in active
              if row["state"] not in FINAL_BRIDGE_STATES]
    active.sort(key=lambda row: row["updated_at"], reverse=True)
    active_count = len(active)
    attention = [row for row in active if row["state"] in ATTENTION_STATES]
    summary = active[:args.max_active]
    task = {}
    if args.task_id:
        state_path = args.state or os.path.join(
            os.path.dirname(root), args.task_id, "state.json")
        if os.path.exists(state_path):
            try:
                task_state = STORE.load_json(state_path, {}) or {}
            except STORE.DotError:
                task_state = {}
            policy = task_state.get("cognition_policy") or ""
            if isinstance(policy, dict):
                policy = policy.get("value") or ""
            next_step = task_state.get("next_step") or {}
            task = {
                "task_id": str(task_state.get("task_id") or args.task_id),
                "phase": str(next_step.get("phase") or ""),
                "closed": bool((task_state.get("closure") or {}).get("closed")),
                "cognition_policy": str(policy),
                "next_step": str(next_step.get("action") or ""),
                "path": state_path,
            }
    try:
        count = int(cached.get("attach_count") or 0) + 1
    except (TypeError, ValueError):
        # 缓存只是线索：计数字段坏了不阻断本地预检，按 1 重写（F8）。
        count = 1
    # 身份完整才叫“已绑定”；真实往返证据单独判定。两者都不成立时绝不报成功
    # （v10.2：v10.1 之前 identity 为空仍返回 attached=true）。
    identity_pair = (current["dot_id"].strip().lower(),
                     current["chat_id"].strip().lower())
    complete = bool(identity_pair[0] and identity_pair[1] and current["tab_id"])
    trip = SESSION.round_trip(root, identity_pair, requests=requests)
    if not identity_pair[0] or not identity_pair[1]:
        status = "identity-missing"
        next_steps = [
            "发现会话：dot_control.py discover --tabs-file <标签列表>",
            "显式绑定：dot_control.py bind-session --tab-id <标签> --confirm",
        ]
    elif not current["tab_id"]:
        status = "tab-missing"
        next_steps = [
            "重连：dot_control.py reconnect --tabs-json <标签列表>",
            "或绑定：dot_control.py bind-session --tab-id <标签> --confirm",
        ]
    elif not trip["verified"]:
        status = "unverified"
        next_steps = [
            "完成一次真实往返：bridge-open → bridge-permit → 发送 → "
            "bridge-ingest → bridge-close，再 attach 复验",
        ]
    else:
        status = "ready"
        next_steps = [
            "创建请求：dot_control.py bridge-open --kind ... --task-id ... "
            "--message-file ... --section ...",
            "点击前：dot_control.py bridge-permit --id <id> --holder <token>",
            "回执：dot_control.py bridge-close --id <id> --disposition accepted",
        ]
    binding = SESSION.load_binding(root, args.task_id) if args.task_id else None
    record = {
        "schema": "copilot-dot-session/v1",
        "dot_id": current["dot_id"],
        "chat_id": current["chat_id"],
        "profile": current["profile"],
        "tab_id": current["tab_id"],
        "display_name": str(identity.get("display_name") or ""),
        "attach_count": count,
        "first_at": str(cached.get("first_at") or STORE.now_iso()),
        "last_at": STORE.now_iso(),
        "last_task_id": args.task_id or str(cached.get("last_task_id") or ""),
        "identity_source": "config.json",
        "status": status,
        "verified": bool(trip["verified"]),
        "verified_request_id": str(trip.get("request_id") or ""),
        "note": "热缓存只记录上次连接事实；身份每次从 config.json 重读，缓存不是凭证",
    }
    STORE.ensure_dir(os.path.dirname(cache_path))
    cache_written = True
    try:
        STORE.write_json_atomic(cache_path, record)
    except OSError:
        # 缓存写失败不影响本地预检结果；warm=false 说明没有留下线索。
        cache_written = False
    elapsed = round((time.perf_counter() - started) * 1000.0, 1)
    return {
        # attach 只是本地预检：身份来自 config.json、活动请求来自本地目录，
        # 不代表浏览器标签页/登录会话已被观测或可复用（v10.0 REVIEW F4）。
        # v10.2：attached 只表示“身份与标签已配置”，不再是恒真；`verified`
        # 才表示存在该会话已接受的真实往返记录。
        "attached": complete,
        "verified": bool(trip["verified"]),
        "status": status,
        "connection": "local-precheck",
        "browser_verified": False,
        "at": record["last_at"],
        "identity": dict(identity, identity_source="config.json"),
        "link": link,
        "task": task,
        "task_binding": binding or {},
        "round_trip": trip,
        "active_requests": summary,
        "active_count": active_count,
        "attention": [row["request_id"] for row in attention],
        "warm": {
            "cache": cache_path,
            "state": cache_state,
            "written": cache_written,
            "attach_count": count,
            "first_at": record["first_at"],
            "identity_changed": identity_changed,
            "previous": previous if cached else {},
        },
        "cost": {"elapsed_ms": elapsed, "browser": False, "model_calls": 0,
                 "scanned": ["config.json", "bridge/requests", SESSION_CACHE]},
        "next": next_steps,
    }


def _peer_roots(args) -> list[str]:
    """`--peer-workspace`（可重复）→ 对端 `.dot` 根目录。"""
    return [STORE.dot_root(item) for item
            in (getattr(args, "peer_workspace", None) or []) if item]


def cmd_discover(args):
    """只读列出观测到的 Dot 会话、身份与占用（v10.2）。"""
    return SESSION.discover(args.root, tabs=_observed_tabs(args),
                            peers=_peer_roots(args),
                            workspace=args.workspace or None)


def cmd_tab_plan(args):
    """浏览器动作前的确定性计划（v10.3，C11）：只读决策，不碰浏览器。"""
    return LINK.plan_tabs(args.root, tabs=_observed_tabs(args))


def cmd_bind_session(args):
    """显式把工作区/任务绑定到一个已观测的 Dot 会话（v10.2）。"""
    return SESSION.bind(
        args.root, tabs=_observed_tabs(args), tab_id=args.tab_id or "",
        select=args.select or "", confirm=bool(args.confirm),
        task_id=args.task_id or "", profile=args.profile or "",
        note=args.note or "", peers=_peer_roots(args),
        rebind=bool(args.rebind), workspace=args.workspace or None)


def cmd_verify(args):
    """核验连接：身份、标签观测、占用冲突、任务归属与真实往返（v10.2）。"""
    given = bool(getattr(args, "tabs_file", "")
                 or getattr(args, "tabs_json", ""))
    return SESSION.verify(
        args.root, tabs=_observed_tabs(args) if given else None,
        task_id=args.task_id or "", peers=_peer_roots(args),
        workspace=args.workspace or None)


def cmd_bridge_open(args):
    """prepare 的同义入口（v10.0）：创建信封并打印发送前核对清单。

    不消耗许可：准备信封不等于已发送，许可仍必须在点击前单独核验与消耗。
    """
    payload = cmd_bridge_prepare(args)
    request = payload.get("request") if isinstance(payload, dict) else None
    if not isinstance(request, dict):
        return payload
    request_id = str(request.get("request_id") or "")
    message = request.get("message") or {}
    permit = request.get("single_send_permit") or {}
    payload["send_checklist"] = {
        "request_id": request_id,
        "mode": "prepare-only",
        "notice": "本命令只准备信封：未许可、未发送；许可必须在点击前独立消耗。",
        "permit_id": str(permit.get("permit_id") or ""),
        "permit_state": str(permit.get("state") or ""),
        "message_sha256": str(message.get("sha256") or ""),
        "message_equivalent_sha256": str(
            message.get("sha256_equivalent") or ""),
        "message_rendered_sha256": str(message.get("rendered_sha256") or ""),
        # 渲染会吃掉的字面标记（代码之外成对强调）：投影比对仍会匹配，
        # 但 Dot 看到的字符变少；发送前披露，正文是否改用代码包裹由调用方定。
        "render_hazards": list(message.get("render_hazards") or []),
        "sections": list(request.get("sections_expected") or []),
        # 顺序即安全顺序（v10.0 REVIEW F7）：先核验目标与正文，最后才消耗许可。
        "before_click": [
            "确认目标 profile / tab / dot_id / chat_id 与信封一致，且发送就绪",
            "用空白折叠摘要核对输入框正文；不一致就停止，不重发",
            "正文核对通过后，再消耗单次许可：bridge-permit --id %s --holder <token>"
            % request_id,
        ],
        "after_click": [
            "写入 SENT 结果信封（seen_self + 会话原文）并 bridge-ingest",
            "收到回执后再写 RECEIVED；最后 bridge-close --disposition ...",
        ],
    }
    return payload


def cmd_bridge_close(args):
    """record + dispose 一次完成（v10.0）。

    不合并安全判断：只接受已 RECEIVED（再入账）→ RECORDED（再处置）的真实
    链路，非法状态直接拒绝；RECORDED 与 DISPOSED 各自保留时间与处置证据。
    """
    BRIDGE.record(
        args.root, request_id=args.id, disposition=args.disposition,
        note=args.note or "", next_review_at=args.next_review_at or "")
    try:
        disposed = BRIDGE.dispose(
            args.root, request_id=args.id, disposition=args.disposition,
            note=args.note or "")
    except STORE.DotError as exc:
        # 非事务：record 已持久化、dispose 失败时不可报成功，也不得回退状态。
        # 明确给出最后已持久化的阶段，便于从 RECORDED 继续（F10）。
        raise STORE.DotError(
            f"record 已入账（RECORDED），dispose 失败：{exc}；"
            f"可用 bridge-dispose --id {args.id} --disposition "
            f"{args.disposition} 从 RECORDED 继续，不要重发消息") from exc
    request = disposed.get("request") or {}
    # 只回一份终态事实：recorded / disposed 各自保留时间与处置，便于事后复核。
    return {"request_id": args.id,
            "state": str(request.get("state") or ""),
            "recorded": request.get("recorded") or {},
            "disposed": request.get("disposed") or {},
            "session_lock": _release_request_lock(args.root, request)}


def _session_target(root: str, request: dict) -> tuple[tuple[str, str], str]:
    identity = SESSION.request_identity(request)
    profile = str((request.get("browser") or {}).get("profile") or "")
    return identity, profile


def _release_request_lock(root: str, request: dict) -> dict:
    """按信封里记下的 holder 释放整机会话锁；不猜、不代他人解锁。"""
    record = request.get("session_lock") or {}
    holder = str(record.get("holder") or "")
    if not holder:
        return {"released": False, "reason": "no_session_lock"}
    identity = (str(record.get("dot_id") or ""), str(record.get("chat_id") or ""))
    try:
        return SESSION.release_session_lock(
            identity, str(record.get("profile") or ""), holder=holder)
    except STORE.DotError as exc:
        return {"released": False, "reason": str(exc)}


def cmd_bridge_permit(args):
    """点击前消耗单次发送许可；同时取得整机会话锁（v10.2）。

    单次许可只防同一请求重发，挡不住另一个工作区在同一会话里并发发送——
    工作区内的请求台账彼此不可见。所以消耗许可前先取整机锁：取锁失败时许可
    仍未消费；许可消耗失败时把刚取的锁释放，不留悬空占用。
    """
    request = BRIDGE.load_request(args.root, args.id)
    identity, profile = _session_target(args.root, request)
    lock = SESSION.acquire_session_lock(
        identity, profile, workspace=args.workspace, holder=args.holder,
        task_id=str(request.get("task_id") or ""), request_id=args.id,
        purpose=f"bridge-permit:{args.id}", write=True)
    try:
        payload = BRIDGE.consume_permit(args.root, args.id, args.holder)
    except Exception:
        SESSION.release_session_lock(identity, profile, holder=args.holder)
        raise
    request = BRIDGE.load_request(args.root, args.id)
    request["session_lock"] = {
        key: lock.get(key) for key in
        ("dot_id", "chat_id", "profile", "workspace", "task_id",
         "request_id", "holder", "acquired_at", "expires_at",
         "write_in_flight", "pid")}
    BRIDGE.save_request(args.root, request)
    if isinstance(payload, dict):
        payload["session_lock"] = request["session_lock"]
    return payload


def cmd_bridge_clear_write(args):
    return BRIDGE.clear_write(args.root, args.id, args.holder, args.note)


def _ingest_one(root: str, *, result=None, result_path: str = "") -> dict:
    """吸收一个结果；请求进入 FAILED 终态时同时释放整机会话锁。"""
    payload = BRIDGE.ingest_result(root, result=result,
                                   result_path=result_path)
    if not isinstance(payload, dict):
        return payload
    if str(payload.get("state") or "") != "FAILED":
        return payload
    payload = dict(payload)
    payload["session_lock"] = _release_request_lock(
        root, payload.get("request") or {})
    return payload


def cmd_bridge_ingest(args):
    """吸收结果信封；可按顺序一次给多个文件（每个仍独立校验）。

    顺序即状态机顺序（例如 SENT 先于 RECEIVED）；任何一个被拒绝就立刻停止，
    不会把后面的结果套用到未推进的请求上。
    """
    if args.result_json:
        try:
            result = json.loads(args.result_json)
        except json.JSONDecodeError as exc:
            raise STORE.DotError(f"--result-json 不是合法 JSON：{exc}") from exc
        return _ingest_one(args.root, result=result)
    files = [item for item in (args.result_file or []) if str(item).strip()]
    if not files:
        raise STORE.DotError("bridge-ingest 需要 --result-file 或 --result-json")
    if len(files) == 1:
        return _ingest_one(args.root, result_path=files[0])
    ingested = []
    for path in files:
        try:
            payload = _ingest_one(args.root, result_path=path)
        except STORE.DotError as exc:
            # 非事务批处理（v10.0 REVIEW F10）：已入账的文件保持原样，报告
            # 最后已持久化的阶段与失败文件；继续从该文件重试，不回退、不重发。
            done = "、".join(
                f"{item['file']}→{item['state']}" for item in ingested
            ) or "无"
            raise STORE.DotError(
                f"批量吸收在第 {len(ingested) + 1} 个文件停止：{path}：{exc}；"
                f"此前已入账：{done}。已入账结果不回退，修正后从该文件继续。"
            ) from exc
        ingested.append({"file": path, "state": payload.get("state"),
                         "result_id": payload.get("result_id")})
    return {"ingested": ingested}


def cmd_bridge_reconcile(args):
    reply = None
    reply_payload = getattr(args, "reply_json", "") or ""
    if reply_payload:
        try:
            reply = json.loads(reply_payload)
        except json.JSONDecodeError as exc:
            raise STORE.DotError(f"--reply-json 不是合法 JSON：{exc}") from exc
    return BRIDGE.reconcile(
        args.root, request_id=args.id, verdict=args.verdict,
        evidence_path=args.evidence or "",
        message_sha256=args.message_sha256 or "",
        unique=args.unique, submitted=args.submitted, note=args.note or "",
        observed_text_path=args.observed_text or "",
        reply=reply, reply_path=args.reply_path or "")


def cmd_bridge_record(args):
    return BRIDGE.record(
        args.root, request_id=args.id, disposition=args.disposition,
        note=args.note or "", next_review_at=args.next_review_at or "")


def cmd_bridge_dispose(args):
    return BRIDGE.dispose(
        args.root, request_id=args.id, disposition=args.disposition,
        note=args.note or "")


def cmd_bridge_pause(args):
    return BRIDGE.pause(args.root, request_id=args.id, note=args.note or "",
                        reason_code=args.reason_code or "")


def cmd_bridge_resume(args):
    return BRIDGE.resume(args.root, request_id=args.id, note=args.note or "",
                         target_reconfirmed=bool(args.target_reconfirmed),
                         no_send_evidence=bool(args.no_send_evidence))


def cmd_bridge_reissue(args):
    return BRIDGE.reissue_permit(
        args.root, request_id=args.id, reason=args.reason,
        accepted_redelivery_risk=bool(args.accept_redelivery_risk),
        target_reconfirmed=bool(args.target_reconfirmed),
        holder=args.holder or "", permit_ttl_s=float(args.permit_ttl or 0))


def cmd_bridge_supersede(args):
    return BRIDGE.supersede(args.root, request_id=args.id, reason=args.reason)


def cmd_bridge_succeed(args):
    return BRIDGE.prepare_successor(
        args.root, request_id=args.id, reason=args.reason,
        no_send_evidence=bool(args.no_send_evidence),
        target_reconfirmed=bool(args.target_reconfirmed),
        profile=args.profile or "", tab_id=args.tab_id or "",
        holder=args.holder or "")


def cmd_bridge_authorize_business(args):
    return BRIDGE.authorize(
        args.root, request_id=args.id,
        business_authorization={
            "source": args.source, "quote": args.quote,
            "decision_id": args.decision_id or "",
            "authorized_at": args.authorized_at or ""})


# ── dispatch ────────────────────────────────────────────────────────────────
def cmd_dispatch_decide(args):
    return DISPATCH.decide(
        args.root, task_id=args.task_id, task_kind=args.task_kind or "",
        risk=args.risk, complexity=args.complexity or "",
        purpose=args.purpose, text=_load_text(args, message="text",
                                             message_file="text_file"),
        foreground=not args.background, explicit_request=args.explicit,
        responsibility_id=args.responsibility or "",
        context_refs=args.context_ref or [], mode=args.mode or "")


def cmd_dispatch_mode(args):
    return DISPATCH.set_mode(args.root, args.mode, by=args.by,
                             reason=args.note or "")


def cmd_dispatch_records(args):
    return {"records": DISPATCH.list_records(args.root, limit=args.limit)}


def cmd_dispatch_authorize(args):
    return DISPATCH.authorize_background(
        args.root, responsibility_id=args.responsibility, dot_id=args.dot_id,
        chat_id=args.chat_id, payload_sha256=args.payload_sha256,
        expires_at=args.expires_at, by=args.by, note=args.note or "")


def cmd_dispatch_revoke(args):
    return DISPATCH.revoke_background(
        args.root, args.id, by=args.by, reason=args.note or "")


def cmd_dispatch_check(args):
    return DISPATCH.check_background_authorization(
        args.root, responsibility_id=args.responsibility, dot_id=args.dot_id,
        chat_id=args.chat_id, payload_sha256=args.payload_sha256)


# ── update ──────────────────────────────────────────────────────────────────
def cmd_update_build(args):
    return UPDATE.build(
        args.root, task_id=args.task_id, project=args.project,
        version=args.version, responsibility_id=args.responsibility or "",
        dot_id=args.dot_id, dot_chat_id=args.chat_id,
        objective=args.objective or "", facts=_parse_facts(args),
        solved_items=args.solved, unresolved_items=args.unresolved,
        user_decisions=args.user_decision,
        follow_up_metrics=args.follow_up, evidence_refs=args.evidence_ref,
        task_state_path=args.task_state or "", update_id=args.id or "")


def cmd_update_show(args):
    return UPDATE.show(args.root, args.id)


def cmd_update_list(args):
    return {"updates": UPDATE.list_updates(args.root, limit=args.limit)}


def cmd_update_delivery(args):
    observation = None
    if args.observation_reference or args.observation_description:
        observation = {
            "reference": args.observation_reference or "",
            "description": args.observation_description or "",
        }
    return UPDATE.set_delivery(
        args.root, update_id=args.id, state=args.state,
        request_id=args.request_id or "", evidence=args.evidence or "",
        note=args.note or "", quoted_facts=args.quoted_fact or [],
        independent_observation=observation, by=args.by)


def cmd_update_sync(args):
    return UPDATE.sync_from_bridge(args.root, update_id=args.id)


# ── lease / queue ───────────────────────────────────────────────────────────
def cmd_lease_status(args):
    return STORE.lease_status(args.root, args.profile, args.tab_id)


def _configured_identity(root: str) -> tuple[tuple[str, str], str]:
    config = PROGRESS.load_config(root)
    identity = (str(config.get("dot_id") or ""), str(config.get("chat_id") or ""))
    return identity, str(config.get("profile") or "google-chrome")


def cmd_lease_acquire(args):
    """获取浏览器租约；工作区已绑定会话时同时取整机会话锁（v10.2）。

    浏览器租约只写在本工作区目录里，另一个工作区看不到；整机锁保证“同一个
    Dot 会话在同一时刻只有一个工作区在写”。未绑定会话的工作区只取本地租约
    （没有会话身份可加锁），并在回执里明确说明。
    """
    identity, profile = _configured_identity(args.root)
    lock = None
    if identity[0] and identity[1]:
        lock = SESSION.acquire_session_lock(
            identity, profile, workspace=args.workspace, holder=args.holder,
            purpose=args.purpose or "lease-acquire",
            ttl_s=max(float(args.ttl), 0.0), write=bool(args.write),
            break_stale_write=bool(args.break_stale_write),
            old_executor_confirmed_stopped=bool(
                args.old_executor_confirmed_stopped))
    try:
        lease = STORE.acquire_lease(
            args.root, args.profile, args.tab_id, args.holder, args.purpose,
            ttl_s=args.ttl, write=args.write,
            break_stale_write=args.break_stale_write,
            old_executor_confirmed_stopped=args.old_executor_confirmed_stopped)
    except Exception:
        if lock:
            SESSION.release_session_lock(identity, profile, holder=args.holder)
        raise
    return dict(lease, session_lock=lock,
                note=("" if lock else
                      "工作区未绑定 Dot 会话身份，只取本地浏览器租约"))


def cmd_lease_heartbeat(args):
    return STORE.heartbeat_lease(
        args.root, args.profile, args.tab_id, args.holder, ttl_s=args.ttl,
        write_in_flight=(True if args.write else None))


def cmd_lease_release(args):
    released = STORE.release_lease(args.root, args.profile, args.tab_id,
                                   args.holder)
    identity, profile = _configured_identity(args.root)
    lock = {"released": False, "reason": "no_session_identity"}
    if identity[0] and identity[1]:
        try:
            lock = SESSION.release_session_lock(identity, profile,
                                                holder=args.holder)
        except STORE.DotError as exc:
            lock = {"released": False, "reason": str(exc)}
    return {"lease": released, "session_lock": lock}


def cmd_session_lock_status(args):
    """只读查看整机会话锁（默认取本工作区绑定的会话身份）。"""
    identity = (args.dot_id or "", args.chat_id or "")
    profile = args.profile or ""
    if not identity[0] or not identity[1]:
        configured, configured_profile = _configured_identity(args.root)
        identity = identity if identity[0] and identity[1] else configured
        profile = profile or configured_profile
    if not identity[0] or not identity[1]:
        raise STORE.DotError(
            "会话锁需要 dot_id 与 chat_id：先在当前工作区绑定会话，"
            "或用 --dot-id/--chat-id 显式给出")
    return SESSION.read_session_lock(identity, profile)


def cmd_session_lock_acquire(args):
    identity, profile = _configured_identity(args.root)
    if args.dot_id or args.chat_id:
        identity = (args.dot_id or "", args.chat_id or "")
    return SESSION.acquire_session_lock(
        identity, args.profile or profile, workspace=args.workspace,
        holder=args.holder, task_id=args.task_id or "",
        request_id=args.request_id or "", purpose=args.purpose or "",
        ttl_s=args.ttl, write=not args.read_only,
        break_stale_write=bool(args.break_stale_write),
        old_executor_confirmed_stopped=bool(
            args.old_executor_confirmed_stopped))


def cmd_session_lock_release(args):
    identity, profile = _configured_identity(args.root)
    if args.dot_id or args.chat_id:
        identity = (args.dot_id or "", args.chat_id or "")
    return SESSION.release_session_lock(identity, args.profile or profile,
                                        holder=args.holder)


def cmd_queue_add(args):
    return STORE.queue_add(
        args.root, kind=args.kind, ref=args.ref, priority=args.priority,
        profile=args.profile or "", tab_id=args.tab_id or "",
        not_before=args.not_before, note=args.note or "")


def cmd_queue_next(args):
    return STORE.queue_next(args.root, profile=args.profile or "",
                            tab_id=args.tab_id or "")


def cmd_queue_update(args):
    return STORE.queue_update(args.root, args.id, args.status,
                              note=args.note or "")


def cmd_queue_list(args):
    queue = STORE.load_json(STORE.queue_path(args.root), {"items": []})
    return queue


# ── status / doctor ─────────────────────────────────────────────────────────
def cmd_status(args):
    root = args.root
    bridge_rows = BRIDGE.list_requests(root, limit=1000)
    bridge_counts: dict[str, int] = {}
    for item in bridge_rows:
        state = item.get("state") or "UNKNOWN"
        bridge_counts[state] = bridge_counts.get(state, 0) + 1
    update_rows = UPDATE.list_updates(root, limit=1000)
    update_counts: dict[str, int] = {}
    for item in update_rows:
        state = item.get("delivery_state") or "UNKNOWN"
        update_counts[state] = update_counts.get(state, 0) + 1
    return {
        "root": root,
        "registry": REG.status(root),
        "activity": OBS.due(root),
        "bridge": {"counts": bridge_counts, "total": len(bridge_rows)},
        "dispatch": {"mode": DISPATCH.load_policy(root).get("mode")},
        "updates": {"counts": update_counts, "total": len(update_rows)},
        "queue": STORE.queue_next(root, profile="", tab_id=""),
    }


def cmd_doctor(args):
    root = args.root
    checks = []

    def check(name: str, ok: bool, detail: str):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    check("fcntl", STORE.fcntl is not None,
          "浏览器操作租约可用" if STORE.fcntl is not None
          else "缺少 fcntl，浏览器写操作必须失败关闭")
    check("root", os.path.isdir(root), root)
    # 缺失文件必须按“无此文件”处理：`load_json(path, None)` 对缺失返回 `{}`，
    # 曾让全新工作区稳定出现两条假失败（v10.2）。
    legacy = STORE.load_optional_json(REG.legacy_path(root))
    v2 = STORE.load_optional_json(REG.registry_path(root))
    check("legacy-v1", legacy is None or legacy.get("schema") == REG.LEGACY_SCHEMA,
          "无 v1 或 schema 正确"
          if legacy is None or legacy.get("schema") == REG.LEGACY_SCHEMA
          else f"v1 schema 不合法：{legacy.get('schema')}")
    check("registry-v2", v2 is None or v2.get("schema") == REG.SCHEMA,
          "无 v2 或 schema 正确"
          if v2 is None or v2.get("schema") == REG.SCHEMA
          else f"v2 schema 不合法：{v2.get('schema')}")
    identity = PROGRESS.config_identity(root)
    complete = bool(identity["dot_id"] and identity["chat_id"]
                    and identity["tab_id"])
    check("identity", complete,
          "身份与受控标签齐全" if complete
          else "缺少 dot_id/chat_id/tab_id：先 discover 再 bind-session --confirm")
    trip = SESSION.round_trip(
        root, (identity["dot_id"].lower(), identity["chat_id"].lower()))
    check("round-trip", bool(trip["verified"]),
          f"已有已接受的真实往返：{trip.get('request_id')}" if trip["verified"]
          else "还没有该会话已接受的真实往返：连接只能算 local-precheck")
    in_flight = [item.get("request_id") for item in BRIDGE.list_requests(root)
                 if item.get("write_in_flight")]
    check("write_in_flight", not in_flight,
          "无未结束的在途写" if not in_flight
          else f"仍有在途写：{in_flight}")
    pending = (STORE.queue_next(root, profile="", tab_id="") or {}).get("pending")
    check("queue", True, f"pending={pending}（待执行队列项属正常状态）")
    return {
        "root": root,
        "checks": checks,
        "ok": all(item["ok"] for item in checks),
        "note": "doctor 只读；不修改注册表、请求或队列",
    }


# ── progress：Dot 驱动的持续推进循环 ───────────────────────────────────────
def cmd_progress_init(args):
    return PROGRESS.progress_init(
        args.root, state_path=args.state,
        responsibility_id=args.responsibility or "",
        dot_id=args.dot_id or "", chat_id=args.chat_id or "",
        display_name=args.display_name or "", profile=args.profile,
        tab_id=args.tab_id or "",
        created_branches=args.created_branch or [])


def cmd_progress_advance(args):
    return PROGRESS.progress_advance(
        args.root, state_path=args.state, foreground=args.foreground,
        source=args.source, note=args.note or "")


def cmd_progress_guidance(args):
    return PROGRESS.progress_guidance(
        args.root, state_path=args.state, request_id=args.request_id,
        decision=args.decision, rationale=args.rationale,
        evidence_refs=args.evidence_ref or [], field_note=args.field_note or "",
        confirm_stale=bool(getattr(args, "confirm_stale", False)))


def cmd_progress_round(args):
    return PROGRESS.progress_round(
        args.root, state_path=args.state, summary=args.summary,
        facts=args.fact or [], solved=args.solved or [],
        unresolved=args.unresolved or [],
        user_decisions=args.user_decision or [],
        follow_up=args.follow_up or [], evidence_refs=args.evidence_ref or [],
        changed_files=args.changed_file or [],
        build_update=not args.no_update)


def cmd_progress_post_pass(args):
    return PROGRESS.progress_post_pass(
        args.root, state_path=args.state, request_id=args.request_id)


def cmd_progress_post_pass_foreground(args):
    return PROGRESS.progress_post_pass_skip_foreground(
        args.root, state_path=args.state)


def cmd_progress_post_pass_skip(args):
    return PROGRESS.progress_post_pass_skip(
        args.root, state_path=args.state, reason=args.reason)


def cmd_progress_business_auth(args):
    return PROGRESS.progress_business_auth(
        args.root, state_path=args.state, decision_id=args.decision_id or "",
        scope=args.scope or "POST_PASS_REVIEW", note=args.note or "")


def cmd_progress_review_extra(args):
    return PROGRESS.progress_review_extra(
        args.root, state_path=args.state, state_file=args.state_file,
        label=args.label or "", workspace=args.workspace or "")


def cmd_progress_adjudicate(args):
    return PROGRESS.progress_adjudicate(
        args.root, state_path=args.state, item_id=args.item,
        verdict=args.verdict, rationale=args.rationale,
        evidence_refs=args.evidence_ref or [], criterion_id=args.criterion or "",
        field_note=args.field_note or "")


def cmd_progress_delivery(args):
    return PROGRESS.progress_delivery(
        args.root, state_path=args.state, workspace=args.workspace or "")


def cmd_progress_deliver(args):
    return PROGRESS.progress_deliver(
        args.root, state_path=args.state, commit=bool(args.commit),
        push=bool(args.push), authorized_by=args.authorized_by or "",
        authorization_note=args.authorization_note or "",
        repo=args.repo or "", branch=args.branch or "",
        scope=args.scope or "", message=args.message or "",
        workspace=args.workspace or "",
        confirm_protection_change=bool(
            getattr(args, "confirm_protection_change", False)))


def cmd_progress_continuation(args):
    conditions = []
    for raw in args.new_condition or []:
        parts = str(raw).split("|", 1)
        if len(parts) == 2 and parts[0].strip():
            conditions.append({"criterion_id": parts[0].strip(),
                               "description": parts[1].strip()})
        else:
            conditions.append({"criterion_id": "", "description": str(raw)})
    return PROGRESS.progress_continuation(
        args.root, state_path=args.state, objective=args.objective or "",
        unverified=args.unverified or [], new_conditions=conditions,
        inherited_evidence=args.inherited_evidence or [],
        authorization_scope=args.authorization_scope or "",
        new_task_id=args.new_task_id or "", create=args.create)


def cmd_progress_status(args):
    return PROGRESS.progress_status(args.root, state_path=args.state)


# ── v9.28：自动接管配置、活动账本、Dispatcher 与交付步骤机 ──────────────────
def cmd_configure(args):
    root = args.root
    return PROGRESS.configure(
        root, dot_id=args.dot_id or "", chat_id=args.chat_id or "",
        display_name=args.display_name or "", profile=args.profile,
        tab_id=args.tab_id or "",
        auto_loop=not bool(args.no_auto_loop),
        auto_send=bool(args.auto_send), note=args.note or "")


def cmd_config_show(args):
    root = args.root
    return {"config": PROGRESS.load_config(root),
            "identity": PROGRESS.config_identity(root)}


def cmd_activity(args):
    root = args.root
    if args.summary:
        return EVENTS.summary(root, task_id=args.task_id)
    return {"events": EVENTS.list_events(
        root, task_id=args.task_id or "",
        responsibility_id=args.responsibility_id or "",
        event_type=args.event_type or "", limit=args.limit)}


def cmd_progress_dispatch(args):
    return PROGRESS.progress_dispatch(
        args.root, workspace=args.workspace, foreground=bool(args.foreground),
        limit=args.limit, task_ids=args.task_id or [])


def _acceptance(args) -> dict:
    return {
        "verification_digest": args.verification_digest or "",
        "git_head": args.head or "",
        "git_branch": args.branch or "",
        "files_digest": args.files_digest or "",
    } if any((args.verification_digest, args.head, args.branch,
              args.files_digest)) else {}


def cmd_delivery_plan(args):
    return DELIVERY.plan(
        args.root, task_id=args.task_id, workspace=args.workspace,
        repo=args.repo, target_branch=args.target_branch,
        feature_branch=args.feature_branch, remote=args.remote,
        files=args.file or [], candidate=_acceptance(args),
        host=args.host)


def cmd_delivery_authorize(args):
    return DELIVERY.authorize(args.root, task_id=args.task_id,
                              action=args.action, by=args.by, note=args.note)


def cmd_delivery_step(args):
    return DELIVERY.execute(
        args.root, task_id=args.task_id, step=args.step,
        adapter=DELIVERY.GitCliAdapter(), acceptance=_acceptance(args) or None,
        pr_number=args.pr, merge_method=args.merge_method,
        workspace=args.workspace or "")


def cmd_delivery_status(args):
    return DELIVERY.status(args.root, task_id=args.task_id)


def cmd_delivery_post(args):
    return DELIVERY.execute_post_delivery(
        args.root, task_id=args.task_id, step=args.step,
        adapter=DELIVERY.GitCliAdapter(), acceptance=_acceptance(args) or None,
        reason=args.reason or "")


def cmd_delivery_report(args):
    package = DELIVERY.build_package(args.root, task_id=args.task_id)
    return {"package": package, "report": DELIVERY.render_report(package)}


# ── parser ──────────────────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Copilot Dot 协作层 CLI（本地治理，不操作浏览器）")
    parser.add_argument("--root", default=None,
                        help="工作区根目录（默认自动发现）")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, func, help_text):
        item = sub.add_parser(name, help=help_text)
        item.set_defaults(func=func)
        return item

    p = add("attach", cmd_attach,
            "本地连接预检：身份、会话缓存、活动请求（读 config 与本地目录，"
            "只写会话缓存；不操作浏览器、不调用模型、不触发认知）")
    p.add_argument("--workspace", default="")
    p.add_argument("--task-id", default="")
    p.add_argument("--state", default="",
                   help="任务状态文件（默认按 --task-id 在工作区下查找）")
    p.add_argument("--limit", type=int, default=200)
    p.add_argument("--max-active", type=int, default=5)
    p.add_argument("--tabs-file", default="",
                   help="可选：主 Agent 只读观测到的标签列表；给出时先做确定性"
                        "重连（唯一匹配才改写 config.tab_id）")
    p.add_argument("--tabs-json", default="", help="同上，内联 JSON")

    p = add("reconnect", cmd_reconnect,
            "会话级自动重连：按观测标签的 URL 会话身份唯一匹配后改写 "
            "config.tab_id；0 个/>1 个匹配只报告、不猜测（不操作浏览器）")
    p.add_argument("--tabs-file", default="",
                   help="主 Agent 只读观测到的标签列表 JSON 文件")
    p.add_argument("--tabs-json", default="",
                   help="同上，内联 JSON（[{tab_id,url}] 或 {tabs:[...]}）")
    p.add_argument("--dry-run", action="store_true",
                   help="只给判定结果，不改写 config.json")
    p.add_argument("--reason", default="")

    p = add("discover", cmd_discover,
            "只读发现观测到的 Dot 会话：身份、标签、占用与可绑定状态")
    p.add_argument("--tabs-file", default="")
    p.add_argument("--tabs-json", default="")
    p.add_argument("--peer-workspace", action="append", default=[],
                   help="对端工作区（可重复），用于识别跨工作区占用")

    p = add("tab-plan", cmd_tab_plan,
            "浏览器动作前的确定性计划（v10.3）：复用已绑定标签 > 重绑唯一匹配 > "
            "仅当会话不存在才允许新建；不操作浏览器、不改状态")
    p.add_argument("--tabs-file", default="")
    p.add_argument("--tabs-json", default="")

    p = add("bind-session", cmd_bind_session,
            "显式绑定工作区/任务到单个已观测 Dot 会话（唯一匹配 + 冲突拒绝）")
    p.add_argument("--tabs-file", default="")
    p.add_argument("--tabs-json", default="")
    p.add_argument("--tab-id", default="",
                   help="要保持的受控标签；同一会话多标签时必须显式指定")
    p.add_argument("--select", default="",
                   help="dot_id / chat_id / <dot_id>~<chat_id> / 1 起序号")
    p.add_argument("--task-id", default="",
                   help="可选：同时登记任务级归属 bindings/<task_id>.json")
    p.add_argument("--profile", default="")
    p.add_argument("--note", default="")
    p.add_argument("--peer-workspace", action="append", default=[])
    p.add_argument("--rebind", action="store_true",
                   help="工作区或任务已绑定另一个会话时，显式换绑")
    p.add_argument("--confirm", action="store_true",
                   help="确认写入；缺少时只做校验并拒绝写入")

    p = add("verify", cmd_verify,
            "核验连接：身份、标签观测、占用冲突、任务归属与真实往返")
    p.add_argument("--tabs-file", default="")
    p.add_argument("--tabs-json", default="")
    p.add_argument("--task-id", default="")
    p.add_argument("--peer-workspace", action="append", default=[])

    p = add("registry-init", cmd_registry_init, "只读迁移 v1 注册表到 v2")
    p = add("registry-create", cmd_registry_create, "新建长期责任")
    p.add_argument("--objective", required=True)
    p.add_argument("--dot-id", default="")
    p.add_argument("--chat-id", default="")
    p.add_argument("--scope")
    p.add_argument("--allowed-source", action="append")
    p.add_argument("--deliverable", action="append")
    p.add_argument("--trigger", action="append")
    p.add_argument("--decision-gate", action="append")
    p.add_argument("--cadence-mode", choices=("manual", "hourly", "daily"))
    p.add_argument("--interval-s", type=int)
    p.add_argument("--id", default="")
    p.add_argument("--state", default="PROPOSED",
                   choices=REG.RESPONSIBILITY_STATES)
    p.add_argument("--next-review-at")
    p.add_argument("--evidence-ref", action="append")
    p.add_argument("--by", default="zcode")
    p.add_argument("--note", default="")

    p = add("registry-list", cmd_registry_list, "列出责任")
    p.add_argument("--state", default="")
    p.add_argument("--active-only", action="store_true")

    p = add("registry-show", cmd_registry_show, "查看责任")
    p.add_argument("--id", required=True)

    p = add("registry-update", cmd_registry_update, "更新责任定义")
    p.add_argument("--id", required=True)
    p.add_argument("--objective")
    p.add_argument("--scope")
    p.add_argument("--allowed-source", action="append")
    p.add_argument("--deliverable", action="append")
    p.add_argument("--trigger", action="append")
    p.add_argument("--decision-gate", action="append")
    p.add_argument("--unresolved-item", action="append")
    p.add_argument("--evidence-ref", action="append")
    p.add_argument("--cadence-mode", choices=("manual", "hourly", "daily"))
    p.add_argument("--interval-s", type=int)
    p.add_argument("--next-review-at")
    p.add_argument("--by", default="zcode")
    p.add_argument("--note", default="")

    p = add("registry-transition", cmd_registry_transition, "责任生命周期操作")
    p.add_argument("--id", required=True)
    p.add_argument("--op", required=True,
                   choices=("assign", "activate", "wait", "update_ready",
                            "pause", "resume", "complete", "cancel",
                            "mark_unknown"))
    p.add_argument("--close-reason", default="")
    p.add_argument("--next-review-at")
    p.add_argument("--by", default="zcode")
    p.add_argument("--note", default="")

    add("registry-reconcile", cmd_registry_reconcile, "只读比较三层状态")
    add("registry-status", cmd_registry_status, "注册表统计")

    add("observe-due", cmd_observe_due, "查看到期 Activity")
    p = add("observe-request", cmd_observe_request, "生成只读 Activity 请求")
    p.add_argument("--dot-id", required=True)
    p.add_argument("--chat-id", required=True)
    p.add_argument("--display-name", default="")
    p.add_argument("--profile", default="google-chrome")
    p.add_argument("--tab-id", required=True)
    p.add_argument("--responsibility", action="append")
    p.add_argument("--reason", default="due")
    p.add_argument("--priority", default="activity",
                   choices=STORE.QUEUE_PRIORITIES)
    p.add_argument("--explicit-refresh", action="store_true")

    p = add("observe-ingest", cmd_observe_ingest, "吸收 Activity 结果文件")
    p.add_argument("--result-file", required=True)
    p = add("observe-list", cmd_observe_list, "列出观察")
    p.add_argument("--dot-id", default="")
    p.add_argument("--limit", type=int, default=100)
    p = add("observe-notifications", cmd_observe_notifications, "列出通知")
    p.add_argument("--level", default="")
    p.add_argument("--limit", type=int, default=100)
    add("observe-checkpoint", cmd_observe_checkpoint, "查看同步断点")

    def _prepare_args(target):
        target.add_argument("--kind", required=True, choices=BRIDGE.REQUEST_KINDS)
        target.add_argument("--dot-id", required=True)
        target.add_argument("--chat-id", required=True)
        target.add_argument("--display-name", default="")
        target.add_argument("--profile", default="google-chrome")
        target.add_argument("--tab-id", required=True)
        target.add_argument("--message", default="")
        target.add_argument("--message-file", default="")
        target.add_argument("--responsibility", default="")
        target.add_argument("--task-id", default="")
        target.add_argument("--update-id", default="")
        target.add_argument("--policy", default="",
                       choices=("", "foreground-authorized", "background-draft-only",
                                "background-authorized"))
        target.add_argument("--background", action="store_true",
                       help="无前台授权；只生成草稿")
        target.add_argument("--priority", default="decision",
                       choices=STORE.QUEUE_PRIORITIES)
        target.add_argument("--timeout", type=float, default=180)
        target.add_argument("--stability-window", type=float, default=30)
        target.add_argument("--min-reads", type=int, default=3)
        target.add_argument("--min-reply-chars", type=int, default=0)
        target.add_argument("--section", action="append",
                       help="回复必须包含的章节标题（可重复）")
        target.add_argument("--end-marker", default="")
        target.add_argument("--request-id", default="")
        target.add_argument("--dedupe-key", default="",
                       help="稳定业务键：同一键（含终态请求）只允许一个请求")
        target.add_argument("--permit-ttl", type=float, default=0,
                       help="单次发送许可有效期（秒）；0 表示不过期")
        target.add_argument("--business-quote", default="",
                       help="用户业务授权原文（与 --business-source 一起使用）")
        target.add_argument("--business-source", default="",
                       help="业务授权来源（user-decision/user-message/task-contract）")
        target.add_argument("--business-decision-id", default="")
        target.add_argument("--ref", action="append")


    _prepare_args(add("bridge-prepare", cmd_bridge_prepare,
                    "创建不可变请求信封"))
    _prepare_args(add("bridge-open", cmd_bridge_open,
                    "创建信封并给出发送前核对清单（不消耗许可）"))
    p = add("bridge-show", cmd_bridge_show, "查看请求")
    p.add_argument("--id", required=True)
    p = add("bridge-list", cmd_bridge_list,
            "列出请求（默认紧凑摘要，不打印正文）")
    p.add_argument("--state", default="")
    p.add_argument("--limit", type=int, default=200)
    p.add_argument("--full", action="store_true",
                   help="输出完整请求信封（含正文；v9 的默认行为）")

    p = add("bridge-permit", cmd_bridge_permit, "点击前消耗单次发送许可")
    p.add_argument("--id", required=True)
    p.add_argument("--holder", required=True)
    p = add("bridge-authorize", cmd_bridge_authorize,
            "复核后台发送授权（不发送）")
    p.add_argument("--id", required=True)
    p = add("bridge-clear-write", cmd_bridge_clear_write, "结束在途写标记")
    p.add_argument("--id", required=True)
    p.add_argument("--holder", required=True)
    p.add_argument("--note", default="")

    p = add("bridge-ingest", cmd_bridge_ingest,
            "吸收执行结果信封（--result-file 可重复，按给出顺序逐个校验）")
    p.add_argument("--result-file", action="append", default=[],
                   help="结果信封路径；重复给出时按顺序吸收，任一被拒即停")
    p.add_argument("--result-json", default="")

    p = add("bridge-rebind", cmd_bridge_rebind,
            "在途请求换标签重绑：只换定位器，不改状态/许可/身份、不重发")
    p.add_argument("--id", required=True)
    p.add_argument("--tab-id", required=True)
    p.add_argument("--observed-url", required=True,
                   help="新标签 URL；必须解析出与信封相同的 dot_id/chat_id")
    p.add_argument("--profile", default="")
    p.add_argument("--reason", default="")
    p.add_argument("--by", default="agent")

    p = add("bridge-reconcile", cmd_bridge_reconcile,
            "SEND_UNKNOWN 只读对账（永不重发）")
    p.add_argument("--id", required=True)
    p.add_argument("--verdict", required=True,
                   choices=("conversation_found", "not_found",
                            "ambiguous"))
    p.add_argument("--evidence", default="")
    p.add_argument("--message-sha256", default="")
    p.add_argument("--unique", action="store_true")
    p.add_argument("--submitted", action="store_true")
    p.add_argument("--observed-text", default="",
                   help="会话原文文件路径（证明“那条消息就是本信封”）")
    p.add_argument("--reply-path", default="", help="对账时发现的回复文件")
    p.add_argument("--reply-json", default="", help="对账时发现的回复元数据 JSON")
    p.add_argument("--note", default="")

    p = add("bridge-record", cmd_bridge_record, "RECEIVED 入账")
    p.add_argument("--id", required=True)
    p.add_argument("--disposition", required=True,
                   choices=("accepted", "rejected", "tracking", "continue"))
    p.add_argument("--next-review-at", default="")
    p.add_argument("--note", default="")
    p = add("bridge-close", cmd_bridge_close,
            "RECEIVED 入账并关闭（record + dispose 一次完成）")
    p.add_argument("--id", required=True)
    p.add_argument("--disposition", required=True,
                   choices=("accepted", "rejected", "tracking", "continue"))
    p.add_argument("--next-review-at", default="")
    p.add_argument("--note", default="")
    p = add("bridge-dispose", cmd_bridge_dispose, "关闭已入账请求")
    p.add_argument("--id", required=True)
    p.add_argument("--disposition", required=True,
                   choices=("accepted", "rejected", "tracking", "continue"))
    p.add_argument("--note", default="")

    p = add("bridge-pause", cmd_bridge_pause, "暂停请求")
    p.add_argument("--id", required=True)
    p.add_argument("--note", default="")
    p.add_argument("--reason-code", default="")
    p = add("bridge-resume", cmd_bridge_resume,
            "恢复请求（已消费许可只能回 SEND_UNKNOWN；永不恢复发送）")
    p.add_argument("--id", required=True)
    p.add_argument("--note", default="")
    p.add_argument("--no-send-evidence", action="store_true")
    p.add_argument("--target-reconfirmed", action="store_true")

    p = add("bridge-reissue", cmd_bridge_reissue,
            "重新签发单次许可（接受重复风险，恢复同一逻辑交接）")
    p.add_argument("--id", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--holder", default="")
    p.add_argument("--permit-ttl", type=float, default=0)
    p.add_argument("--accept-redelivery-risk", action="store_true")
    p.add_argument("--target-reconfirmed", action="store_true")

    p = add("bridge-supersede", cmd_bridge_supersede,
            "关闭未发送、不再使用的信封为 superseded")
    p.add_argument("--id", required=True)
    p.add_argument("--reason", required=True)

    p = add("bridge-succeed", cmd_bridge_succeed,
            "PAUSED 且从未发送：创建带新许可的后续信封（旧信封 superseded）")
    p.add_argument("--id", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--no-send-evidence", action="store_true")
    p.add_argument("--target-reconfirmed", action="store_true")
    p.add_argument("--profile", default="")
    p.add_argument("--tab-id", default="")
    p.add_argument("--holder", default="")

    p = add("bridge-authorize-business", cmd_bridge_authorize_business,
            "给既有 PREPARED 信封补登用户业务授权（仍不发送）")
    p.add_argument("--id", required=True)
    p.add_argument("--source", required=True,
                   choices=("user-decision", "user-message", "task-contract",
                            "user-intent"))
    p.add_argument("--quote", required=True)
    p.add_argument("--decision-id", default="")
    p.add_argument("--authorized-at", default="")

    p = add("dispatch-decide", cmd_dispatch_decide, "判断是否调用 Dot")
    p.add_argument("--task-id", required=True)
    p.add_argument("--task-kind", default="")
    p.add_argument("--risk", default="medium")
    p.add_argument("--complexity", default="")
    p.add_argument("--purpose", default="consult")
    p.add_argument("--text", default="")
    p.add_argument("--text-file", default="")
    p.add_argument("--background", action="store_true")
    p.add_argument("--explicit", action="store_true",
                   help="用户明确要求调用 Dot")
    p.add_argument("--responsibility", default="")
    p.add_argument("--context-ref", action="append")
    p.add_argument("--mode", choices=DISPATCH.MODES)

    p = add("dispatch-mode", cmd_dispatch_mode, "设置 OFF/EXPLICIT/AUTO")
    p.add_argument("--mode", required=True, choices=DISPATCH.MODES)
    p.add_argument("--by", default="user")
    p.add_argument("--note", default="")

    p = add("dispatch-records", cmd_dispatch_records, "列出调度记录")
    p.add_argument("--limit", type=int, default=100)

    p = add("dispatch-authorize-background", cmd_dispatch_authorize,
            "登记后台发送授权（责任+载荷+有效期）")
    p.add_argument("--responsibility", required=True)
    p.add_argument("--dot-id", required=True)
    p.add_argument("--chat-id", required=True)
    p.add_argument("--payload-sha256", required=True)
    p.add_argument("--expires-at", required=True)
    p.add_argument("--by", default="user")
    p.add_argument("--note", default="")

    p = add("dispatch-revoke-background", cmd_dispatch_revoke,
            "撤销后台发送授权")
    p.add_argument("--id", required=True)
    p.add_argument("--by", default="user")
    p.add_argument("--note", default="")

    p = add("dispatch-check-background", cmd_dispatch_check,
            "复核后台发送授权")
    p.add_argument("--responsibility", required=True)
    p.add_argument("--dot-id", required=True)
    p.add_argument("--chat-id", required=True)
    p.add_argument("--payload-sha256", required=True)

    p = add("update-build", cmd_update_build, "生成只含已验证事实的 UPDATE")
    p.add_argument("--task-id", required=True)
    p.add_argument("--project", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--responsibility", default="")
    p.add_argument("--dot-id", required=True)
    p.add_argument("--chat-id", required=True)
    p.add_argument("--objective", default="")
    p.add_argument("--task-state", default="")
    p.add_argument("--fact", action="append")
    p.add_argument("--facts-file", default="")
    p.add_argument("--solved", action="append")
    p.add_argument("--unresolved", action="append")
    p.add_argument("--user-decision", action="append")
    p.add_argument("--follow-up", action="append")
    p.add_argument("--evidence-ref", action="append")
    p.add_argument("--id", default="")

    p = add("update-show", cmd_update_show, "查看 UPDATE")
    p.add_argument("--id", required=True)
    p = add("update-list", cmd_update_list, "列出 UPDATE")
    p.add_argument("--limit", type=int, default=100)

    p = add("update-delivery", cmd_update_delivery, "推进投递状态")
    p.add_argument("--id", required=True)
    p.add_argument("--state", required=True, choices=UPDATE.DELIVERY_STATES)
    p.add_argument("--request-id", default="")
    p.add_argument("--evidence", default="")
    p.add_argument("--note", default="")
    p.add_argument("--quoted-fact", action="append")
    p.add_argument("--observation-reference", default="")
    p.add_argument("--observation-description", default="")
    p.add_argument("--by", default="copilot")

    p = add("update-sync", cmd_update_sync, "从 Bridge 同步 SENT/RECEIVED")
    p.add_argument("--id", required=True)

    p = add("lease-status", cmd_lease_status, "查看浏览器租约")
    p.add_argument("--profile", required=True)
    p.add_argument("--tab-id", required=True)
    p = add("lease-acquire", cmd_lease_acquire, "获取/续租浏览器租约")
    p.add_argument("--profile", required=True)
    p.add_argument("--tab-id", required=True)
    p.add_argument("--holder", required=True)
    p.add_argument("--purpose", default="dot-bridge")
    p.add_argument("--ttl", type=float, default=STORE.LEASE_TTL_S)
    p.add_argument("--write", action="store_true")
    p.add_argument("--break-stale-write", action="store_true",
                   help="心跳过期的写租约人工接管（须先核实旧执行者已停止）")
    p.add_argument("--old-executor-confirmed-stopped", action="store_true",
                   help="人工确认旧执行者及其排队动作均已停止（写接管必需）")
    p = add("lease-heartbeat", cmd_lease_heartbeat, "租约心跳")
    p.add_argument("--profile", required=True)
    p.add_argument("--tab-id", required=True)
    p.add_argument("--holder", required=True)
    p.add_argument("--ttl", type=float, default=STORE.LEASE_TTL_S)
    p.add_argument("--write", action="store_true")
    p = add("lease-release", cmd_lease_release, "释放租约")
    p.add_argument("--profile", required=True)
    p.add_argument("--tab-id", required=True)
    p.add_argument("--holder", required=True)

    p = add("session-lock-status", cmd_session_lock_status,
            "查看整机会话锁（跨工作区互斥，只读）")
    p.add_argument("--dot-id", default="")
    p.add_argument("--chat-id", default="")
    p.add_argument("--profile", default="")
    p = add("session-lock-acquire", cmd_session_lock_acquire,
            "获取/续租整机会话锁")
    p.add_argument("--holder", required=True)
    p.add_argument("--dot-id", default="")
    p.add_argument("--chat-id", default="")
    p.add_argument("--profile", default="")
    p.add_argument("--task-id", default="")
    p.add_argument("--request-id", default="")
    p.add_argument("--purpose", default="")
    p.add_argument("--ttl", type=float, default=SESSION.SESSION_LOCK_TTL_S)
    p.add_argument("--read-only", action="store_true",
                   help="只登记读占用；发送前必须取写锁")
    p.add_argument("--break-stale-write", action="store_true")
    p.add_argument("--old-executor-confirmed-stopped", action="store_true")
    p = add("session-lock-release", cmd_session_lock_release,
            "释放整机会话锁")
    p.add_argument("--holder", required=True)
    p.add_argument("--dot-id", default="")
    p.add_argument("--chat-id", default="")
    p.add_argument("--profile", default="")

    p = add("queue-add", cmd_queue_add, "追加队列项")
    p.add_argument("--kind", required=True)
    p.add_argument("--ref", required=True)
    p.add_argument("--priority", default="consult",
                   choices=STORE.QUEUE_PRIORITIES)
    p.add_argument("--profile", default="")
    p.add_argument("--tab-id", default="")
    p.add_argument("--not-before")
    p.add_argument("--note", default="")
    p = add("queue-next", cmd_queue_next, "取下一个可执行项")
    p.add_argument("--profile", default="")
    p.add_argument("--tab-id", default="")
    p = add("queue-update", cmd_queue_update, "更新队列项状态")
    p.add_argument("--id", required=True)
    p.add_argument("--status", required=True)
    p.add_argument("--note", default="")
    add("queue-list", cmd_queue_list, "查看队列")

    p = add("progress-init", cmd_progress_init,
            "为一个任务启用 Dot 推进循环（不发送、不改任务状态）")
    p.add_argument("--state", required=True)
    p.add_argument("--responsibility", default="")
    p.add_argument("--dot-id", required=True)
    p.add_argument("--chat-id", required=True)
    p.add_argument("--display-name", default="")
    p.add_argument("--profile", default="google-chrome")
    p.add_argument("--tab-id", required=True)
    p.add_argument("--created-branch", action="append")

    p = add("progress-advance", cmd_progress_advance,
            "求值并推进：PARTIAL→GUIDANCE 草稿；PASS→POST_PASS_REVIEW")
    p.add_argument("--state", required=True)
    p.add_argument("--foreground", action="store_true",
                   help="前台会话：把草稿标记为可发送（仍不发送）")
    p.add_argument("--source", default="manual", choices=("manual", "drive"))
    p.add_argument("--note", default="")

    p = add("progress-guidance", cmd_progress_guidance,
            "独立校验 GUIDANCE 回复并生成本地 ZCode 下一步任务")
    p.add_argument("--state", required=True)
    p.add_argument("--request-id", required=True)
    p.add_argument("--decision", required=True,
                   choices=("accepted", "modified", "rejected"))
    p.add_argument("--rationale", required=True)
    p.add_argument("--evidence-ref", action="append")
    p.add_argument("--field-note", default="")
    p.add_argument("--confirm-stale", action="store_true",
                   help="确认迟到回复仍适用于当前材料（materials_digest 已变化）")

    p = add("progress-round", cmd_progress_round,
            "记录一轮 ZCode 结果、证据与 UPDATE（不写任务状态）")
    p.add_argument("--state", required=True)
    p.add_argument("--summary", required=True)
    p.add_argument("--fact", action="append")
    p.add_argument("--solved", action="append")
    p.add_argument("--unresolved", action="append")
    p.add_argument("--user-decision", action="append")
    p.add_argument("--follow-up", action="append")
    p.add_argument("--evidence-ref", action="append")
    p.add_argument("--changed-file", action="append")
    p.add_argument("--no-update", action="store_true")

    p = add("progress-post-pass", cmd_progress_post_pass,
            "校验 POST_PASS_REVIEW 回复并记录必须修复/可选优化")
    p.add_argument("--state", required=True)
    p.add_argument("--request-id", required=True)

    p = add("progress-post-pass-foreground", cmd_progress_post_pass_foreground,
            "前台会话：开启 POST_PASS 草稿的前台发送")
    p.add_argument("--state", required=True)

    p = add("progress-post-pass-skip", cmd_progress_post_pass_skip,
            "登记跳过 POST_PASS_REVIEW 的理由（不静默）")
    p.add_argument("--state", required=True)
    p.add_argument("--reason", required=True)

    p = add("progress-business-auth", cmd_progress_business_auth,
            "把任务里既有的用户决定登记为 POST_PASS_REVIEW 业务授权")
    p.add_argument("--state", required=True)
    p.add_argument("--decision-id", default="")
    p.add_argument("--scope", default="POST_PASS_REVIEW")
    p.add_argument("--note", default="")

    p = add("progress-review-extra", cmd_progress_review_extra,
            "登记额外交付物状态，让独立复核核对它的真实 diff/测试证据")
    p.add_argument("--state", required=True)
    p.add_argument("--state-file", required=True)
    p.add_argument("--label", default="")
    p.add_argument("--workspace", default="")

    p = add("progress-adjudicate", cmd_progress_adjudicate,
            "本地裁定 Dot 的必须修复项"
            "（confirmed/out_of_scope/unverified/discharged；"
            "可选优化用 accepted/declined）")
    p.add_argument("--state", required=True)
    p.add_argument("--item", required=True)
    p.add_argument("--verdict", required=True,
                   choices=("confirmed", "out_of_scope", "unverified",
                            "discharged", "accepted", "declined"))
    p.add_argument("--rationale", required=True)
    p.add_argument("--evidence-ref", action="append")
    p.add_argument("--criterion", default="")
    p.add_argument("--field-note", default="")

    p = add("progress-delivery", cmd_progress_delivery,
            "生成 Git 交付建议（commit/push 只生成指令，不执行）")
    p.add_argument("--state", required=True)
    p.add_argument("--workspace", default="")

    p = add("progress-deliver", cmd_progress_deliver,
            "按分别校验的 commit/push 授权执行交付（未授权只返回指令）")
    p.add_argument("--state", required=True)
    p.add_argument("--commit", action="store_true")
    p.add_argument("--push", action="store_true")
    p.add_argument("--authorized-by", default="")
    p.add_argument("--authorization-note", default="")
    p.add_argument("--repo", default="")
    p.add_argument("--branch", default="")
    p.add_argument("--scope", default="")
    p.add_argument("--message", default="")
    p.add_argument("--workspace", default="")
    p.add_argument("--confirm-protection-change", action="store_true",
                   help="用户确认分支保护已变化后才重试上次被保护的推送")

    p = add("progress-status", cmd_progress_status, "查看推进循环状态")
    p.add_argument("--state", required=True)

    p = add("progress-continuation", cmd_progress_continuation,
            "为已收口任务的未完成能力生成 continuation 计划（可选创建新任务）")
    p.add_argument("--state", required=True)
    p.add_argument("--objective", default="")
    p.add_argument("--unverified", action="append")
    p.add_argument("--new-condition", action="append",
                   help="ID|描述 或仅描述")
    p.add_argument("--inherited-evidence", action="append")
    p.add_argument("--authorization-scope", default="")
    p.add_argument("--new-task-id", default="")
    p.add_argument("--create", action="store_true")

    p = add("configure", cmd_configure,
            "登记 Dot 身份与自动接管（用户显式动作；不发送消息）")
    p.add_argument("--workspace", default="",
                   help="工作区根目录；与全局 --root 等价（默认自动发现）")
    p.add_argument("--dot-id", default="")
    p.add_argument("--chat-id", default="")
    p.add_argument("--display-name", default="")
    p.add_argument("--profile", default="google-chrome")
    p.add_argument("--tab-id", default="")
    p.add_argument("--no-auto-loop", action="store_true")
    p.add_argument("--auto-send", action="store_true",
                   help="显式允许后台发送（默认关闭：只生成草稿）")
    p.add_argument("--note", default="")

    p = add("config-show", cmd_config_show, "查看自动接管配置")
    p.add_argument("--workspace", default="")

    p = add("activity", cmd_activity,
            "查看本地活动账本（不是 Dot 页面 Activity）")
    p.add_argument("--workspace", default="")
    p.add_argument("--task-id", default="")
    p.add_argument("--responsibility-id", default="")
    p.add_argument("--event-type", default="", choices=("",) +
                   EVENTS.ACTIVITY_TYPES)
    p.add_argument("--limit", type=int, default=200)
    p.add_argument("--summary", action="store_true")

    p = add("progress-dispatch", cmd_progress_dispatch,
            "Dispatcher 巡检：对启用自动接管的任务求值推进（不发送）")
    p.add_argument("--workspace", required=True)
    p.add_argument("--task-id", action="append")
    p.add_argument("--foreground", action="store_true")
    p.add_argument("--limit", type=int, default=20)

    p = add("delivery-plan", cmd_delivery_plan,
            "冻结 GitHub 交付候选与十二步清单（不执行 Git）")
    p.add_argument("--task-id", required=True)
    p.add_argument("--workspace", required=True)
    p.add_argument("--repo", required=True)
    p.add_argument("--target-branch", required=True)
    p.add_argument("--feature-branch", required=True)
    p.add_argument("--remote", default="origin")
    p.add_argument("--host", default="github")
    p.add_argument("--file", action="append")
    p.add_argument("--verification-digest", default="")
    p.add_argument("--head", default="")
    p.add_argument("--branch", default="")
    p.add_argument("--files-digest", default="")

    p = add("delivery-authorize", cmd_delivery_authorize,
            "逐项登记用户授权（commit/push/pr/merge/delete_branch/release/deploy）")
    p.add_argument("--task-id", required=True)
    p.add_argument("--action", required=True,
                   choices=DELIVERY.AUTHORIZATION_ACTIONS)
    p.add_argument("--by", required=True)
    p.add_argument("--note", required=True)

    p = add("delivery-step", cmd_delivery_step,
            "执行一个交付步骤（未授权停在边界，不绕过）")
    p.add_argument("--task-id", required=True)
    p.add_argument("--step", required=True, choices=DELIVERY.STEPS)
    p.add_argument("--workspace", default="")
    p.add_argument("--pr", default=0)
    p.add_argument("--merge-method", default="squash",
                   choices=("squash", "merge", "rebase"))
    p.add_argument("--verification-digest", default="")
    p.add_argument("--head", default="")
    p.add_argument("--branch", default="")
    p.add_argument("--files-digest", default="")

    p = add("delivery-status", cmd_delivery_status, "查看交付步骤状态")
    p.add_argument("--task-id", required=True)

    p = add("delivery-post", cmd_delivery_post,
            "十二步之后的 Release/Deploy 扩展（逐项授权，未授权即停）")
    p.add_argument("--task-id", required=True)
    p.add_argument("--step", required=True, choices=DELIVERY.EXTENSION_STEPS)
    p.add_argument("--reason", default="")
    p.add_argument("--verification-digest", default="")
    p.add_argument("--head", default="")
    p.add_argument("--branch", default="")
    p.add_argument("--files-digest", default="")

    p = add("delivery-report", cmd_delivery_report,
            "生成最终交付报告与交付包（含 ChatGPT 回传能力实测结论）")
    p.add_argument("--task-id", required=True)

    add("status", cmd_status, "汇总本地状态")
    add("doctor", cmd_doctor, "只读自检")
    return parser


def _resolve_scope(args) -> tuple[str, str]:
    """把 `--root` 与 `--workspace` 收敛成同一工作区（v10.2）。

    v10.1 之前，`--root` 只在 main 里转成 `.dot` 根，而 `attach`/`configure`/
    `config-show`/`activity` 又各自用 `--workspace`（缺省空串）重新解析，导致
    `--root <A>` 被静默丢弃、实际按 cwd 读写另一个工作区。这里统一解析一次：
    两者都给出时必须指向同一目录，否则明确拒绝，避免跨工作区误绑。
    """
    workspace = str(getattr(args, "workspace", "") or "").strip()
    root = str(getattr(args, "root", "") or "").strip()

    def norm(path: str) -> str:
        return os.path.abspath(os.path.expanduser(path))

    if workspace and root and norm(workspace) != norm(root):
        raise STORE.DotError(
            f"--workspace 与 --root 指向不同工作区（{norm(workspace)} != "
            f"{norm(root)}）；一次调用只能绑定一个工作区")
    chosen = norm(workspace or root) if (workspace or root) else \
        STORE.workspace_root(None)
    return STORE.dot_root(chosen), chosen


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # 模块统一以 `.copilot-tasks/.dot` 为根；CLI 接收工作区根目录。
    try:
        args.root, args.workspace = _resolve_scope(args)
    except STORE.DotError as exc:
        _emit({"ok": False, "error": str(exc)})
        return 2
    try:
        payload = args.func(args)
    except STORE.DotNeedsUser as exc:
        _emit({"ok": False, "needs_user": str(exc)})
        return 3
    except STORE.DotConflict as exc:
        _emit({"ok": False, "conflict": str(exc)})
        return 4
    except STORE.DotError as exc:
        _emit({"ok": False, "error": str(exc)})
        return 2
    if payload is None:
        payload = {"ok": True}
    if isinstance(payload, dict) and "ok" not in payload:
        payload = {"ok": True, **payload}
    _emit(payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
