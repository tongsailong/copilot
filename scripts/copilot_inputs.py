#!/usr/bin/env python3
"""Copilot copilot_inputs module (V13.0.0 refactor)."""
from __future__ import annotations

import hashlib
import json
import re
from copilot_common import _canonical_text
from copilot_policy import COGNITIVE_MODES, CRITERION_CHECKS, CRITERION_OWNERS, CRITERION_STATUSES, CognitionUsageError, MATERIALS_LIMITS, normalize_mode
from copilot_outputs import _criteria_problems

def normalize_context_text(text: object) -> str:
    """复用键用的上下文归一：只消除空白差异，不改变实际发送内容。

    行尾空白、制表符与连续空行不属于“新的认知对象”；把它们归一后，恢复上下文
    或重新排版材料不会让同一问题再次付费。代码块缩进保留（只压缩单行内连续空白
    与行首行尾），避免把结构不同的材料误判为同一对象。
    """
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in value.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
REVIEW_REQUIRED_SECTIONS = ("评审范围", "关键证据", "未验证事项", "剩余风险")
REVIEW_SECTION_ALIASES = {
    "评审范围": "评审范围",
    "review_scope": "评审范围",
    "关键证据": "关键证据",
    "evidence": "关键证据",
    "未验证事项": "未验证事项",
    "not_verified": "未验证事项",
    "剩余风险": "剩余风险",
    "residual_risks": "剩余风险",
}
_SECTION_PLACEHOLDERS = {"-", "—", "——", "…", "...", "todo", "tbd",
                         "待补", "待填", "待定", "略", "（空）", "(空)"}
def _heading_label(text: str) -> str:
    """把标题行归一成标签：去掉 markdown 标记、编号与尾部冒号。"""
    value = text.strip()
    while True:
        trimmed = re.sub(r"^[#*_\s]+", "", value)
        trimmed = re.sub(r"^[\d０-９]+[.．、)）:：]?\s*", "", trimmed)
        if trimmed == value:
            break
        value = trimmed
    return re.sub(r"^[：:]\s*", "", value).strip()
_PAREN_SUFFIX = re.compile(r"[（(][^（()）]*[)）]\s*$")
def _required_section(label: str) -> str:
    """把「未验证事项（NOT VERIFIED）」「REVIEW_SCOPE」等标题归一为必需小节名。

    文档模板允许在必需标题后加括号说明、也允许 V5.4 的英文小节名；机械识别不能
    因此把一整份材料判为缺小节。只去掉**尾部**括号组，避免把「评审范围之外」
    误配成「评审范围」。
    """
    base = _PAREN_SUFFIX.sub("", label).strip()
    key = re.sub(r"[\s\-]+", "_", base).casefold()
    return REVIEW_SECTION_ALIASES.get(key, "")
def _sections(materials: str) -> dict[str, str]:
    """按 `#` 标题切出材料小节正文；围栏代码块内的 `#` 不算标题。

    返回 {标签: 正文}。更深层的子标题属于上一级小节正文的一部分，不会被当成
    小节结束；同名标签以首次出现为准。
    """
    sections: dict[str, str] = {}
    current: str | None = None
    level = 0
    buffer: list[str] = []
    fenced = False
    for line in materials.split("\n"):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            fenced = not fenced
            if current is not None:
                buffer.append(line)
            continue
        heading = None if fenced else re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if not heading:
            if current is not None:
                buffer.append(line)
            continue
        this_level = len(heading.group(1))
        label = _heading_label(heading.group(2))
        if current is not None and this_level > level:
            buffer.append(line)  # 子标题属于当前小节正文
            continue
        if current is not None and current not in sections:
            sections[current] = "\n".join(buffer).strip()
        required = _required_section(label)
        if required and required not in sections:
            current, level, buffer = required, this_level, []
        else:
            current, level, buffer = None, this_level, []
    if current is not None and current not in sections:
        sections[current] = "\n".join(buffer).strip()
    return sections
CONSULT_QUESTION_SECTIONS = ("本次问题", "需要判断的事项", "判断事项", "待判断问题",
                             "需要解决的具体问题", "question")
