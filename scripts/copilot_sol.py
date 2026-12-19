#!/usr/bin/env python3
"""copilot_sol.py — Copilot Skill 的唯一命令行入口：SOL CONSULT / FINAL REVIEW。

    copilot_sol.py consult  --materials M.md [--question Q] [--candidate C.json]
    copilot_sol.py review   --materials M.md --candidate C.json --criteria original
    copilot_sol.py preflight --materials M.md --candidate C.json [--criteria FILE|original|v113]
    copilot_sol.py criteria [--file CR.json]
    copilot_sol.py evidence [--workspace DIR] [--apk A.apk]
    copilot_sol.py verify   --record R.json [--candidate C.json]
    copilot_sol.py doctor

设计边界：本工具只做“发一次 Copilot 请求 / 校验一次记录 / 计算候选身份”。它不登记
任务、不维护状态机、不调用 Dot、不启动浏览器、不改授权。CONSULT 与 REVIEW 都是
建议与评审，工程执行与技术决策仍在 ZCode。
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone

try:  # 仅本机 POSIX 锁；Windows 没有 flock 时显式拒绝绑定，不退化成无锁。
    import fcntl
except ImportError:  # pragma: no cover - 本技能只在 POSIX 运行
    fcntl = None

import candidate_identity as CI
import sol_call as SC


# V13.0.0 modular CLI: 业务实现拆分到职责单一模块，保留既有兼容导入。
from copilot_cli_common import (AUTHORIZATION_BOUNDARY, BindingStateError, CAPABILITY_BOUNDARY, CliFsError, CliUsageError, EVIDENCE_MARKERS, __version__, _file_sha256, _out_dir, _stamp, read_json, read_materials, read_text, require_force_reason)
from copilot_journal import (CALL_JOURNAL_SCHEMA, CallJournal, JOURNAL_COMPLETED, JOURNAL_DIRNAME, JOURNAL_INDETERMINATE, JOURNAL_INVALID, JOURNAL_IN_FLIGHT, JOURNAL_NOT_SENT, JOURNAL_PREPARED, JOURNAL_RESPONSE_LOST, JOURNAL_STATUS_LABELS, JOURNAL_UNRESOLVED, _default_fsync_dir as _fsync_dir, _inspect_journal_file, _journal_at, _journal_disk_status, _journal_lock_path, _journal_owned, _safe_finish, acquire_journal_lock, archive_journal, inspect_journal, journal_failure_status, journal_path, mark_interrupted, release_journal_lock, render_unresolved_call, unresolved_call)
from copilot_partial import (BINDING_STATES, BINDING_SUCCESS_STATES, PARTIAL_BINDINGS_SCHEMA, PARTIAL_EVENT_KINDS, PARTIAL_EVENT_OPTIONAL, PARTIAL_EVENT_REQUIRED, PARTIAL_EVENT_SCHEMA, PARTIAL_EVENT_TRIGGERS, PARTIAL_SCOPE_ENV, PARTIAL_TRANSITIONS, PARTIAL_TRANSITION_CANONICAL, _TRIGGER_ALIASES, _binding_entry_block, _binding_lock_path, _consult_state, _forbidden_control_char, _reconcile_pending_attempt, _task_digest, acquire_partial_binding_lock, append_binding_attempt, find_partial_binding, load_partial_event, partial_binding_decision, partial_binding_path, partial_binding_scope, partial_event_facts, read_partial_binding, release_partial_binding_lock, save_partial_binding, update_binding_attempt)
from copilot_render import (_bullets, _consult_invalid_reasons, _consult_result_valid, _invalid_reasons, _next_step_lines, _reasoning_lines, _record_names, _review_result_valid, _root_cause_blocks, find_prior_review, find_reusable, print_summary, render_markdown)
from copilot_preflight import (_PREFLIGHT_DECISION_CHANGE_RE, _PREFLIGHT_DECISION_RE, _PREFLIGHT_EVENT_LINE_RE, _PREFLIGHT_EVIDENCE_PATH_RE, _PREFLIGHT_FOCUS_HEADINGS, _PREFLIGHT_NEW_EVIDENCE_RE, _PREFLIGHT_RAW_TEST_RE, _PREFLIGHT_SHA_LINE_RE, _PREFLIGHT_TEST_CLAIM_RE, _extract_markdown_section, _preflight_self_sufficiency)
from copilot_records import (_write_exclusive, unique_stem, write_failure, write_record)

try:  # 仅本机 POSIX 锁；Windows 没有 flock 时显式拒绝绑定，不退化成无锁。
    import fcntl
except ImportError:  # pragma: no cover - 本技能只在 POSIX 运行
    fcntl = None

DEFAULT_OUT = ".copilot-sol"

TIMEOUT_DEFAULT = SC.DEFAULT_TIMEOUT
TOTAL_TIMEOUT_DEFAULT = SC.DEFAULT_TOTAL_TIMEOUT

def load_criteria(path: str) -> list[dict]:
    """完成条件文件：JSON 数组 / `{"criteria": [...]}` / 逐行 `C1: 文本`。

    特殊值 `original` 表示原始合同 C1–C10，`v113` 表示 V11.3.0 版本化合同
    （两者唯一合法来源都在 `sol_call.py`，分别管理）。自定义文件的编号由任务
    自行定义：V5.4 的 ACCEPTANCE 就按 C1、C2、C3 编号，因此文件里的 C1..Cn 不再
    被当作保留编号比对；只有显式 `--criteria original` / `--criteria v113` 才绑定
    历史合同正文，并由 `validate_contract_criteria` 逐字校验。
    """
    mode = str(path or "").strip().lower()
    if mode == SC.CONTRACT_MODE:
        return SC.original_criteria()
    if mode == SC.RELEASE_CONTRACT_ID:
        return SC.release_criteria()
    text = read_text(path, "--criteria")
    stripped = text.lstrip()
    if stripped.startswith(("{", "[")):
        try:
            value = json.loads(text)
        except ValueError as exc:
            raise CliUsageError(f"--criteria 不是合法 JSON：{exc}")
        if isinstance(value, dict):
            value = value.get("criteria")
        if not isinstance(value, list):
            raise CliUsageError("--criteria 必须是数组或含 criteria 数组的对象")
        rows = []
        for index, item in enumerate(value, start=1):
            if isinstance(item, str):
                rows.append({"id": f"A{index}", "text": item})
            elif isinstance(item, dict):
                row = {"id": str(item.get("id") or f"A{index}"),
                       "text": str(item.get("text")
                                   or item.get("description") or ""),
                       "status": str(item.get("status") or "")}
                for key in ("owner", "check", "evidence"):
                    if item.get(key):
                        row[key] = str(item[key])
                rows.append(row)
            else:
                raise CliUsageError("--criteria 元素必须是字符串或对象")
        return rows
    rows = []
    for line in text.splitlines():
        item = line.strip().lstrip("-*").strip()
        if not item:
            continue
        cid, sep, rest = item.partition(":")
        if sep and cid.strip():
            rows.append({"id": cid.strip(), "text": rest.strip() or cid.strip()})
        else:
            rows.append({"id": f"A{len(rows) + 1}", "text": item})
    if not rows:
        raise CliUsageError("--criteria 为空：最终裁定必须逐项对照强制完成条件")
    return rows

def _common_call_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--materials", action="append", default=[],
                        required=True,
                        help="材料文件（可重复；`-` 表示 stdin）")
    parser.add_argument("--context", action="append", default=[],
                        help="任务背景/原始目标（可重复，纯文本）")
    parser.add_argument("--candidate", default="",
                        help="candidate_identity.py 生成的候选身份 JSON")
    parser.add_argument("--out", default=DEFAULT_OUT, help="证据输出目录")
    parser.add_argument("--name", default="", help="记录文件名（不含扩展名）")
    parser.add_argument("--model", default="",
                        help="显式模型（仅注册表内模型）")
    parser.add_argument("--timeout", type=float, default=TIMEOUT_DEFAULT)
    parser.add_argument("--total-timeout", type=float,
                        default=TOTAL_TIMEOUT_DEFAULT,
                        help="逻辑调用总等待预算秒数（默认 510；每次尝试另受 --timeout 约束）")
    parser.add_argument("--force", action="store_true",
                        help="忽略相同请求指纹的已完成记录重新调用（必须配 --reason）")
    parser.add_argument("--image", action="append", default=[],
                        help="图片材料（可重复，最多 6 张；PNG/JPEG/WebP）")
    parser.add_argument("--image-note", action="append", default=[],
                        help="与 --image 顺序一一对应的说明")
    parser.add_argument("--image-auto", action="store_true",
                        help="从材料中的真实图片路径自动附加（最多 6 张）")
    parser.add_argument("--visual", action="store_true",
                        help="显式声明本次是视觉判断：没有真实图片就拒绝发送"
                             "（CONSULT / REVIEW 同一口径）")
    parser.add_argument("--allow-text-visual", action="store_true",
                        help="允许对视觉问题做纯文字咨询（必须配 --reason；"
                             "该记录 visual_review.satisfied=false）")
    parser.add_argument("--reason", default="",
                        help="理由：--force 时必须写明相较上次的实质变化点；"
                             "与 --allow-text-visual 一起时作为显式降级理由")
    parser.add_argument("--json", action="store_true", help="stdout 输出完整记录 JSON")

def _load_images(args: argparse.Namespace, paths: list[str] | None = None,
                 notes: list[str] | None = None) -> list[dict]:
    """读取图片材料；错误转成可读的 sol-error，不在参数阶段抛栈。"""
    try:
        return SC.load_images(
            args.image if paths is None else paths,
            labels=(args.image_note if notes is None else notes) or None)
    except SC.CognitionError as exc:
        print(f"sol-error: {exc.code}: {exc.detail}", file=sys.stderr)
        raise SystemExit(exc.exit_code)
    except OSError as exc:
        print(f"sol-error: cognition_image_unreadable: {exc}", file=sys.stderr)
        raise SystemExit(2)

def admit_visual(args: argparse.Namespace, *, materials: str, question: str,
                 context: str, bases: list[str]) -> tuple[list[dict], dict, str] | None:
    """CONSULT / REVIEW 共用的视觉准入。

    顺序固定：判定是否视觉问题 → 按需自动发现图片 → 读取像素 → 校验每张图的
    场景说明 → 落盘 `visual_review` 事实。视觉问题缺图时拒绝发送；显式降级
    必须带理由，记录 `satisfied=false`，不把文字结论记成视觉评审。
    返回 (images, visual, images_sha)；拒绝时返回 None（错误已打印）。
    """
    intent = SC.visual_intent(question, context)
    if getattr(args, "visual", False):
        intent["required"] = True
        intent["images_required"] = True
        intent["signals"] = list(intent.get("signals") or []) + ["explicit:visual"]
    image_paths = list(args.image)
    image_notes = list(args.image_note)
    if not image_paths and (args.image_auto or intent["required"]):
        auto_paths, auto_skipped, auto_notes = SC.auto_image_paths(
            materials, bases)
        image_paths = auto_paths
        image_notes = auto_notes
        intent["auto_image"] = {"enabled": True,
                                "attached": len(auto_paths),
                                "skipped": auto_skipped[:10]}
    downgrade_reason = ""
    if not image_paths and intent["required"]:
        reason = str(args.reason or "").strip()
        if not (args.allow_text_visual and reason):
            print(
                "sol-error: cognition_visual_images_required: 本次属于视觉判断"
                f"（模式 {args.command}，信号：{'、'.join(intent['signals'])}），"
                "但没有任何图片：文字材料不能代替像素证据。用 --image 指定关键"
                "截图，或用 --image-auto 自动附加材料中已存在的图片路径；确需文字"
                "咨询时显式加 --allow-text-visual --reason \"...\"，该记录不会被"
                "记为视觉评审。",
                file=sys.stderr)
            return None
        downgrade_reason = reason
        intent["images_required"] = False
    images = _load_images(args, image_paths, image_notes)
    if images:
        missing = [str(index) for index, item in enumerate(images, start=1)
                   if not str(item.get("label") or "").strip()]
        if missing:
            print(
                "sol-error: cognition_image_scene_required: 每张图片都必须有场景"
                f"说明；第 {'、'.join(missing)} 张缺少 --image-note。请写清页面与"
                "状态（例如「首页-正常状态」「隐私同意页-滚动到底」）；没有说明，"
                "模型无法区分页面、版本与运行状态。",
                file=sys.stderr)
            return None
    visual = SC.visual_review_facts(intent, images,
                                    downgrade_reason=downgrade_reason)
    return images, visual, SC.images_digest(images)

def cmd_consult(args: argparse.Namespace) -> int:
    require_force_reason(args)
    materials = read_materials(args.materials)
    candidate = read_json(args.candidate, "--candidate") if args.candidate else None
    model = SC.resolve_model(args.model)
    context = SC.normalize_request_text("\n\n".join(args.context))
    # 判断事项、问题类型与执行反馈必须先统一解析并规范化：CLI 用它们算请求指纹
    # 与 journal，传输层再按同一份值发送。任何一侧单独重解析/保留首尾空白（尤其
    # 材料内小节）都会让预登记身份与成功记录身份不一致，破坏缓存、对账与恢复。
    question = SC.normalize_request_text(
        SC.resolve_consult_question(materials, args.question))
    call_runtime = SC.runtime_provenance(os.path.abspath(__file__))
    prior_consult = None
    if getattr(args, "prior_consult", ""):
        prior_consult = SC.extract_prior_consult(
            read_json(args.prior_consult, "--prior-consult"))
    prior_review_context = None
    if getattr(args, "prior_review", ""):
        prior_review_context = SC.build_consult_prior_review(
            read_json(args.prior_review, "--prior-review"),
            current_candidate_sha=str(
                (candidate or {}).get("candidate_sha256") or ""))
    feedback_text = ""
    if getattr(args, "feedback", ""):
        feedback_text = read_text(args.feedback, "--feedback").strip()
    goal_replace = str(getattr(args, "goal_replace", "") or "").strip()
    goal_context = SC.resolve_goal_context(
        context, prior_consult, goal_replace)
    feedback_binding = None
    if (prior_consult is not None or feedback_text
            or prior_review_context is not None or goal_replace):
        feedback_binding = SC.build_feedback_binding(
            prior_consult, feedback_text, prior_review_context,
            context, goal_context)
    feedback_binding_sha = str(
        (feedback_binding or {}).get("sha256") or "")
    feedback_sha = SC.feedback_digest(
        prior_consult, feedback_text, prior_review_context)
    # 首次工程 PARTIAL 事件必须与本次真实调用的 request_key 绑定；带事件时
    # 不复用历史缓存，避免把事件之前（或无关的）调用倒算成本次咨询。
    partial_event = load_partial_event(getattr(args, "partial_event", ""))
    if partial_event is not None and not partial_event.get("consult_attempted", True):
        print("sol-error: cognition_partial_event_not_attempted: 事件声明 "
              "consult_attempted=false，不能用它绑定本次真实调用；事件应在发起"
              "首次 PARTIAL 咨询时写入并把该字段置为 true。", file=sys.stderr)
        return 2
    # 视觉准入先于取图：视觉判断没有像素证据时拒绝调用，而不是让纯文字结果
    # 冒充视觉评审。显式降级必须给理由，并记录 satisfied=false。
    bases = [str((candidate or {}).get("workspace") or ""), os.getcwd()]
    admission = admit_visual(args, materials=materials, question=question,
                             context=context, bases=bases)
    if admission is None:
        return 2
    images, visual, images_sha = admission
    materials_sha = hashlib.sha256(materials.encode("utf-8")).hexdigest()
    candidate_sha = str((candidate or {}).get("candidate_sha256") or "")
    problem_type = str(getattr(args, "problem_type", "") or "")
    request_key = SC.request_identity(
        mode="CONSULT", materials_sha256=materials_sha,
        candidate_sha256=candidate_sha, model=model, images_sha256=images_sha,
        context=context, question=question, criteria=None,
        problem_type=problem_type, feedback_sha256=feedback_sha,
        reasoning_effort=SC.effort_for_model(model),
        feedback_binding_sha256=feedback_binding_sha)
    out_dir = _out_dir(args.out)
    binding_lock = None
    journal_lock = None
    binding_entry = None
    task_id = partial_event["task_id"] if partial_event is not None else ""
    if partial_event is not None:
        binding_lock = acquire_partial_binding_lock(task_id)
        if binding_lock is None:
            print("sol-error: cognition_partial_binding_busy: 任务 "
                  f"{task_id} 的首次绑定正在另一进程中进行；并发调用不能各自"
                  "建立成功绑定，请等该调用结束后再核实。", file=sys.stderr)
            return 9
        try:
            registry = read_partial_binding(task_id)
            action, detail = partial_binding_decision(
                task_id, registry, partial_event, force=bool(args.force))
            if action == "new":
                # 兼容修复前写入的记录：登记区为空时，当前 `--out` 里同一任务的
                # 历史记录仍是既有绑定的证据，不能在升级后被二次绑定。
                legacy = find_partial_binding(out_dir, task_id)
                if legacy is not None:
                    legacy_path, legacy_block = legacy
                    legacy_result = str(
                        legacy_block.get("consult_result") or "")
                    legacy_sha = str(
                        legacy_block.get("event_sha256") or "")
                    if legacy_result in BINDING_SUCCESS_STATES:
                        action, detail = "duplicate", {
                            "record_path": legacy_path, "attempt": None}
                    elif legacy_result == "failed":
                        # 旧记录没有本次登记区里的 journal 路径，无法证明“未发送”。
                        # 失败关闭：只认身份冲突；其余一律按未决处理，不靠 --force
                        # 放行，避免升级后把已发送的旧失败再发一次。
                        if legacy_sha and legacy_sha != partial_event["event_sha256"]:
                            action, detail = "conflict", {
                                "original_event_sha256": legacy_sha}
                        else:
                            action, detail = "unresolved", {
                                "attempt": None, "journal_path": ""}
        except (BindingStateError, OSError) as exc:
            release_partial_binding_lock(binding_lock)
            print(f"sol-error: cognition_partial_binding_state: {exc}",
                  file=sys.stderr)
            return 9
        if action == "conflict":
            release_partial_binding_lock(binding_lock)
            frozen = str(registry.get("original_event_sha256")
                         or (detail or {}).get("original_event_sha256") or "")
            print("sol-error: cognition_partial_event_identity_conflict: 任务 "
                  f"{task_id} 的首次事件身份已冻结为 "
                  f"{frozen}，本次提交的 "
                  f"event_sha256={partial_event['event_sha256']} 不同。首次 "
                  "PARTIAL 事件不可替换，换 finding_id/evidence/event_time "
                  "不能作为同一事件的重试。", file=sys.stderr)
            return 2
        if action == "duplicate":
            release_partial_binding_lock(binding_lock)
            path = str((detail or {}).get("record_path")
                       or partial_binding_path(task_id))
            print("sol-error: cognition_partial_event_duplicate: 任务 "
                  f"{task_id} 已有首次 PARTIAL 绑定（{path}）；同一任务只能"
                  "绑定一次，--force 不放行已成功绑定，后续新缺口按需咨询。",
                  file=sys.stderr)
            return 2
        if action == "unresolved":
            release_partial_binding_lock(binding_lock)
            entry = detail or {}
            print("sol-error: cognition_partial_binding_unresolved: 任务 "
                  f"{task_id} 存在发送结果未定的尝试（attempt="
                  f"{entry.get('attempt')}，journal="
                  f"{entry.get('journal_path') or '(missing)'}）；未拿到可核对"
                  "结果前禁止仅凭 --force 重发，请先按 journal/记录对账。",
                  file=sys.stderr)
            return 9
        if action == "retry_requires_force":
            release_partial_binding_lock(binding_lock)
            entry = detail or {}
            print("sol-error: cognition_partial_event_retry: 任务 "
                  f"{task_id} 的首次绑定曾失败（attempt="
                  f"{entry.get('attempt')}，journal="
                  f"{entry.get('journal_path') or '(missing)'}）；只有确认未"
                  "发送（transport_entered=false）的失败才可用 --force --reason "
                  "按原事件身份重试，并与原失败记录并存。", file=sys.stderr)
            return 2
        # 检查通过：锁持有到调用结束与登记提交完成，期间同任务并发调用退出 9。
    try:
        # 同一请求的“检查 → 发送 → 终态提交”串行化：并发同键调用中只有一个
        # 进程能进入网络；拿不到锁的一侧退出 9，不等待、不发送。
        journal_lock = acquire_journal_lock(
            journal_path(out_dir, request_key))
        if journal_lock is None:
            print("sol-error: cognition_call_in_progress: 同一请求正在另一进程"
                  "中执行（journal 锁被占用）；未自动重发，请等该调用结束后"
                  "再核实。", file=sys.stderr)
            return 9
        prior_call = unresolved_call(out_dir, request_key)
        if prior_call is not None and (prior_call.get("broken")
                                       or not args.force):
            # 损坏/不可读/归属不明的 journal 连 --force 也不放行：无法证明
            # 请求尚未发送时，任何自动或显式重发都可能重复付费。
            print(render_unresolved_call(
                prior_call, journal_path(out_dir, request_key)), file=sys.stderr)
            return 9
        if prior_call is not None:
            archive_journal(journal_path(out_dir, request_key))
        if not args.force and partial_event is None:
            hit = find_reusable(out_dir, mode="CONSULT",
                                materials_sha=materials_sha,
                                candidate_sha=candidate_sha, model=model,
                                request_key=request_key,
                                images_sha=images_sha)
            if hit:
                reuse_decision = SC.decide_record_use(
                    hit["record"], "consult_output")
                if not reuse_decision.get("allowed"):
                    print("sol-error: record-invalid: 复用的 CONSULT 记录未通过"
                          "正式消费核验（"
                          + "、".join(reuse_decision.get("reasons") or [])
                          + f"）：{hit['path']}；不返回该结果，也不自动重发，"
                          "请先修复或改用新输出目录。", file=sys.stderr)
                    return 9
                print(f"reuse: 相同请求已有 CONSULT 记录，未重复调用 -> "
                      f"{hit['path']}")
                if args.json:
                    print(json.dumps(hit["record"], ensure_ascii=False,
                                     indent=1))
                return 0
        journal = CallJournal(
            out_dir, request_key=request_key, mode="CONSULT",
            materials_sha256=materials_sha, candidate_sha256=candidate_sha,
            requested_model=model,
            request_inputs=SC.request_input_facts(
                mode="CONSULT", materials_sha256=materials_sha,
                candidate_sha256=candidate_sha, model=model,
                images_sha256=images_sha, context=context,
                question=question, criteria=None,
                problem_type=problem_type, feedback_sha256=feedback_sha,
                reasoning_effort=SC.effort_for_model(model),
                feedback_binding_sha256=feedback_binding_sha),
            problem_type=problem_type)
        if partial_event is not None:
            journal.state["partial_event"] = partial_event
        journal.save()
        if partial_event is not None:
            try:
                binding_entry = append_binding_attempt(
                    task_id, partial_event, request_key=request_key,
                    journal_path=journal.path)
            except (BindingStateError, OSError) as exc:
                note = _safe_finish(journal, JOURNAL_NOT_SENT,
                                    error="binding_reserve_failed")
                print(f"sol-error: cognition_partial_binding_state: {exc}",
                      file=sys.stderr)
                if note:
                    print(f"sol-error: cognition_audit_write_failed: journal "
                          f"未收敛（{note}）；未发送请求。", file=sys.stderr)
                return 9
        binding_fact = {
            "attempt": (binding_entry or {}).get("attempt"),
            "state": "reserved",
            "original_event_sha256": (partial_event or {}).get(
                "event_sha256", ""),
        }
        try:
            record = SC.run_consult(
                materials, question=question, candidate=candidate,
                context=context, model=model,
                timeout=args.timeout, images=images,
                total_timeout=args.total_timeout,
                problem_type=problem_type,
                prior_consult=prior_consult, feedback=feedback_text,
                consult_prior_review=prior_review_context,
                goal_replace=goal_replace,
                runtime_snapshot=call_runtime,
                journal_hook=journal.hook)
        except SC.CognitionError as exc:
            attempts = getattr(exc, "attempts", []) or []
            journal_status = journal_failure_status(journal, exc)
            transport_entered = bool(
                getattr(exc, "request_attempted", False))
            response_received = bool(
                getattr(exc, "response_received", False))
            error_code = str(getattr(exc, "code", "") or type(exc).__name__)
            failure_extra = {"visual_review": visual,
                             "call_journal": {
                                 "schema": CALL_JOURNAL_SCHEMA,
                                 "path": journal.path,
                                 "status": journal_status,
                                 "request_sha256": journal.state.get(
                                     "request_sha256", ""),
                                 "attempts": journal.state.get("attempts", 0)}}
            if partial_event is not None:
                failure_extra["partial_event"] = partial_event_facts(
                    partial_event, request_key=request_key,
                    actual_model=str(getattr(exc, "model_resolved", "") or ""),
                    fallback_used=any(
                        str(item.get("model") or "") != model
                        for item in attempts if isinstance(item, dict)),
                    result="failed", error=error_code,
                    transport_entered=transport_entered,
                    response_received=response_received,
                    journal_status=journal_status,
                    binding={**binding_fact, "state": "failed"})
            try:
                path = write_failure(out_dir, mode="CONSULT", exc=exc,
                                     materials=materials, candidate=candidate,
                                     model=model, request_key=request_key,
                                     extra=failure_extra)
            except CliFsError as io_exc:
                # 失败记录写不进去：不伪造记录，也不掩盖原始错误；journal 保持
                # 真实传输状态（未收敛状态会阻止自动重发）。
                note = _safe_finish(journal, journal_status, error=error_code)
                print(
                    "sol-error: cognition_audit_write_failed: 失败记录未写入"
                    f"（{io_exc}）；原始错误 {error_code}。journal 保持 "
                    f"{journal_status}，发送结果不明时不会自动重发。"
                    + (f" journal 终态也写入失败：{note}" if note else ""),
                    file=sys.stderr)
                raise
            if partial_event is not None:
                try:
                    update_binding_attempt(
                        task_id, int(binding_entry["attempt"]),
                        state="failed", consult_result="failed",
                        record_path=path, error=error_code,
                        transport_entered=transport_entered,
                        response_received=response_received)
                except (BindingStateError, OSError) as bind_exc:
                    note = _safe_finish(
                        journal, JOURNAL_INDETERMINATE, record_path=path,
                        error="binding_commit_failed")
                    print("sol-error: cognition_partial_binding_state: "
                          f"{bind_exc}；失败记录已写，但绑定终态未提交，按未决"
                          "处理。"
                          + (f" journal 终态写入失败：{note}" if note else ""),
                          file=sys.stderr)
            note = _safe_finish(journal, journal_status, record_path=path,
                                error=error_code)
            print(f"failure-record: {path}", file=sys.stderr)
            if note:
                raise CliFsError(
                    f"journal 终态写入失败：{note}；原始错误 {error_code}；"
                    "失败记录已写，但发送状态未收敛，不允许自动重发")
            raise
        except BaseException as exc:
            if getattr(exc, "journal_persist_failed", False):
                # 发送前 journal 未能可靠持久化：传输未进入，磁盘 journal 保持
                # 上一版 prepared（该状态本身阻止自动重发）。不把“没能写盘”
                # 伪装成已发送，也不额外改写磁盘状态。
                if partial_event is not None:
                    try:
                        update_binding_attempt(
                            task_id, int(binding_entry["attempt"]),
                            state="failed", consult_result="failed",
                            error="journal_persist_failed",
                            transport_entered=False,
                            response_received=None)
                    except (BindingStateError, OSError):
                        pass
                print(
                    "sol-error: cognition_journal_persist_failed: 发送前的 "
                    "journal 状态未能可靠持久化，已阻止发送（传输未进入）；"
                    f"磁盘 journal 当前为 {_journal_disk_status(out_dir, request_key)}"
                    f"（{JOURNAL_PREPARED} / {JOURNAL_IN_FLIGHT} 都阻止自动重发）。"
                    f"请先修复 {journal.path} 的写入条件（权限/磁盘/目录）后核实。",
                    file=sys.stderr)
                raise
            mark_interrupted(journal)
            if partial_event is not None:
                try:
                    update_binding_attempt(
                        task_id, int(binding_entry["attempt"]),
                        state="unresolved", consult_result="failed",
                        error="interrupted")
                except (BindingStateError, OSError):
                    pass
            raise
        record["visual_review"] = visual
        consult_decision = SC.decide_record_use(record, "consult_output")
        consult_ok = bool(consult_decision.get("allowed"))
        if partial_event is not None:
            record["partial_event"] = partial_event_facts(
                partial_event, request_key=request_key,
                actual_model=str(record.get("actual_model") or ""),
                fallback_used=bool(record.get("fallback_used")),
                result=("ok" if consult_ok else "invalid_identity"),
                transport_entered=bool(record.get("request_attempted", True)),
                response_received=True,
                journal_status=JOURNAL_COMPLETED,
                binding={**binding_fact, "state": (
                    "ok" if consult_ok else "invalid_identity")})
        if (prior_consult is not None or feedback_text
                or prior_review_context is not None or goal_replace):
            # 记录只留引用与摘要，不复制父记录或反馈原文；原文已随本次请求发送。
            record.setdefault("feedback", {}).update({
                "prior_record": str(getattr(args, "prior_consult", "") or ""),
                "prior_review_record": str(
                    getattr(args, "prior_review", "") or ""),
                "feedback_file": str(getattr(args, "feedback", "") or ""),
                "feedback_text_sha256": (
                    hashlib.sha256(feedback_text.encode("utf-8")).hexdigest()
                    if feedback_text else ""),
            })
        record["call_journal"] = {
            "schema": CALL_JOURNAL_SCHEMA,
            "path": journal.path,
            "status": JOURNAL_COMPLETED,
            "request_sha256": journal.state.get("request_sha256", ""),
            "attempts": journal.state.get("attempts", 0),
            "raw_saved": bool(journal.state.get("raw")),
        }
        try:
            paths = write_record(out_dir, record, name=args.name)
        except CliFsError as io_exc:
            # 已收到响应但记录没写进去：不生成成功记录，journal 保持真实传输
            # 状态（未收敛），同键请求不会被自动重发。
            print(f"sol-error: cognition_audit_write_failed: 已收到响应，但调用"
                  f"记录未写入（{io_exc}）；journal 保持 "
                  f"{journal.state.get('status')}，不会伪造成成功记录，也不会"
                  "自动重发。", file=sys.stderr)
            raise
        if partial_event is not None:
            try:
                update_binding_attempt(
                    task_id, int(binding_entry["attempt"]),
                    state=("ok" if consult_ok else "invalid_identity"),
                    consult_result=("ok" if consult_ok else "invalid_identity"),
                    record_path=paths[0], error="",
                    transport_entered=True, response_received=True)
            except (BindingStateError, OSError) as exc:
                _safe_finish(journal, JOURNAL_INDETERMINATE,
                             record_path=paths[0],
                             error="binding_commit_failed")
                print(f"sol-error: cognition_partial_binding_state: {exc}；"
                      "记录已写，但绑定终态未提交，按未决处理。",
                      file=sys.stderr)
                return 9
        note = _safe_finish(
            journal, JOURNAL_COMPLETED, record_path=paths[0],
            extra={"request_sha256": journal.state.get("request_sha256", ""),
                   "actual_model": record.get("actual_model"),
                   "fallback_used": record.get("fallback_used")})
        if note:
            # 记录已落盘，但 journal 终态没写进去：不宣称成功，按持久化失败退出；
            # 磁盘上的 journal 仍是未收敛状态，同键请求不会被自动重发。
            print(f"sol-error: cognition_audit_write_failed: 记录已写入 "
                  f"{paths[0]}，但 journal 终态未提交（{note}）；"
                  "该状态不会自动重发，请先按记录与 journal 对账。",
                  file=sys.stderr)
            return 7
    finally:
        release_journal_lock(journal_lock)
        release_partial_binding_lock(binding_lock)
    if args.json:
        print(json.dumps(record, ensure_ascii=False, indent=1))
    else:
        print_summary(record, paths)
    if not consult_ok:
        # 真正无效或无法确认（身份/响应/授权备用/绑定/记录一致性）才拒绝消费；
        # 授权备用模型的合法 fallback 结果仍正常消费并透明标注。
        print("身份或响应无效（identity_valid="
              f"{record.get('identity_valid')}，response_valid="
              f"{record.get('response_valid')}，fallback_used="
              f"{record.get('fallback_used')}；reason="
              + "、".join(consult_decision.get("reasons") or [])
              + "）：不是可用的 Copilot CONSULT 结论，不得作为 Copilot 建议使用。",
              file=sys.stderr)
        return 9
    return 0

def _load_review_context(prior_path: str, disposition_path: str,
                         current_candidate_sha: str) -> dict | None:
    """读取上一轮 REVIEW 记录与 Finding 处置，构建工具校验过的增量上下文。"""
    prior_path = str(prior_path or "").strip()
    disposition_path = str(disposition_path or "").strip()
    if not prior_path:
        if disposition_path:
            raise CliUsageError(
                "--finding-disposition 必须与 --prior-review 一起使用")
        return None
    prior = read_json(prior_path, "--prior-review")
    dispositions = None
    if disposition_path:
        text = read_text(disposition_path, "--finding-disposition")
        try:
            dispositions = json.loads(text)
        except ValueError as exc:
            raise CliUsageError(
                f"--finding-disposition 不是合法 JSON：{exc}") from None
    try:
        return SC.build_review_context(
            prior, dispositions, current_candidate_sha=current_candidate_sha)
    except SC.CognitionUsageError as exc:
        raise CliUsageError(f"{exc.code}: {exc.detail}") from None

def cmd_review(args: argparse.Namespace) -> int:
    require_force_reason(args)
    materials = read_materials(args.materials)
    if not args.candidate:
        raise CliUsageError("review 必须提供 --candidate（候选身份 JSON）")
    candidate = read_json(args.candidate, "--candidate")
    workspace = str(candidate.get("workspace") or "")
    if not workspace:
        print("candidate-error: 候选缺少 workspace，无法在现场重采集；拒绝发送。",
              file=sys.stderr)
        return 9
    # 传入的候选 JSON 可能是旧的：发送前必须在同一工作区重采集一次。否则一份历史
    # 候选就能复用旧的 pass，哪怕代码早已改变。
    try:
        current = CI.capture(workspace,
                             apk=list((candidate.get("apk_sha256") or {}).keys()),
                             files=list((candidate.get("files") or {}).keys()))
    except CI.CandidateError as exc:
        print(f"candidate-error: {exc}", file=sys.stderr)
        return 9
    if str(current.get("candidate_sha256") or "") != \
            str(candidate.get("candidate_sha256") or ""):
        print("candidate-changed: 传入的候选 JSON 与现场不一致，拒绝发送；"
              "请重新采集候选身份后重试。", file=sys.stderr)
        print(json.dumps({"recorded": candidate.get("candidate_sha256"),
                          "live": current.get("candidate_sha256")},
                         ensure_ascii=False, indent=1), file=sys.stderr)
        return 9
    # 候选摘要不覆盖 index blob：`MM` 这类路径的暂存内容既不是 HEAD 也不是工作区。
    # FINAL REVIEW 在这类状态下失败关闭，保证「被评审的工作区内容」与随后由 index
    # 产生的提交内容不会出现未被摘要绑定的第三份内容。
    try:
        mixed = CI.index_worktree_mixed(workspace)
    except CI.CandidateError as exc:
        print(f"candidate-error: {exc}", file=sys.stderr)
        return 9
    if mixed:
        print("candidate-error: 暂存区内容未被候选摘要覆盖（index 与工作区不一致）："
              + ", ".join(mixed)
              + "；请先 `git add` 或 `git restore --staged` 统一暂存区后重新采集候选，"
              "再发起评审。", file=sys.stderr)
        return 9
    candidate = current
    criteria = load_criteria(args.criteria) if args.criteria else []
    criteria_mode = str(args.criteria or "").strip().lower()
    contract_mode = criteria_mode in SC.CONTRACT_MODES
    if contract_mode:
        SC.validate_contract_criteria(criteria)
    model = SC.resolve_model(args.model)
    context = SC.normalize_request_text("\n\n".join(args.context))
    call_runtime = SC.runtime_provenance(os.path.abspath(__file__))
    # 与 CONSULT 同一准入口径：REVIEW 的视觉判断同样必须有真实图片；缺少图片
    # 只能显式降级并留证，不能因为调用成功就当成视觉评审通过。
    admission = admit_visual(args, materials=materials, question="",
                             context=context,
                             bases=[workspace, os.getcwd()])
    if admission is None:
        return 2
    images, visual, images_sha = admission
    materials_sha = hashlib.sha256(materials.encode("utf-8")).hexdigest()
    candidate_sha = str(candidate.get("candidate_sha256") or "")
    review_context = _load_review_context(
        str(getattr(args, "prior_review", "") or ""),
        str(getattr(args, "finding_disposition", "") or ""), candidate_sha)
    review_context_sha = str((review_context or {}).get("sha256") or "")
    request_key = SC.request_identity(
        mode="REVIEW", materials_sha256=materials_sha,
        candidate_sha256=candidate_sha, model=model, images_sha256=images_sha,
        context=context, question="", criteria=criteria,
        reasoning_effort=SC.effort_for_model(model),
        review_context_sha256=review_context_sha)
    out_dir = _out_dir(args.out)
    journal_lock = acquire_journal_lock(journal_path(out_dir, request_key))
    if journal_lock is None:
        print("sol-error: cognition_call_in_progress: 同一请求正在另一进程"
              "中执行（journal 锁被占用）；未自动重发，请等该调用结束后再"
              "核实。", file=sys.stderr)
        return 9
    try:
        return _review_locked(
            args, materials=materials, candidate=candidate, criteria=criteria,
            contract_mode=contract_mode, criteria_mode=criteria_mode,
            model=model, images=images,
            context=context, materials_sha=materials_sha,
            candidate_sha=candidate_sha, images_sha=images_sha,
            out_dir=out_dir, request_key=request_key, workspace=workspace,
            visual=visual, review_context=review_context,
            call_runtime=call_runtime)
    finally:
        release_journal_lock(journal_lock)

def _review_locked(args: argparse.Namespace, *, materials: str,
                   candidate: dict, criteria: list[dict], contract_mode: bool,
                   criteria_mode: str,
                   model: str, images: list[dict], context: str,
                   materials_sha: str, candidate_sha: str, images_sha: str,
                   out_dir: str, request_key: str, workspace: str,
                   visual: dict | None = None,
                   review_context: dict | None = None,
                   call_runtime: dict | None = None) -> int:
    """review 后半段：在 journal 锁内完成检查、发送、终态提交与漂移复核。"""
    prior_call = unresolved_call(out_dir, request_key)
    if prior_call is not None and (prior_call.get("broken") or not args.force):
        # 损坏/不可读/归属不明的 journal 连 --force 也不放行（同 consult）。
        print(render_unresolved_call(
            prior_call, journal_path(out_dir, request_key)), file=sys.stderr)
        return 9
    if prior_call is not None:
        archive_journal(journal_path(out_dir, request_key))
    if not args.force:
        prior = find_prior_review(out_dir, candidate_sha=candidate_sha,
                                  criteria_sha=SC.criteria_identity(criteria))
        if prior:
            # 只是提示，不改变发送资格：是否重复完整评审由调用方决定，工具不设门禁。
            print(
                f"review-duplicate: 同一候选与同一强制条件合同存在历史 FINAL REVIEW"
                f"（verdict={prior['record'].get('verdict')}）→ {prior['path']}；"
                "该提示只用于定位历史记录：仅当本次完整请求指纹（材料/背景/问题/"
                "模型/条件）与该记录逐项一致且记录通过核验时才复用，否则按新请求处理。"
                "确有实质新证据、新问题或候选变化时，用 --force --reason 说明变化点再做"
                "定向复核，不要为同一候选重做完整评审。",
                file=sys.stderr)
        hit = find_reusable(out_dir, mode="REVIEW", materials_sha=materials_sha,
                            candidate_sha=candidate_sha, model=model,
                            request_key=request_key, images_sha=images_sha)
        if hit:
            print(f"reuse: 相同请求已有 FINAL REVIEW 记录，未重复调用 -> "
                  f"{hit['path']}")
            record = hit["record"]
            if args.json:
                print(json.dumps(record, ensure_ascii=False, indent=1))
            else:
                print(f"verdict={record.get('verdict')} "
                      f"valid={_review_result_valid(record)}")
            return 0 if _review_result_valid(record) else 9
    frozen_at = _stamp()
    journal = CallJournal(
        out_dir, request_key=request_key, mode="REVIEW",
        materials_sha256=materials_sha, candidate_sha256=candidate_sha,
        requested_model=model,
        request_inputs=SC.request_input_facts(
            mode="REVIEW", materials_sha256=materials_sha,
            candidate_sha256=candidate_sha, model=model,
            images_sha256=images_sha, context=context, question="",
            criteria=criteria,
            reasoning_effort=SC.effort_for_model(model),
            review_context_sha256=str((review_context or {}).get("sha256") or "")))
    journal.state["candidate_freeze"] = {
        "schema": "copilot-candidate-freeze/v1",
        "frozen_at": frozen_at,
        "candidate_sha256": candidate_sha,
        "workspace": workspace,
        "state": "frozen",
    }
    journal.save()
    try:
        record = SC.run_review(
            materials, candidate=candidate, criteria=criteria,
            context=context, model=model,
            timeout=args.timeout, images=images,
            total_timeout=args.total_timeout,
            journal_hook=journal.hook, review_context=review_context,
            runtime_snapshot=call_runtime)
    except SC.CognitionError as exc:
        try:
            path = write_failure(out_dir, mode="REVIEW", exc=exc,
                                 materials=materials, candidate=candidate,
                                 model=model, request_key=request_key,
                                 extra={"visual_review": visual or {}})
        except CliFsError as io_exc:
            note = _safe_finish(
                journal, journal_failure_status(journal, exc),
                error=str(getattr(exc, "code", "") or ""))
            print(
                "sol-error: cognition_audit_write_failed: 失败记录未写入"
                f"（{io_exc}）；原始错误 "
                f"{str(getattr(exc, 'code', '') or type(exc).__name__)}。"
                "journal 保持真实传输状态，发送结果不明时不会自动重发。"
                + (f" journal 终态也写入失败：{note}" if note else ""),
                file=sys.stderr)
            raise
        note = _safe_finish(
            journal, journal_failure_status(journal, exc), record_path=path,
            error=str(getattr(exc, "code", "") or ""))
        print(f"failure-record: {path}", file=sys.stderr)
        if note:
            raise CliFsError(
                f"journal 终态写入失败：{note}；原始错误 "
                f"{str(getattr(exc, 'code', '') or '')}；失败记录已写，但发送"
                "状态未收敛，不允许自动重发")
        raise
    except BaseException as exc:
        if getattr(exc, "journal_persist_failed", False):
            # 发送前 journal 未能可靠持久化：传输未进入，磁盘 journal 保持
            # prepared（该状态本身阻止自动重发）；不改写磁盘状态、不伪装成功。
            print(
                "sol-error: cognition_journal_persist_failed: 发送前的 journal "
                "状态未能可靠持久化，已阻止发送（传输未进入）；磁盘 journal 当前为 "
                f"{_journal_disk_status(out_dir, request_key)}"
                f"（{JOURNAL_PREPARED} / {JOURNAL_IN_FLIGHT} 都阻止自动重发）。"
                f"请先修复 {journal.path} 的写入条件（权限/磁盘/目录）后核实。",
                file=sys.stderr)
            raise
        mark_interrupted(journal)
        raise
    # 远程裁定可能耗时一分多钟：返回后必须再采一次现场。期间候选变了，这份裁定
    # 审的就是过去的现场，只能作为无效证据保留，不能作为当前候选的终态。
    # 只比摘要不够：子模块工作区在调用窗口内变脏、而父仓库配置了
    # `submodule.<name>.ignore=all` 时，父 porcelain 与摘要都不变，但提交内容已
    # 不再等于评审内容。因此返回后必须重跑完整门禁（含子模块递归与隐藏标志）。
    drift = None
    try:
        after = CI.capture(workspace,
                           apk=list((candidate.get("apk_sha256") or {}).keys()),
                           files=list((candidate.get("files") or {}).keys()))
        mixed_after = CI.index_worktree_mixed(workspace)
    except CI.CandidateError as exc:
        drift = {"recorded": candidate_sha, "live": "",
                 "error": str(exc), "at": _stamp()}
    else:
        live = str(after.get("candidate_sha256") or "")
        if live != candidate_sha:
            drift = {"recorded": candidate_sha, "live": live, "at": _stamp()}
        elif mixed_after:
            drift = {"recorded": candidate_sha, "live": live,
                     "reason": "index-worktree-mixed",
                     "mixed": mixed_after, "at": _stamp()}
    freeze = {
        "schema": "copilot-candidate-freeze/v1",
        "frozen_at": frozen_at,
        "candidate_sha256": candidate_sha,
        "workspace": workspace,
        "start_verified": True,
        "post_call_checked_at": _stamp(),
        "end_candidate_sha256": (str((after or {}).get("candidate_sha256") or "")
                                 if 'after' in locals() else ""),
        "end_verified": not bool(drift),
        "drift": drift or {},
    }
    record["candidate_freeze"] = freeze
    if drift:
        record["candidate_drift"] = drift
        # 候选漂移同时使工具核销的 candidate_binding 条件失效：按调用后的现场重算
        # 条件状态，再记录绑定问题，保证记录与 verify 重放同一口径。
        SC.apply_criteria_ownership(
            record, criteria, identity_valid=record.get("identity_valid"),
            candidate_echo_ok=True, candidate_drift=True,
            fallback_used=bool(record.get("fallback_used")))
        binding = list(record.get("criteria_problems") or [])
        if str(record.get("requested_model")) != SC.DEFAULT_MODEL:
            binding.append("model-not-primary")
        binding.append("candidate-index-mixed-during-call"
                       if drift.get("reason") == "index-worktree-mixed"
                       else "candidate-drift-during-call")
        record["binding_problems"] = binding
        record["ruling_valid"] = False
    if contract_mode:
        contract = SC.contract_by_name(criteria_mode)
        record["criteria_contract"] = {
            "mode": contract["name"],
            "count": len(criteria),
            "ids": [item.get("id") for item in criteria],
            "criteria_sha256": SC.criteria_identity(criteria),
            "contract_sha256": contract["sha256"],
        }
    if args.force:
        record["force_reason"] = str(args.reason).strip()
    record["call_journal"] = {
        "schema": CALL_JOURNAL_SCHEMA,
        "path": journal.path,
        "status": JOURNAL_COMPLETED,
        "request_sha256": journal.state.get("request_sha256", ""),
        "attempts": journal.state.get("attempts", 0),
        "raw_saved": bool(journal.state.get("raw")),
    }
    record["visual_review"] = visual or {}
    try:
        paths = write_record(out_dir, record, name=args.name)
    except CliFsError as io_exc:
        print(f"sol-error: cognition_audit_write_failed: 已收到裁定，但调用记录"
              f"未写入（{io_exc}）；journal 保持 "
              f"{journal.state.get('status')}，不会伪造成成功记录，也不会"
              "自动重发。", file=sys.stderr)
        raise
    note = _safe_finish(
        journal, JOURNAL_COMPLETED, record_path=paths[0],
        extra={"request_sha256": journal.state.get("request_sha256", ""),
               "actual_model": record.get("actual_model"),
               "fallback_used": record.get("fallback_used"),
               "ruling_valid": record.get("ruling_valid")})
    if note:
        print(f"sol-error: cognition_audit_write_failed: 记录已写入 "
              f"{paths[0]}，但 journal 终态未提交（{note}）；"
              "该状态不会自动重发，请先按记录与 journal 对账。",
              file=sys.stderr)
        return 7
    if args.json:
        print(json.dumps(record, ensure_ascii=False, indent=1))
    else:
        print_summary(record, paths)
    if drift:
        if drift.get("reason") == "index-worktree-mixed":
            print("candidate-index-mixed: 调用期间候选现场出现暂存/子模块/隐藏标志"
                  "混合态（摘要无法覆盖），该裁定对当前候选无效；"
                  "请统一暂存区与子模块状态后重新采集候选并重新评审。",
                  file=sys.stderr)
        else:
            print("candidate-drift: 调用期间现场候选已变化，该裁定对当前候选无效；"
                  "请重新采集候选身份后重新评审。", file=sys.stderr)
        print(json.dumps(drift, ensure_ascii=False, indent=1), file=sys.stderr)
        return 9
    if not _review_result_valid(record):
        reasons = ", ".join(
            record.get("binding_problems") or record.get("criteria_problems")
            or []) or _invalid_reasons(record)[0]
        print(f"裁定无效（{reasons}）：该结果不得作为 Copilot 最终评审结论。",
              file=sys.stderr)
        return 9
    return 0

def cmd_criteria(args: argparse.Namespace) -> int:
    """打印原始合同（或校验一个自定义条件文件），不联网、不写文件。"""
    if args.file:
        try:
            rows = load_criteria(args.file)
        except SystemExit as exc:
            facts = {"schema": "copilot-sol-criteria/v1",
                     "contract_mode": False, "contract_ok": False,
                     "problems": [str(exc)]}
            print(json.dumps(facts, ensure_ascii=False, indent=1))
            return 2
        contract = {"name": "custom", "titles": {},
                    # 自定义条件不属于任何保留合同：不冒充 C1–C10 的摘要。
                    "sha256": ""}
        # 自定义条件（任务书 ACCEPTANCE）只做结构校验：编号由任务定义，正文不套
        # 历史合同（C1–C10 / V113-xx 只在显式选择合同时逐字校验）。
        problems = []
    else:
        contract = SC.contract_by_name(getattr(args, "contract", "") or
                                       SC.CONTRACT_MODE)
        rows = (SC.release_criteria() if contract["name"] == SC.RELEASE_CONTRACT_ID
                else SC.original_criteria())
        problems = SC.criteria_contract_problems(rows)
    facts = {
        "schema": "copilot-sol-criteria/v1",
        "contract_mode": not args.file,
        "contract": contract["name"],
        "count": len(rows),
        "ids": [str(item.get("id") or "") for item in rows],
        "criteria_sha256": SC.criteria_identity(rows),
        "contract_sha256": contract["sha256"],
        "contract_ok": not problems,
        "problems": problems,
    }
    if args.json:
        print(json.dumps(facts, ensure_ascii=False, indent=1))
    else:
        for item in rows:
            cid = str(item.get("id") or "")
            title = contract["titles"].get(cid.upper(), "")
            label = f"{cid} {title}：" if title else f"{cid}："
            print(f"{label}{item.get('text') or ''}")
        print("")
        print(f"count={facts['count']} contract_ok={facts['contract_ok']}")
        print(f"criteria_sha256={facts['criteria_sha256']}")
        if facts["contract_sha256"]:
            print(f"contract_sha256={facts['contract_sha256']}")
        else:
            print(f"contract={facts['contract']}（自定义条件，无保留合同摘要）")
        if problems:
            print("problems: " + ", ".join(problems))
    return 0 if not problems else 2

def cmd_preflight(args: argparse.Namespace) -> int:
    """FINAL REVIEW 发送前的本地自检：不联网、不读凭据、不写任何文件。

    它把“材料是否够评审、候选是否还是现场、条件是否原合同、请求指纹是否可复算”
    一次问清，避免用一次付费调用去发现本可本地发现的问题（一次性评审的第一道闸）。
    """
    problems: list[str] = []
    facts: dict = {"schema": "copilot-sol-preflight/v1", "mode": "REVIEW"}
    materials = ""
    try:
        materials = read_materials(args.materials)
    except SystemExit as exc:
        problems.append(f"materials:{exc}")
    if materials:
        try:
            SC.validate_materials(materials, "REVIEW")
        except SC.CognitionError as exc:
            problems.append(f"{exc.code}: {exc.detail}")
    candidate = None
    if not args.candidate:
        problems.append("candidate: 缺少 --candidate（REVIEW 必须绑定候选）")
    else:
        try:
            candidate = read_json(args.candidate, "--candidate")
        except SystemExit as exc:
            problems.append(f"candidate: {exc}")
    if isinstance(candidate, dict):
        workspace = str(candidate.get("workspace") or "")
        recorded = str(candidate.get("candidate_sha256") or "")
        if not workspace:
            problems.append("candidate: 缺少 workspace，无法重采集现场")
        else:
            try:
                current = CI.capture(
                    workspace,
                    apk=list((candidate.get("apk_sha256") or {}).keys()),
                    files=list((candidate.get("files") or {}).keys()))
            except CI.CandidateError as exc:
                problems.append(f"candidate: 现场重采集失败：{exc}")
            else:
                live = str(current.get("candidate_sha256") or "")
                facts["candidate"] = {
                    "recorded_sha256": recorded,
                    "live_sha256": live,
                    "equal": live == recorded,
                    "dirty": bool(current.get("dirty")),
                    "changed_files": len(current.get("changed_files") or []),
                }
                if live != recorded:
                    problems.append(
                        "candidate: 传入的候选 JSON 与现场不一致（stale），"
                        "需重新采集后再评审")
                # 与 `review` 保持同一判据：暂存内容既不是 HEAD 也不是工作区时，
                # 身份摘要绑不住它，发送前就应当拒绝（review 侧同样 exit 9）。
                try:
                    mixed = CI.index_worktree_mixed(workspace)
                except CI.CandidateError as exc:
                    problems.append(f"candidate: 暂存区状态不可判定：{exc}")
                else:
                    facts["candidate"]["index_worktree_mixed"] = mixed
                    if mixed:
                        problems.append(
                            "candidate: 暂存区内容未被候选摘要覆盖（index 与工作区"
                            "不一致）：" + ", ".join(mixed)
                            + "；review 会拒绝发送")
    criteria: list[dict] = []
    criteria_arg = str(args.criteria or "").strip()
    rows: list[dict] = []
    if criteria_arg:
        try:
            criteria = load_criteria(criteria_arg)
        except SystemExit as exc:
            problems.append(f"criteria: {exc}")
    # 与 `review` 同一口径：没有显式给条件时不做任何合同校验（review 侧同样
    # criteria=[]）；只有显式条件才参与请求指纹，否则 preflight 显示的
    # request_key 与实际记录身份必然不同。
    if criteria:
        try:
            rows = SC.validate_criteria(criteria)
        except SC.CognitionError as exc:
            problems.append(f"{exc.code}: {exc.detail}")
            rows = []
        # 只有显式选择历史合同（original / v113）才逐字校验正文；任务自定义条件
        # 文件（如 V5.4 ACCEPTANCE 的 C1..Cn）由任务书定义，不套用历史合同文本。
        if rows and criteria_arg.lower() in SC.CONTRACT_MODES:
            problems += [f"criteria: {item}"
                         for item in SC.criteria_contract_problems(rows)]
    requested_mode = criteria_arg.lower() if criteria_arg else "none"
    contract_name = (requested_mode if requested_mode in SC.CONTRACT_MODES
                     else ("custom" if criteria else "none"))
    facts["criteria"] = {
        "mode": contract_name,
        "count": len(rows),
        "criteria_sha256": SC.criteria_identity(rows) if rows else "",
        # 只有显式选择保留合同才有合同摘要；自定义条件（V5.4 ACCEPTANCE 的
        # C1..Cn）由任务书定义，不能显示成 C1–C10 的摘要。
        "contract_sha256": (SC.contract_by_name(contract_name)["sha256"]
                            if contract_name in SC.CONTRACT_MODES else ""),
    }
    try:
        model = SC.resolve_model(args.model)
    except SC.CognitionError as exc:
        problems.append(f"{exc.code}: {exc.detail}")
        model = ""
    images: list[dict] = []
    images_sha = ""
    context = "\n\n".join(args.context)
    # 与 review 同一准入与自动发现口径，否则带图/自动发现的评审请求指纹
    # 会在 preflight 与实际发送之间不一致。
    admission = None
    try:
        admission = admit_visual(
            args, materials=materials, question="", context=context,
            bases=[str((candidate or {}).get("workspace") or ""), os.getcwd()])
    except SystemExit as exc:
        problems.append(f"images: 无法读取图片材料（{exc.code}）")
    if admission is None:
        if not problems:
            problems.append("visual: 视觉准入未通过（见 stderr 错误码）")
    else:
        images, visual, images_sha = admission
        facts["visual_review"] = visual
    facts["images_sha256"] = images_sha
    materials_sha = (hashlib.sha256(materials.encode("utf-8")).hexdigest()
                     if materials else "")
    candidate_sha = str((candidate or {}).get("candidate_sha256") or "")
    facts["materials_sha256"] = materials_sha
    facts["materials_chars"] = len(materials)
    facts["model"] = model
    facts["evidence_presence"] = {
        key: (key in materials) for key in EVIDENCE_MARKERS}
    facts["evidence_missing"] = [
        f"{key}（{label}）" for key, label in EVIDENCE_MARKERS.items()
        if key not in materials]
    extra_problems, extra_facts = _preflight_self_sufficiency(
        materials, candidate=candidate, candidate_sha=candidate_sha,
        prior_review_path=str(getattr(args, "prior_review", "") or ""),
        disposition_path=str(getattr(args, "finding_disposition", "") or ""),
        force=bool(getattr(args, "force", False)),
        reason=str(getattr(args, "reason", "") or ""),
        criteria=rows)
    problems.extend(extra_problems)
    facts.update(extra_facts)
    # 与 review 同一请求身份：上一轮增量上下文摘要纳入可选指纹字段。
    if model and materials:
        facts["request_inputs"] = SC.request_input_facts(
            mode="REVIEW", materials_sha256=materials_sha,
            candidate_sha256=candidate_sha, model=model,
            images_sha256=images_sha,
            context=context, question="", criteria=criteria,
            reasoning_effort=SC.effort_for_model(model),
            review_context_sha256=str(
                facts.get("review_context_sha256") or ""))
        facts["request_key"] = SC.request_key_from_inputs(
            facts["request_inputs"])
    if isinstance(candidate, dict):
        facts["candidate_diff"] = {
            "git_head": candidate.get("git_head", ""),
            "git_branch": candidate.get("git_branch", ""),
            "dirty": bool(candidate.get("dirty")),
            "changed_files": candidate.get("changed_files") or [],
        }
    facts["capability_boundary"] = list(CAPABILITY_BOUNDARY)
    facts["ready"] = not problems
    facts["problems"] = problems
    if args.json:
        print(json.dumps(facts, ensure_ascii=False, indent=1))
    else:
        contract_sha = facts.get("criteria", {}).get("contract_sha256", "")
        contract_label = (contract_sha[:16] + "…" if contract_sha
                          else f"{facts.get('criteria', {}).get('mode', 'none')}"
                               "（无保留合同摘要）")
        print(f"ready={facts['ready']} model={model} "
              f"criteria={facts.get('criteria', {}).get('count', 0)} "
              f"contract={contract_label}")
        if facts.get("candidate"):
            cand = facts["candidate"]
            print(f"candidate equal={cand['equal']} dirty={cand['dirty']} "
                  f"changed={cand['changed_files']} sha={cand['recorded_sha256'][:16]}…")
        if facts.get("request_key"):
            print(f"request_key={facts['request_key']}")
        if facts["evidence_missing"]:
            print("evidence missing: " + "; ".join(facts["evidence_missing"]))
        for item in problems:
            print(f"problem: {item}")
        guidance = facts.get("sufficiency_guidance") or {}
        for item in guidance.get("warnings") or []:
            print(f"guidance: {item}")
        for item in CAPABILITY_BOUNDARY:
            print(f"boundary: {item}")
    return 0 if not problems else 2

def cmd_evidence(args: argparse.Namespace) -> int:
    candidate = CI.capture(args.workspace, apk=args.apk, files=args.file)
    text = json.dumps(candidate, ensure_ascii=False, indent=1)
    if args.out:
        target = os.path.abspath(os.path.expanduser(args.out))
        try:
            os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
            with open(target, "w", encoding="utf-8") as handle:
                handle.write(text + "\n")
        except OSError as exc:
            raise CliFsError(f"证据文件写入失败：{target}：{exc}") from None
        if not args.json:
            print(target)
    if args.json or not args.out:
        print(text)
    return 0

def reconcile_journal(path: str) -> dict:
    """只读对账一份现有 journal，不改写文件、不发送请求、不伪造模型响应。

    返回 success / failure / UNKNOWN 三态；只有可核对终态才不是 UNKNOWN。
    in_flight / response_lost / indeterminate / prepared / 损坏 journal 及
    completed 但记录缺失或不可读都保留 UNKNOWN；原 journal 字节不变。
    """
    target = os.path.abspath(os.path.expanduser(str(path or "")))
    before_sha = _file_sha256(target)
    result: dict = {
        "schema": "copilot-sol-journal-reconcile/v1",
        "journal": target,
        "classification": "UNKNOWN",
        "request_key": "",
        "sent_at": "",
        "request_sha256": "",
        "candidate_sha256": "",
        "materials_sha256": "",
        "requested_model": "",
        "status": "",
        "record_path": "",
        "record_verified": None,
        "raw_reply_sha256": "",
        "auto_resend": 0,
        "problems": [],
        "journal_sha256_before": before_sha,
    }
    state, data, reason = _inspect_journal_file(target)
    if state != "ok" or not isinstance(data, dict):
        result["problems"].append(
            "journal-absent" if state == "absent"
            else f"journal-unusable:{reason or 'invalid'}")
        result["journal_sha256_after"] = _file_sha256(target)
        return result
    status = str(data.get("status") or "")
    result.update({
        "request_key": str(data.get("request_key") or ""),
        "status": status,
        "request_sha256": str(data.get("request_sha256") or ""),
        "candidate_sha256": str(data.get("candidate_sha256") or ""),
        "materials_sha256": str(data.get("materials_sha256") or ""),
        "requested_model": str(data.get("requested_model") or ""),
        "mode": str(data.get("mode") or ""),
        "request_inputs": data.get("request_inputs")
        if isinstance(data.get("request_inputs"), dict) else {},
        "created_at": str(data.get("created_at") or ""),
        "updated_at": str(data.get("updated_at") or ""),
    })
    events = [item for item in data.get("events") or [] if isinstance(item, dict)]
    send_events = [item for item in events if item.get("phase") == "send"]
    if send_events:
        result["sent_at"] = str(send_events[0].get("at") or "")
    else:
        result["sent_at"] = str(data.get("sent_at") or "")
    if not result["request_key"]:
        result["problems"].append("journal-request-key-missing")
    raw = data.get("raw") if isinstance(data.get("raw"), dict) else {}
    result["raw_reply_sha256"] = str(raw.get("reply_sha256") or "")
    result["raw_reply_saved"] = bool(raw.get("reply_text"))
    record_path = str(data.get("record_path") or "")
    result["record_path"] = record_path
    if status == "completed":
        if not record_path or not os.path.isfile(record_path):
            result["problems"].append(
                "completed-record-missing" if not record_path
                else "completed-record-not-found")
        else:
            try:
                with open(record_path, encoding="utf-8") as handle:
                    record = json.load(handle)
            except (OSError, ValueError) as exc:
                result["problems"].append(f"completed-record-unreadable:{exc}")
            else:
                if not isinstance(record, dict):
                    result["problems"].append("completed-record-not-object")
                else:
                    facts = SC.verify_record(record)
                    problems = list(facts.get("problems") or [])
                    mode_value = str(facts.get("mode") or "")
                    if mode_value == "CONSULT":
                        problems.extend(
                            item for item in facts.get("consult_problems") or []
                            if item not in problems)
                    elif mode_value == "REVIEW" and not facts.get("review_ruling_valid"):
                        if "review-ruling-invalid" not in problems:
                            problems.append("review-ruling-invalid")
                    if str(record.get("request_key") or "") != result["request_key"]:
                        problems.append("record-request-key-mismatch")
                    result["record_verified"] = not problems
                    result["record_problems"] = problems
                    result["record_use"] = {
                        "consult_valid": bool(facts.get("consult_valid")),
                        "review_ruling_valid": bool(
                            facts.get("review_ruling_valid")),
                    }
                    if problems:
                        result["classification"] = "failure"
                    else:
                        result["classification"] = "success"
    elif status in ("invalid", "not_sent"):
        result["classification"] = "failure"
    else:
        # prepared / in_flight / response_lost / indeterminate：没有可核对终态，
        # 保留 UNKNOWN，绝不自动重发。
        result["classification"] = "UNKNOWN"
    result["journal_sha256_after"] = _file_sha256(target)
    if before_sha and result["journal_sha256_after"] != before_sha:
        result["problems"].append("journal-changed-during-read")
        result["classification"] = "UNKNOWN"
    return result

def cmd_verify(args: argparse.Namespace) -> int:
    journal_arg = str(getattr(args, "journal", "") or "")
    record_arg = str(getattr(args, "record", "") or "")
    if journal_arg and record_arg:
        raise CliUsageError("verify 的 --record 与 --journal 不能同时使用")
    if not journal_arg and not record_arg:
        raise CliUsageError("verify 必须提供 --record 或 --journal")
    if journal_arg:
        facts = reconcile_journal(journal_arg)
        print(json.dumps(facts, ensure_ascii=False, indent=1))
        return 0 if facts.get("classification") == "success" else 9
    record = read_json(record_arg, "--record")
    stored = (record.get("candidate")
              if isinstance(record.get("candidate"), dict) else None)
    candidate = read_json(args.candidate, "--candidate") if args.candidate else stored
    materials = read_materials(args.materials) if args.materials else None
    if isinstance(record, dict) and record.get("ok") is False:
        # 失败记录走独立的失败证据审计入口：即使证据完整，也不是有效结果，
        # 不能被 CONSULT/REVIEW/缓存/父结论消费；exit 9 保持“非成功结果”。
        audit = SC.verify_failure_record(
            record, candidate=candidate, materials=materials)
        failure_problems = list(audit.get("problems") or [])
        print(json.dumps({
            "record": record_arg,
            "mode": record.get("mode"),
            "verdict": record.get("verdict"),
            "valid": False,
            "problems": ["call-failed", *failure_problems],
            "failure_evidence_valid": bool(
                audit.get("failure_evidence_valid")),
            "failure_problems": failure_problems,
        }, ensure_ascii=False, indent=1))
        return 9
    facts = SC.verify_record(record, candidate=candidate, materials=materials)
    problems = list(facts.get("problems") or [])
    if str(facts.get("mode") or "") == "CONSULT":
        problems.extend(item for item in facts.get("consult_problems") or []
                        if item not in problems)
    elif str(facts.get("mode") or "") == "REVIEW" and \
            not facts.get("review_ruling_valid"):
        if "review-ruling-invalid" not in problems:
            problems.append("review-ruling-invalid")
    if not candidate:
        # REVIEW 必须绑定候选：候选对象缺失就无法判断“审的是不是现在的现场”，
        # 不能静默跳过现场核验。CONSULT 的候选是可选的，没有候选属正常形态。
        if str(record.get("mode") or "").strip().upper() == "REVIEW":
            problems.append("record:no-candidate")
    else:
        # 未显式给 --workspace 时，以候选记录里的工作区为准，避免在错误目录上比对。
        workspace = (args.workspace
                     or str(candidate.get("workspace") or ""))
        if not workspace:
            problems.append("live:workspace-missing")
        else:
            # 现场重采集必须带上原候选绑定的 APK 与显式文件，否则“文件还在不在”
            # 根本没被核验，差异会被漏报。
            apk = list((candidate.get("apk_sha256") or {}).keys())
            files = list((candidate.get("files") or {}).keys())
            try:
                current = CI.capture(workspace, apk=apk, files=files)
            except CI.CandidateError as exc:
                problems.append(f"live:candidate-unavailable:{exc}")
            else:
                problems += [f"live:{item}" for item in
                             CI.compare(candidate, current)["problems"]]
    print(json.dumps({"record": record_arg,
                      "mode": record.get("mode"),
                      "verdict": record.get("verdict"),
                      "valid": not problems,
                      "problems": problems}, ensure_ascii=False, indent=1))
    return 0 if not problems else 9

def cmd_doctor(args: argparse.Namespace) -> int:
    facts: dict = {
        "schema": "copilot-sol-doctor/v1",
        "provider": SC.PROVIDER,
        "models": list(SC.SUPPORTED_MODELS),
        "default_model": SC.resolve_model(""),
        "default_effort": SC.effort_for_model(SC.DEFAULT_MODEL),
        "fallback_models": list(SC.FALLBACK_MODELS),
        "fallback_model": SC.FALLBACK_MODEL,
        "fallback_enabled": SC.fallback_enabled(),
        "fallback_efforts": [SC.effort_for_model(item)
                             for item in SC.FALLBACK_MODELS],
        "max_model_attempts": SC.MAX_MODEL_ATTEMPTS,
        "model_aliases": dict(SC.MODEL_ALIASES),
        "legacy_primary_model": SC.LEGACY_PRIMARY_MODEL,
        "primary_model_history": [
            {"since": "13.0.0", "model": SC.DEFAULT_MODEL},
            {"since": "12.1.0", "model": SC.DEFAULT_MODEL},
            {"since": "11.8.0", "model": SC.ASTRA_MODEL}],
        "reasoning": {"effort": SC.REASONING_EFFORT,
                      "model_efforts": dict(SC.MODEL_REASONING_EFFORTS),
                      "mode": SC.REASONING_MODE,
                      "zero_tool": True},
        "contract": {"count": len(SC.ORIGINAL_CONDITION_IDS),
                     "ids": list(SC.ORIGINAL_CONDITION_IDS),
                     "sha256": SC.ORIGINAL_CONDITIONS_SHA256},
    }
    problems: list[str] = []
    try:
        facts["base_url"] = SC.resolve_base_url()
    except SC.CognitionError as exc:
        facts["base_url"] = ""
        problems.append(exc.code)
    try:
        SC.resolve_api_key()
        facts["credentials_present"] = True
    except SC.CognitionError as exc:
        facts["credentials_present"] = False
        problems.append(exc.code)
    facts["provider_config"] = os.path.isfile(SC.ZCODE_PROVIDER_FILE)
    facts["ok"] = not problems
    facts["problems"] = problems
    print(json.dumps(facts, ensure_ascii=False, indent=1))
    return 0 if not problems else 2

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="copilot_sol.py",
        description="Copilot 调用入口：CONSULT 现场咨询 / FINAL REVIEW 独立评审。")
    sub = parser.add_subparsers(dest="command", required=True)

    consult = sub.add_parser("consult", help="向 Copilot 发起一次现场技术咨询")
    _common_call_args(consult)
    consult.add_argument("--question", default="", help="本次需要判断的事项")
    consult.add_argument(
        "--problem-type", default="auto",
        choices=["auto"] + list(SC.CONSULT_PROBLEM_TYPES),
        help="问题类型（默认 auto 视为 general，不按问题文本分类；显式指定时决定必填输出字段）")
    consult.add_argument(
        "--prior-consult", default="",
        help="父 CONSULT 记录 JSON：把上一轮有效判断关联进本次请求（可选；"
             "不接受 REVIEW 记录）")
    consult.add_argument(
        "--prior-review", default="",
        help="上一轮有效 FINAL REVIEW 记录 JSON：抽取最小参考材料注入本次"
             "CONSULT（findings/根因聚合/下一步/处置；旧判断不是新证据，"
             "不替代本轮独立判断）")
    consult.add_argument(
        "--feedback", default="",
        help="ZCode 执行反馈文件：真实执行结果/变化点/新证据（可选，CONSULT）")
    consult.add_argument(
        "--goal-replace", default="",
        help="显式替代当前有效目标/约束锚点（仅 CONSULT）：保留旧锚点为来源"
             "历史，不靠自由文本关键词推断；普通 --context 在父记录存在时只作"
             "本轮增量，不覆盖稳定锚点")
    consult.add_argument(
        "--partial-event", default="",
        help="首次工程 PARTIAL 事件 JSON：把 event_time/finding_id/evidence 与"
             "本次真实调用的 request_key、模型身份和结果绑定（可选，CONSULT；"
             "带事件时不复用历史缓存）。同一 task_id 在用户级登记区内只能成功"
             "绑定一次，换 --out 不能绕过；事件身份首次登记后冻结；只有确认"
             "未发送的失败可按原身份 --force --reason 重试。校验失败退出码 2")
    consult.set_defaults(func=cmd_consult)

    review = sub.add_parser("review", help="对最终候选发起一次 FINAL REVIEW")
    _common_call_args(review)
    review.add_argument("--criteria", default="",
                        help="强制完成条件：`original`（历史合同 C1–C10）、"
                             "`v113`（V11.3.0 版本化合同）或条件文件"
                             "（JSON 或逐行 `A1: 文本`；保留编号须逐字一致）")
    review.add_argument("--prior-review", default="",
                        help="上一轮有效 FINAL REVIEW 记录 JSON：由工具抽取最小"
                             "增量上下文注入本次请求（旧判断不是新证据）")
    review.add_argument("--finding-disposition", default="",
                        help="上一轮 Finding 处置 JSON 数组（需配 --prior-review；"
                             "resolved 以证据为准，open/reopened 需新证据）")
    review.set_defaults(func=cmd_review)

    criteria_cmd = sub.add_parser(
        "criteria", help="打印保留合同（C1–C10 / V113-xx），或校验条件文件（不联网）")
    criteria_cmd.add_argument("--file", default="",
                              help="要校验的条件文件（省略则打印保留合同）")
    criteria_cmd.add_argument("--contract", default=SC.CONTRACT_MODE,
                              choices=list(SC.CONTRACT_MODES),
                              help="要打印的保留合同：original（C1–C10，默认）"
                                   "或 v113（V11.3.0 版本化合同）")
    criteria_cmd.add_argument("--json", action="store_true")
    criteria_cmd.set_defaults(func=cmd_criteria)

    preflight = sub.add_parser(
        "preflight", help="FINAL REVIEW 发送前自检：材料/候选/条件/请求指纹（不联网）")
    preflight.add_argument("--materials", action="append", default=[],
                           required=True, help="材料文件（可重复；`-` 表示 stdin）")
    preflight.add_argument("--candidate", default="",
                           help="candidate_identity.py 生成的候选身份 JSON")
    preflight.add_argument("--criteria", default="",
                           help="条件文件或保留合同名（`original` / `v113`）；"
                                "省略时与 `review` 一致，不附加任何条件")
    preflight.add_argument("--context", action="append", default=[])
    preflight.add_argument("--model", default="")
    preflight.add_argument("--image", action="append", default=[],
                           help="图片材料（与 review 同一口径，参与请求指纹）")
    preflight.add_argument("--image-note", action="append", default=[])
    preflight.add_argument("--image-auto", action="store_true",
                           help="与 review 一致：从材料中的真实图片路径自动附加")
    preflight.add_argument("--visual", action="store_true",
                           help="与 review 一致：显式声明视觉判断")
    preflight.add_argument("--allow-text-visual", action="store_true")
    preflight.add_argument("--reason", default="")
    preflight.add_argument("--prior-review", default="",
                           help="上一轮 FINAL REVIEW 记录 JSON：检查 Finding 处置、"
                                "新增证据与是否重复评审")
    preflight.add_argument("--finding-disposition", default="",
                           help="上一轮 Findings 处置 JSON 数组")
    preflight.add_argument("--force", action="store_true",
                           help="已有同候选 PASS 时显式重开（需 --reason）")
    preflight.add_argument("--json", action="store_true")
    preflight.set_defaults(func=cmd_preflight)

    evidence = sub.add_parser("evidence", help="计算候选身份摘要")
    evidence.add_argument("--workspace", default=".")
    evidence.add_argument("--apk", action="append", default=[])
    evidence.add_argument("--file", action="append", default=[])
    evidence.add_argument("--out", default="")
    evidence.add_argument("--json", action="store_true")
    evidence.set_defaults(func=cmd_evidence)

    verify = sub.add_parser("verify", help="核验一条调用记录是否有效")
    verify.add_argument("--record", default="")
    verify.add_argument("--journal", default="",
                        help="只读对账一份 journal（不改写、不发送），输出 "
                             "success/failure/UNKNOWN")
    verify.add_argument("--workspace", default="",
                        help="工作区（默认取候选记录里的工作区，其次当前目录）")
    verify.add_argument("--candidate", default="")
    verify.add_argument("--materials", action="append", default=[])
    verify.set_defaults(func=cmd_verify)

    doctor = sub.add_parser("doctor", help="检查 Provider/模型/凭据配置（不联网）")
    doctor.set_defaults(func=cmd_doctor)
    return parser

def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except CliUsageError as exc:
        # 用户输入/参数问题统一退出码 2（与 argparse 和文档一致）。
        print(f"sol-error: {exc}", file=sys.stderr)
        return 2
    except CliFsError as exc:
        # 文件系统/持久化 I/O 失败统一退出码 7：不伪装成用法错误，也不暴露
        # Python traceback。写入失败绝不返回 0。
        print(f"sol-error: cli_io_error: {exc}", file=sys.stderr)
        return 7
    except SC.CognitionError as exc:
        # 失败如实报告；不写任何带 verdict 的记录（C8.11）。
        print(f"sol-error: {exc.code}: {exc.detail}", file=sys.stderr)
        attempts = getattr(exc, "attempts", None)
        if attempts:
            print("attempts: " + json.dumps(attempts, ensure_ascii=False),
                  file=sys.stderr)
        return exc.exit_code
    except CI.CandidateError as exc:
        print(f"candidate-error: {exc}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())

