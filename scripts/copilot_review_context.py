#!/usr/bin/env python3
"""Copilot copilot_review_context module (V13.0.0 refactor)."""
from __future__ import annotations

import hashlib
import json
from copilot_common import _canonical_text, _context_text, _text
from copilot_policy import CognitionError, CognitionUsageError, FINDING_KINDS_BLOCKING, HISTORY_STATUSES, REVIEW_CONTEXT_SCHEMA
from copilot_outputs import parse_review_output

def _feedback_value(value: object) -> str:
    if isinstance(value, list):
        return "\n".join(f"- {_text(item)}" for item in value if _text(item))
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, indent=1)
    return _text(value)
def _compact_finding(item: dict) -> dict:
    row = {
        "id": str(item.get("id") or "").upper(),
        "kind": str(item.get("kind") or "defect").lower(),
        "severity": str(item.get("severity") or "").lower(),
    }
    for key in ("scope", "file", "line", "summary", "evidence", "impact",
                "suggestion"):
        value = item.get(key)
        if value not in (None, ""):
            row[key] = _context_text(value, 500 if key == "evidence" else 300)
    conditions = item.get("release_conditions")
    if conditions:
        row["release_conditions"] = [
            _context_text(value, 240) for value in conditions
            if _context_text(value, 240)]
    return row
def trusted_review_fields(record: dict) -> dict:
    """仅从已通过核验的原始回复重放 REVIEW 规范结果。

    投影、反馈与来源引用统一读取这份规范结果，而不是再次读取记录里可能被
    改写或未参与对账的别名/副本。调用方须先确认 record_problem(record) 为空。
    """
    if not isinstance(record, dict):
        raise CognitionUsageError(
            "cognition_prior_review_invalid", "REVIEW 记录必须是 JSON 对象")
    text = record.get("reply_text")
    if not isinstance(text, str) or not text.strip():
        raise CognitionUsageError(
            "cognition_prior_review_invalid", "REVIEW 记录缺少可重放的原始回复")
    requested_rows = [item for item in record.get("criteria_requested") or []
                      if isinstance(item, dict)] or None
    try:
        reparsed = parse_review_output(text, expected_criteria=requested_rows)
    except CognitionError as exc:
        raise CognitionUsageError(
            "cognition_prior_review_invalid",
            "REVIEW 原始回复无法重放："
            + str(getattr(exc, "code", "") or exc)) from None
    v2 = "must_fix" in reparsed
    clone = lambda value: json.loads(json.dumps(value, ensure_ascii=False))
    return {
        "verdict": reparsed["verdict"],
        "verdict_original": reparsed["verdict_original"],
        "summary": reparsed["summary"],
        "scope": list(reparsed["scope"]),
        "findings": clone(reparsed["findings"]),
        "history": clone(reparsed.get("history") or []),
        "must_fix": clone(reparsed.get("must_fix")
                          if v2 else reparsed["next_actions"]),
        "not_verified": clone(reparsed.get("not_verified")
                              if v2 else reparsed["unverified"]),
        "residual_risks": clone(reparsed["residual_risks"]),
        "recommendations": clone(
            (reparsed.get("recommendations") or []) if v2 else []),
        "root_cause_analysis": clone(
            reparsed.get("root_cause_analysis") or []),
        "next_step": clone(reparsed.get("next_step") or {}),
        "materials_reviewed": clone(reparsed.get("materials_reviewed") or []),
    }
def extract_prior_review(record: dict) -> dict:
    """把上一轮有效 REVIEW 记录压成最小上下文；无效记录拒绝作为上下文。"""
    if not isinstance(record, dict):
        raise CognitionUsageError("cognition_prior_review_invalid",
                                  "上一轮 REVIEW 记录必须是 JSON 对象")
    if str(record.get("mode") or "").strip().upper() != "REVIEW":
        raise CognitionUsageError("cognition_prior_review_invalid",
                                  "指定记录不是 FINAL REVIEW")
    # 延迟导入：copilot_verification 顶层导入本模块的纯投影/摘要函数，
    # 这里在函数调用时再取统一裁决入口，避免模块加载期形成环。
    from copilot_verification import decide_record_use
    decision = decide_record_use(record, "review_parent")
    if not decision.get("allowed"):
        raise CognitionUsageError(
            "cognition_prior_review_invalid",
            "上一轮 REVIEW 记录未通过核验："
            + ", ".join(decision.get("problems") or decision.get("reasons") or []))
    trusted = trusted_review_fields(record)
    verdict = trusted["verdict"]
    if not verdict:
        raise CognitionUsageError("cognition_prior_review_invalid",
                                  "上一轮 REVIEW 记录缺少合法裁定")
    findings = [_compact_finding(item) for item in trusted["findings"]
                if isinstance(item, dict)]
    history = [{"id": str(item.get("id") or "").upper(),
                "status": str(item.get("status") or "").lower(),
                "basis": _context_text(item.get("basis"), 300)}
               for item in trusted["history"] if isinstance(item, dict)]
    root_causes = []
    for item in trusted["root_cause_analysis"]:
        if not isinstance(item, dict):
            continue
        root_causes.append({
            key: _context_text(item.get(key), 400)
            for key in ("cause", "related_findings", "evidence",
                        "applicability_limits", "systemic_limitations",
                        "local_fix_tradeoff", "recommended_action",
                        "rationale", "verification")
            if item.get(key) not in (None, "")
        })
    next_step = trusted["next_step"]
    if isinstance(next_step, dict):
        next_step = {key: _context_text(value, 300)
                     for key, value in next_step.items()
                     if value not in (None, "")}
    else:
        next_step = {}
    return {
        "request_key": str(record.get("request_key") or ""),
        "reply_sha256": str(record.get("reply_sha256") or ""),
        "candidate_sha256": str(record.get("candidate_sha256") or ""),
        "materials_sha256": str(record.get("materials_sha256") or ""),
        "verdict": verdict,
        "verdict_original": str(trusted["verdict_original"] or verdict),
        "copilot_version": str(record.get("copilot_version") or ""),
        "actual_model": str(record.get("actual_model") or ""),
        "fallback_used": bool(record.get("fallback_used")),
        "ruling_valid": bool(record.get("ruling_valid")),
        "summary": _context_text(trusted["summary"], 500),
        "scope": [_context_text(item, 300) for item in trusted["scope"]
                  if _context_text(item, 300)],
        "findings": findings,
        "must_fix": [_context_text(item, 300)
                     for item in trusted["must_fix"]][:20],
        "not_verified": [_context_text(item, 300)
                         for item in trusted["not_verified"]][:12],
        "residual_risks": [_context_text(item, 300)
                           for item in trusted["residual_risks"]][:12],
        "recommendations": [_context_text(item, 300)
                            for item in trusted["recommendations"]][:20],
        "history": history,
        "root_cause_analysis": root_causes,
        "next_step": next_step,
        "review_context": (record.get("review_context")
                           if isinstance(record.get("review_context"), dict)
                           else {}),
    }