def _section_key(label: str) -> str:
    """小节标签的宽松键：忽略大小写、空格与「SOL」字样。

    材料模板里写的是「需要 SOL 判断的事项」，而标签清单只写「需要判断的事项」；
    不让模板和机械识别各说各话。V5.4 的英文小节名（QUESTION 等）同样按大小写
    无关匹配。
    """
    return re.sub(r"(?i)sol", "", label).replace(" ", "").replace(
        "\u3000", "").strip().casefold()
def _find_section(materials: str, labels: tuple[str, ...]) -> str:
    """在材料标题里找指定小节；围栏代码块内的标题不算。"""
    wanted = {_section_key(label): index for index, label in enumerate(labels)}
    found: dict[int, str] = {}
    current: int | None = None
    level = 0
    buffer: list[str] = []
    fenced = False
    for line in materials.split("\n"):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            fenced = not fenced
            if current is not None:
                buffer.append(line)
            continue
        heading = None if fenced else re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if not heading:
            if current is not None:
                buffer.append(line)
            continue
        this_level = len(heading.group(1))
        label = _section_key(_PAREN_SUFFIX.sub(
            "", _heading_label(heading.group(2))))
        if current is not None and this_level > level:
            buffer.append(line)
            continue
        if current is not None and current not in found:
            found[current] = "\n".join(buffer).strip()
        if label in wanted and wanted[label] not in found:
            current, level, buffer = wanted[label], this_level, []
        else:
            current, level, buffer = None, this_level, []
    if current is not None and current not in found:
        found[current] = "\n".join(buffer).strip()
    for index in sorted(found):
        body = found[index]
        if body and re.sub(r"[\s*_`>|~-]", "", body):
            return body
    return ""
def resolve_consult_question(materials: str, question: str = "") -> str:
    """一次 CONSULT 的最终判断事项：显式问题优先，否则取材料里的显式小节。

    CLI 与传输层必须用同一个值：CLI 先算请求指纹与 journal，`run_sol` 再发送；
    两边各自解析（尤其材料内小节）会让预登记身份与成功记录身份不一致，进而
    破坏缓存命中、journal 对账与幂等恢复。
    """
    return str(question or "").strip() or _find_section(
        materials, CONSULT_QUESTION_SECTIONS)
def _check_review_sections(materials: str) -> list[str]:
    """终审材料的必需小节；返回问题列表（空表示通过）。"""
    sections = _sections(materials)
    problems: list[str] = []
    for label in REVIEW_REQUIRED_SECTIONS:
        body = sections.get(label)
        if body is None:
            problems.append(f"缺少「{label}」小节")
            continue
        condensed = re.sub(r"[\s*_`>|~]", "", body)
        # 「无」「不适用」「N/A」是明确的事实陈述；破折号、TODO、待补只是空白换写法。
        if not condensed or condensed.lower() in _SECTION_PLACEHOLDERS:
            problems.append(f"「{label}」小节没有实质内容（可写「不适用」或「无」，"
                            "但不能只留空白或占位符）")
    return problems
def validate_materials(materials: object, mode: str = "CONSULT") -> str:
    """材料前置校验：非空、字符上限、REVIEW 必需小节。

    认知模式（CONSULT / PLAN）的上限比 REVIEW 更紧：它们只接收主代理整理过的
    认知材料，完整仓库、冗长日志与重复报告应在本地消化，超限直接拒绝而不是
    静默截断。REVIEW 还要能独立看出「审的是什么范围、依据是什么、哪些没验证、
    还剩什么风险」——只有候选摘要和条件清单的材料不足以支撑裁定。
    """
    resolved = normalize_mode(mode)
    limit = MATERIALS_LIMITS[resolved]
    if not isinstance(materials, str) or not materials.strip():
        raise CognitionUsageError("cognition_materials_empty", "认知材料为空。")
    if len(materials) > limit:
        raise CognitionUsageError(
            "cognition_materials_too_large",
            f"认知{resolved} 材料 {len(materials)} 字符超过上限 {limit}；"
            + ("请精简为目标/基线/已确认事实/已尝试方案/证据摘要/本次问题后重试，"
               "不静默截断。" if resolved in COGNITIVE_MODES else
               "请主代理整理必要材料后重试，不静默截断。"))
    if resolved == "REVIEW":
        problems = _check_review_sections(materials)
        if problems:
            raise CognitionUsageError(
                "cognition_materials_incomplete",
                "终审材料缺少可核对的必需小节：" + "；".join(problems)
                + "。请按「## 评审范围 / ## 关键证据 / ## 未验证事项 / ## 剩余风险」"
                "（或 V5.4 的 REVIEW_SCOPE / EVIDENCE / NOT_VERIFIED / RESIDUAL_RISKS）"
                "组织材料；不适用也要明确写出，不能靠候选摘要和条件清单替代。")
    return materials
