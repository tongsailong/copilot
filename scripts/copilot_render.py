#!/usr/bin/env python3
"""Copilot CLI copilot_render module (V13.0.0 split)."""
from __future__ import annotations

import json
import os
import sol_call as SC
from copilot_cli_common import (AUTHORIZATION_BOUNDARY, CliFsError)

def _bullets(items: list[str], empty: str = "（无）") -> list[str]:
    return [f"- {item}" for item in items] if items else [empty]


def _invalid_reasons(record: dict) -> list[str]:
    """无效裁定的可见原因（只用于人读报告标题与结论行，不改变记录字段）。"""
    reasons: list[str] = []
    if record.get("response_valid") is False:
        reasons.append("响应无效")
    if record.get("identity_valid") is False:
        reasons.append("模型身份不符")
    drift = record.get("candidate_drift")
    if isinstance(drift, dict) and drift:
        reasons.append("调用期间候选漂移")
    problems = [str(item) for item in record.get("binding_problems") or [] if item]
    criteria = [str(item) for item in record.get("criteria_problems") or [] if item]
    problems = [item for item in problems if item not in criteria]
    if problems:
        reasons.append("绑定问题:" + ",".join(problems))
    if criteria:
        reasons.append("条件问题:" + ",".join(criteria))
    adjusted = [str(item) for item in record.get("verdict_adjusted") or [] if item]
    if adjusted:
        reasons.append("确定性收窄:" + ",".join(adjusted))
    return reasons or ["未通过有效性校验"]


def _consult_result_valid(record: dict) -> bool:
    """CONSULT 结果是否可作为建议消费：与缓存/父记录/verify 共用统一裁决。"""
    return bool(SC.decide_record_use(record, "consult_output").get("allowed"))


def _consult_invalid_reasons(record: dict) -> list[str]:
    decision = SC.decide_record_use(record, "consult_output")
    return list(decision.get("reasons") or ["未通过有效性校验"])


def _review_result_valid(record: dict) -> bool:
    """REVIEW 裁定是否有效。

    新记录（带请求快照）必须与缓存复用、父记录继承、verify 使用同一完整核验；
    历史/合成记录缺少请求快照时沿用原存储裁定标记（只影响旧证据展示）。
    """
    if isinstance(record.get("request_inputs"), dict) and record.get("request_inputs"):
        return bool(SC.decide_record_use(record, "review_output").get("allowed"))
    return bool(record.get("ruling_valid"))


def _reasoning_lines(record: dict) -> list[str]:
    """推理强度证据分层：请求参数已验证 ≠ 上游实际算力已独立验证。"""
    effort = record.get("reasoning_effort")
    evidence = record.get("reasoning_evidence")
    if isinstance(evidence, dict):
        level = str(evidence.get("level") or "")
        echo = evidence.get("upstream_echo") or {}
        if level == "request+echo":
            return [f"- 推理强度：{effort}（请求参数已验证；上游回显 "
                    f"effort={echo.get('effort')}/mode={echo.get('mode')} 一致——"
                    "回显只证明服务端接受了该参数，不等于对上游实际算力的独立验证）"]
        return [f"- 推理强度：{effort}（仅请求参数已验证：出站请求显式携带 {effort} 并绑定"
                " request_sha256；上游未回显 effort/mode，未做上游验证）"]
    # 历史记录（11.6.0 之前）没有证据分层字段：照原样展示回显，不追加新主张。
    return [f"- 推理强度：{effort}（回显 {record.get('reasoning_resolved')}）"]


def _next_step_lines(next_step: object) -> list[str]:
    """把 REVIEW 的可选 next_step 渲染为确定性条目；缺失返回空列表。"""
    if not isinstance(next_step, dict) or not next_step:
        return []
    labels = (
        ("action", "action"),
        ("reason", "reason"),
        ("why_self_verify_insufficient", "自验为何不足"),
        ("rereview_focus", "下轮焦点"),
        ("minimal_evidence", "最小必要证据"),
        ("stop_condition", "停止条件"),
    )
    lines: list[str] = []
    seen: set[str] = set()
    for key, label in labels:
        value = next_step.get(key)
        if value in (None, ""):
            continue
        seen.add(key)
        lines.append(f"- {label}：{value}")
    for key, value in next_step.items():
        if key in seen or value in (None, ""):
            continue
        if isinstance(value, (list, tuple)):
            value = "；".join(str(item) for item in value)
        lines.append(f"- {key}：{value}")
    return lines