def normalize_review_dispositions(value: object,
                                  prior: dict) -> list[dict]:
    """校验调用方提供的上一轮 Finding 处置；不接受无依据的 resolved。"""
    if value is None:
        return []
    if isinstance(value, dict):
        value = value.get("findings")
    if not isinstance(value, list):
        raise CognitionUsageError(
            "cognition_finding_disposition_invalid",
            "--finding-disposition 必须是数组或含 findings 数组的对象")
    known = {str(item.get("id") or "").upper()
             for item in prior.get("findings") or [] if isinstance(item, dict)}
    known |= {str(item.get("id") or "").upper()
              for item in prior.get("history") or [] if isinstance(item, dict)}
    rows: list[dict] = []
    seen: set[str] = set()

    def _raw_text(value: object) -> str:
        if isinstance(value, (list, tuple)):
            return "；".join(str(v).strip() for v in value
                             if str(v).strip())
        return str(value if value is not None else "").strip()

    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"处置第 {index} 项不是对象")
        fid = _text(item.get("id")).upper()
        if not fid:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"处置第 {index} 项缺少 Finding id")
        if fid in seen:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"处置中 Finding {fid} 重复")
        if fid not in known:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"处置引用了上一轮不存在的 Finding {fid}")
        seen.add(fid)
        truncated_fields: list[str] = []
        original_lengths: dict[str, int] = {}

        def _clip(key: str, raw: object, limit: int) -> str:
            raw_text = _raw_text(raw)
            clipped = _context_text(raw, limit)
            if len(raw_text) > limit:
                if key not in truncated_fields:
                    truncated_fields.append(key)
                original_lengths[key] = len(raw_text)
            return clipped

        status = _text(item.get("status")).lower()
        if status not in HISTORY_STATUSES:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} 处置状态未知：{status or '(missing)'}")
        evidence = _clip("evidence", item.get("evidence"), 600)
        if not evidence:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} 处置缺少证据（evidence）")
        new_evidence = _clip("new_evidence", item.get("new_evidence"), 600)
        if status in ("open", "reopened") and not new_evidence:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"未解决 Finding {fid} 缺少新增证据（new_evidence）")
        row = {"id": fid, "status": status, "evidence": evidence}
        if new_evidence:
            row["new_evidence"] = new_evidence
        decision = _text(item.get("decision")).upper()
        if "decision" in item and decision not in ("ADOPTED", "MODIFIED",
                                                   "REJECTED"):
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} decision 必须是 ADOPTED/MODIFIED/REJECTED")
        if decision:
            row["decision"] = decision
        reason = _clip("reason", item.get("reason"), 400)
        if reason:
            row["reason"] = reason
        if decision == "REJECTED" and not reason:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} 拒绝建议必须保留理由")
        change = _clip("change_evidence", item.get("change_evidence"), 500)
        if change:
            row["change_evidence"] = change
        verify_status = _text(item.get("verification_status")).lower()
        if verify_status and verify_status not in (
                "passed", "failed", "not_verified", "not_run"):
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} verification_status 未知：{verify_status}")
        verify_evidence = _clip("verification_evidence", item.get("verification_evidence"), 500)
        if verify_status:
            row["verification_status"] = verify_status
        if verify_evidence:
            row["verification_evidence"] = verify_evidence
        if verify_status == "passed" and not verify_evidence:
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} 声明验证通过必须提供 verification_evidence")
        problem_resolved = _text(item.get("problem_resolved")).lower()
        if problem_resolved and problem_resolved not in (
                "resolved", "partially_resolved", "not_resolved", "not_verified"):
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} problem_resolved 未知：{problem_resolved}")
        if problem_resolved:
            row["problem_resolved"] = problem_resolved
        if problem_resolved == "resolved" and (
                verify_status != "passed" or not verify_evidence):
            raise CognitionUsageError(
                "cognition_finding_disposition_invalid",
                f"Finding {fid} problem_resolved=resolved 需要实际验证通过")
        for key in ("decision_change", "changes_judgment"):
            text = _clip(key, item.get(key), 300)
            if text:
                row[key] = text
        if truncated_fields:
            row["truncated_fields"] = truncated_fields
            row["original_lengths"] = original_lengths
        rows.append(row)
    return rows
def review_context_digest(context: dict) -> str:
    payload = {key: value for key, value in (context or {}).items()
               if key != "sha256"}
    return hashlib.sha256(
        _canonical_text(payload).encode("utf-8")).hexdigest()
def build_review_context(prior_record: dict, dispositions: object = None,
                         *, current_candidate_sha: str = "") -> dict:
    """构建可注入 REVIEW 的最小增量上下文；返回带 sha256 的对象。

    只保存上一轮判断的压缩摘要、调用方处置、候选关系与轮次链；不做独立验证，
    不替换当前材料。缺处置只标注不阻断。
    """
    prior = extract_prior_review(prior_record)
    prior_context = prior.get("review_context") or {}
    prior_round = prior_context.get("round")
    round_no = (prior_round + 1
                if isinstance(prior_round, int) and prior_round >= 1 else 2)
    chain = list(prior_context.get("history_chain") or [])
    chain = [item for item in chain if isinstance(item, dict)]
    chain.append({
        "round": round_no - 1,
        "request_key": prior["request_key"],
        "verdict": prior["verdict"],
        "candidate_sha256": prior["candidate_sha256"],
        "materials_sha256": prior["materials_sha256"],
        "finding_ids": [item["id"] for item in prior["findings"]],
    })
    chain = chain[-4:]
    rows = normalize_review_dispositions(dispositions, prior)
    by_id = {item["id"]: item for item in rows}
    unresolved: list[str] = []
    for item in prior["findings"]:
        if (item.get("kind") in FINDING_KINDS_BLOCKING
                and item.get("severity") in ("blocking", "major")):
            unresolved.append(item["id"])
    for item in prior["history"]:
        if item.get("status") in ("open", "reopened", "unverifiable"):
            if item["id"] not in unresolved:
                unresolved.append(item["id"])
    missing = [fid for fid in unresolved if fid not in by_id]
    current = str(current_candidate_sha or "").strip()
    if not current or not prior["candidate_sha256"]:
        relation = "unknown"
    elif current == prior["candidate_sha256"]:
        relation = "same_candidate"
    else:
        relation = "new_candidate"
    payload = {
        "schema": REVIEW_CONTEXT_SCHEMA,
        "round": round_no,
        "prior": prior,
        "current_candidate_sha256": current,
        "candidate_relation": relation,
        "dispositions": rows,
        "unresolved_prior_findings": unresolved,
        "missing_dispositions": missing,
        "history_chain": chain,
    }
    payload["sha256"] = review_context_digest(payload)
    return payload
