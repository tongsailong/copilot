#!/usr/bin/env python3
"""v8.4 文档契约：Skill 入口、references、SOL THINK/REVIEW 与项目文档与代码一致。

这些断言保护“SOL 只提供认知输入、不是决策通道”，以及 v8.4 的关键运行契约
（本地治理、PARTIAL 持续推进、正式 REVIEW opt-in、默认 gpt-6.2-sol（Astra 显式可选）+ high、零工具单轮、
THINK advisory 不入门禁、REVIEW 仅用户要求、G4 退役）。
"""
from __future__ import annotations

import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

SKILL = os.path.join(ROOT, "SKILL.md")
REFERENCES = os.path.join(ROOT, "references")
READONLY_PROFILE = os.path.join(ROOT, ".zcode", "agents",
                                "independent-readonly.md")
LEGACY_PROFILE = os.path.join(ROOT, ".zcode", "agents", "reviewer.md")
ACTIVE_REFS = ("workflow.md", "runtime.md", "review.md", "agent-bridge.md")
HISTORICAL_REFS = ("review-ledger.md",)
DISPATCH = os.path.join(ROOT, "scripts", "copilot_dispatch.py")


def text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def current_version() -> str:
    """以代码里的版本号为准，避免文档测试钉死某个历史版本。"""
    match = re.search(r'^__version__ = "([0-9]+\.[0-9]+\.[0-9]+)"',
                      text(DISPATCH), re.M)
    if not match:
        raise AssertionError("copilot_dispatch.py 缺少 __version__")
    return match.group(1)


