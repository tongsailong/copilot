#!/usr/bin/env python3
"""Chrome Dot Bridge 回归：单次发送许可、状态机、SEND_UNKNOWN、长回复校验。"""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

import dot_bridge as B  # noqa: E402
import dot_dispatch as D  # noqa: E402
import dot_store as S  # noqa: E402


class BridgeBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def prepare(self, message="非敏感测试消息", **kwargs):
        params = dict(kind="CONSULT", dot_id="dot1", chat_id="chat1",
                      tab_id=42, message=message, policy="foreground-authorized")
        params.update(kwargs)
        return B.prepare(self.root, **params)

    def consume(self, request_id, holder="h1"):
        return B.consume_permit(self.root, request_id, holder)

    def result(self, request, **kwargs):
        request_id = request["request_id"]
        base = {
            "schema": B.RESULT_SCHEMA,
            "request_id": request_id,
            "result_id": "R",
            "observed_dot_id": "dot1",
            "observed_chat_id": "chat1",
            "tab_id": "42",
            "profile": "google-chrome",
        }
        base.update(kwargs)
        return base

    def sent(self, request, **kwargs):
        payload = {"state": "SENT",
                   "message": {"sha256": request["message"]["sha256"],
                               "seen_self": True}}
        payload.update(kwargs)
        return B.ingest_result(self.root,
                               result=self.result(request, **payload))

    def write_reply(self, text, name="reply.txt"):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        with open(path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        return path, digest, len(text)

    def reply_result(self, request, *, text, sections=None, end_marker="",
                     reads=5, window=40, stable=True, stop_absent=True,
                     typing_absent=True, marker_match=True, length=None,
                     result_id="R-REPLY"):
        path, digest, size = self.write_reply(text)
        return {
            "state": "RECEIVED",
            "result_id": result_id,
            "reply": {
                "text_path": path,
                "sha256": digest,
                "length": size if length is None else length,
                "stability": {
                    "reads": reads, "window_s": window, "stable": stable,
                    "stop_control_absent": stop_absent,
                    "typing_absent": typing_absent,
                },
                "marker_match": marker_match,
            },
            "sections_expected": sections or [],
            "end_marker": end_marker,
        }


class PrepareTests(BridgeBase):
    def test_sensitive_message_blocked(self):
        with self.assertRaises(S.DotError):
            self.prepare(message="password=abcd1234")

    def test_prepare_does_not_touch_browser(self):
        prepared = self.prepare()
        self.assertTrue(prepared["created"])
        self.assertEqual(prepared["request"]["state"], "PREPARED")
        self.assertEqual(prepared["request"]["single_send_permit"]["state"],
                         "unused")
        self.assertFalse(os.path.exists(
            os.path.join(self.root, "bridge", "requests", ".browser")))

    def test_same_intent_returns_existing_request(self):
        first = self.prepare(message="同一意图")
        second = self.prepare(message="同一意图")
        self.assertFalse(second["created"])
        self.assertEqual(second["reason"], "intent_already_pending")
        self.assertEqual(first["request"]["request_id"],
                         second["request"]["request_id"])

    def test_draft_only_never_sendable(self):
        prepared = self.prepare(policy="background-draft-only")
        self.assertFalse(prepared["send_allowed"])
        with self.assertRaises(S.DotConflict):
            self.consume(prepared["request"]["request_id"])


class PermitTests(BridgeBase):
    def test_permit_consumed_exactly_once(self):
        request = self.prepare()["request"]
        self.consume(request["request_id"])
        with self.assertRaises(S.DotConflict):
            self.consume(request["request_id"], holder="h2")
        stored = B.show(self.root, request["request_id"])
        self.assertEqual(stored["single_send_permit"]["state"], "consumed")
        self.assertTrue(stored["write_in_flight"])

    def test_sent_requires_consumed_permit(self):
        request = self.prepare()["request"]
        with self.assertRaises(S.DotConflict):
            self.sent(request)

    def test_sent_requires_matching_sha_and_seen_self(self):
        request = self.prepare()["request"]
        self.consume(request["request_id"])
        with self.assertRaises(S.DotError):
            self.sent(request, message={"sha256": "wrong", "seen_self": True})
        with self.assertRaises(S.DotError):
            self.sent(request, message={
                "sha256": request["message"]["sha256"], "seen_self": False})

    def test_identity_mismatch_rejected(self):
        request = self.prepare()["request"]
        self.consume(request["request_id"])
        with self.assertRaises(S.DotError):
            self.sent(request, observed_dot_id="other")
        with self.assertRaises(S.DotError):
            self.sent(request, tab_id="99")


class UnknownAndReconcileTests(BridgeBase):
    def to_send_unknown(self):
        request = self.prepare()["request"]
        self.consume(request["request_id"])
        self.sent(request)
        B.ingest_result(self.root, result=self.result(
            request, state="SEND_UNKNOWN", result_id="R2",
            evidence={"screenshot": "/tmp/shot.png"}, reason="no receipt"))
        return request

    def test_send_unknown_requires_permit_and_screenshot(self):
        request = self.prepare()["request"]
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result=self.result(
                request, state="SEND_UNKNOWN",
                evidence={"screenshot": "/tmp/shot.png"}))
        self.consume(request["request_id"])
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result=self.result(
                request, state="SEND_UNKNOWN"))

    def test_reconcile_found_requires_unique_submitted_sha(self):
        request = self.to_send_unknown()
        with self.assertRaises(S.DotError):
            B.reconcile(self.root, request_id=request["request_id"],
                        verdict="conversation_found", unique=True,
                        submitted=True, message_sha256="wrong")
        result = B.reconcile(
            self.root, request_id=request["request_id"],
            verdict="conversation_found", unique=True, submitted=True,
            message_sha256=request["message"]["sha256"])
        self.assertEqual(result["state"], "WAITING")
        self.assertFalse(result["resent"])

    def test_reconcile_never_resends(self):
        request = self.to_send_unknown()
        result = B.reconcile(self.root, request_id=request["request_id"],
                             verdict="not_found")
        self.assertEqual(result["state"], "NEEDS_USER")
        self.assertFalse(result["resent"])
        stored = B.show(self.root, request["request_id"])
        self.assertEqual(stored["single_send_permit"]["state"], "consumed")

    def test_resume_after_consumed_permit_goes_to_unknown(self):
        request = self.prepare()["request"]
        self.consume(request["request_id"])
        B.pause(self.root, request_id=request["request_id"])
        resumed = B.resume(self.root, request_id=request["request_id"])
        self.assertEqual(resumed["state"], "SEND_UNKNOWN")

    def test_paused_cannot_transition_back_to_prepared(self):
        self.assertNotIn("PREPARED", B._TRANSITIONS["PAUSED"])

    def test_resume_with_unused_permit_refuses_sendable_state(self):
        # AGENTS.md 不变量：PAUSED 不可回 PREPARED。未发送的交接只能由后续
        # 信封（新许可）承接，不能靠 resume 重新打开发送。
        request = self.prepare()["request"]
        B.pause(self.root, request_id=request["request_id"])
        with self.assertRaises(S.DotConflict):
            B.resume(self.root, request_id=request["request_id"])
        stored = B.show(self.root, request["request_id"])
        self.assertEqual(stored["state"], "PAUSED")

    def test_prepare_successor_requires_no_send_evidence(self):
        request = self.prepare()["request"]
        B.pause(self.root, request_id=request["request_id"], note="摘要口径不一致")
        with self.assertRaises(S.DotNeedsUser):
            B.prepare_successor(self.root, request_id=request["request_id"],
                                reason="目标会话确认未出现本方消息后重建交接")
        successor = B.prepare_successor(
            self.root, request_id=request["request_id"],
            reason="目标会话确认未出现本方消息后重建交接",
            no_send_evidence=True, target_reconfirmed=True)
        self.assertEqual(successor["request"]["state"], "PREPARED")
        self.assertEqual(successor["request"]["supersedes"],
                         request["request_id"])
        self.assertNotEqual(
            successor["request"]["single_send_permit"]["permit_id"],
            request["single_send_permit"]["permit_id"])
        old = B.show(self.root, request["request_id"])
        self.assertEqual(old["state"], "DISPOSED")
        self.assertEqual(old["disposed"]["disposition"], "superseded")