def validate_review_context(context: dict, candidate_sha: str) -> str:
    """校验工具构建的增量上下文身份；返回其 SHA-256。"""
    if not isinstance(context, dict) or \
            context.get("schema") != REVIEW_CONTEXT_SCHEMA:
        raise CognitionUsageError(
            "cognition_review_context_invalid",
            "review_context 必须是工具生成的 copilot-review-context/v1 对象")
    stored = str(context.get("sha256") or "")
    computed = review_context_digest(context)
    if not stored or stored != computed:
        raise CognitionUsageError(
            "cognition_review_context_invalid",
            "review_context 摘要缺失或不匹配（被修改或结构不完整）")
    expected = str(candidate_sha or "").strip()
    current = str(context.get("current_candidate_sha256") or "").strip()
    if current != expected:
        raise CognitionUsageError(
            "cognition_review_context_candidate_mismatch",
            f"review_context 的当前候选 {current!r} 与请求候选 {expected!r} 不一致")
    return stored
def _render_cycle_guidance(round_no: int) -> list[str]:
    rows = [
        "- 默认路径：一次完整独立 REVIEW + 按实际新增风险定向复审，不设机械轮次上限；"
        "自验可解决优先自验；普通修复引起的候选变化不自动重开完整 REVIEW，"
        "PARTIAL 不自动意味着继续 REVIEW。",
    ]
    if round_no >= 3:
        rows.append(
            "- 已进入第 %d 轮：先评估共同根因、范围扩张、关键上下文缺失、材料有效性、"
            "修复方案与自验收准备；不默认例行再推荐同一复审（不设机械轮次上限），"
            "仅在用户明确要求、重大新风险或触及未审关键行为/依赖/假设的实质变化时"
            "按需继续，并说明价值与停止条件。" % round_no)
    elif round_no == 2:
        rows.append(
            "- 这是定向复审：优先核销上一轮未解决 finding、检查实际修复差异与新增必要证据，"
            "并检查修复是否引入回归；已解决且未受影响的项直接继承，不无证据重开。")
    return rows
def render_review_context(context: dict) -> str:
    """把增量上下文渲染成确定性 Markdown（有总量上限，避免重新灌入全文）。"""
    if not isinstance(context, dict) or \
            context.get("schema") != REVIEW_CONTEXT_SCHEMA:
        return ""
    prior = context.get("prior") or {}
    lines = [
        "## 上一轮评审上下文（工具生成）",
        "",
        f"- 当前轮次：{context.get('round')}",
        "- 适用性声明：上一轮判断不是本轮新证据；旧候选的结论不能直接当作当前候选的"
        "事实；本轮以当前材料为准，不假设未提供的 diff。",
        f"- 上一轮来源：request_key={prior.get('request_key')}；"
        f"reply_sha256={prior.get('reply_sha256')}；"
        f"version={prior.get('copilot_version') or '(未知)'}；"
        f"model={prior.get('actual_model') or '(未知)'}；"
        f"fallback_used={prior.get('fallback_used')}；verdict={prior.get('verdict')}。",
        f"- 候选关系：{context.get('candidate_relation')}；上一轮候选="
        f"{prior.get('candidate_sha256') or '(缺失)'}；当前候选="
        f"{context.get('current_candidate_sha256') or '(未提供)'}。",
    ]
    lines += _render_cycle_guidance(int(context.get("round") or 1))
    earlier = [item for item in context.get("history_chain") or []
               if isinstance(item, dict)][:-1]
    if earlier:
        lines += ["", "### 更早轮次摘要（只用于识别重复根因与演进）"]
        for item in earlier:
            lines.append(
                f"- 第 {item.get('round')} 轮：verdict={item.get('verdict')}；"
                f"request_key={item.get('request_key')}；"
                f"findings={', '.join(item.get('finding_ids') or []) or '无'}；"
                f"candidate={item.get('candidate_sha256')}")
    lines += ["", "### 上一轮发现与退出建议"]
    if prior.get("summary"):
        lines.append(f"- 摘要：{prior.get('summary')}")
    findings = prior.get("findings") or []
    dispositions_by_id = {
        str(item.get("id") or "").upper(): item
        for item in (context.get("dispositions") or [])
        if isinstance(item, dict) and item.get("id")
    }
    resolved_ids = [
        str(item.get("id") or "").upper() for item in findings
        if isinstance(item, dict)
        and (dispositions_by_id.get(str(item.get("id") or "").upper()) or {})
        .get("status") == "resolved"
        and (dispositions_by_id.get(str(item.get("id") or "").upper()) or {})
        .get("verification_status") == "passed"
        and (dispositions_by_id.get(str(item.get("id") or "").upper()) or {})
        .get("verification_evidence")
    ]
    if not findings:
        lines.append("- findings：无")
    for item in findings:
        loc = ""
        if item.get("file"):
            loc = f" @ {item.get('file')}" + (
                f":{item.get('line')}" if item.get("line") else "")
        lines.append(
            f"- {item.get('id')} [{item.get('severity')}/{item.get('kind')}"
            + (f"/{item.get('scope')}" if item.get("scope") else "")
            + f"]{loc}: {item.get('summary')}")
        if str(item.get("id") or "").upper() in resolved_ids:
            lines.append("  - 调用方报告已 resolved；细节与验证见上方处置项；"
                         "无本轮新证据不得重开。")
            continue
        if item.get("evidence"):
            lines.append(f"  - 依据：{item.get('evidence')}")
        if item.get("impact"):
            lines.append(f"  - 影响：{item.get('impact')}")
        if item.get("suggestion"):
            lines.append(f"  - 建议：{item.get('suggestion')}")
        if item.get("release_conditions"):
            lines.append("  - 解除条件：" + "；".join(
                item.get("release_conditions") or []))
    if prior.get("must_fix"):
        lines.append("- must_fix：" + "；".join(prior.get("must_fix") or []))
    for item in prior.get("root_cause_analysis") or []:
        lines.append(
            "- 上轮根因聚合："
            + "；".join(f"{key}={value}" for key, value in item.items()))
    if prior.get("next_step"):
        lines.append(
            "- 上轮 next_step："
            + "；".join(f"{key}={value}"
                       for key, value in prior.get("next_step").items()))
    if prior.get("residual_risks"):
        lines.append("- 上轮剩余风险：" + "；".join(
            prior.get("residual_risks") or []))
    if prior.get("not_verified"):
        lines.append("- 上轮未验证：" + "；".join(
            prior.get("not_verified") or []))
    dispositions = context.get("dispositions") or []
    lines += ["", "### 调用方处置（REPORTED，不是你的独立验证）"]
    if not dispositions:
        lines.append("- 未提供处置记录。")
    for item in dispositions:
        lines.append(
            f"- {item.get('id')}: status={item.get('status')}；"
            f"evidence={item.get('evidence')}"
            + (f"；new_evidence={item['new_evidence']}"
               if item.get("new_evidence") else "")
            + (f"；decision={item['decision']}"
               if item.get("decision") else "")
            + (f"；reason={item['reason']}" if item.get("reason") else "")
            + (f"；change_evidence={item['change_evidence']}"
               if item.get("change_evidence") else "")
            + (f"；verification_status={item['verification_status']}"
               if item.get("verification_status") else "")
            + (f"；verification_evidence={item['verification_evidence']}"
               if item.get("verification_evidence") else "")
            + (f"；problem_resolved={item['problem_resolved']}"
               if item.get("problem_resolved") else ""))
    if context.get("unresolved_prior_findings"):
        lines.append("- 上轮未解决项（需逐条核销）："
                     + ", ".join(context["unresolved_prior_findings"]))
    if context.get("missing_dispositions"):
        lines.append("- 缺少处置的未解决项："
                     + ", ".join(context["missing_dispositions"])
                     + "（不得仅因缺处置就无证据重开；按当前材料判断）")
    lines += [
        "- 新 finding 请在 summary/evidence 中说明它与上一轮项、修复差异、新证据、"
        "原遗漏或共同根因的关系；不得无新证据重开已 resolved 项。",
        "",
    ]
    return "\n".join(lines)
