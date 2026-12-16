#!/usr/bin/env python3
"""Copilot copilot_request module (V13.0.0 refactor)."""
from __future__ import annotations

import hashlib
import re
from copilot_common import _canonical_text, _context_text, _sha256_json, _sha256_text, _text, normalize_request_text
from copilot_policy import CognitionUsageError, normalize_mode
from copilot_inputs import criteria_identity
from copilot_outputs import GENERAL_CONSULT_TYPE
from copilot_review_context import _feedback_value, consult_prior_review_digest, render_consult_prior_review

REQUEST_INPUT_FIELDS = ("mode", "materials_sha256", "candidate_sha256", "model",
                        "images_sha256", "context_sha256", "question_sha256",
                        "criteria_sha256")
OPTIONAL_INPUT_FIELDS = ("problem_type", "feedback_sha256", "reasoning_effort",
                         "review_context_sha256", "feedback_binding_sha256")
def request_input_facts(*, mode: str, materials_sha256: str,
                        candidate_sha256: str, model: str,
                        images_sha256: str = "", context: str = "",
                        question: str = "", criteria: list[dict] | None = None,
                        problem_type: str = "",
                        feedback_sha256: str = "",
                        reasoning_effort: str = "",
                        review_context_sha256: str = "",
                        feedback_binding_sha256: str = "") -> dict:
    """把一次请求的全部输入折成可持久化的字段（不含原文，只留摘要）。

    背景与问题是材料之外的判断条件：同一份材料换了问题就是另一个请求。
    显式问题类型同样改变输出要求与校验口径，因此进入指纹；默认 `general` 与
    `auto`/空值由问题文本决定，已隐含在 `question_sha256` 中，不额外加字段——这样
    v11.2.1 历史记录仍是八项指纹，可原地重算。
    """
    facts = {
        "mode": normalize_mode(mode),
        "materials_sha256": str(materials_sha256 or ""),
        "candidate_sha256": str(candidate_sha256 or ""),
        "model": str(model or ""),
        "images_sha256": str(images_sha256 or ""),
        "context_sha256": hashlib.sha256(
            normalize_request_text(context).encode("utf-8")).hexdigest(),
        "question_sha256": hashlib.sha256(
            normalize_request_text(question).encode("utf-8")).hexdigest(),
        "criteria_sha256": criteria_identity(criteria),
    }
    explicit_type = str(problem_type or "").strip().lower()
    if explicit_type and explicit_type not in ("auto", GENERAL_CONSULT_TYPE):
        facts["problem_type"] = explicit_type
    feedback_sha = str(feedback_sha256 or "").strip().lower()
    if feedback_sha:
        facts["feedback_sha256"] = feedback_sha
    effort_value = str(reasoning_effort or "").strip().lower()
    if effort_value:
        facts["reasoning_effort"] = effort_value
    context_sha = str(review_context_sha256 or "").strip().lower()
    if context_sha:
        facts["review_context_sha256"] = context_sha
    binding_sha = str(feedback_binding_sha256 or "").strip().lower()
    if binding_sha:
        facts["feedback_binding_sha256"] = binding_sha
    return facts
def request_key_from_inputs(inputs: dict) -> str:
    """从持久化的输入字段重算请求指纹（记录复核与首次调用同一算法）。

    可选字段按“记录里是否存在”决定是否参与：旧记录没有 `problem_type`，重算结果
    与它保存的 `request_key` 仍一致。
    """
    payload = {key: str((inputs or {}).get(key) or "")
               for key in REQUEST_INPUT_FIELDS}
    payload["mode"] = normalize_mode(payload["mode"])
    for key in OPTIONAL_INPUT_FIELDS:
        value = str((inputs or {}).get(key) or "").strip().lower()
        if value:
            payload[key] = value
    return hashlib.sha256(
        _canonical_text(payload).encode("utf-8")).hexdigest()
def request_identity(**kwargs) -> str:
    """一次请求的完整有效指纹：材料、候选、模型、推理强度、图片、背景、问题、条件。"""
    return request_key_from_inputs(request_input_facts(**kwargs))
PRIOR_CONSULT_FIELDS = ("assessment", "root_cause", "recommendation", "solution",
                        "next_actions", "risks", "evidence_gaps",
                        "user_decision", "discoveries", "challenges")
