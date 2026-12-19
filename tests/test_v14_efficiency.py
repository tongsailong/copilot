"""V14.0.0：总等待预算、统计归因、提示词/上下文去重与 REVIEW 预检提示回归。"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
if _TEST_DIR not in sys.path:
    sys.path.insert(0, _TEST_DIR)
import _isolation_guard as _isolation  # noqa: E402
_isolation.activate()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, TOOLS)

import copilot_preflight as PF  # noqa: E402
import copilot_prompts as PR  # noqa: E402
import copilot_sol as CS  # noqa: E402
import sol_call as SC  # noqa: E402
import task_metrics as TM  # noqa: E402


def _reply(model: str = SC.DEFAULT_MODEL) -> dict:
    text = json.dumps({
        "schema": "copilot-sol-consult/v2",
        "assessment": "先核对现场证据",
        "next_actions": ["运行定向验证"],
    }, ensure_ascii=False)
    return {
        "id": "resp_v14",
        "model": model,
        "status": "completed",
        "output": [{"type": "message", "status": "completed",
                    "content": [{"type": "output_text", "text": text}]}],
        "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        "_http_status": 200,
    }


def _write(path: str, content: str) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)
    return path


class WaitBudgetTests(unittest.TestCase):
    def test_primary_timeout_uses_remaining_budget_and_fallback_succeeds(self):
        clock = [0.0]
        seen: list[float] = []

        def transport(url, key, body, timeout):
            seen.append(timeout)
            if len(seen) == 1:
                clock[0] += 300.0
                raise SC.CognitionTimeoutError(
                    "cognition_timeout", "timeout",
                    error_class=SC.CLIENT_TIMEOUT)
            clock[0] += 184.0
            return _reply(SC.ASTRA_MODEL)

        with mock.patch.object(SC.time, "monotonic", lambda: clock[0]):
            result = SC.run_consult(
                "材料", question="如何修复？", api_key="test",
                transport=transport, total_timeout=510)
        self.assertEqual(seen, [300.0, 210.0])
        self.assertEqual(result["actual_model"], SC.ASTRA_MODEL)
        self.assertTrue(result["fallback_used"])
        self.assertEqual(result["total_latency_ms"], 484000)
        self.assertEqual(result["attempts"][1]["attempt_timeout_ms"], 210000)
        self.assertEqual(result["wait_budget"]["total_ms"], 510000)
        self.assertFalse(result["wait_budget"]["budget_exhausted"])
        self.assertEqual(SC.record_problem(result), [])

    def test_fast_primary_failure_keeps_full_fallback_timeout(self):
        clock = [0.0]
        seen: list[float] = []

        def transport(url, key, body, timeout):
            seen.append(timeout)
            if len(seen) == 1:
                clock[0] += 46.0
                raise SC.CognitionUpstreamError(
                    "cognition_upstream_error", "HTTP 500",
                    http_status=500, error_class=SC.UPSTREAM_SERVER)
            clock[0] += 100.0
            return _reply(SC.ASTRA_MODEL)

        with mock.patch.object(SC.time, "monotonic", lambda: clock[0]):
            result = SC.run_consult(
                "材料", question="如何修复？", api_key="test",
                transport=transport, total_timeout=510)
        self.assertEqual(seen, [300.0, 300.0])
        self.assertTrue(result["fallback_used"])
        self.assertEqual(result["total_latency_ms"], 146000)

    def test_budget_exhaustion_stops_before_third_attempt_and_records_failure(self):
        clock = [0.0]
        seen: list[float] = []

        def transport(url, key, body, timeout):
            seen.append(timeout)
            clock[0] += timeout
            raise SC.CognitionTimeoutError(
                "cognition_timeout", "timeout",
                error_class=SC.CLIENT_TIMEOUT)

        with mock.patch.object(SC.time, "monotonic", lambda: clock[0]):
            with self.assertRaises(SC.CognitionTimeoutError) as ctx:
                SC.run_consult(
                    "材料", question="如何修复？", api_key="test",
                    transport=transport, total_timeout=510)
        exc = ctx.exception
        self.assertEqual(seen, [300.0, 210.0])
        self.assertEqual(len(exc.attempts), 2)
        self.assertTrue(exc.budget_exhausted)
        self.assertTrue(exc.wait_budget["budget_exhausted"])
        self.assertEqual(exc.wait_budget["total_ms"], 510000)
        self.assertEqual(exc.wait_budget["remaining_ms"], 0)
        with tempfile.TemporaryDirectory() as tmp:
            path = CS.write_failure(
                tmp, mode="CONSULT", exc=exc, materials="材料",
                candidate=None, model=SC.DEFAULT_MODEL, request_key="k-budget")
            with open(path, encoding="utf-8") as fh:
                record = json.load(fh)
        self.assertTrue(record["budget_exhausted"])
        self.assertEqual(record["wait_budget"]["total_ms"], 510000)
        self.assertTrue(record["wait_budget"]["budget_exhausted"])
        self.assertTrue(SC.verify_failure_record(record)["failure_evidence_valid"])

    def test_invalid_total_timeout_rejects_before_send(self):
        called = []

        def transport(*args):
            called.append(args)
            return _reply()

        for bad in (0, -1, float("nan"), "abc"):
            with self.subTest(bad=bad):
                with self.assertRaises(SC.CognitionUsageError) as ctx:
                    SC.run_consult("材料", question="问题", api_key="test",
                                   transport=transport, total_timeout=bad)
                self.assertEqual(ctx.exception.code,
                                 "cognition_total_timeout_invalid")
        self.assertEqual(called, [])

    def test_cli_exposes_total_timeout_default(self):
        parser = CS.build_parser()
        args = parser.parse_args([
            "consult", "--materials", "m.md", "--question", "问题"])
        self.assertEqual(args.total_timeout, SC.DEFAULT_TOTAL_TIMEOUT)
        self.assertEqual(SC.DEFAULT_TOTAL_TIMEOUT, 510.0)


class MetricsAttributionTests(unittest.TestCase):
    def _record(self, key: str, *, version: str, total_latency: int,
                attempts: list[dict], tokens: int,
                stamp: str = "2026-12-13T10:00:00+08:00") -> dict:
        return {
            "schema": "copilot-sol-consult/v2",
            "mode": "CONSULT",
            "ok": True,
            "reply_text": "{}",
            "request_key": key,
            "copilot_version": version,
            "completed_at": stamp,
            "requested_model": SC.DEFAULT_MODEL,
            "actual_model": attempts[-1]["model"],
            "fallback_used": attempts[-1]["model"] != SC.DEFAULT_MODEL,
            "materials_sha256": "a" * 64,
            "question_sha256": "b" * 64,
            "context_sha256": "c" * 64,
            "request_inputs": {
                "mode": "CONSULT", "model": SC.DEFAULT_MODEL,
                "materials_sha256": "a" * 64,
                "candidate_sha256": "", "images_sha256": "",
                "context_sha256": "c" * 64,
                "question_sha256": "b" * 64,
                "criteria_sha256": "",
            },
            "attempts": attempts,
            "attempts_count": len(attempts),
            "latency_ms": attempts[-1]["latency_ms"],
            "total_latency_ms": total_latency,
            "usage": {"input_tokens": tokens // 2, "output_tokens": tokens // 2,
                      "total_tokens": tokens},
        }

    def test_failure_fallback_cost_and_logical_duplicate_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec1 = self._record(
                "k1", version="13.0.0", total_latency=150, tokens=100,
                attempts=[
                    {"model": SC.DEFAULT_MODEL, "ok": False,
                     "request_attempted": True,
                     "send_observed": "response_received", "latency_ms": 50},
                    {"model": SC.LEGACY_PRIMARY_MODEL, "ok": True,
                     "request_attempted": True,
                     "send_observed": "response_received", "latency_ms": 100},
                ])
            rec2 = self._record(
                "k2", version="14.0.0", total_latency=80, tokens=120,
                stamp="2026-12-13T10:05:00+08:00",
                attempts=[{"model": SC.DEFAULT_MODEL, "ok": True,
                           "request_attempted": True,
                           "send_observed": "response_received",
                           "latency_ms": 80}])
            _write(os.path.join(tmp, "r1.json"), json.dumps(rec1))
            _write(os.path.join(tmp, "r2.json"), json.dumps(rec2))
            report = TM.build_call_report(records=[tmp],
                                          nonformal_records=[])
            m = report["metrics"]
            cost = m["failure_and_fallback_cost"]["value"]
            self.assertEqual(cost["failed_attempts"], 1)
            self.assertEqual(cost["failed_attempt_latency_ms"], 50)
            self.assertEqual(cost["fallback_attempt_latency_ms"], 100)
            self.assertEqual(cost["fallback_records"], 1)
            self.assertEqual(cost["fallback_success_records"], 1)
            self.assertEqual(m["request_wait_ms_total"]["value"], 230)
            self.assertEqual(m["latency_ms_total"]["value"], 230)
            dup = m["logical_input_duplicates"]["value"]
            self.assertEqual(dup["duplicate_groups"], 1)
            self.assertEqual(dup["duplicate_records"], 2)
            self.assertEqual(dup["groups"][0]["request_keys"],
                             ["request_key:k1", "request_key:k2"])
            self.assertEqual(dup["same_material_groups_count"], 1)
            self.assertEqual(dup["same_material_duplicate_records"], 2)
            self.assertIn("绝不作为缓存", m["logical_input_duplicates"]["dedup"])
            legacy = dict(rec1)
            legacy.pop("request_inputs")
            legacy["request_key"] = "k3"
            self.assertEqual(
                TM._logical_input_fingerprint(legacy, "CONSULT"), "")

    def test_cpa_requires_or_derives_bounded_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = self._record(
                "k1", version="14.0.0", total_latency=10, tokens=10,
                attempts=[{"model": SC.DEFAULT_MODEL, "ok": True,
                           "request_attempted": True,
                           "send_observed": "response_received",
                           "latency_ms": 10}])
            _write(os.path.join(tmp, "r.json"), json.dumps(rec))
            db = os.path.join(tmp, "usage.db")
            conn = sqlite3.connect(db)
            conn.execute(
                "create table usage_events (timestamp text, model text, "
                "reasoning_effort text, endpoint text, request_id text, "
                "failed integer, total_tokens integer)")
            conn.executemany(
                "insert into usage_events values (?,?,?,?,?,?,?)",
                [("2026-12-13T10:00:00+08:00", "gpt-6.3-astra", "medium",
                  "POST /v1/responses", "trace-in", 0, 10),
                 ("2025-01-01T00:00:00+08:00", "gpt-6.3-astra", "high",
                  "POST /v1/responses", "trace-old", 0, 999)])
            conn.commit()
            conn.close()
            derived = TM.build_call_report(
                records=[tmp], nonformal_records=[], cpa_db=db)
            self.assertEqual(
                derived["coverage"]["cpa"]["window_source"], "record_coverage")
            self.assertEqual(
                derived["cpa_reconciliation"]["responses_endpoint"]["count"], 1)
            refused = TM.build_call_report(
                records=[], nonformal_records=[], cpa_db=db)
            self.assertFalse(refused["source_status"]["records_configured"])
            self.assertFalse(refused["coverage"]["cpa"]["available"])
            self.assertEqual(refused["coverage"]["cpa"]["reason"],
                             "cpa-window-required")
            self.assertIn("未提供任何记录目录",
                          " ".join(refused["limitations"]))
            self.assertEqual(refused["cpa_reconciliation"], {})


class PromptContextEfficiencyTests(unittest.TestCase):
    def test_prompt_contracts_not_repeated_as_prose(self):
        consult = PR.build_prompt("材料", mode="CONSULT", question="如何修复？")
        review = PR.build_prompt(
            "材料", mode="REVIEW",
            candidate={"candidate_sha256": "a" * 64, "workspace": "/tmp"},
            criteria=[{"id": "C1", "text": "条件"}])
        self.assertNotIn("## 输出要求", consult)
        self.assertNotIn("## 裁定要求", review)
        self.assertEqual(consult.count("copilot-sol-consult/v2"), 1)
        self.assertEqual(review.count("copilot-sol-final-review/v2"), 1)
        for marker in ("一次评审给全", "能力边界", "零工具", "逐字"):
            self.assertIn(marker, review)
        self.assertIn("falsifier", consult)
        self.assertLess(len(PR.CONSULT_INSTRUCTIONS), 2600)
        self.assertLess(len(PR.REVIEW_INSTRUCTIONS), 3000)

    def test_duplicate_goal_anchor_is_not_repeated_when_feedback_has_it(self):
        anchor = "原始目标：C1-C12 全满足；授权边界：不得提交/推送"
        feedback = ("## 上一轮判断（它是判断，不是新证据）\n\n"
                    "### 上一轮原始目标/背景锚点\n\n" + anchor)
        prompt = PR.build_prompt(
            "材料", mode="CONSULT", question="下一步？", feedback=feedback,
            goal_context=anchor, goal_context_source="inherited_from_prior")
        self.assertEqual(prompt.count(anchor), 1)
        self.assertIn("不重复展开", prompt)
        self.assertIn("父记录声明的目标/约束锚点", prompt)

    def test_feedback_block_is_compact_and_prioritizes_unresolved_fields(self):
        block = SC.feedback_block({"request_key": "rk", "reply_sha256": "rs"},
                                  "反馈")
        self.assertLess(len(block), 2200)
        for marker in ("决策增量", "ADOPTED 不等于已解决", "证据适用性",
                       "目标连续性", "路线连续性", "无效路线识别",
                       "证据与分工", "用户介入门槛"):
            self.assertIn(marker, block)
        prior = {
            "request_key": "rk", "reply_sha256": "rs",
            "assessment": "结论",
            "recommendation": "推荐",
            "next_actions": ["调查[1/P0]｜缺日志｜拿日志｜决定返工｜有日志"],
            "evidence_gaps": ["缺口-必须优先"],
            "user_decision": ["授权-必须优先"],
            "challenges": ["已证伪假设-必须优先"],
            "root_cause": "根" * 900,
            "solution": ["方" * 900],
        }
        excerpt, stats = SC.prior_excerpt(prior)
        text = "\n".join(excerpt)
        self.assertEqual(stats["fields_included"][:3],
                         ["assessment", "recommendation", "evidence_gaps"])
        self.assertLess(text.index("缺口-必须优先"), text.index("根" * 100))
        self.assertLess(text.index("授权-必须优先"), text.index("根" * 100))
        self.assertLess(text.index("已证伪假设-必须优先"), text.index("方" * 100))

    def test_budget_boundary_keeps_unresolved_fields_before_long_sections(self):
        prior = {
            "request_key": "rk", "reply_sha256": "rs",
            "goal_context": "原始目标-预算边界" + "目" * 1000,
            "goal_increment": "授权约束-预算边界" + "约" * 1000,
            "assessment": "结论" + "评" * 1000,
            "recommendation": "推荐" + "荐" * 1000,
            "evidence_gaps": ["缺口-预算边界"],
            "user_decision": ["授权-预算边界"],
            "challenges": ["证伪-预算边界"],
            "next_actions": ["普通建议" + "动" * 300] * 4,
            "root_cause": "根" * 900,
            "solution": ["方" * 900 for _ in range(8)],
            "risks": ["险" * 900 for _ in range(4)],
            "discoveries": ["发现" * 300],
        }
        excerpt, stats = SC.prior_excerpt(prior)
        text = "\n".join(excerpt)
        for marker in ("原始目标-预算边界", "授权约束-预算边界",
                       "缺口-预算边界", "授权-预算边界", "证伪-预算边界"):
            self.assertIn(marker, text)
        for field in ("evidence_gaps", "user_decision", "challenges"):
            self.assertIn(field, stats["fields_included"])
        if "普通建议" in text:
            self.assertLess(
                max(text.index("缺口-预算边界"), text.index("授权-预算边界"),
                    text.index("证伪-预算边界")),
                text.index("普通建议"))
        self.assertIn("next_actions", stats["fields_skipped"])
        self.assertGreater(stats["chars"], 0)
        self.assertLessEqual(stats["chars"], stats["limit"])


class PreflightGuidanceTests(unittest.TestCase):
    def test_guidance_is_advisory_and_does_not_add_blocking_problems(self):
        materials = ("## 1. 评审范围\n候选工作区。\n"
                     "## 评审问题\n本轮是否满足条件并应给出什么结论？\n"
                     "## 2. 关键证据\n测试通过；Ran 1 test OK。\n"
                     "## 3. 未验证事项\n无\n"
                     "## 4. 剩余风险\n无\n")
        args = dict(
            materials=materials, candidate=None, candidate_sha="",
            prior_review_path="", disposition_path="",
            force=False, reason="")
        problems_without, facts_without = PF._preflight_self_sufficiency(**args)
        problems_with, facts_with = PF._preflight_self_sufficiency(
            **args, criteria=[{"id": "C1", "text": "条件一"}])
        self.assertEqual(problems_without, [])
        self.assertEqual(problems_with, [])
        guidance = facts_with["sufficiency_guidance"]
        self.assertTrue(guidance["advisory_only"])
        self.assertEqual(guidance["criteria_mapping"][0]["id"], "C1")
        self.assertFalse(guidance["criteria_mapping"][0]["mentioned"])
        self.assertTrue(any("C1" in item for item in guidance["warnings"]))
        self.assertFalse(
            facts_without["sufficiency_guidance"]["criteria_mapping"])

    def test_duplicate_long_lines_produce_guidance_warning(self):
        long_line = "重复的长行证据内容用于检查材料压缩提示" * 2
        materials = ("## 评审问题\n是否满足结论？\n"
                     "候选改动与授权范围已列出。\n"
                     "未验证事项已列出。\n"
                     "Ran 1 test OK。\n"
                     + "\n".join([long_line] * 20) + "\n")
        guidance = PF._preflight_sufficiency_guidance(
            materials, criteria=[], evidence_rows=[], raw_tests=True,
            prior_review_path="")
        self.assertTrue(any("重复率" in item for item in guidance["warnings"]))


if __name__ == "__main__":
    unittest.main()

class TargetedReviewContextTests(unittest.TestCase):
    def test_resolved_finding_details_are_compacted_on_render(self):
        prior = {
            "request_key": "rk", "reply_sha256": "rs",
            "candidate_sha256": "a" * 64,
            "materials_sha256": "m" * 64,
            "verdict": "partial", "summary": "上轮摘要",
            "findings": [
                {"id": "F1", "kind": "defect", "severity": "major",
                 "summary": "已修复问题", "evidence": "旧证据-已解决",
                 "impact": "旧影响", "suggestion": "旧建议"},
                {"id": "F2", "kind": "defect", "severity": "major",
                 "summary": "仍开放问题", "evidence": "仍开放依据",
                 "impact": "开放影响", "suggestion": "开放建议"},
            ],
            "history": [], "must_fix": ["F1", "F2"],
            "root_cause_analysis": [], "next_step": {},
            "residual_risks": [], "not_verified": [], "scope": [],
        }
        context = {
            "schema": "copilot-review-context/v1",
            "round": 2,
            "prior": prior,
            "current_candidate_sha256": "b" * 64,
            "candidate_relation": "new_candidate",
            "dispositions": [
                {"id": "F1", "status": "resolved", "evidence": "修复 diff",
                 "verification_status": "passed",
                 "verification_evidence": "20 tests OK"},
                {"id": "F2", "status": "open", "evidence": "仍未修复",
                 "new_evidence": "新日志"},
            ],
            "unresolved_prior_findings": ["F2"],
            "missing_dispositions": [],
            "history_chain": [],
            "sha256": "x",
        }
        rendered = SC.render_review_context(context)
        self.assertIn("已修复问题", rendered)
        self.assertNotIn("旧证据-已解决", rendered)
        self.assertNotIn("旧影响", rendered)
        self.assertNotIn("旧建议", rendered)
        self.assertIn("修复 diff", rendered)
        self.assertIn("仍开放依据", rendered)
        self.assertIn("开放建议", rendered)
        self.assertIn("无本轮新证据不得重开", rendered)
        # 未提供实际验证通过的 resolved 不压缩细节，避免只凭调用方口头声明丢依据。
        context["dispositions"][0]["verification_status"] = ""
        context["dispositions"][0]["verification_evidence"] = ""
        rendered_unverified = SC.render_review_context(context)
        self.assertIn("旧证据-已解决", rendered_unverified)
        self.assertIn("旧建议", rendered_unverified)