CONSULT_PRIOR_REVIEW_SCHEMA = "copilot-consult-prior-review/v2"
LEGACY_CONSULT_PRIOR_REVIEW_SCHEMAS = (
    "copilot-consult-prior-review/v1",
)
CONSULT_PRIOR_REVIEW_PROJECTION_SCHEMA = (
    "copilot-consult-prior-review-projection/v1")
def consult_prior_review_digest(context: dict) -> str:
    """关联 REVIEW 参考上下文的稳定摘要（不含 sha256 字段本身）。"""
    payload = {key: value for key, value in (context or {}).items()
               if key != "sha256"}
    return hashlib.sha256(
        _canonical_text(payload).encode("utf-8")).hexdigest()
def _review_projection_select(items: object, *, limit: int,
                              priority, render_item,
                              id_fn=None, critical_fn=None):
    """有界选择：先保留关键/未决项，再按稳定原序截断，返回条目与计量。"""
    rows = list(items) if isinstance(items, list) else []
    indexed = list(enumerate(rows))
    ordered = sorted(indexed, key=lambda pair: (priority(pair[1], pair[0]),
                                                pair[0]))
    chosen = ordered[:limit]
    chosen.sort(key=lambda pair: pair[0])
    rendered = []
    truncated_count = 0
    truncated_ids: list[str] = []
    for index, item in chosen:
        value, was_truncated = render_item(item)
        rendered.append(value)
        if was_truncated:
            truncated_count += 1
            if id_fn is not None:
                label = id_fn(item, index)
                if label:
                    truncated_ids.append(label)
    kept_indices = {index for index, _ in chosen}
    omitted = [(index, item) for index, item in indexed
               if index not in kept_indices]
    critical_omitted: list[str] = []
    if critical_fn is not None:
        for index, item in omitted:
            if critical_fn(item, index):
                label = id_fn(item, index) if id_fn is not None else str(index)
                critical_omitted.append(str(label))
    stat = {
        "original_count": len(rows),
        "kept_count": len(rendered),
        "omitted_count": len(omitted),
        "truncated_item_count": truncated_count,
        "complete": not omitted and truncated_count == 0,
    }
    if critical_omitted:
        stat["critical_omitted_ids"] = critical_omitted
        stat["critical_omitted_count"] = len(critical_omitted)
    if truncated_ids:
        stat["truncated_item_ids"] = truncated_ids
    if omit_sample := [str(id_fn(item, index)) if id_fn is not None else str(index)
                        for index, item in omitted[:20]]:
        stat["omitted_sample_ids"] = omit_sample
    return rendered, stat
