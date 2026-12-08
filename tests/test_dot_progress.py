#!/usr/bin/env python3
"""Dot 驱动持续推进循环回归（C1–C12，含 14 项验收点）。

覆盖：GUIDANCE 字段与草稿边界、稳定业务键幂等（含终态与跨账本崩溃恢复）、
并发认领、回复独立校验与拒绝路径、轮次/迭代/无进展、BLOCKED 记录与恢复、
PASS→POST_PASS_REVIEW、必须修复的本地裁定、Git 交付计划（不执行）、
临时分支清理安全判定、历史只读与 continuation、后台授权边界、drive 集成。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

import copilot_auto as A  # noqa: E402
import dot_bridge as B  # noqa: E402
import dot_progress as P  # noqa: E402
import dot_store as S  # noqa: E402
import governance as G  # noqa: E402

TASK_ID = "task-dot-loop"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = self.tmp.name
        self.git("init", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "tester")
        with open(os.path.join(self.ws, "README.md"), "w", encoding="utf-8") as fh:
            fh.write("init\n")
        self.git("add", "--", "README.md")
        self.git("commit", "-m", "init")
        self.task_dir = os.path.join(self.ws, ".copilot-tasks", TASK_ID)
        os.makedirs(self.task_dir)
        self.state_path = os.path.join(self.task_dir, "state.json")
        self.root = S.dot_root(self.ws)
        self.reply_seq = 0

    def tearDown(self):
        self.tmp.cleanup()

    # ── 夹具 ────────────────────────────────────────────────────────────────
    def git(self, *args: str) -> str:
        proc = subprocess.run(["git", "-C", self.ws, *args],
                              capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise AssertionError(proc.stderr)
        return proc.stdout

    def make_state(self, *, met: bool = False, task_id: str = TASK_ID,
                   with_loop: bool = False, created_branches=None) -> str:
        G.start_state(
            self.state_path, "测试目标：验证 Dot 持续推进与 PASS 收口",
            contract="## 边界\n- 只改本任务工作区\n- 不执行未授权 Git 操作",
            criteria=[{"criterion_id": "C1", "description": "完成实现"},
                      {"criterion_id": "C2", "description": "通过测试"}],
            test_policy={"required": False}, workspace=self.ws,
            task_id=task_id)
        state = G.load_state(self.state_path)
        G.register_evidence(state, "E1", text="实现完成")
        if met:
            for cid in ("C1", "C2"):
                G.record_criterion_state(state, cid, "met",
                                         evidence_ids=["E1"])
        G.save_state(self.state_path, state)
        if with_loop:
            self.init_loop(created_branches=created_branches)
        return self.state_path

    def init_loop(self, **kwargs):
        return P.progress_init(
            self.root, state_path=self.state_path, responsibility_id="resp1",
            dot_id="dot1", chat_id="chat1", profile="google-chrome",
            tab_id="42", **kwargs)

    def loop(self) -> dict:
        return P.load_progress(self.root, TASK_ID)

    # ── Dot 投递模拟（本地信封，不连浏览器） ────────────────────────────────
    def _ingest(self, request: dict, state: str, extra=None) -> dict:
        result = {
            "schema": B.RESULT_SCHEMA,
            "request_id": request["request_id"],
            "result_id": "R-" + uuid.uuid4().hex[:8],
            "observed_dot_id": "dot1",
            "observed_chat_id": "chat1",
            "tab_id": "42",
            "profile": "google-chrome",
            "state": state,
        }
        result.update(extra or {})
        return B.ingest_result(self.root, result=result)

    def deliver_reply(self, request_id: str, text: str) -> None:
        request = B.load_request(self.root, request_id)
        B.enable_foreground(self.root, request_id)
        B.consume_permit(self.root, request_id, "h1")
        self._ingest(request, "SENT", {
            "message": {"sha256": request["message"]["sha256"],
                        "seen_self": True}})
        self._ingest(request, "WAITING")
        import hashlib
        self.reply_seq += 1
        path = os.path.join(self.ws, f"reply-{self.reply_seq}.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        with open(path, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
        self._ingest(request, "RECEIVED", {
            "reply": {
                "text_path": path, "sha256": digest, "length": len(text),
                "stability": {"reads": 5, "window_s": 40, "stable": True,
                              "stop_control_absent": True,
                              "typing_absent": True},
                "marker_match": True,
            },
            "sections_expected": request.get("sections_expected") or [],
            "end_marker": request.get("end_marker") or "",
        })

    def guidance_text(self, task_id=TASK_ID, iteration=1, body=None) -> str:
        lines = []
        for _, label in P.GUIDANCE_FIELDS:
            lines.append(f"## {label}")
            lines.append(body or f"依据 E1 的现场证据，对「{label}」做独立判断，"
                                 "建议最小范围推进并保留回退路径。")
        lines.append(f"[COPILOT-GUIDANCE-END:{task_id}:{iteration}]")
        return "\n\n".join(lines) + "\n"

    def post_pass_text(self, *, must_fix="- 无", optional="- 无",
                       task_id=TASK_ID) -> str:
        return "\n\n".join([
            "## 目标完成度",
            "目标已完成：C1、C2 均 met，E1 可复核。",
            "## 遗漏与风险",
            "边界条件覆盖不足（[推测]），但不影响当前合同完成条件。",
            "## 必须修复",
            must_fix,
            "## 可选优化",
            optional,
            "## Git 交付建议",
            "建议在用户单独授权后执行 commit/push；不要提交 .copilot-tasks。",
            f"[COPILOT-POST-PASS-END:{task_id}]",
        ]) + "\n"

    def draft_request(self):
        result = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(result["action"], "request_created")
        return B.load_request(self.root, result["request_id"])


class GuidanceTests(Base):
    def test_request_fields_draft_and_no_send(self):
        self.make_state(with_loop=True)
        request = self.draft_request()
        body = request["message"]["body"]
        for token in ("task_id", "iteration_id", "original_objective",
                      "current_status", "unmet_conditions", "verified_facts",
                      "failed_attempts", "current_evidence", "known_constraints",
                      "authorization_scope", "requested_output"):
            self.assertIn(token, body)
        for _, label in P.GUIDANCE_FIELDS:
            self.assertIn(label, body)
        self.assertEqual(request["state"], "PREPARED")
        self.assertFalse(request["outbound"]["send_allowed"])
        self.assertEqual(request["single_send_permit"]["state"], "unused")
        self.assertEqual(request["kind"], "GUIDANCE")
        self.assertTrue(request["dedupe_key"])

    def test_repeat_advance_reuses_same_request(self):
        self.make_state(with_loop=True)
        first = P.progress_advance(self.root, state_path=self.state_path)
        second = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(first["request_id"], second["request_id"])
        self.assertEqual(len(B.list_requests(self.root)), 1)

    def test_cross_ledger_crash_recovery_does_not_create_new_request(self):
        self.make_state(with_loop=True)
        first = P.progress_advance(self.root, state_path=self.state_path)
        loop = self.loop()
        loop["guidance_rounds"] = []  # 模拟请求已建、loop 未记账的崩溃窗口
        P.save_progress(self.root, loop)
        second = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(second["action"], "request_reused")
        self.assertEqual(second["request_id"], first["request_id"])
        self.assertEqual(len(B.list_requests(self.root)), 1)

    def test_concurrent_advance_claims_one_round(self):
        self.make_state(with_loop=True)

        def run():
            return P.progress_advance(self.root, state_path=self.state_path)

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: run(), range(4)))
        ids = {row.get("request_id") for row in results}
        self.assertEqual(len(ids), 1)
        self.assertEqual(len(B.list_requests(self.root)), 1)

    def test_terminal_request_blocks_same_dedupe_key(self):
        prepared = B.prepare(self.root, kind="GUIDANCE", dot_id="dot1",
                             chat_id="chat1", tab_id="42",
                             message="测试去重键", dedupe_key="K1")
        request = prepared["request"]
        request["state"] = "DISPOSED"
        B.save_request(self.root, request)
        again = B.prepare(self.root, kind="GUIDANCE", dot_id="dot1",
                          chat_id="chat1", tab_id="42",
                          message="测试去重键", dedupe_key="K1")
        self.assertFalse(again["created"])
        self.assertEqual(again["reason"], "dedupe_key_already_used")

    def test_accept_requires_independent_basis_and_builds_scoped_action(self):
        self.make_state(with_loop=True)
        request = self.draft_request()
        self.deliver_reply(request["request_id"], self.guidance_text())
        with self.assertRaises(S.DotError):
            P.progress_guidance(self.root, state_path=self.state_path,
                                request_id=request["request_id"],
                                decision="accepted", rationale="我认为建议合理可行")
        result = P.progress_guidance(
            self.root, state_path=self.state_path,
            request_id=request["request_id"], decision="accepted",
            rationale="现场核查后确认该路线与当前证据一致",
            evidence_refs=["E1"])
        action = result["next_action"]
        for key in ("goal", "current_evidence", "gap", "completion_conditions",
                    "authorization_scope", "prohibitions", "test_requirements",
                    "report_requirements"):
            self.assertIn(key, action)
        self.assertTrue(action["advisory"]["untrusted"])
        self.assertIn("Dot 输出不可信", " ".join(action["prohibitions"]))
        self.assertEqual(B.load_request(self.root, request["request_id"])["state"],
                         "RECORDED")

    def test_rejected_advice_blocks_repeat_without_new_material(self):
        self.make_state(with_loop=True)
        request = self.draft_request()
        self.deliver_reply(request["request_id"], self.guidance_text())
        P.progress_guidance(self.root, state_path=self.state_path,
                            request_id=request["request_id"],
                            decision="rejected",
                            rationale="该建议依赖未登记事实且超出合同范围")
        result = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(result["action"], "skipped")
        self.assertEqual(result["reason"], "no_new_material")

    def test_sections_parser_requires_complete_nonempty_sections(self):
        with self.assertRaises(S.DotError):
            P.parse_sections("## 当前状态判断\n\n只有一节", P.GUIDANCE_FIELDS)
        text = "\n".join(f"## {label}\n不适用" for _, label in P.GUIDANCE_FIELDS)
        with self.assertRaises(S.DotError):
            P.parse_sections(text, P.GUIDANCE_FIELDS)

    def test_section_name_mid_sentence_does_not_shift_sections(self):
        """真实回复回归：正文句子里的“必须修复”不是章节标题。"""
        text = "\n\n".join([
            "[COPILOT-REQ:DPP1]",
            "## 目标完成度",
            "目标已完成，证据 E1 可复核。",
            "## 遗漏与风险",
            "现有摘要证明存在必须修复项裁定，以及 Git 建议不执行。",
            "## 必须修复",
            "先核对 E1 是否覆盖首次 PASS 自动进入审查。",
            "## 可选优化",
            "在摘要里并列记录请求标识。",
            "## Git 交付建议",
            "只给建议，未执行任何 Git 动作。",
            "[COPILOT-POST-PASS-END:t1]",
        ]) + "\n"
        sections = P.parse_sections(text, P.POST_PASS_FIELDS)
        self.assertTrue(sections["must_fix"].startswith("先核对 E1"))
        self.assertIn("并列记录请求标识", sections["optional"])
        self.assertNotIn("COPILOT-POST-PASS-END", sections["git_advice"])

    def test_section_inline_heading_form_supported(self):
        text = "\n".join([
            "**目标完成度：**目标已完成，E1 证据可复核。",
            "**遗漏与风险：**边界条件覆盖不足但不影响本次合同。",
            "**必须修复：**先核对 E1 是否覆盖首次 PASS。",
            "**可选优化：**在摘要里并列记录评审请求标识。",
            "**Git 交付建议：**只给建议，未执行任何 Git 动作。",
        ])
        sections = P.parse_sections(text, P.POST_PASS_FIELDS)
        self.assertEqual(sections["must_fix"], "先核对 E1 是否覆盖首次 PASS。")

    def test_extract_items_skips_labelled_none_but_keeps_out_of_scope(self):
        items = P._extract_items(
            "**影响当前合同、会阻止独立收口：**先核对 E1 是否覆盖首次 PASS。\n"
            "**合同外的后续工作：**无。不将更广范围的真实 GUI 验收并入本单。\n"
            "- 补充边界条件测试（合同外）\n"
            "- 无\n"
            "---")
        self.assertEqual(len(items), 2)
        self.assertTrue(items[0].startswith("影响当前合同"))
        self.assertIn("补充边界条件测试", items[1])

    def test_background_boundaries(self):
        self.make_state(with_loop=True)
        request = self.draft_request()
        with self.assertRaises(S.DotConflict):
            B.consume_permit(self.root, request["request_id"], "h1")
        draft = B.prepare(self.root, kind="GUIDANCE", dot_id="dot1",
                          chat_id="chat1", tab_id="42", message="后台草稿",
                          policy="background-draft-only", foreground=False)
        self.assertFalse(draft["send_allowed"])
        with self.assertRaises(S.DotError):
            B.enable_foreground(self.root, draft["request"]["request_id"])
        B.enable_foreground(self.root, request["request_id"])
        B.consume_permit(self.root, request["request_id"], "h1")
        with self.assertRaises(S.DotConflict):
            B.enable_foreground(self.root, request["request_id"])


class RoundTests(Base):
    def test_round_records_update_and_increments_iteration_without_writing_state(self):
        self.make_state(with_loop=True)
        self.init_loop()
        state = G.load_state(self.state_path)
        G.register_evidence(state, "E2", text="定向测试通过")
        G.save_state(self.state_path, state)
        before = G.load_state(self.state_path)["save_seq"]
        result = P.progress_round(
            self.root, state_path=self.state_path,
            summary="完成第一段实现并登记测试证据",
            facts=["tested|定向测试通过|E2"], changed_files=["README.md"])
        self.assertTrue(result["update_id"])
        self.assertEqual(result["iteration_id"], 2)
        self.assertTrue(result["progressed"])
        self.assertEqual(G.load_state(self.state_path)["save_seq"], before)
        update = P.UPDATE.load_update(self.root, result["update_id"])
        self.assertEqual(update["facts"][0]["kind"], "tested")

    def test_round_duplicate_is_idempotent(self):
        self.make_state(with_loop=True)
        first = P.progress_round(self.root, state_path=self.state_path,
                                 summary="同一轮次结果记录", build_update=False)
        second = P.progress_round(self.root, state_path=self.state_path,
                                  summary="同一轮次结果记录", build_update=False)
        self.assertTrue(second.get("repeat"))
        self.assertEqual(len(self.loop()["rounds"]), 1)
        self.assertEqual(first["round"]["round_id"],
                         second["round"]["round_id"])

    def test_round_rejects_unknown_evidence(self):
        self.make_state(with_loop=True)
        with self.assertRaises(S.DotError):
            P.progress_round(self.root, state_path=self.state_path,
                             summary="引用不存在的证据",
                             facts=["tested|假证据|E999"])

    def test_no_progress_forces_replan_not_blocked(self):
        self.make_state(with_loop=True)
        P.progress_round(self.root, state_path=self.state_path,
                         summary="第一轮没有改变任何状态", build_update=False)
        P.progress_round(self.root, state_path=self.state_path,
                         summary="第二轮仍然没有改变状态", build_update=False)
        loop = self.loop()
        self.assertEqual(loop["no_progress_rounds"], 2)
        with self.assertRaises(S.DotNeedsUser):
            P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(self.loop()["status"], "REPLAN_REQUIRED")


class BlockedTests(Base):
    def test_blocked_records_four_fields_and_recovers(self):
        self.make_state(with_loop=True)
        G.add_block(self.state_path, "需要用户授权外部资源",
                    "用户提供授权或资源", force=True)
        result = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(result["action"], "blocked")
        info = self.loop()["blocked_info"]
        for key in ("reason", "evidence", "responsible",
                    "resolution_condition"):
            self.assertIn(key, info)
        G.resolve_block(self.state_path, "用户已补齐授权", by="zcode")
        resumed = P.progress_advance(self.root, state_path=self.state_path)
        self.assertIn(resumed["action"], ("request_created", "request_reused"))
        self.assertEqual(self.loop()["status"], "CONTINUATION")


class PostPassTests(Base):
    def _reviewed(self, must_fix="- 无", optional="- 无"):
        self.make_state(met=True)
        self.init_loop(created_branches=["temp-ok", "temp-unmerged"])
        first = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(first["action"], "request_created")
        request = B.load_request(self.root, first["request_id"])
        self.assertEqual(request["kind"], "POST_PASS_REVIEW")
        self.assertFalse(request["outbound"]["send_allowed"])
        self.deliver_reply(request["request_id"],
                           self.post_pass_text(must_fix=must_fix,
                                               optional=optional))
        return request

    def test_pass_enters_post_pass_review_idempotently(self):
        self.make_state(met=True)
        self.init_loop()
        first = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(first["action"], "request_created")
        second = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(second["request_id"], first["request_id"])
        self.assertEqual(len(B.list_requests(self.root)), 1)
        self.assertEqual(self.loop()["status"], "POST_PASS_REVIEW")

    def test_stale_review_creates_new_request_and_drops_old_binding(self):
        """材料变化后旧审查失效：必须换新请求，不能把旧回复重新解析到新材料。"""
        request = self._reviewed(must_fix="- C1 的验收证据不足，需要补充测试")
        review = P.progress_post_pass(self.root, state_path=self.state_path,
                                      request_id=request["request_id"])
        P.progress_adjudicate(
            self.root, state_path=self.state_path,
            item_id=review["must_fix"][0]["item_id"], verdict="discharged",
            rationale="核实后该意见不成立，E1 已覆盖", evidence_refs=["E1"])
        state = G.load_state(self.state_path)
        G.register_evidence(state, "E2", text="材料变化：新增证据")
        G.save_state(self.state_path, state)
        with self.assertRaises(S.DotConflict):
            P.progress_post_pass(self.root, state_path=self.state_path,
                                 request_id=request["request_id"])
        result = P.on_pass(self.root, state_path=self.state_path)
        self.assertEqual(result["action"], "request_created")
        self.assertNotEqual(result["request_id"], request["request_id"])
        post = self.loop()["post_pass"]
        self.assertEqual(post["must_fix"], [])
        self.assertEqual(post["optional"], [])
        self.assertEqual(post["delivery_plan"], {})
        self.assertEqual(post["stale_reason"], "最终验收摘要已变化")

    def test_delivery_requires_adjudication_and_blocks_confirmed_fix(self):
        request = self._reviewed(must_fix="- C1 的验收证据不足，需要补充测试")
        review = P.progress_post_pass(self.root, state_path=self.state_path,
                                      request_id=request["request_id"])
        self.assertEqual(review["verdict"], "complete")
        self.assertEqual(len(review["must_fix"]), 1)
        item = review["must_fix"][0]["item_id"]
        with self.assertRaises(S.DotConflict):
            P.progress_delivery(self.root, state_path=self.state_path)
        P.progress_adjudicate(self.root, state_path=self.state_path,
                              item_id=item, verdict="confirmed",
                              rationale="该缺陷直接影响 C1 的验收条件",
                              evidence_refs=["E1"], criterion_id="C1")
        with self.assertRaises(S.DotConflict):
            P.progress_delivery(self.root, state_path=self.state_path)
        gate = P.on_pass(self.root, state_path=self.state_path)
        self.assertEqual(gate["action"], "blocked_must_fix")

    def test_unverified_blocks_delivery_until_readjudicated(self):
        """本地无法核实的必须修复项不得放行交付；核实后可裁 discharged。"""
        request = self._reviewed(must_fix="- C1 的验收证据不足，需要补充测试")
        review = P.progress_post_pass(self.root, state_path=self.state_path,
                                      request_id=request["request_id"])
        item = review["must_fix"][0]["item_id"]
        result = P.progress_adjudicate(
            self.root, state_path=self.state_path, item_id=item,
            verdict="unverified", rationale="本地暂时无法复现该问题")
        self.assertEqual(result["next_action"], "supplement_evidence")
        gate = P.on_pass(self.root, state_path=self.state_path)
        self.assertEqual(gate["action"], "blocked_unverified")
        with self.assertRaises(S.DotConflict):
            P.progress_delivery(self.root, state_path=self.state_path)
        with self.assertRaises(S.DotError):
            P.progress_adjudicate(
                self.root, state_path=self.state_path, item_id=item,
                verdict="discharged", rationale="核实后该意见不成立")
        P.progress_adjudicate(
            self.root, state_path=self.state_path, item_id=item,
            verdict="discharged", rationale="核实后该意见不成立，E1 已覆盖",
            evidence_refs=["E1"])
        self.assertEqual(P.on_pass(self.root, state_path=self.state_path)
                         ["action"], "awaiting_delivery")

    def test_optional_item_disposition_is_recorded_but_never_gates(self):
        request = self._reviewed(
            must_fix="- C1 的验收证据不足，需要补充测试",
            optional="- 在验收摘要里并列记录评审请求标识")
        review = P.progress_post_pass(self.root, state_path=self.state_path,
                                      request_id=request["request_id"])
        item = review["optional"][0]["item_id"]
        with self.assertRaises(S.DotError):
            P.progress_adjudicate(self.root, state_path=self.state_path,
                                  item_id=item, verdict="confirmed",
                                  rationale="可选优化不能按必须修复裁定")
        result = P.progress_adjudicate(
            self.root, state_path=self.state_path, item_id=item,
            verdict="accepted", rationale="采纳该记录建议并在交付报告中体现")
        self.assertTrue(result.get("optional"))
        self.assertEqual(result["adjudication"], "accepted")

    def test_out_of_scope_builds_delivery_plan_without_executing_git(self):
        self.make_state(met=True)
        with open(os.path.join(self.ws, "pre-existing.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write("pre\n")
        self.init_loop(created_branches=["temp-ok", "temp-unmerged"])
        with open(os.path.join(self.ws, "new-feature.py"), "w",
                  encoding="utf-8") as fh:
            fh.write("x = 1\n")
        self.git("branch", "temp-ok")
        self.git("checkout", "-b", "temp-unmerged")
        with open(os.path.join(self.ws, "unmerged.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write("u\n")
        self.git("add", "--", "unmerged.txt")
        self.git("commit", "-m", "unmerged work")
        self.git("checkout", "main")
        first = P.progress_advance(self.root, state_path=self.state_path)
        request = B.load_request(self.root, first["request_id"])
        self.deliver_reply(request["request_id"],
                           self.post_pass_text(
                               must_fix="- 补充边界条件测试（合同外）"))
        review = P.progress_post_pass(self.root, state_path=self.state_path,
                                      request_id=request["request_id"])
        item = review["must_fix"][0]["item_id"]
        P.progress_adjudicate(self.root, state_path=self.state_path,
                              item_id=item, verdict="out_of_scope",
                              rationale="属于合同外的后续优化，不阻止本次收口")
        P.progress_round(self.root, state_path=self.state_path,
                         summary="记录本任务新增的交付文件",
                         changed_files=["new-feature.py"], build_update=False)
        head_before = self.git("rev-parse", "HEAD").strip()
        delivered = P.progress_delivery(self.root, state_path=self.state_path)
        plan = delivered["plan"]
        self.assertFalse(delivered["commit_executed"])
        self.assertFalse(delivered["push_executed"])
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), head_before)
        self.assertEqual(plan["authorization"]["executed"], False)
        self.assertIn("NOT_AUTHORIZED", plan["authorization"]["commit"])
        files = {row["path"] for row in plan["files"]["task_confirmed"]}
        self.assertIn("new-feature.py", files)
        excluded = {row["path"] for row in plan["files"]["excluded"]}
        self.assertTrue(any(path.startswith(".copilot-tasks")
                            for path in excluded))
        unattributed = {row["path"] for row in plan["files"]["unattributed"]}
        self.assertIn("pre-existing.txt", unattributed)
        status = {row["branch"]: row for row in plan["branch_cleanup"]["branches"]}
        self.assertTrue(status["temp-ok"]["safe_to_delete"])
        self.assertFalse(status["temp-unmerged"]["safe_to_delete"])
        self.assertNotIn("main", status)
        self.assertIn("git add -- new-feature.py", plan["commit"]["stage_commands"])
        self.assertNotIn("git add .", " ".join(plan["commit"]["stage_commands"]))

    def test_skip_is_recorded_and_allows_delivery(self):
        self.make_state(met=True)
        self.init_loop()
        P.progress_post_pass_skip(self.root, state_path=self.state_path,
                                  reason="Dot 不可用，用户明确接受跳过最终审查")
        P.progress_delivery(self.root, state_path=self.state_path)
        self.assertEqual(self.loop()["post_pass"]["state"], "DELIVERY_READY")

    def test_review_artifact_evidence_does_not_invalidate_its_own_review(self):
        """审查自身的请求/回复是自指产物：登记后不得让这次审查立刻失效。"""
        request = self._reviewed()
        P.progress_post_pass(self.root, state_path=self.state_path,
                             request_id=request["request_id"])
        state = G.load_state(self.state_path)
        before = P.build_snapshot(state)["materials_digest"]
        # 先按普通证据登记：材料现场变化，旧审查不再覆盖当前交付物。
        G.register_evidence(state, "E2", text="审查请求记录（自指产物）")
        G.save_state(self.state_path, state)
        with self.assertRaises(S.DotConflict):
            P.progress_delivery(self.root, state_path=self.state_path)
        # 补标记为审查产物：证据身份不变，但退出材料绑定，审查重新有效。
        state = G.load_state(self.state_path)
        entry = G.register_evidence(state, "E2", text="审查请求记录（自指产物）",
                                    review_artifact=True)
        G.save_state(self.state_path, state)
        self.assertTrue(entry.get("review_artifact"))
        self.assertEqual(
            P.build_snapshot(G.load_state(self.state_path))["materials_digest"],
            before)
        delivered = P.progress_delivery(self.root, state_path=self.state_path)
        self.assertFalse(delivered["commit_executed"])
        self.assertFalse(delivered["push_executed"])
        self.assertEqual(self.loop()["post_pass"]["state"], "DELIVERY_READY")


class DriveTests(Base):
    def drive(self):
        args = A.build_parser().parse_args(
            ["drive", "--state", self.state_path, "--cognition", "off"])
        return A.drive(args)

    def test_drive_partial_creates_draft_and_does_not_send(self):
        self.make_state(with_loop=True)
        code = self.drive()
        self.assertEqual(code, A.EXIT_EXECUTE)
        loop = self.loop()
        self.assertEqual(len(loop["guidance_rounds"]), 1)
        request = B.load_request(self.root, loop["guidance_rounds"][0]["request_id"])
        self.assertFalse(request["outbound"]["send_allowed"])
        self.assertEqual(request["single_send_permit"]["state"], "unused")
        self.drive()
        self.assertEqual(len(B.list_requests(self.root)), 1)

    def test_drive_pass_waits_for_review_then_closes_after_delivery(self):
        self.make_state(met=True)
        self.init_loop()
        code = self.drive()
        self.assertEqual(code, A.EXIT_EXECUTE)
        state = G.load_state(self.state_path)
        self.assertFalse((state.get("closure") or {}).get("closed"))
        loop = self.loop()
        request_id = loop["post_pass"]["request_id"]
        self.assertTrue(request_id)
        request = B.load_request(self.root, request_id)
        self.deliver_reply(request_id, self.post_pass_text())
        P.progress_post_pass(self.root, state_path=self.state_path,
                             request_id=request_id)
        P.progress_delivery(self.root, state_path=self.state_path)
        code = self.drive()
        self.assertEqual(code, A.EXIT_DONE)
        self.assertTrue(G.load_state(self.state_path)["closure"]["closed"])
        self.assertEqual(self.loop()["status"], "CLOSED")


class HistoryTests(Base):
    def test_closed_task_is_read_only(self):
        self.make_state(met=True)
        G.close_task(self.state_path)
        before = S.sha256_file(self.state_path)
        with self.assertRaises(S.DotError):
            P.progress_init(self.root, state_path=self.state_path,
                            dot_id="dot1", chat_id="chat1", tab_id="42")
        self.assertEqual(S.sha256_file(self.state_path), before)
        self.assertFalse(os.path.exists(P.progress_path(self.root, TASK_ID)))

    def test_continuation_plan_keeps_parent_untouched_and_can_create_task(self):
        self.make_state(met=True)
        self.init_loop()
        G.close_task(self.state_path)
        before = S.sha256_file(self.state_path)
        result = P.progress_continuation(
            self.root, state_path=self.state_path,
            unverified=["真实 Dot GUI 端到端未验证"],
            new_conditions=[{"criterion_id": "N1",
                             "description": "完成真实 GUI 端到端验收"}],
            inherited_evidence=["E1"], new_task_id="task-dot-next",
            create=True)
        self.assertTrue(result["created"])
        self.assertEqual(S.sha256_file(self.state_path), before)
        plan = result["plan"]
        self.assertEqual(plan["parent_task_id"], TASK_ID)
        self.assertIn("E1", plan["inherited_evidence"])
        self.assertTrue(os.path.isfile(result["new_state"]))
        new_state = G.load_state(result["new_state"])
        self.assertEqual(new_state["task_id"], "task-dot-next")

class GitSnapshotTests(Base):
    def test_first_porcelain_entry_keeps_leading_space_state(self):
        """真实交付计划回归：未暂存修改首行以空格开头，strip 会截断路径。"""
        path = os.path.join(self.ws, "AA-noted.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("x\n")
        self.git("add", "--", "AA-noted.txt")
        self.git("commit", "-m", "add AAA file")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("y\n")
        snapshot = P.git_snapshot(self.ws)
        self.assertIn("AA-noted.txt", snapshot["entries"])
        self.assertEqual(snapshot["entries"]["AA-noted.txt"]["code"], " M")


class UniquenessTests(Base):
    """F1 定向证据：终态重放、进程级并发、认领后崩溃恢复、SEND_UNKNOWN 不重发。"""

    def test_terminal_round_reuses_record_without_creating_new_request(self):
        self.make_state(with_loop=True)
        first = P.progress_advance(self.root, state_path=self.state_path)
        request = B.load_request(self.root, first["request_id"])
        request["state"] = "DISPOSED"  # 终态（已关闭）请求
        B.save_request(self.root, request)
        again = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(again["action"], "request_reused")
        self.assertEqual(again["request_id"], first["request_id"])
        self.assertEqual(len(B.list_requests(self.root)), 1)
        self.assertFalse(again["send_allowed"])

    def test_claim_without_bridge_write_recovers_same_request(self):
        self.make_state(with_loop=True)
        loop = self.loop()
        round_key = P.round_key_for(TASK_ID, loop["gap_id"],
                                    loop["materials_digest"])
        loop.setdefault("guidance_rounds", []).append({
            "round_key": round_key, "gap_id": loop["gap_id"],
            "gap_family": loop["gap_family"],
            "iteration": loop["iteration_id"],
            "materials_digest": loop["materials_digest"],
            "created_at": S.now_iso(), "state": "PREPARING",
            "request_id": "", "decision": "", "rationale": "",
            "advice_sha256": "", "next_action_status": "none"})
        P.save_progress(self.root, loop)
        result = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(result["action"], "request_created")
        self.assertEqual(result["request_id"],
                         P.request_id_for(round_key))
        self.assertEqual(len(B.list_requests(self.root)), 1)

    def test_new_evidence_without_new_iteration_creates_new_round(self):
        """材料现场变化但迭代未递增：合法新轮次不能被旧 round_key 抑制。"""
        self.make_state(with_loop=True)
        first = P.progress_advance(self.root, state_path=self.state_path)
        request = B.load_request(self.root, first["request_id"])
        request["state"] = "RECEIVED"
        B.save_request(self.root, request)
        loop = self.loop()
        row = loop["guidance_rounds"][-1]
        row.update({"decision": "accepted", "next_action_status": "completed"})
        P.save_progress(self.root, loop)
        state = G.load_state(self.state_path)
        G.register_evidence(state, "E2", text="新增证据")
        G.save_state(self.state_path, state)
        again = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(again["action"], "request_created")
        self.assertNotEqual(again["request_id"], first["request_id"])
        self.assertEqual(again["iteration_id"], first["iteration_id"])
        self.assertEqual(len(B.list_requests(self.root)), 2)

    def test_send_unknown_is_not_resent(self):
        self.make_state(with_loop=True)
        first = P.progress_advance(self.root, state_path=self.state_path)
        request = B.load_request(self.root, first["request_id"])
        B.enable_foreground(self.root, request["request_id"])
        B.consume_permit(self.root, request["request_id"], "h1")
        self._ingest(request, "SEND_UNKNOWN", {
            "message": {"sha256": request["message"]["sha256"]},
            "evidence": {"screenshot": os.path.join(self.ws, "s.png")}})
        again = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(again["request_id"], first["request_id"])
        self.assertFalse(again["send_allowed"])
        self.assertEqual(len(B.list_requests(self.root)), 1)

    def test_process_level_concurrency_creates_one_request(self):
        self.make_state(with_loop=True)
        code = (
            "import sys; sys.path.insert(0, %r);"
            "import dot_progress as P;"
            "r=P.progress_advance(%r, state_path=%r);"
            "print(r.get('request_id'))" % (SCRIPTS, self.root, self.state_path))
        procs = [subprocess.Popen([sys.executable, "-B", "-c", code],
                                  stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True,
                                  cwd=self.ws) for _ in range(4)]
        outs = []
        for proc in procs:
            out, err = proc.communicate(timeout=120)
            self.assertEqual(proc.returncode, 0, err)
            outs.append(out.strip())
        self.assertEqual(len(set(outs)), 1)
        self.assertEqual(len(B.list_requests(self.root)), 1)



if __name__ == "__main__":
    unittest.main()
