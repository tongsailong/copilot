#!/usr/bin/env python3
"""复核效率策略：风险准入、Finding 台账、停止条件与重入判断。

本模块只做纯计算，不读写任务状态、不调用模型、不访问网络。治理层在
`governance.py` 中负责加锁、持久化与门禁；`native_agent.py` 只用它生成
派发前的准入/停止建议。所有判断都必须能从状态里的真实记录重算，不接受
复核方或调用方自述作为唯一证据。

设计约束
--------
* 一次完整复核 + 必要的定向复验：只有出现实质触发因素才允许重新完整复核。
* Finding 使用稳定 ID 与 `open → fixed → verified → closed` 生命周期；同一
  根因换一种说法仍是同一条，已关闭问题没有新证据不得重复登记为新问题。
* 停止条件是状态事实：PASS 的目标/代码范围与当前一致时，不因 Reviewer 还能
  提出建议而重开；minor/info 不阻断，也不触发复核。
* 纯文档/格式调整不需要独立复核；高风险任务在 CONSULT 建议里体现，REVIEW 只在
  用户明确要求时执行（两者都是 advisory，不是收口门禁）。
"""
from __future__ import annotations

import difflib
import hashlib
import os
import re

from lib_common import canonical_json

LEDGER_SCHEMA = "copilot-finding-ledger/v1"
COMPLEXITY_SCHEMA = "copilot-task-complexity/v2"
COGNITION_ADVICE_SCHEMA = "copilot-cognition-advice/v4"

# Finding 来源（v9.22）：只记录可证的发现来源，不从历史推断。旧条目没有该
# 字段，读取时按 unknown 展示；`discovered_by` / `recorded_by` / `fixed_by`
# 分开记录，避免把“复核报告了问题”当成“复核修复了问题”。
FINDING_SOURCES = ("user", "zcode", "copilot_sol", "tool", "external", "unknown")
FINDING_SOURCE_ALIASES = {
    "user": "user",
    "human": "user",
    "zcode": "zcode",
    "agent": "zcode",
    "sol": "copilot_sol",
    "copilot": "copilot_sol",
    "copilot_sol": "copilot_sol",
    "cognition": "copilot_sol",
    "review": "copilot_sol",
    "tool": "tool",
    "test": "tool",
    "tests": "tool",
    "external": "external",
    "unknown": "unknown",
    "": "unknown",
}


def normalize_finding_source(value: object) -> str:
    """把来源声明规范化为六类之一；无法识别的一律 unknown（不猜）。"""
    return FINDING_SOURCE_ALIASES.get(_text(value).lower(), "unknown")


def finding_source(item: dict) -> str:
    """读取来源；缺失字段的历史条目返回 unknown，不写状态。"""
    return normalize_finding_source((item or {}).get("source"))


def finding_attribution(item: dict) -> dict:
    """来源三元视图：发现者 / 登记者 / 修复者。

    历史条目缺失字段一律读取为 unknown，**不回填**：没有可复核的原始声明时，
    既不猜成 zcode，也不猜成 copilot_sol。
    """
    item = item or {}
    source = finding_source(item)
    discovered = item.get("discovered_by")
    if not isinstance(discovered, dict) or not _text(discovered.get("actor")):
        discovered = {"actor": source, "detail": ""}
    else:
        discovered = {
            "actor": normalize_finding_source(discovered.get("actor")),
            "detail": _text(discovered.get("detail")),
        }
    return {
        "source": source,
        "discovered_by": discovered,
        "recorded_by": _text(item.get("recorded_by")) or "unknown",
        "fixed_by": _text(item.get("fixed_by")) or "unknown",
        "fixed_by_source": (_text(item.get("fixed_by_source"))
                            or ("legacy" if "fixed_by" not in item else "")),
    }


def declare_finding_source(state: dict, finding_id: str, source: str, *,
                           detail: str = "", by: str = "",
                           note: str = "", at: str = "") -> dict:
    """显式登记来源：唯一允许把 unknown 升级为可证来源的入口。

    只改发现者/来源，不改状态与严重度；每次声明都写入 `source_history`
    （含原值），因此“后来补充的归因”与“首次可证来源”可区分。登记者固定为
    执行声明的 actor（`by`），不是被声明的来源。
    """
    item = get_item(state, finding_id)
    if item is None:
        raise ReviewPolicyError(f"finding 台账中没有 {finding_id!r}。")
    normalized = normalize_finding_source(source)
    if normalized == "unknown":
        raise ReviewPolicyError(
            "来源声明必须是 user/zcode/copilot_sol/tool/external 之一；"
            "unknown 不是可声明来源（无法确认时保持缺省）。")
    actor = _text(by) or "zcode"
    stamp = at or _now()
    previous = finding_source(item)
    item["source"] = normalized
    item["discovered_by"] = {"actor": normalized,
                             "detail": _text(detail)[:200]}
    if not _text(item.get("recorded_by")):
        item["recorded_by"] = actor
    item.setdefault("source_history", []).append({
        "source": normalized,
        "previous": previous,
        "at": stamp,
        "review_sha256": "",
        "note": _text(note)[:500] or "declared by " + actor,
    })
    return item


# 任务认知复杂度只使用状态里已有的确定性事实：不引入第二个模型，也不引入
# 评分模型。每个信号都对应一条可复核的现场证据；0 个信号即低复杂度。
COMPLEXITY_SIGNALS = {
    "risk-high": "高风险或不可逆影响",
    "declared-trigger": "声明了架构/安全/数据链路类风险",
    "multi-module": "证据跨越多个模块或目录",
    "multi-action": "工作项数量明显超过普通局部修改",
    "interdependent": "多个工作项相互依赖",
    "replan-history": "曾出现方案失败并重新规划",
    "reopened": "任务曾重开",
    "user-request": "用户明确要求认知判断或独立复核",
    "high-impact-scope": "目标或合同涉及治理/架构/协作规则等高影响范围（与任务类型无关）",
}
# ── 任务认知分级（v9.12）──────────────────────────────────────────────
# T0–T3 是“认知价值等级”，不是工程风险等级，也不是门禁：
#   T0 单步、明确、机械、低影响且没有实质方案取舍 → 0 次调用
#   T1 存在实质问题分析、多步骤判断或一定决策不确定性 → A（启动 CONSULT）
#   T2 多方案取舍、跨模块、重要功能设计或重要技术决策 → A + B + E
#   T3 产品方向、项目规则、治理体系、系统架构、安全、数据完整性等重大影响
#      → A + B + E（与 T2 同一窗口集合，等级用于归因与统计）
# 等级只由可复核的状态事实计算；文件类型、工作项数量与默认 risk=medium
# 都不能单独把任务降为 T0。
TIERS = ("T0", "T1", "T2", "T3")
TIER_WINDOWS = {
    "T0": (),
    "T1": ("A",),
    "T2": ("A", "B", "E"),
    "T3": ("A", "B", "E"),
}
# 任务类型本身表示高影响范围（治理/架构/数据/产品方向/发布）。
HIGH_STAKES_TASK_KINDS = ("governance", "architecture", "data-infra",
                          "product-design", "release")
# 声明的触发因素属于高影响类别时，判定为 T3（安全/权限/数据完整性/生产等）。
HIGH_STAKES_TRIGGERS = ("security", "permissions", "data-integrity",
                        "production", "release", "global-execution",
                        "architecture")

# 任务类型不是“复杂度信号”，而是默认路由前提：非简单类型始终进入认知
# 流程（至少一次 CONSULT），简单类型只有出现真实升级信号才进入。这样默认
# standard 任务不会仅凭类型被抬到 high，也不会默认跳过复杂任务。

# ── 高影响范围（v9.11）──────────────────────────────────────────────────
# 认知价值不能只看任务类型或文件类型：以文档为载体的规则/治理/架构评审同样
# 可能改变跨模块行为、权限边界或长期协作规则。这里按**合同文字**做确定性识别：
# 命中一个强短语，或命中两个不同维度的词表，就算 1 个复杂度信号（中等价值）。
# 它只提升“值得做一次启动判断”的概率，不判断方案对错、不跳过调查，也不构成门禁。
HIGH_IMPACT_SCOPE_GROUPS = {
    "治理": ("治理", "规则", "规范", "政策", "策略", "流程", "权限", "合规",
             "标准", "制度", "governance", "policy", "rules"),
    "架构": ("架构", "边界", "调用链", "跨模块", "跨项目", "协议", "接口契约",
             "调度", "全局", "基础设施", "框架", "architecture", "protocol"),
    "协作": ("角色", "协作", "门禁", "质量门", "认知", "评审", "交接",
             "agents.md", "skill", "review"),
}
# 强短语单独命中即可：它们表示“这次改动会影响其他任务/其他角色/长期规则”。
HIGH_IMPACT_SCOPE_PHRASES = (
    "全局规则", "规则评审", "规则优化", "规则体系", "架构评审", "技术选型",
    "角色边界", "权限模型", "安全策略", "治理升级", "接口契约", "跨项目架构",
    "跨模块", "质量门禁", "调度策略", "协作规则", "全局配置", "认知调度",
)

# 只有“升级型”信号才算认知对象发生实质变化、允许第二次调用。结构型信号
# （工作项数量、依赖、目录、声明的触发因素）只用于判断复杂度：开发过程中证据
# 目录或计划条目增加不代表需要重新判断；范围变化走合同修订（合同指纹变化即
# 旧结论不再覆盖）。
COGNITION_ESCALATION_SIGNALS = ("risk-high", "replan-history", "reopened")

# ── 评审优化强制认知（v9.17）──────────────────────────────────────────────
# 明确的“评审优化”任务与普通任务不同：用户要的就是一次独立评审并据此优化。
# 这类任务无论在哪个认知等级（含 T0），都至少要有一次**真实主模型**答复的
# CONSULT/PLAN；Astra 兜底可以给出有用建议，但不能抵扣这次要求（降级必须被
# 如实标记，不得冒充真实 SOL 评审）。它仍然是 advisory：不进入 Finding 台账、
# 不改变 G1–G3、不形成正式裁决；正式 REVIEW 的准入与 fail-closed 契约不变。
REVIEW_OPTIMIZATION_SCHEMA = "copilot-review-optimization/v1"
# 机制名称：讨论、设计、修复或介绍这个机制时一定会原样出现，因此它们本身**不能**
# 作为“用户要求执行一次评审”的证据（v9.17.1 修复：此前裸短语命中会把“实现评审
# 优化功能/更新相关文档”误判成付费评审）。识别前先中性化（替换为空白）再判断。
REVIEW_OPT_MECHANISM_TERMS = (
    "评审优化", "审查优化", "评审改进", "优化评审", "代码评审优化",
    "架构评审优化", "方案评审优化", "规则评审优化", "认知能力升级",
    "治理策略升级", "治理能力升级",
    "review-opt", "review_opt", "review optimization", "review optimisation",
    "review improvement", "optimize review", "optimise review",
)
# 执行式组合：用户明确要求“先评审、再据此优化”，这才是真正的评审优化任务。
REVIEW_OPT_EXECUTIONAL_PHRASES = (
    "评审并优化", "评审后优化", "评审之后再优化", "审查并优化", "审查后优化",
    "评审且优化", "review and optimize", "review then optimize",
    "review and optimise", "review & optimize",
)
# 复合动作短语：单独出现时既可能是机制名（“评审优化能力/机制/系统”），也可能是
# “评审并优化”的动作请求（“帮我评审优化一下当前代码”）。机制名已先中性化，这里
# 只补动作用法：不在名词组合里、前面不紧邻机制开发语、且附近有被评审对象或请求语气。
REVIEW_OPT_COMPOUND_ACTIONS = ("评审优化", "审查优化", "评审改进")
# 评审动作（中英）＋ 被评审对象/请求语气：只有动作词与对象或请求语气出现在彼此
# 附近才判为“要求执行评审”；单独提及“评审”二字不算。
REVIEW_ACTION_VERBS_ZH = ("评审", "审查", "审阅", "审核", "检视", "检查")
REVIEW_ACTION_VERB_PATTERN = re.compile(r"\breview(?:s|ed|ing)?\b")
REVIEW_OBJECT_TERMS = (
    "代码", "源码", "架构", "实现", "方案", "设计", "系统", "变更", "改动",
    "补丁", "接口", "模块", "逻辑", "正确性", "性能", "安全性", "安全风险",
    "风险", "质量", "缺陷", "问题", "文档", "配置", "机制", "流程", "规则",
    "边界", "设计", "code", "source", "architecture", "implementation",
    "design", "system", "change", "changes", "patch", "diff", "logic",
    "correctness", "performance", "security", "risk", "quality", "bug", "bugs",
    "configuration", "config", "boundary", "boundaries", "pull request", "pr",
)
REVIEW_REQUEST_TERMS = (
    "请", "帮我", "麻烦", "一次", "一下", "一遍", "进行", "做次", "全面",
    "彻底", "轻量", "完整", "仔细", "认真", "尽", "please", "do a", "perform a",
)
# ASCII 对象词按词边界匹配：`pr` 不能命中 `provider`，`code` 不能命中 `ZCode`。
_ASCII_OBJECT_RE = {
    term: re.compile(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])")
    for term in REVIEW_OBJECT_TERMS if term.isascii()
}
# 请求语气词会被名词/副词吞掉：“完整性”“尽快/尽量/尽管”不是请求语气
# （2026-12-02 评审：此前“Skill 完整性检查”被当成“检查·请求”）。
REVIEW_REQUEST_FALSE_SUFFIXES = {"完整": ("性",), "尽": ("快", "量", "管")}
# 流程步骤语境：动作词紧前是这些词时，描述的是提交/发布流程里的一步，不是要求
# Copilot 做一次评审（“提交前审查完整 staged diff”“提交审核”）。
REVIEW_STEP_PREFIXES = (
    "提交前", "提交时", "推送前", "推送时", "发布前", "发布时", "合并前",
    "暂存前", "上线前", "打包前", "安装前", "执行前", "提交", "上传",
)
# 名词化左邻：“完整性检查/一致性审查/安全性检查”是名词短语，不是动作请求。
REVIEW_NOMINAL_LEFT = ("性",)
# 通用动词（检查/审核/检视）与普通工程步骤几乎无法区分，只有明确请求语气才判为
# 评审请求；强动作词（评审/审查/审阅）仍可用“对象”证据。
REVIEW_GENERIC_VERBS = ("审核", "检视", "检查")
# 机制开发/讨论语：动作词前紧邻这些词时是“实现/介绍/讨论这个机制”，不是请求。
REVIEW_META_PREFIXES_ZH = (
    "实现", "修复", "开发", "设计", "介绍", "讨论", "更新", "说明", "编写",
    "记录", "配置", "接入", "部署", "移除", "删除", "重构", "升级", "增强",
    "新增", "添加", "描述", "解释", "如何", "怎么", "为什么", "计划",
)
REVIEW_META_PREFIXES_EN = (
    "implement", "fix", "update", "design", "introduce", "discuss", "document",
    "describe", "explain", "how to", "plan to", "add ", "remove",
)
# 动作词紧后跟这些词时是“评审流程/评审机制”这类名词组合，不是一次评审动作。
REVIEW_NAME_SUFFIXES = (
    "流程", "机制", "规则", "策略", "标准", "能力", "功能", "系统", "文档",
    "入口", "钩子", "配置", "调度", "指标", "统计", "结论", "意见", "报告",
)
REVIEW_PREFIX_WINDOW = 12
# 机制开发语只在动作词紧邻（≤2 字间隔）时才算：“实现评审/实现代码评审”是实现
# 机制，“对这份实现做一次评审”里的“实现”是被评审对象，必须放行。
REVIEW_META_WINDOW_ZH = 2
REVIEW_META_WINDOW_EN = 14
REVIEW_SUFFIX_WINDOW = 32
# 引用/转述语境：被中文引号括起、且引导词表明“这是在引用/转述/举例”的一段
# 评审请求，不是本轮要求执行的评审。开发“评审优化机制”时用户常常整段引用一段
# 评审请求（例如作为验收输入示例），若不剥离就会误判成付费评审任务。只在引导词
# 明确是引用/示例/回顾时剥离；用户直接说“请评审…”（引号内没有引导语或整句就是
# 引号内容）仍按真实请求处理。
REVIEW_REFERENCE_FRAMES = (
    "引用", "参考", "例如", "示例", "比如", "原文", "转述", "消息",
    "上一条", "上轮", "上一轮", "回顾", "历史", "之前", "会议纪要",
    "提到", "说道", "写道", "说明是", "内容是", "原文为",
)
REVIEW_QUOTE_PAIRS = (("“", "”"), ("「", "」"), ("『", "』"))
REVIEW_REFERENCE_PREFIX_CHARS = 10


def call_is_primary(record: dict) -> bool:
    """这次认知调用是否由**请求的主模型**真实答复（不是兜底接管）。

    “真实主模型答复”＝已完成、未使用兜底、且请求模型与实际产出模型一致。
    它刻意不写死具体模型名：默认部署下主模型就是 SOL，因此这同时等价于
    “真实 SOL 答复”；显式选择 Astra 时主模型即 Astra，也不存在反向兜底。
    降级（fallback_used 或请求/实际模型不一致）一律不算主模型答复。
    """
    if not isinstance(record, dict):
        return False
    if _text(record.get("status")).lower() not in ("", "completed"):
        return False
    if record.get("fallback_used"):
        return False
    requested = _text(record.get("requested_model"))
    actual = _text(record.get("actual_model"))
    # 身份必须完整且一致：缺字段（v9.14 及更早的历史记录）无法证明是谁答的，
    # 与 cognition_call.reuse_identity_problem 的严格口径保持一致，不放行。
    if not requested or not actual:
        return False
    return requested == actual