def candidate_lines(candidate: dict | None) -> list[str]:
    """把候选身份事实渲染成提示词段落；没有候选时返回空列表。"""
    if not candidate:
        return []
    ordered = ("candidate_sha256", "kind", "git_head", "git_branch",
               "git_status_sha256", "git_diff_sha256", "tracked_sha256",
               "changed_files", "apk_sha256", "files", "captured_at",
               "workspace")
    lines = ["## 候选身份（由调用方现场计算，只读事实）", ""]
    for key in ordered:
        value = candidate.get(key)
        if value in (None, "", [], {}):
            continue
        if isinstance(value, (list, dict)):
            lines.append(f"- {key}:")
            lines.append("")
            lines.append("```json")
            lines.append(json.dumps(value, ensure_ascii=False, indent=1))
            lines.append("```")
        else:
            lines.append(f"- {key}: {value}")
    if not candidate.get("candidate_sha256"):
        lines.append("- candidate_sha256: （缺失：本次调用不能用于最终裁定）")
    lines.append("")
    return lines
def criteria_lines(criteria: list[dict] | None) -> list[str]:
    """完成条件清单：最终裁定的逐项对象。"""
    rows = [item for item in criteria or [] if isinstance(item, dict)]
    if not rows:
        return []
    lines = ["## 强制完成条件（逐项裁定）", ""]
    for index, item in enumerate(rows, start=1):
        cid = str(item.get("id") or f"C{index}")
        text = str(item.get("text") or item.get("description") or "").strip()
        status = str(item.get("status") or "").strip()
        owner = str(item.get("owner") or "").strip().lower()
        check = str(item.get("check") or "").strip().lower()
        notes: list[str] = []
        if status:
            notes.append(f"调用方记录状态：{status}")
        if owner == "tool":
            notes.append("工具核销，不由你判定" + (f"（check={check}）" if check else ""))
        elif owner == "executor":
            notes.append("以调用方状态与依据为准")
        suffix = f"（{'；'.join(notes)}）" if notes else ""
        lines.append(f"- {cid}: {text}{suffix}")
    lines.append("")
    return lines