PRIOR_FIELD_ORDER = ("goal_context", "goal_increment",
                     "goal_increment_history", "assessment",
                     "recommendation", "next_actions", "root_cause", "solution",
                     "evidence_gaps", "user_decision", "risks",
                     "discoveries", "challenges")
PRIOR_EXCERPT_CHAR_LIMIT = 4_000
PRIOR_FIELD_CHAR_LIMIT = 900
PRIOR_ITEM_CHAR_LIMIT = 240
PRIOR_TRUNCATION_MARK = "…（已截断；完整父记录按 request_key 在本地追溯）"
FEEDBACK_CHAR_LIMIT = 60_000
INVESTIGATION_ITEM_PATTERN = re.compile(
    r"^(?:调查|investigat(?:e|ion))\s*[\[【(（]", re.IGNORECASE)
def is_investigation_item(text: object) -> bool:
    """是否是 next_actions 里的调查请求条目（只影响父摘要顺序与截断）。"""
    return bool(INVESTIGATION_ITEM_PATTERN.match(_text(text)))
def _clip_prior_item(text: str, limit: int, *, keep_tail: bool = False) -> str:
    """单项限长；调查项保留尾部，避免「完成信号」先被截掉。"""
    if len(text) <= limit:
        return text
    keep = max(limit - len(PRIOR_TRUNCATION_MARK), 1)
    if keep_tail and keep >= 40:
        head = max(keep - keep // 3, 1)
        tail = keep - head
        return text[:head] + PRIOR_TRUNCATION_MARK + text[-tail:]
    return text[:keep] + PRIOR_TRUNCATION_MARK
def _prior_field_text(value: object, key: str = "") -> str:
    """父字段的可读文本；列表逐项限长，避免单条长建议占满预算。

    `next_actions` 先按调查请求排序并去重：这些条目决定下一轮是否还需要咨询，
    不能因为普通长建议排在前面而被挤出预算。其他字段保持原顺序与原截断口径。
    """
    if key == "goal_increment_history" and isinstance(value, list):
        rendered_rows = []
        for item in value:
            if not isinstance(item, dict):
                continue
            text = _text(item.get("text"))
            if not text:
                continue
            source_key = _text(item.get("source_request_key"))
            source_reply = _text(item.get("source_reply_sha256"))
            source_note = (f"来源 request_key={source_key}"
                           + (f"；reply_sha256={source_reply}"
                              if source_reply else "")) if source_key else "来源未知"
            rendered_rows.append(
                f"- [{source_note}] "
                + _clip_prior_item(text, PRIOR_ITEM_CHAR_LIMIT))
        return "\n".join(rendered_rows)
    if isinstance(value, list):
        items: list[str] = []
        seen: set[str] = set()
        for item in value:
            text = _text(item)
            if not text:
                continue
            if key == "next_actions":
                if text in seen:
                    continue
                seen.add(text)
            items.append(text)
        if key == "next_actions":
            items = ([text for text in items if is_investigation_item(text)]
                     + [text for text in items
                        if not is_investigation_item(text)])
        rendered: list[str] = []
        for text in items:
            clipped = _clip_prior_item(
                text, PRIOR_ITEM_CHAR_LIMIT,
                keep_tail=is_investigation_item(text))
            rendered.append(f"- {clipped}")
        return "\n".join(rendered)
    return _feedback_value(value)
def prior_excerpt(prior: dict | None) -> tuple[list[str], dict]:
    """父记录的最小相关摘要与计量：字段优先、逐字段限长、总量封顶。

    返回的统计写入记录，使「旧判断占了多少上下文」可核对，不再只报一个
    合成后的总字符数。
    """
    stats = {
        "limit": PRIOR_EXCERPT_CHAR_LIMIT,
        "field_limit": PRIOR_FIELD_CHAR_LIMIT,
        "item_limit": PRIOR_ITEM_CHAR_LIMIT,
        "chars": 0,
        "fields_included": [],
        "fields_skipped": [],
        "fields_truncated": [],
    }
    if not prior:
        return [], stats
    lines: list[str] = []
    used = 0
    for key in PRIOR_FIELD_ORDER:
        if key not in prior:
            continue
        text = _prior_field_text(prior[key], key)
        if not text:
            continue
        if len(text) > PRIOR_FIELD_CHAR_LIMIT:
            text = text[:PRIOR_FIELD_CHAR_LIMIT] + PRIOR_TRUNCATION_MARK
            stats["fields_truncated"].append(key)
        heading = {
            "goal_context": (
                "### 上一轮原始目标/背景锚点（父记录的历史声明，不是自动"
                "有效的当前授权）"),
            "goal_increment": (
                "### 上一轮未显式替代锚点的增量（待核实：可能含撤销、限制或"
                "重定向，以最新明确决定为准）"),
            "goal_increment_history": (
                "### 更早未显式替代锚点的待核实增量（带来源）"),
        }.get(key, f"### 上一轮 {key}")
        chunk = f"{heading}\n\n{text}\n"
        if stats["fields_included"] and used + len(chunk) > PRIOR_EXCERPT_CHAR_LIMIT:
            stats["fields_skipped"].append(key)
            continue
        lines += [heading, "", text, ""]
        used += len(chunk)
        stats["fields_included"].append(key)
    stats["chars"] = used
    return lines, stats
def feedback_stats(prior: dict | None = None, feedback: str = "",
                   prior_review: dict | None = None) -> dict:
    """反馈块的组成计量：执行反馈 / 关联 REVIEW / 父摘要 / 修订要求各占多少字符。"""
    note = str(feedback or "").strip()
    _, pstats = prior_excerpt(prior)
    rendered_review = (render_consult_prior_review(prior_review)
                       if prior_review else "")
    block = feedback_block(prior, feedback, prior_review)
    instructions = 0
    if block:
        marker = "## 本轮修订要求"
        if marker in block:
            instructions = len(block.split(marker, 1)[1]) + len(marker)
    return {
        "chars": len(block),
        "execution_chars": len(note),
        "prior_review_chars": len(rendered_review),
        "prior_chars": pstats["chars"] if prior else 0,
        "instructions_chars": instructions,
        "prior_limit": pstats["limit"],
        "prior_fields_included": pstats["fields_included"],
        "prior_fields_skipped": pstats["fields_skipped"],
        "prior_fields_truncated": pstats["fields_truncated"],
    }
def feedback_block(prior: dict | None = None, feedback: str = "",
                   prior_review: dict | None = None) -> str:
    """组织执行反馈、关联 REVIEW 与父记录摘要；全空时返回空串。

    顺序刻意把**当前执行结果**与关联 REVIEW 的旧判断放在父 CONSULT 之前：
    先看新证据，再核对旧判断与旧评审，避免模型只替上一轮推荐辩护。父记录字段
    保留原值，不改写、不补全；摘要按限额，完整原文留在本地按 request_key 追溯。
    """
    note = str(feedback or "").strip()
    if len(note) > FEEDBACK_CHAR_LIMIT:
        raise CognitionUsageError(
            "cognition_feedback_too_large",
            f"执行反馈 {len(note)} 字符超过上限 {FEEDBACK_CHAR_LIMIT}；"
            "请只保留与本次判断相关的执行结果、变化点与证据。")
    rows: list[str] = []
    if note:
        rows += ["## 执行反馈（ZCode 提供的真实执行结果）", "",
                 "以下内容是 ZCode 在现场执行后提交的材料；按 EXECUTED / REPORTED /",
                 "INFERENCE / ASSUMPTION / NOT_VERIFIED 区分证据性质，不要把执行报告",
                 "当成你的独立验证。", "", note, ""]
    if prior_review:
        rendered = render_consult_prior_review(prior_review)
        if rendered:
            rows += [rendered, ""]
    if prior:
        excerpt, pstats = prior_excerpt(prior)
        rows += ["## 上一轮判断（ZCode 关联的父记录；它是判断，不是新证据）", "",
                 f"- 父记录 request_key: {prior.get('request_key', '')}",
                 f"- 父记录 reply_sha256: {prior.get('reply_sha256', '')}",
                 f"- 产出模型: {prior.get('actual_model', '')}",
                 f"- 制品版本: {prior.get('copilot_version', '')}"]
        if prior.get("question_excerpt"):
            rows.append(f"- 父记录问题摘要: {prior.get('question_excerpt')}")
        rows += ["- 适用性: 父记录版本可能早于当前候选；它只证明当时的判断，"
                 "不证明适用于当前候选，也不能直接复用其结论。"
                 "父记录里的目标/约束锚点是历史声明，不是自动有效的当前授权；"
                 "本轮 --context/问题中的最新决定、撤销、限制或重定向优先于旧锚点。"
                 "若增量与旧锚点存在或可能存在冲突，不得依据争议的历史授权继续"
                 "受影响动作，应在 assessment/evidence_gaps 说明需核实的最小事实"
                 "或请调用方显式替代锚点。", ""]
        rows += excerpt
        if pstats["fields_skipped"] or pstats["fields_truncated"]:
            rows += [f"- 摘要限额：字段 {pstats['fields_truncated']} 已截断，"
                     f"{pstats['fields_skipped']} 因总量上限未纳入；完整父记录"
                     "按 request_key 在本地追溯。", ""]
    if rows:
        # v11.11.1 性能优化：反馈轮是「核对并报告决策增量」，不是把父记录重新展开
        # 一遍。旧指令要求逐项复验后「再给修订后的判断」，模型会在 assessment /
        # challenges / root_cause / recommendation / solution / next_actions 六处
        # 重复同一方案（真实 T3 对照：next_actions +362、solution +230、challenges
        # +166 字符，占全部增量 73.4%）。字段语义与 schema 不变，只约束表达。
        rows += ["## 本轮修订要求", "",
                 "- 父记录是待核对的判断，不是待重写的正文：内部逐项核对，对外只报"
                 "**决策增量**。",
                 "- `assessment` 写当前结论与状态变化；`challenges` 只列被新证据推翻、"
                 "实质修订或置信度显著变化的判断（每条带依据），仍成立的旧判断合并成"
                 "一句，不重复论证。",
                 "- `root_cause` 只写仍开放问题的机制与决定性证据；已解决且无变化时写"
                 "一句「沿用父记录」。",
                 "- `solution` 只给现在需要执行的完整单元，已完成的不重写；"
                 "`next_actions` 只写尚未执行的动作与必要的反馈触发条件，不重复已完成"
                 "的验证；父记录中尚未执行的动作（含仍开放的验收与边界验证）仍要列入。",
                 "- `risks` / `evidence_gaps` 只保留影响当前决策或验收的不确定性；已关闭"
                 "或与父记录相同的项不再列出；`discoveries` 只写本轮真正新增的发现。",
                 "- 调查请求处置：用「父记录 request_key + 该记录内局部编号」识别调查项，"
                 "优先级不参与身份；在 `next_actions` 说明 ADOPTED / MODIFIED / REJECTED、"
                 "实际证据与是否解决（ADOPTED 不等于已解决）；未解决或部分解决的继续保留，"
                 "已解决的不再重提。",
                 "- 证据适用性：每项新证据写明对应的文件版本 / 测试环境 / 运行条件；"
                 "失效证据标注失效原因。曾经存在不等于现在仍然有效，不得默认沿用。",
                 "- 父摘要可能截断普通行动：它是有限预算下的展示，不是完整待办清单；需要时"
                 "按 request_key 读取完整父记录，不把摘要里没出现当作已完成。",
                 "- 只对仍开放、影响当前决策的判断写 falsifier；新证据与旧判断冲突时以"
                 "新证据为准并说明依据。",
                 "- 反馈不足时写进 `evidence_gaps`，不要补全故事；篇幅与增量规模匹配，"
                 "不要为「逐项确认」扩写。",
                 "- 执行反馈闭环：逐项核对 ZCode 实际执行了什么、哪些建议被调整或拒绝"
                 "及理由、实际结果、原预期是否成立、新增证据、原问题是否真正解决、"
                 "剩余验收缺口与本轮需要的新判断。明确区分 ADOPTED / MODIFIED / "
                 "REJECTED；ADOPTED 不等于已解决，命令成功不等于目标达成，测试通过"
                 "不等于产品目标达成，GPT 建议不等于现场事实。",
                 "- 目标连续性：开始判断前先以本轮材料和父记录锚点核对原始目标、强制"
                 "验收条件、最新决定与授权边界；局部问题解决后回到原始目标检查剩余"
                 "验收缺口，不把已完成项重新列为待办；原始目标/约束在材料与父记录中"
                 "都缺失时写入 evidence_gaps，不得自行假设。父记录锚点只是历史声明，"
                 "最新明确决定、撤销、限制或重定向优先；冲突无法消解时停止依赖争议"
                 "授权并写入 evidence_gaps/next_actions 要求最小核实，同时在回复中保留"
                 "仍影响当前决策的待核实增量及其来源。在回复中保留仍影响当前决策的"
                 "未完成项、已失败路线与已排除假设（可在 challenges/risks/"
                 "evidence_gaps/solution/next_actions 中简要注明来源与依据），供下一轮"
                 "继承；不要把已解决项重新列为待办。",
                 "- 无效路线识别与路线连续性：父记录中已失败或已排除的路线，没有新证据不得重复推荐；"
                 "新证据推翻旧判断或设计假设时明确标注「已推翻/需改路线」，停止沿用旧"
                 "方案。若同类表面缺陷反复出现、修复引出邻接缺陷、多轮无实质进展、"
                 "复杂度持续上升、局部验证通过但目标未达、或系统性边界缺陷暴露，"
                 "先判断共同根因并考虑改设计/换路线/收窄边界/拆分/停止，不继续无依据"
                 "的局部补丁；不以固定失败次数为门槛，也不为绕开困难降低原验收条件。",
                 "- 证据与分工：ZCode/DeepSeek 负责现场读取、执行、构建、测试、日志、"
                 "截图、反例与材料真实性；你独立判断方法覆盖、证据充分性、隐含假设、"
                 "遗漏与选择性证据、共同根因/重大风险、修复方向、工程结果与产品目标"
                 "的差距。决定性结论必须基于材料中的原始证据；需要新证据时给出最小、"
                 "可改变结论的调查请求（`调查[P0|P1|P2]｜问题｜所需证据｜会改变的"
                 "决策｜完成信号`），不要要求无关全文或重复输出。",
                 "- 用户介入门槛：仅真正需要用户新增授权、改变产品方向/业务规则、重大"
                 "取舍、仅用户可提供的资源/凭据或真人动作时写入 `user_decision`；普通"
                 "失败、缺陷、待补证据或可由 ZCode 自主决定的技术事项不要求用户介入。"
                 "当无需再咨询即可执行时，给出简洁明确的下一步与停止条件，不制造重复"
                 "咨询。", ""]
    return "\n".join(rows)
def feedback_digest(prior: dict | None = None, feedback: str = "",
                    prior_review: dict | None = None) -> str:
    """反馈材料的稳定摘要（请求身份与 journal 对账用同一口径）。"""
    block = feedback_block(prior, feedback, prior_review)
    return hashlib.sha256(block.encode("utf-8")).hexdigest() if block else ""
CONSULT_FEEDBACK_BINDING_SCHEMA = "copilot-consult-feedback-binding/v1"
GOAL_HISTORY_LIMIT = 5
GOAL_INCREMENT_HISTORY_LIMIT = 5
GOAL_CONTEXT_SOURCES = ("current_context", "inherited_from_prior",
                        "explicit_replace")
GOAL_HISTORY_SOURCES = (*GOAL_CONTEXT_SOURCES, "prior")
GOAL_SOURCE_REF_KEYS = ("prior_request_key", "prior_reply_sha256",
                        "prior_goal_context_sha256")
GOAL_INCREMENT_HISTORY_KEYS = ("text", "sha256", "source_request_key",
                               "source_reply_sha256")
def _goal_history_copy(entries: object) -> list[dict]:
    """规范化有界目标替代历史；文本与摘要必须来自同一份保留内容。"""
    rows: list[dict] = []
    for item in entries if isinstance(entries, list) else []:
        if not isinstance(item, dict):
            continue
        row: dict = {}
        for key in ("source", "superseded_by"):
            value = item.get(key)
            if value not in (None, ""):
                row[key] = str(value).strip()
        raw_text = item.get("text")
        if raw_text not in (None, ""):
            text = _context_text(raw_text, 1200)
            if text:
                row["text"] = text
                row["sha256"] = _sha256_text(text)
        if row.get("text"):
            rows.append(row)
    return rows[-GOAL_HISTORY_LIMIT:]
def _goal_source_ref_copy(value: object) -> dict:
    """规范化目标来源引用；只保留三个可追溯字段，空值表示无来源引用。"""
    if not isinstance(value, dict):
        return {}
    row: dict = {}
    for key in GOAL_SOURCE_REF_KEYS:
        text = str(value.get(key) or "").strip()
        if text:
            row[key] = text
    return row
def _goal_increment_history_copy(entries: object) -> list[dict]:
    """规范化未显式替代锚点的待核实增量历史（带每轮来源）。"""
    rows: list[dict] = []
    for item in entries if isinstance(entries, list) else []:
        if not isinstance(item, dict):
            continue
        text = _context_text(item.get("text"), 1200)
        if not text:
            continue
        source_key = str(item.get("source_request_key") or "").strip()
        source_reply = str(item.get("source_reply_sha256") or "").strip()
        row = {"text": text, "sha256": _sha256_text(text)}
        if source_key:
            row["source_request_key"] = source_key
        if source_reply:
            row["source_reply_sha256"] = source_reply
        rows.append(row)
    # 相同来源+文本只保留最近一次出现；保持时间顺序并保留最近若干轮。
    deduped: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        key = (row.get("source_request_key", ""),
               row.get("source_reply_sha256", ""), row.get("sha256", ""))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    return deduped[-GOAL_INCREMENT_HISTORY_LIMIT:]
def resolve_goal_context(context: str = "", prior_consult: dict | None = None,
                         goal_replace: str = "") -> dict:
    """分离稳定目标/约束锚点、继承来源与当前增量背景。

    首轮从有来源的 --context 建立锚点；有父记录时默认继承已核验锚点，把非空
    --context 当作本轮增量而非覆盖；只有显式 --goal-replace 才替代有效锚点，
    并把旧锚点保留为有来源的历史记录。未显式替代的非空增量持续携带到下一轮
    （带来源），提示其为待核实增量而非自动有效的新授权。无自由文本关键词
    推断，不新建任务库。
    """
    context_text = str(context or "").strip()
    replace_text = str(goal_replace or "").strip()
    prior = prior_consult if isinstance(prior_consult, dict) else None
    if replace_text:
        history: list[dict] = []
        if prior is not None:
            old_history = _goal_history_copy(prior.get("goal_context_history"))
            history.extend(old_history)
            old_anchor = str(prior.get("goal_context") or "").strip()
            if old_anchor and old_anchor != replace_text:
                history.append({
                    "source": str(prior.get("goal_context_source") or "prior"),
                    "text": old_anchor,
                    "sha256": _sha256_text(old_anchor),
                    "superseded_by": "explicit_replace",
                })
        # 保持时间顺序：最近被替代的旧锚点在最后；同一内容只保留最近一次。
        deduped_map: dict[tuple[str, str], dict] = {}
        for row in history:
            key = (str(row.get("source") or ""), str(row.get("sha256") or ""))
            deduped_map.pop(key, None)
            deduped_map[key] = row
        history = list(deduped_map.values())[-GOAL_HISTORY_LIMIT:]
        increment = (context_text
                     if context_text and context_text != replace_text else "")
        return {
            "goal_context": replace_text,
            "goal_context_source": "explicit_replace",
            "goal_replace_text": replace_text,
            "goal_increment": increment,
            "goal_increment_history": [],
            "goal_increment_pending": bool(increment),
            "goal_context_history": history,
            "goal_context_source_ref": {},
        }
    if prior is not None:
        inherited = str(prior.get("goal_context") or "").strip()
        if inherited:
            increment = (context_text
                         if context_text and context_text != inherited else "")
            increment_history = _goal_increment_history_copy(
                prior.get("goal_increment_history"))
            prior_increment = _context_text(prior.get("goal_increment"), 1200)
            if prior_increment:
                increment_history.append({
                    "text": prior_increment,
                    "sha256": _sha256_text(prior_increment),
                    "source_request_key": str(
                        prior.get("request_key") or ""),
                    "source_reply_sha256": str(
                        prior.get("reply_sha256") or ""),
                })
                increment_history = _goal_increment_history_copy(
                    increment_history)
            return {
                "goal_context": inherited,
                "goal_context_source": "inherited_from_prior",
                "goal_increment": increment,
                "goal_increment_history": increment_history,
                "goal_increment_pending": bool(
                    increment or increment_history),
                "goal_context_history": _goal_history_copy(
                    prior.get("goal_context_history")),
                "goal_context_source_ref": {
                    "prior_request_key": str(prior.get("request_key") or ""),
                    "prior_reply_sha256": str(
                        prior.get("reply_sha256") or ""),
                    "prior_goal_context_sha256": _sha256_text(inherited),
                },
            }
    if context_text:
        return {
            "goal_context": context_text,
            "goal_context_source": "current_context",
            "goal_increment": "",
            "goal_increment_history": [],
            "goal_increment_pending": False,
            "goal_context_history": [],
            "goal_context_source_ref": {},
        }
    return {}
def build_feedback_binding(prior_consult: dict | None, feedback: str,
                           prior_review: dict | None, context: str,
                           goal_context: dict) -> dict:
    """构建可重算的反馈/目标/投影组件摘要，并纳入请求指纹与记录核验。

    V12 r2：除父摘要整体哈希与投影摘要外，直接绑定本次实际使用的父 CONSULT
    request_key/reply_sha256、规范化来源引用、目标替代历史与待核实增量历史；
    生成、预登记、传输与 verify 都从同一规范表示计算，不能靠两个可变副本互证。
    """
    fb_text = str(feedback or "").strip()
    goal = goal_context if isinstance(goal_context, dict) else {}
    goal_anchor = str(goal.get("goal_context") or "").strip()
    goal_increment = str(goal.get("goal_increment") or "").strip()
    prior = prior_consult if isinstance(prior_consult, dict) else None
    ref_norm = _goal_source_ref_copy(goal.get("goal_context_source_ref"))
    history_norm = _goal_history_copy(goal.get("goal_context_history"))
    inc_history_norm = _goal_increment_history_copy(
        goal.get("goal_increment_history"))
    prior_goal_context = (_context_text(prior.get("goal_context"), 1200)
                          if prior is not None else "")
    prior_goal_increment = (_context_text(prior.get("goal_increment"), 1200)
                            if prior is not None else "")
    binding = {
        "schema": CONSULT_FEEDBACK_BINDING_SCHEMA,
        "has_execution_feedback": bool(fb_text),
        "feedback_text_sha256": _sha256_text(fb_text),
        "has_prior_consult": prior is not None,
        "prior_consult_sha256": (
            hashlib.sha256(_canonical_text(prior).encode("utf-8"))
            .hexdigest() if prior is not None else ""),
        "prior_request_key": str((prior or {}).get("request_key") or ""),
        "prior_reply_sha256": str((prior or {}).get("reply_sha256") or ""),
        "prior_goal_context_sha256": _sha256_text(prior_goal_context),
        "prior_goal_context_source": (
            str((prior or {}).get("goal_context_source") or "prior")
            if prior_goal_context else ""),
        "prior_goal_increment_sha256": _sha256_text(prior_goal_increment),
        "has_prior_review": prior_review is not None,
        "prior_review_sha256": (
            consult_prior_review_digest(prior_review)
            if prior_review is not None else ""),
        "goal_context_source": str(goal.get("goal_context_source") or ""),
        "goal_context_sha256": _sha256_text(goal_anchor),
        "goal_increment_sha256": _sha256_text(goal_increment),
        "goal_increment_pending": bool(
            goal_increment or inc_history_norm),
        "goal_context_source_ref_sha256": _sha256_json(ref_norm),
        "goal_context_history_sha256": _sha256_json(history_norm),
        "goal_increment_history_sha256": _sha256_json(inc_history_norm),
        "context_sha256": _sha256_text(context),
        "feedback_block_sha256": feedback_digest(
            prior, feedback, prior_review),
    }
    binding["sha256"] = hashlib.sha256(
        _canonical_text(binding).encode("utf-8")).hexdigest()
    return binding
def feedback_binding_digest(binding: dict) -> str:
    payload = {key: value for key, value in (binding or {}).items()
               if key != "sha256"}
    return hashlib.sha256(
        _canonical_text(payload).encode("utf-8")).hexdigest()
