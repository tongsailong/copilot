#!/usr/bin/env python3
"""Copilot CLI copilot_preflight module (V13.0.0 split)."""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
import sol_call as SC
from copilot_cli_common import (CliFsError, CliUsageError, read_json, read_text)

_PREFLIGHT_FOCUS_HEADINGS = ("评审问题", "本次问题", "审查问题", "review_focus",
                              "review question", "focus")


_PREFLIGHT_DECISION_RE = re.compile(
    r"(是否|能否|应否|改变|决策|判断|确认|核对|建议|结论|"
    r"whether|should|decide|decision|verdict|accept|change)", re.IGNORECASE)


_PREFLIGHT_RAW_TEST_RE = re.compile(
    r"(Ran\s+\d+\s+tests?|pytest\s+.*(passed|failed|ok)|"
    r"\d+\s+passed|unittest.*\b(OK|FAILED)\b|exit[_ ]?code\s*[=:]\s*\d+)",
    re.IGNORECASE)


_PREFLIGHT_TEST_CLAIM_RE = re.compile(
    r"(测试通过|测试全部通过|所有测试通过|tests?\s+(all\s+)?pass(ed)?|"
    r"test\s+suite\s+passed|回归通过)", re.IGNORECASE)


_PREFLIGHT_NEW_EVIDENCE_RE = re.compile(
    r"(新增证据|新证据|补充证据|new[_ ]evidence|additional evidence)",
    re.IGNORECASE)


_PREFLIGHT_DECISION_CHANGE_RE = re.compile(
    r"(希望改变|改变判断|目标判断|决策变化|是否改变|reopen|decision[_ ]change|"
    r"changes?[_ ]judgment|why.*change)", re.IGNORECASE)


_PREFLIGHT_EVENT_LINE_RE = re.compile(
    r"(?m)^\s*(?:[-*]\s*)?(?:事件时间|event[_ ]time)\s*[:：=]\s*([^\n]+)",
    re.IGNORECASE)


_PREFLIGHT_EVIDENCE_PATH_RE = re.compile(
    r"(?im)^\s*(?:[-*]\s*)?(?:Evidence-Path|证据路径|原始证据路径)"
    r"\s*[:：=]\s*([^\s|]+)(?:\s*[|,;]?\s*sha256\s*[:=]\s*([0-9a-fA-F]{64}))?"
)


_PREFLIGHT_SHA_LINE_RE = re.compile(
    r"(?im)^\s*(?:[-*]\s*)?(?:candidate_sha256|候选摘要|候选 SHA-256)"
    r"\s*[:：=]\s*([0-9a-fA-F]{64})\b")


def _extract_markdown_section(materials: str, headings: tuple[str, ...]) -> str:
    wanted = {re.sub(r"[\s_-]+", "", h).casefold() for h in headings}
    current = None
    level = 0
    buf: list[str] = []
    found: list[str] = []
    fenced = False
    for line in materials.split("\n"):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            fenced = not fenced
            if current is not None:
                buf.append(line)
            continue
        heading = None if fenced else re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if not heading:
            if current is not None:
                buf.append(line)
            continue
        this_level = len(heading.group(1))
        label = re.sub(r"[\s_-]+", "", heading.group(2).strip()).casefold()
        if current is not None and this_level > level:
            buf.append(line)
            continue
        if current is not None:
            found.append("\n".join(buf).strip())
        if label in wanted:
            current, level, buf = label, this_level, []
        else:
            current, level, buf = None, this_level, []
    if current is not None:
        found.append("\n".join(buf).strip())
    return "\n".join(item for item in found if item).strip()