def _root_cause_blocks(items: object) -> list[list[str]]:
    """把可选 root_cause_analysis 渲染成按项分组的条目；缺失返回空列表。"""
    if not isinstance(items, list):
        return []
    labels = (
        ("cause", "共同根因"),
        ("related_findings", "关联 Findings"),
        ("evidence", "依据"),
        ("applicability_limits", "适用限制"),
        ("systemic_limitations", "系统性局限"),
        ("local_fix_tradeoff", "局部修复取舍"),
        ("recommended_action", "建议动作"),
        ("rationale", "理由"),
        ("verification", "验证"),
    )
    blocks: list[list[str]] = []
    for item in items:
        if not isinstance(item, dict) or not item:
            continue
        rows: list[str] = []
        seen: set[str] = set()
        for key, label in labels:
            value = item.get(key)
            if value in (None, "", []):
                continue
            seen.add(key)
            if isinstance(value, (list, tuple)):
                value = "、".join(str(entry) for entry in value)
            rows.append(f"- {label}：{value}")
        for key, value in item.items():
            if key in seen or value in (None, "", []):
                continue
            if isinstance(value, (list, tuple)):
                value = "、".join(str(entry) for entry in value)
            rows.append(f"- {key}：{value}")
        if rows:
            blocks.append(rows)
    return blocks