def validate_criteria(criteria: list[dict] | None) -> list[dict]:
    """发送前校验强制完成条件清单：id 唯一非空、说明非空、归属合法。

    没有稳定 id 的条件无法逐项对账，模型漏项或换 id 都会被误当成“全部满足”，
    因此在发送前就拒绝，而不是事后猜测。条件归属（owner）决定谁能判：
    tool 只能用于工具核销的身份/候选绑定，executor 必须带调用方状态，
    executor 声明 met 时必须带依据，否则等于用未证实状态换取 pass。
    """
    rows: list[dict] = []
    seen: dict[str, int] = {}
    for index, item in enumerate(criteria or [], start=1):
        if not isinstance(item, dict):
            raise CognitionUsageError("cognition_criteria_invalid",
                                      f"第 {index} 项不是对象")
        cid = str(item.get("id") or "").strip()
        if not cid:
            raise CognitionUsageError("cognition_criteria_invalid",
                                      f"第 {index} 项缺少 id")
        key = cid.casefold()
        if key in seen:
            raise CognitionUsageError(
                "cognition_criteria_duplicate",
                f"条件 id 重复：{cid!r}（第 {seen[key]} 与第 {index} 项）")
        seen[key] = index
        text = str(item.get("text") or item.get("description") or "").strip()
        if not text:
            raise CognitionUsageError("cognition_criteria_invalid",
                                      f"{cid} 缺少条件说明（text）")
        # 调用方若声明了状态，就原样保留并计入请求指纹：同一条件改状态是另一个请求，
        # 不能被复用键当成同一个。
        status = str(item.get("status") or "").strip().lower()
        if status and status not in CRITERION_STATUSES:
            raise CognitionUsageError(
                "cognition_criteria_invalid",
                f"{cid}: status={status!r} 不在 {CRITERION_STATUSES}")
        owner = str(item.get("owner") or "").strip().lower()
        if owner and owner not in CRITERION_OWNERS:
            raise CognitionUsageError(
                "cognition_criteria_invalid",
                f"{cid}: owner={owner!r} 不在 {CRITERION_OWNERS}")
        check = str(item.get("check") or "").strip().lower()
        if check and owner != "tool":
            raise CognitionUsageError(
                "cognition_criteria_invalid",
                f"{cid}: check 只能用于 owner=tool 的条件")
        if owner == "tool" and check not in CRITERION_CHECKS:
            raise CognitionUsageError(
                "cognition_criteria_invalid",
                f"{cid}: owner=tool 必须指定 check，可选 " + " / ".join(CRITERION_CHECKS))
        evidence = str(item.get("evidence") or "").strip()
        if owner == "executor":
            if not status:
                raise CognitionUsageError(
                    "cognition_criteria_invalid",
                    f"{cid}: owner=executor 必须提供调用方状态（status）与依据")
            if status == "met" and not evidence:
                raise CognitionUsageError(
                    "cognition_criteria_invalid",
                    f"{cid}: 调用方声明 met 但未提供依据（evidence），"
                    "不能用未证实状态换取 pass")
        row = {"id": cid, "text": text}
        for field, value in (("status", status), ("owner", owner),
                             ("check", check), ("evidence", evidence)):
            if value:
                row[field] = value
        rows.append(row)
    if not rows:
        raise CognitionUsageError("cognition_criteria_missing",
                                  "最终裁定必须提供强制完成条件清单；未提供，未发送请求。")
    return rows
def criteria_identity(criteria: list[dict] | None) -> str:
    """条件清单的稳定摘要（复用键与记录核对都用它）。

    只在字段存在时追加 owner/check/evidence：历史清单只有 id/text/status，
    重算结果与旧 request_key 保持一致。
    """
    rows = []
    for item in criteria or []:
        if not isinstance(item, dict):
            continue
        row = [str(item.get("id") or "").strip(),
               str(item.get("text") or item.get("description") or "").strip(),
               str(item.get("status") or "").strip().lower()]
        for field in ("owner", "check", "evidence"):
            value = str(item.get(field) or "").strip()
            if value:
                row.append(value if field != "owner" else value.lower())
        rows.append(row)
    return hashlib.sha256(
        _canonical_text(rows).encode("utf-8")).hexdigest()
