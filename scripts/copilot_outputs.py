#!/usr/bin/env python3
"""Copilot copilot_outputs module (V13.0.0 refactor)."""
from __future__ import annotations

import json
import re
from copilot_common import _FENCE, _context_text, _line, _no_duplicates, _optional_string, _string_list, _text
from copilot_policy import CONSULT_SCHEMA, CONSULT_SCHEMAS, CONSULT_SCHEMA_V1, CRITERION_STATUSES, CognitionResponseError, CognitionUsageError, FINDING_KINDS, FINDING_KINDS_BLOCKING, FINDING_SCOPES, HISTORY_STATUSES, NEXT_STEP_ACTIONS, REVIEW_SCHEMA, REVIEW_SCHEMAS, REVIEW_SCHEMA_V1, SEVERITIES, SEVERITY_ALIASES, normalize_verdict

GENERAL_CONSULT_TYPE = "general"
LEGACY_CONSULT_TYPE = "legacy"
CONSULT_PROBLEM_TYPES = (GENERAL_CONSULT_TYPE, "root_cause", "option_choice",
                         "architecture", "security", "simple")
CONSULT_FLEXIBLE_SINCE = (11, 3, 1)
CONSULT_PROBLEM_LABELS = {
    GENERAL_CONSULT_TYPE: "通用咨询",
    "root_cause": "根因分析",
    "option_choice": "方案选择",
    "architecture": "架构问题",
    "security": "安全问题",
    "simple": "简单问题",
    LEGACY_CONSULT_TYPE: "通用（历史契约）",
}
CONSULT_TYPE_FIELDS = {
    GENERAL_CONSULT_TYPE: ("judgment", "next_steps"),
    "root_cause": ("judgment", "essence", "root_cause", "root_cause_evidence",
                   "next_steps"),
    "option_choice": ("judgment", "essence", "alternatives", "tradeoffs",
                      "next_steps"),
    "architecture": ("judgment", "essence", "approach_problems", "risks",
                     "next_steps"),
    "security": ("judgment", "essence", "risks", "next_steps"),
    "simple": ("judgment", "next_steps"),
    LEGACY_CONSULT_TYPE: ("judgment", "essence", "root_cause",
                          "root_cause_evidence", "approach_problems",
                          "alternatives", "tradeoffs", "risks", "next_steps"),
}
CONSULT_V113_ARCH_FIELDS = ("judgment", "essence", "approach_problems",
                            "alternatives", "tradeoffs", "risks", "next_steps")
CONSULT_LIST_MINIMUM = {"alternatives": 2, "tradeoffs": 1, "risks": 1,
                        "next_steps": 1}
CONSULT_COMPARISON_FIELDS = ("alternatives", "tradeoffs")
CONSULT_COMPARISON_MARKERS = ("选哪个", "选哪一个", "挑哪个", "哪条", "哪个方案",
                              "哪个更好", "哪种更好", "优劣", "利弊",
                              "二选一", "择一", "备选", "候选方案",
                              "方案对比", "优先级排序", "各有什么",
                              "有何不同", "有何区别", "有什么不同",
                              "有什么区别")
CONSULT_COMPARISON_PATTERNS = (
    # 单个方案标签只是“提到了某个方案”，不构成比较请求；要有两个标签且被比较
    # 结构连起来才算（“方案甲与方案乙”“方案 A/B”），避免“既定的方案 A 能否上线”
    # 被误判成要求比较。
    re.compile(r"方案\s*[aab甲乙丙丁12一二三四][^，。；！？,.;!?]{0,16}?"
               r"(?:与|和|跟|、|vs\.?|对比|比较|还是|/)\s*方案?\s*"
               r"[aab甲乙丙丁12一二三四]"),
    re.compile(r"(?:与|和|跟)\s*[^，。；！？,.;!?]{1,24}?"
               r"(?:的)?\s*(?:差异|区别|不同|优劣|利弊)"),
    re.compile(
        r"(?:比较|对比|权衡|取舍)(?:一下|下|两|这|那|几|多|二者|两者|"
        r"方案|路线|实现|设计|做法|选项|选择)"),
    re.compile(r"(?:如何|怎么|怎样)(?:选择|选|取舍)"),
    re.compile(r"(?:哪个|哪种|哪条|哪套)(?:更|最|好|稳|优|合适|值得|可行)"),
    re.compile(r"(?:二者|两者)(?:比较|对比|优劣|利弊|取舍|差异)"),
)
CONSULT_COMPARISON_REQUESTS = ("请比较", "请对比", "帮我比较", "帮我对比",
                               "需要比较", "需要对比", "要求比较", "要求对比",
                               "需比较", "需对比", "要比较", "要对比",
                               "比较一下", "对比一下")
CONSULT_COMPARISON_NEGATIONS = ("不需要比较", "无需比较", "无须比较", "不用比较",
                                "不必比较", "不做比较", "不作比较", "不搞比较",
                                "不要比较", "不要对比", "别比较", "别对比",
                                "无需对比", "无须对比", "不做对比", "不作对比",
                                "不要求比较", "不涉及比较", "不涉及方案比较",
                                "不涉及比较方案", "不做方案比较", "不作方案比较",
                                "单一路线", "只给一条", "只用一条", "不用选",
                                "不需要选", "无需选择", "不必选择", "不比较",
                                "不对比")
CONSULT_COMPARISON_REQUEST_NEGATIONS = ("不", "没", "别", "勿", "禁止", "无需",
                                        "无须", "不需要", "不用", "不必", "不要",
                                        "不再", "别再")
CONSULT_COMPARISON_VERBS = ("比较", "对比", "权衡", "取舍")
CONSULT_NEEDS_PRIORITY = ("option_choice", "architecture", LEGACY_CONSULT_TYPE)
CONSULT_INSUFFICIENT_MARKERS = ("材料不足", "不足以判断", "无法判断", "不能判断",
                                "无法确定", "不能确定", "证据不足")
CONSULT_INSUFFICIENCY_HARD = ("不足以判断", "无法判断", "不能判断", "无法确定", "不能确定")
CONSULT_INSUFFICIENCY_SOFT = ("材料不足", "证据不足")
CONSULT_INSUFFICIENCY_NEGATIONS = ("并非", "不是", "不存在", "不构成", "没有")
CONSULT_INSUFFICIENCY_CONCLUSION_HINTS = ("因此", "所以", "据此", "结论", "建议",
                                          "推荐", "可以采用", "可行", "应当", "需要")
