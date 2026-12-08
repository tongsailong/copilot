#!/usr/bin/env python3
"""GitHub 标准交付协议步骤机（v9.28，C10–C13）。

十二步固定顺序，每一步单独授权、单独留证：

1.  PREFLIGHT        核对最终验收版本（verification_digest/head/files）与工作区
2.  AUTHORIZATION    逐项授权检查（commit/push/pr/merge/delete_branch）
3.  COMMIT           本地提交（只含交付计划内的文件）
4.  PUSH_BRANCH      推送临时功能分支（禁止直推 main 等保护分支）
5.  PULL_REQUEST     创建 PR（目标分支由计划冻结）
6.  CI_VERIFY        等待并核验必需 CI（不跳过、不绕过）
7.  HEAD_BINDING     核对 PR Head SHA == 验收版本
8.  MERGEABILITY     检查可合并性与冲突
9.  MERGE            合并（必须单独 Merge 授权）
10. REMOTE_VERIFY    核验目标分支 / Merge Commit / 真实远端状态
11. CLEANUP          只清理本任务创建且已确认合并的本地/远端临时分支
12. REPORT           输出交付报告与最终交付包（ChatGPT 回传能力如实标注）

边界：

* 每步只接受结构化结果，不凭文字报告宣布远端成功；
* 验收版本变化后旧证据一律失效（`binding_stale`）；
* 未合并时保留承载交付的分支；归属不明/他人分支永不删除；
* 本模块只操作显式注入的 adapter（真实 CLI 或测试替身），不内置任何网络客户端。
"""

from __future__ import annotations

import os
import subprocess

import dot_store as STORE

SCHEMA = "copilot-dot-delivery-steps/v1"
AUTHORIZATION_ACTIONS = ("commit", "push", "pr", "merge", "delete_branch",
                         "release", "deploy")
# C10 要求逐个检查 Commit/Push/PR/Merge/Release/Deploy 权限。前四项与
# delete_branch 属十二步主体；Release/Deploy 是十二步之后的独立扩展：
# 同样逐项授权，未授权就停在边界，不由十二步流程代劳。
EXTENSION_STEPS = ("RELEASE", "DEPLOY")
CORE_ACTIONS = ("commit", "push", "pr", "merge")
STEPS = (
    "PREFLIGHT", "AUTHORIZATION", "COMMIT", "PUSH_BRANCH", "PULL_REQUEST",
    "CI_VERIFY", "HEAD_BINDING", "MERGEABILITY", "MERGE", "REMOTE_VERIFY",
    "CLEANUP", "REPORT",
)
PROTECTED_BRANCHES = ("main", "master", "release", "production", "prod")
MAX_ATTEMPTS = {
    "COMMIT": 2, "PUSH_BRANCH": 2, "PULL_REQUEST": 2,
    "CI_VERIFY": 2, "MERGE": 1, "CLEANUP": 2,
}
PACKAGE_SCHEMA = "copilot-dot-delivery-package/v1"


def delivery_dir(root: str | None = None) -> str:
    """root 是 Dot 存储根（`.copilot-tasks/.dot`），与 registry/bridge 一致。"""
    return os.path.join(root or STORE.dot_root(), "delivery")


def ledger_path(root: str | None, task_id: str) -> str:
    return os.path.join(delivery_dir(root), f"{task_id}.json")


def load_ledger(root: str | None, task_id: str) -> dict:
    return STORE.load_json(ledger_path(root, task_id), {})


def save_ledger(root: str | None, ledger: dict) -> str:
    ledger["updated_at"] = STORE.now_iso()
    STORE.ensure_dir(delivery_dir(root))
    return STORE.write_json_atomic(ledger_path(root, ledger["task_id"]), ledger)


def _sha(value) -> str:
    return STORE.sha256_text(STORE.canonical_json(value))


def _require_step(step: str) -> str:
    step = str(step or "").upper()
    if step not in STEPS:
        raise STORE.DotError(f"未知交付步骤：{step}（合法值：{', '.join(STEPS)}）")
    return step


def plan(root: str | None = None, *, task_id: str, workspace: str,
         repo: str, target_branch: str, feature_branch: str,
         remote: str = "origin", files=None, candidate=None,
         protected=None, host: str = "github") -> dict:
    """冻结交付候选与步骤清单；只建计划，不执行任何 Git 动作。"""
    if not str(task_id or "").strip():
        raise STORE.DotError("交付计划必须绑定 task_id")
    if not feature_branch or feature_branch == target_branch:
        raise STORE.DotError("临时功能分支不能等于目标分支")
    if target_branch in PROTECTED_BRANCHES and \
            feature_branch in PROTECTED_BRANCHES:
        raise STORE.DotError("临时功能分支不能是保护分支")
    existing = load_ledger(root, task_id)
    if existing and existing.get("binding") == (candidate or {}):
        return {"created": False, "reused": True, "ledger": existing,
                "reason": "binding_unchanged"}
    ledger = {
        "schema": SCHEMA,
        "task_id": task_id,
        "host": host,
        "workspace": os.path.realpath(workspace),
        "repo": repo,
        "remote": remote,
        # 远端名与远端状态分开存：REMOTE_VERIFY 会把核对结果写进 remote，
        # 之后 CLEANUP 仍需要远端名来删分支。
        "remote_name": remote,
        "target_branch": target_branch,
        "feature_branch": feature_branch,
        "files": [str(item) for item in (files or [])],
        "binding": dict(candidate or {}),
        "protected_branches": list(protected or PROTECTED_BRANCHES),
        "authorization": {key: {"state": "NOT_AUTHORIZED"}
                          for key in AUTHORIZATION_ACTIONS},
        "steps": {
            step: {"step": step, "state": "PENDING", "attempts": 0,
                   "result": {}, "evidence": [], "blocked_by": "",
                   "reason": "", "at": ""}
            for step in STEPS},
        "created_at": STORE.now_iso(),
        "history": [],
    }
    save_ledger(root, ledger)
    return {"created": True, "reused": False, "ledger": ledger,
            "reason": "planned"}


