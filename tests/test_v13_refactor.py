"""V13.0.0 架构重构回归：请求文本规范化、统一核验/消费、回退派生字段闭合、
提示词模型中性/上下文收敛与运行时全模块来源证据。"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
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
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import sol_call as SC  # noqa: E402
import copilot_provenance as PROV  # noqa: E402
import copilot_render as RENDER  # noqa: E402
import copilot_policy as POLICY  # noqa: E402
import candidate_identity as CI  # noqa: E402


CONSULT_REPLY = {"schema": "copilot-sol-consult/v2",
                 "assessment": "先修根因", "next_actions": ["做 A"]}


def _stub_transport(reply_obj: dict | None = None, model: str | None = None):
    text = json.dumps(reply_obj or CONSULT_REPLY, ensure_ascii=False)

    def transport(url, key, body, timeout):
        resolved = model or body.get("model")
        return {
            "id": "resp_test", "model": resolved,
            "reasoning": {
                "effort": (body.get("reasoning") or {}).get("effort"),
                "mode": "standard"},
            "status": "completed",
            "output": [{"type": "message", "status": "completed",
                        "content": [{"type": "output_text", "text": text}]}],
            "_http_status": 200,
        }
    return transport


def _consult(materials="材料", question="问题", **kwargs):
    kwargs.setdefault("api_key", "test")
    kwargs.setdefault("transport", _stub_transport())
    return SC.run_consult(materials, question=question, **kwargs)


def _fallback_consult(materials="材料", question="问题"):
    def transport(url, key, body, timeout):
        requested = body.get("model")
        actual = ("gpt-other" if requested == SC.DEFAULT_MODEL
                  else SC.FALLBACK_MODELS[0])
        return _stub_transport(model=actual)(url, key, body, timeout)
    return SC.run_consult(materials, question=question, api_key="test",
                          transport=transport)


class RequestTextCanonicalizationTests(unittest.TestCase):
    def test_context_outer_whitespace_is_canonical_on_run_and_verify(self):
        spaced = _consult(context="  背景  \n", question="  问题  ")
        canonical = _consult(context="背景", question="问题")
        self.assertEqual(spaced["context_text"], "背景")
        self.assertEqual(spaced["question_text"], "问题")
        self.assertEqual(spaced["request_key"], canonical["request_key"])
        stored = spaced["request_inputs"]
        self.assertEqual(
            stored["context_sha256"],
            hashlib.sha256("背景".encode("utf-8")).hexdigest())
        self.assertEqual(
            stored["question_sha256"],
            hashlib.sha256("问题".encode("utf-8")).hexdigest())
        self.assertEqual(SC.record_problem(spaced), [])

    def test_v13_record_rejects_raw_text_not_matching_fingerprint(self):
        record = _consult(context="背景")
        record["copilot_version"] = "13.0.0"
        self.assertEqual(SC.record_problem(record), [])
        tampered = dict(record)
        tampered["context_text"] = "  背景  "
        self.assertIn("request-text-mismatch", SC.record_problem(tampered))

    def test_historical_version_keeps_strip_compatibility(self):
        record = _consult(context="背景")
        record["copilot_version"] = "12.1.0"
        record["context_text"] = "  背景  "
        # 历史记录仅按当时 strip 口径重放；V13 新记录才要求逐字一致。
        problems = SC.record_problem(record)
        self.assertNotIn("request-text-mismatch", problems)
        self.assertEqual(problems, [])

    def test_cli_context_and_question_use_same_canonical_fingerprint(self):
        sys.path.insert(0, SCRIPTS)
        import copilot_sol as CLI
        original = SC.run_consult

        def wrapper(materials, **kwargs):
            kwargs["api_key"] = "test"
            kwargs["transport"] = _stub_transport()
            return original(materials, **kwargs)

        SC.run_consult = wrapper
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = os.path.join(tmp, "m.md")
                with open(materials, "w", encoding="utf-8") as fh:
                    fh.write("现场材料：已知事实。\n")
                out = os.path.join(tmp, "out")
                rc = CLI.main(["consult", "--materials", materials,
                               "--question", "  问题  ",
                               "--context", "  背景  ",
                               "--out", out])
                self.assertEqual(rc, 0)
                names = [n for n in os.listdir(out) if n.endswith(".json")]
                self.assertEqual(len(names), 1)
                with open(os.path.join(out, names[0]), encoding="utf-8") as fh:
                    record = json.load(fh)
                self.assertEqual(record["copilot_version"], "13.0.0")
                self.assertEqual(record["context_text"], "背景")
                self.assertEqual(record["question_text"], "问题")
                expected_key = SC.request_identity(
                    mode="CONSULT",
                    materials_sha256=record["materials_sha256"],
                    candidate_sha256="", model=SC.resolve_model(""),
                    images_sha256=SC.images_digest([]), context="背景",
                    question="问题", criteria=None, problem_type="",
                    feedback_sha256="",
                    reasoning_effort=SC.effort_for_model(SC.DEFAULT_MODEL),
                    feedback_binding_sha256="")
                self.assertEqual(record["request_key"], expected_key)
                self.assertEqual(SC.record_problem(record), [])
        finally:
            SC.run_consult = original


class UnifiedRecordUseTests(unittest.TestCase):
    def test_valid_consult_allowed_for_all_consult_purposes(self):
        record = _consult()
        for purpose in SC.CONSULT_USE_PURPOSES:
            decision = SC.decide_record_use(record, purpose)
            self.assertTrue(decision["allowed"], (purpose, decision))
            self.assertEqual(decision["problems"], [])

    def test_invalid_record_rejected_by_output_cache_and_parent(self):
        record = _consult()
        tampered = dict(record)
        tampered["reply_text"] = record["reply_text"].replace(
            "先修根因", "篡改结论")
        for purpose in SC.CONSULT_USE_PURPOSES:
            decision = SC.decide_record_use(tampered, purpose)
            self.assertFalse(decision["allowed"], purpose)
            self.assertTrue(decision["reasons"], purpose)
        with self.assertRaises(SC.CognitionError):
            SC.extract_prior_consult(tampered)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "tampered.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(tampered, fh)
            self.assertIsNone(RENDER.find_reusable(
                tmp, mode="CONSULT",
                materials_sha=record["materials_sha256"],
                candidate_sha="", model=SC.resolve_model(""),
                request_key=record["request_key"],
                images_sha=SC.images_digest([])))
            valid_path = os.path.join(tmp, "valid.json")
            with open(valid_path, "w", encoding="utf-8") as fh:
                json.dump(record, fh)
            hit = RENDER.find_reusable(
                tmp, mode="CONSULT",
                materials_sha=record["materials_sha256"],
                candidate_sha="", model=SC.resolve_model(""),
                request_key=record["request_key"],
                images_sha=SC.images_digest([]))
            self.assertIsNotNone(hit)
            self.assertEqual(hit["path"], valid_path)

    def test_context_internal_whitespace_is_preserved_verbatim(self):
        record = _consult(context="  第一行 \n 第二行  ", question="  问题  ")
        self.assertEqual(record["context_text"], "第一行 \n 第二行")
        self.assertEqual(SC.record_problem(record), [])
        prompt = SC.build_prompt(
            "材料", mode="CONSULT", question="问题",
            context=record["context_text"])
        self.assertIn("第一行 \n 第二行", prompt)

    def test_simultaneous_candidate_and_material_drift_reports_both(self):
        record = _consult()
        decision = SC.decide_record_use(
            record, "consult_output",
            candidate={"candidate_sha256": "f" * 64},
            materials="另一个现场材料")
        self.assertFalse(decision["allowed"])
        self.assertIn("candidate-changed", decision["problems"])
        self.assertIn("materials-changed", decision["problems"])
        self.assertTrue(any("候选" in str(item)
                            for item in decision["reasons"]))
        self.assertTrue(any("材料" in str(item)
                            for item in decision["reasons"]))

    def test_candidate_or_material_drift_keeps_diagnostic_on_consult_decision(self):
        record = _consult()
        candidate_drift = SC.decide_record_use(
            record, "consult_output",
            candidate={"candidate_sha256": "f" * 64})
        self.assertFalse(candidate_drift["allowed"])
        self.assertIn("candidate-changed", candidate_drift["problems"])
        self.assertTrue(any("候选" in str(item)
                            for item in candidate_drift["reasons"]))
        material_drift = SC.decide_record_use(
            record, "consult_output", materials="不同的现场材料")
        self.assertFalse(material_drift["allowed"])
        self.assertIn("materials-changed", material_drift["problems"])
        self.assertTrue(any("材料" in str(item)
                            for item in material_drift["reasons"]))
        # 记录自身有效性与现场可用性区分保留；无漂移的同一记录仍允许。
        self.assertTrue(SC.decide_record_use(record, "consult_output")["allowed"])
        self.assertIn("candidate-changed", SC.verify_record(
            record, candidate={"candidate_sha256": "f" * 64})["problems"])

    def test_parent_without_reply_text_is_rejected(self):
        record = _consult()
        broken = dict(record)
        broken.pop("reply_text", None)
        with self.assertRaises(SC.CognitionError):
            SC.extract_prior_consult(broken)


class FallbackDerivedFieldTests(unittest.TestCase):
    def _record(self):
        record = _fallback_consult()
        self.assertTrue(record["fallback_used"])
        self.assertEqual(record["fallback_tier"], 1)
        self.assertTrue(SC.decide_record_use(record, "consult_output")["allowed"])
        return record

    def test_tampering_derived_fields_is_rejected(self):
        record = self._record()
        mutations = {
            "tier-wrong": ("fallback_tier", 2),
            "tier-type": ("fallback_tier", "1"),
            "model-wrong": ("fallback_model", SC.FALLBACK_MODELS[1]),
            "count-wrong": ("attempts_count", 1),
            "order-wrong": ("model_attempt_order", [SC.DEFAULT_MODEL]),
            "configured-chain-wrong": (
                "configured_fallback_models", [SC.DEFAULT_MODEL]),
        }
        for name, (field, value) in mutations.items():
            bad = dict(record)
            bad[field] = value
            with self.subTest(name=name):
                self.assertTrue(SC.record_problem(bad), name)
                self.assertFalse(
                    SC.decide_record_use(bad, "consult_output")["allowed"])

    def test_attempt_row_field_type_and_effort_are_closed(self):
        record = self._record()
        rows = [dict(row) for row in record["attempts"]]
        rows[0]["reasoning_effort"] = "high"
        bad = dict(record)
        bad["attempts"] = rows
        self.assertTrue(SC.record_problem(bad))
        rows2 = [dict(row) for row in record["attempts"]]
        rows2[1].pop("model_resolved", None)
        bad2 = dict(record)
        bad2["attempts"] = rows2
        self.assertTrue(SC.record_problem(bad2))

    def test_unique_success_must_be_terminal_and_decision_matches_failure(self):
        record = self._record()
        rows = [dict(row) for row in record["attempts"]]
        self.assertIn("attempt-success-not-terminal",
                      POLICY.route_derived_problems(
                          record, SC.DEFAULT_MODEL, record["actual_model"],
                          True, rows + [dict(rows[1], ok=False,
                                             model=SC.FALLBACK_MODELS[1])]))
        forged = [dict(row) for row in rows]
        forged[0]["fallback_decision"] = dict(
            forged[0]["fallback_decision"],
            reason="allowed:client_timeout")
        self.assertIn("attempt-fallback-decision-reason-mismatch:1",
                      POLICY.route_derived_problems(
                          record, SC.DEFAULT_MODEL, record["actual_model"],
                          True, forged))
        denied = [dict(row) for row in rows]
        denied[0]["fallback_decision"] = {
            "allow": False, "reason": "denied:reply-quality-or-request"}
        self.assertIn("attempt-fallback-decision-invalid:1",
                      POLICY.route_derived_problems(
                          record, SC.DEFAULT_MODEL, record["actual_model"],
                          True, denied))


class PromptNeutralityAndSalienceTests(unittest.TestCase):
    def test_prompt_identity_is_model_neutral(self):
        self.assertNotIn("GPT-6.3 Astra", SC.CONSULT_INSTRUCTIONS)
        self.assertNotIn("GPT-6.3 Astra", SC.REVIEW_INSTRUCTIONS)
        self.assertIn("上游回显", SC.REVIEW_INSTRUCTIONS)
        self.assertIn("不得自述", SC.CONSULT_INSTRUCTIONS)
        self.assertNotIn('"schema": "copilot-sol-consult/v2"',
                         SC.CONSULT_INSTRUCTIONS)
        self.assertNotIn('"schema": "copilot-sol-final-review/v2"',
                         SC.REVIEW_INSTRUCTIONS)

    def test_latest_feedback_precedes_long_materials(self):
        prompt = SC.build_prompt(
            "长材料正文", mode="CONSULT", question="问题？",
            feedback="## 最新执行反馈\n事实 F1")
        self.assertLess(prompt.index("最新执行反馈"),
                        prompt.index("## 主代理整理的现场材料"))

    def test_prompt_keeps_output_contract_markers(self):
        consult = SC.build_prompt("材料", mode="CONSULT", question="问题？")
        self.assertIn("copilot-sol-consult/v2", consult)
        self.assertIn("证据", consult)
        review = SC.build_prompt(
            "材料", mode="REVIEW",
            candidate={"candidate_sha256": "a" * 64, "workspace": "/tmp"},
            criteria=[{"id": "C1", "text": "条件"}])
        self.assertIn("copilot-sol-final-review/v2", review)
        for marker in ("一次评审给全", "能力边界", "零工具", "逐字"):
            self.assertIn(marker, review)

    def test_consult_contract_declares_scalar_and_array_field_types(self):
        prompt = SC.build_prompt("材料", mode="CONSULT", question="根因为何？")
        contract = SC.consult_output_contract("general")
        for text in (prompt, contract):
            self.assertIn("字段类型", text)
            self.assertIn("`assessment`、`root_cause`、`recommendation` 必须是单个字符串",
                          text)
            self.assertIn("不得返回数组", text)
            self.assertIn("必须是字符串数组", text)
        self.assertIn("写入同一个", SC.CONSULT_INSTRUCTIONS)
        self.assertIn("`root_cause` 字符串", SC.CONSULT_INSTRUCTIONS)
        self.assertIn("不要拆成数组", SC.CONSULT_INSTRUCTIONS)
        self.assertIn("仅字符串数组字段可给空数组", contract)
        self.assertIn("标量字段提供时必须是单个字符串", contract)
        self.assertNotIn("可选字段（可省略或给空数组", contract)
        # 解析器仍严格拒绝数组（含空数组），不放宽可信性要求；合并为字符串则通过。
        reply = dict(CONSULT_REPLY)
        for bad in (["原因一", "原因二"], []):
            reply["root_cause"] = bad
            with self.assertRaises(SC.CognitionResponseError) as ctx:
                SC.normalize_consult(reply, problem_type="general")
            self.assertEqual(ctx.exception.code, "cognition_consult_field_invalid")
            self.assertIn("收到 list", str(ctx.exception))
            self.assertIn("多个原因请合并", str(ctx.exception))
        reply["assessment"] = ["结论"]
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_consult(reply, problem_type="general")
        self.assertIn("assessment 必须是字符串（收到 list）", str(ctx.exception))
        self.assertNotIn("多个原因", str(ctx.exception))
        reply["assessment"] = CONSULT_REPLY["assessment"]
        reply["root_cause"] = "1. 原因一（高）；2. 原因二（中）"
        parsed = SC.normalize_consult(reply, problem_type="general")
        self.assertEqual(parsed["root_cause"], "1. 原因一（高）；2. 原因二（中）")


class FailureEvidenceAuditTests(unittest.TestCase):
    """F2：合法失败证据核验与成功结果核验分流；失败结果永不可正式消费。"""

    def _write(self, exc, *, mode="CONSULT", model=SC.DEFAULT_MODEL,
               candidate=None, materials="材料", request_key="rk-failure"):
        import copilot_sol as CLImod
        with tempfile.TemporaryDirectory() as tmp:
            path = CLImod.write_failure(
                tmp, mode=mode, exc=exc, materials=materials,
                candidate=candidate, model=model, request_key=request_key)
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)

    def _denied_failure(self):
        def transport(url, key, body, timeout):
            raise SC.CognitionResponseError(
                "cognition_quality_rejected", "回复质量不满足，禁止回退")
        with self.assertRaises(SC.CognitionError) as ctx:
            SC.run_consult("材料", question="问题", api_key="test",
                           transport=transport)
        return self._write(ctx.exception)

    def _three_tier_failure(self):
        def transport(url, key, body, timeout):
            raise SC.CognitionTimeoutError(
                "cognition_timeout", "超时", error_class=SC.CLIENT_TIMEOUT)
        with mock.patch.dict(os.environ, {"COPILOT_SOL_FALLBACK": "on"}):
            with self.assertRaises(SC.CognitionError) as ctx:
                SC.run_consult("材料", question="问题", api_key="test",
                               transport=transport)
        return self._write(ctx.exception)

    def _pre_send_failure(self):
        def transport(url, key, body, timeout):
            raise AssertionError("发送前失败不应进入传输")
        with self.assertRaises(SC.CognitionError) as ctx:
            SC.run_consult("材料", api_key="test", transport=transport)
        return self._write(ctx.exception)

    def _review_post_response_failure(self):
        candidate = {"candidate_sha256": "a" * 64, "workspace": "/tmp"}
        criteria = [{"id": "A1", "text": "条件"}]
        reply = {
            "schema": SC.REVIEW_SCHEMA, "verdict": "pass",
            "summary": "全部满足", "candidate_sha256": "b" * 64,
            "scope": ["repo"],
            "criteria": [{"id": "A1", "status": "met", "evidence": "证据"}],
            "findings": [], "unverified": [], "residual_risks": [],
            "next_actions": [], "materials_reviewed": ["材料"],
        }
        text = json.dumps(reply, ensure_ascii=False)
        materials = ("## 1. 评审范围\n候选。\n## 评审问题\n是否满足？\n"
                     "## 2. 关键证据\nRan 1 test OK。\n"
                     "## 3. 未验证事项\n无\n## 4. 剩余风险\n无\n")

        def transport(url, key, body, timeout):
            return {
                "id": "resp_test", "model": body.get("model"),
                "reasoning": {
                    "effort": (body.get("reasoning") or {}).get("effort"),
                    "mode": "standard"},
                "status": "completed",
                "output": [{"type": "message", "status": "completed",
                            "content": [{"type": "output_text",
                                         "text": text}]}],
                "usage": {"input_tokens": 1, "output_tokens": 1,
                          "total_tokens": 2},
                "_http_status": 200,
            }
        with self.assertRaises(SC.CognitionError) as ctx:
            SC.run_review(materials, candidate=candidate, criteria=criteria,
                          api_key="test", transport=transport)
        return self._write(
            ctx.exception, mode="REVIEW", candidate=candidate,
            materials=materials)

    def test_representative_failures_are_valid_evidence_never_formal(self):
        records = {
            "primary-denied": self._denied_failure(),
            "three-tier-failed": self._three_tier_failure(),
            "pre-send": self._pre_send_failure(),
            "post-response-review": self._review_post_response_failure(),
        }
        formal_purposes = (
            *SC.CONSULT_USE_PURPOSES, *SC.REVIEW_USE_PURPOSES, "verify")
        for name, record in records.items():
            with self.subTest(name=name):
                self.assertFalse(record["ok"])
                audit = SC.verify_failure_record(record)
                self.assertTrue(audit["failure_evidence_valid"], audit)
                self.assertEqual(audit["problems"], [])
                self.assertTrue(
                    SC.decide_record_use(record, "failure_audit")["allowed"])
                for purpose in formal_purposes:
                    decision = SC.decide_record_use(record, purpose)
                    self.assertFalse(decision["allowed"], purpose)
                    self.assertTrue(decision["reasons"], purpose)
                self.assertTrue(SC.record_problem(record))
        denied = records["primary-denied"]
        self.assertEqual(len(denied["attempts"]), 1)
        self.assertFalse(
            denied["attempts"][0]["fallback_decision"]["allow"])
        self.assertEqual(denied["fallback_reason"],
                         "denied:reply-quality-or-request")
        three = records["three-tier-failed"]
        self.assertEqual(
            [row["model"] for row in three["attempts"]],
            [SC.DEFAULT_MODEL, *SC.FALLBACK_MODELS])
        self.assertTrue(all(row["ok"] is False for row in three["attempts"]))
        self.assertEqual(three["attempts_count"], 3)
        self.assertEqual(three["fallback_tier"], 2)
        self.assertEqual(three["fallback_reason"], "allowed:client_timeout")
        pre = records["pre-send"]
        self.assertEqual(pre["attempts"], [])
        self.assertEqual(pre["attempts_count"], 0)
        self.assertFalse(pre["fallback_used"])
        post = records["post-response-review"]
        self.assertEqual(len(post["attempts"]), 1)
        self.assertTrue(post["attempts"][0]["ok"])
        self.assertEqual(post["attempts"][0]["model_resolved"],
                         post["actual_model"])
        self.assertEqual(post["error"], "cognition_candidate_binding_mismatch")
        with self.assertRaises(SC.CognitionError):
            SC.extract_prior_consult(three)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "failure.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(three, fh)
            self.assertIsNone(RENDER.find_reusable(
                tmp, mode="CONSULT",
                materials_sha=three["materials_sha256"],
                candidate_sha="", model=three["requested_model"],
                request_key=three["request_key"],
                images_sha=SC.images_digest([])))

    def test_tampered_failure_chains_are_detected(self):
        record = self._three_tier_failure()
        self.assertTrue(SC.decide_record_use(record, "failure_audit")["allowed"])
        cases = {
            "model-order": lambda bad: bad["attempts"][1].__setitem__(
                "model", SC.LEGACY_PRIMARY_MODEL),
            "error-class": lambda bad: bad["attempts"][0].__setitem__(
                "error_class", SC.UPSTREAM_AUTH),
            "decision-reason": lambda bad: bad["attempts"][0][
                "fallback_decision"].__setitem__(
                    "reason", "allowed:upstream_server_error"),
            "record-reason": lambda bad: bad.__setitem__(
                "fallback_reason", "denied:reply-quality-or-request"),
            "record-error": lambda bad: bad.__setitem__(
                "error", "cognition_other_error"),
            "conclusion": lambda bad: bad.__setitem__("verdict", "pass"),
            "missing-chain": lambda bad: bad.pop(
                "configured_fallback_models", None),
            "response-flag": lambda bad: bad.__setitem__(
                "response_valid", True),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name):
                bad = copy.deepcopy(record)
                mutate(bad)
                self.assertTrue(SC.failure_evidence_problems(bad), name)
                self.assertFalse(
                    SC.decide_record_use(bad, "failure_audit")["allowed"])
        zero_success = POLICY.route_derived_problems(
            record, record["requested_model"], record["actual_model"],
            record["fallback_used"], record["attempts"])
        self.assertIn("route-success-count-invalid", zero_success)
        self.assertNotIn("attempt-failure-echo-invalid", zero_success)

    def test_verify_cli_audits_failure_record_without_calling_it_valid(self):
        import copilot_sol as CLImod
        record = self._denied_failure()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "failure.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(record, fh)
            import contextlib
            import io
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = CLImod.main(["verify", "--record", path])
        self.assertEqual(code, 9)
        result = json.loads(out.getvalue())
        self.assertFalse(result["valid"])
        self.assertTrue(result["failure_evidence_valid"])
        self.assertEqual(result["failure_problems"], [])
        self.assertIn("call-failed", result["problems"])


class NamedContractReviewTests(unittest.TestCase):
    """F7：命名合同 REVIEW 在成功返回后能写入合同身份并收敛 journal。"""

    def _run(self, criteria_arg, criteria_rows, custom_file=None):
        import copilot_sol as CLImod
        materials = ("## 1. 评审范围\n候选工作区。\n"
                     "## 评审问题\n本轮是否满足条件并应给出什么结论？\n"
                     "## 2. 关键证据\n测试通过；Ran 1 test OK。\n"
                     "## 3. 未验证事项\n无\n## 4. 剩余风险\n无\n")
        reply = {
            "schema": SC.REVIEW_SCHEMA, "verdict": "pass",
            "summary": "全部条件满足", "candidate_sha256": "",
            "scope": ["repo"],
            "criteria": [{"id": row["id"], "status": "met",
                          "evidence": "材料与测试"} for row in criteria_rows],
            "findings": [], "unverified": [], "residual_risks": [],
            "next_actions": [], "materials_reviewed": ["材料"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "repo")
            os.makedirs(root)
            for args in (["init", "-q"],
                         ["config", "user.email", "t@example.com"],
                         ["config", "user.name", "tester"]):
                subprocess.run(["git", "-C", root] + args, check=True,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
            with open(os.path.join(root, "a.txt"), "w",
                      encoding="utf-8") as fh:
                fh.write("v1\n")
            subprocess.run(["git", "-C", root, "add", "a.txt"], check=True,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
            subprocess.run(["git", "-C", root, "commit", "-q", "-m", "init"],
                           check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
            candidate = CI.capture(root)
            reply["candidate_sha256"] = candidate["candidate_sha256"]
            materials_path = os.path.join(tmp, "materials.md")
            with open(materials_path, "w", encoding="utf-8") as fh:
                fh.write(materials)
            candidate_path = os.path.join(tmp, "candidate.json")
            with open(candidate_path, "w", encoding="utf-8") as fh:
                json.dump(candidate, fh)
            arg_value = criteria_arg
            if custom_file is not None:
                arg_value = os.path.join(tmp, "criteria.json")
                with open(arg_value, "w", encoding="utf-8") as fh:
                    json.dump(custom_file, fh)
            out_dir = os.path.join(tmp, "out")
            original = SC.run_review

            def wrapper(review_materials, **kwargs):
                kwargs["api_key"] = "test"
                kwargs["transport"] = _stub_transport(reply)
                return original(review_materials, **kwargs)
            SC.run_review = wrapper
            try:
                code = CLImod.main([
                    "review", "--materials", materials_path,
                    "--candidate", candidate_path,
                    "--criteria", str(arg_value), "--out", out_dir,
                    "--name", "named-contract"])
            finally:
                SC.run_review = original
            self.assertEqual(code, 0)
            files = [name for name in os.listdir(out_dir)
                     if name.endswith(".json")]
            self.assertEqual(len(files), 1)
            with open(os.path.join(out_dir, files[0]),
                      encoding="utf-8") as fh:
                record = json.load(fh)
            with open(record["call_journal"]["path"],
                      encoding="utf-8") as fh:
                journal = json.load(fh)
            return record, journal

    def test_named_contract_persists_identity_and_completes_journal(self):
        rows = SC.release_criteria()
        record, journal = self._run("v113", rows)
        contract = SC.contract_by_name("v113")
        self.assertEqual(record["criteria_contract"]["mode"], "v113")
        self.assertEqual(record["criteria_contract"]["count"], 6)
        self.assertEqual(record["criteria_contract"]["ids"],
                         [row["id"] for row in rows])
        self.assertEqual(record["criteria_contract"]["criteria_sha256"],
                         SC.criteria_identity(rows))
        self.assertEqual(record["criteria_contract"]["contract_sha256"],
                         contract["sha256"])
        self.assertEqual(record["call_journal"]["status"], "completed")
        self.assertEqual(journal["status"], "completed")
        self.assertTrue(SC.verify_record(record)["review_ruling_valid"])

    def test_custom_criteria_file_has_no_named_contract_identity(self):
        rows = [{"id": "A1", "text": "自定义条件"}]
        record, journal = self._run("custom", rows, custom_file=rows)
        self.assertNotIn("criteria_contract", record)
        self.assertEqual(record["call_journal"]["status"], "completed")
        self.assertEqual(journal["status"], "completed")
        self.assertTrue(SC.verify_record(record)["review_ruling_valid"])


class RuntimeProvenanceModuleTests(unittest.TestCase):
    def test_manifest_covers_all_distributed_modules_and_is_stable(self):
        record = _consult()
        modules = record.get("runtime_modules")
        self.assertEqual(set(modules), set(PROV.DISTRIBUTION_SCRIPTS))
        self.assertEqual(record.get("runtime_manifest_schema"),
                         PROV.RUNTIME_MANIFEST_SCHEMA)
        self.assertEqual(record.get("runtime_modules_sha256"),
                         PROV.manifest_digest(modules))
        self.assertEqual(record.get("runtime_script"), "sol_call.py")
        self.assertEqual(modules["sol_call.py"],
                         record.get("runtime_script_sha256"))
        self.assertTrue(record.get("runtime_modules_stable"))
        self.assertTrue(record.get("runtime_module_origins_ok"))
        self.assertTrue(SC.runtime_snapshot_matches(
            SC.runtime_provenance()))
        record["copilot_version"] = "13.0.0"
        self.assertEqual(SC.record_problem(record), [])

    def test_tampered_or_missing_manifest_is_rejected_for_v13(self):
        record = _consult()
        record["copilot_version"] = "13.0.0"
        bad = dict(record)
        mods = dict(record["runtime_modules"])
        mods["sol_call.py"] = "0" * 64
        bad["runtime_modules"] = mods
        self.assertIn("runtime-modules-digest-mismatch",
                      SC.record_problem(bad))
        missing = dict(record)
        for key in ("runtime_modules", "runtime_modules_sha256",
                    "runtime_manifest_schema"):
            missing.pop(key, None)
        self.assertIn("runtime-modules-missing", SC.record_problem(missing))
        unstable = dict(record)
        unstable["runtime_modules_stable"] = False
        self.assertIn("runtime-manifest-unstable",
                      SC.record_problem(unstable))

    def test_v13_entry_must_belong_to_manifest_and_match_digest(self):
        record = _consult()
        record["copilot_version"] = "13.0.0"
        self.assertEqual(SC.record_problem(record), [])
        out_of_manifest = dict(record, runtime_script="evil.py")
        self.assertIn("runtime-entry-not-in-modules",
                      SC.record_problem(out_of_manifest))
        self.assertFalse(SC.decide_record_use(
            out_of_manifest, "consult_output")["allowed"])
        bad_digest = dict(record, runtime_script_sha256="0" * 64)
        self.assertIn("runtime-entry-sha-mismatch",
                      SC.record_problem(bad_digest))
        self.assertFalse(SC.decide_record_use(
            bad_digest, "consult_output")["allowed"])
        bad_name = dict(record, runtime_script="../sol_call.py")
        self.assertIn("runtime-script-name-invalid",
                      SC.record_problem(bad_name))
        missing_entry = dict(record)
        missing_entry.pop("runtime_script")
        self.assertIn("runtime-script-name-invalid",
                      SC.record_problem(missing_entry))
        snapshot = SC.runtime_provenance()
        self.assertFalse(SC.runtime_snapshot_matches(
            dict(snapshot, runtime_script="evil.py")))
        broken_modules = dict(snapshot["runtime_modules"])
        broken_modules.pop("sol_call.py")
        self.assertFalse(SC.runtime_snapshot_matches(
            dict(snapshot, runtime_modules=broken_modules)))

    def test_historical_record_without_manifest_remains_compatible(self):
        record = _consult()
        record["copilot_version"] = "12.1.0"
        for key in ("runtime_modules", "runtime_modules_sha256",
                    "runtime_manifest_schema", "runtime_modules_stable",
                    "runtime_module_origins_ok"):
            record.pop(key, None)
        self.assertEqual(SC.record_problem(record), [])


if __name__ == "__main__":
    unittest.main()