def _neutralize_quoted_references(text: str) -> str:
    """把“引号引用/转述”的那段评审请求换成空白，避免误判为付费评审任务。

    只处理中文引号（“”「」『』）：引导词（引用/示例/回顾/原文…）在开引号前一个
    小窗口内出现时，整段引号内容不参与评审动作判定。用户直接引用一段评审请求
    作为验收示例，不应因此触发一次真实主模型调用。
    """
    if not text or not any(text.count(open_q) for open_q, _ in REVIEW_QUOTE_PAIRS):
        return text
    chars = list(text)
    for open_q, close_q in REVIEW_QUOTE_PAIRS:
        start = 0
        while True:
            at = text.find(open_q, start)
            if at < 0:
                break
            end = text.find(close_q, at + 1)
            if end < 0:
                break
            start = end + 1
            frame = text[max(0, at - REVIEW_REFERENCE_PREFIX_CHARS):at]
            if not any(term in frame for term in REVIEW_REFERENCE_FRAMES):
                continue
            for index in range(at, end + 1):
                chars[index] = " "
    return "".join(chars)


def _object_hit(text: str) -> str:
    """返回命中的被评审对象词；ASCII 词按词边界匹配。

    裸子串匹配会把 `pr` 命中 `provider`、把 `code` 命中 `ZCode`（2026-12-02 评审
    发现的真实误报），因此 ASCII 对象词要求前后不是字母/数字；中文词仍按子串。
    """
    if not text:
        return ""
    for term in REVIEW_OBJECT_TERMS:
        if term.isascii():
            if _ASCII_OBJECT_RE[term].search(text):
                return term
        elif term in text:
            return term
    return ""


def _name_suffix_phrase(text: str, end: int) -> bool:
    """动作词紧跟的是“评审系统/评审机制”这类名词组合，而不是一次评审动作。

    只看紧后两个字会误杀“请评审系统架构”：“系统”本身既在名词组合表里，又是常见
    被评审对象（2026-12-02 评审发现的漏判）。因此名词组合后面若紧接另一个对象词
    （“系统架构”“配置变更”“文档质量”），按对象短语处理，不当作机制名。
    """
    if text[end:end + 2] not in REVIEW_NAME_SUFFIXES:
        return False
    rest = text[end + 2:end + 2 + REVIEW_SUFFIX_WINDOW]
    # “评审流程的设计/评审机制的说明”是名词短语（“的/之”后接中心语），不是动作。
    if rest[:1] in ("的", "之"):
        return True
    # “评审流程和优化方案”是并列名词短语：连词后面接的仍是同一个名词列表。
    if rest[:1] in ("和", "与", "及", "、", "，", ","):
        return True
    return not _object_hit(rest)


def _request_tone(prefix: str) -> bool:
    """动作词前窗口里是否有真正的请求语气（排除“完整性/尽快”这类假阳性）。"""
    for term in REVIEW_REQUEST_TERMS:
        start = 0
        while True:
            at = prefix.find(term, start)
            if at < 0:
                break
            start = at + len(term)
            blocked = REVIEW_REQUEST_FALSE_SUFFIXES.get(term)
            after = prefix[at + len(term):at + len(term) + 1]
            if blocked and after in blocked:
                continue
            return True
    return False


def _review_action_evidence(text: str) -> tuple[bool, str]:
    """判断（已中性化的）用户原话是否有“要求执行一次评审”的语义证据。

    只做**确定性结构判断**，不做关键词计数：评审动作词必须与“被评审对象”或
    “请求语气”出现在彼此附近的窗口内，且不能是“实现/介绍/更新评审机制”这类
    名词组合。返回 (是否命中, 可复核的证据串)。
    """
    if not text:
        return False, ""
    for verb in REVIEW_ACTION_VERBS_ZH:
        start = 0
        while True:
            at = text.find(verb, start)
            if at < 0:
                break
            start = at + len(verb)
            end = at + len(verb)
            prefix = text[max(0, at - REVIEW_PREFIX_WINDOW):at]
            meta_prefix = text[max(0, at - REVIEW_META_WINDOW_ZH):at]
            if any(meta in meta_prefix for meta in REVIEW_META_PREFIXES_ZH):
                continue
            suffix = text[end:end + REVIEW_SUFFIX_WINDOW]
            before = text[max(0, at - REVIEW_SUFFIX_WINDOW):at]
            request = _request_tone(prefix)
            # 名词组合（评审机制/评审报告）不是动作；“请评审系统架构”这类明确请求
            # 语气优先，避免把对象短语当成机制名。
            if _name_suffix_phrase(text, end) and not request:
                continue
            # 流程步骤（提交前审查 diff）、名词化左邻（完整性检查）、引用已完成
            # 动作（评审后完成的改动）都不是“要求 Copilot 做一次评审”。
            if any(prefix.endswith(step) for step in REVIEW_STEP_PREFIXES):
                continue
            if text[max(0, at - 1):at] in REVIEW_NOMINAL_LEFT:
                continue
            if suffix[:1] in ("后", "的") and not request:
                continue
            if verb in REVIEW_GENERIC_VERBS:
                # 通用动词只认明确请求语气；普通“检查/审核”属工程步骤。
                if request:
                    return True, f"{verb}·请求"
                continue
            if _object_hit(suffix) or _object_hit(before):
                return True, f"{verb}·对象"
            if request:
                return True, f"{verb}·请求"
    for match in REVIEW_ACTION_VERB_PATTERN.finditer(text):
        at, end = match.start(), match.end()
        prefix = text[max(0, at - REVIEW_PREFIX_WINDOW * 2):at]
        meta_prefix = text[max(0, at - REVIEW_META_WINDOW_EN):at]
        if any(meta in meta_prefix for meta in REVIEW_META_PREFIXES_EN):
            continue
        before = text[max(0, at - REVIEW_SUFFIX_WINDOW):at]
        suffix = text[end:end + REVIEW_SUFFIX_WINDOW]
        if _object_hit(suffix) or _object_hit(before):
            return True, f"{match.group(0)}·object"
        if _request_tone(prefix):
            return True, f"{match.group(0)}·request"
    return False, ""


def _compound_action_evidence(text: str) -> tuple[bool, str]:
    """判断“评审优化”这类复合短语是在**做动作**还是在**指机制**。

    机制名中性化会把“评审优化”整段抹掉，从而漏掉“帮我评审优化一下当前代码”这种
    真正的动作请求。这里只补动作侧的结构证据：短语后面紧跟名词组合（功能/机制/
    能力/…）或前面紧邻机制开发语（实现/介绍/更新/…）时仍是机制名；否则，附近出现
    被评审对象或请求语气即判为“要求评审并优化”。与 `_review_action_evidence` 使用
    同一组窗口与词表，不引入第二套口径。
    """
    for phrase in REVIEW_OPT_COMPOUND_ACTIONS:
        start = 0
        while True:
            at = text.find(phrase, start)
            if at < 0:
                break
            start = at + len(phrase)
            end = at + len(phrase)
            if _name_suffix_phrase(text, end):
                continue
            meta_prefix = text[max(0, at - REVIEW_META_WINDOW_ZH):at]
            if any(meta in meta_prefix for meta in REVIEW_META_PREFIXES_ZH):
                continue
            # “的/之”紧前是名词性短语（“我们的评审优化方案”），不是动作请求。
            if text[max(0, at - 1):at] in ("的", "之"):
                continue
            prefix = text[max(0, at - REVIEW_PREFIX_WINDOW):at]
            suffix = text[end:end + REVIEW_SUFFIX_WINDOW]
            # 对象证据只看短语之后：避免把“实现 Copilot 评审优化…”里的机制开发语
            # “实现”误当成被评审对象。
            if _object_hit(suffix):
                return True, f"{phrase}·对象"
            if _request_tone(prefix) or _request_tone(suffix):
                return True, f"{phrase}·请求"
    return False, ""


# ── 调用授权识别（v9.30.1）──────────────────────────────────────────────
# 识别是“需求判断”，授权是“是否允许真的发起一次 Provider 请求”。两者必须分开：
# 用户原话里出现 REVIEW/评审 只说明他在谈评审，**不说明他允许一次付费调用**。
# v9.30.0 的真实故障正是把“不授权：…新增 SOL PLAN/CONSULT/REVIEW…”识别成
# `review·object`（动作词是清单里的模式名，对象词是后面的“配置”），随后又把它
# 当成调用许可，自动发起了一次 CONSULT。
#
# 这里只做确定性结构判断：按子句切分 → 看“否定语在被否定动作之前”还是“明确请求/
# 授权语” → 支持“除…外”的例外。没有明确请求也没有明确禁止时返回 `unknown`：
# **自动调度在 unknown 下不得发起调用**（失败关闭），手动调用由操作者显式发起。
CALL_AUTHORIZATION_SCHEMA = "copilot-cognition-authorization/v1"
CALL_MODES = ("REVIEW", "CONSULT", "PLAN")
# 子句分隔：句号/分号/叹问号/换行/逗号。冒号与顿号**不是**分隔符——
# “不授权：A、B、新增 SOL PLAN/CONSULT/REVIEW”是一个否定范围，按冒号拆开会把
# 否定语与它的宾语分开，反而制造误判。
_CALL_CLAUSE_SPLIT = re.compile(r"[。；;！!？?\n，,]")
# 否定/禁止/取消语。只在与调用相关动作同子句、且位于该动作之前时才生效。
# 后置总括禁令：动作词之后出现“均/都/一律/全部/皆 + 不授权/禁止/不允许”。
_POST_NEGATION_RE = re.compile(
    r"(调用|review|consult|plan|评审|审查|审阅|审核|检视|复核|咨询|规划|认知)[^，,；;。\n]{0,10}"
    r"(均|都|一律|全部|皆)[^，,；;。\n]{0,3}"
    r"(不授权|未授权|不允许|禁止|严禁|不得|no\s+authorization)")

CALL_NEGATORS = (
    "不授权", "未授权", "没有授权", "禁止", "严禁", "不得", "不允许", "不许",
    "请勿", "切勿", "勿", "不要", "不用", "不能", "无需", "不必", "不新增",
    "不重复", "不再", "不做", "不发起", "不调用", "停止", "避免", "免于",
    "don't", "do not", "must not", "not authorized", "no new", "no additional",
    "forbid", "without", "never",
)
# 与“模型调用”有关的动作/对象词：否定语只有和它们同子句才算禁止调用。
CALL_ACTION_TERMS = (
    "review", "consult", "plan", "sol", "评审", "审查", "审阅", "审核",
    "检视", "复核", "模型调用", "调用模型", "外部模型", "认知", "cognition",
    # 裸“调用”也算调用对象：否则“不新增调用”“不要发起调用”这类明语禁令
    # 找不到被否定对象，反而让同句前半的提及变成授权。
    "调用",
)
CALL_MODE_TERMS = {
    "REVIEW": ("review", "评审", "审查", "审阅", "审核", "检视", "复核"),
    "CONSULT": ("consult", "咨询", "认知咨询", "认知判断"),
    "PLAN": ("plan", "方案规划", "规划"),
}
# “除这一次正式 REVIEW 外 / except for the review” → 该模式不受否定语约束。
_CALL_EXCEPTION_RE = re.compile(
    r"除(?:了)?([^，,；;。]{0,24}?)(?:以|之)?外"
    r"|except(?: for)?([^,;.]{0,32}?)(?:[,;.]|$)")
# 明确授权语：与模式词同子句即视为“允许该模式的一次调用”。
_CALL_AUTHORIZE_RE = re.compile(
    r"(授权|允许|准许|批准|同意|permit|allow|authori[sz]e|approve)")
# 显式写明的次数（“授权一次 REVIEW”“两次”“3 times”）。没写次数就是本次任务的
# 标准授权（不按一次消费）；写了次数就按次数消费，用尽即止。
_CALL_COUNT_RE = re.compile(
    r"(?<![第上])(\d{1,2})\s*次"
    r"|(?<![第上])([一二两三四五六七八九])\s*次"
    r"|(?<![第上])(\d{1,2})\s*times?\b"
    r"|\bonce\b|\btwice\b")
_CALL_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
                "六": 6, "七": 7, "八": 8, "九": 9}
# 授权指令的主体/副词：授权语前紧邻它们才算“用户在本轮授权”，否则是在谈论
# 授权机制（“不构成授权”“授权保护”“按当前授权执行”）。
_AUTHORIZE_SUBJECTS = ("明确", "用户", "我", "本轮", "已", "正式", "操作者",
                       "please", "i ", "we ")
# 全大写模式名（SOL/PLAN/CONSULT/REVIEW）在清单里是**名词**，不是动作词：
# `PLAN/CONSULT/REVIEW` 里的 `review` 不能被当成“要求评审”。只按词边界匹配，
# 且保留原大小写判断（识别前会 lower，因此先在原文上取位置）。
_CALL_MODE_NAME_RE = re.compile(r"(?<![A-Za-z0-9])(SOL|PLAN|CONSULT|REVIEW)(?![A-Za-z0-9])")
# 引用/回顾/讨论语境：这些词引导的子句是在**谈论**评审或一段历史结论，不是要求
# 本轮执行一次评审。只放参考框架词，不放“实现/修复”这类机制开发词——后者已由
# 机制名中性化与元前缀规则处理，放进这里会把“请实现评审后修复”这类真实执行语也
# 一并挡掉。位置判据见 `_clause_reference_frame`。
CALL_REFERENCE_FRAMES = (
    "总结", "回顾", "复述", "引用", "转述", "上文", "上一条", "上一轮", "上一版",
    "上次", "之前", "此前", "曾经", "历史", "原文", "示例", "例如", "举例",
    "讨论", "研究", "分析", "介绍", "说明", "解释", "梳理", "文档里", "文档中",
    "文档提到", "报告里", "记录中",
    "summarize", "summary of", "recap", "quote", "previous", "earlier",
    "historically", "historical", "discuss", "introduce", "explain",
    "documented", "in the docs",
)
# 明确的请求语气（比 `REVIEW_REQUEST_TERMS` 更严）：只有这些词能证明用户在
# **要求本轮执行**，而“一次/一下/进行”这类量词也可能出现在“总结一次评审”里。
CALL_MODE_REQUEST_TERMS = (
    "帮我", "麻烦", "劳驾", "please", "do a", "perform a", "run a",
)
# “请”按词判：裸子串会把“请求/申请/邀请/提请/请示”这类名词当成请求语气，
# 实测把“明确评审请求而外部调用受限”这种场景枚举判成了授权。
# 机制修改类动词把模式名当成**宾语**（“请修复 REVIEW 授权边界”“调整评审优化
# 机制”）：这是在改机制，不是在要求本轮的评审调用。授权解析与需求识别都要挡住。
_MODE_AS_OBJECT_RE = re.compile(
    r"(修复|修改|调整|实现|开发|重构|新增|删除|移除|优化|改进|设计|定义|讨论|研究|"
    r"介绍|说明|解释|梳理|整理|撰写|编写|记录|fix|modify|adjust|implement|develop|"
    r"refactor|add|remove|design|discuss|explain|introduce)"
    r"[^，,；;。\n]{0,12}(review|consult|plan|评审|审查|审阅|审核|检视|复核|咨询|规划)",
    re.IGNORECASE)


_MODE_REQUEST_RE = re.compile(
    r"(?:^|[^申提邀恳敬])请(?!求|示|假|柬|教|问)"
    r"|帮我|麻烦|劳驾|\bplease\b|\bdo a\b|\bperform a\b|\brun a\b")


def _call_clauses(text: str) -> list[str]:
    return [seg.strip() for seg in _CALL_CLAUSE_SPLIT.split(text or "")
            if seg.strip()]


def _clause_modes(clause: str) -> set[str]:
    modes: set[str] = set()
    for mode, terms in CALL_MODE_TERMS.items():
        if any(term in clause for term in terms):
            modes.add(mode)
    return modes


def _clause_exception_modes(clause: str) -> set[str]:
    modes: set[str] = set()
    for match in _CALL_EXCEPTION_RE.finditer(clause):
        span = (match.group(1) or "") + " " + (match.group(2) or "")
        modes |= _clause_modes(span)
    return modes


def _clause_negated(clause: str) -> bool:
    """否定语是否作用在**调用动作**上（只认动作之前的否定语）。

    位置判据是必要的：“评审后不要立即修改”里否定语在动作之后，约束的是修改，
    不是评审本身；“不要遗漏，请评审代码”经逗号切分后已分到不同子句。
    """
    positions = [clause.find(term) for term in CALL_ACTION_TERMS
                 if clause.find(term) >= 0]
    if not positions:
        return False
    first = min(positions)
    for negator in CALL_NEGATORS:
        at = clause.find(negator)
        while at >= 0:
            if at <= first:
                return True
            at = clause.find(negator, at + len(negator))
    # 后置总体禁令：“外部模型调用均不授权”“所有认知调用一律禁止”。只认带
    # 总括副词的写法，避免把“评审后不要立即修改”里的普通否定误当禁令。
    if _POST_NEGATION_RE.search(clause):
        return True
    return False