CONSULT_SENTENCE_SPLIT = re.compile(r"[。；;！!？?\n]+")
CONSULT_CLAUSE_SPLIT = re.compile(r"[。；;，,！!？?\n]+")
CONSULT_FIELD_DOCS = {
    "judgment": "本次核心判断（一句话结论）",
    "essence": "问题本质、现状与关键矛盾",
    "root_cause": "根因判断（依据不足时写“材料不足以判断根因”）",
    "root_cause_evidence": "支持根因判断的具体事实/证据",
    "approach_problems": "当前做法/方案的具体问题（为什么不够）",
    "goal_understanding": "对目标与完成条件的理解",
    "strategy": "推荐方向与适用条件",
    "alternatives": "可选路线及其与推荐方案的差别（比较方案时才需要两项以上）",
    "tradeoffs": "关键取舍：选择什么、放弃什么、代价是什么",
    "risks": "主要风险、隐含依赖与可能遗漏",
    "priority": "优先级与下一步重点",
    "next_steps": "明确的下一步执行指令（可执行、可验证）",
    "investigation": "建议优先核实的调查方向",
    "assumptions": "结论依赖但尚未证实的假设",
    "challenges": "对当前方案/隐含前提的挑战",
    "decisions": "需要 ZCode 或用户决定的事项",
    "verify": "如何验证本轮结论",
    "reconsult": "出现哪些新事实时应重新咨询",
    "unverified": "无法从材料确认的项（含根因依据不足时缺什么）",
}
CONSULT_V5_FIELDS = ("assessment", "root_cause", "challenges", "options",
                     "recommendation", "solution", "discoveries", "risks",
                     "evidence_gaps", "next_actions", "user_decision")
CONSULT_V5_TEXT_FIELDS = ("assessment", "root_cause", "recommendation")
CONSULT_V5_LIST_FIELDS = ("challenges", "options", "solution", "discoveries",
                          "risks", "evidence_gaps", "next_actions",
                          "user_decision")
CONSULT_V5_FIELD_DOCS = {
    "assessment": "独立判断（一句话结论）",
    "root_cause": "根因、依据与置信度（依据不足时写“材料不足以判断根因”并说明缺什么）",
    "challenges": "对现有假设、方案与证据的挑战",
    "options": "可行方案及收益、代价（需要比较时至少两项）",
    "recommendation": "推荐方案及理由",
    "solution": ("推荐方案的可执行单元（P0/P1/P2｜动作｜机制或目标｜边界｜验收信号｜"
                 "失败处理）；有推荐方案时应给出"),
    "discoveries": ("材料未问但影响目标的高影响问题（问题｜依据｜影响｜建议动作）；"
                    "最多 3 条，材料没有的事实不得猜测"),
    "risks": "潜在风险、隐含依赖与可能遗漏",
    "evidence_gaps": "尚未验证的事项及缺哪份原始件（NOT_VERIFIED）",
    "next_actions": "建议 ZCode 采取的可执行、可验证的下一步",
    "user_decision": "必须由用户决定的重大事项",
}
CONSULT_V5_REQUIRED = {
    GENERAL_CONSULT_TYPE: ("assessment", "next_actions"),
    "root_cause": ("assessment", "root_cause", "next_actions"),
    "option_choice": ("assessment", "options", "recommendation", "next_actions"),
    "architecture": ("assessment", "recommendation", "risks", "next_actions"),
    "security": ("assessment", "risks", "next_actions"),
    "simple": ("assessment", "next_actions"),
}
CONSULT_V5_LIST_MINIMUM = {"options": 1, "next_actions": 1, "risks": 1}
def resolve_consult_problem_type(problem_type: str = "", question: str = "",
                                 context: str = "") -> str:
    """解析问题类型：显式值优先，未指定或 `auto` 时用通用模式，未知值发送前拒绝。

    不再按关键词猜测类型：默认 `general` 让模型按实际问题组织回答；只有调用方
    显式指定时才进入对应类型的固定字段契约。未使用的 `question`/`context` 参数
    保留以兼容既有调用点。
    """
    del question, context  # 通用模式不依据问题文本做机械分类
    value = str(problem_type or "").strip().lower()
    if not value or value == "auto":
        return GENERAL_CONSULT_TYPE
    if value not in CONSULT_PROBLEM_TYPES:
        raise CognitionUsageError(
            "cognition_problem_type_invalid",
            f"未知 CONSULT 问题类型 {problem_type!r}；只接受 auto / general 或 "
            + " / ".join(t for t in CONSULT_PROBLEM_TYPES
                         if t != GENERAL_CONSULT_TYPE) + "。未发送请求。")
    return value
def _current_needs_comparison(problem_type: str) -> bool:
    """当前契约下是否需要比较：只有显式 `option_choice` 以比较为前提。

    其余类型（含默认 general 与显式 architecture）不再由关键词推导比较意图；
    模型业务上确需比较时可以自行给出多条路线，但工具不强制、也不因“没比较”拒绝。
    """
    return problem_type == "option_choice"
def _comparison_requested_after_negation(text: str) -> bool:
    """否定片段之外是否仍留有比较动词（连续否定不叠加成请求）。

    先把每个否定片段（否定词到本句结束）抹掉，再看剩余文本里是否还有比较动词：
    “不需要比较代价，但需比较稳定性” → True；“不要比较代价，也不要比较稳定性” → False。
    """
    masked = _strip_negated_clauses(text)
    return any(verb in masked for verb in CONSULT_COMPARISON_VERBS)
def _has_unnegated_request(text: str) -> bool:
    """明确请求是否未被否定吞掉（“不要比较/不需要比较”里的“要比较”不算请求）。"""
    negated = []
    for neg in CONSULT_COMPARISON_NEGATIONS:
        start = 0
        while True:
            index = text.find(neg, start)
            if index < 0:
                break
            negated.append((index, index + len(neg)))
            start = index + 1

    def swallowed(position: int) -> bool:
        if any(start <= position < end for start, end in negated):
            return True
        prefix = text[max(0, position - 4):position]
        return any(prefix.endswith(neg)
                   for neg in CONSULT_COMPARISON_REQUEST_NEGATIONS)

    for term in CONSULT_COMPARISON_REQUESTS:
        start = 0
        while True:
            index = text.find(term, start)
            if index < 0:
                break
            if not swallowed(index):
                return True
            start = index + 1
    return False
def _strip_negated_clauses(text: str) -> str:
    """抹掉否定片段（否定词到本句结束），避免其中的裸词再触发判定。"""
    cleaned = text
    for term in CONSULT_COMPARISON_NEGATIONS:
        start = 0
        while True:
            index = cleaned.find(term, start)
            if index < 0:
                break
            stop = index + len(term)
            limit = min(len(cleaned), stop + 8)
            while stop < limit and cleaned[stop] not in "，。；！？,.;!?":
                stop += 1
            cleaned = cleaned[:index] + "\u3000" + cleaned[stop:]
            start = index + 1
    return cleaned