ORIGINAL_CONDITIONS = (
    ("C1", "三方架构",
     "三方职责清晰且代码不越界：ChatGPT 定目标/条件/授权；ZCode 唯一工程执行与技术决策；"
     "Copilot+SOL 仅提供 CONSULT 建议与 FINAL REVIEW 裁定，不接管执行、技术决策、"
     "任务计划或进度管理"),
    ("C2", "完全解除 Dot 运行依赖",
     "Dot 运行时依赖已被完整移除：路由/浏览器通信、任务登记与 Task ID、合同、"
     "PLAN/CONSULT/PARTIAL 接管、POST_PASS_REVIEW、CLOSED/PASS 治理闭环、发送许可/租约/"
     "ACK/上下文同步、跨会话交接、G1–G3 与 Hook 状态机；CONSULT 与 FINAL REVIEW 无需"
     "任何 Dot 状态即可完成"),
    ("C3", "直接 SOL CONSULT",
     "Copilot 支持任意阶段可发起 SOL 现场 CONSULT，材料包含目标与条件、当前状态/候选、"
     "尝试与结果、代码/日志/测试证据、问题与分歧、具体问题；SOL 输出问题本质、根因与"
     "依据、当前方案问题、可选路线与优先级、风险取舍、明确下一步；CONSULT 是建议而非"
     "审批，ZCode 核实后自主决定"),
    ("C4", "FINAL REVIEW 独立裁定",
     "宣告 PASS/BLOCKED 前必须 FINAL REVIEW，绑定最终候选身份、评审范围、强制条件、"
     "测试/构建证据、SHA-256、未验证项与剩余风险；只能输出 CONTINUE（含缺口与修复"
     "方向）、PASS（全部强制条件 met、证据适用于该候选、无实质缺陷且非阻塞建议不阻止 "
     "PASS）、BLOCKED（真实阻塞、无安全替代、含原因/证据/影响/解除条件）"),
    ("C5", "主模型身份与可靠性",
     "使用当前配置的指定 SOL 主模型且不替换模型/不新增 Provider；每次正式调用核验 "
     "requested_model、actual_model、fallback 与原始结果；有效主模型调用要求 "
     "requested==actual 且 fallback=false，以运行期回显而非配置名或模型自述为证；"
     "失败如实报告、兜底标记为无效裁定、原文完整保留、解析失败不伪造裁定、不重复"
     "相同请求冒充成功"),
    ("C6", "候选与证据绑定",
     "候选/证据绑定：旧 PASS 不沿用到新 commit/APK 或实质变化代码；执行报告不得被"
     "描述为独立验证；未验证条件不得标记为已通过；候选变化时须判断既有评审是否仍适用"),
    ("C7", "不建立替代治理",
     "未新建治理系统：无任务台账/Task ID/状态机、无默认 PLAN、无固定 Reviewer 或审批"
     "角色、无任务调度/进度管理、无浏览器桥、无自动提醒/Hook/Dot 替代代理、无 "
     "POST_PASS_REVIEW、无重复状态同步；仅保留 SOL CONSULT、FINAL REVIEW 与必要的调用"
     "可靠性"),
    ("C8", "测试与回归",
     "测试覆盖：直接 CONSULT；真实指定 SOL 调用；requested==actual；fallback=false；"
     "原始结果完整；CONSULT 输出有效分析与下一步；FINAL REVIEW 正确返回 CONTINUE/PASS/"
     "BLOCKED；候选变化使旧评审失效；调用失败不产生假 PASS；兜底不被当作有效裁定；"
     "非阻塞建议不阻止 PASS；SOL PASS 不产生额外授权；所有正常调用不含 Dot 依赖；"
     "历史文档与其它能力未被破坏"),
    ("C9", "运行时安全同步",
     "经受管的现有同步机制下发到官方运行时：只动 Copilot 受管文件、不改其它 Skill/"
     "全局配置/凭据；下发前核对目标与差异；下发后逐文件 SHA-256 复核并做运行时一致性"
     "检查；运行时版本等于源码版本"),
    ("C10", "真实 SOL 最终裁定",
     "Copilot 实际调用指定 SOL 主模型对最终候选做独立 FINAL REVIEW，提供候选身份/版本/"
     "改动文件/条件逐项结果/测试与运行证据/requested_model/actual_model/fallback/"
     "原始结果/裁定；可修缺口回 CONTINUE 而非提前结束；只有全部强制条件满足且真实 "
     "SOL PASS 才可结束"),
)
ORIGINAL_CONDITION_IDS = tuple(item[0] for item in ORIGINAL_CONDITIONS)
ORIGINAL_CONDITION_TITLES = {cid: title for cid, title, _t in ORIGINAL_CONDITIONS}
ORIGINAL_CONDITION_TEXTS = {cid: text for cid, _t, text in ORIGINAL_CONDITIONS}
ORIGINAL_CONDITIONS_SHA256 = hashlib.sha256(
    _canonical_text([[cid, text] for cid, _t, text in ORIGINAL_CONDITIONS]
                    ).encode("utf-8")).hexdigest()