def build_consult_prior_review(prior_record: dict,
                               *, current_candidate_sha: str = "") -> dict:
    """把一条有效 REVIEW 记录压成 CONSULT 可复用的参考材料。

    复用是单向的：REVIEW -> CONSULT 的参考输入。投影只从经过原文重放和版本
    归一化的规范结果生成，不再读取可能未参与对账的原始别名；有界选择优先保留
    阻断/重大未决项及其证据与关联，并记录/渲染字段级省略与截断披露。它是旧
    判断、不是新证据，也不是父 CONSULT，不替代本轮独立判断。
    """
    prior = extract_prior_review(prior_record)
    if (not prior.get("ruling_valid") or not prior.get("request_key")
            or not prior.get("reply_sha256")):
        raise CognitionUsageError(
            "cognition_consult_prior_review_invalid",
            "参考 REVIEW 记录缺少有效裁定/身份或回复摘要，不能作为 CONSULT "
            "参考材料，未发送请求。")
    trusted = trusted_review_fields(prior_record)
    source_key = prior["request_key"]
    source_reply = prior["reply_sha256"]

    prior_candidate = str(prior.get("candidate_sha256") or "").strip()
    current = str(current_candidate_sha or "").strip()
    relation = _candidate_relation(current, prior_candidate)

    # 规范 findings 与关键未决标识（供各字段优先保留和关联披露）。
    full_findings = trusted["findings"]
    full_history = trusted["history"]
    unresolved_ids: list[str] = []
    for item in full_findings:
        if (item.get("kind") in FINDING_KINDS_BLOCKING
                and item.get("severity") in ("blocking", "major")):
            fid = str(item.get("id") or "").upper()
            if fid and fid not in unresolved_ids:
                unresolved_ids.append(fid)
    for item in full_history:
        if str(item.get("status") or "").lower() in (
                "open", "reopened", "unverifiable"):
            fid = str(item.get("id") or "").upper()
            if fid and fid not in unresolved_ids:
                unresolved_ids.append(fid)
    critical_finding_ids = {
        str(item.get("id") or "").upper() for item in full_findings
        if item.get("kind") in FINDING_KINDS_BLOCKING
        and item.get("severity") in ("blocking", "major")}

    def _finding_truncated(item: dict) -> bool:
        if not isinstance(item, dict):
            return False
        limits = {"summary": 300, "file": 300, "impact": 300,
                  "suggestion": 300, "evidence": 500}
        for key, cap in limits.items():
            if len(str(item.get(key) or "").strip()) > cap:
                return True
        for cond in item.get("release_conditions") or []:
            if len(str(cond or "").strip()) > 240:
                return True
        return False

    def _severity_rank(item: object) -> int:
        sev = str((item or {}).get("severity") or "").lower() if isinstance(
            item, dict) else ""
        order = ("blocking", "major", "minor", "info")
        return order.index(sev) if sev in order else len(order)

    def _finding_priority(item, index):
        if not isinstance(item, dict):
            return (2, 9, index)
        critical = (item.get("kind") in FINDING_KINDS_BLOCKING
                    and item.get("severity") in ("blocking", "major"))
        return (0 if critical else 1, _severity_rank(item), index)

    def _finding_id(item, index):
        return str((item or {}).get("id") or "").upper() if isinstance(
            item, dict) else ""

    def _finding_render(item):
        if not isinstance(item, dict):
            return "", False
        return _compact_finding(item), _finding_truncated(item)

    findings, findings_stat = _review_projection_select(
        full_findings, limit=30, priority=_finding_priority,
        render_item=_finding_render, id_fn=_finding_id,
        critical_fn=lambda item, index: isinstance(item, dict) and (
            (item.get("kind") in FINDING_KINDS_BLOCKING
             and item.get("severity") in ("blocking", "major"))
            or str(item.get("id") or "").upper() in unresolved_ids))

    def _history_priority(item, index):
        status = str((item or {}).get("status") or "").lower() if isinstance(
            item, dict) else ""
        return (0 if status in ("open", "reopened", "unverifiable")
                else 1, index)

    def _history_render(item):
        if not isinstance(item, dict):
            return "", False
        raw_basis = str(item.get("basis") or "").strip()
        return ({"id": str(item.get("id") or "").upper(),
                 "status": str(item.get("status") or "").lower(),
                 "basis": _context_text(item.get("basis"), 300)},
                len(raw_basis) > 300)

    def _history_id(item, index):
        return str((item or {}).get("id") or "").upper()

    history, history_stat = _review_projection_select(
        full_history, limit=30, priority=_history_priority,
        render_item=_history_render, id_fn=_history_id,
        critical_fn=lambda item, index: isinstance(item, dict) and (
            str(item.get("status") or "").lower() in (
                "open", "reopened", "unverifiable")))

    def _root_priority(item, index):
        if not isinstance(item, dict):
            return (1, index)
        related = {str(ref).upper()
                   for ref in (item.get("related_findings") or [])}
        return (0 if related & critical_finding_ids else 1, index)

    def _root_render(item):
        if not isinstance(item, dict):
            return {}, False
        clipped = {}
        truncated = False
        for key in ("cause", "related_findings", "evidence",
                    "applicability_limits", "systemic_limitations",
                    "local_fix_tradeoff", "recommended_action",
                    "rationale", "verification"):
            value = item.get(key)
            if value in (None, ""):
                continue
            limit = 1200 if key in ("cause", "evidence") else 900
            text = _context_text(value, limit)
            clipped[key] = text
            if len(str(value).strip() if not isinstance(value, (list, tuple))
                   else "；".join(str(x).strip() for x in value)) > limit:
                truncated = True
        return clipped, truncated

    def _root_id(item, index):
        return f"rca:{index + 1}"

    root_causes, root_stat = _review_projection_select(
        trusted["root_cause_analysis"], limit=10,
        priority=_root_priority, render_item=_root_render,
        id_fn=_root_id,
        critical_fn=lambda item, index: (
            isinstance(item, dict) and bool(
                {str(ref).upper()
                 for ref in (item.get("related_findings") or [])}
                & critical_finding_ids)))

    # F5：summary 与 next_step 从已核验的原文归一化结果直接进入同一套
    # "展示值 + 截断计量"流水线，不再先在上游裁掉再声称完整。
    summary_raw = trusted.get("summary")
    summary_state: dict = {}

    def _summary_render(item):
        raw_text = str(item or "").strip()
        clipped = _context_text(item, 500)
        summary_state["original_length"] = len(raw_text)
        summary_state["kept_length"] = len(clipped)
        return clipped, len(raw_text) > 500

    summary_rows, summary_stat = _review_projection_select(
        [summary_raw] if str(summary_raw or "").strip() else [],
        limit=1, priority=lambda item, index: (0, index),
        render_item=_summary_render,
        id_fn=lambda item, index: "summary")
    if summary_state:
        summary_stat["original_length"] = summary_state.get("original_length", 0)
        summary_stat["kept_length"] = summary_state.get("kept_length", 0)

    next_step_raw = trusted.get("next_step")
    next_step_state: dict = {}

    def _next_step_render(item):
        if not isinstance(item, dict):
            return {}, False
        clipped: dict = {}
        truncated_fields: list[str] = []
        original_lengths: dict[str, int] = {}
        for key, value in item.items():
            if value in (None, ""):
                continue
            raw_text = (str(value).strip() if not isinstance(
                value, (list, tuple)) else _feedback_value(value))
            if not raw_text:
                continue
            limit = 300
            clipped_key = str(key)
            clipped[clipped_key] = _context_text(value, limit)
            if len(raw_text) > limit:
                truncated_fields.append(clipped_key)
                original_lengths[clipped_key] = len(raw_text)
        if truncated_fields:
            next_step_state["truncated_fields"] = truncated_fields
            next_step_state["original_lengths"] = original_lengths
        return clipped, bool(truncated_fields)

    next_step_rows, next_step_stat = _review_projection_select(
        [next_step_raw] if isinstance(next_step_raw, dict) and next_step_raw
        else [], limit=1, priority=lambda item, index: (0, index),
        render_item=_next_step_render,
        id_fn=lambda item, index: "next_step")
    if next_step_state.get("truncated_fields"):
        next_step_stat["truncated_fields"] = list(
            next_step_state["truncated_fields"])
    if next_step_state.get("original_lengths"):
        next_step_stat["original_lengths"] = dict(
            next_step_state["original_lengths"])

    prior_ctx = prior.get("review_context") or {}
    dispositions_raw: list[dict] = []
    for item in prior_ctx.get("dispositions") or []:
        if not isinstance(item, dict):
            continue
        raw_row: dict = {}
        for key, value in item.items():
            if value in (None, ""):
                continue
            raw_row[key] = value if isinstance(value, str) else value
        if raw_row:
            dispositions_raw.append(raw_row)

    def _disp_priority(item, index):
        fid = str((item or {}).get("id") or "").upper()
        status = str((item or {}).get("status") or "").lower()
        return (0 if fid in unresolved_ids or status in (
            "open", "reopened", "unverifiable") else 1, index)

    disp_truncated_fields: dict[str, list[str]] = {}
    disp_original_lengths: dict[str, dict[str, int]] = {}

    def _disp_render(item):
        if not isinstance(item, dict):
            return {}, False
        clipped: dict = {}
        upstream_truncated = item.get("truncated_fields")
        truncated_fields = ([str(key) for key in upstream_truncated
                             if str(key)] if isinstance(
                                 upstream_truncated, list) else [])
        upstream_lengths = item.get("original_lengths")
        original_lengths = ({
            str(key): int(value) for key, value in upstream_lengths.items()
            if str(key) and isinstance(value, int) and value >= 0}
            if isinstance(upstream_lengths, dict) else {})
        for key, value in item.items():
            if key in ("truncated_fields", "original_lengths"):
                continue
            if value in (None, ""):
                continue
            if isinstance(value, str):
                raw_text = value.strip()
                clipped_value = _context_text(value, 400)
                clipped[key] = clipped_value
            elif isinstance(value, (list, tuple)):
                raw_text = _feedback_value(value)
                clipped_value = _context_text(raw_text, 400)
                clipped[key] = clipped_value
            else:
                raw_text = str(value)
                clipped_value = value
                clipped[key] = value
            if len(raw_text) > 400:
                if key not in truncated_fields:
                    truncated_fields.append(str(key))
                # 首次裁剪的原长度优先保留，不被后续二次裁剪覆盖。
                if str(key) not in original_lengths:
                    original_lengths[str(key)] = len(raw_text)
        if truncated_fields:
            label = (str(item.get("id") or "").upper() or "disposition")
            disp_truncated_fields[label] = truncated_fields
            if original_lengths:
                disp_original_lengths[label] = original_lengths
        return clipped, bool(truncated_fields)

    def _disp_id(item, index):
        return str((item or {}).get("id") or "").upper()

    dispositions, disp_stat = _review_projection_select(
        dispositions_raw, limit=20, priority=_disp_priority,
        render_item=_disp_render, id_fn=_disp_id,
        critical_fn=lambda item, index: (
            str((item or {}).get("id") or "").upper() in unresolved_ids or
            str((item or {}).get("status") or "").lower() in (
                "open", "reopened", "unverifiable")))
    if disp_truncated_fields:
        disp_stat["truncated_fields_by_id"] = {
            key: value for key, value in disp_truncated_fields.items()}
    if disp_original_lengths:
        disp_stat["original_lengths_by_id"] = {
            key: value for key, value in disp_original_lengths.items()}

    def _text_list_select(values, limit, id_prefix):
        def _render(value):
            raw = str(value).strip()
            return _context_text(value, 300), len(raw) > 300
        def _id(value, index):
            return f"{id_prefix}:{index + 1}"
        return _review_projection_select(
            values, limit=limit, priority=lambda item, index: (0, index),
            render_item=_render, id_fn=_id)

    scope_rows, scope_stat = _review_projection_select(
        trusted["scope"], limit=12, priority=lambda item, index: (0, index),
        render_item=lambda item: (_context_text(item, 300),
                                  len(str(item).strip()) > 300),
        id_fn=lambda item, index: f"scope:{index + 1}")
    must_fix, must_fix_stat = _text_list_select(
        trusted["must_fix"], 20, "must_fix")
    recommendations, rec_stat = _text_list_select(
        trusted["recommendations"], 12, "recommendations")
    not_verified, nv_stat = _text_list_select(
        trusted["not_verified"], 12, "not_verified")
    residual_risks, rr_stat = _text_list_select(
        trusted["residual_risks"], 12, "residual_risks")

    chain_raw: list[dict] = []
    for item in prior_ctx.get("history_chain") or []:
        if not isinstance(item, dict):
            continue
        row = {}
        for key in ("round", "request_key", "verdict", "candidate_sha256",
                    "materials_sha256", "finding_ids"):
            if item.get(key) not in (None, ""):
                row[key] = item.get(key)
        if row:
            chain_raw.append(row)

    def _chain_render(item):
        if not isinstance(item, dict):
            return {}, False
        row = {}
        truncated = False
        for key in ("round", "request_key", "verdict", "candidate_sha256",
                    "materials_sha256", "finding_ids"):
            value = item.get(key)
            if value in (None, ""):
                continue
            if isinstance(value, list):
                row[key] = [_context_text(v, 200) for v in value[:50]]
                if len(value) > 50 or any(len(str(v)) > 200 for v in value):
                    truncated = True
            elif isinstance(value, str):
                row[key] = _context_text(value, 300)
                if len(value) > 300:
                    truncated = True
            else:
                row[key] = value
        return row, truncated

    # 轮次链保留最近的若干轮（时间顺序不可丢）；披露省略的较旧轮次。
    chain_kept = chain_raw[-4:]
    chain = []
    chain_truncated = 0
    for item in chain_kept:
        row, was_truncated = _chain_render(item)
        chain.append(row)
        if was_truncated:
            chain_truncated += 1
    chain_stat = {
        "original_count": len(chain_raw),
        "kept_count": len(chain),
        "omitted_count": len(chain_raw) - len(chain),
        "truncated_item_count": chain_truncated,
        "complete": len(chain_raw) == len(chain) and chain_truncated == 0,
    }
    if chain_raw[:-4]:
        chain_stat["omitted_sample_ids"] = [
            f"round:{item.get('round', '?')}" for item in chain_raw[:-4][:20]]

    projection_fields = {
        "summary": summary_stat,
        "next_step": next_step_stat,
        "review_scope": scope_stat,
        "findings": findings_stat,
        "history": history_stat,
        "root_cause_analysis": root_stat,
        "must_fix": must_fix_stat,
        "recommendations": rec_stat,
        "not_verified": nv_stat,
        "residual_risks": rr_stat,
        "dispositions": disp_stat,
        "history_chain": chain_stat,
    }
    # “未记录处置”只表示来源记录里确实没有该未决项的处置；被投影上限省略的
    # 已有处置属于截断披露，不能混同为未处置。
    disposed_ids = {str(item.get("id") or "").upper()
                    for item in dispositions_raw if isinstance(item, dict)}
    missing_dispositions = [fid for fid in unresolved_ids
                            if fid not in disposed_ids]
    for stat in projection_fields.values():
        stat["source_locator"] = (
            f"request_key={source_key}; reply_sha256={source_reply}")
    projection = {
        "schema": CONSULT_PRIOR_REVIEW_PROJECTION_SCHEMA,
        "source_request_key": source_key,
        "source_reply_sha256": source_reply,
        "fields": projection_fields,
        "complete": all(stat.get("complete") for stat in
                        projection_fields.values()),
        "has_omissions": any(stat.get("omitted_count", 0)
                             for stat in projection_fields.values()),
        "has_truncations": any(stat.get("truncated_item_count", 0)
                               for stat in projection_fields.values()),
        "unresolved_finding_ids": unresolved_ids,
        "missing_dispositions": missing_dispositions,
        "note": ("有界投影：先保留阻断/重大未决项及其关联，再按稳定原序截断；"
                 "未显示项详见字段计数与来源定位，不代表不存在或已解决。"),
    }
    payload = {
        "schema": CONSULT_PRIOR_REVIEW_SCHEMA,
        "source": {
            "request_key": source_key,
            "reply_sha256": source_reply,
            "copilot_version": prior["copilot_version"],
            "actual_model": prior["actual_model"],
            "fallback_used": prior["fallback_used"],
            "verdict": prior["verdict"],
            "candidate_sha256": prior["candidate_sha256"],
            "materials_sha256": prior["materials_sha256"],
        },
        "current_candidate_sha256": current,
        "candidate_relation": relation,
        "summary": summary_rows[0] if summary_rows else "",
        "review_scope": scope_rows,
        "findings": findings,
        "history": history,
        "root_cause_analysis": root_causes,
        "next_step": next_step_rows[0] if next_step_rows else {},
        "must_fix": must_fix,
        "recommendations": recommendations,
        "not_verified": not_verified,
        "residual_risks": residual_risks,
        "dispositions": dispositions,
        "history_chain": chain,
        "projection": projection,
    }
    payload["sha256"] = consult_prior_review_digest(payload)
    return payload
