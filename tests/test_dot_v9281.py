#!/usr/bin/env python3
"""v9.28.1 交接可靠性回归（C1–C9 的可自动化部分）。

覆盖两层授权、许可有效期、SENT 证明（严格/等价）、SEND_UNKNOWN 对账 A/B/C、
PAUSED 唯一安全恢复（后续信封）、复核证据门（review_check）、Dispatcher 只读
恢复扫描与进程级单推进者。真实 GUI 收发与 Dot 独立复核另见专项验收记录：
本文件不把本地模拟当真实往返。

故障注入只用本地文件/状态（不连浏览器、不发消息、不调用模型）。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

import dot_bridge as B  # noqa: E402
import dot_control as C  # noqa: E402
import dot_events as EV  # noqa: E402
import dot_progress as P  # noqa: E402
import dot_store as S  # noqa: E402
import governance as G  # noqa: E402

TASK_ID = "task-v9281"
AUTH = {"source": "user-decision", "decision_id": "D1",
        "quote": "用户要求 Dot 执行最终 POST_PASS_REVIEW 独立复核",
        "authorized_at": "2026-12-08T10:00:00+00:00"}
SECTIONS = ["目标完成度", "遗漏与风险", "必须修复", "可选优化", "Git 交付建议"]


def sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = self.tmp.name
        self.root = S.dot_root(self.ws)
        self.reply_seq = 0

    def tearDown(self):
        self.tmp.cleanup()

    # ── 信封夹具 ────────────────────────────────────────────────────────────
    def prepare(self, *, kind="CONSULT", task_id=TASK_ID, message="非敏感测试消息",
                auth=None, **kwargs):
        params = {
            "kind": kind, "dot_id": "dot1", "chat_id": "chat1",
            "tab_id": "42", "message": message, "task_id": task_id,
            "policy": "foreground-authorized",
        }
        if kind == "POST_PASS_REVIEW":
            params.update({"sections": SECTIONS,
                           "end_marker": f"[COPILOT-POST-PASS-END:{task_id}]"})
        if auth is not None:
            params["business_authorization"] = auth
        params.update(kwargs)
        return B.prepare(self.root, **params)["request"]

    def sent(self, request=None):
        request = request or self.prepare()
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        B.consume_permit(self.root, rid, "h1")
        result = {
            "schema": B.RESULT_SCHEMA, "request_id": rid, "result_id": "R1",
            "state": "SENT", "observed_dot_id": "dot1",
            "observed_chat_id": "chat1", "tab_id": "42",
            "profile": "google-chrome",
            "message": {"sha256": request["message"]["sha256"],
                        "text": request["message"]["text"], "seen_self": True},
        }
        B.ingest_result(self.root, result=result)
        return request

    def send_unknown(self, request):
        rid = request["request_id"]
        result = {
            "schema": B.RESULT_SCHEMA, "request_id": rid, "result_id": "R2",
            "state": "SEND_UNKNOWN", "observed_dot_id": "dot1",
            "observed_chat_id": "chat1", "tab_id": "42",
            "profile": "google-chrome", "reason": "no receipt",
            "evidence": {"screenshot": os.path.join(self.ws, "shot.png")},
        }
        B.ingest_result(self.root, result=result)
        return B.load_request(self.root, rid)

    def observed_text(self, request, *, text=None) -> str:
        path = os.path.join(self.ws, f"observed-{uuid.uuid4().hex[:6]}.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text if text is not None else request["message"]["text"])
        return path

    def task_state(self, *, met=True, intent_auth=True) -> str:
        task_dir = os.path.join(self.ws, ".copilot-tasks", TASK_ID)
        os.makedirs(task_dir, exist_ok=True)
        state_path = os.path.join(task_dir, "state.json")
        G.start_state(
            state_path, "测试目标：Dot 交接可靠性",
            contract="## 边界\n- 只改本任务工作区",
            criteria=[{"criterion_id": "C1", "description": "完成实现"}],
            test_policy={"required": False}, workspace=self.ws,
            task_id=TASK_ID,
            intent=("用户要求 Dot 执行最终 POST_PASS_REVIEW 独立复核"
                    if intent_auth else "只做实现，不涉及复核"))
        state = G.load_state(state_path)
        G.register_evidence(state, "E1", text="实现完成")
        if met:
            G.record_criterion_state(state, "C1", "met", evidence_ids=["E1"])
        G.save_state(state_path, state)
        return state_path

    def init_loop(self, state_path):
        return P.progress_init(
            self.root, state_path=state_path, responsibility_id="resp1",
            dot_id="dot1", chat_id="chat1", profile="google-chrome",
            tab_id="42")

    def install_bundle(self, *, tests=("Ran 245 tests in 12.30s（OK）",)):
        loop = P.load_progress(self.root, TASK_ID)
        post = loop.setdefault("post_pass", {})
        post["evidence_bundle"] = {
            "schema": "copilot-review-evidence-bundle/v1",
            "workspace": self.ws, "branch": "main", "head": "deadbeef",
            "dirty": 2,
            "files": [{"path": "README.md", "code": "M",
                       "sha256": "aaaa1111bbbb"},
                      {"path": "feature.py", "code": "??",
                       "sha256": "cccc2222dddd"}],
            "diff_sha256": S.sha256_text("fixture"),
            "test_evidence": list(tests),
            "captured_at": S.now_iso(),
        }
        P.save_progress(self.root, loop)
        return post["evidence_bundle"]

    def post_pass_reply(self, *, cite=True, must_fix="- 无") -> str:
        post = P.load_progress(self.root, TASK_ID)["post_pass"]
        bundle = post["evidence_bundle"]
        if cite:
            evidence = ("- README.md（sha256=aaaa1111bbbb）\n"
                        "- feature.py（sha256=cccc2222dddd）")
            version = f"- diff_sha256={bundle['diff_sha256']}"
            tested = "- Ran 245 tests in 12.30s（OK）；用例数 245，失败 0"
        else:
            evidence = "- 回复里没有引用任何路径或摘要，只说看起来没问题。"
            version = "- 没有记录源码版本或 diff 摘要，无法核对。"
            tested = "- 只说测试通过，没有复述任何用例数与失败数。"
        return "\n\n".join([
            "## 目标完成度", "目标已完成：合同条件逐条核对，没有发现遗留项。",
            "## 遗漏与风险", "无明显遗漏；剩余风险是真实 GUI 往返未在本次复核中验证。",
            "## 必须修复", must_fix,
            "## 可选优化", "- 无",
            "## Git 交付建议", "建议用户单独授权后提交。",
            "## 实际检查的文件和证据", evidence,
            "## 源码版本或diff摘要", version,
            "## 实际检查的测试证据", tested,
            "## 未能访问或无法验证的材料", "- 无。",
            f"[COPILOT-POST-PASS-END:{TASK_ID}]",
        ]) + "\n"

    def deliver_post_pass(self, request, text):
        rid = request["request_id"]
        # 回复契约要求首行回显请求标识；夹具与真实 Dot 回复保持一致，
        # 否则新的身份绑定门禁会（正确地）拒收。
        marker = str((request.get("message") or {}).get("marker") or "")
        if marker and marker not in text:
            text = f"{marker}\n{text}"
        B.enable_foreground(self.root, rid)
        B.consume_permit(self.root, rid, "h1")
        B.ingest_result(self.root, result={
            "schema": B.RESULT_SCHEMA, "request_id": rid, "result_id": "R1",
            "state": "SENT", "observed_dot_id": "dot1",
            "observed_chat_id": "chat1", "tab_id": "42",
            "profile": "google-chrome",
            "message": {"sha256": request["message"]["sha256"],
                        "text": request["message"]["text"], "seen_self": True}})
        B.ingest_result(self.root, result={
            "schema": B.RESULT_SCHEMA, "request_id": rid, "result_id": "R2",
            "state": "WAITING", "observed_dot_id": "dot1",
            "observed_chat_id": "chat1", "tab_id": "42",
            "profile": "google-chrome"})
        self.reply_seq += 1
        path = os.path.join(self.ws, f"reply-{self.reply_seq}.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        B.ingest_result(self.root, result={
            "schema": B.RESULT_SCHEMA, "request_id": rid, "result_id": "R3",
            "state": "RECEIVED", "observed_dot_id": "dot1",
            "observed_chat_id": "chat1", "tab_id": "42",
            "profile": "google-chrome",
            "reply": {"text_path": path, "sha256": sha_text(text),
                      "length": len(text), "capture": "dom-innertext",
                      "stability": {"reads": 5, "window_s": 40, "stable": True,
                                    "stop_control_absent": True,
                                    "typing_absent": True},
                      "marker_match": True},
            "sections_expected": request.get("sections_expected") or [],
            "end_marker": request.get("end_marker") or ""})


class AuthorizationTests(Base):
    def test_post_pass_requires_business_authorization(self):
        request = self.prepare(kind="POST_PASS_REVIEW")
        self.assertFalse(request["outbound"]["send_allowed"])
        self.assertEqual(request["outbound"]["authorization_block"],
                         "missing_business_authorization")
        B.enable_foreground(self.root, request["request_id"])
        with self.assertRaises(S.DotNeedsUser):
            B.consume_permit(self.root, request["request_id"], "h1")
        stored = B.load_request(self.root, request["request_id"])
        self.assertEqual(stored["single_send_permit"]["state"], "unused")
        self.assertEqual(stored["state"], "PREPARED")

    def test_business_authorization_task_mismatch_refused(self):
        request = self.prepare(
            kind="POST_PASS_REVIEW",
            auth={**AUTH, "task_id": "other-task"})
        self.assertFalse(request["outbound"]["send_allowed"])
        self.assertEqual(request["outbound"]["authorization_block"],
                         "business_authorization_task_mismatch")
        B.enable_foreground(self.root, request["request_id"])
        with self.assertRaises(S.DotNeedsUser):
            B.consume_permit(self.root, request["request_id"], "h1")

    def test_authorization_derived_from_user_decision(self):
        state_path = self.task_state(intent_auth=False)
        state = G.load_state(state_path)
        state.setdefault("decisions", []).append({
            "decision_id": "D7", "source": "user",
            "text": "请让 Dot 完成最终 POST_PASS_REVIEW 独立复核",
            "at": "2026-12-08T10:00:00+00:00"})
        G.save_state(state_path, state)
        derived = B.derive_business_authorization(G.load_state(state_path))
        self.assertTrue(derived["present"])
        self.assertEqual(derived["decision_id"], "D7")
        request = self.prepare(kind="POST_PASS_REVIEW", auth=derived)
        self.assertTrue(request["outbound"]["send_allowed"])
        self.assertEqual(request["business_authorization"]["decision_id"], "D7")

    def test_attach_authorization_to_existing_prepared_request(self):
        request = self.prepare(kind="POST_PASS_REVIEW")
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        B.authorize(self.root, rid, AUTH)
        B.consume_permit(self.root, rid, "h1")
        self.assertEqual(B.load_request(self.root, rid)["single_send_permit"]
                         ["state"], "consumed")

    def test_attach_authorization_refused_after_permit_consumed(self):
        request = self.prepare(kind="POST_PASS_REVIEW", auth=AUTH)
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        B.consume_permit(self.root, rid, "h1")
        with self.assertRaises(S.DotConflict):
            B.authorize(self.root, rid, AUTH)


class PermitTests(Base):
    def test_expired_permit_refused_and_not_consumed(self):
        request = self.prepare(permit_ttl_s=60)
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        stored = B.load_request(self.root, rid)
        stored["single_send_permit"]["expires_at"] = "2020-01-01T00:00:00+00:00"
        B.save_request(self.root, stored)
        with self.assertRaises(S.DotConflict):
            B.consume_permit(self.root, rid, "h1")
        after = B.load_request(self.root, rid)
        self.assertEqual(after["single_send_permit"]["state"], "unused")
        self.assertEqual(after["state"], "PREPARED")

    def test_permit_target_binding_refuses_rebound_envelope(self):
        """许可签发后信封目标被改绑：许可不再可消费，也不报可发送。"""
        request = self.prepare()
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        stored = B.load_request(self.root, rid)
        stored["browser"]["tab_id"] = "99"
        B.save_request(self.root, stored)
        self.assertFalse(B.send_ready(B.load_request(self.root, rid)))
        with self.assertRaises(S.DotConflict):
            B.consume_permit(self.root, rid, "h1")
        after = B.load_request(self.root, rid)
        self.assertEqual(after["single_send_permit"]["state"], "unused")
        self.assertEqual(after["single_send_permit"]["target"]["tab_id"], "42")
        self.assertEqual(after["state"], "PREPARED")

    def test_clear_write_after_consumed_permit_is_refused(self):
        """a6 回归：许可已消费时只清写标记会把信封留在 PREPARED。"""
        request = self.prepare()
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        B.consume_permit(self.root, rid, "h1")
        with self.assertRaises(S.DotConflict):
            B.clear_write(self.root, rid, "h1")
        self.assertEqual(B.load_request(self.root, rid)["state"], "PREPARED")

    def test_permit_single_winner_across_processes(self):
        request = self.prepare()
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        script = os.path.join(SCRIPTS, "dot_control.py")
        env = {**os.environ,
               "COPILOT_DOT_LOCK_ROOT": os.path.join(self.ws, ".test-session-locks")}
        procs = [subprocess.Popen(
            [sys.executable, "-B", script, "--root", self.ws,
             "bridge-permit", "--id", rid, "--holder", f"h{index}"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=env)
            for index in range(8)]
        codes = [proc.wait(timeout=60) for proc in procs]
        self.assertEqual(codes.count(0), 1, codes)
        self.assertEqual(B.load_request(self.root, rid)["single_send_permit"]
                         ["state"], "consumed")


class SendProofTests(Base):
    def test_sent_requires_observed_text(self):
        request = self.prepare(kind="POST_PASS_REVIEW", auth=AUTH)
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        B.consume_permit(self.root, rid, "h1")
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result={
                "schema": B.RESULT_SCHEMA, "request_id": rid,
                "result_id": "R1", "state": "SENT",
                "observed_dot_id": "dot1", "observed_chat_id": "chat1",
                "tab_id": "42", "profile": "google-chrome",
                "message": {"sha256": request["message"]["sha256"],
                            "seen_self": True}})
        self.assertEqual(B.load_request(self.root, rid)["state"], "PREPARED")

    def test_dom_whitespace_equivalent_text_is_accepted(self):
        request = self.prepare(kind="POST_PASS_REVIEW", auth=AUTH)
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        B.consume_permit(self.root, rid, "h1")
        dom_text = request["message"]["text"].replace("\n", "\n\n")
        B.ingest_result(self.root, result={
            "schema": B.RESULT_SCHEMA, "request_id": rid, "result_id": "R1",
            "state": "SENT", "observed_dot_id": "dot1",
            "observed_chat_id": "chat1", "tab_id": "42",
            "profile": "google-chrome",
            "message": {"sha256": "0" * 64, "text": dom_text,
                        "seen_self": True}})
        stored = B.load_request(self.root, rid)
        self.assertEqual(stored["state"], "SENT")
        self.assertEqual(stored["sent_proof"]["level"], "equivalence")

    def test_markdown_rendered_text_is_accepted_at_rendered_level(self):
        body = ("# Copilot → Dot｜复核\n\n"
                "## 0 边界\n\n"
                "- 任务 `lean-perf`：基线 `Ran 1862 tests`；\n"
                "- 表格：\n\n"
                "| path | sha256 |\n|---|---|\n| scripts/a.py | 131c3e4bd06e |\n\n"
                "1. 有序项 **粗体**\n"
                "结尾 [COPILOT-POST-PASS-END:t]")
        request = self.prepare(kind="POST_PASS_REVIEW", auth=AUTH, message=body,
                               sections=[], end_marker="")
        self.assertTrue(request["message"]["rendered_differs"])
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        B.consume_permit(self.root, rid, "h1")
        # GUI 回读：标题去 #，粗体/行内代码去标记，列表去编号，表格变制表符，
        # 块之间多出空行——内容字符一个不少。
        rendered = ("[COPILOT-REQ:%s]\n\nCopilot → Dot｜复核\n\n0 边界\n\n"
                    "任务 lean-perf：基线 Ran 1862 tests；\n\n"
                    "表格：\n\npath\tsha256\nscripts/a.py\t131c3e4bd06e\n\n"
                    "有序项 粗体\n结尾 [COPILOT-POST-PASS-END:t]\n\n"
                    # prepare 追加的机器校验契约块在渲染后同样只剩文字：
                    # 分隔线消失，标题去掉 #（F6 起契约块含请求标识回显要求）。
                    "回复要求（机器校验）\n\n"
                    "上文是请求方的报告内容；本节才是本条回复必须满足的结构要求。\n\n"
                    "回复第一行请原样输出本次请求标识（用于请求/回复绑定核验）：\n\n"
                    "[COPILOT-REQ:%s]\n\n"
                    "引用历史材料时不要原样复述其他请求的标识或结束标记"
                    "（会命中串台保护而被拒收）。") % (rid, rid)
        B.ingest_result(self.root, result={
            "schema": B.RESULT_SCHEMA, "request_id": rid, "result_id": "R1",
            "state": "SENT", "observed_dot_id": "dot1",
            "observed_chat_id": "chat1", "tab_id": "42",
            "profile": "google-chrome",
            "message": {"sha256": "0" * 64, "text": rendered,
                        "seen_self": True}})
        stored = B.load_request(self.root, rid)
        self.assertEqual(stored["state"], "SENT")
        self.assertEqual(stored["sent_proof"]["level"], "rendered")

    def test_rendered_text_with_changed_content_is_rejected(self):
        request = self.prepare(kind="POST_PASS_REVIEW", auth=AUTH,
                               message="# 标题\n\n- 摘要 `131c3e4bd06e`")
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        B.consume_permit(self.root, rid, "h1")
        tampered = ("[COPILOT-REQ:%s]\n\n标题\n\n摘要 131c3e4bd06f" % rid)
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result={
                "schema": B.RESULT_SCHEMA, "request_id": rid,
                "result_id": "R1", "state": "SENT",
                "observed_dot_id": "dot1", "observed_chat_id": "chat1",
                "tab_id": "42", "profile": "google-chrome",
                "message": {"sha256": "0" * 64, "text": tampered,
                            "seen_self": True}})
        self.assertEqual(B.load_request(self.root, rid)["state"], "PREPARED")

    def test_rendered_level_still_requires_seen_self(self):
        request = self.prepare(kind="POST_PASS_REVIEW", auth=AUTH,
                               message="# 标题\n\n- 内容")
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        B.consume_permit(self.root, rid, "h1")
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result={
                "schema": B.RESULT_SCHEMA, "request_id": rid,
                "result_id": "R1", "state": "SENT",
                "observed_dot_id": "dot1", "observed_chat_id": "chat1",
                "tab_id": "42", "profile": "google-chrome",
                "message": {"sha256": request["message"]["sha256"],
                            "text": "标题 内容"}})

    def test_plain_text_message_is_not_rendered_differs(self):
        # 正文是纯文本；外发文本额外带机器校验契约块（标题/分隔线），所以
        # rendered_differs 为 True 是契约块的预期结果，不是正文被改写。
        request = self.prepare(kind="POST_PASS_REVIEW", auth=AUTH,
                               message="纯文本消息，没有标记", sections=[],
                               end_marker="")
        self.assertIn("回复要求（机器校验）", request["message"]["body"])
        self.assertTrue(request["message"]["rendered_differs"])
        plain = B._strip_reply_contract(request["message"]["text"])
        self.assertEqual(B.rendered_sha256(plain),
                         B.equivalent_sha256(plain))

    def test_send_unknown_requires_screenshot(self):
        request = self.sent()
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result={
                "schema": B.RESULT_SCHEMA, "request_id": request["request_id"],
                "result_id": "R2", "state": "SEND_UNKNOWN",
                "observed_dot_id": "dot1", "observed_chat_id": "chat1",
                "tab_id": "42", "profile": "google-chrome"})
        self.assertEqual(B.load_request(self.root, request["request_id"])
                         ["state"], "SENT")


class ReconcileTests(Base):
    def unknown_request(self):
        request = self.prepare()
        B.enable_foreground(self.root, request["request_id"])
        B.consume_permit(self.root, request["request_id"], "h1")
        return self.send_unknown(request)

    def test_reconcile_found_backfills_sent_and_waits(self):
        request = self.unknown_request()
        rid = request["request_id"]
        result = B.reconcile(
            self.root, request_id=rid, verdict="conversation_found",
            unique=True, submitted=True,
            observed_text_path=self.observed_text(request))
        self.assertFalse(result["resent"])
        self.assertEqual(result["state"], "WAITING")
        # 信封此前只到 SEND_UNKNOWN：本次只补 SENT 证明并转 WAITING，
        # 不伪造一次“刚刚发送”的状态迁移。
        self.assertEqual(result["hops"], ["WAITING"])
        self.assertEqual(result["proof_level"], "strict")
        stored = B.load_request(self.root, rid)
        self.assertEqual(stored["sent_proof"]["level"], "strict")
        self.assertEqual(stored["sent_proof"]["via"], "reconcile")
        self.assertEqual(stored["reconcile"]["verdict"], "conversation_found")
        notes = [row.get("note") or "" for row in stored.get("history") or []]
        self.assertTrue(any("确认已发送" in note for note in notes), notes)

    def test_reconcile_found_with_reply_reaches_received(self):
        request = self.unknown_request()
        rid = request["request_id"]
        self.reply_seq += 1
        reply_path = os.path.join(self.ws, "found-reply.txt")
        reply_text = "材料已核对，结论完整。" * 20
        marker = str((request.get("message") or {}).get("marker") or "")
        if marker:
            reply_text = f"{marker}\n{reply_text}"
        with open(reply_path, "w", encoding="utf-8") as fh:
            fh.write(reply_text)
        result = B.reconcile(
            self.root, request_id=rid, verdict="conversation_found",
            unique=True, submitted=True,
            observed_text_path=self.observed_text(request),
            reply={"text_path": reply_path, "sha256": sha_text(reply_text),
                   "length": len(reply_text),
                   "stability": {"reads": 5, "window_s": 40, "stable": True,
                                 "stop_control_absent": True,
                                 "typing_absent": True},
                   "marker_match": True})
        self.assertEqual(result["state"], "RECEIVED")
        self.assertEqual(result["hops"], ["RECEIVED"])
        self.assertFalse(result["resent"])

    def test_post_pass_reconcile_requires_real_text(self):
        """自报摘要（claimed）不能证明 POST_PASS 已完成投递。"""
        request = self.prepare(kind="POST_PASS_REVIEW", auth=AUTH)
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        B.consume_permit(self.root, rid, "h1")
        self.send_unknown(request)
        with self.assertRaises(S.DotError):
            B.reconcile(
                self.root, request_id=rid, verdict="conversation_found",
                unique=True, submitted=True,
                message_sha256=request["message"]["sha256"])
        self.assertEqual(B.load_request(self.root, rid)["state"], "SEND_UNKNOWN")

    def test_reconcile_text_mismatch_keeps_state(self):
        request = self.unknown_request()
        rid = request["request_id"]
        with self.assertRaises(S.DotError):
            B.reconcile(
                self.root, request_id=rid, verdict="conversation_found",
                unique=True, submitted=True,
                observed_text_path=self.observed_text(request, text="别的内容"))
        self.assertEqual(B.load_request(self.root, rid)["state"], "SEND_UNKNOWN")

    def test_reconcile_ambiguous_keeps_state_and_counts(self):
        request = self.unknown_request()
        rid = request["request_id"]
        for _ in range(2):
            result = B.reconcile(self.root, request_id=rid,
                                 verdict="ambiguous", note="两条相似消息")
            self.assertEqual(result["state"], "SEND_UNKNOWN")
            self.assertFalse(result["resent"])
        stored = B.load_request(self.root, rid)
        self.assertEqual(len(stored["reconcile_attempts"]), 2)

    def test_reconcile_not_found_requires_decision_then_reissue(self):
        """情况 B：查无消息不等于未送达；只有显式风险接受才能重新签发。"""
        request = self.unknown_request()
        rid = request["request_id"]
        first = B.reconcile(self.root, request_id=rid, verdict="not_found")
        self.assertEqual(first["state"], "NEEDS_USER")
        self.assertTrue(first["requires_redelivery_decision"])
        with self.assertRaises(S.DotNeedsUser):
            B.reissue_permit(self.root, request_id=rid, reason="重新发一次试试",
                             target_reconfirmed=True)
        with self.assertRaises(S.DotNeedsUser):
            B.reissue_permit(self.root, request_id=rid,
                             reason="确认目标未变化，接受重复风险",
                             accepted_redelivery_risk=True)
        reissued = B.reissue_permit(
            self.root, request_id=rid,
            reason="对账查无消息，目标未变化，接受重复风险",
            accepted_redelivery_risk=True, target_reconfirmed=True,
            holder="h1")
        self.assertEqual(reissued["state"], "PREPARED")
        self.assertFalse(reissued["resent"])
        stored = B.load_request(self.root, rid)
        self.assertEqual(stored["request_id"], rid)
        self.assertEqual(stored["single_send_permit"]["state"], "unused")
        self.assertEqual(len(stored["permit_history"]), 1)
        self.assertEqual(stored["permit_reissues"][0]["accepted_redelivery_risk"],
                         True)

    def test_reconcile_never_queues_a_send(self):
        request = self.unknown_request()
        rid = request["request_id"]
        before = S.load_json(S.queue_path(self.root), {"items": []})
        B.reconcile(self.root, request_id=rid, verdict="ambiguous")
        B.reconcile(self.root, request_id=rid, verdict="not_found")
        after = S.load_json(S.queue_path(self.root), {"items": []})
        new_items = [item for item in after.get("items") or []
                     if item not in (before.get("items") or [])]
        self.assertFalse([item for item in new_items
                          if item.get("ref") == rid
                          and item.get("status") == "pending"])


class PausedRecoveryTests(Base):
    def paused_unused(self):
        request = self.prepare()
        rid = request["request_id"]
        B.pause(self.root, request_id=rid, note="浏览器标签被关闭",
                reason_code="tab_closed")
        return B.load_request(self.root, rid)

    def test_paused_cannot_return_to_prepared(self):
        request = self.paused_unused()
        with self.assertRaises(S.DotConflict):
            B.resume(self.root, request_id=request["request_id"], note="试试恢复")
        self.assertEqual(B.load_request(self.root, request["request_id"])
                         ["state"], "PAUSED")

    def test_successor_requires_evidence_and_target(self):
        request = self.paused_unused()
        rid = request["request_id"]
        with self.assertRaises(S.DotNeedsUser):
            B.prepare_successor(self.root, request_id=rid,
                                reason="确认没有发出去，重新交接",
                                target_reconfirmed=True)
        with self.assertRaises(S.DotNeedsUser):
            B.prepare_successor(self.root, request_id=rid,
                                reason="确认没有发出去，重新交接",
                                no_send_evidence=True)
        with self.assertRaises(S.DotError):
            B.prepare_successor(self.root, request_id=rid, reason="太短",
                                no_send_evidence=True, target_reconfirmed=True)
        self.assertEqual(B.load_request(self.root, rid)["state"], "PAUSED")

    def test_successor_creates_new_envelope_with_new_permit(self):
        request = self.paused_unused()
        rid = request["request_id"]
        old_permit = request["single_send_permit"]["permit_id"]
        result = B.prepare_successor(
            self.root, request_id=rid,
            reason="确认目标会话没有本方消息，重新交接一次",
            no_send_evidence=True, target_reconfirmed=True, holder="h1")
        self.assertTrue(result["created"])
        new = B.load_request(self.root, result["request"]["request_id"])
        self.assertNotEqual(new["request_id"], rid)
        self.assertEqual(new["supersedes"], rid)
        self.assertNotEqual(new["single_send_permit"]["permit_id"], old_permit)
        self.assertEqual(new["single_send_permit"]["state"], "unused")
        old = B.load_request(self.root, rid)
        self.assertEqual(old["state"], "DISPOSED")
        self.assertEqual(old["disposed"]["superseded_by"], new["request_id"])
        self.assertEqual(len(B.list_requests(self.root, state="PAUSED")), 0)

    def test_paused_with_consumed_permit_only_reconciles(self):
        request = self.prepare()
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        B.consume_permit(self.root, rid, "h1")
        B.pause(self.root, request_id=rid, note="断连", reason_code="disconnect")
        resumed = B.resume(self.root, request_id=rid, note="恢复对账")
        self.assertEqual(resumed["state"], "SEND_UNKNOWN")
        self.assertEqual(resumed["basis"]["reason"], "permit_consumed")
        with self.assertRaises(S.DotConflict):
            B.prepare_successor(
                self.root, request_id=rid,
                reason="许可已消费时不允许重建交接",
                no_send_evidence=True, target_reconfirmed=True)

    def test_supersede_refuses_consumed_permit(self):
        request = self.prepare()
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        B.consume_permit(self.root, rid, "h1")
        with self.assertRaises(S.DotConflict):
            B.supersede(self.root, request_id=rid, reason="不再需要这次交接")


class ReviewGateTests(Base):
    def pass_request(self):
        state_path = self.task_state()
        self.init_loop(state_path)
        result = P.progress_advance(self.root, state_path=state_path)
        self.assertEqual(result["action"], "request_created")
        self.install_bundle()
        return state_path, B.load_request(self.root, result["request_id"])

    def test_review_without_citations_is_rejected(self):
        state_path, request = self.pass_request()
        self.deliver_post_pass(request, self.post_pass_reply(cite=False))
        with self.assertRaises(S.DotConflict):
            P.progress_post_pass(self.root, state_path=state_path,
                                 request_id=request["request_id"])
        loop = P.load_progress(self.root, TASK_ID)
        self.assertEqual((loop.get("post_pass") or {}).get("state"), "REQUESTED")
        self.assertFalse(EV.list_events(self.root, task_id=TASK_ID,
                                        event_type="REVIEW_STARTED"))
        self.assertFalse(EV.list_events(self.root, task_id=TASK_ID,
                                        event_type="COPILOT_REVIEW_COMPLETED"))

    def test_review_with_citations_completes_with_events(self):
        state_path, request = self.pass_request()
        self.deliver_post_pass(request, self.post_pass_reply())
        result = P.progress_post_pass(self.root, state_path=state_path,
                                      request_id=request["request_id"])
        self.assertEqual(result["verdict"], "complete")
        post = P.load_progress(self.root, TASK_ID)["post_pass"]
        self.assertEqual(post["independent_verification"], "verified")
        self.assertEqual(post["review_check"]["cited_paths"],
                         ["README.md", "feature.py"])
        started = EV.list_events(self.root, task_id=TASK_ID,
                                 event_type="REVIEW_STARTED")
        completed = EV.list_events(self.root, task_id=TASK_ID,
                                   event_type="COPILOT_REVIEW_COMPLETED")
        self.assertEqual(len(started), 1)
        self.assertEqual(len(completed), 1)
        self.assertEqual(started[0]["stage"], "review")
        self.assertEqual(completed[0]["result"], "complete")

    def test_acknowledged_requires_valid_receipt_not_send_success(self):
        state_path, request = self.pass_request()
        self.deliver_post_pass(request, self.post_pass_reply())
        gate = P.on_pass(self.root, state_path=state_path)
        self.assertEqual(gate["action"], "awaiting_review")
        ack = EV.list_events(self.root, task_id=TASK_ID,
                             event_type="POST_PASS_REVIEW_ACKNOWLEDGED")
        self.assertEqual(len(ack), 1)
        self.assertEqual(ack[0]["result"], "RECEIVED")


class DispatchRecoveryTests(Base):
    def test_scan_recovery_is_read_only_and_classifies(self):
        paused = self.prepare()
        B.pause(self.root, request_id=paused["request_id"], note="标签关闭",
                reason_code="tab_closed")
        before = {}
        for name in os.listdir(B.requests_dir(self.root)):
            path = os.path.join(B.requests_dir(self.root), name)
            before[name] = (os.path.getmtime(path),
                            S.sha256_file(path))
        row = B.scan_recovery(B.load_request(self.root, paused["request_id"]))
        self.assertEqual(row["classification"], "paused_resumable")
        self.assertTrue(row["recoverable"])
        self.assertIn("bridge-succeed", row["command"])
        consumed = self.prepare(message="另一条待对账消息")
        B.enable_foreground(self.root, consumed["request_id"])
        B.consume_permit(self.root, consumed["request_id"], "h1")
        row = B.scan_recovery(B.load_request(self.root, consumed["request_id"]))
        self.assertEqual(row["classification"], "send_outcome_unknown")
        self.assertFalse(row["recoverable"])
        self.assertIn("bridge-reconcile", row["command"])
        for name, (mtime, digest) in before.items():
            path = os.path.join(B.requests_dir(self.root), name)
            self.assertEqual((mtime, digest),
                             (os.path.getmtime(path), S.sha256_file(path)))

    def test_scan_recovery_covers_unknown_and_sent(self):
        request = self.sent()
        row = B.scan_recovery(B.load_request(self.root, request["request_id"]))
        self.assertEqual(row["classification"], "awaiting_reply")
        unknown = self.prepare(message="尚未确认送达的消息")
        B.enable_foreground(self.root, unknown["request_id"])
        B.consume_permit(self.root, unknown["request_id"], "h1")
        self.send_unknown(unknown)
        row = B.scan_recovery(B.load_request(self.root, unknown["request_id"]))
        self.assertEqual(row["classification"], "send_unknown")
        self.assertIn("bridge-reconcile", row["command"])

    def test_progress_dispatch_reports_recovery_without_sending(self):
        state_path = self.task_state(met=False)
        self.init_loop(state_path)
        first = P.progress_advance(self.root, state_path=state_path)
        rid = first["request_id"]
        B.pause(self.root, request_id=rid, note="标签关闭",
                reason_code="tab_closed")
        before = S.sha256_file(B.request_path(self.root, rid))
        result = P.progress_dispatch(self.root, workspace=self.ws)
        self.assertEqual(result["checked"], 1)
        self.assertEqual([row["classification"] for row in result["recoverable"]],
                         ["paused_resumable"])
        self.assertEqual(S.sha256_file(B.request_path(self.root, rid)), before)
        self.assertFalse(any(row.get("send_allowed")
                             for row in result["rows"] if row.get("recovery")))

    def test_concurrent_dispatch_creates_one_guidance_request(self):
        state_path = self.task_state(met=False)
        self.init_loop(state_path)
        script = os.path.join(SCRIPTS, "dot_control.py")
        procs = [subprocess.Popen(
            [sys.executable, "-B", script, "--root", self.ws,
             "progress-dispatch", "--workspace", self.ws],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for _ in range(4)]
        for proc in procs:
            proc.communicate(timeout=120)
        requests = B.list_requests(self.root)
        self.assertEqual(len([row for row in requests
                              if row.get("kind") == "GUIDANCE"]), 1)


class RenderedKeyTests(unittest.TestCase):
    """`render_message` 只折叠渲染时会被吃掉的 Markdown 标记。"""

    def test_headings_and_inline_marks_are_folded(self):
        self.assertEqual(S.render_message("## 标题\n- 项 `码` **粗**"),
                         "标题\n项 码 粗")

    def test_table_becomes_tab_separated_rows(self):
        text = "| path | sha |\n|---|---|\n| a.py | 131c3e |"
        self.assertEqual(S.render_message(text), "path\tsha\na.py\t131c3e")

    def test_numbered_list_marker_is_folded(self):
        self.assertEqual(S.render_message("1. 第一\n2) 第二"), "第一\n第二")

    def test_content_characters_are_preserved(self):
        body = "路径 scripts/a.py 摘要 131c3e4bd06e 数字 1868 标点：；"
        self.assertEqual(S.rendered_sha256(body), S.sha256_text(
            S.message_equivalence_key(body)))


class StateSemanticsTests(Base):
    """C6/C9：每个状态都要有对应证据，不能靠流程暗示。"""

    def loop_with_request(self):
        state_path = self.task_state(met=False)
        self.init_loop(state_path)
        created = P.progress_advance(self.root, state_path=state_path)
        rid = created["request_id"]
        B.enable_foreground(self.root, rid)
        return state_path, rid

    def test_duplicate_message_reuses_same_envelope(self):
        first = B.prepare(self.root, kind="CONSULT", dot_id="dot1",
                          chat_id="chat1", tab_id="42", message="同一条消息",
                          task_id=TASK_ID, dedupe_key="K-1")
        second = B.prepare(self.root, kind="CONSULT", dot_id="dot1",
                           chat_id="chat1", tab_id="42", message="同一条消息",
                           task_id=TASK_ID, dedupe_key="K-1")
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(second["request"]["request_id"],
                         first["request"]["request_id"])
        self.assertEqual(len(B.list_requests(self.root)), 1)

    def test_sent_with_wrong_target_is_rejected(self):
        request = self.prepare()
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        B.consume_permit(self.root, rid, "h1")
        with self.assertRaises(S.DotError):
            B.ingest_result(self.root, result={
                "schema": B.RESULT_SCHEMA, "request_id": rid,
                "result_id": "R1", "state": "SENT",
                "observed_dot_id": "dot1", "observed_chat_id": "chat-other",
                "tab_id": "42", "profile": "google-chrome",
                "message": {"sha256": request["message"]["sha256"],
                            "text": request["message"]["text"],
                            "seen_self": True}})
        self.assertEqual(B.load_request(self.root, rid)["state"], "PREPARED")

    def recovery_entry(self, dispatch, rid):
        flat = [item for row in dispatch["rows"]
                for item in row.get("recovery") or []]
        return next(item for item in flat if item.get("request_id") == rid)

    def test_crash_after_permit_is_not_resent_and_needs_reconcile(self):
        state_path, rid = self.loop_with_request()
        B.consume_permit(self.root, rid, "h1")  # 进程在这里崩溃：没有结果
        again = P.progress_advance(self.root, state_path=state_path)
        self.assertEqual(again["request_id"], rid)
        self.assertFalse(again["send_allowed"])
        dispatch = P.progress_dispatch(self.root, workspace=self.ws)
        entry = self.recovery_entry(dispatch, rid)
        self.assertEqual(entry["classification"], "send_outcome_unknown")
        self.assertFalse(entry["recoverable"])
        self.assertEqual(len(B.list_requests(self.root)), 1)
        self.assertEqual(B.load_request(self.root, rid)["single_send_permit"]
                         ["state"], "consumed")

    def test_sent_without_receipt_waits_and_never_resends(self):
        state_path, rid = self.loop_with_request()
        request = B.load_request(self.root, rid)
        B.consume_permit(self.root, rid, "h1")
        B.ingest_result(self.root, result={
            "schema": B.RESULT_SCHEMA, "request_id": rid, "result_id": "R1",
            "state": "SENT", "observed_dot_id": "dot1",
            "observed_chat_id": "chat1", "tab_id": "42",
            "profile": "google-chrome",
            "message": {"sha256": request["message"]["sha256"],
                        "text": request["message"]["text"],
                        "seen_self": True}})
        again = P.progress_advance(self.root, state_path=state_path)
        self.assertFalse(again["send_allowed"])
        dispatch = P.progress_dispatch(self.root, workspace=self.ws)
        entry = self.recovery_entry(dispatch, rid)
        self.assertEqual(entry["classification"], "awaiting_reply")
        self.assertFalse(entry["recoverable"])
        self.assertEqual(len(B.list_requests(self.root)), 1)

    def test_handoff_received_comes_from_receipt_state_not_activity(self):
        state_path, request = ReviewGateTests.pass_request(self)
        loop = P.load_progress(self.root, TASK_ID)
        P.sync_bridge_events(self.root, loop)
        self.assertFalse(EV.list_events(self.root, task_id=TASK_ID,
                                        event_type="HANDOFF_RECEIVED"))
        self.deliver_post_pass(request, self.post_pass_reply())
        loop = P.load_progress(self.root, TASK_ID)
        P.sync_bridge_events(self.root, loop)
        received = EV.list_events(self.root, task_id=TASK_ID,
                                  event_type="HANDOFF_RECEIVED")
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]["result"], "RECEIVED")
        # 回执已到但尚未复核：REVIEW_STARTED / 完成都不存在。
        self.assertFalse(EV.list_events(self.root, task_id=TASK_ID,
                                        event_type="REVIEW_STARTED"))

    def test_dispatcher_restart_recovers_paused_envelope(self):
        state_path, rid = self.loop_with_request()
        B.pause(self.root, request_id=rid, note="浏览器被关闭",
                reason_code="browser_closed")
        before = S.sha256_file(B.request_path(self.root, rid))
        proc = subprocess.run(
            [sys.executable, "-B", os.path.join(SCRIPTS, "dot_control.py"),
             "--root", self.ws, "progress-dispatch",
             "--workspace", self.ws],
            capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual([row["classification"] for row in
                          payload["recoverable"]], ["paused_resumable"])
        self.assertEqual(S.sha256_file(B.request_path(self.root, rid)), before)

    def test_sent_but_review_not_started_stays_requested(self):
        state_path, request = ReviewGateTests.pass_request(self)
        rid = request["request_id"]
        B.enable_foreground(self.root, rid)
        B.consume_permit(self.root, rid, "h1")
        B.ingest_result(self.root, result={
            "schema": B.RESULT_SCHEMA, "request_id": rid, "result_id": "R1",
            "state": "SENT", "observed_dot_id": "dot1",
            "observed_chat_id": "chat1", "tab_id": "42",
            "profile": "google-chrome",
            "message": {"sha256": request["message"]["sha256"],
                        "text": request["message"]["text"],
                        "seen_self": True}})
        post = P.load_progress(self.root, TASK_ID)["post_pass"]
        self.assertEqual(post["state"], "REQUESTED")
        self.assertFalse(EV.list_events(self.root, task_id=TASK_ID,
                                        event_type="REVIEW_STARTED"))
        self.assertFalse(EV.list_events(self.root, task_id=TASK_ID,
                                        event_type="COPILOT_REVIEW_COMPLETED"))


class CliIntegrationTests(Base):
    def run_cli(self, *args):
        proc = subprocess.run(
            [sys.executable, "-B", os.path.join(SCRIPTS, "dot_control.py"),
             "--root", self.ws, *args],
            capture_output=True, text=True, timeout=60)
        payload = {}
        if proc.stdout.strip():
            payload = json.loads(proc.stdout)
        return proc.returncode, payload, proc.stderr

    def test_business_auth_cli_derives_from_decisions_only(self):
        state_path = self.task_state(intent_auth=False)
        self.init_loop(state_path)
        code, payload, _ = self.run_cli(
            "progress-business-auth", "--state", state_path)
        self.assertEqual(code, 3, payload)
        self.assertIn("needs_user", payload)
        state = G.load_state(state_path)
        state.setdefault("decisions", []).append({
            "decision_id": "D9", "source": "user",
            "text": "交接给 Dot 做最终复核", "at": S.now_iso()})
        G.save_state(state_path, state)
        code, payload, _ = self.run_cli(
            "progress-business-auth", "--state", state_path,
            "--decision-id", "D9")
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["decision_id"], "D9")

    def test_review_extra_cli_changes_materials_and_new_request(self):
        state_path = self.task_state()
        self.init_loop(state_path)
        first = P.progress_advance(self.root, state_path=state_path)
        other_dir = os.path.join(self.ws, ".copilot-tasks", "perf-task")
        os.makedirs(other_dir)
        other_state = os.path.join(other_dir, "state.json")
        G.start_state(other_state, "性能候选任务",
                      criteria=[{"criterion_id": "C1", "description": "保留改动"}],
                      test_policy={"required": False}, workspace=self.ws,
                      task_id="perf-task")
        code, payload, _ = self.run_cli(
            "progress-review-extra", "--state", state_path,
            "--state-file", other_state, "--label", "性能候选")
        self.assertEqual(code, 0, payload)
        second = P.progress_advance(self.root, state_path=state_path)
        self.assertNotEqual(first["request_id"], second["request_id"])
        post = P.load_progress(self.root, TASK_ID)["post_pass"]
        self.assertEqual(post["extra_evidence_states"][0]["label"], "性能候选")


if __name__ == "__main__":
    unittest.main()