class CrashWindowTests(BridgeBase):
    """三个崩溃窗口：只能对账/重读落盘，永不重发。"""

    def test_permit_persisted_without_click_is_reconcile_only(self):
        request = self.prepare()["request"]
        self.consume(request["request_id"])
        # 进程在点击前退出：许可已消耗，但没有任何结果信封
        with self.assertRaises(S.DotConflict):
            self.consume(request["request_id"], holder="h2")
        duplicate = self.prepare()
        self.assertFalse(duplicate["created"])
        self.assertEqual(duplicate["reason"], "intent_already_pending")
        self.assertEqual(duplicate["request"]["state"], "PREPARED")
        reconciled = B.reconcile(
            self.root, request_id=request["request_id"], verdict="not_found")
        self.assertEqual(reconciled["state"], "NEEDS_USER")
        self.assertFalse(reconciled["resent"])
        stored = B.show(self.root, request["request_id"])
        self.assertEqual(stored["single_send_permit"]["state"], "consumed")

    def test_click_without_sent_result_reconciles_to_waiting(self):
        request = self.prepare()["request"]
        self.consume(request["request_id"])
        # 点击已发生但 SENT 信封未落盘：只允许按唯一/已提交/载荷一致对账
        with self.assertRaises(S.DotError):
            B.reconcile(self.root, request_id=request["request_id"],
                        verdict="conversation_found", unique=False,
                        submitted=True,
                        message_sha256=request["message"]["sha256"])
        reconciled = B.reconcile(
            self.root, request_id=request["request_id"],
            verdict="conversation_found", unique=True, submitted=True,
            message_sha256=request["message"]["sha256"])
        self.assertEqual(reconciled["state"], "WAITING")
        self.assertFalse(reconciled["resent"])
        # 对账成功后不再可回到可发送状态
        with self.assertRaises(S.DotConflict):
            B.reconcile(self.root, request_id=request["request_id"],
                        verdict="conversation_found", unique=True,
                        submitted=True,
                        message_sha256=request["message"]["sha256"])

    def test_received_without_recorded_is_idempotent(self):
        request = self.prepare(min_reply_chars=5)["request"]
        self.consume(request["request_id"])
        self.sent(request)
        B.ingest_result(self.root, result=self.result(
            request, state="WAITING", result_id="R2"))
        payload = self.reply_result(request, text="结论明确，已完成。",
                                    result_id="R-REPLY")
        first = B.ingest_result(self.root, result=self.result(request,
                                                              **payload))
        self.assertEqual(first["state"], "RECEIVED")
        # 崩溃窗口：进程在 RECORDED 落盘前退出，重放同一结果不重复入账
        replay = B.ingest_result(self.root, result=self.result(request,
                                                               **payload))
        self.assertFalse(replay["accepted"])
        self.assertEqual(replay["reason"], "duplicate_result")
        self.assertEqual(B.show(self.root, request["request_id"])["state"],
                         "RECEIVED")
        recorded = B.record(self.root, request_id=request["request_id"],
                            disposition="accepted", note="重试入账")
        self.assertEqual(recorded["request"]["state"], "RECORDED")


