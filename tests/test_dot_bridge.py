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
        payload = self.reply_result(
            request,
            text=f"{request['message']['marker']}\n结论明确，已完成。",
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
        # 后台授权绑定的是完整外发载荷：prepare 总会追加含请求标识的契约块，
        # 因此载荷摘要必须按同一构造计算，否则真实发送会被误拒。
        marker = f"[COPILOT-REQ:{request_id}]"
        contract = B._reply_contract_block([], "", marker)
        text = f"{marker}\n" + body.rstrip() + "\n" + contract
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


class ReplyContractTests(BridgeBase):
    """BRIDGE-SECTIONS-SEMANTICS：sections_expected 必须同时写进外发正文。

    v9.30 交付请求把“报告大纲”当成回复章节却没有在正文要求 Dot 使用，Dot 用
    自己的标题组织有效裁定后被章节门禁拒收。修复后 prepare 会把回复契约写进
    正文，且仍保留章节门禁：回复缺章节依旧拒绝。
    """

    def wait(self, request):
        self.consume(request["request_id"])
        self.sent(request)
        B.ingest_result(self.root, result=self.result(
            request, state="WAITING", result_id="R2"))

    def test_contract_appended_when_message_lacks_sections(self):
        request = self.prepare(message="请对交付做结论。",
                               sections=["交付结论", "证据索引"],
                               end_marker="END")["request"]
        body = request["message"]["body"]
        self.assertIn("交付结论", body)
        self.assertIn("证据索引", body)
        self.assertIn("回复要求", body)
        self.assertTrue(request["reply_contract"]["appended_to_message"])
        self.assertFalse(request["reply_contract"]["message_shared_sections"])
        # 使用请求章节的回复被接受
        self.wait(request)
        text = (f"{request['message']['marker']}\n交付结论\n已通过。\n\n"
                "证据索引\nE1。\n\nEND")
        result = B.ingest_result(self.root, result=self.result(
            request, **self.reply_result(
                request, text=text, sections=["交付结论", "证据索引"],
                end_marker="END")))
        self.assertEqual(result["state"], "RECEIVED")

    def test_report_heading_does_not_suppress_contract(self):
        # 报告正文里恰好出现同名标题，不等于已经向 Dot 声明回复结构：
        # 只认显式要求块，否则 Dot 看不到要求，有效回复仍会被门禁拒收（F1）。
        request = self.prepare(message="## 报告\n\n## 结论\n上一轮已通过。",
                               sections=["## 结论", "## 风险"])["request"]
        body = request["message"]["body"]
        self.assertTrue(request["reply_contract"]["appended_to_message"])
        self.assertIn("回复要求（机器校验）", body)
        self.assertIn("本节才是本条回复必须满足的结构要求", body)

    def test_report_mentions_all_sections_still_appends(self):
        # 正文包含全部章节名子串（旧判据会因此跳过追加）也必须追加。
        request = self.prepare(
            message="报告提到 结论 与 风险 两个字眼，但不是结构要求。",
            sections=["结论", "风险"])["request"]
        self.assertTrue(request["reply_contract"]["appended_to_message"])
        self.assertEqual(
            request["message"]["body"].count("回复要求（机器校验）"), 1)

    def test_existing_contract_block_not_duplicated(self):
        sections = ["交付结论", "证据索引"]
        request_id = "DRQ-TEST-CONTRACT-1"
        marker = f"[COPILOT-REQ:{request_id}]"
        block = B._reply_contract_block(sections, "END", marker)
        request = self.prepare(message="请对交付做结论。\n" + block,
                               sections=sections, end_marker="END",
                               request_id=request_id)["request"]
        self.assertFalse(request["reply_contract"]["appended_to_message"])
        self.assertTrue(request["reply_contract"]["message_shared_sections"])
        self.assertEqual(
            request["message"]["body"].count("回复要求（机器校验）"), 1)

    def test_end_marker_only_contract_appended(self):
        # 只声明结束标记时同样必须写进外发正文（旧实现只在有章节时追加）。
        request = self.prepare(message="请回复。", end_marker="END")["request"]
        body = request["message"]["body"]
        self.assertTrue(request["reply_contract"]["appended_to_message"])
        self.assertIn("回复最后单独一行输出结束标记：END", body)
        self.wait(request)
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result=self.result(
                request, **self.reply_result(
                    request, text=f"{request['message']['marker']}\n已完成。",
                    sections=[], end_marker="END")))

    def test_gate_retained_valid_reply_missing_section_rejected(self):
        request = self.prepare(message="请做结论。", sections=["交付结论"],
                               end_marker="END")["request"]
        self.wait(request)
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result=self.result(
                request, **self.reply_result(
                    request, text=f"{request['message']['marker']}\n随便写。END",
                    sections=["交付结论"], end_marker="END")))

    def test_history_request_without_contract_still_readable(self):
        # 历史请求没有 reply_contract 字段也必须可读；verify 仍按 sections_expected。
        request = self.prepare(message="旧请求", sections=["交付结论"])["request"]
        request.pop("reply_contract", None)
        B.save_request(self.root, request)
        shown = B.show(self.root, request["request_id"])
        self.assertEqual(shown["sections_expected"], ["交付结论"])