def render_markdown(record: dict) -> str:
    mode = str(record.get("mode") or "CONSULT")
    verdict = str(record.get("verdict") or "").upper()
    if mode == "REVIEW":
        # 有效性优先：无效裁定（兜底、条件问题、绑定问题、候选漂移等）不得在标题里
        # 显示为正式 PASS/BLOCKED。原始 verdict 与原文仍完整保留，另行标注。
        title = f"# FINAL REVIEW — {verdict}"
        if not _review_result_valid(record):
            title = "# FINAL REVIEW — 无有效裁定"
            reasons = _invalid_reasons(record)
            if reasons:
                title += "（" + "、".join(reasons) + "）"
    else:
        if _consult_result_valid(record):
            title = "# CONSULT（建议，不是审批）"
        else:
            title = ("# CONSULT（无效结果，不作为建议："
                     + "、".join(_consult_invalid_reasons(record)) + "）")
    identity_lines = [
        f"- 结束时间：{record.get('completed_at') or ''}",
        "## MODEL_IDENTITY",
        f"- 请求模型：{record.get('requested_model') or ''}",
        f"- 实际模型：{record.get('actual_model') or ''}",
        f"- fallback：{record.get('fallback_used')}",
    ]
    if record.get("fallback_used"):
        identity_lines.append(
            f"- 回退层级：第 {record.get('fallback_tier', '?')} 级备用"
            f"（{record.get('fallback_model') or record.get('requested_model') or ''}）")
    attempt_order = record.get("model_attempt_order")
    if isinstance(attempt_order, list) and attempt_order:
        identity_lines.append(
            "- 尝试顺序：" + " → ".join(str(item) for item in attempt_order))
    if "identity_valid" in record:
        identity_lines.append(f"- 身份有效：{record.get('identity_valid')}")
    if "response_valid" in record:
        identity_lines.append(f"- 响应有效：{record.get('response_valid')}")
    consult_status = SC.consult_result_validity(record) \
        if mode != "REVIEW" else {}
    if mode == "REVIEW":
        if record.get("fallback_used"):
            identity_lines.append("- 结果来源：fallback_used=True（需按裁定有效性"
                                  "与授权备用核验判断，不单独构成成功接管声明）")
    elif consult_status.get("authorized_fallback_success"):
        identity_lines.append("- 结果来源：授权备用模型（fallback）成功接管，"
                              "不等同于主模型回复")
    elif record.get("fallback_used"):
        identity_lines.append("- 结果来源：fallback_used=True，但未通过授权备用/"
                              "有效性核验，不作为成功接管依据")
    lines = [title, "", *identity_lines,
             *_reasoning_lines(record),
             f"- 零工具：{record.get('zero_tool')}",
             f"- 尝试次数：{record.get('attempts_count')}",
             f"- 响应 ID：{record.get('response_id') or ''}",
             f"- 请求摘要：{record.get('request_sha256') or ''}",
             f"- 回复摘要：{record.get('reply_sha256') or ''}",
             f"- 材料摘要：{record.get('materials_sha256') or ''}"]
    if record.get("candidate_sha256"):
        lines.append(f"- 候选摘要：{record.get('candidate_sha256')}")
    if mode == "CONSULT" and record.get("problem_type"):
        lines.append(f"- 问题类型：{record.get('problem_type')}")
    if mode == "REVIEW":
        lines.append(f"- 裁定有效：{_review_result_valid(record)}")
        if _review_result_valid(record):
            lines += ["", f"**{verdict}**：{record.get('summary') or ''}", ""]
        else:
            original = str(record.get("verdict_original")
                           or record.get("verdict") or "").upper()
            lines += ["", f"**原始回复裁词：{original or '（无）'}（无效，不作为裁定）**", "",
                      f"原始摘要：{record.get('summary') or ''}", ""]
        if record.get("verdict_adjusted"):
            lines += ["确定性收窄：" + ", ".join(record["verdict_adjusted"]), ""]
        next_step = record.get("next_step")
        if isinstance(next_step, dict) and next_step:
            heading = "## 退出建议（next_step）"
            if not _review_result_valid(record):
                heading += "（无效记录原始内容，不作为建议）"
            lines += ["", heading, ""]
            lines += _next_step_lines(next_step)
        lines += ["", "## 完成条件", ""]
        criteria = record.get("criteria") or []
        if criteria:
            lines += ["| ID | 归属 | 状态 | 模型自报 | 依据 |", "|---|---|---|---|---|"]
            for item in criteria:
                owner = str(item.get("owner") or "model")
                if item.get("check"):
                    owner += f"/{item['check']}"
                lines.append(
                    f"| {item.get('id')} | {owner} | {item.get('status')} | "
                    f"{item.get('model_status') or '-'} | "
                    f"{(item.get('evidence') or '').replace('|', '/')} |")
        else:
            lines.append("（未返回完成条件逐项结果）")
        if record.get("history"):
            lines += ["", "## 历史问题核销", ""]
            lines += ["| ID | 状态 | 依据 |", "|---|---|---|"]
            for item in record.get("history") or []:
                lines.append(f"| {item.get('id')} | {item.get('status')} | "
                             f"{(item.get('basis') or '').replace('|', '/')} |")
        lines += ["", "## Findings", ""]
        findings = record.get("findings") or []
        if findings:
            for item in findings:
                where = item.get("file") or ""
                if item.get("line"):
                    where += f":{item['line']}"
                scope = item.get("scope")
                scope_text = f"/{scope}" if scope else ""
                lines.append(f"- [{item.get('severity')}] {item.get('id')} "
                             f"({item.get('kind') or 'defect'}{scope_text}) "
                             f"{where} {item.get('summary') or ''}".rstrip())
                if item.get("evidence"):
                    lines.append(f"  - 依据：{item['evidence']}")
                if item.get("impact"):
                    lines.append(f"  - 影响：{item['impact']}")
                if item.get("suggestion"):
                    lines.append(f"  - 建议：{item['suggestion']}")
                for condition in item.get("release_conditions") or []:
                    lines.append(f"  - 解除条件：{condition}")
        else:
            lines.append("（无）")
        root_causes = _root_cause_blocks(record.get("root_cause_analysis"))
        if root_causes:
            heading = "## 根因分析（root_cause_analysis）"
            if not _review_result_valid(record):
                heading += "（无效记录原始内容，不作为结论）"
            lines += ["", heading, ""]
            for index, rows in enumerate(root_causes, start=1):
                if index > 1:
                    lines.append("")
                lines.append(f"### 根因 {index}")
                lines += rows
        lines += ["", "## MUST_FIX / 下一步 / 待决事项", ""]
        lines += _bullets(record.get("must_fix") or record.get("next_actions")
                          or [])
        if record.get("recommendations"):
            lines += ["", "## 建议（不阻塞 PASS）", ""]
            lines += _bullets(record.get("recommendations") or [])
        lines += ["", "## 未验证", ""]
        lines += _bullets(record.get("not_verified")
                          or record.get("unverified") or [])
        lines += ["", "## 剩余风险", ""]
        lines += _bullets(record.get("residual_risks") or [])
        lines += ["", "## 审查范围", ""]
        lines += _bullets(record.get("scope") or [])
        visual = record.get("visual_review") or {}
        if visual:
            lines += ["", "## 视觉评审", ""]
            lines.append(
                f"- 需要真实图片：{visual.get('required')}；"
                f"带图：{visual.get('image_count', 0)} 张；"
                f"满足：{visual.get('satisfied')}；"
                f"场景说明齐全：{visual.get('labels_complete')}")
            if visual.get("signals"):
                lines.append(f"- 判定信号：{'、'.join(visual['signals'])}")
            downgrade = visual.get("downgrade") or {}
            if downgrade:
                lines.append(f"- 文字降级理由：{downgrade.get('reason') or ''}")
            lines.append("- 模型是否理解画面：未验证（工具只证明带图请求被上游接受；"
                         "需对照原图独立核实回复中的画面特征）")
        if _review_result_valid(record):
            lines += ["", f"> {AUTHORIZATION_BOUNDARY}", ""]
        else:
            lines += ["", "> 本记录无有效裁定：上方的原始回复与原始摘要不作为结论，"
                          "Copilot PASS 提示不适用，且不产生任何操作授权；任何操作仍须由"
                          "用户单独授权。", ""]
    else:
        consult_valid = _consult_result_valid(record)
        bad = "" if consult_valid else "（无效记录原始内容，不作为建议）"
        if not consult_valid:
            lines += ["", "> 本记录无效：以下原始内容仅供诊断，不作为建议，"
                          "也不进入后续复用或决策依据。", ""]
        if "assessment" in record:
            # V5.4 CONSULT_RESPONSE 形态（11.5.0 起）。
            lines += ["", f"**独立判断**{bad}：{record.get('assessment') or ''}", "",
                      f"**根因**{bad}：{record.get('root_cause') or ''}", "",
                      f"**推荐方案**{bad}：{record.get('recommendation') or ''}", ""]
            if record.get("quality_hints"):
                lines.append(
                    f"- 质量提示{bad}：{'、'.join(record['quality_hints'])}（诊断提示，"
                    "不阻塞有效记录的消费；无效记录不得据此恢复为有效建议）")
            lines += [f"## 建议的下一步（next_actions）{bad}", ""]
            lines += _bullets(record.get("next_actions") or [])
            for key, label in (("solution", "可执行方案（按优先级）"),
                               ("discoveries", "主动发现（材料未问但影响目标）"),
                               ("challenges", "对现有假设与方案的挑战"),
                               ("options", "可行方案（收益 / 代价）"),
                               ("risks", "风险"),
                               ("evidence_gaps", "证据缺口（NOT_VERIFIED）"),
                               ("user_decision", "需要用户决定的事项")):
                items = record.get(key) or []
                if items:
                    lines += ["", f"## {label}{bad}", ""]
                    lines += _bullets(items)
            visual = record.get("visual_review") or {}
            if visual:
                lines += ["", "## 视觉评审", ""]
                lines.append(
                    f"- 需要真实图片：{visual.get('required')}；"
                    f"带图：{visual.get('image_count', 0)} 张；"
                    f"满足：{visual.get('satisfied')}")
                if visual.get("signals"):
                    lines.append(f"- 判定信号：{'、'.join(visual['signals'])}")
                downgrade = visual.get("downgrade") or {}
                if downgrade:
                    lines.append(f"- 文字降级理由：{downgrade.get('reason') or ''}")
            if consult_valid:
                lines += ["", "> 结论是认知输入，不是工程决策；由 ZCode 核实并决定是否采纳。"
                              "技术取舍由 ZCode 自主决定，确需用户授权的事项须单独取得授权。", ""]
            else:
                lines += ["", "> 本记录无效：以上内容仅为原始诊断，不作为建议，"
                              "不进入后续复用或决策依据。", ""]
            lines += ["", "## 原始回复", "", "```text", record.get("reply_text") or "",
                      "```", ""]
            return "\n".join(lines)
        lines += ["", f"**判断**{bad}：{record.get('judgment') or ''}", "",
                  f"**问题本质**{bad}：{record.get('essence') or ''}", "",
                  f"**根因**{bad}：{record.get('root_cause') or ''}", "",
                  f"**根因依据**{bad}：{record.get('root_cause_evidence') or ''}", "",
                  f"**当前做法的问题**{bad}：{record.get('approach_problems') or ''}", "",
                  f"**推荐方向**{bad}：{record.get('strategy') or ''}", ""]
        priority = [str(item) for item in record.get("priority") or [] if item]
        if priority:
            lines += [f"**优先级**{bad}", ""]
            lines += _bullets(priority)
            lines.append("")
        lines += [f"## 建议的下一步{bad}", ""]
        lines += _bullets(record.get("next_steps") or [])
        visual = record.get("visual_review") or {}
        if visual:
            lines += ["", "## 视觉评审", ""]
            lines.append(
                f"- 需要真实图片：{visual.get('required')}；"
                f"带图：{visual.get('image_count', 0)} 张；"
                f"满足：{visual.get('satisfied')}")
            if visual.get("signals"):
                lines.append(f"- 判定信号：{'、'.join(visual['signals'])}")
            downgrade = visual.get("downgrade") or {}
            if downgrade:
                lines.append(f"- 文字降级理由：{downgrade.get('reason') or ''}")
        for key, label in (("risks", "风险"), ("tradeoffs", "关键取舍"),
                           ("alternatives", "备选方案"),
                           ("investigation", "优先调查"),
                           ("challenges", "对当前方案的挑战"),
                           ("assumptions", "关键假设"),
                           ("decisions", "待决事项（区分用户授权与 ZCode 技术取舍）"),
                           ("verify", "验证信号"),
                           ("reconsult", "需要重新咨询的条件"),
                           ("unverified", "未验证")):
            items = record.get(key) or []
            if items:
                lines += ["", f"## {label}{bad}", ""]
                lines += _bullets(items)
        lines += ["", "> 结论是认知输入，不是工程决策；由 ZCode 核实并决定是否采纳。"
                      "技术取舍由 ZCode 自主决定，确需用户授权的事项须单独取得授权。", ""]
    lines += ["", "## 原始回复", "", "```text", record.get("reply_text") or "",
              "```", ""]
    return "\n".join(lines)


