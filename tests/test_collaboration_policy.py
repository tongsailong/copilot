"""协作策略 v11.4.1：FINAL REVIEW 可选化、CONSULT 通用契约与版本化验收合同。"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sys
import tempfile
import unittest

# 普通单测隔离：真实网络默认失败、凭据清除、HOME 指向临时目录。
_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
if _TEST_DIR not in sys.path:
    sys.path.insert(0, _TEST_DIR)
import _isolation_guard as _isolation  # noqa: E402
_isolation.activate()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")

sys.path.insert(0, SCRIPTS)
import copilot_sol as CS  # noqa: E402
import sol_call as SC  # noqa: E402

def as_legacy_primary(record: dict) -> dict:
    """把现代记录改写成旧版本记录时，主模型与请求指纹一并回到当时的主模型。

    记录版本决定“当时的主模型”，只改 `copilot_version` 而保留新主模型会让重放
    自相矛盾（model-not-primary），那不是历史兼容测试想验证的契约。
    """
    record["requested_model"] = SC.LEGACY_PRIMARY_MODEL
    record["actual_model"] = SC.LEGACY_PRIMARY_MODEL
    inputs = dict(record.get("request_inputs") or {})
    inputs["model"] = SC.LEGACY_PRIMARY_MODEL
    inputs.pop("reasoning_effort", None)
    record["request_inputs"] = inputs
    record["request_key"] = SC.request_key_from_inputs(inputs)
    # V11.18.0 前的历史记录主/备均为 high，且请求身份不含 reasoning_effort。
    record["reasoning_effort"] = "high"
    if isinstance(record.get("reasoning_resolved"), dict):
        record["reasoning_resolved"] = {"effort": "high", "mode": "standard"}
    evidence = record.get("reasoning_evidence")
    if isinstance(evidence, dict):
        evidence["requested_effort"] = "high"
        upstream = evidence.get("upstream_echo")
        if isinstance(upstream, dict):
            upstream["effort"] = "high"
    config = record.get("reasoning_config")
    if isinstance(config, dict):
        config["configured_effort"] = "high"
        config["resolved_effort"] = "high"
        config["serialized_effort"] = "high"
    identity = record.get("model_identity")
    if isinstance(identity, dict):
        identity = dict(identity)
        identity["requested_model"] = SC.LEGACY_PRIMARY_MODEL
        identity["actual_model"] = SC.LEGACY_PRIMARY_MODEL
        record["model_identity"] = identity
    return record


CURRENT_POLICY_DOCS = (
    "SKILL.md",
    "references/final-review.md",
    "references/consult.md",
    "AGENTS.md",
    "docs/PROJECT-CHARTER.md",
    "README.md",
)

# 旧策略的强制性表述：当前文档不得再原样出现。
MANDATORY_PHRASES = (
    "在宣告工程 PASS/BLOCKED 前发起 FINAL REVIEW",
    "只有当 ZCode 准备宣告工程 PASS 或 BLOCKED 时，才发起 FINAL REVIEW",
    "所有由 ZCode 承接并进入工程执行的正式任务，在最终宣告工程 PASS 或 BLOCKED 前，必须",
    "最终必须由 Copilot 实际调用 SOL",
    "必须由 Copilot 实际调用指定 SOL 主模型进行独立裁定",
)

MINIMAL = {
    "judgment": "先修缓存键",
    "essence": "状态错位",
    "root_cause": "复用键只含材料摘要",
    "root_cause_evidence": "候选变化后旧记录仍被命中",
    "approach_problems": "重试掩盖根因",
    "alternatives": ["每次强制重问", "把候选摘要纳入复用键"],
    "tradeoffs": ["强制重问：成本高"],
    "risks": ["并发写入"],
    "strategy": "纳入候选摘要",
    "priority": ["先修复用键"],
    "next_steps": ["改 request_key 并补测试"],
    "unverified": [],
}


def read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def consult_data(**overrides) -> dict:
    """11.5.0 之前的 CONSULT 回复（v1）：只用于历史记录重放测试。"""
    data = copy.deepcopy(MINIMAL)
    data["schema"] = SC.CONSULT_SCHEMA_V1
    data.update(overrides)
    return data


V5_MINIMAL = {
    "assessment": "先修缓存键",
    "root_cause": "复用键只含材料摘要，未含候选与条件",
    "challenges": [],
    "options": [],
    "recommendation": "把候选摘要纳入复用键",
    "risks": [],
    "evidence_gaps": [],
    "next_actions": ["改 request_key 并补测试"],
    "user_decision": [],
}


def consult_v5_data(**overrides) -> dict:
    """V5.3 CONSULT_RESPONSE 九项（copilot-sol-consult/v2）。"""
    data = copy.deepcopy(V5_MINIMAL)
    data["schema"] = SC.CONSULT_SCHEMA
    data.update(overrides)
    return data


class VersionTests(unittest.TestCase):
    def test_source_and_skill_versions_match(self):
        self.assertEqual(CS.__version__, "11.19.0")
        self.assertIn("Copilot v11.19.0", read("SKILL.md"))

    def test_project_rules_version_is_current(self):
        self.assertIn("v11.19.0", read("AGENTS.md"))
        self.assertNotIn("v11.2.0", read("AGENTS.md"))

    def test_pass_stop_and_pass_after_default_stop_rules_documented(self):
        for rel in ("SKILL.md", "references/final-review.md"):
            text = read(rel)
            self.assertIn("PASS 后默认停止", text, rel)
            self.assertIn("Minor", text, rel)
            self.assertIn("Improvement", text, rel)
        self.assertIn("preflight", read("SKILL.md"))

    def test_f40_consult_reopen_and_candidate_binding_wording(self):
        consult = read("references/consult.md")
        self.assertIn("发起不阻断其他授权内工程工作，也不免除已触发的任务义务", consult)
        self.assertNotIn("发起与不发起都不影响工程推进", consult)
        final = read("references/final-review.md")
        self.assertGreaterEqual(final.count("候选发生实质性变化（全局 §4.4）"), 2)
        self.assertIn("普通候选修改后", final)
        agents = read("AGENTS.md")
        self.assertIn("缺 `candidate_sha256` 直接拒绝发送", agents)
        self.assertIn("条件清单可为空，但空清单不能 PASS", agents)
        self.assertNotIn("缺 `candidate_sha256` 或条件清单直接拒绝发送", agents)
        for rel in ("SKILL.md", "AGENTS.md", "docs/PROJECT-CHARTER.md", "README.md"):
            self.assertIn("v11.19.0", read(rel), rel)

    def test_interface_baseline_is_v60_and_v111(self):
        """三方接口基线是 ChatGPT V6.0 / ZCode V11.1.0，不再停留在 V5.4/V10.8.0。"""
        for rel in ("SKILL.md", "AGENTS.md", "docs/PROJECT-CHARTER.md",
                    "references/consult.md", "references/final-review.md",
                    "references/runtime.md"):
            text = read(rel)
            self.assertIn("V6.0", text, f"{rel} 未同步 ChatGPT V6.0")
            self.assertNotIn("V10.5.0", text, f"{rel} 仍引用 ZCode V10.5.0")
            self.assertIn("V11.1.0", text, f"{rel} 未同步 ZCode V11.1.0")

    def test_product_acceptance_seven_items_documented(self):
        """PRODUCT ACCEPTANCE 七项由 ChatGPT 负责，Copilot 不实现验收。"""
        for rel in ("SKILL.md", "AGENTS.md", "docs/PROJECT-CHARTER.md"):
            text = read(rel)
            for field in ("STATUS", "TASK", "CANDIDATE", "ACCEPTANCE_RESULTS",
                          "EVIDENCE_ASSESSMENT", "REMAINING", "DECISION"):
                self.assertIn(field, text, f"{rel} 缺少产品验收字段 {field}")

    def test_next_actions_matches_chatgpt_next_actions(self):
        for rel in ("SKILL.md", "references/consult.md"):
            self.assertIn("NEXT_ACTIONS", read(rel), rel)

    def test_roles_use_zcode_as_sole_executor(self):
        for rel in ("SKILL.md", "docs/PROJECT-CHARTER.md", "README.md"):
            text = read(rel)
            self.assertIn("唯一工程执行", text, f"{rel} 未声明 ZCode 为唯一工程执行者")


class OptionalReviewDocTests(unittest.TestCase):
    def test_product_direction_belongs_to_user(self):
        """产品方向由用户决定；ChatGPT 只在用户方向内定义目标与条件。"""
        for rel in ("SKILL.md", "AGENTS.md", "README.md",
                    "docs/PROJECT-CHARTER.md"):
            text = read(rel)
            self.assertIn("产品方向", text, f"{rel} 缺少产品方向职责")
        for rel in ("SKILL.md", "AGENTS.md", "README.md"):
            self.assertIn("在用户确定的产品方向内", read(rel), rel)

    def test_current_docs_have_no_mandatory_review_phrases(self):
        for rel in CURRENT_POLICY_DOCS:
            text = read(rel)
            for phrase in MANDATORY_PHRASES:
                self.assertNotIn(phrase, text, f"{rel} 仍含强制 REVIEW 表述：{phrase}")

    def test_skill_states_review_is_optional(self):
        text = read("SKILL.md")
        self.assertIn("不是普通工程任务的默认完成条件", text)
        self.assertIn("CONSULT 不自动触发 FINAL REVIEW", text)
        self.assertIn("按实际独立审查价值决定是否发起", text)

    def test_final_review_reference_is_optional(self):
        text = read("references/final-review.md")
        self.assertIn("按需发起", text)
        self.assertIn("没有发起 FINAL REVIEW 就没有 Copilot 裁定", text)

    def test_consult_does_not_trigger_review(self):
        for rel in ("references/consult.md", "SKILL.md"):
            self.assertIn("不自动触发 FINAL REVIEW", read(rel), rel)

    def test_project_rules_and_charter_are_optional(self):
        self.assertIn("不是普通任务默认门禁", read("AGENTS.md"))
        self.assertIn("不是普通任务默认门禁", read("docs/PROJECT-CHARTER.md"))
        self.assertIn("不是普通任务的默认门禁", read("README.md"))

    def test_three_completion_states_are_separated(self):
        skill = read("SKILL.md")
        self.assertIn("ZCode 只能报告自身的工程结果状态", skill)
        self.assertIn("`PASS`、`PARTIAL` 或 `BLOCKED`", skill)
        self.assertIn("ChatGPT", skill)
        charter = read("docs/PROJECT-CHARTER.md")
        for word in ("ZCode 工程结果", "Copilot 独立评审", "ChatGPT 产品验收"):
            self.assertIn(word, charter)

    def test_blocked_does_not_freeze_unrelated_work(self):
        skill = read("SKILL.md")
        self.assertIn("BLOCKED", skill)
        self.assertIn("不受影响的其他授权内工作", skill)

    def test_blocked_scope_is_verified_before_stop(self):
        """BLOCKED 先由 ZCode 核实影响范围，只暂停受影响事项。"""
        skill = read("SKILL.md")
        self.assertIn("先核实该阻塞实际影响的事项与范围", skill)
        self.assertIn("只暂停受影响事项", skill)

    def test_stop_guard_has_no_review_gate(self):
        text = read("scripts/copilot_stop_guard.py")
        self.assertNotIn("run_review", text)
        self.assertNotIn("run_consult", text)
        self.assertIn("return 0", text)

    def test_skill_separates_explicit_and_risk_triggers(self):
        """明确要求与按风险酌情发起必须分开表述，不能混成同一份可选清单。"""
        skill = read("SKILL.md")
        self.assertIn("A. 用户明确要求独立技术评审（含 ChatGPT 在用户明确委托及授权范围内转达）", skill)
        self.assertIn("B. ZCode 按风险自行判断是否值得发起", skill)
        self.assertIn("不等同", skill)
        self.assertIn("任务收尾、PARTIAL、规模较大", skill)
        self.assertIn("发起条件分两类，不等同", read("references/final-review.md"))

    def test_ordinary_work_does_not_trigger_review(self):
        """普通开发/修复/UI/常规重构与优化/普通测试修复都不构成发起理由。"""
        for rel in ("SKILL.md", "references/final-review.md"):
            text = read(rel)
            self.assertIn("普通开发", text, rel)
            self.assertIn("常规缺陷修复", text, rel)
            self.assertIn("普通 UI/文案改动", text, rel)
            self.assertIn("常规重构与性能优化", text, rel)
            self.assertIn("普通测试失败修复", text, rel)
            self.assertIn("不构成发起理由", text, rel)

    def test_risk_trigger_list_is_complete(self):
        """高风险发起信号完整列出，且明确“不命中也不强制”。"""
        skill = read("SKILL.md")
        for phrase in ("核心架构重构", "安全、隐私、权限机制重大变化",
                       "重要数据迁移、删除或完整性改造",
                       "支付、广告收益或关键业务链路重大变更",
                       "重大稳定性与兼容性风险"):
            self.assertIn(phrase, skill)
        self.assertIn("不命中也不强制", skill)

    def test_major_risk_clue_does_not_force_review(self):
        """风险线索要核实；达到重大程度也不自动构成强制，仍由 ZCode 判断。"""
        for rel in ("SKILL.md", "references/final-review.md"):
            text = read(rel)
            self.assertIn("需要核实的风险线索", text, rel)
            self.assertIn("不自动构成强制", text, rel)
            self.assertIn("由 ZCode", text, rel)
        self.assertIn("不用 Hook、自动提醒", read("SKILL.md"))

    def test_disagreement_trigger_requires_both_conditions(self):
        """实质分歧单独不构成发起理由，须同时能显著降险。"""
        skill = read("SKILL.md")
        self.assertIn("两项同时成立", skill)
        self.assertIn("只有分歧、审查并不能降险时不发起", skill)
        self.assertIn("只有分歧、审查不能降险", read("references/final-review.md"))

    def test_ruling_and_consult_failures_do_not_stop_work(self):
        """PARTIAL 不是停工命令；CONSULT 失败也不是执行门禁。"""
        skill = read("SKILL.md")
        self.assertIn("PARTIAL 不是终态，也不是工程停止命令", skill)
        self.assertIn("调用失败也不构成执行门禁", skill)
        self.assertIn("不受影响的其他授权内工作", skill)

    def test_status_vocabulary_is_unified_three_state(self):
        """三态是唯一结果状态词；新提示词只要求 pass / partial / blocked。"""
        self.assertEqual(SC.VERDICTS, ("partial", "pass", "blocked"))
        self.assertIn('"status": "pass" | "partial" | "blocked"',
                      SC.REVIEW_INSTRUCTIONS)
        self.assertNotIn('"verdict": "continue"', SC.REVIEW_INSTRUCTIONS)
        self.assertIn("`pass` / `partial` / `blocked`",
                      SC.REVIEW_OUTPUT_CONTRACT)
        self.assertIn("PASS / PARTIAL / BLOCKED", SC.REVIEW_OUTPUT_CONTRACT)
        # 范围隔离：SOL 三态不等于 ZCode 工程状态或产品验收状态。
        skill = read("SKILL.md")
        self.assertIn("不等于 ZCode 工程 `PASS`", skill)
        self.assertIn("ChatGPT 产品验收 `PASS`", skill)
        charter = read("docs/PROJECT-CHARTER.md")
        self.assertIn("`PASS` / `PARTIAL` / `BLOCKED`", charter)
        self.assertIn("`CLOSED` 只作为", charter)

    def test_legacy_continue_is_read_as_partial(self):
        """旧词只在读取时归一：新记录写 partial，原文裁词留痕。"""
        self.assertEqual(SC.normalize_verdict("continue"), "partial")
        self.assertEqual(SC.normalize_verdict("CONTINUE"), "partial")
        self.assertEqual(SC.normalize_verdict("accept"), "")
        data = {"schema": "copilot-sol-final-review/v1", "verdict": "continue",
                "summary": "有问题", "candidate_sha256": "abc",
                "scope": ["scripts/"], "criteria": [],
                "findings": [], "next_actions": ["修完重跑"]}
        parsed = SC.normalize_review(data)
        self.assertEqual(parsed["verdict"], "partial")
        self.assertEqual(parsed["verdict_original"], "continue")

    def test_accept_belongs_to_historical_product_acceptance_only(self):
        """`ACCEPT` 只属已退役的产品验收记录，不是 Copilot 裁定词。"""
        self.assertNotIn("accept", SC.LEGACY_VERDICT_ALIASES)
        self.assertEqual(SC.normalize_verdict("ACCEPT"), "")
        self.assertIn("ACCEPT` 不是 Copilot 裁定词", read("references/evidence.md"))
        self.assertIn("已退役的 ChatGPT 产品验收记录里",
                      read("docs/PROJECT-CHARTER.md"))


class TriggerPolicyTests(unittest.TestCase):
    """v11.7.0：Copilot 触发按实质性认知价值判断，清单可见窗口必须含正负规则。"""

    def _frontmatter(self) -> tuple[str, str]:
        text = read("SKILL.md")
        description = re.search(r'^description: "(.*)"$', text, re.M)
        when = re.search(r"^when_to_use: >\n(.*?)^---", text, re.M | re.S)
        self.assertIsNotNone(description, "SKILL.md 缺少 description")
        self.assertIsNotNone(when, "SKILL.md 缺少 when_to_use")
        folded = " ".join(
            line.strip() for line in when.group(1).splitlines() if line.strip())
        return description.group(1), folded

    def test_metadata_window_contains_both_trigger_directions(self):
        """ZCode 清单只显示合并后前 250 字符，正负规则都必须在窗口内。"""
        description, when = self._frontmatter()
        self.assertLessEqual(len(description), 1024, "description 超 1024 会被截断")
        window = f"{description} - {when}"[:250]
        for token in ("明确要求", "实质性", "重大方案分歧", "PARTIAL",
                      "普通开发", "Bug 修复", "UI", "常规重构",
                      "性能优化", "测试失败修复", "任务规模", "复杂度", "关键词",
                      "不构成审批", "既往结论", "五类", "复杂根因", "架构",
                      "重大技术风险"):
            self.assertIn(token, window, f"触发窗口缺少 {token}")

    def test_consult_five_mandatory_triggers_and_on_demand_gap(self):
        skill = read("SKILL.md")
        for rel in ("SKILL.md", "references/consult.md"):
            text = read(rel)
            self.assertNotIn("判断标准只有一条", text, rel)
            self.assertNotIn("唯一不按认知缺口", text, rel)
            for token in ("五类独立", "复杂根因", "架构设计/重大技术取舍",
                          "重大技术风险或实质性技术判断分歧",
                          "用户明确要求独立技术咨询", "不设认知收益门槛"):
                self.assertIn(token, text, f"{rel} 缺少五类强制触发语义：{token}")
        self.assertIn("是否存在实质性认知缺口", skill)
        self.assertIn("独立咨询是否可能改变当前决策或行动", skill)

    def test_mandatory_consult_not_blocked_by_negative_triggers(self):
        """负例、五问与自问理由只约束非强制追加调用，不得拦截五类强制或用户明确要求。"""
        for rel in ("SKILL.md", "references/consult.md"):
            text = read(rel)
            self.assertIn("仅限未命中五类强制、无用户明确要求且无按需价值时", text, rel)
            self.assertIn("不由负例拦截", text, rel)
            self.assertIn("不以此门槛拒绝", text, rel)
            self.assertIn("不要求虚构理由或新证据", text, rel)
            self.assertIn("同一已履行事件不重复", text, rel)
            self.assertIn("同一持续风险/证据未变化不重发", text, rel)
        charter = read("docs/PROJECT-CHARTER.md")
        self.assertIn("上述免调仅在未命中五类强制项且无用户明确要求时适用", charter)
        self.assertIn("ChatGPT 自主建议不构成用户要求", charter)
        final_review = read("references/final-review.md")
        self.assertIn("未命中用户明确要求或有效转达时", final_review)
        self.assertIn("命中用户明确要求或有效转达时", final_review)

    def test_chatgpt_autonomous_suggestion_is_not_explicit_user_request(self):
        """ChatGPT 自主建议不是用户要求；只有明确委托及授权范围内转达才有效。"""
        skill = read("SKILL.md")
        self.assertIn("ChatGPT 在用户明确委托及授权范围内转达", skill)
        self.assertIn("ChatGPT 自主建议不构成用户明确要求", skill)
        self.assertNotIn("用户或 ChatGPT 明确要求", skill)
        self.assertNotIn("用户或 ChatGPT 明确要求", read("docs/PROJECT-CHARTER.md"))
        charter = read("docs/PROJECT-CHARTER.md")
        self.assertIn("ChatGPT 在用户明确委托及授权范围内转达", charter)
        self.assertIn("ChatGPT 自主建议不构成用户要求", charter)
        rules = read("AGENTS.md")
        self.assertIn("含 ChatGPT 在用户明确委托及授权范围内转达", rules)
        self.assertIn("ChatGPT 自主建议不构成", rules)

    def test_no_stale_skill_section_pointer_for_forced_consult(self):
        """SKILL 中不再用旧章节号指向已被替换的强制规则段落；断言不依赖换行排版。"""
        skill = re.sub(r"\s+", " ", read("SKILL.md"))
        self.assertNotIn("按 §2 第 3 条", skill)
        self.assertIn("按全局 §4.1–§4.3 独立判定", skill)
        self.assertNotIn("确认即属于该触发", skill)
        review = re.sub(r"\s+", " ", read("references/final-review.md"))
        self.assertIn("按全局 §4.1–§4.3 独立确认与判定", review)
        self.assertNotIn("按 §4.1 判断", review)
        charter = read("docs/PROJECT-CHARTER.md")
        self.assertNotIn("SKILL.md §1.1", charter)

    def test_consult_negative_triggers_are_explicit(self):
        for rel in ("SKILL.md", "references/consult.md"):
            # 文档按中文排版折行，判据先去掉所有空白再匹配，避免换行造成假阴性。
            text = re.sub(r"\s+", "", read(rel))
            for phrase in ("普通Bug修复", "常规UI、布局和交互调整", "常规重构",
                           "有明确排查路径的性能优化", "根因已经明确的测试失败",
                           "仅仅因为任务规模较大", "仅仅因为任务比较复杂",
                           "仅仅因为命中某个工程关键词", "仅仅因为进入某个任务阶段"):
                self.assertIn(phrase, text, f"{rel} 缺少反向排除：{phrase}")

    def test_first_partial_forced_consult_is_exception(self):
        for rel in ("SKILL.md", "references/consult.md"):
            text = read(rel)
            self.assertIn("首次", text, rel)
            self.assertIn("PARTIAL", text, rel)
            self.assertIn("强制", text, rel)
            self.assertIn("既往", text, rel)
            self.assertIn("不受普通去重规则拦截", text, rel)

    def test_partial_source_does_not_determine_engineering_status(self):
        """REVIEW 自身的 PARTIAL 不是工程 PARTIAL，但 REVIEW 发现的真实缺口是。

        v11.11.2 修正 v11.11.1 的歧义：旧句「REVIEW / 产品验收的 PARTIAL 都不构成真实
        工程 PARTIAL」会让来源为 REVIEW 的真实缺口逃掉首次强制 CONSULT。
        """
        skill = read("SKILL.md")
        self.assertNotIn("REVIEW / 产品验收的 PARTIAL 都不构成真实工程 PARTIAL", skill)
        for rel in ("SKILL.md", "references/consult.md"):
            text = re.sub(r"\s+", "", read(rel))
            self.assertIn("不看来源", text, f"{rel} 未写明问题来源不决定触发")
            self.assertIn("自身范围", text, f"{rel} 未隔离评审范围状态")
            self.assertIn("真实工程缺口", text, f"{rel} 未保留缺口→工程 PARTIAL 的路径")
            self.assertIn("仅首次实际进入工程PARTIAL时绑定", text, f"{rel} 未区分直接 BLOCKED 与真实 PARTIAL")
            self.assertNotIn("经ZCode确认即属于该触发", text, f"{rel} 仍无条件转换 REVIEW 缺口")
        review = re.sub(r"[\s`]+", "", read("references/final-review.md"))
        self.assertIn("评审范围", review)
        self.assertIn("按全局§4.1–§4.3独立确认与判定", review)
        self.assertIn("直接BLOCKED不虚构PARTIAL", review)
        self.assertNotIn("就属于工程PARTIAL", review)

    def test_partial_event_record_is_documented(self):
        skill = read("SKILL.md")
        for token in ("--partial-event", "request_key", "actual_model",
                      "fallback_used", "consult_result", "event_time"):
            self.assertIn(token, skill, f"SKILL.md 缺少事件记录字段 {token}")

    def test_repeat_consult_needs_new_evidence(self):
        for rel in ("SKILL.md", "references/consult.md"):
            text = read(rel)
            self.assertIn("同一问题、同一证据、同一阻塞状态不重复", text, rel)
            self.assertIn("新的实质性证据", text, rel)

    def test_review_has_no_automatic_triggers(self):
        for rel in ("SKILL.md", "references/final-review.md"):
            text = read(rel)
            for phrase in ("任务完成后", "CONSULT 完成后", "Copilot PASS", "补全治理流程"):
                self.assertIn(phrase, text, f"{rel} 缺少 REVIEW 禁止项：{phrase}")
            self.assertIn("CONSULT 不自动", text, rel)

    def test_request_key_does_not_define_semantic_repetition(self):
        """请求指纹只识别请求身份与缓存，不把排版/措辞变化当成新问题。"""
        for rel in ("SKILL.md", "references/consult.md"):
            text = re.sub(r"\s+", "", read(rel))
            self.assertIn("只决定请求身份与缓存匹配", text, rel)
            self.assertIn("排版", text, rel)
            self.assertIn("不构成新证据", text, rel)

    def test_candidate_change_does_not_force_rereview(self):
        for rel in ("SKILL.md", "references/final-review.md"):
            text = re.sub(r"\s+", "", read(rel))
            self.assertIn("不自动等于必须再次REVIEW", text, rel)

    def test_cost_authorization_is_not_export_authorization(self):
        for rel in ("SKILL.md", "references/consult.md"):
            text = re.sub(r"\s+", "", read(rel))
            self.assertIn("对外传输授权", text, rel)
            self.assertIn("超出边界须另行取得", text, rel)

    def test_review_is_independent_from_consult(self):
        skill = read("SKILL.md")
        self.assertIn("CONSULT 与 FINAL REVIEW 独立判断", skill)
        self.assertIn("CONSULT 不自动触发 FINAL REVIEW", skill)
        self.assertIn("CONSULT 不自动升级 REVIEW", read("references/final-review.md"))


    def test_review_opening_does_not_auto_upgrade_forced_consult(self):
        skill = re.sub(r"\s+", " ", read("SKILL.md"))
        self.assertIn("命中强制 CONSULT 本身不构成 REVIEW 条件", skill)
        self.assertIn("命中用户明确要求或有效转达时须执行", skill)
        rules = re.sub(r"\s+", " ", read("AGENTS.md"))
        self.assertIn("首次真实 PARTIAL 或新用户明确要求", rules)
        self.assertIn("新用户要求是新的义务事实", rules)
        self.assertIn("身份、响应及绑定校验有效", rules)
        self.assertIn("授权备用模型成功接管", rules)
        self.assertNotIn("只接受身份有效、未兜底且", rules)
        skill = re.sub(r"\s+", " ", read("SKILL.md"))
        self.assertIn("task-example-001", skill)
        self.assertIn("ZCode 独立核验", skill)
        self.assertNotIn("review-*.json verdict=partial", skill)
        review = re.sub(r"\s+", " ", read("references/final-review.md"))
        self.assertNotIn("§4.1 判断", review)

    def test_no_code_level_auto_trigger(self):
        """仓库没有自动触发器：兼容 Hook 恒 exit 0，且不导入调用模块。"""
        guard = read("scripts/copilot_stop_guard.py")
        self.assertIn("return 0", guard)
        for forbidden in ("import copilot_sol", "import sol_call", "subprocess",
                          "run_consult", "run_review"):
            self.assertNotIn(forbidden, guard, f"Hook 入口不应含 {forbidden}")


class HistoricalContractTests(unittest.TestCase):
    """C1–C10 保留为历史合同：原文不动，但不得再被当作当前默认策略。"""

    def test_original_contract_text_is_unchanged(self):
        ids = [cid for cid, _title, _text in SC.ORIGINAL_CONDITIONS]
        self.assertEqual(ids, [f"C{i}" for i in range(1, 11)])
        self.assertIn("宣告 PASS/BLOCKED 前必须 FINAL REVIEW",
                      SC.ORIGINAL_CONDITION_TEXTS["C4"])

    def test_conditions_doc_marks_contract_as_historical(self):
        text = read("references/conditions.md")
        self.assertIn("当前策略", text)
        self.assertIn("不代表当前默认调用策略", text)
        self.assertIn("逐字保留", text)

    def test_contract_digest_is_kept(self):
        self.assertEqual(SC.ORIGINAL_CONDITIONS_SHA256,
                         "1c64ffacf812774805c949c6471776a6398793878cd052d808b08d5d9ef9edf7")

    def test_legacy_consult_contract_still_enforced(self):
        """历史记录重放：默认 legacy 仍按六项严格校验。"""
        data = consult_data(alternatives=["只有一条"])
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_consult(data)
        self.assertEqual(ctx.exception.code, "cognition_consult_incomplete")
        self.assertIsNotNone(SC.normalize_consult(consult_data()))


class VersionedContractTests(unittest.TestCase):
    """V11.3.0 独立合同：编号、正文、摘要与 C1–C10 分别管理。"""

    def test_v113_ids_do_not_collide(self):
        self.assertEqual(list(SC.V113_CONDITION_IDS),
                         [f"V113-0{index}" for index in range(1, 7)])
        self.assertFalse(set(SC.V113_CONDITION_IDS) &
                         set(SC.ORIGINAL_CONDITION_IDS))

    def test_v113_contract_is_self_consistent(self):
        rows = SC.release_criteria()
        self.assertEqual(SC.criteria_contract_problems(rows), [])
        self.assertEqual(len(rows), len(SC.V113_CONDITIONS))
        self.assertEqual(len(SC.V113_CONDITIONS_SHA256), 64)

    def test_v113_text_drift_rejected(self):
        rows = SC.release_criteria()
        rows[0]["text"] = "改成摘要"
        self.assertIn("contract-text-drift:V113-01",
                      SC.criteria_contract_problems(rows))

    def test_mixing_contracts_rejected(self):
        rows = [SC.original_criteria()[0], SC.release_criteria()[0]]
        self.assertEqual(SC.criteria_contract_problems(rows),
                         ["contract-mixed-contracts"])

    def test_cli_loader_supports_both_contracts(self):
        original = CS.load_criteria("original")
        release = CS.load_criteria("v113")
        self.assertEqual([item["id"] for item in original],
                         list(SC.ORIGINAL_CONDITION_IDS))
        self.assertEqual([item["id"] for item in release],
                         list(SC.V113_CONDITION_IDS))
        self.assertIn("V113-01", CS.load_criteria("V113")[0]["id"])

    def test_conditions_doc_matches_v113_source_verbatim(self):
        """文档与机器唯一来源逐字一致：不许只写摘要或漏条。"""
        text = read("references/conditions.md")
        self.assertIn(SC.V113_CONDITIONS_SHA256, text)
        sections: dict[str, str] = {}
        current = ""
        buffer: list[str] = []
        for line in text.splitlines():
            if line.startswith("### V113-"):
                if current:
                    sections[current] = " ".join(buffer).strip()
                current = line[4:].split()[0]
                buffer = []
            elif line.startswith("### ") or line.startswith("## "):
                if current:
                    sections[current] = " ".join(buffer).strip()
                current, buffer = "", []
            elif current:
                buffer.append(line)
        if current:
            sections[current] = " ".join(buffer).strip()
        for cid, _title, body in SC.V113_CONDITIONS:
            self.assertIn(cid, sections, f"文档缺少 {cid} 小节")
            self.assertEqual(" ".join(sections[cid].split()),
                             " ".join(body.split()), f"{cid} 正文漂移")


class ConsultProblemTypeTests(unittest.TestCase):
    """CONSULT 默认通用模式：不按关键词分类，也不由关键词强制比较。"""

    def test_default_is_general_without_keyword_classification(self):
        """未指定类型时一律用通用模式：关键词不再决定问题类别。"""
        for question in ("根因是 A 还是 B？", "两个方案该怎么选？",
                         "核心状态机要怎么改？", "这里的越权风险怎么处理？",
                         "下一步先做什么？"):
            self.assertEqual(
                SC.resolve_consult_problem_type("", question), "general", question)
            self.assertEqual(
                SC.resolve_consult_problem_type("auto", question), "general", question)

    def test_explicit_type_is_still_respected(self):
        self.assertEqual(SC.resolve_consult_problem_type("root_cause"), "root_cause")
        self.assertEqual(SC.resolve_consult_problem_type("simple"), "simple")
        self.assertEqual(SC.resolve_consult_problem_type("option_choice"),
                         "option_choice")

    def test_general_mode_accepts_short_answer(self):
        """通用模式只要求独立判断与下一步：简单问题不必为格式补全字段。"""
        data = {"schema": SC.CONSULT_SCHEMA, "assessment": "先修 A",
                "next_actions": ["修 A"]}
        parsed = SC.normalize_consult(data, problem_type="general")
        self.assertEqual(parsed["assessment"], "先修 A")
        self.assertEqual(parsed["evidence_gaps"], [])
        self.assertEqual(parsed["options"], [])
        data["next_actions"] = []
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_consult(data, problem_type="general")
        self.assertEqual(ctx.exception.code, "cognition_consult_incomplete")

    def test_unknown_explicit_type_rejected_before_send(self):
        def transport(url, key, body, timeout):
            raise AssertionError("未知类型不应发出请求")
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.run_consult("材料", question="下一步？", problem_type="deep",
                           api_key="test", transport=transport)
        self.assertEqual(ctx.exception.code, "cognition_problem_type_invalid")

    def test_simple_type_needs_only_assessment_and_next_actions(self):
        data = consult_v5_data()
        for key in ("root_cause", "recommendation"):
            data[key] = ""
        data["challenges"] = []
        data["options"] = []
        data["risks"] = []
        data["evidence_gaps"] = []
        data["user_decision"] = []
        parsed = SC.normalize_consult(data, problem_type="simple")
        self.assertEqual(parsed["assessment"], "先修缓存键")
        data["next_actions"] = []
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_consult(data, problem_type="simple")
        self.assertEqual(ctx.exception.code, "cognition_consult_incomplete")

    def test_root_cause_type_requires_evidence_gap_disclosure(self):
        data = consult_v5_data(root_cause="")
        with self.assertRaises(SC.CognitionResponseError):
            SC.normalize_consult(data, problem_type="root_cause")
        # 声明判断不了而缺口为空：记诊断提示，不拒收（关键词硬拒会误杀）。
        data = consult_v5_data(root_cause="材料不足以判断根因", evidence_gaps=[])
        parsed = SC.normalize_consult(data, problem_type="root_cause")
        self.assertEqual(parsed["quality_hints"], ["evidence-gaps-absent"])
        data["evidence_gaps"] = ["缺少 12:00 之后的日志"]
        parsed = SC.normalize_consult(data, problem_type="root_cause")
        self.assertEqual(parsed["evidence_gaps"], ["缺少 12:00 之后的日志"])
        self.assertEqual(parsed["quality_hints"], [])

    def test_option_choice_requires_two_options(self):
        data = consult_v5_data(options=["只做这一条"])
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_consult(data, problem_type="option_choice")
        self.assertEqual(ctx.exception.code, "cognition_consult_incomplete")
        data["options"] = ["甲", "乙"]
        self.assertIsNotNone(
            SC.normalize_consult(data, problem_type="option_choice"))

    def test_option_choice_requires_recommendation(self):
        data = consult_v5_data(recommendation="")
        with self.assertRaises(SC.CognitionResponseError):
            SC.normalize_consult(data, problem_type="option_choice")

    def test_architecture_requires_risks_and_recommendation(self):
        data = consult_v5_data(risks=[])
        with self.assertRaises(SC.CognitionResponseError):
            SC.normalize_consult(data, problem_type="architecture")
        data = consult_v5_data(recommendation="")
        with self.assertRaises(SC.CognitionResponseError):
            SC.normalize_consult(data, problem_type="architecture")

    def test_security_requires_risks_and_actions(self):
        data = consult_v5_data(risks=[], next_actions=[])
        with self.assertRaises(SC.CognitionResponseError):
            SC.normalize_consult(data, problem_type="security")

    def test_legacy_v1_reply_still_parses_for_replay(self):
        """11.5.0 之前的 v1 回复仍按当时契约解析，只用于历史重放。"""
        parsed = SC.normalize_consult(consult_data(), problem_type="general")
        self.assertEqual(parsed["judgment"], "先修缓存键")
        data = consult_data(alternatives=["只有一条"])
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_consult(data)
        self.assertEqual(ctx.exception.code, "cognition_consult_incomplete")
        # 缺少 schema 的回复不再被猜成任意版本：失败关闭。
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_consult({"judgment": "x", "next_steps": ["y"]})
        self.assertEqual(ctx.exception.code, "cognition_schema_mismatch")

    def test_prompt_declares_type_and_spares_format_tax(self):
        prompt = SC.build_prompt("材料", question="下一步先做什么？",
                                 problem_type="simple")
        self.assertIn("简单问题", prompt)
        self.assertIn("不要为满足格式虚构备选", prompt)
        self.assertIn("本类型必填字段", prompt)

    def test_prompt_declares_required_fields_for_each_type(self):
        """每类问题的提示词都要列出本类型必填字段，而不是只在代码里约定。"""
        for ptype in SC.CONSULT_PROBLEM_TYPES:
            prompt = SC.build_prompt("材料", question="两个方案比较一下选哪个？",
                                     problem_type=ptype)
            contract = SC.consult_output_contract(ptype, needs_comparison=True)
            for field in SC.CONSULT_V5_REQUIRED[ptype]:
                self.assertIn(f"`{field}`", prompt, f"{ptype} 缺少 {field}")
                self.assertIn(f"`{field}`", contract, f"{ptype} 契约缺少 {field}")
            required = prompt.split("**本类型必填字段**", 1)[1]
            required = required.split("**可选字段", 1)[0]
            for field in SC.CONSULT_V5_REQUIRED[ptype]:
                self.assertIn(f"`{field}`", required)

    def test_architecture_no_longer_forces_alternatives(self):
        """架构问题不再强制备选/取舍；只有真的给出备选时才要求至少两项。"""
        single = consult_v5_data(risks=["迁移窗口"])
        parsed = SC.normalize_consult(single, problem_type="architecture")
        self.assertEqual(parsed["assessment"], "先修缓存键")
        one = consult_v5_data(options=["只此一条"], risks=["迁移窗口"])
        # 单项“备选”不是比较：既然给了备选，就必须至少两项。
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_consult(one, problem_type="architecture")
        self.assertIn("options", str(ctx.exception))
        two = consult_v5_data(options=["甲", "乙"], risks=["迁移窗口"])
        self.assertIsNotNone(
            SC.normalize_consult(two, problem_type="architecture"))
        prompt = SC.build_prompt("材料", question="核心状态机要怎么改？",
                                 problem_type="architecture")
        self.assertIn("只有确实需要比较时才给多条路线", prompt)
        self.assertNotIn("本问题要求比较路线", prompt)

    def test_default_prompt_is_general_consultation(self):
        prompt = SC.build_prompt("材料", question="下一步先做什么？")
        self.assertIn("通用咨询", prompt)
        self.assertIn("只有确实需要比较时才给多条路线", prompt)
        self.assertNotIn("本问题要求比较路线", prompt)
        contract = SC.consult_output_contract("general")
        self.assertIn("`assessment`", contract)
        self.assertIn("`next_actions`", contract)
        self.assertNotIn("本类型以比较为前提", contract)

    def test_comparison_intent_is_kept_for_legacy_replay_only(self):
        """关键词比较判定只服务 v11.3.0 及更早记录重放；新调用不依赖它。

        否定优先、背景提及不强制、方案甲乙可识别——这些历史口径必须保持稳定，
        否则旧记录无法按当时的规则复验；但当前契约只在显式 option_choice 时
        以比较为前提。
        """
        self.assertFalse(SC._current_needs_comparison("general"))
        self.assertFalse(SC._current_needs_comparison("architecture"))
        self.assertTrue(SC._current_needs_comparison("option_choice"))
        self.assertFalse(SC.consult_needs_comparison(
            "这次不做方案比较，直接给单一路线。"))
        self.assertFalse(SC.consult_needs_comparison("只给一条实现路线就行"))
        self.assertFalse(SC.consult_needs_comparison(
            "状态机怎么收敛？",
            "背景：上一轮比较过两套方案，但本次只问收敛顺序。"))
        self.assertTrue(SC.consult_needs_comparison(
            "状态机重构", "请比较两套实现并选出更稳的一套。"))
        self.assertTrue(SC.consult_needs_comparison(
            "状态机改造：方案甲与方案乙各有什么问题？"))
        self.assertTrue(SC.consult_needs_comparison("这两个实现哪个更稳？"))
        self.assertFalse(SC.consult_needs_comparison("这个比较难改，先定位根因。"))
        # 问题侧的明确请求必须立即生效，不能只在背景里才算。
        self.assertTrue(SC.consult_needs_comparison(
            "请比较 Redis 和 PostgreSQL 作为会话存储的方案"))
        # 裸词“分别”不是比较要求。
        self.assertFalse(SC.consult_needs_comparison(
            "请分别说明现有状态机的入口与退出条件"))
        # 背景里的历史否定不能压过本轮明确请求。
        self.assertTrue(SC.consult_needs_comparison(
            "请比较 Redis 与 PostgreSQL 的会话存储方案",
            "上一轮已经决定不做方案比较。"))
        # 只排除一个比较维度，仍要求比较另一个维度。
        self.assertTrue(SC.consult_needs_comparison(
            "不需要比较实现代价，但需比较稳定性"))
        # 背景自身被否定时，普通提及仍不触发。
        self.assertFalse(SC.consult_needs_comparison(
            "状态机怎么收敛？", "上一轮不做方案比较，只定了收敛顺序。"))
        # 否定词吞掉的“要比较/需比较”不是请求（子串误判）。
        self.assertFalse(SC.consult_needs_comparison("先给结论，不要比较"))
        self.assertFalse(SC.consult_needs_comparison("不需要比较，直接给单一路线"))
        self.assertFalse(SC.consult_needs_comparison("请不要比较代价，直接给单一路线"))
        # 连续否定不叠加成请求。
        self.assertFalse(SC.consult_needs_comparison(
            "核心状态机怎么改？不要比较代价，也不要比较稳定性。"))
        # 否定当前维度但明确要求比较另一维度，仍是要求比较。
        self.assertTrue(SC.consult_needs_comparison(
            "不要比较，但请比较 A 与 B 的稳定性"))
        self.assertTrue(SC.consult_needs_comparison(
            "不要比较代价，但要比较稳定性"))
        # “无需对比”“不对比”也是否定：其中的“需对比”不算请求。
        self.assertFalse(SC.consult_needs_comparison(
            "核心状态机无需对比两套设计，直接给推荐"))
        self.assertFalse(SC.consult_needs_comparison(
            "状态机怎么改？不对比，直接给结论"))
        # 单个方案标签只是提及，不是比较请求；两个标签被比较结构连起来才算。
        self.assertFalse(SC.consult_needs_comparison(
            "请核对既定的状态机方案 A 能否上线"))
        self.assertTrue(SC.consult_needs_comparison(
            "请核对方案 A 与方案 B 能否上线"))
        # “X 与 Y 的差异/不同”本身就是比较请求。
        self.assertTrue(SC.consult_needs_comparison(
            "请列出 Redis 与 PostgreSQL 在会话存储架构中的差异"))
        self.assertTrue(SC.consult_needs_comparison("这两个实现有何不同？"))

    def test_truncated_new_record_is_detected_by_version_not_type(self):
        """新记录丢了 problem_type 也必须识别为截断；真正的旧记录不受影响。"""
        def transport(url, key, body, timeout):
            text = json.dumps({
                "schema": SC.CONSULT_SCHEMA_V1,
                "judgment": "先修缓存键",
                "essence": "缓存未失效",
                "root_cause": "缓存未失效",
                "root_cause_evidence": "日志命中旧值",
                "approach_problems": "重试掩盖了根因",
                "alternatives": ["方案甲", "方案乙"],
                "tradeoffs": ["甲快乙稳"],
                "strategy": "先修根因",
                "risks": ["回归窗口"],
                "next_steps": ["先修缓存键"],
            }, ensure_ascii=False)
            return {
                "id": "resp_legacy_ok", "model": body.get("model"),
                "reasoning": {"effort": (body.get("reasoning") or {}).get("effort", "medium"), "mode": "standard"},
                "status": "completed",
                "output": [{"type": "message", "status": "completed",
                            "content": [{"type": "output_text", "text": text}]}],
                "usage": {}, "_http_status": 200,
            }

        record = SC.run_consult("材料", question="缓存为什么没失效？",
                                api_key="test", transport=transport)
        self.assertEqual(record["problem_type"], "general")
        self.assertEqual(SC.record_problem(record), [])
        # 回复同时满足历史契约：去掉类型与原文后，唯一的问题只应来自截断检测，
        # 不能靠“旧契约恰好解析失败”蒙对。
        truncated = dict(record)
        for key in ("question_text", "context_text", "problem_type"):
            truncated.pop(key)
        truncated["copilot_version"] = "11.3.0"
        as_legacy_primary(truncated)
        self.assertEqual(SC.record_problem(truncated), ["request-text-missing"])
        # 同一份记录标成真正的历史版本时仍走兼容重放，不得误报截断。
        historical = dict(truncated)
        historical["copilot_version"] = "11.2.1"
        self.assertEqual(SC.record_problem(historical), [])

    def test_architecture_record_replay_uses_record_version_contract(self):
        """重放按记录版本取契约：v11.3.0 仍要求比较，11.3.1 不再强制。"""
        def transport(url, key, body, timeout):
            text = json.dumps({
                "schema": SC.CONSULT_SCHEMA_V1,
                "judgment": "直接改状态机",
                "essence": "状态分散",
                "approach_problems": "分支散落",
                "risks": ["迁移窗口"],
                "strategy": "集中在单一状态机",
                "next_steps": ["先收敛状态"],
            }, ensure_ascii=False)
            return {
                "id": "resp_arch", "model": body.get("model"),
                "reasoning": {"effort": (body.get("reasoning") or {}).get("effort", "medium"), "mode": "standard"},
                "status": "completed",
                "output": [{"type": "message", "status": "completed",
                            "content": [{"type": "output_text", "text": text}]}],
                "usage": {}, "_http_status": 200,
            }

        record = SC.run_consult("材料", question="核心状态机要怎么改？",
                                problem_type="architecture", api_key="test",
                                transport=transport)
        self.assertFalse(record["needs_comparison"])
        self.assertEqual(SC.record_problem(record), [])
        # 当前契约下比较意图由类型确定性推导：直接改派生字段不会被采信。
        strict = dict(record)
        strict["needs_comparison"] = True
        self.assertIn("comparison-intent-mismatch", SC.record_problem(strict))
        # 新记录声明了类型却缺原文：视为记录不完整，不再静默退回存储值。
        truncated = dict(record)
        truncated.pop("question_text")
        self.assertIn("request-text-missing", SC.record_problem(truncated))

        compare = SC.run_consult("材料", question="两个架构方案比较一下选哪个？",
                                 problem_type="architecture", api_key="test",
                                 transport=transport)
        old = as_legacy_primary(dict(compare))
        old["copilot_version"] = "11.3.0"
        old["needs_comparison"] = True
        self.assertTrue(SC.record_problem(old),
                        "v11.3.0 架构记录要求比较时，单路线回复不应通过")
        current = dict(old)
        current["copilot_version"] = "11.3.1"
        current["needs_comparison"] = False
        self.assertEqual(SC.record_problem(current), [])

    def test_question_text_tamper_is_still_bound_to_request(self):
        """原文摘要与请求指纹绑定；比较意图只由类型决定，不再由关键词决定。"""
        def transport(url, key, body, timeout):
            text = json.dumps({
                "schema": SC.CONSULT_SCHEMA_V1,
                "judgment": "直接改状态机",
                "essence": "状态分散",
                "approach_problems": "分支散落",
                "risks": ["迁移窗口"],
                "strategy": "集中在单一状态机",
                "next_steps": ["先收敛状态"],
            }, ensure_ascii=False)
            return {
                "id": "resp_arch", "model": body.get("model"),
                "reasoning": {"effort": (body.get("reasoning") or {}).get("effort", "medium"), "mode": "standard"},
                "status": "completed",
                "output": [{"type": "message", "status": "completed",
                            "content": [{"type": "output_text", "text": text}]}],
                "usage": {}, "_http_status": 200,
            }

        record = SC.run_consult("材料", question="核心状态机要怎么改？",
                                problem_type="architecture", api_key="test",
                                transport=transport)
        # 落盘记录由 CLI 盖上调用器版本；这里补上同一字段，按当前契约重放。
        record["copilot_version"] = CS.__version__
        self.assertEqual(SC.record_problem(record), [])
        forged_question = "请比较方案甲与方案乙的迁移代价"
        # 只改原文不改指纹 → 原文与请求指纹不符。
        text_only = dict(record)
        text_only["question_text"] = forged_question
        self.assertIn("request-text-mismatch", SC.record_problem(text_only))
        # 原文与指纹一起改：当前契约下比较意图只由类型决定，记录仍自洽。
        forged = dict(record)
        forged["question_text"] = forged_question
        inputs = dict(forged["request_inputs"])
        inputs["question_sha256"] = hashlib.sha256(
            forged_question.encode("utf-8")).hexdigest()
        forged["request_inputs"] = inputs
        forged["request_key"] = SC.request_key_from_inputs(inputs)
        self.assertEqual(SC.record_problem(forged), [])
        # v11.3.0 记录仍按当时的文本判定重放，同一份篡改可被识别。
        forged_old = as_legacy_primary(dict(forged))
        forged_old["copilot_version"] = "11.3.0"
        self.assertIn("comparison-intent-mismatch", SC.record_problem(forged_old))

    def test_typed_consult_record_verify_uses_its_own_type(self):
        """verify 重放按记录里的 problem_type 校验，不能一律套用严格六项。"""
        def transport(url, key, body, timeout):
            text = json.dumps({"schema": SC.CONSULT_SCHEMA_V1, "judgment": "直接改",
                               "next_steps": ["改 A"]}, ensure_ascii=False)
            return {
                "id": "resp_test", "model": body.get("model"),
                "reasoning": {"effort": (body.get("reasoning") or {}).get("effort", "medium"), "mode": "standard"},
                "status": "completed",
                "output": [{"type": "message", "status": "completed",
                            "content": [{"type": "output_text", "text": text}]}],
                "usage": {}, "_http_status": 200,
            }

        record = SC.run_consult("材料", question="下一步先做什么？",
                                problem_type="simple", api_key="test",
                                transport=transport)
        self.assertEqual(record["problem_type"], "simple")
        self.assertEqual(SC.record_problem(record), [])
        strict = dict(record)
        strict["problem_type"] = "root_cause"
        problems = SC.record_problem(strict)
        self.assertTrue(problems, "改成根因类型后，简单回复不应通过校验")
        self.assertTrue(any("consult" in item or "reply" in item
                            for item in problems), problems)
        legacy = dict(record)
        legacy.pop("problem_type")
        legacy["copilot_version"] = "11.2.1"
        self.assertTrue(SC.record_problem(legacy),
                        "无 problem_type 的历史记录按 legacy 严格契约校验")

    def test_visual_pixel_rule_is_kept(self):
        intent = SC.visual_intent("评审这个界面是否合格？", "")
        self.assertTrue(intent["required"])

    def test_explicit_type_enters_fingerprint_but_auto_does_not(self):
        base = dict(mode="CONSULT", materials_sha256="m" * 64,
                    candidate_sha256="", model="gpt-6.2-sol",
                    context="", question="下一步？", criteria=None)
        auto = SC.request_input_facts(**base, problem_type="auto")
        general = SC.request_input_facts(**base, problem_type="general")
        explicit = SC.request_input_facts(**base, problem_type="root_cause")
        legacy = SC.request_input_facts(**base)
        self.assertNotIn("problem_type", auto)
        self.assertNotIn("problem_type", general)
        self.assertEqual(auto, legacy)
        self.assertEqual(general, legacy)
        self.assertEqual(explicit["problem_type"], "root_cause")
        self.assertNotEqual(SC.request_key_from_inputs(auto),
                            SC.request_key_from_inputs(explicit))

    def test_legacy_record_fingerprint_still_recomputes(self):
        """v11.2.1 记录是八项指纹：新增可选字段不得改变重算结果。"""
        inputs = {
            "mode": "CONSULT", "materials_sha256": "m" * 64,
            "candidate_sha256": "", "model": "gpt-6.2-sol",
            "images_sha256": "", "context_sha256": "c" * 64,
            "question_sha256": "q" * 64, "criteria_sha256": "",
        }
        expected = SC.hashlib.sha256(
            SC._canonical_text(inputs).encode("utf-8")).hexdigest()
        self.assertEqual(SC.request_key_from_inputs(inputs), expected)
        self.assertEqual(len(SC.request_input_facts(
            mode="CONSULT", materials_sha256="m" * 64, candidate_sha256="",
            model="gpt-6.2-sol", context="", question="q")), 8)


class NoImplicitRulingTests(unittest.TestCase):
    """CONSULT 只产出建议记录：不写 verdict，也不隐式生成 REVIEW 裁定。"""

    def test_consult_record_has_no_verdict(self):
        record = {
            "mode": "CONSULT", "requested_model": "gpt-6.2-sol",
            "actual_model": "gpt-6.2-sol", "fallback_used": False,
            "attempts_count": 1, "latency_ms": 1,
            "materials_sha256": "m" * 64, "reply_text": "{}",
            "problem_type": "root_cause",
            "judgment": "先修 A", "essence": "本质是状态错位",
            "root_cause": "缓存未失效", "root_cause_evidence": "日志命中旧值",
            "approach_problems": "重试掩盖了根因",
            "alternatives": ["方案甲", "方案乙"], "tradeoffs": ["甲快乙稳"],
            "risks": ["并发"], "priority": ["先修缓存键"],
            "next_steps": ["先修缓存键"],
        }
        original = SC.run_consult
        SC.run_consult = lambda *args, **kwargs: dict(record)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = os.path.join(tmp, "m.md")
                with open(materials, "w", encoding="utf-8") as fh:
                    fh.write("材料")
                out = os.path.join(tmp, "out")
                CS.main(["consult", "--materials", materials,
                         "--question", "根因为何？", "--out", out])
                names = [n for n in os.listdir(out) if n.endswith(".json")]
                self.assertEqual(len(names), 1)
                with open(os.path.join(out, names[0]), encoding="utf-8") as fh:
                    stored = json.load(fh)
                self.assertEqual(stored["mode"], "CONSULT")
                self.assertNotIn("verdict", stored)
                self.assertNotIn("ruling_valid", stored)
        finally:
            SC.run_consult = original

    def test_f33_consult_and_help_wording(self):
        self.assertIn("不阻断其他授权内工程工作，也不免除已触发的任务义务",
                      read("references/consult.md"))
        self.assertNotIn("不影响任何完成条件", read("references/consult.md"))
        script = read("scripts/copilot_sol.py")
        self.assertIn("默认 auto 视为 general，不按问题文本分类", script)
        self.assertNotIn("默认 auto 按问题文本分类", script)


if __name__ == "__main__":
    unittest.main()