CONTRACT_MODE = "original"
RELEASE_CONTRACT_ID = "v113"
V113_CONDITIONS = (
    ("V113-01", "架构与职责对齐",
     "Copilot 与 ZCode 协作职责对齐：用户负责产品方向、重大决策、操作授权与最终接受；"
     "ChatGPT 负责产品研究、目标定义、完成条件与产品验收；ZCode 是唯一工程执行与技术"
     "决策主体；Copilot 只提供 CONSULT 认知与按需 FINAL REVIEW 审查；SOL 不具有工程"
     "审批权、操作授权权或任务治理权，其 PASS/CONTINUE/BLOCKED 只针对具体候选与范围"),
    ("V113-02", "FINAL REVIEW 按需触发",
     "FINAL REVIEW 改为按需触发：用户/ChatGPT 明确要求、核心架构重大变化、安全/隐私/"
     "权限/数据完整性重大风险、关键业务链路重大技术风险、或实质技术分歧且独立评审能"
     "显著降低风险时发起；普通开发、常规缺陷修复、普通 UI 修改、常规重构与性能优化、"
     "普通测试失败修复、以及仅因任务准备结束/PARTIAL/规模较大都不触发；不存在每任务"
     "必须 SOL PASS 的强制门禁，也不通过 Stop Hook、自动提醒或其他隐式机制重建门禁；"
     "SOL CONTINUE 不是工程停止命令，BLOCKED 只作用于实际受影响事项并由 ZCode 核实，"
     "未受影响且已授权的工作继续推进"),
    ("V113-03", "CONSULT 输出契约按类型动态化",
     "CONSULT 输出要求按问题类型动态化（根因分析/方案选择/架构问题/安全问题/简单问题），"
     "只在确实需要比较方案时才要求多个备选；提示词与实际输出校验逻辑同步修改并有正负"
     "测试；保留明确问题必填、事实/推断/未知区分、根因不确定时说明缺失证据、可执行"
     "下一步、视觉问题真实像素、请求指纹与重复调用去重、不制作大型材料包、调用失败"
     "不停止其他授权工作"),
    ("V113-04", "历史合同与版本兼容",
     "原始 C1–C10 合同、编号、顺序、正文与 CONTRACT-SHA256 逐字保留；历史 SOL 调用"
     "记录、原始回复与裁定不被修改且仍可通过 verify 复算；C1–C10 不再作为未来任务的"
     "默认评审条件；V11.3.0 使用独立编号 V113-01–V113-06 的版本化验收合同，新旧合同"
     "分别管理与校验；保留 `--criteria original` 的历史兼容语义，新任务使用当前任务"
     "实际定义的完成条件"),
    ("V113-05", "核心证据安全能力",
     "保留候选 SHA-256 绑定、评审前后重采集、候选漂移使裁定失效、强制条件逐项核验、"
     "原始 SOL 回复与 SHA-256 留存、requested_model/actual_model/fallback 核验、"
     "指定主模型身份验证、兜底结果不得冒充真实 PASS、无效 PASS 单向降级、verify "
     "重新核对原始记录、请求指纹去重、用户操作授权与 SOL 审查结论分离；FINAL REVIEW "
     "仍严格绑定具体候选、范围、条件与证据"),
    ("V113-06", "版本、测试与文档统一",
     "所有当前版本信息统一到 11.3.0（SKILL/AGENTS/脚本/参考协议/分发清单/测试元数据），"
     "修复 AGENTS.md 旧版本漂移；更新文档地图与变更记录，历史文档只读保留；全量测试"
     "通过并覆盖 Python 3.10 与 3.12、compileall、新增行为的正向与负向测试、旧合同"
     "历史兼容、普通任务不自动触发 REVIEW、明确要求与高风险场景正确触发、CONSULT "
     "不构成执行门禁、BLOCKED 不冻结无关工作、候选绑定与防伪机制不退化；运行时经"
     "官方同步机制下发并逐文件 SHA-256 核验"),
)
V113_CONDITION_IDS = tuple(item[0] for item in V113_CONDITIONS)
V113_CONDITION_TITLES = {cid: title for cid, title, _t in V113_CONDITIONS}
V113_CONDITION_TEXTS = {cid: text for cid, _t, text in V113_CONDITIONS}
V113_CONDITIONS_SHA256 = hashlib.sha256(
    _canonical_text([[cid, text] for cid, _t, text in V113_CONDITIONS]
                    ).encode("utf-8")).hexdigest()