def _clause_reference_frame(clause: str) -> str:
    """子句是否处在“引用/回顾/讨论”框架里（返回命中的框架词，无则空串）。

    判据是位置：框架词必须出现在该子句第一次提到调用模式词**之前**，并且为该
    子句的开头或紧邻调用词之前。这样“请评审上次的改动”仍是请求（框架词在动作
    词之后），而“总结历史上一次 SOL REVIEW 的结论”是回顾，不是授权。
    """
    text = clause or ""
    mode_positions = [text.find(term) for terms in CALL_MODE_TERMS.values()
                      for term in terms if text.find(term) >= 0]
    if not mode_positions:
        return ""
    first_mode = min(mode_positions)
    head = text[:first_mode]
    for frame in CALL_REFERENCE_FRAMES:
        at = head.find(frame)
        if at < 0:
            continue
        # 框架词后面到调用词之间最多几个字：再远就是两个独立分句的意思了。
        if first_mode - (at + len(frame)) <= 16:
            return frame
    return ""


def _mode_request_tone(prefix: str) -> bool:
    """全大写模式名前的请求语气（严格版：量词不算请求；“请”按词判）。"""
    return bool(_MODE_REQUEST_RE.search(prefix or ""))


def _intent_reference_only(intent: str) -> bool:
    """整段意图是否只是在回顾/引用/讨论一次评审（没有本轮请求或授权语）。

    只用于**需求识别**：回顾历史结论、引用旧评审、讨论机制写法都不是本轮要执行
    的评审优化任务，不能因此建立强制义务。判定失败关闭：有明确请求/授权语时一律
    不按“纯引用”处理；没有框架词时也照常走原有动作识别。
    """
    text = (_text(intent) or "").lower()
    if not text:
        return False
    if _CALL_AUTHORIZE_RE.search(text) or _mode_request_tone(text):
        return False
    return any(frame in text for frame in CALL_REFERENCE_FRAMES)


# 上限子句：没有模式名，但对已授权调用给出上限（“最多一次”“不超过两次”）。
_CAP_CLAUSE_RE = re.compile(r"最多|至多|不超过|上限|仅限|只允许|no more than|at most")

# 含糊量词（“若干次”“多次”“几次”“some/several”）：无法核实额度时按最保守的
# 一次计，不能退化成“不限次”（v9.30.1 正式 REVIEW 的 F6）。
_VAGUE_COUNT_RE = re.compile(
    r"若干|多次|几次|数次|任意|随便|\b(?:some|several|multiple|a few)\b"
    r"|\bany number\b")


def _clause_count(clause: str) -> int | None:
    """子句里显式写明的调用次数；`None` 表示没写次数（任务级标准授权）。

    同一子句出现多个次数写法时取**最严格**（最小）值：“两次……最多一次”＝1 次。
    含糊量词无法核实额度，按 1 次计，不退化成不限次。显式写 0 次是“不授权”，
    由调用方转成拒绝，不能被当成“没写次数”的持续授权。
    """
    text = clause or ""
    counts: list[int] = []
    for match in _CALL_COUNT_RE.finditer(text):
        if match.group(1):
            counts.append(int(match.group(1)))
        elif match.group(2):
            counts.append(_CALL_CN_NUM[match.group(2)])
        elif match.group(3):
            counts.append(int(match.group(3)))
        else:
            counts.append(1 if match.group(0).lower() == "once" else 2)
    if counts:
        return min(counts)
    if _VAGUE_COUNT_RE.search(text):
        return 1
    return None


def _authorize_directive(clause: str, match: re.Match) -> bool:
    """授权语是否真的是**本轮授权指令**，而不是在谈论授权本身。

    “出现 REVIEW 字样不构成授权”“授权保护：…”“按当前授权执行”都在描述机制，
    不是用户授权一次调用。判据是授权语的位置：子句开头，或前面紧邻授权主体/
    副词（明确、用户、我、本轮、已、正式、操作者、please…）。
    """
    head = clause[:match.start()]
    if match.start() <= 1 or not head.strip():
        return True
    window = head[-6:]
    return any(term in window for term in _AUTHORIZE_SUBJECTS)


def _clause_grant(clause: str, modes: set[str] | None = None) -> set[str]:
    """子句是否**明确请求或授权**一次模型调用；返回覆盖的模式集合。

    授权不同于识别：只在同一子句里出现**授权指令**或**明确的请求语气**时才成立。
    仅仅出现 REVIEW/SOL/评审/配置，或“授权保护/授权边界/不构成授权”这类机制
    描述，都不构成一次付费调用的授权（v9.30.1 验证发现：历史回顾句靠量词“一次”
    被当成请求；“出现…不构成授权”又被当成授权）。
    """
    if modes is None:
        modes = _clause_modes(clause)
    if not modes:
        return set()
    if _clause_reference_frame(clause):
        # 回顾/引用/讨论里出现“一次”“授权”“请求”只是描述（“回顾历史记录：用户已
        # 授权一次 REVIEW”），不是本轮的调用许可。引用框架必须先于授权动词判定，
        # 否则历史引述会直接被当成许可（v9.30.1 正式 REVIEW 的 F2）。
        return set()
    if _MODE_AS_OBJECT_RE.search(clause):
        # 模式名是“修复/调整/讨论”的宾语：改机制不是调用许可。
        return set()
    for match in _CALL_AUTHORIZE_RE.finditer(clause):
        if _authorize_directive(clause, match):
            return set(modes)
    for phrase in REVIEW_OPT_EXECUTIONAL_PHRASES:
        if phrase.lower() in clause:
            return {"REVIEW"}
    if _mode_request_tone(clause):
        return set(modes)
    return set()


def _mode_name_requests(original: str) -> list[str]:
    """全大写 REVIEW + 请求语气 = 显式要求一次独立评审（“请做一次 REVIEW”）。

    只认 REVIEW：CONSULT/PLAN 是 Dot 与生命周期自己的判断入口，用户要求一次
    CONSULT 不等于要求“评审并优化”，把这两者混同会多开一条强制评审义务。
    """
    found: list[str] = []
    for match in _CALL_MODE_NAME_RE.finditer(original or ""):
        if match.group(1).upper() != "REVIEW":
            continue
        prefix = original[max(0, match.start() - REVIEW_PREFIX_WINDOW):match.start()]
        # 严格请求语气：量词“一次/一下”在“总结一次 REVIEW”里也出现，不能当作
        # 用户在要求本轮执行；“请/帮我/麻烦/please”才是真的请求框架。
        if not _mode_request_tone(prefix.lower()):
            continue
        if any(frame in prefix.lower() for frame in CALL_REFERENCE_FRAMES):
            # “总结历史上…请…REVIEW”这类回顾框架里，请求语是在复述旧要求。
            continue
        if _MODE_AS_OBJECT_RE.search(original[max(0, match.start() - 16):match.end()]):
            # “请修复 REVIEW 授权边界”：模式名是修改动词的宾语，是在改机制。
            continue
        found.append("REVIEW")
    return found


def _neutralize_mode_names(original: str, lowered: str) -> str:
    """把全大写模式名（SOL/PLAN/CONSULT/REVIEW）从动作词扫描里抹掉。

    `需要执行的清单` 里列出 "SOL PLAN/CONSULT/REVIEW" 是名词，不是“要求评审”。
    只抹全大写形式：`review the diff` 这类真正的动作词不受影响。
    """
    if not original or len(original) != len(lowered):
        return lowered
    chars = list(lowered)
    for match in _CALL_MODE_NAME_RE.finditer(original):
        for index in range(match.start(), match.end()):
            chars[index] = " "
    return "".join(chars)


def call_authorization(state: dict) -> dict:
    """解析用户原始意图里对**模型调用**的授权方向（只读、确定性、不调用模型）。

    返回每个模式的 `granted` / `denied` / `unknown`，以及可复核的引用片段。
    只读取 `state.intent`：目标、合同与机制说明都不能把普通任务判成“已授权调用”。

    保守口径：同一模式既有请求又有禁止时判 `denied`（不拿矛盾原话去换一次付费
    调用）；没有任何明确表述就是 `unknown`，自动调度必须停下，手动调用由操作者
    显式发起并留痕。
    """
    intent = _text((state or {}).get("intent"))
    grants: list[dict] = []
    denials: list[dict] = []
    # “除这一次正式 REVIEW 外，全部新增调用均不授权”这类跨子句例外：例外清单与
    # 禁令常被逗号/冒号切开，必须把前一个子句的例外带到后一个禁令子句里，否则
    # 唯一被授权的那一次也会被后置总括禁令一起否掉。
    pending_exception: set[str] = set()
    caps: list[dict] = []
    for clause in _call_clauses(intent.lower()):
        modes = _clause_modes(clause)
        exceptions = _clause_exception_modes(clause)
        if exceptions:
            pending_exception |= exceptions
        if _clause_negated(clause):
            targets = (modes or set(CALL_MODES)) - exceptions - pending_exception
            if targets:
                denials.append({"modes": sorted(targets),
                                "quote": clause[:120]})
            pending_exception = set()
            continue
        granted = _clause_grant(clause, modes)
        if granted:
            count = _clause_count(clause)
            if count == 0:
                # “授权 REVIEW 0 次”是显式不授权：不能落成“没写次数”的持续授权。
                denials.append({"modes": sorted(granted),
                                "quote": clause[:120]})
            else:
                grants.append({"modes": sorted(granted),
                               "count": count,
                               "quote": clause[:120]})
                pending_exception -= granted
        elif _CAP_CLAUSE_RE.search(clause):
            # “最多一次”“至多两次”“不超过一次”：没有模式名，但这是对已授权调用
            # 的上限约束，必须按最严格值参与预算（宽松子句不能把它扩大掉）。
            cap = _clause_count(clause)
            if cap is not None:
                caps.append({"count": cap, "quote": clause[:120]})
    modes: dict[str, str] = {}
    budgets: dict[str, int] = {}
    zero_cap = any(int(row.get("count") or 0) == 0 for row in caps)
    for mode in CALL_MODES:
        rows = [row for row in grants if mode in row["modes"]]
        granted = bool(rows)
        denied = any(mode in row["modes"] for row in denials) \
            or (granted and zero_cap)
        modes[mode] = "denied" if denied else ("granted" if granted else "unknown")
        # 没写次数（None）＝本次任务的标准授权，不按次消费。写了次数就按最严格的
        # 次数消费（多处写法冲突时取最小值；宽松子句不能把严格次数扩大掉）。
        counted = [int(row["count"]) for row in rows
                   if row.get("count") is not None and int(row["count"]) > 0]
        if rows:
            counted.extend(int(row["count"]) for row in caps
                           if int(row.get("count") or 0) > 0)
        budgets[mode] = min(counted) if counted else 0
    # 汇总状态只表示“意图里有没有明确授权/禁令”，不替代逐模式判定：一个模式被
    # 明确授权、另一个被明确禁止时（如 Dot 主导下授权一次 REVIEW、禁止自动
    # PLAN/CONSULT）汇总成 `denied` 会把有效的一次 REVIEW 报成“全部拒绝”，
    # 治理统计与人工核对都会失真。真实调用一律按 `modes[<mode>]` 逐模式判定。
    if any(value == "granted" for value in modes.values()):
        status = "granted"
    elif any(value == "denied" for value in modes.values()):
        status = "denied"
    else:
        status = "unknown"
    return {
        "schema": CALL_AUTHORIZATION_SCHEMA,
        "status": status,
        "modes": modes,
        "budgets": budgets,
        "grants": grants,
        "denials": denials,
        "intent_chars": len(intent),
        "source": "intent" if intent else "none",
    }


def review_optimization(state: dict) -> dict:
    """确定性识别“评审优化任务”，并给出强制认知口径（只读、不调用模型）。

    识别只使用**用户原始意图**（`state.intent`）：目标、合同、文档正文、机制名与
    ZCode 自己生成的摘要都不能单独把普通工程任务判成付费评审任务（v9.17.1 修复
    P1-B：此前“实现/修复/介绍评审优化机制”会被误触发）。

    1. 显式标记 `state.review_opt`：`True` 强制、`False` 显式关闭；`None/缺失`
       时走文本识别（`--no-review-opt` 可以压掉误判）。
    2. 先中性化机制名称（`REVIEW_OPT_MECHANISM_TERMS`），再匹配执行式组合
       （“评审并优化”等）。
    3. 最后做评审动作词＋对象/请求的结构判断（见 `_review_action_evidence`）。

    命中只意味着“这类任务至少要一次真实主模型 CONSULT”，不是门禁，也不改变
    等级判定的其它语义。`required_model` 的具体标识由调度层注入，核销判定见
    `obligation_answer_is_primary`（显式替代模型与兜底都不核销）。
    """
    explicit = state.get("review_opt")
    intent = _text(state.get("intent"))
    authorization = call_authorization(state)
    # 引号引用/转述的评审请求不算本轮要求（先剥离，再做机制名中性化与动作判定）。
    text_intent = _neutralize_quoted_references(intent.lower())
    # 全大写模式名（SOL/PLAN/CONSULT/REVIEW）是清单里的名词，不是动作词；
    # 但“请做一次 REVIEW”这类带请求语气的模式名仍是明确请求。
    mode_requests = _mode_name_requests(intent)
    text_intent = _neutralize_mode_names(intent, text_intent)
    hit = False
    source = "none"
    matched: list[str] = []
    # 明确禁止/不授权模型调用时，识别不得把它当成“要求评审并优化”：需求判断
    # 不能从一句禁令里推导出一个付费任务（v9.30.0 的真实误触发）。
    # 只有“不授权 REVIEW 本身”才取消本轮评审需求；禁止 CONSULT/PLAN 是别模式的
    # 禁令，不能把同句里合法的评审要求一起否掉（v9.30.1 正式 REVIEW 的 F8）。
    denied_calls = ["REVIEW"] if authorization["modes"].get("REVIEW") == "denied" else []
    if explicit is True:
        hit, source = True, "explicit-on"
    elif explicit is False:
        hit, source = False, "explicit-off"
    elif denied_calls:
        hit, source = False, "intent-negated"
        quote = (authorization["denials"][0].get("quote") if authorization["denials"]
                 else "")
        matched.append("negated:" + (quote or "、".join(denied_calls)))
    elif _intent_reference_only(intent):
        # 只是在回顾/复述/讨论一次评审（例如“总结历史上一次 SOL REVIEW 的结论”），
        # 不是本轮任务要求：识别不得据此建立强制评审义务。
        hit, source = False, "intent-reference"
        matched.append("reference")
    elif intent:
        for phrase in REVIEW_OPT_EXECUTIONAL_PHRASES:
            low = phrase.lower()
            if low in text_intent:
                matched.append(phrase)
        if matched:
            hit, source = True, "intent-executional"
        elif mode_requests:
            hit, source = True, "intent-request"
            matched.extend(f"{mode}·请求" for mode in mode_requests)
        else:
            found, evidence = _compound_action_evidence(text_intent)
            if found:
                hit, source = True, "intent-request"
                matched.append(evidence)
            else:
                neutral = text_intent
                for term in REVIEW_OPT_MECHANISM_TERMS:
                    neutral = neutral.replace(term, " ")
                found, evidence = _review_action_evidence(neutral)
                if found:
                    hit, source = True, "intent-request"
                    matched.append(evidence)
    return {
        "schema": REVIEW_OPTIMIZATION_SCHEMA,
        "hit": hit,
        "source": source,
        "phrases": matched,
        "intent_chars": len(intent),
        # 授权方向与识别结果分开记录：识别命中只说明“用户要求评审”，是否允许
        # 真实发起请求由 `cognition_authorization` 在调用边界判定。
        "authorization": authorization,
        # 具体的规范模型标识由建议/调度层经 `cognition_call.primary_model_identity()`
        # 注入（模型常量只在唯一网络通道里定义）；这里只声明“是否要求主模型”。
        "required_model": "",
    }


def obligation_answer_is_primary(obligation: dict, record: dict) -> bool:
    """强制义务的**唯一核销判定**：真实、成功、模型身份与义务一致。

    所有核销入口（执行、失败、复用、重开证明）都必须走这一个函数，避免出现
    “执行路径严格、复用路径宽松”的双重口径。

    非强制义务恒为 True（普通建议不限制模型）。强制义务要求：

    1. `required_model` 已固化；缺失即无法证明身份 → 不核销（失败关闭，不猜模型）；
    2. 调用成功且未使用兜底、请求模型与实际模型一致（`call_is_primary`）；
    3. `actual_model` 与 `required_model` 完全一致（显式 Astra 不能核销 SOL 义务）；
    4. 调用记录带 `task_id` 时必须与义务任务一致（跨任务记录不能核销）。
    """
    if not isinstance(obligation, dict) or not isinstance(record, dict):
        return False
    if not obligation.get("require_primary_model"):
        return True
    required = _text(obligation.get("required_model"))
    if not required:
        return False
    if not call_is_primary(record):
        return False
    if _text(record.get("actual_model")) != required:
        return False
    record_task = _text(record.get("task_id"))
    obligation_task = _text(obligation.get("task_id"))
    if record_task and obligation_task and record_task != obligation_task:
        return False
    return True

