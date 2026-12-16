"""V11.19.0：REVIEW 范围/根因/退出建议与工具注入的增量上下文契约。"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
if _TEST_DIR not in sys.path:
    sys.path.insert(0, _TEST_DIR)
import _isolation_guard as _isolation  # noqa: E402
_isolation.activate()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
CLI = os.path.join(SCRIPTS, "copilot_sol.py")
sys.path.insert(0, SCRIPTS)
import candidate_identity as CI  # noqa: E402
import copilot_sol as CS  # noqa: E402
import sol_call as SC  # noqa: E402

REVIEW_MATERIALS = (
    "## 1. 评审范围\n候选工作区。\n"
    "## 评审问题\n本轮是否满足条件并应给出什么结论？\n"
    "## 2. 关键证据\n测试通过；Ran 1 test OK。\n"
    "## 3. 未验证事项\n无\n"
    "## 4. 剩余风险\n无\n")


def _transport(text: str, seen: list | None = None):
    def transport(url, key, body, timeout):
        if seen is not None:
            seen.append(body)
        return {
            "id": "resp_test", "model": body.get("model"),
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


def _reply(sha: str, *, verdict: str = "partial", findings: list | None = None,
           criteria: list | None = None, **extra) -> dict:
    data = {
        "schema": SC.REVIEW_SCHEMA,
        "status": verdict,
        "summary": "合成回放",
        "candidate_sha256": sha,
        "review_scope": ["候选"],
        "history": extra.pop("history", []),
        "criteria": criteria or [{"id": "C1", "status": "met",
                                  "evidence": "材料"}],
        "findings": findings if findings is not None else [],
        "must_fix": [] if verdict == "pass" else ["修复"],
        "recommendations": [],
        "not_verified": [],
        "residual_risks": [],
        "materials_reviewed": ["材料"],
    }
    data.update(extra)
    return data


def _make_record(sha: str = "a" * 64, **reply_kwargs) -> dict:
    materials = REVIEW_MATERIALS
    criteria = [{"id": "C1", "text": "条件一"}]
    text = json.dumps(_reply(sha, **reply_kwargs), ensure_ascii=False)
    return SC.run_review(
        materials, candidate={"candidate_sha256": sha}, criteria=criteria,
        api_key="test", transport=_transport(text))


class ReviewNormalizationTests(unittest.TestCase):
    def test_scope_is_classification_not_a_downgrade_switch(self):
        data = _reply("a" * 64, verdict="pass", findings=[{
            "id": "F1", "kind": "defect", "severity": "major",
            "scope": "out_of_scope", "summary": "当前改动回归",
            "evidence": "材料", "impact": "破坏原目标",
            "release_conditions": ["修复"]}], must_fix=["修复"])
        parsed = SC.normalize_review(
            data, expected_criteria=[{"id": "C1", "text": "条件一"}])
        self.assertEqual(parsed["verdict"], "partial")
        self.assertIn("pass_with_blocking_or_major", parsed["verdict_adjusted"])
        self.assertEqual(parsed["findings"][0]["scope"], "out_of_scope")

    def test_out_of_scope_suggestion_does_not_block_pass(self):
        data = _reply("a" * 64, verdict="pass", findings=[{
            "id": "F1", "kind": "improvement", "severity": "minor",
            "scope": "out_of_scope", "summary": "可选优化"}])
        parsed = SC.normalize_review(
            data, expected_criteria=[{"id": "C1", "text": "条件一"}])
        self.assertEqual(parsed["verdict"], "pass")

    def test_invalid_scope_rejected(self):
        data = _reply("a" * 64, findings=[{
            "id": "F1", "kind": "defect", "severity": "major",
            "scope": "ignore_all", "summary": "x"}])
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_review(data)
        self.assertEqual(ctx.exception.code, "cognition_finding_scope_invalid")

    def test_root_cause_requires_existing_finding_and_evidence(self):
        good = _reply("a" * 64, findings=[{
            "id": "F60", "kind": "defect", "severity": "major",
            "summary": "过滤缺跨行上下文"}], root_cause_analysis=[{
                "cause": "逐行正则方案能力边界",
                "related_findings": ["F60"],
                "evidence": "F60/F72/F76 同机制反复出现",
                "recommended_action": "change_design",
                "verification": "最小回放"}])
        parsed = SC.normalize_review(good)
        self.assertEqual(parsed["root_cause_analysis"][0]["related_findings"],
                         ["F60"])
        bad = _reply("a" * 64, findings=[{
            "id": "F60", "kind": "defect", "severity": "major",
            "summary": "x"}], root_cause_analysis=[{
                "cause": "x", "related_findings": ["F99"],
                "evidence": "y"}])
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_review(bad)
        self.assertEqual(ctx.exception.code, "cognition_root_cause_invalid")
        no_evidence = _reply("a" * 64, findings=[{
            "id": "F60", "kind": "defect", "severity": "major",
            "summary": "x"}], root_cause_analysis=[{
                "cause": "x", "related_findings": ["F60"]}])
        with self.assertRaises(SC.CognitionResponseError):
            SC.normalize_review(no_evidence)

    def test_next_step_requires_rereview_justification(self):
        data = _reply("a" * 64, findings=[{
            "id": "F1", "kind": "defect", "severity": "major",
            "summary": "x"}], next_step={
                "action": "targeted_rereview", "reason": "需要独立核验"})
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_review(data)
        self.assertEqual(ctx.exception.code, "cognition_next_step_invalid")
        good = _reply("a" * 64, findings=[{
            "id": "F1", "kind": "defect", "severity": "major",
            "summary": "x"}], next_step={
                "action": "self_verify", "reason": "ZCode 自验足够"})
        parsed = SC.normalize_review(good)
        self.assertEqual(parsed["next_step"]["action"], "self_verify")
        full = _reply("a" * 64, findings=[{
            "id": "F1", "kind": "defect", "severity": "major",
            "summary": "x"}], next_step={
                "action": "targeted_rereview", "reason": "需要独立核验",
                "why_self_verify_insufficient": "需独立视角",
                "rereview_focus": "F1 修复", "minimal_evidence": "diff",
                "stop_condition": "F1 关闭即止"})
        parsed = SC.normalize_review(full)
        self.assertEqual(parsed["next_step"]["action"], "targeted_rereview")

    def test_optional_fields_absent_in_old_replies(self):
        parsed = SC.normalize_review(_reply("a" * 64, verdict="pass"))
        self.assertNotIn("root_cause_analysis", parsed)
        self.assertNotIn("next_step", parsed)
        self.assertNotIn("scope", parsed["findings"])

    def test_reopened_history_without_basis_rejected(self):
        data = _reply("a" * 64, history=[{
            "id": "F1", "status": "reopened", "basis": ""}])
        with self.assertRaises(SC.CognitionResponseError):
            SC.normalize_review(data)


class ReviewContextTests(unittest.TestCase):
    def test_prior_review_must_be_valid(self):
        record = _make_record(findings=[{
            "id": "F1", "kind": "defect", "severity": "major",
            "summary": "问题", "evidence": "材料"}])
        tampered = dict(record)
        tampered["candidate_sha256"] = "b" * 64
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.extract_prior_review(tampered)
        self.assertEqual(ctx.exception.code, "cognition_prior_review_invalid")
        with self.assertRaises(SC.CognitionUsageError):
            SC.extract_prior_review({"mode": "CONSULT"})
        no_reply = dict(record)
        no_reply.pop("reply_text", None)
        with self.assertRaises(SC.CognitionUsageError):
            SC.extract_prior_review(no_reply)

    def test_dispositions_validate_references_and_evidence(self):
        record = _make_record(findings=[{
            "id": "F60", "kind": "defect", "severity": "major",
            "summary": "过滤缺陷", "evidence": "材料"}])
        prior = SC.extract_prior_review(record)
        with self.assertRaises(SC.CognitionUsageError):
            SC.normalize_review_dispositions(
                [{"id": "F99", "status": "resolved", "evidence": "x"}], prior)
        with self.assertRaises(SC.CognitionUsageError):
            SC.normalize_review_dispositions(
                [{"id": "F60", "status": "resolved", "evidence": ""}], prior)
        with self.assertRaises(SC.CognitionUsageError):
            SC.normalize_review_dispositions(
                [{"id": "F60", "status": "open", "evidence": "x"}], prior)
        rows = SC.normalize_review_dispositions(
            [{"id": "F60", "status": "resolved", "evidence": "已修复 diff",
              "decision": "ADOPTED", "verification_status": "passed",
              "verification_evidence": "测试通过"}], prior)
        self.assertEqual(rows[0]["id"], "F60")

    def test_context_increments_round_chain_and_marks_missing(self):
        first = _make_record(findings=[{
            "id": "F60", "kind": "defect", "severity": "major",
            "summary": "过滤缺陷", "evidence": "材料"}])
        ctx2 = SC.build_review_context(
            first, None, current_candidate_sha="b" * 64)
        self.assertEqual(ctx2["round"], 2)
        self.assertEqual(ctx2["candidate_relation"], "new_candidate")
        self.assertEqual(ctx2["unresolved_prior_findings"], ["F60"])
        self.assertEqual(ctx2["missing_dispositions"], ["F60"])
        rendered = SC.render_review_context(ctx2)
        self.assertIn("F60", rendered)
        self.assertIn("上一轮判断不是本轮新证据", rendered)
        self.assertIn("定向复审", rendered)
        # 以第二轮记录继续构建第三轮：链传递并给出不默认再复审的指引。
        reply = _reply(
            "b" * 64,
            findings=[{"id": "F72", "kind": "defect", "severity": "major",
                       "summary": "块标量缺陷", "evidence": "材料"}],
            root_cause_analysis=[{
                "cause": "逐行过滤状态机能力边界",
                "related_findings": ["F72"], "evidence": "同类边界反复出现",
                "recommended_action": "change_design"}],
            next_step={"action": "rethink_approach",
                       "reason": "局部补丁持续引出新边界"},
            review_context=ctx2)
        second = SC.run_review(
            REVIEW_MATERIALS + "\n## 5. 定向\nF72 修复差异。\n",
            candidate={"candidate_sha256": "b" * 64},
            criteria=[{"id": "C1", "text": "条件一"}],
            api_key="test",
            transport=_transport(json.dumps(reply, ensure_ascii=False)),
            review_context=ctx2)
        self.assertTrue(second["ruling_valid"])
        self.assertTrue(SC.record_problem(second) == [])
        ctx3 = SC.build_review_context(
            second, [{"id": "F72", "status": "open",
                      "evidence": "仍缺结构上下文",
                      "new_evidence": "新反例"}],
            current_candidate_sha="c" * 64)
        self.assertEqual(ctx3["round"], 3)
        self.assertEqual(len(ctx3["history_chain"]), 2)
        rendered3 = SC.render_review_context(ctx3)
        self.assertIn("第 3 轮", rendered3)
        self.assertIn("不默认", rendered3)
        self.assertIn("F72", rendered3)

    def test_prompt_injects_context_and_request_key_changes(self):
        prior = _make_record(findings=[{
            "id": "F60", "kind": "defect", "severity": "major",
            "summary": "过滤缺陷", "evidence": "材料"}])
        ctx = SC.build_review_context(
            prior, [{"id": "F60", "status": "resolved",
                     "evidence": "修复 diff 已提供"}],
            current_candidate_sha="b" * 64)
        sha = "b" * 64
        reply = _reply(sha, verdict="pass", history=[{
            "id": "F60", "status": "resolved", "basis": "当前材料证明"}])
        text = json.dumps(reply, ensure_ascii=False)
        seen: list = []
        record = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": sha},
            criteria=[{"id": "C1", "text": "条件一"}], api_key="test",
            transport=_transport(text, seen), review_context=ctx)
        self.assertEqual(record["review_context"]["sha256"], ctx["sha256"])
        self.assertEqual(record["request_inputs"]["review_context_sha256"],
                         ctx["sha256"])
        self.assertIn("review_context_sha256", record["request_inputs"])
        body_text = json.dumps(seen[0], ensure_ascii=False)
        self.assertIn("上一轮评审上下文", body_text)
        self.assertIn("修复 diff 已提供", body_text)
        self.assertTrue(SC.record_problem(record) == [])
        # 无上下文请求与有上下文请求指纹不同。
        plain_reply = _reply(sha, verdict="pass")
        plain = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": sha},
            criteria=[{"id": "C1", "text": "条件一"}], api_key="test",
            transport=_transport(json.dumps(plain_reply, ensure_ascii=False)))
        self.assertNotEqual(plain["request_key"], record["request_key"])
        self.assertNotIn("review_context_sha256", plain["request_inputs"])
        # 篡改上下文摘要会使记录不可复核。
        bad = dict(record)
        bad["review_context"] = dict(record["review_context"])
        bad["review_context"]["round"] = 99
        self.assertIn("review-context-digest-mismatch",
                      SC.record_problem(bad))
        prompt = SC.build_prompt(
            REVIEW_MATERIALS, mode="REVIEW",
            candidate={"candidate_sha256": sha}, criteria=[],
            review_context=ctx)
        self.assertIn("上一轮评审上下文", prompt)
        self.assertIn("F60", prompt)

    def test_consult_rejects_review_context(self):
        ctx = {"schema": SC.REVIEW_CONTEXT_SCHEMA, "sha256": "x"}
        with self.assertRaises(SC.CognitionUsageError) as exc:
            SC.run_consult("材料", question="问题", api_key="test",
                           transport=_transport("{}"), review_context=ctx)
        self.assertEqual(exc.exception.code,
                         "cognition_review_context_not_review")

    def test_invalid_context_digest_rejected_before_send(self):
        ctx = {"schema": SC.REVIEW_CONTEXT_SCHEMA,
               "current_candidate_sha256": "a" * 64, "sha256": "bad"}
        with self.assertRaises(SC.CognitionUsageError) as exc:
            SC.run_review(
                REVIEW_MATERIALS, candidate={"candidate_sha256": "a" * 64},
                criteria=[{"id": "C1", "text": "条件一"}],
                api_key="test", transport=_transport("{}"),
                review_context=ctx)
        self.assertEqual(exc.exception.code, "cognition_review_context_invalid")


class ReviewCliContextTests(unittest.TestCase):
    def _repo(self, tmp: str) -> dict:
        root = os.path.join(tmp, "repo")
        os.makedirs(root)
        for args in (["init", "-q"],
                     ["config", "user.email", "t@example.com"],
                     ["config", "user.name", "tester"]):
            subprocess.run(["git", "-C", root] + args, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with open(os.path.join(root, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("v1\n")
        subprocess.run(["git", "-C", root, "add", "a.txt"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["git", "-C", root, "commit", "-q", "-m", "init"],
                       check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        return CI.capture(root)

    def test_preflight_and_review_same_key_with_prior_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = self._repo(tmp)
            sha = candidate["candidate_sha256"]
            cand_path = os.path.join(tmp, "candidate.json")
            with open(cand_path, "w", encoding="utf-8") as fh:
                json.dump(candidate, fh)
            prior = _make_record(sha, findings=[{
                "id": "F60", "kind": "defect", "severity": "major",
                "summary": "过滤缺陷", "evidence": "旧材料"}])
            prior_path = os.path.join(tmp, "prior.json")
            with open(prior_path, "w", encoding="utf-8") as fh:
                json.dump(prior, fh)
            disp_path = os.path.join(tmp, "disp.json")
            with open(disp_path, "w", encoding="utf-8") as fh:
                json.dump([{"id": "F60", "status": "resolved",
                            "evidence": "当前 diff 已修复"}], fh)
            criteria = os.path.join(tmp, "criteria.txt")
            with open(criteria, "w", encoding="utf-8") as fh:
                fh.write("C1: 条件一\n")
            materials_text = REVIEW_MATERIALS + (
                "\n## 5. 定向复审\nF60 新增证据：当前 diff 已修复；"
                "希望改变判断：应给 PASS。\n")
            materials = os.path.join(tmp, "materials.md")
            with open(materials, "w", encoding="utf-8") as fh:
                fh.write(materials_text)
            proc = subprocess.run(
                [sys.executable, "-B", CLI, "preflight",
                 "--materials", materials, "--candidate", cand_path,
                 "--criteria", criteria, "--prior-review", prior_path,
                 "--finding-disposition", disp_path, "--json"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            facts = json.loads(proc.stdout.decode("utf-8"))
            self.assertTrue(facts["ready"], facts["problems"])
            self.assertTrue(facts["review_context_sha256"])
            self.assertEqual(facts["request_inputs"]["review_context_sha256"],
                             facts["review_context_sha256"])
            out = os.path.join(tmp, "out")
            reply = _reply(
                sha, verdict="pass",
                history=[{"id": "F60", "status": "resolved",
                          "basis": "当前材料证明修复"}])
            text = json.dumps(reply, ensure_ascii=False)
            seen: list = []
            real = SC.run_review

            def fake(material_text, **kwargs):
                kwargs["api_key"] = "test"
                kwargs["transport"] = _transport(text, seen)
                return real(material_text, **kwargs)

            SC.run_review = fake
            try:
                with contextlib.redirect_stdout(io.StringIO()) as out_buf:
                    with contextlib.redirect_stderr(io.StringIO()):
                        code = CS.main([
                            "review", "--materials", materials,
                            "--candidate", cand_path, "--criteria", criteria,
                            "--prior-review", prior_path,
                            "--finding-disposition", disp_path, "--out", out,
                            "--json"])
            finally:
                SC.run_review = real
            self.assertEqual(code, 0)
            record = json.loads(out_buf.getvalue())
            self.assertEqual(record["request_key"], facts["request_key"])
            self.assertEqual(record["review_context"]["sha256"],
                             facts["review_context_sha256"])
            self.assertTrue(record["ruling_valid"])
            body_text = json.dumps(seen[0], ensure_ascii=False)
            self.assertIn("上一轮评审上下文", body_text)
            self.assertIn("F60", body_text)
            self.assertIn("当前 diff 已修复", body_text)
            # 记录可离线复核。
            self.assertEqual(SC.record_problem(record), [])

    def test_disposition_without_prior_and_bad_prior_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = self._repo(tmp)
            cand_path = os.path.join(tmp, "candidate.json")
            with open(cand_path, "w", encoding="utf-8") as fh:
                json.dump(candidate, fh)
            materials = os.path.join(tmp, "materials.md")
            with open(materials, "w", encoding="utf-8") as fh:
                fh.write(REVIEW_MATERIALS)
            disp = os.path.join(tmp, "disp.json")
            with open(disp, "w", encoding="utf-8") as fh:
                json.dump([{"id": "F1", "status": "resolved",
                            "evidence": "x"}], fh)
            proc = subprocess.run(
                [sys.executable, "-B", CLI, "review", "--materials", materials,
                 "--candidate", cand_path, "--finding-disposition", disp,
                 "--out", os.path.join(tmp, "out")],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            bad_prior = os.path.join(tmp, "bad-prior.json")
            with open(bad_prior, "w", encoding="utf-8") as fh:
                json.dump({"mode": "CONSULT"}, fh)
            proc = subprocess.run(
                [sys.executable, "-B", CLI, "review", "--materials", materials,
                 "--candidate", cand_path, "--prior-review", bad_prior,
                 "--out", os.path.join(tmp, "out")],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn(b"cognition_prior_review_invalid", proc.stderr)


if __name__ == "__main__":
    unittest.main()