class BackgroundPolicyTests(BridgeBase):
    """AUTO 与后台授权：草稿不可发送，授权必须逐项绑定。"""

    def payload_sha(self, request_id, body):
        text = f"[COPILOT-REQ:{request_id}]\n{body}"
        return B.sha256_text(B.normalize_message(text))

    def authorize(self, payload_sha, **kwargs):
        params = dict(responsibility_id="DR-001", dot_id="dot1",
                      chat_id="chat1", payload_sha256=payload_sha,
                      expires_at=(datetime.now().astimezone()
                                  + timedelta(hours=1)).isoformat())
        params.update(kwargs)
        return D.authorize_background(self.root, **params)

    def test_auto_background_stays_draft_only_even_with_authorization(self):
        body = "需要长期跟踪竞品"
        sha = self.payload_sha("DRQ-TEST-AUTO-1", body)
        self.authorize(sha)
        record = D.decide(self.root, task_id="t1",
                          text="需要长期跟踪竞品", foreground=False)
        self.assertEqual(record["dispatch_status"], "draft_only")
        self.assertFalse(record["send_allowed"])
        prepared = self.prepare(
            message=body, policy=record["outbound_policy"],
            responsibility_id="DR-001", request_id="DRQ-TEST-AUTO-1")
        self.assertFalse(prepared["send_allowed"])
        with self.assertRaises(S.DotConflict):
            self.consume("DRQ-TEST-AUTO-1")

    def test_background_authorization_matches_exact_payload(self):
        body = "责任绑定的后台消息"
        sha = self.payload_sha("DRQ-TEST-AUTH-1", body)
        self.authorize(sha)
        prepared = self.prepare(
            message=body, policy="background-authorized",
            responsibility_id="DR-001", request_id="DRQ-TEST-AUTH-1")
        self.assertTrue(prepared["send_allowed"])
        self.consume("DRQ-TEST-AUTH-1")

    def test_background_authorization_other_payload_denied(self):
        self.authorize("sha-of-some-other-payload")
        prepared = self.prepare(
            message="载荷不同", policy="background-authorized",
            responsibility_id="DR-001", request_id="DRQ-TEST-AUTH-2")
        self.assertFalse(prepared["send_allowed"])
        with self.assertRaises(S.DotConflict):
            self.consume("DRQ-TEST-AUTH-2")

    def test_revoked_background_authorization_denied(self):
        body = "撤销后的后台消息"
        sha = self.payload_sha("DRQ-TEST-AUTH-3", body)
        item = self.authorize(sha)
        D.revoke_background(self.root, item["authorization_id"])
        prepared = self.prepare(
            message=body, policy="background-authorized",
            responsibility_id="DR-001", request_id="DRQ-TEST-AUTH-3")
        self.assertFalse(prepared["send_allowed"])
        with self.assertRaises(S.DotConflict):
            self.consume("DRQ-TEST-AUTH-3")

    def test_formal_review_cannot_be_prepared_as_dot_task(self):
        record = D.decide(self.root, task_id="t1",
                          text="长期研究并做正式代码评审",
                          purpose="formal-review", explicit_request=True)
        self.assertEqual(record["dispatch_decision"], "deny")
        self.assertFalse(record["send_allowed"])


