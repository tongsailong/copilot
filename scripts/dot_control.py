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

import dot_bridge as BRIDGE
import dot_delivery as DELIVERY
import dot_dispatch as DISPATCH
import dot_events as EVENTS
import dot_observer as OBS
import dot_progress as PROGRESS
import dot_registry as REG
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


def cmd_bridge_list(args):
    return {"requests": BRIDGE.list_requests(
        args.root, state=args.state or "", limit=args.limit)}


def cmd_bridge_permit(args):
    return BRIDGE.consume_permit(args.root, args.id, args.holder)


def cmd_bridge_clear_write(args):
    return BRIDGE.clear_write(args.root, args.id, args.holder, args.note)


def cmd_bridge_ingest(args):
    if args.result_json:
        try:
            result = json.loads(args.result_json)
        except json.JSONDecodeError as exc:
            raise STORE.DotError(f"--result-json 不是合法 JSON：{exc}") from exc
        return BRIDGE.ingest_result(args.root, result=result)
    if not args.result_file:
        raise STORE.DotError("bridge-ingest 需要 --result-file 或 --result-json")
    return BRIDGE.ingest_result(args.root, result_path=args.result_file)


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


def cmd_lease_acquire(args):
    return STORE.acquire_lease(
        args.root, args.profile, args.tab_id, args.holder, args.purpose,
        ttl_s=args.ttl, write=args.write,
        break_stale_write=args.break_stale_write,
        old_executor_confirmed_stopped=args.old_executor_confirmed_stopped)


def cmd_lease_heartbeat(args):
    return STORE.heartbeat_lease(
        args.root, args.profile, args.tab_id, args.holder, ttl_s=args.ttl,
        write_in_flight=(True if args.write else None))


def cmd_lease_release(args):
    return STORE.release_lease(args.root, args.profile, args.tab_id,
                               args.holder)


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
    legacy = STORE.load_json(REG.legacy_path(root), None)
    v2 = STORE.load_json(REG.registry_path(root), None)
    check("legacy-v1", legacy is None or legacy.get("schema") == REG.LEGACY_SCHEMA,
          "无 v1 或 schema 正确")
    check("registry-v2", v2 is None or v2.get("schema") == REG.SCHEMA,
          "无 v2 或 schema 正确")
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
    root = STORE.dot_root(args.workspace)
    return PROGRESS.configure(
        root, dot_id=args.dot_id or "", chat_id=args.chat_id or "",
        display_name=args.display_name or "", profile=args.profile,
        tab_id=args.tab_id or "",
        auto_loop=not bool(args.no_auto_loop),
        auto_send=bool(args.auto_send), note=args.note or "")


def cmd_config_show(args):
    root = STORE.dot_root(args.workspace)
    return {"config": PROGRESS.load_config(root),
            "identity": PROGRESS.config_identity(root)}


def cmd_activity(args):
    root = STORE.dot_root(args.workspace)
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

    p = add("bridge-prepare", cmd_bridge_prepare, "创建不可变请求信封")
    p.add_argument("--kind", required=True, choices=BRIDGE.REQUEST_KINDS)
    p.add_argument("--dot-id", required=True)
    p.add_argument("--chat-id", required=True)
    p.add_argument("--display-name", default="")
    p.add_argument("--profile", default="google-chrome")
    p.add_argument("--tab-id", required=True)
    p.add_argument("--message", default="")
    p.add_argument("--message-file", default="")
    p.add_argument("--responsibility", default="")
    p.add_argument("--task-id", default="")
    p.add_argument("--update-id", default="")
    p.add_argument("--policy", default="",
                   choices=("", "foreground-authorized", "background-draft-only",
                            "background-authorized"))
    p.add_argument("--background", action="store_true",
                   help="无前台授权；只生成草稿")
    p.add_argument("--priority", default="decision",
                   choices=STORE.QUEUE_PRIORITIES)
    p.add_argument("--timeout", type=float, default=180)
    p.add_argument("--stability-window", type=float, default=30)
    p.add_argument("--min-reads", type=int, default=3)
    p.add_argument("--min-reply-chars", type=int, default=0)
    p.add_argument("--section", action="append",
                   help="回复必须包含的章节标题（可重复）")
    p.add_argument("--end-marker", default="")
    p.add_argument("--request-id", default="")
    p.add_argument("--dedupe-key", default="",
                   help="稳定业务键：同一键（含终态请求）只允许一个请求")
    p.add_argument("--permit-ttl", type=float, default=0,
                   help="单次发送许可有效期（秒）；0 表示不过期")
    p.add_argument("--business-quote", default="",
                   help="用户业务授权原文（与 --business-source 一起使用）")
    p.add_argument("--business-source", default="",
                   help="业务授权来源（user-decision/user-message/task-contract）")
    p.add_argument("--business-decision-id", default="")
    p.add_argument("--ref", action="append")

    p = add("bridge-show", cmd_bridge_show, "查看请求")
    p.add_argument("--id", required=True)
    p = add("bridge-list", cmd_bridge_list, "列出请求")
    p.add_argument("--state", default="")
    p.add_argument("--limit", type=int, default=200)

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

    p = add("bridge-ingest", cmd_bridge_ingest, "吸收执行结果信封")
    p.add_argument("--result-file", default="")
    p.add_argument("--result-json", default="")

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
    p.add_argument("--workspace", required=True)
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
    p.add_argument("--workspace", required=True)

    p = add("activity", cmd_activity,
            "查看本地活动账本（不是 Dot 页面 Activity）")
    p.add_argument("--workspace", required=True)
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


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # 模块统一以 `.copilot-tasks/.dot` 为根；CLI 接收工作区根目录。
    args.root = STORE.dot_root(args.root)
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