def consult_needs_comparison(question: str, context: str = "") -> bool:
    """问题是否要求比较多个路线（提示词与校验共用同一判定）。

    只有问题确实要求比较时才强制两个以上备选；否则架构类问题可以给出单一路线
    与理由。判定按作用域解析，避免三类误判：

    1. 当前问题里的明确请求优先（“请比较 A 和 B”），背景中的历史否定不压过它；
    2. 否定只在其所在文本内生效；若否定之后又出现比较动词（只排除一个比较维度），
       仍视为要求比较；被否定词紧邻吞掉的“要比较/需比较”不算请求（“不要比较”）；
    3. 裸词（“分别”“二者”）不单独构成要求；背景里的普通提及（“上轮比较过”）
       只有出现“请比较/需要对比”这类明确请求时才算。

    该判定只依赖问题与背景，二者都已进入请求指纹；新记录的原文摘要另行保存，
    `record_problem` 据此重算，避免只采信记录里的派生字段。
    """
    asked = re.sub(r"\s+", "", str(question or "")).casefold()
    background = re.sub(r"\s+", "", str(context or "")).casefold()
    if _has_unnegated_request(asked):
        return True
    # 否定片段内的裸词（“不要选哪个”）不构成请求；但否定之后又要求比较某个
    # 维度时仍然算（由下面的“否定后动词”判定接管）。
    masked_asked = _strip_negated_clauses(asked)
    if any(marker in masked_asked for marker in CONSULT_COMPARISON_MARKERS):
        return True
    if any(pattern.search(masked_asked) for pattern in CONSULT_COMPARISON_PATTERNS):
        return True
    if any(term in asked for term in CONSULT_COMPARISON_NEGATIONS):
        return _comparison_requested_after_negation(asked)
    # 背景只在出现明确请求时才算数；历史否定会压掉背景自己的提及，但不影响
    # 上面已经判定为“问题要求比较”的情况。
    if _has_unnegated_request(_strip_negated_clauses(background)):
        return True
    if any(term in background for term in CONSULT_COMPARISON_NEGATIONS):
        return False
    return False
def consult_required_fields(problem_type: str,
                            needs_comparison: bool = True, *,
                            legacy_style: bool = False) -> tuple[str, ...]:
    """按类型取必填字段；`legacy_style` 仅用于 v11.3.0 记录重放。

    当前契约里架构问题不再强制备选/取舍——需要比较时模型可自行给多条路线，工具
    只在给了备选时要求至少两项。历史重放按 v11.3.0 的架构字段表（要求比较时含
    备选与取舍）逐字还原。
    """
    resolved = (problem_type if problem_type in CONSULT_TYPE_FIELDS
                else LEGACY_CONSULT_TYPE)
    if legacy_style and resolved == "architecture":
        fields = CONSULT_V113_ARCH_FIELDS
        if not needs_comparison:
            return tuple(key for key in fields
                         if key not in CONSULT_COMPARISON_FIELDS)
        return fields
    return CONSULT_TYPE_FIELDS[resolved]
def _needs_comparison_for(problem_type: str, question: str = "",
                          context: str = "", needs_comparison=None) -> bool:
    """**仅用于 v11.3.0 历史重放**：显式值优先；未指定时按问题文本判定。

    当前契约改用 `_current_needs_comparison`，不要再把它用于新调用。
    """
    if needs_comparison is not None:
        return bool(needs_comparison)
    if problem_type in ("option_choice", LEGACY_CONSULT_TYPE):
        # 方案选择与历史契约本身就以比较为前提，不能靠问题措辞放宽。
        return True
    return consult_needs_comparison(question, context)
def consult_output_contract(problem_type: str = "", needs_comparison=None,
                            question: str = "", context: str = "") -> str:
    """按问题类型生成 V5.4 输出契约：列出本类型必填项，其余字段可留空。"""
    resolved = (problem_type if problem_type in CONSULT_V5_REQUIRED
                else GENERAL_CONSULT_TYPE)
    if needs_comparison is None:
        compare = resolved == "option_choice"
    else:
        compare = bool(needs_comparison)
    required = CONSULT_V5_REQUIRED[resolved]
    optional = [key for key in CONSULT_V5_FIELDS if key not in required]
    label = CONSULT_PROBLEM_LABELS[resolved]
    lines = [
        f"## 输出契约（CONSULT_RESPONSE / {label}）",
        "",
        "只输出**单个 JSON 对象**（可放在一个 ```json 围栏内），不要附加任何叙述；"
        "字段名与 CONSULT_RESPONSE 核心九项一致（`solution` / `discoveries` 是本次"
        "扩展的可选字段：有推荐方案或主动发现时必须使用，没有则省略或给空数组）。",
        "",
        "- `schema`: 固定为 `copilot-sol-consult/v2`",
        "",
        "**本类型必填字段**：",
        "",
    ]
    lines += [f"- `{key}`：{CONSULT_V5_FIELD_DOCS[key]}" for key in required]
    lines += ["", "**可选字段（无内容时可省略；仅字符串数组字段可给空数组，"
                  "标量字段提供时必须是单个字符串；不要为凑格式编造内容）**：", ""]
    lines += [f"- `{key}`：{CONSULT_V5_FIELD_DOCS[key]}" for key in optional]
    if resolved == "option_choice" or compare:
        lines += ["", "**本类型以比较为前提**：`options` 至少两项，并给出推荐方案与理由。"]
    else:
        lines += ["", "**只有确实需要比较时才给多条路线**：单一路线可行时直接给"
                      "推荐方案，`options` 可省略；若给出备选，必须至少两项，"
                      "不要为满足格式虚构备选。"]
    lines += [
        "",
        "硬性要求：",
        "- **字段类型**：`assessment`、`root_cause`、`recommendation` 必须是单个字符串"
        "（`root_cause` 有多个原因时写入同一字符串，按优先级编号或分号表达，不得返回"
        "数组）；`challenges`、`options`、`solution`、`discoveries`、`risks`、"
        "`evidence_gaps`、`next_actions`、`user_decision` 必须是字符串数组。",
        "- 判断要区分事实（材料中已采集/已核对）、执行报告（REPORTED）、推断（INFERENCE）"
        "与未知（NOT_VERIFIED）；未知项写进 `evidence_gaps`。",
        "- 简单问题直接给 `assessment` 与 `next_actions` 即可；复杂问题按需补充根因、"
        "方案、风险与证据缺口，不为满足格式编造内容。有推荐方案时，用 `solution` 给出"
        "按优先级排序的可执行单元（动作/机制/边界/验收信号/失败处理）。",
        "- 材料没有问、但会影响目标或验收的高影响问题写进 `discoveries`（最多 3 条，"
        "每条带材料依据）；没有就省略，不要为显示主动性编造问题。",
        "- 回答篇幅与问题规模匹配：不要为填满九项扩写，也不要复述材料原文；"
        "结论先行，依据只写支撑判断所必需的部分。",
        "- 根因无法判断时写“材料不足以判断根因”，并在 `evidence_gaps` 说明缺什么证据；"
        "不要编造根因，也不要留空。",
        "- `next_actions` 必须可执行、可验证；需要用户授权或决策的事项写进 `user_decision`。",
        "",
        "缺少本类型必填字段的回复会被拒绝消费（原文仍会进失败记录）。",
    ]
    return "\n".join(lines)
