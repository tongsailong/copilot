#!/usr/bin/env python3
"""工程结果 UPDATE 回归：七类事实、逐级投递与独立上下文更新证据。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

import dot_bridge as B  # noqa: E402
import dot_store as S  # noqa: E402
import dot_update as U  # noqa: E402


class UpdateBuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, facts=None, **kwargs):
        params = dict(task_id="dot-agent-collab-v1", project="copilot",
                      version="9.25.0", dot_id="dot1", dot_chat_id="chat1",
                      objective="Dot 协作层",
                      facts=facts if facts is not None else [
                          {"kind": "modified", "statement": "新增模块",
                           "evidence_refs": ["E1"]}])
        params.update(kwargs)
        return U.build(self.root, **params)

    def test_requires_at_least_one_fact(self):
        with self.assertRaises(S.DotError):
            self.build(facts=[])

    def test_unknown_kind_rejected(self):
        with self.assertRaises(S.DotError):
            self.build(facts=[{"kind": "works", "statement": "x",
                               "evidence_refs": ["E1"]}])

    def test_fact_without_evidence_rejected(self):
        with self.assertRaises(S.DotError):
            self.build(facts=[{"kind": "modified", "statement": "x",
                               "evidence_refs": []}])

    def test_cross_version_fact_rejected(self):
        with self.assertRaises(S.DotError):
            self.build(facts=[{"kind": "tested", "statement": "x",
                               "evidence_refs": ["E1"],
                               "version": "9.24.0"}])

    def test_message_lists_verified_and_not_verified(self):
        update = self.build(facts=[
            {"kind": "modified", "statement": "新增模块",
             "evidence_refs": ["E1"]},
            {"kind": "tested", "statement": "单测通过",
             "evidence_refs": ["E2", "E3"]}])["update"]
        self.assertEqual(update["verified_kinds"], ["modified", "tested"])
        self.assertIn("built", update["not_verified_kinds"])
        self.assertIn("已修改", update["message"])
        self.assertIn("[tested", update["message"])
        self.assertIn("未验证/未执行", update["message"])
        self.assertIn("E2, E3", update["message"])

    def test_message_states_ack_end_marker_and_bridge_requires_it(self):
        """真实 GUI 发现：正文未要求结束标记，桥却按标记校验 → 合规回复被拒。"""
        update = self.build()["update"]
        marker = f"[COPILOT-UPDATE-ACK-END:{update['update_id']}]"
        self.assertIn(marker, update["message"])
        base = os.path.join(self.root, "replies")
        os.makedirs(base, exist_ok=True)
        await_spec = {"min_reads": 1, "stability_window_s": 0}
        message = {"min_reply_chars": 10}

        def check(body: str) -> dict:
            path = os.path.join(base, "reply.txt")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(body)
            digest = S.sha256_text(body)
            return B.verify_reply(
                {"text_path": path, "sha256": digest, "length": len(body),
                 "marker_match": True,
                 "stability": {"reads": 2, "window_s": 1, "stable": True,
                               "stop_control_absent": True,
                               "typing_absent": True}},
                base, await_spec=await_spec, message=message,
                end_marker=marker)

        ok = check("已更新长期工作记录并确认收到。\n" + marker)
        self.assertTrue(ok["ok"], ok["problems"])
        bad = check("已更新长期工作记录并确认收到。")
        self.assertFalse(bad["ok"])
        self.assertTrue(any("结束标记" in item for item in bad["problems"]))

    def test_duplicate_update_id_conflict(self):
        self.build(update_id="UP-1")
        with self.assertRaises(S.DotConflict):
            self.build(update_id="UP-1")

    def test_task_state_mismatch_and_goal_inheritance(self):
        state_path = os.path.join(self.tmp.name, "state.json")
        S.write_json_atomic(state_path, {"task_id": "other", "goal": "G"})
        with self.assertRaises(S.DotError):
            self.build(objective="", task_state_path=state_path)
        S.write_json_atomic(state_path, {"task_id": "dot-agent-collab-v1",
                                         "goal": "来自任务状态的目标"})
        update = self.build(objective="", task_state_path=state_path)["update"]
        self.assertEqual(update["objective"], "来自任务状态的目标")

    def test_list_and_show(self):
        update = self.build()["update"]
        self.assertEqual(U.show(self.root, update["update_id"])["update_id"],
                         update["update_id"])
        self.assertEqual(len(U.list_updates(self.root)), 1)


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.update = U.build(
            self.root, task_id="t1", project="copilot", version="9.25.0",
            dot_id="dot1", dot_chat_id="chat1", objective="G",
            facts=[{"kind": "modified", "statement": "x",
                    "evidence_refs": ["E1"]}])["update"]
        self.uid = self.update["update_id"]

    def tearDown(self):
        self.tmp.cleanup()

    def advance(self, state, **kwargs):
        return U.set_delivery(self.root, update_id=self.uid, state=state,
                              **kwargs)

    def test_states_cannot_be_skipped(self):
        with self.assertRaises(S.DotConflict):
            self.advance("RECEIVED", evidence="x")

    def test_sent_requires_request_binding(self):
        with self.assertRaises(S.DotError):
            self.advance("SENT")
        self.advance("SENT", request_id="DRQ-1")

    def test_ack_requires_three_quotes(self):
        self.advance("SENT", request_id="DRQ-1")
        self.advance("RECEIVED", evidence="reply.txt")
        with self.assertRaises(S.DotError):
            self.advance("ACKNOWLEDGED", note="ok",
                         quoted_facts=["a", "b"])
        self.advance("ACKNOWLEDGED", note="Dot 确认",
                     quoted_facts=["a", "b", "c"])

    def test_context_updated_requires_independent_observation(self):
        self.advance("SENT", request_id="DRQ-1")
        self.advance("RECEIVED", evidence="reply.txt")
        self.advance("ACKNOWLEDGED", note="ok",
                     quoted_facts=["a", "b", "c"])
        with self.assertRaises(S.DotError):
            self.advance("CONTEXT_UPDATED", note="仅自述")
        result = self.advance(
            "CONTEXT_UPDATED", note="原生变化",
            independent_observation={"reference": "/tmp/native.json",
                                     "description": "新增长期条目"})
        self.assertEqual(result["state"], "CONTEXT_UPDATED")

    def test_history_is_append_only(self):
        self.advance("SENT", request_id="DRQ-1")
        stored = U.show(self.root, self.uid)
        self.assertEqual([row["to"] for row in stored["history"]],
                         ["DRAFT", "SENT"])


class BridgeSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.update = U.build(
            self.root, task_id="t1", project="copilot", version="9.25.0",
            dot_id="dot1", dot_chat_id="chat1", objective="G",
            facts=[{"kind": "modified", "statement": "x",
                    "evidence_refs": ["E1"]}])["update"]
        self.uid = self.update["update_id"]
        self.request = B.prepare(
            self.root, kind="UPDATE", dot_id="dot1", chat_id="chat1",
            tab_id=42, message="工程结果更新", update_id=self.uid)["request"]
        B.consume_permit(self.root, self.request["request_id"], "h1")

    def tearDown(self):
        self.tmp.cleanup()

    def test_sync_promotes_sent_and_received_but_not_ack(self):
        B.ingest_result(self.root, result={
            "schema": B.RESULT_SCHEMA,
            "request_id": self.request["request_id"],
            "result_id": "R1", "state": "SENT",
            "observed_dot_id": "dot1", "observed_chat_id": "chat1",
            "tab_id": "42", "profile": "google-chrome",
            "message": {"sha256": self.request["message"]["sha256"],
                        "seen_self": True}})
        result = U.sync_from_bridge(self.root, update_id=self.uid)
        self.assertEqual(result["delivery_state"], "SENT")
        self.assertIn("ACKNOWLEDGED", result["note"])
        # 回复到达后只推进到 RECEIVED；ACK 仍需独立证据。
        text = f"{self.request['message']['marker']}\n收到并更新。"
        path = os.path.join(self.tmp.name, "reply.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        import hashlib
        with open(path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        B.ingest_result(self.root, result={
            "schema": B.RESULT_SCHEMA,
            "request_id": self.request["request_id"],
            "result_id": "R2", "state": "WAITING",
            "observed_dot_id": "dot1", "observed_chat_id": "chat1",
            "tab_id": "42", "profile": "google-chrome"})
        B.ingest_result(self.root, result={
            "schema": B.RESULT_SCHEMA,
            "request_id": self.request["request_id"],
            "result_id": "R3", "state": "RECEIVED",
            "observed_dot_id": "dot1", "observed_chat_id": "chat1",
            "tab_id": "42", "profile": "google-chrome",
            "reply": {
                "text_path": path, "sha256": digest, "length": len(text),
                "stability": {"reads": 5, "window_s": 40, "stable": True,
                              "stop_control_absent": True,
                              "typing_absent": True},
                "marker_match": True}})
        synced = U.sync_from_bridge(self.root, update_id=self.uid)
        self.assertEqual(synced["delivery_state"], "RECEIVED")
        self.assertEqual(U.show(self.root, self.uid)["delivery_state"],
                         "RECEIVED")

    def test_sync_without_request_is_noop(self):
        other = U.build(
            self.root, task_id="t2", project="copilot", version="9.25.0",
            dot_id="dot1", dot_chat_id="chat1", objective="G2",
            facts=[{"kind": "modified", "statement": "y",
                    "evidence_refs": ["E2"]}])["update"]
        result = U.sync_from_bridge(self.root, update_id=other["update_id"])
        self.assertFalse(result["updated"])
        self.assertEqual(result["reason"], "no_request")


if __name__ == "__main__":
    unittest.main()