def _record_names(out_dir: str) -> list[str]:
    """列出输出目录内的记录文件；目录不可读按持久化 I/O 错误（7）处理。"""
    try:
        return sorted(os.listdir(out_dir), reverse=True)
    except OSError as exc:
        raise CliFsError(f"输出目录不可读：{out_dir}：{exc}") from None


def find_reusable(out_dir: str, *, mode: str, materials_sha: str,
                  candidate_sha: str, model: str, request_key: str,
                  images_sha: str = "") -> dict | None:
    """复用判定按**完整请求指纹**（材料/候选/模型/图片/背景/问题/条件）比对。

    只比材料与候选不够：同一份材料换一个问题、换一组条件或换一段背景，就是另一个
    请求，必须重新付费调用。
    """
    for name in _record_names(out_dir):
        if not name.endswith(".json"):
            continue
        path = os.path.join(out_dir, name)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                record = json.load(handle)
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        if str(record.get("mode") or "").upper() != mode:
            continue
        if str(record.get("request_key") or "") != request_key:
            continue
        if record.get("materials_sha256") != materials_sha:
            continue
        if str(record.get("candidate_sha256") or "") != candidate_sha:
            continue
        if str(record.get("requested_model") or "") != model:
            continue
        if str(record.get("images_sha256") or "") != images_sha:
            continue
        purpose = {"CONSULT": "consult_cache",
                   "REVIEW": "review_cache"}.get(mode)
        if not purpose:
            continue
        if not SC.decide_record_use(record, purpose).get("allowed"):
            continue
        return {"path": path, "record": record}
    return None