REVIEW_OUTPUT_CONTRACT = """## 输出契约（REVIEW_RESPONSE）

只输出**单个 JSON 对象**（可放在一个 ```json 围栏内），不要附加任何叙述。字段名与
REVIEW_RESPONSE 九项一致：

- `schema`: 固定为 `copilot-sol-final-review/v2`
- `candidate_sha256`（必填）：**逐字复制**上方候选身份中的 `candidate_sha256`（即 CANDIDATE）
- `status`（必填）：`pass` / `partial` / `blocked` 之一
- `summary`：裁定理由摘要
- `review_scope`（字符串数组）：实际审查的范围（REVIEW_SCOPE）
- `history`（对象数组，可选）：上一轮 finding 的核销结果
  `{"id": "F1", "status": "resolved|open|unverifiable|reopened", "basis": "本轮依据"}`；
  `reopened` 必须在 `basis` 写明本轮新证据，没有新证据不得重开
- `criteria`（对象数组，必填）：**与上方条件清单逐项对应**，
  `{"id": "C1", "status": "met|not_met|unverified", "evidence": "依据"}`
- `findings`（对象数组）：`{"id": "F1", "kind": "defect|evidence_gap|process|improvement|limitation", "severity": "blocking|major|minor|info", "scope": "in_scope|adjacent_risk|out_of_scope", "file": "...", "line": 0, "summary": "...", "evidence": "...", "suggestion": "...", "impact": "blocking 时的影响", "release_conditions": ["解除条件"]}`；
  只有 `defect` / `evidence_gap` 的 blocking/major 会影响裁定，`process` /
  `improvement` / `limitation` 不阻止 pass；`scope` 只是归类，不降低 blocking/major
  缺陷或证据缺口的阻断效力
- `root_cause_analysis`（对象数组，可选）：同机制重复/系统性问题的共同根因聚合，
  `{"cause": "...", "related_findings": ["F1"], "evidence": "...", "applicability_limits": "...", "local_fix_tradeoff": "...", "recommended_action": "local_fix|change_design|narrow_scope|define_boundary|split_followup", "rationale": "...", "verification": "..."}`；
  引用 finding 必须存在
- `next_step`（对象，可选）：下一步建议 `{"action": "stop|self_verify|targeted_rereview|rethink_approach|split_followup|user_decision", "reason": "..."}`；
  `targeted_rereview` 时还须给 `why_self_verify_insufficient`、`rereview_focus`、
  `minimal_evidence`、`stop_condition`；PARTIAL 不自动意味着继续 REVIEW
- `must_fix`（字符串数组，MUST_FIX）：`partial` 时**必须**给出可执行修复方向；`blocked` 时必须列出需要用户决定或提供的事项
- `recommendations`（字符串数组）：不阻塞的建议（minor/info 级优化）
- `not_verified`（字符串数组，NOT_VERIFIED）：无法验证的事项
- `residual_risks`（字符串数组，RESIDUAL_RISKS）：剩余风险
- `materials_reviewed`（字符串数组）：实际阅读的材料项

硬性要求：`criteria` 不得漏项、重复或出现清单外的 id，**每项都要写依据**；
`summary` 与 `review_scope` 必须非空；`partial` 必须有 `must_fix`（包括由 pass 降级而来的
partial）；`blocked` 必须有 `kind` 为 defect/evidence_gap 的 blocking 发现，且同时写明
摘要、材料依据、`impact`（影响）与 `release_conditions`（缺任一项即拒绝消费）。
`MODEL_IDENTITY` 由调用工具按上游回显记录（requested_model / actual_model / fallback /
reply_sha256），不要自己声称模型身份；也不要要求下一轮“核销本轮评审身份”。
不把评审范围外的建议升级为 MUST_FIX；非阻塞建议写进 `recommendations`。
判定口径：所有强制完成条件 met、证据适用于该候选、无 blocking/major 的 defect 或
evidence_gap 才可 `pass`；`minor`/`info`、`process`/`improvement`/`limitation` 与
`recommendations` 不阻止 pass；存在可行修复路径时用 `partial`；只有缺少授权/决策、
必要资源不可得或真实外部限制且无安全替代时才 `blocked`。
**状态词只用 PASS / PARTIAL / BLOCKED**，`continue`、`accept` 等旧词不再被接受为独立状态。

能力边界（先说明再裁定）：你是零工具、单轮评审者，不能执行命令、读取仓库、重算
哈希或复算 HTTP 信封。材料给出的候选身份、逐文件 SHA-256、测试输出与调用记录是
你的全部依据。凡是必须由执行者现场复算才能确认的结论，写进 `not_verified` 并说明需要
哪一份原始件；不得把“材料声称”（REPORTED）写成“已独立验证”。`severity` 只接受
`blocking|major|minor|info`（`critical` 按 blocking 处理）。

一次给全：同一份材料的全部发现、全部 `must_fix` 与全部 `not_verified` 必须在
本次回复内一次性给出，不得分批保留；覆盖关键不变量、代表性失败路径与必要验证，
但不要求无界追边界。工具提供的上一轮上下文只用于核销与识别重复根因，旧判断不是
本轮新证据；已 resolved 项无本轮新证据不得重开。"""
def _agenda_normalize_placeholder() -> None:  # pragma: no cover - 占位
    pass
CONSULT_TEXT_FIELDS = ("judgment", "essence", "root_cause", "root_cause_evidence",
                       "approach_problems", "strategy", "goal_understanding")
CONSULT_LIST_FIELDS = ("alternatives", "tradeoffs", "risks", "priority",
                       "next_steps", "investigation", "assumptions",
                       "challenges", "decisions", "verify", "reconsult",
                       "unverified")
def normalize_consult(data: dict, problem_type: str = LEGACY_CONSULT_TYPE,
                      needs_comparison: bool = True, *,
                      legacy_style: bool = False) -> dict:
    """校验并归一化 CONSULT 输出（v2 为主，v1 仅用于历史记录重放）。

    新调用（`copilot-sol-consult/v2`）按 V5.4 的 CONSULT_RESPONSE 九项校验：
    `assessment` 与 `next_actions` 必填，其余按问题类型追加必要字段，不适用的字段
    可以为空，但不得为凑格式编造内容。

    `copilot-sol-consult/v1` 是 11.5.0 之前的契约，逐字保留用于重放旧记录：
    通用咨询只要结论与下一步，根因分析要根因与依据，方案选择才要求多个备选与取舍；
    `legacy_style=True` 对应 v11.3.0 记录，按当时的字段表还原。
    """
    schema = data.get("schema")
    if schema == CONSULT_SCHEMA:
        return _normalize_consult_v2(data, problem_type)
    if schema == CONSULT_SCHEMA_V1:
        return _normalize_consult_v1(data, problem_type, needs_comparison,
                                     legacy_style=legacy_style)
    raise CognitionResponseError("cognition_schema_mismatch",
                                 f"schema={schema!r}")