class ReplyVerificationTests(BridgeBase):
    def to_waiting(self):
        request = self.prepare(
            min_reply_chars=20, sections=["## 结论", "## 风险"],
            end_marker="完成。")["request"]
        self.consume(request["request_id"])
        self.sent(request)
        B.ingest_result(self.root, result=self.result(
            request, state="WAITING", result_id="R2"))
        return request

    def good_text(self, request):
        return (f"{request['message']['marker']}\n## 结论\n这是完整回复。\n\n"
                "## 风险\n暂无明显风险。\n\n完成。")

    def test_good_reply_accepted(self):
        request = self.to_waiting()
        result = B.ingest_result(self.root, result=self.result(
            request, **self.reply_result(request,
                                         text=self.good_text(request),
                                         sections=["## 结论", "## 风险"],
                                         end_marker="完成。")))
        self.assertEqual(result["state"], "RECEIVED")
        self.assertTrue(B.show(self.root, request["request_id"])["reply"]["path"])

    def test_rendered_headings_without_markdown_accepted(self):
        """DOM 文本只有渲染后的标题文字，章节期望带 "## " 时仍应命中。"""
        request = self.to_waiting()
        text = (f"{request['message']['marker']}\n结论\n这是完整回复。\n\n"
                "风险\n暂无明显风险。\n\n完成。")
        result = B.ingest_result(self.root, result=self.result(
            request, **self.reply_result(request, text=text,
                                         sections=["## 结论", "## 风险"],
                                         end_marker="完成。")))
        self.assertEqual(result["state"], "RECEIVED")

    def test_truncated_length_rejected(self):
        request = self.to_waiting()
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result=self.result(
                request, **self.reply_result(request,
                                             text=self.good_text(request),
                                             length=5)))

    def test_unstable_or_streaming_rejected(self):
        request = self.to_waiting()
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result=self.result(
                request, **self.reply_result(request,
                                             text=self.good_text(request),
                                             stop_absent=False)))
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result=self.result(
                request, **self.reply_result(request,
                                             text=self.good_text(request),
                                             reads=1)))

    def test_marker_and_sections_required(self):
        request = self.to_waiting()
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result=self.result(
                request, **self.reply_result(
                    request, text="## 结论\n无 marker 的回复。完成。",
                    sections=["## 结论", "## 风险"], end_marker="完成。")))
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result=self.result(
                request, **self.reply_result(request,
                                             text=self.good_text(request),
                                             sections=["## 不存在的章节"])))

    def test_duplicate_paragraphs_rejected(self):
        request = self.to_waiting()
        block = "这是一段足够长的重复段落内容。"
        text = (f"{request['message']['marker']}\n## 结论\n\n{block}\n\n{block}\n\n"
                "## 风险\n无。\n\n完成。")
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result=self.result(
                request, **self.reply_result(
                    request, text=text, sections=["## 结论", "## 风险"],
                    end_marker="完成。")))

    def test_reject_does_not_advance_state(self):
        request = self.to_waiting()
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result=self.result(
                request, **self.reply_result(request, text="短",
                                             length=99)))
        self.assertEqual(B.show(self.root, request["request_id"])["state"],
                         "WAITING")

    def test_record_and_dispose(self):
        request = self.to_waiting()
        B.ingest_result(self.root, result=self.result(
            request, **self.reply_result(request,
                                         text=self.good_text(request),
                                         sections=["## 结论", "## 风险"],
                                         end_marker="完成。")))
        with self.assertRaises(S.DotError):
            B.record(self.root, request_id=request["request_id"],
                     disposition="tracking")
        B.record(self.root, request_id=request["request_id"],
                 disposition="accepted", note="ok")
        disposed = B.dispose(self.root, request_id=request["request_id"],
                             disposition="accepted")
        self.assertEqual(disposed["request"]["state"], "DISPOSED")


if __name__ == "__main__":
    unittest.main()