def _ledger(root: str | None, task_id: str) -> dict:
    ledger = load_ledger(root, task_id)
    if not ledger:
        raise STORE.DotError(f"任务 {task_id} 还没有交付计划")
    return ledger


def _remote_name(ledger: dict) -> str:
    """取远端名。REMOTE_VERIFY 会把核对结果写回 ledger["remote"]，所以优先
    用计划时冻结的 remote_name；老账本没有该字段时才回退到 remote 字符串。"""
    name = ledger.get("remote_name")
    if isinstance(name, str) and name:
        return name
    legacy = ledger.get("remote")
    if isinstance(legacy, str) and legacy:
        return legacy
    return "origin"


def authorize(root: str | None = None, *, task_id: str, action: str,
              by: str, note: str) -> dict:
    """逐项登记授权。`by` 必须是 user 且理由 ≥8 字；调用方自述，不是凭据。"""
    action = str(action or "").lower()
    if action not in AUTHORIZATION_ACTIONS:
        raise STORE.DotError(
            "授权动作只能是 " + "/".join(AUTHORIZATION_ACTIONS))
    if str(by or "") != "user":
        raise STORE.DotError("只有用户授权（by=user）可以登记")
    if len(str(note or "").strip()) < 8:
        raise STORE.DotError("授权必须记录至少 8 字说明（对象/范围/条件）")
    ledger = _ledger(root, task_id)
    ledger["authorization"][action] = {
        "state": "AUTHORIZED", "by": by, "note": str(note).strip()[:500],
        "at": STORE.now_iso(),
    }
    ledger.setdefault("history", []).append(
        {"at": STORE.now_iso(), "event": "authorized", "action": action})
    save_ledger(root, ledger)
    return {"action": action, "authorized": True,
            "authorization": ledger["authorization"][action]}


def _bound(ledger: dict, acceptance: dict | None) -> tuple[bool, str]:
    if acceptance is None:
        return True, ""
    current = dict(acceptance or {})
    if ledger.get("binding") != current:
        return False, ("验收版本已变化：交付计划绑定的候选与当前不一致，"
                       "旧证据失效，必须重新生成交付计划")
    return True, ""


def status(root: str | None = None, *, task_id: str) -> dict:
    ledger = _ledger(root, task_id)
    counts: dict[str, int] = {}
    for step in STEPS:
        state_value = str((ledger["steps"].get(step) or {}).get("state"))
        counts[state_value] = counts.get(state_value, 0) + 1
    done = all(str((ledger["steps"].get(step) or {}).get("state")) == "DONE"
               for step in STEPS[:-1])
    return {"task_id": task_id, "repo": ledger.get("repo"),
            "target_branch": ledger.get("target_branch"),
            "feature_branch": ledger.get("feature_branch"),
            "authorization": {key: value.get("state") for key, value
                              in ledger.get("authorization", {}).items()},
            "steps": {step: (ledger["steps"].get(step) or {}).get("state")
                      for step in STEPS},
            "extensions": {step: (row or {}).get("state")
                           for step, row in (ledger.get("extensions") or {}).items()},
            "counts": counts, "delivery_complete": done}


def _gate(ledger: dict, step: str, action: str, *, soft: bool = False) -> str:
    """授权在前、顺序在后。soft=True 时顺序未满足只返回原因，不抛异常。"""
    if action:
        auth = (ledger.get("authorization") or {}).get(action) or {}
        if str(auth.get("state") or "") != "AUTHORIZED":
            raise STORE.DotNeedsUser(
                f"{step} 需要用户单独授权 {action}："
                f"dot_control.py delivery-authorize --task-id <id> "
                f"--action {action} --by user --note '<对象/范围/条件>'")
    index = STEPS.index(step)
    for previous in STEPS[:index]:
        state_value = str((ledger["steps"].get(previous) or {}).get("state"))
        if state_value not in ("DONE", "SKIPPED"):
            reason = (f"步骤顺序不允许：{step} 之前必须完成 {previous}"
                      f"（当前 {state_value}）")
            if soft:
                return reason
            raise STORE.DotConflict(reason)
    return ""


def _record(ledger: dict, step: str, *, state_value: str, result=None,
            evidence=None, blocked_by: str = "", reason: str = "") -> dict:
    row = ledger["steps"][step]
    row.update({"state": state_value, "result": result or {},
                "blocked_by": blocked_by, "reason": reason,
                "at": STORE.now_iso()})
    if evidence:
        row["evidence"] = list(row.get("evidence") or []) + list(evidence)
    ledger.setdefault("history", []).append(
        {"at": row["at"], "step": step, "state": state_value,
         "blocked_by": blocked_by, "reason": _clip(reason, 300)})
    ledger["history"] = ledger["history"][-80:]
    return row


def _clip(text: str, limit: int) -> str:
    text = str(text or "").strip()
    return text if len(text) <= limit else text[:limit] + "…"