CONTRACTS = {
    CONTRACT_MODE: {"ids": ORIGINAL_CONDITION_IDS,
                    "titles": ORIGINAL_CONDITION_TITLES,
                    "texts": ORIGINAL_CONDITION_TEXTS,
                    "sha256": ORIGINAL_CONDITIONS_SHA256},
    RELEASE_CONTRACT_ID: {"ids": V113_CONDITION_IDS,
                          "titles": V113_CONDITION_TITLES,
                          "texts": V113_CONDITION_TEXTS,
                          "sha256": V113_CONDITIONS_SHA256},
}
CONTRACT_MODES = tuple(CONTRACTS)
def contract_by_name(name: str) -> dict:
    """按名字取保留合同；未知名字失败关闭。"""
    key = str(name or "").strip().lower()
    if key not in CONTRACTS:
        raise CognitionUsageError(
            "criteria_contract_unknown",
            f"未知保留合同 {name!r}；只接受 " + " / ".join(CONTRACT_MODES) + "。")
    return {"name": key, **CONTRACTS[key]}
def original_criteria() -> list[dict]:
    """原始合同的调用清单；status 由调用方按现场事实另行填写，不在合同里预填。"""
    return [{"id": cid, "text": text} for cid, _t, text in ORIGINAL_CONDITIONS]
def release_criteria() -> list[dict]:
    """V11.3.0 版本化合同的调用清单（与 C1–C10 分离，不替代历史合同）。"""
    return [{"id": cid, "text": text} for cid, _t, text in V113_CONDITIONS]
def _contract_text(value: object) -> str:
    """合同文本比较口径：折叠空白，避免换行/缩进差异被当成改写，但词句必须一致。"""
    return " ".join(str(value or "").split())
def criteria_contract_problems(criteria: list[dict] | None) -> list[str]:
    """条件清单与保留合同（C1–C10 / V113-xx）的差异；空列表表示一致或未用保留编号。

    保留编号：任何传入清单只要使用某个合同中的任一编号，就必须整体、按原顺序、
    逐字使用该合同文本。不同合同的编号不得混用。这样历史上把 C9 改写成事故叙述、
    把 C10 提前标成完成，或把 V113 条件改写成摘要，都会在发送前被拒绝。
    """
    rows = [item for item in criteria or [] if isinstance(item, dict)]
    ids = [str(item.get("id") or "").strip().upper() for item in rows]
    matched = [name for name, contract in CONTRACTS.items()
               if any(cid in contract["texts"] for cid in ids)]
    if not matched:
        return []
    if len(matched) > 1:
        return ["contract-mixed-contracts"]
    contract = CONTRACTS[matched[0]]
    problems: list[str] = []
    if not all(cid in contract["texts"] for cid in ids):
        problems.append("contract-mixed-ids")
    if ids != list(contract["ids"]):
        problems.append("contract-id-set-mismatch")
    for row, cid in zip(rows, ids):
        want = contract["texts"].get(cid)
        if want is None:
            continue
        got = _contract_text(row.get("text") or row.get("description"))
        if got != _contract_text(want):
            problems.append(f"contract-text-drift:{cid}")
    return problems
def validate_contract_criteria(criteria: list[dict] | None) -> list[dict]:
    """contract 模式发送前的硬校验：不一致直接拒绝，不发送请求。"""
    problems = criteria_contract_problems(criteria)
    if problems:
        raise CognitionUsageError(
            "criteria_contract_mismatch",
            "条件清单与保留合同不一致（" + ", ".join(problems) + "）：C1–C10 与 "
            "V113-xx 是保留编号，只能整体按原顺序使用对应合同正文（`--criteria "
            "original` / `--criteria v113`），不得混用；不得改写、缩写、重排，也不得"
            "用历史事件替换某个条件。未发送请求。")
    return list(criteria or [])