def _candidate_relation(current: str, prior: str) -> str:
    if not current or not prior:
        return "unknown"
    if current == prior:
        return "same_candidate"
    return "new_candidate"
def validate_consult_prior_review(context: dict,
                                  current_candidate_sha: str = "",
                                  *, require_current: bool = True) -> str:
    """校验工具构建的 CONSULT 关联 REVIEW 上下文；返回其 SHA-256。"""
    if not isinstance(context, dict):
        raise CognitionUsageError(
            "cognition_consult_prior_review_invalid",
            "consult_prior_review 必须是工具生成的参考对象")
    schema = context.get("schema")
    if schema in LEGACY_CONSULT_PRIOR_REVIEW_SCHEMAS:
        if require_current:
            raise CognitionUsageError(
                "cognition_consult_prior_review_invalid",
                "新请求必须使用当前契约的 copilot-consult-prior-review/v2 投影")
    elif schema != CONSULT_PRIOR_REVIEW_SCHEMA:
        raise CognitionUsageError(
            "cognition_consult_prior_review_invalid",
            "consult_prior_review 必须是工具生成的 "
            "copilot-consult-prior-review/v2 对象")
    required_keys = (
        "source", "current_candidate_sha256", "candidate_relation",
        "summary", "review_scope", "findings", "history",
        "root_cause_analysis", "next_step", "must_fix", "recommendations",
        "not_verified", "residual_risks", "dispositions", "history_chain",
        "sha256")
    for key in required_keys:
        if key not in context:
            raise CognitionUsageError(
                "cognition_consult_prior_review_invalid",
                f"consult_prior_review 缺少必要字段：{key}")
    if schema == CONSULT_PRIOR_REVIEW_SCHEMA:
        projection = context.get("projection")
        if not isinstance(projection, dict) or projection.get("schema") != \
                CONSULT_PRIOR_REVIEW_PROJECTION_SCHEMA:
            raise CognitionUsageError(
                "cognition_consult_prior_review_invalid",
                "consult_prior_review 缺少当前契约的投影完整性元数据")
        fields = projection.get("fields")
        if not isinstance(fields, dict) or any(
                name not in fields for name in (
                    "summary", "next_step", "review_scope", "findings",
                    "history", "root_cause_analysis", "must_fix",
                    "recommendations", "not_verified", "residual_risks",
                    "dispositions", "history_chain")):
            raise CognitionUsageError(
                "cognition_consult_prior_review_invalid",
                "consult_prior_review 的字段级投影计量不完整")
    source = context.get("source")
    if not isinstance(source, dict) or not str(
            source.get("request_key") or "") or not str(
            source.get("reply_sha256") or ""):
        raise CognitionUsageError(
            "cognition_consult_prior_review_invalid",
            "consult_prior_review 缺少可追溯的来源 request_key/reply_sha256")
    if schema == CONSULT_PRIOR_REVIEW_SCHEMA:
        projection = context.get("projection")
        if (str(projection.get("source_request_key") or "")
                != str(source.get("request_key") or "")
                or str(projection.get("source_reply_sha256") or "")
                != str(source.get("reply_sha256") or "")):
            raise CognitionUsageError(
                "cognition_consult_prior_review_invalid",
                "consult_prior_review 的投影来源定位与 source 不一致")
    stored = str(context.get("sha256") or "")
    computed = consult_prior_review_digest(context)
    if not stored or stored != computed:
        raise CognitionUsageError(
            "cognition_consult_prior_review_invalid",
            "consult_prior_review 摘要缺失或不匹配（被修改或结构不完整）")
    expected_relation = _candidate_relation(
        str(context.get("current_candidate_sha256") or "").strip(),
        str(source.get("candidate_sha256") or "").strip())
    if str(context.get("candidate_relation") or "") != expected_relation:
        raise CognitionUsageError(
            "cognition_consult_prior_review_invalid",
            "consult_prior_review 的 candidate_relation 与来源/当前候选不一致")
    expected = str(current_candidate_sha or "").strip()
    current = str(context.get("current_candidate_sha256") or "").strip()
    if current != expected:
        raise CognitionUsageError(
            "cognition_consult_prior_review_candidate_mismatch",
            f"consult_prior_review 的当前候选 {current!r} 与请求候选 "
            f"{expected!r} 不一致")
    return stored