def execute(root: str | None = None, *, task_id: str, step: str,
            adapter, acceptance: dict | None = None,
            pr_number: int | str = 0, merge_method: str = "squash",
            workspace: str = "") -> dict:
    """执行一个交付步骤；幂等：已 DONE 的步骤直接返回既有结果。"""
    step = _require_step(step)
    ledger = _ledger(root, task_id)
    ok, why = _bound(ledger, acceptance)
    if not ok:
        raise STORE.DotConflict(why)
    row = ledger["steps"][step]
    if row.get("state") == "DONE" and step != "REPORT":
        return {"step": step, "state": "DONE", "reused": True,
                "result": row.get("result") or {}, "attempts": row.get("attempts")}
    limit = MAX_ATTEMPTS.get(step, 3)
    if int(row.get("attempts") or 0) >= limit:
        raise STORE.DotNeedsUser(
            f"{step} 已尝试 {row.get('attempts')} 次达到上限：停止重试，"
            "由用户决定下一步（不无限循环、不擅自扩大授权）")
    row["attempts"] = int(row.get("attempts") or 0) + 1
    ledger["steps"][step] = row
    if workspace:
        ledger["workspace"] = os.path.realpath(workspace)

    if step == "PREFLIGHT":
        state = adapter.preflight(ledger)
        if not state.get("ok"):
            _record(ledger, step, state_value="BLOCKED",
                    result=state, blocked_by="preflight",
                    reason=str(state.get("reason") or ""))
            save_ledger(root, ledger)
            return {"step": step, "state": "BLOCKED", "result": state}
        if str(state.get("branch") or "") in ledger["protected_branches"]:
            _record(ledger, step, state_value="BLOCKED", result=state,
                    blocked_by="protected_branch",
                    reason="当前在保护分支上：不得直推，先建临时功能分支")
            save_ledger(root, ledger)
            return {"step": step, "state": "BLOCKED", "result": state}
        _record(ledger, step, state_value="DONE", result=state)
        save_ledger(root, ledger)
        return {"step": step, "state": "DONE", "result": state}

    if step == "AUTHORIZATION":
        needed = {action: action for action in CORE_ACTIONS}
        missing = []
        plan_steps = []
        for action in AUTHORIZATION_ACTIONS:
            state_value = str((ledger["authorization"].get(action) or {})
                              .get("state") or "NOT_AUTHORIZED")
            plan_steps.append({"action": action, "state": state_value})
            if action in needed and state_value != "AUTHORIZED":
                missing.append(action)
        # Release/Deploy 不在十二步主体内，但同样是必须逐项授权的动作：
        # 未授权就永远停在边界，未声明就不执行。
        post_delivery = {
            action: {"state": str((ledger["authorization"].get(action) or {})
                                  .get("state") or "NOT_AUTHORIZED"),
                     "note": "十二步之后的独立扩展，需单独授权；未授权不执行"}
            for action in ("release", "deploy")}
        result = {"per_action": plan_steps,
                  "missing": missing,
                  "post_delivery": post_delivery,
                  "note": ("未授权的动作停在边界，不执行；已授权的不重复索取")}
        _record(ledger, step,
                state_value="BLOCKED" if missing else "DONE",
                result=result, blocked_by="authorization" if missing else "",
                reason=("缺授权：" + "、".join(missing)) if missing else "")
        save_ledger(root, ledger)
        return {"step": step, "state": "BLOCKED" if missing else "DONE",
                "result": result}

    if step == "COMMIT":
        _gate(ledger, step, "commit")
        # 外部已提交、本地未落账：先只读核对 HEAD 是否已是计划的提交，
        # 命中就记 DONE（reconciled），绝不重复提交。
        probe = getattr(adapter, "commit_present", None)
        if callable(probe):
            before = probe(ledger)
            if before.get("sha"):
                ledger["commit_sha"] = str(before["sha"])
                _record(ledger, step, state_value="DONE",
                        result={"reconciled": True, "sha": before["sha"],
                                "observed": before},
                        evidence=before.get("evidence"))
                save_ledger(root, ledger)
                return {"step": step, "state": "DONE",
                        "reconciled": True, "result": before}
        result = adapter.commit(ledger)
        if not result.get("sha"):
            _record(ledger, step, state_value="FAILED", result=result,
                    reason="提交没有产生 SHA")
            save_ledger(root, ledger)
            return {"step": step, "state": "FAILED", "result": result}
        ledger["commit_sha"] = str(result["sha"])
        _record(ledger, step, state_value="DONE", result=result,
                evidence=result.get("evidence"))
        save_ledger(root, ledger)
        return {"step": step, "state": "DONE", "result": result}

    if step == "PUSH_BRANCH":
        _gate(ledger, step, "push")
        if ledger["feature_branch"] in ledger["protected_branches"]:
            raise STORE.DotError("拒绝推送保护分支（不得绕过 PR）")
        result = adapter.push(ledger)
        if not result.get("ok"):
            _record(ledger, step, state_value="BLOCKED", result=result,
                    blocked_by=str(result.get("blocked_by") or "push_failed"),
                    reason=str(result.get("reason") or ""))
            save_ledger(root, ledger)
            return {"step": step, "state": "BLOCKED", "result": result}
        if str(result.get("remote_sha") or "") != str(ledger.get("commit_sha") or ""):
            _record(ledger, step, state_value="BLOCKED", result=result,
                    blocked_by="remote_sha_mismatch",
                    reason="远端分支 SHA 与本地提交不一致")
            save_ledger(root, ledger)
            return {"step": step, "state": "BLOCKED", "result": result}
        ledger["remote_branch_sha"] = str(result.get("remote_sha") or "")
        _record(ledger, step, state_value="DONE", result=result,
                evidence=result.get("evidence"))
        save_ledger(root, ledger)
        return {"step": step, "state": "DONE", "result": result}

    if step == "PULL_REQUEST":
        _gate(ledger, step, "pr")
        # 外部已开 PR、本地未落账：先只读按 head 分支查同一 PR，命中就复用，
        # 不再创建一个重复 PR。
        probe = getattr(adapter, "find_pr", None)
        if callable(probe):
            before = probe(ledger)
            expected = str(ledger.get("commit_sha") or "")
            head = str(before.get("head_sha") or "")
            if before.get("number") and (not expected or not head
                                         or head == expected):
                ledger["pr"] = {"number": before.get("number"),
                                "url": str(before.get("url") or ""),
                                "head_sha": head}
                _record(ledger, step, state_value="DONE",
                        result={"reconciled": True, "observed": before},
                        evidence=before.get("evidence"))
                save_ledger(root, ledger)
                return {"step": step, "state": "DONE",
                        "reconciled": True, "result": before}
        result = adapter.create_pr(ledger)
        if not result.get("number"):
            _record(ledger, step, state_value="BLOCKED", result=result,
                    blocked_by="pr_failed", reason=str(result.get("reason") or ""))
            save_ledger(root, ledger)
            return {"step": step, "state": "BLOCKED", "result": result}
        ledger["pr"] = {"number": result.get("number"),
                        "url": str(result.get("url") or ""),
                        "head_sha": str(result.get("head_sha") or "")}
        _record(ledger, step, state_value="DONE", result=result,
                evidence=result.get("evidence"))
        save_ledger(root, ledger)
        return {"step": step, "state": "DONE", "result": result}

    if step == "CI_VERIFY":
        _gate(ledger, step, "")
        number = pr_number or (ledger.get("pr") or {}).get("number") or 0
        result = adapter.ci_status(ledger, number)
        state_value = str(result.get("state") or "")
        if state_value == "PASSED":
            _record(ledger, step, state_value="DONE", result=result,
                    evidence=result.get("evidence"))
        elif state_value in ("PENDING", "QUEUED", "IN_PROGRESS"):
            _record(ledger, step, state_value="WAITING", result=result,
                    blocked_by="ci_pending", reason="必需 CI 尚未完成")
        else:
            _record(ledger, step, state_value="BLOCKED", result=result,
                    blocked_by="ci_failed",
                    reason="必需 CI 未通过：不得跳过或越权合并")
        save_ledger(root, ledger)
        return {"step": step,
                "state": ledger["steps"][step]["state"], "result": result}

    if step == "HEAD_BINDING":
        _gate(ledger, step, "")
        number = pr_number or (ledger.get("pr") or {}).get("number") or 0
        result = adapter.pr_head(ledger, number)
        head = str(result.get("head_sha") or "")
        expected = str(ledger.get("commit_sha") or "")
        if not head or head != expected:
            _record(ledger, step, state_value="BLOCKED", result=result,
                    blocked_by="head_mismatch",
                    reason=(f"PR Head SHA {head[:12] or '-'} 与验收版本 "
                            f"{expected[:12] or '-'} 不一致"))
            save_ledger(root, ledger)
            return {"step": step, "state": "BLOCKED", "result": result}
        ledger["pr"]["head_sha"] = head
        _record(ledger, step, state_value="DONE", result=result)
        save_ledger(root, ledger)
        return {"step": step, "state": "DONE", "result": result}

    if step == "MERGEABILITY":
        _gate(ledger, step, "")
        number = pr_number or (ledger.get("pr") or {}).get("number") or 0
        result = adapter.mergeability(ledger, number)
        if result.get("conflicts") or not result.get("mergeable"):
            _record(ledger, step, state_value="BLOCKED", result=result,
                    blocked_by="not_mergeable", reason="存在冲突或不可合并")
            save_ledger(root, ledger)
            return {"step": step, "state": "BLOCKED", "result": result}
        _record(ledger, step, state_value="DONE", result=result)
        save_ledger(root, ledger)
        return {"step": step, "state": "DONE", "result": result}

    if step == "MERGE":
        _gate(ledger, step, "merge")
        number = pr_number or (ledger.get("pr") or {}).get("number") or 0
        # 外部已成功、本地未落账：先只读核对远端 PR 状态，绝不盲目重复合并。
        probe = getattr(adapter, "pr_merged", None)
        if callable(probe):
            before = probe(ledger, number)
            if before.get("merged"):
                ledger["merge_commit"] = str(before.get("merge_commit") or "")
                _record(ledger, step, state_value="DONE",
                        result={"merged": True, "reconciled": True,
                                "merge_commit": ledger["merge_commit"],
                                "observed": before},
                        evidence=before.get("evidence"))
                save_ledger(root, ledger)
                return {"step": step, "state": "DONE",
                        "reconciled": True, "result": before}
        result = adapter.merge(ledger, number, merge_method)
        if not result.get("merged"):
            _record(ledger, step, state_value="BLOCKED", result=result,
                    blocked_by="merge_failed",
                    reason=str(result.get("reason") or "合并未成功：保留证据分支"))
            save_ledger(root, ledger)
            return {"step": step, "state": "BLOCKED", "result": result}
        ledger["merge_commit"] = str(result.get("merge_commit") or "")
        _record(ledger, step, state_value="DONE", result=result,
                evidence=result.get("evidence"))
        save_ledger(root, ledger)
        return {"step": step, "state": "DONE", "result": result}

    if step == "REMOTE_VERIFY":
        reason = _gate(ledger, step, "", soft=True)
        if reason:
            _record(ledger, step, state_value="BLOCKED", result={},
                    blocked_by="order_not_met", reason=reason)
            save_ledger(root, ledger)
            return {"step": step, "state": "BLOCKED", "reason": reason}
        result = adapter.remote_state(ledger)
        expected = str(ledger.get("merge_commit") or ledger.get("commit_sha") or "")
        verified = bool(result.get("ok")) and (
            str(result.get("target_head") or "") == expected
            or bool(result.get("merge_commit_present")))
        ledger["remote"] = {"target_head": str(result.get("target_head") or ""),
                            "verified": verified,
                            "observed_at": STORE.now_iso()}
        _record(ledger, step, state_value="DONE" if verified else "BLOCKED",
                result=result,
                blocked_by="" if verified else "remote_mismatch",
                reason="" if verified else "目标分支真实远端状态未达预期")
        save_ledger(root, ledger)
        return {"step": step, "state": "DONE" if verified else "BLOCKED",
                "result": result}

    if step == "CLEANUP":
        reason = _gate(ledger, step, "delete_branch", soft=True)
        if reason:
            _record(ledger, step, state_value="BLOCKED", result={},
                    blocked_by="not_merged", reason=reason)
            save_ledger(root, ledger)
            return {"step": step, "state": "BLOCKED", "reason": reason}
        if not bool((ledger.get("remote") or {}).get("verified")):
            _record(ledger, step, state_value="BLOCKED", result={},
                    blocked_by="not_merged",
                    reason="未确认合并前不得删除承载交付的分支")
            save_ledger(root, ledger)
            return {"step": step, "state": "BLOCKED"}
        result = adapter.cleanup(ledger)
        ledger["cleanup"] = result
        states = [row.get("state") for row in result.get("branches") or []]
        done = bool(states) and all(value in ("DELETED", "ABSENT")
                                    for value in states)
        _record(ledger, step, state_value="DONE" if done else "PARTIAL",
                result=result,
                reason="" if done else "部分分支保留：归属不明或未确认合并不删")
        save_ledger(root, ledger)
        return {"step": step, "state": "DONE" if done else "PARTIAL",
                "result": result}

    if step == "REPORT":
        _gate(ledger, step, "")
        package = build_package(root, task_id=task_id)
        _record(ledger, step, state_value="DONE", result={
            "package_schema": package.get("schema"),
            "delivery_complete": package.get("delivery_complete")})
        save_ledger(root, ledger)
        return {"step": step, "state": "DONE", "package": package}

    raise STORE.DotError(f"步骤 {step} 没有实现")  # pragma: no cover