def _normalize_consult_v2(data: dict, problem_type: str = "") -> dict:
    """V5.4 CONSULT_RESPONSE 九项：只强制本类型必要字段，其余可空。"""
    resolved = (problem_type if problem_type in CONSULT_V5_REQUIRED
                else GENERAL_CONSULT_TYPE)
    result: dict = {}
    for key in CONSULT_V5_TEXT_FIELDS:
        value = data.get(key)
        if value is None:
            result[key] = ""
        elif isinstance(value, str):
            result[key] = value.strip()
        else:
            hint = ("；多个原因请合并到同一字符串，不要返回数组"
                    if key == "root_cause" else "")
            raise CognitionResponseError(
                "cognition_consult_field_invalid",
                f"{key} 必须是字符串（收到 {type(value).__name__}{hint}）")
    for key in CONSULT_V5_LIST_FIELDS:
        result[key] = _string_list(data.get(key), key)
    required = CONSULT_V5_REQUIRED[resolved]
    missing: list[str] = []
    for key in required:
        if key in CONSULT_V5_LIST_FIELDS:
            minimum = 2 if key == "options" else 1
            if len(result[key]) < minimum:
                suffix = f"（至少 {minimum} 项）" if minimum > 1 else ""
                missing.append(f"{key}{suffix}")
        elif not result[key]:
            missing.append(key)
    if missing:
        raise CognitionResponseError(
            "cognition_consult_incomplete",
            f"CONSULT（{CONSULT_PROBLEM_LABELS[resolved]}）缺少必填项："
            + "、".join(missing)
            + "。只要求本类型必要字段；其余字段可留空，但不得为凑格式编造内容。")
    # 一旦给出备选就必须是真正的比较：单项备选既不是比较，也无法核对取舍。
    if result["options"] and len(result["options"]) < 2:
        raise CognitionResponseError(
            "cognition_consult_incomplete",
            "options 只有一项：要么给出至少两项可比较的路线，要么省略备选"
            "直接给单项推荐。")
    # “判断不了”应当说明缺什么，但自由文本关键词不足以可靠判定“是否已经回答主问题”：
    # 否定、引用与局部保留的作用域都不等于句界（两次真实 CONSULT 都指出硬拒会误杀）。
    # 因此这里只做**诊断提示**，不拒收；C5 的落实靠契约文本与 ZCode 消费时核对。
    insufficient = [key for key in ("assessment", "root_cause")
                    if _claims_insufficiency(result[key])]
    result["quality_hints"] = (["evidence-gaps-absent"] if insufficient
                               and not result["evidence_gaps"] else [])
    return result
def _claims_insufficiency(text: str) -> bool:
    """诊断：一段回答是否在说“我判断不了”。

    只用于 `quality_hints`，**不触发拒收**——自由文本关键词无法可靠区分“已回答主问题的
    局部保留”与“未回答”，硬拒会误杀（真实 CONSULT 已复现）。硬声明（无法判断 / 不能
    确定…）直接成立，但排除否定用法；软说法（材料不足 / 证据不足）只在所在整句没有任何
    结论指示时成立。
    """
    body = str(text or "")
    if not body.strip():
        return False
    for sentence in CONSULT_SENTENCE_SPLIT.split(body):
        for marker in CONSULT_INSUFFICIENT_MARKERS:
            if marker not in sentence:
                continue
            for clause in CONSULT_CLAUSE_SPLIT.split(sentence):
                if marker not in clause:
                    continue
                head = clause.split(marker, 1)[0]
                if any(neg in head for neg in CONSULT_INSUFFICIENCY_NEGATIONS):
                    continue
                if marker in CONSULT_INSUFFICIENCY_HARD:
                    return True
                if any(hint in sentence
                       for hint in CONSULT_INSUFFICIENCY_CONCLUSION_HINTS):
                    continue
                return True
    return False
def _normalize_consult_v1(data: dict, problem_type: str = LEGACY_CONSULT_TYPE,
                          needs_comparison: bool = True, *,
                          legacy_style: bool = False) -> dict:
    """11.5.0 之前的 CONSULT 契约：仅用于重放历史记录，规则逐字保留。"""
    resolved = str(problem_type or LEGACY_CONSULT_TYPE).strip().lower()
    if resolved not in CONSULT_TYPE_FIELDS:
        raise CognitionUsageError(
            "cognition_problem_type_invalid",
            f"未知 CONSULT 问题类型 {problem_type!r}；只接受 "
            + " / ".join(CONSULT_PROBLEM_TYPES) + f"（或 {LEGACY_CONSULT_TYPE} 重放"
            "历史记录）。")
    result: dict = {}
    for key in CONSULT_TEXT_FIELDS:
        value = data.get(key)
        if value is None:
            result[key] = ""
        elif isinstance(value, str):
            result[key] = value.strip()
        else:
            raise CognitionResponseError(
                "cognition_consult_field_invalid", f"{key} 必须是字符串")
    for key in CONSULT_LIST_FIELDS:
        result[key] = _string_list(data.get(key), key)
    required = consult_required_fields(resolved, needs_comparison,
                                       legacy_style=legacy_style)
    missing: list[str] = []
    for key in required:
        minimum = CONSULT_LIST_MINIMUM.get(key, 1)
        if key in CONSULT_LIST_FIELDS:
            if len(result[key]) < minimum:
                suffix = f"（至少 {minimum} 项）" if minimum > 1 else ""
                missing.append(f"{key}{suffix}")
        elif not result[key]:
            missing.append(key)
    if missing:
        raise CognitionResponseError(
            "cognition_consult_incomplete",
            f"CONSULT（{CONSULT_PROBLEM_LABELS[resolved]}）缺少必填项："
            + "、".join(missing)
            + "。只要求本类型必要字段；其余字段可留空，但不得为凑格式编造内容。")
    # 一旦给出备选就必须是真正的比较：单项备选既不是比较，也无法核对取舍。
    # 历史重放保持当时口径：仅有要求比较的架构分支才强制两项。
    enforce_two = not (legacy_style and not needs_comparison)
    if result["alternatives"] and len(result["alternatives"]) < 2 and enforce_two:
        raise CognitionResponseError(
            "cognition_consult_incomplete",
            "alternatives 只有一项：要么给出至少两项可比较的路线，要么省略备选"
            "直接给单项推荐。")
    if resolved in CONSULT_NEEDS_PRIORITY and not (result["strategy"]
                                                   or result["priority"]):
        raise CognitionResponseError(
            "cognition_consult_incomplete",
            "strategy 与 priority 都为空：方案选择/架构问题必须指出推荐路线，"
            "或给出可选路线的优先级排序依据。")
    if resolved == "root_cause" and any(
            marker in result["root_cause"]
            for marker in CONSULT_INSUFFICIENT_MARKERS) and not result["unverified"]:
        raise CognitionResponseError(
            "cognition_consult_incomplete",
            "root_cause 声明无法判断，但 unverified 为空：必须写明缺什么证据或"
            "材料，否则无法判断本身没有依据。")
    return result