def find_prior_review(out_dir: str, *, candidate_sha: str,
                      criteria_sha: str) -> dict | None:
    """查找同一候选、同一条件合同的既有有效 REVIEW 记录。

    同一候选已经完整评审过时，换一份材料重跑不产生新信息，只是重复付费并可能
    换来一个措辞不同的答案。这里只做本地记录扫描：`--force --reason` 可显式
    放行（用于实质新证据驱动的增量复核），不需要新增任何台账。
    """
    for name in _record_names(out_dir):
        if not name.endswith(".json"):
            continue
        path = os.path.join(out_dir, name)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                record = json.load(handle)
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        if str(record.get("mode") or "").upper() != "REVIEW":
            continue
        if str(record.get("candidate_sha256") or "") != candidate_sha:
            continue
        if not SC.decide_record_use(record, "review_parent").get("allowed"):
            continue
        contract = record.get("criteria_contract")
        prior_sha = ""
        if isinstance(contract, dict):
            prior_sha = str(contract.get("criteria_sha256") or "")
        if not prior_sha:
            rows = [item for item in record.get("criteria_requested") or []
                    if isinstance(item, dict)]
            prior_sha = SC.criteria_identity(rows) if rows else ""
        if prior_sha != criteria_sha:
            continue
        return {"path": path, "record": record}
    return None


