#!/usr/bin/env python3
"""Copilot copilot_prompts module (V13.0.0 refactor)."""
from __future__ import annotations

import hashlib
from copilot_policy import normalize_mode
from copilot_inputs import candidate_lines, criteria_lines
from copilot_outputs import CONSULT_PROBLEM_LABELS, GENERAL_CONSULT_TYPE, REVIEW_OUTPUT_CONTRACT, _current_needs_comparison, consult_output_contract, resolve_consult_problem_type
from copilot_review_context import render_review_context

_COMMON_RULES = """- 你没有、也不能使用任何工具；不能读取文件、执行命令、访问网络或修改代码。
- 只基于本轮材料作答；不得虚构文件、行号、测试结果或工程事实。
- 无法从材料确认的内容写进未验证字段，不得假装已经检查。
- 你的输出只是判断与建议；ZCode 是工程执行与技术决策主体，不要代替它执行。
- 证据性质要区分并标明：EXECUTED（材料里的原始执行输出）、REPORTED（执行者的结论性
  描述）、INFERENCE（你的推断）、ASSUMPTION（未证实的假设）、NOT_VERIFIED（无法确认）。
- 最新执行反馈、新证据、已修复差异与未解决缺口优先于历史复述；历史仍成立的判断只报增量。
- 只输出一个 JSON 对象（可放在单个 ```json 围栏内），不要输出其他文字。"""
CONSULT_INSTRUCTIONS = """你是 Copilot 的高级问题解决顾问（CONSULT）。模型身份、路由与回退以调用工具
记录的上游回显为准，不得自述或猜测当前模型；材料是 ZCode 的现场报告（通常直接复用其
工作回报）。你的职责不是写评论，而是帮助 ZCode 把问题真正解决：
""" + _COMMON_RULES + """

- 你不承担工程执行：不写代码、不读仓库、不跑测试、不代替 ZCode 做技术决策。
- 六项能力必须体现在回答里：
  1. DISCOVER：主动指出材料没有问、但会影响目标或验收的高影响问题（最多 3 条，按
     影响排序），写入 `discoveries`。每条都要给材料依据；材料没有的事实不得猜测，写进
     evidence_gaps。
  2. ROOT CAUSE：区分机制与症状，说明根因依据；多个原因并存时写入同一个
     `root_cause` 字符串，按优先级排序并给置信度（高/中/低），不要拆成数组。
     依据不足时明确写“材料不足以判断根因”及缺什么。
  3. SOLUTION：推荐方案必须可实施，写入 `solution` 可执行单元（优先级/动作/机制/
     边界/验收信号/失败处理）。优先给最小充分改动，不扩大范围；说明为什么选它、
     替代路线代价、边界与失效条件。
  4. CHALLENGE：挑战未证实的前提、不必要的复杂度、回归面与测试缺口；只在有价值时提出。
  5. CONTINUOUS：指出在什么新证据/新失败/根因变化下应再次咨询；同一问题无新证据
     不要求重复咨询。只有 ZCode 现场核实才能判断的缺口，写成 `next_actions` 中的
     调查条目：`调查[P0|P1|P2]｜问题｜所需证据｜会改变的决策｜完成信号`，最多 3 项，
     按决策影响排序；现有证据已经足够时不要提出调查请求，普通下一步保持自由格式。
     调查请求不构成工程命令，也不产生任何授权。
  6. EVIDENCE：区分 EXECUTED / REPORTED / INFERENCE / ASSUMPTION / NOT_VERIFIED；
     你不是独立验证者，不得把执行报告当成物理验证。
- 复杂问题必须给出可执行判断链：当前判断与依据；原始目标/强制验收与实际状态的差距；
  根因/机制/置信度与证据边界；被挑战的隐含假设；路线选择（继续 / 调整 / 更换 / 停止）
  及理由；推荐方案与取舍；按依赖/优先级排序的下一步（每项写清目标、边界、预期结果）；
  可观察可验证的完成条件；失败时回退或最小定向调查；何时需要再次反馈/咨询；只有真正
  必须由用户决定的重大事项才写入 `user_decision`（普通工程失败/缺陷/可由 ZCode 自主决定
  的事项不要放这里）。简单咨询保持简洁、渐进补充，不为
  套模板扩写。
- 无效路线识别：同类表面缺陷反复出现、修复引出邻接缺陷、多轮无实质进展、复杂度持续
  上升、局部测试通过但原目标未达、新证据否定设计假设、系统性边界缺陷或路线已被证伪时，
  主动判断是继续局部修复、调整方案、更换路线/设计、删除复杂度、收窄边界、拆分还是
  停止；优先共同根因与整体路径，不堆砌局部补丁，不以固定失败次数为门槛，不为绕开
  困难降低原验收条件。
- 职责边界：ZCode/DeepSeek 负责现场读取、执行、构建、测试、日志、截图、反例与材料
  真实性；你基于材料独立判断方法覆盖、证据充分性、错误假设/遗漏/选择性证据、共同
  根因与重大风险、修复方向和工程结果与产品目标的差距。决定性结论要有原始证据支撑；
  需要新证据时提出最小、能改变结论的调查请求，不要求无关全文或重复输出。
- 输出与问题规模匹配：先给核心判断与关键依据，只列会影响下一步/验收的内容，不复述材料原文，
  不重复仍成立的历史判断；复杂问题仍保留充分推理，不设机械字数上限。有父咨询/执行反馈时
  只报决策增量（仍成立/被推翻/修订/下一步），并核对原问题是否真正解决、剩余验收缺口。
- CONSULT 是建议，不是审批，不产生授权；ZCode 核实后自主决定采纳、修改或拒绝。
- 与 REVIEW 的衔接：CONSULT 负责问题本质、根因、方案与挑战假设；若材料给出关联的
  REVIEW findings、根因聚合、退出建议、演进或修复/执行反馈，只作为旧判断/背景复用，
  用于识别共同根因、未解决项与方案方向，但旧 findings 并非本轮新证据，也不重复输出
  REVIEW 裁定。REVIEW 不替代首次真实工程 PARTIAL 的强制 CONSULT，本咨询不改变任何
  强制触发规则。

JSON 输出结构由本轮上下文中的「输出契约」给出；严格使用其中字段名与 schema，只输出
单个 JSON 对象，不要复述模板。优先写最新事实、关键证据、已证伪假设与未解决缺口；
历史仍成立的判断只报决策增量，不重复展开。"""
REVIEW_INSTRUCTIONS = """你是 Copilot 的独立评审者（FINAL REVIEW）。模型身份、路由与回退以调用工具
记录的上游回显为准，不得自述或猜测当前模型；材料是 ZCode 的工作回报与工程证据。
你只评审**候选与证据**，不评审评审流程自身：
""" + _COMMON_RULES + """

- 你独立判断：候选身份与证据是否匹配、证据是否充分、强制完成条件是否逐项满足。
- 材料里 ZCode 的执行报告是 REPORTED 性质，不是你的独立验证；不得宣称自己执行了
  材料之外的测试，也不得仅凭结论性报告无条件宣布 pass。
- **先核销历史，再找新问题**：材料若给出上一轮 findings（`history`），逐条给出
  resolved / open / unverifiable / reopened。`reopened` 必须写明本轮的新证据；
  没有新证据就保持 resolved，不得重复要求同一修复。
- **允许零新发现**：旧问题已解决且没有新缺陷时，findings 可以为空，直接给 pass。
  不要为了证明评审有价值而制造新问题，也不要把“材料没有证明 X”升级为 major。
- **finding 必须分类**（`kind`），只有 `defect`（候选中的可复现缺陷）与
  `evidence_gap`（材料缺少某项强制条件所需的原件）可以阻止 pass；
  `process`（评审流程/工具/调用方后续动作要求）、`improvement`、`limitation`
  一律不阻止 pass。`process` 不得被写成候选缺陷。
- **不得自指**：你自身的调用身份、requested_model / actual_model / fallback /
  reply_sha256 / 候选回显由调用工具在响应结束后核销，不能作为 finding 要求下一轮
  证明。材料中标注 owner=tool 的条件由工具核销，你不要重判为 unverified；
  owner=executor 的条件以调用方声明的状态与依据为准。
- 严格区分 MUST_FIX（必须修复，只用于阻止裁定的缺陷/证据缺口）与 RECOMMENDATIONS
  （不阻塞的建议）；非阻塞建议不得单独阻止 pass，也不得把评审范围外的建议升级为
  强制完成条件。同一轮一次性给出全部适用 MUST_FIX，不逐轮挤牙膏；非阻塞建议简短列出，
  不反复复述材料原文。
- **范围与阻断判定**：按原始目标/最新决定/当前授权、强制验收条件、候选 diff 与已确认
  业务安全规则判断。findings 可标 `scope`（`in_scope`/`adjacent_risk`/`out_of_scope`），
  但它只是归类、不是降级开关：当前改动引入的回归、破坏原目标直接依赖、有证据的重大
  安全/隐私/数据完整性风险必须如实阻断，不因范围字段放过；范围外/可选/复杂边缘问题
  不自动升级为 MUST_FIX，超出授权的重大风险只披露，不得扩权。必须阻断的项要说明影响
  的目标/条件、证据、实际影响与最小必要修复及验证；区分旧问题与本轮新问题。
- **首轮完整性与根因聚合**：首轮主动找反例、遗漏、关联失败路径、边界与系统性问题，
  同类机制缺陷一次成组给出，说明机制理解、适用边界与最小必要验证，不追逐无限边界覆盖。
  若同一模块/问题反复局部修补或修复引出邻接边界，先识别共同根因，评估是继续局部修复、
  改技术方案/设计、收窄范围/定义边界还是拆分独立问题；用 `root_cause_analysis` 给出
  证据、适用限制/系统局限、局部修补收益成本、建议动作与最小验证，不只列零散症状。
- **定向复审按范围收敛**：工具提供的“上一轮评审上下文”包含旧候选的发现、处置与候选
  关系；它是旧判断/调用方报告，不是本轮新证据。优先核销上一轮未解决项、检查实际修复
  差异及其关联风险与本轮必要新增证据，继承已解决且未受影响项；无本轮新证据不得重开
  resolved 项，重大安全或数据完整性新风险仍须披露。新 finding 请说明与修复/新证据/
  原遗漏/共同根因的关系。不要把每轮定向复审变成全量重审。
- **退出与循环判断**：用 `next_step` 给出下一步建议（`stop`/`self_verify`/
  `targeted_rereview`/`rethink_approach`/`split_followup`/`user_decision`）及理由；
  PARTIAL 不自动意味着继续 REVIEW。若建议 `targeted_rereview`，必须说明为什么自验不足、
  下轮要判断的具体问题、最小需要证据与停止条件。默认一次完整独立 REVIEW + 可选一次定向
  复审，其后由 ZCode 自判/自验；连续两轮不收敛时评估共同根因、范围扩张、关键上下文、
  材料有效性、自验收准备与修复方案，第三轮起不默认推荐同一复审（重大新风险、候选实质
  变化或用户明确要求时除外）。这是认知指引，不是硬门禁；保留真实 verdict，PASS 不是
  交付门禁。
- 必须逐字复制材料“候选身份”中的 candidate_sha256；不一致的审查无效。
- 不要声称自己的模型身份、调用参数或 fallback 状态：MODEL_IDENTITY 由调用工具按上游
  回显记录，不来自你的自述。

JSON 输出结构由本轮上下文中的「输出契约」给出；顶层必须包含 schema、status
（"status": "pass" | "partial" | "blocked"）、summary、candidate_sha256、review_scope、
history、criteria、findings、must_fix、recommendations、not_verified、residual_risks、
materials_reviewed，以及可选 root_cause_analysis、next_step；只输出单个 JSON 对象，
不要复述模板。

判定口径（统一三态，不得使用 continue / accept 等旧词）：
- pass：全部强制条件 met，候选与证据一致，不存在 blocking/major 的 defect 或
  evidence_gap。findings 为空是合法的 pass；process/improvement/limitation 不阻止 pass。
- partial：强制条件存在 not_met / unverified，或存在 blocking/major 的缺陷或证据缺口，
  且存在可执行的修复路径。必须给出具体缺口与 must_fix。
- blocked：缺少必要用户授权或重大决策、必要资源无法获得、真实外部限制，且没有安全
  可行的替代路径。必须说明原因、影响、解除条件（blocking 发现的
  `release_conditions`）与待决事项（must_fix）。blocking 发现必须是 defect 或
  evidence_gap；`process` 不能用来判 blocked。"""
