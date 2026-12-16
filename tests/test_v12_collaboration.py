"""V12.0.0：持续问题解决、目标连续性、REVIEW→CONSULT 复用与结果消费。"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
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
sys.path.insert(0, SCRIPTS)
import copilot_sol as CS  # noqa: E402
import sol_call as SC  # noqa: E402

CAND = "a" * 64


def _transport(text: str, seen: list | None = None,
               model: str | None = None):
    def transport(url, key, body, timeout):
        if seen is not None:
            seen.append(body)
        return {
            "id": "resp_test", "model": model or body.get("model"),
            "reasoning": {
                "effort": (body.get("reasoning") or {}).get("effort", "medium"),
                "mode": "standard"},
            "status": "completed",
            "output": [{"type": "message", "status": "completed",
                        "content": [{"type": "output_text", "text": text}]}],
            "usage": {"input_tokens": 1, "output_tokens": 1,
                      "total_tokens": 2},
            "_http_status": 200,
        }
    return transport


def review_json(*, verdict: str = "partial", finding_id: str = "F1") -> str:
    data = {
        "schema": SC.REVIEW_SCHEMA,
        "status": verdict,
        "summary": "还有一个共同根因未解决",
        "candidate_sha256": CAND,
        "review_scope": ["scripts", "SKILL.md"],
        "history": [],
        "criteria": [{"id": "C1", "status": "met", "evidence": "测试通过"}],
        "findings": [{
            "id": finding_id, "kind": "defect", "severity": "major",
            "scope": "in_scope", "summary": "重复局部补丁",
            "evidence": "两轮相同根因", "impact": "目标未达",
            "suggestion": "改设计", "release_conditions": ["共同根因修复"]}],
        "must_fix": ["修复共同根因"],
        "recommendations": ["补一个回归样例"],
        "not_verified": ["真实长会话效果"],
        "residual_risks": ["未同步运行时"],
        "materials_reviewed": ["材料"],
        "root_cause_analysis": [{
            "cause": "共享状态没有单一来源",
            "related_findings": [finding_id],
            "evidence": "F1 与历史 F0 同机制",
            "applicability_limits": "仅当前架构",
            "local_fix_tradeoff": "局部修复成本低但会复发",
            "recommended_action": "change_design",
            "rationale": "先修共享根因",
            "verification": "三轮回放与定向测试"}],
        "next_step": {
            "action": "rethink_approach",
            "reason": "局部补丁已连续两轮复发",
        },
    }
    if verdict == "pass":
        data["findings"] = []
        data["must_fix"] = []
        data.pop("root_cause_analysis", None)
    return json.dumps(data, ensure_ascii=False)


def consult_json(**extra) -> str:
    data = {
        "schema": "copilot-sol-consult/v2",
        "assessment": "维持原目标并调整路线",
        "root_cause": "共享状态缺失，高置信度",
        "challenges": ["不要继续局部补丁"],
        "options": ["改设计", "收窄边界"],
        "recommendation": "先修共享状态来源",
        "solution": ["P0｜统一投影｜机制与目标｜不扩范围｜验收信号｜失败回退"],
        "discoveries": ["旧记录缺少可追溯来源"],
        "risks": ["同步降级"],
        "evidence_gaps": ["未跑全量回归"],
        "next_actions": ["调查[P0]｜验证注入内容｜实际提示词｜决定是否修改｜完成信号"],
        "user_decision": [],
    }
    data.update(extra)
    return json.dumps(data, ensure_ascii=False)


def make_review(*, verdict: str = "partial") -> dict:
    criteria = [{"id": "C1", "text": "条件一"}]
    materials = (
        "## 1. 评审范围\n候选。\n"
        "## 评审问题\n本轮是否满足条件？\n"
        "## 2. 关键证据\n测试通过；Ran 1 test OK。\n"
        "## 3. 未验证事项\n无\n"
        "## 4. 剩余风险\n无\n")
    return SC.run_review(
        materials,
        candidate={"candidate_sha256": CAND}, criteria=criteria,
        api_key="test",
        transport=_transport(review_json(verdict=verdict)))


class OutputConsumptionTests(unittest.TestCase):
    """P0-7/C8：关键认知结果在终端、Markdown 与有效性判定中不丢失。"""

    def test_review_terminal_and_markdown_include_action_semantics(self):
        record = make_review()
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            CS.print_summary(record, ("/tmp/r.json", "/tmp/r.md"))
        text = stdout.getvalue()
        self.assertIn("next_step:", text)
        self.assertIn("rethink_approach", text)
        self.assertIn("root_cause_analysis:", text)
        self.assertIn("共享状态没有单一来源", text)
        self.assertIn("must_fix:", text)
        self.assertIn("in_scope", text)
        md = CS.render_markdown(record)
        self.assertIn("## 退出建议（next_step）", md)
        self.assertIn("## 根因分析（root_cause_analysis）", md)
        self.assertIn("rethink_approach", md)
        self.assertIn("共享状态没有单一来源", md)

    def test_consult_terminal_and_markdown_include_all_guidance(self):
        record = SC.run_consult(
            "## 本次问题\n下一步怎么走？\n",
            context="原始目标：不降低验收条件",
            api_key="test",
            transport=_transport(consult_json(
                user_decision=["需要用户批准的范围调整"])))
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            CS.print_summary(record, ("/tmp/c.json", "/tmp/c.md"))
        text = stdout.getvalue()
        for marker in ("solution:", "next_actions:", "evidence_gaps:",
                       "user_decision:", "discoveries:", "challenges:",
                       "risks:", "options:"):
            self.assertIn(marker, text)
        md = CS.render_markdown(record)
        for marker in ("## 可执行方案", "## 证据缺口", "## 需要用户决定的事项",
                       "## 主动发现", "## 对现有假设与方案的挑战"):
            self.assertIn(marker, md)
        # v2 next_actions 不在后面重复打印。
        self.assertEqual(text.count("next_actions:"), 1)

    def test_invalid_consult_not_rendered_as_valid_advice(self):
        record = SC.run_consult(
            "## 本次问题\n下一步怎么走？\n",
            api_key="test", transport=_transport(consult_json()))
        record["response_valid"] = False
        record["identity_valid"] = False
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            CS.print_summary(record, ("/tmp/c.json", "/tmp/c.md"))
        text = stdout.getvalue()
        self.assertIn("result_valid=False", text)
        self.assertIn("assessment（无效，不作为建议）", text)
        md = CS.render_markdown(record)
        self.assertIn("无效结果，不作为建议", md)
        self.assertIn("**独立判断**（无效记录原始内容，不作为建议）", md)


class PriorReviewReuseTests(unittest.TestCase):
    """P0-6/C7：有效 REVIEW → CONSULT 的最小、可核验、有类型边界的复用。"""

    def test_build_projection_keeps_scope_root_cause_next_step_and_dispositions(self):
        prior = make_review()
        context = SC.build_consult_prior_review(
            prior, current_candidate_sha="b" * 64)
        self.assertEqual(context["schema"], SC.CONSULT_PRIOR_REVIEW_SCHEMA)
        self.assertEqual(context["candidate_relation"], "new_candidate")
        self.assertEqual(context["source"]["verdict"], "partial")
        self.assertEqual(context["findings"][0]["scope"], "in_scope")
        self.assertEqual(context["root_cause_analysis"][0]["cause"],
                         "共享状态没有单一来源")
        self.assertEqual(context["next_step"]["action"], "rethink_approach")
        self.assertEqual(context["sha256"],
                         SC.consult_prior_review_digest(context))
        rendered = SC.render_consult_prior_review(context)
        for marker in ("不是父 CONSULT", "不是本轮新证据",
                       "首次真实工程 PARTIAL", "F1", "共享状态没有单一来源",
                       "rethink_approach", "partial"):
            self.assertIn(marker, rendered)

    def test_invalid_non_review_and_tampered_prior_rejected(self):
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.build_consult_prior_review({"mode": "CONSULT"})
        self.assertEqual(ctx.exception.code, "cognition_prior_review_invalid")
        tampered = make_review()
        tampered["summary"] = "篡改过的摘要"
        with self.assertRaises(SC.CognitionUsageError):
            SC.build_consult_prior_review(tampered)

    def test_consult_uses_prior_review_and_verify_binds_it(self):
        prior = make_review()
        context = SC.build_consult_prior_review(
            prior, current_candidate_sha=CAND)
        seen: list = []
        record = SC.run_consult(
            "## 本次问题\nREVIEW 已指出共同根因，CONSULT 应如何调整路线？\n",
            context="原始目标：完成 V12 重构并保留兼容性",
            candidate={"candidate_sha256": CAND},
            api_key="test", transport=_transport(consult_json(), seen),
            consult_prior_review=context)
        prompt = seen[0]["input"]
        prompt_text = json.dumps(prompt, ensure_ascii=False) \
            if not isinstance(prompt, str) else prompt
        for marker in ("关联的上一轮 REVIEW 判断", "共享状态没有单一来源",
                       "rethink_approach", "不是父 CONSULT"):
            self.assertIn(marker, prompt_text)
        self.assertEqual(record["consult_prior_review"], context)
        self.assertTrue(record["feedback"]["has_prior_review"])
        self.assertEqual(record["feedback"]["prior_review_sha256"],
                         context["sha256"])
        self.assertEqual(record["request_inputs"]["feedback_sha256"],
                         record["feedback"]["sha256"])
        self.assertEqual(SC.record_problem(record), [])
        # 请求身份绑定关联 REVIEW：去掉后指纹不同。
        plain = SC.run_consult(
            "## 本次问题\nREVIEW 已指出共同根因，CONSULT 应如何调整路线？\n",
            context="原始目标：完成 V12 重构并保留兼容性",
            candidate={"candidate_sha256": CAND},
            api_key="test", transport=_transport(consult_json()))
        self.assertNotEqual(record["request_key"], plain["request_key"])
        # 篡改保存的投影必须被 verify 发现。
        broken = json.loads(json.dumps(record, ensure_ascii=False))
        broken["consult_prior_review"]["summary"] = "被改写"
        problems = SC.record_problem(broken)
        self.assertIn("consult-prior-review-digest-mismatch", problems)
        # 去掉指纹同样被发现。
        broken2 = json.loads(json.dumps(record, ensure_ascii=False))
        broken2["request_inputs"].pop("feedback_sha256", None)
        broken2["request_key"] = SC.request_key_from_inputs(
            broken2["request_inputs"])
        self.assertIn("consult-prior-review-not-fingerprinted",
                      SC.record_problem(broken2))

    def test_prior_consult_still_rejects_review_and_review_rejects_prior_projection(self):
        review = make_review()
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.extract_prior_consult(review)
        self.assertEqual(ctx.exception.code, "cognition_prior_consult_invalid")
        context = SC.build_consult_prior_review(review)
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.run_review(
                "## 1. 评审范围\n候选。\n## 评审问题\n是否满足？\n"
                "## 2. 关键证据\n测试通过。\n## 3. 未验证事项\n无\n"
                "## 4. 剩余风险\n无\n",
                candidate={"candidate_sha256": CAND},
                criteria=[{"id": "C1", "text": "x"}], api_key="test",
                transport=_transport(review_json()),
                consult_prior_review=context)
        self.assertEqual(ctx.exception.code, "cognition_feedback_not_consult")

    def test_cli_consult_prior_review_records_projection(self):
        real = SC.run_consult

        def fake(*args, **kwargs):
            kwargs["api_key"] = "test"
            kwargs["transport"] = _transport(consult_json())
            return real(*args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            materials = os.path.join(tmp, "m.md")
            with open(materials, "w", encoding="utf-8") as fh:
                fh.write("## 本次问题\n如何从 REVIEW 继续？\n")
            prior_path = os.path.join(tmp, "prior-review.json")
            with open(prior_path, "w", encoding="utf-8") as fh:
                json.dump(make_review(), fh, ensure_ascii=False)
            out = os.path.join(tmp, "out")
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.object(CS.SC, "run_consult", fake):
                with contextlib.redirect_stdout(stdout), \
                        contextlib.redirect_stderr(stderr):
                    code = CS.main([
                        "consult", "--materials", materials,
                        "--prior-review", prior_path, "--out", out])
            self.assertEqual(code, 0, stderr.getvalue())
            records = []
            for name in sorted(os.listdir(out)):
                if name.endswith(".json"):
                    with open(os.path.join(out, name),
                              encoding="utf-8") as fh:
                        records.append(json.load(fh))
            self.assertEqual(len(records), 1)
            record = records[0]
            self.assertTrue(record["feedback"]["has_prior_review"])
            self.assertEqual(record["consult_prior_review"]["schema"],
                             SC.CONSULT_PRIOR_REVIEW_SCHEMA)
            self.assertEqual(record["feedback"]["prior_review_record"],
                             prior_path)
            self.assertEqual(SC.record_problem(record), [])


class GoalContinuityAndFeedbackTests(unittest.TestCase):
    """P0-2/P0-3/P0-1/P0-4/P0-5：目标锚点、反馈闭环与路线重判提示。"""

    def test_prior_consult_extracts_goal_anchor_and_keeps_it_first(self):
        record = SC.run_consult(
            "## 本次问题\n第一轮如何改？\n", context="原始目标：C1-C12 全满足；"
            "授权边界：不得提交/推送；最新决定：先修输出消费",
            api_key="test", transport=_transport(consult_json()))
        prior = SC.extract_prior_consult(record)
        self.assertIn("原始目标：C1-C12 全满足", prior["goal_context"])
        self.assertIn("第一轮如何改", prior["question_excerpt"])
        excerpt, stats = SC.prior_excerpt(prior)
        joined = "\n".join(excerpt)
        self.assertIn("上一轮原始目标/背景锚点", joined)
        self.assertEqual(stats["fields_included"][0], "goal_context")
        block = SC.feedback_block(
            prior, "EXECUTED: 已完成输出修复；REPORTED: 未完成全局规范")
        self.assertLess(block.index("执行反馈"), block.index("上一轮判断"))
        self.assertIn("原始目标：C1-C12 全满足", block)
        for marker in ("ADOPTED 不等于已解决", "目标连续性",
                       "路线连续性", "无效路线识别", "证据与分工",
                       "用户介入门槛"):
            self.assertIn(marker, block)

    def test_goal_context_survives_when_other_parent_fields_are_huge(self):
        prior = {
            "request_key": "rk", "reply_sha256": "rs",
            "goal_context": "原始目标：不能降低验收条件",
            "assessment": "长判断" * 800,
            "recommendation": "长建议" * 800,
        }
        excerpt, stats = SC.prior_excerpt(prior)
        self.assertIn("goal_context", stats["fields_included"])
        self.assertIn("原始目标：不能降低验收条件", "\n".join(excerpt))

    def test_feedback_stats_and_digest_include_prior_review(self):
        review = make_review()
        context = SC.build_consult_prior_review(review)
        self.assertNotEqual(SC.feedback_digest(None, "", context),
                            SC.feedback_digest(None, ""))
        stats = SC.feedback_stats(None, "", context)
        self.assertGreater(stats["prior_review_chars"], 0)
        self.assertGreater(stats["chars"], stats["prior_review_chars"])

    def test_three_turn_feedback_keeps_goal_constraints_and_open_gaps(self):
        """隔离三轮真实经过构造/解析/记录/反馈：目标不漂移、旧判断非证据、局部解决回原目标。"""
        goal_context = (
            "原始目标：C1-C12 全部验收；授权边界：不得 COMMIT/PUSH；"
            "最新决定：不降低验收标准，先修共享根因")
        replies = [
            consult_json(
                assessment="第一轮：先尝试路线 A 修局部输出",
                root_cause="路线 A 假设缺输出投影",
                recommendation="采用路线 A",
                solution=["P0｜路线 A｜局部输出补齐｜不改架构｜输出可见｜失败则反馈"],
                next_actions=["调查[P0]｜运行输出回放｜真实记录｜决定是否改路线｜回放结果"]),
            consult_json(
                assessment="第二轮：路线 A 失败，改为路线 B",
                root_cause="EXECUTED 路线 A 回放仍丢字段（依据 X）；共享读取路径缺失",
                recommendation="改用路线 B 统一读取与投影",
                challenges=["路线 A 已失败且无新依据不得重复推荐"],
                solution=["P0｜路线 B｜统一读取与投影｜不改模型路由｜字段齐全｜失败回退"],
                next_actions=["验证[P0]｜完成共享投影｜真实回放与回归｜不重复已完成的局部输出修复"]),
            consult_json(
                assessment="第三轮：路线 B 局部问题已解决，回到原始目标仍缺 C12 证据",
                recommendation="继续补真实独立 REVIEW 与全局规范加载核验，不重做已完成项",
                next_actions=["完成 C12 安装核验与真实 REVIEW；不重复路线 A"],
                evidence_gaps=["C12 真实加载证据尚未取得"]),
        ]
        seen: list = []

        def make_transport(index):
            return _transport(replies[index], seen)

        # Turn 1
        turn1 = SC.run_consult(
            "## 本次问题\n第一轮走哪条路线？\n", context=goal_context,
            api_key="test", transport=make_transport(0))
        # Turn 2: real execution feedback; completed local item + failed route + new evidence
        feedback2 = (
            "EXECUTED：路线 A 输出回放丢失 next_step（证据 X）；"
            "REPORTED：已补局部输出格式；"
            "原预期是否成立：否；原问题未解决；剩余验收缺口：C1-C12 全部未验")
        prior1 = SC.extract_prior_consult(turn1)
        turn2 = SC.run_consult(
            "## 本次问题\n路线 A 失败后是否改路线？\n", context=goal_context,
            prior_consult=prior1, feedback=feedback2,
            api_key="test", transport=make_transport(1))
        # Turn 3: local route B issue fixed + tests pass, but overall goal C12 still open
        feedback3 = (
            "EXECUTED：路线 B 共享投影测试通过；已完成的局部输出修复不再重做；"
            "REPORTED：C12 全局规范真实加载尚未取得证据；"
            "原问题：局部缺陷已解决，但原始目标未达成；剩余验收缺口：C12")
        prior2 = SC.extract_prior_consult(turn2)
        turn3 = SC.run_consult(
            "## 本次问题\n局部已解决，下一步如何回到原目标？\n",
            context=goal_context, prior_consult=prior2, feedback=feedback3,
            api_key="test", transport=make_transport(2))
        prompts = [json.dumps(body, ensure_ascii=False) for body in seen]
        self.assertEqual(len(prompts), 3)
        third = prompts[2]
        # 目标、授权约束与最新决定保留（第三轮仍可见）
        for marker in ("原始目标：C1-C12 全部验收", "不得 COMMIT/PUSH",
                       "不降低验收标准", "EXECUTED：路线 B 共享投影测试通过",
                       "剩余验收缺口：C12", "它是判断，不是新证据",
                       "关联的父记录"):
            self.assertIn(marker, third)
        # 反馈位于旧判断之前；新证据可推翻旧判断；上一轮保留失败路线 A 的非复现依据
        self.assertLess(third.index("EXECUTED：路线 B"), third.index("上一轮判断"))
        self.assertIn("路线 A 已失败且无新依据不得重复推荐", third)
        self.assertIn("C12 全局规范真实加载尚未取得证据", third)
        # 记录与核验保持：目标锚点显式保存、旧反馈摘要进入指纹
        self.assertEqual(turn1["goal_context"], goal_context)
        self.assertEqual(turn2["goal_context"], goal_context)
        self.assertEqual(turn3["goal_context"], goal_context)
        self.assertEqual(SC.record_problem(turn3), [])

    def test_consult_prompt_contains_route_and_division_guidance(self):
        prompt = SC.CONSULT_INSTRUCTIONS
        for marker in ("继续 / 调整 / 更换 / 停止", "无效路线识别",
                       "职责边界", "目标、边界、预期结果", "工程结果与产品目标",
                       "简单咨询保持简洁"):
            self.assertIn(marker, prompt)
        self.assertIn("普通工程失败/缺陷/可由 ZCode 自主决定", prompt)
        self.assertIn("调查[P0|P1|P2]", prompt)

    def test_only_first_turn_full_goal_revocation_and_explicit_replace(self):
        """F2：首轮完整目标、后续只给增量/反馈；撤销/限制保留到下一轮。"""
        full_goal = (
            "原始目标：C1-C12 全部验收；授权边界：仅本仓库修改，不得 COMMIT/PUSH；"
            "最新决定：先修共享根因，保留失败路线记录")
        small_reply = consult_json()
        seen: list = []

        turn1 = SC.run_consult(
            "## 本次问题\n第一轮如何做？\n", context=full_goal,
            api_key="test", transport=_transport(small_reply, seen))
        # 第二轮不再重复完整目标，只给普通增量与真实执行反馈。
        incremental = (
            "最新决定：撤销对无关项目修改的授权；仅允许本仓库修改；范围保持不变")
        turn2 = SC.run_consult(
            "## 本次问题\n撤销后下一步如何走？\n", context=incremental,
            prior_consult=SC.extract_prior_consult(turn1),
            feedback="EXECUTED：完成路由整理；REPORTED：C1 证据尚未补齐",
            api_key="test", transport=_transport(small_reply, seen))
        prompt2 = json.dumps(seen[1], ensure_ascii=False)
        self.assertIn(full_goal, prompt2)
        self.assertIn(incremental, prompt2)
        self.assertIn("不是自动有效的当前授权", prompt2)
        self.assertIn("以最新明确决定为准", prompt2)
        self.assertNotIn("以上锚点保持有效", prompt2)
        self.assertEqual(turn2["goal_context"], full_goal)
        self.assertEqual(turn2["goal_context_source"], "inherited_from_prior")
        self.assertEqual(turn2["goal_increment"], incremental)
        self.assertTrue(turn2["goal_increment_pending"])
        self.assertEqual(SC.record_problem(turn2), [])
        # 第三轮只引用第二轮并提供新反馈：第二轮撤销/限制仍有来源地保留。
        turn3 = SC.run_consult(
            "## 本次问题\n局部已通过，如何回到整体目标？\n",
            context="本轮只补回归测试，不改变其他约束",
            prior_consult=SC.extract_prior_consult(turn2),
            feedback="EXECUTED：回归通过；剩余验收缺口：C12 尚未真实加载",
            api_key="test", transport=_transport(small_reply, seen))
        prompt3 = json.dumps(seen[2], ensure_ascii=False)
        self.assertIn(full_goal, prompt3)
        self.assertIn(incremental, prompt3)
        self.assertIn("不是自动有效的当前授权", prompt3)
        self.assertIn("以最新明确决定为准", prompt3)
        self.assertIn("更早未显式替代的待核实增量", prompt3)
        self.assertIn(str(turn2["request_key"]), prompt3)
        self.assertIn("本轮只补回归测试，不改变其他约束", prompt3)
        self.assertEqual(turn3["goal_context"], full_goal)
        self.assertTrue(turn3["goal_increment_pending"])
        history = turn3.get("goal_increment_history") or []
        self.assertTrue(any(incremental in row.get("text", "")
                            for row in history), history)
        self.assertTrue(any(row.get("source_request_key") == turn2["request_key"]
                            for row in history))
        self.assertEqual(SC.record_problem(turn3), [])
        # 显式替代：旧锚点进入有来源历史，旧待核实增量不再作为当前增量历史。
        replacement = "新目标：仅做隔离验证；不得 PUSH；动作 A 已撤销"
        turn4 = SC.run_consult(
            "## 本次问题\n显式替代后做什么？\n",
            context="本轮新增：只做隔离验证，不扩大范围",
            goal_replace=replacement,
            prior_consult=SC.extract_prior_consult(turn3),
            feedback="EXECUTED：已完成旧路线收尾",
            api_key="test", transport=_transport(small_reply, seen))
        prompt4 = json.dumps(seen[3], ensure_ascii=False)
        self.assertIn("本轮显式替代后的目标/约束锚点", prompt4)
        self.assertIn(replacement, prompt4)
        self.assertIn("已被替代的旧锚点（来源历史，不再生效）", prompt4)
        self.assertIn(full_goal, prompt4)
        self.assertEqual(turn4["goal_context"], replacement)
        self.assertEqual(turn4["goal_context_source"], "explicit_replace")
        self.assertEqual(turn4.get("goal_increment_history") or [], [])
        self.assertTrue(turn4["goal_context_history"])
        self.assertTrue(any(full_goal in row.get("text", "")
                            for row in turn4["goal_context_history"]))
        self.assertEqual(SC.record_problem(turn4), [])



class ValidityRegressionTests(unittest.TestCase):
    """F1：无效/未授权结果不得显示或复用为有效建议。"""

    @staticmethod
    def _outputs(record: dict) -> tuple[str, str]:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            CS.print_summary(record, ("/tmp/c.json", "/tmp/c.md"))
        return stdout.getvalue(), CS.render_markdown(record)

    def test_missing_identity_response_and_unauthorized_fallback_invalid(self):
        import copy
        record = SC.run_consult(
            "## 本次问题\n下一步怎么走？\n", context="原始目标：不降低验收",
            api_key="test", transport=_transport(consult_json()))
        self.assertTrue(SC.consult_result_validity(record)["valid"])
        self.assertEqual(SC.record_problem(record), [])
        for name, mutate in (
            ("identity_missing", lambda r: r.pop("identity_valid")),
            ("response_missing", lambda r: r.pop("response_valid")),
            ("identity_none", lambda r: r.__setitem__("identity_valid", None)),
            ("response_none", lambda r: r.__setitem__("response_valid", None)),
        ):
            broken = copy.deepcopy(record)
            mutate(broken)
            status = SC.consult_result_validity(broken)
            self.assertFalse(status["valid"], name)
            self.assertFalse(status["authorized_fallback_success"], name)
            terminal, markdown = self._outputs(broken)
            self.assertIn("result_valid=False", terminal, name)
            self.assertIn("无效记录原始内容，不作为建议", markdown, name)
        # 未授权模型/非授权备用记录：不得宣称“授权备用成功接管”。
        bad = copy.deepcopy(record)
        bad["actual_model"] = "gpt-unauthorized"
        bad["fallback_used"] = True
        bad["identity_valid"] = True
        status = SC.consult_result_validity(bad)
        self.assertFalse(status["valid"])
        self.assertFalse(status["authorized_fallback_success"])
        terminal, markdown = self._outputs(bad)
        self.assertIn("不得视为授权备用成功接管", terminal)
        self.assertNotIn("由授权备用模型成功接管", terminal)
        self.assertIn("未通过授权备用/有效性核验", markdown)
        self.assertNotIn("授权备用模型（fallback）成功接管", markdown)
        # F1：缺少请求身份、回复原文或摘要的“最小测试记录”不再享有宽松豁免。
        for name, field in (("request_key", "request_key"),
                            ("reply_sha256", "reply_sha256"),
                            ("reply_text", "reply_text")):
            broken = copy.deepcopy(record)
            if field == "reply_text":
                broken[field] = ""
            else:
                broken.pop(field, None)
            status = SC.consult_result_validity(broken)
            self.assertFalse(status["valid"], name)
            self.assertTrue(any("missing" in item or "核验" in item
                                for item in status["problems"]), name)
            terminal, markdown = self._outputs(broken)
            self.assertIn("result_valid=False", terminal, name)
            self.assertIn("无效记录原始内容，不作为建议", markdown, name)
        # 改写派生结果但保留原文/请求身份：必须由重放拒绝。
        tampered = copy.deepcopy(record)
        tampered["assessment"] = "被篡改的建议"
        self.assertFalse(SC.consult_result_validity(tampered)["valid"])
        self.assertIn("consult-not-derived-from-reply",
                      SC.consult_result_validity(tampered)["problems"])
        # 完整链路生成的授权备用成功接管仍是有效结果，并明确标注来源。
        def fallback_transport(url, key, body, timeout):
            model = ("gpt-other" if body.get("model") == SC.DEFAULT_MODEL
                     else SC.FALLBACK_MODELS[0])
            return _transport(consult_json(),
                              model=model)(url, key, body, timeout)
        fallback = SC.run_consult(
            "## 本次问题\n下一步怎么走？\n",
            api_key="test", transport=fallback_transport)
        self.assertEqual(fallback["requested_model"], SC.DEFAULT_MODEL)
        self.assertEqual(fallback["actual_model"], SC.FALLBACK_MODELS[0])
        self.assertTrue(fallback["fallback_used"])
        self.assertEqual(SC.record_problem(fallback), [])
        status = SC.consult_result_validity(fallback)
        self.assertTrue(status["valid"], status)
        self.assertTrue(status["authorized_fallback_success"])
        terminal, markdown = self._outputs(fallback)
        self.assertIn("由授权备用模型成功接管", terminal)
        self.assertIn("授权备用模型（fallback）成功接管", markdown)
        # 完整的历史（<11.14）无 response_valid 主模型记录保持兼容有效。
        legacy = copy.deepcopy(record)
        legacy["copilot_version"] = "11.13.0"
        legacy["requested_model"] = SC.ASTRA_MODEL
        legacy["actual_model"] = SC.ASTRA_MODEL
        for item in legacy.get("attempts") or []:
            if isinstance(item, dict):
                item["model"] = SC.ASTRA_MODEL
                item["model_resolved"] = SC.ASTRA_MODEL
        legacy["reasoning_effort"] = "high"
        legacy.pop("response_valid", None)
        legacy.pop("reasoning_evidence", None)
        legacy.pop("model_identity", None)
        legacy["reasoning_resolved"] = {"effort": "high", "mode": "standard"}
        inputs = dict(legacy["request_inputs"])
        inputs["model"] = SC.ASTRA_MODEL
        inputs.pop("reasoning_effort", None)
        legacy["request_inputs"] = inputs
        legacy["request_key"] = SC.request_key_from_inputs(inputs)
        self.assertEqual(SC.record_problem(legacy), [])
        self.assertTrue(SC.consult_result_validity(legacy)["valid"])


class ProjectionIntegrityRegressionTests(unittest.TestCase):
    """F3/F4/F5：投影/绑定可核验、字段不得静默丢失、截断必须披露。"""

    @staticmethod
    def _review_data(**overrides) -> dict:
        data = {
            "schema": SC.REVIEW_SCHEMA,
            "status": "partial",
            "summary": "仍有未决缺陷",
            "candidate_sha256": CAND,
            "review_scope": ["scripts", "SKILL.md"],
            "history": [],
            "criteria": [{"id": "C1", "status": "met", "evidence": "测试通过"}],
            "findings": [{
                "id": "F1", "kind": "defect", "severity": "major",
                "scope": "in_scope", "summary": "缺陷",
                "evidence": "证据", "impact": "阻断",
                "suggestion": "修复", "release_conditions": ["修复"]}],
            "must_fix": ["修复缺陷"],
            "recommendations": ["补回归"],
            "not_verified": ["真实长会话"],
            "residual_risks": ["残余"],
            "materials_reviewed": ["材料"],
            "root_cause_analysis": [{
                "cause": "共享根因", "related_findings": ["F1"],
                "evidence": "同机制", "recommended_action": "local_fix",
                "rationale": "先修根因", "verification": "回归"}],
            "next_step": {"action": "self_verify", "reason": "先自验修复"},
        }
        data.update(overrides)
        return data

    def _run_review(self, data: dict, *, criteria: list[dict] | None = None,
                    review_context: dict | None = None) -> dict:
        criteria = criteria or [{"id": "C1", "text": "条件一"}]
        materials = (
            "## 1. 评审范围\n候选。\n"
            "## 评审问题\n本轮是否满足条件？\n"
            "## 2. 关键证据\n测试通过；Ran 1 test OK。\n"
            "## 3. 未验证事项\n无\n"
            "## 4. 剩余风险\n无\n")
        return SC.run_review(
            materials, candidate={"candidate_sha256": CAND},
            criteria=criteria, api_key="test",
            transport=_transport(json.dumps(data, ensure_ascii=False)),
            review_context=review_context)

    def test_projection_and_binding_tamper_and_missing_contract_rejected(self):
        import copy
        prior = make_review()
        context = SC.build_consult_prior_review(
            prior, current_candidate_sha=CAND)
        record = SC.run_consult(
            "## 本次问题\n根据上一轮 REVIEW 调整路线？\n",
            context="原始目标：保留授权边界；不得 COMMIT/PUSH",
            candidate={"candidate_sha256": CAND},
            api_key="test", transport=_transport(consult_json()),
            consult_prior_review=context)
        self.assertEqual(SC.record_problem(record), [])
        self.assertIn("feedback_binding", record)
        self.assertEqual(
            record["request_inputs"]["feedback_binding_sha256"],
            record["feedback_binding"]["sha256"])
        self.assertTrue(SC.consult_result_validity(record)["valid"])

        # 篡改投影摘要并重算投影摘要与 feedback.prior_review_sha256，但保留
        # feedback.sha / request_inputs / request_key：组件绑定必须拒绝。
        broken = copy.deepcopy(record)
        projection = broken["consult_prior_review"]
        projection["summary"] = "被篡改的投影摘要"
        projection["sha256"] = SC.consult_prior_review_digest(projection)
        broken["feedback"]["prior_review_sha256"] = projection["sha256"]
        problems = SC.record_problem(broken)
        self.assertIn("feedback-binding-component-mismatch", problems)
        self.assertFalse(SC.consult_result_validity(broken)["valid"])

        # 删除投影元数据即使重算摘要也必须拒绝。
        no_projection = copy.deepcopy(context)
        no_projection.pop("projection")
        no_projection["sha256"] = SC.consult_prior_review_digest(no_projection)
        with self.assertRaises(SC.CognitionUsageError):
            SC.validate_consult_prior_review(no_projection, CAND)
        # 投影来源定位与 source 不一致必须拒绝。
        wrong_source = copy.deepcopy(context)
        wrong_source["projection"]["source_request_key"] = "f" * 64
        wrong_source["sha256"] = SC.consult_prior_review_digest(wrong_source)
        with self.assertRaises(SC.CognitionUsageError):
            SC.validate_consult_prior_review(wrong_source, CAND)
        # 错误的候选关系必须拒绝。
        other = SC.build_consult_prior_review(prior, current_candidate_sha="b" * 64)
        self.assertEqual(other["candidate_relation"], "new_candidate")
        wrong_relation = copy.deepcopy(other)
        wrong_relation["candidate_relation"] = "same_candidate"
        wrong_relation["sha256"] = SC.consult_prior_review_digest(wrong_relation)
        with self.assertRaises(SC.CognitionUsageError):
            SC.validate_consult_prior_review(wrong_relation, "b" * 64)
        # 有投影却标记 has_prior_review=False（或无投影却标记 True）必须拒绝。
        flag_false = copy.deepcopy(record)
        flag_false["feedback"]["has_prior_review"] = False
        self.assertIn("consult-prior-review-not-recorded",
                      SC.record_problem(flag_false))
        missing_block = copy.deepcopy(record)
        missing_block.pop("consult_prior_review")
        self.assertIn("consult-prior-review-missing",
                      SC.record_problem(missing_block))
        # v2 投影记录缺失 feedback_binding 必须拒绝（即使重算请求指纹）。
        no_binding = copy.deepcopy(record)
        no_binding.pop("feedback_binding")
        no_binding["request_inputs"].pop("feedback_binding_sha256", None)
        no_binding["request_key"] = SC.request_key_from_inputs(
            no_binding["request_inputs"])
        self.assertIn("feedback-binding-missing",
                      SC.record_problem(no_binding))

    def test_goal_tamper_and_inherited_reference_checks(self):
        import copy
        goal = "原始目标：C1-C12；授权边界：不得 COMMIT/PUSH；最新决定：先修根因"
        turn1 = SC.run_consult(
            "## 本次问题\n第一轮如何做？\n", context=goal,
            api_key="test", transport=_transport(consult_json()))
        self.assertEqual(turn1["goal_context_source"], "current_context")
        self.assertEqual(SC.record_problem(turn1), [])
        # 篡改 goal_context 并同步摘要，仍因与 context_text 来源不符被拒。
        broken = copy.deepcopy(turn1)
        broken["goal_context"] = "篡改目标"
        broken["goal_context_sha256"] = SC._sha256_text("篡改目标")
        self.assertIn("goal-context-source-mismatch",
                      SC.record_problem(broken))
        # 继承锚点但来源引用不合法必须拒绝；增量不一致必须拒绝。
        prior = SC.extract_prior_consult(turn1)
        turn2 = SC.run_consult(
            "## 本次问题\n第二轮如何做？\n",
            context="本轮增量：只补一个测试",
            prior_consult=prior, feedback="EXECUTED：已完成输出修复",
            api_key="test", transport=_transport(consult_json()))
        self.assertEqual(SC.record_problem(turn2), [])
        self.assertEqual(turn2["goal_context"], goal)
        self.assertEqual(turn2["goal_context_source"], "inherited_from_prior")
        self.assertEqual(turn2["goal_increment"], "本轮增量：只补一个测试")
        bad_ref = copy.deepcopy(turn2)
        bad_ref["goal_context_source_ref"].pop("prior_request_key")
        self.assertIn("goal-context-source-mismatch",
                      SC.record_problem(bad_ref))
        bad_inc = copy.deepcopy(turn2)
        bad_inc["goal_increment"] = "编造的增量"
        self.assertIn("goal-increment-mismatch",
                      SC.record_problem(bad_inc))

    def test_alias_conflict_deleted_fields_and_projection_use_normalized_reply(self):
        import copy
        base = self._review_data()
        for alias, conflict in (
            ("scope", ["other"]),
            ("next_actions", ["其他动作"]),
            ("unverified", ["其他未验证"]),
        ):
            data = copy.deepcopy(base)
            data[alias] = conflict
            with self.assertRaises(SC.CognitionResponseError) as ctx:
                SC.parse_review_output(json.dumps(data, ensure_ascii=False))
            self.assertEqual(ctx.exception.code, "cognition_review_alias_conflict")
        equal_alias = copy.deepcopy(base)
        equal_alias["scope"] = list(base["review_scope"])
        parsed = SC.parse_review_output(json.dumps(equal_alias, ensure_ascii=False))
        self.assertEqual(parsed["scope"], base["review_scope"])
        # 当前记录删除任一必填/可选结果字段都必须拒绝。
        record = make_review()
        for field_name in ("summary", "findings", "must_fix", "scope",
                           "recommendations", "not_verified", "residual_risks",
                           "materials_reviewed", "root_cause_analysis",
                           "next_step", "history"):
            broken = copy.deepcopy(record)
            broken.pop(field_name, None)
            self.assertIn(f"review-field-missing:{field_name}",
                          SC.record_problem(broken), field_name)
        # 清空非空字段同样必须拒绝。
        cleared = copy.deepcopy(record)
        cleared["findings"] = []
        self.assertIn("findings-not-derived-from-reply",
                      SC.record_problem(cleared))
        cleared2 = copy.deepcopy(record)
        cleared2["must_fix"] = []
        self.assertIn("must-fix-not-derived-from-reply",
                      SC.record_problem(cleared2))
        cleared3 = copy.deepcopy(record)
        cleared3["root_cause_analysis"] = []
        self.assertIn("root-cause-not-derived-from-reply",
                      SC.record_problem(cleared3))
        # 投影读取规范化原文：旧字段别名/冗余副本不参与投影来源。
        projection = SC.build_consult_prior_review(record, current_candidate_sha=CAND)
        self.assertEqual(projection["review_scope"], record["scope"])
        self.assertEqual(projection["must_fix"], record["must_fix"])
        self.assertEqual(projection["recommendations"],
                         record["recommendations"])

    def test_projection_bounds_disclose_omissions_and_preserve_critical(self):
        findings = []
        for i in range(1, 33):
            findings.append({
                "id": f"F{i}", "kind": "defect", "severity": "major",
                "scope": "in_scope", "summary": f"主要缺陷 {i}",
                "evidence": f"证据 {i}", "impact": "阻断",
                "suggestion": "修复", "release_conditions": ["修复"]})
        for i in range(33, 38):
            findings.append({
                "id": f"F{i}", "kind": "defect", "severity": "minor",
                "scope": "in_scope", "summary": f"次要缺陷 {i}",
                "evidence": "证据", "impact": "小", "suggestion": "可选"})
        history = [{"id": f"H{i}", "status": "resolved", "basis": "已验证"}
                   for i in range(1, 35)]
        history.append({"id": "H35", "status": "reopened",
                        "basis": "尾部项有新证据"})
        root_causes = []
        for i in range(1, 16):
            root_causes.append({
                "cause": f"根因 {i}",
                "related_findings": ["F32" if i == 15 else "F33"],
                "evidence": "证据", "recommended_action": "local_fix",
                "rationale": "理由", "verification": "验证"})
        data = self._review_data(
            findings=findings, history=history,
            review_scope=[f"模块 {i}" for i in range(1, 16)],
            must_fix=[f"必修 {i}" for i in range(1, 26)],
            recommendations=[f"建议 {i}" for i in range(1, 16)],
            not_verified=[f"未验证 {i}" for i in range(1, 16)],
            residual_risks=[f"风险 {i}" for i in range(1, 16)],
            root_cause_analysis=root_causes)
        record = self._run_review(data)
        self.assertEqual(SC.record_problem(record), [])
        dispositions = []
        for i in range(1, 26):
            dispositions.append({
                "id": f"F{i}", "status": "resolved", "evidence": "已验证",
                "decision": "ADOPTED", "verification_status": "passed",
                "verification_evidence": "定向回归通过"})
        review_context = SC.build_review_context(
            record, dispositions, current_candidate_sha=CAND)
        record2 = self._run_review(data, review_context=review_context)
        self.assertEqual(SC.record_problem(record2), [])
        projection = SC.build_consult_prior_review(
            record2, current_candidate_sha=CAND)
        fields = projection["projection"]["fields"]
        self.assertFalse(projection["projection"]["complete"])
        self.assertTrue(projection["projection"]["has_omissions"])
        # findings：30 上限，尾部关键 F31/F32 被省略必须报告 critical ids。
        self.assertEqual(fields["findings"]["original_count"], 37)
        self.assertEqual(fields["findings"]["kept_count"], 30)
        self.assertIn("F31", fields["findings"]["critical_omitted_ids"])
        self.assertIn("F32", fields["findings"]["critical_omitted_ids"])
        # history：保留尾部未决 H35，且披露省略数量。
        self.assertEqual(fields["history"]["kept_count"], 30)
        self.assertEqual(fields["history"]["omitted_count"], 5)
        self.assertIn("H35", [item["id"] for item in projection["history"]])
        # root_cause：保留关联关键 finding 的尾部根因，并披露省略。
        self.assertEqual(fields["root_cause_analysis"]["kept_count"], 10)
        self.assertEqual(fields["root_cause_analysis"]["omitted_count"], 5)
        self.assertIn("根因 15", [item["cause"]
                                 for item in projection["root_cause_analysis"]])
        # 其余字段有界且披露；未处置的未决项不得推断为已解决。
        self.assertEqual(fields["review_scope"]["kept_count"], 12)
        self.assertEqual(fields["must_fix"]["kept_count"], 20)
        self.assertEqual(fields["recommendations"]["kept_count"], 12)
        self.assertEqual(fields["not_verified"]["kept_count"], 12)
        self.assertEqual(fields["residual_risks"]["kept_count"], 12)
        self.assertEqual(fields["dispositions"]["original_count"], 25)
        self.assertEqual(fields["dispositions"]["kept_count"], 20)
        self.assertIn("F21", fields["dispositions"]["critical_omitted_ids"])
        self.assertIn("F26", projection["projection"]["missing_dispositions"])
        self.assertEqual(projection["findings"][0]["id"], "F1")
        rendered = SC.render_consult_prior_review(projection)
        self.assertNotIn("F21", projection["projection"]["missing_dispositions"])
        self.assertIn("F26", projection["projection"]["missing_dispositions"])
        for marker in ("投影完整性披露（有界投影）", "关键未决项被省略",
                       "未记录处置的未决项", "F26",
                       "未显示的条目不得视为不存在或已解决",
                       "来源定位", "request_key="):
            self.assertIn(marker, rendered)

    def test_cli_consult_goal_feedback_binding_run_verify_and_dedupe(self):
        goal = "原始目标：保留验收约束；授权边界：不得 COMMIT/PUSH"
        turn1 = SC.run_consult(
            "## 本次问题\n第一轮如何做？\n", context=goal,
            api_key="test", transport=_transport(consult_json()))
        real = SC.run_consult
        calls = {"n": 0}

        def fake(*args, **kwargs):
            calls["n"] += 1
            kwargs["api_key"] = "test"
            kwargs["transport"] = _transport(consult_json())
            return real(*args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            materials = os.path.join(tmp, "m.md")
            with open(materials, "w", encoding="utf-8") as fh:
                fh.write("## 本次问题\n第二轮如何继续？\n")
            prior_path = os.path.join(tmp, "prior.json")
            with open(prior_path, "w", encoding="utf-8") as fh:
                json.dump(turn1, fh, ensure_ascii=False)
            feedback_path = os.path.join(tmp, "feedback.md")
            with open(feedback_path, "w", encoding="utf-8") as fh:
                fh.write("EXECUTED：已完成接口修复；剩余验收缺口：C3")
            out = os.path.join(tmp, "out")
            argv = [
                "consult", "--materials", materials,
                "--prior-consult", prior_path,
                "--feedback", feedback_path,
                "--context", "本轮增量：只核对绑定",
                "--goal-replace", "新目标：仅核对兼容性；不得 PUSH",
                "--out", out]
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.object(CS.SC, "run_consult", fake):
                with contextlib.redirect_stdout(stdout), \
                        contextlib.redirect_stderr(stderr):
                    code = CS.main(argv)
            self.assertEqual(code, 0, stderr.getvalue())
            records = []
            for name in sorted(os.listdir(out)):
                if name.endswith(".json"):
                    with open(os.path.join(out, name),
                              encoding="utf-8") as fh:
                        records.append(json.load(fh))
            self.assertEqual(len(records), 1)
            record = records[0]
            self.assertEqual(record["goal_context"],
                             "新目标：仅核对兼容性；不得 PUSH")
            self.assertEqual(record["goal_context_source"], "explicit_replace")
            self.assertEqual(record["goal_increment"], "本轮增量：只核对绑定")
            self.assertIn("feedback_binding", record)
            self.assertEqual(SC.record_problem(record), [])
            record_path = os.path.join(out, sorted(
                n for n in os.listdir(out) if n.endswith(".json"))[0])
            verify_out = io.StringIO()
            with contextlib.redirect_stdout(verify_out):
                verify_code = CS.main(["verify", "--record", record_path])
            self.assertEqual(verify_code, 0, verify_out.getvalue())
            self.assertTrue(json.loads(verify_out.getvalue())["valid"])
            # 相同请求必须命中复用，不再次调用模型，且生成同一 request_key。
            stdout2, stderr2 = io.StringIO(), io.StringIO()
            with mock.patch.object(CS.SC, "run_consult", fake):
                with contextlib.redirect_stdout(stdout2), \
                        contextlib.redirect_stderr(stderr2):
                    code2 = CS.main(argv)
            self.assertEqual(code2, 0, stderr2.getvalue())
            self.assertIn("reuse:", stdout2.getvalue())
            self.assertEqual(calls["n"], 1)


class BindingAndProjectionHardeningTests(unittest.TestCase):
    """r2 F3/F5：绑定父身份/历史防同步改写，投影裁剪计量与披露。"""

    @staticmethod
    def _refresh_binding(record: dict) -> None:
        binding = record["feedback_binding"]
        binding["sha256"] = SC.feedback_binding_digest(binding)
        record["feedback"]["binding_sha256"] = binding["sha256"]
        record["request_inputs"]["feedback_binding_sha256"] = binding["sha256"]
        record["request_key"] = SC.request_key_from_inputs(
            record["request_inputs"])

    @staticmethod
    def _verify_cli(record: dict) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "record.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(record, handle, ensure_ascii=False)
            out = io.StringIO()
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(io.StringIO()):
                code = CS.main(["verify", "--record", path])
            return code, out.getvalue()

    def _goal_turns(self):
        import copy
        goal = "原始目标：C1-C12 全部验收；授权边界：仅本仓库修改，不得 COMMIT/PUSH"
        reply = consult_json()
        turn1 = SC.run_consult(
            "## 本次问题\n第一轮如何做？\n", context=goal,
            api_key="test", transport=_transport(reply))
        turn2 = SC.run_consult(
            "## 本次问题\n第二轮如何做？\n",
            context="最新决定：撤销旧授权，仅允许本仓库内修改",
            prior_consult=SC.extract_prior_consult(turn1),
            feedback="EXECUTED：已做 A；剩余缺口 C12",
            api_key="test", transport=_transport(reply))
        self.assertEqual(SC.record_problem(turn2), [])
        return copy, goal, reply, turn1, turn2

    def test_synchronized_parent_identity_rewrite_and_malformed_types_rejected(self):
        import copy
        copy, _goal, _reply, turn1, turn2 = self._goal_turns()
        for field, replacement in (
                ("prior_request_key", "c" * 64),
                ("prior_reply_sha256", "d" * 64)):
            broken = copy.deepcopy(turn2)
            broken["feedback"][field] = replacement
            broken["goal_context_source_ref"][field] = replacement
            problems = SC.record_problem(broken)
            self.assertTrue(problems, field)
            self.assertFalse(SC.consult_result_validity(broken)["valid"], field)
            code, _ = self._verify_cli(broken)
            self.assertEqual(code, 9, (field, problems))
        # 同步改写反馈元数据 + 来源引用并刷新绑定摘要，但仍保留原请求指纹：
        # 请求身份与组件绑定不得同时成立。
        broken = copy.deepcopy(turn2)
        broken["feedback"]["prior_request_key"] = "e" * 64
        broken["goal_context_source_ref"]["prior_request_key"] = "e" * 64
        binding = broken["feedback_binding"]
        binding["prior_request_key"] = "e" * 64
        binding["sha256"] = SC.feedback_binding_digest(binding)
        broken["feedback"]["binding_sha256"] = binding["sha256"]
        problems = SC.record_problem(broken)
        self.assertIn("feedback-binding-not-fingerprinted", problems)
        self.assertEqual(self._verify_cli(broken)[0], 9)
        # 无父记录不能伪造 inherited_from_prior 来源。
        fake = copy.deepcopy(turn1)
        fake["goal_context_source"] = "inherited_from_prior"
        fake["goal_context_source_ref"] = {
            "prior_request_key": "1" * 64,
            "prior_reply_sha256": "2" * 64,
            "prior_goal_context_sha256": SC._sha256_text(fake["goal_context"]),
        }
        self.assertIn("goal-context-source-mismatch",
                      SC.record_problem(fake))
        self.assertFalse(SC.consult_result_validity(fake)["valid"])
        # 错误类型的反馈/投影/来源/历史字段必须返回无效结构，不得抛异常。
        for field, value in (
                ("feedback", []),
                ("consult_prior_review", []),
                ("feedback_binding", []),
                ("goal_context_source_ref", []),
                ("goal_context_history", {}),
                ("goal_increment_history", "bad")):
            bad = copy.deepcopy(turn2)
            bad[field] = value
            problems = SC.record_problem(bad)
            self.assertTrue(problems, field)
            status = SC.consult_result_validity(bad)
            self.assertFalse(status["valid"], field)

    def test_goal_history_delete_insert_rewrite_and_source_changes_rejected(self):
        import copy
        copy, _goal, _reply, _turn1, turn2 = self._goal_turns()
        turn3 = SC.run_consult(
            "## 本次问题\n第三轮如何继续？\n",
            context="本轮只补回归测试",
            prior_consult=SC.extract_prior_consult(turn2),
            feedback="EXECUTED：回归通过；剩余验收缺口：C12",
            api_key="test", transport=_transport(consult_json()))
        self.assertEqual(SC.record_problem(turn3), [])
        history = turn3.get("goal_increment_history") or []
        self.assertEqual(len(history), 1, history)
        # 删除历史并保留原请求身份。
        deleted = copy.deepcopy(turn3)
        deleted["goal_increment_history"] = []
        self.assertTrue(SC.record_problem(deleted))
        self.assertEqual(self._verify_cli(deleted)[0], 9)
        # 删除历史并刷新绑定/请求身份：语义检查仍要求父增量有来源记录。
        deleted_refresh = copy.deepcopy(turn3)
        deleted_refresh["goal_increment_history"] = []
        binding = deleted_refresh["feedback_binding"]
        binding["goal_increment_history_sha256"] = SC._sha256_json([])
        self._refresh_binding(deleted_refresh)
        self.assertIn("goal-increment-history-invalid",
                      SC.record_problem(deleted_refresh))
        # 改写文本并同步其局部 sha256，保留原请求身份。
        rewritten = copy.deepcopy(turn3)
        entry = rewritten["goal_increment_history"][0]
        entry["text"] = "伪造的旧增量：允许 COMMIT"
        entry["sha256"] = SC._sha256_text(entry["text"])
        self.assertTrue(SC.record_problem(rewritten))
        self.assertEqual(self._verify_cli(rewritten)[0], 9)
        # 改写并刷新历史摘要/绑定/请求身份：父增量身份摘要不匹配仍被拒绝。
        rewritten_refresh = copy.deepcopy(rewritten)
        entry = rewritten_refresh["goal_increment_history"][0]
        binding = rewritten_refresh["feedback_binding"]
        binding["goal_increment_history_sha256"] = SC._sha256_json(
            rewritten_refresh["goal_increment_history"])
        self._refresh_binding(rewritten_refresh)
        self.assertIn("goal-increment-history-invalid",
                      SC.record_problem(rewritten_refresh))
        # 修改来源或插入错误结构。
        for name, mutate in (
                ("source", lambda row: row.__setitem__(
                    "source_request_key", "f" * 64)),
                ("reply", lambda row: row.__setitem__(
                    "source_reply_sha256", "9" * 64)),
                ("bad_entry", lambda row: row.__setitem__("text", ""))):
            source_bad = copy.deepcopy(turn3)
            mutate(source_bad["goal_increment_history"][0])
            self.assertTrue(SC.record_problem(source_bad), name)
            self.assertEqual(self._verify_cli(source_bad)[0], 9, name)
        # 显式替代历史：删除/插入/改写/来源或替代标识修改均须拒绝原身份。
        replacement = "新目标：仅做隔离验证；不得 PUSH"
        turn4 = SC.run_consult(
            "## 本次问题\n替代后做什么？\n",
            context="本轮新增：只做隔离验证",
            goal_replace=replacement,
            prior_consult=SC.extract_prior_consult(turn3),
            feedback="EXECUTED：已完成旧路线收尾",
            api_key="test", transport=_transport(consult_json()))
        self.assertEqual(SC.record_problem(turn4), [])
        self.assertTrue(turn4.get("goal_context_history"))
        for name, mutate in (
                ("delete", lambda r: r.__setitem__("goal_context_history", [])),
                ("insert", lambda r: r["goal_context_history"].append({
                    "source": "prior", "text": "伪造旧锚点",
                    "sha256": SC._sha256_text("伪造旧锚点"),
                    "superseded_by": "explicit_replace"})),
                ("rewrite_local_sha", lambda r: (
                    r["goal_context_history"][-1].__setitem__(
                        "text", "改写旧锚点"),
                    r["goal_context_history"][-1].__setitem__(
                        "sha256", SC._sha256_text("改写旧锚点")))),
                ("source", lambda r: r["goal_context_history"][-1].__setitem__(
                    "source", "unknown_source")),
                ("superseded", lambda r: r["goal_context_history"][-1].__setitem__(
                    "superseded_by", "something_else"))):
            bad = copy.deepcopy(turn4)
            mutate(bad)
            self.assertTrue(SC.record_problem(bad), name)
            self.assertEqual(self._verify_cli(bad)[0], 9, name)
        # 删除旧锚点历史后刷新绑定/请求身份：语义检查要求保留下来的旧锚点。
        no_history = copy.deepcopy(turn4)
        no_history["goal_context_history"] = []
        binding = no_history["feedback_binding"]
        binding["goal_context_history_sha256"] = SC._sha256_json([])
        self._refresh_binding(no_history)
        self.assertIn("goal-history-invalid",
                      SC.record_problem(no_history))

    def test_cli_parent_projection_explicit_replace_verify_and_dedupe_consistent(self):
        import copy
        real = SC.run_consult
        calls = {"n": 0}
        seen: list = []

        def fake(*args, **kwargs):
            calls["n"] += 1
            kwargs = dict(kwargs)
            kwargs["api_key"] = "test"
            kwargs["transport"] = _transport(consult_json(), seen)
            return real(*args, **kwargs)

        turn1 = SC.run_consult(
            "## 本次问题\n第一轮如何做？\n",
            context="原始目标：C1-C12；授权边界：不得 COMMIT/PUSH",
            api_key="test", transport=_transport(consult_json()))
        prior_review = make_review()
        projection = SC.build_consult_prior_review(
            prior_review, current_candidate_sha="")
        with tempfile.TemporaryDirectory() as tmp:
            materials = os.path.join(tmp, "m.md")
            with open(materials, "w", encoding="utf-8") as fh:
                fh.write("## 本次问题\n显式替代后继续？\n")
            feedback_path = os.path.join(tmp, "feedback.md")
            with open(feedback_path, "w", encoding="utf-8") as fh:
                fh.write("EXECUTED：已完成旧路线收尾；剩余验收缺口：C12")
            consult_path = os.path.join(tmp, "prior.json")
            with open(consult_path, "w", encoding="utf-8") as fh:
                json.dump(turn1, fh, ensure_ascii=False)
            review_path = os.path.join(tmp, "review.json")
            with open(review_path, "w", encoding="utf-8") as fh:
                json.dump(prior_review, fh, ensure_ascii=False)
            out = os.path.join(tmp, "out")
            argv = [
                "consult", "--materials", materials,
                "--prior-consult", consult_path,
                "--prior-review", review_path,
                "--feedback", feedback_path,
                "--context", "本轮新增：只做隔离验证",
                "--goal-replace", "新目标：仅做隔离验证；不得 PUSH",
                "--out", out]
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.object(CS.SC, "run_consult", fake):
                with contextlib.redirect_stdout(stdout), \
                        contextlib.redirect_stderr(stderr):
                    code = CS.main(argv)
            self.assertEqual(code, 0, stderr.getvalue())
            names = sorted(n for n in os.listdir(out) if n.endswith(".json"))
            self.assertEqual(len(names), 1)
            record_path = os.path.join(out, names[0])
            with open(record_path, encoding="utf-8") as fh:
                record = json.load(fh)
            self.assertEqual(SC.record_problem(record), [])
            self.assertEqual(record["goal_context_source"], "explicit_replace")
            self.assertEqual(record["feedback"]["prior_request_key"],
                             turn1["request_key"])
            self.assertEqual(record["feedback_binding"]["prior_request_key"],
                             turn1["request_key"])
            self.assertEqual(record["feedback_binding"]["prior_reply_sha256"],
                             turn1["reply_sha256"])
            self.assertEqual(record["feedback"]["prior_review_sha256"],
                             projection["sha256"])
            self.assertEqual(record["feedback_binding"]["prior_review_sha256"],
                             projection["sha256"])
            self.assertEqual(
                record["request_inputs"]["feedback_binding_sha256"],
                record["feedback_binding"]["sha256"])
            self.assertEqual(record["consult_prior_review"], projection)
            verify_out = io.StringIO()
            with contextlib.redirect_stdout(verify_out):
                verify_code = CS.main(["verify", "--record", record_path])
            self.assertEqual(verify_code, 0, verify_out.getvalue())
            self.assertTrue(json.loads(verify_out.getvalue())["valid"])
            stdout2, stderr2 = io.StringIO(), io.StringIO()
            with mock.patch.object(CS.SC, "run_consult", fake):
                with contextlib.redirect_stdout(stdout2), \
                        contextlib.redirect_stderr(stderr2):
                    code2 = CS.main(argv)
            self.assertEqual(code2, 0, stderr2.getvalue())
            self.assertIn("reuse:", stdout2.getvalue())
            self.assertEqual(calls["n"], 1)

    def test_projection_summary_next_step_and_disposition_truncations_disclosed(self):
        import copy
        long_summary = "摘要" * 400
        long_stop = "停止条件" * 120
        long_evidence = "E" * 850
        data = {
            "schema": SC.REVIEW_SCHEMA,
            "status": "partial",
            "summary": long_summary,
            "candidate_sha256": CAND,
            "review_scope": ["scripts"],
            "history": [],
            "criteria": [{"id": "C1", "status": "met", "evidence": "测试通过"}],
            "findings": [{
                "id": "F1", "kind": "defect", "severity": "major",
                "scope": "in_scope", "summary": "缺陷",
                "evidence": "证据", "impact": "阻断",
                "suggestion": "修复", "release_conditions": ["修复"]}],
            "must_fix": ["修复缺陷"],
            "recommendations": [],
            "not_verified": [],
            "residual_risks": [],
            "materials_reviewed": ["材料"],
            "root_cause_analysis": [],
            "next_step": {
                "action": "targeted_rereview",
                "reason": "需要定向复审",
                "why_self_verify_insufficient": "自验无法独立确认边界",
                "rereview_focus": ["核对修复边界"],
                "minimal_evidence": "M" * 450,
                "stop_condition": long_stop,
            },
        }
        materials = (
            "## 1. 评审范围\n候选。\n"
            "## 评审问题\n是否满足条件？\n"
            "## 2. 关键证据\n测试通过；Ran 1 test OK。\n"
            "## 3. 未验证事项\n无\n"
            "## 4. 剩余风险\n无\n")
        review = SC.run_review(
            materials, candidate={"candidate_sha256": CAND},
            criteria=[{"id": "C1", "text": "条件一"}], api_key="test",
            transport=_transport(json.dumps(data, ensure_ascii=False)))
        self.assertEqual(SC.record_problem(review), [])
        projection = SC.build_consult_prior_review(
            review, current_candidate_sha=CAND)
        fields = projection["projection"]["fields"]
        self.assertFalse(projection["projection"]["complete"])
        self.assertTrue(projection["projection"]["has_truncations"])
        self.assertFalse(fields["summary"]["complete"])
        self.assertGreater(fields["summary"]["original_length"], 500)
        self.assertEqual(fields["summary"]["kept_length"], 500)
        self.assertFalse(fields["next_step"]["complete"])
        truncated_next = fields["next_step"].get("truncated_fields") or []
        self.assertIn("stop_condition", truncated_next)
        self.assertIn("minimal_evidence", truncated_next)
        self.assertGreater(
            fields["next_step"]["original_lengths"]["stop_condition"], 300)
        self.assertGreater(
            fields["next_step"]["original_lengths"]["minimal_evidence"], 300)
        rendered = SC.render_consult_prior_review(projection)
        for marker in ("投影完整性披露（有界投影）",
                       "受影响字段：minimal_evidence, stop_condition",
                       "截断前长度：minimal_evidence:450,stop_condition:",
                       "截断前长度", "最小补取：按来源定位核对完整原文后再判断",
                       "来源定位：request_key=", "next_step",
                       "minimal_evidence"):
            self.assertIn(marker, rendered)
        seen: list = []
        SC.run_consult(
            "## 本次问题\n根据 REVIEW 投影如何继续？\n",
            context="原始目标：保留验收条件",
            candidate={"candidate_sha256": CAND},
            api_key="test", transport=_transport(consult_json(), seen),
            consult_prior_review=projection)
        prompt = json.dumps(seen[0], ensure_ascii=False)
        self.assertIn("投影完整性披露（有界投影）", prompt)
        self.assertIn("受影响字段：minimal_evidence, stop_condition", prompt)
        self.assertIn("截断前长度：minimal_evidence:450,stop_condition:", prompt)
        self.assertIn("stop_condition", prompt)
        self.assertIn("minimal_evidence", prompt)
        # 长处置正文：上游首次裁剪（600）与投影二次裁剪（400）均应保留计量。
        review_ctx = SC.build_review_context(
            review,
            [{"id": "F1", "status": "resolved",
              "evidence": long_evidence,
              "decision": "ADOPTED",
              "verification_status": "passed",
              "verification_evidence": "验证通过"}],
            current_candidate_sha=CAND)
        disposition_row = review_ctx["dispositions"][0]
        self.assertEqual(disposition_row.get("truncated_fields"), ["evidence"])
        self.assertEqual(disposition_row.get("original_lengths"),
                         {"evidence": len(long_evidence)})
        review2 = SC.run_review(
            materials, candidate={"candidate_sha256": CAND},
            criteria=[{"id": "C1", "text": "条件一"}], api_key="test",
            transport=_transport(json.dumps(data, ensure_ascii=False)),
            review_context=review_ctx)
        self.assertEqual(SC.record_problem(review2), [])
        projection2 = SC.build_consult_prior_review(
            review2, current_candidate_sha=CAND)
        disp = projection2["projection"]["fields"]["dispositions"]
        self.assertGreaterEqual(disp.get("truncated_item_count", 0), 1)
        self.assertIn("evidence",
                      disp.get("truncated_fields_by_id", {}).get("F1", []))
        self.assertEqual(
            disp.get("original_lengths_by_id", {}).get("F1", {}).get("evidence"),
            len(long_evidence))
        kept = projection2["dispositions"][0]["evidence"]
        self.assertLessEqual(len(kept), 400)
        rendered2 = SC.render_consult_prior_review(projection2)
        for marker in ("受影响项字段：F1=evidence",
                       f"截断前长度：F1=evidence:{len(long_evidence)}",
                       "最小补取：按来源定位核对完整原文后再判断"):
            self.assertIn(marker, rendered2)
        self.assertNotIn("truncated_fields", projection2["dispositions"][0])
        # 短记录保持完整，重复构建摘要稳定。
        short = make_review()
        p1 = SC.build_consult_prior_review(short, current_candidate_sha=CAND)
        p2 = SC.build_consult_prior_review(short, current_candidate_sha=CAND)
        self.assertTrue(p1["projection"]["complete"])
        self.assertFalse(p1["projection"]["has_truncations"])
        self.assertEqual(p1["sha256"], p2["sha256"])


if __name__ == "__main__":
    unittest.main()