def render_consult_prior_review(context: dict) -> str:
    """把关联 REVIEW 的参考材料渲染成确定性 Markdown（有界，旧判断声明）。"""
    if not isinstance(context, dict) or context.get("schema") not in (
            CONSULT_PRIOR_REVIEW_SCHEMA, *LEGACY_CONSULT_PRIOR_REVIEW_SCHEMAS):
        return ""
    source = context.get("source") or {}
    lines = [
        "## 关联的上一轮 REVIEW 判断（工具生成的参考材料；旧判断不是本轮新证据）",
        "",
        f"- 来源：request_key={source.get('request_key')}；"
        f"reply_sha256={source.get('reply_sha256')}；"
        f"version={source.get('copilot_version') or '(未知)'}；"
        f"model={source.get('actual_model') or '(未知)'}；"
        f"fallback_used={source.get('fallback_used')}；"
        f"verdict={source.get('verdict')}。",
        f"- 来源候选/材料：candidate={source.get('candidate_sha256') or '(缺失)'}；"
        f"materials={source.get('materials_sha256') or '(缺失)'}。",
        f"- 候选关系：{context.get('candidate_relation')}；当前候选="
        f"{context.get('current_candidate_sha256') or '(未提供)'}。",
        "- 边界声明：这是 REVIEW 的旧判断，只供定位根因、未解决项、既有处置与"
        "下一步；它不是父 CONSULT，不是本轮新证据，不替代本轮独立判断，也不豁免"
        "首次真实工程 PARTIAL 的强制 CONSULT。当前材料与它冲突时以当前材料为准。",
    ]
    if context.get("summary"):
        lines.append(f"- REVIEW 摘要：{context.get('summary')}")
    if context.get("review_scope"):
        lines.append("- 评审范围：" + "；".join(context.get("review_scope") or []))
    findings = context.get("findings") or []
    if findings:
        lines += ["", "### REVIEW findings（含类型/严重度/范围）"]
        for item in findings:
            if not isinstance(item, dict):
                continue
            loc = ""
            if item.get("file"):
                loc = f" @ {item.get('file')}" + (
                    f":{item.get('line')}" if item.get("line") else "")
            lines.append(
                f"- {item.get('id')} [{item.get('severity')}/{item.get('kind')}"
                + (f"/{item.get('scope')}" if item.get("scope") else "")
                + f"]{loc}: {item.get('summary')}")
            if item.get("evidence"):
                lines.append(f"  - 依据：{item.get('evidence')}")
            if item.get("impact"):
                lines.append(f"  - 影响：{item.get('impact')}")
            if item.get("suggestion"):
                lines.append(f"  - 建议：{item.get('suggestion')}")
            if item.get("release_conditions"):
                lines.append("  - 解除条件：" + "；".join(
                    item.get("release_conditions") or []))
    history = context.get("history") or []
    if history:
        lines += ["", "### REVIEW 历史 finding 核销"]
        for item in history:
            if isinstance(item, dict):
                lines.append(
                    f"- {item.get('id')}: {item.get('status')}"
                    + (f"；依据：{item.get('basis')}"
                       if item.get("basis") else ""))
    root_causes = context.get("root_cause_analysis") or []
    if root_causes:
        lines += ["", "### REVIEW 根因聚合（root_cause_analysis）"]
        for item in root_causes:
            if not isinstance(item, dict):
                continue
            lines.append(
                "；".join(f"{key}={value}" for key, value in item.items()))
    next_step = context.get("next_step")
    if isinstance(next_step, dict) and next_step:
        lines += ["", "### REVIEW 退出建议（next_step）"]
        lines.append("；".join(
            f"{key}={value}" for key, value in next_step.items()))
    for label, key in (("must_fix", "must_fix"),
                       ("不阻塞建议", "recommendations"),
                       ("未验证", "not_verified"),
                       ("剩余风险", "residual_risks")):
        values = context.get(key) or []
        if values:
            lines.append(f"- {label}：" + "；".join(values))
    dispositions = context.get("dispositions") or []
    if dispositions:
        lines += ["", "### 已记录的 Finding 处置（REPORTED，不是你的验证）"]
        for item in dispositions:
            if isinstance(item, dict):
                lines.append(
                    f"- {item.get('id')}: "
                    + "；".join(f"{key}={value}"
                               for key, value in item.items()
                               if key != "id"))
    projection = context.get("projection")
    if isinstance(projection, dict):
        missing = projection.get("missing_dispositions") or []
        if missing:
            lines.append(
                "- 未记录处置的未决项：" + ", ".join(str(x) for x in missing)
                + "（不得推断为已解决；按当前材料与来源记录核实）")
        fields = projection.get("fields") if isinstance(
            projection.get("fields"), dict) else {}
        disclosures = []
        for name, stat in fields.items():
            if not isinstance(stat, dict) or not isinstance(stat, dict):
                continue
            if stat.get("complete"):
                continue
            part = (f"- {name}：原始 {stat.get('original_count', 0)} 项，"
                    f"保留 {stat.get('kept_count', 0)} 项，"
                    f"省略 {stat.get('omitted_count', 0)} 项")
            if stat.get("truncated_item_count"):
                part += f"，单项截断 {stat.get('truncated_item_count')} 项"
            if isinstance(stat.get("original_length"), int) and isinstance(
                    stat.get("kept_length"), int):
                part += (f"，截断前长度 {stat.get('original_length')}，"
                         f"保留长度 {stat.get('kept_length')}")
            if stat.get("critical_omitted_ids"):
                part += ("；关键未决项被省略："
                         + ", ".join(str(x) for x in
                                     stat.get("critical_omitted_ids")))
            if stat.get("omitted_sample_ids"):
                part += ("；省略样例："
                         + ", ".join(str(x) for x in
                                     stat.get("omitted_sample_ids")[:10]))
            if stat.get("truncated_item_ids"):
                part += ("；截断项："
                         + ", ".join(str(x) for x in
                                     stat.get("truncated_item_ids")))
            if stat.get("truncated_fields"):
                part += ("；受影响字段："
                         + ", ".join(str(x) for x in
                                     stat.get("truncated_fields")))
            if isinstance(stat.get("truncated_fields_by_id"), dict) and \
                    stat.get("truncated_fields_by_id"):
                part += ("；受影响项字段："
                         + "；".join(
                             f"{item_id}=" + ",".join(str(field) for field in fields)
                             for item_id, fields in
                             stat["truncated_fields_by_id"].items()))
            if isinstance(stat.get("original_lengths_by_id"), dict) and \
                    stat.get("original_lengths_by_id"):
                part += ("；截断前长度："
                         + "；".join(
                             f"{item_id}=" + ",".join(
                                 f"{field}:{length}" for field, length
                                 in lengths.items())
                             for item_id, lengths in
                             stat["original_lengths_by_id"].items()))
            if not stat.get("truncated_fields_by_id") and isinstance(
                    stat.get("original_lengths"), dict) and \
                    stat.get("original_lengths"):
                part += ("；截断前长度："
                         + ",".join(
                             f"{field}:{length}" for field, length in
                             stat["original_lengths"].items()))
            if stat.get("source_locator"):
                part += f"；来源定位：{stat.get('source_locator')}"
            part += "；最小补取：按来源定位核对完整原文后再判断"
            disclosures.append(part)
        if disclosures:
            lines += ["", "### 投影完整性披露（有界投影）", *disclosures,
                      "", "- 未显示的条目不得视为不存在或已解决；完整来源按 "
                      "request_key/reply_sha256 在本地追溯或作为最小补证依据。"]
    chain = context.get("history_chain") or []
    if chain:
        lines += ["", "### REVIEW 轮次链（只用于识别重复根因与演进）"]
        for item in chain:
            if isinstance(item, dict):
                lines.append(
                    f"- 第 {item.get('round')} 轮：verdict={item.get('verdict')}；"
                    f"request_key={item.get('request_key')}；"
                    f"findings={', '.join(item.get('finding_ids') or []) or '无'}；"
                    f"candidate={item.get('candidate_sha256')}")
    lines.append("")
    return "\n".join(lines)