def print_summary(record: dict, paths: tuple[str, str]) -> None:
    mode = str(record.get("mode") or "CONSULT")
    tier = record.get("fallback_tier")
    tier_text = (f" fallback_tier={tier}"
                 if isinstance(tier, int) and record.get("fallback_used") else "")
    print(f"mode={mode} MODEL_IDENTITY requested={record.get('requested_model')} "
          f"actual={record.get('actual_model')} "
          f"fallback={record.get('fallback_used')}{tier_text} "
          f"attempts={record.get('attempts_count')} "
          f"latency={record.get('latency_ms')}ms")
    evidence = record.get("reasoning_evidence")
    if isinstance(evidence, dict):
        print(f"reasoning_effort={record.get('reasoning_effort')} "
              f"evidence={evidence.get('level')} "
              f"upstream_echo_matched={evidence.get('upstream_echo_matched')} "
              "(请求参数已验证；不构成上游实际算力的独立验证)")
    if mode == "REVIEW":
        if _review_result_valid(record):
            print(f"verdict={record.get('verdict')} valid=True")
        else:
            original = str(record.get("verdict_original")
                           or record.get("verdict") or "")
            print(f"verdict=无有效裁定 original_verdict={original} "
                  f"valid=False reason={'、'.join(_invalid_reasons(record))}")
        valid = _review_result_valid(record)
        if record.get("summary"):
            # 无效裁定的摘要只是原始回复的一部分，不能以未限定的 summary 呈现。
            label = "summary" if valid else "original_summary（无效，不作为结论）"
            print(f"{label}: {record['summary']}")
        # 退出建议优先于 Findings 展示，避免换方案/自验/定向复审/停止建议被列表淹没。
        next_step = record.get("next_step")
        if isinstance(next_step, dict) and next_step:
            label = "next_step" if valid else "original_next_step（无效，不作为建议）"
            print(f"{label}:")
            for row in _next_step_lines(next_step):
                print(f"  {row}")
        root_causes = _root_cause_blocks(record.get("root_cause_analysis"))
        if root_causes:
            label = ("root_cause_analysis" if valid
                     else "original_root_cause_analysis（无效，不作为结论）")
            print(f"{label}:")
            for index, rows in enumerate(root_causes, start=1):
                print(f"  [{index}]")
                for row in rows:
                    print(f"    {row}")
        must_fix = record.get("must_fix") or record.get("next_actions") or []
        if must_fix:
            label = "must_fix" if valid else "original_must_fix（无效，不作为建议）"
            print(f"{label}:")
            for item in must_fix:
                print(f"  - {item}")
        findings = record.get("findings") or []
        if findings:
            label = "findings" if valid else "original_findings（无效，不作为有效发现）"
            print(label + ": " + ", ".join(
                f"{item.get('id')}/{item.get('severity')}"
                + (f"/{item.get('kind')}" if item.get("kind") else "")
                + (f"/{item.get('scope')}" if item.get("scope") else "")
                for item in findings))
        for key, label in (("recommendations", "recommendations"),
                           ("not_verified", "not_verified"),
                           ("residual_risks", "residual_risks")):
            values = record.get(key) or []
            if values:
                prefix = label if valid else f"original_{label}（无效，仅原始内容）"
                print(f"{prefix}:")
                for item in values:
                    print(f"  - {item}")
        if valid:
            print(AUTHORIZATION_BOUNDARY)
        else:
            print("无有效裁定：原始回复与摘要不作为结论，Copilot PASS 提示不适用，"
                  "且不产生任何操作授权；任何操作仍须由用户单独授权。")
    else:
        consult_valid = _consult_result_valid(record)
        if not consult_valid:
            print("result_valid=False reason="
                  + "、".join(_consult_invalid_reasons(record))
                  + "；以下为无效记录原始内容，不作为建议")
        bad = "" if consult_valid else "（无效，不作为建议）"
        if record.get("problem_type"):
            print(f"problem_type={record.get('problem_type')}")
        v2 = "assessment" in record
        if v2:
            print(f"assessment{bad}: {record.get('assessment') or ''}")
            if record.get("root_cause"):
                print(f"root_cause{bad}: {record['root_cause']}")
            if record.get("recommendation"):
                print(f"recommendation{bad}: {record['recommendation']}")
            if record.get("quality_hints"):
                print("quality_hints" + bad + ": "
                      + ", ".join(record["quality_hints"])
                      + "（诊断提示；无效记录不得据此恢复为有效建议）")
            # 关键执行指导必须在终端可见：否则 ZCode 只消费 assessment 会遗漏
            # solution / evidence_gaps / user_decision 等可直接推进工程的字段。
            for key in ("solution", "next_actions", "evidence_gaps",
                        "user_decision", "discoveries", "challenges", "risks",
                        "options"):
                values = record.get(key) or []
                if values:
                    print(f"{key}{bad}:")
                    for item in values:
                        print(f"  - {item}")
        else:
            print(f"judgment{bad}: {record.get('judgment') or ''}")
            if record.get("essence"):
                print(f"essence{bad}: {record['essence']}")
            if record.get("root_cause"):
                print(f"root_cause{bad}: {record['root_cause']}")
        visual = record.get("visual_review") or {}
        if visual.get("required"):
            print(f"visual_review: satisfied={visual.get('satisfied')} "
                  f"images={visual.get('image_count', 0)}")
        consult_status = SC.consult_result_validity(record)
        if consult_status.get("authorized_fallback_success"):
            print("fallback: 本次 CONSULT 由授权备用模型成功接管"
                  f"（actual={record.get('actual_model')}）；"
                  "字段如实保留，未被冒充为主模型。")
        elif record.get("fallback_used"):
            print("fallback: fallback_used=True，但未通过授权备用/有效性核验"
                  "（actual="
                  f"{record.get('actual_model')}），不得视为授权备用成功接管。")
        steps_key = "next_actions" if v2 else "next_steps"
        if not v2 and record.get(steps_key):
            print(f"{steps_key}{bad}:")
            for item in record[steps_key]:
                print(f"  - {item}")
    print(f"record: {paths[0]}")
    print(f"report: {paths[1]}")