def raw(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def frontmatter(document: str) -> str:
    match = re.search(r"^---\n(.*?)\n---\n", document, re.S)
    if not match:
        raise AssertionError("缺少 frontmatter")
    return match.group(1)


class SkillEntryTests(unittest.TestCase):
    def setUp(self):
        self.doc = text(SKILL)
        self.front = frontmatter(self.doc)

    def test_loader_limits(self):
        self.assertLessEqual(len(raw(SKILL)), 100_000)
        self.assertIn("when_to_use:", self.front)
        self.assertNotIn("whenToUse:", self.front)
        dm = re.search(r'description: "(.*?)"', self.front, re.S)
        self.assertIsNotNone(dm)
        self.assertLessEqual(len(dm.group(1)), 1024)
        self.assertLessEqual(len(re.search(r"when_to_use: >\n(.*?)\n---", self.doc, re.S)
                                 .group(1)), 1024)

    def test_trigger_semantics_are_front_loaded(self):
        """触发判断只看 description/when_to_use；宿主按 ~250 字符截断展示，故触发词必须前置。"""
        desc = re.search(r'description: "(.*?)"', self.front, re.S).group(1)
        head = desc[:250]
        # 正向：Dot 承接/续跑/收口、工程现场 REVIEW 与评审优化（评审优化≠正式 REVIEW）
        for token in ("委托 Dot", "统筹", "PARTIAL", "REVIEW", "评审优化"):
            self.assertIn(token, head, f"description 前 250 字符缺少正向触发词：{token}")
        # 负向：简单任务、直接执行、仅提及都不加载
        for token in ("简单修复", "单步问答", "普通 UI", "直接执行", "仅提及"):
            self.assertIn(token, head, f"description 前 250 字符缺少负向边界：{token}")
        wtu = re.search(r"when_to_use: >\n(.*?)\n---", self.doc, re.S).group(1)
        self.assertIn("PARTIAL", wtu)
        self.assertIn("不加载", wtu)
        # F4：直接执行指定优先于跨会话/PARTIAL 判据，窗口与 when_to_use 必须同结论。
        self.assertIn("即使请求涉及跨会话或 PARTIAL 续跑", wtu)
        self.assertIn("跨会话/PARTIAL 续跑同样以直接执行指定为准", self.doc)
        # 正文必须写清两类入口、优先级与“多步骤不是理由”。
        for token in ("入口一：Dot 治理链路", "入口二：独立 REVIEW / 评审优化链路", "不加载：直接由 ZCode 完成"):
            self.assertIn(token, self.doc)
        self.assertIn("任务规模不构成否决", self.doc)
        self.assertIn("不推定新增治理状态", self.doc)
        self.assertIn("多步骤、跨模块、风险默认值都不能单独构成加载理由", self.doc)
        # 混合情形按规则口径固定：明确委托优先于规模；仅 REVIEW 不建治理；仅提及不加载。
        for row in ("让 Dot 跟踪这个小修复", "ZCode 直接修这个 bug",
                    "由 ZCode 直接续跑上个会话的 PARTIAL，不委托 Dot",
                    "修完让 SOL 独立 REVIEW",
                    "ZCode 直接修这个小 bug，先评审并给优化建议",
                    "分两阶段更新配置，先改再验证",
                    "请恢复上个会话的任务状态，继续完成那个小修复",
                    "解释一下 PARTIAL 徽标为什么是红色",
                    "不加载（技术问答/仅提及）"):
            self.assertIn(row, self.doc)
        # 描述不能把 REVIEW 请求与治理接管混为一条链路。
        self.assertIn("只走复核/评审优化", desc)
        self.assertIn("不新增治理", desc)
        # 评审优化是独立正向入口，且必须与正式 REVIEW 区分（v9.29.0 复审 F1/F2）。
        self.assertIn("评审优化", head, "description 前 250 字符缺少评审优化入口")
        self.assertIn("评审优化≠正式 REVIEW", desc)
        self.assertIn("评审优化不是正式 REVIEW", self.doc)
        # 窗口内必须是完整规则，而不是被截断的关键词：负向边界与优先级都要落在 250 字符内。
        self.assertIn("仅提及历史→不加载", head)
        self.assertIn("指定 ZCode 直接执行且无上述请求", head)
        # 优先级必须是带适用条件的完整句（去掉条件或改上下文都应失败）。
        self.assertIn("委托 Dot、要求 REVIEW/评审优化、或恢复/续跑未指定方→加载，规模不否决", head)
        # F10：窗口必须写成「跨会话恢复/PARTIAL 续跑」的动作，不能是裸词，否则单步问答会同时命中。
        self.assertIn("跨会话恢复", head)
        self.assertIn("PARTIAL 续跑", head)
        self.assertNotIn("跨会话、PARTIAL", head)
        # F11：恢复/续跑但未指定执行方时按治理链路加载，优先级必须写进窗口。
        self.assertIn("恢复/续跑未指定方→加载", head)
        # F12：description 就是完整规则窗口，必须在完整句处结束（不靠截断点后的角色文字）。
        self.assertTrue(desc.endswith("。"), "description 必须以完整句结束")
        self.assertLessEqual(len(desc), 250, "description 应能整段落入宿主 250 字符窗口")
        # 独立 REVIEW 入口在窗口内必须限定 Copilot/SOL，避免把普通「独立评审」导入复核链路。
        self.assertIn("Copilot/SOL 独立 REVIEW", head)
        # F5：窗口内把「点名 Copilot/SOL 做独立 REVIEW」与「要求对当前任务评审优化」写成并列条件。
        self.assertIn("或要求评审优化", head)
        self.assertNotIn("独立 REVIEW 或评审优化", head)
        # F8：窗口只把「多阶段协调」当治理信号，不能把单纯多步骤写成加载条件。
        self.assertIn("多阶段协调", head)
        # F13：交付协调是独立正向信号，窗口不能把它丢给正文。
        self.assertIn("交付协调", head)
        self.assertNotIn("多阶段、跨会话", head)
        self.assertIn("对这个小修做评审优化，按意见改", self.doc)
        # 评审优化：加载不等于已履行 CONSULT；未登记任务时不得凭加载新建治理或核销义务。
        self.assertIn("若尚无已登记", self.doc)
        self.assertIn("不把未履行的义务记为已核销", self.doc)
        # F7/F9：直接执行 + 评审优化必须归入评审优化链路；元数据与正文对义务范围一致。
        self.assertIn("没有要求评审优化", self.doc)
        self.assertIn("评审优化在已登记任务内建立真实主模型 CONSULT", self.doc)
        self.assertIn("生命周期认知调度默认策略为 `advise`", self.doc)
        self.assertIn("评审优化在已登记任务内建立真实主模型 CONSULT", wtu)
        # 核心循环不得把日常 PLAN/CONSULT 写成自动执行（默认 advise）。
        self.assertNotIn("动态追加；主代理自主采纳", self.doc)
        for macro in ("cognition-consult A（understanding", "cognition-plan B（方案比较",
                      "cognition-consult C 动态追加", "cognition-consult E（综合判断"):
            self.assertIn(macro, self.doc)
        loop = self.doc.split("## 核心循环", 1)[1].split("**用户回合必须落地到状态**", 1)[0]
        for label in ("cognition-consult A", "cognition-plan B",
                      "cognition-consult C", "cognition-consult E"):
            line = next(l for l in loop.splitlines() if label in l)
            self.assertIn("advise", line, f"{label} 未标注默认 advise：{line.strip()}")
        self.assertIn("评审优化任务（T0–T3 均可）：强制一次真实主模型 CONSULT", loop)

    def test_version_and_cognition_call_only(self):
        version = current_version()
        # 版本口径单一来源：frontmatter description、H1、版本段必须与 __version__ 完全一致。
        # 逐字段定位（而不是全文 assertIn）：历史沿革里出现旧版本表述不算错误，
        # 但当前字段漂移（H1/版本段/AGENTS 基线）必须被抓住（SOL F4）。
        front = self.doc.split("---", 2)[1]
        desc = next(line for line in front.splitlines()
                    if line.startswith("description:"))
        self.assertTrue(
            desc.startswith(f'description: "Copilot v{version}（'),
            f"frontmatter description 未以 v{version} 开头：{desc[:60]}")
        lines = self.doc.splitlines()
        # H1 的产品名可随版本调整口径（v10.1 起是“轻量 Dot 通信层”），
        # 但 H1 必须仍是单一版本来源：标题以 `# copilot：` 开头且括号内为当前 __version__。
        self.assertTrue(
            any(re.fullmatch(rf"# copilot：.+（v{re.escape(version)}）", line)
                for line in lines),
            f"SKILL.md H1 未写当前版本 v{version}")
        current = [line for line in lines if line.startswith("当前 **v")]
        self.assertTrue(current, "SKILL.md 缺少“当前 **vX.Y.Z**”版本段")
        self.assertTrue(current[0].startswith(f"当前 **v{version}**（"),
                        f"版本段不是当前版本：{current[0]}")
        agents = text(os.path.join(ROOT, "AGENTS.md"))
        agent_current = [line for line in agents.splitlines()
                         if line.startswith("当前基线 **v")]
        self.assertTrue(agent_current, "AGENTS.md 缺少“当前基线 **vX.Y.Z**”")
        self.assertTrue(agent_current[0].startswith(f"当前基线 **v{version}**"),
                        f"AGENTS.md 当前基线不是 v{version}：{agent_current[0]}")
        # 单轮复核仍是入口规则；完整的版本沿革迁到 references/history.md，
        # 入口只保留当前摘要、不变量与指针（见 v9.8.0 文档瘦身）。
        self.assertIn("零工具单轮", self.doc)
        self.assertIn("references/history.md", self.doc)
        history = text(os.path.join(REFERENCES, "history.md"))
        self.assertIn("SOL 零工具单轮复核", history)
        self.assertIn("legacy-status", self.doc)
        self.assertNotIn("唯一正式 GPT/SOL 入口", self.doc)
        # 认知只是建议：不得恢复决策通道或 DECIDE。
        self.assertNotIn("SOL 决策通道已退役。", self.doc)
        self.assertNotIn('"DECIDE"', self.doc)
        # v9.14.0 起默认认知模型是 SOL，Astra 只保留为显式可选；
        # 更早的历史模型名不得再被写成现行配置。
        self.assertIn("gpt-6.2-sol", self.doc)
        self.assertIn("gpt-6.2-astra", self.doc)
        self.assertIn("COPILOT_COGNITION_MODEL", self.doc)
        self.assertNotIn("gpt-6.1-sol", self.doc)
        self.assertNotIn("仅显式兼容", self.doc)
        self.assertIn("reasoning.effort=\"high\"", self.doc)
        self.assertIn("--cognition", self.doc)
        # 当前命令面是 cognition-consult / cognition-plan；THINK 只作读取别名，sol-advisory 只允许作为历史说明。
        self.assertIn("cognition-consult", self.doc)
        self.assertIn("cognition-plan", self.doc)
        self.assertIn("THINK 保留为只读别名", self.doc)
        self.assertIn("THINK 只作读取别名", history)

    def test_think_and_review_are_advisory_not_gates(self):
        self.assertIn("sol_advisories", self.doc)
        self.assertIn("THINK", self.doc)
        self.assertIn("REVIEW", self.doc)
        # 认知判断与复核都不得成为门禁或自动工作项来源。
        self.assertIn("不进入 Finding 台账", self.doc)
        self.assertIn("不影响 G1–G3", self.doc)
        # REVIEW 只在用户明确要求时执行，不因风险或阶段自动派生。
        self.assertIn("只在用户明确要求", self.doc)

    def test_lightweight_governance_and_partial_persistence(self):
        self.assertIn("不替代技术决策", self.doc)
        self.assertIn("PARTIAL", self.doc)
        self.assertIn("不是任务终点", self.doc)
        self.assertIn("AUTO-REPLAN", self.doc)
        self.assertIn("AUTO-G4", self.doc)
        self.assertIn("人为轮次", self.doc)

    def test_formal_review_is_opt_in_not_gate(self):
        self.assertIn("authorize-review", self.doc)
        self.assertIn("仅在用户明确授权", self.doc)
        self.assertIn("不是普通开发", self.doc)
        self.assertIn("--amend", self.doc)
        self.assertIn("--supersedes", self.doc)

    def test_blocked_controlled_writes_are_documented(self):
        self.assertIn("BLOCKED 下的受控写入", self.doc)
        self.assertIn("不会解除阻塞", self.doc)
        self.assertIn("evidence --drop", self.doc)

    def test_gates_and_cognition_call(self):
        for gate in ("G1", "G2", "G3"):
            self.assertIn(gate, self.doc)
        self.assertIn("G4", self.doc)
        self.assertIn("已正式退役", self.doc)
        self.assertIn("fail-closed", self.doc)
        # SOL 单轮复核必须写进入口，并明确是 advisory。
        self.assertIn("cognition-review", self.doc)
        self.assertIn("单轮", self.doc)
        self.assertIn("零工具", self.doc)
        self.assertIn("advisory", self.doc)
        # 高风险不再绑定 native 后端。
        self.assertIn("--risk high", self.doc)
        self.assertIn("不再绑定 `--backend native`", self.doc)

    def test_reference_routing_lists_all_active_docs(self):
        for name in ACTIVE_REFS + ("history.md",):
            self.assertIn(f"references/{name}", self.doc)


class ReferenceTests(unittest.TestCase):
    def test_active_references_exist_and_have_core_contracts(self):
        o = {name: text(os.path.join(REFERENCES, name)) for name in ACTIVE_REFS}
        self.assertIn("legacy-status", o["workflow.md"])
        self.assertIn("evidence_tampered", o["workflow.md"])
        self.assertIn("cognition-review", o["workflow.md"])
        self.assertIn("cognition-consult", o["workflow.md"])
        self.assertIn("sol_reviews", o["review.md"])
        self.assertIn("sol_advisories", o["review.md"])
        # v9.14.0 起参考文档写默认 SOL + Astra 显式可选；不得残留更早模型名。
        self.assertIn("gpt-6.2-sol", o["review.md"])
        self.assertIn("gpt-6.2-astra", o["review.md"])
        self.assertNotIn("gpt-6.1-sol", o["review.md"])
        self.assertIn("单轮", o["review.md"])
        self.assertIn("零工具", o["review.md"])
        self.assertIn("已正式退役", o["review.md"])
        self.assertIn("MAX_DRIVE_STEPS", o["runtime.md"])
        self.assertIn("PARTIAL 不是终点", o["runtime.md"])
        self.assertIn("G4", o["review.md"])
        self.assertIn("在任一门失败时拒绝", o["review.md"])
        self.assertIn("copilot-native-dispatch/v2", o["agent-bridge.md"])
        self.assertIn("native_review_retired", o["agent-bridge.md"])
        self.assertIn("--authorized-by user", o["workflow.md"])
        self.assertIn("退出码 0", o["workflow.md"])
        self.assertIn("--amend", o["workflow.md"])
        self.assertIn("--supersedes", o["workflow.md"])
        self.assertIn("BLOCKED 下的受控写入", o["runtime.md"])
        self.assertIn("amendment", o["review.md"])
        self.assertIn("superseded", o["review.md"])
        self.assertIn("code_snapshot", o["agent-bridge.md"])
        self.assertIn("review_attempt", o["agent-bridge.md"])
        for name, doc in o.items():
            self.assertNotIn("call_gpt.py --", doc, name)
        self.assertIn("native_review_retired", o["agent-bridge.md"])

    def test_historical_references_are_marked_retired(self):
        for name in HISTORICAL_REFS:
            doc = text(os.path.join(REFERENCES, name))
            self.assertIn("历史文档", doc, f"{name} 缺少退役横幅")
            self.assertIn("退役", doc, f"{name} 未说明退役")

    def test_design_review_keeps_two_modes_and_knowledge_boundary(self):
        # 设计咨询是可选证据输入：认知模式可无图但不得冒充看过画面。
        doc = text(os.path.join(REFERENCES, "design-review.md"))
        for phrase in ("认知咨询（可无图）", "视觉咨询（必须有图）",
                       "未看画面", "不得评价像素", "跳过是正常结果",
                       "创造性问题", "九问是视觉咨询的通用兜底",
                       "项目视觉 DNA", "不自动成为其他项目的默认审美",
                       "不重复付费"):
            self.assertIn(phrase, doc)
        self.assertIn("不是审批节点", doc)
        self.assertIn("不改变决策主体", doc)
        self.assertIn("references/design-review.md",
                      text(SKILL))

    def test_history_records_v6_and_v8(self):
        doc = text(os.path.join(REFERENCES, "history.md"))
        self.assertIn("v6.0.0（2026-11-12）", doc)
        self.assertIn("SOL 决策通道已于 v6.0.0", doc)
        self.assertIn("v7.0.0（2026-11-17）", doc)
        self.assertIn("v8.1.0", doc)
        self.assertIn("gpt-6.2-sol", doc)
        self.assertIn("SOL 零工具单轮复核", doc)
        self.assertIn("v9.0.0", doc)
        self.assertIn("legacy/", doc)


class ReadonlyProfileTests(unittest.TestCase):
    def test_workspace_profile_is_generic_read_only(self):
        doc = text(READONLY_PROFILE)
        front = frontmatter(doc)
        self.assertIn("tools: [Read, Grep, Glob]", front)
        self.assertIn("Bash", front.split("disallowedTools:", 1)[1].split("\n", 1)[0])
        self.assertIn("model: inherit", front)
        self.assertIn("name: independent-readonly", front)
        # 通用 Profile 只提供宿主权限，不承担复核输出契约或生命周期。
        self.assertNotIn("copilot-native-review/v2", doc)
        self.assertNotIn("plan_id", doc)
        self.assertNotIn("gpt-6.1-sol", doc)
        self.assertNotIn("gpt-6.2-sol", doc)
        self.assertNotIn("round_id", doc)

    def test_legacy_profiles_are_gone(self):
        self.assertFalse(os.path.exists(LEGACY_PROFILE),
                         "旧专用 reviewer 工作区 Profile 已删除")
        self.assertFalse(os.path.exists(os.path.join(ROOT, "agents", "reviewer.md")),
                         "旧 Reviewer 全局 Profile 已退役，不应回到源码")


class ProjectDocTests(unittest.TestCase):
    def test_agents_md_points_to_v8_architecture(self):
        doc = text(os.path.join(ROOT, "AGENTS.md"))
        self.assertIn("唯一远程调用是认知（CONSULT / PLAN / REVIEW）", doc)
        # v9.15.0 起 AGENTS.md 写默认 SOL + Astra 显式可选且是唯一单次兜底目标。
        self.assertIn("gpt-6.2-sol", doc)
        self.assertIn("gpt-6.2-astra", doc)
        self.assertIn("COPILOT_COGNITION_MODEL", doc)
        self.assertIn("PARTIAL 不是终点", doc)
        self.assertIn("legacy/tests", doc)
        self.assertIn("native_review_retired", doc)
        self.assertIn("G4 原生只读复核正式退役", doc)
        self.assertIn("G1–G3", doc)
        self.assertNotIn("SOL 固定", doc)
        self.assertNotIn("唯一正式 GPT/SOL 入口", doc)

    def test_charter_and_roadmap_mark_cognition_advisory_only(self):
        charter = text(os.path.join(ROOT, "docs", "PROJECT-CHARTER.md"))
        roadmap = text(os.path.join(ROOT, "docs", "ROADMAP.md"))
        self.assertIn("v9.0.0 按生命周期恢复 CONSULT / PLAN", charter)
        self.assertIn("唯一工程执行与技术决策主体", charter)
        self.assertIn("v7.0", roadmap)
        self.assertIn("v8.0", roadmap)
        self.assertIn("v8.1", roadmap)
        self.assertIn("Phase 13（v9.0）", roadmap)

    def test_status_and_decisions_record_versions(self):
        status = text(os.path.join(ROOT, "docs", "STATUS.md"))
        decisions = text(os.path.join(ROOT, "docs", "DECISIONS.md"))
        self.assertIn("v6.0.0", status)
        self.assertIn("SOL 决策通道退役", decisions)
        self.assertIn("本地治理引擎", decisions)
        self.assertIn("v7.0.0", decisions)
        self.assertIn("SOL 零工具单轮", decisions)
        self.assertIn("v8.0.0", decisions)
        self.assertIn("v8.1.0", decisions)
        self.assertIn("gpt-6.2-astra", decisions)
        self.assertIn("gpt-6.2-sol", decisions)
        self.assertIn("G4", decisions)

    def test_readme_presents_cognition_call_as_active(self):
        doc = text(os.path.join(ROOT, "README.md"))
        self.assertIn("认知", doc)
        self.assertIn("cognition_call.py", doc)
        self.assertIn("governance.py", doc)
        self.assertIn("legacy/", doc)


if __name__ == "__main__":
    unittest.main()