def parse_consult_output(text: str, problem_type: str = LEGACY_CONSULT_TYPE,
                         needs_comparison: bool = True, *,
                         legacy_style: bool = False) -> dict:
    cleaned = str(text or "").lstrip("\ufeff").strip()
    if not cleaned:
        raise CognitionResponseError("cognition_output_empty", "输出为空")
    return normalize_consult(_parse_json_text(cleaned, CONSULT_SCHEMAS),
                             problem_type=problem_type,
                             needs_comparison=needs_comparison,
                             legacy_style=legacy_style)
def _criteria_normalize(value: object) -> list[dict]:
    """完成条件逐项结果：严格结构，未知状态拒绝消费。"""
    if value is None:
        return []
    if not isinstance(value, list):
        raise CognitionResponseError("cognition_criteria_invalid",
                                     "criteria 必须是对象数组")
    rows: list[dict] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise CognitionResponseError("cognition_criteria_invalid",
                                         f"第 {index} 项不是对象")
        cid = _text(item.get("id"))
        if not cid:
            raise CognitionResponseError("cognition_criteria_invalid",
                                         f"第 {index} 项缺少 id")
        status = _text(item.get("status")).lower()
        if status not in CRITERION_STATUSES:
            raise CognitionResponseError(
                "cognition_criteria_invalid",
                f"{cid}: status={status!r} 不在 {CRITERION_STATUSES}")
        rows.append({"id": cid, "status": status,
                     "evidence": _text(item.get("evidence"))})
    return rows