# ── 生命周期事件（v9.6 主动调度）──────────────────────────────────────────
# 事件是“认知窗口”的稳定身份，不是复杂度信号。每个事件必须有一条可归因的现场
# 判据：要么来自状态里已存在的确定性事实（工作项/条件/台账/合同/重开/风险），
# 要么来自主代理显式登记的影响判断。普通证据追加、备注措辞变化、常规验收进展
# 都不构成事件，避免把“有变化”误当成“需要重新判断”。
COGNITION_EVENTS = {
    "startup": "任务启动：理解目标、隐含需求、问题本质与主要风险",
    "plan-needed": "调查已形成现场事实且存在实质方案决策",
    "material-evidence-change": "实质证据变化：已验证结论被推翻或修复复现",
    "decision-point": "出现需要取舍的决策点",
    "risk-escalation": "风险等级实质上升",
    "replan-history": "方案失效并重新规划",
    "blockage-change": "阻塞边界实质变化：出现新的未解除阻塞或阻塞条件被改写",
    "repeated-work-failure": "同一工作项连续失败：原方案可能已失效",
    "scope-changed": "目标、范围或合同实质变化",
    "reopened": "任务重新打开",
    "milestone": "medium/high 任务的重要阶段里程碑",
    "closure": "最终收口综合判断",
}
# 事件到生命周期窗口的归属由生命周期判断自身给出（义务里带 family）；
# 六类动态事件在执行期按新增事实追加，不与启动/规划/里程碑/收口重复计数。
COGNITION_FAMILIES = ("A", "B", "C", "D", "E")
# 事件 → 追加调用时使用的 --trigger（与 single_round 的触发口径一致）。
COGNITION_EVENT_TRIGGERS = {
    "material-evidence-change": "new-evidence",
    "decision-point": "new-evidence",
    "risk-escalation": "new-risk",
    "replan-history": "new-risk",
    "blockage-change": "new-risk",
    "repeated-work-failure": "new-risk",
    "scope-changed": "scope-changed",
    "reopened": "scope-changed",
    "startup": "new-evidence",
    "plan-needed": "new-evidence",
    "milestone": "stage-result",
    "closure": "stage-result",
}

# 台账状态：fixed 只是“已改”，verified 才表示修复被定向验证；只有
# verified/closed/dropped 不再阻断。regressed 表示已修复问题又复现。
FINDING_STATUSES = ("open", "fixed", "verified", "closed", "regressed", "dropped")
TERMINAL_STATUSES = {"done", "dropped"}
RESOLVED_STATUSES = {"verified", "closed", "dropped"}
BLOCKING_SEVERITIES = {"blocking", "major"}
SEVERITY_ORDER = {"blocking": 0, "major": 1, "minor": 2, "info": 3}

# 复核层级：按任务影响、失败后果、变更范围与不确定性划分，不引入评分模型。
# `normal` 是历史风险标签，语义等同于 `medium`；读取旧状态时按 medium 处理。
ADMISSION_TRIGGERS = {
    "security": "安全/隐私/凭据处理",
    "permissions": "权限或访问控制",
    "core-logic": "核心业务逻辑或关键数据链路",
    "data-integrity": "事务、并发或数据一致性",
    "architecture": "关键架构或共享基础设施",
    "global-execution": "全局执行机制或调度",
    "production": "生产环境或数据迁移",
    "release": "高风险发布或不可逆操作",
}

# 任务类型只用于判断“是否默认进入认知流程”，不是工作量估算，也不是
# 新的门禁。只有同时满足目标明确、范围很小、实现方式明确、没有重要取舍、
# 风险低、不需要复杂分析的任务才允许归入简单类型；未声明的任务按 standard
# 处理（非简单），复杂度不确定时默认调用认知。
TASK_KINDS = {
    "trivial": "单个文字、注释或符号修改",
    "mechanical": "已知原因的简单机械修复或常规维护",
    "docs": "文档、说明或格式调整",
    "format": "纯格式、排版或样式调整",
    "standard": "未声明的普通任务（默认非简单）",
    "feature": "多步骤功能开发",
    "bugfix": "缺陷调查与复杂修复",
    "refactor": "多模块代码改造或重构",
    "architecture": "架构调整或共享基础设施",
    "performance": "性能优化",
    "research": "技术方案研究或调查",
    "product-design": "产品/交互设计",
    "data-infra": "数据链路、数据库或基础设施调整",
    "governance": "工程治理、规则或 Skill 升级",
    "release": "发布、迁移或不可逆操作",
    "multi-option": "多方案比较与选型",
}
SIMPLE_TASK_KINDS = ("trivial", "mechanical", "docs", "format")
DEFAULT_TASK_KIND = "standard"
# 这些任务类型天然需要“调查后规划”，但 PLAN 仍要求已出现现场事实。
PLAN_KINDS = ("architecture", "data-infra", "governance", "product-design",
              "multi-option", "release", "refactor", "performance", "research")


class ReviewPolicyError(ValueError):
    """策略输入不合法；调用方必须显式报告，不得静默降级。"""


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now(now: str = "") -> str:
    if now:
        return now
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _text(value: object) -> str:
    return str(value or "").strip()


def _normalize(text: object) -> str:
    """归一化文本：大小写、空白、标点都不应影响同一问题的识别。"""
    raw = _text(text).lower()
    raw = re.sub(r"\s+", " ", raw)
    raw = re.sub(r"[`'\"“”‘’()\[\]{}<>《》「」『』，。；：、,.;:!?！？/\\|_-]+",
                 " ", raw)
    return re.sub(r"\s+", " ", raw).strip()


def _similarity(first: str, second: str) -> float:
    if not first or not second:
        return 0.0
    if first == second:
        return 1.0
    return difflib.SequenceMatcher(None, first, second).ratio()


def _severity_rank(value: object) -> int:
    return SEVERITY_ORDER.get(_text(value).lower(), 9)


def _max_severity(first: object, second: object) -> str:
    left, right = _text(first).lower(), _text(second).lower()
    if not left:
        return right
    if not right:
        return left
    return left if _severity_rank(left) <= _severity_rank(right) else right


def _ledger(state: dict) -> dict:
    """返回可写的台账结构；不保存。旧状态没有台账时按空台账处理。"""
    raw = state.get("finding_ledger")
    if not isinstance(raw, dict):
        raw = {"schema": LEDGER_SCHEMA, "next_id": 1, "items": []}
        state["finding_ledger"] = raw
    raw.setdefault("schema", LEDGER_SCHEMA)
    if not isinstance(raw.get("items"), list):
        raw["items"] = []
    try:
        next_id = int(raw.get("next_id") or 1)
    except (TypeError, ValueError):
        next_id = 1
    raw["next_id"] = max(1, next_id)
    return raw


def _items(state: dict) -> list[dict]:
    """只读视图：旧状态没有台账时返回空列表，不在查询路径创建字段。"""
    raw = state.get("finding_ledger")
    if not isinstance(raw, dict):
        return []
    items = raw.get("items")
    return items if isinstance(items, list) else []


def _new_finding_id(ledger: dict) -> str:
    used = {_text(item.get("finding_id")) for item in ledger["items"]
            if isinstance(item, dict)}
    index = int(ledger.get("next_id") or 1)
    while f"F{index}" in used:
        index += 1
    ledger["next_id"] = index + 1
    return f"F{index}"


def _identity_text(item: dict) -> str:
    root = _normalize(item.get("root_cause"))
    if root:
        return root
    return _normalize(item.get("summary"))


def _match(items: list[dict], finding: dict) -> dict | None:
    """按稳定 ID / 根因 / 文件+摘要相似度匹配已有 Finding。

    显式 ID 只在身份兼容时复用；同一 ID 被用于不同根因时宁可新建一条，
    也不能把两个缺陷合并掉。
    """
    reported = _text(finding.get("id")).upper()
    if reported:
        for item in items:
            aliases = {_text(alias).upper()
                       for alias in item.get("reported_ids") or []}
            aliases.add(_text(item.get("finding_id")).upper())
            if reported in aliases:
                current = _identity_text(item)
                incoming = _normalize(finding.get("root_cause")) or \
                    _normalize(finding.get("summary"))
                if not current or not incoming or \
                        _similarity(current, incoming) >= 0.6:
                    return item
                # ID 被复用到另一条根因：忽略这个 ID，继续按根因/摘要匹配，
                # 而不是只因为命中了第一条 item 就放弃全部匹配。
                break
    root = _normalize(finding.get("root_cause"))
    if root:
        for item in items:
            roots = {_normalize(item.get("root_cause"))}
            roots |= {_normalize(alias)
                      for alias in item.get("root_cause_aliases") or []}
            if root in roots:
                return item
    file = _text(finding.get("file"))
    incoming_summary = _normalize(finding.get("summary")) or \
        _normalize(finding.get("root_cause"))
    best, score = None, 0.0
    for item in items:
        item_file = _text(item.get("file"))
        if file and item_file and file != item_file:
            continue
        current = _normalize(item.get("summary")) or \
            _normalize(item.get("root_cause"))
        value = _similarity(current, incoming_summary)
        if file and item_file and file == item_file and \
                finding.get("line") == item.get("line"):
            value = min(1.0, value + 0.08)
        if value > score:
            best, score = item, value
    return best if score >= 0.82 else None


def _append_history(item: dict, status: str, *, at: str, review_sha: str = "",
                   note: str = "", evidence_ids: list[str] | None = None,
                   extra: dict | None = None) -> None:
    entry = {
        "status": status,
        "at": at,
        "review_sha256": review_sha,
        "note": note[:500],
        "evidence_ids": list(evidence_ids or []),
    }
    for key, value in (extra or {}).items():
        if value not in (None, "", [], {}):
            entry[key] = value
    item.setdefault("history", []).append(entry)


def merge_review(state: dict, review: dict, *, at: str = "",
                 authoritative: bool = True) -> dict:
    """把一条复核的 findings 合并进稳定台账。

    `authoritative=False`（advisory 复核，例如认知）只能新增或重复报告 finding，
    不能把已有问题改成 verified；否则一条参考性结论就能清掉 blocking/major。
    若参考性复核把已关闭的 minor/info 提级为 blocking/major，则允许标为
    regressed（重新阻断，不是清除）。真正的生命周期推进必须来自 ZCode 用定向
    测试证据执行的 `finding` 命令；v7 及更早的正式 G4 记录仍按 authoritative
    读取，保持历史保护级别。

    返回 `refs` 供复核记录固化为 `finding_refs`；同一复核重复合并必须幂等
    （按 review sha 不重复累计 occurrences）。
    """
    ledger = _ledger(state)
    items = ledger["items"]
    review_sha = _text(review.get("result_sha256"))
    stamp = at or _text(review.get("received")) or _now()
    # 来源只取调用方声明；认知复核（唯一会自动合并 Finding 的模型复核）按调用
    # 模式可证地归为 copilot_sol。其余缺省一律 unknown，不从报告内容猜测。
    declared_source = _text(review.get("source"))
    if declared_source:
        merge_source = normalize_finding_source(declared_source)
    elif _text(review.get("mode")).upper() == "REVIEW":
        merge_source = "copilot_sol"
    else:
        merge_source = "unknown"
    source_detail = _text(review.get("source_detail")
                          or review.get("trigger"))[:200]
    refs: list[dict] = []
    created: list[str] = []
    matched: list[str] = []
    rereported: list[str] = []
    regressed: list[str] = []
    for finding in review.get("findings") or []:
        if not isinstance(finding, dict):
            continue
        reported = _text(finding.get("id")).upper()
        review_status = _text(finding.get("status") or "open").lower()
        if review_status not in ("open", "resolved", "regressed"):
            review_status = "open"
        if not authoritative:
            # 参考性复核不能推进生命周期；它的 resolved/regressed 只作为观察，
            # 由 ZCode 的定向验证重新判断。
            review_status = "open"
        item = _match(items, finding)
        action = "matched"
        if item is None:
            item = {
                "finding_id": _new_finding_id(ledger),
                "root_cause": _text(finding.get("root_cause")),
                "severity": _text(finding.get("severity") or "info").lower(),
                "file": _text(finding.get("file")),
                "line": finding.get("line"),
                "summary": _text(finding.get("summary")),
                "status": "open",
                # 来源三元与生命周期三元分开：发现者、登记者、修复者不是同一
                # 个事实。历史条目缺失字段时读取为 unknown，不回填。
                "source": merge_source,
                "discovered_by": {"actor": merge_source,
                                  "detail": source_detail},
                "recorded_by": "zcode",
                "fixed_by": "",
                "fixed_by_source": "",
                "source_history": [],
                # 认知复核只提供建议（advisory）；v7 及更早的正式复核记录
                # （authoritative）仍按原保护级别读取。advisory 的 blocking/major
                # 可以由主代理在给出反证后 dismiss；authoritative 的只能修复并
                # 定向验证。
                "authority": "authoritative" if authoritative else "advisory",
                "first_review_sha256": review_sha,
                "last_review_sha256": review_sha,
                "occurrences": 0,
                "reported_ids": [],
                "last_evidence": "",
                "history": [],
            }
            items.append(item)
            created.append(item["finding_id"])
            action = "created"
        elif action == "matched":
            # 来源只补不覆：首次可证来源保留；后续复核只追加来源观察，不改写
            # 首次归因。历史条目（缺 source 字段）完全不写来源字段，读取时仍
            # 为 unknown；只有显式 declare_finding_source 才能升级。
            if "source" in item and merge_source != "unknown" and \
                    merge_source != _text(item.get("source")):
                item.setdefault("source_history", []).append({
                    "source": merge_source,
                    "at": stamp,
                    "review_sha256": review_sha,
                    "note": "subsequent review source (first source kept)",
                })
        # 同一复核重复合并：完全幂等——不重复累计 occurrence，不重放生命周期，
        # 也不覆盖之后由 ZCode 人工推进的 fixed/verified 状态。
        already = any(entry.get("review_sha256") == review_sha
                      for entry in item.get("history") or []
                      if isinstance(entry, dict))
        if already:
            if item["finding_id"] not in matched:
                matched.append(item["finding_id"])
            refs.append({
                "reported_id": reported,
                "finding_id": item["finding_id"],
                "status": item.get("status"),
                "severity": item.get("severity"),
                "action": "duplicate",
                "id_conflict": False,
            })
            continue
        id_conflict = False
        aliases = {_text(alias).upper()
                   for other in items if other is not item
                   for alias in other.get("reported_ids") or []}
        aliases |= {_text(other.get("finding_id")).upper()
                    for other in items if other is not item}
        if reported and reported not in item.setdefault("reported_ids", []):
            if reported in aliases:
                # 同一 Reviewer ID 被用于另一条根因：保留新条目，但不把该 ID
                # 登记为别名，避免下一轮把两个不同缺陷合并。
                id_conflict = True
            else:
                item["reported_ids"].append(reported)
        previous = _text(item.get("status")) or "open"
        incoming_severity = _text(finding.get("severity")).lower()
        resolved_severity = _text(item.get("resolved_severity")).lower()
        if (not authoritative
                and previous in RESOLVED_STATUSES
                and incoming_severity in BLOCKING_SEVERITIES
                and resolved_severity not in BLOCKING_SEVERITIES
                and _text(item.get("authority")) == "authoritative"):
            # advisory 复核不能把已解决的 authoritative finding 单方面提级为
            # 不可驳回的阻断：单独登记一条可驳回的 advisory 提级条目，原权威
            # 记录的 verified/closed 状态与严重度保持不变。
            existing_id = _text(item.get("advisory_escalation_id"))
            existing = next(
                (other for other in items
                 if _text(other.get("finding_id")) == existing_id), None)
            if existing is not None and \
                    _text(existing.get("status")) not in RESOLVED_STATUSES:
                # 同一提级再次出现：更新已有 advisory 条目，不重复登记。
                existing["severity"] = _max_severity(
                    existing.get("severity"), incoming_severity)
                if finding.get("file"):
                    existing["file"] = _text(finding.get("file"))
                if finding.get("line") is not None:
                    existing["line"] = finding.get("line")
                if finding.get("summary"):
                    existing["summary"] = _text(finding.get("summary"))
                if finding.get("evidence"):
                    existing["last_evidence"] = _text(finding.get("evidence"))
                duplicate_review = any(
                    isinstance(entry, dict)
                    and entry.get("review_sha256") == review_sha
                    for entry in existing.get("history") or [])
                if not duplicate_review:
                    existing["occurrences"] = int(
                        existing.get("occurrences") or 0) + 1
                    _append_history(existing, _text(existing.get("status")),
                                    at=stamp, review_sha=review_sha,
                                    note="advisory escalation repeated")
                existing["last_review_sha256"] = (
                    review_sha or existing.get("last_review_sha256"))
                if existing["finding_id"] not in matched:
                    matched.append(existing["finding_id"])
                refs.append({
                    "reported_id": reported,
                    "finding_id": existing["finding_id"],
                    "status": existing.get("status"),
                    "severity": existing.get("severity"),
                    "action": "advisory-escalation",
                    "id_conflict": False,
                })
                continue
            escalation = {
                "finding_id": _new_finding_id(ledger),
                "root_cause": ("advisory-escalation:"
                               + item["finding_id"] + ":"
                               + _normalize(finding.get("summary"))[:200]),
                "severity": incoming_severity,
                "file": _text(finding.get("file")) or _text(item.get("file")),
                "line": (finding.get("line")
                         if finding.get("line") is not None
                         else item.get("line")),
                "summary": (_text(finding.get("summary"))
                            or _text(item.get("summary"))),
                "status": "open",
                "authority": "advisory",
                "escalation_of": item["finding_id"],
                "first_review_sha256": review_sha,
                "last_review_sha256": review_sha,
                "occurrences": 1,
                "reported_ids": [],
                "last_evidence": _text(finding.get("evidence")),
                "history": [{
                    "status": "open",
                    "at": stamp,
                    "review_sha256": review_sha,
                    "note": "advisory escalation of " + item["finding_id"],
                    "evidence_ids": [],
                }],
            }
            item["advisory_escalation_id"] = escalation["finding_id"]
            items.append(escalation)
            created.append(escalation["finding_id"])
            matched.append(escalation["finding_id"])
            refs.append({
                "reported_id": reported,
                "finding_id": escalation["finding_id"],
                "status": "open",
                "severity": incoming_severity,
                "action": "advisory-escalation",
                "id_conflict": False,
            })
            continue
        previous_evidence = _text(item.get("last_evidence"))
        if authoritative:
            # 权威复核把同一 finding 升级为 authoritative，之后不再允许仅凭
            # 执行方一句说明 dismiss（历史 G4 记录与显式权威调用仍适用）。
            item["authority"] = "authoritative"
        else:
            # 参考性（认知）复核不能降低已有条目的保护级别。v7 之前的台账条目
            # 没有 authority 字段，它们来自正式复核，必须保守按 authoritative
            # 处理；只有 advisory 复核新建的条目才带 advisory。
            item.setdefault("authority", "authoritative")
        item["severity"] = _max_severity(item.get("severity"),
                                        finding.get("severity"))
        if finding.get("file"):
            item["file"] = _text(finding.get("file"))
        if finding.get("line") is not None:
            item["line"] = finding.get("line")
        if finding.get("summary"):
            item["summary"] = _text(finding.get("summary"))
        if finding.get("root_cause"):
            value = _text(finding.get("root_cause"))
            if not _text(item.get("root_cause")):
                item["root_cause"] = value
            elif _normalize(value) != _normalize(item.get("root_cause")):
                aliases = item.setdefault("root_cause_aliases", [])
                if value not in aliases:
                    aliases.append(value)
        evidence = _text(finding.get("evidence"))
        escalated = bool(
            previous in RESOLVED_STATUSES
            and incoming_severity in BLOCKING_SEVERITIES
            and resolved_severity not in BLOCKING_SEVERITIES)
        next_status = previous
        if escalated:
            # 关闭时只是 minor/info，后续复核认为是 blocking/major：不能继续
            # 以“已关闭”跳过门禁。无论复核是否正式，都重新进入 regressed；
            # 参考性复核仍然不能把它改成 verified（那才是清除阻断）。
            next_status = "regressed"
            action = "regressed"
        elif review_status == "resolved":
            next_status = "verified"
        elif review_status == "regressed":
            next_status = "regressed"
        elif previous in RESOLVED_STATUSES:
            # 已关闭/已验证的问题没有新证据时只记为重复报告，不重开。
            if authoritative and evidence and evidence != previous_evidence:
                next_status = "regressed"
                action = "regressed"
            else:
                next_status = previous
                action = "rereported"
        else:
            next_status = "open"
        if evidence:
            item["last_evidence"] = evidence
        if action == "matched" and previous in RESOLVED_STATUSES and \
                next_status == previous:
            action = "rereported"
        if next_status != previous:
            item["status"] = next_status
            _append_history(item, next_status, at=stamp,
                            review_sha=review_sha,
                            note="复核报告 " + review_status,
                            evidence_ids=[])
            if next_status == "regressed":
                action = "regressed"
        if next_status in RESOLVED_STATUSES:
            if next_status != previous:
                item["resolved_severity"] = item.get("severity")
        else:
            item.pop("resolved_severity", None)
        item["occurrences"] = int(item.get("occurrences") or 0) + 1
        if next_status == previous:
            _append_history(item, _text(item.get("status")) or "open",
                            at=stamp, review_sha=review_sha,
                            note="review " + _text(review.get("verdict")))
        item["last_review_sha256"] = review_sha or item.get("last_review_sha256")
        if action == "rereported":
            if item["finding_id"] not in rereported:
                rereported.append(item["finding_id"])
        elif action == "regressed":
            if item["finding_id"] not in regressed:
                regressed.append(item["finding_id"])
        if item["finding_id"] not in matched:
            matched.append(item["finding_id"])
        refs.append({
            "reported_id": reported,
            "finding_id": item["finding_id"],
            "status": item.get("status"),
            "severity": item.get("severity"),
            "action": action,
            "id_conflict": id_conflict,
        })
    return {"refs": refs, "created": created, "matched": matched,
            "rereported": rereported, "regressed": regressed,
            "review_sha256": review_sha}


