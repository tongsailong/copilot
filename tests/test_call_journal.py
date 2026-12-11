"""调用日志（journal）：发送前登记、原文优先落盘、中断不盲重发。"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")

sys.path.insert(0, SCRIPTS)
import copilot_sol as CS  # noqa: E402
import sol_call as SC  # noqa: E402


def read_json(path: str) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def write_materials(tmp: str, text: str = "材料") -> str:
    path = os.path.join(tmp, "site.md")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


def consult_request_key(materials: str, question: str) -> str:
    return SC.request_identity(
        mode="CONSULT",
        materials_sha256=hashlib.sha256(materials.encode("utf-8")).hexdigest(),
        candidate_sha256="", model=SC.resolve_model(""),
        images_sha256=SC.images_digest([]), context="", question=question,
        criteria=None, problem_type="")


def seed_journal(out_dir: str, request_key: str, status: str,
                 *, raw_text: str = "", record_path: str = "") -> str:
    journal = CS.CallJournal(
        out_dir, request_key=request_key, mode="CONSULT",
        materials_sha256="m" * 64, candidate_sha256="",
        requested_model=SC.resolve_model(""),
        request_inputs={"mode": "CONSULT"}, problem_type="general")
    journal.state["status"] = status
    if raw_text:
        journal.state["raw"] = {"reply_text": raw_text,
                                "reply_sha256": hashlib.sha256(
                                    raw_text.encode("utf-8")).hexdigest()}
    if record_path:
        journal.state["record_path"] = record_path
    journal.save()
    return journal.path


class CallJournalStateTests(unittest.TestCase):
    def test_status_stays_in_flight_until_record_is_written(self):
        """HTTP 200 + 原文 ≠ 有效结论：只有解析并写入记录后才算 completed。"""
        with tempfile.TemporaryDirectory() as tmp:
            journal = CS.CallJournal(
                tmp, request_key="k" * 64, mode="CONSULT",
                materials_sha256="m" * 64, candidate_sha256="c" * 64,
                requested_model="gpt-6.2-sol",
                request_inputs={"mode": "CONSULT", "question_sha256": "q" * 64},
                problem_type="general")
            journal.save()
            self.assertEqual(journal.state["status"], CS.JOURNAL_PREPARED)
            stored = read_json(journal.path)
            self.assertEqual(stored["candidate_sha256"], "c" * 64)
            self.assertEqual(stored["request_inputs"]["question_sha256"], "q" * 64)
            self.assertIsNone(stored["raw"])

            journal.hook({"phase": "send", "model": "gpt-6.2-sol",
                          "request_sha256": "s" * 64, "mode": "CONSULT"})
            self.assertEqual(journal.state["status"], CS.JOURNAL_IN_FLIGHT)
            self.assertEqual(journal.state["attempts"], 1)

            raw = "{\"schema\": \"copilot-sol-consult/v1\"}"
            journal.hook({"phase": "raw", "reply_text": raw,
                          "reply_sha256": hashlib.sha256(
                              raw.encode("utf-8")).hexdigest(),
                          "response_id": "resp_1",
                          "model_resolved": "gpt-6.2-sol",
                          "http_status": 200, "reply_source": "upstream_text",
                          "usage": {"total_tokens": 12}})
            self.assertEqual(journal.state["status"], CS.JOURNAL_IN_FLIGHT,
                             "拿到原文还没解析，不能标成 completed")
            stored = read_json(journal.path)
            self.assertEqual(stored["raw"]["response_id"], "resp_1")
            self.assertEqual(stored["raw"]["reply_text"], raw)
            self.assertEqual(stored["raw"]["usage"], {"total_tokens": 12})

            journal.finish(CS.JOURNAL_COMPLETED, record_path="/tmp/r.json")
            stored = read_json(journal.path)
            self.assertEqual(stored["status"], CS.JOURNAL_COMPLETED)
            self.assertEqual(stored["record_path"], "/tmp/r.json")

    def test_journal_does_not_store_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = CS.CallJournal(
                tmp, request_key="k" * 64, mode="CONSULT",
                materials_sha256="m" * 64, candidate_sha256="",
                requested_model="gpt-6.2-sol",
                request_inputs={"mode": "CONSULT"}, problem_type="general")
            journal.hook({"phase": "send", "model": "gpt-6.2-sol",
                          "request_sha256": "s" * 64})
            with open(journal.path, encoding="utf-8") as handle:
                text = handle.read()
            self.assertNotIn("api_key", text)
            self.assertNotIn("Bearer", text)
            self.assertNotIn("sk-", text)


class UnresolvedCallGuardTests(unittest.TestCase):
    def setUp(self):
        self._original = SC.run_consult

    def tearDown(self):
        SC.run_consult = self._original

    def test_unresolved_journal_blocks_automatic_resend(self):
        """in_flight 未收敛时不得自动重发：先核实已有原文与记录。"""
        calls = []

        def forbidden(*args, **kwargs):
            calls.append(kwargs)
            raise AssertionError("未收敛调用不应自动重发")

        SC.run_consult = forbidden
        with tempfile.TemporaryDirectory() as tmp:
            materials = write_materials(tmp)
            out = os.path.join(tmp, "out")
            os.makedirs(out)
            key = consult_request_key("材料", "下一步？")
            seed_journal(out, key, CS.JOURNAL_IN_FLIGHT, raw_text="原文")
            code = CS.main(["consult", "--materials", materials,
                            "--question", "下一步？", "--out", out])
            self.assertEqual(code, 9)
            self.assertEqual(calls, [])
            stored = read_json(CS.journal_path(out, key))
            self.assertEqual(stored["status"], CS.JOURNAL_IN_FLIGHT)
            self.assertEqual(stored["raw"]["reply_text"], "原文",
                             "未收敛原文不能被重试覆盖或清空")

    def test_completed_journal_with_missing_record_blocks(self):
        SC.run_consult = lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("记录丢失时不应自动重发"))
        with tempfile.TemporaryDirectory() as tmp:
            materials = write_materials(tmp)
            out = os.path.join(tmp, "out")
            os.makedirs(out)
            key = consult_request_key("材料", "下一步？")
            seed_journal(out, key, CS.JOURNAL_COMPLETED,
                         record_path=os.path.join(out, "gone.json"))
            code = CS.main(["consult", "--materials", materials,
                            "--question", "下一步？", "--out", out])
            self.assertEqual(code, 9)

    def test_force_retry_archives_prior_journal(self):
        """显式 --force --reason 可以重试，但旧 journal 必须原样留档。"""
        record = {
            "mode": "CONSULT", "schema": SC.CONSULT_SCHEMA,
            "requested_model": "gpt-6.2-sol", "actual_model": "gpt-6.2-sol",
            "fallback_used": False, "attempts_count": 1, "latency_ms": 1,
            "materials_sha256": "m" * 64, "reply_text": "{}",
            "reply_sha256": hashlib.sha256(b"{}").hexdigest(),
            "problem_type": "general", "judgment": "先修 A",
            "next_steps": ["修 A"], "identity_valid": True,
        }

        def fake(materials, **kwargs):
            hook = kwargs.get("journal_hook")
            if hook:
                hook({"phase": "send", "model": "gpt-6.2-sol",
                      "request_sha256": "s" * 64, "mode": "CONSULT"})
                hook({"phase": "raw", "reply_text": "{}",
                      "reply_sha256": hashlib.sha256(b"{}").hexdigest(),
                      "response_id": "resp_2",
                      "model_resolved": "gpt-6.2-sol", "http_status": 200,
                      "reply_source": "upstream_text"})
            return dict(record)

        SC.run_consult = fake
        with tempfile.TemporaryDirectory() as tmp:
            materials = write_materials(tmp)
            out = os.path.join(tmp, "out")
            os.makedirs(out)
            key = consult_request_key("材料", "下一步？")
            journal_file = seed_journal(out, key, CS.JOURNAL_IN_FLIGHT,
                                        raw_text="旧原文")
            code = CS.main(["consult", "--materials", materials,
                            "--question", "下一步？", "--out", out,
                            "--force", "--reason", "上次进程被中断，确认无有效记录"])
            self.assertEqual(code, 0)
            archived = [name for name in os.listdir(
                os.path.join(out, "journal")) if name.startswith(key[:32])
                and name != os.path.basename(journal_file)]
            self.assertTrue(archived, "旧 journal 应被移走留档")
            current = read_json(journal_file)
            self.assertEqual(current["status"], CS.JOURNAL_COMPLETED)
            self.assertTrue(current["record_path"])

    def test_failure_after_raw_keeps_raw_and_marks_invalid(self):
        """解析/校验失败不销毁已收到的原文：journal 标 invalid 并保留原文。"""
        raw = "{\"schema\": \"copilot-sol-consult/v1\", \"judgment\": \"x\"}"

        def fake(materials, **kwargs):
            hook = kwargs["journal_hook"]
            hook({"phase": "send", "model": "gpt-6.2-sol",
                  "request_sha256": "s" * 64, "mode": "CONSULT"})
            hook({"phase": "raw", "reply_text": raw,
                  "reply_sha256": hashlib.sha256(
                      raw.encode("utf-8")).hexdigest(),
                  "response_id": "resp_3", "model_resolved": "gpt-6.2-sol",
                  "http_status": 200, "reply_source": "upstream_text"})
            exc = SC.CognitionResponseError(
                "cognition_consult_incomplete", "缺少 next_steps")
            exc.request_attempted = True
            raise exc

        SC.run_consult = fake
        with tempfile.TemporaryDirectory() as tmp:
            materials = write_materials(tmp)
            out = os.path.join(tmp, "out")
            os.makedirs(out)
            code = CS.main(["consult", "--materials", materials,
                            "--question", "下一步？", "--out", out])
            self.assertNotEqual(code, 0)
            key = consult_request_key("材料", "下一步？")
            stored = read_json(CS.journal_path(out, key))
            self.assertEqual(stored["status"], CS.JOURNAL_INVALID)
            self.assertEqual(stored["raw"]["reply_text"], raw)
            self.assertTrue(stored["record_path"].endswith(".json"))

    def test_interrupted_call_marks_indeterminate_and_blocks_retry(self):
        """进程被中断时无法判定上游是否已处理：标 indeterminate 并保留已有原文。"""
        calls = []

        def interrupted(materials, **kwargs):
            hook = kwargs["journal_hook"]
            hook({"phase": "send", "model": "gpt-6.2-sol",
                  "request_sha256": "s" * 64, "mode": "CONSULT"})
            hook({"phase": "raw", "reply_text": "已收到的半截原文",
                  "reply_sha256": hashlib.sha256(
                      "已收到的半截原文".encode("utf-8")).hexdigest(),
                  "response_id": "resp_x", "http_status": 200,
                  "reply_source": "upstream_text"})
            raise KeyboardInterrupt

        SC.run_consult = interrupted
        with tempfile.TemporaryDirectory() as tmp:
            materials = write_materials(tmp)
            out = os.path.join(tmp, "out")
            os.makedirs(out)
            with self.assertRaises(KeyboardInterrupt):
                CS.main(["consult", "--materials", materials,
                         "--question", "下一步？", "--out", out])
            key = consult_request_key("材料", "下一步？")
            stored = read_json(CS.journal_path(out, key))
            self.assertEqual(stored["status"], CS.JOURNAL_INDETERMINATE)
            self.assertEqual(stored["raw"]["reply_text"], "已收到的半截原文")
            self.assertIsNotNone(CS.unresolved_call(out, key))

            def forbidden(*args, **kwargs):
                calls.append(kwargs)
                raise AssertionError("indeterminate 调用不应自动重发")

            SC.run_consult = forbidden
            code = CS.main(["consult", "--materials", materials,
                            "--question", "下一步？", "--out", out])
            self.assertEqual(code, 9)
            self.assertEqual(calls, [])

    def test_retry_preserves_invalid_journal_raw(self):
        """invalid/not_sent 允许重试，但旧日志里的原文不能被新日志覆盖。"""
        with tempfile.TemporaryDirectory() as tmp:
            first = CS.CallJournal(
                tmp, request_key="k" * 64, mode="CONSULT",
                materials_sha256="m" * 64, candidate_sha256="",
                requested_model="gpt-6.2-sol",
                request_inputs={"mode": "CONSULT"}, problem_type="general")
            first.state["status"] = CS.JOURNAL_INVALID
            first.state["raw"] = {"reply_text": "上一轮原文",
                                  "reply_sha256": "r" * 64}
            first.save()
            second = CS.CallJournal(
                tmp, request_key="k" * 64, mode="CONSULT",
                materials_sha256="m" * 64, candidate_sha256="",
                requested_model="gpt-6.2-sol",
                request_inputs={"mode": "CONSULT"}, problem_type="general")
            second.save()
            names = os.listdir(os.path.join(tmp, "journal"))
            archived = [name for name in names
                        if name != os.path.basename(second.path)]
            self.assertEqual(len(archived), 1, names)
            kept = read_json(os.path.join(tmp, "journal", archived[0]))
            self.assertEqual(kept["status"], CS.JOURNAL_INVALID)
            self.assertEqual(kept["raw"]["reply_text"], "上一轮原文")

    def test_not_sent_failure_does_not_block_retry(self):
        """发送前失败（未发出）标记 not_sent，下一次同样请求可以正常发出。"""
        def fake(materials, **kwargs):
            exc = SC.CognitionUsageError("cognition_question_missing", "缺问题")
            raise exc

        SC.run_consult = fake
        with tempfile.TemporaryDirectory() as tmp:
            materials = write_materials(tmp)
            out = os.path.join(tmp, "out")
            os.makedirs(out)
            code = CS.main(["consult", "--materials", materials,
                            "--question", "下一步？", "--out", out])
            self.assertNotEqual(code, 0)
            key = consult_request_key("材料", "下一步？")
            stored = read_json(CS.journal_path(out, key))
            self.assertEqual(stored["status"], CS.JOURNAL_NOT_SENT)
            self.assertIsNone(CS.unresolved_call(out, key))


if __name__ == "__main__":
    unittest.main()