class ReplyBindingTests(BridgeBase):
    """F6：回复身份绑定必须由回复内容独立推导。

    `marker_match` 只是调用方“抓到的是紧邻消息”的观测声明；真正的绑定凭据
    是请求信封里唯一的 `[COPILOT-REQ:<request_id>]`（契约要求 Dot 首行回显）
    和请求自己的结束标记。错配、缺绑定、他请求的旧回复都不能推进 RECEIVED。
    """

    def setup_sent(self, request):
        self.consume(request["request_id"])
        self.sent(request)
        B.ingest_result(self.root, result=self.result(
            request, state="WAITING", result_id="R2"))

    def ingest(self, request, text, *, marker_match=True,
               result_id="R-REPLY", **extra):
        return B.ingest_result(self.root, result=self.result(
            request, **self.reply_result(
                request, text=text, marker_match=marker_match,
                result_id=result_id, **extra)))

    def test_correct_binding_advances_and_is_derived_from_content(self):
        request = self.prepare(message="请回复。", end_marker="[END-A]")["request"]
        self.assertTrue(request["reply_contract"]["request_marker_echo"])
        self.assertEqual(request["request_marker"],
                         request["message"]["marker"])
        self.setup_sent(request)
        result = self.ingest(
            request, f"{request['message']['marker']}\n结论：已核对。\n[END-A]")
        self.assertEqual(result["state"], "RECEIVED")
        binding = B.load_request(
            self.root, request["request_id"])["reply"]["binding"]
        self.assertTrue(binding["request_marker_echoed"])
        self.assertTrue(binding["end_marker_present"])
        self.assertEqual(binding["level"], "request-marker")

    def test_contract_warns_against_echoing_foreign_markers(self):
        # F3：契约明确告知如何引用历史材料——不要原样复述其他请求的绑定标记，
        # 既保住串台拒收规则，也不让正确绑定的回复因引用旧证据被误拒。
        request = self.prepare(message="请回复。", end_marker="[END-A]")["request"]
        text = request["message"]["text"]
        self.assertIn("不要原样复述其他请求的标识或结束标记", text)

    def test_missing_request_marker_echo_is_rejected(self):
        # 调用方断言 marker_match=true 也不行：回复没有回显本请求标识。
        request = self.prepare(message="请回复。", end_marker="[END-A]")["request"]
        self.setup_sent(request)
        with self.assertRaises(S.DotError) as ctx:
            self.ingest(request, "结论：已核对。\n[END-A]", marker_match=True)
        self.assertIn("未在第一行回显本次请求标识", str(ctx.exception))
        self.assertEqual(B.load_request(
            self.root, request["request_id"])["state"], "WAITING")

    def test_marker_only_quoted_in_body_is_not_an_echo(self):
        # F1：标识只出现在正文引用里（例如复述请求原文）不构成首行回显；
        # 绑定必须位置敏感，否则引用即可冒充绑定。
        request = self.prepare(message="请回复。", end_marker="[END-A]")["request"]
        self.setup_sent(request)
        marker = request["message"]["marker"]
        with self.assertRaises(S.DotError) as ctx:
            self.ingest(request,
                        f"结论：已核对。\n你上次的请求 {marker} 已处理。\n[END-A]")
        self.assertIn("只在正文引用", str(ctx.exception))
        self.assertEqual(B.load_request(
            self.root, request["request_id"])["state"], "WAITING")

    def test_first_line_marker_with_markdown_decoration_is_accepted(self):
        # 首行回显允许排版装饰（加粗/引用符），位置不变即成立。
        request = self.prepare(message="请回复。", end_marker="[END-A]")["request"]
        self.setup_sent(request)
        marker = request["message"]["marker"]
        result = self.ingest(request, f"**{marker}**\n结论：已核对。\n[END-A]")
        self.assertEqual(result["state"], "RECEIVED")
        binding = B.load_request(
            self.root, request["request_id"])["reply"]["binding"]
        self.assertTrue(binding["request_marker_first_line"])
        self.assertEqual(binding["level"], "request-marker")

    def test_foreign_request_marker_is_rejected(self):
        other = self.prepare(message="另一个请求", end_marker="[END-B]",
                             request_id="DRQ-TEST-OTHER-1")["request"]
        request = self.prepare(message="请回复。", end_marker="[END-A]")["request"]
        self.setup_sent(request)
        text = (f"{request['message']['marker']}\n结论：已核对。\n"
                f"{other['message']['marker']}\n[END-A]")
        with self.assertRaises(S.DotError) as ctx:
            self.ingest(request, text)
        self.assertIn("其他请求的绑定标记", str(ctx.exception))

    def test_reused_historical_reply_cannot_advance_new_request(self):
        old = self.prepare(message="旧请求正文", end_marker="[END-OLD]",
                           request_id="DRQ-TEST-OLD-1")["request"]
        self.setup_sent(old)
        old_reply = f"{old['message']['marker']}\n旧结论。\n[END-OLD]"
        self.assertEqual(self.ingest(old, old_reply)["state"], "RECEIVED")
        request = self.prepare(message="新请求正文", end_marker="[END-NEW]",
                               request_id="DRQ-TEST-NEW-1")["request"]
        self.setup_sent(request)
        with self.assertRaises(S.DotError):
            self.ingest(request, old_reply, marker_match=True)
        self.assertEqual(B.load_request(
            self.root, request["request_id"])["state"], "WAITING")

    def test_caller_assertion_false_is_still_rejected(self):
        request = self.prepare(message="请回复。", end_marker="[END-A]")["request"]
        self.setup_sent(request)
        with self.assertRaises(S.DotError) as ctx:
            self.ingest(request,
                        f"{request['message']['marker']}\n结论。\n[END-A]",
                        marker_match=False)
        self.assertIn("未绑定本次请求 marker", str(ctx.exception))

    def test_duplicate_reply_does_not_advance_twice(self):
        request = self.prepare(message="请回复。", end_marker="[END-A]")["request"]
        self.setup_sent(request)
        text = f"{request['message']['marker']}\n结论。\n[END-A]"
        self.assertEqual(self.ingest(request, text)["state"], "RECEIVED")
        replay = B.ingest_result(self.root, result=self.result(
            request, **self.reply_result(request, text=text,
                                         result_id="R-REPLY")))
        self.assertFalse(replay["accepted"])
        self.assertEqual(replay["reason"], "duplicate_result")
        self.assertEqual(B.load_request(
            self.root, request["request_id"])["state"], "RECEIVED")

    def test_result_cannot_override_request_contract(self):
        request = self.prepare(message="请回复。", end_marker="[END-A]",
                               sections=["结论"])["request"]
        self.setup_sent(request)
        text = f"{request['message']['marker']}\n结论\n已核对。\n[END-A]"
        with self.assertRaises(S.DotError) as ctx:
            self.ingest(request, text, end_marker="[END-OTHER]",
                        sections=["结论"])
        self.assertIn("结束标记与请求信封不一致", str(ctx.exception))
        with self.assertRaises(S.DotError) as ctx:
            self.ingest(request, text, end_marker="[END-A]",
                        sections=["别的章节"])
        self.assertIn("回复章节与请求信封不一致", str(ctx.exception))

    def test_legacy_request_without_contract_uses_end_marker(self):
        # 历史信封（无 reply_contract/request_marker）不要求回显，但仍按请求
        # 自己的结束标记独立校验，并记录绑定级别。
        request = self.prepare(message="旧请求正文", end_marker="[END-A]",
                               request_id="DRQ-TEST-LEGACY-1")["request"]
        stored = B.load_request(self.root, request["request_id"])
        stored.pop("reply_contract", None)
        stored.pop("request_marker", None)
        B.save_request(self.root, stored)
        self.setup_sent(request)
        result = self.ingest(request, "结论：已核对。\n[END-A]")
        self.assertEqual(result["state"], "RECEIVED")
        binding = B.load_request(
            self.root, request["request_id"])["reply"]["binding"]
        self.assertFalse(binding["require_request_marker"])
        self.assertEqual(binding["level"], "end-marker")

    def test_legacy_request_without_any_binding_keeps_caller_assertion(self):
        # 既无契约也无结束标记的历史信封只能沿用调用方断言，但绑定级别如实
        # 记为 caller-only，不与内容推导混为一谈。
        request = self.prepare(message="旧请求正文",
                               request_id="DRQ-TEST-LEGACY-2")["request"]
        stored = B.load_request(self.root, request["request_id"])
        stored.pop("reply_contract", None)
        stored.pop("request_marker", None)
        stored["end_marker"] = ""
        B.save_request(self.root, stored)
        self.setup_sent(request)
        result = self.ingest(request, "结论：已核对。")
        self.assertEqual(result["state"], "RECEIVED")
        binding = B.load_request(
            self.root, request["request_id"])["reply"]["binding"]
        self.assertEqual(binding["level"], "caller-only")


