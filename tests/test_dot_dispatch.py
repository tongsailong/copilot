#!/usr/bin/env python3
"""Dot Dispatcher 回归：OFF/EXPLICIT/AUTO、SOL 保留、敏感阻断与后台授权。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

import dot_dispatch as D  # noqa: E402
import dot_store as S  # noqa: E402


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def decide(self, **kwargs):
        params = dict(task_id="t1", text="需要长期跟踪竞品与跨项目经验")
        params.update(kwargs)
        return D.decide(self.root, **params)

    def test_auto_calls_on_positive_signals(self):
        record = self.decide()
        self.assertEqual(record["dispatch_decision"], "call")
        self.assertTrue(record["send_allowed"])
        self.assertIn("long_term_research", record["signals"])

    def test_auto_skips_without_signal(self):
        record = self.decide(text="普通对齐")
        self.assertEqual(record["dispatch_decision"], "skip")
        self.assertEqual(record["decision_reason"], "no_positive_signal")
        self.assertFalse(record["send_allowed"])

    def test_off_mode_never_calls(self):
        D.set_mode(self.root, "OFF")
        record = self.decide()
        self.assertEqual(record["dispatch_decision"], "skip")
        self.assertEqual(record["decision_reason"], "mode_off")

    def test_explicit_mode_requires_request(self):
        D.set_mode(self.root, "EXPLICIT")
        skipped = self.decide()
        self.assertEqual(skipped["dispatch_decision"], "skip")
        called = self.decide(explicit_request=True)
        self.assertEqual(called["dispatch_decision"], "call")

    def test_formal_review_is_reserved_for_sol(self):
        record = self.decide(purpose="formal-review", explicit_request=True)
        self.assertEqual(record["dispatch_decision"], "deny")
        self.assertIn("sol_required", record["decision_reason"])
        self.assertFalse(record["send_allowed"])

    def test_sensitive_content_denied(self):
        record = self.decide(text="长期研究，但 password=abcd1234")
        self.assertEqual(record["dispatch_decision"], "deny")
        self.assertIn("sensitive_blocked", record["decision_reason"])

    def test_sensitive_hint_denied_even_without_secret(self):
        record = self.decide(text="长期研究 token 处理")
        self.assertEqual(record["dispatch_decision"], "deny")
        self.assertEqual(record["decision_reason"], "sensitive_hint")

    def test_background_is_draft_only(self):
        record = self.decide(foreground=False)
        self.assertEqual(record["dispatch_decision"], "call")
        self.assertEqual(record["dispatch_status"], "draft_only")
        self.assertEqual(record["outbound_policy"], "background-draft-only")
        self.assertFalse(record["send_allowed"])

    def test_negative_signal_skips_unless_explicit(self):
        record = self.decide(text="这是纯代码编译任务")
        self.assertEqual(record["dispatch_decision"], "skip")
        self.assertIn("low_value", record["decision_reason"])
        forced = self.decide(text="这是纯代码编译任务", explicit_request=True)
        self.assertEqual(forced["dispatch_decision"], "call")

    def test_records_are_persisted(self):
        record = self.decide()
        stored = D.show_record(self.root, record["record_id"])
        self.assertEqual(stored["dispatch_decision"], "call")
        self.assertEqual(len(D.list_records(self.root)), 1)
        # 九个必需字段均在记录中。
        for key in ("dispatch_decision", "decision_reason",
                    "responsibility_id", "task_id", "selected_mode",
                    "outbound_policy", "send_allowed", "dispatch_status",
                    "context_refs"):
            self.assertIn(key, stored)


class BackgroundAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def authorize(self, **kwargs):
        params = dict(responsibility_id="DR-001", dot_id="dot1",
                      chat_id="chat1", payload_sha256="abc",
                      expires_at=(datetime.now().astimezone()
                                  + timedelta(hours=1)).isoformat())
        params.update(kwargs)
        return D.authorize_background(self.root, **params)

    def test_authorization_requires_all_bindings(self):
        with self.assertRaises(S.DotError):
            D.authorize_background(self.root, responsibility_id="",
                                   dot_id="dot1", chat_id="chat1",
                                   payload_sha256="abc",
                                   expires_at="2030-01-01T00:00:00+08:00")

    def test_authorization_matches_exact_payload(self):
        self.authorize()
        ok = D.check_background_authorization(
            self.root, responsibility_id="DR-001", dot_id="dot1",
            chat_id="chat1", payload_sha256="abc")
        self.assertTrue(ok["authorized"])
        wrong = D.check_background_authorization(
            self.root, responsibility_id="DR-001", dot_id="dot1",
            chat_id="chat1", payload_sha256="other")
        self.assertFalse(wrong["authorized"])

    def test_expired_authorization_rejected(self):
        self.authorize(expires_at=(datetime.now().astimezone()
                                   - timedelta(seconds=5)).isoformat())
        result = D.check_background_authorization(
            self.root, responsibility_id="DR-001", dot_id="dot1",
            chat_id="chat1", payload_sha256="abc")
        self.assertFalse(result["authorized"])

    def test_revoked_authorization_rejected(self):
        item = self.authorize()
        D.revoke_background(self.root, item["authorization_id"])
        result = D.check_background_authorization(
            self.root, responsibility_id="DR-001", dot_id="dot1",
            chat_id="chat1", payload_sha256="abc")
        self.assertFalse(result["authorized"])

    def test_revoke_is_idempotent(self):
        item = self.authorize()
        first = D.revoke_background(self.root, item["authorization_id"])
        second = D.revoke_background(self.root, item["authorization_id"])
        self.assertTrue(first["revoked"])
        self.assertFalse(second["revoked"])


if __name__ == "__main__":
    unittest.main()