def get_item(state: dict, finding_id: str) -> dict | None:
    target = _text(finding_id).upper()
    if not target:
        return None
    for item in _items(state):
        if isinstance(item, dict) and \
                _text(item.get("finding_id")).upper() == target:
            return item
    return None


def transition(state: dict, finding_id: str, status: str, *,
               evidence_ids: list[str] | None = None,
               note: str = "", at: str = "",
               fixed_by: str = "",
               fixed_by_source: str = "") -> dict:
    """推进 Finding 生命周期；不合法的跳转直接拒绝。

    * `fixed` 需要修复证据（文件/日志/测试输出），`verified` 需要定向验证证据；
    * `closed` 只能从 `verified` 进入；`regressed` 需要说明与证据；
    * 不要求重新派发完整复核——定向测试与证据就足够验证局部修复。
    """
    value = _text(status).lower()
    if value not in FINDING_STATUSES:
        raise ReviewPolicyError(
            f"finding status 只能是 {', '.join(FINDING_STATUSES)}（实际 {value!r}）。")
    item = get_item(state, finding_id)
    if item is None:
        raise ReviewPolicyError(f"finding 台账中没有 {finding_id!r}。")
    previous = _text(item.get("status")) or "open"
    evidence = [str(eid).strip() for eid in (evidence_ids or [])
                if str(eid).strip()]
    if value == "fixed":
        if previous not in ("open", "regressed", "fixed"):
            raise ReviewPolicyError(
                f"{finding_id} 当前为 {previous}，不能直接标记 fixed。")
        if not evidence:
            raise ReviewPolicyError(
                f"{finding_id} 标记 fixed 需要至少一条修复证据（--evidence）。")
    elif value == "verified":
        if previous not in ("fixed", "regressed"):
            raise ReviewPolicyError(
                f"{finding_id} 当前为 {previous}，只能从 fixed/regressed 进入 "
                "verified；先登记修复（fixed）再运行定向验证。")
        if not evidence:
            raise ReviewPolicyError(
                f"{finding_id} 标记 verified 需要定向验证证据（测试输出/日志）。")
    elif value == "closed":
        if previous != "verified":
            raise ReviewPolicyError(
                f"{finding_id} 只能从 verified 关闭（当前 {previous}）。")
    elif value == "regressed":
        if previous == "dropped":
            raise ReviewPolicyError(f"{finding_id} 已归档，不能标记 regressed。")
        if not evidence or not _text(note):
            raise ReviewPolicyError(
                f"{finding_id} 标记 regressed 需要证据与原因说明。")
    elif value == "dropped":
        severity = _text(item.get("severity")).lower()
        authority = _text(item.get("authority")) or "authoritative"
        if severity in BLOCKING_SEVERITIES and authority != "advisory":
            # 执行方不能用一句 note 把权威复核的 blocking/major 从台账里删掉：
            # 那等于绕过台账门禁。必须先修复并定向验证，或由新的权威记录标记
            # resolved。
            raise ReviewPolicyError(
                f"{finding_id} 是 {severity}，不能由执行方直接标记 dropped；"
                "修复后用证据标记 verified，或由新的独立复核标记 resolved。"
                "如认为 finding 不成立，保留 open 并在执行结果/证据中给出反证，"
                "交由复核重新判断。")
        if not _text(note):
            raise ReviewPolicyError(f"{finding_id} 标记 dropped 需要说明原因。")
    elif value == "open":
        if not _text(note):
            raise ReviewPolicyError(f"{finding_id} 重开为 open 需要说明原因。")
    stamp = at or _now()
    item["status"] = value
    if value in RESOLVED_STATUSES:
        item["resolved_severity"] = item.get("severity")
    else:
        item.pop("resolved_severity", None)
    if value == "verified":
        item["verified_at"] = stamp
    if value == "closed":
        item["closed_at"] = stamp
    history_extra: dict = {}
    if value in ("fixed", "verified", "closed"):
        # 修复者是独立事实：默认记为执行修复的 zcode，但可以显式声明为
        # user/copilot_sol/external。不因“谁发现了问题”推断“谁修好了问题”。
        if _text(fixed_by):
            item["fixed_by"] = _text(fixed_by)[:120]
            item["fixed_by_source"] = _text(fixed_by_source) or "declared"
        elif not _text(item.get("fixed_by")):
            item["fixed_by"] = "zcode"
            item["fixed_by_source"] = "default"
        history_extra = {"fixed_by": item.get("fixed_by"),
                         "fixed_by_source": item.get("fixed_by_source")}
    _append_history(item, value, at=stamp, note=note, evidence_ids=evidence,
                    extra=history_extra)
    return item


def blocking_findings(state: dict) -> list[dict]:
    """未解决的 blocking/major：open、regressed、fixed（尚未验证）。

    已 resolved 的条目如果后来被复核提级为 blocking/major（例如先按 minor 关闭，
    后续发现实际是 major），不能因为“状态是 verified/dropped”就跳过；用
    `resolved_severity` 记录关闭时的严重度，提级后重新进入阻断。
    """
    out = []
    for item in _items(state):
        if not isinstance(item, dict):
            continue
        severity = _text(item.get("severity")).lower()
        if severity not in BLOCKING_SEVERITIES:
            continue
        status = _text(item.get("status"))
        if status in RESOLVED_STATUSES:
            resolved = _text(item.get("resolved_severity")).lower()
            if not resolved:
                # 旧台账没有记录关闭时严重度：按当前严重度视为当时已知。
                resolved = severity
            if resolved in BLOCKING_SEVERITIES:
                continue
            # 关闭时只是 minor/info，后来被提级为 blocking/major：重新阻断。
        out.append(item)
    out.sort(key=lambda item: (
        _severity_rank(item.get("severity")),
        _text(item.get("finding_id"))))
    return out


def pending_verification(state: dict) -> list[dict]:
    return [item for item in blocking_findings(state)
            if _text(item.get("status")) == "fixed"]


def ledger_summary(state: dict) -> dict:
    items = [item for item in _items(state)
             if isinstance(item, dict)]
    by_status: dict[str, int] = {}
    by_severity: dict[str, int] = {}
    by_source: dict[str, int] = {}
    by_discovered_by: dict[str, int] = {}
    by_recorded_by: dict[str, int] = {}
    by_fixed_by: dict[str, int] = {}
    if items:
        attributed = [finding_attribution(item) for item in items]
        for entry in attributed:
            by_source[entry["source"]] = by_source.get(entry["source"], 0) + 1
            disc = entry["discovered_by"]["actor"]
            by_discovered_by[disc] = by_discovered_by.get(disc, 0) + 1
            rec = entry["recorded_by"]
            by_recorded_by[rec] = by_recorded_by.get(rec, 0) + 1
            if entry["fixed_by"] != "unknown":
                fix = entry["fixed_by"]
                by_fixed_by[fix] = by_fixed_by.get(fix, 0) + 1
    for item in items:
        status = _text(item.get("status")) or "open"
        by_status[status] = by_status.get(status, 0) + 1
        severity = _text(item.get("severity")) or "info"
        by_severity[severity] = by_severity.get(severity, 0) + 1
    return {
        "schema": LEDGER_SCHEMA,
        "total": len(items),
        "by_status": dict(sorted(by_status.items())),
        "by_severity": dict(sorted(by_severity.items())),
        "by_source": dict(sorted(by_source.items())),
        "by_discovered_by": dict(sorted(by_discovered_by.items())),
        "by_recorded_by": dict(sorted(by_recorded_by.items())),
        "by_fixed_by": dict(sorted(by_fixed_by.items())),
        "blocking": [item["finding_id"] for item in blocking_findings(state)],
        "pending_verification": [
            item["finding_id"] for item in pending_verification(state)],
        "rereported": [item["finding_id"] for item in items
                       if int(item.get("occurrences") or 0) > 1],
        # 只读视图：历史条目缺字段时这里显示 unknown，不回写状态。
        "attributions": {
            str(item.get("finding_id")): finding_attribution(item)
            for item in items if _text(item.get("finding_id"))},
        "items": items,
    }


# ── 认知主动介入：任务认知复杂度与调用建议 ──────────────────────────────────
#
# 目标不是增加调用量，而是让真正值得认知推理的任务在**足够了解现场之后**主动获得
# 一次认知帮助，同时让简单任务保持 0 调用。判断只使用状态里已有的事实：
# 风险、声明的触发因素、计划结构、证据目录、重规划与重开历史。认知判断仍是 advisory，
# 这里的任何建议都不参与 G1–G3，也不产生阻塞性工作项。
def _action_list(state: dict, *, plan_only: bool = False) -> list[dict]:
    """工作项视图；`plan_only` 只保留 ZCode 登记的计划项（排除治理派生项）。"""
    out = []
    for item in state.get("actions") or []:
        if not isinstance(item, dict):
            continue
        ident = _text(item.get("id"))
        origin = _text(item.get("origin"))
        if origin == "g4-review":
            continue  # v7 历史高风险任务遗留的工作项，不参与新判断
        if plan_only and (ident.startswith("AUTO-") or not _text(item.get("plan_id"))):
            continue
        out.append(item)
    return out


def _dependency_edges(actions: list[dict]) -> int:
    total = 0
    known = {_text(item.get("id")) for item in actions}
    for item in actions:
        for dep in item.get("depends_on") or []:
            if _text(dep) in known:
                total += 1
    return total


def task_kind(state: dict) -> str:
    """任务类型：未声明时按 standard（非简单）处理，未知类型同样按非简单。"""
    value = _text(state.get("task_kind")).lower()
    return value if value in TASK_KINDS else DEFAULT_TASK_KIND


def _module_dirs(state: dict, workspace: str = "") -> list[str]:
    """证据所在的模块目录：优先相对任务工作区，无法归属的不计入。"""
    root = ""
    if _text(workspace):
        root = os.path.realpath(os.path.expanduser(workspace))
    dirs = set()
    for entry in state.get("evidence") or []:
        if not isinstance(entry, dict) or entry.get("dropped"):
            continue
        hint = _text(entry.get("path_hint"))
        if not hint or hint.startswith("<"):
            continue
        folder = os.path.dirname(os.path.abspath(hint))
        if root:
            folder = os.path.relpath(folder, root)
        if folder in (".", "") or folder.startswith(".."):
            continue
        dirs.add(folder)
    return sorted(dirs)


def _scope_texts(state: dict) -> list[str]:
    """高影响范围识别的输入文本：用户原始意图、目标、合同正文、边界与条件。

    原始意图是第一输入：合同摘要可能被整理得比用户真实要求更“温和”，只看
    合同会把规则/架构类任务误判为普通文档修改。`intent` 缺失时退回目标，但
    不把目标伪装成“已登记的原始意图”（见 `intent_routing`）。
    """
    contract = state.get("contract") or {}
    parts = [_text(state.get("intent")),
             _text(state.get("goal")),
             _text(contract.get("done_criteria_text")),
             _text(contract.get("boundaries"))]
    for item in contract.get("criteria") or []:
        if isinstance(item, dict):
            parts.append(_text(item.get("description")))
    return [part for part in parts if part.strip()]


def high_impact_scope(state: dict) -> dict:
    """确定性识别“高影响范围”：规则/治理/架构/协作类内容。

    只用任务目标与合同文字，不读仓库、不调用模型。命中是**复杂度的一个信号**，
    不是门禁，也不等于确认存在方案取舍：它只避免“因为是文档修改就被当成简单
    任务”。命中原因（词表维度与短语）一并返回，便于事后核对而不是黑箱判断。

    阈值刻意保守：一个强短语，或两个不同维度的词表同时命中；同一维度的多个词
    （例如“流程”“权限”都属于治理）不算跨范围影响。
    """
    text = "\n".join(_scope_texts(state)).lower()
    if not text.strip():
        return {"hit": False, "groups": [], "phrases": [], "detail": ""}
    groups: list[str] = []
    hits: list[str] = []
    for name, terms in HIGH_IMPACT_SCOPE_GROUPS.items():
        matched = [term for term in terms if term in text]
        if matched:
            groups.append(name)
            hits.extend(matched)
    phrases = [phrase for phrase in HIGH_IMPACT_SCOPE_PHRASES
               if phrase.lower() in text]
    hit = bool(phrases) or len(groups) >= 2
    detail = ""
    if hit:
        shown = list(dict.fromkeys(phrases[:3] + hits))[:6]
        detail = ("合同目标涉及" + "、".join(groups) + "范围（命中："
                  + "、".join(shown) + "）")
    return {"hit": hit, "groups": groups, "phrases": phrases, "detail": detail}


def intent_routing(state: dict) -> dict:
    """用户原始任务意图的路由事实：是否登记、来源、长度与指纹。

    只有 `start --intent`（或显式写入 `state.intent`）才算“已登记的原始
    意图”。`goal` 通常已经被整理成目标摘要，只能作为分类的补充文本，不能
    当成原始意图的替代证明；两者都不存在时，等级判定按无法可靠分类处理。
    """
    intent = _text(state.get("intent"))
    source = _text(state.get("intent_source"))
    if intent:
        source = source or "explicit"
    else:
        source = "missing"
    return {
        "available": bool(intent),
        "source": source,
        "chars": len(intent),
        "sha256": sha256_text(intent) if intent else "",
        "goal_fallback": bool(not intent and _text(state.get("goal"))),
    }