def execute_post_delivery(root: str | None = None, *, task_id: str,
                          step: str, adapter, acceptance: dict | None = None,
                          reason: str = "") -> dict:
    """十二步之后的 Release/Deploy 扩展：逐项授权、逐项留证。

    独立于十二步协议，避免把「合并完成」当成「已发布/已部署」：

    * 需要 REPORT 步骤 DONE 且候选未变化；
    * 需要该动作自己的用户授权（release / deploy）；
    * adapter 未实现该动作时记 UNAVAILABLE，绝不声明已发布或已部署。
    """
    step = str(step or "").upper()
    if step not in EXTENSION_STEPS:
        raise STORE.DotError(
            f"扩展步骤只能是 {'/'.join(EXTENSION_STEPS)}（十二步主体见 delivery-step）")
    ledger = _ledger(root, task_id)
    ok, why = _bound(ledger, acceptance)
    if not ok:
        raise STORE.DotConflict(why)
    extensions = ledger.setdefault("extensions", {})
    row = extensions.setdefault(step, {"step": step, "state": "PENDING",
                                       "result": {}, "reason": "", "at": ""})
    if row.get("state") == "DONE":
        return {"step": step, "state": "DONE", "reused": True,
                "result": row.get("result") or {}}
    if str((ledger["steps"].get("REPORT") or {}).get("state")) != "DONE":
        raise STORE.DotConflict("交付报告未完成：不得进入 Release/Deploy 扩展")
    action = step.lower()
    auth = (ledger.get("authorization") or {}).get(action) or {}
    if str(auth.get("state") or "") != "AUTHORIZED":
        raise STORE.DotNeedsUser(
            f"{step} 需要用户单独授权 {action}："
            f"dot_control.py delivery-authorize --task-id <id> "
            f"--action {action} --by user --note '<对象/范围/条件>'")
    runner = getattr(adapter, action, None)
    if not callable(runner):
        row.update({"state": "UNAVAILABLE", "at": STORE.now_iso(),
                    "reason": "adapter 未实现该动作：不得声明已发布或已部署"})
        save_ledger(root, ledger)
        return {"step": step, "state": "UNAVAILABLE",
                "reason": row["reason"]}
    result = runner(ledger)
    if not result.get("ok"):
        row.update({"state": "BLOCKED", "result": result,
                    "reason": str(result.get("reason") or ""),
                    "at": STORE.now_iso()})
        save_ledger(root, ledger)
        return {"step": step, "state": "BLOCKED", "result": result}
    row.update({"state": "DONE", "result": result, "reason": "",
                "evidence": result.get("evidence"), "at": STORE.now_iso()})
    ledger.setdefault("history", []).append(
        {"at": row["at"], "step": step, "state": "DONE",
         "blocked_by": "", "reason": _clip(reason, 300)})
    save_ledger(root, ledger)
    return {"step": step, "state": "DONE", "result": result}