def _history_normalize(value: object) -> list[dict]:
    """历史问题核销：resolved / open / unverifiable / reopened。

    `reopened` 必须给出本轮新证据（basis）；没有依据的重开会在下一轮把已修复问题
    再次变成 MUST_FIX，正是评审循环的直接来源。
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise CognitionResponseError("cognition_history_invalid",
                                     "history 必须是对象数组")
    rows: list[dict] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise CognitionResponseError("cognition_history_invalid",
                                         f"history 第 {index} 项不是对象")
        hid = _text(item.get("id"))
        if not hid:
            raise CognitionResponseError("cognition_history_invalid",
                                         f"history 第 {index} 项缺少 id")
        status = _text(item.get("status")).lower()
        if status not in HISTORY_STATUSES:
            raise CognitionResponseError(
                "cognition_history_invalid",
                f"{hid}: status={status!r} 不在 {HISTORY_STATUSES}")
        basis = _text(item.get("basis"))
        if status == "reopened" and not basis:
            raise CognitionResponseError(
                "cognition_history_invalid",
                f"{hid}: reopened 必须在 basis 写明本轮新证据；没有新证据不得重开。")
        rows.append({"id": hid, "status": status, "basis": basis})
    return rows
def _criteria_problems(rows: list[dict], expected_ids: list[str] | None,
                       *, evidence_exempt_ids: set[str] | None = None) -> list[str]:
    """条件对账：漏项/重复/未知 id/空依据都会让“全部 met”变得不可信。

    工具核销与调用方状态类条件的依据来自工具/调用方，不由模型提供，因此对它们
    豁免“无依据”检查；漏项、重复与清单外 id 仍然照常拒绝。
    """
    problems: list[str] = []
    exempt = {str(item).casefold() for item in evidence_exempt_ids or ()}
    seen: set[str] = set()
    for row in rows:
        key = str(row.get("id") or "").casefold()
        if key in seen:
            problems.append(f"criterion-duplicated:{row.get('id')}")
        seen.add(key)
        if key not in exempt and not _text(row.get("evidence")):
            problems.append(f"criterion-without-evidence:{row.get('id')}")
    expected = [str(item).strip() for item in expected_ids or [] if str(item).strip()]
    if expected:
        expected_keys = {item.casefold(): item for item in expected}
        for row in rows:
            if str(row.get("id") or "").casefold() not in expected_keys:
                problems.append(f"criterion-unknown:{row.get('id')}")
        for want in expected:
            if want.casefold() not in seen:
                problems.append(f"criterion-missing:{want}")
    if not rows:
        problems.append("criteria-empty")
    return problems
def normalize_review(data: dict, *, expected_ids: list[str] | None = None,
                     expected_criteria: list[dict] | None = None) -> dict:
    """校验并归一化 FINAL REVIEW 输出，并对 pass 做确定性 fail-closed 收窄。

    - 状态只能是 partial / pass / blocked（旧 CONTINUE 读取时归一为 partial）；
    - `criteria` 必须与请求条件逐项对应：不得漏项、重复或出现未知 id，每项要有依据；
    - pass 额外要求：全部 met、没有 blocking/major；
    - PARTIAL 必须给出 MUST_FIX；BLOCKED 必须有 blocking 发现（缺说明即拒绝消费）；
    - 不满足时把 pass 降级为 partial（`verdict_adjusted` 留痕），绝不反过来升格；
    - minor/info 建议与 recommendations 不阻止 pass（非阻塞建议不是缺陷）。

    v2（`copilot-sol-final-review/v2`）按 V5.4 的 REVIEW_RESPONSE 九项读取：
    `status` / `review_scope` / `candidate_sha256` / `findings` / `must_fix` /
    `recommendations` / `not_verified` / `residual_risks`；`sol_identity` 由调用工具
    按上游回显记录，不在模型回复里。v1 字段名（verdict / scope / next_actions /
    unverified）逐字保留，只用于重放 11.5.0 之前的记录。
    """
    schema = data.get("schema")
    if schema == REVIEW_SCHEMA:
        contract = "v2"
    elif schema == REVIEW_SCHEMA_V1:
        contract = "v1"
    else:
        raise CognitionResponseError("cognition_schema_mismatch",
                                     f"schema={schema!r}")
    raw_verdict = _text(data.get("status") if contract == "v2"
                        else data.get("verdict")).lower()
    if contract == "v2" and not raw_verdict:
        # 容忍模型沿用旧字段名：内容仍是同一个裁定，不因键名差异丢弃原文。
        raw_verdict = _text(data.get("verdict")).lower()
    verdict = normalize_verdict(raw_verdict)
    if not verdict:
        raise CognitionResponseError(
            "cognition_verdict_invalid",
            repr(data.get("status") if contract == "v2" else data.get("verdict")))
    # 原始裁词单独留痕：降级后 verdict 变成 partial，报告仍需如实展示“模型原本
    # 说了什么”和“为什么无效”，否则人读报告可能把降级结果误当模型结论。
    verdict_original = raw_verdict
    findings_raw = data.get("findings")
    if findings_raw is None:
        findings_raw = []
    if not isinstance(findings_raw, list) or any(
            not isinstance(item, dict) for item in findings_raw):
        raise CognitionResponseError("cognition_findings_invalid",
                                     "findings 必须是对象数组")
    findings: list[dict] = []
    used_ids: set[str] = set()
    for index, item in enumerate(findings_raw, start=1):
        raw_id = item.get("id")
        if raw_id is not None and not isinstance(raw_id, str):
            raise CognitionResponseError("cognition_finding_field_invalid",
                                         f"第 {index} 项 id 必须是字符串")
        severity = _text(item.get("severity")).lower()
        severity = SEVERITY_ALIASES.get(severity, severity)
        if severity not in SEVERITIES:
            raise CognitionResponseError("cognition_severity_invalid",
                                         f"{item.get('id') or index}: {severity!r}")
        # 历史回复没有 kind：按 defect 读取，保持当时的判定口径（major 一律阻止 pass）。
        # 新回复可用 kind 区分候选缺陷、证据缺口与流程要求。
        kind = _text(item.get("kind")).lower() or "defect"
        if kind not in FINDING_KINDS:
            raise CognitionResponseError(
                "cognition_finding_kind_invalid",
                f"{item.get('id') or index}: kind={kind!r} 不在 {FINDING_KINDS}")
        scope_value = item.get("scope")
        scope_label = ""
        if scope_value not in (None, ""):
            scope_label = _text(scope_value).lower()
            if scope_label not in FINDING_SCOPES:
                raise CognitionResponseError(
                    "cognition_finding_scope_invalid",
                    f"{item.get('id') or index}: scope={scope_label!r} "
                    f"不在 {FINDING_SCOPES}")
        finding_id = _text(raw_id).upper() or f"F{index}"
        if finding_id in used_ids:
            suffix = 1
            candidate = f"F{index}"
            while candidate in used_ids:
                suffix += 1
                candidate = f"F{index}-{suffix}"
            finding_id = candidate
        used_ids.add(finding_id)
        finding_row = {
            "id": finding_id,
            "kind": kind,
            "severity": severity,
            "file": _optional_string(item, "file", finding_id),
            "line": _line(item.get("line")),
            "summary": _optional_string(item, "summary", finding_id),
            "evidence": _optional_string(item, "evidence", finding_id),
            "impact": _optional_string(item, "impact", finding_id),
            "suggestion": _optional_string(item, "suggestion", finding_id),
            "release_conditions": _string_list(
                item.get("release_conditions"), "release_conditions"),
        }
        if scope_label:
            finding_row["scope"] = scope_label
        findings.append(finding_row)
    findings.sort(key=lambda item: SEVERITIES.index(item["severity"]))
    criteria = _criteria_normalize(data.get("criteria"))
    history = _history_normalize(data.get("history"))
    # MUST_FIX 与 next_actions 是同一件事：v2 用 V5.4 名字，v1 用旧名字；
    # 记录里两个键都保留，报告与下游都读得到。
    if contract == "v2":
        def _alias_list(primary: str, alias: str, name: str) -> list[str]:
            has_primary = data.get(primary) is not None
            has_alias = data.get(alias) is not None
            primary_rows = (_string_list(data.get(primary), name)
                            if has_primary else [])
            alias_rows = (_string_list(data.get(alias), name)
                          if has_alias else [])
            if has_primary and has_alias and primary_rows != alias_rows:
                raise CognitionResponseError(
                    "cognition_review_alias_conflict",
                    f"{primary} 与别名 {alias} 同时存在且内容不一致")
            return primary_rows if has_primary else alias_rows

        scope = _alias_list("review_scope", "scope", "review_scope")
        next_actions = _alias_list("must_fix", "next_actions", "must_fix")
        not_verified = _alias_list("not_verified", "unverified", "not_verified")
        recommendations = _string_list(data.get("recommendations"),
                                       "recommendations")
    else:
        scope = data.get("scope")
        next_actions = _string_list(data.get("next_actions"), "next_actions")
        not_verified = data.get("unverified")
        recommendations = None

    # 条件对账：漏项/重复/未知 id/空依据都会让“全部 met”变得不可信。
    expected_rows = [item for item in expected_criteria or []
                     if isinstance(item, dict)]
    if expected_rows:
        expected_ids = [str(item.get("id") or "") for item in expected_rows
                        if item.get("id")] or expected_ids
    non_model = {str(item.get("id") or "").casefold(): item
                 for item in expected_rows
                 if str(item.get("owner") or "").lower() in ("tool", "executor")}
    criteria_problems = _criteria_problems(
        criteria, expected_ids, evidence_exempt_ids=set(non_model))

    if verdict == "blocked":
        blocking = [item for item in findings
                    if item["severity"] == "blocking"
                    and item["kind"] in FINDING_KINDS_BLOCKING
                    and item["summary"] and item["evidence"] and item["impact"]
                    and item["release_conditions"]]
        if not blocking:
            raise CognitionResponseError(
                "cognition_review_incomplete",
                "BLOCKED 必须给出 kind=defect/evidence_gap 的 blocking 发现，并同时写明"
                "问题摘要、材料依据、影响与解除条件（release_conditions）；"
                "process 类要求不能用来判 blocked，缺任一项即拒绝消费。")
        if not next_actions:
            raise CognitionResponseError(
                "cognition_review_incomplete",
                "BLOCKED 没有列出需要用户决定或提供的事项（must_fix 为空）。")
    if not _text(data.get("summary")):
        raise CognitionResponseError(
            "cognition_review_incomplete",
            "summary 为空：裁定必须给出一句话结论。")
    if not _string_list(scope, "review_scope"):
        raise CognitionResponseError(
            "cognition_review_incomplete",
            "review_scope 为空：终审必须写明实际审查的范围（改了哪些文件/路径）。")

    adjusted: list[str] = []
    # 只有候选缺陷与证据缺口能阻止 pass；process（评审流程/后续动作要求）、
    # improvement、limitation 不参与硬化，从机制上消除“评审自身身份未核销”
    # 这类自指条件造成的永久 partial。
    hardened = [item["id"] for item in findings
                if item["severity"] in ("blocking", "major")
                and item["kind"] in FINDING_KINDS_BLOCKING]

    def _verdict_status(row: dict) -> str:
        """裁定用的条件状态：工具/调用方拥有的条件不采信模型自报。"""
        source = non_model.get(str(row.get("id") or "").casefold())
        if source is None:
            return str(row.get("status") or "")
        if str(source.get("owner") or "").lower() == "tool":
            # 工具核销：身份或候选绑定失败会使 ruling_valid=false，不靠 verdict 表达。
            return "met"
        declared = str(source.get("status") or "").strip().lower()
        return declared if declared in CRITERION_STATUSES else "unverified"

    if verdict == "pass":
        if criteria_problems:
            verdict = "partial"
            adjusted.append("pass_with_criteria_problems")
        elif any(_verdict_status(item) != "met" for item in criteria):
            verdict = "partial"
            adjusted.append("pass_with_unmet_or_unverified_criteria")
        if hardened:
            verdict = "partial"
            adjusted.append("pass_with_blocking_or_major")
    # 降级发生在上面，因此“partial 必须给下一步”要在降级之后判：被降级的 pass
    # 同样是 partial，不能借原有条件状态绕过 MUST_FIX 要求。
    if verdict == "partial" and not next_actions:
        raise CognitionResponseError(
            "cognition_review_incomplete",
            "PARTIAL 没有给出可执行下一步（must_fix 为空）。")
    result = {
        "verdict": verdict,
        "verdict_original": verdict_original,
        "summary": _text(data.get("summary")),
        "scope": _string_list(scope, "review_scope"),
        "criteria": criteria,
        "criteria_problems": criteria_problems,
        "history": history,
        "findings": findings,
        "unverified": _string_list(not_verified, "not_verified"),
        "residual_risks": _string_list(data.get("residual_risks"),
                                       "residual_risks"),
        "next_actions": next_actions,
        "materials_reviewed": _string_list(data.get("materials_reviewed"),
                                           "materials_reviewed"),
        "candidate_sha256_echo": _text(data.get("candidate_sha256")),
        "verdict_adjusted": adjusted,
    }
    if contract == "v2":
        # V5.4 字段名同时保留，报告与产品验收可直接读取；语义与旧键相同。
        result["must_fix"] = list(next_actions)
        result["not_verified"] = list(result["unverified"])
        result["recommendations"] = list(recommendations or [])
    # 可选扩展字段：仅当回复提供时才输出，旧记录与旧回复的字面结构不变。
    if data.get("root_cause_analysis") is not None:
        result["root_cause_analysis"] = _normalize_root_causes(
            data.get("root_cause_analysis"), used_ids)
    if data.get("next_step") is not None:
        result["next_step"] = _normalize_next_step(data.get("next_step"))
    return result
def _normalize_root_causes(value: object,
                           finding_ids: set[str]) -> list[dict]:
    if not isinstance(value, list):
        raise CognitionResponseError(
            "cognition_root_cause_invalid",
            "root_cause_analysis 必须是对象数组")
    rows: list[dict] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise CognitionResponseError(
                "cognition_root_cause_invalid",
                f"root_cause_analysis 第 {index} 项不是对象")
        cause = _context_text(item.get("cause"), 1200)
        if not cause:
            raise CognitionResponseError(
                "cognition_root_cause_invalid",
                f"root_cause_analysis 第 {index} 项缺少 cause")
        raw_related = item.get("related_findings")
        if isinstance(raw_related, str):
            raw_related = [raw_related]
        if not isinstance(raw_related, list):
            raise CognitionResponseError(
                "cognition_root_cause_invalid",
                f"root_cause_analysis 第 {index} 项 related_findings 必须是数组")
        related = []
        for ref in raw_related:
            fid = _text(ref).upper()
            if not fid or fid not in finding_ids:
                raise CognitionResponseError(
                    "cognition_root_cause_invalid",
                    f"root_cause_analysis 引用了不存在的 finding：{ref!r}")
            if fid not in related:
                related.append(fid)
        if not related:
            raise CognitionResponseError(
                "cognition_root_cause_invalid",
                f"root_cause_analysis 第 {index} 项 related_findings 不能为空")
        evidence = _context_text(item.get("evidence"), 1200)
        if not evidence:
            raise CognitionResponseError(
                "cognition_root_cause_invalid",
                f"root_cause_analysis 第 {index} 项缺少 evidence")
        row = {"cause": cause, "related_findings": related,
               "evidence": evidence}
        for key in ("applicability_limits", "systemic_limitations",
                    "local_fix_tradeoff", "recommended_action",
                    "rationale", "verification"):
            text = _context_text(item.get(key), 900)
            if text:
                row[key] = text
        rows.append(row)
    return rows
def _normalize_next_step(value: object) -> dict:
    if not isinstance(value, dict):
        raise CognitionResponseError(
            "cognition_next_step_invalid", "next_step 必须是对象")
    action = _text(value.get("action")).lower()
    if action not in NEXT_STEP_ACTIONS:
        raise CognitionResponseError(
            "cognition_next_step_invalid",
            f"next_step.action={action!r} 不在 {NEXT_STEP_ACTIONS}")
    reason = _context_text(value.get("reason"), 900)
    if not reason:
        raise CognitionResponseError(
            "cognition_next_step_invalid", "next_step 缺少 reason")
    row = {"action": action, "reason": reason}
    for key in ("why_self_verify_insufficient", "rereview_focus",
                "minimal_evidence", "stop_condition"):
        text = _context_text(value.get(key), 900)
        if text:
            row[key] = text
    if action == "targeted_rereview":
        missing = [key for key in ("why_self_verify_insufficient",
                                   "rereview_focus", "minimal_evidence",
                                   "stop_condition") if not row.get(key)]
        if missing:
            raise CognitionResponseError(
                "cognition_next_step_invalid",
                "next_step.action=targeted_rereview 必须说明：" + ", ".join(missing))
    return row
def parse_review_output(text: str,
                        expected_ids: list[str] | None = None,
                        *, expected_criteria: list[dict] | None = None) -> dict:
    cleaned = str(text or "").lstrip("\ufeff").strip()
    if not cleaned:
        raise CognitionResponseError("cognition_output_empty", "输出为空")
    return normalize_review(_parse_json_text(cleaned, REVIEW_SCHEMAS),
                            expected_ids=expected_ids,
                            expected_criteria=expected_criteria)
def _loads(text: str) -> dict:
    try:
        value = json.loads(text, object_pairs_hook=_no_duplicates)
    except ValueError as exc:
        raise CognitionResponseError("cognition_output_unparseable", str(exc)) from None
    if not isinstance(value, dict):
        raise CognitionResponseError("cognition_output_not_object",
                               f"top level is {type(value).__name__}")
    return value
def _balanced_objects(text: str) -> list[str]:
    """提取文本中所有顶层平衡的花括号对象（字符串内括号不计）。"""
    out: list[str] = []
    depth = 0
    start = -1
    in_string = False
    escape = False
    for index, char in enumerate(text):
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}":
            if depth:
                depth -= 1
                if depth == 0 and start >= 0:
                    out.append(text[start:index + 1])
                    start = -1
    return out
def _parse_json_text(cleaned: str, schema=REVIEW_SCHEMAS) -> dict:
    """解析回复 JSON；`schema` 可给单个契约名或契约名元组（含历史契约）。"""
    wanted = (schema,) if isinstance(schema, str) else tuple(schema)
    try:
        return _loads(cleaned)
    except CognitionResponseError as direct:
        if direct.code == "cognition_output_not_object":
            raise
        first_error = direct
    fences = list(_FENCE.finditer(cleaned))
    if len(fences) == 1:
        outside = _FENCE.sub("", cleaned).strip()
        if not outside:
            return _loads(fences[0].group(1).strip())
    # 容忍模型在 JSON 前后写少量说明：只接受恰好一个带本契约 schema 的对象。
    candidates = []
    for blob in _balanced_objects(cleaned):
        try:
            value = _loads(blob)
        except CognitionResponseError:
            continue
        if value.get("schema") in wanted:
            candidates.append(value)
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        raise CognitionResponseError("cognition_output_ambiguous",
                               f"{len(candidates)} 个符合契约的对象")
    raise CognitionResponseError("cognition_output_unparseable", first_error.detail)