def task_complexity(state: dict, *, triggers: list[str] | None = None,
                    workspace: str = "") -> dict:
    """确定性的任务认知复杂度：只用状态事实，不调用任何模型。

    复杂度是**认知价值**的输入，不是风险等级的同义词：`risk=high` 是其中一个
    信号，`risk=medium`（默认值）本身不产生任何信号。低复杂度（0 个信号）＝简单/
    局部改动：认知默认 0 调用。1 个信号＝中等价值；2 个及以上＝高价值。

    `task_kind` 只是任务分类：未声明（standard）不再自动等于“需要认知”，是否
    调用仍由真实信号决定；只有显式声明为方案类任务时才构成规划价值。
    """
    codes: list[str] = []
    details: dict[str, str] = {}
    if triggers is None:
        # 调用方未显式传入时读取任务自己声明的触发因素：等级与信号不能因为
        # 某个调用点忘了传参而与建议层得出不同结论。
        triggers = declared_triggers(state)

    def add(code: str, detail: str) -> None:
        if code not in codes:
            codes.append(code)
            details[code] = detail

    kind = task_kind(state)
    non_simple = kind not in SIMPLE_TASK_KINDS
    risk = _text(state.get("risk")).lower()
    risk = "medium" if risk == "normal" else risk
    if risk == "high":
        add("risk-high", "task.risk=high")
    if kind in PLAN_KINDS:
        # 显式声明为方案类任务本身就是“自评不确定性”的声明：它表示存在多方案
        # 取舍、架构选择或需要比较的研究结论。默认 standard 不产生任何信号。
        add("plan-kind", f"任务类型={kind}（方案类）")
    requested = []
    for item in triggers or []:
        value = _text(item).lower()
        if value and value not in requested and value in ADMISSION_TRIGGERS:
            requested.append(value)
    if requested:
        add("declared-trigger", "触发因素：" + "、".join(requested))

    # 高影响范围与任务类型解耦：方案类任务已由 plan-kind 覆盖，其余类型（含
    # docs/mechanical）在合同文字表明规则/架构/协作影响时仍然进入中等复杂度。
    # 这里始终计算一次：它同时决定等级（T3）与信号，避免两处口径漂移。
    scope = high_impact_scope(state)
    if kind not in PLAN_KINDS and scope["hit"]:
        add("high-impact-scope", scope["detail"])

    actions = _action_list(state, plan_only=True)
    edges = _dependency_edges(actions)
    modules = _module_dirs(state, workspace)
    if len(actions) >= 4:
        add("multi-action", f"计划工作项 {len(actions)} 个")
    if edges >= 2:
        add("interdependent", f"工作项依赖边 {edges} 条")
    if len(modules) >= 2:
        add("multi-module", "证据目录：" + "、".join(modules[:4]))
    if any(_text(item.get("origin")) == "replan"
           or _text(item.get("id")).startswith("AUTO-REPLAN")
           for item in _action_list(state)):
        add("replan-history", "存在 AUTO-REPLAN 记录")
    if (state.get("closure") or {}).get("reopen_history"):
        add("reopened", "closure.reopen_history 非空")

    count = len(codes)
    level = "low" if count == 0 else ("medium" if count == 1 else "high")
    # ── T0–T3：认知价值等级（v9.12）───────────────────────────────────
    # 判定顺序固定，先排除真正机械的任务，再按影响面升级：
    #   T0 只有“显式简单类型 + 无任何信号 + 无高影响范围”才成立；
    #   T1 是其余无信号任务（含原始意图缺失、无法可靠分类的默认落点）；
    #   T3 由高影响范围、任务类型或声明触发因素决定；
    #   T2 是其余有信号任务（多方案/复杂/重要技术决策）。
    # `user-request` 不改变风险等级；它只保证用户要求的那次窗口不被过滤。
    stakes_triggers = [name for name in requested
                       if name in HIGH_STAKES_TRIGGERS]
    if kind in SIMPLE_TASK_KINDS and level == "low" and not scope["hit"]:
        tier = "T0"
        tier_reason = (f"显式简单类型 {kind} 且没有认知价值信号"
                       "（单步、机械、无实质方案取舍）")
    elif level == "low":
        tier = "T1"
        tier_reason = ("任务不是显式机械类型且没有中/高价值信号：按一次启动"
                       "判断处理（原始意图缺失或性质无法可靠分类时默认进入 T1）")
    elif scope["hit"]:
        tier = "T3"
        tier_reason = "高影响范围：" + (scope.get("detail") or "规则/架构/协作")
    elif kind in HIGH_STAKES_TASK_KINDS:
        tier = "T3"
        tier_reason = f"任务类型 {kind} 属于治理/架构/数据/产品方向等高影响范围"
    elif stakes_triggers:
        tier = "T3"
        tier_reason = "声明的触发因素属于高影响类别：" + "、".join(stakes_triggers)
    else:
        tier = "T2"
        tier_reason = ("存在多方案/复杂度/重要技术决策信号："
                       + "、".join(codes))
    # ── 评审优化强制认知（v9.17）───────────────────────────────────────
    # 评审优化任务是“用户要的正是评审+优化”的独立类别：无论等级（含 T0）都
    # 至少要有一次真实主模型 CONSULT/PLAN。这里只把 A 窗口强制加入 windows 并
    # 标注来源，等级本身保持原判定（等级用于归因，不是门禁）。
    review_opt = review_optimization(state)
    windows = list(TIER_WINDOWS[tier])
    if review_opt["hit"] and "A" not in windows:
        windows = ["A"] + windows
        if tier == "T0":
            tier_reason = (tier_reason +
                           "；但用户明确要求评审优化：强制启动一次 CONSULT"
                           "（不受等级限制）")
    understood = bool(actions) or bool(state.get("plans")) or \
        bool([item for item in state.get("evidence") or []
              if isinstance(item, dict) and not item.get("dropped")])
    return {
        "schema": COMPLEXITY_SCHEMA,
        "level": level,
        "tier": tier,
        "tier_reason": tier_reason,
        "windows": windows,
        "review_optimization": review_opt,
        "cognition_forced": bool(review_opt["hit"]),
        "intent": intent_routing(state),
        "signals": [{"code": code, "detail": details[code]} for code in codes],
        "signal_codes": codes,
        "task_kind": kind,
        "non_simple": non_simple,
        "counts": {
            "plan_actions": len(actions),
            "done_actions": len([item for item in actions
                                 if _text(item.get("status")) in TERMINAL_STATUSES]),
            "dependency_edges": edges,
            "modules": len(modules),
            "criteria": len((state.get("contract") or {}).get("criteria") or []),
            "evidence": len([item for item in state.get("evidence") or []
                             if isinstance(item, dict) and not item.get("dropped")]),
        },
        "readiness": {"understood": understood},
    }


def _record_mode(record: dict) -> str:
    """记录的模式：THINK 归入 CONSULT；CONSULT / PLAN / REVIEW 各自独立。"""
    mode = _text(record.get("mode")).upper()
    if mode == "REVIEW":
        return "REVIEW"
    if mode == "PLAN":
        return "PLAN"
    if mode == "CONSULT" or mode == "THINK":
        return "CONSULT"
    return "CONSULT" if record.get("advisory_id") else "REVIEW"


def _covers_contract(record: dict, contract_sha256: str) -> bool:
    """记录是否覆盖当前合同；历史记录缺少合同时按覆盖处理（宁可不重复付费）。"""
    recorded = _text(record.get("contract_sha256"))
    if not recorded:
        return True
    return recorded == _text(contract_sha256)


def _call_stage(record: dict) -> str:
    """记录所处的生命周期阶段；旧记录没有阶段时按 development 处理。"""
    return _text(record.get("stage")) or _text(record.get("phase")) \
        or "development"


def cognition_progress_key(state: dict) -> str:
    """阶段复盘的进度键：工作项状态、证据身份与条件状态的最小投影。

    同一进度下不重复建议阶段复盘；新增证据、工作项推进或条件变化后，才构成
    新的阶段成果。它只用于去重，不是证据摘要，也不进入门禁。
    """
    rows = {
        "actions": sorted([[str(item.get("id") or ""),
                            str(item.get("status") or "")]
                           for item in state.get("actions") or []
                           if isinstance(item, dict)]),
        "evidence": sorted(str(item.get("id") or "")
                           for item in state.get("evidence") or []
                           if isinstance(item, dict) and not item.get("dropped")),
        "criteria": sorted([[str(item.get("criterion_id") or ""),
                             str(item.get("status") or "")]
                            for item in
                            (state.get("contract") or {}).get("criteria") or []
                            if isinstance(item, dict)]),
    }
    return sha256_text(canonical_json(rows))


def _retry_trigger(new_codes: list[str]) -> str:
    if "risk-high" in new_codes or "replan-history" in new_codes:
        return "new-risk"
    if "reopened" in new_codes:
        return "scope-changed"
    return "new-evidence"


def has_substantive_progress(state: dict) -> bool:
    """是否存在实质工程进展：终态工作项、已核销条件或已登记证据。

    收口综合判断与覆盖率分母都用它，避免“刚建任务就谈收口”的空转咨询，也让
    “有实质进展的非简单任务”有一个可复核的口径。
    """
    if any(_text(item.get("status")) in TERMINAL_STATUSES
           for item in state.get("actions") or [] if isinstance(item, dict)):
        return True
    if any(_text(item.get("status")) == "met"
           for item in (state.get("contract") or {}).get("criteria") or []
           if isinstance(item, dict)):
        return True
    return bool([item for item in state.get("evidence") or []
                 if isinstance(item, dict) and not item.get("dropped")])


def declared_triggers(state: dict) -> list[str]:
    """任务声明的准入触发因素（唯一读取口径，避免建议与统计各取一次）。"""
    return [_text(item.get("name"))
            for item in state.get("admission_triggers") or []
            if isinstance(item, dict) and _text(item.get("name"))]


def plan_admission(state: dict, *, triggers: list[str] | None = None,
                   workspace: str = "") -> dict:
    """PLAN 准入的唯一判定口径（建议与覆盖率统计共用）。

    规划价值来自**复杂度信号或方案类任务类型**，不来自工作项数量本身：把“有 2 个
    工作项”当成自动规划理由，会让普通多步骤任务也产生认知义务。显式声明触发、
    依赖边、多模块、重规划历史等信号仍会提高复杂度（见 task_complexity）。
    """
    if triggers is None:
        # 调用方未显式传入时读取任务自己声明的触发因素：准入只有一个口径，
        # 不能因为调用方忘了传就漏掉“声明触发”这条信号。
        triggers = declared_triggers(state)
    profile = task_complexity(state, triggers=triggers, workspace=workspace)
    actions = _action_list(state, plan_only=True)
    planned = len(actions)
    done = len([item for item in actions
                if _text(item.get("status")) in TERMINAL_STATUSES])
    understood = bool(profile["readiness"]["understood"])
    kind = profile["task_kind"]
    tier = profile.get("tier") or "T1"
    required = tier in ("T2", "T3")
    return {
        "required": bool(required and understood),
        "understood": understood,
        "tier": tier,
        "tier_reason": profile.get("tier_reason") or "",
        "windows": list(profile.get("windows") or TIER_WINDOWS[tier]),
        "level": profile["level"],
        "task_kind": kind,
        "planned": planned,
        "done": done,
        "non_simple": bool(profile.get("non_simple")),
        "review_optimization": profile.get("review_optimization")
        or review_optimization(state),
        "reason": (f"认知等级 {tier}：需要调查后的方案规划" if required
                   else f"认知等级 {tier}：不需要自动规划窗口"),
    }


def cognition_event_snapshot(state: dict) -> dict:
    """事件判据的确定性快照，用于与上次认知调用比较是否出现新的认知对象。

    只使用状态里已有的可归因事实：台账中复现的 finding、曾经 met 又被回退的
    条件、重规划工作项、显式登记的决策、阻塞状态与重复失败阶段、合同指纹、风险
    等级、重开次数。它不读 history，也不把普通步骤或证据数量当作认知价值。
    """
    ledger = state.get("finding_ledger") or {}
    regressed = sorted(
        str(item.get("finding_id") or "")
        for item in (ledger.get("items") or [])
        if isinstance(item, dict) and _text(item.get("status")) == "regressed")
    met = sorted(
        str(item.get("criterion_id") or "")
        for item in (state.get("contract") or {}).get("criteria") or []
        if isinstance(item, dict) and _text(item.get("status")) == "met")
    replans = sorted(
        str(item.get("id") or "")
        for item in state.get("actions") or []
        if isinstance(item, dict)
        and (_text(item.get("origin")) == "replan"
             or str(item.get("id") or "").startswith("AUTO-REPLAN")))
    decisions = sorted(
        str(item.get("decision_id") or f"D{index + 1}")
        for index, item in enumerate(state.get("decisions") or [])
        if isinstance(item, dict))
    # Block facts are normalized and keyed by stable block ID. Status transitions
    # (active, changed reason/needs, resolved) are compared to the last 认知 snapshot.
    blocks = []
    for item in state.get("blocks") or []:
        if not isinstance(item, dict):
            continue
        block_id = _text(item.get("block_id"))
        if not block_id:
            continue
        blocks.append({
            "block_id": block_id,
            "scope": _text(item.get("scope")),
            "work_items": sorted(set(_text(value) for value in
                                      item.get("work_items") or [] if _text(value))),
            "criteria": sorted(set(_text(value) for value in
                                   item.get("criteria") or [] if _text(value))),
            "reason": " ".join(_text(item.get("reason")).split()),
            "needs": " ".join(_text(item.get("needs")).split()),
            "active": not bool(item.get("resolved_at")),
        })
    blocks.sort(key=lambda item: item["block_id"])
    # Failures are bucketed by episode, not raw retry count, to avoid firing on
    # every retry. Rerun starts a new episode; the 2nd and 3rd+ failures matter.
    failures = []
    for item in state.get("actions") or []:
        if not isinstance(item, dict):
            continue
        streak = max(0, int(item.get("fail_streak") or 0))
        if streak < 2:
            continue
        failures.append({
            "id": _text(item.get("id")),
            "episode": max(0, int(item.get("rerun_count") or 0)),
            "bucket": "2" if streak == 2 else "3+",
            "status": _text(item.get("status")),
        })
    failures.sort(key=lambda item: (item["id"], item["episode"]))
    reopen_seq = len((state.get("closure") or {}).get("reopen_history") or [])
    risk = _text(state.get("risk")).lower()
    return {
        "regressed": regressed,
        "met": met,
        "replans": replans,
        "decisions": decisions,
        "blocks": blocks,
        "failures": failures,
        "contract_sha256": _text(state.get("contract_sha256")),
        "risk": "medium" if risk == "normal" else risk,
        "reopen_seq": reopen_seq,
    }


def closure_key(state: dict) -> str:
    """收口判断的去重键：合同指纹 + 重开次数（一次收口周期一个键）。

    合同修订或重开会开启新的收口周期，旧收口结论不再覆盖新周期；除此之外不
    因证据增删或时间推移重复付费。调用记录与建议使用同一个函数，避免两处口径
    漂移导致“刚收口完又建议收口”。
    """
    snapshot = cognition_event_snapshot(state)
    return sha256_text(canonical_json(
        [snapshot["contract_sha256"], snapshot["reopen_seq"]]))[:16]


def _new_items(current: list[str], previous: list[str]) -> list[str]:
    known = set(previous or [])
    return [item for item in current if item not in known]