def build_package(root: str | None = None, *, task_id: str,
                  loop: dict | None = None, state: dict | None = None,
                  responsibility: dict | None = None) -> dict:
    """最终交付包（C13）：只写真实证据，未验证项与回传能力如实标注。"""
    ledger = load_ledger(root, task_id)
    events = []
    try:
        import dot_events as EV
        events = EV.timeline(root, task_id=task_id, limit=200)
    except (STORE.DotError, ImportError):
        events = []
    steps = (ledger.get("steps") or {})
    push = (steps.get("PUSH_BRANCH") or {}).get("result") or {}
    pr = (steps.get("PULL_REQUEST") or {}).get("result") or {}
    ci = (steps.get("CI_VERIFY") or {}).get("result") or {}
    merge = (steps.get("MERGE") or {}).get("result") or {}
    cleanup = (steps.get("CLEANUP") or {}).get("result") or {}
    remote = ledger.get("remote") or {}
    not_verified = []
    for step in STEPS[:-1]:
        if str((steps.get(step) or {}).get("state")) != "DONE":
            not_verified.append(f"{step}: {(steps.get(step) or {}).get('state')}"
                                f" {(steps.get(step) or {}).get('reason') or ''}")
    delivery_complete = bool(ledger.get("merge_commit")) and bool(
        remote.get("verified")) and not not_verified
    package = {
        "schema": PACKAGE_SCHEMA,
        "task_id": task_id,
        "generated_at": STORE.now_iso(),
        "repo": ledger.get("repo") or "",
        "target_branch": ledger.get("target_branch") or "",
        "feature_branch": ledger.get("feature_branch") or "",
        "original_objective": str((state or {}).get("goal") or ""),
        "completion_conditions": [
            {"criterion_id": row.get("criterion_id"),
             "description": row.get("description"),
             "status": row.get("status")}
            for row in (((state or {}).get("contract") or {}).get("criteria")
                        or [])],
        "copilot_review": {"post_pass": (loop or {}).get("post_pass") or {},
                           "delivery_plan": ((loop or {}).get("post_pass")
                                             or {}).get("delivery_plan") or {}},
        "zcode_report": {"rounds": (loop or {}).get("rounds") or [],
                         "changed_files": (loop or {}).get("changed_files") or []},
        "git_evidence": {
            "commit_sha": str(ledger.get("commit_sha") or ""),
            "push": {"ok": bool(push.get("ok")),
                     "remote_sha": str(push.get("remote_sha") or "")},
            "pr": {"number": pr.get("number"), "url": pr.get("url") or "",
                   "head_sha": str(pr.get("head_sha") or "")},
            "ci": {"state": ci.get("state") or "",
                   "checks": ci.get("checks") or []},
            "merge": {"merged": bool(merge.get("merged")),
                      "merge_commit": str(ledger.get("merge_commit") or "")},
            "remote": remote,
            "cleanup": cleanup,
        },
        "responsibility": {
            "responsibility_id": str((responsibility or {}).get(
                "responsibility_id") or ""),
            "state": str((responsibility or {}).get("state") or ""),
        },
        "activity_timeline": [
            {"event_type": row.get("event_type"), "result": row.get("result"),
             "at": row.get("at")} for row in events],
        "delivery_complete": delivery_complete,
        "extensions": ledger.get("extensions") or {},
        "not_verified": not_verified,
        "chatgpt_return": chatgpt_return_capability(root),
    }
    package["package_sha256"] = _sha(package)
    for key, value in package.items():
        if key == "package_sha256":
            continue
        if isinstance(value, str) and len(value) > 20000:
            package[key] = value[:20000] + "…"
    return package