if __name__ == "__main__":
    unittest.main()


class ForeignMarkerScopeTests(BridgeBase):
    """串台标记（v10.0）：只有“唯一属于另一个请求”的标记才算外来。

    任务级 ACK 之类的标记被多个请求共享：回复里引用它既不构成串台证据，
    也不是归属凭证。归属仍只由本请求自己的独立证据决定（首行请求标识）。
    """

    def test_shared_task_marker_is_not_foreign(self):
        first = self.prepare(message="请求一", end_marker="[ACK-TASK]",
                             request_id="DRQ-TEST-SHARE-1")["request"]
        self.prepare(message="请求二", end_marker="[ACK-TASK]",
                     request_id="DRQ-TEST-SHARE-2")
        self.prepare(message="请求三", end_marker="[ACK-TASK]",
                     request_id="DRQ-TEST-SHARE-3")
        foreign = B.foreign_binding_markers(self.root, first["request_id"])
        self.assertNotIn("[ACK-TASK]", foreign)
        self.assertNotIn(first["message"]["marker"], foreign)

    def test_unique_other_marker_is_foreign(self):
        self.prepare(message="旧请求", end_marker="[ACK-TASK]",
                     request_id="DRQ-TEST-SHARE-1")
        other = self.prepare(message="另一个请求", end_marker="[END-OTHER]",
                             request_id="DRQ-TEST-UNIQ-1")["request"]
        foreign = B.foreign_binding_markers(self.root,
                                            "DRQ-TEST-SHARE-1")
        self.assertIn("[END-OTHER]", foreign)
        self.assertIn(other["message"]["marker"], foreign)

    def test_reply_echoing_shared_ack_is_accepted(self):
        request = self.prepare(message="请回复。", end_marker="[ACK-TASK]",
                               request_id="DRQ-TEST-ACK-A")["request"]
        self.prepare(message="另一件事", end_marker="[ACK-TASK]",
                     request_id="DRQ-TEST-ACK-B")
        self.consume(request["request_id"])
        self.sent(request)
        B.ingest_result(self.root, result=self.result(
            request, state="WAITING", result_id="R2"))
        text = (f"{request['message']['marker']}\n结论：已核对。\n[ACK-TASK]")
        result = B.ingest_result(self.root, result=self.result(
            request, **self.reply_result(request, text=text)))
        self.assertEqual(result["state"], "RECEIVED")


