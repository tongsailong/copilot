#!/usr/bin/env python3
"""v10.3 协作架构对齐：Dot 是唯一治理主体，ZCode 自主执行，PLAN 不是默认前置。

每条用例对应本轮任务合同的一条强制条件，而不是实现细节：

1. `lifecycle_owner=dot` 的任务工程 PASS 后不自动 CLOSED：`continuation` 返回
   `required=false / wait`，`drive` 打印 POST_PASS_REVIEW 交接并退出 0。
2. `close_task` 拒绝 dot-led 任务的本地收口（`by != dot`）；`--by dot` 仍必须绑定
   同任务 DISPOSED/accepted 的 POST_PASS_REVIEW 回执。
3. zcode 主导（用户显式要求 Copilot 治理）的任务保持原有收口语义，不被误伤。
4. PLAN 不是默认前置：没有 `plan` 的任务照常派生工作项并推进。
5. 登记是治理记录，不是工程审批：没有 Dot 会话/ACK/Task ID 也不阻止已授权工作。
6. 同一 `task_id` 恢复后不重复建任务。
7. 正式 REVIEW 的授权闸门仍按用户原话工作（`unknown` 不发请求）。
8. 评审优化义务只由真实主模型满足；兜底/降级不算核销。
9. dot-led 任务不物化普通 CONSULT/PLAN 窗口（不机械触发 SOL）。
10. v10.2 会话锁/发送许可等可靠性接口仍在（只读 smoke）。

所有用例不联网、不写工作区外文件，也不发起真实模型请求。
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import copilot_auto as CA  # noqa: E402
import copilot_dispatch as D  # noqa: E402
import governance as G  # noqa: E402
import review_policy as RP  # noqa: E402
import v6_support as F  # noqa: E402

CONTRACT = "## 完成条件\n- 产出可复核的结果文件\n"
TASK_ID = "v103-alignment"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        F.init_git_workspace(self.dir)
        self.state_path = os.path.join(self.dir, "state.json")

    def start(self, *, lifecycle_owner: str = "", kind: str = "mechanical",
              intent: str = "") -> None:
        G.start_state(self.state_path, goal="协作架构对齐", contract=CONTRACT,
                      risk="low", task_id=TASK_ID, workspace=self.dir,
                      task_kind=kind, lifecycle_owner=lifecycle_owner,
                      test_policy={"required": False}, intent=intent)

    def state(self) -> dict:
        return G.load_state(self.state_path)

    def ready(self) -> None:
        """条件核销 + 证据登记：只到工程 PASS 门槛，不涉及任何治理裁定。"""
        state = self.state()
        G.register_evidence(state, "E1", kind="text", text="构建输出")
        G.save_state(self.state_path, state)
        G.record_criterion(self.state_path, "C1", "met", evidence_ids=["E1"])

    def drive(self) -> tuple[int, str]:
        args = argparse.Namespace(state=self.state_path, cognition="off",
                                  max_actions=1, dispatch_out="")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            code = CA.drive(args)
        return code, out.getvalue()

    def ruling(self, **overrides) -> dict:
        record = {
            "request_id": "DRQ-20261010-alignment",
            "kind": "POST_PASS_REVIEW",
            "task_id": TASK_ID,
            "state": "DISPOSED",
            "disposition": "accepted",
            "reply_sha256": "b" * 64,
            "reply_verified": True,
            "reply_problems": [],
            "reply_binding_level": "request-marker",
        }
        record.update(overrides)
        return record


class DotLedClosureBoundaryTests(Base):
    """dot-led：工程 PASS 与治理 CLOSED 分离，本地不替 Dot 做决定。"""

    def setUp(self):
        super().setUp()
        self.start(lifecycle_owner="dot")

    def test_continuation_waits_for_dot(self):
        self.ready()
        cont = G.continuation(self.state())
        self.assertEqual(cont["phase"], "PASS")
        self.assertFalse(cont["required"], "dot-led PASS 后本地没有可执行下一步")
        self.assertEqual(cont["action"], "wait")
        self.assertIn("Dot", cont["reason"])

    def test_evaluate_hands_off_instead_of_close(self):
        self.ready()
        evaluation = G.evaluate(self.state())
        self.assertEqual(evaluation["phase"], "PASS")
        joined = " ".join(evaluation.get("next_commands") or [])
        self.assertIn("POST_PASS_REVIEW", joined)
        self.assertIn("--by dot", joined)
        self.assertNotIn("drive --state <state>（收口）", joined)

    def test_drive_does_not_auto_close(self):
        self.ready()
        code, out = self.drive()
        self.assertEqual(code, CA.EXIT_DONE)
        self.assertIn("lifecycle_owner=dot", out)
        self.assertIn("POST_PASS_REVIEW", out)
        self.assertFalse(bool((self.state().get("closure") or {}).get("closed")),
                         "dot-led 任务不得被本地 drive 写成 CLOSED")
        next_step = self.state().get("next_step") or {}
        self.assertFalse(next_step.get("required"))

    def test_local_close_is_refused(self):
        self.ready()
        with self.assertRaises(G.GovernanceError) as ctx:
            G.close_task(self.state_path)
        self.assertIn("lifecycle_owner=dot", str(ctx.exception))
        self.assertFalse(bool((self.state().get("closure") or {}).get("closed")))

    def test_dot_close_still_requires_receipt_binding(self):
        self.ready()
        with self.assertRaises(G.GovernanceError) as ctx:
            G.close_task(self.state_path, by="dot")
        self.assertIn("缺少可核对绑定", str(ctx.exception))

    def test_bound_dot_ruling_closes(self):
        self.ready()
        closure = G.close_task(self.state_path, by="dot",
                               dot_ruling=self.ruling())
        self.assertTrue(closure["closed"])
        self.assertEqual(closure["closed_by"], "dot")


class ZcodeLedClosurePreservedTests(Base):
    """用户显式要求 Copilot 治理（zcode 主导）时，原收口路径保持不变。"""

    def test_drive_closes_zcode_led_task(self):
        self.start()
        self.ready()
        code, out = self.drive()
        self.assertEqual(code, CA.EXIT_DONE)
        self.assertIn("任务已收口", out)
        self.assertTrue(bool((self.state().get("closure") or {}).get("closed")))


class PlanIsOptionalTests(Base):
    """PLAN 不是默认前置：无计划也能派生工作、推进和收口。"""

    def test_work_is_derived_without_plan(self):
        self.start()
        self.assertEqual(self.state().get("plans") or [], [])
        code, out = self.drive()
        self.assertEqual(code, CA.EXIT_EXECUTE)
        derived = [a for a in self.state().get("actions") or []
                   if str(a.get("origin") or "").startswith("partial-derived")]
        self.assertTrue(derived, out)

    def test_registration_is_not_engineering_approval(self):
        # 没有 Dot 会话、没有 ACK、没有 Task ID 回执，也没有计划：工程工作照常推进。
        self.start()
        evaluation = G.evaluate(self.state())
        self.assertIn(evaluation["phase"], ("RUNNING", "PARTIAL"))
        code, _out = self.drive()
        self.assertEqual(code, CA.EXIT_EXECUTE)
        self.assertFalse((self.state().get("task_blocks") or []),
                         "登记缺口不得变成任务级阻塞")


class TaskIdentityTests(Base):
    def test_duplicate_task_id_is_refused(self):
        self.start()
        with self.assertRaises(G.GovernanceError):
            self.start()


class ReviewAuthorizationTests(unittest.TestCase):
    """正式 REVIEW 仍受授权闸门约束，识别请求不等于授权调用。"""

    def test_explicit_request_grants_one_review(self):
        state = {"intent": "请对最终候选执行一次正式 REVIEW，并核验真实模型身份。"}
        auth = RP.call_authorization(state)
        self.assertEqual(auth["modes"]["REVIEW"], "granted")
        self.assertEqual(auth["budgets"]["REVIEW"], 1)

    def test_plain_delivery_is_unknown(self):
        auth = RP.call_authorization({"intent": "修复这个按钮的颜色。"})
        self.assertEqual(auth["modes"]["REVIEW"], "unknown")
        self.assertEqual(auth["budgets"]["REVIEW"], 0)

    def test_mechanism_discussion_is_not_authorization(self):
        auth = RP.call_authorization(
            {"intent": "介绍 Copilot 的 REVIEW 授权机制与调用流程。"})
        self.assertEqual(auth["modes"]["REVIEW"], "unknown")

    def test_fallback_does_not_satisfy_primary_obligation(self):
        obligation = {"require_primary_model": True,
                      "required_model": "gpt-6.2-sol", "task_id": TASK_ID}
        fallback_call = {
            "status": "completed", "requested_model": "gpt-6.2-sol",
            "actual_model": "gpt-6.2-astra", "fallback_used": True,
            "task_id": TASK_ID,
        }
        self.assertFalse(RP.obligation_answer_is_primary(obligation,
                                                         fallback_call))


class DotLedCognitionSuppressionTests(Base):
    """Dot 主导任务不物化普通 A/B/E 窗口：治理动作不被机械转换成 SOL 调用。"""

    def test_no_consult_or_plan_obligations(self):
        self.start(lifecycle_owner="dot", kind="architecture")
        state = self.state()
        G.plan_state(self.state_path, {"summary": "计划", "actions": [
            {"id": "A1", "title": "工作", "goal": "目标",
             "expected_evidence": "证据"}]})
        advice = G.cognition_advice_summary(state)
        synced = G.sync_cognition_schedule(state, advice=advice)
        if synced["changes"]:
            state = self.state()
            G.save_state(self.state_path, state)
        families = [row.get("family") for row in
                    (self.state().get("cognition_obligations") or [])]
        self.assertNotIn("A", families)
        self.assertNotIn("B", families)
        self.assertNotIn("E", families)


class ReliabilitySurfaceTests(unittest.TestCase):
    """v10.2 已交付的可靠性接口仍在：会话锁状态可只读查询、模块未缺失。"""

    def test_session_lock_status_is_read_only(self):
        proc = subprocess.run(
            [sys.executable, "-B", os.path.join(ROOT, "scripts",
                                                "dot_control.py"),
             "session-lock-status", "--dot-id", "d" * 16,
             "--chat-id", "c" * 16, "--profile", "test-profile"],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertIn("held", payload)
        self.assertFalse(payload["held"])

    def test_v102_modules_import(self):
        import dot_session  # noqa: F401
        import dot_link  # noqa: F401
        self.assertTrue(hasattr(dot_session, "lock_path"))
        self.assertTrue(hasattr(dot_session, "read_session_lock"))
        self.assertTrue(hasattr(dot_link, "parse_dot_url"))


if __name__ == "__main__":
    unittest.main()
