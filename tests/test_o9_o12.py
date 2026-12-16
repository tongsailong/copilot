"""O9–O12：视觉证据边界、运行来源、分层统计与认知价值证据链。"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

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

import sol_call as SC  # noqa: E402
import copilot_sol as CS  # noqa: E402
import task_metrics as TM  # noqa: E402

PNG_1X1 = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
           b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00"
           b"\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82")

CONSULT_OK = {
    "schema": "copilot-sol-consult/v1",
    "judgment": "先看结论",
    "next_steps": ["核对原图"],
}


def _response(text: str) -> dict:
    return {
        "id": "resp_test",
        "model": SC.DEFAULT_MODEL,
        "reasoning": {"effort": "medium", "mode": "standard"},
        "status": "completed",
        "output": [{"type": "message", "status": "completed",
                    "content": [{"type": "output_text", "text": text}]}],
        "usage": {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30},
        "_http_status": 200,
    }


def _transport(text: str):
    def _call(url, key, body, timeout):
        return _response(text)
    return _call


def _sha_file(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _write(path: str, content: str) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)
    return path


class O9VisualBoundaryTests(unittest.TestCase):
    def test_four_layers_are_distinct_and_never_upgraded(self):
        with tempfile.TemporaryDirectory() as tmp:
            image_path = os.path.join(tmp, "home.png")
            with open(image_path, "wb") as fh:
                fh.write(PNG_1X1)
            images = SC.load_images([image_path], labels=["首页-正常状态"])
            intent = SC.visual_intent("请评审这个页面截图的布局问题", "")
            facts = SC.visual_review_facts(intent, images)
            boundaries = facts["boundaries"]
            self.assertEqual(boundaries["schema"], SC.VISUAL_BOUNDARIES_SCHEMA)
            self.assertEqual(boundaries["image_integrity"]["status"], "verified")
            self.assertEqual(boundaries["image_delivery"]["status"], "not_observed")
            self.assertEqual(boundaries["visual_understanding"]["status"],
                             "NOT VERIFIED")
            self.assertFalse(boundaries["visual_understanding"]["verified"])
            self.assertEqual(boundaries["product_acceptance"]["status"],
                             "NOT EVALUATED")
            # 输出规则把图号/观察与推断/NOT VERIFIED/四层边界送进模型输入。
            prompt_text = "\n".join(SC.image_manifest_lines(images))
            for needle in ("图1", "首页-正常状态", "可观察", "推断",
                           "NOT VERIFIED", "PRODUCT ACCEPTANCE",
                           "IMAGE INTEGRITY", "IMAGE DELIVERY",
                           "VISUAL UNDERSTANDING"):
                self.assertIn(needle, prompt_text)
            # 正常带图 CONSULT 不因新字段改变传输与解析。
            result = SC.run_consult(
                "材料", question="画面哪里有问题？", api_key="test",
                images=images, transport=_transport(json.dumps(CONSULT_OK)))
            self.assertTrue(result["ok"])
            self.assertTrue(result["image_delivery"]["payload_attached"]["verified"])
            result_boundaries = result["visual_evidence_boundaries"]
            self.assertEqual(result_boundaries["image_delivery"]["status"],
                             "upstream_accepted")
            self.assertFalse(result_boundaries["visual_understanding"]["verified"])
            self.assertEqual(result_boundaries["product_acceptance"]["status"],
                             "NOT EVALUATED")


class O10RuntimeProvenanceTests(unittest.TestCase):
    def test_sha_tracks_actual_script_and_never_stores_absolute_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            one = _write(os.path.join(tmp, "a", "copilot_sol.py"), "print(1)\n")
            two = _write(os.path.join(tmp, "b", "copilot_sol.py"), "print(2)\n")
            first = SC.runtime_provenance(one)
            second = SC.runtime_provenance(two)
            self.assertEqual(first["runtime_source"], "test_fixture")
            self.assertEqual(
                first["runtime_script_sha256"],
                hashlib.sha256(b"print(1)\n").hexdigest())
            self.assertNotEqual(first["runtime_script_sha256"],
                                second["runtime_script_sha256"])
            self.assertEqual(first["runtime_script"], "copilot_sol.py")
            self.assertNotIn(tmp, json.dumps(first, ensure_ascii=False))

    def test_installed_runtime_category_and_record_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            installed = _write(
                os.path.join(tmp, ".zcode", "skills", "copilot", "scripts",
                             "copilot_sol.py"), "print(1)\n")
            facts = SC.runtime_provenance(installed)
            self.assertEqual(facts["runtime_source"], "installed_runtime")
        result = SC.run_consult(
            "材料", question="怎么排查？", api_key="test",
            transport=_transport(json.dumps(CONSULT_OK)))
        self.assertEqual(result["runtime_source"], "test_fixture")
        self.assertEqual(
            result["runtime_script_sha256"],
            _sha_file(SC.__file__))
        self.assertNotIn("runtime", " ".join(
            item for item in SC.record_problem(result) if item.startswith(
                "runtime-")))
        broken = dict(result)
        broken["runtime_script_sha256"] = "not-a-sha"
        problems = SC.record_problem(broken)
        self.assertIn("runtime-script-sha256-invalid", problems)

    def test_cli_failure_and_success_records_carry_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            exc = SC.CognitionUsageError("cognition_question_missing", "缺问题")
            path = CS.write_failure(
                tmp, mode="CONSULT", exc=exc, materials="材料", candidate=None,
                model=SC.DEFAULT_MODEL)
            with open(path, encoding="utf-8") as fh:
                record = json.load(fh)
            self.assertEqual(record["runtime_source"], "test_fixture")
            self.assertEqual(
                record["runtime_script_sha256"],
                _sha_file(CS.__file__))
            self.assertNotIn(os.path.abspath(tmp), json.dumps(record))
            success_path, _md = CS.write_record(
                tmp, {"mode": "CONSULT", "ok": True, "reply_text": "{}"},)
            with open(success_path, encoding="utf-8") as fh:
                success = json.load(fh)
            self.assertEqual(success["runtime_source"], "test_fixture")
            self.assertEqual(
                success["runtime_script_sha256"],
                _sha_file(CS.__file__))

    def test_historical_record_without_provenance_remains_compatible(self):
        result = SC.run_consult(
            "材料", question="怎么排查？", api_key="test",
            transport=_transport(json.dumps(CONSULT_OK)))
        historical = {key: value for key, value in result.items()
                      if key not in ("runtime_source", "runtime_script_sha256",
                                     "runtime_script")}
        self.assertFalse(any(item.startswith("runtime-")
                             for item in SC.record_problem(historical)))


def _record_consult(key: str, trace_uuid: str, *, ok: bool = True,
                    attempts: list | None = None, tokens: int = 100,
                    latency: int = 10) -> dict:
    return {
        "schema": "copilot-sol-consult/v2",
        "mode": "CONSULT",
        "ok": ok,
        "reply_text": "{}",
        "request_key": key,
        "completed_at": "2026-12-13T10:00:00+08:00",
        "request_attempted": True,
        "trace_id": f"20261213T020000Z-trace-{trace_uuid}",
        "requested_model": SC.DEFAULT_MODEL,
        "actual_model": SC.DEFAULT_MODEL,
        "fallback_used": False,
        "identity_valid": True,
        "response_valid": True,
        "attempts": attempts if attempts is not None else [{
            "model": SC.DEFAULT_MODEL, "ok": True,
            "request_attempted": True, "send_observed": "response_received",
            "latency_ms": latency}],
        "usage": {"input_tokens": tokens // 2, "output_tokens": tokens // 2,
                  "total_tokens": tokens},
        "latency_ms": latency,
    }


def _record_review(key: str, *, valid: bool = True,
                   attempts: list | None = None) -> dict:
    base = _record_consult(key, "00000000-0000-0000-0000-000000000000",
                           attempts=attempts or [{
                               "model": SC.DEFAULT_MODEL, "ok": True,
                               "request_attempted": True,
                               "send_observed": "response_received",
                               "latency_ms": 10}],
                           tokens=200, latency=10)
    base.update({
        "schema": "copilot-sol-final-review/v2",
        "mode": "REVIEW",
        "verdict": "partial",
        "ruling_valid": valid,
        "requested_model": SC.DEFAULT_MODEL,
        "actual_model": SC.DEFAULT_MODEL,
    })
    return base


class O11UsageAccountingTests(unittest.TestCase):
    def _fixture(self, tmp: str) -> dict:
        formal = os.path.join(tmp, "formal")
        nonformal = os.path.join(tmp, "nonformal")
        uuids = [f"00000000-0000-0000-0000-{i:012d}" for i in range(1, 10)]
        # 重复副本（同 request_key/同内容）必须折叠为一条。
        rec_a = _record_consult("k1", uuids[0], tokens=100, latency=10)
        _write(os.path.join(formal, "a.json"), json.dumps(rec_a, ensure_ascii=False))
        _write(os.path.join(formal, "a-copy.json"),
               json.dumps(rec_a, ensure_ascii=False))
        # REVIEW：主模型尝试失败 + fallback 成功，有效裁定属于实际模型 sol。
        rec_b = _record_review("k2", valid=True, attempts=[
            {"model": SC.DEFAULT_MODEL, "ok": False,
             "request_attempted": True, "send_observed": "response_received",
             "latency_ms": 50},
            {"model": SC.LEGACY_PRIMARY_MODEL, "ok": True,
             "request_attempted": True, "send_observed": "response_received",
             "latency_ms": 100,
             "trace_id": f"trace-{uuids[1]}"},
        ])
        rec_b["requested_model"] = SC.DEFAULT_MODEL
        rec_b["actual_model"] = SC.LEGACY_PRIMARY_MODEL
        rec_b["fallback_used"] = True
        rec_b["identity_valid"] = True
        rec_b["response_valid"] = True
        _write(os.path.join(formal, "b.json"), json.dumps(rec_b, ensure_ascii=False))
        # 发送前拒绝：不是 HTTP、不是裁定。
        rec_c = _record_review("k3", valid=False, attempts=[{
            "model": SC.DEFAULT_MODEL, "ok": False,
            "request_attempted": False, "send_observed": "not_attempted"}])
        rec_c["ok"] = False
        rec_c["request_attempted"] = False
        rec_c["usage"] = {}
        rec_c["latency_ms"] = None
        rec_c["completed_at"] = "2026-12-14T10:00:00+08:00"
        _write(os.path.join(formal, "c.json"), json.dumps(rec_c, ensure_ascii=False))
        # 非正式验证记录单独成层。
        val = _record_consult("kv", uuids[2], tokens=50, latency=7)
        _write(os.path.join(nonformal, "val.json"),
               json.dumps(val, ensure_ascii=False))
        task_map = _write(os.path.join(tmp, "task-map.json"), json.dumps({
            "k1": "task-A", "k2": "task-A", "k3": "task-B"},
            ensure_ascii=False))
        db = os.path.join(tmp, "usage.db")
        conn = sqlite3.connect(db)
        conn.execute("create table usage_events ("
                     "timestamp text, model text, reasoning_effort text, "
                     "endpoint text, request_id text, failed integer, "
                     "total_tokens integer)")
        rows = []
        # 模拟历史 184 条 /responses（含 9 failed）与 142 条 /chat/completions。
        for index in range(184):
            rid = (uuids[index] if index < 3
                   else f"11111111-1111-1111-1111-{index:012d}")
            rows.append(("2026-12-13T10:00:00+08:00", "gpt-6.3-astra",
                         "high", "POST /v1/responses", rid,
                         1 if index >= 175 else 0, 100))
        for index in range(142):
            rows.append(("2026-12-13T11:00:00+08:00", "gpt-6.3-astra",
                         "medium", "POST /v1/chat/completions",
                         f"22222222-2222-2222-2222-{index:012d}", 0, 1))
        conn.executemany("insert into usage_events values (?,?,?,?,?,?,?)", rows)
        conn.commit()
        conn.close()
        return {"formal": formal, "nonformal": nonformal,
                "task_map": task_map, "db": db}

    def test_layered_counts_dedup_and_184_142_326_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = self._fixture(tmp)
            report = TM.build_call_report(
                records=[fx["formal"]], nonformal_records=[fx["nonformal"]],
                task_map_path=fx["task_map"], cpa_db=fx["db"],
                since="2026-12-12T00:00:00+08:00",
                until="2026-12-16T00:00:00+08:00")
            m = report["metrics"]
            self.assertEqual(m["task_groups"]["value"], 2)
            self.assertEqual(m["canonical_records"]["value"], 3)
            self.assertEqual(m["call_commands"]["value"], 3)
            self.assertEqual(m["actual_sent"]["value"], 2)
            self.assertEqual(m["http_requests"]["value"], 3)
            self.assertEqual(m["successful_responses"]["value"], 2)
            self.assertEqual(m["valid_cognitive_rulings"]["value"], 1)
            self.assertEqual(m["nonformal_records"]["value"], 1)
            self.assertEqual(m["retries_and_fallbacks"]["value"], {
                "http_retries": 0, "fallback_records": 1,
                "fallback_attempts": 1, "fallback_success_records": 1})
            self.assertEqual(m["tokens_total"]["value"], 300)
            self.assertEqual(m["latency_ms_total"]["value"], 160)
            for item in m.values():
                for key in ("object", "denominator", "source", "dedup",
                            "relation"):
                    self.assertTrue(str(item[key]).strip())
            formal = report["formal"]
            self.assertEqual(formal["duplicate_copies"], 1)
            self.assertEqual(formal["valid_rulings_by_actual_model"],
                             {SC.LEGACY_PRIMARY_MODEL: 1})
            self.assertEqual(formal["successful_by_actual_model"],
                             {SC.DEFAULT_MODEL: 1, SC.LEGACY_PRIMARY_MODEL: 1})
            self.assertEqual(formal["fallback_success_records"], 1)
            cpa = report["cpa_reconciliation"]
            self.assertEqual(cpa["responses_endpoint"]["count"], 184)
            self.assertEqual(cpa["responses_endpoint"]["failed"], 9)
            self.assertEqual(cpa["chat_completions_endpoint"]["count"], 142)
            self.assertEqual(
                cpa["chat_completions_endpoint"]["classification"],
                "non_copilot_auxiliary_traffic")
            self.assertEqual(cpa["related_http_traffic_total"]["value"], 326)
            # rec_a + rec_b fallback + val 均能通过 trace id 关联 /responses。
            self.assertEqual(cpa["record_linked"]["formal_responses"], 2)
            self.assertEqual(cpa["record_linked"]["nonformal_responses"], 1)
            self.assertEqual(cpa["unlinked_responses"]["count"], 181)

    def test_cli_usage_mode_is_read_only_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = _record_consult("k1", "00000000-0000-0000-0000-000000000001")
            _write(os.path.join(tmp, "rec.json"), json.dumps(rec))
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = TM.main(["--copilot-usage", "--records", tmp, "--json"])
            self.assertEqual(code, 0)
            report = json.loads(buffer.getvalue())
            self.assertEqual(report["schema"], TM.CALL_SCHEMA)


class O12ValueTraceTests(unittest.TestCase):
    def _check(self, disposition: list[dict]) -> tuple[list[str], dict]:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(os.path.join(tmp, "disp.json"),
                          json.dumps(disposition, ensure_ascii=False))
            return CS._preflight_self_sufficiency(
                "## 评审问题\n是否改变当前判断？\n", candidate=None,
                candidate_sha="", prior_review_path="",
                disposition_path=path, force=False, reason="")

    def test_legacy_disposition_stays_compatible(self):
        problems, facts = self._check([
            {"id": "F1", "status": "resolved", "evidence": "新日志"}])
        self.assertFalse(any(item.startswith("value-trace:")
                             for item in problems))
        self.assertEqual(facts["value_trace"], [])

    def test_structured_trace_requires_actual_verification_and_reason(self):
        bad, _ = self._check([{
            "id": "F1", "status": "resolved", "evidence": "说明",
            "decision": "ADOPTED", "reason": "采纳"}])
        self.assertTrue(any("change_evidence" in item for item in bad))
        self.assertTrue(any("实际验证通过" in item for item in bad))
        rejected, _ = self._check([{
            "id": "F1", "status": "open", "evidence": "说明",
            "decision": "REJECTED", "new_evidence": "新证据"}])
        self.assertTrue(any("拒绝建议必须保留理由" in item
                            for item in rejected))
        passed, _ = self._check([{
            "id": "F1", "status": "resolved", "evidence": "说明",
            "decision": "ADOPTED", "reason": "修复根因",
            "change_evidence": "diff/commit X 修改了条款",
            "verification_status": "passed",
            "verification_evidence": "Ran 1 tests OK",
            "problem_resolved": "resolved"}])
        self.assertFalse(any(item.startswith("value-trace:")
                             for item in passed))
        _, facts = self._check([{
            "id": "F1", "status": "resolved", "evidence": "说明",
            "decision": "MODIFIED", "reason": "调整实现",
            "change_evidence": "patch.md",
            "verification_status": "passed",
            "verification_evidence": "pytest 1 passed"}])
        self.assertEqual(facts["value_trace"][0]["decision"], "MODIFIED")


if __name__ == "__main__":
    unittest.main()