def cognition_events(state: dict, snapshot: dict, last: dict | None) -> list[dict]:
    """当前成立的生命周期事件及其“是否新增”。

    `last` 是上一次认知调用保存的事件快照。没有快照的旧记录退回复杂度信号口径，
    避免升级后对同一认知对象重复付费。
    """
    rows: list[dict] = []
    previous = last if isinstance(last, dict) else None
    if previous is None:
        return rows
    new_regressed = _new_items(snapshot["regressed"],
                               list(previous.get("regressed") or []))
    # 曾经 met 的条件回退：既有结论被推翻，这是实质证据变化，不是普通进展。
    invalidated = [cid for cid in (previous.get("met") or [])
                   if cid not in set(snapshot["met"])]
    if new_regressed or invalidated:
        parts = []
        if new_regressed:
            parts.append("修复后复现的 finding：" + "、".join(new_regressed))
        if invalidated:
            parts.append("回退为未核销的完成条件：" + "、".join(sorted(invalidated)))
        rows.append({
            "code": "material-evidence-change",
            "instance": sha256_text(canonical_json(
                [new_regressed, sorted(invalidated)]))[:16],
            "detail": "；".join(parts),
            "facts": {"regressed": new_regressed,
                      "invalidated": sorted(invalidated)},
        })
    previous_blocks = {str(item.get("block_id")): item
                       for item in previous.get("blocks") or []
                       if isinstance(item, dict) and item.get("block_id")}
    # 只有“仍未解除的阻塞”构成认知事件：新增阻塞、阻塞条件被改写、已解除的阻塞
    # 重新生效都会改变可推进边界。单纯解除不触发——它意味着被冻结的工作恢复，
    # 由主代理按既有计划继续推进，不需要认知再判断一次，否则每次解除阻塞都会
    # 制造一次重复付费。
    block_changes = []
    for current in snapshot.get("blocks") or []:
        if not current.get("active"):
            continue
        block_id = str(current.get("block_id") or "")
        old = previous_blocks.get(block_id)
        if old is None or old != current:
            block_changes.append(current)
    if block_changes:
        rows.append({
            "code": "blockage-change",
            "instance": sha256_text(canonical_json(block_changes))[:16],
            "detail": "未解除阻塞发生实质变化：" + "、".join(
                item["block_id"] for item in block_changes),
            "facts": {"blocks": block_changes},
        })
    previous_failures = {str(item.get("id")) + ":" +
                         str(item.get("episode")): item
                         for item in previous.get("failures") or []
                         if isinstance(item, dict)}
    new_failures = [item for item in snapshot.get("failures") or []
                    if previous_failures.get(
                        str(item.get("id")) + ":" +
                        str(item.get("episode"))) != item]
    if new_failures:
        rows.append({
            "code": "repeated-work-failure",
            "instance": sha256_text(canonical_json(new_failures))[:16],
            "detail": "工作项进入重复失败阶段：" + "、".join(
                item["id"] for item in new_failures),
            "facts": {"failures": new_failures},
        })
    new_decisions = _new_items(snapshot["decisions"],
                               list(previous.get("decisions") or []))
    if new_decisions:
        rows.append({
            "code": "decision-point",
            "instance": sha256_text(canonical_json(new_decisions))[:16],
            "detail": "新出现的未决决策窗口：" + "、".join(new_decisions),
            "facts": {"decision_ids": new_decisions},
        })
    if snapshot["risk"] == "high" and previous.get("risk") != "high":
        rows.append({
            "code": "risk-escalation", "instance": "high",
            "detail": "任务风险等级上升到 high",
            "facts": {"previous_risk": previous.get("risk") or ""},
        })
    new_replans = _new_items(snapshot["replans"],
                             list(previous.get("replans") or []))
    if new_replans:
        rows.append({
            "code": "replan-history",
            "instance": sha256_text(canonical_json(new_replans))[:16],
            "detail": "出现重规划工作项：" + "、".join(new_replans),
            "facts": {"replans": new_replans},
        })
    if snapshot["contract_sha256"] and previous.get("contract_sha256") \
            and snapshot["contract_sha256"] != previous["contract_sha256"]:
        rows.append({
            "code": "scope-changed",
            "instance": snapshot["contract_sha256"][:16],
            "detail": "合同指纹变化：旧结论不再覆盖当前合同",
            "facts": {"contract_sha256": snapshot["contract_sha256"]},
        })
    if int(snapshot["reopen_seq"]) > int(previous.get("reopen_seq") or 0):
        rows.append({
            "code": "reopened",
            "instance": f"reopen-{int(snapshot['reopen_seq'])}",
            "detail": f"任务第 {int(snapshot['reopen_seq'])} 次重开",
            "facts": {"reopen_seq": int(snapshot["reopen_seq"])},
        })
    return rows


def _signals_to_events(codes: list[str]) -> list[dict]:
    """旧记录没有事件快照时的兼容口径：把升级型信号映射成同义事件。"""
    rows = []
    for code in codes:
        event = {"risk-high": "risk-escalation",
                 "replan-history": "replan-history",
                 "reopened": "reopened"}.get(code)
        if event:
            rows.append({"code": event, "instance": code,
                         "detail": COGNITION_EVENTS[event], "facts": {}})
    return rows


def _advice_command(mode: str, *, second_round: bool, trigger: str,
                    stage: str = "") -> str:
    if mode == "REVIEW":
        command = ("copilot_dispatch.py cognition-review --state <state> "
                   "--materials <materials.md>")
    elif mode == "PLAN":
        command = ("copilot_dispatch.py cognition-plan --state <state> "
                   "--materials <materials.md> "
                   "--question <本次需要规划判断的事项>")
    else:
        stage_value = stage or "development"
        command = ("copilot_dispatch.py cognition-consult --state <state> "
                   "--materials <materials.md> --stage " + stage_value +
                   " --question <本次真正需要认知判断的事项>")
    if second_round:
        command += f" --force --trigger {trigger} --reason <为什么需要再判断>"
    return command


def cognition_advice(state: dict, *, calls: list[dict] | None = None,
               triggers: list[str] | None = None, gates_passed: bool = False,
               closure_ready: dict | None = None,
               user_request: bool = False, review_requested: bool = False,
               workspace: str = "", required_model: str = "") -> dict:
    """认知默认认知生命周期建议（只读建议，不是门禁，也不派生工作项）。

    `required_model` 是评审优化强制义务应固化的规范模型标识（由调度层经
    `cognition_call.primary_model_identity()` 注入）。它只参与“强制义务的覆盖
    判定”，不是模型路由参数：建议层仍然不接触 Provider/凭据。

    生命周期与调用策略（事件驱动，认知按价值触发）：

    1. T0（显式机械类型、无信号、无高影响范围）→ 0 调用；文件类型本身不能
       把规则/架构类任务压成 T0（高影响范围优先判定）。
    2. A 启动：T1/T2/T3 的非简单任务 → 一次 CONSULT；普通局部修复不因任务
       未声明类型就自动调用，但“无法可靠分类”时默认落在 T1 而不是静默跳过。
    3. B 规划：T2/T3 任务已形成现场事实且存在实质方案决策 → 一次 PLAN；
       准入由等级决定，不由工作项数量单独决定。
    4. C 执行期：出现可归因的新事件（实质证据变化、决策点、风险上升、重规划、
       合同修订、重开）→ 追加 CONSULT；普通证据追加与常规进展不触发。
    5. D 里程碑：**不再自动生成**。需要阶段复盘时由 ZCode 自行判断并手动发起
       `cognition-consult --stage stage`；没有自动义务、也不进入覆盖率分母。
    6. E 收口：T2/T3 且已有实质进展的任务在最终验证后 → 收口综合判断（按收口
       周期去重）；认知不拥有 PASS 批准权，也不是门禁。
    7. REVIEW 只由用户明确要求，不由阶段或风险自动派生。

    输出中的 `family` / `event` / `instance` / `level` 是调度层持久化“义务”的稳定
    身份：同一 (合同, family, event, instance) 只应存在一个义务，重复评估只会
    刷新同一个义务，不会产生新的付费对象。这里不设调用次数上限。
    """
    profile = task_complexity(state, triggers=triggers, workspace=workspace)
    if user_request:
        # 用户显式要求是最高优先级事实：不受复杂度判断限制，但仍只是 advisory。
        codes = list(profile["signal_codes"])
        if "user-request" not in codes:
            codes.append("user-request")
            profile["signals"].append({"code": "user-request",
                                       "detail": COMPLEXITY_SIGNALS["user-request"]})
        profile["signal_codes"] = codes
        profile["level"] = "high"

    completed = [item for item in calls or []
                 if isinstance(item, dict) and item.get("status") == "completed"]
    contract_sha = _text(state.get("contract_sha256"))
    same = [item for item in completed if _covers_contract(item, contract_sha)]
    consult_calls = [item for item in same if _record_mode(item) == "CONSULT"]
    plan_calls = [item for item in same if _record_mode(item) == "PLAN"]
    review_calls = [item for item in same if _record_mode(item) == "REVIEW"]
    covered = {
        "CONSULT": bool(consult_calls),
        "PLAN": bool(plan_calls),
        "REVIEW": bool(review_calls),
    }
    # 评审优化任务：CONSULT 覆盖率只认“真实主模型答复”，兜底降级/替代模型不算
    # 覆盖。判定走唯一权威函数（`obligation_answer_is_primary`）：它同时要求
    # `required_model` 已固化、实际模型与之一致、无 fallback、任务归属一致。
    review_opt = dict(profile.get("review_optimization")
                      or review_optimization(state))
    review_opt_hit = bool(review_opt.get("hit"))
    primary_model = _text(required_model)
    review_opt["required_model"] = primary_model if review_opt_hit else ""
    primary_probe = {"require_primary_model": True,
                     "required_model": primary_model,
                     "task_id": _text(state.get("task_id"))}
    genuine_consult_calls = [item for item in consult_calls
                             if obligation_answer_is_primary(primary_probe, item)]
    # v9.30.1：评审优化要求的“独立评审”由 REVIEW 兑现（CONSULT/PLAN 归 Dot 的
    # 生命周期判断，Copilot 不自动派生）。历史任务已由**真实主模型 CONSULT** 满足
    # 的，仍然算覆盖（只读兼容，不再重复付费），但不作为新任务的默认路径。
    genuine_review_calls = [item for item in review_calls
                            if obligation_answer_is_primary(primary_probe, item)]
    review_opt_covered = bool(genuine_review_calls or genuine_consult_calls)
    # A 窗口是否已被满足：评审优化任务由独立 REVIEW（或历史主模型 CONSULT）满足，
    # 普通任务由 CONSULT 满足。两者不能互相顶替，否则会多付一次调用。
    a_window_covered = review_opt_covered if review_opt_hit else covered["CONSULT"]
    # 兼容旧输出：历史 THINK 记录视为 CONSULT 已覆盖。
    covered["THINK"] = covered["CONSULT"]
    # CLI 的 single_round_decision 按“同模式是否有任何已完成记录”要求 --force，
    # 不按合同过滤。建议命令必须与真实准入一致，否则合同修订后给出的命令会被
    # 直接拒绝（cognition_review_requires_reason）。
    attempted = {mode: any(_record_mode(item) == mode for item in completed)
                 for mode in ("CONSULT", "PLAN", "REVIEW")}
    last_consult = None
    if consult_calls:
        last_consult = max(consult_calls,
                           key=lambda item: _text(item.get("created_at")))
    # 事件基线必须取“最近一次真实判断”，即使它是在旧合同下做的：合同修订正是
    # 靠与旧基线比较才能判为 scope-changed。只按覆盖过滤会让修订后的第一次判断
    # 退回“启动 CONSULT”，事件永远无法识别。
    baseline = last_consult
    if baseline is None:
        everything = [item for item in completed
                      if _record_mode(item) == "CONSULT"]
        if everything:
            baseline = max(everything,
                           key=lambda item: _text(item.get("created_at")))
    same_signals: set[str] = set()
    if baseline is not None and "complexity_signals" in baseline:
        same_signals = {_text(code)
                        for code in baseline.get("complexity_signals") or []}
    # 旧记录没有信号快照时不做差异判断：按“已覆盖”处理，避免升级后重复付费。
    new_codes: list[str] = []
    if same_signals:
        new_codes = [code for code in profile["signal_codes"]
                     if code in COGNITION_ESCALATION_SIGNALS
                     and code not in same_signals]
    # 事件是调度层与复用层的共同依据：快照只取可归因事实；旧记录缺快照时按
    # 升级型信号映射同义事件，保持升级后不重复付费。
    snapshot = cognition_event_snapshot(state)
    events = cognition_events(state, snapshot,
                        (baseline or {}).get("cognition_event_snapshot"))
    if not events and new_codes:
        events = _signals_to_events(new_codes)
    new_events = [str(item.get("code") or "") for item in events]
    level = profile["level"]
    tier = profile.get("tier") or "T1"
    tier_windows = list(profile.get("windows") or TIER_WINDOWS[tier])
    kind = profile["task_kind"]
    actions = _action_list(state, plan_only=True)
    planned = len(actions)
    done = len([item for item in actions
                if _text(item.get("status")) in TERMINAL_STATUSES])
    all_done = planned > 0 and done == planned
    understood = bool(profile["readiness"]["understood"])
    # PLAN 准入走唯一口径（plan_admission），覆盖率统计复用同一函数。
    plan_required = plan_admission(
        state, triggers=triggers, workspace=workspace)["required"]
    # 收口综合判断只对“有实质工程进展”的非简单任务有认知价值。
    progressed = has_substantive_progress(state)
    closure_cycle = closure_key(state)
    # E 阶段准入＝最终工程验证完成（统一由 governance.closure_readiness 判定）。
    # 缺省时沿用旧的 `gates_passed` 口径，只为历史调用点兼容；调度链路一律传入。
    readiness = closure_ready if isinstance(closure_ready, dict) else {}
    final_verified = (bool(readiness.get("ready")) if readiness
                      else bool(gates_passed))
    verification_digest = _text(readiness.get("digest"))
    # 收口判断按“最终验证摘要”去重：同一份最终验证不重复付费；验证事实变化
    # （新增条件证据、重跑测试报告、工作项结果变化）打开新的收口判断窗口。
    closure_consulted = any(
        _call_stage(item) == "closure"
        and (
            (_text(item.get("final_verification_digest")) and verification_digest
             and _text(item.get("final_verification_digest")) == verification_digest)
            or (not _text(item.get("final_verification_digest"))
                and _text(item.get("closure_key") or closure_cycle) == closure_cycle))
        for item in consult_calls)
    # 本收口周期（合同 + 重开次数）是否已经有收口判断。收口判断已经综合了方案与
    # 阶段成果，之后再补 B 规划属于对同一认知对象重复付费；只有升级型事件（C）或
    # 新的最终验证摘要（E）可以打开新窗口。
    closure_cycle_consulted = any(
        _call_stage(item) == "closure"
        and _text(item.get("closure_key") or closure_cycle) == closure_cycle
        for item in consult_calls)
    base = {
        "schema": COGNITION_ADVICE_SCHEMA,
        "task_kind": kind,
        "tier": tier,
        "windows": tier_windows,
        "intent": intent_routing(state),
        "complexity": profile,
        "review_optimization": review_opt,
        "cognition_forced": bool(profile.get("cognition_forced")),
        # 强制义务必须固化的规范模型标识（评审优化任务非空）；调度层原样写入
        # 义务，核销时与该身份逐字比对。
        "required_model": primary_model if review_opt_hit else "",
        "reuse_primary_ok": (not review_opt_hit) or review_opt_covered,
        "covered": covered,
        "new_signals": new_codes,
        "new_events": new_events,
        "events": events,
        "second_round": bool(last_consult is not None),
        "trigger": _retry_trigger(new_codes) if last_consult is not None else "",
        "action": "none",
        "recommended_action": "not_needed",
        "mode": "",
        "phase": "none",
        "stage": "",
        "family": "",
        "event": "",
        "instance": "",
        "level": "",
        "final_verification_digest": "",
        "question": "",
        "reason": "",
        "command": "",
    }
    if bool((state.get("closure") or {}).get("closed")):
        base["reason"] = "任务已收口：不再建议新的认知调用（需继续时先由用户授权 reopen）。"
        return base
    if any(not block.get("resolved_at") and not block.get("work_items")
           for block in state.get("blocks") or [] if isinstance(block, dict)):
        # 任务级阻塞只能由用户补齐授权/决策/资源解除；认知不提供本地事实，也不能
        # 解除阻塞。项级阻塞只冻结对应工作项，其余工作照常推进，不因此停用认知。
        base["reason"] = ("任务处于 BLOCKED：先解除授权/决策/资源缺口；认知不提供本地事实，"
                          "也不能替代用户决定。")
        return base
    if tier == "T0" and not events and not user_request and not review_requested \
            and not review_opt_hit:
        # T0：显式机械类型、无信号、无高影响范围，保持 0 调用。风险等级默认
        # medium 不构成信号，也不单独触发任何阶段（见 task_complexity）。
        # 升级型事件（重大失败、方案被推翻、风险或范围变化）仍然放行：它们本身
        # 就是“值得再判断一次”的可归因事实。评审优化任务（review_opt_hit）不在
        # 此列：它不受等级限制，必须拿到一次真实主模型答复。
        base["reason"] = (f"认知等级 {tier}（{profile.get('tier_reason') or '简单/机械任务'}）："
                          "主代理自检、diff 与必要测试闭环，认知保持 0 调用；"
                          "需要时可手动发起咨询。")
        return base

    def command_for(mode: str, stage: str, trigger: str) -> str:
        return _advice_command(
            mode, second_round=attempted[mode],
            trigger=trigger or "new-evidence", stage=stage)

    if review_requested:
        if covered["REVIEW"] and not new_codes:
            base.update({
                "action": "reuse", "mode": "REVIEW",
                "reason": "用户要求的独立复核已覆盖当前合同：直接复用，不重复调用。",
            })
            return base
        # 只有已有 REVIEW 才是第二轮；已有 CONSULT 不要求 REVIEW 带 --force。
        base["second_round"] = attempted["REVIEW"]
        base["trigger"] = ("new-risk" if new_codes else "user-request") \
            if attempted["REVIEW"] else ""
        base.update({
            "action": "review", "recommended_action": "recommended",
            "mode": "REVIEW", "phase": "review", "stage": "review",
            "reason": ("用户明确要求独立复核：执行一次认知 REVIEW（advisory）；"
                       "结论仍是建议，不构成收口门禁。"),
            "command": _advice_command(
                "REVIEW", second_round=attempted["REVIEW"],
                trigger="new-risk" if new_codes else "user-request"),
        })
        return base

    # ── 评审优化：A 义务未由真实主模型答复前，任何事件入口都先补齐 A ──────
    # v9.17.1 修复 P1-A：此前 A 分支要求 `not events` 且排在 E 之后，导致评审
    # 优化任务从 C（已有事件）或 E（已到收口）进入时根本不会产生 A 义务，C/E
    # 就替代了“必须完成的 A”。这里把 A 提到 E/C 之前作为唯一不变量：只要 A 还没
    # 被真实主模型答复覆盖，就先返回 A；C/B/E 会在 A 满足后的后续评估中照常出现。
    # 用户明确要求的正式 REVIEW 不受影响（上面的 review_requested 分支已返回）。
    # v9.30.1：评审优化要求的是**独立评审**，义务模式因此是 REVIEW 而不是 CONSULT
    # ——CONSULT/PLAN 属于 Dot 的生命周期判断，Copilot 不再替 Dot 派生。是否真的
    # 允许发起这次 REVIEW，由调用边界的授权判定决定（本建议层不产生授权）。
    if review_opt_hit and not review_opt_covered:
        stage = "review"
        if attempted["REVIEW"]:
            trigger = "user-request" if user_request else "scope-changed"
        else:
            trigger = ""
        base["second_round"] = attempted["REVIEW"]
        base["trigger"] = trigger
        base.update({
            "action": "review", "recommended_action": "recommended",
            "mode": "REVIEW", "phase": "review", "stage": stage,
            "family": "A", "event": "startup", "level": "recommended",
            "instance": sha256_text(canonical_json(
                [snapshot["contract_sha256"], "startup"]))[:16],
            "question": question_for("startup", base),
            "reason": ("评审优化任务（来源：" + str(review_opt.get("source") or "intent")
                       + "）：A 窗口尚未得到真实主模型的独立评审，先建立/补齐这条"
                       "强制义务（兜底降级、替代模型与复用降级都不算）；是否允许"
                       "发起由调用边界按用户授权判定。结论仍是 advisory，不进入 "
                       "Finding 台账、不改 G1–G3。"),
            "command": command_for("REVIEW", stage, trigger),
            "review_optimization_required": True,
            "require_primary_model": True,
            "required_model": primary_model,
        })
        return base

    # ── 阶段 E：收口前综合判断 ──────────────────────────────────────────
    # 准入只有一条：最终工程验证真的完成（`closure_readiness`）。工作项刚好全部
    # 终态、条件尚未核销或必要测试没有验证痕迹时，E 保持待执行而不是拿不完整的
    # 材料去问收口问题。仍未处理的动态事件优先于收口判断。
    if final_verified:
        if not closure_consulted and progressed and tier in ("T2", "T3"):
            # 收口综合判断只对“T2/T3 且确有进展”的任务成立。等级来自真实信号
            # （高风险是其中一个信号），不由 risk 标签单独决定。
            recommended = "recommended"
            event = "closure"
            trigger = _retry_trigger(new_codes) if new_codes else "stage-result"
            base["second_round"] = True
            base["trigger"] = trigger
            base.update({
                "action": "consult", "recommended_action": recommended,
                "mode": "CONSULT", "phase": "closure", "stage": "closure",
                "family": "E", "event": event, "level": recommended,
                "instance": verification_digest or closure_cycle,
                "final_verification_digest": verification_digest,
                "question": question_for(event, base),
                "reason": ("最终工程验证已完成（工作项终态、条件核销、证据与必要"
                           "测试齐备）：在收口前做一次认知收口综合判断（目标达成"
                           "情况、重要遗漏与剩余风险）；工程验收仍由 ZCode 依据真实"
                           "证据完成。"),
                "command": command_for("CONSULT", "closure", trigger),
            })
            return base
        if closure_consulted:
            base.update({
                "action": "reuse", "mode": "CONSULT",
                "reason": ("当前最终验证摘要已有收口判断且没有新的升级型事件：直接"
                           "复用，不重复调用。"),
            })
            return base
        base["reason"] = ("任务没有实质工程进展或复杂度不足：不因阶段自动调用 "
                          "认知，继续按本地证据收口。")
        return base

    # ── 阶段 A：有认知价值的非简单任务在启动时 CONSULT ──────────────────
    # 已有可归因的新事件时走 C（合同修订会让旧结论不再“覆盖”，但语境已经从
    # 启动变成范围变化，问题也应问“哪些旧结论仍成立”而不是“重新理解任务”）。
    # 没有中/高价值信号（level=low）时不会走到这里：普通局部修复不因“任务未声明
    # 为简单类型”就自动产生启动义务。
    if not a_window_covered and not events and tier != "T0":
        stage = "understanding" if not understood else "development"
        if attempted["CONSULT"]:
            trigger = "user-request" if user_request else "scope-changed"
        else:
            trigger = ""
        base["second_round"] = attempted["CONSULT"]
        base["trigger"] = trigger
        base.update({
            "action": "consult", "recommended_action": "recommended",
            "mode": "CONSULT", "phase": stage, "stage": stage,
            "family": "A", "event": "startup", "level": "recommended",
            "instance": sha256_text(canonical_json(
                [snapshot["contract_sha256"], "startup"]))[:16],
            "question": question_for("startup", base),
            "reason": (f"认知等级 {tier}（{profile.get('tier_reason') or '存在实质认知价值'}）："
                       "建议在启动阶段做一次 CONSULT，确认目标理解、关键矛盾、"
                       "初步策略与主要风险；随后由 ZCode 自主调查并核实。"),
            "command": command_for("CONSULT", stage, trigger),
        })
        if user_request:
            base["reason"] = ("用户明确要求认知判断：直接调用一次 CONSULT；"
                              "不受复杂度判断限制。")
        return base
    if user_request:
        base["second_round"] = attempted["CONSULT"]
        base["trigger"] = "user-request"
        base.update({
            "action": "consult", "recommended_action": "recommended",
            "mode": "CONSULT", "phase": "development", "stage": "development",
            "family": "C", "event": "decision-point", "level": "recommended",
            "instance": "user-request",
            "question": question_for("decision-point", base),
            "reason": ("用户明确要求再次认知判断：按用户要求调用一次（advisory）；"
                       "结论不构成门禁。"),
            "command": command_for("CONSULT", "development", "user-request"),
        })
        return base

    # ── 阶段 C：执行期按新增事件动态追加 CONSULT ────────────────────────
    # 事件来自可归因事实（结论被推翻、复现、决策窗口、风险上升、重规划、
    # 合同修订、重开）。普通证据追加、备注变化、常规验收进展不在这里出现。
    # 事件非空本身就要求“已有一次真实判断作为基线”，因此不再额外要求当前合同
    # 已被覆盖：合同修订后的第一次判断正属于这一类。
    if events:
        row = events[0]
        trigger = COGNITION_EVENT_TRIGGERS.get(row["code"], "new-evidence")
        base["second_round"] = True
        base["trigger"] = trigger
        base.update({
            "action": "consult", "recommended_action": "recommended",
            "mode": "CONSULT", "phase": "development", "stage": "development",
            "family": "C", "event": row["code"], "level": "recommended",
            "instance": str(row.get("instance") or ""),
            "question": question_for(str(row["code"]), base),
            "reason": ("出现新的认知事件（" + str(row.get("detail") or row["code"])
                       + "）：建议追加一次动态 CONSULT，判断是否调整方案、优先级"
                       "或风险策略。"),
            "command": command_for("CONSULT", "development", trigger),
        })
        return base

    # ── 阶段 B：调查后默认 PLAN（方案比较 / 重要取舍 / 实施优先级）──────
    # 已到收口或全部工作项完成时不再补规划：此时收口综合判断价值更高。
    if not covered["PLAN"] and plan_required and understood \
            and not (gates_passed or all_done) and not closure_cycle_consulted:
        trigger = "scope-changed" if attempted["PLAN"] else ""
        base["second_round"] = attempted["PLAN"]
        base["trigger"] = trigger
        base.update({
            "action": "plan", "recommended_action": "recommended",
            "mode": "PLAN", "phase": "planning", "stage": "planning",
            "family": "B", "event": "plan-needed", "level": "recommended",
            "instance": sha256_text(canonical_json(
                [snapshot["contract_sha256"], "plan-needed"]))[:16],
            "question": question_for("plan-needed", base),
            "reason": ("已形成现场事实且任务包含多步骤、多方案或重要决策："
                       "建议调用一次认知 PLAN 比较方案、确定优先级与验收关注点；"
                       "最终技术方案仍由 ZCode 决定。"),
            "command": command_for("PLAN", "planning", trigger),
        })
        return base

    # ── 阶段 D：已退役（不再自动生成里程碑复盘义务）─────────────────────
    # 阶段复盘属于“由 ZCode 按实际问题决定”的可选判断，不再作为生命周期节点：
    # 需要时手动执行 `cognition-consult --stage stage`。取消自动生成后，普通进度
    # 推进不会再制造 D 窗口，也不会在收口时被记成漏调；历史 state 里的 D 义务
    # 只读兼容（仍可展示、结算与统计）。

    base.update({
        "action": "reuse", "mode": "CONSULT",
        "reason": ("本收口周期已有收口综合判断且没有新的升级型事件：不再追加规划、"
                   "里程碑或收口判断，直接复用既有结论。"
                   if closure_cycle_consulted else
                   "同一合同已有有效认知结论且没有新的升级型事件：直接复用，"
                   "不重复调用。"),
    })
    return base