class PrepareMarkerDedupTests(BridgeBase):
    def test_caller_body_with_own_marker_is_not_duplicated(self):
        marker = "[COPILOT-REQ:DRQ-TEST-DUP-1]"
        request = self.prepare(message=f"{marker}\n正文第一行",
                               request_id="DRQ-TEST-DUP-1")["request"]
        text = request["message"]["text"]
        # 外发首行唯一；正文自带的标识不再额外前置一行（契约块里的那一份是
        # 发给 Dot 的回复要求，不属于重复提示）。
        self.assertEqual(text.split("\n")[0], marker)
        self.assertEqual(text.count("正文第一行"), 1)
        self.assertFalse(text.startswith(marker + "\n" + marker))

    def test_foreign_marker_in_body_still_gets_own_prefix(self):
        other = "[COPILOT-REQ:DRQ-TEST-OTHER-9]"
        request = self.prepare(message=f"{other}\n正文",
                               request_id="DRQ-TEST-DUP-2")["request"]
        text = request["message"]["text"]
        self.assertTrue(text.startswith("[COPILOT-REQ:DRQ-TEST-DUP-2]\n"))
        self.assertIn(other, request["reply_contract"]["body_markers"])

    def test_leading_blank_lines_do_not_push_marker_off_first_line(self):
        marker = "[COPILOT-REQ:DRQ-TEST-DUP-3]"
        request = self.prepare(message=f"\n\n{marker}\n正文",
                               request_id="DRQ-TEST-DUP-3")["request"]
        text = request["message"]["text"]
        self.assertEqual(text.split("\n")[0], marker)
        self.assertFalse(text.startswith("\n"))

    def test_marker_with_suffix_is_treated_as_body(self):
        marker = "[COPILOT-REQ:DRQ-TEST-DUP-4]"
        request = self.prepare(message=f"{marker} 附言\n正文",
                               request_id="DRQ-TEST-DUP-4")["request"]
        text = request["message"]["text"]
        # 带后缀的不是独立规范首行：仍补自己的首行，后缀内容保留在正文。
        self.assertTrue(text.startswith(marker + "\n" + marker + " 附言\n"))
        self.assertIn("附言", text)
