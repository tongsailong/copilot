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
                   with_loop: bool = False, created_branches=None,
                   authorize_post_pass: bool = True) -> str:
        G.start_state(
            self.state_path, "测试目标：验证 Dot 持续推进与 PASS 收口",
            contract="## 边界\n- 只改本任务工作区\n- 不执行未授权 Git 操作",
            criteria=[{"criterion_id": "C1", "description": "完成实现"},
                      {"criterion_id": "C2", "description": "通过测试"}],
            test_policy={"required": False}, workspace=self.ws,
            task_id=task_id,
            intent="用户要求 Dot 执行最终 POST_PASS_REVIEW 独立复核")
        state = G.load_state(self.state_path)
        if authorize_post_pass:
            state.setdefault("decisions", []).append({
                "decision_id": "D1", "source": "user",
                "text": "用户要求 Dot 执行最终 POST_PASS_REVIEW 独立复核",
                "at": S.now_iso()})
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
    def install_review_evidence(self, *, test_line="Ran 245 tests in 12.30s（OK）"):
        """给当前循环装一份可核验的复核材料包（真实文件摘要 + 测试数字）。

        复核输出必须回引材料里的路径、摘要与测试数字，单元测试无法运行真实
        GUI，所以这里提供确定性夹具；真实往返证据见专项任务的 C8 验收。
        """
        loop = self.loop()
        post = loop.setdefault("post_pass", {})
        files = []
        for path, code in (("README.md", "M"), ("feature.py", "??")):
            absolute = os.path.join(self.ws, path)
            if os.path.isfile(absolute):
                digest = S.sha256_file(absolute)[:12]
            else:
                digest = "deleted"
            files.append({"path": path, "code": code, "sha256": digest})
        bundle = {
            "schema": "copilot-review-evidence-bundle/v1",
            "workspace": self.ws, "branch": "main",
            "head": self.git("rev-parse", "HEAD").strip(),
            "dirty": len(files), "files": files,
            "diff_sha256": S.sha256_text("review-evidence-fixture"),
            "test_evidence": [test_line],
            "captured_at": S.now_iso(),
        }
        post["evidence_bundle"] = bundle
        P.save_progress(self.root, loop)
        return bundle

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
        # 回复契约要求首行回显请求标识；夹具与真实 Dot 回复保持一致。
        marker = str((request.get("message") or {}).get("marker") or "")
        if marker and marker not in text:
            text = f"{marker}\n{text}"
        B.enable_foreground(self.root, request_id)
        B.consume_permit(self.root, request_id, "h1")
        self._ingest(request, "SENT", {
            "message": {"sha256": request["message"]["sha256"],
                        "text": request["message"]["text"],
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
                "capture": "dom-innertext",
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
        bundle = self.install_review_evidence()
        cited = "\n".join(
            f"- {row['path']}（sha256={row['sha256']}）"
            for row in bundle["files"])
        test_line = str((bundle.get("test_evidence") or ["无"])[0])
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
            "## 实际检查的文件和证据",
            cited,
            "## 源码版本或diff摘要",
            f"- git head={bundle['head']}；diff_sha256={bundle['diff_sha256']}",
            "## 实际检查的测试证据",
            f"- {test_line}；用例数 245，失败 0",
            "## 未能访问或无法验证的材料",
            "- 无：本记录全部来自请求材料。",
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

    def test_late_reply_requires_applicability_confirmation(self):
        """迟到回复基于旧材料：先确认仍适用，不能自动套到新现场。"""
        self.make_state(with_loop=True)
        request = self.draft_request()
        self.deliver_reply(request["request_id"], self.guidance_text())
        state = G.load_state(self.state_path)
        G.register_evidence(state, "E2", text="等待期间又完成一项核查")
        G.save_state(self.state_path, state)
        with self.assertRaises(S.DotNeedsUser):
            P.progress_guidance(self.root, state_path=self.state_path,
                                request_id=request["request_id"],
                                decision="accepted",
                                rationale="该路线与当前证据一致",
                                evidence_refs=["E2"])
        confirmed = P.progress_guidance(
            self.root, state_path=self.state_path,
            request_id=request["request_id"], decision="accepted",
            rationale="现场核查后确认仍适用于当前材料，不重启已解决事项",
            evidence_refs=["E2"], confirm_stale=True)
        self.assertTrue(confirmed["stale"])
        self.assertTrue(confirmed["stale_confirmed"])
        row = next(item for item in self.loop()["guidance_rounds"]
                   if item.get("request_id") == request["request_id"])
        self.assertTrue(row["stale_applicability"]["stale"])
        self.assertTrue(row["stale_applicability"]["confirmed"])

    def test_late_reply_for_closed_gap_is_parked(self):
        """原缺口已关闭/已换缺口：迟到回复只留档，不重新派发。"""
        self.make_state(with_loop=True)
        request = self.draft_request()
        self.deliver_reply(request["request_id"], self.guidance_text())
        state = G.load_state(self.state_path)
        for cid in ("C1", "C2"):
            G.record_criterion_state(state, cid, "met", evidence_ids=["E1"])
        G.save_state(self.state_path, state)
        result = P.progress_guidance(
            self.root, state_path=self.state_path,
            request_id=request["request_id"], decision="accepted",
            rationale="现场核查后确认该建议已不适用于当前缺口",
            evidence_refs=["E1"], confirm_stale=True)
        self.assertTrue(result["parked"])
        self.assertEqual(result["next_action_status"], "parked")
        row = next(item for item in self.loop()["guidance_rounds"]
                   if item.get("request_id") == request["request_id"])
        self.assertEqual(row["disposition"], "parked_gap_closed")
        self.assertFalse(row.get("next_action"))

    def test_guidance_decision_recordable_while_running(self):
        """RUNNING（仍有可领取工作项）下发出的咨询，回复后必须能登记决定。

        真实 `drive` 会先派生 AUTO 工作项，任务因此处于 RUNNING；若只认
        PARTIAL，回复到达时会被判成“缺口已关闭”，决定永远无法登记。
        """
        self.make_state(with_loop=True)
        G.plan_state(self.state_path, {
            "summary": "推进实现",
            "actions": [{"id": "A1", "title": "实现 C1",
                         "goal": "完成 C1 的实现",
                         "expected_evidence": "E1"}]})
        self.assertEqual(
            G.evaluate(G.load_state(self.state_path))["phase"], "RUNNING")
        created = P.progress_advance(self.root, state_path=self.state_path,
                                     source="drive")
        self.assertEqual(created["action"], "request_created")
        request = B.load_request(self.root, created["request_id"])
        self.deliver_reply(request["request_id"], self.guidance_text())
        result = P.progress_guidance(
            self.root, state_path=self.state_path,
            request_id=request["request_id"], decision="accepted",
            rationale="现场核查后确认该路线与当前证据一致",
            evidence_refs=["E1"])
        self.assertFalse(result.get("parked"), result)
        self.assertEqual(result["decision"], "accepted")

    def test_parked_round_does_not_deadlock_next_consultation(self):
        """缺口关闭后被挂起的轮次不得再以 advice_undecided 卡死推进循环。"""
        self.make_state(with_loop=True)
        request = self.draft_request()
        self.deliver_reply(request["request_id"], self.guidance_text())
        # 先让推进循环同步 Bridge 状态（真实流程由 advance 完成）。
        P.progress_advance(self.root, state_path=self.state_path, source="drive")
        loop = self.loop()
        loop["iteration_id"] = int(loop.get("iteration_id") or 1) + 1
        P.save_progress(self.root, loop)
        parked = P.progress_guidance(
            self.root, state_path=self.state_path,
            request_id=request["request_id"], decision="accepted",
            rationale="现场核查后确认该建议已不适用于当前缺口",
            evidence_refs=["E1"])
        self.assertTrue(parked["parked"])
        snapshot = P.build_snapshot(G.load_state(self.state_path))
        ok, reason = P.consultation_eligibility(self.loop(), snapshot,
                                                allow_running=True)
        self.assertTrue(ok, reason)

    def test_repeat_same_decision_is_idempotent(self):
        """同一请求重复登记同一决定：幂等返回，不复活已完成的动作。"""
        self.make_state(with_loop=True)
        request = self.draft_request()
        self.deliver_reply(request["request_id"], self.guidance_text())
        first = P.progress_guidance(
            self.root, state_path=self.state_path,
            request_id=request["request_id"], decision="accepted",
            rationale="现场核查后确认该路线与当前证据一致",
            evidence_refs=["E1"])
        self.assertFalse(first.get("idempotent"))
        loop_before = self.loop()
        action_sha = P._sha(first["next_action"])
        second = P.progress_guidance(
            self.root, state_path=self.state_path,
            request_id=request["request_id"], decision="accepted",
            rationale="现场再次核对后确认同一结论，无需重启已解决事项",
            evidence_refs=["E1"])
        self.assertTrue(second.get("idempotent"))
        self.assertEqual(second["next_action_status"], "pending")
        self.assertEqual(P._sha(second["next_action"]), action_sha)
        loop_after = self.loop()
        self.assertEqual(loop_after["no_progress_rounds"],
                         loop_before["no_progress_rounds"])

    def test_repeat_after_action_completed_stays_idempotent(self):
        """动作已完成后再重放同一决定：保持 completed，不复活为 pending。"""
        self.make_state(with_loop=True)
        request = self.draft_request()
        self.deliver_reply(request["request_id"], self.guidance_text())
        P.progress_guidance(
            self.root, state_path=self.state_path,
            request_id=request["request_id"], decision="accepted",
            rationale="现场核查后确认该路线与当前证据一致",
            evidence_refs=["E1"])
        loop = self.loop()
        for row in loop["guidance_rounds"]:
            if row.get("request_id") == request["request_id"]:
                row["next_action_status"] = "completed"
        P.save_progress(self.root, loop)
        again = P.progress_guidance(
            self.root, state_path=self.state_path,
            request_id=request["request_id"], decision="accepted",
            rationale="现场再次核对后确认动作已完成，不重启已解决事项",
            evidence_refs=["E1"])
        self.assertTrue(again.get("idempotent"))
        self.assertEqual(again["next_action_status"], "completed")
        row = next(item for item in self.loop()["guidance_rounds"]
                   if item.get("request_id") == request["request_id"])
        self.assertEqual(row["next_action_status"], "completed")

    def test_unknown_dot_evidence_is_not_promoted(self):
        """Dot 回复引用未登记证据：只能作不可信线索，不进入执行动作的证据字段。"""
        self.make_state(with_loop=True)
        request = self.draft_request()
        lines = []
        for index, (_, label) in enumerate(P.GUIDANCE_FIELDS):
            lines.append(f"## {label}")
            lines.append(f"第 {index + 1} 节：参照 E9 的结论推进，"
                         "其余依据 E1 的现场证据执行。")
        lines.append(f"[COPILOT-GUIDANCE-END:{TASK_ID}:1]")
        self.deliver_reply(request["request_id"], "\n\n".join(lines) + "\n")
        result = P.progress_guidance(
            self.root, state_path=self.state_path,
            request_id=request["request_id"], decision="accepted",
            rationale="现场核查后确认仅 E1 可复核，E9 不存在",
            evidence_refs=["E1"])
        action = result["next_action"]
        self.assertNotIn("E9", action["current_evidence"])
        self.assertIn("E1", action["current_evidence"])
        self.assertEqual(action["advisory"]["untrusted_evidence"], ["E9"])
        self.assertIn("E9", result["validation"]["unknown_evidence"])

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
            "## 实际检查的文件和证据",
            "已核对 E1 与请求材料里的文件摘要。",
            "## 源码版本或diff摘要",
            "git head 与 diff_sha256 与材料一致。",
            "## 实际检查的测试证据",
            "材料记录 Ran 245 tests，本次核对数字一致。",
            "## 未能访问或无法验证的材料",
            "无。",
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
            "**实际检查的文件和证据：**已核对 E1 与请求材料里的文件摘要。",
            "**源码版本或diff摘要：**git head 与 diff_sha256 与材料一致。",
            "**实际检查的测试证据：**材料记录 Ran 245 tests，本次核对数字一致。",
            "**未能访问或无法验证的材料：**无。",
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

    def test_same_block_notifies_once_and_clears_on_recovery(self):
        self.make_state(with_loop=True)
        G.add_block(self.state_path, "需要用户授权外部资源",
                    "用户提供授权或资源", force=True)
        first = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(first["action"], "blocked")
        self.assertFalse(first["repeat"])
        self.assertEqual(first["notification"]["block"],
                         "需要用户授权外部资源")
        self.assertEqual(first["notification"]["needs"], "用户提供授权或资源")
        notified_at = self.loop()["blocked_info"]["notified_at"]
        again = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(again["action"], "blocked_unchanged")
        self.assertTrue(again["repeat"])
        info = self.loop()["blocked_info"]
        self.assertEqual(info["notification_count"], 1)
        self.assertEqual(info["notified_at"], notified_at)
        G.resolve_block(self.state_path, "用户已补齐授权", by="zcode")
        resumed = P.progress_advance(self.root, state_path=self.state_path)
        self.assertIn(resumed["action"], ("request_created", "request_reused"))
        self.assertEqual(self.loop()["blocked_info"], {})
        # 解除后再出现同一阻塞，属于新的打扰点。
        G.add_block(self.state_path, "需要用户授权外部资源",
                    "用户提供授权或资源", force=True)
        third = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(third["action"], "blocked")
        self.assertFalse(third["repeat"])

    def test_substantial_block_change_notifies_again(self):
        self.make_state(with_loop=True)
        G.add_block(self.state_path, "需要用户授权外部资源",
                    "用户提供授权或资源", force=True)
        P.progress_advance(self.root, state_path=self.state_path)
        G.add_block(self.state_path, "需要用户决定业务口径",
                    "用户给出业务决定", force=True)
        changed = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(changed["action"], "blocked")
        self.assertFalse(changed["repeat"])
        self.assertEqual(
            len(self.loop()["blocked_info"]["blocks"]), 2)

    def test_block_reason_rewording_does_not_renotify(self):
        """同一阻塞改写措辞（reason/needs）不算新阻塞：不重复打扰用户。"""
        self.make_state(with_loop=True)
        G.add_block(self.state_path, "需要用户授权外部资源",
                    "用户提供授权或资源", force=True)
        first = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(first["action"], "blocked")
        state = G.load_state(self.state_path)
        block = state["blocks"][0]
        block["reason"] = "需要用户授权外部资源（表述调整）"
        block["needs"] = "用户提供授权或等效资源"
        G.save_state(self.state_path, state)
        again = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(again["action"], "blocked_unchanged")
        self.assertTrue(again["repeat"])
        info = self.loop()["blocked_info"]
        self.assertEqual(info["notification_count"], 1)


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

    def test_pass_supersedes_unanswered_request_when_materials_change(self):
        """请求还停在 REQUESTED 时材料就变化：旧请求留档，不解析其回复。"""
        self.make_state(met=True)
        self.init_loop()
        first = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(first["action"], "request_created")
        state = G.load_state(self.state_path)
        G.register_evidence(state, "E2", text="材料变化：新增证据")
        G.save_state(self.state_path, state)
        result = P.on_pass(self.root, state_path=self.state_path)
        self.assertEqual(result["action"], "request_created")
        self.assertNotEqual(result["request_id"], first["request_id"])
        post = self.loop()["post_pass"]
        superseded = [row["request_id"] for row in post["superseded_requests"]]
        self.assertIn(first["request_id"], superseded)
        self.assertEqual(post["state"], "REQUESTED")
        self.assertEqual(len(B.list_requests(self.root)), 2)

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


class DeliveryExecutionTests(Base):
    """隔离测试仓验证未授权 / 仅 commit / commit+push 三路径与保护拒绝。"""

    def _ready(self, files=("feature.py",)):
        self.make_state(met=True)
        self.init_loop()
        for name in files:
            with open(os.path.join(self.ws, name), "w",
                      encoding="utf-8") as fh:
                fh.write("x = 1\n")
        first = P.progress_advance(self.root, state_path=self.state_path)
        request = B.load_request(self.root, first["request_id"])
        self.deliver_reply(request["request_id"], self.post_pass_text())
        P.progress_post_pass(self.root, state_path=self.state_path,
                             request_id=request["request_id"])
        P.progress_round(self.root, state_path=self.state_path,
                         summary="记录本任务新增的交付文件",
                         changed_files=list(files), build_update=False)
        return P.progress_delivery(self.root, state_path=self.state_path)["plan"]

    def add_remote(self, name="origin"):
        bare = tempfile.TemporaryDirectory()
        self.addCleanup(bare.cleanup)
        subprocess.run(["git", "init", "--bare", "-b", "main", bare.name],
                       check=True, capture_output=True)
        self.git("remote", "add", name, bare.name)
        self.git("push", "-u", name, "main")
        return bare.name

    def _push_args(self):
        return {"repo": "origin", "branch": "main",
                "scope": "main 分支：本任务 feature.py"}

    def test_no_authorization_returns_instructions_only(self):
        plan = self._ready()
        head = self.git("rev-parse", "HEAD").strip()
        save_seq = G.load_state(self.state_path)["save_seq"]
        result = P.progress_deliver(self.root, state_path=self.state_path)
        self.assertEqual(result["action"], "instructions_only")
        self.assertFalse(result["commit_executed"])
        self.assertFalse(result["push_executed"])
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), head)
        self.assertEqual(G.load_state(self.state_path)["save_seq"], save_seq)
        delivery = self.loop()["delivery"]
        self.assertEqual(delivery["state"], "INSTRUCTIONS_ONLY")
        self.assertEqual(delivery["commit"]["requested"], False)
        self.assertEqual(delivery["push"]["requested"], False)
        self.assertEqual(delivery["authorization"]["push"],
                         {"requested": False, "state": "NOT_AUTHORIZED"})
        self.assertEqual(delivery["authorization"]["pr"], "NOT_AUTHORIZED")
        self.assertEqual(delivery["candidate"], plan["candidate"])

    def test_delivery_push_command_inherits_safety_flags(self):
        """生成的 DELIVERY 推送命令必须与执行器一致带上禁夹带 flag（F8）。"""
        self._ready()
        self.add_remote("origin")
        plan = P.progress_delivery(self.root, state_path=self.state_path)["plan"]
        cmds = plan["push"]["commands"]
        self.assertTrue(cmds)
        self.assertIn("--no-follow-tags", cmds[0])
        self.assertIn("--recurse-submodules=no", cmds[0])

    def test_commit_requires_explicit_user_authorization(self):
        self._ready()
        with self.assertRaises(S.DotError):
            P.progress_deliver(self.root, state_path=self.state_path,
                               commit=True, authorized_by="zcode",
                               authorization_note="代理自行决定提交本任务文件")
        with self.assertRaises(S.DotError):
            P.progress_deliver(self.root, state_path=self.state_path,
                               commit=True, authorized_by="user",
                               authorization_note="太短")

    def test_commit_only_does_not_push(self):
        self._ready()
        remote = self.add_remote()
        head = self.git("rev-parse", "HEAD").strip()
        result = P.progress_deliver(
            self.root, state_path=self.state_path, commit=True,
            authorized_by="user",
            authorization_note="用户授权本地提交本任务文件")
        self.assertEqual(result["action"], "committed")
        self.assertTrue(result["commit_executed"])
        self.assertFalse(result["push_executed"])
        new_head = self.git("rev-parse", "HEAD").strip()
        self.assertNotEqual(new_head, head)
        files = set(self.git("show", "--name-only", "--pretty=format:",
                             "HEAD").split())
        self.assertEqual(files, {"feature.py"})
        remote_log = subprocess.run(
            ["git", "-C", remote, "log", "--oneline", "main"],
            capture_output=True, text=True, timeout=30).stdout
        self.assertNotIn(new_head[:12], remote_log)

    def test_commit_and_push_verifies_remote(self):
        self._ready()
        remote = self.add_remote()
        result = P.progress_deliver(
            self.root, state_path=self.state_path, commit=True, push=True,
            authorized_by="user",
            authorization_note="用户授权提交并推送 main", **self._push_args())
        self.assertEqual(result["action"], "pushed")
        head = self.git("rev-parse", "HEAD").strip()
        self.assertEqual(result["delivery"]["push"]["remote_sha"], head)
        self.assertTrue(result["delivery"]["push"]["verified"])
        remote_head = subprocess.run(
            ["git", "-C", remote, "rev-parse", "main"],
            capture_output=True, text=True, timeout=30).stdout.strip()
        self.assertEqual(remote_head, head)
        self.assertEqual(result["delivery"]["state"], "PUSHED")

    def test_push_blocked_by_branch_protection_stops_without_bypass(self):
        self._ready()
        remote = self.add_remote()
        hook = os.path.join(remote, "hooks", "pre-receive")
        with open(hook, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho 'protected branch: refusing direct push'"
                     " >&2\nexit 1\n")
        os.chmod(hook, 0o755)
        remote_before = subprocess.run(
            ["git", "-C", remote, "rev-parse", "main"],
            capture_output=True, text=True, timeout=30).stdout.strip()
        result = P.progress_deliver(
            self.root, state_path=self.state_path, commit=True, push=True,
            authorized_by="user",
            authorization_note="用户授权提交并推送 main", **self._push_args())
        self.assertEqual(result["action"], "push_blocked")
        delivery = result["delivery"]
        self.assertEqual(delivery["state"], "PUSH_BLOCKED")
        self.assertTrue(delivery["executed"]["commit"])
        self.assertFalse(delivery["executed"]["push"])
        self.assertEqual(delivery["push"]["blocked_by"], "branch_protection")
        self.assertIn("protected", delivery["push"]["error"])
        self.assertEqual(result["next_action"], "stop_branch_protection")
        self.assertEqual(delivery["authorization"]["pr"], "NOT_AUTHORIZED")
        remote_after = subprocess.run(
            ["git", "-C", remote, "rev-parse", "main"],
            capture_output=True, text=True, timeout=30).stdout.strip()
        self.assertEqual(remote_after, remote_before)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(),
                         delivery["commit"]["sha"])

    def test_protection_rejection_is_sticky_until_user_confirms_change(self):
        self._ready()
        remote = self.add_remote()
        hook = os.path.join(remote, "hooks", "pre-receive")
        with open(hook, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho 'protected branch' >&2\nexit 1\n")
        os.chmod(hook, 0o755)
        first = P.progress_deliver(
            self.root, state_path=self.state_path, commit=True, push=True,
            authorized_by="user",
            authorization_note="用户授权提交并推送 main", **self._push_args())
        self.assertEqual(first["action"], "push_blocked")
        original = P._run_git
        pushes = []

        def counted(workspace, *args, **kwargs):
            if args and args[0] == "push":
                pushes.append(args)
            return original(workspace, *args, **kwargs)

        P._run_git = counted
        try:
            second = P.progress_deliver(
                self.root, state_path=self.state_path, push=True,
                authorized_by="user",
                authorization_note="用户再次要求推送 main",
                **self._push_args())
        finally:
            P._run_git = original
        self.assertEqual(second["action"], "push_blocked")
        self.assertEqual(second["next_action"], "stop_branch_protection")
        self.assertEqual(pushes, [])  # 未确认保护变化前不再尝试
        # 用户确认保护已变化后才真正重试一次。
        third = P.progress_deliver(
            self.root, state_path=self.state_path, push=True,
            authorized_by="user",
            authorization_note="用户确认分支保护已调整，授权重试推送",
            confirm_protection_change=True, **self._push_args())
        self.assertEqual(third["action"], "push_blocked")

    def test_protection_direct_confirm_after_first_rejection_retries(self):
        """分支保护首次拒绝后，用户直接确认变化必须真正发起一次重试，不能被对账分支吞掉。"""
        self._ready()
        remote = self.add_remote("origin")
        hook = os.path.join(remote, "hooks", "pre-receive")
        with open(hook, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho 'protected branch' >&2\nexit 1\n")
        os.chmod(hook, 0o755)
        first = P.progress_deliver(
            self.root, state_path=self.state_path, commit=True, push=True,
            authorized_by="user",
            authorization_note="用户授权提交并推送 main", **self._push_args())
        self.assertEqual(first["action"], "push_blocked")
        original = P._run_git
        pushes = []

        def counted(workspace, *args, **kwargs):
            if args and args[0] == "push":
                pushes.append(args)
            return original(workspace, *args, **kwargs)

        P._run_git = counted
        try:
            # 直接确认（不先做未确认重入）：必须真的重试一次推送。
            confirmed = P.progress_deliver(
                self.root, state_path=self.state_path, push=True,
                authorized_by="user",
                authorization_note="用户确认分支保护已调整，授权重试推送",
                confirm_protection_change=True, **self._push_args())
        finally:
            P._run_git = original
        self.assertEqual(len(pushes), 1)  # 真正发起了一次重试（非仅对账）
        self.assertEqual(confirmed["action"], "push_blocked")  # 仍被拒绝

    def test_push_refuses_head_not_equal_accepted_commit(self):
        self._ready()
        self.add_remote()
        P.progress_deliver(
            self.root, state_path=self.state_path, commit=True,
            authorized_by="user",
            authorization_note="用户授权本地提交本任务文件")
        # 回到候选基线：HEAD 不再等于已验收提交，不允许拿基线去推送。
        self.git("reset", "--hard", "HEAD^")
        with self.assertRaises(S.DotError):
            P.progress_deliver(
                self.root, state_path=self.state_path, push=True,
                authorized_by="user",
                authorization_note="用户授权推送 main", **self._push_args())

    def test_candidate_change_invalidates_old_instructions(self):
        self._ready()
        with open(os.path.join(self.ws, "feature.py"), "a",
                  encoding="utf-8") as fh:
            fh.write("# changed after plan\n")
        head = self.git("rev-parse", "HEAD").strip()
        with self.assertRaises(S.DotConflict):
            P.progress_deliver(self.root, state_path=self.state_path,
                               commit=True, authorized_by="user",
                               authorization_note="用户授权本地提交本任务文件")
        delivery = self.loop()["delivery"]
        self.assertEqual(delivery["state"], "STALE")
        self.assertIn("交付文件内容变化", delivery["reason"])
        self.assertFalse(delivery["executed"]["commit"])
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), head)
        # 旧指令不能被拿来执行
        with self.assertRaises(S.DotConflict):
            P.progress_deliver(self.root, state_path=self.state_path)

    def test_foreign_staged_change_blocks_commit(self):
        self._ready()
        with open(os.path.join(self.ws, "README.md"), "a",
                  encoding="utf-8") as fh:
            fh.write("other author work\n")
        self.git("add", "--", "README.md")
        head = self.git("rev-parse", "HEAD").strip()
        with self.assertRaises(S.DotConflict):
            P.progress_deliver(self.root, state_path=self.state_path,
                               commit=True, authorized_by="user",
                               authorization_note="用户授权本地提交本任务文件")
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), head)

    def test_push_alone_refused_without_prior_commit(self):
        self._ready()
        self.add_remote()
        with self.assertRaises(S.DotError):
            P.progress_deliver(
                self.root, state_path=self.state_path, push=True,
                authorized_by="user",
                authorization_note="用户授权推送 main", **self._push_args())

    def test_push_requires_repo_branch_scope(self):
        self._ready()
        self.add_remote()
        with self.assertRaises(S.DotError):
            P.progress_deliver(
                self.root, state_path=self.state_path, commit=True, push=True,
                authorized_by="user",
                authorization_note="用户授权提交并推送",
                repo="origin", branch="main")

    def test_push_only_after_accepted_local_commit(self):
        self._ready()
        remote = self.add_remote()
        first = P.progress_deliver(
            self.root, state_path=self.state_path, commit=True,
            authorized_by="user",
            authorization_note="用户授权本地提交本任务文件")
        self.assertEqual(first["action"], "committed")
        second = P.progress_deliver(
            self.root, state_path=self.state_path, push=True,
            authorized_by="user",
            authorization_note="用户授权推送 main", **self._push_args())
        self.assertEqual(second["action"], "pushed")
        head = self.git("rev-parse", "HEAD").strip()
        remote_head = subprocess.run(
            ["git", "-C", remote, "rev-parse", "main"],
            capture_output=True, text=True, timeout=30).stdout.strip()
        self.assertEqual(remote_head, head)
        self.assertEqual(len(second["delivery"]["history"]), 2)

    def test_push_timeout_is_unverified_then_reconciles_without_repush(self):
        self._ready()
        self.add_remote()
        P.progress_deliver(
            self.root, state_path=self.state_path, commit=True,
            authorized_by="user",
            authorization_note="用户授权本地提交本任务文件")
        original = P._run_git
        pushes = []

        def flaky(workspace, *args, **kwargs):
            if args and args[0] == "push":
                pushes.append(args)
                raise subprocess.TimeoutExpired(cmd="git push", timeout=180)
            return original(workspace, *args, **kwargs)

        P._run_git = flaky
        try:
            first = P.progress_deliver(
                self.root, state_path=self.state_path, push=True,
                authorized_by="user",
                authorization_note="用户授权推送 main", **self._push_args())
        finally:
            P._run_git = original
        self.assertEqual(first["action"], "push_unverified")
        self.assertEqual(first["next_action"], "pending_remote_verification")
        push = first["delivery"]["push"]
        self.assertEqual(push["remote_verify"], "unverified")
        self.assertEqual(push["remote_sha"], "")
        # 结果不明后重入：只对账、不重推。
        second = P.progress_deliver(
            self.root, state_path=self.state_path, push=True,
            authorized_by="user",
            authorization_note="用户授权推送 main", **self._push_args())
        self.assertEqual(len(pushes), 1)
        self.assertTrue(second["delivery"]["push"]["reconciled"])
        self.assertFalse(second["delivery"]["push"]["repush"])
        self.assertIn(second["action"], ("pushed", "push_unverified"))

    def test_push_unverified_on_one_remote_does_not_suppress_other_remote(self):
        """跨目标继承缺陷：仓库 A 的 PUSH_UNVERIFIED 不得抑制/冒充对仓库 B 的同 SHA 推送。"""
        self._ready()               # 计划生成时无 remote，plan.push.remote 为空
        self.add_remote("origin")   # 基线已推到 origin
        mirror = self.add_remote("mirror")  # 基线已推到 mirror（尚无本次提交）
        P.progress_deliver(
            self.root, state_path=self.state_path, commit=True,
            authorized_by="user",
            authorization_note="用户授权本地提交本任务文件")
        sha = self.git("rev-parse", "HEAD").strip()
        original = P._run_git
        real_push_targets = []

        def flaky(workspace, *args, **kwargs):
            if args and args[0] == "push":
                real_push_targets.append(args)
                raise subprocess.TimeoutExpired(cmd="git push", timeout=180)
            return original(workspace, *args, **kwargs)

        P._run_git = flaky
        try:
            first = P.progress_deliver(
                self.root, state_path=self.state_path, push=True,
                authorized_by="user",
                authorization_note="用户授权推送 origin main",
                repo="origin", branch="main",
                scope="main 分支：本任务 feature.py")
        finally:
            P._run_git = original
        self.assertEqual(first["action"], "push_unverified")
        self.assertEqual(first["delivery"]["push"]["remote"], "origin")
        # 同一提交改推另一个 remote：必须真正推送，而不是把 origin 的待核验/历史核验
        # 继承成 mirror 的结果。
        second = P.progress_deliver(
            self.root, state_path=self.state_path, push=True,
            authorized_by="user",
            authorization_note="用户授权推送 mirror main",
            repo="mirror", branch="main",
            scope="main 分支：本任务 feature.py")
        self.assertTrue(second["push_executed"])
        self.assertEqual(second["action"], "pushed")
        self.assertEqual(second["delivery"]["push"]["remote"], "mirror")
        # mirror 裸库确实收到了这枚提交（不是靠继承 origin 的核验冒充）。
        mirror_head = subprocess.run(
            ["git", "-C", mirror, "rev-parse", "main"],
            capture_output=True, text=True, timeout=30).stdout.strip()
        self.assertEqual(mirror_head, sha)

    def test_same_target_reverifies_remote_instead_of_trusting_history(self):
        """同一目标已验证后，远端若被改动，重入必须重查远端报 mismatch，而不是假 PUSHED。"""
        self._ready()
        origin = self.add_remote("origin")
        base = self.git("rev-parse", "HEAD").strip()
        P.progress_deliver(
            self.root, state_path=self.state_path, commit=True, push=True,
            authorized_by="user",
            authorization_note="用户授权提交并推送 main", **self._push_args())
        sha = self.git("rev-parse", "HEAD").strip()
        self.assertNotEqual(sha, base)
        # 模拟远端分支被他人回退：origin/main 不再指向已推送提交。
        subprocess.run(
            ["git", "-C", origin, "update-ref", "refs/heads/main", base],
            check=True, capture_output=True)
        res = P.progress_deliver(
            self.root, state_path=self.state_path, push=True,
            authorized_by="user",
            authorization_note="用户授权再次推送 main", **self._push_args())
        self.assertEqual(res["action"], "push_unverified")
        self.assertEqual(res["delivery"]["push"]["remote_verify"], "mismatch")
        self.assertFalse(res["delivery"]["push"]["repush"])

    def test_remote_divergence_is_recorded_and_never_repushed(self):
        self._ready()
        self.add_remote()
        P.progress_deliver(
            self.root, state_path=self.state_path, commit=True,
            authorized_by="user",
            authorization_note="用户授权本地提交本任务文件")
        target = self.git("rev-parse", "HEAD").strip()
        original_remote = P._remote_branch_sha
        original_run = P._run_git
        pushes = []

        def diverged(workspace, repo, branch):
            return "f" * 40, ""

        def counting(workspace, *args, **kwargs):
            if args and args[0] == "push":
                pushes.append(args)
            return original_run(workspace, *args, **kwargs)

        P._remote_branch_sha = diverged
        P._run_git = counting
        try:
            first = P.progress_deliver(
                self.root, state_path=self.state_path, push=True,
                authorized_by="user",
                authorization_note="用户授权推送 main", **self._push_args())
            second = P.progress_deliver(
                self.root, state_path=self.state_path, push=True,
                authorized_by="user",
                authorization_note="用户授权推送 main", **self._push_args())
        finally:
            P._remote_branch_sha = original_remote
            P._run_git = original_run
        self.assertEqual(first["action"], "push_unverified")
        self.assertEqual(first["delivery"]["push"]["remote_verify"], "mismatch")
        self.assertFalse(first["delivery"]["push"]["verified"])
        # 远端分歧只记录，不重推；重入仍是对账。
        self.assertEqual(len(pushes), 1)
        self.assertEqual(second["delivery"]["push"]["remote_verify"], "mismatch")
        self.assertTrue(second["delivery"]["push"]["reconciled"])
        self.assertFalse(second["delivery"]["push"]["repush"])
        self.assertEqual(second["delivery"]["push"]["target_sha"], target)

    def test_replay_commit_does_not_duplicate_commit(self):
        self._ready()
        first = P.progress_deliver(
            self.root, state_path=self.state_path, commit=True,
            authorized_by="user",
            authorization_note="用户授权本地提交本任务文件")
        self.assertEqual(first["action"], "committed")
        head = self.git("rev-parse", "HEAD").strip()
        second = P.progress_deliver(
            self.root, state_path=self.state_path, commit=True,
            authorized_by="user",
            authorization_note="用户授权本地提交本任务文件")
        self.assertEqual(second["action"], "committed")
        commit = second["delivery"]["commit"]
        self.assertTrue(commit["carried_forward"])
        self.assertEqual(commit["sha"], head)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), head)
        count = int(self.git("rev-list", "--count", "HEAD").strip())
        self.assertEqual(count, 2)  # 基线 + 本次提交，没有重复提交

    def test_commit_authorization_binds_workspace_branch_and_base(self):
        plan = self._ready()
        result = P.progress_deliver(
            self.root, state_path=self.state_path, commit=True,
            authorized_by="user",
            authorization_note="用户授权本地提交本任务文件")
        entry = result["delivery"]["authorization"]
        self.assertEqual(entry["source"], "caller-declared")
        auth = entry["commit"]
        self.assertEqual(auth["workspace"], os.path.realpath(self.ws))
        self.assertEqual(auth["branch"], "main")
        self.assertEqual(auth["base_head"], plan["candidate"]["git_head"])
        self.assertEqual(auth["path_scope"], ["feature.py"])
        self.assertEqual(entry["push"],
                         {"requested": False, "state": "NOT_AUTHORIZED"})

    def test_delivery_rejects_workspace_override(self):
        """交付执行只作用于任务工作区：--workspace 指向别处必须拒绝。"""
        self._ready()
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        subprocess.run(["git", "init", "-b", "main", other.name],
                       check=True, capture_output=True)
        head = self.git("rev-parse", "HEAD").strip()
        with self.assertRaises(S.DotError):
            P.progress_deliver(
                self.root, state_path=self.state_path, commit=True,
                authorized_by="user",
                authorization_note="用户授权本地提交本任务文件",
                workspace=other.name)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), head)

    def test_commit_refuses_preexisting_index_entry(self):
        self._ready(files=("feature.py", "feature2.py"))
        self.git("add", "--", "feature2.py")
        head = self.git("rev-parse", "HEAD").strip()
        with self.assertRaises(S.DotConflict):
            P.progress_deliver(
                self.root, state_path=self.state_path, commit=True,
                authorized_by="user",
                authorization_note="用户授权本地提交本任务文件")
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), head)

    def test_push_scope_must_name_branch(self):
        self._ready()
        self.add_remote()
        with self.assertRaises(S.DotError):
            P.progress_deliver(
                self.root, state_path=self.state_path, commit=True, push=True,
                authorized_by="user",
                authorization_note="用户授权提交并推送",
                repo="origin", branch="main", scope="本任务文件")

    def test_failed_commit_is_not_reused_or_pushed(self):
        """提交已产生但核验失败：不得当作候选复用，也不得推送。"""
        self._ready()
        original = P._verify_commit
        P._verify_commit = lambda *a, **k: (False, "模拟提交树与冻结候选不一致")
        try:
            with self.assertRaises(S.DotConflict) as ctx:
                P.progress_deliver(
                    self.root, state_path=self.state_path, commit=True,
                    authorized_by="user",
                    authorization_note="用户授权本地提交本任务文件")
        finally:
            P._verify_commit = original
        self.assertTrue(getattr(ctx.exception, "commit_sha", ""))
        head = self.git("rev-parse", "HEAD").strip()
        delivery = self.loop()["delivery"]
        self.assertEqual(delivery["state"], "COMMIT_BLOCKED")
        self.assertTrue(delivery["commit"]["executed"])
        self.assertEqual(delivery["commit"]["verification"], "failed")
        with self.assertRaises(S.DotError) as guarded:
            P.progress_deliver(
                self.root, state_path=self.state_path, commit=True, push=True,
                authorized_by="user",
                authorization_note="用户授权提交并推送", **self._push_args())
        self.assertIn("未通过核验", str(guarded.exception))
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), head)

    def test_push_refuses_remote_with_multiple_endpoints(self):
        """同一 remote 配置多个 push URL：无法证明只写一个端点，拒绝推送。"""
        self._ready()
        bare = self.add_remote()
        extra = tempfile.TemporaryDirectory()
        self.addCleanup(extra.cleanup)
        subprocess.run(["git", "init", "--bare", "-b", "main", extra.name],
                       check=True, capture_output=True)
        self.git("remote", "set-url", "--add", "--push", "origin", extra.name)
        before = subprocess.run(["git", "-C", bare, "rev-parse",
                                 "refs/heads/main"],
                                capture_output=True, text=True).stdout.strip()
        P.progress_deliver(
            self.root, state_path=self.state_path, commit=True,
            authorized_by="user",
            authorization_note="用户授权本地提交本任务文件")
        with self.assertRaises(S.DotError) as ctx:
            P.progress_deliver(
                self.root, state_path=self.state_path, push=True,
                authorized_by="user",
                authorization_note="用户授权推送 main", **self._push_args())
        self.assertIn("唯一且相同", str(ctx.exception))
        after = subprocess.run(["git", "-C", bare, "rev-parse",
                                "refs/heads/main"],
                               capture_output=True, text=True).stdout.strip()
        self.assertEqual(before, after)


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
