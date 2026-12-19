"""架构重构核心行为：请求身份一致性、执行反馈闭环、条件证据隔离。

对应本轮真实 CONSULT 复现的三个缺陷（D1 显式问题类型未进入提示词、D2 CLI 与记录
请求指纹不一致、D3 模型文本可冒充执行者依据）与新增的反馈闭环契约。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest

# 普通单测隔离：真实网络默认失败、凭据清除、HOME 指向临时目录。
_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
if _TEST_DIR not in sys.path:
    sys.path.insert(0, _TEST_DIR)
import _isolation_guard as _isolation  # noqa: E402
_isolation.activate()

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "scripts"))

import sol_call as SC  # noqa: E402


def reply(text: dict, model: str | None = None,
          effort: str | None = None) -> dict:
    model = model or SC.DEFAULT_MODEL
    return {
        "id": "resp_test", "model": model,
        "reasoning": {"effort": effort or SC.effort_for_model(model),
                      "mode": "standard"},
        "status": "completed",
        "output": [{"type": "message", "status": "completed",
                    "content": [{"type": "output_text",
                                 "text": json.dumps(text, ensure_ascii=False)}]}],
        "_http_status": 200,
    }


CONSULT_MIN = {"schema": "copilot-sol-consult/v2",
               "assessment": "先修根因",
               "recommendation": "统一解析入口",
               "risks": ["旧记录被误复用"],
               "next_actions": ["补回归"]}

PRIOR_REPLY = {
    "schema": "copilot-sol-consult/v2",
    "assessment": "根因在指纹解析不一致",
    "root_cause": "CLI 与传输层各自解析问题",
    "recommendation": "统一解析入口",
    "next_actions": ["加回归"],
    "risks": ["旧记录被误复用"],
    "evidence_gaps": ["未拿到真实反馈"],
}

# 真实生成的可重放父记录：带请求快照、原始回复与完整路由字段。
PRIOR_RECORD = SC.run_consult(
    "## 本次问题\n父咨询\n", question="怎么修？", context="背景",
    api_key="test", transport=lambda *a: reply(PRIOR_REPLY))


def _fallback_record(question: str = "怎么修？") -> dict:
    def transport(url, key, body, timeout):
        if body.get("model") == SC.DEFAULT_MODEL:
            raise SC.CognitionTimeoutError(
                "cognition_timeout", "timeout",
                error_class=SC.CLIENT_TIMEOUT)
        reasoning = body.get("reasoning") or {}
        return reply(PRIOR_REPLY, model=body.get("model"),
                     effort=reasoning.get("effort"))
    return SC.run_consult(
        "## 本次问题\n父咨询\n", question=question, context="背景",
        api_key="test", transport=transport)


def _v1_record() -> dict:
    text = {"schema": SC.CONSULT_SCHEMA_V1,
            "judgment": "v1 结论", "next_steps": ["v1 下一步"]}
    return SC.run_consult(
        "## 本次问题\n父咨询\n", question="怎么修？",
        api_key="test", transport=lambda *a: reply(text))



class QuestionResolutionTests(unittest.TestCase):
    """CLI 与传输层必须解析出同一个判断事项。"""

    def test_explicit_question_wins(self):
        materials = "## 本次问题\n材料里的问题\n"
        self.assertEqual(SC.resolve_consult_question(materials, "显式问题"),
                         "显式问题")

    def test_materials_section_is_fallback(self):
        materials = "## 背景\n其它内容\n\n## 本次问题\n材料里的问题\n"
        self.assertEqual(SC.resolve_consult_question(materials, ""),
                         "材料里的问题")

    def test_empty_when_neither(self):
        self.assertEqual(SC.resolve_consult_question("## 背景\n只有背景\n", ""),
                         "")

    def test_parenthetical_suffix_is_tolerated(self):
        """「本次问题（补充说明）」与「本次问题」等价，不得要求用户改标题。"""
        materials = "## 背景\n其它内容\n\n## 本次问题（第一轮判断的证伪与修订）\n问题正文\n"
        self.assertEqual(SC.resolve_consult_question(materials, ""),
                         "问题正文")

    def test_parenthetical_suffix_keeps_body(self):
        """只剥标题尾部括注，不吞小节正文。"""
        materials = "## 需要判断的事项(补充)\n问题甲\n\n## 问题乙\n其他\n"
        self.assertEqual(SC.resolve_consult_question(materials, ""),
                         "问题甲")

    def test_equal_semantics_for_cli_and_transport(self):
        """D2：同一材料下，CLI 口径的 request_key 与真实运行记录一致。"""
        materials = "## 本次问题\n缓存键为什么不失效？\n"
        captured: dict = {}

        def transport(url, key, body, timeout):
            captured["body"] = body
            return reply(CONSULT_MIN)

        result = SC.run_consult(materials, api_key="test", transport=transport)
        question = SC.resolve_consult_question(materials, "")
        cli_key = SC.request_identity(
            mode="CONSULT",
            materials_sha256=hashlib.sha256(materials.encode()).hexdigest(),
            candidate_sha256="", model=SC.DEFAULT_MODEL,
            images_sha256=SC.images_digest([]), context="", question=question,
            criteria=None, problem_type="auto",
            reasoning_effort=SC.effort_for_model(SC.DEFAULT_MODEL))
        self.assertEqual(cli_key, result["request_key"])
        # 记录里的问题也是同一来源，不再是空串。
        self.assertEqual(result["question_text"], "缓存键为什么不失效？")


class PromptConsistencyTests(unittest.TestCase):
    """D1：显式问题类型必须真正进入提示词，而不是只写进记录。"""

    def _prompt(self, **kwargs) -> str:
        captured: dict = {}

        def transport(url, key, body, timeout):
            captured["body"] = body
            return reply(CONSULT_MIN)

        SC.run_consult("材料", api_key="test", transport=transport, **kwargs)
        return json.dumps(captured["body"], ensure_ascii=False)

    def test_explicit_problem_type_reaches_prompt(self):
        prompt = self._prompt(question="架构怎么拆？", problem_type="architecture")
        self.assertIn("架构问题（architecture）", prompt)

    def test_generic_contract_absent_for_explicit_type(self):
        prompt = self._prompt(question="架构怎么拆？", problem_type="architecture")
        self.assertNotIn("通用咨询（general）", prompt)

    def test_prompt_requires_falsifier_and_evidence_gaps(self):
        prompt = self._prompt(question="怎么验证？")
        self.assertIn("falsifier", prompt)
        self.assertIn("evidence_gaps", prompt)

    def test_prompt_convention_for_investigation_requests(self):
        """11.12.0：调查请求复用 next_actions，必须把约定写进提示词。"""
        prompt = self._prompt(question="还缺什么证据？")
        for marker in ("调查[P0|P1|P2]", "最多 3 项", "决策影响"):
            self.assertIn(marker, prompt)


class PriorConsultTests(unittest.TestCase):
    def test_accepts_valid_consult(self):
        prior = SC.extract_prior_consult(dict(PRIOR_RECORD))
        self.assertEqual(prior["request_key"], PRIOR_RECORD["request_key"])
        self.assertEqual(prior["reply_sha256"], PRIOR_RECORD["reply_sha256"])
        self.assertEqual(prior["actual_model"], SC.DEFAULT_MODEL)
        self.assertIn("root_cause", prior)
        self.assertIn("CLI 与传输层", prior["root_cause"])

    def test_rejects_review_record(self):
        record = dict(PRIOR_RECORD, mode="FINAL REVIEW")
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.extract_prior_consult(record)
        self.assertEqual(ctx.exception.code, "cognition_prior_consult_invalid")

    def test_rejects_fallback_record(self):
        record = dict(PRIOR_RECORD, fallback_used=True)
        with self.assertRaises(SC.CognitionUsageError):
            SC.extract_prior_consult(record)

    def test_accepts_authorized_fallback_record_with_response_valid(self):
        record = _fallback_record()
        self.assertTrue(record["fallback_used"])
        prior = SC.extract_prior_consult(record)
        self.assertEqual(prior["actual_model"], SC.FALLBACK_MODELS[0])
        self.assertEqual(prior["request_key"], record["request_key"])

    def test_rejects_unauthorized_or_response_invalid_fallback(self):
        base = _fallback_record()
        for overrides in (
            {"actual_model": "gpt-unauthorized"},
            {"response_valid": False},
            {"identity_valid": False},
            {"fallback_tier": 2},
            {"model_attempt_order": [SC.DEFAULT_MODEL]},
        ):
            record = dict(base, **overrides)
            with self.subTest(overrides=overrides):
                with self.assertRaises(SC.CognitionUsageError):
                    SC.extract_prior_consult(record)

    def test_rejects_identity_invalid_record(self):
        record = dict(PRIOR_RECORD, identity_valid=False)
        with self.assertRaises(SC.CognitionUsageError):
            SC.extract_prior_consult(record)

    def test_rejects_missing_hashes(self):
        record = dict(PRIOR_RECORD)
        record.pop("reply_sha256")
        with self.assertRaises(SC.CognitionUsageError):
            SC.extract_prior_consult(record)

    def test_v1_aliases_are_read_not_rewritten(self):
        record = _v1_record()
        prior = SC.extract_prior_consult(record)
        self.assertEqual(prior["assessment"], "v1 结论")
        self.assertEqual(prior["next_actions"], ["v1 下一步"])

    def test_rejects_parent_without_reply_text(self):
        record = dict(PRIOR_RECORD)
        record.pop("reply_text")
        with self.assertRaises(SC.CognitionUsageError):
            SC.extract_prior_consult(record)

    def test_rejects_tampered_parent_judgment(self):
        record = dict(PRIOR_RECORD, assessment="tampered")
        with self.assertRaises(SC.CognitionUsageError):
            SC.extract_prior_consult(record)


class FeedbackBlockTests(unittest.TestCase):
    def test_feedback_precedes_prior_judgment(self):
        block = SC.feedback_block({"request_key": "rk", "reply_sha256": "rs"},
                                  "测试 434 全部通过")
        self.assertLess(block.index("执行反馈"), block.index("上一轮判断"))

    def test_prior_is_labeled_as_judgment(self):
        block = SC.feedback_block({"request_key": "rk", "reply_sha256": "rs"},
                                  "")
        self.assertIn("它是判断，不是新证据", block)
        self.assertIn("rk", block)
        self.assertIn("rs", block)

    def test_revision_requirements_present(self):
        block = SC.feedback_block({"request_key": "rk", "reply_sha256": "rs"},
                                  "反馈")
        for marker in ("仍成立", "被新证据推翻", "falsifier", "evidence_gaps"):
            self.assertIn(marker, block)

    def test_revision_requirements_request_delta_not_replay(self):
        """11.11.1：反馈轮要增量，不是把父记录重新展开一遍。

        旧指令要求「逐项复验 + 再给完整修订判断」，实测 T3 在六个字段重复同一
        方案。这里锁定新指令的语义约束，防止回退成全文重述。
        """
        block = SC.feedback_block({"request_key": "rk", "reply_sha256": "rs"},
                                  "反馈")
        for marker in ("决策增量", "不是待重写的正文", "已完成的不重写",
                       "已关闭", "尚未执行的动作（含仍开放的验收与边界验证）仍要列入"):
            self.assertIn(marker, block)
        # 旧措辞「再给修订后的判断」与逐项全文复述的要求必须消失。
        self.assertNotIn("再给修订后的判断", block)
        self.assertNotIn("先逐项说明上一轮判断", block)

    def test_empty_returns_empty(self):
        self.assertEqual(SC.feedback_block(None, ""), "")
        self.assertEqual(SC.feedback_digest(None, ""), "")

    def test_too_large_rejected(self):
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.feedback_block(None, "x" * (SC.FEEDBACK_CHAR_LIMIT + 1))
        self.assertEqual(ctx.exception.code, "cognition_feedback_too_large")

    def test_digest_is_stable_and_sensitive(self):
        prior = SC.extract_prior_consult(dict(PRIOR_RECORD))
        first = SC.feedback_digest(prior, "测试通过")
        self.assertEqual(first, SC.feedback_digest(dict(prior), "测试通过"))
        self.assertNotEqual(first, SC.feedback_digest(prior, "测试失败"))

    def test_prior_excerpt_is_bounded(self):
        """父摘要必须限额：旧长篇建议不得把反馈轮上下文重新灌大。"""
        prior = {
            "request_key": "rk", "reply_sha256": "rs",
            "assessment": "结" * 5000,
            "solution": ["方案" * 500 for _ in range(8)],
            "risks": ["风险" * 400 for _ in range(8)],
            "evidence_gaps": ["缺口"] * 50,
        }
        stats = SC.feedback_stats(prior, "本轮执行结果")
        self.assertLessEqual(stats["prior_chars"], SC.PRIOR_EXCERPT_CHAR_LIMIT)
        self.assertTrue(stats["prior_fields_truncated"] or
                        stats["prior_fields_skipped"])
        block = SC.feedback_block(prior, "本轮执行结果")
        self.assertLess(len(block), SC.PRIOR_EXCERPT_CHAR_LIMIT + 3000)
        # 完整父记录仍可按 request_key 追溯，而不是被悄悄丢弃。
        self.assertIn("完整父记录", block)

    def test_prior_excerpt_keeps_relevant_fields_first(self):
        prior = {"request_key": "rk", "reply_sha256": "rs",
                 "assessment": "结论", "recommendation": "推荐",
                 "next_actions": ["下一步"], "evidence_gaps": ["缺口"]}
        stats = SC.feedback_stats(prior, "")
        self.assertEqual(stats["prior_fields_included"][:3],
                         ["assessment", "recommendation", "evidence_gaps"])
        self.assertEqual(stats["prior_fields_skipped"], [])

    def test_cross_version_prior_is_labeled(self):
        """父记录版本可能早于候选：必须显式提示适用性，不默认可直接复用。"""
        prior = {"request_key": PRIOR_RECORD["request_key"],
                 "reply_sha256": PRIOR_RECORD["reply_sha256"],
                 "copilot_version": "11.10.0",
                 "assessment": PRIOR_RECORD["assessment"]}
        block = SC.feedback_block(prior, "")
        self.assertIn("11.10.0", block)
        self.assertIn("不证明适用于当前候选", block)

    def test_stats_segments_do_not_exceed_block(self):
        prior = SC.extract_prior_consult(dict(PRIOR_RECORD))
        stats = SC.feedback_stats(prior, "执行结果")
        self.assertLessEqual(
            stats["execution_chars"] + stats["prior_chars"] +
            stats["instructions_chars"], stats["chars"])

    def test_investigation_items_are_prioritized_in_prior_excerpt(self):
        """11.12.0：未解决调查请求不能被普通长建议挤出父摘要预算。"""
        prior = {"request_key": "rk", "reply_sha256": "rs",
                 "assessment": "结论",
                 "next_actions": ["普通建议" + "甲" * 200,
                                  "调查[P0]｜缺日志｜拿到失败原文｜决定是否重设计｜有原文"],
                 "evidence_gaps": ["缺口"]}
        excerpt, _stats = SC.prior_excerpt(prior)
        text = "\n".join(excerpt)
        investigation = text.index("调查[P0]")
        normal = text.index("普通建议")
        self.assertLess(investigation, normal)
        self.assertIn("有原文", text)

    def test_investigation_item_keeps_completion_signal_tail(self):
        """超长调查项截断时必须保留尾部（完成信号），而不是只留开头。"""
        item = ("调查[P0]｜" + "问题" * 120 + "｜" + "证据" * 80 +
                "｜决定是否返工｜完成信号-日志可复现")
        self.assertGreater(len(item), SC.PRIOR_ITEM_CHAR_LIMIT)
        clipped = SC._clip_prior_item(item, SC.PRIOR_ITEM_CHAR_LIMIT,
                                      keep_tail=True)
        self.assertIn("完成信号-日志可复现", clipped)
        self.assertIn(SC.PRIOR_TRUNCATION_MARK, clipped)
        plain = SC._clip_prior_item(item, SC.PRIOR_ITEM_CHAR_LIMIT)
        self.assertNotIn("完成信号-日志可复现", plain)

    def test_non_investigation_order_and_dedupe(self):
        prior = {"request_key": "rk", "reply_sha256": "rs",
                 "assessment": "结论",
                 "next_actions": ["第二步", "第一步", "第二步"],
                 "evidence_gaps": ["缺口"]}
        excerpt, _stats = SC.prior_excerpt(prior)
        text = "\n".join(excerpt)
        self.assertEqual(text.count("第二步"), 1)
        self.assertLess(text.index("第二步"), text.index("第一步"))

    def test_feedback_block_requires_investigation_disposition(self):
        """反馈轮必须处理父摘要里的调查请求，并说明证据适用性。"""
        block = SC.feedback_block({"request_key": "rk", "reply_sha256": "rs"},
                                  "反馈")
        for marker in ("ADOPTED", "MODIFIED", "REJECTED", "证据适用性",
                       "父记录 request_key", "ADOPTED 不等于已解决",
                       "不是完整待办清单"):
            self.assertIn(marker, block)

    def test_closed_receipt_is_not_prioritized_as_investigation(self):
        """已解决回执用「P0｜父调查…」形式，不得再次被当作待办调查前置。"""
        prior = {"request_key": "rk", "reply_sha256": "rs",
                 "assessment": "结论",
                 "next_actions": [
                     "P0｜父调查[1/P0] ADOPTED、已解决",
                     "调查[2/P0]｜仍缺证据｜拿到日志｜决定是否返工｜有日志",
                 ],
                 "evidence_gaps": ["缺口"]}
        excerpt, _stats = SC.prior_excerpt(prior)
        text = "\n".join(excerpt)
        self.assertLess(text.index("调查[2/P0]"), text.index("P0｜父调查"))

    def test_three_investigations_survive_long_fields(self):
        """长 assessment/recommendation/solution 下，3 个调查项仍须全部可定位。"""
        prior = {
            "request_key": "rk", "reply_sha256": "rs",
            "assessment": "结" * 900,
            "recommendation": "推" * 900,
            "next_actions": [
                f"调查[{i}/P0]｜问题{i}｜证据{i}｜决策{i}｜完成{i}" for i in (1, 2, 3)
            ] + ["普通行动" + "甲" * 200],
            "root_cause": "根" * 900,
            "solution": ["方" * 900],
            "evidence_gaps": ["缺口"],
        }
        excerpt, stats = SC.prior_excerpt(prior)
        text = "\n".join(excerpt)
        for i in (1, 2, 3):
            self.assertIn(f"调查[{i}/P0]", text)
        self.assertIn("next_actions", stats["fields_included"])
        self.assertLess(text.index("调查[1/P0]"), text.index("普通行动"))

    def test_partial_investigation_survives_second_summary(self):
        """跨代：第一代摘要 → 第二代部分解决回执 → 第二代摘要仍可定位未决项。"""
        first = {"request_key": "rk1", "reply_sha256": "rs1",
                 "assessment": "结论1",
                 "next_actions": ["调查[1/P0]｜A｜证据A｜决策A｜完成A",
                                  "调查[2/P0]｜B｜证据B｜决策B｜完成B"],
                 "evidence_gaps": ["缺口1"]}
        first_excerpt, _ = SC.prior_excerpt(first)
        self.assertIn("调查[2/P0]", "\n".join(first_excerpt))
        second = {"request_key": "rk2", "reply_sha256": "rs2",
                  "assessment": "结论2",
                  "next_actions": [
                      "P0｜父调查[1/P0] ADOPTED、已解决",
                      "调查[2/P0]｜B 部分解决，仍需日志｜日志原文｜决定是否返工｜完成信号-日志",
                  ],
                  "evidence_gaps": ["缺口2"]}
        second_excerpt, _stats = SC.prior_excerpt(second)
        text = "\n".join(second_excerpt)
        self.assertIn("调查[2/P0]", text)
        self.assertIn("完成信号-日志", text)
        self.assertLess(text.index("调查[2/P0]"), text.index("P0｜父调查[1/P0]"))


class FeedbackRequestTests(unittest.TestCase):
    """反馈材料进入请求身份与记录，但不改变 FINAL REVIEW 语义。"""

    def _run(self, materials="## 本次问题\n怎么拆？\n", **kwargs) -> tuple[dict, dict]:
        captured: dict = {}

        def transport(url, key, body, timeout):
            captured["body"] = body
            return reply(CONSULT_MIN)

        result = SC.run_consult(materials, api_key="test",
                                transport=transport, **kwargs)
        return result, captured

    def test_request_key_changes_with_feedback(self):
        materials = "## 本次问题\n怎么拆？\n"
        plain, _ = self._run(materials)
        with_feedback, _ = self._run(materials, feedback="执行结果：测试通过")
        self.assertNotEqual(plain["request_key"], with_feedback["request_key"])

    def test_record_carries_feedback_metadata(self):
        prior = SC.extract_prior_consult(dict(PRIOR_RECORD))
        result, _ = self._run(feedback="执行结果：测试通过", prior_consult=prior)
        feedback = result["feedback"]
        self.assertTrue(feedback["has_execution_feedback"])
        self.assertEqual(feedback["prior_request_key"],
                         PRIOR_RECORD["request_key"])
        self.assertEqual(feedback["prior_reply_sha256"],
                         PRIOR_RECORD["reply_sha256"])
        self.assertEqual(feedback["prior_model"], SC.DEFAULT_MODEL)
        self.assertEqual(result["request_inputs"]["feedback_sha256"],
                         feedback["sha256"])
        self.assertTrue(feedback["sha256"])
        # 组成计量随记录落盘：执行反馈 / 父摘要 / 修订要求可分别核对。
        self.assertGreater(feedback["execution_chars"], 0)
        self.assertGreater(feedback["prior_chars"], 0)
        self.assertLessEqual(feedback["prior_chars"], SC.PRIOR_EXCERPT_CHAR_LIMIT)

    def test_feedback_text_reaches_prompt(self):
        _, captured = self._run(feedback="执行结果：434 测试通过")
        prompt = json.dumps(captured["body"], ensure_ascii=False)
        self.assertIn("434 测试通过", prompt)
        self.assertIn("本轮修订要求", prompt)

    def test_review_rejects_feedback(self):
        materials = ("## 1. 评审范围\n候选。\n## 2. 关键证据\n测试。\n"
                     "## 3. 未验证事项\n无\n## 4. 剩余风险\n无\n")
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.run_review(materials, candidate={"candidate_sha256": "abc"},
                          criteria=[{"id": "C1", "text": "x"}],
                          feedback="执行反馈", api_key="test",
                          transport=lambda *a: reply({
                              "schema": "copilot-sol-final-review/v2",
                              "status": "pass", "criteria": []}))
        self.assertEqual(ctx.exception.code, "cognition_feedback_not_consult")


class ExecutorEvidenceIsolationTests(unittest.TestCase):
    """D3：模型文本不能冒充执行者依据；执行者未给依据时不得算 met。"""

    def test_model_text_not_used_as_executor_evidence(self):
        criteria = [{"id": "C1", "text": "执行者声明", "owner": "executor",
                     "status": "met"}]
        result = {"verdict": "pass",
                  "criteria": [{"id": "C1", "status": "met",
                                "evidence": "模型编造的依据"}]}
        SC.apply_criteria_ownership(result, criteria, identity_valid=True,
                                    candidate_echo_ok=True)
        row = result["criteria"][0]
        self.assertEqual(row["status"], "unverified")
        self.assertEqual(row["evidence"], "")
        self.assertEqual(row["model_evidence"], "模型编造的依据")

    def test_declared_executor_evidence_is_kept(self):
        criteria = [{"id": "C1", "text": "执行者声明", "owner": "executor",
                     "status": "met", "evidence": "真实测试输出"}]
        result = {"verdict": "pass",
                  "criteria": [{"id": "C1", "status": "met",
                                "evidence": "模型声称"}]}
        SC.apply_criteria_ownership(result, criteria, identity_valid=True,
                                    candidate_echo_ok=True)
        row = result["criteria"][0]
        self.assertEqual(row["status"], "met")
        self.assertEqual(row["evidence"], "真实测试输出")
        self.assertEqual(row["model_evidence"], "模型声称")


class FeedbackCliTests(unittest.TestCase):
    """CLI 是真实入口：反馈参数必须进入记录，无效父记录必须在发送前拒绝。"""

    def _write(self, path: str, text: str) -> str:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def _records(self, out: str) -> list[dict]:
        if not os.path.isdir(out):
            return []
        rows = []
        for name in sorted(os.listdir(out)):
            if name.endswith(".json"):
                with open(os.path.join(out, name), encoding="utf-8") as fh:
                    rows.append(json.load(fh))
        return rows

    def test_cli_records_feedback_association(self):
        """同一入口内：解析问题、算指纹、写 journal、发请求、落记录必须一致。"""
        from unittest import mock

        import copilot_sol as CS

        real = SC.run_consult

        def fake(*args, **kwargs):
            kwargs["api_key"] = "test"
            kwargs["transport"] = lambda *a: reply(CONSULT_MIN)
            return real(*args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            materials = self._write(os.path.join(tmp, "m.md"),
                                    "## 本次问题\n反馈后判断是否成立？\n")
            prior = self._write(os.path.join(tmp, "prior.json"),
                                json.dumps(PRIOR_RECORD, ensure_ascii=False))
            feedback = self._write(os.path.join(tmp, "fb.md"),
                                   "EXECUTED: 434 测试通过\n"
                                   "REPORTED: 未同步运行时\n")
            out = os.path.join(tmp, "out")
            import contextlib
            import io
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.object(CS.SC, "run_consult", fake):
                with contextlib.redirect_stdout(stdout), \
                        contextlib.redirect_stderr(stderr):
                    code = CS.main(["consult", "--materials", materials,
                                    "--prior-consult", prior,
                                    "--feedback", feedback, "--out", out])
            self.assertEqual(code, 0, stderr.getvalue())
            record = self._records(out)[0]
            self.assertTrue(record["ok"])
            self.assertEqual(record["question_text"], "反馈后判断是否成立？")
            self.assertEqual(record["feedback"]["prior_request_key"],
                             PRIOR_RECORD["request_key"])
            self.assertTrue(record["feedback"]["has_execution_feedback"])
            self.assertEqual(record["request_inputs"]["feedback_sha256"],
                             record["feedback"]["sha256"])
            self.assertEqual(record["request_inputs"]["question_sha256"],
                             hashlib.sha256(
                                 "反馈后判断是否成立？".encode()).hexdigest())

    def test_cli_rejects_review_prior_before_send(self):
        import subprocess
        cli = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "scripts", "copilot_sol.py")
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._write(os.path.join(tmp, "m.md"),
                                    "## 本次问题\n怎么拆？\n")
            prior = self._write(os.path.join(tmp, "prior.json"),
                                json.dumps(dict(PRIOR_RECORD,
                                                mode="FINAL REVIEW")))
            out = os.path.join(tmp, "out")
            proc = subprocess.run(
                [sys.executable, "-B", cli, "consult",
                 "--materials", materials, "--prior-consult", prior,
                 "--out", out],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b"cognition_prior_consult_invalid", proc.stderr)
            self.assertEqual(self._records(out), [])


if __name__ == "__main__":
    unittest.main()