def chatgpt_return_capability(root: str | None = None) -> dict:
    """调查真实回传渠道；默认 NOT_AVAILABLE，不虚构成功、不把 Dot 当 ChatGPT。"""
    config = {}
    try:
        config = STORE.load_json(
            os.path.join(root or STORE.dot_root(), "config.json"), {})
    except (STORE.DotError, OSError):
        config = {}
    channel = str(config.get("chatgpt_return_channel") or "").strip()
    # 渠道调查结论要可复核：逐条列出查过什么、结果如何，而不是只给一个默认值。
    investigated = [
        {"channel": "dot/config.json:chatgpt_return_channel",
         "result": "configured" if channel else "not_configured"},
        {"channel": "dot-activity", "result": "not_chatgpt_receipt"},
        {"channel": "zcode-session-report", "result": "manual_relay_only"},
        {"channel": "new-provider-or-account", "result": "not_authorized"},
    ]
    if not channel:
        return {
            "state": "NOT_AVAILABLE",
            "reason": ("未发现授权的程序化 ChatGPT 回传渠道：Dot Activity 不是 ChatGPT "
                       "回执，新增 Provider/账户或向外部服务提交非公开内容都需单独授权；"
                       "本机制只通过当前正式结果通道（ZCode 会话报告）输出，由用户转交"),
            "available_channel": "zcode-session-report（人工转交，非程序化回传）",
            "investigated": investigated,
            # 证据上限：本机只能核实本地配置与本地账本，不能核实外部服务能力。
            "verification_ceiling": ("本机只核对了本地配置与账本；外部服务是否具备回传"
                                     "能力无法从本机验证，因此只能标 NOT_AVAILABLE"),
            "dot_activity_is_not_chatgpt_receipt": True,
        }
    return {
        "state": "CONFIGURED_UNVERIFIED",
        "channel": channel,
        "reason": "已登记回传渠道名，但本轮未执行真实回传；未经实测不宣称成功",
        "investigated": investigated,
        "dot_activity_is_not_chatgpt_receipt": True,
    }


def render_report(package: dict) -> str:
    """把交付包渲染为可粘贴的报告（不含任何未验证的成功声明）。"""
    git = package.get("git_evidence") or {}
    lines = [
        "# 最终交付报告",
        "",
        f"- task_id：{package.get('task_id')}",
        f"- repo：{package.get('repo')}（{package.get('target_branch')} ← "
        f"{package.get('feature_branch')}）",
        f"- commit：{git.get('commit_sha') or '（无）'}",
        f"- push：{git.get('push', {}).get('remote_sha') or '（无）'}",
        f"- PR：#{git.get('pr', {}).get('number') or '-'} "
        f"{git.get('pr', {}).get('url') or ''}",
        f"- CI：{git.get('ci', {}).get('state') or '（未核验）'}",
        f"- merge commit：{(git.get('merge') or {}).get('merge_commit') or '（无）'}",
        f"- 远端核验：{json_dumps(git.get('remote') or {})}",
        f"- 分支清理：{json_dumps(git.get('cleanup') or {})}",
        f"- 交付完成：{package.get('delivery_complete')}",
        "",
        "## 未验证项",
        *([f"- {item}" for item in package.get("not_verified") or []]
          or ["- （无）"]),
        "",
        "## ChatGPT 回传能力",
        f"- {json_dumps(package.get('chatgpt_return') or {})}",
    ]
    return "\n".join(lines)


def json_dumps(value) -> str:
    import json
    return json.dumps(value, ensure_ascii=False)


