"""调用日志（journal）：发送前登记、原文优先落盘、中断不盲重发。"""
from __future__ import annotations

import errno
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
        criteria=None, problem_type="",
        reasoning_effort=SC.effort_for_model(SC.resolve_model("")))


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


class TransportStatusLabelTests(unittest.TestCase):
    """C1：用户可见标签只陈述已核实事实，不暗示未知的发送结果。"""

    def test_labels_do_not_claim_request_was_sent(self):
        labels = CS.JOURNAL_STATUS_LABELS
        for status in (CS.JOURNAL_IN_FLIGHT, CS.JOURNAL_RESPONSE_LOST):
            text = labels[status]
            self.assertNotIn("已发出", text, status)
            self.assertNotIn("确认发出", text, status)
            self.assertIn("发送结果未知", text, status)
        self.assertIn("未进入传输", labels[CS.JOURNAL_NOT_SENT])
        self.assertIn("尚未进入传输", labels[CS.JOURNAL_PREPARED])
        self.assertIn("已解析并写入记录", labels[CS.JOURNAL_COMPLETED])
        self.assertIn("收到原文", labels[CS.JOURNAL_INVALID])

    def test_render_unresolved_call_does_not_infer_delivery(self):
        for status in (CS.JOURNAL_IN_FLIGHT, CS.JOURNAL_RESPONSE_LOST,
                       CS.JOURNAL_INDETERMINATE):
            text = CS.render_unresolved_call({"status": status,
                                              "raw": {"reply_text": "x"}},
                                             "/tmp/j.json")
            self.assertIn("未自动重发", text)
            self.assertNotIn("已发出", text)
            self.assertNotIn("确认发出", text)
        text = CS.render_unresolved_call({"status": CS.JOURNAL_IN_FLIGHT},
                                         "/tmp/j.json")
        self.assertIn("发送结果未知", text)

    def test_consult_state_derives_from_transport_facts(self):
        # 进入传输但无响应：发送结果未知，不是“已发送”。
        self.assertEqual(CS._consult_state("failed", True, False),
                         "send_unknown")
        self.assertEqual(CS._consult_state("failed", True, None),
                         "send_unknown")
        # 确认未进入传输：failed_before_send。
        self.assertEqual(CS._consult_state("failed", False, None),
                         "failed_before_send")
        # 已收到回复（含身份不符被拒绝）才是 responded。
        self.assertEqual(CS._consult_state("invalid_identity", True, True),
                         "responded")
        self.assertEqual(CS._consult_state("ok", True, True), "succeeded")

    def test_docs_match_label_semantics(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for rel in ("SKILL.md", "references/runtime.md"):
            with open(os.path.join(root, rel), encoding="utf-8") as fh:
                text = fh.read()
            self.assertNotIn("已发出、尚未拿到", text, rel)
            self.assertNotIn("确认发出但没有", text, rel)
            self.assertNotIn("发送时转 `in_flight`", text, rel)
        with open(os.path.join(root, "references/runtime.md"),
                  encoding="utf-8") as fh:
            runtime = fh.read()
        self.assertIn("人读标签与机器状态一一对应", runtime)
        self.assertIn("不证明请求已经写出", runtime)


class JournalReadMatrixTests(unittest.TestCase):
    """V11.11.6 C3/C4：不存在与损坏/不可读/归属不明必须可区分且失败关闭。"""

    def _journal(self, tmp: str, key: str) -> str:
        return CS.journal_path(tmp, key)

    def _write(self, path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def test_absent_is_the_only_non_blocking_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = "a" * 64
            self.assertEqual(CS.inspect_journal(tmp, key)[0], "absent")
            self.assertIsNone(CS.unresolved_call(tmp, key))

    def test_truncated_and_malformed_journals_are_broken(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = "b" * 64
            path = self._journal(tmp, key)
            for text in ('{"schema": "copilot-sol-call-journal/v1"',
                         "not json", ""):
                self._write(path, text)
                state, data, reason = CS.inspect_journal(tmp, key)
                self.assertEqual(state, "broken", text)
                self.assertIsNone(data)
                self.assertEqual(reason, "invalid-json", text)
                prior = CS.unresolved_call(tmp, key)
                self.assertIsNotNone(prior)
                self.assertTrue(prior.get("broken"))
                rendered = CS.render_unresolved_call(prior, path)
                self.assertIn("未自动重发", rendered)
                self.assertIn("invalid-json", rendered)

    def test_non_mapping_unknown_schema_and_unknown_status_are_broken(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = "c" * 64
            path = self._journal(tmp, key)
            cases = {
                "[]": "not-a-mapping",
                '{"schema": "other/v9", "status": "completed"}':
                    "unknown-schema:other/v9",
                '{"schema": "%s", "status": "weird"}'
                % CS.CALL_JOURNAL_SCHEMA: "unknown-status:weird",
                '{"schema": "%s"}' % CS.CALL_JOURNAL_SCHEMA:
                    "unknown-status:(missing)",
            }
            for text, expected in cases.items():
                self._write(path, text)
                self.assertEqual(CS.inspect_journal(tmp, key)[0], "broken", text)
                self.assertEqual(CS.inspect_journal(tmp, key)[2], expected, text)

    def test_directory_symlink_and_fifo_journals_are_broken(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = "d" * 64
            path = self._journal(tmp, key)
            os.makedirs(path)
            self.assertEqual(CS.inspect_journal(tmp, key)[0], "broken")
            self.assertIn("directory",
                          CS.inspect_journal(tmp, key)[2])
            os.rmdir(path)
            target = os.path.join(tmp, "target.json")
            self._write(target, '{"schema": "%s", "status": "completed"}'
                        % CS.CALL_JOURNAL_SCHEMA)
            os.symlink(target, path)
            self.assertEqual(CS.inspect_journal(tmp, key)[0], "broken")
            self.assertIn("symlink", CS.inspect_journal(tmp, key)[2])
            os.unlink(path)
            os.mkfifo(path)
            # lstat 先判类型，不对 FIFO 执行 open：不会阻塞。
            self.assertEqual(CS.inspect_journal(tmp, key)[0], "broken")
            self.assertIn("non-regular", CS.inspect_journal(tmp, key)[2])

    def test_request_key_mismatch_is_broken(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = "e" * 64
            path = self._journal(tmp, key)
            self._write(path, json.dumps({
                "schema": CS.CALL_JOURNAL_SCHEMA, "status": "prepared",
                "request_key": "f" * 64}))
            state, _data, reason = CS.inspect_journal(tmp, key)
            self.assertEqual(state, "broken")
            self.assertEqual(reason, "request-key-mismatch")
            self.assertIsNotNone(CS.unresolved_call(tmp, key))

    def test_completed_without_record_path_is_unresolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = "g" * 64
            path = self._journal(tmp, key)
            self._write(path, json.dumps({
                "schema": CS.CALL_JOURNAL_SCHEMA, "status": "completed",
                "request_key": key}))
            prior = CS.unresolved_call(tmp, key)
            self.assertIsNotNone(prior, "completed 但无记录路径不能当成已收敛")
            self.assertEqual(prior.get("broken_reason"),
                             "completed-without-record")
            self.assertIn("completed-without-record",
                          CS.render_unresolved_call(prior, path))

    def test_first_journal_initialization_is_durable_and_blocking(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = CS.CallJournal(
                tmp, request_key="h" * 64, mode="CONSULT",
                materials_sha256="m" * 64, candidate_sha256="",
                requested_model=SC.resolve_model(""),
                request_inputs={"mode": "CONSULT"}, problem_type="general")
            journal.save()
            state, data, _reason = CS.inspect_journal(tmp, "h" * 64)
            self.assertEqual(state, "ok")
            self.assertEqual(data["status"], CS.JOURNAL_PREPARED)
            self.assertIsNotNone(CS.unresolved_call(tmp, "h" * 64))
            leftovers = [name for name in os.listdir(
                os.path.join(tmp, "journal")) if ".tmp." in name]
            self.assertEqual(leftovers, [], "临时文件必须清理")


class JournalDurabilityTests(unittest.TestCase):
    """V11.11.6 C5/C6：归档不动主路径、写入唯一临时文件 + fsync、失败不留半截。"""

    def test_archive_copies_prior_journal_and_keeps_main_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = CS.journal_path(tmp, "i" * 64)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            original = json.dumps({"schema": CS.CALL_JOURNAL_SCHEMA,
                                   "status": CS.JOURNAL_IN_FLIGHT,
                                   "raw": {"reply_text": "旧原文"}},
                                  ensure_ascii=False)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(original)
            archived = CS.archive_journal(path)
            self.assertTrue(archived)
            self.assertTrue(os.path.isfile(path),
                            "归档不得移走主路径（避免路径消失窗口）")
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), original)
            with open(archived, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), original)

    def test_archive_failure_on_unreadable_source_fails_closed(self):
        if os.geteuid() == 0:
            self.skipTest("root 忽略文件权限位")
        with tempfile.TemporaryDirectory() as tmp:
            path = CS.journal_path(tmp, "j" * 64)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("{}")
            os.chmod(path, 0o000)
            try:
                with self.assertRaises(CS.CliFsError):
                    CS.archive_journal(path)
            finally:
                os.chmod(path, 0o644)

    def test_directory_fsync_failure_fails_save(self):
        """发送前的关键状态不能带着“目录项可能未持久化”继续。"""
        original = CS._fsync_dir

        def boom(path, *, strict=False):
            if strict:
                raise OSError(errno.EIO, "io error")
            return original(path, strict=strict)

        CS._fsync_dir = boom
        try:
            with tempfile.TemporaryDirectory() as tmp:
                journal = CS.CallJournal(
                    tmp, request_key="k" * 64, mode="CONSULT",
                    materials_sha256="m" * 64, candidate_sha256="",
                    requested_model=SC.resolve_model(""),
                    request_inputs={"mode": "CONSULT"}, problem_type="general")
                with self.assertRaises(CS.CliFsError):
                    journal.save()
                journal_dir = os.path.join(tmp, "journal")
                leftovers = ([name for name in os.listdir(journal_dir)
                              if ".tmp." in name]
                             if os.path.isdir(journal_dir) else [])
                self.assertEqual(leftovers, [], "失败时不得留下半截临时文件")
        finally:
            CS._fsync_dir = original

    def test_concurrent_saves_never_produce_invalid_json(self):
        """同键并发写：唯一临时文件 + 原子替换，读者只会看到完整 JSON。"""
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            key = "l" * 64
            errors: list[BaseException] = []

            def writer(index: int) -> None:
                try:
                    for step in range(10):
                        journal = CS.CallJournal(
                            tmp, request_key=key, mode="CONSULT",
                            materials_sha256="m" * 64, candidate_sha256="",
                            requested_model=SC.resolve_model(""),
                            request_inputs={"mode": "CONSULT"},
                            problem_type="general")
                        journal.state["writer"] = index
                        journal.state["step"] = step
                        journal.save()
                except BaseException as exc:  # pragma: no cover - 失败即测试失败
                    errors.append(exc)

            threads = [threading.Thread(target=writer, args=(i,))
                       for i in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])
            stored = read_json(CS.journal_path(tmp, key))
            self.assertIn(stored["status"], CS.JOURNAL_STATUS_LABELS)
            self.assertIn(stored["writer"], range(4))
            leftovers = [name for name in os.listdir(
                os.path.join(tmp, "journal")) if ".tmp." in name]
            self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()


class JournalProcessLockTests(unittest.TestCase):
    """真实跨进程锁：另一进程持有同一 journal 锁时，非阻塞获取必须失败。"""

    def test_lock_is_busy_across_processes(self):
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "journal", "abc.json")
            lock = CS.acquire_journal_lock(path)
            self.assertIsNotNone(lock)
            probe = (
                "import sys\n"
                f"sys.path.insert(0, {SCRIPTS!r})\n"
                "import copilot_sol as CS\n"
                f"h = CS.acquire_journal_lock({path!r})\n"
                "print('GOT' if h is not None else 'NONE')\n"
            )
            busy = subprocess.run([sys.executable, "-B", "-c", probe],
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(busy.returncode, 0, busy.stderr)
            self.assertEqual(busy.stdout.strip(), "NONE")
            CS.release_journal_lock(lock)
            free = subprocess.run([sys.executable, "-B", "-c", probe],
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(free.returncode, 0, free.stderr)
            self.assertEqual(free.stdout.strip(), "GOT")


class DirFsyncWhitelistTests(unittest.TestCase):
    """C6：目录 fsync 只在“该文件系统不支持”的 errno 上容错，其余一律失败。"""

    def _call(self, err: int, *, strict: bool = True) -> bool:
        original = CS.os.fsync

        def fake(fd):  # noqa: ANN001
            raise OSError(err, "注入目录 fsync 失败")

        CS.os.fsync = fake
        try:
            with tempfile.TemporaryDirectory() as tmp:
                return CS._fsync_dir(tmp, strict=strict)
        finally:
            CS.os.fsync = original

    def test_unsupported_filesystem_errnos_are_tolerated(self):
        for err in (errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP,
                    errno.EBADF):
            self.assertFalse(self._call(err), err)

    def test_other_errors_fail_when_strict(self):
        with self.assertRaises(OSError):
            self._call(errno.EIO)
        with self.assertRaises(OSError):
            self._call(errno.EROFS)

    def test_other_errors_are_tolerated_when_not_strict(self):
        self.assertFalse(self._call(errno.EIO, strict=False))