def apply_criteria_ownership(result: dict, requested: list[dict] | None, *,
                             identity_valid: bool | None = None,
                             candidate_echo_ok: bool | None = None,
                             candidate_drift: bool = False,
                             fallback_used: bool | None = None) -> dict:
    """按条件归属覆盖模型自报状态，使评审时不可得的条件由有权方裁定。

    - `tool`：评审身份/候选绑定只能由工具在调用期核销。身份有效且无漂移记 met，
      候选回显不一致或调用期间漂移记 not_met，其余记 unverified。模型状态保留在
      `model_status`，但不再参与裁定。
    - `executor`：调用方持有原始事实，以调用方状态与依据为准；模型状态仅留痕。
    - `model`（默认）：保留模型判断，行为与历史一致。

    条件问题清单在覆盖后重算：工具/调用方补上的依据参与“无依据”检查，模型漏项、
    重复与清单外 id 仍照常拒绝。
    """
    rows = [item for item in requested or [] if isinstance(item, dict)]
    by_id = {str(item.get("id") or "").casefold(): item for item in rows}
    reconciled: list[dict] = []
    for row in result.get("criteria") or []:
        if not isinstance(row, dict):
            continue
        source = by_id.get(str(row.get("id") or "").casefold(), {})
        owner = str(source.get("owner") or "model").strip().lower()
        check = str(source.get("check") or "").strip().lower()
        new = dict(row)
        new["owner"] = owner
        if owner == "executor":
            declared = str(source.get("status") or "").strip().lower()
            new["model_status"] = row.get("status")
            new["status"] = (declared if declared in CRITERION_STATUSES
                             else "unverified")
            # 调用方事实不能由模型补写：模型行里的 evidence 可能是它编造的依据。
            # 只有调用方原始依据可以充当 executor 证据；模型依据另存留痕，不参与
            # 裁定，避免「执行者声明 met + 模型代写依据」造出可追溯性假象。
            model_evidence = str(row.get("evidence") or "").strip()
            if model_evidence:
                new["model_evidence"] = model_evidence
            if source.get("evidence"):
                new["evidence"] = str(source["evidence"])
            else:
                new["evidence"] = ""
            # 防御性收紧：即使条件清单绕过了发送前校验，调用方声明 met 却没有
            # 原始依据时也不能算 met（不能拿未证实状态换取 pass）。
            if new["status"] == "met" and not new["evidence"]:
                new["status"] = "unverified"
        elif owner == "tool":
            new["model_status"] = row.get("status")
            if check:
                new["check"] = check
            if check == "review_identity":
                ok = bool(identity_valid) and not candidate_drift
                new["status"] = "met" if ok else "unverified"
                if not ok:
                    # 保留旧文案，历史记录重放逐项比对不因新语义漂移。
                    evidence_text = (
                        "tool-attested: 主模型身份无效、发生兜底或调用期间现场漂移")
                elif fallback_used:
                    evidence_text = (
                        "tool-attested: authorized fallback model identity verified")
                else:
                    evidence_text = (
                        "tool-attested: requested_model==actual_model, fallback=false")
                new["evidence"] = evidence_text
            elif check == "candidate_binding":
                ok = bool(candidate_echo_ok) and not candidate_drift
                new["status"] = "met" if ok else "not_met"
                new["evidence"] = (
                    "tool-attested: 回复候选回显与请求候选一致"
                    if ok else
                    "tool-attested: 候选回显不符或调用期间候选漂移")
            else:
                new["status"] = "unverified"
                new["evidence"] = "tool-attested: 未实现的检查项"
        reconciled.append(new)
    result["criteria"] = reconciled
    result["criteria_problems"] = _criteria_problems(
        reconciled, [str(item.get("id") or "") for item in rows],
        evidence_exempt_ids={str(item.get("id") or "").casefold()
                             for item in rows
                             if str(item.get("owner") or "").lower()
                             in ("tool", "executor")})
    return result