def _preflight_self_sufficiency(
        materials: str, *, candidate: dict | None, candidate_sha: str,
        prior_review_path: str, disposition_path: str,
        force: bool, reason: str) -> tuple[list[str], dict]:
    """O2：离线可发现的自足性问题；返回 (problems, facts)。"""
    problems: list[str] = []
    facts: dict = {}
    # 1) 材料中显式写的候选 SHA 必须与当前候选一致。
    declared = sorted({m.group(1).lower() for m in
                       _PREFLIGHT_SHA_LINE_RE.finditer(materials)})
    facts["declared_candidate_sha256"] = declared
    if candidate_sha:
        mismatched = [value for value in declared if value != candidate_sha.lower()]
        if mismatched:
            problems.append(
                "materials: 材料声明的 candidate_sha256 与当前候选不一致："
                + ", ".join(mismatched))
    # 2) 明确的原始证据路径与可选 SHA-256。
    bases = []
    if isinstance(candidate, dict) and candidate.get("workspace"):
        bases.append(str(candidate["workspace"]))
    bases.append(os.getcwd())
    evidence_rows: list[dict] = []
    for match in _PREFLIGHT_EVIDENCE_PATH_RE.finditer(materials):
        raw_path = match.group(1).strip().strip("`'\"")
        declared_sha = (match.group(2) or "").lower()
        resolved = ""
        if os.path.isabs(os.path.expanduser(raw_path)):
            resolved = os.path.expanduser(raw_path)
        else:
            for base in bases:
                candidate_path = os.path.join(base, raw_path)
                if os.path.exists(candidate_path):
                    resolved = candidate_path
                    break
            if not resolved:
                resolved = os.path.join(bases[0], raw_path)
        exists = os.path.isfile(resolved)
        actual_sha = ""
        if exists:
            with open(resolved, "rb") as handle:
                actual_sha = hashlib.sha256(handle.read()).hexdigest()
        row = {"path": raw_path, "resolved": resolved, "exists": exists,
               "declared_sha256": declared_sha, "actual_sha256": actual_sha}
        evidence_rows.append(row)
        if not exists:
            problems.append(f"evidence: 原始证据路径不存在：{raw_path}")
        elif declared_sha and declared_sha != actual_sha:
            problems.append(
                f"evidence: 原始证据 SHA-256 不一致：{raw_path}")
    facts["evidence_paths"] = evidence_rows
    # 3) 测试结果必须是真实执行记录；只有“测试通过”式声称没有原始记录时阻断。
    raw_tests = bool(_PREFLIGHT_RAW_TEST_RE.search(materials))
    test_claim = bool(_PREFLIGHT_TEST_CLAIM_RE.search(materials))
    facts["test_evidence"] = {
        "raw_execution_marker": raw_tests,
        "claim_only": bool(test_claim and not raw_tests),
    }
    if test_claim and not raw_tests:
        problems.append(
            "tests: 材料声称测试通过但没有真实执行记录（需含命令输出如 "
            "`Ran N tests OK` / exit code）")
    # 4) REVIEW 问题必须明确且指向可能改变判断的事项。
    focus = _extract_markdown_section(materials, _PREFLIGHT_FOCUS_HEADINGS)
    if not focus:
        inline = re.search(
            r"(?im)^\s*(?:[-*]\s*)?(?:Review-Focus|评审问题|本次问题|审查问题)"
            r"\s*[:：=]\s*(.+)$", materials)
        focus = inline.group(1).strip() if inline else ""
    decision_relevant = bool(focus and _PREFLIGHT_DECISION_RE.search(focus))
    facts["review_focus"] = {
        "text": focus,
        "present": bool(focus),
        "decision_relevant": decision_relevant,
    }
    if not focus:
        problems.append("review: 缺少明确的评审问题（## 评审问题 或 Review-Focus）")
    elif not decision_relevant:
        problems.append(
            "review: 评审问题未指向可能改变判断/决策的事项，无法确认本次评审价值")
    # 5) 事件时间线（若材料显式给出）：必须是带时区的 ISO 时间且不晚于当前。
    timeline: list[dict] = []
    now = datetime.now(timezone.utc)
    for index, match in enumerate(_PREFLIGHT_EVENT_LINE_RE.finditer(materials), 1):
        raw = match.group(1).strip().strip("`'\",;")
        if not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", raw):
            problems.append(
                f"timeline: 事件时间不是 ISO 8601（需 YYYY-MM-DDTHH:MM[:SS]）：{raw}")
            timeline.append({"raw": raw, "valid": False})
            continue
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            problems.append(f"timeline: 事件时间不是 ISO 8601：{raw}")
            timeline.append({"raw": raw, "valid": False})
            continue
        if parsed.tzinfo is None:
            problems.append(f"timeline: 事件时间缺少时区：{raw}")
            timeline.append({"raw": raw, "valid": False})
            continue
        future = parsed.astimezone(timezone.utc) > now + timedelta(minutes=5)
        if future:
            problems.append(f"timeline: 事件时间晚于当前时间：{raw}")
        timeline.append({"raw": raw, "utc": parsed.astimezone(
            timezone.utc).isoformat(), "future": future})
    facts["event_timeline"] = timeline
    # 6) 补证复审：对应上一轮 Finding、新增证据、希望改变的判断；同候选 PASS 不重复。
    prior_path = str(prior_review_path or "").strip()
    dispositions: list[dict] = []
    if disposition_path:
        try:
            raw_disp = json.loads(read_text(disposition_path,
                                            "--finding-disposition"))
            if isinstance(raw_disp, dict):
                raw_disp = raw_disp.get("findings")
            if not isinstance(raw_disp, list):
                problems.append("prior-review: --finding-disposition 必须是数组或含 findings 数组的对象")
            else:
                dispositions = [item for item in raw_disp if isinstance(item, dict)]
        except (CliUsageError, CliFsError, ValueError) as exc:
            problems.append(f"prior-review: --finding-disposition 无法解析：{exc}")
    facts["finding_dispositions"] = dispositions
    # O12：复用既有 Finding 处置结构，只在调用方提供结构化字段时校验价值证据链：
    # GPT 建议/发现 -> ZCode 判断 -> 实际变化 -> 验证结果 -> 原问题是否解决。
    # 普通低风险/旧格式处置保持兼容，不新增价值管理系统，也不强制所有任务填写。
    value_trace: list[dict] = []
    trace_fields = ("decision", "reason", "change_evidence",
                    "verification_status", "verification_evidence",
                    "problem_resolved")
    for disp in dispositions:
        if not any(key in disp for key in trace_fields):
            continue
        fid = str(disp.get("id") or "").upper() or "(missing-id)"
        status = str(disp.get("status") or "").lower()
        decision = str(disp.get("decision") or "").strip().upper()
        reason = str(disp.get("reason") or "").strip()
        change_evidence = str(disp.get("change_evidence") or "").strip()
        verify_status = str(disp.get("verification_status") or "").strip().lower()
        verify_evidence = str(disp.get("verification_evidence") or "").strip()
        problem_resolved = str(disp.get("problem_resolved") or "").strip().lower()
        if decision and decision not in ("ADOPTED", "MODIFIED", "REJECTED"):
            problems.append(
                f"value-trace: Finding {fid} decision 必须是 ADOPTED/MODIFIED/REJECTED")
        if decision == "REJECTED" and not reason:
            problems.append(f"value-trace: Finding {fid} 拒绝建议必须保留理由")
        if verify_status and verify_status not in (
                "passed", "failed", "not_verified", "not_run"):
            problems.append(
                f"value-trace: Finding {fid} verification_status 未知：{verify_status}")
        if problem_resolved and problem_resolved not in (
                "resolved", "partially_resolved", "not_resolved", "not_verified"):
            problems.append(
                f"value-trace: Finding {fid} problem_resolved 未知：{problem_resolved}")
        if verify_status == "passed" and not verify_evidence:
            problems.append(
                f"value-trace: Finding {fid} 声明验证通过必须提供 verification_evidence")
        if status == "resolved" and ("decision" in disp
                                     or "verification_status" in disp
                                     or "problem_resolved" in disp):
            if decision in ("ADOPTED", "MODIFIED") and not change_evidence:
                problems.append(
                    f"value-trace: Finding {fid} 已采纳/修改必须提供实际变化证据 change_evidence")
            if verify_status != "passed" or not verify_evidence:
                problems.append(
                    f"value-trace: Finding {fid} 标记 resolved 必须有实际验证通过"
                    "（verification_status=passed 与 verification_evidence）；"
                    "ADOPTED 不等于修复成功")
        if problem_resolved == "resolved" and (
                verify_status != "passed" or not verify_evidence):
            problems.append(
                f"value-trace: Finding {fid} problem_resolved=resolved 需要实际验证通过")
        value_trace.append({
            "id": fid, "status": status,
            "decision": decision, "reason": reason,
            "change_evidence": change_evidence,
            "verification_status": verify_status,
            "verification_evidence": verify_evidence,
            "problem_resolved": problem_resolved,
        })
    facts["value_trace"] = value_trace
    if prior_path:
        prior = None
        prior_problems: list[str] = []
        try:
            prior = read_json(prior_path, "--prior-review")
        except (CliUsageError, CliFsError) as exc:
            problems.append(f"prior-review: {exc}")
        if isinstance(prior, dict):
            if str(prior.get("mode") or "").upper() != "REVIEW":
                problems.append("prior-review: 指定记录不是 FINAL REVIEW")
                prior_problems.append("mode-invalid")
            prior_decision = SC.decide_record_use(prior, "review_parent")
            if not prior_decision.get("allowed"):
                prior_problems.extend(prior_decision.get("problems") or [])
                prior_problems.extend(
                    item for item in prior_decision.get("reasons") or []
                    if item not in prior_problems)
            if prior_problems:
                problems.append(
                    "prior-review: 上一轮记录未通过核验：" + ", ".join(prior_problems))
            if not prior_problems:
                try:
                    context_obj = SC.build_review_context(
                        prior, dispositions or None,
                        current_candidate_sha=candidate_sha)
                except SC.CognitionUsageError as exc:
                    problems.append(
                        f"prior-review: {exc.code}: {exc.detail}")
                else:
                    facts["review_context"] = {
                        "sha256": context_obj["sha256"],
                        "round": context_obj["round"],
                        "candidate_relation": context_obj[
                            "candidate_relation"],
                        "unresolved_prior_findings": context_obj[
                            "unresolved_prior_findings"],
                        "missing_dispositions": context_obj[
                            "missing_dispositions"],
                    }
                    facts["review_context_sha256"] = context_obj["sha256"]
            prior_candidate = str(prior.get("candidate_sha256") or "")
            prior_findings = [item for item in prior.get("findings") or []
                              if isinstance(item, dict)]
            unresolved = [
                item for item in prior_findings
                if str(item.get("severity") or "").lower() in ("blocking", "major")
                and str(item.get("kind") or "defect").lower() in ("defect", "evidence_gap")
            ]
            facts["prior_review"] = {
                "candidate_sha256": prior_candidate,
                "verdict": prior.get("verdict"),
                "ruling_valid": prior.get("ruling_valid"),
                "materials_sha256": prior.get("materials_sha256"),
                "prior_finding_ids": [str(item.get("id") or "")
                                      for item in unresolved],
            }
            if prior_candidate and candidate_sha \
                    and prior_candidate == candidate_sha \
                    and prior.get("verdict") == "pass" \
                    and prior.get("ruling_valid"):
                if not (force and str(reason or "").strip()):
                    problems.append(
                        "prior-review: 同一候选已有有效 PASS；PASS 后默认停止，"
                        "只有用户明确要求或重大新风险才重开（--force --reason 说明）")
            if (prior.get("materials_sha256")
                    and str(prior.get("materials_sha256"))
                    == hashlib.sha256(materials.encode("utf-8")).hexdigest()):
                problems.append(
                    "prior-review: 材料与上一轮完全相同；应复用既有记录，"
                    "不得为文字/格式变化重复付费评审")
            if unresolved:
                if dispositions:
                    by_id = {str(item.get("id") or "").upper(): item
                             for item in dispositions}
                    for item in unresolved:
                        fid = str(item.get("id") or "").upper()
                        disp = by_id.get(fid)
                        if disp is None:
                            problems.append(
                                f"prior-review: 上一轮 Finding {fid} 缺少处置记录")
                            continue
                        status = str(disp.get("status") or "").lower()
                        if status not in ("resolved", "open", "unverifiable",
                                          "reopened"):
                            problems.append(
                                f"prior-review: Finding {fid} 处置状态未知：{status}")
                        if not str(disp.get("evidence") or "").strip():
                            problems.append(
                                f"prior-review: Finding {fid} 处置缺少证据")
                        if status in ("open", "reopened") and not str(
                                disp.get("new_evidence") or "").strip():
                            problems.append(
                                f"prior-review: 未解决 Finding {fid} 缺少新增证据")
                else:
                    for item in unresolved:
                        fid = str(item.get("id") or "").upper()
                        if not re.search(r"(?i)\b" + re.escape(fid) + r"\b",
                                         materials):
                            problems.append(
                                f"prior-review: 材料未说明上一轮 Finding {fid} 的处置")
                    if unresolved and not _PREFLIGHT_NEW_EVIDENCE_RE.search(materials):
                        problems.append(
                            "prior-review: 补证复审缺少本次新增证据说明")
                    if unresolved and not _PREFLIGHT_DECISION_CHANGE_RE.search(
                            materials + "\n" + focus):
                        problems.append(
                            "prior-review: 未说明本轮希望改变的判断/决策")
                if str(prior.get("verdict") or "").lower() in ("partial", "blocked"):
                    if not (_PREFLIGHT_NEW_EVIDENCE_RE.search(materials)
                            or any(str(item.get("new_evidence") or "").strip()
                                   for item in dispositions)):
                        problems.append(
                            "prior-review: 上一轮 PARTIAL/BLOCKED 后的复审必须说明本次新增证据")
                    if not (_PREFLIGHT_DECISION_CHANGE_RE.search(materials + "\n" + focus)
                            or any(str(item.get("decision_change")
                                        or item.get("changes_judgment") or "").strip()
                                   for item in dispositions)):
                        problems.append(
                            "prior-review: 上一轮 PARTIAL/BLOCKED 后的复审必须说明希望改变的判断/决策")
    facts["self_sufficiency_checked"] = True
    return problems, facts