def question_for(event: str, advice: dict | None = None) -> str:
    """按生命周期窗口给出本次真正需要判断的事项（确定性模板，不含自由文本）。

    它只是调用时的默认问题：主代理可以覆盖。问题必须落在“需要判断什么”上，
    而不是要求认知复述已知事实。
    """
    code = _text(event) or "startup"
    return {
        "startup": ("在开始实施前，请判断：任务目标与隐含需求是否理解完整？问题本质与"
                    "关键矛盾是什么？有哪些重要业务约束、初步策略与主要风险？调查应"
                    "从哪些重点与优先级入手？"),
        "plan-needed": ("调查已形成现场事实。请比较可行方案与关键取舍，给出实施顺序、"
                        "阶段优先级与验收关注点，并指出最容易被忽略的失败模式。"),
        "material-evidence-change": ("出现可能改变原有判断的新事实（见材料中的实质变化"
                                     "与触发事实）。请判断它是否推翻原方案或既有结论，"
                                     "需要怎样调整方案、优先级或风险策略。"),
        "decision-point": ("出现了需要取舍的决策点。请比较可选方案的收益、代价与风险，"
                           "说明取舍依据、不可逆性，以及需要用户决定的事项。"),
        "risk-escalation": ("任务风险等级实质上升。请判断新的风险来源与影响范围，"
                            "以及是否应调整方案、验证强度或暂停某些动作。"),
        "replan-history": ("原方案已失效并进入重新规划。请判断失败的根因、必须放弃的"
                           "假设，以及实质不同的替代路线与验收方式。"),
        "blockage-change": ("未解除的阻塞发生了实质变化（见材料中的阻塞与触发事实）。"
                            "请判断：新的阻塞是否改变了可推进边界与优先顺序？哪些"
                            "判断必须等用户补齐授权/决策/资源后才能做出？剩余工作"
                            "应如何重排才不空转？"),
        "repeated-work-failure": ("同一工作项连续失败，原方案可能已经失效。请判断："
                                  "这些失败是否指向共同的更深根因？哪些假设已被证伪？"
                                  "应当放弃还是修正原方案？下一步最有价值的一次验证"
                                  "是什么？"),
        "scope-changed": ("目标、范围或合同发生实质变化。请判断旧结论哪些仍成立、哪些"
                          "已被推翻，以及新范围下的优先顺序与主要风险。"),
        "reopened": ("任务已重新打开。请判断重开的真实原因、旧结论的适用范围，"
                     "以及为避免再次返工应补充的验证。"),
        "milestone": ("重要阶段成果已完成。请复盘：是否偏离原目标？原方案是否仍成立？"
                      "是否有遗漏或新风险？下一阶段的重点与优先级是什么？"),
        "closure": ("最终工程验证已完成，进入收口综合判断。请只回答有判断价值的部分："
                    "1) 用户的真实目标是否达成，而不只是测试与自检通过（测试通过不等于"
                    "业务成功，请指出两者可能不一致的地方）？"
                    "2) 完成条件是否逐条真正满足，是否存在只靠措辞、测试选择或范围缩小"
                    "而“名义满足”的条件？完成条件本身是否漏掉了目标必需项？"
                    "3) 实际改动是否就是任务要求的那件事：有无未声明的范围偏移、临时"
                    "代码，或只在测试路径生效的行为？"
                    "4) 已有证据是否真正支持结论，哪些结论仍只是推断？"
                    "5) 是否仍存在足以推翻“已完成”的关键风险、遗漏或反例——什么情况下"
                    "这次 PASS 会是假 PASS？"
                    "6) 若继续投入，最值得优先补充的一次验证是什么？"),
    }.get(code, COGNITION_EVENTS.get(code) or "请判断本次最需要澄清的事项。")


# ── 主动议程：认知可选输出的“需要主代理注意的认知事项” ────────────────────
# 议程不是工作项、不是门禁，也不进入计划 SHA：它只把认知认为最该被注意的认知
# 问题压缩成短短几条，避免长计划或工程指令挤占 ZCode 的工程上下文。类型固定
# 是为了让 Copilot 能确定性去重与展示，而不是让认知输出自由格式。
AGENDA_KINDS = {
    "core-question": "本次最需要回答的实质问题",
    "wrong-premise": "可能的错误前提或隐藏假设",
    "missing-risk": "容易遗漏的关键风险",
    "completion-gap": "完成条件可能缺少的部分",
    "decision": "值得单独分析的取舍",
    "verify": "最值得优先验证的事实或证据",
    "counterexample": "可能推翻当前结论的关键反例",
}
AGENDA_MAX_ITEMS = 6
AGENDA_TEXT_LIMIT = 240


def normalize_agenda(raw: object) -> list[dict]:
    """把认知的可选议程归一为稳定结构：固定类型、短文本、去重、限长。

    未知类型归到 `core-question` 而不是丢弃内容；空条目与超长噪声被截断。这里
    不做语义判断，也不把议程变成任务：调用方只读展示。
    """
    if not isinstance(raw, list):
        return []
    items: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for entry in raw:
        if isinstance(entry, str):
            kind, text = "core-question", entry
        elif isinstance(entry, dict):
            kind = _text(entry.get("kind") or entry.get("type")).lower()
            kind = kind.replace("_", "-").strip()
            text = _text(entry.get("text") or entry.get("item")
                         or entry.get("detail") or entry.get("summary"))
        else:
            continue
        if kind not in AGENDA_KINDS:
            kind = "core-question"
        text = " ".join(text.split())[:AGENDA_TEXT_LIMIT]
        if not text or (kind, text) in seen:
            continue
        seen.add((kind, text))
        items.append({"kind": kind, "label": AGENDA_KINDS[kind], "text": text})
        if len(items) >= AGENDA_MAX_ITEMS:
            break
    return items


def _cognitive_calls(calls: list[dict] | None) -> list[dict]:
    """已完成的 CONSULT / PLAN 记录，按创建时间升序；REVIEW 不参与认知连续性。"""
    rows = [item for item in calls or []
            if isinstance(item, dict) and item.get("status") == "completed"
            and _record_mode(item) in ("CONSULT", "PLAN")]
    rows.sort(key=lambda item: _text(item.get("created_at")))
    return rows


def prior_cognition(calls: list[dict] | None, *, limit: int = 3) -> list[dict]:
    """最近几次认知判断及其采纳结果：供后续材料做增量比较，避免重复付费。

    只取判断、阶段、采纳状态与简短差异；不含完整回复，也不替主代理解释采纳。
    `acceptance` 缺失时如实标 `pending`，不推断“已采纳”。
    """
    rows: list[dict] = []
    for item in _cognitive_calls(calls)[-max(1, limit):]:
        acceptance = item.get("acceptance") if isinstance(
            item.get("acceptance"), dict) else {}
        rows.append({
            "call_id": _text(item.get("call_id")),
            "mode": _record_mode(item),
            "stage": _call_stage(item),
            "created_at": _text(item.get("created_at")),
            "judgment": " ".join(_text(item.get("judgment")).split())[:400],
            "acceptance": _text(acceptance.get("status")) or "pending",
            "decision": _text(acceptance.get("decision")),
            "delta": " ".join(_text(acceptance.get("delta")).split())[:240],
        })
    return rows


def open_agenda(calls: list[dict] | None) -> list[dict]:
    """当前仍未处理的议程：取最近一次认知调用的议程（认知会重述仍相关的事项）。

    不跨调用累加，避免旧议程无限滞留；采纳结论由 `prior_cognition` 单独呈现。
    """
    rows = _cognitive_calls(calls)
    if not rows:
        return []
    return normalize_agenda(rows[-1].get("agenda"))


def pending_acceptance(calls: list[dict] | None, *, limit: int = 5) -> list[dict]:
    """已完成但尚未回填采纳结果的认知调用（只读提示，不构成门禁）。

    这些调用已经产生过判断成本，主代理应明确采纳/调整/拒绝并说明实际落地，
    避免结论沉睡在台账里；采纳只是可选审计记录，不是收口门禁（`closure-acceptance-
    pending` 只用于事后核对当时还有哪些未登记判断）。
    """
    rows: list[dict] = []
    for item in _cognitive_calls(calls):
        acceptance = item.get("acceptance") if isinstance(
            item.get("acceptance"), dict) else {}
        if _text(acceptance.get("status")) not in ("", "pending"):
            continue
        rows.append({
            "call_id": _text(item.get("call_id")),
            "mode": _record_mode(item),
            "stage": _call_stage(item),
            "created_at": _text(item.get("created_at")),
            "judgment": " ".join(_text(item.get("judgment")).split())[:160],
        })
    return rows[-max(1, limit):]