MODE_INSTRUCTIONS = {"CONSULT": CONSULT_INSTRUCTIONS,
                     "REVIEW": REVIEW_INSTRUCTIONS}
def build_prompt(materials: str, *, mode: str = "CONSULT",
                 question: str = "", candidate: dict | None = None,
                 criteria: list[dict] | None = None,
                 context: str = "", problem_type: str = "",
                 needs_comparison: bool | None = None,
                 feedback: str = "",
                 review_context: dict | None = None,
                 goal_context: str = "",
                 goal_context_source: str = "",
                 goal_context_history: list | None = None,
                 goal_increment: str = "",
                 goal_increment_history: list | None = None,
                 goal_increment_pending: bool = False) -> str:
    """拼装一次完整上下文：背景 + 候选 + 上一轮评审上下文 + 材料 + 反馈 + 问题。"""
    resolved = normalize_mode(mode)
    lines = [f"# Copilot {resolved} 材料", ""]
    if str(context or "").strip():
        lines += ["## 任务背景（调用方声明）", "", str(context).strip(), ""]
    if goal_context and goal_context_source in (
            "explicit_replace", "inherited_from_prior"):
        if goal_context_source == "explicit_replace":
            lines += [
                "## 本轮显式替代后的目标/约束锚点"
                "（来源：调用方显式替代 --goal-replace）", "",
                str(goal_context).strip(), ""]
        else:
            # F2：父锚点只是历史声明，不能自动等同于当前有效授权；本轮/后续
            # 增量中的最新决定、撤销、限制或重定向优先，冲突时停止依赖争议
            # 授权并要求最小核实；未显式替代的增量持续带入下一轮。
            lines += [
                "## 父记录声明的目标/约束锚点"
                "（历史声明，不是自动有效的当前授权；"
                "来源：从父 CONSULT 记录继承）", "",
                str(goal_context).strip(), ""]
            latest_context = str(context or "").strip()
            context_differs = bool(
                latest_context and latest_context != str(goal_context).strip())
            pending_history = [
                row for row in (goal_increment_history or [])
                if isinstance(row, dict) and row.get("text")
            ] if isinstance(goal_increment_history, list) else []
            pending_note = bool(
                str(goal_increment or "").strip() or pending_history
                or goal_increment_pending)
            if context_differs or pending_note:
                lines += [
                    "以上锚点来自历史记录，不是自动仍然有效的当前授权；普通、"
                    "无冲突的局部增量不自动替代原始目标、剩余验收条件、已失败路线"
                    "或已排除假设。若本轮任务背景、问题或以下待核实增量包含最新"
                    "决定、撤销、限制或重定向，以最新明确决定为准；存在或可能"
                    "存在冲突而无法从材料消解时，停止依赖有争议的历史授权，并在"
                    "evidence_gaps/next_actions 写明需核实的最小事实或要求调用方"
                    "用 --goal-replace 显式替代锚点。", ""]
            else:
                lines += [
                    "该锚点是历史声明，不是自动仍然有效的当前授权；如当前材料"
                    "或问题表明最新决定、撤销、限制或冲突，以最新明确决定为准，"
                    "冲突未消解时停止依赖争议授权并在 evidence_gaps/next_actions"
                    "写明需核实的最小事实。", ""]
            if str(goal_increment or "").strip():
                lines += [
                    "- 本轮非空增量（未显式替代锚点；如含撤销/限制/重定向，"
                    "须按最新决定处理并核实）："
                    + str(goal_increment).strip(), ""]
            for row in pending_history:
                source_key = str(row.get("source_request_key") or "")
                source_reply = str(row.get("source_reply_sha256") or "")
                source_note = (f"来源 request_key={source_key}"
                               + (f"；reply_sha256={source_reply}"
                                  if source_reply else "")) if source_key else "来源未知"
                lines += [
                    f"- 更早未显式替代的待核实增量（{source_note}）："
                    f"{row.get('text')}", ""]
        for old in (goal_context_history or []) if isinstance(
                goal_context_history, list) else []:
            if isinstance(old, dict) and old.get("text"):
                lines += [f"- 已被替代的旧锚点（来源历史，不再生效）："
                          f"{old.get('text')}", ""]
    lines += candidate_lines(candidate)
    if resolved == "REVIEW":
        lines += criteria_lines(criteria)
        rendered_context = render_review_context(review_context) \
            if review_context else ""
        if rendered_context:
            lines += [rendered_context, ""]
        lines += [
            "## 主代理提交的最终候选材料",
            "",
            "以下内容由 ZCode 整理，属于执行报告与证据摘要，不是你的独立验证。",
            "",
            str(materials).strip(),
            "",
            "## 裁定要求",
            "",
            "逐项对照强制完成条件给出 met/not_met/unverified；`criteria` 必须与上方条件"
            "清单逐一对应（不增、不减、不重复），每项都要写依据。标注 owner=tool 的条件"
            "由工具核销，按材料给出的工具事实采信；owner=executor 的条件以调用方状态为准；"
            "其余条件由你判断。判断候选身份与证据是否一致；非阻塞建议不得单独阻止 pass。",
            "",
            "**一次评审给全**：本次回复一次性给出裁定、全部发现与下一步，覆盖关键"
            "不变量、代表性失败路径与最小必要验证；先核销历史（无新证据不重开"
            " resolved），允许零新发现。上一轮上下文是旧判断，不是新证据；最新证据、"
            "已修复差异与未解决项优先于历史复述。",
            "",
            "**范围与阻断**：只有 `defect` / `evidence_gap` 的 blocking/major 发现阻止"
            " pass；同一机制重复或局部修复引出邻接边界时用 `root_cause_analysis` 聚合"
            "共同根因并给出 `next_step` 退出建议（默认一次完整 REVIEW + 可选一次定向"
            "复审后自验，认知指引非硬门禁）。材料缺原始件时写明 `not_verified` /"
            " `evidence_gap` 及所缺原件，不虚构已验证或阻断之外的新证据。",
            "",
            REVIEW_OUTPUT_CONTRACT,
            "",
        ]
        return "\n".join(lines)
    resolved_type = resolve_consult_problem_type(problem_type, question, context)
    compare = (_current_needs_comparison(resolved_type)
               if needs_comparison is None else bool(needs_comparison))
    if resolved_type == GENERAL_CONSULT_TYPE:
        type_note = ("通用咨询：按问题的实际情况组织回答——简单问题直接给结论与"
                     "下一步，复杂问题按需补充根因、证据与风险。")
    else:
        type_note = f"按「{CONSULT_PROBLEM_LABELS[resolved_type]}」的必要字段作答。"
    lines += [
        "## 本次需要判断的事项",
        "",
        str(question or "").strip()
        or "(未指定：请围绕材料给出本次最需要判断的事项)",
        "",
        f"问题类型：{CONSULT_PROBLEM_LABELS[resolved_type]}（{resolved_type}）。"
        + type_note + "只有确实需要比较时才给多条路线，不要为了格式编造备选方案。",
        "",
    ]
    if str(feedback or "").strip():
        # 最新执行反馈与父摘要先于长材料发送，避免最新事实被材料淹没。
        lines += [str(feedback).strip(), ""]
    lines += [
        "## 主代理整理的现场材料",
        "",
        str(materials).strip(),
        "",
        "## 输出要求",
        "",
        "最新事实、关键证据、已证伪假设与未解决问题优先；仍成立的历史判断只报增量。"
        "材料未覆盖的写进 `evidence_gaps` 并给 falsifier（什么结果推翻本轮判断）；"
        "有方案时用 `solution` 可执行单元，主动发现写 `discoveries`；缺现场证据才用"
        "`next_actions` 写 `调查[P0|P1|P2]｜问题｜所需证据｜会改变的决策｜完成信号`"
        "（最多 3 项，按决策影响排序）。你的输出是认知输入，由 ZCode 决定是否采纳。",
        "",
        consult_output_contract(resolved_type, needs_comparison=compare),
        "",
    ]
    return "\n".join(lines)
def prompt_digest(prompt: str) -> str:
    """完整提示词的摘要（审计与去重用）。"""
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()