# ── 真实 CLI adapter（只被显式调用时执行） ──────────────────────────────────
class GitCliAdapter:
    """真实 git/gh 适配器；所有命令只作用于计划冻结的仓库与分支。"""

    def __init__(self, runner=None, timeout: int = 120):
        self.runner = runner or self._run
        self.timeout = timeout

    def _run(self, workspace: str, argv: list[str]) -> tuple[int, str, str]:
        proc = subprocess.run(argv, cwd=workspace, capture_output=True,
                              text=True, timeout=self.timeout)
        return proc.returncode, proc.stdout or "", proc.stderr or ""

    def _git(self, workspace: str, *args: str) -> tuple[int, str, str]:
        return self.runner(workspace, ["git", *args])

    def preflight(self, ledger: dict) -> dict:
        workspace = ledger["workspace"]
        code, head, _ = self._git(workspace, "rev-parse", "HEAD")
        code_b, branch, _ = self._git(workspace, "rev-parse", "--abbrev-ref",
                                      "HEAD")
        code_s, status, _ = self._git(workspace, "status", "--porcelain")
        return {"ok": code == 0 and code_b == 0,
                "head": head.strip(), "branch": branch.strip(),
                "dirty": len([line for line in status.splitlines() if line]),
                "files_expected": ledger.get("files") or [],
                "reason": "" if code == 0 else "无法读取 Git 现场"}

    def commit_present(self, ledger: dict) -> dict:
        """只读核对 HEAD 是否已是计划中的提交（外部成功、本地未落账）。

        判据同时要求：HEAD 提交标题等于计划消息，且计划文件已无未提交改动。
        任一不满足都返回空，交给正常提交路径，绝不猜测成功。
        """
        workspace = ledger["workspace"]
        message = str(ledger.get("message") or f"deliver {ledger['task_id']}")
        code, subject, _ = self._git(workspace, "log", "-1", "--format=%s")
        if code != 0 or subject.strip() != message:
            return {}
        files = [item for item in ledger.get("files") or []]
        if files:
            code_s, status, _ = self._git(workspace, "status", "--porcelain",
                                          "--", *files)
            if code_s != 0 or [line for line in status.splitlines() if line]:
                return {}
            # 只凭提交标题可能命中别人的同题提交：要求该提交改动的文件全部
            # 落在交付计划内，且至少改到一个计划文件。
            code_n, names, _ = self._git(workspace, "show", "--name-only",
                                         "--format=", "HEAD")
            if code_n != 0:
                return {}
            touched = [line.strip() for line in names.splitlines() if line.strip()]
            if not touched or any(item not in files for item in touched):
                return {}
        code_h, head, _ = self._git(workspace, "rev-parse", "HEAD")
        if code_h != 0 or not head.strip():
            return {}
        return {"sha": head.strip(),
                "evidence": [{"kind": "git_commit", "sha": head.strip()}]}

    def commit(self, ledger: dict) -> dict:
        workspace = ledger["workspace"]
        files = [item for item in ledger.get("files") or []]
        if not files:
            return {"sha": "", "reason": "交付计划没有文件"}
        code, out, err = self._git(workspace, "add", "--", *files)
        if code != 0:
            return {"sha": "", "reason": f"git add 失败：{err.strip()[:300]}"}
        message = str(ledger.get("message") or f"deliver {ledger['task_id']}")
        code, out, err = self._git(workspace, "commit", "-m", message)
        if code != 0:
            return {"sha": "", "reason": f"git commit 失败：{err.strip()[:300]}"}
        code, sha, _ = self._git(workspace, "rev-parse", "HEAD")
        return {"sha": sha.strip(), "message": message, "files": files,
                "evidence": [{"kind": "git_commit", "sha": sha.strip()}]}

    def push(self, ledger: dict) -> dict:
        workspace = ledger["workspace"]
        code, out, err = self._git(
            workspace, "push", "--set-upstream", _remote_name(ledger),
            f"refs/heads/{ledger['feature_branch']}:"
            f"refs/heads/{ledger['feature_branch']}")
        if code != 0:
            text = (err or out).lower()
            blocked = "branch protection" in text or "protected branch" in text \
                or "gh006" in text
            return {"ok": False, "blocked_by": "branch_protection" if blocked
                    else "push_failed", "reason": (err or out).strip()[:400]}
        code, remote_sha, _ = self._git(
            workspace, "ls-remote", "--heads", _remote_name(ledger),
            ledger["feature_branch"])
        sha = remote_sha.split()[0] if remote_sha.split() else ""
        return {"ok": True, "remote_sha": sha,
                "evidence": [{"kind": "remote_branch", "sha": sha}]}

    def create_pr(self, ledger: dict) -> dict:
        workspace = ledger["workspace"]
        argv = ["gh", "pr", "create", "--repo", ledger["repo"],
                "--base", ledger["target_branch"], "--head",
                ledger["feature_branch"], "--title",
                str(ledger.get("pr_title") or f"deliver {ledger['task_id']}"),
                "--body", str(ledger.get("pr_body") or ledger["task_id"])]
        code, out, err = self.runner(workspace, argv)
        if code != 0:
            return {"reason": f"gh pr create 失败：{(err or out)[:400]}"}
        url = out.strip().splitlines()[-1] if out.strip() else ""
        code_n, number, err_n = self.runner(
            workspace, ["gh", "pr", "view", url, "--json", "number",
                        "--jq", ".number"])
        code_h, head, _ = self.runner(
            workspace, ["gh", "pr", "view", url, "--json",
                        "headRefOid", "--jq", ".headRefOid"])
        return {"number": int(number.strip()) if code_n == 0 and
                number.strip().isdigit() else 0,
                "url": url, "head_sha": head.strip() if code_h == 0 else "",
                "evidence": [{"kind": "pull_request", "url": url}]}

    def find_pr(self, ledger: dict) -> dict:
        """只读按 head 分支 + base 分支查同一 PR（外部已建、本地未落账时复用）。"""
        code, out, _ = self.runner(
            ledger["workspace"],
            ["gh", "pr", "list", "--repo", ledger["repo"], "--head",
             ledger["feature_branch"], "--base", ledger["target_branch"],
             "--state", "all", "--json",
             "number,url,headRefOid", "--limit", "5"])
        if code != 0:
            return {}
        import json
        try:
            rows = json.loads(out or "[]")
        except ValueError:
            return {}
        for row in rows or []:
            return {"number": row.get("number"),
                    "url": str(row.get("url") or ""),
                    "head_sha": str(row.get("headRefOid") or ""),
                    "evidence": [{"kind": "pull_request",
                                  "url": str(row.get("url") or "")}]}
        return {}

    def ci_status(self, ledger: dict, number) -> dict:
        code, out, err = self.runner(
            ledger["workspace"],
            ["gh", "pr", "checks", str(number), "--repo", ledger["repo"],
             "--required", "--json", "name,state"])
        if code != 0:
            return {"state": "UNKNOWN", "checks": [],
                    "reason": (err or out)[:300]}
        import json
        try:
            checks = json.loads(out or "[]")
        except ValueError:
            return {"state": "UNKNOWN", "checks": []}
        states = {str(row.get("state") or "") for row in checks}
        if not checks:
            return {"state": "FAILED", "checks": [],
                    "reason": "没有必需 CI 检查：不能声明 CI 通过"}
        if states <= {"SUCCESS", "NEUTRAL", "SKIPPED"}:
            return {"state": "PASSED", "checks": checks,
                    "evidence": [{"kind": "ci", "checks": len(checks)}]}
        if states & {"FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED"}:
            return {"state": "FAILED", "checks": checks}
        return {"state": "PENDING", "checks": checks}

    def pr_head(self, ledger: dict, number) -> dict:
        code, out, _ = self.runner(
            ledger["workspace"],
            ["gh", "pr", "view", str(number), "--repo", ledger["repo"],
             "--json", "headRefOid", "--jq", ".headRefOid"])
        return {"head_sha": out.strip() if code == 0 else ""}

    def mergeability(self, ledger: dict, number) -> dict:
        import json
        code, out, _ = self.runner(
            ledger["workspace"],
            ["gh", "pr", "view", str(number), "--repo", ledger["repo"],
             "--json", "mergeable,mergeStateStatus"])
        if code != 0:
            return {"mergeable": False, "conflicts": True}
        try:
            data = json.loads(out or "{}")
        except ValueError:
            return {"mergeable": False, "conflicts": True}
        return {"mergeable": str(data.get("mergeable") or "") == "MERGEABLE",
                "state": str(data.get("mergeStateStatus") or ""),
                "conflicts": str(data.get("mergeable") or "") == "CONFLICTING"}

    def merge(self, ledger: dict, number, method: str) -> dict:
        argv = ["gh", "pr", "merge", str(number), "--repo", ledger["repo"],
                f"--{method}", "--delete-branch=false"]
        code, out, err = self.runner(ledger["workspace"], argv)
        if code != 0:
            return {"merged": False, "reason": (err or out)[:400]}
        probe = self.pr_merged(ledger, number)
        return {"merged": True, "merge_commit": str(probe.get("merge_commit") or ""),
                "raw": str(probe.get("raw") or "")[:500],
                "evidence": [{"kind": "merge", "pr": number}]}

    def pr_merged(self, ledger: dict, number) -> dict:
        """只读核对 PR 是否已合并（恢复用：外部成功但本地未落账）。"""
        import json
        code, out, _ = self.runner(
            ledger["workspace"],
            ["gh", "pr", "view", str(number), "--repo", ledger["repo"],
             "--json", "state,mergeCommit"])
        if code != 0:
            return {"merged": False, "merge_commit": "", "state": ""}
        try:
            data = json.loads(out or "{}")
        except ValueError:
            return {"merged": False, "merge_commit": "", "state": ""}
        merged = str(data.get("state") or "").upper() == "MERGED"
        commit = data.get("mergeCommit") or {}
        oid = str(commit.get("oid") or "") if isinstance(commit, dict) else ""
        return {"merged": merged, "merge_commit": oid,
                "state": str(data.get("state") or ""), "raw": out.strip()[:500]}

    def remote_state(self, ledger: dict) -> dict:
        workspace = ledger["workspace"]
        code, out, _ = self._git(workspace, "ls-remote", "--heads",
                                 _remote_name(ledger), ledger["target_branch"])
        sha = out.split()[0] if out.split() else ""
        return {"ok": bool(sha), "target_head": sha}

    def cleanup(self, ledger: dict) -> dict:
        workspace = ledger["workspace"]
        rows = []
        # REMOTE_VERIFY 之后 ledger["remote"] 是核对结果（dict），必须用
        # remote_name 才能定位远端；老账本没有该字段时回退到 remote 字符串。
        remote = _remote_name(ledger)
        code, out, _ = self._git(workspace, "branch", "--list",
                                 ledger["feature_branch"])
        if code == 0 and out.strip():
            code_d, _, err = self._git(workspace, "branch", "-d",
                                       ledger["feature_branch"])
            rows.append({"branch": ledger["feature_branch"], "scope": "local",
                         "state": "DELETED" if code_d == 0 else "KEPT",
                         "reason": "" if code_d == 0 else err.strip()[:200]})
        else:
            rows.append({"branch": ledger["feature_branch"], "scope": "local",
                         "state": "ABSENT"})
        code, out, err = self._git(
            workspace, "push", remote, "--delete", ledger["feature_branch"])
        rows.append({"branch": ledger["feature_branch"], "scope": "remote",
                     "state": "DELETED" if code == 0 else "KEPT",
                     "reason": "" if code == 0 else (err or out).strip()[:200]})
        return {"branches": rows,
                "note": "只清理本计划创建的临时功能分支；他人/归属不明分支不动"}
